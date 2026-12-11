# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests: python3 -m unittest discover -s tests   (run from python/osa_sip)
No network is used; tests.fakes supplies the market data and the Finviz tables.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from fakes import FakeProvider, fake_history, fake_intraday, finviz_tables  # noqa: E402
from osa_sip import cli, daytrade, signals, universe, intraday, quotes, storage  # noqa: E402
from osa_sip.catalysts import empty_catalysts  # noqa: E402
from osa_sip.config import Paths, Settings  # noqa: E402
from osa_sip.indicators import calculate_indicators  # noqa: E402

# Offline: the tests never reach a live data feed, the broker or the website with the user's own keys
for _name in ('FINVIZ_AUTH_TOKEN', 'WEBULL_PAPER_APP_KEY', 'WEBULL_PAPER_APP_SECRET', 'OSA_UPLOAD_KEY'):
    os.environ.pop(_name, None)


FAKE_FINVIZ = HERE / 'fake_finviz'   # a fake finvizfinance library (no network) used by the real download script
ALL_BLOCKED = 'overview:*:99,technical:*:99,performance:*:99,ownership:*:99'
EXCHANGES = ('NASDAQ', 'NYSE', 'AMEX')


def setUpModule():
    """These fixtures trade around $10-$20: the runner rules are tested with the price tier off (sip.price_tier_max 0;
    the tier itself: test_live_params.PremiumSpots)."""
    from osa_sip import model_params
    global _TIER
    _TIER = model_params.SIP_DEFAULTS['price_tier_max']
    model_params.SIP_DEFAULTS['price_tier_max'] = 0.0


def tearDownModule():
    from osa_sip import model_params
    model_params.SIP_DEFAULTS['price_tier_max'] = _TIER


def fake_finviz(data_dir: Path, fail: str = '', tables=None) -> Path:
    """Serves the fakes.finviz_tables() rows, spread over the three exchanges, to the download script."""
    folder = data_dir / 'fake_finviz_data'
    folder.mkdir(parents=True, exist_ok=True)
    for table, df in (finviz_tables() if tables is None else tables).items():
        df = df.copy()
        df['Exchange'] = [EXCHANGES[i % 3] for i in range(len(df))]
        df.to_csv(folder / f'{table}.csv', index=False)
    os.environ['FAKE_FINVIZ_DIR'] = str(folder)
    os.environ['FAKE_FINVIZ_FAIL'] = fail
    os.environ['PYTHONPATH'] = str(FAKE_FINVIZ) + os.pathsep + os.environ.get('PYTHONPATH', '')
    return folder


def requests_made(data_dir: Path) -> list[str]:
    log = data_dir / 'fake_finviz_data' / 'requests.log'
    return log.read_text().splitlines() if log.exists() else []


def run_cli(data_dir: Path, *extra, fail: str = '', screener=None, nasdaq=None) -> int:
    """The SIP command line with fake market data; Finviz tables come from the real download script."""
    fake_finviz(data_dir, fail)
    return cli.main(['--no-tech-gate', '--data-dir', str(data_dir), '--request-delay', '0', '--log-level', 'ERROR',
                     '--finviz-sleep', '0', '--finviz-retry-wait', '0', *extra],
                    provider=FakeProvider(), yahoo_screener=screener, nasdaq_downloader=nasdaq)


class ParseTests(unittest.TestCase):
    def test_parse_number(self):
        self.assertAlmostEqual(universe.parse_number('-1.15%'), -0.0115)
        self.assertAlmostEqual(universe.parse_number('2.5M'), 2.5e6)
        self.assertAlmostEqual(universe.parse_number('1,234.5'), 1234.5)
        self.assertAlmostEqual(universe.parse_number(0.0756), 0.0756)
        self.assertAlmostEqual(universe.parse_number('$12.34'), 12.34)      # Nasdaq last sale
        self.assertAlmostEqual(universe.parse_number('$1,234.50'), 1234.5)
        self.assertTrue(np.isnan(universe.parse_number('-')))
        self.assertTrue(np.isnan(universe.parse_number('--')))             # Nasdaq "no change"
        self.assertTrue(np.isnan(universe.parse_number('N/A')))
        self.assertTrue(np.isnan(universe.parse_number(None)))

    def test_saved_finviz_csv(self):
        """The CSV files written by get_finvizfinance_stock_table.py read correctly."""
        path = HERE.parents[1] / 'get_market_data' / 'finvizfinance' / 'finvizfinance_technical_table.csv'
        df = universe.normalize_finviz(pd.read_csv(path, index_col=0))
        aal = df[df['Ticker'] == 'AAL'].iloc[0]
        self.assertAlmostEqual(aal['Change'], -0.0115)
        self.assertAlmostEqual(aal['Gap'], -0.0154)
        self.assertAlmostEqual(aal['ATR'], 0.45)

    def test_latest_finviz_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            d, now = Path(tmp), time.time()
            for age_hours, table in ((1, 'technical'), (2, 'technical'), (9, 'overview')):
                when = pd.Timestamp.fromtimestamp(now - age_hours * 3600).to_pydatetime()
                (d / universe.finviz_file_name(table, when)).write_text('x')
            newest = universe.latest_finviz_file(d, 'technical', 4, now)
            self.assertIn(str(int(now - 3600)), newest.name)
            self.assertIsNone(universe.latest_finviz_file(d, 'overview', 4, now))

    def test_latest_finviz_file_matches_elite(self):
        """latest_finviz_file finds finvizelite_* tables (the Elite export), not only finvizfinance_*."""
        with tempfile.TemporaryDirectory() as tmp:
            d, now = Path(tmp), time.time()
            stamp = pd.Timestamp.fromtimestamp(now - 3600).strftime('%Y%m%d_%H%M%S')
            (d / f'finvizelite_overview_stock_table_{stamp}_{int(now - 3600)}.csv').write_text('x')
            found = universe.latest_finviz_file(d, 'overview', 4, now)
            self.assertIsNotNone(found)
            self.assertTrue(found.name.startswith('finvizelite_'))

    def test_normalize_elite_schema(self):
        """The Finviz Elite export's full column names map to the same internal names as the scrape."""
        elite = pd.DataFrame([{'Ticker': 'RUN', 'Average Volume': '9,000,000', 'Shares Float': '20M',
                               'Relative Volume': '3.5', 'Average True Range': '2.40', 'Short Float': '15%',
                               'Price': 30.0, 'Change': '12.5%'}])
        out = universe.normalize_finviz(elite)
        row = out.iloc[0]
        self.assertAlmostEqual(row['Avg_Volume'], 9_000_000)
        self.assertAlmostEqual(row['Float'], 20_000_000)
        self.assertAlmostEqual(row['Rel_Volume'], 3.5)
        self.assertAlmostEqual(row['ATR'], 2.40)
        self.assertAlmostEqual(row['Change'], 0.125)

    def test_na_ticker_is_kept(self):
        """Real tickers spelled like missing values (NA = Nano Labs, NAN, NULL) are read as text, not NaN."""
        import importlib
        market_data = str(HERE.parent.parent)
        if market_data not in sys.path:
            sys.path.insert(0, market_data)
        client = importlib.import_module('get_market_data.finvizelite.client')
        raw = b'No.,Ticker,Price,Change\n1,NA,1.58,6.0%\n2,NULL,2.0,5%\n3,INO,1.9,190%\n4,,1,1%\n'
        with unittest.mock.patch('urllib.request.urlopen') as op:
            op.return_value.__enter__.return_value.read.return_value = raw
            df = client._fetch_csv('https://example/export', 5)
        self.assertEqual(universe.normalize_finviz(df)['Ticker'].tolist(), ['NA', 'NULL', 'INO'])

    def test_gainers_export_archived(self):
        import tempfile
        from osa_sip.config import Paths
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            df = pd.DataFrame({'Ticker': ['NA', 'INO'], 'Change': ['6%', '190%']})
            for d in range(12):                                     # 12 days: the oldest 2 pruned
                universe._archive_gainers(df, 'overview', paths, datetime.datetime(2026, 10, 1 + d, 9, 18, 4))
            root = Path(tmp) / universe.GAINERS_ARCHIVE
            days = sorted(p.name for p in root.iterdir())
            self.assertEqual(len(days), universe.GAINERS_KEEP_DAYS)
            self.assertEqual(days[-1], '2026-10-12')
            got = pd.read_csv(root / '2026-10-12' / 'overview_091804.csv', keep_default_na=False)
            self.assertEqual(got['Ticker'].tolist(), ['NA', 'INO'])

    def test_blank_ticker_is_dropped_not_a_crash(self):
        """11/02 09:18-10:31: a gainers row with no ticker (NaN) crashed every screener run."""
        df = pd.DataFrame({'Ticker': ['inlf', float('nan'), ' rbne '], 'Price': ['0.23', '1', '3']})
        self.assertEqual(universe.normalize_finviz(df)['Ticker'].tolist(), ['INLF', 'RBNE'])


class PruneTests(unittest.TestCase):
    def test_prune_moves_old_runs_to_history(self):
        import tempfile
        from osa_sip.storage import atomic_write_text, prune_runs
        archive = Path(tempfile.mkdtemp()) / 'reports' / 'archive'
        for stamp in ('20261001_090000', '20261002_090000', '20261003_090000'):
            atomic_write_text(archive / f'sip_daytrade_top10_{stamp}.csv', 'x')
            atomic_write_text(archive / f'sip_report_{stamp}.html', 'x')
        moved = prune_runs(archive, 2)   # keep the newest two runs, move the oldest off
        self.assertEqual(moved, 2)
        self.assertEqual(sorted(p.name for p in archive.glob('sip_daytrade_top10_*.csv')),   # not recursive
                         ['sip_daytrade_top10_20261002_090000.csv', 'sip_daytrade_top10_20261003_090000.csv'])
        self.assertEqual(sorted(p.name for p in (archive / 'history').iterdir()),   # kept, not deleted
                         ['sip_daytrade_top10_20261001_090000.csv', 'sip_report_20261001_090000.html'])


class SignalTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(tech_gate=False)

    def analyze(self, symbol, info=None, news=None):
        df = calculate_indicators(fake_history(symbol))
        m = signals.measure(df, info or {}, empty_catalysts() if news is None else news, self.settings)
        s = signals.score(m, self.settings)
        return m, s, signals.plan(m, s, self.settings)

    def test_bars_since_change(self):
        self.assertEqual(signals.bars_since_change(pd.Series([1, 1, -1, -1, -1])), 2)
        self.assertEqual(signals.bars_since_change(pd.Series([-1, -1, 1])), 0)
        self.assertIsNone(signals.bars_since_change(pd.Series([1, 1, 1])))

    def test_breakout_is_long_watch(self):
        m, s, p = self.analyze('RUN')
        self.assertEqual(m['Direction'], 'Bullish')
        self.assertGreater(m['RVOL'], 4)
        self.assertEqual(m['Breakout'], 'Up')
        self.assertEqual(s['Score_Volume'], 25)
        self.assertEqual(p['Action'], 'LONG WATCH')
        self.assertLess(p['Stop'], p['Entry'])
        self.assertAlmostEqual(p['Target_2'] - p['Entry'], 2 * (p['Entry'] - p['Stop']), places=1)

    def test_breakdown_is_short_watch(self):
        m, s, p = self.analyze('DUMP')
        self.assertEqual((m['Direction'], s['Side'], p['Action']), ('Bearish', 'Short', 'SHORT WATCH'))
        self.assertGreater(p['Stop'], p['Entry'])
        self.assertLess(p['Target_1'], p['Entry'])

    def test_quiet_stock_scores_low(self):
        _, s, p = self.analyze('QUIET')
        self.assertLess(s['SIP_Score'], 50)
        self.assertEqual(p['Action'], 'WATCH')
        self.assertEqual(s['Score_Volume'], 0)

    def test_score_parts_add_up(self):
        _, s, _ = self.analyze('RUN')
        parts = sum(v for k, v in s.items() if k.startswith('Score_'))
        self.assertAlmostEqual(parts, s['SIP_Score'])
        self.assertLessEqual(s['SIP_Score'], 100)

    def test_squeeze_and_news_points(self):
        news = pd.DataFrame([{'Number': 1, 'Timestamp': pd.Timestamp.now(), 'Type': 'News', 'Tags': 'Regulatory',
                              'Detail': 'FDA approval', 'Source': 'X', 'URL': ''}])
        _, s, _ = self.analyze('RUN', info={'shortPercentOfFloat': 0.25, 'floatShares': 10e6}, news=news)
        self.assertEqual((s['Score_Squeeze'], s['Score_Catalyst']), (4, 10))


