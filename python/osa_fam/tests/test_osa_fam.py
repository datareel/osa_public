# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests: python3 -m unittest discover -s tests   (run from python/osa_fam)
No network is used; tests.fakes supplies the company profiles.
"""

from __future__ import annotations

import datetime
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from fakes import ACB, PARTIAL, STRONG, WEAK, FakeProvider  # noqa: E402
from osa_fam import cli, swing_trade_cli  # noqa: E402
from osa_fam.config import Paths  # noqa: E402
from osa_fam.fundamentals import extract  # noqa: E402
from osa_fam.legacy import swing_trade_analysis  # noqa: E402
from osa_fam.scoring import fam_score  # noqa: E402
from osa_fam.storage import run_lock  # noqa: E402
from osa_fam.watchlists import watchlist_tickers  # noqa: E402

# Offline: the tests never reach a live data feed, the broker or the website with the user's own keys
for _name in ('FINVIZ_AUTH_TOKEN', 'WEBULL_PAPER_APP_KEY', 'WEBULL_PAPER_APP_SECRET', 'OSA_UPLOAD_KEY'):
    os.environ.pop(_name, None)

# The original output for ACB, as printed by make_stock_profile.py (with today's "current" spelling)
ACB_EXPECTED = """\
***** ACB has 1761 full time employees
*** ACB is a high float stock at 198,144,771 publicly traded shares
*** ACB has a high short interest greater than 5% and less than 20% at 16.31
* ACB has a negative forward PE of -19.77
* ACB has a negative return on equity at -0.29
* ACB has a negative EBITDA at -205,776,000
***** ACB has an enterprise value greater than its market cap 1,716,441,216 > 1,687,887,616
*** ACB average volume is between 1M and 20M at 5,041,484
* ACB current price of 8.5 is at or above its target high price of 6.94
***** ACB current price of 8.5 is above its target low price of 6.73
***** ACB current price of 8.5 is below its 52 high price of 18.98
***** ACB current price of 8.5 is above its 52 low price of 5.85

