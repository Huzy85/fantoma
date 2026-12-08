"""The generated Camoufox add-on, without a browser. What it does inside one
is in test_policy_real_browser.py."""

import json
import os

from fantoma.browser import netfilter
from fantoma.browser.domains import DomainPolicy


def test_the_addon_carries_the_policy_and_a_fresh_token():
    policy = DomainPolicy(["example.com", "*.lan", "127.0.0.1"], ["ads.example.com"], block_private=True)
    a, b = netfilter.CamoufoxFilter(policy), netfilter.CamoufoxFilter(policy)
    try:
        manifest = json.load(open(os.path.join(a.path, "manifest.json")))
        assert {"webRequest", "webRequestBlocking", "<all_urls>", "dns"} <= set(manifest["permissions"])
        script = open(os.path.join(a.path, "background.js")).read()
        assert "__CFG__" not in script and "__HOST_RULES__" not in script
        cfg = json.loads(script.split("const CFG = ", 1)[1].split(";\n", 1)[0])
        assert cfg["allowed"] == [["example.com", False], ["*.lan", False], ["127.0.0.1", True]]
        assert cfg["blocked"] == ["ads.example.com"] and cfg["blockPrivate"] is True
        assert cfg["token"] == a.token and len(a.token) == 32 and a.token != b.token
        assert a.path != b.path
    finally:
        a.remove()
        b.remove()
    assert not os.path.exists(a.path)
    a.remove()                                   # twice is harmless


def test_the_off_switch(monkeypatch):
    monkeypatch.delenv("FANTOMA_CAMOUFOX_FILTER", raising=False)
    assert netfilter.enabled()
    for off in ("0", "false", "No"):
        monkeypatch.setenv("FANTOMA_CAMOUFOX_FILTER", off)
        assert not netfilter.enabled()
    monkeypatch.setenv("FANTOMA_CAMOUFOX_FILTER", "1")
    assert netfilter.enabled()


class _Page:
    """A page whose add-on answers after `live_after` tries (never, if None)."""

    def __init__(self, live_after, route_works=True):
        self.live_after, self.route_works = live_after, route_works
        self.asked, self.routes, self.waits = [], 0, 0

    def route(self, pattern, handler):
        self.routes += 1

    def unroute(self, pattern, handler):
        self.routes -= 1

    def wait_for_timeout(self, ms):
        self.waits += 1

    def evaluate(self, js, url):
        self.asked.append(url.split("/", 3)[3].split("?")[0])
        if "/pass?" in url:
            return "open" if self.route_works else "cut"
        return "cut" if self.live_after is not None and self.waits >= self.live_after else "open"


def test_the_readiness_wait_retries_until_the_addon_cancels():
    f = netfilter.CamoufoxFilter(DomainPolicy(["example.com"], []))
    try:
        page = _Page(live_after=3)
        f.wait_ready(page, timeout=5)
        assert page.waits == 3 and page.routes == 0
        assert page.asked[:2] == ["pass", "ready"]
    finally:
        f.remove()


def test_a_silent_addon_or_a_broken_check_is_an_error():
    import pytest
    f = netfilter.CamoufoxFilter(DomainPolicy(["example.com"], []))
    try:
        page = _Page(live_after=None)
        with pytest.raises(netfilter.FilterNotReady):
            f.wait_ready(page, timeout=0.05)
        assert page.routes == 0                  # the route is taken off again
        # A fetch that fails before the add-on is even asked proves nothing.
        with pytest.raises(netfilter.FilterNotReady):
            f.refuse_private(_Page(live_after=0, route_works=False), timeout=1)
        assert f.block_private is False
        f.refuse_private(_Page(live_after=0), timeout=1)
        assert f.block_private is True
    finally:
        f.remove()
