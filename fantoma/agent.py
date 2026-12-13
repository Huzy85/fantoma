"""Fantoma Agent — convenience wrapper for vibe coders.

Provides run() — describe a task in English, the agent does it.
Delegates all browser operations to the Fantoma tool class.
"""
import ipaddress
import logging
import os
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote_plus, urlparse

from fantoma.dom.page_reads import safe_title
from fantoma.action_cache import ActionCache
from fantoma.browser_tool import Fantoma
from fantoma.llm.client import LLMClient
from fantoma.resilience.escalation import EscalationChain
from fantoma.planner import Planner, Subtask, Checkpoint
from fantoma.navigator import Navigator, NavigatorResult, _requires_state_change
from fantoma.state_tracker import StateTracker
from fantoma.task_spec import parse_task, verify_outcome
from fantoma.dom.page_reads import reset_stuck
from fantoma.prompt_parts import note_task
from fantoma.fast_path import run_fast_path, split_clauses, _QUESTION
from fantoma.secrets_scope import SecretStore, refusal_message
from fantoma.validator import validate_answer
from fantoma.netutil import is_private_address, is_private_name

log = logging.getLogger("fantoma")


def _dedup_urls(urls: list[str]) -> list[str]:
    """Return the URL trail with consecutive duplicates collapsed.

    Preserves order so the planner can see the real navigation path. Empty
    strings are dropped.
    """
    result = []
    prev = None
    for url in urls:
        if not url:
            continue
        if url != prev:
            result.append(url)
            prev = url
    return result


def _instruction_similar(a: str, b: str) -> bool:
    """Two subtask instructions are similar if their token sets share >60%.

    Used to detect when the planner keeps emitting the same broken subtask
    after replan. The planner cannot see its own history, so the agent loop
    has to enforce "do not repeat the broken approach" itself.
    """
    if not a or not b:
        return False
    norm = lambda s: set(re.findall(r"[a-z0-9]+", s.lower()))
    aw, bw = norm(a), norm(b)
    if not aw or not bw:
        return False
    return len(aw & bw) / max(len(aw), len(bw)) > 0.6


def _search_cannot_help(start_url, spec, task: str) -> bool:
    """True when searching the web for the task would be useless or unwanted."""
    if start_url:
        host = ""
        try:
            host = urlparse(start_url).hostname or ""
        except ValueError:
            pass
        if is_private_name(host):
            return True
        try:
            if is_private_address(ipaddress.ip_address(host)):
                return True
        except ValueError:
            pass
        if (spec is not None and spec.is_state_changing) or _requires_state_change(task):
            return True
    return False


def _google_fallback_subtasks(task: str) -> list[Subtask]:
    """Force a search-and-click-first-result plan when the planner is stuck.

    Used when subtask-cycle detection trips. Side-steps the LLM's apparent
    inability to escape a broken approach by hard-coding the most reliable
    web-task plan: search Google for the task, click the first result, read.
    """
    query = quote_plus(task[:200])
    return [
        Subtask(
            instruction=(
                f"Navigate directly to https://www.google.com/search?q={query} "
                f"and CLICK the first organic search result whose title matches "
                f"the task keywords."
            ),
            mode="find",
            done_when="Landed on a page that is relevant to the task (not a search results page).",
            allow_cross_domain=True,
        ),
        Subtask(
            instruction="Read the page content and extract every value the user asked for.",
            mode="read",
            done_when="The asked-for values are visible in the gathered data.",
            allow_cross_domain=True,
        ),
    ]


_PLACEHOLDER_PREFIXES = (
    "Stopped:",
    "Domain drift",
    "Blocked:",
    "LLM produced no parseable actions",
    "Step budget exhausted",
)


def _has_real_data(data: str | None) -> bool:
    """True if data contains a real answer, not a placeholder status line."""
    return bool(data and not data.startswith(_PLACEHOLDER_PREFIXES))


def _result_has_real_data(result: "NavigatorResult") -> bool:
    """True if a navigator result carries real extracted content.

    Prefers the structured is_placeholder flag over string sniffing; falls
    back to the prefix check for safety. Without this, placeholder status
    lines ("Step budget exhausted", "LLM produced no parseable actions")
    leaked into `completed` and were fed to the summariser as if they were
    real gathered facts.
    """
    if getattr(result, "is_placeholder", False):
        return False
    return _has_real_data(result.data)


