# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news gate table (cpp/osa_ingest news_gate.bin) against the JSON gate: the same news, written by the news
stack's own Store and hot list files, must give the same decision for every ticker, side and news-only session;
a missing, stale or busy table falls back to the JSON files. Needs cpp/bin/osa_ingest (skipped without it).
A fixed clock (NOW, 10:49 ET): osa_ingest --once --now builds the table as of it, so a run that crosses 11:00 ET (or
any other time) gives the same answers; the --follow part alone runs on the wall clock.
Offline: python3 -m unittest tests.test_news_gate_table (python/osa_sip).
"""

import dataclasses
import datetime
import json
import mmap
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / 'osa_news'))
os.environ.setdefault('TZ', 'America/New_York')

from osa_news.store import Store  # noqa: E402
from osa_sip.broker import news_gate as G  # noqa: E402
from osa_sip.news_paths import news_tree  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402

BIN = HERE.parents[2] / 'cpp' / 'bin' / 'osa_ingest'
UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 11, 6, 15, 49, tzinfo=UTC)      # Friday 10:49 ET: REQF's fresh_at is 10:59 ET


def ingest(data, backend, at=None):
    """osa_ingest --once: the store and hot files into the day databases and the gate table, as of `at` (NOW)."""
    at = at or NOW
    return subprocess.run([str(BIN), '--once', '--now', iso(at.astimezone(UTC)), '--backend', backend,
                           '--data', str(data), '--var', str(data / 'var')], capture_output=True, text=True)


def iso(dt):
    return dt.strftime('%Y-%m-%dT%H:%M:%SZ')


def item(k, syms, rating, ago_h, subjects='same', title=None):
    when = NOW - datetime.timedelta(hours=ago_h)
    it = {'id': f"{0xA000 + k:016x}", 'symbols': list(syms), 'time': iso(when), 'fetched': iso(when),
          'title': title or f"{syms[0]} story {k}", 'rating': rating, 'rating_rule': 'test', 'rating_conf': 0.9,
          'api': 'test', 'apis': ['test'], 'kind': 'news', 'tags': []}
    if subjects == 'same':
        it['subjects'] = list(syms)
    elif subjects is not None:
        it['subjects'] = list(subjects)
    return it


@unittest.skipUnless(BIN.exists(), 'cpp/bin/osa_ingest not built')
class GateTableParityTest(unittest.TestCase):
    BACKEND = 'datareel'
    # the news database's layout (install 2026-11-02n): 'old' = news/{store,by_symbol} (before the migration),
    # 'db' = db/news/{store,by_symbol} (after it; needs an osa_ingest built from 2026-11-02n)
    LAYOUT = 'old'

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.data = Path(self.tmp)
        os.environ.pop('OSA_CORE_MAIN_DATA', None)
        os.environ.pop('OSA_NEWS_GATE_TABLE', None)
        self.items = [
            item(1, ['DOWNX'], 'down_lot', 1),
            item(2, ['OLDDN'], 'down_lot', 8),                       # older than the 6 h gate
            item(3, ['UPX'], 'up_lot', 0.5),
            item(4, ['CHK'], 'up_lot', 1),                           # checked: dumped
            item(5, ['MENT', 'REAL'], 'down_lot', 1, subjects=['REAL'], title='REAL cuts its guidance'),  # MENT: mentioned
            item(6, ['NOSUB'], 'dumped', 2, subjects=None),          # no subjects field: every symbol counts
            item(7, ['MIXED'], 'up_lot', 2),
            item(8, ['MIXED'], 'down_lot', 1),
            item(9, ['LITTLE'], 'down_little', 1),                   # not a gate rating
            item(10, ['EXPL'], 'explode', 5.5, title='EXPL gets FDA approval é'),
        ]
        # a roundup (2026-11-11): the plunge is RNDA's, so it is not RNDB's (the store's symbol_ratings); the hot
        # list's checked rating of the RNDC entry is RNDC's only
        rnd = item(11, ['RNDA', 'RNDB', 'RNDC'], 'down_lot', 1, title='RNDA plunges 60% after its trial; RNDB and RNDC hold')
        rnd['rating_rule'], rnd['rating_conf'] = 'plunge', 0.6
        self.items.append(rnd)
        base = self.data / 'news' if self.LAYOUT == 'old' else self.data / 'db' / 'news'
        for tree in ('store', 'by_symbol'):
            (base / tree).mkdir(parents=True, exist_ok=True)
        Store(str(self.data / 'news'), clock=lambda: NOW).add(self.items)
        hot = self.data / 'news' / 'hot'
        hot.mkdir(parents=True, exist_ok=True)
        chk = self.items[3]
        req_pub = NOW - datetime.timedelta(days=2)
        fresh = NOW - datetime.timedelta(minutes=30)
        self.later = NOW + datetime.timedelta(minutes=10)       # REQF: requeued, fresh only from a later open
        entries = [{'key': f"{chk['id']}:CHK", 'id': chk['id'], 'symbol': 'CHK', 'rating': 'up_lot',
                    'rating_after': 'dumped', 'title': chk['title'], 'published': chk['time'], 'seen': chk['time']},
                   {'key': f"{0xB001:016x}:REQ", 'id': f"{0xB001:016x}", 'symbol': 'REQ', 'rating': 'down_lot',
                    'rating_after': 'down_lot', 'title': 'Req files chapter 11', 'published': iso(req_pub),
                    'seen': iso(req_pub), 'fresh_at': iso(fresh)},
                   {'key': f"{0xB002:016x}:REQF", 'id': f"{0xB002:016x}", 'symbol': 'REQF', 'rating': 'dumped',
                    'rating_after': 'dumped', 'title': 'Reqf files chapter 7', 'published': iso(req_pub),
                    'seen': iso(req_pub), 'fresh_at': iso(self.later)}]
        entries.append({'key': f"{rnd['id']}:RNDC", 'id': rnd['id'], 'symbol': 'RNDC', 'rating': 'down_lot',
                        'rating_after': 'dumped', 'title': rnd['title'], 'published': rnd['time'], 'seen': rnd['time']})
        (hot / 'hot_list.json').write_text(json.dumps({'items': entries}))
        with open(hot / 'events.jsonl', 'w') as h:
            h.write(json.dumps({'event': 'checked', 'key': entries[0]['key'], 'symbol': 'CHK', 'rating': 'up_lot',
                                'rating_after': 'dumped', 'checked': chk['time']}) + '\n')
            h.write(json.dumps({'event': 'checked', 'key': f"{rnd['id']}:RNDC", 'symbol': 'RNDC', 'rating': 'down_lot',
                                'rating_after': 'dumped', 'checked': rnd['time']}) + '\n')
            h.write(json.dumps({'event': 'requeued', 'key': entries[1]['key'], 'symbol': 'REQ',
                                'rating': 'down_lot', 'rating_after': 'down_lot', 'published': iso(req_pub),
                                'fresh_at': iso(fresh)}) + '\n')
            h.write(json.dumps({'event': 'requeued', 'key': entries[2]['key'], 'symbol': 'REQF',
                                'rating': 'dumped', 'rating_after': 'dumped', 'published': iso(req_pub),
                                'fresh_at': iso(self.later)}) + '\n')
        r = ingest(self.data, self.BACKEND)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.table_file = self.data / 'var' / 'osa_monitor' / 'realtime' / 'news_gate.bin'
        self.assertTrue(self.table_file.exists())

    def tearDown(self):
        os.environ.pop('OSA_NEWS_GATE_TABLE', None)
        shutil.rmtree(self.tmp)

    def gate(self, table=True, forced=True, at=None, **over):
        """A JSON-only gate (table=False: no table at all) or a table gate, as of `at` (NOW). forced: the table's
        heartbeat age is not checked, so its answers can never come from the JSON fallback (every parity decision
        asserts source); else its age is taken on the fixed clock (the table's writer runs on it too)."""
        at = at or NOW
        s = dataclasses.replace(TradeSettings(), news_gate=True, news_gate_hours=6.0, **over)
        g = G.NewsGate(self.data, s, at)
        if not table:
            g._table = False
        elif forced:
            g._table = G.GateTable(self.table_file, max_age_sec=10 ** 9)
        elif g._table is None:              # (OSA_NEWS_GATE_TABLE=off leaves it False)
            g._table = G.GateTable(self.table_file, clock=at.timestamp)
        return g

    def test_same_decisions(self):
        tickers = ['DOWNX', 'OLDDN', 'UPX', 'CHK', 'MENT', 'REAL', 'NOSUB', 'MIXED', 'LITTLE', 'EXPL', 'REQ', 'REQF',
                   'NONE', 'RNDA', 'RNDB', 'RNDC']
        seen_table = set()
        for only in ([], ['pre']):
            for t in tickers:
                for side in ('long', 'short'):
                    js = self.gate(False, news_only_sessions=only)
                    tb = self.gate(True, news_only_sessions=only)
                    a, b = js.reason(t, side, 'pre'), tb.reason(t, side, 'pre')
                    self.assertEqual((js.source, tb.source), ('json', 'table'), (t, side))
                    seen_table.add(tb.source)
                    self.assertEqual(bool(a), bool(b), (t, side, only, a, b))
                    self.assertEqual(a.split(':')[0], b.split(':')[0], (t, side, only, a, b))
                    if a.startswith('news gate'):           # the same item: rating, time and title
                        self.assertEqual(a.split(':', 1)[1][:30], b.split(':', 1)[1][:30], (t, a, b))
        self.assertEqual(seen_table, {'table'})
        expect = {'DOWNX': True, 'OLDDN': False, 'CHK': True, 'MENT': False, 'REAL': True, 'NOSUB': True,
                  'MIXED': True, 'LITTLE': False, 'REQ': True, 'REQF': False, 'NONE': False, 'UPX': False,
                  'RNDA': True, 'RNDB': False, 'RNDC': True}
        g = self.gate(True)
        self.assertEqual({t: bool(g.reason(t, 'long', None)) for t in expect}, expect)
        self.assertTrue(g.reason('UPX', 'short', None))
        self.assertIn('EXPL gets FDA approval é', g.reason('EXPL', 'short', None))

    def test_per_symbol_rating(self):
        """The news gate rates the ticker being traded (2026-11-11): a roundup's plunge of one company does not
        refuse a long of another; the hot list's checked rating counts for its own entry's symbol only."""
        by = news_tree(self.data / 'news', 'by_symbol')
        doc = json.loads((by / 'RNDB.json').read_text())
        self.assertEqual(doc['items'][0]['symbol_ratings'], {'RNDB': 'down_little', 'RNDC': 'down_little'})
        for table in (False, True):
            g = self.gate(table)
            self.assertIn('down_lot news', g.reason('RNDA', 'long', None))
            self.assertEqual(g.reason('RNDB', 'long', None), '')
            self.assertIn('dumped news', g.reason('RNDC', 'long', None))
            self.assertEqual(g.source, 'table' if table else 'json')

    def test_items_stored_before_subjects(self):
        """Old day-file lines without a subjects key: the table must see them exactly as the JSON gate does, through
        each ticker's by_symbol entry (subjects listing it / an empty list / no subjects key / no entry at all)."""
        day = NOW.strftime('%Y-%m-%d')
        store = news_tree(self.data / 'news', 'store')
        items = [item(20, ['OLDA', 'OLDB'], 'down_lot', 1, title='OLDB plunges after a fraud probe'),
                 item(21, ['OLDC'], 'dumped', 1, title='A market story'),
                 item(22, ['OLDD'], 'down_lot', 1, title='OLDD cuts guidance'),
                 item(23, ['OLDE'], 'down_lot', 1, title='OLDE misses badly')]
        Store(str(self.data / 'news'), clock=lambda: NOW).add(items)
        # the day file as an old store wrote it: no subjects key (by_symbol has them from the rebuild)
        files = list(store.glob('*/news.jsonl'))
        for f in files:
            lines = []
            for line in f.read_text().splitlines():
                j = json.loads(line)
                if j['id'] in {x['id'] for x in items}:
                    j.pop('subjects', None)
                lines.append(json.dumps(j))
            f.write_text('\n'.join(lines) + '\n')
        bys = news_tree(self.data / 'news', 'by_symbol')
        d = json.loads((bys / 'OLDD.json').read_text())          # an old by_symbol entry: no subjects key
        for e in d['items']:
            e.pop('subjects', None)
        (bys / 'OLDD.json').write_text(json.dumps(d))
        d = json.loads((bys / 'OLDE.json').read_text())          # the item is not in OLDE's file at all
        d['items'] = [e for e in d['items'] if e['id'] != items[3]['id']]
        (bys / 'OLDE.json').write_text(json.dumps(d))
        shutil.rmtree(self.data / 'var')                          # the table built from these day files
        r = ingest(self.data, self.BACKEND)
        self.assertEqual(r.returncode, 0, r.stderr)
        expect = {'OLDA': False, 'OLDB': True, 'OLDC': False, 'OLDD': True, 'OLDE': False}
        for t, refused in expect.items():
            js, tb = self.gate(False), self.gate(True)
            a, b = js.reason(t, 'long', None), tb.reason(t, 'long', None)
            self.assertEqual((js.source, tb.source), ('json', 'table'))
            self.assertEqual((bool(a), bool(b)), (refused, refused), (t, a, b))

    def test_fallbacks(self):
        g = self.gate(True, forced=False)
        g.reason('DOWNX', 'long', None)
        self.assertEqual(g.source, 'table')
        with open(self.table_file, 'r+b') as h:              # stale: osa_ingest stopped 20 s ago
            m = mmap.mmap(h.fileno(), 0)
            beat = struct.unpack_from('<q', m, 16)[0]
            struct.pack_into('<q', m, 16, beat - 20_000_000)
            m.flush()
            g = self.gate(True, forced=False)
            self.assertTrue(g.reason('DOWNX', 'long', None))   # the JSON files: the same answer
            self.assertEqual(g.source, 'json')
            struct.pack_into('<q', m, 16, beat)
            gen = struct.unpack_from('<Q', m, 8)[0]
            struct.pack_into('<Q', m, 8, gen | 1)             # being rebuilt (odd for longer than the retries)
            g = self.gate(True, forced=False)
            self.assertTrue(g.reason('DOWNX', 'long', None))
            self.assertEqual(g.source, 'json')
            struct.pack_into('<I', m, 0, 0)                   # not a table at all
            g = self.gate(True, forced=False)
            self.assertFalse(g.reason('NONE', 'long', None))
            self.assertEqual(g.source, 'json')
            m.close()
        self.table_file.unlink()
        g = self.gate(True, forced=False)
        self.assertTrue(g.reason('DOWNX', 'long', None))
        self.assertEqual(g.source, 'json')
        g = self.gate(False)
        g.reason('DOWNX', 'long', None)
        self.assertEqual(g.source, 'json')
        os.environ['OSA_NEWS_GATE_TABLE'] = 'off'                 # the switch is read when a gate is made
        g = self.gate(True, forced=False)
        os.environ['OSA_NEWS_GATE_TABLE'] = 'on'
        g.reason('DOWNX', 'long', None)
        self.assertEqual(g.source, 'json')
        os.environ.pop('OSA_NEWS_GATE_TABLE', None)

    def test_requeued_counts_from_its_fresh_at(self):
        """A requeued item is not fresh before its fresh_at (the 4:00:00 open): neither gate blocks on it early, and
        the table writes it when the time comes (osa_ingest --follow)."""
        later = NOW + datetime.timedelta(minutes=10)
        js, tb = self.gate(False), self.gate(True)
        self.assertEqual((js.reason('REQF', 'long', 'pre'), tb.reason('REQF', 'long', 'pre')), ('', ''))
        self.assertEqual(tb.source, 'table')
        at = later + datetime.timedelta(minutes=1)              # the JSON gate made after it
        s = dataclasses.replace(TradeSettings(), news_gate=True, news_gate_hours=6.0)
        os.environ['OSA_NEWS_GATE_TABLE'] = 'off'
        self.assertIn('dumped', G.NewsGate(self.data, s, at).reason('REQF', 'long', 'pre'))
        # the table: a follower (the service: the wall clock) with an entry fresh 3 s from now writes it when due
        wall = datetime.datetime.now(UTC).replace(microsecond=0)
        soon = wall + datetime.timedelta(seconds=3)
        published = wall - datetime.timedelta(days=2)
        with open(self.data / 'news' / 'hot' / 'events.jsonl', 'a') as h:
            h.write(json.dumps({'event': 'requeued', 'key': f"{0xB003:016x}:SOON", 'symbol': 'SOON',
                                'rating': 'dumped', 'rating_after': 'dumped',
                                'published': iso(published), 'fresh_at': iso(soon)}) + '\n')
        p = subprocess.Popen([str(BIN), '--follow', '--backend', self.BACKEND, '--data', str(self.data),
                              '--var', str(self.data / 'var')], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            import time
            time.sleep(1.5)
            gt = G.GateTable(self.table_file)
            down = (gt.lookup('SOON') or (None, None))[1]
            self.assertEqual(down['time'], iso(published))                         # not fresh before its fresh_at:
            time.sleep(4)                                                          # its publication time (stale)
            gt = G.GateTable(self.table_file)
            down = (gt.lookup('SOON') or (None, None))[1]
            self.assertEqual(down['time'], iso(soon))                              # fresh once it is due
        finally:
            p.terminate()
            p.wait(10)

    def test_table_built_after_11_et(self):
        """The table built after 11:00 ET (osa_ingest's clock past REQF's 10:59 ET fresh_at) and a gate as of 10:49 ET
        (a long suite run, a replay): the table is ahead of the gate, so the JSON files answer, as of 10:49."""
        shutil.rmtree(self.data / 'var')
        r = ingest(self.data, self.BACKEND, NOW + datetime.timedelta(minutes=12))       # 11:01 ET
        self.assertEqual(r.returncode, 0, r.stderr)
        tb = self.gate(True)
        self.assertEqual(tb.reason('REQF', 'long', 'pre'), '')                      # not fresh yet at 10:49
        self.assertEqual(tb.source, 'json')
        self.assertTrue(tb.reason('DOWNX', 'long', None))
        tb = self.gate(True, at=NOW + datetime.timedelta(minutes=12))               # the table's own moment
        self.assertIn('dumped', tb.reason('REQF', 'long', 'pre'))
        self.assertEqual(tb.source, 'table')

    def test_fresh_at_edge(self):
        """Just before and just after REQF's fresh_at (10:59:00 ET): the table built at that moment and the JSON gate
        agree on both sides of the edge, and a gate later than the table's heartbeat does not use the table."""
        for sec, refused in ((-1, False), (0, True), (1, True)):
            at = self.later + datetime.timedelta(seconds=sec)
            shutil.rmtree(self.data / 'var')
            r = ingest(self.data, self.BACKEND, at)
            self.assertEqual(r.returncode, 0, r.stderr)
            js, tb = self.gate(False, at=at), self.gate(True, forced=False, at=at)
            a, b = js.reason('REQF', 'long', 'pre'), tb.reason('REQF', 'long', 'pre')
            self.assertEqual(tb.source, 'table', sec)
            self.assertEqual((bool(a), bool(b)), (refused, refused), (sec, a, b))
        shutil.rmtree(self.data / 'var')                       # the table as of 1 s before; a gate 1 min after it
        self.assertEqual(ingest(self.data, self.BACKEND, self.later - datetime.timedelta(seconds=1)).returncode, 0)
        g = self.gate(True, at=self.later + datetime.timedelta(minutes=1))
        g._table = G.GateTable(self.table_file, max_age_sec=30, clock=self.later.timestamp)   # its writer is alive
        self.assertIn('dumped', g.reason('REQF', 'long', 'pre'))
        self.assertEqual(g.source, 'json')

    def test_gate_hours_edge(self):
        """news_gate_hours (6 h) edge: DOWNX's story (1 h before NOW) counts at exactly 6 h old, not 1 s later, in
        the table (built at each moment) and in the JSON files alike."""
        pub = NOW - datetime.timedelta(hours=1)
        for sec, refused in ((-1, True), (0, True), (1, False)):
            at = pub + datetime.timedelta(hours=6, seconds=sec)
            shutil.rmtree(self.data / 'var')
            r = ingest(self.data, self.BACKEND, at)
            self.assertEqual(r.returncode, 0, r.stderr)
            js, tb = self.gate(False, at=at), self.gate(True, forced=False, at=at)
            a, b = js.reason('DOWNX', 'long', None), tb.reason('DOWNX', 'long', None)
            self.assertEqual(tb.source, 'table', sec)
            self.assertEqual((bool(a), bool(b)), (refused, refused), (sec, a, b))

    def test_speed(self):
        import time
        g = self.gate(True)
        g.reason('MIXED', 'long', None)
        self.assertEqual(g.source, 'table')
        t = time.perf_counter()
        for _ in range(1000):
            g._newest('MIXED')
        per = (time.perf_counter() - t) / 1000 * 1e6
        self.assertLess(per, 500)                             # µs a lookup (about 20 µs measured)
        print(f"\n  gate table lookup: {per:.1f} µs", end='')


class GateTableParityTestSqlite(GateTableParityTest):
    """The gate table filled from the SQLite backend: the same decisions."""
    BACKEND = 'sqlite'


@unittest.skipUnless(BIN.exists(), 'cpp/bin/osa_ingest not built')
class GateTableParityTestDbLayout(GateTableParityTest):
    """The same with the news database in db/news (after the 2026-11-02n migration)."""
    LAYOUT = 'db'


if __name__ == '__main__':
    unittest.main()
