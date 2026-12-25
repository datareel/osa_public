# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Writes the synthetic inputs of the market chain replay parity test (python3 make_inputs.py, from this folder):
  in/         the input root: the SIP report lists and the day trade picks (invented QZ.. tickers, not listings; the asset list takes
              letters only)
  prod_root/         a data root where osa_prod owns the feeds (the paid providers first, as etc/providers.json)
  prod_root_yahoo/   the same with the free Yahoo providers first in every chain (the backup's readers)
  recorded/   saved answers and index.tsv ("<file>\\t<the twin's request name>"), made by running the twin's replays
              (runs.json) against a synthesizer: every table row, snapshot, bar and quote is invented (seeded).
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
from osa.data.market import cli as mcli  # noqa: E402
from osa.data.market.bars import iso_utc, parse_t  # noqa: E402
from osa.data.news.source import Fetcher, Response, full_url  # noqa: E402

DAY = cal.Date(2026, 12, 8)
NOW = cal.from_et(DAY, 600, 30)              # Tue 10:00:30 ET
PREV = cal.from_et(cal.Date(2026, 12, 7), 0)
# ticker, company, exchange, price, previous close, volume (the table's and the snapshot's)
STOCKS = [
    ("QZMA", "Quillmoor Robotics", "NASDAQ", 12.34, 10.80, 5300000),
    ("QZMB", "Marrowind Labs, Inc.", "NASDAQ", 3.405, 3.10, 12000000),
    ("QZMC", "Tessgrove Energy", "NYSE", 47.5, 49.9, 2100000),
    ("QZMD", "Ottercliff Foods", "NYSE", 8.02, 7.30, 900000),
    ("QZME", "Brindlemark Bio", "NASDAQ", 1.12, 1.45, 30000000),
    ("QZMF", "Saltfen Mining", "AMEX", 22.0, 21.95, 450000),
    ("QZMG", "Harrowgate Retail", "NYSE", 66.75, 60.10, 3300000),
    ("QZEE", "Emberquay Semis", "NASDAQ", 128.0, 126.5, 7000000),
]
RUNS = [
    {"prod_root": "prod_root", "argv": ["replay", "quotes", "--now", str(NOW), "--usec", "616739"]},
    {"prod_root": "prod_root", "argv": ["replay", "snapshots", "--now", str(NOW), "--feed", "sip"]},
    {"prod_root": "prod_root", "argv": ["replay", "snapshots", "--now", str(NOW), "--feed", "boats"]},
    {"prod_root": "prod_root", "argv": ["replay", "gainers", "--now", str(NOW)]},
    {"prod_root": "prod_root", "argv": ["replay", "screener", "--now", str(NOW)]},
    {"prod_root": "prod_root", "argv": ["replay", "fundamentals", "--now", str(NOW), "--symbols", "QZEE"]},
    {"prod_root": "prod_root", "argv": ["replay", "screener", "--now", str(NOW + 600)]},
    {"prod_root": "prod_root_yahoo", "out": "out_yahoo", "argv": ["replay", "snapshots", "--now", str(NOW + 60), "--feed", "sip"]},
    {"prod_root": "prod_root_yahoo", "out": "out_yahoo", "argv": ["replay", "gainers", "--now", str(NOW + 60)]},
    {"prod_root": "prod_root_yahoo", "out": "out_yahoo", "argv": ["replay", "screener", "--now", str(NOW + 7200)]},
    {"prod_root": "prod_root_yahoo", "out": "out_yahoo", "argv": ["replay", "fundamentals", "--now", str(NOW + 7200), "--symbols", "QZEE"]},
    # the FAM company fundamentals: the paid path (export tables, company rows, EDGAR, corporate actions, the split
    # calendar, the key fill), then the same with every entry fresh, the pool from a saved table, the free backup
    {"prod_root": "prod_root", "out": "out_fam", "argv": ["replay", "fam-fundamentals", "--now", str(NOW), "--no-pool", "--symbols",
                                            "QZMA,QZMB,qzmc,QZMD,QZME,QZMF,SPY,QZMA,QZMZ"]},
    {"prod_root": "prod_root", "out": "out_fam", "argv": ["replay", "fam-fundamentals", "--now", str(NOW + 3600), "--no-pool", "--symbols",
                                            "QZMA,QZMB", "--epoch", str(NOW) + ".75"]},
    {"prod_root": "prod_root", "out": "out_fam", "argv": ["replay", "fam-fundamentals", "--now", str(NOW + 7200), "--max-age-h", "1.5",
                                            "--symbols", "QZMD"]},
    {"prod_root": "prod_root_yahoo", "out": "out_fam_yahoo", "argv": ["replay", "fam-fundamentals", "--now", str(NOW), "--no-pool",
                                                        "--symbols", "QZMA,QZMC,QZMF,QZMZ"]},
]


def h(*parts):
    return int(hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:12], 16)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def q(s):
    return '"' + str(s).replace('"', '""') + '"'