class DayTradeTests(unittest.TestCase):
    def row(self, **extra):
        df = calculate_indicators(fake_history('RUN'))
        m = signals.measure(df, {}, empty_catalysts(), Settings(tech_gate=False))
        s = signals.score(m, Settings(tech_gate=False))
        return {'Ticker': 'RUN', **m, **s, **daytrade.daily_profile(df), **extra}

    def test_profile_percentiles_rise(self):
        p = daytrade.daily_profile(fake_history('RUN'))
        self.assertLessEqual(p['Runup_P50'], p['Runup_P70'])
        self.assertLessEqual(p['Runup_P85'], p['Runup_P95'])
        self.assertLessEqual(p['Dip_P40'], p['Dip_P75'])
        self.assertLessEqual(p['Dip_P75'], p['Dip_P90'])
        self.assertGreaterEqual(p['Profile_Days'], 12)

    def test_premium_regime_at_the_open(self):
        from osa_sip import model_params
        with unittest.mock.patch.dict(daytrade.DT, model_params.SIP_DEFAULTS, clear=True):   # the default rules
            self._test_premium_regime_at_the_open()

    def _test_premium_regime_at_the_open(self):
        """11/09 09:30:01 and 16:00:01 "SPY no bars, breadth 0/0": before a session's first 5 minute bar closes the
        regime reads the same day's session before it ("(opening: pre-market bars)" at 09:30, "(opening: regular
        session bars)" at 16:00); no SPY bars at all still says "SPY no bars"; after 09:35 / 16:05 a feed that stopped
        is not the opening (no fallback); 04:00 reads none, "(opening: no closed bar yet)"."""
        ny = 'America/New_York'
        idx = pd.date_range('2026-11-06 09:30', '2026-11-06 15:55', freq='5min', tz=ny).append(
            pd.date_range('2026-11-09 04:00', '2026-11-09 09:25', freq='5min', tz=ny))
        c = np.r_[np.full(78, 100.0), np.linspace(100.0, 101.0, len(idx) - 78)]
        bars = pd.DataFrame({'Open': c, 'High': c + 0.05, 'Low': c - 0.05, 'Close': c, 'Volume': 1000.0}, index=idx)
        rows = [{'Ticker': 'NVDA', '_premium': True, '_bars': bars}, {'Ticker': 'AMD', '_premium': True, '_bars': bars}]
        at = lambda hm: pd.Timestamp(f'2026-11-09 {hm}', tz=ny)             # noqa: E731
        g = daytrade.premium_regime({'SPY': bars}, rows, 'regular', at('09:30:01'))
        self.assertTrue(g['allowed'], g)
        self.assertTrue(g['text'].startswith('on allowed (pass): SPY over VWAP +1.00%, breadth 2/2'), g)
        self.assertTrue(g['text'].endswith('(opening: pre-market bars)'), g)
        self.assertEqual(daytrade.premium_regime({'SPY': bars}, rows, 'pre', at('09:30:00'))['text'],
                         g['text'].replace(' (opening: pre-market bars)', ''))    # a pre-market read of the same bars
        g = daytrade.premium_regime({'QQQ': bars}, rows, 'regular', at('09:30:01'))       # SPY's feed missing
        self.assertFalse(g['allowed'])
        self.assertIn('SPY no bars, breadth 2/2', g['text'])
        g = daytrade.premium_regime({'SPY': bars}, rows, 'regular', at('09:40:00'))       # bars stopped at 09:25
        self.assertFalse(g['allowed'])
        self.assertTrue(g['text'].startswith('on blocked (fail): SPY no bars, breadth 0/0'), g)
        self.assertNotIn('opening', g['text'])
        reg = bars.reindex(bars.index.append(pd.DatetimeIndex([at('09:30')])))
        reg.iloc[-1] = [101.0, 101.2, 100.9, 101.1, 5000.0]
        g = daytrade.premium_regime({'SPY': reg}, rows, 'regular', at('09:35:01'))         # the first bar closed
        self.assertIn('SPY over VWAP', g['text'])
        self.assertNotIn('opening', g['text'])
        # 11/09 16:00:01 the same: the post session's first bar closes at 16:05; today's regular session instead
        day = pd.date_range('2026-11-09 09:30', '2026-11-09 15:55', freq='5min', tz=ny)
        cr = np.linspace(101.0, 102.0, len(day))
        full = pd.concat([bars, pd.DataFrame({'Open': cr, 'High': cr + 0.05, 'Low': cr - 0.05, 'Close': cr,
                                              'Volume': 1000.0}, index=day)])
        prow = [{**r, '_bars': full} for r in rows]
        g = daytrade.premium_regime({'SPY': full}, prow, 'post', at('16:00:01'))
        self.assertTrue(g['allowed'], g)
        self.assertTrue(g['text'].startswith('on allowed (pass): SPY over VWAP +2.00%, breadth 2/2'), g)
        self.assertTrue(g['text'].endswith('(opening: regular session bars)'), g)
        self.assertEqual(daytrade.premium_regime({'SPY': full}, prow, 'regular', at('16:00:00'))['text'],
                         g['text'].replace(' (opening: regular session bars)', ''))
        g = daytrade.premium_regime({'SPY': full}, prow, 'post', at('16:10:00'))       # no post bars: an outage
        self.assertTrue(g['text'].startswith('on blocked (fail): SPY no bars, breadth 0/0'), g)
        self.assertNotIn('opening', g['text'])
        # 04:00: no earlier session today, nothing read, the note says why (no feed warning)
        g = daytrade.premium_regime({'SPY': full}, prow, 'pre', pd.Timestamp('2026-11-10 04:00:02', tz=ny))
        self.assertTrue(g['text'].startswith('on blocked (fail): SPY no bars, breadth 0/0'), g)
        self.assertTrue(g['text'].endswith('(opening: no closed bar yet)'), g)

    def test_premium_regime_sync_lows(self):
        from osa_sip import model_params
        with unittest.mock.patch.dict(daytrade.DT, model_params.SIP_DEFAULTS, clear=True):   # the default rules
            self._test_premium_regime_sync_lows()

    def _test_premium_regime_sync_lows(self):
        """A session low counts toward "crash sync lows" only after the session's first bar: 09:35 one bar in (every
        low the opening bar's) reads no crash; 10:30 with the group making new lows together still blocks."""
        ny = 'America/New_York'
        idx = pd.date_range('2026-11-06 09:30', '2026-11-06 15:55', freq='5min', tz=ny).append(
            pd.date_range('2026-11-09 04:00', '2026-11-09 10:25', freq='5min', tz=ny))
        crowd = ['NVDA', 'AMD', 'MU', 'AVGO']
        prev = np.full(78, 100.0)
        up = np.r_[prev, np.linspace(100.0, 101.0, 66), np.linspace(101.2, 102.0, 12)]     # 09:30 on: higher lows
        down = np.r_[prev, np.linspace(100.0, 101.0, 66), np.linspace(100.8, 99.0, 12)]   # 09:30 on: new lows
        mk = lambda c: pd.DataFrame({'Open': c, 'High': c + 0.05, 'Low': c - 0.05, 'Close': c, 'Volume': 1000.0},  # noqa: E731
                                    index=idx)
        at = lambda hm: pd.Timestamp(f'2026-11-09 {hm}', tz=ny)             # noqa: E731
        for c, hm, crash in ((up, '09:35:01', False), (down, '09:35:01', False), (up, '10:30:01', False),
                             (down, '10:30:01', True)):
            rows = [{'Ticker': t, '_premium': True, '_bars': mk(c)} for t in crowd]
            g = daytrade.premium_regime({'SPY': mk(up)}, rows, 'regular', at(hm))
            if crash:
                self.assertIn('lows 4, crash sync lows', g['text'])          # not the group's -4 %: sync lows alone
                self.assertFalse(g['allowed'], g)
            else:
                self.assertIn('lows 0, crash no', g['text'])

    def test_next_session(self):
        ny = 'America/New_York'
        self.assertEqual(daytrade.next_session(pd.Timestamp('2026-10-16 17:00', tz=ny))[0].isoformat(), '2026-10-19')
        self.assertEqual(daytrade.next_session(pd.Timestamp('2026-10-17 10:00', tz=ny))[0].isoformat(), '2026-10-19')
        self.assertEqual(daytrade.next_session(pd.Timestamp('2026-10-20 08:00', tz=ny)),
                         (pd.Timestamp('2026-10-20').date(), 'today'))

    def test_extended_hours(self):
        bars = fake_intraday('RUN')
        ext = daytrade.extended_hours(bars, datetime.datetime.now())
        self.assertAlmostEqual(ext['AH_Change'], 0.06, places=3)
        self.assertTrue(np.isnan(ext['PM_Change']))
        # the next morning's pre-market bars
        last = bars.index[-1].normalize() + pd.offsets.BDay(1)
        pm = pd.DataFrame({'Open': 1.0, 'High': 1.0, 'Low': 1.0, 'Close': ext['Regular_Close'] * 1.1, 'Volume': 1.0},
                          index=pd.date_range(last + pd.Timedelta(hours=7), periods=6, freq='5min'))
        ext = daytrade.extended_hours(pd.concat([bars, pm]), datetime.datetime.now())
        self.assertAlmostEqual(ext['PM_Change'], 0.10, places=3)

    def test_earnings_timing(self):
        day = pd.Timestamp('2026-10-20').date()
        at = lambda text: pd.Timestamp(text, tz='America/New_York').timestamp()  # noqa: E731
        self.assertEqual(daytrade.earnings_timing({'earningsTimestamp': at('2026-10-20 16:05')}, day), 'after close')
        self.assertEqual(daytrade.earnings_timing({'earningsTimestamp': at('2026-10-20 07:00')}, day), 'before open')
        self.assertEqual(daytrade.earnings_timing({'earningsTimestamp': at('2026-10-19 16:30')}, day),
                         'yesterday after close')
        self.assertEqual(daytrade.earnings_timing({'earningsTimestamp': at('2026-11-02 16:30')}, day), '')
        self.assertEqual(daytrade.earnings_timing({}, day), '')

    def test_plan_levels_in_order(self):
        r = self.row(Reference_Price=10.0)
        p = daytrade.plan(r)
        levels = [p['Stop_Exit'], p['Add_Price'], p['Buy_Start'], p['Sell_Target_1'], p['Sell_Target_2'],
                  p['Sell_Target_3'], p['Sell_Target_4']]
        self.assertEqual(levels, sorted(levels))
        self.assertEqual(len(set(levels)), len(levels))
        self.assertGreater(p['Gain_To_Peak_Pct'], 0)
        self.assertIn(p['Entry_Style'], ('Full size', 'Scale in', 'Hold off'))   # an entry style is always set
        self.assertNotIn('average down', (p.get('Entry_Style_Note') or '').lower())

    def test_entry_style_full_vs_scale_in(self):
        base = dict(Reference_Price=10.0, Dip_P40=0.01, Dip_P75=0.03, Dip_P90=0.05,
                    Runup_P50=0.03, Runup_P70=0.05, Runup_P85=0.08, Runup_P95=0.12, ATR_14=0.2)
        strong = daytrade.plan(self.row(Day_Trade_Score=70, Collapse_Risk='Low', Direction='Bullish', **base))
        weak = daytrade.plan(self.row(Day_Trade_Score=35, Collapse_Risk='High', Direction='Bearish', **base))
        self.assertEqual(strong['Entry_Style'], 'Full size')
        self.assertEqual(weak['Entry_Style'], 'Scale in')
        # the live bounce call overrides: a detected bounce upgrades, an exhausted sell-off holds off
        self.assertEqual(daytrade.entry_style(self.row(Day_Trade_Score=35, Collapse_Risk='High'), weak,
                                               'Bounce likely')['Entry_Style'], 'Full size')
        self.assertEqual(daytrade.entry_style(self.row(Day_Trade_Score=70, Collapse_Risk='Low'), strong,
                                              'Exhausted')['Entry_Style'], 'Hold off')

    def test_warnings(self):
        r = self.row(Reference_Price=10.0, RSI_14=90.0, Latest_News='Company prices $20M registered direct offering',
                     AH_Change=-0.05, Change=0.12, Direction='Bearish')
        sc = daytrade.score(r)
        text = ' '.join(sc['Warnings'])
        for words in ('Overbought', 'Offering / dilution', 'Fading after hours', 'bearish'):
            self.assertIn(words, text)
        self.assertEqual(sc['Collapse_Risk'], 'High')
        clean = daytrade.score(self.row(Reference_Price=10.0, RSI_14=60.0, Direction='Bullish'))
        self.assertEqual((clean['Collapse_Risk'], clean['Warnings']), ('Low', []))
        self.assertGreater(clean['Day_Trade_Score'], sc['Day_Trade_Score'])

    def test_sessions(self):
        self.assertIn('Pre-market', daytrade.score(self.row(AH_Change=0.04))['Sessions'])
        self.assertIn('After hours', daytrade.score(self.row(Earnings_Timing='after close'))['Sessions'])
        self.assertEqual(daytrade.score(self.row(Side='Short', RVOL=1.0, Breakout=''))['Sessions'], ['Market hours'])

    def test_price_points(self):
        cheap, dear = (daytrade.score(self.row(Reference_Price=p))['DT_Price'] for p in (4.0, 120.0))
        self.assertEqual((cheap, dear), (10.0, 0.0))


