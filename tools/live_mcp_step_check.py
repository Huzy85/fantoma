#!/usr/bin/env python3
"""Live check of the MCP step tools on real public websites. No LLM needed.

Starts `python -m fantoma.mcp_server` the way an MCP client does (stdio) and
calls fantoma_open, fantoma_snapshot, fantoma_act and fantoma_close. The first
six journeys are the ones tools/live_step_check.py runs through the terminal
commands, replayed through the tools; the rest are about the MCP server:

  1-6  shop-add-named-item, shop-sort, login-with-secret, wait-for-change,
       form-controls, tabs          (see live_step_check.py)
  7 find-and-read         find a link by words, read the open page with fantoma_read
  8 refusals              no session, local address, file:, stale number, site list
  9 login-then-steer      fantoma_login signs in, the step tools carry on signed in
 10 read-then-steer       fantoma_read starts the browser, fantoma_open takes it over
 11 late-local-block      (no MCP) a running browser starts refusing local addresses

    python tools/live_mcp_step_check.py
    python tools/live_mcp_step_check.py --browser chromium --runs 3 --only 9 --verbose

Exit code is the number of failed journeys. Every journey gets its own server;
after fantoma_close the server must have no browser process left under it.
"""

from __future__ import annotations

import argparse
import asyncio
import http.server
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import live_step_check as base  # noqa: E402
from live_step_check import HEROKU, PASSWORD, ROW, Miss, Reply, need, number  # noqa: E402

ROOT = base.ROOT
CODES = {"bad call": 2, "no session": 3, "blocked": 4, "failed": 1}
ACTIONS = base.ACTIONS


