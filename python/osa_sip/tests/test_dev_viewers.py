# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
DEV's read-only viewers and the core engine's folder list and use DEV's cores (12/04/2026), with production's main
root only read. python3 -m unittest tests.test_dev_viewers (from python/osa_sip).

A scratch production main root has its own registry, cores and hold lists (production's: cores DEV does not have);
a scratch $OSA_DEV_DATA has DEV's. Each test takes a snapshot of the main root (every path, its mtime and its sha256)
and checks it is the same after:
  the viewers       cockpit / trades / confidence load_cores (and the validation / regression windows through them),
                    the cockpit's accounts (a dev core's quotes stay the main root's), the journal window's cores and
                    ledgers, the journal scorer's ledgers, the journal export's off switch: DEV's cores only;
                    production (public) is the main root
  trade_status      without --data: DEV's SIP cores and hold lists (with --data: the folder's, as the C++)
  the core engine   osa_devdb.engine_dir / engine.engine_dir / hot_reload.engine_root: DEV's
                    $OSA_DEV_DATA/var/osa_core_engine; the SIP run bridge's params file and model_params' reads
                    (DEV's, else production's read only); the evaluator's state folder
  the SIP spike fit automate/osa_class_cone.sh sip-fit (the SIP manager's sip_spike_fit daily job, 20:20): the
                    model in $OSA_DEV_DATA/var/osa_forecast, an output under the main root refused
No network, no broker, no model.
"""

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

DAY = '2026-12-02'


def snapshot(root: Path) -> dict:
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            p = Path(dirpath) / name
            st = p.lstat()
            out[str(p.relative_to(root))] = (p.is_dir(), st.st_mtime_ns,
                                             '' if p.is_dir() else hashlib.sha256(p.read_bytes()).hexdigest())
    return out


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def ledger(path: Path) -> None:
    write(path, json.dumps({'time': DAY + 'T09:40:00', 'event': 'cycle_ok'}) + '\n')


class DevRoots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.main, self.dev = base / 'osa_data', base / 'osa_public_data'
        m, d = self.main, self.dev
        # production's: its registry, its dev cores (prodonly) and hold lists, its paper ledger, its engine params
        write(m / 'cores/registry.json', json.dumps({'production': 'public', 'cores': {'public': {}, 'prodonly': {}}}))
        write(m / 'cores/prodonly/core.json', json.dumps({'run_mode': 'virtual'}))
        ledger(m / 'cores/prodonly/trading/webull/virtual' / f'{DAY}.jsonl')
        ledger(m / 'trading/webull/paper' / f'{DAY}.jsonl')
        write(m / 'etc/osa_hold_manager/tam.json', json.dumps({'cores': ['main', 'prodhold']}))
        write(m / 'var/osa_core_engine/main/params.json', json.dumps({'version': 7}))
        # DEV's: its registry and one dev core (devonly), off
        write(d / 'cores/registry.json', json.dumps({'production': 'public', 'cores': {'public': {}, 'devonly': {}}}))
        write(d / 'cores/devonly/core.json', json.dumps({'run_mode': 'virtual'}))
        write(d / 'cores/devonly/var/managers.off', 'off\n')
        ledger(d / 'cores/devonly/trading/webull/virtual' / f'{DAY}.jsonl')
        env = {'OSA_DATA': str(m), 'OSAdata': str(m), 'OSA_DEV_DATA': str(d), 'OSAvar': str(m / 'var'),
               'HOME': str(base)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for k in ('OSA_CORE_MAIN_DATA', 'OSA_CORE_ENGINE_DIR', 'OSAetc', 'OSA_CORE', 'OSA_SIP_ENGINE_CORE'):
            os.environ.pop(k, None)
        self.before = snapshot(m)

    def tearDown(self):
        self.tmp.cleanup()

    def assertMainUnchanged(self):
        self.assertEqual(snapshot(self.main), self.before)

    # ---- the viewers ----
    def test_load_cores_of_the_windows(self):
        from osa_sip import cockpit_app, confidence_app, trades_app, trader_flow_app
        main = str(self.main)
        for mod in (cockpit_app, trades_app, trader_flow_app):
            cores = mod.load_cores(main)
            self.assertEqual([c.name for c in cores], ['public', 'devonly'], mod.__name__)
            self.assertEqual(cores[0].root, main)
            self.assertEqual(cores[1].root, str(self.dev / 'cores' / 'devonly'))
        cores = confidence_app.load_cores(main)
        self.assertEqual([(c['name'], c['root']) for c in cores],
                         [('public', main), ('devonly', str(self.dev / 'cores' / 'devonly'))])
        accounts = cockpit_app.find_accounts(main)
        dev = [a for a in accounts if a.core == 'devonly']
        self.assertEqual(len(dev), 1)
        self.assertEqual((dev[0].root, dev[0].main), (str(self.dev / 'cores' / 'devonly'), main))
        self.assertFalse(any(a.core == 'prodonly' for a in accounts))
        self.assertMainUnchanged()

    def test_journal_window_scorer_and_export(self):
        from osa_sip import journal, journal_export, journal_view
        self.assertEqual(journal_view.cores(self.main), [('public', True), ('devonly', False)])
        paths = journal_view.ledger_paths(self.main, 'all', DAY)
        self.assertEqual([a for a, _ in paths], ['paper', 'core:devonly'])
        self.assertEqual(paths[1][1], self.dev / 'cores/devonly/trading/webull/virtual' / f'{DAY}.jsonl')
        self.assertEqual(journal_view.ledger_days(self.main, 'devonly'), [DAY])
        accounts = [a for a, _ in journal.ledgers(self.main, DAY)]
        self.assertIn('core:devonly', accounts)
        self.assertNotIn('core:prodonly', accounts)
        self.assertTrue(journal_export.core_off(self.main, 'devonly'))
        self.assertFalse(journal_export.core_off(self.main, 'prodonly'))
        self.assertMainUnchanged()

    def test_trade_status_lists_devs_cores_without_data(self):
        from osa_sip import trade_status as T
        out = []
        with contextlib.redirect_stderr(io.StringIO()):
            T.run(['--now', DAY + 'T10:00', '--brief'], out)
        text = ''.join(out)
        self.assertIn('* devonly:', text)
        self.assertNotIn('prodonly', text)
        self.assertNotIn('prodhold', text)                 # production's hold list is not DEV's
        out = []
        with contextlib.redirect_stderr(io.StringIO()):
            T.run(['--data', str(self.main), '--now', DAY + 'T10:00', '--brief'], out)
        self.assertIn('* prodonly:', ''.join(out))         # --data: the folder's own (the C++ parity)
        self.assertMainUnchanged()

    # ---- the core engine ----
    def test_engine_folders_are_devs(self):
        from osa_sip import engine, hot_reload, model_params
        from osa_sip.cores import registry
        devdb = registry._devdb()
        eng = self.dev / 'var' / 'osa_core_engine'
        self.assertEqual(devdb.engine_dir(str(self.main / 'var')), eng)
        self.assertEqual(devdb.engine_dir(str(self.dev / 'cores/devonly/var')),
                         self.dev / 'cores/devonly/var/osa_core_engine')       # a dev core's own var is DEV's
        self.assertEqual(engine.engine_dir('main'), eng / 'main')
        self.assertEqual(hot_reload.engine_root(str(self.main)), str(eng))
        # model params: DEV's has none -> production's (read only); then DEV's own (a DEV promotion's)
        self.assertEqual(model_params.params_file('main'), self.main / 'var/osa_core_engine/main/params.json')
        write(eng / 'main' / 'params.json', json.dumps({'version': 9}))
        self.assertEqual(model_params.params_file('main'), eng / 'main' / 'params.json')
        self.assertEqual(model_params.read('main')['version'], 9)
        with mock.patch.dict(os.environ, {'OSA_CORE_ENGINE_DIR': str(self.main / 'var' / 'osa_core_engine')}):
            with self.assertRaises(PermissionError):
                devdb.check_dev_write(engine.engine_dir('x') / 'params.json')
        self.assertMainUnchanged()

    def test_bridge_params_and_evaluator_state(self):
        from osa_sip import engine, osa_core_eval
        from osa_sip.config import Settings
        eng = self.dev / 'var' / 'osa_core_engine'
        b = engine.Bridge.__new__(engine.Bridge)
        b.core = 'devonly'
        b._params_for(Settings())                           # written from the settings: DEV's engine
        self.assertTrue((eng / 'devonly' / 'params.json').exists())
        e = osa_core_eval.Engine('main', str(self.main), str(self.main / 'var'), market='/nonexistent')
        self.assertEqual(e.state, eng / 'main')
        self.assertTrue(e.lock())
        self.assertTrue((eng / 'main' / 'engine.lock').exists())
        e._lock.close()
        with mock.patch.dict(os.environ, {'OSA_CORE_ENGINE_DIR': str(self.main / 'var' / 'osa_core_engine')}):
            with self.assertRaises(PermissionError):           # a state folder outside $OSA_DEV_DATA is refused
                osa_core_eval.Engine('main', str(self.main), str(self.main / 'var'), market='/nonexistent')
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(osa_core_eval.main(['--core', 'main', '--once', '--data', str(self.main)]), 1)
        self.assertMainUnchanged()


    # ---- the SIP manager's sip_spike_fit job ----
    def test_sip_spike_fit_writes_devs_root(self):
        import subprocess
        from osa_sip import manager
        job = [j for j in manager.DEFAULT_CONFIG['daily_jobs'] if j['name'] == 'sip_spike_fit']
        self.assertEqual(job, [{'name': 'sip_spike_fit', 'at': '20:20', 'script': '{repo}/automate/osa_class_cone.sh',
                                'args': ['sip-fit'], 'timeout_sec': 1800}])
        repo = HERE.parents[2]
        env = {k: v for k, v in os.environ.items() if not k.startswith(('OSA', 'PYTHON'))}
        env.update(HOME=os.environ['HOME'], OSAdata=str(self.main), OSA_DEV_DATA=str(self.dev), TZ='America/New_York')
        # the main root's folders the shared environment script makes (as on a node), then the snapshot
        subprocess.run(['bash', '-c', 'source "$1" > /dev/null', '-', str(repo / 'bash/env/set_vars.sh')], env=env,
                       check=True)
        before = snapshot(self.main)
        r = subprocess.run([str(repo / 'automate/osa_class_cone.sh'), 'sip-fit'], env=env, capture_output=True,
                           text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        model = self.dev / 'var/osa_forecast/spike_model.json'
        self.assertEqual(json.loads(r.stdout)['spike_model'], str(model))
        self.assertEqual(json.loads(model.read_text())['class'], 'SIP')
        self.assertEqual(snapshot(self.main), before)
        r = subprocess.run(['python3', '-I', str(repo / 'python/osa_forecast_classes/spike_fit.py'), '--data',
                            str(self.main), '--out', str(self.main / 'var/osa_forecast/spike_model.json')], env=env,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 1)
        self.assertIn('a DEV twin writes only under', r.stderr)
        self.assertEqual(snapshot(self.main), before)


if __name__ == '__main__':
    unittest.main()
