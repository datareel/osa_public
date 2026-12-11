# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA patterns: candlestick, chart and day trade setup detection, the pattern database's records and the
forward outcome study (personal, 2026-11-02: "start tracking chart candle stick patterns", "Classic ABCD
reversals", "There are many patterns", "Need a candlestick pattern database added", "That is where we will
get our patterns from and learning algorithm input data").

  catalog.py   every pattern the detectors know: name, family, direction, bars, description (kind 20 records)
  candles.py   candlestick patterns, vectorized over an OHLCV frame (one to five bars)
  chart.py     chart patterns on zigzag pivots (double / triple tops and bottoms, head and shoulders,
               triangles, wedges, channels, cup and handle, ABCD and its reversals)
  setups.py    intraday setups (bull / bear flag, VWAP reclaim, red to green, gap and go, opening range,
               HOD and pre-market high breaks, micro pullback)
  context.py   what was true at the detection bar: trend, VWAP, relative volume, ATR, session, gap
  detect.py    runs all of them on one ticker's bars at a timeframe -> detection records (kind 21)
  outcome.py   labels a detection from the bars after it: +3/5/7% before -3/5/10% (kind 22)
  store.py     the append-only JSONL master copy that cpp/bin/osa_pattern_ingest reads into its OODB
  study.py     walk-forward study: fit days pick the patterns with an edge, test days confirm or reject
  finviz.py    Finviz Elite's daily candlestick and chart pattern screens, imported as detections

Nothing here places or changes an order: patterns feed the trader only after an out-of-sample edge.
"""
