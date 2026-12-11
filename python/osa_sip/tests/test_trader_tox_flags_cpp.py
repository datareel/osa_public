# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the hard toxicity flags and the pre-buy check's step 1 in C++ (cpp/osa_trader/tox_flags.h, pyre.h,
html_entities.h; cpp/bin/osa_trader_rules) with the Python ones (osa_sip/tox_flags.py), which stay the development
version and the reference: python3 -m unittest tests.test_trader_tox_flags_cpp (from python/osa_sip).

  pure      generated headlines and filing texts through every flag rule, html.unescape / the plain text of a
            filing, EDGAR addresses, evaluate() on random headlines + filings, apply, relevant, merge_split, the
            news database's headlines; plus every headline in this node's news database (read only)
  pre-buy   pre_buy_toxicity through a Checker with recorded sources (EDGAR, headlines, Yahoo, Alpaca splits, the
            daily bars; some failing), cached or not, with the Finviz facts and today's bars: the same reason and info
"""

from __future__ import annotations

import datetime
import json
import os
import random
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip import tox_flags as TF  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

DATA = Path(os.environ.get('OSA_DATA') or Path.home() / 'osa_data')
ET = ZoneInfo('America/New_York')
TODAY = datetime.date(2026, 11, 17)

PIECES = [
    'ABC delays annual report', 'files NT 10-K', 'NT 20-F filed', 'unable to timely file its Form 20-F',
    'completes annual report filing', 'audit remains incomplete', 'late filing notice', 'Nasdaq deficiency notice regarding periodic filing',
    'delays 10-Q', 'NT 10-Q', 'announces increase in authorized share capital to US$2 trillion', 'approves 1-for-25 reverse stock split',
    'reverse split effective Monday', 'may effect a reverse split if necessary', 'warrants adjust for any share split',
    'at-the-market offering program', 'ATM share sales paused', 'sales agreement to sell up to $75 million', 'files for chapter 11',
    'Chapter 7 bankruptcy petition', 'substantial doubt about going concern', 'going concern doubt removed', 'receives delisting notice',
    'Nasdaq notice letter minimum bid price deficiency', 'regains compliance with Nasdaq listing rule', 'auditor resigns',
    'change in independent registered public accounting firm', 'Item 4.01', 'Item 1.03', 'shelf registration', 'FDA approval',
    'record revenue', 'Q3 results', 'ÉTAT announces partnership', '  extra   spaces  here ', 'a; b. c', '']


def headline(r):
    return ' '.join(r.sample(PIECES, r.randint(1, 3)))


HTMLS = ['<html><head><style>p{x}</style><script>var a="</p>";</script></head><body><p>ATM&nbsp;offering &amp; more</p></body></html>',
         'At&#45;the&#x2d;market offerings &copy; &notanentity; &amp &lt;b&gt; &#0; &#128; &#x110000; &#55296;',
         '<div>Sales Agreement</div> &AElig; &Aring &frac12 &hellip;', '<SCRIPT >x</script >y']


class ToxFlagsParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def check(self, cs, label):
        got = run_cpp([(fn, a) for fn, _, a in cs])
        n = mism = 0
        rep = []
        for (fn, py, a), g in zip(cs, got):
            n += 1
            try:
                w, err = json.loads(json.dumps(jsonable(py()), default=str, allow_nan=True)), None
            except Exception as e:      # noqa: BLE001
                w, err = None, e
            if (g['ok'] if err is not None else (not g['ok'] or canon(w) != canon(g['result']))):
                mism += 1
                if len(rep) < 8:
                    rep.append(f"{a.get('f', fn)}: py={'raise ' + repr(err) if err else json.dumps(w)[:700]}\n  cpp={json.dumps(g)[:700]}\n"
                               f"  args={json.dumps({k: v for k, v in a.items() if k != 'row'})[:500]}")
        print(f"\n{label}: {n} calls, {mism} differences", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(rep))

    def test_pure(self):
        cs = []
        P = 'tox_flags.pure'
        texts = [headline(random.Random(s)) for s in range(3000)]
        for root in (DATA / 'db' / 'news' / 'by_symbol', DATA / 'news' / 'by_symbol'):
            if root.is_dir():
                for f in sorted(root.glob('*.json'))[:300]:
                    try:
                        for i in (json.loads(f.read_text()).get('items') or [])[:20]:
                            if isinstance(i, dict) and i.get('title'):
                                texts.append(str(i['title']))
                    except (OSError, ValueError):
                        continue
                break
        for t in texts:
            cs.append((P, lambda t=t: TF.headline_flags(t), {'f': 'headline_flags', 'text': t}))
            cs.append((P, lambda t=t: TF.share_hit(t), {'f': 'share_hit', 'text': t}))
        r = random.Random(1)
        for k in range(400):
            form = r.choice(['6-K', '8-K', '424B5', '424B3', '10-K', '8-k/a'])
            t = ' '.join(headline(r) for _ in range(r.randint(1, 8)))
            cs.append((P, lambda f=form, t=t: TF.text_flags(f, t), {'f': 'text_flags', 'form': form, 'text': t}))
        for h in HTMLS + [r.choice(HTMLS) + headline(r) for _ in range(50)]:
            cs.append((P, lambda h=h: TF._plain(h.encode()), {'f': 'plain', 'text': h}))
        import html
        for h in HTMLS + ['&amp;&amp', '&ampx', '&#x41;&#65;&#x;', '&lt&gt&quot', '&ThickSpace;', '&nbsp']:
            cs.append((P, lambda h=h: html.unescape(h), {'f': 'unescape', 'text': h}))
        for d in [None, {}, {'addresses': {'business': {'stateOrCountry': 'F4', 'stateOrCountryDescription': 'CHINA', 'isForeignLocation': 1},
                                           'mailing': {'stateOrCountry': 'MO', 'isForeignLocation': 0}},
                             'stateOfIncorporation': 'E9', 'stateOfIncorporationDescription': 'Cayman Islands'},
                  {'addresses': {'business': {'stateOrCountry': 'K3', 'isForeignLocation': True}}, 'stateOfIncorporation': 'DE'}]:
            cs.append((P, lambda d=d: TF.edgar_geo(d), {'f': 'edgar_geo', 'data': d}))
        for seed in range(1500):
            r = random.Random(seed)
            heads = []
            for _ in range(r.randint(0, 8)):
                d = TODAY - datetime.timedelta(days=r.choice([0, 1, 10, 50, 100, 170, 200, 370, 420, -2]))
                heads.append({'date': r.choice([d.isoformat(), d.strftime('%Y%m%d'), None, 'x']), 'title': headline(r),
                              'symbols_n': r.choice([None, 1, 3, 5, 12]), 'symbols': r.choice([None, ['ABC'], ['A', 'B', 'C', 'D']]),
                              'manual': r.random() < 0.05, 'category': r.choice(['', 'atm_program', 'Reverse_Split', 'bogus', 'late_quarterly_filing'])})
                if r.random() < 0.3:
                    heads[-1]['title'] = r.choice(['ABC files NT 10-K', 'Wetour Robotics delays annual report', 'market roundup ABCD AB'])
            fil = []
            for _ in range(r.randint(0, 8)):
                d = TODAY - datetime.timedelta(days=r.choice([0, 5, 31, 60, 95, 200, 390, 500, -1]))
                fil.append({'date': d.isoformat(), 'form': r.choice(['NT 10-K', 'NT 20-F', 'NT 10-Q', '10-K', '20-F', 'S-3', 'EFFECT', '6-K', '8-K', 'f-3']),
                            'flags': r.choice([[], ['share_capital'], ['atm'], ['bankruptcy', 'auditor_change'], ['going_concern']]),
                            'items': r.choice([[], ['1.03'], [' 3.01', '4.01'], ['2.02']])})
            names = r.choice([[], ['Wetour Robotics Ltd'], ['The ABC Holdings Corp', 'ABC Group']])
            ok = r.random() < 0.6
            cs.append((P, lambda h=heads, f=fil, n=names, ok=ok: TF.evaluate('ABC', TODAY, h, f, ok, n),
                       {'f': 'evaluate', 'ticker': 'ABC', 'today': str(TODAY), 'headlines': heads, 'filings': fil, 'edgar_ok': ok, 'names': names}))
            row = {'Toxicity': r.choice([None, 25, '40', 'x', 90.5]), 'Toxicity_Reasons': r.choice(['', 'price under $1', 'hard: atm 2026-11-01 x; price under $5']),
                   'Price': r.choice([None, 0.5, '1,200', 3.0, float('nan')]), 'Country': r.choice([None, 'USA', 'China', 'nan'])}
            flags = TF.evaluate('ABC', TODAY, heads, fil, ok, names)
            unk = r.random() < 0.3
            pts = r.choice([60, 40.5])
            cs.append((P, lambda row=row, fl=flags, u=unk, p=pts: TF.apply(row, fl, u, p),
                       {'f': 'apply', 'row': row, 'flags': json.loads(json.dumps(flags, default=str)), 'unknown': unk, 'points': pts}))
            cs.append((P, lambda row=row: TF.risky_when_unknown(row), {'f': 'risky', 'row': row}))
            fund = r.choice([{}, {'Last_Split_Date': '2026-03-01', 'Last_Split_Factor': '1:10'}, {'Last_Split_Date': 'nan'}])
            sp = r.choice([None, {}, {'ok': True, 'fund': {'Last_Split_Date': '2026-05-01', 'Last_Split_Factor': '1:20'}},
                           {'ok': True, 'fund': {'Last_Split_Date': '2025-01-01', 'Last_Split_Factor': '1:5'}}, {'ok': False, 'fund': {'Last_Split_Date': '2026-06-01'}}])
            cs.append((P, lambda f=fund, s=sp: TF.merge_split(f, s), {'f': 'merge_split', 'fund': fund, 'split': sp}))
            if heads:
                cs.append((P, lambda h=heads[0], n=names: TF.relevant(h, 'ABC', TF.company_words(n)),
                           {'f': 'relevant', 'item': heads[0], 'ticker': 'ABC', 'names': TF.company_words(names)}))
            cs.append((P, lambda n=names: TF.company_words(n), {'f': 'company_words', 'names': names}))
        self.check(cs, 'tox flags pure parity')

    def test_pre_buy(self):
        n = mism = 0
        rep, reasons = [], {}
        with tempfile.TemporaryDirectory() as tmp:
            only = os.environ.get('TOX_TRIAL')
            for trial in ([int(only)] if only else range(300)):
                r = random.Random(trial)
                base = Path(tmp) / f't{trial}'
                srcs = {}
                if r.random() < 0.9:
                    fil = [{'date': (TODAY - datetime.timedelta(days=r.choice([0, 5, 40, 120]))).isoformat(),
                            'form': r.choice(['NT 10-K', '6-K', 'S-3', '10-K', '8-K']), 'acc': 'x',
                            'flags': r.choice([[], ['atm'], ['share_capital'], ['bankruptcy']])} for _ in range(r.randint(0, 4))]
                    srcs['edgar'] = r.choice([{'ok': True, 'names': ['Wetour Robotics Ltd'], 'filings': fil,
                                               'geo': r.choice([{}, {'EDGAR_Business_Country': 'CHINA'}])}, 'raise', {'ok': False, 'note': 'no SEC user agent'}])
                srcs['yahoo_info'] = r.choice([{'ok': True, 'fund': {'EPS_TTM': r.choice([-7.4, 0.5]), 'Market_Cap': r.choice([3e6, 2e9]),
                                                                       'Country': r.choice(['China', 'United States']), 'High_52W': 140.0,
                                                                       'Last_Split_Date': '2026-01-05', 'Last_Split_Factor': '1:50'}},
                                               {'ok': False, 'note': 'no Yahoo quote summary'}, 'raise'])
                srcs['alpaca_splits'] = r.choice([{'ok': True, 'fund': {}}, {'ok': True, 'fund': {'Last_Split_Date': '2026-06-01', 'Last_Split_Factor': '1:10'}}])
                daily = [[(TODAY - datetime.timedelta(days=300 - i)).isoformat(), 2.0 - i * 0.005, 1.9 - i * 0.005, 1.95 - i * 0.005] for i in range(r.choice([0, 30, 220]))]
                srcs['daily'] = r.choice([{'ok': True, 'daily': daily}, {'ok': False, 'note': 'no daily bars', 'daily': []}])
                for name in ('finnhub', 'alpaca', 'yahoo'):
                    if r.random() < 0.7:
                        hs = [{'date': (TODAY - datetime.timedelta(days=r.choice([0, 1, 30]))).isoformat(),
                               'time': (datetime.datetime.combine(TODAY, datetime.time(r.randint(8, 22), 0)) - datetime.timedelta(days=r.choice([0, 1, 30]))).strftime('%Y-%m-%dT%H:%M:%SZ'),
                               'title': headline(r), 'symbols_n': r.choice([1, 9]), 'source': name} for _ in range(r.randint(0, 4))]
                        srcs[name] = r.choice([{'ok': True, 'headlines': hs}, {'ok': False, 'note': f'{name} has no key', 'headlines': []}, 'raise'])
                for side in ('py', 'cpp'):
                    news = base / side / 'news'
                    bs = base / side / 'db' / 'news' / 'by_symbol'
                    bs.mkdir(parents=True)
                    items = [{'id': f'i{k}', 'time': (datetime.datetime.combine(TODAY, datetime.time(12)) - datetime.timedelta(days=k * 7)).strftime('%Y-%m-%dT%H:%M:%SZ'),
                              'title': headline(random.Random(trial * 100 + k)), 'symbols': ['ABC'], 'kind': 'halt' if k == 0 and trial % 5 == 0 else 'news'}
                             for k in range(trial % 6)]
                    (bs / 'ABC.json').write_text(json.dumps({'items': items}))
                    (base / side / 'db' / 'news' / 'tox_flags').mkdir(parents=True)
                    if trial % 4 == 0:                  # a cache from an earlier pull: fresh for some sources
                        (base / side / 'db' / 'news' / 'tox_flags' / 'ABC.json').write_text(json.dumps(
                            {'yahoo_info': {'ok': True, 'fund': {'EPS_TTM': -1.0}, 'time': 900.0}, 'finnhub': {'ok': True, 'headlines': [], 'time': 10.0}}))
                calls = []
                for k in range(r.randint(1, 3)):
                    now = datetime.datetime.combine(TODAY, datetime.time(r.randint(4, 19), r.randint(0, 59)))
                    bars = None
                    if r.random() < 0.5:
                        t0 = datetime.datetime.combine(TODAY, datetime.time(9, 30))
                        price = 1.0
                        bars = []
                        for i in range(60):
                            jump = 0.4 if i == 20 else 0.0
                            c = price * (1 + jump + r.gauss(0, 0.01))
                            bars.append([(t0 + datetime.timedelta(minutes=i)).isoformat(), price, max(price, c) * 1.01, min(price, c) * 0.99, c,
                                         r.randint(1000, 3000) * (10 if i == 20 else 1)])
                            price = c
                    calls.append({'ticker': r.choice(['ABC', 'abc']), 'now': now.isoformat(),
                                  'row': {'Ticker': 'ABC', 'Price': r.choice([0.86, 4.0, 15.0]), 'Market_Cap': r.choice([None, 45.0, 900.0]),
                                          'Country': r.choice([None, 'USA', 'Hong Kong']), 'Latest_News': r.choice(['', 'files chapter 11']),
                                          'Avg_Volume_3M': r.choice([None, 5e5]), 'Float_Shares': r.choice([None, 2e6]), 'Volume': r.choice([None, 1e6])},
                                  'threshold': r.choice([None, 60, 40.0]), 'night': r.random() < 0.3,
                                  'points': r.choice([None, {'unknown': 60, 'hard_flag': 50.0, 'china_small_cap': 40}]),
                                  'daily_bearish': r.choice([None, True, False]), 'long': r.random() < 0.8, 'china_no_long': r.random() < 0.3,
                                  'facts': r.choice([{}, {'Country': 'China', 'Market_Cap': 50.0}, {'High52_Pct': -0.99}]),
                                  'borrow': r.choice([None, {'shortable': True}, '']), 'bars': bars})
                want = []
                pyc = TF.Checker(base / 'py' / 'news', sources={k: (lambda t, d, v=v: (_ for _ in ()).throw(RuntimeError(f'source failed for {t}')) if v == 'raise' else v)
                                                                   for k, v in srcs.items()}, clock=lambda: 1000.0)
                orig = TF.finviz_facts
                try:
                    for c in calls:
                        TF.finviz_facts = lambda root, t, c=c: dict(c['facts'])
                        bars = None
                        if c['bars']:
                            b = c['bars']
                            idx = pd.DatetimeIndex([x[0] for x in b]).tz_localize(ET)
                            bars = pd.DataFrame({'Open': [x[1] for x in b], 'High': [x[2] for x in b], 'Low': [x[3] for x in b],
                                                 'Close': [x[4] for x in b], 'Volume': [x[5] for x in b]}, index=idx)
                        why, info = TF.pre_buy_toxicity(c['ticker'], c['row'], datetime.datetime.fromisoformat(c['now']), base / 'py' / 'news', pyc,
                                                        threshold=c['threshold'], night=c['night'], points=c['points'], daily_bearish=c['daily_bearish'],
                                                        bars=bars if bars is not None else pd.DataFrame(), long=c['long'],
                                                        borrow_fn=lambda t, c=c: c['borrow'], china_no_long=c['china_no_long'])
                        want.append([why, info])
                finally:
                    TF.finviz_facts = orig
                pyc._pool.shutdown(wait=True)
                got = run_cpp([('tox_flags.pre_buy', {'news_root': str(base / 'cpp' / 'news'), 'sources': srcs, 'clock': 1000.0,
                                                      'calls': [dict(c, bars=c['bars'] or []) for c in calls]})])[0]
                n += len(calls)
                if not got['ok']:
                    mism += 1
                    rep.append(f"trial {trial}: {got}")
                    continue
                for c, w, g in zip(calls, want, got['result']):
                    w = jsonable(w)
                    k = (w[0].split(':')[0].split(' (')[0] if w[0] else 'ok')[:40]
                    reasons[k] = reasons.get(k, 0) + 1
                    if only:
                        print('PY', json.dumps(w[1]['headlines']), '\nCPP', json.dumps(g[1]['headlines']), file=sys.stderr)
                    if canon(w) != canon(g):
                        mism += 1
                        if len(rep) < 6:
                            diff = {x: (w[1].get(x), g[1].get(x)) for x in set(w[1]) | set(g[1]) if canon(w[1].get(x)) != canon(g[1].get(x))}
                            rep.append(f"trial {trial} {c['now']}: why py={w[0]!r} cpp={g[0]!r}\n  info diff {json.dumps(jsonable(diff))[:1500]}")
                # the shorts watch lists (without their wall clock time) and the checker caches (key order aside)
                for rel in ('shorts/watch.jsonl',):
                    a = [{k: v for k, v in json.loads(x).items() if k != 'time'} for x in (base / 'py' / rel).read_text().splitlines()] if (base / 'py' / rel).exists() else []
                    b = [{k: v for k, v in json.loads(x).items() if k != 'time'} for x in (base / 'cpp' / rel).read_text().splitlines()] if (base / 'cpp' / rel).exists() else []
                    n += 1
                    if canon(a) != canon(b):
                        mism += 1
                        rep.append(f"trial {trial} {rel}: py={a} cpp={b}")
                pa = base / 'py' / 'db' / 'news' / 'tox_flags' / 'ABC.json'
                pb = base / 'cpp' / 'db' / 'news' / 'tox_flags' / 'ABC.json'
                n += 1
                if canon(json.loads(pa.read_text()) if pa.exists() else None) != canon(json.loads(pb.read_text()) if pb.exists() else None):
                    mism += 1
                    rep.append(f"trial {trial}: checker cache differs")
        print(f"\npre-buy toxicity parity: {n} checks, {mism} differences; {dict(sorted(reasons.items()))}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(rep))


if __name__ == '__main__':
    unittest.main()
