# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The SIP day trade ETF rule (osa_sip/etf_policy.py): the nightly speed ranking, the run's allowed list and filter,
the trader's second guard, the live params."""
import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osa_sip import etf_policy as E, model_params as M  # noqa: E402


def bars(n, o=10.0, rng=0.1, vol=5e6, start=datetime.date(2026, 9, 1)):
    out, c = [], o
    for i in range(n):
        d = start + datetime.timedelta(days=i)
        out.append({'d': d.isoformat(), 'o': c, 'h': c * (1 + rng), 'l': c * (1 - rng / 2), 'c': c, 'v': vol})
    return out


def params(**kw):
    p = M.load_sip({})
    p.update(kw)
    return p


class MetricsTest(unittest.TestCase):
    def test_numbers(self):
        m = E.metrics(bars(30, rng=0.1), 10, 20)
        self.assertEqual(m['sessions'], 10)
        self.assertAlmostEqual(m['range_pct'], 15.0)
        self.assertAlmostEqual(m['atr_pct'], 15.0)
        self.assertAlmostEqual(m['speed_ratio'], 1.0)
        self.assertAlmostEqual(m['dollar_volume'], 50e6)

    def test_speed_against_norm(self):
        b = bars(20, rng=0.05) + bars(10, rng=0.20, start=datetime.date(2026, 10, 1))
        m = E.metrics(b, 10, 20)
        self.assertGreater(m['speed_ratio'], 1.3)

    def test_too_few(self):
        self.assertEqual(E.metrics(bars(1), 10, 20)['sessions'], 0)


class RankTest(unittest.TestCase):
    def nums(self, spec):
        return {t: E.metrics(bars(30, rng=r, vol=v), 10, 20) for t, (r, v) in spec.items()}

    def test_floors_cap_and_pairs(self):
        p = params(etf_pool_3x=['SOXL', 'SOXS', 'LABU', 'LABD', 'NAIL', 'TMF'], etf_max=4,
                   etf_min_dollar_volume=20e6, etf_min_avg_volume=1e6)
        n = self.nums({'SOXL': (0.20, 9e6), 'SOXS': (0.19, 9e6), 'LABU': (0.15, 9e6), 'LABD': (0.14, 9e6),
                       'NAIL': (0.18, 9e6), 'TMF': (0.02, 9e6)})
        r = E.rank(n, p)
        # SOXL+SOXS (pair), NAIL (solo), then LABU+LABD needs 2 slots with 1 left -> out
        self.assertEqual(r['selected'], ['SOXL', 'SOXS', 'NAIL'])
        self.assertIn('no room', r['etfs']['LABU']['why'])
        self.assertIn('ATR %', r['etfs']['TMF']['why'])
        self.assertTrue(r['etfs']['SOXL']['in'])
        self.assertIn('speed rank 1', r['etfs']['SOXL']['why'])

    def test_pair_partner_failing_floor(self):
        p = params(etf_pool_3x=['GDXU', 'GDXD'], etf_min_dollar_volume=20e6)
        r = E.rank(self.nums({'GDXU': (0.2, 5e6), 'GDXD': (0.2, 1e5)}), p)
        self.assertEqual(r['selected'], ['GDXU'])
        self.assertIn('average volume', r['etfs']['GDXD']['why'])

    def test_not_3x_by_name(self):
        p = params(etf_pool_3x=['NUGT'], etf_min_dollar_volume=1, etf_min_avg_volume=1)
        r = E.rank(self.nums({'NUGT': (0.3, 9e6)}), p, {'NUGT': 'Direxion Daily Gold Miners Index Bull 2X ETF'})
        self.assertEqual(r['selected'], [])
        self.assertIn('not a 3x fund', r['etfs']['NUGT']['why'])


