# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Writes the synthetic inputs of the SIP gather parity test (python3 make_inputs.py, from this folder):
  in/         the input root (read only): the saved screener tables and the profile table, the effective ETF and
              premium lists, the news hot list, the hot picks and one TAM report page
  prod_root/         a data root where osa_prod owns the feeds (the providers as etc/providers.json) and a news store
  prod_root_backup/  the same with only the free provider in the quotes chain
  seed/       what each run's output root holds before the run: the gainers scan, the screener chain's universe file,
              an empty table folder (so the saved tables of in/ are not seen)
  settings*.json  the run settings (the repository's etc/sip_gather.json with a few values changed)
  recorded/   saved answers and index.tsv ("<file>\\t<the twin's request name>"), made by running the twin's gather
              (runs.json) against a synthesizer: every table row, quote, bar and headline is invented (seeded).
Every ticker is invented (QG.., letters only); every company name and headline is made up.
The expected outputs under ./expected come from the reference engine on these inputs (make_goldens.sh)."""
import copy
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, os.path.join(REPO, "python"))   # the package osa

from osa.calendar import market as cal  # noqa: E402
from osa.data.market import gather_cli  # noqa: E402
from osa.data.market.bars import iso_utc, parse_t  # noqa: E402
from osa.data.news import item as nitem  # noqa: E402
from osa.data.news.source import Fetcher, Response, full_url  # noqa: E402

DAY = cal.Date(2026, 12, 8)                   # a Tuesday


def at(minute, second=0):
    return cal.from_et(DAY, minute, second)


T_TABLES = at(615)                            # the saved tables: 10:15 ET
RUNS = [
    # regular session: the shared export, the saved tables, the profile, the scan, the paid bars and the pool
    {"prod_root": "prod_root", "state": "a", "out": "out_a", "settings": "settings.json", "argv": ["--now", str(at(630, 20))]},
    # regular session, the paid export does not answer and no saved table is seen: the screener chain's universe,
    # the free day_gainers screen, the free bars
    {"prod_root": "prod_root_backup", "state": "b", "out": "out_b", "settings": "settings_backup.json", "argv": ["--now", str(at(810))]},
    # after hours: the after-hours export
    {"prod_root": "prod_root", "state": "c", "out": "out_c", "settings": "settings.json", "argv": ["--now", str(at(1000, 5))]},
    # pre-market: separate exports for the movers and the gainers, the scan merged, no pool
    {"prod_root": "prod_root", "state": "d", "out": "out_d", "settings": "settings_sep.json",
     "argv": ["--now", str(at(480)), "--no-pool"]},
    # the first run's time and scan again, then the plan (--run): the lists, the pages (no charts: no --charts) and
    # the update stamp written under the output root; the same saved answers
    {"prod_root": "prod_root", "state": "e", "out": "out_e", "settings": "settings.json", "argv": ["--now", str(at(630, 20)), "--run"]},
]

# ticker, company, sector, industry, exchange, price, previous close, volume, average volume, relative volume
STOCKS = [
    ("QGAB", "Ashbrook Turbines", "Industrials", "Specialty Machinery", "NASDAQ", 14.2, 12.6, 4800000, 2100000, 2.3),
    ("QGAC", "Corvale Genomics", "Healthcare", "Biotechnology", "NASDAQ", 6.35, 5.1, 22000000, 3500000, 6.3),
    ("QGAD", "Dunmere Logistics", "Industrials", "Trucking", "NYSE", 41.8, 41.1, 1900000, 1700000, 1.1),
    ("QGAE", "Elmscar Software", "Technology", "Software - Application", "NASDAQ", 88.5, 80.0, 6100000, 2500000, 2.4),
    ("QGAF", "Fenwold Mining", "Basic Materials", "Gold", "AMEX", 3.05, 2.7, 9000000, 1200000, 7.5),
    ("QGAG", "Galloway Pharma", "Healthcare", "Drug Manufacturers", "NYSE", 1.4, 1.1, 30000000, 5000000, 6.0),
    ("QGAH", "Hartvale Retail", "Consumer Cyclical", "Department Stores", "NYSE", 172.0, 168.0, 2500000, 2200000, 1.1),
    ("QGAJ", "Jessamy Solar", "Technology", "Solar", "NASDAQ", 23.4, 20.2, 7600000, 1800000, 4.2),
    ("QGAK", "Kestrow Banks", "Financial", "Banks - Regional", "NYSE", 32.1, 32.4, 900000, 1500000, 0.6),
    ("QGAL", "Lindqvist Leveraged Tech ETF", "Financial", "Exchange Traded Fund", "NASDAQ", 55.0, 51.0, 12000000,
     8000000, 1.5),
    ("QGAM", "Morrowfield Semis", "Technology", "Semiconductors", "NASDAQ", 61.0, 57.5, 3100000, 2000000, 1.6),
    ("QGAN", "Northollow Foods", "Consumer Defensive", "Packaged Foods", "NYSE", 9.8, 9.75, 1100000, 1300000, 0.8),
    ("QGSH", "Shortwell Labs", "Healthcare", "Diagnostics", "NASDAQ", 4.6, 3.9, 8800000, 1400000, 6.3),
    ("QGNB", "Nobarwick Holdings", "Industrials", "Conglomerates", "NYSE", 12.0, 11.0, 2600000, 1600000, 1.6),
]
# not in the saved tables: a mover the shared export adds (average volume under the universe floor)
MOVER = ("QGMV", "Movrane Devices", "Technology", "Electronic Components", "NASDAQ", 7.7, 6.4, 3200000, 500000, 6.4)
GAINER_ONLY = ("QGGO", "Goswick Therapeutics", "Healthcare", "Biotechnology", "NASDAQ", 5.5, 4.2, 6400000, 900000, 7.1)
EXTRA = [  # the run's ETF and premium tickers, the hot list and the picks: bars only
    ("QGXL", 30.0), ("QGXS", 18.0), ("QGPR", 140.0), ("QGHT", 11.0), ("QGPK", 25.0)]
ALL = STOCKS + [MOVER, GAINER_ONLY]
SHORT_BARS = {"QGSH": 30}       # a symbol with too few daily bars
NO_BARS = {"QGNB"}              # a symbol no provider has bars for


def h(*parts):
    return int(hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:12], 16)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def q(s):
    s = str(s)
    return '"' + s.replace('"', '""') + '"' if ("," in s or '"' in s or h(s, "q") % 3 == 0) else s


def chg(s):
    return (s[5] / s[6] - 1) * 100


VIEWS = {
    111: ["No.", "Ticker", "Company", "Sector", "Industry", "Country", "Market Cap", "P/E", "Price", "Change", "Volume"],
    171: ["No.", "Ticker", "Beta", "ATR", "SMA20", "SMA50", "SMA200", "52W High", "52W Low", "RSI", "Price", "Change",
          "Change from Open", "Gap", "Volume"],
    141: ["No.", "Ticker", "Perf Week", "Perf Month", "Volatility W", "Volatility M", "Recom", "Average Volume",
          "Relative Volume", "Price", "Change", "Volume"],
    131: ["No.", "Ticker", "Market Cap", "Shares Outstanding", "Shares Float", "Insider Own", "Inst Own", "Short Float",
          "Short Ratio", "Average Volume", "Price", "Change", "Volume"],
    152: ["No.", "Ticker", "Company", "Price", "Change", "Volume", "After-Hours Close", "After-Hours Change",
          "After-Hours Volume"],
}
VIEW_NAMES = {111: "overview", 171: "technical", 141: "performance", 131: "ownership"}


def cells(s, view, saved):
    """one row of a table; saved: the market_screener job's saved file (full numbers), else an export (millions)"""
    t, name, sector, ind, exch, px, prev, vol, avg, rv = s
    cap = px * 25.0e6
    if view == 111:
        return [t, name, sector, ind, "USA", "%.2f" % (cap if saved else cap / 1e6), "-" if h(t) % 4 == 0 else "%.2f" % (
            8 + h(t, "pe") % 4000 / 100), px, "%.2f%%" % chg(s), vol]
    if view == 171:
        return [t, "%.2f" % (0.4 + h(t, "b") % 250 / 100), "%.2f" % (px * (0.03 + h(t, "atr") % 6 / 100)),
                "%.2f%%" % (h(t, "s20") % 3000 / 100 - 8), "%.2f%%" % (h(t, "s50") % 4000 / 100 - 12),
                "" if t == "QGAN" else "%.2f%%" % (h(t, "s200") % 6000 / 100 - 20), "%.2f%%" % -(h(t, "hi") % 5000 / 100),
                "%.2f%%" % (h(t, "lo") % 9000 / 100), "%.2f" % (30 + h(t, "rsi") % 5500 / 100), px, "%.2f%%" % chg(s),
                "%.2f%%" % (chg(s) * 0.4), "%.2f%%" % (chg(s) * 0.5), vol]
    if view == 141:
        return [t, "%.2f%%" % (h(t, "w") % 3000 / 100 - 10), "-" if t == "QGAD" else "%.2f%%" % (h(t, "m") % 5000 / 100 - 20),
                "%.2f%%" % (2 + h(t, "vw") % 900 / 100), "%.2f%%" % (2 + h(t, "vm") % 700 / 100), "%.1f" % (1 + h(t, "r") % 30 / 10),
                "%.2f" % (avg if saved else avg / 1e3), "%.2f" % rv, px, "%.2f%%" % chg(s), vol]
    if view == 131:
        fl = 25.0e6 * (0.5 + h(t, "fl") % 50 / 100)
        return [t, "%.2f" % (cap if saved else cap / 1e6), "%.2f" % (25.0e6 if saved else 25.0), "" if t == "QGAK" else
                "%.2f" % (fl if saved else fl / 1e6), "%.2f%%" % (h(t, "io") % 2000 / 100), "%.2f%%" % (h(t, "ins") % 9000 / 100),
                "%.2f%%" % (h(t, "sf") % 3000 / 100), "%.2f" % (h(t, "sr") % 900 / 100), "%.2f" % (avg if saved else avg / 1e3),
                px, "%.2f%%" % chg(s), vol]
    # after hours
    ah = (h(t, "ah") % 1600) / 100 - 5
    return [t, name, px, "%.2f%%" % chg(s), vol, "%.2f" % (px * (1 + ah / 100)), "%.2f%%" % ah,
            "-" if t == "QGAD" else str(2000 + h(t, "ahv") % 90000)]


def table_text(view, rows, saved, bom=True):
    body = [VIEWS[view]] + [[i] + cells(s, view, saved) for i, s in enumerate(rows, 1)]
    return ("﻿" if bom else "") + "\r\n".join(",".join(q(c) for c in r) for r in body) + "\r\n"


def daily_bars(sym, base, days):
    """the last `days` trading days up to DAY: a seeded walk"""
    out, d, px = [], cal.days_from_civil(DAY), base
    want = []
    while len(want) < days:
        if cal.is_trading_day(cal.civil_from_days(d)):
            want.append(d)
        d -= 1
    want.reverse()
    for k, d in enumerate(want):
        step = (h(sym, d) % 1000 - 500) / 10000.0
        o = round(px, 2)
        c = round(px * (1 + step), 2)
        hi = round(max(o, c) * (1 + h(sym, d, "h") % 300 / 10000.0), 2)
        lo = round(min(o, c) * (1 - h(sym, d, "l") % 300 / 10000.0), 2)
        v = 500000 + h(sym, d, "v") % 4000000
        out.append((d, o, hi, lo, c, v))
        px = c
    return out


def base_price(sym):
    for s in ALL:
        if s[0] == sym:
            return s[6]
    for t, p in EXTRA:
        if t == sym:
            return p
    return 10.0


def n_daily(sym):
    return SHORT_BARS.get(sym, 50)


def intraday(sym, start, end):
    """5 minute bars from start to end on trading days, 04:00-20:00 ET, some missing"""
    out = []
    t = start - start % 300
    px = base_price(sym)
    while t < end:
        e = cal.to_et(t)
        m = e.minute
        if cal.is_trading_day(e.date) and 240 <= m < 1200 and h(sym, t) % 2 == 0 and (570 <= m < 960 or h(sym, t, "x") % 8 == 0):
            step = (h(sym, t, "s") % 200 - 95) / 10000.0
            o = round(px, 3)
            c = round(px * (1 + step), 3)
            out.append((t, o, round(max(o, c) * 1.001, 3), round(min(o, c) * 0.999, 3), c,
                        200 + h(sym, t, "v") % 40000))
            px = c
        t += 300
    return out


def alpaca_bars(sym, tf, start, end):
    if sym in NO_BARS:
        return None
    if tf == "1Day":
        return [{"t": iso_utc(cal.from_et(cal.civil_from_days(d), 0)), "o": o, "h": hi, "l": lo, "c": c, "v": v,
                 "n": 100 + v % 900, "vw": round((hi + lo + c) / 3, 4)}
                for d, o, hi, lo, c, v in daily_bars(sym, base_price(sym), n_daily(sym))
                if cal.from_et(cal.civil_from_days(d), 0) >= start]
    return [{"t": iso_utc(t), "o": o, "h": hi, "l": lo, "c": c, "v": v, "n": 5 + v % 50, "vw": round((hi + lo) / 2, 4)}
            for t, o, hi, lo, c, v in intraday(sym, start, end)]


def yahoo_chart(sym, interval, p1, p2):
    if sym in NO_BARS:
        return json.dumps({"chart": {"result": None, "error": {"code": "Not Found", "description": "No data found"}}})
    if interval == "1d":
        rows = [(cal.from_et(cal.civil_from_days(d), 570), o, hi, lo, c, v)
                for d, o, hi, lo, c, v in daily_bars(sym, base_price(sym), n_daily(sym))
                if p1 <= cal.from_et(cal.civil_from_days(d), 570) <= p2]
    else:
        rows = intraday(sym, p1, p2)
    return json.dumps({"chart": {"result": [{
        "meta": {"symbol": sym, "currency": "USD", "dataGranularity": interval},
        "timestamp": [r[0] for r in rows],
        "indicators": {"quote": [{"open": [r[1] for r in rows], "high": [r[2] for r in rows], "low": [r[3] for r in rows],
                                  "close": [r[4] for r in rows], "volume": [r[5] for r in rows]}],
                       "adjclose": [{"adjclose": [r[4] for r in rows]}]} if interval == "1d" else
        {"quote": [{"open": [r[1] for r in rows], "high": [r[2] for r in rows], "low": [r[3] for r in rows],
                    "close": [r[4] for r in rows], "volume": [r[5] for r in rows]}]}}], "error": None}})


def yquote(s):
    t, name, _sec, _ind, _ex, px, prev, vol, _avg, _rv = s
    return {"symbol": t, "longName": "" if t == "QGAJ" else name, "shortName": name.split(" ")[0],
            "regularMarketPrice": px, "regularMarketChangePercent": chg(s), "regularMarketVolume": vol,
            "marketCap": int(px * 25e6)}


class Synth(Fetcher):
    def __init__(self, rec):
        self.rec, self.now, self.n, self.seen, self.fail_exports = rec, 0, 0, {}, False

    def save(self, r, body, ext="json"):
        url = full_url(r)
        if url in self.seen:
            return Response(200, self.seen[url])
        self.n += 1
        name = "%03d_%s.%s" % (self.n, r.label, ext)
        with open(os.path.join(self.rec, name), "w") as f:
            f.write(body)
        with open(os.path.join(self.rec, "index.tsv"), "a") as f:
            f.write(name + "\t" + url + "\n")
        self.seen[url] = body
        return Response(200, body)

    def get(self, r):
        p = dict(r.params)
        u = r.url
        if u.endswith("/export"):
            if self.fail_exports:
                return self.save(r, "<html><body>Too many requests</body></html>\n", "html")
            ex = {"exch_nasd": "NASDAQ", "exch_nyse": "NYSE", "exch_amex": "AMEX"}
            f = p.get("f", "").split(",")
            e = next((ex[x] for x in f if x in ex), None)
            v = int(p["v"])
            rows = [s for s in ALL if s[4] == e and s[0] != "QGNB"]
            if v == 171 and e == "AMEX":
                rows = []                       # an exchange with no rows: the header only
            if v == 152:
                rows = [s for s in rows if s[0] not in ("QGAK",)]
            return self.save(r, table_text(v, rows, False, bom=(v != 141)), "csv")
        if u.endswith("/getcrumb"):
            return self.save(r, "QGcrumb4\n", "txt")
        if u.endswith("/") and "yahoo" in r.label:
            return self.save(r, "", "txt")
        if u.endswith("/screener/predefined/saved"):
            pick = sorted([s for s in ALL if s[5] > s[6]], key=lambda s: -chg(s))
            return self.save(r, json.dumps({"finance": {"result": [{"id": p["scrIds"], "quotes": [yquote(s) for s in pick]}],
                                                        "error": None}}))
        if u.endswith("/v2/stocks/bars"):
            start = parse_t(p["start"])
            end = parse_t(p["end"]) if "end" in p else self.now
            b = {}
            for s in p["symbols"].split(","):
                x = alpaca_bars(s, p["timeframe"], start, end)
                if x:
                    b[s] = x
            return self.save(r, json.dumps({"bars": b, "next_page_token": None}))
        if "/v8/finance/chart/" in u:
            return self.save(r, yahoo_chart(u.rsplit("/", 1)[1], p["interval"], int(p["period1"]), int(p["period2"])))
        return Response(0, "", "no synthetic answer")


def news_items():
    """the news store's items (invented headlines), by day"""
    items = []

    def add(sym, minute, title, rating="", tags=None, subjects=None, apis=("finviz",), day=DAY, fetched_after=0):
        i = nitem.Item()
        i.time = cal.from_et(day, minute)
        i.title = title
        i.id = nitem.item_id(title, i.time)
        i.symbols = list(sym)
        i.api = apis[0]
        i.apis = list(apis)
        i.tags = list(tags or [])
        i.fetched = i.time + 60 + fetched_after
        i.rating = rating
        i.rating_rule = "synthetic" if rating else ""
        i.rating_conf = 0.5 if rating else 0.0
        i.subjects = list(subjects) if subjects is not None else list(sym)
        items.append(i)
    prev = cal.Date(2026, 12, 7)
    old = cal.Date(2026, 11, 27)
    add(["QGAB"], 545, "Ashbrook Turbines wins grid contract", "up_lot")
    add(["QGAB"], 560, "Ashbrook Turbines quarter revenue beats", "up_little", tags=["Earnings"])
    add(["QGAB", "QGAD"], 400, "Ashbrook Turbines to buy Dunmere Logistics unit", "explode", subjects=["QGAB"], day=prev)
    add(["QGAC"], 500, "Corvale Genomics trading halted pending news", "up_lot", apis=("nasdaq_halts", "finviz"))
    add(["QGAC"], 501, "Corvale Genomics FDA approval for lead program", "down_lot", subjects=[])
    add(["QGAC"], 501, "Corvale Genomics prices stock offering", "up_lot", subjects=["qgac"])
    add(["QGAE"], 610, "Elmscar Software raises outlook", "up_lot", tags=["Guidance", "Analyst"], apis=("alpaca", "finviz"))
    add(["QGAE"], 610, "Elmscar Software CEO steps down", "down_lot")
    add(["QGAJ"], 300, "Jessamy Solar sector note", "", day=old)
    add(["QGAJ"], 700, "Jessamy Solar short interest climbs", "up_little", fetched_after=7200)
    add(["QGAM", "QGAE"], 590, "Chip names rally on order book", "up_little", subjects=["QGAM"], tags=["Product", ""])
    add(["QGSH"], 520, "Shortwell Labs settles lawsuit", "up_lot")
    add(["QGHT"], 600, "Hotfield gets a mention", "explode")
    by = {}
    for i in items:
        by.setdefault(cal.iso(cal.to_et(i.time).date), []).append(i)
    return by


def settings(sep, backup=False):
    with open(os.path.join(REPO, "etc/sip_gather.json")) as f:
        st = json.load(f)
    st.pop("_comment", None)
    st.update({"finviz_max_age": 8.0, "history": "2mo", "min_bars": 40, "intraday_period": "2d", "candidates": 6,
               "daytrade_gainers": 4, "movers_avg_volume": "Over 300K", "gainers_avg_volume": "Over 100K",
               "movers_min_rel_volume": 1.5, "news_hot_max_age_min": 300, "alpaca_gainers_top": 3,
               "finviz_auth": "{not a key}"})
    st["model_params"]["sip"]["premium_regime_symbols"] = ["QGIA", "QGIB", "QGIC"]   # invented index stand-ins
    if backup:   # other export filters: answers of their own (the paid export does not answer them)
        st.update({"movers_min_price": 3.0, "gainers_min_price": 3.0})
    if sep:
        st.update({"separate_finviz_exports": True, "finviz_countries": "usa", "movers_min_change": 0.05})
    return json.dumps(st, indent=1) + "\n"


def main():
    for d in ("in", "prod_root", "prod_root_backup", "seed", "recorded"):
        shutil.rmtree(os.path.join(HERE, d), ignore_errors=True)
    tables = os.path.join(HERE, "in/var/stock_market_data")
    stamp = "20261208_101500"
    for v, name in VIEW_NAMES.items():
        rows = [s for s in STOCKS if not (v == 141 and s[0] == "QGAN")]
        write(os.path.join(tables, "finvizelite_%s_stock_table_%s_%d.csv" % (name, stamp, T_TABLES)),
              table_text(v, rows, True))
    # an older overview table (left out: the newest wins) and a file that is not a table
    write(os.path.join(tables, "finvizelite_overview_stock_table_20261208_080000_%d.csv" % at(480)),
          "Ticker,Company,Price\nQGZZ,Zedwick Old,5\n")
    write(os.path.join(tables, "notes.txt"), "not a table\n")
    prof = ["No.,Ticker,Company,Sector,Industry,Market Cap,Shares Float,Short Float,Short Ratio,Earnings Date"]
    dates = ["12/10/2026 4:30:00 PM", "12/9/2026", "-", "13/40/2026", "1/22/2027 8:00:00 am", ""]
    for i, s in enumerate(STOCKS + [MOVER], 1):
        prof.append(",".join(q(c) for c in [i, s[0], s[1], s[2], s[3], "%.2fB" % (s[5] * 0.025),
                                            "%.2fM" % (12 + h(s[0], "f") % 30), "%.2f%%" % (h(s[0], "sf") % 3000 / 100),
                                            "" if s[0] == "QGAK" else "%.2f" % (h(s[0], "sr") % 900 / 100),
                                            dates[i % len(dates)]]))
    prof.append("99,qgab,Duplicate Row,X,Y,1B,1M,1%,1,")
    write(os.path.join(tables, "finvizelite_profile_stock_table_%s_%d.csv" % (stamp, T_TABLES)), "\r\n".join(prof) + "\r\n")
    eff = os.path.join(HERE, "in/var/osa_sip_run_cpp")
    write(os.path.join(eff, "etf_effective.json"), json.dumps(
        {"generated": "2026-12-08T09:20:00", "generated_epoch": at(560), "selected": ["qgxl", " QGXS ", "", 7]}, indent=1) + "\n")
    write(os.path.join(eff, "premium_effective.json"), json.dumps(
        {"generated": {"by": "list builder"}, "generated_epoch": "%d" % (at(560) - 86400), "selected": ["QGPR"]}) + "\n")
    hot = {"items": [
        {"symbol": "QGHT", "rating": "explode", "published": iso_utc(at(600)), "fresh_at": iso_utc(at(601)), "title": "x"},
        {"symbol": "QGAB", "rating": "up_lot", "published": iso_utc(at(546)), "fresh_at": ""},
        {"symbol": "QGAN", "rating": "down_lot", "published": iso_utc(at(500)), "fresh_at": ""},
        {"symbol": "QGOLD", "rating": "up_lot", "published": iso_utc(at(100)), "fresh_at": ""},
        {"symbol": "QGFUT", "rating": "up_lot", "published": iso_utc(at(1100)), "fresh_at": iso_utc(at(1100))},
        {"symbol": "QGBAD", "rating": "up_lot", "published": "not a time"}]}
    write(os.path.join(HERE, "in/news/hot/hot_list.json"), json.dumps(hot, indent=1) + "\n")
    picks = {"picks": [
        {"ticker": "QGPK", "side": "long", "sessions": ["pre", "regular", "post"], "priority": 2,
         "created": "2026-12-08T07:00:00", "expires_at": "2026-12-08T20:00:00", "source": "feed"},
        {"ticker": "QGAK", "side": "long", "priority": 1, "created": "2026-12-08T06:00:00",
         "expires_at": "2026-12-08T12:00:00", "source": "manual:desk"},
        {"ticker": "QGSHT", "side": "short", "created": "2026-12-08T06:00:00", "expires_at": "2026-12-09T00:00:00"},
        {"ticker": "QGEXP", "side": "long", "created": "2026-12-07T06:00:00", "expires_at": "2026-12-07T20:00:00"}]}
    write(os.path.join(HERE, "in/picks/active.json"), json.dumps(picks, indent=1) + "\n")
    write(os.path.join(HERE, "in/all_stocks/QGAE/QGAE.html"), "<html><body>report</body></html>\n")
    # the output roots' contents before the runs
    scan = {"at": iso_utc(at(628)), "seen": [
        {"Ticker": "QGAC", "Company": "Corvale Genomics", "Price": 6.4, "Change": 0.31, "Volume": 25000000,
         "Dollar_Volume": 160000000.0, "Spread_Pct": 0.4, "Reference_Close": 5.1, "Exchange": "NASDAQ"},
        {"Ticker": "QGPN", "Company": "Pennyfold", "Price": 1.2, "Change": 0.8, "Volume": 9000000,
         "Dollar_Volume": 10800000.0, "Spread_Pct": 0.5, "Reference_Close": 0.66, "Exchange": "NASDAQ"},
        {"Ticker": "QGSC", "Company": "Scanley Robotics", "Price": 9.1, "Change": 0.22, "Volume": 1500000,
         "Dollar_Volume": 13650000.0, "Spread_Pct": 1.0, "Reference_Close": 7.45, "Exchange": "NYSE",
         "Source": "Alpaca SIP gainers (pre)"},
        {"Ticker": "QGWS", "Company": "Wide Spread Co", "Price": 4.0, "Change": 0.5, "Volume": 900000,
         "Dollar_Volume": 3600000.0, "Spread_Pct": 9.0, "Reference_Close": 2.66, "Exchange": "NYSE"},
        {"Ticker": "QGLD", "Company": "Low Dollar Co", "Price": 3.0, "Change": 0.4, "Volume": 100000,
         "Dollar_Volume": 300000.0, "Spread_Pct": 0.8, "Reference_Close": 2.14, "Exchange": "AMEX"},
        {"Ticker": "QGTP", "Company": "Past Top Co", "Price": 8.0, "Change": 0.2, "Volume": 1000000,
         "Dollar_Volume": 8000000.0, "Spread_Pct": 0.8, "Reference_Close": 6.6, "Exchange": "AMEX"}]}
    for o in ("out_a", "out_d", "out_e"):
        write(os.path.join(HERE, "seed", o, "var/osa_sip/scan/alpaca_scan.json"), json.dumps(scan, indent=1) + "\n")
    write(os.path.join(HERE, "seed/out_b/var/stock_market_data/README.txt"), "no saved tables in this output root\n")
    uni = ["Ticker,Company,Sector,Industry,Price,Change,Volume,Avg_Volume,Market_Cap,Source"]
    for s in STOCKS[:9]:
        uni.append(",".join(q(c) for c in [s[0], s[1], s[2], s[3], s[5], "%.4f" % (chg(s) / 100), s[7],
                                            "" if s[0] == "QGAD" else s[8], int(s[5] * 25e6), "Nasdaq screener"]))
    uni.append(",Nameless,,,1,0,1,1,1,Nasdaq screener")
    write(os.path.join(HERE, "seed/out_b/var/osa_screener/universe.csv"), "\n".join(uni) + "\n")
    # the data roots
    with open(os.path.join(REPO, "etc/providers.json")) as f:
        prov = json.load(f)
    owner = json.dumps({"schema": "feeds_owner/1", "owner": "osa"}) + "\n"
    by_day = news_items()
    for d, free in (("osa", False), ("prod_root_backup", True)):
        p = copy.deepcopy(prov)
        if free:   # the free bars alone (a paid provider never follows a free one)
            p["services"]["quotes"]["chain"] = [c for c in p["services"]["quotes"]["chain"] if c["name"] == "yfinance"]
        write(os.path.join(HERE, d, "etc/providers.json"), json.dumps(p, indent=1) + "\n")
        write(os.path.join(HERE, d, "etc/feeds_owner.json"), owner)
        with open(os.path.join(REPO, "etc/sip_plan.json")) as f:   # the plan's layout (--run), the data root's own
            write(os.path.join(HERE, d, "etc/sip_plan.json"), f.read())
        for day, its in by_day.items():
            write(os.path.join(HERE, d, "news/items", day + ".jsonl"), "".join(nitem.to_line(i) + "\n" for i in its))
    write(os.path.join(HERE, "settings.json"), settings(False))
    write(os.path.join(HERE, "settings_sep.json"), settings(True))
    write(os.path.join(HERE, "settings_backup.json"), settings(False, True))
    rec = os.path.join(HERE, "recorded")
    os.makedirs(rec)
    open(os.path.join(rec, "index.tsv"), "w").close()
    with open(os.path.join(HERE, "runs.json"), "w") as f:
        json.dump(RUNS, f, indent=1)
        f.write("\n")
    synth = Synth(rec)
    tmp = tempfile.mkdtemp(prefix="sip_gather_synth_")
    old = os.environ.get("OSA_PUBLIC_DATA"), os.environ.get("OSA_PUBLIC_OSA_DATA")

    class Rec(gather_cli.RecordedFetcher):
        def load(self, d):
            return True, ""

        def get(self, r):
            return synth.get(r)
    orig = gather_cli.RecordedFetcher
    gather_cli.RecordedFetcher = Rec
    try:
        shutil.copytree(os.path.join(HERE, "in"), os.path.join(tmp, "in"))
        for run in RUNS:
            st = os.path.join(tmp, "state_" + run["state"])
            shutil.copytree(os.path.join(HERE, run["prod_root"]), st)
            out = os.path.join(tmp, run["out"])
            if os.path.isdir(os.path.join(HERE, "seed", run["out"])):
                shutil.copytree(os.path.join(HERE, "seed", run["out"]), out)
            argv = run["argv"]
            synth.now = int(argv[argv.index("--now") + 1])
            synth.fail_exports = run["prod_root"] == "prod_root_backup"
            os.environ["OSA_PUBLIC_DATA"] = st
            os.environ["OSA_PUBLIC_OSA_DATA"] = os.path.join(tmp, "in")
            e, o = io.StringIO(), io.StringIO()
            rc = gather_cli.main(argv + ["--recorded", rec, "--out", out, "--settings",
                                         os.path.join(HERE, run["settings"])], o, e)
            print(run["out"], "rc", rc, e.getvalue().strip(), o.getvalue().replace("\n", " "))
    finally:
        gather_cli.RecordedFetcher = orig
        for k, v in zip(("OSA_PUBLIC_DATA", "OSA_PUBLIC_OSA_DATA"), old):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp)
    print("%d answers in %s" % (synth.n, rec))


if __name__ == "__main__":
    main()
