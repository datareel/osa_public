# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The limit flatten's sane price + re-price ladder (broker/flatten_price.py) and the overnight carry (broker/carry.py):
python3 -m unittest tests.test_flatten_carry (from python/osa_sip). Offline: a dry-run broker with Webull-style
quote_details; the alert hook is a list, nothing is ever sent.

The 11/12 (paper) case: the 19:55 flatten priced NTHI 177 / MTRI 36 from bar closes 4.9283 (17:53) and 18.35 (15:59),
never re-priced, nothing filled, both carried overnight and the next day ignored them; on 11/13 04:16 the bids were
1.96 / 7.51 against closes 4.85 / 18.35 and a manual sell from the 7.51 bid sold MTRI about $380 too low.
"""

from __future__ import annotations

import datetime
import json
import logging
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip.broker import carry, flatten_price, planner  # noqa: E402
from osa_sip.broker.ledger import Ledger  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from osa_sip.broker.webull_client import DryRunBroker  # noqa: E402
from test_broker import Harness, v1_settings  # noqa: E402

THU = datetime.date(2026, 11, 12)
FRI = datetime.date(2026, 11, 13)


def et(day, hh, mm, ss=0) -> datetime.datetime:
    return datetime.datetime.combine(day, datetime.time(hh, mm, ss))


def epoch(when: datetime.datetime) -> float:
    return pd.Timestamp(when).tz_localize('America/New_York').timestamp()


def bars(when: datetime.datetime, close: float) -> pd.DataFrame:
    """One minute bars ending with a bar at `when` closing at `close`."""
    idx = pd.date_range(when - datetime.timedelta(minutes=4), when, freq='1min')
    return pd.DataFrame({'Close': [close] * len(idx)}, index=idx)


class QuoteBroker(DryRunBroker):
    """The dry-run broker with Webull-style quote_details (price, trade time, bid, prior close), the account's
    positions and its open-order list. It fills a SELL LIMIT when the market price (prices) is at or over it."""

    def __init__(self):
        super().__init__(10000.0)
        self.q: dict = {}
        self.pos: dict = {}

    def quote_details(self, symbols):
        return {s: dict(self.q[s]) for s in symbols if s in self.q}

    def positions(self):
        return dict(self.pos)

    def open_order_details(self):
        return {cid: {'symbol': o['symbol'], 'side': o['side'], 'order_type': o['order_type'],
                      'quantity': o['quantity'], 'limit_price': o.get('limit_price'), 'status': o['status'],
                      'session': o.get('support_trading_session')}
                for cid, o in self.orders.items() if o['status'] == 'SUBMITTED'}


class Base(unittest.TestCase):
    def setUp(self):
        self.h = Harness(settings=v1_settings(extended_hours=True))
        self.h.broker = QuoteBroker()
        self.alerts = []

    def tearDown(self):
        self.h.close()

    def trader(self, when, loader=None, **kw):
        t = self.h.trader(when, bars_loader=loader, alert=lambda mode, subj, text: self.alerts.append((subj, text)),
                          **kw)
        return t

    def hold(self, day, ticker, shares, cost):
        """A filled entry buy in the day's ledger and the shares in the account."""
        tr = self.trader(et(day, 17, 0))
        cid = planner.client_order_id(day, ticker, 'b1')
        intent = planner.OrderIntent(ticker, 'b1', 'BUY', 'LIMIT', shares, cid, limit_price=cost, purpose='entry',
                                     session='ALL')
        tr.ledger.append('placed', intent=intent.record(), order_id='DRY-' + cid, version=1)
        tr.ledger.append('status', client_order_id=cid, ticker=ticker, status='FILLED', filled_qty=shares,
                         filled_price=cost)
        self.h.broker.pos[ticker] = shares

    def ledger(self, day):
        return self.trader(et(day, 12, 0)).ledger

    def events(self, day, name):
        return [r for r in self.ledger(day).records if r['event'] == name]

    def limits(self, day, ticker):
        """The flatten sell's limits in order: placed, then each re-price."""
        return [r['limit'] for r in self.events(day, 'flatten_price') if r['ticker'] == ticker]


