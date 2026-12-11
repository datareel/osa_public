# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the human controls (osa_sip/broker/human.py): python3 -m unittest tests.test_human
(from python/osa_sip). The owner's controls file and one-shot commands, read by the trader in every
cycle and fast pass, on the dry-run broker of tests.test_broker.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import human  # noqa: E402
from test_broker import DAY, Harness, at  # noqa: E402


class HumanControlTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()
        self.dir = human.human_dir(self.h.paths.mode_dir('dry_run'))

    def tearDown(self):
        self.h.close()

    def controls(self, day=DAY, **doc):
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / 'controls.json').write_text(json.dumps({'day': str(day), **doc}))

    def command(self, cid, action, ticker='RUN', reason='test', time='2026-10-21T10:00:00'):
        folder = self.dir / 'commands'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f'{cid}.json').write_text(json.dumps({'id': cid, 'ticker': ticker, 'action': action,
                                                        'reason': reason, 'time': time}))

    def human_lines(self):
        return [r for r in self.h.trader(at(10, 0)).ledger.records if r['event'] in ('human', 'human_controls')]

    def buys(self):
        return [o for o in self.h.state().orders.values() if o['purpose'] == 'entry']

    # ---- standing controls ----

    def test_no_file_changes_nothing(self):
        self.assertIn('entered RUN (full, 51 sh)', self.h.cycle(at(9, 40)))
        self.assertEqual(self.human_lines(), [])

    def test_other_day_is_ignored(self):
        self.controls(day='2026-10-20', pause_entries={'all': True})
        self.assertIn('entered RUN', self.h.cycle(at(9, 40)))

    def test_pause_all_and_one_session(self):
        self.controls(pause_entries={'all': True, 'reason': 'news'})
        out = self.h.cycle(at(9, 40))
        self.assertIn('human: entries paused (all sessions): news', out)
        self.assertEqual(self.buys(), [])
        self.controls(pause_entries={'pre': True})                # another session: trades
        self.assertIn('entered RUN', self.h.cycle(at(9, 45)))
        lines = [r for r in self.human_lines() if r['event'] == 'human_controls']
        self.assertEqual(len(lines), 2)                            # one line per change, not per cycle
        self.h.cycle(at(9, 50))
        self.assertEqual(len([r for r in self.human_lines() if r['event'] == 'human_controls']), 2)

    def test_pause_regular_session(self):
        self.controls(pause_entries={'regular': True})
        self.assertIn('the regular session', self.h.cycle(at(9, 40)))
        self.assertEqual(self.buys(), [])

    def test_block_ticker(self):
        self.controls(tickers={'run': {'block': True, 'reason': 'halt risk'}})
        self.h.cycle(at(9, 40))
        self.assertEqual(self.buys(), [])
        refused = [r for r in self.h.trader(at(10, 0)).ledger.records if r['event'] == 'refused']
        self.assertEqual(refused[-1]['reason'], 'human: blocked (halt risk)')

    def test_size_factor_smaller_never_larger(self):
        self.controls(tickers={'RUN': {'size_factor': 0.5}})
        self.h.cycle(at(9, 40))
        self.assertEqual(sum(o['quantity'] for o in self.buys()), 25)
        h2 = Harness()
        try:
            d = human.human_dir(h2.paths.mode_dir('dry_run'))
            d.mkdir(parents=True)
            (d / 'controls.json').write_text(json.dumps({'day': str(DAY), 'tickers': {'RUN': {'size_factor': 3}}}))
            h2.cycle(at(9, 40))
            self.assertEqual(sum(o['quantity'] for o in h2.state().orders.values()), 51)   # capped at 1
        finally:
            h2.close()

    def test_buy_offset(self):
        self.controls(tickers={'RUN': {'buy_offset_pct': -1}})
        self.h.cycle(at(9, 40))
        self.assertEqual([o['limit_price'] for o in self.buys()], [round(9.8 * 0.99, 2)])

    def test_bad_file_applies_nothing(self):
        self.dir.mkdir(parents=True)
        (self.dir / 'controls.json').write_text('{not json')
        self.assertIn('entered RUN (full, 51 sh)', self.h.cycle(at(9, 40)))

    # ---- one-shot commands ----

    def test_cancel_buys(self):
        self.h.cycle(at(9, 40))
        self.assertEqual(len(self.h.state().open_orders('RUN', 'entry')), 1)
        self.command('c1', 'cancel_buys')
        self.h.cycle(at(9, 45))
        self.assertEqual(self.h.state().open_orders('RUN', 'entry'), [])
        done = [r for r in self.human_lines() if r['event'] == 'human' and r['status'] == 'done']
        self.assertEqual([(r['id'], r['result']) for r in done], [('c1', '1 working buys cancelled')])
        self.assertTrue((self.dir / 'commands' / 'done' / 'c1.json').exists())
        self.h.cycle(at(9, 50))                                   # done once; the ticker is not entered again
        self.assertEqual(len([r for r in self.human_lines() if r['event'] == 'human']), 2)
        self.assertEqual(self.h.state().open_orders('RUN', 'entry'), [])

    def test_sell_now(self):
        h = self.h
        h.cycle(at(9, 40))
        h.cycle(at(9, 50), Intraday_Last=9.75)                    # bought, exits placed
        self.assertEqual(h.state().held()['RUN'].shares, 51)
        self.assertTrue(h.state().open_orders('RUN', 'exit'))
        self.command('s1', 'sell_now', reason='bad news')
        h.cycle(at(9, 55), Intraday_Last=9.9)
        st = h.state()
        legs = [o['leg'] for o in st.open_orders('RUN')]
        self.assertTrue(set(legs) <= {'xs'}, legs)                # targets and stops cancelled, no new exits
        h.cycle(at(10, 0), Intraday_Last=9.9)
        h.cycle(at(10, 5), Intraday_Last=9.9)
        st = h.state()
        self.assertEqual(st.held(), {})
        done = [r for r in self.human_lines() if r['event'] == 'human' and r['status'] == 'done']
        self.assertEqual([(r['id'], r['result']) for r in done], [('s1', 'sold')])
        h.cycle(at(10, 10), Intraday_Last=9.9)                    # not entered again
        self.assertEqual(h.state().open_orders(), [])

    def test_sell_now_in_fast_pass(self):
        h = self.h
        h.cycle(at(9, 40))
        h.cycle(at(9, 50), Intraday_Last=9.75)
        self.command('s2', 'sell_now')
        h.write([dict(__import__('test_broker').plan_row(), Intraday_Last=9.9)])
        h.trader(at(9, 51)).fast_pass()
        started = [r for r in self.human_lines() if r['event'] == 'human' and r['status'] == 'started']
        self.assertEqual([r['id'] for r in started], ['s2'])

    def test_sell_now_nothing_held(self):
        self.h.cycle(at(9, 40))
        self.command('s3', 'sell_now', ticker='NONE')
        self.h.cycle(at(9, 45))
        done = [r for r in self.human_lines() if r['event'] == 'human' and r['status'] == 'done']
        self.assertEqual([(r['ticker'], r['result']) for r in done], [('NONE', 'nothing held')])

    # ---- failover safety (go-live review) ----

    def test_old_and_other_day_commands_expire(self):
        self.h.cycle(at(9, 40))
        self.command('old', 'cancel_buys', time='2026-10-21T09:20:00')      # 25 min before the next pass
        self.command('yday', 'sell_now', time='2026-10-20T15:00:00')
        self.h.cycle(at(9, 45))
        lines = {r['id']: r for r in self.human_lines() if r['event'] == 'human'}
        self.assertEqual(lines['old']['status'], 'expired')
        self.assertIn('min old', lines['old']['result'])
        self.assertEqual(lines['yday']['status'], 'expired')
        self.assertIn('not today', lines['yday']['result'])
        self.assertEqual(len(self.h.state().open_orders('RUN', 'entry')), 1)   # the buy still works
        self.assertTrue((self.dir / 'commands' / 'done' / 'old.json').exists())
        self.command('utc', 'cancel_buys', time='2026-10-21T13:48:00+00:00')    # 9:48 ET, written in UTC
        self.h.cycle(at(9, 50))
        lines = {r['id']: r for r in self.human_lines() if r['event'] == 'human'}
        self.assertEqual(lines['utc']['status'], 'done')

    def test_torn_controls_keep_the_last_good(self):
        self.controls(tickers={'RUN': {'block': True, 'reason': 'halt'}})
        self.h.cycle(at(9, 40))
        (self.dir / 'controls.json').write_text('{"day": "2026-10-21", "tick')   # torn mid-write
        self.h.cycle(at(9, 45))
        self.assertEqual(self.buys(), [])                                         # still blocked
        self.assertEqual(len([r for r in self.human_lines() if r['event'] == 'human_controls']), 1)

    def test_sell_now_sells_no_more_than_the_broker_holds(self):
        h = self.h
        h.cycle(at(9, 40))
        h.cycle(at(9, 50), Intraday_Last=9.75)
        real = h.broker.positions
        h.broker.positions = lambda: {'RUN': 20}                  # the standby's ledger is behind the broker
        try:
            self.command('s4', 'sell_now', time='2026-10-21T09:52:00')
            h.cycle(at(9, 55), Intraday_Last=9.9)
            xs = [o for o in h.state().open_orders('RUN', 'exit') if o['leg'] == 'xs']
            self.assertEqual([o['quantity'] for o in xs], [20])
            h.broker.positions = lambda: {}
            self.command('s5', 'sell_now', time='2026-10-21T09:58:00')
            h.trader(at(10, 0))._human_pass({'RUN': 9.9})
            done = {r['id']: r for r in self.human_lines() if r['event'] == 'human' and r['status'] == 'done'}
            self.assertIn('nothing to sell at the broker', done['s5']['result'])
        finally:
            h.broker.positions = real

    # ---- one order, one trade ----

    def order_command(self, cid, action, **extra):
        folder = self.dir / 'commands'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f'{cid}.json').write_text(json.dumps({'id': cid, 'ticker': 'RUN', 'action': action,
                                                        'time': '2026-10-21T09:40:00', **extra}))

    def result(self, cid):
        return next(r for r in reversed(self.human_lines()) if r['event'] == 'human' and r['id'] == cid)

    def test_cancel_one_pending_buy(self):
        self.h.write([dict(__import__('test_broker').plan_row(), Entry_Style='Scale in')])
        self.h.trader(at(9, 40)).cycle()
        buys = {o['leg']: o for o in self.h.state().open_orders('RUN', 'entry')}
        self.assertGreaterEqual(len(buys), 2)
        b2 = buys['b2']['client_order_id']
        self.order_command('o1', 'cancel_order', order=b2)
        self.h.trader(at(9, 45)).cycle()
        legs = sorted(o['leg'] for o in self.h.state().open_orders('RUN', 'entry'))
        self.assertNotIn('b2', legs)
        self.assertIn('b1', legs)
        self.assertEqual((self.result('o1')['status'], self.result('o1')['result']), ('done', 'b2 cancelled'))

    def test_reprice_buy_lower_only(self):
        self.h.cycle(at(9, 40))
        b1 = self.h.state().open_orders('RUN', 'entry')[0]
        self.order_command('r1', 'reprice_buy', order=b1['client_order_id'], price=9.9)     # higher: refused
        self.h.cycle(at(9, 41))
        self.assertEqual(self.result('r1')['status'], 'refused')
        self.order_command('r2', 'reprice_buy', order=b1['client_order_id'], price=9.6)
        self.h.cycle(at(9, 42))
        self.assertEqual(self.result('r2')['status'], 'done')
        self.assertEqual(self.h.state().open_orders('RUN', 'entry')[0]['limit_price'], 9.6)

    def test_exit_orders_are_not_cancelled_one_by_one(self):
        self.h.cycle(at(9, 40))
        self.h.cycle(at(9, 50), Intraday_Last=9.75)
        x = self.h.state().open_orders('RUN', 'exit')[0]
        self.order_command('x1', 'cancel_order', order=x['client_order_id'])
        self.h.cycle(at(9, 51), Intraday_Last=9.75)
        self.assertEqual(self.result('x1')['status'], 'refused')

    def test_raise_stop_up_only(self):
        h = self.h
        h.cycle(at(9, 40))
        h.cycle(at(9, 50), Intraday_Last=9.75)                    # bought, stops resting at 9.2
        self.order_command('st1', 'raise_stop', price=9.0)
        h.cycle(at(9, 51), Intraday_Last=9.75)
        self.assertEqual(self.result('st1')['status'], 'refused')
        self.order_command('st2', 'raise_stop', price=9.9)        # over the last price: refused
        h.cycle(at(9, 52), Intraday_Last=9.75)
        self.assertEqual(self.result('st2')['status'], 'refused')
        self.order_command('st3', 'raise_stop', price=9.5)
        h.cycle(at(9, 53), Intraday_Last=9.75)
        self.assertEqual(self.result('st3')['status'], 'done')
        stops = [o['stop_price'] for o in h.state().open_orders('RUN', 'exit') if o['order_type'] == 'STOP_LOSS']
        self.assertTrue(stops and all(p == 9.5 for p in stops), stops)
        self.assertEqual(h.state().stops['RUN'], 9.5)

    def test_unknown_command_skipped(self):
        self.command('x1', 'buy_more')
        self.assertIn('entered RUN', self.h.cycle(at(9, 40)))
        self.assertEqual([r for r in self.human_lines() if r['event'] == 'human'], [])


if __name__ == '__main__':
    unittest.main()
