# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The TAM / FAM plan and the plan book. A plan is kept as the JSON object the book holds, keys in their order, so the
book written back is byte for byte the stock project's: the hold traders and the website read it. Prices are float
dollars here, as in the file (a contract value, not an order price: the trader turns them into Px when it reads it).

The life of a plan: issued (an entry fills at once when the price is in the zone) -> WAITING -> OPEN on the entry ->
adds (only before Sell 1) -> sells at the targets (the stop moves to break-even after `breakeven_after`) -> ended:
STOPPED, SOLD (a sell warning, the time stop, the max hold), CLOSED (every target sold, or no price for 10 trading
days), EXPIRED (no entry by the buy-by time), CANCELLED (a SELL warning, or out of the top 10, before the entry)."""
import math

from osa.data.hold_data import htime as ht
from osa.core.splits import split_price
from osa.data.hold_data.pyfmt import (clean_for_json, commas, fixed, gfmt, jget, num, pctf, py_dumps, py_loads,
                                       py_str, read_file, sv, truthy)

FEE = 0.0005          # the break-even stop: average cost x (1 + 2 x FEE)
KEEP_CLOSED = 300     # the closed plans a book keeps


def active(plan):
    """WAITING or OPEN"""
    return sv(plan, "status") in ("WAITING", "OPEN")


def when(v):
    """a time field (0 when not a time)"""
    if not isinstance(v, str):
        return 0
    t = ht.parse(v)
    return t if t is not None else 0


def when_opt(v):
    if not isinstance(v, str) or not v:
        return None
    return ht.parse(v)


def fmt_time(v, date_only=False):
    """"Fri Oct 30 2026 16:00 ET" """
    t = when_opt(v)
    if t is None:
        return ""
    return ht.strf(t, "%a %b %d %Y") if date_only else ht.strf(t, "%a %b %d %Y %H:%M ET")


def px(v):
    """a price in the texts: 2 decimals with commas (4 under $1)"""
    return commas(fixed(v, 2)) if abs(v) >= 1 else fixed(v, 4)


class Levels:
    def __init__(self):
        self.entry_low = 0.0
        self.entry_high = 0.0
        self.entry_weight = 0.5
        self.stop = 0.0
        self.entry_by = 0
        self.max_hold = 0
        self.time_stop = None
        self.adds = []          # (label, price, weight)
        self.stop_rule = "low"
        self.stop_text = ""
        self.time_stop_text = ""
        self.targets = []       # (label, price, part, eta)
        self.runner = None      # text or None
        self.reviews = []
        self.breakeven_after = None
        self.notes = []
        self.meta = {}
        self.cooldown_days = 3.0
        self.ok = True


class Warning_:
    def __init__(self, code, level, text, time=None, price=None):
        self.code, self.level, self.text, self.time, self.price = code, level, text, time, price


class HBar:
    __slots__ = ("t", "o", "h", "l", "c", "v")

    def __init__(self, t, o, h, l, c, v):
        self.t, self.o, self.h, self.l, self.c, self.v = t, o, h, l, c, v


def _level_rank(lv):
    return {"WATCH": 1, "TRIM": 2, "SELL": 3}.get(lv, 0)


def _d(plan, k):
    return float(plan[k])


def _event(plan, t, kind, text, price=None):
    plan["events"].append({"time": ht.iso(t), "kind": kind, "text": text,
                           "price": float(price) if price is not None else None})


def _fill(plan, label, price, weight, t):
    plan["cost"] = _d(plan, "cost") + weight * price
    plan["filled_weight"] = _d(plan, "filled_weight") + weight
    plan["held"] = _d(plan, "held") + weight
    if sv(plan, "status") == "WAITING":
        plan["status"] = "OPEN"
        plan["entered"] = ht.iso(t)
    _event(plan, t, "buy", label + ": bought " + pctf(weight, 0) + " of the full size at " + px(price), price)


def _sell(plan, label, price, part, t):
    held = _d(plan, "held")
    qty = held * part
    held -= qty
    if held < 1e-9:
        held = 0.0
    plan["held"] = held
    plan["proceeds"] = _d(plan, "proceeds") + qty * price
    _event(plan, t, "sell", label + ": sold " + pctf(part, 0) + " of the holding (" + pctf(qty, 0) +
           " of the full size) at " + px(price), price)
    return qty


def average_cost(plan):
    fw = _d(plan, "filled_weight")
    if fw > 0:
        return _d(plan, "cost") / fw
    return None


def result(plan, mark=None):
    cost = _d(plan, "cost")
    if cost <= 0:
        return None
    if mark is not None:
        m = float(mark)
    else:
        cp = plan.get("close_price")
        m = float(cp) if isinstance(cp, (int, float)) and not isinstance(cp, bool) else 0.0
    return (_d(plan, "proceeds") + _d(plan, "held") * m) / cost - 1


def any_hit(plan):
    for t in plan["targets"]:
        if t.get("hit") is not None and truthy(t["hit"]):
            return True
    return False


def close(plan, reason, price, t, status="CLOSED"):
    if _d(plan, "held") > 0 and price is not None:
        _sell(plan, reason, price, 1.0, t)
    plan["status"] = status
    plan["closed"] = ht.iso(t)
    plan["close_reason"] = reason
    plan["close_price"] = float(price) if price is not None else None
    plan["result_pct"] = result(plan, price) if price is not None else result(plan)
    _event(plan, t, "close", reason, price)


def new_plan(model, product, now, price, row, lv):
    price = float(price)
    p = {}
    p["id"] = model + "-" + product + "-" + ht.strf(now, "%Y%m%d%H%M")
    p["model"] = model
    p["product"] = product
    p["name"] = row["Name"] if truthy(jget(row, "Name")) else ""
    p["issued"] = ht.iso(now)
    p["issued_price"] = price
    p["score"] = num(jget(row, "Score"))
    p["rating"] = row["Rating"] if truthy(jget(row, "Rating")) else ""
    p["reasons"] = row["Reasons"] if truthy(jget(row, "Reasons")) else ""
    p["entry_low"] = float(lv.entry_low)
    p["entry_high"] = float(lv.entry_high)
    p["entry_by"] = ht.iso(lv.entry_by)
    p["entry_weight"] = float(lv.entry_weight)
    p["adds"] = [{"label": a[0], "price": float(a[1]), "weight": float(a[2]), "filled": None} for a in lv.adds]
    p["stop"] = float(lv.stop)
    p["stop_rule"] = lv.stop_rule
    p["stop_text"] = lv.stop_text
    p["targets"] = [{"label": t[0], "price": float(t[1]), "part": float(t[2]), "eta": ht.iso(t[3]), "hit": None}
                    for t in lv.targets]
    p["runner"] = lv.runner
    p["time_stop"] = ht.iso(lv.time_stop) if lv.time_stop is not None else None
    p["time_stop_text"] = lv.time_stop_text
    p["max_hold"] = ht.iso(lv.max_hold)
    p["reviews"] = [ht.iso(r) for r in lv.reviews]
    p["breakeven_after"] = lv.breakeven_after
    p["notes"] = list(lv.notes)
    p["meta"] = lv.meta
    p["cooldown_days"] = float(lv.cooldown_days)
    p["status"] = "WAITING"
    p["entered"] = None
    p["current_stop"] = float(lv.stop)
    p["held"] = 0.0
    p["filled_weight"] = 0.0
    p["cost"] = 0.0
    p["proceeds"] = 0.0
    p["events"] = []
    p["warnings"] = {}
    p["checked"] = ht.iso(now)
    p["closed"] = None
    p["close_reason"] = ""
    p["close_price"] = None
    p["result_pct"] = None
    _event(p, now, "issued", "Plan issued at " + px(price), price)
    if price <= lv.entry_high:
        _fill(p, "Entry", price, lv.entry_weight, now)
    return p


def one_bar(plan, t, open_, high, low):
    """one hourly bar; False once the plan is no longer active"""
    if sv(plan, "status") == "WAITING":
        if t > when(plan["entry_by"]):
            close(plan, "Expired: the entry zone was not reached by the buy-by time", None, when(plan["entry_by"]),
                  "EXPIRED")
            return False
        if low <= _d(plan, "entry_high"):
            _fill(plan, "Entry", min(_d(plan, "entry_high"), open_), _d(plan, "entry_weight"), t)
    if sv(plan, "status") != "OPEN":
        return True
    if not any_hit(plan):
        for add in plan["adds"]:
            if add["filled"] is None and low <= float(add["price"]):
                add["filled"] = ht.iso(t)
                _fill(plan, add["label"], min(float(add["price"]), open_), float(add["weight"]), t)
    if sv(plan, "stop_rule") == "low" and low <= _d(plan, "current_stop"):
        cs = _d(plan, "current_stop")
        close(plan, "Stop hit at " + px(cs), min(cs, open_), t, "STOPPED")
        return False
    i = 0
    for target in plan["targets"]:
        i += 1
        if target["hit"] is None and high >= float(target["price"]):
            target["hit"] = ht.iso(t)
            _sell(plan, target["label"], max(float(target["price"]), open_), float(target["part"]), t)
            be = plan["breakeven_after"]
            if isinstance(be, (int, float)) and not isinstance(be, bool) and be == i:
                stop = average_cost(plan) * (1 + 2 * FEE)
                if stop > _d(plan, "current_stop"):
                    plan["current_stop"] = stop
                    _event(plan, t, "stop", "Stop raised to break-even " + px(stop) + " after " + target["label"], stop)
    if _d(plan, "held") <= 0 and _d(plan, "filled_weight") > 0:
        close(plan, "Every sell point reached", None, t, "CLOSED")
        return False
    return True


def _session_between(a, b):
    """the stock could trade in the regular session between a and b"""
    for day in range(ht.et_day(a), ht.et_day(b) + 1):
        if ht.is_trading_day(day) and max(a, ht.from_wall(day, 9, 30)) < min(b, ht.close_at(day)):
            return True
    return False


def bars_since(plan):
    """the time from which the plan's bars are still to be read: "checked", or meta "bars_to" when the bars were
    behind (A441)"""
    checked = when(plan["checked"])
    meta = jget(plan, "meta")
    to = when_opt(jget(meta, "bars_to")) if isinstance(meta, dict) else None
    return min(checked, to) if to is not None else checked


def track(plan, bars, now):
    """the hourly bars that end after the last check (the bar the plan was issued in is skipped)"""
    if not active(plan):
        return
    checked, issued = bars_since(plan), when(plan["issued"])
    # A441: the bars can be behind the clock (a late or failed read): the time they reach is kept while they are
    # behind, and the next run reads from there
    reach = checked
    for b in bars:
        reach = max(reach, ht.bar_end(b.t))
    if not isinstance(plan.get("meta"), dict):
        plan["meta"] = {}
    if reach < now and _session_between(reach, now):
        plan["meta"]["bars_to"] = ht.iso(reach)
    else:
        plan["meta"].pop("bars_to", None)
    for b in bars:
        if ht.bar_end(b.t) <= checked or b.t < issued:
            continue
        if not one_bar(plan, b.t, b.o, b.h, b.l):
            break
    plan["checked"] = ht.iso(now)


def weekly_stop(plan, weekly):
    """FAM: the first weekly close under the stop after the entry ends the plan (weekly: (day, close), oldest first)"""
    if sv(plan, "status") != "OPEN" or sv(plan, "stop_rule") != "weekly_close" or not weekly:
        return
    entered, checked = when(plan["entered"]), when(plan["checked"])
    for day, wclose in weekly:
        t = ht.close_at(day)
        if t <= entered or t <= checked - 8 * ht.DAY_US:
            continue
        cs = _d(plan, "current_stop")
        if wclose < cs:
            close(plan, "Weekly close " + px(wclose) + " below the stop " + px(cs), wclose, t, "STOPPED")
            return


def apply_warnings(plan, warnings, now, price):
    """the model's warnings now: the first SELL ends the plan"""
    if not active(plan):
        return
    old = plan["warnings"] if isinstance(plan.get("warnings"), dict) else {}
    current = {}
    entered = when_opt(plan["entered"])
    for w in warnings:
        if sv(plan, "status") == "WAITING" and w.level == "TRIM":
            continue
        if entered is not None and w.time is not None and w.time <= entered:
            continue
        if w.code in old and isinstance(old[w.code], dict) and truthy(jget(old[w.code], "since")):
            since = old[w.code]["since"]
        else:
            since = ht.iso(w.time if w.time is not None else now)
        current[w.code] = {"level": w.level, "text": w.text, "since": since}
        if w.code not in old:
            _event(plan, ht.parse(since), "warning", w.level + ": " + w.text, w.price)
    plan["warnings"] = current
    sw = sw_code = None
    for k, v in current.items():
        if v["level"] == "SELL":
            sw, sw_code = v, k
            break
    if sw is None:
        return
    text = sw["text"]
    if sv(plan, "status") == "WAITING":
        close(plan, "Cancelled before the entry: " + text, None, now, "CANCELLED")
        return
    p = None
    for w in warnings:
        if w.code == sw_code:
            p = w.price
            break
    if p is not None and not math.isfinite(p):
        p = None
    t = ht.parse(sw["since"])
    last = t
    any_ = False
    for e in plan["events"]:
        et = when(e["time"])
        if not any_ or et > last:
            last = et
            any_ = True
    if p is None or t < last:
        t = now
        p = price
    close(plan, "Sell signal: " + text, p, t, "SOLD")