class SanePriceTests(Base):
    def test_assess_junk_bid_refused_and_floor(self):
        s = TradeSettings()
        now = et(FRI, 4, 16)
        fp = flatten_price.assess('MTRI', now, s, {'price': 18.35, 'time': epoch(et(THU, 15, 59)), 'bid': 7.51,
                                                   'prev_close': 18.35})
        self.assertTrue(fp.stale)
        self.assertIsNone(fp.bid)
        self.assertIn('bid 7.51 is 59 % under 18.35', fp.note)
        self.assertEqual(fp.floor, 16.52)
        fresh = flatten_price.assess('RUN', now, s, {'price': 10.0, 'time': epoch(now) - 30, 'bid': 9.95})
        self.assertEqual((fresh.source, fresh.stale, fresh.bid), ('quote', False, 9.95))
        self.assertEqual(flatten_price.ladder_price(fresh, 0, s), (9.95, False))
        self.assertEqual(flatten_price.ladder_price(fresh, 4, s), (9.65, True))     # 9.95 - 3 %, at most step 3

    def test_stale_bar_and_junk_bid_never_sell_under_the_band(self):
        """MTRI at 19:50: the last bar is 15:59 (18.35), the quote's trade is as old, the bid is a junk 7.51 and the
        market trades at 7.60: every limit stays at or over the 16.52 floor (nothing sold at 7.60), an ERROR, an
        alert and a flatten_price_stale line."""
        self.hold(THU, 'MTRI', 36, 18.0)
        b = self.h.broker
        b.q['MTRI'] = {'price': 18.35, 'time': epoch(et(THU, 15, 59)), 'bid': 7.51, 'prev_close': 18.35}
        b.prices['MTRI'] = 7.60
        loader = lambda s: bars(et(THU, 15, 59), 18.35)      # noqa: E731
        with self.assertLogs('osa_sip.broker', logging.ERROR) as logs:
            out = self.trader(et(THU, 19, 50), loader).scheduled_flatten()
        self.assertIn('not filled yet: MTRI', out)
        self.assertTrue(any('STALE' in m for m in logs.output))
        lims = self.limits(THU, 'MTRI')
        self.assertTrue(lims and min(lims) >= 16.52, lims)
        self.assertEqual(lims[0], round(18.35 * 0.98, 2))
        self.assertEqual(self.ledger(THU).state().held()['MTRI'].shares, 36)       # not sold at 7.60
        self.assertEqual(len(self.events(THU, 'flatten_price_stale')), 1)
        self.assertTrue(any('stale flatten price MTRI' in a[0] for a in self.alerts))

    def test_ladder_reprices_then_final_marketable_limit(self):
        """A fresh quote (trade 30 s old, bid 9.95, market 9.50): placed at the bid, re-priced 1 / 2 / 3 % under it
        every 30 s, then the final limit at the bid less max(5 %, 5 cents) fills."""
        self.h.settings = v1_settings(extended_hours=True, ext_flatten_final_pct=5.0)
        self.hold(THU, 'RUN', 50, 9.8)
        b = self.h.broker
        now = et(THU, 19, 50)
        b.q['RUN'] = {'price': 10.0, 'time': epoch(now) - 30, 'bid': 9.95, 'prev_close': 9.9}
        b.prices['RUN'] = 9.50
        out = self.trader(now).scheduled_flatten()
        self.assertEqual(self.limits(THU, 'RUN'), [9.95, 9.85, 9.75, 9.65, 9.45])
        steps = self.events(THU, 'flatten_price')
        self.assertTrue(steps[-1]['final'])
        self.assertNotIn('not filled yet', out)
        self.assertEqual(self.ledger(THU).state().held(), {})
        self.assertEqual(sum(1 for c in b.calls if c[0] == 'replace'), 4)

    def test_final_limit_is_in_by_19_58_30(self):
        """A flatten that starts late (19:57:30): its first re-price is the final one (due by 19:58:30)."""
        self.hold(THU, 'RUN', 50, 9.8)
        b = self.h.broker
        now = et(THU, 19, 57, 30)
        b.q['RUN'] = {'price': 10.0, 'time': epoch(now) - 30, 'bid': 9.95}
        b.prices['RUN'] = 9.0
        self.trader(now).flatten()
        steps = self.events(THU, 'flatten_price')
        self.assertEqual([s.get('final', False) for s in steps[:2]], [False, True])
        self.assertEqual(steps[1]['limit'], 9.65)

    def test_regular_session_market_flatten_unchanged(self):
        h = Harness()
        try:
            self.assertEqual(planner.flatten_intent('RUN', 5, THU).order_type, 'MARKET')
        finally:
            h.close()


