# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The hold trader (docs/automation/osa_hold_trader.md, osa_sip/broker/hold.py): TAM / FAM plans into virtual orders, the book and ledger,
the watched stop, budgets, settled cash, ids, modes, kill, and the replay:
python3 -m unittest tests.test_hold_trader (from python/osa_sip)
"""

import datetime
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import pandas as pd  # noqa: E402

from osa_sip.broker import hold, hold_replay, report  # noqa: E402
from osa_sip.broker.ledger import Ledger  # noqa: E402

MON = datetime.date(2026, 11, 2)
TUE, WED, THU, FRI = (MON + datetime.timedelta(days=i) for i in (1, 2, 3, 4))
IDEAL = dict(slippage_pct=0.0, participation_pct=100.0, max_order_pct_adv=0.0, through_cents=0.0, through_pct=0.0,
             touch_fill_prob=1.0, fast_range_atr=1e9, ext_liquidity_factor=1.0, ext_slippage_mult=1.0,
             spread_pct=0.0, max_spread_pct=1e9, min_bar_volume=0.0, open_close_factor=1.0)


def at(day, hhmm, sec=0):
    h, m = hhmm.split(':')
    return datetime.datetime.combine(day, datetime.time(int(h), int(m), sec))


def plan(ticker='ABC', issued=None, model='tam', entry=(48.0, 50.0), stop=44.0, adds=((47.0, 0.25), (45.5, 0.25)),
         targets=((54.0, 1 / 3), (58.0, 0.5), (63.0, 1.0)), status='WAITING', closed=None, close_reason='',
         stop_rule='low', entry_by=None, max_hold=None):
    issued = issued or at(MON - datetime.timedelta(days=3), '20:30')
    return {'id': f"{model}-{ticker}-{issued:%Y%m%d%H%M}", 'model': model, 'product': ticker, 'issued': issued.isoformat(),
            'entry_low': entry[0], 'entry_high': entry[1], 'entry_weight': 0.5,
            'entry_by': (entry_by or at(WED, '16:00')).isoformat(),
            'adds': [{'label': f'Add {i}', 'price': p, 'weight': w, 'filled': None} for i, (p, w) in enumerate(adds, 1)],
            'stop': stop, 'current_stop': stop, 'stop_rule': stop_rule,
            'targets': [{'label': f'Sell {i}', 'price': p, 'part': part, 'eta': at(FRI, '16:00').isoformat(), 'hit': None}
                        for i, (p, part) in enumerate(targets, 1)],
            'max_hold': (max_hold or at(FRI + datetime.timedelta(days=60), '16:00')).isoformat(),
            'breakeven_after': 1 if model == 'tam' else None, 'status': status,
            'closed': closed.isoformat() if closed else None, 'close_reason': close_reason, 'score': 70.0,
            'result_pct': None}


def bars(spec: dict, volume=200000) -> pd.DataFrame:
    """{(day, 'HH:MM'): (o, h, l, c)} -> naive 5 minute bars."""
    keys = sorted(spec, key=lambda k: at(*k))
    return pd.DataFrame([dict(zip(('Open', 'High', 'Low', 'Close'), spec[k]), Volume=volume) for k in keys],
                        index=pd.DatetimeIndex([at(*k) for k in keys]))


def flat(day, price, start='09:30', end='15:55', **over):
    """A flat day of bars at `price`, with some bars overridden: {'HH:MM': (o, h, l, c)}."""
    out, t = {}, at(day, start)
    while t <= at(day, end):
        k = (day, f"{t:%H:%M}")
        out[k] = over.get(f"{t:%H:%M}", (price, price + 0.1, price - 0.1, price))
        t += datetime.timedelta(minutes=5)
    return out


class Case(unittest.TestCase):
    model = 'tam'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        _dev = mock.patch.dict(os.environ, {'OSA_DEV_DATA': str(self.root)})    # DEV's data root: the dev cores'
        _dev.start()
        self.addCleanup(_dev.stop)
        self.paths = hold.HoldPaths(self.root, self.model, 'virtual')
        self.clock = [at(MON, '09:30')]
        self.spec = {}
        self.plans = []
        self.settings = hold.HoldSettings(start_day=(MON - datetime.timedelta(days=7)).isoformat(), virtual=IDEAL)

    def tearDown(self):
        self.tmp.cleanup()

    def bars_fn(self, symbol):
        b = bars({k[1:]: v for k, v in self.spec.items() if k[0] == symbol}) if any(
            k[0] == symbol for k in self.spec) else pd.DataFrame()
        return b[b.index < self.clock[0]] if len(b) else b

    def trader(self, broker=None):
        clock = lambda: self.clock[0]       # noqa: E731
        broker = broker or hold.make_broker('virtual', self.paths, self.settings, 'main', bars=self.bars_fn,
                                            clock=clock)
        self.broker = broker
        return hold.HoldTrader(self.model, self.paths, self.settings, broker, bars=self.bars_fn, clock=clock,
                               plans=lambda: self.plans)

    def add_bars(self, symbol, spec):
        self.spec.update({(symbol,) + k: v for k, v in spec.items()})

    def run_at(self, t, trader, kind='cycle'):
        self.clock[0] = t
        trader._bars.clear()
        self.broker._bars.clear()
        return trader.cycle(t) if kind == 'cycle' else trader.stops(t)

    def records(self, day):
        return Ledger(self.paths.ledger(day)).records


class TamTraderTests(Case):
    def test_plan_to_orders_targets_breakeven_and_labels(self):
        self.plans = [plan()]
        self.add_bars('ABC', flat(MON, 49.5))
        self.add_bars('ABC', flat(TUE, 52.0, **{'11:00': (52.0, 54.5, 52.0, 54.2)}))
        self.add_bars('ABC', flat(WED, 54.0, **{'10:00': (52.0, 52.0, 49.0, 49.5)}))
        t = self.trader()
        self.run_at(at(MON, '09:31'), t)                 # before entry_at: nothing
        self.assertEqual(t.book['positions'], {})
        self.run_at(at(MON, '09:35', 20), t)
        pos = t.book['positions'][self.plans[0]['id']]
        (cid, o), = pos['orders'].items()
        self.assertTrue(cid.startswith('ost261102ABCe'))
        self.assertEqual((o['side'], o['qty'], o['limit']), ('BUY', 25, 49.99))    # half of $2,500, the last + 1 %
        self.run_at(at(MON, '10:00', 20), t)
        self.assertEqual((pos['status'], pos['shares']), ('open', 25))
        legs = sorted(o['leg'] for o in pos['orders'].values() if o['status'] in hold.WORKING)
        self.assertEqual(legs, ['a1', 'a2', 'x1t', 'x2t', 'x3t'])
        sells = {o['leg']: o['qty'] for o in pos['orders'].values() if o['side'] == 'SELL'}
        self.assertEqual(sells, {'x1t': 8, 'x2t': 8, 'x3t': 9})     # a third, half the rest, the rest
        # Tuesday: the day's orders again; Sell 1 fills at 11:00 -> no more adds, the stop to cost
        self.run_at(at(TUE, '09:35', 20), t)
        self.run_at(at(TUE, '11:15', 20), t)
        self.assertEqual(pos['targets_sold'], ['x1t'])
        self.assertEqual(pos['shares'], 17)
        self.assertAlmostEqual(pos['stop'], round(49.5 * (1 + hold.FEE), 4))     # filled at the 49.50 open
        self.assertFalse(t.working(pos, 'BUY'))
        # Wednesday 10:00 bar trades through the break-even stop: the stop watch sells it all
        self.run_at(at(WED, '09:35', 20), t)
        self.run_at(at(WED, '10:05', 10), t, 'stops')
        self.run_at(at(WED, '10:15', 20), t)
        self.assertNotIn(self.plans[0]['id'], t.book['positions'])
        closed = t.book['closed'][0]
        self.assertEqual(closed['shares'], 0)
        recs = []
        for d in (MON, TUE, WED):
            recs += self.records(d)
        state = Ledger.__new__(Ledger)
        from osa_sip.broker.ledger import DayState  # noqa: F401
        led = Ledger(self.paths.ledger(WED))
        led.records = recs
        led._cache = None
        self.assertEqual(report.exit_labels(led.state(), 'ABC', recs), ['T1', 'breakeven'])
        self.assertTrue(all(r.get('intent', {}).get('position_side', 'long') == 'long' for r in recs))
        self.assertFalse(any('xsv' in r.get('client_order_id', '') for r in recs))

    def test_overnight_gap_through_the_stop_sells_at_the_open(self):
        self.plans = [plan()]
        self.add_bars('ABC', flat(MON, 49.5))
        self.add_bars('ABC', flat(TUE, 41.0, **{'09:30': (40.0, 42.0, 39.5, 41.0)}))
        t = self.trader()
        self.run_at(at(MON, '09:35', 20), t)
        self.run_at(at(MON, '10:00', 20), t)
        self.assertEqual(t.book['positions'][self.plans[0]['id']]['shares'], 25)
        # the stop watch's first pass of Tuesday, inside SIP's busy window (a light job)
        self.run_at(at(TUE, '09:35', 10), t, 'stops')
        pos = t.book['positions'][self.plans[0]['id']]
        sell = [o for o in pos['orders'].values() if o['leg'] == 'x1s'][0]
        self.assertEqual((sell['status'], sell['filled_price']), ('FILLED', 40.0))     # the open, not the stop
        self.assertEqual(pos['shares'], 0)

    def test_only_plans_from_the_start_day_and_the_open_plan_cap(self):
        old = plan('OLD', issued=at(MON - datetime.timedelta(days=20), '20:30'))
        self.plans = [old] + [plan(f"T{i:02d}") for i in range(12)]
        for p in self.plans:
            self.add_bars(p['product'], flat(MON, 49.5))
        self.settings = hold.HoldSettings(start_day=(MON - datetime.timedelta(days=7)).isoformat(), virtual=IDEAL,
                                          virtual_cash=100000.0, max_exposure=100000.0)
        t = self.trader()
        self.run_at(at(MON, '09:35', 20), t)
        held = {p['ticker'] for p in t.book['positions'].values()}
        self.assertNotIn('OLD', held)
        self.assertEqual(len(held), 10)
        self.assertEqual(len(t.book['skipped']), 2)

    def test_buys_only_with_settled_cash(self):
        self.settings = hold.HoldSettings(start_day=MON.isoformat(), virtual=IDEAL, virtual_cash=1500.0)
        self.plans = [plan('AAA', issued=at(MON, '03:00')), plan('BBB', issued=at(MON, '03:00'))]
        for p in self.plans:
            self.add_bars(p['product'], flat(MON, 49.5))
        t = self.trader()
        self.run_at(at(MON, '09:35', 20), t)
        working = [p['ticker'] for p in t.book['positions'].values() if t.working(p)]
        self.assertEqual(len(working), 1)
        refusals = [r for r in self.records(MON) if r['event'] == 'risk_refusal']
        self.assertIn('settled cash', refusals[0]['reason'])

    def test_a_sell_signal_sells_what_is_left_and_buy_by_cancels(self):
        p1 = plan('ABC')
        p2 = plan('XYZ', entry=(30.0, 31.0), stop=27.0, entry_by=at(MON, '12:00'))
        self.plans = [p1, p2]
        self.add_bars('ABC', flat(MON, 49.5))
        self.add_bars('XYZ', flat(MON, 33.0))
        t = self.trader()
        self.run_at(at(MON, '09:35', 20), t)
        self.run_at(at(MON, '10:00', 20), t)
        self.assertEqual(t.book['positions'][p1['id']]['shares'], 25)
        p1.update(status='SOLD', closed=at(MON, '10:30').isoformat(), close_reason='Sell signal: close under the 50d')
        self.run_at(at(MON, '10:31', 20), t)
        self.run_at(at(MON, '10:45', 20), t)
        self.assertNotIn(p1['id'], t.book['positions'])
        self.assertIn('Sell signal', t.book['closed'][0]['close_reason'])
        self.run_at(at(MON, '12:15', 20), t)                     # XYZ never came into its zone by noon
        self.assertNotIn(p2['id'], t.book['positions'])
        self.assertEqual(t.book['closed'][0]['close_reason'], 'buy-by passed')

    def test_sip_files_untouched_and_never_pooled(self):
        sip = self.root / 'trading' / 'webull' / 'virtual'
        self.plans = [plan()]
        self.add_bars('ABC', flat(MON, 49.5))
        t = self.trader()
        self.run_at(at(MON, '09:35', 20), t)
        self.assertFalse((sip / 'account.json').exists())
        self.assertTrue((self.root / 'trading' / 'webull' / 'virtual_tam' / 'account.json').exists())
        self.assertTrue(self.paths.book.exists())
        self.assertEqual(self.paths.dir, self.root / 'trading' / 'webull' / 'virtual' / 'hold_tam')
        self.assertFalse(list(sip.glob('*.jsonl')))               # no SIP ledger written


class StatusFileTests(Case):
    def test_status_file_for_the_site(self):
        self.plans = [plan()]
        self.add_bars('ABC', flat(MON, 49.5))
        t = self.trader()
        self.run_at(at(MON, '09:35', 20), t)
        self.run_at(at(MON, '10:00', 20), t)
        path = hold.write_status(t, self.root, 'personal', at(MON, '10:01'))
        self.assertEqual(path, self.root / 'proc' / 'admin' / 'osa_hold_trader' / 'tam_main_virtual.json')
        doc = json.loads(path.read_text())
        self.assertEqual((doc['model'], doc['core'], doc['owner'], doc['side']), ('tam', 'main', 'personal', 'long'))
        self.assertEqual(doc['positions'][0]['shares'], 25)
        self.assertEqual(doc['fills'][0]['side'], 'BUY')
        self.assertAlmostEqual(doc['account']['equity'], 25000.0 - 25 * 49.5 + 25 * 49.5, 2)
        self.assertNotIn(str(self.root), json.dumps({k: v for k, v in doc.items() if k != 'results'}))

    def test_the_command_writes_it_under_devs_root(self):
        """A dev hold core's status file is under DEV's root ($OSA_DEV_DATA/proc/admin/...), never the main root's
        (12/04/2026)."""
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as dev:
            (Path(dev) / 'cores' / 'hold' / 'fam' / 'dev1' / 'trading').mkdir(parents=True)
            (Path(dev) / 'cores' / 'hold' / 'fam' / 'dev1' / 'trading' / 'hold_settings_fam.json').write_text(
                json.dumps({'owner': 'personal'}))
            self.assertEqual(hold.main(['status', '--model', 'fam', '--core', 'dev1', '--mode', 'virtual'],
                                       env={'OSA_DATA': d, 'OSA_DEV_DATA': dev}, out=io.StringIO(),
                                       bars=lambda s: pd.DataFrame()), 0)
            doc = json.loads((Path(dev) / 'proc' / 'admin' / 'osa_hold_trader' / 'fam_dev1_virtual.json').read_text())
            self.assertEqual((doc['owner'], doc['production']), ('personal', False))
            self.assertEqual(list(Path(d).rglob('*')), [])                 # nothing under the main root


class FamTraderTests(Case):
    model = 'fam'

    def test_weekly_close_stop_friday_1550(self):
        self.plans = [plan(model='fam', stop_rule='weekly_close')]
        self.add_bars('ABC', flat(MON, 49.5))
        self.add_bars('ABC', flat(THU, 43.0))
        self.add_bars('ABC', flat(FRI, 43.0))
        t = self.trader()
        self.run_at(at(MON, '09:35', 20), t)
        self.run_at(at(MON, '10:35', 20), t)
        pos = t.book['positions'][self.plans[0]['id']]
        self.assertEqual(pos['shares'], 25)
        self.assertTrue(pos['orders'] and next(iter(pos['orders'])).startswith('osf'))
        self.run_at(at(THU, '15:50', 40), t, 'stops')            # under the stop, but not Friday: kept
        self.assertEqual(pos['shares'], 25)
        self.run_at(at(FRI, '15:50', 40), t, 'stops')
        self.run_at(at(FRI, '15:55', 40), t, 'stops')
        self.assertEqual(pos['shares'], 0)


class CommandLineTests(unittest.TestCase):
    def test_paper_and_live_refused(self):
        for mode in ('paper', 'live'):
            out = io.StringIO()
            self.assertEqual(hold.main(['cycle', '--model', 'tam', '--mode', mode], env={}, out=out), 2)
            self.assertIn('refused for holds', out.getvalue())

    def test_kill_off_and_status(self):
        with tempfile.TemporaryDirectory() as d:
            env = {'OSA_DATA': d}
            out = io.StringIO()
            self.assertEqual(hold.main(['kill', '--model', 'fam', '--data-dir', d], env=env, out=out), 0)
            self.assertTrue((Path(d) / 'trading' / 'KILL_hold_fam').exists())
            self.assertEqual(hold.main(['cycle', '--model', 'fam', '--mode', 'off', '--data-dir', d], env=env,
                                       out=io.StringIO()), 0)
            out = io.StringIO()
            self.assertEqual(hold.main(['cycle', '--model', 'fam', '--mode', 'virtual', '--data-dir', d], env=env,
                                       out=out, bars=lambda s: pd.DataFrame()), 0)
            self.assertIn("'killed'", out.getvalue())
            self.assertEqual(hold.main(['unkill', '--model', 'fam', '--data-dir', d], env=env, out=io.StringIO()), 0)
            self.assertFalse((Path(d) / 'trading' / 'KILL_hold_fam').exists())

    def test_client_ids(self):
        cid = hold.client_order_id('ost', MON, 'BRK.B', 'x1t', 2)
        self.assertEqual(cid, 'ost261102BRKBx1tr2')
        self.assertLessEqual(len(hold.client_order_id('osf', MON, 'A' * 40, 'a1')), 40)


class CoreTests(unittest.TestCase):
    def test_main_and_dev_cores(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {'OSA_DEV_DATA': d}):
            core = hold.resolve_core('tam', None, {'OSA_DATA': d})
            self.assertEqual((core.name, core.root, core.production), ('main', Path(d), True))
            with self.assertRaises(hold.HoldError):
                hold.resolve_core('tam', 'dev1', {'OSA_DATA': d})       # not made by osa_hold_core.sh init
            with self.assertRaises(hold.HoldError):
                hold.resolve_core('tam', '../x', {'OSA_DATA': d})
            (Path(d) / 'cores' / 'hold' / 'fam' / 'dev1').mkdir(parents=True)
            core = hold.resolve_core('fam', None, {'OSA_DATA': d, 'OSA_FAM_CORE': 'dev1'})
            self.assertEqual((core.root, core.production), (Path(d) / 'cores' / 'hold' / 'fam' / 'dev1', False))
            paths = hold.HoldPaths(core.root, 'fam', 'virtual', production=False)
            self.assertEqual(paths.account, core.root / 'trading' / 'webull' / 'virtual' / 'account.json')
            out = io.StringIO()
            self.assertEqual(hold.main(['status', '--model', 'fam', '--core', 'dev1', '--mode', 'virtual'],
                                       env={'OSA_DATA': d}, out=out, bars=lambda s: pd.DataFrame()), 0)
            self.assertEqual(json.loads(out.getvalue())['core'], 'dev1')
            self.assertFalse((Path(d) / 'trading').exists())        # main's files untouched by a dev core


class ReplayTests(Case):
    def test_replay_on_given_bars(self):
        p = plan(issued=at(MON, '03:00'))
        self.add_bars('ABC', flat(MON, 49.5))
        self.add_bars('ABC', flat(TUE, 52.0, **{'11:00': (52.0, 54.5, 52.0, 54.2)}))
        frame = bars({k[1:]: v for k, v in self.spec.items()}).tz_localize('America/New_York')
        trader, rows = hold_replay.replay('tam', [p], MON, TUE, self.root / 'r', self.settings, {'ABC': frame})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['shares'], 17)
        self.assertGreater(rows[0]['realized'], 0)

    def test_replay_command_on_a_bars_file(self):
        p = plan(issued=at(MON, '03:00'))
        self.add_bars('ABC', flat(MON, 49.5))
        self.add_bars('ABC', flat(TUE, 52.0, **{'11:00': (52.0, 54.5, 52.0, 54.2)}))
        frame = bars({k[1:]: v for k, v in self.spec.items()})
        (self.root / 'screeners' / 'tam' / 'reports').mkdir(parents=True)
        (self.root / 'screeners' / 'tam' / 'reports' / 'tam_plans.json').write_text(
            json.dumps({'active': {p['id']: p}, 'closed': []}))
        (self.root / 'trading').mkdir()
        (self.root / 'trading' / 'hold_settings_tam.json').write_text(json.dumps({'virtual': IDEAL}))
        (self.root / 'bars.json').write_text(json.dumps({'ABC': hold_replay.bars_rows(frame)}))
        out = io.StringIO()
        code = hold.main(['replay', '--model', 'tam', '--data-dir', str(self.root), '--from', MON.isoformat(),
                          '--to', TUE.isoformat(), '--out', str(self.root / 'r'), '--bars-file',
                          str(self.root / 'bars.json')], env={}, out=out)
        self.assertEqual(code, 0)
        rows = json.loads((self.root / 'r' / 'results.json').read_text())
        self.assertEqual(rows[0]['shares'], 17)
        self.assertIn('hold replay tam: 1 plans taken', (self.root / 'r' / 'summary.txt').read_text())


if __name__ == '__main__':
    unittest.main()
