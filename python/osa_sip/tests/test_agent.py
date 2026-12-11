# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Claude_AI core's agent (osa_sip/cores/agent.py, agent_runner.py, the manager hooks): schemas, limits,
the fallback to Public, the trader's controls and both backends (mocked): python3 -m unittest tests.test_agent
(from python/osa_sip)
"""

import datetime
import json
import os
import stat
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import manager as sipm  # noqa: E402
from osa_sip.broker import human  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from osa_sip.cores import agent, agent_runner, registry  # noqa: E402

NOW = datetime.datetime(2026, 11, 2, 10, 0, 0)          # a Monday
DAY = NOW.date()
LIMITS = {'entries': {'pre': 5, 'regular': 25, 'post': 3}, 'tickers': {'ABC', 'XYZ', 'QQQ'}}


def plan(**over):
    d = {'schema': 'session_plan/1', 'day': DAY.isoformat(), 'phase': 'regular', 'side': 'long', 'trade': True}
    d.update(over)
    return d


class Case(unittest.TestCase):
    """root: DEV's data root ($OSA_DEV_DATA): the agent files are written only under it (12/04/2026)."""

    def setUp(self):
        from unittest import mock
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(os.path.realpath(self.tmp.name)) / 'dev'
        self.root.mkdir()
        patcher = mock.patch.dict(os.environ, {'OSA_DEV_DATA': str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cfg = agent.agent_config({'agent': {'enabled': True}})

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, point, key, doc, mtime=None, context_age=None):
        path = agent.decision_path(self.root, DAY, point, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        if context_age is not None:
            ctx = path.parent / f"context_{point}_x.json"
            ctx.write_text(json.dumps({'created': (NOW - datetime.timedelta(seconds=context_age)).isoformat()}))
            doc = dict(doc, context=ctx.name)
        path.write_text(json.dumps(doc))
        t = (mtime or NOW).timestamp()
        os.utime(path, (t, t))
        return path


class ValidateTests(Case):
    def test_session_plan_and_clamp(self):
        value, notes = agent.validate('session_plan', plan(max_entries=40), DAY, LIMITS)
        self.assertEqual((value['trade'], value['max_entries'], value['side']), (True, 25, 'long'))
        self.assertTrue(notes)

    def test_schema_errors(self):
        for bad in (plan(side='short'), plan(day='2026-11-01'), plan(schema='session_plan/2'), plan(phase='night'),
                    plan(trade='yes'), plan(max_entries=-1), plan(max_entries=True), plan(extra=1), [1, 2]):
            with self.assertRaises(agent.DecisionError, msg=bad):
                agent.validate('session_plan', bad, DAY, LIMITS)
        doc = plan()
        doc.pop('trade')
        with self.assertRaises(agent.DecisionError):
            agent.validate('session_plan', doc, DAY, LIMITS)

    def test_pick_review_only_the_list(self):
        doc = {'schema': 'pick_review/1', 'day': DAY.isoformat(), 'phase': 'regular', 'side': 'long',
               'keep': ['XYZ', 'NEW', 'ABC'], 'drop': [{'ticker': 'qqq', 'reason': 'faded'}, {'ticker': 'ZZZ'}]}
        value, notes = agent.validate('pick_review', doc, DAY, LIMITS)
        self.assertEqual(value['keep'], ['XYZ', 'ABC'])
        self.assertEqual(value['drop'], {'QQQ': 'faded'})
        self.assertIn('NEW', notes[0])

    def test_sizing_never_above_one_and_exits_only_target1(self):
        doc = {'schema': 'sizing/1', 'day': DAY.isoformat(), 'side': 'long',
               'tickers': {'ABC': {'size_factor': 3.0}, 'XYZ': {'size_factor': 0.01}}}
        value, _ = agent.validate('sizing', doc, DAY, LIMITS)
        self.assertEqual({t: f for t, (f, _) in value['tickers'].items()}, {'ABC': 1.0, 'XYZ': 0.1})
        exits = {'schema': 'exits/1', 'day': DAY.isoformat(), 'side': 'long', 'tickers': {'ABC': {'exit': 'split'}}}
        with self.assertRaises(agent.DecisionError):
            agent.validate('exits', exits, DAY, LIMITS)
        exits['tickers'] = {'ABC': {'exit': 'target1', 'reason': 'spent'}}
        self.assertEqual(agent.validate('exits', exits, DAY, LIMITS)[0]['tickers'], {'ABC': 'spent'})

    def test_nightly_tune_is_proposals_only(self):
        doc = {'schema': 'nightly_tune/1', 'day': DAY.isoformat(), 'side': 'long',
               'proposals': [{'setting': 'min_day_trade_score', 'value': 60, 'reason': 'losses under 60'}]}
        self.assertEqual(agent.validate('nightly_tune', doc, DAY, LIMITS)[0]['proposals'][0]['value'], 60)


class ReadTests(Case):
    def test_missing_invalid_late_stale_and_applied(self):
        self.assertEqual(agent.read(self.root, 'session_plan', 'regular', NOW, self.cfg, LIMITS).why, 'missing')
        self.write('session_plan', 'regular', {'nonsense': True})
        d = agent.read(self.root, 'session_plan', 'regular', NOW, self.cfg, LIMITS)
        self.assertEqual(d.status, 'fallback')
        self.assertIn('invalid', d.why)
        self.write('session_plan', 'regular', plan(), context_age=3600)        # written 1 h after its context
        self.assertIn('late', agent.read(self.root, 'session_plan', 'regular', NOW, self.cfg, LIMITS).why)
        self.write('session_plan', 'regular', plan(trade=False), context_age=60)
        d = agent.read(self.root, 'session_plan', 'regular', NOW, self.cfg, LIMITS)
        self.assertEqual((d.status, d.value['trade']), ('applied', False))
        sizing = {'schema': 'sizing/1', 'day': DAY.isoformat(), 'side': 'long', 'tickers': {}}
        self.write('sizing', '20261102_090000', sizing, mtime=NOW - datetime.timedelta(hours=1))
        self.assertIn('stale', agent.read(self.root, 'sizing', '20261102_090000', NOW, self.cfg, LIMITS).why)

    def test_controls_merge_and_log(self):
        self.write('session_plan', 'pre', plan(phase='pre', trade=False, reason='thin'))
        self.write('session_plan', 'regular', plan(max_entries=4))
        self.write('pick_review', '20261102_095500', {
            'schema': 'pick_review/1', 'day': DAY.isoformat(), 'phase': 'regular', 'side': 'long',
            'keep': ['ABC'], 'drop': [{'ticker': 'XYZ', 'reason': 'gap faded'}]})
        self.write('sizing', '20261102_095600', {'schema': 'sizing/1', 'day': DAY.isoformat(), 'side': 'long',
                                                  'tickers': {'ABC': {'size_factor': 0.5}}})
        self.write('exits', '20261102_095700', {'schema': 'exits/1', 'day': DAY.isoformat(), 'side': 'long',
                                                 'tickers': {'QQQ': {'exit': 'target1'}}})
        c = agent.controls(self.root, NOW, self.cfg, LIMITS, 'regular')
        self.assertEqual((c.pause, c.entries, c.blocked, c.sizes, list(c.target1)),
                         ({'pre': 'thin'}, {'regular': 4}, {'XYZ': 'gap faded'}, {'ABC': 0.5}, ['QQQ']))
        # merged with the owner's controls: the most careful wins
        own = human.HumanControls(tickers={'ABC': human.TickerControl(size_factor=0.3)})
        merged = agent.merge_human(own, c)
        self.assertTrue(merged.paused('pre'))
        self.assertTrue(merged.blocked('XYZ'))
        self.assertEqual(merged.size('ABC'), 0.3)
        settings = agent.clamp_entries(TradeSettings(goal_trades_regular=25), c)
        self.assertEqual(settings.goal_trades_regular, 4)
        log = (agent.day_dir(self.root, DAY) / 'decisions.jsonl').read_text().splitlines()
        self.assertTrue(all(json.loads(line)['side'] == 'long' for line in log))
        agent.controls(self.root, NOW, self.cfg, LIMITS, 'regular')          # the same outcomes: not logged again
        self.assertEqual(len((agent.day_dir(self.root, DAY) / 'decisions.jsonl').read_text().splitlines()), len(log))

    def test_no_decisions_change_nothing(self):
        c = agent.controls(self.root, NOW, self.cfg, LIMITS, 'regular')
        own = human.HumanControls()
        self.assertEqual(agent.merge_human(own, c).summary(), human.HumanControls().summary())
        s = TradeSettings()
        self.assertIs(agent.clamp_entries(s, c), s)


class CoreCase(Case):
    """A registry with a claude_ai dev core."""

    def setUp(self):
        super().setUp()
        self.main = self.root.parent / 'main'          # production's main root (read only); the cores are DEV's
        self.main.mkdir()
        (self.root / 'cores' / 'claude_ai').mkdir(parents=True)
        (self.root / 'cores' / 'registry.json').write_text(json.dumps(
            {'version': 1, 'production': 'public', 'cores': {'public': {}, 'claude_ai': {}}}))
        self.manifest(enabled=True, backend='claude_code', model='agent-model-from-config')
        self.old = os.environ.copy()
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(self.old)))
        for k in ('OSA_CORE', 'OSA_CORE_MAIN_DATA', 'ANTHROPIC_API_KEY'):
            os.environ.pop(k, None)
        os.environ['OSA_DATA'] = str(self.main)

    def manifest(self, **agent_cfg):
        (self.root / 'cores' / 'claude_ai' / 'core.json').write_text(json.dumps({'agent': agent_cfg}))

    def core(self):
        return registry.resolve('claude_ai', {'OSA_DATA': str(self.main), 'OSA_DEV_DATA': str(self.root)})


