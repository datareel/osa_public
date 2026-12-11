# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Live model params (model_params.py): the defaults are today's rules, a file changes the score, a bad file is
refused; the SIP manager asks for a run when the file changes; the trader manager runs a cycle on a settings edit."""

import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import model_params, signals  # noqa: E402
from osa_sip.config import Settings  # noqa: E402


class Params(unittest.TestCase):
    def test_defaults_and_ranges(self):
        self.assertEqual(model_params.load({}), model_params.DEFAULTS)
        p = model_params.load({'volume_steps': [[5, 30.0], [2, 10]], 'stop_atr': 2.0, 'catalyst_news': 7})
        self.assertEqual((p['volume_steps'], p['stop_atr'], p['catalyst_news']), ([[5, 30], [2, 10]], 2, 7))
        for bad in ({'stop_atr': 50}, {'volume_steps': [[1, 5], [2, 3]]}, {'direction_votes': 2.5}, {'sar_fresh': 'x'}):
            with self.assertRaises(ValueError):
                model_params.load(bad)

    def test_file_read_and_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / 'params.json'
            self.assertEqual(model_params.read(path=f)['params'], model_params.DEFAULTS)     # no file: defaults
            f.write_text(json.dumps({'version': 3, 'catalyst_tagged': 12}))
            r = model_params.read(path=f)
            self.assertEqual((r['version'], r['params']['catalyst_tagged'], r['error']), (3, 12, ''))
            f.write_text(json.dumps({'catalyst_tagged': 500}))
            r = model_params.read(path=f)
            self.assertTrue(r['error'])
            self.assertEqual(r['params'], model_params.DEFAULTS)

    def test_score_uses_them(self):
        m = {'Direction': 'Bullish', 'Direction_Score': 3, 'Change': 0.05, 'Gap': 0.0, 'SAR_Trend': 1, 'SAR_Flip_Bars': 2,
             'MACD_Hist': 0.1, 'MACD_Hist_Prev': 0.05, 'MACD_Cross_Bars': 10, 'ADX_14': 30, 'Vote_DI': 1,
             'Breakout': 'Up', 'Close': 10, 'High_20': 10, 'Low_20': 8, 'Short_Percent_Of_Float': 0.25,
             'Float_Shares': 5e6, 'Tagged_News_Count': 1, 'News_Count': 2, 'RVOL': 4.5, 'ATR_Pct': 0.07}
        base = signals.score(m, Settings())
        changed = signals.score(m, Settings(model_params=model_params.load({'catalyst_tagged': 20, 'sar_fresh': 1})))
        self.assertEqual(changed['Score_Catalyst'] - base['Score_Catalyst'], 10)
        self.assertEqual(changed['Score_SAR'], 1)
        self.assertEqual(changed['SIP_Score'] - base['SIP_Score'], 10 - 9)


class SipBlock(unittest.TestCase):
    def test_day_trade_rules_from_the_sip_block(self):
        from osa_sip import daytrade
        row = {'Runup_P70': 0.10, 'RVOL': 3.5, 'Tagged_News_Count': 1, 'News_Count': 2, 'Close_Location': 0.9,
               'Side': 'Long', 'Setup_Score': 20, 'Float_Shares': 5e6, 'Short_Percent_Of_Float': 0.2,
               'Reference_Price': 4.0, 'RSI_14': 82, 'Direction': 'Bullish'}
        try:
            daytrade.use(Settings())
            base = daytrade.score(row)
            self.assertEqual((base['DT_Move'], base['DT_Catalyst'], base['DT_Price'], base['DT_Penalty']), (20.0, 15, 10.0, 0.0))
            mp = model_params.load({'sip': {'dt_move_steps': [[0.09, 30]], 'dt_catalyst_tagged': 12,
                                            'dt_price_bands': [[1, 5, 4]], 'dt_rsi_overbought': 80}})
            daytrade.use(Settings(model_params=mp))
            s = daytrade.score(row)
            self.assertEqual((s['DT_Move'], s['DT_Catalyst'], s['DT_Price'], s['DT_Penalty']), (30.0, 12, 4.0, 8.0))
        finally:
            daytrade.use(Settings())
        with self.assertRaises(ValueError):
            model_params.load({'sip': {'dt_move_steps': [[0.01, 1], [0.05, 2]]}})

    def test_toxicity_is_a_note(self):
        """design rule 11/05: toxicity flags never lower the day trade score (sip.toxicity_scoring 'info'); AEHL's 33 points
        off (gap, dilution news, bearish trend) are 18 technical + 15 toxicity. 'penalty' is the old rule."""
        from osa_sip import daytrade
        row = {'Runup_P70': 0.10, 'RVOL': 3.5, 'Tagged_News_Count': 1, 'News_Count': 2, 'PM_Change': 0.9,
               'ADR_Pct': 0.2, 'Side': 'Long', 'Setup_Score': 20, 'Reference_Price': 4.0, 'Direction': 'Bearish',
               'Latest_News': 'AEHL announces $10 million registered direct offering'}
        self.assertEqual(model_params.SIP_DEFAULTS['toxicity_scoring'], 'info')
        try:
            daytrade.use(Settings())
            info = daytrade.score(row)
            daytrade.use(Settings(model_params={'sip': {'toxicity_scoring': 'penalty'}}))
            old = daytrade.score(row)
        finally:
            daytrade.use(Settings())
        self.assertEqual((info['DT_Penalty'], info['DT_Tox_Penalty']), (18.0, 15.0))
        self.assertEqual((old['DT_Penalty'], old['DT_Tox_Penalty']), (33.0, 15.0))
        self.assertEqual(info['Day_Trade_Score'] - old['Day_Trade_Score'], 15.0)
        self.assertEqual(info['Warnings'], old['Warnings'])
        self.assertEqual((info['Collapse_Risk'], old['Collapse_Risk']), ('High', 'High'))
        with self.assertRaises(ValueError):
            model_params.load({'sip': {'toxicity_scoring': 'off'}})


class OpenCarry(unittest.TestCase):
    """11/05: LABT was off every list at the 9:30 run (only the forming 9:30 bar) and back at 9:35: the pre-market
    gainer spots carry into a regular run until a regular bar is complete (daytrade.open_carry_move)."""

    def bars(self, last_minute):
        import pandas as pd
        idx = list(pd.date_range('2026-11-04 15:50', '2026-11-04 15:55', freq='5min', tz='America/New_York'))
        idx += list(pd.date_range('2026-11-05 08:00', f'2026-11-05 {last_minute}', freq='5min', tz='America/New_York'))
        close = [1.0, 1.0] + [1.5] * (len(idx) - 2)
        return pd.DataFrame({'Open': close, 'High': close, 'Low': close, 'Close': close, 'Volume': 1.0}, index=idx)

    def test_carry_until_a_regular_bar_is_complete(self):
        import datetime
        from osa_sip import daytrade
        at = lambda h, m, s=0: datetime.datetime(2026, 11, 5, h, m, s)    # noqa: E731
        self.assertAlmostEqual(daytrade.open_carry_move(self.bars('09:30'), at(9, 30, 4)), 0.5)
        self.assertIsNone(daytrade.open_carry_move(self.bars('09:35'), at(9, 35, 2)))      # the 9:30 bar is complete
        self.assertIsNone(daytrade.open_carry_move(self.bars('09:25'), at(9, 20)))         # pre-market: not a carry
        self.assertTrue(model_params.SIP_DEFAULTS['open_gainer_carry'])
        with self.assertRaises(ValueError):
            model_params.load({'sip': {'open_gainer_carry': 'yes'}})


class ProvisionalBar(OpenCarry):
    """11/05: before the open LABT was scored on yesterday's daily bar (change -1.85 %, RVOL 0.18, RSI 17: score 36)
    while up 70 %+; a row whose daily bars end before today is scored again on today's bar so far."""

    def test_carry_until_a_regular_bar_is_complete(self):     # inherited: run once, in OpenCarry
        pass

    def test_provisional_bar_and_reanalyze(self):
        import datetime
        import numpy as np
        import pandas as pd
        from osa_sip import daytrade, pipeline
        bars = self.bars('09:00')
        bars.loc[bars.index[-1], 'High'] = 1.9
        pb = daytrade.provisional_bar(bars, datetime.datetime(2026, 11, 5, 9, 2))
        self.assertEqual(pb, {'date': '2026-11-05', 'o': 1.5, 'h': 1.9, 'l': 1.5, 'c': 1.5, 'v': 13.0})
        self.assertIsNone(daytrade.provisional_bar(bars, datetime.datetime(2026, 11, 6, 9, 2)))
        idx = pd.bdate_range(end='2026-11-04', periods=120, tz='America/New_York')
        close = np.linspace(2.0, 1.0, len(idx))
        daily = pd.DataFrame({'Open': close, 'High': close * 1.02, 'Low': close * 0.98, 'Close': close,
                              'Volume': 1e5}, index=idx)
        from osa_sip.catalysts import empty_catalysts
        pipeline.ANALYSIS_INPUTS['UNITX'] = (daily, {}, empty_catalysts())
        try:
            row = pipeline.reanalyze('UNITX', pb, Settings())
            self.assertEqual(row['As_Of'], '2026-11-05')
            self.assertAlmostEqual(row['Change'], 0.5)
            self.assertNotIn('Company', row)
            self.assertIsNone(pipeline.reanalyze('UNITX', dict(pb, date='2026-11-04'), Settings()))
        finally:
            pipeline.ANALYSIS_INPUTS.pop('UNITX', None)
        self.assertTrue(model_params.SIP_DEFAULTS['provisional_bar'])


