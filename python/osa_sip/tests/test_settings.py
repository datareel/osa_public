# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the settings catalog, store and impact panels, and a headless check of the GUI
(python/osa_sip): python3 -m unittest tests.test_settings

Nothing here touches the real settings files: every test works in a temporary directory, and the GUI
test needs a display (it is skipped without one) and is pointed at that directory too.
"""

import copy
import dataclasses
import datetime
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

os.environ['TZ'] = 'America/New_York'
time.tzset()
os.environ['OSA_SETTINGS_TEST'] = '1'
# Offline: never the user's own live data, broker keys or upload key
for _name in ('FINVIZ_AUTH_TOKEN', 'WEBULL_PAPER_APP_KEY', 'WEBULL_PAPER_APP_SECRET', 'WEBULL_LIVE_APP_KEY',
              'WEBULL_LIVE_APP_SECRET', 'OSA_UPLOAD_KEY', 'OSA_DATA', 'OSAdata', 'OSAvar', 'OSA_SETTINGS_DIR',
              'OSA_SIP_MANAGER_DIR'):
    os.environ.pop(_name, None)

from osa_sip import manager as mgr                        # noqa: E402
from osa_sip import settings_catalog as catalog           # noqa: E402
from osa_sip import settings_impact as impact             # noqa: E402
from osa_sip import settings_store as store               # noqa: E402
from osa_sip.broker.settings import TradeSettings         # noqa: E402

TODAY = datetime.date(2026, 10, 26)
NEWS_TABS = ['news-queue', 'news-hot']


class TempCase(unittest.TestCase):
    """A temporary $OSA_DATA, manager folder and change store."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / 'osa_data'
        self.manager_dir = self.root / 'var' / 'osa_sip_manager'
        (self.data_dir / 'trading').mkdir(parents=True)
        self.manager_dir.mkdir(parents=True)
        self.store = store.ChangeStore(self.root / 'osa_settings')
        self.trader = store.TraderTarget(store.TraderTarget.default_path(self.data_dir))
        self.manager = store.ManagerTarget(store.ManagerTarget.default_path(self.manager_dir))
        self.addCleanup(self.tmp.cleanup)

    def write(self, target, overrides):
        target.path.parent.mkdir(parents=True, exist_ok=True)     # etc/osa_sip_manager on a fresh root (install n)
        target.path.write_text(json.dumps(overrides, indent=2) + '\n', encoding='utf-8')
        return target.read()

    def save(self, target, overrides, note='because', **kw):
        return self.store.save(target, overrides, note, target.read().sha, **kw)


class CatalogTest(unittest.TestCase):
    def test_every_trader_setting_is_explained(self):
        keys = {f.name for f in dataclasses.fields(TradeSettings)}
        self.assertEqual(sorted(keys), sorted(catalog.TRADER),
                         'every TradeSettings field needs an entry in settings_catalog.TRADER_GROUPS')

    def test_every_manager_setting_is_explained(self):
        keys = set(mgr.DEFAULT_CONFIG)
        self.assertEqual(sorted(keys), sorted(catalog.MANAGER),
                         'every manager DEFAULT_CONFIG key needs an entry in MANAGER_GROUPS')

    def test_each_setting_says_what_it_is_and_what_it_changes(self):
        for name, group in (('trader', catalog.TRADER), ('manager', catalog.MANAGER)):
            for key, spec in group.items():
                self.assertTrue(spec.label and spec.help, f"{name}.{key} has no label or help")
                self.assertTrue(spec.help.endswith('.'), f"{name}.{key}: help should be a sentence")

    def test_live_settings_are_named_on_the_settings_they_replace(self):
        live = TradeSettings().live_settings()
        for key, spec in catalog.TRADER.items():
            if spec.live:
                self.assertIn(spec.live, catalog.TRADER, f"{key} names an unknown live setting")
        # the limits live mode really replaces
        for key in ('max_position_dollars', 'max_open_positions', 'max_risk_per_trade', 'max_daily_loss',
                    'max_orders_per_day'):
            self.assertTrue(catalog.TRADER[key].live, f"{key} is replaced in live mode but doesn't say so")
        self.assertEqual(live.max_position_dollars, TradeSettings().live_position_dollars)


class TargetTest(TempCase):
    def test_reads_defaults_when_there_is_no_file(self):
        loaded = self.trader.read()
        self.assertFalse(loaded.exists)
        self.assertEqual(loaded.overrides, {})
        self.assertEqual(self.trader.effective({})['max_open_positions'], TradeSettings().max_open_positions)

    def test_effective_settings_merge_the_file_over_the_defaults(self):
        self.write(self.trader, {'max_open_positions': 5})
        eff = self.trader.effective(self.trader.read().overrides)
        self.assertEqual(eff['max_open_positions'], 5)
        self.assertEqual(eff['max_orders_per_day'], TradeSettings().max_orders_per_day)

    def test_manager_comments_are_kept_and_the_trader_refuses_them(self):
        self.write(self.manager, {'_about': 'notes', 'tick_sec': 3})
        loaded = self.manager.read()
        self.assertEqual(loaded.comments, {'_about': 'notes'})
        self.assertEqual(loaded.overrides, {'tick_sec': 3})
        self.assertIn('_about', self.manager.render(loaded.overrides, loaded.comments))
        self.write(self.trader, {'_note': 'x'})
        self.assertIn('refuses', self.trader.read().error)

    def test_broken_json_is_reported_not_raised(self):
        self.trader.path.write_text('{nope', encoding='utf-8')
        self.assertIn('not valid JSON', self.trader.read().error)

    def test_rendered_file_keeps_the_settings_order_of_the_program(self):
        text = self.trader.render({'max_daily_loss': 10.0, 'min_price': 2.0}, {})
        self.assertLess(text.index('max_daily_loss'), text.index('min_price'))


