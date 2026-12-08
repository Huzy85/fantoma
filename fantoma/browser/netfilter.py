"""The site rules, enforced inside Camoufox as well.

Camoufox's driver does not report a request made inside a Web Worker, so no
route handler ever sees it: a page could start a worker and have it fetch any
address, past the allow-list, the block-list and the local-address block.
Chromium reports those requests, so this is a Camoufox gap only.

The fix is a small add-on, written out fresh for each browser and loaded at
launch. Firefox shows an add-on every request the browser makes whatever
started it (page, worker, shared worker, a worker started by a worker,
importScripts, WebSocket), and lets it cancel the request before anything is
sent. The add-on carries the same rules DomainPolicy.permits applies:

  - a host on the block-list is refused;
  - with an allow-list, a host not on it is refused;
  - with any rule on, a local or home-network host is refused unless the
    allow-list names it;
  - with block_private, a name is also looked up (browser.dns.resolve, 3 s,
    cached 60 s) and refused when any address is local or the lookup fails.

It is never meant to be stricter than the Python side. Requests the route
handler does see are still decided there too; a refused one is simply cancelled
a moment earlier, inside the browser.

A PAC file was tried first and dropped: a proxy set through Playwright takes
priority over it, so every worker request went out through the proxy.

Two things the add-on cannot be asked directly, because Playwright cannot open
an add-on's own pages:

  - "are you running yet?" It is not, for the first second or two after launch.
  - "start refusing local addresses" (refuse_private on a running browser).

Both are asked with a request to a made-up host, <token>.invalid, from a blank
page. The token is random per browser and is never shown to a web page. A
route on that one page answers "open" to anything sent there, so the request
can never leave the machine. The add-on cancels the paths it knows, which the
page sees as a failed fetch: that failure is the answer. A third path, /pass,
is one the add-on lets through, and it must come back "open" first; that proves
the failed fetch came from the add-on and not from a broken route.

FANTOMA_CAMOUFOX_FILTER=0 leaves the add-on out (worker requests are then
unchecked on Camoufox, as before 0.14.0).
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import tempfile
import time

from fantoma.browser.domains import HOST_RULES_JS, _is_private_host

log = logging.getLogger("fantoma.netfilter")

READY_TIMEOUT = 20.0

# verdict(cfg, url) is DomainPolicy.permits for a network URL, minus the name
# lookup: true (let it go), false (refuse) or "lookup" (let it go only if the
# name resolves to public addresses). cfg.allowed is [[pattern, isPrivate], ...]
# with the second value worked out in Python, so the two sides cannot disagree
# about which allow-list entries open a local host.
RULES_JS = r"""
const rules = (() => {
""" + HOST_RULES_JS + r"""
  const SCHEMES = ['http:', 'https:', 'ws:', 'wss:', 'ftp:'];
  const literal = (shown) => shown.startsWith('[') || /^(\d+)\.(\d+)\.(\d+)\.(\d+)$/.test(shown);
  // An address as a lookup returns it: no brackets, maybe a %zone.
  const privateAddress = (a) => {
    a = String(a).split('%')[0].toLowerCase();
    return isPrivate(a.includes(':') ? '[' + a + ']' : a);
  };
  const verdict = (cfg, url) => {
    let u;
    try { u = new URL(url); } catch (e) { return true; }
    if (!SCHEMES.includes(u.protocol)) return true;
    if (!cfg.allowed.length && !cfg.blocked.length && !cfg.blockPrivate) return true;
    const shown = u.hostname.toLowerCase().replace(/\.+$/, '');
    const host = shown.replace(/^\[/, '').replace(/\]$/, '');
    if (!host) return false;
    if (cfg.blocked.some(p => matches(host, p))) return false;
    const named = cfg.allowed.filter(a => matches(host, a[0]));
    if (cfg.allowed.length && !named.length) return false;
    if (isPrivate(shown) && !named.length) return false;
    if (cfg.blockPrivate && !named.some(a => a[1])) {
      if (literal(shown)) return !isPrivate(shown);
      return 'lookup';
    }
    return true;
  };
  return {verdict, privateAddress, isPrivate, matches, hostOf: (url) => new URL(url).hostname.toLowerCase().replace(/\.+$/, '')};
})();
"""

_BACKGROUND_JS = r"""
const CFG = __CFG__;
""" + RULES_JS + r"""
let blockPrivate = CFG.blockPrivate;
const SIGNAL = CFG.token + '.invalid';
const seen = new Map();   // host -> [time, private]

