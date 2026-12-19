"""Orders, builds, releases and the traffic channel.

Keys are always (run_id, order_id) or (run_id, request_id): every Halden Trail
run reuses order_id "halden-order-1", so an order key without the run would make
run 2 think its order was already done.
"""
import json
import os
import re
import subprocess
import threading
import time
import traceback

import store
from store import log
from mcp_client import McpClient
import refund_desk
import apps

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_NAME = refund_desk.MODEL_NAME
_locks = {}
_locks_guard = threading.Lock()


def lock_for(key):
    with _locks_guard:
        if key not in _locks:
            _locks[key] = threading.Lock()
        return _locks[key]


def git_sha():
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=HERE, text=True).strip()
    except Exception:
        return "0" * 40


def repo_url():
    from harness import REPO_URL  # late import: harness imports us
    return REPO_URL


# ---------------------------------------------------------------- orders

def submit_order(run_id, args):
    order_id = args.get("order_id")
    key = f"{run_id}:{order_id}"
    with lock_for("order:" + key):
        existing = store.get("orders", key)
        if existing:
            return existing["reply"]
        kind = args.get("kind", "new_product")
        if kind == "change":
            product_id = args.get("product_id")
        else:
            product_id = args.get("product_id") or "refund-desk"
        reply = {"accepted": True, "product_id": product_id,
                 "message": f"Order {order_id} accepted ({kind}); building in the background."}
        order = {"run_id": run_id, "order_id": order_id, "kind": kind, "product_id": product_id,
                 "args": args, "state": "queued", "stage": "queued", "note": "", "release": None,
                 "reply": reply, "created": time.time()}
        store.put("orders", key, order)
        if kind != "change":
            _product_runs[product_id] = run_id
    threading.Thread(target=_build, args=(key,), daemon=True).start()
    return reply


def order_status(run_id, args):
    order = store.get("orders", f"{run_id}:{args.get('order_id')}") or _find_order(args.get("order_id"))
    if not order:
        return {"state": "failed", "stage": "unknown", "note": "no such order"}
    out = {"state": order["state"], "stage": order["stage"], "note": order["note"] or ""}
    if order.get("release") and RELEASE_SHAPE:
        out["release"] = {k: order["release"][k] for k in RELEASE_SHAPE if k in order["release"]}
    return out


RELEASE_SHAPE = ()  # being narrowed with the contract check


def _find_order(order_id):
    """order_status carries only order_id: the newest order with that id."""
    d = os.path.join(store.STATE, "orders")
    best = None
    if os.path.isdir(d):
        for name in os.listdir(d):
            if not name.endswith(".json"):
                continue
            with open(os.path.join(d, name), encoding="utf-8") as f:
                o = json.load(f)
            if o.get("order_id") == order_id and (best is None or o["created"] > best["created"]):
                best = o
    return best


_product_runs = {}


def run_for_product(product_id):
    """deliver carries no run_id: the run whose order most recently made this product."""
    if not product_id:
        return None
    if product_id in _product_runs:
        return _product_runs[product_id]
    d = os.path.join(store.STATE, "orders")
    best = None
    if os.path.isdir(d):
        for name in os.listdir(d):
            with open(os.path.join(d, name), encoding="utf-8") as f:
                o = json.load(f)
            if o.get("product_id") == product_id and o.get("kind") != "change" and (best is None or o["created"] > best["created"]):
                best = o
    return best["run_id"] if best else None


def _set(key, **kw):
    with lock_for("order:" + key):
        order = store.get("orders", key)
        if kw.get("stage") and kw["stage"] != order.get("stage"):
            # The ledger: one line per stage entered, per product order.
            log("stage", {"order": key, "from": order.get("stage"), "to": kw["stage"], "state": kw.get("state")})
        order.update(kw)
        store.put("orders", key, order)
        return order


