# fantoma/navigator.py
"""Single-subtask execution loop for the hierarchical agent."""

import logging
import os
import re
import time
from dataclasses import dataclass
from difflib import SequenceMatcher
from urllib.parse import urljoin, urlparse

from fantoma.dom.markdown import page_to_markdown, aria_text_fallback
from fantoma.dom.accessibility import closed_menu_links
from fantoma.prompt_parts import today_line
from fantoma.safety import UNTRUSTED_NOTE, wrap_untrusted
from fantoma.secrets_scope import SecretStore, refusal_message
from fantoma import step_checker as _step_checker
from fantoma.dom.aria_diff import aria_diff, aria_snapshot
from fantoma.dom.page_reads import StepMeter
from fantoma.dom.refs import page_key
from fantoma.browser.page_state import classify_blocker
from fantoma.planner import Planner, Subtask
from fantoma.state_tracker import StateTracker

log = logging.getLogger("fantoma.navigator")
# FANTOMA_LOG_RAW=1 logs each model reply (secrets masked), for finding out
# why a model's replies do not parse.
_LOG_RAW = os.environ.get("FANTOMA_LOG_RAW", "").lower() in ("1", "true", "yes")

# Actions that can actually change the page. navigate/scroll/back move you
# around but leave the site's state untouched, so they are not evidence that
# a "do something" task was carried out.
_STATE_CHANGING = frozenset({"click", "type_text", "select", "press_key"})

# A task that says not to submit: the unsaved-edit hold must not push it to.
_NO_SUBMIT = re.compile(r"\b(?:do not|don't|dont|without|never)\s+(?:submit|sav|send|post|confirm)",
                        re.I)

# Imperatives that mean the task is not complete until the page changes.
# Kept deliberately narrow: a false positive here blocks DONE on a read-only
# task and burns the whole step budget, which is worse than the bug being fixed.
_ACTION_VERBS = frozenset({
    "add", "click", "select", "choose", "tick", "check", "uncheck", "submit",
    "send", "log in", "login", "sign in", "signin", "sign up", "signup",
    "register", "buy", "order", "purchase", "checkout", "check out",
    "upload", "download", "fill", "enter", "type", "search for", "set",
    "remove", "delete", "clear", "apply", "post", "reply", "subscribe",
    "accept", "decline", "confirm", "toggle", "drag", "sort", "filter",
    # Editing and voting verbs. Measured 2026-12-09: "upvote", "edit the
    # address", "update the price", "create a post" were all read as look-ups,
    # so a DONE with nothing changed was taken as success.
    "upvote", "downvote", "vote", "edit", "update", "change", "rename",
    "create", "save", "cancel", "follow", "unfollow", "approve", "assign",
    # "Rate my floor lamp with 5 stars" was read as a look-up (shop 585, 2026-12-13).
    "rate", "review", "comment", "like", "dislike", "thumbs up", "thumbs down",
})

# Words from the list above that are a thing as often as an instruction
# ("find my latest order", "the newest post"). They count only where an
# instruction can stand: opening the sentence, or after "to", "and", "then".
# Measured 2026-12-08: a look-up of an order was refused DONE twice and told
# to "act on the page", which sent the model clicking at random.
_NOUN_VERBS = frozenset({"order", "post", "reply", "set", "filter", "sort",
                         "check", "type", "purchase", "download", "upload",
                         "vote", "update", "change", "save", "edit",
                         "rate", "review", "comment", "like"})
_IMPERATIVE_LEAD = (r"(?:^|,\s*|\b(?:to|and|then|please|also|now|just|must|should|"
                    r"you|will|would|can|could)\s+)")

_MAX_DONE_REJECTIONS = 2
_MAX_NOTES = 30        # notes kept per run
_NOTE_CHARS = 1500     # longest single note (a page of table rows fits)
_NOTES_TOTAL = 8000    # all notes together
# Room for a note and an action in one reply. At 300 a note listing a page of
# rows used the whole reply, the DONE after it was cut off, and the model
# wrote the same note again on every step until the budget ran out.
_STEP_TOKENS = 700
_NOTE_SAVED = ("Note saved; it is under 'Notes you took' and will stay there. "
               "Do not write it again. Now take the next action on the page, "
               "or say DONE if your notes and this page cover the task.")


def _keep_note(notes: list, text: str) -> str:
    """Store a note. Returns 'added', 'updated' (it restated an earlier note,
    which it replaces), 'same' or 'full'."""
    if text in notes:
        return "same"
    for i, old in enumerate(notes):
        if SequenceMatcher(None, old, text, autojunk=False).ratio() > 0.8:
            notes[i] = text
            return "updated"
    if len(notes) >= _MAX_NOTES or sum(map(len, notes)) + len(text) > _NOTES_TOTAL:
        return "full"
    notes.append(text)
    return "added"
_HISTORY_SHOWN = 60    # most past actions listed in a step prompt

# Said once per subtask in place of stopping, then the stop applies.
_STUCK_NUDGE = {
    "scroll_limit": (
        "STUCK: scrolling is not showing anything new. You have reached the "
        "end of the page text. Use a control from the list "
        "(a Next or page link if the list continues on another page), or say "
        "DONE if you have what the task needs."),
    "action_cycle": (
        "STUCK: you are repeating the same actions (see Actions so far) and "
        "the task is not moving forward. Do something different: another "
        "control, another page, or DONE if the task is already complete."),
    "dom_stagnant": (
        "STUCK: your last actions did not change the page. A number that "
        "failed is no longer on the page; pick from the current list below, "
        "or try a different approach."),
}
_VERB_NAMES = {"click": "CLICK", "type_text": "TYPE", "select": "SELECT",
               "scroll": "SCROLL", "navigate": "NAVIGATE", "go_back": "BACK",
               "press_key": "PRESS", "hover": "HOVER"}
_QUESTION_START = re.compile(r"^(?:what|what's|how|when|who|which|where|tell|give|show|list|find out|report)\b", re.I)


def _requires_state_change(instruction: str) -> bool:
    """True when the instruction asks the agent to act, not merely to read.

    Word-boundary matched so "search for" does not fire on "research", and
    "post" does not fire on "postcode".
    """
    text = (instruction or "").lower()
    # A sentence that asks for information is not an action, even when it
    # names a control: "Tell me how many Delete buttons there are" (2026-11-05,
    # the guard rejected the right answer and the model wandered for 21 steps).
    sentences = [s.strip() for s in re.split(r"[.?!;\n]+", text)]
    for sentence in sentences:
        if not sentence or _QUESTION_START.match(sentence):
            continue
        for verb in _ACTION_VERBS:
            lead = _IMPERATIVE_LEAD if verb in _NOUN_VERBS else r"\b"
            if re.search(rf"{lead}{re.escape(verb)}\b", sentence):
                return True
    return False


_LIST_TOTAL = re.compile(
    r"\b\d[\d,]*\s+records?\s+found\b"
    r"|\b(?:items?|results?|showing)\s+\d[\d,]*\s*(?:-|to|–)\s*\d[\d,]*\s+of\s+\d[\d,]*\b"
    r"|\bpage\s+\d+\s+of\s+\d+\b", re.I)
_PAGER_LINE = re.compile(r'\]\s+(?:link|button)\s+"([^"]+)"(.*)$', re.M)


