# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The fuel-left shadow fields (broker/pre_buy.fuel_shadow; ~/golive_phase2/fuel_left_study_20261102.md): vwap_ext_gt8
and full_size_after_peak with their inputs, from closed 1 minute bars only (no look-ahead), failing open to None,
recorded on every entry line, never a refusal, and scored by the journal (scorecard.json 'shadow').
Offline: python3 -m unittest tests.test_fuel_shadow (from python/osa_sip)
"""

from __future__ import annotations

import datetime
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
sys.path.insert(0, str(HERE.parent.parent / 'osa_news'))

import pandas as pd  # noqa: E402

from osa_sip import bar_cache, journal  # noqa: E402
from osa_sip.broker import pre_buy  # noqa: E402
from test_broker import DAY, Harness, at, plan_row, v1_settings  # noqa: E402

KEYS = set(pre_buy.FUEL_KEYS)


def frame(rows):
    """[(HH:MM, o, h, l, c, v)] on DAY -> the 1 minute frame (naive ET index, bar start), as mtf_matrix.today_bars."""
    df = pd.DataFrame([{'Open': o, 'High': h, 'Low': lo, 'Close': c, 'Volume': v} for _t, o, h, lo, c, v in rows])
    df.index = pd.DatetimeIndex([pd.Timestamp(f"{DAY} {t}") for t, *_ in rows])
    return df


def minutes(start: str, end: str):
    t, e = pd.Timestamp(f"{DAY} {start}"), pd.Timestamp(f"{DAY} {end}")
    while t <= e:
        yield t.strftime('%H:%M')
        t += pd.Timedelta(minutes=1)


def burst_day():
    """Flat at 10 on 1,000 shares from 04:00; a 20x burst at 09:20 (onset), a run to a 13.00 high at 09:30 (the
    peak), then 12.00 to 09:59: at 10:00 the price is 7.7 % under the peak, ~13 % over VWAP."""
    rows = [(t, 10, 10, 10, 10, 1000) for t in minutes('04:00', '09:19')]
    rows.append(('09:20', 10, 11, 10, 11, 20000))
    rows += [(t, 11 + i / 10, 11.1 + i / 10, 11 + i / 10, 11 + i / 10, 5000)
             for i, t in enumerate(minutes('09:21', '09:29'), start=1)]
    rows.append(('09:30', 12, 13.0, 12, 12.5, 5000))
    rows += [(t, 12, 12.1, 11.9, 12.0, 2000) for t in minutes('09:31', '09:59')]
    return rows


def expected_vwap_pct(rows):
    df = frame(rows)
    vwap = (((df.High + df.Low + df.Close) / 3) * df.Volume).sum() / df.Volume.sum()
    return round(100 * (df.Close.iloc[-1] / vwap - 1), 2)


class FuelShadowTests(unittest.TestCase):
    T = pd.Timestamp(f"{DAY} 10:00")

    def test_values_full_after_peak(self):
        rows = burst_day()
        sh = pre_buy.fuel_shadow(frame(rows), self.T, True)
        self.assertEqual(set(sh), KEYS)
        self.assertTrue(sh['vwap_ext_gt8'])
        self.assertEqual(sh['vwap_ext_pct'], expected_vwap_pct(rows))
        self.assertGreater(sh['vwap_ext_pct'], 8)
        self.assertEqual((sh['burst_age_min'], sh['min_since_peak']), (40.0, 30.0))     # onset 09:20, peak 09:30
        self.assertEqual(sh['pct_under_peak'], round(100 * (12 / 13 - 1), 2))
        self.assertTrue(sh['full_size_after_peak'])
        self.assertFalse(pre_buy.fuel_shadow(frame(rows), self.T, False)['full_size_after_peak'])  # a scale-in
        self.assertIsNone(pre_buy.fuel_shadow(frame(rows), self.T, None)['full_size_after_peak'])  # unknown size

    def test_aware_now(self):
        sh = pre_buy.fuel_shadow(frame(burst_day()), pd.Timestamp(f"{DAY} 14:00", tz='UTC'), True)   # 10:00 EDT
        self.assertEqual(sh['burst_age_min'], 40.0)

    def test_no_burst_or_not_peaked(self):
        flat = [(t, 10, 10, 10, 10, 1000) for t in minutes('04:00', '09:59')]
        sh = pre_buy.fuel_shadow(frame(flat), self.T, True)
        self.assertEqual((sh['vwap_ext_gt8'], sh['vwap_ext_pct'], sh['full_size_after_peak']), (False, 0.0, False))
        self.assertEqual((sh['burst_age_min'], sh['min_since_peak'], sh['pct_under_peak']), (None, None, None))
        # the burst more than 60 minutes back: no onset in the window
        sh = pre_buy.fuel_shadow(frame(burst_day()), pd.Timestamp(f"{DAY} 10:21"), True)
        self.assertIsNone(sh['burst_age_min'])
        self.assertFalse(sh['full_size_after_peak'])
        # at the high (no 1 % under the peak): not peaked
        rows = burst_day()[:-29] + [(t, 12.9, 13.0, 12.9, 12.95, 2000) for t in minutes('09:31', '09:59')]
        sh = pre_buy.fuel_shadow(frame(rows), self.T, True)
        self.assertEqual(sh['burst_age_min'], 40.0)
        self.assertFalse(sh['full_size_after_peak'])

    def test_no_look_ahead(self):
        """Bars at or after the decision (the forming minute, later minutes) never change a field."""
        rows = burst_day()
        before = pre_buy.fuel_shadow(frame(rows), self.T, True)
        future = rows + [('10:00', 12, 30, 11, 25, 10 ** 7)] + \
            [(t, 25, 40, 1, 2, 10 ** 6) for t in minutes('10:01', '10:30')]
        self.assertEqual(pre_buy.fuel_shadow(frame(future), self.T, True), before)
        # 30 s into the 10:00 minute: its bar is still forming and is left out
        mid = pre_buy.fuel_shadow(frame(future), self.T + pd.Timedelta(seconds=30), True)
        self.assertEqual({k: mid[k] for k in ('vwap_ext_gt8', 'vwap_ext_pct', 'pct_under_peak',
                                              'full_size_after_peak')},
                         {k: before[k] for k in ('vwap_ext_gt8', 'vwap_ext_pct', 'pct_under_peak',
                                                 'full_size_after_peak')})
        # a burst bar that is still forming is not an onset
        flat = [(t, 10, 10, 10, 10, 1000) for t in minutes('04:00', '09:59')]
        sh = pre_buy.fuel_shadow(frame(flat + [('10:00', 10, 20, 10, 19, 10 ** 6)]),
                                 self.T + pd.Timedelta(seconds=59), True)
        self.assertEqual((sh['burst_age_min'], sh['vwap_ext_gt8']), (None, False))
        # bars from before 04:00 (yesterday's file, a bad merge) never count
        early = [('03:30', 1, 1, 1, 1, 10 ** 7)] + rows
        self.assertEqual(pre_buy.fuel_shadow(frame(early), self.T, True), before)

    def test_fail_open(self):
        none = dict.fromkeys(KEYS)
        self.assertEqual(pre_buy.fuel_shadow(None, self.T, True), none)
        self.assertEqual(pre_buy.fuel_shadow(pd.DataFrame(), self.T, True), none)
        self.assertEqual(pre_buy.fuel_shadow(frame(burst_day()[:4]), self.T, True), none)        # 4 bars
        zero = [(t, 10, 10, 10, 10, 0) for t in minutes('04:00', '09:59')]
        self.assertEqual(pre_buy.fuel_shadow(frame(zero), self.T, True), none)                   # no volume
        self.assertEqual(pre_buy.fuel_shadow(pd.DataFrame({'x': [1]}), self.T, True), none)      # bad frame
        self.assertEqual(pre_buy.fuel_shadow(frame(burst_day()), 'not a time', True), none)
        # the night: the day's last bar is hours old
        self.assertEqual(pre_buy.fuel_shadow(frame(burst_day()), pd.Timestamp(f"{DAY} 21:00"), True, 15), none)
        self.assertNotEqual(pre_buy.fuel_shadow(frame(burst_day()), self.T, True, 15), none)


def cache_bars(trader, rows, symbol='RUN'):
    """The rows into the trader's bar cache (Alpaca dicts, UTC; DAY is EDT)."""
    bars = [{'t': (pd.Timestamp(f"{DAY} {t}").tz_localize('America/New_York').tz_convert('UTC')
                   .strftime('%Y-%m-%dT%H:%M:%SZ')), 'o': o, 'h': h, 'l': lo, 'c': c, 'v': v}
            for t, o, h, lo, c, v in rows]
    bar_cache.put(trader._cache_dir(), str(DAY), symbol, bars)