_DIALOG_WORDS = r"(?:dialog|dialogue|alert|confirm(?:ation)?(?: box)?|pop-?up|prompt)"


def _read_only(remainder: str) -> bool:
    """True when what the fast path left over asks only for information."""
    clauses = [c for c in split_clauses(remainder or "") if c.strip()]
    # "Tell me what the checkout page asks for" names a page, not a step.
    return bool(clauses) and all(_QUESTION.match(c) or not _requires_state_change(c)
                                 for c in clauses)


def _dialog_policy_for(task: str) -> str | None:
    """"accept"/"dismiss" when the task says how to answer a dialog, else None."""
    low = (task or "").lower()
    accept = rf"\b(?:accept|confirm|ok|press ok|click ok|approve)\b[^.]*\b{_DIALOG_WORDS}\b|\b{_DIALOG_WORDS}\b[^.]*\b(?:accept|confirm|press ok|click ok|approve)\b"
    dismiss = rf"\b(?:dismiss|cancel|decline|reject|close)\b[^.]*\b{_DIALOG_WORDS}\b|\b{_DIALOG_WORDS}\b[^.]*\b(?:dismiss|cancel|decline|reject)\b"
    if re.search(accept, low):
        return "accept"
    if re.search(dismiss, low):
        return "dismiss"
    return None


def _build_phase1_context(result: NavigatorResult) -> dict:
    """Extract context from Phase 1's NavigatorResult for Phase 2 handover."""
    return {
        "visited_urls": [s.get("url", "") for s in result.steps_detail if s.get("url")],
        "steps_taken": result.steps_taken,
        "partial_data": result.data if _result_has_real_data(result) else None,
        "final_url": result.final_url,
        "failure_reason": result.failure_reason,
        "last_actions": result.last_actions,
    }


@dataclass
class AgentResult:
    """Result of an agent.run() call."""
    success: bool
    data: Any = None
    steps_taken: int = 0
    steps_detail: list = None
    error: str = ""
    tokens_used: int = 0
    escalations: int = 0
    validated: bool = None   # None = not validated, True = passed, False = failed
    # Where the browser actually ended up. Without this a caller can only read
    # what the agent *says* it did, never check it — which is how a run that
    # read the wrong page still looks like a success.
    final_url: str = ""
    final_title: str = ""
    # Independent check of the finished page against the parsed task. Without
    # it, "did it work" is answered by the agent describing its own work.
    verified: bool = None
    verify_reason: str = ""


