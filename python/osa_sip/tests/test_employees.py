# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Employees as evidence (osa_sip/employees.py, design rule 11/14): python3 -m unittest tests.test_employees

The rules (count / tiny_staff / tiny_lab / band), the files (the nightly facts cache, the Yahoo profile disk cache,
newest wins, no network), the run record and the row columns, the public scrub, the trader's entry line fields, the
similar-setups features and labels, the SEC XBRL backfill reader and the replay split. The C++ run's columns are
checked against the Python run in tests/test_sip_run_cpp.py (EmployeesColumns).
"""
import datetime
import json
import pickle
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent / 'osa_news'))

from osa_sip import employees as E  # noqa: E402


def write_info(root: Path, tree: str, sym: str, value: dict, fetched: float):
    d = root / tree / 'osa_sip' / 'cache' / 'info'
    d.mkdir(parents=True, exist_ok=True)
    with open(d / f'{sym}.pkl', 'wb') as f:
        pickle.dump({'fetched': fetched, 'symbol': sym, 'value': value}, f)


def write_facts(root: Path, symbols: dict):
    d = root / 'news' / 'facts'
    d.mkdir(parents=True, exist_ok=True)
    (d / 'facts.json').write_text(json.dumps({'updated': 0, 'symbols': symbols}))


T1 = datetime.datetime(2026, 11, 10, 9, 0).timestamp()
T2 = datetime.datetime(2026, 11, 13, 2, 45).timestamp()


class Rules(unittest.TestCase):
    def test_count_unknown_is_none_never_zero(self):
        for v in (None, 0, -3, '', 'n/a', float('nan'), float('inf'), True):
            self.assertIsNone(E.count(v), v)
        self.assertEqual(E.count(3), 3)
        self.assertEqual(E.count('1,234'), 1234)
        self.assertEqual(E.count(112.0), 112)

    def test_tiny_staff_any_sector(self):
        self.assertTrue(E.tiny_staff(3))
        self.assertTrue(E.tiny_staff(49))
        self.assertFalse(E.tiny_staff(50))
        self.assertIsNone(E.tiny_staff(None))
        self.assertIsNone(E.tiny_staff(0))
        self.assertTrue(E.tiny_staff(80, max_employees=100))

    def test_tiny_lab_biotech_pharma_drug_makers(self):
        for ind in ('Biotechnology', 'Drug Manufacturers - Specialty & Generic', 'Drug Manufacturers - General',
                    'Pharmaceutical Preparations', ' biotechnology '):
            self.assertTrue(E.tiny_lab('Healthcare', ind, 3), ind)
        self.assertFalse(E.tiny_lab('Healthcare', 'Medical Devices', 3))
        self.assertFalse(E.tiny_lab('Technology', 'Biotechnology', 3))
        self.assertFalse(E.tiny_lab('Healthcare', 'Biotechnology', 500))
        self.assertIsNone(E.tiny_lab('Healthcare', 'Biotechnology', None))     # unknown, not True

    def test_band(self):
        self.assertEqual([E.band(x) for x in (None, 3, 10, 49, 50, 120, 999, 33000)],
                         ['unknown', 'under 10', '10-49', '10-49', '50-99', '100-499', '500-999', '1000+'])

    def test_max_of(self):
        self.assertEqual(E.max_of(None), 50)
        self.assertEqual(E.max_of(types.SimpleNamespace(tiny_staff_max_employees=25)), 25)
        self.assertEqual(E.max_of({'tiny_staff_max_employees': 75}), 75)
        self.assertEqual(E.max_of(types.SimpleNamespace()), 50)


class Files(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_newest_of_facts_and_info_cache(self):
        write_facts(self.root, {'LAB': {'employees': 4, '_from': 'yahoo', '_as_of': T2},
                                'OLD': {'employees': 900, '_from': 'fam', '_as_of': T1},
                                'NOEMP': {'market_cap': 1e6, '_as_of': T2}})
        write_info(self.root, 'var', 'LAB', {'fullTimeEmployees': 6}, T1)          # older than facts: facts wins
        write_info(self.root, 'var', 'OLD', {'fullTimeEmployees': 950}, T2)        # newer than facts: the cache wins
        write_info(self.root, 'proc', 'OLD', {'fullTimeEmployees': 1}, T1 - 86400)  # the old proc/ tree, oldest
        write_info(self.root, 'var', 'ZERO', {'fullTimeEmployees': 0}, T2)          # 0 = unknown: left out
        write_info(self.root, 'var', 'NONE', {'sector': 'Healthcare'}, T2)
        (self.root / 'var' / 'osa_sip' / 'cache' / 'info' / 'BAD.pkl').write_bytes(b'not a pickle')
        t = E.load_table(self.root)
        self.assertEqual(t['LAB'], [4, 'facts_yahoo', '2026-11-13'])
        self.assertEqual(t['OLD'], [950, 'yahoo_info_cache', '2026-11-13'])
        self.assertNotIn('ZERO', t)
        self.assertNotIn('NONE', t)
        self.assertNotIn('NOEMP', t)
        self.assertNotIn('BAD', t)

    def test_bad_facts_row_is_a_miss_not_the_record(self):
        write_facts(self.root, {'BAD': {'employees': 9, '_as_of': 'yesterday'}, 'GOOD': {'employees': 4, '_as_of': T2},
                                'ODD': 'not a dict', 'BIGTS': {'employees': 5, '_as_of': 1e300}})
        t = E.load_table(self.root)
        self.assertEqual(t['GOOD'], [4, 'facts_yahoo', '2026-11-13'])
        self.assertNotIn('BAD', t)
        self.assertNotIn('ODD', t)
        write_facts(self.root, ['not', 'a', 'dict'])          # a broken file: no facts, no error
        self.assertEqual(E.facts_entries(self.root), {})

    def test_count_keeps_its_own_date(self):
        # facts.py dates each count (employees_as_of / employees_from): a later FAM read without one keeps the old
        write_facts(self.root, {'LAB': {'employees': 4, 'employees_as_of': T1, 'employees_from': 'yahoo',
                                        '_from': 'fam', '_as_of': T2}})
        self.assertEqual(E.load_table(self.root)['LAB'], [4, 'facts_yahoo', '2026-11-10'])
        from osa_news import facts
        self.assertEqual(facts._employees_dated({'employees': 3}, 'fam', T2),
                         {'employees': 3, 'employees_as_of': T2, 'employees_from': 'fam'})
        self.assertEqual(facts._employees_dated({'market_cap': 1}, 'fam', T2), {'market_cap': 1})

    def test_no_network(self):
        write_info(self.root, 'var', 'LAB', {'fullTimeEmployees': 6}, T1)
        import socket
        with mock.patch.object(socket.socket, 'connect', side_effect=AssertionError('network call')):
            rec = E.read_record(self.root)
        self.assertEqual(rec['symbols']['LAB'][0], 6)

    def test_ensure_record(self):
        st = types.SimpleNamespace(employees_effective=None)
        E.ensure_record(st, self.root)                      # nothing on disk: no record, no columns
        self.assertIsNone(st.employees_effective)
        write_info(self.root, 'var', 'LAB', {'fullTimeEmployees': 6}, T1)
        E.ensure_record(st, self.root)
        self.assertEqual(st.employees_effective['symbols'], {'LAB': [6, 'yahoo_info_cache', '2026-11-10']})
        before = st.employees_effective
        write_info(self.root, 'var', 'LAB', {'fullTimeEmployees': 9}, T2)
        E.ensure_record(st, self.root)                      # once per run
        self.assertIs(st.employees_effective, before)

    def test_facts_cache_keeps_employees(self):
        from osa_news import check, facts
        self.assertEqual(facts.INFO_KEYS.get('fullTimeEmployees'), 'employees')
        fake = types.SimpleNamespace(Ticker=lambda s: types.SimpleNamespace(
            info={'fullTimeEmployees': 3, 'sector': 'Healthcare', 'totalCash': 1e6}))
        with mock.patch.dict(sys.modules, {'yfinance': fake}):
            self.assertEqual(facts.yahoo_info('LAB')['employees'], 3)
        d = self.root / 'var' / 'osa_fam' / 'fundamentals'
        d.mkdir(parents=True)
        (d / 'LAB.json').write_text(json.dumps({'row': {'Employees': 12, 'Market_Cap': 5e6}}))
        self.assertEqual(check.fam_fundamentals(str(self.root), 'LAB'), {'market_cap': 5e6, 'employees': 12})


REC = {'generated': 'x', 'symbols': {'LAB': [4, 'facts_yahoo', '2026-11-13'], 'BIG': [33000, 'yahoo_info_cache',
                                                                                     '2026-11-10'],
                                     'TINY': [7, 'yahoo_info_cache', '2026-11-09']}}


class Restrict(unittest.TestCase):
    def test_only_the_runs_names(self):
        st = types.SimpleNamespace(employees_effective=json.loads(json.dumps(REC)))
        E.restrict(st, ['lab', 'NEW', None, ''])
        self.assertEqual(st.employees_effective['symbols'], {'LAB': [4, 'facts_yahoo', '2026-11-13']})
        self.assertEqual(st.employees_effective['restricted'], 2)
        st = types.SimpleNamespace(employees_effective=json.loads(json.dumps(REC)))
        E.restrict(st, [])                                     # no names: an empty record (columns, all unknown)
        self.assertEqual(st.employees_effective['symbols'], {})
        self.assertEqual(E.add_columns({'Ticker': 'LAB'}, st)['Employees'], None)
        st = types.SimpleNamespace(employees_effective=None)
        E.restrict(st, ['LAB'])                                # no record: nothing to do
        self.assertIsNone(st.employees_effective)

    def test_pipeline_restricts_after_select(self):
        from osa_sip import pipeline
        src = Path(pipeline.__file__).read_text()
        sel = src.index('symbols = select_symbols(tickers, universe, gainers, news_hot')
        self.assertLess(sel, src.index('employees.restrict(settings', sel))
        self.assertLess(src.index('employees.restrict(settings', sel), src.index('_write_snapshot(paths', sel))


class RowColumns(unittest.TestCase):
    def test_columns(self):
        st = types.SimpleNamespace(employees_effective=REC, tiny_staff_max_employees=50)
        lab = E.add_columns({'Ticker': 'LAB', 'Sector': 'Healthcare', 'Industry': 'Biotechnology'}, st)
        self.assertEqual({k: lab[k] for k in E.COLUMNS},
                         {'Employees': 4, 'Employees_Source': 'facts_yahoo', 'Employees_As_Of': '2026-11-13',
                          'Tiny_Staff': True, 'Tiny_Lab': True})
        tiny = E.add_columns({'Ticker': 'TINY', 'Sector': 'Technology', 'Industry': 'Software'}, st)
        self.assertEqual((tiny['Tiny_Staff'], tiny['Tiny_Lab']), (True, False))
        big = E.add_columns({'Ticker': 'BIG', 'Sector': 'Healthcare', 'Industry': 'Biotechnology'}, st)
        self.assertEqual((big['Tiny_Staff'], big['Tiny_Lab']), (False, False))
        unk = E.add_columns({'Ticker': 'NEW', 'Sector': 'Healthcare', 'Industry': 'Biotechnology'}, st)
        self.assertEqual({k: unk[k] for k in E.COLUMNS},
                         {'Employees': None, 'Employees_Source': '', 'Employees_As_Of': '', 'Tiny_Staff': None,
                          'Tiny_Lab': None})

    def test_no_record_no_columns(self):
        row = E.add_columns({'Ticker': 'LAB'}, types.SimpleNamespace(employees_effective=None))
        self.assertEqual(row, {'Ticker': 'LAB'})
        row = E.add_columns({'Ticker': 'LAB'}, types.SimpleNamespace(employees_effective=['not', 'a', 'dict']))
        self.assertEqual(row, {'Ticker': 'LAB'})             # as the C++ run: only a non-empty object

    def test_malformed_entry_is_unknown_never_a_failure(self):
        rec = {'symbols': {'DICT': {'n': 4}, 'TEXT': ['12', 'facts_yahoo', '2026-11-13'], 'BOOL': [True, 'x', 'y'],
                           'EMPTY': [], 'SHORT': [8], 'OK': [8, 'facts_yahoo', '2026-11-13']}}
        st = types.SimpleNamespace(employees_effective=rec, tiny_staff_max_employees=50)
        for t in ('DICT', 'TEXT', 'BOOL', 'EMPTY'):
            row = E.add_columns({'Ticker': t, 'Sector': 'Healthcare', 'Industry': 'Biotechnology'}, st)
            self.assertEqual((row['Employees'], row['Tiny_Staff'], row['Tiny_Lab']), (None, None, None), t)
        self.assertEqual(E.add_columns({'Ticker': 'TEXT'}, st)['Employees_Source'], 'facts_yahoo')   # as C++
        self.assertEqual(E.add_columns({'Ticker': 'SHORT'}, st)['Employees'], 8)
        bad = types.SimpleNamespace(employees_effective={'symbols': {'X': [4]}}, tiny_staff_max_employees=50)
        with mock.patch.object(E, 'row_columns', side_effect=RuntimeError('boom')):
            row = E.add_columns({'Ticker': 'X', 'Close': 1.0}, bad)
        self.assertEqual((row['Close'], row['Employees'], row['Tiny_Lab']), (1.0, None, None))
        self.assertEqual(E.max_of({'tiny_staff_max_employees': '30'}), 50)          # a number only, as C++

    def test_pipeline_finish_row(self):
        from osa_sip import pipeline
        from osa_sip.config import Paths, Settings
        tmp = Path(tempfile.mkdtemp())
        try:
            paths = Paths(tmp)
            st = Settings(employees_effective=REC)
            row = {'Ticker': 'LAB', 'Sector': '', 'Industry': '', 'SIP_Score': 50.0, 'Direction': 'Up', 'Action': 'Buy',
                   'RVOL': 2.0, 'Change': 0.1}
            out = pipeline._finish_row(row, 'LAB', paths, {'Sector': 'Healthcare', 'Industry': 'Biotechnology',
                                                           'Source': 'x'}, mock.Mock(), st)
            self.assertTrue(out['Tiny_Lab'])                   # the screener's Sector / Industry, filled first
            self.assertEqual(Settings().tiny_staff_max_employees, 50)
            self.assertIsNone(Settings().employees_effective)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_public_files_drop_the_columns(self):
        from osa_sip import storage
        df = pd.DataFrame([{'Ticker': 'LAB', 'Sector': 'Healthcare', 'Industry': 'Biotechnology', 'Employees': 4,
                            'Employees_Source': 'facts_yahoo', 'Employees_As_Of': '2026-11-13', 'Tiny_Staff': True,
                            'Tiny_Lab': True}])
        pub = storage.public_frame(df)
        self.assertEqual(list(pub.columns), ['Ticker', 'Sector', 'Industry'])
        tmp = Path(tempfile.mkdtemp())
        try:
            path = tmp / 'screeners' / 'sip' / 'reports' / 'sip_candidates.csv'
            storage.atomic_write_csv(df, path)
            self.assertNotIn('Employees', path.read_text())
            twin = storage.internal_twin(path)
            self.assertIn('Tiny_Lab', twin.read_text())        # the trader's / GUIs' full copy keeps them
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Ledger(unittest.TestCase):
    def test_from_row_as_written(self):
        # a list CSV read back by pandas: the count as a float, the flags as bools / NaN
        f = E.ledger_fields({'Ticker': 'LAB', 'Employees': 4.0, 'Employees_Source': 'facts_yahoo', 'Tiny_Staff': True,
                             'Tiny_Lab': 'True'})
        self.assertEqual(f, {'employees': 4, 'employees_source': 'facts_yahoo', 'tiny_staff': True, 'tiny_lab': True})
        f = E.ledger_fields({'Ticker': 'NEW', 'Employees': float('nan'), 'Tiny_Staff': float('nan'),
                             'Tiny_Lab': float('nan')})
        self.assertEqual(f, {'employees': None, 'employees_source': '', 'tiny_staff': None, 'tiny_lab': None})

    def test_from_record(self):
        f = E.ledger_fields({'Ticker': 'LAB', 'Sector': 'Healthcare', 'Industry': 'Biotechnology'}, 'LAB', REC)
        self.assertEqual(f, {'employees': 4, 'employees_source': 'facts_yahoo', 'tiny_staff': True, 'tiny_lab': True})
        self.assertIsNone(E.ledger_fields({}, 'NEW', REC)['tiny_staff'])

    def test_trader_entry_fields(self):
        from osa_sip.broker.trader import Trader
        tmp = Path(tempfile.mkdtemp())
        try:
            write_info(tmp, 'var', 'TINY', {'fullTimeEmployees': 7}, T1)
            fake = types.SimpleNamespace(settings=types.SimpleNamespace(), day=datetime.date(2026, 11, 13),
                                         paths=types.SimpleNamespace(data_dir=tmp))
            with mock.patch.dict('os.environ', {'OSA_CORE_MAIN_DATA': ''}):
                # no file read in the buy path: nothing primed = unknown
                self.assertIsNone(Trader._staff_fields(fake, 'TINY', {'Ticker': 'TINY'})['employees'])
                with mock.patch.object(E, 'read_record', wraps=E.read_record) as rd:
                    Trader._staff_prime(fake, [{'Ticker': 'LAB', 'Employees': 4}])    # every row has the columns
                    self.assertEqual(rd.call_count, 0)
                    Trader._staff_prime(fake, [{'Ticker': 'TINY'}])               # the cycle start reads once
                    Trader._staff_prime(fake, [{'Ticker': 'TINY'}])               # once a day
                    f = Trader._staff_fields(fake, 'TINY', {'Ticker': 'TINY', 'Sector': 'Technology'})
                    self.assertEqual(rd.call_count, 1)
                self.assertEqual(f, {'employees': 7, 'employees_source': 'yahoo_info_cache', 'tiny_staff': True,
                                     'tiny_lab': False})
                f = Trader._staff_fields(fake, 'LAB', {'Ticker': 'LAB', 'Employees': 4, 'Tiny_Staff': True,
                                                        'Tiny_Lab': True, 'Employees_Source': 'facts_yahoo'})
                self.assertTrue(f['tiny_lab'])
                broken = types.SimpleNamespace(settings=None, day='x', paths=None)
                Trader._staff_prime(broken, [{'Ticker': 'X'}])                    # never raises
                with mock.patch.object(E, 'ledger_fields', side_effect=RuntimeError('boom')):
                    self.assertEqual(Trader._staff_fields(broken, 'X', {}), {})   # never raises
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Similar(unittest.TestCase):
    def test_features_and_labels(self):
        f = E.similar_features(4, 'Healthcare', 'Biotechnology')
        self.assertEqual(f, {'employees_band': 'under 10', 'tiny_staff': True, 'tiny_lab': True})
        self.assertEqual(E.similar_labels(f), ['tiny_staff', 'tiny_lab'])
        f = E.similar_features(30, 'Technology', 'Software')
        self.assertEqual(f, {'employees_band': '10-49', 'tiny_staff': True, 'tiny_lab': False})
        self.assertEqual(E.similar_labels(f), ['tiny_staff'])
        self.assertEqual(E.similar_labels(E.similar_features(5000, 'Healthcare', 'Biotechnology')), [])
        self.assertEqual(E.similar_features(None, 'Healthcare', 'Biotechnology'), {})     # unknown: left out
        self.assertEqual(E.similar_labels({}), [])


class Backfill(unittest.TestCase):
    CF = {'facts': {'dei': {'EntityNumberOfEmployees': {'units': {'employee': [
        {'val': 40, 'end': '2019-12-31', 'filed': '2020-03-10', 'form': '10-K', 'accn': 'a1'},
        {'val': 45, 'end': '2020-12-31', 'filed': '2021-03-01', 'form': '10-K', 'accn': 'a2'},
        {'val': 0, 'end': '2021-12-31', 'filed': '2022-03-01', 'form': '10-K', 'accn': 'a3'}]}}}}}

    def test_xbrl_at_the_time(self):
        self.assertEqual(E.xbrl_employees(self.CF, '2020-06-01')['employees'], 40)
        self.assertEqual(E.xbrl_employees(self.CF, '2021-03-01')['accn'], 'a2')
        self.assertEqual(E.xbrl_employees(self.CF, '2022-06-01')['employees'], 45)     # a 0 is unknown, skipped
        self.assertIsNone(E.xbrl_employees(self.CF, '2019-01-01'))
        self.assertIsNone(E.xbrl_employees({'facts': {'dei': {'EntityPublicFloat': {}}}}, '2022-01-01'))
        self.assertIsNone(E.xbrl_employees({}, '2022-01-01'))


class Replay(unittest.TestCase):
    def test_split(self):
        trips = [{'pnl': 10, 'employees': 4, 'sector': 'Healthcare', 'industry': 'Biotechnology'},
                 {'pnl': -5, 'employees': 4, 'sector': 'Healthcare', 'industry': 'Biotechnology'},
                 {'pnl': -7, 'employees': 20, 'sector': 'Technology', 'industry': 'Software'},
                 {'pnl': 3, 'employees': 900, 'sector': 'Healthcare', 'industry': 'Biotechnology'},
                 {'pnl': 0, 'employees': None, 'sector': '', 'industry': ''},
                 {'pnl': -2, 'employees': 0, 'sector': 'Healthcare', 'industry': 'Biotechnology'}]
        s = E.split(trips)
        self.assertEqual(s['tiny_staff'][True], {'win': 1, 'loss': 2, 'flat': 0, 'pnl': -2.0})
        self.assertEqual(s['tiny_staff'][False], {'win': 1, 'loss': 0, 'flat': 0, 'pnl': 3.0})
        self.assertEqual(s['tiny_staff'][None], {'win': 0, 'loss': 1, 'flat': 1, 'pnl': -2.0})    # unknown apart
        self.assertEqual(s['tiny_lab'][True], {'win': 1, 'loss': 1, 'flat': 0, 'pnl': 5.0})
        self.assertEqual(s['tiny_lab'][False], {'win': 1, 'loss': 1, 'flat': 0, 'pnl': -4.0})


if __name__ == '__main__':
    unittest.main()