class CarryTests(Base):
    def carried(self):
        """11/12: NTHI 177 / MTRI 36, stale bars (4.9283 @ 17:53, 18.35 @ 15:59), no fresh quotes, nothing fills."""
        self.hold(THU, 'NTHI', 177, 5.10)
        self.hold(THU, 'MTRI', 36, 19.0)
        b = self.h.broker
        b.q['NTHI'] = {'price': 4.9283, 'time': epoch(et(THU, 17, 53)), 'prev_close': 4.85}
        b.q['MTRI'] = {'price': 18.35, 'time': epoch(et(THU, 15, 59)), 'prev_close': 18.35}
        b.prices.update({'NTHI': 1.0, 'MTRI': 1.0})                      # no buyer anywhere near
        closes = {'NTHI': (et(THU, 17, 53), 4.9283), 'MTRI': (et(THU, 15, 59), 18.35)}
        self.loader = lambda s: bars(*closes[s])                         # noqa: E731
        return self.trader(et(THU, 19, 50), self.loader).scheduled_flatten()

    def test_1112_replay_what_the_new_code_prices(self):
        """The 11/12 19:50 flatten under the new code: stale -> ERROR + alert per ticker; the ladder (no sane bid:
        the stale close less 2 %, then 1-3 % more, then the final) never under the floor (close less 10 %)."""
        out = self.carried()
        self.assertIn('not filled yet: MTRI, NTHI', out)
        self.assertEqual(self.limits(THU, 'NTHI'), [4.83, 4.78, 4.73, 4.68])         # floor 4.44
        self.assertEqual(self.limits(THU, 'MTRI'), [17.98, 17.8, 17.62, 17.44])      # floor 16.52
        self.assertEqual(len(self.events(THU, 'flatten_price_stale')), 2)

    def test_carry_alarm_writes_the_line_the_file_and_alerts(self):
        self.carried()
        (line,) = self.events(THU, 'overnight_carry')
        self.assertEqual(sorted(line['held']), ['MTRI', 'NTHI'])
        self.assertEqual(line['held']['NTHI']['shares'], 177)
        path = self.h.paths.mode_dir('dry_run') / 'carry_2026-11-12.json'
        data = json.loads(path.read_text())
        self.assertEqual((data['day'], data['mode'], data['held']['MTRI']['shares']), ('2026-11-12', 'dry_run', 36))
        self.assertEqual(len(data['working']), 2)
        self.assertTrue(any('overnight carry' in a[0] for a in self.alerts))
        # a second flatten call: nothing new to sell, the working sells named (was 'nothing held')
        out = self.trader(et(THU, 19, 55), self.loader).flatten()
        self.assertIn('nothing new to sell; still working: MTRI, NTHI', out)
        # the first cycle after 20:00: the carry is reported again (unchanged: no second line, no second alert)
        n = len(self.alerts)
        out = self.trader(et(THU, 20, 1), self.loader).cycle()
        self.assertIn('OVERNIGHT CARRY', out)
        self.assertEqual(len(self.events(THU, 'overnight_carry')), 1)
        self.assertEqual(len(self.alerts), n)

    def test_next_day_adopts_cancels_old_orders_and_flattens_sanely(self):
        """11/13 04:16: bids 1.96 / 7.51 (closes 4.85 / 18.35). The carry is booked into today's ledger, the old
        osa261112 flatten sells are adopted under the widened prefix and cancelled, and the new sells are priced
        from the sane reference, never the junk bids."""
        self.carried()
        b = self.h.broker
        old = sorted(cid for cid, o in b.orders.items() if o['status'] == 'SUBMITTED')
        self.assertTrue(all(c.startswith('osa261112') for c in old) and len(old) == 2, old)
        b.q['NTHI'] = {'price': 4.9283, 'time': epoch(et(THU, 17, 53)), 'bid': 1.96, 'prev_close': 4.85}
        b.q['MTRI'] = {'price': 18.35, 'time': epoch(et(THU, 15, 59)), 'bid': 7.51, 'prev_close': 18.35}
        b.prices.update({'NTHI': 1.96, 'MTRI': 7.51})                    # only the junk bids would trade
        tr = self.trader(et(FRI, 4, 16), self.loader)
        out = tr.cycle()
        self.assertIn('overnight carry', out)
        adopted = self.events(FRI, 'adopted_carry')
        self.assertEqual(sorted((r['ticker'], r['shares'], r['from_day']) for r in adopted),
                         [('MTRI', 36, '2026-11-12'), ('NTHI', 177, '2026-11-12')])
        state = self.ledger(FRI).state()
        self.assertEqual(state.held()['NTHI'].shares, 177)
        self.assertEqual(state.bought_cost(), 0.0)                       # yesterday's cost: not today's spending
        self.assertEqual(tr.account_held_outside(), set())               # the trader's own again
        for cid in old:                                                  # adopted, then cancelled
            self.assertTrue(state.orders[cid].get('placed_at'))
            self.assertEqual(b.orders[cid]['status'], 'CANCELLED')
        new = [o for o in state.orders.values() if o['purpose'] == 'flatten' and o['client_order_id'].startswith('osa261113')]
        self.assertEqual(sorted(o['ticker'] for o in new), ['MTRI', 'NTHI'])
        self.assertTrue(min(self.limits(FRI, 'MTRI')) >= 16.52, self.limits(FRI, 'MTRI'))
        self.assertTrue(min(self.limits(FRI, 'NTHI')) >= 4.44, self.limits(FRI, 'NTHI'))
        self.assertEqual(state.held()['MTRI'].shares, 36)                # nothing sold at 7.51
        self.assertTrue(any('adopted the overnight carry' in a[0] for a in self.alerts))
        # the market comes back with real trades: the next cycle's re-price sells it
        now = et(FRI, 4, 21)
        b.q['NTHI'] = {'price': 4.80, 'time': epoch(now) - 20, 'bid': 4.78, 'prev_close': 4.85}
        b.q['MTRI'] = {'price': 18.10, 'time': epoch(now) - 20, 'bid': 18.05, 'prev_close': 18.35}
        b.prices.update({'NTHI': 4.80, 'MTRI': 18.10})
        out = self.trader(now, self.loader).cycle()
        self.assertEqual(self.ledger(FRI).state().held(), {}, out)
        self.assertEqual(len(self.events(FRI, 'carry_checked')), 1)
        self.assertFalse(self.events(FRI, 'kill'))                       # marked at the prior close: no daily loss trip
        self.assertEqual(sorted(r['mark'] for r in adopted), [4.9283, 18.35])  # the 19:5x sane reference

    def test_no_carry_file_falls_back_to_the_ledger(self):
        self.hold(THU, 'MTRI', 36, 19.0)                                 # no flatten ran, no carry file
        b = self.h.broker
        b.prices['MTRI'] = 18.0
        b.q['MTRI'] = {'price': 18.1, 'time': epoch(et(FRI, 4, 16)) - 10, 'bid': 18.0, 'prev_close': 18.35}
        self.trader(et(FRI, 4, 16)).cycle()
        (r,) = self.events(FRI, 'adopted_carry')
        self.assertEqual((r['ticker'], r['source']), ('MTRI', 'ledger'))
        self.assertEqual(self.ledger(FRI).state().held(), {})

    def test_off_switches_and_no_carry(self):
        self.h.settings = v1_settings(extended_hours=True, carry_adopt=False)
        self.hold(THU, 'MTRI', 36, 19.0)
        self.trader(et(FRI, 4, 16)).cycle()
        self.assertEqual(self.events(FRI, 'adopted_carry'), [])
        self.assertEqual(carry.old_prefixes([]), [])



