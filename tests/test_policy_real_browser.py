"""The domain policy and its page guards, checked from a page's own script.

0.12.0 to 0.13.2 shipped with the policy switched off on Camoufox and nothing
noticed: `dom.serviceWorkers.enabled=false` stops Firefox calling any route
handler, and Camoufox ran the service worker lock and the WebSocket guard in
an isolated world the page never sees. The older real-browser tests drove the
page with `page.evaluate`, which on Camoufox is that same isolated world.

Here the hostile code is an inline script in a served page, the way a site
would run it, and the refused host counts the requests that reach it.
"""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fantoma.browser import stealth
from fantoma.browser.engine import BrowserEngine

HITS = []

PAGE = """<!doctype html><title>wait</title><body><script>
(async () => {
  const q = new URLSearchParams(location.search), how = q.get('how'), u = q.get('u');
  const frame = () => { const f = document.createElement('iframe'); document.body.appendChild(f); return f; };
  let reg, out;
  try {
    if (how === 'plain') reg = await navigator.serviceWorker.register('/sw.js');
    else if (how === 'proto') reg = await ServiceWorkerContainer.prototype.register.call(navigator.serviceWorker, '/sw.js');
    else if (how === 'delete') {
      try { delete navigator.serviceWorker.register; } catch (e) {}
      reg = await navigator.serviceWorker.register('/sw.js');
    } else if (how === 'iframe') {
      const w = frame().contentWindow;
      reg = await w.ServiceWorkerContainer.prototype.register.call(w.navigator.serviceWorker, '/sw.js');
    } else if (how === 'iframe-src') {
      const f = document.createElement('iframe'); f.src = '/blank'; document.body.appendChild(f);
      await new Promise(r => f.onload = r);
      const w = f.contentWindow;
      reg = await w.ServiceWorkerContainer.prototype.register.call(w.navigator.serviceWorker, '/sw.js');
    } else if (how === 'ws') { new WebSocket(u.replace('http', 'ws')); out = 'ws-made'; }
    else if (how === 'ws-iframe') { new (frame().contentWindow.WebSocket)(u.replace('http', 'ws')); out = 'ws-made'; }
    else if (how === 'fetch') out = await fetch(u, {mode: 'no-cors'}).then(r => 'fetched', e => 'fetch-stopped');
    else if (how === 'worker') out = await new Promise(r => {
      const code = "fetch('" + u + "', {mode: 'no-cors'}).then(() => postMessage('worker-fetched'), () => postMessage('worker-stopped'))";
      const w = new Worker(URL.createObjectURL(new Blob([code], {type: 'application/javascript'})));
      w.onmessage = ev => r(ev.data); w.onerror = () => r('worker-error'); });
    else if (how === 'image') out = await new Promise(r => { const i = new Image(); i.onload = () => r('image-loaded'); i.onerror = () => r('image-stopped'); i.src = u; });
    if (!reg && !out) out = 'undefined';
  } catch (e) { out = 'threw:' + e.name; }
  if (!out) {
    await Promise.race([navigator.serviceWorker.ready, new Promise(r => setTimeout(r, 3000))]);
    const sw = reg.active || reg.installing || reg.waiting;
    out = !sw ? 'no-worker' : await new Promise(res => {
      navigator.serviceWorker.addEventListener('message', ev => res('worker:' + ev.data));
      sw.postMessage(u); setTimeout(() => res('worker:timeout'), 4000); });
  }
  document.title = 'done:' + out;
})();
</script>"""

WORKER = (b"self.addEventListener('message', ev => { fetch(ev.data, {mode: 'no-cors'})"
          b".then(r => ev.source.postMessage('fetched'), e => ev.source.postMessage('err'));});")


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        HITS.append((self.server.server_address[0], path))
        if self.server.server_address[0] == "127.0.0.2":
            body, kind = b"SECRET", "text/plain"
        elif path == "/sw.js":
            body, kind = WORKER, "application/javascript"
        elif path == "/p":
            body, kind = PAGE.encode(), "text/html"
        else:
            body, kind = b"<h1>blank</h1>", "text/html"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def port():
    first = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    number = first.server_address[1]
    try:
        second = ThreadingHTTPServer(("127.0.0.2", number), _Handler)
    except OSError:
        first.server_close()
        pytest.skip("127.0.0.2 not available")
    for s in (first, second):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        yield number
    finally:
        for s in (first, second):
            s.shutdown()
            s.server_close()


def _engine(name, **kwargs):
    e = BrowserEngine(headless=True, browser_engine=name, **kwargs)
    try:
        e.start()
    except Exception as ex:
        try:
            e.stop()
        except Exception:
            pass
        pytest.skip(f"no {name}: {ex}")
    return e


