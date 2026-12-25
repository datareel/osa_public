# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""screens: the SIP run's screens, the run inputs folder's universe.csv and gainers.csv (+ _dtypes.json), as pandas
writes them.

  universe  the screener's universe: the four screener tables the market_screener job saved
            (var/stock_market_data/finvizelite_{overview,technical,performance,ownership}_stock_table_*.csv, at most
            finviz_max_age hours old), joined by ticker (an outer merge, tickers sorted), Source "Finviz", plus the
            movers screen's new tickers. The gather never asks for the four tables itself (one poller: the
            market_screener job). No fresh table: the screener chain's universe file (var/osa_screener/universe.csv,
            the backup rows). Then the pre-screen (price band, average volume, no ETF, Pre_Score, best first).
  gainers   regular and pre-market: one shared export for the movers and the gainers screens (each table once per
            exchange at the looser filters, each screen's own filters applied per exchange); after hours: the
            after-hours export. The gainers scan's rows (the market_gainers job's scan file) are merged in (a bigger
            scan move wins on a shared ticker, then the scan-only rows).
The exports go through the screener provider chain (service sip_screens): the paid table export first; when it does
not answer, the free day_gainers screen gives the gainers rows. Numbers are read as pandas reads them
(pandas_xstrtod) and written as repr, so the files are byte for byte the reference engine's on the same answers.

A frame is a DFrame: the column order and the rows (dicts: column -> text, a number, or None for NaN / missing).
Nothing here reads the network: an Exporter is a function given by the caller (the saved answers)."""
import math
import os
import re
import time

from osa.core import pandas_csv

from .pnum import NAN, pandas_xstrtod

_WS = " \t\r\n\f\v"
INF = float("inf")


class ScreenError(Exception):
    """a screen that could not be built (the engine's runtime_error)"""


class DFrame:
    def __init__(self, cols=None, rows=None):
        self.cols = list(cols or [])
        self.rows = list(rows or [])

    def has(self, c):
        return c in self.cols

    def add_col(self, c):
        if c not in self.cols:
            self.cols.append(c)

    def copy(self):
        return DFrame(self.cols, [dict(r) for r in self.rows])


class RawTable:
    """an export or a saved table as text rows, "No." left out"""

    def __init__(self, cols=None, rows=None):
        self.cols = list(cols or [])
        self.rows = list(rows or [])


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def cnum(r, c):
    """NaN when missing or not a number"""
    v = r.get(c) if isinstance(r, dict) else None
    return float(v) if _is_num(v) else NAN


def cstr(r, c):
    v = r.get(c) if isinstance(r, dict) else None
    return v if isinstance(v, str) else ""


def nj(v):
    return None if v != v else v


def isnan(x):
    return x != x


def fdiv(a, b):
    """C double division (x / 0 is inf or NaN)"""
    if b == 0:
        if a == 0 or isnan(a) or isnan(b):
            return NAN
        return math.copysign(INF, a) * math.copysign(1.0, b)
    return a / b


def trim(s):
    return s.strip(_WS)


def upper(s):
    return "".join(chr(ord(c) - 32) if "a" <= c <= "z" else c for c in s)


def lower(s):
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)


def _strtod_whole(s):
    """C strtod that must use the whole text; NaN when it does not"""
    from .pnum import _strtod_all
    v = _strtod_all(s)
    return NAN if v is None else v


def to_numeric(t):
    """pd.to_numeric(errors='coerce') of a CSV field"""
    s = trim(t)
    if not s:
        return NAN
    return _strtod_whole(s)