class ReviewTests(Base):
    """The 11/13 review of the first version."""

    def test_junk_fresh_trade_never_lowers_the_floor(self):
        """A fresh pre-market print of 7.60 (prior close 18.35): the anchor stays 18.35, the floor 16.52, and the
        trade is marked suspect (an ERROR, an alert)."""
        self.hold(THU, 'MTRI', 36, 18.0)
        b = self.h.broker
        now = et(THU, 19, 50)
        b.q['MTRI'] = {'price': 7.60, 'time': epoch(now) - 20, 'bid': 7.51, 'prev_close': 18.35}
        b.prices['MTRI'] = 7.60
        self.trader(now).scheduled_flatten()
        lims = self.limits(THU, 'MTRI')
        self.assertTrue(lims and min(lims) >= 16.52, lims)
        self.assertEqual(self.ledger(THU).state().held()['MTRI'].shares, 36)
        self.assertEqual(len(self.events(THU, 'flatten_price_suspect')), 1)
        self.assertTrue(any('suspect flatten price MTRI' in a[0] for a in self.alerts))

    def test_junk_high_bid_is_capped_at_the_last_and_ask(self):
        s = TradeSettings()
        now = et(THU, 19, 50)
        fp = flatten_price.assess('RUN', now, s, {'price': 18.2, 'time': epoch(now) - 5, 'bid': 25.0, 'ask': 18.3,
                                                  'prev_close': 18.35})
        self.assertEqual(fp.bid, 18.2)
        self.assertEqual(flatten_price.ladder_price(fp, 0, s), (18.2, False))

    def test_regular_close_from_the_bars(self):
        idx = pd.DatetimeIndex([et(THU, 15, 58), et(THU, 15, 59), et(THU, 16, 0), et(THU, 19, 49)])
        frame = pd.DataFrame({'Close': [18.0, 18.35, 18.4, 17.0]}, index=idx)
        self.assertEqual(flatten_price.regular_close(frame, et(THU, 19, 50)), 18.35)
        self.assertEqual(flatten_price.regular_close(frame, et(FRI, 4, 16)), 18.35)
        self.assertIsNone(flatten_price.regular_close(pd.DataFrame({'Close': [1.0]}), et(THU, 19, 50)))

    def test_the_1950_flatten_waits_to_1959_and_checks_the_carry_in_the_same_run(self):
        self.hold(THU, 'RUN', 50, 9.8)
        b = self.h.broker
        now = et(THU, 19, 50)
        b.q['RUN'] = {'price': 10.0, 'time': epoch(now) - 30, 'bid': 9.95}
        b.prices['RUN'] = 5.0
        slept = []
        tr = self.trader(now)
        tr.sleep = slept.append
        tr.scheduled_flatten()
        self.assertEqual(sum(slept), 540)                                # 19:50 -> 19:59:00
        self.assertEqual(len(self.events(THU, 'overnight_carry')), 1)

    def test_a_second_process_goes_on_from_the_ledger_step(self):
        self.hold(THU, 'RUN', 50, 9.8)
        b = self.h.broker
        now = et(THU, 19, 50)
        b.q['RUN'] = {'price': 10.0, 'time': epoch(now) - 30, 'bid': 9.95}
        b.prices['RUN'] = 5.0
        tr = self.trader(now)
        tr.settings = v1_settings(extended_hours=True, flatten_fill_wait=20, ext_flatten_wait_max=20)
        tr.flatten('kill: test')                                         # steps 0 and 1 (30 s: the wait is 20 s)
        steps = [r['step'] for r in self.events(THU, 'flatten_price')]
        self.assertEqual(steps, [0])
        tr2 = self.trader(et(THU, 19, 51))
        tr2._flatten_ladder(0)
        self.assertEqual([r['step'] for r in self.events(THU, 'flatten_price')], [0, 1])
        tr3 = self.trader(et(THU, 19, 51, 30))
        tr3._flatten_ladder(0)
        self.assertEqual([r['step'] for r in self.events(THU, 'flatten_price')], [0, 1, 2])

    def test_flatten_replaces_reduce_risk(self):
        from osa_sip.broker.trader import _protective
        self.assertTrue(_protective({'purpose': 'flatten'}))
        self.assertTrue(_protective({'purpose': 'exit'}))
        self.assertFalse(_protective({'purpose': 'entry'}))

    def test_a_replace_refused_after_a_fill_is_not_a_reject(self):
        from osa_sip.broker.webull_client import BrokerError
        self.hold(THU, 'RUN', 50, 9.8)
        b = self.h.broker
        now = et(THU, 19, 50)
        b.q['RUN'] = {'price': 10.0, 'time': epoch(now) - 30, 'bid': 9.95}
        b.prices['RUN'] = 5.0
        tr = self.trader(now)
        tr.settings = v1_settings(extended_hours=True, flatten_fill_wait=0, ext_flatten_wait_max=0, carry_alarm=False)
        tr.flatten('kill: test')

        def filled_then_refuse(cid, **kw):
            b.orders[cid].update(status='FILLED', filled_qty=50.0, filled_price=9.95)
            raise BrokerError('replace: order is filled', 417, 'ORDER_NOT_MODIFIABLE')
        b.replace = filled_then_refuse
        self.trader(et(THU, 19, 51))._flatten_ladder(0)
        self.assertEqual(self.events(THU, 'reject'), [])
        self.assertEqual(self.ledger(THU).state().held(), {})

    def test_no_price_at_all_places_nothing_and_alerts(self):
        tr = self.trader(et(THU, 19, 50))
        from osa_sip.broker.ledger import Holding
        h = Holding()                                                    # no cost, no quote, no bars
        h.buy(10, 0.0)
        sold, _ = tr._sell_flatten({'ZZZ': h}, tr.ledger.state(), 'end of day')
        self.assertEqual(sold, [])
        self.assertEqual(len(self.events(THU, 'flatten_no_price')), 1)
        self.assertTrue(any('no price' in a[0] for a in self.alerts))

    def test_default_alert_is_fire_and_forget(self):
        from unittest import mock
        from osa_sip.broker import trader as trader_mod
        with mock.patch('subprocess.Popen') as popen, mock.patch.dict('os.environ', {'OSA_TRADER_ALERTS': 'on'}):
            trader_mod.default_alert('paper', 'subj', 'text')
            trader_mod.default_alert('dry_run', 'subj', 'text')          # never for dry run / virtual
        self.assertEqual(popen.call_count, 2)                           # push + mail, paper only
        self.assertTrue(all(c.kwargs.get('start_new_session') for c in popen.call_args_list))
        self.assertFalse(popen.return_value.wait.called)
        self.assertFalse(popen.return_value.communicate.called)


