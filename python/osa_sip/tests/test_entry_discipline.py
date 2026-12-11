# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
entry_discipline (broker/entry_discipline.py, Trader._discipline; design rule 11/12 after NSPR): R1 ext_toxic and R2 the
VWAP discipline. 'off' writes nothing, 'shadow' writes discipline_shadow lines and never changes the decision, 'on'
refuses. Offline: python3 -m unittest tests.test_entry_discipline (python/osa_sip).
"""

import dataclasses
import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip import settings_catalog  # noqa: E402
from osa_sip.broker import entry_discipline as ed  # noqa: E402
from osa_sip.broker.settings import TradeConfigError, TradeSettings  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from test_broker import DAY, at  # noqa: E402
from test_exit_trail import Base  # noqa: E402
from test_explosive_runner import RUN  # noqa: E402


def m1(start: datetime.datetime, bars) -> pd.DataFrame:
    """1 minute bars (open, high, low, close, volume) from `start`, naive Eastern."""
    idx = pd.DatetimeIndex([start + datetime.timedelta(minutes=i) for i in range(len(bars))])
    return pd.DataFrame(bars, index=idx, columns=['Open', 'High', 'Low', 'Close', 'Volume'])


# NSPR 11/12 after hours, the real bars 16:00-16:07: a quiet close, the 16:01 news spike to 0.97, then the first
# fade back to the session VWAP (~0.899); the 16:08 buy at 0.8779 (cap $36M, toxicity 55) lost $207
NSPR = [(0.774, 0.774, 0.774, 0.774, 124), (0.81, 0.902, 0.81, 0.9015, 42307), (0.8676, 0.97, 0.8676, 0.9683, 66706),
        (0.9486, 0.9606, 0.8399, 0.8815, 60563), (0.8814, 0.89, 0.8416, 0.8771, 56941),
        (0.877, 0.9275, 0.877, 0.9088, 62457), (0.9087, 0.9274, 0.9, 0.9002, 79196),
        (0.9, 0.9001, 0.855, 0.8979, 35590)]
NSPR_ROW = {'Ticker': 'NSPR', 'Market_Cap': 36.0, 'Toxicity': 55, 'Reference_Price': 0.88}

# a climb, then three 1 minute closes at the VWAP with lows on it, then a break 1 % over it
HOLD_BREAK = [(10.0, 10.2, 9.9, 10.1, 50_000), (10.1, 10.6, 10.0, 10.5, 60_000), (10.5, 10.7, 10.3, 10.4, 40_000),
              (10.4, 10.45, 10.3, 10.35, 30_000), (10.35, 10.4, 10.3, 10.36, 30_000),
              (10.36, 10.42, 10.31, 10.38, 30_000), (10.38, 10.5, 10.35, 10.49, 45_000)]
# a climb, a flush 3 % under the VWAP, then a close back over it
FLUSH_RECLAIM = [(10.0, 10.2, 9.9, 10.1, 50_000), (10.1, 10.6, 10.0, 10.5, 60_000), (10.5, 10.6, 10.3, 10.4, 40_000),
                 (10.4, 10.4, 10.0, 10.05, 50_000), (10.05, 10.1, 9.95, 10.0, 40_000),
                 (10.0, 10.3, 10.0, 10.28, 50_000), (10.28, 10.4, 10.25, 10.36, 50_000)]
# a climb straight into the VWAP from above on the first pullback, no hold, no flush
FIRST_TOUCH = [(10.0, 10.1, 9.9, 10.0, 50_000), (10.0, 10.8, 10.0, 10.7, 90_000), (10.7, 10.9, 10.6, 10.8, 60_000),
               (10.8, 10.8, 10.5, 10.55, 40_000), (10.55, 10.6, 10.45, 10.47, 40_000)]


def scaled(bars, last=17.6):
    """The bars with prices scaled so the last close is the harness's buy (Buy_Start 17.6)."""
    k = last / bars[-1][3]
    return [(o * k, h * k, lo * k, c * k, v) for o, h, lo, c, v in bars]


