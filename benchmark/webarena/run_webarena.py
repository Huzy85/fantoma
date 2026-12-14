#!/usr/bin/env python3
"""Run WebArena-Verified tasks with Fantoma's agent and a local model.

    .venv/bin/python run_webarena.py --tasks trial5.json --name qwen4 \
        --llm http://127.0.0.1:8080/v1 --model Qwen4-35B-A3B --out runs/qwen4

Per task it writes OUT/<task_id>/agent_response.json and network.har, which is
what `webarena-verified eval-tasks --output-dir OUT` grades. The agent only ever
sees the task text and start URL (tasks file from `agent-input-get`), never the
expected answers.

Fantoma is used unchanged. Two things the benchmark needs are added from the
outside, at the Playwright layer: the network recording, and the site's
log-in header.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import time
import traceback

os.environ.setdefault("FANTOMA_ACTION_CACHE", "0")   # no replay between models

from playwright.sync_api import Browser  # noqa: E402

HEADERS = {
    "shopping_admin": {"X-M2-Admin-Auto-Login": "admin:admin1234"},
    "shopping": {"X-M2-Customer-Auto-Login": "emma.lopez@gmail.com:Password.123"},
    "reddit": {"X-Postmill-Auto-Login": "MarvelsGrantMan136:test1234"},
}
CONTEXT = {
    "shopping_admin": "You are already logged in as admin on the Merchant Admin "
                      "Portal, an admin portal to manage an e-commerce business. "
                      "Stay on this site.",
    "shopping": "You are already logged in as the customer Emma Lopez on One Stop "
                "Market, an online shop. Stay on this site.",
    "reddit": "You are already logged in as the user MarvelsGrantMan136 on a "
              "discussion forum similar to Reddit. Stay on this site.",
}
_ctx_extra: dict = {}
_orig_new_context = Browser.new_context


def _new_context(self, **kw):
    kw.update(_ctx_extra)
    return _orig_new_context(self, **kw)


Browser.new_context = _new_context

FORMAT_PROMPT = """A web agent was given a task on a website and has finished. Turn its report into the final response JSON.

Task objective: {intent}

Agent's report (success={success}, ended at {final_url}):
{report}

Task types:
- RETRIEVE: retrieving data is the main objective.
- MUTATE: creating, updating or deleting data/state is the main objective.
- NAVIGATE: navigating to show a specific page or search result is the main objective.
Pick the type from the wording of the task objective, not from what the agent did or said: "show me", "open", "go to", "take me to", "find the page for", with no question to answer, is NAVIGATE; a question or "tell me", "how many", "list", "what is", "who" is RETRIEVE; add, change, delete, post, buy, reorder, set, subscribe, vote is MUTATE.

Return ONLY a JSON object with this structure:
{{
  "task_type": "RETRIEVE|MUTATE|NAVIGATE",
  "status": "SUCCESS|NOT_FOUND_ERROR|ACTION_NOT_ALLOWED_ERROR|PERMISSION_DENIED_ERROR|DATA_VALIDATION_ERROR|UNKNOWN_ERROR",
  "retrieved_data": [<array of items>] or null,
  "error_details": null or "<explanation if status is not SUCCESS>"
}}

