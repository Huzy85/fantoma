"""Fantoma's own pauses must keep the page's requests moving.

The domain policy answers every request from the thread that drives the
browser, and only while a Playwright call is running. A plain sleep after a
navigation held a script redirect's request until the next command, which then
failed with "Execution context was destroyed" (a 404 page that redirects in
script, read on Camoufox once request filtering was live there).
"""

from fantoma.browser.engine import BrowserEngine
from fantoma.browser.humanize import Humanizer


class _Page:
    def __init__(self, closed=False, fail=False):
        self.waits, self.closed, self.fail = [], closed, fail

    def is_closed(self):
        return self.closed

    def wait_for_timeout(self, ms):
        self.waits.append(ms)
        if self.fail:
            raise RuntimeError("page went away")


def _engine(page):
    e = BrowserEngine(headless=True, humanize=True)
    e._page = page
    return e


def test_pause_waits_through_the_browser():
    page = _Page()
    _engine(page).pause(0.02)
    assert page.waits == [20.0]


def test_the_reading_pause_goes_through_the_engine(monkeypatch):
    page = _Page()
    e = _engine(page)
    slept = []
    monkeypatch.setattr("time.sleep", slept.append)
    e.humanizer.reading_pause_range = (0.5, 0.5)
    e.humanizer.action_delay = (0.25, 0.25)
    e.humanizer.reading_pause()
    e.humanizer.wait_turn()
    e.humanizer.action_pause()
    e.humanizer.wait_turn()
    assert len(page.waits) == 2
    assert 490 < page.waits[0] <= 500 and 240 < page.waits[1] <= 250


def test_pause_still_waits_when_there_is_no_usable_page(monkeypatch):
    slept = []
    monkeypatch.setattr("time.sleep", slept.append)
    for page in (None, _Page(closed=True), _Page(fail=True)):
        slept.clear()
        _engine(page).pause(0.5)
        assert slept and 0.4 < slept[0] <= 0.5, (page, slept)


def test_a_humanizer_on_its_own_sleeps(monkeypatch):
    slept = []
    monkeypatch.setattr("time.sleep", slept.append)
    h = Humanizer(reading_pause_range=(0.3, 0.3))
    h.reading_pause()
    h.wait_turn()
    assert len(slept) == 1 and 0.29 < slept[0] <= 0.3
