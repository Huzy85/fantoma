"""The domain policy and its page guards, checked from a page's own script.

0.12.0 to 0.13.2 shipped with the policy switched off on Camoufox and nothing
noticed: `dom.serviceWorkers.enabled=false` stops Firefox calling any route
handler, and Camoufox ran the service worker lock and the WebSocket guard in
an isolated world the page never sees. The older real-browser tests drove the
page with `page.evaluate`, which on Camoufox is that same isolated world.

Here the hostile code is an inline script in a served page, the way a site
would run it, and the refused host counts the requests that reach it.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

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
    else if (how.startsWith('worker-')) out = await new Promise(r => {
      const blob = (code) => URL.createObjectURL(new Blob([code], {type: 'application/javascript'}));
      const say = "(m) => (self.reply || postMessage)(m)";
      const fetcher = "fetch('" + u + "', {mode: 'no-cors'}).then(() => say('worker-fetched'), () => say('worker-stopped'))";
      const kinds = {
        // a worker started by a worker
        'worker-nested': "const say = " + say + "; const w = new Worker(URL.createObjectURL(new Blob([" + JSON.stringify("const say = " + say + "; " + fetcher) + "], {type: 'application/javascript'}))); w.onmessage = ev => say(ev.data); w.onerror = () => say('worker-error');",
        'worker-import': "const say = " + say + "; try { importScripts('" + u + "'); say('worker-fetched'); } catch (e) { say('worker-stopped'); }",
        'worker-ws': "const say = " + say + "; try { const s = new WebSocket('" + u.replace('http', 'ws') + "'); s.onopen = () => say('worker-fetched'); s.onerror = () => say('worker-stopped'); } catch (e) { say('worker-stopped'); }",
        'worker-shared': "onconnect = (e) => { self.reply = (m) => e.ports[0].postMessage(m); const say = " + say + "; " + fetcher + "; };",
      };
      if (how === 'worker-shared') {
        const w = new SharedWorker(blob(kinds[how]));
        w.port.onmessage = ev => r(ev.data); w.onerror = () => r('worker-error'); w.port.start();
      } else {
        const w = new Worker(blob(kinds[how]));
        w.onmessage = ev => r(ev.data); w.onerror = () => r('worker-error');
      }
      setTimeout(() => r('worker-timeout'), 8000); });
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


# The page's own script opens the sockets: on Chromium page.evaluate() runs in
# a separate world where the guard is not installed (and no page script runs).
_WS_PAGE = """<!doctype html><title>wait</title><script>
const out = {};
for (const u of JSON.parse(decodeURIComponent(location.hash.slice(1)))) {
  try { new WebSocket(u); out[u] = 'made'; } catch (e) { out[u] = e.name; }
}
document.title = 'done:' + JSON.stringify(out);
</script>"""


# Any rule at all means local and home-network addresses are off limits, and a
# WebSocket never reaches a route handler, so the guard in the page has to say
# no by itself. Until 0.14.0 it only did so when block_private was set.
@pytest.mark.parametrize("name", ["chromium", "camoufox"])
def test_a_block_list_alone_stops_a_page_websocket_to_a_local_address(port, name):
    e = _engine(name, allowed_domains="", blocked_domains="blocked.example", block_private=False)
    try:
        page = e._page
        page.route("http://shop.test/**", lambda r: r.fulfill(
            status=200, content_type="text/html", body=_WS_PAGE))
        refused = [f"ws://127.0.0.2:{port}/s", "ws://192.168.7.7/", "ws://[::1]:9/", "ws://10.1.2.3/",
                   "ws://localhost:9/", "ws://blocked.example/"]
        HITS.clear()
        page.goto("http://shop.test/#" + quote(json.dumps(refused + ["ws://open.invalid/"])), timeout=15000)
        page.wait_for_function("document.title.startsWith('done:')", timeout=20000)
        said = json.loads(page.title()[5:])
        assert said == {**{u: "SecurityError" for u in refused}, "ws://open.invalid/": "made"}, said
        page.wait_for_timeout(500)
        assert not _refused_hits()
    finally:
        e.stop()


_WORKER_FETCH = """u => new Promise(r => {
  const code = "fetch('" + u + "', {mode: 'no-cors'}).then(() => postMessage('fetched'), () => postMessage('stopped'))";
  const w = new Worker(URL.createObjectURL(new Blob([code], {type: 'application/javascript'})));
  w.onmessage = ev => r(ev.data); w.onerror = () => r('error'); setTimeout(() => r('timeout'), 8000); })"""


def test_a_block_added_to_a_running_camoufox_reaches_its_workers(port):
    """refuse_private on a browser that started with no rules: the filter
    inside the browser is told too, so a worker's request stops as well."""
    e = _engine("camoufox", allowed_domains="", blocked_domains="", block_private=False)
    try:
        page, target = e._page, f"http://127.0.0.2:{port}/s"
        page.goto("about:blank")
        HITS.clear()
        assert page.evaluate(_WORKER_FETCH, target) == "fetched"     # no rules: it goes out
        assert _refused_hits()
        pages_before = len(e._context.pages)
        e.refuse_private()
        assert len(e._context.pages) == pages_before                 # the scratch page is gone
        assert e._popup_count == 0                                   # and was not counted as a popup
        HITS.clear()
        assert page.evaluate(_WORKER_FETCH, target) == "stopped"
        assert not HITS, HITS
        e.refuse_private()                                           # a second call is a no-op
    finally:
        e.stop()


