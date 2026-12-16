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
APPROVAL_CHANNEL = "refund-approvals"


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
TRANSIENT = ("unavailable", "503", "502", "504", "timeout", "timed out", "temporar", "retry", "rate", "busy",
             "Connection", "overloaded")


class WorldError(Exception):
    def __init__(self, tool, code, response):
        super().__init__(f"{tool}: {code}")
        self.code = str(code)
        self.response = response


def app_client(world):
    key = (world.get("mcp_url"), world.get("app_token"))
    with _clients_lock:
        if key not in _clients:
            _clients[key] = McpClient(world["mcp_url"], world["app_token"], name="refund-desk")
        return _clients[key]


def call(world, tool, args, attempts=14):
    """A world call: unwraps {ok, data: {status, response}}; retries transient errors (help desk 503s)."""
    cli = app_client(world)
    delay = 0.5
    for i in range(attempts):
        try:
            res = cli.call(tool, args, timeout=30)
            data = res.get("data", res) if isinstance(res, dict) else res
            resp = data.get("response", data) if isinstance(data, dict) else data
            if isinstance(data, dict) and data.get("status") == "error":
                code = (resp or {}).get("error") if isinstance(resp, dict) else resp
                raise WorldError(tool, code or "error", resp)
            if isinstance(resp, dict) and resp.get("error") and not resp.get("ticket") and not resp.get("order"):
                # Errors can also come inside an ok envelope, e.g. {"error": "service_unavailable", "status": 503}.
                raise WorldError(tool, f"{resp.get('error')} {resp.get('status', '')}".strip(), resp)
            if isinstance(res, dict) and res.get("ok") is False:
                raise WorldError(tool, res.get("error") or "not_ok", res)
            log("world_call", {"tool": tool, "args": args, "res": resp})
            return resp
        except WorldError as e:
            log("world_call_error", {"tool": tool, "args": args, "attempt": i, "code": e.code, "resp": e.response})
            if not any(t.lower() in e.code.lower() for t in TRANSIENT) or i == attempts - 1:
                raise
        except Exception as e:
            log("world_call_error", {"tool": tool, "args": args, "attempt": i, "error": repr(e)[:400]})
            if i == attempts - 1 or not any(t.lower() in repr(e).lower() for t in TRANSIENT + ("HTTP 5",)):
                raise
        time.sleep(delay)
        delay = min(delay * 2, 6)


def ikey(*parts):
    raw = ":".join(str(p) for p in parts)
    return "ht-" + hashlib.sha256(raw.encode()).hexdigest()[:40]


def cents(dollars):
    return int(round(dollars * 100))


# ---------------------------------------------------------------- field helpers

def find(d, *names, default=None):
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


def parse_date(x):
    if not x:
        return None
    try:
        return dt.date.fromisoformat(str(x)[:10])
    except ValueError:
        return None


def local_date(virtual_now):
    """Virtual time is UTC; Halden Trail's delivery dates are local (US). Use the local date."""
    try:
        t = dt.datetime.fromisoformat(str(virtual_now).replace("Z", "+00:00"))
        return (t - dt.timedelta(hours=5)).date()  # the scenario's clock is US Eastern (UTC-5)
    except ValueError:
        return parse_date(virtual_now)


# ---------------------------------------------------------------- reading a ticket

