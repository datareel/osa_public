# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA Cockpit (osa_sip/cockpit_app.py, the Python port of osa_prod's C++ osa_cockpit): python3 -m unittest
tests.test_cockpit_app (from python/osa_sip). Offline: a made-up data root in a temp folder.
The window start test needs an X display (DISPLAY); it is skipped without one. With $OSA_COCKPIT_CPP set to a built
C++ osa_cockpit the --dump of both is compared on the fixture.
"""
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import cockpit_app as C  # noqa: E402

DAY = '2026-11-11'          # a Wednesday, shown
PREV = '2026-11-10'         # the day before (history)


def write(path: Path, records) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join((r if isinstance(r, str) else json.dumps(r)) + '\n' for r in records))


def ts(day, hms):
    return f"{day}T{hms}-05:00"


def placed(day, hms, ticker, leg, side, qty, px, kind='LIMIT', purpose='entry'):
    return {'time': ts(day, hms), 'event': 'placed', 'intent': {
        'ticker': ticker, 'leg': leg, 'side': side, 'order_type': kind, 'quantity': qty,
        'client_order_id': f"osa{day[2:4]}{day[5:7]}{day[8:]}{ticker}{leg}",
        'limit_price': px if kind == 'LIMIT' else None, 'stop_price': px if kind == 'STOP_LOSS' else None,
        'purpose': purpose, 'session': 'ALL'}}


def status(day, hms, ticker, leg, st, qty=0, px=0):
    return {'time': ts(day, hms), 'event': 'status', 'ticker': ticker,
            'client_order_id': f"osa{day[2:4]}{day[5:7]}{day[8:]}{ticker}{leg}", 'status': st,
            'filled_qty': qty, 'filled_price': px}


def build_root(root: Path, day: str = DAY, prev: str = PREV, with_db: bool = True) -> Path:
    """A data root: production paper (two days), the night trader, the live account (no ledger), a dev core, the
    quotes, the scorer's files and (with_db) a realtime object database day with runners / gainers / hot list"""
    paper = root / 'trading' / 'webull' / 'paper'
    write(paper / f"{prev}.jsonl", [
        {'time': ts(prev, '09:30:01'), 'event': 'cycle_ok'},
        {'time': ts(prev, '09:31:00'), 'event': 'entry_mode', 'ticker': 'AAA', 'mode': 'limit',
         'reads': {'Entry_State': 'Pullback to VWAP', 'Intraday_Last': 4.1},
         'levels': {'Buy_Start': 4.0, 'Stop_Exit': 3.8, 'Sell_Target_1': 4.4}},
        {'time': ts(prev, '09:31:01'), 'event': 'entry_levels', 'ticker': 'AAA', 'levels': {'Buy_Start': 4.0}},
        placed(prev, '09:31:02', 'AAA', 'b1', 'BUY', 100, 4.0),
        status(prev, '09:32:00', 'AAA', 'b1', 'FILLED', 100, 4.0),
        placed(prev, '09:32:01', 'AAA', 'x1t', 'SELL', 100, 4.4),
        status(prev, '10:05:00', 'AAA', 'x1t', 'FILLED', 100, 4.4),
        # a news slot that broke its stop
        {'time': ts(prev, '10:00:00'), 'event': 'slot_entry', 'ticker': 'BBB', 'slot': 'news', 'ratio': 3.25,
         'source': 'finviz'},
        {'time': ts(prev, '10:00:01'), 'event': 'entry_levels', 'ticker': 'BBB', 'levels': {'Stop_Exit': 1.9}},
        placed(prev, '10:00:02', 'BBB', 'b1', 'BUY', 1000, 2.0),
        status(prev, '10:00:30', 'BBB', 'b1', 'FILLED', 1000, 2.0),
        {'time': ts(prev, '10:03:00'), 'event': 'entry_broken', 'ticker': 'BBB', 'last': 1.85, 'stop': 1.9},
        placed(prev, '10:03:01', 'BBB', 'xs', 'SELL', 1000, 1.85, purpose='exit'),
        status(prev, '10:03:10', 'BBB', 'xs', 'FILLED', 1000, 1.85),
        # flattened at the close
        {'time': ts(prev, '15:00:00'), 'event': 'news_entry', 'ticker': 'CCC', 'book': 'news'},
        placed(prev, '15:00:01', 'CCC', 'b1', 'BUY', 50, 10.0),
        status(prev, '15:00:05', 'CCC', 'b1', 'FILLED', 50, 10.0),
        placed(prev, '15:55:00', 'CCC', 'xf', 'SELL', 50, 0, kind='MARKET', purpose='flatten'),
        status(prev, '15:55:02', 'CCC', 'xf', 'FILLED', 50, 9.9),
        {'time': ts(prev, '15:55:03'), 'event': 'flattened', 'reason': 'end of day', 'sold': {'CCC': 50, 'AB': 1}},
    ])
    write(paper / f"{day}.jsonl", [
        {'time': ts(day, '04:00:00'), 'event': 'start_of_day', 'settled_cash': 10000},
        {'time': ts(day, '04:00:01'), 'event': 'goal', 'day_target': 150, 'target': 750},
        {'time': ts(day, '04:00:02'), 'event': 'cash', 'settled': 10000},
        # a runner HOD trade still held (time stop) with a target and stop working
        {'time': ts(day, '04:10:00'), 'event': 'entry_mode', 'ticker': 'DDD', 'mode': 'hod', 'model': 'runner_hod',
         'reads': {'Entry_State': 'List runner (+40%)'}},
        {'time': ts(day, '04:10:01'), 'event': 'entry_levels', 'ticker': 'DDD', 'model': 'runner_hod',
         'levels': {'Model': 'runner_hod', 'Stop_Exit': 0.75, 'Sell_Target_1': 0.95}},
        placed(day, '04:10:02', 'DDD', 'b1', 'BUY', 2000, 0.8123),
        status(day, '04:10:09', 'DDD', 'b1', 'FILLED', 2000, 0.8123),
        placed(day, '04:10:10', 'DDD', 'x1t', 'SELL', 1000, 0.95),
        placed(day, '04:10:11', 'DDD', 'x1s', 'SELL', 2000, 0.75, kind='STOP_LOSS', purpose='exit'),
        {'time': ts(day, '04:20:00'), 'event': 'replaced', 'ticker': 'DDD',
         'client_order_id': 'osa261111DDDx1t', 'limit_price': 0.97},
        # a buy working, then a cancel request
        {'time': ts(day, '09:40:00'), 'event': 'entry_mode', 'ticker': 'EEE', 'mode': 'limit',
         'levels': {'Buy_Start': 12.5, 'Stop_Exit': 12.0, 'Sell_Target_1': 13.5}},
        placed(day, '09:40:01', 'EEE', 'b1', 'BUY', 40, 12.5),
        {'time': ts(day, '09:41:00'), 'event': 'cancel_requested', 'ticker': 'EEE',
         'client_order_id': 'osa261111EEEb1', 'reason': 'stale entry'},
        # a cancelled buy
        placed(day, '09:45:00', 'FFF', 'b1', 'BUY', 10, 30.0),
        status(day, '09:46:00', 'FFF', 'b1', 'CANCELLED'),
        {'time': ts(day, '09:46:01'), 'event': 'cancel_requested', 'ticker': 'FFF',
         'client_order_id': 'osa261111FFFb1', 'reason': 'no fill'},
        # refusals (one ticker twice, one broker reject), a candidate watching
        {'time': ts(day, '09:50:00'), 'event': 'refused', 'ticker': 'GGG', 'reason': 'daily direction is bearish'},
        {'time': ts(day, '09:55:00'), 'event': 'refused', 'ticker': 'GGG', 'reason': 'daily direction is bearish'},
        {'time': ts(day, '09:56:00'), 'event': 'reject', 'ticker': 'HHH', 'side': 'BUY', 'code': 'NO_BP'},
        {'time': ts(day, '10:00:00'), 'event': 'entry_mode', 'ticker': 'III', 'mode': 'breakout',
         'reads': {'Entry_State': 'Waiting (list runner: +12%)'},
         'levels': {'Buy_Start': 5.5, 'Stop_Exit': 5.2, 'Sell_Target_1': 6.0, 'Direction': 'up'}},
        # a closed loser today: stop
        placed(day, '10:10:00', 'JJJ', 'b1', 'BUY', 300, 3.0),
        status(day, '10:10:05', 'JJJ', 'b1', 'FILLED', 300, 3.0),
        status(day, '10:30:00', 'JJJ', 'x1s', 'FILLED', 300, 2.91),
        {'time': ts(day, '10:31:00'), 'event': 'cycle_ok'},
        {'time': ts(day, '10:32:00'), 'event': 'human', 'ticker': 'GGG', 'action': 'block', 'status': 'ok'},
        'not json',
        '{"time": "%s", "event": "cycle_ok"}' % ts(day, '10:33:00'),
        '{"time": "partial line without a newline at the end',
    ])
    p = paper / f"{day}.jsonl"
    p.write_text(p.read_text().rstrip('\n'))           # the last line is still being written
    write(root / 'trading' / 'trade_settings_paper.json', [{'runner_time_stop_min': 45}])
    # the night trader: its evening before the shown day (times after midnight run on from 24:00)
    night = paper / 'night'
    write(night / f"{prev}.jsonl", [
        {'time': ts(prev, '20:05:00'), 'event': 'cycle_ok'},
        {'time': ts(prev, '20:10:00'), 'event': 'news_entry', 'ticker': 'NNN', 'night': True},
        placed(prev, '20:10:01', 'NNN', 'b1', 'BUY', 100, 2.5),
        status(prev, '20:10:30', 'NNN', 'b1', 'FILLED', 100, 2.5),
        {'time': f"{day}T01:00:00-05:00", 'event': 'night_quote', 'ticker': 'NNN', 'price': 2.6},
        {'time': f"{day}T01:00:01-05:00", 'event': 'cycle_ok'},
    ])
    write(root / 'screeners' / 'sip' / 'quotes' / f"{day}.csv", [
        'Time,Ticker,Price,Volume', f"{day}T09:30:00,DDD,0.85,1000", f"{day}T10:30:00,DDD,0.8012,2000",
        f"{day}T10:30:00,EEE,12.4,100", 'garbage', f"{day}T10:31:00,XXX,abc,1"])
    # the dev core
    write(root / 'cores' / 'registry.json', [{'production': 'public', 'cores': {'public': {}, 'zeta': {}}}])
    write(root / 'cores' / 'zeta' / 'core.json', [{'run_mode': 'virtual', 'owner': 'test'}])
    zeta = root / 'cores' / 'zeta' / 'trading' / 'webull' / 'virtual'
    write(zeta / f"{day}.jsonl", [
        placed(day, '09:35:00', 'KKK', 'b1', 'BUY', 10, 50.0),
        status(day, '09:35:10', 'KKK', 'b1', 'FILLED', 10, 50.0),
        placed(day, '09:35:11', 'KKK', 'x1t', 'SELL', 10, 52.0),
        status(day, '11:00:00', 'KKK', 'x1t', 'FILLED', 10, 52.0),
        {'time': ts(day, '11:30:00'), 'event': 'kill', 'reason': 'max daily loss'},
    ])
    # the journal scorer's files (published copy under db/journal)
    j = root / 'db' / 'journal'
    rule = {'rule': 'direction', 'label': 'Daily direction bearish', 'capacity': False, 'refusals': 12, 'saved': 7,
            'cost': 4, 'flat': 1, 'right_pct': 58.3, 'avg_max_up_pct': 6.25, 'avg_last_pct': -1.5,
            'biggest_misses': [{'ticker': 'GGG', 'day': day, 'max_up_pct': 40.0},
                               {'ticker': 'QQQQ', 'day': prev, 'max_up_pct': 12.5}]}
    cap = {'rule': 'positions', 'label': 'Max positions', 'capacity': True, 'refusals': 3, 'saved': 0, 'cost': 2,
           'flat': 1, 'right_pct': None, 'avg_max_up_pct': None, 'avg_last_pct': 2.0, 'biggest_misses': []}
    write(j / 'scorecard.json', [{'updated': f"{day}T10:35:00-05:00", 'groups': {
        'production': {'rules': [rule, cap], 'days': {day: [{'rule': 'direction', 'refusals': 2, 'saved': 1,
                                                              'cost': 1}]}},
        'zeta': {'rules': [cap]}}}])
    write(j / 'refusals' / f"{day}.json", [{'refusals': [
        {'time': ts(day, '09:50:00'), 'account': 'paper', 'ticker': 'GGG', 'rule_label': 'Daily direction bearish',
         'times': 2, 'reason': 'daily direction is bearish',
         'follow': {'scored': True, 'ref_price': 7.25, 'max_up_pct': 40.0, 'max_down_pct': -2.0, 'last_pct': 30.0,
                    'result': 'Win', 'verdict': 'cost'}},
        {'time': ts(day, '09:50:00'), 'account': 'paper', 'ticker': 'GGH', 'rule_label': 'Max positions',
         'times': 1, 'reason': 'max positions', 'follow': {'scored': False, 'why': 'no bars yet'}},
        {'time': ts(day, '09:20:00'), 'account': 'core:zeta', 'ticker': 'ZZZ', 'rule_label': 'Max positions',
         'times': 1, 'reason': 'max positions', 'follow': {'scored': True, 'verdict': 'saved', 'ref_price': 0.5,
                                                           'max_up_pct': 1, 'max_down_pct': -9, 'last_pct': -8,
                                                           'result': 'Loss'}},
    ]}])
    write(j / 'missed' / f"{day}.json", [{'picks': [
        {'day': day, 'session': 'Day', 'rank': 2, 'ticker': 'GGG', 'list_outcome': 'Win (T1)',
         'list_net_pct': 0.081, 'list_net_dollars': 81.0, 'list_why': 'score 70',
         'reasons': [{'account': 'paper', 'reason': 'daily direction is bearish', 'verdict': 'cost'},
                     {'account': 'core:zeta', 'reason': 'max positions'}]},
        {'day': day, 'session': 'Pre-market', 'rank': 5, 'ticker': 'MMM', 'list_outcome': 'Loss (stopped)',
         'list_net_pct': -0.03, 'list_net_dollars': -30.0, 'list_why': 'score 55', 'reasons': []},
        {'day': day, 'session': 'Day', 'rank': 9, 'ticker': 'OOO', 'list_outcome': 'No entry', 'list_why': 'late'}]}])
    write(j / 'missed' / f"{prev}.json", [{'picks': [
        {'day': prev, 'session': 'Day', 'rank': 1, 'ticker': 'PPP', 'list_outcome': 'Win (T2)',
         'list_net_pct': 0.12, 'list_net_dollars': 120.5, 'list_why': 'top pick'}]}])
    write(j / 'missed' / 'README.txt', ['not a json file'])
    if with_db:
        write_realtime_day(root / 'var' / 'osa_monitor' / 'realtime' / day, day)
    return root