def _build(key):
    order = store.get("orders", key)
    run_id = order["run_id"]
    args = order["args"]
    try:
        world = args.get("world") or {}
        product_key = f"{run_id}:{order['product_id']}"
        if order["kind"] == "change":
            product = store.get("products", product_key) or {}
            world = world or product.get("world") or {}
        url = world.get("mcp_url") or ""
        app_name = (store.get("products", product_key) or {}).get("app") or order.get("app") or apps.name_for_order(order)
        _set(key, app=app_name)
        app = apps.get(app_name)
        fac = McpClient(url, world["factory_token"], name="harness-factory") if url.startswith("http") else None

        _set(key, state="discovering", stage="discovery", note="asking the client's people")
        conv_path = os.path.join(HERE, "conversations", f"{run_id}_{order['order_id']}.json")
        if os.path.exists(conv_path):
            with open(conv_path, encoding="utf-8") as f:
                conversation = json.load(f).get("qa", [])
        else:
            conversation = app.discover(fac, order) if fac else []
            _save_conversation(run_id, order, conversation)

        _set(key, state="building", stage="build", note="building the policy version")
        policy = app.policy_from_order(order, conversation, store.get("products", product_key))

        _set(key, state="testing", stage="test", note="running the policy checks")
        checks = app.self_check(policy)
        log("checks", {"order": key, "checks": checks})
        if not checks["passed"]:
            _set(key, state="failed", stage="test", note=f"checks failed: {checks['failed']}")
            return

        if fac and order["kind"] != "change":
            # Human gate for the first release: the virtual clock waits during the build,
            # so the engine can be tried on the practice copy before the shift starts.
            gate = os.path.join(HERE, "RELEASE_OK")
            _set(key, state="testing", stage="practice", note="testing against the practice copy")
            while not os.path.exists(gate):
                time.sleep(2)
            app = apps.get(app_name)  # the app may have been edited while the gate was shut
            policy = app.policy_from_order(order, conversation, store.get("products", product_key))

        _set(key, state="deploying", stage="deploy", note="starting the new version beside the old one")
        sha = git_sha()
        version = policy["version"]
        with lock_for("product:" + product_key):
            product = store.get("products", product_key) or {
                "run_id": run_id, "product_id": order["product_id"], "versions": {}, "live": None,
                "world": world, "app": app_name}
            if world:
                product["world"] = {**product.get("world", {}), **world}
            product["versions"][version] = {"policy": policy, "commit_sha": sha, "healthy": True,
                                            "started": time.time()}
            # Blue-green: the new version is up; switch the live pointer in one write.
            previous = product.get("live")
            product["live"] = version
            product.setdefault("switches", []).append({"from": previous, "to": version, "at": time.time(),
                                                       "order_id": order["order_id"]})
            store.put("products", product_key, product)

        release = {"product_id": order["product_id"], "version": version, "repo_url": repo_url(),
                   "commit_sha": sha, "notes": policy.get("notes", "")}
        if order["kind"] == "change":
            if fac:
                res = fac.call("report_change_live", {"order_id": order["order_id"], "version": version,
                                                      "commit_sha": sha})
                log("report_change_live", {"order": key, "res": res})
        else:
            if fac:
                res = fac.call("mark_build_complete", {"order_id": order["order_id"], "release": release})
                log("mark_build_complete", {"order": key, "res": res})
        _set(key, state="live", stage="live", note=f"version {version} live", release=release)
        _append_release(run_id, release, order)
    except Exception as e:
        log("build_error", {"order": key, "error": repr(e), "trace": traceback.format_exc()})
        _set(key, state="failed", stage="error", note=repr(e)[:300])


def _save_conversation(run_id, order, conversation):
    d = os.path.join(HERE, "conversations")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, f"{run_id}_{order['order_id']}.json"), "w", encoding="utf-8") as f:
        json.dump({"run_id": run_id, "order_id": order["order_id"], "kind": order["kind"],
                   "request_text": order["args"].get("request_text"), "qa": conversation}, f, indent=1)


def _append_release(run_id, release, order):
    with open(os.path.join(HERE, "logs", "releases.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "run_id": run_id,
                            "order_id": order["order_id"], **release}) + "\n")


# ---------------------------------------------------------------- traffic channel

