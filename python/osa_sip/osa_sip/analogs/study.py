# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The walk-forward analog study: do the past setups most like this one say how this one ends, better than the
base rate and better than context numbers alone?

For every test day, a sample of that day's corpus rows (the queries) is searched against every corpus row of
EARLIER days in the same session phase (search.Index, exact). The neighbors' average result under a target /
stop pair is the prediction; the query's own label is the truth. Variants, all on the same queries:

  full       the whole vector (shape + volume + path + context)
  context    only the context block (what a plain feature model would see), to show what the chart shape adds
  random     k random earlier rows of the same phase (a control: any lift here would be a bug)

Measures, per variant and per phase: the rank correlation of predicted and realized expectancy, the AUC of the
predicted win rate for wins against losses, the realized expectancy and win rate by predicted quintile, the
spread between the top and bottom quintile, and for extended setups (VWAP distance >= ext_atr ATRs, the trader's
runner-chasing case) how well the predicted fade rate separates the ones that faded (3% stop before 3% target).

Writes $OSA_DATA/var/osa_analogs/study_<stamp>/: summary.json, quintiles.csv, report.md, and predictions.csv.gz
(every query with its predictions) so any cut can be redone. Nothing here changes a setting or a trade.
"""

from __future__ import annotations

import datetime
import json
import logging
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import corpus, search, vector

log = logging.getLogger(__name__)

VARIANTS = ('full', 'context', 'random')


def _rank_auc(score: np.ndarray, positive: np.ndarray) -> float:
    """AUC of score for positive (True) against negative (False) rows, ties counted half; nan without both."""
    ok = np.isfinite(score)
    score, positive = score[ok], positive[ok]
    npos, nneg = int(positive.sum()), int((~positive).sum())
    if not npos or not nneg:
        return float('nan')
    ranks = pd.Series(score).rank(method='average').to_numpy()
    return float((ranks[positive].sum() - npos * (npos + 1) / 2) / (npos * nneg))


def _spearman(a: np.ndarray, b: np.ndarray) -> float:
    ok = np.isfinite(a) & np.isfinite(b)
    if ok.sum() < 10:
        return float('nan')
    return float(pd.Series(a[ok]).rank().corr(pd.Series(b[ok]).rank()))


def _mask(spec_blocks: list[str]) -> np.ndarray:
    sl = vector.block_slices()
    m = np.zeros(vector.width(), dtype=np.float32)
    for b in spec_blocks:
        m[sl[b]] = 1.0
    return m


def run(fit_from: str, test_from: str, to: str, data_dir=None, k: int = 50, pair: str = 't5_s3',
        per_day: int = 2000, ext_atr: float = 3.0, seed: int = 7, min_history: int = 5000,
        out_dir: Path | None = None, variants=VARIANTS) -> dict:
    days = corpus.corpus_days(fit_from, to, data_dir)
    test_days = [d for d in days if d >= test_from]
    if not test_days:
        raise SystemExit(f"no corpus days from {test_from} to {to} (run build first)")
    data = corpus.load_days(days, data_dir)
    if not len(data['X']):
        raise SystemExit("the corpus is empty")
    rng = np.random.default_rng(seed)
    q_rows = []
    for d in test_days:
        rows = np.flatnonzero(data['day'] == d)
        if len(rows) > per_day:
            rows = np.sort(rng.choice(rows, per_day, replace=False))
        if (data['day'] < d).sum() >= min_history:
            q_rows.append(rows)
    if not q_rows:
        raise SystemExit(f"no test day has {min_history} earlier corpus rows")
    q = np.concatenate(q_rows)
    truth_ev = search.pair_ev(data['labels'][q], data['rets'][q], pair)
    truth_lab = data['labels'][q, search.PAIR_INDEX[pair]]
    truth_fade = data['labels'][q, search.PAIR_INDEX['t3_s3']] < 0
    preds = pd.DataFrame({'day': data['day'][q], 'ticker': data['ticker'][q], 'minute': data['minute'][q],
                          'phase': [vector.PHASES[p] if 0 <= p < 3 else '?' for p in data['phase'][q]],
                          'vwap_atr': data['ext'][q, 0], 'lod_atr': data['ext'][q, 1], 'day_chg': data['ext'][q, 2],
                          'ev': truth_ev, 'label': truth_lab, 'faded': truth_fade})
    timings = {}
    for variant in variants:
        t0 = time.time()
        if variant == 'random':
            idx = np.full((len(q), k), -1, dtype=np.int64)
            keys = pd.Series(list(zip(data['day'][q], data['phase'][q])))
            for (d, ph), js in keys.groupby(keys).groups.items():
                pool = np.flatnonzero((data['day'] < d) & (data['phase'] == ph))
                if not len(pool):
                    continue
                for j in js:
                    idx[j, :min(k, len(pool))] = rng.choice(pool, min(k, len(pool)), replace=False)
        else:
            m = _mask(['context']) if variant == 'context' else np.ones(vector.width(), dtype=np.float32)
            hist = dict(data)
            hist['X'] = data['X'] * m
            index = search.Index(hist)
            idx, _ = index.query(hist['X'][q], k, phase=data['phase'][q], before_day=data['day'][q],
                                 exclude_ticker=data['ticker'][q])
        s = search.summarize(data, idx, pair)
        for key in ('n', 'win', 'loss', 'fade', 'ev', 'ret_15', 'mae'):
            preds[f'{variant}_{key}'] = s[key]
        timings[variant] = round(time.time() - t0, 2)
        log.info("analogs study: %s done in %.1f s (%d queries)", variant, timings[variant], len(q))

    summary = {'made': datetime.datetime.now().isoformat(timespec='seconds'), 'fit_from': fit_from,
               'test_from': test_from, 'to': to, 'test_days': sorted(set(preds['day'])), 'k': k, 'pair': pair,
               'queries': int(len(q)), 'history_rows': int(len(data['X'])), 'vector_version': vector.VERSION,
               'vector_spec': vector.SPEC, 'seconds': timings, 'ext_atr': ext_atr, 'results': {}}
    qrows = []
    for phase in vector.PHASES:
        part = preds[preds['phase'] == phase]
        if len(part) < 50:
            continue
        decided = part['label'] != 0
        res = {'queries': int(len(part)), 'base_ev': round(float(part['ev'].mean()), 4),
               'base_win': round(float((part['label'] > 0).mean()), 4),
               'base_fade': round(float(part['faded'].mean()), 4)}
        for variant in variants:
            pe = part[f'{variant}_ev'].to_numpy(float)
            pw = part[f'{variant}_win'].to_numpy(float)
            pf = part[f'{variant}_fade'].to_numpy(float)
            r = {'spearman_ev': round(_spearman(pe, part['ev'].to_numpy(float)), 4),
                 'auc_win': round(_rank_auc(pw[decided.to_numpy()], (part['label'][decided] > 0).to_numpy()), 4),
                 'auc_fade': round(_rank_auc(pf, part['faded'].to_numpy()), 4)}
            ok = np.isfinite(pe)
            if ok.sum() >= 50:
                bins = pd.qcut(pd.Series(pe[ok]).rank(method='first'), 5, labels=False)
                sub = part[ok].assign(q=bins.to_numpy())
                g = sub.groupby('q').agg(n=('ev', 'size'), ev=('ev', 'mean'), win=('label', lambda x: (x > 0).mean()),
                                         faded=('faded', 'mean'), pred_ev=(f'{variant}_ev', 'mean'))
                for qn, row in g.iterrows():
                    qrows.append({'phase': phase, 'variant': variant, 'quintile': int(qn) + 1, 'n': int(row['n']),
                                  'pred_ev': round(float(row['pred_ev']), 4), 'ev': round(float(row['ev']), 4),
                                  'win': round(float(row['win']), 4), 'faded': round(float(row['faded']), 4)})
                r['top_minus_bottom_ev'] = round(float(g['ev'].iloc[-1] - g['ev'].iloc[0]), 4)
                r['top_ev'] = round(float(g['ev'].iloc[-1]), 4)
            ext = part['vwap_atr'] >= ext_atr
            if ext.sum() >= 50:
                epf = pf[ext.to_numpy()]
                ef = part['faded'][ext].to_numpy()
                r['ext_queries'] = int(ext.sum())
                r['ext_base_fade'] = round(float(ef.mean()), 4)
                r['ext_auc_fade'] = round(_rank_auc(epf, ef), 4)
                hi = epf >= np.nanmedian(epf)
                r['ext_fade_when_pred_high'] = round(float(ef[hi].mean()), 4) if hi.any() else None
                r['ext_fade_when_pred_low'] = round(float(ef[~hi].mean()), 4) if (~hi).any() else None
            res[variant] = r
        summary['results'][phase] = res
    summary['results'] = {'all': _pooled(summary['results'], variants), **summary['results']}

    out = out_dir or corpus.root(data_dir) / f"study_{datetime.datetime.now():%Y%m%d_%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)
    (out / 'summary.json').write_text(json.dumps(summary, indent=1, default=str) + '\n')
    pd.DataFrame(qrows).to_csv(out / 'quintiles.csv', index=False)
    preds.to_csv(out / 'predictions.csv.gz', index=False, compression='gzip')
    (out / 'report.md').write_text(report(summary, pd.DataFrame(qrows)))
    summary['out'] = str(out)
    return summary


def _pooled(by_phase: dict, variants) -> dict:
    """'all': the query-weighted mean of the per-phase numbers. Pooling the queries themselves would reward a
    predictor for knowing the phase's base rate (pre-market and after-hours bars end very differently), which
    even the random control does."""
    if not by_phase:
        return {'queries': 0}
    w = {p: r['queries'] for p, r in by_phase.items()}
    tot = sum(w.values())

    def avg(get):
        vals = [(get(r), w[p]) for p, r in by_phase.items()]
        vals = [(v, n) for v, n in vals if isinstance(v, (int, float)) and np.isfinite(v)]
        n = sum(n for _, n in vals)
        return round(sum(v * n for v, n in vals) / n, 4) if n else None

    out = {'queries': tot, 'pooled': 'query-weighted mean of the phases'}
    for k in ('base_ev', 'base_win', 'base_fade'):
        out[k] = avg(lambda r, k=k: r.get(k))
    for v in variants:
        keys = set()
        for r in by_phase.values():
            keys |= set((r.get(v) or {}).keys())
        out[v] = {k: avg(lambda r, k=k: (r.get(v) or {}).get(k)) for k in sorted(keys) if k != 'ext_queries'}
    return out


def report(summary: dict, quint: pd.DataFrame) -> str:
    L = [f"# Setup analogs study {summary['made']}", '',
         f"Fit history from {summary['fit_from']}, test days {', '.join(summary['test_days'])}; "
         f"{summary['queries']} queries against {summary['history_rows']} corpus rows (earlier days only), "
         f"k = {summary['k']}, pair {summary['pair']}, vector v{summary['vector_version']}.", '',
         'Read it this way: auc 0.5 = no better than a coin, spearman 0 = no ordering; "random" is the control and '
         'should show neither. "context" is what plain features give; the gap from "context" to "full" is what the '
         'chart shape adds.', '']
    for phase, res in summary['results'].items():
        L += [f"## {phase} ({res['queries']} queries; base ev {res.get('base_ev')}%, win {res.get('base_win')}, "
              f"fade {res.get('base_fade')})", '',
              '| variant | spearman ev | auc win | auc fade | top-bottom ev | top ev | ext auc fade | ext fade hi / lo |',
              '|---|---|---|---|---|---|---|---|']
        for v in VARIANTS:
            r = res.get(v)
            if not r:
                continue
            L.append(f"| {v} | {r.get('spearman_ev')} | {r.get('auc_win')} | {r.get('auc_fade')} | "
                     f"{r.get('top_minus_bottom_ev', '')} | {r.get('top_ev', '')} | {r.get('ext_auc_fade', '')} | "
                     f"{r.get('ext_fade_when_pred_high', '')} / {r.get('ext_fade_when_pred_low', '')} |")
        L.append('')
    if not quint.empty:
        L += ['## Quintiles (full vector, regular session)', '', '| quintile | n | predicted ev | realized ev | win | faded |',
              '|---|---|---|---|---|---|']
        for _, r in quint[(quint['phase'] == 'regular') & (quint['variant'] == 'full')].iterrows():
            L.append(f"| {r['quintile']} | {r['n']} | {r['pred_ev']} | {r['ev']} | {r['win']} | {r['faded']} |")
        L.append('')
    return '\n'.join(L) + '\n'
