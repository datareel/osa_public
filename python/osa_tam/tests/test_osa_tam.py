# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests: python3 -m unittest discover -s tests   (run from python/osa_tam)
No network is used; tests.fakes supplies the market data.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

import matplotlib

matplotlib.use('Agg')
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from fakes import FakeProvider, fake_history  # noqa: E402
from osa_tam import cli  # noqa: E402
from osa_tam.config import Paths, Settings, normalize_ticker, ticker_dir_name  # noqa: E402
from osa_tam.htmlkit import CSS_FILE, SITE_URL, stylesheet_text  # noqa: E402
from osa_tam.forecast import add_bar_actions, add_trend_age, forecast  # noqa: E402
from osa_tam.indicators import calculate_indicators, calculate_psar, classify_trend  # noqa: E402
from osa_tam.marketdata import DataError, clean_history, with_retries  # noqa: E402
from osa_tam.scoring import bullish_score  # noqa: E402
from osa_tam.squeeze import analyze_short_interest, short_confirmation  # noqa: E402
from osa_tam.storage import atomic_write_text, merge_summary, prune_runs  # noqa: E402
from osa_tam.report_summary import SCRIPT, render_summary_page  # noqa: E402

# Offline: the tests never reach a live data feed, the broker or the website with the user's own keys
for _name in ('FINVIZ_AUTH_TOKEN', 'WEBULL_PAPER_APP_KEY', 'WEBULL_PAPER_APP_SECRET', 'OSA_UPLOAD_KEY'):
    os.environ.pop(_name, None)

WEB = HERE.parent / 'web' / 'tam'


def analyzed(symbol='BULL'):
    df = classify_trend(calculate_indicators(fake_history(symbol)))
    return add_bar_actions(add_trend_age(df), 5)


class IndicatorTests(unittest.TestCase):
    def test_indicator_ranges(self):
        df = analyzed()
        self.assertTrue(df['RSI_14'].dropna().between(0, 100).all())
        self.assertTrue(df['ADX_14'].dropna().between(0, 100).all())
        self.assertTrue(df['Score'].between(-7, 7).all())
        self.assertEqual(set(df['Trend'].unique()) - {'Warmup'}, set(df['Trend'].unique()) & {'Bullish', 'Bearish', 'Sideways'})
        self.assertTrue(df['EMA_20'].iloc[:19].isna().all())

    def test_psar_flips_with_direction(self):
        up = np.arange(1, 41, dtype=float)
        sar, trend = calculate_psar(up + 0.5, up - 0.5, up)
        self.assertEqual(trend[-1], 1)
        self.assertTrue((sar[5:] < up[5:]).all())
        down = up[::-1].copy()
        sar, trend = calculate_psar(down + 0.5, down - 0.5, down)
        self.assertEqual(trend[-1], -1)

    def test_strong_uptrend_is_bullish(self):
        idx = pd.bdate_range(end='2026-10-13', periods=300)
        close = np.linspace(50, 150, 300) + np.sin(np.arange(300)) * 0.3
        df = pd.DataFrame({'Open': close - .2, 'High': close + .5, 'Low': close - .5, 'Close': close,
                           'Volume': 1e6}, index=idx)
        df = classify_trend(calculate_indicators(df))
        self.assertEqual(df['Trend'].iloc[-1], 'Bullish')

    def test_forecast_targets_follow_the_trend(self):
        df = analyzed('BULL')
        f, future = forecast(df, '1d', False, 5, 5)
        self.assertIn(f['Action'], ('BUY', 'HOLD', 'SELL', 'SHORT SELL'))
        if f['Trend'] == 'Bullish':
            self.assertGreater(f['Sell_Target_1'], f['Close'] * 0.99)
        self.assertRegex(f['As_Of'], r'^\d{4}-\d{2}-\d{2}$')   # daily bars carry no time
        self.assertGreaterEqual(len(future), 1)