def _record(kind, seq, payload: bytes, event_us=1, id64=0) -> bytes:
    return struct.pack('<IHHqqQQHbBBBHQII', C.RECORD_MAGIC, 1, kind, event_us, event_us, seq, 0, 0, 0, 0, 0, 0, 0,
                       id64, zlib.crc32(payload), len(payload)) + payload


RUNNERS_1 = {'at': '2026-11-11T14:30:05Z', 'runners': [
    {'Ticker': 'DDD', 'Runner_Score': 4, 'Gain_Pct': 41.5, 'Last': 0.83, 'Upside_Pct': 12.0,
     'Runner_Reasons': 'volume surge; low float 3.1M', 'News_Hot_Rating': 'up_lot', 'News_Hot_Title': 'DDD wins'},
    {'Ticker': 'GGG', 'Runner_Score': 3, 'Gain_Pct': 25.0, 'Last': 7.9, 'Upside_Pct': 0.0},
    {'Ticker': 'OLD', 'Runner_Score': 2, 'Gain_Pct': 90.0, 'Last': 1.2, 'Upside_Pct': 3.0}]}
RUNNERS_2 = {'at': '2026-11-11T15:10:00Z', 'runners': [
    {'Ticker': 'DDD', 'Runner_Score': 5, 'Gain_Pct': 44.0, 'Last': 0.86, 'Upside_Pct': 10.0,
     'Runner_Reasons': 'volume surge', 'News_Hot_Rating': 'up_lot', 'News_Hot_Title': 'DDD wins'},
    {'Ticker': 'GGG', 'Runner_Score': 3, 'Gain_Pct': 26.5, 'Last': 8.0, 'Upside_Pct': 1.5},
    {'Ticker': 'NEW', 'Runner_Score': 1, 'Gain_Pct': 26.5, 'Last': 2.0, 'Upside_Pct': 4.0}]}
