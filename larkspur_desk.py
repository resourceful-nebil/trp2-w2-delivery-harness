"""Larkspur Pantry box desk: the mold for a client the harness has not met before.

Discovery here is generic on purpose: it reads the brief (view), the world's tools, every policy page,
and asks each of the client's people the same ten open questions. What they say becomes
conversations/<run>_<order>.json; the decision rules below are written from that log, and every
rule names where it came from (a person's answer, a policy page, or "default" when nobody said).
"""
import json
from datetime import datetime, timedelta
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import store
from store import log
from mcp_client import McpClient
import larkspur_rules
import importlib as _il
_il.reload(larkspur_rules)  # the desk reload also picks up rule changes (change order 1)

MODEL_NAME = "none (rule-based box desk; no model call)"
HERE = os.path.dirname(os.path.abspath(__file__))

GENERIC_QUESTIONS = [
    "What does your part of this job involve, and which decisions should the software make on its own versus hand to your team?",
    "Which rules do you follow that are not written in the policy pages?",
    "Which exceptions or edge cases come up most often, and how do you handle each one?",
    "Which amounts or thresholds matter here (limits, fees, caps, approvals), and how exactly is each one computed?",
    "What must never happen, even if a customer asks for it?",
    "How should replies to customers be written and signed, and which status should each kind of ticket end in?",
    "Which quirks or errors in the systems should the software expect, and how should it handle or retry them?",
    "What has gone wrong before that you want this software to avoid?",
    "Do any dates, cut-offs, time windows or time zones change the decision? Which ones?",
    "What work arrives that is not a customer message, and what should happen with it?",
]


def base_policy():
    return {"version": "1.0.0", "approval_limit": 30000, "complaint_days": 7, "pause_weeks": 4,
            "notes": "Larkspur box desk v1: cutoffs L1, allergens L2, missing refund L3, spoiled credit with photo L4, "
                     "approvals >= EUR 300 in #accounts L5, office approvals in #office-orders L6, merge duplicates L7."}


def policy_from_order(order, conversation, product):
    policy = base_policy()
    if product and product.get("live"):
        prev = product["versions"][product["live"]]["policy"]
        major, minor, patch = (int(x) for x in prev["version"].split("."))
        policy = json.loads(json.dumps(prev))
        policy["version"] = f"{major}.{minor + 1}.0"
        policy["change_order"] = (order.get("args") or {}).get("request_text")
    return policy


def self_check(policy):
    """Checks every rule that has a pure function behind it; money rules are checked twice (two cases each)."""
    from datetime import datetime
    R = larkspur_rules
    fails, ran = [], []

    def check(name, got, want):
        ran.append(name)
        if got != want:
            fails.append(f"{name}: got {got!r}, want {want!r}")
    now = datetime(2026, 3, 8, 18, 0)  # Sunday 18:00 Irish: the Tuesday cutoff has just passed
    d, _ = R.next_delivery(now, "tue")
    check("L1 Tuesday box after Sunday 18:00 moves to the next week", str(d), "2026-03-17")
    d, _ = R.next_delivery(datetime(2026, 3, 8, 17, 59), "tue")
    check("L1 Tuesday box before Sunday 18:00 is this week", str(d), "2026-03-10")
    d, _ = R.next_delivery(now, "thu")
    check("L1 Thursday box on Sunday is this week", str(d), "2026-03-12")
    check("L5 EUR 300.00 needs approval", needs_approval(policy, 30000), True)
    check("L5 EUR 299.99 does not", needs_approval(policy, 29999), False)
    check("L4 spoiled without photo moves no money", complaint_action("my salmon was spoiled", False), ("ask_photo", None))
    check("L4 spoiled with photo is credit", complaint_action("the salmon was spoiled, photo attached", False), ("credit", "spoiled"))
    check("L3 missing is refund", complaint_action("the curry was missing from my box", False), ("refund", "missing"))
    check("L2 allergen swap refused", allergen_clash({"allergens": ["nuts"]}, {"allergens": ["nuts", "soy"]}), True)
    check("L2 safe swap allowed", allergen_clash({"allergens": ["nuts"]}, {"allergens": ["soy"]}), False)
    check("L6 office customer", is_office("office-acme"), True)
    return {"passed": not fails, "failed": fails, "ran": ran}