def _list_continues(page_text: str) -> str:
    """The page's own words for a list that runs past this page, or "".

    Needs both: a stated total ("94 records found", "Items 1-12 of 54") and
    an enabled control to another page (Next, Page 2, "2").
    """
    m = _LIST_TOTAL.search(page_text or "")
    if not m:
        return ""
    from fantoma.dom.accessibility import is_paging_control
    for name, rest in _PAGER_LINE.findall(page_text):
        if "disabled" in rest.lower():
            continue
        if is_paging_control({"role": "link", "name": name}) and not re.fullmatch(
                r"(?:page\s+)?(?:previous|prev|first|newer|1)", name.strip(), re.I):
            return m.group(0)
    return ""


def _same_site_scheme(url: str, current_url: str) -> str:
    """An address on the site already open keeps that site's scheme.

    Models write https:// from habit. On a site served over plain http (a
    local or staging copy) that address does not load, and the step is lost.
    """
    try:
        a, b = urlparse(url), urlparse(current_url)
        if (a.hostname and a.hostname == b.hostname and a.port == b.port
                and a.scheme != b.scheme and b.scheme in ("http", "https")):
            return b.scheme + url[len(a.scheme):]
    except Exception:
        pass
    return url


# Parts of the page text after the first are this many times longer: the
# first is kept short because every step pays for it, a later one is only
# shown to a model that asked to read on.
_READ_FACTOR = 3


def _digest_parts(content: str, limit: int) -> list:
    """The page's own words, cut into parts on line ends.

    Links and buttons are left out (the element list has them, numbered) and
    so are the header lines. What is left is what a person reads on the page:
    table rows, totals, "Items 1 to 10 of 37", messages.
    """
    if not isinstance(content, str) or not content or limit <= 0:
        return []
    body = content.split("Page content:", 1)[-1]
    parts, cur, size = [], [], 0
    for line in body.split("\n"):
        t = line.strip()
        if not t or t.startswith(("link: ", "button: ")):
            continue
        room = limit * (_READ_FACTOR if parts else 1)
        while len(t) > room:               # one line longer than a whole part
            if cur:
                parts.append("\n".join(cur))
                cur, size = [], 0
                room = limit * _READ_FACTOR
            parts.append(t[:room])
            t = t[room:]
            room = limit * _READ_FACTOR
        if cur and size + len(t) + 1 > room:
            parts.append("\n".join(cur))
            cur, size = [], 0
        if t:
            cur.append(t)
            size += len(t) + 1
    if cur:
        parts.append("\n".join(cur))
    return parts


def _page_digest(content: str, limit: int, part: int = 0) -> str:
    """One part of the page text for the step prompt, with where it sits.

    A long page (a thread with 137 comments) used to show its first 3,000
    characters and nothing else, whatever the model did: SCROLL moved the
    browser and the text stayed put. SCROLL now moves through the parts.
    """
    parts = _digest_parts(content, limit)
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    part = max(0, min(part, len(parts) - 1))
    head = f"(part {part + 1} of {len(parts)} of the page text)\n" if part else ""
    if part < len(parts) - 1:
        tail = (f"\n... (the page has more text: this is part {part + 1} of "
                f"{len(parts)}, SCROLL down shows the next part)")
    else:
        tail = "\n(end of the page text)"
    return head + parts[part] + tail


def _barred_target(fantoma, action_type: str, params: dict) -> str:
    """Host of the link a click is aimed at, when the site rules refuse it.

    A forum post's title often links to the article it is about. With the
    run held to the forum's own site that click does nothing, and the model
    was told only "nothing on the page changed" and clicked it five times.
    """
    if action_type != "click" or "element_id" not in params:
        return ""
    try:
        el = fantoma._dom._element(params["element_id"]) or {}
        url = el.get("_url") or ""
        policy = getattr(fantoma._engine, "domain_policy", None)
        if not url or policy is None or not policy.active:
            return ""
        full = urljoin(fantoma._engine.get_page().url, url)
        if policy.permits(full):
            return ""
        return urlparse(full).hostname or ""
    except Exception:
        return ""


def _short_url(url: str) -> str:
    """Path and query of a URL, for the action record."""
    try:
        u = urlparse(url)
        tail = u.path + (f"?{u.query}" if u.query else "")
    except Exception:
        tail = url or ""
    return tail if len(tail) <= 90 else tail[:87] + "..."


MODE_MAP = Planner.MODE_MAP


@dataclass
class NavigatorResult:
    status: str         # "done" | "stagnant" | "failed" | "max_steps" | "blocked"
    data: str
    steps_taken: int
    steps_detail: list
    final_url: str
    failure_reason: str = ""    # "scroll_limit" | "action_cycle" | "dom_stagnant" | "rate_limit" | "login_wall" | "captcha" | "domain_drift" | "llm_empty" | "done_unverified"
    last_actions: list = None   # last 5 actions before stop
    is_placeholder: bool = False  # True when `data` is a synthetic status line, not real extracted content
    replay_steps: list = None   # successful actions as {action, role, name, value} for the action cache (None = not cacheable)


# Fixed for the whole run: no subtask text, date, URL or step number in here,
# so a server that caches prompt prefixes reuses it on every step (and across
# subtasks). The subtask, the date and the page follow in the user message.
NAVIGATOR_SYSTEM = """\
You control a browser to complete one specific task. The user message gives
the subtask, what counts as done, today's date and the current page.

Pick 1-5 actions (one per line):
CLICK [number]
TYPE [number] "text"
SELECT [number] "option"
HOVER [number]
SCROLL down|up
NAVIGATE https://...
BACK
PRESS Enter
NOTE "a fact from this page worth keeping"
DONE

Rules:
- Match [number] to the element list shown below.
- The element list is taken from the whole page, not only the part on
  screen. Content shows the page text one part at a time: when it ends with
  "the page has more text", SCROLL down shows the next part. NOTE what you
  need from a part before you scroll on.
- A menu whose entries show only while the mouse rests on its heading is
  opened with HOVER on that heading; the entries are listed on the next step.
- When a list continues on other pages (Next, Page 2, a results-per-page
  choice), use those controls to see the rest before you answer.
- You see one page at a time. When the task needs facts from more than one
  page (a count over several pages, a comparison), write each page's facts
  with NOTE before leaving it. Your notes are shown on every later step and
  are used for the final answer.
- "Actions so far" is what you have already done. Do not repeat an action
  that did not help; choose a different control.
- When several controls share a name, each shows the item it belongs to as
  (in: ...). To act on a specific item, pick the [number] whose (in: ...)
  names that item. Do NOT pick the first matching control -- that is a
  different item. This hint is inferred from page order and can be wrong,
  so prefer a control whose own name already identifies the item.
- Do what the task asks and nothing in its place. When the site does not
  offer that action (the item can no longer be changed, there is no such
  option), do not carry out a similar one instead: NOTE that it is not
  possible and why, then say DONE.
- When the task names a place to work in (a forum, a category, a store, an
  account), use exactly that one. Do not post or change things in a
  different or default one; if the named one does not exist, NOTE that.
- When the task says where to act from ("from the page of the top post",
  "on the order's page"), go to that page and use the control there, even
  when the same control also appears on another page.
- A button that acts on a whole group (Reorder, Add all to cart, Select
  all, Mass action) is not a way to act on one item of that group. Open
  the item itself and use its own control.
- Before you save a change, check the page shows the item the task names
  (its name, number or title). Editing the wrong item is worse than none.
- To fill a form: TYPE each field, then CLICK submit, all in one response.
- After typing in a search field, add PRESS Enter.
- BACK returns to the previous page (use when current page is a dead end).
- NAVIGATE, BACK, and DONE end the sequence.
- Read the Content section first -- if it contains the answer, say DONE immediately.
- Reply with ONLY action lines, nothing else.
- """ + UNTRUSTED_NOTE + """

Before saying DONE, verify:
- The user's asked-for values have evidence in the current page or in prior data.
- If you typed text into any field during this subtask, you MUST also press
  Enter on it OR click a submit/search button before saying DONE. Typed text
  that is never submitted is incomplete -- the page state has not changed.
- If you are on a Google or Bing search results page and the user wants a
  specific resource (a product page, a course page, an article, a hotel),
  CLICK the first organic result whose title contains your task keywords.
  Never say DONE on a search results page unless the task is to LIST the
  search results themselves.
- If no evidence supports the goal, do NOT say DONE. Take more actions instead.\
"""

