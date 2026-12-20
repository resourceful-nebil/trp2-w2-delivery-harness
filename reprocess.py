"""Re-runs tickets that an earlier build of the mold decided wrongly (it could not read the ticket text).
Usage: python -I reprocess.py <run_id> <summary prefix>"""
import json, sys, os, glob
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import store, larkspur_desk
run, prefix = sys.argv[1], sys.argv[2]
p = json.load(open(glob.glob(f"state/products/{run}*")[0], encoding="utf8"))
world, policy = p["world"], p["versions"][p["live"]]["policy"]
rows = [json.loads(l) for l in open("logs/deliveries.jsonl", encoding="utf8") if run in l]
for d in rows:
    if prefix.startswith("ids:"):
        if d["request_id"] not in prefix[4:].split(","):
            continue
    elif not d["summary"].startswith(prefix):
        continue
    tid = d["request_id"]
    c = store.get("larkspur_cases", f"{run}_{tid}")
    if c and c.get("final") and not prefix.startswith("ids:") and not c.get("summary", "").startswith(prefix):
        continue  # already redone
    store.put("larkspur_cases", f"{run}_{tid}", {"final": False})
    try:
        st, summary = larkspur_desk.on_ticket(world, policy, run, {"ticket_id": tid}, d["virtual_now"], tid)
    except Exception as e:
        st, summary = "error", repr(e)[:200]
    rec = {"t": __import__("time").strftime("%Y-%m-%dT%H:%M:%S"), "run_id": run, "request_id": tid, "redo_of": d["summary"], "status": st, "summary": summary}
    open("logs/redo.jsonl", "a", encoding="utf8").write(json.dumps(rec) + "\n")
    print(tid, st, summary[:150])
