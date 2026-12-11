# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA TAM / FAM process manager (one per model): runs every core's full and follow runs on the schedule, one child at
a time, instead of the cron lines. The Python twin of osa_prod's cpp/osa_managers/hold_manager.cpp (the same
config, schedule, rules, files and commands), built on the SIP manager's helpers (osa_sip/manager.py: supervisor,
heartbeat, control files, node gate, `ensure` cron backstop), as the SIP trader and regression managers are.

Each run is automate/run_osa_<model>_model.sh [--follow] [--core NAME], a short child in its own process group,
with OSA_REPO set to this checkout.

Schedule (config: DEV's own $OSA_DEV_DATA/etc/osa_hold_manager/<model>.json, over the built-in values; never
production's $OSAetc/osa_hold_manager/<model>.json, 12/04/2026; US Eastern, TZ from the wrapper):
  tam   full 03:00 and 20:30; follow 10:35 11:35 12:35 13:35 14:35 15:35; after the close follow 16:10
  fam   full 21:30;           follow 10:50 11:50 12:50 13:50 14:50 15:50; after the close follow 16:20
  days  0-4 (Monday to Friday)
  A market holiday is no run day: the built-in NYSE rules (osa_hold/market_days.py, OSA_MARKET_CLOSED extra days)
  and the SIP manager config's "holidays" list. On an early close day (osa_sip/market_calendar.py: the built-in list,
  the SIP manager's "early_closes" and this config's "early_closes") no follow run starts at or after the close. The
  after-close follow moves with the close (16:10 -> 13:10, 16:20 -> 13:20 on a 13:00 close), so it too is at or after
  the close and does not run: as osa_prod 958a428 (its due() skips every follow slot from the close on).
  Each slot runs once a day per core; a restart reads today's runs back from history.jsonl. A slot found later than
  its catch-up window (full_catch_up_min 180, follow_catch_up_min 30) is skipped (logged).
The hold trader (broker/hold.py, docs/automation/osa_hold_trader.md): off unless trader_mode is dry_run or virtual
(paper and live are refused). Then every core also runs automate/osa_hold_trader.sh cycle at trader_cycle (TAM
09:40, 09:50 and every 15 min to 15:50; FAM 09:40, 10:35 hourly to 15:35, 15:50) and the stop watch
(osa_hold_trader.sh stops) at trader_stops (TAM every 5 min 09:35-16:00; FAM 15:51, a Friday weekly-close check),
catch-up window trader_catch_up_min 10, limit trader_timeout_sec 300; on an early close none at or after the close.
agent_points ([[point, HH:MM], ...], default none): a Claude_AI dev hold core's decision points
(osa_hold_trader.sh agent --point P --core C, cores/hold_agent.py), for the dev cores only, while trader_mode is set.
trader_main (default true; 11/30/2026 "For the claude code AI trader turn on the TAM and FAM trading"): trader_mode is
manager-wide, so with "trader_main": false main gets no cycle / stops pass while the dev cores in the cores list (the AI
hold cores) trade; main's hold trader stays as it was.
SIP first: no heavy run (full, follow, cycle, agent) starts inside yield_windows (09:25-09:40, 15:55-16:05: SIP's
open and close), and with sip_lock_wait a full run waits while SIP's run lock (screeners/sip/.osa_sip.lock) is held;
a waiting slot still runs inside its catch-up window. The light jobs run beside a heavy one: the stop watch (not
while a cycle runs; a cycle waits for a running stop watch) and, after a trader pass, the website's status files
(automate/osa_admin_upload.sh osa_hold_trader, at most every upload_min 15 minutes; 0 or OSA_UPLOAD=0: never).
A dev core whose hold settings turn the agent on gets a pick_review after each of its full runs and a
warning_review after a follow run that leaves a warning on a plan its trader holds (while trader_mode is set).
With trader_mode off the schedule, the state and the history are exactly as before.
Limits: full_timeout_sec 5400, follow_timeout_sec 900 (SIGTERM to the run's group, SIGKILL 15 s later); hang_sec
180 (the supervisor restarts a manager whose heartbeat stopped; `ensure` restarts a hung supervisor).
Node gate: before a run the DRCM node gate (gate auto = automate/drtrade_node_gate.sh when it exists) is asked, at
most every gate_check_sec (60), gate_timeout_sec 25; a refusal or no answer starts nothing (fail closed).
No DEV cores list (no such file, or "cores": []): DEV has no hold cores, nothing runs. start / ensure print one line
(NO_CORES: "no DEV hold cores for tam: osa_hold_core.sh init tam NAME to make one") and exit 0 without starting a
manager; a running manager whose list goes away logs that line once and keeps running, idle, until it comes back.
Commands (osa_hold_manager.sh): run / follow [--core NAME] (by hand, first in line), pause, resume, drain, stop,
reload (the config is also re-read when it changes).

State DEV's $OSA_DEV_DATA/var/osa_hold_manager/<model> (state.json, history.jsonl, heartbeat, control/); logs
DEV's $OSA_DEV_DATA/logs/osa_hold_manager_<model>.log and osa_hold_mgr_<model>_<date>.log (each run's output), never
the main root's $OSAvar / $OSAlogs (production's, 12/04/2026): every command that writes (start, ensure, stop, run,
pause, ...) checks its state folder and the logs folder with python/osa_devdb.py check_dev_write first and refuses a
path outside $OSA_DEV_DATA (one ERROR line, exit 1). The runs it starts write where they did (the TAM / FAM model's
own data gate, osa_hold_manager.sh).

Standard library only (plus osa_hold.market_days, which needs pandas), on the system python3.

