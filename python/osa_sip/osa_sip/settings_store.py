# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Load, check, save and restore the SIP manager and SIP trader settings files, recording every change.

The settings GUI (settings_gui.py) and `osa_sip_settings.py history|check` sit on top of this module;
it has no Tk code, so the tests drive it directly.

Targets (the files, overrides only, like the programs read them):
  trader   $OSA_DATA/trading/trade_settings.json         read by every trader cycle (every 5 minutes)
  manager  $OSAetc/osa_sip_manager/config.json             read by the SIP manager at start and on reload
  news-queue  $OSAetc/osa_news_manager/config.json         the news manager (its closed-market queue keys shown)
  news-hot    $OSA_DATA/news/hot/settings.json             the news hot list (read by the news manager)

Every save, under a lock:
  1. refuses when the file changed on disk since it was loaded (someone else saved: reload first)
  2. refuses when the new settings fail the checks the programs themselves would fail on
  3. copies the current file to <store>/backups/<target>/<file>.<stamp>.json
  4. writes the new file atomically (temp file + rename), keeping its permissions
  5. appends a record to <store>/changes.jsonl: who, when, a note, each key's old and new value and
     the full settings before and after, so any earlier version can be restored from the history
The store is $OSA_DATA/db/settings (was $OSAvar/osa_settings, still used until the migration copies it).
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import datetime
import fcntl
import getpass
import hashlib
import json
import os
import re
import socket
import subprocess
import tempfile
from pathlib import Path

from . import manager as mgr
from . import settings_catalog as catalog
from . import trader_names
from .broker import agbrf
from .broker.settings import LEGACY_API, MODE_FILES, TradeConfigError, TradePaths, TradeSettings

STAMP = '%Y%m%d_%H%M%S'



_TRADE_DEFAULTS = None


def _trade_defaults() -> dict:
    """TradeSettings' defaults as a dict, made once (the window asks ~2,000 times while it builds)."""
    global _TRADE_DEFAULTS
    if _TRADE_DEFAULTS is None:
        _TRADE_DEFAULTS = dataclasses.asdict(TradeSettings())
    return _TRADE_DEFAULTS

class SaveError(Exception):
    """The save was refused; nothing was written."""


class StaleError(SaveError):
    """The file changed on disk after it was loaded."""


@dataclasses.dataclass
class Check:
    errors: list
    warnings: list

    @property
    def ok(self) -> bool:
        return not self.errors


def sha(text: str | None) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:16] if text is not None else ''


def hhmm_minutes(text) -> int | None:
    try:
        h, m = str(text).split(':')
        h, m = int(h), int(m)
    except (ValueError, AttributeError):
        return None
    return h * 60 + m if 0 <= h <= 23 and 0 <= m <= 59 and len(str(text)) == 5 else None


def default_data_dir() -> Path:
    return Path(os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or '~/osa_data').expanduser()


def default_var_dir() -> Path:
    return Path(os.environ.get('OSAvar') or default_data_dir() / 'var').expanduser()


def _devdb():
    """python/osa_devdb.py: development reads production's databases read only (design rule 11/18)."""
    import sys as _sys
    _py = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if _py not in _sys.path:
        _sys.path.insert(0, _py)
    import osa_devdb
    return osa_devdb


def default_db_dir() -> Path:
    """$OSAdb, else <data>/db (only with $OSAvar unset or <data>/var: a test's own $OSAvar keeps its own db)."""
    if os.environ.get('OSAdb'):
        return Path(os.environ['OSAdb']).expanduser()
    return default_var_dir().parent / 'db'


def default_store_dir() -> Path:
    """$OSA_SETTINGS_DIR, else db/settings (install 2026-11-02n: the change history is permanent, var/ is node-only
    processing space), else the old $OSAvar/osa_settings until the migration copied it."""
    if os.environ.get('OSA_SETTINGS_DIR'):
        return Path(os.environ['OSA_SETTINGS_DIR']).expanduser()
    dev = _devdb()
    if dev.is_standalone('settings'):
        return dev.db_dir('settings', '')                    # osa_public's standalone copy (flags/dev_databases)
    return Path(mgr.pick_path(str(default_db_dir() / 'settings'), str(default_var_dir() / 'osa_settings')))


def default_manager_dir() -> Path:
    return Path(mgr.default_root()).expanduser()


@dataclasses.dataclass
class Loaded:
    """A settings file as read: the settings it sets, its "_" comment keys and the text's hash."""
    overrides: dict
    comments: dict
    sha: str
    exists: bool
    error: str = ''


