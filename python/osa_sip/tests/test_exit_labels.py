# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The trades page / sip_trader_trades.csv Exits labels (report.exit_labels) from the ledger events. 11/09 every
trail exit (GFR, HRTX, SERV, WLDS, XHLD, TLS 2nd leg) and the 15:50 toxic_loss_exit (AEHL, INLF) read "stop"."""

import datetime
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip.broker import report  # noqa: E402
from osa_sip.broker.ledger import Ledger  # noqa: E402

DAY = '2026-11-09'


class Book:
    """Writes a ledger day file record by record (the trader's own event shapes)."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / f"{DAY}.jsonl"
        self.recs = []

    def rec(self, hhmmss, event, **kw):
        self.recs.append({'time': f"{DAY}T{hhmmss}", 'event': event, **kw})

    def order(self, hhmmss, ticker, leg, side, qty, otype='LIMIT', purpose=None, limit=None, stop=None):
        cid = f"osa261109{ticker}{leg}{len(self.recs)}"
        self.rec(hhmmss, 'placed', intent={'ticker': ticker, 'leg': leg, 'side': side, 'order_type': otype,
                                           'quantity': qty, 'client_order_id': cid, 'limit_price': limit,
                                           'stop_price': stop,
                                           'purpose': purpose or ('entry' if side == 'BUY' else 'exit')})
        return cid

    def fill(self, hhmmss, cid, ticker, qty, price):
        self.rec(hhmmss, 'status', client_order_id=cid, ticker=ticker, status='FILLED', filled_qty=qty,
                 filled_price=price)

    def buy(self, hhmmss, ticker, qty, price):
        self.fill(hhmmss, self.order(hhmmss, ticker, 'b1', 'BUY', qty, limit=price), ticker, qty, price)

    def labels(self):
        self.path.write_text(''.join(json.dumps(r) + '\n' for r in self.recs))
        led = Ledger(self.path)
        trades, _ = report.day_trades(datetime.date(2026, 11, 9), led)
        return {t['Ticker']: t['Exits'] for t in trades}, led


class ExitLabelTests(unittest.TestCase):
    def test_every_kind(self):
        b = Book()
        # GFR: exit trail -> 2 5m closes under EMA9 -> the marketable sell (leg xs)
        b.buy('06:00:00', 'GFR', 126, 7.70)
        b.rec('06:10:02', 'plan_exit', ticker='GFR', last=7.73, avg_cost=7.7, exit_plan='exit_trail',
              reason='exit trail: 2 5m closes under EMA9')
        b.fill('06:10:30', b.order('06:10:03', 'GFR', 'xs', 'SELL', 126, limit=7.69), 'GFR', 126, 7.69)
        # TLS: Target 1, then the exit trail sells the rest
        b.buy('12:00:00', 'TLS', 363, 6.29)
        b.fill('13:00:00', b.order('12:59:40', 'TLS', 'x1t', 'SELL', 121, limit=6.49), 'TLS', 121, 6.49)
        b.rec('15:05:22', 'plan_exit', ticker='TLS', last=6.695, avg_cost=6.29, exit_plan='exit_trail', reason='x')
        b.fill('15:05:40', b.order('15:05:26', 'TLS', 'xs', 'SELL', 242, limit=6.68), 'TLS', 242, 6.68)
        # AEHL: toxic_loss_exit at 15:50 (with its session_only_exit line)
        b.buy('10:00:00', 'AEHL', 46, 14.0)
        b.rec('15:50:01', 'toxic_loss_exit', ticker='AEHL', reason='toxic_loss_exit: atm ...')
        b.rec('15:50:01', 'session_only_exit', ticker='AEHL', reason='toxic_loss_exit: atm ... sold at the regular end')
        b.fill('15:50:30', b.order('15:50:13', 'AEHL', 'xs', 'SELL', 46, limit=12.0), 'AEHL', 46, 12.11)
        # EDSA: the first stop (resting STOP_LOSS) -> stop
        b.buy('09:31:00', 'EDSA', 218, 3.47)
        b.fill('09:50:00', b.order('09:32:10', 'EDSA', 'x1s', 'SELL', 218, 'STOP_LOSS', stop=3.12), 'EDSA', 218, 3.12)
        # SENS: the resting stop moved to breakeven, then sold
        b.buy('07:00:00', 'SENS', 85, 11.0)
        cid = b.order('07:01:00', 'SENS', 'x1s', 'SELL', 85, 'STOP_LOSS', stop=10.2)
        b.rec('07:17:16', 'stop_level', ticker='SENS', stop_price=11.01, note='breakeven: high 11.45 = +0.59R')
        b.rec('07:17:17', 'replaced', client_order_id=cid, ticker='SENS', stop_price=11.01)
        b.fill('08:00:00', cid, 'SENS', 85, 11.0)
        # WLDS: the resting stop trailed by the exit trail
        b.buy('11:00:00', 'WLDS', 893, 1.63)
        cid = b.order('11:00:10', 'WLDS', 'x1s', 'SELL', 893, 'STOP_LOSS', stop=1.5)
        b.rec('11:40:00', 'stop_level', ticker='WLDS', stop_price=1.66, note='exit trail: high 1.79 - 1R')
        b.rec('11:40:01', 'replaced', client_order_id=cid, ticker='WLDS', stop_price=1.66)
        b.fill('12:00:00', cid, 'WLDS', 893, 1.66)
        # NWGL: the explosive runner's trailing stop; STAK: the runner EMA9 trail (plan_exit exit_plan runner)
        b.buy('10:50:00', 'NWGL', 142, 5.92)
        cid = b.order('10:50:05', 'NWGL', 'x1s', 'SELL', 142, 'STOP_LOSS', stop=5.03)
        b.rec('10:58:00', 'stop_level', ticker='NWGL', stop_price=7.0, note='explosive runner trail: high 8.32 - 1R')
        b.rec('10:58:01', 'replaced', client_order_id=cid, ticker='NWGL', stop_price=7.0)
        b.fill('11:05:00', cid, 'NWGL', 142, 7.0)
        b.buy('13:00:00', 'STAK', 100, 2.5)
        b.rec('13:30:00', 'plan_exit', ticker='STAK', exit_plan='runner', reason='big gainer rest: 2 5m closes')
        b.fill('13:30:30', b.order('13:30:18', 'STAK', 'xs', 'SELL', 100, limit=2.84), 'STAK', 100, 2.84)
        # CCLD: the runner time stop
        b.buy('09:40:00', 'CCLD', 100, 3.0)
        b.rec('10:41:00', 'plan_exit', ticker='CCLD', model='runner_hod', reason='runner time stop: held 61 min')
        b.fill('10:41:30', b.order('10:41:05', 'CCLD', 'xs', 'SELL', 100, limit=3.1), 'CCLD', 100, 3.1)
        # ACME: the day-end flatten
        b.buy('14:00:00', 'ACME', 10, 5.0)
        b.fill('15:55:30', b.order('15:55:00', 'ACME', 'fx', 'SELL', 10, purpose='flatten', limit=5.1), 'ACME', 10, 5.1)
        # CLRO: a ratchet at the cost of round 1 sold round 1, then a later buy under it (11/02): breakeven twice
        b.buy('09:46:00', 'CLRO', 286, 6.045)
        b.rec('11:33:51', 'stop_level', ticker='CLRO', stop_price=6.05, note='plan: stop raised')
        b.rec('11:35:14', 'ext_stop', ticker='CLRO', last=5.92, stop=6.05)
        b.fill('11:36:04', b.order('11:35:14', 'CLRO', 'xs', 'SELL', 286, limit=5.86), 'CLRO', 286, 5.9)
        b.buy('13:21:04', 'CLRO', 143, 5.32)
        b.rec('13:21:05', 'ext_stop', ticker='CLRO', last=5.27, stop=6.05)
        b.fill('13:22:00', b.order('13:21:06', 'CLRO', 'xs', 'SELL', 143, limit=5.2), 'CLRO', 143, 5.27)
        # IOVA: the plan's own stop over a fill (no stop_level moved it): a stop, not a trail
        b.buy('07:05:16', 'IOVA', 308, 15.94)
        b.rec('07:05:32', 'ext_stop', ticker='IOVA', last=14.8, stop=16.05)
        b.fill('07:10:30', b.order('07:05:32', 'IOVA', 'xs', 'SELL', 308, limit=14.8), 'IOVA', 308, 14.8)
        # INO: an exit refused -> the fallback sell
        b.buy('09:35:00', 'INO', 50, 2.0)
        b.rec('09:40:00', 'exit_fallback', ticker='INO', session='regular')
        b.fill('09:40:30', b.order('09:40:05', 'INO', 'xs', 'SELL', 50, limit=1.9), 'INO', 50, 1.9)
        got, led = b.labels()
        self.assertEqual(got, {'GFR': 'trail', 'TLS': 'T1, trail', 'AEHL': 'toxic', 'EDSA': 'stop', 'SENS': 'breakeven',
                               'WLDS': 'trail', 'NWGL': 'explosive_trail', 'STAK': 'explosive_trail',
                               'CCLD': 'time_stop', 'ACME': 'flatten', 'CLRO': 'breakeven, breakeven',
                               'IOVA': 'stop', 'INO': 'fallback'})
        # without the records: the old labels
        st = led.state()
        self.assertEqual(report._exits(st, 'TLS'), 'T1, stop')
        self.assertEqual(report._exits(st, 'ACME'), 'flatten')

    def test_live_1109_ledger_read_only(self):
        """The real 11/09 paper ledger (read only; skipped where it is not)."""
        path = Path(os.path.expanduser('~/osa_data/trading/webull/paper/2026-11-09.jsonl'))
        if not path.exists():
            self.skipTest('no 11/09 ledger here')
        before = path.stat().st_mtime
        led = Ledger(path)
        trades, _ = report.day_trades(datetime.date(2026, 11, 9), led)
        got = {t['Ticker']: t['Exits'] for t in trades}
        self.assertEqual(path.stat().st_mtime, before)
        for t in ('GFR', 'HRTX', 'SERV', 'WLDS', 'XHLD'):
            self.assertEqual(got[t], 'trail', t)
        self.assertEqual(got['TLS'], 'T1, trail')
        self.assertEqual((got['AEHL'], got['INLF']), ('toxic', 'toxic'))
        self.assertEqual((got['EDSA'], got['NWGL'], got['VSA']), ('stop', 'stop', 'stop, stop'))


if __name__ == '__main__':
    unittest.main()
