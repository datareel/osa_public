# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The virtual broker (osa_sip/broker/virtual.py) and the virtual mode of the SIP trader CLI:
python3 -m unittest tests.test_virtual (from python/osa_sip)
"""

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

import pandas as pd  # noqa: E402

from osa_sip.broker import cli as trader_cli  # noqa: E402
from osa_sip.broker.base import BrokerError  # noqa: E402
from osa_sip.broker.ledger import Ledger  # noqa: E402
from osa_sip.broker.settings import MODES, TradePaths, TradeSettings, check_mode  # noqa: E402
from osa_sip.broker.virtual import VirtualBroker, VirtualModel, ceil_bar, chance, next_weekday  # noqa: E402

DAY = datetime.date(2026, 10, 29)        # a Thursday


def at(hhmm: str, day=DAY) -> datetime.datetime:
    h, m = hhmm.split(':')
    return datetime.datetime.combine(day, datetime.time(int(h), int(m)))


def bars(rows: dict, day=DAY, volume=100000) -> pd.DataFrame:
    """{'HH:MM': (open, high, low, close)} -> 5 minute bars, tz-aware US Eastern like the real loader."""
    idx = [at(k, day) for k in sorted(rows)]
    data = [dict(zip(('Open', 'High', 'Low', 'Close'), rows[k]), Volume=volume) for k in sorted(rows)]
    return pd.DataFrame(data, index=pd.DatetimeIndex(idx).tz_localize('America/New_York'))


def order(cid, side='BUY', kind='LIMIT', qty=100, limit=None, stop=None, session='CORE', symbol='ABC'):
    o = {'client_order_id': cid, 'combo_type': 'NORMAL', 'symbol': symbol, 'instrument_type': 'EQUITY',
         'market': 'US', 'order_type': kind, 'side': side, 'quantity': str(qty), 'entrust_type': 'QTY',
         'time_in_force': 'DAY', 'support_trading_session': session}
    if limit is not None:
        o['limit_price'] = f"{limit:.2f}"
    if stop is not None:
        o['stop_price'] = f"{stop:.2f}"
    return o


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


# A frictionless model: every fill rule off, so the basic tests see the price rules alone
IDEAL = dict(slippage_pct=0.0, participation_pct=100.0, max_order_pct_adv=0.0, through_cents=0.0, through_pct=0.0,
             touch_fill_prob=1.0, fast_range_atr=1e9, ext_liquidity_factor=1.0, ext_slippage_mult=1.0,
             spread_pct=0.0, max_spread_pct=1e9, min_bar_volume=0.0, open_close_factor=1.0)


class VirtualBrokerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'trading' / 'webull' / 'virtual' / 'account.json'
        self.ledgers = self.path.parent
        self.clock = Clock(at('09:37'))
        self.data = {}

    def tearDown(self):
        self.tmp.cleanup()

    def broker(self, cash=10000.0, ideal=True, **kw):
        knobs = dict(IDEAL, **kw) if ideal else kw
        return VirtualBroker(self.path, cash, bars=lambda s: self.data.get(s, pd.DataFrame()), clock=self.clock,
                             ledger_dir=self.ledgers, **knobs)

    def set_bars(self, symbol, rows, day=DAY, volume=100000):
        self.data[symbol] = bars(rows, day, volume)

    def misses(self):
        path = self.ledgers / f"{DAY:%Y-%m-%d}.jsonl"
        return [r for r in Ledger(path).records if r['event'] == 'virtual_miss'] if path.exists() else []

    # ---- accounts and the price rules ----

    def test_new_account_from_settings_and_persists(self):
        b = self.broker(cash=5000)
        self.assertEqual(b.settled_cash(), 5000)
        self.assertEqual(b.account_type(), 'MARGIN')
        saved = json.loads(self.path.read_text())
        self.assertEqual((saved['start_cash'], saved['cash'], saved['margin']), (5000, 5000, True))
        self.assertEqual(self.broker(cash=99).settled_cash(), 5000)      # the file wins over the setting
        self.path.unlink()
        self.assertEqual(self.broker(margin=False).account_type(), 'CASH')

    def test_model_from_trade_settings(self):
        m = VirtualModel.from_settings(TradeSettings(virtual_participation_pct=2.0, virtual_hard_to_borrow=['GME']))
        self.assertEqual((m.participation_pct, m.hard_to_borrow, m.touch_fill_prob), (2.0, ['GME'], 0.3))

    def test_fills_only_on_closed_bars_after_placement(self):
        self.set_bars('ABC', {'09:35': (10, 10.2, 9.0, 10), '09:40': (10, 10.1, 9.95, 10),
                              '09:45': (10, 10.1, 9.80, 9.9)})
        b = self.broker()
        b.update_prices({'ABC': 10.0})
        b.place([order('b1', limit=9.90)])
        self.assertEqual(b.order('b1')['status'], 'SUBMITTED')      # 9:35 started before the order
        self.clock.t = at('09:44')
        self.assertEqual(b.order('b1')['status'], 'SUBMITTED')      # 9:40 not closed yet
        self.clock.t = at('09:46')
        self.assertEqual(b.order('b1')['status'], 'SUBMITTED')      # 9:40 low 9.95: not there
        self.clock.t = at('09:51')
        d = b.order('b1')
        self.assertEqual((d['status'], d['filled_qty'], d['filled_price']), ('FILLED', 100.0, 9.9))
        self.assertEqual(b.positions(), {'ABC': 100})
        self.assertEqual(b.settled_cash(), 10000 - 990)

    def test_stop_first_in_an_oco_pair_and_t1_settlement(self):
        self.set_bars('ABC', {'09:40': (10, 10.0, 9.9, 10), '09:45': (10, 10, 10, 10), '09:50': (9.8, 11.5, 9.0, 9.5)})
        b = self.broker(fee_per_order=1.0)
        b.update_prices({'ABC': 10.0})
        b.place([order('b1', limit=10.0)])
        self.clock.t = at('09:46')
        self.assertEqual(b.order('b1')['status'], 'FILLED')
        b.place([order('t1', side='SELL', limit=11.0), order('s1', side='SELL', kind='STOP_LOSS', stop=9.5)],
                combo_id='oco1')
        self.clock.t = at('09:56')          # the 9:50 bar reaches both: the stop wins
        self.assertEqual((b.order('s1')['status'], b.order('t1')['status']), ('FILLED', 'CANCELLED'))
        self.assertEqual(b.order('s1')['filled_price'], 9.5)
        self.assertEqual(b.positions(), {})
        cash = b.cash_balances()
        self.assertAlmostEqual(cash['settled'], 10000 - 1000 - 2, places=2)     # a fee per filled order
        self.assertAlmostEqual(cash['unsettled'], 950, places=2)
        self.clock.t = at('09:30', next_weekday(DAY))         # Friday: settled
        self.assertAlmostEqual(b.settled_cash(), 10000 - 1002 + 950, places=2)

    def test_extended_hours_only_session_all_limits_pessimistic(self):
        self.clock.t = at('07:01')
        self.set_bars('ABC', {'07:05': (10.5, 10.6, 9.0, 10.4), '07:10': (9.85, 10, 9.8, 9.9)})
        b = self.broker()
        b.update_prices({'ABC': 10.5})
        b.place([order('core', limit=9.95), order('ext', limit=9.95, session='ALL')])
        self.clock.t = at('07:20')
        self.assertEqual(b.order('core')['status'], 'SUBMITTED')     # a CORE order waits for the open
        ext = b.order('ext')
        # 7:05 dipped to 9.00 but opened at 10.50 (a wick: no fill); 7:10 opened at 9.85 <= 9.95: filled
        self.assertEqual((ext['status'], ext['filled_price']), ('FILLED', 9.95))

    def test_watched_stop_sell_fills_a_bar_late(self):
        self.clock.t = at('07:01')
        b = self.broker()
        b.update_prices({'ABC': 10.0})
        b.state['positions']['ABC'] = {'shares': 100, 'cost': 1000.0}
        b.place([order('ABC-xsv1', side='SELL', limit=9.0, session='ALL')])
        self.set_bars('ABC', {'07:05': (9.5, 9.6, 9.4, 9.5), '07:10': (8.8, 9.0, 8.7, 8.9)})
        self.clock.t = at('07:11')
        self.assertEqual(b.order('ABC-xsv1')['status'], 'SUBMITTED')
        self.clock.t = at('07:16')
        # 11/04: a limit sell never fills under its limit. 7:10 opened 8.80 under the 9.00 limit: no fill (it used
        # to fill at the 8.80 open); 7:15 opens at 9.05, over it: filled at the limit
        self.assertEqual(b.order('ABC-xsv1')['status'], 'SUBMITTED')
        self.set_bars('ABC', {'07:05': (9.5, 9.6, 9.4, 9.5), '07:10': (8.8, 9.0, 8.7, 8.9),
                              '07:15': (9.05, 9.1, 9.0, 9.05)})
        self.clock.t = at('07:21')
        b = self.broker()                       # a new process: the new bars (the broker loads them once)
        d = b.order('ABC-xsv1')
        self.assertEqual((d['status'], d['filled_price']), ('FILLED', 9.0))

    def test_market_flatten_and_day_expiry(self):
        self.clock.t = at('15:54')
        self.set_bars('ABC', {'15:55': (10, 10.1, 9.9, 10)})
        b = self.broker()
        b.update_prices({'ABC': 10.0})
        b.state['positions']['ABC'] = {'shares': 50, 'cost': 450.0}
        b.place([order('fl', side='SELL', kind='MARKET', qty=50), order('b2', limit=5.0)])
        self.clock.t = at('16:01')
        self.assertEqual((b.order('fl')['status'], b.order('fl')['filled_price']), ('FILLED', 10.0))
        self.assertEqual(b.order('b2')['status'], 'CANCELLED')       # a CORE DAY order expires at 16:00

    def test_market_order_fills_on_its_own_bar(self):
        """A flatten at 15:55:10 fills on the 15:55 bar (at its close), before the 16:00 expiry."""
        self.clock.t = at('15:55') + datetime.timedelta(seconds=10)
        self.set_bars('ABC', {'15:55': (10, 10.2, 9.8, 9.9)})
        b = self.broker()
        b.update_prices({'ABC': 10.0})
        b.state['positions']['ABC'] = {'shares': 50, 'cost': 450.0}
        b.place([order('fl', side='SELL', kind='MARKET', qty=50)])
        self.clock.t = at('16:00') + datetime.timedelta(seconds=5)
        self.assertEqual((b.order('fl')['status'], b.order('fl')['filled_price']), ('FILLED', 9.9))

    def test_refusals_are_rejects(self):
        b = self.broker(cash=1000)
        b.update_prices({'ABC': 10.0})
        cases = [(order('a', limit=12.0), 'PRICE_AGGRESSIVE'), (order('b', qty=200, limit=10.0), 'BUYING_POWER'),
                 (order('c', side='SELL', limit=10.0), 'INSUFFICIENT_POSITION'),
                 (order('x', side='HOLD', limit=10.0), 'INVALID_SIDE')]
        for o, code in cases:
            with self.assertRaises(BrokerError) as ctx:
                b.place([o])
            self.assertIn(code, ctx.exception.code)
            self.assertEqual(ctx.exception.error_class, 'reject')
        b.place([order('d', qty=60, limit=10.0)])
        with self.assertRaises(BrokerError):             # cash held by the working buy
            b.place([order('e', qty=60, limit=10.0)])
        with self.assertRaises(BrokerError):
            b.place([order('d', qty=1, limit=10.0)])     # duplicate id

    def test_replace_cancel_and_open_order_map(self):
        b = self.broker()
        b.update_prices({'ABC': 10.0})
        b.place([order('b1', limit=9.0)])
        b.replace('b1', limit_price=9.5)
        self.assertEqual(b.state['orders']['b1']['limit_price'], '9.50')
        self.assertEqual(set(b.open_order_map()), {'b1'})
        b.cancel('b1')
        self.assertEqual(b.order('b1')['status'], 'CANCELLED')
        self.assertEqual(b.open_order_map(), {})
        with self.assertRaises(BrokerError):
            b.replace('b1', limit_price=9.0)

    def test_no_bars_no_fill(self):
        b = self.broker()
        b.update_prices({'ZZZ': 10.0})
        b.place([order('z', symbol='ZZZ', limit=10.0)])
        self.clock.t = at('10:30')
        self.assertEqual(b.order('z')['status'], 'SUBMITTED')

    def test_ceil_bar(self):
        self.assertEqual(ceil_bar(at('09:35')), at('09:35'))
        self.assertEqual(ceil_bar(at('09:35') + datetime.timedelta(seconds=1)), at('09:40'))
        self.assertEqual(ceil_bar(at('09:37')), at('09:40'))

    # ---- short selling ----

    def test_short_cover_target_margin_and_pnl(self):
        self.set_bars('ABC', {'09:40': (10, 10.3, 9.9, 10.2), '09:45': (10, 10, 10, 10), '09:50': (9.5, 9.6, 8.8, 9.0)})
        b = self.broker(short_margin_pct=150.0)
        b.update_prices({'ABC': 10.0})
        b.place([order('sh', side='SHORT', limit=10.2)])
        self.clock.t = at('09:46')
        self.assertEqual((b.order('sh')['status'], b.order('sh')['filled_price']), ('FILLED', 10.2))
        self.assertEqual(b.short_positions(), {'ABC': 100})
        self.assertEqual(b.positions(), {})                       # longs only for the trader
        self.assertAlmostEqual(b.settled_cash(), 10000 - 0.5 * 1020, places=2)
        b.place([order('cv', side='BUY', limit=9.0), order('cs', side='BUY', kind='STOP_LOSS', stop=11.0)],
                combo_id='oco')
        self.clock.t = at('09:56')
        self.assertEqual((b.order('cv')['status'], b.order('cs')['status']), ('FILLED', 'CANCELLED'))
        self.assertEqual(b.short_positions(), {})
        self.assertAlmostEqual(b.settled_cash(), 10000 + 100 * (10.2 - 9.0), places=2)

    def test_short_stop_first_mirrored(self):
        self.set_bars('ABC', {'09:40': (10, 10.3, 9.9, 10.2), '09:45': (10, 10, 10, 10),
                              '09:50': (10.0, 11.2, 8.8, 9.0)})
        b = self.broker()
        b.update_prices({'ABC': 10.0})
        b.place([order('sh', side='SHORT', limit=10.2)])
        self.clock.t = at('09:46')
        b.place([order('cv', side='BUY', limit=9.0), order('cs', side='BUY', kind='STOP_LOSS', stop=11.0)],
                combo_id='oco')
        self.clock.t = at('09:56')          # the bar reaches both legs: the stop
        self.assertEqual((b.order('cs')['status'], b.order('cv')['status']), ('FILLED', 'CANCELLED'))
        self.assertEqual(b.order('cs')['filled_price'], 11.0)

    def test_short_gates_and_borrow_fee(self):
        b = self.broker(hard_to_borrow=['GME'])
        b.update_prices({'ABC': 10.0, 'GME': 20.0})
        with self.assertRaisesRegex(BrokerError, 'hard to borrow'):
            b.place([order('g', side='SHORT', symbol='GME', limit=20.0)])
        b.state['positions']['ABC'] = {'shares': 10, 'cost': 100.0}
        with self.assertRaisesRegex(BrokerError, 'holds it long'):
            b.place([order('a', side='SHORT', limit=10.0)])
        with self.assertRaises(BrokerError):
            b.place([order('cov', side='BUY', symbol='ZZZ', limit=5.0, qty=10**7)])     # buying power
        self.path.unlink()
        cash_account = self.broker(margin=False)
        cash_account.update_prices({'ABC': 10.0})
        with self.assertRaisesRegex(BrokerError, 'cash account'):
            cash_account.place([order('c', side='SHORT', limit=10.0)])
        # a short held over two nights pays two nights of borrow fee, none intraday
        self.path.unlink()
        self.set_bars('ABC', {'09:40': (10, 10.3, 9.9, 10.2)})
        b = self.broker(borrow_fee_pct=36.0)
        b.update_prices({'ABC': 10.0})
        b.place([order('sh', side='SHORT', limit=10.2)])
        self.clock.t = at('15:00')
        before = b.settled_cash()
        self.clock.t = at('09:00', DAY + datetime.timedelta(days=2))
        b.update_prices({'ABC': 10.0})
        self.assertAlmostEqual(before - b.settled_cash(), 0.36 / 360 * 100 * 10.0 * 2, places=2)

    # ---- the fill model ----

    def test_volume_participation_partial_fills(self):
        self.set_bars('ABC', {'09:40': (10, 10, 9.8, 9.9), '09:45': (9.9, 10, 9.8, 9.9)}, volume=2000)
        b = self.broker(participation_pct=5.0)             # 5% of 2000 = 100 shares a bar
        b.update_prices({'ABC': 10.0})
        b.place([order('b1', qty=150, limit=9.95)])
        self.clock.t = at('09:46')
        d = b.order('b1')
        self.assertEqual((d['status'], d['filled_qty']), ('PARTIAL_FILLED', 100.0))
        self.clock.t = at('09:51')
        d = b.order('b1')
        self.assertEqual((d['status'], d['filled_qty']), ('FILLED', 150.0))
        self.assertIn('volume_cap', [m['reason'] for m in self.misses()])

    def test_order_over_adv_is_refused(self):
        rows = {'09:40': (10, 10, 9.8, 9.9)}
        prior = bars(rows, DAY - datetime.timedelta(days=1), 10000)
        self.data['ABC'] = pd.concat([prior, bars({'09:35': (10, 10, 10, 10)})])
        b = self.broker(max_order_pct_adv=1.0)              # ADV 10,000: at most 100 shares
        b.update_prices({'ABC': 10.0})
        with self.assertRaisesRegex(BrokerError, 'average daily volume') as ctx:
            b.place([order('big', qty=101, limit=10.0)])
        self.assertEqual(ctx.exception.error_class, 'reject')
        b.place([order('ok', qty=100, limit=10.0)])

    def test_limit_needs_trade_through_and_touch_is_seeded(self):
        self.set_bars('ABC', {'09:40': (10, 10, 9.90, 9.95)})     # touches 9.90 exactly
        b = self.broker(through_cents=0.01, through_pct=0.0, touch_fill_prob=0.0)
        b.update_prices({'ABC': 10.0})
        b.place([order('t0', limit=9.90)])
        self.clock.t = at('09:46')
        self.assertEqual(b.order('t0')['status'], 'SUBMITTED')
        self.assertEqual([m['reason'] for m in self.misses()], ['touch_miss'])
        self.path.unlink()
        b = self.broker(through_cents=0.01, through_pct=0.0, touch_fill_prob=1.0)
        self.clock.t = at('09:37')
        b.update_prices({'ABC': 10.0})
        b.place([order('t1', limit=9.90)])
        self.clock.t = at('09:46')
        self.assertEqual(b.order('t1')['status'], 'FILLED')
        # the same order and bar always draw the same number
        self.assertEqual(chance('t1', at('09:40')), chance('t1', at('09:40')))
        self.assertNotEqual(chance('t1', at('09:40')), chance('t2', at('09:40')))

    def test_fast_market_and_gap(self):
        calm = {f"09:{m:02d}": (10, 10.05, 9.95, 10) for m in range(0, 30, 5)}
        self.set_bars('ABC', {**calm, '09:40': (10, 10.0, 8.0, 9.0)})      # range 2.00 vs ATR 0.10
        b = self.broker(fast_range_atr=2.0)
        b.update_prices({'ABC': 10.0})
        b.place([order('fast', limit=9.5)])
        self.clock.t = at('09:46')
        self.assertEqual(b.order('fast')['status'], 'SUBMITTED')
        self.assertIn('fast_market', [m['reason'] for m in self.misses()])
        # a held position's stop in the same fast bar fills at the bar's low, not the stop
        self.path.unlink()
        self.clock.t = at('09:37')
        b = self.broker(fast_range_atr=2.0)
        b.update_prices({'ABC': 10.0})
        b.state['positions']['ABC'] = {'shares': 100, 'cost': 1000.0}
        b.place([order('st', side='SELL', kind='STOP_LOSS', stop=9.5)])
        self.clock.t = at('09:46')
        self.assertEqual(b.order('st')['filled_price'], 8.0)
        # an entry limit the bar opens past (a gap) does not fill
        self.path.unlink()
        self.set_bars('ABC', {'09:40': (9.0, 9.1, 8.9, 9.0)})
        self.clock.t = at('09:37')
        b = self.broker()
        b.update_prices({'ABC': 9.6})
        b.place([order('gap', limit=9.5)])
        self.clock.t = at('09:46')
        self.assertEqual(b.order('gap')['status'], 'SUBMITTED')
        self.assertIn('gap', [m['reason'] for m in self.misses()])

    def test_halt_and_reopen(self):
        self.set_bars('ABC', {'09:40': (10, 10, 10, 10), '09:45': (9.0, 9.2, 8.9, 9.0)})
        self.data['ABC'].loc[self.data['ABC'].index[0], 'Volume'] = 0          # halted bar
        b = self.broker()
        b.update_prices({'ABC': 10.0})
        b.state['positions']['ABC'] = {'shares': 100, 'cost': 1000.0}
        b.place([order('buy', limit=9.5), order('st', side='SELL', kind='STOP_LOSS', stop=9.8)])
        self.clock.t = at('09:51')
        self.assertEqual(b.order('buy')['status'], 'SUBMITTED')          # no limit fill on the reopen
        self.assertEqual(b.order('st')['filled_price'], 9.0)             # the stop at the reopen (gap) open
        reasons = [m['reason'] for m in self.misses()]
        self.assertIn('halt', reasons)
        self.assertIn('reopen', reasons)

    def test_low_volume_and_wide_spread(self):
        self.set_bars('ABC', {'09:40': (10, 10, 9.0, 9.5)}, volume=50)
        b = self.broker(min_bar_volume=100)
        b.update_prices({'ABC': 10.0})
        b.place([order('lv', limit=9.5)])
        self.clock.t = at('09:46')
        self.assertEqual(b.order('lv')['status'], 'SUBMITTED')
        self.path.unlink()
        self.set_bars('ABC', {'09:40': (10, 10, 9.0, 9.5)}, volume=200)   # thin: range 10.5% of the price
        self.clock.t = at('09:37')
        b = self.broker(min_bar_volume=100, max_spread_pct=3.0)
        b.update_prices({'ABC': 10.0})
        b.place([order('ws', limit=9.6)])
        self.clock.t = at('09:46')
        self.assertEqual(b.order('ws')['status'], 'SUBMITTED')
        reasons = [m['reason'] for m in self.misses()]
        self.assertIn('low_volume', reasons)
        self.assertIn('wide_spread', reasons)

    def test_marketable_pays_half_spread_and_slippage_more_after_hours(self):
        self.set_bars('ABC', {'09:40': (10, 10.1, 9.9, 10)})
        b = self.broker(spread_pct=0.2, slippage_pct=0.1)
        b.update_prices({'ABC': 10.0})
        b.state['positions']['ABC'] = {'shares': 100, 'cost': 1000.0}
        b.place([order('mk', side='SELL', kind='MARKET')])
        self.clock.t = at('09:46')
        self.assertAlmostEqual(b.order('mk')['filled_price'], 10 * (1 - 0.001 - 0.001), places=4)

    def test_open_bar_and_extended_hours_cut_participation(self):
        self.set_bars('ABC', {'09:30': (10, 10, 9.8, 9.9)}, volume=2000)
        self.clock.t = at('09:29')
        b = self.broker(participation_pct=5.0, open_close_factor=0.5)
        b.update_prices({'ABC': 10.0})
        b.place([order('op', qty=100, limit=9.95)])
        self.clock.t = at('09:36')
        self.assertEqual(b.order('op')['filled_qty'], 50.0)            # 5% x 2000 x 0.5
        self.path.unlink()
        self.set_bars('ABC', {'07:05': (9.9, 10, 9.8, 9.9)}, volume=2000)
        self.clock.t = at('07:01')
        b = self.broker(participation_pct=5.0, ext_liquidity_factor=0.5)
        b.update_prices({'ABC': 10.0})
        b.place([order('ex', qty=100, limit=9.95, session='ALL')])
        self.clock.t = at('07:11')
        self.assertEqual(b.order('ex')['filled_qty'], 50.0)

    def test_short_sale_rule_needs_an_up_bar(self):
        prior = bars({'15:55': (10, 10, 10, 10)}, DAY - datetime.timedelta(days=1))
        today = bars({'09:40': (9.0, 9.2, 8.8, 8.9), '09:45': (8.9, 9.3, 8.9, 9.2)})       # down >10%
        self.data['ABC'] = pd.concat([prior, today])
        b = self.broker()
        b.update_prices({'ABC': 9.0})
        b.place([order('ssr', side='SHORT', limit=9.1)])
        self.clock.t = at('09:46')
        self.assertEqual(b.order('ssr')['status'], 'SUBMITTED')         # 9:40 was a down bar
        self.clock.t = at('09:51')
        self.assertEqual(b.order('ssr')['status'], 'FILLED')            # 9:45 an up bar
        self.assertIn('ssr', [m['reason'] for m in self.misses()])


class VirtualModeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_mode_is_known_and_never_needs_a_broker(self):
        self.assertIn('virtual', MODES)
        check_mode('virtual', {})
        tp = TradePaths(self.root)
        self.assertEqual(tp.mode_settings_file('virtual'), self.root / 'trading' / 'trade_settings_paper.json')
        self.assertEqual(tp.ledger_file('virtual', DAY), self.root / 'trading' / 'webull' / 'virtual' / '2026-10-29.jsonl')
        broker = trader_cli.make_broker('virtual', tp, TradeSettings(virtual_cash=2500.0), DAY, env={})
        self.assertIsInstance(broker, VirtualBroker)
        self.assertEqual(broker.settled_cash(), 2500.0)

    def test_cycle_writes_the_same_ledger(self):
        reports = self.root / 'screeners' / 'sip' / 'reports'
        reports.mkdir(parents=True)
        pd.DataFrame([{'Ticker': 'ABC', 'Session_Day': DAY.isoformat(), 'Day_Trade_Score': 80}]) \
            .to_csv(reports / 'sip_daytrade_top10.csv', index=False)
        out = io.StringIO()
        with redirect_stdout(out):
            rc = trader_cli.main(['cycle', '--mode', 'virtual', '--data-dir', str(self.root)], env={},
                                 gate=lambda c, m: (True, ''), bars_loader=lambda s: None,
                                 clock=lambda: at('10:02'))
        self.assertEqual(rc, 0, out.getvalue())
        ledger = TradePaths(self.root).ledger_file('virtual', DAY)
        self.assertTrue(ledger.exists())
        self.assertTrue(Ledger(ledger).records)
        self.assertTrue((self.root / 'trading' / 'webull' / 'virtual' / 'account.json').exists())
        self.assertFalse((self.root / 'trading' / 'webull' / 'paper').exists())

    def test_kill_switch_auto_reset_like_paper(self):
        from osa_sip.broker import risk
        self.assertEqual(risk.AUTO_RESET['virtual'], risk.AUTO_RESET['paper'])


if __name__ == '__main__':
    unittest.main()
