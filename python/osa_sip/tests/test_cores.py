# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP core layer (osa_sip/cores): the registry, manifests, data roots, the live and paper gates, promotion and
the Public core: python3 -m unittest tests.test_cores (from python/osa_sip)
"""

import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ['OSA_DRCM_NODE_FILE'] = '/nonexistent/drcm_node'     # not a DRCM node (there a missing gate fails closed)

from osa_sip import config, signals  # noqa: E402
from osa_sip.broker import apis, cli as trader_cli  # noqa: E402
from osa_sip.broker.base import DryRunBroker  # noqa: E402
from osa_sip.broker.settings import TradeConfigError, TradePaths, check_mode  # noqa: E402
from osa_sip.cli import core_argv  # noqa: E402
from osa_sip.cores import base, registry  # noqa: E402
from osa_sip.cores.public import Public  # noqa: E402

REPO = HERE.parents[2]
WEEKDAY = datetime.datetime(2026, 10, 30, 10, 0)       # a Friday, inside the trading day
EVENING = datetime.datetime(2026, 10, 30, 21, 0)
SATURDAY = datetime.datetime(2026, 10, 31, 11, 0)


class live_enabled:
    """Every root's live switch reads "on" for one test (the switch ships off; broker/live_switch.py)."""

    def __enter__(self):
        from unittest import mock
        self.p = mock.patch('osa_sip.broker.live_switch.level', return_value='on')
        self.p.start()

    def __exit__(self, *exc):
        self.p.stop()


class CoreTestCase(unittest.TestCase):
    """main: production's data root (read only for DEV); home: DEV's data root ($OSA_DEV_DATA), where DEV's registry
    and dev cores are (12/04/2026)."""

    def setUp(self):
        from unittest import mock
        self.tmp = tempfile.TemporaryDirectory()
        self.main = os.path.realpath(self.tmp.name)
        self.devtmp = tempfile.TemporaryDirectory()
        self.home = os.path.realpath(self.devtmp.name)
        self.addCleanup(self.devtmp.cleanup)
        patcher = mock.patch.dict(os.environ, {'OSA_DEV_DATA': self.home})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.env = {'OSA_DATA': self.main, 'OSA_DEV_DATA': self.home}

    def tearDown(self):
        self.tmp.cleanup()

    def write_registry(self, production='public', cores=('public', 'personal'), manifests=None):
        os.makedirs(os.path.join(self.home, 'cores'), exist_ok=True)
        reg = {'version': 1, 'production': production, 'cores': {c: {'owner': ''} for c in cores}}
        Path(self.home, 'cores', 'registry.json').write_text(json.dumps(reg))
        for name, m in (manifests or {}).items():
            os.makedirs(os.path.join(self.home, 'cores', name), exist_ok=True)
            Path(self.home, 'cores', name, 'core.json').write_text(json.dumps(m))


class RegistryAbsentTests(CoreTestCase):
    """No registry.json: one core, public, production, today's paths - and nothing changes."""

    def test_production_public_on_main_root(self):
        core = registry.resolve(None, self.env)
        self.assertEqual((core.name, core.role, core.root), ('public', 'production', self.main))
        self.assertTrue(core.on_main_root)
        self.assertEqual(core.manifest['run_mode'], 'paper')
        self.assertEqual(core.manifest['sip_settings'], [])
        self.assertEqual(registry.resolve('public', self.env).root, self.main)

    def test_activate_leaves_the_environment_alone(self):
        env = dict(self.env, OSAvar='/somewhere/var')
        before = dict(env)
        for name in (None, 'public'):
            core = registry.activate(name, env)
            self.assertTrue(core.production)
            self.assertEqual(env, before)
        self.assertEqual(registry.core_env(core), {})
        self.assertEqual(os.listdir(self.main), [])          # nothing created

    def test_paths_are_todays(self):
        core, root = registry.data_root(None, default='TODAY', env=dict(self.env))
        self.assertEqual(root, 'TODAY')
        paths = config.Paths(Path(core.root))
        self.assertEqual(paths.sip, Path(self.main) / 'screeners' / 'sip')
        tp = TradePaths(Path(core.root))
        self.assertEqual(tp.settings_file, Path(self.main) / 'trading' / 'trade_settings.json')
        self.assertEqual(tp.ledger_file('paper', datetime.date(2026, 10, 30)),
                         Path(self.main) / 'trading' / 'webull' / 'paper' / '2026-10-30.jsonl')

    def test_analyzer_options_unchanged(self):
        old = os.environ.copy()
        try:
            os.environ['OSA_DATA'] = self.main
            os.environ.pop('OSA_CORE', None)
            os.environ.pop('OSA_CORE_MAIN_DATA', None)
            argv = ['--source', 'none', 'AAPL']
            out, core = core_argv(argv)
            self.assertEqual(out, argv)
            self.assertTrue(core.production)
            self.assertEqual(os.environ.get('OSA_DATA'), self.main)
        finally:
            os.environ.clear()
            os.environ.update(old)

    def test_env_command_prints_nothing_for_production(self):
        out = io.StringIO()
        self.assertEqual(registry.main(['env'], env=dict(self.env), out=out), 0)
        self.assertEqual(out.getvalue(), '')

    def test_api_names_match_the_broker_package(self):
        self.assertEqual(registry.API_NAMES, apis.API_NAMES)


