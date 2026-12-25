# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The TAM / FAM stock pool: the newest saved screener tables (overview joined with ownership, at most max_age_hours
old) in a folder of saved tables, else the seed list; then the model's floors (price, market cap, dollar volume; a
missing number passes), no funds, ranked (TAM: dollar volume, FAM: market cap), the first `pool`. A file reader only:
no screener is asked over the network.

    rows, source = stock_pool(tables_dir, seed_file, PoolSettings(...), now_s, log)

rows are PoolRow (ticker, company, sector, industry, market_cap, price, volume, avg_volume, dollar_volume, rank);
source is "tables", "seed" or "" when none answered. log(level, text) gets the INFO / WARNING lines."""
import math
import os
import re
import time

from osa.data.hold_data.pyfmt import csv_rows, gfmt, pandas_xstrtod, read_file

NAN = float("nan")


class PoolSettings:
    def __init__(self, pool=150, rank_by="dollar_volume", min_price=0.0, min_market_cap=2e9,
                 min_dollar_volume=20e6, max_age_hours=96.0, source="auto"):
        self.pool = pool
        self.rank_by = rank_by                # or market_cap
        self.min_price = min_price
        self.min_market_cap = min_market_cap
        self.min_dollar_volume = min_dollar_volume
        self.max_age_hours = max_age_hours
        self.source = source                  # auto (tables, screener, seed) | tables | screener | seed


class PoolRow:
    def __init__(self, ticker):
        self.ticker = ticker
        self.company = self.sector = self.industry = ""
        self.market_cap = self.price = self.volume = self.avg_volume = self.dollar_volume = NAN
        self.rank = 0


_STRTOD = re.compile(r"^[+-]?(\d+\.?\d*([eE][+-]?\d+)?|\.\d+([eE][+-]?\d+)?|inf(inity)?|nan)$", re.I)


def parse_number(t):
    """1.5, '-1.15%', '1.2M', '$3.40'; '-' / '' -> NaN (a plain number as pandas reads it)"""
    pv = pandas_xstrtod(t)
    if pv is not None:
        return pv
    x = t.replace(",", "").replace("$", "").strip(" \t\r\n")
    if x in ("", "-", "--", "N/A", "NA", "nan", "NaN", "None"):
        return NAN
    scale = 1.0
    if x.endswith("%"):
        x = x[:-1]
        scale = 0.01
    elif x[-1] in "KMBT":
        scale = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[x[-1]]
        x = x[:-1]
    if not x or not _STRTOD.match(x):
        return NAN
    return float(x) * scale


_TICKER = re.compile(r"^[A-Z0-9][A-Z0-9.\-=^]{0,19}$")
_COLS = {"Ticker": "Ticker", "Company": "Company", "Sector": "Sector", "Industry": "Industry",
         "Market Cap": "Market_Cap", "Market_Cap": "Market_Cap", "Price": "Price", "Volume": "Volume", "Avg Volume": "Avg_Volume",
         "Average Volume": "Avg_Volume", "Country": "Country"}
_TABLE = re.compile(r"^finviz(?:finance|elite)_([a-z]+)_stock_table_\d{8}_\d{6}_(\d+)\.csv$")


def _table_rows(rows):
    """one table: the columns kept (renamed), tickers checked, the first row of a ticker kept"""
    out = []
    if not rows:
        return out
    head = rows[0]
    seen = set()
    for r in rows[1:]:
        m = {}
        for c, h in enumerate(head):
            k = _COLS.get(h)
            if k is None or k in m:
                continue
            m[k] = r[c] if c < len(r) else ""
        t = _ascii_upper(m.get("Ticker", "").strip(" \t"))
        m.setdefault("Ticker", "")
        if not t:
            t = "NAN"
        if not _TICKER.match(t) or t in seen:
            continue
        seen.add(t)
        m["Ticker"] = t
        out.append(m)
    return out


def _read_table(path):
    text = read_file(path)
    return _table_rows(csv_rows(text)) if text is not None else []


def _join_table(raw, own):
    """the second table's columns the first lacks, by ticker (a left merge)"""
    by = {r["Ticker"]: r for r in own}
    have = set(raw[0]) if raw else set()
    none = {}
    for r in raw:
        src = by.get(r.get("Ticker", ""))
        found = src is not None
        if not found:
            src = own[0] if own else none
        for k in sorted(src):
            if k not in have:
                r[k] = src[k] if found else ""