class FinvizScriptTests(unittest.TestCase):
    """python/get_market_data/finvizfinance/get_finvizfinance_stock_table.py with the fake finvizfinance."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.out = self.data / 'out'

    def tearDown(self):
        self.tmp.cleanup()

    def script(self, *args, fail=''):
        import subprocess
        fake_finviz(self.data, fail)
        return subprocess.run([sys.executable, Settings(tech_gate=False).finviz_script, '--path', str(self.out), '--sleep', '0',
                               '--retry-wait', '0', '--verbose', '0', *args], capture_output=True, text=True)

    def test_old_single_table_usage(self):
        done = self.script('--table', 'Overview')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        files = list(self.out.glob('finvizfinance_overview_stock_table_*.csv'))
        self.assertEqual(len(files), 1)
        self.assertRegex(files[0].name, universe.FINVIZ_FILE_RE)
        df = pd.read_csv(files[0], index_col=0)
        self.assertEqual(sorted(df['Ticker']), sorted(finviz_tables()['overview']['Ticker']))   # all 3 exchanges
        self.assertEqual(len(requests_made(self.data)), 3)

    def test_failed_exchange_writes_no_table(self):
        done = self.script('--tables', 'overview,technical', '--retries', '1', fail='technical:NASDAQ:99')
        self.assertEqual(done.returncode, 2)
        self.assertEqual(len(list(self.out.glob('finvizfinance_overview_*.csv'))), 1)
        self.assertEqual(list(self.out.glob('finvizfinance_technical_*.csv')), [])
        self.assertEqual(list(self.out.glob('.*')), [])
        self.assertIn('ERROR - finviz technical table not written', done.stdout)

    def test_usage(self):
        self.assertEqual(self.script('--table', 'nope').returncode, 64)
        self.assertEqual(self.script('--retries', '-1').returncode, 64)
        self.assertEqual(self.script('--help').returncode, 0)
        self.assertEqual(self.script('--table', 'overview', fail='overview:*:99').returncode, 1)

    def test_elite_export_url(self):
        """The finvizelite client builds the Elite CSV export URL from its own view and filter codes."""
        market_data = str(Path(Settings(tech_gate=False).finvizelite_script).parents[1])   # python/get_market_data
        sys.path.insert(0, market_data)
        try:
            from finvizelite.client import export_url
            url = export_url('overview', 'NASDAQ', 'TOK123', 'Over 2M')
        finally:
            sys.path.remove(market_data)
        self.assertIn('elite.finviz.com/export.ashx', url)
        self.assertIn('v=111', url)              # overview view code
        self.assertIn('exch_nasd', url)          # NASDAQ filter
        self.assertIn('sh_avgvol_o2000', url)    # Over 2M
        self.assertIn('auth=TOK123', url)

    def test_elite_export_countries(self):
        """geo_usa only when asked (the default of the client, as before); finviz_countries auto = every company
        on the exchanges with the Elite export (design rule 11/02), usa forces geo_usa; the free scrape is untouched."""
        market_data = str(Path(Settings(tech_gate=False).finvizelite_script).parents[1])
        sys.path.insert(0, market_data)
        try:
            from finvizelite.client import export_url
            self.assertIn('geo_usa', export_url('overview', 'NYSE', 'T', 'Over 2M'))
            self.assertNotIn('geo_usa', export_url('overview', 'NYSE', 'T', 'Over 2M', geo='all'))
            self.assertIn('exch_nyse', export_url('overview', 'NYSE', 'T', 'Over 2M', geo='all'))
        finally:
            sys.path.remove(market_data)
        from osa_sip.universe import finviz_geo
        self.assertEqual(finviz_geo(Settings()), 'all')
        self.assertEqual(finviz_geo(Settings(finviz_countries='usa')), 'usa')
        self.assertEqual(finviz_geo(Settings(finviz_countries='all')), 'all')


class EliteExportTests(unittest.TestCase):
    """The Elite client against canned export replies (no network): a screen that matches nothing on
    one exchange (AMEX) is an empty result, not a failure, and a non-table reply fails fast."""
    CSV = b'No.,Ticker,Company,Price\n1,AAA,A Co,10\n2,BBB,B Co,20\n'
    HEADER_ONLY = b'No.,Ticker,Company,Price\n'
    LOGIN_PAGE = b'<!DOCTYPE html>\n<html><head><title>Login</title></head><body>Sign in</body></html>\n'

    def setUp(self):
        market_data = str(Path(Settings(tech_gate=False).finvizelite_script).parents[1])   # python/get_market_data
        sys.path.insert(0, market_data)
        try:
            from finvizelite import client
        finally:
            sys.path.remove(market_data)
        self.client = client
        self.calls = []
        self.replies = {}
        self._urlopen = client.urllib.request.urlopen
        self._sleep = client.time.sleep
        client.urllib.request.urlopen = self.fake_urlopen
        client.time.sleep = lambda s: self.calls.append(('sleep', s))
        client._last_request = client._paced_until = 0.0

    def tearDown(self):
        self.client.urllib.request.urlopen = self._urlopen
        self.client.time.sleep = self._sleep
        self.client._last_request = self.client._paced_until = 0.0

    def fake_urlopen(self, req, timeout=None):
        import io
        url = req.full_url
        self.calls.append(('get', url))
        body = next(b for code, b in self.replies.items() if code in url)
        if isinstance(body, list):          # a sequence of replies, one per request
            body = body.pop(0) if len(body) > 1 else body[0]
        if isinstance(body, Exception):
            raise body
        return io.BytesIO(body)   # BytesIO is a context manager with read()

    def export(self, **kw):
        return self.client.export_table('technical', 'TOK', retry_wait=60, sleep=0, **kw)

    def gets(self):
        return [c for c in self.calls if c[0] == 'get']

    def test_header_only_exchange_is_empty_not_a_failure(self):
        self.replies = {'exch_nasd': self.CSV, 'exch_nyse': self.CSV, 'exch_amex': self.HEADER_ONLY}
        df = self.export()
        self.assertEqual(len(df), 4)
        self.assertNotIn('No.', df.columns)
        self.assertEqual(len(self.gets()), 3)          # one request each, no retries
        self.assertNotIn(('sleep', 60), self.calls)

    def test_empty_body_is_empty(self):
        self.replies = {'exch_nasd': self.CSV, 'exch_nyse': b'', 'exch_amex': b'  \n'}
        self.assertEqual(sorted(self.export()['Ticker']), ['AAA', 'BBB'])

    def test_nothing_matched_anywhere_keeps_the_columns(self):
        self.replies = {'exch_': self.HEADER_ONLY}
        df = self.export()
        self.assertTrue(df.empty)
        self.assertIn('Ticker', df.columns)

    def test_non_table_reply_fails_fast(self):
        self.replies = {'exch_nasd': self.CSV, 'exch_nyse': self.CSV, 'exch_amex': self.LOGIN_PAGE}
        with self.assertLogs('osa.marketdata.finvizelite', 'WARNING'):
            with self.assertRaises(self.client.FinvizEliteError):
                self.export()
        self.assertEqual(len(self.gets()), 3)          # AMEX asked once, not retried
        self.assertNotIn(('sleep', 60), self.calls)

    def test_network_errors_still_retry(self):
        import urllib.error
        self.replies = {'exch_nasd': urllib.error.URLError('timed out')}
        with self.assertLogs('osa.marketdata.finvizelite', 'WARNING'):
            self.assertIsNone(self.client.export_one('technical', 'NASDAQ', 'TOK', retries=2, retry_wait=60))
        self.assertEqual(len(self.gets()), 3)
        self.assertEqual([c[1] for c in self.calls if c[0] == 'sleep'], [60, 120])

    @staticmethod
    def too_many(retry_after=None):
        import email.message
        import urllib.error
        headers = email.message.Message()
        if retry_after is not None:
            headers['Retry-After'] = str(retry_after)
        return urllib.error.HTTPError('https://elite.finviz.com/export.ashx', 429, 'Too Many Requests', headers, None)

    def test_429_backs_off_5_15_45_then_succeeds(self):
        """11/10 20:30 patterns collect: a 429 is retried at 5, 15, 45 s (its own budget, not retry_wait)."""
        self.replies = {'exch_nasd': [self.too_many(), self.too_many(), self.too_many(), self.CSV]}
        df = self.client.export_one('overview', 'NASDAQ', 'TOK', retries=0, retry_wait=60)
        self.assertEqual(len(df), 2)
        self.assertEqual(len(self.gets()), 4)
        waits = [c[1] for c in self.calls if c[0] == 'sleep' and c[1] > self.client.RATE_LIMIT_PACE]   # not pacing
        self.assertEqual(waits, [5.0, 15.0, 45.0])

    def test_429_honours_retry_after_capped(self):
        self.replies = {'exch_nasd': [self.too_many(7), self.too_many(9999), self.CSV]}
        self.assertEqual(len(self.client.export_one('overview', 'NASDAQ', 'TOK')), 2)
        waits = [c[1] for c in self.calls if c[0] == 'sleep' and c[1] > self.client.RATE_LIMIT_PACE]   # not pacing
        self.assertEqual(waits, [7.0, self.client.RATE_LIMIT_MAX_WAIT])

    def test_429_gives_up_after_three_retries(self):
        self.replies = {'exch_nasd': self.too_many()}
        with self.assertLogs('osa.marketdata.finvizelite', 'WARNING') as logs:
            self.assertIsNone(self.client.export_one('overview', 'NASDAQ', 'TOK', retries=3))
        self.assertEqual(len(self.gets()), 4)
        self.assertIn('429', logs.output[-1])

    def test_no_pacing_without_a_429(self):
        """The SIP's live path: no 429, no min_interval -> no extra waits between requests."""
        self.replies = {'exch_': self.CSV}
        self.export()
        self.assertEqual([c for c in self.calls if c[0] == 'sleep' and c[1] > 0], [])

    def test_pacing_after_a_429_and_on_request(self):
        """After a 429 later requests are spaced RATE_LIMIT_PACE s apart; min_interval asks for it up front."""
        self.replies = {'exch_nasd': [self.too_many(0), self.CSV], 'exch_': self.CSV}
        self.export()           # NASDAQ 429 then OK; NYSE and AMEX paced
        paced = [c[1] for c in self.calls if c[0] == 'sleep' and c[1] > 0]
        self.assertEqual(len(paced), 3)    # before the NASDAQ retry, NYSE, AMEX (Retry-After 0 waits 0 s)
        self.assertTrue(all(0 < s <= self.client.RATE_LIMIT_PACE for s in paced), paced)
        self.client._last_request = self.client._paced_until = 0.0
        self.calls.clear()
        self.replies = {'exch_': self.CSV}
        self.client.export_table('overview', 'TOK', sleep=0, min_interval=2.5)
        paced = [c[1] for c in self.calls if c[0] == 'sleep' and c[1] > 0]
        self.assertEqual(len(paced), 2)
        self.assertTrue(all(0 < s <= 2.5 for s in paced), paced)


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.paths = Paths(self.data)

    def tearDown(self):
        self.tmp.cleanup()

    def test_full_run(self):
        rc = run_cli(self.data, 'EXTRA')
        self.assertEqual(rc, cli.EXIT_PARTIAL)   # BAD has no price history
        results = pd.read_csv(storage.full_path(self.paths.reports / 'sip_candidates.csv'))
        self.assertEqual(results['Ticker'].iloc[0], 'SQZ')
        self.assertNotIn('SPYX', set(results['Ticker']))    # ETF filtered out
        self.assertNotIn('PENNY', set(results['Ticker']))   # under the minimum price
        self.assertIn('EXTRA', set(results['Ticker']))      # requested ticker analyzed too
        # day-trade-first: the swing long/short lists are off by default
        self.assertFalse((self.paths.reports / 'sip_top10.csv').exists())
        self.assertFalse((self.paths.watchlists / 'sip_top10.txt').exists())
        page = (self.paths.reports / 'sip_report.html').read_text()
        self.assertIn('../css/osa_sip.css', page)
        self.assertIn('>Day trade top', page)
        self.assertNotIn('>Top 10 long (bullish)<', page)
        self.assertNotIn('<b>today</b>', page)   # news text is escaped
        self.assertTrue((self.paths.css / 'osa_sip.css').exists())
        self.assertTrue((self.paths.reports / 'sip_report.inc.html').read_text().startswith('<!-- OSA SIP'))
        # the download script saved the four tables, for the next run and for the old scripts
        self.assertEqual(len(list(self.paths.market_data.glob('finvizfinance_*_stock_table_*.csv'))), 4)

    def test_progress_for_the_process_manager(self):
        # osa_sip_manager.py sets OSA_SIP_PROGRESS_FILE and follows the run's stages through it
        progress = self.data / 'progress.json'
        seen = []
        from osa_sip import progress as progress_mod
        real = progress_mod.report

        def spy(stage, done=None, total=None, ticker=None):
            real(stage, done, total, ticker)
            seen.append(json.loads(progress.read_text()))
        os.environ['OSA_SIP_PROGRESS_FILE'] = str(progress)
        try:
            with unittest.mock.patch('osa_sip.progress.report', spy), \
                    unittest.mock.patch('osa_sip.pipeline.progress', spy):
                run_cli(self.data, 'EXTRA')
        finally:
            del os.environ['OSA_SIP_PROGRESS_FILE']
        stages = [s['stage'] for s in seen]
        for stage in ('universe', 'gainers', 'analyze', 'bars', 'charts', 'reports'):
            self.assertIn(stage, stages)
        analyze = [s for s in seen if s['stage'] == 'analyze']
        self.assertEqual(analyze[0]['done'], 0)
        self.assertEqual(analyze[-1]['done'], analyze[-1]['total'] - 1)
        self.assertIn('ticker', analyze[-1])
        progress_mod.report('universe')        # no variable: nothing written, nothing fails
        self.assertEqual(json.loads(progress.read_text())['stage'], 'reports')

    def test_show_swing_lists(self):
        rc = run_cli(self.data, '--show-swing-lists', 'EXTRA')
        self.assertEqual(rc, cli.EXIT_PARTIAL)
        top = pd.read_csv(storage.full_path(self.paths.reports / 'sip_top10.csv'))
        self.assertEqual(list(top[top['List'] == 'Long']['Ticker']), ['SQZ', 'RUN'])
        self.assertEqual(list(top[top['List'] == 'Short']['Ticker']), ['DUMP'])
        watch = (self.paths.watchlists / 'sip_top10.txt').read_text()
        self.assertIn('# NAME:Stocks In Play Top 10', watch)
        self.assertIn('>Top 10 long (bullish)<', (self.paths.reports / 'sip_report.html').read_text())
        self.assertEqual(list(self.paths.market_data.glob('.*')), [])   # no temporary files left
        # one request per table and exchange, never all exchanges at once
        made = requests_made(self.data)
        self.assertEqual(len(made), 12)
        for table in ('overview', 'technical', 'performance', 'ownership'):
            self.assertEqual([r.split()[1] for r in made if r.startswith(table)], list(EXCHANGES))
        self.assertTrue(all('"Average Volume": "Over 2M"' in r and '"Country": "USA"' in r for r in made))

    def test_daytrade_list(self):
        provider = FakeProvider()
        fake_finviz(self.data)
        rc = cli.main(['--no-tech-gate', '--data-dir', str(self.data), '--request-delay', '0', '--log-level', 'ERROR',
                       '--source', 'none', '--daytrade-candidates', '4', '--daytrade-min-score', '0',
                       'RUN', 'DUMP', 'SQZ', 'QUIET', 'OFFR', 'NOINTRA'], provider=provider)
        self.assertEqual(rc, cli.EXIT_OK)
        regime = {'SPY', 'QQQ', 'SOXX'}                         # the premium regime's bars (daytrade.premium_regime)
        self.assertLessEqual(len([c for c in provider.intraday_calls if c[0] not in regime]), 4)   # only the best candidates
        self.assertEqual({c[0] for c in provider.intraday_calls} & regime, regime)
        self.assertTrue(all(c[1:] == ('5m', True) for c in provider.intraday_calls))
        dt = pd.read_csv(storage.full_path(self.paths.reports / 'sip_daytrade_top10.csv'))
        self.assertEqual(list(dt['DT_Rank']), list(range(1, len(dt) + 1)))
        self.assertEqual(list(dt['Day_Trade_Score']), sorted(dt['Day_Trade_Score'], reverse=True))
        run = dt[dt['Ticker'] == 'RUN'].iloc[0]
        self.assertEqual(run['Reference_Source'], 'after hours')
        self.assertIn('Pre-market', run['Sessions'])
        self.assertLess(run['Stop_Exit'], run['Add_Price'])
        self.assertIn(run['Entry_Style'], ('Full size', 'Scale in', 'Hold off'))
        self.assertLess(run['Buy_Start'], run['Sell_Target_1'])
        self.assertIn('EXIT the whole position', run['Exit_Rules'])
        self.assertTrue(len(list((self.paths.archive).glob('sip_daytrade_top10_*.csv'))), 1)
        watch = (self.paths.watchlists / 'sip_daytrade_top10.txt').read_text()
        self.assertIn('# NAME:SIP Day Trade Top 10', watch)
        self.assertIn('RUN  # buy', watch)
        page = (self.paths.reports / 'sip_report.html').read_text()
        self.assertIn('Day trade top', page)
        self.assertIn('Start position', page)
        self.assertIn('Stop / exit', page)
        offr = dt[dt['Ticker'] == 'OFFR']
        if not offr.empty:   # listed only with its dilution warning
            self.assertIn('Offering / dilution', offr.iloc[0]['Warnings'])
            self.assertEqual(offr.iloc[0]['Collapse_Risk'], 'High')

    def test_daytrade_without_intraday(self):
        provider = FakeProvider()
        fake_finviz(self.data)
        cli.main(['--no-tech-gate', '--data-dir', str(self.data), '--request-delay', '0', '--log-level', 'ERROR', '--source', 'none',
                  '--no-intraday', '--daytrade-min-score', '0', 'RUN', 'SQZ'], provider=provider)
        self.assertEqual(provider.intraday_calls, [])
        dt = pd.read_csv(storage.full_path(self.paths.reports / 'sip_daytrade_top10.csv'))
        self.assertTrue((dt['Reference_Source'] == 'last close').all())

    def test_blocked_request_is_retried(self):
        rc = run_cli(self.data, fail='technical:NYSE:2')
        self.assertEqual(rc, cli.EXIT_PARTIAL)   # BAD only
        self.assertEqual(len([r for r in requests_made(self.data) if r.startswith('technical NYSE')]), 3)
        self.assertEqual(len(list(self.paths.market_data.glob('finvizfinance_technical_*.csv'))), 1)
        results = pd.read_csv(storage.full_path(self.paths.reports / 'sip_candidates.csv'))
        self.assertEqual(results['Ticker'].iloc[0], 'SQZ')

    def test_table_left_out_when_an_exchange_stays_blocked(self):
        rc = run_cli(self.data, '--finviz-retries', '1', fail='ownership:AMEX:99')
        self.assertEqual(rc, cli.EXIT_PARTIAL)
        self.assertEqual(list(self.paths.market_data.glob('finvizfinance_ownership_*.csv')), [])
        self.assertEqual(len(list(self.paths.market_data.glob('finvizfinance_*.csv'))), 3)
        universe = pd.read_csv(next(self.paths.archive.glob('sip_universe_*.csv')))
        self.assertNotIn('Short_Float', universe.columns)   # the ownership columns are missing
        self.assertIn('Rel_Volume', universe.columns)

    def test_second_run_archives_watchlist_and_reuses_tables(self):
        run_cli(self.data)
        time.sleep(1.1)   # new run stamp
        before = len(requests_made(self.data))
        rc = run_cli(self.data, fail=ALL_BLOCKED)   # Finviz blocked: the saved tables are used
        self.assertEqual(rc, cli.EXIT_PARTIAL)
        self.assertEqual(len(requests_made(self.data)), before)   # nothing downloaded again
        archived = list((self.paths.watchlists / 'archive').glob('sip_daytrade_top10_*.txt'))
        self.assertEqual(len(archived), 1)
        self.assertIn('# PROC:NO', archived[0].read_text())

    def test_yahoo_fallback(self):
        quotes = {'most_actives': [
            {'symbol': 'RUN', 'longName': 'Run Inc', 'regularMarketPrice': 30, 'regularMarketChangePercent': 12.0,
             'regularMarketVolume': 9e6, 'averageDailyVolume3Month': 2e6, 'regularMarketOpen': 28,
             'regularMarketPreviousClose': 26.7, 'quoteType': 'EQUITY'},
            {'symbol': 'QQQX', 'regularMarketPrice': 300, 'regularMarketVolume': 9e6,
             'averageDailyVolume3Month': 9e6, 'quoteType': 'ETF'}]}
        rc = run_cli(self.data, '--source', 'auto', '--finviz-retries', '0', fail=ALL_BLOCKED,
                     screener=lambda name, count: quotes.get(name, []), nasdaq=lambda: [])
        self.assertEqual(rc, cli.EXIT_OK)
        results = pd.read_csv(storage.full_path(self.paths.reports / 'sip_candidates.csv'))
        self.assertEqual(list(results['Ticker']), ['RUN'])
        self.assertEqual(results['Source'].iloc[0], 'Yahoo most_actives')

    def test_tickers_only(self):
        wl = self.data / 'list.txt'
        wl.write_text('# NAME:Test\nRUN, DUMP  # comment\n')
        self.assertEqual(run_cli(self.data, '--source', 'none', '-f', str(wl)), cli.EXIT_OK)
        results = pd.read_csv(storage.full_path(self.paths.reports / 'sip_candidates.csv'))
        self.assertEqual(sorted(results['Ticker']), ['DUMP', 'RUN'])

    NASDAQ_ROWS = [
        {'symbol': 'RUN', 'name': 'Run Inc', 'lastsale': '$30.00', 'pctchange': '12.50%',
         'volume': '9,000,000', 'marketCap': '1,000,000,000', 'sector': 'Technology', 'industry': 'Solar'},
        {'symbol': 'QUIET', 'name': 'Quiet Co', 'lastsale': '$50.00', 'pctchange': '--',
         'volume': '3,000,000', 'marketCap': '2,000,000,000'},
        {'symbol': 'PENNY', 'name': 'Penny', 'lastsale': '$0.50', 'pctchange': '30%', 'volume': '9,000,000'},
        {'symbol': 'THIN', 'name': 'Thin Volume', 'lastsale': '$25.00', 'pctchange': '5%', 'volume': '100,000'},
    ]

    def test_nasdaq_source(self):
        rc = run_cli(self.data, '--source', 'nasdaq', nasdaq=lambda: list(self.NASDAQ_ROWS))
        self.assertEqual(rc, cli.EXIT_OK)
        results = pd.read_csv(storage.full_path(self.paths.reports / 'sip_candidates.csv'))
        tickers = list(results['Ticker'])
        self.assertIn('RUN', tickers)
        self.assertNotIn('PENNY', tickers)     # under $1: dropped by the pre-screen
        self.assertNotIn('THIN', tickers)      # under 1M volume: dropped (today's volume stands in for average)
        self.assertEqual(results['Source'].iloc[0], 'Nasdaq')

    def test_auto_falls_back_to_nasdaq_when_finviz_blocked(self):
        rc = run_cli(self.data, '--source', 'auto', '--finviz-retries', '0', fail=ALL_BLOCKED,
                     nasdaq=lambda: list(self.NASDAQ_ROWS))
        self.assertEqual(rc, cli.EXIT_OK)
        results = pd.read_csv(storage.full_path(self.paths.reports / 'sip_candidates.csv'))
        self.assertEqual(results['Source'].iloc[0], 'Nasdaq')

    def test_nasdaq_empty_errors(self):
        self.assertEqual(run_cli(self.data, '--source', 'nasdaq', nasdaq=lambda: []), cli.EXIT_FAILED)

    def test_seed_source(self):
        seed = self.data / 'seed.txt'
        seed.write_text('# NAME: My seed\nRUN, DUMP\nSQZ  # a note\n')
        self.assertEqual(run_cli(self.data, '--source', 'seed', '--seed-file', str(seed)), cli.EXIT_OK)
        results = pd.read_csv(storage.full_path(self.paths.reports / 'sip_candidates.csv'))
        self.assertEqual(sorted(results['Ticker']), ['DUMP', 'RUN', 'SQZ'])   # all seed tickers analyzed
        self.assertEqual(results['Source'].iloc[0], 'Seed')

    def test_seed_missing_file_errors(self):
        self.assertEqual(run_cli(self.data, '--source', 'seed', '--seed-file', str(self.data / 'none.txt')),
                         cli.EXIT_FAILED)

    def test_usage_errors(self):
        self.assertEqual(run_cli(self.data, '--source', 'none'), cli.EXIT_USAGE)
        self.assertEqual(run_cli(self.data, 'bad ticker!'), cli.EXIT_USAGE)
        self.assertEqual(run_cli(self.data, '--finviz-tables', 'nope'), cli.EXIT_USAGE)

    def test_nothing_analyzed(self):
        # stocks asked, none scored: finished with nothing published, exit 5 (PROD's no-score exit, 11/20)
        self.assertEqual(run_cli(self.data, '--source', 'none', 'BAD'), cli.EXIT_NO_SCORE)

    def test_run_lock(self):
        from osa_sip.storage import run_lock
        with run_lock(self.data / 'screeners' / 'sip'):
            self.assertEqual(run_cli(self.data), cli.EXIT_BUSY)