# ------------------------------------------------------------------------------------------------
# Targets
# ------------------------------------------------------------------------------------------------
class Target:
    name = ''
    title = ''
    groups = ()

    def __init__(self, path):
        self.path = Path(path)

    @property
    def catalog(self) -> dict:
        return catalog.all_settings(self.groups)

    def defaults(self) -> dict:
        raise NotImplementedError

    def read(self) -> Loaded:
        try:
            text = self.path.read_text(encoding='utf-8')
        except FileNotFoundError:
            return Loaded({}, {}, '', False)
        try:
            data = json.loads(text)
            if not isinstance(data, dict):
                raise ValueError('not a JSON object')
        except ValueError as error:
            return Loaded({}, {}, sha(text), True, f"{self.path} is not valid JSON: {error}")
        comments = {k: v for k, v in data.items() if k.startswith('_')}
        overrides = {k: v for k, v in data.items() if not k.startswith('_')}
        return Loaded(overrides, comments, sha(text), True)

    def effective(self, overrides: dict) -> dict:
        out = self.defaults()
        out.update(copy.deepcopy(overrides))
        return out

    def render(self, overrides: dict, comments: dict) -> str:
        order = list(self.defaults())
        data = dict(comments)
        for key in sorted(overrides, key=lambda k: order.index(k) if k in order else len(order)):
            data[key] = overrides[key]
        return json.dumps(data, indent=2) + '\n'

    def check(self, overrides: dict) -> Check:
        errors, warnings = [], []
        unknown = sorted(set(overrides) - set(self.defaults()))
        if unknown:
            errors.append(f"unknown settings: {', '.join(unknown)}")
        eff = self.effective({k: v for k, v in overrides.items() if k not in unknown})
        virtual = getattr(self, 'virtual', False)
        for key, spec in self.catalog.items():
            _check_value(spec, eff.get(key), errors, virtual)
        return Check(errors, warnings)

    def check_text(self, text: str) -> None:
        """Raise SaveError when the program itself would refuse this file."""

    def apply_note(self) -> str:
        return ''


def _check_value(spec, value, errors, virtual=False):
    name = f"{spec.key} ({spec.label})"
    if spec.kind in ('float', 'int'):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(f"{name}: {value!r} is not a number")
            return
        if spec.kind == 'int' and value != int(value):
            errors.append(f"{name}: {value} is not a whole number")
        if spec.min is not None and value < spec.min:
            errors.append(f"{name}: {value:g} is under the lowest allowed {spec.min:g}")
        high = spec.virtual_max if virtual and getattr(spec, 'virtual_max', None) is not None else spec.max
        if high is not None and value > high:
            errors.append(f"{name}: {value:g} is over the highest allowed {high:g}")
    elif spec.kind == 'bool' and not isinstance(value, bool):
        errors.append(f"{name}: {value!r} is not true or false")
    elif spec.kind == 'time' and hhmm_minutes(value) is None:
        errors.append(f"{name}: {value!r} is not a time HH:MM")
    elif spec.kind == 'date' and value:
        try:
            datetime.date.fromisoformat(str(value))
        except ValueError:
            errors.append(f"{name}: {value!r} is not a date YYYY-MM-DD")
    elif spec.kind == 'choice' and catalog.choice_value(spec.key, value) not in spec.choices:
        errors.append(f"{name}: {value!r} is not one of {', '.join(spec.choices)}")
    elif spec.kind == 'symbols' and not (isinstance(value, list) and all(isinstance(s, str) for s in value)):
        errors.append(f"{name}: must be a list of ticker symbols")
    elif spec.kind == 'sessions' and not (isinstance(value, list)
                                         and all(v in ('pre', 'regular', 'post') for v in value)):
        errors.append(f"{name}: must be a list of sessions: pre, regular, post")
    elif spec.kind == 'ints' and not (isinstance(value, list) and all(isinstance(v, int) and not isinstance(v, bool)
                                                                      and (v >= spec.min if spec.min is not None
                                                                           else v > 0) for v in value)):
        errors.append(f"{name}: must be a list of whole numbers "
                      + (f"of at least {spec.min:g}" if spec.min is not None else "over 0"))
    elif spec.kind == 'text' and not (isinstance(value, str) and value.strip()):
        errors.append(f"{name}: must not be empty")
    elif spec.kind == 'checks' and not (isinstance(value, list) and all(v in catalog.TECH_CHECKS for v in value)):
        errors.append(f"{name}: must be a list of checks: {', '.join(catalog.TECH_CHECKS)}")
    elif spec.kind == 'json':
        why = catalog.json_check(spec.key, value)
        if why:
            errors.append(f"{name}: {why}")
    elif spec.kind == 'ratings' and not (isinstance(value, list) and value
                                        and all(v in catalog.NEWS_RATINGS for v in value)):
        errors.append(f"{name}: must be a list of one or more news ratings: {', '.join(catalog.NEWS_RATINGS)}")


