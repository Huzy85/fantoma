"""Session keeper for the step commands (`fantoma open`, `click`, `type` ...).

Every terminal command is its own short-lived process, so something has to
hold the browser open between them. That is the keeper: one small background
process per named session. It owns one browser on one thread and listens on a
local socket file. The commands in `stepcli.py` are clients of it.

Standard library only, and no network port.

    ~/.fantoma/run/NAME.sock      the socket (folder 0700, socket 0600);
                                  under $XDG_RUNTIME_DIR/fantoma when that is set
    ~/.fantoma/sessions/NAME.log  what the keeper did, user-only, no typed text

Rules the keeper holds to, each one a fault seen in another browser CLI:

* every command has a deadline, enforced here and in the client. A browser
  that does not answer is killed with the keeper, the caller gets a plain
  error, and the next `open` starts fresh;
* a limit on sessions at once (FANTOMA_MAX_SESSIONS, default 4). One more
  `open` is refused with the names of the open ones;
* session names are letters, digits and dashes, so a name can never point
  outside the folder;
* nothing is ever killed by a saved process number. A keeper counts as alive
  only if it answers on its socket, and a keeper whose socket file has been
  removed or replaced shuts itself down;
* the keeper lets go of the terminal, so the command that started it returns
  at once;
* it closes the browser and exits after FANTOMA_SESSION_IDLE seconds without
  a command (default 1800).

Wire format: one JSON object per line each way, one command per connection.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import fcntl
import importlib
import json
import os
import queue
import re
import signal
import socket
import stat
import subprocess
import sys
import threading
import time

DEFAULT_SESSION = "default"
DEFAULT_IDLE = 1800          # seconds without a command before the keeper exits
DEFAULT_MAX_SESSIONS = 4
DEFAULT_DEADLINE = 60        # seconds one command may take
OPEN_DEADLINE = 120          # `open` also starts the browser
MAX_DEADLINE = 900
CLIENT_GRACE = 5             # the client waits this much longer than the keeper
CLOSE_WAIT = 20              # seconds the browser gets to close cleanly
START_WAIT = 20              # seconds a new keeper gets to answer its first ping
PING_WAIT = 2.0
# sun_path is 104 bytes on macOS (108 on Linux) including the final NUL.
MAX_SOCKET_PATH = 103
MAX_REQUEST = 8 * 1024 * 1024
DEFAULT_BACKEND = "fantoma.steps:StepSession"

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,31}$")

# Exit codes shared with stepcli.
OK, FAILED, USAGE, NO_SESSION, BLOCKED = 0, 1, 2, 3, 4


class StepError(Exception):
    """A failure with a message fit to print and an exit code."""

    code = FAILED

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        if code is not None:
            self.code = code


class BadUsage(StepError):
    code = USAGE


class NoSession(StepError):
    code = NO_SESSION


# ── Names and paths ──────────────────────────────────────────

def check_name(name: str) -> str:
    if not isinstance(name, str) or not _NAME.match(name):
        raise BadUsage(f"session name {name!r} is not allowed: use letters, digits and dashes "
                       "(up to 32, not starting with a dash)")
    return name


def _env_int(name: str, default: int, low: int = 1) -> int:
    try:
        return max(low, int(os.environ.get(name, "").strip() or default))
    except ValueError:
        return default


def idle_limit() -> int:
    return _env_int("FANTOMA_SESSION_IDLE", DEFAULT_IDLE)


def max_sessions() -> int:
    return _env_int("FANTOMA_MAX_SESSIONS", DEFAULT_MAX_SESSIONS)


def _private_dir(path: str, ours: bool = True) -> str:
    """A folder only this user can open. Created if missing.

    One that belongs to somebody else is refused. One that others can open is
    closed to them when it is Fantoma's own (`ours`), and refused when the
    user named it: tightening a folder they chose could break something else.
    """
    os.makedirs(path, mode=0o700, exist_ok=True)
    st = os.stat(path)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise StepError(f"{path} is not a folder owned by you, so no session is kept there. "
                        "Set FANTOMA_SESSION_DIR to a folder of your own.")
    if st.st_mode & 0o077:
        if not ours:
            raise StepError(f"{path} can be opened by other users, so no session is kept there. "
                            f"Run: chmod 700 {path}")
        os.chmod(path, 0o700)
    return path


def _home_dir(leaf: str) -> str:
    base = os.path.expanduser("~/.fantoma")
    os.makedirs(base, exist_ok=True)
    return _private_dir(os.path.join(base, leaf))


def session_dir() -> str:
    """Folder holding the socket files."""
    override = os.environ.get("FANTOMA_SESSION_DIR", "").strip()
    if override:
        return _private_dir(override, ours=False)
    runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if runtime and os.path.isdir(runtime):
        return _private_dir(os.path.join(runtime, "fantoma"))
    return _home_dir("run")


def log_dir() -> str:
    override = os.environ.get("FANTOMA_SESSION_DIR", "").strip()
    if override:
        return _private_dir(override, ours=False)
    return _home_dir("sessions")


def socket_path(name: str) -> str:
    path = os.path.join(session_dir(), check_name(name) + ".sock")
    size = len(os.fsencode(path))
    if size > MAX_SOCKET_PATH:
        raise StepError(f"the socket path is {size} characters and the system allows "
                        f"{MAX_SOCKET_PATH}: {path}. Set FANTOMA_SESSION_DIR to a shorter folder.")
    return path


def log_path(name: str) -> str:
    return os.path.join(log_dir(), check_name(name) + ".log")


# ── Wire ─────────────────────────────────────────────────────

def _send(conn: socket.socket, obj: dict) -> None:
    conn.sendall(json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n")


def _recv(conn: socket.socket, limit: int = 0) -> dict | None:
    """One JSON line, or None if the other side closed first."""
    chunks, size = [], 0
    while True:
        data = conn.recv(65536)
        if not data:
            return None
        chunks.append(data)
        size += len(data)
        if data.endswith(b"\n"):
            break
        if limit and size > limit:
            raise ValueError("request too large")
    return json.loads(b"".join(chunks).decode("utf-8"))


# ── Client side ──────────────────────────────────────────────

def _connect(path: str, timeout: float) -> socket.socket | None:
    """A connection to a listening keeper, or None. Removes a dead socket file.

    "Connection refused" on a socket file means nothing is listening on it,
    which is the one case where deleting the file is safe.
    """
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.settimeout(timeout)
    try:
        conn.connect(path)
        return conn
    except FileNotFoundError:
        conn.close()
        return None
    except ConnectionRefusedError:
        conn.close()
        with contextlib.suppress(OSError):
            os.unlink(path)
        return None
    except OSError:
        conn.close()
        return None


def ping(name: str, timeout: float = PING_WAIT) -> dict | None:
    """The keeper's own account of itself, or None if it does not answer."""
    conn = _connect(socket_path(name), timeout)
    if conn is None:
        return None
    try:
        _send(conn, {"cmd": "ping"})
        reply = _recv(conn)
        return reply if isinstance(reply, dict) and reply.get("ok") else None
    except (OSError, ValueError):
        return None
    finally:
        conn.close()