class EtfSpots(unittest.TestCase):
    """11/05: SOXS +36 % in a semis crash never made the Day list: up to sip.etf_spots allowed 3x ETFs up at least
    sip.etf_spot_min_change hold a spot, the leg that is up, never cutting a held spot or a pick that moved more."""

    def test_etf_spots(self):
        import logging
        from types import SimpleNamespace
        from osa_sip import daytrade
        st = SimpleNamespace(daytrade_top=3, news_hot=True, news_hot_block_down=True)
        row = lambda t, sc, ch, **kw: {'Ticker': t, 'Day_Trade_Score': sc, 'Change': ch, 'Buy_Start': 1.0, **kw}  # noqa: E731
        runner, flat, held = row('RUN', 70, 0.80), row('FLAT', 50, 0.01), row('GAIN', 40, 0.30, Gainer_Slot=True)
        soxs, soxl, tiny = row('SOXS', 45, 0.36), row('SOXL', 60, -0.30), row('LABD', 30, 0.03)
        log = logging.getLogger('test')
        try:
            daytrade.use(Settings())
            self.assertEqual((model_params.SIP_DEFAULTS['etf_spots'], model_params.SIP_DEFAULTS['etf_spot_min_change']),
                             (2, 0.05))
            out = daytrade.hold_etf_slots([runner, flat, held], [runner, flat, held, soxs, soxl, tiny], 'Day_Trade_Score',
                                          st, log, 'day', 'regular', {'SOXS', 'SOXL', 'LABD'})
            self.assertEqual([r['Ticker'] for r in out], ['RUN', 'SOXS', 'GAIN'])     # FLAT (+1 %) out, not RUN or GAIN
            self.assertTrue(soxs.get('Etf_Slot'))
            self.assertFalse(soxl.get('Etf_Slot') or tiny.get('Etf_Slot'))           # down leg, under 5 %
            open_list = daytrade.hold_etf_slots([runner], [runner, soxs], 'Day_Trade_Score', st, log, 'day', 'regular',
                                                {'SOXS'})
            self.assertEqual([r['Ticker'] for r in open_list], ['RUN', 'SOXS'])        # an open spot
            daytrade.use(Settings(model_params={'sip': {'etf_spots': 0}}))
            self.assertEqual(daytrade.etf_spot_set(Settings()), set())
        finally:
            daytrade.use(Settings())