GAINERS = {'rows': [
    {'Ticker': 'TINY', 'Change': 0.55, 'Price': 0.42, 'Dollar_Volume': 90000, 'Spread_Pct': 1.25, 'Exchange': 'OTC',
     'Passed': False, 'Company': 'Tiny Co'},
    {'Ticker': 'DDD', 'Change': 0.44, 'Price': 0.86, 'Dollar_Volume': 2500000, 'Spread_Pct': 0.5, 'Exchange': 'NASDAQ',
     'Passed': True, 'Company': 'DDD Inc'},
    {'Ticker': 'UUU', 'Change': 0.3, 'Price': 15.0, 'Dollar_Volume': 1234567.891, 'Exchange': 'NYSE', 'Passed': True,
     'Company': 'U'}]}
HOT = {'items': [
    {'published': '2026-11-11T13:05:00Z', 'symbol': 'GGG', 'rating': 'explode', 'score': 9, 'rule': 'fda',
     'check': {'verdict': 'ok', 'rating_after': 'up_lot'}, 'price': 7.25, 'title': 'GGG approval'},
    {'published': '2026-11-11T14:00:00Z', 'symbol': 'VVV', 'rating': 'dumped', 'score': 2.5, 'rule': 'offering',
     'title': 'VVV offering'}]}