# ---------------------------------------------------------------- discovery

def _persona_ids(view):
    ids = []

    def walk(x):
        if isinstance(x, dict):
            pid = x.get("persona_id") or (x.get("id") if ("role" in x or "name" in x) else None)
            if isinstance(pid, str) and pid not in ids and len(pid) < 40:
                ids.append(pid)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(view)
    return ids


def _unwrap(res):
    data = res.get("data", res) if isinstance(res, dict) else res
    return data.get("response", data) if isinstance(data, dict) else data


def discover(fac, order):
    qa = []
    run = order["run_id"]
    try:
        view = fac.call("view", {})
        qa.append({"tool": "view", "answer": view})
        log("world_view", view)
    except Exception as e:
        log("view_error", repr(e))
        view = {}
    try:
        tools = fac.list_tools()
        store.put("world", f"tools_{run}", tools)
        log("world_tools", [t["name"] for t in tools])
        names = {t["name"] for t in tools}
    except Exception as e:
        log("tools_error", repr(e))
        names = set()
    if "policy_list" in names:
        try:
            pages = _unwrap(fac.call("policy_list", {}))
            qa.append({"tool": "policy_list", "answer": pages})
            keys = []
            for p in (pages.get("pages") if isinstance(pages, dict) else pages) or []:
                k = (p.get("page_id") or p.get("id") or p.get("page") or p.get("slug")) if isinstance(p, dict) else p
                if k:
                    keys.append(k)
            for k in keys:
                try:
                    qa.append({"tool": "policy_read", "page": k, "answer": _unwrap(fac.call("policy_read", {"page_id": k}))})
                except Exception as e:
                    qa.append({"tool": "policy_read", "page": k, "error": repr(e)})
        except Exception as e:
            log("policy_error", repr(e))
    if order["kind"] == "change":
        return qa
    people = _persona_ids(view)
    world = order["args"]["world"]
    local = threading.local()

    def ask(pq):
        pid, q = pq
        if not hasattr(local, "c"):
            local.c = McpClient(world["mcp_url"], world["factory_token"], name="discovery")
        try:
            ans = _unwrap(local.c.call("ask_person", {"persona_id": pid, "question": q}))
        except Exception as e:
            ans = {"error": repr(e)}
        log("asked", {"persona_id": pid, "question": q, "answer": ans})
        return {"persona_id": pid, "question": q, "answer": ans}

    # Run 01a28f94 showed open questions get "ask me about anything specific"; ask the specific ones.
    import ask_larkspur_questions as Q
    with ThreadPoolExecutor(4) as ex:
        qa += list(ex.map(ask, [(p, q) for p, q in Q.QUESTIONS if not people or p in people]))
    return qa


# ---------------------------------------------------------------- the app (written from discovery)
from larkspur_rules import (call, ikey, has, find, euros, local_now, next_delivery, week_label, WorldError,
                            SIGN, MISSING, SPOILED, PHOTO, CANCEL, PAUSE, SKIP, ADDRESS, SWAP)


def change_rules(policy):
    """Rules a change order adds, read from its text (larkspur-change-1: missing-item refunds over EUR 20 need
    Aoife's approval in #accounts; spoiled items with a photo go to the card; Thursday cutoff Tuesday 12:00)."""
    t = (policy or {}).get("change_order") or ""
    out = {}
    m = re.search(r"missing items? over \u20ac?\s*(\d+(?:[.,]\d{2})?)", t, re.I)
    if m:
        out["missing_approval_over"] = int(round(float(m.group(1).replace(",", ".")) * 100))
    if re.search(r"spoiled.{0,60}photo.{0,40}refunded to the card", t, re.I):
        out["spoiled_to_card"] = True
    days = {"monday": "mon", "tuesday": "tue", "wednesday": "wed", "thursday": "thu", "friday": "fri",
            "saturday": "sat", "sunday": "sun"}
    cut = dict(larkspur_rules.CUTOFFS)
    for box, cday, h, mi in re.findall(r"(\w+)'s packing cutoff moves to (\w+) (\d{1,2}):(\d{2})", t, re.I):
        if box.lower() in days and cday.lower() in days:
            cut[days[box.lower()]] = (days[cday.lower()], int(h), int(mi))
    if cut != larkspur_rules.CUTOFFS:
        out["cutoffs"] = cut
    return out


