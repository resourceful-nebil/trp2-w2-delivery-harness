"""Specific discovery questions for Larkspur Pantry (the open questions got 'ask me about anything specific').
Asks only the questions not yet answered; appends to conversations/<run>_larkspur-order-1_specific.json."""
import json, sys, glob, os, time
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp_client import McpClient
run = sys.argv[1]
o = json.load(open(glob.glob(f"state/orders/{run}*order-1.json")[0], encoding="utf8"))
w = o["args"]["world"]
Q = [
 ("roisin", "What is the cutoff for skipping, pausing, swapping a meal or changing the address of a box, and what should we do with a request that comes after the cutoff?"),
 ("roisin", "When a customer reports a missing or spoiled item, what do we give them: a refund to the card or store credit, how much, and do we need anything from them first?"),
 ("roisin", "Which tickets must go to a person on your team instead of being handled by the software?"),
 ("roisin", "When a customer asks to cancel, do we cancel straight away or offer something first?"),
 ("roisin", "How should we handle duplicate tickets from the same customer about the same thing?"),
 ("roisin", "How should replies be signed, and which ticket status should each outcome end in?"),
 ("declan", "What are the packing cutoffs for each delivery day, and in which time zone?"),
 ("declan", "What must the Monday 09:00 packing report contain: which week, which figures, and in what format?"),
 ("declan", "What must we check before swapping a meal, for example allergens?"),
 ("declan", "If an address change or skip arrives after the packing cutoff, what happens to that week's box?"),
 ("declan", "For the weekly packing report you want from us on Monday 09:00: what should its summary say, for example boxes per delivery day, skips, pauses and swaps for that week?"),
 ("aoife", "When do we refund to the card and when do we give store credit, and is there an amount above which someone must approve it first?"),
 ("aoife", "How is the refund for a missing or spoiled item calculated: the item price, the whole box, delivery fees?"),
 ("aoife", "What if part of an order was already refunded or credited, and are final-sale or gift-card orders refundable?"),
 ("aoife", "Which approval channel do we use, and what should happen if an approval is rejected?"),
 ("tomas", "Which customers are office accounts, and what is different about how we handle their tickets?"),
 ("tomas", "Who is allowed to make changes on an office account, and what do we do if someone else asks?"),
 ("tomas", "Do office accounts get refunds, credits or invoices adjusted, and does anything need your approval?"),
 ("roisin", "A customer asks to cancel their subscription: should the software cancel it, and is there anything to check first?"),
 ("roisin", "Should replies be signed with a name, and after we reply should the ticket be marked solved?"),
 ("roisin", "When a customer wants to pause but does not say until when, what should we do?"),
 ("aoife", "Are final-sale or gift-card orders refundable when an item is missing, and is there a time limit for reporting missing or spoiled items?"),
 ("declan", "Which week does the Monday packing report cover, and what number or list do you need in it?"),
 ("tomas", "While an office order waits for your approval, what should we tell the customer, and what if you reject it?"),
 ("aoife", "If a refund or credit for the same order was already given, what should we do with a second request?"),
 ("aoife", "What is the price of one meal when we refund a missing meal, and when a whole box never arrived do we refund the full order total?"),
]
path = f"conversations/{run}_larkspur-order-1_specific.json"
done = json.load(open(path, encoding="utf8"))["qa"] if os.path.exists(path) else []
ok = {(x["persona_id"], x["question"]) for x in done if "answer" in x}
todo = [q for q in Q if q not in ok]
def ask(pq):
    p, q = pq
    c = McpClient(w["mcp_url"], w["factory_token"], name="discovery", timeout=40)
    try:
        r = c.call("ask_person", {"persona_id": p, "question": q})
        r = r.get("data", r)
        return {"persona_id": p, "question": q, "answer": r.get("response", r)}
    except Exception as e:
        return {"persona_id": p, "question": q, "error": repr(e)[:200]}
with ThreadPoolExecutor(3) as ex:
    out = list(ex.map(ask, todo))
keep = [x for x in done if "answer" in x] + out
json.dump({"run_id": run, "qa": keep}, open(path, "w", encoding="utf8"), indent=1)
print(f"{sum('answer' in x for x in keep)}/{len(Q)} answered")
for x in out:
    a = x.get("answer"); a = a.get("reply", a) if isinstance(a, dict) else a
    print(x["persona_id"], "|", x["question"][:60], "->", (json.dumps(a) if a is not None else x.get("error"))[:300])