def table(view, exch, band):
    rows = [s for s in STOCKS if exch is None or s[2] == exch]
    if band:
        lo, hi = band
        rows = [s for s in rows if lo <= s[3] <= hi]
    if exch == "AMEX" and view == 171:
        rows = []                                   # an exchange with no rows: the header only
    if view == 111:
        head = ["No.", "Ticker", "Company", "Sector", "Industry", "Country", "Market Cap", "P/E", "Price", "Change", "Volume"]
        body = [[i, s[0], s[1], "Technology", "Software - Application", "USA", "%.2f" % (s[3] * 210.5), "" if i % 3 else "18.40",
                 s[3], "%.2f%%" % ((s[3] / s[4] - 1) * 100), s[5]] for i, s in enumerate(rows, 1)]
    elif view == 171:
        head = ["No.", "Ticker", "Beta", "ATR", "SMA20", "RSI", "Price", "Change", "Volume"]
        body = [[i, s[0], "%.2f" % (0.5 + h(s[0], "b") % 200 / 100), "%.2f" % (s[3] * 0.04), "%.2f%%" % (h(s[0]) % 900 / 100 - 4),
                 "%.2f" % (30 + h(s[0], "r") % 4000 / 100), s[3], "%.2f%%" % ((s[3] / s[4] - 1) * 100), s[5]]
                for i, s in enumerate(rows, 1)]
    elif view == 141:
        head = ["No.", "Ticker", "Perf Week", "Perf Month", "Volatility W", "Recom", "Avg Volume", "Price", "Change", "Volume"]
        body = [[i, s[0], "%.2f%%" % (h(s[0], "w") % 2000 / 100 - 10), "-" if i == 2 else "%.2f%%" % (h(s[0], "m") % 3000 / 100 - 15),
                 "%.2f%%" % (h(s[0], "v") % 800 / 100), "2.10", "%.2fM" % (s[5] / 1e6), s[3],
                 "%.2f%%" % ((s[3] / s[4] - 1) * 100), s[5]] for i, s in enumerate(rows, 1)]
    elif view == 131:
        head = ["No.", "Ticker", "Market Cap", "Shares Outstanding", "Shares Float", "Short Float", "Short Ratio",
                "Average Volume", "Price", "Change", "Volume"]
        body = [[i, s[0], "%.2f" % (s[3] * 210.5), "%.2f" % 210.5, "" if i == 3 else "%.2f" % 180.25,
                 "%.2f%%" % (h(s[0], "sf") % 3000 / 100), "%.2f" % (h(s[0], "sr") % 900 / 100), "%.2f" % (s[5] / 1e3 * 0.9),
                 s[3], "%.2f%%" % ((s[3] / s[4] - 1) * 100), s[5]] for i, s in enumerate(rows, 1)]
    else:   # 152, the profile table
        head = ["No.", "Ticker", "Company", "Sector", "Industry", "Market Cap", "Shares Float", "Short Float", "Short Ratio",
                "Earnings"]
        body = [[i, s[0], s[1], "Technology", "Semiconductors", "%.2f" % (s[3] * 210.5), "%.2f" % 180.25,
                 "-" if i == 4 else "%.2f%%" % (h(s[0], "sf") % 3000 / 100), "%.2f" % (h(s[0], "sr") % 900 / 100),
                 "Jan 28 AMC"] for i, s in enumerate(rows, 1)]
    return "﻿" + "\r\n".join(",".join(q(c) for c in r) for r in [head] + body) + "\r\n"


