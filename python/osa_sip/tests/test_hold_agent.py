# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Claude_AI hold cores of TAM and FAM (osa_sip/cores/hold_agent.py): schemas, tighten-only clamps, the fallback
(no change), the hold trader applying the decisions, the backends (mocked, never a model call):
python3 -m unittest tests.test_hold_agent (from python/osa_sip)
"""

import datetime
import io
import json
import os
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import hold  # noqa: E402
from osa_sip.cores import hold_agent as ha  # noqa: E402
import test_hold_trader as T  # noqa: E402

DAY = T.MON
CFG = ha.agent_config({'enabled': True})


def write_decision(root, point, doc, key=None, model='tam', when=None, context_at=None):
    when = when or datetime.datetime.combine(DAY, datetime.time(9, 16))
    key = key or (when.strftime('%Y%m%d_%H%M%S') if point in ha.STAMPED else DAY.isoformat())
    folder = ha.day_dir(root, model, DAY)
    folder.mkdir(parents=True, exist_ok=True)
    if context_at is not None:
        (folder / 'context_x.json').write_text(json.dumps({'created': context_at.isoformat()}))
        doc = dict(doc, context='context_x.json')
    path = ha.decision_path(root, model, DAY, point, key)
    path.write_text(json.dumps(doc))
    ts = time.mktime(when.timetuple())
    os.utime(path, (ts, ts))
    return path


def doc(point, **kw):
    return dict({'schema': f'hold_{point}/1', 'day': DAY.isoformat(), 'model': 'tam', 'side': 'long'}, **kw)


LIMITS = {'tickers': {'ABC', 'XYZ'}, 'plans': {'ABC': {'stop': 44.0, 'targets': [54.0, 58.0, 63.0],
                                                       'max_hold': datetime.date(2027, 1, 29), 'last': 50.0}}}


class ValidateTests(unittest.TestCase):
    def test_tighten_only(self):
        v, notes = ha.validate('entry_review', doc('entry_review', tickers={'ABC': {'size_factor': 3.0}}), DAY, 'tam',
                               LIMITS)
        self.assertEqual(v['tickers']['ABC']['size_factor'], 1.0)
        v, notes = ha.validate('plan_adjust', doc('plan_adjust', tickers={'ABC': {
            'stop': 40.0, 'targets': [60.0, 57.0], 'max_hold': '2027-06-01'}}), DAY, 'tam', LIMITS)
        a = v['tickers']['ABC']
        self.assertNotIn('stop', a)                         # a lower stop: ignored (never widened)
        self.assertEqual(a['targets'], [54.0, 57.0])        # Sell 1 kept at the plan's, Sell 2 lowered
        self.assertNotIn('max_hold', a)                     # later: ignored
        self.assertEqual(len(notes), 3)
        v, _ = ha.validate('plan_adjust', doc('plan_adjust', tickers={'ABC': {'stop': 49.0, 'max_hold': '2026-12-01'}}),
                           DAY, 'tam', LIMITS)
        self.assertEqual((v['tickers']['ABC']['stop'], v['tickers']['ABC']['max_hold']), (49.0, '2026-12-01'))
        v, notes = ha.validate('pick_review', doc('pick_review', keep=['ABC', 'NEW'], drop=[{'ticker': 'XYZ'}]), DAY,
                               'tam', LIMITS)
        self.assertEqual((v['keep'], list(v['drop'])), (['ABC'], ['XYZ']))         # cannot add a stock

    def test_refused_documents(self):
        for bad in (doc('entry_review', tickers={}, extra=1), dict(doc('entry_review', tickers={}), side='short'),
                    dict(doc('entry_review', tickers={}), model='fam'), dict(doc('entry_review', tickers={}),
                                                                             schema='entry_review/1'),
                    doc('warning_review', tickers={'ABC': {'act': 'buy'}})):
            point = 'warning_review' if 'act' in json.dumps(bad) else 'entry_review'
            with self.assertRaises(ha.DecisionError):
                ha.validate(point, bad, DAY, 'tam', LIMITS)


class ReadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        _dev = mock.patch.dict(os.environ, {'OSA_DEV_DATA': str(self.root)})    # DEV's data root: the dev cores'
        _dev.start()
        self.addCleanup(_dev.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_fallbacks_and_controls(self):
        now = datetime.datetime.combine(DAY, datetime.time(9, 40))
        c = ha.controls(self.root, 'tam', now, CFG, LIMITS)
        self.assertEqual((c.hold, c.sizes, c.drop), ({}, {}, {}))     # no files: no change
        write_decision(self.root, 'entry_review', doc('entry_review', tickers={'ABC': {'hold': True}}),
                       when=datetime.datetime.combine(DAY, datetime.time(9, 45)),
                       context_at=datetime.datetime.combine(DAY, datetime.time(9, 15)))
        c = ha.controls(self.root, 'tam', now, CFG, LIMITS)
        self.assertEqual(c.hold, {})                                   # 30 min after its context: late
        recs = [json.loads(l) for l in (ha.day_dir(self.root, 'tam', DAY) / 'decisions.jsonl').read_text().splitlines()]
        self.assertTrue(recs[-1]['why'].startswith('late'))
        write_decision(self.root, 'entry_review', doc('entry_review', tickers={'ABC': {'hold': True}}),
                       context_at=datetime.datetime.combine(DAY, datetime.time(9, 15)))
        c = ha.controls(self.root, 'tam', now, CFG, LIMITS)
        self.assertIn('ABC', c.hold)
        (ha.decision_path(self.root, 'tam', DAY, 'entry_review', DAY.isoformat())).write_text('{not json')
        c = ha.controls(self.root, 'tam', now, CFG, LIMITS)
        self.assertEqual(c.hold, {})                                   # invalid: no change


class TraderAgentTests(T.Case):
    def agent_trader(self):
        trader = self.trader()
        trader.agent_fn = lambda now, plans, book: ha.controls(self.root, 'tam', now, CFG,
                                                               ha.limits_for(plans, book))
        return trader

    def test_drop_hold_and_size(self):
        self.plans = [T.plan('ABC'), T.plan('XYZ'), T.plan('QQQ')]
        for p in self.plans:
            self.add_bars(p['product'], T.flat(DAY, 49.5))
        write_decision(self.root, 'pick_review', doc('pick_review', keep=['ABC'], drop=[{'ticker': 'XYZ'}]),
                       when=datetime.datetime.combine(DAY - datetime.timedelta(days=3), datetime.time(20, 50)))
        # a pick review of Friday evening lives in Friday's folder
        src = ha.day_dir(self.root, 'tam', DAY)
        fri = ha.day_dir(self.root, 'tam', DAY - datetime.timedelta(days=3))
        fri.mkdir(parents=True)
        for f in src.glob('pick_review_*'):
            d = json.loads(f.read_text())
            d['day'] = (DAY - datetime.timedelta(days=3)).isoformat()
            (fri / f.name).write_text(json.dumps(d))
            f.unlink()
        write_decision(self.root, 'entry_review', doc('entry_review', tickers={'ABC': {'size_factor': 0.5},
                                                                               'QQQ': {'hold': True}}))
        t = self.agent_trader()
        self.run_at(T.at(DAY, '09:35', 20), t)
        held = {p['ticker']: p for p in t.book['positions'].values()}
        self.assertNotIn('XYZ', held)                                  # dropped in review
        self.assertIn('agent: dropped', ' '.join(t.book['skipped'].values()))
        abc = next(iter(held['ABC']['orders'].values()))
        self.assertEqual(abc['qty'], 12)                               # half of 25
        self.assertEqual(held['QQQ']['orders'], {})                     # held back today

    def test_warning_sell_and_raised_stop(self):
        self.plans = [T.plan('ABC')]
        self.add_bars('ABC', T.flat(DAY, 49.5, **{'11:00': (49.5, 49.6, 47.6, 47.8)}))
        t = self.agent_trader()
        self.run_at(T.at(DAY, '09:35', 20), t)
        self.run_at(T.at(DAY, '10:00', 20), t)
        pos = t.book['positions'][self.plans[0]['id']]
        self.assertEqual(pos['shares'], 25)
        write_decision(self.root, 'plan_adjust', doc('plan_adjust', tickers={'ABC': {'stop': 48.0}}),
                       when=datetime.datetime.combine(DAY, datetime.time(10, 30)))
        self.run_at(T.at(DAY, '10:45', 20), t)
        self.assertEqual(pos['stop'], 48.0)
        self.run_at(T.at(DAY, '11:05', 10), t, 'stops')                 # the 11:00 bar's low 47.60 < 48.00
        self.assertEqual(pos['shares'], 0)

    def test_warning_review_sells(self):
        self.plans = [T.plan('ABC')]
        self.add_bars('ABC', T.flat(DAY, 49.5))
        t = self.agent_trader()
        self.run_at(T.at(DAY, '09:35', 20), t)
        self.run_at(T.at(DAY, '10:00', 20), t)
        write_decision(self.root, 'warning_review', doc('warning_review', tickers={'ABC': {'act': 'sell'}}),
                       when=datetime.datetime.combine(DAY, datetime.time(10, 20)))
        self.run_at(T.at(DAY, '10:30', 20), t)
        self.run_at(T.at(DAY, '10:45', 20), t)
        self.assertNotIn(self.plans[0]['id'], t.book['positions'])
        self.assertIn('agent: warning review sell', t.book['closed'][0]['close_reason'])


class TradePlanTests(T.Case):
    """11/24: an ai_trader hold core's own plans (point trade_plan, agent.own_trades)."""

    def entry(self, **kw):
        e = {'ticker': 'abc', 'entry_low': 49.0, 'entry_high': 50.0, 'stop': 45.0, 'targets': [54.0, 58.0],
             'entry_by': (DAY + datetime.timedelta(days=5)).isoformat(),
             'max_hold': (DAY + datetime.timedelta(days=60)).isoformat(), 'reason': 'pullback to support'}
        e.update(kw)
        return e

    def test_validate(self):
        v, notes = ha.validate('trade_plan', doc('trade_plan', entries=[
            self.entry(), self.entry(ticker='XYZ', stop=49.5), self.entry(ticker='QQQ', targets=[58.0, 54.0]),
            self.entry(ticker='OLD', entry_by=(DAY - datetime.timedelta(days=1)).isoformat()), self.entry()]),
            DAY, 'tam', {})
        self.assertEqual([e['ticker'] for e in v['entries']], ['ABC'])
        self.assertEqual(len(notes), 4)
        self.assertTrue(notes[0].startswith('XYZ left out'))
        with self.assertRaises(ha.DecisionError):
            ha.validate('trade_plan', doc('trade_plan', entries=['ABC']), DAY, 'tam', {})

    def test_own_plans_traded(self):
        write_decision(self.root, 'trade_plan', doc('trade_plan', entries=[self.entry()]),
                       when=datetime.datetime.combine(DAY, datetime.time(9, 16)))
        now = datetime.datetime.combine(DAY, datetime.time(9, 35))
        plans = ha.own_plans(self.root, 'tam', now, CFG)
        self.assertEqual(len(plans), 1)
        p = plans[0]
        self.assertEqual((p['product'], p['stop'], [t['part'] for t in p['targets']], p['max_hold'][:10]),
                         ('ABC', 45.0, [0.5, 1.0], (DAY + datetime.timedelta(days=60)).isoformat()))
        self.assertEqual(ha.own_plans(self.root, 'tam', now - datetime.timedelta(hours=1), CFG), [])   # not issued yet
        self.add_bars('ABC', T.flat(DAY, 49.5))
        t = self.trader()
        t.plans_fn = lambda: ha.own_plans(self.root, 'tam', t.clock(), CFG)
        self.run_at(T.at(DAY, '09:35', 20), t)
        held = {v['ticker']: v for v in t.book['positions'].values()}
        self.assertIn('ABC', held)
        self.assertTrue(held['ABC']['orders'])

    def test_kill_and_agent_off(self):
        write_decision(self.root, 'trade_plan', doc('trade_plan', entries=[self.entry()]),
                       when=datetime.datetime.combine(DAY, datetime.time(9, 16)))
        now = datetime.datetime.combine(DAY, datetime.time(9, 35))
        off = ha.own_plans(self.root, 'tam', now, ha.agent_config({'enabled': False}))
        self.assertEqual(off[0]['entry_by'], off[0]['issued'])          # agent off: never a new buy
        kill = self.root / 'agent' / 'KILL'
        kill.write_text('owner stop\n')
        ts = time.mktime(datetime.datetime.combine(DAY, datetime.time(9, 20)).timetuple())
        os.utime(kill, (ts, ts))
        p = ha.own_plans(self.root, 'tam', now, CFG)[0]
        self.assertEqual(p['entry_by'], f"{DAY.isoformat()}T09:20:00")   # buy-by ends at the kill, the plan stays
        from osa_sip.cores import agent as sa
        self.assertEqual(sa.killed(self.root), 'killed: owner stop')


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        _dev = mock.patch.dict(os.environ, {'OSA_DEV_DATA': str(self.root)})    # DEV's data root: the dev cores'
        _dev.start()
        self.addCleanup(_dev.stop)
        dev = self.root / 'cores' / 'hold' / 'tam' / 'claude_ai'
        (dev / 'trading').mkdir(parents=True)
        (dev / 'trading' / 'hold_settings_tam.json').write_text(json.dumps({'agent': {'enabled': True}}))
        self.core = hold.resolve_core('tam', 'claude_ai', {'OSA_DATA': str(self.root)})
        self.plans = [T.plan('ABC')]

    def tearDown(self):
        self.tmp.cleanup()

    def test_claude_code_backend_mocked(self):
        seen = {}

        def runner(argv, cwd, timeout):
            seen['argv'] = argv
            ctx = json.loads(Path(cwd, sorted(p.name for p in Path(cwd).glob('context_*'))[-1]).read_text())
            self.assertEqual(ctx['decision_schema']['schema'], 'hold_entry_review/1')
            Path(ctx['decision_file']).write_text(json.dumps(dict(
                schema='hold_entry_review/1', day=ctx['day'], model='tam', side='long', context=ctx['context_file'],
                tickers={'ABC': {'hold': True, 'reason': 'earnings'}})))
            return types.SimpleNamespace(returncode=0, stdout='{}', stderr='')
        now = datetime.datetime.now().replace(microsecond=0)
        out = ha.run(self.core, 'tam', 'entry_review', self.plans, {'positions': {}}, {'enabled': True}, now=now,
                     claude_runner=runner)
        self.assertEqual(out['status'], 'applied', out)
        self.assertIn('--disallowedTools', seen['argv'])
        self.assertNotIn('ANTHROPIC_API_KEY', ' '.join(seen['argv']))
        self.assertTrue(str(out['context']).startswith(str(self.core.root / 'agent' / 'hold_tam')))

    def test_api_backend_built_but_off(self):
        self.assertEqual(ha.agent_config({'enabled': True})['backend'], 'claude_code')

        class Client:
            class messages:
                @staticmethod
                def create(**kw):
                    ctx = json.loads(kw['messages'][0]['content'].split('\n', 1)[1].rsplit('\n\nAnswer', 1)[0])
                    text = json.dumps(dict(schema='hold_pick_review/1', day=ctx['day'], model='tam', side='long',
                                           keep=['ABC']))
                    return types.SimpleNamespace(stop_reason='end_turn',
                                                 content=[types.SimpleNamespace(type='text', text=text)])
        out = ha.run(self.core, 'tam', 'pick_review', self.plans, {'positions': {}},
                     {'enabled': True, 'backend': 'api', 'model': 'set-in-the-hold-settings'}, api_client=Client())
        self.assertEqual(out['status'], 'applied', out)

    def test_never_on_main_and_the_cli_needs_an_agent_core(self):
        from osa_sip.cores import agent_runner
        main = hold.resolve_core('tam', 'main', {'OSA_DATA': str(self.root)})
        with self.assertRaises(agent_runner.AgentRunError):
            ha.run(main, 'tam', 'entry_review', self.plans, {'positions': {}}, {'enabled': True})
        out = io.StringIO()
        rc = hold.main(['agent', '--model', 'tam', '--point', 'entry_review', '--data-dir', str(self.root)],
                       env={'OSA_DATA': str(self.root)}, out=out)
        self.assertEqual(rc, 2)                                            # main has no agent
        self.assertIn('has no agent', out.getvalue())
        out = io.StringIO()
        rc = hold.main(['agent', '--model', 'tam', '--core', 'claude_ai', '--point', 'nope', '--data-dir',
                        str(self.root)], env={'OSA_DATA': str(self.root)}, out=out)
        self.assertEqual((rc, out.getvalue().strip()), (2, 'ERROR: unknown point nope'))


