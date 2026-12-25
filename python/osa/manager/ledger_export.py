# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""ledger_export: the stock project's trade ledgers, written from osa_prod's journals (file contract 39). OTT's
`ott compare` and osa_prod's own baseline (osa.cores.old_osa_ledger.old_osa_round_trips) read them:
  trading/webull/paper/<day>[_short].jsonl                     the registry's production core  # no-feeds-ok: a file path
  cores/<osa_core>/trading/webull/virtual/<day>[_short].jsonl  every other SIP / AI core       # no-feeds-ok: a file path
                                                               (its core.json osa_core folder)
under the output root. One writer per folder: the production core owns the paper folder; a folder several cores name
goes to the core whose own name it is, or to the only one; the others (and hold cores, and a non-production core with
osa_core "") write none.

Lines, in the stock project's key order and Python json.dumps text, times naive US Eastern like the journal's:
  {"time", "event": "placed", "intent": {"ticker", "leg", "side", "order_type", "quantity", "client_order_id",
    "limit_price", "stop_price", "combo_type", "combo_id", "purpose", "session"}, "order_id"[, "side": "short"]}
  {"time", "event": "status", "client_order_id", "ticker"[, "side": "short"], "status", "filled_qty" (cumulative),
    "filled_price" (the cumulative average), "order_id"}       FILLED / PARTIAL_FILLED, CANCELLED
A short (SHORT / COVER) order goes to <day>_short.jsonl, where a cover is a "BUY"; the long side goes to <day>.jsonl.
A day-end fill with no order (a SIP day ends flat) gets a MARKET placed line."""
import json
import math
import os
from dataclasses import dataclass

from osa.core import json_io
from osa.core.cnum import cround
from osa.core.types import dollars
from osa.settings.settings import is_hold_model

PAPER = "trading/webull/paper"         # no-feeds-ok: the stock project's ledger folder (a file path)
VIRTUAL = "/trading/webull/virtual"    # no-feeds-ok: the stock project's ledger folder (a file path)


def pyf(v):
    """A float the way Python's repr writes it (null when not finite)."""
    v = float(v)
    return repr(v) if math.isfinite(v) else "null"


def _str(s):
    return json.dumps(s)


def _px_or_null(p):
    return pyf(dollars(p)) if p > 0 else "null"


def _round4(x):
    return cround(x * 10000) / 10000


def _int(r, k, default=0):
    v = r.get(k, default)
    return v if isinstance(v, int) and not isinstance(v, bool) else default


def _text(r, k, default=""):
    v = r.get(k, default)
    return v if isinstance(v, str) else default


class _Ord:
    __slots__ = ("coid", "symbol", "side", "shorts", "qty", "cum", "cost", "done")

    def __init__(self):
        self.coid = self.symbol = self.side = ""
        self.shorts = False
        self.qty = self.cum = 0
        self.cost = 0.0     # filled shares x price, dollars
        self.done = False


def _leg_of(purpose, shorts):
    p = {"entry": "b", "target": "xt", "stop": "xs", "flatten": "f"}.get(purpose, "x")
    return ("s" if shorts else "") + p


@dataclass
class LedgerText:
    main: str = ""      # the two files' text ("" = no line)
    shorts: str = ""
    placed: int = 0
    status: int = 0