class RunRuleTest(unittest.TestCase):
    NOW = datetime.datetime(2026, 11, 5, 9, 0, tzinfo=datetime.timezone.utc)

    def write(self, root, selected, hours_old):
        doc = {'version': 1, 'selected': selected, 'generated': 'x',
               'generated_epoch': self.NOW.timestamp() - hours_old * 3600, 'etfs': {}}
        E.write_file(doc, root)

    def test_record_fresh_stale_missing(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(E.read_record(d, self.NOW)['error'], 'missing')
            self.write(d, ['SOXL', 'SOXS'], 2)
            rec = E.read_record(d, self.NOW)
            self.assertEqual(rec['selected'], ['SOXL', 'SOXS'])
            self.assertAlmostEqual(rec['age_hours'], 2.0)
            p = params()
            self.assertEqual(E.allowed(p, rec), ['SOXL', 'SOXS'])
            self.write(d, ['SOXL'], 40)
            self.assertEqual(E.allowed(p, E.read_record(d, self.NOW)), [])          # stale: only the allowlist
            self.assertEqual(E.allowed(params(etf_allowlist=['TQQQ']), E.read_record(d, self.NOW)), ['TQQQ'])
            E.effective_path(d).write_text('{bad')
            self.assertTrue(E.read_record(d, self.NOW)['error'].startswith('unreadable'))

    def test_allow_deny(self):
        rec = {'selected': ['SOXL', 'SOXS'], 'age_hours': 1, 'error': ''}
        self.assertEqual(E.allowed(params(etf_allowlist=['TQQQ', 'SOXL'], etf_denylist=['SOXS']), rec), ['SOXL', 'TQQQ'])
        self.assertEqual(E.allowed(params(etf_allowlist=['SOXS'], etf_denylist=['SOXS']), rec), ['SOXL'])

    def test_exclusion(self):
        p, allow = params(etf_denylist=['LABD']), ['SOXL']
        etf = {'Industry': 'Exchange Traded Fund'}
        self.assertEqual(E.exclusion({'Ticker': 'AAPL', 'Company': 'Apple Inc', 'Industry': 'Consumer Electronics'}, p, allow, {}), '')
        self.assertEqual(E.exclusion({'Ticker': 'SOXL', 'Company': 'Direxion Daily Semiconductor Bull 3X ETF', **etf}, p, allow, {}), '')
        self.assertIn('only fast 3x', E.exclusion({'Ticker': 'QQQ', 'Company': 'Invesco QQQ Trust', **etf}, p, allow, {}))
        self.assertIn('only fast 3x', E.exclusion({'Ticker': 'NVDL', 'Company': 'GraniteShares 2x Long NVDA Daily ETF', **etf}, p, allow, {}))
        self.assertEqual(E.exclusion({'Ticker': 'TQQQ', 'Company': 'ProShares UltraPro QQQ 3x Shares', **etf}, p, allow, {}),
                         'ETF not on the fast 3x list')
        self.assertEqual(E.exclusion({'Ticker': 'LABD'}, p, ['LABD'], {}), 'ETF on the denylist')
        # a pool ticker with no profile fields still counts as an ETF
        self.assertEqual(E.exclusion({'Ticker': 'TNA', 'Company': float('nan')}, p, allow, {}), 'ETF not on the fast 3x list')


class ParamsTest(unittest.TestCase):
    def test_defaults_and_validation(self):
        p = M.load_sip({})
        self.assertEqual(p['etf_allowlist'], [])
        self.assertEqual(p['etf_max'], 6)
        self.assertEqual(p['etf_lookback'], 10)
        self.assertIn('SOXL', p['etf_pool_3x'])
        self.assertEqual(M.load_sip({'etf_denylist': ['soxs ', 'SOXS']})['etf_denylist'], ['SOXS'])
        for bad in ({'etf_pool_3x': 'SOXL'}, {'etf_allowlist': [1]}, {'etf_max': 0}, {'etf_lookback': 2.5},
                    {'etf_add_to_run': 'yes'}, {'etf_min_atr_pct': 'x'}, {'etf_allowlist': ['not a ticker']}):
            with self.assertRaises(ValueError, msg=bad):
                M.load_sip(bad)
        with self.assertRaises(ValueError):
            M.load({'sip': {'etf_max': -1}})          # a bad value refuses the whole file


class BuildFilterTest(unittest.TestCase):
    """daytrade.build keeps a non-listed ETF off every list (it never enters the pool)."""

    def test_pool_filter(self):
        from osa_sip import daytrade
        from osa_sip.config import Settings
        s = Settings(intraday=False, model_params={'sip': {'etf_list_rule': True}})   # the list-side rule on
        s.etf_effective = {'selected': ['SOXL'], 'age_hours': 1.0, 'error': ''}
        s.etf_overrides = {}
        base = {'Close': 20.0, 'Runup_P50': 0.05, 'Runup_P70': 0.08, 'Runup_P85': 0.1, 'Runup_P95': 0.12,
                'Dip_P40': 0.01, 'Dip_P75': 0.02, 'Dip_P90': 0.03, 'ATR_14': 1.0, 'RVOL': 3.0, 'Change': 0.1,
                'Profile_Days': 30, 'Sessions': []}
        rows = [dict(base, Ticker='SOXL', Company='Direxion Daily Semiconductor Bull 3X ETF', Industry='Exchange Traded Fund'),
                dict(base, Ticker='SOXS', Company='Direxion Daily Semiconductor Bear 3X ETF', Industry='Exchange Traded Fund'),
                dict(base, Ticker='QQQ', Company='Invesco QQQ Trust', Industry='Exchange Traded Fund'),
                dict(base, Ticker='AAPL', Company='Apple Inc', Industry='Consumer Electronics')]
        import logging
        seen = []

        class Grab(logging.Handler):
            def emit(self, rec):
                seen.append(rec.getMessage())
        log = logging.getLogger('test_etf_build')
        log.addHandler(Grab())
        log.setLevel(logging.INFO)
        try:
            daytrade.build(rows, None, s, datetime.datetime(2026, 11, 5, 11, 0), log)
        except Exception:                               # noqa: BLE001 - only the pool log line is checked here
            pass
        line = next(m for m in seen if 'day trade ETF rule' in m)
        self.assertIn('SOXS', line)
        self.assertIn('QQQ', line)
        self.assertNotIn('SOXL (', line)
        self.assertNotIn('AAPL', line)


class TraderGuardTest(unittest.TestCase):
    def test_planner_refuses_unlisted_etf(self):
        with tempfile.TemporaryDirectory() as d:
            E._TRADER_CACHE.clear()
            doc = {'version': 1, 'selected': ['SOXL'], 'generated': 'x',
                   'generated_epoch': datetime.datetime.now().timestamp(), 'etfs': {}}
            E.write_file(doc, d)
            self.assertEqual(E.trader_exclusion({'Ticker': 'SOXL', 'Company': 'Direxion Daily Semiconductor Bull 3X ETF'},
                                                data_root=d), '')
            self.assertEqual(E.trader_exclusion({'Ticker': 'SOXS', 'Company': 'Direxion Daily Semiconductor Bear 3X ETF'},
                                                data_root=d), 'ETF not on the fast 3x list')
            self.assertEqual(E.trader_exclusion({'Ticker': 'AAPL', 'Company': 'Apple Inc'}, data_root=d), '')
            E._TRADER_CACHE.clear()


class NameCacheTest(unittest.TestCase):
    """11/05 BEZ: a 2x fund on a row with no Company, not in the profile table, passed the guard. The nightly name
    cache (asset_names.py) names it; an unnamed ticker on a slot / news / candle / pick row is refused."""
    FUNDS = {'BEZ': 'Tradr 2X Short BE Daily ETF',
             'TSDD': 'GraniteShares ETF Trust GraniteShares 2x Short TSLA Daily ETF',
             'APPX': 'Investment Managers Series Trust II Tradr 2X Long APP Daily ETF',
             'SNDQ': 'Tradr 2X Short SNDK Daily ETF',
             'UVIX': '2x Long VIX Futures ETF'}

    def setUp(self):
        from osa_sip import asset_names as A
        self.A = A
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        E._TRADER_CACHE.clear()
        A._LOADED.clear()
        A.write_file({**self.FUNDS, 'AAPL': 'Apple Inc. Common Stock'}, self.root)

    def tearDown(self):
        E._TRADER_CACHE.clear()
        self.A._LOADED.clear()
        self.tmp.cleanup()

    def why(self, row, refuse=True):
        return E.trader_exclusion(row, data_root=self.root, refuse_unnamed=refuse)

    def test_two_x_funds_refused_by_the_cached_name(self):
        for t in self.FUNDS:
            for row in ({'Ticker': t}, {'Ticker': t, 'Company': ''}, {'Ticker': t, 'Company': float('nan')},
                        {'Ticker': t, 'Model': 'candle'}, {'Ticker': t, 'News_Hot_Rating': 'explode'},
                        {'Ticker': t, 'Pick_Source': 'manual'}):
                why = self.why(row)
                self.assertTrue(why.startswith('ETF (2x)'), f'{t} {row}: {why!r}')
            self.assertTrue(self.why({'Ticker': t}, refuse=False).startswith('ETF (2x)'))

    def test_named_stock_passes(self):
        self.assertEqual(self.why({'Ticker': 'AAPL'}), '')
        self.assertEqual(self.why({'Ticker': 'AAPL', 'Model': 'candle'}), '')

    def test_unnamed_ticker_refused_on_a_slot_path(self):
        for row in ({'Ticker': 'ZZZQ'}, {'Ticker': 'ZZZQ', 'News_Hot_Rating': 'up_lot'},
                    {'Ticker': 'ZZZQ', 'Model': 'candle'}, {'Ticker': 'ZZZQ', 'Pick_Source': 'finviz'}):
            self.assertEqual(self.why(row), E.UNNAMED)
        self.assertEqual(E.UNNAMED, 'unclassified: no name for the ETF check')
        self.assertEqual(self.why({'Ticker': 'ZZZQ'}, refuse=False), '')      # etf_unnamed_refuse off

    def test_unnamed_pool_ticker_keeps_the_list_rule(self):
        p = M.read()['params']['sip']
        t = p['etf_pool_3x'][0]
        self.assertNotEqual(self.why({'Ticker': t}), E.UNNAMED)

    def test_list_row_unaffected(self):
        self.assertEqual(self.why({'Ticker': 'ZZZQ', 'Company': 'Zeta Widgets Inc', 'Industry': 'Software'}), '')
        # a list row's own Company wins over the cache
        self.assertEqual(self.why({'Ticker': 'AAPL', 'Company': 'Apple Inc', 'Industry': 'Consumer Electronics'}), '')

    def test_planner_uses_the_setting(self):
        from osa_sip.broker import planner
        from osa_sip.broker.settings import TradeSettings
        import os
        old = os.environ.get('OSA_CORE_MAIN_DATA')
        os.environ['OSA_CORE_MAIN_DATA'] = self.root
        try:
            on = TradeSettings(etf_unnamed_refuse=True)
            self.assertEqual(planner.eligible({'Ticker': 'ZZZQ', 'Model': 'candle'}, on), E.UNNAMED)
            self.assertTrue(planner.eligible({'Ticker': 'BEZ', 'News_Hot_Rating': 'explode'}, on).startswith('ETF (2x)'))
            self.assertNotEqual(planner.eligible({'Ticker': 'ZZZQ'}, TradeSettings()), E.UNNAMED)
        finally:
            if old is None:
                os.environ.pop('OSA_CORE_MAIN_DATA', None)
            else:
                os.environ['OSA_CORE_MAIN_DATA'] = old

    def test_loaded_settings_default_on(self):
        from osa_sip.broker.settings import TradePaths, TradeSettings
        paths = TradePaths(Path(self.root))
        for mode in ('paper', 'virtual', 'live'):
            self.assertTrue(TradeSettings.load_for_mode(paths, mode).etf_unnamed_refuse)
        f = paths.mode_settings_file('paper')
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({'etf_unnamed_refuse': False}))
        self.assertFalse(TradeSettings.load_for_mode(paths, 'paper').etf_unnamed_refuse)
        self.assertFalse(TradeSettings().etf_unnamed_refuse)