def request(name: str, cmd: str, args: dict | None = None,
            deadline: float = DEFAULT_DEADLINE) -> dict:
    """Send one command to an open session and return its reply."""
    path = socket_path(name)
    conn = _connect(path, PING_WAIT)
    if conn is None:
        raise NoSession(f"no open session '{name}'. Run: fantoma open URL"
                        + ("" if name == DEFAULT_SESSION else f" --session {name}"))
    flag = "" if name == DEFAULT_SESSION else f" --session {name}"
    try:
        conn.settimeout(deadline + CLIENT_GRACE)
        _send(conn, {"cmd": cmd, "args": args or {}, "deadline": deadline})
        reply = _recv(conn)
    except socket.timeout:
        raise StepError(f"session '{name}' did not answer within {int(deadline)} s. "
                        f"Run: fantoma close{flag}, then fantoma open URL{flag}")
    except (OSError, ValueError) as e:
        raise StepError(f"session '{name}' broke off ({e}). Run: fantoma open URL{flag}")
    finally:
        conn.close()
    if reply is None:
        raise StepError(f"session '{name}' stopped while running the command. "
                        f"Run: fantoma open URL{flag}")
    return reply


def list_sessions() -> list[dict]:
    """Every session that answers on its socket. Dead socket files are removed."""
    folder = session_dir()
    found = []
    for entry in sorted(os.listdir(folder)):
        if not entry.endswith(".sock"):
            continue
        name = entry[:-5]
        if not _NAME.match(name):
            continue
        info = ping(name)
        if info:
            found.append(info)
    return found