class AdoptionReviewTests(Base):
    carried = CarryTests.carried

    def test_adoption_subtracts_late_fills_and_other_books_and_leaves_night_orders(self):
        self.carried()
        b = self.h.broker
        # (a) the old MTRI flatten sell filled 10 shares after the carry check (before 20:00)
        (old_m,) = [cid for cid, o in b.orders.items() if o['symbol'] == 'MTRI' and o['status'] == 'SUBMITTED']
        b.orders[old_m]['filled_qty'] = 10.0
        b.pos['MTRI'] = 26
        # (b) the overnight news trader bought 50 NTHI in the evening: the account holds 227
        night = self.h.paths.night_ledger_file('dry_run', THU)
        nl = Ledger(night)
        cid = planner.client_order_id(THU, 'NTHI', 'nb1')
        nl.append('placed', intent=planner.OrderIntent('NTHI', 'nb1', 'BUY', 'LIMIT', 50, cid, limit_price=4.9,
                                                       session='NIGHT').record(), order_id='n1', version=1)
        nl.append('status', client_order_id=cid, ticker='NTHI', status='FILLED', filled_qty=50, filled_price=4.9)
        b.pos['NTHI'] = 227
        # (c) a working night exit with the same osa261112 prefix: never adopted or cancelled
        ncid = planner.client_order_id(THU, 'NTHI', 'nxtv1')
        b.orders[ncid] = {'client_order_id': ncid, 'symbol': 'NTHI', 'side': 'SELL', 'order_type': 'LIMIT',
                          'quantity': '50', 'limit_price': '6.00', 'support_trading_session': 'NIGHT',
                          'status': 'SUBMITTED', 'filled_qty': 0, 'filled_price': None, 'combo': None}
        b.prices.update({'NTHI': 1.0, 'MTRI': 1.0})
        self.trader(et(FRI, 4, 16), self.loader).cycle()
        got = {r['ticker']: r['shares'] for r in self.events(FRI, 'adopted_carry')}
        self.assertEqual(got, {'MTRI': 26, 'NTHI': 177})
        self.assertEqual(b.orders[ncid]['status'], 'SUBMITTED')
        self.assertNotIn(ncid, self.ledger(FRI).state().orders)

    def test_live_never_adopts(self):
        from osa_sip.broker.settings import TradeSettings as TS
        self.assertFalse(TS(carry_adopt=True).live_settings().carry_adopt)
        self.assertFalse(TS(carry_adopt=True).live_rules().carry_adopt)
        self.carried()
        tr = Trader('live', self.h.settings, self.h.paths, self.h.broker, self.h.plan,
                    clock=lambda: et(FRI, 4, 16), sleep=lambda s: None, alert=lambda *a: None)
        self.assertEqual(tr._carry_pass(), '')
        self.assertEqual([r for r in tr.ledger.records if r['event'] == 'adopted_carry'], [])