class TraderCheckTest(TempCase):
    def check(self, **overrides):
        return self.trader.check(overrides)

    def test_the_defaults_are_valid(self):
        self.assertEqual(self.check().errors, [])

    def test_unknown_and_out_of_range_settings_are_errors(self):
        self.assertIn('unknown settings: nope', self.check(nope=1).errors[0])
        self.assertTrue(any('max_open_positions' in e for e in self.check(max_open_positions=-1).errors))
        self.assertTrue(any('whole number' in e for e in self.check(max_open_positions=2.5).errors))
        self.assertTrue(any('goal_period' in e for e in self.check(goal_period='hourly').errors))
        self.assertTrue(any('entry_start' in e for e in self.check(entry_start='9:35').errors))

    def test_the_times_of_the_day_must_be_in_order(self):
        errors = self.check(entry_start='12:00', entry_end='10:00').errors
        self.assertTrue(any('Regular session' in e for e in errors), errors)
        self.assertTrue(any('before 16:00' in e for e in self.check(flatten_at='16:30').errors))
        ext = self.check(extended_hours=True, post_entry_start='15:00')
        self.assertTrue(any('16:00-20:00' in e for e in ext.errors), ext.errors)
        self.assertEqual(self.check(extended_hours=False, post_entry_start='15:00').errors, [],
                         'the after-hours times only matter with extended hours on')

    def test_a_goal_with_no_edge_is_refused_like_the_trader_refuses_it(self):
        errors = self.check(goal_win_rate=0.2, goal_reward_risk=1.0).errors
        self.assertTrue(any('no edge' in e for e in errors), errors)
        self.assertEqual(self.check(goal_enabled=False, goal_win_rate=0.2, goal_reward_risk=1.0).errors, [])

    def test_impossible_combinations_are_errors_and_doubtful_ones_warnings(self):
        self.assertTrue(any('min_price' in e for e in self.check(min_price=10.0, max_price=5.0).errors))
        self.assertTrue(any('score_fair' in e for e in self.check(score_fair=80.0, score_good=60.0).errors))
        c = self.check(max_daily_loss=50.0)
        self.assertEqual(c.errors, [])
        self.assertTrue(any('kill switch' in w for w in c.warnings), c.warnings)
        self.assertTrue(any('15:55' in w for w in self.check(flatten_at='15:30').warnings))

    def test_session_entry_caps_that_the_order_cap_beats_are_flagged(self):
        c = self.check(goal_trades_regular=25, max_orders_per_day=30)
        self.assertEqual(c.errors, [])
        self.assertTrue(any('order cap stops entries first' in w for w in c.warnings), c.warnings)
        quiet = self.check(goal_trades_regular=8, max_orders_per_day=30)
        self.assertFalse(any('order cap' in w for w in quiet.warnings), quiet.warnings)
        # the pre-market and after-hours caps only count with extended hours on
        ext = self.check(extended_hours=True, goal_trades_regular=8, goal_trades_pre=5, max_orders_per_day=30)
        self.assertTrue(any('order cap' in w for w in ext.warnings), ext.warnings)
        self.assertTrue(any('goal_trades_post' in e for e in self.check(goal_trades_post=-1).errors))

    def test_a_file_the_trader_would_refuse_is_never_written(self):
        with self.assertRaises(store.SaveError):
            self.save(self.trader, {'max_open_positions': -1})
        with self.assertRaises(store.SaveError):
            self.save(self.trader, {'webull_app_key': 'secret'})
        self.assertFalse(self.trader.path.exists())

    def test_the_settings_object_matches_what_the_trader_loads(self):
        self.save(self.trader, {'extended_hours': True, 'symbol_denylist': ['agbrf']})
        mine = self.trader.settings(self.trader.read().overrides)
        theirs = TradeSettings.load(self.trader.path)
        self.assertEqual(dataclasses.asdict(mine), dataclasses.asdict(theirs))
        self.assertEqual(mine.symbol_denylist, ['AGBRF'])


class ManagerCheckTest(TempCase):
    def check(self, **overrides):
        return self.manager.check(overrides)

    def test_the_defaults_are_valid(self):
        self.assertEqual(self.check().errors, [])

    def test_the_schedule_is_checked(self):
        self.assertTrue(any('must be before' in e for e in self.check(windows=[['10:00', '09:00', 5]]).errors))
        self.assertTrue(any('minutes >= 1' in e for e in self.check(windows=[['09:00', '10:00', 0]]).errors))
        self.assertTrue(any('overlap' in w for w in
                            self.check(windows=[['09:00', '11:00', 5], ['10:00', '12:00', 15]]).warnings))
        self.assertTrue(any('needs a name' in e for e in self.check(anchors=[{'at': '09:30'}]).errors))
        self.assertTrue(any('publish_within_min' in e for e in
                            self.check(anchors=[{'name': 'open', 'at': '09:30', 'publish_within_min': 0}]).errors))

    def test_profiles_must_name_real_analyzer_options(self):
        errors = self.check(profiles={'full': ['--not-an-option']}).errors
        self.assertTrue(any('not an osa_sip_analyzer.py option' in e for e in errors), errors)
        self.assertEqual(self.check(profiles={'full': ['--candidates', '30'], 'fast': [],
                                              'slim': []}).errors, [])
        self.assertEqual(self.check(extra_args=['--chase-mode', 'atr']).errors, [])
        self.assertTrue(self.check(extra_args=['--nope']).errors)

    def test_profile_order_must_name_profiles(self):
        self.assertTrue(any('not a profile' in e for e in self.check(profile_order=['turbo']).errors))
        c = self.check(profiles=dict(mgr.DEFAULT_CONFIG['profiles'], extra=[]))
        self.assertTrue(any('never used' in w for w in c.warnings), c.warnings)

    def test_a_manager_breaking_setting_is_an_error(self):
        self.assertTrue(any('hang_sec' in e for e in self.check(hang_sec=30, tick_sec=10).errors))

    def test_the_file_is_what_the_manager_loads(self):
        self.save(self.manager, {'tick_sec': 3, 'holidays': ['2026-12-25']})
        loaded = mgr.load_config(str(self.manager.path))
        self.assertEqual(loaded['tick_sec'], 3)
        self.assertEqual(loaded['holidays'], ['2026-12-25'])
        self.assertEqual(loaded['windows'], mgr.DEFAULT_CONFIG['windows'])

    def test_a_partial_dict_setting_keeps_the_other_defaults(self):
        """The manager merges dict settings (but not profiles): the GUI's effective view must match."""
        eff = self.manager.effective({'default_minutes': {'full': 9.0}})
        self.assertEqual(eff['default_minutes'], dict(mgr.DEFAULT_CONFIG['default_minutes'], full=9.0))