class AssetNamesTest(unittest.TestCase):
    def doc(self, n):
        return [{'symbol': f'T{i:05d}'[:5] if False else 'A' + format(i, '05d'), 'name': f'Name {i}',
                 'status': 'active'} for i in range(n)] + [{'symbol': 'BEZ', 'name': 'Tradr 2X Short BE Daily ETF',
                                                            'status': 'active'}]

    def opener_for(self, payload, seen):
        import io

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(req, timeout=0):
            seen.append((req.full_url, dict(req.header_items())))
            if isinstance(payload, Exception):
                raise payload
            return Resp(json.dumps(payload).encode())
        return opener

    def test_fetch_and_refresh(self):
        from osa_sip import asset_names as A
        seen = []
        env = {'APCA_API_KEY_ID': 'kid', 'APCA_API_SECRET_KEY': 'sec'}
        with tempfile.TemporaryDirectory() as d:
            names, src, path = A.refresh(d, env=env, opener=self.opener_for(self.doc(6000), seen))
            self.assertEqual(path, A.names_path(d))
            self.assertEqual(len(names), 6001)
            self.assertIn('Alpaca trading API', src)
            self.assertTrue(seen[0][0].startswith(A.TRADING_URL + '?'))
            self.assertIn('status=active', seen[0][0])
            self.assertIn('asset_class=us_equity', seen[0][0])
            self.assertNotIn('kid', seen[0][0])                     # keys as headers only
            self.assertEqual(A.read_file(path)['BEZ'], 'Tradr 2X Short BE Daily ETF')

    def test_short_answer_never_replaces_the_file(self):
        from osa_sip import asset_names as A
        with tempfile.TemporaryDirectory() as d:
            A.write_file({'BEZ': 'Tradr 2X Short BE Daily ETF'}, d)
            env = {'APCA_API_KEY_ID': 'kid', 'APCA_API_SECRET_KEY': 'sec'}
            names, src, path = A.refresh(d, env=env, opener=self.opener_for(self.doc(10), []))
            self.assertIsNone(path)
            self.assertEqual(A.read_file(A.names_path(d)), {'BEZ': 'Tradr 2X Short BE Daily ETF'})

    def test_paper_keys_then_gainers_cache_fallback(self):
        from osa_sip import asset_names as A
        seen = []
        env = {'OSA_CORE_PERSONAL_ALPACA_PAPER_KEY_ID': 'k', 'OSA_CORE_PERSONAL_ALPACA_PAPER_SECRET': 's'}
        with tempfile.TemporaryDirectory() as d:
            names, src, _ = A.refresh(d, env=env, opener=self.opener_for(self.doc(6000), seen))
            self.assertIn('paper', src)
            self.assertTrue(seen[0][0].startswith(A.PAPER_URL))
            cache = Path(d) / 'var' / 'osa_sip' / 'cache' / 'alpaca_assets.json'
            cache.parent.mkdir(parents=True)
            cache.write_text(json.dumps([{'symbol': 'TSDD', 'name': 'GraniteShares 2x Short TSLA Daily ETF'}]))
            names, src, path = A.refresh(d, env={}, opener=self.opener_for(OSError('down'), []))
            self.assertIn('fallback', src)
            got = A.read_file(path)
            self.assertIn('TSDD', got)
            self.assertIn('BEZ', got)                               # merged over the old file


if __name__ == '__main__':
    unittest.main()