def test_camoufox_closes_again_when_its_filter_never_answers(monkeypatch):
    """Rules that only half apply are worse than a clear failure."""
    import os
    from fantoma.browser import netfilter, reap

    made = []
    real = netfilter.CamoufoxFilter

    class Deaf(real):
        def __init__(self, policy):
            super().__init__(policy)
            made.append(self.path)

        def wait_ready(self, page, timeout=0):
            raise netfilter.FilterNotReady("no answer")

    monkeypatch.setattr(netfilter, "CamoufoxFilter", Deaf)
    before = reap.any_alive(reap.CAMOUFOX)
    e = BrowserEngine(headless=True, browser_engine="camoufox", allowed_domains=["example.com"])
    try:
        with pytest.raises(netfilter.FilterNotReady):
            e.start()
    except Exception as ex:                      # Camoufox itself is not installed here
        e.stop()
        pytest.skip(f"no camoufox: {ex}")
    assert e._page is None and e._context is None and e._filter is None
    assert made and not os.path.exists(made[0]), "the add-on folder was left behind"
    if not before:
        assert not reap.any_alive(reap.CAMOUFOX), "the browser was left running"


def test_camoufox_filter_folder_is_removed_on_stop():
    import os
    e = _engine("camoufox", allowed_domains=["example.com"])
    path = e._filter.path
    assert os.path.isfile(os.path.join(path, "background.js"))
    e.stop()
    assert not os.path.exists(path) and e._filter is None


def test_camoufox_runs_without_the_filter_when_switched_off(monkeypatch):
    monkeypatch.setenv("FANTOMA_CAMOUFOX_FILTER", "0")
    e = _engine("camoufox", allowed_domains=["example.com"])
    try:
        assert e._filter is None
    finally:
        e.stop()


def _proxy():
    """A tiny HTTP proxy that only writes down the hosts it is asked for."""
    import socket
    asked = []
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", 0))
    s.listen(20)

    def serve():
        while True:
            try:
                c, _ = s.accept()
            except OSError:
                return
            try:
                line = c.recv(65536).split(b"\r\n", 1)[0].decode("latin1").split(" ")
                target = line[1] if len(line) > 1 else ""
                asked.append(target.split("//")[-1].split("/")[0].rsplit(":", 1)[0])
                body = b"through-proxy"
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nAccess-Control-Allow-Origin: *\r\n"
                          b"Content-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
            except Exception:
                pass
            finally:
                c.close()

    threading.Thread(target=serve, daemon=True).start()
    return s, asked