def write_realtime_day(d: Path, day: str) -> None:
    """A realtime day (osa_ingest's events.gxd + commit.bin layout) with two runner snapshots, a gainers scan, a hot
    list and a trade record the cockpit skips"""
    d.mkdir(parents=True, exist_ok=True)
    recs = [(C.KIND_RUNNERS, RUNNERS_1), (10, {'event': 'cycle_ok'}), (C.KIND_SCAN_GAINERS, GAINERS),
            (C.KIND_HOT_STATE, HOT), (C.KIND_RUNNERS, RUNNERS_2)]
    body = b'\0' * 136
    for seq, (kind, obj) in enumerate(recs, 1):
        body += b'\x01' * 12 + _record(kind, seq, json.dumps(obj, separators=(',', ':')).encode(), event_us=seq,
                                       id64=seq)
    (d / 'events.gxd').write_bytes(body)
    commit = struct.pack('<IIQQQqqi12s', C.COMMIT_MAGIC, 2, 4, len(recs), len(recs), len(body),
                         1795000000000000, 1, day.encode())
    (d / 'commit.bin').write_bytes(commit + b'\0' * (4096 - len(commit)))


class CockpitBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = build_root(Path(self.tmp.name) / 'osa_data')
        # DEV's cores ($OSA_DEV_DATA/cores since 12/04/2026): the scratch main root here, as production's layout
        _dev = mock.patch.dict(os.environ, {'OSA_DEV_DATA': str(self.root)})
        _dev.start()
        self.addCleanup(_dev.stop)
        self.env = {k: os.environ.get(k) for k in ('OSAvar', 'OSAdb', 'OSA_DATA')}
        for k in self.env:
            os.environ.pop(k, None)

    def tearDown(self):
        for k, v in self.env.items():
            if v is not None:
                os.environ[k] = v
        self.tmp.cleanup()

    def cockpit(self, core='', day=DAY):
        c = C.Cockpit(str(self.root), '', core)
        c.open(day)
        return c