def time_checks(plan, now, price):
    """buy-by, time stop, max hold"""
    st = sv(plan, "status")
    if st == "WAITING" and now > when(plan["entry_by"]):
        close(plan, "Expired: the entry zone was not reached by the buy-by time", None, when(plan["entry_by"]), "EXPIRED")
    elif st == "OPEN":
        stop_at = when_opt(plan["time_stop"])
        if stop_at is not None and now >= stop_at and not any_hit(plan):
            close(plan, "Time stop: " + plan["targets"][0]["label"] + " not reached by " + fmt_time(plan["time_stop"]),
                  price, now, "SOLD")
        elif now >= when(plan["max_hold"]):
            close(plan, "Max hold reached (" + fmt_time(plan["max_hold"], True) + ")", price, now, "SOLD")


def action(plan, price):
    """what to do now: (status label, text)"""
    st = sv(plan, "status")
    if st not in ("WAITING", "OPEN"):
        res = plan.get("result_pct")
        tail = (" Result " + pctf(float(res), 1, True) + ".") if isinstance(res, (int, float)) and not isinstance(res, bool) else ""
        return st, plan["close_reason"] + " (" + fmt_time(plan["closed"]) + ")." + tail
    worst, wr = "", -1
    for v in plan["warnings"].values():
        lv = v["level"]
        if _level_rank(lv) > wr:
            wr = _level_rank(lv)
            worst = lv
    if st == "WAITING":
        zone = px(_d(plan, "entry_low")) + " to " + px(_d(plan, "entry_high"))
        if price is not None and price <= _d(plan, "entry_high"):
            return "BUY NOW", ("In the buy zone (" + zone + "): buy " + pctf(_d(plan, "entry_weight"), 0) +
                               " of the full size by " + fmt_time(plan["entry_by"]) + ".")
        return "WAIT FOR ENTRY", ("Buy " + pctf(_d(plan, "entry_weight"), 0) + " of the full size in the zone " + zone +
                                  " by " + fmt_time(plan["entry_by"]) + "; skip the trade if it is not reached by then.")
    nxt = None
    for t in plan["targets"]:
        if t["hit"] is None:
            nxt = t
            break
    avg = average_cost(plan)
    held = ("Holding " + pctf(_d(plan, "held"), 0) + " of the full size at an average " + px(avg)
            if (avg is not None and avg != 0) else "Holding")
    if worst == "TRIM":
        return "TRIM", held + ". Take some profit: sell about a third of what you hold now (see the warnings)."
    if nxt is not None:
        step = ("next: sell " + pctf(float(nxt["part"]), 0) + " of the holding at " + px(float(nxt["price"])) + " (" +
                nxt["label"] + ", around " + fmt_time(nxt["eta"], True) + ")")
    else:
        step = ("the rest rides: " + py_str(plan["runner"])) if truthy(jget(plan, "runner")) else "every sell point reached"
    stop = "stop " + px(_d(plan, "current_stop")) + (" on a weekly close" if sv(plan, "stop_rule") == "weekly_close" else "")
    return "HOLD", held + "; " + step + "; " + stop + "."