class StoreTest(TempCase):
    def test_a_save_backs_up_the_old_file_and_records_the_change(self):
        self.write(self.trader, {'max_open_positions': 3})
        rec = self.save(self.trader, {'max_open_positions': 4}, note='room for one more')
        self.assertEqual(json.loads(self.trader.path.read_text())['max_open_positions'], 4)
        self.assertEqual(json.loads(Path(rec['backup']).read_text())['max_open_positions'], 3)
        self.assertEqual(rec['changes'], [{'key': 'max_open_positions', 'old': 3, 'new': 4}])
        self.assertEqual(rec['note'], 'room for one more')
        self.assertTrue(rec['user'] and rec['host'] and rec['time'])
        history = self.store.history('trader')
        self.assertEqual([h['id'] for h in history], [rec['id']])

    def test_the_first_save_creates_the_file_with_no_backup(self):
        rec = self.save(self.trader, {'max_open_positions': 4})
        self.assertEqual(rec['backup'], '')
        self.assertFalse(rec['existed'])

    def test_a_change_needs_a_note(self):
        with self.assertRaises(store.SaveError):
            self.save(self.trader, {'max_open_positions': 4}, note='  ')

    def test_a_file_changed_by_someone_else_is_not_overwritten(self):
        self.write(self.trader, {'max_open_positions': 3})
        sha = self.trader.read().sha
        self.write(self.trader, {'max_open_positions': 9})          # someone else saved
        with self.assertRaises(store.StaleError):
            self.store.save(self.trader, {'max_open_positions': 4}, 'mine', sha)
        self.assertEqual(json.loads(self.trader.path.read_text())['max_open_positions'], 9)

    def test_an_edit_outside_the_gui_is_noticed(self):
        self.save(self.trader, {'max_open_positions': 4})
        self.assertFalse(self.store.changed_outside(self.trader))
        self.write(self.trader, {'max_open_positions': 5})
        self.assertTrue(self.store.changed_outside(self.trader))

    def test_saving_nothing_is_refused(self):
        self.save(self.trader, {'max_open_positions': 4})
        with self.assertRaises(store.SaveError):
            self.save(self.trader, {'max_open_positions': 4})

    def test_a_setting_reset_to_its_default_is_recorded(self):
        self.save(self.trader, {'max_open_positions': 4})
        rec = self.save(self.trader, {}, note='back to the default')
        self.assertEqual(json.loads(self.trader.path.read_text()), {})
        self.assertEqual(rec['changes'], [{'key': 'max_open_positions', 'old': 4,
                                           'new': TradeSettings().max_open_positions}])

    def test_any_earlier_version_can_be_restored(self):
        self.save(self.trader, {'max_open_positions': 4}, note='first')
        second = self.save(self.trader, {'max_open_positions': 6, 'min_price': 2.0}, note='second')
        rec = self.store.restore(self.trader, second['id'], 'before', 'undo the second change',
                                 self.trader.read().sha)
        self.assertEqual(json.loads(self.trader.path.read_text()), {'max_open_positions': 4})
        self.assertEqual(rec['restored_from'], second['id'])
        self.assertIn('restore before', rec['action'])
        again = self.store.restore(self.trader, second['id'], 'after', 'redo it', self.trader.read().sha)
        self.assertEqual(json.loads(self.trader.path.read_text())['max_open_positions'], 6)
        self.assertEqual(len(self.store.history('trader')), 4)
        self.assertEqual(again['before'], {'max_open_positions': 4})

    def test_the_manager_comments_survive_a_save_and_a_restore(self):
        self.write(self.manager, {'_about': 'notes', 'tick_sec': 2})
        rec = self.save(self.manager, {'tick_sec': 3})
        self.assertEqual(json.loads(self.manager.path.read_text())['_about'], 'notes')
        self.store.restore(self.manager, rec['id'], 'before', 'undo', self.manager.read().sha)
        self.assertEqual(json.loads(self.manager.path.read_text()),
                         {'_about': 'notes', 'tick_sec': 2})

    def test_the_file_keeps_its_permissions_and_is_replaced_atomically(self):
        self.write(self.trader, {'max_open_positions': 3})
        os.chmod(self.trader.path, 0o640)
        self.save(self.trader, {'max_open_positions': 4})
        self.assertEqual(self.trader.path.stat().st_mode & 0o777, 0o640)
        self.assertEqual([p.name for p in self.trader.path.parent.iterdir()], ['trade_settings.json'])

    def test_warnings_can_be_refused(self):
        with self.assertRaises(store.SaveError):
            self.save(self.trader, {'max_daily_loss': 50.0}, allow_warnings=False)
        rec = self.save(self.trader, {'max_daily_loss': 50.0})
        self.assertTrue(rec['warnings'])

    def test_the_history_is_one_json_object_per_line(self):
        self.save(self.trader, {'max_open_positions': 4})
        self.save(self.manager, {'tick_sec': 3})
        lines = self.store.log.read_text().strip().split('\n')
        self.assertEqual([json.loads(line)['target'] for line in lines], ['trader', 'manager'])


