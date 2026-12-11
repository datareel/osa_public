# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The trader / planner interface (personal, 2026-11-02: "if insufficient technical data is the issue fall back to
the candle sticks"). Two calls, both read only and fast (one ticker's bars, no data fetch):

  pattern_signal(bars, tf, ...) -> dict      a score from the patterns on the last few bars
  candle_checks(bars, ...)      -> dict      VWAP / hold / RVOL / higher-lows checks from our own candles, for
                                             the technical checks that are 'na' (too few bars, missing fields)
  pattern_checks(ticker, day, at, bars=None) -> list   the go-live thread's interface: every pattern on the last
                                             bars with its verdict from edge_patterns.json (EDGE / NEUTRAL /
                                             UNTESTED); never raises, [] on any error

Both work from 3 bars up (a new sub-$1 runner with 16 bars gets an answer). Off by default: every answer says
'Pattern_Enabled': False unless OSA_PATTERN_SIGNAL=on AND patterns/edges.json holds at least one pattern with an
out-of-sample edge, and the score only counts patterns with that edge (basis 'edge'); with no edge the score is
the catalog direction of what fired (basis 'catalog'), for display only. The caller (the techcheck gate) must
ignore an answer whose Pattern_Enabled is False and should name the pattern in Tech_Reasons when it uses one.

  fields   Pattern_Signal  -1..+1 (bullish > 0)        Pattern_Basis   'edge' | 'catalog' | 'none'
           Pattern_Names   'hammer,vwap_reclaim'      Pattern_Edge    'hammer@1m/pre +0.8%' (the edges used)
           Pattern_Enabled bool                         Pattern_Bars    bars seen
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import book, catalog, detect, store
from .context import frame_context

_EDGES: dict = {'path': None, 'mtime': 0.0, 'map': {}, 'read': 0.0}


def enabled_by_env() -> bool:
    return os.environ.get('OSA_PATTERN_SIGNAL', 'off').strip().lower() in ('on', '1', 'yes', 'true')


def load_edges(path: Path | None = None) -> dict:
    """{(pattern, tf, direction, phase): row} of the study's 'edge' rows, re-read when the file changes."""
    path = Path(path) if path else store.root() / 'edges.json'
    now = time.time()
    if _EDGES['path'] == str(path) and now - _EDGES['read'] < 30:
        return _EDGES['map']
    try:
        mtime = path.stat().st_mtime
    except OSError:
        _EDGES.update(path=str(path), mtime=0.0, map={}, read=now)
        return {}
    if _EDGES['path'] != str(path) or mtime != _EDGES['mtime']:
        try:
            doc = json.loads(path.read_text())
            m = {(r['pattern'], r['tf'], int(r['direction']), r['phase']): r for r in doc.get('edges', [])}
        except (OSError, ValueError, KeyError):
            m = {}
        _EDGES.update(path=str(path), mtime=mtime, map=m)
    _EDGES['read'] = now
    return _EDGES['map']


def pattern_signal(bars: pd.DataFrame, tf: str = '1m', ticker: str = '', prev_close: float | None = None,
                   prev_high: float | None = None, prev_low: float | None = None, lookback: int = 3,
                   edges: dict | None = None) -> dict:
    out = {'Pattern_Signal': 0.0, 'Pattern_Basis': 'none', 'Pattern_Names': '', 'Pattern_Edge': '',
           'Pattern_Enabled': False, 'Pattern_Bars': 0 if bars is None else int(len(bars))}
    if bars is None or len(bars) < 3:
        return out
    day = bars.index[-1].date() if tf != '1d' else None
    recs = detect.detect_frame(bars, ticker or '?', tf, day, prev_close, prev_high, prev_low, only_day=tf != '1d',
                               emit_from_index=max(0, len(bars) - lookback))
    recs = detect.recent(recs, lookback, len(bars))
    if not recs:
        return out
    edges = load_edges() if edges is None else edges
    names, used, score_e, score_c = [], [], 0.0, 0.0
    for r in recs:
        names.append(r['pattern'])
        phase = r['features'].get('phase', 'all')
        row = edges.get((r['pattern'], tf, r['direction'] if r['direction'] else 1, phase)) or \
            edges.get((r['pattern'], tf, r['direction'] if r['direction'] else 1, 'all'))
        if row:
            lift = float(row.get('test_ev_lift') or 0)
            score_e += (r['direction'] or 1) * min(1.0, max(0.0, lift / 2)) * (0.5 + 0.5 * r['strength'])
            used.append(f"{r['pattern']}@{tf}/{row['phase']} {lift:+.1f}%")
        score_c += 0.25 * r['direction']
    out['Pattern_Names'] = ','.join(dict.fromkeys(names))
    if used:
        out.update(Pattern_Signal=round(float(np.clip(score_e, -1, 1)), 3), Pattern_Basis='edge',
                   Pattern_Edge='; '.join(used), Pattern_Enabled=enabled_by_env())
    else:
        out.update(Pattern_Signal=round(float(np.clip(score_c, -1, 1)), 3), Pattern_Basis='catalog')
    return out


