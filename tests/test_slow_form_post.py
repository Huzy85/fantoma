"""An action waits for the page it started.

Found 2026-12-07 in agent transcripts: after `fantoma type N text --enter` on
a login form the reply showed a page with no title and the form's own address.
Pressing Enter sends the form, the old page then sits still until the server
answers, and the page was read in that gap, half way through the move.
"""

import http.server
import socketserver
import threading
import time

import pytest

from fantoma.browser import observer

LOGIN = (b'<title>Login</title><h2>Login Page</h2><form action="/authenticate" method="post">'
         b'<label>Username <input name="username"></label><button type="submit">Login</button></form>'
         b'<a href="/slow">Slow link</a>')
SECURE = (b'<title>Secure Area</title><h2>Secure Area</h2>'
          b'<div role="status">You logged into a secure area!</div><a href="/logout">Logout</a>')
DELAY = 1.0


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body=b"", location=None):
        try:
            self.send_response(code)
            if location:
                self.send_header("Location", location)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass

    def do_GET(self):
        if self.path.startswith(("/secure", "/slow")):
            time.sleep(DELAY)
            self._send(200, SECURE)
        elif self.path.startswith("/never"):
            time.sleep(30)
        else:
            self._send(200, LOGIN)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        time.sleep(DELAY)
        self._send(302, location="/secure")


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


@pytest.fixture(scope="module")
def port():
    srv = _Server(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()


def _browser(name, **kwargs):
    from fantoma.browser_tool import Fantoma
    f = Fantoma(browser=name, **kwargs)
    return f


def _number(tree, role):
    line = next(l for l in tree.split("\n") if f'] {role}' in l)
    return int(line.split("]")[0].split("[")[-1])


# With a site rule on, a redirect is answered by a short in-between page, which
# is what the half-moved read used to show. Without one the browser follows the
# redirect itself. Both must end on the page the login leads to.
@pytest.mark.parametrize("name,rules", [("chromium", True), ("chromium", False), ("camoufox", True)])
def test_enter_in_a_slow_login_form_reports_the_page_it_leads_to(port, name, rules):
    f = _browser(name, **({"allowed_domains": ["127.0.0.1"]} if rules else {}))
    try:
        try:
            state = f.start(f"http://127.0.0.1:{port}/login")
        except Exception as e:
            pytest.skip(f"no {name}: {e}")
        f.type_text(_number(state["aria_tree"], "textbox"), "tomsmith")
        result = f.press_key("Enter")
        after = result["state"]
        assert after["url"].endswith("/secure"), after["url"]
        assert after["title"] == "Secure Area"
        tree = after["aria_tree"]
        assert tree.startswith(f"Page: Secure Area\nURL: http://127.0.0.1:{port}/secure"), tree[:120]
        assert "You logged into a secure area!" in tree
        assert result["url_changed"] is True

        # The same for a click on a link whose page is slow to answer.
        f.navigate(f"http://127.0.0.1:{port}/login")
        tree = f.get_state()["aria_tree"]
        result = f.click(_number(tree, 'link "Slow link"'))
        assert result["state"]["title"] == "Secure Area"
        assert result["state"]["aria_tree"].startswith("Page: Secure Area\n")
    finally:
        f.stop()


class _Request:
    def __init__(self, frame, nav=True):
        self.frame, self._nav = frame, nav

    def is_navigation_request(self):
        return self._nav


class _Page:
    """Just enough of a page to drive the watch by hand."""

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


def test_nothing_asked_for_means_no_wait():
    page = _Page()
    observer.watch_navigation(page)
    observer.watch_navigation(page)                      # a second call changes nothing
    assert len(page.handlers) == 5                   # request, requestfinished, requestfailed, framenavigated, response
    assert observer.wait_for_navigation(page) is False and page.waited == 0
    # a picture, or a page loading inside a frame, is not the tab moving
    page.handlers["request"](_Request(page.main_frame, nav=False))
    page.handlers["request"](_Request(object()))
    assert observer.wait_for_navigation(page) is False


def test_a_page_that_was_never_watched_is_not_waited_for():
    class Bare:
        pass
    assert observer.wait_for_navigation(Bare()) is False
    from unittest.mock import MagicMock
    assert observer.wait_for_navigation(MagicMock()) is False


def test_the_wait_ends_when_the_page_arrives_or_the_load_fails():
    page = _Page()
    observer.watch_navigation(page)
    asked = _Request(page.main_frame)
    page.handlers["request"](asked)
    threading.Timer(0.2, lambda: (page.handlers["requestfinished"](asked),
                                  page.handlers["framenavigated"](page.main_frame))).start()
    began = time.monotonic()
    assert observer.wait_for_navigation(page, timeout=5000) is True
    assert 0.15 < time.monotonic() - began < 2

    failed = _Request(page.main_frame)
    page.handlers["request"](failed)
    page.handlers["requestfailed"](failed)               # a download, or a refused address
    assert observer.wait_for_navigation(page) is False


def test_a_load_that_never_answers_stalls_one_read_only():
    page = _Page()
    observer.watch_navigation(page)
    page.handlers["request"](_Request(page.main_frame))
    began = time.monotonic()
    assert observer.wait_for_navigation(page, timeout=300) is True
    assert 0.25 < time.monotonic() - began < 2
    assert observer.wait_for_navigation(page, timeout=300) is False


def test_the_whole_wait_has_one_limit_however_many_pages_follow(monkeypatch):
    """A page that never goes quiet and keeps asking for the next page used to
    be waited for four times over (each round a full quiet-wait plus a full
    page-load wait). The call now has one limit: timeout + NAV_WAIT_MS."""
    monkeypatch.setattr(observer, "NAV_WAIT_MS", 600)

    class Restless(_Page):
        rounds = 0

        def evaluate(self, js, args=None):
            self.rounds += 1
            time.sleep(args[0] / 1000.0)                       # never quiet: the hard timeout
            self.handlers["request"](_Request(self.main_frame))  # and another page is asked for
            return False

    page = Restless()
    observer.watch_navigation(page)
    began = time.monotonic()
    assert observer.wait_for_dom_stable(page, timeout=400) is False
    took = time.monotonic() - began
    assert 0.9 < took < 1.6, took                              # 0.4 + 0.6, not 4 x (0.4 + 0.6)
    assert page.rounds == 1
