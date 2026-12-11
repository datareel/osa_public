# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The chart trading view's Python side (cpp/osa_manual_trade --view=chart, design rule 2026-11-04): manual SHORT
tickets (broker/manual.py, broker/manual_form.py), the short gate they go through (broker/short_trader.py
short_gate) and the read-only `manual-bars` command (broker/cli.py). Offline: the virtual and dry-run brokers
stand in for Webull. python3 -m unittest tests.test_chart_trade (from python/osa_sip); pytest runs it too.
"""

from __future__ import annotations

import datetime
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip.broker import cli, manual, manual_form, short_trader  # noqa: E402
from osa_sip.broker.base import DryRunBroker  # noqa: E402
from osa_sip.broker.settings import TradePaths, TradeSettings  # noqa: E402
from osa_sip.broker.virtual import VirtualBroker  # noqa: E402
from test_virtual import IDEAL, at, bars  # noqa: E402

DAY = datetime.date(2026, 10, 29)        # a Thursday (test_virtual's day)


def form(**over) -> dict:
    f = {'side': 'SHORT', 'ticker': 'DUMP', 'order_type': 'LIMIT', 'amount': '100', 'unit': 'shares',
         'tranches': '1', 'first': '10.00', 'stop': '10.50', 'targets': '0'}
    f.update(over)
    return f


MARGIN_VIEW = {'positions': {}, 'auto_held': {}, 'tickets_selling': {}, 'short': {'allowed': True, 'why': ''}}


class ShortFormTests(unittest.TestCase):
    def test_short_ticket_ladder_targets_and_preview(self):
        t = manual_form.build(form(tranches='3', step='1', amount='300', targets='2', target_first='9.50',
                                   target_step='2', stop='10.60'), 10.0, MARGIN_VIEW, 'virtual')
        self.assertEqual(t.side, 'SHORT')
        self.assertEqual([x['price'] for x in t.tranches], [10.0, 10.1, 10.2])    # each short sale higher
        self.assertEqual([x['price'] for x in t.targets], [9.5, 9.31])            # each cover lower
        self.assertEqual(t.errors(), [])
        p = manual_form.preview(t, 10.0)
        self.assertEqual(p['proceeds'], 3030.0)
        self.assertAlmostEqual(p['average'], 10.1)
        self.assertAlmostEqual(p['risk'], round((10.6 - 10.1) * 300, 2))
        self.assertGreater(p['targets'][0]['gain'], 0)

    def test_short_ticket_errors(self):
        no_stop = manual_form.build(form(stop=''), 10.0, MARGIN_VIEW, 'virtual')
        self.assertTrue(any('needs a stop' in e for e in no_stop.errors()))
        low_stop = manual_form.build(form(stop='9.90'), 10.0, MARGIN_VIEW, 'virtual')
        self.assertTrue(any('not over the highest short sale' in e for e in low_stop.errors()))
        target_over = manual_form.build(form(targets='1', target_first='10.20'), 10.0, MARGIN_VIEW, 'virtual')
        self.assertTrue(any('not under the lowest short sale' in e for e in target_over.errors()))
        market = manual_form.build(form(order_type='MARKET'), 10.0, MARGIN_VIEW, 'virtual')
        self.assertTrue(any('limit order' in e for e in market.errors()))
        with self.assertRaises(ValueError):
            manual_form.build(form(unit='% of free shares'), 10.0, MARGIN_VIEW, 'virtual')

    def test_sub_dollar_prices_keep_the_tick(self):
        t = manual_form.build(form(side='BUY', first='0.4875', stop='0.4552'), 0.5, MARGIN_VIEW, 'paper')
        self.assertEqual((t.tranches[0]['price'], t.stop), (0.4875, 0.4552))     # not rounded to cents
        again = manual.Ticket.from_dict(t.to_dict())
        self.assertEqual((again.tranches[0]['price'], again.stop), (0.4875, 0.4552))
        big = manual_form.build(form(side='BUY', first='9.8049', stop='9.30'), 10.0, MARGIN_VIEW, 'paper')
        self.assertEqual(big.tranches[0]['price'], 9.8)

    def test_short_errors_from_the_view(self):
        t = manual_form.build(form(), 10.0, MARGIN_VIEW, 'paper')
        self.assertEqual(manual_form.short_errors(t, MARGIN_VIEW), [])
        cash = dict(MARGIN_VIEW, short={'allowed': False,
                                        'why': 'the account is CASH: a cash account trades long only'})
        errs = manual_form.short_errors(t, cash)
        self.assertEqual(len(errs), 1)
        self.assertIn('sell short not available: the account is CASH', errs[0])
        held = dict(MARGIN_VIEW, positions={'DUMP': 50})
        self.assertIn('holds 50 DUMP long', manual_form.short_errors(t, held)[0])
        self.assertIn('account not read', manual_form.short_errors(t, {})[0])
        self.assertIn('no short gate', manual_form.short_errors(t, {'positions': {}})[0])
        buy = manual_form.build(form(side='BUY', stop='9.50'), 10.0, MARGIN_VIEW, 'paper')
        self.assertEqual(manual_form.short_errors(buy, cash), [])          # longs never see the short gate

    def test_short_warnings_and_limit_far_under(self):
        t = manual_form.build(form(first='9.00', stop='10.50'), 10.0, MARGIN_VIEW, 'virtual')
        w = manual_form.warnings(t, 'virtual', MARGIN_VIEW, TradeSettings(), 10.0, at('10:00'))
        self.assertTrue(any('sell short' in x for x in w))
        self.assertTrue(any('no cover target' in x for x in w))
        self.assertTrue(any('under the last price' in x and 'fills at once' in x for x in w))

    def test_check_command_refuses_a_cash_account_short(self):
        import osa_sip_manual_trade as tool
        with tempfile.TemporaryDirectory() as tmp:
            cash = dict(MARGIN_VIEW, short={'allowed': False, 'why': 'the account is CASH: a cash account trades long only'})
            req = json.dumps({'form': form(), 'last': 10.0, 'view': cash})
            out = io.StringIO()
            old = sys.stdin
            sys.stdin = io.StringIO(req)
            try:
                with redirect_stdout(out):
                    rc = tool.main(['check', '--mode', 'paper', '--data-dir', tmp])
            finally:
                sys.stdin = old
            r = json.loads(out.getvalue().strip().splitlines()[-1])
            self.assertEqual(rc, 0)
            self.assertFalse(r['ok'])
            self.assertTrue(any('cash account trades long only' in e for e in r['errors']))
            sys.stdin = io.StringIO(req)
            out = io.StringIO()
            try:
                with redirect_stdout(out):
                    rc = tool.main(['submit', '--mode', 'paper', '--data-dir', tmp])
            finally:
                sys.stdin = old
            self.assertEqual(rc, 1)                                   # never written
            self.assertFalse(list(Path(tmp).rglob('tickets/*.json')))


class ShortGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.tp = TradePaths(self.root)
        self.tp.create('virtual')
        self.t = at('10:02')
        self.data = {'DUMP': bars({'09:55': (10, 10, 10, 10)})}
        self.on = TradeSettings(allow_short=True)

    def tearDown(self):
        self.tmp.cleanup()

    def broker(self, **kw):
        return VirtualBroker(self.tp.mode_dir('virtual') / 'account.json', 10000.0, clock=lambda: self.t,
                             bars=lambda s: self.data.get(s, pd.DataFrame()), **dict(IDEAL, **kw))

    def test_gate_refusals(self):
        b = self.broker()
        self.assertEqual(short_trader.short_gate(TradeSettings(), b, 'virtual', self.tp, DAY, manual=True),
                         'allow_short is off')
        self.assertEqual(short_trader.short_gate(self.on, b, 'virtual', self.tp, DAY, manual=True), '')
        # the China timing core's switch opens the short trader, never a manual short
        china = TradeSettings(china_timing_mode=True, china_timing_short=True)
        self.assertEqual(short_trader.short_gate(china, b, 'virtual', self.tp, DAY), '')
        self.assertEqual(short_trader.short_gate(china, b, 'virtual', self.tp, DAY, manual=True), 'allow_short is off')
        (self.tp.mode_dir('virtual') / 'account.json').unlink()
        cash = self.broker(margin=False)
        self.assertIn('cash account trades long only', short_trader.short_gate(self.on, cash, 'virtual', self.tp, DAY))
        self.assertIn('unknown type', short_trader.short_gate(self.on, DryRunBroker(), 'dry_run', self.tp, DAY))

    def test_manual_day_trades_count_for_the_pdt_rule(self):
        mp = manual.ManualPaths(self.tp, 'live')
        mp.dir.mkdir(parents=True)
        recs = []
        for k in range(3):
            day = DAY - datetime.timedelta(days=k)
            stamp = f"{day}T10:00:00"
            recs += [{'time': stamp, 'event': 'placed', 'intent': {'client_order_id': f'b{k}', 'ticker': 'X', 'side': 'BUY'}},
                     {'time': stamp, 'event': 'placed', 'intent': {'client_order_id': f's{k}', 'ticker': 'X', 'side': 'SELL'}},
                     {'time': stamp, 'event': 'status', 'client_order_id': f'b{k}', 'status': 'FILLED'},
                     {'time': stamp, 'event': 'status', 'client_order_id': f's{k}', 'status': 'FILLED'}]
        mp.ledger_file.write_text('\n'.join(json.dumps(r) for r in recs) + '\n')
        self.assertEqual(short_trader.day_trades(self.tp, 'live', DAY), 3)
        self.assertIn('pattern day trader', short_trader.short_gate(self.on, self.broker(), 'live', self.tp, DAY))

    def trader(self, b, settings=None):
        return manual.ManualTrader('virtual', settings or self.on, self.tp, b, lambda: self.t,
                                   bars_loader=lambda s: self.data.get(s), sleep=lambda s: None)

    def submit(self, **kw) -> manual.Ticket:
        t = manual.Ticket(**{'ticker': 'DUMP', 'side': 'SHORT', 'tranches': [{'price': 10.2, 'shares': 100}],
                             'stop': 10.6, 'targets': [{'price': 9.6, 'shares': 100}], **kw})
        manual.submit(self.tp, 'virtual', t, at('09:58'))
        return t

    def state(self, tid) -> manual.TicketState:
        states, _ = manual.load_book(manual.ManualPaths(self.tp, 'virtual'))
        return next(s for s in states if s.id == tid)

    def test_cash_account_refuses_the_short_ticket(self):
        (self.tp.mode_dir('virtual') / 'account.json').unlink(missing_ok=True)
        b = self.broker(margin=False)
        t = self.submit()
        self.trader(b).run()
        st = self.state(t.id)
        self.assertEqual(st.status, 'refused')
        self.assertIn('cash account trades long only', st.reason)
        self.assertEqual(st.orders, {})

    def test_allow_short_off_refuses(self):
        t = self.submit()
        self.trader(self.broker(), TradeSettings()).run()
        self.assertIn('allow_short is off', self.state(t.id).reason)

    def test_held_long_refuses(self):
        b = self.broker()
        b.positions = lambda: {'DUMP': 10}       # shares the owner holds long
        t = self.submit()
        self.trader(b).run()
        st = self.state(t.id)
        self.assertEqual(st.status, 'refused')
        self.assertIn('holds 10 DUMP long', st.reason)

    def test_short_entry_fills_then_cover_pair_then_done(self):
        b = self.broker()
        t = self.submit()
        self.trader(b).run()
        st = self.state(t.id)
        entry = list(st.orders.values())[0]
        self.assertEqual((entry['side'], entry['order_type'], entry['limit_price'], entry['purpose']),
                         ('SHORT', 'LIMIT', 10.2, 'manual_short'))
        # the pop reaches 10.20: sold short; the next pass places the OCO cover pair
        self.data['DUMP'] = bars({'09:55': (10, 10, 10, 10), '10:05': (10.1, 10.3, 10.0, 10.25)})
        b._bars.clear()
        self.t = at('10:11')
        self.trader(b).run()
        st = self.state(t.id)
        self.assertEqual(st.held, 100)
        covers = sorted((o['side'], o['order_type'], o.get('limit_price') or o.get('stop_price'))
                        for o in st.open_orders('manual_cover'))
        self.assertEqual(covers, [('BUY', 'LIMIT', 9.6), ('BUY', 'STOP_LOSS', 10.6)])
        self.assertEqual(b.short_positions(), {'DUMP': 100})
        args = cli.build_parser().parse_args(['manual-status', '--mode', 'virtual'])
        view = cli.manual_status(args, self.on, self.tp, b, self.t, {}, None)
        self.assertEqual(view['tickets_short'], {'DUMP': 100})
        self.assertEqual(view['tickets_selling'], {})
        self.assertEqual(view['averages']['DUMP'][0]['shares'], -100)
        self.assertEqual(sorted(o['order_type'] for o in view['working_orders'] if o['by'] == 'manual'),
                         ['LIMIT', 'STOP_LOSS'])
        # the drop reaches the target: covered, the ticket is done
        self.data['DUMP'] = bars({'09:55': (10, 10, 10, 10), '10:05': (10.1, 10.3, 10.0, 10.25),
                                  '10:15': (10.0, 10.0, 9.5, 9.55)})
        b._bars.clear()
        self.t = at('10:21')
        self.trader(b).run()
        self.t = at('10:22')
        self.trader(b).run()
        st = self.state(t.id)
        self.assertEqual(st.held, 0)
        self.assertEqual(st.status, 'done')
        self.assertIn('sold short 100', st.reason)
        self.assertEqual(b.short_positions(), {})

    def test_watched_stop_covers_after_hours(self):
        b = self.broker()
        t = self.submit(extended=True)
        self.trader(b).run()                                       # 10:02: the short sale goes in
        self.data['DUMP'] = bars({'09:55': (10, 10, 10, 10), '10:05': (10.1, 10.3, 10.0, 10.25)})
        b._bars.clear()
        self.t = at('10:11')
        self.trader(b).run()                                       # sold short: the OCO cover pair
        self.assertEqual(self.state(t.id).held, 100)
        # after the close the pair becomes a cover target (session ALL) and a watched stop
        self.data['DUMP'] = bars({'09:55': (10, 10, 10, 10), '10:05': (10.1, 10.3, 10.0, 10.25),
                                  '16:00': (10.2, 10.3, 10.1, 10.2)})
        b._bars.clear()
        self.t = at('16:06')
        self.trader(b).run()
        self.trader(b).run()
        st = self.state(t.id)
        self.assertEqual([(o['side'], o['order_type'], o['limit_price']) for o in st.open_orders('manual_cover')],
                         [('BUY', 'LIMIT', 9.6)])
        # the price runs through the stop: the target is cancelled and a buy goes in over the last price
        self.data['DUMP'] = bars({'09:55': (10, 10, 10, 10), '10:05': (10.1, 10.3, 10.0, 10.25),
                                  '16:00': (10.2, 10.3, 10.1, 10.2), '16:05': (10.3, 10.8, 10.3, 10.75)})
        b._bars.clear()
        self.t = at('16:11')
        self.trader(b).run()
        self.trader(b).run()
        ws = [o for o in self.state(t.id).orders.values() if o['leg'] == 'ws']
        self.assertEqual(len(ws), 1)
        self.assertEqual((ws[0]['side'], ws[0]['session']), ('BUY', 'ALL'))
        self.assertGreater(ws[0]['limit_price'], 10.75)

    def test_kill_switch_holds_short_entries(self):
        from osa_sip.broker.risk import KillSwitch
        kill = KillSwitch(self.tp.kill_file, env={})
        kill.trip('test', at('09:00'))
        t = self.submit()
        manual.ManualTrader('virtual', self.on, self.tp, self.broker(), lambda: self.t, kill=kill,
                            bars_loader=lambda s: self.data.get(s), sleep=lambda s: None).run()
        st = self.state(t.id)
        self.assertEqual(st.status, 'active')
        self.assertIn('no new manual short sales', st.blocked)
        self.assertEqual(st.orders, {})

    def test_status_view_short_gate(self):
        args = cli.build_parser().parse_args(['manual-status', '--mode', 'virtual'])
        view = cli.manual_status(args, self.on, self.tp, self.broker(), self.t, {}, None)
        self.assertEqual(view['short'], {'allowed': True, 'why': ''})
        view = cli.manual_status(args, TradeSettings(), self.tp, self.broker(), self.t, {}, None)
        self.assertEqual(view['short'], {'allowed': False, 'why': 'allow_short is off'})


class ManualBarsTests(unittest.TestCase):
    def frame(self):
        idx = pd.DatetimeIndex([datetime.datetime(2026, 10, 28, 15, 55), datetime.datetime(2026, 10, 28, 16, 5),
                                datetime.datetime(2026, 10, 29, 3, 55), datetime.datetime(2026, 10, 29, 4, 0),
                                datetime.datetime(2026, 10, 29, 9, 30), datetime.datetime(2026, 10, 29, 20, 0)]
                               ).tz_localize('America/New_York')
        return pd.DataFrame({'Open': [9, 9.1, 9.2, 9.3, 9.4, 9.5], 'High': [9.2, 9.2, 9.3, 9.6, 9.9, 9.6],
                             'Low': [8.9, 9.0, 9.1, 9.2, 9.3, 9.4], 'Close': [9.05, 9.15, 9.25, 9.5, 9.8, 9.55],
                             'Volume': [1000, 50, 5, 200, 3000, 10]}, index=idx)

    def run_cli(self, *argv, loader=None):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli.main(['manual-bars', '--mode', 'paper', '--data-dir', tmp, *argv], env={},
                              bars_loader=loader, clock=lambda: at('10:00'))
            logs = list(Path(tmp).rglob('*.log'))
            return rc, json.loads(out.getvalue().strip().splitlines()[-1]), logs

    def test_day_bars_and_prior_close(self):
        rc, r, logs = self.run_cli('--ticker', 'dump', '--interval', '5m', loader=lambda s: self.frame())
        self.assertEqual(rc, 0)
        self.assertEqual((r['ticker'], r['interval'], r['day']), ('DUMP', '5m', '2026-10-29'))
        self.assertEqual(r['prior_close'], 9.05)           # the 15:55 bar, not the after-hours 16:05 one
        self.assertEqual(len(r['bars']), 2)                # 4:00 and 9:30: not before 4:00 or from 20:00
        self.assertEqual(r['bars'][1][1:], [9.4, 9.9, 9.3, 9.8, 3000, 9 * 3600 + 30 * 60])
        self.assertEqual(r['last'], 9.8)
        self.assertEqual(logs, [])                         # polled every 5 s: no log file per call

    def test_bad_ticker_and_no_bars(self):
        rc, r, _ = self.run_cli('--ticker', 'BAD$', loader=lambda s: self.frame())
        self.assertEqual(rc, 2)
        self.assertIn('bad ticker', r['error'])
        rc, r, _ = self.run_cli('--ticker', 'NONE', loader=lambda s: pd.DataFrame())
        self.assertEqual((rc, r['bars'], r['error']), (0, [], 'no bars'))

    def test_read_only_command(self):
        self.assertIn('manual-bars', cli.READ_ONLY)
        self.assertNotIn('manual-bars', cli.GATED)


if __name__ == '__main__':
    unittest.main()
