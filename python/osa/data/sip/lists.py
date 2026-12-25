# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""lists: from the scored rows to the day trade lists: mark_news_hot, mark_pick, the results frame (sorted by
SIP_Score, then Ticker), the intraday bars as the run read them (bars_source yahoo | auto | finviz)."""
from osa.data.sip import analyze as model
from osa.data.sip.base import fk, frame_from_lines, frame_records, get, jnum, jstr, rstr, truthy
from osa.data.sip.daytrade import NEWS_SCORES
from osa.data.sip.score import score_types
from osa.data.sip.select import hot_rating


def mark_news_hot(row, entries):
    """the stock's strongest hot entry (newest first on ties)"""
    best, bs, bp = None, -1, ""
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict) or "symbol" not in e or e["symbol"] != get(row, "Ticker"):
            continue
        sc = abs(NEWS_SCORES.get(hot_rating(e), 0))
        p = e.get("published")
        pub = p if (truthy(p) and isinstance(p, str)) else ""
        if best is None or sc > bs or (sc == bs and pub > bp):
            best, bs, bp = e, sc, pub
    if best is None:
        return
    row["News_Hot_Rating"] = hot_rating(best)
    row["News_Hot_Title"] = best.get("title", "")
    row["News_Hot_Time"] = best.get("published", "")
    row["News_Hot_Rule"] = best.get("rule", "")


def mark_pick(row, picks):
    for p in picks:
        if jstr(p, "ticker") != rstr(row, "Ticker"):
            continue
        sf, pr = jnum(p, "size_factor", 1.0), jnum(p, "priority", 0.0)
        row["Pick_Id"] = jstr(p, "id")
        row["Pick_Source"] = jstr(p, "source")
        row["Pick_Reason"] = jstr(p, "reason")
        row["Pick_Size_Factor"] = sf if sf != 0 else 1.0
        row["Pick_Priority"] = pr
        return


def results_rows(rows):
    rows = frame_records(rows)

    def key(r):
        x = fk(r, "SIP_Score")
        return (0, -x, rstr(r, "Ticker")) if x is not None else (1, 0.0, rstr(r, "Ticker"))
    rows.sort(key=key)
    return rows


class BarsReader:
    def __init__(self, bars, sources, mode, period, interval, inputs=None, params=None, daily_period="1y"):
        self.bars = bars
        self.sources = sources if isinstance(sources, dict) else {}
        self.mode, self.period, self.interval = mode, period, interval
        self.inputs, self.params, self.daily_period = inputs, params, daily_period

    def reanalyze(self, sym, pb):
        """the model part of the row on the daily bars plus today's provisional bar, or None when the daily bars
        already reach that day"""
        if self.inputs is None or self.params is None:
            return None
        b0 = self.bars.daily.get(sym + "|" + self.daily_period + "|1d")
        if b0 is None or b0.size() == 0 or b0.date[-1] >= pb.date:
            return None
        b = b0.copy()
        b.push(pb.date, pb.o, pb.h, pb.l, pb.c, pb.v)
        entry = self.inputs.get(sym, {}) if isinstance(self.inputs, dict) else {}
        row, _ = model.analyze(sym, b, model.Inputs.from_json(entry if isinstance(entry, dict) else {}), self.params)
        if row is None:
            return None
        score_types(row)
        for k in ("Ticker", "Company", "Sector", "Industry"):
            row.pop(k, None)
        return row

    def __call__(self, sym):
        """(has bars, frame, source, extrapolated)"""
        key = sym + "|" + self.period + "|" + self.interval
        answered = key in self.sources
        if self.mode in ("yahoo", "auto"):
            if answered:
                lines = self.bars.minute.get(key)
                fr = frame_from_lines(lines) if lines is not None else []
                if fr:
                    s = self.sources[key]
                    return True, fr, (s if truthy(s) else "yahoo"), False
                if self.mode == "yahoo":
                    return True, fr, "yahoo", False
            elif self.mode == "yahoo":
                return False, [], "", False
        fkey = sym + "|finviz|" + self.interval
        lines = self.bars.minute.get(fkey)
        fr = frame_from_lines(lines) if lines is not None else []
        source = "finviz"
        if fr and isinstance(self.sources.get(fkey), str):
            source = self.sources[fkey]
        return True, fr, source, source == "finviz (extrapolated)"


def strip_private(r):
    for k in [k for k in r if k.startswith("_")]:
        del r[k]
