"""Pieces shared by every prompt Fantoma builds.

Prompts are assembled in a fixed order so a model server can reuse its prompt
cache from one step to the next: instructions and the action list first,
byte-identical for the whole task, then the task text and its date, then
per-step notes, then the page last. Nothing that changes from step to step
(step counters, URLs, timestamps) belongs in the first part.
"""

import contextvars
import datetime
import re

# A task can state its own date ("Today is 12 June 2023. How many orders did
# I place last month?"). The real date printed under it then contradicts the
# task, and the model has two "today"s to choose from.
_TASK_STATES_DATE = re.compile(
    r"\b(?:today is|today's date is|the date today is|the current date is|"
    r"assume (?:that )?(?:today|the date) is)\b", re.IGNORECASE)
_task_dated = contextvars.ContextVar("fantoma_task_dated", default=False)


def note_task(task: str) -> bool:
    """Call at the start of a run. True when the task states its own date,
    in which case today_line() stays silent for the rest of that run."""
    dated = bool(_TASK_STATES_DATE.search(task or ""))
    _task_dated.set(dated)
    return dated


def today_line(today: "datetime.date | None" = None) -> str:
    """'Today is Wednesday 2026-11-04.' so relative dates ("next Friday") resolve.

    Empty when the task of the current run states its own date (note_task).
    """
    if today is None and _task_dated.get():
        return ""
    d = today or datetime.date.today()
    return f"Today is {d.strftime('%A')} {d.isoformat()}."