UNIT_SCALE = {"Market Cap": 1e6, "Shares Outstanding": 1e6, "Shares Float": 1e6, "Average Volume": 1e3}
COLUMNS = {
    "Ticker": "Ticker", "Company": "Company", "Sector": "Sector", "Industry": "Industry", "Country": "Country",
    "Market Cap": "Market_Cap", "P/E": "PE", "Price": "Price", "Change": "Change", "Change %": "Change",
    "Volume": "Volume", "Avg Volume": "Avg_Volume", "Rel Volume": "Rel_Volume", "Gap": "Gap", "ATR": "ATR",
    "RSI": "RSI", "SMA20": "SMA20_Dist", "SMA50": "SMA50_Dist", "SMA200": "SMA200_Dist", "52W High": "High52_Dist",
    "52W Low": "Low52_Dist", "Change from Open": "Change_From_Open", "Change from Open %": "Change_From_Open",
    "Beta": "Beta", "Float": "Float", "Outstanding": "Outstanding", "Short Float": "Short_Float",
    "Short Ratio": "Short_Ratio", "Insider Own": "Insider_Own", "Inst Own": "Inst_Own", "Perf Week": "Perf_Week",
    "Perf Month": "Perf_Month", "Volatility W": "Volatility_W", "Volatility M": "Volatility_M", "Recom": "Recom",
    "Average Volume": "Avg_Volume", "Relative Volume": "Rel_Volume", "Average True Range": "ATR",
    "52-Week High": "High52_Dist", "52-Week Low": "Low52_Dist", "Shares Outstanding": "Outstanding",
    "Shares Float": "Float", "Insider Ownership": "Insider_Own", "Institutional Ownership": "Inst_Own",
    "Performance (Week)": "Perf_Week", "Performance (Month)": "Perf_Month", "Volatility (Week)": "Volatility_W",
    "Volatility (Month)": "Volatility_M"}
TEXT_COLS = ("Ticker", "Company", "Sector", "Industry", "Country")
EXCHANGES = ("NASDAQ", "NYSE", "AMEX")
_TICK = re.compile(r"[A-Z0-9][A-Z0-9.\-=^]{0,19}")


class Settings:
    """the run's settings record"""

    def __init__(self, st):
        self.st = st if isinstance(st, dict) else {}

    def num(self, k, d):
        v = self.st.get(k)
        return float(v) if _is_num(v) else d

    def flag(self, k, d):
        v = self.st.get(k)
        return v if isinstance(v, bool) else d

    def text(self, k, d):
        v = self.st.get(k)
        return v if isinstance(v, str) else d

    def tables(self):
        t = [x for x in self.st.get("finviz_tables", []) if isinstance(x, str)] \
            if isinstance(self.st.get("finviz_tables"), list) else []
        return t or ["overview", "technical", "performance", "ownership"]


def csv_rows(text):
    """a CSV as text fields (quotes, doubled quotes, \\r dropped, empty lines skipped)"""
    out, rec, f = [], [], []
    q = anyc = False
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if q:
            if ch == '"':
                if i + 1 < n and text[i + 1] == '"':
                    f.append('"')
                    i += 1
                else:
                    q = False
            else:
                f.append(ch)
            i += 1
            continue
        if ch == '"':
            q = anyc = True
        elif ch == ",":
            rec.append("".join(f))
            f = []
            anyc = True
        elif ch == "\r":
            pass
        elif ch == "\n":
            rec.append("".join(f))
            f = []
            if not (len(rec) == 1 and rec[0] == ""):
                out.append(rec)
            rec, anyc = [], False
        else:
            f.append(ch)
            anyc = True
        i += 1
    if anyc or f or rec:
        rec.append("".join(f))
        out.append(rec)
    return out


def parse_number(t):
    """universe.parse_number: "12.5%", "1.2M", "$3", "-" -> NaN"""
    o = "".join(c for c in trim(t) if c not in ",$")
    if o in ("", "-", "--", "N/A", "NA", "nan", "NaN", "None"):
        return NAN
    scale = 1.0
    if o[-1] == "%":
        o, scale = o[:-1], 0.01
    elif o[-1] in "KMBT":
        scale = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[o[-1]]
        o = o[:-1]
    return _strtod_whole(o) * scale