class ImpactTest(TempCase):
    def settings(self, **overrides):
        return TradeSettings(**overrides)

    def test_an_example_trade_is_sized_the_way_the_trader_sizes_it(self):
        from osa_sip.broker import planner, strategy
        s = self.settings()
        row = {'Buy_Price': 5.0, 'Add_Price': 5.0, 'Stop_Price': 4.75}
        levels = strategy.buy_levels(row, strategy.FULL) or [5.0]
        shares = planner.position_size(levels, 4.75, s)
        self.assertEqual(impact.example_trade(s, 5.0, 4.75)['shares'], shares)

    def test_the_example_says_which_limit_sized_it(self):
        s = self.settings(max_position_dollars=1000.0, max_risk_per_trade=1000.0)
        self.assertEqual(impact.example_trade(s, 5.0, 4.75)['limited_by'], 'position cost')
        s = self.settings(max_position_dollars=100000.0, max_risk_per_trade=50.0)
        ex = impact.example_trade(s, 5.0, 4.75)
        self.assertEqual(ex['limited_by'], 'risk per trade')
        self.assertLessEqual(ex['risk'], 50.0)

    def test_extended_hours_and_live_size_smaller(self):
        s = self.settings(extended_hours=True)
        m = impact.trader_metrics(s, None, TODAY)
        self.assertEqual(m['Extended: position cost up to'], s.max_position_dollars * s.ext_size_factor)
        self.assertEqual(m['Live: position cost'], s.live_position_dollars)
        self.assertEqual(m['Live: exposure cap'], s.live_position_dollars * s.live_max_positions)

    def test_a_goal_that_the_risk_cap_cannot_reach_is_flagged(self):
        s = self.settings(goal_amount=1000.0)
        self.assertEqual(impact.trader_metrics(s, None, TODAY)['AGBRF goal reachable at the cap'], 'NO')
        easy = self.settings(goal_amount=100.0)
        self.assertEqual(impact.trader_metrics(easy, None, TODAY)['AGBRF goal reachable at the cap'], 'yes')

    def test_the_goal_error_the_trader_would_raise_is_shown_not_raised(self):
        s = self.settings(goal_win_rate=0.2, goal_reward_risk=1.0)
        self.assertIn('no edge', impact.trader_metrics(s, None, TODAY)['AGBRF'])

    def test_agbrf_reads_the_past_ledgers_of_the_mode(self):
        mode_dir = self.data_dir / 'trading' / 'webull' / 'paper'
        mode_dir.mkdir(parents=True)
        day = TODAY - datetime.timedelta(days=3)         # the Friday before: a trading day
        buy = {'ticker': 'AAA', 'side': 'BUY', 'order_type': 'LIMIT', 'quantity': 100, 'purpose': 'entry',
               'client_order_id': 'aAAAb1', 'limit_price': 5.0}
        sell = dict(buy, side='SELL', purpose='exit', client_order_id='aAAAx1', limit_price=6.0)
        lines = [{'time': f'{day}T09:40:00', 'event': 'placed', 'intent': buy},
                 {'time': f'{day}T09:41:00', 'event': 'status', 'client_order_id': 'aAAAb1', 'ticker': 'AAA',
                  'status': 'FILLED', 'filled_qty': 100, 'filled_price': 5.0},
                 {'time': f'{day}T10:40:00', 'event': 'placed', 'intent': sell},
                 {'time': f'{day}T10:41:00', 'event': 'status', 'client_order_id': 'aAAAx1', 'ticker': 'AAA',
                  'status': 'FILLED', 'filled_qty': 100, 'filled_price': 6.0}]
        (mode_dir / f"{day}.jsonl").write_text('\n'.join(json.dumps(line) for line in lines) + '\n',
                                               encoding='utf-8')
        m = impact.trader_metrics(self.settings(), mode_dir, TODAY)
        self.assertEqual(m['AGBRF capital at the open'], TradeSettings().goal_base_capital + 100.0)

    def test_the_session_entry_caps_are_shown_for_the_sessions_traded(self):
        m = impact.trader_metrics(self.settings(goal_trades_regular=20), None, TODAY)
        self.assertEqual(m['Entry cap: regular session'], 20)
        self.assertIn('off', str(m['Entry cap: pre-market']))
        ext = impact.trader_metrics(self.settings(extended_hours=True, goal_trades_post=2), None, TODAY)
        self.assertEqual(ext['Entry cap: after hours'], 2)
        self.assertIn('none', impact.trader_metrics(self.settings(goal_enabled=False), None, TODAY)['Entry caps'])

    def test_todays_cash_comes_from_the_last_cash_line_of_the_ledger(self):
        mode_dir = self.data_dir / 'trading' / 'webull' / 'paper'
        mode_dir.mkdir(parents=True)
        lines = [{'time': f'{TODAY}T09:35:00', 'event': 'cash', 'settled': 9000.0, 'unsettled': 0.0,
                  'spendable': 9000.0, 'sold_today': 0.0},
                 {'time': f'{TODAY}T10:05:00', 'event': 'cash', 'settled': 9000.0, 'unsettled': None,
                  'spendable': 6000.0, 'sold_today': 1200.0}]
        (mode_dir / f"{TODAY}.jsonl").write_text(''.join(json.dumps(x) + '\n' for x in lines), encoding='utf-8')
        m = impact.trader_metrics(self.settings(max_position_dollars=2500.0), mode_dir, TODAY)
        self.assertEqual(m['Cash now: spendable on new buys'], 6000.0)
        self.assertEqual(m['Cash now: unsettled (sold today, T+1)'], 1200.0, 'the ledger stands in for the broker')
        self.assertEqual(m['Cash now: full positions it pays for'], 2)
        self.assertNotIn('Cash now: spendable on new buys', impact.trader_metrics(self.settings(), None, TODAY))

    def test_live_has_its_own_goal_and_the_shared_changes_are_listed(self):
        s = self.settings(goal_amount=5000.0, live_goal_amount=500.0, min_day_trade_score=30.0,
                          dynamic_positions=True)
        m = impact.trader_metrics(s, None, TODAY)
        self.assertEqual(m['Live: goal'], '500 weekly')
        shared = m['Live: shared settings changed from the defaults']
        self.assertIn('min_day_trade_score', shared)
        self.assertNotIn('goal_amount', shared, 'live has its own goal')
        self.assertNotIn('dynamic_positions', shared, 'live sets its own')
        self.assertEqual(impact.trader_metrics(self.settings(), None, TODAY)
                         ['Live: shared settings changed from the defaults'], 'none')

    def test_positions_by_conditions_fall_on_weak_days(self):
        s = self.settings(dynamic_positions=True)
        table = dict(((t, b), n) for t, b, n in impact.slots_table(s))
        self.assertGreater(table[('Bullish', 'good')], table[('Bearish', 'poor')])
        self.assertLessEqual(table[('Bullish', 'good')], s.position_slots_max)

    def test_the_trading_day_timeline_follows_the_times(self):
        rows = dict((label, (a, b)) for label, a, b, _kind in impact.trader_timeline(self.settings()))
        rows = dict((label, (a, b)) for label, a, b, _kind in
                    impact.trader_timeline(self.settings(entry_start='09:35', entry_end='11:30')))
        self.assertEqual(rows['Regular entries'], (9 * 60 + 35, 11 * 60 + 30))
        ext = dict((label, (a, b)) for label, a, b, _kind in
                   impact.trader_timeline(self.settings(extended_hours=True)))
        self.assertIn('Pre-market entries', ext)
        self.assertIn('After-hours entries', ext)

    def test_the_manager_plan_puts_a_run_on_every_anchor(self):
        config = copy.deepcopy(mgr.DEFAULT_CONFIG)
        m = impact.manager_metrics(config, datetime.date(2026, 10, 27))
        self.assertGreater(m['Runs in the day'], 20)
        for a in config['anchors']:
            self.assertNotEqual(m[f"Anchor {a['name']} ({a['at']})"], 'MISSED')

    def test_a_slower_cadence_makes_fewer_runs_and_longer_waits(self):
        day = datetime.date(2026, 10, 27)
        fast = impact.manager_metrics(copy.deepcopy(mgr.DEFAULT_CONFIG), day)
        slow_config = copy.deepcopy(mgr.DEFAULT_CONFIG)
        slow_config['windows'] = [['04:00', '20:00', 60]]
        slow = impact.manager_metrics(slow_config, day)
        self.assertLess(slow['Runs in the day'], fast['Runs in the day'])
        self.assertGreater(slow['Regular session: longest wait between lists (min)'],
                           fast['Regular session: longest wait between lists (min)'])

    def test_compare_lists_only_what_differs(self):
        a = impact.trader_metrics(self.settings(), None, TODAY)
        b = impact.trader_metrics(self.settings(max_open_positions=5), None, TODAY)
        names = [name for name, _o, _n in impact.compare(a, b)]
        self.assertIn('Regular: most positions at once', names)
        self.assertNotIn('Live: position cost', names)
        self.assertEqual(impact.compare(a, a), [])