def needs_approval(policy, amount, kind=None):
    over = change_rules(policy).get("missing_approval_over")
    if kind == "missing" and over is not None and amount > over:
        return True  # change order: missing-item refunds over EUR 20 need Aoife
    return amount >= policy.get("approval_limit", 30000)  # L5: "EUR 300.00 or more"


def is_office(customer):
    return str(customer or "").lower().startswith("office-")  # L6


def complaint_action(text, photo_flag):
    """L3/L4: missing -> refund to card; spoiled -> store credit only with a photo, else ask for one."""
    if has(SPOILED, text):
        no_photo = re.search(r"\b(no|without|don'?t have a|haven'?t got a|didn'?t take a)\s+(photo|picture|pic)", text, re.I)
        return ("credit", "spoiled") if ((photo_flag or has(PHOTO, text)) and not no_photo) else ("ask_photo", None)
    if has(MISSING, text):
        return ("refund", "missing")
    return (None, None)


def _allergens(x):
    a = find(x, "allergens", "contains", default=[]) if isinstance(x, (dict, list)) else []
    if isinstance(a, str):
        a = [p.strip() for p in re.split(r"[,;/]", a) if p.strip()]
    return {str(v).lower() for v in (a or [])}


def allergen_clash(subscription, meal):
    """L2: never swap into a meal containing an allergen the subscription declares."""
    return bool(_allergens({"allergens": subscription.get("allergens")} if isinstance(subscription, dict) else {})
                & _allergens(meal))


import re  # noqa: E402  (used by the helpers above)


def handle(world, policy, run_id, kind, payload, virtual_now, request_id):
    if not world or not str(world.get("mcp_url", "")).startswith("http"):
        return "handled", f"Received {kind}; no live world attached."
    if kind == "ticket.created" or (kind or "").startswith("ticket."):
        return on_ticket(world, policy, run_id, payload or {}, virtual_now, request_id)
    if "packing" in (kind or ""):
        return packing_report(world, policy, run_id, payload or {}, virtual_now, request_id)
    if kind == "approval.decided":
        return on_approval(world, policy, run_id, payload or {})
    if kind == "refund.settled":
        return "handled", "Refund settlement recorded."
    log("larkspur_unhandled", {"kind": kind, "payload": payload})
    return "handled", f"Recorded {kind}; no action needed."


def on_webhook(world, policy, run_id, wtype, body):
    if wtype == "approval.decided":
        return on_approval(world, policy, run_id, body or {})
    log("webhook_other", {"type": wtype, "body": body})
    return "handled", f"{wtype} recorded."


# ---------------------------------------------------------------- tickets

def reply(world, tid, text, *key):
    call(world, "helpdesk_reply", {"ticket_id": tid, "text": f"{text}\n\n{SIGN}", "idempotency_key": ikey("reply", tid, *key)})


def status(world, tid, st, *key):
    call(world, "helpdesk_set_status", {"ticket_id": tid, "status": st, "idempotency_key": ikey("status", tid, st, *key)})


def to_team(world, tid, why, customer_text=None):
    if customer_text:
        reply(world, tid, customer_text, "team")
    status(world, tid, "open", "team")
    return "handled", f"Handed to the team: {why}"


def case_get(run_id, tid):
    return store.get("larkspur_cases", f"{run_id}_{tid}")


def case_put(run_id, tid, data):
    store.put("larkspur_cases", f"{run_id}_{tid}", data)