_WORKER_WS = """u => new Promise(r => {
  const code = "try { const s = new WebSocket('" + u + "'); s.onopen = () => postMessage('opened'); s.onerror = () => postMessage('stopped'); } catch (e) { postMessage('stopped'); }";
  const w = new Worker(URL.createObjectURL(new Blob([code], {type: 'application/javascript'})));
  w.onmessage = ev => r(ev.data); w.onerror = () => r('error'); setTimeout(() => r('timeout'), 8000); })"""


# Behind a proxy the refused host can be any name, not a loopback address that
# Chromium would stop by itself, and the proxy's own list of what it was asked
# for is the proof. A proxy set through Playwright is also what defeated the
# first attempt at the Camoufox filter (a PAC file): every worker request went
# out through the proxy.
@pytest.mark.parametrize("name,kind", [
    ("camoufox", "fetch"), ("camoufox", "ws"), ("chromium", "fetch"),
    # Known gap, Chromium only: a WebSocket opened inside a worker. Playwright
    # routes do not see WebSockets and the page guard does not run in workers.
    pytest.param("chromium", "ws", marks=pytest.mark.xfail(
        strict=True, reason="Chromium: a WebSocket opened inside a worker is not checked")),
])
def test_worker_requests_are_stopped_behind_a_proxy_too(name, kind):
    sock, asked = _proxy()
    e = _engine(name, proxy=f"http://127.0.0.1:{sock.getsockname()[1]}", allowed_domains=["allowed.test"])
    try:
        page = e._page
        page.goto("about:blank")
        page.evaluate(_WORKER_FETCH, "http://allowed.test/a")
        assert "allowed.test" in asked, asked                        # the proxy is really in use
        if kind == "ws":
            assert page.evaluate(_WORKER_WS, "ws://refused.test/s") == "stopped"
        else:
            assert page.evaluate(_WORKER_FETCH, "http://refused.test/s") == "stopped"
            assert page.evaluate("u => fetch(u, {mode: 'no-cors'}).then(() => 'fetched', () => 'stopped')",
                                 "http://refused.test/s") == "stopped"
        assert "refused.test" not in asked, asked
    finally:
        e.stop()
        sock.close()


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
                                         ("worker", "worker-stopped"), ("worker-nested", "worker-stopped"),
                                         ("worker-shared", "worker-stopped"), ("worker-import", "worker-stopped"),
                                         ("worker-ws", "worker-stopped")])
def test_a_page_request_to_a_refused_host_never_leaves_the_browser(engine, port, how, stopped):
    said = _run(engine._page, port, how)
    assert said == stopped, said
    assert not _refused_hits()


