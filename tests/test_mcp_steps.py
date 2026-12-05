"""The MCP step tools: open, snapshot, act, close, over the shared browser."""

import time

import pytest

pytest.importorskip("mcp")

from fantoma import mcp_local, mcp_server
from test_steps import SHOP, FakeBrowser


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    for name in ("FANTOMA_MCP_BACKENDS", "FANTOMA_LLM_URL", "FANTOMA_SESSION_IDLE",
                 "FANTOMA_ALLOWED_DOMAINS", "FANTOMA_BLOCKED_DOMAINS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FANTOMA_SECRETS_FILE", str(tmp_path / "secrets.env"))
    mcp_server._pool = None
    mcp_server._mode = None
    mcp_local._local = None
    FakeBrowser.made.clear()
    monkeypatch.setattr(mcp_server, "_backend_answers", lambda url: False)
    monkeypatch.setattr(mcp_local, "_step_browser", FakeBrowser)
    yield
    if mcp_local._local is not None:
        mcp_local._local._jobs.put((None, None))
    mcp_local._local = None
    mcp_server._pool = None


def text(result) -> str:
    return result.content[0].text


def opened():
    result = mcp_server.fantoma_open(SHOP)
    assert not result.isError, text(result)
    return FakeBrowser.made[-1]


# ── open ────────────────────────────────────────────────────

def test_open_starts_a_browser_and_returns_the_numbered_list():
    result = mcp_server.fantoma_open(SHOP)
    assert not result.isError
    assert '[3] button "Login"' in text(result) and "<untrusted_web_content" in text(result)
    f = FakeBrowser.made[-1]
    assert f.kwargs["block_private"] is True
    assert f.list_limit == 40 and f.delta_words and f.list_dom_order


def test_the_browser_open_started_is_the_one_read_and_login_use():
    f = opened()
    assert mcp_local.local_browser()._fantoma is f
    page = mcp_server.fantoma_read("")
    assert page.success and page.markdown.startswith("# Hello")
    assert ("read", None, 0) in [c[:3] for c in f.calls if c[0] == "read"] or \
        any(c[0] == "read" and c[1] is None for c in f.calls)
    assert len(FakeBrowser.made) == 1


def test_open_refuses_a_local_address_and_says_how_to_allow_it():
    result = mcp_server.fantoma_open("http://127.0.0.1:8000/")
    assert result.isError and "Error (blocked)" in text(result)
    assert "allow_local" in text(result)
    assert not FakeBrowser.made


def test_allow_local_is_passed_to_the_browser():
    result = mcp_server.fantoma_open("http://127.0.0.1:8000/", allow_local=True)
    assert not result.isError, text(result)
    assert FakeBrowser.made[-1].kwargs["block_private"] is False


def test_a_second_open_with_other_options_says_they_were_not_applied():
    opened()
    result = mcp_server.fantoma_open(SHOP, allow_local=True)
    assert not result.isError
    assert "allow-local" in text(result) and "fantoma_close" in text(result)


# ── a session that login or read started ────────────────────

def test_steering_carries_on_in_a_session_another_tool_started():
    """Log in with fantoma_login, then steer: same browser, same cookies."""
    lb = mcp_local.local_browser()
    f = FakeBrowser()
    f.running, f.url = True, SHOP
    lb._fantoma = f
    result = mcp_server.fantoma_snapshot()
    assert not result.isError and '[3] button "Login"' in text(result)
    assert ("refuse_private",) in f.calls          # tightened when the session is taken over
    assert f.list_limit == 40 and f.delta_words
    assert not mcp_server.fantoma_act("click", element=3).isError
    assert ("click", 3) in f.calls and lb._fantoma is f
    assert len(FakeBrowser.made) == 1               # no second browser


def test_taking_over_with_allow_local_leaves_local_addresses_open():
    lb = mcp_local.local_browser()
    f = FakeBrowser()
    lb._fantoma = f
    assert not mcp_server.fantoma_open("http://127.0.0.1:8000/", allow_local=True).isError
    assert ("refuse_private",) not in f.calls


# ── act ─────────────────────────────────────────────────────

def test_act_before_open_says_what_to_call():
    result = mcp_server.fantoma_act("click", element=1)
    assert result.isError and "Error (no session)" in text(result)
    assert "fantoma_open" in text(result)
    assert not FakeBrowser.made


@pytest.mark.parametrize("call, expected", [
    (dict(action="click", element=3), ("click", 3)),
    (dict(action="select", element=2, text="Blue"), ("select", 2, "Blue")),
    (dict(action="press", text="Escape"), ("press", "Escape")),
    (dict(action="scroll"), ("scroll", "down")),
    (dict(action="scroll", text="up"), ("scroll", "up")),
    (dict(action="back"), ("back",)),
    (dict(action="goto", text="https://shop.example.com/cart"), ("navigate", "https://shop.example.com/cart")),
])
def test_each_action_reaches_the_browser(call, expected):
    f = opened()
    result = mcp_server.fantoma_act(**call)
    assert not result.isError, text(result)
    assert expected in f.calls


def test_act_replies_with_the_change_only():
    opened()
    out = text(mcp_server.fantoma_act("click", element=3))
    assert out.startswith("Clicked [3].") and '~ [3] button "Logout"' in out
    assert "textbox" not in out                     # not the whole list again


def test_type_with_enter():
    f = opened()
    result = mcp_server.fantoma_act("type", element=1, text="petra", enter=True)
    assert not result.isError and f.typed == ["petra"]
    assert ("press", "Enter") in f.calls