def split_due(plan, s):
    """A433: issued before the ex date and not adjusted for it yet"""
    if not s.ok() or not active(plan) or sv(plan, "product") != s.symbol or \
            ht.strf(when(plan["issued"]), "%Y-%m-%d") >= s.ex_date:
        return False
    if isinstance(plan.get("splits"), list) and s.ex_date in plan["splits"]:
        return False
    return True


def split_plan(plan, s, now):
    """A433: every price of the plan (levels, cost, proceeds, the last price) at the new scale, the ex date noted
    ("splits") and an event"""
    if not split_due(plan, s):
        return

    def scale(o, k):
        v = o.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            o[k] = split_price(float(v), s)
    for k in ("issued_price", "entry_low", "entry_high", "stop", "current_stop", "cost", "proceeds"):
        scale(plan, k)
    for k in ("adds", "targets"):
        if isinstance(plan.get(k), list):
            for x in plan[k]:
                if isinstance(x, dict):
                    scale(x, "price")
    if isinstance(plan.get("meta"), dict):
        scale(plan["meta"], "last_price")
    if not isinstance(plan.get("splits"), list):
        plan["splits"] = []
    plan["splits"].append(s.ex_date)
    _event(plan, now, "split", "Stock split " + gfmt(s.new_rate) + " for " + gfmt(s.old_rate) + " on " + s.ex_date +
           ": every price of the plan is at the new scale; earlier events keep the prices of their day")