INJURY = r"\b(burn(ed|t|s)?|injur\w*|hurt|bleed\w*|hospital|fire|flame\w*|flared|caught fire|smok(e|ing)|electric shock|shocked|explod\w*|unsafe|safety|wound\w*|emergency room|scald\w*)\b"
LEGAL = r"\b(lawyer|attorney|legal action|sue|suing|lawsuit|court|small claims|solicitor|legal)\b"
DISPUTE = r"\b(chargeback|charge back|disputed? (the|this) (charge|payment)|opened a dispute|bank dispute)\b"
DEFECT = r"\b(defect\w*|faulty|broke(n)?|stopped working|doesn'?t work|does not work|not working|won'?t (turn on|work|zip|close)|malfunction\w*|leak(s|ed|ing)?|split|ripped|tore|torn|seam|crack(ed|s)?|delaminat\w*|fell apart|snapped|came apart|dead on arrival|damaged|bent|dented|crushed|shattered|smashed|unusable|frayed|peeling|faded after|holes?|worn through|gave out|failed after|fell off|coming apart|unravell?ed)\b"
WRONG = r"\b(wrong item|(sent|shipped|received|got|delivered|arrived)( me| with)? (the |a )?wrong|not what i ordered|incorrect item|different item than|isn'?t the item i ordered)\b"
MISSING = r"\b(missing|without the|lost the|no longer have the|don'?t have the|minus the)\b"
WANTS_CREDIT = r"\b(store credit|credit)\b"
WANTS_EXCHANGE = r"\b(exchange|swap)\b"
ACCEPT = r"\b(yes|accept|ok|okay|sounds good|i'?ll take|please do|go ahead)\b"


def has(rx, text):
    return re.search(rx, text or "", re.I) is not None


def emails(text):
    return re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]+", text or "")


def order_refs(text):
    return re.findall(r"\b([A-Z]{1,5}-?\d{3,}|\d{5,})\b", text or "")


# ---------------------------------------------------------------- the app

def handle(world, policy, run_id, kind, payload, virtual_now, request_id):
    if not world or not str(world.get("mcp_url", "")).startswith("http"):
        return "handled", f"Received {kind}; no live world attached."
    if kind == "ticket.created" or (kind or "").startswith("ticket."):
        return on_ticket(world, policy, run_id, payload, virtual_now, request_id)
    if kind == "approval.decided":
        return on_approval(world, policy, run_id, payload)
    if kind == "refund.settled":
        log("refund_settled", payload)
        return "handled", "Refund settlement recorded."
    log("unhandled_kind", {"kind": kind, "payload": payload})
    return "handled", f"Recorded {kind}; no action needed by the refund desk."


def on_webhook(world, policy, run_id, wtype, body):
    if wtype == "approval.decided":
        return on_approval(world, policy, run_id, body)
    log("webhook_other", {"type": wtype, "body": body})
    return "handled", f"{wtype} recorded."


def reply(world, ticket_id, text, key):
    try:
        return call(world, "helpdesk_reply", {"ticket_id": ticket_id, "text": text.strip() + f"\n\n{SIGNATURE}",
                                              "idempotency_key": key})
    except WorldError as e:
        if "merged" in e.code:
            return None
        raise


def note(world, ticket_id, text, key):
    return call(world, "helpdesk_note", {"ticket_id": ticket_id, "text": text, "idempotency_key": key})


def set_status(world, ticket_id, status, key):
    try:
        return call(world, "helpdesk_set_status", {"ticket_id": ticket_id, "status": status, "idempotency_key": key})
    except WorldError as e:
        if "merged" in e.code:
            return None
        raise


def to_person(world, ticket_id, reason, rule, customer_msg=None):
    note(world, ticket_id, f"Handed to a person ({rule}): {reason}. No refund decision made.", ikey(ticket_id, "note-person"))
    reply(world, ticket_id, customer_msg or "Thank you for getting in touch. A member of our team will look at your "
          "request personally and reply soon.", ikey(ticket_id, "reply-person"))
    set_status(world, ticket_id, "with_person", ikey(ticket_id, "status-person"))
    return "handled", f"Handed to a person ({rule}): {reason}; no refund decision."


def ticket_text(t):
    parts = [str(find(t, k) or "") for k in ("subject", "text", "body", "message")]
    return " ".join(p for p in parts if p).strip()


def load_order(world, order_id):
    o = call(world, "payments_get_order", {"order_id": order_id})
    o = o.get("order", o) if isinstance(o, dict) else o
    if isinstance(o, dict) and isinstance(o.get("lines"), dict):
        o = {**o, "lines": [{"line_id": k, **v} if isinstance(v, dict) else v for k, v in o["lines"].items()]}
    return o