class RunnerTests(CoreCase):
    def test_claude_code_backend_restricted_and_applied(self):
        core = self.core()
        now = datetime.datetime.now().replace(microsecond=0)
        seen = {}

        def fake(argv, cwd, timeout):
            seen.update(argv=argv, cwd=cwd, timeout=timeout)
            name = argv[2].split('The context file is ')[1].split('.json')[0] + '.json'
            ctx = json.loads(Path(name).read_text())
            Path(ctx['decision_file']).write_text(json.dumps(plan(phase='pre', trade=False, day=ctx['day'],
                                                                 context=ctx['context_file'])))
            return types.SimpleNamespace(returncode=0, stdout='{}', stderr='')
        out = agent_runner.run(core, 'session_plan', now, key='pre', settings=TradeSettings(),
                               claude_runner=fake)
        self.assertEqual((out['status'], out['backend']), ('applied', 'claude_code'))
        argv = seen['argv']
        self.assertEqual(argv[0], 'claude')
        folder = str(agent.day_dir(core.root, now.date()))
        self.assertIn(f'Read(/{folder}/**)', argv)
        self.assertIn(f'Write(/{folder}/session_plan_pre.json)', argv)
        self.assertIn(f'Edit(/{folder}/session_plan_pre.json)', argv)
        self.assertTrue(folder.startswith('/') and f'Read(/{folder}/**)'.startswith('Read(//'))
        self.assertIn('Bash', argv[argv.index('--disallowedTools'):])
        self.assertNotIn('Edit', argv[argv.index('--disallowedTools'):])     # denying Edit would deny Write
        self.assertEqual(argv[argv.index('--model') + 1], 'agent-model-from-config')
        self.assertEqual(Path(seen['cwd']), agent.day_dir(core.root, now.date()))
        self.assertTrue((agent.day_dir(core.root, now.date()) / 'runs.log').exists())

    def test_no_model_flag_without_config_and_agent_off_refused(self):
        argv = agent_runner.claude_code_argv({}, 'p', 'c.json', 'd.json')
        self.assertNotIn('--model', argv)
        self.manifest(enabled=False)
        with self.assertRaises(agent_runner.AgentRunError):
            agent_runner.run(self.core(), 'pick_review', NOW)

    def test_api_backend_with_a_fake_client(self):
        self.manifest(enabled=True, backend='api', model='agent-model-from-config')
        core = self.core()
        calls = []

        class Client:
            class messages:
                @staticmethod
                def create(**kw):
                    calls.append(kw)
                    ctx = json.loads(kw['messages'][0]['content'].split('Context (JSON):\n', 1)[1].rsplit('\n\nAnswer', 1)[0])
                    doc = {'schema': 'sizing/1', 'day': ctx['day'], 'side': 'long',
                           'tickers': {'ABC': {'size_factor': 0.5}}, 'context': ctx['context_file']}
                    return types.SimpleNamespace(stop_reason='end_turn',
                                                 content=[types.SimpleNamespace(type='text', text=json.dumps(doc))])
        out = agent_runner.run(core, 'sizing', datetime.datetime.now(), settings=TradeSettings(), api_client=Client())
        self.assertEqual((out['backend'], out['status']), ('api', 'applied'), out)
        self.assertEqual(calls[0]['model'], 'agent-model-from-config')
        self.assertIn('sizing', calls[0]['system'])
        self.manifest(enabled=True, backend='api')
        with self.assertRaisesRegex(agent_runner.AgentRunError, 'model'):
            agent_runner.run(self.core(), 'sizing', NOW, api_client=Client())

    def test_api_key_sources(self):
        """12/10/2026: the key comes from the environment only (the encrypted secrets store); a plaintext key file,
        the old default or a configured agent.key_file, is refused with the migration command, never read."""
        key_file = self.root / 'anthropic_api_key'
        self.assertEqual(agent_runner.api_key({'ANTHROPIC_API_KEY': 'k1'}, key_file), 'k1')
        with self.assertRaisesRegex(agent_runner.AgentRunError,
                                    r'^no API key: ANTHROPIC_API_KEY is not set .*drsecrets\.sh check anthropic\)$'):
            agent_runner.api_key({}, key_file)
        key_file.write_text('k2\n')
        os.chmod(key_file, stat.S_IRUSR | stat.S_IWUSR)
        for env in ({}, {'ANTHROPIC_API_KEY': 'k1'}):          # no silent fallback either way
            with self.assertRaisesRegex(agent_runner.AgentRunError,
                                        r'^plaintext key file refused \(old key file\): .*anthropic_api_key; .*'
                                        r'osa_key_files_migrate\.sh --dry-run'):
                agent_runner.api_key(env, key_file)
        with self.assertRaisesRegex(agent_runner.AgentRunError, r'^plaintext key file refused \(agent\.key_file\)'):
            agent_runner.api_key({'ANTHROPIC_API_KEY': 'k1'}, self.root / 'none', configured_key_file=str(key_file))
        try:
            agent_runner.api_key({}, key_file)
        except agent_runner.AgentRunError as error:
            self.assertNotIn('k2', str(error).replace(str(key_file), ''))

    def test_manifest_agent_rules(self):
        for bad in ({'backend': 'other'}, {'model': 5}, {'enabled': 'yes'}, {'surprise': 1}):
            self.manifest(**bad)
            with self.assertRaises(registry.CoreError, msg=bad):
                self.core()