class DevCoreTests(CoreTestCase):
    def setUp(self):
        super().setUp()
        self.write_registry(manifests={'personal': {'owner': 'personal', 'sip_settings': ['--candidates', '30']}})
        self.dev = os.path.join(self.home, 'cores', 'personal')

    def test_dev_core_paths(self):
        core = registry.resolve('personal', self.env)
        self.assertEqual((core.role, core.root), ('dev', self.dev))
        self.assertFalse(core.on_main_root)
        self.assertEqual(core.manifest['run_mode'], 'virtual')
        self.assertEqual(core.manifest['data_mode'], 'shadow')
        self.assertEqual(config.Paths(Path(core.root)).sip, Path(self.dev) / 'screeners' / 'sip')
        self.assertEqual(TradePaths(Path(core.root)).mode_settings_file('paper'),
                         Path(self.dev) / 'trading' / 'trade_settings_paper.json')
        self.assertEqual(TradePaths(Path(core.root), 'alpaca').ledger_file('paper', datetime.date(2026, 10, 30)),
                         Path(self.dev) / 'trading' / 'alpaca' / 'paper' / '2026-10-30.jsonl')

    def test_activate_points_the_environment_at_the_core(self):
        env = dict(self.env)
        core = registry.activate('personal', env)
        self.assertEqual(env['OSA_DATA'], self.dev)
        self.assertEqual(env['OSAdata'], self.dev)
        self.assertEqual(env['OSAvar'], os.path.join(self.dev, 'var'))
        self.assertEqual(env['OSAlogs'], os.path.join(self.dev, 'logs'))
        self.assertEqual(env['OSA_SIP_MANAGER_DIR'], os.path.join(self.dev, 'var', 'osa_sip_manager'))
        self.assertEqual(env['OSA_TRADER_MANAGER_DIR'], os.path.join(self.dev, 'var', 'osa_sip_trader_manager'))
        self.assertEqual(env['OSA_UPLOAD'], '0')
        self.assertEqual(env['OSA_CORE_MAIN_DATA'], self.main)
        self.assertTrue(os.path.isdir(os.path.join(self.dev, 'var')))
        # a child (a manager's run) resolves the same root again, never cores/personal/cores/personal
        child = dict(env)
        again = registry.activate(None, child)
        self.assertEqual((again.name, again.root), ('personal', self.dev))
        self.assertEqual(child, env)
        self.assertEqual(core.root, again.root)

    def test_osa_core_selects(self):
        self.assertEqual(registry.resolve(None, dict(self.env, OSA_CORE='personal')).root, self.dev)
        self.assertEqual(registry.resolve('public', dict(self.env, OSA_CORE='personal')).root, self.main)

    def test_sip_settings_come_first(self):
        old = os.environ.copy()
        try:
            os.environ['OSA_DATA'] = self.main
            os.environ.pop('OSA_CORE', None)
            os.environ.pop('OSA_CORE_MAIN_DATA', None)
            out, core = core_argv(['--core', 'personal', '--candidates', '10'])
            self.assertEqual(out, ['--candidates', '30', '--core', 'personal', '--candidates', '10'])
            self.assertEqual(os.environ['OSA_DATA'], self.dev)
            self.assertEqual(config.default_data_dir(), Path(self.dev))
        finally:
            os.environ.clear()
            os.environ.update(old)

    def test_list_sizes_per_core(self):
        self.write_registry(manifests={'personal': {'sip_settings': ['--candidates', '30'],
                                                 'lists': {'daytrade_top': 5, 'short_top': 5}}})
        core = registry.resolve('personal', self.env)
        self.assertEqual(registry.analyzer_options(core.manifest),
                         ['--candidates', '30', '--daytrade-top', '5', '--short-top', '5'])
        self.assertEqual(registry.analyzer_options(registry.resolve(None, self.env).manifest), [])
        for bad in ({'daytrade_top': 0}, {'top': 5}, {'short_top': '5'}, {'daytrade_top': True}):
            self.write_registry(manifests={'personal': {'lists': bad}})
            with self.assertRaises(registry.CoreError, msg=bad):
                registry.resolve('personal', self.env)

    def test_unknown_core_and_bad_names(self):
        with self.assertRaises(registry.CoreError):
            registry.resolve('nosuch', self.env)
        for bad in ('Personal', '../x', 'cores', '', 'a' * 40):
            with self.assertRaises(registry.CoreError):
                registry.check_name(bad)

    def test_bad_registry_is_refused(self):
        self.write_registry(production='nosuch')
        with self.assertRaises(registry.CoreError):
            registry.resolve(None, self.env)

    def test_manifest_checks(self):
        cases = [{'run_mode': 'live'}, {'run_mode': 'fast'}, {'data_mode': 'x'}, {'surprise': 1},
                 {'sip_settings': '--top 5'}, {'sip_settings': ['--data-dir', '/tmp']}, {'stages': {'nope': {}}},
                 {'broker_profiles': ['robinhood']}, {'name': 'other'}]
        for m in cases:
            self.write_registry(manifests={'personal': m})
            with self.assertRaises(registry.CoreError, msg=m):
                registry.resolve('personal', self.env)
        # production may run live (the code gates still apply)
        self.write_registry(production='personal', manifests={'personal': {'run_mode': 'live'}})
        self.assertEqual(registry.resolve(None, self.env).manifest['run_mode'], 'live')

    def test_shell_env_is_idempotent(self):
        """osa_core_env.sh: no core leaves the environment alone; a dev core exports its root."""
        script = REPO / 'automate' / 'osa_core_env.sh'
        base_env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'OSA_DATA': self.main, 'OSAdata': self.main,
                    'OSA_DEV_DATA': self.home, 'OSA_PYTHON_HOME': str(REPO / 'python'),
                    'OSA_MANAGER_PYTHON': sys.executable}
        show = 'echo "$OSA_DATA|$OSAvar|${OSA_UPLOAD:-unset}|${OSA_CORE:-none}"'

        def run(args, extra=None):
            cmd = f'source {script} {args} || exit 64; {show}'
            r = subprocess.run(['bash', '-c', cmd], env=dict(base_env, **(extra or {})), capture_output=True, text=True)
            return r.returncode, r.stdout.strip()

        self.assertEqual(run('--mode paper'), (0, f'{self.main}||unset|none'))
        self.assertEqual(run('--core public'), (0, f'{self.main}||unset|none'))
        self.assertEqual(run('cycle --core=personal'), (0, f'{self.dev}|{self.dev}/var|0|personal'))
        rc, out = run('', {'OSA_CORE': 'personal'})
        self.assertEqual(out, f'{self.dev}|{self.dev}/var|0|personal')
        # a child of a dev core's manager: its environment already points at the core
        child = {'OSA_CORE': 'personal', 'OSA_CORE_MAIN_DATA': self.main, 'OSA_DATA': self.dev, 'OSAdata': self.dev}
        self.assertEqual(run('', child), (0, f'{self.dev}|{self.dev}/var|0|personal'))
        self.assertEqual(run('--core nosuch')[0], 64)
        self.assertEqual(run('--core')[0], 64)