def load_book(path):
    """(book, why): {"active": {product: plan}, "closed": [plan, newest first], "cooldown": {product: until}}"""
    book = {"active": {}, "closed": [], "cooldown": {}}
    text = read_file(path)
    if text is None:
        return book, ""
    try:
        data = py_loads(text)
    except ValueError as e:
        return book, "unreadable plan book " + path + ": " + str(e)
    if not isinstance(data, dict) or not isinstance(data.get("active"), dict):
        return book, "unreadable plan book " + path + ': no "active" plans'
    if isinstance(data, dict):
        for k in ("active", "closed", "cooldown"):
            if k in data and type(data[k]) is type(book[k]):
                book[k] = data[k]
    return book, ""


def book_text(book):
    """trims closed to KEEP_CLOSED; json.dumps(indent=1)"""
    if len(book["closed"]) > KEEP_CLOSED:
        book["closed"] = book["closed"][:KEEP_CLOSED]
    return py_dumps(clean_for_json(book), 1)


def retire(book, now):
    """ended plans -> closed, cooldowns set and pruned"""
    done = [k for k, v in book["active"].items() if not active(v)]
    for k in done:
        plan = book["active"].pop(k)
        book["closed"] = [plan] + book["closed"]
        st = sv(plan, "status")
        if st in ("STOPPED", "SOLD", "CANCELLED"):
            cd = plan.get("cooldown_days")
            cd = float(cd) if isinstance(cd, (int, float)) and not isinstance(cd, bool) else 3.0
            book["cooldown"][sv(plan, "product")] = ht.iso(now + _llround(cd * 86400.0 * 1e6))
    keep = {}
    for k, v in book["cooldown"].items():
        u = when_opt(v)
        if u is not None and u > now:
            keep[k] = v
    book["cooldown"] = keep


def _llround(x):
    """C llround: halves away from zero"""
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


def cooling(book, product, now):
    if product not in book["cooldown"]:
        return False
    u = when_opt(book["cooldown"][product])
    return u is not None and u > now