class TraderTests(CoreCase):
    def test_trader_applies_the_agent_most_careful(self):
        from osa_sip.broker.base import DryRunBroker
        from osa_sip.broker.settings import TradePaths
        from osa_sip.broker.trader import Trader
        registry.activate('claude_ai')
        core = self.core()
        root = Path(core.root)
        self.write_root = root
        path = agent.decision_path(root, DAY, 'pick_review', '20261102_095500')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'schema': 'pick_review/1', 'day': DAY.isoformat(), 'phase': 'regular',
                                    'side': 'long', 'keep': ['ABC'], 'drop': [{'ticker': 'XYZ', 'reason': 'r'}]}))
        os.utime(path, (NOW.timestamp(), NOW.timestamp()))
        t = Trader('virtual', TradeSettings(), TradePaths(root), DryRunBroker(1000.0), root / 'plan.csv',
                   clock=lambda: NOW)
        t._load_human()
        t._load_agent({'ABC': {}, 'XYZ': {}})
        self.assertTrue(t.human.blocked('XYZ'))
        self.assertFalse(t.human.blocked('ABC'))
        self.assertTrue(any(r['event'] == 'agent_controls' for r in t.ledger.records))
        # the same trader for a core with the agent off, or production: nothing changes
        self.manifest(enabled=False)
        t = Trader('virtual', TradeSettings(), TradePaths(root), DryRunBroker(1000.0), root / 'plan.csv',
                   clock=lambda: NOW)
        t._load_human()
        t._load_agent({'ABC': {}, 'XYZ': {}})
        self.assertFalse(t.human.blocked('XYZ'))
        self.assertIsNone(t._agent_cfg)

    def test_entry_caps_that_fail_never_stop_a_cycle(self):
        """PROD load_agent: clamp_entries in a try; a non-number cap leaves the base settings, the rest applies."""
        from unittest import mock
        from osa_sip.broker.base import DryRunBroker
        from osa_sip.broker.settings import TradePaths
        from osa_sip.broker.trader import Trader
        registry.activate('claude_ai')
        root = Path(self.core().root)
        path = agent.decision_path(root, DAY, 'pick_review', '20261102_095500')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'schema': 'pick_review/1', 'day': DAY.isoformat(), 'phase': 'regular',
                                    'side': 'long', 'keep': ['ABC'], 'drop': [{'ticker': 'XYZ', 'reason': 'r'}]}))
        os.utime(path, (NOW.timestamp(), NOW.timestamp()))
        base = TradeSettings()
        t = Trader('virtual', base, TradePaths(root), DryRunBroker(1000.0), root / 'plan.csv', clock=lambda: NOW)
        t._load_human()
        with mock.patch.object(agent, 'clamp_entries', side_effect=TypeError("'<' not supported")), \
                self.assertLogs('osa_sip.broker', level='WARNING') as logs:
            t._load_agent({'ABC': {}, 'XYZ': {}})
        self.assertIs(t.settings, t._base_settings)
        self.assertTrue(t.human.blocked('XYZ'))             # the decision's other controls still apply
        self.assertTrue(any('agent entry caps not applied' in m for m in logs.output))