class GateTests(CoreTestCase):
    def setUp(self):
        super().setUp()
        self.write_registry()

    def test_live_refused_for_a_dev_core(self):
        env = dict(self.env, OSA_CORE='personal', OSA_WEBULL_LIVE='yes')
        with live_enabled():
            with self.assertRaisesRegex(TradeConfigError, 'dev core'):
                check_mode('live', env, data_dir=os.path.join(self.home, 'cores', 'personal'))
            # production on the main root passes; production pointed at another root does not
            check_mode('live', dict(self.env, OSA_WEBULL_LIVE='yes'), data_dir=self.main)
            with self.assertRaisesRegex(TradeConfigError, 'not the main data root'):
                check_mode('live', dict(self.env, OSA_WEBULL_LIVE='yes'), data_dir=os.path.join(self.main, 'x'))
            # a dev core's root given as the data directory itself (no registry there) is still refused
            dev = os.path.join(self.home, 'cores', 'personal')
            os.makedirs(dev, exist_ok=True)
            with self.assertRaisesRegex(TradeConfigError, "dev core's root"):
                check_mode('live', {'OSA_DATA': dev, 'OSA_WEBULL_LIVE': 'yes'}, data_dir=dev)
        # the live switch off still refuses first, for every core
        with self.assertRaisesRegex(TradeConfigError, 'live switch of webull is off'):
            check_mode('live', dict(self.env, OSA_WEBULL_LIVE='yes'), data_dir=self.main)

    def test_live_refused_after_promotion_moves_production(self):
        registry.set_production(self.main, 'personal', now=SATURDAY, open_check=lambda root, day: [])
        with live_enabled():
            with self.assertRaisesRegex(TradeConfigError, 'dev core'):
                check_mode('live', dict(self.env, OSA_CORE='public', OSA_WEBULL_LIVE='yes'), data_dir=self.main)
            check_mode('live', dict(self.env, OSA_WEBULL_LIVE='yes'), data_dir=self.main)

    def test_paper_only_for_production_or_its_own_account(self):
        check_mode('paper', dict(self.env))
        check_mode('dry_run', dict(self.env, OSA_CORE='personal'))
        with self.assertRaisesRegex(TradeConfigError, 'paper account belongs to the production core'):
            check_mode('paper', dict(self.env, OSA_CORE='personal'))
        self.write_registry(manifests={'personal': {'run_mode': 'paper',
                                                 'broker_accounts': {'webull': {'account_id': 'OWN1'}}}})
        check_mode('paper', dict(self.env, OSA_CORE='personal'))

    def test_trader_cli_refuses_a_dev_core_on_the_broker(self):
        def run(*argv):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = trader_cli.main(list(argv), env=dict(self.env), gate=lambda c, m: (True, ''),
                                     broker=DryRunBroker(1000.0), bars_loader=lambda s: None)
            return rc, out.getvalue()
        for argv in (('check', '--mode', 'paper'), ('cycle', '--mode', 'paper'), ('status', '--mode', 'live'),
                     ('kill', '--mode', 'paper')):
            rc, out = run(*argv, '--core', 'personal')
            self.assertEqual(rc, 2, argv)
            self.assertIn('ERROR', out)
        self.assertFalse(os.path.exists(os.path.join(self.home, 'cores', 'personal', 'trading', 'webull', 'paper')))
        rc, out = run('goal', '--mode', 'dry_run', '--core', 'personal')
        self.assertEqual(rc, 0, out)
        self.assertTrue(os.path.isdir(os.path.join(self.home, 'cores', 'personal', 'trading', 'webull', 'dry_run')))
        self.assertFalse(os.path.exists(os.path.join(self.main, 'trading')))
        rc, out = run('check', '--mode', 'paper', '--core', 'nosuch')
        self.assertEqual(rc, 2)


class PromoteTests(CoreTestCase):
    def setUp(self):
        super().setUp()
        self.write_registry()
        self.nothing_open = lambda root, day: []

    def production(self):
        return registry.load_registry(self.main)['production']

    def test_refused_inside_the_trading_day(self):
        for now in (WEEKDAY, datetime.datetime(2026, 10, 30, 4, 0), datetime.datetime(2026, 10, 30, 19, 59)):
            with self.assertRaisesRegex(registry.CoreError, 'inside the trading day'):
                registry.set_production(self.main, 'personal', now=now, open_check=self.nothing_open)
        self.assertEqual(self.production(), 'public')

    def test_allowed_evenings_nights_and_weekends(self):
        for now in (EVENING, datetime.datetime(2026, 10, 30, 3, 59), SATURDAY):
            self.write_registry()
            old, messages = registry.set_production(self.main, 'personal', now=now, open_check=self.nothing_open)
            self.assertEqual((old, self.production()), ('public', 'personal'))
        reg = registry.load_registry(self.main)
        self.assertEqual(reg['history'][-1]['to'], 'personal')
        self.assertFalse(reg['history'][-1]['forced'])

    def test_force_overrides_the_window(self):
        old, messages = registry.set_production(self.main, 'personal', now=WEEKDAY, force=True,
                                                open_check=self.nothing_open)
        self.assertEqual(self.production(), 'personal')
        self.assertTrue(any(m.startswith('forced') for m in messages))
        self.assertTrue(registry.load_registry(self.main)['history'][-1]['forced'])

    def test_refused_with_open_positions(self):
        held = lambda root, day: [('webull', 'paper', 'holds IOVA 100')]   # noqa: E731
        with self.assertRaisesRegex(registry.CoreError, 'IOVA'):
            registry.set_production(self.main, 'personal', now=SATURDAY, open_check=held)
        self.assertEqual(self.production(), 'public')
        registry.set_production(self.main, 'personal', now=SATURDAY, force=True, open_check=held)
        self.assertEqual(self.production(), 'personal')

    def test_open_trading_reads_todays_ledgers(self):
        from osa_sip.broker.ledger import Ledger
        day = datetime.date(2026, 10, 30)
        self.assertEqual(registry.open_trading(self.main, day), [])
        path = Path(TradePaths(Path(self.main)).ledger_file('paper', day))
        path.parent.mkdir(parents=True)
        Ledger(path).append('placed', order_id='o1', intent={
            'ticker': 'IOVA', 'client_order_id': 'c1', 'side': 'BUY', 'purpose': 'entry', 'order_type': 'LIMIT',
            'quantity': 10, 'limit_price': 5.0})
        found = registry.open_trading(self.main, day)
        self.assertEqual([(a, m) for a, m, _ in found], [('webull', 'paper')])
        self.assertIn('working', found[0][2])

    def test_unknown_and_same_core(self):
        with self.assertRaises(registry.CoreError):
            registry.set_production(self.main, 'nosuch', now=SATURDAY, open_check=self.nothing_open)
        old, messages = registry.set_production(self.main, 'public', now=WEEKDAY, open_check=self.nothing_open)
        self.assertIn('already', messages[0])

    def test_dev_core_with_live_manifest_cannot_be_registered(self):
        self.write_registry(manifests={'personal': {'run_mode': 'live'}})
        with self.assertRaises(registry.CoreError):
            registry.resolve('personal', self.env)