def candle_checks(bars: pd.DataFrame, rvol_min: float = 2.0) -> dict:
    """'pass' / 'fail' / 'na' for vwap (last close over the session VWAP), hold (the last close over the lowest low
    of the last 5 bars' first half: no breakdown), rvol (last bar volume >= rvol_min x the bars before), higher_lows
    (the last three swing lows of 3-bar windows rising), from the bars alone; plus the reasons."""
    res = {'vwap': 'na', 'hold': 'na', 'rvol': 'na', 'higher_lows': 'na', 'reasons': []}
    if bars is None or len(bars) < 3:
        return res
    df = bars[['Open', 'High', 'Low', 'Close', 'Volume']].astype(float)
    ctx = frame_context(df, True, None)
    c = df['Close'].to_numpy()
    vw = ctx['VWAP'].iat[-1]
    if np.isfinite(vw):
        res['vwap'] = 'pass' if c[-1] > vw else 'fail'
        res['reasons'].append(f"candles: close {c[-1]:.4g} {'>' if c[-1] > vw else '<='} VWAP {vw:.4g}")
    k = min(5, len(df))
    first_low = df['Low'].iloc[-k:-k // 2 or None].min() if k >= 4 else df['Low'].iloc[0]
    res['hold'] = 'pass' if c[-1] > first_low else 'fail'
    v = df['Volume'].to_numpy()
    if len(v) >= 4 and np.nanmean(v[:-1]) > 0:
        rv = v[-1] / np.nanmean(v[-21:-1])
        res['rvol'] = 'pass' if rv >= rvol_min else 'fail'
        res['reasons'].append(f"candles: last bar RVOL {rv:.1f}x")
    lows = df['Low'].to_numpy()
    if len(lows) >= 9:
        w = [lows[i:i + 3].min() for i in range(len(lows) - 9, len(lows), 3)]
        res['higher_lows'] = 'pass' if w[0] < w[1] < w[2] else 'fail'
    elif len(lows) >= 3:
        res['higher_lows'] = 'pass' if lows[-3] < lows[-2] < lows[-1] else 'fail'
    return res


def _verdicts(root: Path | None = None) -> tuple[dict, set]:
    """({(pattern, tf, direction, phase): 'EDGE'}, the tested (pattern, tf, direction, phase) groups)."""
    root = Path(root) if root else store.root()
    edge, tested = {}, set()
    try:
        for r in json.loads((root / 'edge_patterns.json').read_text()).get('patterns', []):
            edge[(r['pattern'], r['tf'], int(r['direction']), r['phase'])] = r
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        for r in json.loads((root / 'edges.json').read_text()).get('rows', []):
            if r.get('verdict') in ('edge', 'no_edge'):
                tested.add((r['pattern'], r['tf'], int(r['direction']), r['phase']))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return edge, tested


def pattern_checks(ticker: str, day, at=None, bars: pd.DataFrame | None = None, tfs=('1m', '5m'),
                   lookback: int = 3, prev_close: float | None = None, prev_high: float | None = None,
                   prev_low: float | None = None, root: Path | None = None) -> list[dict]:
    """The patterns on the last `lookback` bars at time `at` (ET; None = the last bar), one dict each:
    {name, tf, direction 'long'|'short'|'neutral', score -1..1 (EDGE: from the tested lift; otherwise the catalog
    direction at half weight x strength, 0 for neutral patterns), level, price, time, phase,
    verdict 'EDGE'|'NEUTRAL'|'UNTESTED', edge (the allowlist row or None),
    the book levels (book.levels): entry, entry_rule, stop, stop_rule, target, target_rule, reward_risk,
    book_ref (internal only; '' = the books don't cover it), rule_source, exit_trigger (bearish patterns: sell an
    open long under it), rule_set ('book', 'general' = a GENERAL row, only with OSA_PATTERN_GENERAL_RULES=on, or
    None); and the detector's own levels pattern_stop / pattern_target (were stop / target).
    bars: 1 minute bars of the day (overnight / earlier allowed); without them our cached candles for the day are
    read (fetched from Alpaca only when not cached). Pure when bars are given. Never raises: [] on any error."""
    try:
        import datetime as _dt
        if isinstance(day, str):
            day = _dt.date.fromisoformat(day)
        if bars is None:
            from . import bars as B
            bars = B.minute_bars([ticker], day).get(ticker)
        if bars is None or len(bars) < 3:
            return []
        df = bars
        if at is not None:
            if isinstance(at, str):
                hh, mm = (int(x) for x in at.split(':')[:2])
                at = pd.Timestamp(_dt.datetime.combine(day, _dt.time(hh, mm)), tz='America/New_York')
            at = pd.Timestamp(at)
            if at.tzinfo is None:
                at = at.tz_localize('America/New_York')
            df = df[df.index <= at]
        if len(df) < 3:
            return []
        edge, tested = _verdicts(root)
        out = []
        for tf in tfs:
            frame = df
            if tf != '1m':
                from . import bars as B
                frame = B.resample(df, int(tf[:-1]))
                if at is not None:            # drop the 5 minute bar still forming at `at`
                    frame = frame[frame.index + pd.Timedelta(minutes=int(tf[:-1])) <= at + pd.Timedelta(minutes=1)]
            if frame is None or len(frame) < 3:
                continue
            recs = detect.detect_frame(frame, ticker, tf, day, prev_close, prev_high, prev_low)
            fh, fl = frame['High'].to_numpy(float), frame['Low'].to_numpy(float)
            for r in detect.recent(recs, lookback, len(frame)):
                d = r['direction']
                phase = r['features'].get('phase', 'all')
                key_dir = d if d else 1
                row = edge.get((r['pattern'], tf, key_dir, phase)) or edge.get((r['pattern'], tf, key_dir, 'all'))
                if row:
                    verdict = 'EDGE'
                    lift = float(row.get('test_ev_lift') or 0)
                    score = (1 if key_dir > 0 else -1) * min(1.0, max(0.0, lift / 2)) * (0.5 + 0.5 * r['strength'])
                else:
                    verdict = 'NEUTRAL' if ((r['pattern'], tf, key_dir, phase) in tested or
                                            (r['pattern'], tf, key_dir, 'all') in tested) else 'UNTESTED'
                    # no edge: the catalog direction at half weight, so pattern_mode=all can act on it (paper)
                    score = 0.5 * d * (0.5 + 0.5 * r['strength'])
                pat = catalog.BY_NAME.get(r['pattern'])
                lv = book.levels({**r, 'pattern_stop': r.get('stop'), 'pattern_target': r.get('target'),
                                  'pattern_bars': pat.bars if pat else 1}, fh, fl, int(r['bar']))
                out.append({'name': r['pattern'], 'tf': tf,
                            'direction': 'long' if d > 0 else ('short' if d < 0 else 'neutral'),
                            'score': round(float(score), 3), 'level': r.get('level'), 'price': r.get('price'),
                            'time': r['time'], 'phase': phase, 'strength': r['strength'], 'verdict': verdict,
                            'use': (row or {}).get('use'), 'edge': row or None,
                            'pattern_stop': r.get('stop'), 'pattern_target': r.get('target'), **lv})
        return out
    except Exception:          # noqa: BLE001 - the trader must never fail on a pattern
        return []