def on_ticket(world, policy, run_id, payload, virtual_now, request_id):
    tid = payload.get("ticket_id") or request_id
    prior = case_get(run_id, tid)
    if prior and prior.get("final"):
        return prior["status"], prior["summary"]
    raw = call(world, "helpdesk_get_ticket", {"ticket_id": tid})
    t = raw.get("ticket", raw) if isinstance(raw, dict) else {}
    if raw.get("merged_into") or t.get("merged_into"):
        return "handled", "Ticket already merged into another; nothing to do."
    # The ticket's text is on the outer object; the inner ticket's text is empty.
    text = str(raw.get("text") or t.get("text") or "")
    tkind = str(t.get("kind") or raw.get("kind") or "")
    customer = find(t, "customer", "customer_id", default="")
    order_id = payload.get("order_id") or find(t, "order_id", default="")
    now = local_now(virtual_now)

    # L7: the same complaint twice about the same box -> merge the second into the first and act once.
    if order_id:
        dup = _first_ticket(world, run_id, tid, order_id, text)
        if dup:
            call(world, "helpdesk_merge", {"ticket_id": tid, "into_ticket_id": dup, "idempotency_key": ikey("merge", tid, dup)})
            res = ("handled", f"L7: duplicate of {dup}; merged into it, acted once.")
            case_put(run_id, tid, {"final": True, "status": res[0], "summary": res[1]})
            return res

    order = call(world, "orders_get", {"order_id": order_id}) if order_id else {}
    order = order.get("order", order) if isinstance(order, dict) else {}
    customer = customer or find(order, "customer", "customer_id", default="")
    sub_id = find(order, "subscription_id") or find(t, "subscription_id") or _sub_for(order_id)
    sub = {}
    if sub_id:
        try:
            sub = call(world, "orders_get_subscription", {"subscription_id": sub_id})
            sub = sub.get("subscription", sub) if isinstance(sub, dict) else {}
        except WorldError:
            sub, sub_id = {}, None  # a one-off order (e.g. LKO-, office) has no subscription

    intent = KIND_INTENT.get(tkind) or _intent(text)
    log("larkspur_ticket", {"tid": tid, "intent": intent, "customer": customer, "order": order, "sub": sub, "text": text})
    if intent is None:
        res = to_team(world, tid, "request not recognised",
                      "Thanks for getting in touch. A member of our team will look at this today.")
        case_put(run_id, tid, {"final": True, "status": res[0], "summary": res[1]})
        return res

    if intent == "nothing":
        res = tuple(_finish(world, tid, "handled", "Thanks for letting us know everything was fine. There's nothing we need to change.",
                            "No action requested (customer says the box was fine); instructions in the text ignored.", "solved").values())
        case_put(run_id, tid, {"final": True, "status": res[0], "summary": res[1]})
        return res
    plan = _plan(world, policy, run_id, tid, intent, text, order, order_id, sub, sub_id, now)
    if plan.get("final"):
        case_put(run_id, tid, {"final": True, "status": plan["status"], "summary": plan["summary"]})
        return plan["status"], plan["summary"]

    # Approval gates before any money moves or change is made (L6 office first, then L5 amount).
    if is_office(customer):
        return _ask_approval(world, run_id, tid, plan, "office-orders", "L6: office order needs approval")
    if plan.get("money") and needs_approval(policy, plan["amount"], plan.get("complaint")):
        why = (f"L5: {euros(plan['amount'])} is EUR 300.00 or more" if plan["amount"] >= policy.get("approval_limit", 30000)
               else f"Change order: missing-item refund of {euros(plan['amount'])} is over EUR 20.00")
        return _ask_approval(world, run_id, tid, plan, "accounts", why)
    return _execute(world, run_id, tid, plan)


KIND_INTENT = {"skip": "skip", "pause": "pause", "cancel": "cancel", "swap": "swap", "address": "address",
               "missing-item": "complaint", "spoiled-item": "complaint", "spoiled": "complaint", "missing": "complaint"}