class ManagerCase(CoreTestCase):
    def setUp(self):
        super().setUp()
        import fcntl
        from osa_sip import manager as m
        self.m, self.fcntl = m, fcntl
        self.write_registry()
        self.dev = os.path.join(self.home, 'cores', 'personal')
        self.old = os.environ.copy()
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(self.old)))
        for k in ('OSA_CORE', 'OSA_CORE_MAIN_DATA', 'OSA_SIP_MANAGER_DIR', 'OSAvar'):
            os.environ.pop(k, None)
        os.environ['OSA_DATA'] = self.main

    def make(self, data_dir, name):
        files = self.m.Files(os.path.join(self.main, 'mgr_' + name))
        files.create()
        return self.m.Manager(files, data_dir=data_dir, repo=self.main, auth_file='', log_dir=self.main)

    def hold_production_lock(self):
        lock_dir = os.path.join(self.main, 'screeners', 'sip')
        os.makedirs(lock_dir, exist_ok=True)
        handle = open(os.path.join(lock_dir, '.osa_sip.lock'), 'a+')
        self.fcntl.flock(handle.fileno(), self.fcntl.LOCK_EX | self.fcntl.LOCK_NB)
        handle.write(str(os.getpid()))
        handle.flush()
        self.addCleanup(handle.close)



class DevManagerTests(ManagerCase):
    """A dev core's SIP manager (independent data) gives way to production and only ever sees (and stops) its own
    core's runs."""

    def setUp(self):
        super().setUp()
        self.write_registry(manifests={'personal': {'data_mode': 'independent'}})

    def test_production_manager_never_yields(self):
        prod = self.make(self.main, 'prod')
        self.assertIsNone(prod.production_root)
        self.hold_production_lock()
        self.assertEqual(prod.production_busy(time.time()), '')

    def test_dev_manager_gives_way_and_ignores_production_runs(self):
        registry.activate('personal')
        self.assertEqual(self.m.default_root(), os.path.join(self.dev, 'var', 'osa_sip_manager'))
        dev = self.make(self.dev, 'dev')
        self.assertEqual(os.path.realpath(dev.production_root), self.main)
        quiet = time.mktime(datetime.datetime(2026, 10, 30, 11, 0).timetuple())
        self.assertEqual(dev.production_busy(quiet), '')
        for hhmm in ('09:21', '09:30', '09:34', '15:55'):
            t = time.mktime(datetime.datetime.combine(datetime.date(2026, 10, 30),
                                                      datetime.time(*map(int, hhmm.split(':')))).timetuple())
            self.assertIn('production', dev.production_busy(t), hhmm)
        self.hold_production_lock()
        self.assertIn('running', dev.production_busy(quiet))
        # production's run lock is not the dev core's: it is never followed (so never stopped) as its own
        dev.follow_external()
        self.assertIsNone(dev.view.running)
        self.assertIsNone(self.m.sip_lock_holder(self.dev))

    def test_dev_manager_does_not_launch_while_production_runs(self):
        registry.activate('personal')
        dev = self.make(self.dev, 'dev')
        self.hold_production_lock()
        launched = []
        dev.launch = lambda now, d: launched.append(d)
        dev.planner.decide = lambda now, view: types.SimpleNamespace(action='start', reason='test', profile='full', kind='cadence', mark=None)
        dev.tick(time.time())
        self.assertEqual(launched, [])
        self.assertIn('running', dev.yielding)


class ShadowManagerTests(ManagerCase):
    def snapshot(self, stamp, ready=True):
        folder = os.path.join(self.main, 'screeners', 'sip', 'reports', 'archive', 'inputs', stamp)
        os.makedirs(folder, exist_ok=True)
        if ready:
            Path(folder, 'READY').write_text(stamp)
        return folder

    def test_shadow_core_runs_each_new_snapshot_once(self):
        registry.activate('personal')
        dev = self.make(self.dev, 'dev')
        self.assertTrue(dev.shadow)
        now = time.time()
        self.assertEqual(dev.shadow_decision(now).action, 'idle')
        self.snapshot('20261030_093000')
        self.snapshot('20261030_093500')
        self.snapshot('20261030_094000', ready=False)          # still being written
        d = dev.shadow_decision(now)
        self.assertEqual((d.action, d.kind), ('start', 'shadow'))
        self.assertIn('093500', d.reason)                       # the newest complete one; 9:30 is skipped
        started = []
        dev.launch = lambda now, d: (started.append(dev.command(d.profile, ('--snapshot', dev.shadow_next))),
                                     setattr(dev, 'shadowed', dev.shadow_next))
        dev.tick(now)
        self.assertEqual(len(started), 1)
        self.assertEqual(started[0][-2:], ['--snapshot', '20261030_093500'])
        self.assertEqual(dev.shadow_decision(now).action, 'idle')
        # a shadow run waits only for production's run lock, not the anchor windows
        anchor = time.mktime(datetime.datetime(2026, 10, 30, 9, 31).timetuple())
        self.assertEqual(dev.production_busy(anchor), '')
        self.hold_production_lock()
        self.assertIn('running', dev.production_busy(anchor))

    def test_independent_core_keeps_its_cadence(self):
        self.write_registry(manifests={'personal': {'data_mode': 'independent'}})
        registry.activate('personal')
        self.assertFalse(self.make(self.dev, 'dev').shadow)


class PaperSettingsFilesTests(unittest.TestCase):
    def test_a_core_turned_off_is_left_out(self):
        from osa_sip.cores import registry
        from unittest import mock
        with tempfile.TemporaryDirectory() as main, tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {'OSA_DEV_DATA': home}):
            prod_main, main = main, home            # the dev cores are DEV's ($OSA_DEV_DATA/cores)
            for c in ('personal', 'claude_ai'):
                os.makedirs(os.path.join(main, 'cores', c, 'trading'))
                Path(main, 'cores', c, 'trading', 'trade_settings_paper.json').write_text('{}')
            os.makedirs(os.path.join(main, 'cores', 'claude_ai', 'var'))
            Path(main, 'cores', 'claude_ai', 'var', 'managers.off').write_text('x')
            files = registry.paper_settings_files(prod_main)
            self.assertEqual(files, [os.path.join(prod_main, 'trading', 'trade_settings_paper.json'),
                                     os.path.join(main, 'cores', 'personal', 'trading', 'trade_settings_paper.json')])
            self.assertNotIn('claude_ai', ' '.join(registry.paper_settings_files(prod_main)))
            self.assertIn('claude_ai', ' '.join(registry.paper_settings_files(prod_main, include_off=True)))


