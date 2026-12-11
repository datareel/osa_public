# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Similar setups from the learning database (osa_sip/similar.py, the trader's similar_setups hook):
python3 -m unittest tests.test_similar (from python/osa_sip). Offline: small synthetic exports written here.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip import similar  # noqa: E402
from osa_sip.broker.settings import TradeConfigError, TradeSettings  # noqa: E402


def _tok(v):
    if v is None:
        return '-'
    if isinstance(v, str):
        return '"' + v.replace('\\', '\\\\').replace('"', '\\"') + '"'
    if isinstance(v, (list, tuple)):
        return '[' + ','.join(_tok(x) for x in v) + ']'
    if isinstance(v, float) and v != v:
        return 'nan'
    return repr(v)


class Export:
    """A synthetic learning export (FORMAT.md lines: class, lid, members, parent=, narrative)"""

    def __init__(self, day: str, spy=-0.3, regime='flat_day'):
        self.day, self.lines, self.lid = day, [], 0
        self.add('TradingDay', None, 'the day', event_id=f'learn:{day}', date=day, spy_change_pct=spy,
                 regime=regime)

    def add(self, cls, parent, narrative, **members):
        self.lid += 1
        self.lines.append(f"{cls}\t{self.lid}\t{' '.join(f'{k}={_tok(v)}' for k, v in members.items())}\t"
                          f"parent={parent or '-'}\t{narrative}")
        return self.lid

    def decision(self, ticker, session, hhmmss, outcome, account='paper', toxicity=0, pnl_pct=None,
                 after_last=0.0, after_up=0.0, **snap):
        eid = f'learn:{self.day}:{session}:decision:{ticker}:{account}:{outcome}:{hhmmss}'
        trade = None
        if pnl_pct is not None:
            trade = self.add('Trade', 1, f'{ticker} trade', event_id=f'learn:{self.day}:trade:{account}:{ticker}:1',
                             account=account, ticker=ticker, pnl=pnl_pct * 10.0, pnl_pct=pnl_pct)
        s = {'price': 1.0, 'vwap_dist_pct': 0.0, 'rsi14': 60.0, 'pct_from_hod': -5.0, 'pct_from_prior_close': 10.0,
             'spy_vs_vwap_pct': 0.0, 'news_rating': 'up_little', 'news_age_min': 5.0, 'source': 'bars',
             'minute_of_day': int(hhmmss[:2]) * 60 + int(hhmmss[2:4]), 'missing': []}
        s.update(snap)
        sid = self.add('SetupSnapshot', 1, f'{ticker} at entry', event_id=eid + ':setup', ticker=ticker, at='entry',
                       **s)
        self.add('Decision', 1, f'{hhmmss[:2]}:{hhmmss[2:4]} {account}: {outcome} {ticker}', event_id=eid,
                 account=account, ticker=ticker, outcome=outcome, toxicity=toxicity,
                 toxicity_reasons='low price' if toxicity else '', after_max_up_pct=after_up,
                 after_last_pct=after_last, verdict='saved' if outcome == 'refused' else '', list_outcome='',
                 list_net_pct=0.0, snapshot=sid, trade=trade)

    def write(self, root: Path, name=None):
        d = datetime.date.fromisoformat(self.day)
        p = root / f'{d:%Y}' / f'{d:%m}' / (name or f'{d:%d}.txt')
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f'#osa-learn-export 2 day={self.day} objects={self.lid}\n' + '\n'.join(self.lines) +
                     '\n#checksum sha256=0 objects=0\n')
        return p


