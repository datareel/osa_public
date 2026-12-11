#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Writes testdata/edge: hand made trend summary files that exercise the
corners of read_trend_forecast's CSV reader and report formatting
(quoted fields, doubled quotes, line breaks in quotes, a UTF-8 BOM, CRLF,
short rows, blanks, NaN, HTML special characters, the alpaca_ prefix,
files with different columns, a ticker repeated in another case, bad
file names). The real runs in testdata/daily and testdata/intraday come
from squeeze_forecast.py.
"""
import os

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "edge")
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c63606060f80f00010401005f5c4a52"
                    "0000000049454e44ae426082")

COLS = ["Ticker", "Interval", "Source", "Generated", "As_Of", "Close", "Action", "Reason", "Trend",
        "Trend_Age_Bars", "Comparable_Runs", "Expected_Remaining_Bars", "Confidence", "Expected_End",
        "Projected_Price_At_End", "RSI_14", "ADX_14", "Score", "Buy_Target_1", "Buy_Target_2", "Buy_Target_3",
        "Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Stop", "Technical_Action", "Options_Confirmation",
        "Options_Note", "Squeeze_Final_Action", "Squeeze_Note", "Squeeze_Target_1", "Squeeze_Target_2",
        "Gamma_Squeeze_Score", "Gamma_Squeeze_Risk", "Call_Wall", "Put_Wall", "Short_Squeeze_Score",
        "Short_Squeeze_Risk", "Put_Call_Volume_Ratio", "Implied_Move", "Implied_Move_Expiration", "Options_Bias",
        "Next_Earnings", "Short_Percent_Of_Float", "Days_To_Cover", "Bullish_Score", "Score_Votes",
        "Score_Trend", "Score_Options", "Score_Gamma", "Score_Short"]


def field(v):
    v = str(v)
    if any(c in v for c in ',"\r\n'):
        return '"' + v.replace('"', '""') + '"'
    return v


def write(name, rows, cols=COLS, bom=False, eol="\n", raw=None):
    path = os.path.join(HERE, name)
    with open(path, "wb") as f:
        if raw is not None:
            f.write(raw.encode())
            return
        text = eol.join([",".join(field(c) for c in cols)] +
                        [",".join(field(r.get(c, "")) for c in cols) for r in rows]) + eol
        f.write((("﻿" if bom else "") + text).encode())


def base(ticker, generated, score, **kw):
    r = {"Ticker": ticker, "Interval": "1d", "Source": "yfinance", "Generated": generated,
         "As_Of": generated[:10] + " 00:00:00", "Close": "123.45", "Trend": "Bullish", "Trend_Age_Bars": "12",
         "Comparable_Runs": "4", "Expected_Remaining_Bars": "6", "Confidence": "Moderate",
         "Expected_End": "2026-11-05", "Projected_Price_At_End": "130.1", "RSI_14": "61.234", "ADX_14": "27.5",
         "Score": "5", "Buy_Target_1": "118.2", "Buy_Target_2": "112.75", "Sell_Target_1": "131.05",
         "Sell_Target_2": "139.9", "Stop": "109.5", "Technical_Action": "BUY", "Options_Confirmation": "confirms",
         "Squeeze_Final_Action": "BUY", "Gamma_Squeeze_Score": "2", "Gamma_Squeeze_Risk": "Moderate",
         "Call_Wall": "135", "Put_Wall": "110", "Short_Squeeze_Score": "1", "Short_Squeeze_Risk": "Low",
         "Put_Call_Volume_Ratio": "0.62", "Implied_Move": "4.125", "Implied_Move_Expiration": "2026-11-06",
         "Options_Bias": "Bullish", "Next_Earnings": "2026-11-12", "Short_Percent_Of_Float": "0.0412",
         "Days_To_Cover": "1.8", "Bullish_Score": str(score), "Score_Votes": "35.71", "Score_Trend": "15",
         "Score_Options": "10", "Score_Gamma": "5", "Score_Short": "1.25",
         "Reason": "trend up with rising ADX", "Action": "BUY"}
    r.update(kw)
    return r


def main():
    os.makedirs(HERE, exist_ok=True)
    for f in os.listdir(HERE):
        os.remove(os.path.join(HERE, f))

    g1, g2, g3 = "2026-10-27 09:31:00", "2026-10-28 09:31:00", "2026-10-28 16:05:00"

    # Run 1: quoting, specials, blanks, NaN, short row, big numbers, negative close
    write("squeeze_trend_forecast_summary_20261027_093100.csv", [
        base("QUOT", g1, 71.5, Reason='range "breakout", watch 120\nthen 131', Options_Note="calls & puts <balanced>",
             Squeeze_Note="it's > 2x avg"),
        base("BIGN", g1, 55, Close="1234567.891", Sell_Target_1="1300000", Buy_Target_1="999999.995",
             Stop="-12.5", Call_Wall="nan", Put_Wall="", Implied_Move="", Short_Percent_Of_Float="NaN",
             Days_To_Cover="", Next_Earnings="", Expected_Remaining_Bars="", Confidence="", Trend="Sideways",
             Squeeze_Final_Action="", Action="SHORT SELL"),
        base("BLNK", g1, "", Close="", Trend="Bearish", Squeeze_Final_Action="SELL", Gamma_Squeeze_Risk="High",
             Short_Squeeze_Risk="High", RSI_14="", ADX_14="abc", Put_Call_Volume_Ratio=" 1.5 "),
        base("NEGS", g1, -5, Close="0", Sell_Target_1="10", Buy_Target_1="  "),
        base("HIGH", g1, 140, Close="50", Sell_Target_1="50", Buy_Target_1="45"),
    ])
    with open(os.path.join(HERE, "squeeze_trend_forecast_summary_20261027_093100.csv"), "ab") as f:
        f.write(b"SHRT,1d,yfinance,2026-10-27 09:31:00,2026-10-27\n")   # short row
        f.write(b"\n\n")                                                  # blank lines

    # Catalysts: newest last in the file, more than 8, odd URLs and quoting
    lines = ["Number,Timestamp,Type,Tags,Detail,Source,URL"]
    for i in range(11):
        url = ["https://example.com/a?b=1&c=2", "http://example.com/x", "ftp://example.com/y", "",
               "javascript:alert(1)"][i % 5]
        lines.append(f'{i+1},2026-10-2{i%8} 10:0{i%10}:00,News,"earnings, guidance",'
                     f'"Item {i} says ""up"" <b>{i}</b>",Wire,{url}')
    with open(os.path.join(HERE, "QUOT_catalysts_20261027_093100.csv"), "w") as f:
        f.write("\r\n".join(lines) + "\r\n")
    with open(os.path.join(HERE, "BIGN_catalysts_20261027_093100.csv"), "w") as f:
        f.write("Number,Timestamp,Type,Tags,Detail,Source,URL\n")   # header only
    for name in ("QUOT_squeeze_forecast_20261027_093100.png", "QUOT_gamma_20261027_093100.png",
                 "BIGN_gamma_20261027_093100.png"):
        with open(os.path.join(HERE, name), "wb") as f:
            f.write(PNG)

    # Run 2: BOM + CRLF, fewer and reordered columns, a ticker repeated in lower case (newer)
    cols2 = ["Generated", "Ticker", "Close", "Bullish_Score", "Trend", "Squeeze_Final_Action", "Sell_Target_1",
             "Buy_Target_1", "Stop", "Extra_Column"]
    write("squeeze_trend_forecast_summary_20261028_093100.csv", [
        base("quot", g2, 33.3, Extra_Column="x,y"),
        base("NEW1", g2, 88.88, Extra_Column=""),
        base("", g2, 99),                               # no ticker: kept for --all only
    ], cols=cols2, bom=True, eol="\r\n")

    # Run 3: alpaca prefix, same generated stamp tie, newer than the others
    write("alpaca_squeeze_trend_forecast_summary_20261028_160500.csv", [
        base("NEW1", g3, 12, Source="alpaca", Interval="15m"),
        base("ALPC", g3, 64.05, Source="alpaca", Interval="15m", Trend="Bearish", Squeeze_Final_Action="HOLD"),
        base("TIE1", g3, 64.05, Source="alpaca"),
    ])
    with open(os.path.join(HERE, "ALPC_alpaca_squeeze_forecast_20261028_160500.png"), "wb") as f:
        f.write(PNG)

    # Header only, empty file and names that must be skipped
    write("squeeze_trend_forecast_summary_20261026_000000.csv", [])
    write("squeeze_trend_forecast_summary_20261025_000000.csv", [], raw="")
    write("squeeze_trend_forecast_summary_2026102_000000.csv", [base("BAD1", g1, 50)])
    write("squeeze_trend_forecast_summary_20261028_09310x.csv", [base("BAD2", g1, 50)])
    write("squeeze_trend_forecast_summary_20261028_093100.csv.bak", [base("BAD3", g1, 50)])


if __name__ == "__main__":
    main()