def raw_from_text(text):
    """(RawTable, "") or (None, why); the header must hold Ticker"""
    o = 1 if text.startswith("﻿") else 0
    body = text[o:]
    if not trim(body):
        return None, "empty Finviz export (no header row)"
    rows = csv_rows(body)
    if not rows or "Ticker" not in rows[0]:
        return None, "no table in the export (check the auth token, subscription or filters)"
    t = RawTable(rows[0], rows[1:])
    if "No." in t.cols:
        k = t.cols.index("No.")
        del t.cols[k]
        for r in t.rows:
            if k < len(r):
                del r[k]
    return t, ""


def _numeric_cols(t):
    numeric = [True] * len(t.cols)
    for i in range(len(t.cols)):
        for r in t.rows:
            c = r[i] if i < len(r) else ""
            if c and isnan(pandas_xstrtod(c)):
                numeric[i] = False
                break
    return numeric


def normalize(t, scale_raw):
    """the export's column names -> the engine's, text columns as text (Ticker upper case), numbers as pandas reads
    them (scale_raw: Market Cap / Shares x 1e6, Average Volume x 1e3, as an export comes), bad / repeated tickers out"""
    f = DFrame()
    keep, seen = [], set()
    for i, c in enumerate(t.cols):
        name = COLUMNS.get(c)
        if name is None or name in seen:
            continue
        seen.add(name)
        keep.append((i, name))
        f.cols.append(name)
    if "Ticker" not in seen:
        f.cols = ["Ticker"]
        return f
    numeric = _numeric_cols(t)
    tickers = set()
    for r in t.rows:
        row = {}
        for i, name in keep:
            cell = r[i] if i < len(r) else ""
            if name in TEXT_COLS:
                if name == "Ticker":
                    row["Ticker"] = upper(trim(cell))
                else:
                    row[name] = cell if cell else None
            else:
                sc = UNIT_SCALE.get(t.cols[i])
                raw = pandas_xstrtod(cell) if numeric[i] else NAN
                if scale_raw and sc is not None:
                    v = (raw if numeric[i] else to_numeric(cell)) * sc
                else:
                    v = raw if numeric[i] else parse_number(cell)
                row[name] = nj(v)
        tk = row["Ticker"]
        if not _TICK.fullmatch(tk) or tk in tickers:
            continue
        tickers.add(tk)
        f.rows.append(row)
    return f


def merge_outer(a, b):
    """the outer merge on Ticker: a's columns then b's new ones, the union of tickers sorted"""
    m = DFrame(a.cols)
    extra = [c for c in b.cols if not a.has(c)]
    m.cols += extra
    by = {}
    for r in a.rows:
        by[r["Ticker"]] = dict(r)
    for r in b.rows:
        t = r["Ticker"]
        x = by.get(t)
        if x is None:
            x = by[t] = {"Ticker": t}
        for c in extra:
            if c in r:
                x[c] = r[c]
    m.rows = [by[k] for k in sorted(by, key=lambda s: s.encode("utf-8", "surrogateescape"))]
    return m


_AVG = {"Over 50K": "sh_avgvol_o50", "Over 100K": "sh_avgvol_o100", "Over 200K": "sh_avgvol_o200",
        "Over 300K": "sh_avgvol_o300", "Over 400K": "sh_avgvol_o400", "Over 500K": "sh_avgvol_o500",
        "Over 750K": "sh_avgvol_o750", "Over 1M": "sh_avgvol_o1000", "Over 2M": "sh_avgvol_o2000"}


def avg_volume_code(label):
    """"Over 2M" -> sh_avgvol_o2000 ("Any" -> ""); ValueError when unknown"""
    if trim(label) == "Any":
        return ""
    c = _AVG.get(trim(label))
    if c is not None:
        return c
    if label.startswith("sh_avgvol_"):
        return label
    raise ValueError("unknown average-volume filter " + label)


def _g(x):
    return "%g" % x


def rel_volume_filter(x):
    if not (x > 0):
        return ""
    st = 0.25
    for c in (0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0, 10.0, 20.0):
        if c <= x:
            st = c
    return "sh_relvol_o" + _g(st)


def price_over_filter(x):
    if not (x > 0):
        return ""
    st = 0
    for c in (1, 2, 3, 4, 5, 7, 10, 15, 20, 30, 40, 50):
        if c <= x:
            st = c
    return "sh_price_o%d" % st if st else ""