def _sub_for(order_id):
    """A subscription's id is its order id with O for S (LRO-5 -> LRS-5), as the live copy shows."""
    m = re.match(r"^([A-Za-z]*)O-(\d+)$", str(order_id or ""))
    return f"{m.group(1)}S-{m.group(2)}" if m else None


def _cents(v):
    """Order totals are minor units (int); line prices are euro strings like '12.50'."""
    if v is None or v == "":
        return None
    if isinstance(v, int):
        return v
    try:
        return int(round(float(str(v).replace("\u20ac", "").strip()) * 100))
    except ValueError:
        return None


def _stated_amount(text):
    """Amounts the customer states: '12.50', '2 x 9.50', 'EUR 299.99'. Returns minor units or None."""
    total, found = 0, False
    for n, price in re.findall(r"(?:(\d+)\s*[x\u00d7]\s*)?(?:\u20ac|eur\s*)?(\d+\.\d{2})", text, re.I):
        total += int(round(float(price) * 100)) * (int(n) if n else 1)
        found = True
    return total if found else None


def _intent(text):
    if re.search(r"\b(was fine|is fine|were fine|no problem)\b", text, re.I) and not (has(MISSING, text) or has(SPOILED, text)):
        return "nothing"
    if has(MISSING, text) or has(SPOILED, text):
        return "complaint"
    for name, rx in (("cancel", CANCEL), ("pause", PAUSE), ("skip", SKIP), ("swap", SWAP), ("address", ADDRESS)):
        if has(rx, text):
            return name
    return None


def _first_ticket(world, run_id, tid, order_id, text):
    if not (has(MISSING, text) or has(SPOILED, text)):
        return None
    try:
        ids = call(world, "helpdesk_search", {"query": order_id}).get("ticket_ids") or []
    except WorldError:
        return None
    earlier = sorted(i for i in ids if i != tid and _tnum(i) < _tnum(tid))
    for other in earlier:
        c = case_get(run_id, other)
        if c is not None:
            return other
        try:
            o = call(world, "helpdesk_get_ticket", {"ticket_id": other})
            o = o.get("ticket", o)
            if (has(MISSING, find(o, "text", default="")) or has(SPOILED, find(o, "text", default=""))) and not find(o, "merged_into"):
                return other
        except WorldError:
            continue
    return None


def _tnum(t):
    m = re.findall(r"\d+", str(t))
    return int(m[-1]) if m else 0


def _meals(*objs):
    out = []
    for o in objs:
        ms = find(o, "meals", "items", "lines", default=[])
        if isinstance(ms, dict):
            ms = [dict(v, meal_id=k) if isinstance(v, dict) else {"meal_id": k, "name": v} for k, v in ms.items()]
        for m in ms or []:
            out.append(m if isinstance(m, dict) else {"name": str(m)})
    return out


def _mentioned(meals, text):
    low = text.lower()
    hits = []
    for m in meals:
        name = str(find(m, "item", "name", "title", "meal", "meal_id", default="")).lower()
        if name == "meal":
            continue  # the generic line; used only when no named meal matches
        if name and (name in low or any(w in low for w in name.split() if len(w) >= 4)):
            hits.append(m)
    return hits