class ScoreAndSqueezeTests(unittest.TestCase):
    def test_bullish_score_bounds_and_order(self):
        best = bullish_score({'Score': 7, 'Trend': 'Bullish', 'Options_Bias': 'Bullish', 'Gamma_Squeeze_Score': 5,
                              'Short_Squeeze_Score': 6, 'Short_Confirmation': 'Confirms'})
        worst = bullish_score({'Score': -7, 'Trend': 'Bearish', 'Options_Bias': 'Bearish', 'Gamma_Squeeze_Score': 0,
                               'Short_Squeeze_Score': 0, 'Short_Confirmation': 'Confirms'})
        self.assertEqual(best['Bullish_Score'], 100.0)
        self.assertEqual(worst['Bullish_Score'], 0.0)

    def test_short_interest_unavailable_and_pattern(self):
        df = analyzed('SQZ')
        self.assertEqual(analyze_short_interest({}, df, 'Bullish', pd.DataFrame(columns=['Type']), 7)
                         ['Short_Squeeze_Risk'], 'Unavailable')
        info = {'sharesShort': 30e6, 'sharesShortPriorMonth': 24e6, 'shortPercentOfFloat': 0.32, 'shortRatio': 6.4}
        short = analyze_short_interest(info, df, 'Bullish', pd.DataFrame({'Type': ['News']}), 7)
        self.assertIn('squeeze fuel', short['Short_Interest_Pattern'])
        self.assertEqual(short_confirmation('Bullish', short), 'Confirms')
        self.assertGreaterEqual(short['Short_Squeeze_Score'], 3)


class ProductionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='osa_test_'))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_csv_rounding_leaves_dates_alone(self):
        """Option chains have a date column (lastTradeDate): rounding must not warn about it."""
        import warnings
        from osa_tam.pipeline import round_numbers
        frame = pd.DataFrame({'strike': [1.23456789], 'when': [pd.Timestamp('2026-10-16 10:30', tz='UTC')]})
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            out = round_numbers(frame, 2)
        self.assertEqual(out['strike'].iloc[0], 1.23)
        self.assertEqual(out['when'].iloc[0], frame['when'].iloc[0])

    def test_ticker_validation(self):
        self.assertEqual(normalize_ticker(' aapl '), 'AAPL')
        self.assertEqual(ticker_dir_name('^GSPC'), 'IDX_GSPC')
        for bad in ('../etc', 'A B', '', 'X' * 30, 'A/B'):
            with self.assertRaises(ValueError):
                normalize_ticker(bad)

    def test_retries_then_raise(self):
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise ConnectionError('down')
            return 'ok'
        self.assertEqual(with_retries(flaky, 'x', retries=3, wait=0), 'ok')
        with self.assertRaises(ConnectionError):
            with_retries(lambda: (_ for _ in ()).throw(ConnectionError('down')), 'x', retries=1, wait=0)

    def test_clean_history_flattens_columns(self):
        idx = pd.bdate_range('2026-01-01', periods=3)
        raw = pd.DataFrame(np.ones((3, 5)), index=idx,
                           columns=pd.MultiIndex.from_product([['Open', 'High', 'Low', 'Close', 'Volume'], ['X']]))
        self.assertEqual(list(clean_history(raw).columns), ['Open', 'High', 'Low', 'Close', 'Volume'])
        self.assertTrue(clean_history(pd.DataFrame()).empty)

    def test_atomic_write_and_prune(self):
        d = self.tmp / 'T'
        for stamp in ('20260101_000000', '20260102_000000', '20260103_000000'):
            atomic_write_text(d / f'T_bars_{stamp}.csv', 'x')
            atomic_write_text(d / f'T_trend_{stamp}.png', 'x')
        atomic_write_text(d / 'T.html', 'latest')
        self.assertEqual(prune_runs(d, 2), 2)   # the oldest stamp's two files are moved, not deleted
        self.assertEqual(sorted(p.name for p in d.iterdir() if p.is_file()),
                         ['T.html', 'T_bars_20260102_000000.csv', 'T_bars_20260103_000000.csv',
                          'T_trend_20260102_000000.png', 'T_trend_20260103_000000.png'])
        self.assertEqual(sorted(p.name for p in (d / 'archive').iterdir()),   # the old run is kept here
                         ['T_bars_20260101_000000.csv', 'T_trend_20260101_000000.png'])
        self.assertFalse(list(d.glob('.*')))   # no temporary files left

    def test_full_run_layout_merge_and_exit_codes(self):
        data = self.tmp / 'osa_data'
        rc = cli.main(['SQZ', 'BEAR', 'NOOPT', 'BAD', '--data-dir', str(data), '--pause', '0',
                       '--log-level', 'ERROR'], provider=FakeProvider())
        self.assertEqual(rc, cli.EXIT_PARTIAL)   # BAD failed, the rest worked
        paths = Paths(data)
        for t in ('SQZ', 'BEAR', 'NOOPT'):
            folder = paths.ticker(t)
            self.assertTrue((folder / f'{t}.html').exists())
            for kind in ('bars', 'summary', 'catalysts', 'report'):
                self.assertTrue(list(folder.glob(f'{t}_{kind}_*')), (t, kind))
            self.assertTrue(list(folder.glob(f'{t}_trend_*.png')))
        self.assertFalse(list(paths.ticker('NOOPT').glob('NOOPT_options_*')))   # no options: no file
        self.assertFalse(paths.ticker('BAD').exists())
        self.assertTrue((data / 'logs' / 'osa_tam.log').exists())
        self.assertTrue(list((data / 'logs').glob('run_*.log')))

        summary = pd.read_csv(paths.summary / 'all_stocks_summary.csv')
        self.assertEqual(list(summary['Ticker']), list(summary.sort_values('Bullish_Score', ascending=False)['Ticker']))
        self.assertEqual(list(summary['Rank']), [1, 2, 3])
        page = (paths.summary / 'all_stocks_summary.html').read_text()
        embedded = json.loads(re.search(r'id="osa-summary-data">(.*?)</script>', page, re.S).group(1))
        self.assertEqual([r['Ticker'] for r in embedded['rows']], list(summary['Ticker']))

        # A second run merges: SQZ is replaced, earlier tickers stay
        time.sleep(1.1)   # new run stamp
        rc = cli.main(['SQZ', '--data-dir', str(data), '--pause', '0', '--log-level', 'ERROR'],
                      provider=FakeProvider())
        self.assertEqual(rc, cli.EXIT_OK)
        summary = pd.read_csv(paths.summary / 'all_stocks_summary.csv')
        self.assertEqual(sorted(summary['Ticker']), ['BEAR', 'NOOPT', 'SQZ'])
        self.assertEqual(len(list(paths.summary.glob('all_stocks_summary_*.csv'))), 2)
        merged = merge_summary(paths, [summary[summary['Ticker'] == 'SQZ'].iloc[0].to_dict()], replace=True)
        self.assertEqual(list(merged['Ticker']), ['SQZ'])

        # Nothing in the output names the market data provider
        for path in data.rglob('*'):
            if path.suffix in ('.html', '.csv'):
                self.assertNotRegex(path.read_text(errors='replace').lower(), r'yfinance|yahoo', path)

        # The ticker page escapes headlines and drops non http(s) links
        html = (paths.ticker('SQZ') / 'SQZ.html').read_text()
        self.assertNotIn('<script>alert(1)', html)
        self.assertNotIn('javascript:', html)

        # Include fragments: one .osa div, no page tags; pages link the separate stylesheet; no CSV links
        css = (data / 'all_stocks' / 'css' / CSS_FILE).read_text()
        self.assertEqual(css, stylesheet_text())
        fragments = [paths.ticker('SQZ') / 'SQZ.inc.html', paths.summary / 'all_stocks_summary.inc.html']
        for path in fragments:
            text = path.read_text()
            self.assertRegex(text, r'^<!--[^\n]*-->\n<div class="osa osa-(ticker|summary)">', path)
            self.assertNotRegex(text, r'(?i)<(!doctype|html|head|body|style)\b', path)
            self.assertIn(f'href="{SITE_URL}"', text)
            self.assertIn('OSA TAM</a> (Open Stock Analysis Technical Analysis Model) by Datareel Software Development', text)
        for path in data.rglob('*.html'):
            text = path.read_text()
            self.assertNotRegex(text, r'(?i)openstock(?!/)|trend analy[sz]er', path)   # product is OSA TAM
            self.assertNotRegex(text, r'(?:href|src)=["\'][^"\']*\.csv', path)
            if not path.name.endswith('.inc.html'):
                self.assertIn('href="../css/osa_trend.css"', text, path)
                self.assertNotIn('<style', text, path)

    def test_usage_errors_and_lock(self):
        self.assertEqual(cli.main(['--data-dir', str(self.tmp)], provider=FakeProvider()), cli.EXIT_USAGE)
        self.assertEqual(cli.main(['../x', '--data-dir', str(self.tmp)], provider=FakeProvider()), cli.EXIT_USAGE)
        import fcntl
        self.tmp.mkdir(exist_ok=True)
        with open(self.tmp / '.osa_tam.lock', 'a+') as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            rc = cli.main(['SQZ', '--data-dir', str(self.tmp), '--log-level', 'ERROR'], provider=FakeProvider())
        self.assertEqual(rc, cli.EXIT_BUSY)

    def test_tickers_file(self):
        f = self.tmp / 't.txt'
        f.write_text('aapl, msft  # comment\n\n# only a comment\nNVDA aapl\n')
        args = cli.build_parser().parse_args(['TSLA', '--tickers-file', str(f)])
        self.assertEqual(cli.read_tickers(args), ['TSLA', 'AAPL', 'MSFT', 'NVDA'])