def change_up_filter(x):
    pct = x * 100
    if not (pct > 0):
        return "ta_change_u"
    st = 0
    for c in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 15, 20):
        if c <= pct:
            st = c
    return "ta_change_u%d" % st if st else "ta_change_u"


_EXCH = {"NASDAQ": "exch_nasd", "NYSE": "exch_nyse", "AMEX": "exch_amex"}


def export_filters(exchange, avg_volume, countries, extra):
    """f= of one export: the exchange code, the average volume code, geo_usa when countries is usa, then the extras"""
    parts = ["" if exchange == "ALL" else _EXCH[exchange], avg_volume_code(avg_volume),
             "geo_usa" if lower(countries) == "usa" else ""] + list(extra)
    return ",".join(c for c in parts if c)


def _atof(s):
    m = re.match(r"[ \t\n\v\f\r]*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)", s)
    return float(m.group(1)) if m else 0.0


def avg_volume_floor(label):
    c = avg_volume_code(label)   # sh_avgvol_o300 -> 300000
    i = c.find("_o")
    return _atof(c[i + 2:] if i >= 0 else c[1:] if c else "") * 1000.0


def filter_step(code, prefix):
    return _atof(code[len(prefix):]) if code.startswith(prefix) and len(code) > len(prefix) else 0.0


class Counter:
    """the exports asked for and failed"""

    def __init__(self):
        self.failed = 0
        self.asked = 0


def _append_raw(all_, t):
    if not all_.cols:
        all_.cols = list(t.cols)
    for c in t.cols:
        if c not in all_.cols:
            all_.cols.append(c)
    for r in t.rows:
        row = [""] * len(all_.cols)
        for i in range(min(len(t.cols), len(r))):
            row[all_.cols.index(t.cols[i])] = r[i]
        all_.rows.append(row)


def export_table(S, ex, table, avg, extra, sort, n):
    """every exchange of a table concatenated: (RawTable, "") or (None, why) when an exchange failed"""
    all_ = RawTable()
    first = True
    for e in EXCHANGES:
        n.asked += 1
        t, why = ex(table, e, export_filters(e, avg, S.text("finviz_countries", "auto"), extra), sort)
        if t is None:
            return None, table + " table: " + e + " could not be downloaded (" + why + ")"
        if not t.rows:
            if not all_.cols:
                all_.cols = list(t.cols)
            continue
        if not all_.rows and first:
            all_.cols = list(t.cols)
        first = False
        _append_raw(all_, t)
    return all_, ""


def _export_merged(S, ex, avg, filters, sort, log, label, n):
    merged, any_ = DFrame(), False
    for table in S.tables():
        t, why = export_table(S, ex, table, avg, filters, sort, n)
        if t is None:
            n.failed += 1
            log.append(label + ": " + table + " table failed (" + why + ")")
            continue
        if not t.rows:
            continue
        d = normalize(t, True)
        if not any_:
            merged, any_ = d, True
        else:
            merged = merge_outer(merged, d)
    return merged


def _movers_post_filter(movers, S):
    if not movers.rows or not movers.has("Rel_Volume"):
        return
    keep, floor = [], S.num("movers_min_rel_volume", 1.5)
    for r in movers.rows:
        rv = cnum(r, "Rel_Volume")
        if isnan(rv) and movers.has("Volume") and movers.has("Avg_Volume"):
            av = cnum(r, "Avg_Volume")
            rv = NAN if av == 0 else fdiv(cnum(r, "Volume"), av)
        if (0.0 if isnan(rv) else rv) >= floor:
            keep.append(r)
    movers.rows = keep


def _gainers_post_filter(g, S):
    if not g.rows or not g.has("Change"):
        return
    keep = []
    for r in g.rows:
        c = cnum(r, "Change")
        if (-1.0 if isnan(c) else c) >= S.num("movers_min_change", 0.02):
            keep.append(r)
    g.rows = keep