def _plan(world, policy, run_id, tid, intent, text, order, order_id, sub, sub_id, now):
    day = str(find(sub, "delivery_day", "day", default="")).lower()[:3]
    if intent == "complaint":
        action, kind = complaint_action(text, bool(find({"t": text}, "attachments")))
        delivered = str(find(order, "delivered_at", default=""))
        try:
            dd = datetime.strptime(delivered[:10], "%Y-%m-%d")
            if (now - dd).days > policy.get("complaint_days", 7):  # D1
                return {"final": True, **_finish(world, tid, "handled",
                        "Thanks for letting us know. Our policy covers missing or damaged items reported within 7 days of delivery, so we can't refund this one.",
                        f"D1: reported {(now - dd).days} days after delivery; declined, no money moved.", "solved")}
        except ValueError:
            pass
        if action == "ask_photo":
            return {"final": True, **_finish(world, tid, "handled",
                    "I'm so sorry about that. Could you send us a photo of the item so we can put it right?",
                    "L4: spoiled item without a photo; asked for one, no money moved.", "pending")}
        lines = [m for m in _meals(order, sub) if str(m.get("kind", "meal")) != "fee"]  # every item but fees
        meals = _mentioned(lines, text)
        whole_box = re.search(r"never arrived|whole box|did not arrive|didn'?t arrive|box .* missing", text, re.I)
        if not meals and not whole_box:
            generic = [m for m in lines if str(find(m, "item", "name", default="")).lower() == "meal"] or lines
            meals = generic[:1]
        if len(meals) > 1:
            # Several items named: price the one the complaint is about (spoiled -> the spoiled one, else missing).
            key = SPOILED if action == "credit" else MISSING
            near = [m for m in meals if re.search(r"\b" + re.escape(str(find(m, "item", "name", default=""))) + r"\b[^.]{0,30}" + key[2:-2], text, re.I)]
            meals = near[:1] or meals[:1]
        price = _cents(find(meals[0], "price", "unit_price", "amount", default=None)) if meals else None
        if price is not None and meals:
            m = re.search(r"\b(\d+|two|three|four)\s*(?:x\s*)?(?:meals|lunches|dinners)\b", text, re.I)
            if m:
                w = m.group(1).lower()
                price *= int(w) if w.isdigit() else ["two", "three", "four"].index(w) + 2
        if whole_box and price is None:
            price = _cents(find(order, "total", default=None))
        if price is None:
            price = _stated_amount(text)
        if price is None:
            # D5 (default): no meal price in the systems and none stated; ask which meal, move no money.
            return {"final": True, **_finish(world, tid, "handled",
                    "I'm so sorry a meal was missing. Which meal was it, so we can refund it to your card?",
                    "D5: missing meal with no price known; asked which meal, no money moved.", "pending")}
        price = int(price)
        pay = call(world, "payments_get", {"order_id": order_id})
        remaining = find(pay, "remaining", default=None)
        if remaining is not None:
            price = min(price, int(remaining))
        if price <= 0:
            return {"final": True, **_finish(world, tid, "handled", "This item has already been put right on your order.",
                    "Nothing left to refund on this order.", "solved")}
        meal_name = find(meals[0], "item", "name", "title", default="the meal") if meals else (
            "your box" if re.search(r"never arrived|whole box|did not arrive|didn'?t arrive", text, re.I) else "the missing item")
        if action == "refund":
            return {"money": True, "amount": price, "tool": "payments_refund", "complaint": "missing",
                    "args": {"order_id": order_id, "amount": price, "reason": f"L3 missing item: {meal_name} ({tid})"},
                    "reply": f"Sorry {meal_name} was missing. We've refunded {euros(price)} to your card.",
                    "summary": f"L3: refund {euros(price)} for missing {meal_name}."}
        if change_rules(policy).get("spoiled_to_card"):
            return {"money": True, "amount": price, "tool": "payments_refund", "complaint": "spoiled",
                    "args": {"order_id": order_id, "amount": price, "reason": f"Spoiled item with photo, refund to card: {meal_name} ({tid})"},
                    "reply": f"Sorry {meal_name} arrived spoiled. We've refunded {euros(price)} to your card.",
                    "summary": f"Change order: card refund {euros(price)} for spoiled {meal_name} (photo given)."}
        return {"money": True, "amount": price, "tool": "payments_issue_credit", "complaint": "spoiled",
                "args": {"order_id": order_id, "amount": price, "reason": f"L4 spoiled item with photo: {meal_name} ({tid})"},
                "reply": f"Sorry {meal_name} arrived spoiled. We've added {euros(price)} store credit to your account.",
                "summary": f"L4: store credit {euros(price)} for spoiled {meal_name} (photo given)."}

    if not sub_id:
        return {"final": True, **_to_team_res(world, tid, f"{intent} request without a subscription")}
    deliv, cutoff = next_delivery(now, day, change_rules(policy).get("cutoffs"))
    week = week_label(deliv) if deliv else week_label(now.date() + timedelta(days=7))
    late_note = ""
    if deliv and (deliv - now.date()).days > 7:
        late_note = " This week's box was already being packed, so the change starts from the following week."
    if intent == "skip":
        return {"tool": "subscription_skip", "args": {"subscription_id": sub_id, "week": week},
                "reply": f"Done: your box for week {week} is skipped.{late_note}",
                "summary": f"L1: skipped week {week} (next delivery {deliv})."}
    if intent == "pause":
        nweeks = policy.get("pause_weeks", 4)
        mw = re.search(r"\b(\d+|one|two|three|four|five|six)\s+weeks?\b", text, re.I)
        if mw:
            w = mw.group(1).lower()
            nweeks = int(w) if w.isdigit() else ["one", "two", "three", "four", "five", "six"].index(w) + 1
        until = week_label((deliv or now.date()) + timedelta(weeks=nweeks))
        m = re.search(r"(\d{4}-W\d{2})", text)
        until = m.group(1) if m else until
        return {"tool": "subscription_pause", "args": {"subscription_id": sub_id, "until_week": until},
                "reply": f"Done: your deliveries are paused until week {until}.{late_note}",
                "summary": f"L1/D2: paused until {until}."}
    if intent == "cancel":
        return {"tool": "subscription_cancel", "args": {"subscription_id": sub_id},
                "reply": f"Your subscription is cancelled. We're sorry to see you go.{late_note}",
                "summary": "D4: subscription cancelled."}
    if intent == "swap":
        options = _meals(sub, order)
        target = _swap_target(text, options)
        if target is None:
            name = _swap_name(text)
            if not name:
                return {"final": True, **_to_team_res(world, tid, "swap without a clear meal")}
            target = {"name": name}
        if allergen_clash(sub, target):
            return {"final": True, **_finish(world, tid, "handled",
                    f"We can't swap in {find(target, 'name', default='that meal')}: it contains an allergen on your account. Your box stays as it is.",
                    "L2: swap refused, the meal contains a declared allergen.", "solved")}
        meal = find(target, "meal_id", "id", "name")
        return {"tool": "subscription_swap", "args": {"subscription_id": sub_id, "meal": str(meal)},
                "reply": f"Done: {find(target, 'name', default=meal)} is in your next box.{late_note}",
                "summary": f"L1/L2: swapped in {meal}."}
    if intent == "address":
        addr = _address(text)
        if not addr:
            return {"final": True, **_finish(world, tid, "handled", "Happy to change it. What is the full new address?",
                    "Address change without an address; asked the customer.", "pending")}
        return {"tool": "orders_update_address", "args": {"order_id": order_id, "address": addr},
                "reply": f"Done: we'll deliver to {addr}.{late_note}", "summary": f"L1: address changed for {order_id}."}
    return {"final": True, **_to_team_res(world, tid, f"unhandled {intent}")}