def shadow_settings(**over):
    return dataclasses.replace(TradeSettings(), entry_discipline='shadow', **over)


class Pure(unittest.TestCase):
    def test_nspr_both_rules_refuse(self):
        bars = m1(datetime.datetime.combine(DAY, datetime.time(16, 0)), NSPR)
        now = datetime.datetime.combine(DAY, datetime.time(16, 8, 56))
        v = {r['rule']: r for r in ed.evaluate(NSPR_ROW, 'post', 0.8779, bars, now, shadow_settings())}
        self.assertEqual(v['ext_toxic']['would'], 'refuse')
        self.assertEqual(ed.tags(v['ext_toxic']), ['price', 'market', 'toxicity', 'pre-news'])
        self.assertEqual(v['ext_toxic']['numbers']['prenews_basis'], 'spike_start')
        self.assertEqual(v['ext_toxic']['numbers']['prenews_cut'], '16:01')
        self.assertLess(v['ext_toxic']['numbers']['prenews_dollars'], 250_000)
        self.assertEqual(v['vwap_core']['would'], 'refuse')
        self.assertEqual(ed.tags(v['vwap_core']), ['vwap_first_touch'])
        self.assertEqual((v['vwap_chase']['would'], v['vwap_no_reclaim']['would']), ('allow', 'allow'))
        why = ed.refusal(list(v.values()))
        self.assertIn('entry discipline ext_toxic', why)
        self.assertIn('vwap_core: vwap_first_touch', why)

    def test_news_time_cuts_the_volume(self):
        bars = m1(datetime.datetime.combine(DAY, datetime.time(16, 0)), [(1.5, 1.5, 1.5, 1.5, 200_000)] + NSPR[1:])
        now = datetime.datetime.combine(DAY, datetime.time(16, 8, 56))
        row = {**NSPR_ROW, 'Market_Cap': 500.0, 'Toxicity': 10, 'News_Hot_Time': f"{DAY}T16:01:00"}
        r = ed.ext_toxic(row, 'post', 1.5, ed.session_bars(bars, now, 'post'), shadow_settings())
        self.assertEqual(r['would'], 'allow', r)
        self.assertEqual(r['numbers']['prenews_basis'], 'news_time')

    def test_r1_only_in_extended_sessions(self):
        bars = m1(at(10, 0), FIRST_TOUCH)
        v = ed.evaluate(NSPR_ROW, 'regular', 0.88, bars, at(10, 6), shadow_settings())
        self.assertEqual([r['rule'] for r in v], ['vwap_core', 'vwap_chase', 'vwap_no_reclaim'])
        v = ed.evaluate(NSPR_ROW, 'pre', 0.88, m1(at(7, 0), FIRST_TOUCH), at(7, 6), shadow_settings())
        self.assertEqual(v[0]['rule'], 'ext_toxic')
        self.assertEqual(v[0]['would'], 'refuse')

    def r2(self, bars, start=(10, 0), **over):
        b = m1(at(*start), bars)
        v = ed.vwap_rules(ed.session_bars(b, at(start[0], start[1] + len(bars)), 'regular'), shadow_settings(**over))
        return {r['rule']: r for r in v}

    def refusing(self, bars, **over):
        return sorted(t for r in self.r2(bars, **over).values() for t in ed.tags(r))

    def test_hold_and_break_allows(self):
        r = self.r2(HOLD_BREAK)
        self.assertEqual(self.refusing(HOLD_BREAK), [], r)
        self.assertIsNotNone(r['vwap_core']['numbers']['hold_break_ago'])

    def test_flush_and_reclaim_allows(self):
        r = self.r2(FLUSH_RECLAIM)
        self.assertEqual(self.refusing(FLUSH_RECLAIM), [], r)
        self.assertIsNotNone(r['vwap_core']['numbers']['reclaim_ago'])

    def test_first_touch_refuses(self):
        self.assertEqual(self.refusing(FIRST_TOUCH), ['vwap_first_touch'])

    def test_under_the_vwap_needs_a_higher_low(self):
        falling = FIRST_TOUCH + [(10.47, 10.47, 10.1, 10.15, 60_000)]
        self.assertEqual(self.refusing(falling), ['vwap_no_reclaim'])
        self.assertEqual(self.refusing(falling, entry_vwap_no_reclaim='off'), [])
        self.assertNotIn('vwap_no_reclaim', self.r2(falling, entry_vwap_no_reclaim='off'))
        higher = falling + [(10.15, 10.3, 10.15, 10.28, 40_000)]
        self.assertEqual(self.refusing(higher), [], self.r2(higher))

    def test_chase_is_its_own_rule(self):
        run = [(10.0, 10.1, 9.9, 10.0, 50_000)] * 5 + [(10.0, 11.0, 10.0, 11.0, 90_000)]
        r = self.r2(run)
        # held then broke, but the buy is far over the VWAP: the core does not count the pattern, the chase fires
        self.assertEqual(self.refusing(run), ['vwap_chase', 'vwap_first_touch'])
        self.assertFalse(r['vwap_chase']['enforce'])                  # shadow by default: never refuses in 'on'
        self.assertNotIn('vwap_chase', ed.refusal(list(r.values())))
        self.assertIn('vwap_core', ed.refusal(list(r.values())))
        self.assertTrue(self.r2(run, entry_vwap_chase='on')['vwap_chase']['enforce'])
        self.assertIn('vwap_chase', ed.refusal(list(self.r2(run, entry_vwap_chase='on').values())))
        self.assertEqual(self.refusing(run, entry_vwap_max_ext_pct=0), [])     # no chase check: the pattern counts
        self.assertNotIn('vwap_chase', self.r2(run, entry_vwap_chase='off'))

    def test_abcd_c_allows(self):
        # A 10.0, B 10.8, C 10.45 holding over the VWAP, a reversal bar, a higher low
        abcd = [(10.0, 10.1, 10.0, 10.1, 30_000), (10.1, 10.8, 10.1, 10.7, 30_000), (10.7, 10.7, 10.5, 10.55, 10_000),
                (10.55, 10.6, 10.45, 10.5, 10_000), (10.5, 10.68, 10.5, 10.66, 10_000),
                (10.66, 10.7, 10.55, 10.6, 10_000)]
        r = self.r2(abcd)
        self.assertIsNotNone(r['vwap_core']['numbers']['abcd_c_ago'], r)
        self.assertEqual(self.refusing(abcd), [], r)

    def test_few_bars_or_none_allow(self):
        self.assertEqual(self.refusing(FIRST_TOUCH[:3]), [])
        v = ed.evaluate(NSPR_ROW, 'post', 0.88, None, at(16, 8), shadow_settings())
        self.assertEqual(v[0]['numbers']['prenews_basis'], 'no bars')
        self.assertEqual([r['would'] for r in v[1:]], ['allow'] * 3)

    def test_errors_allow(self):
        with mock.patch.object(ed, 'vwap_rules', side_effect=RuntimeError('boom')):
            v = ed.evaluate({}, 'regular', 1.0, m1(at(10, 0), FIRST_TOUCH), at(10, 6), shadow_settings())
        self.assertEqual(v[0]['would'], 'allow')
        self.assertEqual(ed.refusal(v), '')