def _ascii_lower(s):
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)


def _ascii_upper(s):
    return "".join(chr(ord(c) - 32) if "a" <= c <= "z" else c for c in s)


def _seed_rows(seed_file):
    raw, seen = [], set()
    text = read_file(seed_file) or ""
    for line in text.split("\n"):
        body = line.split("#", 1)[0].replace(",", " ")
        for w in body.split():
            w = _ascii_upper(w)
            if _TICKER.match(w) and w not in seen:
                seen.add(w)
                raw.append({"Ticker": w})
    return raw


def stock_pool(tables_dir, seed_file, s, now_s, log=lambda level, text: None):
    """(the pool, the source used: "tables" | "seed" | "" when none answered). now_s: the run's time (UTC seconds)"""
    # A444: the old OSA had two sources between the tables and the seed list: the screener chain's universe file is the second
    chain = [s.source] if s.source in ("tables", "screener", "seed") else ["tables", "screener", "seed"]
    for step in chain:
        if step == "tables":
            best = {}
            try:
                names = os.listdir(tables_dir)
            except OSError:
                names = []
            for n in names:
                m = _TABLE.match(n)
                if not m or not os.path.isfile(os.path.join(tables_dir, n)):
                    continue
                table = m.group(1)
                if table not in ("overview", "ownership"):
                    continue
                epoch = int(m.group(2))
                if now_s - float(epoch) <= s.max_age_hours * 3600 and epoch > best.get(table, (0, ""))[0]:
                    best[table] = (epoch, n)
            if "overview" not in best:
                log("WARNING", "stock pool: tables source unavailable (no saved screener table in the last " +
                    gfmt(s.max_age_hours) + " hours)")
                continue
            raw = _read_table(os.path.join(tables_dir, best["overview"][1]))
            names_used = best["overview"][1]
            if "ownership" in best:
                _join_table(raw, _read_table(os.path.join(tables_dir, best["ownership"][1])))
                names_used += ", " + best["ownership"][1]
            log("INFO", "stock pool: saved screener tables " + names_used)
        elif step == "screener":
            # the screener chain's own answer (market_screener): when Finviz is down it comes from a backup provider
            uni = os.path.join(os.path.dirname(tables_dir), "osa_screener", "universe.csv")
            try:
                age_h = (time.time() - os.path.getmtime(uni)) / 3600
                raw = _read_table(uni)
            except OSError:
                age_h, raw = 0.0, []
            if not raw or age_h > s.max_age_hours:
                log("WARNING", "stock pool: screener source unavailable (no universe file in the last " +
                    gfmt(s.max_age_hours) + " hours)")
                continue
        else:
            raw = _seed_rows(seed_file)
        rows = []
        for r in raw:
            p = PoolRow(r.get("Ticker", ""))
            p.company = r.get("Company", "")
            p.sector = r.get("Sector", "")
            p.industry = r.get("Industry", "")
            p.price = parse_number(r["Price"]) if "Price" in r else NAN
            p.market_cap = parse_number(r["Market_Cap"]) if "Market_Cap" in r else NAN
            p.volume = parse_number(r["Volume"]) if "Volume" in r else NAN
            p.avg_volume = parse_number(r["Avg_Volume"]) if "Avg_Volume" in r else NAN
            vol = p.avg_volume if p.avg_volume == p.avg_volume else p.volume
            p.dollar_volume = vol * p.price
            if (s.min_price > 0 and p.price < s.min_price) or p.market_cap < s.min_market_cap or p.dollar_volume < s.min_dollar_volume:
                continue
            if _ascii_lower(p.industry.strip(" \t")) == "exchange traded fund":
                continue
            rows.append(p)
        by_cap = s.rank_by == "market_cap"

        def key(x):
            a = x.market_cap if by_cap else x.dollar_volume
            na = a != a
            return (1 if na else 0, 0.0 if na else -a, x.ticker)
        rows.sort(key=key)
        for i, r in enumerate(rows):
            r.rank = i + 1
        rows = rows[:s.pool]
        if not rows:
            log("WARNING", "stock pool: no stock of the " + step + " source passed the filters")
            continue
        log("INFO", "stock pool: %d stocks from the %s source (%d before the filters)" % (len(rows), step, len(raw)))
        return rows, step
    return [], ""


def is_nan(x):
    return isinstance(x, float) and math.isnan(x)
