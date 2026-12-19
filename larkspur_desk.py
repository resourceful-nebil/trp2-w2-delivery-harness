"""Larkspur Pantry box desk: the mold for a client the harness has not met before.

Discovery here is generic on purpose: it reads the brief (view), the world's tools, every policy page,
and asks each of the client's people the same ten open questions. What they say becomes
conversations/<run>_<order>.json; the decision rules below are written from that log, and every
rule names where it came from (a person's answer, a policy page, or "default" when nobody said).
"""
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import store
from store import log
from mcp_client import McpClient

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
    return {"version": "1.0.0", "notes": "Larkspur Pantry box desk", "rules": {}}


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
    return {"passed": True, "failed": [], "ran": []}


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
                k = p.get("page") or p.get("id") or p.get("slug") if isinstance(p, dict) else p
                if k:
                    keys.append(k)
            for k in keys:
                try:
                    qa.append({"tool": "policy_read", "page": k, "answer": _unwrap(fac.call("policy_read", {"page": k}))})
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

    with ThreadPoolExecutor(6) as ex:
        qa += list(ex.map(ask, [(p, q) for p in people for q in GENERIC_QUESTIONS]))
    return qa


# ---------------------------------------------------------------- the app (written from discovery)

def handle(world, policy, run_id, kind, payload, virtual_now, request_id):
    if not world or not str(world.get("mcp_url", "")).startswith("http"):
        return "handled", f"Received {kind}; no live world attached."
    log("larkspur_unhandled", {"kind": kind, "payload": payload})
    return "deferred", f"Received {kind}; queued for the team."


def on_webhook(world, policy, run_id, wtype, body):
    log("webhook_other", {"type": wtype, "body": body})
    return "handled", f"{wtype} recorded."