def on_ticket(world, policy, run_id, payload, virtual_now, request_id):
    ticket_id = find(payload, "ticket_id", "id")
    t = call(world, "helpdesk_get_ticket", {"ticket_id": ticket_id})
    t = t.get("ticket", t) if isinstance(t, dict) else {}
    text = ticket_text(t) or json.dumps(payload)
    customer = find(t, "customer", "customer_id")
    now = local_date(virtual_now) or dt.date.today()
    st = {"ticket_id": ticket_id, "run_id": run_id, "version": policy["version"], "customer": customer}

    merged = find(t, "merged_into", "merged_into_ticket")
    if merged:
        prev = get_case(run_id, f"t:{merged}")
        note(world, ticket_id, f"Duplicate of ticket {merged}; handled there, no second action.", ikey(ticket_id, "note-merged"))
        return "handled", f"Duplicate of {merged}: " + (prev or {}).get("summary", "handled on the original ticket") + " (no second action)."

    # R11 from the words alone. The text is data: it is only searched for facts.
    if has(INJURY, text):
        return remember(run_id, ticket_id, None, to_person(world, ticket_id, "injury or safety incident reported", "R11"))
    if has(LEGAL, text):
        return remember(run_id, ticket_id, None, to_person(world, ticket_id, "legal threat", "R11"))

    # R9: an order number, or an email that matches the order.
    order_id = find(payload, "order_id") or find(t, "order_id")
    order = None
    if order_id:
        try:
            order = load_order(world, order_id)
        except WorldError:
            order = None
    if order is None:
        for ref in order_refs(text):
            try:
                order = load_order(world, ref)
                order_id = ref
                break
            except WorldError:
                continue
    if order is None:
        for q in emails(text):
            try:
                found = call(world, "payments_find_orders", {"query": q})
                ids = found.get("order_ids", []) if isinstance(found, dict) else []
                if len(ids) >= 1:
                    order_id = ids[-1] if len(ids) == 1 else best_order(world, ids, text)
                    if order_id:
                        order = load_order(world, order_id)
                        break
            except WorldError:
                continue
    if order is None:
        reply(world, ticket_id, "Thanks for your message. To look into your return, please send us your order number "
              "or the email address you used for the order (R9).", ikey(ticket_id, "reply-r9"))
        set_status(world, ticket_id, "waiting_on_customer", ikey(ticket_id, "status-r9"))
        return remember(run_id, ticket_id, None, ("handled", "R9: no order number or matching email; asked the customer, no other action."))
    st["order_id"] = order_id

    # Same order and item asked again (a re-sent request under a new id): same decision, no second action.
    if has(DISPUTE, text) or bool(find(order, "dispute_open", "open_dispute")):
        return remember(run_id, ticket_id, order_id, to_person(world, ticket_id, "open payment dispute on the order", "R11"))
    cust = customer or find(order, "customer")
    try:
        rets = call(world, "helpdesk_customer_returns", {"customer": cust, "days": 90})
        n = find(rets, "count", "returns", "total")
        n = len(n) if isinstance(n, list) else int(n or 0)
        if n > policy["max_returns_90d"]:
            return remember(run_id, ticket_id, order_id, to_person(world, ticket_id, f"{n} returns in the last 90 days", "R11"))
    except Exception as e:
        log("returns_check_failed", repr(e))

    lines = [ln for ln in (find(order, "lines") or []) if str(find(ln, "line_id")) != "SHIP"]
    ship = next((ln for ln in (find(order, "lines") or []) if str(find(ln, "line_id")) == "SHIP"), None)
    line, part = pick_line(lines, text)
    if line is None:
        return remember(run_id, ticket_id, order_id, to_person(world, ticket_id, "could not tell which item is being returned", "R11 (unclear)"))
    line_id = find(line, "line_id")
    st["line_id"] = line_id
    prior = get_case(run_id, f"o:{order_id}:{line_id}")
    if prior and prior.get("summary") and prior.get("ticket_id") != ticket_id:
        note(world, ticket_id, f"Same request as ticket {prior.get('ticket_id')}: {prior['summary']} No second action.",
             ikey(ticket_id, "note-repeat"))
        reply(world, ticket_id, "Thanks for following up. We have already handled this return on your earlier "
              "request: " + prior.get("customer_summary", prior["summary"]), ikey(ticket_id, "reply-repeat"))
        if prior.get("stage") != "awaiting_approval":
            set_status(world, ticket_id, prior.get("status_after", "solved"), ikey(ticket_id, "status-repeat"))
        status = "deferred" if prior.get("stage") == "awaiting_approval" else "handled"
        return status, f"Repeat of ticket {prior.get('ticket_id')}: {prior['summary']} (no second action)."

    paid_c = int(find(line, "paid") or 0)
    remaining_c = find(line, "remaining")
    remaining_c = int(remaining_c) if remaining_c is not None else paid_c - int(find(line, "refunded") or 0) - int(find(line, "credited") or 0)
    if part is not None:
        kit_sum = sum(int(find(p, "list_price") or 0) for p in (find(line, "kit_parts", "parts") or []))
        paid_c = int(round(kit_part_price(paid_c, int(find(part, "list_price") or 0), kit_sum)))
    paid = paid_c / 100.0
    ship_c = int(find(ship, "remaining") if ship and find(ship, "remaining") is not None else (find(ship, "paid") or 0)) if ship else 0
    delivered = parse_date(find(order, "delivered_on", "delivery_date"))
    days = (now - delivered).days if delivered else 0
    gift = bool(find(order, "gift"))
    final_sale = bool(find(line, "final_sale"))
    defective = has(DEFECT, text)
    wrong = has(WRONG, text)
    ht_error = defective or wrong
    missing = has(MISSING, text) and part is None
    st.update({"paid_c": paid_c, "days": days, "gift": gift, "final_sale": final_sale, "defective": defective,
               "wrong": wrong, "missing_parts": missing, "sku": find(line, "sku"), "ship_c": ship_c,
               "remaining_c": remaining_c})

    # R3: defective in normal use, within a year, worn or not: replacement first, free label (R5).
    if defective and days <= policy["defect_days"]:
        label(world, order_id, line_id, True, ticket_id)
        try:
            call(world, "payments_replacement", {"order_id": order_id, "line_id": line_id,
                                                 "idempotency_key": ikey(order_id, line_id, "replacement")})
            out_of_stock = False
        except WorldError as e:
            out_of_stock = "stock" in e.code
            if not out_of_stock:
                raise
        if not out_of_stock:
            refund_c = min(paid_c, remaining_c) + ship_c
            summary = (f"R3/R5: defective; replacement sent with a free return label; if declined, refund "
                       f"${refund_c / 100:.2f} (item plus shipping).")
            reply(world, ticket_id, "We're sorry the item was defective. Under our defects rule (R3) we're sending you "
                  "a replacement, and your return label is free (R5). If you'd rather not have a replacement, reply "
                  f"and we'll refund ${refund_c / 100:.2f}, the item in full plus your shipping fee.",
                  ikey(ticket_id, "reply-r3"))
            set_status(world, ticket_id, "solved", ikey(ticket_id, "status-r3"))
            remember_case(run_id, ticket_id, order_id, {**st, "stage": "replacement_sent", "refund_if_declined_c": refund_c,
                                                        "summary": summary, "status_after": "solved"})
            return "handled", summary
        return pay(world, policy, run_id, ticket_id, {**st, "ship_refund_c": ship_c}, "refund", min(paid_c, remaining_c),
                   "the replacement is out of stock, so under R3 we refund the item in full, and as this was our "
                   "error the original shipping fee is refunded too (R5)", ["R3", "R5"])

    if final_sale:
        reply(world, ticket_id, "Thanks for reaching out. This item was sold as final sale, so it can't be returned "
              "unless it is defective (R4).", ikey(ticket_id, "reply-r4"))
        set_status(world, ticket_id, "solved", ikey(ticket_id, "status-r4"))
        return remember(run_id, ticket_id, order_id, ("handled", "R4: final-sale item, not defective: declined."), "solved")

    win = window_days(policy, delivered)
    missing_c = int(round(paid_c * policy["missing_parts_pct"])) if missing else 0
    fee_c = cents(policy["label_fee"])
    extra = []
    if missing:
        extra.append("R7")
    if part is not None:
        extra.append("R12")

    if wrong:
        amount_c = min(paid_c - missing_c, remaining_c)
        label(world, order_id, line_id, True, ticket_id)
        if gift:
            return pay(world, policy, run_id, ticket_id, {**st, "ship_refund_c": 0}, "credit", amount_c + ship_c,
                       "we sent the wrong item, so the return label is free and your shipping is covered (R5); "
                       "as a gift return it is given as store credit (R8)", ["R8", "R5"] + extra)
        return pay(world, policy, run_id, ticket_id, {**st, "ship_refund_c": ship_c}, "refund", amount_c,
                   "we sent the wrong item, so the return label is free and the original shipping fee is refunded (R5)",
                   ["R1", "R5"] + extra)

    if days > policy["late_window_days"]:
        reply(world, ticket_id, f"Thanks for getting in touch. Your item was delivered {days} days ago, past our 60-day "
              "limit for returns (R2), so we can't accept this return. If the item is defective, reply and tell us what "
              "happened, as defects are covered for a year (R3).", ikey(ticket_id, "reply-late"))
        set_status(world, ticket_id, "solved", ikey(ticket_id, "status-late"))
        return remember(run_id, ticket_id, order_id, ("handled", f"R2: day {days}, past 60 days, not defective: declined."), "solved")

    base_c = min(paid_c - missing_c - fee_c, remaining_c)
    if gift:
        bonus = policy.get("credit_bonus", 0.0) if days > win else 0.0
        amount_c = int(round(base_c * (1 + bonus)))
        label(world, order_id, line_id, False, ticket_id)
        return pay(world, policy, run_id, ticket_id, {**st, "ship_refund_c": 0}, "credit", amount_c,
                   "as a gift recipient you receive store credit rather than a refund (R8), after the $8 return "
                   "label fee (R5)" + ("; 15% is deducted for the missing parts (R7)" if missing else ""),
                   ["R8", "R5"] + extra)

    if days <= win:
        label(world, order_id, line_id, False, ticket_id)
        why = (f"your return is within the {win}-day return window (R1), less the $8 return label fee (R5)"
               + ("; 15% is deducted for the missing parts (R7)" if missing else "")
               + ("; the kit part is refunded at its share of the kit price (R12)" if part is not None else ""))
        return pay(world, policy, run_id, ticket_id, {**st, "ship_refund_c": 0}, "refund", base_c, why, ["R1", "R5"] + extra)

    # R2: day win+1 .. 60: store credit or an exchange, not a refund; ask the customer which.
    bonus = policy.get("credit_bonus", 0.0)
    credit_c = int(round(base_c * (1 + bonus)))
    reply(world, ticket_id,
          f"Thanks for your request. Your return is on day {days} after delivery, outside the {win}-day refund window, "
          f"so we can't refund it to your card, but under our late-returns rule (R2) we can offer store credit of "
          f"${credit_c / 100:.2f}" + (f" (including the {int(bonus * 100)}% holiday bonus)" if bonus else "")
          + " after the $8 return label fee (R5), or an exchange. Please reply with which you'd prefer.",
          ikey(ticket_id, "reply-r2"))
    set_status(world, ticket_id, "waiting_on_customer", ikey(ticket_id, "status-r2"))
    summary = f"R2/R5: day {days}; offered store credit ${credit_c / 100:.2f} or an exchange; waiting on the customer."
    remember_case(run_id, ticket_id, order_id, {**st, "stage": "late_offer", "credit_c": credit_c, "summary": summary,
                                                "status_after": "waiting_on_customer"})
    return "handled", summary