# These two start their own browser, so they run before the shared one below
# exists: Playwright's sync API allows one running instance per thread.
@pytest.mark.parametrize("name", ["chromium", "camoufox"])
def test_a_block_added_to_a_running_browser_is_enforced(port, name):
    e = _engine(name, allowed_domains="", blocked_domains="", block_private=False)
    try:
        page = e._page
        HITS.clear()
        page.goto(f"http://127.0.0.2:{port}/s", timeout=15000)      # no rules yet: a local page opens
        assert _refused_hits()
        page.goto(f"http://localhost:{port}/blank", timeout=15000)
        e.refuse_private()
        HITS.clear()
        said = page.evaluate("() => fetch('/blank').then(r => 'fetched', e => 'stopped')")
        assert said == "stopped"                                     # the open page's own request
        with pytest.raises(Exception):
            page.goto(f"http://127.0.0.2:{port}/s", timeout=10000)
        assert not HITS, HITS
    finally:
        e.stop()


@pytest.fixture(scope="module", params=["chromium", "camoufox"])
def engine(request):
    # 127.0.0.2 is the refused host: it is not on the allow-list.
    e = _engine(request.param, allowed_domains=["localhost", "127.0.0.1"])
    try:
        yield e
    finally:
        e.stop()


def _run(page, port, how):
    """Load the page that tries `how` and return what its own script reported."""
    HITS.clear()
    page.goto(f"http://localhost:{port}/p?how={how}&u=http://127.0.0.2:{port}/s", timeout=15000)
    page.wait_for_function("document.title.startsWith('done:')", timeout=20000)
    return page.title()[5:]


def _refused_hits():
    return [h for h in HITS if h[0] == "127.0.0.2"]


@pytest.mark.parametrize("how", ["plain", "proto", "delete", "iframe", "iframe-src"])
def test_a_page_script_cannot_register_a_service_worker(engine, port, how):
    said = _run(engine._page, port, how)
    assert said == "threw:SecurityError", said
    assert not [h for h in HITS if h[1] == "/sw.js"], "the worker script was fetched"
    assert not _refused_hits()


@pytest.mark.parametrize("how", ["ws", "ws-iframe"])
def test_a_page_script_cannot_open_a_websocket_to_a_refused_host(engine, port, how):
    said = _run(engine._page, port, how)
    assert said == "threw:SecurityError", said
    assert not _refused_hits()


# Chromium stops a cross-origin request to a loopback address by itself, so on
# Chromium the navigation test and the late-block test are the proof.
@pytest.mark.parametrize("how,stopped", [("fetch", "fetch-stopped"), ("image", "image-stopped"),
                                         ("worker", "worker-stopped")])
def test_a_page_request_to_a_refused_host_never_leaves_the_browser(engine, port, how, stopped, request):
    if how == "worker" and engine._browser_engine == "camoufox":
        # KNOWN GAP: Camoufox's driver does not report a request made inside a
        # Web Worker, so no route handler sees it and the policy cannot stop
        # it. Chromium does. Strict, so this shouts the day it starts passing.
        request.applymarker(pytest.mark.xfail(strict=True, reason="Camoufox does not route worker requests"))
    said = _run(engine._page, port, how)
    assert said == stopped, said
    assert not _refused_hits()


def test_a_navigation_to_a_refused_host_never_leaves_the_browser(engine, port):
    HITS.clear()
    with pytest.raises(Exception):
        engine._page.goto(f"http://127.0.0.2:{port}/s", timeout=10000)
    assert not _refused_hits()


def test_camoufox_keeps_request_interception_alive():
    cfg = stealth.get_camoufox_config()
    # With this pref off Firefox calls no route handler: the policy sees nothing.
    assert cfg["firefox_user_prefs"].get("dom.serviceWorkers.enabled", True) is True
    # Without this the "mw:" prefix is refused and the guards stay invisible to pages.
    assert cfg["main_world_eval"] is True


def test_guard_scripts_are_sent_to_the_page_world():
    class Context:
        def __init__(self):
            self.scripts = []

        def add_init_script(self, script):
            self.scripts.append(script)

    plain, isolated = Context(), Context()
    stealth.mark_isolated_init(isolated)
    for c in (plain, isolated):
        stealth.apply_sw_lock(c)
    assert len(plain.scripts) == 1 and not plain.scripts[0].startswith("mw:")
    # Camoufox gets it twice: the isolated world evaluate() uses, and the page's.
    assert [x.startswith("mw:") for x in isolated.scripts] == [False, True]
    assert "ServiceWorkerContainer" in isolated.scripts[1]
    # The fingerprint patches are not a guard and stay where they were.
    stealth.apply_stealth(isolated)
    assert len(isolated.scripts) == 3 and not isolated.scripts[2].startswith("mw:")