class FakeClock:
    """Clock whose sleep() just moves time forward, so throttle tests run instantly."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(round(seconds, 6))
        self.now += seconds


class ThrottleTests(unittest.TestCase):
    def test_spacing(self):
        from osa_tam.marketdata import Throttle
        c = FakeClock()
        t = Throttle(2.0, clock=c.clock, sleep=c.sleep)
        t.wait()            # first request: no wait
        t.wait()            # immediately after: waits the full 2s
        c.now += 0.5
        t.wait()            # 0.5s already passed: waits 1.5s
        c.now += 5
        t.wait()            # more than 2s passed: no wait
        self.assertEqual(c.sleeps, [2.0, 1.5])
        self.assertEqual(t.requests, 4)
        self.assertAlmostEqual(t.slept, 3.5)

    def test_zero_delay_never_sleeps(self):
        from osa_tam.marketdata import Throttle
        c = FakeClock()
        t = Throttle(0, clock=c.clock, sleep=c.sleep)
        for _ in range(5):
            t.wait()
        self.assertEqual(c.sleeps, [])

    def test_ticker_requests_and_retries_are_throttled(self):
        from osa_tam.marketdata import RetryingTicker, Throttle
        c = FakeClock()
        throttle = Throttle(2.0, clock=c.clock, sleep=c.sleep)

        class Flaky:
            calls = 0
            options = ('2026-10-17',)

            @property
            def news(self):
                Flaky.calls += 1
                if Flaky.calls == 1:
                    raise ConnectionError('reset')
                return []

            def option_chain(self, expiration):
                return expiration

        t = RetryingTicker(Flaky(), 'X', retries=2, wait=0, throttle=throttle)
        self.assertEqual(t.options, ('2026-10-17',))
        self.assertEqual(t.news, [])                 # failed once, retried
        self.assertEqual(t.option_chain('2026-10-17'), '2026-10-17')
        self.assertEqual(throttle.requests, 4)       # options, news, news retry, option chain
        self.assertEqual(c.sleeps, [2.0, 2.0, 2.0])

    def test_yahoo_provider_spaces_every_download(self):
        import types
        from osa_tam import marketdata
        idx = pd.bdate_range(end='2026-10-13', periods=5)
        frame = pd.DataFrame({'Open': 1.0, 'High': 2.0, 'Low': 0.5, 'Close': 1.5, 'Volume': 100}, index=idx)
        stub = types.ModuleType('yfinance')
        stub.download = lambda *a, **k: frame
        stub.Ticker = lambda symbol: types.SimpleNamespace(options=(), news=[], info={}, calendar={},
                                                           upgrades_downgrades=None)
        saved = sys.modules.get('yfinance')
        sys.modules['yfinance'] = stub
        try:
            provider = marketdata.YahooProvider(retries=0, request_delay=2.5)
        finally:
            if saved is not None:
                sys.modules['yfinance'] = saved
        c = FakeClock()
        provider.throttle._clock, provider.throttle._sleep = c.clock, c.sleep
        provider.history('AAA', '5y', '1d')
        ticker = provider.ticker('AAA')
        ticker.options, ticker.news, ticker.info
        provider.history('BBB', '5y', '1d')        # the next ticker waits too
        self.assertEqual(provider.throttle.requests, 5)
        self.assertEqual(c.sleeps, [2.5] * 4)

    def test_cli_option(self):
        args = cli.build_parser().parse_args(['AAPL'])
        self.assertEqual(cli.settings_from(args).request_delay, 2.0)
        self.assertEqual(cli.settings_from(args).pause, 0.0)
        args = cli.build_parser().parse_args(['AAPL', '--request-delay', '5'])
        self.assertEqual(cli.settings_from(args).request_delay, 5.0)
        self.assertEqual(cli.main(['AAPL', '--request-delay', '-1']), cli.EXIT_USAGE)


@unittest.skipUnless(shutil.which('php'), 'php is not installed')
class PhpSiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix='osa_php_'))
        cls.data = cls.tmp / 'osa_data'
        cli.main(['SQZ', 'BEAR', '--data-dir', str(cls.data), '--pause', '0', '--log-level', 'ERROR'],
                 provider=FakeProvider())
        (cls.data / 'logs' / 'secret.html').write_text('secret')
        from osa_tam import watchlist
        reports = cls.data / 'profiles' / 'alice' / 'reports'
        watchlist.run_manifest(Paths(cls.data), [('Space Stocks', ['SQZ', 'BEAR'], reports / 'space.html')])
        outside = cls.tmp / 'outside'
        (outside / 'reports').mkdir(parents=True)
        (outside / 'reports' / 'index.inc.html').write_text('outside secret')
        (cls.data / 'profiles' / 'evil').symlink_to(outside)
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            cls.port = s.getsockname()[1]
        cls.server = subprocess.Popen(['php', '-S', f'127.0.0.1:{cls.port}', '-t', str(WEB)],
                                      env={**os.environ, 'OSA_DATA': str(cls.data)},
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                urllib.request.urlopen(f'http://127.0.0.1:{cls.port}/data.php', timeout=1)
                break
            except Exception:
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        cls.server.wait(5)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def get(self, path):
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{self.port}{path}', timeout=5) as r:
                return r.status, r.read().decode('utf-8', 'replace')
        except urllib.error.HTTPError as e:
            return e.code, ''

    def test_php_syntax(self):
        for f in list(WEB.glob('*.php')) + list(WEB.glob('inc/*.php')):
            out = subprocess.run(['php', '-l', str(f)], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

    def test_site_stylesheet_is_the_report_stylesheet(self):
        self.assertEqual((WEB / 'css' / CSS_FILE).read_text(), stylesheet_text())
        # Every report rule is scoped to .osa so it cannot restyle the site's header and menus
        css = re.sub(r'/\*.*?\*/', '', stylesheet_text(), flags=re.S)
        for selectors in re.findall(r'([^{}]+)\{[^{}]*\}', re.sub(r'@(media|container)[^{]*\{', '', css)):
            for selector in selectors.split(','):
                selector = selector.strip()
                if selector:
                    self.assertRegex(selector, r'\.osa\b', selector)

    def test_pages_and_data(self):
        status, body = self.get('/data.php')
        self.assertEqual(status, 200)
        rows = json.loads(body)['rows']
        self.assertEqual(len(rows), 2)
        self.assertGreaterEqual(float(rows[0]['Bullish_Score']), float(rows[1]['Bullish_Score']))
        for path in ('/', '/ticker.php?t=sqz'):
            status, body = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertEqual(body.count('<html'), 1, path)   # the fragment adds no second page
            for part in ('class="site-header"', 'class="site-top-menu"', 'class="site-left"',
                         'class="site-main"', 'class="site-footer"', 'href="css/site.css"',
                         'href="css/osa_trend.css"', f'href="{SITE_URL}"', 'href="ticker.php?t=BEAR"'):
                self.assertIn(part, body, (path, part))
            self.assertNotIn('.csv', body, path)
            self.assertIn('| OSA TAM</title>', body, path)
            self.assertNotRegex(body, r'(?i)openstock(?!/)|trend analy[sz]er', path)
        status, body = self.get('/')
        self.assertIn('window.OSA_SUMMARY_URL="data.php"', body)
        self.assertIn('<div class="osa osa-summary">', body)
        status, body = self.get('/ticker.php?t=sqz')
        self.assertIn('<div class="osa osa-ticker">', body)
        self.assertIn('href="ticker.php?t=SQZ" aria-current="page"', body)
        png = re.search(r"src='file\.php\?f=(all_stocks%2FSQZ%2FSQZ_trend_[0-9_]+\.png)'", body).group(1)
        self.assertEqual(self.get(f'/file.php?f={png}')[0], 200)
        self.assertEqual(self.get('/ticker.php?t=NOPE')[0], 404)
        self.assertEqual(self.get('/css/osa_trend.css')[0], 200)

    def test_watchlist_pages(self):
        status, body = self.get('/watchlists.php')
        self.assertEqual(status, 200)
        self.assertIn('href="watchlists.php?p=alice"', body)
        self.assertNotIn('p=evil', body)
        status, body = self.get('/watchlists.php?p=alice')
        self.assertEqual(status, 200)
        for part in ('class="site-header"', 'class="site-left"', 'class="site-footer"', '<div class="osa osa-index">',
                     'href="watchlists.php?p=alice&amp;w=space"', 'href="ticker.php?t=SQZ"', 'href="./"'):
            self.assertIn(part, body)
        status, body = self.get('/watchlists.php?p=alice&w=space')
        self.assertEqual(status, 200)
        self.assertIn('<div class="osa osa-watchlist">', body)
        self.assertIn('window.OSA_TICKER_URL="ticker.php?t="', body)
        self.assertIn('href="watchlists.php?p=alice"', body)
        for path in ('/watchlists.php?p=alice&w=nope', '/watchlists.php?p=evil', '/watchlists.php?p=..%2F..',
                     '/watchlists.php?p=alice&w=..%2F..%2Fall_stocks%2FSQZ%2FSQZ', '/watchlists.php?p=.x'):
            self.assertIn(self.get(path)[0], (400, 404), path)

    def test_absolute_links_for_another_site(self):
        # A site showing the reports in its own folders sets OSA_TAM_URL and OSA_WATCHLIST_URL
        code = ('define("OSA_TAM_URL", "/stocks/tam/"); define("OSA_WATCHLIST_URL", "/stocks/profiles/");'
                f'require "{WEB / "lib.php"}";'
                'foreach (array("all_stocks/summary_reports/all_stocks_summary.html", "all_stocks/SQZ/SQZ.inc.html",'
                ' "all_stocks/SQZ/x.png", "profiles/alice/reports/index.html", "profiles/alice/reports/space.html")'
                ' as $t) echo osa_site_link($t), "\\n";')
        out = subprocess.run(['php', '-r', code], env={**os.environ, 'OSA_DATA': str(self.data)},
                             capture_output=True, text=True)
        self.assertEqual(out.stdout.split(), ['/stocks/tam/', '/stocks/tam/ticker.php?t=SQZ',
                                              '/stocks/tam/file.php?f=all_stocks%2FSQZ%2Fx.png',
                                              '/stocks/profiles/?p=alice', '/stocks/profiles/?p=alice&w=space'],
                         out.stderr)

    def test_data_files_are_not_served(self):
        csv = next(self.data.glob('all_stocks/SQZ/SQZ_bars_*.csv')).relative_to(self.data).as_posix()
        self.assertEqual(self.get(f'/file.php?f={csv}')[0], 404)
        self.assertEqual(self.get('/file.php?f=all_stocks/SQZ/SQZ.inc.html')[0], 404)

    def test_nothing_outside_all_stocks(self):
        for path in ('/file.php?f=../logs/secret.html', '/file.php?f=logs/secret.html',
                     '/file.php?f=all_stocks/../logs/secret.html', '/file.php?f=%2Fetc%2Fpasswd',
                     '/file.php?f=all_stocks/SQZ/.x.html', '/file.php?f=all_stocks/SQZ/SQZ.php',
                     '/ticker.php?t=../../logs', '/config.php', '/lib.php', '/inc/header.php',
                     '/inc/menu_left.php', '/inc/footer.php'):
            self.assertIn(self.get(path)[0], (400, 404), path)



REPO = HERE.parent.parent.parent
FAKE_PYTHON = """#!/bin/bash
# Test stand-in for python3: the analyzer runs with the fake market data provider
if [[ "$1" == *osa_tam_analyzer.py ]]; then
    shift
    exec "{python}" -c 'import sys; sys.path[:0] = ["{root}", "{tests}"]