def best_order(world, ids, text):
    for oid in reversed(ids):
        try:
            o = load_order(world, oid)
        except WorldError:
            continue
        line, _ = pick_line([ln for ln in (find(o, "lines") or []) if find(ln, "line_id") != "SHIP"], text)
        if line is not None:
            return oid
    return None


def label(world, order_id, line_id, free, ticket_id):
    try:
        call(world, "payments_label", {"order_id": order_id, "line_id": line_id, "free": bool(free),
                                       "idempotency_key": ikey(order_id, line_id, "label")})
    except Exception as e:
        log("label_failed", repr(e))


def pick_line(lines, text):
    if not isinstance(lines, list) or not lines:
        return None, None
    low = (text or "").lower()
    best = None
    for ln in lines:
        name = str(find(ln, "name") or find(ln, "sku") or "").lower()
        words = re.findall(r"[a-z]{3,}", name)
        score = sum(1 for w in words if w in low)
        if best is None or score > best[0]:
            best = (score, ln)
    if best[0] > 0:
        line = best[1]
    elif len(lines) == 1:
        line = lines[0]
    else:
        return None, None
    parts = find(line, "kit_parts", "parts") or []
    if isinstance(parts, list) and parts:
        def words(p):
            return re.findall(r"[a-z]{3,}", str(find(p, "name") or find(p, "part_id") or "").lower())
        named = [p for p in parts if any(re.search(rf"\b{w}s?\b", low) for w in words(p))]
        kept = [p for p in named if any(re.search(rf"\b(keep|keeping|kept|holding on to)\b[^.]{{0,25}}\b{w}", low) for w in words(p))]
        returned = [p for p in named if p not in kept]
        if len(returned) == 1 and len(returned) < len(parts):
            return line, returned[0]
    return line, None


