# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The node gate in front of the trading commands of the SIP trader CLI (osa_sip/broker/cli.py):
python3 -m unittest tests.test_cli_gate (from python/osa_sip)
"""

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip.broker import cli  # noqa: E402
from osa_sip.broker.base import DryRunBroker  # noqa: E402


class CliGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv, gate):
        asked = []

        def g(command, mode):
            asked.append((command, mode))
            return gate
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli.main([*argv, '--data-dir', self.tmp.name], env={}, gate=g, broker=DryRunBroker(1000.0),
                          bars_loader=lambda symbol: None)
        return rc, out.getvalue(), asked

    def test_refused_trading_commands_stop(self):
        for command in ('cycle', 'fast', 'manual', 'manual-cancel'):
            rc, out, asked = self.run_cli(command, '--mode', 'paper', gate=(False, 'standby'))
            self.assertEqual(rc, 3, command)
            self.assertIn(cli.NOT_THIS_NODE, out)
            self.assertEqual(asked, [(command, 'paper')])

    def test_plain_kill_and_unkill_are_never_gated(self):
        for argv in (('unkill', '--mode', 'paper'), ('kill', '--reason', 'x'), ('unkill',)):
            rc, out, asked = self.run_cli(*argv, gate=(False, 'standby'))
            self.assertEqual(asked, [], argv)
            self.assertNotIn(cli.NOT_THIS_NODE, out)

    def test_flatten_and_mode_kill_refused_without_force(self):
        for argv in (('flatten', '--mode', 'paper'), ('kill', '--mode', 'paper', '--reason', 'x')):
            rc, out, asked = self.run_cli(*argv, gate=(False, 'standby'))
            self.assertEqual(rc, 3, argv)
            self.assertIn(cli.NOT_THIS_NODE, out)
            self.assertIn('--force', out)

    def test_flatten_force_runs(self):
        rc, out, asked = self.run_cli('flatten', '--mode', 'paper', '--force', gate=(False, 'standby'))
        self.assertEqual(rc, 0)
        self.assertIn('forced on a node the gate refused', out)
        self.assertIn('flatten', out)

    def test_manager_child_flatten_runs(self):
        # the manager's children carry OSA_NODE_GATED=1: the real gate lets them through without asking
        ok, why = cli.node_gate('flatten', 'paper', {'OSA_NODE_GATED': '1'})
        self.assertTrue(ok)
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli.main(['flatten', '--mode', 'paper', '--data-dir', self.tmp.name], env={'OSA_NODE_GATED': '1'},
                          gate=lambda c, m: cli.node_gate(c, m, {'OSA_NODE_GATED': '1'}),
                          broker=DryRunBroker(1000.0), bars_loader=lambda symbol: None)
        self.assertEqual(rc, 0)
        self.assertNotIn(cli.NOT_THIS_NODE, out.getvalue())

    def test_dry_run_and_read_only_are_not_gated(self):
        rc, out, asked = self.run_cli('manual-status', '--mode', 'dry_run', gate=(False, 'standby'))
        self.assertEqual(asked, [])
        rc, out, asked = self.run_cli('cycle', '--mode', 'dry_run', gate=(False, 'standby'))
        self.assertEqual(asked, [])
        self.assertNotIn(cli.NOT_THIS_NODE, out)

    def test_allowed_runs(self):
        rc, out, asked = self.run_cli('fast', '--mode', 'paper', gate=(True, ''))
        self.assertEqual(asked, [('fast', 'paper')])
        self.assertNotIn(cli.NOT_THIS_NODE, out)

    def test_manager_children_and_off_switch_skip_the_script(self):
        self.assertEqual(cli.node_gate('cycle', 'paper', {'OSA_NODE_GATED': '1'}), (True, ''))
        self.assertEqual(cli.node_gate('cycle', 'paper', {'DRTRADE_NODE_GATE': 'off'}), (True, ''))

    def test_missing_gate_script_fails_closed_on_a_drcm_node(self):
        """osa_prod mgr_core gate_command: a DRCM node without automate/drtrade_node_gate.sh never runs the jobs
        ("no answer"); a node that is not a DRCM node and has no script runs them (no node gate)."""
        from unittest import mock
        from osa_sip import manager as mgr
        info = Path(self.tmp.name) / 'my_cluster_info.sh'
        repo = Path(self.tmp.name) / 'repo'
        (repo / 'automate').mkdir(parents=True)
        with mock.patch.dict('os.environ', {'OSA_DRCM_CLUSTER_INFO': str(info)}):
            self.assertEqual(mgr.gate_command('auto', str(repo)), [])            # not a DRCM node, no script
            info.write_text('PRIMARY_FILESYSTEMS_HOST=prim\n')
            argv = mgr.gate_command('auto', str(repo))
            self.assertEqual(argv, [str(repo / 'automate' / 'drtrade_node_gate.sh')])
            g = mgr.ask_gate(mgr.GATE_UNASKED, 100.0, argv, lambda a: mgr.run_gate(a, 5), 60, 'job')
            self.assertFalse(g['ok'])
            self.assertIn('no answer', g['reason'])
            self.assertEqual(mgr.gate_command('', str(repo)), [])                 # '' = never asked
            # the trader CLI: the same rule when its own script is missing
            with mock.patch.object(cli.Path, 'exists', return_value=False):
                ok, why = cli.node_gate('cycle', 'paper', {'OSA_DRCM_CLUSTER_INFO': str(info)})
                self.assertFalse(ok)
                self.assertIn('fails closed', why)
                self.assertEqual(cli.node_gate('cycle', 'paper', {'OSA_DRCM_CLUSTER_INFO': str(info) + '.x'}),
                                 (True, ''))


if __name__ == '__main__':
    unittest.main()
