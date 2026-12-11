#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""test_osa_repl_hub.py - ONE DataReel 7.5 gxObjRepl node per host carries every database in one stream
(osa_repl_hub, osa_spool.h; the owner 11/19/2026: port 2073 only, only objects over the wire, indexes built on the other
side).

  python3 cpp/osa_oodb/test_osa_repl_hub.py     (cpp/bin built from this tree)

Per database: its writer appends each commit's objects to its OUT spool; the primary hub puts them in the one node
and sends; the copy hub (one listener) writes each changed object to that database's IN spool; the database's apply
(--repl-apply-spool) builds its stores and indexes. Checks the copy equal to the primary for realtime (with a
--follow writer and a --rebuild), news (new objects + rewrites), and both at once through the same node and port.
Certificates from DataReel's objrepl_certs.sh. Port $OSA_HUB_TEST_PORT (default 27450).
"""
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
CPP = HERE.parents[0]
sys.path.insert(0, str(CPP / 'osa_ingest'))
sys.path.insert(0, str(CPP / 'osa_news_db'))
import test_osa_ingest as RI              # noqa: E402
sys.path.insert(0, str(HERE))
from repl_hub_testlib import Hub, wait_ok   # noqa: E402
import test_osa_news_db as NI             # noqa: E402

BIN = CPP / 'bin'
CERTS = CPP / '3plibs' / 'datareel' / 'utils' / 'objrepl' / 'objrepl_certs.sh'
PORT = int(os.environ.get('OSA_HUB_TEST_PORT', '27450'))


class HubRealtime(RI.IngestTest):
    def test_hub_realtime(self):
        hub = Hub(self, self.tmp, self.data, ['realtime'], PORT)
        try:
            hub.start()
            into = Path(self.tmp) / 'rt_copy'
            hub.apply('osa_ingest', 'realtime', into, '--apply-secs', '1')
            self.write([RI.item(k, [f"T{k % 5}", 'M']) for k in range(40)])
            self.assertEqual(self.run_bin('--once').returncode, 0)
            def check(want):
                r = subprocess.run([str(BIN / 'osa_ingest'), '--repl-check', RI.DAY, '--into', str(into), '--data',
                                    self.data, '--var', self.var], capture_output=True, text=True)
                j = json.loads(r.stdout) if r.stdout.startswith('{') else {}
                return r.returncode == 0 and j.get('primary') == want, r.stdout + r.stderr
            wait_ok(lambda: check(40))
            ok, why = check(40)
            if not ok:
                self.fail(why + hub.stop())
            w = subprocess.Popen(self.argv('--follow'), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            self.procs.append(w)
            time.sleep(1.5)
            self.write([RI.item(100 + k, ['F']) for k in range(20)])
            wait_ok(lambda: check(60))
            ok, why = check(60)
            if not ok:
                self.fail(why + hub.stop())
            self._stop(w)
            with open(self.store) as h:                      # a rebuild renumbers the day
                lines = h.readlines()
            with open(self.store, 'w') as h:
                h.writelines(lines[1:])
            self.assertEqual(self.run_bin('--rebuild', RI.DAY).returncode, 0)
            wait_ok(lambda: check(59))
            ok, why = check(59)
            if not ok:
                self.fail(why + hub.stop())
        finally:
            hub.stop()


class HubNews(NI.NewsDbTest):
    def test_hub_news(self):
        hub = Hub(self, self.tmp, self.data, ['news'], PORT + 1)
        try:
            hub.start()
            into = self.tmp / 'news_copy'
            hub.apply('osa_news_db', 'news', into, '--apply-secs', '1', *self.opts())
            self.fixture()
            self.run_bin('--once')
            def check():
                r = self.run_bin('--repl-check', NI.DAY, '--into', str(into), check=False)
                return r.returncode == 0, r.stdout + r.stderr
            wait_ok(check)
            ok, why = check()
            if not ok:
                self.fail(why + hub.stop())
            self.write([NI.item(4, ['ACMR'], hh=10), NI.item(5, ['ZTPH'], rating='explode', hh=11)])
            self.run_bin('--once')
            wait_ok(check)
            ok, why = check()
            if not ok:
                self.fail(why + hub.stop())
        finally:
            hub.stop()


sys.path.insert(0, str(HERE))
import test_osa_dayrepl as DR             # noqa: E402
import test_osa_pattern_repl as PR        # noqa: E402


class HubDays(DR.DayReplTest):
    """learning and forecast in the SAME node and stream (two databases at once)."""
    def test_hub_two_databases_one_node(self):
        hub = Hub(self, self.tmp, self.tmp / 'data', ['learning', 'forecast'], PORT + 2)
        try:
            hub.start()
            days = {}
            for name in ('learning', 'forecast'):
                ds = DR.source_days(DR.SRC / DR.DBS[name][1])
                self.assertGreaterEqual(len(ds), 2, name)
                for d in ds:
                    self.copy_day(name, d)
                days[name] = [d.replace('/', '-') for d in ds]
                hub.apply(DR.DBS[name][0], name, self.tmp / f'{name}_copy', '--apply-secs', '1', *self.opts(name))
            for name in ('learning', 'forecast'):
                r = self.run_bin(name, '--repl-send')
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn(f"{len(days[name])} day(s) sent", r.stdout)
            for name in ('learning', 'forecast'):
                for d in days[name]:
                    def check():
                        r = self.run_bin(name, '--repl-check', d, '--into', str(self.tmp / f'{name}_copy'))
                        return r.returncode == 0, r.stdout + r.stderr
                    wait_ok(check, 120)
                    ok, why = check()
                    if not ok:
                        self.fail(f"{name} {d}: {why}" + hub.stop())
        finally:
            hub.stop()


class HubPatterns(PR.PatternReplTest):
    def test_hub_patterns(self):
        hub = Hub(self, self.tmp, self.data, ['patterns'], PORT + 3)
        try:
            hub.start()
            into = self.tmp / 'pat_copy'
            a = subprocess.Popen([str(BIN / 'osa_pattern_ingest'), '--repl-apply-spool', str(self.tmp / 'in' / 'patterns'),
                                  '--into', str(into), '--apply-secs', '1'], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.PIPE, text=True, env=self.env)
            hub.procs.append(a)
            self.assertEqual(self.run_bin('--once').returncode, 0)
            def check():
                r = self.run_bin('--repl-check', '--into', str(into))
                return r.returncode == 0, r.stdout + r.stderr
            wait_ok(check, 120)
            ok, why = check()
            if not ok:
                self.fail(why + hub.stop())
            self.day(1, PR.datetime.date(2026, 10, 21))
            self.assertEqual(self.run_bin('--once').returncode, 0)
            wait_ok(check, 120)
            ok, why = check()
            if not ok:
                self.fail(why + hub.stop())
        finally:
            hub.stop()

    def test_hub_patterns_no_index(self):
        # 12/04/2026: a primary that ran with the node indexes (the patterns .vix) starts again with --no-index: the
        # index files go, the stream goes on, and the copy's apply stays equal to the primary
        hub = Hub(self, self.tmp, self.data, ['patterns'], PORT + 4)
        root = self.data / 'db' / 'objrepl' / 'hub'
        try:
            hub.start()
            into = self.tmp / 'pat_copy'
            a = subprocess.Popen([str(BIN / 'osa_pattern_ingest'), '--repl-apply-spool', str(self.tmp / 'in' / 'patterns'),
                                  '--into', str(into), '--apply-secs', '1'], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.PIPE, text=True, env=self.env)
            hub.procs.append(a)
            self.assertEqual(self.run_bin('--once').returncode, 0)
            def check():
                r = self.run_bin('--repl-check', '--into', str(into))
                return r.returncode == 0, r.stdout + r.stderr
            wait_ok(check, 120)
            ok, why = check()
            if not ok:
                self.fail(why + hub.stop())
            self.assertTrue(list(root.glob('*.vix')), 'the indexed primary keeps a .vix')
            hub.stop()
            hub.procs = []
            hub.no_index = True
            hub.start()
            a = subprocess.Popen([str(BIN / 'osa_pattern_ingest'), '--repl-apply-spool', str(self.tmp / 'in' / 'patterns'),
                                  '--into', str(into), '--apply-secs', '1'], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.PIPE, text=True, env=self.env)
            hub.procs.append(a)
            self.day(1, PR.datetime.date(2026, 10, 21))
            self.assertEqual(self.run_bin('--once').returncode, 0)
            wait_ok(check, 120)
            ok, why = check()
            if not ok:
                self.fail(why + hub.stop())
            left = [f.name for f in root.iterdir() if f.name.endswith(('.vix', '.ix.btx', '.vix.def', '.ix.btx.def'))]
            self.assertEqual(left, [], 'the --no-index primary dropped its node indexes')
        finally:
            hub.stop()


def load_tests(loader, tests, pattern):
    s = unittest.TestSuite()
    s.addTest(HubRealtime('test_hub_realtime'))
    s.addTest(HubNews('test_hub_news'))
    s.addTest(HubDays('test_hub_two_databases_one_node'))
    s.addTest(HubPatterns('test_hub_patterns'))
    s.addTest(HubPatterns('test_hub_patterns_no_index'))
    return s


if __name__ == '__main__':
    unittest.main()