import matplotlib; matplotlib.use("Agg")
from fakes import FakeProvider
from osa_tam.cli import main
sys.exit(main(sys.argv[1:], provider=FakeProvider()))' "$@"
fi
exec "{python}" "$@"
"""


class WatchlistTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='osa_wl_'))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_report_page(self):
        from osa_tam import watchlist
        data = self.tmp / 'osa_data'
        cli.main(['SQZ', 'BEAR', '--data-dir', str(data), '--log-level', 'ERROR', '--no-charts'],
                 provider=FakeProvider())
        out = data / 'profiles' / 'p' / 'reports' / 'space.html'
        self.assertEqual(watchlist.main(['--data-dir', str(data), '--name', 'Space <&> List', '--output', str(out),
                                         'sqz', 'nope', 'SQZ']), watchlist.EXIT_OK)
        page = out.read_text()
        inc = (out.parent / 'space.inc.html').read_text()
        self.assertTrue(inc.startswith('<!--') and '<div class="osa osa-watchlist">' in inc)
        self.assertIn('<h1>Space &lt;&amp;&gt; List</h1>', page)
        self.assertIn('<title>Space &lt;&amp;&gt; List | OSA TAM</title>', page)
        self.assertIn('href="../../../all_stocks/css/osa_trend.css"', page)
        self.assertIn('href="../../../all_stocks/summary_reports/all_stocks_summary.html"', page)
        self.assertIn('data-osa-base="../../../all_stocks/"', page)
        self.assertIn('No report yet for 1 of 2 tickers: NOPE', page)
        embedded = json.loads(re.search(r'id="osa-summary-data">(.*?)</script>', page, re.S).group(1))
        self.assertEqual(embedded['tickers'], ['SQZ', 'NOPE'])     # live rows are kept to these too
        self.assertEqual([(r['Ticker'], r['Rank']) for r in embedded['rows']], [('SQZ', 1)])
        # Usage errors and no summary yet
        self.assertEqual(watchlist.main(['--data-dir', str(data), '--name', 'x', '--output', str(out), '../x']),
                         watchlist.EXIT_USAGE)
        self.assertEqual(watchlist.main(['--data-dir', str(self.tmp / 'none'), '--name', 'x', '--output', str(out),
                                         'SQZ']), watchlist.EXIT_NO_SUMMARY)

    def test_manifest_and_index(self):
        from osa_tam import watchlist
        data = self.tmp / 'osa_data'
        cli.main(['SQZ', 'BEAR', '--data-dir', str(data), '--log-level', 'ERROR', '--no-charts'],
                 provider=FakeProvider())
        reports = data / 'profiles' / 'p' / 'reports'
        manifest = self.tmp / 'm.tsv'
        manifest.write_text(f"{reports / 'b.html'}\tBears & <Co>\tBEAR NOPE\n{reports / 'a.html'}\tAll\tSQZ BEAR\n")
        self.assertEqual(watchlist.main(['--data-dir', str(data), '--manifest', str(manifest), '--run-info', 'took 1s']),
                         watchlist.EXIT_OK)
        index = (reports / 'index.html').read_text()
        inc = (reports / 'index.inc.html').read_text()
        self.assertTrue(inc.startswith('<!--') and '<div class="osa osa-index">' in inc)
        self.assertNotRegex(inc, r'(?i)<(!doctype|html|head|body|style)\b')
        names = re.findall(r'<span class="osa-wl-name">(.*?)</span>', index)
        self.assertEqual(names, ['All', 'Bears &amp; &lt;Co&gt;'])          # sorted by name, escaped
        for part in ('<th data-sort="text" aria-sort="none"><button type="button">Trend end</button></th>',
                     '<th class="osa-num" data-sort="num" aria-sort="none"><button type="button">Buy 1</button></th>',
                     '<th data-sort="text" aria-sort="none"><button type="button">Ticker</button></th>',
                     '<th data-sort="text" aria-sort="none"><button type="button">Action</button></th>',
                     'href="../../../all_stocks/SQZ/SQZ.html"', 'href="a.html"', 'No report yet for 1 of 2 tickers: NOPE',
                     '<p class="osa-runinfo">took 1s</p>', '<title>p watch lists | OSA TAM</title>'):
            self.assertIn(part, index)
        self.assertTrue((reports / 'a.inc.html').exists() and (reports / 'b.html').exists())
        # Every heading of the watch list tables sorts (the cells carry their sort values)
        for table in re.findall(r'<table class="osa-wl-table">(.*?)</table>', inc, re.S):
            head = re.search(r'<thead>(.*?)</thead>', table, re.S).group(1)
            self.assertEqual(head.count('<th'), head.count('aria-sort="none"><button type="button">'))
            self.assertEqual(head.count('<th'), 13)
        self.assertRegex(inc, r'<td data-v="[0-3]"><span class="osa-badge[^"]*">(BUY|HOLD|SELL|SHORT SELL)</span></td>')
        self.assertRegex(inc, r'<td class="osa-num" data-v="-?[0-9.e+-]+">')
        self.assertIn("table.osa-wl-table", inc)
        manifest.write_text('bad line\n')
        self.assertEqual(watchlist.main(['--data-dir', str(data), '--manifest', str(manifest)]), watchlist.EXIT_USAGE)

    def test_automate_script(self):
        script = REPO / 'automate' / 'osa_tam_watchlists.sh'
        data = self.tmp / 'osa_data'
        lists = data / 'profiles' / 'alice' / 'watchlists'
        (lists / 'archive').mkdir(parents=True)
        (lists / 'space.txt').write_text('# NAME:Space Stocks\n# PROC:YES\nSQZ\n\n# comment\nbear  # note\nSQZ, NOOPT\n')
        (lists / 'toxic.txt').write_text('# NAME:Toxic\n# PROC:NO\nTOXIC\n')
        (lists / 'archive' / 'old.txt').write_text('# NAME:Old\nOLDX\n')
        bob = data / 'profiles' / 'bob' / 'watchlists'
        bob.mkdir(parents=True)
        (bob / 'mixed.txt').write_text('# NAME:Mixed List\r\nBEAR\r\nBAD\r\n')
        fake = self.tmp / 'fake_python.sh'
        fake.write_text(FAKE_PYTHON.format(python=sys.executable, root=HERE.parent, tests=HERE))
        fake.chmod(0o755)
        env = {'PATH': os.environ['PATH'], 'HOME': str(self.tmp), 'OSA_PUBLIC_REPO': str(REPO),
               'OSAdata': str(data), 'OSA_PYTHON': str(fake)}

        def run(*args):
            return subprocess.run(['bash', str(script), *args], env=env, capture_output=True, text=True, timeout=300)

        out = run('-n')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn('Tickers: SQZ BEAR NOOPT BAD', out.stdout)
        self.assertFalse((data / 'all_stocks' / 'SQZ').exists())

        out = run('--', '--no-charts')
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)   # BAD fails, the rest is written
        processed = (data / 'var' / 'osa_tam' / 'osa_tam_tickers.txt').read_text().split()
        self.assertEqual(processed, ['SQZ', 'BEAR', 'NOOPT', 'BAD'])   # no duplicates, no PROC:NO or archive
        summary = pd.read_csv(data / 'all_stocks' / 'summary_reports' / 'all_stocks_summary.csv')
        self.assertEqual(sorted(summary['Ticker']), ['BEAR', 'NOOPT', 'SQZ'])
        space = (data / 'profiles' / 'alice' / 'reports' / 'space.html').read_text()
        self.assertIn('<h1>Space Stocks</h1>', space)
        mixed = (data / 'profiles' / 'bob' / 'reports' / 'mixed.html').read_text()
        self.assertIn('<h1>Mixed List</h1>', mixed)
        self.assertIn('No report yet for 1 of 2 tickers: BAD', mixed)
        self.assertTrue((data / 'profiles' / 'bob' / 'reports' / 'mixed.inc.html').exists())
        self.assertFalse(list(data.glob('profiles/*/reports/toxic*')))
        self.assertTrue(list((data / 'logs').glob('osa_tam_watchlists_*.log')))

        # One index per reports folder, each watch list a collapsible table
        index = (data / 'profiles' / 'alice' / 'reports' / 'index.html').read_text()
        self.assertEqual(index.count('<details class="osa-wl">'), 1)
        self.assertIn('<span class="osa-wl-name">Space Stocks</span>', index)
        self.assertIn('href="space.html"', index)
        self.assertIn('href="../../../all_stocks/css/osa_trend.css"', index)
        self.assertIn('3 of 4 tickers analyzed in', index)   # run statistics
        self.assertTrue((data / 'profiles' / 'bob' / 'reports' / 'index.inc.html').exists())

        # Run statistics on screen (and in the run log) and one line per run in osa_tam_runtimes.csv
        self.assertIn('==== OSA TAM run statistics ====', out.stdout)
        self.assertIn('Analyzed:         3 ok, 1 failed: BAD', out.stdout)
        self.assertIn('Reports:          2 watch list reports, 2 index pages', out.stdout)
        runtimes = pd.read_csv(data / 'logs' / 'osa_tam_runtimes.csv')
        self.assertEqual(list(runtimes['Status']), [2])
        self.assertEqual(int(runtimes['Tickers'][0]), 4)
        self.assertEqual(int(runtimes['Duplicates'][0]), 2)
        self.assertGreater(float(runtimes['Total_Secs'][0]), 0)

        out = run('-r')
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        runtimes = pd.read_csv(data / 'logs' / 'osa_tam_runtimes.csv')
        self.assertEqual(list(runtimes['Mode']), ['full', 'reports-only'])
        self.assertIn('Usage:', run('-h').stdout)


class SummaryTemplateTests(unittest.TestCase):
    """Guards the summary page's DOM ids against the JS that drives the sortable table."""

    def test_every_script_lookup_has_a_matching_element(self):
        html = render_summary_page(pd.DataFrame([{'Ticker': 'BULL', 'Bullish_Score': 90}]), '2026-10-18 19:00:00')
        # The renderer resolves controls with $('x') -> getElementById('osa-' + 'x'); each must exist,
        # or wiring the input listeners throws and the table never renders (the osa-trend/osa-tam bug).
        for name in sorted(set(re.findall(r"\$\('([a-z]+)'\)", SCRIPT))):
            self.assertIn(f'id="osa-{name}"', html, f"missing element for $('{name}')")
        self.assertIn('id="osa-trend"', html)
        self.assertNotIn('id="osa-tam"', html)


if __name__ == '__main__':
    unittest.main()