class Settings(unittest.TestCase):
    def test_defaults_and_catalog(self):
        s = TradeSettings()
        self.assertEqual(s.entry_discipline, 'off')
        self.assertEqual((s.entry_ext_max_price, s.entry_ext_min_cap, s.entry_ext_max_toxicity,
                          s.entry_ext_prenews_dollars, s.entry_vwap_band_pct), (1.0, 50e6, 50.0, 250000.0, 0.5))
        for k in ('entry_discipline', 'entry_ext_max_price', 'entry_ext_min_cap', 'entry_ext_max_toxicity',
                  'entry_ext_prenews_dollars', 'entry_vwap_band_pct', 'entry_vwap_hold_bars', 'entry_vwap_min_bars',
                  'entry_vwap_max_ext_pct', 'entry_vwap_chase', 'entry_vwap_no_reclaim'):
            self.assertIn(k, settings_catalog.TRADER)

    def test_load_validates(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 's.json'
            p.write_text(json.dumps({'entry_discipline': 'shadow', 'entry_ext_min_cap': 50000000}))
            self.assertEqual(TradeSettings.load(p).entry_discipline, 'shadow')
            p.write_text(json.dumps({'entry_discipline': 'maybe'}))
            with self.assertRaises(TradeConfigError):
                TradeSettings.load(p)
            p.write_text(json.dumps({'entry_vwap_hold_bars': 0}))
            with self.assertRaises(TradeConfigError):
                TradeSettings.load(p)
            p.write_text(json.dumps({'entry_vwap_chase': 'yes'}))
            with self.assertRaises(TradeConfigError):
                TradeSettings.load(p)

    def test_live_is_shadow_at_most(self):
        on = dataclasses.replace(TradeSettings(), entry_discipline='on')
        self.assertEqual(on.live_settings().entry_discipline, 'shadow')
        self.assertEqual(on.live_rules().entry_discipline, 'shadow')
        self.assertEqual(TradeSettings().live_rules().entry_discipline, 'off')


class Hook(Base):
    """The trader's entry path (regular session, the RUN fixture): the discipline sees today's 1 minute bars."""

    def run(self, result=None):
        with mock.patch('osa_sip.mtf_matrix.today_bars',
                        side_effect=lambda d, s, now: self.bars if s == 'RUN' else pd.DataFrame()):
            return super().run(result)

    bars = m1(at(10, 14), scaled(FIRST_TOUCH))

    def lines(self):
        return self.records('discipline_shadow')

    def test_off_writes_nothing(self):
        self.bought()
        self.assertEqual(self.lines(), [])

    def test_shadow_logs_and_still_buys(self):
        self.h.settings = dataclasses.replace(self.h.settings, entry_discipline='shadow')
        self.bought()
        lines = self.lines()
        self.assertEqual([(r['rule'], r['would']) for r in lines],
                         [('vwap_core', 'refuse'), ('vwap_chase', 'allow'), ('vwap_no_reclaim', 'allow')], lines)
        self.assertEqual(lines[0]['tags'], ['vwap_first_touch'])
        self.assertEqual(lines[0]['session'], 'regular')
        self.assertFalse([r for r in self.records('refused') if 'discipline' in str(r.get('reason'))])

    def test_shadow_allow_on_hold_and_break(self):
        self.bars = m1(at(10, 12), scaled(HOLD_BREAK))
        self.h.settings = dataclasses.replace(self.h.settings, entry_discipline='shadow')
        self.bought()
        self.assertEqual([r['would'] for r in self.lines()], ['allow'] * 3)

    def test_on_refuses(self):
        self.cycle(at(10, 20), RUN, entry_discipline='on')
        self.cycle(at(10, 21), RUN)
        self.assertNotIn('RUN', self.h.state(at(10, 22)).held())
        why = [r['reason'] for r in self.records('refused')]
        self.assertTrue(any(w.startswith('entry discipline vwap_core: vwap_first_touch') for w in why), why)
        self.assertEqual(self.lines()[0]['mode'], 'on')
        self.assertTrue(self.lines()[0]['enforce'])
        self.assertFalse(self.lines()[1]['enforce'])                  # the chase line: shadow only

    def test_nspr_after_hours_both_rules_in_the_ledger(self):
        """The hook in the after-hours session: both rules would refuse, the shadow returns '' (the buy goes on)."""
        t = self.trader(at(10, 20), RUN, entry_discipline='shadow')
        t.phase, t.now = 'post', datetime.datetime.combine(DAY, datetime.time(16, 8, 56))
        self.bars = m1(datetime.datetime.combine(DAY, datetime.time(16, 0)), NSPR)
        intent = mock.Mock(limit_price=0.8779)
        with mock.patch('osa_sip.mtf_matrix.today_bars', return_value=self.bars):
            self.assertEqual(t._discipline('RUN', NSPR_ROW, 0.88, [intent], 'plan_limit'), '')
            self.assertEqual(t._discipline('RUN', NSPR_ROW, 0.88, [intent], 'plan_limit'), '')   # no repeat line
        got = [(r['rule'], r['would']) for r in t.ledger.records if r['event'] == 'discipline_shadow']
        self.assertEqual(got, [('ext_toxic', 'refuse'), ('vwap_core', 'refuse'), ('vwap_chase', 'allow'),
                               ('vwap_no_reclaim', 'allow')])


class Replay(unittest.TestCase):
    """entry_discipline_replay: a day ledger and its bar cache, read only."""

    def test_nspr_day(self):
        from osa_sip.broker import entry_discipline_replay as rp
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            day = str(DAY)
            (d / 'bars1m' / day).mkdir(parents=True)
            start = pd.Timestamp(datetime.datetime.combine(DAY, datetime.time(16, 0))).tz_localize('America/New_York')
            rows = [{'t': (start + pd.Timedelta(minutes=i)).tz_convert('UTC').strftime('%Y-%m-%dT%H:%M:%SZ'),
                     'o': o, 'h': h, 'l': lo, 'c': c, 'v': v} for i, (o, h, lo, c, v) in enumerate(NSPR)]
            (d / 'bars1m' / day / 'NSPR.json').write_text(json.dumps(rows))
            t = lambda hh, mm, ss: f"{day}T{hh:02d}:{mm:02d}:{ss:02d}"
            led = [{'time': t(16, 8, 56), 'event': 'entry_levels', 'ticker': 'NSPR', 'levels': {'Buy_Start': 0.8779},
                    'toxicity': 55, 'toxicity_reasons': 'price under $1; market cap under $50M',
                    'entry_type': 'plan_limit'},
                   {'time': t(16, 8, 57), 'event': 'placed', 'intent': {
                       'ticker': 'NSPR', 'leg': 'b1', 'side': 'BUY', 'order_type': 'LIMIT', 'quantity': 4140,
                       'client_order_id': 'b1', 'limit_price': 0.8779, 'purpose': 'entry', 'session': 'ALL'}},
                   {'time': t(16, 9, 40), 'event': 'status', 'client_order_id': 'b1', 'ticker': 'NSPR',
                    'status': 'FILLED', 'filled_qty': 4140.0, 'filled_price': 0.88}]
            (d / f"{day}.jsonl").write_text(''.join(json.dumps(r) + '\n' for r in led))
            before = (d / f"{day}.jsonl").read_text()
            got = rp.day_entries(d / f"{day}.jsonl", rp.Bars(d / 'bars1m', None), TradeSettings())
            self.assertEqual((d / f"{day}.jsonl").read_text(), before)      # read only
        self.assertEqual([(r['ticker'], r['session'], r['rules']['ext_toxic']['would'],
                           r['rules']['vwap_core']['would']) for r in got], [('NSPR', 'post', 'refuse', 'refuse')])
        self.assertIn('market', got[0]['rules']['ext_toxic']['why'])
        self.assertEqual((got[0]['cap_source'], got[0]['session_bars'], got[0]['price']), ('toxicity_reasons', 8, 0.8779))
        s = rp.summary(got)['ext_toxic']
        self.assertEqual((s['losers'], s['flat'], s['net']), (0, 1, 0.0))     # bought, never sold: flat at cost
        self.assertIn('NSPR', rp.render(got))

    def test_list_row_and_no_look_ahead(self):
        from osa_sip.broker import entry_discipline_replay as rp
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            hdr = 'Ticker,Market_Cap,News_Hot_Time\n'
            (d / 'sip_daytrade_top10_post_20261020_160500.csv').write_text(hdr + 'NSPR,35980000.0,\n')
            (d / 'sip_daytrade_top10_post_20261020_161000.csv').write_text(hdr + 'NSPR,900000000.0,\n')
            lists = rp.Lists(d)
            row, src = lists.row(datetime.datetime(2026, 10, 20, 16, 8, 56), 'post', 'NSPR')
            self.assertEqual((row['Market_Cap'], src), ('35980000.0', 'sip_daytrade_top10_post_20261020_160500'))
            self.assertEqual(lists.row(datetime.datetime(2026, 10, 20, 16, 4), 'post', 'NSPR'), ({}, ''))
        bars = m1(datetime.datetime.combine(DAY, datetime.time(16, 0)), NSPR + [(0.9, 0.95, 0.9, 0.95, 50_000)])
        now = datetime.datetime.combine(DAY, datetime.time(16, 8, 0))       # the 16:08 bar is not closed yet
        self.assertEqual(len(ed.session_bars(bars, now, 'post')), 8)


class ReviewFixes(unittest.TestCase):
    """The 35836fc review: the spike's first bar, a stale pattern, the buy price, the settings' case and limits."""

    def r1(self, bars, start, now, row=None, phase='pre', price=5.0):
        b = m1(start, bars)
        return ed.ext_toxic(row or {'Market_Cap': 600.0, 'Toxicity': 0}, phase, price,
                            ed.session_bars(b, now, phase), shadow_settings())

    def test_first_bar_is_never_a_spike(self):
        # SENS 11/10 like: a $60k 04:00 bar, then quiet: no spike, nothing measured, allowed
        bars = [(5.0, 5.0, 5.0, 5.0, 12_000)] + [(5.0, 5.0, 5.0, 5.0, 2_000)] * 9
        r = self.r1(bars, at(4, 0), at(4, 11))
        self.assertIsNone(ed.spike_start(ed.session_bars(m1(at(4, 0), bars), at(4, 11), 'pre')))
        self.assertEqual((r['would'], r['numbers']['prenews_basis']), ('allow', 'no_spike'))

    def test_spike_after_the_first_bar_is_measured(self):
        bars = [(5.0, 5.0, 5.0, 5.0, 12_000)] + [(5.0, 5.0, 5.0, 5.0, 2_000)] * 4 + [(5.0, 5.5, 5.0, 5.5, 90_000)]
        r = self.r1(bars, at(4, 0), at(4, 7))
        self.assertEqual(r['numbers']['prenews_cut'], '04:05')
        self.assertEqual(r['numbers']['prenews_dollars'], 100_000)          # 12k + 4 x 2k shares at $5
        self.assertEqual(r['would'], 'refuse')

    def test_news_time_outside_the_session_is_ignored(self):
        bars = [(5.0, 5.0, 5.0, 5.0, 60_000)] * 6
        for pub in (f"{DAY - datetime.timedelta(days=1)}T18:00:00", f"{DAY}T03:30:00", f"{DAY}T04:00:00"):
            r = self.r1(bars, at(4, 0), at(4, 7), {'Market_Cap': 600.0, 'News_Hot_Time': pub})
            self.assertNotEqual(r['numbers']['prenews_basis'], 'news_time', pub)
            self.assertEqual(r['would'], 'allow', (pub, r))

    def test_no_bars_before_the_cut_allows(self):
        bars = [(5.0, 5.0, 5.0, 5.0, 60_000)] * 6
        b = ed.session_bars(m1(at(4, 0), bars), at(4, 7), 'pre')
        with mock.patch.object(ed, 'spike_start', return_value=b.index[0]):
            r = ed.ext_toxic({'Market_Cap': 600.0}, 'pre', 5.0, b, shadow_settings())
        self.assertEqual(r['would'], 'allow')
        self.assertIn('no bars before', r['numbers']['prenews_basis'])

    def core(self, bars, price=None, **over):
        b = ed.session_bars(m1(at(10, 0), bars), at(10, 0) + datetime.timedelta(minutes=len(bars)), 'regular')
        return {r['rule']: r for r in ed.vwap_rules(b, shadow_settings(**over), price)}

    def test_a_stale_pattern_does_not_count(self):
        b = m1(at(10, 0), HOLD_BREAK)
        w = round(float(ed._vwaps(b).iloc[-1]), 4)
        drift = [(w, w, w, w, 200_000)] * 20                            # 20 bars sitting on the VWAP, no new break
        stale = self.core(HOLD_BREAK + drift)
        self.assertGreaterEqual(stale['vwap_core']['numbers']['hold_break_ago'], 15, stale)
        self.assertEqual(ed.tags(stale['vwap_core']), ['vwap_first_touch'])
        self.assertEqual(self.core(HOLD_BREAK + drift, entry_vwap_pattern_bars=30)['vwap_core']['would'], 'allow')

    def test_a_pattern_far_below_the_buy_does_not_count(self):
        r = self.core(HOLD_BREAK, price=10.9)                           # ~ +5 % over the VWAP
        self.assertEqual(sorted(t for v in r.values() for t in ed.tags(v)), ['vwap_chase', 'vwap_first_touch'])

    def test_the_buy_price_not_the_last_close(self):
        run = [(10.0, 10.1, 9.9, 10.0, 50_000)] * 5 + [(10.0, 11.0, 10.0, 11.0, 90_000)]
        r = self.core(run, price=10.2)                                  # a pullback limit near the VWAP: no chase
        self.assertEqual(r['vwap_chase']['would'], 'allow', r)
        self.assertEqual(r['vwap_core']['numbers']['buy'], 10.2)
        self.assertEqual(self.core(run, price=11.0)['vwap_chase']['would'], 'refuse')

    def test_settings_case_and_limits(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 's.json'
            p.write_text(json.dumps({'entry_discipline': 'Shadow', 'entry_vwap_chase': 'ON'}))
            s = TradeSettings.load(p)
            self.assertEqual((s.entry_discipline, s.entry_vwap_chase), ('shadow', 'on'))
            for bad in ({'entry_vwap_band_pct': 6}, {'entry_ext_max_toxicity': 101}, {'entry_vwap_hold_bars': 21},
                        {'entry_vwap_pattern_bars': 0}):
                p.write_text(json.dumps(bad))
                with self.assertRaises(TradeConfigError, msg=bad):
                    TradeSettings.load(p)
        self.assertEqual(settings_catalog.TRADER['entry_vwap_pattern_bars'].max, 120)

    def test_replay_rounds_skip_cancelled_and_keep_reentries(self):
        from osa_sip.broker import entry_discipline_replay as rp
        day = str(DAY)
        t = lambda hh, mm: f"{day}T{hh:02d}:{mm:02d}:00"
        place = lambda tm, oid, sd, q, px: {'time': tm, 'event': 'placed', 'intent': {
            'ticker': 'AAA', 'side': sd, 'quantity': q, 'client_order_id': oid, 'limit_price': px}}
        fill = lambda tm, oid, q, px: {'time': tm, 'event': 'status', 'client_order_id': oid, 'ticker': 'AAA',
                                       'status': 'FILLED', 'filled_qty': q, 'filled_price': px}
        lv = lambda tm, b: {'time': tm, 'event': 'entry_levels', 'ticker': 'AAA', 'levels': {'Buy_Start': b}}
        led = [lv(t(10, 0), 9.0), place(t(10, 0), 'b0', 'BUY', 100, 9.0),          # cancelled, never filled
               lv(t(10, 30), 10.0), place(t(10, 30), 'b1', 'BUY', 100, 10.0), fill(t(10, 31), 'b1', 100, 10.0),
               place(t(10, 40), 'x1', 'SELL', 100, 11.0), fill(t(10, 41), 'x1', 100, 11.0),
               lv(t(11, 0), 12.0), place(t(11, 0), 'b2', 'BUY', 50, 12.0), fill(t(11, 1), 'b2', 50, 12.0),
               place(t(11, 10), 'x2', 'SELL', 50, 11.0), fill(t(11, 11), 'x2', 50, 11.0)]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / f"{day}.jsonl"
            p.write_text(''.join(json.dumps(r) + '\n' for r in led))
            got = rp.day_entries(p, rp.Bars(None, None), TradeSettings())
        self.assertEqual([(r['time'], r['price'], r['pnl']) for r in got], [('10:30', 10.0, 100.0), ('11:00', 12.0, -50.0)])
        self.assertIn('Buy_Start', rp.render(got))


if __name__ == '__main__':
    unittest.main()
