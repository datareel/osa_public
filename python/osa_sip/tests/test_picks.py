# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Hot picks (osa_sip/picks.py), the Finviz hot picks feed and the standing Finviz check (osa_sip/finviz_picks.py), and
their readers: the run (select_symbols, mark_pick, the day trade lists' pick spots), the trader's size factor, the
public scrub, the status rows, the CLI, and the C++ run (cpp/bin/osa_sip_run: the same selection and lists).
Offline: fake Finviz tables only (never a live Finviz call); every file goes to a temporary folder.
"""

import contextlib
import dataclasses
import datetime
import io
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip import daytrade, finviz_picks as fp, model_params, picks, storage  # noqa: E402
from osa_sip.broker import planner  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402

for _name in ('FINVIZ_AUTH_TOKEN', 'OSA_FINVIZ_PICKS', 'OSA_FINVIZ_CHECK', 'OSA_SIP_PICKS'):
    os.environ.pop(_name, None)

T0 = datetime.datetime(2026, 11, 5, 6, 0, 0)          # a Thursday, pre-market
LOG = logging.getLogger('test_picks')
from osa_sip import prod_bin  # noqa: E402
BINARY = prod_bin.prod_bin('osa_sip_run')
REPO = HERE.parents[2]


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='osa_picks_test_'))
        self.root = self.tmp / 'data'

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# ------------------------------------------------------------------ the store
class Store(Tmp):
    def test_session_end_and_expiry(self):
        self.assertEqual(picks.session_end(T0, 'pre'), datetime.datetime(2026, 11, 5, 9, 30))
        self.assertEqual(picks.session_end(T0, 'day'), datetime.datetime(2026, 11, 5, 20, 0))
        fri = datetime.datetime(2026, 11, 6, 21, 0)       # Friday after 20:00: Monday's
        self.assertEqual(picks.session_end(fri, 'regular'), datetime.datetime(2026, 11, 9, 16, 0))
        self.assertEqual(picks.resolve_expires('2026-11-05T15:30', T0), datetime.datetime(2026, 11, 5, 15, 30))
        with self.assertRaises(picks.PickError):
            picks.resolve_expires('2026-11-05T05:00', T0)
        with self.assertRaises(picks.PickError):
            picks.resolve_expires('tomorrow', T0)

    def test_validation(self):
        for kw in ({'ticker': 'bad ticker'}, {'ticker': 'ZNB', 'size_factor': 0.05}, {'ticker': 'ZNB', 'size_factor': 9},
                   {'ticker': 'ZNB', 'sessions': 'pre,night'}, {'ticker': 'ZNB', 'side': 'both'},
                   {'ticker': 'ZNB', 'priority': 12}, {'ticker': 'ZNB', 'source': 'robot:x'}):
            with self.assertRaises(picks.PickError, msg=kw):
                picks.make_request(now=T0, **kw)
        r = picks.make_request('znb', reason='  a   reason ', size_factor='0.5', sessions='regular pre', now=T0,
                               source='manual:personal')
        self.assertEqual((r['ticker'], r['reason'], r['size_factor'], r['sessions'], r['priority'], r['expires_at']),
                         ('ZNB', 'a reason', 0.5, ['pre', 'regular'], picks.MANUAL_PRIORITY, '2026-11-05T20:00:00'))

    def test_manual_wins_and_feed_never_overwrites(self):
        picks.add(self.root, 'AEHL', 'mine', 'manual:personal', size_factor=0.5, now=T0)
        feed = picks.make_request('AEHL', reason='feed', source='finviz:premarket_gainers', expires='pre', now=T0 +
                                  datetime.timedelta(minutes=5))
        picks.append(self.root, [feed], T0 + datetime.timedelta(minutes=5))
        doc = picks.read_active(self.root)
        self.assertEqual([(p['ticker'], p['source'], p['reason']) for p in doc['picks']],
                         [('AEHL', 'manual:personal', 'mine')])
        # the feed removing its own pick never touches the manual one
        rm = picks.make_request('AEHL', 'remove', source='finviz:premarket_gainers', expires='pre',
                                now=T0 + datetime.timedelta(minutes=6))
        picks.append(self.root, [rm], T0 + datetime.timedelta(minutes=6))
        self.assertEqual(len(picks.read_active(self.root)['picks']), 1)

    def test_manual_remove_keeps_the_feeds_out(self):
        t1 = T0 + datetime.timedelta(minutes=1)
        picks.append(self.root, [picks.make_request('ZNB', source='finviz:premarket_gainers', expires='pre', now=T0)], T0)
        picks.remove(self.root, 'ZNB', source='manual:personal', expires='regular', now=t1)
        t2 = T0 + datetime.timedelta(minutes=2)
        picks.append(self.root, [picks.make_request('ZNB', source='finviz:premarket_gainers', expires='pre', now=t2)], t2)
        active, blocked = picks.fold_state(picks.read_requests(self.root), t2)
        self.assertEqual(active, [])
        self.assertEqual(blocked, {'ZNB': '2026-11-05T16:00:00'})
        t3 = T0 + datetime.timedelta(minutes=3)               # a manual add brings it back
        picks.add(self.root, 'ZNB', 'back', 'manual:personal', now=t3)
        self.assertEqual([p['source'] for p in picks.fold(picks.read_requests(self.root), t3)], ['manual:personal'])

    def test_expiry_order_and_torn_lines(self):
        picks.append(self.root, [picks.make_request('FEED', source='finviz:gainers', expires='pre', now=T0)], T0)
        picks.add(self.root, 'LOW', '', 'manual:a', priority=2, now=T0)
        picks.add(self.root, 'HIGH', '', 'manual:a', priority=8, now=T0)
        with open(picks.folder(self.root) / picks.REQUESTS, 'a') as f:
            f.write('{"torn": \n{"action": "add"}\n')
        self.assertEqual([p['ticker'] for p in picks.fold(picks.read_requests(self.root), T0)], ['HIGH', 'LOW', 'FEED'])
        later = datetime.datetime(2026, 11, 5, 9, 31)
        self.assertEqual([p['ticker'] for p in picks.fold(picks.read_requests(self.root), later)], ['HIGH', 'LOW'])

    def test_for_run(self):
        self.assertEqual(picks.for_run(self.root, T0), [])
        picks.add(self.root, 'ZNB', '', 'manual:a', expires='pre', now=T0)
        self.assertEqual([p['ticker'] for p in picks.for_run(self.root, T0)], ['ZNB'])
        self.assertEqual(picks.for_run(self.root, datetime.datetime(2026, 11, 5, 9, 30)), [])
        self.assertEqual(picks.for_run(self.root, T0, env={'OSA_SIP_PICKS': 'off'}), [])
        # a writer that stopped between its append and its fold: requests.jsonl newer than active.json -> refolded
        r = picks.make_request('AEHL', source='manual:a', now=T0)
        with open(picks.folder(self.root) / picks.REQUESTS, 'a') as f:
            f.write(json.dumps(r) + '\n')
        os.utime(picks.folder(self.root) / picks.ACTIVE, (1, 1))
        self.assertEqual(sorted(p['ticker'] for p in picks.for_run(self.root, T0)), ['AEHL', 'ZNB'])

    def test_run_side(self):
        entries = [picks.make_request('PRE', sessions='pre', source='manual:a', now=T0),
                   picks.make_request('SHORTY', side='short', source='manual:a', now=T0),
                   picks.make_request('ALL', source='finviz:gainers', now=T0)]
        self.assertEqual([p['ticker'] for p in picks.run_picks(entries, 'pre')], ['PRE', 'ALL'])
        self.assertEqual([p['ticker'] for p in picks.run_picks(entries, 'regular')], ['ALL'])
        screened, symbols = {'ALL': {'Ticker': 'ALL', 'Source': 'Finviz gainers'}}, ['X', 'ALL']
        self.assertEqual(picks.add_picks(entries, screened, symbols, 'pre'), ['PRE'])
        self.assertEqual((symbols, screened['PRE']['Source'], screened['ALL']['Source']),
                         (['X', 'ALL', 'PRE'], 'Hot pick', 'Finviz gainers'))
        row = {'Ticker': 'PRE'}
        picks.mark_pick(row, entries, 'pre')
        self.assertEqual((row['Pick_Source'], row['Pick_Size_Factor'], row['Pick_Priority']), ('manual:a', 1.0, 5.0))
        row = {'Ticker': 'SHORTY'}
        picks.mark_pick(row, entries, 'pre')
        self.assertNotIn('Pick_Source', row)                  # short: recorded, not traded yet

    def test_cli(self):
        def run(*args):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                    mock.patch.object(picks, 'eastern_now', lambda: T0):
                rc = picks.main(['--data-dir', str(self.root), *args])
            return rc, out.getvalue() + err.getvalue()
        rc, out = run('add', 'labt', '--reason', 'runner', '--size-factor', '0.5', '--user', 'personal')
        self.assertEqual(rc, 0, out)
        self.assertIn('added LABT (manual:personal, until 2026-11-05T20:00:00', out)
        rc, out = run('add', 'FLYE', '--size-factor', '2')
        self.assertIn('capped by the trade setting pick_size_factor_max', out)
        rc, out = run('list')
        self.assertIn('2 active hot pick(s)', out)
        self.assertIn('size x0.5', out)
        rc, out = run('remove', 'FLYE')
        self.assertEqual(rc, 0)
        rc, out = run('list', '--json')
        self.assertEqual([p['ticker'] for p in json.loads(out)['picks']], ['LABT'])
        rc, out = run('add', 'X', '--size-factor', '7')
        self.assertEqual(rc, 64)
        with mock.patch.object(picks, 'eastern_now', lambda: datetime.datetime(2026, 11, 5, 20, 1)):
            rc, out = picks.main(['--data-dir', str(self.root), 'expire']), None
        self.assertEqual(picks.read_active(self.root)['picks'], [])          # LABT expired at 20:00

    def test_wrapper_needs_no_key(self):
        env = {k: v for k, v in os.environ.items() if 'TOKEN' not in k and 'KEY' not in k}
        env.update(OSA_PUBLIC_REPO=str(REPO), OSA_PYTHON_HOME=str(REPO / 'python'), OSA_DATA=str(self.root),
                   OSA_PICKS_USER='tester')
        r = subprocess.run([str(REPO / 'automate' / 'osa_sip_picks.sh'), 'add', 'ZNB', '--reason', 'wrapper'],
                           capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('manual:tester', r.stdout)
        self.assertTrue((self.root / 'picks' / 'active.json').exists())


# ------------------------------------------------------------------ the lists' pick spots
def row(t, score, **kw):
    return {'Ticker': t, 'Day_Trade_Score': score, 'Buy_Start': 1.0, **kw}


class PickSlots(unittest.TestCase):
    def settings(self, slots=None, **kw):
        mp = {'sip': {'pick_slots': slots}} if slots is not None else {}
        st = types.SimpleNamespace(daytrade_top=4, news_hot=True, news_hot_block_down=True, model_params=mp, **kw)
        daytrade.use(st)
        return st

    def tearDown(self):
        daytrade.use(types.SimpleNamespace(model_params=None))

    def test_spots(self):
        st = self.settings()
        keep = [row('A', 90), row('B', 80), row('C', 70), row('D', 60)]
        cands = keep + [row('P1', 20, Pick_Source='finviz:gainers', Pick_Priority=1.0),
                        row('P2', 30, Pick_Source='finviz:gainers', Pick_Priority=1.0),
                        row('M', 10, Pick_Source='manual:personal', Pick_Priority=5.0),
                        row('DOWN', 50, Pick_Source='manual:x', Pick_Priority=9.0, News_Hot_Rating='dumped'),
                        row('NOPLAN', 50, Pick_Source='manual:x', Buy_Start=None)]
        out = daytrade.hold_pick_slots(keep, cands, 'Day_Trade_Score', st, LOG, 'day')
        self.assertEqual([r['Ticker'] for r in out], ['A', 'P2', 'P1', 'M'])     # manual first, then score; by score
        self.assertEqual(sorted(r['Ticker'] for r in out if r.get('Pick_Slot')), ['M', 'P1', 'P2'])

    def test_listed_pick_uses_no_spot_and_nan_is_not_a_pick(self):
        st = self.settings(slots=1)
        keep = [row('A', 90, Pick_Source='finviz:gainers'), row('B', 80, Pick_Source=float('nan')),
                row('C', 70, News_Slot=True), row('D', 60)]
        cands = keep + [row('P', 5, Pick_Source='finviz:gainers'), row('Q', 4, Pick_Source='finviz:gainers')]
        out = daytrade.hold_pick_slots(keep, cands, 'Day_Trade_Score', st, LOG, 'day')
        self.assertEqual([r['Ticker'] for r in out], ['A', 'B', 'C', 'P'])
        self.assertNotIn('Pick_Slot', out[0])
        st = self.settings(slots=0)
        self.assertEqual(daytrade.hold_pick_slots(keep, cands, 'Day_Trade_Score', st, LOG, 'day'), keep)

    def test_price_floor(self):
        st = types.SimpleNamespace(min_price=1.0, gainers_min_price=0.01, news_hot=True, news_min_price=0.5)
        self.assertEqual(daytrade.price_floor({'Pick_Source': 'manual:x'}, st), 0.01)
        self.assertEqual(daytrade.price_floor({'Pick_Source': float('nan')}, st), 1.0)

    def test_params(self):
        self.assertEqual(model_params.load_sip({'pick_slots': 0})['pick_slots'], 0)
        for bad in (-1, 21, 2.5, True):
            with self.assertRaises(ValueError):
                model_params.load_sip({'pick_slots': bad})
        self.assertEqual(model_params.SIP_DEFAULTS['pick_slots'], 3)

    def test_csv_and_public(self):
        rows = [row('A', 90, Pick_Source='manual:personal', Pick_Reason='news says', Pick_Slot=True)]
        frame = daytrade.to_frame(rows)
        self.assertIn('Pick_Reason', frame.columns)
        pub = storage.public_frame(frame)
        self.assertFalse([c for c in pub.columns if c.startswith('Pick_')])


class Trader(unittest.TestCase):
    def test_size_factor_and_floor(self):
        s = TradeSettings()
        self.assertEqual(planner.pick_size_factor({'Pick_Source': 'manual:a', 'Pick_Size_Factor': 0.5}, s), 0.5)
        self.assertEqual(planner.pick_size_factor({'Pick_Source': 'manual:a', 'Pick_Size_Factor': 2.0}, s), 1.0)
        s2 = dataclasses.replace(s, pick_size_factor_max=1.5)
        self.assertEqual(planner.pick_size_factor({'Pick_Source': 'manual:a', 'Pick_Size_Factor': 2.0}, s2), 1.5)
        self.assertEqual(planner.pick_size_factor({'Pick_Source': float('nan'), 'Pick_Size_Factor': 0.2}, s), 1.0)
        base = {'Ticker': 'ZZZQ', 'Day_Trade_Score': 20, 'Reference_Price': 5.0, 'Buy_Start': 4.9, 'Stop_Exit': 4.5,
                'Add_Price': 4.7,
                'Sell_Target_1': 5.5, 'Sell_Target_2': 6.0, 'Direction': 'Bullish'}
        self.assertIn('score', planner.eligible(base, s))
        self.assertEqual(planner.eligible({**base, 'Pick_Source': 'manual:a'}, s), '')
        self.assertEqual(planner.eligible({**base, 'Pick_Source': 'manual:a'}, dataclasses.replace(
            s, symbol_denylist=['ZZZQ'])), 'on the deny list')


# ------------------------------------------------------------------ the Finviz feed and check
def fake_export(rows):
    return pd.DataFrame([{'Ticker': t, 'Company': c, 'Sector': '', 'Industry': i, 'Country': 'USA', 'Market Cap': 1e8,
                          'P/E': '', 'Price': p, 'Change': f"{ch:.2f}%", 'Volume': v} for t, c, i, p, ch, v in rows])


GAINERS = [('ZNB', 'Zeta', 'Entertainment', 1.3, 110.0, 48e6), ('AEHL', 'Antelope', 'Building', 11.6, 85.7, 6e6),
           ('LABT', 'Lab', 'Biotech', 0.33, 73.2, 32e6), ('APPX', 'Tradr 2X Long APP Daily ETF', 'Exchange Traded Fund',
                                                         12.6, 41.4, 8e5),
           ('THIN', 'Thin Co', 'Software', 6.2, 27.6, 4e4), ('HELD', 'Held Co', 'Software', 5.0, 25.0, 9e6),
           ('DOWN', 'Down Co', 'Biotech', 4.0, 24.0, 9e6), ('ELPW', 'Elong', 'Electrical', 3.97, 58.2, 30e6),
           ('FLYE', 'Fly', 'Airlines', 2.61, 55.3, 8e6), ('SMALL', 'Small', 'Tech', 2.0, 5.0, 9e6)]
LOSERS = [('LOSE', 'Loser', 'Retail', 3.0, -40.0, 5e6), ('ZNB2', 'Other', 'Retail', 9.0, -20.0, 5e6)]


class FakeFinviz:
    def __init__(self, fail=False):
        self.urls, self.fail = [], fail

    def __call__(self, url):
        self.urls.append(url)
        if self.fail:
            raise RuntimeError(f"HTTP 500 for {url}")
        if 'ta_change_d' in url:
            return fake_export(LOSERS)
        return fake_export(GAINERS)


def rules(held=(), down=None, min_price=0.01, **p):
    sp = dict(model_params.SIP_DEFAULTS, **p)
    return fp.Rules(sp, [], {}, down or {'DOWN': 'dumped'}, set(held), min_price)


class Feed(Tmp):
    def test_fetch_requests_and_token(self):
        fake = FakeFinviz()
        t = fp.fetch_tables('pre', 'SECRET', True, True, fake)
        self.assertEqual(t['requests'], 2)
        self.assertEqual(list(t['gainers']['Ticker'][:3]), ['ZNB', 'AEHL', 'LABT'])
        self.assertAlmostEqual(t['gainers']['Change'][0], 1.10)
        self.assertEqual(list(t['losers']['Ticker']), ['LOSE', 'ZNB2'])
        self.assertIn('o=-change', fake.urls[0])
        bad = fp.fetch_tables('regular', 'SECRET', True, False, FakeFinviz(fail=True))
        self.assertEqual(bad['requests'], 1)
        self.assertNotIn('SECRET', ' '.join(bad['errors']))
        ah = pd.DataFrame({'Ticker': ['A', 'B'], 'Price': [5, 6], 'Change': ['50%', '1%'], 'Volume': [1, 1],
                           'After-Hours Close': [5.5, 5.0], 'After-Hours Change': ['10%', '-20%'],
                           'After-Hours Volume': [2e6, 3e6]})
        calls = []
        t = fp.fetch_tables('post', 'SECRET', True, True, lambda u: calls.append(u) or ah)
        self.assertEqual((t['requests'], list(t['gainers']['Ticker']), list(t['losers']['Ticker'])), (1, ['A'], ['B']))
        self.assertAlmostEqual(t['gainers']['Price'][0], 5.5)

    def test_switches(self):
        self.assertEqual(fp.switch(self.root, 'picks', {}), (False, 'default'))
        self.assertEqual(fp.switch(self.root, 'check', {}), (True, 'default'))
        d = fp.var_dir(self.root)
        d.mkdir(parents=True)
        (d / 'finviz_picks.on').write_text('')
        self.assertEqual(fp.switch(self.root, 'picks', {})[0], True)
        (d / 'finviz_picks.off').write_text('')
        self.assertEqual(fp.switch(self.root, 'picks', {})[0], False)
        self.assertEqual(fp.switch(self.root, 'picks', {'OSA_FINVIZ_PICKS': 'on'})[0], True)
        self.assertEqual(fp.switch(self.root, 'check', {'OSA_FINVIZ_CHECK': 'off'})[0], False)

    def test_feed(self):
        g = fp.normalize(fake_export(GAINERS), 'pre', 'gainers')
        picks.add(self.root, 'FLYE', 'mine', 'manual:personal', now=T0)
        out = fp.feed(self.root, g, 'pre', rules(held={'HELD'}, min_price=0.01, finviz_picks_max=6), T0)
        self.assertEqual(out['written'], ['ZNB', 'AEHL', 'LABT', 'ELPW'])
        self.assertIn('ETF', out['skipped']['APPX'])
        self.assertIn('dollar volume', out['skipped']['THIN'])
        self.assertIn('held', out['skipped']['HELD'])
        self.assertIn('dumped', out['skipped']['DOWN'])
        self.assertIn('change', out['skipped']['SMALL'])
        self.assertIn('manual:personal', out['skipped']['FLYE'])
        act = {p['ticker']: p for p in picks.read_active(self.root)['picks']}
        self.assertEqual((act['ZNB']['source'], act['ZNB']['sessions'], act['ZNB']['expires_at']),
                         ('finviz:premarket_gainers', ['pre'], '2026-11-05T09:30:00'))
        self.assertIn('#1: +110.0%', act['ZNB']['reason'])
        # the next run: LABT left the top (price floor raised): removed; the others kept, nothing written twice
        t1 = T0 + datetime.timedelta(minutes=15)
        out = fp.feed(self.root, g, 'pre', rules(held={'HELD'}, min_price=1.0, finviz_picks_max=6), t1)
        self.assertEqual((out['written'], out['removed'], out['kept']), ([], ['LABT'], ['ZNB', 'AEHL', 'ELPW']))
        self.assertEqual(sorted(p['ticker'] for p in picks.read_active(self.root)['picks']),
                         ['AEHL', 'ELPW', 'FLYE', 'ZNB'])

    def test_default_price_floor_follows_the_gainers_floor(self):
        r = rules(min_price=0.01)
        self.assertEqual(r.why_not({'Ticker': 'LABT', 'Price': 0.33, 'Change': 0.7, 'Volume': 32e6, 'Company': 'x',
                                    'Industry': 'Biotech'}), '')
        r = rules(min_price=0.01, finviz_picks_min_price=1.0)
        self.assertIn('price', r.why_not({'Ticker': 'LABT', 'Price': 0.33, 'Change': 0.7, 'Volume': 32e6}))

    def result(self):
        res = pd.DataFrame({'Ticker': ['AEHL', 'ELPW', 'ZNB', 'LOSE'], 'SIP_Score': [40.0, 55.0, 60.0, 10.0],
                            'Tech_Refusal': ['', 'below VWAP', '', '']})
        return types.SimpleNamespace(results=res, universe=pd.DataFrame({'Ticker': ['ZNB', 'AEHL', 'FLYE']}),
                                     gainers=pd.DataFrame({'Ticker': ['ELPW']}), news_hot=[], stamp='20261105_060000')

    def publish(self, tickers, phase='pre'):
        from osa_sip.config import Paths
        rep = Paths(self.root).reports
        for name in ('sip_daytrade_top10.csv', f'sip_daytrade_top10_{phase}.csv'):
            pd.DataFrame({'Ticker': tickers}).to_csv(storage.internal_twin(rep / name).parent.mkdir(
                parents=True, exist_ok=True) or storage.internal_twin(rep / name), index=False)

    def test_after_run_check_state_and_status(self):
        self.publish(['ZNB'])
        settings = types.SimpleNamespace(finviz_auth='', model_params=None, etf_effective={}, etf_overrides={},
                                         gainers_min_price=0.01)
        fake = FakeFinviz()
        env = {'OSA_FINVIZ_PICKS': 'on'}
        st = fp.after_run(types.SimpleNamespace(root=self.root), settings, self.result(), T0, env, fake)
        self.assertEqual(len(fake.urls), 2)
        self.assertEqual(st['counts']['gainer']['listed'], 1)
        day = [json.loads(x) for x in (self.root / fp.CHECK_DIR / '20261105.jsonl').read_text().splitlines()]
        by = {(r['side'], r['ticker']): r for r in day}
        self.assertEqual(by[('gainer', 'ZNB')]['outcome'], 'listed')
        self.assertEqual(by[('gainer', 'ELPW')]['outcome'], 'analyzed-not-listed')
        self.assertIn('below VWAP', by[('gainer', 'ELPW')]['reason'])
        self.assertEqual(by[('gainer', 'FLYE')]['outcome'], 'screened-not-analyzed')
        self.assertEqual(by[('gainer', 'LABT')]['outcome'], 'missed')
        self.assertEqual(by[('loser', 'LOSE')]['outcome'], 'analyzed-not-listed')
        learn = [json.loads(x) for x in (self.root / fp.CHECK_DIR / fp.LEARNING).read_text().splitlines()]
        self.assertEqual({r['label'] for r in learn if r['side'] == 'loser'}, {'long_avoid'})
        self.assertIn('not_tradable', {r['label'] for r in learn})
        self.assertIn('long_candidate', {r['label'] for r in learn})
        self.assertEqual(st['warn'], [])
        self.assertTrue(st['feed']['written'])                     # the feed was on
        st = fp.after_run(types.SimpleNamespace(root=self.root), settings, self.result(),
                          T0 + datetime.timedelta(minutes=5), env, FakeFinviz())
        self.assertIn('ELPW', st['warn'])                           # a tradable top-10 gainer missing 2 runs in a row
        self.assertNotIn('ZNB', st['warn'])
        now = datetime.datetime(2026, 11, 5, 6, 10).timestamp()
        rows = fp.status(self.root, now)
        self.assertEqual(rows[0][0], 'INFO')
        self.assertTrue(any(lv == 'WARN' and 'ELPW' in name for lv, name, _ in rows), rows)

    def test_after_run_off_and_no_token(self):
        settings = types.SimpleNamespace(finviz_auth='', model_params=None)
        self.assertIsNone(fp.after_run(types.SimpleNamespace(root=self.root), settings, self.result(), T0,
                                       {'OSA_FINVIZ_CHECK': 'off'}))
        self.assertIsNone(fp.after_run(types.SimpleNamespace(root=self.root), settings, self.result(), T0, {}))
        self.assertFalse((self.root / fp.CHECK_DIR).exists())

    def test_status_rows_in_osa_ctl_and_proc_check(self):
        from osa_sip import osa_ctl
        with mock.patch.object(osa_ctl, 'main_data', lambda: str(self.root)):
            res = osa_ctl.run_checks(crontab_text='', procs=[], keys=False)
        self.assertTrue(any('Finviz hot picks feed: off (default)' in r[1] for r in res), res)

    def test_replay_tables(self):
        snap = {'phase': 'pre', 'gainers': pd.DataFrame({'Ticker': ['A', 'B'], 'Company': ['a', 'b'],
                                                          'Price': [2.0, 3.0], 'Change': [0.5, 0.9], 'Volume': [1e6, 2e6]}),
                'universe': pd.DataFrame({'Ticker': ['C'], 'Close': [4.0], 'Change': [-0.2], 'Volume': [1e6]})}
        t = fp.recorded_tables(snap)
        self.assertEqual((list(t['gainers']['Ticker']), list(t['losers']['Ticker'])), (['B', 'A'], ['C']))


# ------------------------------------------------------------------ the run: Python == C++
def daily(seed, n):
    rng = np.random.default_rng(seed)
    close = 10 * np.exp(np.cumsum(rng.normal(0.004, 0.04, n)))
    open_ = close * (1 + rng.normal(0, 0.01, n))
    idx = pd.bdate_range(end=datetime.date(2026, 11, 4), periods=n)
    return pd.DataFrame({'Open': open_, 'High': np.maximum(open_, close) * 1.06, 'Low': np.minimum(open_, close) * 0.95,
                         'Close': close, 'Volume': rng.integers(1e6, 9e6, n).astype(float)}, index=idx)


def intraday(seed, day, start_min, end_min, base):
    rng = np.random.default_rng(seed)
    idx = pd.date_range(pd.Timestamp(day) + pd.Timedelta(minutes=start_min),
                        pd.Timestamp(day) + pd.Timedelta(minutes=end_min), freq='5min', tz='America/New_York')
    c = base * np.exp(np.cumsum(rng.normal(0.003, 0.01, len(idx))))
    return pd.DataFrame({'Open': c * 0.998, 'High': c * 1.01, 'Low': c * 0.99, 'Close': c,
                         'Volume': rng.integers(1e4, 1e5, len(idx)).astype(float)}, index=idx)


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_run)')
class RunParity(Tmp):
    """A run with hot picks: Python select_symbols / lists == the C++ run's, picks analyzed and holding spots."""

    def snap(self, picks_list, now):
        from osa_sip.config import Settings
        st = Settings(charts=False, candidates=3, daytrade_min_score=60.0, tech_gate=False, daytrade_top=3,
                      daytrade_gainers=0, model_params={'sip': {'price_tier_max': 0}})   # fixtures over $10: tier off
        syms = ['U0', 'U1', 'U2', 'U3', 'P1', 'P2', 'P3']
        hist = {(s, '1y', '1d', False): ('ok', daily(i, 200)) for i, s in enumerate(syms)}
        for i, s in enumerate(syms):
            hist[(s, '5d', '5m', True)] = ('ok', pd.concat([intraday(10 + i, '2026-11-04', 240, 1195, 10),
                                                            intraday(20 + i, '2026-11-05', 240, 420, 11)]))
        uni = pd.DataFrame({'Ticker': ['U0', 'U1', 'U2', 'U3'], 'Change': [0.1, 0.08, 0.05, 0.01],
                            'Source': ['Finviz movers'] * 4, 'Pre_Score': [90.0, 80.0, 70.0, 60.0]})
        tf = {s: {'info': ('ok', {'shortName': s}), 'news': ('ok', [])} for s in syms}
        return {'version': 1, 'side': 'long', 'now': now, 'phase': 'pre', 'settings': dataclasses.asdict(st),
                'universe': uni, 'gainers': pd.DataFrame(), 'news_hot': [], 'tickers': [], 'history': hist,
                'ticker_fields': tf, 'symbols': ['U0', 'U1', 'U2', 'P1', 'P2', 'P3'], 'picks': picks_list}

    def test_select_and_lists(self):
        from osa_sip import run_inputs, run_parity
        from osa_sip.runner import _held_now
        now = datetime.datetime(2026, 11, 5, 7, 0)
        entries = [picks.make_request('P1', reason='mine, "quoted", text', source='manual:personal', size_factor=0.5,
                                      now=now),
                   picks.make_request('P2', source='finviz:premarket_gainers', expires='pre', sessions='pre', now=now),
                   picks.make_request('P3', source='finviz:premarket_gainers', expires='pre', sessions='pre', now=now),
                   picks.make_request('PX', source='manual:personal', sessions='regular', now=now),
                   picks.make_request('PS', side='short', source='manual:personal', now=now)]
        snap = self.snap(entries, now)
        data = self.tmp / 'data'
        (data / 'all_stocks').mkdir(parents=True)
        with _held_now(now):
            inputs = run_inputs.export_snapshot(snap, self.tmp / 'in', all_stocks=data / 'all_stocks', data_dir=None)
            self.assertEqual(len(json.loads((inputs / 'picks.json').read_text())), 5)
            r = run_parity.run_cpp(inputs, self.tmp / 'out', stage='lists')
            self.assertEqual(r.returncode, 0, r.stderr)
            sel = json.loads((self.tmp / 'out' / 'selection.json').read_text())
            self.assertEqual(sel['symbols'], snap['symbols'])
            self.assertEqual(sel['added_picks'], ['P1', 'P2', 'P3'])
            self.assertEqual(sel['entries']['P1']['source'], 'Hot pick')
            res = run_parity.compare_lists(snap, self.tmp / 'out', {}, self.tmp / 'work', all_stocks=data / 'all_stocks')
        for x in res:
            self.assertTrue(x['match'], json.dumps(x, default=str)[:3000])
        rows = [json.loads(x) for x in (self.tmp / 'out' / 'session.jsonl').read_text().splitlines()]
        day = [json.loads(x) for x in (self.tmp / 'out' / 'daytrade.jsonl').read_text().splitlines()]
        listed = {x['Ticker']: x for x in rows + day}
        self.assertTrue(any(x.get('Pick_Slot') for x in rows + day), [x['Ticker'] for x in rows + day])
        p1 = listed.get('P1')
        if p1 is not None:
            self.assertEqual((p1['Pick_Source'], p1['Pick_Size_Factor'], p1['Pick_Reason']),
                             ('manual:personal', 0.5, 'mine, "quoted", text'))
        self.assertNotIn('PX', listed)                        # regular only
        self.assertNotIn('PS', listed)                        # short: not traded

    def test_gather_cpp_writes_the_same_picks(self):
        gather = prod_bin.prod_bin('osa_sip_inputs')
        if not gather.exists():
            self.skipTest('osa_prod not built (osa_sip_inputs)')
        from osa_sip import inputs_cpp, run_inputs
        from osa_sip.config import Paths
        from osa_sip.runner import _held_now
        now = datetime.datetime(2026, 11, 5, 7, 0)
        entries = [picks.make_request('P1', source='manual:personal', now=now)]
        snap = self.snap(entries, now)
        data = self.tmp / 'data'
        with _held_now(now):
            py = run_inputs.export_snapshot(snap, self.tmp / 'py', all_stocks=data / 'all_stocks', data_dir=None)
            req = inputs_cpp.request(snap, py, Paths(data), replay=True, work=self.tmp)
            (self.tmp / 'req.json').write_text(json.dumps(req, default=str))
            r = subprocess.run([str(gather), '--request', str(self.tmp / 'req.json'), '--out', str(self.tmp / 'cpp')],
                               capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.tmp / 'cpp' / 'picks.json').read_text(), (py / 'picks.json').read_text())
        # a picks/active.json read by the C++ gather itself: only the picks still active at the run's time
        picks.add(self.tmp / 'act', 'LATE', '', 'manual:a', expires='2026-11-05T08:00', now=now)
        picks.add(self.tmp / 'act', 'GONE', '', 'manual:a', expires='2026-11-05T07:00:30', now=now)
        req.pop('picks_entries')
        req['picks_file'] = str(self.tmp / 'act' / 'picks' / 'active.json')
        req['now'] = '2026-11-05T07:01:00'
        (self.tmp / 'req2.json').write_text(json.dumps(req, default=str))
        r = subprocess.run([str(gather), '--request', str(self.tmp / 'req2.json'), '--out', str(self.tmp / 'cpp2')],
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([p['ticker'] for p in json.loads((self.tmp / 'cpp2' / 'picks.json').read_text())], ['LATE'])


class Pipeline(Tmp):
    def test_read_picks(self):
        from osa_sip import pipeline
        paths = types.SimpleNamespace(root=self.root)
        picks.add(self.root, 'OWN', '', 'manual:a', now=T0)
        rec = [picks.make_request('REC', source='manual:b', now=T0), picks.make_request('OWN', source='manual:b', now=T0)]
        self.assertEqual([p['ticker'] for p in pipeline.read_picks(paths, T0)], ['OWN'])
        with mock.patch.dict(os.environ, {'OSA_CORE_MAIN_DATA': str(self.root)}):
            self.assertEqual([p['ticker'] for p in pipeline.read_picks(paths, T0, {'picks': rec})], ['REC', 'OWN'])
        with mock.patch.dict(os.environ, {'OSA_CORE_MAIN_DATA': str(self.tmp / 'main')}):  # a dev core: its own win
            got = pipeline.read_picks(paths, T0, {'picks': rec})
        self.assertEqual(sorted((p['ticker'], p['source']) for p in got), [('OWN', 'manual:a'), ('REC', 'manual:b')])


if __name__ == '__main__':
    unittest.main()
