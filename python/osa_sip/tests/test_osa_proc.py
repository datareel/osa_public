# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_sip.osa_proc (DEV's twin of osa_prod's osa_proc / osa_proc.h): the may() rules, the request / answer files the
production SIP manager answers, the local fallback, and the CLI exit codes. A scratch data root only.
python3 -m unittest tests.test_osa_proc (from python/osa_sip)."""

import fcntl
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from osa_sip import osa_proc as op  # noqa: E402


class OsaProcTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = self.tmp.name
        os.makedirs(os.path.join(self.data, 'flags', 'writers'))

    def tearDown(self):
        self.tmp.cleanup()

    def flag(self, rel, text):
        p = os.path.join(self.data, 'flags', rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        Path(p).write_text(text)

    def test_light_job_allowed(self):
        a = op.may(self.data, 'osa_sip_journal', 'osa_public', [])
        self.assertEqual(a['answer'], 'ALLOW')
        self.assertIn('osa_sip_journal is light (not in flags/jobs)', a['reasons'])

    def test_download_writers_and_dev_databases(self):
        self.flag('jobs', '# job class folders\nosa_sip_screener download,heavy screeners\nosa_news_db dbwrite db/news\n')
        self.flag('primary_download', 'osa_prod\n')
        a = op.may(self.data, 'osa_sip_screener', 'osa_public', [], load=0)
        self.assertEqual(a['answer'], 'DENY')
        self.assertTrue(any('osa_prod runs the primary data download' in r for r in a['reasons']))
        self.flag('primary_download', 'osa_public  # dev downloads this week\n')
        self.flag('writers/screeners', 'osa_prod\n')
        a = op.may(self.data, 'osa_sip_screener', 'osa_public', [], load=0)
        self.assertEqual(a['answer'], 'DENY')
        self.assertIn('DENY: osa_public may not write screeners/ (flags/writers/screeners)', a['reasons'])
        self.flag('writers/screeners', 'osa_prod osa_public\n')
        self.assertEqual(op.may(self.data, 'osa_sip_screener', 'osa_public', [], load=0)['answer'], 'ALLOW')
        a = op.may(self.data, 'osa_news_db', 'osa_public', [])
        self.assertEqual(a['answer'], 'DENY')                        # dev reads production's databases read only
        self.flag('dev_databases', 'standalone news\n')
        self.assertEqual(op.may(self.data, 'osa_news_db', 'osa_public', [])['answer'], 'ALLOW')
        self.assertEqual(op.may(self.data, 'osa_news_db', 'osa_prod', [])['answer'], 'ALLOW')

    def test_node_role_dev_stop_and_waits(self):
        self.flag('jobs', 'osa_sip_screener heavy\nosa_patterns heavy\nosa_forecast heavy\n')
        prod = {'pid': 11, 'repo': 'osa_prod', 'name': 'osa_sip_screener', 'started': 0}
        a = op.may(self.data, 'osa_sip_screener', 'osa_public', [prod], load=0)
        self.assertEqual(a['answer'], 'WAIT')
        self.assertTrue(a['reasons'][-1].startswith('WAIT: osa_sip_screener is already running in osa_prod (pid 11'))
        busy = [{'pid': 12, 'repo': 'osa_prod', 'name': 'osa_patterns', 'started': 0},
                {'pid': 13, 'repo': 'osa_prod', 'name': 'osa_forecast', 'started': 0}]
        self.assertEqual(op.may(self.data, 'osa_sip_screener', 'osa_public', busy, load=0)['answer'], 'WAIT')
        self.assertEqual(op.may(self.data, 'osa_sip_screener', 'osa_public', [], load=13.0)['answer'], 'WAIT')
        self.assertEqual(op.may(self.data, 'osa_sip_screener', 'osa_public', [], load=3.0)['answer'], 'ALLOW')
        self.flag('node_role', 'prod dev=stop\n')
        a = op.may(self.data, 'osa_sip_journal', 'osa_public', [])
        self.assertEqual((a['answer'], op.code_of(a)), ('DENY', 3))
        self.assertEqual(op.may(self.data, 'osa_sip_journal', 'osa_prod', [])['answer'], 'ALLOW')
        self.assertEqual(op.node_role(self.data), {'role': 'prod', 'dev_stop': True, 'flag': True})

    def test_ask_without_a_manager_answers_here(self):
        a = op.ask('osa_sip_journal', data=self.data, procs=[])
        self.assertEqual(a['answer'], 'ALLOW')
        self.assertIn('not running', a['by'])
        self.assertFalse(os.path.exists(os.path.join(self.data, 'var', 'osa_proc', 'requests')))

    def test_ask_the_production_manager(self):
        lock = os.path.join(self.data, 'var', 'osa_sip_manager', 'manager.lock')
        os.makedirs(os.path.dirname(lock))
        fd = os.open(lock, os.O_RDWR | os.O_CREAT)
        os.write(fd, b'4242\n')
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            rq = os.path.join(self.data, 'var', 'osa_proc', 'requests')
            an = os.path.join(self.data, 'var', 'osa_proc', 'answers')
            seen = []

            def manager(_secs):                       # the manager's tick: one request -> its answer
                for f in (os.listdir(rq) if os.path.isdir(rq) else []):
                    if f.endswith('.json'):
                        req = json.loads(Path(rq, f).read_text())
                        seen.append(req)
                        os.makedirs(an, exist_ok=True)
                        Path(an, f).write_text(json.dumps({'answer': 'WAIT', 'job': req['job'], 'repo': req['repo'],
                                                           'reasons': ['WAIT: busy'], 'by': 'osa_sip_manager'}))
                        os.unlink(os.path.join(rq, f))
            a = op.ask('osa_sip_screener', data=self.data, wait=5, procs=[], sleep=manager)
            self.assertEqual((a['answer'], a['by']), ('WAIT', 'osa_sip_manager'))
            self.assertEqual((seen[0]['job'], seen[0]['repo']), ('osa_sip_screener', 'osa_public'))
            self.assertEqual(os.listdir(an), [])                       # the answer is consumed
            t = [0.0]

            def clock():
                t[0] += 1.0
                return t[0]
            a = op.ask('osa_sip_journal', data=self.data, wait=3, procs=[], sleep=lambda s: None, clock=clock)
            self.assertEqual(a['answer'], 'ALLOW')                     # no answer in time: the rules here
            self.assertIn('did not answer in 3 s', a['by'])
            self.assertEqual(os.listdir(rq), [])                       # the unanswered request removed
        finally:
            os.close(fd)

    def test_job_name_and_repo(self):
        self.assertEqual(op.job_name(['bash', '/h/git/osa_public/automate/osa_sip_screener.sh', '--x']),
                         'osa_sip_screener')
        self.assertEqual(op.job_name(['/h/git/osa_prod/cpp/bin/osa_sip_manager', 'run']), 'osa_sip_manager')
        self.assertEqual(op.job_name(['tee', '-a', 'x.log']), '')
        self.assertEqual(op.repo_of('/h/git/osa_prod_sip/cpp/bin/x'), 'osa_prod (build clone)')
        self.assertEqual(op.repo_of('/h/git/osa_public/automate/x.sh'), 'osa_public')

    def test_cli_codes(self):
        self.flag('node_role', 'prod dev=stop\n')
        self.assertEqual(op.main(['may', 'osa_sip_journal', '--data', self.data]), 3)
        self.assertEqual(op.main(['may', 'osa_sip_journal', '--data', self.data, '--repo', 'osa_prod']), 0)
        self.assertEqual(op.main(['may', '--data', self.data]), 64)
        self.assertEqual(op.main(['bogus']), 64)


if __name__ == '__main__':
    unittest.main()