NOTICE: Rules based estimate from public market data. It is not financial advice.
"""

from __future__ import annotations

import argparse
import copy
import datetime
import json
import logging
import logging.handlers
import os
import signal
import socket
import subprocess
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_PYTHON = os.path.dirname(os.path.dirname(_HERE))
for _p in (os.path.join(_PYTHON, 'osa_sip'), os.path.join(_PYTHON, 'osa_hold')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from osa_sip import ai_keys  # noqa: E402
from osa_sip import hot_reload  # noqa: E402
from osa_sip import manager as sipm  # noqa: E402
from osa_sip import market_calendar  # noqa: E402

log = logging.getLogger('osa_hold.manager')

MODELS = ('tam', 'fam')
BASE_CONFIG = {
    'cores': ['main'], 'days': [0, 1, 2, 3, 4], 'full_catch_up_min': 180, 'follow_catch_up_min': 30,
    'full_timeout_sec': 5400, 'follow_timeout_sec': 900, 'gate': 'auto', 'gate_timeout_sec': 25, 'gate_check_sec': 60,
    'hang_sec': 180, 'supervisor_grace_sec': 60, 'early_closes': {},
    'trader_mode': 'off', 'trader_main': True, 'trader_catch_up_min': 10, 'trader_timeout_sec': 300,
    'agent_points': [], 'yield_windows': [['09:25', '09:40'], ['15:55', '16:05']], 'sip_lock_wait': True, 'upload_min': 15,
    'upload_timeout_sec': 300,
}
LIGHT_KINDS = ('stops', 'upload')        # beside a heavy run (full, follow, cycle, agent): at most one of each
AGENT_POINTS = ('pick_review', 'entry_review', 'warning_review', 'plan_adjust', 'nightly_tune', 'trade_plan')
TRADER_MODES = ('off', 'dry_run', 'virtual')
TRADER_KINDS = ('cycle', 'stops')
READ_ONLY_COMMANDS = ('status', 'config', 'schedule', 'history')     # the others write the state folder or the logs


def every(first: str, last: str, minutes: int) -> list[str]:
    a, b = hhmm_minutes(first), hhmm_minutes(last)
    return [f"{m // 60:02d}:{m % 60:02d}" for m in range(a, b + 1, minutes)]
CORE_CHARS = set('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-')


class ConfigError(ValueError):
    pass


def default_config(model: str) -> dict:
    c = copy.deepcopy(BASE_CONFIG)
    if model == 'fam':
        c['full'] = ['21:30']
        c['follow'] = ['10:50', '11:50', '12:50', '13:50', '14:50', '15:50']
        c['after_close_follow'] = ['16:20']
        c['trader_cycle'] = ['09:40'] + every('10:35', '15:35', 60) + ['15:50']
        c['trader_stops'] = ['15:51']
    else:
        c['full'] = ['03:00', '20:30']
        c['follow'] = ['10:35', '11:35', '12:35', '13:35', '14:35', '15:35']
        c['after_close_follow'] = ['16:10']
        c['trader_cycle'] = ['09:40'] + every('09:50', '15:50', 15)
        c['trader_stops'] = every('09:35', '16:00', 5)
    return c


def hhmm_minutes(text) -> int:
    try:
        h, m = str(text).split(':')
        h, m = int(h), int(m)
    except (TypeError, ValueError):
        return -1
    return h * 60 + m if 0 <= h < 24 and 0 <= m < 60 else -1


NO_CORES = "no DEV hold cores for {model}: osa_hold_core.sh init {model} NAME to make one ({path})"


def load_config(model: str, path: str | None = None) -> dict:
    """The built-in values, then the file's. A path that does not exist is no cores list: "cores" [] (DEV's own list
    only, 12/04/2026: no file means DEV has no hold cores; production's list is never read)."""
    config = default_config(model)
    if path and not os.path.exists(path):
        config['cores'] = []
    if path and os.path.exists(path):
        try:
            with open(path, encoding='utf-8') as handle:
                data = json.load(handle)
        except ValueError as error:
            raise ConfigError(f"{path}: {error}") from None
        if not isinstance(data, dict):
            raise ConfigError(f"{path} must hold a JSON object")
        unknown = sorted(k for k in data if k not in config and not k.startswith('_'))
        if unknown:
            raise ConfigError(f"unknown settings: {', '.join(unknown)}")
        for k, v in data.items():
            if not k.startswith('_'):
                config[k] = v
    for k in ('full', 'follow', 'after_close_follow', 'trader_cycle', 'trader_stops'):
        if not isinstance(config[k], list) or any(not isinstance(x, str) or hhmm_minutes(x) < 0 for x in config[k]):
            raise ConfigError(f"{k} must be a list of HH:MM times")
    if not isinstance(config['cores'], list):
        raise ConfigError('cores must be a list of core names (main first; [] none)')
    for c in config['cores']:
        if not isinstance(c, str) or not c or set(c) - CORE_CHARS:
            raise ConfigError(f"bad core name {json.dumps(c)}")
    base = default_config(model)
    for k, v in config.items():
        want = type(base[k])
        if want in (int, float):
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ConfigError(f"{k} must be a number")
        elif not isinstance(v, want):
            raise ConfigError(f"{k} must be a {want.__name__}")
    if not isinstance(config['gate'], str):
        raise ConfigError('gate must be a string')
    for item in config['agent_points']:
        if not isinstance(item, list) or len(item) != 2 or item[0] not in AGENT_POINTS or not isinstance(item[1], str) \
                or hhmm_minutes(item[1]) < 0:
            raise ConfigError(f"agent_points must be [[point, HH:MM], ...] with a point of {', '.join(AGENT_POINTS)}")
    for w in config['yield_windows']:
        if not isinstance(w, list) or len(w) != 2 or any(not isinstance(x, str) or hhmm_minutes(x) < 0 for x in w):
            raise ConfigError('yield_windows must be [[HH:MM, HH:MM], ...]')
    if config['trader_mode'] not in TRADER_MODES:
        raise ConfigError(f"trader_mode must be one of {', '.join(TRADER_MODES)} (paper and live are refused for "
                          f"holds)")
    return config


def data_dir() -> str:
    return os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or os.path.expanduser('~/osa_data')


def var_dir() -> str:
    return os.environ.get('OSAvar') or os.path.join(data_dir(), 'var')