class Server:
    """One MCP server process, with a client session held open on a side thread."""

    def __init__(self, env: dict):
        self.env = env
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._session = None
        self._stop: asyncio.Event | None = None
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        if not self._ready.wait(60) or self._error:
            raise Miss(f"the MCP server did not start: {self._error}")
        self.pid = self._find_pid()

    def _run(self):
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        except BaseException as e:  # noqa: BLE001
            self._error = e
            self._ready.set()

    async def _main(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        self._stop = asyncio.Event()
        params = StdioServerParameters(command=sys.executable, args=["-m", "fantoma.mcp_server"],
                                       env=self.env)
        with open(os.devnull, "w") as quiet:
            async with stdio_client(params, errlog=quiet) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    self._session = session
                    self._ready.set()
                    await self._stop.wait()

    def _find_pid(self) -> int:
        for pid in base._process_tree(os.getpid())[1:]:
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    if b"fantoma.mcp_server" in f.read():
                        return pid
            except OSError:
                pass
        raise Miss("could not find the MCP server process")

    def call(self, name: str, args: dict):
        future = asyncio.run_coroutine_threadsafe(self._session.call_tool(name, args), self._loop)
        return future.result(300)

    def tool_names(self) -> list[str]:
        future = asyncio.run_coroutine_threadsafe(self._session.list_tools(), self._loop)
        return [t.name for t in future.result(60).tools]

    def browser_pids(self) -> list[int]:
        return base._alive(base._process_tree(self.pid)[1:])

    def stop(self):
        if self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(30)


class Tools:
    """The journeys' `cli`, answering through MCP tool calls instead of commands."""

    def __init__(self, server: Server, verbose: bool):
        self.server, self.verbose = server, verbose
        self.calls: list[Reply] = []
        self.session = "mcp"

    def tool(self, cmd: str, name: str, args: dict, code=0) -> Reply:
        started = time.perf_counter()
        result = self.server.call(name, args)
        text = "\n".join(c.text for c in result.content if getattr(c, "type", "") == "text")
        out, err, got = text, "", 0
        if result.isError:
            out, _, err = text.rpartition("Error (")
            err = "Error (" + err
            got = CODES.get(err[7:].split(")", 1)[0], 1)
        reply = Reply(cmd, got, out, err, time.perf_counter() - started)
        reply.raw = result
        self.calls.append(reply)
        if self.verbose:
            shown = {k: ("<hidden>" if v == PASSWORD else v) for k, v in args.items()}
            print(f"    {name}({json.dumps(shown)})  -> code {got}, {len(text)} chars, {reply.secs:.2f}s")
            print("      " + text.strip()[:1500].replace("\n", "\n      "))
        if code is not None and got != code:
            raise Miss(f"{name} {cmd} gave code {got}, wanted {code}: {text.strip()[:300]}")
        return reply

    def act(self, action: str, code=0, **args) -> Reply:
        return self.tool(action, "fantoma_act", {"action": action, **args}, code)

    def run(self, *argv, code=0) -> Reply:
        """A terminal command line, as the matching tool call."""
        argv = [str(a) for a in argv]
        cmd, rest = argv[0], argv[1:]
        flags = {}
        for flag in ("--enter",):
            if flag in rest:
                rest.remove(flag)
                flags[flag] = True
        for flag in ("--secret", "--for", "--max"):
            if flag in rest:
                at = rest.index(flag)
                flags[flag] = rest[at + 1]
                del rest[at:at + 2]
        if cmd == "open":
            return self.tool(cmd, "fantoma_open", {"url": rest[0]}, code)
        if cmd == "snapshot":
            args = {}
            if "--for" in flags:
                args["find"] = flags["--for"]
            if "--max" in flags:
                args["max_elements"] = int(flags["--max"])
            return self.tool(cmd, "fantoma_snapshot", args, code)
        if cmd in ("click", "tab"):
            return self.act(cmd, code, element=int(rest[0]))
        if cmd == "type":
            args = {"element": int(rest[0])}
            if "--secret" in flags:
                args["secret"] = flags["--secret"]
            else:
                args["text"] = rest[1]
            if flags.get("--enter"):
                args["enter"] = True
            return self.act(cmd, code, **args)
        if cmd == "select":
            return self.act(cmd, code, element=int(rest[0]), text=rest[1])
        if cmd in ("press", "scroll", "goto"):
            return self.act(cmd, code, text=rest[0])
        if cmd in ("back", "tabs"):
            return self.act(cmd, code)
        raise Miss(f"no tool call for `{cmd}`")

    def listing(self) -> Reply:
        return self.run("snapshot")


# ── Journeys of the MCP server ───────────────────────────────

def find_and_read(t: Tools, tmp: str) -> None:
    t.run("open", "https://books.toscrape.com/")
    found = t.run("snapshot", "--for", "Travel category", "--max", "15")
    opened = t.run("click", number(found, "link", "Travel"))
    need("travel" in opened.out.lower(), "the Travel category did not open")
    page = t.tool("read", "fantoma_read", {"url": ""}).raw.structuredContent or {}
    need(page.get("success") and "Himalayas" in page.get("markdown", ""),
         f"fantoma_read with no url did not read the open page: {str(page)[:300]}")
    need("travel" in page.get("url", ""), f"fantoma_read moved the session: {page.get('url')}")
    home = t.run("back")
    need("travel" not in home.out.split("\n")[2].lower(), "back did not leave the Travel page")
    whole = t.tool("snapshot", "fantoma_snapshot", {"max_elements": 500})
    need(len(ROW.findall(whole.out)) > 60, "a 500-control list came back short")


def refusals(t: Tools, tmp: str) -> None:
    need("fantoma_open" in t.act("tabs", code=3).err, "no-session message does not say what to call")
    refused = t.run("open", "http://127.0.0.1:9/", code=4)
    need("allow_local" in refused.err, f"local-address refusal does not name the argument: {refused.err[:200]}")
    t.run("open", "file:///etc/passwd", code=4)
    need(not t.server.browser_pids(), "a refused open started a browser")
    t.run("open", HEROKU + "/key_presses")
    pressed = t.run("press", "a")
    need("You entered: A" in pressed.out + t.listing().out, "the key press did not reach the page")
    stale = t.run("click", 999, code=1)
    need("fantoma_snapshot" in stale.err, f"a stale number does not say what to call next: {stale.err[:200]}")
    away = t.run("goto", "https://example.com", code=4)   # the server runs with a one-site allow-list
    need("site list" in away.err, f"unclear refusal: {away.err[:200]}")
    names = t.server.tool_names()
    need(not any("eval" in n or "script" in n for n in names), f"a tool runs page scripts: {names}")
    need("key_presses" in t.act("tabs").out, "the session moved after a refused address")
    both = t.act("type", code=2, element=1, text="x", secret="heroku_pass")
    need(PASSWORD not in both.out + both.err, "the password came back in a refusal")


def login_then_steer(t: Tools, tmp: str) -> None:
    done = t.tool("login", "fantoma_login", {"url": HEROKU + "/login", "username": "tomsmith",
                                             "password": PASSWORD}).raw.structuredContent or {}
    need(done.get("success"), f"fantoma_login failed: {str(done)[:300]}")
    inside = t.listing()                                 # no fantoma_open: the session is taken over
    need("secure area" in inside.out.lower(), f"the step tools are not in the signed-in session: {inside.out[:300]}")
    out = t.run("click", number(inside, "link", "Logout", contains=True))
    need("/login" in out.out + t.listing().out, "logout did not return to the login page")
    refused = t.run("goto", "http://127.0.0.1:9/", code=4)
    need("allow_local" in refused.err, "a taken-over session opens local addresses")


def read_then_steer(t: Tools, tmp: str) -> None:
    page = t.tool("read", "fantoma_read", {"url": HEROKU + "/dropdown"}).raw.structuredContent or {}
    need(page.get("success"), f"fantoma_read failed: {str(page)[:300]}")
    before = len(t.server.browser_pids())
    listed = t.listing()
    need("combobox" in listed.out, f"the list is not the page fantoma_read opened: {listed.out[:300]}")
    opened = t.run("open", HEROKU + "/checkboxes")
    need(len([m for m in ROW.findall(opened.out) if m[1] == "checkbox"]) == 2, "fantoma_open did not move the session")
    need(len(t.server.browser_pids()) <= before + 2, "fantoma_open started a second browser")
    t.run("goto", "http://127.0.0.1:9/", code=4)


MCP_JOURNEYS = [(name, fn) for name, fn in base.JOURNEYS[:6]] + [
    ("find-and-read", find_and_read),
    ("refusals", refusals),
    ("login-then-steer", login_then_steer),
    ("read-then-steer", read_then_steer),
]


# ── Journey 11: the late local-address block, on the browser itself ──

class _Hello(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = b"hello from this machine"
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def late_local_block(browser: str) -> str:
    """A browser started without the block can fetch a local address from a
    page; after refuse_private() the same fetch is stopped in the browser."""
    sys.path.insert(0, ROOT)
    from fantoma.browser_tool import Fantoma
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Hello)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    local = f"http://127.0.0.1:{httpd.server_address[1]}/"
    fetch = f"fetch('{local}').then(r => r.text()).catch(e => 'STOPPED')"
    f = Fantoma(headless=True, browser=browser, block_private=False)
    try:
        f.start(local)
        page = f._engine.get_page()
        before = page.evaluate(fetch)
        if "hello from this machine" not in str(before):
            return f"the local page was not reachable before the block: {before!r}"
        f.refuse_private()
        after = page.evaluate(fetch)
        if after != "STOPPED":
            return f"the page still fetched a local address after the block: {after!r}"
        moved = f.navigate(local)
        if moved.get("success"):
            return "the browser still opened a local address after the block"
        public = f.navigate("https://books.toscrape.com/")
        if not public.get("success"):
            return f"a public page stopped opening after the block: {public.get('error')}"
        return ""
    finally:
        f.stop()
        httpd.shutdown()


# ── Runner ───────────────────────────────────────────────────

def run_journey(index: int, name: str, fn, env: dict, tmp: str, verbose: bool) -> dict:
    started = time.perf_counter()
    error, calls = "", []
    server = None
    try:
        if index == 8:
            env = dict(env, FANTOMA_ALLOWED_DOMAINS="the-internet.herokuapp.com")
        server = Server(env)
        tools = Tools(server, verbose)
        calls = tools.calls
        try:
            fn(tools, tmp)
        except Miss as e:
            error = str(e)
        except Exception as e:  # noqa: BLE001
            error = f"{type(e).__name__}: {e}"
        closed = server.call("fantoma_close", {})
        if closed.isError and not error:
            error = f"fantoma_close failed: {closed.content[0].text[:200]}"
        end = time.time() + 15
        while time.time() < end and server.browser_pids():
            time.sleep(0.25)
        left = server.browser_pids()
        if left:
            error = error or f"{len(left)} browser processes were still alive 15 s after fantoma_close"
    except Exception as e:  # noqa: BLE001
        error = error or f"{type(e).__name__}: {e}"
    finally:
        if server is not None:
            pids = base._process_tree(server.pid)
            server.stop()
            time.sleep(0.5)
            for p in base._alive(pids):
                try:
                    os.kill(p, 9)
                except OSError:
                    pass
    return {"journey": name, "ok": not error, "error": error,
            "secs": round(time.perf_counter() - started, 1), "commands": len(calls),
            "action_chars": [len(c.out) for c in calls if c.cmd in ACTIONS and c.code == 0],
            "action_secs": [round(c.secs, 2) for c in calls if c.cmd in ACTIONS and c.code == 0],
            "chars_total": sum(len(c.out) + len(c.err) for c in calls)}


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--browser", default="camoufox", choices=["camoufox", "chromium"])
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--only", type=int, action="append", help="journey number (repeatable)")
    parser.add_argument("--verbose", action="store_true", help="print every tool call and reply")
    parser.add_argument("--json", help="also write results to this file")
    args = parser.parse_args()

    tmp = tempfile.mkdtemp(prefix="fantoma-mcp-steps-")
    os.chmod(tmp, 0o700)
    secrets = os.path.join(tmp, "secrets.env")
    with open(secrets, "w", encoding="utf-8") as f:
        f.write(f"heroku_user=tomsmith\n\n[{HEROKU}]\nheroku_pass={PASSWORD}\n")
    os.chmod(secrets, 0o600)
    env = dict(os.environ, FANTOMA_SECRETS_FILE=secrets, FANTOMA_BROWSER=args.browser,
               FANTOMA_MCP_BACKENDS="local",
               PYTHONPATH=ROOT + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else ""))
    for name in ("FANTOMA_CDP_URL", "FANTOMA_PROXY", "FANTOMA_ALLOWED_DOMAINS", "FANTOMA_BLOCKED_DOMAINS",
                 "FANTOMA_LLM_URL", "FANTOMA_SESSION_IDLE", "FANTOMA_MCP_TRANSPORT"):
        env.pop(name, None)

    results = []
    try:
        for run in range(1, args.runs + 1):
            for index, (name, fn) in enumerate(MCP_JOURNEYS, 1):
                if args.only and index not in args.only:
                    continue
                r = run_journey(index, name, fn, env, tmp, args.verbose)
                r.update(run=run, browser=args.browser)
                results.append(r)
                print(f"{'PASS' if r['ok'] else 'FAIL'}  run {run}  {index:>2} {name:<22} {r['secs']:>6.1f}s  "
                      f"{r['commands']:>2} calls  {r['chars_total']:>6} chars"
                      + (f"\n      {r['error']}" if r["error"] else ""), flush=True)
            if not args.only or 11 in args.only:
                started = time.perf_counter()
                try:
                    error = late_local_block(args.browser)
                except Exception as e:  # noqa: BLE001
                    error = f"{type(e).__name__}: {e}"
                r = {"journey": "late-local-block", "ok": not error, "error": error, "run": run,
                     "browser": args.browser, "secs": round(time.perf_counter() - started, 1),
                     "commands": 0, "action_chars": [], "action_secs": [], "chars_total": 0}
                results.append(r)
                print(f"{'PASS' if r['ok'] else 'FAIL'}  run {run}  11 {'late-local-block':<22} {r['secs']:>6.1f}s"
                      + (f"\n      {error}" if error else ""), flush=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    failed = [r for r in results if not r["ok"]]
    chars = [c for r in results for c in r["action_chars"]]
    secs = [s for r in results for s in r["action_secs"]]
    summary = {
        "browser": args.browser, "journeys": len(results), "passed": len(results) - len(failed),
        "median_action_reply_chars": int(statistics.median(chars)) if chars else None,
        "max_action_reply_chars": max(chars) if chars else None,
        "median_action_secs": round(statistics.median(secs), 2) if secs else None,
    }
    print(f"\nRESULT mcp {args.browser}: {summary['passed']} of {summary['journeys']} journeys passed. "
          f"Median action reply {summary['median_action_reply_chars']} characters "
          f"(largest {summary['max_action_reply_chars']}), median action {summary['median_action_secs']} s.")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"summary": summary, "results": results}, f, indent=2)
    return len(failed)


if __name__ == "__main__":
    sys.exit(main())
