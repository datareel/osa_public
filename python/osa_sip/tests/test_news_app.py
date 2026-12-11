# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA News (osa_sip/news_app.py, the Tk port of osa_prod's C++ osa_news): the day's items from the day file and the
hot list, the filters, the hot check text, the weekend queue, the news object database's body decoding and the
Stories / World / Calendar rows, the --dump CSV on a fixture; the same --dump as the C++ binary when one is built
($OSA_PROD_CPP_BIN/osa_news). python3 -m unittest tests.test_news_app (from python/osa_sip). Offline.
"""

import datetime
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from osa_sip import news_app as N  # noqa: E402

APP = os.path.join(os.path.dirname(HERE), 'osa_news_app.py')
DAY = '2026-11-20'


def cpp_bin():
    d = os.environ.get('OSA_PROD_CPP_BIN')
    p = os.path.join(d, 'osa_news') if d else ''
    return p if p and os.access(p, os.X_OK) else ''


def iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def make_fixture(root: Path):
    store = root / 'db/news/store' / DAY
    store.mkdir(parents=True)
    items = [
        {'id': 'a1', 'time': '2026-11-20T14:35:00Z', 'title': 'ACME wins, a "big" deal', 'symbols': ['ACME', 'BCO'],
         'subjects': ['ACME'], 'apis': ['finviz', 'sec'], 'rating': 'up_lot', 'rating_rule': 'contract',
         'rating_conf': 0.81, 'kind': 'news', 'publisher': 'Wire', 'url': 'https://x.test/a1'},
        {'id': 'b2', 'time': '2026-11-20T10:00:00Z', 'title': 'Early', 'symbols': ['BCO'], 'apis': ['yahoo'],
         'rating': 'down_lot', 'kind': 'filing'},
        {'id': 'c3', 'time': '2026-11-21T02:00:00Z', 'title': 'Overnight one', 'symbols': ['ZZZ'], 'apis': ['finviz'],
         'rating': 'up_little'},
        {'id': 'd4', 'time': '2026-11-19T15:00:00Z', 'title': 'Other day', 'symbols': ['OLD'], 'apis': ['finviz']},
        {'id': 'b2', 'time': '2026-11-20T10:00:00Z', 'title': 'Early (newer line)', 'symbols': ['BCO', 'ACX'],
         'apis': ['yahoo', 'finviz'], 'rating': 'down_lot', 'kind': 'filing'},
    ]
    lines = [json.dumps(i) for i in items] + ['{"id": "bad", "rating_conf": NaN}', 'not json']
    (store / 'news.jsonl').write_text('\n'.join(lines) + '\n{"id": "torn"')
    now = time.time()
    hot = {'items': [
        {'id': 'a1', 'key': 'a1:ACME', 'symbol': 'ACME', 'rating': 'up_lot', 'liquidity': 'ok', 'seen': iso(now - 3600),
         'title': 'ACME wins', 'apis': ['finviz'], 'conf': 0.81, 'published': '2026-11-20T14:35:00Z',
         'check': {'verdict': 'confirm', 'rating_after': 'explode', 'points': 12, 'seconds': 1.234,
                   'reasons': ['volume 5x'], 'quote': {'source': 'alpaca_sip', 'last': 10.5, 'vwap': 10.1},
                   'volume_after': {'5': {'ratio': 5.04, 'move': 0.031}}, 'provisional': True,
                   'provisional_why': 'thin bars'}, 'run_prob': 0.42},
        {'id': 'c3', 'key': 'c3:ZZZ', 'symbol': 'ZZZ', 'rating': 'up_little', 'seen': iso(now - 7200),
         'title': 'Overnight one', 'published': '2026-11-21T02:00:00Z'},
    ]}
    (root / 'news/hot').mkdir(parents=True)
    (root / 'news/hot/hot_list.json').write_text(json.dumps(hot))
    (root / 'news/hot/runners.json').write_text(json.dumps(
        {'at': '2026-11-20T15:00:00Z', 'runners': [{'Ticker': 'ACME', 'Gain_Pct': 23.4}]}))


class NewsAppTest(unittest.TestCase):
    def setUp(self):
        os.environ['TZ'] = 'America/New_York'
        time.tzset()
        self.tmp = tempfile.mkdtemp(prefix='osa_news_tk_')
        self.root = Path(self.tmp)
        make_fixture(self.root)
        self.env = {k: v for k, v in os.environ.items() if k not in ('OSAvar', 'OSAdb', 'OSAetc')}
        self.env['TZ'] = 'America/New_York'
        self.saved = {k: os.environ.pop(k) for k in ('OSAvar', 'OSAdb', 'OSAetc') if k in os.environ}

    def tearDown(self):
        os.environ.update(self.saved)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def source(self):
        src = N.NewsSource()
        src.open(str(self.root), DAY)
        return src

    def test_items_from_the_day_file(self):
        src = self.source()
        self.assertFalse(src.use_db)
        self.assertEqual(sorted(src.items), ['a1', 'b2', 'c3', 'd4'])
        self.assertEqual(src.items['b2'].title, 'Early (newer line)')
        shown = N.visible(src, N.Filter())
        self.assertEqual([n.id for n in shown], ['c3', 'a1', 'b2'])     # newest first, the day's only
        self.assertEqual(N.item_row(shown[1], src.hot.get('a1')),
                         ['09:35', 'Day', 'ACME BCO', 'up_lot', 'news', 'ACME wins, a "big" deal', 'Wire', 'finviz+sec',
                          'HOT confirm -> explode  sip 5.0x P'])
        self.assertEqual(N.session_of(shown[0].secs), 'Overnight')
        self.assertEqual(N.trade_tickers(shown[1]), ['ACME'])
        self.assertEqual(N.trade_tickers(shown[2]), ['BCO', 'ACX'])

    def test_filters(self):
        src = self.source()
        ids = lambda f: [n.id for n in N.visible(src, f)]
        self.assertEqual(ids(N.Filter(hot_only=True)), ['c3', 'a1'])
        self.assertEqual(ids(N.Filter(source='sec')), ['a1'])
        self.assertEqual(ids(N.Filter(ticker='AC')), ['a1', 'b2'])
        self.assertEqual(ids(N.Filter(session='Pre-market')), ['b2'])
        self.assertEqual(ids(N.Filter(rating='down_lot')), ['b2'])

    def test_detail_and_status(self):
        src = self.source()
        d = N.item_detail(str(self.root), src.items['a1'], src.hot['a1'])
        self.assertIn('Published 09:35:00 ET (2026-11-20T14:35:00Z)   Day', d)
        self.assertIn('Check: confirm -> explode (+12 points, 1.23 s)\n  volume 5x\nQuote: last 10.50, VWAP 10.10', d)
        self.assertIn('Volume after the news:  5 min 5.0x (+3.1%)', d)
        self.assertIn('Provisional: thin bars', d)
        self.assertIn('Run probability: 42%', d)
        self.assertIn('Technical check ACME: not on a SIP list now', d)
        self.assertEqual(N.runners_text(src.runners), 'Runners 15:00Z: ACME +23%')
        self.assertEqual(N.manager_text(None), 'News manager: no state')

    def test_queue(self):
        src = self.source()
        q = N.queue_items(src.hot_entries, time.time(), src.holidays)
        self.assertTrue(all(x.q_state == 'queued' for x in q))
        if q:
            self.assertTrue(N.queue_row(q[0])[8].startswith('recheck '))

    def test_body_decoding(self):
        def s(x):
            b = x.encode()
            return struct.pack('<I', len(b)) + b
        body = (struct.pack('<H', 1) + s('news:2026-11-20:calendar:cpi') + struct.pack('<qq', 5, 1) + s('') +
                struct.pack('<q', -1))
        vals = {'s': s('x'), 'i': struct.pack('<q', 0), 'f': struct.pack('<d', float('nan')), 'S': struct.pack('<I', 0)}
        for name, kind in N.MEMBERS[16]:
            body += s('08:30') if name == 'time_et' else s('released') if name == 'status' else vals[kind]
        body += s('CPI came in hot.')
        o = N.decode_object(16, body)
        self.assertEqual((o['time_et'], o['status'], o['narrative']), ('08:30', 'released', 'CPI came in hot.'))
        self.assertIsNone(N.decode_object(16, body[:-3]))
        self.assertIsNone(N.decode_object(16, struct.pack('<H', 2) + body[2:]))     # a version the class has not
        o.update(event_id='news:2026-11-20:calendar:cpi')
        rows = N.calendar_rows([o], [], [])
        self.assertEqual(rows[0]['cells'][:3], ['08:30', 'x', 'x'])
        self.assertEqual(rows[0]['rating'], 'up_little')
        self.assertEqual(N.move_cell([0.0123], 'y', 0), '+0.01%')
        self.assertEqual(N.move_cell([float('nan')], 'y', 0), 'no bars')
        self.assertEqual(N.move_cell([], '.', 0), '...')
        self.assertEqual(N.num(2.3456789, '%'), '2.346%')

    def test_dump(self):
        out = subprocess.run([sys.executable, APP, '--dump', '--data=' + str(self.root), '--day=' + DAY],
                             capture_output=True, text=True, env=self.env)
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = out.stdout.splitlines()
        self.assertEqual(lines[0], 'Time_ET,Session,Tickers,Rating,Kind,Title,Publisher,Sources,Hot')
        self.assertEqual(lines[2], '09:35,Day,ACME BCO,up_lot,news,"ACME wins, a ""big"" deal",Wire,finviz+sec,'
                                   'HOT confirm -> explode  sip 5.0x P')
        self.assertIn('from the day file and the JSON files', out.stderr)
        miss = subprocess.run([sys.executable, APP, '--dump', '--data=' + str(self.root), '--day=2026-01-02'],
                              capture_output=True, text=True, env=self.env)
        self.assertEqual(miss.returncode, 1)
        self.assertIn('ERROR - No news file', miss.stderr)
        tab = subprocess.run([sys.executable, APP, '--dump', '--tab=stories', '--data=' + str(self.root),
                              '--day=' + DAY], capture_output=True, text=True, env=self.env)
        self.assertEqual(tab.stdout, 'Id,First ET,Last ET,Ticker,Rating,Items,Headline,5m,30m,60m,Close,Links,'
                                     'Link_Targets\n')
        self.assertEqual(tab.stderr, 'osa_news: %s stories: 0 rows\n' % DAY)

    @unittest.skipUnless(cpp_bin(), 'no C++ osa_news ($OSA_PROD_CPP_BIN)')
    def test_dump_equals_cpp(self):
        for args in ([], ['--hot'], ['--queued'], ['--ticker=ac'], ['--source=finviz'], ['--session=Overnight'],
                     ['--tab=stories'], ['--tab=calendar'], ['--day=2026-01-02']):
            a = ['--dump', '--data=' + str(self.root), '--day=' + DAY] + args
            cpp = subprocess.run([cpp_bin()] + a, capture_output=True, env=self.env)
            py = subprocess.run([sys.executable, APP] + a, capture_output=True, env=self.env)
            self.assertEqual((py.returncode, py.stdout.decode(), py.stderr.decode()),
                             (cpp.returncode, cpp.stdout.decode(), cpp.stderr.decode()), args)

    def test_smoke_and_trade(self):
        if not os.environ.get('DISPLAY'):
            self.skipTest('no display')
        out = subprocess.run(['timeout', '20', sys.executable, APP, '--smoke', '--data=' + str(self.root),
                              '--day=' + DAY], capture_output=True, text=True, env=self.env)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('osa_news smoke: 3 items shown', out.stdout)
        stub = self.root / 'stub_trade.sh'
        stub.write_text('#!/bin/sh\necho "$@" > "%s/trade_args"\n' % self.root)
        stub.chmod(0o755)
        env = dict(self.env, OSA_NEWS_MANUAL_TRADE=str(stub))
        out = subprocess.run(['timeout', '20', sys.executable, APP, '--test-trade=1:long', '--data=' + str(self.root),
                              '--day=' + DAY], capture_output=True, text=True, env=env)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('osa_news trade: Buy long ACME: order window pid', out.stderr)
        for _ in range(50):
            if (self.root / 'trade_args').exists():
                break
            time.sleep(0.1)
        self.assertEqual((self.root / 'trade_args').read_text().split()[:5], ['gui', '--ticker', 'ACME', '--side', 'long'])


if __name__ == '__main__':
    unittest.main()