class AgentJobsTests(CoreCase):
    def test_off_unless_enabled_and_one_at_a_time(self):
        self.manifest(enabled=False)
        registry.activate('claude_ai')
        self.assertIsNone(sipm.AgentJobs.for_core('/repo', str(self.root)))
        self.manifest(enabled=True)
        jobs = sipm.AgentJobs.for_core('/repo', str(self.root))
        started = []

        class P:
            def __init__(self):
                self.pid, self.rc = 1, None

            def poll(self):
                return self.rc
        procs = []
        def runner(argv):
            started.append(argv)
            procs.append(P())
            return procs[-1]
        jobs.runner = runner
        now = time.time()
        self.assertTrue(jobs.launch(now, 'pick_review'))
        self.assertFalse(jobs.launch(now, 'sizing'))                # one at a time
        procs[-1].rc = 0
        self.assertTrue(jobs.launch(now, 'session_plan', 'pre'))
        self.assertEqual(started[0], ['/repo/automate/osa_core_agent.sh', 'run', '--core', 'claude_ai', '--point',
                                      'pick_review'])
        self.assertEqual(started[1][-2:], ['--key', 'pre'])

    def test_scheduled_points(self):
        jobs = sipm.AgentJobs('claude_ai', '/repo', str(self.root))
        day = datetime.date(2026, 11, 2)

        def at(h, m):
            return time.mktime(datetime.datetime.combine(day, datetime.time(h, m)).timetuple())
        self.assertEqual(jobs.due_scheduled(at(4, 5))[:2], ('session_plan', 'pre'))
        self.assertEqual(jobs.due_scheduled(at(9, 21))[:2], ('session_plan', 'regular'))
        jobs.marks[jobs.due_scheduled(at(9, 21))[2]] = 1
        self.assertIsNone(jobs.due_scheduled(at(9, 22)))
        self.assertEqual(jobs.due_scheduled(at(20, 20))[:2], ('nightly_tune', None))
        self.assertIsNone(jobs.due_scheduled(at(12, 0)))
        sat = datetime.datetime(2026, 10, 31, 9, 21)
        self.assertIsNone(jobs.due_scheduled(time.mktime(sat.timetuple())))

    def test_trade_plan_windows(self):
        started = []
        jobs = sipm.AgentJobs('ai', '/repo', str(self.root), runner=lambda a: started.append(a) or
                              types.SimpleNamespace(poll=lambda: 0, pid=1), own_trades=True,
                              windows=[['07:30', '08:30'], ['09:30', '10:30']])
        day = datetime.date(2026, 11, 2)

        def at(h, m):
            return time.mktime(datetime.datetime.combine(day, datetime.time(h, m)).timetuple())
        self.assertFalse(jobs.due_trade_plan(at(7, 29)))
        self.assertTrue(jobs.due_trade_plan(at(7, 30)))
        self.assertTrue(jobs.launch_trade_plan(at(7, 30)))
        self.assertEqual(started[0][-2:], ['--point', 'trade_plan'])
        self.assertFalse(jobs.due_trade_plan(at(7, 35)))           # every 10 minutes
        self.assertTrue(jobs.due_trade_plan(at(7, 40)))
        self.assertFalse(jobs.due_trade_plan(at(8, 45)))
        self.assertTrue(jobs.due_trade_plan(at(10, 29)))
        self.assertFalse(jobs.due_trade_plan(at(10, 30)))
        self.assertFalse(sipm.AgentJobs('c', '/repo', str(self.root)).due_trade_plan(at(9, 45)))   # not own_trades