class EliteTokenWarningTests(unittest.TestCase):
    """A Finviz source without the Elite token warns loudly (so a cron that forgot to source it is
    not a silent failure)."""

    def _build(self, settings):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            paths.create()
            return universe.build_universe(
                settings, paths, finviz_downloader=lambda *a, **k: None,
                nasdaq_downloader=lambda: [], yahoo_screener=lambda name, count: [])

    def test_warns_without_token(self):
        with self.assertLogs('osa_sip.universe', level='WARNING') as cm:
            self._build(Settings(tech_gate=False, source='auto'))
        self.assertTrue(any('Finviz Elite token not set' in m for m in cm.output))

    def test_no_warning_with_token(self):
        with self.assertLogs('osa_sip.universe', level='INFO') as cm:
            self._build(Settings(tech_gate=False, source='auto', finviz_auth='tok'))
        self.assertFalse(any('Finviz Elite token not set' in m for m in cm.output))

    def test_no_warning_for_nasdaq_source(self):
        with self.assertLogs('osa_sip.universe', level='INFO') as cm:
            self._build(Settings(tech_gate=False, source='nasdaq'))
        self.assertFalse(any('Finviz Elite token not set' in m for m in cm.output))


class FinvizFormatTests(unittest.TestCase):
    """finviz_universe must read both downloader formats: the finvizfinance scrape (CSV with a
    leading index column) and the finvizelite export (CSV with no index column)."""

    def _writer(self, prefix, with_index):
        def writer(tables, settings, paths):
            frame = pd.DataFrame([{'Ticker': 'RUN', 'Company': 'Run Inc', 'Price': 5.0,
                                   'Average Volume': 9_000_000, 'Change': '12%'}])
            for t in tables:
                name = universe.finviz_file_name(t, datetime.datetime.now()).replace('finvizfinance_', prefix)
                frame.to_csv(paths.market_data / name, index=with_index)
            return 0
        return writer

    def _universe(self, prefix, with_index):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            paths.create()
            return universe.finviz_universe(Settings(tech_gate=False, finviz_tables=('overview',)), paths,
                                            downloader=self._writer(prefix, with_index))

    def test_reads_elite_export_no_index(self):
        df = self._universe('finvizelite_', with_index=False)   # Elite: no leading index column
        self.assertEqual(list(df['Ticker']), ['RUN'])

    def test_reads_scrape_with_index(self):
        df = self._universe('finvizfinance_', with_index=True)  # scrape: leading index column
        self.assertEqual(list(df['Ticker']), ['RUN'])


class IntradayTimingTests(unittest.TestCase):
    TODAY = datetime.datetime(2026, 10, 16, 12, 0)   # a Friday, noon ET
    PLAN = {'Buy_Start': 10.0, 'Add_Price': 9.5, 'Stop_Exit': 9.0,
            'Sell_Target_1': 11.0, 'Sell_Target_4': 13.0}

    @staticmethod
    def _one_bar(price):
        idx = pd.date_range('2026-10-16 10:00', periods=1, freq='5min', tz='America/New_York')
        return pd.DataFrame({'Open': [price], 'High': [price], 'Low': [price], 'Close': [price],
                             'Volume': [10000.0]}, index=idx)

    def _state(self, price, mode='halfway', atr=0.5):
        return intraday.live_state(self._one_bar(price), self.PLAN, mode, atr)['Entry_State']

    def test_chase_line_modes(self):
        self.assertAlmostEqual(intraday.chase_line(self.PLAN, 'halfway', 0.5), 10.5)
        self.assertAlmostEqual(intraday.chase_line(self.PLAN, 'target1', 0.5), 11.0)
        self.assertAlmostEqual(intraday.chase_line(self.PLAN, 'atr', 1.0), 11.0)

    def test_entry_states(self):
        self.assertEqual(self._state(9.8), 'Buy window')
        self.assertEqual(self._state(9.4), 'Add zone')
        self.assertEqual(self._state(8.9), 'Below stop')
        self.assertEqual(self._state(10.3), 'Entry still ok')     # halfway chase line 10.5
        self.assertEqual(self._state(10.8), 'Chasing')
        self.assertEqual(self._state(13.1), 'Missed')
        self.assertEqual(self._state(10.8, 'target1'), 'Entry still ok')   # chase line now 11.0
        self.assertEqual(self._state(11.5, 'target1'), 'Chasing')

    def test_buy_sell_windows_order(self):
        # momentum: low early, high late -> sell is the peak (after the buy)
        mom = intraday.buy_sell_windows({'Entry_Window_Min': (585, 600), 'Peak_Window_Min': (780, 840),
                                         'Bounce_Window_Min': (float('nan'), float('nan'))})
        self.assertEqual(mom['Buy_Window_Min'], (585, 600))
        self.assertEqual(mom['Sell_Window_Min'], (780, 840))
        self.assertFalse(mom['Sell_Is_Bounce'])
        # gap-and-fade: high in the morning (before the low) -> the sell is the bounce, not the peak
        fade = intraday.buy_sell_windows({'Entry_Window_Min': (780, 810), 'Peak_Window_Min': (585, 615),
                                         'Bounce_Window_Min': (870, 900)})
        self.assertEqual(fade['Sell_Window_Min'], (870, 900))
        self.assertTrue(fade['Sell_Is_Bounce'])
        # pure fade into the close: no high after the low -> no sell window
        pure = intraday.buy_sell_windows({'Entry_Window_Min': (900, 930), 'Peak_Window_Min': (585, 615),
                                         'Bounce_Window_Min': (float('nan'), float('nan'))})
        self.assertIsNone(pure['Sell_Window_Min'])
        self.assertEqual(pure['Sell_Window'], '')

    def test_timing_windows(self):
        frames = []
        for day in pd.bdate_range(end='2026-10-15', periods=6):
            idx = pd.date_range(pd.Timestamp(day.date()).tz_localize('America/New_York')
                                + pd.Timedelta(hours=9, minutes=30), periods=78, freq='5min')
            n = len(idx)
            close = np.interp(np.arange(n), [0, 3, 24, n - 1], [100, 98, 105, 103])  # low ~9:45, high ~11:30
            frames.append(pd.DataFrame({'Open': close, 'High': close + 0.3, 'Low': close - 0.3,
                                        'Close': close, 'Volume': np.full(n, 1000.0)}, index=idx))
        prof = intraday.timing_profile(pd.concat(frames), self.TODAY, lookback_days=10)
        self.assertGreaterEqual(prof['Timing_Days'], 5)
        self.assertIn('AM', prof['Entry_Window'])
        self.assertTrue(prof['Peak_Window'])

    def _today_rise_fall(self, fall_volume):
        close = np.concatenate([np.linspace(100, 110, 32), np.linspace(110, 101, 46)])
        vol = np.concatenate([np.full(32, 1000.0), np.full(46, fall_volume)])
        idx = pd.date_range('2026-10-16 09:30', periods=len(close), freq='5min', tz='America/New_York')
        return pd.DataFrame({'Open': close, 'High': close + 0.2, 'Low': close - 0.2,
                             'Close': close, 'Volume': vol}, index=idx)

    def test_peak_broken_and_exhausted(self):
        cyc = intraday.trend_cycle(self._today_rise_fall(fall_volume=3000.0))
        self.assertTrue(cyc['Peak_Broken'])
        self.assertEqual(cyc['Selloff_Type'], 'Exhausted')
        self.assertTrue(cyc['Break_Time'])

    def test_still_trending_up_not_broken(self):
        up = np.linspace(100, 112, 70)
        idx = pd.date_range('2026-10-16 09:30', periods=len(up), freq='5min', tz='America/New_York')
        rising = pd.DataFrame({'Open': up, 'High': up + 0.2, 'Low': up - 0.2, 'Close': up,
                               'Volume': np.full(len(up), 1000.0)}, index=idx)
        self.assertFalse(intraday.trend_cycle(rising)['Peak_Broken'])


