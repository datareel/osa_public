#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

"""
RSI bearish trend detector using yfinance.

Install:  pip install yfinance pandas numpy
Usage:    python rsi_bearish.py AAPL MSFT TSLA
"""
import sys
import numpy as np
import pandas as pd
import yfinance as yf


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder's RSI."""
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - 100 / (1 + rs)


def bearish_divergence(close: pd.Series, rsi_s: pd.Series, window: int = 5, lookback: int = 60) -> bool:
    """Price makes a higher high while RSI makes a lower high."""
    c = close.tail(lookback)
    r = rsi_s.tail(lookback)
    # local peaks: highest value within +/- window bars
    peaks = [
        i for i in range(window, len(c) - window)
        if c.iloc[i] == c.iloc[i - window:i + window + 1].max()
    ]
    if len(peaks) < 2:
        return False
    p1, p2 = peaks[-2], peaks[-1]
    return c.iloc[p2] > c.iloc[p1] and r.iloc[p2] < r.iloc[p1]


def analyze(ticker: str, period: str = "1y", rsi_period: int = 14) -> dict:
    df = yf.download(ticker, period=period, interval="1d", auto_adjust=True, progress=False)
    if df.empty:
        raise ValueError(f"No data for {ticker}")

    close = df["Close"]
    if isinstance(close, pd.DataFrame):  # newer yfinance returns MultiIndex columns
        close = close.iloc[:, 0]
    close = close.dropna()

    r = rsi(close, rsi_period)
    sma50 = close.rolling(50).mean()

    now_rsi, prev_rsi = r.iloc[-1], r.iloc[-2]
    signals = {
        "RSI below 50 (bearish momentum)": now_rsi < 50,
        "RSI crossed down through 70 (overbought exit)": prev_rsi >= 70 > now_rsi,
        "RSI crossed down through 50": prev_rsi >= 50 > now_rsi,
        "Price below 50-day SMA": close.iloc[-1] < sma50.iloc[-1],
        "RSI falling 3 days in a row": bool((r.diff().tail(3) < 0).all()),
        "Bearish divergence (price HH, RSI LH)": bearish_divergence(close, r),
    }

    score = sum(bool(v) for v in signals.values())
    if score >= 4:
        verdict = "BEARISH"
    elif score >= 2:
        verdict = "WEAK / CAUTION"
    else:
        verdict = "NOT BEARISH"

    return {
        "ticker": ticker,
        "price": float(close.iloc[-1]),
        "rsi": float(now_rsi),
        "signals": signals,
        "score": score,
        "verdict": verdict,
    }


def main():
    tickers = sys.argv[1:] or ["WOLF"]
    for t in tickers:
        try:
            res = analyze(t)
        except Exception as e:
            print(f"{t}: error - {e}\n")
            continue
        print(f"=== {res['ticker']} | price {res['price']:.2f} | RSI {res['rsi']:.1f} ===")
        for name, hit in res["signals"].items():
            print(f"  [{'x' if hit else ' '}] {name}")
        print(f"  Score {res['score']}/{len(res['signals'])} -> {res['verdict']}\n")


if __name__ == "__main__":
    main()
    
