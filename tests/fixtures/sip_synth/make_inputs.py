# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Writes the synthetic inputs of the SIP plan parity tests: python3 make_inputs.py [OUT_DIR [post|pre]].

Everything is invented: the tickers (QY.. names with a digit, not listings), the companies, the daily and 5-minute
bars (seeded random walks, the extended hours included), the screener and gainers tables, the fundamentals, the
earnings dates, the market regime and the hot news list (invented headlines on example.invalid links). The run
settings come from settings.json beside this file (the producer's settings with the symbol lists made synthetic).
The inputs are shaped like a recorded after-hours run of the producer (meta.json, inputs.json, bars.jsonl,
universe.csv, gainers.csv, news_hot.json, corrections.json, ...) so the plan takes its usual paths: day picks,
after-hours session picks, short picks, movers, news-hot rows, premium names and a stock with too few bars.
The expected lists under ./expected come from the reference engine run on these inputs (README.md there).
The output is the same on every run (one seed, fixed float formatting)."""
import csv
import json
import math
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(HERE))), "python"))   # the package osa

from osa.calendar import market as mk  # noqa: E402

DAY = mk.parse_date("2026-12-14")
NOW_NS = 1797296401755094000          # 2026-12-14 20:00:01 ET, as the producer records it
NOW_WALL_NS = 1797278401755094000
DAILY_BARS = 251
INTRADAY_DAYS = 5

# ticker, company, sector, industry, country, price, daily vol, avg volume (M), float (M), short float,
# today's regular move, after-hours move, role
# roles: idx (market index), prem (premium large cap), gain (after-hours gainer), alp (SIP gainers scan),
# univ (screener), move (screener mover), short (breaking down), thin (too few daily bars), news (news only)
STOCKS = [
    ("QYI1", "Synthetic Broad Index Fund", "Financial", "Exchange Traded Fund", "USA", 520.0, 0.010, 70, 900, 0.01,
     -0.006, 0.001, "idx"),
    ("QYI2", "Synthetic Growth Index Fund", "Financial", "Exchange Traded Fund", "USA", 450.0, 0.012, 45, 600, 0.01,
     -0.009, 0.002, "idx"),
    ("QYI3", "Synthetic Chip Index Fund", "Financial", "Exchange Traded Fund", "USA", 260.0, 0.018, 9, 90, 0.02,
     -0.015, 0.003, "idx"),
    ("QYP1", "Quillmark Compute", "Technology", "Semiconductors", "USA", 185.0, 0.028, 40, 2400, 0.012,
     0.031, 0.004, "prem"),
    ("QYP2", "Pinehollow Networks", "Technology", "Software - Infrastructure", "USA", 142.0, 0.030, 30, 1800, 0.02,
     -0.024, -0.003, "prem"),
    ("QYP3", "Ravenmere Motors", "Consumer Cyclical", "Auto Manufacturers", "USA", 310.0, 0.035, 60, 2900, 0.03,
     0.018, 0.006, "prem"),
    ("QYP4", "Stonebrook Data", "Technology", "Software - Application", "USA", 96.0, 0.032, 25, 1500, 0.04,
     0.044, 0.011, "prem"),
    ("QYP5", "Tallgrass Memory", "Technology", "Semiconductors", "USA", 128.0, 0.033, 28, 1100, 0.03,
     -0.037, -0.008, "prem"),
    ("QYP6", "Umberfield Cloud", "Technology", "Information Technology Services", "USA", 74.0, 0.040, 22, 420, 0.06,
     0.052, 0.014, "prem"),
    ("QYP7", "Vantor Ledger", "Financial Services", "Financial - Data", "USA", 255.0, 0.045, 14, 210, 0.08,
     -0.051, -0.012, "prem"),
    ("QYP8", "Wrenfield Power", "Utilities", "Utilities - Renewable", "USA", 88.0, 0.038, 12, 230, 0.05,
     0.027, 0.002, "prem"),
    ("QYG1", "Ashgrove Therapeutics", "Healthcare", "Biotechnology", "USA", 4.2, 0.070, 3.0, 18, 0.14,
     0.12, 0.38, "gain"),
    ("QYG2", "Birchline Robotics", "Industrials", "Specialty Industrial Machinery", "USA", 7.8, 0.060, 2.2, 25, 0.09,
     0.05, 0.27, "gain"),
    ("QYG3", "Copperleaf Media", "Communication Services", "Internet Content & Information", "China", 2.9, 0.080, 1.9,
     9, 0.02, -0.08, 0.31, "gain"),
    ("QYG4", "Dunmore Energy", "Energy", "Oil & Gas E&P", "USA", 11.5, 0.045, 4.5, 60, 0.07, 0.03, 0.16, "gain"),
    ("QYG5", "Elmstead Bio", "Healthcare", "Biotechnology", "USA", 6.1, 0.075, 2.8, 30, 0.21, 0.22, 0.19, "gain"),
    ("QYG6", "Foxmoor Payments", "Financial Services", "Credit Services", "USA", 18.4, 0.040, 6.0, 120, 0.05,
     0.01, 0.12, "gain"),
    ("QYG7", "Glenrock Semis", "Technology", "Semiconductors", "USA", 24.0, 0.050, 5.5, 85, 0.06, 0.07, 0.11, "gain"),
    ("QYG8", "Hazelport Foods", "Consumer Defensive", "Packaged Foods", "USA", 9.4, 0.035, 2.4, 45, 0.04,
     -0.02, 0.09, "gain"),
    ("QYG9", "Ivybridge Labs", "Healthcare", "Diagnostics & Research", "USA", 3.3, 0.090, 3.5, 14, 0.18,
     0.31, 0.24, "gain"),
    ("QYH1", "Juniper Quay Mining", "Basic Materials", "Gold", "Canada", 13.2, 0.045, 3.2, 70, 0.03, 0.06, 0.08,
     "gain"),
    ("QYH2", "Kestrel Point Software", "Technology", "Software - Application", "USA", 31.0, 0.042, 2.6, 55, 0.11,
     0.09, 0.14, "alp"),
    ("QYH3", "Larchmont Devices", "Technology", "Computer Hardware", "USA", 15.6, 0.055, 4.1, 48, 0.08,
     0.15, 0.10, "alp"),
    ("QYH4", "Maplecrest Health", "Healthcare", "Medical Devices", "USA", 21.8, 0.038, 1.8, 40, 0.05,
     0.04, 0.07, "alp"),
    ("QYU1", "Northgate Logistics", "Industrials", "Trucking", "USA", 42.0, 0.025, 3.4, 90, 0.04, 0.035, 0.002, "univ"),
    ("QYU2", "Oakhurst Retail", "Consumer Cyclical", "Specialty Retail", "USA", 27.5, 0.030, 5.2, 110, 0.07,
     0.061, 0.004, "univ"),
    ("QYU3", "Pondview Water", "Utilities", "Utilities - Regulated Water", "USA", 58.0, 0.015, 1.6, 60, 0.02,
     0.012, 0.0, "univ"),
    ("QYU4", "Quarrystone Labs", "Healthcare", "Biotechnology", "USA", 8.8, 0.065, 6.5, 35, 0.16, 0.142, 0.02,
     "move"),
    ("QYU5", "Redfern Apparel", "Consumer Cyclical", "Apparel Retail", "USA", 16.2, 0.040, 2.9, 75, 0.06,
     0.083, -0.01, "move"),
    ("QYU6", "Silverbirch Air", "Industrials", "Airlines", "USA", 12.4, 0.045, 9.0, 300, 0.05, 0.047, 0.003, "univ"),
    ("QYU7", "Thornbury Insurance", "Financial Services", "Insurance - Property & Casualty", "USA", 66.0, 0.020, 1.4,
     80, 0.02, 0.022, 0.001, "univ"),
    ("QYU8", "Upland Grain", "Consumer Defensive", "Farm Products", "USA", 34.0, 0.022, 2.1, 95, 0.03, 0.026, 0.0,
     "univ"),
    ("QYU9", "Valewood Chemicals", "Basic Materials", "Specialty Chemicals", "USA", 47.0, 0.028, 1.9, 70, 0.04,
     0.038, 0.003, "univ"),
    ("QYV1", "Westmarch Solar", "Technology", "Solar", "USA", 19.0, 0.060, 8.0, 140, 0.19, 0.11, 0.015, "move"),
    ("QYV2", "Yarrow Gaming", "Consumer Cyclical", "Gambling", "USA", 23.0, 0.035, 3.0, 100, 0.05, 0.029, 0.0,
     "univ"),
    ("QYV3", "Zephyr Freight", "Industrials", "Integrated Freight & Logistics", "USA", 38.0, 0.030, 2.2, 85, 0.03,
     0.018, 0.0, "univ"),
    ("QYS1", "Alderbank Lending", "Financial Services", "Credit Services", "USA", 22.0, 0.045, 4.4, 95, 0.22,
     -0.118, -0.03, "short"),
    ("QYS2", "Bramblewood Homes", "Real Estate", "Residential Construction", "USA", 36.0, 0.040, 3.1, 70, 0.17,
     -0.092, -0.02, "short"),
    ("QYS3", "Cindervale Steel", "Basic Materials", "Steel", "USA", 14.5, 0.050, 5.8, 150, 0.12, -0.085, -0.015,
     "short"),
    ("QYS4", "Dovecote Pharma", "Healthcare", "Drug Manufacturers - Specialty & Generic", "USA", 9.9, 0.060, 4.0, 60,
     0.25, -0.141, -0.04, "short"),
    ("QYS5", "Eastbourne Shipping", "Industrials", "Marine Shipping", "Greece", 17.3, 0.042, 2.7, 55, 0.09, -0.064,
     -0.01, "short"),
    ("QYT1", "Fallowfield Tech", "Technology", "Software - Application", "USA", 12.0, 0.050, 2.5, 30, 0.08, 0.09, 0.05,
     "thin"),
    ("QYN1", "Greyfriars Instruments", "Technology", "Scientific & Technical Instruments", "USA", 52.0, 0.030, 1.2, 40,
     0.05, 0.016, 0.035, "news"),
    ("QYN2", "Hollowell Therapeutics", "Healthcare", "Biotechnology", "USA", 27.0, 0.055, 0.9, 24, 0.20, -0.02, 0.06,
     "news"),
]
HOT_NEWS = [   # symbol, rating, rating after, rule, kind, tags, minutes before now, headline
    ("QYG1", "up_lot", "up_lot", "trial / approval", "news", ["Clinical", "Product"], 95,
     "Ashgrove Therapeutics reports positive results from a synthetic test study"),
    ("QYG5", "explode", "explode", "trial / approval", "news", ["Clinical"], 70,
     "Elmstead Bio receives an invented approval for its test compound"),
    ("QYG2", "up_little", "up_little", "contract / launch", "news", ["Contract"], 150,
     "Birchline Robotics signs an invented supply contract"),
    ("QYG9", "up_little", "up_lot", "earnings beat", "filing", ["Earnings"], 180,
     "Ivybridge Labs files invented quarterly results above its own guidance"),
    ("QYN1", "up_little", "up_little", "contract / launch", "news", ["Product"], 40,
     "Greyfriars Instruments launches an invented test instrument"),
    ("QYN2", "up_lot", "up_little", "trial / approval", "news", ["Clinical"], 120,
     "Hollowell Therapeutics shares an invented trial update"),
    ("QYS4", "down_lot", "down_lot", "offering", "filing", ["Capital", "Offering"], 210,
     "Dovecote Pharma files an invented share offering"),
]
EARNINGS = {"QYP4": -1, "QYG6": 0, "QYU2": 3, "QYP7": 9}    # trading days from the run day (0: after this close)


def r2(x):
    return round(x, 4 if x < 1 else 2)


def fnum(x):
    """a float as the producer's json writes it"""
    return float(r2(x))


def trading_days_back(n):
    out, d = [], DAY
    z = mk.days_from_civil(d)
    while len(out) < n:
        dd = mk.civil_from_days(z)
        if mk.is_trading_day(dd):
            out.append(dd)
        z -= 1
    return list(reversed(out))


def regular_minutes(d):
    return 570, mk.close_minute(d)


def intraday_day(rng, d, prev_close, o_move, r_move, ah_move, vol, avg_vol, role):
    """5-minute bars from 04:00 to 20:00 ET; returns (bars, regular open, high, low, close, regular volume)"""
    bars = []
    open_px = prev_close * (1 + o_move)
    close_px = open_px * (1 + r_move)
    ah_px = close_px * (1 + ah_move)
    ro, rc = regular_minutes(d)
    n_pre = (ro - 240) // 5
    n_reg = (rc - ro) // 5
    n_post = (1200 - rc) // 5
    sv = vol / math.sqrt(78.0)
    hi = lo = None
    rvol = 0.0

    def leg(start, end, n, minute0, vscale, after_news=False):
        nonlocal hi, lo, rvol
        px = start
        for k in range(n):
            tgt = start + (end - start) * (k + 1) / float(n)
            nxt = tgt * (1 + rng.gauss(0, sv * 0.6))
            if k == n - 1:
                nxt = end
            o = px
            c = nxt
            h = max(o, c) * (1 + abs(rng.gauss(0, sv * 0.4)))
            l = min(o, c) * (1 - abs(rng.gauss(0, sv * 0.4)))
            m = minute0 + 5 * k
            if minute0 == ro:
                u = 1.0 + 2.2 * math.exp(-k / 6.0) + 1.2 * math.exp(-(n - 1 - k) / 5.0)
            else:
                u = 1.0
            v = avg_vol / 78.0 * vscale * u * rng.uniform(0.5, 1.5)
            if after_news and k < 12:
                v *= 6.0 - k * 0.4
            v = float(int(v))
            if v <= 0:
                px = c
                continue
            o, h, l, c = r2(o), r2(h), r2(l), r2(c)
            h, l = max(h, o, c), min(l, o, c)
            bars.append((mk.from_et(d, m), o, h, l, c, v))
            if minute0 == ro:
                hi = h if hi is None else max(hi, h)
                lo = l if lo is None else min(lo, l)
                rvol += v
            px = nxt
    pre_scale = 0.06 if role in ("prem", "idx") else 0.03
    leg(prev_close, open_px, n_pre, 240, pre_scale)
    leg(open_px, close_px, n_reg, ro, 1.0 + (3.0 if role in ("gain", "alp", "move") and d == DAY else 0.0))
    news = role in ("gain", "news") and d == DAY
    leg(close_px, ah_px, n_post, rc, pre_scale * (4.0 if news else 1.0), news)
    return bars, r2(open_px), hi, lo, r2(close_px), rvol, r2(ah_px)


PHASES = {   # phase: (stamp, now, the run's ET minute)
    "post": ("20261214_200001", "2026-12-14T20:00:01.755094", 1200),
    "pre": ("20261214_083001", "2026-12-14T08:30:01.755094", 510),
}


def build(out, phase="post"):
    """the inputs of an after-hours run (post) or of a pre-market run (pre: the same market, seen at 08:30 ET)"""
    rng = random.Random(20261214)
    stamp, now_text, now_min = PHASES[phase]
    now_s = mk.from_et(DAY, now_min, 1)
    now_ns = now_s * 10 ** 9 + NOW_NS % 10 ** 9
    now_wall_ns = now_ns - (NOW_NS - NOW_WALL_NS)
    days = trading_days_back(DAILY_BARS)
    iday = days[-INTRADAY_DAYS:]
    bars_lines, sources, naive = [], {}, {}
    info, uni, gain = {}, [], []
    regime = None
    for (sym, company, sector, industry, country, price, vol, avg_m, float_m, short_f, move, ah, role) in STOCKS:
        avg_vol = avg_m * 1e6
        n_daily = 40 if role == "thin" else DAILY_BARS
        drift = {"short": 0.0015, "gain": -0.0008, "move": 0.001}.get(role, 0.0004)
        # the daily path backwards from the last close before the intraday days, so the price ends near `price`
        closes = [price]
        for _ in range(n_daily - INTRADAY_DAYS):
            closes.append(closes[-1] / (1 + drift + rng.gauss(0, vol)))
        closes.reverse()
        if role == "short":     # a run-up into the last days, then the break
            for k in range(1, 15):
                closes[-k] *= 1 + 0.01 * (15 - k) / 15.0
        daily = []
        for k, dd in enumerate(days[-n_daily:-INTRADAY_DAYS]):
            c = closes[k]
            o = c * (1 + rng.gauss(0, vol * 0.4))
            h = max(o, c) * (1 + abs(rng.gauss(0, vol * 0.5)))
            l = min(o, c) * (1 - abs(rng.gauss(0, vol * 0.5)))
            v = float(int(avg_vol * rng.uniform(0.6, 1.5)))
            daily.append((dd, r2(o), r2(h), r2(l), r2(c), v))
        prev = daily[-1][4]
        mins = []
        last_ah = prev
        for j, dd in enumerate(iday):
            today = dd == DAY
            o_move = (ah * 0.6 if today and role in ("short",) else 0.0) + rng.gauss(0, vol * 0.3)
            if today and role in ("gain", "alp", "move"):
                o_move += move * 0.35
            r_move = (move if today else rng.gauss(drift, vol))
            ah_move = ah if today else rng.gauss(0, vol * 0.2)
            b, o, h, l, c, rv, ahc = intraday_day(rng, dd, prev, o_move, r_move, ah_move, vol, avg_vol, role)
            mins += b
            daily.append((dd, o, h, l, c, float(int(rv))))
            prev = c
            last_ah = ahc
        last_pre = None
        if phase == "pre":                  # the run is before today's open: no daily bar for today yet
            mins = [b for b in mins if b[0] < now_s]
            daily = daily[:-1]
            last_pre = mins[-1][4] if mins and mins[-1][0] >= mk.from_et(DAY, 240) else None
        for (dd, o, h, l, c, v) in daily:
            bars_lines.append(json.dumps({"k": "d", "s": sym, "d": mk.iso(dd), "o": o, "h": h, "l": l, "c": c, "v": v,
                                          "f": 1, "p": "1y", "i": "1d"}))
        for (ts, o, h, l, c, v) in mins:
            bars_lines.append(json.dumps({"k": "m", "s": sym, "ts": ts, "o": o, "h": h, "l": l, "c": c, "v": v,
                                          "f": 1, "p": "5d", "i": "5m"}))
        sources[sym + "|1y|1d"] = "synthetic"
        sources[sym + "|5d|5m"] = "synthetic"
        naive[sym + "|1y|1d"] = True
        cl = [x[4] for x in daily]
        close, pclose = cl[-1], cl[-2]
        if sym == "QYI1":
            hi = max(cl)
            dd_pct = round(100 * (1 - close / hi), 4)
            regime = {"bear_drawdown_pct": 20.0, "computed_state": "correction" if dd_pct >= 10 else "pullback",
                      "correction_drawdown_pct": 10.0, "drawdown_pct": dd_pct, "generated": "2026-12-11T20:25:02-05:00",
                      "high_close": hi, "high_date": mk.iso(daily[cl.index(hi)][0]), "high_sessions": len(cl),
                      "last_close": close, "last_date": mk.iso(DAY), "last_source": "synthetic", "override": "auto",
                      "sessions": len(cl), "since": mk.iso(DAY), "since_exact": True,
                      "sma200": round(sum(cl[-200:]) / 200.0, 4), "sma50": round(sum(cl[-50:]) / 50.0, 4),
                      "state": "correction" if dd_pct >= 10 else "pullback", "symbol": "QYI1", "version": 1}
        if role == "idx":
            continue
        mcap = float_m * 1e6 * close * 1.3
        trs = [max(daily[k][2], daily[k - 1][4]) - min(daily[k][3], daily[k - 1][4]) for k in range(1, len(daily))]
        atr = sum(trs[-14:]) / 14.0
        today_v = daily[-1][5]
        avg_v = sum(x[5] for x in daily[-63:]) / min(63, len(daily))
        earn = None
        if sym in EARNINGS:
            k = len(days) - 1 + EARNINGS[sym]
            ed = days[k] if k < len(days) else mk.civil_from_days(mk.days_from_civil(DAY) + 7 * EARNINGS[sym] // 5 + 1)
            earn = mk.from_et(ed, 960 + 30) if EARNINGS[sym] >= 0 else mk.from_et(ed, 480)
        hot = [h for h in HOT_NEWS if h[0] == sym]
        rating = hot[0][2] if hot else ("up_little" if move > 0.02 else "down_little" if move < -0.02 else "")
        e = {}
        if role != "news" or True:
            e.update({"floatShares": float_m * 1e6, "shortPercentOfFloat": short_f, "shortRatio": round(1 + short_f * 20, 2),
                      "marketCap": float(int(mcap)), "longName": company + " Inc", "shortName": company, "sector": sector,
                      "industry": industry})
        e.update({"news_count": 3 + len(hot) * 4, "tagged_news_count": 1 + len(hot) * 3,
                  "latest_news": hot[0][7] if hot else company + " posts an invented company update",
                  "news_tags": ", ".join(hot[0][5]) if hot else "General", "news_newest_ns": now_ns - (
                      (hot[0][6] if hot else 600) * 60 * 10 ** 9), "news_naive": True, "news_sources": "synthetic",
                  "news_rating": rating, "news_context_count": 5 + len(hot) * 6, "earnings_ts": earn,
                  "tam_report": "all_stocks/" + sym + "/" + sym + ".html"})
        info[sym] = e
        if role in ("univ", "move", "short", "thin", "prem"):
            gap = daily[-1][1] / pclose - 1
            hi52, lo52 = max(x[2] for x in daily[-252:]), min(x[3] for x in daily[-252:])
            wk, mo = cl[-6] if len(cl) > 6 else cl[0], cl[-22] if len(cl) > 22 else cl[0]
            rel = round(today_v / avg_v, 2)
            pre = max(0.4, min(100.0, round(abs(close / pclose - 1) * 400 + rel * 8, 1)))
            uni.append({"Ticker": sym, "Company": company, "Sector": sector, "Industry": industry, "Country": country,
                        "Market_Cap": float(int(mcap / 1e4) * 1e4), "PE": round(rng.uniform(8, 40), 2), "Price": close,
                        "Change": round(close / pclose - 1, 4), "Volume": today_v, "Beta": round(rng.uniform(0.6, 2.2), 2),
                        "ATR": round(atr, 2), "High52_Dist": round(close / hi52 - 1, 4),
                        "Low52_Dist": round(close / lo52 - 1, 4),
                        "Change_From_Open": round(close / daily[-1][1] - 1, 4), "Gap": round(gap, 4),
                        "Perf_Week": round(close / wk - 1, 4), "Perf_Month": round(close / mo - 1, 4),
                        "Volatility_W": round(vol * 1.1, 4), "Volatility_M": round(vol, 4),
                        "Avg_Volume": float(int(avg_v)), "Rel_Volume": rel,
                        "Outstanding": float_m * 1.3e6, "Float": float_m * 1e6, "Insider_Own": 0.05,
                        "Inst_Own": 0.6, "Short_Float": short_f, "Short_Ratio": round(1 + short_f * 20, 2),
                        "Source": "Finviz movers" if role == "move" else "Finviz", "Pre_Score": pre})
        if role in ("gain", "alp") and phase == "pre":
            px = last_pre if last_pre is not None else close
            gain.append({"Ticker": sym, "Company": company, "Sector": sector, "Industry": industry, "Country": country,
                         "Market_Cap": float(int(mcap / 1e4) * 1e4), "Gap": round(px / close - 1, 4),
                         "Avg_Volume": float(int(avg_v)), "Rel_Volume": round(today_v / avg_v, 2), "Price": px,
                         "Change": round(px / close - 1, 4), "Volume": float(int(today_v * 0.05)), "AH_Change": "",
                         "AH_Close": "", "AH_Volume": "", "Day_Change": "", "Day_Close": "",
                         "Source": "Alpaca SIP gainers", "Dollar_Volume": round(today_v * 0.05 * px, 1),
                         "Spread_Pct": 0.6, "Reference_Close": close, "Exchange": "NASDAQ"})
        elif role in ("gain", "alp"):
            ahc = last_ah
            g = {"Ticker": sym, "Company": company, "Sector": sector, "Industry": industry, "Country": country,
                 "Market_Cap": float(int(mcap / 1e4) * 1e4), "Gap": round(daily[-1][1] / pclose - 1, 4),
                 "Avg_Volume": float(int(avg_v)), "Rel_Volume": round(today_v / avg_v, 2)}
            if role == "gain":
                g.update({"Price": ahc, "Change": round(ahc / close - 1, 4), "Volume": today_v,
                          "AH_Change": round(ahc / close - 1, 4), "AH_Close": ahc,
                          "AH_Volume": float(int(today_v * 0.12)), "Day_Change": round(close / pclose - 1, 4),
                          "Day_Close": close, "Source": "Finviz after-hours gainers", "Dollar_Volume": "",
                          "Spread_Pct": "", "Reference_Close": "", "Exchange": ""})
            else:
                g.update({"Price": ahc, "Change": round(ahc / pclose - 1, 4), "Volume": today_v,
                          "AH_Change": "", "AH_Close": "", "AH_Volume": "", "Day_Change": "", "Day_Close": "",
                          "Source": "Alpaca SIP gainers", "Dollar_Volume": round(today_v * close, 1),
                          "Spread_Pct": 0.4, "Reference_Close": pclose, "Exchange": "NASDAQ"})
            gain.append(g)
    uni.sort(key=lambda r: (-r["Pre_Score"], r["Ticker"]))
    gain.sort(key=lambda r: -r["Change"])
    os.makedirs(out, exist_ok=True)

    def wj(name, obj, indent=None):
        with open(os.path.join(out, name), "w", encoding="utf-8") as f:
            f.write(json.dumps(obj, indent=indent) + ("\n" if indent else ""))

    def wcsv(name, rows, cols):
        with open(os.path.join(out, name), "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(cols)
            for r in rows:
                w.writerow(["" if r[c] is None else r[c] for c in cols])
    with open(os.path.join(out, "bars.jsonl"), "w", encoding="utf-8") as f:
        f.write("\n".join(bars_lines) + "\n")
    with open(os.path.join(HERE, "settings.json"), encoding="utf-8") as f:
        settings = json.load(f)
    settings["market_regime"] = regime
    prem = [s[0] for s in STOCKS if s[12] == "prem"]
    meta = {"stamp": stamp, "now": now_text, "now_ns": now_ns, "now_wall_ns": now_wall_ns, "phase": phase, "tickers": prem, "settings": settings, "market_regime": regime}
    wj("meta.json", meta, 1)
    wj("inputs.json", info)
    wj("bar_sources.json", sources)
    wj("bar_naive.json", naive)
    wj("bar_errors.json", {})
    wj("needs_profile.json", {}, 1)
    wj("picks.json", [])
    hot = []
    for (sym, rating, after, rule, kind, tags, ago, title) in HOT_NEWS:
        t = now_s - ago * 60
        iso = lambda s: "%sT%02d:%02d:%02dZ" % (mk.iso(mk.civil_from_days(s // 86400)), s % 86400 // 3600,
                                               s % 3600 // 60, s % 60)
        key = "%016x" % (abs(hash_text(sym + title)) & 0xFFFFFFFFFFFFFFFF)
        hot.append({"key": key + ":" + sym, "id": key, "symbol": sym, "rating": rating, "rule": rule, "conf": 0.4,
                    "score": 1, "title": title, "url": "https://news.example.invalid/" + key,
                    "publisher": "Synthetic Wire", "apis": ["synthetic"], "kind": kind, "tags": tags,
                    "published": iso(t), "seen": iso(t + 60), "rated": iso(t + 75), "liquidity": "ok",
                    "price": None, "avg_volume": None, "float_shares": None, "market_cap": None, "react": True,
                    "react_until": iso(t + 3600), "rating_after": after})
    wj("news_hot.json", hot)
    corr = {"caps": {"dip": [0.7, 1.15], "feature_each": 4.0, "feature_total": 8.0, "score_down": -10.0,
                     "score_up": 5.0, "stop": [0.9, 1.2], "target": [0.8, 1.15], "total": 12.0, "total_up": 5.0},
            "findings": [{"area": "SIP Day", "severity": "low", "text": "Synthetic finding: scores lowered 1.0 point."}],
            "generated": "2026-12-14T19:14:20-05:00", "host": "synthetic", "inputs": {"learning_records": 100,
            "learning_sessions": 20, "post_trades": 90, "pre_trades": 80}, "model": "sip",
            "phases": {"post": {"avg_net_pct": 0.005, "dip_factor": 1.03, "features": {}, "n_entered": 60,
                                "n_picks": 90, "no_entry_rate": 0.33, "score_offset": 1.2, "stop_factor": 1.12,
                                "stop_rate": 0.5, "t1_rate": 0.4, "target_factor": 0.94, "win_rate": 0.42},
                       "pre": {"avg_net_pct": 0.004, "dip_factor": 1.01, "features": {}, "n_entered": 55,
                               "n_picks": 80, "no_entry_rate": 0.31, "score_offset": 1.5, "stop_factor": 1.18,
                               "stop_rate": 0.6, "t1_rate": 0.41, "target_factor": 0.93, "win_rate": 0.38},
                       "regular": {"avg_net_pct": 0.012, "dip_factor": 1.08,
                                   "features": {"RVOL": {"coef": -0.015, "mean": 2.0, "points_per_sd": -0.8, "sd": 2.0},
                                                "Reward_Risk": {"coef": -0.02, "mean": 1.6, "points_per_sd": -1.0,
                                                                "sd": 0.7}},
                                   "features_active": True, "n_entered": 70, "n_picks": 100, "no_entry_rate": 0.3,
                                   "promised_win_rate": 0.57, "score_offset": -1.0, "stop_factor": 1.1,
                                   "stop_rate": 0.48, "t1_rate": 0.5, "target_factor": 0.97, "win_rate": 0.55}},
            "schema": 1, "sip_caps": {"score_down": -10.0, "score_up": 5.0, "feature_each": 4.0, "feature_total": 8.0,
                                      "total": 12.0, "total_up": 5.0, "dip": [0.7, 1.15], "target": [0.8, 1.15],
                                      "stop": [0.9, 1.2]}}
    wj("corrections.json", corr, 1)
    ucols = ["Ticker", "Company", "Sector", "Industry", "Country", "Market_Cap", "PE", "Price", "Change", "Volume",
             "Beta", "ATR", "High52_Dist", "Low52_Dist", "Change_From_Open", "Gap", "Perf_Week", "Perf_Month",
             "Volatility_W", "Volatility_M", "Avg_Volume", "Rel_Volume", "Outstanding", "Float", "Insider_Own",
             "Inst_Own", "Short_Float", "Short_Ratio", "Source", "Pre_Score"]
    gcols = ["Ticker", "Company", "Sector", "Industry", "Country", "Market_Cap", "Gap", "Avg_Volume", "Rel_Volume",
             "Price", "Change", "Volume", "AH_Change", "AH_Close", "AH_Volume", "Day_Change", "Day_Close", "Source",
             "Dollar_Volume", "Spread_Pct", "Reference_Close", "Exchange"]
    wcsv("universe.csv", uni, ucols)
    wcsv("gainers.csv", gain, gcols)
    obj = {"Ticker", "Company", "Sector", "Industry", "Country", "Source", "Exchange"}
    wj("universe_dtypes.json", {c: "object" if c in obj else "float64" for c in ucols})
    wj("gainers_dtypes.json", {c: "object" if c in obj else "float64" for c in gcols})
    return out


def make_scan(path):
    """a recorded gainers scan of the after-hours run ({"seen": [...], "losers": [...], "scanned": N, "error": ""}),
    shaped like the market data service's; the rows are invented"""
    rng = random.Random(1214)
    seen = []
    names = [("QYG1", "Ashgrove Therapeutics, Inc. Common Stock"), ("QYG9", "Ivybridge Labs Inc. Class A"),
             ("QYG3", "Copperleaf Media Co., Ltd Ordinary Shares"), ("QYH3", "Larchmont Devices, Inc."),
             ("QYG5", "Elmstead Bio \u00c9tudes Inc."), ("QYH2", "Kestrel Point Software Inc."),
             ("QYG2", "Birchline Robotics \"BR\" Corp."), ("QYQ1", "Quayside's Outfitters, Inc. Common Stock"),
             ("QYQ2", "Rook Hill Holdings Ltd"), ("QYQ3", "Sablewood Partners LP Units")]
    for k, (sym, company) in enumerate(names):
        px = round(rng.uniform(2.0, 60.0), 4 if k % 3 == 0 else 2)
        seen.append({"Change": round(0.9 - 0.07 * k, 4), "Company": company,
                     "Dollar_Volume": int(rng.uniform(1e6, 9e7)) if k % 4 else rng.uniform(1e6, 9e7),
                     "Exchange": "NASDAQ" if k % 2 else "NYSE", "Passed": k not in (3, 8), "Price": px,
                     "Spread_Pct": round(rng.uniform(0.1, 3.5), 2), "Ticker": sym})
    losers = [{"Change": -round(0.1 + 0.03 * k, 4), "Ticker": "QYL%d" % k, "Price": round(rng.uniform(2, 40), 2)}
              for k in range(4)]
    doc = {"error": "", "losers": losers, "scanned": 9876, "seen": seen}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps(doc, sort_keys=True) + "\n")
    return path


def hash_text(s):
    """a fixed 64-bit hash (FNV-1a), the same on every run"""
    h = 0xcbf29ce484222325
    for b in s.encode("utf-8"):
        h = ((h ^ b) * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
    return h


if __name__ == "__main__":
    print(build(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "inputs"),
                sys.argv[2] if len(sys.argv) > 2 else "post"))
