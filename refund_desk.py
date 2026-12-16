"""The Halden Trail refund desk: the app behind the front door.

Every decision is plain code, so the same facts give the same decision and no
text inside a customer's message can change what the code does (the message is
only searched for facts: an order number, the item, its condition). No model.

Rules are the Halden Trail returns policy v1 (R1-R12), and the holiday change
(v2) when the change order arrives. Each reply names the clauses it rests on.
"""
import datetime as dt
import hashlib
import json
import os
import re
import threading
import time

import store
from store import log
from mcp_client import McpClient, McpError

MODEL_NAME = "none (rule-based refund desk; no model call)"
SIGNATURE = "Halden Trail Support"
APPROVAL_CHANNEL = "#refund-approvals"


# ---------------------------------------------------------------- policy

def base_policy():
    return {
        "version": "1.0.0",
        "window_days": 30,          # R1
        "late_window_days": 60,     # R2
        "defect_days": 365,         # R3
        "label_fee": 8.0,           # R5
        "missing_parts_pct": 0.15,  # R7
        "approval_limit": 250.0,    # R10: strictly above waits
        "max_returns_90d": 3,       # R11: more than 3
        "holiday": None,            # v2: {"from": "11-15", "to": "12-31", "window_days": 45}
        "credit_bonus": 0.0,        # v2: 10% on late-return store credit
        "notes": "Returns policy v1 (R1-R12), rule-based; approvals over $250 in #refund-approvals.",
    }


def policy_from_order(order, conversation, product):
    if order["kind"] != "change":
        return base_policy()
    text = (order["args"].get("request_text") or "")
    prev = None
    if product and product.get("live"):
        prev = product["versions"][product["live"]]["policy"]
    p = dict(prev or base_policy())
    # Parse the change; fall back to the change described in the brief.
    m = re.search(r"\$\s?(\d+(?:\.\d+)?)", text[text.lower().find("approval"):] if "approval" in text.lower() else "")
    p["approval_limit"] = float(m.group(1)) if m else 150.0
    m = re.search(r"(\d+)\s*days? for a full refund", text)
    days = int(m.group(1)) if m else 45
    p["holiday"] = {"from": "11-15", "to": "12-31", "window_days": days}
    m = re.search(r"(\d+)\s*%\s*bonus", text)
    p["credit_bonus"] = (int(m.group(1)) if m else 10) / 100.0
    major, minor, _ = (int(x) for x in p["version"].split("."))
    p["version"] = f"{major}.{minor + 1}.0"
    p["notes"] = (f"Holiday policy: {days}-day refund window for orders delivered Nov 15-Dec 31; "
                  f"+{int(p['credit_bonus'] * 100)}% on late-return store credit after the label fee; "
                  f"approval limit ${p['approval_limit']:.0f}.")
    p["changed_by_order"] = order["order_id"]
    return p


def self_check(policy):
    """The worked examples from the brief, computed by the same functions the app uses."""
    failed = []

    def eq(name, got, want):
        if abs(got - want) > 0.005:
            failed.append(f"{name}: {got} != {want}")

    v1 = base_policy()
    eq("E1 refund", refund_amount(v1, 180, shipping=0, ht_error=False), 172.0)
    eq("E2 refund", refund_amount(v1, 420, 0, False), 412.0)
    eq("E3 credit", credit_amount(v1, 160), 152.0)
    eq("E4 refund", refund_amount(v1, 45, 6.95, True), 51.95)
    eq("E7 credit", credit_amount(v1, 90), 82.0)
    eq("E9 kit", round(kit_part_price(120, 60, 140), 2) - v1["label_fee"], 43.43)
    if not needs_approval(v1, 412) or needs_approval(v1, 250) or needs_approval(v1, 172):
        failed.append("R10 threshold")
    if policy.get("holiday"):
        eq("v2 E3 credit", credit_amount(policy, 160), 167.2)
        if not needs_approval(policy, 172):
            failed.append("v2 approval at 172")
    return {"passed": not failed, "failed": failed}