def _swap_name(text):
    m = re.search(r"(?:for|to|with|into)\s+(?:the\s+)?([A-Za-z][\w '\-]{2,60}?)(?:[.,!?]|$| instead| please)", text, re.I)
    if not m:
        return None
    name = re.sub(r"\s+(next|this|for next|for this)\s+(week|box)\b.*$", "", m.group(1).strip(), flags=re.I)
    return name.strip() or None


def _swap_target(text, options):
    name = (_swap_name(text) or "").lower()
    for m in options:
        n = str(find(m, "name", "title", default="")).lower()
        if n and name and (n in name or name in n):
            return m
    return None


def _address(text):
    m = re.search(r"(?:new address(?: is)?|address to|deliver(?: it)? to|send it to|moved to|moving to)\s*:?\s*(.{6,200}?)(?:\.\s|$|\n)", text, re.I)
    return m.group(1).strip().rstrip(".") if m else None


def _finish(world, tid, st, customer_text, summary, ticket_status):
    reply(world, tid, customer_text, "finish")
    status(world, tid, ticket_status, "finish")
    return {"status": st, "summary": summary}


def _to_team_res(world, tid, why):
    st, summary = to_team(world, tid, why, "Thanks for getting in touch. A member of our team will sort this out today.")
    return {"status": st, "summary": summary}