def _vwap_frames():
    import pandas as pd
    doc = json.loads((HERE / 'data' / 'premium_vwap_20261105.json').read_text())
    out = {}
    for sym, rows in doc['bars'].items():
        idx = pd.to_datetime([r[0] for r in rows], unit='s', utc=True).tz_convert('America/New_York')
        out[sym] = pd.DataFrame([r[1:] for r in rows], index=idx, columns=['Open', 'High', 'Low', 'Close', 'Volume'])
    return out


class PremiumSpots(unittest.TestCase):
    """design rule 11/05: "if the runners are not making the chart look at premium stocks" - up to sip.premium_spots premium
    stocks after the other spots, never cutting a held spot or a pick that moved more; long only: a stock down on the
    day needs sip.premium_vwap_closes closes over VWAP, higher lows and a reclaim bar on rising volume."""

    def test_vwap_reclaim_1125(self):
        import datetime
        from zoneinfo import ZoneInfo
        from osa_sip import daytrade
        bars, et = _vwap_frames(), ZoneInfo('America/New_York')
        at = lambda h, m: datetime.datetime(2026, 11, 5, h, m, tzinfo=et)     # noqa: E731
        for sym in ('SOXL', 'ALAB', 'PLTR'):            # tagged VWAP at 11:25 and were rejected: refused
            for h, m in ((11, 25), (11, 30), (11, 35)):
                self.assertTrue(daytrade.vwap_reclaim(bars[sym], 'regular', at(h, m), 2), (sym, h, m))
        self.assertEqual(daytrade.vwap_reclaim(bars['AMD'], 'regular', at(11, 30), 2), 'reclaim bar volume not rising')
        self.assertEqual(daytrade.vwap_reclaim(bars['AMD'], 'regular', at(11, 35), 2), 'no higher lows')
        self.assertEqual(daytrade.vwap_reclaim(bars['MU'], 'regular', at(11, 25), 2), '1 of 2 closes above VWAP')

    def test_premium_spots(self):
        import logging
        from types import SimpleNamespace
        from osa_sip import daytrade
        st = SimpleNamespace(daytrade_top=3, news_hot=True, news_hot_block_down=True)
        row = lambda t, sc, ch, **kw: {'Ticker': t, 'Day_Trade_Score': sc, 'Change': ch, 'Buy_Start': 100.0,  # noqa: E731
                                       'Sell_Target_1': 101.0, **kw}
        runner, flat, held = row('RUN', 70, 0.80), row('FLAT', 50, -0.02), row('GAIN', 40, 0.30, Gainer_Slot=True)
        pltr = row('PLTR', 30, 0.03, _premium=True, Sell_Target_1=104.0)
        nvda = row('NVDA', 35, 0.01, _premium=True)
        alab = row('ALAB', 60, -0.19, _premium=True)            # down on the day, no bars: no reclaim
        log = logging.getLogger('test')
        try:
            daytrade.use(Settings())
            out = daytrade.hold_premium_slots([runner, flat, held], [runner, flat, held, pltr, nvda, alab],
                                              'Day_Trade_Score', st, log, 'day', 'regular', None)
            self.assertEqual([r['Ticker'] for r in out], ['RUN', 'GAIN', 'PLTR'])     # FLAT (-2 %) out, not RUN or GAIN
            self.assertTrue(pltr.get('Premium_Slot'))
            self.assertFalse(nvda.get('Premium_Slot') or alab.get('Premium_Slot'))     # no weaker spot; down, no reclaim
            self.assertEqual(daytrade.premium_rank(pltr, 'Day_Trade_Score'), 30 + 5 * 4.0)
            daytrade.use(Settings(model_params={'sip': {'premium_spots': 0}}))
            self.assertEqual(daytrade.hold_premium_slots([runner], [runner, nvda], 'Day_Trade_Score', st, log, 'day',
                                                         'regular', None), [runner])
        finally:
            daytrade.use(Settings())

    @staticmethod
    def _reclaim_bars(closes, vols, base=200.0):
        """Yesterday's regular session flat at `base`, today's 5 minute bars from 9:30 with these closes / volumes
        (each bar's low 0.3 under its close, high 0.3 over)."""
        import pandas as pd
        y = pd.date_range('2026-11-05 09:30', '2026-11-05 15:55', freq='5min', tz='America/New_York')
        t = pd.date_range('2026-11-06 09:30', periods=len(closes), freq='5min', tz='America/New_York')
        c = [base] * len(y) + list(closes)
        return pd.DataFrame({'Open': c, 'High': [x + 0.3 for x in c], 'Low': [x - 0.3 for x in c], 'Close': c,
                             'Volume': [1e5] * len(y) + list(vols)}, index=y.append(t))

    def _premium_row(self, ticker, closes, vols, **kw):
        row = {'Ticker': ticker, '_premium': True, 'Change': 0.06, 'Reference_Price': closes[-1], 'Close': closes[-1],
               'ATR_14': 9.0, 'Dip_P40': 0.01, 'Dip_P75': 0.02, 'Dip_P90': 0.03, 'Runup_P50': 0.03, 'Runup_P70': 0.045,
               'Runup_P85': 0.06, 'Runup_P95': 0.08, 'Day_Trade_Score': 20.0, 'Direction': 'Bearish',
               'Collapse_Risk': 'High', 'Buy_Start': 1.0, 'Sell_Target_1': 2.0}
        row.update(kw)
        row['_bars'] = self._reclaim_bars(closes, vols)
        return row

    # dips under the VWAP, reclaims on rising volume (bar 6), then two closes over it with rising lows
    CLOSES = [201.0, 200.0, 199.0, 198.0, 197.5, 197.6, 200.8, 202.4, 203.9]
    VOLS = [9e5, 8e5, 7e5, 6e5, 5e5, 4e5, 9e5, 8e5, 7e5]

    def test_premium_long_check(self):
        import datetime
        import math
        from zoneinfo import ZoneInfo
        from osa_sip import daytrade
        now = datetime.datetime(2026, 11, 6, 10, 20, tzinfo=ZoneInfo('America/New_York'))   # all 9 bars finished
        try:
            daytrade.use(Settings())
            self.assertEqual((model_params.SIP_DEFAULTS['premium_spots_reserved'],
                              model_params.SIP_DEFAULTS['premium_min_room_usd'],
                              model_params.SIP_DEFAULTS['premium_stop_atr'],
                              model_params.SIP_DEFAULTS['premium_stop_daily_atr']), (2, 4.0, 0.5, 0.25))
            row = self._premium_row('AMD', self.CLOSES, self.VOLS)
            why, lv = daytrade.premium_long(row, 'regular', now, True)
            self.assertEqual(why, '')
            vwap = sum((c + 0.3 + c - 0.3 + c) / 3 * v for c, v in zip(self.CLOSES, self.VOLS)) / sum(self.VOLS)
            plan = daytrade.plan(dict(row, Reference_Price=self.CLOSES[-1]))
            self.assertEqual(lv['Buy_Start'], round(min(self.CLOSES[-1], max(plan['Buy_Start'], vwap)), 2))
            self.assertEqual(lv['Sell_Target_1'], plan['Sell_Target_1'])          # the same plan code's targets
            self.assertGreaterEqual(lv['Sell_Target_1'] - lv['Buy_Start'], 4.0)
            higher_low = self.CLOSES[-2] - 0.3
            self.assertLess(lv['Stop_Exit'], higher_low - 0.25)                   # not just under the low
            self.assertLessEqual(lv['Stop_Exit'], round(higher_low - 0.25 * 9.0, 2))   # at least 0.25 daily ATR
            self.assertGreaterEqual(abs(lv['Stop_Exit'] - math.floor(lv['Stop_Exit'] * 2 + 0.5) / 2), 0.05)  # no round $
            self.assertTrue(lv['Stop_Exit'] < lv['Add_Price'] < lv['Buy_Start'])
            # refusals: down on the day, no reclaim yet (one close over VWAP), lower lows, too little room to T1
            self.assertEqual(daytrade.premium_long(dict(row, Change=-0.01), 'regular', now, True)[0],
                             'not up this session')
            early = now - datetime.timedelta(minutes=15)          # 7 bars finished
            self.assertEqual(daytrade.premium_long(row, 'regular', early, True)[0], '1 of 2 closes above VWAP')
            lows = self._premium_row('MU', self.CLOSES[:-1] + [202.0], self.VOLS)
            self.assertEqual(daytrade.premium_long(lows, 'regular', now, True)[0], 'no higher lows')
            tight = self._premium_row('PLTR', self.CLOSES, self.VOLS, Runup_P50=0.001, ATR_14=1.0)
            self.assertIn('Target 1', daytrade.premium_long(tight, 'regular', now, True)[0])
            # the stop off a round number: a higher low that puts the stop on a half dollar moves 7 cents under it
            for shift in [x / 100 for x in range(0, 60, 3)]:
                closes = [c + shift for c in self.CLOSES]
                why, lv = daytrade.premium_long(self._premium_row('NVDA', closes, self.VOLS), 'regular', now, True)
                if not why:
                    s = lv['Stop_Exit']
                    self.assertGreaterEqual(round(abs(s - math.floor(s * 2 + 0.5) / 2), 2), 0.05, s)
        finally:
            daytrade.use(Settings())

    def test_premium_reserved_spots(self):
        import datetime
        import logging
        from types import SimpleNamespace
        from zoneinfo import ZoneInfo
        from osa_sip import daytrade
        now = datetime.datetime(2026, 11, 6, 10, 20, tzinfo=ZoneInfo('America/New_York'))
        st = SimpleNamespace(daytrade_top=3, news_hot=True, news_hot_block_down=True)
        row = lambda t, sc, ch, **kw: {'Ticker': t, 'Day_Trade_Score': sc, 'Change': ch, 'Buy_Start': 2.0,  # noqa: E731
                                       'Sell_Target_1': 2.2, **kw}
        log = logging.getLogger('test')
        try:
            daytrade.use(Settings())
            runs = lambda: [row('RUN1', 70, 0.80), row('RUN2', 60, 0.50), row('GAIN', 40, 0.30, Gainer_Slot=True)]  # noqa: E731
            amd = self._premium_row('AMD', self.CLOSES, self.VOLS)       # failed the gate (bearish daily): not a candidate
            keep = runs()
            out = daytrade.hold_premium_slots(list(keep), keep, 'Day_Trade_Score', st, log, 'day', 'regular', now,
                                              ungated=keep + [amd])
            self.assertEqual([r['Ticker'] for r in out], ['RUN1', 'GAIN', 'AMD'])     # RUN2 out (+50 %): reserved
            self.assertTrue(amd['Premium_Slot'])
            self.assertIn(daytrade.PREMIUM_NOTE, amd['Warnings'])
            self.assertGreater(amd['Buy_Start'], 100)                                    # the premium plan
            self.assertTrue(out[1].get('Gainer_Slot'))                                   # a held spot stays
            # two reserved spots at most: a third qualifying name takes no place from a runner that moved more
            keep = runs()
            p = [self._premium_row(t, self.CLOSES, self.VOLS) for t in ('AMD', 'MU', 'NVDA')]
            daytrade.use(Settings(model_params={'sip': {'premium_spots': 3}}))
            out = daytrade.hold_premium_slots(list(keep), keep, 'Day_Trade_Score', st, log, 'day', 'regular', now,
                                              ungated=keep + p)
            self.assertEqual(sorted(r['Ticker'] for r in out), ['AMD', 'GAIN', 'MU'])
            # the after-hours list keeps the old rule; premium_spots_reserved 0 is the old rule everywhere
            for label, mp in (('post', {}), ('day', {'premium_spots_reserved': 0})):
                daytrade.use(Settings(model_params={'sip': mp}))
                keep, amd = runs(), self._premium_row('AMD', self.CLOSES, self.VOLS)
                out = daytrade.hold_premium_slots(list(keep), keep, 'Day_Trade_Score', st, log, label, 'regular', now,
                                                  ungated=keep + [amd])
                self.assertEqual([r['Ticker'] for r in out], ['RUN1', 'RUN2', 'GAIN'], label)
                self.assertNotIn('Premium_Slot', amd)
            with self.assertRaises(ValueError):
                model_params.load({'sip': {'premium_spots_reserved': 11}})
        finally:
            daytrade.use(Settings())

    def test_premium_regime(self):
        """design rule 11/06: the 11/04 replay stopped every premium listing on a down day: the premium long check and the
        reserved spots run only when SPY is over its VWAP, the premium breadth is at least sip.premium_regime_breadth
        and it is no crash day (or the crowded group reclaimed its VWAP); sip.premium_regime 'off' rolls it back."""
        import datetime
        import logging
        from types import SimpleNamespace
        from zoneinfo import ZoneInfo
        from osa_sip import daytrade
        now = datetime.datetime(2026, 11, 6, 10, 20, tzinfo=ZoneInfo('America/New_York'))
        up = [100.2, 100.4, 100.3, 100.6, 100.8, 100.9, 101.1, 101.2, 101.4]
        down = [99.6, 99.2, 98.9, 98.6, 98.4, 98.2, 98.0, 97.9, 97.7]           # -2.3 %, a fresh low every bar
        vol = [1e5] * 9
        bars = lambda closes: self._reclaim_bars(closes, vol, base=100.0)        # noqa: E731
        prem = lambda t, closes: {'Ticker': t, '_premium': True, '_bars': bars(closes)}   # noqa: E731
        good = [prem('AMD', up), prem('NVDA', up), prem('MU', up), prem('PLTR', down)]
        try:
            daytrade.use(Settings())
            self.assertEqual(model_params.SIP_DEFAULTS['premium_regime'], 'on')
            g = daytrade.premium_regime({'SPY': bars(up), 'QQQ': bars(up)}, good, 'regular', now)
            self.assertTrue(g['allowed'], g['text'])
            self.assertIn('breadth 3/4', g['text'])
            # SPY under its VWAP; no SPY bars; breadth under 0.5
            self.assertFalse(daytrade.premium_regime({'SPY': bars(down)}, good, 'regular', now)['allowed'])
            self.assertIn('SPY no bars', daytrade.premium_regime({}, good, 'regular', now)['text'])
            weak = [prem('AMD', up), prem('NVDA', down), prem('MU', down)]
            self.assertFalse(daytrade.premium_regime({'SPY': bars(up)}, weak, 'regular', now)['allowed'])
            # a crash day: SPY -2.3 % (and the crowded group at fresh lows together)
            g = daytrade.premium_regime({'SPY': bars(down), 'SOXX': bars(down)},
                                        [prem('AMD', down), prem('NVDA', down), prem('MU', down)], 'regular', now)
            self.assertIn('crash SPY+sync lows', g['text'])
            self.assertFalse(g['allowed'])
            # the regime blocks the reserved spots; 'off' does not (the reading is still there)
            st = SimpleNamespace(daytrade_top=3, news_hot=True, news_hot_block_down=True)
            amd = self._premium_row('AMD', self.CLOSES, self.VOLS)
            keep = [{'Ticker': 'RUN', 'Day_Trade_Score': 70, 'Change': 0.8, 'Buy_Start': 2.0}]
            out = daytrade.hold_premium_slots(list(keep), keep, 'Day_Trade_Score', st, logging.getLogger('t'), 'day',
                                              'regular', now, ungated=keep + [amd], regime=g)
            self.assertEqual(out, keep)
            daytrade.use(Settings(model_params={'sip': {'premium_regime': 'off'}}))
            g = daytrade.premium_regime({'SPY': bars(down)}, good, 'regular', now)
            self.assertTrue(g['allowed'])
            self.assertTrue(g['text'].startswith('off allowed (fail)'))
            out = daytrade.hold_premium_slots(list(keep), keep, 'Day_Trade_Score', st, logging.getLogger('t'), 'day',
                                              'regular', now, ungated=keep + [amd], regime=g)
            self.assertEqual([r['Ticker'] for r in out], ['RUN', 'AMD'])
            with self.assertRaises(ValueError):
                model_params.load({'sip': {'premium_regime': 'maybe'}})
            # design rule 11/06: SPY up on the day OR over its VWAP (sip.premium_regime_spy 'up_or_vwap'); 'vwap' the old test
            fade = [100.9, 101.4, 101.2, 100.9, 100.8, 100.7, 100.6, 100.6, 100.5]   # +0.5 %, under its VWAP
            daytrade.use(Settings())
            self.assertTrue(daytrade.premium_regime({'SPY': bars(fade)}, good, 'regular', now)['allowed'])
            daytrade.use(Settings(model_params={'sip': {'premium_regime_spy': 'vwap'}}))
            self.assertFalse(daytrade.premium_regime({'SPY': bars(fade)}, good, 'regular', now)['allowed'])
            # no reserved spots before sip.premium_start (09:45 US Eastern; '' = any time)
            daytrade.use(Settings())
            early = datetime.datetime(2026, 11, 6, 9, 40, tzinfo=ZoneInfo('America/New_York'))
            self.assertFalse(daytrade.premium_open(early))
            self.assertTrue(daytrade.premium_open(early + datetime.timedelta(minutes=5)))
            self.assertTrue(daytrade.premium_open(datetime.datetime(2026, 11, 6, 9, 45)))     # naive = US Eastern
            amd2 = self._premium_row('AMD', self.CLOSES, self.VOLS)
            self.assertEqual(daytrade.hold_premium_slots(list(keep), keep, 'Day_Trade_Score', st, logging.getLogger('t'),
                                                         'day', 'regular', early, ungated=keep + [amd2]), keep)
            daytrade.use(Settings(model_params={'sip': {'premium_start': ''}}))
            self.assertTrue(daytrade.premium_open(early))
            for bad in ('9:45', '25:00', 945):
                with self.assertRaises(ValueError):
                    model_params.load({'sip': {'premium_start': bad}})
        finally:
            daytrade.use(Settings())

    def test_price_tier(self):
        import logging
        from osa_sip import daytrade
        log = logging.getLogger('test')
        rows = [{'Ticker': 'CHEAP', 'Reference_Price': 9.5}, {'Ticker': 'MID', 'Reference_Price': 14.0},
                {'Ticker': 'NVDA', 'Reference_Price': 182.0, '_premium': True}, {'Ticker': 'SOXS', 'Reference_Price': 30.0},
                {'Ticker': 'NOPX'}]
        try:
            daytrade.use(Settings())
            self.assertEqual((model_params.SIP_DEFAULTS['price_tier_max'], model_params.SIP_DEFAULTS['price_tier_sessions']),
                             (10.0, 'all'))
            for phase in ('pre', 'regular', 'post'):
                self.assertEqual([r['Ticker'] for r in daytrade.drop_tier(rows, phase, {'SOXS'}, log, phase)],
                                 ['CHEAP', 'NVDA', 'SOXS', 'NOPX'])
            daytrade.use(Settings(model_params={'sip': {'price_tier_sessions': 'pre'}}))
            self.assertEqual(len(daytrade.drop_tier(rows, 'regular', {'SOXS'}, log, 'day')), 5)
            self.assertEqual(len(daytrade.drop_tier(rows, 'pre', {'SOXS'}, log, 'day')), 4)
            daytrade.use(Settings(model_params={'sip': {'price_tier_max': 0}}))
            self.assertEqual(len(daytrade.drop_tier(rows, 'pre', set(), log, 'day')), 5)
            with self.assertRaises(ValueError):
                model_params.load({'sip': {'price_tier_sessions': 'night'}})
            # the exempt spots (design rule 11/05 option 1): gainer, news, etf, pick by default; 'etf' off tiers the ETFs too
            self.assertEqual(daytrade.tier_exempt(), {'gainer', 'news', 'etf', 'pick'})
            self.assertEqual(model_params.load({'sip': {'price_tier_exempt': ' news, pick '}})['sip']['price_tier_exempt'],
                             'news,pick')
            with self.assertRaises(ValueError):
                model_params.load({'sip': {'price_tier_exempt': 'gainer,runner'}})
            daytrade.use(Settings(model_params={'sip': {'price_tier_exempt': 'gainer'}}))
            self.assertEqual([r['Ticker'] for r in daytrade.drop_tier(rows, 'regular', {'SOXS'}, log, 'day')],
                             ['CHEAP', 'NVDA', 'NOPX'])
            self.assertEqual(daytrade.tier_pick('news', rows, rows[:1]), rows[:1])
            self.assertEqual(daytrade.tier_pick('gainer', rows, rows[:1]), rows)
            # the row exemption: a gainers screen row / up news hot pick / hot pick passes in every session
            daytrade.use(Settings())
            run = [{'Ticker': 'AEHL', 'Reference_Price': 11.66, 'Gainer_Change': 0.5},
                   {'Ticker': 'NEWS', 'Reference_Price': 30.0, 'News_Hot_Rating': 'explode'},
                   {'Ticker': 'PICK', 'Reference_Price': 25.0, 'Pick_Source': 'manual:personal'},
                   {'Ticker': 'DOWN', 'Reference_Price': 30.0, 'News_Hot_Rating': 'down_lot'}]
            self.assertEqual([r['Ticker'] for r in daytrade.drop_tier(run, 'regular', set(), log, 'day')],
                             ['AEHL', 'NEWS', 'PICK'])
            daytrade.use(Settings(model_params={'sip': {'price_tier_exempt': 'news'}}))
            self.assertEqual([r['Ticker'] for r in daytrade.drop_tier(run, 'regular', set(), log, 'day')], ['NEWS'])
        finally:
            daytrade.use(Settings())


