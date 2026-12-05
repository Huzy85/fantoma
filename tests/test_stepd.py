"""The session keeper, run for real around a fake browser.

Every test starts actual keeper processes (`python -m fantoma.stepd`) in a
private folder and talks to them over their sockets.
"""

import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time

import pytest

from fantoma import stepd

FAKE = "step_fake_backend:FakeSession"
HERE = os.path.dirname(os.path.abspath(__file__))


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A process that has exited but not been collected yet still answers.
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


def _gone(pid: int, wait: float = 8.0) -> bool:
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def sess(monkeypatch):
    """A private session folder, and a clean-up that leaves no keeper behind."""
    folder = tempfile.mkdtemp(prefix="fs-", dir="/tmp")
    os.chmod(folder, 0o700)
    monkeypatch.setenv("FANTOMA_SESSION_DIR", folder)
    monkeypatch.setenv("PYTHONPATH", HERE)
    monkeypatch.delenv("FANTOMA_SESSION_IDLE", raising=False)
    monkeypatch.delenv("FANTOMA_MAX_SESSIONS", raising=False)
    pids: list[int] = []

    def start(name="default", **options):
        options.setdefault("marker", os.path.join(folder, name))
        info, started = stepd.ensure(name, options, backend=FAKE)
        pids.append(info["pid"])
        return info, started

    start.folder = folder
    yield start
    os.environ["FANTOMA_SESSION_DIR"] = folder   # a test may have pointed it elsewhere
    for info in stepd.list_sessions():
        pids.append(info["pid"])
        try:
            stepd.close(info["session"])
        except stepd.StepError:
            pass
    for pid in pids:
        if not _gone(pid, wait=3):
            os.kill(pid, signal.SIGKILL)   # test clean-up only
    shutil.rmtree(folder, ignore_errors=True)


def test_start_and_two_commands_share_one_session(sess):
    info, started = sess()
    assert started and info["session"] == "default" and info["pid"] != os.getpid()

    one = stepd.request("default", "echo", {"text": "a", "url": "https://example.com/"})
    two = stepd.request("default", "echo", {"text": "b"})

    assert (one["ok"], one["text"], one["count"]) == (True, "a", 1)
    assert (two["text"], two["count"]) == ("b", 2)
    # One thread owns the browser for the life of the session.
    assert one["thread"] == two["thread"]
    assert stepd.ping("default")["url"] == "https://example.com/"


def test_a_second_open_reuses_the_session(sess):
    first, started = sess()
    again, started_again = sess()
    assert started and not started_again
    assert again["pid"] == first["pid"]


def test_the_keeper_lets_go_of_the_caller(sess):
    info, _ = sess()
    stat_line = open(f"/proc/{info['pid']}/stat").read().rsplit(")", 1)[1].split()
    parent, session_id = int(stat_line[1]), int(stat_line[3])
    assert parent != os.getpid()
    assert session_id != os.getsid(0)
    assert os.readlink(f"/proc/{info['pid']}/fd/0") == "/dev/null"


def test_folder_socket_and_log_are_for_the_user_only(sess):
    sess()
    stepd.request("default", "echo", {"text": "x"})
    mode = lambda p: stat.S_IMODE(os.stat(p).st_mode)
    assert mode(sess.folder) == 0o700
    assert mode(stepd.socket_path("default")) == 0o600
    assert stat.S_ISSOCK(os.stat(stepd.socket_path("default")).st_mode)
    assert mode(stepd.log_path("default")) == 0o600


def test_a_named_folder_others_can_open_is_refused(sess, monkeypatch):
    loose = os.path.join(sess.folder, "loose")
    os.mkdir(loose, 0o755)
    os.chmod(loose, 0o755)
    monkeypatch.setenv("FANTOMA_SESSION_DIR", loose)
    with pytest.raises(stepd.StepError, match="chmod 700"):
        stepd.ensure("default", {}, backend=FAKE)
    assert os.listdir(loose) == []


def test_idle_session_closes_the_browser_and_exits(sess, monkeypatch):
    monkeypatch.setenv("FANTOMA_SESSION_IDLE", "1")
    info, _ = sess()
    assert info["idle_limit"] == 1
    stepd.request("default", "echo", {"text": "x"})
    child = stepd.request("default", "child")["pid"]

    assert _gone(info["pid"])
    assert _gone(child), "the browser must die with the keeper"
    assert not os.path.exists(stepd.socket_path("default"))
    assert os.path.exists(os.path.join(sess.folder, "default.closed"))
    assert "idle for 1 s" in open(stepd.log_path("default")).read()