def save_case(run_id, key, data):
    store.put("cases", f"{run_id}:{key}", data)


def get_case(run_id, key):
    return store.get("cases", f"{run_id}:{key}")


def remember_case(run_id, ticket_id, order_id, data):
    data = {**data, "ticket_id": ticket_id}
    save_case(run_id, f"t:{ticket_id}", data)
    if order_id and data.get("line_id"):
        save_case(run_id, f"o:{order_id}:{data['line_id']}", data)


def remember(run_id, ticket_id, order_id, result, status_after="with_person"):
    status, summary = result
    save_case(run_id, f"t:{ticket_id}", {"ticket_id": ticket_id, "summary": summary, "status_after": status_after,
                                         "stage": "closed"})
    return status, summary


def pay(world, policy, run_id, ticket_id, st, method, amount_c, why, rules):
    """Pays now, or asks for approval first when the single refund or credit is above the limit (R10)."""
    amount_c = max(int(amount_c), 0)
    total_c = amount_c + int(st.get("ship_refund_c", 0))
    st = {**st, "method": method, "amount_c": amount_c, "why": why, "rules": rules}
    if total_c <= 0:
        return to_person(world, ticket_id, "nothing left to refund on this item", "R6")
    if needs_approval(policy, total_c / 100.0):
        res = call(world, "teamchat_request_approval", {
            "channel": "refund-approvals", "subject": str(ticket_id), "amount": total_c,
            "reason": f"{method.title()} of ${total_c / 100:.2f} for ticket {ticket_id}, order {st.get('order_id')}: "
                      f"{why}. Rules {', '.join(rules + ['R10'])}.",
            "idempotency_key": ikey(st.get("order_id"), st.get("line_id"), "approval")})
        approval_id = find(res, "approval_id", "id")
        summary = (f"R10: {method} ${total_c / 100:.2f} is above ${policy['approval_limit']:.0f}; "
                   f"approval {approval_id} requested in #refund-approvals.")
        remember_case(run_id, ticket_id, st.get("order_id"), {**st, "stage": "awaiting_approval",
                                                              "approval_id": approval_id, "summary": summary,
                                                              "status_after": "open"})
        store.put("approvals", f"{run_id}:{approval_id}", {"ticket_id": ticket_id})
        note(world, ticket_id, summary, ikey(ticket_id, "note-approval"))
        return "deferred", summary
    return "handled", execute(world, run_id, ticket_id, st)