def dev_dir() -> str:
    """DEV's data root ($OSA_DEV_DATA, ~/osa_public_data): the dev hold cores and DEV's cores list (12/04/2026)."""
    return os.path.expanduser(os.environ.get('OSA_DEV_DATA') or '~/osa_public_data')


def default_root(model: str) -> str:
    """The manager's state folder: DEV's $OSA_DEV_DATA/var/osa_hold_manager/<model> (12/04/2026), never the main
    root's $OSAvar (production's hold manager)."""
    return os.path.join(dev_dir(), 'var', 'osa_hold_manager', model)


def log_dir() -> str:
    """The manager's logs and its runs' output: DEV's $OSA_DEV_DATA/logs (12/04/2026), never $OSAlogs."""
    return os.path.join(dev_dir(), 'logs')


def _devdb():
    """python/osa_devdb.py (standard library only): DEV's data root and its write check."""
    if _PYTHON not in sys.path:
        sys.path.insert(0, _PYTHON)
    import osa_devdb
    return osa_devdb


def check_dev_write(path) -> str:
    """The path, when it is under $OSA_DEV_DATA; else osa_devdb.DevWriteRefused (a PermissionError)."""
    return str(_devdb().check_dev_write(path))


def config_file(model: str) -> str:
    """OSA_HOLD_MANAGER_CONFIG, else DEV's own $OSA_DEV_DATA/etc/osa_hold_manager/<model>.json (osa_hold_core.sh init /
    remove keep its cores list there), whether it exists or not: never the main root's (production's cores list,
    12/04/2026: its cores are production's, so DEV ran into "no core" for each of them)."""
    if os.environ.get('OSA_HOLD_MANAGER_CONFIG'):
        return os.path.expanduser(os.environ['OSA_HOLD_MANAGER_CONFIG'])
    return os.path.join(dev_dir(), 'etc', 'osa_hold_manager', f'{model}.json')


def short_host() -> str:
    return socket.gethostname().split('.')[0]


def local_day(ts: float) -> datetime.date:
    return datetime.datetime.fromtimestamp(ts).date()


