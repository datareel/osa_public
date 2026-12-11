# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The walk-forward study: which patterns lead to +3 / 5 / 7% before -3 / 5 / 10% more often than any entry would.

Groups: pattern x timeframe x session phase (pre, regular, post and 'all'). Fit days: for each group with at
least min_fit labels, the pair (target, stop) with the best expectancy lift over the baseline (every Nth bar of
the same tickers, same timeframe, phase and side) is chosen; a group is a candidate when that lift is positive
and its win rate beats the baseline's by at least min_win_lift. Test days: the candidate's same pair, judged
on days it never saw: 'edge' when it has at least min_test labels and both its expectancy and its win rate
beat the test days' baseline; 'no_edge' when it has the labels and doesn't; 'too_few' otherwise.

Writes $OSA_DATA/patterns/edges.json (signal.py reads it) and a CSV + HTML table under
$OSA_DATA/var/osa_pattern_studies/study_<stamp>/ (proc/osa_patterns/ before 2026-11-02n). Nothing here changes a
trade setting.
"""

from __future__ import annotations

import datetime
import json
import os
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

from . import catalog, outcome, store
from ..config import default_data_dir

PHASES = ('pre', 'regular', 'post', 'daily')


def _pair_values(pair: str) -> tuple[float, float]:
    t, s = pair[1:].split('_s')
    return float(t), float(s)


def _frame(records: list[dict], baseline: bool) -> pd.DataFrame:
    rows = []
    for r in records:
        labels = r.get('labels') or {}
        if not labels:
            continue
        phase = r.get('phase') if baseline else (r.get('features') or {}).get('phase')
        base = {'day': r['day'], 'ticker': r['ticker'], 'tf': r['tf'], 'phase': phase or 'daily', 'time': r.get('time', ''),
                'direction': -1 if r.get('direction', 1) < 0 else 1, 'ret_end': r.get('ret_end_pct') or 0.0,
                'pattern': '_baseline' if baseline else r['pattern'], 't5_pstop': r.get('t5_pstop'),
                'universe': r.get('universe', '')}
        for pair in outcome.PAIRS:
            base[pair] = labels.get(pair, 0)
        rows.append(base)
    return pd.DataFrame(rows)


def known_filter(df: pd.DataFrame, reports: Path) -> pd.DataFrame:
    """Only rows at or after the ticker's first appearance on a list / gainers file that day (intraday) - what a
    trader watching the lists could have seen. Daily rows are kept (the day's close is after any list)."""
    if df.empty:
        return df
    from . import collect
    import datetime as _dt
    keep = np.ones(len(df), dtype=bool)
    seen_by_day = {d: collect.first_seen(reports, _dt.date.fromisoformat(d)) for d in df['day'].unique()}
    for k, (d, t, tf, tm) in enumerate(zip(df['day'], df['ticker'], df['tf'], df['time'])):
        if tf == '1d':
            continue
        first = seen_by_day[d].get(t)
        if first is None:                       # an --tickers extra: no list time known, kept
            continue
        try:
            at = pd.Timestamp(tm).tz_convert('America/New_York').tz_localize(None)
        except (ValueError, TypeError):
            continue
        keep[k] = at >= first
    return df[keep]


def load(first: str, last: str, data_dir=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    outs, base = [], []
    for d in store.days('outcomes', first, last, data_dir):
        outs += store.read(store.day_file('outcomes', d, data_dir))
    root = store.root(data_dir) / 'baseline'
    if root.is_dir():
        for p in sorted(root.glob('????-??-??.jsonl.gz')):
            if first <= p.name[:10] <= last:
                base += store.read(p)
    return _frame(outs, False), _frame(base, True)


def stats(df: pd.DataFrame, pair: str) -> dict:
    if df.empty:
        return {'n': 0}
    t, s = _pair_values(pair)
    lab = df[pair].to_numpy()
    ev = np.where(lab > 0, t, np.where(lab < 0, -s, df['ret_end'].to_numpy()))
    return {'n': int(len(df)), 'win': float((lab > 0).mean()), 'loss': float((lab < 0).mean()),
            'ev': float(ev.mean()), 'tickers': int(df['ticker'].nunique()), 'days': int(df['day'].nunique())}


def _groups(df: pd.DataFrame):
    if df.empty:
        return
    for (pattern, tf, direction), g in df.groupby(['pattern', 'tf', 'direction']):
        yield (pattern, tf, direction, 'all'), g
        for phase, gp in g.groupby('phase'):
            yield (pattern, tf, direction, phase), gp


def _base(base: pd.DataFrame, tf: str, direction: int, phase: str) -> pd.DataFrame:
    if base.empty:
        return base
    sel = (base['tf'] == tf) & (base['direction'] == direction)
    if phase != 'all':
        sel &= base['phase'] == phase
    return base[sel]


def run(fit: tuple[str, str], test: tuple[str, str], data_dir=None, min_fit: int = 30, min_test: int = 15,
        min_win_lift: float = 0.03, out_dir: Path | None = None, known_only: bool = True,
        reports: Path | None = None) -> dict:
    fit_df, fit_base = load(*fit, data_dir=data_dir)
    test_df, test_base = load(*test, data_dir=data_dir)
    if known_only:
        from ..config import Paths
        reports = reports or Paths(Path(data_dir or default_data_dir())).reports
        fit_df, fit_base, test_df, test_base = (known_filter(x, reports) for x in (fit_df, fit_base, test_df, test_base))
    test_groups = {k: g for k, g in _groups(test_df)}
    rows = []
    for key, g in _groups(fit_df):
        pattern, tf, direction, phase = key
        fb = _base(fit_base, tf, direction, phase)
        best = None
        for pair in outcome.PAIRS:
            st, bs = stats(g, pair), stats(fb, pair)
            if not bs.get('n'):
                continue
            lift = st['ev'] - bs['ev']
            if best is None or lift > best[1]:
                best = (pair, lift, st, bs)
        row = {'pattern': pattern, 'tf': tf, 'direction': int(direction), 'phase': phase, 'n_fit': int(len(g)),
               'family': catalog.BY_NAME[pattern].family if pattern in catalog.BY_NAME else ''}
        if best is None:
            row['verdict'] = 'no_baseline'
            rows.append(row)
            continue
        pair, lift, st, bs = best
        row.update(pair=pair, fit_win=st['win'], fit_ev=st['ev'], fit_base_win=bs['win'], fit_base_ev=bs['ev'],
                   fit_ev_lift=lift, fit_win_lift=st['win'] - bs['win'])
        pst = g['t5_pstop'].dropna()
        row['fit_t5_pstop_win'] = float((pst > 0).mean()) if len(pst) else None
        candidate = len(g) >= min_fit and lift > 0 and row['fit_win_lift'] >= min_win_lift
        tg = test_groups.get(key)
        if tg is not None and len(tg):
            ts, tb = stats(tg, pair), stats(_base(test_base, tf, direction, phase), pair)
            row.update(n_test=ts['n'], test_win=ts['win'], test_ev=ts['ev'], test_tickers=ts['tickers'],
                       test_base_win=tb.get('win'), test_base_ev=tb.get('ev'))
            if tb.get('n'):
                row['test_ev_lift'] = ts['ev'] - tb['ev']
                row['test_win_lift'] = ts['win'] - tb['win']
        else:
            row['n_test'] = 0
        if not candidate:
            row['verdict'] = 'not_selected' if len(g) >= min_fit else 'too_few_fit'
        elif row.get('n_test', 0) < min_test or 'test_ev_lift' not in row:
            row['verdict'] = 'too_few'
        elif row['test_ev_lift'] > 0 and row['test_win_lift'] > 0:
            row['verdict'] = 'edge'
            # entry: a long that made money on the test days; exit: a bearish pattern that beat the baseline
            # (price fell more often than after any bar) - a warning to tighten or sell, never a short here
            if direction > 0 and row['test_ev'] > 0:
                row['use'] = 'entry'
            elif direction < 0:
                row['use'] = 'exit'
        else:
            row['verdict'] = 'no_edge'
        rows.append(row)
    rows.sort(key=lambda r: ({'edge': 0, 'no_edge': 1, 'too_few': 2}.get(r.get('verdict'), 3),
                             -(r.get('test_ev_lift') or r.get('fit_ev_lift') or 0)))
    result = {'generated': datetime.datetime.now().isoformat(timespec='seconds'), 'fit': list(fit), 'test': list(test),
              'known_only': known_only,
              'min_fit': min_fit, 'min_test': min_test, 'min_win_lift': min_win_lift,
              'labels_fit': int(len(fit_df)), 'labels_test': int(len(test_df)),
              'baseline_fit': int(len(fit_base)), 'baseline_test': int(len(test_base)),
              'edges': [r for r in rows if r.get('verdict') == 'edge'], 'rows': rows}
    path = store.root(data_dir) / 'edges.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name('edges.json.tmp')
    tmp.write_text(json.dumps(result, indent=1, default=float))
    os.replace(tmp, path)
    allow = {'generated': result['generated'], 'fit': result['fit'], 'test': result['test'],
             'note': 'patterns with an out-of-sample edge; the trader acts only on these (empty = show only)',
             'known_only': known_only,
             'patterns': [{k: r.get(k) for k in ('pattern', 'tf', 'phase', 'direction', 'use', 'pair', 'n_fit', 'n_test',
                                                 'test_win', 'test_base_win', 'test_ev', 'test_base_ev',
                                                 'test_ev_lift', 'fit_t5_pstop_win')} for r in result['edges']
                          if r.get('use')]}
    tmp = path.with_name('edge_patterns.json.tmp')
    tmp.write_text(json.dumps(allow, indent=1, default=float))
    os.replace(tmp, path.with_name('edge_patterns.json'))
    if out_dir is None:
        from ..var_paths import tree        # var/osa_pattern_studies (proc/osa_patterns before 2026-11-02n)
        out_dir = tree('pattern_studies', Path(data_dir or default_data_dir())) / \
            f"study_{datetime.datetime.now():%Y%m%d_%H%M%S}"
    out_dir.mkdir(parents=True, exist_ok=True)
    table = pd.DataFrame(rows)
    table.to_csv(out_dir / 'pattern_study.csv', index=False, float_format='%.4f')
    (out_dir / 'pattern_study.html').write_text(_html(result, table))
    result['out_dir'] = str(out_dir)
    return result


def _html(result: dict, table: pd.DataFrame) -> str:
    cols = ['verdict', 'pattern', 'tf', 'phase', 'direction', 'pair', 'n_fit', 'fit_win', 'fit_base_win', 'fit_ev',
            'fit_base_ev', 'n_test', 'test_win', 'test_base_win', 'test_ev', 'test_base_ev', 'test_ev_lift',
            'fit_t5_pstop_win']
    show = table[[c for c in cols if c in table]].copy() if not table.empty else table
    for c in show.columns:
        if c.endswith('win') or c.endswith('win_lift'):
            show[c] = show[c].map(lambda x: '' if pd.isna(x) else f'{100 * x:.0f}%')
        elif c.endswith('ev') or c.endswith('lift'):
            show[c] = show[c].map(lambda x: '' if pd.isna(x) else f'{x:+.2f}%')
    head = (f"<h1>OSA pattern study</h1><p>Fit {result['fit'][0]} to {result['fit'][1]} ({result['labels_fit']} "
            f"labels), test {result['test'][0]} to {result['test'][1]} ({result['labels_test']} labels). "
            f"{len(result['edges'])} groups with an out-of-sample edge. Win = target before stop; EV = average % "
            f"per trade (target, -stop, or the end-of-day return); base = every 5th bar of the same tickers.</p>")
    return ('<!doctype html><meta charset="utf-8"><title>OSA pattern study</title><style>body{font:13px sans-serif;'
            'margin:16px}table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:2px 6px;text-align:right}'
            '</style>' + head + show.to_html(index=False, border=0))