class DevCoresSupervisionTests(ManagerCase):
    """The production SIP manager and paper trader manager keep the dev cores' managers running."""

    def setUp(self):
        super().setUp()
        self.write_registry(cores=('public', 'personal', 'other'),
                            manifests={'personal': {'node': 'here'}, 'other': {'node': 'here.example.com'}})

    def test_starts_missing_dev_managers_only(self):
        calls = []
        dc = self.m.DevCores('sip', '/repo', self.main, interval=60, runner=lambda argv, env: calls.append((argv, env)),
                             node='here')
        dc.running = lambda var_dir: var_dir.endswith(os.path.join('other', 'var', 'osa_sip_manager'))
        self.assertEqual(dc.tick(1000.0, self.main), ['personal'])
        argv, env = calls[0]
        self.assertEqual(argv, ['/repo/automate/osa_sip_manager.sh', '--core', 'personal', 'ensure'])
        self.assertEqual((env['OSA_CORE'], env['OSA_DATA']), ('personal', self.main))
        self.assertEqual(dc.tick(1030.0, self.main), [])            # within the interval
        # a dev core stopped by hand stays stopped
        os.makedirs(os.path.join(self.home, 'cores', 'personal', 'var'), exist_ok=True)
        Path(self.home, 'cores', 'personal', 'var', 'managers.off').write_text('x')
        self.assertEqual(dc.tick(1100.0, self.main), [])
        trader = self.m.DevCores('trader', '/repo', self.main, runner=lambda argv, env: calls.append((argv, env)),
                                 node='here')
        trader.running = lambda var_dir: False
        self.assertEqual(trader.tick(1000.0, self.main), ['other'])
        self.assertEqual(calls[-1][0], ['/repo/automate/osa_trader_manager.sh', '--core', 'other', '--mode',
                                        'virtual', 'ensure'])

    def test_ai_dev_core_manager_gets_its_agent_key_only(self):
        """12/11 D3: the manager holds the AI keys privately (ai_keys.take); an AI dev core's own manager gets its
        agent's one key, a rule-based dev core's manager none; the key gate reads the private copy. Made-up values."""
        from unittest import mock
        from osa_sip import ai_keys
        self.write_registry(cores=('public', 'personal', 'other'),
                            manifests={'personal': {'node': 'here', 'agent': {'enabled': True}},
                                       'other': {'node': 'here'}})
        calls = []
        dc = self.m.DevCores('sip', '/repo', self.main, interval=0, runner=lambda argv, env: calls.append((argv, env)),
                             node='here')
        dc.running = lambda var_dir: False
        env = {k: v for k, v in os.environ.items() if k not in ai_keys.DEFAULT_NAMES}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.dict(ai_keys._held, {}, clear=True):
            self.assertEqual(dc.tick(1000.0, self.main), ['other'])     # no key held: the AI core is not started
            ai_keys._held.update(ANTHROPIC_API_KEY='FAKE-ANTHROPIC-0000', GEMINI_API_KEY='FAKE-GEMINI-0000')
            calls.clear()
            self.assertEqual(sorted(dc.tick(2000.0, self.main)), ['other', 'personal'])
            self.assertNotIn('ANTHROPIC_API_KEY', os.environ)
        by = {argv[2]: e for argv, e in calls}
        self.assertEqual(by['personal'].get('ANTHROPIC_API_KEY'), 'FAKE-ANTHROPIC-0000')
        self.assertNotIn('GEMINI_API_KEY', by['personal'])
        for k in ai_keys.DEFAULT_NAMES:
            self.assertNotIn(k, by['other'])

    def test_only_on_the_cores_node(self):
        """After a failover the standby's production managers never start dev cores (their node is elsewhere);
        a core.json without a node never starts anywhere."""
        self.write_registry(cores=('public', 'personal', 'other', 'nowhere'),
                            manifests={'personal': {'node': 'primary-host'}, 'other': {'node': 'here'}})
        started = []
        standby = self.m.DevCores('sip', '/repo', self.main, runner=lambda a, e: started.append(a[2]), node='ip-172-31')
        standby.running = lambda var_dir: False
        with self.assertLogs('osa_sip.manager', 'INFO') as logs:
            self.assertEqual(standby.tick(1000.0, self.main), [])
        self.assertEqual(len([m for m in logs.output if 'not started' in m]), 3)
        with self.assertNoLogs('osa_sip.manager', 'INFO'):
            standby.tick(2000.0, self.main)                     # logged once
        primary = self.m.DevCores('sip', '/repo', self.main, runner=lambda a, e: started.append(a[2]),
                                  node='primary-host')
        primary.running = lambda var_dir: False
        self.assertEqual(primary.tick(1000.0, self.main), ['personal'])
        self.assertEqual(started, ['personal'])

    def test_active_node_follows_the_production_manager(self):
        """11/29 (DEV twin of osa_prod 29a902d): "node": "active" runs wherever the production manager runs (either
        node); another host's name still never starts here."""
        self.write_registry(cores=('public', 'act', 'away'),
                            manifests={'act': {'node': 'active'}, 'away': {'node': 'elsewhere'}})
        for here in ('primary-host', 'backup-host'):
            started = []
            dc = self.m.DevCores('sip', '/repo', self.main, runner=lambda a, e: started.append(a[2]), node=here)
            dc.running = lambda var_dir: False
            with self.assertLogs('osa_sip.manager', 'INFO') as logs:
                self.assertEqual(dc.tick(1000.0, self.main), ['act'])
            self.assertEqual(started, ['act'])
            self.assertEqual([m for m in logs.output if 'not started' in m],
                             [f"INFO:osa_sip.manager:dev core away: not started on {here} (its node is elsewhere)"])

    def test_ai_core_needs_an_api_key(self):
        """design rule 11/02: an AI core (agent enabled, claude_ai) does not run unless an API key is configured
        (ANTHROPIC_API_KEY from the encrypted secrets store; 12/10/2026: a plaintext key file is refused); the key is
        never logged."""
        from unittest import mock
        from osa_sip.cores import registry
        self.write_registry(cores=('public', 'claude_ai', 'personal'),
                            manifests={'claude_ai': {'node': 'here', 'agent': {'enabled': True, 'backend': 'claude_code'}},
                                       'personal': {'node': 'here'}})
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        nokey = Path(tmp.name) / 'none'
        started = []
        dc = self.m.DevCores('sip', '/repo', self.main, runner=lambda a, e: started.append(a[2]), node='here')
        dc.running = lambda var_dir: False
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('ANTHROPIC_API_KEY', None)
            with mock.patch('osa_sip.cores.agent_runner.KEY_FILE', nokey), \
                    mock.patch('osa_sip.cores.agent_runner.api_key.__defaults__', (None, nokey)):
                with self.assertLogs('osa_sip.manager', 'INFO') as logs:
                    self.assertEqual(dc.tick(1000.0, self.main), ['personal'])
                self.assertTrue(any('claude_ai' in m and 'no API key' in m for m in logs.output))
                self.assertEqual(registry.key_gate({'agent': {'enabled': True}}, env={}, key_file=nokey), 'no API key')
            key = Path(tmp.name) / 'anthropic_api_key'
            key.write_text('sk-test-not-real')
            key.chmod(0o600)
            # 12/10/2026: a plaintext key file is refused (names the migration), even with the key in the environment
            self.assertTrue(registry.key_gate({'agent': {'enabled': True}}, env={}, key_file=key)
                            .startswith('plaintext key file refused (old key file): '))
            self.assertTrue(registry.key_gate({'agent': {'enabled': True}}, env={'ANTHROPIC_API_KEY': 'x'}, key_file=key)
                            .startswith('plaintext key file refused'))
            self.assertEqual(registry.key_gate({'agent': {'enabled': True}}, env={'ANTHROPIC_API_KEY': 'x'},
                                               key_file=nokey), '')
            self.assertEqual(registry.key_gate({'agent': {}}, env={}, key_file=nokey), '')      # not an AI core
            os.environ['ANTHROPIC_API_KEY'] = 'sk-test-not-real'          # the key from the store's environment
            with mock.patch('osa_sip.cores.agent_runner.KEY_FILE', nokey), \
                    mock.patch('osa_sip.cores.agent_runner.api_key.__defaults__', (None, nokey)):
                dc2 = self.m.DevCores('sip', '/repo', self.main, runner=lambda a, e: started.append(a[2]), node='here')
                dc2.running = lambda var_dir: False
                self.assertEqual(dc2.tick(1000.0, self.main), ['claude_ai', 'personal'])     # with a key: as before
                Path(self.home, 'cores', 'claude_ai', 'var').mkdir(parents=True, exist_ok=True)
                Path(self.home, 'cores', 'claude_ai', 'var', 'managers.off').write_text('x')
                dc3 = self.m.DevCores('sip', '/repo', self.main, runner=lambda a, e: started.append(a[2]), node='here')
                dc3.running = lambda var_dir: False
                self.assertEqual(dc3.tick(1000.0, self.main), ['personal'])                  # still managers.off

    def test_a_skip_is_logged_once_not_every_minute(self):
        """11/23/2026: osa_sip_manager.log had the same "dev core ...: not started" line every minute: the skip was
        forgotten right after the node check, before the key gate logged it again."""
        from unittest import mock
        self.write_registry(cores=('public', 'claude_ai'),
                            manifests={'claude_ai': {'node': 'here', 'agent': {'enabled': True, 'backend': 'claude_code'}}})
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        nokey = Path(tmp.name) / 'none'
        dc = self.m.DevCores('sip', '/repo', self.main, interval=60, runner=lambda a, e: self.fail('started'),
                             node='here')
        dc.running = lambda var_dir: False
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('ANTHROPIC_API_KEY', None)
            with mock.patch('osa_sip.cores.agent_runner.KEY_FILE', nokey), \
                    mock.patch('osa_sip.cores.agent_runner.api_key.__defaults__', (None, nokey)):
                with self.assertLogs('osa_sip.manager', 'INFO') as logs:
                    dc.tick(1000.0, self.main)
                self.assertEqual(len([m for m in logs.output if 'no API key' in m]), 1)
                for t in (1061.0, 1122.0, 1183.0):               # three more minutes: nothing new to say
                    with self.assertNoLogs('osa_sip.manager', 'INFO'):
                        self.assertEqual(dc.tick(t, self.main), [])

    def test_no_dev_cores_nothing_happens(self):
        self.write_registry(cores=('public',))
        dc = self.m.DevCores('sip', '/repo', self.main, runner=lambda *a: self.fail('started something'))
        self.assertEqual(dc.tick(1000.0, self.main), [])
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.assertEqual(dc.tick(2000.0, tmp.name), [])               # no registry at all

    def test_only_production_managers_supervise(self):
        prod = self.make(self.main, 'prod')
        self.assertIsNotNone(prod.dev_cores)
        registry.activate('personal')
        dev = self.make(self.dev, 'dev')
        self.assertIsNone(dev.dev_cores)

    def test_trader_manager_supervises_from_production_paper_only(self):
        from osa_sip import trader_manager as tm
        files = self.m.Files(os.path.join(self.main, 'tm'))
        files.create()
        paper = tm.TraderManager(files, 'paper', data=self.main, log_dir=self.main, repo='/repo')
        self.assertIsNotNone(paper.dev_cores)
        self.assertEqual(paper.dev_cores.kind, 'trader')
        live = tm.TraderManager(files, 'live', data=self.main, log_dir=self.main, repo='/repo')
        self.assertIsNone(live.dev_cores)
        registry.activate('personal')
        virtual = tm.TraderManager(files, 'virtual', data=self.dev, log_dir=self.main, repo='/repo')
        self.assertIsNone(virtual.dev_cores)