class TraderTarget(Target):
    """The shared trade_settings.json: every account reads it (live replaces its limits and goal with the
    live_* settings), until the accounts have their own files (AccountTarget)."""
    name = 'trader'
    title = 'SIP trader'
    groups = catalog.TRADER_GROUPS
    shared = True
    mode = None

    @classmethod
    def default_path(cls, data_dir=None) -> Path:
        return Path(data_dir or default_data_dir()) / 'trading' / 'trade_settings.json'

    def defaults(self) -> dict:
        return {k: (v.copy() if isinstance(v, (list, dict)) else v) for k, v in _trade_defaults().items()}

    def read(self) -> Loaded:
        loaded = super().read()
        if loaded.comments and not loaded.error:
            # the trader refuses unknown keys, comments included
            loaded.error = f"{self.path} has keys the trader refuses: {', '.join(loaded.comments)}"
        return loaded

    def render(self, overrides: dict, comments: dict) -> str:
        return super().render(overrides, {})

    def settings(self, overrides: dict) -> TradeSettings:
        eff = self.effective(overrides)
        out = TradeSettings(**eff)
        out.symbol_denylist = [str(s).strip().upper() for s in out.symbol_denylist]
        return out

    def check(self, overrides: dict) -> Check:
        c = super().check(overrides)
        if c.errors:
            return c
        e, w = c.errors, c.warnings
        s = self.effective(overrides)
        t = {k: hhmm_minutes(v) for k, v in s.items() if self.catalog.get(k) and self.catalog[k].kind == 'time'}

        def order(keys, what, error=True):
            vals = [t[k] for k in keys]
            if vals != sorted(vals) or len(set(vals)) != len(vals):
                (e if error else w).append(f"{what}: {' < '.join(f'{k} {s[k]}' for k in keys)} must hold")
        order(['entry_start', 'entry_end', 'flatten_at'], 'Regular session')
        if not t['entry_end'] <= t['manage_end'] < t['flatten_at']:     # entries may stop when managing does
            e.append(f"Regular session: entry_end {s['entry_end']} <= manage_end {s['manage_end']} < flatten_at "
                     f"{s['flatten_at']} must hold")
        if t['flatten_at'] >= 16 * 60:
            e.append(f"flatten_at {s['flatten_at']} must be before 16:00 (the regular session ends)")
        if t['entry_start'] < 9 * 60 + 30:
            w.append(f"entry_start {s['entry_start']} is before the 9:30 open: regular entries can't fill before it")
        if s['extended_hours']:
            order(['pre_entry_start', 'pre_entry_end'], 'Pre-market')
            order(['post_entry_start', 'post_entry_end', 'ext_flatten_at'], 'After hours')
            order(['ext_manage_end', 'ext_flatten_at'], 'After hours')
            if t['pre_entry_start'] < 4 * 60 or t['pre_entry_end'] > 9 * 60 + 30:
                e.append("pre-market entries must be inside 04:00-09:30")
            if t['post_entry_start'] < 16 * 60 or t['ext_flatten_at'] >= 20 * 60:
                e.append("after-hours entries and the flatten must be inside 16:00-20:00")
        if s['min_price'] > s['max_price']:
            e.append(f"min_price {s['min_price']} is over max_price {s['max_price']}: nothing could be traded")
        if s['score_fair'] > s['score_good']:
            e.append(f"score_fair {s['score_fair']} must be at or under score_good {s['score_good']}")
        if s['goal_enabled'] and s['goal_period'] in agbrf.PERIODS:
            edge = s['goal_win_rate'] * s['goal_reward_risk'] - (1 - s['goal_win_rate'])
            if edge <= 0:
                e.append(f"AGBRF: win rate {s['goal_win_rate']} with reward:risk {s['goal_reward_risk']} has no edge "
                         f"({edge:.2f} per $ risked): the trader would refuse every cycle")
        if s['goal_start']:
            try:
                datetime.date.fromisoformat(s['goal_start'])
            except ValueError:
                pass                                   # reported by the catalog check
        # Warnings: legal, but likely not what was meant
        cron = {'flatten_at': '15:55', 'ext_flatten_at': '19:50'}
        for key, at in cron.items():
            if s[key] != at:
                w.append(f"{key} {s[key]}: the crontab runs the scheduled flatten at {at}; it only acts at or after "
                         f"{key}, so a time after {at} means no scheduled flatten that day")
        if s['max_risk_per_trade'] > s['max_position_dollars']:
            w.append("max_risk_per_trade is over the position cost limit: the cost limit always sets the size")
        if s['max_daily_loss'] < s['max_risk_per_trade']:
            w.append("max_daily_loss is under one trade's risk: a single stopped trade trips the kill switch")
        if s['max_total_exposure'] < s['max_position_dollars']:
            w.append("max_total_exposure is under one position's cost: full positions can't be placed")
        if s['dynamic_positions'] and s['market_factor_bearish'] == 0 and s['score_factor_poor'] == 0:
            w.append("both the bearish and poor factors are 0: no entries on weak days")
        if s['goal_enabled'] and 'goal_trades_regular' in s:
            # a scale-in entry places 3 buys (and its exits count too): max_orders_per_day, a whole-day cap,
            # can stop entries long before the session caps add up
            caps = s['goal_trades_regular'] + (s['goal_trades_pre'] + s['goal_trades_post'] if s['extended_hours'] else 0)
            if caps * 3 > s['max_orders_per_day']:
                w.append(f"the session entry caps allow {caps} entries a day; at up to 3 buy orders each that is "
                         f"{caps * 3} orders, over max_orders_per_day {s['max_orders_per_day']}: the order cap "
                         f"stops entries first")
        if s['live_max_risk_per_trade'] > s['live_position_dollars']:
            w.append("live_max_risk_per_trade is over live_position_dollars")
        return c

    def check_text(self, text: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'trade_settings.json'
            path.write_text(text, encoding='utf-8')
            try:
                TradeSettings.load(path, strict=True)
            except (TradeConfigError, TypeError) as error:
                raise SaveError(f"the trader would refuse this file: {error}") from error

    def apply_note(self) -> str:
        return (who_reads_trader_settings(trader_cron_modes()) + " The trader reads it at the start of every "
                "cycle: the change applies from the next 5 minute cycle.")


class AccountTarget(TraderTarget):
    """One account's own settings file, trade_settings_paper.json (paper and dry run) or
    trade_settings_live.json: plain setting names, no live_* settings, and only that account reads it."""
    groups = tuple(g for g in catalog.TRADER_GROUPS if g.name != 'Live (real money) limits')
    shared = False

    def __init__(self, path, mode, api=LEGACY_API, virtual=False):
        super().__init__(path)
        self.virtual = bool(virtual) and mode != 'live'     # a virtual / replay account: its own ranges
        if mode not in MODE_FILES:
            raise ValueError(f"no own settings file for mode {mode!r}")
        self.mode, self.api = mode, api
        # WeBull's profiles keep their first names; each other broker has its own (trading/<api>/)
        self.name = f'trader-{mode}' if api == LEGACY_API else f'trader-{api}-{mode}'
        who = '' if api == LEGACY_API else f"{catalog.API_TITLES.get(api, api)} "
        self.title = f"{who}Live trader (REAL MONEY)" if mode == 'live' else f"{who}Paper trader"
        if api != LEGACY_API:       # the broker is the profile's folder: no Broker API choice in it
            self.groups = tuple(g for g in self.groups if g.name != 'Broker API')

    @classmethod
    def path_for(cls, mode, data_dir=None, api=LEGACY_API) -> Path:
        return TradePaths(Path(data_dir or default_data_dir()), api).own / MODE_FILES[mode]

    def settings(self, overrides: dict) -> TradeSettings:
        out = super().settings(overrides)
        return out.live_rules() if self.mode == 'live' else out

    def check(self, overrides: dict) -> Check:
        c = super().check(overrides)
        shared_only = sorted(k for k in overrides if k.startswith('live_'))
        if shared_only:
            c.errors.append(f"{', '.join(shared_only)}: only for the shared trade_settings.json; this account's "
                            "own file sets the plain settings (max_position_dollars, goal_amount, ...)")
        c.warnings[:] = [w for w in c.warnings if not w.startswith('live_')]
        return c

    def check_text(self, text: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / MODE_FILES[self.mode]
            path.write_text(text, encoding='utf-8')
            try:
                TradeSettings.load(path, own_file=True, strict=True)
            except (TradeConfigError, TypeError) as error:
                raise SaveError(f"the trader would refuse this file: {error}") from error

    def apply_note(self) -> str:
        who = ('Only the LIVE trader (real money) reads this file' if self.mode == 'live'
               else 'Only the paper (and dry run) trader reads this file')
        return f"{who}, at the start of every cycle: the change applies from the next 5 minute cycle."


class ApiTarget(Target):
    """One broker API's own settings (the SIP trader per API stack): trading/<api>/api_settings.json, read
    by paper and live when the trader connects to that API."""

    def __init__(self, api, data_dir=None):
        from .broker import apis
        self.api = api
        super().__init__(apis.settings_file(api, TradePaths(Path(data_dir or default_data_dir()))))
        self.name = f'api-{api}'
        self.title = f"{catalog.API_TITLES.get(api, api)} API"
        self.groups = catalog.API_GROUPS[api]

    def defaults(self) -> dict:
        from .broker import apis
        return copy.deepcopy(apis.get(self.api).API_DEFAULTS)

    def check(self, overrides: dict) -> Check:
        from .broker import apis
        c = super().check(overrides)
        if overrides.get('enabled') and not apis.implemented(self.api):
            c.errors.append(f"{self.title}: a framework only (not built yet), it can't be turned on")
        return c

    def check_text(self, text: str) -> None:
        from .broker import apis
        try:
            data = json.loads(text)
            if isinstance(data, dict) and data.get('enabled') and not apis.implemented(self.api):
                raise TradeConfigError("a framework API (not built yet) can't be turned on")
            apis.check_settings(self.api, data, str(self.path))
        except (TradeConfigError, ValueError) as error:
            raise SaveError(f"the trader would refuse this file: {error}") from error

    def apply_note(self) -> str:
        return (f"Paper and live read this file each time a trader run connects to {catalog.API_TITLES.get(self.api, self.api)}: "
                "the change applies from the next cycle or fast pass.")


def other_apis() -> list:
    """The brokers after WeBull in the API stack (their trading profiles live in trading/<api>/)."""
    from .broker import apis
    return [a for a in apis.API_NAMES if a != LEGACY_API]


def api_targets(data_dir=None) -> list:
    from .broker import apis
    return [ApiTarget(a, data_dir) for a in apis.API_NAMES if a in catalog.API_GROUPS]


def split_files_exist(data_dir=None) -> bool:
    return any(AccountTarget.path_for(m, data_dir).exists() for m in MODE_FILES)


def split_plan(data_dir=None) -> dict:
    """The two account files made from the shared trade_settings.json: {mode: overrides}. Paper keeps
    every setting the shared file sets; live starts from the defaults (none of paper's changes) with the
    live limits and goal as plain settings, trading every session ($ a position in pre, day and after hours)."""
    shared = TraderTarget(TraderTarget.default_path(data_dir))
    loaded = shared.read()
    if loaded.error:
        raise SaveError(loaded.error)
    s = shared.settings(loaded.overrides)
    paper = {k: v for k, v in loaded.overrides.items() if not k.startswith('live_')}
    live = {'max_position_dollars': s.live_position_dollars, 'max_open_positions': s.live_max_positions,
            'max_risk_per_trade': s.live_max_risk_per_trade, 'max_daily_loss': s.live_max_daily_loss,
            'max_orders_per_day': s.live_max_orders_per_day, 'extended_hours': True,
            'goal_period': s.live_goal_period, 'goal_amount': s.live_goal_amount}
    return {'paper': paper, 'live': live}


def split(store: 'ChangeStore', data_dir=None, note: str = '') -> list:
    """Write trade_settings_paper.json and trade_settings_live.json from split_plan (each recorded in the
    change history). Refuses when either exists. The shared file is left as it was: a trader without
    the per-account files code keeps reading it, the new code reads the account files instead."""
    plan = split_plan(data_dir)
    targets = {m: AccountTarget(AccountTarget.path_for(m, data_dir), m) for m in plan}
    there = [str(t.path) for t in targets.values() if t.path.exists()]
    if there:
        raise SaveError(f"already split: {', '.join(there)} exists")
    for mode, t in targets.items():
        c = t.check(plan[mode])
        if c.errors:
            raise SaveError(f"{t.path.name}: " + '; '.join(c.errors))
    note = note.strip() or 'split the shared trade_settings.json into one file per account'
    return [store.save(t, plan[m], note, '', action='split') for m, t in targets.items()]


class ManagerTarget(Target):
    name = 'manager'
    title = 'SIP process manager'
    groups = catalog.MANAGER_GROUPS

    @classmethod
    def default_path(cls, manager_dir=None) -> Path:
        # $OSAetc/osa_sip_manager/config.json, else the old one in the state folder (install 2026-11-02n)
        return Path(mgr.state_config(manager_dir or default_manager_dir()))

    def defaults(self) -> dict:
        return copy.deepcopy(mgr.DEFAULT_CONFIG)

    def effective(self, overrides: dict) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'config.json')
            with open(path, 'w', encoding='utf-8') as handle:
                json.dump(overrides, handle)
            try:
                return mgr.load_config(path)
            except (ValueError, KeyError, TypeError, AttributeError):
                return super().effective(overrides)

    def check(self, overrides: dict) -> Check:
        c = super().check(overrides)
        e, w = c.errors, c.warnings
        if c.errors:
            return c
        s = self.effective(overrides)
        days = s['days']
        if not isinstance(days, list) or not all(isinstance(d, int) and 0 <= d <= 6 for d in days):
            e.append("days: a list of weekday numbers 0 (Monday) to 6 (Sunday)")
        elif not days:
            w.append("days is empty: SIP never runs")
        for d in s['holidays'] if isinstance(s['holidays'], list) else ['?']:
            try:
                datetime.date.fromisoformat(str(d))
            except ValueError:
                e.append(f"holidays: {d!r} is not a date YYYY-MM-DD")
        spans = []
        for i, win in enumerate(s['windows'] if isinstance(s['windows'], list) else []):
            ok = isinstance(win, list) and len(win) == 3
            a, b = (hhmm_minutes(win[0]), hhmm_minutes(win[1])) if ok else (None, None)
            if not ok or a is None or b is None or not isinstance(win[2], int) or isinstance(win[2], bool) \
                    or win[2] < 1:
                e.append(f"windows row {i + 1}: {win!r} must be [\"HH:MM\", \"HH:MM\", minutes >= 1]")
            elif a >= b:
                e.append(f"windows row {i + 1}: from {win[0]} must be before to {win[1]}")
            else:
                spans.append((a, b, i))
        spans.sort()
        for (a1, b1, i1), (a2, b2, i2) in zip(spans, spans[1:]):
            if a2 < b1:
                w.append(f"windows rows {i1 + 1} and {i2 + 1} overlap: the smaller every-N wins there")
        names = set()
        for i, a in enumerate(s['anchors'] if isinstance(s['anchors'], list) else []):
            if not isinstance(a, dict) or hhmm_minutes(a.get('at')) is None or not a.get('name'):
                e.append(f"anchors row {i + 1}: needs a name and a time 'at' HH:MM")
                continue
            if a['name'] in names:
                e.append(f"anchors: the name {a['name']!r} is used twice")
            names.add(a['name'])
            for flag in ('finish_before', 'preempt'):
                if not isinstance(a.get(flag, False), bool):
                    e.append(f"anchors {a['name']}: {flag} must be true or false")
            p = a.get('publish_within_min')
            if p is not None and (isinstance(p, bool) or not isinstance(p, (int, float)) or p <= 0):
                e.append(f"anchors {a['name']}: publish_within_min must be empty or minutes > 0")
        profiles = s['profiles']
        if not isinstance(profiles, dict) or not profiles:
            e.append("profiles: at least one profile is needed")
            profiles = {}
        known = analyzer_options()
        for name, args in profiles.items():
            if not isinstance(args, list) or not all(isinstance(x, str) for x in args):
                e.append(f"profiles {name}: options must be a list of strings")
                continue
            for bad in unknown_options(args, known):
                e.append(f"profiles {name}: {bad} is not an osa_sip_analyzer.py option (every run would fail)")
        if not isinstance(s['extra_args'], list) or not all(isinstance(x, str) for x in s['extra_args']):
            e.append("extra_args: must be a list of strings")
        else:
            for bad in unknown_options(s['extra_args'], known):
                e.append(f"extra_args: {bad} is not an osa_sip_analyzer.py option (every run would fail)")
        order = s['profile_order']
        if not order:
            e.append("profile_order: at least one profile")
        for name in order:
            if name not in profiles:
                e.append(f"profile_order names {name!r}, which is not a profile")
        for name in profiles:
            if name not in order:
                w.append(f"profile {name!r} is not in profile_order: it is never used")
        for name in order:
            v = s['default_minutes'].get(name)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
                w.append(f"default_minutes has no time for {name!r}: the longest one is assumed")
        if s['hang_sec'] <= s['tick_sec'] * 5:
            e.append("hang_sec must be well above tick_sec, or a healthy manager is restarted")
        assumed = [v for v in s['default_minutes'].values() if isinstance(v, (int, float))]
        if assumed and s['max_run_minutes'] < max(assumed):
            w.append("max_run_minutes is under a profile's assumed run time: those runs are stopped")
        if e:
            return c
        try:
            day = next_active_day(s, datetime.date.today())
            if day:
                mgr.simulate(s, day, lambda start, profile: 60.0 * s['default_minutes'].get(profile, 8.0))
        except Exception as error:                     # the planner itself fails: the manager would too
            e.append(f"the day plan fails with these settings: {error}")
        return c

    def check_text(self, text: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'config.json')
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write(text)
            try:
                mgr.load_config(path)
            except (ValueError, KeyError, TypeError) as error:
                raise SaveError(f"the SIP manager would refuse this file: {error}") from error

    def apply_note(self) -> str:
        return ("The running SIP manager keeps its settings until it is told to reload "
                "(osa_sip_manager.sh reload); the cron 'ensure' check reads this file every minute.")


def _osa_news():
    """The news stack's package (python/osa_news), importable from here."""
    import sys
    root = str(Path(__file__).resolve().parents[2] / 'osa_news')
    if root not in sys.path:
        sys.path.insert(0, root)
    from osa_news import hot, manager as news_manager
    return hot, news_manager


class NewsQueueTarget(Target):
    """The news manager's config.json: its closed-market queue keys are on this page; the file can hold the
    manager's other keys too (kept as they are)."""
    name = 'news-queue'
    title = 'News queue (news manager)'
    groups = catalog.NEWS_QUEUE_GROUPS

    @classmethod
    def default_path(cls, var_dir=None) -> Path:
        # $OSAetc/osa_news_manager/config.json, else the old $OSAvar one (install 2026-11-02n)
        return Path(mgr.state_config(Path(var_dir or default_var_dir()) / 'osa_news_manager'))

    def defaults(self) -> dict:
        _, nm = _osa_news()
        return {k: copy.deepcopy(v) for k, v in nm.DEFAULT_CONFIG.items() if not k.startswith('_')}

    def check(self, overrides: dict) -> Check:
        c = super().check(overrides)
        if c.errors:
            return c
        s = self.effective(overrides)
        start, fast_from, fast_to = (hhmm_minutes(s[k]) for k in ('queue_open_at', 'fast_from', 'fast_to'))
        if fast_from >= fast_to:
            c.errors.append(f"fast_from {s['fast_from']} must be before fast_to {s['fast_to']}")
        if start > fast_from:
            c.errors.append(f"queue_open_at {s['queue_open_at']} must be at or before fast_from {s['fast_from']} "
                            "(the open the items are fresh from)")
        elif fast_from - start > 30:
            c.warnings.append(f"queue_open_at is {fast_from - start} minutes before the open: the checks' quotes "
                              "are that old at the open")
        if s['fast_from'] != '04:00':
            c.warnings.append("fast_from is not 04:00: SIP's pre-market runs start at 4:00")
        if not s['queue_enabled']:
            c.warnings.append("the queue is off: weekend and overnight news will be too old for Monday's lists")
        return c

    def check_text(self, text: str) -> None:
        _, nm = _osa_news()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'config.json')
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write(text)
            try:
                nm.load_config(path)
            except (ValueError, KeyError, TypeError) as error:
                raise SaveError(f"the news manager would refuse this file: {error}") from error

    def apply_note(self) -> str:
        return ("The running news manager keeps its settings until it is told to reload "
                "(osa_news_manager.sh reload): the queue's next pass uses them.")