class TradePlanTests(Case):
    """11/24: the ai_trader core's own trades (agent point trade_plan, agent.own_trades)."""

    def doc(self, entries, phase='regular'):
        return {'schema': 'trade_plan/1', 'day': DAY.isoformat(), 'phase': phase, 'side': 'long', 'entries': entries}

    def test_validate(self):
        good = {'ticker': 'abc', 'buy': 10, 'stop': 9.5, 'target': 11, 'reason': 'break over VWAP'}
        v, notes = agent.validate('trade_plan', self.doc([good, dict(good)]), DAY, LIMITS)
        self.assertEqual([e['ticker'] for e in v['entries']], ['ABC'])
        self.assertIn('listed twice', notes[0])
        many = [dict(good, ticker=f"T{i}") for i in range(7)]
        v, notes = agent.validate('trade_plan', self.doc(many), DAY, LIMITS)
        self.assertEqual(len(v['entries']), agent.TRADE_PLAN_MAX)
        for bad in (dict(good, stop=10), dict(good, target=9), dict(good, buy=True), dict(good, buy=-1)):
            v, notes = agent.validate('trade_plan', self.doc([bad, dict(good, ticker='XYZ')]), DAY, LIMITS)
            self.assertEqual([e['ticker'] for e in v['entries']], ['XYZ'])
            self.assertTrue(notes[0].startswith('ABC left out: '))
        with self.assertRaises(agent.DecisionError):
            agent.validate('trade_plan', self.doc(['ABC']), DAY, LIMITS)
        with self.assertRaises(agent.DecisionError):
            agent.validate('trade_plan', dict(self.doc([good]), phase='night'), DAY, LIMITS)

    def test_rows_and_phases(self):
        self.assertEqual(agent.own_trade_rows(self.root, NOW, self.cfg, 'regular', []), [])
        e = {'ticker': 'XYZ', 'buy': 20, 'stop': 19, 'target': 23, 'reason': 'bounce'}
        self.write('trade_plan', '20261102_080000', self.doc([e], phase='pre'),
                   mtime=NOW - datetime.timedelta(hours=2))            # old: a trade plan stays for the day
        rows = agent.own_trade_rows(self.root, NOW, self.cfg, 'regular', [{'Ticker': 'XYZ', 'Day_Trade_Score': 80}])
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r['Model'], r['Buy_Start'], r['Stop_Exit'], r['Sell_Target_1'], r['Reward_Risk'],
                          r['Day_Trade_Score'], r['Session_Phase']), ('ai_trader', 20, 19, 23, 3.0, 80, 'regular'))
        self.assertEqual(agent.own_trade_rows(self.root, NOW, self.cfg, 'pre', []) != [], True)
        self.write('trade_plan', '20261102_093000', self.doc([e], phase='post'))
        self.assertEqual(agent.own_trade_rows(self.root, NOW, self.cfg, 'regular', []), [])   # a post plan: not yet
        self.assertEqual(agent.plan_applies('pre', 'post'), True)
        self.assertEqual(agent.plan_applies('post', 'pre'), False)
        c = agent.controls(self.root, NOW, self.cfg, LIMITS, 'post')
        self.assertEqual(c.summary()['trades'], ['XYZ'])

    def test_kill_and_agent_off(self):
        e = {'ticker': 'XYZ', 'buy': 20, 'stop': 19, 'target': 23}
        self.write('trade_plan', '20261102_093000', self.doc([e]))
        self.assertEqual(len(agent.own_trade_rows(self.root, NOW, self.cfg, 'regular', [])), 1)
        self.assertEqual(agent.own_trade_rows(self.root, NOW, agent.agent_config({}), 'regular', []), [])   # off
        agent.kill_path(self.root).write_text('')
        self.assertEqual(agent.killed(self.root), 'killed: agent/KILL')
        self.assertEqual(agent.own_trade_rows(self.root, NOW, self.cfg, 'regular', []), [])

    def test_registry_keys(self):
        self.assertIn('own_trades', registry.AGENT_KEYS)
        self.assertIn('live_ok', registry.AGENT_KEYS)


