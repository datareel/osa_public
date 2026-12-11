# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_sip.config_sync: both directions on two local folders (one plays the peer), the newer-target guard, pairs,
node-specific exclusions, time windows, standby refusal, backups, and no contents in the output or log."""

import datetime
import io
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import config_sync as cs  # noqa: E402

MANIFEST = """
pair  .drsecrets/db.ehx .drsecrets/db.ehd
file  .config/osa/webull.env
file  osa_data/var/sw/*.public
never .drsecrets/drsecrets.conf
never osa_data/var/sw/node.public
"""
SECRET = 'S3cretValue-should-never-print'


def write(base, rel, text, age=0):
    p = Path(base, rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    if age:
        t = time.time() - age
        os.utime(p, (t, t))


class ConfigSyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws, self.aws = Path(self.tmp.name, 'ws'), Path(self.tmp.name, 'aws')
        self.ws.mkdir()
        self.aws.mkdir()
        self.man = Path(self.tmp.name, 'm.manifest')
        self.man.write_text(MANIFEST)
        self.logs = Path(self.tmp.name, 'logs')
        self.env = {'OSA_CONFIG_SYNC_HOME': str(self.ws), 'OSA_CONFIG_SYNC_PEER_HOME': str(self.aws),
                    'OSA_CONFIG_SYNC_MANIFEST': str(self.man), 'OSA_CONFIG_SYNC_NOW': '2026-11-11 21:00',
                    'OSA_CONFIG_SYNC_ACTIVE': 'here', 'OSAlogs': str(self.logs),
                    'OSA_CONFIG_SYNC_HOSTNAME': 'primary-host',
                    'OSAvar': str(Path(self.tmp.name, 'var'))}     # no SIP manager config: the built-in early closes
        self.old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def run_cs(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cs.main(list(args))
        return rc, out.getvalue() + err.getvalue()

    def seed(self):
        write(self.ws, '.drsecrets/db.ehx', 'index-new ' + SECRET)
        write(self.ws, '.drsecrets/db.ehd', 'data-new ' + SECRET)
        write(self.aws, '.drsecrets/db.ehx', 'index-old', age=3600)
        write(self.aws, '.drsecrets/db.ehd', 'data-old', age=3600)
        write(self.ws, '.config/osa/webull.env', 'source loader')
        write(self.ws, 'osa_data/var/sw/py_export.public', 'lean')
        write(self.ws, 'osa_data/var/sw/node.public', 'ws-only')
        write(self.ws, '.drsecrets/drsecrets.conf', 'master')
        write(self.aws, '.drsecrets/drsecrets.conf', 'kms')

    def test_diff_states_and_never(self):
        self.seed()
        rc, out = self.run_cs('diff')
        self.assertEqual(rc, 1)
        self.assertIn('SOURCE_NEWER   .drsecrets/db.ehx', out)
        self.assertIn('MISSING_TARGET .config/osa/webull.env', out)
        self.assertIn('MISSING_TARGET osa_data/var/sw/py_export.public', out)
        self.assertIn('node-specific (never synced): osa_data/var/sw/node.public', out)
        self.assertNotIn('drsecrets.conf', out.split('node-specific')[0])
        self.assertNotIn(SECRET, out)

    def test_dry_run_changes_nothing(self):
        self.seed()
        rc, out = self.run_cs('sync')
        self.assertEqual(rc, 0)
        self.assertIn('WOULD SYNC .drsecrets/db.ehx + .drsecrets/db.ehd', out)
        self.assertEqual(Path(self.aws, '.drsecrets/db.ehd').read_text(), 'data-old')

    def test_sync_here_to_peer_with_backup(self):
        self.seed()
        rc, out = self.run_cs('sync', '--run')
        self.assertEqual(rc, 0, out)
        self.assertEqual(Path(self.aws, '.drsecrets/db.ehd').read_text(), 'data-new ' + SECRET)
        self.assertEqual(Path(self.aws, '.drsecrets/db.ehx').read_text(), 'index-new ' + SECRET)
        self.assertEqual(Path(self.aws, 'osa_data/var/sw/py_export.public').read_text(), 'lean')
        self.assertFalse(Path(self.aws, 'osa_data/var/sw/node.public').exists())
        self.assertEqual(Path(self.aws, '.drsecrets/drsecrets.conf').read_text(), 'kms')
        backups = list(Path(self.aws, 'backups').glob('config_sync_*/.drsecrets/db.ehd'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), 'data-old')
        self.assertFalse(list(self.aws.rglob('*.sync_new')))
        self.assertNotIn(SECRET, out)
        self.assertNotIn(SECRET, Path(self.logs, 'osa_config_sync.log').read_text())
        rc, out = self.run_cs('diff')
        self.assertEqual(rc, 0, out)

    def test_sync_peer_to_here_when_aws_is_active(self):
        write(self.aws, '.config/osa/webull.env', 'aws loader')
        write(self.ws, '.config/osa/webull.env', 'ws loader', age=3600)
        os.environ['OSA_CONFIG_SYNC_ACTIVE'] = 'peer'
        rc, out = self.run_cs('sync', '--run')
        self.assertEqual(rc, 0, out)
        self.assertIn('source peer', out)
        self.assertEqual(Path(self.ws, '.config/osa/webull.env').read_text(), 'aws loader')
        self.assertTrue(list(Path(self.ws, 'backups').glob('config_sync_*/.config/osa/webull.env')))

    def test_target_newer_is_held(self):
        write(self.ws, '.config/osa/webull.env', 'old on source', age=3600)
        write(self.aws, '.config/osa/webull.env', 'changed on the standby')
        rc, out = self.run_cs('sync', '--run')
        self.assertEqual(rc, 1)
        self.assertIn('HELD (target is newer', out)
        self.assertEqual(Path(self.aws, '.config/osa/webull.env').read_text(), 'changed on the standby')
        rc, out = self.run_cs('sync', '--run', '--force')
        self.assertEqual(rc, 0, out)
        self.assertEqual(Path(self.aws, '.config/osa/webull.env').read_text(), 'old on source')

    def test_pair_held_when_one_member_newer_on_target(self):
        self.seed()
        for rel in ('.drsecrets/db.ehx', '.drsecrets/db.ehd'):
            t = time.time() - 60
            os.utime(Path(self.ws, rel), (t, t))
        write(self.aws, '.drsecrets/db.ehd', 'edited on aws')       # newer than the source's .ehd
        rc, out = self.run_cs('sync', '--run')
        self.assertIn('HELD (target is newer, --force to overwrite) .drsecrets/db.ehx + .drsecrets/db.ehd', out)
        self.assertEqual(Path(self.aws, '.drsecrets/db.ehx').read_text(), 'index-old')

    def test_explicit_from_standby_refused(self):
        self.seed()
        rc, out = self.run_cs('sync', '--from', 'peer', '--run')
        self.assertEqual(rc, 3)
        self.assertIn('the source is the standby', out)
        rc, out = self.run_cs('sync', '--from', 'aws')
        self.assertEqual(rc, 3)

    def test_unknown_active_needs_from(self):
        os.environ['OSA_CONFIG_SYNC_ACTIVE'] = 'none'
        rc, out = self.run_cs('diff')
        self.assertEqual(rc, 3)
        self.assertIn('give --from', out)
        rc, out = self.run_cs('diff', '--from', 'workstation')
        self.assertIn('source here', out)

    def test_time_windows(self):
        self.seed()
        for now, refused in (('2026-11-11 10:00', True), ('2026-11-11 03:55', True), ('2026-11-11 19:55', True),
                             ('2026-11-11 20:10', False), ('2026-11-14 10:00', False)):
            os.environ['OSA_CONFIG_SYNC_NOW'] = now
            rc, out = self.run_cs('sync')
            self.assertEqual(rc == 3, refused, (now, out))
        os.environ['OSA_CONFIG_SYNC_NOW'] = '2026-11-11 10:00'
        rc, out = self.run_cs('sync', '--force')
        self.assertEqual(rc, 0, out)

    def test_time_windows_early_close(self):
        # 11/21/2026: the windows follow the market calendar; 2026-11-27 is a built-in 13:00 early close (Friday)
        self.seed()
        for now, refused in (('2026-11-27 12:55', True), ('2026-11-27 16:50', True), ('2026-11-27 17:10', False),
                             ('2026-11-27 19:55', False), ('2026-11-11 19:47', True), ('2026-11-11 17:10', True)):
            os.environ['OSA_CONFIG_SYNC_NOW'] = now
            rc, out = self.run_cs('sync')
            self.assertEqual(rc == 3, refused, (now, out))
        t = datetime.datetime(2026, 11, 27, 16, 50)
        self.assertEqual(cs.window_refusal(t, {}), 'inside trading hours (04:00-20:00 on a weekday)')
        self.assertEqual(cs.window_refusal(t), 'inside the no-switch window 16:45-17:05')
        self.assertEqual(cs.window_refusal(datetime.datetime(2026, 11, 27, 15, 0)),
                         'inside trading hours (04:00-17:00 on a weekday)')

    def test_only_filter(self):
        self.seed()
        rc, out = self.run_cs('sync', '--run', '--only', '.config/*')
        self.assertEqual(rc, 0, out)
        self.assertTrue(Path(self.aws, '.config/osa/webull.env').exists())
        self.assertEqual(Path(self.aws, '.drsecrets/db.ehd').read_text(), 'data-old')

    def test_bad_manifest(self):
        self.man.write_text('copy everything\n')
        rc, out = self.run_cs('diff')
        self.assertEqual(rc, 1)
        self.assertIn('bad entry', out)


if __name__ == '__main__':
    unittest.main()