class InitTests(CoreTestCase):
    def test_init_lays_out_a_dev_core(self):
        os.makedirs(os.path.join(self.main, 'trading'))
        Path(self.main, 'trading', 'trade_settings_paper.json').write_text('{"max_open_positions": 4}')
        root, made = registry.init_core(self.main, 'personal', owner='personal', now=SATURDAY)
        import socket
        self.assertEqual(registry.resolve('personal', self.env).manifest['node'], socket.gethostname().split('.')[0])
        self.assertEqual(root, os.path.join(self.home, 'cores', 'personal'))
        for sub in ('screeners/sip/reports', 'trading/webull/virtual', 'var', 'logs', 'hotstart'):
            self.assertTrue(os.path.isdir(os.path.join(root, sub)), sub)
        core = registry.resolve('personal', self.env)
        self.assertEqual((core.role, core.manifest['owner'], core.manifest['run_mode'], core.manifest['data_mode']),
                         ('dev', 'personal', 'virtual', 'shadow'))
        self.assertEqual(registry.resolve(None, self.env).name, 'public')      # production unchanged
        from osa_sip.broker.settings import TradeSettings
        tp = TradePaths(Path(root))
        self.assertEqual(TradeSettings.load_for_mode(tp, 'virtual').max_open_positions, 4)
        with self.assertRaises(registry.CoreError):
            registry.init_core(self.main, 'personal')
        with self.assertRaises(registry.CoreError):
            registry.init_core(self.main, 'other', run_mode='live')


    def test_new_cores_start_at_25k(self):
        """11/30 (DEV twin of osa_prod d5b1e4a): every new SIP core starts with $25K (virtual_cash and
        goal_base_capital; max_total_exposure at least that), whatever its preset or production's settings."""
        os.makedirs(os.path.join(self.main, 'trading'))
        Path(self.main, 'trading', 'trade_settings_paper.json').write_text(json.dumps(
            {'max_open_positions': 4, 'virtual_cash': 10000.0, 'goal_base_capital': 10000.0, 'max_total_exposure': 5000}))
        root, made = registry.init_core(self.main, 'plain', owner='t', now=SATURDAY)
        s = json.loads(Path(root, 'trading', 'trade_settings_paper.json').read_text())
        self.assertEqual((s['virtual_cash'], s['goal_base_capital'], s['max_total_exposure'], s['max_open_positions']),
                         (25000.0, 25000.0, 25000.0, 4))
        # the presets are data (a generic example here; OSA's own are private): a preset with a larger exposure
        big = dict(registry.PRESETS['candles'], max_total_exposure=250000.0)
        with mock.patch.dict(registry.PRESETS, {'candles': big}):
            root, _ = registry.init_core(self.main, 'candles', owner='t', now=SATURDAY, preset='candles')
        s = json.loads(Path(root, 'trading', 'trade_settings_paper.json').read_text())
        self.assertEqual((s['virtual_cash'], s['goal_base_capital'], s['max_total_exposure']),
                         (25000.0, 25000.0, 250000.0))      # the preset's larger exposure stays
        os.remove(os.path.join(self.main, 'trading', 'trade_settings_paper.json'))
        root, made = registry.init_core(self.main, 'bare', owner='t', now=SATURDAY)
        dst = os.path.join(root, 'trading', 'trade_settings_paper.json')
        self.assertIn(dst, made)
        self.assertEqual(json.loads(Path(dst).read_text()),
                         {'goal_base_capital': 25000.0, 'max_total_exposure': 25000.0, 'virtual_cash': 25000.0})


