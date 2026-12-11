# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The C++ SIP run (cpp/bin/osa_sip_run, docs/automation/osa_sip_run_cpp.md) against the Python run, stage by stage, on
run inputs folders written by run_inputs.py:

  - score: rows.jsonl / failed.json equal pipeline.analyze_ticker on a synthetic snapshot (naive and tz-aware daily
    bars, a profile, a profile error, news with APIs and ratings and a halt notice, too few bars, a history error,
    Company from the screener, gainer / news hot / requested sources, a TAM report link) field by field;
  - select: the analyzed symbols equal pipeline.select_symbols (stable gainers sort) for requested tickers, a seed
    list, gainers in and out of the universe, NaN and tied changes, the news hot list (rating_after over rating,
    down ratings left out, news_hot off), empty screens, and CSV fields with commas, quotes and line breaks.
Needs cpp/bin/osa_sip_run (skipped without it): cmake --build cpp/build --target osa_sip_run
"""

import datetime
import json
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import daytrade, run_inputs  # noqa: E402
from osa_sip.pipeline import select_symbols  # noqa: E402
from osa_sip.report_movers import session_phase  # noqa: E402

from osa_sip import prod_bin  # noqa: E402
BINARY = prod_bin.prod_bin('osa_sip_run')

from tests import cpp_built  # noqa: E402


def setUpModule():
    cpp_built.require(cpp_built.SIP_RUN)


def settings(**kw):
    base = {'source': 'auto', 'candidates': 5, 'daytrade_gainers': 4, 'news_hot': True}
    base.update(kw)
    return base


def universe(n=8):
    return pd.DataFrame({'Ticker': [f'U{i}' for i in range(n)],
                         'Company': ['Plain', 'Comma, Inc', 'Say "hi" Co', 'Line\nBreak'] * (n // 4) + ['X'] * (n % 4),
                         'Change': np.linspace(0.3, -0.1, n), 'Source': ['Finviz movers'] * n,
                         'Pre_Score': np.linspace(99, 50, n)})


def gainers():
    return pd.DataFrame({'Ticker': ['G1', 'U3', 'G2', 'G3', 'G4', 'G5', 'G6'],
                         'Change': [0.5, 0.9, np.nan, 0.2, 0.2, 0.2, 0.1],
                         'Source': ['Finviz gainers', 'Finviz gainers', None, 'Alpaca SIP gainers', None, '', 'x']})


HOT = [{'symbol': 'H1', 'rating': 'up_lot'}, {'symbol': 'H2', 'rating': 'up_lot', 'rating_after': 'down_lot'},
       {'symbol': 'H3', 'rating': 'up_little', 'rating_after': 'explode'}, {'symbol': 'U1', 'rating': 'explode'},
       {'symbol': 'H1', 'rating': 'explode'}, {'symbol': '', 'rating': 'explode'}, {'rating': 'explode'}]


def tier_off(mp=None) -> dict:
    """A model_params doc with the price tier off (sip.price_tier_max 0): the list fixtures trade around $10-$25."""
    mp = json.loads(json.dumps(mp or {}))
    mp.setdefault('sip', {}).setdefault('price_tier_max', 0)
    return mp


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_run)')
class Select(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def check(self, name, st, uni, gain, hot, tickers=(), now=datetime.datetime(2026, 11, 3, 8, 15)):
        inputs = run_inputs.write(self.tmp / name / 'in', now, 'x', now.strftime('%Y%m%d_%H%M%S'), list(tickers), st,
                                  uni, gain, hot, {})
        out = self.tmp / name / 'out'
        r = subprocess.run([str(BINARY), '--inputs', str(inputs), '--out', str(out)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads((out / 'selection.json').read_text())
        screened = {r['Ticker']: r for r in uni.to_dict(orient='records')} if not uni.empty else {}
        want = select_symbols(list(tickers), uni, gain, hot, screened, types.SimpleNamespace(**st), sort_kind='stable')
        self.assertEqual(got['symbols'], want, name)
        for t in want:
            gc = screened.get(t, {}).get('Gainer_Change')
            if gc is not None and gc == gc:
                self.assertAlmostEqual(got['entries'][t]['gainer_change'], gc, msg=f'{name} {t}')
            else:
                self.assertNotIn('gainer_change', got['entries'][t], f'{name} {t}')
        return got

    def test_cases(self):
        got = self.check('basic', settings(), universe(), gainers(), HOT, tickers=['REQ', 'U2'])
        self.assertEqual(got['phase'], 'pre')
        self.assertEqual(got['entries']['G4']['source'], 'Finviz gainers')         # empty Source in the screen
        self.assertEqual(got['added_news_hot'], ['H1', 'H3'])
        self.check('seed', settings(source='seed'), universe(), gainers(), HOT)
        self.check('no_gainers_setting', settings(daytrade_gainers=0), universe(), gainers(), HOT)
        self.check('news_hot_off', settings(news_hot=False), universe(), gainers(), [])
        self.check('empty_gainers', settings(), universe(), pd.DataFrame(), HOT)
        self.check('no_change_column', settings(), universe(), gainers().drop(columns=['Change']), HOT)
        self.check('empty_universe', settings(), pd.DataFrame(), gainers(), HOT, tickers=['REQ'])
        self.check('all', settings(candidates=100, daytrade_gainers=100), universe(13), gainers(), HOT)
        self.assertEqual(self.check('post', settings(), universe(), gainers(), [],
                                    now=datetime.datetime(2026, 11, 3, 16, 0))['phase'], 'post')
        self.assertEqual(self.check('regular', settings(), universe(), gainers(), [],
                                    now=datetime.datetime(2026, 11, 3, 9, 30))['phase'], 'regular')


def daily(seed, n, tz=None):
    rng = np.random.default_rng(seed)
    close = 10 * np.exp(np.cumsum(rng.normal(0.002, 0.03, n)))
    open_ = close * (1 + rng.normal(0, 0.01, n))
    high = np.maximum(open_, close) * 1.02
    low = np.minimum(open_, close) * 0.98
    idx = pd.bdate_range(end=datetime.date.today(), periods=n)
    if tz:
        idx = idx.tz_localize(tz)
    return pd.DataFrame({'Open': open_, 'High': high, 'Low': low, 'Close': close,
                         'Volume': rng.integers(1e5, 5e6, n).astype(float)}, index=idx)


def news_item(hours_ago, title, apis=(), rating=''):
    when = (pd.Timestamp.now(tz='UTC') - pd.Timedelta(hours=hours_ago)).strftime('%Y-%m-%dT%H:%M:%SZ')
    return {'content': {'title': title, 'pubDate': when, 'provider': {'displayName': 'Wire'}},
            'apis': list(apis), 'rating': rating}


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_run)')
class Score(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_rows_match_analyze_ticker(self):
        from osa_sip import run_parity
        from osa_sip.config import Paths
        from osa_sip.marketdata import DataError
        paths = Paths(self.tmp / 'data')
        (paths.all_stocks / 'U0').mkdir(parents=True)
        (paths.all_stocks / 'U0' / 'U0.html').write_text('x')
        now = datetime.datetime.now().replace(microsecond=123456)
        uni = pd.DataFrame({'Ticker': ['U0', 'U1', 'U2', 'U3', 'U4'],
                            'Company': ['Screen Co, "U0"', 'U1 Inc', '', 'U3 Ltd', 'U4'],
                            'Sector': ['Tech', '', 'Health', None, 'X'], 'Industry': ['Chips', 'Soft', '', '', ''],
                            'Change': [0.1, 0.05, 0.02, 0.01, 0.0], 'Source': ['Finviz movers'] * 4 + [None],
                            'Pre_Score': [99.5, 80.25, 70.0, np.nan, 50.0]})
        gain = pd.DataFrame({'Ticker': ['G0', 'U1'], 'Change': [0.8, 0.4], 'Source': ['Alpaca SIP gainers', 'x'],
                             'Company': ['Gainer Corp', 'U1 again']})
        hot = [{'symbol': 'H0', 'rating': 'explode'}]
        history = {}
        for i, (sym, n, tz) in enumerate([('U0', 260, None), ('U1', 252, 'America/New_York'), ('U2', 59, None),
                                          ('U4', 120, None), ('G0', 61, None), ('H0', 200, 'America/New_York'),
                                          ('REQ', 90, None)]):
            history[(sym, '1y', '1d', False)] = ('ok', daily(i, n, tz))
        history[('U3', '1y', '1d', False)] = ('error', DataError('U3: no data'))
        tf = {
            'U0': {'info': ('ok', {'floatShares': 8e6, 'shortPercentOfFloat': 0.3, 'sector': 'Technology',
                                   'earningsTimestamp': 1762200000}),
                   'news': ('ok', [news_item(2, 'U0 wins FDA approval', ['alpaca', 'finviz'], 'up_lot'),
                                   news_item(30, 'U0 trading halted', ['nasdaq_halts'], 'explode'),
                                   news_item(200, 'old news')])},
            'U1': {'info': ('error', DataError('no profile')), 'news': ('ok', [news_item(1, 'U1 halt resumption',
                                                                                         ['nasdaq_halts'], 'explode')])},
            'U4': {'info': ('ok', {'longName': 'Four Inc', 'earningsTimestampStart': 1762300000}),
                   'news': ('error', DataError('news down'))},
            'G0': {'info': ('ok', {}), 'news': ('ok', [news_item(0.5, 'G0 prices offering', ['sec'], 'down_lot')])},
            'H0': {'info': ('ok', {'shortName': 'Hot', 'marketCap': 5e8}), 'news': ('ok', [])},
            'REQ': {'info': ('ok', {}), 'news': ('ok', [])},
        }
        settings = {'source': 'auto', 'candidates': 5, 'daytrade_gainers': 2, 'news_hot': True, 'history': '1y',
                    'min_bars': 60, 'news_days': 3}
        snap = {'version': 1, 'side': 'long', 'now': now, 'phase': session_phase(now), 'settings': settings, 'universe': uni,
                'gainers': gain, 'news_hot': hot, 'tickers': ['REQ'], 'history': history, 'ticker_fields': tf,
                'symbols': ['REQ', 'U0', 'U1', 'U2', 'U3', 'U4', 'G0', 'H0']}
        inputs = run_inputs.export_snapshot(snap, self.tmp / 'in', all_stocks=paths.all_stocks)
        out = self.tmp / 'out'
        r = run_parity.run_cpp(inputs, out)
        self.assertEqual(r.returncode, 0, r.stderr)
        sel = run_parity.compare_select(snap, out)
        self.assertTrue(sel["match"], sel)
        res = run_parity.compare_score(snap, out, paths)
        self.assertTrue(res['match'], json.dumps(res, default=str)[:3000])
        self.assertEqual((res['rows'], res['failed']), (6, 2))
        rows = {json.loads(x)['Ticker']: json.loads(x) for x in (out / 'rows.jsonl').read_text().splitlines()}
        self.assertEqual(rows['U0']['TAM_Report'], 'all_stocks/U0/U0.html')
        self.assertEqual(rows['U0']['News_Rating'], 'up_lot')               # the halt notice does not rate up
        self.assertEqual(rows['U0']['News_Sources'], 'alpaca, finviz, nasdaq_halts')
        self.assertEqual(rows['U1']['Company'], 'U1 Inc')                    # from the screener
        self.assertEqual(rows['REQ']['Source'], 'Requested')
        self.assertEqual(rows['G0']['Source'], 'Alpaca SIP gainers')


class EmployeesColumns(unittest.TestCase):
    """employees.py (evidence only): with settings.employees_effective the C++ rows carry Employees, Employees_Source,
    Employees_As_Of, Tiny_Staff, Tiny_Lab equal to the Python run's (a tiny lab, a tiny non-lab, a big lab, a count of 0
    = unknown, a symbol not in the record, Sector / Industry from the screener, the run's own threshold); the public
    sip_candidates.csv leaves them out and its internal twin keeps them; without a record no columns at all."""

    REC = {'generated': '2026-11-13T02:45:00', 'symbols': {
        'LAB': [4, 'facts_yahoo', '2026-11-13'], 'TECH': [7, 'yahoo_info_cache', '2026-11-10'],
        'BIG': [900, 'yahoo_info_cache', '2026-11-10'], 'ZERO': [0, 'facts_yahoo', '2026-11-13'],
        'SCR': [30, 'facts_fam', '2026-11-12']}}

    @classmethod
    def setUpClass(cls):
        # personal: tests never skip. An unbuilt tree fails here with one message (build the clone's own cpp/bin first)
        if not BINARY.exists():
            raise AssertionError(f"cpp/bin not built: {BINARY} is missing; build this clone first "
                                 "(cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_sip_run -j2)")

    def run_score(self, tmp, settings_kw):
        from osa_sip import run_parity
        from osa_sip.config import Paths
        paths = Paths(tmp / 'data')
        now = datetime.datetime.now().replace(microsecond=0)
        syms = ['LAB', 'TECH', 'BIG', 'ZERO', 'NEW', 'SCR']
        uni = pd.DataFrame({'Ticker': syms, 'Company': [f'{s} Co' for s in syms],
                            'Sector': ['', '', '', '', '', 'Healthcare'],
                            'Industry': ['', '', '', '', '', 'Drug Manufacturers - Specialty & Generic'],
                            'Change': [0.3, 0.2, 0.1, 0.05, 0.04, 0.03], 'Source': ['Finviz movers'] * 6,
                            'Pre_Score': [90.0, 80.0, 70.0, 60.0, 50.0, 40.0]})
        prof = {'LAB': ('Healthcare', 'Biotechnology'), 'TECH': ('Technology', 'Software - Application'),
                'BIG': ('Healthcare', 'Biotechnology'), 'ZERO': ('Healthcare', 'Biotechnology'),
                'NEW': ('Healthcare', 'Biotechnology'), 'SCR': ('', '')}
        hist = {(s, '1y', '1d', False): ('ok', daily(i + 11, 200)) for i, s in enumerate(syms)}
        tf = {s: {'info': ('ok', {'shortName': s, **({'sector': a, 'industry': b} if a else {})}), 'news': ('ok', [])}
              for s, (a, b) in prof.items()}
        st = {'source': 'auto', 'candidates': 6, 'daytrade_gainers': 2, 'news_hot': True, 'history': '1y',
              'min_bars': 60, 'news_days': 3, **settings_kw}
        snap = {'version': 1, 'side': 'long', 'now': now, 'phase': session_phase(now), 'settings': st, 'universe': uni,
                'gainers': pd.DataFrame(), 'news_hot': [], 'tickers': [], 'history': hist, 'ticker_fields': tf,
                'symbols': syms}
        inputs = run_inputs.export_snapshot(snap, tmp / 'in', all_stocks=paths.all_stocks)
        r = run_parity.run_cpp(inputs, tmp / 'out')
        self.assertEqual(r.returncode, 0, r.stderr)
        res = run_parity.compare_score(snap, tmp / 'out', paths)
        self.assertTrue(res['match'], json.dumps(res, default=str)[:3000])
        rows = {json.loads(x)['Ticker']: json.loads(x) for x in (tmp / 'out' / 'rows.jsonl').read_text().splitlines()}
        return inputs, rows

    def test_columns_match_python(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            inputs, rows = self.run_score(tmp, {'employees_effective': self.REC})
            flags = {s: (r['Employees'], r['Tiny_Staff'], r['Tiny_Lab']) for s, r in rows.items()}
            self.assertEqual(flags, {'LAB': (4, True, True), 'TECH': (7, True, False), 'BIG': (900, False, False),
                                     'ZERO': (None, None, None), 'NEW': (None, None, None),
                                     'SCR': (30, True, True)})
            self.assertEqual((rows['LAB']['Employees_Source'], rows['LAB']['Employees_As_Of']),
                             ('facts_yahoo', '2026-11-13'))
            self.assertEqual(rows['NEW']['Employees_Source'], '')
            # the run's threshold
            _, rows = self.run_score(tmp / 'max5', {'employees_effective': self.REC, 'tiny_staff_max_employees': 5})
            self.assertEqual((rows['LAB']['Tiny_Lab'], rows['TECH']['Tiny_Staff']), (True, False))
            # published: the public CSV leaves them out, the internal twin keeps them
            out = tmp / 'pub'
            r = subprocess.run([str(BINARY), '--inputs', str(inputs), '--out', str(out), '--stage', 'html'],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            pub = out / 'data' / 'screeners' / 'sip' / 'reports' / 'sip_candidates.csv'
            head = pub.read_text().splitlines()[0].split(',')
            self.assertFalse(set(head) & {'Employees', 'Employees_Source', 'Employees_As_Of', 'Tiny_Staff', 'Tiny_Lab'})
            twin = pd.read_csv(out / 'data' / 'var' / 'internal' / 'screeners' / 'sip' / 'reports' / 'sip_candidates.csv')
            self.assertIn('Tiny_Lab', twin.columns)
            self.assertEqual(int(twin.set_index('Ticker').loc['LAB', 'Employees']), 4)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_malformed_entries_unknown_both_sides(self):
        # a dict, a text count, a bool, an empty list: unknown on both sides (Python == C++), the run's rows kept
        rec = {'symbols': {'LAB': {'n': 4}, 'TECH': ['7', 'yahoo_info_cache', '2026-11-10'], 'BIG': [True, 'x', 'y'],
                           'ZERO': [], 'SCR': [30, 5, None]}}
        tmp = Path(tempfile.mkdtemp())
        try:
            _, rows = self.run_score(tmp, {'employees_effective': rec, 'tiny_staff_max_employees': 'fifty'})
            self.assertEqual({s: r['Employees'] for s, r in rows.items()},
                             {'LAB': None, 'TECH': None, 'BIG': None, 'ZERO': None, 'NEW': None, 'SCR': 30})
            self.assertEqual((rows['TECH']['Employees_Source'], rows['SCR']['Employees_Source']), ('yahoo_info_cache', ''))
            self.assertTrue(rows['SCR']['Tiny_Lab'])           # a text threshold = the default 50
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_no_record_no_columns(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            _, rows = self.run_score(tmp, {})
            self.assertFalse(any('Employees' in r or 'Tiny_Staff' in r for r in rows.values()))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_run)')
class CrowdfundingColumns(unittest.TestCase):
    """crowdfunding.py (evidence only): with settings.crowdfunding_effective the C++ rows carry Crowdfunded_Origin,
    Crowdfunding_Forms, Crowdfunding_First, Crowdfunding_Last, Crowdfunding_As_Of equal to the Python run's (True,
    False, unknown in the record, a symbol not in the record, malformed entries); the public sip_candidates.csv
    leaves them out and its internal twin keeps them; without a record no columns at all."""

    REC = {'generated': '2026-11-14T03:00:00', 'symbols': {
        'CFA': [True, 'C,C-U', '2019-03-01', '2021-04-30', '2026-11-14'],
        'REGA': [True, '1-A,1-K,253G2', '2018-06-01', '2025-04-30', '2026-11-13'],
        'PLAIN': [False, '', '', '', '2026-11-14'],
        'UNK': [None, '', '', '', '2026-11-12']}}

    @classmethod
    def setUpClass(cls):
        # personal: tests never skip. An unbuilt tree fails here with one message (build the clone's own cpp/bin first)
        if not BINARY.exists():
            raise AssertionError(f"cpp/bin not built: {BINARY} is missing; build this clone first "
                                 "(cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_sip_run -j2)")

    def run_score(self, tmp, settings_kw):
        from osa_sip import run_parity
        from osa_sip.config import Paths
        paths = Paths(tmp / 'data')
        now = datetime.datetime.now().replace(microsecond=0)
        syms = ['CFA', 'REGA', 'PLAIN', 'UNK', 'NEW']
        uni = pd.DataFrame({'Ticker': syms, 'Company': [f'{s} Co' for s in syms], 'Sector': [''] * 5,
                            'Industry': [''] * 5, 'Change': [0.3, 0.2, 0.1, 0.05, 0.04],
                            'Source': ['Finviz movers'] * 5, 'Pre_Score': [90.0, 80.0, 70.0, 60.0, 50.0]})
        hist = {(s, '1y', '1d', False): ('ok', daily(i + 21, 200)) for i, s in enumerate(syms)}
        tf = {s: {'info': ('ok', {'shortName': s}), 'news': ('ok', [])} for s in syms}
        st = {'source': 'auto', 'candidates': 5, 'daytrade_gainers': 2, 'news_hot': True, 'history': '1y',
              'min_bars': 60, 'news_days': 3, **settings_kw}
        snap = {'version': 1, 'side': 'long', 'now': now, 'phase': session_phase(now), 'settings': st, 'universe': uni,
                'gainers': pd.DataFrame(), 'news_hot': [], 'tickers': [], 'history': hist, 'ticker_fields': tf,
                'symbols': syms}
        inputs = run_inputs.export_snapshot(snap, tmp / 'in', all_stocks=paths.all_stocks)
        r = run_parity.run_cpp(inputs, tmp / 'out')
        self.assertEqual(r.returncode, 0, r.stderr)
        res = run_parity.compare_score(snap, tmp / 'out', paths)
        self.assertTrue(res['match'], json.dumps(res, default=str)[:3000])
        rows = {json.loads(x)['Ticker']: json.loads(x) for x in (tmp / 'out' / 'rows.jsonl').read_text().splitlines()}
        return inputs, rows

    def test_columns_match_python(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            inputs, rows = self.run_score(tmp, {'crowdfunding_effective': self.REC})
            self.assertEqual({s: r['Crowdfunded_Origin'] for s, r in rows.items()},
                             {'CFA': True, 'REGA': True, 'PLAIN': False, 'UNK': None, 'NEW': None})
            self.assertEqual((rows['CFA']['Crowdfunding_Forms'], rows['CFA']['Crowdfunding_First'],
                              rows['CFA']['Crowdfunding_Last'], rows['CFA']['Crowdfunding_As_Of']),
                             ('C,C-U', '2019-03-01', '2021-04-30', '2026-11-14'))
            self.assertEqual((rows['NEW']['Crowdfunding_Forms'], rows['NEW']['Crowdfunding_As_Of']), ('', ''))
            out = tmp / 'pub'
            r = subprocess.run([str(BINARY), '--inputs', str(inputs), '--out', str(out), '--stage', 'html'],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            pub = out / 'data' / 'screeners' / 'sip' / 'reports' / 'sip_candidates.csv'
            head = pub.read_text().splitlines()[0].split(',')
            from osa_sip.crowdfunding import COLUMNS
            self.assertFalse(set(head) & set(COLUMNS))
            twin = pd.read_csv(out / 'data' / 'var' / 'internal' / 'screeners' / 'sip' / 'reports' / 'sip_candidates.csv')
            self.assertIn('Crowdfunded_Origin', twin.columns)
            self.assertEqual(twin.set_index('Ticker').loc['REGA', 'Crowdfunding_Forms'], '1-A,1-K,253G2')
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_malformed_entries_unknown_both_sides(self):
        # a dict, a text flag, a number flag, an empty list, non-string texts: unknown / '' on both sides
        rec = {'symbols': {'CFA': {'f': True}, 'REGA': ['true', '1-A', '', '', ''], 'PLAIN': [1, 5, None, [], 'x'],
                           'UNK': []}}
        tmp = Path(tempfile.mkdtemp())
        try:
            _, rows = self.run_score(tmp, {'crowdfunding_effective': rec})
            self.assertEqual({s: r['Crowdfunded_Origin'] for s, r in rows.items()},
                             {'CFA': None, 'REGA': None, 'PLAIN': None, 'UNK': None, 'NEW': None})
            self.assertEqual((rows['REGA']['Crowdfunding_Forms'], rows['PLAIN']['Crowdfunding_Forms'],
                              rows['PLAIN']['Crowdfunding_As_Of']), ('1-A', '', 'x'))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_no_record_no_columns(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            _, rows = self.run_score(tmp, {})
            self.assertFalse(any('Crowdfunded_Origin' in r for r in rows.values()))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_run)')
class Outputs(unittest.TestCase):
    """A second run into the same data folder moves the previous watch list to watchlists/archive (# PROC:NO)."""

    def test_watchlist_rotation(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            hist = {(s, '1y', '1d', False): ('ok', daily(i, 200)) for i, s in enumerate(['U0', 'U1', 'U2'])}
            uni = pd.DataFrame({'Ticker': ['U0', 'U1', 'U2'], 'Change': [0.1, 0.05, 0.01], 'Source': ['Finviz movers'] * 3,
                                'Pre_Score': [90.0, 80.0, 70.0]})
            out = tmp / 'out'
            for k, stamp in enumerate(('20261103_100000', '20261103_100500')):
                now = datetime.datetime(2026, 11, 3, 10, 5 * k)
                inputs = run_inputs.write(tmp / f'in{k}', now, 'regular', stamp, [], settings(candidates=5), uni,
                                          pd.DataFrame(), [], hist)
                r = subprocess.run([str(BINARY), '--inputs', str(inputs), '--out', str(out), '--stage', 'html'],
                                   capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
            wl = out / 'data' / 'screeners' / 'sip' / 'watchlists'
            self.assertIn('# STAMP:20261103_100500', (wl / 'sip_daytrade_top10.txt').read_text())
            old = (wl / 'archive' / 'sip_daytrade_top10_20261103_100000.txt').read_text()
            self.assertIn('# PROC:NO', old)
            self.assertNotIn('# PROC:YES', old)
            self.assertTrue((out / 'data' / 'screeners' / 'sip' / 'reports' / 'sip_report.inc.html').exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_run)')
class AtomicPublish(unittest.TestCase):
    """Every published file is written whole and renamed into place (review fix N1): no temp file is left behind, and
    a write that fails leaves the old file as it was and the run exits 1."""

    def test_atomic(self):
        import os
        import stat
        tmp = Path(tempfile.mkdtemp())
        try:
            hist = {(s, '1y', '1d', False): ('ok', daily(i, 200)) for i, s in enumerate(['U0', 'U1', 'U2'])}
            uni = pd.DataFrame({'Ticker': ['U0', 'U1', 'U2'], 'Change': [0.1, 0.05, 0.01], 'Source': ['Finviz movers'] * 3,
                                'Pre_Score': [90.0, 80.0, 70.0]})
            out = tmp / 'out'
            inputs = run_inputs.write(tmp / 'in0', datetime.datetime(2026, 11, 3, 10, 0), 'regular', '20261103_100000', [],
                                      settings(candidates=5), uni, pd.DataFrame(), [], hist)
            r = subprocess.run([str(BINARY), '--inputs', str(inputs), '--out', str(out), '--stage', 'html'],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            data = out / 'data'
            self.assertEqual([p for p in data.rglob('*') if '.tmp.' in p.name], [])
            rep = data / 'screeners' / 'sip' / 'reports'
            before = (rep / 'sip_candidates.csv').read_bytes()
            inputs2 = run_inputs.write(tmp / 'in1', datetime.datetime(2026, 11, 3, 10, 5), 'regular', '20261103_100500', [],
                                       settings(candidates=5), uni.assign(Change=[0.2, 0.1, 0.02]), pd.DataFrame(), [], hist)
            os.chmod(rep, stat.S_IRUSR | stat.S_IXUSR)               # the reports folder read-only: every write fails
            try:
                r = subprocess.run([str(BINARY), '--inputs', str(inputs2), '--out', str(out), '--stage', 'html'],
                                   capture_output=True, text=True)
            finally:
                os.chmod(rep, stat.S_IRWXU)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertEqual((rep / 'sip_candidates.csv').read_bytes(), before)     # the old file, whole
            self.assertEqual([p for p in data.rglob('*') if '.tmp.' in p.name], [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_run)')
class FinvizBars(unittest.TestCase):
    """A pick whose 5 minute bars failed falls back to the Finviz quote store (quotes.finviz_bars): the C++ run gets
    the same bars through the run inputs and its day list equals the shadow Python run's (Bars_Source 'finviz
    (extrapolated)', the timing on those bars)."""

    def test_quote_store_fallback(self):
        import dataclasses
        from osa_sip import run_parity
        from osa_sip.config import Paths, Settings
        from osa_sip.marketdata import DataError
        tmp = Path(tempfile.mkdtemp())
        try:
            data = tmp / 'data'
            paths = Paths(data)
            now = datetime.datetime(2026, 11, 3, 11, 0)
            paths.quotes.mkdir(parents=True)
            lines = ['Time,Ticker,Price,Volume']
            vol = 1000.0
            for k, minute in enumerate(list(range(570, 600)) + list(range(615, 655))):      # a gap 10:00-10:15
                t = pd.Timestamp('2026-11-03', tz='America/New_York') + pd.Timedelta(minutes=minute, seconds=7)
                vol += 500 + 37 * k
                lines.append(f"{t.isoformat()},U0,{10 + 0.01 * k + (0.05 if k % 7 == 0 else 0):.2f},{vol}")
            (paths.quotes / '2026-11-03.csv').write_text('\n'.join(lines) + '\n')
            st = Settings(charts=False, candidates=5, daytrade_min_score=0.0, tech_gate=False, model_params=tier_off())
            hist = {(s, '1y', '1d', False): ('ok', daily(i, 200)) for i, s in enumerate(['U0', 'U1'])}
            hist[('U0', '5d', '5m', True)] = ('error', DataError('U0: no 5m bars'))
            hist[('U1', '5d', '5m', True)] = ('ok', pd.DataFrame())
            uni = pd.DataFrame({'Ticker': ['U0', 'U1'], 'Change': [0.1, 0.05], 'Source': ['Finviz movers'] * 2,
                                'Pre_Score': [90.0, 80.0]})
            tf = {s: {'info': ('ok', {}), 'news': ('ok', [])} for s in ('U0', 'U1')}
            snap = {'version': 1, 'side': 'long', 'now': now, 'phase': 'regular', 'settings': dataclasses.asdict(st),
                    'universe': uni, 'gainers': pd.DataFrame(), 'news_hot': [], 'tickers': [], 'history': hist,
                    'ticker_fields': tf, 'symbols': ['U0', 'U1']}
            from osa_sip import runner
            with runner._held_now(now):
                inputs = run_inputs.export_snapshot(snap, tmp / 'in', all_stocks=paths.all_stocks, data_dir=data)
                r = run_parity.run_cpp(inputs, tmp / 'out', stage='lists')
                self.assertEqual(r.returncode, 0, r.stderr)
                (data / 'all_stocks').mkdir(parents=True, exist_ok=True)
                res = run_parity.compare_lists(snap, tmp / 'out', {}, tmp / 'work', all_stocks=data / 'all_stocks')
            rows = [json.loads(x) for x in (tmp / 'out' / 'daytrade.jsonl').read_text().splitlines()]
            u0 = next(x for x in rows if x['Ticker'] == 'U0')
            self.assertEqual(u0['Bars_Source'], 'finviz (extrapolated)')
            u1 = next(x for x in rows if x['Ticker'] == 'U1')
            self.assertEqual(u1['Bars_Source'], 'finviz')                  # no quote ticks: no bars
            for x in res:
                self.assertTrue(x['match'], json.dumps(x, default=str)[:2000])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def bars_5m(day, prev_close, pm_last, seed, until=(7, 40), drop=0.0):
    """5 minute bars 4:00-19:55 for 5 weekdays before `day` (around prev_close) and `day`'s pre-market to 7:40
    (`until`), rising from prev_close to pm_last; `drop`: from 09:30 on, falling that share more to `until` (a
    steady slide: each bar a new session low)."""
    rng = np.random.default_rng(seed)
    frames = []
    for d in pd.bdate_range(end=pd.Timestamp(day) - pd.Timedelta(days=1), periods=5):
        idx = pd.date_range(d + pd.Timedelta(hours=4), d + pd.Timedelta(hours=19, minutes=55), freq='5min',
                            tz='America/New_York')
        c = prev_close * (1 + rng.normal(0, 0.004, len(idx)))
        frames.append(pd.DataFrame({'Open': c, 'High': c * 1.003, 'Low': c * 0.997, 'Close': c,
                                    'Volume': rng.integers(1e3, 5e4, len(idx)).astype(float)}, index=idx))
    d = pd.Timestamp(day)
    idx = pd.date_range(d + pd.Timedelta(hours=4), d + pd.Timedelta(hours=until[0], minutes=until[1]), freq='5min',
                        tz='America/New_York')
    c = np.linspace(prev_close, pm_last, len(idx)) * (1 + rng.normal(0, 0.003, len(idx)))
    if len(c):
        c[-1] = pm_last
    reg = np.asarray(idx.hour * 60 + idx.minute >= 570)
    if drop and reg.any():
        c[reg] = c[reg][0] * np.linspace(1.0, 1.0 - drop, int(reg.sum()))
    frames.append(pd.DataFrame({'Open': c, 'High': c * 1.004, 'Low': c * 0.996, 'Close': c,
                                'Volume': rng.integers(1e3, 5e4, len(idx)).astype(float)}, index=idx))
    return pd.concat(frames)


def daily_to(seed, n, end, last_close):
    out = daily(seed, n)
    out.index = pd.bdate_range(end=end, periods=n)
    return out * (last_close / out['Close'].iloc[-1])


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_run)')
class SessionGainerSpots(unittest.TestCase):
    """The pre-market session list holds spots for the biggest session gainers (daytrade.hold_gainer_slots with
    session_gainer_slots; 11/05: AEHL / LABT were missing from the Pre-market tab): the C++ day and session lists equal
    the shadow Python run's with the spots, without them and with one; a runner with fresh down news and a 2x ETF never
    take one."""

    def run_lists(self, tmp, news=None, now=None, until=(7, 40), regime_bars=(), drop=None, **kw):
        """`now` (default 07:45, pre-market) with bars to `until`; `regime_bars`: SPY / QQQ / SOXX ... with the same
        5 minute bars, rising (the premium regime's symbols)."""
        import dataclasses
        from osa_sip import run_parity, runner
        from osa_sip.config import Paths, Settings
        data = tmp / 'data'
        paths = Paths(data)
        now = now or datetime.datetime(2026, 11, 3, 7, 45)
        minute = now.hour * 60 + now.minute
        phase = 'pre' if minute < 570 else 'regular' if minute < 960 else 'post'
        kw['model_params'] = tier_off(kw.get('model_params'))    # fixtures at $10-$25: the price tier off here
        st = Settings(charts=False, candidates=8, daytrade_top=4, daytrade_gainers=20, tech_gate=False,
                      session_min_score=47.0, **kw)
        names = {'BUSY0': 'Busy Zero Inc', 'BUSY1': 'Busy One Inc', 'BUSY2': 'Busy Two Inc', 'BUSY3': 'Busy Three Inc',
                 'RUNA': 'Runner A Corp', 'RUNB': 'Runner B Corp', 'DOWN': 'Downside Co',
                 'QQQU': 'Direxion Daily Big Tech Bull 2X Shares ETF'}
        pm = {'BUSY0': 10.1, 'BUSY1': 10.1, 'BUSY2': 10.05, 'BUSY3': 10.1, 'RUNA': 19.3, 'RUNB': 14.0, 'DOWN': 18.0,
              'QQQU': 25.0}
        hist = {}
        for i, s in enumerate(names):
            hist[(s, '1y', '1d', False)] = ('ok', daily_to(i + 3, 200, '2026-11-02', 10.0))
            hist[(s, '5d', '5m', True)] = ('ok', bars_5m('2026-11-03', 10.0, pm[s], i, until, (drop or {}).get(s, 0.0)))
        for i, s in enumerate(regime_bars):
            hist[(s, '5d', '5m', True)] = ('ok', bars_5m('2026-11-03', 500.0, 505.0, 40 + i, until))
        uni = pd.DataFrame({'Ticker': list(names), 'Company': list(names.values()),
                            'Change': [0.0] * len(names), 'Source': ['Finviz movers'] * len(names),
                            'Pre_Score': [99.0, 98.0, 97.0, 96.0, 20.0, 19.0, 18.0, 17.0]})
        gain = pd.DataFrame({'Ticker': ['RUNA', 'QQQU', 'DOWN', 'RUNB'], 'Change': [0.93, 1.5, 0.8, 0.4],
                             'Source': ['Finviz gainers'] * 4})
        tf = {s: {'info': ('ok', {'shortName': n}), 'news': ('ok', [])} for s, n in names.items()}
        for s, items in (news or {}).items():
            tf[s]['news'] = ('ok', items)
        hot = [{'symbol': 'DOWN', 'rating': 'down_lot'}]
        snap = {'version': 1, 'side': 'long', 'now': now, 'phase': phase, 'settings': dataclasses.asdict(st),
                'universe': uni, 'gainers': gain, 'news_hot': hot, 'tickers': [], 'history': hist,
                'ticker_fields': tf, 'symbols': list(names)}
        with runner._held_now(now):
            inputs = run_inputs.export_snapshot(snap, tmp / 'in', all_stocks=paths.all_stocks, data_dir=data)
            r = run_parity.run_cpp(inputs, tmp / 'out', stage='lists')
            self.assertEqual(r.returncode, 0, r.stderr)
            (data / 'all_stocks').mkdir(parents=True, exist_ok=True)
            res = run_parity.compare_lists(snap, tmp / 'out', {}, tmp / 'work', all_stocks=data / 'all_stocks')
        for x in res:
            self.assertTrue(x['match'], json.dumps(x, default=str)[:2000])
        read = lambda f: [json.loads(x) for x in (tmp / 'out' / f).read_text().splitlines() if x.strip()]  # noqa: E731
        return read('daytrade.jsonl'), read('session.jsonl')

    def test_session_gainer_spots_match(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            _, session = self.run_lists(tmp / 'on', model_params={'sip': {'etf_list_rule': True}})
            tick = [r['Ticker'] for r in session]
            self.assertIn('RUNA', tick)
            self.assertIn('RUNB', tick)
            self.assertNotIn('DOWN', tick)                       # fresh down news
            self.assertNotIn('QQQU', tick)                       # a 2x ETF: the list-side 3x ETF rule (restored)
            # the list-side rule off (the default since the 11/06 funnel audit): the 2x ETF reaches the lists, C++ and
            # Python equal (run_lists checks); the trader's own rule (etf_policy.trader_exclusion) still refuses it
            day_off, session_off = self.run_lists(tmp / 'etf_off')
            self.assertIn('QQQU', [r['Ticker'] for r in day_off + session_off])
            self.assertTrue(all(r.get('Gainer_Slot') for r in session if r['Ticker'] in ('RUNA', 'RUNB')))
            self.assertLess(next(r for r in session if r['Ticker'] == 'RUNA')['Session_Score'], 47.0)   # under the floor
            # the session score alone, on yesterday's daily bar (the provisional bar would rescore it)
            _, off = self.run_lists(tmp / 'off', session_gainer_slots=0,
                                    model_params={'sip': {'provisional_bar': False, 'etf_list_rule': True}})
            self.assertFalse(any(r.get('Gainer_Slot') for r in off))
            self.assertEqual([r['Ticker'] for r in off], ['RUNB'])     # the session score alone
            _, one = self.run_lists(tmp / 'one', session_gainer_slots=1, model_params={'sip': {'etf_list_rule': True}})
            self.assertEqual([r['Ticker'] for r in one if r.get('Gainer_Slot')], ['RUNA'])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_run)')
class PremiumTiers(SessionGainerSpots):
    """Price tiers and premium spots (design rule 11/05): over sip.price_tier_max only premium stocks are listed, a premium
    stock may take a premium spot; the C++ day and session lists equal the shadow Python run's (run_lists checks)."""

    def test_session_gainer_spots_match(self):     # inherited: run once, in SessionGainerSpots
        pass

    def test_tier_and_premium_spot_match(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            # design rule 11/05 option 1: a gainer spot is exempt (sip.price_tier_exempt), so RUNA ($19.30) stays
            day, session = self.run_lists(tmp / 'tier', model_params={'sip': {'price_tier_max': 12.0,
                                                                              'premium_seed': ['RUNB']}})
            runa = [r for r in session if r['Ticker'] == 'RUNA']
            self.assertTrue(runa and runa[0].get('Gainer_Slot'))
            self.assertIn('RUNB', [r['Ticker'] for r in session])    # $14, premium
            day, session = self.run_lists(tmp / 'strict', model_params={'sip': {
                'price_tier_max': 12.0, 'premium_seed': ['RUNB'], 'price_tier_exempt': 'news,etf,pick'}})
            self.assertNotIn('RUNA', [r['Ticker'] for r in day + session])   # no exemption: not premium, off
            _, pre = self.run_lists(tmp / 'pre', model_params={'sip': {'price_tier_max': 12.0, 'premium_seed': [],
                                                                       'price_tier_sessions': 'pre',
                                                                       'price_tier_exempt': ''}})
            self.assertNotIn('RUNA', [r['Ticker'] for r in pre])     # a pre-market run: the tier applies
            # the old rule (sip.premium_spots_reserved 0: the rollback)
            day, session = self.run_lists(tmp / 'spot', session_gainer_slots=0, daytrade_gainer_slots=0,
                                          model_params={'sip': {'premium_seed': ['BUSY3', 'RUNA'], 'premium_spots': 2,
                                                                'premium_spots_reserved': 0}})
            held = sorted({r['Ticker'] for r in day + session if r.get('Premium_Slot')})
            self.assertTrue(held and set(held) <= {'BUSY3', 'RUNA'}, held)
            # design rule 11/06: the reserved spots and the premium long check (its own plan); the fixtures' swings are
            # cents, so no room floor first, then the $4 floor refuses them
            for name, extra in (('reserved', {}), ('room', {'premium_min_room_usd': 4.0})):
                day, session = self.run_lists(tmp / name, session_gainer_slots=0, daytrade_gainer_slots=0,
                                              model_params={'sip': {'premium_seed': ['RUNA', 'RUNB'],
                                                                    'premium_min_room_usd': 0.0, 'premium_start': '',
                                                                    'premium_regime': 'off', **extra}})
                got = [r for r in day + session if r.get('Premium_Slot')]
                self.assertTrue(all(r.get('Premium_Regime', '').startswith('off allowed') for r in day + session))
                if name == 'room':
                    self.assertEqual(got, [])                           # under $4 to Target 1: no spot
                    continue
                self.assertTrue(got and {r['Ticker'] for r in got} <= {'RUNA', 'RUNB'}, got)
                for r in got:
                    self.assertIn(daytrade.PREMIUM_NOTE, r['Warnings'])
                    self.assertLess(r['Stop_Exit'], r['Buy_Start'])
                    self.assertGreater(r['Sell_Target_1'], r['Buy_Start'])
            # the regime on: the fixtures have no SPY bars, so it blocks the reserved spots (C++ = Python all the same);
            # the 07:45 run is before sip.premium_start (09:45) as well
            day, session = self.run_lists(tmp / 'regime', session_gainer_slots=0, daytrade_gainer_slots=0,
                                          model_params={'sip': {'premium_seed': ['RUNA', 'RUNB'],
                                                                'premium_min_room_usd': 0.0}})
            self.assertFalse([r for r in day + session if r.get('Premium_Slot')])
            self.assertTrue(all(r['Premium_Regime'].startswith('on blocked (fail): SPY no bars') for r in day + session))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_regime_at_the_open(self):
        """11/09 09:30:01 and 16:00:01: the regime read "SPY no bars, breadth 0/0" - no 5 minute bar of the new session
        had closed yet (the 09:30 bar closes at 09:35, the 16:00 bar at 16:05). In a session's first 5 minutes the
        regime reads the same day's session before it, "(opening: pre-market bars)" / "(opening: regular session
        bars)" (04:00: none, "(opening: no closed bar yet)"); the C++ run's (lists.json premium_regime) = the shadow
        Python run's (its log line). A missing SPY feed still says "SPY no bars" and the log warns; at 09:40 with bars
        stopped at 09:25 (a feed outage, not the opening) no fallback either."""
        tmp = Path(tempfile.mkdtemp())
        sip = {'premium_seed': ['RUNA', 'RUNB'], 'premium_min_room_usd': 0.0}
        d = lambda h, m, s=20: datetime.datetime(2026, 11, 3, h, m, s)     # noqa: E731
        full = ('SPY', 'QQQ', 'SOXX')
        try:
            for name, now, until, regime_bars, want, note, warn in (
                    ('open', d(9, 30), (9, 25), full, 'on allowed (pass): SPY over VWAP ', '(opening: pre-market bars)', False),
                    ('nospy', d(9, 30), (9, 25), full[1:], 'on blocked (fail): SPY no bars, breadth 2/2',
                     '(opening: pre-market bars)', True),
                    ('stale', d(9, 40), (9, 25), full, 'on blocked (fail): SPY no bars, breadth 0/0', '', True),
                    ('close', d(16, 0), (15, 55), full, 'on ', '(opening: regular session bars)', False),
                    ('early', d(4, 0), (3, 55), full, 'on blocked (fail): SPY no bars, breadth 0/0',
                     '(opening: no closed bar yet)', False)):
                with self.assertLogs('osa_sip', level='INFO') as logs:
                    self.run_lists(tmp / name, now=now, until=until, regime_bars=regime_bars,
                                   session_gainer_slots=0, daytrade_gainer_slots=0, model_params={'sip': sip})
                cpp = json.loads((tmp / name / 'out' / 'lists.json').read_text())['premium_regime']
                py = [m for m in logs.output if 'premium regime: ' in m]
                self.assertEqual(len(py), 1, logs.output)
                self.assertEqual(py[0].startswith('WARNING'), warn, py)
                py = py[0].split('premium regime: ', 1)[1]
                self.assertEqual(py, cpp + (' (no SPY bars: check the SPY feed)' if warn else ''))
                self.assertTrue(cpp.startswith(want), (name, cpp))
                if note:
                    self.assertTrue(cpp.endswith(note), (name, cpp))
                else:
                    self.assertNotIn('opening', cpp)
                if name == 'close':
                    self.assertNotIn('SPY no bars', cpp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


    def test_regime_sync_lows(self):
        """design rule 11/09: a session low counts toward "crash sync lows" only when it came after the session's first bar.
        09:35 / 16:05 (one bar in, every low is the opening bar's) no longer read a crash; a real mid-session crash
        (10:30, the crowded group falling to new lows together) still does and blocks. C++ = Python."""
        tmp = Path(tempfile.mkdtemp())
        crowd = ['BUSY0', 'BUSY1', 'BUSY2', 'BUSY3']
        sip = {'premium_seed': ['RUNA', 'RUNB'] + crowd, 'premium_min_room_usd': 0.0, 'premium_crowded': crowd}
        d = lambda h, m, s=20: datetime.datetime(2026, 11, 3, h, m, s)     # noqa: E731
        try:
            for name, now, until, drop, crash in (
                    ('open', d(9, 35), (9, 30), {}, False), ('post', d(16, 5), (16, 0), {}, False),
                    ('crash', d(10, 30), (10, 25), {t: 0.03 for t in crowd}, True)):
                with self.assertLogs('osa_sip', level='INFO') as logs:
                    self.run_lists(tmp / name, now=now, until=until, regime_bars=('SPY', 'QQQ', 'SOXX'), drop=drop,
                                   session_gainer_slots=0, daytrade_gainer_slots=0, model_params={'sip': sip})
                cpp = json.loads((tmp / name / 'out' / 'lists.json').read_text())['premium_regime']
                py = [m.split('premium regime: ', 1)[1] for m in logs.output if 'premium regime: ' in m]
                self.assertEqual(py, [cpp])
                self.assertIn('crowd 4 ', cpp)
                if crash:
                    self.assertIn('crash sync lows', cpp)          # alone: the group's move is under -4 %
                    self.assertTrue(cpp.startswith('on blocked (fail)'), cpp)
                else:
                    self.assertIn('lows 0, crash no', cpp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ToxicityScoring(SessionGainerSpots):
    """design rule 11/05 ("The toxic rule is for holding more than one day", "Not for trading decisions"): offering / dilution
    news is a note on the lists, not points off the score (sip.toxicity_scoring 'info', the default); 'penalty' is the
    old rule. The C++ lists equal the Python run's in both modes."""

    def test_session_gainer_spots_match(self):         # inherited: run once, in SessionGainerSpots
        pass

    def test_dilution_news_is_a_note(self):
        tmp = Path(tempfile.mkdtemp())
        news = {'RUNA': [news_item(1, 'Runner A prices $5 million registered direct offering')]}
        try:
            got = {}
            for mode in ('info', 'penalty'):
                _, session = self.run_lists(tmp / mode, news=news, model_params={'sip': {'toxicity_scoring': mode}})
                got[mode] = next(r for r in session if r['Ticker'] == 'RUNA')
            info, old = got['info'], got['penalty']
            for r in (info, old):
                self.assertEqual(r['DT_Tox_Penalty'], 15.0)
                self.assertTrue(any(w.startswith('Offering / dilution news') for w in r['Warnings']))
            self.assertEqual(old['DT_Penalty'] - info['DT_Penalty'], 15.0)
            self.assertAlmostEqual(info['Day_Score'] - old['Day_Score'], 15.0, places=6)
            self.assertEqual(info['Collapse_Risk'], old['Collapse_Risk'])      # the note stays
            self.assertGreater(info['Session_Score'], old['Session_Score'])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class HtmlText(unittest.TestCase):
    def test_generated_header_is_current(self):
        script = HERE.parents[2] / 'python' / 'cpp_headers' / 'make_html_text.py'      # checks osa_prod's header
        r = subprocess.run([sys.executable, str(script), '--check'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == '__main__':
    unittest.main()
