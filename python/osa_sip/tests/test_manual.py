# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the manual trades (osa_sip/broker/manual.py): python3 -m unittest tests.test_manual
(from python/osa_sip). The dry-run broker stands in for Webull; no network.
"""

from __future__ import annotations

import datetime
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import cli, manual, risk  # noqa: E402
from osa_sip.broker.ledger import Ledger  # noqa: E402
from osa_sip.broker.settings import TradePaths, TradeSettings  # noqa: E402
from osa_sip.broker.webull_client import BrokerError, DryRunBroker  # noqa: E402

DAY = datetime.date(2026, 10, 21)       # a Wednesday


def at(hh, mm, day=DAY):
    return datetime.datetime.combine(day, datetime.time(hh, mm))


class Kill(risk.KillSwitch):
    def __init__(self, path):
        super().__init__(path, env={})


class Harness:
    def __init__(self, settings=None, cash=10000.0):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = TradePaths(Path(self.tmp.name))
        self.settings = settings or TradeSettings()
        self.broker = DryRunBroker(cash)
        self.kill = Kill(self.paths.kill_file)

    def submit(self, when=None, **kw) -> manual.Ticket:
        t = manual.Ticket(**kw)
        manual.submit(self.paths, 'dry_run', t, when or at(9, 0))
        return t

    def run(self, when, prices=None) -> str:
        if prices:
            self.broker.update_prices(prices, when)
        else:
            self.broker.now = when
        return manual.ManualTrader('dry_run', self.settings, self.paths, self.broker, lambda: when,
                                   kill=self.kill, sleep=lambda s: None).run()

    def state(self, tid) -> manual.TicketState:
        states, _ = manual.load_book(manual.ManualPaths(self.paths, 'dry_run'))
        return next(s for s in states if s.id == tid)

    def own(self, ticker, shares, price):
        """Shares already in the account (bought outside the trader)."""
        self.broker.orders['seed' + ticker] = {'client_order_id': 'seed' + ticker, 'symbol': ticker, 'side': 'BUY',
                                               'order_type': 'LIMIT', 'quantity': str(shares), 'status': 'FILLED',
                                               'filled_qty': float(shares), 'filled_price': price}

    def open_legs(self, tid):
        return sorted((o['leg'], o['order_type'], o['quantity']) for o in self.state(tid).open_orders())


class LadderTest(unittest.TestCase):
    def test_buy_ladder_steps_down_sell_ladder_steps_up(self):
        self.assertEqual(manual.ladder(10.0, 2, 3, 90, 'BUY'),
                         [{'price': 10.0, 'shares': 30}, {'price': 9.8, 'shares': 30}, {'price': 9.6, 'shares': 30}])
        self.assertEqual([t['price'] for t in manual.ladder(10.0, 0.25, 3, 10, 'SELL', 'usd')], [10.0, 10.25, 10.5])

    def test_heavier_weighting_puts_more_on_better_prices(self):
        self.assertEqual([t['shares'] for t in manual.ladder(10.0, 1, 3, 60, 'BUY', weighting='heavier')],
                         [10, 20, 30])

    def test_split_keeps_every_share(self):
        for total in (1, 7, 100, 101):
            self.assertEqual(sum(manual.weighted_split(total, [1, 1, 1])), total)
        self.assertEqual(manual.ladder(5.0, 1, 3, 2, 'BUY'), [{'price': 5.0, 'shares': 1}, {'price': 4.95, 'shares': 1}])

    def test_shares_for_dollars(self):
        self.assertEqual(manual.shares_for_dollars(1000, [10.0, 9.0, 11.0]), 100)


class TicketTest(unittest.TestCase):
    def t(self, **kw):
        base = dict(ticker='RUN', side='BUY', tranches=[{'price': 10.0, 'shares': 10}])
        return manual.Ticket(**{**base, **kw})

    def test_good_ticket(self):
        self.assertEqual(self.t(stop=9.0, targets=[{'price': 11.0, 'shares': 10}]).errors(), [])

    def test_errors(self):
        self.assertTrue(self.t(tranches=[{'price': None, 'shares': 10}]).errors())
        self.assertTrue(self.t(order_type='MARKET', tranches=[{'price': None, 'shares': 5}] * 2).errors())
        self.assertTrue(self.t(order_type='MARKET', tranches=[{'price': None, 'shares': 5}], extended=True).errors())
        self.assertTrue(self.t(stop=10.5).errors())
        self.assertTrue(self.t(targets=[{'price': 11.0, 'shares': 20}]).errors())
        self.assertTrue(self.t(side='SELL', targets=[{'price': 11.0, 'shares': 5}]).errors())
        self.assertTrue(self.t(ticker='BAD TICKER').errors())

    def test_submit_refuses_errors_and_writes_json(self):
        h = Harness()
        with self.assertRaises(manual.TicketError):
            manual.submit(h.paths, 'dry_run', self.t(stop=12.0))
        path = manual.submit(h.paths, 'dry_run', self.t(), at(9, 0))
        data = json.loads(path.read_text())
        self.assertEqual((data['mode'], data['ticker'], len(data['id'])), ('dry_run', 'RUN', 6))


class BuyTest(unittest.TestCase):
    def test_scale_in_then_scale_out_with_stop(self):
        h = Harness()
        t = h.submit(ticker='RUN', side='BUY', tranches=manual.ladder(10.0, 2, 3, 90, 'BUY'), stop=9.0,
                     targets=manual.ladder(10.5, 0.5, 2, 90, 'SELL', 'usd'))
        h.run(at(9, 40), {'RUN': 10.2})
        self.assertEqual(h.open_legs(t.id), [('b1', 'LIMIT', 30), ('b2', 'LIMIT', 30), ('b3', 'LIMIT', 30)])
        h.run(at(9, 45), {'RUN': 9.8})          # b1 + b2 fill: their 60 shares get the exits, OCO with the stop
        st = h.state(t.id)
        self.assertEqual((st.bought, st.held), (60, 60))
        self.assertEqual(h.open_legs(t.id), [('b3', 'LIMIT', 30), ('s1', 'STOP_LOSS', 30), ('s2', 'STOP_LOSS', 30),
                                             ('t1', 'LIMIT', 30), ('t2', 'LIMIT', 30)])
        h.run(at(9, 50), {'RUN': 9.6})          # b3 fills: the exits are re-placed for 90
        h.run(at(9, 55), {'RUN': 9.6})
        self.assertEqual(h.open_legs(t.id), [('s1', 'STOP_LOSS', 45), ('s2', 'STOP_LOSS', 45),
                                             ('t1', 'LIMIT', 45), ('t2', 'LIMIT', 45)])
        h.run(at(10, 30), {'RUN': 10.5})        # Target 1: its stop half is cancelled with it (OCO)
        self.assertEqual(h.open_legs(t.id), [('s2', 'STOP_LOSS', 45), ('t2', 'LIMIT', 45)])
        h.run(at(11, 0), {'RUN': 11.0})
        st = h.state(t.id)
        self.assertEqual((st.status, st.held, st.sold), ('done', 0, 90))
        self.assertIn('sold 90', st.reason)

    def test_manual_trades_stay_out_of_the_sip_trader_ledger(self):
        h = Harness()
        h.submit(ticker='RUN', side='BUY', tranches=[{'price': 10.0, 'shares': 10}])
        h.run(at(9, 40), {'RUN': 9.9})
        self.assertFalse(h.paths.ledger_file('dry_run', DAY).exists())
        state = Ledger(h.paths.ledger_file('dry_run', DAY)).state()
        self.assertEqual((state.placed, state.held()), (0, {}))

    def test_stop_hit_sells_the_rest(self):
        h = Harness()
        t = h.submit(ticker='RUN', side='BUY', tranches=[{'price': 10.0, 'shares': 10}], stop=9.5)
        h.run(at(9, 40), {'RUN': 9.9})
        h.run(at(9, 45), {'RUN': 9.9})
        self.assertEqual(h.open_legs(t.id), [('sx', 'STOP_LOSS', 10)])
        h.run(at(9, 50), {'RUN': 9.4})
        self.assertEqual(h.state(t.id).status, 'done')

    def test_market_buy_waits_for_the_regular_session(self):
        h = Harness()
        t = h.submit(ticker='RUN', side='BUY', order_type='MARKET', tranches=[{'price': None, 'shares': 5}])
        h.run(at(8, 0), {'RUN': 10.0})
        self.assertEqual(h.open_legs(t.id), [])
        h.run(at(9, 31), {'RUN': 10.0})
        self.assertEqual(h.state(t.id).status, 'done')

    def test_extended_hours_limit_only_and_watched_stop(self):
        h = Harness()
        t = h.submit(ticker='RUN', side='BUY', tranches=[{'price': 10.0, 'shares': 10}], stop=9.5,
                     targets=[{'price': 11.0, 'shares': 10}], extended=True)
        h.run(at(7, 0), {'RUN': 9.9})
        h.run(at(7, 5), {'RUN': 9.9})
        legs = h.state(t.id).open_orders()
        self.assertEqual([(o['leg'], o['order_type'], o['session']) for o in legs], [('t1', 'LIMIT', 'ALL')])
        h.run(at(7, 10), {'RUN': 9.4})          # under the stop: the target goes, a limit sell under the last
        h.run(at(7, 15), {'RUN': 9.4})
        open_ = h.state(t.id).open_orders()
        self.assertEqual([o['leg'] for o in open_], [])
        st = h.state(t.id)
        self.assertEqual((st.status, st.held), ('done', 0))

    def test_session_change_re_places_exits(self):
        h = Harness()
        t = h.submit(ticker='RUN', side='BUY', tranches=[{'price': 10.0, 'shares': 10}], stop=9.5,
                     targets=[{'price': 11.0, 'shares': 10}], extended=True)
        h.run(at(9, 0), {'RUN': 9.9})
        h.run(at(9, 5), {'RUN': 9.9})
        h.run(at(9, 35), {'RUN': 10.2})         # 9:30: limit only -> target + stop pair
        self.assertEqual(h.open_legs(t.id), [('s1', 'STOP_LOSS', 10), ('t1', 'LIMIT', 10)])

    def test_kill_switch_blocks_buys_not_sells(self):
        h = Harness()
        h.own('OLD', 20, 5.0)
        h.kill.trip('test', at(9, 0))
        b = h.submit(ticker='RUN', side='BUY', tranches=[{'price': 10.0, 'shares': 10}])
        s = h.submit(ticker='OLD', side='SELL', tranches=[{'price': 6.0, 'shares': 20}])
        h.run(at(9, 40), {'RUN': 10.0, 'OLD': 5.5})
        self.assertEqual(h.open_legs(b.id), [])
        self.assertIn('kill switch', h.state(b.id).blocked)
        self.assertEqual(h.open_legs(s.id), [('t1', 'LIMIT', 20)])

    def test_cash_warnings_never_block(self):
        h = Harness(cash=3000.0)
        t = h.submit(ticker='RUN', side='BUY', tranches=[{'price': 10.0, 'shares': 250}])
        h.run(at(9, 40), {'RUN': 10.0})
        st = h.state(t.id)
        self.assertTrue(st.warned)
        self.assertEqual(h.open_legs(t.id), [('b1', 'LIMIT', 250)])
        _, lines = manual.ticket_history(h.paths, 'dry_run', t.id)
        self.assertTrue(any('capital reserves low' in r.get('message', '') for r in lines))

    def test_day_ticket_ends_gtc_ticket_re_places(self):
        h = Harness()
        d = h.submit(ticker='RUN', side='BUY', tranches=[{'price': 9.0, 'shares': 10}])
        g = h.submit(ticker='RUN', side='BUY', tranches=[{'price': 9.0, 'shares': 10}], duration='gtc')
        h.run(at(9, 40), {'RUN': 10.0})
        nxt = DAY + datetime.timedelta(days=1)
        h.run(at(9, 40, nxt), {'RUN': 10.0})
        self.assertEqual(h.state(d.id).status, 'ended')
        st = h.state(g.id)
        self.assertEqual(st.status, 'active')
        self.assertEqual([o['client_order_id'][3:9] for o in st.open_orders()], [f"{nxt:%y%m%d}"])

    def test_cancel_request(self):
        h = Harness()
        t = h.submit(ticker='RUN', side='BUY', tranches=manual.ladder(9.0, 1, 2, 10, 'BUY'))
        h.run(at(9, 40), {'RUN': 10.0})
        manual.request_cancel(h.paths, 'dry_run', t.id)
        h.run(at(9, 45), {'RUN': 10.0})
        st = h.state(t.id)
        self.assertEqual((st.status, st.open_orders()), ('cancelled', []))

    def test_broker_errors_refuse_one_ticket_only(self):
        h = Harness()
        bad = h.submit(ticker='BAD', side='BUY', tranches=[{'price': 9.0, 'shares': 10}])
        good = h.submit(ticker='RUN', side='BUY', tranches=[{'price': 9.0, 'shares': 10}])
        place = h.broker.place

        def reject(orders, combo_id=None):
            if orders[0]['symbol'] == 'BAD':
                raise BrokerError('place: rejected', 417, 'REJECT')
            return place(orders, combo_id)
        h.broker.place = reject
        for m in range(3):
            h.run(at(9, 40 + m), {'RUN': 10.0, 'BAD': 10.0})
        self.assertEqual(h.state(bad.id).status, 'refused')
        self.assertEqual(h.open_legs(good.id), [('b1', 'LIMIT', 10)])


class SellTest(unittest.TestCase):
    def test_scale_out_of_shares_already_held(self):
        h = Harness()
        h.own('OLD', 30, 5.0)
        t = h.submit(ticker='OLD', side='SELL', tranches=manual.ladder(6.0, 0.5, 3, 30, 'SELL', 'usd'), stop=5.2)
        h.run(at(9, 40), {'OLD': 5.8})
        self.assertEqual(h.open_legs(t.id), [('s1', 'STOP_LOSS', 10), ('s2', 'STOP_LOSS', 10), ('s3', 'STOP_LOSS', 10),
                                             ('t1', 'LIMIT', 10), ('t2', 'LIMIT', 10), ('t3', 'LIMIT', 10)])
        h.run(at(10, 0), {'OLD': 6.6})
        h.run(at(10, 5), {'OLD': 7.0})
        st = h.state(t.id)
        self.assertEqual((st.status, st.sold), ('done', 30))
        self.assertEqual(h.broker.positions().get('OLD'), None)

    def test_never_sells_the_sip_traders_shares(self):
        h = Harness()
        h.own('RUN', 15, 10.0)
        Ledger(h.paths.ledger_file('dry_run', DAY), clock=lambda: at(9, 35)).append(
            'placed', intent={'client_order_id': 'osaRUNb1', 'ticker': 'RUN', 'leg': 'b1', 'side': 'BUY',
                              'order_type': 'LIMIT', 'quantity': 10, 'limit_price': 10.0, 'purpose': 'entry'})
        Ledger(h.paths.ledger_file('dry_run', DAY), clock=lambda: at(9, 36)).append(
            'status', client_order_id='osaRUNb1', status='FILLED', filled_qty=10, filled_price=10.0)
        t = h.submit(ticker='RUN', side='SELL', tranches=[{'price': 11.0, 'shares': 10}])
        h.run(at(9, 40), {'RUN': 10.2})
        st = h.state(t.id)
        self.assertEqual(st.status, 'refused')
        self.assertIn('only 5 are free', st.reason)

    def test_market_sell(self):
        h = Harness()
        h.own('OLD', 10, 5.0)
        t = h.submit(ticker='OLD', side='SELL', order_type='MARKET', tranches=[{'price': None, 'shares': 10}])
        h.run(at(9, 40), {'OLD': 5.5})
        self.assertEqual(h.state(t.id).status, 'done')


class WarningsTest(unittest.TestCase):
    def test_reserve(self):
        s = TradeSettings(goal_base_capital=10000.0, goal_min_capital_pct=50.0, max_position_dollars=3300.0)
        self.assertEqual(manual.reserve_floor(s), 5000.0)
        self.assertEqual(manual.buy_warnings(s, 10000.0, 1000.0), [])
        w = manual.buy_warnings(s, 10000.0, 6000.0)
        self.assertEqual(len(w), 1)
        self.assertIn('capital reserves low', w[0])
        self.assertEqual(len(manual.buy_warnings(s, 10000.0, 9000.0)), 2)
        self.assertIn('unsettled', manual.buy_warnings(s, 1000.0, 2000.0)[0])

    def test_limit_and_session(self):
        t = manual.Ticket(ticker='RUN', side='BUY', tranches=[{'price': 10.6, 'shares': 1}])
        self.assertTrue(manual.limit_warnings(t, 10.0))
        self.assertTrue(manual.session_warnings(t, at(8, 0)))
        t.extended = True
        self.assertEqual(manual.session_warnings(t, at(8, 0)), [])


class CliTest(unittest.TestCase):
    def test_cycle_works_the_tickets_and_status_is_json(self):
        h = Harness()
        h.submit(ticker='RUN', side='BUY', tranches=[{'price': 10.0, 'shares': 10}])
        broker = DryRunBroker(10000.0)
        broker.update_prices({'RUN': 10.0})
        argv = ['cycle', '--mode', 'dry_run', '--data-dir', h.tmp.name, '--log-level', 'ERROR']
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(argv, broker=broker, bars_loader=lambda s: None, clock=lambda: at(9, 40),
                                      env={}), 0)
        self.assertIn('manual: 1 open ticket(s)', out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main(['manual-status', '--mode', 'dry_run', '--data-dir', h.tmp.name, '--log-level', 'ERROR'],
                     broker=broker, bars_loader=lambda s: None, clock=lambda: at(9, 41), env={})
        view = json.loads(out.getvalue())
        self.assertEqual(view['manual_working_buys'], 100.0)
        self.assertEqual(view['session'], 'regular')



@unittest.skipUnless(os.environ.get('OSA_MANUAL_GUI_TEST'), 'set OSA_MANUAL_GUI_TEST=1 (needs a display)')
class GuiTest(unittest.TestCase):
    def test_form_builds_and_sends_a_ticket(self):
        from tkinter import messagebox
        from osa_sip import manual_gui
        h = Harness()

        class Fake(manual_gui.TraderCommands):
            def status(self, mode, quote=''):
                return {'session': 'regular', 'cash': {'settled': 9000.0}, 'positions': {'AMD': 40},
                        'auto_held': {}, 'tickets_selling': {}, 'auto_working_buys': 0.0,
                        'manual_working_buys': 0.0, 'reserve_floor': 2500.0, 'quotes': {}}

            def run(self, command, mode, *extra, timeout=120):
                return 0, 'manual: ok'
        saved = (messagebox.askyesno, messagebox.showerror)
        messagebox.askyesno, messagebox.showerror = (lambda *a, **k: True), (lambda *a, **k: self.fail(a))
        try:
            app = manual_gui.App(Path(h.tmp.name), 'dry_run', Fake(Path(h.tmp.name)))
            v = app.form.vars
            v['ticker'].set('nvda')
            v['amount'].set('30')
            v['tranches'].set('3')
            v['first'].set('100')
            v['stop'].set('90')
            v['targets'].set('2')
            v['target_first'].set('110')
            t = app.form.build()
            self.assertEqual((t.ticker, t.shares, [x['price'] for x in t.tranches]), ('NVDA', 30, [100.0, 99.0, 98.0]))
            self.assertEqual(sum(x['shares'] for x in t.targets), 30)
            app.form.send()
            rows = manual.summaries(h.paths, 'dry_run')
            self.assertEqual([(r['side'], r['ticker'], r['shares']) for r in rows], [('BUY', 'NVDA', 30)])
            app.destroy()
        finally:
            messagebox.askyesno, messagebox.showerror = saved


if __name__ == '__main__':
    unittest.main()