def test_a_running_command_is_not_cut_off_by_the_idle_limit(sess, monkeypatch):
    monkeypatch.setenv("FANTOMA_SESSION_IDLE", "1")
    sess()
    assert stepd.request("default", "sleep", {"seconds": 2.5})["text"] == "slept"


def test_keeper_killed_mid_command_gives_a_plain_error_and_a_fresh_start(sess):
    info, _ = sess()
    errors = []

    def run():
        try:
            stepd.request("default", "sleep", {"seconds": 30})
        except stepd.StepError as e:
            errors.append(str(e))

    t = threading.Thread(target=run)
    t.start()
    time.sleep(0.5)
    os.kill(info["pid"], signal.SIGKILL)   # the fault under test
    t.join(10)

    assert errors and "stopped while running" in errors[0] and "fantoma open" in errors[0]
    # Its socket file is still there and nothing listens on it.
    assert os.path.exists(stepd.socket_path("default"))
    assert stepd.ping("default") is None
    fresh, started = sess()
    assert started and fresh["pid"] != info["pid"]
    assert stepd.request("default", "echo", {"text": "x"})["count"] == 1


@pytest.mark.parametrize("kind", ["dead socket", "plain file"])
def test_stale_socket_file_is_replaced(sess, kind):
    path = os.path.join(sess.folder, "default.sock")
    if kind == "dead socket":
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(path)
        s.close()
    else:
        open(path, "w").close()
    with pytest.raises(stepd.NoSession):
        stepd.request("default", "echo")
    info, started = sess()
    assert started
    assert stepd.request("default", "echo", {"text": "x"})["ok"]


def test_no_session_is_its_own_error(sess):
    with pytest.raises(stepd.NoSession) as e:
        stepd.request("work", "echo")
    assert e.value.code == stepd.NO_SESSION == 3
    assert "fantoma open URL --session work" in str(e.value)
    with pytest.raises(stepd.NoSession):
        stepd.close("work")


def test_two_sessions_side_by_side(sess):
    a, _ = sess("a")
    b, _ = sess("b")
    assert a["pid"] != b["pid"]
    stepd.request("a", "echo", {"text": "1"})
    stepd.request("a", "echo", {"text": "2"})
    assert stepd.request("b", "echo", {"text": "x"})["count"] == 1
    assert stepd.request("a", "echo", {"text": "3"})["count"] == 3
    assert [s["session"] for s in stepd.list_sessions()] == ["a", "b"]

    stepd.close("a")
    assert _gone(a["pid"])
    assert stepd.request("b", "echo", {"text": "y"})["count"] == 2


def test_one_session_too_many_is_refused_with_the_open_ones(sess, monkeypatch):
    monkeypatch.setenv("FANTOMA_MAX_SESSIONS", "2")
    sess("a")
    sess("b")
    with pytest.raises(stepd.StepError) as e:
        sess("c")
    message = str(e.value)
    assert "a, b" in message and "limit is 2" in message and "fantoma close" in message
    assert not os.path.exists(os.path.join(sess.folder, "c.sock"))
    # Reusing an open one is not a new session, and closing one frees a place.
    assert sess("a")[1] is False
    stepd.close("a")
    assert sess("c")[1] is True


def test_default_limit_is_four(monkeypatch):
    monkeypatch.delenv("FANTOMA_MAX_SESSIONS", raising=False)
    assert stepd.max_sessions() == 4
    monkeypatch.setenv("FANTOMA_MAX_SESSIONS", "nonsense")
    assert stepd.max_sessions() == 4


@pytest.mark.parametrize("name", ["", "../x", "a/b", "-x", "a b", "a.b", "x" * 33, "a\nb", None])
def test_bad_session_name_is_refused(sess, name):
    with pytest.raises(stepd.BadUsage) as e:
        stepd.ensure(name, {}, backend=FAKE)
    assert e.value.code == 2
    with pytest.raises(stepd.BadUsage):
        stepd.request(name, "echo")
    assert [f for f in os.listdir(sess.folder) if f != "sessions.lock"] == []


