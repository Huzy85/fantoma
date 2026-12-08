"""A click answers when the page has answered, not after a fixed sleep.

Measured 2026-12-08: every click slept 1-3 s and every page load 1.5-4 s
before the result went back to the caller, who then thought for a second or
two of their own. The pauses are now booked and paid only by a caller that is
faster than a person; and since the sleep also hid a page that fetches its
answer, an action now waits for the data calls it set off.
"""

import http.server
import socketserver
import threading
import time

import pytest

from fantoma.browser import observer
from fantoma.browser.humanize import Humanizer

PAGE = (b'<title>Save</title><h2>Settings</h2><button id="b">Save</button>'
        b'<div role="status" id="out">Not saved</div>'
        b'<script>document.getElementById("b").onclick = () => fetch("/save")'
        b'.then(r => r.text()).then(t => { document.getElementById("out").textContent = t; });'
        b'</script>')
DELAY = 1.2


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = PAGE
        if self.path.startswith("/save"):
            time.sleep(DELAY)
            body = b"Saved at last"
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


@pytest.fixture(scope="module")
def port():
    srv = _Server(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()


def _number(tree, role):
    line = next(l for l in tree.split("\n") if f'] {role}' in l)
    return int(line.split("]")[0].split("[")[-1])


@pytest.mark.parametrize("name", ["chromium", "camoufox"])
def test_a_click_that_fetches_its_answer_reports_the_answer(port, name):
    from fantoma.browser_tool import Fantoma
    f = Fantoma(browser=name, allowed_domains=["127.0.0.1"])
    try:
        try:
            state = f.start(f"http://127.0.0.1:{port}/")
        except Exception as e:
            pytest.skip(f"no {name}: {e}")
        began = time.monotonic()
        result = f.click(_number(state["aria_tree"], 'button "Save"'))
        took = time.monotonic() - began
        assert "Saved at last" in f.page_text(), f.page_text()[:200]
        assert result["success"] is True
        # the answer took 1.2 s; the click waits for it and not much longer
        assert DELAY < took < DELAY + 2.5, took
    finally:
        f.stop()


# ── the pauses ────────────────────────────────────────────────

def test_a_pause_is_booked_and_not_slept():
    slept = []
    h = Humanizer(action_delay=(0.4, 0.4), reading_pause_range=(0.9, 0.9))
    h.sleep = slept.append
    h.action_pause()
    h.reading_pause()
    assert slept == []


def test_the_next_action_waits_out_what_is_left():
    slept = []
    h = Humanizer(action_delay=(0.4, 0.4), reading_pause_range=(0.9, 0.9))
    h.sleep = slept.append
    h.action_pause()
    h.wait_turn()
    assert len(slept) == 1 and 0.3 < slept[0] <= 0.4
    h.wait_turn()                                   # paid once
    assert len(slept) == 1
    h.action_pause()
    h.reading_pause()                               # the longer of the two counts
    h.wait_turn()
    assert 0.8 < slept[1] <= 0.9


def test_a_caller_who_took_their_time_waits_for_nothing():
    slept = []
    h = Humanizer(action_delay=(0.05, 0.05))
    h.sleep = slept.append
    h.action_pause()
    time.sleep(0.08)                                # the agent thinking
    h.wait_turn()
    assert slept == []


def test_click_and_type_wait_their_turn(monkeypatch):
    from unittest.mock import MagicMock
    from fantoma.browser import actions
    engine = MagicMock()
    turns = []
    engine.humanizer.wait_turn.side_effect = lambda: turns.append("turn")
    engine.humanizer.type_char_delay.return_value = 0
    element = MagicMock()
    element.evaluate.return_value = {"tag": "button", "type": "", "role": "", "editable": False}
    element.input_value.return_value = "ab"
    monkeypatch.setattr(actions, "_focus_element", lambda page, el: True)
    actions.click_element(engine, element)
    assert turns == ["turn"]
    engine.humanizer.action_pause.assert_called_once()
    actions.type_into(engine, element, "ab")
    assert turns == ["turn", "turn"]


# ── data calls ────────────────────────────────────────────────

class _Request:
    def __init__(self, frame, kind="fetch", nav=False):
        self.frame, self.resource_type, self._nav = frame, kind, nav

    def is_navigation_request(self):
        return self._nav


class _Page:
    def __init__(self):
        self.main_frame = object()
        self.handlers = {}
        self.waited = 0

    def on(self, name, fn):
        self.handlers[name] = fn

    def wait_for_timeout(self, ms):
        self.waited += 1
        time.sleep(ms / 1000.0)

    def is_closed(self):
        return False


def _watched():
    page = _Page()
    observer.watch_navigation(page)
    return page


def test_no_call_out_means_no_wait():
    page = _watched()
    assert observer.wait_for_calls(page) is False and page.waited == 0
    for kind in ("image", "script", "websocket", "eventsource", "ping"):
        page.handlers["request"](_Request(page.main_frame, kind))
    assert observer.wait_for_calls(page) is False

    class Bare:
        pass
    assert observer.wait_for_calls(Bare()) is False


@pytest.mark.parametrize("end", ["requestfinished", "requestfailed"])
def test_the_wait_ends_when_the_call_is_answered_or_fails(end):
    page = _watched()
    call = _Request(page.main_frame, "xhr")
    page.handlers["request"](call)
    threading.Timer(0.2, lambda: page.handlers[end](call)).start()
    began = time.monotonic()
    assert observer.wait_for_calls(page, timeout=3000) is True
    assert 0.15 < time.monotonic() - began < 1.5
    assert observer.wait_for_calls(page) is False


def test_a_call_that_never_answers_is_waited_on_once(monkeypatch):
    """A long poll or a stream: it costs one wait, capped, and then nothing."""
    monkeypatch.setattr(observer, "CALL_AGE", 0.3)
    page = _watched()
    page.handlers["request"](_Request(page.main_frame))
    began = time.monotonic()
    assert observer.wait_for_calls(page, timeout=3000) is True
    assert 0.25 < time.monotonic() - began < 1.5
    assert observer.wait_for_calls(page) is False


def test_a_new_page_forgets_the_old_pages_calls():
    page = _watched()
    page.handlers["request"](_Request(page.main_frame))
    page.handlers["framenavigated"](page.main_frame)
    assert observer.wait_for_calls(page) is False


def test_one_settle_waits_on_calls_for_one_limit(monkeypatch):
    """A page that fires a new call every time it is looked at must not be
    waited on round after round."""
    monkeypatch.setattr(observer, "CALL_WAIT_MS", 400)
    monkeypatch.setattr(observer, "NAV_WAIT_MS", 600)
    monkeypatch.setattr("fantoma.browser.domains.settle_hops", lambda page, ms=0: True)
    monkeypatch.setattr("fantoma.browser.domains.on_hop_page", lambda page: False)

    class Chatty(_Page):
        def evaluate(self, js, args=None):
            self.handlers["request"](_Request(self.main_frame))   # never answered
            return True

    page = Chatty()
    observer.watch_navigation(page)
    began = time.monotonic()
    assert observer.wait_for_dom_stable(page, timeout=1000, debounce=50) is True
    assert 0.35 < time.monotonic() - began < 1.2
