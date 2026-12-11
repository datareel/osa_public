# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Crowdfunded origin as evidence (osa_sip/crowdfunding.py, design rule 11/14): python3 -m unittest tests.test_crowdfunding

The rule on EDGAR submissions JSON (recent + older pages; True stands with a page unread, False needs every page),
the nightly refresh on fixtures (no network: a fake opener; the User-Agent from the environment only and never in a
file; missing = the cache unchanged; errors = unknown, never False; 7 day freshness; bounded; resumable), the run
record (restricted to the run's names), the row columns, the public scrub, the trader's entry line fields, the
similar-setups features and the replay split. The C++ run's columns are checked against the Python run in
tests/test_sip_run_cpp.py (CrowdfundingColumns).
"""
import datetime
import io
import json
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import crowdfunding as C  # noqa: E402

UA = 'Test Operator ops@example.invalid'
NOW = datetime.datetime(2026, 11, 14, 3, 0).timestamp()


def sub(forms, dates, files=()):
    return {'cik': '1', 'name': 'X', 'filings': {'recent': {'form': list(forms), 'filingDate': list(dates)},
                                                 'files': [{'name': n, 'filingCount': 1} for n in files]}}


def page(forms, dates):
    return {'form': list(forms), 'filingDate': list(dates)}


TICKERS = {'0': {'cik_str': 111, 'ticker': 'CFA', 'title': 'Crowd A'},
           '1': {'cik_str': 222, 'ticker': 'OLDCF', 'title': 'Old Crowd'},
           '2': {'cik_str': 333, 'ticker': 'PLAIN', 'title': 'Plain Co'},
           '3': {'cik_str': 444, 'ticker': 'FAIL', 'title': 'Fail Co'},
           '4': {'cik_str': 555, 'ticker': 'PAGEX', 'title': 'Page Error Co'},
           '5': {'cik_str': 666, 'ticker': 'BRK-B', 'title': 'Dash Co'}}
DOCS = {
    'https://www.sec.gov/files/company_tickers.json': TICKERS,
    'https://data.sec.gov/submissions/CIK0000000111.json': sub(['8-K', 'C-U', 'C', '10-Q'],
                                                               ['2026-01-02', '2021-04-30', '2019-03-01', '2025-11-01']),
    'https://data.sec.gov/submissions/CIK0000000222.json': sub(['10-K'], ['2026-03-01'],
                                                               ['CIK0000000222-submissions-001.json']),
    'https://data.sec.gov/submissions/CIK0000000222-submissions-001.json': page(['1-A', '1-K', 'S-1'],
                                                                                ['2017-05-01', '2018-04-30',
                                                                                 '2019-01-01']),
    'https://data.sec.gov/submissions/CIK0000000333.json': sub(['10-K', 'S-1'], ['2026-03-01', '2020-01-01'],
                                                               ['CIK0000000333-submissions-001.json']),
    'https://data.sec.gov/submissions/CIK0000000333-submissions-001.json': page(['10-Q', 'CT ORDER'],
                                                                                ['2015-01-01', '2014-01-01']),
    'https://data.sec.gov/submissions/CIK0000000555.json': sub(['10-K'], ['2026-03-01'],
                                                               ['CIK0000000555-submissions-001.json']),
    'https://data.sec.gov/submissions/CIK0000000666.json': sub(['DOS', '253G2'], ['2024-02-01', '2024-06-01']),
}


class FakeResp(io.BytesIO):
    headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Opener:
    """A fake urlopen: the fixture documents above, an HTTPError-like failure for anything else; records the
    requests (URL, User-Agent)."""

    def __init__(self, docs=None, fail=()):
        self.docs = DOCS if docs is None else docs
        self.fail = set(fail)
        self.calls = []

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.calls.append((url, req.get_header('User-agent')))
        if url in self.fail or url not in self.docs:
            raise OSError(f'HTTP 404 {url}')
        return FakeResp(json.dumps(self.docs[url]).encode())


class Rule(unittest.TestCase):
    def test_recent_forms(self):
        e = C.evaluate(sub(['8-K', 'C', 'C-AR', 'C-TR', 'c/a'], ['2026-01-01', '2020-02-03', '2021-04-01',
                                                                 '2022-05-05', '2020-03-01']), {}, '2026-11-14')
        self.assertIs(e['crowdfunded'], True)
        self.assertEqual(e['forms'], ['C', 'C-AR', 'C-TR', 'C/A'])
        self.assertEqual((e['first'], e['last'], e['as_of']), ('2020-02-03', '2022-05-05', '2026-11-14'))

    def test_reg_a_forms(self):
        for f in ('1-A', '1-A/A', '1-K', '1-SA', '1-U', '1-Z', 'DOS', '253G1', '253G2'):
            self.assertIs(C.evaluate(sub([f], ['2020-01-01']), {})['crowdfunded'], True, f)
        for f in ('S-1', '10-K', 'D', 'CT ORDER', '424B4', 'CORRESP', '144', 'S-1/A', 'DRS'):
            self.assertIs(C.evaluate(sub([f], ['2020-01-01']), {})['crowdfunded'], False, f)

    def test_older_pages(self):
        main = sub(['10-K'], ['2026-01-01'], ['p1.json', 'p2.json'])
        e = C.evaluate(main, {'p1.json': page(['10-Q'], ['2015-01-01']), 'p2.json': page(['1-A', 'C'],
                                                                                       ['2012-01-01', '2013-01-01'])})
        self.assertIs(e['crowdfunded'], True)
        self.assertEqual((e['forms'], e['first'], e['last']), (['1-A', 'C'], '2012-01-01', '2013-01-01'))
        self.assertIs(C.evaluate(main, {'p1.json': page(['10-Q'], ['x']), 'p2.json': page([], [])})['crowdfunded'],
                      False)

    def test_page_unread_is_unknown_not_false(self):
        main = sub(['10-K'], ['2026-01-01'], ['p1.json'])
        e = C.evaluate(main, {'p1.json': None})
        self.assertIsNone(e['crowdfunded'])
        self.assertIn('not read', e['error'])
        # found in recent: a page not read cannot undo it
        self.assertIs(C.evaluate(sub(['C'], ['2020-01-01'], ['p1.json']), {})['crowdfunded'], True)

    def test_malformed_documents(self):
        for doc in (None, [], {}, {'filings': {}}, {'filings': {'recent': []}}):
            self.assertIsNone(C.evaluate(doc, {})['crowdfunded'], doc)
        e = C.evaluate({'filings': {'recent': {'form': 'C', 'filingDate': 5}, 'files': 'x'}}, {})
        self.assertIs(e['crowdfunded'], False)          # no list of forms: nothing found, no pages listed
        self.assertEqual(C.older_pages({'filings': {'files': [{'name': '../etc.json'}, {'name': 'a/b.json'},
                                                              {'name': 'ok.json'}, 5]}}), ['ok.json'])


class Refresh(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.out = []

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def run_refresh(self, opener, env=None, symbols=('CFA', 'OLDCF', 'PLAIN', 'FAIL', 'PAGEX', 'BRK.B', 'NOCIK'),
                    now=NOW, **kw):
        return C.refresh(self.root, list(symbols) if symbols is not None else None,
                         env={'OSA_SEC_USER_AGENT': UA} if env is None else env, opener=opener,
                         sleep=lambda s: None, now=now, say=self.out.append, **kw)

    def test_flags_from_fixtures(self):
        op = Opener()
        st = self.run_refresh(op)
        self.assertEqual((st['symbols'], st['no_cik'], st['checked'], st['true'], st['false'], st['unknown']),
                         (7, 1, 6, 3, 1, 2))
        rec = C.read_record(self.root)
        got = {s: C.entry_of(rec, s)[0] for s in ('CFA', 'OLDCF', 'PLAIN', 'FAIL', 'PAGEX', 'BRK.B', 'NOCIK')}
        self.assertEqual(got, {'CFA': True, 'OLDCF': True, 'PLAIN': False, 'FAIL': None, 'PAGEX': None,
                               'BRK.B': True, 'NOCIK': None})
        self.assertEqual(C.entry_of(rec, 'CFA')[1:4], ('C,C-U', '2019-03-01', '2021-04-30'))
        self.assertEqual(C.entry_of(rec, 'OLDCF')[1:4], ('1-A,1-K', '2017-05-01', '2018-04-30'))
        # the User-Agent: every request carries it; it is in no file written
        self.assertTrue(op.calls and all(ua == UA for _, ua in op.calls))
        for p in self.root.rglob('*'):
            if p.is_file():
                self.assertNotIn('example.invalid', p.read_text(errors='replace'), p)
        self.assertFalse(any('example.invalid' in line for line in self.out))
        # CFA was found in recent: no older page asked for it; OLDCF needed its page
        urls = [u for u, _ in op.calls]
        self.assertIn('https://data.sec.gov/submissions/CIK0000000222-submissions-001.json', urls)

    def test_missing_user_agent_leaves_cache(self):
        self.run_refresh(Opener())
        before = C.cache_path(self.root).read_bytes()
        op = Opener()
        for env in ({}, {'OSA_SEC_USER_AGENT': '  '}):
            st = self.run_refresh(op, env=env, now=NOW + 30 * 86400)
            self.assertEqual(st['skipped'], 'no user agent')
        self.assertEqual(op.calls, [])
        self.assertEqual(C.cache_path(self.root).read_bytes(), before)
        self.assertIn('OSA_SEC_USER_AGENT not set', self.out[-1])

    def test_fresh_for_seven_days_unknown_retried(self):
        self.run_refresh(Opener())
        op = Opener()
        st = self.run_refresh(op, now=NOW + 86400)
        # the known ones (CFA, OLDCF, PLAIN, BRK.B) are fresh; FAIL and PAGEX (unknown) are read again
        self.assertEqual((st['fresh'], st['checked']), (4, 2))
        op = Opener()
        st = self.run_refresh(op, now=NOW + 8 * 86400)
        self.assertEqual(st['checked'], 6)

    def test_error_never_turns_false_into_unknown_store(self):
        # a lookup error on a CIK = unknown, never False; an earlier True is replaced only by a new read
        self.run_refresh(Opener(fail={'https://data.sec.gov/submissions/CIK0000000333.json'}), symbols=['PLAIN'])
        self.assertIsNone(C.entry_of(C.read_record(self.root), 'PLAIN')[0])

    def test_no_ticker_list_cache_unchanged(self):
        st = self.run_refresh(Opener(docs={}), symbols=['CFA'])
        self.assertEqual(st['skipped'], 'no ticker list')
        self.assertFalse(C.cache_path(self.root).exists())

    def test_bounded_and_rate(self):
        slept = []
        clock = iter(range(0, 10000))
        get = C.SecGet(UA, rate=4.0, opener=Opener(), sleep=slept.append, clock=lambda: next(clock) * 0.0)
        for _ in range(3):
            get.json('https://www.sec.gov/files/company_tickers.json')
        self.assertEqual(slept, [0.25, 0.25])
        st = self.run_refresh(Opener(), max_symbols=2)
        self.assertEqual(st['symbols'], 2)
        st = C.refresh(self.root, ['CFA'], env={'OSA_SEC_USER_AGENT': UA}, opener=Opener(), sleep=lambda s: None,
                       now=NOW + 99 * 86400, rate=50, say=self.out.append)
        self.assertEqual(st['checked'], 1)       # rate capped at 5 a second (not visible here; no error)

    def test_resumable_after_a_stop(self):
        class Boom(Opener):
            def __call__(self, req, timeout=None):
                if 'CIK0000000333' in req.full_url:
                    raise KeyboardInterrupt
                return super().__call__(req, timeout)
        with self.assertRaises(KeyboardInterrupt):
            self.run_refresh(Boom(), symbols=['CFA'] * 1 + ['OLDCF', 'PLAIN'])
        # the ticker list was cached; a rerun reads what is due
        st = self.run_refresh(Opener(), symbols=['CFA', 'OLDCF', 'PLAIN'])
        self.assertEqual((st['fresh'], st['checked']), (2, 1))

    def _many(self, n=200):
        d = C.sec_dir(self.root)
        d.mkdir(parents=True, exist_ok=True)
        (d / 'company_tickers.json').write_text(json.dumps(
            {str(i): {'cik_str': 1000 + i, 'ticker': f'T{i:03d}', 'title': 'x'} for i in range(n)}))
        return [f'T{i:03d}' for i in range(n)]

    def test_sec_429_or_403_stops_the_run(self):
        import urllib.error
        syms = self._many()
        for code in (429, 403):
            class Throttled(Opener):
                def __call__(self, req, timeout=None):
                    self.calls.append((req.full_url, req.get_header('User-agent')))
                    raise urllib.error.HTTPError(req.full_url, code, 'refused', {}, None)
            op = Throttled(docs={})
            st = self.run_refresh(op, symbols=syms)
            self.assertLessEqual(len(op.calls), 3, code)
            self.assertEqual(len(op.calls), 1, code)          # a 403 / 429 stops at once
            self.assertEqual(st['stopped'], f'SEC HTTP {code}')
            self.assertEqual(st['checked'], 0)
            self.assertTrue(any(f'SEC HTTP {code}' in line for line in self.out))
            self.assertFalse(any('example.invalid' in line for line in self.out))
        # the ticker list download refused: stop, the cache unchanged
        C.sec_dir(self.root).joinpath('company_tickers.json').unlink()
        op = Throttled(docs={})
        st = self.run_refresh(op, symbols=syms)
        self.assertEqual((len(op.calls), st['stopped'], st['skipped']), (1, 'SEC HTTP 403', 'sec stop'))

    def test_three_errors_in_a_row_stop_the_run(self):
        syms = self._many()
        op = Opener(docs={})                                   # every submissions request: OSError
        st = self.run_refresh(op, symbols=syms)
        self.assertEqual(len(op.calls), 3)
        self.assertIn('3 errors in a row', st['stopped'])
        self.assertEqual(st['checked'], 2)                     # the first two stored as unknown, kept for next night

    def test_failed_recheck_keeps_the_known_value(self):
        self.run_refresh(Opener(), symbols=['CFA', 'PLAIN'])
        rec = C.read_record(self.root)
        self.assertEqual((C.entry_of(rec, 'CFA')[0], C.entry_of(rec, 'PLAIN')[0]), (True, False))
        fail = {'https://data.sec.gov/submissions/CIK0000000111.json',
                'https://data.sec.gov/submissions/CIK0000000333.json'}
        later = NOW + 8 * 86400
        st = self.run_refresh(Opener(fail=fail), symbols=['CFA', 'PLAIN'], now=later)
        self.assertEqual(st['kept'], 2)
        rec = C.read_record(self.root)
        self.assertEqual(C.entry_of(rec, 'CFA'), (True, 'C,C-U', '2019-03-01', '2021-04-30', '2026-11-14'))
        self.assertEqual(C.entry_of(rec, 'PLAIN')[0], False)
        e = C.load_cache(self.root)['ciks']['0000000333']
        self.assertEqual((e['as_of'], e['checked'], e['last_try']), ('2026-11-14', NOW, later))
        self.assertIn('submissions', e['last_error'])
        # not tried again the same night; tried again (and refreshed) the next one
        op = Opener()
        self.assertEqual(self.run_refresh(op, symbols=['CFA', 'PLAIN'], now=later + 3600)['checked'], 0)
        st = self.run_refresh(Opener(), symbols=['CFA', 'PLAIN'], now=later + 86400)
        self.assertEqual(st['checked'], 2)
        self.assertEqual(C.load_cache(self.root)['ciks']['0000000333']['checked'], later + 86400)

    def test_recent_symbols(self):
        arch = self.root / 'screeners' / 'sip' / 'reports' / 'archive'
        (arch / 'history').mkdir(parents=True)
        (arch / 'sip_candidates_20261113_150000.csv').write_text('Ticker,X\nAAA,1\n^VIX,2\n')
        (arch / 'history' / 'sip_universe_20261112_150000.csv').write_text('Ticker,X\nBBB,1\nAAA,2\n')
        (arch / 'history' / 'sip_universe_20261101_150000.csv').write_text('Ticker,X\nOLD,1\n')
        (arch.parent / 'sip_candidates.csv').write_text('Ticker\nLIVE\n')
        got = C.recent_symbols(self.root, 3, datetime.datetime(2026, 11, 14, 2, 40))
        self.assertEqual(got, ['LIVE', 'AAA', 'BBB'])


class Record(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        C.refresh(self.root, ['CFA', 'PLAIN', 'FAIL'], env={'OSA_SEC_USER_AGENT': UA}, opener=Opener(),
                  sleep=lambda s: None, now=NOW, say=lambda t: None)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_restrict_to_the_run(self):
        st = types.SimpleNamespace(crowdfunding_effective=None)
        C.ensure_record(st, self.root)
        self.assertEqual(sorted(st.crowdfunding_effective['symbols']), ['CFA', 'FAIL', 'PLAIN'])
        C.restrict(st, ['cfa', 'ZZZ', None])
        self.assertEqual(sorted(st.crowdfunding_effective['symbols']), ['CFA'])
        C.ensure_record(st, self.root)          # once a run
        self.assertEqual(sorted(st.crowdfunding_effective['symbols']), ['CFA'])

    def test_no_cache_no_columns(self):
        st = types.SimpleNamespace(crowdfunding_effective=None)
        C.ensure_record(st, self.root / 'none')
        self.assertIsNone(st.crowdfunding_effective)
        row = {'Ticker': 'CFA'}
        self.assertEqual(C.add_columns(row, st), {'Ticker': 'CFA'})

    def test_broken_cache_file_never_raises(self):
        C.cache_path(self.root).write_text('{not json')
        st = types.SimpleNamespace(crowdfunding_effective=None)
        C.ensure_record(st, self.root)
        self.assertIsNone(st.crowdfunding_effective)
        C.cache_path(self.root).write_text(json.dumps({'ciks': {'1': 'x', '2': {'crowdfunded': 'yes'}},
                                                       'tickers': {'A': '1', 'B': '2', 'C': 5}}))
        t = C.table(C.load_cache(self.root))
        self.assertEqual(t, {'B': [None, '', '', '', '']})

    def test_row_columns_and_per_row_tolerance(self):
        st = types.SimpleNamespace(crowdfunding_effective=None)
        C.ensure_record(st, self.root)
        rows = {s: C.add_columns({'Ticker': s}, st) for s in ('CFA', 'PLAIN', 'FAIL', 'NEW')}
        self.assertEqual({s: r['Crowdfunded_Origin'] for s, r in rows.items()},
                         {'CFA': True, 'PLAIN': False, 'FAIL': None, 'NEW': None})
        self.assertEqual(list(rows['CFA'])[1:], list(C.COLUMNS))
        bad = types.SimpleNamespace(crowdfunding_effective={'symbols': {'X': [True]}})
        orig = C.row_columns
        try:
            C.row_columns = lambda *a: 1 / 0
            r = C.add_columns({'Ticker': 'X', 'SIP_Score': 5}, bad)
        finally:
            C.row_columns = orig
        self.assertEqual((r['SIP_Score'], r['Crowdfunded_Origin'], r['Crowdfunding_Forms']), (5, None, ''))


class Public(unittest.TestCase):
    def test_public_frame_drops_the_columns(self):
        from osa_sip import storage
        df = pd.DataFrame([{'Ticker': 'CFA', 'SIP_Score': 50, 'Crowdfunded_Origin': True, 'Crowdfunding_Forms': 'C',
                            'Crowdfunding_First': '2019-03-01', 'Crowdfunding_Last': '2021-04-30',
                            'Crowdfunding_As_Of': '2026-11-14'}])
        out = storage.public_frame(df)
        self.assertEqual(list(out.columns), ['Ticker', 'SIP_Score'])
        self.assertIn('Crowdfunded_Origin', df.columns)       # the internal frame keeps them


class Ledger(unittest.TestCase):
    def test_fields_from_row_or_record(self):
        self.assertEqual(C.ledger_fields({'Crowdfunded_Origin': 'True', 'Crowdfunding_Forms': 'C,C-U',
                                          'Crowdfunding_First': '2019-03-01', 'Crowdfunding_Last': float('nan')}),
                         {'crowdfunded_origin': True, 'crowdfunding_forms': 'C,C-U',
                          'crowdfunding_first': '2019-03-01', 'crowdfunding_last': ''})
        self.assertIsNone(C.ledger_fields({'Crowdfunded_Origin': float('nan')})['crowdfunded_origin'])
        rec = {'symbols': {'ABC': [False, '', '', '', '2026-11-14']}}
        self.assertIs(C.ledger_fields({'Ticker': 'ABC'}, 'ABC', rec)['crowdfunded_origin'], False)
        self.assertIsNone(C.ledger_fields({}, 'ZZZ', rec)['crowdfunded_origin'])
        self.assertIsNone(C.ledger_fields({}, 'ZZZ', None)['crowdfunded_origin'])

    def test_trader_entry_line_never_raises(self):
        from osa_sip.broker.trader import Trader
        t = Trader.__new__(Trader)
        t.day = datetime.date(2026, 11, 14)
        t.paths = types.SimpleNamespace(data_dir=Path('/nonexistent/osa_data'))
        t._crowdfunding_prime([{'Ticker': 'ABC'}])        # no cache file: an empty record, no error
        self.assertEqual(t._crowdfunding_fields('ABC', {'Ticker': 'ABC'})['crowdfunded_origin'], None)
        self.assertIs(t._crowdfunding_fields('ABC', {'Crowdfunded_Origin': True})['crowdfunded_origin'], True)
        self.assertEqual(t._crowdfunding_fields('ABC', None)['crowdfunded_origin'], None)
        orig = C.ledger_fields
        try:
            C.ledger_fields = lambda *a, **k: 1 / 0
            self.assertEqual(t._crowdfunding_fields('ABC', {}), {})
        finally:
            C.ledger_fields = orig


class Similar(unittest.TestCase):
    def test_features_labels_split(self):
        self.assertEqual(C.similar_features('True'), {'crowdfunded_origin': True})
        self.assertEqual(C.similar_features(False), {'crowdfunded_origin': False})
        self.assertEqual(C.similar_features(None), {})
        self.assertEqual(C.similar_labels({'crowdfunded_origin': True}), ['crowdfunded'])
        self.assertEqual(C.similar_labels({'crowdfunded_origin': False}), [])
        s = C.split([{'pnl': 5, 'crowdfunded': True}, {'pnl': -3, 'crowdfunded': True}, {'pnl': 0},
                     {'pnl': -1, 'crowdfunded': 'x'}])
        self.assertEqual(s[True], {'n': 2, 'win': 1, 'loss': 1, 'flat': 0, 'pnl': 2.0})
        self.assertEqual(s[None]['n'], 2)


if __name__ == '__main__':
    unittest.main()
