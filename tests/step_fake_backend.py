"""A stand-in for the browser session, loaded by the keeper under test.

`python -m fantoma.stepd --backend step_fake_backend:FakeSession` runs the
real keeper around this instead of a browser.
"""

import os
import subprocess
import time


class FakeSession:
    def __init__(self, options):
        self.options = options or {}
        self.count = 0
        self._mark("started")

    def _mark(self, what):
        marker = self.options.get("marker")
        if marker:
            with open(f"{marker}.{what}", "a") as f:
                f.write(f"{os.getpid()}\n")

    def handle(self, cmd, args):
        self.count += 1
        if cmd == "echo":
            return {"ok": True, "text": args.get("text", ""), "count": self.count,
                    "url": args.get("url", ""), "thread": __import__("threading").get_ident()}
        if cmd in ("open", "tabs"):
            return {"ok": True, "text": f"{cmd} ok", "url": args.get("url", "")}
        if cmd == "sleep":
            time.sleep(float(args.get("seconds", 1)))
            return {"ok": True, "text": "slept"}
        if cmd == "child":
            # Stands in for the browser process below the keeper.
            proc = subprocess.Popen(["sleep", "300"])
            return {"ok": True, "pid": proc.pid}
        if cmd == "boom":
            raise RuntimeError("it broke")
        if cmd == "bad":
            return "not a dict"
        return {"ok": False, "code": 2, "error": f"unknown command {cmd!r}"}

    def close(self):
        self._mark("closed")