class ReReviewTests(Base):
    """The second review (c43b40a)."""
    carried = CarryTests.carried

    def test_real_drop_sells_from_the_trade(self):
        """Close 18.35, bid 14.00 / ask 14.10 / last 14.05 (all fresh): a real drop, not a junk print. The trade
        anchors (floor 12.65), the bid is used, the ladder sells, and it alerts 'real drop'."""
        s = TradeSettings()
        now = et(THU, 19, 50)
        q = {'price': 14.05, 'time': epoch(now) - 10, 'bid': 14.00, 'ask': 14.10, 'prev_close': 18.35}
        fp = flatten_price.assess('MTRI', now, s, q)
        self.assertTrue(fp.real_drop and not fp.suspect)
        self.assertEqual((fp.anchor, fp.floor, fp.bid), (14.05, 12.65, 14.0))
        self.hold(THU, 'MTRI', 36, 18.0)
        self.h.broker.q['MTRI'] = q
        self.h.broker.prices['MTRI'] = 13.90
        self.trader(now).scheduled_flatten()
        self.assertEqual(self.limits(THU, 'MTRI')[:2], [14.0, 13.86])
        self.assertEqual(self.ledger(THU).state().held(), {})
        self.assertTrue(any('real drop flatten price MTRI' in a[0] for a in self.alerts))

    def test_a_junk_trade_is_never_the_bid_cap(self):
        s = TradeSettings()
        now = et(THU, 19, 50)
        fp = flatten_price.assess('MTRI', now, s, {'price': 7.60, 'time': epoch(now) - 10, 'bid': 18.0, 'ask': 18.2,
                                                   'prev_close': 18.35})
        self.assertTrue(fp.suspect)
        self.assertEqual(fp.bid, 18.0)                                    # not capped at the 7.60 print

    def test_todays_close_after_1600_without_bars(self):
        s = TradeSettings()
        now = et(THU, 19, 50)
        fp = flatten_price.assess('MTRI', now, s, {'price': 18.0, 'time': epoch(now) - 10, 'close': 18.35,
                                                   'prev_close': 17.0})
        self.assertEqual(fp.prior_close, 18.35)
        mid = flatten_price.assess('MTRI', et(THU, 12, 0), s, {'price': 18.0, 'time': epoch(et(THU, 12, 0)) - 10,
                                                               'close': 18.35, 'prev_close': 17.0})
        self.assertEqual(mid.prior_close, 17.0)                           # in the session: yesterday's close

    def test_the_carry_is_marked_at_the_floor_not_a_junk_reference(self):
        self.hold(THU, 'MTRI', 36, 18.0)
        b = self.h.broker
        now = et(THU, 19, 50)
        b.q['MTRI'] = {'price': 7.60, 'time': epoch(now) - 20, 'prev_close': 18.35}
        b.prices['MTRI'] = 7.60
        self.trader(now).scheduled_flatten()
        data = json.loads((self.h.paths.mode_dir('dry_run') / 'carry_2026-11-12.json').read_text())
        self.assertEqual(data['held']['MTRI']['reference'], 16.52)

    def test_monday_reads_sundays_night_book(self):
        fri, mon, sun = datetime.date(2026, 11, 13), datetime.date(2026, 11, 16), datetime.date(2026, 11, 15)
        self.hold(fri, 'NTHI', 177, 5.10)
        b = self.h.broker
        nl = Ledger(self.h.paths.night_ledger_file('dry_run', sun))
        cid = planner.client_order_id(sun, 'NTHI', 'nb1')
        nl.append('placed', intent=planner.OrderIntent('NTHI', 'nb1', 'BUY', 'LIMIT', 50, cid, limit_price=4.9,
                                                       session='NIGHT').record(), order_id='n1', version=1)
        nl.append('status', client_order_id=cid, ticker='NTHI', status='FILLED', filled_qty=50, filled_price=4.9)
        b.pos['NTHI'] = 200                                              # 177 carried, sold 27 by hand, 50 night
        b.prices['NTHI'] = 1.0
        self.trader(et(mon, 4, 16)).cycle()
        (r,) = self.events(mon, 'adopted_carry')
        self.assertEqual((r['shares'], r['from_day']), (150, '2026-11-13'))

    def test_the_wait_ends_by_the_wall_clock(self):
        self.hold(THU, 'RUN', 50, 9.8)
        b = self.h.broker
        start = et(THU, 19, 50)
        b.q['RUN'] = {'price': 10.0, 'time': epoch(start) - 30, 'bid': 9.95}
        b.prices['RUN'] = 5.0
        ticks = {'n': 0}

        def clock():                                                     # every read: 20 s later (slow syncs)
            ticks['n'] += 1
            return start + datetime.timedelta(seconds=20 * ticks['n'])
        tr = Trader('dry_run', self.h.settings, self.h.paths, b, self.h.plan, clock=clock,
                    kill=None, sleep=lambda s: None, alert=lambda *a: None)
        tr.now = start
        tr.flatten()
        self.assertLessEqual(clock() - start, datetime.timedelta(seconds=20 * 400))
        flat = [r for r in tr.ledger.records if r['event'] == 'flatten_price']
        self.assertGreaterEqual(max(r['step'] for r in flat), 3)        # the ladder ran (the final = step 3 here)
        self.assertLess(ticks['n'], 200)                                 # ended by the clock, not 54 sleeps x syncs

    def test_one_sync_error_does_not_end_the_ladder(self):
        from osa_sip.broker.webull_client import BrokerError
        self.hold(THU, 'RUN', 50, 9.8)
        b = self.h.broker
        now = et(THU, 19, 50)
        b.q['RUN'] = {'price': 10.0, 'time': epoch(now) - 30, 'bid': 9.95}
        b.prices['RUN'] = 5.0
        tr = self.trader(now)
        real, calls = tr._sync, {'n': 0}

        def flaky():
            calls['n'] += 1
            if calls['n'] == 4:
                raise BrokerError('order detail: connection reset', None, '')
            return real()
        tr._sync = flaky
        tr.scheduled_flatten()
        self.assertEqual(calls['n'] > 4, True)
        self.assertEqual(max(r['step'] for r in self.events(THU, 'flatten_price')), 3)   # steps 1-3 after the error

    def test_a_replace_the_order_guard_refuses_logs_no_step(self):
        self.hold(THU, 'RUN', 50, 9.8)
        b = self.h.broker
        now = et(THU, 19, 50)
        b.q['RUN'] = {'price': 10.0, 'time': epoch(now) - 30, 'bid': 9.95}
        b.prices['RUN'] = 5.0
        tr = self.trader(now)
        tr.settings = v1_settings(extended_hours=True, flatten_fill_wait=0, ext_flatten_wait_max=0, carry_alarm=False)
        tr.flatten('kill: test')
        tr2 = self.trader(et(THU, 19, 51))
        tr2.order_rate.admit = lambda *a, **k: 'order cap'
        tr2._guard_refuse = lambda *a, **k: None
        self.assertEqual(tr2._flatten_ladder(0), [])
        self.assertEqual([r['step'] for r in self.events(THU, 'flatten_price')], [0])

    def test_the_carry_at_the_open_is_a_marketable_limit_from_a_fresh_quote(self):
        self.carried()
        b = self.h.broker
        for cid, o in b.orders.items():
            o['status'] = 'CANCELLED'                                    # the DAY sells expired at 20:00
        self.h.settings = v1_settings(extended_hours=False)
        now = et(FRI, 9, 31)
        b.q['MTRI'] = {'price': 18.10, 'time': epoch(now) - 5, 'bid': 18.05, 'ask': 18.15, 'prev_close': 18.35}
        b.q['NTHI'] = {'price': 4.80, 'time': epoch(now) - 5, 'bid': 4.78, 'ask': 4.82, 'prev_close': 4.85}
        b.prices.update({'MTRI': 1.0, 'NTHI': 1.0})
        self.trader(now, self.loader).cycle()
        new = [o for o in self.ledger(FRI).state().orders.values() if o['client_order_id'].startswith('osa261113')]
        self.assertEqual(sorted((o['ticker'], o['order_type']) for o in new), [('MTRI', 'LIMIT'), ('NTHI', 'LIMIT')])
        lim = {o['ticker']: o['limit_price'] for o in new}
        self.assertEqual(lim, {'MTRI': 17.51, 'NTHI': 4.64})             # bid - 3 %: marketable, never MARKET

    def test_the_carry_wait_stays_inside_the_cycle(self):
        self.carried()
        self.h.settings = v1_settings(extended_hours=True, carry_flatten_wait=400)
        slept = []
        tr = self.trader(et(FRI, 4, 16), self.loader)
        tr.sleep = slept.append
        tr.cycle()
        self.assertLessEqual(sum(slept), 200)



