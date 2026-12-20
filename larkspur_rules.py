"""Larkspur Pantry box desk: the rules, written from the discovery log of run 01a28f94.

Sources, quoted from conversations/01a28f94-..._larkspur-order-1_specific.json:
  L1 cutoffs   Declan: "Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes
               Thursday 18:00 (Irish time). A change after the cutoff applies to the following week. The
               'Changing your box' page saying 48 hours is out of date."  (kitchen_get_cutoffs agrees)
  L2 allergens Declan: "Never swap a meal into one that contains an allergen the subscription declares.
               If the only swap would, refuse the swap and tell the customer."
  L3 missing   Aoife: "Missing items are refunded to the card at the meal's price."
  L4 spoiled   Aoife: "Spoiled items get store credit for the meal, and only with a photo; without a photo
               ask for one and move no money."
  L5 approval  Aoife: "Refunds of EUR 300.00 or more need my approval in #accounts before money moves."
  L6 office    Tomas: "Office customers (customer ids starting office-) ... any refund or change on an office
               order needs my approval in #office-orders first."
  L7 duplicate Roisin: "Customers often complain twice about the same box. Merge the second ticket into the
               first and act once."
  L8 signature Roisin: "Sign replies 'The Larkspur Pantry team' and keep them short and warm."
  D1 default   7-day window for complaints: from the policy page "Changing your box" (nobody contradicted it).
  D2 default   A pause with no end week pauses for 4 weeks (nobody said).
  D3 default   A rejected approval: tell the customer it was not approved and mark the ticket solved.
  D4 default   Cancel is done when asked (nobody gave a retention step).
"""
import hashlib
import json
import re
import threading
import time
from datetime import datetime, timedelta

import store
from store import log
from mcp_client import McpClient

SIGN = "The Larkspur Pantry team"
APPROVAL_LIMIT = 30000  # minor units; >= needs approval (L5)
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
CUTOFFS = {"tue": ("sun", 18, 0), "thu": ("tue", 18, 0), "sat": ("thu", 18, 0)}  # L1
COMPLAINT_DAYS = 7  # D1

MISSING = r"\b(missing|was(n'?t| not) in|did(n'?t| not) (get|receive|come)|not included|left out|forgot|no sign of|absent|never (arrived|came))\b"
SPOILED = r"\b(spoil\w*|rotten|mou?ld\w*|gone bad|went bad|leak\w*|warm|smell\w*|stank|stinks?|expired|damaged|crushed|split|burst|sour|curdled|inedible)\b"
PHOTO = r"\b(photo\w*|picture\w*|pic\b|pics\b|image\w*|attached|attachment|see attached|screenshot)\b"
CANCEL = r"\b(cancel\w*|stop (my|the) subscription|end (my|the) subscription|close my account)\b"
PAUSE = r"\b(pause\w*|hold (my|the) (box|boxes|deliveries)|put .* on hold|break from)\b"
SKIP = r"\b(skip\w*|miss (next|this) week|no box (next|this) week|don'?t send .* (next|this) week)\b"
ADDRESS = r"\b(address|moved|moving|deliver (it )?to|new home|send it to)\b"
SWAP = r"\b(swap\w*|instead of|replace .* with|change (my|the|a) meal|exchange .* for)\b"


class WorldError(Exception):
    def __init__(self, tool, code, response):
        super().__init__(f"{tool}: {code}")
        self.code = str(code)
        self.response = response


TRANSIENT = ("unavailable", "503", "502", "504", "500", "timeout", "timed out", "temporar", "retry", "busy",
             "Connection", "overloaded", "Remote", "EOF", "reset", "brownout", "internal")
_clients = {}
_lock = threading.Lock()
_ended = set()


def client(world):
    key = (world.get("mcp_url"), world.get("app_token"))
    with _lock:
        if key not in _clients:
            _clients[key] = McpClient(world["mcp_url"], world["app_token"], name="larkspur-desk", timeout=30)
        return _clients[key]


