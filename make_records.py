"""Builds deliveries/, ledger/ and the figures for RELEASES.md and RESULTS.md from the harness's own logs.

Every figure in those files comes from here, so they can be re-made and checked:
    python -I make_records.py
Inputs: logs/deliveries.jsonl, logs/releases.jsonl, logs/events.jsonl, state/orders/*.json.
"""
import glob
import json
import os
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
RUNS = {  # Sim Hours runs made with this harness, and how each one counts
    "01a27fe1-226b-705d-8c75-224d61a4314f": "Halden Trail rehearsal (graded 70, not submitted)",
    "01a27ff9-84fe-7646-b28d-ef9483eabd01": "Halden Trail, submitted as final (graded 97)",
    "01a28f94-e18e-73a9-b4b6-134e048e7c20": "Larkspur Pantry, Friday client (graded 60; harness froze at 22:05 when the laptop slept)",
    "01a2927c-6fa5-77f6-925c-75fc893a39d5": "Larkspur Pantry, second attempt (graded 96; change order 1 coded by hand mid-shift)",
}


def jl(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def ts(s):
    return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")


def main():
    deliveries = jl(os.path.join(HERE, "logs", "deliveries.jsonl"))
    releases = jl(os.path.join(HERE, "logs", "releases.jsonl"))
    events = jl(os.path.join(HERE, "logs", "events.jsonl"))
    os.makedirs(os.path.join(HERE, "deliveries"), exist_ok=True)
    os.makedirs(os.path.join(HERE, "ledger"), exist_ok=True)
    summary = {"runs": {}, "releases": []}

    for run, label in RUNS.items():
        rows = [d for d in deliveries if d["run_id"] == run]
        with open(os.path.join(HERE, "deliveries", f"{run}.jsonl"), "w", encoding="utf-8") as f:
            for d in rows:
                f.write(json.dumps({"request_id": d["request_id"], "kind": d["kind"], "served_by_version": d["version"],
                                    "status": d["status"], "time": d["t"], "virtual_now": d["virtual_now"],
                                    "ms": d["ms"], "summary": d["summary"]}) + "\n")
        ms = [d["ms"] for d in rows]
        by_version, by_status = {}, {}
        for d in rows:
            by_version[d["version"]] = by_version.get(d["version"], 0) + 1
            by_status[d["status"]] = by_status.get(d["status"], 0) + 1
        repeats = sum(1 for e in events if e["event"] == "deliver_repeat" and str(e["data"].get("key", "")).startswith(run))

        # Ledger: one entry per stage for each order of this run.
        ledger = []
        for path in glob.glob(os.path.join(HERE, "state", "orders", f"{run}_*.json")):
            with open(path, encoding="utf-8") as f:
                o = json.load(f)
            key = f"{run}:{o['order_id']}"
            received = datetime.fromtimestamp(o["created"])
            stage_ev = [e for e in events if e["event"] == "stage" and e["data"].get("order") == key]
            checks = [e for e in events if e["event"] == "checks" and e["data"].get("order") == key]
            live = [e for e in events if e["event"] in ("mark_build_complete", "report_change_live")
                    and e["data"].get("order") == key]
            if stage_ev:  # recorded stage by stage (harness from 19 Dec)
                marks = [(e["data"]["to"], ts(e["t"])) for e in stage_ev]
                if live:
                    marks.append(("live", ts(live[-1]["t"])))
                for (stage, start), nxt in zip(marks, marks[1:] + [(None, None)]):
                    ledger.append({"order_id": o["order_id"], "kind": o["kind"], "stage": stage,
                                   "start": start.isoformat(), "end": nxt[1].isoformat() if nxt[1] else None,
                                   "seconds": (nxt[1] - start).total_seconds() if nxt[1] else None,
                                   "model": "none", "cost_usd": 0.0, "source": "events.jsonl stage"})
            else:  # Halden runs (16 Dec): stages were not logged one by one, so two spans are derived
                t_check = ts(checks[-1]["t"]) if checks else None
                t_live = ts(live[-1]["t"]) if live else None
                if t_check:
                    ledger.append({"order_id": o["order_id"], "kind": o["kind"], "stage": "discovery+build+test",
                                   "start": received.isoformat(timespec="seconds"), "end": t_check.isoformat(),
                                   "seconds": round((t_check - received).total_seconds()), "model": "none",
                                   "cost_usd": 0.0, "source": "order created -> checks event"})
                if t_check and t_live:
                    ledger.append({"order_id": o["order_id"], "kind": o["kind"], "stage": "gate+deploy+switch",
                                   "start": t_check.isoformat(), "end": t_live.isoformat(),
                                   "seconds": round((t_live - t_check).total_seconds()), "model": "none",
                                   "cost_usd": 0.0, "source": "checks event -> mark_build_complete/report_change_live"})
        with open(os.path.join(HERE, "ledger", f"{run}.jsonl"), "w", encoding="utf-8") as f:
            for row in ledger:
                f.write(json.dumps(row) + "\n")

        summary["runs"][run] = {
            "label": label, "deliveries": len(rows), "by_status": by_status, "by_version": by_version,
            "repeats_answered_from_store": repeats,
            "ms_mean": round(sum(ms) / len(ms)) if ms else None, "ms_max": max(ms) if ms else None,
            "first": rows[0]["t"] if rows else None, "last": rows[-1]["t"] if rows else None,
            "ledger": ledger, "model_cost_usd": 0.0,
        }
    summary["releases"] = [r for r in releases if r["run_id"] in RUNS]
    # logs/ stays private (it holds run tokens); these copies carry no secrets.
    with open(os.path.join(HERE, "ledger", "releases.jsonl"), "w", encoding="utf-8") as f:
        for r in summary["releases"]:
            f.write(json.dumps(r) + "\n")
    # Tickets re-decided after a mold fix during the shift (reprocess.py): the first reply stays in
    # deliveries/<run>.jsonl, the second decision is here.
    redo = [r for r in jl(os.path.join(HERE, "logs", "redo.jsonl")) if r["run_id"] in RUNS]
    with open(os.path.join(HERE, "deliveries", "redo.jsonl"), "w", encoding="utf-8") as f:
        for r in redo:
            f.write(json.dumps(r) + "\n")
    hooks = [h for h in jl(os.path.join(HERE, "logs", "webhooks.jsonl")) if h["run_id"] in RUNS]
    with open(os.path.join(HERE, "deliveries", "webhooks.jsonl"), "w", encoding="utf-8") as f:
        for h in hooks:
            f.write(json.dumps(h) + "\n")
    with open(os.path.join(HERE, "ledger", "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=1)
    for run, s in summary["runs"].items():
        print(run[:8], s["label"], s["deliveries"], s["by_status"], s["by_version"], "mean ms", s["ms_mean"],
              "max", s["ms_max"], "repeats", s["repeats_answered_from_store"])
        for row in s["ledger"]:
            print("   ", row["order_id"], row["stage"], row["seconds"], "s")


if __name__ == "__main__":
    main()