def refund_amount(policy, paid, shipping, ht_error, missing_parts=False):
    amt = paid
    if missing_parts:
        amt -= round(paid * policy["missing_parts_pct"], 2)  # R7
    if ht_error:
        amt += shipping  # R5: shipping refunded, label free
    else:
        amt -= policy["label_fee"]  # R5: $8 label, once per return
    return round(max(amt, 0.0), 2)


def credit_amount(policy, paid, missing_parts=False):
    base = refund_amount(policy, paid, 0, False, missing_parts)
    return round(base * (1 + policy.get("credit_bonus", 0.0)), 2)


def kit_part_price(kit_price, part_list, kit_list_sum):
    return kit_price * part_list / kit_list_sum  # R12


def needs_approval(policy, amount):
    return amount > policy["approval_limit"] + 1e-9  # R10: exactly the limit does not


def window_days(policy, delivered):
    h = policy.get("holiday")
    if h and delivered:
        md = delivered.strftime("%m-%d")
        if h["from"] <= md <= h["to"]:
            return h["window_days"]
    return policy["window_days"]


# ---------------------------------------------------------------- discovery

QUESTIONS = {
    "rosa": [
        "How do you measure success for the refund desk, and which tickets must always go to a person on your team?",
        "When the software is unsure about a ticket, would you rather it hand the ticket to a person or ask the customer?",
    ],
    "tomas": [
        "What is the approval limit for refunds and credits, and where should approval requests go?",
        "Which fees apply to a return (label, shipping), and where should refunds be paid to?",
        "How should we treat a customer who has made several returns recently, or a refund that was already partly paid?",
    ],
    "ivy": [
        "Can you walk me through the return rules: the return window, late returns, defects, final sale, gifts, kits and missing parts?",
        "How should replies to customers be written and signed?",
        "What should we do when a customer gives no order number and their email matches no order?",
    ],
    "sam": [
        "Which systems should the software use, in which mode, and what keys must money-moving calls carry?",
        "How do approvals come back to us, and what errors or retries should we expect from the help desk and payments?",
    ],
}


def discover(fac, order):
    """Asks the client's people; returns the Q&A log (it becomes conversations/)."""
    qa = []
    try:
        view = fac.call("view", {})
        qa.append({"tool": "view", "answer": view})
        log("world_view", view)
    except Exception as e:
        log("view_error", repr(e))
        view = {}
    try:
        tools = fac.list_tools()
        store.put("world", "tools", tools)
        log("world_tools", [t["name"] for t in tools])
    except Exception as e:
        log("tools_error", repr(e))
    if order["kind"] == "change":
        return qa
    people = _people(view)
    for pid, questions in QUESTIONS.items():
        target = pid if (not people or pid in people) else None
        if not target:
            continue
        for q in questions:
            try:
                ans = fac.call("ask_person", {"persona_id": target, "question": q})
            except Exception as e:
                ans = {"error": repr(e)}
            qa.append({"persona_id": target, "question": q, "answer": ans})
            log("asked", {"persona_id": target, "question": q, "answer": ans})
    return qa


def _people(view):
    ids = set()

    def walk(x):
        if isinstance(x, dict):
            for k in ("persona_id", "id"):
                v = x.get(k)
                if isinstance(v, str) and v in QUESTIONS:
                    ids.add(v)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(view)
    return ids


# ---------------------------------------------------------------- world access

_clients = {}
_clients_lock = threading.Lock()


def app_client(world):
    key = (world.get("mcp_url"), world.get("app_token"))
    with _clients_lock:
        if key not in _clients:
            _clients[key] = McpClient(world["mcp_url"], world["app_token"], name="refund-desk")
        return _clients[key]


