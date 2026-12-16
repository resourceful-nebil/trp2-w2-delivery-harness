"""The brief's ten worked examples (E1-E10) against a fake world: expected outcome per example."""
import os, sys, json, shutil, tempfile
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import store
store.STATE = tempfile.mkdtemp()
import refund_desk as rd

def L(lid, name, paid, final=False, parts=None, sku=None):
    return {"line_id": lid, "sku": sku or lid, "name": name, "paid": paid, "list_price": paid, "final_sale": final,
            "kit_parts": parts or [], "refunded": 0, "credited": 0, "remaining": paid}
SHIP = lambda c: {"line_id": "SHIP", "name": "Shipping", "paid": c, "remaining": c}
ORDERS = {
 "O1": {"customer": "C1", "email": "a@x.com", "delivered_on": "2026-12-01", "gift": False, "dispute_open": False, "lines": [L("L1","Rain jacket",18000), SHIP(0)]},
 "O2": {"customer": "C2", "email": "b@x.com", "delivered_on": "2026-11-28", "gift": False, "dispute_open": False, "lines": [L("L1","Two-person tent",42000), SHIP(0)]},
 "O3": {"customer": "C3", "email": "c@x.com", "delivered_on": "2026-10-20", "gift": False, "dispute_open": False, "lines": [L("L1","Hiking boots",16000), SHIP(0)]},
 "O4": {"customer": "C4", "email": "d@x.com", "delivered_on": "2026-12-10", "gift": False, "dispute_open": False, "lines": [L("L1","Headlamp",4500), SHIP(695)]},
 "O5": {"customer": "C5", "email": "e@x.com", "delivered_on": "2026-12-09", "gift": False, "dispute_open": False, "lines": [L("L1","Clearance gloves",2000,final=True), SHIP(0)]},
 "O7": {"customer": "C7", "email": "g@x.com", "delivered_on": "2026-12-04", "gift": True, "dispute_open": False, "lines": [L("L1","Fleece",9000), SHIP(0)]},
 "O8": {"customer": "C8", "email": "h@x.com", "delivered_on": "2026-11-24", "gift": False, "dispute_open": False, "lines": [L("L1","Camp stove",11000), SHIP(0)]},
 "O9": {"customer": "C9", "email": "i@x.com", "delivered_on": "2026-12-02", "gift": False, "dispute_open": False, "lines": [L("L1","Cook kit",12000,parts=[{"name":"Pot","list_price":8000},{"name":"Pan","list_price":6000}]), SHIP(0)]},
 "O10": {"customer": "C10", "email": "j@x.com", "delivered_on": "2026-12-06", "gift": False, "dispute_open": False, "lines": [L("L1","Water bottle",3500), SHIP(0)]},
}
TICKETS = {
 "E1": ("O1", "The rain jacket is too big, tags still on. I want my money back."),
 "E2": ("O2", "I'd like to return the two-person tent, it's unused."),
 "E3": ("O3", "Returning the hiking boots, unworn. I want a refund."),
 "E4": ("O4", "The headlamp arrived cracked."),
 "E5": ("O5", "Changed my mind about the gloves."),
 "E6": ("", "I want to return the stove I bought last month."),
 "E7": ("O7", "I got this fleece as a gift and want cash back."),
 "E8": ("O8", "It leaked fuel and flared up, I burned my hand."),
 "E9": ("O9", "Returning the unused pan only from the cook kit."),
 "E10": ("O10", "Returning the water bottle, unused."),
}
RETURNS = {"C10": 4}
calls = []
def fake_call(world, tool, args, attempts=7):
    calls.append((tool, args))
    if tool == "helpdesk_get_ticket":
        o, text = TICKETS[args["ticket_id"]]
        return {"ticket": {"ticket_id": args["ticket_id"], "customer": ORDERS.get(o, {}).get("customer", "C6"), "order_id": o, "text": text}}
    if tool == "payments_get_order":
        if args["order_id"] not in ORDERS: raise rd.WorldError(tool, "order_unknown", {})
        return {"order": {"order_id": args["order_id"], **ORDERS[args["order_id"]]}}
    if tool == "payments_find_orders": return {"order_ids": []}
    if tool == "helpdesk_customer_returns": return {"count": RETURNS.get(args["customer"], 0)}
    if tool == "teamchat_request_approval": return {"approval_id": "A-" + args["subject"]}
    return {"ok": True}
rd.call = fake_call
v1 = rd.base_policy()
NOW = "2026-12-14T16:00:00Z"
expected = {"E1": "refund $172.00", "E2": "approval", "E3": "$152.00", "E4": "replacement", "E5": "R4", "E6": "R9",
            "E7": "credit $82.00", "E8": "R11", "E9": "refund $43.43", "E10": "R11"}
ok = 0
for tid, (o, _) in TICKETS.items():
    calls.clear()
    status, summary = rd.handle({"mcp_url": "https://x"}, v1, "run", "ticket.created", {"ticket_id": tid, "order_id": o}, NOW, "r-" + tid)
    money = [(t, a.get("amount")) for t, a in calls if t in ("payments_refund", "payments_credit", "teamchat_request_approval", "payments_replacement")]
    good = expected[tid] in summary
    ok += good
    print(("PASS" if good else "FAIL"), tid, status, "|", summary, "|", money)
# E2 approval then duplicate approval event
calls.clear()
print(rd.on_approval({"mcp_url":"https://x"}, v1, "run", {"approval_id": "A-E2", "decision": "approved"}))
print(rd.on_approval({"mcp_url":"https://x"}, v1, "run", {"approval_id": "A-E2", "decision": "approved"}))
print("money calls after two approval events:", [(t, a.get("amount")) for t, a in calls if t.startswith("payments_refund")])
# change order: E1 after change needs approval at $172, E3 earns $167.20
v2 = rd.policy_from_order({"kind": "change", "order_id": "c", "args": {"request_text": "approval limit drops to $150. 45 days for a full refund. 10% bonus"}}, [], {"live": "1.0.0", "versions": {"1.0.0": {"policy": v1}}})
store.STATE = tempfile.mkdtemp()
for tid in ("E1", "E3"):
    print("v2", tid, rd.handle({"mcp_url": "https://x"}, v2, "run2", "ticket.created", {"ticket_id": tid, "order_id": TICKETS[tid][0]}, NOW, "x"))
print(f"{ok}/10 examples as expected")