def test_good_session_names():
    for name in ["default", "a", "shop-2", "A1", "x" * 32]:
        assert stepd.check_name(name) == name


def test_socket_path_too_long_says_what_to_do(sess, monkeypatch):
    deep = os.path.join(sess.folder, "d" * 100)
    os.mkdir(deep, 0o700)
    monkeypatch.setenv("FANTOMA_SESSION_DIR", deep)
    with pytest.raises(stepd.StepError, match="FANTOMA_SESSION_DIR"):
        stepd.ensure("default", {}, backend=FAKE)
    assert os.listdir(deep) == []


def test_two_opens_at_once_start_one_keeper(sess):
    results, errors = [], []

    def run():
        try:
            results.append(sess("race"))
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(40)

    assert not errors
    assert len({info["pid"] for info, _ in results}) == 1
    assert sorted(started for _, started in results) == [False, False, False, True]
    stepd.request("race", "echo", {"text": "x"})
    assert len(open(os.path.join(sess.folder, "race.started")).read().split()) == 1


def test_two_opens_from_two_processes_start_one_keeper(sess):
    code = ("import sys, json; from fantoma import stepd; "
            f"info, started = stepd.ensure('race', {{}}, backend={FAKE!r}); "
            "print(json.dumps([info['pid'], started]))")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([os.path.dirname(HERE), HERE]))
    procs = [subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, env=env) for _ in range(3)]
    outs = [p.communicate(timeout=60) for p in procs]
    assert all(p.returncode == 0 for p in procs), outs
    import json
    got = [json.loads(out) for out, _ in outs]
    assert len({pid for pid, _ in got}) == 1
    assert sorted(started for _, started in got) == [False, False, True]


def test_hung_command_hits_its_deadline_and_the_session_is_killed(sess):
    info, _ = sess()
    child = stepd.request("default", "child")["pid"]
    assert _alive(child)

    began = time.monotonic()
    reply = stepd.request("default", "sleep", {"seconds": 600}, deadline=1)
    took = time.monotonic() - began

    assert reply["ok"] is False
    assert "did not answer within 1 s" in reply["error"] and "fantoma open" in reply["error"]
    assert took < 4
    assert _gone(info["pid"])
    assert _gone(child), "a hung browser is killed, not left running"
    assert not os.path.exists(stepd.socket_path("default"))
    # The next command starts fresh.
    fresh, started = sess()
    assert started and stepd.request("default", "echo", {"text": "x"})["count"] == 1


def test_the_client_has_its_own_deadline(sess, monkeypatch):
    # A keeper too far gone to enforce its deadline: the client still returns.
    path = os.path.join(sess.folder, "stuck.sock")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen(4)
    monkeypatch.setattr(stepd, "CLIENT_GRACE", 0.5)
    try:
        began = time.monotonic()
        with pytest.raises(stepd.StepError, match="did not answer within 1 s"):
            stepd.request("stuck", "echo", deadline=1)
        assert time.monotonic() - began < 4
        # `close` on it frees the name.
        monkeypatch.setattr(stepd, "CLOSE_WAIT", -9)
        assert "did not answer" in stepd.close("stuck")["text"]
        assert not os.path.exists(path)
    finally:
        server.close()


def test_a_command_behind_a_slow_one_is_told_to_try_again(sess):
    info, _ = sess()
    slow = {}
    t = threading.Thread(target=lambda: slow.update(stepd.request("default", "sleep", {"seconds": 3})))
    t.start()
    time.sleep(0.5)

    assert stepd.ping("default")["busy"] == "sleep"      # answered while busy
    reply = stepd.request("default", "echo", {"text": "x"}, deadline=1)
    t.join(10)

    assert reply["ok"] is False and "still running" in reply["error"]
    assert slow.get("text") == "slept"
    # The session lived through it, and the refused command never ran.
    assert stepd.ping("default")["pid"] == info["pid"]
    assert stepd.request("default", "echo", {"text": "y"})["count"] == 2


def test_removing_the_socket_shuts_the_keeper_down(sess):
    info, _ = sess()
    stepd.request("default", "echo", {"text": "x"})
    os.unlink(stepd.socket_path("default"))
    assert _gone(info["pid"])
    assert os.path.exists(os.path.join(sess.folder, "default.closed"))


