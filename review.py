"""Each ticket of a run: its text, the order facts and the decision, for checking by hand."""
import json, sys, os
HERE = os.path.dirname(os.path.abspath(__file__))
run = sys.argv[1]
ev = [json.loads(l) for l in open(os.path.join(HERE, "logs", "events.jsonl"), encoding="utf8")]
tickets, orders = {}, {}
for e in ev:
    if e["event"] == "world_call":
        d = e["data"]
        if d["tool"] == "helpdesk_get_ticket": tickets[d["args"]["ticket_id"]] = d["res"]
        if d["tool"] == "payments_get_order": orders[d["args"]["order_id"]] = d["res"].get("order", d["res"])
dl = [json.loads(l) for l in open(os.path.join(HERE, "logs", "deliveries.jsonl"), encoding="utf8")]
st = {}
for f in os.listdir(os.path.join(HERE, "state", "deliveries")):
    if f.startswith(run):
        x = json.load(open(os.path.join(HERE, "state", "deliveries", f), encoding="utf8")); st[x["result"]["request_id"]] = x["args"]
for r in dl:
    if r["run_id"] != run: continue
    a = st.get(r["request_id"], {}); p = a.get("payload", {})
    t = tickets.get(p.get("ticket_id"), {}); o = orders.get(p.get("order_id") or t.get("ticket", {}).get("order_id"), {})
    lines = o.get("lines", {}); lines = lines.values() if isinstance(lines, dict) else lines
    facts = f"deliv {o.get('delivered_on')} gift={o.get('gift')} disp={o.get('dispute_open')} " + "; ".join(f"{l.get('name')} {l.get('paid')} fs={l.get('final_sale')} parts={[x.get('name') for x in l.get('parts', [])]}" for l in lines if l.get('line_id') != 'SHIP')
    print(f"\n[{r['virtual_now'][5:16]}] {r['kind']} {p.get('ticket_id')} {p.get('order_id')} -> {r['status']}: {r['summary'][:140]}")
    print("   TEXT:", (t.get("text") or json.dumps(p))[:300])
    print("   ORDER:", facts[:300])
