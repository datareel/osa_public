#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""test_osa_news_repl.py - the news object databases (osa_news_db, osa_news_learn_db) on the one gxObjRepl node of a
host (osa_repl_hub, osa_objrepl.h, osa_spool.h; news_repl.h's news_apply_spool on the standby).

  python3 cpp/osa_news_db/test_osa_news_repl.py      (cpp/bin built from this tree)

The writer spools only when flags/replicate lists the database and the hub is set up; through the primary and copy
hubs the standby's apply (--repl-apply-spool) rebuilds each day equal byte for byte, after new objects and after
rewrites, with the same vector indexes; a fill request is served by the running --follow writer; news_learn the same.
"""
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[0] / 'osa_oodb'))
import test_osa_news_db as M            # noqa: E402
import repl_hub_testlib as HUB         # noqa: E402

DAY = M.DAY
PORT = int(os.environ.get('OSA_NEWS_REPL_TEST_PORT', '27321'))


class NewsReplTest(M.NewsDbTest):
    def root(self):
        return self.data / 'db' / 'objrepl' / 'spool' / 'news'

    def replicate(self, conf=True):
        (self.data / 'flags').mkdir(parents=True, exist_ok=True)
        (self.data / 'flags' / 'replicate').write_text('# test\ndb/news\n')
        if conf:
            self.hub = HUB.Hub(self, self.tmp, self.data, ['news'], PORT)

    def start_copy(self):
        self.hub.start()
        return self.hub.apply('osa_news_db', 'news', self.tmp / 'copyout', '--apply-secs', '1', *self.opts())

    def tearDown(self):
        if getattr(self, 'hub', None):
            self.hub.stop()
        super().tearDown()

    def wait_equal(self, secs=60):
        last = None
        for _ in range(secs * 5):
            r = self.run_bin('--repl-check', DAY, '--into', str(self.tmp / 'copyout'), check=False)
            last = r.stdout + r.stderr
            if r.returncode == 0:
                return json.loads(r.stdout)
            time.sleep(0.2)
        self.fail('the copy never matched: ' + last + self.hub.stop())

    def vectors_digest(self, out):
        r = subprocess.run([str(M.BIN), '--vectors-digest', DAY, *self.opts(), '--out', str(out)], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_repl_no_spool_unless_listed(self):
        self.fixture()
        self.run_bin('--once')
        self.assertFalse(self.root().exists(), 'a database not in flags/replicate never spools')

    def test_repl_no_spool_without_the_hub(self):
        self.replicate(conf=False)
        self.fixture()
        r = self.run_bin('--once')                 # the writer goes on; nothing spools until the hub is set up
        self.assertEqual(self.stats()['NewsItem'], 3)
        self.assertFalse(self.root().exists(), r.stderr)

    def test_repl_copy_rebuilds_the_day(self):
        self.replicate()
        self.start_copy()
        self.fixture()
        self.run_bin('--once')
        j = self.wait_equal()
        self.assertTrue(j['equal'] and j['primary'] > 10, j)
        # more items (new objects) and the same stories again (rewrites in place): still equal
        self.write([M.item(4, ['ACMR'], hh=10), M.item(5, ['ZTPH'], rating='explode', hh=11)])
        self.run_bin('--once')
        j2 = self.wait_equal()
        self.assertGreater(j2['primary'], j['primary'])
        # the vector indexes are each node's own (node ids are file addresses, which differ with the append order),
        # so they are compared by what they answer: the same stories, the same nearest stories for each
        dv_p, dv_c = self.vectors_digest(self.tmp / 'oodb'), self.vectors_digest(self.tmp / 'copyout')
        self.assertEqual((dv_p['market']['live'], dv_p['world']['live']), (dv_c['market']['live'], dv_c['world']['live']))
        stories = [x[2].split('event_id="')[1].split('"')[0] for x in self.lines('MarketStory')]
        self.assertTrue(stories)
        for ev in stories:
            sp = self.run_bin('--similar', ev, '--k', '5', check=False)
            sc = subprocess.run([str(M.BIN), '--similar', ev, '--k', '5', *self.opts(), '--out', str(self.tmp / 'copyout')],
                                capture_output=True, text=True, timeout=60)
            self.assertEqual(sp.returncode, sc.returncode, sp.stderr + sc.stderr)
            self.assertEqual(sp.stdout, sc.stdout, 'the copy answers the same nearest stories for ' + ev)

    def test_repl_item_that_outgrew_its_space(self):
        """11/23/2026: an item whose store line kept naming symbols past its body space (its body moved to an overflow
        block, news_store.h): the rewrite is sent, and the copy rebuilds the day equal, with the last line's lists."""
        self.replicate()
        self.start_copy()
        syms = ['ACMR'] + [f"Z{n:03d}X" for n in range(1, 200)]
        self.write([M.item(1, syms[:1]), M.item(2, ['QSRN'])])
        self.run_bin('--once')
        j = self.wait_equal()
        self.write([M.item(1, syms[:k]) for k in range(20, 201, 30)] + [dict(M.item(1, syms), subjects=['Z003X'])])
        r = self.run_bin('--once')
        self.assertIn('items moved to an overflow block: ', r.stdout)
        j2 = self.wait_equal()
        self.assertGreater(j2['primary'], j['primary'])
        copy = subprocess.run([str(M.BIN), '--dump', DAY, *self.opts(), '--out', str(self.tmp / 'copyout')],
                              capture_output=True, text=True, timeout=60).stdout
        it = [l for l in copy.splitlines() if l.startswith('NewsItem\t') and f'id="{1:016x}"' in l][0]
        self.assertIn(' symbols=' + json.dumps(syms, separators=(',', ':')) + ' ', it)
        self.assertIn(' subjects=["Z003X"] ', it)

    def test_repl_fill_request_served_by_the_follower(self):
        """The running --follow writer holds the spool: ROOT/fill.request makes it send a day written before."""
        self.fixture()
        self.run_bin('--once')                     # before the hub existed: nothing spooled
        self.replicate()
        self.start_copy()
        w = subprocess.Popen([str(M.BIN), '--follow', *self.opts()], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             text=True, env=dict(os.environ, OSA_NEWS_DB_TEST_EXPORTS=str(self.tmp / 'export')))
        self.procs.append(w)
        for _ in range(100):
            if (self.root() / 'osa_objrepl.status').exists():
                break
            time.sleep(0.1)
        (self.root() / 'fill.request').write_text(DAY + '\n')
        j = self.wait_equal()
        self.assertTrue(j['equal'] and j['primary'] > 10, j)
        for _ in range(300):                       # 11/24/2026: the start's catch-up may have sent the day first
            if (self.root() / 'fill.done').exists():
                break
            time.sleep(0.1)
        self.assertIn(DAY, (self.root() / 'fill.done').read_text())
        w.terminate(); w.wait(30)

    def _killed_then_restarted(self, env, rc):
        self.replicate()
        copy = self.start_copy()
        self.fixture()
        self.run_bin('--once')
        j = self.wait_equal()
        self.write([M.item(4, ['ACMR'], hh=10), M.item(5, ['ZTPH'], rating='explode', hh=11)])
        r = self.run_bin('--once', check=False, env=env)
        self.assertEqual(r.returncode, rc, 'killed after the day commit, before the send: ' + r.stderr)
        self.write([M.item(6, ['QSRN'], hh=12)])            # the next batch goes out past the lost one
        r = self.run_bin('--once')
        j2 = self.wait_equal()
        self.assertTrue(j2['equal'] and j2['primary'] > j['primary'], j2)
        self.assertIn('committed but never sent', r.stderr)
        return copy

    def test_repl_kill_before_the_send_leaves_no_gap(self):
        """11/24/2026 (the osa_ingest 11/23 gap): a writer SIGKILLed after its day commits and before the replication
        commit (OSA_NEWS_KILL_BEFORE_SEND) left the batch durable and never spooled: new objects the standby's day
        then waits for, rewritten ones it keeps old. The next start sends the day again whole: the copy ends equal."""
        self._killed_then_restarted({'OSA_NEWS_KILL_BEFORE_SEND': '1'}, -9)

    def test_repl_crash_after_the_journal_commit_leaves_no_gap(self):
        """The same, killed right after the journal commit (before commit.bin moved, OSA_NEWS_DB_CRASH_AFTER_JOURNAL):
        the start's replay moves commit.bin, and the day is sent again."""
        self._killed_then_restarted({'OSA_NEWS_DB_CRASH_AFTER_JOURNAL': '1'}, 9)

    def test_repl_start_sends_nothing_again_after_a_clean_exit(self):
        """A clean exit leaves every mark equal to its day (objects, seq, generation): a start sends no day again."""
        self.replicate()
        self.start_copy()
        self.fixture()
        self.run_bin('--once')
        self.wait_equal()
        r = self.run_bin('--once')
        self.assertNotIn('never sent', r.stderr)


import test_osa_news_learn_db as LM      # noqa: E402


class NewsLearnReplTest(LM.NewsLearnDbTest):
    """news_learn through the same hub code: the copy rebuilds the learn day equal to the primary's."""
    def test_repl_learn_copy_rebuilds_the_day(self):
        (self.data / 'flags').mkdir(parents=True, exist_ok=True)
        (self.data / 'flags' / 'replicate').write_text('db/news_learn\n')
        hub = HUB.Hub(self, self.tmp, self.data, ['news_learn'], PORT + 1)
        try:
            hub.start()
            hub.apply('osa_news_learn_db', 'news_learn', self.tmp / 'copyout', '--apply-secs', '1', *self.opts())
            self.fixture()
            self.run_bin('--once')
            last = ''
            for _ in range(300):
                r = self.run_bin('--repl-check', LM.DAY, '--into', str(self.tmp / 'copyout'), check=False)
                last = r.stdout + r.stderr
                if r.returncode == 0:
                    break
                time.sleep(0.2)
            j = json.loads(r.stdout)
            if not (j['equal'] and j['primary'] > 5):
                self.fail(last + hub.stop())
        finally:
            hub.stop()

    def test_repl_learn_kill_before_the_send_leaves_no_gap(self):
        """11/24/2026: news_learn killed after its day commits, before the replication commit (no mark at all yet):
        the next start sends the day (its journal held the batch), and the copy ends equal."""
        (self.data / 'flags').mkdir(parents=True, exist_ok=True)
        (self.data / 'flags' / 'replicate').write_text('db/news_learn\n')
        hub = HUB.Hub(self, self.tmp, self.data, ['news_learn'], PORT + 1)
        try:
            hub.start()
            hub.apply('osa_news_learn_db', 'news_learn', self.tmp / 'copyout', '--apply-secs', '1', *self.opts())
            self.fixture()
            env = dict(os.environ, OSA_NEWS_KILL_BEFORE_SEND='1')
            r = subprocess.run([str(LM.BIN), '--once', *self.opts()], capture_output=True, text=True, timeout=300, env=env)
            self.assertEqual(r.returncode, -9, r.stderr)
            r = self.run_bin('--once')
            last = ''
            for _ in range(300):
                c = self.run_bin('--repl-check', LM.DAY, '--into', str(self.tmp / 'copyout'), check=False)
                last = c.stdout + c.stderr
                if c.returncode == 0:
                    break
                time.sleep(0.2)
            if c.returncode != 0:
                self.fail('the copy never matched: ' + last + hub.stop())
            j = json.loads(c.stdout)
            self.assertTrue(j['equal'] and j['primary'] > 5, j)
            self.assertIn('committed but never sent', r.stderr)
        finally:
            hub.stop()


def load_tests(loader, tests, pattern):
    s = unittest.TestSuite()
    for cls in (NewsReplTest, NewsLearnReplTest):
        for n in loader.getTestCaseNames(cls):
            if n.startswith('test_repl'):
                s.addTest(cls(n))
    return s


if __name__ == '__main__':
    unittest.main()