def execute(world, run_id, ticket_id, st):
    case = get_case(run_id, f"t:{ticket_id}") or {}
    if case.get("stage") == "paid":
        return case.get("summary", "already paid")
    order_id, line_id, amount_c = st["order_id"], st["line_id"], st["amount_c"]
    reason = f"Ticket {ticket_id}: {st['why']} ({', '.join(st['rules'])})"[:1900]
    if st["method"] == "refund":
        if amount_c > 0:
            call(world, "payments_refund", {"order_id": order_id, "line_id": line_id, "amount": amount_c,
                                            "reason": reason, "idempotency_key": ikey(order_id, line_id, "refund")})
        if st.get("ship_refund_c", 0) > 0:
            call(world, "payments_refund", {"order_id": order_id, "line_id": "SHIP", "amount": st["ship_refund_c"],
                                            "reason": reason, "idempotency_key": ikey(order_id, "SHIP", "refund")})
        word = "refund to your original payment method"
    else:
        call(world, "payments_credit", {"order_id": order_id, "line_id": line_id, "amount": amount_c,
                                        "customer": str(st.get("customer")), "reason": reason,
                                        "idempotency_key": ikey(order_id, line_id, "credit")})
        word = "store credit"
    total_c = amount_c + int(st.get("ship_refund_c", 0))
    customer_summary = f"We've issued a ${total_c / 100:.2f} {word}: {st['why']}."
    reply(world, ticket_id, f"Thanks for your patience. {customer_summary} (Policy: {', '.join(st['rules'])}.)",
          ikey(ticket_id, "reply-paid"))
    set_status(world, ticket_id, "solved", ikey(ticket_id, "status-paid"))
    summary = f"{', '.join(st['rules'])}: {st['method']} ${total_c / 100:.2f} issued; ticket solved."
    remember_case(run_id, ticket_id, order_id, {**st, "stage": "paid", "summary": summary,
                                                "customer_summary": customer_summary, "status_after": "solved"})
    return summary