def test_a_secret_is_looked_up_on_the_server_and_never_shown(monkeypatch):
    monkeypatch.setenv("FANTOMA_SECRET_SHOP_PASS", "correct-horse-9")
    f = opened()
    f.next = {"delta": {"text": "Changed:\n+ text \"you typed correct-horse-9\"", "full": False,
                        "truncated": False}}
    result = mcp_server.fantoma_act("type", element=2, secret="shop_pass")
    assert not result.isError, text(result)
    assert f.typed == ["correct-horse-9"]
    assert "correct-horse-9" not in text(result) and "shop_pass" in text(result)


def test_an_unknown_secret_is_a_bad_call_and_nothing_is_typed():
    f = opened()
    result = mcp_server.fantoma_act("type", element=2, secret="nope")
    assert result.isError and "Error (bad call)" in text(result) and "nope" in text(result)
    assert not f.typed


def test_text_and_secret_together_are_refused():
    f = opened()
    result = mcp_server.fantoma_act("type", element=2, text="x", secret="shop_pass")
    assert result.isError and not f.typed


def test_tab_actions():
    f = opened()
    f.pages.append("https://shop.example.com/help")
    assert "https://shop.example.com/help" in text(mcp_server.fantoma_act("tabs"))
    assert not mcp_server.fantoma_act("tab", element=1).isError
    assert f.here == 1


def test_a_failed_action_is_an_error_result_that_says_what_to_call():
    f = opened()
    f.next = {"success": False, "notes": []}
    result = mcp_server.fantoma_act("click", element=9)
    assert result.isError and "Error (failed)" in text(result)
    assert "fantoma_snapshot" in text(result)


# ── snapshot ────────────────────────────────────────────────

def test_snapshot_passes_the_words_and_the_size():
    f = opened()
    assert not mcp_server.fantoma_snapshot(find="checkout button", max_elements=12).isError
    asked = [c for c in f.calls if c[0] == "get_state"][-1][1]
    assert asked["hint"] == "checkout button" and asked["max_elements"] == 12


# ── close and idle shutdown ─────────────────────────────────

def test_close_stops_the_browser_and_a_second_close_says_so():
    f = opened()
    assert text(mcp_server.fantoma_close()) == "Closed."
    assert ("stop",) in f.calls
    lb = mcp_local.local_browser()
    assert lb._fantoma is None and lb._steps is None
    assert text(mcp_server.fantoma_close()) == "No session was open."
    assert mcp_server.fantoma_act("click", element=1).isError


def test_a_session_left_alone_is_closed(monkeypatch):
    monkeypatch.setenv("FANTOMA_SESSION_IDLE", "1")
    f = opened()
    lb = mcp_local.local_browser()
    deadline = time.monotonic() + 6
    while lb._fantoma is not None and time.monotonic() < deadline:
        time.sleep(0.1)
    assert lb._fantoma is None and lb._steps is None
    assert ("stop",) in f.calls


def test_a_session_in_use_is_kept(monkeypatch):
    monkeypatch.setenv("FANTOMA_SESSION_IDLE", "2")
    f = opened()
    for _ in range(6):
        time.sleep(0.5)
        assert not mcp_server.fantoma_snapshot().isError
    assert ("stop",) not in f.calls


# ── the Docker backends ─────────────────────────────────────

def test_step_tools_need_the_built_in_browser(monkeypatch):
    monkeypatch.setenv("FANTOMA_MCP_BACKENDS", "http://127.0.0.1:7860")
    for result in (mcp_server.fantoma_open(SHOP), mcp_server.fantoma_snapshot(),
                   mcp_server.fantoma_act("click", element=1), mcp_server.fantoma_close()):
        assert result.isError and "built-in browser" in text(result)
    assert not FakeBrowser.made


# ── turning the local-address block on in a running browser ─

class _Routes:
    def __init__(self):
        self.routes, self.scripts = [], []

    def route(self, pattern, handler):
        self.routes.append(handler)

    def add_init_script(self, *a, **k):
        self.scripts.append(a or k)


def test_engine_can_start_refusing_local_addresses_while_running():
    from fantoma.browser.engine import BrowserEngine
    engine = BrowserEngine(allowed_domains="", blocked_domains="", block_private=False)
    engine._context = _Routes()
    assert engine.domain_policy.permits("http://127.0.0.1:9000/")
    engine.refuse_private()
    policy = engine.domain_policy
    assert policy.block_private and not policy.allowed and not policy.blocked
    assert not policy.permits("http://127.0.0.1:9000/")
    assert policy.permits("https://93.184.216.34/")
    assert len(engine._context.routes) == 1          # enforced on the live context
    engine.refuse_private()                          # a second call adds nothing
    assert len(engine._context.routes) == 1


def test_the_late_block_keeps_the_site_lists():
    from fantoma.browser.engine import BrowserEngine
    engine = BrowserEngine(allowed_domains="", blocked_domains="ads.example.com", block_private=False)
    engine._context = _Routes()
    engine.refuse_private()
    assert engine.domain_policy.blocked == ["ads.example.com"]
    assert not engine.domain_policy.permits("https://ads.example.com/x")


def test_fantoma_keeps_the_block_across_a_restart():
    from fantoma.browser_tool import Fantoma
    f = Fantoma(block_private=False)
    f.refuse_private()
    assert f._block_private is True


def test_site_lists_from_the_environment_apply_when_open_gives_none(monkeypatch):
    monkeypatch.setenv("FANTOMA_ALLOWED_DOMAINS", "shop.example.com")
    result = mcp_server.fantoma_open("https://other.example.org/")
    assert result.isError and "Error (blocked)" in text(result)
    assert not mcp_server.fantoma_open(SHOP).isError
    assert FakeBrowser.made[-1].kwargs["allowed_domains"] is None   # left to the environment