class MoversScreenTests(unittest.TestCase):
    """The second Finviz pass that pulls today's gappers with a lower average-volume floor."""

    class FakeClient:
        def __init__(self, rows):
            self.rows, self.calls = rows, []

        def export_table(self, table, auth, exchanges=None, avg_volume='Over 2M', retries=3,
                         retry_wait=60.0, timeout=60.0, sleep=2.0, extra_filters=(), geo='usa'):
            self.calls.append({'table': table, 'avg_volume': avg_volume, 'filters': tuple(extra_filters),
                               'geo': geo})
            return pd.DataFrame(self.rows)

    def _settings(self, **extra):
        base = dict(finviz_auth='TOKEN', finviz_tables=('overview',), finviz_sleep=0, movers_screen=True,
                    movers_avg_volume='Over 300K', movers_min_rel_volume=1.5, movers_min_price=1.0)
        base.update(extra)
        return Settings(**base)

    def test_movers_pulls_active_gappers_only(self):
        rows = [{'Ticker': 'RUNR', 'Price': 2.5, 'Change': 0.35, 'Volume': 8_000_000, 'Avg Volume': 400_000, 'Rel Volume': 6.0},
                {'Ticker': 'QUIET', 'Price': 3.0, 'Change': 0.01, 'Volume': 500_000, 'Avg Volume': 450_000, 'Rel Volume': 1.1}]
        client = self.FakeClient(rows)
        out = universe.finviz_movers(self._settings(), Paths(Path(tempfile.gettempdir())), client=client)
        self.assertEqual(list(out['Ticker']), ['RUNR'])                 # QUIET is below the rel-volume bar
        self.assertTrue((out['Source'] == 'Finviz movers').all())
        self.assertEqual(client.calls[0]['avg_volume'], 'Over 300K')    # the lower floor
        self.assertIn('sh_relvol_o1.5', client.calls[0]['filters'])
        self.assertIn('sh_price_o1', client.calls[0]['filters'])

    def test_movers_off_or_no_token(self):
        rows = [{'Ticker': 'X', 'Price': 2.0, 'Change': 0.3, 'Volume': 4_000_000, 'Avg Volume': 400_000, 'Rel Volume': 9.0}]
        self.assertTrue(universe.finviz_movers(self._settings(movers_screen=False),
                                               Paths(Path(tempfile.gettempdir())), client=self.FakeClient(rows)).empty)
        self.assertTrue(universe.finviz_movers(self._settings(finviz_auth=''),
                                               Paths(Path(tempfile.gettempdir())), client=self.FakeClient(rows)).empty)

    def test_prescreen_exempts_movers_from_avg_volume_floor(self):
        df = pd.DataFrame([
            {'Ticker': 'MOVR', 'Price': 2.0, 'Avg_Volume': 400_000, 'Volume': 4_000_000, 'Rel_Volume': 6.0, 'Change': 0.30, 'Source': 'Finviz movers'},
            {'Ticker': 'LIQ', 'Price': 5.0, 'Avg_Volume': 3_000_000, 'Volume': 3_000_000, 'Rel_Volume': 1.0, 'Change': 0.02, 'Source': 'Finviz'},
            {'Ticker': 'THIN', 'Price': 5.0, 'Avg_Volume': 400_000, 'Volume': 400_000, 'Rel_Volume': 1.0, 'Change': 0.00, 'Source': 'Finviz'},
            {'Ticker': 'PENNY', 'Price': 0.50, 'Avg_Volume': 800_000, 'Volume': 5_000_000, 'Rel_Volume': 8.0, 'Change': 0.50, 'Source': 'Finviz movers'},
        ])
        kept = set(universe.prescreen(df, self._settings())['Ticker'])
        self.assertIn('MOVR', kept)       # a mover below the 1M avg-volume floor is kept (today's activity)
        self.assertIn('LIQ', kept)        # a liquid non-mover is kept
        self.assertNotIn('THIN', kept)    # a thin non-mover is dropped by the 1M floor
        self.assertNotIn('PENNY', kept)   # a sub-$1 mover is dropped by movers_min_price ($1)


class GainersScreenTests(unittest.TestCase):
    """The dedicated Finviz pass that screens the whole market for the session's gainers (by change)."""

    class FakeClient:
        def __init__(self, rows):
            self.rows, self.calls = rows, []

        def export_table(self, table, auth, exchanges=None, avg_volume='Over 2M', retries=3,
                         retry_wait=60.0, timeout=60.0, sleep=2.0, extra_filters=(), sort='', geo='usa'):
            self.calls.append({'table': table, 'avg_volume': avg_volume,
                               'filters': tuple(extra_filters), 'sort': sort, 'geo': geo})
            return pd.DataFrame(self.rows)

    def _settings(self, **extra):
        base = dict(finviz_auth='TOKEN', finviz_tables=('overview',), finviz_sleep=0, gainers_screen=True,
                    gainers_avg_volume='Over 100K', gainers_min_price=1.0, movers_min_change=0.02)
        base.update(extra)
        return Settings(**base)

    def test_change_up_filter_steps(self):
        self.assertEqual(universe._change_up_filter(0.02), 'ta_change_u2')
        self.assertEqual(universe._change_up_filter(0.12), 'ta_change_u10')   # nearest step at or below 12%
        self.assertEqual(universe._change_up_filter(0.0), 'ta_change_u')      # up at all

    def test_gainers_screen_filters_sort_and_source(self):
        rows = [{'Ticker': 'UP', 'Price': 3.0, 'Change': 0.25, 'Volume': 5_000_000, 'Avg Volume': 300_000},
                {'Ticker': 'MILD', 'Price': 4.0, 'Change': 0.03, 'Volume': 900_000, 'Avg Volume': 200_000}]
        client = self.FakeClient(rows)
        out = universe.finviz_gainers(self._settings(), Paths(Path(tempfile.gettempdir())), client=client)
        self.assertEqual(set(out['Ticker']), {'UP', 'MILD'})            # both up >= 2%
        self.assertTrue((out['Source'] == 'Finviz gainers').all())
        self.assertEqual(client.calls[0]['avg_volume'], 'Over 100K')    # the low floor to catch gappers
        self.assertEqual(client.calls[0]['sort'], '-change')            # biggest gainer first
        self.assertIn('ta_change_u2', client.calls[0]['filters'])
        self.assertIn('sh_price_o1', client.calls[0]['filters'])

    def test_gainers_screen_drops_losers_and_honors_off(self):
        rows = [{'Ticker': 'UP', 'Price': 3.0, 'Change': 0.25, 'Volume': 5_000_000, 'Avg Volume': 300_000},
                {'Ticker': 'DOWN', 'Price': 4.0, 'Change': -0.05, 'Volume': 900_000, 'Avg Volume': 200_000}]
        out = universe.finviz_gainers(self._settings(), Paths(Path(tempfile.gettempdir())), client=self.FakeClient(rows))
        self.assertEqual(list(out['Ticker']), ['UP'])                  # DOWN removed by the change backstop
        self.assertTrue(universe.finviz_gainers(self._settings(gainers_screen=False),
                                                Paths(Path(tempfile.gettempdir())), client=self.FakeClient(rows)).empty)
        self.assertTrue(universe.finviz_gainers(self._settings(finviz_auth=''),
                                                Paths(Path(tempfile.gettempdir())), client=self.FakeClient(rows)).empty)


    def test_afterhours_gainers_rank_by_the_move_since_the_close(self):
        """After 4 PM Finviz's Change is still the day's move: the after-hours pass ranks by the export's
        After-Hours Change, prices at the after-hours close and needs real after-hours volume."""
        rows = [{'Ticker': 'DAYWIN', 'Price': 3.25, 'Change': '69.27%', 'Volume': 36e6, 'After-Hours Close': 2.93,
                 'After-Hours Change': '-9.84%', 'After-Hours Volume': 8_331_044},
                {'Ticker': 'AHRUN', 'Price': 2.30, 'Change': '1.00%', 'Volume': 2e6, 'After-Hours Close': 2.88,
                 'After-Hours Change': '25.22%', 'After-Hours Volume': 6_613_350},
                {'Ticker': 'AHUP', 'Price': 56.15, 'Change': '0.50%', 'Volume': 1e6, 'After-Hours Close': 61.25,
                 'After-Hours Change': '9.08%', 'After-Hours Volume': 102_510},
                {'Ticker': 'ODDLOT', 'Price': 1.24, 'Change': '0.00%', 'Volume': 3e5, 'After-Hours Close': 1.39,
                 'After-Hours Change': '12.10%', 'After-Hours Volume': 1_564}]
        client = self.FakeClient(rows)
        out = universe.afterhours_gainers(self._settings(), Paths(Path(tempfile.gettempdir())), client=client)
        self.assertEqual(list(out['Ticker']), ['AHRUN', 'AHUP'])          # the day winner and the odd lot are out
        self.assertAlmostEqual(out['Change'].iloc[0], 0.2522)
        self.assertAlmostEqual(out['Price'].iloc[0], 2.88)
        self.assertAlmostEqual(out['Day_Change'].iloc[0], 0.01)
        self.assertTrue((out['Source'] == 'Finviz after-hours gainers').all())
        self.assertEqual(client.calls[0]['table'], 'afterhours')
        self.assertTrue(universe.afterhours_gainers(self._settings(finviz_auth=''),
                                                    Paths(Path(tempfile.gettempdir())), client=client).empty)

    def test_afterhours_export_url_has_the_after_hours_columns(self):
        from get_market_data.finvizelite import client as fvz
        url = fvz.export_url('afterhours', 'NASDAQ', 'TOKEN', 'Over 100K')
        self.assertIn('v=152', url)
        self.assertIn('c=1%2C2%2C3%2C4%2C5%2C6%2C61%2C63%2C64%2C65%2C66%2C67%2C71%2C72%2C141', url)
        self.assertNotIn('c=', fvz.export_url('overview', 'NASDAQ', 'TOKEN', 'Over 100K'))

