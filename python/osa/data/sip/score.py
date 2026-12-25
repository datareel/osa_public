# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""score: one row per analyzed stock: the model part (analyze.py) on the run's daily bars and the profile / news
inputs, then the run's own columns (news sources, age and rating, earnings, the screener's Company / Sector /
Industry when the profile has none, Pre_Score, Source, Gainer_Change, TAM_Report)."""
import math

from osa.data.sip import analyze as model
from osa.data.sip.base import NAN, is_num, jbool, jstr, loads, read_json


class RunBars:
    """bars.jsonl: the bars the run read, by request (symbol, period, interval)."""

    def __init__(self):
        self.daily = {}      # "SYM|period|interval" -> model.Bars
        self.minute = {}     # -> [line dicts]
        self.errors = {}

    def load(self, d):
        """"" or why."""
        try:
            fh = open(d + "/bars.jsonl", "rb")
        except OSError:
            return "cannot read " + d + "/bars.jsonl"

        def num(j, k):
            v = j.get(k)
            return float(v) if is_num(v) else NAN
        with fh:
            for raw in fh:
                line = raw.decode("utf-8", "surrogateescape").rstrip("\n")
                if not line:
                    continue
                try:
                    j = loads(line)
                except ValueError:
                    continue
                if not isinstance(j, dict):
                    continue
                key = jstr(j, "s") + "|" + jstr(j, "p") + "|" + jstr(j, "i")
                if jstr(j, "k") == "d":
                    b = self.daily.get(key)
                    if b is None:
                        b = self.daily[key] = model.Bars()
                    b.push(jstr(j, "d"), num(j, "o"), num(j, "h"), num(j, "l"), num(j, "c"), num(j, "v"))
                else:
                    self.minute.setdefault(key, []).append(j)
        e, _ = read_json(d + "/bar_errors.json")
        self.errors = e if isinstance(e, dict) else {}
        return ""


def osacore_f(r, k):
    v = r.get(k)
    if not is_num(v):
        return None
    v = float(v)
    return v if math.isfinite(v) else None


def nan_null(v):
    return float(v) if math.isfinite(v) else None


def _llround(x):
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


def score_types(row):
    """the score parts with the Python run's types: a step's points are the int of its list, a missed step 0.0"""
    def as_int(k):
        if is_num(row.get(k)):
            row[k] = _llround(float(row[k]))
    for k in ("Score_Catalyst", "Score_SAR", "Score_MACD", "Score_Trend", "Score_Breakout"):
        as_int(k)
    for k in ("Score_Volume", "Score_Move", "Score_Range"):
        if is_num(row.get(k)) and float(row[k]) != 0:
            as_int(k)
    spf = osacore_f(row, "Short_Percent_Of_Float")
    if spf is not None and spf >= 0.10 and is_num(row.get("Score_Squeeze")) and float(row["Score_Squeeze"]) < 4:
        as_int("Score_Squeeze")


def score_row(sym, inp, bars, inputs, sel, p, now_ns, now_wall_ns):
    """(row, "") or (None, why)."""
    period = jstr(inp.settings, "history", "1y")
    b = bars.daily.get(sym + "|" + period + "|1d")
    if b is None:
        e = bars.errors.get(sym)
        k = period + "|1d|0"
        if isinstance(e, dict) and k in e:
            return None, e[k] if isinstance(e[k], str) else str(e[k])
        return None, "no daily bars"
    if b.size() < p.min_bars:
        return None, "only %d bars returned, need at least %d" % (b.size(), p.min_bars)
    entry = inputs.get(sym, {}) if isinstance(inputs, dict) else {}
    if not isinstance(entry, dict):
        entry = {}
    ti = model.Inputs.from_json(entry)
    mrow, why = model.analyze(sym, b, ti, p)
    if mrow is None:
        return None, why
    score_types(mrow)
    row = {}
    for k, v in mrow.items():
        row[k] = v
        if k == "Reasons":
            row["News_Sources"] = None
            row["News_Age_Min"] = None
            row["News_Rating"] = None
    row["News_Sources"] = jstr(entry, "news_sources")
    nn = entry.get("news_newest_ns")
    naive = jbool(entry, "news_naive", False)
    ref = now_wall_ns if naive else now_ns
    if is_num(nn) and ref:
        sec = float(ref - int(nn)) / 1e9
        row["News_Age_Min"] = model.py_round(max(0.0, sec / 60), 1)
    else:
        row["News_Age_Min"] = None
    row["News_Rating"] = jstr(entry, "news_rating")
    row["Earnings_Timestamp"] = entry["earnings_ts"] if "earnings_ts" in entry else None
    se = sel.screened.get(sym)
    tab = None
    if se is not None:
        tab = inp.universe if se.origin == "universe" else inp.gainers if se.origin == "gainers" else None
    for k in ("Company", "Sector", "Industry"):
        v = row.get(k)
        empty = k not in row or v is None or (isinstance(v, str) and not v)
        if empty and tab is not None and se.row >= 0:
            c = tab.cell(se.row, k)
            if c:
                row[k] = c
    row["Pre_Score"] = nan_null(tab.num(se.row, "Pre_Score")) if (tab is not None and se.row >= 0) else None
    source = se.source if se is not None else ""
    if not source and se is not None and se.origin == "universe":
        row["Source"] = None
    else:
        row["Source"] = source or "Requested"
    row["Gainer_Change"] = nan_null(se.gainer_change) if se is not None else None
    row["TAM_Report"] = jstr(entry, "tam_report")
    return row, ""


def params_from_settings(st):
    p = model.Params()
    j = {}
    mp = st.get("model_params")
    if isinstance(mp, dict):
        for k, v in mp.items():
            if k != "sip":
                j[k] = v
    for k in ("fresh_bars", "min_score", "min_bars", "daytrade_lookback"):
        if is_num(st.get(k)):
            j[k] = st[k]
    p.load(j)
    return p