class BrokerGuardTests(CoreTestCase):
    """A dev core's processes never hold production's broker credentials, and a dev core trades paper only on an
    account of its own, never production's (design rule 2026-10-30)."""

    CREDS = {'WEBULL_PAPER_APP_KEY': 'prod-key', 'WEBULL_PAPER_APP_SECRET': 'prod-secret',
             'WEBULL_PAPER_ACCOUNT_ID': 'PROD1', 'WEBULL_LIVE_APP_KEY': 'live-key', 'WEBULL_LIVE_APP_SECRET': 'ls',
             'WEBULL_LIVE_ACCOUNT_ID': 'LIVE1', 'OSA_WEBULL_LIVE': 'yes', 'ALPACA_PAPER_KEY': 'a',
             'WEBULL_ENV': '/somewhere/webull.env', 'PERSONAL_WB_KEY': 'personal-key', 'PERSONAL_WB_SECRET': 'personal-secret'}

    def creds(self, **more):
        return dict(self.env_base, **self.CREDS, **more)

    def setUp(self):
        super().setUp()
        self.env_base = dict(self.env)

    def test_dev_core_keeps_the_alpaca_market_data_keys(self):
        """The SIP bars' Alpaca data keys stay (11/04: dev cores ran on Yahoo bars); broker keys still go."""
        self.write_registry()
        env = self.creds(APCA_API_KEY_ID='data-id', APCA_API_SECRET_KEY='data-secret', APCA_OTHER='x')
        registry.activate('personal', env)
        self.assertEqual((env['APCA_API_KEY_ID'], env['APCA_API_SECRET_KEY']), ('data-id', 'data-secret'))
        for gone in ('APCA_OTHER', 'ALPACA_PAPER_KEY', 'WEBULL_PAPER_APP_KEY', 'WEBULL_LIVE_APP_KEY'):
            self.assertNotIn(gone, env)

    def test_dev_core_without_accounts_gets_no_credentials(self):
        self.write_registry()
        env = self.creds()
        core = registry.activate('personal', env)
        self.assertEqual(registry.broker_access(core), 'none')
        self.assertEqual(env['OSA_CORE_NO_BROKER'], '1')
        self.assertFalse([k for k in env if registry.BROKER_ENV_RE.match(k) and k not in registry.MARKET_DATA_ENV])
        self.assertEqual(env['PERSONAL_WB_KEY'], 'personal-key')            # not a broker variable name
        self.assertEqual(core.production_accounts[('webull', 'paper')], 'PROD1')
        # production keeps today's environment
        prod_env = self.creds()
        registry.activate(None, prod_env)
        self.assertEqual(prod_env, self.creds())

    def test_own_account_with_its_own_keys(self):
        self.write_registry(manifests={'personal': {'run_mode': 'paper', 'broker_accounts': {'webull': {
            'account_id': 'PERSONAL9', 'env': {'WEBULL_PAPER_APP_KEY': 'PERSONAL_WB_KEY',
                                            'WEBULL_PAPER_APP_SECRET': 'PERSONAL_WB_SECRET'}}}}})
        env = self.creds()
        core = registry.activate('personal', env)
        self.assertEqual(registry.broker_access(core), 'own')
        self.assertEqual(env['OSA_CORE_NO_BROKER'], '0')
        self.assertEqual((env['WEBULL_PAPER_APP_KEY'], env['WEBULL_PAPER_APP_SECRET'], env['WEBULL_PAPER_ACCOUNT_ID']),
                         ('personal-key', 'personal-secret', 'PERSONAL9'))
        for gone in ('WEBULL_LIVE_APP_KEY', 'WEBULL_LIVE_ACCOUNT_ID', 'OSA_WEBULL_LIVE', 'ALPACA_PAPER_KEY'):
            self.assertNotIn(gone, env)
        self.assertEqual(registry.paper_refusal(env), '')
        self.assertEqual(registry.own_account_refusal(core, 'webull', 'paper', ['PERSONAL9']), '')
        self.assertIn('not an account', registry.own_account_refusal(core, 'webull', 'paper', ['OTHER']))
        self.assertIn('dev core', registry.own_account_refusal(core, 'webull', 'live', ['PERSONAL9']))

    def test_own_account_on_production_keys_must_differ(self):
        self.write_registry(manifests={'personal': {'run_mode': 'paper',
                                                 'broker_accounts': {'webull': {'account_id': 'PROD1'}}}})
        env = self.creds()
        core = registry.activate('personal', env)
        self.assertEqual(env['WEBULL_PAPER_APP_KEY'], 'prod-key')         # the same app keys
        self.assertIn("production core's", registry.own_account_refusal(core, 'webull', 'paper', ['PROD1', 'SUB2']))
        # without a configured production account, production trades the keys' first account
        self.write_registry(manifests={'personal': {'run_mode': 'paper',
                                                 'broker_accounts': {'webull': {'account_id': 'FIRST'}}}})
        env = self.creds()
        env.pop('WEBULL_PAPER_ACCOUNT_ID')
        core = registry.activate('personal', env)
        self.assertIn("production core's", registry.own_account_refusal(core, 'webull', 'paper', ['FIRST', 'SUB2']))
        self.write_registry(manifests={'personal': {'run_mode': 'paper',
                                                 'broker_accounts': {'webull': {'account_id': 'SUB2'}}}})
        env = self.creds()
        env.pop('WEBULL_PAPER_ACCOUNT_ID')
        core = registry.activate('personal', env)
        self.assertEqual(registry.own_account_refusal(core, 'webull', 'paper', ['FIRST', 'SUB2']), '')

    def test_manifest_rules(self):
        for bad in ({'run_mode': 'paper'}, {'broker_accounts': {'webull': {}}},
                    {'broker_accounts': {'robinhood': {'account_id': 'X'}}},
                    {'broker_accounts': {'webull': {'account_id': 'X', 'env': {'HOME': 'Y'}}}},
                    {'broker_accounts': {'webull': {'account_id': 'X', 'key': 'secret'}}}):
            self.write_registry(manifests={'personal': bad})
            with self.assertRaises(registry.CoreError, msg=bad):
                registry.resolve('personal', self.creds())

    def test_trader_refuses_production_account(self):
        from osa_sip.broker.base import DryRunBroker

        class Listing(DryRunBroker):
            def __init__(self, ids):
                super().__init__(1000.0)
                self.ids = ids

            def accounts(self):
                return [{'account_id': i} for i in self.ids]

        def run(ids):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = trader_cli.main(['check', '--mode', 'paper', '--core', 'personal'], env=self.creds(),
                                     gate=lambda c, m: (True, ''), broker=Listing(ids), bars_loader=lambda s: None)
            return rc, out.getvalue()
        self.write_registry(manifests={'personal': {'run_mode': 'paper',
                                                 'broker_accounts': {'webull': {'account_id': 'PROD1'}}}})
        rc, out = run(['PROD1'])
        self.assertEqual(rc, 2, out)
        self.assertIn("production core's", out)
        self.write_registry(manifests={'personal': {'run_mode': 'paper',
                                                 'broker_accounts': {'webull': {'account_id': 'SUB2'}}}})
        rc, out = run(['PROD1', 'SUB2'])
        self.assertEqual(rc, 0, out)

    def test_shell_drops_credentials(self):
        self.write_registry()
        script = REPO / 'automate' / 'osa_core_env.sh'
        env = dict({'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'OSAdata': self.main,
                    'OSA_PYTHON_HOME': str(REPO / 'python'), 'OSA_MANAGER_PYTHON': sys.executable}, **self.creds())
        cmd = f'source {script} --core personal || exit 64; env | grep -E "^(WEBULL|ALPACA|OSA_WEBULL)" ; echo NB=$OSA_CORE_NO_BROKER'
        r = subprocess.run(['bash', '-c', cmd], env=env, capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), 'NB=1', r.stderr)


