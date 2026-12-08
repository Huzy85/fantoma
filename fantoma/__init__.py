"""Fantoma — The undetectable AI browser agent."""
from typing import TYPE_CHECKING

__version__ = "0.14.0"

# The browser libraries cost about 0.4 s to import. A terminal command that only
# talks to an already open session must not pay that, so the public names load
# on first use (PEP 562). `from fantoma import Fantoma, Agent` works as before.
if TYPE_CHECKING:  # type checkers do not follow module __getattr__
    from fantoma.agent import Agent, AgentResult
    from fantoma.browser_tool import Fantoma

_LAZY = {
    "Fantoma": "fantoma.browser_tool",
    "Agent": "fantoma.agent",
    "AgentResult": "fantoma.agent",
}

__all__ = ["Fantoma", "Agent", "AgentResult", "__version__"]


def __getattr__(name):
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module 'fantoma' has no attribute {name!r}")
    import importlib

    value = getattr(importlib.import_module(module), name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(_LAZY))