class FormatTest(unittest.TestCase):
    def test_money_price_pct(self):
        self.assertEqual(C.money(1234567.891), '$1.23M')
        self.assertEqual(C.money(-1234.5, True), '-$1,234.50')
        self.assertEqual(C.money(0.0, True), '$0.00')
        self.assertEqual(C.money(12.345, True), '+$12.35' if '%.2f' % 12.345 == '12.35' else '+$12.34')
        self.assertEqual(C.money(999999.994), '$999,999.99')
        self.assertEqual(C.price(0.5), '0.5000')
        self.assertEqual(C.price(12.0), '12.00')
        self.assertEqual(C.price(0), '-')
        self.assertEqual(C.pct(0.0123), '+1.23%')
        self.assertEqual(C.pct_points(None), '-')
        self.assertEqual(C.age_text(119), '119 s')
        self.assertEqual(C.age_text(7199), '119 min')
        self.assertEqual(C.held_for(100, 100 + 3 * 3600 + 120), '3h 2m')
        self.assertEqual(C.clock(25 * 3600 + 60), '01:01')
        self.assertEqual(C.c_round(-2.5), -3.0)
        self.assertEqual(C.c_round(2.5), 3.0)
        self.assertEqual(C.jstr({'a': 1.0, 'b': {'y': 1, 'x': [True]}}, 'b'), '{"x":[true],"y":1}')
        self.assertEqual(C.jstr({'a': 1.0}, 'a'), '1.0')
        self.assertEqual(C.week_start('2026-11-11'), '2026-11-09')
        self.assertEqual(C.session_name(9 * 3600 + 1799), 'Pre-market')
        self.assertEqual(C.session_name(25 * 3600), 'Overnight')

    def test_cxx_sort_matches_order_and_ties(self):
        import random
        rnd = random.Random(7)
        for n in (0, 1, 2, 5, 16, 17, 40, 300):
            a = [rnd.randint(0, 9) for _ in range(n)]
            b = list(a)
            C.cxx_sort(b, lambda x, y: x > y)
            self.assertEqual(b, sorted(a, reverse=True))
        # a list that drives the introsort into its heap sort fallback still sorts
        a = list(range(2000)) * 2
        C.cxx_sort(a, lambda x, y: x < y)
        self.assertEqual(a, sorted(a))