class PremiumList(unittest.TestCase):
    """The nightly premium list (premium_policy.py) and how a run reads it."""

    def test_metrics_rank_and_file(self):
        import datetime
        import pandas as pd
        from osa_sip import premium_policy as pp
        p = pp.params(model_params.SIP_DEFAULTS)
        day = lambda c, rng, v: {'o': c, 'h': c + rng / 2, 'l': c - rng / 2, 'c': c, 'v': v, 'd': 'x'}   # noqa: E731
        bars = {'NVDA': [day(180, 7, 1.2e8)] * 30, 'SMCI': [day(26, 2.5, 4e7)] * 30, 'HOT': [day(50, 6, 2e7)] * 30,
                'THIN': [day(100, 8, 1e6)] * 30, 'NEW': [day(100, 8, 1e7)] * 5}
        m = pp.metrics(bars['NVDA'], 14, 20)
        self.assertAlmostEqual(m['atr_usd'], 7.0)
        self.assertAlmostEqual(m['dollar_volume'], 180 * 1.2e8)
        uni = pd.DataFrame([{'Ticker': 'HOT', 'Price': 50, 'ATR': 6, 'Avg_Volume': 2e7, 'Market_Cap': 9e9},
                            {'Ticker': 'THIN', 'Price': 100, 'ATR': 8, 'Avg_Volume': 1e6, 'Market_Cap': 9e9},
                            {'Ticker': 'SMALL', 'Price': 50, 'ATR': 6, 'Avg_Volume': 2e7, 'Market_Cap': 1e9}])
        cands = pp.candidates_for(dict(p, premium_seed=['NVDA', 'SMCI', 'NEW']), uni)
        self.assertEqual(list(cands), ['NVDA', 'SMCI', 'NEW', 'HOT'])
        now = datetime.datetime(2026, 11, 5, 20, 35, tzinfo=datetime.timezone.utc)
        doc = pp.build_file(bars, dict(p, premium_seed=['NVDA', 'SMCI', 'NEW']), now, cands)
        self.assertEqual(doc['selected'], ['NVDA', 'HOT'])                  # the passing seed first, then by ATR %
        self.assertIn('ATR $', doc['stocks']['SMCI']['why'])                # SMCI: $2.50 a day
        self.assertIn('sessions', doc['stocks']['NEW']['why'])
        with tempfile.TemporaryDirectory() as tmp:
            pp.write_file(doc, tmp)
            rec = pp.read_record(tmp, now + datetime.timedelta(hours=12))
            self.assertEqual((rec['selected'], rec['age_hours'], rec['error']), (['NVDA', 'HOT'], 12.0, ''))
            self.assertEqual(pp.listed(dict(p, premium_allowlist=['ARM'], premium_denylist=['HOT']), rec), ['NVDA', 'ARM'])
            stale = pp.read_record(tmp, now + datetime.timedelta(hours=100))
            self.assertEqual(pp.listed(p, stale), p['premium_seed'])          # stale: the seed list
            self.assertEqual(pp.read_record(Path(tmp) / 'none', now)['error'], 'missing')
        row = {'Ticker': 'X', 'Close': 50.0, 'ATR_14': 4.5, 'Avg_Volume_20': 2e7, 'Market_Cap': 5e9}
        self.assertTrue(pp.row_passes(row, p))
        self.assertFalse(pp.row_passes(dict(row, ATR_14=3.9), p))
        self.assertFalse(pp.row_passes(dict(row, Market_Cap=None), p))
        self.assertFalse(pp.row_passes(row, dict(p, premium_from_universe=False)))


