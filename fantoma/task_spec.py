"""Turn a free-text task into a small structured record.

A sentence like "log in with username 'x' and password 'y', then add the
'Sauce Labs Fleece Jacket' to the cart" asks a model to do four things at
once: parse the intent, hold the target in mind, scan a list of controls,
and match a hint it was told about in a rules paragraph. Small models drop
the thread at every one of those, which is measurable: asked for the Fleece
Jacket, the agent added the first product on the page and reported success.

Parsing the sentence once, into fields, changes the per-step question from
"what am I trying to do" to "which control names Sauce Labs Fleece Jacket".
That is matching rather than reasoning, and small models are far better at
it.

The second use matters more. A parsed target gives something to check the
world against once the run ends, so "did it work" stops being a question
answered by the agent's own prose. Every failure found while building this
was invisible for exactly that reason: success=True with the wrong item in
the basket.

Extraction is deterministic. Quoted text is the target in nearly every task
a person writes, and code is more reliable than a weak model at finding it.
An LLM is only a fallback for sentences that carry no quotes, and even then
its answer is checked against the sentence before it is trusted.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

log = logging.getLogger("fantoma.task_spec")

# Action families, most specific first — "add to cart" must beat "add".
_ACTIONS: list[tuple[str, tuple[str, ...]]] = [
    ("add_to_cart", ("add to cart", "add to basket", "put in the cart",
                     "add it to the cart", "to the cart", "to the basket")),
    ("checkout", ("checkout", "check out", "place the order", "proceed to pay")),
    ("login", ("log in", "login", "sign in", "signin")),
    ("register", ("sign up", "signup", "register", "create an account")),
    ("subscribe", ("subscribe", "sign up to the newsletter")),
    ("search", ("search for", "search")),
    ("submit", ("submit", "send the form")),
    ("select", ("select", "choose", "pick")),
    ("click", ("click", "press", "tap")),
    ("remove", ("remove", "delete", "take out")),
    ("extract", ("what is", "tell me", "how many", "find out", "report",
                 "summarise", "summarize", "who is", "when is")),
]

# Credential-ish labels whose quoted values are inputs, never targets.
_VALUE_LABELS = ("username", "user name", "password", "email", "e-mail",
                 "login", "user", "pass", "code", "otp")


@dataclass
class TaskSpec:
    """What the task is trying to do, in fields rather than prose."""

    raw: str
    action: str = ""
    target: str = ""
    values: dict = field(default_factory=dict)
    confident: bool = False

    @property
    def is_state_changing(self) -> bool:
        return self.action not in ("", "extract")

    def as_prompt_lines(self) -> str:
        """The fields as a short block for a navigator prompt.

        Deliberately terse. The point of parsing was to stop asking a small
        model to hold a sentence in mind.
        """
        lines = []
        if self.action:
            lines.append(f"ACTION: {self.action}")
        if self.target:
            lines.append(f"TARGET: {self.target}")
        for k, v in self.values.items():
            lines.append(f"{k.upper()}: {v}")
        return "\n".join(lines)


def _quoted_spans(text: str) -> list[tuple[str, str]]:
    """Quoted spans with the words that introduce each one.

    The introducing words are bounded by the end of the previous quote, not
    a fixed window. A fixed window reached back past the previous quote and
    stole its label, so "password 'x', then add the 'Widget'" read Widget as
    a password.
    """
    out = []
    prev_end = 0
    for m in re.finditer(r"(['\"‘“])(.+?)(['\"’”])", text):
        lead = text[prev_end:m.start()].lower()
        out.append((m.group(2), lead))
        prev_end = m.end()
    return out


def _value_key(lead: str) -> str | None:
    """Which credential field this quote belongs to, if any.

    Picks the label NEAREST the quote. Scanning in list order matched
    "username" from an earlier clause and dropped the password entirely.
    """
    best, best_pos = None, -1
    for label in _VALUE_LABELS:
        pos = lead.rfind(label)
        if pos > best_pos:
            best, best_pos = label, pos
    if best_pos < 0:
        return None
    return "password" if "pass" in best else (
        "email" if "mail" in best else "username")


def parse_task(task: str, llm=None) -> TaskSpec:
    """Parse a task into fields. Never raises; falls back to a bare spec.

    An unparsed task is not an error — it just means the agent behaves as it
    did before, so this can never make a working task worse.
    """
    spec = TaskSpec(raw=task or "")
    if not isinstance(task, str) or not task:
        return spec

    low = task.lower()

    # Several steps in one task: the end page shows the LAST one, so that is
    # what gets verified. "log in ..., add ... to the cart, click Checkout"
    # used to be judged as an add-to-cart, and the checkout page (which lists
    # no products) failed a run that had done everything asked. The question
    # ("tell me ...") does not count; it comes last in nearly every task.
    last_pos, last_name = -1, ""
    for name, phrases in _ACTIONS:
        if name == "extract":
            continue
        for p in phrases:
            pos = low.rfind(p)
            if pos > last_pos:
                last_pos, last_name = pos, name
    if last_name:
        spec.action = last_name
    elif any(p in low for p in dict(_ACTIONS)["extract"]):
        spec.action = "extract"

    # Quoted spans: those introduced by a credential label are values, the
    # rest are candidate targets.
    for quote, lead in _quoted_spans(task):
        key = _value_key(lead)
        if key:
            spec.values.setdefault(key, quote)
        elif not spec.target:
            spec.target = quote

    # Typing is recognised only as the opening verb: "type" anywhere else
    # is usually a noun ("what type of licence ...").
    if not spec.action and re.match(r"\s*(?:please\s+)?(?:type|fill in|write)\b", task, re.IGNORECASE):
        spec.action = "type"

    # "Type the number 42 into the box" names its text without quotes.
    if spec.action == "type" and not spec.target:
        m = re.search(r"\b(?:type|fill in|write)\s+(?:the\s+(?:number|text|value|word)\s+)?(\S+)",
                      task, re.IGNORECASE)
        if m and not re.match(r"(?:the|a|an|in|into)$", m.group(1), re.IGNORECASE):
            spec.values["text"] = m.group(1).strip(".,;")

    if spec.target or spec.values:
        spec.confident = True

    # Only ask a model when code found nothing to go on, and only for the
    # target — actions are a closed set and matching them in code is exact.
    if not spec.target and llm is not None and spec.is_state_changing:
        guess = _llm_target(task, llm)
        if guess:
            spec.target = guess

    return spec


def _llm_target(task: str, llm) -> str:
    """One short call for the target when no quoted span exists.

    The answer is only accepted if it actually appears in the task, which
    stops a model inventing a plausible product that was never asked for.
    """
    try:
        reply = llm.chat(
            [
                {"role": "system", "content":
                 "Reply with ONLY the name of the specific item the task acts "
                 "on, copied exactly from the task. No quotes, no explanation. "
                 "If there is no specific named item, reply NONE."},
                {"role": "user", "content": task},
            ],
            max_tokens=40,
        )
    except Exception as e:
        log.debug("Target extraction failed: %s", e)
        return ""

    if not isinstance(reply, str):
        return ""   # a stubbed or misbehaving client must not break parsing
    guess = reply.strip().strip("'\"")
    if not guess or guess.upper() == "NONE":
        return ""
    if guess.lower() not in task.lower():
        log.info("Ignoring invented target %r — not present in the task", guess)
        return ""
    return guess


def verify_outcome(spec: TaskSpec, end_url: str, end_page: str) -> tuple[bool, str]:
    """Check the finished page against the spec.

    This is the half that matters. Without it, "did it work" is answered by
    the agent describing its own work, which is how a run that added the
    wrong item still reported success.

    Returns (ok, reason). What cannot be judged is reported as ok — a spec
    that could not be parsed must never fail a run that actually worked.
    """
    url = (end_url or "").lower()
    lines = (end_page or "").split("\n")
    page_low = (end_page or "").lower()
    target = (spec.target or "").lower()

    if spec.action in ("login", "register"):
        # A password box still on screen means the form was not accepted,
        # whatever the URL says. Measured live: a failed saucedemo login
        # stays on "/", which contains neither "login" nor "signin", and the
        # URL rule below read that as having left the sign-in page.
        if re.search(r'textbox "[^"]*pass(word|code)?[^"]*"', end_page or "", re.IGNORECASE):
            return False, "the login form is still showing"
        # Judged by where it landed, so this works with no target at all.
        if any(w in url for w in
               ("secure", "inventory", "account", "dashboard", "profile")):
            return True, "reached a post-login page"
        if "login" in url or "signin" in url or "register" in url:
            return False, "still on the sign-in page"
        return True, "left the sign-in page"

    if spec.action == "type":
        text = spec.target or spec.values.get("text", "")
        if text:
            shown = re.findall(r'(?:value="|value: ")([^"]*)"', end_page or "")
            if any(v == text or (len(text) > 27 and v.startswith(text[:27])) for v in shown):
                return True, f"a field holds {text!r}"
            return False, f"no field holds {text!r}"

    if not spec.confident or not target:
        return True, "no target to verify"

    if spec.action == "select":
        # "Option 2" is listed in the dropdown whether or not it is chosen,
        # so finding the name on the page proves nothing. The dropdown line
        # carries what it currently holds.
        held = re.findall(r'combobox[^\n]*\(selected: "([^"]*)"\)', end_page or "")
        if held:
            if any(h.lower() == target for h in held):
                return True, f"{spec.target} is selected"
            return False, f"the dropdown holds {held[0]!r}, not {spec.target!r}"

    if spec.action == "add_to_cart":
        # A control still offering to ADD the target proves it is not in the
        # cart, whatever the agent says. Checked first because the target
        # name appears in that line too, and a bare substring search would
        # read it as evidence of success.
        for line in lines:
            low = line.lower()
            if target in low and "add to cart" in low:
                return False, f"{spec.target} still shows an add-to-cart control"
        # The target's own line should sit beside a remove control.
        found = False
        for i, line in enumerate(lines):
            if target in line.lower():
                near = " ".join(lines[i:i + 3]).lower()
                if "remove" in near:
                    found = True
                    break
        if not found:
            return False, f"no evidence {spec.target} was added"

        # Asking for one item and getting two is a failure, not a success.
        # Checking only that the target is present is the permissive matching
        # WebArena Verified removed for inflating scores, and it passed a real
        # run here that added the right jacket AND a second product from a
        # stale index. Benchmarks that count side effects (Mind2Web's
        # efficiency score, ST-WebAgentBench's completion-under-policy) exist
        # because agents overshoot far more often than headline numbers admit.
        removals = sum(1 for line in lines if '"remove"' in line.lower())
        if removals > 1:
            return False, (
                f"{removals} items were added, expected only {spec.target}"
            )
        return True, f"{spec.target} sits with a remove control"

    if spec.action == "remove":
        # Removed means the item's line is back beside an add control, or
        # the item is gone from the page altogether.
        for i, line in enumerate(lines):
            if target in line.lower():
                near = " ".join(lines[i:i + 3]).lower()
                if '"remove"' in near:
                    return False, f"{spec.target} still sits with a remove control"
        return True, f"{spec.target} is not in the cart"

    # A click or a submission usually takes the named control away (the
    # next page has no "Sign up" button), so its absence proves nothing.
    if spec.action in ("click", "submit", "checkout", "subscribe", "register"):
        return True, "cannot be judged from the final page"

    if target in page_low:
        return True, f"{spec.target} present on the final page"
    # A question is answered from wherever the facts were, which is often not
    # the last page open, and a quoted word in a question is as likely a
    # format instruction ("reply with 'count' and 'amount'") as something on
    # the site. Its absence from the final page proves nothing.
    if spec.action in ("", "extract"):
        return True, "cannot be judged from the final page"
    return False, f"{spec.target} not found on the final page"
