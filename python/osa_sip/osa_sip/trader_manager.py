# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP trader process manager: runs the SIP trader instead of cron, one account (mode) per manager.

Why: cron starts a trader cycle every 5 minutes and nothing in between, so a buy that fills just after a
cycle has no exits for up to 5 minutes, the pre-market / after-hours watched stop is looked at every 5
minutes, and a new SIP list waits for the next cycle. The manager keeps the same trader commands (each
one a short child process, exactly what the cron lines ran) and adds:

  cycle     every 5 minutes on the clock (+2 s), 4:00-19:45, as the cron lines did; and right after the
            SIP manager writes a new day trade list (a list file changes), at most once every 45 s
  fast      every 30 s between cycles while the trader holds shares or has working orders (the day's
            ledger says so; nothing is started otherwise): order status and fills, exits for new
            fills, the watched stop and the broken-setup cancel, on Webull quotes where the account
            has them (osa_sip_trader.py fast)
  flatten   `flatten --scheduled` at 15:55:00 and 19:50:00 (19:55 until 11/13) (each a no-op unless it is the day's own)
  night     overnight news trading (broker/night.py, paper with news_overnight): every 5 minutes 20:00-04:00
            on the nights from Sunday to Thursday, every minute while the night holds or works something, and
            on in the morning until the night's positions are sold (night_cycles, night_min, night_fast_sec)

One child at a time (flatten first, then cycle or night, then fast), each with a time limit. The trader's own
lock, ledger and deterministic order ids are unchanged, so a crash or a restart picks up where it left
off and the old cron lines (kept commented in the crontab as the fallback) can never double an order.
A supervisor restarts the manager if it crashes or hangs, and cron runs `ensure` every minute as the
backstop, the same way as the SIP manager (osa_sip/manager.py, whose helpers this reuses).

One node trades an account: before each command the manager asks the DRCM node gate
(automate/drtrade_node_gate.sh, the same check that starts every crontab line), at most once every
gate_check_sec. Cron only asks it when `ensure` starts the manager; a manager already running would
otherwise go on trading on the standby after the workstation came back, or on the workstation while a
failback copy is pending. A refusal starts nothing (the slot passes, as when the manager is paused); no
gate script, or no DRCM cluster info, allows everything.

Fast passes in a persistent worker (fast_worker, on for paper by default): one long-lived
`osa_trader.sh fast-worker` process per mode keeps its imports and the broker API client and runs each
pass the manager sends it over a pipe (FastWorker; the same per-pass time limit: an overrun kills it). It is
restarted each new day, when the repository's HEAD changes, and after any pass that did not exit 0; it is
stopped while the manager is paused, draining or stopping.

The flatten (PROD trader_manager.cpp 11/20, the same rules here):
  * a flatten that fails or times out (an incomplete flatten exits 3) gets one alert and runs again while its window
    (late_flatten_sec) is open, at most FLATTEN_RETRIES more times
  * a due flatten never waits for a running cycle / night run: 2 min into its slot the run is stopped (TERM, then KILL
    15 s later) and the flatten starts after it
  * a flatten runs while the manager is paused or draining (closing what is held never waits); a due flatten the node
    gate refuses, and a flatten slot whose window passed without one, each get one error line and one alert
  * the slot is marked on disk (flatten_started.json: slot, pid and the /proc start time) while the flatten runs: a
    manager that restarts meanwhile never starts a second flatten for the same slot (a reused pid is not it)
  * a manager stop or crash never ends a running flatten: every child runs in its own session (start_new_session),
    so nothing of the manager's process group reaches it, and a stopping manager waits for it; the supervisor's
    orphan cleanup after a crash or hang (sipm.kill_orphans, <state>/children.json) stops the dead manager's other
    children (a cycle, the fast worker) but never a flatten (tag trader:flatten), as PROD kill_orphans

Standard library only, so it runs on the system python3 of RHEL 8, 9 and 10.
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
import subprocess
import sys
import time

from . import hot_reload
from . import manager as sipm
from . import market_calendar
from .cores import registry

log = logging.getLogger('osa_sip.trader_manager')

MODES = ('paper', 'live', 'dry_run', 'virtual')
DEFAULT_CONFIG = {
    'fast_sec': 30,                 # seconds between fast passes while something is held or working
    'cycle_min': 5,                 # the cycle grid, minutes
    'cycle_offset_sec': 2,          # seconds after each grid minute (cron started at :00)
    'day_start': '04:00',           # first cycle (US Eastern)
    'last_cycle': '19:45',          # last cycle; after it only the 19:50 flatten (its re-price ladder to 19:58:30)
    'flatten_times': ['15:55', '19:50'],
    'fast_end': '19:50',            # no fast pass from here (the flatten owns the end of the day)
    'new_list_gap_sec': 45,         # a new SIP list starts a cycle unless one started this recently,
                                    # or the next grid cycle is this close
    'list_settle_sec': 3,           # a list file must be this old before it counts (written whole)
    'late_cycle_sec': 240,          # a grid cycle still runs when found this late (a long child before it)
    'late_flatten_sec': 300,
    'child_gap_sec': 2.5,           # idle seconds between two commands (Webull allows 2 order queries per 2 s,
                                    # so one command's last calls and the next one's first never meet)
    'timeouts': {'cycle': 280, 'fast': 120, 'flatten': 660, 'night': 200},   # flatten: the 19:50 ladder to 19:59
    'night_cycles': 'auto',         # overnight news passes (broker/night.py, `night`): auto = paper when its trade
                                    # settings have news_overnight; true / false
    'night_min': 5,                 # a night pass every this many minutes 20:00-04:00 (Sunday-Thursday nights)
    'night_fast_sec': 60,           # ... and this often while the night holds or works something (in the
                                    # morning too, until the night's positions are sold)
    'fast_worker': 'auto',          # fast passes in one persistent worker process (broker/fast_worker.py) instead
                                    # of a new process every pass: auto = on for paper, off for live (and the
                                    # rest); true / false. Cycles and flattens are always their own processes.
    'hang_sec': 120,
    'supervisor_grace_sec': 60,
    'gate': 'auto',                 # the node gate command: auto = <repo>/automate/drtrade_node_gate.sh when it
                                    # exists (else none), '' = none
    'gate_check_sec': 60,           # how long one answer of the gate is used (the standby's asks ssh)
    'gate_timeout_sec': 25,         # a gate that does not answer in time refuses (its ssh gives up at 20 s)
    'gate_flatten_ahead_sec': 90,   # while idle this close before a flatten, keep the answer fresh, so the
                                    # flatten starts on time instead of waiting for the gate
}
PRIORITY = {'flatten': 0, 'cycle': 1, 'night': 1, 'fast': 2}
FLATTEN_RETRIES = 2             # a failed / timed-out flatten runs again this many times more inside its window
FLATTEN_PREEMPT_SEC = 120       # a running cycle / night run is stopped this far into a due flatten's slot
FLATTEN_MARK = 'flatten_started.json'
FAST_WORKER_TAG = 'trader:fast-worker'   # the fast worker's children.json tag (manager.kill_orphans drains it on stop)
FAST_WORKER_DRAIN_SEC = 120    # stop: seconds the fast worker gets to end its pass after its input closes


def proc_start(pid) -> int:
    """/proc/<pid>/stat start time (clock ticks after boot), -1 when the process is gone or a zombie."""
    try:
        with open(f"/proc/{int(pid)}/stat", encoding='utf-8') as handle:
            stat = handle.read()
        fields = stat[stat.rindex(')') + 2:].split()
        if fields[0] == 'Z':
            return -1
        return int(fields[19])
    except (OSError, ValueError, IndexError):
        return -1


def default_alert(mode: str, subject: str, text: str) -> None:
    """The manager's alert (a failed or missed flatten): automate/osa_alert_push.sh and osa_alert_mail.sh, as the
    trader's own default_alert; paper and live only, OSA_TRADER_ALERTS=off stops it. Fire and forget, never raises."""
    if mode not in ('paper', 'live') or os.environ.get('OSA_TRADER_ALERTS', 'on') == 'off':
        return
    repo = os.environ.get('OSA_PUBLIC_REPO') or os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))))
    for argv in ([os.path.join(repo, 'automate', 'osa_alert_push.sh')],
                 [os.path.join(repo, 'automate', 'osa_alert_mail.sh'), subject]):
        try:
            p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 text=True, start_new_session=True)
            p.stdin.write(f"{subject}: {text}")
            p.stdin.close()
        except Exception as error:          # noqa: BLE001
            log.warning("alert %s failed: %s", argv[0], error)