Swing trade score for ACB = 20 points out of 60 possible or 33%
sts_csv1:ACB, 20, 60, 33, 11/13/2021
"""


def run_cli(data_dir: Path, *extra) -> int:
    return cli.main(['--data-dir', str(data_dir), '--request-delay', '0', '--log-level', 'ERROR',
                     '--no-split-calendar', *extra],
                    provider=FakeProvider())


class LegacyTests(unittest.TestCase):
    def test_acb_example(self):
        r = swing_trade_analysis('ACB', ACB, datetime.datetime(2021, 11, 13, 23, 12, 53), 1636863173)
        self.assertEqual((r['Legacy_Score'], r['Legacy_Max'], r['Legacy_Percent']), (20, 60, 33))
        self.assertIn(ACB_EXPECTED, r['text'])
        self.assertTrue(r['text'].startswith('Swing Trade Analysis\nSaturday November 13, 2021 23:12:53 PM\n'
                                             'Epoch Time: 1636863173\nACB [NMS]\n'))
        self.assertIn('Short Interest = 16.31%', r['text'])
        self.assertIn('sts_csv2:33, ACB, 11/13/2021, 8.5, -2.541, -19.76744, 20.088, -0.29036, 16.31', r['text'])

    def test_missing_values_count_as_zero(self):
        r = swing_trade_analysis('X', {})
        self.assertIn('* X has 0 full time employees', r['text'])
        self.assertIn('* X is not shortable', r['text'])
        self.assertIn('Trailing PE = 0', r['text'])

    def test_command_line_tool(self):
        import io
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            code = swing_trade_cli.main(['ACB', 'EMPTY', '-o', tmp], provider=FakeProvider(),
                                        now=datetime.datetime(2021, 11, 13, 23, 12, 53), out=out)
            self.assertEqual(code, swing_trade_cli.EXIT_PARTIAL)     # EMPTY has no profile
            self.assertIn('Swing trade score for ACB = 20 points out of 60', out.getvalue())
            saved = list(Path(tmp).glob('ACB_swing_trade_analysis_*.txt'))
            self.assertEqual(len(saved), 1)
            self.assertIn('sts_csv1:ACB, 20, 60, 33', saved[0].read_text())
        out = io.StringIO()
        self.assertEqual(swing_trade_cli.main(['-q', 'ACB'], provider=FakeProvider(), out=out), 0)
        self.assertEqual(out.getvalue(), 'ACB: 20/60 (33%)\n')
        self.assertEqual(swing_trade_cli.main(['bad!'], provider=FakeProvider()), swing_trade_cli.EXIT_USAGE)


class ScoreTests(unittest.TestCase):
    def test_debt_to_equity_is_a_ratio(self):
        self.assertAlmostEqual(extract(ACB)['Debt_To_Equity'], 0.20088)

    def test_short_percent_from_shares(self):
        self.assertAlmostEqual(extract(ACB)['Short_Percent_Of_Float'], 32318957 / 198144771)

    def test_strong_company(self):
        s, checks = fam_score(extract(STRONG))
        self.assertEqual((s['FAM_Score'], s['FAM_Rating'], s['Coverage']), (100.0, 'Strong', 1.0))
        self.assertEqual(sum(c['Max'] for c in checks), 100)

    def test_weak_company(self):
        s, _ = fam_score(extract(WEAK))
        self.assertLess(s['FAM_Score'], 30)
        self.assertEqual(s['FAM_Rating'], 'Poor')

    def test_acb_new_score(self):
        s, checks = fam_score(extract(ACB))
        by = {c['Check']: c for c in checks}
        self.assertEqual(by['EPS (ttm)']['Points'], 0)
        self.assertEqual(by['Debt / equity']['Points'], 10)    # 0.20: low debt
        self.assertIsNone(by['Current ratio']['Points'])        # not in the 2021 profile
        self.assertEqual(s['FAM_Points_Available'], 36)
        self.assertEqual(s['FAM_Rating'], 'Limited data')      # under half of the points had data
        self.assertLess(s['FAM_Score'], 30)

    def test_missing_data_is_left_out(self):
        s, checks = fam_score(extract(PARTIAL))
        self.assertEqual(s['FAM_Points_Available'], 5)
        self.assertEqual(s['FAM_Score'], 100.0)                 # 5 of the 5 points that had data
        self.assertEqual(s['FAM_Rating'], 'Limited data')
        self.assertEqual(sum(c['Points'] is None for c in checks), len(checks) - 1)


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.paths = Paths(self.data)

    def tearDown(self):
        self.tmp.cleanup()

    def test_full_run(self):
        self.assertEqual(run_cli(self.data, 'STRONG', 'WEAK', 'ACB', 'EMPTY', 'BAD'), cli.EXIT_PARTIAL)
        summary = pd.read_csv(self.paths.summary / 'fam_summary.csv')
        self.assertEqual(list(summary['Ticker']), ['STRONG', 'WEAK', 'ACB'])   # ACB: limited data
        self.assertEqual(list(summary['Rank']), [1, 2, 3])
        self.assertNotIn('Legacy_Score', summary.columns)       # the swing trade analysis is a separate tool
        folder = self.paths.ticker('STRONG')
        page = (folder / 'STRONG.html').read_text()
        self.assertIn('../css/osa_fam.css', page)
        self.assertIn('Strong Co &lt;b&gt;', page)          # escaped
        self.assertNotIn('href="javascript:', page)          # unsafe website link dropped
        self.assertEqual(list(folder.glob('STRONG_swing_trade_analysis_*.txt')), [])
        self.assertNotIn('swing trade', page.lower())
        self.assertEqual(len(list(folder.glob('STRONG_checks_*.csv'))), 1)
        html = (self.paths.summary / 'fam_summary.html').read_text()
        self.assertIn('href="../STRONG/STRONG.html"', html)
        self.assertTrue((self.paths.css / 'osa_fam.css').exists())

    def test_limited_data_ranks_last(self):
        run_cli(self.data, 'PARTIAL', 'STRONG', 'WEAK')
        summary = pd.read_csv(self.paths.summary / 'fam_summary.csv')
        self.assertEqual(list(summary['Ticker']), ['STRONG', 'WEAK', 'PARTIAL'])

    def test_summary_merges_runs(self):
        run_cli(self.data, 'STRONG')
        run_cli(self.data, 'WEAK')
        summary = pd.read_csv(self.paths.summary / 'fam_summary.csv')
        self.assertEqual(sorted(summary['Ticker']), ['STRONG', 'WEAK'])
        run_cli(self.data, 'WEAK', '--replace-summary')
        self.assertEqual(list(pd.read_csv(self.paths.summary / 'fam_summary.csv')['Ticker']), ['WEAK'])

    def test_watchlists(self):
        wl = self.paths.profiles / 'alice' / 'watchlists'
        (wl / 'archive').mkdir(parents=True)
        (wl / 'tech.txt').write_text('# NAME:Tech\nstrong, WEAK  # comment\n\nB@D\n')
        (wl / 'skip.txt').write_text('# NAME:Skip\n# PROC:NO\nACB\n')
        (wl / 'archive' / 'old.txt').write_text('PARTIAL\n')
        self.assertEqual(watchlist_tickers(self.paths.profiles), ['STRONG', 'WEAK'])
        self.assertEqual(run_cli(self.data, '--watchlists'), cli.EXIT_OK)

    def test_now_hook(self):
        # 11/21/2026 (hold N5): --now 'YYYY-MM-DD HH:MM:SS' pins the run's time, as osa_prod's analyze --now
        self.assertEqual(run_cli(self.data, 'STRONG', '--now', '2026-11-20 17:00:00'), cli.EXIT_OK)
        folder = self.paths.ticker('STRONG')
        self.assertEqual([p.name for p in folder.glob('STRONG_checks_*.csv')], ['STRONG_checks_20261120_170000.csv'])
        self.assertEqual(run_cli(self.data, 'STRONG', '--now', '2026-11-20'), cli.EXIT_USAGE)
        self.assertEqual(run_cli(self.data, 'STRONG', '--now', '2026-13-01 00:00:00'), cli.EXIT_USAGE)

    def test_usage_and_failures(self):
        self.assertEqual(run_cli(self.data), cli.EXIT_USAGE)
        self.assertEqual(run_cli(self.data, 'bad ticker!'), cli.EXIT_USAGE)
        self.assertEqual(run_cli(self.data, 'EMPTY'), cli.EXIT_FAILED)
        with run_lock(self.paths.fam):
            self.assertEqual(run_cli(self.data, 'STRONG'), cli.EXIT_BUSY)


class EliteTests(unittest.TestCase):
    """Finviz Elite fundamentals as the primary source, with Yahoo filling the gaps."""

    @staticmethod
    def _tables(ticker='ELT'):
        overview = pd.DataFrame([{'Ticker': ticker, 'Company': 'Elite Co', 'Sector': 'Technology',
                                  'Industry': 'Software', 'Price': 50.0, 'Market Cap': 5e9}])
        valuation = pd.DataFrame([{'Ticker': ticker, 'P/E': 20.0, 'Forward P/E': 18.0, 'PEG': 1.2, 'P/S': 4.0,
                                   'P/B': 3.0, 'Sales Growth Past 5 Years': '12%', 'EPS Growth This Year': '25%'}])
        financial = pd.DataFrame([{'Ticker': ticker, 'Return on Equity': '18%', 'Return on Assets': '9%',
                                   'Profit Margin': '15%', 'Operating Margin': '20%', 'Gross Margin': '60%',
                                   'Current Ratio': 2.1, 'Quick Ratio': 1.8, 'Total Debt/Equity': 0.4,
                                   'Dividend Yield': '1.5%'}])
        ownership = pd.DataFrame([{'Ticker': ticker, 'Shares Float': 1.0e8, 'Average Volume': 2.0e6,
                                   'Short Float': '5%', 'Short Ratio': 3.0, 'Insider Ownership': '2%',
                                   'Institutional Ownership': '70%'}])
        return {'overview': overview, 'valuation': valuation, 'financial': financial, 'ownership': ownership}

    def test_extract_elite_units(self):
        from osa_fam.elite import extract_elite, merge_fundamentals
        f = extract_elite({'Ticker': 'X', 'P/E': '20', 'Return on Equity': '18%', 'Total Debt/Equity': '0.4',
                           'Dividend Yield': '1.5%', 'Market Cap': 5e9, 'Company': 'X Co'})
        self.assertAlmostEqual(f['Trailing_PE'], 20.0)
        self.assertAlmostEqual(f['ROE'], 0.18)             # percent -> fraction
        self.assertAlmostEqual(f['Debt_To_Equity'], 0.4)   # Finviz reports a ratio; used as-is
        self.assertAlmostEqual(f['Dividend_Yield'], 0.015)
        self.assertEqual(f['Company'], 'X Co')
        # merge: Elite wins where present, the Yahoo base fills the rest
        merged = merge_fundamentals({'Trailing_PE': 99.0, 'Beta': 1.3, 'Price': None, 'Target_Mean': None},
                                    {'Trailing_PE': 20.0})
        self.assertAlmostEqual(merged['Trailing_PE'], 20.0)
        self.assertAlmostEqual(merged['Beta'], 1.3)

    def test_elite_primary_with_empty_yahoo(self):
        """A ticker Yahoo has no profile for still scores from the Elite fundamentals."""
        from osa_fam.pipeline import run
        from osa_fam.config import Settings
        tables = self._tables('ELT')
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            result = run(['ELT'], Settings(request_delay=0, split_calendar=False), paths, FakeProvider(),
                         now=datetime.datetime(2026, 10, 18), elite_downloader=lambda t: tables[t])
        self.assertEqual([r['Ticker'] for r in result.rows], ['ELT'])
        row = result.rows[0]
        self.assertEqual(row['Company'], 'Elite Co')
        self.assertAlmostEqual(row['Trailing_PE'], 20.0)
        self.assertAlmostEqual(row['ROE'], 0.18)
        self.assertAlmostEqual(row['Market_Cap'], 5e9)
        self.assertAlmostEqual(row['Revenue_Growth'], 0.12)

    def test_elite_overrides_yahoo(self):
        """When both have the field, Elite is primary."""
        from osa_fam.pipeline import run
        from osa_fam.config import Settings
        tables = self._tables('STRONG')      # STRONG also has a Yahoo profile in the fakes
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            result = run(['STRONG'], Settings(request_delay=0, split_calendar=False), paths, FakeProvider(),
                         now=datetime.datetime(2026, 10, 18), elite_downloader=lambda t: tables[t])
        row = result.rows[0]
        self.assertAlmostEqual(row['Trailing_PE'], 20.0)        # the Elite value, not STRONG's Yahoo P/E
        self.assertAlmostEqual(row['Revenue_Growth'], 0.12)

    def test_warns_without_token(self):
        """With no Elite token and no injected downloader, FAM warns that it is Yahoo-only."""
        from osa_fam.pipeline import run
        from osa_fam.config import Settings
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertLogs('osa_fam.pipeline', level='WARNING') as cm:
                run(['STRONG'], Settings(request_delay=0, split_calendar=False), Paths(Path(tmp)), FakeProvider(),
                    now=datetime.datetime(2026, 10, 18))
        self.assertTrue(any('Finviz Elite token not set' in m for m in cm.output))


class FundTests(unittest.TestCase):
    """ETFs and funds are left out of the analysis and the output."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.paths = Paths(self.data)

    def tearDown(self):
        self.tmp.cleanup()

    def test_is_fund(self):
        from osa_fam.fundamentals import is_fund
        self.assertTrue(is_fund({'Quote_Type': 'ETF'}))
        self.assertTrue(is_fund({'Industry': 'Exchange Traded Fund'}))
        self.assertFalse(is_fund({'Quote_Type': 'EQUITY', 'Industry': 'Software'}))
        self.assertFalse(is_fund(None))

    def test_etf_skipped(self):
        self.assertEqual(run_cli(self.data, 'STRONG', 'SPY'), cli.EXIT_OK)
        summary = pd.read_csv(self.paths.summary / 'fam_summary.csv')
        self.assertEqual(list(summary['Ticker']), ['STRONG'])
        self.assertFalse(self.paths.ticker('SPY').exists())

    def test_only_etfs_is_not_a_failure(self):
        self.assertEqual(run_cli(self.data, 'SPY'), cli.EXIT_OK)

    def test_include_etfs(self):
        self.assertEqual(run_cli(self.data, 'STRONG', 'SPY', '--include-etfs'), cli.EXIT_OK)
        self.assertIn('SPY', set(pd.read_csv(self.paths.summary / 'fam_summary.csv')['Ticker']))

    def test_earlier_etf_report_dropped(self):
        run_cli(self.data, 'STRONG', 'SPY', '--include-etfs')
        run_cli(self.data, 'SPY')            # now skipped: its report goes to the archive
        self.assertFalse((self.paths.ticker('SPY') / 'SPY.html').exists())
        self.assertTrue((self.paths.ticker('SPY') / 'archive' / 'SPY.html').exists())
        run_cli(self.data, 'WEAK')
        self.assertEqual(sorted(pd.read_csv(self.paths.summary / 'fam_summary.csv')['Ticker']), ['STRONG', 'WEAK'])

    def test_elite_etf_skipped_without_yahoo(self):
        from osa_fam.pipeline import run
        from osa_fam.config import Settings
        tables = EliteTests._tables('QQQ')
        tables['overview'].loc[0, 'Industry'] = 'Exchange Traded Fund'
        provider = FakeProvider()
        result = run(['QQQ'], Settings(request_delay=0, split_calendar=False), self.paths, provider,
                     now=datetime.datetime(2026, 10, 18), elite_downloader=lambda t: tables[t])
        self.assertEqual(result.skipped, {'QQQ': 'ETF or fund'})
        self.assertEqual(result.rows, [])