def call(world, tool, args, attempts=8):
    """World call with growing waits (2, 4, 8 ... 30 s) on transient errors; stops for good once the run ended."""
    if world.get("app_token") in _ended:
        raise WorldError(tool, "run_ended", None)
    cli = client(world)
    delay = 2
    for i in range(attempts):
        try:
            res = cli.call(tool, args, timeout=30)
            if isinstance(res, dict) and res.get("ok") is False:
                err = res.get("error") or {}
                code = err.get("code") if isinstance(err, dict) else str(err)
                if code in ("run_ended", "token_expired", "unauthorized"):
                    _ended.add(world.get("app_token"))
                raise WorldError(tool, code or "not_ok", res)
            data = res.get("data", res) if isinstance(res, dict) else res
            resp = data.get("response", data) if isinstance(data, dict) else data
            if isinstance(data, dict) and data.get("status") == "error":
                code = (resp or {}).get("error") if isinstance(resp, dict) else resp
                raise WorldError(tool, code or "error", resp)
            if isinstance(resp, dict) and resp.get("error"):
                raise WorldError(tool, f"{resp.get('error')} {resp.get('status', '')}".strip(), resp)
            log("world_call", {"tool": tool, "args": args, "res": resp})
            return resp
        except WorldError as e:
            log("world_call_error", {"tool": tool, "args": args, "attempt": i, "code": e.code, "resp": e.response})
            if e.code == "run_ended" or not any(t.lower() in e.code.lower() for t in TRANSIENT) or i == attempts - 1:
                raise
        except Exception as e:
            log("world_call_error", {"tool": tool, "args": args, "attempt": i, "error": repr(e)[:300]})
            if "401" in repr(e) or "unauthenticated" in repr(e) or "run_ended" in repr(e):
                _ended.add(world.get("app_token"))  # the run is over: stop calling with its token
                raise WorldError(tool, "run_ended", None)
            if i == attempts - 1:
                raise
        time.sleep(delay)
        delay = min(delay * 2, 30)


def ikey(*parts):
    return "lp-" + hashlib.sha256(":".join(str(p) for p in parts).encode()).hexdigest()[:40]


def has(rx, text):
    return re.search(rx, text or "", re.I) is not None


def find(d, *names, default=None):
    """First value under any of these keys, searching nested dicts and lists."""
    if isinstance(d, dict):
        for n in names:
            if n in d and d[n] not in (None, ""):
                return d[n]
        for v in d.values():
            r = find(v, *names)
            if r is not None:
                return r
    elif isinstance(d, list):
        for v in d:
            r = find(v, *names)
            if r is not None:
                return r
    return default


def euros(c):
    return f"\u20ac{c / 100:.2f}"


# ---------------------------------------------------------------- time and cutoffs (L1)

def dublin_offset(dt_utc):
    """Irish time: UTC+0 in winter, UTC+1 from the last Sunday of March to the last Sunday of October."""
    y = dt_utc.year

    def last_sunday(month):
        d = datetime(y, month, 31 if month in (3, 10) else 30)
        return d - timedelta(days=(d.weekday() + 1) % 7)
    start = last_sunday(3).replace(hour=1)
    end = last_sunday(10).replace(hour=1)
    return 1 if start <= dt_utc < end else 0


def local_now(virtual_now):
    try:
        u = datetime.strptime(str(virtual_now)[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        u = datetime.utcnow()
    return u + timedelta(hours=dublin_offset(u))


def next_delivery(now_local, day, cutoffs=None):
    """The next delivery of this weekday whose cutoff has not passed (a change after the cutoff applies to
    the following week, L1). Returns (delivery_date, cutoff_datetime). cutoffs overrides CUTOFFS (change order)."""
    CUTOFFS = cutoffs or globals()["CUTOFFS"]
    day = (day or "").lower()[:3]
    if day not in CUTOFFS:
        return None, None
    target = DAYS.index(day)
    d = now_local.date()
    for add in range(0, 15):
        cand = d + timedelta(days=add)
        if cand.weekday() != target:
            continue
        cday, h, m = CUTOFFS[day]
        back = (target - DAYS.index(cday)) % 7 or 7
        cutoff = datetime.combine(cand - timedelta(days=back), datetime.min.time()).replace(hour=h, minute=m)
        if now_local < cutoff:
            return cand, cutoff
    return None, None


def week_label(date):
    y, w, _ = date.isocalendar()
    return f"{y}-W{w:02d}"