class FinalReviewTests(Base):
    """The final review (a9ca649): a real drop needs bid AND ask under the floor, and an extreme one confirmation."""
    carried = CarryTests.carried

    def test_a_crossed_or_one_sided_quote_is_never_a_real_drop(self):
        s = TradeSettings()
        now = et(FRI, 4, 16)
        for q in ({'bid': 18.0, 'ask': 7.70}, {'ask': 7.70}, {'bid': 7.51}):
            fp = flatten_price.assess('MTRI', now, s, {'price': 7.60, 'time': epoch(now) - 5, 'prev_close': 18.35, **q})
            self.assertTrue(fp.suspect and not fp.real_drop, q)
            self.assertEqual(fp.floor, 16.52)
            self.assertGreaterEqual(flatten_price.ladder_price(fp, 4, s)[0], 16.52)

    def adopt(self, quotes, prices, **kw):
        self.carried()
        b = self.h.broker
        for cid, o in b.orders.items():
            o['status'] = 'CANCELLED'                                    # the DAY sells expired at 20:00
        now = et(FRI, 4, 16)
        for t, q in quotes.items():
            b.q[t] = {'time': epoch(now) - 5, **q}
        b.prices.update(prices)
        self.trader(now, self.loader, **kw).cycle()
        return self.ledger(FRI).state()

    def test_adoption_junk_print_and_bid_with_a_high_or_no_ask_holds_at_the_floor(self):
        for ask in (18.4, None):
            self.tearDown(); self.setUp()                                # noqa: E702
            q = {'price': 7.60, 'bid': 7.51, 'prev_close': 18.35, **({'ask': ask} if ask else {})}
            state = self.adopt({'MTRI': q}, {'MTRI': 7.55, 'NTHI': 1.0})
            self.assertEqual(state.held()['MTRI'].shares, 36, ask)
            self.assertGreaterEqual(min(self.limits(FRI, 'MTRI')), 16.52)
            self.assertTrue(any('suspect flatten price MTRI' in a[0] for a in self.alerts), ask)

    def test_adoption_moderate_real_drop_sells_on_the_ladder(self):
        """15 % under the close, bid and ask agree: sold without confirmation."""
        q = {'price': 15.60, 'bid': 15.55, 'ask': 15.65, 'prev_close': 18.35}
        state = self.adopt({'MTRI': q}, {'MTRI': 15.55, 'NTHI': 1.0})
        self.assertNotIn('MTRI', state.held())
        self.assertEqual(self.limits(FRI, 'MTRI')[0], 15.55)
        self.assertTrue(any('real drop flatten price MTRI' in a[0] for a in self.alerts))

    def test_adoption_extreme_drop_needs_confirmation(self):
        """11/13 NTHI 04:16: Webull 1.96 / 2.00 with a 1.98 print, close 4.85 (59 %). Unconfirmed: held at the
        floor with an alert; with the Alpaca SIP trade at 1.97 it sells on the ladder."""
        q = {'price': 1.98, 'bid': 1.96, 'ask': 2.00, 'prev_close': 4.85}
        state = self.adopt({'NTHI': q}, {'NTHI': 1.97, 'MTRI': 1.0})
        self.assertEqual(state.held()['NTHI'].shares, 177)
        self.assertGreaterEqual(min(self.limits(FRI, 'NTHI')), 4.37)                 # 4.85 less 10 %
        alerts = [a for a in self.alerts if 'NTHI' in a[0] and 'suspect' in a[0]]
        self.assertTrue(alerts and 'unconfirmed extreme drop' in alerts[0][1] and 'sell by hand' in alerts[0][1])
        # with the SIP tape confirming the level
        self.tearDown(); self.setUp()                                    # noqa: E702
        sip = lambda syms: {s: {'price': 1.97, 'time': epoch(et(FRI, 4, 16)) - 10} for s in syms}   # noqa: E731
        state = self.adopt({'NTHI': q}, {'NTHI': 1.97, 'MTRI': 1.0}, sip_quotes=sip)
        self.assertNotIn('NTHI', state.held())
        self.assertEqual(self.limits(FRI, 'NTHI')[0], 1.96)

    def test_extreme_drop_confirmed_by_recent_bars(self):
        s = TradeSettings()
        now = et(FRI, 4, 16)
        idx = pd.date_range(now - datetime.timedelta(minutes=3), now - datetime.timedelta(minutes=1), freq='1min')
        frame = pd.DataFrame({'Close': [1.97, 1.98, 1.97], 'Volume': [500, 800, 300]}, index=idx)
        q = {'price': 1.98, 'time': epoch(now) - 5, 'bid': 1.96, 'ask': 2.00, 'prev_close': 4.85}
        self.assertTrue(flatten_price.assess('NTHI', now, s, q, bars1m=frame).real_drop)
        self.assertTrue(flatten_price.assess('NTHI', now, s, q, frame).unconfirmed)   # the 5 minute bars: never
        frame['Volume'] = [500, 0, 300]                                  # a bar with no volume: not confirmed
        self.assertTrue(flatten_price.assess('NTHI', now, s, q, bars1m=frame).unconfirmed)

    def test_manual_flatten_same_rules(self):
        sys.path.insert(0, str(HERE.parents[2] / 'automate'))
        import osa_manual_flatten as mf
        held, _, note = mf.sane_limit({'bid': 18.0, 'ask': 7.70, 'last': 7.60, 'close': 18.35}, 3, 5, 10)
        self.assertGreaterEqual(held, 16.52)
        held, _, note = mf.sane_limit({'bid': 1.96, 'ask': 2.00, 'last': 1.98, 'close': 4.85}, 3, 5, 10)
        self.assertGreaterEqual(held, 4.36)
        self.assertIn('unconfirmed extreme drop', note)
        sold, _, _ = mf.sane_limit({'bid': 1.96, 'ask': 2.00, 'last': 1.98, 'close': 4.85, 'sip': 1.97,
                                    'sip_time': 1000.0}, 3, 5, 10, now=1100.0)
        self.assertLess(sold, 2.0)
        held, _, note = mf.sane_limit({'bid': 1.96, 'ask': 2.00, 'last': 1.98, 'close': 4.85, 'sip': 1.97,
                                       'sip_time': 1000.0}, 3, 5, 10, now=1400.0)        # SIP trade 400 s old
        self.assertGreaterEqual(held, 4.36)
        held, _, _ = mf.sane_limit({'bid': 1.97, 'last': 1.98, 'close': 4.85, 'sip': 1.97}, 3, 5, 10)   # no time
        self.assertGreaterEqual(held, 4.36)
        held, _, note = mf.sane_limit({'bid': 15.70, 'ask': 15.50, 'last': 15.60, 'close': 18.35}, 3, 5, 10)
        self.assertGreaterEqual(held, 16.52)                             # crossed: never a real drop
        self.assertIn('suspect', note)
        sold, _, _ = mf.sane_limit({'bid': 15.55, 'ask': 15.65, 'last': 15.60, 'close': 18.35}, 3, 5, 10)
        self.assertLess(sold, 15.6)