class MoversListTests(unittest.TestCase):
    """The dedicated pre/post movers lists and the blended top-10 fix (movers get their bars)."""

    def test_session_phase(self):
        from osa_sip.report_movers import session_phase
        et = lambda h, m: pd.Timestamp(f'2026-10-22 {h:02d}:{m:02d}', tz='America/New_York')  # noqa: E731
        self.assertEqual(session_phase(et(8, 0)), 'pre')
        self.assertEqual(session_phase(et(9, 29)), 'pre')
        self.assertEqual(session_phase(et(9, 30)), 'regular')
        self.assertEqual(session_phase(et(15, 59)), 'regular')
        self.assertEqual(session_phase(et(16, 0)), 'post')
        self.assertEqual(session_phase(et(19, 30)), 'post')

    def test_movers_frame_ranks_gainers_by_change(self):
        from osa_sip.report_movers import movers_frame
        uni = pd.DataFrame([
            {'Ticker': 'AAA', 'Change': 0.08, 'Rel_Volume': 2.0, 'Price': 3.0, 'Company': 'A Co'},
            {'Ticker': 'BBB', 'Change': 0.30, 'Rel_Volume': 9.0, 'Price': 4.0, 'Company': 'B Co'},
            {'Ticker': 'DOWN', 'Change': -0.12, 'Rel_Volume': 8.0, 'Price': 5.0, 'Company': 'Falling'},  # not a gainer
            {'Ticker': 'FLAT', 'Change': 0.005, 'Rel_Volume': 6.0, 'Price': 5.0, 'Company': 'Barely'},   # below min_change
        ])
        out = movers_frame(uni, top=10, min_change=0.02)
        self.assertEqual(list(out['Ticker']), ['BBB', 'AAA'])   # biggest gainer first; DOWN and FLAT dropped
        self.assertEqual(list(out['Rank']), [1, 2])

    def test_movers_frame_relvol_floor_and_edges(self):
        from osa_sip.report_movers import movers_frame
        uni = pd.DataFrame([{'Ticker': f'T{i}', 'Change': i / 100, 'Rel_Volume': float(i)} for i in range(3, 11)])
        self.assertEqual(len(movers_frame(uni, top=3, min_change=0.02)), 3)                    # capped at top
        # an optional relative-volume floor keeps only gainers that are also trading
        self.assertEqual(set(movers_frame(uni, top=10, min_change=0.02, min_rel_volume=7)['Ticker']),
                         {'T7', 'T8', 'T9', 'T10'})
        self.assertTrue(movers_frame(pd.DataFrame(), 10).empty)                                # empty universe
        self.assertTrue(movers_frame(pd.DataFrame([{'Ticker': 'X'}]), 10).empty)              # no Change column

    def test_render_movers_html(self):
        from osa_sip.report_movers import movers_frame, render_movers
        uni = pd.DataFrame([{'Ticker': 'BBB', 'Change': 0.30, 'Rel_Volume': 9.0, 'Price': 4.0, 'Company': 'Big Co'}])
        html = render_movers(movers_frame(uni, top=10, min_change=0.02), 'pre', '2026-10-22 08:00:00')
        self.assertIn('Pre-market gainers', html)
        self.assertIn('>BBB<', html)
        self.assertIn('osa-sip-movers-pre', html)
        empty = render_movers(movers_frame(pd.DataFrame(), 10), 'post', '2026-10-22 18:00:00')
        self.assertIn('After-hours gainers', empty)
        self.assertIn('No gainers', empty)
        self.assertNotIn('osa-sip-run', html)                   # no run time, no stamp

    def test_render_movers_run_stamp(self):
        """The fragment starts with the run stamp the website's status line reads; a naive time is ET."""
        from osa_sip.report_movers import render_movers
        html = render_movers(pd.DataFrame(), 'pre', '2026-10-23 08:35:00', datetime.datetime(2026, 10, 23, 8, 35))
        # 2026-10-23 08:35 EDT = 12:35 UTC
        epoch = int(datetime.datetime(2026, 10, 23, 12, 35, tzinfo=datetime.timezone.utc).timestamp())
        self.assertTrue(html.startswith(f'<!-- osa-sip-run phase=pre epoch={epoch} -->\n'))
        aware = datetime.datetime(2026, 10, 23, 12, 35, tzinfo=datetime.timezone.utc)
        self.assertIn(f'epoch={epoch} ', render_movers(pd.DataFrame(), 'pre', 'x', aware))

    def test_build_fetches_bars_for_low_scored_movers(self):
        """A mover ranks low on First_Score (computed before the bars, so it cannot see the pre-market
        move), yet it still gets its intraday bars so it can earn a place in the scored top list."""
        from osa_sip import quotes
        requested, orig = [], quotes.resolve_bars

        def fake_resolve(ticker, provider, paths, settings, now):
            requested.append(ticker)
            return pd.DataFrame(), 'test', False

        quotes.resolve_bars = fake_resolve
        try:
            base = dict(Close=5.0, Runup_P70=0.2, Dip_P40=0.05, Dip_P75=0.1, Dip_P90=0.15, ATR_14=0.2)
            rows = [{'Ticker': f'HI{i:02d}', 'Company': f'Co {i}', 'Side': 'Long', 'Setup_Score': 40,
                     'RVOL': 4.0, 'Tagged_News_Count': 1, **base} for i in range(25)]
            rows.append({'Ticker': 'GAPPER', 'Company': 'Gap Co', 'Side': 'Long', 'Setup_Score': 0,
                         'RVOL': 12.0, 'Source': 'Finviz movers', **base})
            settings = Settings(tech_gate=False, intraday=True, intraday_timing=False, charts=False,
                                daytrade_candidates=25, daytrade_mover_bars=10)
            now = datetime.datetime(2026, 10, 22, 8, 0)
            daytrade.build(rows, None, settings, now, logging.getLogger('test'), None)
            self.assertNotIn('GAPPER', requested[:25])     # it is past the 25 top-First_Score candidates
            self.assertIn('GAPPER', requested)             # but the movers path still fetches its bars
        finally:
            quotes.resolve_bars = orig


    def _build_with_gainer(self, now, hi_premarket=None, **extra):
        """daytrade.build on 12 busy names plus one low scored pre-market gainer (no bars, so only the
        gainers screen change is known). Returns (kept tickers, tickers that got bars)."""
        from osa_sip import quotes
        requested, orig = [], quotes.resolve_bars

        def fake_resolve(ticker, provider, paths, settings, now):
            requested.append(ticker)
            return pd.DataFrame(), 'test', False

        quotes.resolve_bars = fake_resolve
        try:
            base = dict(Close=5.0, Runup_P70=0.2, Dip_P40=0.05, Dip_P75=0.1, Dip_P90=0.15, ATR_14=0.2)
            rows = [{'Ticker': f'HI{i:02d}', 'Company': f'Co {i}', 'Side': 'Long', 'Setup_Score': 40,
                     'RVOL': 4.0, 'Tagged_News_Count': 1, **base} for i in range(30)]
            if hi_premarket is not None:   # yesterday's busy names ticking up before the open
                for r in rows:
                    r['PM_Change'] = hi_premarket
            rows.append({'Ticker': 'GAPR', 'Company': 'Gap Co', 'Side': 'Long', 'Setup_Score': 0, 'RVOL': 0.1,
                         'Source': 'Finviz gainers', 'Gainer_Change': 0.28, **base})
            settings = Settings(tech_gate=False, intraday=True, intraday_timing=False, charts=False, daytrade_candidates=25,
                                daytrade_mover_bars=10, **extra)
            keep, _, _ = daytrade.build(rows, None, settings, now, logging.getLogger('test'), None)
            return [r['Ticker'] for r in keep], requested
        finally:
            quotes.resolve_bars = orig

    def test_premarket_gainer_holds_a_spot(self):
        """Before the open a big gainer scores below yesterday's busy names, yet it gets its bars and a
        held spot on the list (which keeps its size and stays ordered by score)."""
        kept, requested = self._build_with_gainer(datetime.datetime(2026, 10, 23, 5, 0))
        self.assertIn('GAPR', requested)
        self.assertIn('GAPR', kept)
        self.assertEqual(len(kept), 10)
        self.assertEqual(kept[-1], 'GAPR')     # lowest score, so last - but on the list

    def test_small_premarket_moves_do_not_fill_the_gainer_slots(self):
        """Busy names up 3% before the open are gainers too, but the held spots go to the BIGGEST
        session gainers, so the +28% runner is still on the list."""
        kept, _ = self._build_with_gainer(datetime.datetime(2026, 10, 23, 7, 0), hi_premarket=0.03)
        self.assertIn('GAPR', kept)
        self.assertEqual(len(kept), 10)

    def test_gainer_slots_only_in_extended_hours_and_can_be_off(self):
        kept, requested = self._build_with_gainer(datetime.datetime(2026, 10, 23, 11, 0))
        self.assertIn('GAPR', requested)       # still measured during regular hours
        self.assertNotIn('GAPR', kept)         # but no held spot: it has to score its way in
        kept, _ = self._build_with_gainer(datetime.datetime(2026, 10, 23, 5, 0), daytrade_gainer_slots=0)
        self.assertNotIn('GAPR', kept)
        kept, _ = self._build_with_gainer(datetime.datetime(2026, 10, 22, 17, 0))
        self.assertIn('GAPR', kept)            # after hours too

    def test_after_hours_slots_need_an_after_hours_move(self):
        """Right at 4 PM (or for a stock that has not traded after hours yet) the gainers screen's
        change can still be the regular-session day move: a day winner whose bars show no after-hours
        trade must not hold an after-hours spot, while a real post-close runner does."""
        def bars(now, ah=None):
            idx = pd.date_range('2026-10-23 04:00', now, freq='5min', tz='America/New_York')[:-1]
            close = np.where((idx.hour * 60 + idx.minute) >= 960, 10.0 * (1 + (ah or 0)), 10.0)
            return pd.DataFrame({'Close': close, 'Volume': 1000.0}, index=idx)
        settings = Settings(tech_gate=False, daytrade_top=3, daytrade_gainer_slots=2)
        log = logging.getLogger('test')
        for now, ah, held in ((datetime.datetime(2026, 10, 23, 16, 0), None, False),
                              (datetime.datetime(2026, 10, 23, 16, 5), 0.12, True)):
            b = bars(pd.Timestamp(now), ah)
            winner = {'Ticker': 'DAYW', 'Buy_Start': 9.5, 'Day_Trade_Score': 10.0, 'Sessions': ['Market hours'],
                      'Gainer_Change': 0.30, '_bars': b, **daytrade.extended_hours(b, now)}
            keep = [{'Ticker': f'K{i}', 'Buy_Start': 1.0, 'Day_Trade_Score': 50.0 - i, 'Sessions': []}
                    for i in range(3)]
            out = daytrade.hold_gainer_slots(list(keep), keep + [winner], now, settings, log)
            self.assertEqual('DAYW' in [r['Ticker'] for r in out], held, now)
            if held:
                self.assertEqual(winner['Sessions'][0], 'After hours')
        # no bars at all: the screen's change is all there is, so it still counts
        self.assertAlmostEqual(daytrade.session_move({'Gainer_Change': 0.3}, 'post'), 0.3)

    def test_run_analyzes_gainers_outside_the_universe(self):
        """The gainers screen runs before the analysis, so a pre-market runner that is not in the
        universe is analyzed, tagged with its change and reaches the day trade list."""
        from osa_sip import pipeline
        orig = pipeline.finviz_gainers
        pipeline.finviz_gainers = lambda settings, paths, now: pd.DataFrame(
            [{'Ticker': 'GAPR', 'Price': 12.0, 'Change': 0.28, 'Company': 'Gap Co', 'Source': 'Finviz gainers'}])
        tmp = tempfile.TemporaryDirectory()
        try:
            paths = Paths(Path(tmp.name))
            provider = FakeProvider()
            settings = Settings(tech_gate=False, source='none', request_delay=0, charts=False, intraday_timing=False,
                                daytrade_min_score=0)
            pipeline.run(['QUIET'], settings, paths, provider, now=datetime.datetime(2026, 10, 23, 5, 0))
            cand = pd.read_csv(paths.reports / 'sip_candidates.csv')
            self.assertIn('GAPR', set(cand['Ticker']))
            self.assertAlmostEqual(cand.set_index('Ticker').loc['GAPR', 'Gainer_Change'], 0.28)
            self.assertIn('GAPR', [c[0] for c in provider.intraday_calls])
            self.assertIn('GAPR', set(pd.read_csv(paths.reports / 'sip_daytrade_top10.csv')['Ticker']))
            self.assertIn('GAPR', (paths.reports / 'sip_movers_pre.inc.html').read_text())
            self.assertIn('<!-- osa-sip-run phase=pre epoch=', (paths.reports / 'sip_movers_pre.inc.html').read_text())
        finally:
            pipeline.finviz_gainers = orig
            tmp.cleanup()


    def test_after_hours_list_never_shows_the_days_move(self):
        """After 4 PM the after-hours gainers list comes from the after-hours pass only: with nothing up
        after the close it is empty, not the universe ranked by the day's change."""
        from osa_sip import pipeline
        orig = pipeline.afterhours_gainers
        pipeline.afterhours_gainers = lambda settings, paths, now: pd.DataFrame()
        tmp = tempfile.TemporaryDirectory()
        try:
            paths = Paths(Path(tmp.name))
            settings = Settings(tech_gate=False, source='none', request_delay=0, charts=False, intraday_timing=False)
            pipeline.run(['RUN', 'QUIET'], settings, paths, FakeProvider(), now=datetime.datetime(2026, 10, 23, 17, 0))
            html = (paths.reports / 'sip_movers_post.inc.html').read_text()
            self.assertIn('No gainers on the last run', html)
            self.assertFalse((paths.reports / 'sip_movers_post.csv').exists())
        finally:
            pipeline.afterhours_gainers = orig
            tmp.cleanup()

class DaytradeChartTests(unittest.TestCase):
    def test_charts_render(self):
        import pathlib
        from osa_sip import charts
        close = np.concatenate([np.linspace(100, 110, 40), np.linspace(110, 104, 38)])
        idx = pd.date_range('2026-10-16 09:30', periods=len(close), freq='5min', tz='America/New_York')
        session = pd.DataFrame({'Open': close, 'High': close + 0.2, 'Low': close - 0.2, 'Close': close,
                                'Volume': np.full(len(close), 1000.0)}, index=idx)
        row = {'Ticker': 'TEST', 'Buy_Start': 100.0, 'Add_Price': 98.0, 'Stop_Exit': 96.0,
               'Sell_Target_1': 104.0, 'Sell_Target_4': 112.0, 'Chase_Line': 102.0,
               'Entry_State': 'Chasing', 'Intraday_Trend': 'Bullish', 'Peak_Broken': True,
               'Entry_Window_Min': (585, 620), 'Peak_Window_Min': (690, 780),
               'Bounce_Window_Min': (float('nan'), float('nan')), 'DT_Rank': 1}
        d = pathlib.Path(tempfile.mkdtemp())
        p = charts.daytrade_chart(row, session, d / 'TEST_intraday.png')
        self.assertTrue(p and p.exists() and p.stat().st_size > 0)
        s = charts.summary_timeline([row], d / 'summary.png', datetime.datetime(2026, 10, 16, 12, 0))
        self.assertTrue(s and s.exists() and s.stat().st_size > 0)


    def test_summary_marks_todays_premarket(self):
        """The 4:00-9:30 part of the summary shows today's pre-market trading and its move."""
        from osa_sip import charts
        idx = pd.date_range('2026-10-22 15:00', '2026-10-22 19:55', freq='5min', tz='America/New_York').append(
            pd.date_range('2026-10-23 04:00', '2026-10-23 08:00', freq='5min', tz='America/New_York'))
        bars = pd.DataFrame({'Close': 5.0}, index=idx)
        spans = charts._extended_spans({'_bars': bars, 'PM_Change': 0.157}, datetime.datetime(2026, 10, 23, 7, 45))
        self.assertEqual(spans, [(240, 470, 0.157, 'pre')])    # 4:00 to the 7:45 bar's end, not yesterday's
        self.assertEqual(charts._extended_spans({'_bars': None}, datetime.datetime(2026, 10, 23, 7, 45)), [])

    def test_summary_premarket_move_on_later_runs(self):
        """After 9:30 PM_Change is no longer set, so the morning's pre-market span measures its move
        from yesterday's close (a gap down is red, not green with no label); after hours measures
        from today's close."""
        from osa_sip import charts
        idx = pd.date_range('2026-10-22 09:30', '2026-10-23 19:55', freq='5min', tz='America/New_York')
        m = idx.hour * 60 + idx.minute
        today = idx.normalize() == pd.Timestamp('2026-10-23', tz='America/New_York')
        close = np.where(~today, 10.0, np.where(m < 570, 9.0, np.where(m < 960, 9.5, 10.45)))
        bars = pd.DataFrame({'Close': close}, index=idx)
        for now, want in ((datetime.datetime(2026, 10, 23, 10, 0), [(240, 570, -0.10, 'pre')]),
                          (datetime.datetime(2026, 10, 23, 15, 59), [(240, 570, -0.10, 'pre')]),
                          (datetime.datetime(2026, 10, 23, 16, 5), [(240, 570, -0.10, 'pre'), (960, 970, 0.10, 'after')]),
                          (datetime.datetime(2026, 10, 23, 19, 55), [(240, 570, -0.10, 'pre'), (960, 1200, 0.10, 'after')])):
            spans = charts._extended_spans({'_bars': bars}, now)
            self.assertEqual([s[:2] + (s[3],) for s in spans], [w[:2] + (w[3],) for w in want], now)
            for s, w in zip(spans, want):
                self.assertAlmostEqual(s[2], w[2], msg=str(now))

    def test_summary_buy_sell_labels_never_merge(self):
        """Close buy / sell windows keep two coloured labels, fanned apart (buy left of sell), and a
        label next to the 'now' line is moved off it without crossing the other one."""
        from osa_sip import charts
        bx, sx = charts._label_xs(600.0, 620.0, None)
        self.assertAlmostEqual(sx - bx, charts.LABEL_MIN_SEP)
        self.assertAlmostEqual((bx + sx) / 2, 610.0)
        self.assertEqual(charts._label_xs(600.0, 700.0, None), (600.0, 700.0))
        self.assertEqual(charts._label_xs(600.0, None, None), (600.0, None))
        for buy, sell, now in ((600.0, 620.0, 612.0), (585.0, 690.0, 680.0), (700.0, 760.0, 730.0)):
            bx, sx = charts._label_xs(buy, sell, now)
            self.assertGreaterEqual(sx - bx, charts.LABEL_MIN_SEP - 1e-9, (buy, sell, now))
            for x in (bx, sx):
                self.assertGreaterEqual(abs(x - now), charts.NOW_CLEAR - 1e-9, (buy, sell, now))
            self.assertGreaterEqual(bx, charts.OPEN_MIN - 15, (buy, sell, now))

    def test_summary_buy_sell_points_stay_in_regular_session(self):
        """Buy / sell windows are drawn and pointed at only inside 9:30-16:00."""
        from osa_sip import charts
        self.assertEqual(charts._session_window((560.0, 600.0)), (570.0, 600.0))
        self.assertEqual(charts._session_window((950.0, 990.0)), (950.0, 960.0))
        self.assertIsNone(charts._session_window((970.0, 990.0)))
        self.assertIsNone(charts._session_window((float('nan'), float('nan'))))
        self.assertIsNone(charts._session_window(None))