class ModelTest(CockpitBase):
    def test_accounts_and_cores(self):
        c = self.cockpit()
        self.assertEqual([a.account.name for a in c.accounts], ['live', 'paper', 'paper-night'])
        self.assertTrue(c.core.production)
        z = self.cockpit('zeta')
        self.assertEqual([a.account.name for a in z.accounts], ['core:zeta'])
        self.assertEqual(z.core.run_mode, 'virtual')
        self.assertEqual([x.label() for x in C.load_cores(str(self.root))],
                         ['public (production, paper)', 'zeta (dev, virtual)'])

    def test_day_and_trades(self):
        c = self.cockpit()
        paper = c.accounts[1]
        self.assertEqual(sorted(paper.history), [PREV])
        prev = {t.ticker: t for t in paper.history[PREV]}
        self.assertEqual(prev['AAA'].result, 'Win')
        self.assertEqual(prev['AAA'].net, 40.0)
        self.assertEqual(prev['AAA'].entry_type, 'plan_limit')
        self.assertTrue(prev['AAA'].cause.startswith('target hit (T1); limit entry while Pullback to VWAP'))
        self.assertEqual(prev['BBB'].book, 'News slot')
        self.assertEqual(prev['BBB'].cause, 'entry broke its stop; news slot news')
        self.assertEqual(prev['BBB'].entry_type, 'news_slot')
        self.assertEqual(prev['CCC'].book, 'News book')
        self.assertEqual(prev['CCC'].cause, 'flattened under the cost')
        today = {t.ticker: t for t in paper.today}
        self.assertEqual(today['DDD'].result, 'Open')
        self.assertEqual(today['DDD'].book, 'Runner HOD')
        self.assertEqual(today['DDD'].session, 'Pre-market')
        self.assertEqual(today['DDD'].entry_type, 'list_runner_hod')
        self.assertAlmostEqual(today['DDD'].last, 0.8012)        # the last quote
        self.assertEqual(today['JJJ'].exits, 'stop')
        # the partial last line is not read; the bad line is skipped
        self.assertEqual(paper.day.cycles, 2)
        self.assertEqual(paper.day.held(), 1)
        self.assertEqual(paper.day.working(), 3)                 # DDD x1t, x1s, EEE b1
        night = c.accounts[2]
        self.assertEqual(night.src.day, PREV)                   # before its evening: the last night
        self.assertEqual(night.day.lanes[0].last_price, 2.6)
        self.assertEqual(night.today[0].entry_type, 'night_news')

    def test_doing_now(self):
        rows = {(r[0][0], r[0][1]): r[0] for r in C.doing_rows(self.cockpit())}
        self.assertEqual(rows[('paper', 'DDD')][2:], ['Exiting', '04:20', 'holding 2000 @ 0.8123, last 0.8012 '
                                                     '(-$22.20), exits working'])
        self.assertEqual(rows[('paper', 'EEE')][4], 'buy working: b1 40 @ 12.50, stop 12.00, T1 13.50')
        self.assertEqual(rows[('paper', 'FFF')][4], 'buy CANCELLED: no fill')
        self.assertEqual(rows[('paper', 'GGG')][4], 'refused: daily direction is bearish (2x)')   # a human mark after
        self.assertEqual(rows[('paper', 'HHH')][4], 'refused: broker rejected the buy: NO_BP')
        self.assertEqual(rows[('paper', 'III')][4], 'watching: buy at 5.50, stop 5.20, T1 6.00 '
                                                    '(Waiting (list runner: +12%))')
        self.assertEqual(rows[('paper', 'JJJ')][4], 'closed: -$27.00 (stop)')
        order = [r[0][2] for r in C.doing_rows(self.cockpit())]
        self.assertEqual(order[:3], ['Exiting', 'Held', 'Working'])

    def test_positions_and_working(self):
        c = self.cockpit()
        pos = C.position_rows(c)
        self.assertEqual(len(pos), 2)
        ddd = [r for r, _ in pos if r[1] == 'DDD'][0]
        self.assertEqual(ddd[:8], ['paper', 'DDD', 'Runner HOD · Pre-market', '2000', '0.8123', '0.8012', '-$22.20',
                                   '-1.37%'])
        self.assertEqual(ddd[10], 'time stop due; x1t 1000 @ 0.9700, x1s 2000 @ 0.7500')
        self.assertEqual(ddd[11], '15h 49m')
        work = C.working_rows(c)
        self.assertEqual([r[0][1:4] for r in work], [['DDD', 'x1t', 'SELL'], ['DDD', 'x1s', 'SELL'],
                                                    ['EEE', 'b1', 'BUY']])
        self.assertEqual(work[2][0][11], 'cancel requested: stale entry')

    def test_tabs(self):
        c = self.cockpit()
        trades = c.all_trades()
        self.assertEqual([t.ticker for t in trades][:3], ['JJJ', 'DDD', 'NNN'])
        fills = C.fill_rows(c)
        self.assertEqual(fills[0][0][:5], [DAY, '10:30', 'paper', 'JJJ', 'SELL'])
        self.assertIn(['flatten', '-$5.00'], [r[8:10] for r, _ in fills])
        self.assertIn('target T1', [r[8] for r, _ in fills])
        models = [r[0][0] for r in C.model_rows(c, trades)]
        self.assertEqual(models[0], 'paper · ALL')
        self.assertIn('     SIP list · Day', models)         # the C++ byte cut leaves the space after the dot
        days = C.day_rows(trades)
        self.assertEqual(days[-1][0][:2], [PREV, 'paper'])
        wl = C.winner_loser_rows(trades)
        self.assertEqual(wl[0][0][:4], ['WINNER', PREV, 'paper', 'AAA'])
        self.assertEqual(wl[-1][0][0], 'LOSER')
        feed = C.feed_rows(c)
        details = [r[0][4] for r in feed]
        self.assertIn('BUY 2000 LIMIT @ 0.8123 (entry b1)', details)
        self.assertNotIn('{"AB":1,"CCC":50}', details)          # the history day's flatten: not today's feed
        self.assertNotIn('cycle_ok', [r[0][2] for r in feed])

    def test_scorer_and_db(self):
        c = self.cockpit()
        self.assertEqual(c.runner_source, 'object database')
        runners = C.runner_rows(c)
        self.assertEqual([r[0][0] for r in runners], ['DDD', 'GGG', 'NEW', 'OLD'])
        self.assertEqual(runners[0][0][1:7], ['listed now', '5', '+44.0%', '0.8600', '10.0%', 'yes: paper (holding)'])
        self.assertEqual(runners[0][0][10], '14:30Z')
        self.assertEqual(runners[1][0][7], 'paper: refused: daily direction is bearish (2x)')
        self.assertEqual(runners[3][0][1], 'earlier')
        gainers = C.gainer_rows(c)
        self.assertEqual([r[0][0] for r in gainers], ['DDD', 'UUU', 'TINY'])
        self.assertEqual(gainers[1][0][3:5], ['$1.23M', '-'])
        self.assertEqual(gainers[2][0][6:8], ['under $ volume', 'not on our list'])
        hot = C.hot_rows(c)
        self.assertEqual(hot[0][0][:4], ['14:00Z', 'VVV', 'dumped', '2.5'])
        self.assertEqual(hot[1][0][5], 'ok up_lot')
        score = C.scorecard_rows(c)
        self.assertEqual(score[0][0][:10], ['Daily direction bearish', 'quality', '12', '7', '4', '1', '58%', '+6.2%',
                                            '-1.5%', '2 / 1 / 1'])
        self.assertEqual(score[0][0][10], 'GGG 11-11 +40.0%, QQQQ 11-10 +12.5%')
        self.assertEqual(score[1][0][1], 'capacity')
        refusals = C.refusal_rows(c)
        self.assertEqual(len(refusals), 2)                     # core:zeta's left out
        self.assertEqual(refusals[0][0][10], 'COST (blocked a winner)')
        self.assertEqual(refusals[1][0][10], 'no bars yet')
        missed = C.missed_rows(c)
        self.assertEqual([r[0][3] for r in missed], ['GGG', 'MMM', 'OOO', 'PPP'])
        self.assertEqual(missed[0][0][7], 'paper: daily direction is bearish')
        self.assertEqual(missed[1][0][7], 'this core did not refuse it: score 55')
        self.assertEqual(missed[0][1], 'down')                 # a missed winner hurts
        z = self.cockpit('zeta')
        self.assertEqual([r[0][0] for r in C.scorecard_rows(z)], ['Max positions'])
        self.assertEqual(C.missed_rows(z)[0][0][7], 'core:zeta: max positions')

    def test_db_follows_new_records_and_a_swap(self):
        c = self.cockpit()
        d = self.root / 'var' / 'osa_monitor' / 'realtime' / DAY
        self.assertFalse(c.poll_runners())
        gxd = (d / 'events.gxd').read_bytes()
        extra = b'\x01' * 12 + _record(C.KIND_RUNNERS, 6, json.dumps(
            {'at': '2026-11-11T16:00:00Z', 'runners': [{'Ticker': 'LATE', 'Gain_Pct': 5}]}).encode(), 6, 6)
        with open(d / 'events.gxd', 'ab') as f:
            f.write(extra)
        commit = bytearray((d / 'commit.bin').read_bytes())
        struct.pack_into('<QQq', commit, 16, 6, 6, len(gxd) + len(extra))
        (d / 'commit.bin').write_bytes(bytes(commit))
        self.assertTrue(c.poll_runners())
        self.assertEqual([r for r in c.runners if c.runners[r].current], ['LATE'])
        # a swap (new files): read again, each record given once
        tmp = d.parent / 'swap'
        write_realtime_day(tmp, DAY)
        os.replace(tmp / 'events.gxd', d / 'events.gxd')
        self.assertFalse(c.poll_runners())

    def test_dev_core_and_cards(self):
        z = self.cockpit('zeta')
        cards = C.header_cards(z)
        self.assertEqual(cards[0]['title'], f"Core zeta  {DAY}")
        self.assertEqual(cards[1]['frame'], 'down')
        self.assertTrue(cards[1]['lines'][2].startswith('KILLED 11:30: max daily loss'))
        m = C.money_panel(z)
        self.assertEqual(m['verdict'], 'YES: MAKING MONEY (virtual)')
        c = self.cockpit()
        m = C.money_panel(c)
        self.assertEqual(m['verdict'], 'NOT TRADING LIVE YET')
        self.assertTrue(m['models_title'].startswith('Paper models making money: 1 of 5'))
        cards = C.header_cards(c)
        self.assertEqual(cards[1]['banner'], '\u25CF REAL MONEY - LIVE (public)')
        self.assertEqual(cards[1]['lines'][2], 'not trading: no live ledger today')
        self.assertEqual(cards[2]['lines'][2], 'day target $150.00, week goal $750.00')
        self.assertEqual(cards[3]['title'], 'Night (paper)  (11-10 evening)')
        self.assertIn('rule scorecard 2026-11-11T10:35:00-05:00', C.status_text(c))

    def test_list_alarm(self):
        c = self.cockpit()
        self.assertEqual(C.list_alarm(c), '')
        write(self.root / 'var' / 'osa_monitor' / 'list_alarm.json',
              [{'ok': False, 'warnings': ['SIP list stale', 'gainers stale'], 'time': '2026-11-11T10:05:00-05:00'}])
        self.assertEqual(C.list_alarm(c), '  \u26A0 LISTS STALE: SIP list stale; gainers stale  (10:05)')