class NewsHotTarget(Target):
    """The news hot list's settings (news/hot/settings.json, osa_news hot.load_settings)."""
    name = 'news-hot'
    title = 'News hot list'
    groups = catalog.HOT_GROUPS

    @classmethod
    def default_path(cls, data_dir=None) -> Path:
        return Path(data_dir or default_data_dir()) / 'news' / 'hot' / 'settings.json'

    def defaults(self) -> dict:
        hot, _ = _osa_news()
        return copy.deepcopy(hot.DEFAULTS)

    def check(self, overrides: dict) -> Check:
        c = super().check(overrides)
        if c.errors:
            return c
        s = self.effective(overrides)
        if not any(r in s['ratings'] for r in ('explode', 'up_lot')):
            c.warnings.append("no up rating (explode, up_lot) is hot: SIP gets no news hot picks")
        if s['min_conf'] > 0.8:
            c.warnings.append(f"min_conf {s['min_conf']:g}: very few items are rated that sure")
        return c

    def apply_note(self) -> str:
        return ("The news manager reads this file at start and on reload (osa_news_manager.sh reload); SIP and the "
                "traders read the hot list it writes.")


def news_targets(data_dir=None, var_dir=None) -> list:
    return [NewsQueueTarget(NewsQueueTarget.default_path(var_dir)), NewsHotTarget(NewsHotTarget.default_path(data_dir))]