class SessionListTests(unittest.TestCase):
    """Pre-market / after-hours timing, the session lists and the per-session charts."""
    NOW = datetime.datetime(2026, 10, 23, 7, 45)          # a Friday, pre-market

    @staticmethod
    def premarket_bars(days=5, today=True):
        """5 minute bars 4:00-20:00 for `days` weekdays before Oct 23 (and Oct 23 up to 7:45): each
        pre-market opens at 10, dips to 9.5 at 6:00 and rises to 10.45 at 8:00, then flat."""
        frames = []
        dates = pd.bdate_range(end='2026-10-22', periods=days).tolist() + ([pd.Timestamp('2026-10-23')] if today else [])
        for d in dates:
            idx = pd.date_range(d + pd.Timedelta(hours=4), d + pd.Timedelta(hours=19, minutes=55), freq='5min',
                                tz='America/New_York')
            m = idx.hour * 60 + idx.minute
            close = np.where(m < 360, 10 - 0.5 * (m - 240) / 120, np.where(m < 480, 9.5 + 0.95 * (m - 360) / 120, 10.45))
            frames.append(pd.DataFrame({'Open': close, 'High': close + 0.01, 'Low': close - 0.01, 'Close': close,
                                        'Volume': 1000.0}, index=idx))
        bars = pd.concat(frames)
        return bars[bars.index <= pd.Timestamp('2026-10-23 07:45', tz='America/New_York')]

    def test_extended_profile_learns_the_session_low_and_high(self):
        from osa_sip import intraday
        out = intraday.extended_profile(self.premarket_bars(), self.NOW, 'pre')
        self.assertEqual(out['PM_Timing_Days'], 5)                   # today is never learned from
        a, b = out['PM_Buy_Window_Min']
        self.assertTrue(355 <= a <= b <= 365, (a, b))                # the 6:00 low
        a, b = out['PM_Sell_Window_Min']
        self.assertTrue(475 <= a <= b <= 570, (a, b))                # the high after it
        self.assertAlmostEqual(out['PM_Dip_Pct'], 0.051, places=2)
        self.assertAlmostEqual(out['PM_Swing_Pct'], 0.102, places=2)
        self.assertEqual(intraday.extended_profile(self.premarket_bars(days=2), self.NOW, 'pre')['PM_Timing_Days'], 0)
        post = intraday.extended_profile(self.premarket_bars(), datetime.datetime(2026, 10, 23, 17, 0), 'post')
        self.assertEqual(post['AH_Timing_Days'], 5)
        # a session row's buy / sell are its own session's windows
        bs = intraday.buy_sell_windows({'Session_Phase': 'pre', **out})
        self.assertEqual(bs['Buy_Window_Min'], out['PM_Buy_Window_Min'])
        self.assertTrue(bs['Buy_Window'].startswith('6:'))

    def test_session_list_ranks_and_levels_by_the_session(self):
        from osa_sip import daytrade
        settings = Settings(tech_gate=False, session_min_score=0)
        bars = self.premarket_bars()
        base = {'Close': 10.0, 'Runup_P50': 0.08, 'Dip_P40': 0.03, 'ATR_14': 0.5, 'Day_Trade_Score': 60.0,
                'Sessions': ['Market hours'], 'Warnings': [], '_bars': bars}
        pool = [dict(base, Ticker='RUN', PM_Last=10.4, PM_Change=0.12),
                dict(base, Ticker='BIG', PM_Last=10.1, PM_Change=0.01, Day_Trade_Score=80.0),
                dict(base, Ticker='NONE', PM_Last=float('nan'), PM_Change=float('nan'))]
        out = daytrade.session_list(pool, 'pre', settings, self.NOW, logging.getLogger('test'))
        self.assertEqual([r['Ticker'] for r in out], ['RUN', 'BIG'])   # the session move ranks; no pre trade, no row
        run = out[0]
        self.assertEqual((run['Session_Phase'], run['Session_Day'], run['DT_Rank']), ('pre', '2026-10-23', 1))
        self.assertEqual(run['Day_Score'], 60.0)
        self.assertEqual(run['Day_Trade_Score'], run['Session_Score'])
        self.assertEqual(run['Session_Levels'], 'learned')
        self.assertAlmostEqual(run['Buy_Start'], round(10.4 * (1 - run['PM_Dip_Pct']), 2))
        self.assertLess(run['Stop_Exit'], run['Add_Price'])
        self.assertLess(run['Add_Price'], run['Buy_Start'])
        self.assertLess(run['Buy_Start'], run['Sell_Target_1'])
        self.assertTrue(any('limit order' in r for r in run['Exit_Rules']))
        self.assertNotIn('Session_Phase', pool[0])                  # the blended rows are not changed
        frame = daytrade.to_frame(out)
        self.assertIn('PM_Buy_Window', frame.columns)

    def _gainer_pool(self):
        """Three busy names (day score 100, +1% before the open) and two pre-market runners whose session score is
        under the floor (AEHL-like +93%, a smaller +40%)."""
        bars = self.premarket_bars()
        base = {'Close': 10.0, 'Runup_P50': 0.08, 'Dip_P40': 0.03, 'ATR_14': 0.5, 'Sessions': ['Market hours'],
                'Warnings': [], '_bars': bars}
        pool = [dict(base, Ticker=f'BIG{i}', PM_Last=10.1, PM_Change=0.01, Day_Trade_Score=100.0 - i) for i in range(3)]
        pool[0]['Gainer_Slot'] = True           # held on the day list: not a spot on this list by itself
        pool += [dict(base, Ticker='RUNA', PM_Last=19.3, PM_Change=0.93, Day_Trade_Score=10.0, Gainer_Change=0.9),
                 dict(base, Ticker='RUNB', PM_Last=14.0, PM_Change=0.40, Day_Trade_Score=8.0, Gainer_Change=0.4)]
        return pool

    def _gainer_session(self, pool, **kw):
        from osa_sip import daytrade
        settings = Settings(**{'tech_gate': False, 'session_min_score': 49.0, 'daytrade_top': 3, **kw})
        return daytrade.session_list(pool, 'pre', settings, self.NOW, logging.getLogger('test'))

    def test_session_list_holds_spots_for_the_biggest_session_gainers(self):
        """11/05: AEHL (+93%) and LABT (+100%) were on the day list's gainer spots but never on the Pre-market tab,
        which ranked by session score only. The session list now holds session_gainer_slots spots (default:
        daytrade_gainer_slots) for the biggest session gainers by session move, whatever their session score."""
        pool = self._gainer_pool()
        out = self._gainer_session(pool)
        self.assertEqual([r['Ticker'] for r in out], ['BIG0', 'RUNA', 'RUNB'])     # ordered by session score
        self.assertEqual([r['Ticker'] for r in out if r.get('Gainer_Slot')], ['RUNA', 'RUNB'])
        self.assertLess(out[1]['Session_Score'], 49.0)
        self.assertEqual(out[1]['Sessions'][0], 'Pre-market')
        self.assertNotIn('Gainer_Slot', pool[3])                    # the blended rows are not changed
        # one spot: the biggest gainer by session move
        out = self._gainer_session(self._gainer_pool(), session_gainer_slots=1)
        self.assertEqual([r['Ticker'] for r in out], ['BIG0', 'BIG1', 'RUNA'])
        # off: the session score alone, as before (the day list's Gainer_Slot does not carry over)
        out = self._gainer_session(self._gainer_pool(), session_gainer_slots=0)
        self.assertEqual([r['Ticker'] for r in out], ['BIG0', 'BIG1', 'BIG2'])
        self.assertFalse(any(r.get('Gainer_Slot') for r in out))
        # -1 follows daytrade_gainer_slots
        out = self._gainer_session(self._gainer_pool(), daytrade_gainer_slots=0)
        self.assertEqual([r['Ticker'] for r in out], ['BIG0', 'BIG1', 'BIG2'])
        from osa_sip import daytrade
        self.assertEqual(daytrade.session_gainer_slots(Settings()), Settings().daytrade_gainer_slots)
        self.assertEqual(daytrade.session_gainer_slots(Settings(session_gainer_slots=2)), 2)

    def test_session_gainer_spots_keep_the_list_rules(self):
        """A session gainer spot has the day list's eligibility: fresh down news, a technical gate refusal, a price
        under the floor, a move under session_gainer_min_move or no gainers screen row never take one."""
        from unittest import mock
        from osa_sip import techcheck
        pool = self._gainer_pool()
        pool[3]['News_Hot_Rating'] = 'down_lot'                     # RUNA: dumped / down_lot news
        out = self._gainer_session(pool)
        self.assertEqual([r['Ticker'] for r in out], ['BIG0', 'BIG1', 'RUNB'])
        pool = self._gainer_pool()
        real = techcheck.evaluate

        def refuse_runb(r, phase, settings, now):
            res = real(r, phase, settings, now)
            if r['Ticker'] == 'RUNB':
                res.update(Tech_Pass=False, Tech_Refusal='test refusal')
            return res
        with mock.patch.object(techcheck, 'evaluate', refuse_runb):
            out = self._gainer_session(pool, tech_gate=True)
        self.assertNotIn('RUNB', [r['Ticker'] for r in out])
        pool = self._gainer_pool()
        pool[4]['PM_Last'] = 0.5                                    # under min_price: not on the session list at all
        pool[3]['PM_Change'] = 0.15                                 # under session_gainer_min_move (20%): no spot
        out = self._gainer_session(pool)
        self.assertEqual([r['Ticker'] for r in out], ['BIG0', 'BIG1', 'BIG2'])
        self.assertEqual([r['Ticker'] for r in self._gainer_session(self._gainer_pool(), session_gainer_min_move=0.5)],
                         ['BIG0', 'BIG1', 'RUNA'])
        pool = self._gainer_pool()
        del pool[3]['Gainer_Change']                                # not from a gainers screen (no liquidity floor)
        self.assertEqual([r['Ticker'] for r in self._gainer_session(pool)], ['BIG0', 'BIG1', 'RUNB'])

    def test_after_hours_session_list_holds_gainer_spots(self):
        from osa_sip import daytrade
        now = datetime.datetime(2026, 10, 22, 17, 0)
        idx = pd.date_range('2026-10-16 04:00', '2026-10-22 16:55', freq='5min', tz='America/New_York')
        bars = pd.DataFrame({'Open': 10.0, 'High': 10.01, 'Low': 9.99, 'Close': 10.0, 'Volume': 1000.0}, index=idx)
        base = {'Close': 10.0, 'Runup_P50': 0.08, 'Dip_P40': 0.03, 'ATR_14': 0.5, 'Sessions': ['Market hours'],
                'Warnings': [], '_bars': bars}
        pool = [dict(base, Ticker=f'BIG{i}', AH_Last=10.1, AH_Change=0.01, Day_Trade_Score=100.0 - i) for i in range(3)]
        pool.append(dict(base, Ticker='POST', AH_Last=13.0, AH_Change=0.30, Day_Trade_Score=5.0, Gainer_Change=0.3))
        settings = Settings(tech_gate=False, session_min_score=49.0, daytrade_top=3)
        out = daytrade.session_list(pool, 'post', settings, now, logging.getLogger('test'))
        self.assertIn('POST', [r['Ticker'] for r in out])
        self.assertEqual(next(r for r in out if r['Ticker'] == 'POST')['Sessions'][0], 'After hours')

    def test_session_levels_fall_back_to_the_daily_profile(self):
        from osa_sip import daytrade
        lv = daytrade.session_levels({'AH_Last': 20.0, 'Runup_P50': 0.10, 'Dip_P40': 0.04}, 'post')
        self.assertEqual(lv['Session_Levels'], 'daily')
        self.assertAlmostEqual(lv['Buy_Start'], 19.6)              # half the daily 4% dip
        self.assertAlmostEqual(lv['Sell_Target_2'], round(19.6 * 1.05, 2))
        self.assertEqual(daytrade.session_levels({'AH_Last': float('nan')}, 'post'), {})

    def test_session_charts_render(self):
        import pathlib
        from osa_sip import charts, intraday
        d = pathlib.Path(tempfile.mkdtemp())
        prof = intraday.extended_profile(self.premarket_bars(), self.NOW, 'pre')
        rows = [{'Ticker': f'T{i}', 'DT_Rank': i, 'Session_Phase': 'pre', 'Buy_Start': 9.9, 'Sell_Target_1': 10.4,
                 'PM_Change': 0.05 * i, 'Entry_State': 'Wait', 'Session_Day': '2026-10-23', **prof} for i in range(1, 4)]
        rows.append({'Ticker': 'BARE', 'DT_Rank': 4, 'Session_Phase': 'pre'})
        for phase, now in (('pre', self.NOW), ('regular', datetime.datetime(2026, 10, 23, 12, 0)),
                           ('post', datetime.datetime(2026, 10, 23, 17, 0))):
            p = charts.session_timeline(rows, d / f'summary_{phase}.png', now, phase)
            self.assertTrue(p and p.exists() and p.stat().st_size > 0, phase)
        self.assertIsNone(charts.session_timeline([], d / 'none.png', self.NOW, 'pre'))
        # a window is clipped to its own session
        self.assertEqual(charts._session_window((230.0, 300.0), 240, 570), (240.0, 300.0))

    def test_session_list_files(self):
        """Each session writes its own CSV, website fragment (with the run stamp) and zoomed chart; the
        validation never mistakes a session list's archive for the blended list's."""
        from osa_sip import daytrade, pipeline, validate
        data = Path(tempfile.mkdtemp())
        paths = Paths(data)
        paths.create()
        settings = Settings(tech_gate=False, session_min_score=0)
        base = {'Close': 10.0, 'Runup_P50': 0.08, 'Dip_P40': 0.03, 'ATR_14': 0.5, 'Day_Trade_Score': 60.0,
                'Sessions': [], 'Warnings': [], '_bars': self.premarket_bars()}
        rows = daytrade.session_list([dict(base, Ticker='RUN', PM_Last=10.4, PM_Change=0.12)], 'pre', settings,
                                     self.NOW, logging.getLogger('test'))
        pipeline.write_session_list(paths, 'pre', rows, self.NOW, settings, '20261023_074500', '2026-10-23 07:45')
        dt = pd.read_csv(paths.reports / 'sip_daytrade_top10_pre.csv')
        self.assertEqual((list(dt['Ticker']), dt['Session_Phase'][0], dt['Session_Day'][0]), (['RUN'], 'pre', '2026-10-23'))
        page = (paths.reports / 'sip_daytrade_pre.inc.html').read_text()
        self.assertTrue(page.startswith('<!-- osa-sip-run phase=pre epoch='))
        self.assertIn('Pre-market top 1 for Fri Oct 23', page)
        self.assertIn('charts/sip_daytrade_summary_pre.png', page)
        self.assertTrue((paths.charts / 'sip_daytrade_summary_pre.png').exists())
        self.assertTrue((paths.charts / 'RUN_intraday_pre.png').exists())
        self.assertIsNone(validate.find_list_for_day(paths, datetime.date(2026, 10, 23)))
        # an empty session still writes its files, so yesterday's list is never traded
        pipeline.write_session_list(paths, 'post', [], self.NOW, settings, '20261023_160500', '2026-10-23 16:05')
        self.assertTrue(pd.read_csv(paths.reports / 'sip_daytrade_top10_post.csv').empty)