const lookup = (host) => {
  const now = Date.now(), hit = seen.get(host);
  if (hit && now - hit[0] < 60000) return Promise.resolve(hit[1]);
  const asked = browser.dns.resolve(host).then(
      r => !r.addresses || !r.addresses.length || r.addresses.some(rules.privateAddress),
      () => true);
  const late = new Promise(done => setTimeout(() => done(true), 3000));
  return Promise.race([asked, late]).then(priv => {
    if (seen.size > 2048) seen.clear();
    seen.set(host, [Date.now(), priv]);
    return priv;
  });
};

browser.webRequest.onBeforeRequest.addListener(details => {
  let u;
  try { u = new URL(details.url); } catch (e) { return {}; }
  if (u.hostname === SIGNAL) {
    if (u.pathname === '/pass') return {};
    if (u.pathname === '/refuse-private') blockPrivate = true;
    return {cancel: true};
  }
  const v = rules.verdict({allowed: CFG.allowed, blocked: CFG.blocked, blockPrivate}, details.url);
  if (v === true) return {};
  if (v === false) return {cancel: true};
  return lookup(rules.hostOf(details.url)).then(priv => priv ? {cancel: true} : {});
}, {urls: ['<all_urls>']}, ['blocking']);
"""

_MANIFEST = {
    "manifest_version": 2,
    "name": "Site rules",
    "version": "1.0",
    "browser_specific_settings": {"gecko": {"id": "site-rules@local"}},
    "permissions": ["webRequest", "webRequestBlocking", "<all_urls>", "dns"],
    "background": {"scripts": ["background.js"]},
}

_ASK = "u => fetch(u, {cache: 'no-store'}).then(r => r.text(), () => 'cut')"


class FilterNotReady(RuntimeError):
    """The in-browser filter did not answer. The site rules cannot be trusted
    for requests made by a page's background scripts, so the browser is not
    used."""


def enabled() -> bool:
    return os.environ.get("FANTOMA_CAMOUFOX_FILTER", "1").strip().lower() not in ("0", "false", "no")


def policy_config(policy, token: str = "") -> dict:
    """The policy as the add-on reads it."""
    return {
        "allowed": [[p, _is_private_host(p.removeprefix("*."))] for p in policy.allowed],
        "blocked": list(policy.blocked),
        "blockPrivate": bool(policy.block_private),
        "token": token,
    }


class CamoufoxFilter:
    """One generated add-on, for one browser."""

    def __init__(self, policy):
        self.token = secrets.token_hex(16)
        self.block_private = bool(policy.block_private)
        self.path = tempfile.mkdtemp(prefix="fantoma-rules-")
        with open(os.path.join(self.path, "manifest.json"), "w", encoding="utf-8") as fh:
            json.dump(_MANIFEST, fh)
        with open(os.path.join(self.path, "background.js"), "w", encoding="utf-8") as fh:
            fh.write(_BACKGROUND_JS.replace("__CFG__", json.dumps(policy_config(policy, self.token))))

    def _ask(self, page, path: str, timeout: float) -> None:
        """Send `path` to the add-on from `page` (a blank page) and wait until
        it is cancelled. Raises FilterNotReady when it never is."""
        base = f"http://{self.token}.invalid"
        pattern = base + "/**"

        def backstop(route):
            route.fulfill(status=200, body="open", headers={
                "access-control-allow-origin": "*", "content-type": "text/plain",
                "cache-control": "no-store"})

        page.route(pattern, backstop)
        try:
            deadline = time.monotonic() + timeout
            n = 0
            while True:
                n += 1
                if page.evaluate(_ASK, f"{base}/pass?{n}") != "open":
                    raise FilterNotReady("the filter check could not be run in this browser")
                if page.evaluate(_ASK, f"{base}/{path}?{n}") == "cut":
                    return
                if time.monotonic() > deadline:
                    raise FilterNotReady(
                        f"the in-browser request filter did not start within {timeout:.0f} s, so requests "
                        "from a page's background scripts could get past the site rules. Start again; "
                        "if it keeps happening, use browser_engine='chromium', or set "
                        "FANTOMA_CAMOUFOX_FILTER=0 to run without the filter.")
                page.wait_for_timeout(100)
        finally:
            try:
                page.unroute(pattern, backstop)
            except Exception:
                pass

    def wait_ready(self, page, timeout: float = READY_TIMEOUT) -> None:
        self._ask(page, "ready", timeout)

    def refuse_private(self, page, timeout: float = READY_TIMEOUT) -> None:
        """Tell the running add-on to start refusing local addresses. It can
        only be turned on, never off."""
        self._ask(page, "refuse-private", timeout)
        self.block_private = True

    def remove(self) -> None:
        shutil.rmtree(self.path, ignore_errors=True)
