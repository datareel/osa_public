# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA setup analogs (prototype, design rule 2026-11-10: setup analogs are the first vector search use; "start the python
prototype"). "The past setups most like this one, and how they ended": a setup vector per 1 minute bar from our
own candles (vector.py), a corpus of past bars with their outcomes (corpus.py), an exact nearest neighbor search
(search.py), and a walk-forward study that says whether it predicts anything (study.py). docs/automation/
osa_analogs.md.

Python is the development version: the production search will be the DataReel 7.4 / 6.4 vector index (C++), and
this code is the reference its answers are checked against. Nothing here is called by a trade path; analogs_for()
is the interface; the trader's shadow (shadow_fields, OSA_ANALOGS_SHADOW=on) logs it on every entry line.
"""

from __future__ import annotations

import datetime

from . import corpus, search, vector

_CACHE: dict = {}


def history(first: str, last: str, data_dir=None, max_rows: int = 0) -> search.Index:
    """The corpus of first..last as a search index, cached until the set of days or a file changes. max_rows > 0
    keeps an even sample of that many rows (a fixed seed), so a long-running process holds a bounded index
    (300,000 rows is about 100 MB)."""
    import numpy as np
    days = corpus.corpus_days(first, last, data_dir)
    stamp = tuple((d, corpus.day_path(d, data_dir).stat().st_mtime) for d in days)
    key = (str(data_dir), first, last, max_rows)
    hit = _CACHE.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    data = corpus.load_days(days, data_dir)
    n = len(data['X'])
    if max_rows and n > max_rows:
        keep = np.sort(np.random.default_rng(11).choice(n, max_rows, replace=False))
        data = {k: v[keep] for k, v in data.items()}
    _CACHE.clear()                             # one index per process
    index = search.Index(data)
    _CACHE[key] = (stamp, index)
    return index


def analogs_for(df, i: int, day: datetime.date, ticker: str = '', prev_close=None, k: int = 50,
                lookback_days: int = 60, pair: str = 't5_s3', data_dir=None, index: search.Index | None = None) -> dict:
    """The analog summary for bar i of a 1 minute frame: neighbors from corpus days before `day` in the same
    session phase (never the same ticker). {} when bar i has no vector or there is no history."""
    fv = vector.FrameVectors(df, prev_close)
    v = fv.at(i)
    if v is None:
        return {}
    ph = fv.phase(i)
    if ph not in vector.PHASE_CODE:
        return {}
    first = (day - datetime.timedelta(days=lookback_days)).isoformat()
    last = (day - datetime.timedelta(days=1)).isoformat()
    index = index or history(first, last, data_dir)
    if not len(index):
        return {}
    idx, dist = index.query(v[None, :], k, phase=vector.PHASE_CODE[ph], before_day=day.isoformat(),
                            exclude_ticker=ticker or None)
    s = search.summarize(index.h, idx, pair)
    n = int(s['n'][0])
    if not n:
        return {}
    return {'Analog_N': n, 'Analog_Pair': pair, 'Analog_Win': round(float(s['win'][0]), 3),
            'Analog_Loss': round(float(s['loss'][0]), 3), 'Analog_Fade': round(float(s['fade'][0]), 3),
            'Analog_EV': round(float(s['ev'][0]), 3), 'Analog_Ret15': round(float(s['ret_15'][0]), 3),
            'Analog_MAE': round(float(s['mae'][0]), 3), 'Analog_Phase': ph,
            'Analog_Dist': round(float(dist[0][idx[0] >= 0].mean()), 4)}


SHADOW_KEYS = ('analog_n', 'analog_win', 'analog_fade', 'analog_ev', 'analog_mae', 'analog_dist')


def shadow_enabled(env=None) -> bool:
    import os
    env = os.environ if env is None else env
    return env.get('OSA_ANALOGS_SHADOW', 'off').strip().lower() in ('on', '1', 'yes', 'true')


def shadow_fields(df, day: datetime.date, ticker: str, prev_close=None, data_dir=None, k: int = 50,
                  lookback_days: int = 20, max_rows: int = 300000) -> dict:
    """The trader's analog shadow fields for an entry at the last closed bar of today's 1 minute frame df:
    {'analog_n', 'analog_win', 'analog_fade', 'analog_ev', 'analog_mae', 'analog_dist'} (None values when there
    is no answer). Shadow only: it never refuses or sizes anything. Never raises."""
    out = dict.fromkeys(SHADOW_KEYS)
    try:
        if df is None or len(df) == 0:
            return out
        first = (day - datetime.timedelta(days=lookback_days)).isoformat()
        last = (day - datetime.timedelta(days=1)).isoformat()
        index = history(first, last, data_dir, max_rows)
        a = analogs_for(df, len(df) - 1, day, ticker, prev_close, k=k, index=index)
        if a:
            out.update({'analog_n': a['Analog_N'], 'analog_win': a['Analog_Win'], 'analog_fade': a['Analog_Fade'],
                        'analog_ev': a['Analog_EV'], 'analog_mae': a['Analog_MAE'], 'analog_dist': a['Analog_Dist']})
    except Exception:                          # noqa: BLE001 - a shadow never stops an entry
        pass
    return out