@contextlib.contextmanager
def _locked(path: str):
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _log_tail(name: str, lines: int = 6) -> str:
    try:
        with open(log_path(name), "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 4000))
            return "\n".join(f.read().decode("utf-8", "replace").splitlines()[-lines:])
    except OSError:
        return ""


def ensure(name: str, options: dict | None = None, backend: str | None = None) -> tuple[dict, bool]:
    """Make sure session `name` has a keeper. Returns (its ping reply, started now).

    One lock covers the check, the count and the start, so two `open`
    commands at the same moment start one keeper and the limit holds.
    """
    check_name(name)
    folder = session_dir()
    socket_path(name)  # length check before anything is started
    with _locked(os.path.join(folder, "sessions.lock")):
        info = ping(name)
        if info:
            return info, False
        live = list_sessions()
        limit = max_sessions()
        if len(live) >= limit:
            names = ", ".join(s.get("session", "?") for s in live)
            raise StepError(f"{len(live)} sessions are already open ({names}) and the limit is "
                            f"{limit}. Close one first: fantoma close --session NAME")
        # Nothing answered. A file still there belongs to a keeper that is
        # stuck or gone; with its socket removed it shuts itself down.
        with contextlib.suppress(OSError):
            os.unlink(socket_path(name))
        _spawn(name, options or {}, backend)
        end = time.monotonic() + START_WAIT
        while time.monotonic() < end:
            info = ping(name, timeout=0.5)
            if info:
                return info, True
            time.sleep(0.05)
        tail = _log_tail(name)
        raise StepError(f"session '{name}' did not start within {START_WAIT} s."
                        + (f" Last lines of {log_path(name)}:\n{tail}" if tail else ""))


def _spawn(name: str, options: dict, backend: str | None) -> None:
    """Start a keeper that has let go of this terminal.

    Its output goes to the log file and its options arrive on stdin (a proxy
    address can hold a password, and a command line is readable by every user
    on the machine). The keeper forks once more and the first process exits,
    so nothing is left for this process to wait on.
    """
    log = log_path(name)
    with contextlib.suppress(OSError):
        if os.path.getsize(log) > 1_000_000:
            os.replace(log, log + ".1")
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.fchmod(fd, 0o600)
        # The keeper must run the same code as this command, wherever it is
        # started from.
        env = dict(os.environ)
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env["PYTHONPATH"] = here + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        cmd = [sys.executable, "-m", "fantoma.stepd", "--session", name]
        if backend:
            cmd += ["--backend", backend]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=fd, stderr=fd,
                                start_new_session=True, close_fds=True, env=env)
    finally:
        os.close(fd)
    try:
        proc.communicate(json.dumps(options).encode("utf-8"), timeout=START_WAIT)
    except subprocess.TimeoutExpired:
        pass