class SplitTest(TempCase):
    """One settings file per account: the trader reads its own, the split makes them, the GUI edits them."""

    def paths(self):
        from osa_sip.broker.settings import TradePaths
        return TradePaths(self.data_dir)

    def test_without_own_files_every_mode_reads_the_shared_file(self):
        self.write(self.trader, {'max_open_positions': 4, 'live_position_dollars': 50.0})
        paper = TradeSettings.load_for_mode(self.paths(), 'paper')
        live = TradeSettings.load_for_mode(self.paths(), 'live')
        self.assertEqual(paper.max_open_positions, 4)
        self.assertEqual(live.max_position_dollars, 50.0, 'live still replaces its limits with live_*')
        self.assertEqual(self.paths().settings_source('paper'), self.trader.path)

    def test_an_own_file_is_the_only_file_its_account_reads(self):
        self.write(self.trader, {'max_open_positions': 4})
        paper_file = store.AccountTarget.path_for('paper', self.data_dir)
        paper_file.write_text(json.dumps({'max_open_positions': 7}))
        self.assertEqual(TradeSettings.load_for_mode(self.paths(), 'paper').max_open_positions, 7)
        self.assertEqual(TradeSettings.load_for_mode(self.paths(), 'dry_run').max_open_positions, 7)
        self.assertEqual(self.paths().settings_source('paper'), paper_file)
        # live has no own file yet: it still reads the shared one
        self.assertEqual(self.paths().settings_source('live'), self.trader.path)

    def test_the_live_file_uses_plain_names_with_live_rules(self):
        live_file = store.AccountTarget.path_for('live', self.data_dir)
        live_file.write_text(json.dumps({'max_position_dollars': 100.0, 'max_open_positions': 4,
                                         'ext_size_factor': 0.5, 'goal_amount': 500.0}))
        live = TradeSettings.load_for_mode(self.paths(), 'live')
        self.assertEqual(live.max_position_dollars, 100.0)
        self.assertEqual(live.goal_amount, 500.0)
        self.assertEqual(live.ext_size_factor, 1.0, 'live trades full size in every session')
        self.assertTrue(live.dynamic_positions)
        self.assertEqual(live.max_total_exposure, 400.0)

    def test_an_own_file_refuses_the_live_settings_of_the_shared_file(self):
        from osa_sip.broker.settings import TradeConfigError
        live_file = store.AccountTarget.path_for('live', self.data_dir)
        live_file.write_text(json.dumps({'live_position_dollars': 100.0}))
        with self.assertRaises(TradeConfigError):
            TradeSettings.load_for_mode(self.paths(), 'live')
        target = store.AccountTarget(live_file, 'live')
        self.assertTrue(any('only for the shared' in e for e in target.check({'live_goal_amount': 5.0}).errors))

    def test_the_split_keeps_paper_and_starts_live_from_the_defaults(self):
        self.write(self.trader, {'min_day_trade_score': 30.0, 'max_position_dollars': 5000.0,
                                 'live_position_dollars': 100.0, 'live_goal_amount': 500.0})
        plan = store.split_plan(self.data_dir)
        self.assertEqual(plan['paper'], {'min_day_trade_score': 30.0, 'max_position_dollars': 5000.0})
        self.assertEqual(plan['live']['max_position_dollars'], 100.0)
        self.assertEqual(plan['live']['goal_amount'], 500.0)
        self.assertNotIn('min_day_trade_score', plan['live'], "live takes none of paper's changes")

    def test_the_split_writes_both_files_records_them_and_leaves_the_shared_file(self):
        self.write(self.trader, {'max_open_positions': 4})
        before = self.trader.path.read_text()
        recs = store.split(self.store, self.data_dir)
        self.assertEqual([r['target'] for r in recs], ['trader-paper', 'trader-live'])
        self.assertTrue(all(r['action'] == 'split' for r in recs))
        self.assertEqual(self.trader.path.read_text(), before)
        self.assertEqual(TradeSettings.load_for_mode(self.paths(), 'paper').max_open_positions, 4)
        self.assertEqual(TradeSettings.load_for_mode(self.paths(), 'live').max_position_dollars,
                         TradeSettings().live_position_dollars)
        self.assertTrue(store.split_files_exist(self.data_dir))
        with self.assertRaises(store.SaveError):
            store.split(self.store, self.data_dir)

    def test_an_account_file_is_saved_backed_up_and_restored_on_its_own(self):
        store.split(self.store, self.data_dir)
        live = store.AccountTarget(store.AccountTarget.path_for('live', self.data_dir), 'live')
        rec = self.save(live, dict(live.read().overrides, goal_amount=5000.0), note='two weeks in')
        self.assertEqual(rec['target'], 'trader-live')
        self.assertTrue(Path(rec['backup']).exists())
        self.store.restore(live, rec['id'], 'before', 'undo', live.read().sha)
        self.assertEqual(json.loads(live.path.read_text())['goal_amount'], 500.0)

    def test_an_account_file_has_no_live_limits_group_and_no_shared_numbers(self):
        live = store.AccountTarget(store.AccountTarget.path_for('live', self.data_dir), 'live')
        self.assertNotIn('live_position_dollars', live.catalog)
        m = impact.trader_metrics(live.settings({'max_position_dollars': 100.0}), None, TODAY, shared=False)
        self.assertNotIn('Live: position cost', m)
        self.assertEqual(m['Regular: position cost up to'], 100.0)


