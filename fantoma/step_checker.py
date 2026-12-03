# fantoma/step_checker.py
"""Fresh-context completion checker.

When the navigator model says DONE on a task that asks it to change something,
one separate LLM call looks at the final page and the list of actions taken,
with none of the run's reasoning, and answers one question: does the page show
the task finished. A model that has argued itself into "done" is a poor judge of
its own work; a call that only sees the evidence is a better one.

Opt-in (FANTOMA_DONE_CHECK=1). Fails open: any LLM error or unclear reply means
"accept", so a broken checker never blocks a run.
"""

import logging
import os

from fantoma.prompt_parts import today_line

log = logging.getLogger("fantoma.step_checker")

_SYSTEM = """\
You check whether a browser task was really completed. You see the task, the \
actions that were taken, and the page as it is now. You do not see the \
reasoning of whoever did the task.

Judge only from the page and the actions. A claim of success is not evidence. \
Look for what the task asked for: a changed count, a confirmation message, a \
new page, a filled value, an item in a list.

Reply on exactly two lines:
Line 1: YES or NO
Line 2: One sentence naming the evidence on the page, or what is missing.\
"""

_MAX_PAGE_CHARS = 4000
_MAX_ACTIONS = 15


def enabled() -> bool:
    return os.environ.get("FANTOMA_DONE_CHECK", "0").lower() in ("1", "true", "yes")


def check_done(task: str, actions: list[str], page_text: str, url: str, llm) -> tuple[bool, str]:
    """Return (looks_done, reason). Fails open on any error."""
    acts = "\n".join(f"- {a}" for a in actions[-_MAX_ACTIONS:]) or "- (none)"
    page = (page_text or "")[:_MAX_PAGE_CHARS]
    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": (
            f"Task: {task}\n{today_line()}\n\nActions taken:\n{acts}\n\n"
            f"Page now ({url}):\n{page}")},
    ]
    try:
        raw = llm.chat(messages, max_tokens=80)
    except Exception as e:
        log.warning("Done checker failed (%s), accepting", e)
        return True, "checker unavailable"
    lines = [l.strip() for l in (raw or "").strip().split("\n") if l.strip()]
    if not lines:
        return True, "checker unavailable"
    verdict = lines[0].upper()
    reason = lines[1] if len(lines) > 1 else ""
    if verdict.startswith("NO"):
        log.info("Done checker: NOT DONE - %s", reason)
        return False, reason
    return True, reason
