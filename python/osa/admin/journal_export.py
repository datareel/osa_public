# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa journal export (A422), the twin of the engine's admin/journal_export: a day's trades as a Word file, or one
packet per trade (--packets). Read only on the cores' files."""
import os

from osa.admin.docx import Docx
from osa.core import json_io
from osa.gui.model import day_folder, list_cores, money, num, read_day_trades

GREEN, RED, GREY = "00803C", "C00000", "808080"


def _clock_of(t, day):   # the day itself: only the time
    return t[11:19] if t.startswith(day) and len(t) >= 19 else t


def _of_day(t, day):
    return t.startswith(day)


def _field(r, k):
    v = r.get(k) if isinstance(r, dict) else None
    return v if isinstance(v, str) else ""


class ExportOptions:
    def __init__(self, data="", day="", core="", out_dir="", packets=False):
        self.data, self.day, self.core, self.out_dir, self.packets = data, day, core, out_dir, packets


class _Section:
    def __init__(self, core):
        self.core = core
        self.trips, self.fills, self.raw = [], [], []
        self.refused = {}


def journal_export(o, out):
    """0 written, 2 nothing traded that day, 1 an error."""
    cores = list_cores(o.data)
    if o.core:
        if o.core not in cores:
            out.write("no core %s\n" % o.core)
            return 1
        cores = [o.core]
    root = o.out_dir or o.data + "/journal_exports"
    sections = []
    for c in cores:
        hold_dir, day_dir = o.data + "/cores/" + c + "/hold", day_folder(o.data, c, o.day)
        hold = os.path.exists(hold_dir + "/journal.jsonl")
        d = hold_dir if hold else day_dir
        s = _Section(c)
        t = read_day_trades(d, hold)
        s.fills = [f for f in t.fills if _of_day(f.time, o.day)]
        # a hold core's journal is every day's: the trips that traded on this one
        s.trips = [x for x in t.trips if not hold or _of_day(x.opened, o.day) or _of_day(x.closed, o.day)]
        for r in json_io.read_jsonl(d + "/journal.jsonl")[0]:
            if not isinstance(r, dict):
                continue
            if not _of_day(_field(r, "time"), o.day) and _field(r, "type") != "carry_in":
                continue
            if _field(r, "type") == "refused":
                k = _field(r, "reason")
                s.refused[k] = s.refused.get(k, 0) + 1
            s.raw.append(r)
        if s.fills or s.trips:
            sections.append(s)
    if not sections:
        out.write("nothing traded on %s\n" % o.day)
        return 2
    if o.packets:
        n = 0
        d = root + "/packets/" + o.day
        os.makedirs(d, exist_ok=True)
        for s in sections:
            used = {}
            decisions = json_io.read_jsonl(day_folder(o.data, s.core, o.day) + "/decisions.jsonl")[0]
            for t in s.trips:
                p = {"schema": "trade_packet/1", "day": o.day, "core": s.core, "symbol": t.symbol,
                     "side": getattr(t, "side", "long"), "opened": t.opened, "closed": t.closed, "exit": t.exit,
                     "shares": t.shares, "avg_buy": float(t.avg_buy), "avg_sell": float(t.avg_sell),
                     "pnl": float(t.pnl), "open": t.open,
                     "journal": [r for r in s.raw if _field(r, "symbol") == t.symbol],
                     "decisions": [r for r in decisions if _field(r, "symbol") == t.symbol]}
                hm = (t.opened[11:13] + t.opened[14:16]) if len(t.opened) >= 16 and t.opened[10] == "T" else "carried"
                name = s.core + "_" + t.symbol + "_" + hm
                used[name] = used.get(name, 0) + 1
                if used[name] > 1:
                    name += "_%d" % used[name]
                ok, why = json_io.atomic_write(d + "/" + name + ".json", json_io.dump1(p) + "\n")
                if not ok:
                    out.write("cannot write %s/%s.json: %s\n" % (d, name, why))
                    return 1
                n += 1
        out.write("%d trade packets\nOUTPUT %s\n" % (n, os.path.abspath(d)))
        return 0
    doc = Docx()
    doc.heading("Trade journal " + o.day, 1)
    summary = []
    for s in sections:
        net, w, lo, opn = 0.0, 0, 0, 0
        for t in s.trips:
            if t.open:
                opn += 1
            elif t.pnl > 0:
                w += 1
            else:
                lo += 1
            if not t.open:
                net += t.pnl
        summary.append([(s.core, ""), (str(w + lo), ""), (str(w), ""), (str(lo), ""),
                        (num(100.0 * w / (w + lo), 0) + "%" if w + lo else "-", ""),
                        (money(net), RED if net < 0 else GREEN), (str(opn), ""), (str(len(s.fills)), "")])
    doc.table(["Core", "Closed trips", "Winners", "Losers", "Win rate", "P&L of closed trips", "Still open", "Fills"],
              summary, [3, 2, 2, 2, 2, 3, 2, 2])
    for s in sections:
        doc.heading(s.core, 1)
        if s.trips:
            doc.heading("Round trips", 2)
            rows = []
            for t in s.trips:
                color = GREY if t.open else RED if t.pnl < 0 else GREEN
                rows.append([(t.symbol, ""), (getattr(t, "side", "long"), ""), (_clock_of(t.opened, o.day), ""),
                             ("open" if t.open else _clock_of(t.closed, o.day), ""), (str(t.shares), ""),
                             (num(t.avg_buy, 4) if t.avg_buy > 0 else "-", ""),
                             (num(t.avg_sell, 4) if t.avg_sell > 0 else "-", ""), (t.exit, ""),
                             ("-" if t.open and t.pnl == 0 else money(t.pnl), color)])
            doc.table(["Symbol", "Side", "Opened", "Closed", "Shares", "Bought at", "Sold at", "Exit", "P&L"], rows,
                      [2, 1, 3, 3, 2, 2, 2, 2, 2])
        if s.fills:
            doc.heading("Fills", 2)
            rows = [[(_clock_of(f.time, o.day), ""), (f.symbol, ""), (f.side, ""), (str(f.qty), ""),
                     (num(f.price, 4), ""), (f.purpose, ""), (f.tag, "")] for f in s.fills]
            doc.table(["Time", "Symbol", "Side", "Shares", "Price", "Purpose", "Tag"], rows, [2, 2, 1, 2, 2, 2, 2])
        if s.refused:
            doc.heading("Entries refused by the risk rules", 2)
            v = sorted(((n, k) for k, n in s.refused.items()), reverse=True)[:20]
            doc.table(["Times", "Reason"], [[(str(n), ""), (k, "")] for n, k in v], [1, 9])
    os.makedirs(root, exist_ok=True)
    path = root + "/journal_" + o.day + "_" + (o.core or "all") + ".docx"
    try:
        tmp = path + ".tmp%d" % os.getpid()
        with open(tmp, "wb") as f:
            f.write(doc.bytes())
        os.replace(tmp, path)
    except OSError as e:
        out.write("cannot write %s: %s\n" % (path, e))
        return 1
    out.write("OUTPUT %s\n" % os.path.abspath(path))
    return 0


def main_journal(args, data, now, out, err):
    """argv after `osa journal`: export --day D [--core NAME] [--packets] [--out DIR]"""
    from osa.calendar import market as cal
    use = "usage: osa journal export --day D [--core NAME] [--packets] [--out DIR]\n"
    if not args or args[0] != "export":
        err.write(use)
        return 64
    o = ExportOptions(data=data)
    i = 1
    while i < len(args):
        a = args[i]
        if a == "--packets":
            o.packets = True
            i += 1
        elif a in ("--day", "--core", "--out") and i + 1 < len(args):
            setattr(o, {"--day": "day", "--core": "core", "--out": "out_dir"}[a], args[i + 1])
            i += 2
        else:
            err.write(use)
            return 64
    if not o.day or cal.parse_date(o.day) is None:
        err.write(use)
        return 64
    return journal_export(o, out)