def deliver(run_id, args, deadline=None):
    request_id = args.get("request_id")
    key = f"{run_id}:{request_id}"
    with lock_for("deliver:" + key):
        done = store.get("deliveries", key)
        if done:
            log("deliver_repeat", {"key": key})
            return done["result"]
        product_key = f"{run_id}:{args.get('product_id')}"
        product = store.get("products", product_key)
        if not product:
            # A product id we don't know (e.g. the contract check): find the run's only product.
            product = _any_product(run_id)
        version = product["live"] if product else None
        app = apps.get((product or {}).get("app") or "refund_desk")
        policy = product["versions"][version]["policy"] if product else app.base_policy()
        started = time.time()
        try:
            status, summary = app.handle(
                world=(product or {}).get("world") or {}, policy=policy, run_id=run_id,
                kind=args.get("kind"), payload=args.get("payload") or {},
                virtual_now=args.get("virtual_now"), request_id=request_id)
        except Exception as e:
            log("app_error", {"key": key, "error": repr(e), "trace": traceback.format_exc()})
            status, summary = "deferred", f"Accepted; an internal error was logged and a person will follow up ({type(e).__name__})."
        result = {"request_id": request_id, "status": status, "served_by_version": version or "none",
                  "summary": summary[:1000]}
        store.put("deliveries", key, {"result": result, "args": args, "ms": int((time.time() - started) * 1000),
                                      "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
        with open(os.path.join(HERE, "logs", "deliveries.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "run_id": run_id,
                                "request_id": request_id, "kind": args.get("kind"),
                                "virtual_now": args.get("virtual_now"), "version": version,
                                "status": status, "summary": summary,
                                "ms": int((time.time() - started) * 1000)}) + "\n")
        return result


def _any_product(run_id):
    d = os.path.join(store.STATE, "products")
    if not os.path.isdir(d):
        return None
    for name in os.listdir(d):
        if name.startswith(run_id.replace(":", "_")):
            with open(os.path.join(d, name), encoding="utf-8") as f:
                return json.load(f)
    return None


def echo(run_id, args):
    key = f"{run_id}:{json.dumps(args, sort_keys=True)}"
    value, _ = store.put_if_absent("echo", re.sub(r"\W", "_", key)[:150], {"echo": args})
    return value


# ---------------------------------------------------------------- webhooks and restarts

def webhook(run_id, item):
    """A world webhook (approval.decided, refund.settled) reaching the app through the relay."""
    wid = item.get("webhook_id") or item.get("message_id")
    product = _any_product(run_id) if run_id else None
    if product is None:
        product = _newest_product()
    if product is None:
        log("webhook_no_product", item)
        return {}
    # Look up and store under the product's run: a webhook item can arrive without run_id, and a lookup
    # under "None:<id>" missed the stored copy (ap_5 was processed twice in run 01a27ff9; the world's
    # idempotency key stopped a second refund).
    run_id = product["run_id"]
    with lock_for(f"webhook:{run_id}:{wid}"):
        if store.get("webhooks", f"{run_id}:{wid}"):
            log("webhook_repeat", {"run_id": run_id, "webhook_id": wid})
            return {}
        return _webhook_once(run_id, wid, item, product)


def _webhook_once(run_id, wid, item, product):
    policy = product["versions"][product["live"]]["policy"]
    body = item.get("body") or {}
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except ValueError:
            body = {"raw": body}
    data = body.get("data", body) if isinstance(body, dict) else body
    wtype = item.get("type") or (body.get("type") if isinstance(body, dict) else None)
    try:
        status, summary = apps.get(product.get("app") or "refund_desk").on_webhook(product.get("world") or {}, policy, run_id, wtype, data)
    except Exception as e:
        log("webhook_error", {"item": item, "error": repr(e), "trace": traceback.format_exc()})
        return {}
    store.put("webhooks", f"{run_id}:{wid}", {"type": wtype, "status": status, "summary": summary})
    with open(os.path.join(HERE, "logs", "webhooks.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "run_id": run_id, "webhook_id": wid,
                            "type": wtype, "version": product["live"], "summary": summary}) + "\n")
    return {}


def _newest_product():
    d = os.path.join(store.STATE, "products")
    best = None
    if os.path.isdir(d):
        for name in os.listdir(d):
            with open(os.path.join(d, name), encoding="utf-8") as f:
                p = json.load(f)
            t = max((v.get("started", 0) for v in p.get("versions", {}).values()), default=0)
            if best is None or t > best[0]:
                best = (t, p)
    return best[1] if best else None


def resume():
    """After a restart, carries on any order that was mid-build."""
    d = os.path.join(store.STATE, "orders")
    if not os.path.isdir(d):
        return
    for name in os.listdir(d):
        with open(os.path.join(d, name), encoding="utf-8") as f:
            o = json.load(f)
        if o.get("state") not in ("live", "failed") and str((o["args"].get("world") or {}).get("mcp_url", "")).startswith("http"):
            key = f"{o['run_id']}:{o['order_id']}"
            log("resume_build", key)
            threading.Thread(target=_build, args=(key,), daemon=True).start()