def navigator_task_block(instruction: str, done_when: str, whole_task: str = "") -> str:
    """Per-task part of the step prompt: subtask, done condition and the date.

    A planned step is one slice of the task, written by a model that may
    have shortened it. The whole task goes above it so the names and any
    quoted wording are there to copy.
    """
    whole = (whole_task or "").strip()
    head = ""
    if whole and whole != (instruction or "").strip():
        head = (f"Whole task (do only the subtask below; take exact names and "
                f"quoted wording from here): {whole}\n")
    return f"{head}Subtask: {instruction}\nDone when: {done_when}\n{today_line()}"


EXTRACT_ON_DONE = """\
You are extracting the answer from a web page.

Rules:
- Give the ACTUAL answer with specific data (names, numbers, dates, URLs).
- NEVER give instructions like "to find X, do Y". The answer must contain the data itself.
- If the page contains partial information, extract what is available.
- Address every criterion in the task explicitly.
- If information is not on the page, say exactly what is missing.
- When the task sets conditions (a date, a status, a price range, a name)
  and nothing shown meets all of them, say that no item matches. Never give
  the nearest item that meets only some conditions as if it were the answer.
- Report every relevant value that appears in the page content below. Titles, prices, dates, specs, pronunciations, descriptions — extract and state them, paraphrasing naturally where that reads better than a raw quote.
- Do not invent values from general knowledge that are not in the page content. If a specific asked-for value is genuinely absent from the page, note which value is missing — never default to "not on page" when the page actually contains the answer.
- When notes from earlier pages are given, use them together with the page content. An answer that spans several pages (a count, a total, a list) needs both.
- "Actions already carried out" lists what was done in the browser for this task, each with its result. When the task asks for something to be done (post, send, set, change, vote, open), the work is those actions: say what was done and what the page now shows. Never answer that you cannot click or act, and never treat a post, order or change made by those actions as someone else's.
- """ + UNTRUSTED_NOTE


def _norm_url(url: str) -> str:
    """Strip fragment, query, and trailing slash for revisit comparison."""
    u = (url or "").split("#")[0].split("?")[0].rstrip("/")
    return u.lower()


# An echoed outcome mark at the end of an action line: after a closing quote
# or bracket, with no further quote behind it (so text that merely contains
# "->" inside its quotes is left alone).
_OUTCOME_ECHO = re.compile(r'(?<=["\'\]])\s*->\s*(?:OK|FAILED|nothing happened)\b[^"\']*$',
                           re.IGNORECASE)


# An action that names its control the way "Actions so far" does
# (CLICK button "Post") instead of by number.
_NAMED_ACTION = re.compile(
    r'(CLICK|TYPE|SELECT|HOVER)\s+([a-z]+)\s+"([^"]+)"(.*)$', re.IGNORECASE)


def _number_named(line: str, dom) -> str:
    """Rewrite `VERB role "name" ...` as `VERB [n] ...` when exactly one
    listed control has that role and name; otherwise leave the line alone."""
    m = _NAMED_ACTION.match(line)
    if not m or dom is None:
        return line
    role, name = m.group(2).lower(), m.group(3)
    hits = [i for i, el in enumerate(getattr(dom, "_last_interactive", []) or [])
            if el.get("role", "") == role and el.get("name", "") == name]
    if len(hits) != 1:
        return line
    el = dom._last_interactive[hits[0]]
    return f"{m.group(1)} [{el['index'] if 'index' in el else hits[0]}]{m.group(4)}"


def _parse_actions(raw: str, dom=None) -> list[tuple[str, dict]]:
    """Parse LLM response into (action_type, params) tuples.

    `dom`, when given, lets a control named by role and name stand in for
    its number."""
    results = []
    for line in (raw or "").strip().split("\n"):
        line = line.strip()
        if not line:
            continue
        # A model that copies the look of "Actions so far" ends its own line
        # with the outcome mark (TYPE [62] "text" -> OK). The mark was typed
        # into the field, quotes and all.
        line = _OUTCOME_ECHO.sub("", line)
        line = _number_named(line, dom)

        if line[:6].upper() == "WEBMCP":
            from fantoma.webmcp import parse_action_line
            parsed = parse_action_line(line)
            if parsed:
                results.append(parsed)
                break  # the page may change; look again
            continue

        m = re.match(r'CLICK\s*\[?(\d+)\]?', line, re.IGNORECASE)
        if m:
            results.append(("click", {"element_id": int(m.group(1))}))
            if len(results) >= 5:
                break
            continue

        # Quoted TYPE — match the closing quote to the opener so apostrophes
        # inside the text (it's, O'Brien) are not truncated at the first quote.
        m = re.match(r'TYPE\s*\[?(\d+)\]?\s*(["\'])(.+?)\2\s*$', line, re.IGNORECASE)
        if m:
            results.append(("type_text", {"element_id": int(m.group(1)), "text": m.group(3)}))
            if len(results) >= 5:
                break
            continue

        # Unquoted TYPE — weak models routinely omit the quotes. Without this
        # the line falls through to the [N] catch-all and becomes a wrong CLICK
        # on the input field, corrupting the trajectory while looking successful.
        m = re.match(r'TYPE\s*\[?(\d+)\]?\s+(.+?)\s*$', line, re.IGNORECASE)
        if m:
            results.append(("type_text", {"element_id": int(m.group(1)), "text": m.group(2)}))
            if len(results) >= 5:
                break
            continue

        m = re.match(r'SELECT\s*\[?(\d+)\]?\s*["\'](.+?)["\']', line, re.IGNORECASE)
        if m:
            results.append(("select", {"element_id": int(m.group(1)), "value": m.group(2)}))
            if len(results) >= 5:
                break
            continue

        m = re.match(r'HOVER\s*\[?(\d+)\]?', line, re.IGNORECASE)
        if m:
            results.append(("hover", {"element_id": int(m.group(1))}))
            if len(results) >= 5:
                break
            continue

        m = re.match(r'NOTE\s*:?\s*(.+?)\s*$', line, re.IGNORECASE)
        if m:
            text = m.group(1).strip()
            if len(text) >= 2 and text[0] in "\"'" and text[-1] == text[0]:
                text = text[1:-1]
            if text:
                results.append(("note", {"text": text}))
                if len(results) >= 5:
                    break
            continue

        m = re.match(r'SCROLL\s*(UP|DOWN)', line, re.IGNORECASE)
        if m:
            results.append(("scroll", {"direction": m.group(1).lower()}))
            if len(results) >= 5:
                break
            continue

        m = re.match(r'NAVIGATE\s+["\']?(https?://\S+?)["\']?\s*$', line, re.IGNORECASE)
        if m:
            # Strip trailing sentence punctuation the model may append.
            url = m.group(1).rstrip('.,;)]')
            results.append(("navigate", {"url": url}))
            break

        if re.match(r'BACK\b', line, re.IGNORECASE):
            results.append(("go_back", {}))
            break

        m = re.match(r'PRESS\s+(\w+)', line, re.IGNORECASE)
        if m:
            results.append(("press_key", {"key": m.group(1)}))
            if len(results) >= 5:
                break
            continue

        # Full-match only (optional trailing . or !). A prefix match fired on
        # any line starting with "done" — including the prompt's own
        # "done_when:" field echoed back by a weak model — ending the subtask
        # prematurely and triggering a wrong answer extraction.
        if re.fullmatch(r'DONE[.!]?', line, re.IGNORECASE):
            results.append(("done", {}))
            break

        # A malformed TYPE/SELECT line must not degrade into a CLICK on the
        # field via the catch-all below.
        if re.match(r'(TYPE|SELECT)\b', line, re.IGNORECASE):
            continue

        m = re.search(r'\[(\d+)\]', line)
        if m:
            results.append(("click", {"element_id": int(m.group(1))}))
            if len(results) >= 5:
                break

    return results


