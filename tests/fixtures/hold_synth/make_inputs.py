# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Writes the synthetic inputs of the hold_data parity tests to ./osa (python3 make_inputs.py, from this folder).

Everything is invented: the tickers (QZ.. names with a digit, not listings), the companies, the daily and hourly bars
(seeded random walks), the screener tables, the earnings dates, the fundamentals and the hot list (ids and ratings
only, no headlines). SPY is the benchmark symbol the TAM / FAM models read by name; its bars are invented too.
The inputs are shaped like the stock engine's own files so the TAM full run, the TAM follow run and the FAM full run
all take their usual paths: plans issued, entries filled, a stop, a target, event and earnings warnings, a toxic and
a limited data company, filtered pool rows (a small cap, a fund) and one stock with too few daily bars (rc 2).
The expected outputs under ./expected come from the reference engine run on these inputs (README.md)."""
import json
import math
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(HERE))), "python"))   # the package osa

from osa.data.hold_data import htime as ht  # noqa: E402

FIRST, LAST = ht.parse_day("2024-09-03"), ht.parse_day("2026-12-14")
NEXT = ht.parse_day("2026-12-15")            # the follow run's session (hourly bars only)
TABLE_EPOCH = 1797294601                     # 2026-12-14 19:30:01 ET

# ticker, company, sector, industry, start price, yearly drift, yearly vol, market cap, average volume,
# fundamentals profile (strong / fair / weak / toxic / limited / None: no cache entry)
STOCKS = [
    ("QZA0", "Quartzline Systems", "Technology", "Software - Application", 40.0, 0.75, 0.16, 90e9, 9e6, "strong"),
    ("QZB0", "Brightmoor Devices", "Technology", "Semiconductors", 55.0, 0.70, 0.17, 60e9, 12e6, "strong"),
    ("QZC0", "Cobalt Ridge Energy", "Energy", "Oil & Gas E&P", 70.0, 0.55, 0.15, 45e9, 6e6, "strong"),
    ("QZD0", "Driftwood Health", "Healthcare", "Medical Devices", 90.0, 0.60, 0.15, 70e9, 4e6, "fair"),
    ("QZE0", "Emberfield Foods", "Consumer Defensive", "Packaged Foods", 30.0, 0.50, 0.14, 25e9, 10e6, "fair"),
    ("QZF0", "Fernbank Logistics", "Industrials", "Trucking", 120.0, 0.65, 0.16, 35e9, 3e6, "strong"),
    ("QZG0", "Glasshouse Media", "Communication Services", "Entertainment", 25.0, 0.80, 0.20, 15e9, 20e6, "fair"),
    ("QZH0", "Harborlight Finance", "Financial Services", "Banks - Regional", 48.0, 0.45, 0.14, 30e9, 8e6, "strong"),
    ("QZI0", "Ironvale Mining", "Basic Materials", "Copper", 35.0, -0.25, 0.35, 12e9, 9e6, "weak"),
    ("QZJ0", "Juniper Lane Retail", "Consumer Cyclical", "Specialty Retail", 60.0, -0.10, 0.30, 18e9, 5e6, "fair"),
    ("QZK0", "Keystone Utilities", "Utilities", "Utilities - Regulated Electric", 80.0, 0.04, 0.15, 40e9, 3e6, "fair"),
    ("QZL0", "Lanternfish Bio", "Healthcare", "Biotechnology", 22.0, 0.20, 0.45, 11e9, 15e6, "limited"),
    ("QZM0", "Meadowgate Homes", "Real Estate", "Residential Construction", 75.0, 0.08, 0.28, 20e9, 4e6, "fair"),
    ("QZN0", "Northwind Air", "Industrials", "Airlines", 18.0, -0.30, 0.40, 8e9, 25e6, "weak"),
    ("QZO0", "Orchard Peak Labs", "Healthcare", "Diagnostics & Research", 50.0, 0.30, 0.30, 28e9, 7e6, "strong"),
    ("QZP0", "Pebblestone Tools", "Industrials", "Tools & Accessories", 12.0, 0.30, 0.35, 0.9e9, 2e6, "fair"),
    ("QZT0", "Tidewater Shell Co", "Technology", "Software - Infrastructure", 15.0, -0.40, 0.60, 10.5e9, 30e6, "toxic"),
    ("QZE9", "Synthetic Broad Market Fund", "Financial", "Exchange Traded Fund", 100.0, 0.10, 0.15, 50e9, 9e6, None),
    ("QZS0", "Saltmarsh Robotics", "Technology", "Computer Hardware", 30.0, 0.20, 0.40, 14e9, 6e6, "fair"),
]
WATCH_ONLY = [  # on a watch list, not in the screener tables
    ("QZW0", 45.0, 0.70, 0.16),
    ("QZW1", 28.0, -0.05, 0.30),
]
SHORT = "QZS0"            # listed lately: 30 daily bars
OVERHEAT = "QZO0"         # a blow-off run in its last month
CRASH, RALLY = "QZG0", "QZE0"   # the follow session: a gap down through the stop, a rally to Sell 1


def trading_days(a, b):
    out, d = [], a
    while d <= b:
        if ht.is_trading_day(d):
            out.append(d)
        d += 1
    return out


DAYS = trading_days(FIRST, LAST)


def r2(x):
    return round(x, 2)


def walk(sym, p0, drift, vol, days, rng):
    """daily [day, o, h, l, c, v] rows of a seeded random walk"""
    rows, p = [], p0
    mu, sd = drift / 252.0, vol / math.sqrt(252.0)
    for i, d in enumerate(days):
        step = mu + sd * rng.gauss(0.0, 1.0)
        if sym == OVERHEAT and i >= len(days) - 22:
            step = 0.03 + 0.004 * rng.gauss(0.0, 1.0)
        o = p * (1 + 0.003 * rng.gauss(0.0, 1.0))
        c = p * math.exp(step)
        h = max(o, c) * (1 + abs(0.006 * rng.gauss(0.0, 1.0)))
        l = min(o, c) * (1 - abs(0.006 * rng.gauss(0.0, 1.0)))
        v = float(int(rng.uniform(0.6, 1.4) * 5e6))
        rows.append([ht.day_iso(d), r2(o), r2(h), r2(l), r2(c), v])
        p = c
    return rows


def hours(day):
    return [ht.from_wall(day, 9, 30) // ht.US + 3600 * k for k in range(7)]


def session(sym, open_, rng, shock=0.0):
    """seven hourly [UTC s, o, h, l, c, v] bars; shock: the session's move, spread over the hours"""
    out, p = [], open_
    for k, t in enumerate(hours(NEXT)):
        c = p * math.exp(shock / 7.0 + 0.004 * rng.gauss(0.0, 1.0))
        h = max(p, c) * (1 + abs(0.002 * rng.gauss(0.0, 1.0)))
        l = min(p, c) * (1 - abs(0.002 * rng.gauss(0.0, 1.0)))
        out.append([t, r2(p), r2(h), r2(l), r2(c), float(int(rng.uniform(2e5, 9e5)))])
        p = c
    return out