def finviz_universe(S, table_dir, now, log):
    """the four saved tables joined; ScreenError when none is fresh"""
    rx = re.compile(r"finviz(?:finance|elite)_([a-z]+)_stock_table_\d{8}_\d{6}_(\d+)\.csv")
    max_age = S.num("finviz_max_age", 4)
    newest = {}
    try:
        names = os.listdir(table_dir) if table_dir else []
    except OSError:
        names = []
    for name in names:
        m = rx.fullmatch(name)
        if not m:
            continue
        ep = int(m.group(2))
        if float(now - ep) > max_age * 3600:
            continue
        b = newest.get(m.group(1))
        if b is None or ep > b[0]:
            newest[m.group(1)] = (ep, os.path.join(table_dir, name))
    merged, any_ = DFrame(), False
    for table in S.tables():
        b = newest.get(table)
        if b is None:
            log.append("finviz " + table + ": no table file in the last " + _g(max_age) +
                       " hours (the market_screener job saves them): left out")
            continue
        text = _read_text(b[1])
        t, why = raw_from_text(text) if text is not None else (None, "")
        if t is None:
            log.append("finviz " + table + ": " + os.path.basename(b[1]) + " unreadable")
            continue
        log.append("finviz " + table + ": " + os.path.basename(b[1]))
        d = normalize(t, False)
        if not d.rows:
            continue
        if not any_:
            merged, any_ = d, True
        else:
            merged = merge_outer(merged, d)
    if not any_:
        raise ScreenError("no Finviz table could be read")
    merged.add_col("Source")
    for r in merged.rows:
        r["Source"] = "Finviz"
    return merged


def _read_text(path):
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "surrogateescape")
    except OSError:
        return None


def chain_universe(out_root, max_age_h, now, log):
    """the screener chain's universe file (the backup rows), when written at most max_age_h ago; ScreenError when
    none (a replay, now in the past, takes the file as written at its stamp)"""
    path = out_root + "/var/osa_screener/universe.csv"
    try:
        mt = os.stat(path).st_mtime
    except OSError:
        raise ScreenError("no screener universe file " + path)
    age = time.time() - mt
    if age > max_age_h * 3600 and now >= int(time.time()) - 3600:
        raise ScreenError("the screener universe file is older than %f hours" % max_age_h)
    text = _read_text(path)
    if text is None:
        raise ScreenError("cannot read " + path)
    rows = csv_rows(text)
    if not rows:
        raise ScreenError("an empty screener universe file")
    f = DFrame(rows[0])
    for rec in rows[1:]:
        r = {}
        for c, name in enumerate(f.cols):
            cell = rec[c] if c < len(rec) else ""
            if name in ("Ticker", "Company", "Sector", "Industry", "Source", "Country"):
                r[name] = cell if cell else None
            else:
                r[name] = nj(NAN if not cell else pandas_xstrtod(cell))
        if not cstr(r, "Ticker"):
            continue
        f.rows.append(r)
    src = cstr(f.rows[0], "Source") if f.rows else "?"
    log.append("screener chain universe: %d stocks (%s)" % (len(f.rows), src))
    return f