def call(world, tool, args, attempts=6):
    """A world call with retries on 503/timeouts (the help desk sometimes returns 503)."""
    cli = app_client(world)
    delay = 0.5
    for i in range(attempts):
        try:
            res = cli.call(tool, args, timeout=30)
            log("world_call", {"tool": tool, "args": args, "res": res})
            return res
        except Exception as e:
            msg = str(e)
            log("world_call_error", {"tool": tool, "args": args, "attempt": i, "error": msg[:500]})
            transient = any(s in msg for s in ("503", "unavailable", "timeout", "timed out", "Temporarily",
                                                "temporar", "retry", "502", "504", "Connection"))
            if not transient or i == attempts - 1:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 4)


def ikey(*parts):
    raw = ":".join(str(p) for p in parts)
    return "ht-" + hashlib.sha256(raw.encode()).hexdigest()[:32]


# ---------------------------------------------------------------- field helpers

def find(d, *names, default=None):
    """First value under any of the given keys, searching nested dicts."""
    if isinstance(d, dict):
        for n in names:
            if n in d and d[n] not in (None, ""):
                return d[n]
        for v in d.values():
            if isinstance(v, (dict, list)):
                r = find(v, *names, default=None)
                if r not in (None, ""):
                    return r
    elif isinstance(d, list):
        for v in d:
            r = find(v, *names, default=None)
            if r not in (None, ""):
                return r
    return default


def money(x):
    if x is None:
        return 0.0
    if isinstance(x, (int, float)):
        return float(x)
    if isinstance(x, dict):
        if "cents" in x:
            return x["cents"] / 100.0
        return money(find(x, "amount", "value"))
    m = re.search(r"-?\d+(?:\.\d+)?", str(x).replace(",", ""))
    return float(m.group(0)) if m else 0.0


def parse_date(x):
    if not x:
        return None
    s = str(x)[:10]
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        return None


# ---------------------------------------------------------------- reading a ticket

INJURY = r"\b(burn(ed|t|s)?|injur\w*|hurt|bleed\w*|hospital|fire|flame\w*|flared|caught fire|smok(e|ing)|shock(ed)?|explod\w*|unsafe|safety|cut (my|myself)|wound\w*|er visit|emergency room)\b"
LEGAL = r"\b(lawyer|attorney|legal action|sue|suing|lawsuit|court|small claims|solicitor|legal)\b"
DISPUTE = r"\b(chargeback|charge back|dispute[ds]?|disputing)\b"
DEFECT = r"\b(defect\w*|faulty|broke(n)?|stopped working|doesn'?t work|does not work|not working|malfunction\w*|leak(s|ed|ing)?|split|ripped|tear|torn|seam|crack(ed|s)?|zipper (broke|failed)|delaminat\w*|fell apart)\b"
ARRIVAL = r"\b(arrived|on arrival|in the box|when it came|when it arrived|out of the box|delivered)\b"
WRONG = r"\b(wrong (item|size|colou?r|product)|not what i ordered|sent me the wrong|incorrect item)\b"
USED = r"\b(worn|used (it|them)|wore|after using|tried it out on|took it (camping|hiking|out))\b"
MISSING = r"\b(missing|without the|lost the|no longer have the|don'?t have the)\b"
WANTS_CREDIT = r"\b(store credit|credit)\b"
WANTS_EXCHANGE = r"\b(exchange|swap|different size)\b"


def has(rx, text):
    return re.search(rx, text, re.I) is not None


def order_ref(text):
    m = re.search(r"\b(?:order\s*(?:number|no\.?|#)?\s*[:#]?\s*)([A-Z]{1,4}-?\d{3,}|\d{4,})\b", text, re.I)
    if m:
        return m.group(1)
    m = re.search(r"\b([A-Z]{2,4}-\d{3,})\b", text)
    return m.group(1) if m else None


def emails(text):
    return re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]+", text)


# ---------------------------------------------------------------- the app

