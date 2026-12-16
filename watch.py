"""Prints the run so far: deliveries, webhooks, orders, and any errors."""
import json, os, sys, collections
HERE = os.path.dirname(os.path.abspath(__file__))
def rows(name):
    p = os.path.join(HERE, "logs", name)
    return [json.loads(l) for l in open(p, encoding="utf8")] if os.path.exists(p) else []
run = sys.argv[1] if len(sys.argv) > 1 else None
d = [r for r in rows("deliveries.jsonl") if not run or r["run_id"] == run]
for r in d[-int(os.environ.get("N", 60)):]:
    print(r["t"][11:], r["virtual_now"][5:16] if r.get("virtual_now") else "", r["kind"], r["version"], r["status"], f'{r["ms"]}ms', "|", r["summary"][:150])
print("--- statuses:", dict(collections.Counter(r["status"] for r in d)), "total", len(d))
for r in rows("webhooks.jsonl")[-20:]:
    if not run or r["run_id"] == run: print("WEBHOOK", r["t"][11:], r["type"], r["version"], "|", r["summary"][:150])
ev = rows("events.jsonl")
errs = [e for e in ev if e["event"] in ("app_error", "build_error", "webhook_error", "handler_error", "reply_error", "webhook_no_product")]
print("--- errors:", len(errs))
for e in errs[-6:]:
    print(e["t"][11:], e["event"], json.dumps(e["data"])[:400])
for e in ev:
    if e["event"] in ("report_change_live",): print("CHANGE LIVE", e["t"], json.dumps(e["data"])[:300])
w = [e for e in ev if e["event"] == "world_call_error"]
print("--- world call errors:", len(w), collections.Counter((e["data"]["tool"], e["data"].get("code")) for e in w).most_common(8))
