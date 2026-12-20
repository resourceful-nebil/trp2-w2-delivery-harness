"""The front door: Factory contract v1 over the Sim Hours relay.

One process. The main thread long-polls the relay inbox; each item is handled on
a worker thread and answered with endpoint_reply before its deadline.

Duplicates are handled twice over:
  - the same relay message_id is answered once (the relay also enforces this);
  - the same deliver request_id (per run) returns the first stored result and
    changes nothing; the same order_id (per run) is one order.
"""
import json
import os
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp_client import McpClient, McpError, load_env  # noqa: E402
import store  # noqa: E402
import factory  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ENV = load_env(os.path.join(HERE, ".env"))
NAME = "nebiyou-delivery-harness"
VERSION = "0.1.0"
REPO_URL = ENV.get("HARNESS_REPO_URL", "https://github.com/resourceful-nebil/trp2-w2-delivery-harness")

relay = McpClient(ENV["SIMHOURS_RELAY_URL"], ENV["SIMHOURS_RELAY_KEY"], name=NAME)
pool = ThreadPoolExecutor(max_workers=16)
log = store.log


def git_sha():
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=HERE, text=True).strip()
    except Exception:
        return "0" * 40


def describe(_args, _item):
    return {
        "contract_version": "1",
        "name": NAME,
        "version": VERSION,
        "repo_url": REPO_URL,
        "harnesses": ["nebiyou-delivery-harness (Python, deterministic refund desk)"],
        "models": [factory.MODEL_NAME],
    }


_mtimes = {}
_reload_lock = threading.Lock()


def hot_reload():
    """Picks up edits to the app and factory without dropping the relay polls."""
    import importlib
    import refund_desk, larkspur_desk, apps
    with _reload_lock:
        for mod in (refund_desk, larkspur_desk, apps, factory):
            path = mod.__file__
            m = os.path.getmtime(path)
            if _mtimes.setdefault(path, m) != m:
                _mtimes[path] = m
                try:
                    importlib.reload(mod)
                    log("reloaded", path)
                except Exception as e:
                    log("reload_error", {"path": path, "error": repr(e)})


def handle(item):
    hot_reload()
    kind = item.get("kind")
    mid = item.get("message_id")
    tool = item.get("tool")
    args = item.get("args") or {}
    run_id = item.get("run_id") or args.get("run_id") or factory.run_for_product(args.get("product_id"))
    try:
        if kind == "webhook":
            log("webhook", item)
            return {"output": factory.webhook(run_id, item)}
        if kind == "probe":
            log("probe", item)
            return {"output": {"status": 200, "body": {"ok": True}}}
        if tool == "describe":
            return {"output": describe(args, item)}
        if tool == "submit_order":
            return {"output": factory.submit_order(run_id, args)}
        if tool == "order_status":
            return {"output": factory.order_status(run_id, args)}
        if tool == "deliver":
            return {"output": factory.deliver(run_id, args, item.get("deadline"))}
        # Contract-check tools (echo/change/start) and anything unexpected.
        if tool == "echo":
            return {"output": factory.echo(run_id, args)}
        if tool == "start":
            return {"output": {"accepted": True}}
        if tool == "change":
            return {"output": {"accepted": True, "applied": True}}
        log("unknown_tool", item)
        return {"error": {"code": "unknown_tool", "message": f"no tool {tool}"}}
    except Exception as e:  # never let one item kill the loop
        log("handler_error", {"item": item, "error": repr(e), "trace": traceback.format_exc()})
        return {"error": {"code": "internal_error", "message": repr(e)[:400]}}


answered = {}
answered_lock = threading.Lock()


def work(item):
    mid = item["message_id"]
    with answered_lock:
        if mid in answered:
            reply = answered[mid]
        else:
            reply = None
    if reply is None:
        started = time.time()
        reply = handle(item)
        with answered_lock:
            answered[mid] = reply
        log("handled", {"message_id": mid, "tool": item.get("tool"), "kind": item.get("kind"),
                        "run_id": item.get("run_id"), "ms": int((time.time() - started) * 1000),
                        "reply": reply})
    for attempt in range(4):
        try:
            res = relay.call("endpoint_reply", {"message_id": mid, **reply}, timeout=30)
            log("replied", {"message_id": mid, "status": res})
            return
        except Exception as e:
            log("reply_error", {"message_id": mid, "attempt": attempt, "error": repr(e)})
            time.sleep(0.5 * (attempt + 1))


seen_inflight = set()
seen_lock = threading.Lock()


def ack(mid):
    try:
        relay.call("endpoint_inbox_ack", {"message_id": mid}, timeout=15)
    except Exception as e:
        log("ack_error", repr(e))


def poller(n):
    while True:
        try:
            res = relay.call("endpoint_inbox_next", {"wait_s": 20}, timeout=40)
        except Exception as e:
            log("poll_error", {"poller": n, "error": repr(e)})
            time.sleep(1)
            continue
        item = res.get("item") if isinstance(res, dict) else None
        if not item:
            continue
        log("inbox", item)
        mid = item.get("message_id")
        with seen_lock:
            again = mid in seen_inflight and mid not in answered
            seen_inflight.add(mid)
        if again:
            continue  # already being worked on
        # Fast tools are answered straight away; only slow work is acknowledged,
        # so the reply never waits behind an extra round trip.
        if item.get("tool") in ("describe", "order_status", "submit_order", "echo", "start", "change") \
                or item.get("kind") in ("health", "probe"):
            work(item)  # on this thread: its connection to the relay is warm
            continue
        pool.submit(ack, mid)
        pool.submit(work, item)


def keep_awake():
    """While the harness runs, ask Windows not to sleep (a sleeping laptop froze Larkspur run 01a28f94 mid-shift).
    Lasts only as long as this process; no system setting is changed."""
    if os.name == "nt":
        try:
            import ctypes
            ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            log("keep_awake", "on")
        except Exception as e:
            log("keep_awake_error", repr(e))


def main():
    keep_awake()
    relay.initialize()
    log("start", {"name": NAME, "version": VERSION, "sha": git_sha()})
    factory.resume()
    print(f"{NAME} {VERSION} polling relay…", flush=True)
    threads = [threading.Thread(target=poller, args=(i,), daemon=True) for i in range(2)]
    for t in threads:
        t.start()
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
