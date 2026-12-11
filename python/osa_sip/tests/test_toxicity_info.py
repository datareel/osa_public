# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
toxicity_mode (broker/trader.py, design rule 11/05: "The toxic rule is for holding more than one day ... Not for trading
decisions"; "toxic need to used the decision to sell for a loss at the market close or after hours").
'info' (the default): a toxicity flag never refuses, sizes, blocks an add or changes an intraday exit - it is a
toxicity_shadow ledger line - and its one decision is the session end: a flagged position at a loss is sold
(toxic_loss_exit) instead of being carried into after hours, and the flatten notes it. 'gate': the old behavior.
Offline: python3 -m unittest tests.test_toxicity_info (python/osa_sip).
"""

import dataclasses
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip import tox_flags as T  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from osa_sip.broker.trader import Trader, _flags_in  # noqa: E402
from test_broker import Harness, at, plan_row, v1_settings  # noqa: E402
from test_tox_flags import NEWS, flagged_checker  # noqa: E402

LOCK = ('distressed_post_spike_lock (spike at 2026-10-21 08:15: no long or short for the rest of the day)',
        {'hard_flags': ['atm', 'distressed_post_spike_lock', 'china_small_cap'], 'toxicity': 100,
         'size_factor': 0.5, 'row': {'Toxicity': 100}})


class Base(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def tearDown(self):
        self.h.close()

    def settings(self, **over):
        self.h.settings = v1_settings(**{'max_total_exposure': 5000.0, 'toxicity_hard_flags': True, **over})

    def buys(self, when=None):
        return [r['intent']['ticker'] for r in self.h.trader(when or at(10, 5)).ledger.records
                if r['event'] == 'placed' and r['intent']['purpose'] == 'entry']

    def cycle(self, flagged=('NEWS', 'RUN'), when=at(10, 0)):
        with mock.patch.object(T, 'checker', return_value=flagged_checker(self.h.paths.data_dir / 'news', flagged)):
            self.h.trader(when).cycle()
        return self.h.trader(at(10, 5)).ledger.records


class EntryGate(Base):
    def test_default_is_info(self):
        self.assertEqual(TradeSettings().toxicity_mode, 'info')

    def test_day_trade_passes_with_a_shadow_line(self):
        self.h.write([plan_row(), plan_row(Ticker='NEWS', DT_Rank=2, **NEWS), plan_row(Ticker='OK', DT_Rank=3)])
        self.settings()
        recs = self.cycle()
        self.assertEqual(sorted(self.buys()), ['NEWS', 'OK', 'RUN'])
        self.assertFalse([r for r in recs if r['event'] == 'refused' and 'toxicity' in str(r.get('reason'))])
        sh = {r['ticker']: r for r in recs if r['event'] == 'toxicity_shadow'}
        for t in ('RUN', 'NEWS'):
            self.assertTrue(sh[t]['reason'].startswith('toxicity flag: '), sh[t])
            self.assertIn('late_filing', sh[t]['flags'])
            self.assertEqual(sh[t]['mode'], 'info')
        self.assertNotIn('OK', sh)
        n = len([r for r in recs if r['event'] == 'toxicity_shadow'])
        recs = self.cycle(when=at(10, 5))           # once per ticker, step and reason a day
        self.assertEqual(len([r for r in recs if r['event'] == 'toxicity_shadow']), n)

    def test_gate_restores_the_refusal(self):
        self.h.write([plan_row(), plan_row(Ticker='OK', DT_Rank=3)])
        self.settings(toxicity_mode='gate')
        recs = self.cycle()
        self.assertEqual(self.buys(), ['OK'])
        ref = [r for r in recs if r['event'] == 'refused' and r['ticker'] == 'RUN']
        self.assertTrue(ref and 'late_filing' in ref[0]['reason'] and ref[0]['step'] == 1, ref)
        self.assertFalse([r for r in recs if r['event'] == 'toxicity_shadow'])

    def test_spike_lock_and_size(self):
        """distressed_post_spike_lock is a step 1 toxicity flag: info never refuses or halves; gate does both."""
        self.settings()
        t = self.h.trader(at(9, 35))
        with mock.patch.object(Trader, '_tox_step1', return_value=LOCK), \
                mock.patch.object(Trader, '_mtf_gate', return_value=''), \
                mock.patch.object(Trader, '_score_mode', return_value=False):
            self.assertEqual(t._pre_buy('LABT', {}), '')
            self.assertEqual(t._tox_size_factor('LABT'), 1.0)
            sh = [r for r in t.ledger.records if r['event'] == 'toxicity_shadow']
            self.assertEqual(sh[0]['flags'], ['atm', 'distressed_post_spike_lock', 'china_small_cap'])
            self.assertEqual(sh[0]['step'], 1)
            t.settings = dataclasses.replace(t.settings, toxicity_mode='gate')
            t.__dict__.pop('_pre_memo', None)
            self.assertTrue(t._pre_buy('LABT', {}).startswith('step1 toxicity: hard flags atm, '
                                                             'distressed_post_spike_lock'))
            self.assertEqual(t._tox_size_factor('LABT'), 0.5)

    def test_place_check_is_shadowed(self):
        self.settings()
        t = self.h.trader(at(10, 0))
        with mock.patch.object(T, 'gate', return_value=({'Toxicity': 70}, 'toxicity 70 hard flags: atm 2026-10-01 ATM')):
            self.assertEqual(t._hard_flags({}, 'AEHL'), ({'Toxicity': 70}, ''))
            t.settings = dataclasses.replace(t.settings, toxicity_mode='gate')
            self.assertIn('hard flags: atm', t._hard_flags({}, 'AEHL')[1])
        sh = [r for r in t.ledger.records if r['event'] == 'toxicity_shadow']
        self.assertEqual((sh[0]['step'], sh[0]['flags']), ('place', ['atm']))

    def test_flags_in(self):
        self.assertEqual(_flags_in('hard flags delisting, china_small_cap (x)'), ['delisting', 'china_small_cap'])
        self.assertEqual(_flags_in(LOCK[0]), ['distressed_post_spike_lock'])
        self.assertEqual(_flags_in('china_small_cap: Country China (no long)'), ['china_small_cap'])
        self.assertEqual(_flags_in('toxicity 70 at or over 60 (x)'), ['toxicity 70'])
        self.assertEqual(_flags_in('session only (EPS): never bought overnight'), ['session_only'])


class ToxicLossExit(Base):
    """The one decision: at the regular session's end (15:50+, extended hours carry positions) a flagged loser is
    sold, a flagged winner is carried as always; after hours the 19:55 flatten sells it and notes the reason."""

    def held(self, flagged=True, ext=True, **over):
        self.h.write([plan_row()])
        self.settings(extended_hours=ext, **over)
        self.cycle(flagged=('RUN',) if flagged else ())
        t = self.h.trader(at(10, 1))
        for o in t.ledger.state().open_orders(purpose='entry'):
            t.ledger.append('status', client_order_id=o['client_order_id'], ticker=o['ticker'], status='FILLED',
                            filled_qty=o['quantity'], filled_price=o['limit_price'])
        return t.ledger.state().held()['RUN']

    def due(self, hh, mm, last):
        t = self.h.trader(at(hh, mm))
        t._prices = {'RUN': last}
        return t, t._session_only_due('RUN', t.ledger.state())

    def test_flagged_loser_sold_at_the_close(self):
        h = self.held()
        self.assertEqual(self.due(15, 49, h.avg_cost - 0.5)[1], '')          # not yet the session end
        self.assertEqual(self.due(12, 0, h.avg_cost - 0.5)[1], '')           # intraday: never
        t, why = self.due(15, 50, h.avg_cost - 0.5)
        self.assertIn('toxic_loss_exit: late_filing', why)
        ex = [r for r in t.ledger.records if r['event'] == 'toxic_loss_exit']
        self.assertEqual(len(ex), 1)
        self.assertEqual(ex[0]['at'], 'close')
        self.assertAlmostEqual(ex[0]['pnl'], -0.5 * h.shares, places=2)
        self.assertIn('late_filing', ex[0]['flags'])

    def test_flagged_winner_and_clean_loser_are_carried(self):
        h = self.held()
        self.assertEqual(self.due(15, 52, h.avg_cost + 0.5)[1], '')
        self.h.close()
        self.h = Harness()
        h = self.held(flagged=False)
        t, why = self.due(15, 52, h.avg_cost - 0.5)
        self.assertEqual(why, '')
        self.assertFalse([r for r in t.ledger.records if r['event'] == 'toxic_loss_exit'])

    def test_no_carry_without_extended_hours(self):
        h = self.held(ext=False)
        self.assertEqual(self.due(15, 52, h.avg_cost - 0.5)[1], '')          # the 15:55 flatten sells it anyway

    def test_flatten_notes_the_toxic_loser(self):
        h = self.held(ext=False)
        t = self.h.trader(at(15, 55))
        with mock.patch.object(Trader, '_last_price', return_value=h.avg_cost - 0.25):
            t.flatten()
        ex = [r for r in t.ledger.records if r['event'] == 'toxic_loss_exit']
        self.assertTrue(ex and ex[0]['at'] == 'flatten' and ex[0]['pnl'] < 0, ex)

    def test_live_never(self):
        h = self.held()
        t = self.h.trader(at(15, 52))
        t.mode, t._prices = 'live', {'RUN': h.avg_cost - 0.5}
        self.assertEqual(t._session_only_due('RUN', t.ledger.state()), '')


class Night(unittest.TestCase):
    def test_toxic_overnight_buy_is_a_warning(self):
        import test_night
        case = test_night.Night('test_toxic_stock_is_a_day_trade_only')
        case.setUp()
        try:
            rep = case.data / 'screeners' / 'sip' / 'reports'
            rep.mkdir(parents=True, exist_ok=True)
            (rep / 'sip_candidates.csv').write_text('Ticker,Close,Market_Cap\nNITE,0.5,20000000\n')
            case.news(title='NITE prices $5M registered direct offering')
            case.broker.quote = {'NITE': 0.5}
            when = test_night.et(test_night.WED, 21, 0)
            case.trader(when, s=test_night.settings(toxicity_day_only=True, news_min_price=0.01)).night_cycle()
            self.assertEqual(len(case.buys(when)), 1)
            sh = [r for r in case.records(when, 'toxicity_shadow') if r['ticker'] == 'NITE']
            self.assertTrue(sh and sh[0]['step'] == 'night' and sh[0]['reason'].startswith('toxicity flag: toxicity'),
                            sh)
        finally:
            case.tearDown()


class Journal(unittest.TestCase):
    def test_shadow_trips_carry_the_toxicity_flag(self):
        from osa_sip import journal
        self.assertIn('toxicity_flag', [k for k, _l in journal.SHADOW_FIELDS])
        trips = [{'result': 'Loss', 'net': -50.0, 'shadow': {'toxicity_flag': True}},
                 {'result': 'Win', 'net': 30.0, 'shadow': {'toxicity_flag': False}},
                 {'result': 'Win', 'net': 10.0, 'shadow': {}}]
        card = journal.shadow_card({'2026-11-05': trips})
        f = [x for x in card['fields'] if x['field'] == 'toxicity_flag'][0]['to_date']
        self.assertEqual((f['flagged'], f['flagged_lost'], f['pnl_flagged'], f['unknown']), (1, 1, -50.0, 1))


if __name__ == '__main__':
    unittest.main()
