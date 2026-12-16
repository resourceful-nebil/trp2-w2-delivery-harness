"""Durable state and logs: one JSON file per key, plus an append-only event log."""
import json
import os
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state")
LOGS = os.path.join(HERE, "logs")
os.makedirs(STATE, exist_ok=True)
os.makedirs(LOGS, exist_ok=True)
_lock = threading.RLock()


def _path(ns, key):
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in key)
    d = os.path.join(STATE, ns)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, safe + ".json")


def get(ns, key):
    p = _path(ns, key)
    with _lock:
        if not os.path.exists(p):
            return None
        with open(p, encoding="utf-8") as f:
            return json.load(f)


def put(ns, key, value):
    p = _path(ns, key)
    with _lock:
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(value, f, indent=1, default=str)
        os.replace(tmp, p)


def put_if_absent(ns, key, value):
    """Stores value unless the key exists; returns (stored_value, created)."""
    with _lock:
        cur = get(ns, key)
        if cur is not None:
            return cur, False
        put(ns, key, value)
        return value, True


def log(event, data):
    line = json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, "data": data}, default=str)
    with _lock:
        with open(os.path.join(LOGS, "events.jsonl"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