def load_config(path=None) -> dict:
    config = copy.deepcopy(DEFAULT_CONFIG)
    if path and os.path.exists(path):
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)
        unknown = sorted(set(data) - set(config))
        if unknown:
            raise ValueError(f"unknown settings: {', '.join(unknown)}")
        for k, v in data.items():
            config[k] = {**config[k], **v} if isinstance(config[k], dict) else v
    return config


def default_root(mode: str) -> str:
    if os.environ.get('OSA_TRADER_MANAGER_DIR'):
        return os.path.join(os.environ['OSA_TRADER_MANAGER_DIR'], mode)
    var = os.environ.get('OSAvar') or os.path.join(os.environ.get('OSA_DATA') or
                                                   os.path.expanduser('~/osa_data'), 'var')
    return os.path.join(var, 'osa_sip_trader_manager', mode)


def data_dir() -> str:
    return os.environ.get('OSA_DATA') or os.path.expanduser('~/osa_data')


def at(day: datetime.date, hhmm: str) -> float:
    h, m = hhmm.split(':')
    return datetime.datetime.combine(day, datetime.time(int(h), int(m))).timestamp()


class Schedule:
    """When each trader command is due. Times are local (TZ=America/New_York, set by main)."""

    def __init__(self, config: dict, holidays=None, early_closes=None):
        self.c = config
        self.holidays = holidays or (lambda: ())     # () -> the market holidays ('YYYY-MM-DD'), the SIP manager's
        # () -> {'YYYY-MM-DD': close minute} (market_calendar.early_closes_from); on an early close day the flattens,
        # the last cycle and the fast end move (15:55 -> 12:55, 19:55 -> 16:55, 19:50 -> 16:50)
        self.early_closes = early_closes or (lambda: market_calendar.merge(None))

    def at(self, day, hhmm):
        try:
            table = self.early_closes()
        except Exception:                   # noqa: BLE001 - unreadable: the built-in list
            table = market_calendar.merge(None)
        return at(day, market_calendar.shift_for(day, hhmm, table))

    def active(self, day: datetime.date) -> bool:
        """A weekday that is not a market holiday (the SIP manager's holiday list: no cycles, fast passes or
        flattens on a closed market)."""
        if day.weekday() >= 5:
            return False
        try:
            return day.isoformat() not in self.holidays()
        except Exception:                   # noqa: BLE001 - no holiday list: the weekdays decide
            return True

    def flatten_slots(self, day):
        return [self.at(day, t) for t in self.c['flatten_times']]

    def cycle_slot(self, now: float) -> float | None:
        """The latest grid cycle time at or before now (None outside 4:00-19:45, or on a flatten minute)."""
        day = datetime.date.fromtimestamp(now)
        if not self.active(day):
            return None
        first, last = at(day, self.c['day_start']), self.at(day, self.c['last_cycle'])
        step = self.c['cycle_min'] * 60
        if now < first + self.c['cycle_offset_sec']:
            return None
        k = int((min(now, last + self.c['cycle_offset_sec']) - first - self.c['cycle_offset_sec']) // step)
        slot = first + k * step
        while slot in [f for f in self.flatten_slots(day)] and k > 0:
            k -= 1
            slot = first + k * step
        return slot + self.c['cycle_offset_sec']

    def next_cycle(self, now: float) -> float | None:
        day = datetime.date.fromtimestamp(now)
        if not self.active(day):
            return None
        first, last = at(day, self.c['day_start']), self.at(day, self.c['last_cycle'])
        step = self.c['cycle_min'] * 60
        slot = first if now < first else first + (int((now - first) // step) + 1) * step
        flats = self.flatten_slots(day)
        while slot in flats:
            slot += step
        return slot + self.c['cycle_offset_sec'] if slot <= last else None

    def fast_window(self, now: float) -> bool:
        day = datetime.date.fromtimestamp(now)
        return self.active(day) and at(day, self.c['day_start']) <= now < self.at(day, self.c['fast_end'])


# broker.apis.API_NAMES (kept here so the manager still runs on a bare Python; a test checks they match)
API_NAMES = ('webull', 'alpaca', 'ibkr', 'tradier', 'schwab', 'tradestation', 'public', 'etrade')


def unit_name(mode: str, api: str = 'webull') -> str:
    """One manager per broker and mode (brokers trade in parallel): 'paper' / 'live' for WeBull as before,
    '<api>_<mode>' for the other brokers (its state folder, logs and node gate name)."""
    return mode if api == 'webull' else f"{api}_{mode}"


def repo_head(repo: str) -> str:
    """The commit the repository's HEAD points at ('' when it can't be read): a change means a code update."""
    git = os.path.join(repo, '.git')
    try:
        if os.path.isfile(git):                 # a worktree: "gitdir: <path>"
            with open(git, encoding='utf-8') as handle:
                git = handle.read().split(':', 1)[1].strip()
            git = git if os.path.isabs(git) else os.path.join(repo, git)
        with open(os.path.join(git, 'HEAD'), encoding='utf-8') as handle:
            head = handle.read().strip()
        if not head.startswith('ref:'):
            return head
        ref = head[4:].strip()
        common = git
        if os.path.exists(os.path.join(git, 'commondir')):
            with open(os.path.join(git, 'commondir'), encoding='utf-8') as handle:
                common = os.path.normpath(os.path.join(git, handle.read().strip()))
        for base in (git, common):
            try:
                with open(os.path.join(base, ref), encoding='utf-8') as handle:
                    return handle.read().strip()
            except OSError:
                pass
        with open(os.path.join(common, 'packed-refs'), encoding='utf-8') as handle:
            for line in handle:
                parts = line.split()
                if len(parts) == 2 and parts[1] == ref:
                    return parts[0]
    except (OSError, IndexError):
        pass
    return ''


class FastWorker:
    """The persistent fast pass worker process (broker/fast_worker.py), spoken to over its stdin / stdout."""

    def __init__(self, proc, day, head):
        self.proc, self.day, self.head = proc, day, head
        self.buf = b''
        self.sent = 0
        try:
            os.set_blocking(proc.stdout.fileno(), False)
        except (AttributeError, OSError, ValueError):
            pass

    @property
    def pid(self):
        return self.proc.pid

    def alive(self) -> bool:
        return self.proc.poll() is None

    def send(self) -> int:
        self.sent += 1
        self.proc.stdin.write((json.dumps({'id': self.sent}) + '\n').encode())
        self.proc.stdin.flush()
        return self.sent

    def reply(self):
        """The reply to the last pass sent, once it has come, else None."""
        try:
            while True:
                chunk = os.read(self.proc.stdout.fileno(), 65536)
                if not chunk:
                    break
                self.buf += chunk
        except (BlockingIOError, InterruptedError):
            pass
        except (OSError, ValueError):
            return None
        while b'\n' in self.buf:
            line, self.buf = self.buf.split(b'\n', 1)
            try:
                rep = json.loads(line.decode('utf-8', 'replace'))
            except ValueError:
                continue
            if rep.get('id') == self.sent:
                return rep
        return None

    def close(self) -> None:
        """Ask it to end (its input closes); the caller kills it if it does not."""
        for f in (self.proc.stdin, self.proc.stdout):
            try:
                f.close()
            except (OSError, ValueError, AttributeError):
                pass


def summarize(text: str) -> str:
    """What a command printed besides its log lines (its summary lines, joined), like last_line()."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    keep = [line for line in lines if not line[:4].isdigit()]
    return ' | '.join(keep)[:400] if keep else (lines or [''])[-1][:400]


class TraderManager:
    def __init__(self, files, mode: str, config_path=None, repo=None, log_dir=None, data=None, clock=time.time,
                 launcher=None, gate_runner=None, api: str = 'webull', worker_launcher=None, alert=None):
        self.files, self.mode, self.config_path = files, mode, config_path or files.config
        self.api, self.unit = api, unit_name(mode, api)
        self.config = load_config(self.config_path)
        self._holiday_cache = (0.0, ())
        self._early_close_cache = market_calendar.merge(None)
        self.schedule = Schedule(self.config, self._holidays, self._early_closes)
        self.repo = repo or os.environ.get('OSA_PUBLIC_REPO') or os.path.expanduser('~/git/osa_public')
        self.log_dir = log_dir or sipm.log_dir_from_env()
        self.data = data or data_dir()
        self.clock = clock
        # the Claude_AI core's agent: sizing on each new list, exits while something is held (agent.enabled only)
        self.agent = sipm.AgentJobs.for_core(self.repo, self.log_dir) if mode in ('virtual', 'dry_run') else None
        self.agent_lists = None
        self.agent_exits_at = 0.0
        # the production core's paper trader manager keeps the dev cores' virtual trader managers running
        self.dev_cores = None
        if mode == 'paper' and api == 'webull' and not os.environ.get('OSA_CORE_MAIN_DATA'):
            try:
                if registry.resolve().production:
                    self.dev_cores = sipm.DevCores('trader', self.repo, self.log_dir)
            except registry.CoreError as error:
                log.error("core registry: %s", error)
        self.launcher = launcher or self._popen
        self.child = None             # {'proc', 'kind', 'reason', 'start', 'out'}
        self.lock_handle = None
        self.stop_requested = False
        self.paused = False
        self.draining = False
        self.started = clock()
        self.last = {}                # kind -> last start time
        self.done_cycle_slot = None
        self.done_flatten = set()
        self.flatten_retries = {}     # flatten slot -> runs again after a failure (FLATTEN_RETRIES)
        self.flatten_alerted = set()  # due flatten slots the node gate refused (alerted once)
        self.flatten_missed = set()   # flatten slots whose window passed without a flatten (alerted once)
        # the alert hook: default_alert for a real manager; a manager with an injected launcher (the tests) only logs
        self.alert = alert or (default_alert if launcher is None else (lambda mode, subject, text: None))
        self.list_mtimes = self._list_mtimes()
        self.last_end = 0.0           # when the last command ended
        self.wanted = []              # (kind, reason) asked for by command or a new list
        self.last_result = None
        self.gate_runner = gate_runner or self._run_gate
        self.gate = dict(sipm.GATE_UNASKED)
        self.worker = None            # the persistent fast pass worker (FastWorker), when fast_worker is on
        self.worker_launcher = worker_launcher or self._popen_worker
        self.dying = []               # (proc, since): stopped workers, killed if they do not exit
        self.done_night_slot = None
        self._night_cache = {}        # 'open' / 'holidays': (checked at, answer)
        self._night_settings = None   # news_overnight from the trading profile, re-read when the file changes
        # hot reload (osa_sip/hot_reload.py): the config is re-read on its next tick after a change (mtime check),
        # validated by load_config; a bad file keeps the last good config. A dev core's managers.off stops it.
        self.config_watch = hot_reload.Watcher('trader_manager_config', self.config_path, load_config,
                                               self._apply_config, f"trader_manager:{self.unit}", self.data,
                                               current=self.config, logger=log)
        self.off_watch = None
        main = os.environ.get('OSA_CORE_MAIN_DATA')
        if main and os.environ.get('OSA_CORE') and os.path.realpath(main) != os.path.realpath(self.data):
            self.off_watch = hot_reload.FlagWatcher(os.path.join(registry.cores_dir(main), os.environ['OSA_CORE'],
                                                                 'var', 'managers.off'))
        self.manifest_watch = None
        if self.off_watch is not None and mode in ('virtual', 'dry_run'):
            name = os.environ['OSA_CORE']
            try:
                manifest = registry.resolve().manifest
            except registry.CoreError:
                manifest = {}
            self.manifest_watch = hot_reload.Watcher(
                'core_manifest', registry.manifest_path(main, name), lambda path: registry.resolve().manifest,
                self._apply_manifest, f"trader_manager:{self.unit}", self.data, current=manifest, logger=log)
        # the broker credentials' source: only its mtime is looked at (a new key restarts the fast worker): the
        # encrypted secrets database the wrapper loads them from (automate/osa_keys.sh), no plain-text file
        self.env_file = os.environ.get('WEBULL_ENV') or os.path.join(
            os.environ.get('DRSECRETS_DIR') or os.path.expanduser('~/.drsecrets'), 'drtrade_secrets.ehd')
        self._resume_from_history(clock())

    def _apply_config(self, config: dict) -> None:
        self.config = config
        self.schedule = Schedule(config, self._holidays, self._early_closes)

    def _early_closes(self):
        """The SIP manager's early closes (market_calendar.early_closes_from), with the holidays' hourly re-read."""
        self._holidays()
        return self._early_close_cache

    def _holidays(self):
        """The SIP manager's market holidays, re-read once an hour (night_hours.holidays_from)."""
        checked, days = self._holiday_cache
        now = time.monotonic()
        if checked and now - checked < 3600:
            return days
        try:
            from .broker import night_hours as night
            days = tuple(night.holidays_from(os.environ.get('OSAvar') or os.path.join(self.data, 'var')))
        except Exception:                   # noqa: BLE001 - no holiday list: the weekdays decide
            days = ()
        self._early_close_cache = market_calendar.early_closes_from(
            os.environ.get('OSAvar') or os.path.join(self.data, 'var'))
        self._holiday_cache = (now, days)
        return days

    def _apply_manifest(self, manifest: dict) -> None:
        """A dev core's core.json changed: its agent turns on / off now (run_mode needs a restart)."""
        on = bool((manifest.get('agent') or {}).get('enabled'))
        if on and self.agent is None:
            self.agent = sipm.AgentJobs.for_core(self.repo, self.log_dir)
        elif not on and self.agent is not None and not self.agent.busy(self.clock()):
            self.agent = None

    def hot_reload_tick(self) -> None:
        """The config file, the core's core.json and its managers.off, looked at each tick (osa_sip/hot_reload.py)."""
        for w in (self.config_watch, self.manifest_watch):
            if w is None:
                continue
            try:
                w.poll()
            except Exception:       # noqa: BLE001 - a reload problem never stops the manager
                log.exception("settings reload failed")
        if self.off_watch is not None and self.off_watch.poll() == 'appeared' and not self.stop_requested:
            log.warning("managers.off appeared (%s): the core is turned off - stopping after the running command",
                        self.off_watch.path)
            self.stop_requested = True

    def _resume_from_history(self, now: float) -> None:
        """After a restart, don't run again the grid cycle or flatten the last manager already started."""
        day = datetime.date.fromtimestamp(now)
        flats = self.schedule.flatten_slots(day) if self.schedule.active(day) else []
        for h in sipm.read_history(self.files.history, 500):
            start = h.get('start', 0)
            if datetime.date.fromtimestamp(start) != day:
                continue
            self.last[h.get('kind')] = max(self.last.get(h.get('kind'), 0), start)
            self.last_result = h
            if h.get('kind') == 'cycle' and str(h.get('reason', '')).startswith('cycle slot'):
                self.done_cycle_slot = self.schedule.cycle_slot(start)
            if h.get('kind') == 'night' and str(h.get('reason', '')).startswith('night slot'):
                step, off = self.config['night_min'] * 60, self.config['cycle_offset_sec']
                self.done_night_slot = (start - off) // step * step + off
            if h.get('kind') == 'flatten':
                self.done_flatten.update(t for t in flats if t - 60 <= start <= t + self.config['late_flatten_sec'])
        # a flatten the last manager started that still runs (the same process: pid and /proc start time): its slot
        # is done; a flatten that is gone may run again (a second one finds nothing to sell)
        mark = sipm.read_json(self.flatten_mark_path(), {}) or {}
        try:
            pid, started, slot = int(mark.get('pid') or 0), int(mark.get('proc_start', -2)), float(mark['slot'])
        except (KeyError, TypeError, ValueError):
            pid = 0
        if pid > 0 and proc_start(pid) == started:
            self.done_flatten.update(t for t in flats if abs(t - slot) < 1)

    def flatten_mark_path(self) -> str:
        return os.path.join(self.files.root, FLATTEN_MARK)

    def _alert(self, subject: str, text: str) -> None:
        try:
            self.alert(self.mode, subject, text)
        except Exception as error:          # noqa: BLE001 - an alert never stops the manager
            log.warning("alert failed: %s", error)

    # ---- setup ----
    def acquire(self) -> bool:
        self.files.create()
        self.lock_handle = sipm.take_lock(self.files.lock)
        return self.lock_handle is not None

    def wrapper(self) -> str:
        return os.path.join(self.repo, 'automate', 'osa_trader.sh')

    def _popen(self, argv, out):
        # the manager asked the node gate already: its children skip the CLI's own gate
        return subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                start_new_session=True, env={**os.environ, 'OSA_NODE_GATED': '1'})

    # ---- the persistent fast pass worker ----
    def worker_wanted(self) -> bool:
        v = self.config.get('fast_worker', 'auto')
        return self.mode == 'paper' if v == 'auto' else bool(v)

    def _popen_worker(self, argv, err):
        # the manager asks the node gate before each pass it sends, so the worker's passes skip the CLI's own
        return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                                start_new_session=True, env={**os.environ, 'OSA_NODE_GATED': '1'})

    def stop_worker(self, why: str) -> None:
        w = self.worker
        if w is None:
            return
        self.worker = None
        log.info("fast worker pid %s stopped: %s", w.pid, why)
        w.close()
        if w.alive():
            self._signal(w.proc, signal.SIGTERM)
            self.dying.append((w.proc, self.clock()))

    def reap_dying(self, now: float) -> None:
        keep = []
        for proc, since in self.dying:
            if proc.poll() is None:
                if now - since > 15:
                    self._signal(proc, signal.SIGKILL)
                keep.append((proc, since))
        self.dying = keep

    def fast_worker(self, now: float, out) -> 'FastWorker':
        """The worker for a pass now: (re)started for a new day, a code update, or when it is gone."""
        day = datetime.date.fromtimestamp(now)
        head = repo_head(self.repo)
        w = self.worker
        if w is not None:
            env_sig = hot_reload.stat_sig(self.env_file)
            why = ('it exited' if not w.alive() else 'a new day' if w.day != day
                   else 'the code changed' if w.head != head
                   else 'the broker credentials file changed' if env_sig != getattr(w, 'env_sig', env_sig) else '')
            if why:
                self.stop_worker(why)
        if self.worker is None:
            argv = [self.wrapper(), 'fast-worker', '--mode', self.mode]
            if self.api != 'webull':
                argv += ['--api', self.api]
            self.worker = FastWorker(self.worker_launcher(argv, out), day, head)
            wpid = getattr(self.worker.proc, 'pid', 0) or 0
            sipm.register_child(wpid, wpid, FAST_WORKER_TAG)
            self.worker.env_sig = hot_reload.stat_sig(self.env_file)
            log.info("fast worker started, pid %s", self.worker.pid)
        return self.worker

    # ---- may this node trade? ----
    def gate_command(self) -> list:
        return sipm.gate_command(self.config['gate'], self.repo)

    def flatten_ahead(self, now: float) -> bool:
        day = datetime.date.fromtimestamp(now)
        ahead = self.config['gate_flatten_ahead_sec']
        return self.schedule.active(day) and any(0 < t - now <= ahead and t not in self.done_flatten
                                                 for t in self.schedule.flatten_slots(day))

    def _run_gate(self, argv) -> int:
        return sipm.run_gate(argv, self.config['gate_timeout_sec'])

    def gate_allows(self, now: float) -> bool:
        """The node gate's answer (asked again once gate_check_sec old). Logged when it changes."""
        self.gate = sipm.ask_gate(self.gate, now, self.gate_command(), self.gate_runner, self.config['gate_check_sec'],
                                  f"osa_sip_trader_manager_{self.unit}", log)
        return self.gate['ok']

    AGENT_EXITS_EVERY = 900         # seconds between the agent's exit reviews while something is held

    def agent_tick(self, now: float) -> None:
        """The agent's sizing on each new list and its exit review while something is held."""
        lists = self._list_mtimes()
        if self.agent_lists is None:
            self.agent_lists = lists            # the lists at start count as seen
        elif lists != self.agent_lists and self.agent.launch(now, 'sizing'):
            self.agent_lists = lists
            return
        if now - self.agent_exits_at >= self.AGENT_EXITS_EVERY and self.something_open(now) \
                and self.agent.launch(now, 'exits'):
            self.agent_exits_at = now

    # ---- what is due ----
    def _list_files(self):
        reports = os.path.join(self.data, 'screeners', 'sip', 'reports')
        # news/hot/trader_wake: the news manager's wake for a checked explode / up_lot item (python/osa_news),
        # taken like a new SIP list
        return [os.path.join(reports, f) for f in ('sip_daytrade_top10.csv', 'sip_daytrade_top10_pre.csv',
                                                   'sip_daytrade_top10_regular.csv', 'sip_daytrade_top10_post.csv')] + \
            [os.path.join(self.data, 'news', 'hot', 'trader_wake')]

    def _list_mtimes(self) -> dict:
        out = {}
        for p in self._list_files():
            try:
                out[p] = os.path.getmtime(p)
            except OSError:
                out[p] = None
        return out

    def something_open(self, now: float) -> bool:
        """The day's ledger shows shares held or orders working (else a fast pass has nothing to do)."""
        try:
            from .broker.ledger import Ledger
            from .broker.settings import TradePaths
        except ImportError:
            return True
        from pathlib import Path
        day = datetime.date.fromtimestamp(now)
        try:
            state = Ledger(TradePaths(Path(self.data), self.api).ledger_file(self.mode, day)).state()
        except Exception:                   # noqa: BLE001 - unreadable ledger: let the trader look
            return True
        return bool(state.held() or state.open_orders())

    def due(self, now: float):
        """The next (kind, reason) to run now, or None."""
        day = datetime.date.fromtimestamp(now)
        c = self.config
        candidates = []
        if self.schedule.active(day):
            for t in self.schedule.flatten_slots(day):
                if t <= now < t + c['late_flatten_sec'] and t not in self.done_flatten:
                    candidates.append(('flatten', f"flatten at {hm(t)}", t))
            slot = self.schedule.cycle_slot(now)
            if slot is not None and slot != self.done_cycle_slot and now - slot <= c['late_cycle_sec']:
                candidates.append(('cycle', f"cycle slot {hm(slot)}", slot))
            if self._new_list(now):
                nxt = self.schedule.next_cycle(now)
                recent = now - self.last.get('cycle', 0) < c['new_list_gap_sec']
                soon = nxt is not None and nxt - now < c['new_list_gap_sec']
                if self.schedule.cycle_slot(now) is not None and not recent and not soon:
                    candidates.append(('cycle', 'new SIP list', None))
            if self._settings_changed(now) and self.schedule.cycle_slot(now) is not None:
                candidates.append(('cycle', 'trade settings changed', None))     # dynamic changes: a cycle now
        candidates += self.night_due(now)
        for kind, reason in self.wanted:
            candidates.append((kind, reason, None))
        if (not candidates and self.schedule.fast_window(now)
                and now - max(self.last.get('fast', 0), self.last.get('cycle', 0)) >= c['fast_sec']):
            nxt = self.schedule.next_cycle(now)
            if (nxt is None or nxt - now > 10) and self.something_open(now):
                candidates.append(('fast', 'something held or working', None))
        if not candidates:
            return None
        candidates.sort(key=lambda x: PRIORITY[x[0]])
        return candidates[0]

    # ---- overnight news passes ----
    def _cached(self, key: str, now: float, ttl: float, fn):
        at_, value = self._night_cache.get(key, (None, None))
        if at_ is None or now - at_ >= ttl:
            try:
                value = fn()
            except Exception as error:      # noqa: BLE001 - a broken check never stops the manager
                log.warning("night check %s failed: %s", key, error)
                value = False
            self._night_cache[key] = (now, value)
        return value

    def night_wanted(self, now: float) -> bool:
        v = self.config.get('night_cycles', 'auto')
        if v is False or self.mode not in ('paper', 'live'):
            return False
        from pathlib import Path
        from .broker.settings import TradePaths

        def source():
            return str(TradePaths(Path(self.data), self.api).settings_source(self.mode))

        def read(path):
            # re-read when the trading profile changes (mtime), not on a timer; a bad file keeps the last answer
            from .broker.settings import TradeSettings, live_night_refusal
            try:
                s = TradeSettings.load_for_mode(TradePaths(Path(self.data), self.api), self.mode)
            except Exception as error:      # noqa: BLE001 - a broken check never stops the manager
                last = self._night_settings.value if self._night_settings.has else None
                log.error("night check: %s not loaded (%s) - keeping news_overnight %s", path, error, last)
                return last
            if self.mode == 'live':     # the live night slot: only with the broker's live switch on and live_night
                from .broker import live_switch
                lvl = live_switch.level(TradePaths(Path(self.data), self.api).root, getattr(s, 'api', None) or self.api or 'webull', 'live')
                return {'live_ok': not live_night_refusal(s, lvl), 'news_overnight': bool(s.news_overnight)}
            return {'live_ok': False, 'news_overnight': bool(s.news_overnight)}
        if self._night_settings is None:
            self._night_settings = hot_reload.MtimeCache(source, read)
        got = self._night_settings.get()
        if not got:
            return False
        if self.mode == 'live':
            return got['live_ok'] and got['news_overnight']
        return v is True or got['news_overnight']

    def night_due(self, now: float) -> list:
        """[('night', reason, slot)] when an overnight pass is due, else []."""
        if not self.night_wanted(now):
            return []
        from pathlib import Path
        from .broker import night_hours as night
        from .broker.settings import TradePaths
        dt = datetime.datetime.fromtimestamp(now)
        holidays = self._cached('holidays', now, 3600, lambda: night.holidays_from(
            os.environ.get('OSAvar') or os.path.join(self.data, 'var')))
        is_night = night.in_night(dt, holidays)
        busy = self._cached('open', now, 20, lambda: night.something_open(TradePaths(Path(self.data), self.api),
                                                                           self.mode, dt))
        c = self.config
        if is_night:
            wake = os.path.join(self.data, 'news', 'hot', 'trader_wake')     # the news queue's 20:00 refresh
            try:
                wmt = os.path.getmtime(wake)
            except OSError:
                wmt = None
            if not hasattr(self, 'night_wake_mtime'):    # the first look: a wake from before counts as seen
                self.night_wake_mtime = wmt
            elif wmt is not None and wmt != self.night_wake_mtime:
                self.night_wake_mtime = wmt
                if now - wmt < 600:
                    return [('night', 'news wake', None)]
            start = datetime.datetime.combine(night.evening_of(dt), night.NIGHT_START).timestamp()
            step = c['night_min'] * 60
            slot = start + int((now - start) // step) * step + c['cycle_offset_sec']
            if slot <= now and slot != self.done_night_slot and now - slot <= c['late_cycle_sec']:
                return [('night', f"night slot {hm(slot)}", slot)]
        if busy and now - self.last.get('night', 0) >= c['night_fast_sec']:
            return [('night', 'night position held or working', None)]
        return []

    def _settings_changed(self, now: float) -> bool:
        """The mode's trade settings file changed (an edit in the Settings GUI or by hand) and has settled: the next
        cycle runs at once instead of at its slot (design rule 11/04: dynamic changes). The first look only notes it."""
        from pathlib import Path             # (was missing: the NameError was swallowed and the rule never fired)
        try:
            from .broker.settings import TradePaths
            path = TradePaths(Path(self.data), self.api).settings_source(self.mode)
            mt = os.path.getmtime(path)
        except Exception:                   # noqa: BLE001
            return False
        old = getattr(self, '_settings_mtime', None)
        if old is None:
            self._settings_mtime = mt
            return False
        if mt != old and now - mt >= self.config['list_settle_sec']:
            self._settings_mtime = mt
            log.info("trade settings changed (%s): a cycle now", path)
            return True
        return False

    def _new_list(self, now: float) -> bool:
        changed = False
        for p, old in list(self.list_mtimes.items()):
            try:
                mt = os.path.getmtime(p)
            except OSError:
                continue
            if mt != old and now - mt >= self.config['list_settle_sec']:
                self.list_mtimes[p] = mt
                changed = changed or old is not None
        return changed

    # ---- running a command ----
    def launch(self, now: float, kind: str, reason: str, mark=None) -> None:
        argv = [self.wrapper(), kind, '--mode', self.mode]
        if self.api != 'webull':            # WeBull's commands stay exactly as before
            argv += ['--api', self.api]
        if kind == 'flatten':
            argv.insert(2, '--scheduled')
        os.makedirs(self.log_dir, exist_ok=True)
        out_path = os.path.join(self.log_dir, f"osa_sip_trader_mgr_{self.unit}_{datetime.date.fromtimestamp(now):%Y%m%d}.log")
        out = open(out_path, 'a', encoding='utf-8')
        out.write(f"--- {datetime.datetime.fromtimestamp(now):%H:%M:%S} {kind} ({reason})"
                  f"{' [worker]' if kind == 'fast' and self.worker_wanted() else ''}\n")
        out.flush()
        worker = None
        if kind == 'fast' and self.worker_wanted():
            worker = self.fast_worker(now, out)
            worker.send()
            proc = worker.proc
        else:
            proc = self.launcher(argv, out)
            # the children registry (sipm.kill_orphans after a crash / hang); a flatten is never stopped by it
            sipm.register_child(getattr(proc, 'pid', 0) or 0, getattr(proc, 'pid', 0) or 0, f"trader:{kind}")
        self.child = {'proc': proc, 'kind': kind, 'reason': reason, 'start': now, 'out': out, 'out_path': out_path,
                      'pos': out.tell(), 'worker': worker, 'mark': mark}
        self.last[kind] = now
        if kind == 'cycle' and mark is not None:
            self.done_cycle_slot = mark
        if kind == 'flatten' and mark is not None:
            self.done_flatten.add(mark)
            # the slot is marked started on disk: a manager that restarts while this flatten still runs does not
            # start a second one for the same slot
            pid = getattr(proc, 'pid', 0) or 0
            try:
                sipm.write_json(self.flatten_mark_path(), {'slot': mark, 'start': now, 'pid': pid,
                                                           'proc_start': proc_start(pid) if pid else -1})
            except OSError as error:
                log.warning("flatten mark not written: %s", error)
        if kind == 'night':
            if mark is not None:
                self.done_night_slot = mark
            self._night_cache.pop('open', None)
        self.wanted = [w for w in self.wanted if w[0] != kind]
        log.info("started %s (%s), pid %s", kind, reason, getattr(proc, 'pid', '?'))

    def reap(self, now: float) -> None:
        self.reap_dying(now)
        c = self.child
        if not c:
            return
        if c.get('worker') is not None:
            self.reap_worker(now, c)
            return
        rc = c['proc'].poll()
        limit = self.config['timeouts'].get(c['kind'], 280)
        if rc is None and now - c['start'] > limit and not c.get('killed'):
            log.error("%s pid %s passed its %ds limit: stopping it", c['kind'], c['proc'].pid, limit)
            c['killed'] = now
            self._signal(c['proc'], signal.SIGTERM)
        elif rc is None and c.get('killed') and now - c['killed'] > 15:
            self._signal(c['proc'], signal.SIGKILL)
        if rc is None:
            return
        c['out'].close()
        summary = last_line(c['out_path'], c['pos'])
        result = 'timeout' if c.get('killed') else ('ok' if rc == 0 else f"exit {rc}")
        record = {'kind': c['kind'], 'reason': c['reason'], 'start': c['start'], 'end': now,
                  'duration': round(now - c['start'], 1), 'rc': rc, 'result': result, 'summary': summary}
        sipm.append_history(self.files.history, record)
        self.last_result = record
        self.last_end = now
        level = logging.INFO if rc == 0 else logging.WARNING
        log.log(level, "%s %s in %.1fs: %s", c['kind'], result, now - c['start'], summary)
        if c['kind'] == 'flatten':
            self.flatten_ended(now, c.get('mark'), result, summary)
        self.child = None

    def flatten_ended(self, now: float, mark, result: str, summary: str) -> None:
        """A flatten that failed or timed out: one alert, and it runs again while its window is open, at most
        FLATTEN_RETRIES more times (the slot was marked done at the start, so a failed flatten never ran again)."""
        try:
            os.unlink(self.flatten_mark_path())
        except OSError:
            pass
        if result == 'ok' or mark is None:
            return
        tries = self.flatten_retries.get(mark, 0)
        again = now < mark + self.config['late_flatten_sec'] and tries < FLATTEN_RETRIES
        if again:
            self.flatten_retries[mark] = tries + 1
            self.done_flatten.discard(mark)
        log.error("the flatten at %s ended %s: %s", hm(mark), result,
                  'running it again' if again else f"not run again (window over or tried {FLATTEN_RETRIES + 1} times)")
        self._alert(f"OSA trader {self.mode}: the flatten at {hm(mark)} ended {result}",
                    f"{summary[:120]}" + ('; running it again' if again else '; positions may carry overnight'))

    def preempt_for_flatten(self, now: float) -> None:
        """A due flatten never waits for a running cycle / night run: FLATTEN_PREEMPT_SEC into its slot (a normal
        cycle ends in seconds; a TERM in the middle of a place could leave an order with no ledger line, so only a
        run stuck past that is stopped) the run is stopped (TERM, then KILL 15 s later in reap) and the flatten
        starts after it."""
        c = self.child
        if not c or c.get('worker') is not None or c['kind'] == 'flatten' or c.get('killed'):
            return
        day = datetime.date.fromtimestamp(now)
        if not self.schedule.active(day):
            return
        for t in self.schedule.flatten_slots(day):
            if t + FLATTEN_PREEMPT_SEC <= now < t + self.config['late_flatten_sec'] and t not in self.done_flatten:
                log.warning("the flatten at %s is due: stopping the running %s (pid %s)", hm(t), c['kind'],
                            getattr(c['proc'], 'pid', '?'))
                c['killed'] = now
                self._signal(c['proc'], signal.SIGTERM)
                return

    def flatten_missed_check(self, now: float) -> None:
        """A flatten slot whose window passed without a flatten: one error line and one alert (it used to drop
        silently and the positions carried overnight)."""
        day = datetime.date.fromtimestamp(now)
        if not self.schedule.active(day):
            return
        for t in self.schedule.flatten_slots(day):
            if t + self.config['late_flatten_sec'] <= now < t + 3600 and t not in self.done_flatten \
                    and t not in self.flatten_missed:
                self.flatten_missed.add(t)
                log.error("the flatten at %s did not run in its window: positions may carry overnight", hm(t))
                self._alert(f"OSA trader {self.mode}: the flatten at {hm(t)} did not run in its window",
                            'positions may carry overnight')

    def reap_worker(self, now: float, c: dict) -> None:
        """A pass in the worker: its reply, or the worker gone, or the time limit (then it is killed)."""
        w = c['worker']
        rep = w.reply()
        limit = self.config['timeouts'].get('fast', 120)
        if rep is None:
            rc = w.proc.poll()
            if rc is None:              # as for a fast process: SIGTERM at the limit, SIGKILL 15 s later, and
                if now - c['start'] > limit and not c.get('killed'):    # nothing new starts until it is gone
                    log.error("fast pass in worker pid %s passed its %ds limit: stopping the worker", w.pid, limit)
                    c['killed'] = now
                    w.close()
                    self._signal(w.proc, signal.SIGTERM)
                elif c.get('killed') and now - c['killed'] > 15:
                    self._signal(w.proc, signal.SIGKILL)
                return
            if c.get('killed'):
                result, summary = 'timeout', f"stopped after {limit}s (the next pass starts a new worker)"
            else:
                result, summary = f"exit {rc}", f"the fast worker exited ({rc}) before answering"
            self.worker = None
            log.info("fast worker pid %s gone: %s", w.pid, result)
        else:
            rc = rep.get('rc')
            rc = rc if isinstance(rc, int) else 1
            result, summary = ('ok' if rc == 0 else f"exit {rc}"), summarize(rep.get('out') or '')
            if rc != 0:
                self.stop_worker(f"pass {result}")
        c['out'].close()
        record = {'kind': 'fast', 'reason': c['reason'], 'start': c['start'], 'end': now,
                  'duration': round(now - c['start'], 1), 'rc': rc, 'result': result, 'summary': summary,
                  'worker': w.pid}
        if rep is not None and rep.get('cpu') is not None:
            record['cpu'] = rep['cpu']
        sipm.append_history(self.files.history, record)
        self.last_result = record
        self.last_end = now
        log.log(logging.INFO if rc == 0 else logging.WARNING, "fast %s in %.1fs (worker): %s", result,
                now - c['start'], summary)
        self.child = None

    @staticmethod
    def _signal(proc, sig):
        try:
            os.killpg(proc.pid, sig)
        except (OSError, AttributeError):
            try:
                proc.send_signal(sig)
            except OSError:
                pass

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
            if what == 'stop':
                self.stop_requested = True
            elif what in ('pause', 'drain'):
                self.paused = self.paused or what == 'pause'
                self.draining = self.draining or what == 'drain'
            elif what == 'resume':
                self.paused = self.draining = False
            elif what == 'run' and cmd.get('kind') in PRIORITY:
                self.wanted.append((cmd['kind'], 'asked for by hand'))
            elif what == 'reload':
                try:
                    self._apply_config(load_config(self.config_path))
                except (OSError, ValueError) as error:
                    log.error("config not reloaded: %s - the last good config stays", error)

    def tick(self, now: float) -> None:
        sipm.beat(self.files)
        self.read_commands()
        self.hot_reload_tick()
        self.reap(now)
        self.preempt_for_flatten(now)
        if self.worker is not None and not self.child and (self.paused or self.draining or self.stop_requested
                                                            or not self.worker_wanted()):
            self.stop_worker('paused' if self.paused else 'draining' if self.draining
                             else 'stopping' if self.stop_requested else 'fast_worker is off')
        if self.agent is not None and not (self.paused or self.draining or self.stop_requested):
            try:
                self.agent_tick(now)
            except Exception:       # noqa: BLE001 - the agent never stops the trader
                log.exception("agent: launch failed")
        if self.dev_cores is not None and not (self.paused or self.draining or self.stop_requested) \
                and now - self.dev_cores.last >= self.dev_cores.interval and self.gate_allows(now):
            try:        # a dev core problem never stops production's own trading
                self.dev_cores.tick(now, self.data)
            except Exception:       # noqa: BLE001
                log.exception("dev cores: ensure failed")
                self.dev_cores.last = now
        if not self.child and not self.stop_requested and now - self.last_end >= self.config['child_gap_sec']:
            d = self.due(now)
            # paused / draining: no new cycles, but a due flatten still runs (closing what is held never waits)
            if d and (self.paused or self.draining) and d[0] != 'flatten':
                d = None
            if d and self.gate_allows(now):
                self.launch(now, *d)
            elif d and d[0] == 'flatten' and d[2] not in self.flatten_alerted:
                self.flatten_alerted.add(d[2])
                log.error("the %s is due but the node gate refuses it (or did not answer): not started", d[1])
                self._alert(f"OSA trader {self.mode}: the {d[1]} is due but the node gate refuses it",
                            'or the gate did not answer: not started')
            elif not d and not self.paused and not self.draining and self.flatten_ahead(now):
                self.gate_allows(now)
        self.flatten_missed_check(now)
        self.write_state(now)

    def serve(self) -> None:
        signal.signal(signal.SIGTERM, self._on_term)
        signal.signal(signal.SIGINT, self._on_term)
        log.info("OSA trader manager (%s) started, pid %d", self.mode, os.getpid())
        try:
            while not (self.stop_requested and not self.child):
                self.tick(self.clock())
                time.sleep(1.0)
        finally:
            if self.child and self.child.get('worker') is None:
                log.warning("stopping: %s pid %s still running, letting it finish (its own lock protects it)",
                            self.child['kind'], self.child['proc'].pid)
            if self.worker is not None:     # its input closes: it ends after the pass it may be in
                log.info("fast worker pid %s: input closed (the manager is stopping)", self.worker.pid)
                self.worker.close()
                self.worker = None
            if self.stop_requested:         # the supervisor exits instead of restarting it
                with open(self.files.stopped, 'w') as handle:
                    handle.write(f"{time.time():.0f}\n")
            self.write_state(self.clock(), stopped=True)
            log.info("OSA trader manager (%s) stopped", self.mode)

    def _on_term(self, *_):
        self.stop_requested = True

    def write_state(self, now: float, stopped: bool = False) -> None:
        c = self.child
        nxt = self.schedule.next_cycle(now)
        state = {'mode': self.mode, 'api': self.api, 'pid': os.getpid(), 'started': self.started, 'now': now, 'paused': self.paused,
                 'draining': self.draining, 'stopped': stopped,
                 'child': ({'kind': c['kind'], 'reason': c['reason'], 'start': c['start'], 'pid': c['proc'].pid}
                           if c else None),
                 'next_cycle': nxt, 'last': self.last_result,
                 'last_start': self.last, 'gate': self.gate,
                 'fast_worker': ({'pid': self.worker.pid, 'day': str(self.worker.day), 'passes': self.worker.sent}
                                 if self.worker is not None else None)}
        try:
            sipm.write_json(self.files.state, state)
        except OSError:
            pass


def hm(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts).strftime('%H:%M:%S')


def last_line(path: str, pos: int) -> str:
    """What a child printed besides its log lines (its summary lines, joined)."""
    try:
        with open(path, encoding='utf-8', errors='replace') as handle:
            handle.seek(pos)
            lines = [line.strip() for line in handle.read().splitlines() if line.strip()]
    except OSError:
        return ''
    keep = [line for line in lines if not line[:4].isdigit()]      # skip timestamped log lines
    return ' | '.join(keep)[:400] if keep else (lines or [''])[-1][:400]


class TraderSupervisor(sipm.Supervisor):
    """The SIP manager's supervisor, running a trader manager instead."""

    def __init__(self, files, config_path, mode, foreground=False, api='webull'):
        super().__init__(files, config_path, foreground)
        self.mode, self.api = mode, api
        self.unit = unit_name(mode, api)
        self.name = f'trader manager ({self.unit})'

    def hang_sec(self):
        try:
            return load_config(self.config_path)['hang_sec']
        except (OSError, ValueError):
            return DEFAULT_CONFIG['hang_sec']

    def spawn(self):
        pid = os.fork()
        if pid:
            return pid
        code = 1
        try:
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(sig, signal.SIG_DFL)
            self.lock_handle.close()
            sipm.set_child_registry(sipm.children_registry(self.files))
            root = logging.getLogger()
            for handler in list(root.handlers):
                root.removeHandler(handler)
            setup_logging(sipm.log_dir_from_env(), self.unit, self.foreground)
            mgr = TraderManager(self.files, self.mode, self.config_path, api=self.api)
            if mgr.acquire():
                mgr.serve()
                code = 0
            else:
                log.error("another trader manager (%s) holds %s", self.mode, self.files.lock)
        except BaseException:
            log.exception("the trader manager failed")
        finally:
            logging.shutdown()
            os._exit(code)


def setup_logging(log_dir, mode, foreground):
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter('%(asctime)s %(levelname)-7s %(message)s', '%Y-%m-%d %H:%M:%S')
    os.makedirs(log_dir, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(os.path.join(log_dir, f'osa_sip_trader_manager_{mode}.log'),
                                                   maxBytes=5 * 1024 * 1024, backupCount=5)
    handler.setFormatter(fmt)
    root.addHandler(handler)
    if foreground:
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)


def describe_status(state: dict, pid, sup, now=None) -> str:
    now = now or time.time()
    if not pid:
        lines = [f"Trader manager ({state.get('mode', '?')}): NOT RUNNING"]
    else:
        flags = (' PAUSED' if state.get('paused') else '') + (' DRAINING' if state.get('draining') else '')
        lines = [f"Trader manager ({state.get('mode')}): running, pid {pid}, since "
                 f"{datetime.datetime.fromtimestamp(state.get('started', now)):%m/%d %H:%M}{flags}"]
    c = state.get('child')
    if c and pid:
        lines.append(f"Now:     {c['kind']} ({c['reason']}), pid {c['pid']}, up {now - c['start']:.0f}s")
    elif pid:
        lines.append("Now:     waiting")
    gate = state.get('gate') or {}
    if pid and not gate.get('ok', True):
        lines.append(f"Gate:    NOT TRADING ON THIS NODE: {gate.get('reason')} "
                     f"(asked {hm(gate['checked']) if gate.get('checked') else '?'})")
    if state.get('next_cycle') and pid:
        lines.append(f"Next:    cycle at {hm(state['next_cycle'])}")
    last = state.get('last')
    if last:
        lines.append(f"Last:    {last['kind']} {hm(last['start'])} {last['result']} in {last['duration']}s: "
                     f"{last.get('summary', '')}")
    lines.append(f"Supervisor: pid {sup}" if sup else "Supervisor: not running")
    return '\n'.join(lines)


def build_parser():
    p = argparse.ArgumentParser(prog='osa_sip_trader_manager', description='OSA SIP trader process manager')
    p.add_argument('--mode', choices=MODES, required=True, help='the account it trades (one manager per mode)')
    p.add_argument('--api', default='webull', choices=API_NAMES,
                   help='the broker it trades through (default webull); one manager per broker and mode, all in parallel')
    p.add_argument('--dir', default=None, help='state folder (default $OSAvar/osa_sip_trader_manager/<mode>, '
                                               'or <api>_<mode> for a broker other than webull)')
    p.add_argument('--config', default=None, help='config JSON (default <dir>/config.json)')
    p.add_argument('--core', default=None, help='SIP core it trades for (default: $OSA_CORE, else the production '
                                                'core); a dev core keeps its state in cores/<name>/var')
    sub = p.add_subparsers(dest='command')
    s = sub.add_parser('start', help='start the manager (and its supervisor) in the background')
    s.add_argument('--foreground', action='store_true')
    sub.add_parser('ensure', help='cron process check: start it if it is not running, restart it if hung')
    s = sub.add_parser('stop', help='stop the manager; a running trader command finishes first')
    s.add_argument('--wait', type=float, default=300, help='seconds to wait for it (default 300)')
    s = sub.add_parser('status', help='what the manager is doing')
    s.add_argument('--json', action='store_true')
    s = sub.add_parser('run', help='run a trader command now (when the current one is done)')
    s.add_argument('kind', choices=sorted(PRIORITY))
    for name, text in (('pause', 'start nothing until resume'), ('resume', 'undo pause / drain'),
                       ('drain', 'start nothing until resume or stop (osa_update.sh)'),
                       ('reload', 're-read the config file')):
        sub.add_parser(name, help=text)
    sub.add_parser('config', help='print the configuration in effect')
    s = sub.add_parser('history', help='the last trader commands it ran')
    s.add_argument('-n', type=int, default=20)
    return p


def main(argv=None):
    from . import ai_keys
    ai_keys.take()          # 12/11 D3: no AI key in this manager's environment; only its agent jobs get one
    if 'TZ' not in os.environ:
        os.environ['TZ'] = 'America/New_York'
    if hasattr(time, 'tzset'):
        time.tzset()
    args = build_parser().parse_args(argv)
    try:
        registry.activate(args.core)    # a dev core: its root for the manager and every trader command
    except registry.CoreError as error:
        print(f"ERROR - {error}")
        return 64
    unit = unit_name(args.mode, args.api)
    files = sipm.Files(args.dir or default_root(unit))
    config_path = args.config or files.config
    cmd = args.command or 'status'
    pid = sipm.manager_pid(files)
    try:
        config = load_config(config_path)
    except (OSError, ValueError) as error:
        print(f"ERROR - bad config {config_path}: {error}")
        return 1

    if cmd in ('start', 'ensure'):
        try:
            from .broker import apis
            built = apis.implemented(args.api)
        except ImportError:
            built = args.api == 'webull'
        if not built:
            print(f"ERROR - the {args.api} API is a framework only (not built yet): no trader manager for it")
            return 1
        sup = sipm.supervisor_pid(files)
        age = sipm.heartbeat_age(files)
        hang, grace = config['hang_sec'], config['supervisor_grace_sec']
        stale = age is not None and age > hang
        hung_alert = ''
        if cmd == 'ensure' and ((sup and stale and age > hang + grace) or (not sup and pid and stale)):
            setup_logging(sipm.log_dir_from_env(), unit, False)
            log.error("process check: no heartbeat for %.0fs (supervisor %s, manager %s); restarting",
                      age, sup or '-', pid or '-')
            print(f"The trader manager ({unit}) is hung (no heartbeat for {age:.0f}s) - restarting it")
            if sup:
                try:
                    os.kill(sup, signal.SIGKILL)
                except OSError:
                    pass
            if pid and not sipm.kill_hung(pid, files):
                print(f"ERROR - could not stop the hung trader manager (pid {pid})")
                return 1
            hung_alert = sipm.restart_hung_cleanup(files, f'trader manager ({unit})', age)
            logging.getLogger().handlers.clear()
            sup = pid = None
        if sup:
            if cmd == 'start':
                print(f"The trader manager ({unit}) is already running (supervisor {sup}, manager {pid or '-'})")
            return 0
        foreground = cmd == 'start' and args.foreground
        if not foreground and not sipm.daemonize():
            for _ in range(50):
                time.sleep(0.1)
                pid = sipm.manager_pid(files)
                if pid and sipm.supervisor_pid(files):
                    break
            sipm.ensure_alert(files, hung_alert)
            if cmd == 'start':
                print(f"Started the trader manager ({unit}), pid {pid}, supervisor {sipm.supervisor_pid(files)}"
                      if pid else f"ERROR - the trader manager ({unit}) did not start (see its log)")
            return 0 if pid else 1
        setup_logging(sipm.log_dir_from_env(), unit, foreground)
        supervisor = TraderSupervisor(files, config_path, args.mode, foreground, api=args.api)
        if not supervisor.acquire():
            log.error("another trader supervisor (%s) is running", unit)
            return 1
        supervisor.serve()
        return 0

    if cmd == 'stop':
        sup = sipm.supervisor_pid(files)
        if not pid and not sup:
            print(f"The trader manager ({unit}) is not running")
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
            print(f"ERROR - the trader manager ({unit}) did not stop")
            return 1
        # the fast worker's input closed when the manager stopped: it ends after the pass it may be in (the drain
        # contract), so it gets FAST_WORKER_DRAIN_SEC before it is stopped as a left-over child
        line = sipm.stopped_children_line(files, f'trader manager ({unit})', drain=(FAST_WORKER_TAG,),
                                          drain_wait=FAST_WORKER_DRAIN_SEC)
        if line:
            print(line)
        print(f"Stopped the trader manager ({unit})")
        return 0

    if cmd == 'status':
        state = sipm.read_json(files.state, {}) or {}
        state.setdefault('mode', args.mode)
        sup = sipm.supervisor_pid(files)
        if args.json:
            print(json.dumps({**state, 'manager_running': bool(pid), 'supervisor_pid': sup}, indent=1, sort_keys=True))
        else:
            print(describe_status(state, pid, sup))
            age = sipm.heartbeat_age(files)
            if pid and age is not None and age > config['hang_sec']:
                print(f"WARNING: no heartbeat for {age:.0f}s - the manager looks hung")
        return 0 if pid or sup else 3

    if cmd in ('run', 'pause', 'resume', 'drain', 'reload'):
        if not pid and not sipm.supervisor_pid(files):
            print(f"ERROR - the trader manager ({unit}) is not running")
            return 1
        sipm.send(files, cmd, **({'kind': args.kind} if cmd == 'run' else {}))
        print(f"Sent '{cmd}' to the trader manager ({unit})")
        return 0

    if cmd == 'config':
        print(json.dumps(config, indent=1))
        return 0

    if cmd == 'history':
        for h in sipm.read_history(files.history, args.n):
            print(f"{datetime.datetime.fromtimestamp(h['start']):%m/%d %H:%M:%S} {h['duration']:>6.1f}s "
                  f"{h['kind']:<8} {h['result']:<8} {h.get('summary', '')}")
        return 0
    return 64


if __name__ == '__main__':
    sys.exit(main())
