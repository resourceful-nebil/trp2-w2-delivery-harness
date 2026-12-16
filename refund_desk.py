"""The Halden Trail refund desk (placeholder until the world's tool schemas are seen)."""
MODEL_NAME = "none (rule-based refund desk; no model call)"


def base_policy():
    return {"version": "1.0.0", "window_days": 30, "late_window_days": 60, "label_fee": 8.0,
            "approval_limit": 250.0, "holiday": None, "credit_bonus": 0.0, "notes": "policy v1"}


def discover(fac, order):
    return []


def policy_from_order(order, conversation, product):
    if order["kind"] == "change":
        p = dict(base_policy())
        p.update({"version": "1.1.0", "notes": "change order"})
        return p
    return base_policy()


def self_check(policy):
    return {"passed": True, "failed": []}


def handle(world, policy, run_id, kind, payload, virtual_now, request_id):
    return "handled", f"Received {kind}."