def ledger_from_journal(journal, day):
    """One day's journal records (in order) as ledger lines; day = YYYY-MM-DD (the client order ids' date)."""
    out = LedgerText()
    ymd = day[2:4] + day[5:7] + day[8:10] if len(day) == 10 else day
    orders = {}
    synthetic = 0

    def emit(o, line):
        if o.shorts:
            out.shorts += line + "\n"
        else:
            out.main += line + "\n"

    def placed(o, time, otype, qty, limit, stop, purpose):
        line = ('{"time": ' + _str(time) + ', "event": "placed", "intent": {"ticker": ' + _str(o.symbol) +
                ', "leg": ' + _str(_leg_of(purpose, o.shorts)) + ', "side": ' + _str(o.side) + ', "order_type": ' +
                _str(otype) + ', "quantity": ' + str(qty) + ', "client_order_id": ' + _str(o.coid) +
                ', "limit_price": ' + _px_or_null(limit) + ', "stop_price": ' + _px_or_null(stop) +
                ', "combo_type": "NORMAL", "combo_id": "", "purpose": ' + _str("entry" if purpose == "entry" else "exit") +
                ', "session": "CORE"}, "order_id": ' + _str("VIRT-" + o.coid) + (', "side": "short"' if o.shorts else "") + "}")
        emit(o, line)
        out.placed += 1

    def status(o, time, st):
        line = ('{"time": ' + _str(time) + ', "event": "status", "client_order_id": ' + _str(o.coid) + ', "ticker": ' +
                _str(o.symbol) + (', "side": "short"' if o.shorts else "") + ', "status": ' + _str(st) +
                ', "filled_qty": ' + pyf(o.cum) + ', "filled_price": ' +
                (pyf(_round4(o.cost / o.cum)) if o.cum > 0 else "null") + ', "order_id": ' + _str("VIRT-" + o.coid) + "}")
        emit(o, line)
        out.status += 1

    def make(symbol, side, oid, tag):
        o = _Ord()
        o.symbol = symbol
        o.shorts = side in ("SHORT", "COVER")
        o.side = "BUY" if side == "COVER" else side
        o.coid = "osa" + ymd + symbol + tag + str(oid)
        return o

    for r in journal:
        if not isinstance(r, dict):
            continue
        typ, time = _text(r, "type"), _text(r, "time")
        if typ == "order":
            oid = _int(r, "id")
            purpose = _text(r, "purpose", "entry")
            o = make(_text(r, "symbol"), _text(r, "side"), oid, _leg_of(purpose, False))
            o.qty = _int(r, "qty")
            ot = _text(r, "otype", "LIMIT")
            placed(o, time, "STOP_LOSS" if ot == "STOP" else ot, o.qty, _int(r, "limit"), _int(r, "stop"), purpose)
            orders[oid] = o
        elif typ == "fill":
            oid = _int(r, "id")
            q, p = _int(r, "qty"), _int(r, "price")
            o = orders.get(oid)
            if oid == 0 or o is None:   # a day-end fill with no order: its own MARKET order, filled at once
                synthetic += 1
                o = make(_text(r, "symbol"), _text(r, "side"), synthetic, "e")
                o.qty = q
                placed(o, time, "MARKET", q, 0, 0, "flatten")
                o.cum = q
                o.cost = dollars(p) * q
                o.done = True
                status(o, time, "FILLED")
                continue
            o.cum += q
            o.cost += dollars(p) * q
            o.done = o.cum >= o.qty
            status(o, time, "FILLED" if o.done else "PARTIAL_FILLED")
        elif typ == "cancel":
            o = orders.get(_int(r, "id"))
            if o is None or o.done:
                continue
            o.done = True
            status(o, time, "CANCELLED")
    return out


def ledger_folders(cores, production):
    """{core name: CoreConfig} -> ({core: folder relative to the output root}, notes on the cores left out)."""
    out, notes, by_folder = {}, [], {}
    for name in sorted(cores):
        c = cores[name]
        if is_hold_model(c.model):
            continue
        if name == production:
            by_folder.setdefault(PAPER, []).append(name)
            continue
        if not c.osa_core:
            notes.append(name + ': osa_core "" is the production root\'s; no ledger (only the production core writes it)')
            continue
        by_folder.setdefault("cores/" + c.osa_core + VIRTUAL, []).append(name)
    for folder in sorted(by_folder):
        names = by_folder[folder]
        pick = ""
        if folder == PAPER:
            pick = production
        elif len(names) == 1:
            pick = names[0]
        else:
            for n in names:
                if folder == "cores/" + n + VIRTUAL:
                    pick = n
        for n in names:
            if n != pick:
                notes.append("%s: %s is written by %s" % (n, folder, pick or "no core (several name it)"))
        if pick:
            out[pick] = folder
    return out, notes


def write_ledger(journal_path, root, folder, day):
    """Rewrite <root>/<folder>/<day>.jsonl and <day>_short.jsonl from the journal file (atomic, only the files that
    changed). -> (ok, why)."""
    t = ledger_from_journal(json_io.read_jsonl(journal_path)[0], day)
    ok, why = True, ""
    for fname, text in ((day + ".jsonl", t.main), (day + "_short.jsonl", t.shorts)):
        path = os.path.join(root, folder, fname)
        old = json_io.read_text(path)
        if not text and old is None:
            continue
        if old is not None and old == text:
            continue
        w, e = json_io.atomic_write(path, text)
        if not w:
            ok, why = False, e
    return ok, why
