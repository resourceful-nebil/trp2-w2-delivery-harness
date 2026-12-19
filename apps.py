"""Which app (mold) serves which client.

Each app module has the same face: MODEL_NAME, discover(fac, order), policy_from_order(order, conversation,
product), self_check(policy), base_policy(), handle(...), on_webhook(...). The factory never names a
client; it asks this registry, and stores the app's name on the product so deliveries and webhooks
reach the same module after a restart.
"""
import importlib
import json

APPS = {
    "halden": "refund_desk",
    "larkspur": "larkspur_desk",
}
DEFAULT = "larkspur_desk"  # an unknown client gets the generic box desk mold


def name_for_order(order):
    args = order.get("args") or {}
    text = json.dumps([order.get("order_id"), order.get("product_id")]
                      + [args.get(k) for k in ("order_id", "product_id", "request_text", "client", "title")]).lower()
    world_url = str((args.get("world") or {}).get("mcp_url", "")).lower()
    for key, mod in APPS.items():
        if key in text or key in world_url:
            return mod
    return DEFAULT


def get(name):
    return importlib.import_module(name or DEFAULT)
