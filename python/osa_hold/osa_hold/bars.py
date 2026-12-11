# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Canned and recorded bars for the TAM / FAM plan runs (the osa_prod twins: canned_fetch, fallback_fetch,
recording_fetch and BarsRecorder in cpp/osa_hold/osa_tam_swing.cpp and hold_run.h).

The bars file (--bars-file FILE, --record-bars FILE) is osa_prod's form:

    {"1d": {SYMBOL: [["YYYY-MM-DD", open, high, low, close, volume], ...]},
     "60m": {SYMBOL: [[UTC seconds, open, high, low, close, volume], ...]}}

A missing value is null. The dev cores run on main's recorded bars (automate/osa_hold_core.sh, the wrappers'
--core): --bars-file main's bars_latest.json, --bars-fallback for the symbols it lacks.

Each class has the provider interface the plan runs read (history_many; ticker() and history() are passed to the
`live` provider, so the company fundamentals and the per-ticker reads still work).

NOTICE: Rules based estimate from public market data. It is not financial advice.
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
from pathlib import Path

import pandas as pd

log = logging.getLogger('osa_hold.bars')

OHLCV = ['Open', 'High', 'Low', 'Close', 'Volume']
INTERVALS = ('1d', '60m')


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else float('nan')


def frame_of(rows, interval: str) -> pd.DataFrame:
    """One symbol's rows of the bars file -> bars (a naive date index for 1d, a UTC time index for 60m)."""
    keep, idx = [], []
    for r in rows or ():
        if not isinstance(r, list) or len(r) < 6:
            continue
        if interval == '1d':
            if not isinstance(r[0], str):
                continue
            try:
                t = pd.Timestamp(r[0])
            except ValueError:
                continue
        else:
            if not isinstance(r[0], (int, float)):
                continue
            t = pd.Timestamp(int(r[0]), unit='s', tz='UTC')
        idx.append(t)
        keep.append([_num(v) for v in r[1:6]])
    if not keep:
        return pd.DataFrame(columns=OHLCV)
    return pd.DataFrame(keep, columns=OHLCV, index=pd.DatetimeIndex(idx).as_unit('ns'))


def rows_of(bars: pd.DataFrame, interval: str) -> list:
    """Bars -> the bars file's rows."""
    out = []
    if bars is None or bars.empty:
        return out
    idx = pd.DatetimeIndex(bars.index)
    for t, row in zip(idx, bars[OHLCV].itertuples(index=False, name=None)):
        if interval == '1d':
            day = (t.tz_convert('America/New_York') if t.tzinfo is not None else t).strftime('%Y-%m-%d')
            first = day
        else:
            first = int((t if t.tzinfo is not None else t.tz_localize('America/New_York')).timestamp())
        out.append([first] + [None if (v is None or (isinstance(v, float) and math.isnan(v))) else float(v)
                              for v in row])
    return out


class _Passing:
    """ticker() / history() / history_day() go to the live provider (made on first use)."""

    def __init__(self, live=None, make_live=None):
        self._live, self._make_live = live, make_live

    @property
    def live(self):
        if self._live is None and self._make_live is not None:
            self._live = self._make_live()
        return self._live

    def ticker(self, symbol):
        if self.live is None:
            raise RuntimeError('no live provider for the per-ticker reads')
        return self.live.ticker(symbol)

    def history(self, *a, **kw):
        return self.live.history(*a, **kw)

    def history_day(self, *a, **kw):
        return self.live.history_day(*a, **kw)


class CannedBars(_Passing):
    """The bars of a bars file; `fallback` asks the live provider for the symbols the file lacks."""

    def __init__(self, path, live=None, make_live=None, fallback: bool = False):
        super().__init__(live, make_live)
        doc = json.loads(Path(path).read_text(encoding='utf-8'))
        self.bars = {iv: {s: frame_of(r, iv) for s, r in ((doc or {}).get(iv) or {}).items()} for iv in INTERVALS}
        self.fallback = fallback

    def history_many(self, symbols, period=None, interval='1d', start=None, **kw):
        have = self.bars.get(interval, {})
        out = {s: have[s] for s in dict.fromkeys(symbols) if s in have and not have[s].empty}
        rest = [s for s in dict.fromkeys(symbols) if s not in out]
        if rest and self.fallback and self.live is not None:
            log.info("%d symbols not in the bars file: from the live provider", len(rest))
            out.update(self.live.history_many(rest, period=period, interval=interval, start=start, **kw) or {})
        return out


class RecordingBars(_Passing):
    """Keeps every history_many answer of `inner`; save() writes them as a bars file (for the dev cores)."""

    def __init__(self, inner):
        super().__init__(inner)
        self.inner = inner
        self.got = {iv: {} for iv in INTERVALS}

    def ticker(self, symbol):
        return self.inner.ticker(symbol)

    def history_many(self, symbols, period=None, interval='1d', start=None, **kw):
        out = self.inner.history_many(symbols, period=period, interval=interval, start=start, **kw)
        if interval in self.got:
            for s, bars in (out or {}).items():
                self.got[interval][s] = bars
        return out

    def save(self, path) -> None:
        doc = {iv: {s: rows_of(b, iv) for s, b in self.got[iv].items()} for iv in INTERVALS}
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix='.' + path.name, dir=str(path.parent))
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(doc, handle, allow_nan=False, separators=(',', ':'))
        os.replace(tmp, path)


class SplitProvider:
    """The plan bars from `bars` (yfinance, as osa_prod's hold_history), the per-ticker reads (FAM company
    fundamentals) from `tickers` (the ticker reader: paid feeds first, yfinance as the backup)."""

    def __init__(self, bars, tickers):
        self.bars, self.tickers = bars, tickers

    def history_many(self, *a, **kw):
        return self.bars.history_many(*a, **kw)

    def history(self, *a, **kw):
        return self.bars.history(*a, **kw)

    def history_day(self, *a, **kw):
        return self.bars.history_day(*a, **kw)

    def ticker(self, symbol):
        return self.tickers.ticker(symbol)
