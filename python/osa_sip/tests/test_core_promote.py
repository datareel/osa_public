# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The core promotion tools (osa_sip/cores/promote.py, registry.py main), as osa_prod's cpp/bin/osa_core:
promote --when now|weekend|time, promotions, promote-cancel, promote-due, registry-switch, gate, paper-files,
managers. python3 -m unittest tests.test_core_promote (from python/osa_sip). Scratch data roots only; the manager
scripts are stubs that log their arguments (OSA_CORE_SCRIPTS). The clock is OSA_CORE_TEST_NOW, as in PROD's tests.
"""

import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from contextlib import redirect_stderr
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip.cores import promote, registry  # noqa: E402

PLACED = ('{"time": "2026-11-19T10:00:00", "event": "placed", "order_id": "o1", "intent": {"client_order_id": "c1", '
          '"ticker": "ABC", "side": "BUY", "qty": 10, "limit_price": 5.0, "order_type": "LIMIT", '
          '"purpose": "entry"}}\n')


class PromoteCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.w = Path(os.path.realpath(self.tmp.name))
        self.main = self.w / 'c'
        for d in ('cores/alpha/trading', 'cores/gamma/trading', 'trading/webull/paper'):
            (self.main / d).mkdir(parents=True)
        (self.main / 'cores' / 'registry.json').write_text(json.dumps(
            {'version': 1, 'production': 'public',
             'cores': {'public': {'owner': '', 'node': ''}, 'alpha': {'owner': '', 'node': ''},
                       'gamma': {'owner': '', 'node': ''}}}))
        for n in ('alpha', 'gamma'):
            (self.main / 'cores' / n / 'core.json').write_text(json.dumps({'name': n, 'runner': 'python'}))
        (self.main / 'trading' / 'trade_settings_paper.json').write_text('{"max_open_positions": 5}\n')
        (self.main / 'cores' / 'gamma' / 'trading' / 'trade_settings_paper.json').write_text(
            '{"max_open_positions": 7}\n')
        self.stub = self.w / 'stub'
        self.stub.mkdir()
        for s in ('osa_sip_manager.sh', 'osa_trader_manager.sh'):
            p = self.stub / s
            p.write_text('#!/bin/bash\necho "{} $*" >> {}/calls.log\n'.format(s, self.w))
            p.chmod(0o755)
        # DEV's data root ($OSA_DEV_DATA: DEV's registry, cores and its own main files, 12/04/2026) is the scratch root
        # here; tests.test_dev_core_roots keeps it apart from production's main root
        self.env = {'OSA_DATA': str(self.main), 'OSA_DEV_DATA': str(self.main), 'OSA_CORE_SCRIPTS': str(self.stub),
                    'DRTRADE_GATE_HOST': 'testnode', 'OSAlogs': str(self.w / 'logs'),
                    'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'USER': 'tester'}
        patcher = mock.patch.dict(os.environ, {'OSA_DEV_DATA': str(self.main)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cmd(self, now, *argv):
        out, err = io.StringIO(), io.StringIO()
        env = dict(self.env, OSA_CORE_TEST_NOW=now) if now else dict(self.env)
        with redirect_stderr(err):
            rc = registry.main(list(argv), env=env, out=out)
        return rc, out.getvalue(), err.getvalue()

    def reg(self):
        return json.loads((self.main / 'cores' / 'registry.json').read_text())

    def calls(self):
        p = self.w / 'calls.log'
        return p.read_text().splitlines() if p.exists() else []


class WhenTests(unittest.TestCase):
    def test_when_now_weekend_and_a_time(self):
        thu = promote.eastern_at(2026, 11, 19, 14, 0)
        self.assertEqual(promote.when_at('now', thu), thu)
        self.assertEqual(promote.when_at('immediate', thu), thu)
        self.assertEqual(promote.iso(promote.when_at('weekend', thu)), '2026-11-20T20:05:00-05:00')
        fri_late = promote.eastern_at(2026, 11, 20, 20, 1)
        self.assertEqual(promote.when_at('weekend', fri_late), fri_late)        # already the weekend
        sat = promote.eastern_at(2026, 11, 21, 10, 0)
        self.assertEqual(promote.when_at('weekend', sat), sat)
        self.assertEqual(promote.iso(promote.when_at('2026-11-19 21:30', thu)), '2026-11-19T21:30:00-05:00')
        self.assertEqual(promote.iso(promote.when_at('2026-11-19T21:30', thu)), '2026-11-19T21:30:00-05:00')
        with self.assertRaisesRegex(registry.CoreError, 'in the past'):
            promote.when_at('2026-11-01 10:00', thu)
        for bad in ('tomorrow', '2026-11-19', '2026-13-01 10:00'):
            with self.assertRaisesRegex(registry.CoreError, '--when takes now, weekend'):
                promote.when_at(bad, thu)

    def test_no_switch_windows(self):
        self.assertIn('09:25-09:35', promote.no_switch_window(promote.eastern_at(2026, 11, 19, 9, 30)))
        self.assertIn('03:50-04:15', promote.no_switch_window(promote.eastern_at(2026, 11, 19, 3, 50)))
        self.assertIn('15:50-16:05', promote.no_switch_window(promote.eastern_at(2026, 11, 19, 16, 4)))
        self.assertIn('19:45-20:05', promote.no_switch_window(promote.eastern_at(2026, 11, 19, 19, 45)))
        self.assertEqual(promote.no_switch_window(promote.eastern_at(2026, 11, 19, 9, 35)), '')
        self.assertEqual(promote.no_switch_window(promote.eastern_at(2026, 11, 21, 9, 30)), '')   # Saturday

    def test_test_clock(self):
        t = promote.eastern_now({'OSA_CORE_TEST_NOW': '2026-11-19 21:00'})
        self.assertEqual(promote.iso(t), '2026-11-19T21:00:00-05:00')


class PromoteCommandTests(PromoteCase):
    def test_promote_needs_when_and_refuses_bad_ones(self):
        rc, _, err = self.run_cmd('2026-11-19 21:00', 'promote', 'gamma')
        self.assertEqual(rc, 64)
        self.assertIn('--when now|weekend', err)
        rc, _, err = self.run_cmd('2026-11-19 21:00', 'promote', 'gamma', '--when', '2026-11-01 10:00')
        self.assertEqual((rc, 'in the past' in err), (2, True))
        rc, _, _ = self.run_cmd('2026-11-19 21:00', 'promote', 'gamma', '--when', 'tomorrow')
        self.assertEqual(rc, 2)
        rc, _, err = self.run_cmd('2026-11-19 21:00', 'promote', 'public', '--when', 'now')
        self.assertEqual((rc, 'already the production core' in err), (2, True))
        rc, _, err = self.run_cmd('2026-11-19 09:30', 'promote', 'gamma', '--when', 'now')
        self.assertEqual(rc, 2)
        self.assertIn('no-switch window 09:25-09:35', err)
        self.assertEqual(self.reg()['production'], 'public')
        self.assertEqual(self.calls(), [])

    def test_dry_run_names_the_working_order(self):
        (self.main / 'trading' / 'webull' / 'paper' / '2026-11-19.jsonl').write_text(PLACED)
        rc, _, err = self.run_cmd('2026-11-19 21:00', 'promote', 'alpha', '--when', 'now', '--dry-run')
        self.assertEqual(rc, 2)
        self.assertIn('webull/paper 1 working order(s)', err)
        self.assertIn('--force promotes anyway', err)
        rc, out, _ = self.run_cmd('2026-11-19 21:00', 'promote', 'alpha', '--when', 'now', '--dry-run', '--force')
        self.assertEqual(rc, 0)
        self.assertIn('dry run: promote alpha (production public) would run now', out)
        self.assertEqual(self.reg()['production'], 'public')

    def test_schedule_list_cancel(self):
        rc, out, _ = self.run_cmd('2026-11-19 14:00', 'promote', 'gamma', '--when', 'weekend')
        self.assertEqual(rc, 0)
        self.assertIn('scheduled for 2026-11-20T20:05:00-05:00', out)
        rc, out, _ = self.run_cmd('2026-11-19 14:00', 'promotions')
        self.assertRegex(out, r'^pending +gamma +at 2026-11-20T20:05:00-05:00 \(weekend\)')
        # a second request replaces the pending one
        self.run_cmd('2026-11-19 14:00', 'promote', 'alpha', '--when', '2026-11-19 22:00', '--force')
        p = promote.load_promotions(str(self.main))
        self.assertEqual([(e['core'], e['status']) for e in p], [('gamma', 'replaced'), ('alpha', 'pending')])
        self.assertTrue(p[1]['force'])
        rc, out, _ = self.run_cmd('2026-11-19 14:00', 'promote-cancel', 'gamma')
        self.assertIn('0 pending promotion(s) cancelled', out)
        rc, out, _ = self.run_cmd('2026-11-19 14:00', 'promote-cancel')
        self.assertIn('1 pending promotion(s) cancelled', out)
        rc, out, _ = self.run_cmd('2026-11-21 10:00', 'promote', 'gamma', '--when', 'weekend', '--dry-run')
        self.assertIn('would run now', out)
        rc, out, _ = self.run_cmd('2026-11-19 14:00', 'promote', 'gamma', '--when', '2026-11-19 22:00', '--dry-run')
        self.assertIn('dry run: promote gamma would be scheduled for 2026-11-19T22:00:00-05:00', out)
        self.assertEqual(self.reg()['production'], 'public')

    def test_promote_now_carries_the_settings(self):
        engine = self.main / 'var' / 'osa_core_engine' / 'main'
        engine.mkdir(parents=True)
        (engine / 'params.json').write_text('{"version": "prod"}\n')
        prod_settings = (self.main / 'trading' / 'trade_settings_paper.json').read_text()
        rc, out, err = self.run_cmd('2026-11-19 21:00', 'promote', 'gamma', '--when', 'now', '--note', 'test now')
        self.assertEqual(rc, 0, err)
        self.assertIn('production core: public -> gamma', out)
        self.assertEqual((self.main / 'trading' / 'trade_settings_paper.json').read_text(),
                         (self.main / 'cores' / 'gamma' / 'trading' / 'trade_settings_paper.json').read_text())
        self.assertEqual((self.main / 'cores' / 'public' / 'trading' / 'trade_settings_paper.json').read_text(),
                         prod_settings)
        self.assertIn('prod', (self.main / 'cores' / 'public' / 'var' / 'osa_core_engine' / 'public' /
                               'params.json').read_text())
        self.assertIn("model params: gamma has none of its own, production's stay", out)
        self.assertTrue((self.main / 'trading' / 'trade_settings_paper.json.bak_20261119_210000').exists())
        m = json.loads((self.main / 'cores' / 'gamma' / 'core.json').read_text())
        self.assertEqual((m['role'], m['run_mode'], m['data_mode'], m['runner']),
                         ('production', 'paper', 'independent', 'python'))
        m = json.loads((self.main / 'cores' / 'public' / 'core.json').read_text())
        self.assertEqual((m['role'], m['run_mode'], m['data_mode'], m['node']),
                         ('dev', 'virtual', 'shadow', 'testnode'))
        self.assertTrue((self.main / 'cores' / 'public' / 'var' / 'managers.cpp').exists())
        self.assertEqual([' '.join(c.split()[:5]) for c in self.calls()],
                         ['osa_sip_manager.sh --core gamma stop --wait',
                          'osa_trader_manager.sh --core gamma --mode virtual',
                          'osa_trader_manager.sh --core gamma --mode paper'])   # review dev.md 5: paper too
        reg = self.reg()
        self.assertEqual(reg['production'], 'gamma')
        self.assertEqual((reg['history'][-1]['to'], reg['history'][-1]['note']), ('gamma', 'test now'))
        rc, out, _ = self.run_cmd(None, 'list')
        self.assertRegex(out, r'(?m)^gamma +production')

    def test_promote_refused_when_a_stop_fails(self):
        # review dev.md 5: the candidate's paper trader manager did not stop: nothing changes, the request may wait
        p = self.stub / 'osa_trader_manager.sh'
        p.write_text('#!/bin/bash\necho "osa_trader_manager.sh $*" >> {}/calls.log\n'
                     '[[ " $* " == *" paper "* ]] && exit 1\nexit 0\n'.format(self.w))
        before = (self.main / 'trading' / 'trade_settings_paper.json').read_text()
        rc, out, err = self.run_cmd('2026-11-19 21:00', 'promote', 'gamma', '--when', 'now')
        self.assertNotEqual(rc, 0)
        self.assertIn("managers did not all stop", out + err)
        self.assertEqual(self.reg()['production'], 'public')
        self.assertEqual((self.main / 'trading' / 'trade_settings_paper.json').read_text(), before)

    def test_promote_error_rolls_back(self):
        # review dev.md 6: an error after the first carry puts every file back; production stays
        from unittest import mock
        engine = self.main / 'var' / 'osa_core_engine' / 'main'
        engine.mkdir(parents=True)
        (engine / 'params.json').write_text('{"version": "prod"}\n')
        before = (self.main / 'trading' / 'trade_settings_paper.json').read_text()
        gamma = (self.main / 'cores' / 'gamma' / 'core.json').read_text()
        with mock.patch.object(registry, 'set_production', side_effect=OSError(28, 'No space left on device')):
            rc, out, err = self.run_cmd('2026-11-19 21:00', 'promote', 'gamma', '--when', 'now')
        self.assertNotEqual(rc, 0)
        self.assertIn('rolled back, production stays public', out + err)
        self.assertEqual((self.main / 'trading' / 'trade_settings_paper.json').read_text(), before)
        self.assertEqual((self.main / 'cores' / 'gamma' / 'core.json').read_text(), gamma)
        self.assertFalse((self.main / 'cores' / 'public' / 'core.json').exists())     # it had none before
        self.assertFalse((self.main / 'cores' / 'public' / 'trading' / 'trade_settings_paper.json').exists())
        self.assertFalse((self.main / 'cores' / 'public' / 'var' / 'managers.cpp').exists())
        self.assertEqual((engine / 'params.json').read_text(), '{"version": "prod"}\n')
        self.assertEqual(self.reg()['production'], 'public')

    def test_promote_due_records_a_rolled_back_failure(self):
        from unittest import mock
        rc, _, _ = self.run_cmd('2026-11-19 14:00', 'promote', 'gamma', '--when', '2026-11-19 21:00')
        self.assertEqual(rc, 0)
        before = (self.main / 'trading' / 'trade_settings_paper.json').read_text()
        with mock.patch.object(registry, 'set_production', side_effect=OSError(13, 'Permission denied')):
            rc, out, _ = self.run_cmd('2026-11-19 21:01', 'promote-due')
        self.assertIn('FAILED: failed while applying the settings', out)
        self.assertEqual((self.main / 'trading' / 'trade_settings_paper.json').read_text(), before)
        self.assertEqual(self.reg()['production'], 'public')

    def test_promote_due_waits_then_runs(self):
        rc, out, _ = self.run_cmd('2026-11-19 21:05', 'promote', 'gamma', '--when', '2026-11-19 21:30')
        self.assertIn('scheduled for 2026-11-19T21:30:00-05:00', out)
        rc, out, _ = self.run_cmd('2026-11-19 21:10', 'promote-due')
        self.assertEqual((rc, out), (0, ''))
        ledger = self.main / 'trading' / 'webull' / 'paper' / '2026-11-19.jsonl'
        ledger.write_text(PLACED)
        rc, out, _ = self.run_cmd('2026-11-19 21:31', 'promote-due')
        self.assertIn('promote gamma waits: the production root still trades', out)
        self.assertEqual(self.reg()['production'], 'public')
        self.assertIn('waiting', promote.load_promotions(str(self.main))[0])
        ledger.unlink()
        rc, out, _ = self.run_cmd('2026-11-19 21:36', 'promote-due')
        self.assertIn('2026-11-19T21:36:00-05:00 production core: public -> gamma', out)
        self.assertEqual(self.reg()['production'], 'gamma')
        rc, out, _ = self.run_cmd('2026-11-19 21:36', 'promotions')
        self.assertRegex(out, r'^done +gamma .* - promoted')

    def test_promote_due_fails_after_an_hour(self):
        self.run_cmd('2026-11-19 21:05', 'promote', 'gamma', '--when', '2026-11-19 21:30')
        (self.main / 'trading' / 'webull' / 'paper' / '2026-11-19.jsonl').write_text(PLACED)
        rc, out, _ = self.run_cmd('2026-11-19 22:31', 'promote-due')
        self.assertIn('promote gamma FAILED: the production root still trades', out)
        self.assertEqual(promote.load_promotions(str(self.main))[0]['status'], 'failed')

    def test_promote_due_skips_while_another_holds_the_lock(self):
        self.run_cmd('2026-11-19 21:05', 'promote', 'gamma', '--when', '2026-11-19 21:30')
        lock = promote.PromotionLock(str(self.main), tries=1)
        self.assertTrue(lock.acquire())
        try:
            rc, out, _ = self.run_cmd('2026-11-19 21:36', 'promote-due')
            self.assertEqual((rc, out), (0, ''))
        finally:
            lock.release()
        self.assertEqual(self.reg()['production'], 'public')

    def test_cpp_check_for_a_cpp_core(self):
        (self.main / 'cores' / 'gamma' / 'core.json').write_text(json.dumps({'name': 'gamma'}))     # runner cpp
        rc, out, err = self.run_cmd('2026-11-19 21:00', 'promote', 'gamma', '--when', 'now')
        self.assertEqual(rc, 2, (out, err))
        self.assertIn('C++ check:', out, err)
        self.assertIn('does not match', err)
        rc, out, err = self.run_cmd('2026-11-19 21:00', 'promote', 'gamma', '--when', 'now', '--skip-cpp-check')
        self.assertEqual(rc, 0, err)


class OtherCommandTests(PromoteCase):
    def test_registry_switch(self):
        (self.main / 'trading' / 'webull' / 'paper' / '2026-11-19.jsonl').write_text(PLACED)
        rc, _, err = self.run_cmd('2026-11-19 21:00', 'registry-switch', 'alpha')
        self.assertEqual(rc, 2)
        self.assertIn('still trades today', err)
        rc, out, _ = self.run_cmd('2026-11-19 21:00', 'registry-switch', 'alpha', '--force', '--note', 'test')
        self.assertEqual(rc, 0)
        self.assertIn('production core: public -> alpha', out)
        self.assertEqual(self.reg()['history'][-1]['note'], 'test')
        self.assertEqual(self.calls(), [])                  # the registry alone
        rc, out, _ = self.run_cmd(None, 'registry-switch', 'alpha')
        self.assertIn('already the production core', out)

    def test_gate_and_paper_files(self):
        rc, out, _ = self.run_cmd(None, 'gate', 'live')
        self.assertEqual((rc, out), (0, ''))
        self.env['OSA_CORE'] = 'alpha'
        rc, out, _ = self.run_cmd(None, 'gate', 'live')
        self.assertEqual(rc, 1)
        self.assertIn('dev core: only the production core trades live', out)
        rc, out, _ = self.run_cmd(None, 'gate', 'paper')
        self.assertEqual(rc, 1)
        self.assertIn("paper account belongs to the production core", out)
        del self.env['OSA_CORE']
        (self.main / 'cores' / 'alpha' / 'trading' / 'trade_settings_paper.json').write_text('{}')
        (self.main / 'cores' / 'alpha' / 'var').mkdir()
        (self.main / 'cores' / 'alpha' / 'var' / 'managers.off').write_text('off')
        rc, out, _ = self.run_cmd(None, 'paper-files')
        self.assertNotIn('/alpha/', out)
        self.assertIn('/gamma/', out)
        rc, out, _ = self.run_cmd(None, 'paper-files', '--include-off')
        self.assertIn('/alpha/', out)

    def test_managers(self):
        rc, out, _ = self.run_cmd(None, 'managers', 'status', 'alpha')
        self.assertEqual(out, 'alpha: on\n')
        rc, out, _ = self.run_cmd(None, 'managers', 'stop', 'alpha')
        self.assertEqual(rc, 0)
        self.assertIn('alpha: managers.off written', out)
        self.assertIn('(tester)', (self.main / 'cores' / 'alpha' / 'var' / 'managers.off').read_text())
        self.assertEqual(self.calls(), ['osa_sip_manager.sh --core alpha stop',
                                        'osa_trader_manager.sh --core alpha --mode virtual stop',
                                        'osa_trader_manager.sh --core alpha --mode paper stop'])
        rc, out, _ = self.run_cmd(None, 'managers', 'status', 'alpha')
        self.assertEqual(out, 'alpha: off (managers.off)\n')
        rc, out, _ = self.run_cmd(None, 'managers', 'start', 'alpha')
        self.assertIn('managers.off removed', out)
        self.assertFalse((self.main / 'cores' / 'alpha' / 'var' / 'managers.off').exists())
        rc, _, err = self.run_cmd(None, 'managers', 'stop', 'public')
        self.assertEqual(rc, 2)
        self.assertIn('is the production core', err)
        rc, _, err = self.run_cmd(None, 'managers', 'stop', 'nosuch')
        self.assertEqual((rc, err.strip()), (2, 'ERROR: no core nosuch'))


if __name__ == '__main__':
    unittest.main()
