#!/usr/bin/env python3
"""Live check of the step commands on real public websites. No LLM needed.

Runs `fantoma open`, `click`, `type` ... as separate processes, the way a
coding agent does from its terminal, and reads the page list to pick the
numbers, the way an agent does. Eight journeys on public practice sites:

  1 shop-add-named-item   log in, add one named product among six, check the cart
  2 shop-sort             choose a sort order in a dropdown
  3 login-with-secret     type a stored password, never see it again, wrong site refused
  4 wait-for-change       start a slow load and find the text when it arrives
  5 form-controls         dropdown and checkboxes
  6 tabs                  a link opens a new tab; list, switch, switch back
  7 find-read-save        find a link by words, read the page to a file, back, screenshot
  8 keys-and-refusals     key press, stale number, local address, site not allowed

    python tools/live_step_check.py                      # Camoufox, once
    python tools/live_step_check.py --browser chromium --runs 3
    python tools/live_step_check.py --only 3 --verbose

Exit code is the number of failed journeys. After every journey the session
must be gone, and the browser with it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ROW = re.compile(r'^\*?\[(\d+)\] (\S+) "(.*?)"(?: \(in: (.*?)\))?(.*)$', re.M)
ACTIONS = ("click", "type", "select", "press", "scroll")
SHOP = "https://www.saucedemo.com"
HEROKU = "https://the-internet.herokuapp.com"
PASSWORD = "SuperSecretPassword!"


class Miss(Exception):
    """A journey did not get what it needed."""


class Reply:
    def __init__(self, cmd, code, out, err, secs):
        self.cmd, self.code, self.out, self.err, self.secs = cmd, code, out, err, secs

    def __contains__(self, text):
        return text in self.out


class Cli:
    """One session, driven through the real command line."""

    def __init__(self, browser: str, session: str, env: dict, verbose: bool):
        self.browser, self.session, self.env, self.verbose = browser, session, env, verbose
        self.calls: list[Reply] = []

    def run(self, *argv, code=0) -> Reply:
        argv = [str(a) for a in argv]
        extra = ["--session", self.session] if argv[0] != "sessions" else []
        if argv[0] == "open" and self.browser != "camoufox":
            extra += ["--browser", self.browser]
        started = time.perf_counter()
        done = subprocess.run([sys.executable, "-m", "fantoma.cli", *argv, *extra],
                              capture_output=True, text=True, env=self.env, timeout=240)
        reply = Reply(argv[0], done.returncode, done.stdout, done.stderr, time.perf_counter() - started)
        self.calls.append(reply)
        if self.verbose:
            shown = " ".join("<hidden>" if a == PASSWORD else a for a in argv)
            print(f"    $ fantoma {shown}  -> exit {reply.code}, {len(reply.out)} chars, {reply.secs:.2f}s")
            body = (reply.out + reply.err).strip()
            print("      " + body[:1500].replace("\n", "\n      "))
        if code is not None and reply.code != code:
            raise Miss(f"`fantoma {' '.join(argv[:2])}` exited {reply.code}, wanted {code}: "
                       f"{(reply.err or reply.out).strip()[:300]}")
        return reply

    def listing(self) -> Reply:
        return self.run("snapshot")


def number(reply: Reply, role: str, name: str = "", within: str = "", contains: bool = False) -> int:
    """The number of the control an agent would pick from this page list."""
    for n, r, label, context, _rest in ROW.findall(reply.out):
        if r != role:
            continue
        if name and not (name in label if contains else name == label):
            continue
        if within and within not in (context or ""):
            continue
        return int(n)
    wanted = f'{role} "{name}"' + (f" (in: {within})" if within else "")
    raise Miss(f"no {wanted} in the page list:\n{reply.out[:1200]}")


def need(condition, message: str) -> None:
    if not condition:
        raise Miss(message)


def shop_login(cli: Cli) -> Reply:
    page = cli.run("open", SHOP)
    cli.run("type", number(page, "textbox", "Username"), "standard_user")
    cli.run("type", number(page, "textbox", "Password"), "secret_sauce")
    after = cli.run("click", number(page, "button", "Login"))
    need("inventory" in after.out, f"login did not reach the product page: {after.out[:300]}")
    return cli.listing()


# ── Journeys ─────────────────────────────────────────────────

def shop_add_named_item(cli: Cli, tmp: str) -> None:
    page = shop_login(cli)
    adds = [m for m in ROW.findall(page.out) if m[2] == "Add to cart"]
    need(len(adds) == 6, f"expected six 'Add to cart' buttons, the list has {len(adds)}")
    need(len({m[3] for m in adds}) == 6 and all(m[3] for m in adds),
         f"the six buttons are not each labelled with their product: {[m[3] for m in adds]}")
    changed = cli.run("click", number(page, "button", "Add to cart", within="Sauce Labs Bike Light"))
    need("Remove" in changed.out, f"the reply does not show the button turning into Remove: {changed.out[:400]}")
    need(len(changed.out) < 900, f"the change report is {len(changed.out)} characters, not a short one")
    cart = cli.run("goto", SHOP + "/cart.html")
    need("Sauce Labs Bike Light" in cart.out, "the bike light is not in the cart")
    need("Sauce Labs Backpack" not in cart.out, "the wrong product is in the cart")


def shop_sort(cli: Cli, tmp: str) -> None:
    page = shop_login(cli)
    need(page.out.index("Sauce Labs Backpack") < page.out.index("Sauce Labs Onesie"),
         "unexpected starting order")
    cli.run("select", number(page, "combobox"), "Price (low to high)")
    page = cli.listing()
    need(page.out.index("Sauce Labs Onesie") < page.out.index("Sauce Labs Fleece Jacket"),
         "the products are not sorted by price")


def login_with_secret(cli: Cli, tmp: str) -> None:
    page = cli.run("open", HEROKU + "/login")
    cli.run("type", number(page, "textbox", "Username"), "--secret", "heroku_user")
    start = len(cli.calls)
    cli.run("type", number(page, "textbox", "Password"), "--secret", "heroku_pass", "--enter")
    inside = cli.listing()
    need("secure area" in inside.out.lower(), f"not logged in: {inside.out[:300]}")
    cli.run("click", number(inside, "link", "Logout", contains=True))
    back = cli.listing()
    need("/login" in back.out, "logout did not return to the login page")
    # The login page prints the password in its own instructions. Once the
    # secret has been typed, that text must come back hidden.
    need("<secret:heroku_pass>" in back.out, "the page shows the password and it was not hidden")
    for call in cli.calls[start:]:
        need(PASSWORD not in call.out + call.err, f"the password came back from `{call.cmd}`")
    other = cli.run("goto", "https://practice.expandtesting.com/login")
    refused = cli.run("type", number(other, "textbox", "Password"), "--secret", "heroku_pass", code=4)
    need("belongs to" in refused.err, f"wrong-site refusal does not explain itself: {refused.err[:200]}")
    need(PASSWORD not in refused.out + refused.err, "the password came back in the refusal")


def wait_for_change(cli: Cli, tmp: str) -> None:
    page = cli.run("open", HEROKU + "/dynamic_loading/2")
    need("Hello World!" not in page.out, "the text is there before the load")
    last = cli.run("click", number(page, "button", "Start"))
    for _ in range(12):
        if "Hello World!" in last.out:
            return
        time.sleep(1)
        last = cli.listing()
    raise Miss("'Hello World!' never showed up in the page list")


def form_controls(cli: Cli, tmp: str) -> None:
    page = cli.run("open", HEROKU + "/dropdown")
    chosen = cli.run("select", number(page, "combobox"), "Option 2")
    need("Option 2" in chosen.out + cli.listing().out, "the dropdown does not show Option 2")
    page = cli.run("goto", HEROKU + "/checkboxes")
    boxes = [m for m in ROW.findall(page.out) if m[1] == "checkbox"]
    need(len(boxes) == 2, f"expected two checkboxes, the list has {len(boxes)}")
    need("checked" not in boxes[0][4] and "checked" in boxes[1][4],
         f"unexpected starting state: {[b[4] for b in boxes]}")
    cli.run("click", boxes[0][0])
    cli.run("click", boxes[1][0])
    boxes = [m for m in ROW.findall(cli.listing().out) if m[1] == "checkbox"]
    need("checked" in boxes[0][4] and "checked" not in boxes[1][4],
         f"the checkboxes did not flip: {[b[4] for b in boxes]}")


def tabs(cli: Cli, tmp: str) -> None:
    page = cli.run("open", HEROKU + "/windows")
    cli.run("click", number(page, "link", "Click Here"))
    listed = cli.run("tabs")
    for _ in range(5):
        if "/windows/new" in listed.out:
            break
        time.sleep(1)
        listed = cli.run("tabs")
    need("/windows/new" in listed.out, f"the new tab is not listed: {listed.out}")
    new = [line for line in listed.out.splitlines() if "/windows/new" in line][0]
    found = re.search(r"(\d+):", new)
    need(found is not None, f"the tab line carries no number: {new}")
    index = int(found.group(1))
    there = cli.run("tab", index)
    need("New Window" in there.out, f"tab {index} is not the new window: {there.out[:300]}")
    home = cli.run("tab", 1 - index if index in (0, 1) else 0)
    need("Opening a new window" in home.out, "switching back did not return to the first tab")


def find_read_save(cli: Cli, tmp: str) -> None:
    cli.run("open", "https://books.toscrape.com/")
    found = cli.run("snapshot", "--for", "Travel category", "--max", "15")
    opened = cli.run("click", number(found, "link", "Travel"))
    need("travel" in opened.out.lower(), "the Travel category did not open")
    article = os.path.join(tmp, "page.md")
    wrote = cli.run("read", "--out", article)
    need(len(wrote.out.splitlines()) == 1 and article in wrote.out, f"--out printed more than the path: {wrote.out[:200]}")
    text = open(article, encoding="utf-8").read()
    need("Himalayas" in text and "untrusted_web_content" in text, "the saved page is not the Travel list, fenced")
    home = cli.run("back")
    need("travel" not in home.out.split("\n")[2].lower(), "back did not leave the Travel page")
    shot = os.path.join(tmp, "shot.png")
    cli.run("screenshot", shot)
    data = open(shot, "rb").read()
    need(data[:4] == b"\x89PNG" and len(data) > 5000, "the screenshot is not a real picture")
    whole = os.path.join(tmp, "all.txt")
    cli.run("snapshot", "--all", "--out", whole)
    rows = len(ROW.findall(open(whole, encoding="utf-8").read()))
    need(rows > 60, f"--all listed only {rows} controls")


def keys_and_refusals(cli: Cli, tmp: str) -> None:
    need("fantoma open URL" in cli.run("tabs", code=3).err, "no-session message does not say what to run")
    refused = cli.run("open", "http://127.0.0.1:9/", code=4)
    need("--allow-local" in refused.err, f"local-address refusal does not name the switch: {refused.err[:200]}")
    cli.run("open", "file:///etc/passwd", code=4)
    need(cli.session not in cli.run("sessions").out.split(), "a refused open left a session behind")
    cli.run("open", HEROKU + "/key_presses", "--allow", "the-internet.herokuapp.com")
    pressed = cli.run("press", "a")
    need("You entered: A" in pressed.out + cli.listing().out, "the key press did not reach the page")
    stale = cli.run("click", 999, code=1)
    need("fantoma snapshot" in stale.err, f"a stale number does not say what to run next: {stale.err[:200]}")
    away = cli.run("goto", "https://example.com", code=4)
    need("site list" in away.err or "not permitted" in away.err, f"unclear refusal: {away.err[:200]}")
    cli.run("evaluate", "document.cookie", code=2)
    still = cli.run("tabs")
    need("key_presses" in still.out, "the session moved after a refused address")


JOURNEYS = [
    ("shop-add-named-item", shop_add_named_item),
    ("shop-sort", shop_sort),
    ("login-with-secret", login_with_secret),
    ("wait-for-change", wait_for_change),
    ("form-controls", form_controls),
    ("tabs", tabs),
    ("find-read-save", find_read_save),
    ("keys-and-refusals", keys_and_refusals),
]


# ── Runner ───────────────────────────────────────────────────

def _process_tree(pid: int) -> list[int]:
    out = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "ppid="], capture_output=True, text=True).stdout
    kids: dict[int, list[int]] = {}
    for line in out.splitlines():
        p, pp = line.split()
        kids.setdefault(int(pp), []).append(int(p))
    found, todo = [pid], [pid]
    while todo:
        for k in kids.get(todo.pop(), []):
            found.append(k)
            todo.append(k)
    return found


def _alive(pids: list[int]) -> list[int]:
    out = []
    for p in pids:
        try:
            os.kill(p, 0)
            out.append(p)
        except OSError:
            pass
    return out


def run_journey(index: int, name: str, fn, browser: str, env: dict, tmp: str, verbose: bool) -> dict:
    cli = Cli(browser, f"j{index}", env, verbose)
    started = time.perf_counter()
    error = ""
    try:
        fn(cli, tmp)
    except Miss as e:
        error = str(e)
    except Exception as e:  # noqa: BLE001
        error = f"{type(e).__name__}: {e}"
    # Whatever happened, the session must close and take its browser along.
    pids: list[int] = []
    try:
        info = json.loads(subprocess.run([sys.executable, "-m", "fantoma.cli", "sessions", "--json"],
                                         capture_output=True, text=True, env=env, timeout=30).stdout or "{}")
        for s in info.get("sessions", []):
            pids += _process_tree(int(s["pid"]))
        closed = subprocess.run([sys.executable, "-m", "fantoma.cli", "close", "--all"],
                                capture_output=True, text=True, env=env, timeout=60)
        if closed.returncode != 0 and not error:
            error = f"close exited {closed.returncode}: {closed.stderr.strip()[:200]}"
        end = time.time() + 15
        while time.time() < end and _alive(pids):
            time.sleep(0.25)
        left = _alive(pids)
        if left:
            for p in left:
                try:
                    os.kill(p, 9)
                except OSError:
                    pass
            error = error or f"{len(left)} browser processes were still alive 15 s after close"
    except Exception as e:  # noqa: BLE001
        error = error or f"clean-up failed: {type(e).__name__}: {e}"
    return {"journey": name, "browser": browser, "ok": not error, "error": error,
            "secs": round(time.perf_counter() - started, 1), "commands": len(cli.calls),
            "action_chars": [len(c.out) for c in cli.calls if c.cmd in ACTIONS and c.code == 0],
            "action_secs": [round(c.secs, 2) for c in cli.calls if c.cmd in ACTIONS and c.code == 0],
            "tabs_secs": [round(c.secs, 3) for c in cli.calls if c.cmd == "tabs" and c.code == 0],
            "chars_total": sum(len(c.out) + len(c.err) for c in cli.calls)}


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--browser", default="camoufox", choices=["camoufox", "chromium"])
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--only", type=int, action="append", help="journey number (repeatable)")
    parser.add_argument("--verbose", action="store_true", help="print every command and reply")
    parser.add_argument("--json", help="also write results to this file")
    args = parser.parse_args()

    tmp = tempfile.mkdtemp(prefix="fantoma-steps-")
    os.chmod(tmp, 0o700)
    secrets = os.path.join(tmp, "secrets.env")
    with open(secrets, "w", encoding="utf-8") as f:
        f.write(f"heroku_user=tomsmith\n\n[{HEROKU}]\nheroku_pass={PASSWORD}\n")
    os.chmod(secrets, 0o600)
    sessions = os.path.join(tmp, "s")
    os.mkdir(sessions, 0o700)
    env = dict(os.environ, FANTOMA_SESSION_DIR=sessions, FANTOMA_SECRETS_FILE=secrets,
               PYTHONPATH=ROOT + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else ""))
    for name in ("FANTOMA_SESSION", "FANTOMA_CDP_URL", "FANTOMA_PROXY"):
        env.pop(name, None)

    results = []
    try:
        for run in range(1, args.runs + 1):
            for index, (name, fn) in enumerate(JOURNEYS, 1):
                if args.only and index not in args.only:
                    continue
                r = run_journey(index, name, fn, args.browser, env, tmp, args.verbose)
                r["run"] = run
                results.append(r)
                print(f"{'PASS' if r['ok'] else 'FAIL'}  run {run}  {index} {name:<22} {r['secs']:>6.1f}s  "
                      f"{r['commands']:>2} commands  {r['chars_total']:>6} chars"
                      + (f"\n      {r['error']}" if r["error"] else ""), flush=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    failed = [r for r in results if not r["ok"]]
    chars = [c for r in results for c in r["action_chars"]]
    secs = [s for r in results for s in r["action_secs"]]
    tabs_secs = [s for r in results for s in r["tabs_secs"]]
    summary = {
        "browser": args.browser, "journeys": len(results), "passed": len(results) - len(failed),
        "median_action_reply_chars": int(statistics.median(chars)) if chars else None,
        "max_action_reply_chars": max(chars) if chars else None,
        "median_action_secs": round(statistics.median(secs), 2) if secs else None,
        "median_tabs_command_secs": round(statistics.median(tabs_secs), 3) if tabs_secs else None,
    }
    print(f"\nRESULT {args.browser}: {summary['passed']} of {summary['journeys']} journeys passed. "
          f"Median action reply {summary['median_action_reply_chars']} characters "
          f"(largest {summary['max_action_reply_chars']}), median action {summary['median_action_secs']} s, "
          f"a command that only asks the session takes {summary['median_tabs_command_secs']} s.")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"summary": summary, "results": results}, f, indent=2)
    return len(failed)


if __name__ == "__main__":
    sys.exit(main())
