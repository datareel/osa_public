# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The shared 1-minute bar cache (osa_sip/bar_cache.py) and its use by the trader (bar_cache_mode).
python3 -m unittest tests.test_bar_cache
"""
import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip import bar_cache  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from test_broker import DAY  # noqa: E402
from test_plan_rules import at  # noqa: E402
from test_safety_exits import SafetyBase  # noqa: E402

ET = 'America/New_York'


def utc(day, hhmm) -> str:
    return pd.Timestamp(f"{day} {hhmm}", tz=ET).tz_convert('UTC').strftime('%Y-%m-%dT%H:%M:%SZ')


def minutes(day, start, n, price=10.0, step=0.01):
    t0 = pd.Timestamp(f"{day} {start}", tz=ET)
    out = []
    for i in range(n):
        p = price + i * step
        out.append({'t': (t0 + pd.Timedelta(minutes=i)).tz_convert('UTC').strftime('%Y-%m-%dT%H:%M:%SZ'),
                    'o': p, 'h': p + 0.02, 'l': p - 0.02, 'c': p + 0.01, 'v': 1000 + i, 'vw': p})
    return out


class CacheFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_put_merges_and_dedupes(self):
        a = minutes('2026-11-02', '10:00', 5)
        self.assertEqual(bar_cache.put(self.d, '2026-11-02', 'ino', a), 5)
        newer = dict(a[-1], c=99.0)                                     # a newer copy of the last minute
        self.assertEqual(bar_cache.put(self.d, '2026-11-02', 'INO', [newer] + minutes('2026-11-02', '10:05', 2)), 7)
        rows = bar_cache.read(self.d, '2026-11-02', 'INO')
        self.assertEqual([r['t'] for r in rows], sorted(r['t'] for r in rows))
        self.assertEqual(rows[4]['c'], 99.0)
        self.assertEqual(bar_cache.put(self.d, '2026-11-02', 'X', []), 0)

    def test_refresh_is_incremental_and_batched(self):
        calls = []

        def fetch(syms, start):
            calls.append((list(syms), start))
            return {s: minutes('2026-11-02', '10:20', 10) for s in syms}
        now = datetime.datetime(2026, 11, 2, 10, 30, 0)
        got = bar_cache.refresh(self.d, ['ino', 'NVA', 'FTFT'], now, fetch=fetch)
        self.assertEqual(len(calls), 1)                                  # one request for all three
        self.assertEqual(calls[0][0], ['FTFT', 'INO', 'NVA'])
        self.assertEqual(pd.Timestamp(calls[0][1]).strftime('%H:%M'), '04:00')     # none cached: from 04:00
        self.assertEqual(got['written'], 3)
        # 5 s later every last bar (10:29) opened under 70 s ago: no request at all
        got = bar_cache.refresh(self.d, ['INO', 'NVA', 'FTFT'], datetime.datetime(2026, 11, 2, 10, 30, 5), fetch=fetch)
        self.assertEqual((len(calls), got['asked']), (1, []))
        # later: one request from the oldest last bar, only for the due symbols
        bar_cache.put(self.d, '2026-11-02', 'NVA', minutes('2026-11-02', '10:30', 3))
        bar_cache.refresh(self.d, ['INO', 'NVA'], datetime.datetime(2026, 11, 2, 10, 33, 0), fetch=fetch)
        self.assertEqual(calls[-1][0], ['INO'])
        self.assertEqual(pd.Timestamp(calls[-1][1]).tz_convert(ET).strftime('%H:%M'), '10:29')

    def test_refresh_never_raises(self):
        def broken(syms, start):
            raise OSError('network down')
        got = bar_cache.refresh(self.d, ['INO'], datetime.datetime(2026, 11, 2, 10, 0), fetch=broken)
        self.assertEqual(got['written'], 0)

    def test_frame_shape_staleness_and_prune(self):
        bar_cache.put(self.d, '2026-11-02', 'INO', minutes('2026-11-02', '10:00', 30))
        f = bar_cache.frame(self.d, 'INO', datetime.datetime(2026, 11, 2, 10, 30, 30))
        self.assertEqual(list(f.columns), ['Open', 'High', 'Low', 'Close', 'Volume'])
        self.assertEqual((str(f.index.tz), f.index.name, len(f)), (ET, 'Datetime', 30))
        self.assertIsNone(bar_cache.frame(self.d, 'INO', datetime.datetime(2026, 11, 2, 10, 40)))   # stale
        self.assertIsNone(bar_cache.frame(self.d, 'NONE', datetime.datetime(2026, 11, 2, 10, 30)))
        for d in ('2026-10-28', '2026-10-29', '2026-10-30'):
            bar_cache.put(self.d, d, 'INO', minutes(d, '10:00', 2))
        self.assertEqual(bar_cache.prune(self.d, '2026-11-02'), ['2026-10-28'])

    def test_frame5_matches_the_providers_5_minute_bars(self):
        """The cache's minutes on the provider's grid equal the provider's own 5 minute frame of the same data
        (get_market_data to_frame + session_resample), the previous day included."""
        from get_market_data.alpaca.provider import session_resample, to_frame
        rows = minutes('2026-10-30', '15:50', 20) + minutes('2026-11-02', '09:20', 40)
        for d in ('2026-10-30', '2026-11-02'):
            bar_cache.put(self.d, d, 'INO', [r for r in rows if r['t'].startswith(d)])
        now = datetime.datetime(2026, 11, 2, 10, 0, 30)
        got = bar_cache.frame5(self.d, 'INO', now)
        want = session_resample(to_frame(rows, '5m', True), 5)
        pd.testing.assert_frame_equal(got, want)
        self.assertEqual(got.index[0].strftime('%H:%M'), '15:50')
        self.assertIn(pd.Timestamp('2026-11-02 09:25', tz=ET), got.index)        # pre-market on the clock hour
        self.assertIn(pd.Timestamp('2026-11-02 09:30', tz=ET), got.index)        # the session from 9:30
        only_today = tempfile.TemporaryDirectory()
        self.addCleanup(only_today.cleanup)
        bar_cache.put(only_today.name, '2026-11-02', 'INO', minutes('2026-11-02', '09:20', 40))
        self.assertIsNone(bar_cache.frame5(only_today.name, 'INO', now))         # no previous day: the provider


class TraderCacheTests(SafetyBase):
    def cache_run(self, mode, items=None):
        from osa_sip.broker import trader as tr
        trader = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0, pattern_mode='all',
                                 bar_cache_mode=mode)
        t = trader()
        bar_cache.put(t._cache_dir(), str(DAY), 'RUN', minutes(str(DAY), '09:30', 56, price=11.5))
        calls = []

        def fake(*a, **k):
            calls.append(k.get('bars'))
            return list(items or [])
        with mock.patch.object(tr.pattern_signal_mod, 'pattern_checks', side_effect=fake), \
                mock.patch.object(tr.bar_cache, 'refresh', return_value={'asked': [], 'written': 0}) as rf:
            t = trader()
            t.cycle()
        return t, calls, rf

    def decisions(self, t):
        return [(r['event'], r.get('ticker') or (r.get('intent') or {}).get('ticker'),
                 (r.get('intent') or {}).get('quantity'), (r.get('intent') or {}).get('limit_price'))
                for r in t.ledger.records if r['event'] in ('refused', 'placed', 'entry_mode', 'entry_levels')]

    def test_off_is_as_before(self):
        t_off, calls_off, rf = self.cache_run('off')
        rf.assert_not_called()
        trader = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0, pattern_mode='all')
        from osa_sip.broker import trader as tr
        with mock.patch.object(tr.pattern_signal_mod, 'pattern_checks', return_value=[]):
            t_def = trader()
            t_def.cycle()
        self.assertEqual(self.decisions(t_off), self.decisions(t_def))
        self.assertTrue(calls_off and all(len(b) < 56 for b in calls_off))         # the 5 minute bars

    def test_patterns_read_the_cached_minutes(self):
        t, calls, rf = self.cache_run('patterns')
        self.assertTrue(calls)
        b = calls[0]
        self.assertEqual(len(b), 56)                                                # the 56 cached minutes
        self.assertEqual((b.index[1] - b.index[0]).seconds, 60)

    def test_live_keeps_it_off(self):
        s = TradeSettings(bar_cache_mode='all')
        self.assertEqual(s.live_settings().bar_cache_mode, 'off')
        self.assertEqual(s.live_rules().bar_cache_mode, 'off')


class ScanWritesTheCacheTest(unittest.TestCase):
    def test_scan_puts_its_minute_bars(self):
        from test_alpaca_gainers import Keys, Opener, snap
        from osa_sip import alpaca_gainers as A
        from osa_sip.config import Paths, Settings
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        paths = Paths(Path(tmp.name))
        assets = [{'symbol': 'INLF', 'name': 'INLIF Ltd', 'exchange': 'NASDAQ', 'tradable': True}]
        bars = {'INLF': [{'t': utc('2026-11-02', '04:00'), 'o': 0.2, 'h': 0.21, 'l': 0.19, 'c': 0.2, 'v': 5e6, 'vw': 0.23}]}
        A.scan(Settings(alpaca_gainers=True), paths, datetime.datetime(2026, 11, 2, 5, 0), 'pre',
               opener=Opener(assets, {'INLF': snap(0.2385, 0.185)}, bars), secrets=Keys())
        self.assertEqual(len(bar_cache.read(tmp.name, '2026-11-02', 'INLF')), 1)
        tmp2 = tempfile.TemporaryDirectory()
        self.addCleanup(tmp2.cleanup)
        A.scan(Settings(alpaca_gainers=True, bar_cache=False), Paths(Path(tmp2.name)),
               datetime.datetime(2026, 11, 2, 5, 0), 'pre', opener=Opener(assets, {'INLF': snap(0.2385, 0.185)}, bars),
               secrets=Keys())
        self.assertEqual(bar_cache.read(tmp2.name, '2026-11-02', 'INLF'), [])


if __name__ == '__main__':
    unittest.main()


class TwoMinuteTests(unittest.TestCase):
    def test_2m_patterns_from_minutes_untested_verdict(self):
        """pattern_checks resamples '2m' from the 1 minute bars it is given (no fetch); the allowlist has no 2m rows."""
        import numpy as np
        import pandas as pd
        from osa_sip.patterns import signal
        idx = pd.date_range('2026-11-02 10:00', periods=40, freq='1min', tz='America/New_York')
        close = np.linspace(10, 11, 40)
        bars = pd.DataFrame({'Open': close - 0.02, 'High': close + 0.05, 'Low': close - 0.05, 'Close': close,
                             'Volume': 10000}, index=idx)
        items = signal.pattern_checks('X', '2026-11-02', bars=bars, tfs=('2m',))
        self.assertTrue(all(i['tf'] == '2m' for i in items))
        self.assertTrue(all(i['verdict'] in ('UNTESTED', 'NEUTRAL') for i in items))

    def test_trader_uses_1m_2m_5m_with_the_cache(self):
        from osa_sip.broker import trader as tr
        self.assertEqual(tr.CACHE_TFS, ('1m', '2m', '5m'))