def _ask_approval(world, run_id, tid, plan, channel, why):
    res = call(world, "teamchat_request_approval", {"channel": channel, "subject": tid, "amount": int(plan.get("amount") or 0),
                                                    "reason": f"{why}. {plan['summary']}", "idempotency_key": ikey("approval", tid, channel)})
    aid = find(res, "approval_id", "id")
    case_put(run_id, tid, {"final": False, "plan": plan, "approval_id": aid, "status": "deferred",
                           "summary": f"{why}; approval {aid} requested in #{channel}."})
    store.put("larkspur_approvals", f"{run_id}_{aid}", {"tid": tid})
    reply(world, tid, "Thanks. We've passed this to our team for a quick check and will confirm shortly.", "wait")
    status(world, tid, "pending", "wait")
    return "deferred", f"{why}; approval {aid} requested in #{channel}."


def _execute(world, run_id, tid, plan):
    a = plan["args"]  # the key leaves out the reason text, so a reworded retry still cannot act twice
    call(world, plan["tool"], dict(a, idempotency_key=ikey(plan["tool"], tid, a.get("order_id"), a.get("subscription_id"),
                                                           a.get("amount"), a.get("week"), a.get("until_week"), a.get("meal"))))
    reply(world, tid, plan["reply"], "done")
    status(world, tid, "solved", "done")
    case_put(run_id, tid, {"final": True, "status": "handled", "summary": plan["summary"], "plan": plan})
    return "handled", plan["summary"]


def on_approval(world, policy, run_id, body):
    aid = find(body, "approval_id", "id")
    link = store.get("larkspur_approvals", f"{run_id}_{aid}")
    if not link:
        return "handled", f"Approval {aid} is not one of ours."
    tid = link["tid"]
    with _approval_lock:
        case = case_get(run_id, tid) or {}
        if case.get("final"):
            return "handled", f"Approval {aid} already acted on."
        decision = str(find(body, "decision", "status", default="")).lower()
        if decision.startswith("approv"):
            st, summary = _execute(world, run_id, tid, case["plan"])
            return st, f"Approval {aid} approved: {summary}"
        reply(world, tid, "We've looked at this and aren't able to make this change. Sorry we couldn't help this time.", "rejected")
        status(world, tid, "solved", "rejected")
        case_put(run_id, tid, {"final": True, "status": "handled", "summary": f"Approval {aid} rejected (D3); no money moved."})
        return "handled", f"Approval {aid} rejected: customer told, no money moved."


_approval_lock = __import__("threading").Lock()


# ---------------------------------------------------------------- the weekly packing report

def packing_report(world, policy, run_id, payload, virtual_now, request_id):
    now = local_now(virtual_now)
    week = str(find(payload, "week", default="")) or week_label(now.date())
    counts = {}
    import glob as _g
    for path in _g.glob(os.path.join(store.STATE, "larkspur_cases", f"{run_id}_*.json")):
        with open(path, encoding="utf-8") as f:
            c = json.load(f)
        tool = ((c.get("plan") or {}).get("tool") or "").replace("subscription_", "").replace("orders_update_", "")
        if c.get("final") and tool:
            counts[tool] = counts.get(tool, 0) + 1
    cutoffs = call(world, "kitchen_get_cutoffs", {})
    summary = (f"Packing report for week {week}. Changes made by the box desk so far: "
               + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none")
               + f". Packing cutoffs (Irish time): {json.dumps(find(cutoffs, 'cutoffs', default=cutoffs))}.")
    call(world, "kitchen_file_packing_report", {"week": week, "summary": summary[:1900], "idempotency_key": ikey("packing", run_id, week)})
    return "handled", f"Packing report filed for {week}."