class AccountTest(unittest.TestCase):
    CRON = """
*/5 4-14,16-18 * * mon-fri   ~/git/osa_public/automate/osa_trader.sh cycle --mode paper &> log
0,5 15,19 * * mon-fri        ~/git/osa_public/automate/osa_trader.sh cycle --mode paper &> log
55 15,19 * * mon-fri         ~/git/osa_public/automate/osa_trader.sh flatten --scheduled --mode paper
0 8 * * mon-fri              ~/git/osa_public/automate/osa_trader.sh check --mode live
#*/5 4-14 * * mon-fri        ~/git/osa_public/automate/osa_trader.sh cycle --mode live &> log
"""

    def test_the_accounts_the_crontab_trades_are_found(self):
        self.assertEqual(store.trader_cron_modes(self.CRON), ['paper'])
        self.assertEqual(store.trader_cron_modes(self.CRON.replace('#*/5', '*/5')), ['paper', 'live'])
        self.assertEqual(store.trader_cron_modes(''), [])

    def test_the_gui_says_which_accounts_use_the_file(self):
        text = store.who_reads_trader_settings(['paper'])
        self.assertIn('paper (Webull sandbox)', text)
        self.assertIn('live_*', text)
        self.assertIn('no account', store.who_reads_trader_settings([]))

    def test_live_numbers_use_the_live_limits_and_goal(self):
        s = TradeSettings(goal_amount=5000.0, live_goal_amount=500.0)
        m = impact.trader_metrics(s.live_settings(), None, TODAY)
        self.assertEqual(m['Regular: position cost up to'], s.live_position_dollars)
        self.assertEqual(m['AGBRF week goal (after capital)'], 500.0)


class AnalyzerOptionTest(unittest.TestCase):
    def test_the_options_come_from_the_analyzer_itself(self):
        options = store.analyzer_options()
        self.assertIn('--candidates', options)
        self.assertTrue(options['--candidates']['takes_value'])
        self.assertFalse(options['--no-charts']['takes_value'])
        self.assertIn('atr', options['--chase-mode']['choices'])
        self.assertNotIn('--help', options)

    def test_option_lists_are_read_and_written_as_pairs(self):
        args = ['--candidates', '30', '--no-charts', '--chase-mode=atr']
        pairs = store.args_to_pairs(args)
        self.assertEqual(pairs, [('--candidates', '30'), ('--no-charts', ''), ('--chase-mode', 'atr')])
        self.assertEqual(store.pairs_to_args(pairs), ['--candidates', '30', '--no-charts', '--chase-mode', 'atr'])

    def test_unknown_options_are_found(self):
        known = store.analyzer_options()
        self.assertEqual(store.unknown_options(['--candidates', '30'], known), [])
        self.assertEqual(store.unknown_options(['--nope', '--candidates', '30'], known), ['--nope'])


# The other brokers' trading profiles and every broker's API tab (multiple brokers, 2026-10-30)
# the GUI's tabs follow the broker stack (broker/apis.py API_NAMES: the brokers the parity ports added, Public and
# TradeStation, have their tabs too) and the catalog's API groups
from osa_sip import settings_catalog as _catalog, settings_store as _store  # noqa: E402
from osa_sip.broker import apis as _apis  # noqa: E402
OTHER_PROFILES = [f"trader-{a}-{m}" for a in _store.other_apis() for m in ('paper', 'live')]
API_TABS = [f"api-{a}" for a in _apis.API_NAMES if a in _catalog.API_GROUPS]


@unittest.skipUnless(os.environ.get('OSA_SETTINGS_GUI_TEST'),
                     'set OSA_SETTINGS_GUI_TEST=1 (and a display that is not your desktop) for the window tests')