def snapshot(s, t):
    sym, _, _, px, prev, vol = s
    last = round(px * (1 + (h(sym, t) % 21 - 10) / 1000), 4)
    return {"latestTrade": {"t": iso_utc(t - h(sym, "lag") % 50) + "", "x": "V", "p": last, "s": 100},
            "latestQuote": {"ap": round(last * 1.002, 4), "bp": round(last * 0.998, 4), "t": iso_utc(t - 3)},
            "minuteBar": {"t": iso_utc(t - t % 60 - 60), "o": last, "h": last, "l": last, "c": last, "v": 1200},
            "dailyBar": {"t": iso_utc(cal.from_et(DAY, 0)), "o": prev, "h": max(px, prev), "l": min(px, prev), "c": last,
                         "v": vol, "vw": round((px + prev) / 2, 3)},
            "prevDailyBar": {"t": iso_utc(PREV), "o": prev, "h": prev, "l": prev, "c": prev, "v": vol // 2, "vw": prev}}


def minute_bars(sym, start, end):
    out = []
    t = start - start % 60
    while t < end:
        if h(sym, t) % 5 == 0:
            px = next(s[3] for s in STOCKS if s[0] == sym)
            v = 100 + h(sym, t, "v") % 5000
            out.append({"t": iso_utc(t), "o": px, "h": px, "l": px, "c": px, "v": v, "n": 3,
                        "vw": round(px * (1 + (h(sym, t, "w") % 11 - 5) / 1000), 4)})
        t += 60
    return out


def yquote(s, t):
    sym, name, exch, px, prev, vol = s
    return {"symbol": sym, "longName": "" if sym == "QZMD" else name, "shortName": name.split(",")[0],
            "quoteType": "ETF" if sym == "QZMF" else "EQUITY", "fullExchangeName": {"NASDAQ": "NasdaqGS"}.get(exch, exch),
            "regularMarketPrice": px, "regularMarketTime": t - 30, "regularMarketChangePercent": (px / prev - 1) * 100,
            "regularMarketPreviousClose": prev, "regularMarketVolume": vol, "marketCap": int(px * 210.5e6),
            "preMarketPrice": round(px * 0.99, 2), "preMarketTime": t - 3600}


# ---- the FAM answers: invented fundamentals per company (seeded), some keys left out on purpose
FAM_FACTS = {   # ticker: (book/sh, debt/equity, current ratio, EPS ttm, forward P/E, ROE, margin, CIK or None)
    "QZMA": (8.1, 0.35, 2.1, 1.42, 14.2, "21.30%", "15.10%", 9900101),
    "QZMB": (-0.6, -1.8, 0.62, -0.95, "-", "-", "-48.20%", 9900102),
    "QZMC": (30.2, 1.4, 1.05, 2.9, 22.4, "9.80%", "6.40%", None),
    "QZMD": (4.4, 0.9, 1.3, 0.31, 31.0, "4.10%", "2.20%", None),
    "QZME": (0.4, 2.6, 0.8, -0.22, "-", "-12.00%", "-30.50%", 9900105),
    "QZMF": (21.9, 0.0, 9.9, 0.0, "-", "-", "-", None),
    "QZMG": (12.0, 0.5, 1.6, 3.3, 18.0, "14.90%", "9.90%", None),
    "QZEE": (40.0, 0.2, 3.1, 4.4, 26.0, "28.00%", "24.00%", None),
}
FAM_VIEWS = {
    111: ["No.", "Ticker", "Company", "Sector", "Industry", "Country", "Market Cap", "P/E", "Price", "Change", "Volume"],
    121: ["No.", "Ticker", "Market Cap", "P/E", "Forward P/E", "PEG", "P/S", "P/B", "Price", "Change", "Volume"],
    161: ["No.", "Ticker", "Market Cap", "Dividend Yield", "Return on Assets", "Return on Equity", "Current Ratio",
          "Quick Ratio", "Total Debt/Equity", "Gross Margin", "Operating Margin", "Profit Margin", "Price", "Change", "Volume"],
    131: ["No.", "Ticker", "Market Cap", "Shares Outstanding", "Shares Float", "Insider Ownership",
          "Institutional Ownership", "Short Float", "Short Ratio", "Average Volume", "Price", "Change", "Volume"],
}


def fam_cells(s):
    """every column a FAM table or company row may carry, as the export writes them"""
    sym, name, exch, px, prev, vol = s
    book, de, cr, eps, fpe, roe, pm, _cik = FAM_FACTS[sym]
    fund = sym == "QZMF"
    cap = px * 210.5
    return {
        "Ticker": sym, "Company": name, "Sector": "Financial" if fund else "Technology",
        "Industry": "Exchange Traded Fund" if fund else "Semiconductors", "Country": "USA", "Exchange": {"NASDAQ": "NASD"}.get(exch, exch),
        "Security Type": "ETF" if fund else "Stock", "Market Cap": "%.2f" % cap, "P/E": "-" if eps <= 0 else "%.2f" % (px / eps),
        "Forward P/E": fpe if fpe == "-" else "%.2f" % fpe, "PEG": "%.2f" % (0.4 + h(sym, "peg") % 300 / 100),
        "P/S": "%.2f" % (0.5 + h(sym, "ps") % 900 / 100), "P/B": "%.2f" % (px / book), "Price": "%.2f" % px,
        "Change": "%.2f%%" % ((px / prev - 1) * 100), "Volume": str(vol), "Dividend Yield": "-" if sym in ("QZMB", "QZME") else "1.20%",
        "Return on Assets": "%.2f%%" % (h(sym, "roa") % 1500 / 100 - 3), "Return on Equity": roe, "Current Ratio": "%.2f" % cr,
        "Quick Ratio": "%.2f" % (cr * 0.8), "Total Debt/Equity": "%.2f" % de, "Gross Margin": "%.2f%%" % (20 + h(sym, "gm") % 4000 / 100),
        "Operating Margin": "%.2f%%" % (h(sym, "om") % 3000 / 100 - 10), "Profit Margin": pm, "Shares Outstanding": "210.50",
        "Shares Float": "180.25", "Insider Ownership": "%.2f%%" % (h(sym, "io") % 2000 / 100),
        "Institutional Ownership": "%.2f%%" % (h(sym, "ins") % 9000 / 100), "Short Float": "%.2f%%" % (h(sym, "sf") % 3000 / 100),
        "Short Ratio": "%.2f" % (h(sym, "sr") % 900 / 100), "Average Volume": "%.2f" % (vol / 1e3 * 0.9),
        "Enterprise Value": "%.2f" % (cap * 1.1), "Prev Close": "%.2f" % prev, "EPS (ttm)": "%.2f" % eps,
        "Book/sh": "%.2f" % book, "EV/EBITDA": "" if sym == "QZMD" else "%.2f" % (6 + h(sym, "eve") % 2000 / 100),
        "EV/Sales": "%.2f" % (1 + h(sym, "evs") % 800 / 100), "Sales Growth Quarter Over Quarter": "%.2f%%" % (h(sym, "sg") % 4000 / 100 - 10),
        "EPS Growth Quarter Over Quarter": "%.2f%%" % (h(sym, "eg") % 6000 / 100 - 20),
        "P/Free Cash Flow": "-" if sym in ("QZMB", "QZME") else "%.2f" % (8 + h(sym, "pf") % 3000 / 100),
        "Cash/sh": "%.2f" % (px * 0.12), "Sales": "%.2f" % (cap * 0.7), "Income": "%.2f" % (cap * 0.7 * (0.1 if eps > 0 else -0.4)),
        "Dividend TTM": "-" if sym in ("QZMB", "QZME") else "%.2f" % (px * 0.012), "Payout Ratio": "18.00%",
        "Target Price": "" if sym == "QZMD" else "%.2f" % (px * 1.25), "Analyst Recom": "" if sym == "QZMD" else "2.10",
        "52-Week Range": "%.2f - %s" % (px * 0.6, "{:,.2f}".format(px * 1.9 * 10)), "Beta": "1.%02d" % (h(sym, "be") % 90),
        "Employees": str(100 + h(sym, "emp") % 90000), "Short Interest": "%.2f" % (h(sym, "si") % 2000 / 100),
    }


def fam_table(view, exch):
    head = FAM_VIEWS[view]
    rows = [s for s in STOCKS if exch is None or s[2] == exch]
    body = [[i] + [fam_cells(s).get(c, "") for c in head[1:]] for i, s in enumerate(rows, 1)]
    if view == 121 and exch == "NYSE":
        body = [r for r in body if r[1] != "QZMD"]            # a company missing from one table
    return "\ufeff" + "\r\n".join(",".join(q(c) for c in r) for r in [head] + body) + "\r\n"


def fam_row(sym):
    head = ["No.", "Ticker"] + sorted(k for k in fam_cells(STOCKS[0]) if k != "Ticker")
    rows = [s for s in STOCKS if s[0] == sym and sym not in ("QZMC",)]   # QZMC: no company row
    body = [[1] + [fam_cells(s)[c] for c in head[1:]] for s in rows]
    return "\ufeff" + "\r\n".join(",".join(q(c) for c in r) for r in [head] + body) + "\r\n"


def fam_summary(sym):
    s = next((s for s in STOCKS if s[0] == sym), None)
    if s is None:
        return json.dumps({"quoteSummary": {"result": None, "error": {"code": "Not Found", "description": "No data found"}}})
    _sym, name, exch, px, prev, vol = s
    book, de, cr, eps, fpe, _roe, _pm, _cik = FAM_FACTS[sym]
    fund = sym == "QZMF"
    fd = {"currentPrice": {"raw": px}, "targetMeanPrice": {"raw": round(px * 1.18, 2)}, "recommendationMean": {"raw": 2.4},
          "operatingCashflow": {"raw": int(px * 9e6) * (1 if eps > 0 else -1)}, "totalCash": {"raw": int(px * 25e6)},
          "totalDebt": {"raw": int(abs(de) * 3e8)}, "ebitda": {"raw": int(px * 14e6) * (1 if eps > 0 else -1)},
          "currentRatio": {"raw": cr}, "debtToEquity": {"raw": de * 100}, "revenueGrowth": {"raw": 0.071},
          "financialCurrency": "USD"}
    if sym != "QZMC":
        fd["freeCashflow"] = {"raw": int(px * 6e6) * (1 if eps > 0 else -1)}
    ks = {"forwardEps": {"raw": round(px / fpe, 3) if fpe != "-" else -0.4}, "trailingEps": {"raw": eps},
          "pegRatio": {}, "priceToBook": {"raw": round(px / book, 3)}, "bookValue": {"raw": book},
          "enterpriseToEbitda": {"raw": 11.5}, "lastSplitFactor": "1:4" if sym == "QZME" else None,
          "lastSplitDate": {"raw": cal.from_et(cal.Date(2026, 5, 4), 0)} if sym == "QZME" else {}}
    sd = {"marketCap": {"raw": int(px * 210.5e6)}, "forwardPE": {"raw": fpe if fpe != "-" else None}, "beta": {"raw": 1.2}}
    return json.dumps({"quoteSummary": {"result": [{
        "financialData": fd, "defaultKeyStatistics": ks, "summaryDetail": sd,
        "price": {"longName": name, "exchange": {"NASDAQ": "NMS", "NYSE": "NYQ", "AMEX": "ASE"}[exch],
                  "quoteType": "ETF" if fund else "EQUITY"},
        "assetProfile": {"sector": "Technology", "industry": "Exchange Traded Fund" if fund else "Semiconductors",
                         "fullTimeEmployees": 1200},
        "quoteType": {"quoteType": "ETF" if fund else "EQUITY", "exchange": "NMS"}}], "error": None}})


def sec_tickers():
    return json.dumps({str(i): {"cik_str": f[7], "ticker": t, "title": t + " Corp"}
                       for i, (t, f) in enumerate(sorted(FAM_FACTS.items())) if f[7]})


def _fact(start, end, val, form, filed, fy="2026", fp="FY"):
    d = {"end": end, "val": val, "accn": "0009900000-26-000001", "fy": int(fy), "fp": fp, "form": form, "filed": filed}
    if start:
        d["start"] = start
    return d


def sec_facts(cik):
    sym = next(t for t, f in FAM_FACTS.items() if f[7] == cik)
    k = 1 if sym == "QZMA" else -1
    m = 1e6 * (1 + h(sym, "m") % 50)
    flow = lambda v: [_fact("2025-01-01", "2025-12-31", v * m, "10-K", "2026-02-20"),            # noqa: E731
                      _fact("2026-01-01", "2026-09-30", v * 0.8 * m, "10-Q", "2026-11-05", fp="Q3"),
                      _fact("2025-01-01", "2025-09-30", v * 0.7 * m, "10-Q", "2025-11-04", fp="Q3"),
                      _fact("2025-01-01", "2025-09-30", v * 0.71 * m, "10-Q", "2026-11-05", fp="Q3")]
    inst = lambda a, b: [_fact("", "2024-12-31", a * m, "10-K", "2025-02-21"),                    # noqa: E731
                         _fact("", "2025-12-31", b * m, "10-K", "2026-02-20"),
                         _fact("", "2026-09-30", b * 1.05 * m, "10-Q", "2026-11-05")]
    gaap = {
        "Revenues": [_fact("2024-01-01", "2024-12-31", 90 * m, "10-K", "2025-02-21"), _fact("2025-01-01", "2025-12-31", 100 * m, "10-K", "2026-02-20")],
        "OperatingIncomeLoss": flow(12 * k), "NetIncomeLoss": [_fact("2025-01-01", "2025-12-31", 8 * k * m, "10-K", "2026-02-20")],
        "InterestExpense": [_fact("2025-01-01", "2025-12-31", 1.5 * m, "10-K", "2026-02-20")],
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest":
            [_fact("2025-01-01", "2025-12-31", 9 * k * m, "10-K", "2026-02-20")],
        "NetCashProvidedByUsedInOperatingActivities": flow(15 * k),
        "PaymentsToAcquirePropertyPlantAndEquipment": flow(4),
        "DepreciationDepletionAndAmortization": flow(3),
        "Assets": inst(200, 210), "AssetsCurrent": inst(80, 70), "LiabilitiesCurrent": inst(50, 75 if k < 0 else 40),
        "StockholdersEquity": inst(90, 120 if k > 0 else -15),
        "RetainedEarningsAccumulatedDeficit": inst(30, 45 * k),
        "LiabilitiesAndStockholdersEquity": inst(200, 210),
        "LongTermDebt": inst(40, 44), "LongTermDebtNoncurrent": [_fact("", "2026-09-30", 38 * m, "10-Q", "2026-11-05")],
        "LongTermDebtCurrent": [_fact("", "2026-09-30", 5 * m, "10-Q", "2026-11-05")],
        "ShortTermBorrowings": [_fact("", "2026-09-30", 2 * m, "10-Q", "2026-11-05")],
    }
    if sym == "QZMA":
        gaap["Liabilities"] = inst(110, 90)
    return json.dumps({"cik": cik, "entityName": sym + " Corp",
                       "facts": {"us-gaap": {t: {"label": t, "units": {"USD": v}} for t, v in gaap.items()},
                                 "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [_fact("", "2026-10-31", 210500000, "10-Q", "2026-11-05")]}}}}})


def corporate_actions(sym, token):
    if sym == "QZMB" and not token:
        return json.dumps({"corporate_actions": {"reverse_splits": [
            {"symbol": "QZMB", "new_rate": 1, "old_rate": 5, "ex_date": "2024-09-03", "process_date": "2024-09-03"}]},
            "next_page_token": "QZpage2"})
    if sym == "QZMB":
        return json.dumps({"corporate_actions": {"reverse_splits": [
            {"symbol": "QZMB", "new_rate": 1, "old_rate": 10, "ex_date": "2026-03-02", "process_date": "2026-03-02"},
            {"symbol": "QZMB", "new_rate": 1, "old_rate": 20, "ex_date": "2027-01-04", "process_date": "2027-01-04"}]},
            "next_page_token": None})
    if sym == "QZMA":
        return json.dumps({"corporate_actions": {"forward_splits": [
            {"symbol": "QZMA", "new_rate": 3, "old_rate": 2, "ex_date": "2023-06-01"}]}, "next_page_token": None})
    if sym == "QZMD":
        return "not json"
    return json.dumps({"corporate_actions": {}, "next_page_token": None})


SPLIT_CALENDAR = json.dumps({"data": {"rows": [
    {"symbol": "QZMB", "name": "Marrowind Labs, Inc.", "ratio": "1 : 20", "payableDate": "01/04/2027", "executionDate": "01/04/2027"},
    {"symbol": "qzme", "name": "Brindlemark Bio", "ratio": "1-for-8", "payableDate": "2026-11-20", "executionDate": ""},
    {"symbol": "QZMG", "name": "Harrowgate Retail", "ratio": "3 : 2", "payableDate": "12/18/2026", "executionDate": "12/18/2026"},
    {"symbol": "QZEE", "name": "Emberquay Semis", "ratio": "1 : 3", "payableDate": "01/05/2024", "executionDate": "01/05/2024"}]},
    "message": None, "status": {"rCode": 200}})


class Synth(Fetcher):
    def __init__(self, rec):
        self.rec, self.now, self.n, self.seen = rec, NOW, 0, {}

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
        if u.endswith("/export") and "t" in p:
            return self.save(r, fam_row(p["t"]), "csv")
        if u.endswith("/export") and "sh_avgvol_o50" in p.get("f", ""):
            ex = {"exch_nasd": "NASDAQ", "exch_nyse": "NYSE", "exch_amex": "AMEX"}[p["f"].split(",")[0]]
            return self.save(r, fam_table(int(p["v"]), ex), "csv")
        if u.endswith("/api/calendar/splits"):
            return self.save(r, SPLIT_CALENDAR)
        if u.endswith("/files/company_tickers.json"):
            return self.save(r, sec_tickers())
        if "/api/xbrl/companyfacts/CIK" in u:
            return self.save(r, sec_facts(int(u.rsplit("CIK", 1)[1][:10])))
        if u.endswith("/v1/corporate-actions"):
            return self.save(r, corporate_actions(p["symbols"], p.get("page_token", "")))
        if "/quoteSummary/" in u and "financialData" in p.get("modules", ""):
            return self.save(r, fam_summary(u.rsplit("/", 1)[1]))
        if u.endswith("/export"):
            exch = {"exch_nasd": "NASDAQ", "exch_nyse": "NYSE", "exch_amex": "AMEX"}
            f = p.get("f", "").split(",")
            ex = next((exch[x] for x in f if x in exch), None)
            band = None
            for x in f:
                if x.startswith("sh_price_"):
                    a, b = x[len("sh_price_"):].split("to")
                    band = (float(a), float(b))
            return self.save(r, table(int(p["v"]), ex, band), "csv")
        if u.endswith("/v2/assets"):
            a = [{"symbol": s[0], "name": s[1] + " Common Stock", "exchange": s[2], "tradable": True, "status": "active"}
                 for s in STOCKS]
            a += [{"symbol": "QZMAW", "name": "Quillmoor Robotics Warrants", "exchange": "NASDAQ", "tradable": True},
                  {"symbol": "QZOTC", "name": "Over Counter Co", "exchange": "OTC", "tradable": True},
                  {"symbol": "QZNT", "name": "Not Tradable Co", "exchange": "NYSE", "tradable": False}]
            return self.save(r, json.dumps(a))
        if u.endswith("/v2/stocks/snapshots"):
            want = p["symbols"].split(",")
            return self.save(r, json.dumps({s[0]: snapshot(s, self.now) for s in STOCKS if s[0] in want}))
        if u.endswith("/v2/stocks/bars"):
            start = parse_t(p["start"])
            return self.save(r, json.dumps({"bars": {s: minute_bars(s, start, self.now) for s in p["symbols"].split(",")},
                                            "next_page_token": None}))
        if u.endswith("/getcrumb"):
            return self.save(r, "QZcrumb7\n", "txt")
        if u.endswith("/screener/predefined/saved"):
            scr = p["scrIds"]
            if scr == "small_cap_gainers":
                return self.save(r, json.dumps({"finance": {"result": None, "error": {"code": "Not Found",
                                                                                      "description": "no such screen"}}}))
            pick = {"most_actives": STOCKS, "day_gainers": [s for s in STOCKS if s[3] > s[4]],
                    "day_losers": [s for s in STOCKS if s[3] < s[4]]}[scr]
            return self.save(r, json.dumps({"finance": {"result": [{"id": scr, "quotes": [yquote(s, self.now) for s in pick]}],
                                                        "error": None}}))
        if u.endswith("/v7/finance/quote"):
            want = p["symbols"].split(",")
            return self.save(r, json.dumps({"quoteResponse": {"result": [yquote(s, self.now) for s in STOCKS if s[0] in want],
                                                              "error": None}}))
        if "/quoteSummary/" in u:
            sym = u.rsplit("/", 1)[1]
            s = next(s for s in STOCKS if s[0] == sym)
            return self.save(r, json.dumps({"quoteSummary": {"result": [{
                "defaultKeyStatistics": {"floatShares": {"raw": 180250000, "fmt": "180.25M"},
                                         "sharesShort": {"raw": 9100000, "fmt": "9.1M"},
                                         "shortPercentOfFloat": {"raw": 0.0505}, "shortRatio": {"raw": 1.3}},
                "summaryDetail": {"marketCap": {"raw": int(s[3] * 210.5e6)}, "trailingPE": {}},
                "price": {"longName": s[1], "shortName": s[1][:12], "marketCap": {"raw": 1}},
                "assetProfile": {"sector": "Technology", "industry": "Semiconductors", "companyOfficers": []}}],
                "error": None}}))
        return Response(0, "", "no synthetic answer")


def main():
    for d in ("in", "prod_root", "prod_root_yahoo", "recorded"):
        shutil.rmtree(os.path.join(HERE, d), ignore_errors=True)
    rep = os.path.join(HERE, "in/screeners/sip/reports")
    write(os.path.join(rep, "sip_daytrade_top10.csv"),
          "Rank,Ticker,Reference_Price,Score\n1,QZMA,12.3,0.9\n2,qzmb ,3.4,0.8\n3,QZMZ,5.5,0.7\n4,NA,1,0.1\n")
    write(os.path.join(rep, "sip_daytrade_top10_pre.csv"),
          "Ticker,Session_Day,Intraday_Last\nQZMC,2026-12-08 04:05:00,47.1\nQZMA,2026-12-08 04:05:00,12\n")
    write(os.path.join(rep, "sip_daytrade_top10_post.csv"), "Ticker,Session_Day,Close\nQZMG,2026-12-07 16:05:00,60\n")
    write(os.path.join(rep, "sip_candidates.csv"), "Ticker\nQZMA\nQZMB\n")
    write(os.path.join(rep, "sip_movers_pre.csv"), "Ticker\nQZME\n")
    # a saved screener table for the FAM pool (by market cap: QZEE and QZMG pass, QZMC is under the floor)
    write(os.path.join(HERE, "in/var/stock_market_data/finvizelite_overview_stock_table_20261208_094500_%d.csv" % (NOW - 900)),
          "Ticker,Company,Industry,Market Cap,Price,Volume,Average Volume\n"
          "QZEE,Emberquay Semis,Semiconductors,26.94B,128.00,7000000,6300000\n"
          "QZMG,Harrowgate Retail,Department Stores,14.05B,66.75,3300000,2970000\n"
          "QZMC,Tessgrove Energy,Oil & Gas,9.99B,47.50,2100000,1890000\n"
          "QZMF,Saltfen Mining Fund,Exchange Traded Fund,40.00B,22.00,4500000,4000000\n")
    with open(os.path.join(REPO, "etc/providers.json")) as f:
        prov = json.load(f)
    owner = json.dumps({"schema": "feeds_owner/1", "owner": "osa"}) + "\n"
    market = json.dumps({"feed": {"index_symbols": ["QZX1"]}}, indent=1) + "\n"
    for d, first in (("osa", None), ("prod_root_yahoo", ("yfinance", "yfinance_screens"))):
        p = copy.deepcopy(prov)
        if first:   # the free backups alone (a paid provider never follows a free one)
            for k in ("quotes", "screener", "fundamentals"):
                svc = p["services"][k]
                svc["chain"] = [c for c in svc["chain"] if c["name"] in first]
        write(os.path.join(HERE, d, "etc/providers.json"), json.dumps(p, indent=1) + "\n")
        write(os.path.join(HERE, d, "etc/feeds_owner.json"), owner)
        write(os.path.join(HERE, d, "etc/market.json"), market)
    rec = os.path.join(HERE, "recorded")
    os.makedirs(rec)
    open(os.path.join(rec, "index.tsv"), "w").close()
    with open(os.path.join(HERE, "runs.json"), "w") as f:
        json.dump(RUNS, f, indent=1)
        f.write("\n")
    synth = Synth(rec)
    tmp = tempfile.mkdtemp(prefix="market_chain_synth_")
    try:
        for d in ("prod_root", "prod_root_yahoo"):
            shutil.copytree(os.path.join(HERE, d), os.path.join(tmp, d))

        class Rec(mcli.RecordedFetcher):
            def load(self, d):
                return True, ""

            def get(self, r):
                return synth.get(r)
        orig = mcli.RecordedFetcher
        mcli.RecordedFetcher = Rec
        try:
            for run in RUNS:
                argv = run["argv"]
                synth.now = int(argv[argv.index("--now") + 1])
                os.environ["OSA_PUBLIC_DATA"] = os.path.join(tmp, run["prod_root"])
                e = io.StringIO()
                out = os.path.join(tmp, run.get("out", "out"))
                rc = mcli.main(argv + ["--recorded", rec, "--out", out, "--in", os.path.join(HERE, "in")], io.StringIO(), e)
                print(" ".join(argv[:2]), run["prod_root"], "rc", rc, e.getvalue().strip())
        finally:
            mcli.RecordedFetcher = orig
    finally:
        shutil.rmtree(tmp)
    print("%d answers in %s" % (synth.n, rec))


if __name__ == "__main__":
    main()
