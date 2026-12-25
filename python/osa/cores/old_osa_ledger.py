# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""old_osa_ledger: the stock project's order ledgers (<day>.jsonl, <day>_short.jsonl), read only, as round trips
(FIFO lots; flat = one round trip), the same records trade_memory keeps. Reads a file; writes nothing."""
import collections
import math

from osa.calendar import market as cal
from osa.core import json_io
from osa.cores.trade_memory import TradeRecord, entry_bucket, price_band


def et_ts(iso_et):
    """"YYYY-MM-DDTHH:MM:SS" US Eastern -> UTC seconds (0 when it cannot be read)"""
    if not isinstance(iso_et, str) or len(iso_et) < 19:
        return 0
    d = cal.parse_date(iso_et[:10])
    if d is None:
        return 0

    def atoi(s):
        s = s.strip()
        n, i = "", 0
        if s[:1] in "+-":
            n, i = s[0], 1
        while i < len(s) and s[i].isdigit():
            n += s[i]
            i += 1
        try:
            return int(n)
        except ValueError:
            return 0
    return cal.from_et(d, atoi(iso_et[11:13]) * 60 + atoi(iso_et[14:16])) + atoi(iso_et[17:19])


class _Open:
    def __init__(self):
        self.lots = collections.deque()   # [qty, price, t]
        self.bought = 0
        self.cost = 0.0
        self.proceeds = 0.0
        self.first = 0
        self.risk = math.nan
        self.setup = ""


def _get(e, k, default):
    v = e.get(k, default) if isinstance(e, dict) else default
    if isinstance(default, float):
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default
    return v if isinstance(v, type(default)) else default


def _take(o, q):
    left = q
    while left > 0 and o.lots:
        l = o.lots[0]
        take = min(left, l[0])
        l[0] -= take
        left -= take
        if l[0] == 0:
            o.lots.popleft()


def old_osa_round_trips(path, core, model, day):
    out = []
    order_side, order_sym = {}, {}
    opens, shorts, levels, setup = {}, {}, {}, {}
    news = set()
    regime = "unknown"

    def record(sym, o, t, pnl, avg, short_side):
        r = TradeRecord(side="short" if short_side else "long", core=core, model=model, day=day, symbol=sym,
                        setup=o.setup or "unknown", entry_bucket=entry_bucket(o.first), price_band=price_band(avg),
                        gap_bucket="unknown", rvol_bucket="unknown", news="yes" if sym in news else "no",
                        regime=regime, entered=o.first, closed=t, hold_min=int((t - o.first) / 60), pnl=pnl,
                        source="old_osa")
        r.r_mult = r.pnl / (o.risk * float(o.bought)) if math.isfinite(o.risk) and o.risk > 0 else 0
        out.append(r)

    for e in json_io.read_jsonl(path)[0]:
        if not isinstance(e, dict):
            continue
        ev = _get(e, "event", "")
        if ev == "market_regime":
            regime = _get(e, "state", "unknown")
        elif ev == "entry_levels" and "levels" in e:
            levels[_get(e, "ticker", "")] = e["levels"]
        elif ev == "entry_mode" and isinstance(e.get("reads"), dict):
            setup[_get(e, "ticker", "")] = _get(e["reads"], "Entry_Style", "unknown")
        elif ev == "news_entry":
            news.add(_get(e, "ticker", ""))
        elif ev == "placed" and isinstance(e.get("intent"), dict):
            i = e["intent"]
            order_side[_get(i, "client_order_id", "")] = _get(i, "side", "")
            order_sym[_get(i, "client_order_id", "")] = _get(i, "ticker", "")
        elif ev == "status" and _get(e, "status", "") == "FILLED":
            oid = _get(e, "client_order_id", "")
            sym = _get(e, "ticker", order_sym.get(oid, ""))
            side = order_side.get(oid, "")
            q, p = _get(e, "filled_qty", 0.0), _get(e, "filled_price", 0.0)
            t = et_ts(_get(e, "time", ""))
            if not sym or not side or q <= 0 or p <= 0:
                continue
            sh = shorts.get(sym)
            if side == "SHORT" or (side == "BUY" and sh is not None and sh.lots):
                o = shorts.setdefault(sym, _Open())
                if side == "SHORT":
                    if not o.lots and o.bought == 0:
                        o.first = t
                        o.setup = setup.get(sym, "unknown")
                    o.lots.append([int(q), p, t])
                    o.bought += int(q)
                    o.proceeds += q * p
                else:
                    o.cost += q * p
                    _take(o, int(q))
                    if not o.lots and o.bought > 0:
                        record(sym, o, t, o.proceeds - o.cost, o.proceeds / float(o.bought), True)
                        shorts[sym] = _Open()
                continue
            o = opens.setdefault(sym, _Open())
            if side == "BUY":
                if not o.lots and o.bought == 0:
                    o.first = t
                    lv = levels.get(sym)
                    if isinstance(lv, dict):
                        b, s = _get(lv, "Buy_Start", 0.0), _get(lv, "Stop_Exit", 0.0)
                        if b > 0 and s > 0 and b > s:
                            o.risk = b - s
                    o.setup = setup.get(sym, "unknown")
                o.lots.append([int(q), p, t])
                o.bought += int(q)
                o.cost += q * p
            elif side == "SELL":
                o.proceeds += q * p
                _take(o, int(q))
                if not o.lots and o.bought > 0:
                    record(sym, o, t, o.proceeds - o.cost, o.cost / float(o.bought), False)
                    opens[sym] = _Open()
    return out