class NewsSettingsTest(TempCase):
    """The news stack's pages: the closed-market queue (the news manager's config.json) and the hot list
    (news/hot/settings.json), checked, saved with history like the others, and read by the news stack."""

    def setUp(self):
        super().setUp()
        self.queue, self.hot = store.news_targets(self.data_dir, self.manager_dir.parent)
        # a new install: etc/osa_news_manager/config.json (install-n, 11/02); the old var/ one only when it exists
        self.assertEqual(self.queue.path, self.root / 'etc' / 'osa_news_manager' / 'config.json')
        self.assertEqual(self.hot.path, self.data_dir / 'news' / 'hot' / 'settings.json')
        self.queue.path.parent.mkdir(parents=True)
        self.hot.path.parent.mkdir(parents=True)

    def test_the_defaults_are_valid_and_every_key_is_the_programs(self):
        for t in (self.queue, self.hot):
            self.assertEqual(t.check({}).errors, [], t.name)
            self.assertLessEqual(set(t.catalog), set(t.defaults()), t.name)
        self.assertEqual(self.queue.effective({})['queue_open_at'], '03:58')
        self.assertEqual(sorted(catalog.NEWS_QUEUE), sorted(['queue_enabled', 'queue_days', 'queue_open_at',
                                                             'fast_from', 'fast_to', 'queue_ratings']))
        self.assertEqual(sorted(catalog.HOT), sorted(['ratings', 'min_conf', 'calibrated_conf', 'max_age_min',
                                                      'keep_hours', 'min_price', 'min_avg_volume']))

    def test_bad_values_are_errors(self):
        for overrides, want in (({'queue_open_at': '04:05'}, 'must be at or before fast_from'),
                                ({'fast_from': '20:00'}, 'must be before fast_to'),
                                ({'queue_ratings': ['up', 'down']}, 'news ratings'),
                                ({'queue_ratings': []}, 'news ratings'),
                                ({'queue_days': 0}, 'under the lowest'),
                                ({'queue_open_at': '3h58'}, 'not a time'),
                                ({'no_such_key': 1}, 'unknown settings')):
            errors = self.queue.check(overrides).errors
            self.assertTrue(any(want in e for e in errors), (overrides, errors))
        self.assertTrue(any('news ratings' in e for e in self.hot.check({'ratings': ['hot']}).errors))
        self.assertTrue(any('over the highest' in e for e in self.hot.check({'min_conf': 1.5}).errors))
        self.assertIn('the queue is off', ' '.join(self.queue.check({'queue_enabled': False}).warnings))
        self.assertIn('no up rating', ' '.join(self.hot.check({'ratings': ['down_lot', 'dumped']}).warnings))

    def test_saves_are_recorded_and_the_news_stack_reads_them(self):
        rec = self.save(self.queue, {'queue_open_at': '03:55', 'queue_ratings': ['explode', 'up_lot']}, note='earlier')
        self.assertEqual(rec['target'], 'news-queue')
        self.assertEqual(self.store.history('news-queue')[0]['id'], rec['id'])
        hot_mod, nm = store._osa_news()
        cfg = nm.load_config(str(self.queue.path))
        self.assertEqual((cfg['queue_open_at'], cfg['queue_ratings']), ('03:55', ['explode', 'up_lot']))
        self.save(self.hot, {'min_conf': 0.6, 'ratings': ['explode', 'up_lot', 'dumped']})
        s = hot_mod.load_settings(str(self.data_dir))
        self.assertEqual((s['min_conf'], s['ratings']), (0.6, ['explode', 'up_lot', 'dumped']))
        self.assertEqual(store.target_class('news-hot'), store.NewsHotTarget)

    def test_a_file_the_news_manager_would_refuse_is_never_written(self):
        with self.assertRaises(store.SaveError):
            self.queue.check_text('{"queue_openat": "03:58"}')

    def test_the_catalog_exports_the_news_pages(self):
        doc = json.loads(json.dumps(catalog.to_json()))
        for page in ('news-queue', 'news-hot', 'trader', 'manager', 'api-webull'):
            self.assertIn(page, doc['pages'])
        keys = [s['key'] for g in doc['pages']['news-queue']['groups'] for s in g['settings']]
        self.assertIn('queue_open_at', keys)
        spec = [s for g in doc['pages']['news-hot']['groups'] for s in g['settings'] if s['key'] == 'ratings'][0]
        self.assertEqual(spec['kind'], 'ratings')
        self.assertEqual(doc['kinds']['ratings'][0], 'explode')