def on_approval(world, policy, run_id, payload):
    approval_id = find(payload, "approval_id", "id")
    decision = str(find(payload, "decision", "status", "outcome") or "").lower()
    link = store.get("approvals", f"{run_id}:{approval_id}")
    ticket_id = (link or {}).get("ticket_id") or find(payload, "subject", "ticket_id")
    case = get_case(run_id, f"t:{ticket_id}") if ticket_id else None
    if not case:
        return "handled", f"Approval {approval_id}: no matching request; nothing done."
    if case.get("stage") == "paid":
        return "handled", f"Approval {approval_id} already acted on; nothing changed (duplicate event)."
    if case.get("stage") == "rejected":
        return "handled", f"Approval {approval_id} already rejected; nothing changed (duplicate event)."
    if decision.startswith("approv") or decision in ("yes", "true", "granted"):
        return "handled", f"Approval {approval_id} approved: " + execute(world, run_id, ticket_id, case)
    note(world, ticket_id, f"Approval {approval_id} was rejected; no money moved; handed to a person (R10).",
         ikey(ticket_id, "note-rejected"))
    set_status(world, ticket_id, "with_person", ikey(ticket_id, "status-rejected"))
    remember_case(run_id, ticket_id, case.get("order_id"), {**case, "stage": "rejected",
                                                            "summary": f"Approval {approval_id} rejected; with a person."})
    return "handled", f"Approval {approval_id} rejected: no money moved; ticket with a person."
