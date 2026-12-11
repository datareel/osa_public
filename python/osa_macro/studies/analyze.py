# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
import os
import datetime as dt
import json
import statistics as st
import sys
from pathlib import Path

HERE = Path(os.environ.get('MACRO_STUDY_DIR', '.')).resolve()
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from osa_macro import reaction  # noqa: E402

res = json.loads((HERE / 'vol_study.json').read_text())
out = {}


def med(xs):
    xs = [x for x in xs if x is not None]
    return round(st.median(xs), 3) if xs else None


def rate(xs):
    xs = [x for x in xs if x is not None]
    return round(100 * sum(xs) / len(xs), 0) if xs else None


def block(recs, at, syms=('SPY', 'QQQ', 'IWM', 'TLT', 'UUP')):
    rr = [r for r in recs if r['at'] == at]
    o = {'n': len(rr)}
    for s in syms:
        o[s] = {'r15': med([r['stats'][s]['r15'] for r in rr]), 'r30': med([r['stats'][s]['r30'] for r in rr]),
                'stop15_0.5': rate([(r['stats'][s]['stop15'] or {}).get('0.5') for r in rr]),
                'stop30_0.5': rate([(r['stats'][s]['stop30'] or {}).get('0.5') for r in rr]),
                'stop30_1.0': rate([(r['stats'][s]['stop30'] or {}).get('1.0') for r in rr])}
    return o


ev = res['events']
cpi = [r for r in ev if r['kind'] == 'CPI']
fomc = [r for r in ev if r['kind'] == 'FOMC']
out['vol'] = {'cpi_0830': block(cpi, '0830'), 'normal_0830': block(res['normal'], '0830'),
              'fomc_1400': block(fomc, '1400'), 'normal_1400': block(res['normal'], '1400')}
out['spike'] = {r['day']: r['stats']['spike'] for r in cpi}
out['normal_spike_0830'] = med([r['stats']['spike'] for r in res['normal'] if r['at'] == '0830'])
out['readings'] = [{'day': r['day'], 'kind': r['kind'], 'step': r['reaction']['step'], 'score': r['reaction']['score'],
                    'conf': r['reaction']['confidence'], 'confirmed': r['confirmed'],
                    'spy15': (r['reaction']['moves'].get('SPY') or {}).get('15')} for r in ev]
# drift
daily = json.loads((HERE / 'daily_cache.json').read_text())
sect = json.loads((HERE / 'tam_sectors.json').read_text())
closes = {s: {reaction.et_naive(b['t']).date(): float(b['c']) for b in rows} for s, rows in daily.items()}
days = sorted(closes['SPY'])


def fwd(sym, d, k):
    c = closes.get(sym) or {}
    if d not in days:
        return None
    i = days.index(d)
    if i + k >= len(days) or i < 1:
        return None
    a, b, p = c.get(days[i]), c.get(days[i + k]), c.get(days[i - 1])
    if not a or not b:
        return None
    return (b / a - 1) * 100


def day0(sym, d):
    c = closes.get(sym) or {}
    if d not in days or days.index(d) < 1:
        return None
    a, p = c.get(d), c.get(days[days.index(d) - 1])
    return (a / p - 1) * 100 if a and p else None


def base(sym, k):
    xs = [fwd(sym, d, k) for d in days[1:-k]]
    xs = [x for x in xs if x is not None]
    return round(st.mean(xs), 3) if xs else None


groups = {'hot_hawkish': lambda s: s is not None and s >= 1, 'neutral': lambda s: s == 0,
          'cool_dovish': lambda s: s is not None and s <= -1}
ETFS = ['SPY', 'IWM', 'QQQ', 'ARKK', 'XLF', 'KRE', 'ITB', 'XLRE', 'XLU', 'XLK', 'TLT']
tam = [t.replace('-', '.') for t in sect if t.replace('-', '.') in closes]
by_sector = {}
for t in tam:
    by_sector.setdefault(sect.get(t.replace('.', '-'), sect.get(t, '')) or 'Unknown', []).append(t)
