#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news story vectors (step 4; the owner 11/15: "Send vectors inside objects"): every MarketStory / WorldEvent root keeps
its frozen-spec v1 vector as a DataReel 7.4 vector member in its own record (body version 2), and the day's
market.vix / world.vix are built from those members in the same commit; --check counts them; a rolled back pass
leaves the indexes as at the last commit (DayStore::rollback -> gxVectorIndex::Reload); --similar returns the
nearest past stories, closest first, never the story itself or a later one. The member goes through the text export
and an --import (the imported day's indexes are rebuilt from the records), and --rebuild-vectors from the records
gives the writer's index (the same logical digest). The vectors equal the Python spec's for the same inputs.
Synthetic data only (the fixtures of test_osa_news_db.py).

  python3 cpp/osa_news_db/test_osa_news_vectors.py          (cpp/bin built from this tree: osa_news_db, osa_market)
"""

import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_osa_news_db as M            # noqa: E402
import news_vectors_ref as V            # noqa: E402  (the dev Python spec, kept here as the reference twin)

DAY = M.DAY


class NewsVectors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = [str(p) for p in (M.BIN, M.MARKET) if not p.exists()]
        if missing:
            raise AssertionError('not built: ' + ', '.join(missing) + ' (cmake --build <build> --target osa_news_db osa_market)')

    def setUp(self):
        self.h = M.NewsDbTest('test_rerun_adds_nothing')
        self.h.setUp()

    def tearDown(self):
        self.h.tearDown()

    def day_dir(self):
        return self.h.tmp / 'oodb' / DAY[:4] / DAY[5:7] / DAY[8:]

    def vectors_line(self):
        out = self.h.run_bin('--check', DAY).stdout
        return [l for l in out.splitlines() if ' vectors: ' in l][0]

    def stories(self):
        return [x for x in self.h.lines('MarketStory')]

    def test_every_root_gets_its_vector_in_the_same_commit(self):
        self.h.branch_fixture()
        self.h.run_bin('--once')
        self.assertTrue((self.day_dir() / 'market.vix').exists() and (self.day_dir() / 'world.vix').exists())
        line = self.vectors_line()
        n_st, n_ev = len(self.stories()), len(self.h.lines('WorldEvent'))
        self.assertIn(f'OK vectors: market {n_st} of {n_st} stories ({n_st} in market.vix), world {n_ev} of {n_ev} events '
                      f'({n_ev} in world.vix)', line)
        before = self.h.dump()
        self.h.run_bin('--once')                                  # nothing new: no vector twice
        self.assertEqual(self.h.dump(), before)
        self.assertIn(f'market {n_st} of {n_st} stories ({n_st} in', self.vectors_line())

    def test_similar_closest_first_never_itself_nor_later(self):
        self.h.branch_fixture()
        self.h.run_bin('--once')
        import re
        ids = {re.search(r'title="([^"]*)"', x[2]).group(1): re.search(r'event_id="([^"]*)"', x[2]).group(1)
               for x in self.stories()}
        cfo = ids['Acmerobo names new chief financial officer']             # 13:00
        hits = [json.loads(l) for l in self.h.run_bin('--similar', cfo, '--k', '5').stdout.splitlines()]
        self.assertTrue(hits)
        self.assertNotIn(cfo, [h['event_id'] for h in hits])
        self.assertEqual([h['distance'] for h in hits], sorted(h['distance'] for h in hits))
        titles = [h['title'] for h in hits]
        self.assertIn('Acmerobo phase 3 trial meets primary endpoint', titles)   # 07:10: before it
        trial = ids['Acmerobo phase 3 trial meets primary endpoint']
        later = [json.loads(l)['title'] for l in self.h.run_bin('--similar', trial).stdout.splitlines()]
        self.assertNotIn('Acmerobo names new chief financial officer', later)    # 13:00: after it, never
        self.assertTrue(all(h['kind'] == 'MarketStory' for h in hits))
        world = [json.loads(l) for l in self.h.run_bin('--similar', self.h.lines('WorldEvent')[0][2].split('"')[1]).stdout.splitlines()]
        self.assertTrue(all(h['kind'] == 'WorldEvent' for h in world))

    def test_rolled_back_pass_leaves_the_index_as_committed(self):
        """A pass that fails half way (after its stories and vectors went into the batch) is rolled back; the .vix
        files and the indexes in memory go back with it (Reload); the next pass redoes it: one vector per root."""
        self.h.branch_fixture()
        flag = self.h.tmp / 'throw_once'
        flag.write_text('x')
        p = subprocess.Popen([str(M.BIN), '--follow', *self.h.opts()], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             text=True, env=dict(os.environ, OSA_NEWS_DB_TEST_THROW_ONCE=str(flag)))
        self.h.procs.append(p)
        for _ in range(100):
            if not flag.exists() and (self.h.tmp / 'oodb' / 'sources.json').exists():
                break
            time.sleep(0.1)
        time.sleep(3)
        p.send_signal(signal.SIGTERM)
        err = p.communicate(timeout=30)[1]
        self.assertIn('rolled back; the next pass runs', err)
        n_st = len(self.stories())
        self.assertIn(f'OK vectors: market {n_st} of {n_st} stories ({n_st} in market.vix)', self.vectors_line())

    def test_the_writer_builds_the_python_spec_vector(self):
        """No bars here: the market features are missing-flagged; the stored vector equals vectors.market_vector of
        the story's first item (its title, rating, kind, tags, sources, session, minutes)."""
        self.h.write([dict(M.item(42, ['ZTPH'], rating='explode', subjects=['ZTPH'], hh=9, mm=0),
                           title='Zetapharm wins FDA approval for its lead drug', kind='press_release',
                           tags=['Regulatory'])])
        self.h.run_bin('--once')
        st = [x for x in self.stories() if 'ZTPH' in x[2]][0]
        eid = st[2].split('"')[1]
        r = subprocess.run([str(M.BIN), '--vector', eid, *self.h.opts()], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)['vector']
        want = V.market_vector({'title': 'Zetapharm wins FDA approval for its lead drug', 'rating': 'explode',
                                'kind': 'press_release', 'tags': ['Regulatory'], 'sources': 2, 'session': 'pre',
                                'et_minutes': 540})
        self.assertEqual(len(got), V.MARKET_DIM)
        bits = lambda v: [struct.pack('<f', x) for x in v]
        self.assertEqual(bits(got), bits(want))


    def other_root(self, name):
        root = self.h.tmp / name
        return root, ['--data', str(self.h.data), '--db', str(self.h.data / 'db'), '--var', str(self.h.tmp / 'var'),
                      '--out', str(root), '--root', str(self.h.tmp / 'var' / 'osa_monitor' / 'realtime')]

    def run_opts(self, opts, *args, env=None, check=True):
        r = subprocess.run([str(M.BIN), *args, *opts], capture_output=True, text=True, timeout=120,
                           env=dict(os.environ, OSA_NEWS_DB_TEST_EXPORTS=str(self.h.tmp / 'export'), **(env or {})))
        if check:
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return r

    def test_the_vector_lives_in_the_record_and_goes_through_export_and_import(self):
        """The root's record holds the vector member ("GXVM" ...); the text export carries it; an --import into an
        empty folder restores it and rebuilds the day's indexes from the records: the same vectors, --check OK."""
        self.h.branch_fixture()
        self.h.run_bin('--once')
        st = self.stories()
        self.assertTrue(all(' vector="4758564d' in x[2] for x in st), st[0][2][:300])   # "GXVM", the member head
        ev = self.h.lines('WorldEvent')
        self.assertTrue(all(' vector="4758564d' in x[2] for x in ev))
        out = self.h.tmp / 'export' / 'day.txt'
        self.h.run_bin('--export', DAY, '--to', str(out))
        root, opts = self.other_root('imported')
        into = root / DAY[:4] / DAY[5:7] / DAY[8:]
        r = self.run_opts(opts, '--import', DAY, '--from', str(out) + '.gz', '--into', str(into))
        self.assertIn(f'vectors rebuilt from the records (market {len(st)}, world {len(ev)})', r.stdout)
        for x in st[:3] + ev[:2]:
            eid = x[2].split('"')[1]
            a = json.loads(self.h.run_bin('--vector', eid).stdout)
            b = json.loads(self.run_opts(opts, '--vector', eid).stdout)
            self.assertEqual((a['vector'], a['tags'], a['spec']), (b['vector'], b['tags'], b['spec']))
        line = [l for l in self.run_opts(opts, '--check', DAY).stdout.splitlines() if ' vectors: ' in l][0]
        self.assertIn(f'OK vectors: market {len(st)} of {len(st)} stories', line)

    def test_rebuild_from_the_records_equals_the_writers_index(self):
        """--rebuild-vectors (gxvRebuildFromMembers: every record in address order) gives the writer's index: the same
        logical digest and nodes, from the old index's header and from none (the .vix files removed)."""
        self.h.branch_fixture()
        self.h.run_bin('--once')
        want = json.loads(self.h.run_bin('--vectors-digest', DAY).stdout)
        self.assertGreater(want['market']['nodes'], 0)
        for name, drop in (('copy_keep', False), ('copy_drop', True)):
            root, opts = self.other_root(name)
            dst = root / DAY[:4] / DAY[5:7] / DAY[8:]
            shutil.copytree(self.day_dir(), dst)
            if drop:
                for f in dst.glob('*.vix'):
                    f.unlink()
            r = self.run_opts(opts, '--rebuild-vectors', DAY)
            self.assertIn(f"market.vix {want['market']['live']} stories, world.vix {want['world']['live']} events", r.stdout)
            got = json.loads(self.run_opts(opts, '--vectors-digest', DAY).stdout)
            self.assertEqual((got['market'], got['world']), (want['market'], want['world']), name)


if __name__ == '__main__':
    unittest.main()