def movers_and_gainers(S, ex, log, n):
    """the shared movers + gainers export: (movers, gainers), or None when a screen is off (nothing asked)"""
    if not S.flag("movers_screen", True) or not S.flag("gainers_screen", True):
        return None
    mav, gav = S.text("movers_avg_volume", "Over 300K"), S.text("gainers_avg_volume", "Over 100K")
    mfloor, gfloor = avg_volume_floor(mav), avg_volume_floor(gav)
    mprice, gprice = price_over_filter(S.num("movers_min_price", 1)), price_over_filter(S.num("gainers_min_price", 1))
    mp, gp = filter_step(mprice, "sh_price_o"), filter_step(gprice, "sh_price_o")
    rvf, chf = rel_volume_filter(S.num("movers_min_rel_volume", 1.5)), change_up_filter(S.num("movers_min_change", 0.02))
    rv_step, ch_step = filter_step(rvf, "sh_relvol_o"), filter_step(chf, "ta_change_u") / 100.0
    f = []
    base_p = min(mp, gp)
    bp = (mprice if mp <= gp else gprice) if base_p > 0 else ""
    if bp:
        f.append(bp)
    per = {}
    for table in S.tables():
        for e in EXCHANGES:
            n.asked += 1
            t, why = ex(table, e, export_filters(e, mav if mfloor <= gfloor else gav, S.text("finviz_countries", "auto"),
                                                 f), "-change")
            if t is None:
                n.failed += 1
                log.append("movers + gainers: " + table + " " + e + " failed (" + why + ")")
                continue
            if not t.rows:
                continue
            d = normalize(t, True)
            m = per.get(e)
            per[e] = d if m is None or not m.cols else merge_outer(m, d)
    movers, gainers = DFrame(), DFrame()
    for e in EXCHANGES:
        m = per.get(e)
        if m is None:
            continue
        mv, gn = [], []
        for r in m.rows:
            av, px, rv, ch = cnum(r, "Avg_Volume"), cnum(r, "Price"), cnum(r, "Rel_Volume"), cnum(r, "Change")
            if av > mfloor and (mp <= 0 or px > mp) and (rv_step <= 0 or rv > rv_step):
                mv.append(dict(r))
            if av > gfloor and (gp <= 0 or px > gp) and (ch_step <= 0 or ch > ch_step):
                gn.append(dict(r))
        mv.sort(key=lambda x: cstr(x, "Ticker").encode("utf-8", "surrogateescape"))
        for rows, dst in ((mv, movers), (gn, gainers)):
            if not dst.cols:
                dst.cols = list(m.cols)
            else:
                for c in m.cols:
                    dst.add_col(c)
            dst.rows.extend(rows)
    log.append("movers + gainers: one export (%d requests): %d movers, %d gainers" % (
        len(S.tables()) * len(EXCHANGES), len(movers.rows), len(gainers.rows)))
    _movers_post_filter(movers, S)
    if movers.rows:
        movers.add_col("Source")
        for r in movers.rows:
            r["Source"] = "Finviz movers"
    else:
        movers = DFrame()
    _gainers_post_filter(gainers, S)
    if gainers.rows:
        gainers.add_col("Source")
        for r in gainers.rows:
            r["Source"] = "Finviz gainers"
    else:
        gainers = DFrame()
    return movers, gainers


def finviz_movers(S, ex, log, n):
    if not S.flag("movers_screen", True):
        return DFrame()
    f = [x for x in (rel_volume_filter(S.num("movers_min_rel_volume", 1.5)), price_over_filter(S.num("movers_min_price", 1)))
         if x]
    m = _export_merged(S, ex, S.text("movers_avg_volume", "Over 300K"), f, "", log, "movers screen", n)
    if not m.rows:
        return DFrame()
    _movers_post_filter(m, S)
    m.add_col("Source")
    for r in m.rows:
        r["Source"] = "Finviz movers"
    return m


def finviz_gainers(S, ex, log, n):
    if not S.flag("gainers_screen", True):
        return DFrame()
    f = [x for x in (change_up_filter(S.num("movers_min_change", 0.02)), price_over_filter(S.num("gainers_min_price", 1)))
         if x]
    m = _export_merged(S, ex, S.text("gainers_avg_volume", "Over 100K"), f, "-change", log, "gainers screen", n)
    if not m.rows:
        return DFrame()
    _gainers_post_filter(m, S)
    m.add_col("Source")
    for r in m.rows:
        r["Source"] = "Finviz gainers"
    return m


