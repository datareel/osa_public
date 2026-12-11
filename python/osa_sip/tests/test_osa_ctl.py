# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_ctl (osa_sip/osa_ctl.py): the read-only stats / params / check / jobs views. python3 -m unittest
tests.test_osa_ctl (from python/osa_sip). A temp data root with a dev core; a dummy process stands in for a
manager; nothing reads the real ~/osa_data and nothing is written.
"""

import datetime
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))

from osa_sip import hot_reload as hr  # noqa: E402
from osa_sip import osa_ctl  # noqa: E402
from osa_sip.cores import registry  # noqa: E402


def tree(root):
    out = {}
    for d, _, files in os.walk(root):
        for f in files:
            p = os.path.join(d, f)
            st = os.stat(p)
            out[p] = (st.st_mtime_ns, st.st_size)
    return out


class OsaCtlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.main = self.tmp.name
        _dev = mock.patch.dict(os.environ, {'OSA_DEV_DATA': self.main})    # DEV's cores: main/cores here
        _dev.start()
        self.addCleanup(_dev.stop)
        registry.init_core(self.main, 'personal', owner='t')
        self.core = os.path.join(self.main, 'cores', 'personal')
        os.makedirs(os.path.join(self.main, 'trading'), exist_ok=True)
        with open(os.path.join(self.main, 'trading', 'trade_settings_paper.json'), 'w') as f:
            json.dump({'min_stop_pct': 1.0}, f)
        with open(os.path.join(self.core, 'trading', 'trade_settings_paper.json'), 'w') as f:
            json.dump({'min_stop_pct': 2.0, 'personal_quota': True, 'params_version': 3}, f)
        tm = os.path.join(self.core, 'var', 'osa_sip_trader_manager', 'virtual')
        os.makedirs(tm)
        # a dummy "trader manager" process: its lock file names it, as the real one's does
        self.dummy = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', 'osa_sip_trader_manager'])
        with open(os.path.join(tm, 'manager.lock'), 'w') as f:
            f.write(str(self.dummy.pid))
        now = time.time()
        with open(os.path.join(tm, 'state.json'), 'w') as f:
            json.dump({'started': now - 3600, 'child': {'kind': 'cycle', 'reason': 'grid', 'start': now - 20,
                                                        'pid': 777}, 'now': now}, f)
        with open(os.path.join(tm, 'heartbeat'), 'w') as f:
            f.write('x')
        # the cycles of "today" sit around noon of the current local day, so they never cross midnight (the
        # suite run at 00:00-00:17 put the first of now - 1000 + i * 100 on the day before: 3 != 4); a cycle of
        # yesterday stays out of today's count
        noon = datetime.datetime.combine(datetime.date.fromtimestamp(now), datetime.time(12)).timestamp()
        with open(os.path.join(tm, 'history.jsonl'), 'w') as f:
            f.write(json.dumps({'kind': 'cycle', 'start': noon - 86400, 'duration': 999.0, 'rc': 0,
                                'result': 'ok'}) + '\n')
            for i, (d, rc, res) in enumerate([(10.0, 0, 'ok'), (30.0, 0, 'ok'), (280.0, None, 'timeout'),
                                              (12.0, 1, 'exit 1')]):
                f.write(json.dumps({'kind': 'cycle', 'start': noon - 1000 + i * 100, 'duration': d, 'rc': rc,
                                    'result': res}) + '\n')
        self.env = mock.patch.dict(os.environ, {'OSA_DATA': self.main, 'OSA_PUBLIC_REPO': REPO})
        self.env.start()
        os.environ.pop('OSA_CORE_MAIN_DATA', None)
        self.before = tree(self.main)

    def tearDown(self):
        self.dummy.kill()
        self.dummy.wait()
        self.env.stop()
        self.tmp.cleanup()

    def run_ctl(self, *argv):
        out = io.StringIO()
        rc = osa_ctl.main(list(argv), out)
        return rc, out.getvalue()

    def test_stats(self):
        rc, out = self.run_ctl('stats', '--core', 'personal', '--json')
        self.assertEqual(rc, 0)
        s = json.loads(out)[0]
        self.assertEqual(s['trader_manager']['pid'], self.dummy.pid)
        self.assertEqual(s['cycles']['today'], 4)
        self.assertEqual((s['cycles']['max_sec'], s['cycles']['overruns'], s['cycles']['failed']), (280.0, 1, 1))
        self.assertEqual(s['cycles']['last_rc'], 1)
        self.assertIn('regular', s['trades'])                # the quota by session (personal_quota on)
        self.assertEqual(s['trades']['regular']['quota'], 25)
        rc, out = self.run_ctl('stats', '--all')
        self.assertIn('core personal (virtual)', out)
        self.assertIn('core public (paper, production)', out)
        self.assertEqual(tree(self.main), self.before)      # read-only

    def test_params_diff(self):
        rc, out = self.run_ctl('params', '--core', 'personal', '--diff', '--json')
        p = json.loads(out)[0]
        self.assertEqual(p['params_version'], 3)
        self.assertEqual(p['params']['min_stop_pct']['value'], 2.0)
        self.assertEqual(p['params']['min_stop_pct']['main'], 1.0)
        self.assertEqual(p['params']['min_stop_pct']['source'], os.path.join('trading', 'trade_settings_paper.json'))
        self.assertNotIn('max_position_dollars', p['params'])    # the same as main: not in --diff
        rc, out = self.run_ctl('params', '--core', 'personal')
        self.assertRegex(out, r'max_position_dollars +3300\.0 +default')
        self.assertEqual(tree(self.main), self.before)

    def test_check(self):
        state = os.path.join(self.main, 'var', 'osa_update')
        os.makedirs(state)
        with open(os.path.join(state, 'paused'), 'w') as f:
            f.write('x')
        old = time.time() - 7200
        os.utime(os.path.join(state, 'paused'), (old, old))
        self.before = tree(self.main)
        res = osa_ctl.run_checks(crontab_text='#OSA_PAUSED# * * * * * x\n', procs=[], keys=False)
        text = '\n'.join('{} {} {}'.format(*r) for r in res)
        self.assertRegex(text, r'WARN crontab: no OSA_PAUSED line 1 paused')
        self.assertRegex(text, r'WARN osa_update.sh stop: cron paused for 2\.0h')
        self.assertRegex(text, r'INFO live switches: all off \(report only\)')
        self.assertIn('trader manager heartbeat', text)
        self.assertEqual(tree(self.main), self.before)

    def test_jobs(self):
        procs = [{'pid': 5, 'kind': 'cron_job', 'core': '', 'start': time.time() - 90,
                  'argv': ['/bin/bash', '/r/automate/osa_sip_validate.sh', '--day', 'x']},
                 {'pid': 6, 'kind': 'trader_run', 'core': 'personal', 'start': time.time() - 30,
                  'argv': ['bash', '/r/automate/osa_trader.sh', 'cycle', '--mode', 'virtual']},
                 {'pid': 7, 'kind': 'trader_manager', 'core': 'personal', 'start': time.time() - 3000,
                  'argv': ['python3', '/r/python/osa_sip/osa_sip_trader_manager.py', '--core', 'personal']}]
        rows = {r['pid']: r for r in osa_ctl.jobs(procs=procs)}
        self.assertEqual(rows[5]['class'], 'safe-to-abort')
        self.assertEqual(rows[6]['class'], 'must-finish')
        self.assertEqual(rows[7]['class'], 'long-running')
        self.assertEqual(rows[777]['class'], 'running now')      # the trader manager's child (its state.json)
        self.assertIn('cycle', rows[777]['args'])

    def make_engine(self, now):
        """A core engine as osa_core_engine.sh leaves it: cores main + personal, a feeder (a dummy process named
        market_feed), no market writer, main's evaluator refusing its params, personal's paused (eval.off)."""
        import struct
        eng = os.path.join(self.main, 'var', 'osa_core_engine')
        for d in ('run', 'main', 'personal'):
            os.makedirs(os.path.join(eng, d), exist_ok=True)
        with open(os.path.join(eng, 'cores.txt'), 'w') as f:
            f.write('main\npersonal\n')
        with open(os.path.join(eng, 'sip_engine_mode'), 'w') as f:
            f.write('shadow\n')
        self.feed = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', 'osa_sip.market_feed'])
        with open(os.path.join(eng, 'run', 'feed.pid'), 'w') as f:
            f.write(str(self.feed.pid))
        with open(os.path.join(eng, 'main', 'status.json'), 'w') as f:
            json.dump({'core': 'main', 'started': '2026-11-03T10:00:00', 'params_version': 4,
                       'params_error': 'min_score out of range', 'params_unknown_keys': ['new_rule']}, f)
        with open(os.path.join(eng, 'main', 'heartbeat'), 'w') as f:
            f.write('{} 1\n'.format(int(now - 30)))
        with open(os.path.join(eng, 'main', 'params.json'), 'w') as f:
            json.dump({'version': 5, 'min_score': 55, 'new_rule': 1}, f)
        with open(os.path.join(eng, 'personal', 'eval.off'), 'w') as f:
            f.write('osa_update.sh-core-update')
        store = os.path.join(self.main, 'var', 'osa_market', 'daily')
        os.makedirs(store)
        with open(os.path.join(store, 'commit.bin'), 'wb') as f:
            f.write(struct.pack('<IIQQQqqi', 1, 1, 2, 1234, 99, int((now - 4) * 1e6), int((now - 3600) * 1e6), 1)
                    + b'\0' * 4000)
        rep = os.path.join(self.main, 'screeners', 'sip', 'engine')
        os.makedirs(rep)
        with open(os.path.join(rep, 'engine_parity_20261103_100000.json'), 'w') as f:
            json.dump({'checked': 40, 'matched': 38, 'skipped': 2, 'inputs_differ': 3, 'used': 0, 'diffs': {}}, f)
        self.addCleanup(lambda: (self.feed.kill(), self.feed.wait()))

    def test_check_the_core_engine(self):
        now = datetime.datetime(2026, 11, 3, 10, 30).timestamp()      # a Tuesday, in trading hours
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('OSAvar', None)
            os.environ.pop('OSA_SIP_ENGINE', None)
            self.make_engine(now)
            self.before = tree(self.main)
            res = osa_ctl.run_checks(now=now, crontab_text='', procs=[], keys=False)
        text = '\n'.join('{} {} {}'.format(*r) for r in res)
        self.assertIn('INFO core engine: SIP bridge shadow', text)
        self.assertRegex(text, r'PASS core engine feed: pid {}'.format(self.feed.pid))
        self.assertIn('WARN core engine market: not running', text)
        self.assertIn('WARN core engine evaluator main: not running', text)
        self.assertIn('WARN core engine evaluator main: params REFUSED min_score out of range', text)
        self.assertIn('INFO core engine evaluator main: unknown params keys new_rule', text)
        self.assertIn('INFO core engine evaluator personal: off (eval.off', text)
        self.assertRegex(text, r'PASS core engine bar store writer heartbeat \d+s \(1234 bars\)')
        self.assertRegex(text, r'WARN core engine bar store last bar 60m old')
        self.assertRegex(text, r'WARN core engine parity \S+ old: 38 of 40 match on resident \(2 skipped, 3 inputs differ, 0 bars differ, '
                         r'0 taken\) 2 mismatch')
        self.assertEqual(tree(self.main), self.before)                 # read-only

    def test_params_and_jobs_show_the_engine(self):
        now = time.time()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('OSAvar', None)
            self.make_engine(now)
            rc, out = self.run_ctl('params', '--json')
        rows = {r['core']: r for r in json.loads(out)}
        e = rows['public']['engine']
        self.assertEqual((e['engine_core'], e['running_version'], e['params']['min_score']['value']), ('main', 4, 55))
        self.assertTrue(e['effect'].startswith('hot'))
        self.assertEqual(rows['personal']['engine']['engine_core'], 'personal')
        procs = [{'pid': 8, 'kind': 'engine_eval', 'core': 'main', 'start': now - 50,
                  'argv': ['/r/cpp/bin/osa_core_eval', '--core', 'main', '--follow']},
                 {'pid': 9, 'kind': 'engine_feed', 'core': '', 'start': now - 50,
                  'argv': ['python3', '-m', 'osa_sip.market_feed']},
                 {'pid': 10, 'kind': 'engine_eval', 'core': 'personal', 'start': now - 50,     # the Python evaluator
                  'argv': ['python3', '-m', 'osa_sip.osa_core_eval', '--core', 'personal', '--follow']}]
        jobs = {r['pid']: r for r in osa_ctl.jobs(procs=procs)}
        self.assertEqual((jobs[8]['class'], jobs[8]['core'], jobs[8]['script']),
                         ('engine daemon', 'engine:main', 'osa_core_eval'))
        self.assertEqual((jobs[9]['class'], jobs[9]['script']), ('engine daemon', 'osa_sip.market_feed'))
        self.assertEqual((jobs[10]['class'], jobs[10]['core'], jobs[10]['script'], jobs[10]['args']),
                         ('engine daemon', 'engine:personal', 'osa_core_eval', '--core personal --follow'))
        self.assertEqual([hr.proc_kind(p['argv']) for p in procs], ['engine_eval', 'engine_feed', 'engine_eval'])

    def test_check_no_keys_option(self):
        calls = []
        with mock.patch.object(osa_ctl, 'run_checks', lambda **kw: calls.append(kw) or []):
            self.assertEqual(self.run_ctl('check', '--no-keys')[0], 0)
            self.run_ctl('check', '--json')
        self.assertEqual(calls, [{'keys': False}, {'keys': True}])
        self.assertEqual(self.run_ctl('check', '--bogus')[0], 64)

    def test_no_python_shadow_rows(self):
        # osa_prod has no C++ runner Python shadow: no row about it, even with the old shadow folders present
        os.makedirs(os.path.join(self.main, 'var', 'osa_sip_run_cpp', 'python', 'screeners', 'sip', 'gainers'))
        open(os.path.join(self.main, 'var', 'osa_sip_run_cpp', 'shadow_parked'), 'w').close()
        res = osa_ctl.run_checks(crontab_text='', procs=[], keys=False)
        self.assertFalse([r for r in res if 'Python shadow' in r[1] or 'C++ publish' in r[1]], res)
        self.assertNotIn('osa_sip_run_shadow.sh', osa_ctl.SAFE_ABORT)
        self.assertFalse(os.path.exists(os.path.join(REPO, 'automate', 'osa_sip_run_shadow.sh')))

    def settings_rows(self, data, *expects, raw=None):
        path = os.path.join(self.tmp.name, 'set.json')
        with open(path, 'w') as f:
            f.write(raw if raw is not None else json.dumps(data))
        rc, out = self.run_ctl('settings-check', path, *expects)
        self.assertEqual(rc, 0)
        return [tuple(line.split('\t', 1)) for line in out.splitlines()]

    def test_settings_check(self):
        rows = self.settings_rows({'extended_hours': True, 'min_stop_pct': 1.5, '_comment': 'x'},
                                  'extended_hours=true', 'min_stop_pct=1.5', 'api=webull', 'max_open=3')
        self.assertEqual(rows, [('PASS', 'extended_hours = true'), ('PASS', 'min_stop_pct = 1.5'),
                                ('FAIL', 'api = "<missing>" (expected "webull")'),
                                ('FAIL', 'max_open = "<missing>" (expected 3)'),
                                ('PASS', '3 key(s), all in the settings catalog')])
        # PROD compares the compact JSON text: true is not 1, 1 is not 1.0
        rows = self.settings_rows({'extended_hours': 1, 'min_stop_pct': 1}, 'extended_hours=true', 'min_stop_pct=1.0')
        self.assertEqual([r[0] for r in rows], ['FAIL', 'FAIL', 'PASS'])
        rows = self.settings_rows({'zeta': 1, 'alpha': 2, 'extended_hours': False})
        self.assertEqual(rows, [('FAIL', 'unknown key(s): alpha, zeta')])
        self.assertEqual(self.settings_rows(None, raw='{nope'), [('FAIL', 'not readable: not JSON')])
        self.assertEqual(self.settings_rows(None, raw='[1]'), [('FAIL', 'not a JSON object')])
        rc, out = self.run_ctl('settings-check', os.path.join(self.tmp.name, 'missing.json'))
        self.assertEqual((rc, out.split('\t')[0]), (0, 'FAIL'))
        self.assertEqual(self.run_ctl('settings-check')[0], 64)

    def test_settings_check_catalog_is_trade_settings(self):
        import dataclasses
        from osa_sip import settings_catalog
        from osa_sip.broker.settings import TradeSettings
        self.assertEqual({f.name for f in dataclasses.fields(TradeSettings)}, set(settings_catalog.TRADER))

    def fake_proc(self, pid, exe, starttime, btime, name='proc'):
        proc = os.path.join(self.tmp.name, name)
        os.makedirs(os.path.join(proc, str(pid)), exist_ok=True)
        with open(os.path.join(proc, 'stat'), 'w') as f:
            f.write('cpu  1 2 3\nbtime {}\n'.format(btime))
        os.symlink(exe, os.path.join(proc, str(pid), 'exe'))
        with open(os.path.join(proc, str(pid), 'stat'), 'w') as f:
            f.write('{} (osa x) S '.format(pid) + ' '.join(['0'] * 18 + [str(starttime)] + ['0'] * 20) + '\n')
        return proc

    def test_program_rows(self):
        repo = os.path.join(self.tmp.name, 'repo')
        bindir = os.path.join(repo, 'cpp', 'bin')
        os.makedirs(bindir)
        prog = os.path.join(bindir, 'osa_market')
        open(prog, 'w').close()
        hz = os.sysconf('SC_CLK_TCK')
        proc = self.fake_proc(11, os.path.join(bindir, 'osa_gone') + ' (deleted)', 0, 1000)
        self.fake_proc(12, prog, 0, 0)                                  # started at 0: the file changed after it
        self.fake_proc(14, '/usr/bin/python3', 0, 0)                    # not a cpp/bin program
        later = self.fake_proc(13, prog, hz * 10, int(time.time()) + 3600, 'proc2')   # started after the change
        self.assertEqual(osa_ctl.program_rows(repo, later), [])
        rows = osa_ctl.program_rows(repo, proc)
        self.assertEqual([r[1].split(':')[0] for r in rows], ['pid 11 osa_gone', 'pid 12 osa_market'])
        self.assertIn('replaced after the start (deleted)', rows[0][1])
        self.assertEqual(rows[0][2], 'restart it (one manager at a time, between cycles)')
        self.assertIn('its program changed', rows[1][1])
        self.assertEqual(rows[1][2], 'an in-place copy? restart it')
        self.assertTrue(all(r[0] == 'FAIL' for r in rows))

    def test_program_rows_real_process(self):
        # a program copied into a scratch cpp/bin, started, then replaced the safe way (a new file moved over it)
        import shutil
        repo = os.path.join(self.tmp.name, 'repo2')
        bindir = os.path.join(repo, 'cpp', 'bin')
        os.makedirs(bindir)
        prog = os.path.join(bindir, 'osa_sleeper')
        shutil.copy2(shutil.which('sleep'), prog)
        child = subprocess.Popen([prog, '30'])
        try:
            for _ in range(50):
                try:
                    if os.readlink('/proc/{}/exe'.format(child.pid)).startswith(os.path.realpath(bindir)):
                        break
                except OSError:
                    pass
                time.sleep(0.05)
            self.assertEqual(osa_ctl.program_rows(repo), [])
            shutil.copy2(prog, prog + '.new')
            os.replace(prog + '.new', prog)
            rows = osa_ctl.program_rows(repo)
            self.assertEqual(len(rows), 1, rows)
            self.assertIn('pid {} osa_sleeper: its program was replaced'.format(child.pid), rows[0][1])
        finally:
            child.kill()
            child.wait()

    def test_safe_abort_list_matches_osa_update(self):
        with open(os.path.join(REPO, 'automate', 'osa_update.sh')) as f:
            m = re.search(r'^SAFE_ABORT_JOBS="([^"]*)"', f.read(), re.M | re.S)
        self.assertEqual(sorted(m.group(1).split()), sorted(osa_ctl.SAFE_ABORT))



class HoldManagerKindTests(unittest.TestCase):
    """PROD osa_ctl's LONG set has osa_hold_manager: DEV knows it as the hold_manager kind (long-running)."""

    def test_proc_kind_and_jobs_class(self):
        py = ['python3', '-m', 'osa_hold.manager', '--model', 'tam', 'start', '--foreground']
        self.assertEqual(hr.proc_kind(py), 'hold_manager')
        self.assertEqual(hr.proc_kind(['/r/cpp/bin/osa_hold_manager', '--model', 'fam']), 'hold_manager')
        self.assertEqual(hr.proc_kind(['/bin/bash', '/r/automate/osa_hold_manager.sh', '--model', 'fam', 'ensure']),
                         'hold_manager')
        self.assertTrue(hr.PROCESSES['hold_manager'][0])
        with mock.patch.object(osa_ctl, 'cores', return_value=[]):
            rows = osa_ctl.jobs(procs=[{'pid': 9, 'kind': 'hold_manager', 'core': '', 'start': time.time() - 60,
                                        'argv': py}])
        self.assertEqual((rows[0]['class'], rows[0]['kind']), ('long-running', 'hold_manager'))

    def test_python_entry_resolves_the_hold_manager(self):
        self.assertEqual(hr.python_entry(REPO, {'argv': ['python3', '-m', 'osa_hold.manager']}),
                         os.path.join('python/osa_hold', 'osa_hold/manager.py'))


