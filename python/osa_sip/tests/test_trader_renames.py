# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The trader names of PROD (11/21, parity rows ops 92 and trader section 13): python3 -m unittest tests.test_trader_renames
(from python/osa_sip).

  wrappers   automate/osa_trader.sh and osa_trader_manager.sh (PROD's names); the old names osa_sip_trader.sh and
             osa_sip_trader_manager.sh are shims that run the new ones with the same arguments (one note on stderr);
             no caller in this repo still names an old wrapper
  crontab    the crontab readers (process check, readiness, scheduled steps, settings, hot reload) take a line with
             either name, so an old crontab keeps checking out the same
  commands   osa_trader.sh replay / fills with PROD osa_trader.cpp's options (--day --now --replay-from --out --record
             --inputs --work-dir --data-dir --settings-file); the old entry points validate_cpp replay | fills stay
  fast       the fast worker command is fast-worker in both (PROD trader_manager.cpp FastWorker): unchanged
"""

import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
REPO = HERE.parents[2]
AUTOMATE = REPO / 'automate'

from osa_sip import hot_reload, premarket_ready, scheduled_steps, settings_store, trader_names  # noqa: E402
from osa_sip import validate_cpp  # noqa: E402
from osa_sip.broker import cli  # noqa: E402

RENAMES = (('osa_sip_trader.sh', 'osa_trader.sh'), ('osa_sip_trader_manager.sh', 'osa_trader_manager.sh'))
OLD_NAME = re.compile(r'osa_sip_trader(_manager)?\.sh')
# the files that may still name an old wrapper: the shims, the README rows of the shims, the compatibility code and
# its tests (both names on purpose), the vendored copy of PROD (osa_prod/) and the change history
ALLOWED_OLD = {
    'automate/osa_sip_trader.sh', 'automate/osa_sip_trader_manager.sh', 'automate/README.md',
    'automate/osa_trader.sh', 'automate/osa_trader_manager.sh', 'automate/osa_update.sh', 'automate/osa_steps/_lib.sh',
    'python/osa_sip/osa_sip/trader_names.py', 'python/osa_sip/osa_sip/hot_reload.py',
    'python/osa_sip/osa_sip/manager_replay.py', 'python/osa_sip/tests/test_trader_renames.py',
    'automate/tests/run_osa_update_guard_tests.sh', 'automate/tests/run_osa_steps_lib_tests.sh',
}


class Wrappers(unittest.TestCase):
    def test_new_names_exist(self):
        for old, new in RENAMES:
            self.assertTrue(os.access(AUTOMATE / new, os.X_OK), new)
            self.assertTrue(os.access(AUTOMATE / old, os.X_OK), old)

    def test_shim_runs_new_name_with_same_arguments(self):
        for old, new in RENAMES:
            with tempfile.TemporaryDirectory() as tmp:
                shutil.copy(AUTOMATE / old, Path(tmp) / old)
                (Path(tmp) / new).write_text('#!/bin/bash\necho "ran $(basename "$0")"; printf "<%s>" "$@"; echo; exit 7\n')
                (Path(tmp) / new).chmod(0o755)
                r = subprocess.run([str(Path(tmp) / old), '--mode', 'paper', 'ensure', 'a b'], capture_output=True,
                                   text=True, timeout=30)
                self.assertEqual(r.returncode, 7, old)               # its exit code is the new script's
                self.assertEqual(r.stdout, f"ran {new}\n<--mode><paper><ensure><a b>\n", old)
                self.assertEqual(r.stderr.count('\n'), 1, old)       # one line: the note
                self.assertIn(f"{old} is now {new}", r.stderr)

    def test_no_caller_names_an_old_wrapper(self):
        files = subprocess.run(['git', '-C', str(REPO), 'ls-files'], capture_output=True, text=True, timeout=60)
        if files.returncode != 0:
            self.skipTest('not a git checkout')
        bad = []
        for f in files.stdout.split():
            if f in ALLOWED_OLD or f.startswith('osa_prod/'):
                continue
            p = REPO / f
            try:
                text = p.read_text(errors='strict')
            except (UnicodeDecodeError, OSError):
                continue
            if OLD_NAME.search(text):
                bad.append(f)
        self.assertEqual(bad, [], 'files that still name osa_sip_trader.sh / osa_sip_trader_manager.sh')

    def test_crontab_fixture_uses_new_names(self):
        text = (REPO / 'automate' / 'tests' / 'fixtures' / 'osa_models_prod2.crontab').read_text()
        self.assertIsNone(OLD_NAME.search(text))
        self.assertIn('osa_trader_manager.sh --mode paper ensure', text)

    def test_manager_spawns_new_wrapper(self):
        src = (REPO / 'python/osa_sip/osa_sip/trader_manager.py').read_text()
        self.assertIn("os.path.join(self.repo, 'automate', 'osa_trader.sh')", src)
        # the C++ trader manager is osa_prod's (osa_public keeps no C++ managers): OSA_PROD_REPO, default ~/git/osa_prod
        h = Path(os.environ.get('OSA_PROD_REPO', Path.home() / 'git' / 'osa_prod')) / 'cpp/osa_managers/trader_manager.h'
        if not h.is_file():
            self.skipTest(f'{h} is not there (osa_prod not checked out)')
        self.assertIn('join(repo, "automate/osa_trader.sh")', h.read_text())


OLD_CRON = """CRON_TZ=America/New_York
* * * * *  ~/git/osa_public/automate/osa_sip_trader_manager.sh --mode paper ensure &> /dev/null
#*/5 4-19 * * mon-fri  ~/git/osa_public/automate/osa_sip_trader.sh cycle --mode live &>/dev/null
*/5 4-19 * * mon-fri  ~/git/osa_public/automate/osa_sip_trader.sh cycle --mode paper &>/dev/null
55 15 * * mon-fri  ~/git/osa_public/automate/osa_sip_trader.sh flatten --scheduled --mode paper &>/dev/null
"""
NEW_CRON = OLD_CRON.replace('osa_sip_trader_manager.sh', 'osa_trader_manager.sh').replace('osa_sip_trader.sh', 'osa_trader.sh')
# osa_prod's own lines on the same crontab: the same script names since 11/21, never DEV's
PROD_CRON = """* * * * *  ~/git/osa_prod/automate/osa_trader_manager.sh --mode paper ensure &> /dev/null
*/5 4-19 * * mon-fri  ~/git/osa_prod/automate/osa_trader.sh cycle --mode live &>/dev/null
55 15 * * mon-fri  ~/git/osa_prod_sip/automate/osa_trader.sh flatten --scheduled --mode paper &>/dev/null
"""


class Crontab(unittest.TestCase):
    def test_readiness_ensure_line(self):
        for text in (OLD_CRON, NEW_CRON):
            line = premarket_ready.active_ensure_line(text, 'osa_trader_manager.sh --mode paper ensure')
            self.assertIsNotNone(line, text)
        self.assertIsNone(premarket_ready.active_ensure_line(OLD_CRON.replace('* * * * *', '#* * * * *'),
                                                             'osa_trader_manager.sh --mode paper ensure'))

    def test_process_check_patterns(self):
        for text in (OLD_CRON, NEW_CRON):
            lines = text.splitlines()
            self.assertEqual(len([l for l in lines if trader_names.trader_line(l) and 'flatten' in l]), 1)
            self.assertEqual(len([l for l in lines if trader_names.trader_manager_line(l) and 'ensure' in l]), 1)
        self.assertFalse(trader_names.trader_line('osa_trader_manager.sh --mode paper ensure'))
        self.assertFalse(trader_names.trader_line('osa_trader_switches.sh'))
        for l in PROD_CRON.splitlines():                       # PROD's lines are not DEV's
            self.assertFalse(trader_names.trader_line(l) or trader_names.trader_manager_line(l), l)

    def test_process_check_counts_dev_lines_only(self):
        from osa_sip import proc_check
        src = (REPO / 'python/osa_sip/osa_sip/proc_check.py').read_text()
        self.assertIn("trader_names.trader_line(l) and 'flatten' in l", src)
        self.assertIn("trader_names.trader_manager_line(l) and 'ensure' in l", src)
        self.assertIs(proc_check.trader_names, trader_names)

    def test_readiness_never_takes_a_prod_line(self):
        needle = 'osa_trader_manager.sh --mode paper ensure'
        self.assertIsNone(premarket_ready.active_ensure_line(PROD_CRON, needle))
        line = premarket_ready.active_ensure_line(PROD_CRON + OLD_CRON, needle)
        self.assertIn('osa_public/automate/osa_sip_trader_manager.sh', line)

    def test_settings_cron_modes(self):
        for text in (OLD_CRON, NEW_CRON):
            self.assertEqual(settings_store.trader_cron_modes(text), ['paper'])
            self.assertEqual(settings_store.trader_cron_modes(PROD_CRON + text), ['paper'])     # not PROD's live

    def test_halt_step_precondition(self):
        now = datetime.datetime(2026, 11, 23, 11, 0)
        s = {'step': 'halt_paper', 'ts': now.timestamp()}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {'OSAvar': tmp}):
            for text in (OLD_CRON, NEW_CRON):
                text = text + '* * * * * ~/git/osa_public/automate/osa_scheduled_steps.sh run &> /dev/null\n'
                problems = scheduled_steps.preconditions(s, text, tmp, now.timestamp())
                self.assertFalse([p for p in problems if 'ensure line' in p], problems)
            gone = NEW_CRON.replace('* * * * *  ~', '#* * * * *  ~')
            for text in (gone, gone + PROD_CRON):                # PROD's active line is not DEV's to halt
                problems = scheduled_steps.preconditions(s, text, tmp, now.timestamp())
                self.assertTrue([p for p in problems if 'ensure line' in p], problems)

    def test_hot_reload_kinds(self):
        for old, new in RENAMES:
            for name in (old, new):
                argv = ['bash', '/x/automate/' + name, 'cycle', '--mode', 'paper']
                want = 'trader_manager' if 'manager' in name else 'trader_run'
                self.assertEqual(hot_reload.proc_kind(argv), want, name)
        self.assertEqual(hot_reload.proc_kind(['bash', '/x/automate/osa_trader.sh', 'fast-worker', '--mode', 'paper']),
                         'fast_worker')
        # PROD's own trader wrapper (an osa_prod checkout) is not one of DEV's processes
        self.assertIsNone(hot_reload.proc_kind(['bash', '/h/git/osa_prod/automate/osa_trader.sh', 'cycle', '--mode', 'paper']))
        self.assertIsNone(hot_reload.proc_kind(['bash', '/h/git/osa_prod/automate/osa_trader_manager.sh', '--mode', 'paper']))


class Commands(unittest.TestCase):
    """osa_trader.sh replay / fills (the trader CLI) as PROD osa_trader.cpp."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / 'data'
        self.data.mkdir()
        self.env = {'OSA_DATA': str(self.data), 'HOME': self.tmp.name, 'TZ': 'America/New_York'}

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, argv):
        import io
        from contextlib import redirect_stdout
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli.main(argv + ['--data-dir', str(self.data)], env=dict(self.env))
        return rc, out.getvalue()

    def test_commands_listed(self):
        self.assertIn('replay', cli.COMMANDS)
        self.assertIn('fills', cli.COMMANDS)
        self.assertIn('fast-worker', (AUTOMATE / 'osa_trader.sh').read_text())     # the fast worker: same name as PROD
        wrapper = (AUTOMATE / 'osa_trader.sh').read_text()
        self.assertRegex(wrapper, r'fillcheck replay fills " in')
        self.assertRegex(wrapper, r'manual-bars\|replay\|fills\) _TRADER_RO=1')

    def test_replay_options_reach_the_child(self):
        seen = {}

        def child(a):
            seen.update(vars(a))
            print(json.dumps({'ok': True}))
            return 0
        with mock.patch.object(validate_cpp, 'replay_child', child):
            rc, out = self.run_cli(['replay', '--mode', 'paper', '--day', '2026-11-04', '--replay-from', '09:35',
                                    '--now', '2026-11-04T16:35:02', '--out', '', '--record', '/r', '--inputs', '/i',
                                    '--work-dir', '/w', '--settings-file', '/s.json'])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), {'ok': True})
        self.assertEqual((seen['data'], seen['day'], seen['mode'], seen['replay_from'], seen['now'], seen['record'],
                          seen['inputs'], seen['work_dir'], seen['settings_file']),
                         (str(self.data), '2026-11-04', 'paper', '09:35', '2026-11-04T16:35:02', '/r', '/i', '/w',
                          '/s.json'))

    def test_fills_reaches_the_child(self):
        seen = {}

        def child(a):
            seen.update(vars(a))
            return 0
        with mock.patch.object(validate_cpp, 'fills_child', child):
            rc, _ = self.run_cli(['fills', '--day', '2026-11-04', '--inputs', '/i'])
        self.assertEqual(rc, 0)
        self.assertEqual((seen['data'], seen['day'], seen['inputs']), (str(self.data), '2026-11-04', '/i'))

    def test_refusals_as_prod(self):
        rc, out = self.run_cli(['replay', '--mode', 'paper'])
        self.assertEqual((rc, json.loads(out)), (0, {'ok': False, 'error': 'ValueError: replay needs --day YYYY-MM-DD'}))
        rc, out = self.run_cli(['fills', '--day', '11/04'])
        self.assertEqual(json.loads(out)['error'], 'ValueError: fills needs --day YYYY-MM-DD')
        rc, out = self.run_cli(['replay', '--day', '2026-11-04'])            # --mode off (the default)
        self.assertEqual(json.loads(out)['error'], 'ValueError: replay --mode paper, live or dry_run')
        rc, out = self.run_cli(['replay', '--mode', 'paper', '--day', '2026-11-04', '--replay-from', '9:35'])
        self.assertEqual(json.loads(out)['error'], 'ValueError: --replay-from HH:MM')
        target = Path(self.tmp.name) / 'out.json'
        rc, out = self.run_cli(['fills', '--out', str(target)])
        self.assertEqual(out, '')
        self.assertFalse(json.loads(target.read_text())['ok'])

    def test_replay_of_a_day_without_lists(self):
        """The real replay (no lists that day: nothing to trade), its ledger in --work-dir, the JSON in --out."""
        rec = Path(self.tmp.name) / 'rec'
        rec.mkdir()
        (rec / 'bars_replay.jsonl').write_text('')
        work = Path(self.tmp.name) / 'work'
        target = Path(self.tmp.name) / 'replay.json'
        rc, out = self.run_cli(['replay', '--mode', 'paper', '--day', '2026-11-04', '--inputs', str(rec),
                                '--work-dir', str(work), '--now', '2026-11-04T16:35:02', '--out', str(target)])
        self.assertEqual(rc, 0)
        doc = json.loads(target.read_text())
        self.assertTrue(doc['ok'], doc)
        self.assertEqual((doc['lists'], doc['trades'], doc['cycles']), (0, [], 0))

    def test_old_entry_points_take_prod_options(self):
        seen = {}

        def child(a):
            seen.update(vars(a))
            return 0
        with mock.patch.object(validate_cpp, 'replay_child', child):
            validate_cpp.main(['replay', '--data-dir', '/d', '--day', '2026-11-04', '--work-dir', '/w',
                               '--settings-file', '/s'])
        self.assertEqual((seen['data'], seen['work_dir'], seen['settings_file']), ('/d', '/w', '/s'))
        seen.clear()
        with mock.patch.object(validate_cpp, 'fills_child', child):
            validate_cpp.main(['fills', '--data', '/d2', '--day', '2026-11-04'])
        self.assertEqual(seen['data'], '/d2')


if __name__ == '__main__':
    unittest.main()
