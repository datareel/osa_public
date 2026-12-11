# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The core engine (the Python evaluator osa_sip.osa_core_eval, the bar store writer cpp/osa_market) against the Python
SIP model, and osa_prod's C++ evaluator against both.

  - parity: for many synthetic histories (random walks, gaps, spikes, flat runs, zero-volume days, short and long
    histories, small floats, high short interest, tagged / general / dilution news) the evaluator's row equals
    engine.python_row field by field (numbers to 1e-9 relative; text exactly); with osa_prod built
    ($OSA_PROD_REPO/cpp/bin/osa_core_eval) its C++ rows equal the Python evaluator's on every field;
  - params: a params file changes the rules, an unknown key is kept and reported, a bad file is refused;
  - the bar store: feed lines -> osa_market --once -> --export gives the bars back; a provisional bar is replaced
    by a newer version and never replaces a final one; a replay of the same lines changes nothing;
  - the resident evaluator: --once over the store writes rows equal to python_row, --follow picks up a new bar and
    a params change without a restart, and SIGTERM ends it within a second.
The store tests need cpp/bin/osa_market (public's build; else osa_prod's; skipped without either):
  cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_market
Offline: python3 -m unittest tests.test_core_engine (python/osa_sip).
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault('TZ', 'America/New_York')

from osa_sip import engine, prod_bin  # noqa: E402
from osa_sip.config import Settings  # noqa: E402

CPP = HERE.parents[2] / 'cpp' / 'bin'
# the evaluator: Python (what osa_core_engine.sh runs); osa_prod's C++ build for the parity class only
EVAL = [sys.executable, '-m', 'osa_sip.osa_core_eval']
EVAL_CWD = str(HERE.parent)
CPP_EVAL = prod_bin.prod_bin('osa_core_eval')
MARKET = CPP / 'osa_market' if (CPP / 'osa_market').exists() else prod_bin.prod_bin('osa_market')


def run_eval(args, **kw):
    return subprocess.run(EVAL + list(args), cwd=EVAL_CWD, **kw)