def target_class(name: str):
    """The Target class of a change record's target name (the history's catalogs)."""
    return {'manager': ManagerTarget, 'news-queue': NewsQueueTarget, 'news-hot': NewsHotTarget}.get(name, TraderTarget)


def trader_cron_modes(crontab_text: str | None = None) -> list:
    """The modes the crontab runs the trader cycle in (uncommented lines only), e.g. ['paper']."""
    if crontab_text is None:
        try:
            crontab_text = subprocess.run(['crontab', '-l'], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return []
    modes = []
    for line in crontab_text.splitlines():
        line = line.strip()
        m = re.search(r'osa_(?:sip_)?trader\.sh\s+cycle\b.*?--mode[ =](\w+)', line)    # old name too (trader_names)
        if m and not line.startswith('#') and not trader_names.prod_line(line) and m.group(1) not in modes:
            modes.append(m.group(1))
    return modes


ACCOUNTS = {'paper': 'paper (Webull sandbox)', 'live': 'live (real money)', 'dry_run': 'dry run (simulated)'}


def who_reads_trader_settings(cron_modes: list) -> str:
    """One sentence on which accounts use trade_settings.json, for the GUI and the save dialog."""
    running = ', '.join(ACCOUNTS.get(m, m) for m in cron_modes) or 'no account (no trader cycle in the crontab)'
    return (f"One settings file for every account. The crontab runs the trader now for: {running}. "
            "Live trading uses this same file but replaces the live_* limits and the goal with its own "
            "(Live (real money) limits group).")


def next_active_day(config, start: datetime.date, horizon: int = 14):
    for i in range(horizon):
        day = start + datetime.timedelta(days=i)
        if day.weekday() in config['days'] and day.isoformat() not in config['holidays']:
            return day
    return None


# ------------------------------------------------------------------------------------------------
# The analyzer's options (for the profile editor and the checks)
# ------------------------------------------------------------------------------------------------
_OPTIONS = None


def analyzer_options() -> dict:
    """--option -> {'help', 'takes_value', 'choices', 'default'} of osa_sip_analyzer.py."""
    global _OPTIONS
    if _OPTIONS is None:
        from . import cli
        out = {}
        for action in cli.build_parser()._actions:
            for opt in action.option_strings:
                if opt.startswith('--') and opt not in ('--help', '--version'):
                    out[opt] = {'help': action.help or '', 'takes_value': action.nargs != 0,
                                'choices': list(action.choices) if action.choices else [],
                                'default': None if action.default is None else str(action.default)}
        _OPTIONS = out
    return _OPTIONS


def unknown_options(args: list, known: dict) -> list:
    bad, i = [], 0
    while i < len(args):
        a = args[i]
        opt = a.split('=', 1)[0]
        if not opt.startswith('--') or opt not in known:
            bad.append(a)
            i += 1
            continue
        i += 2 if known[opt]['takes_value'] and '=' not in a else 1
    return bad


def args_to_pairs(args: list) -> list:
    """['--candidates', '30', '--no-charts'] -> [('--candidates', '30'), ('--no-charts', '')]."""
    known, out, i = analyzer_options(), [], 0
    while i < len(args):
        a = args[i]
        if '=' in a and a.startswith('--'):
            k, v = a.split('=', 1)
            out.append((k, v))
            i += 1
        elif a in known and known[a]['takes_value'] and i + 1 < len(args):
            out.append((a, args[i + 1]))
            i += 2
        else:
            out.append((a, ''))
            i += 1
    return out


def pairs_to_args(pairs: list) -> list:
    out = []
    for k, v in pairs:
        out.append(k)
        if v != '':
            out.append(str(v))
    return out


# ------------------------------------------------------------------------------------------------
# Differences
# ------------------------------------------------------------------------------------------------
def diff(before: dict, after: dict) -> list:
    """[{'key', 'old', 'new'}] for every setting whose effective value differs (None = not set)."""
    out = []
    for key in list(before) + [k for k in after if k not in before]:
        if before.get(key) != after.get(key):
            out.append({'key': key, 'old': before.get(key), 'new': after.get(key)})
    return out


def show(value) -> str:
    if value is None:
        return '(default)'
    if isinstance(value, bool):
        return 'on' if value else 'off'
    if isinstance(value, float):
        return f"{value:g}"
    if isinstance(value, (list, dict)):
        return json.dumps(value)
    return str(value)


# ------------------------------------------------------------------------------------------------
# The change store
# ------------------------------------------------------------------------------------------------
class ChangeStore:
    def __init__(self, root=None):
        self.root = Path(root or default_store_dir()).expanduser()
        self.log = self.root / 'changes.jsonl'

    def backup_dir(self, target: Target) -> Path:
        return self.root / 'backups' / target.name

    @contextlib.contextmanager
    def locked(self):
        _devdb().check_write(self.root)                       # the change history: never production's from dev
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self.root / '.lock', 'a') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def history(self, target: str | None = None, limit: int = 500) -> list:
        """Change records, newest first."""
        out = []
        try:
            with open(self.log, encoding='utf-8') as handle:
                for line in handle:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if target is None or rec.get('target') == target:
                        out.append(rec)
        except FileNotFoundError:
            pass
        return list(reversed(out))[:limit]

    def find(self, change_id: str) -> dict | None:
        return next((r for r in self.history(limit=10 ** 6) if r.get('id') == change_id), None)

    def last(self, target: Target) -> dict | None:
        recs = [r for r in self.history(target.name, limit=50) if r.get('file') == str(target.path)]
        return recs[0] if recs else None

    def changed_outside(self, target: Target) -> bool:
        """The file differs from what the last recorded save wrote (edited by hand since)."""
        last = self.last(target)
        return bool(last) and last.get('sha_after') != target.read().sha

    def save(self, target: Target, overrides: dict, note: str, expected_sha: str, comments: dict | None = None,
             action: str = 'save', allow_warnings: bool = True, extra: dict | None = None) -> dict:
        """Check, back up, write and record. Returns the change record; raises SaveError (nothing written)."""
        if not note.strip():
            raise SaveError("a note saying why is required for every change")
        with self.locked():
            current = target.read()
            if current.sha != expected_sha:
                raise StaleError(f"{target.path} changed on disk since it was loaded; reload it and redo the change")
            if comments is None:
                comments = current.comments
            check = target.check(overrides)
            if check.errors:
                raise SaveError('; '.join(check.errors))
            if check.warnings and not allow_warnings:
                raise SaveError('; '.join(check.warnings))
            text = target.render(overrides, comments)
            target.check_text(text)
            changes = diff(target.effective(current.overrides), target.effective(overrides))
            set_changes = diff(current.overrides, overrides)
            if not changes and not set_changes and current.exists:
                raise SaveError("nothing changed")
            now = datetime.datetime.now()
            backup = ''
            if current.exists:
                bdir = self.backup_dir(target)
                bdir.mkdir(parents=True, exist_ok=True)
                stem = f"{target.path.stem}.{now:{STAMP}}"
                path, n = bdir / f"{stem}.json", 1
                while path.exists():
                    path, n = bdir / f"{stem}_{n}.json", n + 1
                path.write_bytes(target.path.read_bytes())
                backup = str(path)
            _atomic_write(target.path, text)
            rec = {'id': f"{now:{STAMP}}_{target.name}_{os.getpid()}_{len(self.history(limit=10 ** 6))}",
                   'time': now.isoformat(timespec='seconds'), 'user': _user(), 'host': socket.gethostname(),
                   'target': target.name, 'file': str(target.path), 'action': action, 'note': note.strip(),
                   'changes': changes, 'set_changes': set_changes,
                   'before': current.overrides, 'after': overrides,
                   'comments_before': current.comments, 'comments_after': comments,
                   'existed': current.exists, 'backup': backup,
                   'sha_before': current.sha, 'sha_after': sha(text), 'warnings': check.warnings}
            if extra:
                rec.update(extra)
            with open(self.log, 'a', encoding='utf-8') as handle:
                handle.write(json.dumps(rec, sort_keys=True) + '\n')
                handle.flush()
                os.fsync(handle.fileno())
            return rec

    def restore(self, target: Target, change_id: str, side: str, note: str, expected_sha: str) -> dict:
        """Save the settings a recorded change had before ('before') or after ('after') it."""
        rec = self.find(change_id)
        if rec is None or rec.get('target') != target.name:
            raise SaveError(f"no {target.name} change {change_id}")
        if side not in ('before', 'after'):
            raise SaveError("restore side must be 'before' or 'after'")
        overrides = rec[side]
        comments = rec.get(f'comments_{side}', {})
        return self.save(target, copy.deepcopy(overrides), note, expected_sha, comments=copy.deepcopy(comments),
                         action=f'restore {side} {change_id}', extra={'restored_from': change_id})


def _user() -> str:
    try:
        return getpass.getuser()
    except Exception:                                  # no passwd entry (containers)
        return str(os.getuid())


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o7777 if path.exists() else 0o664
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix='.tmp', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