def at_time(day: datetime.date, hhmm: str) -> float:
    m = hhmm_minutes(hhmm)
    return datetime.datetime.combine(day, datetime.time(m // 60, m % 60)).timestamp()


def hms(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts).strftime('%H:%M:%S')


def early_closes(config: dict) -> dict:
    """The early closes {'YYYY-MM-DD': minutes}: the built-in list and the SIP manager's, this config's over them."""
    table = dict(market_calendar.closes())
    table.update(market_calendar.merge(config.get('early_closes') or {}))
    return table


def sip_holidays() -> set:
    """The SIP manager config's "holidays" list (osa_sip_manager config.json)."""
    try:
        path = sipm.state_config(os.path.join(var_dir(), 'osa_sip_manager'))
        doc = sipm.read_json(path, {}) or {}
    except Exception:                       # noqa: BLE001 - no config: no extra holidays
        return set()
    days = doc.get('holidays') if isinstance(doc, dict) else None
    return {d for d in days if isinstance(d, str)} if isinstance(days, list) else set()


def market_holiday(day: datetime.date) -> str:
    """Why `day` is a market holiday ('' when it is not): the NYSE rules or the SIP manager's list."""
    if day.isoformat() in sip_holidays():
        return 'a market holiday (SIP manager list)'
    if day.weekday() < 5:
        try:
            from osa_hold.market_days import is_trading_day
            if not is_trading_day(day):
                return 'a market holiday (NYSE rules)'
        except ImportError:
            pass
    return ''


def day_slots(config: dict, day: datetime.date, table: dict | None = None,
              after_close: bool = False) -> list[tuple]:
    """The day's (kind, HH:MM) slots, in time order; the after-close follows moved with the day's close.
    after_close=True: (kind, HH:MM, after_close) with after_close True for an after_close_follow run (kept on an early
    close, as the C++ Slot.after_close)."""
    close = market_calendar.close_minute(day, early_closes(config) if table is None else table)
    out = [('full', t, False) for t in config['full']] + [('follow', t, False) for t in config['follow']]
    out += [('follow', market_calendar.shift_hhmm(t, close), True) for t in config['after_close_follow']]
    if config.get('trader_mode', 'off') != 'off':
        out += [('cycle', t, False) for t in config['trader_cycle']] + \
            [('stops', t, False) for t in config['trader_stops']]
        out += [(f"agent:{point}", t, False) for point, t in config.get('agent_points') or []]
    out = sorted(out, key=lambda s: hhmm_minutes(s[1]))
    return out if after_close else [(k, t) for k, t, _ in out]


def early_close_skip(kind: str, at: str, after_close: bool, close: int) -> bool:
    """No follow run (nor trader pass) at or after an early close; the after-close follow runs were moved past it on
    purpose (day_slots) and run (else the 16:10 / 16:20 run, shifted to 13:10 / 13:20, never ran on a 13:00 close)."""
    return kind != 'full' and not after_close and close < market_calendar.REGULAR_CLOSE and hhmm_minutes(at) >= close


def trader_kind(kind: str) -> bool:
    return kind in TRADER_KINDS or kind.startswith('agent:')


def catch_up_key(kind: str) -> str:
    return 'full_catch_up_min' if kind == 'full' else 'trader_catch_up_min' if trader_kind(kind) \
        else 'follow_catch_up_min'


def timeout_key(kind: str) -> str:
    return 'full_timeout_sec' if kind == 'full' else 'upload_timeout_sec' if kind == 'upload' \
        else 'trader_timeout_sec' if trader_kind(kind) else 'follow_timeout_sec'


def in_yield(config: dict, now: float) -> bool:
    m = datetime.datetime.fromtimestamp(now)
    t = m.hour * 60 + m.minute
    return any(hhmm_minutes(a) <= t < hhmm_minutes(b) for a, b in config['yield_windows'])


def core_root(model: str, core: str) -> str:
    """main: the main data root; a dev hold core: DEV's $OSA_DEV_DATA/cores/hold/<model>/<core> (12/04/2026)."""
    return data_dir() if core == 'main' else os.path.join(dev_dir(), 'cores', 'hold', model, core)


def agent_on(model: str, core: str) -> bool:
    """A Claude_AI hold core: a dev core whose hold settings turn the agent on."""
    if core == 'main':
        return False
    doc = sipm.read_json(os.path.join(core_root(model, core), 'trading', f'hold_settings_{model}.json'), {}) or {}
    return isinstance(doc, dict) and isinstance(doc.get('agent'), dict) and doc['agent'].get('enabled') is True


def agent_key(model: str, core: str) -> str:
    """The one AI key the hold core's agent needs (ai_keys.agent_key_name of its hold settings' agent; '' = none)."""
    doc = sipm.read_json(os.path.join(core_root(model, core), 'trading', f'hold_settings_{model}.json'), {}) or {}
    return ai_keys.agent_key_name(doc.get('agent') if isinstance(doc, dict) else None)


def own_trades(model: str, core: str) -> bool:
    """An ai_trader hold core (11/24): its agent writes its own plans (agent.own_trades), a trade_plan after each full run."""
    if not agent_on(model, core):
        return False
    doc = sipm.read_json(os.path.join(core_root(model, core), 'trading', f'hold_settings_{model}.json'), {}) or {}
    return doc['agent'].get('own_trades') is True


def held_warnings(model: str, core: str, mode: str) -> bool:
    """Does a plan the core's trader holds carry a WATCH / TRIM / SELL warning in the model's plan book?"""
    root = core_root(model, core)
    book = sipm.read_json(os.path.join(root, 'trading', 'webull', mode, f'hold_{model}', 'book.json'), {}) or {}
    held = {p.get('plan_id') for p in (book.get('positions') or {}).values()
            if isinstance(p, dict) and (p.get('shares') or 0) > 0}
    plans = sipm.read_json(os.path.join(root, 'screeners', model, 'reports', f'{model}_plans.json'), {}) or {}
    return any(isinstance(p, dict) and p.get('id') in held and p.get('warnings')
               for p in (plans.get('active') or {}).values())


def slot_key(day: datetime.date, kind: str, at: str, core: str) -> str:
    return f"{day.isoformat()} {kind} {at} {core}"


def _signal(proc, sig):
    try:
        os.killpg(proc.pid, sig)
    except OSError:
        try:
            proc.send_signal(sig)
        except OSError:
            pass


def skip_core(config: dict, kind: str, core: str) -> bool:
    """True when the slot never runs on the core: an agent point on main (the agent runs on a dev hold core only), or a
    trader pass (cycle / stops) on main with trader_main false (osa_prod 4a273e9: the AI hold cores trade, main's hold
    trader stays off)."""
    if core != 'main':
        return False
    return kind.startswith('agent:') or (kind in TRADER_KINDS and not config.get('trader_main', True))


class HoldManager:
    def __init__(self, files, model: str, config_path=None, repo=None, clock=time.time, launcher=None,
                 gate_runner=None, holiday=None, sip_lock=None):
        self.files, self.model = files, model
        self.config_path = config_path or config_file(model)
        self.config = load_config(model, self.config_path)
        self.repo = repo or os.environ.get('OSA_REPO') or os.path.dirname(_PYTHON)
        self.clock = clock
        self.launcher = launcher or self._popen
        self.gate_runner = gate_runner or (lambda argv: sipm.run_gate(argv, self.config['gate_timeout_sec']))
        self.holiday = holiday or market_holiday
        self.gate = dict(sipm.GATE_UNASKED)
        self.child = None
        self.light = None                   # the stop watch or an upload, beside the heavy child
        self.cone_proc = None               # the class forecast cone after a main run (osa_class_cone.sh)
        self.agent_queue: list = []         # (point, core) asked for by a finished run
        self.upload_due = False
        self.last_upload = 0.0
        self.sip_lock = sip_lock or (lambda: sipm.sip_lock_holder(data_dir()) is not None)
        self.lock_handle = None
        self.stop_requested = self.paused = False
        self.started = clock()
        self.done: set = set()
        self.wanted: list = []              # (kind, core) asked for by hand
        self.reason = 'starting'
        self.last_run = None
        self.config_watch = hot_reload.Watcher('hold_manager_config', self.config_path,
                                               lambda p: load_config(model, p), self._apply_config,
                                               f"hold_manager:{model}", dev_dir(), current=self.config, logger=log)
        # (its settings change record: DEV's $OSA_DEV_DATA/var/hot_reload, 12/04/2026, never the main root's)

    def _apply_config(self, config: dict) -> None:
        self.config = config
        self.note_no_cores()

    def note_no_cores(self) -> bool:
        """True when the cores list is empty: logged once (again only after it had cores)."""
        if self.config['cores']:
            self._no_cores_logged = False
            return False
        if not getattr(self, '_no_cores_logged', False):
            log.warning(NO_CORES.format(model=self.model, path=self.config_path))
            self._no_cores_logged = True
        return True

    def acquire(self) -> bool:
        self.files.create()
        self.lock_handle = sipm.take_lock(self.files.lock)
        if self.lock_handle is None:
            return False
        today = local_day(self.clock()).isoformat()
        for h in sipm.read_history(self.files.history, 500):
            if h.get('day') == today:
                self.done.add(f"{today} {h.get('kind')} {h.get('at')} {h.get('core')}")
        return True

    def _popen(self, argv, out, env):
        return subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                start_new_session=True, env=env)

    # ---- the schedule ----
    def due(self, now: float, light: bool = False):
        """(kind, at, core) to run now, or None (self.reason says why); light: the stop watch slots only."""
        day = local_day(now)
        if self.wanted and not light:
            kind, core = self.wanted[0]
            return kind, 'by hand', core
        if not self.config['cores']:
            self.reason = 'no DEV hold cores'
            return None
        if day.weekday() not in [d for d in self.config['days'] if isinstance(d, int)]:
            self.reason = 'not a run day'
            return None
        why = self.holiday(day)
        if why:
            self.reason = why
            return None
        table = early_closes(self.config)
        close = market_calendar.close_minute(day, table)
        for kind, at, after_close in day_slots(self.config, day, table, after_close=True):
            t = at_time(day, at)
            if now < t:
                continue
            if (kind in LIGHT_KINDS) != light:
                continue
            if early_close_skip(kind, at, after_close, close):
                continue                    # an early close: no follow run (nor trader pass) at or after the close
            for core in self.config['cores']:
                if skip_core(self.config, kind, core):
                    continue                # the agent runs on a dev hold core only; trader_main false: no main pass
                key = slot_key(day, kind, at, core)
                if key in self.done:
                    continue
                window = self.config[catch_up_key(kind)] * 60
                if now - t > window:
                    self.done.add(key)
                    log.warning("%s %s %s (%s) skipped: %.0f min late, past its catch-up window", self.model, kind,
                                at, core, (now - t) / 60)
                    continue
                return kind, at, core
        if not light:
            self.reason = 'waiting for the next slot'
        return None

    def launch(self, now: float, kind: str, at: str, core: str, why: str) -> None:
        if kind == 'upload':
            argv = [os.path.join(self.repo, 'automate', 'osa_admin_upload.sh'), 'osa_hold_trader']
        elif kind in TRADER_KINDS:
            argv = [os.path.join(self.repo, 'automate', 'osa_hold_trader.sh'), kind, '--model', self.model, '--mode',
                    self.config['trader_mode']]
        elif kind.startswith('agent:'):
            argv = [os.path.join(self.repo, 'automate', 'osa_hold_trader.sh'), 'agent', '--model', self.model,
                    '--mode', self.config['trader_mode'], '--point', kind.split(':', 1)[1]]
        else:
            argv = [os.path.join(self.repo, 'automate', f'run_osa_{self.model}_model.sh')]
        if kind == 'follow':
            argv.append('--follow')
        if core != 'main':
            argv += ['--core', core]
        logs = log_dir()
        os.makedirs(check_dev_write(logs), exist_ok=True)
        out_path = os.path.join(logs, f"osa_hold_mgr_{self.model}_{datetime.date.fromtimestamp(now):%Y%m%d}.log")
        out = open(out_path, 'a', encoding='utf-8')
        out.write(f"--- {hms(now)} {kind} {at} core {core} ({why})\n")
        out.flush()
        env = dict(ai_keys.child_env(), OSA_REPO=self.repo)
        if kind.startswith('agent:') and agent_on(self.model, core):      # D3: the hold agent's key to its agent job only
            ai_keys.inject(env, agent_key(self.model, core))
        try:
            proc = self.launcher(argv, out, env)
        except Exception:
            out.close()
            raise
        child = {'proc': proc, 'kind': kind, 'at': at, 'core': core, 'why': why, 'start': now, 'out': out,
                 'out_path': out_path, 'pos': out.tell()}
        if kind in LIGHT_KINDS:
            self.light = child
        else:
            self.child = child
        log.info("%s %s %s (core %s) started: %s", self.model, kind, at, core, why)

    def reap(self, now: float) -> None:
        self._reap(now, 'child')
        self._reap(now, 'light')

    def _reap(self, now: float, attr: str) -> None:
        c = getattr(self, attr)
        if not c:
            return
        rc = c['proc'].poll()
        limit = self.config[timeout_key(c['kind'])]
        if rc is None and now - c['start'] > limit and not c.get('killed'):
            log.error("%s %s pid %s passed its %.0fs limit: stopping it", self.model, c['kind'], c['proc'].pid, limit)
            c['killed'] = now
            _signal(c['proc'], signal.SIGTERM)
        elif rc is None and c.get('killed') and now - c['killed'] > 15:
            _signal(c['proc'], signal.SIGKILL)
        if rc is None:
            return
        c['out'].close()
        from osa_sip.trader_manager import last_line
        summary = last_line(c['out_path'], c['pos'])
        # the wrappers: 0 done, 2 done with failed stocks, 3 another run active
        result = 'timeout' if c.get('killed') else 'ok' if rc in (0, 2) else 'busy' if rc == 3 else f"exit {rc}"
        record = {'day': local_day(c['start']).isoformat(), 'kind': c['kind'], 'at': c['at'], 'core': c['core'],
                  'why': c['why'], 'start': c['start'], 'end': now, 'duration': round(now - c['start'], 1), 'rc': rc,
                  'result': result, 'summary': summary}
        sipm.append_history(self.files.history, record)
        self.last_run = record
        log.log(logging.INFO if result == 'ok' else logging.WARNING, "%s %s %s (core %s) %s in %.1fs: %s", self.model,
                c['kind'], c['at'], c['core'], result, now - c['start'], summary)
        setattr(self, attr, None)
        kind, core = c['kind'], c['core']
        if kind in TRADER_KINDS and rc == 0:
            self.upload_due = True
        if kind == 'upload':
            self.last_upload = c['start']
        if result == 'ok' and kind in ('full', 'follow') and core == 'main':
            self.class_cone(now)            # follow: hourly, the sale-day book reads (osa_prod's hold_manager.cpp)
        if result == 'ok' and self.config['trader_mode'] != 'off' and agent_on(self.model, core):
            point = ('trade_plan' if own_trades(self.model, core) else 'pick_review') if kind == 'full' else \
                'warning_review' if kind == 'follow' and \
                held_warnings(self.model, core, self.config['trader_mode']) else None
            if point and (point, core) not in self.agent_queue:
                self.agent_queue.append((point, core))

    def class_cone(self, now: float) -> None:
        """The TAM / FAM class forecast cone of the new top 10 (the owner 11/25: "lets produce 3 cone classes SIP, TAM,
        and FAM"; automate/osa_class_cone.sh, python/osa_forecast_classes/hold_cone.py; osa_prod's hold_manager.cpp
        class_cone): one at a time, never waited for; its output in DEV's logs ($OSA_DEV_DATA/logs/
        osa_class_cone_<model>_<date>.log) and its files in DEV's root (12/04/2026)."""
        if self.cone_proc is not None and self.cone_proc.poll() is None:
            return
        self.cone_proc = None
        argv = [os.path.join(self.repo, 'automate', 'osa_class_cone.sh'), self.model]
        try:
            logs = check_dev_write(log_dir())
            os.makedirs(logs, exist_ok=True)
            with open(os.path.join(logs, f"osa_class_cone_{self.model}_{datetime.date.fromtimestamp(now):%Y%m%d}.log"),
                      'a', encoding='utf-8') as out:
                self.cone_proc = self.launcher(argv, out, dict(ai_keys.child_env(), OSA_REPO=self.repo))
            log.info("%s class cone started", self.model)
        except Exception as error:          # noqa: BLE001 - the cone never stops the manager
            log.error("%s class cone could not start: %s", self.model, error)

    def uploads(self) -> bool:
        return float(self.config.get('upload_min') or 0) > 0 and os.environ.get('OSA_UPLOAD', '1') != '0'

    def _start(self, now, d, why_prefix='scheduled') -> bool:
        """Ask the node gate and launch d = (kind, at, core); False when the gate refuses."""
        kind, at, core = d
        self.gate = sipm.ask_gate(self.gate, now, sipm.gate_command(self.config['gate'], self.repo),
                                  self.gate_runner, self.config['gate_check_sec'],
                                  f"osa_hold_manager_{self.model}", log)
        if not self.gate.get('ok'):
            self.reason = f"node gate: {self.gate.get('reason')}"
            return False
        try:
            self.launch(now, kind, at, core, why_prefix if at in ('by hand', 'after a run', 'after a pass')
                        else f"{why_prefix} {at}")
            self.reason = f"running {kind} (core {core})"
        except Exception as error:      # noqa: BLE001
            log.error("%s %s could not start: %s", self.model, kind, error)
        return True

    def light_tick(self, now: float) -> None:
        """The light jobs beside the heavy one: an upload after trader passes, the stop watch."""
        if self.light is not None:
            return
        if self.upload_due and self.uploads() and \
                now - self.last_upload >= 60 * float(self.config.get('upload_min') or 0):
            self.upload_due = False
            self._start(now, ('upload', 'after a pass', 'main'), 'the hold trader page')
            return
        d = self.due(now, light=True)
        if d and not (self.child and self.child['kind'] == 'cycle'):
            if self._start(now, d):
                self.done.add(slot_key(local_day(now), *d))

    # ---- the loop ----
    def read_commands(self) -> None:
        try:
            names = sorted(n for n in os.listdir(self.files.control) if not n.startswith('.'))
        except OSError:
            return
        for name in names:
            path = os.path.join(self.files.control, name)
            cmd = sipm.read_json(path, {}) or {}
            try:
                os.unlink(path)
            except OSError:
                pass
            what = cmd.get('cmd')
            log.info("command: %s", what)
            if what in ('stop', 'drain'):
                self.stop_requested = self.stop_requested or what == 'stop'
                self.paused = True
            elif what == 'pause':
                self.paused = True
            elif what == 'resume':
                self.paused = False
            elif what in ('run', 'follow'):
                core = cmd.get('core') if isinstance(cmd.get('core'), str) and cmd.get('core') else 'main'
                self.wanted.append(('full' if what == 'run' else 'follow', core))
            elif what == 'reload':
                try:
                    self._apply_config(load_config(self.model, self.config_path))
                except (OSError, ValueError) as error:
                    log.error("config not reloaded: %s - the last good config stays", error)

    def tick(self, now: float) -> None:
        sipm.beat(self.files)
        self.read_commands()
        try:
            self.config_watch.poll()
        except Exception:                   # noqa: BLE001 - a reload problem never stops the manager
            log.exception("config reload failed")
        self.reap(now)
        today = local_day(now).isoformat()
        self.done = {k for k in self.done if k.startswith(today)}       # a new day: yesterday's slots are forgotten
        if not self.stop_requested and not self.paused and self.config['trader_mode'] != 'off':
            self.light_tick(now)
        if not self.child and not self.stop_requested and not self.paused:
            d = self.due(now)
            if d is None and self.agent_queue and self.config['trader_mode'] != 'off':
                point, qcore = self.agent_queue[0]
                d = (f"agent:{point}", 'after a run', qcore)
            if d and d[1] != 'by hand' and in_yield(self.config, now):
                self.reason = "SIP's open / close: heavy runs wait"
            elif d and d[0] == 'full' and self.config['sip_lock_wait'] and self.sip_lock():
                self.reason = "waiting for SIP's run lock"
            elif d and d[0] == 'cycle' and self.light is not None:
                self.reason = 'waiting for the stop watch'
            elif d and d[1] == 'after a run':
                if self._start(now, d, 'asked for by a finished run'):
                    self.agent_queue.pop(0)
            elif d:
                kind, at, core = d
                self.gate = sipm.ask_gate(self.gate, now, sipm.gate_command(self.config['gate'], self.repo),
                                          self.gate_runner, self.config['gate_check_sec'],
                                          f"osa_hold_manager_{self.model}", log)
                if not self.gate.get('ok'):
                    self.reason = f"node gate: {self.gate.get('reason')}"
                else:
                    by_hand = at == 'by hand'
                    if by_hand:
                        self.wanted.pop(0)
                    else:
                        self.done.add(slot_key(local_day(now), kind, at, core))
                    try:
                        self.launch(now, kind, at, core, 'asked for by hand' if by_hand else f"scheduled {at}")
                        self.reason = f"running {kind} (core {core})"
                    except Exception as error:      # noqa: BLE001
                        log.error("%s %s could not start: %s", self.model, kind, error)
        elif self.paused:
            self.reason = 'paused'
        self.write_state(now)

    def serve(self) -> None:
        signal.signal(signal.SIGTERM, self._on_term)
        signal.signal(signal.SIGINT, self._on_term)
        try:
            os.nice(10)                     # SIP first: the TAM / FAM runs never compete with it
        except OSError:
            pass
        log.info("OSA %s manager started on %s, pid %d, cores %s", self.model, short_host(), os.getpid(),
                 self.config['cores'])
        self.note_no_cores()
        try:
            while not (self.stop_requested and not self.child and not self.light):
                self.tick(self.clock())
                time.sleep(1.0)
        finally:
            if self.stop_requested:
                with open(self.files.stopped, 'w') as handle:
                    handle.write(f"{time.time():.0f}\n")
            self.write_state(self.clock(), stopped=True)
            log.info("OSA %s manager stopped", self.model)

    def _on_term(self, *_):
        self.stop_requested = True

    def next_slot(self, now: float):
        day = local_day(now)
        for kind, at in day_slots(self.config, day):
            if not all(slot_key(day, kind, at, c) in self.done for c in self.config['cores']
                       if not skip_core(self.config, kind, c)):
                return {'kind': kind, 'at': at}
        return None

    def write_state(self, now: float, stopped: bool = False) -> None:
        c = self.child
        state = {'model': self.model, 'host': short_host(), 'pid': os.getpid(), 'started': self.started, 'now': now,
                 'reason': self.reason, 'paused': self.paused, 'stopped': stopped, 'cores': self.config['cores'],
                 'child': {'kind': c['kind'], 'at': c['at'], 'core': c['core'], 'start': c['start'],
                           'pid': c['proc'].pid} if c else None,
                 'next': self.next_slot(now), 'last_run': self.last_run, 'gate': self.gate}
        if self.config['trader_mode'] != 'off':     # the light job and the agent queue (none while the trader is off)
            lc = self.light
            state['light'] = {'kind': lc['kind'], 'at': lc['at'], 'core': lc['core'], 'start': lc['start'],
                              'pid': lc['proc'].pid} if lc else None
            state['agent_queue'] = [list(q) for q in self.agent_queue]
        try:
            sipm.write_json(self.files.state, state)
        except OSError:
            pass


class HoldSupervisor(sipm.Supervisor):
    def __init__(self, files, config_path, model, foreground=False):
        super().__init__(files, config_path, foreground)
        self.model = model
        self.name = f'hold manager ({model})'

    def hang_sec(self):
        try:
            return load_config(self.model, self.config_path)['hang_sec']
        except (OSError, ValueError):
            return BASE_CONFIG['hang_sec']

    def spawn(self):
        pid = os.fork()
        if pid:
            return pid
        code = 1
        try:
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(sig, signal.SIG_DFL)
            self.lock_handle.close()
            root = logging.getLogger()
            for handler in list(root.handlers):
                root.removeHandler(handler)
            setup_logging(log_dir(), self.model, self.foreground)
            mgr = HoldManager(self.files, self.model, self.config_path)
            if mgr.acquire():
                mgr.serve()
                code = 0
            else:
                log.error("another hold manager (%s) holds %s", self.model, self.files.lock)
        except BaseException:
            log.exception("the hold manager failed")
        finally:
            logging.shutdown()
            os._exit(code)


def setup_logging(log_dir, model, foreground):
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter('%(asctime)s %(levelname)-7s %(message)s', '%Y-%m-%d %H:%M:%S')
    os.makedirs(log_dir, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(os.path.join(log_dir, f'osa_hold_manager_{model}.log'),
                                                   maxBytes=5 * 1024 * 1024, backupCount=5)
    handler.setFormatter(fmt)
    root.addHandler(handler)
    if foreground:
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)


def describe_status(state: dict, pid, sup, now=None) -> str:
    now = now or time.time()
    model = state.get('model', '?')
    if not pid:
        lines = [f"Hold manager ({model}): not running"]
    else:
        lines = [f"Hold manager ({model}) on {state.get('host', '?')}: running, pid {pid}"
                 f"{' PAUSED' if state.get('paused') else ''}, cores {json.dumps(state.get('cores', []))}",
                 f"Now:     {state.get('reason', '')}"]
    c = state.get('child')
    if c and pid:
        lines.append(f"Running: {c['kind']} {c['at']} (core {c['core']}), pid {c['pid']}, up {now - c['start']:.0f}s")
    n = state.get('next')
    if n:
        lines.append(f"Next:    {n['kind']} at {n['at']}")
    last = state.get('last_run')
    if last:
        lines.append(f"Last:    {datetime.datetime.fromtimestamp(last['start']):%m/%d %H:%M} {last.get('kind')} "
                     f"{last.get('at')} (core {last.get('core')}) {last.get('result')} in {last.get('duration')}s: "
                     f"{last.get('summary', '')}")
    lines.append(f"Supervisor: pid {sup}" if sup else "Supervisor: not running")
    return '\n'.join(lines)


def build_parser():
    p = argparse.ArgumentParser(prog='osa_hold_manager', description='OSA TAM / FAM process manager')
    p.add_argument('--model', choices=MODELS, required=True)
    p.add_argument('--dir', default=None, help="state folder (default DEV's $OSA_DEV_DATA/var/osa_hold_manager/<model>; "
                   "outside $OSA_DEV_DATA: refused for a command that writes)")
    p.add_argument('--config', default=None, help="config JSON (default DEV's $OSA_DEV_DATA/etc/osa_hold_manager/<model>.json; none: no cores)")
    sub = p.add_subparsers(dest='command')
    s = sub.add_parser('start', help='start the manager (and its supervisor) in the background')
    s.add_argument('--foreground', action='store_true')
    sub.add_parser('ensure', help='cron process check: start it if it is not running, restart it if hung')
    s = sub.add_parser('stop', help='stop the manager; a running run finishes first')
    s.add_argument('--wait', type=float, default=120)
    s = sub.add_parser('status', help='what the manager is doing')
    s.add_argument('--json', action='store_true')
    for name, text in (('run', 'a full run now'), ('follow', 'a follow run now')):
        s = sub.add_parser(name, help=text)
        s.add_argument('--core', default='main')
    for name, text in (('pause', 'start no runs until resume'), ('resume', 'undo pause / drain'),
                       ('drain', 'start no runs until restarted'), ('reload', 're-read the config file')):
        sub.add_parser(name, help=text)
    sub.add_parser('config', help='print the configuration in effect')
    sub.add_parser('schedule', help="today's slots")
    s = sub.add_parser('history', help='the last runs')
    s.add_argument('-n', type=int, default=20)
    return p


def main(argv=None):
    ai_keys.take()          # 12/11 D3: no AI key in this manager's environment; only its agent points get one
    args = build_parser().parse_args(argv)
    files = sipm.Files(args.dir or default_root(args.model))
    config_path = args.config or config_file(args.model)
    cmd = args.command or 'status'
    if cmd not in READ_ONLY_COMMANDS:
        try:                            # DEV's root only: the state, the control files and the logs (12/04/2026)
            check_dev_write(files.root)
            check_dev_write(log_dir())
        except PermissionError as error:
            print(f"ERROR - {error}")
            return 1
    pid = sipm.manager_pid(files)
    try:
        config = load_config(args.model, config_path)
    except (OSError, ValueError) as error:
        print(f"ERROR - bad config {config_path}: {error}")
        return 1

    if cmd in ('start', 'ensure') and not config['cores'] and not sipm.supervisor_pid(files) and not pid:
        print(f"INFO - {NO_CORES.format(model=args.model, path=config_path)}: the hold manager is not started")
        return 0

    if cmd in ('start', 'ensure'):
        sup = sipm.supervisor_pid(files)
        age = sipm.heartbeat_age(files)
        hang, grace = config['hang_sec'], config['supervisor_grace_sec']
        stale = age is not None and age > hang
        if cmd == 'ensure' and ((sup and stale and age > hang + grace) or (not sup and pid and stale)):
            setup_logging(log_dir(), args.model, False)
            log.error("process check: no heartbeat for %.0fs; restarting", age)
            if sup:
                try:
                    os.kill(sup, signal.SIGKILL)
                except OSError:
                    pass
            if pid and not sipm.kill_hung(pid, files):
                print(f"ERROR - could not stop the hung hold manager (pid {pid})")
                return 1
            logging.getLogger().handlers.clear()
            sup = pid = None
        if sup:
            if cmd == 'start':
                print(f"The hold manager ({args.model}) is already running (supervisor {sup}, manager {pid or '-'})")
            return 0
        foreground = cmd == 'start' and args.foreground
        if not foreground and not sipm.daemonize():
            for _ in range(50):
                time.sleep(0.1)
                pid = sipm.manager_pid(files)
                if pid and sipm.supervisor_pid(files):
                    break
            if cmd == 'start':
                print(f"Started the hold manager ({args.model}), pid {pid}" if pid else
                      f"ERROR - the hold manager ({args.model}) did not start (see its log)")
            return 0 if pid else 1
        setup_logging(log_dir(), args.model, foreground)
        supervisor = HoldSupervisor(files, config_path, args.model, foreground)
        if not supervisor.acquire():
            log.error("another hold supervisor (%s) is running", args.model)
            return 1
        supervisor.serve()
        return 0

    if cmd == 'stop':
        if not pid and not sipm.supervisor_pid(files):
            print(f"The hold manager ({args.model}) is not running")
            return 0
        sipm.send(files, 'stop')

        def up():
            return sipm.manager_pid(files) or sipm.supervisor_pid(files)
        deadline = time.time() + args.wait
        while time.time() < deadline and up():
            time.sleep(0.5)
        for target in (sipm.supervisor_pid(files), sipm.manager_pid(files)):
            if target:
                os.kill(target, signal.SIGTERM)
        for _ in range(60):
            if not up():
                break
            time.sleep(0.5)
        if up():
            print(f"ERROR - the hold manager ({args.model}) did not stop")
            return 1
        print(f"Stopped the hold manager ({args.model})")
        return 0

    if cmd == 'status':
        state = sipm.read_json(files.state, {}) or {}
        state.setdefault('model', args.model)
        state.setdefault('host', short_host())
        sup = sipm.supervisor_pid(files)
        if args.json:
            print(json.dumps({**state, 'manager_running': bool(pid), 'supervisor_pid': sup}, indent=1, sort_keys=True))
        else:
            print(describe_status(state, pid, sup))
        return 0 if pid or sup else 3

    if cmd in ('run', 'follow', 'pause', 'resume', 'drain', 'reload'):
        if not pid and not sipm.supervisor_pid(files):
            print(f"ERROR - the hold manager ({args.model}) is not running")
            return 1
        extra = {'core': args.core} if cmd in ('run', 'follow') else {}
        sipm.send(files, cmd, **extra)
        print(f"Sent '{cmd}' to the hold manager ({args.model})")
        return 0

    if cmd == 'config':
        print(json.dumps(config, indent=1))
        return 0

    if cmd == 'schedule':
        day = local_day(time.time())
        why = market_holiday(day)
        table = early_closes(config)
        close = market_calendar.close_minute(day, table)
        print(f"{day.isoformat()}: {why or 'a run day' if day.weekday() in config['days'] else 'not a run day'}, "
              f"close {close // 60:02d}:{close % 60:02d}")
        for kind, at, after_close in day_slots(config, day, table, after_close=True):
            skip = early_close_skip(kind, at, after_close, close)
            print(f"  {at} {kind}{' (not run: after the early close)' if skip else ''}")
        return 0

    if cmd == 'history':
        for h in sipm.read_history(files.history, args.n):
            print(f"{datetime.datetime.fromtimestamp(h['start']):%m/%d %H:%M:%S} {h['duration']:>7.1f}s "
                  f"{h['result']:<8} {h['kind']} {h['at']} core {h['core']}: {h.get('summary', '')}")
        return 0
    return 64


if __name__ == '__main__':
    sys.exit(main())
