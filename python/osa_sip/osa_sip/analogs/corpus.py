# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The analog corpus: a setup vector and its long-side outcome for every Nth 1 minute bar (4:00-20:00) of every
ticker-day in the pattern database's own candles ($OSA_DATA/patterns/candles/<day>/<SYM>_1m.csv.gz), the same
bars the patterns study uses as its baseline (collect.BASELINE_EVERY = 5). One file a day:

  $OSA_DATA/var/osa_analogs/corpus/<day>.npz     (OSA_ANALOGS_DIR overrides $OSA_DATA/var/osa_analogs)

    X          float32 [n, width]   the vectors (vector.py)
    labels     int8    [n, 9]       outcome.PAIRS: +1 target first, -1 stop first, 0 neither by 20:00
    rets       float32 [n, 7]       RET_COLS: ret_5, ret_15, ret_30, ret_60, ret_end, mfe, mae (%)
    phase      int8    [n]          vector.PHASE_CODE
    minute     int16   [n]          minute of the day (ET)
    ext        float32 [n, 3]       vwap_atr, lod_atr, day_chg (subsets in reports; not in the vector)
    ticker     str     [n]
    version    the vector VERSION and WINDOW the file was made with (a mismatch rebuilds the day)

Only complete days (20:00 passed) are written; labels judge bars i+1 .. 20:00 (outcome.label). Written once a
day by `osa_analogs.py build`; never read by a trade path. Plain files under var/ (not replicated).
"""

from __future__ import annotations

import datetime
import json
import logging
import os
from pathlib import Path

import numpy as np

from ..config import default_data_dir
from ..patterns import bars as pbars
from ..patterns import outcome
from ..patterns import store as pstore
from . import vector

log = logging.getLogger(__name__)

EVERY = 5
RET_COLS = ('ret_5', 'ret_15', 'ret_30', 'ret_60', 'ret_end_pct', 'mfe_pct', 'mae_pct')
EXT_COLS = ('vwap_atr', 'lod_atr', 'day_chg')


def root(data_dir=None) -> Path:
    env = os.environ.get('OSA_ANALOGS_DIR')
    if env:
        return Path(env).expanduser()
    return Path(data_dir or default_data_dir()) / 'var' / 'osa_analogs'


def day_path(day: str, data_dir=None) -> Path:
    return root(data_dir) / 'corpus' / f'{day}.npz'


def candle_days(first: str, last: str, data_dir=None) -> list[str]:
    folder = pstore.root(data_dir) / 'candles'
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.iterdir() if p.is_dir() and len(p.name) == 10 and first <= p.name <= last)


def prev_closes(day: str, data_dir=None) -> dict:
    """{ticker: the prior trading day's regular-session close} from the kind 23 candle records."""
    folder = pstore.root(data_dir) / 'candles'
    if not folder.is_dir():
        return {}
    earlier = sorted(p for p in folder.glob('????-??-??.jsonl') if p.name[:10] < day)
    if not earlier:
        return {}
    out = {}
    with open(earlier[-1], encoding='utf-8') as fh:
        for line in fh:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get('session') == 'regular' and r.get('close'):
                out[r['ticker']] = float(r['close'])
    return out


def frame_rows(df, ticker: str, day: datetime.date, prev_close=None, every: int = EVERY, spec=None) -> dict | None:
    """The corpus rows of one ticker-day frame (dict of arrays), None when it has none."""
    fv = vector.FrameVectors(df, prev_close, spec)
    on_day = np.flatnonzero((fv.date == day) & fv._on_day)
    X, labels, rets, phase, minute, ext = [], [], [], [], [], []
    n = len(df)
    for i in on_day[::every]:
        i = int(i)
        v = fv.at(i)
        if v is None:
            continue
        lab = outcome.label(df, i, 1, n, None, 1)
        if lab is None:
            continue
        X.append(v)
        labels.append([lab['labels'][p] for p in outcome.PAIRS])
        rets.append([np.nan if lab.get(k) is None else lab[k] for k in RET_COLS])
        ph = fv.phase(i)
        phase.append(vector.PHASE_CODE.get(ph, -1))
        minute.append(int(fv.minute[i]))
        e = fv.extension(i)
        ext.append([e[k] for k in EXT_COLS])
    if not X:
        return None
    return {'X': np.asarray(X, np.float32), 'labels': np.asarray(labels, np.int8),
            'rets': np.asarray(rets, np.float32), 'phase': np.asarray(phase, np.int8),
            'minute': np.asarray(minute, np.int16), 'ext': np.asarray(ext, np.float32),
            'ticker': np.asarray([ticker] * len(X))}


def concat(parts: list[dict]) -> dict:
    keys = ('X', 'labels', 'rets', 'phase', 'minute', 'ext', 'ticker')
    if not parts:
        w = vector.width()
        return {'X': np.zeros((0, w), np.float32), 'labels': np.zeros((0, len(outcome.PAIRS)), np.int8),
                'rets': np.zeros((0, len(RET_COLS)), np.float32), 'phase': np.zeros(0, np.int8),
                'minute': np.zeros(0, np.int16), 'ext': np.zeros((0, len(EXT_COLS)), np.float32),
                'ticker': np.zeros(0, dtype='<U12')}
    return {k: np.concatenate([p[k] for p in parts]) for k in keys}


def _version() -> np.ndarray:
    return np.asarray([vector.VERSION, vector.WINDOW], np.int32)


def build_day(day: str, data_dir=None, every: int = EVERY, refresh: bool = False, now=None) -> dict:
    """Writes one day's corpus file from the cached 1 minute candles. Returns {'day', 'rows', 'tickers', 'skipped'}."""
    path = day_path(day, data_dir)
    if path.exists() and not refresh:
        try:
            with np.load(path) as z:
                if list(z['version']) == list(_version()):
                    return {'day': day, 'rows': int(z['X'].shape[0]), 'tickers': None, 'skipped': 'exists'}
        except Exception:                      # noqa: BLE001 - a damaged file is rebuilt
            pass
    now = now or datetime.datetime.now()
    d = datetime.date.fromisoformat(day)
    if now.date() < d or (now.date() == d and now.hour < 20):
        return {'day': day, 'rows': 0, 'tickers': 0, 'skipped': 'day not complete'}
    folder = pstore.root(data_dir) / 'candles' / day
    pcs = prev_closes(day, data_dir)
    parts, tickers = [], 0
    for f in sorted(folder.glob('*_1m.csv.gz')):
        ticker = f.name[:-len('_1m.csv.gz')]
        try:
            df = pbars.read_cached(d, ticker, data_dir)
            if df is None or df.empty:
                continue
            rows = frame_rows(df, ticker, d, pcs.get(ticker), every)
        except Exception as error:             # noqa: BLE001 - one bad frame never stops the day
            log.warning("%s %s: %s", day, ticker, error)
            continue
        if rows:
            parts.append(rows)
            tickers += 1
    data = concat(parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp.npz')
    np.savez_compressed(tmp, version=_version(), **data)
    os.replace(tmp, path)
    return {'day': day, 'rows': int(data['X'].shape[0]), 'tickers': tickers, 'skipped': ''}


def load_days(days: list[str], data_dir=None) -> dict:
    """The corpus of the given days in one set of arrays, plus 'day' (str per row). Days without a file are left out."""
    parts, day_col = [], []
    for day in days:
        path = day_path(day, data_dir)
        if not path.exists():
            continue
        with np.load(path) as z:
            if list(z['version']) != list(_version()):
                log.warning("%s: corpus made with another vector version: run build --refresh", day)
                continue
            p = {k: z[k] for k in ('X', 'labels', 'rets', 'phase', 'minute', 'ext', 'ticker')}
        parts.append(p)
        day_col.append(np.asarray([day] * p['X'].shape[0]))
    out = concat(parts)
    out['day'] = np.concatenate(day_col) if day_col else np.zeros(0, dtype='<U10')
    return out


def corpus_days(first: str, last: str, data_dir=None) -> list[str]:
    folder = root(data_dir) / 'corpus'
    if not folder.is_dir():
        return []
    return sorted(p.name[:10] for p in folder.glob('????-??-??.npz') if first <= p.name[:10] <= last)
