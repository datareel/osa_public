#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

"""
VWAP bearish trend detector using yfinance (intraday, session VWAP).

Install:  pip install yfinance pandas numpy
Usage:    python vwap_bearish.py AAPL TSLA SPY
          python vwap_bearish.py SPY --interval 1m --period 1d
"""
import argparse
import pandas as pd
import yfinance as yf


def load_intraday(ticker: str, period: str, interval: str) -> pd.DataFrame:
    df = yf.download(ticker, period=period, interval=interval,
                     auto_adjust=True, progress=False)
    if df.empty:
        raise ValueError(f"No data for {ticker}")
    if isinstance(df.columns, pd.MultiIndex):  # newer yfinance versions
        df.columns = df.columns.get_level_values(0)
    df = df[df["Volume"] > 0].dropna()
    return df


def add_session_vwap(df: pd.DataFrame) -> pd.DataFrame:
    """VWAP resets at the start of each trading day."""
    df = df.copy()
    df["session"] = df.index.date
    typical = (df["High"] + df["Low"] + df["Close"]) / 3
    df["pv"] = typical * df["Volume"]
    df["vwap"] = df.groupby("session")["pv"].cumsum() / df.groupby("session")["Volume"].cumsum()
    return df


def analyze(ticker: str, period: str = "5d", interval: str = "5m",
            slope_bars: int = 12, cross_bars: int = 6) -> dict:
    df = add_session_vwap(load_intraday(ticker, period, interval))
    today = df[df["session"] == df["session"].iloc[-1]]

    if len(today) < slope_bars + 1:
        raise ValueError(f"Only {len(today)} bars in the current session; need more data")

    last = today.iloc[-1]
    below = today["Close"] < today["vwap"]

    # Bearish cross: price was above VWAP, then closed below it recently
    recent = below.tail(cross_bars + 1)
    crossed_down = bool((~recent.iloc[:-1]).any() and recent.iloc[-1])

    # Rejection: a recent bar's high reached VWAP but closed below it
    r = today.tail(slope_bars)
    rejection = bool(((r["High"] >= r["vwap"]) & (r["Close"] < r["vwap"])).any()
                     and last["Close"] < last["vwap"])

    # Lower highs: latest window's high below the previous window's high
    cur_high = today["High"].tail(slope_bars).max()
    prev_high = today["High"].iloc[-2 * slope_bars:-slope_bars].max() if len(today) >= 2 * slope_bars else float("nan")

    signals = {
        "Price below VWAP": last["Close"] < last["vwap"],
        "70%+ of session bars closed below VWAP": below.mean() >= 0.70,
        f"VWAP sloping down (vs {slope_bars} bars ago)": last["vwap"] < today["vwap"].iloc[-slope_bars - 1],
        f"Crossed below VWAP in last {cross_bars} bars": crossed_down,
        "Failed retest of VWAP (rejection)": rejection,
        "Lower highs (recent vs prior window)": bool(cur_high < prev_high),
    }
    score = sum(bool(v) for v in signals.values())
    verdict = "BEARISH" if score >= 4 else "WEAK / CAUTION" if score >= 2 else "NOT BEARISH"

    return {
        "ticker": ticker,
        "price": float(last["Close"]),
        "vwap": float(last["vwap"]),
        "dist_pct": float((last["Close"] / last["vwap"] - 1) * 100),
        "signals": signals,
        "score": score,
        "verdict": verdict,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tickers", nargs="*", default=["WOLF"])
    ap.add_argument("--period", default="5d")
    ap.add_argument("--interval", default="5m")  # 1m only allows ~7 days; 5m up to 60 days
    args = ap.parse_args()

    for t in args.tickers:
        try:
            res = analyze(t, args.period, args.interval)
        except Exception as e:
            print(f"{t}: error - {e}\n")
            continue
        print(f"=== {res['ticker']} | price {res['price']:.2f} | VWAP {res['vwap']:.2f} "
              f"({res['dist_pct']:+.2f}%) ===")
        for name, hit in res["signals"].items():
            print(f"  [{'x' if hit else ' '}] {name}")
        print(f"  Score {res['score']}/{len(res['signals'])} -> {res['verdict']}\n")


if __name__ == "__main__":
    main()
