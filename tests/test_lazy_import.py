"""`import fantoma` must not load the browser libraries.

A step command (`fantoma click 5`) is a short-lived process that only talks to
an already open session over a socket. Loading Camoufox and Playwright cost it
about 0.4 s every time, so the public names load on first use instead.
"""

import subprocess
import sys

HEAVY = ("camoufox", "playwright", "patchright", "browserforge")

_PROBE = """
import sys
{stmt}
heavy = sorted(m for m in sys.modules if m.split('.')[0] in {heavy!r})
print(','.join(heavy))
"""


def _loaded(stmt: str) -> list[str]:
    out = subprocess.run(
        [sys.executable, "-c", _PROBE.format(stmt=stmt, heavy=HEAVY)],
        capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return [m for m in out.stdout.strip().split(",") if m]


def test_import_fantoma_loads_no_browser_library():
    assert _loaded("import fantoma") == []


def test_import_cli_loads_no_browser_library():
    assert _loaded("import fantoma.cli") == []


def test_version_needs_no_browser_library():
    assert _loaded("import fantoma; fantoma.__version__") == []


def test_public_names_still_import():
    import fantoma
    from fantoma import Agent, AgentResult, Fantoma

    assert Fantoma.__name__ == "Fantoma"
    assert Agent.__name__ == "Agent"
    assert AgentResult.__name__ == "AgentResult"
    assert {"Fantoma", "Agent", "AgentResult"} <= set(dir(fantoma))
    assert set(fantoma.__all__) == {"Fantoma", "Agent", "AgentResult", "__version__"}


def test_unknown_name_is_an_attribute_error():
    import fantoma
    import pytest

    with pytest.raises(AttributeError):
        getattr(fantoma, "no_such_name")