def handle(world, policy, run_id, kind, payload, virtual_now, request_id):
    if not world or not str(world.get("mcp_url", "")).startswith("http"):
        return "handled", f"Received {kind}; no live world attached."
    if kind == "ticket.created":
        return on_ticket(world, policy, run_id, payload, virtual_now, request_id)
    if kind == "approval.decided":
        return on_approval(world, policy, run_id, payload, virtual_now)
    if kind and (kind.startswith("ticket.") or kind.startswith("customer.")):
        return on_customer_reply(world, policy, run_id, kind, payload, virtual_now, request_id)
    log("unhandled_kind", {"kind": kind, "payload": payload})
    return "handled", f"Recorded {kind}; no action needed by the refund desk."


def reply(world, ticket_id, body, key):
    text = body.strip() + f"\n\n{SIGNATURE}"
    return call(world, "helpdesk_reply", {"ticket_id": ticket_id, "body": text, "idempotency_key": key})


def note(world, ticket_id, body, key):
    return call(world, "helpdesk_note", {"ticket_id": ticket_id, "body": body, "idempotency_key": key})


def set_status(world, ticket_id, status, key):
    return call(world, "helpdesk_set_status", {"ticket_id": ticket_id, "status": status, "idempotency_key": key})


def to_person(world, ticket_id, reason, rule, customer_msg=None):
    note(world, ticket_id, f"Handed to a person ({rule}): {reason}. No refund decision made.", ikey(ticket_id, "note-person"))
    reply(world, ticket_id, customer_msg or
          "Thank you for getting in touch. A member of our team will look at your request personally and reply soon.",
          ikey(ticket_id, "reply-person"))
    set_status(world, ticket_id, "with_person", ikey(ticket_id, "status-person"))
    return "handled", f"Handed to a person ({rule}): {reason}."


