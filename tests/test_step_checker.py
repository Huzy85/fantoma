"""Fresh-context completion checker: verdict parsing and fail-open behaviour."""

from fantoma import step_checker as sc


class _LLM:
    def __init__(self, reply=None, boom=False):
        self.reply, self.boom, self.seen = reply, boom, None

    def chat(self, messages, max_tokens=0):
        self.seen = messages
        if self.boom:
            raise RuntimeError("down")
        return self.reply


def test_no_rejects_with_reason():
    ok, why = sc.check_done("add to cart", ["click Add"], "cart 0", "u",
                            _LLM("NO\nCart badge still shows nothing."))
    assert ok is False and "Cart badge" in why


def test_yes_accepts():
    ok, _ = sc.check_done("t", ["a"], "page", "u", _LLM("YES\nBadge shows 1."))
    assert ok is True


def test_fails_open_on_error_empty_and_junk():
    assert sc.check_done("t", [], "p", "u", _LLM(boom=True))[0] is True
    assert sc.check_done("t", [], "p", "u", _LLM(""))[0] is True
    assert sc.check_done("t", [], "p", "u", _LLM(None))[0] is True
    assert sc.check_done("t", [], "p", "u", _LLM("maybe\nunclear"))[0] is True


def test_checker_sees_no_run_reasoning_and_caps_page():
    llm = _LLM("YES\nok")
    sc.check_done("task X", ["a1", "a2"], "P" * 99999, "http://x", llm)
    user = llm.seen[1]["content"]
    assert "task X" in user and "a1" in user and len(user) < 6000


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("FANTOMA_DONE_CHECK", raising=False)
    assert sc.enabled() is False
    monkeypatch.setenv("FANTOMA_DONE_CHECK", "1")
    assert sc.enabled() is True