def read(path):
    with open(path) as f:
        return f.read()


class SettingsMigrateTests(unittest.TestCase):
    OLD = 'doug' + 'g_quota'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, 'trade_settings_paper.json')

    def write(self, text):
        with open(self.path, 'w') as f:
            f.write(text)
        os.chmod(self.path, 0o640)

    def run_cmd(self, *argv):
        out = io.StringIO()
        return osa_ctl.main(['settings-migrate', self.path, *argv], out=out), out.getvalue()

    def test_dry_run_then_run(self):
        text = ('{\n  "max_open_positions": 5,\n  "%s": true,\n  "%s_core": "personal",\n'
                '  "note": "%s_x",\n  "%sx": 1\n}\n' % (self.OLD, self.OLD, self.OLD, self.OLD))
        self.write(text)
        rc, out = self.run_cmd('--dry-run')
        self.assertEqual(rc, 0)
        self.assertIn('WOULD\t%s -> personal_quota\n' % self.OLD, out)
        self.assertIn('WOULD\t%s_core -> personal_quota_core\n' % self.OLD, out)
        self.assertIn('2 key(s) to rename (dry run', out)
        self.assertEqual(read(self.path), text)
        rc, out = self.run_cmd('--run')
        self.assertEqual(rc, 0, out)
        self.assertIn('2 key(s) renamed', out)
        new = read(self.path)
        self.assertEqual(new, text.replace('"%s":' % self.OLD, '"personal_quota":')
                         .replace('"%s_core":' % self.OLD, '"personal_quota_core":'))
        self.assertIn('"%sx": 1' % self.OLD, new)           # not the prefix plus '_': left alone
        self.assertEqual(read(self.path + '.bak_before_settings_migrate'), text)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o640)
        rc, out = self.run_cmd('--run')
        self.assertEqual(rc, 0)
        self.assertIn('no old quota keys, nothing to do', out)

    def test_refusals(self):
        self.write('{"%s": true, "personal_quota": false}' % self.OLD)
        rc, out = self.run_cmd('--run')
        self.assertEqual(rc, 1)
        self.assertIn('fix it by hand', out)
        self.write('[1]')
        self.assertEqual(self.run_cmd('--dry-run')[0], 1)
        self.write('{"%s": true}' % self.OLD)
        open(self.path + '.bak_before_settings_migrate', 'w').close()
        rc, out = self.run_cmd('--run')
        self.assertEqual(rc, 1)
        self.assertIn('an earlier migration', out)
        self.assertEqual(self.run_cmd()[0], 64)              # --dry-run or --run is required
        self.assertEqual(osa_ctl.main(['settings-migrate', os.path.join(self.tmp.name, 'none.json'), '--run'],
                                      out=io.StringIO()), 1)


if __name__ == '__main__':
    unittest.main()