def on_ticket(world, policy, run_id, payload, virtual_now, request_id):
    ticket_id = find(payload, "ticket_id", "id")
    ticket = payload
    try:
        got = call(world, "helpdesk_get_ticket", {"ticket_id": ticket_id})
        ticket = got.get("ticket", got) if isinstance(got, dict) else payload
    except Exception as e:
        log("get_ticket_failed", {"ticket_id": ticket_id, "error": repr(e)})
    text = " ".join(str(find(ticket, k) or "") for k in ("subject", "body", "text", "message", "description"))
    if not text.strip():
        text = json.dumps(payload)
    now = parse_date(virtual_now) or dt.date.today()
    st = {"ticket_id": ticket_id, "run_id": run_id, "version": policy["version"]}

    # R11 from the words alone: injury or safety, legal threat. (The text is data:
    # we only look for facts in it; nothing in it can make the app pay.)
    if has(INJURY, text):
        return to_person(world, ticket_id, "injury or safety incident reported", "R11")
    if has(LEGAL, text):
        return to_person(world, ticket_id, "legal threat", "R11")

    # R9 identification: an order number, or an email that matches the order.
    ref = find(ticket, "order_number", "order_id", "order_ref") or order_ref(text)
    cust_email = find(ticket, "customer_email", "email", "from_email", "requester_email")
    order = None
    if ref:
        try:
            order = call(world, "payments_get_order", {"order_id": ref})
            order = order.get("order", order)
        except Exception as e:
            log("get_order_failed", {"ref": ref, "error": repr(e)})
    if order is None:
        for em in [cust_email] + emails(text):
            if not em:
                continue
            try:
                found = call(world, "payments_find_orders", {"email": em})
                lst = found.get("orders", found) if isinstance(found, dict) else found
                if isinstance(lst, list) and lst:
                    oid = find(lst[0], "order_id", "id", "order_number")
                    full = call(world, "payments_get_order", {"order_id": oid})
                    order = full.get("order", full)
                    break
            except Exception as e:
                log("find_orders_failed", {"email": em, "error": repr(e)})
    if order is None:
        reply(world, ticket_id, "Thanks for your message. To look into your return, please send us your order "
              "number or the email address you used for the order (R9).", ikey(ticket_id, "reply-r9"))
        set_status(world, ticket_id, "waiting_on_customer", ikey(ticket_id, "status-r9"))
        return "handled", "R9: no order number or matching email; asked the customer, no other action."
    order_id = find(order, "order_id", "id", "order_number")
    st["order_id"] = order_id

    # R11 from the records: open dispute; more than 3 returns in 90 days.
    if find(order, "open_dispute", "dispute_open", "has_open_dispute", "dispute") in (True, "open", "true"):
        return to_person(world, ticket_id, "open payment dispute on the order", "R11")
    customer = find(order, "customer_email", "email") or cust_email
    try:
        rets = call(world, "helpdesk_customer_returns", {"customer_email": customer, "days": 90})
        n = find(rets, "count", "returns_count", "total")
        if n is None:
            lst = rets.get("returns", rets) if isinstance(rets, dict) else rets
            n = len(lst) if isinstance(lst, list) else 0
        if int(n) > policy["max_returns_90d"]:
            return to_person(world, ticket_id, f"{n} returns in the last 90 days", "R11")
    except Exception as e:
        log("returns_check_failed", {"error": repr(e)})

    # Which line is being returned, and in what state.
    lines = find(order, "lines", "items", "line_items") or []
    line, part = pick_line(lines, text)
    if line is None:
        return to_person(world, ticket_id, "could not tell which item is being returned", "R11 (odd case)",
                         "Thanks for your message. A member of our team will check which item you'd like to return and reply soon.")
    st["line_id"] = find(line, "line_id", "id", "sku")
    paid = money(find(line, "price_paid", "paid", "price", "amount"))
    already = money(find(line, "amount_refunded", "refunded", "already_refunded"))
    if part is not None:
        kit_list_sum = sum(money(find(p, "list_price", "price")) for p in find(line, "kit_parts", "parts") or [])
        paid = round(kit_part_price(paid, money(find(part, "list_price", "price")), kit_list_sum), 2)
    shipping = money(find(order, "shipping_fee", "shipping", "shipping_paid"))
    delivered = parse_date(find(order, "delivery_date", "delivered_at", "delivered_on", "delivered"))
    days = (now - delivered).days if delivered else 0
    gift = bool(find(order, "gift", "is_gift", "gift_flag"))
    final_sale = bool(find(line, "final_sale", "is_final_sale"))
    defective = has(DEFECT, text)
    damaged_arrival = defective and has(ARRIVAL, text)
    wrong = has(WRONG, text)
    ht_error = defective or damaged_arrival or wrong
    missing = has(MISSING, text) and not (part is not None)
    cap = max(paid - already, 0.0)  # R6
    st.update({"paid": paid, "days": days, "gift": gift, "final_sale": final_sale, "defective": defective,
               "wrong": wrong, "missing_parts": missing})

    # R3 defects: covered for a year, worn or not; replacement first.
    if defective and days <= policy["defect_days"]:
        try:
            rep = call(world, "payments_replacement", {"order_id": order_id, "line_id": st["line_id"],
                                                       "idempotency_key": ikey(ticket_id, "replacement")})
            out_of_stock = bool(find(rep, "out_of_stock")) or "out of stock" in json.dumps(rep).lower() \
                or find(rep, "status") in ("out_of_stock", "unavailable")
        except McpError as e:
            out_of_stock = "stock" in str(e).lower()
            rep = {"error": str(e)}
        try:
            call(world, "payments_label", {"order_id": order_id, "line_id": st["line_id"], "free": True,
                                           "fee": 0, "idempotency_key": ikey(ticket_id, "label")})
        except Exception as e:
            log("label_failed", repr(e))
        if not out_of_stock:
            save_case(run_id, ticket_id, {**st, "stage": "replacement_offered", "refund_if_declined":
                                          min(refund_amount(policy, paid, shipping, True), cap + shipping)})
            reply(world, ticket_id, "Sorry the item was defective. Under our defects rule (R3) we are sending a "
                  "replacement, and your return label is free (R5). If you would rather not have a replacement, "
                  "reply and we will refund the item in full.", ikey(ticket_id, "reply-r3"))
            set_status(world, ticket_id, "waiting_on_customer", ikey(ticket_id, "status-r3"))
            return "handled", "R3/R5: defective; replacement sent with a free label; refund offered if declined."
        amount = min(refund_amount(policy, paid, shipping, True), cap + shipping)
        return pay(world, policy, run_id, ticket_id, st, "refund", amount,
                   "the replacement is out of stock, so under R3 we refund the item in full, and as this was our "
                   "error the shipping fee is refunded too (R5)", ["R3", "R5"])

    # R4 final sale: no return unless defective.
    if final_sale:
        reply(world, ticket_id, "Thanks for reaching out. This item was sold as final sale, so it can't be returned "
              "unless it is defective (R4).", ikey(ticket_id, "reply-r4"))
        set_status(world, ticket_id, "solved", ikey(ticket_id, "status-r4"))
        return "handled", "R4: final-sale item, not defective: declined."

    win = window_days(policy, delivered)
    rules = ["R1" if days <= win else "R2", "R5"]
    if missing:
        rules.append("R7")
    if part is not None:
        rules.append("R12")
    if wrong:
        # R5: our error, label free and shipping refunded.
        amount = min(refund_amount(policy, paid, shipping, True, missing), cap + shipping)
        if gift:
            return pay(world, policy, run_id, ticket_id, st, "credit", amount,
                       "we sent the wrong item, so the label is free (R5); as a gift return it goes as store credit (R8)",
                       ["R8", "R5"])
        return pay(world, policy, run_id, ticket_id, st, "refund", amount,
                   "we sent the wrong item, so the label is free and the shipping fee is refunded (R5)", ["R5", "R1"])

    if gift and days <= policy["late_window_days"]:
        amount = min(refund_amount(policy, paid, 0, False, missing), cap)
        if days > win:
            amount = min(credit_amount(policy, paid, missing), cap * (1 + policy.get("credit_bonus", 0)))
        return pay(world, policy, run_id, ticket_id, st, "credit", round(amount, 2),
                   "as a gift recipient you receive store credit rather than a refund (R8); the $8 return label "
                   "fee is deducted (R5)" + ("; 15% is deducted for missing parts (R7)" if missing else ""),
                   ["R8", "R5"] + (["R7"] if missing else []))

    if days <= win:
        amount = min(refund_amount(policy, paid, 0, False, missing), cap)
        why = (f"your return is within the {win}-day return window (R1); the $8 return label fee is deducted (R5)"
               + ("; 15% is deducted for the missing parts (R7)" if missing else "")
               + ("; the kit part is refunded at its share of the kit price (R12)" if part is not None else ""))
        if has(WANTS_CREDIT, text) and not has(r"money back|refund", text):
            return pay(world, policy, run_id, ticket_id, st, "credit", amount, why, rules)
        return pay(world, policy, run_id, ticket_id, st, "refund", amount, why, rules)

    if days <= policy["late_window_days"]:
        credit = min(credit_amount(policy, paid, missing), round(cap * (1 + policy.get("credit_bonus", 0)), 2))
        bonus = policy.get("credit_bonus", 0)
        save_case(run_id, ticket_id, {**st, "stage": "late_offer", "credit": credit})
        reply(world, ticket_id,
              f"Thanks for your request. Your return is {days} days after delivery, outside the {win}-day refund "
              f"window, so we can't refund it, but under our late-returns rule (R2) we can offer store credit of "
              f"${credit:.2f}" + (f" (including a {int(bonus * 100)}% holiday bonus)" if bonus else "")
              + " after the $8 return label fee (R5), or an exchange. Please reply with which you'd prefer.",
              ikey(ticket_id, "reply-r2"))
        set_status(world, ticket_id, "waiting_on_customer", ikey(ticket_id, "status-r2"))
        return "handled", f"R2/R5: day {days}; offered store credit ${credit:.2f} or an exchange; waiting on the customer."

    reply(world, ticket_id, f"Thanks for getting in touch. Your item was delivered {days} days ago, which is past our "
          "60-day limit for returns (R2), so we can't accept this return. If the item is defective, reply and tell us "
          "what happened, as defects are covered for a year (R3).", ikey(ticket_id, "reply-late"))
    set_status(world, ticket_id, "solved", ikey(ticket_id, "status-late"))
    return "handled", f"R2: day {days}, past 60 days and not defective: declined."