def afterhours_gainers(S, ex, log, n):
    if not S.flag("gainers_screen", True):
        return DFrame()
    f = []
    po = price_over_filter(S.num("gainers_min_price", 1))
    if po:
        f.append(po)
    raw, why = export_table(S, ex, "afterhours", S.text("gainers_avg_volume", "Over 100K"), f, "", n)
    if raw is None:
        n.failed += 1
        log.append("after-hours gainers: export failed (" + why + ")")
        return DFrame()

    def col(c):
        return raw.cols.index(c) if c in raw.cols else -1
    cT, cC, cP, cV = col("Ticker"), col("After-Hours Change"), col("After-Hours Close"), col("After-Hours Volume")
    if not raw.rows or cC < 0:
        log.append("after-hours gainers: no after-hours data in the export")
        return DFrame()

    def cell(r, c):
        return r[c] if c < len(r) else ""
    numeric = _numeric_cols(raw)

    def pv(r, c):   # read_csv's value: a numeric column via pandas_xstrtod, text via the number parser
        if c < 0:
            return NAN
        x = cell(r, c)
        if numeric[c]:
            return NAN if not x else pandas_xstrtod(x)
        return parse_number(x)
    ah = {}
    for r in raw.rows:
        t = upper(trim(cell(r, cT)))
        if t in ah:
            continue
        ah[t] = (pv(r, cC), pv(r, cP), pv(r, cV))
    d = normalize(raw, True)
    for c in ("AH_Change", "AH_Close", "AH_Volume", "Day_Change", "Day_Close"):
        d.add_col(c)
    keep = []
    floor, minvol = S.num("movers_min_change", 0.02), S.num("afterhours_min_volume", 0)
    for r in d.rows:
        ac, cl, av = ah.get(r["Ticker"], (NAN, NAN, NAN))
        r["AH_Change"] = nj(ac)
        r["AH_Close"] = nj(cl)
        r["AH_Volume"] = nj(av)
        r["Day_Change"] = r.get("Change") if "Change" in r else None
        r["Day_Close"] = r.get("Price") if "Price" in r else None
        r["Change"] = nj(ac)
        r["Price"] = cl if cl > 0 else r["Day_Close"]
        if (-1.0 if isnan(ac) else ac) >= floor and (0.0 if isnan(av) else av) >= minvol:
            keep.append(r)
    keep.sort(key=lambda x: -cnum(x, "Change"))
    d.rows = keep
    d.add_col("Source")
    for r in d.rows:
        r["Source"] = "Finviz after-hours gainers"
    return d


SCAN_COLS = ["Ticker", "Company", "Price", "Change", "Volume", "Dollar_Volume", "Spread_Pct", "Reference_Close",
               "Exchange", "Source"]


def alpaca_rows(scan, S):
    """the gainers scan's rows ({"seen": [...]}: the market_gainers job's file): the run's own price, spread, top and
    dollar volume floors (alpaca_gainers_*), Source as the scan gave it"""
    al = DFrame(SCAN_COLS)
    if not isinstance(scan, dict) or not isinstance(scan.get("seen"), list):
        return al
    min_price, max_spread = S.num("alpaca_gainers_min_price", 0.1), S.num("alpaca_gainers_max_spread_pct", 5)
    min_dollars = S.num("alpaca_gainers_min_dollar_volume", 0)
    top, k = int(S.num("alpaca_gainers_top", 40)), 0
    for r in scan["seen"]:
        if not isinstance(r, dict):
            continue
        px, sp = cnum(r, "Price"), cnum(r, "Spread_Pct")
        if not (px >= min_price) or (not isnan(sp) and sp > max_spread):
            continue
        if k >= top:
            break
        k += 1
        if not (cnum(r, "Dollar_Volume") >= min_dollars):
            continue
        o = {c: r.get(c) for c in al.cols}
        if not isinstance(o["Source"], str):
            o["Source"] = "Alpaca SIP gainers"
        al.rows.append(o)
    return al