class TraderShadowTests(unittest.TestCase):
    """On the entry line of every path, and never a refusal: the same orders whatever the fields say."""

    def run_entry(self, rows=None, patch=None, settings=None, **over):
        h = Harness([plan_row(**over)], settings=settings or v1_settings())
        try:
            if rows:
                cache_bars(h.trader(at(10, 0)), rows)
            if patch is not None:
                with mock.patch.object(pre_buy, 'fuel_shadow', patch):
                    out = h.trader(at(10, 0)).cycle()
            else:
                out = h.trader(at(10, 0)).cycle()
            recs = h.trader(at(10, 1)).ledger.records
            places = [c for c in h.broker.calls if c[0] == 'place']
            return out, recs, places
        finally:
            h.close()

    @staticmethod
    def entry_line(recs, ticker='RUN'):
        return [r for r in recs if r['event'] == 'entry_levels' and r['ticker'] == ticker][-1]

    def test_recorded_on_the_entry_line(self):
        out, recs, _p = self.run_entry(burst_day())
        self.assertIn('entered RUN (full', out)
        sh = self.entry_line(recs)['shadow']
        self.assertTrue(KEYS <= set(sh))
        self.assertTrue(sh['vwap_ext_gt8'])
        self.assertTrue(sh['full_size_after_peak'])
        self.assertEqual(sh['burst_age_min'], 40.0)
        self.assertFalse([r for r in recs if r['event'] == 'refused'])

    def test_scale_in_is_not_full_size(self):
        out, recs, _p = self.run_entry(burst_day(), Entry_Style='Scale in')
        self.assertIn('entered RUN (scale_in', out)
        sh = self.entry_line(recs)['shadow']
        self.assertTrue(sh['vwap_ext_gt8'])
        self.assertFalse(sh['full_size_after_peak'])

    def test_missing_bars_fail_open(self):
        out, recs, _p = self.run_entry()
        self.assertIn('entered RUN', out)
        self.assertEqual({k: self.entry_line(recs)['shadow'][k] for k in KEYS}, dict.fromkeys(KEYS))

    def test_never_blocks(self):
        """Flagged, unflagged or failing: the same orders, never a refusal."""
        base_out, _r, base = self.run_entry(burst_day())
        flagged = lambda *a, **k: {**dict.fromkeys(KEYS), 'vwap_ext_gt8': True, 'full_size_after_peak': True}  # noqa
        clean = lambda *a, **k: {**dict.fromkeys(KEYS), 'vwap_ext_gt8': False, 'full_size_after_peak': False}  # noqa

        def boom(*a, **k):
            raise RuntimeError('bad bars')
        for patch in (flagged, clean, boom):
            out, recs, places = self.run_entry(burst_day(), patch=patch)
            self.assertEqual(out, base_out)
            self.assertEqual(places, base)
            self.assertFalse([r for r in recs if r['event'] == 'refused'])
        self.assertEqual({k: self.entry_line(recs)['shadow'][k] for k in KEYS}, dict.fromkeys(KEYS))   # boom