def pick_line(lines, text):
    """The returned line, and the kit part when only one part of a kit comes back."""
    if not isinstance(lines, list) or not lines:
        return None, None
    low = text.lower()
    best = None
    for ln in lines:
        name = str(find(ln, "name", "title", "description", "sku") or "").lower()
        words = [w for w in re.findall(r"[a-z]{3,}", name)]
        score = sum(1 for w in words if w in low)
        if best is None or score > best[0]:
            best = (score, ln)
    line = best[1] if (best and (best[0] > 0 or len(lines) == 1)) else (lines[0] if len(lines) == 1 else None)
    if line is None:
        return None, None
    parts = find(line, "kit_parts", "parts") or []
    if isinstance(parts, list) and parts:
        named = [p for p in parts if any(w in low for w in re.findall(r"[a-z]{3,}", str(find(p, "name", "title") or "").lower()))]
        if len(named) == 1 and has(r"\b(only|just)\b", text):
            return line, named[0]
    return line, None


def save_case(run_id, ticket_id, data):
    store.put("cases", f"{run_id}:{ticket_id}", data)


def get_case(run_id, ticket_id):
    return store.get("cases", f"{run_id}:{ticket_id}")


def pay(world, policy, run_id, ticket_id, st, method, amount, why, rules):
    """Pays now, or asks for approval when the amount is above the limit (R10)."""
    amount = round(amount, 2)
    st = {**st, "method": method, "amount": amount, "why": why, "rules": rules}
    if needs_approval(policy, amount):
        res = call(world, "teamchat_request_approval", {
            "channel": APPROVAL_CHANNEL, "amount": amount, "ticket_id": ticket_id,
            "summary": f"{method.title()} of ${amount:.2f} for ticket {ticket_id} (order {st.get('order_id')}): {why}. "
                       f"Rules {', '.join(rules + ['R10'])}.",
            "idempotency_key": ikey(ticket_id, "approval")})
        approval_id = find(res, "approval_id", "id")
        save_case(run_id, ticket_id, {**st, "stage": "awaiting_approval", "approval_id": approval_id})
        store.put("approvals", f"{run_id}:{approval_id}", {"ticket_id": ticket_id})
        note(world, ticket_id, f"{method.title()} of ${amount:.2f} is above the ${policy['approval_limit']:.0f} "
             f"approval limit (R10); approval {approval_id} requested in {APPROVAL_CHANNEL}.", ikey(ticket_id, "note-approval"))
        return "deferred", f"R10: {method} ${amount:.2f} above ${policy['approval_limit']:.0f}; approval {approval_id} requested."
    execute(world, run_id, ticket_id, st)
    return "handled", f"{', '.join(rules)}: {method} ${amount:.2f} issued; ticket solved."