def fixture(root: Path):
    """11/10 and 11/11: after-hours news fades (two losers, one labelled), a regular-session winner, and an 11/12
    setup at 16:30 (after the 11/12 16:08 query: look-ahead)"""
    exports = root / 'export'
    a = Export('2026-11-10')
    a.decision('FADE', 'post', '160500', 'taken', toxicity=55, pnl_pct=-6.0, price=0.85, rsi14=86.0,
               vwap_dist_pct=-1.5, pct_from_hod=-9.0)
    a.decision('WIN', 'regular', '100000', 'taken', toxicity=0, pnl_pct=8.0, price=25.0, rsi14=55.0,
               vwap_dist_pct=0.5, pct_from_hod=-1.0, news_rating='', news_age_min=-1.0)
    a.decision('SKIP', 'post', '170000', 'refused', toxicity=50, after_last=-20.0, after_up=1.0, price=0.95,
               rsi14=80.0, vwap_dist_pct=2.0, pct_from_hod=-12.0)
    a.decision('SKIP', 'post', '171000', 'refused', toxicity=50, after_last=-20.0, after_up=1.0, price=0.95,
               rsi14=81.0, vwap_dist_pct=2.0, pct_from_hod=-12.0)        # the same event, repeated
    a.write(exports)
    b = Export('2026-11-11')
    b.decision('DILU', 'post', '161000', 'taken', toxicity=60, pnl_pct=-12.0, price=0.7, rsi14=88.0,
               vwap_dist_pct=-2.0, pct_from_hod=-10.0)
    b.decision('NOBAR', 'post', '161500', 'refused', price=float('nan'), rsi14=float('nan'),
               missing=['price', 'rsi14'], after_last=3.0, after_up=4.0)
    b.write(exports)
    c = Export('2026-11-12')
    c.decision('QRY', 'post', '160800', 'taken', toxicity=55, pnl_pct=-5.0, price=0.88, rsi14=89.0,
               vwap_dist_pct=-2.0, pct_from_hod=-9.0)
    c.decision('LATE', 'post', '163000', 'taken', toxicity=55, pnl_pct=-30.0, price=0.88, rsi14=89.0,
               vwap_dist_pct=-2.0, pct_from_hod=-9.0)
    c.write(exports)
    ann = root / 'annotations.jsonl'
    ann.write_text(json.dumps({'id': '2026-11-11|paper|DILU', 'day': '2026-11-11', 'ticker': 'DILU', 'learn': True,
                               'labels': ['dilution_offering', 'news_spike_fade'],
                               'lessons': ['float far under outstanding'],
                               'facts': {'market_cap': 30000000, 'float_pct_of_total': 70}}) + '\n' +
                   json.dumps({'id': '2026-11-10|paper|WIN', 'day': '2026-11-10', 'ticker': 'WIN', 'learn': False,
                               'labels': ['trader_bug']}) + '\n')
    return similar.Library(exports, ann, root / 'history')


class SimilarTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.lib = fixture(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def query(self):
        return similar.query_from_db(self.lib, datetime.date(2026, 11, 12), 'QRY', 16 * 60 + 8)

    def test_query_from_the_db(self):
        q = self.query()
        self.assertEqual((q.ticker, q.outcome, q.time), ('QRY', 'taken', '16:08'))
        self.assertEqual(q.features['session'], 'post')
        self.assertEqual(q.features['toxicity'], 55)
        self.assertAlmostEqual(q.features['spy_day_pct'], -0.3)

    def test_nearest_first_and_one_per_event(self):
        r = similar.search(self.lib, self.query(), k=10, days=5)
        names = [s.ticker for s in r.nearest]
        self.assertEqual(names[:2], ['FADE', 'DILU'])       # after hours, toxic, RSI 86-88, under VWAP
        self.assertEqual(names.count('SKIP'), 1)            # a refusal repeated every cycle is one event
        self.assertEqual(names[-1], 'NOBAR')                # no bars: its missing features count the cap
        self.assertNotIn('WIN', names)                      # regular session: never compared with a post setup
        self.assertEqual(r.searched, 4)
        self.assertEqual(r.days, ['2026-11-10', '2026-11-11'])      # past days only by default

    def test_same_day_before_the_minute(self):
        r = similar.search(self.lib, self.query(), k=10, days=5, include_same_day=True)
        self.assertEqual(r.days[-1], '2026-11-12')
        self.assertNotIn('LATE', [s.ticker for s in r.nearest])     # 16:30, after the query

    def test_no_look_ahead_and_not_its_own_event(self):
        r = similar.search(self.lib, self.query(), k=10, days=5)
        self.assertNotIn('LATE', [s.ticker for s in r.nearest])     # 16:30, after the query
        self.assertNotIn('QRY', [s.ticker for s in r.nearest])

    def test_outcomes_and_labels(self):
        r = similar.search(self.lib, self.query(), k=10, days=5)
        by = {s.ticker: s for s in r.nearest}
        self.assertEqual(by['DILU'].result_pct, -12.0)
        self.assertIn('took it: -$120 (-12.0%)', by['DILU'].result_text)
        self.assertEqual(by['SKIP'].result_pct, -20.0)
        self.assertEqual(by['DILU'].labels, ['dilution_offering', 'news_spike_fade'])
        self.assertEqual(by['DILU'].features['market_cap'], 30000000)     # from the annotation's facts
        lib_all = similar.search(self.lib, similar.Setup('2026-11-12', '-', '16:08', 968, outcome='flags',
                                                         features={'session': 'regular'}), k=10, days=5)
        win = next(s for s in lib_all.nearest if s.ticker == 'WIN')
        self.assertEqual(win.labels, [])                    # learn false: not a lesson
        self.assertNotIn('market_cap', win.features)        # nor its facts

    def test_summary_line(self):
        r = similar.search(self.lib, self.query(), k=3, days=5)
        self.assertEqual(r.summary.count('\n'), 0)
        self.assertTrue(r.summary.startswith('3 similar (post, 4 past setups searched): taken 2: win rate 0/2 (0%), '
                                             'avg -9.0% P&L; refused/missed 1: win rate 0/1 (0%), avg -20.0% '
                                             'afterwards'), r.summary)
        self.assertIn('top labels: dilution_offering x1 (DILU 11/11)', r.summary)

    def test_missing_values_are_not_zeros(self):
        r = similar.search(self.lib, self.query(), k=10, days=5)
        nobar = next(s for s in r.nearest if s.ticker == 'NOBAR')
        self.assertNotIn('price', nobar.features)
        self.assertNotIn('rsi', nobar.features)
        d_missing, shared = similar.distance(self.query().features, nobar.features)
        self.assertLess(shared, len(self.query().features))
        self.assertGreater(d_missing, 0)

    def test_label_search(self):
        q = similar.Setup('2026-11-13', '-', '23:59', 1439, outcome='flags')
        r = similar.search(self.lib, q, k=5, days=5, label='dilution_offering')
        self.assertEqual([s.ticker for s in r.nearest], ['DILU'])
        self.assertIn('1 similar labelled dilution_offering', r.summary)

    def test_empty_window_still_counts(self):
        q = similar.Setup('2026-10-01', '-', '16:00', 960, outcome='flags', features={'session': 'post'})
        r = similar.search(self.lib, q, k=5, days=3)
        self.assertEqual(r.nearest, [])
        self.assertIn('0 similar (post, 0 past setups searched): taken 0: no result recorded', r.summary)
        self.assertNotIn('not enough', r.summary)

    def test_fixed_weights_no_learning(self):
        q = {'rsi': 80.0}
        self.assertAlmostEqual(similar.distance(q, {'rsi': 65.0})[0], 1.0)      # 15 RSI points = one scale
        self.assertAlmostEqual(similar.distance(q, {})[0], similar.MISSING_TERM)
        self.assertAlmostEqual(similar.distance(q, {'rsi': 0.0})[0], similar.TERM_CAP)

    def test_last_export_version_wins(self):
        Export('2026-11-11').write(self.root / 'export', '11.v2.txt')
        p = similar.export_path(self.root / 'export', datetime.date(2026, 11, 11))
        self.assertEqual(p.name, '11.v2.txt')

    def test_cli(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            similar.main(['--ticker', 'QRY', '--day', '2026-11-12', '--time', '16:08', '--exports',
                          str(self.root / 'export'), '--annotations', str(self.root / 'annotations.jsonl'),
                          '--history', str(self.root / 'history'), '--summary'])
        self.assertTrue(out.getvalue().startswith('4 similar (post, 4 past'), out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            similar.main(['--day', '2026-11-12', '--time', '16:08', '--session', 'post', '--price', '0.7',
                          '--rsi', '88', '--market_cap', '30M', '--exports', str(self.root / 'export'),
                          '--annotations', str(self.root / 'annotations.jsonl'), '--history',
                          str(self.root / 'history')])
        self.assertIn(' 1. d=0.00 (4 shared) DILU 2026-11-11 16:10', out.getvalue())
        self.assertIn('days read: 2026-11-10, 2026-11-11;', out.getvalue())       # the CLI default: past days only

    def test_run_inputs_market_cap_and_float(self):
        h = self.root / 'history'
        h.mkdir()
        (h / 'sip_universe_20261110_170000.csv').write_text(
            'Ticker,Sector,Market_Cap,Outstanding,Float\nSKIP,Healthcare,12.5M,10000000,4000000\n')
        lib = similar.Library(self.root / 'export', self.root / 'annotations.jsonl', h)
        skip = next(s for s in lib.day(datetime.date(2026, 11, 10))[1] if s.ticker == 'SKIP')
        self.assertEqual(skip.features['market_cap'], 12.5e6)
        self.assertAlmostEqual(skip.features['float_pct'], 40.0)
        self.assertNotIn('tiny_staff', skip.features)        # no Employees column: unknown, left out

    def test_employees_band_and_flags(self):
        # employees.py (design rule 11/14): the band and the two flags as features, tiny_staff / tiny_lab as labels
        h = self.root / 'history'
        h.mkdir()
        (h / 'sip_universe_20261110_170000.csv').write_text(
            'Ticker,Sector,Industry,Market_Cap,Employees\nSKIP,Healthcare,Biotechnology,12.5M,4.0\n')
        lib = similar.Library(self.root / 'export', self.root / 'annotations.jsonl', h)
        skip = next(s for s in lib.day(datetime.date(2026, 11, 10))[1] if s.ticker == 'SKIP')
        self.assertEqual((skip.features['employees_band'], skip.features['tiny_staff'], skip.features['tiny_lab']),
                         ('under 10', True, True))
        self.assertIn('tiny_staff', skip.labels)
        self.assertIn('tiny_lab', skip.labels)
        q = {'employees_band': 'under 10', 'tiny_staff': True, 'tiny_lab': True}
        self.assertEqual(similar.distance(q, skip.features), (0.0, 3))
        self.assertGreater(similar.distance({**q, 'tiny_lab': False}, skip.features)[0], 0.0)


class HookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        fixture(self.root)
        self.kw = dict(exports=self.root / 'export', annotations=self.root / 'annotations.jsonl',
                       history=self.root / 'history', cache_dir=self.root / 'var' / 'osa_similar' / 'setups', days=3)
        self.row = {'Ticker': 'NEW', 'Intraday_Last': 0.8, 'RSI_14': 87, 'Change': '12', 'Toxicity': 55,
                    'Session_High': 0.9, 'Market_Cap': '30M', 'News_Rating': 'up_little', 'News_Hot_Time': '16:00'}
        self.now = datetime.datetime(2026, 11, 12, 16, 9)

    def tearDown(self):
        self.tmp.cleanup()

    def test_background_load_then_one_line_and_a_cache(self):
        hook = similar.TraderHook(**self.kw)
        first = hook.line('NEW', self.row, 'post', 0.8, self.now)      # starts the thread
        self.assertTrue(hook.wait(10))
        line = hook.line('NEW', self.row, 'post', 0.8, self.now)
        self.assertTrue(first is None or first == line)
        self.assertTrue(line.startswith('4 similar (post, 4 past setups searched'), line)
        self.assertIn('dilution_offering', line)
        self.assertNotIn('LATE', line)                      # 11/12 itself is not read by the hook
        cached = sorted(p.name for p in (self.root / 'var' / 'osa_similar' / 'setups').glob('*.json'))
        self.assertEqual(cached, ['2026-11-10.json', '2026-11-11.json'])
        with mock.patch.object(similar, 'load_day', side_effect=AssertionError('parsed again')):
            h2 = similar.TraderHook(**self.kw)
            h2.line('NEW', self.row, 'post', 0.8, self.now)
            self.assertTrue(h2.wait(10))
            again = h2.line('NEW', self.row, 'post', 0.8, self.now)
        self.assertEqual(again, line)

    def test_decision_path_reads_memory_only(self):
        hook = similar.TraderHook(**self.kw)
        gate = __import__('threading').Event()
        real = similar.Library.day

        def slow(lib, d):
            gate.wait(10)
            return real(lib, d)
        with mock.patch.object(similar.Library, 'day', slow):
            self.assertIsNone(hook.line('NEW', self.row, 'post', 0.8, self.now))   # loading: no line, no wait
            gate.set()
            self.assertTrue(hook.wait(10))
        self.assertIsNotNone(hook.line('NEW', self.row, 'post', 0.8, self.now))

    def test_warm_cache_one_bounded_wait_cold_never(self):
        import threading
        import time as _time
        h0 = similar.TraderHook(**self.kw)
        h0.prime(self.now.date())
        self.assertTrue(h0.wait(10))                        # the cache is now warm
        real = similar.Library.day

        def slow(lib, d):
            _time.sleep(0.3)
            return real(lib, d)
        with mock.patch.object(similar.Library, 'day', slow):
            warm = similar.TraderHook(**self.kw)
            warm.prime(self.now.date())                     # the cycle start
            self.assertTrue(warm._box['warm'])
            self.assertIsNotNone(warm.line('NEW', self.row, 'post', 0.8, self.now))   # waited once (< 1.5 s)
        for p in (self.root / 'var' / 'osa_similar' / 'setups').glob('*.json'):
            p.unlink()
        gate = threading.Event()

        def blocked(lib, d):
            gate.wait(10)
            return real(lib, d)
        with mock.patch.object(similar.Library, 'day', blocked):
            cold = similar.TraderHook(**self.kw)
            cold.prime(self.now.date())
            self.assertFalse(cold._box['warm'])
            t0 = _time.monotonic()
            self.assertIsNone(cold.line('NEW', self.row, 'post', 0.8, self.now))
            self.assertLess(_time.monotonic() - t0, 0.5)    # cold: never waited for
            gate.set()
            self.assertTrue(cold.wait(10))

    def test_day_rollover_old_thread_cannot_mark_the_new_day(self):
        import threading
        gate, real = threading.Event(), similar.Library.day
        day1, day2 = self.now.date(), self.now.date() + datetime.timedelta(days=1)

        def blocked(lib, d):
            if d < day1 - datetime.timedelta(days=1) or threading.current_thread().name != 'similar-setups':
                return real(lib, d)
            gate.wait(10)
            return real(lib, d)
        with mock.patch.object(similar.Library, 'day', blocked):
            hook = similar.TraderHook(**self.kw)
            hook.prime(day1)                                # thread 1: stuck on day1's window
            old_box = hook._box
            hook.prime(day2)                                # rollover: day2's own box
            new_box = hook._box
            self.assertIsNot(old_box, new_box)
            gate.set()
            self.assertTrue(old_box['ready'].wait(10))
            self.assertTrue(new_box['ready'].wait(10))
        self.assertIsNotNone(old_box['lib'])
        self.assertIsNot(old_box['lib'], new_box['lib'])    # each day filled its own library
        self.assertIs(hook._box, new_box)

    def test_rollover_box_not_ready_from_the_old_thread(self):
        """The old day's thread finishing first leaves the new day's box not ready"""
        import threading
        gates = {}
        real = similar.Library.day
        day1, day2 = self.now.date(), self.now.date() + datetime.timedelta(days=1)

        def gated(lib, d):
            g = gates.get(lib)
            if g is not None:
                g.wait(10)
            return real(lib, d)
        made = []
        real_init = similar.Library.__init__

        def init(lib, *a, **kw):
            real_init(lib, *a, **kw)
            gates[lib] = threading.Event()
            made.append(lib)
        with mock.patch.object(similar.Library, 'day', gated), mock.patch.object(similar.Library, '__init__', init):
            hook = similar.TraderHook(**self.kw)
            hook.prime(day1)
            hook.prime(day2)
            gates[made[0]].set()                            # the old day's thread finishes first
            self.assertTrue(hook.wait(0.05) is False)       # the new day is still not ready
            self.assertIsNone(hook.line('NEW', self.row, 'post', 0.8, datetime.datetime.combine(day2, self.now.time())))
            gates[made[1]].set()
            self.assertTrue(hook.wait(10))

    def test_cache_pruned_outside_the_window(self):
        c = self.root / 'var' / 'osa_similar' / 'setups'
        c.mkdir(parents=True)
        (c / '2026-10-01.json').write_text('{}')
        hook = similar.TraderHook(**self.kw)
        hook.line('NEW', self.row, 'post', 0.8, self.now)
        self.assertTrue(hook.wait(10))
        self.assertFalse((c / '2026-10-01.json').exists())

    def test_never_raises(self):
        hook = similar.TraderHook(**self.kw)
        hook.line('NEW', self.row, 'post', 0.8, self.now)
        hook.wait(10)
        with mock.patch.object(similar, 'search', side_effect=RuntimeError('boom')):
            self.assertIsNone(hook.line('NEW', self.row, 'post', 0.8, self.now))

    def test_row_features(self):
        f = similar.row_features(self.row, 'post', 0.8, self.now)
        self.assertEqual(f['session'], 'post')
        self.assertAlmostEqual(f['from_high_pct'], -11.111, places=2)
        self.assertEqual(f['market_cap'], 30e6)
        self.assertEqual(f['news_age_min'], 9)
        self.assertNotIn('vs_vwap_pct', f)                  # not on the list row
        self.assertNotIn('rsi', f)                          # the row's RSI_14 is daily: another source
        self.assertNotIn('tiny_staff', f)                   # no Employees column: unknown, left out
        f = similar.row_features({**self.row, 'Employees': 30.0, 'Sector': 'Technology', 'Industry': 'Software'},
                                 'post', 0.8, self.now)
        self.assertEqual((f['employees_band'], f['tiny_staff'], f['tiny_lab']), ('10-49', True, False))


class SettingsTests(unittest.TestCase):
    def test_off_by_default(self):
        t = TradeSettings()
        self.assertEqual((t.similar_setups, t.similar_days), ('off', 5))

    def test_validation(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'trade_settings.json'
            for bad in ({'similar_setups': 'on'}, {'similar_days': 0}, {'similar_days': 'x'}):
                p.write_text(json.dumps(bad))
                with self.assertRaises(TradeConfigError):
                    TradeSettings.load(p)
            p.write_text(json.dumps({'similar_setups': 'log', 'similar_days': 10}))
            self.assertEqual(TradeSettings.load(p).similar_setups, 'log')


class TraderTests(unittest.TestCase):
    """similar_setups 'log': a 'similar' ledger line beside the entry; 'off': nothing read, nothing logged"""

    def run_with(self, mode):
        from test_broker import DAY, Harness, at, v1_settings
        h = Harness(settings=v1_settings(similar_setups=mode, similar_days=3))
        self.addCleanup(h.close)
        root = Path(h.tmp.name)
        prev = (DAY - datetime.timedelta(days=1)).isoformat()
        e = Export(prev)
        e.decision('OLD', 'regular', '094000', 'taken', pnl_pct=4.0, price=10.0, rsi14=60.0)
        e.write(root / 'db' / 'learning' / 'export')
        with mock.patch.dict(os.environ, {'OSAvar': str(root / 'var')}), \
                mock.patch.object(similar, 'BACKGROUND', False):
            out = h.cycle(at(9, 40))
        recs = h.trader(at(9, 40)).ledger.records
        return out, [r for r in recs if r['event'] == 'similar']

    def test_log_mode_adds_a_line_and_still_enters(self):
        out, sim = self.run_with('log')
        self.assertIn('entered RUN', out)
        self.assertEqual(len(sim), 1)
        self.assertEqual((sim[0]['ticker'], sim[0]['decision']), ('RUN', 'entry'))
        self.assertTrue(sim[0]['reason'].startswith('1 similar (regular, 1 past setups searched): taken 1: '
                                                    'win rate 1/1 (100%), avg +4.0% P&L'), sim[0]['reason'])
        self.assertEqual(sim[0]['key'], '1|1/1|0/0|')

    def test_a_new_line_only_when_the_substance_changes(self):
        from test_broker import Harness, at, v1_settings
        h = Harness(settings=v1_settings(similar_setups='log'))
        self.addCleanup(h.close)
        t = h.trader(at(9, 40))
        keys = iter(['4|0/1|1/3|x', '4|0/1|1/3|x', '5|0/1|1/4|x'])

        class Fake:
            def result(self, *a):
                k = next(keys)
                return similar.Result(None, [], 0, [], 'line ' + k, [], k)
        t.__dict__['_similar_hook_obj'] = Fake()
        for _ in range(3):
            t._similar_log('RUN', {}, 10.0, 'refused')
        sim = [r for r in t.ledger.records if r['event'] == 'similar']
        self.assertEqual([r['key'] for r in sim], ['4|0/1|1/3|x', '5|0/1|1/4|x'])

    def test_off_logs_nothing(self):
        out, sim = self.run_with('off')
        self.assertIn('entered RUN', out)
        self.assertEqual(sim, [])


if __name__ == '__main__':
    unittest.main()
