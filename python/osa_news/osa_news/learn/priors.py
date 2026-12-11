# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Closed-market priors (weekends, holidays, overnight 20:00-4:00): for every closed-market primary-subject item the job
recorded (closed_item records: the next session's pre-market outcome), smoothed P(run) and P(dump) per catalyst,
rating, price, float, short float, market cap, source, story count, publication slot and the move already made; the
run-probability score built from them, and its walk-forward backtest (each night scored only from the nights
before it).

  ran     pre-market high >= +20 % over the prior close with >= $1M traded (or a pre-market runner label)
  dumped  pre-market low or the open <= -15 % (or a pre-market dump label)

P is Beta smoothed: (k + base * W) / (n + W), W = PRIOR_WEIGHT items at the overall base rate.
Score: logit(P) = logit(base) + SHRINK * sum over the dimensions of (logit(P_cell) - logit(base)).
Writes <out>/priors/priors.json, <out>/priors/closed_market.jsonl (a copy of the records) and backtest.json.
"""

from __future__ import annotations

import datetime
import json
import math
import os

from .phrases import wilson
from .trends import load

PRIOR_WEIGHT = 20.0
SHRINK = 0.5
SCORE_DIMS = ('rule', 'price_bucket', 'float', 'short', 'mcap', 'pub_slot', 'prior_move', 'n_stories', 'flags')


def _b(v, edges, labels):
    if v is None:
        return 'unknown'
    for e, lab in zip(edges, labels):
        if v < e:
            return lab
    return labels[-1]


def dims(r: dict) -> dict:
    fl = r.get('float_shares')
    flags = [k for k in ('all_cash', 'offering', 'reverse_split', 'opinion', 'quote_page') if r.get(k)]
    return {'rule': r.get('rule') or '?', 'rating': r.get('rating') or '?',
            'conf_cal': _b(r.get('conf_cal'), (0.4, 0.5, 0.6, 0.7), ('<0.4', '0.4-0.5', '0.5-0.6', '0.6-0.7', '>=0.7')),
            'price_bucket': r.get('price_bucket') or 'unknown',
            'float': _b(fl / 1e6 if fl else None, (5, 20, 100), ('<5M', '5-20M', '20-100M', '>=100M')),
            'short': _b(r.get('short_float'), (0.05, 0.15), ('<5%', '5-15%', '>=15%')),
            'mcap': _b((r.get('market_cap') or 0) / 1e6 if r.get('market_cap') else None, (50, 300, 2000),
                       ('<50M', '50-300M', '300M-2B', '>=2B')),
            'source': r.get('source') or '?',
            'n_sources': _b(r.get('n_sources'), (2, 3), ('1', '2', '3+')),
            'n_stories': _b(r.get('n_stories'), (2, 4), ('1', '2-3', '4+')),
            'pub_slot': r.get('pub_slot') or '?',
            'prior_move': _b(r.get('prior_move_pct'), (-5, 5), ('<=-5%', '-5..5%', '>=5%')),
            'flags': '+'.join(flags) or 'none'}


def beta(k, n, base, w=PRIOR_WEIGHT):
    return (k + base * w) / (n + w)


def table(rows: list, target: str, base: float) -> dict:
    out = {}
    for r in rows:
        for d, v in dims(r).items():
            c = out.setdefault(d, {}).setdefault(v, [0, 0])
            c[0] += 1
            c[1] += r[target]
    return {d: {v: {'n': n, 'k': k, 'p': round(beta(k, n, base), 4), 'raw': round(k / n, 4), 'ci': wilson(k, n),
                    'lift': round(beta(k, n, base) / base, 2) if base else None}
                for v, (n, k) in sorted(cells.items(), key=lambda x: -x[1][0])}
            for d, cells in out.items()}


def _logit(p):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def score(r: dict, tab: dict, base: float, dims_used=SCORE_DIMS) -> float:
    z = _logit(base)
    dv = dims(r)
    for d in dims_used:
        cell = tab.get(d, {}).get(dv[d])
        if cell:
            z += SHRINK * (_logit(cell['p']) - _logit(base))
    return 1 / (1 + math.exp(-z))


def per_symbol(rows: list) -> list:
    """One row per (night, symbol): the item with the highest score kept, ran / dumped = any."""
    by = {}
    for r in rows:
        k = (r['day'], r['symbol'])
        if k not in by or r['_score'] > by[k]['_score']:
            keep = dict(r)
            if k in by:
                keep['ran'] = max(keep['ran'], by[k]['ran'])
            by[k] = keep
        else:
            by[k]['ran'] = max(by[k]['ran'], r['ran'])
    return list(by.values())


RATING_RANK = {'explode': 3, 'up_lot': 2, 'up_little': 1, 'down_little': 0, 'down_lot': -1, 'dumped': -2}


def backtest(rows: list, min_train: int = 300, tops=(3, 5, 10)) -> dict:
    """Walk forward over the nights (the next-session days): train on the nights before, score this one."""
    nights = sorted({r['day'] for r in rows})
    res = {f'top{n}': {'score': [0, 0], 'rating': [0, 0], 'random_rate': [0, 0]} for n in tops}
    used = []
    for d in nights:
        train = [r for r in rows if r['day'] < d and r.get('traded_pre')]
        test = [r for r in rows if r['day'] == d and r.get('traded_pre')]
        if len(train) < min_train or not test:
            continue
        base = max(sum(r['ran'] for r in train) / len(train), 1e-3)
        tab = table(train, 'ran', base)
        for r in test:
            r['_score'] = score(r, tab, base)
        sym = per_symbol(test)
        used.append({'night': d, 'symbols': len(sym), 'ran': sum(r['ran'] for r in sym)})
        for n in tops:
            top_s = sorted(sym, key=lambda r: -r['_score'])[:n]
            top_r = sorted(sym, key=lambda r: (-RATING_RANK.get(r.get('rating'), 0), -(r.get('conf_cal') or r.get('conf') or 0)))[:n]
            res[f'top{n}']['score'][0] += sum(r['ran'] for r in top_s)
            res[f'top{n}']['score'][1] += len(top_s)
            res[f'top{n}']['rating'][0] += sum(r['ran'] for r in top_r)
            res[f'top{n}']['rating'][1] += len(top_r)
            res[f'top{n}']['random_rate'][0] += sum(r['ran'] for r in sym) * len(top_s) / len(sym)
            res[f'top{n}']['random_rate'][1] += len(top_s)
    for v in res.values():
        for k, (a, b) in list(v.items()):
            v[k] = {'hits': round(a, 1), 'picks': b, 'precision': round(a / b, 3) if b else None}
    allsym = sum(u['symbols'] for u in used)
    allran = sum(u['ran'] for u in used)
    return {'nights': used, 'results': res, 'symbols': allsym, 'ran': allran,
            'recall_note': 'precision of the top-N symbols per night; random_rate = the night base rate x N'}


def build(out: str, data: str | None = None, write: bool = True) -> dict:
    rows = [r for r in load(out, types=('closed_item',))]
    if not rows:
        return {}
    known = [r for r in rows if r.get('traded_pre')]
    base_run = sum(r['ran'] for r in known) / max(len(known), 1)
    base_dump = sum(r['dumped'] for r in known) / max(len(known), 1)
    base_moved = sum(r['moved'] for r in known) / max(len(known), 1)
    doc = {'updated': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
           'items': len(rows), 'with_premarket_trading': len(known),
           'nights': len({r['day'] for r in known}), 'base': {'ran': round(base_run, 4), 'dumped': round(base_dump, 4),
                                                              'moved': round(base_moved, 4)},
           'prior_weight': PRIOR_WEIGHT, 'shrink': SHRINK,
           'ran': table(known, 'ran', base_run or 1e-3), 'dumped': table(known, 'dumped', base_dump or 1e-3),
           'moved': table(known, 'moved', base_moved or 1e-3)}
    for r in known:
        r['_score'] = 0
    doc['backtest'] = backtest(known)
    if write:
        d = os.path.join(out, 'priors')
        os.makedirs(d, exist_ok=True)
        for name, obj in (('priors.json', doc),):
            tmp = os.path.join(d, f'{name}.{os.getpid()}.tmp')
            with open(tmp, 'w', encoding='utf-8') as handle:
                json.dump(obj, handle, indent=1, sort_keys=True)
            os.replace(tmp, os.path.join(d, name))
        with open(os.path.join(d, 'closed_market.jsonl'), 'w', encoding='utf-8') as handle:
            for r in rows:
                handle.write(json.dumps({k: v for k, v in r.items() if not k.startswith('_')}, sort_keys=True) + '\n')
    return doc


def rank_queue(out: str, items: list) -> list:
    """Scores queued closed-market items (closed_item-like dicts without outcomes) with the current priors."""
    rows = [r for r in load(out, types=('closed_item',)) if r.get('traded_pre')]
    if not rows:
        return []
    base = max(sum(r['ran'] for r in rows) / len(rows), 1e-3)
    tab = table(rows, 'ran', base)
    for it in items:
        it['p_run'] = round(score(it, tab, base), 4)
    return sorted(items, key=lambda r: -r['p_run'])


def _priors_doc(out: str) -> dict | None:
    path = os.path.join(out, 'priors', 'priors.json')
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    hit = _CACHE.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        with open(path, encoding='utf-8') as handle:
            doc = json.load(handle)
    except (OSError, ValueError):
        return None
    _CACHE[path] = (mtime, doc)
    return doc


_CACHE: dict = {}


def score_entry(entry: dict, data=None):
    """
    P(run) for one hot-list / queued entry (hot.run_probability): scored with the priors the learning job last
    wrote (<out>/priors/priors.json, out = $OSA_LEARN_OUT else <data>/learn). None until a learning run has written
    them. The entry is mapped onto the closed_item dimensions it has (rule, rating, price, publication slot, the
    move so far, float / short / market cap when the entry carries them); a dimension it lacks adds nothing.
    """
    from .job import out_dir
    from .calendar import price_bucket
    doc = _priors_doc(out_dir(None, data))
    if not doc or not doc.get('ran'):
        return None
    base = float((doc.get('base') or {}).get('ran') or 0) or 1e-3
    price = entry.get('price') or entry.get('prev_close') or entry.get('last')
    slot = entry.get('pub_slot')
    if not slot and entry.get('published'):
        try:
            t = datetime.datetime.fromisoformat(str(entry['published']).replace('Z', '+00:00'))
            from zoneinfo import ZoneInfo
            et = t.astimezone(ZoneInfo('America/New_York'))
            slot = ('weekend/holiday' if et.weekday() >= 5 else 'evening' if et.hour >= 20 else
                    'overnight' if et.hour < 4 else None)
        except (TypeError, ValueError):
            slot = None
    r = {'rule': entry.get('rule') or entry.get('rating_rule'), 'rating': entry.get('rating'),
         'price_bucket': entry.get('price_bucket') or (price_bucket(float(price)) if price else None),
         'pub_slot': slot, 'prior_move_pct': entry.get('prior_move_pct'), 'n_stories': entry.get('n_stories'),
         'float_shares': entry.get('float_shares'), 'short_float': entry.get('short_float'),
         'market_cap': entry.get('market_cap')}
    used = [d for d, v in (('rule', r['rule']), ('price_bucket', r['price_bucket']), ('pub_slot', r['pub_slot']),
                           ('prior_move', r['prior_move_pct']), ('n_stories', r['n_stories']),
                           ('float', r['float_shares']), ('short', r['short_float']), ('mcap', r['market_cap']))
            if v not in (None, '')]
    if not used:
        return None
    return round(score(r, doc['ran'], base, tuple(used)), 4)