class SipFreeContextTests(CoreCase):
    """11/30 (DEV twin of osa_prod ab396e5): etc/agent_sip_free.on strips the SIP's judgment from the context's lists
    and adds the unranked movers pool of the main root's newest gainers scan, which the agent may name too."""

    def setUp(self):
        super().setUp()
        self.croot = self.root / 'cores' / 'claude_ai'
        os.environ['OSA_CORE_MAIN_DATA'] = str(self.main)      # as registry.activate sets it for a dev core
        rep = self.croot / 'screeners' / 'sip' / 'reports'
        rep.mkdir(parents=True)
        (rep / 'sip_daytrade_top10.csv').write_text(
            'Ticker,DT_Rank,Day_Trade_Score,Buy_Start,Stop_Exit,Reasons,Change,RVOL\nABC,1,80,9.8,9.2,why,0.05,3\n')
        drv = self.main / 'var' / 'osa_sip_run_cpp' / 'driver'
        (drv / '20261102_0900' / 'inputs').mkdir(parents=True)
        (drv / '20261102_0900' / 'inputs' / 'gainers.csv').write_text('Ticker,Change\nOLD,0.9\n')
        (drv / '20261102_0950' / 'inputs').mkdir(parents=True)
        (drv / '20261102_0999').mkdir()                 # no gainers.csv: not a scan
        rows = ['Ticker,Price,Change,Volume,Score'] + [f"M{i:02d},{5 + i},{i / 100:.2f},1000,99" for i in range(45)]
        (drv / '20261102_0950' / 'inputs' / 'gainers.csv').write_text('\n'.join(rows) + '\n')

    def test_off_keeps_the_lists_and_no_movers(self):
        p = agent.build_context(self.croot, 'pick_review', NOW)
        self.assertNotIn('movers', p)
        self.assertEqual(p['lists']['sip_daytrade_top10'][0]['DT_Rank'], '1')

    def test_on_strips_judgment_and_adds_movers(self):
        (self.croot / 'etc').mkdir()
        (self.croot / 'etc' / 'agent_sip_free.on').write_text('')
        p = agent.build_context(self.croot, 'pick_review', NOW)
        self.assertEqual(p['lists']['sip_daytrade_top10'], [{'Ticker': 'ABC', 'Change': '0.05', 'RVOL': '3'}])
        names = [r['Ticker'] for r in p['movers']]
        self.assertEqual(names, sorted(f"M{i:02d}" for i in range(5, 45)))      # the top 40 movers, ticker order
        self.assertNotIn('Score', p['movers'][0])                               # raw market data only
        self.assertEqual(p['movers'][0], {'Ticker': 'M05', 'Price': '10', 'Change': '0.05', 'Volume': '1000'})
        self.assertEqual(agent.movers_pool(self.root / 'nowhere'), [])

    def test_runner_lets_the_agent_name_a_mover(self):
        (self.croot / 'etc').mkdir()
        (self.croot / 'etc' / 'agent_sip_free.on').write_text('')
        now = datetime.datetime.now().replace(microsecond=0)

        def fake(argv, cwd, timeout):
            name = argv[2].split('The context file is ')[1].split('.json')[0] + '.json'
            ctx = json.loads(Path(name).read_text())
            Path(ctx['decision_file']).write_text(json.dumps(
                {'schema': 'pick_review/1', 'day': ctx['day'], 'phase': 'regular', 'side': 'long',
                 'keep': ['M44', 'ABC', 'NOPE'], 'context': ctx['context_file']}))
            return types.SimpleNamespace(returncode=0, stdout='{}', stderr='')
        out = agent_runner.run(self.core(), 'pick_review', now, settings=TradeSettings(), claude_runner=fake)
        self.assertEqual(out['status'], 'applied', out)
        self.assertEqual(out['notes'], ['not on the list, ignored: NOPE'])


class CommandBackendTests(unittest.TestCase):
    """11/24: any other AI agent's CLI plugs in as backend 'command' (agent.command argv, reply file / stdout)."""

    def setUp(self):
        from unittest import mock
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        patcher = mock.patch.dict(os.environ, {'OSA_DEV_DATA': str(self.dir)})     # the agent writes only under it
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ctx = self.dir / 'context_trade_plan_x.json'
        self.ctx.write_text('{}')
        self.dec = self.dir / 'trade_plan_x.json'

    def tearDown(self):
        self.tmp.cleanup()

    def test_argv_and_stdout_reply(self):
        cfg = {'command': ['other-ai', 'exec', '--cd', '{folder}', '{prompt}'], 'reply': 'stdout', 'auth': 'cli'}
        argv = agent_runner.command_argv(cfg, 'P', self.ctx, self.dec)
        self.assertEqual(argv[:4], ['other-ai', 'exec', '--cd', str(self.dir.resolve())])
        self.assertTrue(argv[4].startswith('P\n\nThe context file is ') and argv[4].endswith('on standard output.'))
        seen = {}

        def runner(a, cwd, timeout, env):
            seen.update(cwd=cwd, env=env)
            return types.SimpleNamespace(returncode=0, stdout='```json\n{"schema": "trade_plan/1"}\n```', stderr='')
        out = agent_runner.run_command(cfg, 'P', self.ctx, self.dec, runner, env={'PATH': '/bin'})
        self.assertEqual(out, {'backend': 'command', 'ok': True, 'rc': 0})
        self.assertEqual(json.loads(self.dec.read_text()), {'schema': 'trade_plan/1'})
        self.assertNotIn('ANTHROPIC_API_KEY', seen['env'])          # cli: the tool's own login, no key handed over
        self.assertIn('"rc": 0', (self.dir / 'runs.log').read_text())
        bad = lambda a, cwd, timeout, env: types.SimpleNamespace(returncode=0, stdout='no', stderr='')  # noqa: E731
        self.assertIn('not JSON', agent_runner.run_command(cfg, 'P', self.ctx, self.dec, bad, env={})['why'])

    def test_key_handed_in_its_variable(self):
        cfg = {'command': ['x', '{decision_file}'], 'auth': 'api_key', 'key_env': 'OTHER_AI_KEY'}
        seen = {}

        def runner(a, cwd, timeout, env):
            seen.update(argv=a, env=env)
            return types.SimpleNamespace(returncode=0, stdout='', stderr='')
        agent_runner.run_command(cfg, 'P', self.ctx, self.dec, runner, env={'OTHER_AI_KEY': 'k-test-not-real'})
        self.assertEqual(seen['env']['OTHER_AI_KEY'], 'k-test-not-real')
        self.assertEqual(seen['argv'][1], str(self.dir.resolve() / self.dec.name))
        with self.assertRaisesRegex(agent_runner.AgentRunError, 'OTHER_AI_KEY is not set .*check other_ai'):
            agent_runner.run_command(cfg, 'P', self.ctx, self.dec, runner, env={})
        # 12/10/2026: a configured agent.key_file is refused, even with the key in the environment
        key = self.dir / 'other_key'
        key.write_text('k-test-not-real')
        key.chmod(0o600)
        with self.assertRaisesRegex(agent_runner.AgentRunError, r'^plaintext key file refused \(agent\.key_file\)'):
            agent_runner.run_command(dict(cfg, key_file=str(key)), 'P', self.ctx, self.dec, runner,
                                     env={'OTHER_AI_KEY': 'k-test-not-real'})
        self.assertEqual(registry.key_gate({'agent': dict(cfg, enabled=True, backend='command')},
                                           env={'OTHER_AI_KEY': 'k'}), '')
        self.assertEqual(registry.key_gate({'agent': dict(cfg, enabled=True, backend='command')}, env={}), 'no API key')
        self.assertTrue(registry.key_gate({'agent': dict(cfg, enabled=True, backend='command', key_file=str(key))},
                                          env={'OTHER_AI_KEY': 'k'}).startswith('plaintext key file refused (agent.key_file): '))
        self.assertTrue(registry.key_gate({'agent': dict(cfg, enabled=True, auth='cli', key_file='~/k')},
                                          env={}).startswith('plaintext key file refused (agent.key_file): '))

    def test_manifest_checks(self):
        ok = {'enabled': True, 'backend': 'command', 'command': ['x'], 'reply': 'stdout', 'auth': 'cli'}
        registry.check_manifest(dict(registry.MANIFEST_DEFAULTS, agent=ok), False, 'c')
        for bad in (dict(ok, command=[]), dict(ok, reply='mail'), dict(ok, command=['x', 1])):
            with self.assertRaises(registry.CoreError):
                registry.check_manifest(dict(registry.MANIFEST_DEFAULTS, agent=bad), False, 'c')