def test_a_keeper_never_removes_a_socket_that_replaced_its_own(sess):
    info, _ = sess()
    path = stepd.socket_path("default")
    os.unlink(path)
    other = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    other.bind(path)
    other.listen(1)
    try:
        assert _gone(info["pid"])
        assert os.path.exists(path)
    finally:
        other.close()


def test_close_closes_the_browser_and_frees_the_name(sess):
    info, _ = sess()
    stepd.request("default", "echo", {"text": "x"})
    child = stepd.request("default", "child")["pid"]

    reply = stepd.close("default")

    assert reply["ok"] and "closed" in reply["text"]
    assert _gone(info["pid"]) and _gone(child)
    assert not os.path.exists(stepd.socket_path("default"))
    assert os.path.exists(os.path.join(sess.folder, "default.closed"))
    assert stepd.list_sessions() == []
    with pytest.raises(stepd.NoSession):
        stepd.close("default")


def test_sigterm_closes_cleanly(sess):
    info, _ = sess()
    stepd.request("default", "echo", {"text": "x"})
    os.kill(info["pid"], signal.SIGTERM)
    assert _gone(info["pid"])
    assert os.path.exists(os.path.join(sess.folder, "default.closed"))
    assert not os.path.exists(stepd.socket_path("default"))


def test_typed_text_never_reaches_the_log(sess):
    sess()
    stepd.request("default", "echo", {"text": "hunter2-secret", "element": 7,
                                      "url": "https://example.com/login"})
    log = open(stepd.log_path("default")).read()
    assert "hunter2-secret" not in log
    assert "text=<14 chars>" in log and "element=7" in log and "example.com/login" in log


def test_options_reach_the_session_but_not_the_command_line(sess):
    info, _ = sess(proxy="http://user:pw-123@proxy.example:8080")
    stepd.request("default", "echo", {"text": "x"})
    cmdline = open(f"/proc/{info['pid']}/cmdline").read()
    assert "pw-123" not in cmdline
    assert "pw-123" not in open(stepd.log_path("default")).read()


def test_a_failing_command_is_reported_and_the_session_lives(sess):
    info, _ = sess()
    boom = stepd.request("default", "boom")
    bad = stepd.request("default", "bad")
    assert boom["ok"] is False and "RuntimeError: it broke" in boom["error"]
    assert bad["ok"] is False
    assert stepd.request("default", "echo", {"text": "x"})["ok"]
    assert stepd.ping("default")["pid"] == info["pid"]


def test_internal_commands_cannot_be_sent_from_outside(sess):
    info, _ = sess()
    stepd.request("default", "echo", {"text": "x"})
    reply = stepd.request("default", "__close__")
    assert reply["ok"] is False and reply["code"] == 2
    assert not os.path.exists(os.path.join(sess.folder, "default.closed"))
    assert stepd.ping("default")["pid"] == info["pid"]


def test_garbage_on_the_socket_is_ignored(sess):
    info, _ = sess()
    for junk in (b"not json\n", b"[1, 2]\n", b'{"cmd": 5}\n', b""):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(3)
        s.connect(stepd.socket_path("default"))
        s.sendall(junk)
        s.shutdown(socket.SHUT_WR)
        assert s.recv(100) == b""
        s.close()
    assert stepd.ping("default")["pid"] == info["pid"]


def test_a_second_keeper_for_the_same_name_steps_aside(sess):
    info, _ = sess()
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([os.path.dirname(HERE), HERE]))
    out = subprocess.run([sys.executable, "-m", "fantoma.stepd", "--session", "default",
                          "--backend", FAKE, "--foreground"], stdin=subprocess.DEVNULL,
                         capture_output=True, text=True, timeout=30, env=env)
    assert out.returncode == 0 and "already has a keeper" in out.stderr
    assert stepd.ping("default")["pid"] == info["pid"]


def test_import_loads_no_browser_library():
    probe = ("import sys, fantoma.stepd; "
             "print(sorted(m for m in sys.modules if m.split('.')[0] in "
             "('camoufox', 'playwright', 'patchright', 'browserforge', 'httpx')))")
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                         timeout=60, env=dict(os.environ, PYTHONPATH=os.path.dirname(HERE)))
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"