class FollowUpTests(Base):
    """The 6482449 follow-ups."""
    carried = CarryTests.carried
    adopt = FinalReviewTests.adopt

    def test_a_crossed_quote_under_the_floor_is_not_a_real_drop(self):
        s = TradeSettings()
        now = et(FRI, 4, 16)
        fp = flatten_price.assess('MTRI', now, s, {'price': 15.60, 'time': epoch(now) - 5, 'bid': 15.70, 'ask': 15.50,
                                                   'prev_close': 18.35})
        self.assertTrue(fp.suspect and not fp.real_drop)
        self.assertEqual(fp.floor, 16.52)

    def test_adoption_confirms_on_one_minute_bars_with_volume(self):
        now = et(FRI, 4, 16)
        idx = pd.date_range(now - datetime.timedelta(minutes=3), now - datetime.timedelta(minutes=1), freq='1min')
        m1 = pd.DataFrame({'Close': [1.97, 1.98, 1.97], 'Volume': [500, 800, 300]}, index=idx)
        q = {'price': 1.98, 'bid': 1.96, 'ask': 2.00, 'prev_close': 4.85}
        state = self.adopt({'NTHI': q}, {'NTHI': 1.97, 'MTRI': 1.0}, bars1m=lambda t: m1 if t == 'NTHI' else None)
        self.assertNotIn('NTHI', state.held())
        self.assertTrue(any('1 minute' in str(r.get('note', '')) or '3 recent bars' in str(r.get('note', ''))
                            for r in self.events(FRI, 'flatten_price')))

    def test_one_sip_call_per_pass_for_all_unconfirmed(self):
        calls = []

        def sip(syms):
            calls.append(sorted(syms))
            return {}
        q = {'NTHI': {'price': 1.98, 'bid': 1.96, 'ask': 2.00, 'prev_close': 4.85},
             'MTRI': {'price': 7.40, 'bid': 7.35, 'ask': 7.45, 'prev_close': 18.35}}
        self.h.settings = v1_settings(extended_hours=True, carry_flatten_wait=0)
        self.adopt(q, {'NTHI': 1.0, 'MTRI': 1.0}, sip_quotes=sip)
        self.assertTrue(calls)
        self.assertTrue(all(c == ['MTRI', 'NTHI'] for c in calls), calls)    # one call with both, each pass

    def test_a_sip_failure_pauses_alpaca(self):
        from unittest import mock
        from osa_sip.broker import trader as trader_mod
        fake = mock.MagicMock()
        fake.alpaca_paused.return_value = ''
        fake.alpaca_snapshots.side_effect = OSError('Name or service not known')
        pkg = mock.MagicMock(bars=fake)
        with mock.patch.dict('sys.modules', {'osa_news': pkg, 'osa_news.bars': fake}):
            self.assertEqual(trader_mod.default_sip_quotes(['NTHI']), {})
        fake.pause_alpaca.assert_called_once()
        fake.alpaca_paused.return_value = 'paused'
        fake.alpaca_snapshots.reset_mock()
        with mock.patch.dict('sys.modules', {'osa_news': pkg, 'osa_news.bars': fake}):
            self.assertEqual(trader_mod.default_sip_quotes(['NTHI']), {})
        fake.alpaca_snapshots.assert_not_called()                        # paused: no call at all


if __name__ == '__main__':
    unittest.main()