def history(seed: int, n: int, kind: str = 'walk') -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 20 * np.exp(np.cumsum(rng.normal(0.001, 0.03, n)))
    if kind == 'flat':
        close[n // 3: n // 3 + 40] = close[n // 3]
    if kind == 'spike':
        close[-1] *= 1.6
        close[-30] *= 0.7
    if kind == 'penny':
        close = close / 25
    if kind == 'downtrend':
        close = 50 * np.exp(np.cumsum(rng.normal(-0.004, 0.02, n)))
    open_ = close * (1 + rng.normal(0, 0.01, n))
    if kind == 'gap':
        open_[-1] = close[-2] * 1.25
        close[-1] = open_[-1] * 1.05
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.02, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.02, n)))
    vol = rng.integers(100_000, 5_000_000, n).astype(float)
    if kind == 'zerovol':
        vol[rng.integers(0, n, 15)] = 0.0
    if kind == 'flat':
        high[n // 3: n // 3 + 40] = low[n // 3: n // 3 + 40] = open_[n // 3: n // 3 + 40] = close[n // 3]
    vol[-1] *= rng.choice([0.5, 1, 3, 8])
    idx = pd.bdate_range(end='2026-10-30', periods=n, tz='America/New_York')
    return pd.DataFrame({'Open': open_, 'High': high, 'Low': low, 'Close': close, 'Volume': vol}, index=idx)


def news(kind: str) -> pd.DataFrame:
    if kind == 'none':
        return pd.DataFrame(columns=['Tags', 'Detail'])
    if kind == 'general':
        return pd.DataFrame({'Tags': ['General'], 'Detail': ['Company presents at a conference']})
    if kind == 'dilution':
        return pd.DataFrame({'Tags': ['General', 'Offering'], 'Detail': ['Old news', 'Prices $5M registered direct offering']})
    return pd.DataFrame({'Tags': ['Earnings', 'FDA, Approval'], 'Detail': ['Q3 beat', 'FDA approves the drug']})


INFOS = [{}, {'floatShares': 8e6, 'shortPercentOfFloat': 0.25, 'longName': 'Small Float Inc', 'sector': 'Health'},
         {'floatShares': 50e6, 'sharesShort': 6e6, 'shortRatio': 3.2, 'marketCap': 9e8, 'shortName': 'Mid Co'},
         {'floatShares': 300e6, 'shortPercentOfFloat': 0.12, 'industry': 'Software'}]
KINDS = ['walk', 'flat', 'spike', 'penny', 'downtrend', 'gap', 'zerovol']
NEWS = ['none', 'general', 'dilution', 'tagged']


def cases():
    out = []
    i = 0
    for kind in KINDS:
        for n in (60, 61, 120, 260, 400):
            out.append((f'T{i}', history(i, n, kind), INFOS[i % 4], news(NEWS[i % 4])))
            i += 1
    for seed in range(100, 160):                     # more random walks of a year
        out.append((f'R{seed}', history(seed, 252), INFOS[seed % 4], news(NEWS[seed % 4])))
    return out


class SameBars(unittest.TestCase):
    """engine.same_bars: an engine row is taken only when it was scored on the run's daily bars."""

    def setUp(self):
        self.df = history(7, 260)
        self.row = engine.python_row('T', self.df, INFOS[1], news('tagged'), Settings())

    def test_same(self):
        self.assertTrue(engine.same_bars(self.row, self.df))

    def test_forming_bar_moved(self):
        df = self.df.copy()
        df.iloc[-1, df.columns.get_loc('Volume')] += 1000           # the feeder polled before the last trades
        self.assertFalse(engine.same_bars(self.row, df))
        df = self.df.copy()
        df.iloc[-1, df.columns.get_loc('Close')] += 0.01
        self.assertFalse(engine.same_bars(self.row, df))

    def test_revised_past_volume(self):
        df = self.df.copy()
        df.iloc[-6, df.columns.get_loc('Volume')] *= 1.01           # a vendor revision 5 days back: Avg_Volume_20
        self.assertFalse(engine.same_bars(self.row, df))

    def test_other_day_or_too_short(self):
        self.assertFalse(engine.same_bars(self.row, self.df.iloc[:-1]))
        self.assertFalse(engine.same_bars(self.row, self.df.iloc[-1:]))
        self.assertFalse(engine.same_bars(self.row, None))


class Parity(unittest.TestCase):
    """The Python evaluator (in process, and its --batch command line) against engine.python_row."""

    def test_rows_match_python(self):
        settings = Settings()
        items, expect = [], {}
        for t, df, info, nw in cases():
            items.append({'t': t, 'bars': engine.bars_rows(df), 'inputs': engine.inputs_entry(info, nw)})
            expect[t] = engine.python_row(t, df, info, nw, settings)
        got = {r['Ticker']: r for r in engine.run_batch(items)}
        self.assertEqual(set(got), set(expect))
        bad = {t: engine.compare(expect[t], got[t]) for t in expect}
        bad = {t: d for t, d in bad.items() if d}
        self.assertEqual(bad, {}, f'{len(bad)} of {len(expect)} rows differ')
        # the command line gives the same rows as in process (one JSON line per item, NaN written as null)
        sample = items[:12]
        done = run_eval(['--batch', '-'], input=''.join(json.dumps(i) + '\n' for i in sample), capture_output=True,
                        text=True, timeout=120, check=True)
        lines = [json.loads(x) for x in done.stdout.splitlines()]
        self.assertEqual([r['Ticker'] for r in lines], [i['t'] for i in sample])
        self.assertNotIn('NaN', done.stdout)
        for r in lines:
            self.assertEqual(engine.compare(got[r['Ticker']], r, fields=sorted(set(r) | set(got[r['Ticker']]))), [])

    def test_too_few_bars(self):
        df = history(1, 40)
        out = engine.run_batch([{'t': 'X', 'bars': engine.bars_rows(df), 'inputs': {}}])
        self.assertIn('need at least 60', out[0]['error'])

    def test_params_change_the_rules(self):
        df = history(7, 252, 'spike')
        item = {'t': 'P', 'bars': engine.bars_rows(df), 'inputs': {}}
        base = engine.run_batch([item])[0]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'params.json'
            p.write_text(json.dumps({'version': 3, 'volume_steps': [[0, 40]], 'min_score': 0, 'not_yet_used': 1}))
            out = engine.run_batch([item], params=p)[0]
            self.assertEqual(out['Score_Volume'], 40)
            self.assertNotEqual(out['Action'], 'WATCH' if base['Direction'] != 'Mixed' else 'x')
            done = run_eval(['--batch', '/dev/null', '--params', str(p)], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("unknown key 'not_yet_used'", done.stderr)
            p.write_text(json.dumps({'volume_steps': [[1, 5], [2, 10]]}))      # thresholds must fall
            done = run_eval(['--batch', '-', '--params', str(p)], input='', capture_output=True, text=True)
            self.assertEqual(done.returncode, 2)
            self.assertIn('high to low', done.stderr)
            for bad in ({'fresh_bars': 0}, {'min_bars': 60.5}, {'min_score': 'x'}, {'direction_votes': 2.5},
                        {'stop_atr': True}, [1]):
                p.write_text(json.dumps(bad))
                self.assertEqual(run_eval(['--batch', '/dev/null', '--params', str(p)], capture_output=True).returncode,
                                 2, bad)
            p.write_text(json.dumps({'sip': {'not': 'checked here'}}))   # the run's block: kept, not used
            self.assertEqual(run_eval(['--batch', '/dev/null', '--params', str(p)], capture_output=True).returncode, 0)

    def test_defaults_and_usage(self):
        done = run_eval(['--defaults'], capture_output=True, text=True, check=True)
        d = json.loads(done.stdout)
        self.assertEqual((d['version'], d['fresh_bars'], d['min_score'], d['min_bars'], d['direction_votes']),
                         (0, 5, 50.0, 60, 2))
        self.assertEqual(d['volume_steps'][0], [4.0, 25.0])
        self.assertEqual(run_eval([], capture_output=True).returncode, 64)
        self.assertEqual(run_eval(['--nope'], capture_output=True).returncode, 64)
        self.assertEqual(run_eval(['--core', 'a/b', '--once'], capture_output=True).returncode, 64)


@unittest.skipUnless(prod_bin.built('osa_core_eval'), f'osa_prod not built ({CPP_EVAL})')
class CppParity(unittest.TestCase):
    """osa_prod's C++ evaluator (the production twin) against the Python evaluator: every field of every row, the
    refusals and the defaults."""

    def test_rows_equal(self):
        items = [{'t': t, 'bars': engine.bars_rows(df), 'inputs': engine.inputs_entry(info, nw)}
                 for t, df, info, nw in cases()]
        items.append({'t': 'SHORT', 'bars': engine.bars_rows(history(1, 40)), 'inputs': {}})
        py = {r['Ticker']: r for r in engine.run_batch(items)}
        cpp = {r['Ticker']: r for r in engine.run_batch(items, binary=CPP_EVAL)}
        self.assertEqual(set(py), set(cpp))
        bad = {t: engine.compare(cpp[t], py[t], fields=sorted(set(cpp[t]) | set(py[t]))) for t in cpp}
        bad = {t: d for t, d in bad.items() if d}
        self.assertEqual(bad, {}, f'{len(bad)} of {len(cpp)} rows differ')

    def test_params_and_defaults_equal(self):
        cpp = subprocess.run([str(CPP_EVAL), '--defaults'], capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(run_eval(['--defaults'], capture_output=True, text=True).stdout), json.loads(cpp))
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'params.json'
            for doc in ({'volume_steps': [[1, 5], [2, 10]]}, {'fresh_bars': 0}, {'min_bars': 60.5}, {'x': 1},
                        {'direction_votes': 2.5}, {'stop_atr': True}, [1], {'version': 3, 'move_steps': [[0, 1]]}):
                p.write_text(json.dumps(doc))
                a = subprocess.run([str(CPP_EVAL), '--batch', '/dev/null', '--params', str(p)], capture_output=True)
                b = run_eval(['--batch', '/dev/null', '--params', str(p)], capture_output=True)
                self.assertEqual(a.returncode, b.returncode, doc)


def feed_line(t, day, o, h, l, c, v, final=1):
    return json.dumps({'k': 'd', 's': t, 'd': day, 'o': o, 'h': h, 'l': l, 'c': c, 'v': v, 'f': final}) + '\n'


class ParityReport(unittest.TestCase):
    """engine.parity_report on the same inputs: the run's rows against the evaluator's batch on the bars, profile and
    news the run scored on (pipeline.ANALYSIS_INPUTS). A resident row scored on other bars (the live reports' ADX /
    RSI drift from float32 vendor prices, a Low_52W from a bar the run's history lacks) or older news is classified,
    not counted as a model mismatch; a real model difference still is."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.old = os.environ.get('OSAvar')
        self.old_dev = os.environ.get('OSA_DEV_DATA')
        os.environ['OSAvar'] = str(self.tmp / 'var')
        os.environ['OSA_DEV_DATA'] = str(self.tmp / 'dev')     # DEV's engine folder (12/04/2026)
        self.settings = Settings()
        self.cases = [c for c in cases() if len(c[1]) >= 120][:8]
        self.inputs = {t: (df, info, nw) for t, df, info, nw in self.cases}
        self.run_rows = [engine.python_row(t, df, info, nw, self.settings) for t, df, info, nw in self.cases]

    def tearDown(self):
        for k, v in (('OSAvar', self.old), ('OSA_DEV_DATA', self.old_dev)):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def resident(self, other_bars=(), other_news=()):
        items = []
        for t, df, info, nw in self.cases:
            if t in other_bars:
                df = df.copy()
                old = df.index[:-25]                        # the store's history: float32 vendor prices
                for c in ('Open', 'High', 'Low', 'Close'):
                    df.loc[old, c] = df.loc[old, c].astype(np.float32).astype(float)
                df.iloc[-60, df.columns.get_loc('Low')] *= 0.97     # and an old bar the run's vendor has higher
            if t in other_news:
                nw = pd.concat([nw, pd.DataFrame({'Tags': ['Earnings'], 'Detail': ['A newer headline']})])
            items.append({'t': t, 'bars': engine.bars_rows(df), 'inputs': engine.inputs_entry(info, nw)})
        rows = engine.run_batch(items)
        d = engine.engine_dir('main')
        d.mkdir(parents=True, exist_ok=True)
        (d / 'rows.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows if 'error' not in r))

    def test_other_bars_and_news_are_not_model_mismatches(self):
        t = [c[0] for c in self.cases]
        self.resident(other_bars=t[:2], other_news=t[2:3])
        rep = engine.parity_report(self.run_rows, 'main', self.tmp / 'out', 'X', analysis_inputs=self.inputs)
        self.assertEqual(rep['basis'], 'same_inputs')
        self.assertEqual((rep['checked'], rep['matched']), (len(t), len(t)), rep['diffs'])
        self.assertEqual(set(rep['bars']), set(t[:2]))
        self.assertEqual(rep['bars_differ'], 2)
        self.assertEqual(set(rep['inputs']), {t[2]})
        self.assertEqual(rep['resident']['checked'], len(t) - 1)
        self.assertEqual(rep['resident']['matched'], len(t) - 3)
        self.assertTrue((self.tmp / 'out' / 'engine_parity_X.json').exists())

    def test_a_model_difference_is_still_a_mismatch(self):
        self.resident()
        rows = [dict(r) for r in self.run_rows]
        rows[0]['RSI_14'] += 0.5                    # as if the C++ evaluator scored RSI another way
        rep = engine.parity_report(rows, 'main', None, 'X', analysis_inputs=self.inputs)
        self.assertEqual(rep['checked'] - rep['matched'], 1)
        self.assertEqual([f for f, _, _ in rep['diffs'][rows[0]['Ticker']]], ['RSI_14'])
        self.assertEqual(rep['bars'], {})
        self.assertEqual(rep['resident']['checked'] - rep['resident']['matched'], 1)

    def test_without_inputs_the_resident_comparison(self):
        t = [c[0] for c in self.cases]
        self.resident(other_bars=t[:1])
        rep = engine.parity_report(self.run_rows, 'main', None, 'X')
        self.assertEqual(rep['basis'], 'resident')
        self.assertEqual(rep['checked'] - rep['matched'], 1)
        rep = engine.parity_report(self.run_rows, 'main', None, 'X', analysis_inputs=self.inputs,
                                   binary=self.tmp / 'missing')
        self.assertEqual(rep['basis'], 'resident')
        self.assertIn('not built', rep['same_inputs_error'])


@unittest.skipUnless(MARKET.exists(), 'cpp/bin/osa_market not built (nor osa_prod\'s)')
class StoreAndEngine(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data, self.var = self.tmp / 'data', self.tmp / 'var'
        self.eng = self.tmp / 'dev' / 'var' / 'osa_core_engine'     # DEV's engine folder (12/04/2026)
        self.env = dict(os.environ, OSA_DATA=str(self.data), OSAvar=str(self.var), OSA_DEV_DATA=str(self.tmp / 'dev'),
                        TZ='America/New_York')
        self.env.pop('OSA_CORE_ENGINE_DIR', None)
        self.today = time.strftime('%Y-%m-%d')
        self.feed = self.data / 'market' / 'feed' / self.today
        self.feed.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def market(self, *args):
        return subprocess.run([str(MARKET), *args, '--no-sync'], env=self.env, capture_output=True, text=True,
                              timeout=60)

    def write_feed(self, frames: dict, final_last=True):
        with open(self.feed / 'bars.jsonl', 'a') as f:
            for t, df in frames.items():
                for i, (ix, r) in enumerate(zip(df.index, df.itertuples())):
                    last = i == len(df) - 1
                    f.write(feed_line(t, ix.strftime('%Y-%m-%d'), r.Open, r.High, r.Low, r.Close, r.Volume,
                                      1 if (final_last or not last) else 0))

    def write_inputs(self, entries: dict):
        d = self.data / 'market' / 'inputs'
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / '.inputs.tmp'
        tmp.write_text(json.dumps({'updated': 'test', 'symbols': entries}))
        os.replace(tmp, d / 'inputs.json')

    def export(self, tickers):
        out = self.market('--export', '--tickers', ','.join(tickers))
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = [json.loads(x) for x in out.stdout.splitlines()]
        return lines[0], {x['t']: x['bars'] for x in lines[1:]}

    def test_store_round_trip_and_upserts(self):
        a, b = history(1, 120), history(2, 80)
        self.write_feed({'AAA': a, 'BBB': b}, final_last=False)
        r = self.market('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        head, got = self.export(['AAA', 'BBB'])
        self.assertEqual(head['records'], 200)
        self.assertEqual(len(got['AAA']), 120)
        self.assertEqual(got['AAA'][-1][6], 0)                       # provisional
        self.assertAlmostEqual(got['BBB'][5][4], float(b['Close'].iloc[5]))
        # a newer provisional version, then the final bar, then a stale provisional copy
        day = a.index[-1].strftime('%Y-%m-%d')
        with open(self.feed / 'bars.jsonl', 'a') as f:
            f.write(feed_line('AAA', day, 1, 2, 0.5, 1.5, 10, 0))
            f.write(feed_line('AAA', day, 1, 2.5, 0.5, 2.0, 20, 1))
            f.write(feed_line('AAA', day, 1, 2, 0.5, 1.6, 11, 0))
        self.assertEqual(self.market('--once').returncode, 0)
        head, got = self.export(['AAA'])
        self.assertEqual(head['records'], 200)                       # updated in place, nothing added
        self.assertEqual(got['AAA'][-1][1:], [1, 2.5, 0.5, 2.0, 20, 1])
        # replay from scratch gives the same store
        self.assertEqual(self.market('--rebuild').returncode, 0)
        head2, got2 = self.export(['AAA', 'BBB'])
        self.assertEqual(head2['records'], 200)
        self.assertEqual(got2['AAA'], got['AAA'])

    def test_evaluator_once_follow_reload_stop(self):
        frames = {f'S{i}': history(30 + i, 252, KINDS[i % len(KINDS)]) for i in range(12)}
        infos = {t: (INFOS[i % 4], news(NEWS[i % 4])) for i, t in enumerate(frames)}
        self.write_feed(frames)
        self.assertEqual(self.market('--once').returncode, 0)
        self.write_inputs({t: engine.inputs_entry(*infos[t]) for t in frames})
        once = run_eval(['--core', 'main', '--once', '--market', str(MARKET)], env=self.env, capture_output=True,
                        text=True, timeout=120)
        self.assertEqual(once.returncode, 0, once.stderr)
        rows_path = self.eng / 'main' / 'rows.jsonl'
        rows = {json.loads(x)['Ticker']: json.loads(x) for x in rows_path.read_text().splitlines()}
        settings = Settings()
        for t, df in frames.items():
            self.assertEqual(engine.compare(engine.python_row(t, df, *infos[t], settings), rows[t]), [], t)

        # resident: a new bar and a params change are picked up without a restart; SIGTERM stops it fast
        proc = subprocess.Popen(EVAL + ['--core', 'main', '--follow', '--max-wait', '30', '--market', str(MARKET)],
                                cwd=EVAL_CWD, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            status = self.eng / 'main' / 'status.json'
            self.wait_for(lambda: status.exists() and json.loads(status.read_text()).get('pass', 0) >= 1)
            hb = self.eng / 'main' / 'heartbeat'
            self.wait_for(lambda: int(hb.read_text().split()[1]) == proc.pid           # its own first pass
                          and json.loads(status.read_text()).get('pid') == proc.pid)
            first = json.loads(status.read_text())['pass']
            second = run_eval(['--core', 'main', '--once', '--market', str(MARKET)], env=self.env,
                              capture_output=True, text=True, timeout=60)
            self.assertEqual(second.returncode, 3, second.stderr)          # one evaluator per core (engine.lock)
            t0 = 'S0'
            last = frames[t0].index[-1] + pd.offsets.BDay(1)
            with open(self.feed / 'bars.jsonl', 'a') as f:
                f.write(feed_line(t0, last.strftime('%Y-%m-%d'), 30, 40, 29, 39, 9e6, 0))
            self.assertEqual(self.market('--once').returncode, 0)
            self.wait_for(lambda: json.loads(status.read_text())['pass'] > first)
            rows = {json.loads(x)['Ticker']: json.loads(x) for x in rows_path.read_text().splitlines()}
            self.assertEqual(rows[t0]['As_Of'], last.strftime('%Y-%m-%d'))
            self.assertFalse(rows[t0]['Engine_Bar_Final'])
            params = self.eng / 'main' / 'params.json'
            params.write_text(json.dumps({'version': 7, 'move_steps': [[0, 1]]}))
            self.wait_for(lambda: json.loads(status.read_text()).get('params_version') == 7
                          and json.loads(status.read_text()).get('complete'))
            rows = {json.loads(x)['Ticker']: json.loads(x) for x in rows_path.read_text().splitlines()}
            self.assertTrue(all(r['Score_Move'] == 1 for r in rows.values()))
            params.write_text('{not json')
            self.wait_for(lambda: json.loads(status.read_text()).get('params_error'))
            self.assertEqual(json.loads(status.read_text())['params_version'], 7)     # the last good ones stay
            t = time.time()
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=5)
            self.assertLess(time.time() - t, 1.5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_evaluator_wakes_on_a_gxrepl_swap_of_its_store(self):
        """11/13/2026 (gxrepl F7 review round 3, 5a): the resident evaluator keeps the store's commit.bin mapped to
        wake on new bars. A gxrepl swap replaces the store's files and leaves the old commit block odd for good: it
        maps the new one and wakes ("new bars") at the swap's generation, not only on its --max-wait timer (before:
        the old mapping stayed odd, so only the timer woke it)."""
        import sys as _sys
        _sys.path.insert(0, str(CPP.parent / 'osa_ingest'))
        import gxrepl_swap_test as sw
        frames = {f'S{i}': history(30 + i, 252, KINDS[i % len(KINDS)]) for i in range(4)}
        infos = {t: (INFOS[i % 4], news(NEWS[i % 4])) for i, t in enumerate(frames)}
        self.write_feed(frames)
        self.assertEqual(self.market('--once').returncode, 0)
        self.write_inputs({t: engine.inputs_entry(*infos[t]) for t in frames})
        proc = subprocess.Popen(EVAL + ['--core', 'main', '--follow', '--max-wait', '60', '--market', str(MARKET)],
                                cwd=EVAL_CWD, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            status = self.eng / 'main' / 'status.json'
            self.wait_for(lambda: status.exists() and json.loads(status.read_text()).get('pass', 0) >= 1)
            first = json.loads(status.read_text())
            stores = sorted(self.var.rglob('bars.gxd'), key=lambda x: x.stat().st_size)
            d = str(stores[-1].parent)
            sw.swap_in(d)
            t = time.time()
            while time.time() - t < 15:
                cur = json.loads(status.read_text())
                if cur.get('pass', 0) > first['pass']:
                    break
                time.sleep(0.2)
            cur = json.loads(status.read_text())
            self.assertGreater(cur.get('pass', 0), first['pass'], 'no pass within 15 s of the swap (timer only?)')
            self.assertEqual(cur['store_generation'], first['store_generation'] + 2, cur)
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=10)

    def wait_for(self, cond, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if cond():
                    return
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(0.1)
        self.fail('timed out')



@unittest.skipUnless(MARKET.exists(), 'cpp/bin/osa_market not built (nor osa_prod\'s)')
class EngineScript(unittest.TestCase):
    """automate/osa_core_engine.sh runs the Python evaluator: start / status / params --check --set / swap /
    rollback / stop of one core in a sandbox data root (the store written by osa_market --once). DEV (12/04/2026):
    the engine's state and logs are in DEV's root ($OSA_DEV_DATA/var/osa_core_engine, $OSA_DEV_DATA/logs), the main
    root is only read (a snapshot of it is the same after), production's params seed DEV's, and the feeder and the
    store writer start only when the data flags name this repo."""

    def test_start_params_swap_stop(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            data, dev = tmp / 'data', tmp / 'dev'
            env = dict(os.environ, OSAdata=str(data), OSAvar=str(data / 'var'), OSAlogs=str(data / 'logs'),
                       OSA_DATA=str(data), OSA_DEV_DATA=str(dev), OSA_CPP_HOME=str(MARKET.parent.parent),
                       OSA_DATA_UPDATER='osa_public', OSA_PROC_ASK='off', HOME=str(tmp), TZ='America/New_York')
            for k in ('OSA_CORE_EVAL', 'OSA_CORE_ENGINE_DIR', 'OSA_CORE_MAIN_DATA', 'OSA_FLAGS_DIR', 'OSAetc',
                      'OSAproc', 'OSAdb', 'OSA_PUBLIC_REPO', 'OSA_PYTHON_HOME', 'OSA_BASH_HOME'):
                env.pop(k, None)
            # the flags: production downloads and writes market/ and var/ (the feeder and the store writer skip)
            (data / 'flags' / 'writers').mkdir(parents=True)
            (data / 'flags' / 'primary_download').write_text('osa_prod\n')
            for folder in ('market', 'var'):
                (data / 'flags' / 'writers' / folder).write_text('osa_prod\n')
            prod_params = data / 'var' / 'osa_core_engine' / 'main' / 'params.json'
            prod_params.parent.mkdir(parents=True)
            prod_params.write_text(json.dumps({'version': 3, 'comment': "production's"}))
            feed = data / 'market' / 'feed' / time.strftime('%Y-%m-%d')
            feed.mkdir(parents=True)
            frames = {f'S{i}': history(60 + i, 252) for i in range(4)}
            with open(feed / 'bars.jsonl', 'w') as f:
                for t, df in frames.items():
                    for ix, r in zip(df.index, df.itertuples()):
                        f.write(feed_line(t, ix.strftime('%Y-%m-%d'), r.Open, r.High, r.Low, r.Close, r.Volume))
            (data / 'market' / 'inputs').mkdir(parents=True)
            (data / 'market' / 'inputs' / 'inputs.json').write_text(json.dumps(
                {'updated': 't', 'symbols': {**{t: engine.inputs_entry(INFOS[1], news('tagged')) for t in frames},
                                             'NOBARS': {}}}))
            self.assertEqual(subprocess.run([str(MARKET), '--once', '--no-sync'], env=env, capture_output=True,
                                            timeout=120).returncode, 0)
            script = str(HERE.parents[2] / 'automate' / 'osa_core_engine.sh')

            def sh(*args):
                return subprocess.run(['bash', script, *args], env=env, capture_output=True, text=True, timeout=120)

            def snapshot(root):     # every file and folder of the main root (the data gate's own log aside:
                out = {}            # flags/.state, flags/data_updates.log and so the flags folder's mtime)
                for q in sorted(root.rglob('*')):
                    rel = str(q.relative_to(root))
                    if rel.startswith('flags/.state') or rel in ('flags', 'flags/data_updates.log'):
                        continue
                    out[rel] = (q.is_dir(), q.stat().st_mtime_ns, None if q.is_dir() else q.read_bytes())
                return out
            # the main root's folders the shared environment script makes (bash/env/make_osa_dirs.sh), as on a node
            subprocess.run(['bash', '-c', 'source "$1" > /dev/null', '-', str(HERE.parents[2] / 'bash' / 'env' /
                                                                                 'set_vars.sh')], env=env, check=True)
            before = snapshot(data)
            eng = dev / 'var' / 'osa_core_engine' / 'main'
            try:
                out = sh('start', 'all').stdout
                self.assertIn('main: started', out)
                self.assertIn('feed: skipped, not run by this repo: osa_core_engine_feed: not run by osa_public: '
                              'primary download is osa_prod', out)
                self.assertIn('market: skipped, not run by this repo: osa_core_engine_market: not run by osa_public: '
                              'var is written by osa_prod', out)
                self.assertIn("params copied from production's", out)
                self.assertEqual(json.loads((eng / 'params.json').read_text())['version'], 3)
                self.assertEqual(sh('ensure').returncode, 0)            # a refused job is a skip, not an error
                self.assertIn('skipped', (dev / 'logs' / 'osa_core_engine.log').read_text())
                status = eng / 'status.json'
                end = time.time() + 60
                while time.time() < end and not (status.exists() and json.loads(status.read_text()).get('complete')):
                    time.sleep(0.2)
                st = json.loads(status.read_text())
                self.assertEqual((st['rows'], st['no_bars'], st['failed']), (4, 1, 0), st)
                rows = {json.loads(x)['Ticker']: json.loads(x) for x in (eng / 'rows.jsonl').read_text().splitlines()}
                for t, df in frames.items():
                    self.assertEqual(engine.compare(engine.python_row(t, df, INFOS[1], news('tagged'), Settings()),
                                                    rows[t]), [], t)
                self.assertIn('osa_core_eval.sh', sh('status').stdout)
                good, bad = tmp / 'good.json', tmp / 'bad.json'
                good.write_text(json.dumps({'version': 4, 'min_score': 0}))
                bad.write_text(json.dumps({'fresh_bars': 0}))
                self.assertEqual(sh('params', 'main', '--check', str(good)).returncode, 0)
                self.assertEqual(sh('params', 'main', '--set', str(bad)).returncode, 2)
                self.assertEqual(sh('params', 'main', '--set', str(good)).returncode, 0)
                end = time.time() + 60
                while time.time() < end and json.loads(status.read_text()).get('params_version') != 4:
                    time.sleep(0.2)
                self.assertEqual(json.loads(status.read_text())['params_version'], 4)
                swap = sh('swap', 'main', str(HERE.parents[2] / 'automate' / 'osa_core_eval.sh'))
                self.assertEqual(swap.returncode, 0, swap.stdout + swap.stderr)
                self.assertIn('0 differ', swap.stdout)
                self.assertEqual(sh('rollback', 'main').returncode, 0)
            finally:
                out = sh('stop', 'all').stdout
            self.assertIn('main: stopped', out)
            self.assertTrue((dev / 'logs' / 'osa_core_engine_main.log').exists())
            self.assertTrue((dev / 'var' / 'osa_core_engine' / 'run').is_dir())
            after = snapshot(data)
            changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
            self.assertEqual(changed, [])               # nothing new, changed or removed under the main root
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_flags_allow_the_feed_and_the_writer(self):
        """flags naming osa_public: the feeder and the store writer start (their logs in DEV's root); a missing
        osa_market is an ERROR of that process only."""
        tmp = Path(tempfile.mkdtemp())
        try:
            data, dev = tmp / 'data', tmp / 'dev'
            fake = tmp / 'fakecpp'
            (fake / 'bin').mkdir(parents=True)
            env = dict(os.environ, OSAdata=str(data), OSAvar=str(data / 'var'), OSAlogs=str(data / 'logs'),
                       OSA_DATA=str(data), OSA_DEV_DATA=str(dev), OSA_CPP_HOME=str(fake), OSA_PYTHON='false',
                       OSA_DATA_UPDATER='osa_public', OSA_PROC_ASK='off', HOME=str(tmp), TZ='America/New_York')
            for k in ('OSA_CORE_ENGINE_DIR', 'OSA_CORE_MAIN_DATA', 'OSA_FLAGS_DIR', 'OSAetc', 'OSAproc', 'OSAdb',
                      'OSA_PUBLIC_REPO', 'OSA_PYTHON_HOME', 'OSA_BASH_HOME'):
                env.pop(k, None)
            (data / 'flags' / 'writers').mkdir(parents=True)
            (data / 'flags' / 'primary_download').write_text('osa_public\n')
            for folder in ('market', 'var'):
                (data / 'flags' / 'writers' / folder).write_text('osa_prod osa_public\n')
            script = str(HERE.parents[2] / 'automate' / 'osa_core_engine.sh')
            r = subprocess.run(['bash', script, 'start', 'feed', 'market'], env=env, capture_output=True, text=True,
                               timeout=60)
            self.assertNotIn('skipped', r.stdout)
            self.assertIn('ERROR - feed exited at start', r.stdout)     # OSA_PYTHON=false: tried, then exited
            self.assertIn('osa_market not built', r.stdout)
            self.assertTrue((dev / 'logs' / 'osa_core_engine_feed.log').exists())
            self.assertEqual(list((data / 'logs').glob('osa_core_engine*')), [])
            self.assertFalse((data / 'var' / 'osa_core_engine').exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class EngineSwapGuard(unittest.TestCase):
    """12/04/2026: in DEV `osa_core_engine.sh swap CORE PROGRAM` takes only the Python evaluator (a script that runs
    osa_sip.osa_core_eval, which keeps its state in OSA_CORE_ENGINE_DIR, DEV's engine). A compiled evaluator (osa_prod's
    C++ osa_core_eval ignores OSA_CORE_ENGINE_DIR and would write the main root's var) or a script that starts one is
    refused before anything runs: one line, exit 64. A snapshot of the main root is the same after."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data, self.dev = self.tmp / 'data', self.tmp / 'dev'
        # a stand-in python3 for the evaluator: --once writes the trial's rows, --follow stays up until stopped (its
        # cmdline keeps osa_sip.osa_core_eval, so stop finds it)
        self.fakepy = self.tmp / 'fakepy'
        self.fakepy.write_text('#!/bin/bash\ntrap \'kill $c 2> /dev/null; exit 0\' TERM\n'
                               'while [ $# -gt 0 ]; do [ "$1" == "--output" ] && out=$2; '
                               '[ "$1" == "--follow" ] && { sleep 60 & c=$!; wait; exit 0; }; shift; done\n'
                               '[ -n "${out}" ] && mkdir -p "${out}" && : > "${out}/rows.jsonl"; exit 0\n')
        self.fakepy.chmod(0o755)
        self.env = dict(os.environ, OSAdata=str(self.data), OSAvar=str(self.data / 'var'),
                        OSAlogs=str(self.data / 'logs'), OSA_DATA=str(self.data), OSA_DEV_DATA=str(self.dev),
                        OSA_PYTHON=str(self.fakepy), OSA_PYTHON_HOME=str(HERE.parents[1]), OSA_DATA_UPDATER='osa_public',
                        OSA_PROC_ASK='off', HOME=str(self.tmp), TZ='America/New_York')
        for k in ('OSA_CORE_EVAL', 'OSA_CORE_ENGINE_DIR', 'OSA_CORE_MAIN_DATA', 'OSA_FLAGS_DIR', 'OSAetc', 'OSAproc',
                  'OSAdb', 'OSA_PUBLIC_REPO', 'OSA_BASH_HOME'):
            self.env.pop(k, None)
        (self.data / 'flags' / 'writers').mkdir(parents=True)
        (self.data / 'flags' / 'primary_download').write_text('osa_prod\n')
        subprocess.run(['bash', '-c', 'source "$1" > /dev/null', '-', str(HERE.parents[2] / 'bash/env/set_vars.sh')],
                       env=self.env, check=True)        # the main root's folders, as on a node
        self.script = str(HERE.parents[2] / 'automate' / 'osa_core_engine.sh')

    def tearDown(self):
        subprocess.run(['bash', self.script, 'stop', 'all'], env=self.env, capture_output=True, timeout=60)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sh(self, *args):
        return subprocess.run(['bash', self.script, *args], env=self.env, capture_output=True, text=True, timeout=120)

    def snapshot(self):
        return {str(q.relative_to(self.data)): (q.is_dir(), q.stat().st_mtime_ns, None if q.is_dir() else q.read_bytes())
                for q in sorted(self.data.rglob('*')) if not str(q.relative_to(self.data)).startswith('flags')}

    def test_a_compiled_evaluator_is_refused(self):
        compiled = self.tmp / 'osa_core_eval'
        shutil.copy('/bin/true', compiled)                     # an ELF program, as osa_prod's cpp/bin/osa_core_eval
        wrapper = self.tmp / 'cpp_wrapper.sh'                   # a script that starts the C++ one
        wrapper.write_text('#!/bin/bash\nexec /r/osa_prod/cpp/bin/osa_core_eval "$@"\n')
        wrapper.chmod(0o755)
        before = self.snapshot()
        for cand in (compiled, wrapper):
            r = self.sh('swap', 'main', str(cand))
            self.assertEqual(r.returncode, 64, r.stdout + r.stderr)
            lines = r.stdout.strip().splitlines()
            self.assertEqual(len(lines), 1, r.stdout)
            self.assertTrue(lines[0].startswith(f'ERROR - swap main: {cand} is not the Python evaluator'), lines[0])
            self.assertIn('ignores OSA_CORE_ENGINE_DIR and would write the main root; nothing changed', lines[0])
        engine_dir = self.dev / 'var' / 'osa_core_engine'
        self.assertEqual(list(engine_dir.glob('.swap_*')), [])     # no trial pass was run
        self.assertFalse((engine_dir / 'main' / 'bin').exists())
        self.assertEqual(self.snapshot(), before)

    def test_the_python_evaluator_is_accepted(self):
        before = self.snapshot()
        copy = self.tmp / 'candidate' / 'osa_core_eval.sh'        # a copy of the Python evaluator's script
        copy.parent.mkdir()
        shutil.copy(HERE.parents[2] / 'automate' / 'osa_core_eval.sh', copy)
        for cand in (HERE.parents[2] / 'automate' / 'osa_core_eval.sh', copy):
            r = self.sh('swap', 'main', str(cand))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('main: swapped', r.stdout)
            self.assertTrue((self.dev / 'var' / 'osa_core_engine' / 'main' / 'bin' / 'osa_core_eval').is_file())
        self.assertEqual(self.sh('rollback', 'main').returncode, 0)
        self.sh('stop', 'all')
        self.assertEqual(self.snapshot(), before)               # nothing new or changed under the main root


if __name__ == '__main__':
    unittest.main()


class FakeIntraday:
    """history_many for the feeder: 5 minute bars with extended hours from 04:00 ET; records each call."""

    def __init__(self, day: str, bars: int):
        self.day, self.bars, self.calls = day, bars, []

    def history_many(self, symbols, period=None, interval='1d', start=None, chunk=40, prepost=False):
        self.calls.append((tuple(symbols), period, interval, start, prepost))
        if interval == '1d':
            return {}
        idx = pd.date_range(f'{self.day} 04:00', periods=self.bars, freq='5min', tz='America/New_York')
        out = {}
        for k, s in enumerate(symbols):
            c = np.linspace(10, 11, self.bars) + k
            out[s] = pd.DataFrame({'Open': c, 'High': c + 0.1, 'Low': c - 0.1, 'Close': c,
                                   'Volume': np.arange(self.bars) * 100.0}, index=idx)
        return out


class MinuteFeed(unittest.TestCase):
    """market_feed.Feeder writes intraday bars ("k":"m"): the whole period first, then today, de-duplicated, the
    current bar provisional; the movers files add symbols; osa_market stores them and replaces a provisional one."""

    def setUp(self):
        from osa_sip import market_feed
        from osa_sip.config import Paths
        self.tmp = Path(tempfile.mkdtemp())
        self.paths = Paths(self.tmp / 'data')
        self.paths.reports.mkdir(parents=True)
        pd.DataFrame({'Ticker': ['AAA']}).to_csv(self.paths.reports / 'sip_candidates.csv', index=False)
        pd.DataFrame({'Ticker': ['BBB', 'AAA']}).to_csv(self.paths.reports / 'sip_movers_pre.csv', index=False)
        # today (ET): osa_market --once follows only today's and yesterday's feed days, so a fixed date ages out
        self.day = pd.Timestamp.now(tz='America/New_York').strftime('%Y-%m-%d')
        # 09:47 ET: bars 04:00 .. 09:45 are 70; the 09:45 bar is still open
        self.now = pd.Timestamp(f'{self.day} 09:47', tz='America/New_York').timestamp()
        self.provider = FakeIntraday(self.day, 70)
        self.feeder = market_feed.Feeder(self.paths, self.provider, Settings(), clock=lambda: self.now)
        self.feed = self.paths.root / 'market' / 'feed' / self.day / 'bars.jsonl'

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def lines(self):
        return [json.loads(x) for x in self.feed.read_text().splitlines() if '"k": "m"' in x]

    def test_minutes(self):
        self.assertEqual(self.feeder.symbols(), ['AAA', 'BBB', 'SPY', 'QQQ', 'SOXX'])   # + the index funds
        self.assertEqual(self.feeder.minutes(self.feeder.symbols()), 350)
        self.assertEqual(len(self.provider.calls), 1)                        # one bulk request for all five
        call = self.provider.calls[-1]
        self.assertEqual(call[1:], ('5d', '5m', None, True))                 # the whole period, extended hours
        got = self.lines()
        first = pd.Timestamp(f'{self.day} 04:00', tz='America/New_York').timestamp()
        self.assertEqual(got[0]['ts'], int(first))
        self.assertEqual([x['f'] for x in got if x['s'] == 'AAA'], [1] * 69 + [0])
        # the next poll asks from today, writes nothing that did not change
        self.assertEqual(self.feeder.minutes(['AAA', 'BBB']), 0)
        self.assertEqual(self.provider.calls[-1][1:], (None, '5m', self.day, True))
        # the open bar's interval ends: it is written again, final
        self.now += 5 * 60
        self.assertEqual(self.feeder.minutes(['AAA', 'BBB']), 2)
        self.assertTrue(all(x['f'] == 1 for x in self.lines()[-2:]))
        self.assertIn('minutes', self.feeder.poll(False))

    @unittest.skipUnless(MARKET.exists(), 'cpp/bin/osa_market not built')
    def test_store_minutes(self):
        self.feeder.minutes(['AAA'])
        var = self.tmp / 'var'
        env = dict(os.environ, OSA_DATA=str(self.paths.root), OSAvar=str(var), TZ='America/New_York')

        def market(*args):
            r = subprocess.run([str(MARKET), *args, '--no-sync'], env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout.splitlines()
        market('--once')
        rows = market('--dump', 'AAA', '--minute', self.day)
        self.assertEqual(len(rows), 70)
        self.assertTrue(rows[0].startswith(f'AAA {self.day} 04:00 '))
        self.assertTrue(rows[-1].endswith('(provisional)'))
        with open(self.feed, 'a') as f:                    # the open bar, then its final version
            f.write(json.dumps({'k': 'm', 's': 'AAA', 'ts': int(self.now) - 120, 'o': 1, 'h': 2, 'l': 0.5,
                                'c': 1.5, 'v': 7, 'f': 1}) + '\n')
        market('--once')
        rows = market('--dump', 'AAA', '--minute', self.day)
        self.assertEqual(len(rows), 70)
        self.assertIn('c 1.5000 v 7', rows[-1])
        self.assertFalse(rows[-1].endswith('(provisional)'))

    @unittest.skipUnless(MARKET.exists(), 'cpp/bin/osa_market not built')
    def test_bar_store_reader_follows_a_gxrepl_swap(self):
        """11/13/2026 (gxrepl F7 review round 2): a long-lived BarStore reader across a gxrepl swap of its store
        (new files, the old commit.bin left odd): it opens the store again and reads on."""
        import re
        import sys as _sys
        _sys.path.insert(0, str(CPP.parent / 'osa_ingest'))
        import gxrepl_swap_test as sw
        if not sw.probe():
            self.skipTest('no osa_day_reader_probe (a test tool: cmake --build B --target osa_day_reader_probe)')
        self.feeder.minutes(['AAA'])
        var = self.tmp / 'var'
        env = dict(os.environ, OSA_DATA=str(self.paths.root), OSAvar=str(var), TZ='America/New_York')
        r = subprocess.run([str(MARKET), '--once', '--no-sync'], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        stores = sorted(var.rglob('bars.gxd'), key=lambda x: x.stat().st_size)
        self.assertTrue(stores, 'no bar store')
        d = str(stores[-1].parent)                          # the minute store (the daily one is empty here)
        last = sw.read_across_a_swap(self, ['store', 'bars', d, os.path.basename(d)], d)
        m = re.match(r'tickers (\d+) last ok reopens (\d+)$', last)
        self.assertTrue(m and int(m.group(1)) > 0 and int(m.group(2)) >= 1, last)


class IndexBars(unittest.TestCase):
    """The feeder always adds the market index funds (settings.market_index_symbols, default SPY QQQ SOXX) to the
    same bulk bar requests, bars only (no inputs); OSA_MARKET_INDEX_SYMBOLS overrides or turns it off."""

    def setUp(self):
        from osa_sip import market_feed
        from osa_sip.config import Paths
        self.mf = market_feed
        self.tmp = Path(tempfile.mkdtemp())
        self.paths = Paths(self.tmp / 'data')
        self.paths.reports.mkdir(parents=True)
        pd.DataFrame({'Ticker': ['AAA', 'QQQ']}).to_csv(self.paths.reports / 'sip_candidates.csv', index=False)
        self.day = '2026-11-03'
        self.now = pd.Timestamp(f'{self.day} 09:47', tz='America/New_York').timestamp()
        self.old_env = os.environ.pop('OSA_MARKET_INDEX_SYMBOLS', None)

    def tearDown(self):
        if self.old_env is None:
            os.environ.pop('OSA_MARKET_INDEX_SYMBOLS', None)
        else:
            os.environ['OSA_MARKET_INDEX_SYMBOLS'] = self.old_env
        shutil.rmtree(self.tmp, ignore_errors=True)

    def feeder(self, settings=None):
        provider = FakeIntraday(self.day, 10)
        return self.mf.Feeder(self.paths, provider, settings or Settings(), clock=lambda: self.now), provider

    def test_default_index_same_requests(self):
        f, prov = self.feeder()
        syms = f.symbols()
        self.assertEqual(syms, ['AAA', 'QQQ', 'SPY', 'SOXX'])          # QQQ is listed already: once, in its place
        self.assertEqual(f.index_only, {'SPY', 'SOXX'})
        f.recent(syms)
        f.minutes(syms)
        self.assertEqual(len(prov.calls), 2)                           # one daily + one intraday request, as before
        self.assertEqual(set(prov.calls[0][0]), {'AAA', 'QQQ', 'SPY', 'SOXX'})
        feed = self.paths.root / 'market' / 'feed' / self.day / 'bars.jsonl'
        got = {json.loads(x)['s'] for x in feed.read_text().splitlines()}
        self.assertEqual(got, {'AAA', 'QQQ', 'SPY', 'SOXX'})

    def test_chunks_of_the_lists_unchanged(self):
        pd.DataFrame({'Ticker': ['T%03d' % i for i in range(200)]}).to_csv(
            self.paths.reports / 'sip_candidates.csv', index=False)
        f, prov = self.feeder()
        f.minutes(f.symbols())
        self.assertEqual(len(prov.calls), 2)                           # 200 list symbols, then the 3 index funds
        self.assertEqual(prov.calls[1][0], ('SPY', 'QQQ', 'SOXX'))

    def test_inputs_skip_index_only(self):
        f, prov = self.feeder()
        asked = []
        prov.ticker = lambda s: asked.append(s) or type('T', (), {'info': {}})()
        old = (self.mf.get_catalysts, self.mf.engine.inputs_entry)
        self.mf.get_catalysts = lambda *a, **k: ({}, None)
        self.mf.engine.inputs_entry = lambda info, news: {}
        try:
            self.assertEqual(f.inputs(f.symbols()), 2)
        finally:
            self.mf.get_catalysts, self.mf.engine.inputs_entry = old
        self.assertEqual(asked, ['AAA', 'QQQ'])                         # QQQ is a list symbol: its inputs too

    def test_param_and_env(self):
        s = Settings()
        s.market_index_symbols = ('spy',)
        f, _ = self.feeder(s)
        self.assertEqual(f.symbols(), ['AAA', 'QQQ', 'SPY'])
        os.environ['OSA_MARKET_INDEX_SYMBOLS'] = 'off'
        f, _ = self.feeder()
        self.assertEqual(f.symbols(), ['AAA', 'QQQ'])
        os.environ['OSA_MARKET_INDEX_SYMBOLS'] = 'DIA,SPY'
        f, _ = self.feeder()
        self.assertEqual(f.symbols(), ['AAA', 'QQQ', 'DIA', 'SPY'])


class RunBridge(unittest.TestCase):
    """OSA_SIP_ENGINE=shadow / use on a full SIP run with the test suite's fake market data: 'use' takes the
    engine's rows and gives the same candidates file as a run that scores everything itself."""

    def setUp(self):
        try:
            import matplotlib  # noqa: F401 - the run draws its charts
        except ImportError:
            self.skipTest('matplotlib not installed')
        self.tmp = Path(tempfile.mkdtemp())
        self.var = self.tmp / 'var'
        self.eng = self.tmp / 'dev' / 'var' / 'osa_core_engine'     # DEV's engine folder (12/04/2026)
        self.old = {k: os.environ.get(k) for k in ('OSAvar', 'OSA_SIP_ENGINE', 'OSA_SIP_ENGINE_CORE', 'OSA_CORE',
                                                   'OSA_DEV_DATA', 'OSA_CORE_ENGINE_DIR')}
        os.environ['OSAvar'] = str(self.var)
        os.environ['OSA_DEV_DATA'] = str(self.tmp / 'dev')
        os.environ.pop('OSA_CORE_ENGINE_DIR', None)
        os.environ.pop('OSA_CORE', None)
        os.environ.pop('OSA_SIP_ENGINE_CORE', None)

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_sip(self, name, engine_mode):
        from tests.test_osa_sip import run_cli
        os.environ['OSA_SIP_ENGINE'] = engine_mode
        data = self.tmp / name
        data.mkdir()
        run_cli(data, 'EXTRA')
        return data, pd.read_csv(data / 'screeners' / 'sip' / 'reports' / 'sip_candidates.csv')

    def engine_rows(self, tickers, other_bars=()):
        from tests.test_osa_sip import FakeProvider, fake_history
        FakeTicker = FakeProvider().ticker
        from osa_sip.catalysts import get_catalysts
        items = []
        for t in tickers:
            df = fake_history(t)
            if t in other_bars:                 # the engine's store had an older poll of the forming bar
                df = df.copy()
                df.iloc[-1, df.columns.get_loc('Volume')] *= 0.9
            news, _ = get_catalysts(FakeTicker(t), 'America/New_York', Settings().news_days, 0, analyst=False,
                                    calendar=False)
            items.append({'t': t, 'bars': engine.bars_rows(df), 'inputs': engine.inputs_entry(FakeTicker(t).info, news)})
        rows = engine.run_batch(items)
        d = self.eng / 'main'
        d.mkdir(parents=True, exist_ok=True)
        (d / 'rows.jsonl').write_text(''.join(json.dumps(dict(r, Engine_Core='main')) + '\n' for r in rows
                                              if 'error' not in r))

    def test_shadow_then_use(self):
        _, base = self.run_sip('off', 'off')
        self.engine_rows(list(base['Ticker']))
        data, shadow = self.run_sip('shadow', 'shadow')
        rep = json.loads(next((data / 'screeners' / 'sip' / 'engine').glob('engine_parity_*.json')).read_text())
        self.assertEqual(rep['skipped'], 0)
        self.assertGreaterEqual(rep['checked'], 5)
        self.assertEqual(rep['matched'], rep['checked'], rep['diffs'])
        self.assertTrue((self.eng / 'main' / 'params.json').exists())   # written from settings, in DEV's engine
        self.assertFalse((self.var / 'osa_core_engine').exists())       # never in the main root's var
        data, used = self.run_sip('use', 'use')
        self.assertIn('Engine', used.columns)
        self.assertGreaterEqual(used['Engine'].notna().sum(), 5)
        cols = [c for c in base.columns if c not in ('News_Age_Min',)]
        a = base[cols].set_index('Ticker').sort_index()
        b = used[cols].set_index('Ticker').sort_index()
        pd.testing.assert_frame_equal(a, b, check_exact=False, rtol=1e-9, check_dtype=False)

    def test_use_scores_here_when_the_engine_had_other_bars(self):
        _, base = self.run_sip('off', 'off')
        tickers = list(base['Ticker'])
        stale = tickers[:2]
        self.engine_rows(tickers, other_bars=stale)
        data, used = self.run_sip('use', 'use')
        taken = set(used.loc[used['Engine'].notna(), 'Ticker'])
        self.assertFalse(taken & set(stale), taken)                  # scored here, on the run's own bars
        self.assertGreaterEqual(len(taken), 3)
        cols = [c for c in base.columns if c not in ('News_Age_Min',)]
        a = base[cols].set_index('Ticker').sort_index()
        b = used[cols].set_index('Ticker').sort_index()
        pd.testing.assert_frame_equal(a, b, check_exact=False, rtol=1e-9, check_dtype=False)