class AuthAndWindows(unittest.TestCase):
    """11/24: agent.auth 'cli' (the logged-in Claude Code, as a Remote Control session) needs no key; agent.windows"""

    def test_key_gate(self):
        from osa_sip.cores import registry
        with tempfile.TemporaryDirectory() as t:
            none = Path(t) / 'no_key'
            self.assertEqual(registry.key_gate({'agent': {'enabled': True}}, env={}, key_file=none), 'no API key')
            self.assertEqual(registry.key_gate({'agent': {'enabled': True, 'auth': 'cli'}}, env={}, key_file=none), '')
            self.assertEqual(registry.key_gate({'agent': {'enabled': True, 'auth': 'cli', 'backend': 'api'}}, env={}, key_file=none),
                             'no API key')
            self.assertEqual(registry.key_gate({'agent': {'enabled': False}}, env={}, key_file=none), '')

    def test_windows(self):
        import datetime as dt
        from osa_sip.cores import agent as A
        cfg = {'windows': [['07:30', '08:30'], ['09:30', '10:30']]}
        at = lambda h, m: dt.datetime(2026, 11, 25, h, m)      # noqa: E731
        self.assertEqual(A.outside_windows(cfg, at(7, 30)), '')
        self.assertEqual(A.outside_windows(cfg, at(10, 29)), '')
        self.assertEqual(A.outside_windows(cfg, at(8, 30)), 'outside the agent windows (07:30-08:30, 09:30-10:30) at 08:30')
        self.assertEqual(A.outside_windows({'windows': []}, at(3, 0)), '')
        self.assertEqual(A.outside_windows({'windows': [['7:30', '8:30']]}, at(3, 0)), '')     # malformed: left out


class DailyJobsTests(unittest.TestCase):
    """11/24: the crontab's scoreboard and bounce list lines run from the SIP manager (DailyJobs)."""

    def test_once_a_day_from_at(self):
        with tempfile.TemporaryDirectory() as t:
            started = []
            jobs = sipm.DailyJobs({'daily_jobs': [{'name': 'b', 'at': '20:45', 'script': '{repo}/x.sh', 'args': ['refresh']},
                                                  {'name': 'bad', 'at': 'soon', 'script': 'y'}]},
                                  '/repo', t, os.path.join(t, 'state'),
                                  runner=lambda a, out: started.append(a) or types.SimpleNamespace(poll=lambda: 0, pid=1))
            day = datetime.date(2026, 11, 2)

            def at(h, m):
                return time.mktime(datetime.datetime.combine(day, datetime.time(h, m)).timetuple())
            jobs.tick(at(20, 44), lambda d: True)
            self.assertEqual(started, [])
            jobs.tick(at(20, 46), lambda d: True)
            self.assertEqual(started, [['/repo/x.sh', 'refresh']])
            jobs.tick(at(20, 50), lambda d: True)
            again = sipm.DailyJobs({'daily_jobs': jobs.jobs}, '/repo', t, os.path.join(t, 'state'),
                                   runner=lambda a, out: started.append(a))
            again.tick(at(20, 55), lambda d: True)                  # a restarted manager: not twice a day
            self.assertEqual(len(started), 1)
            jobs.tick(at(21, 50), lambda d: True)                   # past the hour
            self.assertEqual(len(started), 1)