class BlankSlateTests(unittest.TestCase):
    """The hold blank slate (DEV twin of osa_prod 8147350): the blank prompt, the cone, its settings and playbook in
    the context; an applied trade plan writes its playbook, tunes its own settings and leaves screener suggestions."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        _dev = mock.patch.dict(os.environ, {'OSA_DEV_DATA': str(self.root)})    # DEV's data root: the dev cores'
        _dev.start()
        self.addCleanup(_dev.stop)
        self.dev = self.root / 'cores' / 'hold' / 'tam' / 'claude_ai'
        (self.dev / 'trading').mkdir(parents=True)
        self.settings = self.dev / 'trading' / 'hold_settings_tam.json'
        self.settings.write_text(json.dumps({'agent': {'enabled': True, 'blank_slate': True}, 'plan_dollars': 5000.0,
                                             'max_open_plans': 10, 'live_x': 1, 'api_key_name': 'k',
                                             'virtual': {}}))
        self.core = hold.resolve_core('tam', 'claude_ai', {'OSA_DATA': str(self.root)})
        cone = self.root / 'var' / 'internal' / 'screeners' / 'tam' / 'reports' / 'forecast'
        cone.mkdir(parents=True)
        (cone / 'tam_forecast_latest.json').write_text(json.dumps({'stocks': {'ABC': {'p_sell1': 0.6}}}))
        self.plans = [T.plan('ABC')]
        self.seen = {}

    def tearDown(self):
        self.tmp.cleanup()

    def runner(self, extra):
        def run(argv, cwd, timeout):
            ctx = json.loads(Path(cwd, sorted(p.name for p in Path(cwd).glob('context_*'))[-1]).read_text())
            self.seen.update(ctx=ctx, argv=argv)
            Path(ctx['decision_file']).write_text(json.dumps(dict(
                schema='hold_trade_plan/1', day=ctx['day'], model='tam', side='long', context=ctx['context_file'],
                entries=[], **extra)))
            return types.SimpleNamespace(returncode=0, stdout='{}', stderr='')
        return run

    def run_point(self, extra, agent=None, mode='virtual'):
        now = datetime.datetime.now().replace(microsecond=0)
        return ha.run(self.core, 'tam', 'trade_plan', self.plans, {'positions': {}},
                      agent or {'enabled': True, 'blank_slate': True}, now=now, claude_runner=self.runner(extra),
                      settings_path=self.settings, mode=mode, env={'OSA_CORE_MAIN_DATA': str(self.root)})

    def test_context_prompt_and_self_tune(self):
        out = self.run_point({'playbook': '[pullback] buy the 20 day', 'screener_suggestions': [
            {'suggestion': 'add RIOT', 'reason': 'volume'}], 'settings': [
            {'setting': 'plan_dollars', 'value': 4000, 'reason': 'smaller'},
            {'setting': 'max_open_plans', 'value': 'ten'},                  # not the same type
            {'setting': 'live_x', 'value': 2}, {'setting': 'api_key_name', 'value': 'z'},
            {'setting': 'virtual', 'value': {}}, {'setting': 'nope', 'value': 1}]})
        self.assertEqual(out['status'], 'applied', out)
        ctx = self.seen['ctx']
        self.assertEqual(ctx['cone'], {'stocks': {'ABC': {'p_sell1': 0.6}}})
        self.assertEqual(ctx['your_settings']['plan_dollars'], 5000.0)
        self.assertIn('empty', ctx['your_playbook'])
        self.assertIn(ha.prompt_text('trade_plan_blank'), ' '.join(self.seen['argv']))   # the blank-slate prompt
        self.assertEqual([x['setting'] for x in out['self_tune']], ['plan_dollars'])
        self.assertEqual(json.loads(self.settings.read_text())['plan_dollars'], 4000)
        self.assertTrue(list(self.settings.parent.glob('hold_settings_tam.json.bak_self_tune_*')))
        self.assertEqual((self.dev / 'agent' / 'tam_playbook.md').read_text(), '[pullback] buy the 20 day\n')
        sg = (self.root / 'var' / 'osa_agent_learning' / 'screener_suggestions.jsonl').read_text().splitlines()
        self.assertEqual(json.loads(sg[0]), {'core': 'claude_ai', 'model': 'tam', 'suggestion': 'add RIOT',
                                             'reason': 'volume'})

    def test_off_without_the_switch_and_no_tune_in_live(self):
        out = self.run_point({}, agent={'enabled': True})
        self.assertEqual(out['status'], 'applied')
        self.assertNotIn('cone', self.seen['ctx'])
        self.assertNotIn('blank slate', ' '.join(self.seen['argv']))
        out = self.run_point({'settings': [{'setting': 'plan_dollars', 'value': 1.0}]}, mode='live')
        self.assertNotIn('self_tune', out)
        self.assertEqual(json.loads(self.settings.read_text())['plan_dollars'], 5000.0)


def daily(n, start=100.0, step=1.0, vol=1000):
    """n daily bars ["YYYY-MM-DD", o, h, l, c, v], the close rising by step a day, high +1 / low -1."""
    d0 = datetime.date(2026, 1, 1)
    return [[(d0 + datetime.timedelta(days=i)).isoformat(), start + i * step, start + i * step + 1,
             start + i * step - 1, start + i * step, vol] for i in range(n)]


class SipFreeTests(BlankSlateTests):
    """sip_free AI hold cores (DEV twin of osa_prod 5bc1580): bare plans, no cone, the class universe as raw facts."""

    def write_bars(self, doc):
        d = self.root / 'var' / 'osa_hold' / 'tam'
        d.mkdir(parents=True, exist_ok=True)
        (d / 'bars_latest.json').write_text(json.dumps(doc))

    def test_facts_of(self):
        bars = [(b[0], b[2], b[3], b[4], b[5]) for b in daily(70)]
        r = ha.facts_of('ABC', bars)
        self.assertEqual(r, {'ticker': 'ABC', 'date': '2026-03-11', 'close': 169.0, 'chg_5d_pct': 3.0,
                             'chg_20d_pct': 13.4, 'chg_60d_pct': 55.0, 'from_1y_high_pct': -0.6,
                             'from_1y_low_pct': 70.7, 'avg_volume_20d': 1000})
        self.assertIsNone(ha.facts_of('X', []))
        self.assertEqual(set(ha.facts_of('NEW', bars[:3])), {'ticker', 'date', 'close', 'from_1y_high_pct',
                                                              'from_1y_low_pct', 'avg_volume_20d'})

    def test_context_is_free_of_the_model(self):
        self.write_bars({'1d': {'XYZ': daily(30, 50.0), 'ABC': daily(70), 'BAD': 'x', 'NONE': []}})
        out = self.run_point({}, agent={'enabled': True, 'sip_free': True})
        self.assertEqual(out['status'], 'applied', out)
        ctx = self.seen['ctx']
        self.assertNotIn('cone', ctx)
        self.assertEqual(ctx['plans'], [{'ticker': 'ABC', 'last_price': None}])
        self.assertEqual([r['ticker'] for r in ctx['universe']], ['ABC', 'XYZ'])
        self.assertNotIn('score', json.dumps(ctx['universe']))
        self.assertEqual(ctx['sip_free'], ha.SIP_FREE_NOTE)
        self.assertIn('your_settings', ctx)
        self.assertIn(ha.prompt_text('trade_plan_blank'), ' '.join(self.seen['argv']))   # the sip_free run's prompt

    def test_universe_from_three_sources(self):
        """osa_prod 6ad9e50: the model's bars, then the watched stocks' newest daily bars, then the screener table's
        market columns (never its score, rating or reasons), the first source that has a stock."""
        self.write_bars({'1d': {'ABC': daily(70)}})
        for t, stamp, close in (('RIOT', '20261128', 10.0), ('RIOT', '20261201', 12.0), ('ABC', '20261201', 1.0)):
            d = self.root / 'all_stocks' / t
            d.mkdir(parents=True, exist_ok=True)
            rows = ['Date,Open,High,Low,Close,Volume'] + [f"2026-11-{i + 1:02d},1,{close + 1},{close - 1},{close},500"
                                                         for i in range(25)]
            (d / f"{t}_bars_{stamp}.csv").write_text('\n'.join(rows) + '\n')
        (self.root / 'all_stocks' / 'NOBARS').mkdir()
        rep = self.root / 'screeners' / 'tam' / 'reports'
        rep.mkdir(parents=True)
        (rep / 'tam_candidates.csv').write_text(
            'Ticker,Score,Rating,Price,RSI_14,Sector,Next_Earnings,Reasons\n'
            'CRCL,88,BUY,101.23456,55.5,"Financial, Services",2026-12-10,"strong, trend"\n'
            'RIOT,70,HOLD,99,40,Tech,,x\n'
            'PLTR,60,HOLD,,61.2,Tech,,y\n')
        u = {r['ticker']: r for r in ha.hold_universe(self.root, 'tam')}
        self.assertEqual(list(u), ['ABC', 'CRCL', 'PLTR', 'RIOT'])
        self.assertEqual(u['ABC']['close'], 169.0)                  # the model's bars first
        self.assertEqual((u['RIOT']['close'], u['RIOT']['chg_20d_pct']), (12.0, 0.0))   # the newest file, not the table
        self.assertEqual(u['CRCL'], {'ticker': 'CRCL', 'close': 101.235, 'rsi_14': 55.5,
                                     'sector': 'Financial, Services', 'next_earnings': '2026-12-10'})
        self.assertEqual(u['PLTR'], {'ticker': 'PLTR', 'rsi_14': 61.2, 'sector': 'Tech'})

    def test_no_bars_no_universe(self):
        self.run_point({}, agent={'enabled': True, 'sip_free': True})
        self.assertEqual(self.seen['ctx']['universe'], [])


if __name__ == '__main__':
    unittest.main()