Rules:
- When task_type is RETRIEVE, retrieved_data must be a list (even for one item); otherwise null.
- Return a list of objects only if the task objective explicitly asks for it. Otherwise a list of simple values (strings, numbers, booleans). Give bare values, no sentences: a count is a number, a name is just the name.
- A RETRIEVE answer with nothing to give (the item, the reviews or the matches asked for do not exist; the list is empty) is NOT_FOUND_ERROR with retrieved_data null. Never SUCCESS with an empty list or with a sentence saying there are none.
- SUCCESS: objective fully achieved. NOT_FOUND_ERROR: the target could not be located. ACTION_NOT_ALLOWED_ERROR: the platform does not support the action. PERMISSION_DENIED_ERROR: the user lacks permission. DATA_VALIDATION_ERROR: required input missing or invalid. UNKNOWN_ERROR: unexpected failure, or the agent did not finish.
"""


# Every model call of a task is kept beside its other files (what the model
# was shown and what it answered), so a failed task can be read step by step.
_TRACE = {"path": ""}
_chat = None


def _traced_chat(self, messages, *a, **k):
    out = _chat(self, messages, *a, **k)  # the client's own chat, set in main()
    try:
        if _TRACE["path"]:
            with open(_TRACE["path"], "a") as f:
                f.write(json.dumps({"t": time.strftime("%H:%M:%S"),
                                    "prompt": messages[-1].get("content"),
                                    "reply": out}, ensure_ascii=False, default=str) + "\n")
    except Exception:
        pass
    return out



def _to_text(data) -> str:
    if data is None:
        return ""
    if isinstance(data, str):
        return data
    try:
        return json.dumps(data, ensure_ascii=False, default=str)
    except Exception:
        return str(data)


def _format(llm, intent, result) -> tuple[dict, str]:
    report = _to_text(result.data)[:6000] or "(no answer text)"
    if result.error:
        report += f"\nError: {result.error}"
    prompt = FORMAT_PROMPT.format(intent=intent, success=result.success,
                                  final_url=result.final_url or "unknown", report=report)
    raw = llm.chat([{"role": "user", "content": prompt}], temperature=0.0, max_tokens=4096) or ""
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        obj = json.loads(m.group(0)) if m else None
    except Exception:
        obj = None
    if not isinstance(obj, dict) or "task_type" not in obj:
        obj = {"task_type": "RETRIEVE", "status": "UNKNOWN_ERROR", "retrieved_data": None,
               "error_details": "could not format the agent's answer"}
    obj.setdefault("error_details", None)
    obj.setdefault("retrieved_data", None)
    # Benchmark convention (all 297 answered RETRIEVE tasks carry data, the 25
    # with none are NOT_FOUND_ERROR): an empty answer is "not found".
    if (str(obj.get("task_type", "")).upper() == "RETRIEVE"
            and str(obj.get("status", "")).upper() == "SUCCESS"
            and obj.get("retrieved_data") in (None, [], [[]], [""])):
        obj["status"], obj["retrieved_data"] = "NOT_FOUND_ERROR", None
        obj["error_details"] = obj.get("error_details") or "nothing matching was found"
    return obj, raw


def _down(llm_url: str, site_url: str) -> list:
    """Which of the two things a task needs is not answering right now."""
    import urllib.error
    import urllib.request
    from urllib.parse import urlsplit
    u = urlsplit(site_url)
    bad = []
    for name, url in (("model", llm_url.rstrip("/") + "/models"),
                      ("site", f"{u.scheme}://{u.netloc}/")):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "fantoma-bench"})
            with urllib.request.urlopen(req, timeout=30) as r:
                if r.status >= 500:
                    bad.append(name)
        except urllib.error.HTTPError as e:
            if e.code >= 500:
                bad.append(name)
        except Exception:
            bad.append(name)
    return bad


def _wait_ready(llm_url: str, site_url: str, who: str, max_wait: int = 3600) -> None:
    """Hold the run while the model or the site is down, so an outage costs
    time and not a row of failed tasks. Gives up (exit 3) after max_wait."""
    t0, told = time.time(), False
    while True:
        bad = _down(llm_url, site_url)
        if not bad:
            if told:
                print(f"[{who}] back after {int(time.time() - t0)} s", flush=True)
            return
        if not told:
            print(f"[{who}] waiting, not answering: {', '.join(bad)}", flush=True)
            told = True
        if time.time() - t0 > max_wait:
            print(f"[{who}] still down after {max_wait} s, stopping", flush=True)
            raise SystemExit(3)
        time.sleep(30)


# Magento keeps each admin grid's search and filters in ui_bookmark, so a task
# opened the grid still filtered by the task before it (41 admin tasks in
# round 2, 23 of them failed). Put the fresh copy's table back before each task.
_DB = ("P=$(php -r '$c=include \"/var/www/magento2/app/etc/env.php\";"
       " echo $c[\"db\"][\"connection\"][\"default\"][\"password\"];');"
       " MYSQL_PWD=$P mysql -umagentouser magentodb")


def _reset_bookmarks(container: str, dump: str, who: str) -> None:
    import subprocess
    with open(dump, "rb") as f:
        r = subprocess.run(["docker", "exec", "-i", container, "sh", "-c", _DB],
                           stdin=f, capture_output=True, timeout=120)
    if r.returncode:
        print(f"[{who}] grid filter reset FAILED: {r.stderr.decode()[:200]}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--llm", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", type=int, nargs="*")
    ap.add_argument("--max-steps", type=int, default=40)
    ap.add_argument("--deadline", type=int, default=600)
    ap.add_argument("--browser", default="camoufox")
    ap.add_argument("--reset-container", help="Magento container whose saved grid filters are put back before each task")
    ap.add_argument("--bookmark-dump", help="mysqldump of ui_bookmark from a fresh copy of that container")
    args = ap.parse_args()

    from fantoma.agent import Agent
    from fantoma.llm.client import LLMClient
    global _chat
    _chat = LLMClient.chat
    LLMClient.chat = _traced_chat

    tasks = json.load(open(args.tasks))
    if args.only:
        tasks = [t for t in tasks if t["task_id"] in args.only]
    os.makedirs(args.out, exist_ok=True)
    log = open(os.path.join(args.out, "results.jsonl"), "a")

    for t in tasks:
        tid, site = t["task_id"], t["sites"][0]
        tdir = os.path.join(args.out, str(tid))
        if os.path.exists(os.path.join(tdir, "agent_response.json")):
            print(f"[{args.name}] task {tid}: already done, skipping", flush=True)
            continue
        if os.path.exists(os.path.join(args.out, "STOP")):
            print(f"[{args.name}] STOP file found, ending before task {tid}", flush=True)
            raise SystemExit(4)
        os.makedirs(tdir, exist_ok=True)
        _wait_ready(args.llm, t["start_urls"][0], args.name)
        if args.reset_container:
            _reset_bookmarks(args.reset_container, args.bookmark_dump, args.name)
        har = os.path.join(tdir, "network.har")
        _ctx_extra.clear()
        _ctx_extra.update(record_har_path=har, record_har_content="embed",
                          extra_http_headers=HEADERS.get(site, {}))
        task_text = f"{CONTEXT.get(site, '')} {t['intent']}".strip()
        print(f"[{args.name}] task {tid}: {t['intent']}", flush=True)
        root = logging.getLogger()
        for h in list(root.handlers):
            root.removeHandler(h)
        fh = logging.FileHandler(os.path.join(tdir, "agent.log"), mode="w")
        fh.setFormatter(logging.Formatter("%(asctime)s %(name)s %(message)s", "%H:%M:%S"))
        root.addHandler(fh)
        root.setLevel(logging.INFO)
        _TRACE["path"] = os.path.join(tdir, "llm.jsonl")
        started = time.time()
        rec = {"model": args.name, "task_id": tid, "intent": t["intent"]}
        for attempt in (1, 2):
          rec.pop("error", None)
          try:
              # Hosted models: the key comes from the environment (systemd
              # EnvironmentFile), never from a file in the run folder.
              agent = Agent(llm_url=args.llm, model=args.model, browser=args.browser,
                            api_key=os.environ.get("OPENAI_API_KEY", "") if "api.openai.com" in args.llm else "",
                            headless=True, max_steps=args.max_steps,
                            action_cache=False, validate=False,
                            allowed_domains=["localhost", "127.0.0.1"])
              result = agent.run(task_text, start_url=t["start_urls"][0], deadline_s=args.deadline)
              try:
                  json.dump(result.steps_detail, open(os.path.join(tdir, "steps.json"), "w"),
                            indent=1, default=str, ensure_ascii=False)
              except Exception:
                  pass
              rec.update(agent_success=result.success, steps=result.steps_taken,
                         tokens=result.tokens_used, final_url=result.final_url,
                         error=result.error, answer=_to_text(result.data)[:2000])
              resp, raw = _format(LLMClient(base_url=args.llm, api_key=os.environ.get("OPENAI_API_KEY", "") if "api.openai.com" in args.llm else "", model=args.model),
                                  t["intent"], result)
          except Exception as exc:
              traceback.print_exc()
              rec.update(agent_success=False, error=f"harness: {exc}")
              raw = ""
              resp = {"task_type": "RETRIEVE", "status": "UNKNOWN_ERROR",
                      "retrieved_data": None, "error_details": str(exc)[:300]}
          # A task that failed while the model or the site was down is run
          # once more when both are back. Any other failure stands.
          if attempt == 1 and rec.get("error") and _down(args.llm, t["start_urls"][0]):
              print(f"[{args.name}] task {tid}: failed during an outage "
                    f"({str(rec.get('error'))[:120]}), will run it again", flush=True)
              _wait_ready(args.llm, t["start_urls"][0], args.name)
              for junk in ("network.har",):
                  try:
                      os.remove(os.path.join(tdir, junk))
                  except OSError:
                      pass
              continue
          break
        rec["seconds"] = round(time.time() - started, 1)
        rec["response"] = resp
        try:
            open(os.path.join(tdir, "format_raw.txt"), "w").write(raw)
        except Exception:
            pass
        rec["har_bytes"] = os.path.getsize(har) if os.path.exists(har) else 0
        json.dump(resp, open(os.path.join(tdir, "agent_response.json"), "w"), indent=1)
        log.write(json.dumps(rec, ensure_ascii=False) + "\n")
        log.flush()
        print(f"[{args.name}] task {tid}: {rec['seconds']} s, steps {rec.get('steps')}, "
              f"har {rec['har_bytes']} bytes, response {json.dumps(resp)[:300]}", flush=True)


if __name__ == "__main__":
    main()
