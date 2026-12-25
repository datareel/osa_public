# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""prod_review: the daily production review's day checks, read only: every refused entry of the day by reason, and
the journal against the broker (the books rebuilt from journal.jsonl against what the broker says it holds; for the
virtual broker, the journal's end-of-day "snapshot" record)."""
import math
import os

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.cnum import cround, jvalue
from osa.core.types import dollars


def _alnum(c):
    return c.isascii() and c.isalnum()


def _digit(c):
    return "0" <= c <= "9"


def refusal_kind(symbol, reason):
    """A408: one line per kind of reason. The text after the first "; " says how the row was adjusted, not why it was
    refused, and the row's own numbers and ticker made every refusal its own reason: the ticker becomes "(ticker)"
    and each number "N"."""
    s = reason.split("; ", 1)[0]
    o = []
    i = 0
    while i < len(s):
        word = i == 0 or not _alnum(s[i - 1])
        if word and symbol and s.startswith(symbol, i) and \
                (i + len(symbol) == len(s) or not _alnum(s[i + len(symbol)])):
            o.append("(ticker)")
            i += len(symbol)
        elif word and _digit(s[i]):
            e = i
            while e < len(s) and (_digit(s[e]) or (s[e] in ".," and e + 1 < len(s) and _digit(s[e + 1]))):
                e += 1
            o.append("N")
            i = e
        else:
            o.append(s[i])
            i += 1
    return "".join(o) or "(no reason given)"


def refused_by_reason(folder):
    """{reason kind: count} of the day's refused entries, each (symbol, kind) once (A408)"""
    seen = set()
    for r in json_io.read_jsonl(folder + "/journal.jsonl")[0]:
        if isinstance(r, dict) and r.get("type", "") == "refused" and r.get("purpose", "") == "entry":
            sym = jvalue(r, "symbol", "")
            seen.add((sym, refusal_kind(sym, jvalue(r, "reason", ""))))
    for r in json_io.read_jsonl(folder + "/decisions.jsonl")[0]:
        if isinstance(r, dict) and r.get("result", "") == "refused":
            sym = jvalue(r, "symbol", "")
            seen.add((sym, refusal_kind(sym, jvalue(r, "why", ""))))
    out = {}
    for _, k in sorted(seen):
        out[k] = out.get(k, 0) + 1   # tickers refused for it, each counted once
    return dict(sorted(out.items()))


class BrokerBooks:
    def __init__(self):
        self.have = False
        self.source = ""
        self.realized = 0.0
        self.closed = -1
        self.open_orders = 0
        self.positions = {}
        self.note = ""


class VirtualSnapshotReader:
    """The virtual broker: the end-of-day "snapshot" record of the day's journal"""

    def read(self, folder, core, day):
        b = BrokerBooks()
        b.source = "virtual snapshot"
        snap = None
        for r in json_io.read_jsonl(folder + "/journal.jsonl")[0]:
            if isinstance(r, dict) and r.get("type", "") == "snapshot":
                snap = r
        if snap is None:
            b.note = "no end-of-day snapshot yet (day in progress)"
            return b
        b.have = True
        b.realized = dollars(jvalue(snap, "realized", 0))
        b.closed = jvalue(snap, "closed", -1)
        for key, sign in (("positions", 1), ("shorts", -1)):
            if isinstance(snap.get(key), dict):
                for sym, v in snap[key].items():
                    if isinstance(v, dict):
                        b.positions[sym] = b.positions.get(sym, 0) + sign * jvalue(v, "qty", 0)
        return b


def filter_values(prod_data, day):
    """What each core's filters saved or cost on `day`, from the learning tables
    (<prod_data>/learning/refused_value_by_day.csv, written by the learning job; docs/learning_db.md): {core: {saved_r,
    saved_n, cost_r, cost_n}}, saved_r the R the "saved" filters avoided (above 0), cost_r the R the "cost" filters
    missed, *_n their scored entries. None without the file; {} when it has no row of that day (the learning job runs
    at 20:50, after the day end's report)."""
    try:
        with open(os.path.join(prod_data, "learning", "refused_value_by_day.csv"), encoding="utf-8", errors="replace") as f:
            lines = f.read().split("\n")
    except OSError:
        return None
    out = {}
    for line in lines[1:]:   # day,core,reason,refused,scored,sum_r,avg_r,sum_dollars,verdict
        line = line.rstrip("\r")
        if not line.startswith(day + ","):
            continue
        # the day and the core hold no comma; the reason may be quoted, so the last six cells are read from the end
        c = line.find(",", len(day) + 1)
        if c < 0:
            continue
        # from the comma after the core, as the engine walks back to it: a row one cell short still reads its last six
        tail = line[c:].rsplit(",", 6)[1:]
        if len(tail) < 6:
            continue
        tail.reverse()
        core, verdict = line[len(day) + 1:c], tail[0]
        x = out.setdefault(core, {"saved_r": 0.0, "saved_n": 0, "cost_r": 0.0, "cost_n": 0})
        sm, scored = _atof(tail[3]), _atoi(tail[4])
        if verdict == "saved":
            x["saved_r"] -= sm
            x["saved_n"] += scored
        elif verdict == "cost":
            x["cost_r"] += sm
            x["cost_n"] += scored
    return out


def _atof(s):
    try:
        return float(s)
    except ValueError:
        return 0.0


def _atoi(s):
    try:
        return int(s)
    except ValueError:
        return 0


def filter_line(v):
    """e.g. "filters: saved 3.00 R (4), cost 1.50 R (2)"."""
    return "filters: saved %.2f R (%d), cost %.2f R (%d)" % (v.get("saved_r", 0.0), v.get("saved_n", 0),
                                                             v.get("cost_r", 0.0), v.get("cost_n", 0))


def _books_json(realized, closed, open_orders, pos):
    return {"realized": cround(realized * 100) / 100, "closed": closed, "open_orders": open_orders,
            "positions": dict(sorted(pos.items()))}


def _num(v):
    return json_io.dumps(float(v))


def reconcile_day(folder, core, day, broker):
    """{ok, source, journal {realized, closed, open_orders, positions}, broker {...}, differences [text]}"""
    from osa.settings.settings import CoreConfig
    from osa.trading.session import Session
    cfg = CoreConfig()
    cfg.name = core
    s = Session(cfg, folder, cal.parse_date(day) or cal.Date(0, 0, 0))
    out = {"ok": True, "differences": []}
    rec = s.recover()
    if not rec:
        out["ok"] = False
        out["differences"].append("the journal cannot be rebuilt: " + rec.why)
        return out
    st = s.day_state()
    jp = {}
    for sym, p in st.positions.items():
        if p.qty > 0:
            jp[sym] = jp.get(sym, 0) + p.qty
    for sym, p in st.shorts.items():
        if p.qty > 0:
            jp[sym] = jp.get(sym, 0) - p.qty
    jr = dollars(st.realized)
    jc = len(st.closed)
    jo = len(s.open_orders())
    out["journal"] = _books_json(jr, jc, jo, jp)
    b = broker.read(folder, core, day)
    out["source"] = b.source
    if not b.have:
        out["broker"] = None
        out["note"] = b.note or "no broker state"
        return out
    out["broker"] = _books_json(b.realized, b.closed, b.open_orders, b.positions)

    def diff(t):
        out["ok"] = False
        out["differences"].append(t)
    if math.fabs(jr - b.realized) > 0.005:
        diff("realized: journal " + _num(jr) + " vs broker " + _num(b.realized))
    if b.closed >= 0 and b.closed != jc:
        diff("round trips: journal %d vs broker %d" % (jc, b.closed))
    if jo != b.open_orders:
        diff("open orders: journal %d vs broker %d" % (jo, b.open_orders))
    for x in sorted(set(jp) | set(b.positions)):
        a, c = jp.get(x, 0), b.positions.get(x, 0)
        if a != c:
            diff("%s: journal %d shares vs broker %d" % (x, a, c))
    sm, _ = json_io.read_json(folder + "/summary.json")
    if isinstance(sm, dict):
        sr = jvalue(sm, "realized", 0.0)
        if math.fabs(sr - jr) > 0.005:
            diff("summary.json realized " + _num(sr) + " vs journal " + _num(jr))
        if jvalue(sm, "round_trips", jc) != jc:
            diff("summary.json round trips %d vs journal %d" % (jvalue(sm, "round_trips", 0), jc))
    return out