class QuotesTests(unittest.TestCase):
    NOW = datetime.datetime(2026, 10, 16, 12, 0)

    def setUp(self):
        import pathlib
        self.paths = Paths(pathlib.Path(tempfile.mkdtemp()))
        self.paths.create()

    def _write_top10(self, rows):
        pd.DataFrame(rows).to_csv(self.paths.reports / 'sip_daytrade_top10.csv', index=False)

    def _write_ticks(self, ticker, times_prices_vols):
        import pathlib
        rows = [{'Time': pd.Timestamp(f'2026-10-16 {t}', tz='America/New_York').isoformat(),
                 'Ticker': ticker, 'Price': p, 'Volume': v} for t, p, v in times_prices_vols]
        pd.DataFrame(rows, columns=quotes.TICK_COLUMNS).to_csv(
            quotes.store_file(self.paths, datetime.date(2026, 10, 16)), index=False)

    def test_read_top10_and_band(self):
        self._write_top10([{'Ticker': 'AAA', 'Reference_Price': 10.0},
                            {'Ticker': 'BBB', 'Reference_Price': 20.0}])
        top = quotes.read_top10(self.paths)
        self.assertEqual({t['Ticker'] for t in top}, {'AAA', 'BBB'})
        lo, hi = quotes.price_band(top, 0.25)
        self.assertLess(lo, 10.0)
        self.assertGreater(hi, 20.0)

    def test_finviz_bars_build_and_extrapolate(self):
        # 9:30,9:35,9:40 then a gap (no 9:45) then 9:50 -> the 9:45 bar is forward-filled (extrapolated)
        self._write_ticks('AAA', [('09:30', 10.0, 1000), ('09:35', 10.5, 1500), ('09:40', 10.2, 1800),
                                  ('09:50', 10.8, 2600)])
        bars, extrap = quotes.finviz_bars(self.paths, 'AAA', self.NOW, Settings(tech_gate=False), days=1, interval_min=5)
        self.assertFalse(bars.empty)
        self.assertTrue(extrap)                               # the 9:45 gap was filled
        self.assertEqual(list(bars.columns), ['Open', 'High', 'Low', 'Close', 'Volume'])
        self.assertAlmostEqual(float(bars['Close'].iloc[0]), 10.0)   # first 5-min bar = the 9:30 tick
        self.assertTrue((bars['Volume'] >= 0).all())

    def test_resolve_bars_auto_falls_back_to_finviz(self):
        self._write_ticks('AAA', [('09:30', 10.0, 1000), ('09:35', 10.5, 1500), ('09:40', 10.2, 1800)])

        class FailProvider:
            def history(self, *a, **k):
                raise RuntimeError('yahoo down')

        bars, source, extrap = quotes.resolve_bars('AAA', FailProvider(), self.paths, Settings(tech_gate=False, bars_source='auto'), self.NOW)
        self.assertTrue(source.startswith('finviz'))
        self.assertFalse(bars.empty)

    def test_resolve_bars_prefers_yahoo_when_available(self):
        class OkProvider:
            def history(self, *a, **k):
                idx = pd.date_range('2026-10-16 09:30', periods=3, freq='5min', tz='America/New_York')
                return pd.DataFrame({'Open': 1.0, 'High': 1.0, 'Low': 1.0, 'Close': 1.0, 'Volume': 1.0}, index=idx)

        bars, source, extrap = quotes.resolve_bars('AAA', OkProvider(), self.paths, Settings(tech_gate=False, bars_source='auto'), self.NOW)
        self.assertEqual(source, 'yahoo')
        self.assertFalse(extrap)


if __name__ == '__main__':
    os.environ.setdefault('TZ', 'America/New_York')
    unittest.main()


def _session(points, day='2026-10-16'):
    """A regular-hours 5 minute session from a list of (open, high, low, close) tuples."""
    idx = pd.date_range(f'{day} 09:30', periods=len(points), freq='5min', tz='America/New_York')
    return pd.DataFrame(points, columns=['Open', 'High', 'Low', 'Close'],
                        index=idx).assign(Volume=10000.0)


class ValidateProvider:
    def __init__(self, sessions):
        self.sessions = sessions
        self.intraday_calls = []

    def history_day(self, symbol, day, interval='5m'):
        self.intraday_calls.append((symbol, str(day)))
        from osa_sip.marketdata import DataError
        if symbol not in self.sessions:
            raise DataError('no bars')
        return self.sessions[symbol]


class ValidationTests(unittest.TestCase):
    DAY = datetime.date(2026, 10, 16)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.paths = Paths(self.data)
        self.paths.create()
        # a hand-built day trade list for the day: a winner, a stop-out, and a no-entry
        picks = pd.DataFrame([
            dict(DT_Rank=1, Session_Day=self.DAY.isoformat(), Ticker='WINR', Company='Winner', Day_Trade_Score=80,
                 Collapse_Risk='Low', Reference_Price=10.0, Buy_Start=9.95, Buy_Average_Down=9.80, Stop_Exit=9.60,
                 Sell_Target_1=10.20, Sell_Target_2=10.40, Sell_Target_3=10.60, Sell_Target_4=10.80,
                 Gain_To_Peak_Pct=0.085, Warnings='', Sessions='Market hours', Earnings_Timing='', RVOL=4.0),
            dict(DT_Rank=2, Session_Day=self.DAY.isoformat(), Ticker='STOP', Company='Stopper', Day_Trade_Score=60,
                 Collapse_Risk='High', Reference_Price=20.0, Buy_Start=19.9, Buy_Average_Down=19.7, Stop_Exit=19.4,
                 Sell_Target_1=20.3, Sell_Target_2=20.5, Sell_Target_3=20.7, Sell_Target_4=20.9,
                 Gain_To_Peak_Pct=0.05, Warnings='Overbought (RSI 90)', Sessions='Pre-market', Earnings_Timing='',
                 RVOL=3.0),
            dict(DT_Rank=3, Session_Day=self.DAY.isoformat(), Ticker='MISS', Company='Nodip', Day_Trade_Score=40,
                 Collapse_Risk='Moderate', Reference_Price=50.0, Buy_Start=49.5, Buy_Average_Down=49.0,
                 Stop_Exit=48.5, Sell_Target_1=50.5, Sell_Target_2=51.0, Sell_Target_3=51.5, Sell_Target_4=52.0,
                 Gain_To_Peak_Pct=0.05, Warnings='', Sessions='Market hours', Earnings_Timing='before open',
                 RVOL=2.0),
        ])
        picks.to_csv(self.paths.reports / 'sip_daytrade_top10.csv', index=False)
        self.provider = ValidateProvider({
            # dips to 9.90 (fills both legs), then rallies through every target
            'WINR': _session([(10.0, 10.0, 9.90, 9.95), (9.95, 10.1, 9.78, 9.85), (9.85, 10.9, 9.82, 10.85),
                              (10.85, 10.9, 10.7, 10.8)]),
            # dips to 19.85 (fills leg1), then falls through the stop
            'STOP': _session([(20.0, 20.0, 19.85, 19.9), (19.9, 19.95, 19.3, 19.35), (19.35, 19.4, 19.1, 19.2)]),
            # never dips to 49.5
            'MISS': _session([(50.1, 50.4, 50.0, 50.3), (50.3, 50.6, 50.1, 50.2)]),
        })

    def tearDown(self):
        self.tmp.cleanup()

    def test_validate_outcomes(self):
        from osa_sip.pipeline import run_validation
        result = run_validation(self.paths, self.provider, self.DAY, shares=1000)
        rows = {r['Ticker']: r for r in result.rows}
        self.assertEqual(rows['WINR']['Outcome'], 'Win')
        self.assertTrue(rows['WINR']['Net_Dollars'] > 0)
        self.assertEqual(rows['WINR']['Shares_Filled'], 1000)   # both legs filled
        self.assertEqual(rows['WINR']['Targets_Hit'], 4)
        self.assertEqual(rows['STOP']['Outcome'], 'Loss (stopped)')
        self.assertTrue(rows['STOP']['Stopped'])
        self.assertTrue(rows['STOP']['Net_Dollars'] < 0)
        self.assertEqual(rows['MISS']['Outcome'], 'No entry')
        self.assertFalse(rows['MISS']['Entered'])
        # CSV and learning database written
        csv = pd.read_csv(self.paths.validation / f'sip_validation_{self.DAY.isoformat()}.csv')
        self.assertEqual(sorted(csv['Ticker']), ['MISS', 'STOP', 'WINR'])
        learning = (self.paths.validation / 'learning.jsonl').read_text().strip().splitlines()
        self.assertEqual(len(learning), 3)
        rec = json.loads(learning[0])
        self.assertIn('features', rec)
        self.assertIn('outcome', rec)
        self.assertEqual(rec['shares'], 1000)
        page = (self.paths.validation / 'sip_validation_latest.html').read_text()
        self.assertIn('1,000 shares', page)

    def test_validate_again_replaces_the_days_records(self):
        from osa_sip.pipeline import run_validation
        db = self.paths.validation / 'learning.jsonl'
        db.parent.mkdir(parents=True, exist_ok=True)
        db.write_text(json.dumps({'session_day': '2000-01-03', 'ticker': 'OLD'}) + '\n')
        run_validation(self.paths, self.provider, self.DAY, shares=1000)
        run_validation(self.paths, self.provider, self.DAY, shares=1000)
        days = [json.loads(line)['session_day'] for line in db.read_text().splitlines()]
        self.assertEqual(days.count(self.DAY.isoformat()), 3)   # validated twice, counted once
        self.assertEqual(days.count('2000-01-03'), 1)           # other days kept

    def test_validate_cli_and_confidence(self):
        from osa_sip import cli
        rc = cli.main(['--no-tech-gate', '--data-dir', str(self.data), '--validate', self.DAY.isoformat(),
                       '--log-level', 'ERROR'], provider=self.provider)
        self.assertEqual(rc, cli.EXIT_OK)
        self.assertTrue((self.paths.validation / 'learning.jsonl').exists())
        model = json.loads((self.paths.validation / 'sip_confidence.json').read_text())
        self.assertEqual(model['overall']['taken'], 2)   # WINR and STOP entered; MISS did not
        self.assertEqual(model['overall']['wins'], 1)
        self.assertTrue(model['confidence']['provisional'])   # tiny sample
        page = (self.paths.validation / 'sip_confidence.html').read_text()
        self.assertIn('confidence', page.lower())
        self.assertIn('Patterns learned', page)

    def test_validate_missing_list(self):
        from osa_sip.pipeline import run_validation
        result = run_validation(self.paths, self.provider, datetime.date(2020, 1, 2), shares=1000)
        self.assertEqual(result.rows, [])

    def test_find_list_prefers_pre_open(self):
        """With several intraday runs for a day, validation uses the last pre-open list, not a
        later hindsight one."""
        from osa_sip.validate import find_list_for_day
        day = datetime.date(2026, 10, 16)
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            paths.create()
            for ticker, stamp in (('EVE', '20261015_163500'),    # prior evening, next-day picks
                                  ('OPEN', '20261016_090000'),   # 9:00 AM, the pre-open list
                                  ('MIDDAY', '20261016_130000')):  # 1:00 PM, made during the day
                pd.DataFrame([{'DT_Rank': 1, 'Ticker': ticker, 'Session_Day': day.isoformat()}]).to_csv(
                    paths.archive / f'sip_daytrade_top10_{stamp}.csv', index=False)
            got = find_list_for_day(paths, day)
            self.assertEqual(list(got['Ticker']), ['OPEN'])       # newest run at or before 9:30 AM

    def test_find_list_prior_evening_only(self):
        """A day whose only list was made the evening before (after-hours next-day picks) still
        validates off that list."""
        from osa_sip.validate import find_list_for_day
        day = datetime.date(2026, 10, 16)
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            paths.create()
            pd.DataFrame([{'DT_Rank': 1, 'Ticker': 'EVE', 'Session_Day': day.isoformat()}]).to_csv(
                paths.archive / 'sip_daytrade_top10_20261015_163500.csv', index=False)
            self.assertEqual(list(find_list_for_day(paths, day)['Ticker']), ['EVE'])

    def test_confidence_empty(self):
        from osa_sip import confidence
        model = confidence.build(self.paths.validation / 'learning.jsonl')
        self.assertEqual(model['confidence']['label'], 'No data')
        self.assertEqual(model['records'], 0)