class CostTests(unittest.TestCase):
    """11/24: every agent run's cost (costs.jsonl) and the daily cap agent.max_cost_usd_per_day."""

    def test_cost_record_and_cap(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(agent_runner.stdout_cost('{"total_cost_usd": 0.51}'), 0.51)
            self.assertIsNone(agent_runner.stdout_cost('not json'))
            self.assertEqual(agent_runner.cost_cap({'max_cost_usd_per_day': 1}, t), '')
            agent_runner.record_cost(t, 'trade_plan', {'backend': 'claude_code', 'cost_usd': 0.6})
            agent_runner.record_cost(t, 'trade_plan', {'backend': 'claude_code'})          # no cost: no line
            agent_runner.record_cost(t, 'trade_plan', {'backend': 'claude_code', 'cost_usd': 0.5})
            self.assertAlmostEqual(agent_runner.cost_today(t), 1.1)
            self.assertEqual(agent_runner.cost_cap({'max_cost_usd_per_day': 1}, t), 'daily AI cost cap $1 reached ($1.10 today)')
            self.assertEqual(agent_runner.cost_cap({}, t), '')
            usage = types.SimpleNamespace(input_tokens=10000, output_tokens=3000, cache_read_input_tokens=0,
                                          cache_creation_input_tokens=0)
            self.assertEqual(agent_runner.api_cost({'price_usd_per_mtok': {'in': 4, 'out': 20}}, usage), 0.1)



class AiKeysTests(unittest.TestCase):
    """12/11 decision D3 (osa_sip/ai_keys.py): the managers hold the AI keys privately (a pipe, never their environment);
    only an agent job that needs a key gets that one key. Made-up values only."""

    def setUp(self):
        from unittest import mock
        from osa_sip import ai_keys
        self.ak = ai_keys
        env = {k: v for k, v in os.environ.items() if k not in ai_keys.DEFAULT_NAMES and k != ai_keys.FD_VAR}
        for patcher in (mock.patch.dict(os.environ, env, clear=True), mock.patch.dict(ai_keys._held, {}, clear=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_take_reads_the_pipe_and_clears_the_environment(self):
        r, w = os.pipe()
        os.write(w, b'ANTHROPIC_API_KEY=FAKE-PIPE-AAAA\nbad name=x\nGEMINI_API_KEY=  \n')
        os.close(w)
        os.environ.update({self.ak.FD_VAR: str(r), 'GEMINI_API_KEY': 'FAKE-ENV-GGGG', 'ANTHROPIC_API_KEY': 'FAKE-ENV-AAAA'})
        self.ak.take()
        self.assertEqual(self.ak.held_names(), ['ANTHROPIC_API_KEY', 'GEMINI_API_KEY'])
        self.assertEqual(self.ak.get('ANTHROPIC_API_KEY'), 'FAKE-PIPE-AAAA')     # the pipe wins over the environment
        self.assertEqual(self.ak.get('GEMINI_API_KEY'), 'FAKE-ENV-GGGG')
        for k in ('ANTHROPIC_API_KEY', 'GEMINI_API_KEY', self.ak.FD_VAR):
            self.assertNotIn(k, os.environ)
        with self.assertRaises(OSError):
            os.fstat(r)                                                         # the pipe is closed
        self.assertTrue(self.ak.present('ANTHROPIC_API_KEY'))
        self.assertEqual(self.ak.view()['GEMINI_API_KEY'], 'FAKE-ENV-GGGG')

    def test_agent_key_name_and_child_env(self):
        n = self.ak.agent_key_name
        self.assertEqual(n(None), '')
        self.assertEqual(n({'enabled': False}), '')
        self.assertEqual(n({'enabled': True}), 'ANTHROPIC_API_KEY')
        self.assertEqual(n({'enabled': True, 'auth': 'cli'}), '')                         # the logged-in CLI: none
        self.assertEqual(n({'enabled': True, 'auth': 'cli', 'backend': 'api'}), 'ANTHROPIC_API_KEY')
        self.assertEqual(n({'enabled': True, 'key_env': 'GEMINI_API_KEY'}), 'GEMINI_API_KEY')
        self.ak._held.update(ANTHROPIC_API_KEY='FAKE-A-1', GEMINI_API_KEY='FAKE-G-1')
        base = {'PATH': '/bin', 'ANTHROPIC_API_KEY': 'FAKE-LEAK', 'OSA_AI_KEYS_FD': '9'}
        self.assertEqual(self.ak.child_env(base), {'PATH': '/bin'})
        self.assertEqual(self.ak.child_env(base, 'GEMINI_API_KEY'), {'PATH': '/bin', 'GEMINI_API_KEY': 'FAKE-G-1'})
        self.assertFalse(self.ak.inject({}, 'not a key'))

    def test_agent_job_gets_its_key_a_plain_child_none(self):
        """The real spawn path: AgentJobs._spawn hands the job its one key; a child started with the manager's own
        environment (after take) has none."""
        import subprocess
        os.environ['ANTHROPIC_API_KEY'] = 'FAKE-SPAWN-KEY'
        self.ak.take()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / 'seen'
        script = Path(tmp.name) / 'job.sh'
        script.write_text('#!/bin/bash\necho "${ANTHROPIC_API_KEY:-none} ${GEMINI_API_KEY:-none}" >> "$1"\n')
        script.chmod(0o700)
        for key_name in ('ANTHROPIC_API_KEY', ''):
            jobs = sipm.AgentJobs('ai', '/repo', tmp.name, key_name=key_name)
            jobs._spawn([str(script), str(out)]).wait(30)
        subprocess.run([str(script), str(out)], check=True)                    # any other child of the manager
        self.assertEqual(out.read_text().split('\n')[:3], ['FAKE-SPAWN-KEY none', 'none none', 'none none'])

    def test_for_core_takes_the_key_name_from_the_agent_config(self):
        from unittest import mock
        core = types.SimpleNamespace(production=False, name='deimos',
                               manifest={'agent': {'enabled': True, 'auth': 'cli'}})
        with mock.patch.object(registry, 'resolve', lambda *a, **k: core):
            self.assertEqual(sipm.AgentJobs.for_core('/repo', '/logs').key_name, '')
            core.manifest['agent'] = {'enabled': True, 'key_env': 'GEMINI_API_KEY'}
            self.assertEqual(sipm.AgentJobs.for_core('/repo', '/logs').key_name, 'GEMINI_API_KEY')


if __name__ == '__main__':
    unittest.main()
