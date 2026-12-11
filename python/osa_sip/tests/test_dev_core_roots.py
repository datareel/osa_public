# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
DEV's AI cores live under DEV's data root (12/04/2026): no DEV core step writes under the main data root, which is
production's (osa_prod runs its own cores in <main>/cores). python3 -m unittest tests.test_dev_core_roots (from
python/osa_sip).

Each test lays out a scratch production main root (its own registry and cores, settings, the SIP lists, the inputs
the agent reads, the hold models' params and cores list), takes a snapshot of it (every path, its mtime and its
sha256), runs DEV's core steps on it, and checks that the snapshot is unchanged and that what DEV made is under the
scratch $OSA_DEV_DATA:
  the SIP core lifecycle   registry init / preset / activate / managers stop and start / promote, the production
                           SIP manager's DevCores, the agent's context and decision (a fake backend), the trader's
                           read of the decisions, the production core's agent files
  the shell                osa_core_env.sh (the --core environment of the managers and the agent),
                           osa_core_agent.sh (its input copies, agent_inputs.py, and a CLI agent that sees DEV's news,
                           report card and lessons inputs in its own folder), osa_hold_core.sh init / promote
  the hold cores           broker/hold.py agent and status, osa_hold/manager.py's core roots and cores list
  the guards               osa_devdb.check_dev_write through the registry, promotions and the agent
  the migration            automate/osa_dev_core_migrate.sh: a dry run by default, --run copies, never the source