class JournalShadowTests(unittest.TestCase):
    """scorecard.json 'shadow': each field daily and to date - n flagged, % of the flagged that lost, P&L flagged
    vs unflagged."""

    D1, D2 = '2026-10-30', '2026-11-02'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / 'data'
        self.out = self.data / 'out'
        # DEV's root ($OSA_DEV_DATA, 12/04/2026: its cores/ and the scorer's only place to write): the scratch root
        _dev = mock.patch.dict(os.environ, {'OSA_DEV_DATA': str(self.data)})
        _dev.start()
        self.addCleanup(_dev.stop)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def trip(day, tk, buy, sell, qty, shadow, event='entry_levels'):
        cid = lambda leg: f"osa{day.replace('-', '')[2:]}{tk}{leg}"   # noqa: E731
        p = lambda t, leg, side, px, purpose: {   # noqa: E731
            'time': f"{day}T{t}", 'event': 'placed', 'intent': {
                'ticker': tk, 'leg': leg, 'side': side, 'order_type': 'LIMIT', 'quantity': qty,
                'client_order_id': cid(leg), 'limit_price': px, 'purpose': purpose, 'session': 'ALL'},
            'order_id': f"o{tk}{leg}"}
        f = lambda t, leg, px: {'time': f"{day}T{t}", 'event': 'status', 'client_order_id': cid(leg),   # noqa: E731
                                'ticker': tk, 'status': 'FILLED', 'filled_qty': qty, 'filled_price': px}
        line = {'time': f"{day}T09:34:00", 'event': event, 'ticker': tk, 'levels': {'Buy_Start': buy}}
        if shadow is not None:
            line['shadow'] = shadow
        out = [line, p('09:35:00', 'b1', 'BUY', buy, 'entry'), f('09:35:30', 'b1', buy)]
        if sell is not None:
            out += [p('09:36:00', 'x1t', 'SELL', sell, 'exit'), f('10:00:00', 'x1t', sell)]
        return out

    def write(self, rel, lines):
        path = self.data / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join(json.dumps(x) + '\n' for x in lines))

    def test_scorecard(self):
        flag = {'vwap_ext_gt8': True, 'full_size_after_peak': True, 'vwap_ext_pct': 12.0}
        half = {'vwap_ext_gt8': False, 'full_size_after_peak': True}
        clean = {'vwap_ext_gt8': False, 'full_size_after_peak': False}
        unknown = dict.fromkeys(pre_buy.FUEL_KEYS)
        d1, d2 = self.D1, self.D2
        self.write(f"trading/webull/paper/{d1}.jsonl",
                   self.trip(d1, 'AAA', 10, 9, 100, flag) +          # flagged loser   -100
                   self.trip(d1, 'BBB', 10, 11, 100, clean) +        # clean winner    +100
                   self.trip(d1, 'OLD', 10, 9, 100, None))           # before the fields: left out
        self.write(f"trading/webull/paper/{d2}.jsonl",
                   self.trip(d2, 'CCC', 5, 6, 100, flag) +           # flagged winner  +100
                   self.trip(d2, 'DDD', 5, 4, 100, half) +           # B only, loser   -100
                   self.trip(d2, 'EEE', 5, 4, 100, unknown) +        # no bars: unknown
                   self.trip(d2, 'OPN', 5, None, 100, flag))         # still open
        self.write(f"cores/dev1/trading/webull/virtual/{d2}.jsonl", self.trip(d2, 'FFF', 2, 1, 100, flag))
        self.write(f"trading/webull/paper/night/{d1}.jsonl",
                   self.trip(d1, 'NIT', 4, 3, 100, clean, event='news_entry'))   # night: news_entry line
        card = journal.run(d1, d2, self.data, self.out, fetch=lambda *a, **k: {}, log=lambda *_: None,
                           today='2026-11-03')
        saved = json.loads((self.out / 'scorecard.json').read_text())
        self.assertEqual(saved['shadow'], json.loads(json.dumps(card['shadow'])))
        by = {f['field']: f for f in card['shadow']['fields']}
        self.assertEqual(list(by)[:2], ['vwap_ext_gt8', 'full_size_after_peak'])   # then the depth fields
        a = by['vwap_ext_gt8']['to_date']
        # closed and known: AAA BBB NIT CCC DDD FFF = 6; flagged AAA CCC FFF (2 lost)
        self.assertEqual((a['trips'], a['flagged'], a['flagged_lost'], a['flagged_lost_pct']), (6, 3, 2, 66.7))
        self.assertEqual((a['pnl_flagged'], a['pnl_unflagged']), (-100.0, -100.0))   # -100+100-100 | +100-100-100
        self.assertEqual((a['unflagged'], a['unflagged_lost_pct'], a['open'], a['unknown']), (3, 66.7, 1, 1))
        b = by['full_size_after_peak']['to_date']
        self.assertEqual((b['flagged'], b['flagged_lost'], b['pnl_flagged'], b['pnl_unflagged']),
                         (4, 3, -200.0, 0.0))
        day1 = by['vwap_ext_gt8']['days'][d1]
        self.assertEqual((day1['flagged'], day1['flagged_lost_pct'], day1['pnl_flagged'], day1['pnl_unflagged']),
                         (1, 100.0, -100.0, 0.0))
        day2 = by['vwap_ext_gt8']['days'][d2]
        self.assertEqual((day2['flagged'], day2['flagged_lost'], day2['pnl_flagged']), (2, 1, 0.0))
        # each core's own
        g = {f['field']: f for f in card['groups']['dev1']['shadow']['fields']}
        self.assertEqual(g['vwap_ext_gt8']['to_date']['flagged'], 1)
        prod = {f['field']: f for f in card['groups']['production']['shadow']['fields']}
        self.assertEqual(prod['vwap_ext_gt8']['to_date']['flagged'], 2)
        # never a rule: no refusals, no rule rows
        self.assertEqual(card['rules'], [])


if __name__ == '__main__':
    unittest.main()