drift = {}
for kind, rr in (('CPI', cpi), ('FOMC', fomc), ('ALL', cpi + fomc)):
    for g, f in groups.items():
        sel = [dt.date.fromisoformat(r['day']) for r in rr if f(r['reaction']['step'])]
        row = {'n': len(sel), 'days': [d.isoformat() for d in sel]}
        for sym in ETFS:
            row[sym] = {f'd{k}': med([fwd(sym, d, k) for d in sel]) for k in (1, 3, 5, 10)}
            row[sym]['d0'] = med([day0(sym, d) for d in sel])
        pool = {}
        for k in (0, 1, 3, 5, 10):
            vals = []
            for d in sel:
                xs = [(day0(t, d) if k == 0 else fwd(t, d, k)) for t in tam]
                xs = [x for x in xs if x is not None]
                if xs:
                    vals.append(st.mean(xs))
            pool[f'd{k}'] = med(vals)
        row['TAM_pool'] = pool
        secs = {}
        for sname, tks in by_sector.items():
            if len(tks) < 4:
                continue
            vals = []
            for d in sel:
                xs = [fwd(t, d, 5) for t in tks]
                xs = [x for x in xs if x is not None]
                if xs:
                    vals.append(st.mean(xs))
            secs[sname] = {'n_names': len(tks), 'd5': med(vals)}
        row['TAM_sectors_d5'] = secs
        drift[f'{kind}|{g}'] = row
out['drift'] = drift
out['baseline'] = {sym: {f'd{k}': base(sym, k) for k in (1, 3, 5, 10)} for sym in ETFS}
pool_base = {}
for k in (1, 3, 5, 10):
    vals = []
    for d in days[1:-k]:
        xs = [fwd(t, d, k) for t in tam]
        xs = [x for x in xs if x is not None]
        if xs:
            vals.append(st.mean(xs))
    pool_base[f'd{k}'] = round(st.mean(vals), 3)
out['baseline']['TAM_pool'] = pool_base
out['tam_n'] = len(tam)
out['sectors'] = {k: len(v) for k, v in by_sector.items()}
# list tickers around the release
lm = {}
for f in (HERE / 'minute_cache').glob('list_*.json'):
    _, evd, d = f.stem.split('_')
    lm[(evd, d)] = json.loads(f.read_text())
lt = {}
for (evd, d), data in sorted(lm.items()):
    hh, mm = (8, 30) if evd == '2026-11-10' else (14, 0)
    at = dt.datetime.combine(dt.date.fromisoformat(d), dt.time(hh, mm))
    r15, r30, s3, s5 = [], [], [], []
    for t, rows in data.items():
        a = reaction.window_stats(rows, at, 15, (3.0, 5.0))
        b = reaction.window_stats(rows, at, 30, (3.0, 5.0))
        if a:
            r15.append(a['range_pct'])
        if b:
            r30.append(b['range_pct'])
            s3.append(b['stopped'][3.0])
            s5.append(b['stopped'][5.0])
    lt[f'{evd} list on {d}'] = {'names': len(r30), 'r15': med(r15), 'r30': med(r30), 'stop30_3pct': rate(s3),
                                'stop30_5pct': rate(s5)}
out['list_tickers'] = lt
(HERE / 'analysis.json').write_text(json.dumps(out, indent=1, default=str))
print(json.dumps(out['vol'], indent=None))
print('spike', out['spike'], 'normal', out['normal_spike_0830'])
for r in out['readings']:
    print(r)
print(json.dumps(out['list_tickers'], indent=None))
for k, v in drift.items():
    print(k, v['n'], {s: v[s] for s in ('SPY', 'IWM', 'QQQ', 'KRE', 'ITB', 'XLRE', 'XLU')}, 'TAM', v['TAM_pool'])
    print('   sectors d5', v['TAM_sectors_d5'])
print('baseline', out['baseline'])
print('tam', out['tam_n'], out['sectors'])