class ManagerTrigger(unittest.TestCase):
    def test_a_changed_params_file_asks_for_a_run(self):
        from osa_sip import manager
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {'OSA_DEV_DATA': tmp}):     # DEV's engine folder (12/04/2026): tmp
            os.environ['OSAvar'] = tmp
            os.environ['OSA_SIP_ENGINE_CORE'] = 'unit'
            try:
                f = model_params.params_file()
                self.assertEqual(f, Path(tmp) / 'osa_core_engine' / 'unit' / 'params.json')
                f.parent.mkdir(parents=True)
                f.write_text('{}')

                class V:
                    paused = draining = False
                    request = None
                fake = type('M', (), {'view': V()})()
                manager.Manager.params_tick(fake)                    # the first look notes the file
                self.assertIsNone(fake.view.request)
                time.sleep(0.01)
                f.write_text(json.dumps({'catalyst_tagged': 12}))
                manager.Manager.params_tick(fake)
                self.assertEqual(fake.view.request['why'], 'model params changed')
                fake.view.request = None
                f.write_text(json.dumps({'catalyst_tagged': 999}))   # refused: no run
                manager.Manager.params_tick(fake)
                self.assertIsNone(fake.view.request)
            finally:
                os.environ.pop('OSAvar', None)
                os.environ.pop('OSA_SIP_ENGINE_CORE', None)


if __name__ == '__main__':
    unittest.main()