class Agent:
    """Convenience wrapper — describe a task, the agent does it.

    Usage:
        agent = Agent(llm_url="http://localhost:8080/v1")
        result = agent.run("Go to HN and find the top post about AI")
    """

    def __init__(
        self,
        llm_url: str = "http://localhost:8080/v1",
        api_key: str = "",
        model: str = "auto",
        escalation: list[str] = None,
        escalation_keys: list[str] = None,
        escalation_models: list[str] = None,
        max_steps: int = 50,
        flat_budget: int = 20,
        sensitive_data: dict = None,
        action_cache: bool = True,
        validate: bool = None,
        fast_path: bool = True,
        **kwargs,
    ):
        self.fantoma = Fantoma(llm_url=llm_url, api_key=api_key, model=model, **kwargs)
        self._max_steps = max_steps
        self._flat_budget = min(flat_budget, max_steps)
        self._sensitive_data = sensitive_data or {}
        # Raises ValueError now, not mid-run, if a domain pattern is invalid.
        SecretStore.from_any(self._sensitive_data)

        endpoints = escalation or [llm_url]
        keys = escalation_keys or [api_key] + [""] * (len(endpoints) - 1)
        models = escalation_models or [model] + ["auto"] * (len(endpoints) - 1)
        self.escalation = EscalationChain(endpoints, keys, models)
        # Tier-0 params, rebuilt fresh each run() so no escalated tier or
        # 400-pinned temperature leaks across runs.
        self._base_llm = {"base_url": llm_url, "api_key": api_key, "model": model}
        self._llm = LLMClient(**self._base_llm)
        self._planner = Planner(self._llm)
        self._navigator = Navigator()
        # Action-trace cache — replay known task plans with zero navigation LLM
        # calls. Env override: FANTOMA_ACTION_CACHE=0 disables globally.
        cache_on = action_cache and os.environ.get("FANTOMA_ACTION_CACHE", "1").lower() not in ("0", "false", "no")
        self._action_cache = ActionCache(enabled=cache_on)
        # Answer validator — opt-in. Env: FANTOMA_VALIDATE=1 enables globally.
        env_validate = os.environ.get("FANTOMA_VALIDATE", "0").lower() in ("1", "true", "yes")
        self._validate = validate if validate is not None else env_validate
        # Steps code can do reliably (log in, pick an option, type into the
        # one field, tick a box, add a named item) run before the model is
        # asked. Env: FANTOMA_FAST_PATH=0 disables.
        self._fast_path = fast_path and os.environ.get(
            "FANTOMA_FAST_PATH", "1").lower() not in ("0", "false", "no")

    def _capture_final_state(self, result: "AgentResult") -> "AgentResult":
        """Record where the browser ended up, before run() tears it down.

        Callers otherwise have only the agent's own account of what it did.
        Reporting the real URL lets them verify it — which is the difference
        between "the answer sounds right" and "it was on the right page".
        """
        try:
            page = self.fantoma._engine.get_page()
            result.final_url = page.url or ""
            try:
                result.final_title = safe_title(page) or ""
            except Exception:
                pass
        except Exception:
            pass  # Browser already gone; leave the fields empty.
        return result

    def _verify_against_spec(self, result: "AgentResult") -> None:
        """Check the end state against the parsed task, if one was parsed.

        A failed check flips success to False. The agent reporting that it
        added an item is not evidence the item was added — measured live, a
        run that added the wrong product returned success=True and nothing
        in the system could tell.
        """
        spec = getattr(self, "_spec", None)
        if spec is None or not result.success:
            return
        try:
            page = self.fantoma.get_state().get("aria_tree", "")
        except Exception:
            return  # browser already gone; cannot judge, so do not claim to
        ok, reason = verify_outcome(spec, result.final_url, page)
        result.verified = ok
        result.verify_reason = reason
        if not ok:
            log.warning("Task verification failed: %s", reason)
            result.success = False
            result.error = result.error or f"Verification failed: {reason}"

    def _apply_validator(self, task: str, result: "AgentResult") -> "AgentResult":
        """If validation is on and the run succeeded, run one LLM check.

        Mutates result.validated in-place and returns it. Fails open.
        """
        self._capture_final_state(result)
        self._verify_against_spec(result)
        if not getattr(self, "_validate", False) or not result.success:
            return result
        passed, reason = validate_answer(task, result.data or "", self._llm)
        result.validated = passed
        if not passed:
            log.warning("Validator: answer did not satisfy task — %s", reason)
        return result

    def _set_llm(self, llm: "LLMClient") -> None:
        """Point the agent, planner, and browser tool at one LLM client.

        The browser tool (extract, form-login labeller) must follow escalation
        too — otherwise it keeps using the weak model that was just deemed
        insufficient.
        """
        self._llm = llm
        self._planner._llm = llm
        try:
            self.fantoma._llm = llm
        except Exception:
            pass

    def _store(self) -> SecretStore:
        return SecretStore.from_any(getattr(self, "_sensitive_data", None))

    def _live_url(self) -> str:
        try:
            return self.fantoma._engine.get_page().url or ""
        except Exception:
            return ""

    def _sub_secrets(self, text: str) -> str:
        """Substitute <secret:name> placeholders with real sensitive values.

        Reads the page URL now; a scoped secret is left as its placeholder
        unless the page is on its site.
        """
        return self._store().reveal(text, self._live_url())[0]

    def _mask_result(self, result: "AgentResult") -> "AgentResult":
        """Replace real secret values in anything returned to the caller."""
        store = self._store()
        if not store:
            return result
        for field in ("data", "error", "final_title", "verify_reason"):
            v = getattr(result, field, None)
            if isinstance(v, str):
                setattr(result, field, store.mask(v))
        try:
            result.steps_detail = [
                {k: (store.mask(v) if isinstance(v, str) else v) for k, v in st.items()}
                if isinstance(st, dict) else st
                for st in (result.steps_detail or [])]
        except Exception:
            pass
        return result

    def _replay_steps(self, steps: list, start_url: str) -> bool:
        """Replay a cached plan with no navigation LLM calls.

        Returns False on the first unresolved element or failed action, so the
        caller can invalidate the cache and fall back to a full run. A stale
        cache therefore costs one normal run, never a wrong action.
        """
        try:
            if start_url:
                self.fantoma.navigate(start_url)
            for st in steps:
                act = st.get("action")
                if act == "navigate":
                    r = self.fantoma.navigate(st.get("value"))
                elif act == "go_back":
                    r = self.fantoma.go_back()
                elif act == "scroll":
                    r = self.fantoma.scroll(st.get("value") or "down")
                elif act == "press_key":
                    r = self.fantoma.press_key(st.get("value") or "Enter")
                elif act in ("click", "type_text", "select"):
                    self.fantoma.get_state()  # refresh the interactive element list
                    idx = self.fantoma._dom.find_by_signature(st.get("role", ""), st.get("name", ""))
                    if idx is None:
                        return False
                    if act == "click":
                        r = self.fantoma.click(idx)
                    elif act == "type_text":
                        value, refused = self._store().reveal(
                            st.get("value") or "", self._live_url())
                        if refused:
                            log.info("Replay stopped: %s", refusal_message(refused))
                            return False
                        r = self.fantoma.type_text(idx, value)
                    else:
                        r = self.fantoma.select(idx, st.get("value") or "")
                else:
                    return False
                if not r.get("success", False):
                    return False
            return True
        except Exception as e:
            log.warning("Replay error: %s", e)
            return False

    def _escalate_llm(self) -> bool:
        """Try escalating to the next tier in the chain.

        Swaps the Agent's LLMClient (and the Planner's reference) to the next
        endpoint/key/model. Returns True if escalation succeeded, False if the
        chain is exhausted.
        """
        if not self.escalation.can_escalate():
            return False
        new_endpoint = self.escalation.escalate()
        if not new_endpoint:
            return False
        new_key = self.escalation.current_api_key()
        new_model = self.escalation.current_model()
        log.info("Escalating LLM to %s (model=%s)", new_endpoint, new_model)
        self._set_llm(LLMClient(base_url=new_endpoint, api_key=new_key, model=new_model))
        # Fresh replan budget on the stronger model
        self._planner.reset()
        return True

    def run(self, task: str, start_url: str = None, deadline_s: float = None,
            keep_open: bool = False) -> AgentResult:
        """Run a browser task described in English.

        Real secret values are masked out of everything returned.
        """
        reset_stuck()
        return self._mask_result(self._run(task, start_url, deadline_s, keep_open))

    def _run(self, task: str, start_url: str = None, deadline_s: float = None,
             keep_open: bool = False) -> AgentResult:
        """The run itself (see run()).

        Two-phase execution:
        - Phase 1: flat reactive loop with a single catch-all subtask
        - Phase 2: hierarchical planner (only if Phase 1 stalls)

        deadline_s: optional wall-clock budget. The navigator stops and returns
        a "timeout" status once it is exceeded, so a slow LLM can't run for hours
        even within the step budget.
        """
        log.info("Task: %s", task)
        note_task(task)
        # One record of actions and one set of notes for the whole run, shared
        # by every subtask, so nothing learned on an earlier page is lost.
        run_history, run_notes = [], []
        nav = getattr(self, "_navigator", None)
        if nav is not None:
            nav._history, nav._notes = run_history, run_notes
        # Parse the sentence once into fields. Two uses: the navigator gets a
        # target to match rather than prose to interpret, and the finished
        # page can be checked against that target instead of taking the
        # agent's word for what it did.
        self._spec = parse_task(task, llm=getattr(self, "_llm", None))
        if self._spec.target or self._spec.action:
            log.info("Parsed task — action=%s target=%r",
                     self._spec.action or "?", self._spec.target)
        self.fantoma._task = task

        # Reset escalation to tier 0 and rebuild a fresh LLM client for this run,
        # so no escalated (expensive) tier or 400-pinned temperature carries over.
        # (getattr guard tolerates partially-constructed test agents.)
        base = getattr(self, "_base_llm", None)
        if base:
            self.escalation.reset()
            self._set_llm(LLMClient(**base))

        deadline = (time.monotonic() + deadline_s) if deadline_s else None

        start_domain = ""
        if start_url:
            try:
                start_domain = urlparse(start_url).netloc
            except Exception:
                pass

        try:
            state = self.fantoma.start(start_url)
        except Exception as e:
            return AgentResult(success=False, error=f"Browser start failed: {e}")
        # "accept the dialog" in the task: this run presses OK on confirm
        # boxes instead of the default Cancel. Measured 2026-11-05: the
        # js-confirm flow failed 9/9 because Cancel was the only answer.
        engine = getattr(self.fantoma, "_engine", None)
        if engine is not None:
            engine.dialog_policy = _dialog_policy_for(task)
            engine.dialog_history = []

        total_steps = 0
        all_steps = []

        # Tolerate a partially-constructed Agent (tests build via __new__).
        cache = getattr(self, "_action_cache", None)

        try:
            # ── Action cache: replay a known plan with zero navigation LLM ──
            cached = cache.lookup(start_domain, task) if (cache and start_domain) else None
            if cached:
                log.info("Action cache hit (%d steps) — replaying without the navigation LLM", len(cached))
                if self._replay_steps(cached, start_url):
                    answer = self._navigator._extract_answer(
                        Subtask(task, "read", "Task complete"), self.fantoma, self._llm
                    )
                    cache.mark_used(start_domain, task)
                    return self._apply_validator(task, AgentResult(
                        success=True, data=answer, steps_taken=len(cached),
                        steps_detail=all_steps, escalations=0,
                    ))
                log.info("Replay failed (page changed) — invalidating cache, full run")
                cache.invalidate(start_domain, task)

            # ── Fast path: the steps code can do without the model ──
            # Measured on 7B and 14B models: the same tasks they failed while
            # claiming success, Fantoma completes on its own. The model only
            # gets what is left, told what is already done.
            llm_task = task
            if getattr(self, "_fast_path", False):
                fast = run_fast_path(task, self.fantoma, self._sensitive_data)
                all_steps.extend(fast.steps)
                total_steps += len(fast.steps)
                if fast.complete:
                    return self._apply_validator(task, AgentResult(
                        success=True,
                        data="Done: " + "; ".join(fast.done) + ".",
                        steps_taken=total_steps,
                        steps_detail=all_steps,
                        escalations=0,
                    ))
                if fast.done and _read_only(fast.remainder):
                    # Every action is done and only a question is left, so
                    # the answer is on the page in front of us. Handing that
                    # question to the navigator let the model scroll, hit
                    # the stagnation stop, and the planner then clicked
                    # Finish on the overview it was asked to read
                    # (deepseek, two-items-total, 2026-11-05).
                    answer = self._navigator._extract_answer(
                        Subtask(instruction=fast.remainder, mode="read",
                                done_when="Question answered from this page"),
                        self.fantoma, self._llm)
                    if answer.strip():
                        total_steps += 1
                        all_steps.append({"step": total_steps, "action": "fast:answer",
                                          "result": "answered from the current page"})
                        return self._apply_validator(task, AgentResult(
                            success=True,
                            data=answer,
                            steps_taken=total_steps,
                            steps_detail=all_steps,
                            escalations=0,
                        ))
                if fast.done:
                    llm_task = (f"{fast.remainder}\n(Already done, do not repeat: "
                                f"{'; '.join(fast.done)}.)")

            # ── Phase 1: Flat reactive loop ──────────────────────────
            flat_subtask = Subtask(
                instruction=llm_task,
                mode="find",
                done_when="Task is complete",
            )
            tracker = StateTracker()
            phase1_result = self._navigator.execute(
                subtask=flat_subtask,
                fantoma=self.fantoma,
                llm=self._llm,
                tracker=tracker,
                max_steps=self._flat_budget,
                start_domain=start_domain,
                sensitive_data=self._sensitive_data,
                deadline=deadline,
                target=self._spec.target,
                spec=self._spec,
                history=run_history,
                notes=run_notes,
            )

            all_steps.extend(phase1_result.steps_detail)
            total_steps += phase1_result.steps_taken

            # Phase 1 success: skip Phase 2
            if phase1_result.status == "done" and _result_has_real_data(phase1_result):
                # Cache the successful plan for zero-LLM replay next time.
                if cache and start_domain:
                    rs = phase1_result.replay_steps
                    if rs:
                        cache.record(start_domain, task, rs)
                        log.info("Action cache: recorded %d-step plan for %s", len(rs), start_domain)
                    else:
                        log.info("Action cache: nothing to record (no replayable steps / not cacheable)")
                answer = self._planner.summarise(
                    task, [(flat_subtask, phase1_result)]
                )
                return self._apply_validator(task, AgentResult(
                    success=True,
                    data=answer,
                    steps_taken=total_steps,
                    steps_detail=all_steps,
                    escalations=self.escalation.total_escalations,
                ))

            # ── Phase 2: Hierarchical fallback ───────────────────────
            log.info(
                "Phase 1 ended (%s, %d steps). Entering Phase 2.",
                phase1_result.status, phase1_result.steps_taken,
            )
            phase1_ctx = _build_phase1_context(phase1_result)

            self._planner.reset()
            remaining_budget = self._max_steps - total_steps

            # Build Phase 1 context for the decompose prompt
            ctx_lines = [
                f"Previous attempt (flat loop) tried {phase1_ctx['steps_taken']} steps.",
                f"Visited: {'; '.join(phase1_ctx['visited_urls'][-12:]) or 'none'}",
                f"Stopped because: {phase1_ctx['failure_reason'] or 'unknown'}",
                f"Last actions: {'; '.join(phase1_ctx['last_actions'] or []) or 'none'}",
            ]
            if run_notes:
                ctx_lines.append("Notes taken so far: " + " | ".join(run_notes))
            summary = self._get_page_summary()
            enriched_summary = "\n".join(ctx_lines) + "\n\n" + summary

            subtasks = self._planner.decompose(task, enriched_summary)

            # Seed completed list with Phase 1 partial data if any
            completed = []
            if phase1_ctx["partial_data"]:
                completed.append((flat_subtask, phase1_result))

            # Checkpoint from Phase 1
            checkpoints = []
            if phase1_ctx["final_url"]:
                checkpoints.append(Checkpoint(
                    url=phase1_ctx["final_url"],
                    subtask=flat_subtask,
                    result_summary=(phase1_ctx["partial_data"] or "")[:200],
                ))

            recent_failed_instructions: deque[str] = deque(maxlen=4)
            # A web search of the task text is a last resort for finding a
            # public page. It cannot change anything on the site the caller
            # named, it knows nothing of a site on a local address, and it
            # sends the task's own words to a search engine. In those cases
            # the planner replans on the site (2026-12-08: a "subscribe on
            # this forum" task was sent to Google four times).
            google_fallback_used = _search_cannot_help(
                start_url, getattr(self, "_spec", None), task)

            i = 0
            while i < len(subtasks) and remaining_budget > 0:
                subtask = subtasks[i]
                n_remaining = len(subtasks) - i
                # Cap at the remaining budget so subtasks can't overshoot max_steps.
                step_budget = min(remaining_budget, max(5, remaining_budget // max(1, n_remaining)))
                tracker = StateTracker()

                result = self._navigator.execute(
                    subtask=subtask,
                    fantoma=self.fantoma,
                    llm=self._llm,
                    tracker=tracker,
                    max_steps=step_budget,
                    start_domain=start_domain,
                    sensitive_data=self._sensitive_data,
                    deadline=deadline,
                    target=self._spec.target,
                    spec=self._spec,
                    history=run_history,
                    notes=run_notes,
                    whole_task=task,
                )

                all_steps.extend(result.steps_detail)
                total_steps += result.steps_taken
                remaining_budget -= result.steps_taken

                has_real_data = _result_has_real_data(result)

                if result.status == "done":
                    completed.append((subtask, result))
                    checkpoints.append(Checkpoint(
                        url=result.final_url,
                        subtask=subtask,
                        result_summary=result.data[:200],
                    ))
                    i += 1
                    continue

                if has_real_data:
                    completed.append((subtask, result))
                    if result.final_url:
                        checkpoints.append(Checkpoint(
                            url=result.final_url,
                            subtask=subtask,
                            result_summary=result.data[:200],
                        ))

                visited_urls = _dedup_urls([s.get("url", "") for s in all_steps])
                summary = self._get_page_summary()

                recent_failed_instructions.append(subtask.instruction)
                repeat_count = sum(
                    1 for prev in recent_failed_instructions
                    if _instruction_similar(prev, subtask.instruction)
                )
                if repeat_count >= 2 and not google_fallback_used:
                    log.info(
                        "Subtask-cycle detected (%d similar failures). Forcing google search fallback.",
                        repeat_count,
                    )
                    new_subtasks = _google_fallback_subtasks(task)
                    google_fallback_used = True
                    subtasks = subtasks[:i] + new_subtasks
                    continue

                new_subtasks = self._planner.replan(
                    task, completed, subtask, summary,
                    failure_reason=result.failure_reason,
                    last_actions=result.last_actions,
                    visited_urls=visited_urls,
                )

                if (new_subtasks
                        and not google_fallback_used
                        and _instruction_similar(new_subtasks[0].instruction, subtask.instruction)):
                    log.info(
                        "Replan first step similar to failed subtask (%r ~ %r). Forcing google fallback.",
                        new_subtasks[0].instruction[:80], subtask.instruction[:80],
                    )
                    new_subtasks = _google_fallback_subtasks(task)
                    google_fallback_used = True

                if new_subtasks is None:
                    if self._escalate_llm():
                        log.info("Replans exhausted, re-decomposing with escalated model")
                        summary = self._get_page_summary()
                        new_subtasks = self._planner.decompose(task, summary)
                        subtasks = subtasks[:i] + new_subtasks
                        if checkpoints:
                            try:
                                self.fantoma.navigate(checkpoints[-1].url)
                            except Exception:
                                pass
                        continue
                    break
                subtasks = subtasks[:i] + new_subtasks
                if checkpoints:
                    try:
                        self.fantoma.navigate(checkpoints[-1].url)
                    except Exception:
                        pass
                continue

            answer = self._planner.summarise(task, completed)
            return self._apply_validator(task, AgentResult(
                success=bool(completed),
                data=answer,
                steps_taken=total_steps,
                steps_detail=all_steps,
                escalations=self.escalation.total_escalations,
            ))
        except Exception as e:
            return self._capture_final_state(AgentResult(
                success=False, error=str(e),
                steps_taken=total_steps, steps_detail=all_steps,
            ))
        finally:
            # keep_open leaves the browser on the final page so a caller can
            # inspect what the run actually did — did the item reach the cart,
            # is the form really submitted. Without it there is no session left
            # to check and you are left grading the agent's own prose, which is
            # how a run that changed nothing can still look like a success.
            # The caller owns the browser from here and must stop it.
            if not keep_open:
                self.fantoma.stop()

    def _get_page_summary(self) -> str:
        """Get a brief page summary for the planner (URL + title + headings + content)."""
        try:
            page = self.fantoma._engine.get_page()
            url = page.url
            title = safe_title(page)
            # Get headings from navigate-mode ARIA (they appear as "(hN) ..." lines)
            aria = self.fantoma._dom.extract(page, mode="navigate")
            headings = [
                line.strip() for line in aria.split("\n")
                if line.strip().startswith("(h")
            ]
            content = self.fantoma._dom.extract_content(page)[:500]
            parts = [f"URL: {url}", f"Title: {title}"]
            if headings:
                parts.append(f"Headings: {'; '.join(headings[:10])}")
            parts.append(f"Content: {content}")
            return self._store().mask("\n".join(parts), url)
        except Exception:
            return "Page not loaded"

    def login(self, url: str, **creds) -> AgentResult:
        """Log into a site. Delegates to Fantoma."""
        reset_stuck()
        try:
            self.fantoma.start()
            result = self.fantoma.login(url, **creds)
            return AgentResult(
                success=result.get("success", False),
                data=result,
                steps_taken=result.get("steps", 0),
            )
        except Exception as e:
            return AgentResult(success=False, error=str(e))
        finally:
            self.fantoma.stop()

    def extract(self, url: str, query: str, schema: dict = None):
        """Navigate to a URL and extract data. Delegates to Fantoma."""
        reset_stuck()
        try:
            self.fantoma.start(url)
            return self.fantoma.extract(query, schema)
        except Exception as e:
            log.error("Extract failed: %s", e)
            return [] if schema else ""
        finally:
            self.fantoma.stop()

    def session(self, start_url: str):
        """Create a step-by-step session."""
        return _Session(self, start_url)


class _Session:
    """Step-by-step session using Fantoma tool directly."""

    def __init__(self, agent: Agent, start_url: str):
        self.agent = agent
        self.start_url = start_url
        # [{index, name, url}] — names let callers say switch_tab("email")
        # instead of remembering which index a tab landed on.
        self._tabs: list[dict] = []

    def __enter__(self):
        self.agent.fantoma.start(self.start_url)
        self._tabs = [{"index": 0, "name": "main", "url": self.start_url}]
        return self

    def __exit__(self, *args):
        self.agent.fantoma.stop()

    def act(self, instruction: str) -> dict:
        """Execute one instruction. Sends to LLM, executes result via Fantoma."""
        from fantoma.navigator import _parse_actions, NAVIGATOR_SYSTEM, navigator_task_block
        from fantoma.safety import wrap_untrusted
        state = self.agent.fantoma.get_state()
        webmcp_block = ""
        if getattr(self.agent.fantoma, "_webmcp", False) is True:
            webmcp_block = self.agent.fantoma.webmcp_prompt()
        messages = [
            {"role": "system", "content": NAVIGATOR_SYSTEM},
            {"role": "user", "content": f"{navigator_task_block(instruction, 'Task complete')}\n\n"
                                        f"{webmcp_block}\nPage ({state['url']}):\n"
                                        f"{wrap_untrusted(self.agent._store().mask(state['aria_tree'], state['url']), state['url'])}"},
        ]
        raw = self.agent._llm.chat(messages, max_tokens=200)
        actions = _parse_actions(raw or "")
        result = state
        for action_type, params in actions:
            if action_type == "done":
                break
            method = getattr(self.agent.fantoma, action_type)
            r = method(**params)
            result = r.get("state", result)
        return result

    def extract(self, query: str) -> str:
        """Extract info from current page."""
        return self.agent.fantoma.extract(query)

    def new_tab(self, url: str, name: str = None) -> int:
        """Open a new tab, optionally with a name. Returns the tab index."""
        self.agent.fantoma.new_tab(url)
        idx = max(len(self.agent.fantoma.list_tabs()) - 1, 0)
        self._tabs.append({"index": idx, "name": name or f"tab-{idx}", "url": url})
        return idx

    def _tab_index(self, tab: int | str) -> int | None:
        if isinstance(tab, int):
            return tab
        for t in self._tabs:
            if t["name"] == tab:
                return t["index"]
        log.warning("Tab '%s' not found. Open tabs: %s",
                    tab, [t["name"] for t in self._tabs])
        return None

    def switch_tab(self, tab: int | str) -> dict:
        """Switch to a tab by index or name."""
        idx = self._tab_index(tab)
        if idx is None:
            return {"state": self.agent.fantoma.get_state()}
        return self.agent.fantoma.switch_tab(idx)

    def close_tab(self, tab: int | str = None) -> dict:
        """Close a tab by index or name. Defaults to the current tab."""
        if tab is None:
            result = self.agent.fantoma.close_tab()
            self._sync_tabs()
            return result
        idx = self._tab_index(tab)
        if idx is None:
            return {"state": self.agent.fantoma.get_state()}
        result = self.agent.fantoma.close_tab(idx)
        self._tabs = [t for t in self._tabs if t["index"] != idx]
        self._sync_tabs()
        return result

    def _sync_tabs(self):
        """Re-number the tracked tabs against the browser's open pages.

        Closing a tab shifts every later index down by one, so the names
        are re-attached to the pages that remain, in order.
        """
        live = self.agent.fantoma.list_tabs()
        kept = self._tabs[:len(live)]
        for i, (t, page) in enumerate(zip(kept, live)):
            t["index"] = i
            t["url"] = page["url"]
        self._tabs = kept

    @property
    def url(self) -> str:
        """The current tab's URL."""
        return self.agent.fantoma._engine.get_url()

    @property
    def tabs(self) -> list[dict]:
        """Open tabs as [{index, name, url}], URLs refreshed from the browser."""
        live = self.agent.fantoma.list_tabs()
        for t in self._tabs:
            if t["index"] < len(live):
                t["url"] = live[t["index"]]["url"]
        return [dict(t) for t in self._tabs]