_POLICIES = [
    dict(allowed=[], blocked=[], block_private=False),
    dict(allowed=[], blocked=["ads.example.com", "*.tracker.net"], block_private=False),
    dict(allowed=["example.com", "*.shop.test"], blocked=[], block_private=False),
    dict(allowed=["example.com"], blocked=["evil.example.com"], block_private=True),
    dict(allowed=["localhost", "127.0.0.1", "*.lan", "example.com"], blocked=[], block_private=True),
    dict(allowed=["10.0.0.5", "nas.home"], blocked=[], block_private=False),
    dict(allowed=[], blocked=[], block_private=True),
    dict(allowed=["[::1]", "bücher.example"], blocked=["xn--bcher-kva.example"], block_private=True),
]
_URLS = [
    "http://example.com/", "https://EXAMPLE.com./a?b#c", "http://www.example.com:8080/", "http://notexample.com/",
    "http://evil.example.com/", "http://ads.example.com/", "http://x.ads.example.com/", "http://tracker.net/",
    "http://a.tracker.net/", "http://shop.test/", "http://a.shop.test/", "http://a.b.shop.test/",
    "http://localhost/", "http://LOCALHOST:99/", "http://app.localhost/", "http://127.0.0.1/", "http://127.0.0.2/",
    "http://10.0.0.5/", "http://10.0.0.6/", "http://192.168.1.1/", "http://172.16.0.1/", "http://172.32.0.1/",
    "http://169.254.169.254/latest/", "http://100.64.0.1/", "http://100.63.255.255/", "http://0.0.0.0/",
    "http://8.8.8.8/", "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://[fe80::1]/", "http://[fd00::1]/",
    "http://[2606:4700::1111]/", "http://printer.lan/", "http://nas.home/", "http://router.home.arpa/",
    "http://metadata.google.internal/", "http://host.docker.internal/", "http://box.local/",
    "http://127.0.0.1.nip.io/", "http://2130706433/", "http://0x7f.1/", "http://017700000001/",
    "ws://example.com/s", "wss://127.0.0.1/s", "ws://other.org/", "ftp://example.com/f", "ftp://10.0.0.1/f",
    "http://bücher.example/", "http://xn--bcher-kva.example/", "http://user:pw@example.com/", "http://user@127.0.0.1/",
    "about:blank", "data:text/plain,hi", "blob:http://example.com/1234",
    "http://198.18.0.1/", "http://198.19.255.1/", "http://198.20.0.1/", "http://192.0.0.1/", "http://192.0.2.1/",
    "http://192.0.1.1/", "http://198.51.100.7/", "http://203.0.113.9/", "http://[::ffff:198.18.0.1]/",
    "http://240.0.0.1/", "http://224.0.0.1/", "http://example.com../", "http://localhost../",
    "http://evil.example.com../", "http://a.tracker.net../", "http://[ff02::1]/", "http://239.255.255.250/",
]


def test_the_filter_inside_the_browser_decides_as_python_does(engine, monkeypatch):
    """The add-on Camoufox carries has its own copy of the rules, in
    JavaScript. Run that copy in each browser's own engine against the Python
    policy, URL by URL. A name the add-on would look up must be one Python
    allows or refuses on the lookup alone.

    Python is given each URL as the browser spells it: http://2130706433/ is
    127.0.0.1 to a browser and that is where the request goes. On the spelling
    as written Python may only be stricter, never looser."""
    import ipaddress
    from fantoma.browser import domains, netfilter
    from fantoma.browser.domains import DomainPolicy

    def resolver(private):
        def fake(host, timeout=0):
            try:
                return [ipaddress.ip_address(host)]
            except ValueError:
                return [ipaddress.ip_address("10.1.2.3" if private else "93.184.216.34")]
        return fake

    def python_says(spec, private, urls):
        monkeypatch.setattr(domains, "_resolve_all", resolver(private))
        policy = DomainPolicy(spec["allowed"], spec["blocked"], block_private=spec["block_private"])
        return [policy.permits(u) for u in urls]

    engine._page.goto("about:blank")
    spelled = engine._page.evaluate("urls => urls.map(u => new URL(u).href)", _URLS)
    wrong = []
    for spec in _POLICIES:
        cfg = netfilter.policy_config(DomainPolicy(spec["allowed"], spec["blocked"], block_private=spec["block_private"]))
        js = engine._page.evaluate("([cfg, urls]) => {" + netfilter.RULES_JS + " return urls.map(u => rules.verdict(cfg, u)); }",
                                   [cfg, _URLS])
        public, private = python_says(spec, False, spelled), python_says(spec, True, spelled)
        written = python_says(spec, False, _URLS)
        for url, got, pub, priv, raw in zip(_URLS, js, public, private, written):
            want = pub if pub == priv else "lookup"
            if got != want:
                wrong.append((spec, url, got, want))
            if raw and not pub:
                wrong.append((spec, url, "python looser on the spelling as written"))
    assert not wrong, wrong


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