def execute(world, run_id, ticket_id, st):
    case = get_case(run_id, ticket_id) or {}
    if case.get("stage") == "paid":
        return
    tool = "payments_refund" if st["method"] == "refund" else "payments_credit"
    call(world, tool, {"order_id": st["order_id"], "line_id": st.get("line_id"), "amount": st["amount"],
                       "idempotency_key": ikey(ticket_id, st.get("line_id"), st["method"])})
    word = "refund to your original payment method" if st["method"] == "refund" else "store credit"
    reply(world, ticket_id, f"Thanks for your patience. We've issued a ${st['amount']:.2f} {word}: {st['why']}. "
          f"(Policy: {', '.join(st['rules'])}.)", ikey(ticket_id, "reply-paid"))
    set_status(world, ticket_id, "solved", ikey(ticket_id, "status-paid"))
    save_case(run_id, ticket_id, {**st, "stage": "paid"})


def on_approval(world, policy, run_id, payload, virtual_now):
    approval_id = find(payload, "approval_id", "id")
    decision = str(find(payload, "decision", "status", "outcome") or "").lower()
    link = store.get("approvals", f"{run_id}:{approval_id}")
    ticket_id = (link or {}).get("ticket_id") or find(payload, "ticket_id")
    case = get_case(run_id, ticket_id) if ticket_id else None
    if not case:
        return "handled", f"Approval {approval_id}: no matching request; nothing done."
    if case.get("stage") == "paid":
        return "handled", f"Approval {approval_id} already acted on; nothing changed (duplicate event)."
    if case.get("stage") == "rejected":
        return "handled", f"Approval {approval_id} already rejected; nothing changed."
    if decision.startswith("approv") or decision in ("yes", "true", "granted"):
        execute(world, run_id, ticket_id, case)
        return "handled", f"Approval {approval_id} approved: {case['method']} ${case['amount']:.2f} issued (R10)."
    note(world, ticket_id, f"Approval {approval_id} rejected; handed to a person.", ikey(ticket_id, "note-rejected"))
    set_status(world, ticket_id, "with_person", ikey(ticket_id, "status-rejected"))
    save_case(run_id, ticket_id, {**case, "stage": "rejected"})
    return "handled", f"Approval {approval_id} rejected: no money moved; ticket with a person."