class Navigator:
    """Executes a single subtask against the browser."""

    def execute(self, subtask: Subtask, fantoma, llm, tracker: StateTracker,
                max_steps: int = 15, start_domain: str = "",
                sensitive_data: dict = None, deadline: float = None,
                target: str = "", spec=None, history: list = None,
                notes: list = None, whole_task: str = "") -> NavigatorResult:
        """Run one subtask.

        history and notes are lists the caller owns and passes to every
        subtask of one run: the record of actions taken and the facts the
        model chose to keep. Each step shows both, so a later page (or a
        later subtask) knows what was done and found before it.
        """
        self._meter = StepMeter()
        self._notes = notes if isinstance(notes, list) else []
        self._history = history if isinstance(history, list) else []
        self._whole_task = whole_task or ""
        try:
            return self._execute(subtask, fantoma, llm, tracker, max_steps,
                                 start_domain, sensitive_data, deadline,
                                 target, spec)
        finally:
            self._meter.flush()
            # Disarm the step cache so later callers read the live page.
            end = getattr(getattr(fantoma, "_dom", None), "end_step", None)
            if callable(end):
                end()

    def _execute(
        self,
        subtask: Subtask,
        fantoma,
        llm,
        tracker: StateTracker,
        max_steps: int = 15,
        start_domain: str = "",
        sensitive_data: dict = None,
        deadline: float = None,
        target: str = "",
        spec=None,
    ) -> NavigatorResult:
        steps_detail = []
        # Element numbers are stable within a task. A new task starts a new
        # numbering, so nothing from an earlier task can be quoted by mistake.
        reset_refs = getattr(fantoma._dom, "reset_refs", None)
        if callable(reset_refs):
            reset_refs()
        store = SecretStore.from_any(sensitive_data)
        self._secrets = store  # read by _extract_answer to mask page text
        dom_mode = MODE_MAP.get(subtask.mode, "navigate")
        # Orchestrator-injected fallback subtasks (the Google search escape
        # hatch) legitimately leave the start domain. Disable drift detection
        # for them — otherwise their first NAVIGATE to google.com trips the
        # guard and the fallback is consumed without ever running.
        if getattr(subtask, "allow_cross_domain", False):
            start_domain = ""
        change_line = "First step"
        last_content = ""
        replay_steps = []     # successful actions captured for the action cache
        replay_ok = True      # cleared if an element action has no resolvable signature
        empty_streak = 0  # consecutive empty/unparseable LLM responses
        visited_urls = set()       # pages seen this subtask
        nav_loop_targets = {}      # how often we've bounced back to an already-seen URL
        text_part = {}             # address -> which part of the page text is shown
        # Premature-DONE guard state. requires_action is decided once from the
        # instruction; state_changed flips when an action that can actually
        # alter the page succeeds.
        # Judge only what is left to do. The fast path appends "(Already
        # done, do not repeat: clicked 'Remove'; ...)" and that note named the
        # verbs it had already carried out, so DONE was refused for work that
        # was finished (dynamic-controls, 2026-11-05).
        requires_action = _requires_state_change(
            (subtask.instruction or "").split("\n(Already done", 1)[0])
        state_changed = False
        done_rejections = 0
        blind_done_held = False  # a DONE sent with actions is held back once per run
        last_edit, last_edit_url = 0.0, ""   # when a field was last typed into or set
        unsaved_held = False     # a DONE after an unsaved edit is held back once per run
        partial_held = False     # a DONE read off page 1 of a longer list, held back once
        aria = ""
        no_submit = bool(_NO_SUBMIT.search(subtask.instruction or ""))
        checker_unmet = ""   # last NO from the fresh-context checker, cleared on YES
        nudge = ""
        notes, history = self._notes, self._history
        warned = set()       # stop reasons already answered with a nudge
        # What the agent is shown each step (see ExtractionConfig). Read
        # defensively: callers and tests hand in stand-in browser objects.
        ext_cfg = getattr(getattr(fantoma, "config", None), "extraction", None)
        agent_cap = getattr(ext_cfg, "agent_max_elements", None)
        agent_cap = agent_cap if isinstance(agent_cap, int) and agent_cap > 0 else None
        text_cap = getattr(ext_cfg, "agent_page_text", None)
        text_cap = text_cap if isinstance(text_cap, int) and text_cap > 0 else 0

        for step_num in range(1, max_steps + 1):
            # Wall-clock guard — a slow LLM can blow the time budget long before
            # the step budget. Stop and extract whatever the page has.
            if deadline and time.monotonic() > deadline:
                log.info("Wall-clock deadline exceeded at step %d", step_num)
                data = self._extract_answer(subtask, fantoma, llm)
                return NavigatorResult(
                    status="timeout", data=data or "Deadline exceeded",
                    steps_taken=step_num, steps_detail=steps_detail,
                    final_url=fantoma._engine.get_page().url,
                    failure_reason="timeout",
                    last_actions=[s["action"] for s in steps_detail[-5:]],
                    is_placeholder=not bool(data),
                    replay_steps=replay_steps if replay_ok else None,
                )

            # Browser liveness check — if the Playwright driver crashed (e.g. a
            # Node.js TypeError in the Firefox backend), page.url raises. Catch
            # it here so the loop exits cleanly rather than spinning until
            # engine.stop() is called and hangs on the dead process.
            try:
                page = fantoma._engine.get_page()
                current_url = page.url
            except Exception as e:
                log.warning("Browser connection lost at step %d: %s", step_num, e)
                tail = [s["action"] for s in steps_detail[-5:]]
                return NavigatorResult(
                    status="failed",
                    data="Browser connection lost",
                    steps_taken=step_num,
                    steps_detail=steps_detail,
                    final_url="",
                    failure_reason="browser_crashed",
                    last_actions=tail,
                    is_placeholder=True,
                )
            visited_urls.add(_norm_url(current_url))

            self._meter.start(step_num)

            # One ARIA read per step, shared by the before-snapshot used for
            # the change_line diff, the element list and the content summary.
            # Invalidated after every action below.
            step_snap = fantoma._dom.begin_step(page, turn=True)
            snap_before = aria_snapshot(page, step_snap)

            # Get filtered DOM
            if agent_cap:
                aria = fantoma._dom.extract(page, task=subtask.instruction, mode=dom_mode,
                                            max_elements=agent_cap, dom_order=True)
            else:
                aria = fantoma._dom.extract(page, task=subtask.instruction, mode=dom_mode)
            aria = store.mask(aria, current_url)
            usable = store.names_for(current_url)

            # Get page content for state tracking, and the page's own words
            # for the prompt. Same shared read, so no extra trip to the page.
            digest = ""
            part_key, parts_n = _norm_url(current_url), 1
            try:
                full_content = fantoma._dom.extract_content(page)
                last_content = full_content[:800]
                if dom_mode != "content":
                    parts_n = max(1, len(_digest_parts(full_content, text_cap)))
                    text_part[part_key] = min(text_part.get(part_key, 0), parts_n - 1)
                    digest = store.mask(_page_digest(
                        full_content, text_cap, text_part[part_key]), current_url)
            except Exception:
                last_content = ""
            if dom_mode != "content":
                closed = closed_menu_links(page, subtask.instruction)
                if closed:
                    aria += ("\n\nIn a closed menu on this page (NAVIGATE to the "
                             "address to open it):\n" + "\n".join(
                                 f"- {path}: {href}" for path, href in closed))
            if digest:
                aria = f"{aria}\n\nContent:\n{digest}"

            # Build prompt
            system = NAVIGATOR_SYSTEM
            task_block = navigator_task_block(subtask.instruction, subtask.done_when,
                                              getattr(self, "_whole_task", ""))
            prefix = f"{nudge}\n\n" if nudge else ""
            nudge = ""  # shown once; the model gets a fresh look at the page
            # Only the placeholders usable on this site are named; secrets
            # scoped to other sites are not listed at all.
            secrets_line = ("Secrets you may type here: "
                            + ", ".join(f"<secret:{n}>" for n in usable) + "\n\n") if usable else ""
            # Order: task, per-step notes, WebMCP tools, page last.
            webmcp_block = ""
            if getattr(fantoma, "_webmcp", False) is True:
                webmcp_block = fantoma.webmcp_prompt()
                webmcp_block = store.mask(webmcp_block, current_url)
            # Notes, then the record of actions: both only ever grow at the
            # end, so the prompt cache holds up to the newest line.
            memory = ""
            if notes:
                memory += "Notes you took:\n" + "\n".join(f"- {n}" for n in notes) + "\n\n"
            if history:
                first = max(0, len(history) - _HISTORY_SHOWN)
                memory += ("Actions so far:\n" + "\n".join(
                    f"{first + k + 1}. {h}" for k, h in enumerate(history[first:])) + "\n\n")
            user_msg = (f"{task_block}\n\n{memory}{prefix}{secrets_line}Change: {change_line}\n"
                        f"{webmcp_block}\nPage ({current_url}):\n"
                        f"{wrap_untrusted(aria, current_url)}")

            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": user_msg},
            ]
            self._meter.prompt_chars = len(system) + len(user_msg)

            raw = llm.chat(messages, max_tokens=_STEP_TOKENS)
            actions = _parse_actions(raw, getattr(fantoma, "_dom", None)) if raw else []
            if _LOG_RAW:
                log.info("LLM raw (%d chars, %d actions): %r", len(raw or ""),
                         len(actions), store.mask(raw or "", current_url)[:600])

            # Track consecutive empty/unparseable responses. After 2 in a row,
            # bail out with failure_reason="llm_empty" so the orchestrator
            # can replan or escalate to a stronger model.
            if not actions:
                empty_streak += 1
                log.info("Empty/unparseable LLM response (streak=%d)", empty_streak)
                if empty_streak >= 2:
                    return NavigatorResult(
                        status="failed",
                        data="LLM produced no parseable actions",
                        steps_taken=step_num,
                        steps_detail=steps_detail,
                        final_url=current_url,
                        failure_reason="llm_empty",
                        last_actions=[s["action"] for s in steps_detail[-5:]],
                        is_placeholder=True,
                    )
                continue
            empty_streak = 0

            # A reading step is shown the page as text, with no numbered
            # controls. A reply that names a control anyway (the report needs
            # its period changed, the table its next page) points at something
            # the model never saw: nothing is run, and from the next step on
            # the controls are listed so the model can pick the real one.
            if dom_mode == "content" and any(
                    "element_id" in (p or {}) for _, p in actions):
                dom_mode = "navigate"
                log.info("Reading view left at step %d: the model asked for a control",
                         step_num)
                nudge = ("NOT DONE: this page was shown to you as text only, so the "
                         "control you named was not on your list and nothing was "
                         "clicked or typed. The page's controls are listed with "
                         "numbers below. Choose again from that list.")
                continue

            stale = set()   # positions in `actions` whose target is gone
            gone_at = None  # the first of them, when its control vanished
            batch_start = len(steps_detail)
            for pos, (action_type, params) in enumerate(actions):
                if pos in stale:
                    # Said once, or the model believes the whole reply ran.
                    if pos == gone_at:
                        history.append(
                            f"{_VERB_NAMES.get(action_type, action_type.upper())} "
                            f"[{params.get('element_id')}] -> NOT DONE: that control went "
                            "away after the action before it. Nothing after it in the "
                            "same reply was run either")
                    continue
                if action_type == "done":
                    # DONE written in the same reply as a click or typing is a
                    # guess: the model never saw what that action did. On a
                    # forum it replied "CLICK sort menu; NOTE need to switch
                    # to Top; DONE" and the run ended with the menu open and
                    # nothing voted (WebArena forum 717, 2026-12-09). Show it
                    # the page once before taking the DONE.
                    acted = [d for d in steps_detail[batch_start:]
                             if d.get("success") and not str(d.get("action", "")).startswith("note")]
                    # Its own one-off allowance: it must not use up the
                    # rejections the page checks below rely on.
                    if requires_action and acted and not blind_done_held:
                        blind_done_held = True
                        log.info("Rejected DONE: sent in the same reply as %d action(s) "
                                 "whose result the model has not seen", len(acted))
                        nudge = ("NOT DONE YET: you said DONE in the same reply as an "
                                 "action, before seeing what it did. Here is the page "
                                 "now. If the whole task is finished, say DONE again; "
                                 "otherwise carry on.")
                        break
                    # A task that asks the agent to *do* something is not
                    # finished until something was actually done. Weak models
                    # routinely announce DONE on arriving at the right page —
                    # measured live: "add the backpack to the cart" reached the
                    # product listing and stopped, cart untouched. The prompt
                    # already asks the model to check this; prompts do not bind
                    # weak models, so the check lives here instead.
                    if (requires_action and not state_changed
                            and done_rejections < _MAX_DONE_REJECTIONS):
                        done_rejections += 1
                        log.info(
                            "Rejected DONE: task needs an action but none has "
                            "succeeded yet (rejection %d/%d)",
                            done_rejections, _MAX_DONE_REJECTIONS,
                        )
                        nudge = (
                            "NOT DONE: this task requires you to act on the page, "
                            "and no click, typing or selection has succeeded yet. "
                            "Find the control that performs the task and use it. "
                            "Only say DONE once the page reflects the change."
                        )
                        break  # abandon the rest of this batch, re-prompt

                    # An answer read off the first page of a longer list.
                    # "94 records found" over 20 rows and a Next button: the
                    # model counted or summed the rows it could see and
                    # answered (WebArena shop 124, 279, admin 289, 291,
                    # 2026-12-12). Held once: it may already have them all.
                    if not requires_action and not partial_held:
                        total = _list_continues(aria)
                        if total:
                            partial_held = True
                            log.info("Rejected DONE: list continues (%s)", total)
                            nudge = (f"NOT DONE YET: this page says \"{total}\" and has "
                                     "controls for more pages, so the rows you can see may "
                                     "not be the whole list. If your answer depends on the "
                                     "whole list, read the other pages (or raise the number "
                                     "shown per page) and keep NOTEs of each page first. If "
                                     "you already have every row you need, say DONE again.")
                            break

                    # Fields typed into and never saved. The model filled a
                    # form, read its own typing back off the page and said
                    # DONE; the site never got the change (WebArena shop
                    # admin 503, 539, 543, forum 596, 605, 2026-12-12). The
                    # page watcher notes every write the site accepts; none
                    # since the last edit, on the same page, means unsaved.
                    # Held once only: some tasks really are fill-only.
                    if (requires_action and last_edit and not unsaved_held and not no_submit
                            and not (spec is not None and spec.action == "search")):
                        from fantoma.browser.observer import last_write
                        pg = fantoma._engine.get_page()
                        if pg.url == last_edit_url and last_write(pg) < last_edit:
                            unsaved_held = True
                            log.info("Rejected DONE: fields edited but the site has "
                                     "accepted no save since")
                            nudge = ("NOT DONE YET: you changed fields on this page, but "
                                     "the site has not received a save since. If the task "
                                     "needs the change kept, press the page's Save, Submit, "
                                     "Post or Update button and check the result. If the "
                                     "task only asks to fill the form, say DONE again.")
                            break

                    # The model saying DONE is a claim; the page is the
                    # evidence. Both 7B and 14B models reported success on
                    # an untouched dropdown, an empty box and a rejected
                    # login. Tell the model what the page actually shows.
                    if (spec is not None and spec.is_state_changing
                            and done_rejections < _MAX_DONE_REJECTIONS):
                        verdict = self._check_done(spec, fantoma)
                        if verdict:
                            done_rejections += 1
                            log.info("Rejected DONE: %s", verdict)
                            nudge = (f"NOT DONE: {verdict}. Look at the page "
                                     "again and fix it before saying DONE.")
                            break

                    # Fresh-context check: a separate call that sees only the
                    # task, the actions and the page, not the run's reasoning.
                    if (requires_action and _step_checker.enabled()
                            and done_rejections < _MAX_DONE_REJECTIONS):
                        try:
                            st = fantoma.get_state()
                            ok, why = _step_checker.check_done(
                                subtask.instruction,
                                [d["action"] for d in steps_detail if d.get("success")],
                                st.get("aria_tree", ""), st.get("url", current_url), llm)
                        except Exception:
                            ok, why = True, ""
                        checker_unmet = "" if ok else (why or "page does not show the task done")
                        if not ok:
                            done_rejections += 1
                            nudge = (f"NOT DONE: an independent check of the page says "
                                     f"the task is not finished: {why} Fix it before "
                                     "saying DONE.")
                            break

                    # Retries are spent and the checker's last word was NO:
                    # report failure rather than a success nobody can vouch for.
                    if checker_unmet:
                        return NavigatorResult(
                            status="failed",
                            data=f"Unverified: {checker_unmet}",
                            steps_taken=step_num, steps_detail=steps_detail,
                            final_url=current_url,
                            failure_reason="done_unverified",
                            last_actions=[d["action"] for d in steps_detail[-5:]],
                            is_placeholder=True,
                        )

                    data = self._extract_answer(subtask, fantoma, llm)
                    return NavigatorResult(
                        status="done", data=data, steps_taken=step_num,
                        steps_detail=steps_detail, final_url=current_url,
                        replay_steps=replay_steps if replay_ok else None,
                    )

                # A note changes nothing on the page; it is kept and shown on
                # every later step, and handed to the final answer.
                if action_type == "note":
                    text = store.mask(params.get("text", ""), current_url)[:_NOTE_CHARS]
                    kept = _keep_note(notes, text)
                    log.info("Note (%s): %s", kept, text[:200])
                    if kept in ("same", "updated"):
                        nudge = ("That note is already saved. Take the next "
                                 "action, or say DONE.")
                    elif kept == "full":
                        nudge = ("Your notes are full. Work from the notes you "
                                 "have: take the next action, or say DONE.")
                    elif len(actions) == 1:
                        nudge = _NOTE_SAVED
                    steps_detail.append({
                        "step": step_num, "action": f"note({text[:120]!r})",
                        "success": True, "url": current_url,
                    })
                    # Counted as a step that left the page as it was, so a run
                    # of nothing but notes is caught like any other stall.
                    tracker.add(current_url, last_content, "note")
                    continue

                if action_type == "navigate":
                    try:
                        params["url"] = _same_site_scheme(
                            params.get("url", ""), fantoma._engine.get_page().url)
                    except Exception:
                        pass

                # Navigation-loop guard: if the model keeps bouncing back to a
                # page it already left (e.g. re-doing a login it already
                # completed), stop here WITHOUT navigating away — the current
                # page is the likely goal — and extract from it.
                # Going back to a list between its items is not a loop: a
                # return only counts when the run saw no new page and kept no
                # new note since the last return to the same address.
                if action_type == "navigate":
                    target = _norm_url(params.get("url", ""))
                    live_url = _norm_url(fantoma._engine.get_page().url)
                    if target and target in visited_urls and target != live_url:
                        seen = (len(visited_urls), tuple(notes))
                        count, before = nav_loop_targets.get(target, (0, None))
                        count = count + 1 if seen == before or before is None else 1
                        nav_loop_targets[target] = (count, seen)
                        if count >= 2:
                            log.info("Navigation loop to %s — stopping on current page", target)
                            data = self._extract_answer(subtask, fantoma, llm)
                            tail = [s["action"] for s in steps_detail[-5:]]
                            return NavigatorResult(
                                status="stagnant", data=data or "Navigation loop",
                                steps_taken=step_num, steps_detail=steps_detail,
                                final_url=fantoma._engine.get_page().url,
                                failure_reason="navigation_loop", last_actions=tail,
                                is_placeholder=not bool(data),
                                replay_steps=replay_steps if replay_ok else None,
                            )

                # Build the trace/log description from the MASKED params, before
                # re-substituting real secrets — so passwords and 2FA codes never
                # reach steps_detail or the log file (params still holds the
                # <secret:name> placeholders at this point).
                action_desc = f"{action_type}({params})"

                # The task names the item to act on, and the element list
                # already records which item each repeated control belongs
                # to, so the right control can be resolved here instead of
                # relying on the model to read a hint. Weak models take the
                # first match: asked for the Fleece Jacket, the agent added
                # the first product on the page. Correcting in code makes
                # that choice impossible rather than merely discouraged.
                if target and "element_id" in params:
                    try:
                        better = fantoma._dom.find_index_for_target(
                            params["element_id"], target)
                    except Exception:
                        better = None
                    if better is not None:
                        log.info(
                            "Retargeted %s from [%s] to [%s] for %r",
                            action_type, params["element_id"], better, target,
                        )
                        params["element_id"] = better

                # Capture a replayable signature + masked value BEFORE secret
                # substitution, so cached plans store the <secret:name>
                # placeholder, never the real credential.
                replay_sig = None
                if "element_id" in params:
                    try:
                        replay_sig = fantoma._dom.signature(params["element_id"])
                    except Exception:
                        replay_sig = None
                # Where a clicked link leads, when the session's site rules
                # will refuse it. Read before the click, while the number is
                # sure to mean this element.
                barred = _barred_target(fantoma, action_type, params)
                replay_value = (
                    params.get("text") or params.get("value")
                    or params.get("direction") or params.get("key")
                    or params.get("url")
                )
                # The same action in words, for "Actions so far". Built here,
                # while params still hold placeholders rather than secrets.
                hist = _VERB_NAMES.get(action_type, action_type.upper())
                if "element_id" in params:
                    try:
                        what = fantoma._dom.describe(params["element_id"])
                    except Exception:
                        what = ""
                    hist += f" {what}" if isinstance(what, str) and what else f" [{params['element_id']}]"
                if replay_value:
                    hist += (f' "{replay_value}"' if action_type in ("type_text", "select")
                             else f" {replay_value}")

                # Re-read the URL right now: a redirect since the step began
                # must not let a secret be typed on the wrong site.
                refused = []
                if "text" in params:
                    try:
                        fill_url = fantoma._engine.get_page().url
                    except Exception:
                        fill_url = ""
                    params["text"], refused = store.reveal(params["text"], fill_url)

                method = getattr(fantoma, action_type)
                try:
                    pre_action_url = fantoma._engine.get_page().url
                except Exception:
                    pre_action_url = ""
                if refused:
                    msg = refusal_message(refused)
                    log.warning("Action %s refused: %s", action_desc, msg)
                    result = {"success": False, "notes": [msg]}
                    outcome = "REFUSED"
                else:
                    fantoma._dom.invalidate()
                    try:
                        result = method(**params)
                        outcome = "OK" if result["success"] else "FAILED"
                    except Exception as e:
                        log.warning("Action %s failed: %s", action_desc, store.mask(str(e)))
                        result = {"success": False}
                        outcome = "ERROR"

                steps_detail.append({
                    "step": step_num, "action": action_desc,
                    "success": result.get("success", False),
                    "url": fantoma._engine.get_page().url,
                })

                # Capture the successful action for the cache. An element action
                # without a resolvable (role, name) can't be replayed safely, so
                # the whole plan is marked non-cacheable.
                if result.get("success", False):
                    if action_type in _STATE_CHANGING:
                        state_changed = True
                    if action_type in ("type_text", "select"):
                        last_edit, last_edit_url = time.monotonic(), fantoma._engine.get_page().url
                    needs_sig = "element_id" in params
                    if action_type == "webmcp_call":
                        replay_ok = False  # page tools are not replayable from a cache
                    valid_sig = isinstance(replay_sig, (tuple, list)) and len(replay_sig) == 2
                    if needs_sig and not valid_sig:
                        replay_ok = False
                    else:
                        rs = {"action": action_type, "role": "", "name": "", "value": replay_value}
                        if valid_sig:
                            rs["role"], rs["name"] = replay_sig
                        replay_steps.append(rs)

                # ARIA diff: snapshot after action and compare with step-start state.
                # Produces a semantic change summary the LLM already speaks
                # (role/name/value), replacing the raw MutationObserver output.
                structure_changed = False
                # The action may have changed the page: drop every cached read.
                fantoma._dom.invalidate()
                try:
                    snap_after = aria_snapshot(fantoma._engine.get_page(),
                                               fantoma._dom._snap_for(fantoma._engine.get_page()))
                    diff = aria_diff(snap_before, snap_after)
                    change_line = diff if diff else "No visible changes"
                    # Elements appearing or disappearing means the numbering the
                    # model was given no longer describes the page. A value
                    # changing does not — typing into a field leaves every
                    # element where it was, which is why the whole batch is not
                    # abandoned on any change at all.
                    structure_changed = set(snap_after) != set(snap_before)
                    snap_before = snap_after  # track across multi-action batches
                except Exception:
                    change_line = "No changes detected"
                act_notes = result.get("notes") if isinstance(result, dict) else None
                if act_notes:
                    change_line = f"{change_line} | " + " ".join(act_notes)

                # Element numbers used to be positions in a list that was
                # rebuilt on every read, so any action after a re-render acted
                # on whatever now sat at that number. Measured live: "add the
                # Fleece Jacket" fired two clicks on index 0; the first added
                # the jacket, the page re-rendered, and the second added a
                # different product. The whole rest of the batch was dropped.
                #
                # A number now follows the element it was given to (role, name
                # and position among look-alikes; see dom/refs.py), so each
                # queued action is checked on its own: it stays if its target
                # still resolves to exactly one element, and goes if the target
                # is gone or has become ambiguous. If the page itself changed
                # (new URL), nothing from the old page applies and all of the
                # rest go, as before.
                #
                # Playwright MCP and agent-browser both require a re-snapshot
                # before the next reference is used; Stagehand and Skyvern act
                # once per observation. Here a stale reference is re-checked
                # against the live page instead of being trusted or discarded.
                if structure_changed and action_type in _STATE_CHANGING:
                    queued = [(k, a) for k, a in enumerate(actions)
                              if k > pos and k not in stale]
                    if queued:
                        gone = self._screen_queue(fantoma, queued, stale, action_type,
                                                  pre_action_url)
                        if gone is not None and gone_at is None:
                            gone_at = gone

                # Update state tracker with the POST-action DOM content, not
                # the stale once-per-round snapshot. Using last_content here
                # made a multi-action batch (TYPE, TYPE, TYPE on a form — the
                # exact pattern the prompt recommends) write three identical
                # fingerprints and trip a false "dom_stagnant" abort on the
                # subtask's very first round.
                post_action_url = fantoma._engine.get_page().url
                try:
                    post_content = fantoma._dom.extract_content(
                        fantoma._engine.get_page()
                    )[:800]
                except Exception:
                    post_content = last_content
                # SCROLL moves through the parts of the page text. A scroll
                # that reached a new part is progress, so it is told apart
                # from one that had nowhere left to go.
                if (action_type == "scroll" and result.get("success")
                        and _norm_url(post_action_url) == part_key):
                    move = -1 if params.get("direction") == "up" else 1
                    text_part[part_key] = max(0, min(
                        text_part.get(part_key, 0) + move, parts_n - 1))
                    post_content = f"[part {text_part[part_key]}] {post_content}"
                # Record the action and what came of it.
                if _norm_url(post_action_url) != _norm_url(pre_action_url) or (
                        action_type in ("navigate", "go_back")):
                    hist += f" -> {outcome}, now on {_short_url(post_action_url)}"
                # Not said of typing: text in a field is not a page change,
                # and "nothing changed" after a good TYPE invites a retype.
                elif (outcome == "OK" and action_type != "type_text"
                        and change_line in ("No visible changes", "No changes detected")):
                    if barred:
                        hist += (f" -> nothing happened: this link leads to {barred}, "
                                 "a site this run may not open. Look for another "
                                 "control in the same row")
                    else:
                        hist += " -> OK, but nothing on the page changed"
                elif outcome != "OK" and act_notes:
                    hist += f" -> {outcome}: " + store.mask(" ".join(act_notes), post_action_url)[:160]
                else:
                    hist += f" -> {outcome}"
                history.append(hist)
                # The cycle detector compares actions with the element number
                # stripped, so four clicks on four different controls (add,
                # cart, checkout, continue) read as one action repeated and
                # ended every checkout journey at step 3 (measured 2026-11-05).
                # The element's role and name tell the clicks apart.
                if isinstance(replay_sig, (tuple, list)) and len(replay_sig) == 2:
                    track_desc = f"{action_type}[{replay_sig[0]}:{replay_sig[1]}]({replay_value or ''})"
                else:
                    track_desc = action_desc
                tracker.add(
                    post_action_url,
                    post_content,
                    f"{track_desc} -> {outcome}",
                )

                # Check domain drift immediately after every action, not just
                # at end-of-batch. A bait-click that redirects to a partner
                # site must break the remaining actions in the batch so we
                # don't keep interacting with the wrong domain.
                if self._is_domain_drift(post_action_url, start_domain):
                    log.info("Domain drift detected mid-batch: %s", post_action_url)
                    tail = [s["action"] for s in steps_detail[-5:]]
                    return NavigatorResult(
                        status="failed", data=f"Domain drift to {post_action_url}",
                        steps_taken=step_num, steps_detail=steps_detail,
                        final_url=post_action_url,
                        failure_reason="domain_drift", last_actions=tail,
                        is_placeholder=True,
                    )

                if not result.get("success", False):
                    break

            tail = [s["action"] for s in steps_detail[-5:]]

            # Check for blockers (rate limit, login wall, CAPTCHA)
            try:
                blocker = classify_blocker(fantoma._engine.get_page())
            except Exception:
                blocker = None
            if blocker:
                log.info("Blocker detected: %s (step %d)", blocker, step_num)
                data = self._extract_answer(subtask, fantoma, llm)
                return NavigatorResult(
                    status="blocked", data=data or f"Blocked: {blocker}",
                    steps_taken=step_num, steps_detail=steps_detail,
                    final_url=fantoma._engine.get_page().url,
                    failure_reason=blocker, last_actions=tail,
                    is_placeholder=not bool(data),
                )

            # Check stagnation
            should_stop, reason = tracker.should_stop()
            if should_stop and reason in _STUCK_NUDGE and reason not in warned:
                # Stopping here ended runs the model could still finish: two
                # scrolls on a page that does not grow, or two clicks on a
                # number that had gone, and the task was abandoned at step 4
                # (measured 2026-12-08). Say what is wrong once; if it
                # happens again the stop applies.
                warned.add(reason)
                nudge = _STUCK_NUDGE[reason]
                tracker.reset()
                log.info("Navigator stuck: %s (step %d), telling the model once",
                         reason, step_num)
                should_stop = False
            if should_stop:
                log.info("Navigator stopping: %s (step %d)", reason, step_num)
                data = self._extract_answer(subtask, fantoma, llm)
                return NavigatorResult(
                    status="stagnant", data=data or f"Stopped: {reason}",
                    steps_taken=step_num, steps_detail=steps_detail,
                    final_url=fantoma._engine.get_page().url,
                    failure_reason=reason, last_actions=tail,
                    is_placeholder=not bool(data),
                )

            # Check domain drift
            current_url = fantoma._engine.get_page().url
            if self._is_domain_drift(current_url, start_domain):
                log.info("Domain drift detected: %s", current_url)
                return NavigatorResult(
                    status="failed", data=f"Domain drift to {current_url}",
                    steps_taken=step_num, steps_detail=steps_detail,
                    final_url=current_url,
                    failure_reason="domain_drift", last_actions=tail,
                    is_placeholder=True,
                )

        # Extract whatever is on the page before giving up
        data = self._extract_answer(subtask, fantoma, llm)
        tail = [s["action"] for s in steps_detail[-5:]]
        return NavigatorResult(
            status="max_steps", data=data or "Step budget exhausted",
            steps_taken=max_steps, steps_detail=steps_detail,
            final_url=fantoma._engine.get_page().url,
            failure_reason="max_steps", last_actions=tail,
            is_placeholder=not bool(data),
        )

    @staticmethod
    def _screen_queue(fantoma, queued, stale: set, after: str, start_url: str):
        """After the page changed, mark queued actions whose target is gone.

        Everything queued behind a gone target goes with it: those actions
        were written on the understanding that it would run. Measured
        2026-12-09: a form's link field vanished, the batch carried on and
        submitted the form without the link. Returns the position of the
        first gone action (None if there is none) so the caller can tell
        the model.

        queued is a list of (position, (action_type, params)). Positions of
        actions to skip are added to `stale`. Actions with no element target
        (navigate, scroll, a bare key press) stay unless the page moved to a
        different URL, in which case everything queued for the old page goes.
        """
        page = fantoma._engine.get_page()
        try:
            moved = page_key(page.url) != page_key(start_url)
        except Exception:
            moved = True
        dropped = []
        gone_at = None
        for k, (kind, params) in queued:
            if moved:
                stale.add(k)
                dropped.append(f"{kind}[{params.get('element_id', '-')}] (new page)")
                continue
            if gone_at is not None:
                stale.add(k)
                dropped.append(f"{kind}[{params.get('element_id', '-')}] (behind a gone one)")
                continue
            if "element_id" not in params:
                continue
            n = params["element_id"]
            ok = False
            try:
                ok = fantoma._dom.can_resolve(page, n)
            except Exception:
                ok = False
            if not ok:
                stale.add(k)
                gone_at = k
                dropped.append(f"{kind}[{n}] (gone or ambiguous)")
        kept = len(queued) - len(dropped)
        log.info(
            "Page structure changed after %s: keeping %d queued action(s) whose "
            "target still resolves, dropping %d%s",
            after, kept, len(dropped),
            (": " + ", ".join(dropped)) if dropped else "")
        return gone_at

    @staticmethod
    def _check_done(spec, fantoma) -> str:
        """Why the page says the task is not done yet, or "" if it looks done."""
        from fantoma.task_spec import verify_outcome
        try:
            page = fantoma._engine.get_page()
            ok, reason = verify_outcome(spec, page.url, fantoma.get_state().get("aria_tree", ""))
        except Exception:
            return ""
        return "" if ok else reason

    def _extract_answer(self, subtask: Subtask, fantoma, llm) -> str:
        """Extract answer from current page when a subtask reaches a stop state.

        Uses raw body inner_text rather than the ARIA accessibility tree
        because answer extraction needs human-readable page content, not a
        navigation-oriented element list. `_dom.extract_content` frequently
        returned <200 chars of nav links for content pages (Wikipedia,
        Cambridge Dictionary), leaving the LLM with nothing to report.
        """
        try:
            page = fantoma._engine.get_page()
            # The whole page as Markdown, without text a person cannot see
            # (where planted instructions hide). Whole page rather than main
            # content only: answers live in sidebars and infoboxes too. Capped
            # at ~12k chars to fit a small model's context.
            rendered = page_to_markdown(page, main_only=False, include_links=False,
                                        max_chars=12000)
            body = rendered["markdown"] or aria_text_fallback(page)[:12000]
            from fantoma.dom.hidden_choices import hidden_choices
            chosen = hidden_choices(page)
            if chosen:
                body = "Chosen options:\n" + "\n".join(f"- {c}" for c in chosen) + "\n\n" + body
            body = getattr(self, "_secrets", SecretStore()).mask(body, page.url)
            title = rendered["title"]
            content = wrap_untrusted(f"Page title: {title}\nURL: {page.url}\n\n{body}", page.url)
            kept = getattr(self, "_notes", None) or []
            notes_block = ("Notes taken on earlier pages of this site:\n"
                           + wrap_untrusted("\n".join(f"- {n}" for n in kept), page.url)
                           + "\n\n") if kept else ""
            # What was done, with results. Without it a "do this" task reads
            # as a fresh request: a weaker model answered "I cannot click
            # buttons" over a post it had just made (measured 2026-12-09).
            done = [h for h in (getattr(self, "_history", None) or [])][-25:]
            if done:
                notes_block += ("Actions already carried out for this task:\n"
                                + wrap_untrusted("\n".join(done), page.url) + "\n\n")
            log.info(
                "Extract: body=%d chars title=%r url=%s",
                len(body), title[:80], page.url,
            )
            messages = [
                {"role": "system", "content": EXTRACT_ON_DONE},
                {"role": "user", "content": f"Task: {subtask.instruction}\n{today_line()}\n\n{notes_block}Page content:\n{content}"},
            ]
            answer = llm.chat(messages, max_tokens=1000) or ""
            log.info("Extract: answer=%d chars, preview=%r", len(answer), answer[:150])
            return answer
        except Exception as e:
            log.warning("Extract answer failed: %s", e)
            return ""

    @staticmethod
    def _is_domain_drift(current_url: str, start_domain: str) -> bool:
        """Check if current URL has drifted from the expected domain."""
        if not start_domain:
            return False
        try:
            current = urlparse(current_url).netloc.lower()
            start = start_domain.lower()
            # Allow subdomain matching: www.amazon.com matches amazon.com
            return not (current == start or current.endswith("." + start) or start.endswith("." + current))
        except Exception:
            return False