class WebUploadTests(CoreTestCase):
    """A dev core uploads only with web.upload, and only under the server's cores/<name>/."""

    def test_env_and_manifest(self):
        self.write_registry()
        env = dict(self.env)
        registry.activate('personal', env)
        self.assertEqual((env['OSA_UPLOAD'], env['OSA_UPLOAD_PREFIX']), ('0', ''))
        self.write_registry(manifests={'personal': {'web': {'upload': True}}})
        env = dict(self.env)
        registry.activate('personal', env)
        self.assertEqual((env['OSA_UPLOAD'], env['OSA_UPLOAD_PREFIX']), ('1', 'cores/personal'))
        self.assertEqual(registry.core_env(registry.resolve(None, self.env)), {})      # production: untouched
        for bad in ({'web': {'upload': 'yes'}}, {'web': {'path': '/'}}):
            self.write_registry(manifests={'personal': bad})
            with self.assertRaises(registry.CoreError, msg=bad):
                registry.resolve('personal', self.env)

    def run_upload(self, prefix, subdir):
        """osa_upload with stub ssh / rsync that print their arguments."""
        bin_dir = Path(self.main, 'bin')
        bin_dir.mkdir(exist_ok=True)
        for tool in ('rsync', 'ssh'):
            stub = bin_dir / tool
            stub.write_text('#!/bin/bash\necho "' + tool + ' $*"\n')
            stub.chmod(0o755)
        src = Path(self.main, 'src')
        src.mkdir(exist_ok=True)
        script = REPO / 'automate' / 'osa_upload.sh'
        env = {'PATH': f"{bin_dir}:/usr/bin:/bin", 'HOME': self.main, 'OSA_UPLOAD_PREFIX': prefix,
               'OSA_UPLOAD_DEST': '/srv/osa_data', 'OSA_UPLOAD_HOST': 'site', 'DRSECRETS_DIR': self.main}
        r = subprocess.run(['bash', '-c', f'source {script}; osa_upload {src} {subdir}'], env=env,
                           capture_output=True, text=True)
        return r.returncode, r.stdout

    def test_osa_upload_prefix(self):
        rc, out = self.run_upload('cores/personal', '.')
        self.assertEqual(rc, 0, out)
        self.assertIn("mkdir -p '/srv/osa_data/cores/personal'", out)
        self.assertIn('site:/srv/osa_data/cores/personal/.', out)
        rc, out = self.run_upload('cores/personal', 'screeners/sip')
        self.assertIn('site:/srv/osa_data/cores/personal/screeners/sip/.', out)
        for bad in ('.', '../x', 'cores/../screeners', '/srv'):
            rc, out = self.run_upload(bad, '.')
            self.assertEqual(rc, 1, bad)
            self.assertNotIn('rsync', out.replace('OSA_UPLOAD_PREFIX', ''))
        rc, out = self.run_upload('', 'screeners/sip')               # production: unchanged
        self.assertIn('site:/srv/osa_data/screeners/sip/.', out)
        self.assertNotIn('mkdir', out)


class PublicCoreTests(unittest.TestCase):
    def test_every_stage_is_implemented(self):
        core = Public()
        self.assertEqual(set(base.STAGE_METHODS), set(registry.STAGES))
        for stage, methods in base.STAGE_METHODS.items():
            for name in methods:
                self.assertIsNot(getattr(Public, name), getattr(base.Core, name), f"{stage}.{name}")
        with self.assertRaises(NotImplementedError):
            base.Core().score({}, None)
        self.assertEqual(core.name, 'public')

    def test_public_calls_todays_function(self):
        original = signals.score
        seen = []
        try:
            signals.score = lambda *a, **k: seen.append((a, k)) or 'today'
            self.assertEqual(Public().score(1, settings=2), 'today')
        finally:
            signals.score = original
        self.assertEqual(seen, [((1,), {'settings': 2})])

    def test_load(self):
        self.assertIsInstance(base.load(), Public)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        info = registry.resolve(None, {'OSA_DATA': tmp.name})
        self.assertEqual(base.load(info).stage_options('screener'), {})


if __name__ == '__main__':
    unittest.main()