class ToxicTests(unittest.TestCase):
    """Toxic assets: reverse splits with severe distress or delisting risk."""
    NOW = datetime.datetime(2026, 10, 18, 18, 0)

    def _run(self, tickers, calendar_rows=None, provider=None):
        from osa_fam.pipeline import run
        from osa_fam.config import Settings
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = Paths(Path(self.tmp.name))
        downloader = (lambda: calendar_rows) if calendar_rows is not None else None
        return run(tickers, Settings(request_delay=0, split_calendar=False), self.paths, provider or FakeProvider(),
                   now=self.NOW, split_downloader=downloader)

    def tearDown(self):
        if hasattr(self, 'tmp'):
            self.tmp.cleanup()

    def test_split_ratio(self):
        from osa_fam.toxic import ratio_text, split_ratio
        self.assertAlmostEqual(split_ratio('1:20'), 0.05)
        self.assertAlmostEqual(split_ratio('1 : 10'), 0.1)
        self.assertAlmostEqual(split_ratio('1-for-8'), 0.125)
        self.assertAlmostEqual(split_ratio('2:1'), 2.0)
        self.assertIsNone(split_ratio('5.000%'))
        self.assertIsNone(split_ratio(None))
        self.assertEqual((ratio_text(0.05), ratio_text(2.0)), ('1-for-20', '2-for-1'))

    def test_toxic_company(self):
        result = self._run(['STRONG', 'TOXIC'])
        row = {r['Ticker']: r for r in result.rows}['TOXIC']
        self.assertEqual((row['FAM_Rating'], row['Toxic_Status']), ('Toxic', 'Toxic'))
        self.assertEqual(row['Reverse_Splits_3Y'], 2)
        self.assertEqual(row['Last_Reverse_Split'], '1-for-20 on 2026-01-01')
        self.assertLess(row['Altman_Z'], 1.1)
        self.assertEqual(row['Cash_Runway_Months'], 2.0)
        for words in ('Reverse split in the last 12 months', "Negative shareholders' equity", 'Price under $1'):
            self.assertIn(words, row['Toxic_Reasons'])
        summary = pd.read_csv(self.paths.summary / 'fam_summary.csv')
        self.assertEqual(list(summary['Ticker']), ['STRONG', 'TOXIC'])   # toxic last
        html = (self.paths.summary / 'fam_summary.html').read_text()
        self.assertIn('Toxic assets', html)
        self.assertIn('id="osa-fam-toxic"', html)
        page = (self.paths.ticker('TOXIC') / 'TOXIC.html').read_text()
        self.assertIn('Toxic asset checks', page)
        self.assertEqual(len(list(self.paths.ticker('TOXIC').glob('TOXIC_toxic_*.csv'))), 1)

    def test_toxic_ranks_after_limited_data(self):
        self._run(['TOXIC', 'PARTIAL', 'STRONG'])
        self.assertEqual(list(pd.read_csv(self.paths.summary / 'fam_summary.csv')['Ticker']),
                         ['STRONG', 'PARTIAL', 'TOXIC'])

    def test_healthy_company_costs_no_extra_requests(self):
        provider = FakeProvider()
        result = self._run(['STRONG'], provider=provider)
        self.assertEqual(result.rows[0]['Toxic_Status'], '')
        self.assertEqual(provider.requests, [])
        html = (self.paths.summary / 'fam_summary.html').read_text()
        self.assertNotIn('id="osa-fam-toxic"', html)

    def test_upcoming_reverse_split_from_calendar(self):
        from osa_fam.toxic import assess, load_split_calendar
        rows = [{'symbol': 'WEAK', 'ratio': '1 : 25', 'executionDate': '10/30/2026', 'payableDate': '10/29/2026'},
                {'symbol': 'STRONG', 'ratio': '4 : 1', 'executionDate': '10/30/2026'},
                {'symbol': 'OLD', 'ratio': '1 : 10', 'executionDate': '01/02/2024'}]
        calendar = load_split_calendar(self.NOW.date(), lambda: rows)
        self.assertEqual(list(calendar), ['WEAK'])
        fields, _ = assess(extract(WEAK), WEAK, self.NOW.date(), calendar['WEAK'])
        self.assertEqual(fields['Upcoming_Reverse_Split'], '1-for-25 on 2026-10-30')
        self.assertEqual(fields['Toxic_Status'], 'At risk')     # a reverse split alone is not toxic
        distressed = dict(extract(WEAK), Price=0.6)
        fields, _ = assess(distressed, WEAK, self.NOW.date(), calendar['WEAK'])
        self.assertEqual(fields['Toxic_Status'], 'Toxic')       # upcoming reverse split and under $1

    def test_calendar_failure_is_not_fatal(self):
        def broken():
            raise OSError('blocked')
        from osa_fam.pipeline import run
        from osa_fam.config import Settings
        with tempfile.TemporaryDirectory() as tmp, self.assertLogs('osa_fam.pipeline', level='WARNING') as cm:
            result = run(['STRONG'], Settings(request_delay=0), Paths(Path(tmp)), FakeProvider(),
                         now=self.NOW, split_downloader=broken)
        self.assertEqual(len(result.rows), 1)
        self.assertTrue(any('split calendar unavailable' in m for m in cm.output))


if __name__ == '__main__':
    unittest.main()