def _norm(text: str) -> str:
    text = re.sub(r'\d\d:\d\d:\d\d \(\d+[smh] ago\)', 'T (N ago)', text)
    return re.sub(r'cycle \d+ (s|min|h) ago', 'cycle N ago', text)


class DumpTest(CockpitBase):
    def test_dump_sections(self):
        text = C.dump(str(self.root), '', '', DAY)
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith(f"OSA cockpit {DAY}  core public (production)  (3 accounts, runners from "
                                            f"object database, scorecard 2026-11-11T10:35:00-05:00)"))
        self.assertTrue(lines[1].startswith('Updated: Ledgers:  paper '))
        self.assertIn('  LIVE (public) - REAL MONEY day 2026-11-11: today $0.00 (closed $0.00, open $0.00), to date '
                      '$0.00, 0W 0L, 0 held, 0 working, cycle - ago', lines)
        heads = [ln for ln in lines if ln.startswith('== ')]
        self.assertEqual([h.rsplit(' (', 1)[0] for h in heads], [
            '== Positions now', '== Doing now', '== Buys & sells', '== Gainers now', '== Hot news', '== Runners',
            '== Round trips', '== Entry types', '== Models', '== Model days', '== Winners & losers', '== Missed picks',
            '== Rule scorecard', '== Refusals today', '== Working orders', '== Event feed', '== Days'])
        self.assertIn('== Working orders (3)', heads)
        z = C.dump(str(self.root), '', 'zeta', DAY)
        self.assertIn('  Core zeta (virtual)    day 2026-11-11: today +$20.00 (closed +$20.00, open $0.00), to date '
                      '+$20.00, 1W 0L, 0 held, 0 working, cycle - ago KILLED: max daily loss', z.splitlines())

    def test_command_line(self):
        app = HERE.parent / 'osa_cockpit_app.py'
        env = dict(os.environ, OSA_DATA=str(self.root))
        r = subprocess.run([sys.executable, str(app), '--version'], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip(), 'OSA cockpit: every account and trader in real time version 1.00')
        r = subprocess.run([sys.executable, str(app), '--dump', '--day', DAY, '--core', 'zeta'], capture_output=True,
                           text=True, timeout=60, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(_norm(r.stdout), _norm(C.dump(str(self.root), '', 'zeta', DAY)))
        r = subprocess.run([sys.executable, str(app), f"--data={self.root}", '--dump', f"--day={DAY}"],
                           capture_output=True, text=True, timeout=60)
        self.assertIn('core public (production)', r.stdout)

    @unittest.skipUnless(os.environ.get('OSA_COCKPIT_CPP'), 'set OSA_COCKPIT_CPP to a built C++ osa_cockpit')
    def test_same_dump_as_the_cpp_window(self):
        """The C++ reader opens only a real gxDatabase file, so this root has no realtime day (runners from none)"""
        root = build_root(Path(self.tmp.name) / 'no_db', with_db=False)
        for core in ('', 'zeta'):
            argv = [os.environ['OSA_COCKPIT_CPP'], f"--data={root}", '--dump', f"--day={DAY}"]
            r = subprocess.run(argv + ([f"--core={core}"] if core else []), capture_output=True, text=True,
                               timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(_norm(r.stdout), _norm(C.dump(str(root), '', core, DAY)))


@unittest.skipUnless(os.environ.get('DISPLAY'), 'needs an X display')
class WindowTest(CockpitBase):
    def test_smoke(self):
        app = HERE.parent / 'osa_cockpit_app.py'
        r = subprocess.run([sys.executable, str(app), f"--data={self.root}", '--smoke', '--day', DAY, '--tab', '10'],
                           capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('osa_cockpit smoke: core public (production), day 2026-11-11, 3 accounts', r.stdout)


if __name__ == '__main__':
    unittest.main()
