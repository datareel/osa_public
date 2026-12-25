# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Writes ./in: the synthetic inputs of the lists parity tests. Everything is invented: QZ.. tickers with a digit,
invented fund and company names, seeded random-walk bars, a hot list with ids and ratings only (no headlines).
Run from the repo root: python3 tests/fixtures/lists_synth/make_inputs.py
"""
import json
import os
import random
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(HERE))), "python"))   # the package osa
from osa.calendar import market as cal  # noqa: E402

IN = os.path.join(HERE, "in")
LAST = cal.Date(2026, 12, 14)


def write(rel, text):
    p = os.path.join(IN, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def trading_days(n):
    out, d = [], cal.days_from_civil(LAST)
    while len(out) < n:
        if cal.is_trading_day(cal.civil_from_days(d)):
            out.append(cal.iso(cal.civil_from_days(d)))
        d -= 1
    return out[::-1]


def walk(rng, sym, days, start, vol, volume):
    lines, c = [], start
    for day in days:
        o = round(c * (1 + rng.gauss(0, vol / 3)), 4)
        c2 = round(max(0.5, o * (1 + rng.gauss(0, vol))), 4)
        h = round(max(o, c2) * (1 + abs(rng.gauss(0, vol / 2))), 4)
        lo = round(min(o, c2) * (1 - abs(rng.gauss(0, vol / 2))), 4)
        v = float(int(volume * (0.5 + rng.random())))
        lines.append({"k": "d", "s": sym, "d": day, "o": o, "h": h, "l": lo, "c": c2, "v": v})
        c = c2
    return lines


def jl(lines):
    return "".join(json.dumps(x) + "\n" for x in lines)


def main():
    if os.path.isdir(IN):
        shutil.rmtree(IN)
    rng = random.Random(20261214)
    days = trading_days(45)

    # ---- lists.json (the twin's and the reference engine's etc/lists.json) ----
    cfg = {"_comment": "synthetic lists settings",
           "etf_pool_3x": ["QZA1", "QZB1", "QZC1", "QZD1", "QZE1", "QZF1", "QZG1", "QZH1"],
           "etf_max": 3, "etf_min_avg_volume": 200000, "etf_min_dollar_volume": 5000000,
           "premium_seed": ["QZS1", "QZS2"], "premium_allowlist": ["QZS3"], "premium_denylist": ["QZS9"],
           "premium_max": 4, "asset_names_min": 3, "night_top": 4}
    write("etc/lists.json", json.dumps(cfg, indent=1) + "\n")

    # ---- the screener's profile table (fund and company names) ----
    prof = [("QZA1", "Qz Synthetic Daily Alpha Bull 3X Shares", "0"),
            ("QZB1", "Qz Synthetic Daily Alpha Bear 3X Shares", "0"),
            ("QZC1", "Qz Synthetic UltraPro Beta Fund", ""),
            ("QZD1", "Qz Synthetic Daily Gamma Bull 3X Shares", ""),
            ("QZE1", "Qz Synthetic Daily Delta Bull 3X Shares", ""),
            ("QZF1", "Qz Synthetic Daily Epsilon Bull 3X Shares", ""),
            ("QZG1", "Qz Synthetic Income Fund", ""),
            ("QZS1", "Qz Seed One Inc", "45000000000"),
            ("QZS2", "Qz Seed Two Corp", "1200000000"),
            ("QZS3", "Qz Allow Three Ltd", "9000000000"),
            ("QZS4", "Qz Screen Four Inc", "30000000000")]
    write("osa/var/stock_market_data/finvizelite_profile_stock_table_20261213.csv",
          "Ticker,Company,Market Cap\nQZA1,Old Name,1\n")
    write("osa/var/stock_market_data/finvizelite_profile_stock_table_20261214.csv",
          "No.,Ticker,Company,Market Cap\n" + "".join(
              '%d,%s,"%s",%s\n' % (i + 1, t, n, m) for i, (t, n, m) in enumerate(prof)))

    # ---- ETF daily bars ----
    etf = []
    for sym, start, vol, volume in (("QZA1", 40.0, 0.05, 3e6), ("QZB1", 25.0, 0.06, 2e6), ("QZC1", 60.0, 0.045, 1e6),
                                    ("QZD1", 15.0, 0.07, 4e6), ("QZE1", 80.0, 0.02, 2e6), ("QZG1", 30.0, 0.05, 1e6)):
        etf += walk(rng, sym, days[-32:], start, vol, volume)
    etf += walk(rng, "QZF1", days[-5:], 20.0, 0.05, 1e6)   # too few sessions
    etf.insert(3, {"k": "x", "s": "QZA1"})                  # not a daily bar: skipped
    write("bars/etf_bars.jsonl", jl(etf) + "not json\n")

    # ---- the premium list: the newest driver run's universe, bars ----
    uni = ("Ticker,Price,ATR,Avg_Volume,Market_Cap\n"
           "QZS4,120.5,6.2,9000000,30000000000\n"
           "QZS5,45.0,2.0,9000000,8000000000\n"          # ATR under the floor on the screen
           "QZS6,210.0,9.5,4000000,\n"                     # no cap: passes the screen
           "QZS9,300.0,12.0,9000000,90000000000\n"         # denied
           "QZA1,40.0,5.0,9000000,1000000000\n"            # a 3x pool ETF
           "QZS7,95.0,8.0,8000000,500000000\n"            # cap under the floor
           "QZS8,150.0,7.0,7000000,60000000000\n"
           "QZS4,121.0,6.3,9100000,31000000000\n")         # repeated: keeps its place, its last cap
    write("osa/var/osa_sip_run_cpp/driver/20261214_160501/inputs/universe.csv", uni)
    write("osa/var/osa_sip_run_cpp/driver/20261214_160501/out/lists.json", "{}\n")
    write("osa/var/osa_sip_run_cpp/driver/20261213_160501/inputs/universe.csv", "Ticker,Price\nQZS5,1\n")
    write("osa/var/osa_sip_run_cpp/driver/20261213_160501/out/lists.json", "{}\n")
    write("osa/var/osa_sip_run_cpp/driver/20261215_000000/inputs/universe.csv", "Ticker\n")   # no out/lists.json
    prem = []
    for sym, start, vol, volume in (("QZS1", 150.0, 0.03, 6e6), ("QZS2", 60.0, 0.05, 12e6), ("QZS3", 22.0, 0.02, 3e6),
                                    ("QZS4", 120.0, 0.04, 9e6), ("QZS6", 210.0, 0.035, 4e6),
                                    ("QZS8", 150.0, 0.045, 7e6)):
        prem += walk(rng, sym, days[-31:], start, vol, volume)
    write("bars/premium_bars.jsonl", jl(prem))

    # ---- asset names: a saved assets answer and the gainers scan's day cache ----
    assets = [{"symbol": "QZA1", "name": "Qz Synthetic Daily Alpha Bull 3X Shares", "status": "active"},
              {"symbol": " qzs1 ", "name": " Qz Seed One Inc ", "status": "active"},
              {"symbol": "QZS2", "name": "Qz Seed Two Corp"},
              {"symbol": "QZX1", "name": "Qz Gone Inc", "status": "inactive"},
              {"symbol": "QZÉ1", "name": "Qz Accent Inc", "status": "active"},
              {"symbol": "QZN1", "name": "Qz Café Holdings", "status": "active"},
              {"symbol": "QZ/W1", "name": "Qz Warrant", "status": "active"},
              {"symbol": "QZE1", "name": "", "status": "active"},
              {"symbol": 7, "name": "Seven", "status": "active"}]
    write("answers/alpaca_assets.1.json", json.dumps(assets) + "\n")
    write("answers_short/alpaca_assets.1.json", json.dumps(assets[:2]) + "\n")
    write("osa/var/osa_sip/cache/alpaca_assets.json",
          json.dumps([{"symbol": "QZC1", "name": "Qz Cached Fund"}, {"symbol": "QZS1", "name": "Qz Seed One Cached"}])
          + "\n")
    write("old_asset_names.json", json.dumps({"QZOLD1": "Qz Old Name", "QZS1": "Qz Seed One Old", "_x": "skip"},
                                             indent=0, sort_keys=True) + "\n")

    # ---- daily bars as saved answers (two pages, one invalid symbol) ----
    def page(syms, token):
        bars = {}
        for s in syms:
            rows = []
            for x in etf:
                if x.get("s") == s and x.get("k") == "d":
                    rows.append({"t": x["d"] + "T05:00:00Z", "o": x["o"], "h": x["h"], "l": x["l"], "c": x["c"],
                                 "v": x["v"] + 0.7})
            bars[s] = rows
        return {"bars": bars, "next_page_token": token}

    write("answers/alpaca_daily.1.json", json.dumps({"message": "invalid symbol: QZH1"}) + "\n")
    write("answers/alpaca_daily.1.status", "422\n")
    write("answers/alpaca_daily.2.json", json.dumps(page(["QZA1", "QZB1", "QZC1"], "p2")) + "\n")
    write("answers/alpaca_daily.3.json", json.dumps(page(["QZD1", "QZE1", "QZF1", "QZG1"], None)) + "\n")

    # ---- the overnight list ----
    hot = {"items": [
        {"id": "h1", "symbol": "QZN1", "rating_after": "up_lot", "published": "2026-12-15T01:00:00Z", "run_prob": 0.4,
         "rule": "r1", "title": "item one", "price": 12.5, "float_shares": 9000000, "avg_volume": 2000000},
        {"id": "h2", "symbol": "qzn1", "rating_after": "up_little", "published": "2026-12-14T23:00:00Z",
         "run_prob": 0.9},
        {"id": "h3", "symbol": "QZN2", "rating": "explode", "published": "2026-12-14T21:30:00-05:00",
         "run_prob": "0.55", "title": "item three"},
        {"id": "h4", "symbol": "QZN3", "rating_after": "down_lot", "published": "2026-12-15T01:00:00Z"},
        {"id": "h5", "symbol": "QZN4", "rating_after": "up_little", "published": "2026-12-10T01:00:00Z"},
        {"id": "h6", "symbol": "QZP1", "check": {"rating_after": "up_lot"}, "published": "2026-12-15T02:00:00Z",
         "price": 0.5},
        {"id": "h7", "symbol": "QZN5", "rating_after": "up_lot", "published": "2026-12-15T01:30:00Z",
         "run_prob": 0.2}]}
    write("osa/news/hot/hot_list.json", json.dumps(hot, indent=1) + "\n")
    write("osa/screeners/sip/reports/sip_daytrade_top10_post.csv",
          "DT_Rank,Ticker,Score\n1,QZM1,80\n2,QZN1,70\n3,QZM2,60\n4,nan,1\n5,A;B,1\n")
    write("osa/screeners/sip/reports/sip_movers_post.csv", "Ticker,Change\nQZM1,0.3\nQZM3,0.2\n")
    cols = ["DT_Rank", "Ticker", "Night_Last", "AH_Last", "AH_Change", "AH_Volume", "AH_Day", "Bars_Source",
            "Reference_Price", "Buy_Start", "Add_Price", "Stop_Exit", "Average_Entry", "Sell_Target_1",
            "Sell_Target_2", "Sell_Target_3", "Sell_Target_4", "Reward_Risk", "Session_Levels", "RSI_14", "ADR_Pct",
            "Direction"]
    rows = [
        ["1", "QZN1", "13.1", "12.6", "0.0581", "152000", "2026-12-14", "intraday 5m", "13.1", "13.05", "12.8",
         "12.4", "12.95", "13.6", "14.2", "14.9", "15.5", "2.3", '"pm_high 13.40; ah_high 13.25"', "62.5",
         "0.061", "Bullish"],
        ["2", "QZN2", "", "8.4", "0.124", "98000", "2026-12-14", "", "8.4", "8.35", "8.2", "7.9", "8.3", "8.9",
         "9.3", "", "", "1.9", "", "71.0", "0.08", "Sideways"],
        ["3", "QZP1", "0.52", "0.5", "", "500000", "2026-12-14", "intraday 5m", "0.52", "0.51", "", "0.47", "",
         "0.56", "0.6", "", "", "2.0", "", "", "", ""],
        ["4", "QZM1", "21.0", "20.5", "0.31", "300000", "2026-12-14", "intraday 5m", "21.0", "20.9", "20.6", "19.8",
         "20.8", "22.0", "23.5", "", "", "1.5", "", "88.0", "0.05", "Bullish"],
        ["5", "QZM2", "6.2", "6.0", "0.02", "40000", "2026-12-14", "intraday 5m", "6.2", "6.15", "6.05", "5.9",
         "6.1", "6.5", "6.8", "", "", "1.8", "", "55.0", "0.04", "Bearish"],
        ["6", "QZN5", "4.4", "4.2", "0.05", "60000", "2026-12-14", "intraday 5m", "4.4", "4.38", "4.3", "4.1",
         "4.35", "4.7", "5.0", "", "", "2.1", "", "48.0", "", "Warmup"],
        ["7", "QZM3", "0.8", "0.79", "0.01", "1000", "2026-12-14", "", "0.8", "0.8", "", "0.75", "", "0.85",
         "0.9", "", "", "1.0", "", "40.0", "0.03", "Bullish"],
    ]
    write("night/recorded_full.csv", ",".join(cols) + "\n" + "".join(",".join(r) + "\n" for r in rows))

    # ---- the hot picks: a synthetic requests folder ----
    def req(rid, t, src, created, exp_at, action="add", pr=None, extra=None, sessions=("pre", "regular", "post"),
            sf=1.0, side="long", reason=""):
        r = {"id": rid, "ticker": t, "side": side, "reason": reason, "source": src, "created": created,
             "expires": "day", "expires_at": exp_at, "size_factor": sf, "sessions": list(sessions),
             "priority": pr if pr is not None else (5 if src.startswith("manual:") else 1), "action": action}
        if extra:
            r.update(extra)
        return r

    reqs = [
        req("20261214080000-QZA1-000001", "QZA1", "finviz:gainers", "2026-12-14T08:00:00", "2026-12-14T20:00:00"),
        req("20261214080100-QZB1-000002", "QZB1", "finviz:gainers", "2026-12-14T08:01:00", "2026-12-14T20:00:00",
            sf=0.5, sessions=("regular",)),
        req("20261214081000-QZC1-000003", "QZC1", "manual:tester", "2026-12-14T08:10:00", "2026-12-14T20:00:00",
            reason="watch the open"),
        req("20261214090000-QZA1-000004", "QZA1", "manual:tester", "2026-12-14T09:00:00", "2026-12-14T16:00:00",
            action="remove"),
        req("20261214100000-QZA1-000005", "QZA1", "finviz:gainers", "2026-12-14T10:00:00", "2026-12-14T20:00:00"),
        req("20261214100500-QZD1-000006", "QZD1", "finviz:afterhours_gainers", "2026-12-14T10:05:00",
            "2026-12-14T20:00:00", pr=3, side="short"),
        req("20261214101000-X-000007", "", "manual:tester", "2026-12-14T10:10:00", "2026-12-14T20:00:00",
            action="remove", extra={"target_id": "20261214080100-QZB1-000002"}),
        req("20261214110000-QZE1-000008", "QZE1", "manual:other", "2026-12-14T11:00:00", "2026-12-14T12:00:00"),
        req("20261214120000-QZG1-000009", "QZG1", "finviz:gainers", "2026-12-14T12:00:00", "2026-12-15T20:00:00",
            sf=2.5, pr=7),
        req("20261214120000-QZG1-000009", "QZG1", "finviz:gainers", "2026-12-14T12:00:00", "2026-12-15T20:00:00",
            sf=1.5, pr=7),
        req("20261214130000-QZN1-000010", "QZN1", "manual:tester", "2026-12-14T13:00:00", "2026-12-15T09:30:00",
            reason="café résumé"),
    ]
    write("picks/requests.jsonl", "".join(json.dumps(r) + "\n" for r in reqs))
    write("picks/bad_lines.jsonl", "not json\n{\"action\": \"add\"}\n\n" + json.dumps(reqs[0]) + "\n")
    print("inputs written to", IN)


if __name__ == "__main__":
    main()