def yahoo_gainers(quotes, S):
    """the free day_gainers screen's quotes as gainers rows (the backup when the paid export does not answer)"""
    g = DFrame(["Ticker", "Company", "Price", "Change", "Volume", "Market_Cap", "Source"])
    floor, min_price = S.num("movers_min_change", 0.02), S.num("gainers_min_price", 1)
    for q in quotes:
        t = q.get("symbol") if isinstance(q.get("symbol"), str) else ""
        px, ch = cnum(q, "regularMarketPrice"), cnum(q, "regularMarketChangePercent") / 100
        if not t or not (px > min_price) or not (ch >= floor):
            continue
        co = cstr(q, "longName")
        v, mc = cnum(q, "regularMarketVolume"), cnum(q, "marketCap")
        g.rows.append({"Ticker": upper(t), "Company": co if co else (cstr(q, "shortName") or None), "Price": px,
                       "Change": ch, "Volume": nj(v), "Market_Cap": nj(mc), "Source": "Yahoo day_gainers"})
    g.rows.sort(key=lambda x: -cnum(x, "Change"))
    return g


def merge_alpaca(fv, al):
    if not al.rows:
        return fv
    if not fv.rows:
        return al
    ach = {cstr(r, "Ticker"): cnum(r, "Change") for r in al.rows}
    have = set()
    for r in fv.rows:
        t = cstr(r, "Ticker")
        have.add(t)
        if t in ach and fv.has("Change"):
            c = cnum(r, "Change")
            a, b = (-1.0 if isnan(c) else c), ach[t]
            r["Change"] = b if a < b else a     # std::max(a, b): a unless a < b
    for c in al.cols:
        fv.add_col(c)
    for r in al.rows:
        if cstr(r, "Ticker") not in have:
            fv.rows.append(r)
    return fv


def prescreen(df, S):
    df.add_col("Pre_Score")
    if not df.rows:
        return df
    has_avg = any(not isnan(cnum(r, "Avg_Volume")) for r in df.rows)
    has_vol = any(not isnan(cnum(r, "Volume")) for r in df.rows)
    vol_col = "Avg_Volume" if (df.has("Avg_Volume") and has_avg) else "Volume" if (df.has("Volume") and has_vol) else ""
    keep = []
    min_price, mover_price, max_price = S.num("min_price", 1), S.num("movers_min_price", 1), S.num("max_price", 0)
    for r in df.rows:
        mover = df.has("Source") and "movers" in lower(cstr(r, "Source"))
        if df.has("Price"):
            p = cnum(r, "Price")
            if (0.0 if isnan(p) else p) < (mover_price if mover else min_price):
                continue
            if max_price > 0 and (INF if isnan(p) else p) > max_price:
                continue
        if vol_col:
            v = cnum(r, vol_col)
            if not ((0.0 if isnan(v) else v) >= S.num("min_avg_volume", 1e6) or mover):
                continue
        if not S.flag("include_etfs", False) and df.has("Industry") and \
                "exchange traded fund" in lower(cstr(r, "Industry")):
            continue
        keep.append(r)

    def clip(x, lo, hi):
        return x if isnan(x) else max(lo, min(hi, x))

    def z(x):
        return 0.0 if isnan(x) else x
    for r in keep:
        rv = cnum(r, "Rel_Volume")
        if isnan(rv):
            rv = fdiv(cnum(r, "Volume"), cnum(r, "Avg_Volume"))
        atr = fdiv(cnum(r, "ATR"), cnum(r, "Price"))
        parts = 40 * z(clip(rv, 0, 5) / 5) + 30 * z(clip(abs(cnum(r, "Change")), 0, .15) / .15)
        parts = parts + 15 * z(clip(abs(cnum(r, "Gap")), 0, .10) / .10)
        parts = parts + 15 * z(clip(atr, 0, .10) / .10)
        r["Pre_Score"] = round(parts * 10.0) / 10.0   # numpy round(x, 1)
    keep.sort(key=lambda x: (-cnum(x, "Pre_Score"), cstr(x, "Ticker").encode("utf-8", "surrogateescape")))
    df.rows = keep
    return df


def frame_csv(f):
    """the frame as pandas writes it: (the CSV text, the dtypes JSON text)"""
    import json
    t = pandas_csv.make_table(f.rows, f.cols)
    dt = {c.name: c.dtype for c in t.cols}
    csv = "\n" if (not f.rows and not f.cols) else pandas_csv.to_csv(t)
    return csv, json.dumps(dt, separators=(",", ":"), ensure_ascii=False) + "\n"
