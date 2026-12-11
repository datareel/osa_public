# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The virtual broker for holds (the hold trader, docs/automation/osa_hold_trader.md): time in force (DAY default, GTC across days), the watched stop's
fill_from and the overnight gap, one account per core and model, multi-day positions and T+1:
python3 -m unittest tests.test_virtual_hold (from python/osa_sip)
"""

import datetime
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip.broker.base import BrokerError  # noqa: E402
from osa_sip.broker.virtual import GTC_DAYS, VirtualBroker, hold_account_path, order_end  # noqa: E402
from test_virtual import IDEAL, Clock, order  # noqa: E402

MON, TUE, WED = datetime.date(2026, 11, 2), datetime.date(2026, 11, 3), datetime.date(2026, 11, 4)
FRI, NEXT_MON = datetime.date(2026, 11, 6), datetime.date(2026, 11, 9)


def at(hhmm, day):
    h, m = hhmm.split(':')
    return datetime.datetime.combine(day, datetime.time(int(h), int(m)))


def days_bars(spec: dict, volume=100000) -> pd.DataFrame:
    """{(day, 'HH:MM'): (open, high, low, close)} -> tz-aware 5 minute bars over several days."""
    keys = sorted(spec, key=lambda k: at(k[1], k[0]))
    idx = [at(t, d) for d, t in keys]
    data = [dict(zip(('Open', 'High', 'Low', 'Close'), spec[k]), Volume=volume) for k in keys]
    return pd.DataFrame(data, index=pd.DatetimeIndex(idx).tz_localize('America/New_York'))


def hold_order(cid, side='BUY', kind='LIMIT', qty=10, limit=None, stop=None, tif='DAY', **extra):
    o = order(cid, side=side, kind=kind, qty=qty, limit=limit, stop=stop)
    o['time_in_force'] = tif
    o.update(extra)
    return o


class HoldVirtualTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = hold_account_path(self.root, 'webull', 'tam', True)
        self.clock = Clock(at('09:35', MON))
        self.data = {}

    def tearDown(self):
        self.tmp.cleanup()

    def broker(self, owner={'model': 'tam', 'core': 'main'}, cash=25000.0, **kw):
        return VirtualBroker(self.path, cash, bars=lambda s: self.data.get(s, pd.DataFrame()), clock=self.clock,
                             owner=owner, **dict(IDEAL, **kw))

    def test_account_paths(self):
        self.assertEqual(hold_account_path('/d', 'webull', 'tam', True),
                         Path('/d/trading/webull/virtual_tam/account.json'))
        self.assertEqual(hold_account_path('/d/cores/hold/fam/x', 'webull', 'fam', False),
                         Path('/d/cores/hold/fam/x/trading/webull/virtual/account.json'))

    def test_accounts_never_pool(self):
        self.broker()
        with self.assertRaises(BrokerError):
            self.broker(owner={'model': 'fam', 'core': 'main'})
        with self.assertRaises(BrokerError):
            self.broker(owner=None)                 # SIP may not open a hold account
        sip = self.root / 'trading' / 'webull' / 'virtual' / 'account.json'
        VirtualBroker(sip, 1000.0, clock=self.clock)        # SIP's own account: no owner key, as before
        self.assertNotIn('owner', __import__('json').loads(sip.read_text()))
        with self.assertRaises(BrokerError):
            VirtualBroker(sip, 1000.0, clock=self.clock, owner={'model': 'tam', 'core': 'main'})

    def test_day_is_the_default_and_expires(self):
        b = self.broker()
        o = order('ost1', limit=50.0)
        o.pop('time_in_force')
        b.place([o])
        self.assertEqual(order_end(b.state['orders']['ost1']), at('16:00', MON))
        self.clock.t = at('16:05', MON)
        b.update_prices({})
        self.assertEqual(b.state['orders']['ost1']['status'], 'CANCELLED')
        self.assertEqual(b.state['orders']['ost1']['note'], 'expired (DAY)')

    def test_bad_time_in_force_refused(self):
        with self.assertRaises(BrokerError):
            self.broker().place([hold_order('ost2', limit=50.0, tif='IOC')])

    def test_gtc_limit_fills_days_later(self):
        b = self.broker()
        b.place([hold_order('ost3', limit=48.0, tif='GTC')])
        self.data['ABC'] = days_bars({(MON, '09:40'): (50, 51, 49, 50), (MON, '15:55'): (50, 50.5, 49.5, 50),
                                      (TUE, '09:30'): (49.5, 49.8, 48.5, 49), (WED, '10:00'): (48.5, 48.6, 47.5, 48)})
        self.clock.t = at('16:30', TUE)
        b.update_prices({'ABC': 49.0})
        self.assertEqual(b.state['orders']['ost3']['status'], 'SUBMITTED')     # survived Monday's and Tuesday's close
        self.clock.t = at('10:30', WED)
        b.update_prices({'ABC': 48.0})
        o = b.state['orders']['ost3']
        self.assertEqual((o['status'], o['filled_price']), ('FILLED', 48.0))
        self.assertEqual(b.positions(), {'ABC': 10})

    def test_gtc_expires_after_gtc_days(self):
        b = self.broker()
        b.place([hold_order('ost4', limit=10.0, tif='GTC')])
        self.clock.t = at('15:00', MON) + datetime.timedelta(days=GTC_DAYS)
        b.update_prices({})
        self.assertEqual(b.state['orders']['ost4']['status'], 'SUBMITTED')     # still working on its last day
        self.clock.t = at('16:01', MON) + datetime.timedelta(days=GTC_DAYS)
        b.update_prices({})
        self.assertNotIn('ost4', b.state['orders'])          # expired, then pruned like any old finished order
        self.assertEqual(b.open_order_map(), {})

    def test_position_carries_and_settles_t_plus_1(self):
        b = self.broker()
        self.data['ABC'] = days_bars({(MON, '09:40'): (50, 51, 49, 50), (FRI, '15:00'): (55, 56, 54.5, 55)})
        b.place([hold_order('ost5', limit=50.0)])
        self.clock.t = at('10:00', MON)
        b.update_prices({'ABC': 50.0})
        self.assertEqual(b.positions(), {'ABC': 10})
        self.clock.t = at('14:56', FRI)
        b.place([hold_order('ost6', side='SELL', limit=55.0)])
        self.clock.t = at('15:10', FRI)
        b.update_prices({'ABC': 55.0})
        self.assertEqual(b.positions(), {})
        cash = b.cash_balances()
        self.assertEqual(cash['unsettled'], 550.0)                 # Friday's sale settles Monday
        self.clock.t = at('09:00', NEXT_MON)
        self.assertEqual(b.cash_balances()['settled'], 25000.0 - 500.0 + 550.0)

    def test_overnight_gap_through_a_watched_stop_fills_at_the_open(self):
        b = self.broker(slippage_pct=0.1)
        self.data['ABC'] = days_bars({(MON, '09:40'): (50, 51, 49, 50), (MON, '15:55'): (50, 50, 49.5, 49.8),
                                      (TUE, '09:30'): (44.0, 45.0, 43.5, 44.5), (TUE, '09:35'): (44.5, 46, 44, 45.5)})
        b.place([hold_order('ost7', limit=50.0)])
        self.clock.t = at('10:00', MON)
        b.update_prices({'ABC': 50.0})
        # Tuesday 09:41: the trader's stop watch sees the 09:30 bar opened under the 46.00 stop
        self.clock.t = at('09:41', TUE)
        b.place([hold_order('ostxw7', side='SELL', kind='STOP_LOSS', stop=46.0, fill_from=at('09:30', TUE).isoformat())])
        b.update_prices({'ABC': 45.5})
        o = b.state['orders']['ostxw7']
        self.assertEqual(o['status'], 'FILLED')
        self.assertAlmostEqual(o['filled_price'], round(44.0 * (1 - 0.001), 4))   # the open, less the slippage
        self.assertEqual(b.positions(), {})

    def test_watched_stop_inside_the_day_fills_at_the_stop(self):
        b = self.broker()
        self.data['ABC'] = days_bars({(MON, '09:40'): (50, 51, 49, 50), (TUE, '11:00'): (47, 47.2, 45.5, 46.5)})
        b.place([hold_order('ost8', limit=50.0)])
        self.clock.t = at('10:00', MON)
        b.update_prices({'ABC': 50.0})
        self.clock.t = at('11:07', TUE)
        b.place([hold_order('ostxw8', side='SELL', kind='STOP_LOSS', stop=46.0, fill_from=at('11:00', TUE).isoformat())])
        b.update_prices({'ABC': 46.5})
        self.assertEqual(b.state['orders']['ostxw8']['filled_price'], 46.0)


if __name__ == '__main__':
    unittest.main()