def close(name: str) -> dict:
    """Close a session. Raises NoSession if there is none."""
    try:
        return request(name, "close", deadline=CLOSE_WAIT + 10)
    except NoSession:
        raise
    except StepError:
        # It is there but does not answer. Removing its socket is the signal
        # a keeper watches for, and it frees the name either way.
        with contextlib.suppress(OSError):
            os.unlink(socket_path(name))
        return {"ok": True, "text": f"Session '{name}' did not answer. Its socket was removed, "
                                    "and it shuts down as soon as it notices."}


# ── Keeper side ──────────────────────────────────────────────

def _stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _note(message: str) -> None:
    sys.stderr.write(f"{_stamp()} {message}\n")
    sys.stderr.flush()


def _descendants() -> list[int]:
    """Every process below this one, read from the live process table now."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "ppid="], capture_output=True,
                             text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    children: dict[int, list[int]] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            children.setdefault(int(parts[1]), []).append(int(parts[0]))
    found, todo = [], [os.getpid()]
    while todo:
        for child in children.get(todo.pop(), []):
            found.append(child)
            todo.append(child)
    return found


def _kill_descendants() -> int:
    """The browser dies with the keeper. Returns how many were killed."""
    killed = 0
    for pid in _descendants():
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)
            killed += 1
    return killed


def _load_backend(spec: str):
    module, _, attr = spec.partition(":")
    return getattr(importlib.import_module(module), attr)


class Keeper:
    """One session: a socket, a worker thread that owns the browser, a clock."""

    def __init__(self, name: str, options: dict | None = None,
                 backend: str = DEFAULT_BACKEND, idle: int | None = None):
        self.name = check_name(name)
        self.options = options or {}
        self.backend_spec = backend
        self.idle = idle if idle is not None else idle_limit()
        self.path = socket_path(name)
        self._jobs: queue.Queue = queue.Queue()
        self._busy: str | None = None
        self._last_used = time.monotonic()
        self._started = time.time()
        self._url = ""
        self._stop = threading.Event()
        self._finish_lock = threading.Lock()
        self._closing = False
        self._open_replies = 0
        self._replies_lock = threading.Lock()
        self._server: socket.socket | None = None
        self._inode: tuple | None = None

    # ── lifecycle ──

    def bind(self) -> bool:
        """Take the socket. False if another keeper already answers on it."""
        if ping(self.name, timeout=1.0):
            return False
        with contextlib.suppress(OSError):
            os.unlink(self.path)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            server.bind(self.path)
        finally:
            os.umask(old)
        os.chmod(self.path, 0o600)
        server.listen(16)
        server.settimeout(0.25)
        st = os.stat(self.path)
        self._inode = (st.st_dev, st.st_ino)
        self._server = server
        return True

    def serve(self) -> None:
        threading.Thread(target=self._work, name="fantoma-browser", daemon=True).start()
        _note(f"keeper for '{self.name}' ready (pid {os.getpid()}, idle limit {self.idle} s)")
        reason = "stopped"
        server = self._server
        assert server is not None, "bind() first"
        while not self._stop.is_set():
            try:
                conn, _ = server.accept()
            except socket.timeout:
                conn = None
            except OSError:
                break
            if conn is not None:
                threading.Thread(target=self._handle, args=(conn,), daemon=True).start()
                continue
            if not self._owns_socket():
                reason = "socket file removed or replaced"
                break
            if self._busy is None and self._jobs.empty() \
                    and time.monotonic() - self._last_used > self.idle:
                reason = f"idle for {self.idle} s"
                break
        self.finish(reason)
        # A reply still on its way out (the answer to `close`) goes first.
        end = time.monotonic() + 5
        while self._open_replies and time.monotonic() < end:
            time.sleep(0.02)

    def _owns_socket(self) -> bool:
        try:
            st = os.stat(self.path)
        except OSError:
            return False
        return (st.st_dev, st.st_ino) == self._inode

    def finish(self, reason: str) -> None:
        """Close the browser, kill whatever is left of it, free the socket."""
        # Held to the end: a second caller (the main loop noticing the socket
        # has gone) waits here until the browser really is closed.
        with self._finish_lock:
            if self._closing:
                return
            self._closing = True
            _note(f"closing: {reason}")
            future: concurrent.futures.Future = concurrent.futures.Future()
            self._jobs.put(("__close__", {}, future))
            try:
                future.result(timeout=CLOSE_WAIT)
            except Exception as e:  # noqa: BLE001 - a browser that will not close is killed below
                _note(f"browser did not close cleanly ({type(e).__name__}: {e})")
            self._jobs.put(None)
            killed = _kill_descendants()
            if killed:
                _note(f"killed {killed} leftover browser process(es)")
            if self._owns_socket():
                with contextlib.suppress(OSError):
                    os.unlink(self.path)
            if self._server is not None:
                with contextlib.suppress(OSError):
                    self._server.close()
            _note("closed")
            self._stop.set()

    def die(self, reason: str) -> None:
        """A hung browser cannot be closed, only killed. Never returns."""
        _note(f"killing the session: {reason}")
        killed = _kill_descendants()
        if self._owns_socket():
            with contextlib.suppress(OSError):
                os.unlink(self.path)
        _note(f"killed {killed} browser process(es), exiting")
        os._exit(1)

    # ── the browser thread ──

    def _work(self) -> None:
        backend = None
        while True:
            job = self._jobs.get()
            if job is None:
                return
            cmd, args, future = job
            if not future.set_running_or_notify_cancel():
                continue
            self._busy = cmd
            started = time.monotonic()
            try:
                if cmd == "__close__":
                    if backend is not None:
                        backend.close()
                        backend = None
                    future.set_result({"ok": True})
                    continue
                if backend is None:
                    backend = _load_backend(self.backend_spec)(self.options)
                result = backend.handle(cmd, args)
                if not isinstance(result, dict):
                    result = {"ok": False, "code": FAILED, "error": "the session gave no result"}
                if isinstance(result.get("url"), str) and result["url"]:
                    self._url = result["url"]
                self._log(cmd, args, result, time.monotonic() - started)
                future.set_result(result)
            except BaseException as e:  # noqa: BLE001 - every failure goes back to the caller
                _note(f"{cmd} raised {type(e).__name__}: {e}")
                future.set_exception(e)
            finally:
                self._busy = None
                self._last_used = time.monotonic()

    @staticmethod
    def _log(cmd: str, args: dict, result: dict, seconds: float) -> None:
        # Never the typed text, secret or not: a log is the last place a
        # password should turn up. The control number and the address are
        # enough to follow what happened.
        shown = []
        for key in ("element", "url", "key", "direction", "tab"):
            if key in args:
                shown.append(f"{key}={str(args[key])[:200]}")
        if "text" in args:
            shown.append(f"text=<{len(str(args['text']))} chars>")
        outcome = "ok" if result.get("ok") else f"failed: {str(result.get('error', ''))[:200]}"
        _note(f"{cmd} {' '.join(shown)} -> {outcome} ({seconds:.2f} s)".replace("  ", " "))

    # ── one connection ──

    def _info(self) -> dict:
        return {"ok": True, "session": self.name, "pid": os.getpid(),
                "busy": self._busy, "url": self._url,
                "browser": self.options.get("browser") or "camoufox",
                "idle_for": int(time.monotonic() - self._last_used),
                "idle_limit": self.idle, "started": int(self._started)}

    def _handle(self, conn: socket.socket) -> None:
        with self._replies_lock:
            self._open_replies += 1
        try:
            with conn:
                try:
                    conn.settimeout(10)
                    req = _recv(conn, limit=MAX_REQUEST)
                    if not isinstance(req, dict) or not isinstance(req.get("cmd"), str):
                        return
                    conn.settimeout(None)
                    reply, after = self._run(req)
                    with contextlib.suppress(OSError):
                        _send(conn, reply)
                except (OSError, ValueError):
                    return
        finally:
            with self._replies_lock:
                self._open_replies -= 1
        if after == "die":
            self.die(reply.get("error", "deadline"))
        elif after == "stop":
            self._stop.set()

    def _run(self, req: dict) -> tuple[dict, str]:
        cmd, args = req["cmd"], req.get("args") or {}
        if cmd == "ping":
            return self._info(), ""
        if cmd.startswith("_") or not isinstance(args, dict):
            return {"ok": False, "code": USAGE, "error": f"unknown command {cmd!r}"}, ""
        if cmd == "close":
            self.finish("close command")
            return {"ok": True, "text": f"Session '{self.name}' closed."}, "stop"
        if self._closing:
            return {"ok": False, "code": NO_SESSION,
                    "error": f"session '{self.name}' is closing. Run: fantoma open URL"}, ""
        try:
            deadline = min(max(float(req.get("deadline") or DEFAULT_DEADLINE), 1.0), MAX_DEADLINE)
        except (TypeError, ValueError):
            deadline = DEFAULT_DEADLINE
        self._last_used = time.monotonic()
        future: concurrent.futures.Future = concurrent.futures.Future()
        self._jobs.put((cmd, args, future))
        try:
            return future.result(timeout=deadline), ""
        except concurrent.futures.TimeoutError:
            if future.done() and not future.cancelled():
                # It finished in the instant the deadline ran out.
                try:
                    return future.result(), ""
                except Exception as e:  # noqa: BLE001
                    return {"ok": False, "code": FAILED, "error": f"{type(e).__name__}: {e}"}, ""
            if future.cancel():
                return {"ok": False, "code": FAILED,
                        "error": f"another command ({self._busy}) is still running in session "
                                 f"'{self.name}', so this one was not started. Try again."}, ""
            return {"ok": False, "code": FAILED,
                    "error": f"the browser did not answer within {int(deadline)} s, so session "
                             f"'{self.name}' was shut down. Run: fantoma open URL"}, "die"
        except concurrent.futures.CancelledError:
            return {"ok": False, "code": FAILED, "error": "the command was cancelled"}, ""
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": FAILED, "error": f"{type(e).__name__}: {e}"}, ""


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m fantoma.stepd",
                                     description="Fantoma session keeper (started by `fantoma open`).")
    parser.add_argument("--session", default=DEFAULT_SESSION)
    parser.add_argument("--backend", default=DEFAULT_BACKEND, help=argparse.SUPPRESS)
    parser.add_argument("--foreground", action="store_true",
                        help="stay attached to this terminal (for debugging)")
    args = parser.parse_args(argv)

    options = {}
    if not sys.stdin.isatty():
        with contextlib.suppress(ValueError, OSError):
            raw = sys.stdin.read()
            options = json.loads(raw) if raw.strip() else {}
    try:
        keeper = Keeper(args.session, options, backend=args.backend)
    except StepError as e:
        _note(str(e))
        return e.code

    if not args.foreground:
        # The process `open` started exits here, so `open` has nothing to
        # wait on, and the keeper carries on as its orphan.
        if os.fork() > 0:
            os._exit(0)
        with open(os.devnull, "rb") as null:
            os.dup2(null.fileno(), 0)

    if not keeper.bind():
        _note(f"session '{args.session}' already has a keeper")
        return OK
    signal.signal(signal.SIGTERM, lambda *_: keeper._stop.set())
    signal.signal(signal.SIGINT, lambda *_: keeper._stop.set())
    with contextlib.suppress(AttributeError, ValueError):
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
    keeper.serve()
    sys.stderr.flush()
    # A browser thread stuck in a dead browser must not hold the exit up.
    os._exit(0)


if __name__ == "__main__":
    sys.exit(main())
