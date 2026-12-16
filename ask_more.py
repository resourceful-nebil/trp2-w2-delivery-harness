"""Extra discovery: one question per rule area, asked in parallel; appended to the run's conversation log."""
import json, sys, glob, os
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp_client import McpClient
run = sys.argv[1]
o = json.load(open(glob.glob(f"state/orders/{run}*order-1.json")[0], encoding="utf8"))
w = o["args"]["world"]
Q = [
 ("ivy", "What is the rule for returns within the normal return window, and how is the day counted?"),
 ("ivy", "What happens with late returns after the return window, and after day 60?"),
 ("ivy", "How are defective items handled, and for how long after delivery are they covered?"),
 ("ivy", "Can final-sale items be returned?"),
 ("ivy", "What do we do when an item comes back without parts it was sold with?"),
 ("ivy", "What does a gift recipient get when they return something?"),
 ("ivy", "How is a single part of a kit refunded?"),
 ("ivy", "What do we need to identify a return, and what if the customer gives neither an order number nor a matching email?"),
 ("tomas", "Is there a cap on how much a refund or credit can be, for example when part was already refunded?"),
 ("tomas", "Where do refunds go: to the original payment method or somewhere else?"),
 ("rosa", "What share of routine tickets do you want closed without a person?"),
 ("sam", "Should every call that moves money carry an idempotency key, and what happens if an approval decision arrives twice?"),
 ("sam", "Are we in test mode or live mode, and does the help desk ever return errors we should retry?"),
 ("ivy", "Should replies mention the policy clause, and how should they be signed?"),
]
def ask(pq):
    p, q = pq
    c = McpClient(w["mcp_url"], w["factory_token"], name="discovery")
    try:
        r = c.call("ask_person", {"persona_id": p, "question": q})
        r = r.get("data", r)
        return {"persona_id": p, "question": q, "answer": r.get("response", r)}
    except Exception as e:
        return {"persona_id": p, "question": q, "error": repr(e)}
with ThreadPoolExecutor(7) as ex:
    out = list(ex.map(ask, Q))
path = f"conversations/{run}_halden-order-1_extra.json"
json.dump({"run_id": run, "qa": out}, open(path, "w", encoding="utf8"), indent=1)
for x in out:
    print(x["persona_id"], "|", x["question"][:70], "->", json.dumps(x.get("answer") or x.get("error"))[:160])