No broker, no AI model and no network: the agent backends are a fake runner or /bin/sh.
"""

import datetime
import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.request
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
REPO = HERE.parents[2]
PY = REPO / 'python'
if str(PY) not in sys.path:
    sys.path.append(str(PY))                     # python/osa_devdb.py
os.environ['OSA_DRCM_NODE_FILE'] = '/nonexistent/drcm_node'     # not a DRCM node (as tests.test_cores)

import pandas as pd  # noqa: E402

import osa_devdb  # noqa: E402
from osa_sip import manager as sipm  # noqa: E402
from osa_sip.broker import hold  # noqa: E402
from osa_sip.cores import agent, agent_runner, promote, registry  # noqa: E402

DAY = datetime.date.today().isoformat()
HOST = socket.gethostname().split('.')[0]


def snapshot(root: Path) -> dict:
    """{relative path: (kind, mtime_ns, sha256 / link target)} of everything under root."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            p = Path(dirpath) / name
            rel = str(p.relative_to(root))
            st = p.lstat()
            if p.is_symlink():
                out[rel] = ('link', st.st_mtime_ns, os.readlink(p))
            elif p.is_dir():
                out[rel] = ('dir', st.st_mtime_ns, '')
            else:
                out[rel] = ('file', st.st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
    return out


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


class RootsCase(unittest.TestCase):
    """main: a scratch production main root; dev: DEV's data root ($OSA_DEV_DATA); home: $HOME."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(os.path.realpath(self.tmp.name))
        self.t, self.main, self.dev, self.home = t, t / 'osa_data', t / 'osa_public_data', t / 'home'
        self.home.mkdir()
        m = self.main
        # production's own cores: its registry, an AI core with agent files, a hold AI core
        write(m / 'cores' / 'registry.json', json.dumps(
            {'version': 1, 'production': 'public', 'cores': {'public': {'owner': '', 'node': ''},
                                                              'prod_ai': {'owner': 'p', 'node': 'prodnode'}}}))
        write(m / 'cores' / 'prod_ai' / 'core.json', json.dumps({'name': 'prod_ai', 'agent': {'enabled': True}}))
        write(m / 'cores' / 'prod_ai' / 'agent' / DAY / 'trade_plan_x.json', '{}')
        write(m / 'cores' / 'prod_ai' / 'trading' / 'trade_settings_paper.json', '{"max_open_positions": 9}\n')
        write(m / 'cores' / 'hold' / 'tam' / 'prod_hold' / 'trading' / 'hold_settings_tam.json', '{}')
        # production's main files a DEV core reads
        write(m / 'trading' / 'trade_settings_paper.json', '{"max_open_positions": 4}\n')
        write(m / 'screeners' / 'sip' / 'reports' / 'sip_daytrade_top10.csv',
              f'Ticker,DT_Rank,Session_Day,Intraday_Last,Change\nAAA,1,{DAY},10,0.05\nBBB,2,{DAY},20,0.04\n')
        write(m / 'screeners' / 'sip' / 'reports' / 'forecast' / 'sip_forecast_latest.json', '{"cone": 1}')
        write(m / 'var' / 'osa_sip_run_cpp' / 'driver' / '20261204_0900' / 'inputs' / 'gainers.csv',
              'Ticker,Price,Change,Volume\nMOV,5,0.30,1000\n')
        write(m / 'news' / 'hot' / 'hot_list.json', '{"hot": []}')
        write(m / 'news' / 'by_symbol' / 'AAA.json', json.dumps({'items': [{'time': DAY, 'title': 'AAA news'}]}))
        write(m / 'var' / 'market_regime' / 'regime.json', '{"regime": "calm"}')
        write(m / 'var' / 'osa_core_scoreboard' / 'drivers.jsonl', json.dumps({'day': DAY, 'ticker': 'AAA'}) + '\n')
        write(m / 'var' / 'osa_bounce' / 'prospects.json', '[]')
        write(m / 'var' / 'osa_agent_learning' / 'lessons.jsonl', json.dumps({'core': 'x', 'text': 'a lesson'}) + '\n')
        write(m / 'var' / 'osa_hold' / 'tam' / 'main' / 'params.json', '{"params": {"a": 1}}\n')
        write(m / 'etc' / 'osa_hold_manager' / 'tam.json', '{"cores": ["main", "prod_hold"], "trader_mode": "virtual"}\n')
        write(m / 'profiles' / 'u1' / 'watchlists' / 'w.txt', 'AAA\n')
        (m / 'db').mkdir()
        self.stub = self.t / 'stub'
        for s in ('osa_sip_manager.sh', 'osa_trader_manager.sh'):
            p = write(self.stub / s, f'#!/bin/bash\necho "{s} $*" >> {self.t}/calls.log\n')
            p.chmod(0o755)
        env = {'OSA_DATA': str(m), 'OSAdata': str(m), 'OSA_DEV_DATA': str(self.dev), 'HOME': str(self.home),
               'OSA_CORE_SCRIPTS': str(self.stub), 'DRTRADE_GATE_HOST': HOST}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for k in ('OSA_CORE', 'OSA_CORE_MAIN_DATA', 'OSAvar', 'OSAlogs', 'OSAetc', 'OSAproc', 'OSAdb', 'OSAscreeners',
                  'OSA_SIP_MANAGER_DIR', 'OSA_TRADER_MANAGER_DIR', 'ANTHROPIC_API_KEY', 'OSA_HOLD_MANAGER_CONFIG',
                  'OSA_HOLD_PARAMS', 'OSA_TAM_CORE', 'OSA_FAM_CORE', 'OSA_CORE_TEST_NOW'):
            os.environ.pop(k, None)
        net = mock.patch.object(urllib.request, 'urlopen', side_effect=AssertionError('network call'))
        net.start()
        self.addCleanup(net.stop)
        # a production root has the standard tree every osa script's set_vars.sh makes (bash/env/make_osa_dirs.sh)
        subprocess.run(['bash', '-c', f'source {REPO}/bash/env/set_vars.sh > /dev/null'], env=self.shell_env(),
                       check=True)
        self.before = snapshot(self.main)

    def assert_main_untouched(self):
        after = snapshot(self.main)
        changed = sorted(k for k in set(self.before) | set(after) if self.before.get(k) != after.get(k))
        self.assertEqual(changed, [], "production's main root changed")

    def cli(self, *argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stderr(err):
            rc = registry.main(list(argv), env=dict(os.environ, **(env or {})), out=out)
        return rc, out.getvalue() + err.getvalue()

    def shell_env(self, **more):
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.home), 'OSA_DATA': str(self.main), 'OSAdata': str(self.main),
               'OSA_DEV_DATA': str(self.dev), 'OSA_PUBLIC_REPO': str(REPO), 'OSA_REPO': str(REPO),
               'OSA_PYTHON': sys.executable, 'OSA_MANAGER_PYTHON': sys.executable, 'TZ': 'America/New_York',
               'OSA_DRCM_NODE_FILE': '/nonexistent/drcm_node'}
        env.update(more)
        return env

    def manifest(self, name, **agent_cfg):
        p = self.dev / 'cores' / name / 'core.json'
        m = json.loads(p.read_text())
        m.update(node=HOST, agent=agent_cfg)
        p.write_text(json.dumps(m))


class SipCoreLifecycleTests(RootsCase):
    def test_init_activate_agent_managers_promote_write_only_under_dev(self):
        rc, out = self.cli('init', 'aicore', '--owner', 't')
        self.assertEqual(rc, 0, out)
        croot = self.dev / 'cores' / 'aicore'
        self.assertIn(str(croot), out)
        reg = json.loads((self.dev / 'cores' / 'registry.json').read_text())
        self.assertEqual(sorted(reg['cores']), ['aicore', 'public'])        # DEV's own registry
        settings = json.loads((croot / 'trading' / 'trade_settings_paper.json').read_text())
        self.assertEqual(settings['max_open_positions'], 4)                  # read from production's main root
        self.assertEqual(self.cli('preset', 'aicore', '--preset', 'candles', '--apply')[0], 0)
        self.assertEqual(self.cli('init', 'prod_ai')[0], 0)              # production's core of that name: untouched
        self.manifest('aicore', enabled=True, backend='claude_code', auth='cli', model='set-in-core-json')

        # activate: every root variable of the core, and its managers' state, under DEV's root
        env = dict(os.environ)
        core = registry.activate('aicore', env)
        self.assertEqual((core.root, core.main), (str(croot), str(self.main)))
        self.assertEqual(env['OSA_CORE_MAIN_DATA'], str(self.main))       # what it reads
        self.assertEqual(env['OSA_DEV_DATA'], str(self.dev))
        for var in list(registry.ROOT_VARS) + list(registry.MANAGER_DIR_VARS):
            self.assertTrue(env[var].startswith(str(croot)), var)

        # the agent: its context and decision (a fake claude_code run), the trader's read of them
        now = datetime.datetime.now().replace(microsecond=0)
        seen = {}

        def fake(argv, cwd, timeout):
            seen['cwd'] = cwd
            name = argv[2].split('The context file is ')[1].split('.json')[0] + '.json'
            ctx = json.loads(Path(name).read_text())
            Path(ctx['decision_file']).write_text(json.dumps(
                {'schema': 'session_plan/1', 'day': ctx['day'], 'phase': 'pre', 'side': 'long', 'trade': False,
                 'context': ctx['context_file']}))
            return types.SimpleNamespace(returncode=0, stdout='{"total_cost_usd": 0.01}', stderr='')
        with mock.patch.dict(os.environ, env):
            out = agent_runner.run(registry.resolve('aicore'), 'session_plan', now, key='pre', claude_runner=fake)
            self.assertEqual(out['status'], 'applied', out)
            day = croot / 'agent' / now.date().isoformat()
            self.assertEqual(Path(seen['cwd']), day)
            for f in ('session_plan_pre.json', 'runs.log', 'costs.jsonl', 'decisions.jsonl'):
                self.assertTrue((day / f).exists(), f)
            c = agent.controls(core.root, now, agent.agent_config(core.manifest), {}, 'pre')
            self.assertIn('pre', c.pause)
            # sip_free: the movers come from production's main root (OSA_CORE_MAIN_DATA)
            write(croot / 'etc' / agent.SIP_FREE_FLAG, '')
            p = agent.build_context(core.root, 'pick_review', now)
            self.assertEqual([r['Ticker'] for r in p['movers']], ['MOV'])

        # the production core's agent files: DEV's own main root, never production's
        pcore = registry.resolve(None)
        self.assertEqual((pcore.name, pcore.root, pcore.write_root), ('public', str(self.main), str(self.dev)))
        cfg = agent.agent_config({'agent': {'enabled': True}})
        ctx = agent.write_context(pcore.root, 'pick_review', now, {'key': 'k1'}, cfg)
        self.assertEqual(ctx.parent, self.dev / 'agent' / now.date().isoformat())
        self.assertEqual(agent.kill_path(pcore.root), self.dev / 'agent' / 'KILL')
        agent.controls(pcore.root, now, cfg, {}, 'regular')

        # managers stop / start and the production SIP manager's dev cores
        self.assertEqual(self.cli('managers', 'stop', 'aicore')[0], 0)
        self.assertTrue((croot / 'var' / 'managers.off').exists())
        dc = sipm.DevCores('sip', '/repo', str(self.dev / 'logs'), interval=0, runner=lambda argv, e: None,
                           node=HOST)
        with mock.patch.object(dc, 'running', return_value=False):
            self.assertEqual(dc.tick(1.0, str(self.main)), ['prod_ai'])     # DEV's prod_ai; aicore is off
            self.assertEqual(self.cli('managers', 'start', 'aicore')[0], 0)
            self.assertFalse((croot / 'var' / 'managers.off').exists())
            self.assertEqual(dc.tick(2.0, str(self.main)), ['aicore', 'prod_ai'])

        # promotion: DEV's registry, DEV's own main files; production's never
        rc, out = self.cli('promote', 'aicore', '--when', 'now', '--skip-cpp-check',
                           env={'OSA_CORE_TEST_NOW': '2026-11-21 11:00'})
        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads((self.dev / 'cores' / 'registry.json').read_text())['production'], 'aicore')
        self.assertEqual((self.dev / 'trading' / 'trade_settings_paper.json').read_text(),
                         (croot / 'trading' / 'trade_settings_paper.json').read_text())    # the candidate's, carried
        self.assertTrue((self.dev / 'cores' / 'public' / 'trading' / 'trade_settings_paper.json').exists())
        self.assertTrue((self.dev / 'cores' / 'promotions.json').exists() or
                        (self.dev / 'logs' / 'osa_core_promote.log').exists())
        self.assertEqual(json.loads((self.main / 'cores' / 'registry.json').read_text())['production'], 'public')
        self.assert_main_untouched()

    def test_guards_refuse_the_main_root(self):
        for path in (self.main / 'cores' / 'registry.json', self.main / 'cores' / 'x' / 'var' / 'managers.off',
                     self.main / 'agent' / DAY / 'a.json', self.t / 'elsewhere'):
            with self.assertRaises(osa_devdb.DevWriteRefused):
                registry.check_dev_write(path)
        with self.assertRaises(osa_devdb.DevWriteRefused):
            registry._atomic_write(str(self.main / 'cores' / 'registry.json'), '{}')
        with self.assertRaises(osa_devdb.DevWriteRefused):
            agent._atomic_json(self.main / 'agent' / DAY / 'context_x.json', {})
        with self.assertRaises(osa_devdb.DevWriteRefused):
            promote.carry(str(self.main / 'trading' / 'trade_settings_paper.json'),
                          str(self.main / 'cores' / 'prod_ai' / 'trading' / 'trade_settings_paper.json'), 's', [])
        self.assertEqual(registry.check_dev_write(self.dev / 'cores' / 'x'), str(self.dev / 'cores' / 'x'))
        # DEV's root of a core: main -> DEV's root, <main>/cores/<...> -> DEV's cores/<...>, DEV's own stays
        for root, want in ((self.main, self.dev), (self.main / 'cores' / 'x', self.dev / 'cores' / 'x'),
                           (self.main / 'cores' / 'hold' / 'tam' / 'y', self.dev / 'cores' / 'hold' / 'tam' / 'y'),
                           (self.dev / 'cores' / 'x', self.dev / 'cores' / 'x'), (self.dev, self.dev)):
            self.assertEqual(osa_devdb.dev_core_root(root, self.main), want, root)
            self.assertEqual(agent.agent_root(root), want, root)
        self.assert_main_untouched()


class ShellTests(RootsCase):
    def run_sh(self, script, *args, env=None):
        r = subprocess.run(['bash', str(REPO / 'automate' / script)] + list(args), env=env or self.shell_env(),
                           capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout + r.stderr

    def test_agent_inputs_day_is_a_date(self):
        """--day is joined into the output path: YYYY-MM-DD only (follow-up review W1)."""
        for bad in ('../../escape', '2026-13-40', '2026/12/10', ''):
            r = subprocess.run([sys.executable, str(PY / 'osa_agents' / 'agent_inputs.py'), '--root', str(self.dev),
                                '--main', str(self.main), '--repo', str(REPO), '--data', str(self.dev), '--day', bad],
                               env=self.shell_env(), capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 64, r.stdout + r.stderr)
            self.assertIn('is not a date', r.stdout)
        self.assert_main_untouched()

    def test_core_env_and_agent_inputs(self):
        registry.init_core(str(self.main), 'aicore', owner='t')
        croot = self.dev / 'cores' / 'aicore'
        # a CLI agent (the command backend runs like claude_code, in the day's folder): it lists what it can read
        self.manifest('aicore', enabled=True, backend='command', auth='cli',
                      command=['/bin/sh', '-c', 'ls {folder}/inputs > {folder}/seen_inputs.txt'])
        write(croot / 'etc' / 'agent_inputs.on', '')
        write(croot / 'etc' / 'today_list.txt', 'ZZZ\n')
        # osa_core_env.sh: the environment of a manager or the agent with --core
        show = 'echo "$OSA_DATA|$OSAvar|$OSAlogs|$OSA_SIP_MANAGER_DIR|$OSA_TRADER_MANAGER_DIR|$OSA_CORE_MAIN_DATA"'
        r = subprocess.run(['bash', '-c', f'source {REPO}/automate/osa_core_env.sh --core aicore || exit 64; {show}'],
                           env=self.shell_env(OSA_PYTHON_HOME=str(PY)), capture_output=True, text=True)
        vals = r.stdout.strip().split('|')
        self.assertEqual(len(vals), 6, r.stdout + r.stderr)
        for v in vals[:5]:
            self.assertTrue(v.startswith(str(croot)), v)
        self.assertEqual(vals[5], str(self.main))

        rc, out = self.run_sh('osa_core_agent.sh', 'run', '--core', 'aicore', '--point', 'session_plan', '--key', 'pre')
        self.assertEqual(rc, 1, out)            # no decision written: Public's (the fallback)
        day = croot / 'agent' / DAY
        inputs = day / 'inputs'
        made = sorted(p.name for p in inputs.iterdir())
        for f in ('drivers_today.jsonl', 'cone.json', 'bounce_prospects.json', 'news_hot.json', 'market_regime.json',
                  'candidates.json', 'news_by_ticker.json', 'feedback.json', 'agent_lessons.jsonl', 'README.txt'):
            self.assertIn(f, made, out)
        # TASK 2: the CLI agent reads only its folder, and DEV's news / report card / lessons inputs are in it
        seen = (day / 'seen_inputs.txt').read_text().split()
        for f in ('news_by_ticker.json', 'feedback.json', 'agent_lessons.jsonl', 'candidates.json', 'news_hot.json'):
            self.assertIn(f, seen)
        self.assertIn('AAA news', (inputs / 'news_by_ticker.json').read_text())
        self.assertIn('a lesson', (inputs / 'agent_lessons.jsonl').read_text())
        self.assertTrue(list(day.glob('context_session_plan_*.json')))
        # the same files reach the api backend's message
        ctx = next(day.glob('context_session_plan_*.json'))
        text = agent_runner.inputs_text(ctx)
        self.assertIn('Input inputs/news_by_ticker.json:', text)
        self.assertIn('Input inputs/agent_lessons.jsonl:', text)

        # the production core: its inputs go to DEV's own main root (it has no agent: the runner refuses after)
        rc, out = self.run_sh('osa_core_agent.sh', 'run', '--core', 'public', '--point', 'session_plan', '--key', 'pre')
        self.assertEqual(rc, 2, out)
        self.assertTrue((self.dev / 'agent' / DAY / 'inputs' / 'news_hot.json').exists())
        self.assert_main_untouched()

    def test_hold_core_init_agent_status_promote(self):
        rc, out = self.run_sh('osa_hold_core.sh', 'init', 'tam', 'aihold')
        self.assertEqual(rc, 0, out)
        hroot = self.dev / 'cores' / 'hold' / 'tam' / 'aihold'
        self.assertIn(str(hroot), out)
        self.assertTrue((hroot / 'trading' / 'hold_settings_tam.json').exists())
        self.assertEqual(os.readlink(hroot / 'db'), str(self.main / 'db'))       # shared data: read through a link
        params = self.dev / 'var' / 'osa_hold' / 'tam' / 'aihold' / 'params.json'
        self.assertEqual(params.read_text(), '{"params": {"a": 1}}\n')           # a copy of production's main params
        cfg = json.loads((self.dev / 'etc' / 'osa_hold_manager' / 'tam.json').read_text())
        self.assertEqual((cfg['cores'], cfg['trader_mode']), (['main', 'aihold'], 'virtual'))
        rc, out = self.run_sh('osa_hold_core.sh', 'list', 'tam')
        self.assertIn(f'aihold: root {hroot}', out)

        # the hold manager: DEV's cores list and the dev core's root (python/osa_hold on the path only for this import,
        # as proc_check.py: its tests/ folder must not shadow this one's while the test modules load)
        sys.path.insert(0, str(PY / 'osa_hold'))
        try:
            from osa_hold import manager as hm
        finally:
            sys.path.remove(str(PY / 'osa_hold'))
        self.assertEqual(hm.config_file('tam'), str(self.dev / 'etc' / 'osa_hold_manager' / 'tam.json'))
        self.assertEqual(hm.core_root('tam', 'aihold'), str(hroot))
        self.assertEqual(hm.core_root('tam', 'main'), str(self.main))

        # the hold agent (a CLI agent that writes nothing: the plans stay) and the status file
        hs = hroot / 'trading' / 'hold_settings_tam.json'
        s = json.loads(hs.read_text())
        s['agent'] = {'enabled': True, 'backend': 'command', 'auth': 'cli', 'command': ['/bin/true']}
        hs.write_text(json.dumps(s))
        out = io.StringIO()
        rc = hold.main(['agent', '--model', 'tam', '--core', 'aihold', '--point', 'entry_review'], env=os.environ,
                       out=out)
        self.assertEqual(rc, 1, out.getvalue())
        self.assertTrue(list((hroot / 'agent' / 'hold_tam' / DAY).glob('context_entry_review_*.json')))
        self.assertEqual(hold.main(['status', '--model', 'tam', '--core', 'aihold', '--mode', 'virtual'],
                                   env=os.environ, out=io.StringIO(), bars=lambda sym: pd.DataFrame()), 0)
        self.assertTrue((self.dev / 'proc' / 'admin' / 'osa_hold_trader' / 'tam_aihold_virtual.json').exists())

        rc, out = self.run_sh('osa_hold_core.sh', 'promote', 'tam', 'aihold', '--force')
        self.assertEqual(rc, 0, out)
        self.assertTrue((self.dev / 'var' / 'osa_hold' / 'tam' / 'main' / 'params.json').exists())
        rc, out = self.run_sh('osa_hold_core.sh', 'remove', 'tam', 'aihold')
        self.assertEqual(json.loads((self.dev / 'etc' / 'osa_hold_manager' / 'tam.json').read_text())['cores'],
                         ['main'])
        self.assert_main_untouched()


class MigrateTests(RootsCase):
    def run_migrate(self, *args):
        r = subprocess.run(['bash', str(REPO / 'automate' / 'osa_dev_core_migrate.sh')] + list(args),
                           env=self.shell_env(), capture_output=True, text=True, timeout=120)
        return r.returncode, r.stdout + r.stderr

    def test_dry_run_by_default_and_copies_only(self):
        rc, out = self.run_migrate()
        self.assertEqual(rc, 0, out)
        self.assertIn('prod_ai', out)
        rc, out = self.run_migrate('sip', 'prod_ai')
        self.assertEqual(rc, 0, out)
        self.assertIn('would copy', out)
        self.assertFalse(self.dev.exists())                       # a dry run writes nothing
        rc, out = self.run_migrate('--run', 'sip', 'prod_ai')
        self.assertEqual(rc, 0, out)
        copy = self.dev / 'cores' / 'prod_ai'
        self.assertEqual((copy / 'agent' / DAY / 'trade_plan_x.json').read_text(), '{}')
        self.assertTrue((copy / 'var' / 'managers.off').exists())  # it starts off in DEV
        reg = json.loads((self.dev / 'cores' / 'registry.json').read_text())
        self.assertEqual((reg['production'], sorted(reg['cores'])), ('public', ['prod_ai', 'public']))
        self.assertEqual(registry.resolve('prod_ai').root, str(copy))
        rc, out = self.run_migrate('--run', 'sip', 'prod_ai')       # DEV has it: never overwritten
        self.assertEqual(rc, 1)
        self.assertIn('DEV has it already', out)
        rc, out = self.run_migrate('--run', 'sip', 'public')       # the production core is the main root itself
        self.assertEqual(rc, 1)
        rc, out = self.run_migrate('--run', 'hold', 'tam', 'prod_hold')
        self.assertEqual(rc, 0, out)
        self.assertTrue((self.dev / 'cores' / 'hold' / 'tam' / 'prod_hold' / 'trading' /
                         'hold_settings_tam.json').exists())
        self.assert_main_untouched()


if __name__ == '__main__':
    unittest.main()