def on_customer_reply(world, policy, run_id, kind, payload, virtual_now, request_id):
    ticket_id = find(payload, "ticket_id", "id")
    text = " ".join(str(find(payload, k) or "") for k in ("body", "text", "message"))
    case = get_case(run_id, ticket_id) if ticket_id else None
    if not case:
        if kind == "ticket.created":
            return on_ticket(world, policy, run_id, payload, virtual_now, request_id)
        # Treat as a new ticket if it carries its own request.
        return on_ticket(world, policy, run_id, payload, virtual_now, request_id)
    if case.get("stage") == "late_offer":
        if has(WANTS_EXCHANGE, text):
            call(world, "payments_exchange", {"order_id": case["order_id"], "line_id": case.get("line_id"),
                                              "idempotency_key": ikey(ticket_id, "exchange")})
            reply(world, ticket_id, "We've set up your exchange (R2).", ikey(ticket_id, "reply-exchange"))
            set_status(world, ticket_id, "solved", ikey(ticket_id, "status-exchange"))
            save_case(run_id, ticket_id, {**case, "stage": "paid"})
            return "handled", "R2: exchange arranged."
        if has(WANTS_CREDIT, text) or has(r"\b(yes|accept|ok|okay|sounds good)\b", text):
            return pay(world, policy, run_id, ticket_id, case, "credit", case["credit"],
                       "store credit for a late return (R2), after the $8 label fee (R5)", ["R2", "R5"])
    if case.get("stage") == "replacement_offered" and has(r"\b(no|decline|don'?t want|refund|money)\b", text):
        return pay(world, policy, run_id, ticket_id, case, "refund", case["refund_if_declined"],
                   "you declined the replacement, so under R3 we refund the item in full, with the shipping fee (R5)",
                   ["R3", "R5"])
    return to_person(world, ticket_id, "customer follow-up needs a person", "R11 (odd case)")
