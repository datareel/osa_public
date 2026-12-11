# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The rollup of the learning job: <out>/trends.json from every <out>/runners/<day>.jsonl, over the last 5 / 20 / 60
trading days and all of them:

  recall          per session: runners, caught before the first +5 % (hot list or SIP list), recall, lead time
  misses          the miss reasons (detect stage: nothing flagged it; trade stage: flagged, not traded)
  catalysts       per rating rule: hot flags, how many ran (precision), runners whose news had that rule
  price           per price bucket: runners and recall
  weeks           per ISO week: runners, recall, flags, precision
  volume          the volume-after-news thresholds: per horizon, session and threshold the items flagged,
                  precision and recall of 'a runner within 2 h' (already-running items left out), and the AUC
  sources         the Alpaca month: per bars source (the primary's and the Yahoo shadow's) the instant checks, how
                  many ran within 2 h, the 5 minute volume test's catch rate and false alarms, the median lag and
                  the lead time after the lag ('check' records from events.jsonl, check.py since news-options)
"""

from __future__ import annotations

import datetime
import glob
import json
import os
import statistics

THRESHOLDS = (1.5, 2, 3, 5, 10, 20, 50)
HORIZONS = (1, 5, 15, 30)


def load(out: str, types=None) -> list:
    rows = []
    for path in sorted(glob.glob(os.path.join(out, 'runners', '*.jsonl'))):
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if types is None or r.get('type') in types:
                    rows.append(r)
    return rows


def auc(pos: list, neg: list):
    """Mann-Whitney AUC (ties count half); None when a class is empty."""
    if not pos or not neg:
        return None
    allv = sorted([(v, 1) for v in pos] + [(v, 0) for v in neg])
    rank, i, rsum = 1, 0, 0.0
    while i < len(allv):
        j = i
        while j < len(allv) and allv[j][0] == allv[i][0]:
            j += 1
        r = (rank + rank + (j - i) - 1) / 2
        rsum += r * sum(1 for k in range(i, j) if allv[k][1])
        rank += j - i
        i = j
    n1, n0 = len(pos), len(neg)
    return round((rsum - n1 * (n1 + 1) / 2) / (n1 * n0), 3)


def threshold_table(rows: list, field: str, thresholds=THRESHOLDS, label='runner') -> list:
    pos = sum(1 for r in rows if r.get(label))
    out = []
    for th in thresholds:
        hit = [r for r in rows if (r.get(field) or 0) >= th]
        tp = sum(1 for r in hit if r.get(label))
        leads = [r['lead_to_first5_min'] for r in hit if r.get(label) and r.get('lead_to_first5_min') is not None]
        out.append({'threshold': th, 'flagged': len(hit), 'tp': tp,
                    'precision': round(tp / len(hit), 3) if hit else None,
                    'recall': round(tp / pos, 3) if pos else None,
                    'median_lead_min': statistics.median(leads) if leads else None})
    return out


def volume_tables(news: list) -> dict:
    rows = [r for r in news if not r.get('already_running')]
    out = {}
    for sess in ('all', 'pre', 'regular', 'post'):
        sub = rows if sess == 'all' else [r for r in rows if r.get('session') == sess]
        d = {'n': len(sub), 'runners': sum(1 for r in sub if r.get('runner'))}
        for h in HORIZONS:
            for kind in ('rvol', 'rpre', 'usd'):
                f = f'{kind}_{h}'
                pos = [r.get(f) or 0 for r in sub if r.get('runner')]
                neg = [r.get(f) or 0 for r in sub if not r.get('runner')]
                d[f'auc_{f}'] = auc(pos, neg)
            d[f'table_rvol_{h}'] = threshold_table(sub, f'rvol_{h}')
        out[sess] = d
    return out


def _lead_stats(rs: list) -> dict:
    leads = [r['lead_min'] for r in rs if r.get('lead_min') is not None]
    return {'median_lead_min': statistics.median(leads) if leads else None,
            'mean_lead_min': round(statistics.mean(leads), 1) if leads else None}


def summarize(rows: list) -> dict:
    runners = [r for r in rows if r['type'] == 'runner']
    misses = [r for r in rows if r['type'] == 'miss']
    flags = [r for r in rows if r['type'] == 'action' and r.get('kind') == 'hot' and r.get('rating') in ('explode', 'up_lot')]
    news = [r for r in rows if r['type'] == 'news']
    out = {'runners': len(runners), 'recall': {}, 'misses': {}, 'catalysts': {}, 'price': {}}
    for sess in ('pre', 'regular', 'post', 'all'):
        rs = runners if sess == 'all' else [r for r in runners if r['session'] == sess]
        c = [r for r in rs if r.get('caught')]
        hot = [r for r in rs if r.get('hot_lead_min') is not None]
        out['recall'][sess] = dict({'runners': len(rs), 'caught': len(c), 'recall': round(len(c) / len(rs), 3) if rs else None,
                                    'caught_by_hot': len(hot), 'hot_recall': round(len(hot) / len(rs), 3) if rs else None,
                                    'with_subject_news': sum(1 for r in rs if r.get('news_count'))}, **_lead_stats(c))
    for stage in ('detect', 'trade'):
        cnt = {}
        for m in misses:
            if m.get('stage') == stage:
                cnt[m['reason']] = cnt.get(m['reason'], 0) + 1
        out['misses'][stage] = dict(sorted(cnt.items(), key=lambda x: -x[1]))
    cat = {}
    for f in flags:
        c = cat.setdefault(f.get('rule') or '?', {'flags': 0, 'ran': 0, 'runners_with_rule': 0})
        c['flags'] += 1
        c['ran'] += int(bool(f.get('ran')))
    for r in runners:
        for rule in r.get('news_rules') or []:
            cat.setdefault(rule or '?', {'flags': 0, 'ran': 0, 'runners_with_rule': 0})['runners_with_rule'] += 1
    for c in cat.values():
        c['precision'] = round(c['ran'] / c['flags'], 3) if c['flags'] else None
    out['catalysts'] = dict(sorted(cat.items(), key=lambda x: -(x[1]['flags'] + x[1]['runners_with_rule'])))
    out['hot_flags'] = {'up_flags': len(flags), 'ran': sum(1 for f in flags if f.get('ran')),
                        'precision': round(sum(1 for f in flags if f.get('ran')) / len(flags), 3) if flags else None}
    for b in ('<1', '1-5', '5-20', '>20', 'unknown'):
        rs = [r for r in runners if r.get('price_bucket') == b]
        if rs:
            out['price'][b] = {'runners': len(rs), 'recall': round(sum(1 for r in rs if r.get('caught')) / len(rs), 3)}
    out['volume'] = volume_tables(news)
    out['sources'] = source_tables([r for r in rows if r['type'] == 'check'])
    return out


def source_tables(checks: list, threshold: float = 5.0) -> dict:
    """The Alpaca month's comparison: per bars source (the primary - alpaca_sip or yahoo - and the Yahoo shadow
    next to Alpaca) the checks, how many stocks ran within 2 h, how many of those the 5 minute volume test
    (>= threshold x) flagged (catch rate), its false alarms, the median lag of the bars and the median lead time
    to the +5 % less that lag."""
    out = {}
    sides = [('primary:' + str(c.get('source')), c.get('va5'), c.get('lag_sec'), c) for c in checks]
    sides += [('shadow:yahoo', c.get('shadow_va5'), c.get('shadow_lag_sec'), c) for c in checks
              if c.get('shadow_lag_sec') is not None or c.get('shadow_va5') is not None]
    for name in sorted({s[0] for s in sides}):
        rows = [s for s in sides if s[0] == name]
        ran = [s for s in rows if s[3].get('ran')]
        flagged = [s for s in rows if s[1] is not None and s[1] >= threshold]
        caught = [s for s in flagged if s[3].get('ran')]
        lags = [s[2] for s in rows if s[2] is not None]
        leads = [s[3]['lead_min'] - (s[2] or 0) / 60 for s in caught if s[3].get('lead_min') is not None]
        out[name] = {'checks': len(rows), 'ran': len(ran), 'flagged': len(flagged), 'caught': len(caught),
                     'catch_rate': round(len(caught) / len(ran), 3) if ran else None,
                     'false_alarms': len(flagged) - len(caught),
                     'median_lag_sec': statistics.median(lags) if lags else None,
                     'median_lead_min_after_lag': round(statistics.median(leads), 1) if leads else None}
    return out


def build(out: str, write: bool = True) -> dict:
    rows = load(out)
    days = sorted({r['day'] for r in rows if r.get('day')})
    doc = {'updated': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'days': len(days),
           'first': days[0] if days else None, 'last': days[-1] if days else None, 'windows': {}, 'weeks': {}}
    for name, n in (('5d', 5), ('20d', 20), ('60d', 60), ('all', None)):
        keep = set(days if n is None else days[-n:])
        doc['windows'][name] = summarize([r for r in rows if r.get('day') in keep])
    weeks = {}
    for d in days:
        y, w, _ = datetime.date.fromisoformat(d).isocalendar()
        weeks.setdefault(f"{y}-W{w:02d}", set()).add(d)
    for wk, ds in sorted(weeks.items()):
        s = summarize([r for r in rows if r.get('day') in ds])
        doc['weeks'][wk] = {'days': len(ds), 'runners': s['runners'], 'recall': s['recall']['all'],
                            'hot_flags': s['hot_flags'], 'misses': s['misses']}
    if write:
        os.makedirs(out, exist_ok=True)
        tmp = os.path.join(out, f'trends.json.{os.getpid()}.tmp')
        with open(tmp, 'w', encoding='utf-8') as handle:
            json.dump(doc, handle, indent=1, sort_keys=True)
        os.replace(tmp, os.path.join(out, 'trends.json'))
    return doc
