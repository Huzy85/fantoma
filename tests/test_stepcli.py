"""The step commands: command line in, one request to the keeper, text and exit code out."""

import json
import os
import subprocess
import sys

import pytest

from fantoma import stepcli, stepd

BACKEND = "step_fake_backend:FakeSession"
HERE = os.path.dirname(os.path.abspath(__file__))


class Wire:
    """Stands in for the keeper: records requests and answers from a script."""

    def __init__(self, monkeypatch):
        self.sent = []
        self.ensured = []
        self.closed = []
        self.replies = {}
        self.started = True
        self.live = []
        monkeypatch.setattr(stepd, "ensure", self.ensure)
        monkeypatch.setattr(stepd, "request", self.request)
        monkeypatch.setattr(stepd, "close", self.close)
        monkeypatch.setattr(stepd, "list_sessions", lambda: self.live)

    def ensure(self, name, options=None, backend=None):
        self.ensured.append((name, options))
        return {"ok": True, "session": name}, self.started

    def request(self, name, cmd, args=None, deadline=stepd.DEFAULT_DEADLINE):
        self.sent.append((name, cmd, args or {}, deadline))
        reply = self.replies.get(cmd, {"ok": True, "code": 0, "text": f"{cmd} done", "error": "", "url": "https://x.example/"})
        if isinstance(reply, Exception):
            raise reply
        return dict(reply)

    def close(self, name):
        self.closed.append(name)
        if name == "ghost":
            raise stepd.NoSession("none")
        return {"ok": True, "text": f"Session '{name}' closed."}


@pytest.fixture
def wire(monkeypatch):
    monkeypatch.delenv("FANTOMA_SESSION", raising=False)
    monkeypatch.delenv("FANTOMA_CDP_URL", raising=False)
    monkeypatch.delenv("FANTOMA_PROXY", raising=False)
    return Wire(monkeypatch)


def run(capsys, *argv):
    code = stepcli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


# ── which command lines are step commands ───────────────────

@pytest.mark.parametrize("argv,expected", [
    (["open", "https://a.example"], True), (["click", "3"], True), (["sessions"], True),
    (["read"], True), (["read", "--out", "page.md"], True), (["read", "--session", "a"], True),
    (["read", "https://a.example", "--session", "a"], True),
    (["read", "https://a.example"], False), (["read", "--selector", "main", "a.example"], False),
    (["read", "a.example", "--json"], False),
    (["run", "do a thing"], False), (["setup"], False), ([], False), (["--help"], False),
])
def test_which_command_lines_are_step_commands(argv, expected):
    assert stepcli.handles(argv) is expected