class GuiTest(TempCase):
    """The window itself: it opens on the temporary files, edits are checked, and a save is recorded."""

    def setUp(self):
        super().setUp()
        import tkinter
        from osa_sip import settings_gui
        self.gui = settings_gui
        # No modal dialog may block a test: answer them all, and remember what was asked
        self.asked = []
        for name, answer in (('askyesno', True), ('showinfo', 'ok'), ('showwarning', 'ok'), ('showerror', 'ok')):
            self._stub(settings_gui.messagebox, name, answer)
        try:
            self.app = settings_gui.App(self.data_dir, self.manager_dir, self.store.root,
                                        Path(HERE).parents[2], live_paths=False)
        except tkinter.TclError as error:
            self.skipTest(f"no usable display: {error}")
        self.app.withdraw()
        self.addCleanup(self.app.destroy)
        self.app.update()

    def _stub(self, module, name, answer):
        original = getattr(module, name)
        asked = self.asked

        def stub(title, message, **kw):
            asked.append((name, title, message))
            return answer
        setattr(module, name, stub)
        self.addCleanup(setattr, module, name, original)

    def test_the_window_opens_with_both_files_and_the_history(self):
        self.assertEqual(sorted(self.app.tabs), sorted(API_TABS + ['manager', 'trader'] + OTHER_PROFILES + NEWS_TABS))
        for tab in self.app.tabs.values():
            self.assertEqual(tab.unsaved(), 0)
            self.assertGreater(len(tab.tree.get_children()), 0)

    def test_every_group_of_both_tabs_builds_its_editors(self):
        for tab in self.app.tabs.values():
            for group in tab.target.groups:
                tab.show_group(group.name)
                self.app.update()
                self.assertEqual(sorted(tab.rows), sorted(s.key for s in group.settings))

    def test_an_edit_is_marked_and_a_bad_value_is_marked_not_valid(self):
        tab = self.app.tabs['trader']
        tab.set_value('max_open_positions', 5)
        self.app.update()
        self.assertEqual(tab.unsaved(), 1)
        self.assertTrue(tab.is_edited('max_open_positions'))
        self.assertEqual(tab.value('max_open_positions'), 5)
        tab.set_invalid('max_open_positions', 'nope')
        self.assertIn('max_open_positions', tab.invalid)
        tab.discard()
        self.assertEqual(tab.unsaved(), 0)
        self.assertEqual(tab.invalid, {})

    def test_the_impact_panel_shows_the_edit_next_to_the_saved_value(self):
        tab = self.app.tabs['trader']
        tab.set_value('max_open_positions', 5)
        tab.refresh_impact()
        self.app.update()
        names = [n for n, _o, _n in tab.impact_changes()]
        self.assertIn('Regular: most positions at once', names)
        text = tab.impact_text.get('1.0', 'end')
        self.assertIn('Regular: most positions at once', text)

    def test_the_manager_tab_draws_a_day_plan(self):
        tab = self.app.tabs['manager']
        tab.day.set('2026-10-27')
        tab.refresh_impact()
        self.app.update()
        self.assertIn('Runs in the day', tab.impact_text.get('1.0', 'end'))
        self.assertGreater(len(tab.plan_canvas.find_all()), 10)

    def test_a_save_writes_the_file_backs_it_up_and_records_it(self):
        tab = self.app.tabs['trader']
        self.save(tab.target, {'max_open_positions': 3})
        tab.reload(ask=False)
        tab.set_value('max_open_positions', 4)
        self.app.update()
        rec = self.store.save(tab.target, tab.overrides, 'the GUI test', tab.loaded.sha)
        tab.reload(ask=False)
        self.app.history.refresh()
        self.app.update()
        self.assertEqual(json.loads(tab.target.path.read_text())['max_open_positions'], 4)
        self.assertEqual(tab.unsaved(), 0)
        self.assertIn(rec['id'], self.app.history.records)

    def test_the_file_preview_is_what_would_be_written(self):
        tab = self.app.tabs['manager']
        tab.set_value('tick_sec', 3)
        self.app.update()
        text = tab.preview.get('1.0', 'end').strip()
        self.assertEqual(json.loads(text)['tick_sec'], 3)

    def test_a_setting_can_be_put_back_to_its_default(self):
        tab = self.app.tabs['trader']
        self.save(tab.target, {'max_open_positions': 9})
        tab.reload(ask=False)
        tab.reset('max_open_positions')
        self.app.update()
        self.assertNotIn('max_open_positions', tab.overrides)
        self.assertEqual(tab.value('max_open_positions'), TradeSettings().max_open_positions)

    def test_a_file_changed_on_disk_under_an_edit_is_noticed(self):
        tab = self.app.tabs['trader']
        tab.set_value('max_open_positions', 4)
        self.write(tab.target, {'min_price': 3.0})
        tab.poll_disk()
        self.app.update()
        self.assertIn('changed on disk', tab.notice.cget('text'))

    def test_the_impact_panel_names_the_account_and_switches_to_live(self):
        tab = self.app.tabs['trader']
        tab.refresh_impact()
        self.app.update()
        self.assertIn('One settings file for every account', tab.who.cget('text'))
        tab.account.set(self.gui.store.ACCOUNTS['live'])
        tab.refresh_impact()
        self.app.update()
        text = tab.impact_text.get('1.0', 'end')
        self.assertIn('live (real money) account', text)
        self.assertIn(str(Path('webull') / 'live'), text)

    def test_split_files_get_a_paper_and_a_live_tab(self):
        store.split(self.store, self.data_dir)
        app = self.gui.App(self.data_dir, self.manager_dir, self.store.root, Path(HERE).parents[2], live_paths=False)
        app.withdraw()
        self.addCleanup(app.destroy)
        app.update()
        self.assertEqual(sorted(app.tabs), sorted(API_TABS + ['manager', 'trader-live', 'trader-paper'] + OTHER_PROFILES
                                                  + NEWS_TABS))
        live = app.tabs['trader-live']
        self.assertIn('ONLY by the live trader', live.banner.cget('text'))
        self.assertNotIn('Live (real money) limits', [g.name for g in live.target.groups])
        live.refresh_impact()
        app.update()
        self.assertIn('live (real money) account', live.impact_text.get('1.0', 'end'))

    def test_each_settings_window_opens_on_its_own(self):
        store.split(self.store, self.data_dir)
        want = {'sip': ['manager'], 'trader': sorted(['trader-live', 'trader-paper'] + OTHER_PROFILES),
                'api': sorted(API_TABS),
                'paper': ['trader-paper'],
                'live': ['trader-live'], 'news': sorted(NEWS_TABS), 'history': []}
        for window, tabs in want.items():
            app = self.gui.App(self.data_dir, self.manager_dir, self.store.root, Path(HERE).parents[2],
                               live_paths=False, window=window)
            app.withdraw()
            self.addCleanup(app.destroy)
            app.update()
            self.assertEqual(sorted(app.tabs), tabs, window)
            self.assertEqual(app.winfo_class().lower(), self.gui.WINDOWS[window][0], window)
            self.assertEqual(app.history.targets, None if window == 'history' else set(tabs))
            self.assertEqual(app.title(), self.gui.WINDOWS[window][1])

    def test_paper_and_live_windows_are_the_shared_file_before_the_split(self):
        app = self.gui.App(self.data_dir, self.manager_dir, self.store.root, Path(HERE).parents[2],
                           live_paths=False, window='live')
        app.withdraw()
        self.addCleanup(app.destroy)
        self.assertEqual(sorted(app.tabs), sorted(['trader'] + OTHER_PROFILES))
        self.assertEqual(app.window, 'trader')

    def test_the_news_pages_edit_and_save(self):
        tab = self.app.tabs['news-queue']
        # a fresh root: the news manager's config goes to etc/ (install 2026-11-02n; the old var/ one when it exists)
        self.assertEqual(tab.target.path, self.root / 'etc' / 'osa_news_manager' / 'config.json')
        tab.show_group(tab.target.groups[0].name)
        self.app.update()
        tab.set_value('queue_ratings', ['explode', 'up_lot'])
        self.assertEqual(tab.unsaved(), 1)
        hot = self.app.tabs['news-hot']
        self.assertEqual(hot.target.path, self.data_dir / 'news' / 'hot' / 'settings.json')

    def test_the_about_panel_explains_the_setting_that_is_picked(self):
        tab = self.app.tabs['trader']
        tab.focus('max_daily_loss')
        self.app.update()
        text = tab.about.get('1.0', 'end')
        self.assertIn('kill switch', text)
        self.assertIn('Default:', text)


if __name__ == '__main__':
    unittest.main()
