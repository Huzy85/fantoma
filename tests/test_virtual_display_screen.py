"""headless="virtual" must start on a fresh install.

Camoufox 0.5.9 dropped browserforge. The engine still imported its Screen
class from there, so the Docker image (virtual display by default) failed
every session start with "No module named 'browserforge'".
"""
import sys
from unittest.mock import MagicMock, patch

from camoufox.fingerprints import Screen

from fantoma.browser.engine import BrowserEngine


def test_virtual_display_start_does_not_need_browserforge():
    engine = BrowserEngine(headless="virtual")
    launcher = MagicMock()
    # None in sys.modules makes any "import browserforge..." raise ImportError.
    blocked = {"browserforge": None, "browserforge.fingerprints": None}
    with patch.dict(sys.modules, blocked), \
            patch("fantoma.browser.engine.Camoufox", launcher), \
            patch("fantoma.browser.stealth.apply_stealth"), \
            patch("fantoma.browser.stealth.apply_sw_lock"):
        engine._start_camoufox()

    screen = launcher.call_args.kwargs["screen"]
    assert isinstance(screen, Screen)
    assert (screen.min_width, screen.max_width) == (1920, 1920)
    assert (screen.min_height, screen.max_height) == (1080, 1080)