def test_the_fantoma_command_hands_step_commands_over(monkeypatch):
    from fantoma import cli
    seen = []
    monkeypatch.setattr(stepcli, "main", lambda argv: seen.append(argv) or 3)
    monkeypatch.setattr(sys, "argv", ["fantoma", "click", "4"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 3 and seen == [["click", "4"]]


def test_a_step_command_starts_without_loading_a_browser_or_the_agent():
    code = ("import sys; sys.argv=['fantoma','click']; import fantoma.cli as c\n"
            "try: c.main()\nexcept SystemExit: pass\n"
            "bad=[m for m in sys.modules if m.split('.')[0] in ('playwright','patchright','camoufox','httpx','openai','mcp')]\n"
            "print(bad)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.stdout.strip() == "[]", out.stdout + out.stderr


# ── open ────────────────────────────────────────────────────

def test_open_starts_a_keeper_and_sends_only_the_options_given(wire, capsys):
    code, out, err = run(capsys, "open", "https://shop.example.com")
    assert (code, out, err) == (0, "open done\n", "")
    assert wire.ensured == [("default", {"front": "cli"})]
    assert wire.sent == [("default", "open", {"url": "https://shop.example.com", "options": {}}, stepd.OPEN_DEADLINE)]


def test_open_options(wire, capsys):
    run(capsys, "open", "shop.example.com", "--session", "work", "--browser", "chromium", "--profile", "me",
        "--allow", "example.com,example.org", "--allow", "cdn.example.net", "--block", "ads.example.com",
        "--allow-local", "--headed", "--timeout", "30")
    options = {"browser": "chromium", "profile": "me", "allow": "example.com,example.org,cdn.example.net",
               "block": "ads.example.com", "allow_local": True, "headed": True}
    assert wire.ensured == [("work", {"front": "cli", **options})]
    assert wire.sent == [("work", "open", {"url": "shop.example.com", "options": options}, 30.0)]


def test_cdp_address_and_proxy_come_from_the_environment_too(wire, capsys, monkeypatch):
    monkeypatch.setenv("FANTOMA_CDP_URL", "http://127.0.0.1:9222")
    monkeypatch.setenv("FANTOMA_PROXY", "http://u:p@proxy.example:8080")
    monkeypatch.setenv("FANTOMA_SESSION", "envname")
    run(capsys, "open", "a.example")
    name, options = wire.ensured[0]
    assert name == "envname"
    assert options["cdp_url"] == "http://127.0.0.1:9222" and options["browser"] == "chromium"
    assert options["proxy"].endswith(":8080")


def test_a_failed_first_open_does_not_leave_a_keeper_behind(wire, capsys):
    wire.replies["open"] = {"ok": False, "code": 4, "text": "", "error": "blocked: 10.0.0.1 is a local address"}
    code, out, err = run(capsys, "open", "http://10.0.0.1/")
    assert code == 4 and out == "" and "local address" in err
    assert wire.closed == ["default"]


def test_a_failed_open_on_a_session_that_was_already_there_keeps_it(wire, capsys):
    wire.started = False
    wire.replies["open"] = {"ok": False, "code": 1, "text": "", "error": "could not open"}
    assert run(capsys, "open", "https://a.example")[0] == 1
    assert wire.closed == []


def test_a_wall_keeps_the_session_and_prints_the_page_and_the_reason(wire, capsys):
    wire.replies["open"] = {"ok": False, "code": 4, "text": "<untrusted_web_content>...", "error": "blocked: bot check"}
    code, out, err = run(capsys, "open", "https://a.example")
    assert code == 4 and out.startswith("<untrusted_web_content>") and err == "blocked: bot check\n"
    assert wire.closed == []


def test_a_keeper_that_breaks_during_open_is_closed(wire, capsys):
    wire.replies["open"] = stepd.StepError("session 'default' did not answer within 120 s.")
    code, out, err = run(capsys, "open", "https://a.example")
    assert code == 1 and "did not answer" in err and wire.closed == ["default"]


# ── the other commands ──────────────────────────────────────

@pytest.mark.parametrize("argv,cmd,args", [
    (["snapshot"], "snapshot", {"all": False, "hint": ""}),
    (["snapshot", "--all"], "snapshot", {"all": True, "hint": ""}),
    (["snapshot", "--max", "15", "--for", "checkout button"], "snapshot", {"all": False, "max": 15, "hint": "checkout button"}),
    (["click", "9"], "click", {"element": "9", "full": False}),
    (["click", "[9]", "--full"], "click", {"element": "[9]", "full": True}),
    (["type", "2", "blue kettle", "--enter"], "type", {"element": "2", "text": "blue kettle", "enter": True, "full": False}),
    (["type", "2", ""], "type", {"element": "2", "text": "", "enter": False, "full": False}),
    (["select", "5", "Price (low to high)"], "select", {"element": "5", "option": "Price (low to high)", "full": False}),
    (["press", "Escape"], "press", {"key": "Escape", "full": False}),
    (["scroll"], "scroll", {"direction": "down", "full": False}),
    (["scroll", "up"], "scroll", {"direction": "up", "full": False}),
    (["goto", "a.example/x"], "goto", {"url": "a.example/x"}),
    (["back"], "back", {}),
    (["tabs"], "tabs", {}),
    (["tab", "1"], "tab", {"tab": "1"}),
    (["read"], "read", {}),
    (["read", "a.example", "--session", "default", "--max-chars", "0"], "read", {"url": "a.example", "max_chars": 0}),
])
def test_each_command_sends_one_request(wire, capsys, argv, cmd, args):
    code, out, err = run(capsys, *argv)
    assert code == 0 and err == ""
    assert [(c, a) for _, c, a, _ in wire.sent] == [(cmd, args)]
    assert wire.ensured == []          # only `open` starts a keeper


def test_screenshot_sends_a_full_path(wire, capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run(capsys, "screenshot", "shot.png")
    assert wire.sent[0][2] == {"path": str(tmp_path / "shot.png")}


@pytest.mark.parametrize("argv", [
    [], ["click"], ["type"], ["type", "2"], ["type", "2", "text", "--secret", "pw"], ["select", "2"],
    ["scroll", "sideways"], ["snapshot", "--max", "lots"], ["open"], ["open", "a.example", "--browser", "netscape"],
    ["click", "3", "--session", "bad name!"], ["evaluate", "document.cookie"], ["eval", "1"], ["js", "1"],
])
def test_bad_usage_exits_2_and_sends_nothing(wire, capsys, argv):
    try:
        code = stepcli.main(list(argv))
    except SystemExit as e:
        code = e.code
    err = capsys.readouterr().err
    assert code == 2 and err.strip()
    assert wire.sent == []


def test_exit_codes_and_streams_follow_the_reply(wire, capsys):
    wire.replies["click"] = {"ok": False, "code": 1, "text": "", "error": "[9] is gone. Run: fantoma snapshot"}
    assert run(capsys, "click", "9") == (1, "", "[9] is gone. Run: fantoma snapshot\n")
    wire.replies["click"] = stepd.NoSession("no open session 'default'. Run: fantoma open URL")
    code, out, err = run(capsys, "click", "9")
    assert code == 3 and out == "" and "fantoma open URL" in err
    wire.replies["click"] = {"ok": False, "error": "no code given"}
    assert run(capsys, "click", "9")[0] == 1


def test_json_prints_the_whole_reply_on_one_line(wire, capsys):
    wire.replies["click"] = {"ok": False, "code": 1, "text": "", "error": "[9] is gone.", "url": "https://x.example/"}
    code, out, err = run(capsys, "click", "9", "--json")
    assert code == 1 and err == ""
    assert json.loads(out) == {"ok": False, "code": 1, "text": "", "error": "[9] is gone.", "url": "https://x.example/"}
    wire.replies["tabs"] = stepd.NoSession("no open session")
    code, out, err = run(capsys, "tabs", "--json")
    assert code == 3 and json.loads(out)["error"] == "no open session"


def test_out_writes_the_page_to_a_file_and_prints_only_where(wire, capsys, tmp_path):
    wire.replies["snapshot"] = {"ok": True, "code": 0, "text": "line one\nline two", "error": ""}
    path = tmp_path / "page.txt"
    code, out, err = run(capsys, "snapshot", "--all", "--out", str(path))
    assert code == 0 and path.read_text() == "line one\nline two\n"
    assert out == f"Wrote 2 lines (17 characters) to {path}\n"
    code, out, err = run(capsys, "snapshot", "--out", str(tmp_path / "nowhere" / "page.txt"))
    assert code == 1 and "FileNotFoundError" in err


def test_a_picture_is_never_printed(wire, capsys):
    wire.replies["screenshot"] = {"ok": True, "code": 0, "text": "Saved.", "error": "", "png_b64": "AAAA"}
    code, out, err = run(capsys, "screenshot", "/tmp/x.png", "--json")
    assert "png_b64" not in out


# ── close and sessions ──────────────────────────────────────

def test_close_is_safe_to_repeat(wire, capsys):
    assert run(capsys, "close") == (0, "Session 'default' closed.\n", "")
    assert run(capsys, "close", "--session", "ghost") == (0, "No session 'ghost' is open.\n", "")


def test_close_all_and_sessions(wire, capsys):
    assert run(capsys, "sessions") == (0, "No open sessions.\n", "")
    assert run(capsys, "close", "--all") == (0, "No open sessions.\n", "")
    wire.live = [{"session": "a", "browser": "camoufox", "url": "https://a.example/", "idle_for": 60, "idle_limit": 1800},
                 {"session": "b", "browser": "chromium", "url": "", "idle_for": 0, "idle_limit": 1800}]
    code, out, err = run(capsys, "sessions")
    assert "a  camoufox  https://a.example/  closes itself in 29 min if unused" in out
    assert "b  chromium  (no page yet)" in out
    code, out, err = run(capsys, "close", "--all")
    assert wire.closed[-2:] == ["a", "b"] and out.count("closed.") == 2


# ── secrets ─────────────────────────────────────────────────

@pytest.fixture
def secrets(tmp_path, monkeypatch):
    path = tmp_path / "secrets.env"
    path.write_text("# logins\nplain_pw=first-use-secret\n\n[https://*.shop.example.com]\n"
                    "shop_user = petra\nshop_pass=\"correct horse = battery\"\nnot a name=x\n")
    path.chmod(0o600)
    monkeypatch.setenv("FANTOMA_SECRETS_FILE", str(path))
    monkeypatch.delenv("FANTOMA_SECRET_API_KEY", raising=False)
    return path


def test_a_secret_is_read_from_the_file_with_its_site(wire, capsys, secrets):
    code, out, err = run(capsys, "type", "2", "--secret", "shop_pass", "--enter")
    assert code == 0
    assert wire.sent[0][2] == {"element": "2", "enter": True, "full": False, "text": "correct horse = battery",
                               "secret": "shop_pass", "site": "https://*.shop.example.com"}
    assert "correct horse" not in out + err
    run(capsys, "type", "2", "--secret", "plain_pw")
    assert wire.sent[1][2]["site"] == "" and wire.sent[1][2]["text"] == "first-use-secret"


def test_a_secret_can_come_from_the_environment(wire, capsys, secrets, monkeypatch):
    monkeypatch.setenv("FANTOMA_SECRET_API_KEY", "from-the-environment")
    run(capsys, "type", "2", "--secret", "api-key")
    assert wire.sent[0][2]["text"] == "from-the-environment" and wire.sent[0][2]["site"] == ""


def test_an_ordinary_environment_variable_is_not_a_secret_source(wire, capsys, secrets, monkeypatch):
    monkeypatch.setenv("HOME_TOKEN", "do-not-type-me")
    code, out, err = run(capsys, "type", "2", "--secret", "HOME_TOKEN")
    assert code == 2 and wire.sent == [] and "do-not-type-me" not in out + err


def test_an_unknown_secret_names_the_file_and_what_is_in_it_but_no_values(wire, capsys, secrets):
    code, out, err = run(capsys, "type", "2", "--secret", "nope")
    assert code == 2 and wire.sent == []
    assert str(secrets) in err and "plain_pw, shop_pass, shop_user" in err and "FANTOMA_SECRET_NOPE" in err
    assert "petra" not in err and "correct horse" not in err


def test_a_secrets_file_other_users_can_read_is_refused(wire, capsys, secrets):
    secrets.chmod(0o644)
    code, out, err = run(capsys, "type", "2", "--secret", "shop_pass")
    assert code == 1 and wire.sent == []
    assert f"chmod 600 {secrets}" in err and "correct horse" not in err


def test_secret_names_are_checked(wire, capsys, secrets):
    assert run(capsys, "type", "2", "--secret", "../etc/passwd")[0] == 2 and wire.sent == []


# ── against a real keeper ───────────────────────────────────

@pytest.fixture
def keeper_env(monkeypatch):
    import tempfile
    folder = tempfile.mkdtemp(prefix="fc-", dir="/tmp")     # a socket path must stay short
    monkeypatch.setenv("FANTOMA_SESSION_DIR", folder)
    monkeypatch.setenv("PYTHONPATH", HERE)
    monkeypatch.setenv("FANTOMA_SESSION_IDLE", "30")
    monkeypatch.delenv("FANTOMA_SESSION", raising=False)
    real = stepd.ensure
    monkeypatch.setattr(stepd, "ensure", lambda name, options=None, backend=None: real(name, options, BACKEND))
    yield
    for s in stepd.list_sessions():
        try:
            stepd.close(s["session"])
        except stepd.StepError:
            pass
    import shutil
    shutil.rmtree(folder, ignore_errors=True)


def test_open_act_close_through_a_real_keeper(keeper_env, capsys):
    assert run(capsys, "click", "1")[0] == 3
    code, out, err = run(capsys, "open", "https://example.com", "--session", "t1")
    assert code == 0, err
    code, out, err = run(capsys, "sessions")
    assert code == 0 and out.startswith("t1  ")
    assert run(capsys, "tabs", "--session", "t1")[0] == 0
    assert run(capsys, "tabs")[0] == 3                 # the default session was never opened
    assert run(capsys, "close", "--session", "t1")[0] == 0
    assert run(capsys, "tabs", "--session", "t1")[0] == 3
    assert run(capsys, "sessions")[1] == "No open sessions.\n"
