# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The screener and fundamentals tables, through the provider chain.

screener (finviz_elite -> nasdaq_screener -> yfinance_screens):
  finviz_elite      the overview, technical, performance and ownership tables (one export per exchange), each saved as
                    var/stock_market_data/finvizelite_<table>_stock_table_<YYYYMMDD>_<HHMMSS>_<epoch>.csv ("No." left
                    out, Market Cap / Shares Outstanding / Shares Float x 1e6 and Average Volume x 1e3 as Python floats;
                    US Eastern stamp); a table saved less than max_age_h ago is not asked again
  nasdaq_screener   every listed stock;  yfinance_screens  the predefined screens
  Each answer writes var/osa_screener/universe.csv and universe.json.
fundamentals (finviz_elite -> yfinance): the profile table (saved as above) or quoteSummary per symbol ->
  market/inputs/inputs.json {"updated", "symbols": {SYM: {float / short fields, names, news fields, source}}}."""
import json
import math
import os
import re

from osa.calendar import market as cal
from osa.core import json_io
from osa.data import provider_chain as pc

from . import sources
from .bars import day_iso, today_et, valid_symbol
from .feed import csv_rows
from .pnum import NAN, parse_number
from .pyjson import py_dumps, py_repr
from .yahoo import parse_screen, parse_summary

EXCHANGES = ("NASDAQ", "NYSE", "AMEX")


class ScreenerConfig:
    def __init__(self):
        self.tables = ["overview", "technical", "performance", "ownership"]
        self.avg_volume_filter = "sh_avgvol_o2000"
        self.max_age_h = 0.5
        self.yahoo_screens = ["most_actives", "day_gainers", "day_losers", "small_cap_gainers"]
        self.yahoo_count = 100


class FundamentalsConfig:
    def __init__(self):
        self.profile_max_age_h = 0.5
        self.max_symbols = 40
        self.news_days = 3


class TextTable:
    def __init__(self, cols=None, rows=None):
        self.cols, self.rows = list(cols or []), [list(r) for r in (rows or [])]

    def col(self, name):
        return self.cols.index(name) if name in self.cols else -1


def _scale_of(col):
    if col in ("Market Cap", "Shares Outstanding", "Shares Float"):
        return 1e6
    return 1e3 if col == "Average Volume" else 0.0


def _csv_q(s):
    return s if not any(c in s for c in ',"\r\n') else '"' + s.replace('"', '""') + '"'


def _num_text(v):
    return py_repr(v) if math.isfinite(v) else ""


def to_numeric(t):
    """pd.to_numeric(errors='coerce') as the engine reads it (strtod over the whole text)"""
    s = t.strip(" \t")
    if not s:
        return NAN
    low = s.lower()
    b = low[1:] if low[0] in "+-" else low
    if b in ("inf", "infinity", "nan"):
        return float(s)
    if any(c not in "0123456789.eE+-" for c in b):
        return NAN
    try:
        return float(s)
    except ValueError:
        return NAN


def _stamp(now):
    et = cal.to_et(now)
    return "%04d%02d%02d_%02d%02d%02d" % (et.date.y, et.date.m, et.date.d, et.minute // 60, et.minute % 60, et.second)


def _upper(s):
    return "".join(c.upper() if "a" <= c <= "z" else c for c in s.strip(" \t"))


def _trim(s):
    return s.strip(" \t\r\n")


def _err(r):
    return "HTTP %d" % r.status if r.status else r.error


def parse_export(body):
    """-> (TextTable or None, why)"""
    b = body[1:] if body.startswith("﻿") else body
    if not _trim(b):
        return None, "empty Finviz export (no header row)"
    rows = csv_rows(b)
    if not rows or "Ticker" not in rows[0]:
        return None, "no table in the export (check the token, subscription or filters)"
    t = TextTable(rows[0], rows[1:])
    no = t.col("No.")
    if no >= 0:
        del t.cols[no]
        for r in t.rows:
            if no < len(r):
                del r[no]
    return t, ""


def table_file_text(t):
    out = [",".join(_csv_q(c) for c in t.cols) + "\n"]
    for r in t.rows:
        cells = []
        for i, c in enumerate(t.cols):
            cell = r[i] if i < len(r) else ""
            sc = _scale_of(c)
            if sc > 0:
                cell = _num_text(to_numeric(cell) * sc)
            cells.append(_csv_q(cell))
        out.append(",".join(cells) + "\n")
    return "".join(out)


def table_file_name(table, now):
    return "finvizelite_%s_stock_table_%s_%d.csv" % (table, _stamp(now), now)


_TABLE = re.compile(r"finviz(?:finance|elite)_([a-z]+)_stock_table_\d{8}_\d{6}_(\d+)\.csv")


def latest_table(d, table, max_age_h, now):
    best, be = "", -1
    try:
        names = os.listdir(d)
    except OSError:
        return ""
    for n in names:
        m = _TABLE.fullmatch(n)
        if not m or m.group(1) != table:
            continue
        ep = int(m.group(2))
        if float(now - ep) <= max_age_h * 3600 and ep > be:
            be, best = ep, os.path.join(d, n)
    return best


def _export_all(f, table, avg):
    """-> (TextTable or None, why, requests)"""
    allt, requests = TextTable(), 0
    for ex in EXCHANGES:
        r = sources.export_request(sources.view_code(table), sources.exchange_filter(ex) + ("," + avg if avg else ""))
        resp = f.get(r)
        requests += 1
        if resp.status != 200:
            return None, table + " table: " + ex + " could not be downloaded (" + _err(resp) + ")", requests
        t, why = parse_export(resp.body)
        if t is None:
            return None, table + " table: " + ex + ": " + why, requests
        if not t.rows:
            if not allt.cols:
                allt.cols = list(t.cols)
            continue
        if not allt.rows:
            allt.cols = list(t.cols)
        for c in t.cols:
            if c not in allt.cols:
                allt.cols.append(c)
        for r in t.rows:
            row = [""] * len(allt.cols)
            for i in range(min(len(t.cols), len(r))):
                row[allt.col(t.cols[i])] = r[i]
            allt.rows.append(row)
    return allt, "", requests


def _read_table_file(path):
    text = json_io.read_text(path)
    if text is None:
        return None
    rows = csv_rows(text)
    return TextTable(rows[0], rows[1:]) if rows else None


class URow:
    def __init__(self):
        self.ticker = self.company = self.sector = self.industry = self.source = ""
        self.price = self.change = self.volume = self.cap = NAN


def universe_text(rows):
    out = ["Ticker,Company,Price,Change,Volume,Market_Cap,Sector,Industry,Source\n"]
    for r in rows:
        out.append(",".join([_csv_q(r.ticker), _csv_q(r.company), _num_text(r.price), _num_text(r.change),
                             _num_text(r.volume), _num_text(r.cap), _csv_q(r.sector), _csv_q(r.industry),
                             _csv_q(r.source)]) + "\n")
    return "".join(out)


def _write_universe(out_root, rows, provider, now, files):
    d = os.path.join(out_root, "var/osa_screener")
    meta = {"provider": provider, "updated": cal.et_iso(now), "rows": len(rows)}
    if not json_io.atomic_write(os.path.join(d, "universe.csv"), universe_text(rows))[0] or \
            not json_io.atomic_write(os.path.join(d, "universe.json"), py_dumps(meta) + "\n")[0]:
        return False
    files.append("var/osa_screener/universe.csv")
    return True


def _universe_of_overview(t, scaled):
    out, seen = [], set()
    tc = t.col("Ticker")
    if tc < 0:
        return out

    def cell(r, name):
        c = t.col(name)
        return r[c] if 0 <= c < len(r) else ""
    for r in t.rows:
        u = URow()
        u.ticker = _upper(r[tc] if tc < len(r) else "")
        if not valid_symbol(u.ticker) or u.ticker in seen:
            continue
        seen.add(u.ticker)
        u.company, u.sector, u.industry = cell(r, "Company"), cell(r, "Sector"), cell(r, "Industry")
        u.price, u.change, u.volume = (parse_number(cell(r, k)) for k in ("Price", "Change", "Volume"))
        u.cap = to_numeric(cell(r, "Market Cap")) * (1.0 if scaled else 1e6)
        u.source = "Finviz"
        out.append(u)
    return out


def _jnum(q, k):
    v = q.get(k)
    if v is None or isinstance(v, bool):
        return NAN
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        return parse_number(v)
    return NAN


def _jtext(q, k):
    v = q.get(k)
    return v if isinstance(v, str) else ""


def _nasdaq_attempt(f, rows):
    resp = f.get(sources.nasdaq_screener_request())
    if resp.status != 200:
        return pc.Attempt(False, "nasdaq_screener: " + _err(resp))
    try:
        doc = json.loads(resp.body)
    except ValueError:
        doc = None
    if not isinstance(doc, dict):
        return pc.Attempt(False, "nasdaq_screener: not JSON")
    lst = []
    t = doc.get("data")
    if isinstance(t, dict):
        if isinstance(t.get("rows"), list) and t["rows"]:
            lst = t["rows"]
        elif isinstance(t.get("table"), dict) and isinstance(t["table"].get("rows"), list):
            lst = t["table"]["rows"]
    have = set()
    for q in lst:
        if not isinstance(q, dict):
            continue
        u = URow()
        u.ticker = _upper(_jtext(q, "symbol"))
        if not valid_symbol(u.ticker) or u.ticker in have:
            continue
        have.add(u.ticker)
        u.company = _trim(_jtext(q, "name"))
        u.price, u.change, u.volume, u.cap = (_jnum(q, k) for k in ("lastsale", "pctchange", "volume", "marketCap"))
        u.sector, u.industry = _trim(_jtext(q, "sector")), _trim(_jtext(q, "industry"))
        u.source = "Nasdaq"
        rows.append(u)
    if not rows:
        return pc.Attempt(False, "nasdaq_screener: no stocks in the answer")
    return pc.Attempt(True, "")


def _yahoo_screens_attempt(f, cfg, rows, log):
    have, err = set(), ""
    for name in cfg.yahoo_screens:
        resp = f.get(sources.yahoo_screen_request(name, cfg.yahoo_count))
        ok, quotes, why = parse_screen(resp.body) if resp.status == 200 else (False, [], "")
        if resp.status != 200 or not ok:
            err = "yfinance_screens " + name + ": " + (_err(resp) if resp.status != 200 else why)
            log.append(err)
            continue
        log.append("Yahoo %s: %d stocks" % (name, len(quotes)))
        for q in quotes:
            u = URow()
            u.ticker = _upper(_jtext(q, "symbol"))
            if not valid_symbol(u.ticker) or u.ticker in have:
                continue
            have.add(u.ticker)
            u.company = _jtext(q, "longName") or _jtext(q, "shortName")
            u.price = _jnum(q, "regularMarketPrice")
            ch = _jnum(q, "regularMarketChangePercent")
            u.change = ch / 100 if math.isfinite(ch) else NAN
            u.volume, u.cap = _jnum(q, "regularMarketVolume"), _jnum(q, "marketCap")
            u.industry = "Exchange Traded Fund" if _jtext(q, "quoteType") == "ETF" else ""
            u.source = "Yahoo " + name
            rows.append(u)
    if not rows:
        return pc.Attempt(False, err or "yfinance_screens: no Yahoo list could be read")
    return pc.Attempt(True, "")


class ScreenerReport:
    def __init__(self):
        self.cycle = pc.CycleReport()
        self.files, self.log = [], []
        self.rows = 0


def screener_cycle(chain, f, cfg, out_root, now):
    rep = ScreenerReport()
    d = os.path.join(out_root, "var/stock_market_data")

    def fetch(p):
        rows = []
        if p.name == "finviz_elite":
            overview, have_overview, scaled = None, False, True
            for table in cfg.tables:
                fresh = latest_table(d, table, cfg.max_age_h, now)
                if fresh:
                    rep.log.append("finviz " + table + ": " + os.path.basename(fresh) + " (fresh, not asked)")
                    if table == "overview":
                        overview = _read_table_file(fresh)
                        have_overview = overview is not None
                    continue
                t, why, _ = _export_all(f, table, cfg.avg_volume_filter)
                if t is None:
                    return pc.Attempt(False, "finviz_elite: " + why)
                if not t.rows:
                    return pc.Attempt(False, "finviz_elite: " + table + " table has no rows")
                name = table_file_name(table, now)
                if not json_io.atomic_write(os.path.join(d, name), table_file_text(t))[0]:
                    return pc.Attempt(False, "finviz_elite: cannot write " + d + "/" + name)
                rep.files.append("var/stock_market_data/" + name)
                rep.log.append("finviz %s: downloaded (%d rows)" % (table, len(t.rows)))
                if table == "overview":
                    overview, have_overview, scaled = t, True, False
            if have_overview:
                rows = _universe_of_overview(overview, scaled)
            if not rows:
                return pc.Attempt(False, "finviz_elite: no overview rows for the universe")
        elif p.name == "nasdaq_screener":
            a = _nasdaq_attempt(f, rows)
            if not a.ok:
                return a
        elif p.name == "yfinance_screens":
            a = _yahoo_screens_attempt(f, cfg, rows, rep.log)
            if not a.ok:
                return a
        else:
            return pc.Attempt(False, p.name + ": no screener fetcher for this provider")
        if not _write_universe(out_root, rows, p.name, now, rep.files):
            return pc.Attempt(False, "cannot write the universe file")
        rep.rows = len(rows)
        return pc.Attempt(True, "")
    rep.cycle = chain.run(now, fetch)
    return rep


# ---- fundamentals
INFO_FIELDS = ("floatShares", "sharesShort", "shortPercentOfFloat", "shortRatio", "marketCap", "longName", "shortName",
               "sector", "industry")


def _profile_info(t, r):
    def cell(name):
        c = t.col(name)
        return r[c] if 0 <= c < len(r) else ""
    e = {}
    for k, v in (("floatShares", to_numeric(cell("Shares Float"))), ("shortPercentOfFloat", parse_number(cell("Short Float"))),
                 ("shortRatio", to_numeric(cell("Short Ratio"))), ("marketCap", to_numeric(cell("Market Cap")))):
        if math.isfinite(v):
            e[k] = v
    co = cell("Company")
    if co:
        e["longName"] = e["shortName"] = co
    if cell("Sector"):
        e["sector"] = cell("Sector")
    if cell("Industry"):
        e["industry"] = cell("Industry")
    return e


def _news_fields(by_sym, sym, e):
    items = by_sym.get(sym, [])
    latest = None
    for i in items:
        if latest is None or i.time >= latest.time:
            latest = i
    e["news_count"] = len(items)
    e["tagged_news_count"] = sum(1 for i in items if i.tags)
    e["latest_news"] = latest.title if latest else ""
    e["news_tags"] = ", ".join(latest.tags) if latest else ""


class FundamentalsReport:
    def __init__(self):
        self.cycle = pc.CycleReport()
        self.files, self.log = [], []
        self.symbols = self.answered = 0


def fundamentals_cycle(chain, f, cfg, out_root, prod_data, symbols, now):
    rep = FundamentalsReport()
    rep.symbols = len(symbols)
    d = os.path.join(out_root, "var/stock_market_data")
    path = os.path.join(out_root, "market/inputs/inputs.json")
    prev, _ = json_io.read_json(path)
    prev_syms = prev["symbols"] if isinstance(prev, dict) and isinstance(prev.get("symbols"), dict) else {}
    info = {}

    def fetch(p):
        info.clear()
        if p.name == "finviz_elite":
            fresh = latest_table(d, "profile", cfg.profile_max_age_h, now)
            if fresh:
                t = _read_table_file(fresh)
                if t is None:
                    return pc.Attempt(False, "finviz_elite: cannot read " + fresh)
                rep.log.append("finviz profile: " + os.path.basename(fresh) + " (fresh, not asked)")
            else:
                resp = f.get(sources.profile_request())
                if resp.status != 200:
                    return pc.Attempt(False, "finviz_elite: profile " + _err(resp))
                raw, why = parse_export(resp.body)
                if raw is None:
                    return pc.Attempt(False, "finviz_elite: profile: " + why)
                if not raw.rows:
                    return pc.Attempt(False, "finviz_elite: profile table has no rows")
                text, name = table_file_text(raw), table_file_name("profile", now)
                if not json_io.atomic_write(os.path.join(d, name), text)[0]:
                    return pc.Attempt(False, "finviz_elite: cannot write " + d + "/" + name)
                rep.files.append("var/stock_market_data/" + name)
                rep.log.append("finviz profile: downloaded (%d rows)" % len(raw.rows))
                rows = csv_rows(text)
                t = TextTable(rows[0], rows[1:])
            want = set(symbols)
            tc = t.col("Ticker")
            for r in t.rows:
                if tc < 0 or tc >= len(r):
                    continue
                s = _upper(r[tc])
                if s not in want:
                    continue
                e = _profile_info(t, r)
                e["source"] = "finviz_elite"
                info[s] = e
            return pc.Attempt(True, "")
        if p.name == "yfinance":
            order = [s for s in symbols if s not in prev_syms] + [s for s in symbols if s in prev_syms]
            asked = answered = 0
            err = ""
            for s in order:
                if asked >= cfg.max_symbols:
                    break
                resp = f.get(sources.yahoo_summary_request(s.replace(".", "-"),
                                                           "defaultKeyStatistics,summaryDetail,price,assetProfile"))
                asked += 1
                ok, allv, why = parse_summary(resp.body) if resp.status == 200 else (False, None, "")
                if resp.status != 200 or not ok:
                    err = "yfinance " + s + ": " + (_err(resp) if resp.status != 200 else why)
                    if resp.status in (0, 429):
                        break
                    continue
                e = {k: allv[k] for k in INFO_FIELDS if allv.get(k) is not None}
                e["source"] = "yfinance"
                info[s] = e
                answered += 1
            rep.log.append("yfinance: %d of %d symbols answered" % (answered, asked))
            if symbols and answered == 0:
                return pc.Attempt(False, err or "yfinance: no symbol answered")
            return pc.Attempt(True, "")
        return pc.Attempt(False, p.name + ": no fundamentals fetcher for this provider")
    rep.cycle = chain.run(now, fetch)
    if not rep.cycle.ok:
        return rep
    by_sym = {}
    if prod_data:
        from osa.data.news.store import Store
        store = Store(prod_data)
        today = today_et(now)
        want = set(symbols)
        for dd in range(today - cfg.news_days, today + 1):
            for i in store.day_items(day_iso(dd)):
                if i.time < now - (cfg.news_days + 1) * 86400 or not i.title:
                    continue
                for s in i.symbols:
                    if s in want:
                        by_sym.setdefault(s, []).append(i)
    out = {}
    for s in symbols:
        e = {}
        src = info.get(s)
        if src is not None:
            rep.answered += 1
        else:
            src = prev_syms.get(s) if isinstance(prev_syms.get(s), dict) else None
        if src is not None:
            for k in INFO_FIELDS:
                if src.get(k) is not None:
                    e[k] = src[k]
        _news_fields(by_sym, s, e)
        if src is not None and "source" in src:
            e["source"] = src["source"]
        out[s] = e
    if json_io.atomic_write(path, py_dumps({"updated": cal.et_iso(now), "symbols": out}) + "\n")[0]:
        rep.files.append("market/inputs/inputs.json")
    else:
        rep.log.append("cannot write " + path)
    return rep
