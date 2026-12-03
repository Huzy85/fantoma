"""The fresh-context checker, as wired into the navigator loop."""

from unittest.mock import MagicMock, PropertyMock, patch

from fantoma.navigator import Navigator
from fantoma.planner import Subtask
from fantoma.state_tracker import StateTracker


def _run(verdicts, monkeypatch, enabled=True):
    """Model clicks once then says DONE forever; checker answers `verdicts`."""
    if enabled:
        monkeypatch.setenv("FANTOMA_DONE_CHECK", "1")
    else:
        monkeypatch.delenv("FANTOMA_DONE_CHECK", raising=False)
    page = MagicMock()
    type(page).url = PropertyMock(return_value="https://site.com/a")
    page.title.return_value = "T"
    page.inner_text.return_value = "body"
    f = MagicMock()
    f._engine.get_page.return_value = page
    f._dom.extract.return_value = "[0] button 'Add'"
    f._dom.extract_content.return_value = "content"
    f._dom.signature.return_value = ("button", "Add")
    f._dom.find_index_for_target.return_value = None
    f.get_state.return_value = {"aria_tree": "cart: empty", "url": "https://site.com/a"}
    f.click_element.return_value = {"success": True, "state": {"url": "https://site.com/a"}}
    llm = MagicMock()
    llm.chat.side_effect = lambda m, max_tokens=0: (
        "NO\n" + "cart empty" if "browser task was really completed" in m[0]["content"]
        and next(verdicts) == "NO" else
        "YES\nbadge shows 1" if "browser task was really completed" in m[0]["content"]
        else "CLICK [0]\nDONE")
    calls = {"n": 0}
    real = llm.chat.side_effect

    def chat(m, max_tokens=0):
        calls["n"] += 1
        return real(m, max_tokens)
    llm.chat.side_effect = chat
    nav = Navigator()
    with patch("fantoma.navigator.aria_snapshot", return_value={}), \
         patch("fantoma.navigator.aria_diff", return_value=""), \
         patch("fantoma.navigator.classify_blocker", return_value=None):
        return nav.execute(Subtask("Click the Add button", "act", "done"), f, llm,
                           StateTracker(), max_steps=8)


def test_always_no_ends_unverified_failure(monkeypatch):
    r = _run(iter(["NO"] * 10), monkeypatch)
    assert r.status == "failed" and r.failure_reason == "done_unverified"
    assert "cart empty" in r.data


def test_yes_lets_done_through(monkeypatch):
    r = _run(iter(["YES"] * 10), monkeypatch)
    assert r.status == "done"


def test_no_then_yes_recovers(monkeypatch):
    r = _run(iter(["NO", "YES", "YES"]), monkeypatch)
    assert r.status == "done"


def test_disabled_never_consults_checker(monkeypatch):
    r = _run(iter(["NO"] * 10), monkeypatch, enabled=False)
    assert r.status == "done"