def write(rel, text):
    p = os.path.join(HERE, "osa", rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


def checks_of(profile, price):
    pts = {"strong": 1.0, "fair": 0.6, "weak": 0.25, "toxic": 0.1, "limited": 0.5}[profile]
    spec = [("Profitability", "EPS (ttm)", 5), ("Profitability", "Return on equity", 8),
            ("Profitability", "Net profit margin", 7), ("Valuation", "Forward P/E", 8),
            ("Valuation", "Price / book", 5), ("Valuation", "EV / EBITDA", 5),
            ("Financial health", "Debt / equity", 10), ("Financial health", "Current ratio", 7),
            ("Financial health", "Free cash flow", 8), ("Growth", "Revenue growth", 8), ("Growth", "Earnings growth", 7),
            ("Analyst view", "Upside to mean target", 6), ("Analyst view", "Recommendation (1 buy - 5 sell)", 4)]
    out = []
    for i, (cat, check, mx) in enumerate(spec):
        if profile == "limited" and i % 2:
            out.append({"Category": cat, "Check": check, "Value": "", "Points": None, "Max": mx, "Verdict": "no data"})
            continue
        p = int(round(mx * pts))
        out.append({"Category": cat, "Check": check, "Value": "%.2f" % (price * (i + 1) / 100.0), "Points": p,
                    "Max": mx, "Verdict": "good" if p * 2 >= mx else "weak"})
    return out


def signals_of(profile, price):
    toxic = profile == "toxic"
    return [{"Group": "Reverse split", "Signal": "Reverse split in the last 12 months",
             "Value": "1-for-10" if toxic else "none found", "Hit": toxic},
            {"Group": "Severe distress", "Signal": "Cash runway under 12 months",
             "Value": "7 months" if toxic else "not burning cash", "Hit": toxic},
            {"Group": "Severe distress", "Signal": "Altman Z'' under 1.1", "Value": "", "Hit": None},
            {"Group": "Delisting", "Signal": "Price under $1 (exchange minimum bid)", "Value": "%.2f" % price,
             "Hit": False},
            {"Group": "Warning sign", "Signal": "Current ratio under 1", "Value": "0.70" if toxic else "1.80",
             "Hit": toxic}]


def fundamentals(sym, company, sector, industry, cap, profile, price, epoch):
    score = {"strong": 88.0, "fair": 62.0, "weak": 31.0, "toxic": 12.0, "limited": 58.0}[profile]
    rating = {"strong": "Strong", "fair": "Fair", "weak": "Weak", "toxic": "Toxic", "limited": "Limited data"}[profile]
    row = {"Ticker": sym, "Report": sym + "/" + sym + ".html", "FAM_Score": score, "FAM_Rating": rating,
           "Coverage": 0.45 if profile == "limited" else 1.0}
    for k in ("Profitability", "Valuation", "Financial_health", "Growth", "Analyst_view"):
        row["Score_" + k] = score
    row.update({
        "Toxic_Status": "Toxic asset" if profile == "toxic" else "",
        "Toxic_Reasons": "reverse split 1-for-10; cash runway 7 months" if profile == "toxic" else "",
        "Price": price, "Generated": "2026-12-14 10:50:00", "FAM_Points": int(score), "FAM_Points_Available": 100,
        "Trailing_EPS": r2(price / 20.0), "Forward_EPS": price / 18.0, "Trailing_PE": 20.0, "Forward_PE": 18.0,
        "PEG": 1.1, "Price_To_Book": 3.1, "Book_Value": r2(price / 3.1), "EV_To_EBITDA": 11.0,
        "ROE": 0.18 if profile == "strong" else 0.07, "ROA": 0.06, "Profit_Margin": 0.12, "Operating_Margin": 0.18,
        "Gross_Margin": 0.41, "Revenue_Growth": 0.09, "Earnings_Growth": 0.11, "Free_Cash_Flow": cap * 0.04,
        "Operating_Cash_Flow": cap * 0.06, "Current_Ratio": 1.8, "Total_Cash": cap * 0.05, "Total_Debt": cap * 0.2,
        "Total_Revenue": cap * 0.5, "EBITDA": cap * 0.09, "Enterprise_Value": cap * 1.15, "Market_Cap": cap,
        "Dividend_Yield": 0.012, "Payout_Ratio": 0.25, "Target_Mean": r2(price * 1.18), "Target_High": None,
        "Target_Low": None, "Analyst_Count": 12.0, "High_52W": None, "Low_52W": None,
        "Float_Shares": cap / price * 0.98, "Short_Percent_Of_Float": 0.021, "Company": company,
        "Exchange": "NMS", "Sector": sector, "Industry": industry, "City": "", "State": "", "Country": "United States",
        "Website": "https://www.example.com/" + sym.lower(), "Recommendation": "buy", "Debt_To_Equity": 0.4})
    if profile == "limited":
        for k in ("Forward_PE", "PEG", "EV_To_EBITDA", "Free_Cash_Flow", "Target_Mean"):
            row[k] = None
    return {"epoch": epoch, "row": row, "checks": checks_of(profile, price), "signals": signals_of(profile, price)}


def main():
    daily, hourly = {}, {}
    last = {}
    spy_rng = random.Random("SPY")
    daily["SPY"] = walk("SPY", 450.0, 0.12, 0.16, DAYS, spy_rng)
    for sym, _co, _sec, _ind, p0, drift, vol, _cap, _av, _prof in STOCKS:
        rng = random.Random(sym)
        days = DAYS[-30:] if sym == SHORT else DAYS
        daily[sym] = walk(sym, p0, drift, vol, days, rng)
    for sym, p0, drift, vol in WATCH_ONLY:
        daily[sym] = walk(sym, p0, drift, vol, DAYS, random.Random(sym))
    for sym, rows in daily.items():
        last[sym] = rows[-1][4]
        rng = random.Random(sym + "/hours")
        shock = -0.30 if sym == CRASH else 0.12 if sym == RALLY else -0.015
        hourly[sym] = session(sym, last[sym], rng, shock)
    write("var/osa_hold/bars.json", json.dumps({"1d": daily, "60m": hourly}, separators=(",", ":")) + "\n")

    stamp = "20261214_193001_%d" % TABLE_EPOCH
    over = ["Ticker,Company,Sector,Industry,Country,Market Cap,P/E,Price,Change,Volume"]
    own = ["Ticker,Market Cap,Shares Outstanding,Average Volume,Price,Change,Volume"]
    for sym, co, sec, ind, _p0, _d, _v, cap, av, _prof in STOCKS:
        p = last[sym]
        over.append('%s,%s,%s,"%s",USA,%.1f,21.50,%.2f,-0.50%%,%d' % (sym, co, sec, ind, cap, p, int(av * 0.9)))
        own.append("%s,%.1f,%.1f,%.1f,%.2f,-0.50%%,%d" % (sym, cap, cap / p, av, p, int(av * 0.9)))
    write("var/stock_market_data/finvizelite_overview_stock_table_%s.csv" % stamp, "\n".join(over) + "\n")
    write("var/stock_market_data/finvizelite_ownership_stock_table_%s.csv" % stamp, "\n".join(own) + "\n")

    earn = ["Ticker,Next_Earnings", "QZN0,2026-12-17", "QZA0,2027-02-04", "QZC0,2027-01-28", "QZF0,2027-02-11",
            "QZH0,2027-01-21", "QZD0,2026-11-24"]
    write("all_stocks/summary_reports/all_stocks_summary.csv", "\n".join(earn) + "\n")

    epoch = 1797263555.75   # 2026-12-14 10:52:35.75 ET: fresh for both runs
    for sym, co, sec, ind, _p0, _d, _v, cap, _av, prof in STOCKS:
        if prof is None:
            continue
        write("var/osa_fam/fundamentals/%s.json" % sym,
              json.dumps(fundamentals(sym, co, sec, ind, cap, prof, last[sym], epoch), indent=1) + "\n")

    hot = {"items": [{"id": "synth0001", "symbol": "QZC0", "rating": "up_lot", "published": "2026-12-14T19:00:00-05:00"},
                     {"id": "synth0002", "symbol": "QZN0", "rating": "down_lot",
                      "published": "2026-12-15T11:00:00-05:00"},
                     {"id": "synth0003", "symbol": "QZW0", "rating": "dumped",
                      "published": "2026-12-15T13:00:00-05:00"}]}
    write("news/hot/hot_list.json", json.dumps(hot, indent=1) + "\n")
    write("var/osa_hold/fam/dev_a/params.json",
          json.dumps({"_comment": "a dev core: a shorter history, a smaller top list",
                      "params": {"history_days": 800, "top": 6}}, indent=1) + "\n")
    write("etc/profiles.dat", "# users\nopenstock\n")
    write("profiles/openstock/watchlists/growth_ideas.txt",
          "# NAME: Growth ideas\n# PROC: YES\nQZA0, QZB0 QZW0\nqzg0  bad$name\n# a comment line\nQZO0 QZS0\n")
    write("profiles/openstock/watchlists/value/turnarounds.txt", "# NAME:Turnarounds\nQZW1 QZJ0 QZK0 QZI0\n")
    write("profiles/openstock/watchlists/paused.txt", "# PROC: no\nQZM0\n")


if __name__ == "__main__":
    main()
