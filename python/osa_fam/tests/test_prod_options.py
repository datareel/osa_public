# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The osa_prod osa_fam_hold options and sources record / replay in DEV (parity recheck hold rows 1.11, 1.13, 3.5):
--no-fund-fetch, --fund-max-age-hours, --no-reports, --fetch-funds-only on osa_fam_long_holds.py, no token option on
osa_fam_analyzer.py, and OSA_FAM_SOURCES_RECORD / _REPLAY (the Finviz Elite tables and the Nasdaq split calendar in
osa_prod's sources.json form). Offline: every download is a fake, the token values are test data."""

import datetime
import io
import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_hold'))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_hold', 'tests'))

import hold_fakes as F  # noqa: E402
from osa_fam import cli, longhold_cli, pipeline, toxic  # noqa: E402
from osa_fam.config import Settings  # noqa: E402
from osa_fam.longhold import FamModel, FamSettings  # noqa: E402
from osa_hold.run import Runner  # noqa: E402
from get_market_data.finvizelite import client  # noqa: E402

for _name in ('FINVIZ_AUTH_TOKEN', 'OSA_FAM_SOURCES_RECORD', 'OSA_FAM_SOURCES_REPLAY', 'OSA_FAM_RECORD',
              'OSA_FAM_REPLAY'):
    os.environ.pop(_name, None)

TABLE_COLS = {'overview': ['No.', 'Ticker', 'Company', 'Sector', 'Industry', 'Market Cap', 'P/E', 'Price'],
              'valuation': ['No.', 'Ticker', 'Forward P/E', 'PEG', 'P/B'],
              'financial': ['No.', 'Ticker', 'Return on Equity', 'Current Ratio'],
              'ownership': ['No.', 'Ticker', 'Shares Float', 'Short Float']}
ROWS = {'NASDAQ': ['AAA', 'NA'], 'NYSE': ['BBB'], 'AMEX': []}       # NA: a real ticker that must stay text


def cell(table, col, ticker):
    if col == 'No.':
        return '1'
    if col == 'Ticker':
        return ticker
    if col in ('Company', 'Sector', 'Industry'):
        return f"{ticker} {col}"
    return {'Market Cap': '1500.5', 'Shares Float': '12.5', 'Short Float': '3.10%'}.get(col, '12.25')


def body(table, exchange):
    cols = TABLE_COLS[table]
    lines = [','.join(f'"{c}"' for c in cols)]
    lines += [','.join(f'"{cell(table, c, t)}"' for c in cols) for t in ROWS[exchange]]
    return ('\n'.join(lines) + '\n').encode()


NASDAQ_DOC = {'data': {'rows': [{'symbol': 'AAA', 'ratio': '1 : 10', 'executionDate': '11/10/2026'}]}}


class SourcesTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.env = mock.patch.dict(os.environ, {})
        self.env.start()
        for k in ('OSA_FAM_SOURCES_RECORD', 'OSA_FAM_SOURCES_REPLAY'):
            os.environ.pop(k, None)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def live_fakes(self):
        views = {v: k for k, v in client.VIEW_CODES.items() if k in TABLE_COLS}
        exch = {v: k for k, v in client.EXCHANGE_CODES.items() if v}
        calls = []

        def fetch_raw(url, timeout):
            q = dict(x.split('=', 1) for x in url.split('?', 1)[1].split('&'))
            table = views[int(q['v'])]
            exchange = next(exch[c] for c in q['f'].replace('%2C', ',').split(',') if c in exch)
            calls.append((table, exchange))
            return body(table, exchange)
        no_wait = types.SimpleNamespace(sleep=lambda s: None, monotonic=time.monotonic)
        return calls, [mock.patch.object(client, '_fetch_raw', fetch_raw), mock.patch.object(client, 'time', no_wait),
                       mock.patch.object(toxic, 'nasdaq_split_doc', lambda url=None: calls.append('nasdaq') or NASDAQ_DOC)]

    def load(self, **kw):
        return pipeline.load_sources(Settings(**kw), datetime.datetime(2026, 11, 20, 18, 0))

    def test_record_then_replay(self):
        calls, patches = self.live_fakes()
        rec = self.dir / 'rec'
        os.environ['OSA_FAM_SOURCES_RECORD'] = str(rec)
        for p in patches:
            p.start()
        try:
            elite, calendar = self.load(finviz_auth='test-dummy')
        finally:
            for p in patches:
                p.stop()
        self.assertEqual(len([c for c in calls if c != 'nasdaq']), 12)       # 4 tables x 3 exchanges
        self.assertEqual(set(elite), {'AAA', 'BBB', 'NA'})
        self.assertEqual(elite['AAA']['Market_Cap'], 1500.5e6)
        self.assertIn('AAA', calendar)
        saved = json.loads((rec / 'sources.json').read_text())
        self.assertEqual(sorted(saved), ['finviz', 'nasdaq'])
        self.assertEqual(saved['finviz']['overview']['NASDAQ']['cols'], TABLE_COLS['overview'])
        self.assertEqual(saved['finviz']['overview']['NASDAQ']['rows'][1][1], 'NA')
        self.assertEqual(saved['finviz']['valuation']['AMEX'], {'cols': TABLE_COLS['valuation'], 'rows': []})
        self.assertEqual(saved['nasdaq'], NASDAQ_DOC)
        # the replay: no request, no token needed, the same sources
        os.environ.pop('OSA_FAM_SOURCES_RECORD')
        os.environ['OSA_FAM_SOURCES_REPLAY'] = str(rec)
        with mock.patch.object(client, '_fetch_raw', side_effect=AssertionError('no request in a replay')), \
                mock.patch.object(toxic, 'nasdaq_split_doc', side_effect=AssertionError('no request in a replay')):
            elite2, calendar2 = self.load(finviz_auth='')
        self.assertEqual(json.dumps(elite2, sort_keys=True, default=str), json.dumps(elite, sort_keys=True, default=str))
        self.assertEqual(calendar2, calendar)

    def test_replay_missing_parts(self):
        rep = self.dir / 'rep'
        rep.mkdir()
        (rep / 'sources.json').write_text(json.dumps({'finviz': {'overview': {'NASDAQ': {'cols': [], 'rows': []}}}}))
        os.environ['OSA_FAM_SOURCES_REPLAY'] = str(rep)
        with self.assertLogs('osa_fam.pipeline', 'ERROR') as logs:
            elite, calendar = self.load(split_calendar=False)
        self.assertEqual((elite, calendar), ({}, {}))
        self.assertIn('NYSE not in the replayed sources', '\n'.join(logs.output))

    def test_raw_table_round_trip(self):
        raw = body('overview', 'NASDAQ')
        with mock.patch.object(client, '_fetch_raw', lambda url, timeout: raw):
            live = client._fetch_csv('https://example/export', 5)
        again = client.frame_from_raw_table(client.raw_table(raw))
        self.assertEqual(live.to_dict(orient='records'), again.to_dict(orient='records'))
        self.assertEqual(client.raw_table(b''), {'cols': [], 'rows': []})
        self.assertEqual(list(client.frame_from_raw_table({'cols': []}).columns), ['Ticker'])


class LongHoldOptionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        seed = self.root / 'seed.txt'
        seed.write_text(' '.join(t for t in F.STOCKS if t not in ('SPY', 'AAPL', 'JNJ')))
        import osa_hold.universe as U
        self._seed = U.seed_table.__defaults__
        U.seed_table.__defaults__ = (seed,)
        rep = self.root / 'sources'
        rep.mkdir()
        (rep / 'sources.json').write_text(json.dumps({'nasdaq': {'data': {'rows': []}}}))   # no Nasdaq request
        self.env = mock.patch.dict(os.environ, {'OSA_FAM_SOURCES_REPLAY': str(rep)})
        self.env.start()
        os.environ.pop('FINVIZ_AUTH_TOKEN', None)

    def tearDown(self):
        import osa_hold.universe as U
        U.seed_table.__defaults__ = self._seed
        self.env.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def model(self, *argv):
        """A FamModel with the options of argv applied the way the command line does."""
        from osa_hold.cli import build_parser
        args = build_parser('x', '', FamSettings(), 'v', longhold_cli.add_options).parse_args(list(argv))
        m = FamModel(FamSettings(pool_source='seed', split_calendar=False, min_market_cap=0))
        longhold_cli.apply_options(m, args)
        return m

    def test_options_parse(self):
        m = self.model('--no-fund-fetch', '--fund-max-age-hours', '5.5', '--no-reports')
        self.assertEqual((m.no_fund_fetch, m.write_reports, m.s.fund_max_age_hours), (True, False, 5.5))
        m = self.model()
        self.assertEqual((m.no_fund_fetch, m.write_reports, m.s.fund_max_age_hours), (False, True, 72.0))
        self.assertEqual(longhold_cli.main(['--data-dir', str(self.root), '--fund-max-age-hours', 'x'],
                                           provider=F.HoldProvider()), 64)

    def test_analyzer_options_as_prod(self):
        # 11/21/2026 (hold N1): --min-coverage / --include-etfs / --no-split-calendar as osa_fam_hold.cpp:156-158
        m = self.model('--min-coverage', '0.7', '--include-etfs', '--no-split-calendar')
        fs = m.fam_settings()
        self.assertEqual((fs.min_coverage, fs.include_etfs, fs.split_calendar), (0.7, True, False))
        m = self.model()
        fs = m.fam_settings()
        self.assertEqual((fs.min_coverage, fs.include_etfs), (0.5, False))
        self.assertFalse(fs.split_calendar)                 # the test model's own setting is kept without the flag
        from osa_hold.cli import build_parser
        args = build_parser('x', '', FamSettings(), 'v', longhold_cli.add_options).parse_args([])
        m = FamModel(FamSettings())
        longhold_cli.apply_options(m, args)
        self.assertTrue(m.fam_settings().split_calendar)    # the built-in default: read
        self.assertEqual(longhold_cli.main(['--data-dir', str(self.root), '--min-coverage', 'x'],
                                           provider=F.HoldProvider()), 64)

    def test_no_fund_fetch_reads_the_cache_only(self):
        provider = F.HoldProvider()
        res = Runner(self.model('--no-fund-fetch'), self.root, provider, F.NOW).run()
        self.assertFalse(any(c[0] == 'info' for c in provider.calls))       # no company profile read
        self.assertFalse(res.rows)
        # a fresh cache entry is still used
        Runner(self.model(), self.root, F.HoldProvider(), F.NOW).run()
        provider = F.HoldProvider()
        res = Runner(self.model('--no-fund-fetch'), self.root, provider, F.NOW).run()
        self.assertFalse(any(c[0] == 'info' for c in provider.calls))
        self.assertTrue(res.rows)

    def test_fund_max_age_hours(self):
        Runner(self.model(), self.root, F.HoldProvider(), F.NOW).run()
        cache = self.root / 'var' / 'osa_fam' / 'fundamentals' / 'PG.json'
        old = json.loads(cache.read_text())
        old['epoch'] = time.time() - 10 * 3600
        cache.write_text(json.dumps(old))
        provider = F.HoldProvider()
        Runner(self.model('--fund-max-age-hours', '24'), self.root, provider, F.NOW).run()
        self.assertNotIn(('info', 'PG'), provider.calls)                    # 10 h old: still fresh
        provider = F.HoldProvider()
        Runner(self.model('--fund-max-age-hours', '6'), self.root, provider, F.NOW).run()
        self.assertIn(('info', 'PG'), provider.calls)                       # too old: read again

    def test_no_reports(self):
        res = Runner(self.model('--no-reports'), self.root, F.HoldProvider(), F.NOW).run()
        self.assertIn('PG', res.picks)
        self.assertFalse((self.root / 'fam' / 'PG').exists())
        self.assertTrue((self.root / 'screeners' / 'fam' / 'reports' / 'fam_top10.csv').exists())

    def test_fetch_funds_only(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = longhold_cli.main(['--data-dir', str(self.root), '--log-level', 'ERROR', '--fetch-funds-only',
                                      'PG', 'SPY'], provider=F.HoldProvider())
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue().strip().splitlines()[-1]), {'failed': {'SPY': {'fund': True}}})
        self.assertTrue((self.root / 'var' / 'osa_fam' / 'fundamentals' / 'PG.json').exists())
        self.assertFalse((self.root / 'screeners' / 'fam' / 'reports' / 'fam_top10.csv').exists())   # no plan run
        out = io.StringIO()
        with redirect_stdout(out):
            longhold_cli.main(['--data-dir', str(self.root), '--log-level', 'ERROR', '--fetch-funds-only',
                               '--no-fund-fetch', 'PG'], provider=F.HoldProvider())
        self.assertEqual(json.loads(out.getvalue().strip().splitlines()[-1]), {'failed': {'PG': {'error': 'not read'}}})


class TokenOptionTests(unittest.TestCase):
    def test_no_token_on_the_command_line(self):
        self.assertNotIn('--finviz-auth', cli.build_parser().format_help())
        with redirect_stdout(io.StringIO()), mock.patch('sys.stderr', io.StringIO()):
            self.assertEqual(cli.main(['--finviz-auth', 'test-dummy', 'AAPL']), cli.EXIT_USAGE)


if __name__ == '__main__':
    unittest.main()
