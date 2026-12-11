# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP process manager: the one background process that starts the SIP (stocks in play) runs.

Cron starts a run at fixed times and cannot see what a run is doing, so a slow run (yesterday's
5:00 run took 36 min) holds the analyzer's run lock and the run that matters most - the first
regular-session run at the 9:30 open - exits 3 and does nothing. The manager instead:

  - launches every SIP run itself (automate/run_osa_sip_model.sh), one at a time, never overlapping;
  - follows each run's stage and progress (osa_sip/progress.py) and predicts when it will finish
    from the history of earlier runs;
  - starts a run at EXACTLY each anchor time (9:30:00 open, 16:00:00 close, 20:00 after-hours close).
    At the open and the close it stops a run that is still going ~30 s before, so nothing holds the
    lock when the anchor run starts;
  - lands a "pre-anchor" run that finishes just before 9:30 (and 16:00), so the last pre-market (and
    last regular-session) picks are as fresh as possible;
  - fills the rest of the day on a cadence (every 30 / 15 / 5 min by time of day), choosing for each
    run the richest PROFILE (full, fast, slim: how many stocks are analyzed and get 5 minute bars)
    whose predicted run time still fits before the next deadline.

Standard library only (no pandas), Python 3.6 or newer, no root: it runs with the system python3 of
RHEL 8, 9 and 10. Start it at boot from cron (@reboot) - see automate/osa_sip_manager.sh.

Files, under $OSA_SIP_MANAGER_DIR (default $OSAvar/osa_sip_manager, i.e. ~/osa_data/var/...):
  manager.lock     held (flock) by the running manager; holds its pid
  state.json       what the manager and the current run are doing (read by `status`)
  history.jsonl    one line per finished run: start, end, profile, kind, exit code, stage times
  control/         commands for the running manager (`run`, `pause`, `stop` ...), one file each
  config.json      optional overrides of DEFAULT_CONFIG (print the defaults with `config`)
  progress.json    the current run's stage, written by the run itself
"""

import argparse
import copy
import datetime
import functools
import errno
import json
import logging
import logging.handlers
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import ai_keys
from . import hot_reload
from . import market_calendar
from .cores import registry

try:
    import fcntl
except ImportError:   # not Unix: no locks (the manager is meant for Linux)
    fcntl = None

log = logging.getLogger('osa_sip.manager')

DEFAULT_CONFIG = {
    # Weekdays the manager runs SIP (0 = Monday) and dates to skip (market holidays, 'YYYY-MM-DD')
    'days': [0, 1, 2, 3, 4],
    'holidays': [],
    'early_closes': {},             # market_calendar.py: merged over the built-in NYSE half days (13:00 closes)
    # Cadence windows [from, to, every N minutes], US Eastern. Slots are from, from + N, ... < to.
    # Every 30 min from 4:00, every 15 from 7:00, every 5 in the first hour after the open and the
    # last hour into the close (back to back, since a run takes longer than 5 min), every 15 midday,
    # every 5 for the first half hour after the close, then every 30 to the 20:00 after-hours close.
    'windows': [
        ['04:00', '07:00', 30],
        ['07:00', '09:30', 15],
        ['09:30', '10:30', 5],
        ['10:30', '15:00', 15],
        ['15:00', '16:00', 5],
        ['16:00', '16:30', 5],
        ['16:30', '20:00', 30],
    ],
    # Anchors: a run STARTS at `at` (or as soon as possible after, for up to late_minutes).
    #   finish_before - every earlier run must be done `finish_margin_sec` before `at`, and a
    #                   pre-anchor run is timed to finish right then (the freshest picks before it)
    #   preempt       - a run still going preempt_lead_sec before `at` is stopped, so the run lock is
    #                   free and the anchor run starts on time
    #   publish_within_min - the anchor run uses the richest profile predicted to finish within this
    #                   many minutes (null: the richest profile)
    'anchors': [
        {'name': 'open', 'at': '09:30', 'finish_before': True, 'preempt': True, 'publish_within_min': 6},
        {'name': 'close', 'at': '16:00', 'finish_before': True, 'preempt': True, 'publish_within_min': None},
        {'name': 'after-hours close', 'at': '20:00', 'finish_before': False, 'preempt': False,
         'publish_within_min': None},
    ],
    # Run profiles, richest first: extra analyzer options for each (after run_osa_sip_model.sh's
    # defaults). fast/slim analyze fewer pre-screened stocks and fetch 5 minute bars for fewer names.
    'profiles': {
        'full': [],
        'fast': ['--candidates', '30', '--daytrade-candidates', '15', '--daytrade-mover-bars', '5'],
        'slim': ['--candidates', '15', '--daytrade-candidates', '10', '--daytrade-mover-bars', '3',
                 '--daytrade-gainers', '5'],
    },
    'profile_order': ['full', 'fast', 'slim'],
    # Run time (minutes) assumed for a profile until the history has enough runs of it
    'default_minutes': {'full': 8.0, 'fast': 5.0, 'slim': 3.0},
    'estimate_runs': 8,           # recent successful runs a profile's run-time estimate looks at
    'estimate_percentile': 80,    # ... and the percentile of them it uses (one slow outlier is ignored)
    'estimate_min_samples': 3,
    # seconds a run takes for each analyzed gainer more than its history run had (the gainer cut changed: 20 -> 40
    # on 11/06); the history runs are scaled to today's cut. 1.24 s = the 11/05-11/06 runs' cost of a name
    'estimate_sec_per_gainer': 1.24,
    'finish_margin_sec': 30,      # a run must be done this long before a finish_before anchor
    'preempt_lead_sec': 30,       # stop a still-running run this long before a preempt anchor
    'late_minutes': 15,           # an anchor run still starts up to this late (after a blocked start)
    'min_gap_sec': 10,            # pause between two runs
    'max_run_minutes': 45,        # a run going longer than this is stopped
    'stop_grace_sec': 10,         # SIGINT, then SIGTERM after this long, then SIGKILL after 5 s more
    'fail_retry_sec': 120,        # wait after a failed or stopped run before retrying its slot
    'busy_retry_sec': 30,         # wait after a run found the lock busy (exit 3)
    'stop_external': True,        # at a preempt anchor, also stop a SIP run the manager did not start
    'tick_sec': 2,
    # `ensure` (the cron process check) restarts a manager whose heartbeat is older than this - a
    # hung manager. The longest normal pause in its loop is stopping a run (~20 s).
    'hang_sec': 120,
    # ... and when the built-in supervisor (which restarts a crashed or hung manager within seconds)
    # has not fixed a hang within this many more seconds, `ensure` kills both and starts them again
    'supervisor_grace_sec': 90,
    # A dev core's manager (cores/registry.py) gives way to the production core: it starts no run while
    # production's run lock is held, nor from this many minutes before to this many after each production
    # anchor that has finish_before (9:30, 16:00), so production's anchor runs keep the data sources
    'core_yield_before_min': 10,
    'core_yield_after_min': 5,
    # The command of one run (the token comes from FINVIZ_AUTH through the environment, never argv)
    'run_script': '{repo}/automate/run_osa_sip_model.sh',
    'extra_args': [],
    # The DRCM node gate, asked before each run (cron asks it only when `ensure` starts the manager): a
    # refusal starts nothing. auto = <repo>/automate/drtrade_node_gate.sh when it exists ('' = never asked)
    'gate': 'auto',
    'gate_check_sec': 60,         # how long one answer is used; refreshed while idle, so a run never waits
    'gate_timeout_sec': 25,       # a gate that does not answer in time refuses (its ssh gives up at 20 s)
    # The overnight list (osa_sip/night_list.py, automate/osa_sip_night_list.sh): a short pass every every_min
    # minutes 20:00-04:00 ET on Sunday to Thursday evenings (not before a holiday morning) and on each news wake
    # (news/hot/trader_wake), never during a SIP run; the production core only.
    'night_list_enabled': True,
    'night_list_every_min': 30,
    'night_list_timeout_sec': 300,
    # The 5 minute gainer pickup (osa_sip/fast_gainers.py, automate/osa_sip_fast_gainers.sh; the 11/02-11/06 funnel
    # audit: 26 of 95 clear winners were analyzed only after their high). A light pass (the Alpaca SIP gainers scan
    # only, no Finviz request) every fast_gainers_every_min minutes inside the cadence windows, never during a SIP run;
    # a pass that finds a new top gainer (not analyzed by the last run) writes fast_gainers/wake.json and the planner
    # starts a full run now (kind 'gainer-wake') unless a cadence slot is due within fast_gainers_quiet_min minutes.
    # The production core only. fast_gainers_args go to the pass (e.g. ["--min-move", "0.15", "--top", "20"]).
    'fast_gainers_enabled': True,
    'fast_gainers_every_min': 5,
    'fast_gainers_timeout_sec': 120,
    'fast_gainers_quiet_min': 4,
    # Load bound: at most this many gainer-wake runs in any 60 minutes, and at least this many minutes between two
    # wake run starts. A wake held by either (or by the slot / anchor rules) is logged with its names and moves
    # (manager log + fast_gainers/held.jsonl) for the evening review.
    'fast_gainers_max_wakes_per_hour': 4,
    'fast_gainers_min_wake_gap_min': 8,
    'fast_gainers_args': [],
    # The daily jobs (11/24, the crontab lines moved into the manager): each once a market day from "at" for an
    # hour, detached, with a time limit; the production core only (DailyJobs). A job with "every_min" (12/02, the
    # screener AI tick) runs every that many minutes instead, and "all_days": true runs it on every day.
    'daily_jobs': [
        # the SIP class cone's nightly refit (osa_prod's sip_spike_fit; automate/osa_class_cone.sh sip-fit: DEV's
        # python/osa_forecast_classes/spike_fit.py reads the main root, writes $OSA_DEV_DATA/var/osa_forecast)
        {'name': 'sip_spike_fit', 'at': '20:20', 'script': '{repo}/automate/osa_class_cone.sh', 'args': ['sip-fit'],
         'timeout_sec': 1800},
        {'name': 'core_scoreboard', 'at': '20:35', 'script': '{repo}/automate/osa_core_scoreboard.sh', 'args': [],
         'timeout_sec': 1800},
        {'name': 'bounce_list', 'at': '20:45', 'script': '{repo}/automate/osa_bounce_list.sh', 'args': ['refresh'],
         'timeout_sec': 1800},
        {'name': 'bounce_picks', 'at': '09:05', 'script': '{repo}/automate/osa_bounce_list.sh', 'args': ['picks'],
         'timeout_sec': 600},
        # the screener AI (python/osa_screener/osa_screener.py): the tick does nothing unless it is due
        {'name': 'screener_ai', 'every_min': 5, 'all_days': True, 'script': '{repo}/automate/osa_screener.sh',
         'args': ['ai-tick'], 'timeout_sec': 1200},
    ],
}

EXIT_OK, EXIT_PARTIAL, EXIT_BUSY = 0, 2, 3
# exit 5: the run scored no stock and published nothing (cli.EXIT_NO_SCORE): the slot is done (no 2 minute retries),
# but it is not an ok run: not in the estimates, and three in a row send one alert (PROD sip_manager.cpp finish)
EXIT_NO_SCORE = 5
NO_SCORE_ALERT_AFTER = 3
KILL_AFTER_TERM_SEC = 30      # a side job that ignores SIGTERM this long past its limit gets SIGKILL (PROD b2f4bad)


def default_alert(reason: str, repo: str | None = None) -> None:
    """One alert (mail + short text + phone push): OSA_ALERT_MAIL_CMD / OSA_ALERT_PUSH_CMD, else the repo's
    automate/osa_alert_mail.sh / osa_alert_push.sh when they exist. OSA_SIP_MANAGER_ALERTS=off: the log line only.
    Fire and forget (own session, never waited for, never raises)."""
    log.error("ALERT: %s", reason)
    if os.environ.get('OSA_SIP_MANAGER_ALERTS', 'on') == 'off':
        return
    repo = repo or os.environ.get('OSA_PUBLIC_REPO') or str(Path(__file__).resolve().parents[3])
    mail = os.environ.get('OSA_ALERT_MAIL_CMD') or os.path.join(repo, 'automate', 'osa_alert_mail.sh')
    push = os.environ.get('OSA_ALERT_PUSH_CMD') or os.path.join(repo, 'automate', 'osa_alert_push.sh')
    subject = "OSA SIP manager trouble"
    for argv, text in (([mail, subject], reason), ([mail, '--sms'], f"{subject}: {reason[:90]}"),
                       ([push], f"{subject}: {reason[:90]}")):
        if not os.path.exists(argv[0]):
            continue
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    text=True, start_new_session=True)
            proc.stdin.write(text)
            proc.stdin.close()
        except Exception as error:          # noqa: BLE001
            log.warning("alert %s failed: %s", argv[0], error)


def job_over_limit(name: str, proc, started: float, limit: float, now: float) -> None:
    """SIGTERM a side job past its limit, SIGKILL it once it has ignored the TERM for KILL_AFTER_TERM_SEC (a job that
    ignored SIGTERM blocked itself for good; PROD NightListJob / FastGainersJob::busy)."""
    if now - started > limit + KILL_AFTER_TERM_SEC:
        log.error("%s pid %d ignored SIGTERM for %d s: killing it", name, proc.pid, KILL_AFTER_TERM_SEC)
        sig = signal.SIGKILL
    elif now - started > limit:
        log.error("%s pid %d passed its %ds limit: stopping it", name, proc.pid, limit)
        sig = signal.SIGTERM
    else:
        return
    try:
        os.killpg(proc.pid, sig)
    except OSError:
        pass
# The analyzer's gainer cut (config.Settings.daytrade_gainers, 40 since 11/06; tests/test_fast_gainers.py keeps them
# equal) and the cut of the history runs that do not record theirs (every run before 11/06 ran at 20)
DEFAULT_GAINER_CUT = 40
LEGACY_GAINER_CUT = 20


def _arg_int(args, name):
    """The int value of the last `name VALUE` in args (None when absent or not an int)."""
    out = None
    for i, a in enumerate(list(args)[:-1]):
        if a == name:
            try:
                out = int(args[i + 1])
            except (TypeError, ValueError):
                pass
    return out


def gainer_cut(config, profile, legacy=False):
    """The --daytrade-gainers a run of `profile` gets: extra_args after the profile's own options win (they come
    later on the command line), else the profile's, else the analyzer default (LEGACY_GAINER_CUT for old records)."""
    extra = _arg_int(config.get('extra_args') or [], '--daytrade-gainers')
    if extra is not None:
        return extra
    own = _arg_int((config.get('profiles') or {}).get(profile) or [], '--daytrade-gainers')
    if own is not None:
        return own
    return LEGACY_GAINER_CUT if legacy else DEFAULT_GAINER_CUT
WAKE_HELD = 'gainer wake held: '
STAGES = ['start', 'universe', 'gainers', 'analyze', 'bars', 'timing', 'charts', 'reports', 'upload']


# ------------------------------------------------------------------------------------------------
# Time helpers (local time = US Eastern: the wrapper exports TZ=America/New_York)
# ------------------------------------------------------------------------------------------------
def at_time(day, hhmm):
    """Unix time of HH:MM local on day."""
    return _at_time(day, hhmm, time.tzname)


@functools.lru_cache(maxsize=8192)
def _at_time(day, hhmm, _zone):         # a day's simulation asks the same few times ~600,000 times
    h, m = (int(x) for x in hhmm.split(':'))
    return time.mktime(datetime.datetime.combine(day, datetime.time(h, m)).timetuple())


def local_day(ts):
    return datetime.datetime.fromtimestamp(ts).date()


def hms(ts):
    return datetime.datetime.fromtimestamp(ts).strftime('%H:%M:%S') if ts else '-'


def minutes(sec):
    return f"{sec / 60:.1f} min"


def load_config(path=None):
    config = copy.deepcopy(DEFAULT_CONFIG)
    if path and os.path.exists(path):
        with open(path, encoding='utf-8') as handle:
            user = json.load(handle)
        # keys starting with "_" are comments (see automate/osa_sip_manager.config.example.json)
        user = {k: v for k, v in user.items() if not k.startswith('_')}
        unknown = sorted(set(user) - set(DEFAULT_CONFIG))
        if unknown:
            raise ValueError(f"unknown setting(s) in {path}: {', '.join(unknown)}")
        for k, v in user.items():
            if isinstance(v, dict) and k not in ('profiles',):
                config[k] = dict(config[k], **{a: b for a, b in v.items() if not a.startswith('_')})
            else:
                config[k] = v
    for name in config['profile_order']:
        if name not in config['profiles']:
            raise ValueError(f"profile_order names an unknown profile: {name}")
    return config


# ------------------------------------------------------------------------------------------------
# Run-time estimates
# ------------------------------------------------------------------------------------------------
def band(ts):
    """The market session of a start time: pre (<9:30), regular (9:30-16:00) or post."""
    d = datetime.datetime.fromtimestamp(ts)
    m = d.hour * 60 + d.minute
    return 'pre' if m < 570 else 'regular' if m < 960 else 'post'


def percentile(values, pct):
    values = sorted(values)
    if not values:
        return None
    k = (len(values) - 1) * pct / 100.0
    lo = int(k)
    hi = min(lo + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


class Estimator:
    """Predicted run time (seconds) of each profile, from the history of finished runs."""

    def __init__(self, config, history=()):
        self.config = config
        self.history = [h for h in history if h.get('duration') and h.get('use_for_estimate')]
        self._memo = {}                 # (profile, band) -> the measured time: a day's simulation asks it ~30,000 times

    def add(self, record):
        if record.get('duration') and record.get('use_for_estimate'):
            self.history.append(record)
            self.history = self.history[-500:]
            self._memo.clear()

    def _duration(self, h, cut):
        """A run's duration as if it had run at today's gainer cut: + estimate_sec_per_gainer for each name more
        (the 11/05-11/06 runs: 1.24 s an analyzed name), so the first runs after a cut change are not timed short
        (a pre-open run stopped at 9:29:30)."""
        was = h.get('gainer_cut')
        if was is None:
            was = gainer_cut({'profiles': self.config.get('profiles')}, h.get('profile'), legacy=True)
        return max(1.0, h['duration'] + (cut - int(was)) * float(self.config.get('estimate_sec_per_gainer', 1.24)))

    def _samples(self, profile, when=None):
        runs = [h for h in self.history if h.get('profile') == profile]
        n = self.config['estimate_runs']
        cut = gainer_cut(self.config, profile)
        if when is not None:
            same = [h for h in runs if band(h['start']) == band(when)]
            if len(same) >= self.config['estimate_min_samples']:
                return [self._duration(h, cut) for h in same[-n:]]
        return [self._duration(h, cut) for h in runs[-n:]]

    def _measured(self, profile, when=None):
        key = (profile, None if when is None else band(when), len(self.history), gainer_cut(self.config, profile))
        if key not in self._memo:
            self._memo[key] = self._measured_now(profile, when)
        return self._memo[key]

    def _measured_now(self, profile, when=None):
        samples = self._samples(profile, when)
        if len(samples) < self.config['estimate_min_samples']:
            return None
        return percentile(samples, self.config['estimate_percentile'])

    def seconds(self, profile, when=None):
        measured = self._measured(profile, when)
        if measured is not None:
            return measured
        default = self.config['default_minutes']
        # Not enough runs of this profile yet: scale a profile that has them by the default ratio
        for other in self.config['profile_order']:
            m = self._measured(other, when) if other != profile else None
            if m is not None and default.get(other):
                return m * default.get(profile, default[other]) / default[other]
        return 60.0 * default.get(profile, max(default.values()))

    def all(self, when=None):
        return {p: self.seconds(p, when) for p in self.config['profile_order']}

    def tail(self, stage, profile):
        """Median seconds from the start of `stage` to the end of the run, from the history."""
        tails = sorted(h['duration'] - h['stages'][stage] for h in self.history
                       if h.get('profile') == profile and stage in (h.get('stages') or {}))
        return tails[len(tails) // 2] if tails else None


# ------------------------------------------------------------------------------------------------
# The planner: what to do at time `now`. Pure (no I/O), so `plan` and the tests can simulate a day.
# ------------------------------------------------------------------------------------------------
class View:
    """What the planner needs to know about the manager's state."""

    def __init__(self, **kw):
        self.running = None          # {'start', 'profile', 'kind', 'external'} of the current run
        self.last_ok_start = 0.0     # start time of the last run that finished OK (exit 0 or 2)
        self.last_end = 0.0          # end time of the last run, any outcome
        self.last_result = None      # 'ok', 'failed', 'busy', 'stopped'
        self.paused = False
        self.draining = False
        self.request = None          # a `run` command: {'profile': name or 'auto'}
        self.marks = {}              # pre-anchor key -> start time of the pre-anchor run attempt
        self.gainer_wake = 0.0       # time of the newest fast gainers wake (fast_gainers/wake.json), 0 = none
        self.wake_starts = []        # start times of the gainer-wake runs (the last 24 h)
        self.__dict__.update(kw)


class Decision:
    def __init__(self, action, reason, profile=None, kind=None, mark=None):
        self.action = action         # 'start', 'stop', 'wait', 'idle'
        self.reason = reason
        self.profile = profile
        self.kind = kind
        self.mark = mark             # pre-anchor key, set on a pre-anchor start

    def __repr__(self):
        return f"Decision({self.action}, {self.profile}, {self.kind}, {self.reason})"


class Planner:
    def __init__(self, config, estimator):
        self.config = config
        self.est = estimator

    # -- calendar ---------------------------------------------------------------------------------
    def active_day(self, day):
        return day.weekday() in self.config['days'] and day.isoformat() not in self.config['holidays']

    def at(self, day, hhmm):
        """A window / anchor time on day: moved on an early close day (market_calendar.shift_minute)."""
        key = (id(self.config.get('early_closes')), day)
        cache = self.__dict__.setdefault('_close_cache', {})
        close = cache.get(key)
        if close is None:
            if len(cache) > 64:
                cache.clear()
            close = cache[key] = market_calendar.close_minute(day, market_calendar.merge(
                self.config.get('early_closes')))
        return at_time(day, hhmm if close == market_calendar.REGULAR_CLOSE else market_calendar.shift_hhmm(hhmm, close))

    def anchors(self, day):
        """[(time, anchor)] of the day, in time order."""
        return sorted(((self.at(day, a['at']), a) for a in self.config['anchors']), key=lambda x: x[0])

    def latest_slot(self, now):
        """The most recent cadence slot at or before now (None outside every window)."""
        day = local_day(now)
        for start, end, every in self.config['windows']:
            s, e = self.at(day, start), self.at(day, end)
            if s <= now < e:
                return s + int((now - s) // (every * 60)) * every * 60
        return None

    def next_slot(self, now):
        """The first cadence slot after now today (None: no more slots today)."""
        day = local_day(now)
        best = None
        for start, end, every in self.config['windows']:
            s, e = self.at(day, start), self.at(day, end)
            if now >= e:
                continue
            t = s if now < s else s + (int((now - s) // (every * 60)) + 1) * every * 60
            if t < e and (best is None or t < best):
                best = t
        return best

    def deadline(self, now):
        """(D, anchor) - the next finish_before anchor today, D = its time minus the margin."""
        for t, a in self.anchors(local_day(now)):
            if a.get('finish_before') and t > now:
                return t - self.config['finish_margin_sec'], t, a
        return None, None, None

    # -- profiles ---------------------------------------------------------------------------------
    def fitting(self, now, limit):
        """The richest profile predicted to finish by `limit` (None: nothing fits)."""
        for p in self.config['profile_order']:
            if limit is None or now + self.est.seconds(p, now) <= limit:
                return p
        return None

    def anchor_profile(self, now, anchor):
        within = anchor.get('publish_within_min')
        if within:
            for p in self.config['profile_order']:
                if self.est.seconds(p, now) <= within * 60:
                    return p
            return self.config['profile_order'][-1]
        return self.config['profile_order'][0]

    # -- the decision -----------------------------------------------------------------------------
    def decide(self, now, v):
        cfg = self.config
        day = local_day(now)
        active = self.active_day(day)
        r = v.running
        if r:
            if active:
                for t, a in self.anchors(day):
                    lead = t - cfg['preempt_lead_sec']
                    if a.get('preempt') and lead <= now < t and r['start'] < lead \
                            and (not r.get('external') or cfg['stop_external']):
                        return Decision('stop', f"the {a['name']} run must start at {a['at']}")
            if not r.get('external') and now - r['start'] > cfg['max_run_minutes'] * 60:
                return Decision('stop', f"ran longer than {cfg['max_run_minutes']} min")
            return Decision('wait', 'a run is in progress')
        if v.draining:
            return Decision('idle', 'draining: no new runs (code update)')
        if v.paused:
            return Decision('idle', 'paused')

        # 1. An anchor run that is due: it starts at its time (or as soon as possible after). It does
        # not wait out the pauses below - the run in its way was just stopped to make room for it.
        if active:
            for t, a in self.anchors(day):
                if t <= now < t + cfg['late_minutes'] * 60 and v.last_ok_start < t and \
                        not (v.last_result in ('failed', 'busy') and v.last_end >= t and
                             now < v.last_end + cfg['busy_retry_sec']):
                    return Decision('start', f"{a['name']} run at {a['at']}", self.anchor_profile(now, a),
                                    a['name'])

        # 2. A run asked for by hand (`run`); an 'auto' one takes the richest profile that fits
        if v.request:
            for t, a in self.anchors(day) if active else ():
                if a.get('preempt') and t - cfg['preempt_lead_sec'] <= now < t:
                    return Decision('wait', f"the requested run waits for the {a['name']} run at {a['at']}")
            p = v.request.get('profile') or 'auto'
            if p == 'auto':
                p = self.fitting(now, self.deadline(now)[0] if active else None) or cfg['profile_order'][-1]
            return Decision('start', 'requested', p, 'manual')

        if now < v.last_end + cfg['min_gap_sec']:
            return Decision('wait', 'pause between runs')
        if v.last_result == 'busy' and now < v.last_end + cfg['busy_retry_sec']:
            return Decision('wait', 'the run lock was busy, retrying shortly')
        if v.last_result in ('failed', 'stopped') and now < v.last_end + cfg['fail_retry_sec']:
            return Decision('wait', 'the last run failed or was stopped, retrying shortly')

        D, _, fa = self.deadline(now) if active else (None, None, None)

        if not active:
            return Decision('idle', 'not a trading day')

        # 3. The pre-anchor run, timed to finish right at D (the freshest picks before the anchor)
        s_pre = None
        if D is not None:
            # minus one tick: the loop sees s_pre up to tick_sec late, and the richest profile must still fit by D
            # then (11/11: s_pre 09:27:52, the tick at 09:27:54, full 98 s no longer fit, the others are longer:
            # no pre-open run). Same in cpp/osa_managers/sip_manager.cpp.
            s_pre = D - self.est.seconds(cfg['profile_order'][0], now) - cfg['tick_sec']
            key = f"{day.isoformat()} {fa['at']}"
            if now >= s_pre and v.last_ok_start < v.marks.get(key, s_pre) and self.in_window(now):
                p = self.fitting(now, D)
                if p:
                    return Decision('start', f"pre-{fa['name']}: done by {hms(D)}", p, f"pre-{fa['name']}",
                                    mark=key)
                return Decision('wait', f"too late for a pre-{fa['name']} run (none fits by {hms(D)}); "
                                        f"next run at {fa['at']}")

        # 4. The cadence: a slot that has passed since the last good run
        slot = self.latest_slot(now)
        if slot is not None and v.last_ok_start < slot:
            limit = s_pre if s_pre is not None and now < s_pre else D
            p = self.fitting(now, limit)
            if p:
                return Decision('start', f"cadence slot {hms(slot)[:5]}", p, 'cadence')
            what = f"the pre-{fa['name']} run at {hms(s_pre)}" if limit == s_pre else f"{fa['at']}"
            return Decision('wait', f"no profile fits before {what}")

        # 5. A fast gainers wake: a new top gainer since the last good run (fast_gainers.py) starts a run now,
        # unless the next cadence slot is close anyway or the wake cap holds it
        if v.gainer_wake and v.gainer_wake > v.last_ok_start and self.in_window(now):
            held = self.wake_held(now, v)
            if held:
                return Decision('wait', f"{WAKE_HELD}{held}")
            limit = s_pre if s_pre is not None and now < s_pre else D
            p = self.fitting(now, limit)
            if p:
                return Decision('start', 'gainer wake: new gainers since the last run', p, 'gainer-wake')
            return Decision('wait', f"{WAKE_HELD}no profile fits before the next anchor")
        return Decision('wait', 'waiting for the next slot')

    def wake_held(self, now, v):
        """Why a pending gainer wake may not start a run now ('' when it may): the next cadence slot is close, the
        hourly cap or the gap since the last wake run."""
        cfg = self.config
        nxt = self.next_slot(now)
        quiet = 60 * float(cfg.get('fast_gainers_quiet_min', 4))
        if nxt is not None and nxt - now <= quiet:
            return f"the {hms(nxt)[:5]} cadence run is due within {cfg.get('fast_gainers_quiet_min', 4)} min"
        starts = [t for t in v.wake_starts if t <= now]
        cap = int(cfg.get('fast_gainers_max_wakes_per_hour', 4))
        recent = [t for t in starts if now - t < 3600]
        if cap >= 0 and len(recent) >= cap:
            return f"cap: {len(recent)} wake runs in the last hour (max {cap}), next at {hms(min(recent) + 3600)[:5]}"
        gap = 60 * float(cfg.get('fast_gainers_min_wake_gap_min', 8))
        if starts and now - max(starts) < gap:
            return f"gap: last wake run at {hms(max(starts))[:5]}, {cfg.get('fast_gainers_min_wake_gap_min', 8)} min apart"
        return ''

    def in_window(self, now):
        return self.latest_slot(now) is not None

    def next_start(self, now, v, horizon=4 * 86400):
        """(time, decision) of the next run start if nothing changes, for the status display."""
        if v.running or v.paused or v.draining:
            return None, None
        candidates = {now}
        day = local_day(now)
        for k in range(5):
            d = day + datetime.timedelta(days=k)
            for start, end, every in self.config['windows']:
                s, e = self.at(d, start), self.at(d, end)
                t = s
                while t < e:
                    candidates.add(t)
                    t += every * 60
            for t, a in self.anchors(d):
                candidates.add(t)
                if a.get('finish_before'):
                    D = t - self.config['finish_margin_sec']
                    candidates.add(D - self.est.seconds(self.config['profile_order'][0], D - 600)
                                   - self.config['tick_sec'])
        for gate in ('min_gap_sec', 'busy_retry_sec', 'fail_retry_sec'):
            candidates.add(v.last_end + self.config[gate])
        for t in sorted(c for c in candidates if now <= c <= now + horizon):
            d = self.decide(t, v)
            if d.action == 'start':
                return t, d
        return None, None


# ------------------------------------------------------------------------------------------------
# Simulation of a day (`plan` command, tests)
# ------------------------------------------------------------------------------------------------
def simulate(config, day, duration, history=(), start='03:55', end='20:45', step=5, events=None):
    """
    Runs the planner over `day` with a fake clock. duration(start_time, profile) -> seconds a run
    takes. Returns [{'start', 'end', 'profile', 'kind', 'outcome', 'reason'}].
    """
    est = Estimator(config, history)
    planner = Planner(config, est)
    v = View()
    runs = []
    now, stop = at_time(day, start), at_time(day, end)
    cur = None
    while now <= stop:
        if cur and now >= cur['end_at']:
            cur['end'] = cur['end_at']
            cur['outcome'] = 'ok'
            v.running = None
            v.last_ok_start, v.last_end, v.last_result = cur['start'], cur['end'], 'ok'
            est.add({'start': cur['start'], 'duration': cur['end'] - cur['start'], 'profile': cur['profile'],
                     'use_for_estimate': True, 'gainer_cut': gainer_cut(config, cur['profile'])})
            cur = None
        d = planner.decide(now, v)
        if d.action == 'stop' and cur:
            cur['end'], cur['outcome'], cur['stop_reason'] = now, 'stopped', d.reason
            v.running = None
            v.last_end, v.last_result = now, 'stopped'
            cur = None
            continue   # the next decision at the same time can already start the anchor run
        if d.action == 'start':
            cur = {'start': now, 'profile': d.profile, 'kind': d.kind, 'reason': d.reason,
                   'end_at': now + duration(now, d.profile)}
            runs.append(cur)
            v.running = {'start': now, 'profile': d.profile, 'kind': d.kind}
            v.request = None
            if d.mark:
                v.marks[d.mark] = now
            if d.kind == 'gainer-wake':
                v.wake_starts.append(now)
        if events:
            for e in events.pop(now, []):
                e(v)
        now += step
    return runs


def format_runs(runs):
    lines = [f"{'start':>8}  {'end':>8}  {'min':>5}  {'profile':<7} {'kind':<20} outcome"]
    for r in runs:
        end = r.get('end')
        mins = f"{(end - r['start']) / 60:5.1f}" if end else '    -'
        out = r.get('outcome', 'running')
        if out == 'stopped':
            out += f" ({r.get('stop_reason')})"
        lines.append(f"{hms(r['start']):>8}  {hms(end):>8}  {mins}  {r['profile']:<7} {r['kind']:<20} {out}")
    return '\n'.join(lines)


# ------------------------------------------------------------------------------------------------
# Files
# ------------------------------------------------------------------------------------------------
class Files:
    def __init__(self, root):
        self.root = root
        self.lock = os.path.join(root, 'manager.lock')
        self.state = os.path.join(root, 'state.json')
        self.history = os.path.join(root, 'history.jsonl')
        self.control = os.path.join(root, 'control')
        self.progress = os.path.join(root, 'progress.json')
        self.heartbeat = os.path.join(root, 'heartbeat')
        self.sup_lock = os.path.join(root, 'supervisor.lock')
        self.stopped = os.path.join(root, 'stopped')

    @property
    def config(self):
        """etc/osa_sip_manager/config.json, else the old <root>/config.json (resolved on each use, so a reload after
        the migration copied it reads the new file)."""
        return state_config(self.root)

    def create(self):
        for d in (self.root, self.control):
            os.makedirs(d, exist_ok=True)
            os.chmod(d, 0o700)


def etc_twin(state_dir):
    """The etc/ folder of a var/ state folder: <root>/var/osa_x[/sub] -> <root>/etc/osa_x[/sub] (install 2026-11-02n:
    the owner's config left var/, which DRCM no longer mirrors); None when the folder isn't var/osa_* (a --dir
    elsewhere, a test's folder: its config stays beside it). Same rule as osa_news/config_paths.py."""
    parts = os.path.normpath(os.path.expanduser(str(state_dir))).split(os.sep)
    for i in range(len(parts) - 2, -1, -1):
        if parts[i] == 'var' and parts[i + 1].startswith('osa_'):
            return os.sep.join(parts[:i] + ['etc'] + parts[i + 1:]) or os.sep
    return None


def pick_path(new, old):
    """new when it exists, else old when that exists, else new: the read and write fallback until the migration
    (install_20261102n/migrate_paths.py) copied the file."""
    if os.path.exists(new):
        return new
    if os.path.exists(old):
        return old
    return new


def state_config(state_dir, env_var=''):
    """A manager's config.json: $<env_var> when set, else etc/<name>/config.json when it exists, else the old
    <state_dir>/config.json when that exists, else the etc/ one (a new install)."""
    if env_var and os.environ.get(env_var):
        return os.path.expanduser(os.environ[env_var])
    old = os.path.join(str(state_dir), 'config.json')
    twin = etc_twin(state_dir)
    return pick_path(os.path.join(twin, 'config.json'), old) if twin else old


def default_root():
    if os.environ.get('OSA_SIP_MANAGER_DIR'):
        return os.environ['OSA_SIP_MANAGER_DIR']
    var = os.environ.get('OSAvar') or os.path.join(os.environ.get('OSA_DATA') or
                                                   os.path.expanduser('~/osa_data'), 'var')
    return os.path.join(var, 'osa_sip_manager')


def write_json(path, data):
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, indent=1, sort_keys=True)
    os.replace(tmp, path)


def read_json(path, default=None):
    try:
        with open(path, encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def _read_json_checked(path):
    """(data, '') or (None, why) - a missing file or bad JSON is an error with its reason (PROD read_json_checked)."""
    try:
        with open(path) as f:
            return json.load(f), ''
    except OSError as error:
        return None, f'{path}: {error.strerror or error}'
    except ValueError as error:
        return None, f'{path}: not JSON ({error})'


def read_history(path, limit=2000):
    out = []
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out[-limit:]


def append_history(path, record, keep=2000):
    with open(path, 'a', encoding='utf-8') as handle:
        handle.write(json.dumps(record, sort_keys=True) + '\n')
    try:
        if os.path.getsize(path) > keep * 600:
            lines = read_history(path, keep // 2)
            tmp = path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as handle:
                handle.writelines(json.dumps(r, sort_keys=True) + '\n' for r in lines)
            os.replace(tmp, path)
    except OSError:
        pass


def send(files, command, **kw):
    """Drops a command file for the running manager."""
    os.makedirs(files.control, exist_ok=True)
    kw['cmd'] = command
    name = f"{time.time():.6f}_{os.getpid()}.json"
    tmp = os.path.join(files.control, '.' + name)
    with open(tmp, 'w', encoding='utf-8') as handle:
        json.dump(kw, handle)
    os.replace(tmp, os.path.join(files.control, name))


def lock_pid(path):
    """The pid written in a lock file whose flock is held, or None when nobody holds it."""
    if fcntl is None or not os.path.exists(path):
        return None
    with open(path, 'a+') as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.seek(0)
            try:
                return int(handle.read().strip() or 0) or None
            except ValueError:
                return None
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return None


def manager_pid(files):
    """The pid of the running manager (it holds manager.lock while it runs), or None."""
    return lock_pid(files.lock)


def supervisor_pid(files):
    """The pid of the running supervisor (it holds supervisor.lock), or None."""
    return lock_pid(files.sup_lock)


def take_lock(path):
    """flock path for this process and write its pid in it; the open file, or None when held."""
    handle = open(path, 'a+')
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def sip_lock_holder(data_dir):
    """The pid holding the analyzer's run lock (screeners/sip/.osa_sip.lock), or None when free."""
    path = os.path.join(data_dir, 'screeners', 'sip', '.osa_sip.lock')
    if fcntl is None or not os.path.exists(path):
        return None
    try:
        handle = open(path, 'r')
    except OSError:
        return None
    with handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            try:
                return int(handle.read().strip() or 0) or -1
            except ValueError:
                return -1
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return None


def this_node():
    """This machine's node name for core.json "node": DRTRADE_GATE_HOST (the node gate's override), else the
    short host name."""
    import socket
    return (os.environ.get('DRTRADE_GATE_HOST') or socket.gethostname()).split('.')[0]


# ------------------------------------------------------------------------------------------------
# The DRCM node gate (automate/drtrade_node_gate.sh): may this node run the jobs right now? Cron only asks
# it when `ensure` starts a manager, so a manager already running asks it again before it starts work
# (the SIP manager before each run, the trader manager before each command, the regression managers
# before a fit). Shared by the three managers.
# ------------------------------------------------------------------------------------------------
GATE_UNASKED = {'ok': True, 'reason': 'not asked yet', 'checked': None}


# The DRCM cluster info file: a node that has it is a DRCM node (the gate script reads the same file).
DRCM_CLUSTER_INFO = '/etc/drcm/my_cluster_conf/my_cluster_info.sh'


def drcm_cluster_info():
    return os.environ.get('OSA_DRCM_CLUSTER_INFO') or os.environ.get('OSA_DRCM_NODE_FILE') or DRCM_CLUSTER_INFO


def gate_command(gate, repo):
    """argv of the gate: 'auto' = <repo>/automate/drtrade_node_gate.sh when it exists; '' = none (allowed).
    A DRCM node without its gate script (a partial checkout) still asks the missing script, so the gate fails
    closed ("no answer") instead of "no node gate" (osa_prod mgr_core gate_command). Not a DRCM node and no
    script: none."""
    if gate == 'auto':
        g = os.path.join(repo, 'automate', 'drtrade_node_gate.sh')
        if os.path.exists(g) or os.path.exists(drcm_cluster_info()):
            return [g]
        return []
    return [gate] if gate else []


def run_gate(argv, timeout):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          timeout=timeout).returncode


def ask_gate(last, now, argv, runner, check_sec, job, logger=None):
    """The gate's answer as {'ok', 'reason', 'checked'}: last again while younger than check_sec, else asked
    (runner(argv + [job]) -> exit code; a gate that fails to answer refuses). Logged when it changes."""
    if last.get('checked') is not None and now - last['checked'] < check_sec:
        return last
    if not argv:
        ok, reason = True, 'no node gate'
    else:
        try:
            rc = runner(argv + [job])
            ok = rc == 0
            reason = 'allowed' if ok else f"refused (exit {rc}): see the node gate log"
        except (OSError, subprocess.SubprocessError) as error:
            ok, reason = False, f"no answer: {error}"
    if ok != last.get('ok') or last.get('checked') is None:
        (logger or log).log(logging.INFO if ok else logging.WARNING, "node gate: %s", reason)
    return {'ok': ok, 'reason': reason, 'checked': now}


class DevCores:
    """The production core's managers keep the dev cores' managers running (design rule 2026-10-30: "this should all
    run from the SIP process manager"): every interval seconds, each dev core of the registry
    (cores/registry.json) whose manager of this kind is not running is started with its own `ensure`, a short
    detached child. kind 'sip' (the SIP manager does it) or 'trader' (the paper trader manager does it: the dev
    core's virtual trader manager). A dev core whose managers were stopped by hand (cores/<name>/var/managers.off,
    `osa_core.sh managers stop`) is left alone. It never touches production's own processes; it runs only where
    the production manager runs (the node gate), so the AWS standby never starts dev cores.

    Logs to <log_dir>/osa_core_ensure.log."""

    SCRIPTS = {'sip': ('osa_sip_manager.sh', ('ensure',), 'osa_sip_manager'),
               'trader': ('osa_trader_manager.sh', ('--mode', 'virtual', 'ensure'),
                          os.path.join('osa_sip_trader_manager', 'virtual'))}

    def __init__(self, kind, repo, log_dir, interval=60, runner=None, node=None):
        self.kind, self.repo, self.log_dir, self.interval = kind, repo, log_dir, interval
        self.runner = runner or self._spawn
        self.last = 0.0
        self.children = []
        self.node = node or this_node()
        self.skipped = {}           # dev core -> why it is not started here (logged once)

    def _spawn(self, argv, env):
        os.makedirs(self.log_dir, exist_ok=True)
        with open(os.path.join(self.log_dir, 'osa_core_ensure.log'), 'ab') as out:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env,
                                    cwd=os.path.expanduser('~'), start_new_session=True)
        register_child(proc.pid, proc.pid, 'dev_core')
        return proc

    def running(self, var_dir):
        files = Files(var_dir)
        return bool(manager_pid(files) or supervisor_pid(files))

    def not_here(self, main, name):
        """'' when the dev core runs on this node (its core.json "node" names this host), else why not. An
        empty or unknown node never starts: after a failover the standby must not start dev cores.
        "node": "active" (11/29/2026, osa_prod 29a902d: the AI traders and the owner's core are not DEV, they follow
        a failover): the core runs wherever this production manager runs; the node gate lets that run on the active
        node only, so the core never runs on both nodes at once."""
        try:
            manifest, _ = registry.load_manifest(main, name, False)
        except registry.CoreError as error:
            return "core.json: {}".format(error)
        node = str(manifest.get('node') or '').strip()
        if not node:
            return 'its core.json names no node'
        short = node.split('.')[0].lower()
        if short != self.node.lower() and short != 'active':
            return "its node is {}".format(node)
        return ''

    def tick(self, now, main=None):
        """Returns the dev cores it started."""
        self.children = [c for c in self.children if c.poll() is None]
        if now - self.last < self.interval:
            return []
        self.last = now
        main = main or registry.main_data_dir()
        try:
            reg = registry.load_registry(main)
        except registry.CoreError as error:
            log.error("dev cores: %s", error)
            return []
        script, args, sub = self.SCRIPTS[self.kind]
        started = []
        for name in sorted(n for n in reg['cores'] if n != reg['production']):
            var = os.path.join(registry.cores_dir(main), name, 'var')
            why = self.not_here(main, name)
            if why:
                if self.skipped.get(name) != why:
                    log.info("dev core %s: not started on %s (%s)", name, self.node, why)
                self.skipped[name] = why
                continue
            if os.path.exists(os.path.join(var, 'managers.off')) or self.running(os.path.join(var, sub)):
                self.skipped.pop(name, None)
                continue
            manifest = {}
            try:
                manifest = registry.load_manifest(main, name, False)[0]
                # the key from the manager's private copy (ai_keys.take, D3: never in its environment)
                gate = registry.key_gate(manifest, ai_keys.view())
            except registry.CoreError as error:
                gate = str(error)
            if gate:                    # an AI core with no API key: off by default (never started here)
                if self.skipped.get(name) != gate:
                    log.info("dev core %s: not started (%s)", name, gate)
                self.skipped[name] = gate
                continue
            # 11/23/2026: forgotten only here (and while it runs): popped before the key gate, the same "no API key"
            # was logged again every minute
            self.skipped.pop(name, None)
            env = {k: v for k, v in ai_keys.child_env().items()
                   if k not in ('OSA_SIP_MANAGER_DIR', 'OSA_TRADER_MANAGER_DIR', 'OSA_CORE_MAIN_DATA')}
            env.update(OSA_CORE=name, OSA_DATA=main, OSAdata=main)
            # 12/11 D3: an AI dev core's manager gets its agent's key (it holds it privately the same way); any other none
            ai_keys.inject(env, ai_keys.agent_key_name(manifest.get('agent')))
            argv = [os.path.join(self.repo, 'automate', script), '--core', name] + list(args)
            try:
                child = self.runner(argv, env)
            except OSError as error:
                log.error("dev core %s: could not start its %s manager: %s", name, self.kind, error)
                continue
            if child is not None:
                self.children.append(child)
            log.info("dev core %s: its %s manager was not running - started it", name, self.kind)
            started.append(name)
        return started


NIGHT_LAST_START = 3 * 60 + 50     # no night list pass starts after 03:50, so none runs into the 04:00 SIP run


def night_window(now_ts):
    """(a night list pass may start, the evening's date, the morning's date) for a Unix time: 20:00-03:50 local
    (ET) on Sunday to Thursday evenings (no start after NIGHT_LAST_START); the morning is the next weekday."""
    d = datetime.datetime.fromtimestamp(now_ts)
    m = d.hour * 60 + d.minute
    evening = (d - datetime.timedelta(days=1)).date() if m < 240 else d.date()
    morning = evening + datetime.timedelta(days=1)
    while morning.weekday() >= 5:
        morning += datetime.timedelta(days=1)
    inside = (m >= 1200 or m < NIGHT_LAST_START) and evening.weekday() in (6, 0, 1, 2, 3)
    return inside, evening, morning


class NightListJob:
    """The overnight list's passes (see DEFAULT_CONFIG night_list): one at a time, detached, with a time limit,
    logged to <log_dir>/osa_sip_night_list.log."""

    SCRIPT = '{repo}/automate/osa_sip_night_list.sh'

    def __init__(self, cfg, repo, data_dir, log_dir, runner=None):
        """cfg: the manager's config (night_list_enabled, night_list_every_min, night_list_timeout_sec)."""
        self.cfg = {'enabled': cfg.get('night_list_enabled', True), 'every_min': cfg.get('night_list_every_min', 30),
                    'timeout_sec': cfg.get('night_list_timeout_sec', 300), 'script': cfg.get('script', self.SCRIPT)}
        self.repo, self.data_dir, self.log_dir = repo, data_dir, log_dir
        self.runner = runner or self._spawn
        self.proc = None
        self.started = 0.0
        self.last = 0.0                 # the last pass's start (Unix time)

    def wake_file(self):
        return os.path.join(self.data_dir, 'news', 'hot', 'trader_wake')

    def _spawn(self, argv):
        os.makedirs(self.log_dir, exist_ok=True)
        with open(os.path.join(self.log_dir, 'osa_sip_night_list.log'), 'ab') as out:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                    cwd=os.path.expanduser('~'), start_new_session=True)
        register_child(proc.pid, proc.pid, 'night_list')
        return proc

    def busy(self, now):
        if self.proc is None:
            return False
        if self.proc.poll() is not None:
            self.proc = None
            return False
        job_over_limit('night list', self.proc, self.started, self.cfg.get('timeout_sec', 300), now)
        return True

    def due(self, now, active_day=None):
        """Why a pass is due now ('' when not): the half-hour cadence or a news wake since the last pass."""
        if not self.cfg.get('enabled', True):
            return ''
        inside, _evening, morning = night_window(now)
        if not inside or (active_day is not None and not active_day(morning)):
            return ''
        if now - self.last >= 60 * float(self.cfg.get('every_min', 30)):
            return 'cadence'
        try:
            if os.path.getmtime(self.wake_file()) > self.last:
                return 'news wake'
        except OSError:
            pass
        return ''

    def tick(self, now, active_day=None):
        """Starts a pass when one is due and none is running; returns the reason it started ('' if not)."""
        if self.busy(now):
            return ''
        why = self.due(now, active_day)
        if not why:
            return ''
        script = str(self.cfg.get('script') or '').replace('{repo}', self.repo)
        try:
            self.proc = self.runner([script])
        except OSError as error:
            log.error("night list: could not start %s: %s", script, error)
            self.last = now
            return ''
        self.started = self.last = now
        log.info("night list pass started (%s)", why)
        return why


def _every_min(job):
    """A daily job's every_min (> 0), else None (an "at" job)."""
    v = job.get('every_min')
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


class DailyJobs:
    """config daily_jobs [{name, at, script, args, timeout_sec}] (PROD sip_manager.cpp DailyJobs): each once a market
    day from its "at" for an hour, detached, with a time limit; the day it ran is kept in state_dir/<name>.json.
    A job with "every_min" (12/02, the screener AI tick) runs every that many minutes instead of at "at", and
    "all_days": true runs it on every day, not only market days."""

    def __init__(self, config, repo, log_dir, state_dir, runner=None):
        self.repo, self.log_dir, self.state_dir = repo, log_dir, state_dir
        self.runner = runner or self._spawn
        self.procs = {}
        self.last_start = {}            # the every_min jobs' last start
        self.configure(config)

    def configure(self, config):
        self.jobs = [j for j in config.get('daily_jobs') or [] if isinstance(j, dict) and isinstance(j.get('name'), str)
                     and isinstance(j.get('script'), str)
                     and (_every_min(j) is not None
                          or (isinstance(j.get('at'), str) and re.match(r'^\d{1,2}:\d{2}$', j['at'])))]

    def _spawn(self, argv, out_path):
        os.makedirs(self.log_dir, exist_ok=True)
        with open(out_path, 'ab') as out:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                    cwd=os.path.expanduser('~'), start_new_session=True)
        register_child(proc.pid, proc.pid, 'other:' + os.path.basename(str(argv[0])))
        return proc

    def tick(self, now, active_day):
        for name in list(self.procs):
            r = self.procs[name]
            rc = r['proc'].poll()
            if rc is not None:
                if rc:
                    log.error("daily job %s exited %s (see %s)", name, rc, r['log'])
                elif not r.get('every'):                    # an every_min job: quiet
                    log.info("daily job %s done", name)
                del self.procs[name]
            elif now - r['started'] > r['timeout'] + 30:
                os.killpg(r['proc'].pid, signal.SIGKILL)
            elif now - r['started'] > r['timeout']:
                log.error("daily job %s passed its %.0fs limit: stopping it", name, r['timeout'])
                os.killpg(r['proc'].pid, signal.SIGTERM)
        day = local_day(now)
        market_day = active_day(day)
        for j in self.jobs:
            name = j['name']
            if name in self.procs:
                continue
            if not market_day and j.get('all_days') is not True:
                continue
            every = _every_min(j)
            at = f"every {every:g} min" if every else j['at']
            mark = os.path.join(self.state_dir, f"{name}.json")
            if every:
                if now - self.last_start.get(name, 0.0) < 60 * every:
                    continue
                self.last_start[name] = now
            else:
                if not at_time(day, at) <= now < at_time(day, at) + 3600:
                    continue
                last = read_json(mark, {}) or {}
                if isinstance(last, dict) and last.get('day') == day.isoformat():
                    continue                                # ran today (kept across restarts)
            script = j['script'].replace('{repo}', self.repo, 1)
            out_path = os.path.join(self.log_dir, f"osa_sip_daily_{name}.log")
            os.makedirs(self.state_dir, exist_ok=True)
            write_json(mark, {'day': day.isoformat(), 'at': at})     # one try a day, even when it cannot start
            #                                                             (every_min: a record)
            try:
                proc = self.runner([script] + [str(a) for a in j.get('args') or []], out_path)
            except OSError as error:
                log.error("daily job %s: could not start %s: %s", name, script, error)
                continue
            self.procs[name] = {'proc': proc, 'started': now, 'log': out_path,
                                'timeout': float(j.get('timeout_sec') or 1800), 'every': bool(every)}
            if not every:
                log.info("daily job %s started (%s)", name, at)


class FastGainersJob:
    """The 5 minute gainer pickup's light passes (see DEFAULT_CONFIG fast_gainers_*): one at a time, detached, with a
    time limit, logged to <log_dir>/osa_sip_fast_gainers.log; never during a SIP run (the caller checks). A pass that
    finds new gainers writes <dir>/wake.json, whose time the planner reads (View.gainer_wake)."""

    SCRIPT = '{repo}/automate/osa_sip_fast_gainers.sh'

    def __init__(self, cfg, repo, log_dir, out_dir, runner=None):
        self.cfg = {'enabled': cfg.get('fast_gainers_enabled', True), 'every_min': cfg.get('fast_gainers_every_min', 5),
                    'timeout_sec': cfg.get('fast_gainers_timeout_sec', 120),
                    'args': list(cfg.get('fast_gainers_args') or []), 'script': cfg.get('fast_gainers_script', self.SCRIPT)}
        extra = list(cfg.get('extra_args') or [])      # the runs' gainer cut (a rollback to 20 lives there): the same cut
        for i, a in enumerate(extra[:-1]):
            if a == '--daytrade-gainers':
                self.cfg['args'] = ['--daytrade-gainers', str(extra[i + 1])] + self.cfg['args']
        self.repo, self.log_dir, self.out_dir = repo, log_dir, out_dir
        self.runner = runner or self._spawn
        self.proc = None
        self.started = 0.0
        self.last = 0.0                 # the last pass's start (Unix time)

    def wake_file(self):
        return os.path.join(self.out_dir, 'wake.json')

    def wake_time(self):
        """mtime of wake.json (0 when there is none)."""
        try:
            return os.path.getmtime(self.wake_file())
        except OSError:
            return 0.0

    def wake_rows(self):
        """[(ticker, move)] of the pending wake (wake.json), [] when unreadable."""
        doc = read_json(self.wake_file(), {}) or {}
        return [(r.get('Ticker'), r.get('Change')) for r in doc.get('rows') or [] if r.get('Ticker')]

    def note_held(self, now, reason):
        """Logs a held wake once per (wake file, reason kind): its names, moves and why, to the manager log and
        <dir>/held.jsonl (the evening review: what the cap and the slot rules cost)."""
        wake = self.wake_time()
        kind = reason.split(':')[0].split(' ')[0] if reason else ''
        key = (wake, kind)
        if key == getattr(self, '_held_key', None):
            return
        self._held_key = key
        rows = self.wake_rows()
        names = ', '.join(f"{t} {float(c) * 100:+.0f}%" if c is not None else str(t) for t, c in rows) or '-'
        log.info("fast gainers: wake held (%s): %s", reason, names)
        try:
            os.makedirs(self.out_dir, exist_ok=True)
            with open(os.path.join(self.out_dir, 'held.jsonl'), 'a', encoding='utf-8') as out:
                out.write(json.dumps({'at': round(now, 1), 'local': datetime.datetime.fromtimestamp(now).isoformat(
                    timespec='seconds'), 'wake_at': round(wake, 1), 'reason': reason,
                    'rows': [{'Ticker': t, 'Change': c} for t, c in rows]}) + '\n')
        except OSError as error:
            log.warning("fast gainers: held.jsonl not written (%s)", error)

    def note_started(self, now):
        """A wake run started: the next hold of a new wake is logged again."""
        self._held_key = None
        log.info("fast gainers: wake run started for %s",
                 ', '.join(f"{t} {float(c) * 100:+.0f}%" if c is not None else str(t) for t, c in self.wake_rows()) or '-')

    def _spawn(self, argv):
        os.makedirs(self.log_dir, exist_ok=True)
        with open(os.path.join(self.log_dir, 'osa_sip_fast_gainers.log'), 'ab') as out:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                    cwd=os.path.expanduser('~'), start_new_session=True)
        register_child(proc.pid, proc.pid, 'other:' + os.path.basename(str(argv[0])))
        return proc

    def busy(self, now):
        if self.proc is None:
            return False
        rc = self.proc.poll()
        if rc is not None:
            if rc != 0:             # a failed pass (e.g. the Alpaca scan): loud, see logs/osa_sip_fast_gainers.log
                log.error("fast gainers pass failed (exit %s): see osa_sip_fast_gainers.log", rc)
            self.proc = None
            return False
        job_over_limit('fast gainers', self.proc, self.started, self.cfg['timeout_sec'], now)
        return True

    def due(self, now, in_window, last_run_start=0.0):
        """True when a pass is due: enabled, inside a cadence window, every_min since the last pass and since the last
        SIP run's start (that run scanned the gainers itself)."""
        if not self.cfg['enabled'] or not in_window:
            return False
        gap = 60 * float(self.cfg['every_min'])
        return now - self.last >= gap and now - last_run_start >= gap

    def tick(self, now, in_window, last_run_start=0.0):
        """Starts a pass when one is due and none is running; True when it started."""
        if self.busy(now) or not self.due(now, in_window, last_run_start):
            return False
        script = str(self.cfg['script']).replace('{repo}', self.repo)
        try:
            self.proc = self.runner([script, '--out', self.out_dir] + self.cfg['args'])
        except OSError as error:
            log.error("fast gainers: could not start %s: %s", script, error)
            self.last = now
            return False
        self.started = self.last = now
        log.info("fast gainers pass started")
        return True


class AgentJobs:
    """The Claude_AI core's agent runs (automate/osa_core_agent.sh run --point P), started by the core's own
    managers and only when its core.json has "agent": {"enabled": true}: one at a time, detached, with a time
    limit, logged to <log_dir>/osa_core_agent.log. The SIP manager runs session_plan (before each session),
    pick_review (after each shadow run) and nightly_tune; the trader manager runs sizing (on a new list) and
    exits (every exits_every_sec while something is held). Marks of what ran today are kept in the state."""

    SESSION_PLAN_AT = {'pre': '04:00', 'regular': '09:20', 'post': '15:58'}
    NIGHTLY_AT = '20:15'
    # an ai_trader core (agent.own_trades, 11/24): its trade plan every TRADE_PLAN_EVERY seconds inside its
    # agent.windows (none: the trading day, TRADE_PLAN_DAY)
    TRADE_PLAN_EVERY = 600
    TRADE_PLAN_DAY = (('04:00', '20:00'),)

    def __init__(self, name, repo, log_dir, timeout=420, runner=None, own_trades=False, windows=(), every_min=None,
                 key_name=''):
        self.name, self.repo, self.log_dir, self.timeout = name, repo, log_dir, timeout
        self.key_name = key_name    # 12/11 D3: the one AI key its agent runs get ('' = none: the logged-in CLI)
        self.runner = runner or self._spawn
        self.proc = None
        self.started = 0.0
        self.marks = {}
        self.own_trades = bool(own_trades)
        self.windows = [tuple(w) for w in windows or () if isinstance(w, (list, tuple)) and len(w) == 2]
        self.last_trade_plan = 0.0
        self.every = float(every_min) * 60 if isinstance(every_min, (int, float)) and every_min >= 1 \
            else self.TRADE_PLAN_EVERY

    @classmethod
    def for_core(cls, repo, log_dir):
        """AgentJobs for the selected dev core when its agent is on, else None."""
        try:
            core = registry.resolve()
            cfg = dict(core.manifest.get('agent') or {})
        except registry.CoreError:
            return None
        if core.production or not cfg.get('enabled'):
            return None
        return cls(core.name, repo, log_dir, int(cfg.get('timeout_sec', 300)) + 120,
                   own_trades=cfg.get('own_trades', False), windows=cfg.get('windows') or (),
                   every_min=cfg.get('every_min'), key_name=ai_keys.agent_key_name(cfg))

    def _spawn(self, argv):
        os.makedirs(self.log_dir, exist_ok=True)
        with open(os.path.join(self.log_dir, 'osa_core_agent.log'), 'ab') as out:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                    cwd=os.path.expanduser('~'), start_new_session=True,
                                    env=ai_keys.child_env(name=self.key_name))     # D3: its agent's key only
        register_child(proc.pid, proc.pid, 'other:' + os.path.basename(str(argv[0])))
        return proc

    def busy(self, now):
        if self.proc is None:
            return False
        if self.proc.poll() is not None:
            self.proc = None
            return False
        if now - self.started > self.timeout:
            log.error("agent run pid %d passed its %ds limit: stopping it", self.proc.pid, self.timeout)
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except OSError:
                pass
        return True

    def launch(self, now, point, key=None, mark=None):
        """Start one agent run unless one is going. Returns True when started."""
        if self.busy(now):
            return False
        argv = [os.path.join(self.repo, 'automate', 'osa_core_agent.sh'), 'run', '--core', self.name, '--point', point]
        if key:
            argv += ['--key', key]
        try:
            self.proc = self.runner(argv)
        except OSError as error:
            log.error("agent %s: could not start: %s", point, error)
            return False
        self.started = now
        if mark:
            self.marks[mark] = now
        log.info("agent: %s%s started", point, f" ({key})" if key else '')
        return True

    def due_scheduled(self, now):
        """(point, key, mark) of a session plan or the nightly tune that is due and has not run today."""
        day = local_day(now)
        if day.weekday() >= 5:
            return None
        for phase, at in self.SESSION_PLAN_AT.items():
            mark = f"{day}:session_plan:{phase}"
            at = market_calendar.shift_for(day, at)            # 15:58 -> 12:58 on an early close day
            if at_time(day, at) <= now < at_time(day, at) + 1800 and mark not in self.marks:
                return 'session_plan', phase, mark
        mark = f"{day}:nightly_tune"
        if at_time(day, self.NIGHTLY_AT) <= now < at_time(day, self.NIGHTLY_AT) + 3600 and mark not in self.marks:
            return 'nightly_tune', None, mark
        return None

    def due_trade_plan(self, now) -> bool:
        """An ai_trader core's trade plan is due: a weekday, inside its windows, TRADE_PLAN_EVERY since the last."""
        if not self.own_trades or now - self.last_trade_plan < self.every:
            return False
        day = local_day(now)
        if day.weekday() >= 5:
            return False
        for start, end in self.windows or self.TRADE_PLAN_DAY:
            try:
                if at_time(day, start) <= now < at_time(day, end):
                    return True
            except (TypeError, ValueError):     # a malformed window is left out (agent.outside_windows)
                continue
        return False

    def launch_trade_plan(self, now) -> bool:
        if self.launch(now, 'trade_plan'):
            self.last_trade_plan = now
            return True
        return False


def beat(files):
    """The heartbeat: touched on every pass of the manager's loop, checked by `ensure`."""
    try:
        with open(files.heartbeat, 'a'):
            pass
        os.utime(files.heartbeat, None)
    except OSError:
        pass


def heartbeat_age(files):
    try:
        return time.time() - os.path.getmtime(files.heartbeat)
    except OSError:
        return None


def disk_wait(pid) -> str:
    """The threads of pid in uninterruptible sleep (state D: waiting on the disk), '' when none ($OSA_PROC_ROOT,
    default /proc: the tests' fake). PROD mgr_core.cpp disk_wait (11/23/2026: the root filesystem's XFS log stalled
    for more than 2 minutes at 12:06-12:09 and the supervisor killed the SIP manager as hung while it only waited on
    the disk)."""
    d = os.path.join(os.environ.get('OSA_PROC_ROOT') or '/proc', str(pid), 'task')
    out = []
    try:
        tids = sorted(os.listdir(d))
    except OSError:
        return ''
    for t in tids:
        try:
            with open(os.path.join(d, t, 'stat')) as handle:
                text = handle.read()
        except OSError:
            continue
        rp = text.rfind(')')
        if rp >= 0 and text[rp + 2:rp + 3] == 'D':
            out.append(t)
    return ' '.join(out)


def kill_hung(pid, files, wait=10):
    """SIGTERM a hung manager, SIGKILL it if it does not exit. Its children (a run in its own process group) are
    stopped next by kill_orphans (children.json), as PROD; a run the registry does not name keeps going and the new
    manager follows it as another run until it releases the run lock."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.kill(pid, sig)
        except OSError:
            break
        deadline = time.time() + wait
        while time.time() < deadline and manager_pid(files):
            time.sleep(0.2)
        if not manager_pid(files):
            return True
    return not manager_pid(files)


# ------------------------------------------------------------------------------------------------
# Manager trouble alerts (PROD mgr_core alert_trouble / record_bad_exit): a hung manager, or one that exited
# without being asked to twice within OSA_MANAGER_BAD_EXIT_MIN (10) minutes, sends one alert (mail + short text +
# phone push: automate/osa_alert_mail.sh / osa_alert_push.sh, or OSA_ALERT_MAIL_CMD / OSA_ALERT_PUSH_CMD); at most
# one per manager and quiet file every 30 minutes (<state>/alert.json). The news manager's content health check
# has its own quiet file (alert_content.json), so a content alert never silences a crash / hang alert.
# ------------------------------------------------------------------------------------------------
def _env_num(name, fallback):
    try:
        v = float(os.environ.get(name, ''))
        return v if v > 0 else fallback
    except ValueError:
        return fallback


def repo_dir():
    """$OSA_REPO, else the checkout this file is in (python/osa_sip/osa_sip/manager.py)."""
    here = os.path.abspath(__file__)
    for _ in range(4):
        here = os.path.dirname(here)
    return os.environ.get('OSA_REPO') or here


def send_alert_texts(subject, body, short):
    """The three senders (mail, --sms text, push); returns their exit codes (-1: not run). Never raises."""
    import shlex
    repo = repo_dir()
    mail = os.environ.get('OSA_ALERT_MAIL_CMD', os.path.join(repo, 'automate', 'osa_alert_mail.sh'))
    push = os.environ.get('OSA_ALERT_PUSH_CMD', os.path.join(repo, 'automate', 'osa_alert_push.sh'))
    codes = []
    for argv, text in ((shlex.split(mail) + [subject], body), (shlex.split(mail) + ['--sms'], short),
                       (shlex.split(push), short)):
        try:
            codes.append(subprocess.run(argv, input=text, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        universal_newlines=True, timeout=120).returncode)
        except (OSError, subprocess.SubprocessError):
            codes.append(-1)
    return codes


ALERT_SENDER = None     # tests: a function(subject, body, short) called in place of the background senders


def alert_trouble(files, reason, always=False, quiet_file='alert.json', now=None, background=True):
    """One alert for a manager problem; at most one every 30 min per quiet file unless always. The senders run in a
    background thread (a slow mail never holds the supervisor); background=False sends before returning (a short
    lived process: cron `ensure`, after the new manager is up). Returns True when an alert went out."""
    import socket
    import threading
    now = time.time() if now is None else now
    path = os.path.join(files.root, quiet_file)
    last = read_json(path, {})
    if not always and isinstance(last, dict) and float(last.get('at') or 0) > now - 1800:
        return False
    host = socket.gethostname().split('.')[0]
    subject = f"OSA DEV manager trouble on {host}"
    body = (f"{reason}\n\nState folder: {files.root}\nA hung or crashed manager is restarted by its supervisor."
            + ("\n" if always else " This is the only alert of this kind for the next 30 minutes.\n"))
    short = f"{subject}: {reason[:90]}"
    if not always:
        try:
            write_json(path, {'at': round(now, 1), 'local': time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(now)),
                              'reason': reason})
        except OSError as error:
            log.warning("alert quiet time not written: %s", error)
    if ALERT_SENDER is not None:
        ALERT_SENDER(subject, body, short)
    elif not background:
        send_alert_texts(subject, body, short)
    else:
        threading.Thread(target=send_alert_texts, args=(subject, body, short), daemon=True).start()
    log.error("ALERT sent: %s", reason)
    return True


def record_bad_exit(files, how, now=None):
    """Appends a bad exit (crash, kill, hang) to <state>/exits.jsonl; returns how many fell in the last
    OSA_MANAGER_BAD_EXIT_MIN (10) minutes, this one included."""
    path = os.path.join(files.root, 'exits.jsonl')
    now = time.time() if now is None else now
    window = 60 * _env_num('OSA_MANAGER_BAD_EXIT_MIN', 10)
    try:
        append_history(path, {'t': round(now, 1), 'how': how,
                              'local': time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(now))}, 200)
    except OSError as error:
        log.warning("bad exit not recorded: %s", error)
    return sum(1 for h in read_history(path, 200) if isinstance(h, dict) and float(h.get('t') or 0) > now - window)


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError as error:
        return error.errno == errno.EPERM
    return True


# ------------------------------------------------------------------------------------------------
# The children of a manager process (PROD mgr_core children registry / kill_orphans). Each child a manager
# starts (a SIP run, a trader command, osa_ingest, osa_news_db, a dev core job ...) is recorded in
# <state dir>/children.json: pid, process group, /proc start time (a reused pid is not it), tag. The supervisor
# (and cron `ensure`, and `stop`) stops the children a dead or hung manager left running, with their process
# groups, before a new manager starts their twins. A running flatten (tag 'trader:flatten') is never stopped: it
# finishes on its own (the trader manager's flatten_started.json keeps a second one from starting).
# ------------------------------------------------------------------------------------------------
_CHILD_REGISTRY = ''
_REGISTRY_LOCK = threading.Lock()     # the news manager starts children from more than one thread
FLATTEN_TAG = 'trader:flatten'


def children_registry(files):
    return os.path.join(files.root, 'children.json')


def set_child_registry(path):
    """Called in the manager process the supervisor forks: register_child writes there from then on."""
    global _CHILD_REGISTRY
    _CHILD_REGISTRY = path or ''


def proc_start(pid):
    """/proc/<pid>/stat field 22 (the start time in clock ticks), -1 when the process is gone or a zombie."""
    try:
        with open(f"/proc/{int(pid)}/stat", encoding='utf-8') as handle:
            stat = handle.read()
        fields = stat[stat.rindex(')') + 2:].split()
        if fields[0] == 'Z':
            return -1
        return int(fields[19])
    except (OSError, ValueError, IndexError):
        return -1


def _read_registry(path):
    doc = read_json(path, [])
    if not isinstance(doc, list):
        return []
    return [e for e in doc if isinstance(e, dict) and 'pid' in e and 'start' in e]


def register_child(pid, pgid=None, tag=''):
    """Records a child of this manager (no-op unless set_child_registry ran: tests, a manager without a
    supervisor). Entries whose process is gone are dropped on each write. Never raises."""
    if not _CHILD_REGISTRY or not pid or int(pid) <= 0:
        return
    try:
        pid = int(pid)
        if pgid is None:
            try:
                pgid = os.getpgid(pid)
            except OSError:
                pgid = pid
        with _REGISTRY_LOCK:
            keep = [e for e in _read_registry(_CHILD_REGISTRY) if proc_start(e['pid']) == e['start']]
            keep.append({'pid': pid, 'pgid': int(pgid), 'start': proc_start(pid), 'tag': tag or '?',
                         'manager': os.getpid()})
            write_json(_CHILD_REGISTRY, keep)
    except (OSError, TypeError, ValueError) as error:
        log.warning("child pid %s not recorded: %s", pid, error)


def _group_members(pgid, since):
    """The live members of a recorded child's process group that started no earlier than the child. A group number
    reused by a later process (a live leader with another start time) has none (a later manager's run is safe)."""
    lead = proc_start(pgid)
    if lead >= 0 and lead != since:
        return []
    out = []
    try:
        names = os.listdir('/proc')
    except OSError:
        return out
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", encoding='utf-8') as handle:
                stat = handle.read()
            f = stat[stat.rindex(')') + 2:].split()
        except (OSError, ValueError):
            continue
        if len(f) < 20 or f[0] == 'Z':
            continue
        try:
            if int(f[2]) == pgid and int(f[19]) >= since:
                out.append(int(name))
        except ValueError:
            continue
    return out


def kill_orphans(path, wait=10.0, drain=(), drain_wait=0.0):
    """Stops the live children (and their process groups) in the registry at path, SIGTERM then SIGKILL after
    wait seconds, except a running flatten; removes the registry. Returns how many were stopped.
    drain: tags of children that end on their own once the manager is gone (the trader manager's fast worker: its
    input closed, it ends after the pass it may be in): they get up to drain_wait seconds first, and only one still
    running then is stopped."""
    live = []
    for e in _read_registry(path):
        try:
            pid, start = int(e['pid']), int(e['start'])
            pgid = int(e.get('pgid') or 0)
        except (TypeError, ValueError):
            continue
        if start < 0:
            continue
        tag = str(e.get('tag') or '?')
        leader = proc_start(pid) == start
        group = pgid == pid and bool(_group_members(pgid, start))
        if (leader or group) and tag == FLATTEN_TAG:
            log.warning("the dead manager's flatten pid %d keeps running: it finishes on its own", pid)
            continue
        if leader or group:
            live.append((pid, pgid, start, tag))
    try:
        os.unlink(path)
    except OSError:
        pass

    def alive(pid, pgid, start):
        return proc_start(pid) == start or (pgid == pid and bool(_group_members(pgid, start)))

    if drain and any(tag in drain for *_x, tag in live):
        deadline = time.time() + drain_wait
        while time.time() < deadline and any(tag in drain and alive(pid, pgid, start) for pid, pgid, start, tag in live):
            time.sleep(0.2)
        for pid, pgid, start, tag in live:
            if tag in drain:
                if alive(pid, pgid, start):
                    log.warning("child pid %d (%s) still running %.0fs after the manager stopped: stopping it", pid, tag,
                                drain_wait)
                else:
                    log.info("child pid %d (%s) ended on its own", pid, tag)
        live = [x for x in live if x[3] not in drain or alive(x[0], x[1], x[2])]
    if not live:
        return 0

    def signal_all(sig):
        for pid, pgid, start, _tag in live:
            targets = [pid] if proc_start(pid) == start else []
            if pgid == pid:
                targets += _group_members(pgid, start)
            for t in set(targets):
                try:
                    os.kill(t, sig)
                except OSError:
                    pass

    def any_alive():
        return any(proc_start(pid) == start or (pgid == pid and _group_members(pgid, start))
                   for pid, pgid, start, _tag in live)

    for pid, _pgid, _start, tag in live:
        log.warning("stopping the dead manager's child pid %d (%s) and its process group", pid, tag)
    signal_all(signal.SIGTERM)
    deadline = time.time() + wait
    while time.time() < deadline and any_alive():
        time.sleep(0.2)
    if any_alive():
        log.warning("the dead manager's children ignored SIGTERM for %.0fs: SIGKILL", wait)
        signal_all(signal.SIGKILL)
        for _ in range(25):
            if not any_alive():
                break
            time.sleep(0.2)
    return len(live)


def restart_hung_cleanup(files, label, age):
    """cron `ensure` found the manager hung and killed it (PROD ensure_or_start): its children are stopped and the
    hang is recorded as a bad exit. Returns the alert text; send it with ensure_alert once the new manager is
    started (the ensure process is short lived: the alert is sent before it exits)."""
    kill_orphans(children_registry(files))
    record_bad_exit(files, 'hung (ensure)')
    return f"process check: the {label} had no heartbeat for {age:.0f}s: restarted"


def ensure_alert(files, reason):
    """The one alert for a hung manager cron `ensure` restarted (PROD alert_trouble in ensure_or_start)."""
    if reason:
        alert_trouble(files, reason, background=False)


def stopped_children_line(files, label, drain=(), drain_wait=0.0):
    """After `stop`: a child the manager left running is stopped too (one tagged in drain gets drain_wait seconds to
    end on its own first: kill_orphans); the line to print, or ''."""
    n = kill_orphans(children_registry(files), drain=drain, drain_wait=drain_wait)
    return f"Stopped {n} child process(es) the {label} left running" if n else ''


# ------------------------------------------------------------------------------------------------
# The daemon
# ------------------------------------------------------------------------------------------------
class Manager:
    def __init__(self, files, config_path=None, data_dir=None, repo=None, auth_file=None, log_dir=None):
        self.files = files
        self.config_explicit = bool(config_path)
        self.config_path = config_path or files.config
        self.config = load_config(self.config_path)
        self.data_dir = data_dir or os.environ.get('OSA_DATA') or os.path.expanduser('~/osa_data')
        self.repo = repo or os.environ.get('OSA_PUBLIC_REPO') or os.path.expanduser('~/git/osa_public')
        self.auth_file = auth_file if auth_file is not None else \
            os.environ.get('FINVIZ_AUTH', os.path.join(self.repo, 'automate', 'osa_keys.sh'))      # the EPDB loader
        self.log_dir = log_dir or os.environ.get('OSAlogs') or os.path.join(self.data_dir, 'logs')
        history = read_history(files.history)
        self.est = Estimator(self.config, history)
        self.planner = Planner(self.config, self.est)
        self.view = View()
        # a no-score run (exit 5) has done its slot too (PROD sip_manager.cpp: ok or no_score)
        last = [h for h in history if h.get('result') in ('ok', 'no_score')]
        if last:
            self.view.last_ok_start = last[-1]['start']
        self.no_score_streak = 0
        for h in reversed(history):
            if h.get('result') == 'no_score':
                self.no_score_streak += 1
            elif h.get('result') == 'ok':
                break
        self.alert = default_alert
        if history:
            self.view.last_end = history[-1].get('end', 0)
            self.view.last_result = history[-1].get('result')
        saved = read_json(files.state, {}) or {}
        self.view.paused = bool(saved.get('paused'))
        self.view.marks = {k: t for k, t in (saved.get('marks') or {}).items() if t > time.time() - 86400}
        self.view.wake_starts = [float(t) for t in saved.get('wake_starts') or [] if float(t) > time.time() - 86400]
        self.proc = None
        self.run = None
        self.stop_requested = None    # {'deadline': t} while a `stop --wait` drains
        self.exit = False
        self.decision = None
        self.started = time.time()
        self.lock_handle = None
        # a dev core's manager: the production core's root, whose runs it gives way to (None for production)
        main = os.environ.get('OSA_CORE_MAIN_DATA')
        self.yielding = ''
        self.production_root = main if main and os.path.realpath(main) != os.path.realpath(self.data_dir) else None
        # a shadow core (data_mode shadow): one run on each new input snapshot of production's runs, no cadence
        self.shadow = False
        if self.production_root:
            try:
                self.shadow = registry.resolve().manifest.get('data_mode') == 'shadow'
            except registry.CoreError as error:
                log.error("core manifest: %s", error)
        self.shadowed = saved.get('shadowed') or ''      # the last snapshot a shadow run started on
        self.shadow_next = None
        # the Claude_AI core's agent (only with agent.enabled in its core.json)
        self.agent = AgentJobs.for_core(self.repo, self.log_dir) if self.production_root else None
        if self.agent is not None:
            self.agent.marks = {k: v for k, v in (saved.get('agent_marks') or {}).items()}
        self.agent_review_pending = False
        # the production core's manager keeps the dev cores' SIP managers running (DevCores)
        self.gate_runner = lambda argv: run_gate(argv, self.config['gate_timeout_sec'])
        self.gate = dict(GATE_UNASKED)
        self.dev_cores = None
        self.night_list = None
        if not self.production_root and self.config['night_list_enabled']:
            self.night_list = NightListJob(self.config, self.repo, self.data_dir, self.log_dir)
            self.night_list.last = float(saved.get('night_list_last') or 0)
        # the primary screener (12/02, refresh_screener): the config file's own extra_args, used with no primary
        self.config_extra = list(self.config.get('extra_args') or [])
        self.screener_name = self.screener_err = ''
        self.fast_gainers = None
        if not self.production_root and not self.shadow:
            self.fast_gainers = FastGainersJob(self.config, self.repo, self.log_dir,
                                               os.path.join(self.files.root, 'fast_gainers'))
            self.fast_gainers.last = float(saved.get('fast_gainers_last') or 0)
        self.daily_jobs = None
        if not self.production_root and not self.shadow:     # the production core only
            self.daily_jobs = DailyJobs(self.config, self.repo, self.log_dir,
                                        os.path.join(self.data_dir, 'var', 'osa_sip_manager', 'daily_jobs'))
        self.refresh_screener()
        if not self.production_root:
            try:
                if registry.resolve().production:
                    self.dev_cores = DevCores('sip', self.repo, self.log_dir)
            except registry.CoreError as error:
                log.error("core registry: %s", error)
        # hot reload (osa_sip/hot_reload.py): the config and a dev core's core.json are re-read on the next tick
        # after a change (mtime check) and validated; a bad file keeps the last good one. managers.off stops a dev
        # core's manager (its run finishes first).
        self.config_watch = hot_reload.Watcher(
            'sip_manager_config', lambda: self.config_path if self.config_explicit else self.files.config,
            load_config, self._apply_config, 'sip_manager', self.data_dir, current=self.config, logger=log)
        self.manifest_watch = self.off_watch = None
        if self.production_root:
            name = os.environ.get('OSA_CORE') or ''
            try:
                core = registry.resolve()
                name = core.name
                manifest = core.manifest
            except registry.CoreError:
                manifest = {}
            if name:
                self.manifest_watch = hot_reload.Watcher(
                    'core_manifest', registry.manifest_path(self.production_root, name),
                    lambda path: registry.resolve().manifest, self._apply_manifest, 'sip_manager', self.data_dir,
                    current=manifest, logger=log)
                self.off_watch = hot_reload.FlagWatcher(os.path.join(registry.cores_dir(self.production_root), name,
                                                                     'var', 'managers.off'))

    def _apply_config(self, config):
        self.config = config
        self.est.config = self.planner.config = config
        self.config_extra = list(config.get('extra_args') or [])
        self.screener_name = ''
        self.refresh_screener(reconfigure=False)
        if self.production_root:
            return
        if getattr(self, 'daily_jobs', None) is not None:
            self.daily_jobs.configure(config)
        self._reconfigure_fast_gainers()
        if config['night_list_enabled']:
            if self.night_list is None:
                self.night_list = NightListJob(config, self.repo, self.data_dir, self.log_dir)
            else:           # night_list_every_min / _timeout_sec were kept from the start before 11/03
                last, proc, started = self.night_list.last, self.night_list.proc, self.night_list.started
                self.night_list.__init__(config, self.repo, self.data_dir, self.log_dir, self.night_list.runner)
                self.night_list.last, self.night_list.proc, self.night_list.started = last, proc, started
        elif self.night_list is not None and self.night_list.proc is None:
            self.night_list = None

    def _reconfigure_fast_gainers(self):
        """The gainer pickup follows the config (its gainer cut comes from extra_args); its timers are kept."""
        job = getattr(self, 'fast_gainers', None)
        if job is not None:
            last, proc, started = job.last, job.proc, job.started
            job.__init__(self.config, self.repo, self.log_dir, job.out_dir, job.runner)
            job.last, job.proc, job.started = last, proc, started

    def refresh_screener(self, reconfigure=True):
        """The primary screener (PROD sip_manager.cpp refresh_screener, 12/02: "use different screeners with only 1
        as the primary so we don't over tax the data feeds"; python/osa_screener/osa_screener.py writes the files):
        the production core's runs use the args of <data>/etc/osa_screeners/<primary>.json in place of the config's
        extra_args, re-read every tick (no restart). No primary.json: the config's extra_args. A bad primary keeps
        what the runs use now (the last good primary, or the config's extra_args), logged once. A dev core: never."""
        if self.production_root or not self.data_dir:
            return
        etc = os.path.join(self.data_dir, 'etc', 'osa_screeners')
        primary = os.path.join(etc, 'primary.json')
        want, name, err = list(self.config_extra), '', ''
        if os.path.exists(primary):
            p, err = _read_json_checked(primary)
            if err:
                pass
            elif not isinstance(p, dict) or not isinstance(p.get('primary'), str):
                err = f'{primary}: no "primary" name'
            else:
                name = p['primary']
                if not re.match(r'^[A-Za-z0-9_.-]{1,80}$', name) or name == 'primary':
                    err = f"{primary}: bad screener name '{name}'"
                else:
                    s, err = _read_json_checked(os.path.join(etc, name + '.json'))
                    if err:
                        pass
                    elif not isinstance(s, dict) or not isinstance(s.get('args'), list):
                        err = f'screener {name}: no "args" list'
                    elif not all(isinstance(a, str) for a in s['args']):
                        err = f'screener {name}: every arg must be a string'
                    else:
                        want = list(s['args'])
        if err:
            if err != self.screener_err:
                log.error("primary screener not used: %s (the runs keep %s)", err,
                          self.screener_name or 'the config extra_args')
            self.screener_err = err
            return
        self.screener_err = ''
        if name == self.screener_name and self.config.get('extra_args') == want:
            return
        log.info("screener for the SIP runs: %s, its options: %s", name or 'the config extra_args', json.dumps(want))
        self.screener_name = name
        self.config['extra_args'] = want
        if reconfigure:
            self._reconfigure_fast_gainers()

    def _apply_manifest(self, manifest):
        """A dev core's core.json changed: data_mode (shadow) and the agent apply now (run_mode needs a restart)."""
        self.shadow = manifest.get('data_mode') == 'shadow'
        on = bool((manifest.get('agent') or {}).get('enabled'))
        if on and self.agent is None:
            self.agent = AgentJobs.for_core(self.repo, self.log_dir)
        elif not on and self.agent is not None and not self.agent.busy(time.time()):
            self.agent = None

    def hot_reload_tick(self, now):
        for w in (self.config_watch, self.manifest_watch):
            if w is None:
                continue
            try:
                w.poll()
            except Exception:       # noqa: BLE001 - a reload problem never stops the manager
                log.exception("settings reload failed")
        self.params_tick()
        if self.off_watch is not None and self.off_watch.poll() == 'appeared' and not self.stop_requested:
            log.warning("managers.off appeared (%s): the core is turned off - stopping after the running run",
                        self.off_watch.path)
            self.view.draining = True
            self.stop_requested = {'deadline': now + 900}

    def params_tick(self):
        """The model's live rules (model_params.py: the core's params file): a changed file that loads asks for a run
        now (the planner's run request: after the running one, its windows respected); a bad one keeps the old rules
        and only logs. Each change is logged with the keys that changed (before -> after)."""
        try:
            from . import model_params
            path = model_params.params_file()
            try:
                stamp = (path.stat().st_mtime_ns, path.stat().st_size)
            except OSError:
                stamp = None
            last = getattr(self, '_params_stamp', 'unset')
            self._params_stamp = stamp
            if last == 'unset' or stamp == last:
                if last == 'unset':
                    self._params_last = model_params.read(path=path)['params']
                return
            rec = model_params.read(path=path)
            if rec['error']:
                log.warning("model params %s changed but refused (%s): no new run", path, rec['error'])
                return
            before = getattr(self, '_params_last', model_params.DEFAULTS)
            changed = {k: [before.get(k), v] for k, v in rec['params'].items() if before.get(k) != v}
            self._params_last = rec['params']
            if not changed:
                return
            log.info("model params changed (version %s): %s - a run now", rec['version'],
                     json.dumps(changed, default=str)[:600])
            if not (self.view.paused or self.view.draining):
                self.view.request = {'profile': 'auto', 'why': 'model params changed'}
        except Exception:       # noqa: BLE001 - never stops the manager
            log.exception("model params check failed")

    def snapshot_dir(self):
        return os.path.join(self.production_root, 'screeners', 'sip', 'reports', 'archive', 'inputs')

    def shadow_decision(self, now):
        """A shadow core's next step: a run on production's newest complete input snapshot it has not run yet
        (older ones it missed are skipped: only the newest list matters)."""
        v = self.view
        if v.paused or v.draining:
            return Decision('idle', 'paused' if v.paused else 'draining')
        if self.proc is not None:
            return Decision('wait', 'a shadow run is going')
        try:
            names = sorted(n for n in os.listdir(self.snapshot_dir())
                           if not n.startswith('.') and os.path.exists(os.path.join(self.snapshot_dir(), n, 'READY')))
        except OSError:
            names = []
        if not names or names[-1] <= self.shadowed:
            return Decision('idle', 'no new input snapshot from production')
        self.shadow_next = names[-1]
        return Decision('start', f"shadow of production's run {names[-1]}", profile=self.config['profile_order'][0],
                        kind='shadow')

    def production_busy(self, now):
        """Why a dev core's manager waits now ('' when it may start a run): production's SIP run holds its run
        lock, or a production anchor run (finish_before) is close (a shadow run, which makes no data calls,
        only waits for the lock). Always '' for the production core."""
        if not self.production_root:
            return ''
        if sip_lock_holder(self.production_root):
            return 'the production core is running'
        if self.shadow:
            return ''
        day = local_day(now)
        before, after = self.config['core_yield_before_min'] * 60, self.config['core_yield_after_min'] * 60
        for a in self.config['anchors']:
            if a.get('finish_before'):
                t = at_time(day, market_calendar.shift_hhmm(a['at'], market_calendar.close_minute(
                    day, market_calendar.merge(self.config.get('early_closes')))))
                if t - before <= now < t + after:
                    return f"the production core's {a['name']} run at {a['at']}"
        return ''

    def gate_allows(self, now):
        """May this node start a SIP run (the DRCM node gate, asked again once gate_check_sec old)?"""
        self.gate = ask_gate(self.gate, now, gate_command(self.config['gate'], self.repo), self.gate_runner,
                             self.config['gate_check_sec'], 'osa_sip_manager')
        return self.gate['ok']

    # -- life cycle -------------------------------------------------------------------------------
    def acquire(self):
        self.files.create()
        self.lock_handle = take_lock(self.files.lock)
        if self.lock_handle is None:
            return False
        beat(self.files)
        return True

    def serve(self):
        signal.signal(signal.SIGTERM, self._on_term)
        signal.signal(signal.SIGINT, self._on_term)
        signal.signal(signal.SIGHUP, lambda *_: self.reload())
        log.info("OSA SIP manager started, pid %d, state in %s", os.getpid(), self.files.root)
        while not self.exit:
            beat(self.files)
            try:
                self.tick(time.time())
            except Exception:   # the manager must keep going
                log.exception("manager tick failed")
            time.sleep(self.config['tick_sec'])
        if self.proc is not None:
            self.stop_run('the manager is stopping')
        self.write_state(time.time())
        # Tells the supervisor this was a requested stop (stop command or SIGTERM), not a crash
        try:
            with open(self.files.stopped, 'w') as handle:
                handle.write(f"{time.time():.0f}\n")
        except OSError:
            pass
        log.info("OSA SIP manager stopped")

    def _on_term(self, *_):
        self.exit = True

    def reload(self):
        try:
            if not self.config_explicit:
                self.config_path = self.files.config      # etc/ once the migration copied it
            self._apply_config(load_config(self.config_path))
            log.info("configuration reloaded from %s", self.config_path)
        except (OSError, ValueError) as error:
            log.error("configuration not reloaded: %s", error)

    # -- one step ---------------------------------------------------------------------------------
    def tick(self, now):
        self.read_commands(now)
        self.hot_reload_tick(now)
        self.refresh_screener()
        self.reap(now)
        self.follow_external()
        if self.stop_requested and (self.proc is None or now >= self.stop_requested['deadline']):
            if self.proc is not None:
                self.stop_run('stop requested (code update)')
            self.exit = True
            return
        if self.fast_gainers is not None:
            self.view.gainer_wake = self.fast_gainers.wake_time() if self.fast_gainers.cfg['enabled'] else 0.0
        d = self.shadow_decision(now) if self.shadow else self.planner.decide(now, self.view)
        self.decision = d
        if self.fast_gainers is not None and d.action == 'wait' and d.reason.startswith(WAKE_HELD):
            self.fast_gainers.note_held(now, d.reason[len(WAKE_HELD):])
        if d.action == 'stop':
            if self.proc is not None:
                self.stop_run(d.reason)
            elif self.view.running and self.view.running.get('external'):
                self.stop_external(d.reason)
            now = time.time()
            self.reap(now)
            d = self.planner.decide(now, self.view)   # the anchor run can start right away
            self.decision = d
        if self.agent is not None and not (self.view.paused or self.view.draining):
            try:        # the agent's decision points: never in the way of the core's own runs
                due = self.agent.due_scheduled(now)
                if due:
                    self.agent.launch(now, due[0], due[1], due[2])
                elif self.agent.own_trades and self.agent.due_trade_plan(now):
                    self.agent.launch_trade_plan(now)       # an ai_trader core: its own trade plan, not list reviews
                elif self.agent_review_pending and not self.agent.own_trades and self.agent.launch(now, 'pick_review'):
                    self.agent_review_pending = False
            except Exception:       # noqa: BLE001
                log.exception("agent: launch failed")
        if self.proc is None and not (self.view.paused or self.view.draining):
            self.gate_allows(now)       # kept fresh while idle, so an anchor run never waits for the gate
        if self.dev_cores is not None and not (self.view.paused or self.view.draining) and self.gate['ok']:
            try:        # a dev core problem never stops production's own runs
                self.dev_cores.tick(now, self.data_dir)
            except Exception:       # noqa: BLE001
                log.exception("dev cores: ensure failed")
        if self.night_list is not None and self.proc is None and not (self.view.paused or self.view.draining) \
                and self.gate['ok']:
            try:        # the overnight list: a short pass of its own, never during a SIP run
                self.night_list.tick(now, self.planner.active_day)
            except Exception:       # noqa: BLE001
                log.exception("night list: start failed")
        if self.fast_gainers is not None and self.proc is None and d.action != 'start' \
                and not (self.view.paused or self.view.draining) and self.gate['ok'] \
                and self.planner.active_day(local_day(now)):
            try:        # the 5 minute gainer pickup: a light pass of its own, never during a SIP run
                self.fast_gainers.tick(now, self.planner.in_window(now), self.view.last_ok_start)
            except Exception:       # noqa: BLE001
                log.exception("fast gainers: start failed")
        if getattr(self, 'daily_jobs', None) is not None and not (self.view.paused or self.view.draining) \
                and self.gate['ok']:
            try:        # the scoreboard and the bounce list, once a market day
                self.daily_jobs.tick(now, self.planner.active_day)
            except Exception:       # noqa: BLE001
                log.exception("daily jobs failed")
        if d.action == 'start' and self.proc is None:
            busy = self.production_busy(now)
            if not busy and not self.gate['ok']:
                busy = f"the node gate ({self.gate['reason']})"
            if busy:
                if self.yielding != busy:
                    log.info("no run now, giving way to %s", busy)
                self.yielding = busy
            else:
                self.yielding = ''
                self.launch(now, d)
        self.write_state(now)

    def read_commands(self, now):
        try:
            names = sorted(n for n in os.listdir(self.files.control) if n.endswith('.json') and n[0] != '.')
        except OSError:
            return
        for name in names:
            path = os.path.join(self.files.control, name)
            cmd = read_json(path, {}) or {}
            try:
                os.unlink(path)
            except OSError:
                pass
            c = cmd.get('cmd')
            log.info("command: %s", json.dumps(cmd, sort_keys=True))
            if c == 'run':
                self.view.request = {'profile': cmd.get('profile') or 'auto'}
            elif c == 'pause':
                self.view.paused = True
            elif c == 'resume':
                self.view.paused = False
                self.view.draining = False
            elif c == 'drain':
                self.view.draining = True
            elif c == 'stop-run':
                if self.proc is not None:
                    self.stop_run('stopped by hand')
            elif c == 'reload':
                self.reload()
            elif c == 'stop':
                self.view.draining = True
                self.stop_requested = {'deadline': now + float(cmd.get('wait') or 0)}

    def follow_external(self):
        """A SIP run the manager did not start (by hand, an old cron line) holds the run lock."""
        if self.proc is not None:
            return
        pid = sip_lock_holder(self.data_dir)
        if pid:
            if not (self.view.running and self.view.running.get('external')):
                log.info("another SIP run holds the run lock (pid %s); waiting for it", pid)
                self.view.running = {'start': time.time(), 'profile': '?', 'kind': 'external',
                                     'external': True, 'pid': pid}
        elif self.view.running and self.view.running.get('external'):
            log.info("the other SIP run (pid %s) is done", self.view.running.get('pid'))
            self.view.running = None
            self.view.last_end = time.time()

    # -- runs -------------------------------------------------------------------------------------
    def command(self, profile, more=()):
        script = self.config['run_script'].format(repo=self.repo)
        args = list(self.config['profiles'][profile]) + list(self.config.get('extra_args') or []) + list(more)
        # Source the keys loader in the child (automate/osa_keys.sh: the EPDB; a new key needs no manager restart).
        # The keys go through the environment only; argv holds just the loader's path.
        return ['bash', '-c', '[ -n "$1" ] && [ -f "$1" ] && . "$1"; shift; exec "$@"', 'osa_sip_run',
                self.auth_file or '', script] + args

    def launch(self, now, d):
        if d.profile not in self.config['profiles']:
            log.error("unknown profile %s, using %s", d.profile, self.config['profile_order'][0])
            d.profile = self.config['profile_order'][0]
        stamp = datetime.datetime.fromtimestamp(now).strftime('%Y%m%d_%H%M%S')
        os.makedirs(self.log_dir, exist_ok=True)
        out_path = os.path.join(self.log_dir, f"run_osa_sip_model_mgr_{stamp}.log")
        env = dict(os.environ, OSA_SIP_PROGRESS_FILE=self.files.progress)
        try:
            os.unlink(self.files.progress)
        except OSError:
            pass
        more = ()
        if d.kind == 'shadow' and self.shadow_next:
            more = ('--snapshot', os.path.join(self.snapshot_dir(), self.shadow_next))
            self.shadowed = self.shadow_next        # once, even if it fails: the next snapshot is the next try
        cmd = self.command(d.profile, more)
        with open(out_path, 'ab') as out:
            self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                         env=env, cwd=os.path.expanduser('~'), start_new_session=True)
        register_child(self.proc.pid, self.proc.pid, f"sip_run:{d.profile}")
        est = self.est.seconds(d.profile, now)
        self.run = {'pid': self.proc.pid, 'start': now, 'profile': d.profile, 'kind': d.kind,
                    'reason': d.reason, 'estimate': est, 'log': out_path, 'stages': {}, 'progress': {}}
        self.view.running = {'start': now, 'profile': d.profile, 'kind': d.kind}
        self.view.request = None
        if d.mark:
            self.view.marks[d.mark] = now
        if d.kind == 'gainer-wake':
            self.view.wake_starts = [t for t in self.view.wake_starts if now - t < 86400] + [now]
            if self.fast_gainers is not None:
                self.fast_gainers.note_started(now)
        log.info("started run pid %d: %s profile, %s (%s), expected %s, log %s", self.proc.pid, d.profile,
                 d.kind, d.reason, minutes(est), out_path)

    def follow_progress(self, now):
        p = read_json(self.files.progress)
        if not p or not self.run or p.get('time', 0) < self.run['start'] - 1:
            return
        stage = p.get('stage')
        if stage and stage not in self.run['stages']:
            self.run['stages'][stage] = round(p.get('time', now) - self.run['start'], 1)
        self.run['progress'] = p

    def reap(self, now):
        if self.proc is None:
            return
        self.follow_progress(now)
        rc = self.proc.poll()
        if rc is None:
            return
        self.finish(now, rc)

    def finish(self, now, rc, result=None):
        r = self.run
        if result is None:
            result = 'ok' if rc in (EXIT_OK, EXIT_PARTIAL) else 'busy' if rc == EXIT_BUSY else \
                'no_score' if rc == EXIT_NO_SCORE else 'failed'
        duration = now - r['start']
        record = {'start': r['start'], 'end': now, 'duration': round(duration, 1), 'profile': r['profile'],
                  'kind': r['kind'], 'reason': r['reason'], 'rc': rc, 'result': result,
                  'stages': r['stages'], 'estimate': round(r['estimate'], 1), 'log': r['log'],
                  # a run that ran into max_run_minutes still teaches the estimate that it is slow
                  'use_for_estimate': result == 'ok' or r.get('timeout', False),
                  'gainer_cut': gainer_cut(self.config, r['profile'])}
        append_history(self.files.history, record)
        self.est.add(record)
        self.view.running = None
        self.view.last_end, self.view.last_result = now, result
        if result in ('ok', 'no_score'):
            self.view.last_ok_start = r['start']        # the slot is done either way (no 2 minute retries)
        if result == 'ok' and self.agent is not None:
            self.agent_review_pending = True            # the agent reviews the new list
        self.no_score_streak = self.no_score_streak + 1 if result == 'no_score' else \
            0 if result == 'ok' else self.no_score_streak
        if result == 'no_score' and self.no_score_streak == NO_SCORE_ALERT_AFTER:
            self.alert(f"the SIP manager: {NO_SCORE_ALERT_AFTER} runs in a row scored no stock (nothing published; "
                       "check the bar and profile feeds)")
        log.info("run pid %d finished: %s (exit %s) after %s (expected %s)", r['pid'], result, rc,
                 minutes(duration), minutes(r['estimate']))
        self.proc = None
        self.run = None

    def stop_run(self, reason):
        """SIGINT the run's process group (Python releases the run lock), then SIGTERM, then SIGKILL."""
        proc = self.proc
        log.warning("stopping run pid %d: %s", proc.pid, reason)
        self.run['timeout'] = 'longer than' in reason
        grace = self.config['stop_grace_sec']
        for sig, wait in ((signal.SIGINT, grace), (signal.SIGTERM, 5), (signal.SIGKILL, 5)):
            try:
                os.killpg(proc.pid, sig)
            except OSError:
                pass
            deadline = time.time() + wait
            while time.time() < deadline and proc.poll() is None:
                time.sleep(0.2)
            if proc.poll() is not None:
                break
        try:   # nothing of the group may be left holding the run lock
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait()
        self.finish(time.time(), proc.returncode, 'stopped')

    def stop_external(self, reason):
        pid = self.view.running.get('pid')
        if not pid or pid < 0:
            return
        log.warning("stopping the other SIP run, pid %d: %s", pid, reason)
        grace = self.config['stop_grace_sec']
        for sig, wait in ((signal.SIGINT, grace), (signal.SIGTERM, 5), (signal.SIGKILL, 2)):
            try:
                os.kill(pid, sig)
            except OSError:
                break
            deadline = time.time() + wait
            while time.time() < deadline and alive(pid):
                time.sleep(0.2)
            if not alive(pid):
                break
        time.sleep(0.5)   # let the lock go with the process
        self.view.running = None
        self.view.last_end, self.view.last_result = time.time(), 'stopped'

    # -- state ------------------------------------------------------------------------------------
    def eta(self, now):
        r = self.run
        if not r:
            return None
        p = r.get('progress') or {}
        stage, done, total = p.get('stage'), p.get('done'), p.get('total')
        guess = r['start'] + r['estimate']
        if stage in ('analyze', 'bars') and done and total and stage in r['stages']:
            began = r['start'] + r['stages'][stage]
            rate = (p['time'] - began) / done
            nxt = 'bars' if stage == 'analyze' else 'timing'
            tail = self.est.tail(nxt, r['profile'])
            if tail is None:
                tail = 0.4 * r['estimate'] if stage == 'analyze' else 0.15 * r['estimate']
            return max(now, began + rate * total + tail)
        return max(now, guess)

    def write_state(self, now):
        d = self.decision
        state = {
            'pid': os.getpid(), 'started': self.started, 'updated': now, 'paused': self.view.paused,
            'draining': self.view.draining, 'marks': self.view.marks,
            'shadow': self.shadow, 'shadowed': self.shadowed, 'yielding': self.yielding, 'gate': self.gate,
            'agent_marks': self.agent.marks if self.agent is not None else {},
            'night_list_last': self.night_list.last if self.night_list is not None else 0,
            'fast_gainers_last': self.fast_gainers.last if self.fast_gainers is not None else 0,
            'wake_starts': self.view.wake_starts,
            'decision': {'action': d.action, 'reason': d.reason} if d else None,
            'estimates': {p: round(s, 1) for p, s in self.est.all(now).items()},
            'run': None, 'external': None, 'next': None,
        }
        if self.run:
            r = self.run
            state['run'] = {k: r[k] for k in ('pid', 'start', 'profile', 'kind', 'reason', 'estimate', 'log',
                                              'stages', 'progress')}
            state['run']['eta'] = self.eta(now)
        elif self.view.running and self.view.running.get('external'):
            state['external'] = self.view.running
        elif not self.shadow:
            t, nd = self.planner.next_start(now, self.view)
            if t:
                state['next'] = {'time': t, 'profile': nd.profile, 'kind': nd.kind, 'reason': nd.reason}
        last = read_history(self.files.history, 1)
        state['last'] = last[-1] if last else None
        try:
            write_json(self.files.state, state)
        except OSError as error:
            log.error("could not write %s: %s", self.files.state, error)


# ------------------------------------------------------------------------------------------------
# The supervisor: a small parent process that keeps the manager up
# ------------------------------------------------------------------------------------------------
class Supervisor:
    """
    `start` runs this parent, which runs the manager as its child and:
      - restarts it within seconds when it exits without being asked to (a crash, a kill); a manager
        that keeps crashing is restarted after 2, 4, 8 ... up to 60 s;
      - kills and restarts it when it hangs (its heartbeat is older than hang_sec);
      - exits when the manager stopped on request (`stop`, or SIGTERM to the manager);
      - on SIGTERM itself, stops the manager (SIGTERM, which stops its run) and exits.
    A manager that is already running without a supervisor (the supervisor was killed) is adopted:
    watched the same way, and replaced by a child of its own when it goes. The cron `ensure` check
    stays as the backstop for the supervisor itself.
    """

    name = 'SIP manager'    # in the log lines (the SIP trader manager reuses this supervisor)

    def __init__(self, files, config_path, foreground=False):
        self.files = files
        self.config_path = config_path
        self.foreground = foreground
        self.exit = False
        self.lock_handle = None

    def hang_sec(self):
        try:
            return load_config(self.config_path)['hang_sec']
        except (OSError, ValueError):
            return DEFAULT_CONFIG['hang_sec']

    def acquire(self):
        self.files.create()
        self.lock_handle = take_lock(self.files.sup_lock)
        return self.lock_handle is not None

    def spawn(self):
        pid = os.fork()
        if pid:
            return pid
        code = 1
        try:   # the child: the manager itself
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(sig, signal.SIG_DFL)
            self.lock_handle.close()   # the parent keeps the supervisor lock
            set_child_registry(children_registry(self.files))
            root = logging.getLogger()
            for handler in list(root.handlers):
                root.removeHandler(handler)
            manager = Manager(self.files, self.config_path)
            setup_logging(manager.log_dir, self.foreground)
            if manager.acquire():
                manager.serve()
                code = 0
            else:
                log.error("another SIP manager holds %s", self.files.lock)
        except BaseException:
            log.exception("the SIP manager failed")
        finally:
            logging.shutdown()
            os._exit(code)

    def serve(self, poll=1.0):
        signal.signal(signal.SIGTERM, self._on_term)
        signal.signal(signal.SIGINT, self._on_term)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        log.info("OSA %s supervisor started, pid %d", self.name, os.getpid())
        child = None        # our own manager process
        watched = None      # the manager we watch (our child or an adopted one) and when we first saw it
        since = 0.0
        killed = False      # we killed it (hung): restart even if it wrote the stop marker
        backoff = 0.0
        next_spawn = 0.0
        term_sent = None
        last_how = ''       # how our child ended (exit N / signal N), for the crash alert
        # 11/23/2026 (PROD mgr_core.cpp supervise): a manager waiting on the disk (a thread in state D) or a supervisor
        # that itself did not get to run for 5 s (the filesystem stalled for both) is not hung: up to
        # OSA_MANAGER_DISK_GRACE_SEC (600) more before the kill
        last_disk = 0.0
        disk_logged = False
        try:
            os.unlink(self.files.stopped)
        except OSError:
            pass
        while True:
            if child:
                try:
                    pid, status = os.waitpid(child, os.WNOHANG)
                except ChildProcessError:
                    pid, status = child, 0
                if pid:
                    how = (f"signal {os.WTERMSIG(status)}" if os.WIFSIGNALED(status)
                           else f"exit {os.WEXITSTATUS(status)}")
                    log.info("manager pid %d ended (%s)", child, how)
                    last_how = how
                    child = None
            now = time.time()
            pid = manager_pid(self.files)
            if self.exit:
                if not pid and not child:
                    break
                if term_sent is None:
                    log.info("supervisor stopping: stopping the manager pid %s", pid or child)
                    for target in {pid, child} - {None}:
                        try:
                            os.kill(target, signal.SIGTERM)
                        except OSError:
                            pass
                    term_sent = now
                elif now - term_sent > 60:
                    for target in {pid, child} - {None}:
                        try:
                            os.kill(target, signal.SIGKILL)
                        except OSError:
                            pass
                time.sleep(0.2)
                continue
            if pid:
                if watched != pid:
                    if child is None:
                        log.info("watching the running %s pid %d", self.name, pid)
                    watched, since = pid, now
                age = heartbeat_age(self.files)
                hang = self.hang_sec()
                if age is not None and age > hang / 2 and disk_wait(pid):
                    last_disk = now
                try:
                    disk_grace = float(os.environ.get('OSA_MANAGER_DISK_GRACE_SEC') or 600)
                except ValueError:
                    disk_grace = 600.0
                disk = (age is not None and age > hang and now - since > hang and now - last_disk < 15
                        and age <= hang + disk_grace)
                if disk and not disk_logged:
                    log.warning("manager pid %d: no heartbeat for %.0fs, but it waits on the disk (a thread in state D, "
                                "or this supervisor was held up too): not killed, up to %.0fs more", pid, age, disk_grace)
                    disk_logged = True
                elif disk_logged and age is not None and age < hang:
                    log.info("manager pid %d: the heartbeat is back after the disk wait", pid)
                    disk_logged = False
                if not disk and age is not None and age > hang and now - since > hang:
                    disk_logged = False
                    log.error("manager pid %d is hung (no heartbeat for %.0fs): killing and restarting it", pid, age)
                    killed = True
                    kill_hung(pid, self.files)
                    kill_orphans(children_registry(self.files))     # its children too, before a new manager starts
                    record_bad_exit(self.files, 'hung', now)
                    alert_trouble(self.files, f"the {self.name} was hung (no heartbeat for {age:.0f}s): killed and "
                                  f"restarted", now=now)
                    beat(self.files)    # the supervisor is restarting it: cron ensure must not take that for a second hang
                    continue
            elif watched is not None and not child:
                if os.path.exists(self.files.stopped) and not killed:
                    log.info("the manager stopped on request; the supervisor exits")
                    break
                lived = now - since
                # the dead manager's children (a crash leaves a SIP run, a trader command, osa_ingest ... running,
                # holding their locks): stopped before a new manager starts their twins. A manager that stopped on
                # request stopped its own (the registry then names no live process).
                if not os.path.exists(self.files.stopped) or killed:
                    kill_orphans(children_registry(self.files))
                if not killed:
                    n = record_bad_exit(self.files, last_how or 'gone', now)
                    if n >= 2:
                        alert_trouble(self.files, f"the {self.name} exited {n} times in "
                                      f"{_env_num('OSA_MANAGER_BAD_EXIT_MIN', 10):.0f} min (last: "
                                      f"{last_how or 'gone'}): restarting it", now=now)
                last_how = ''
                backoff = 2.0 if lived > 120 or backoff == 0 else min(backoff * 2, 60.0)
                log.warning("manager pid %d is gone after %s (%s); restarting it in %.0fs", watched,
                            minutes(lived), 'killed as hung' if killed else 'crashed or killed', backoff)
                watched, killed = None, False
                next_spawn = now + backoff
            if not pid and not child and watched is None and now >= next_spawn:
                try:
                    os.unlink(self.files.stopped)
                except OSError:
                    pass
                child = self.spawn()
                watched, since = child, now
                beat(self.files)        # a fresh heartbeat for the new manager's start (lock wait, settings)
                log.info("started the %s, pid %d", self.name, child)
            slept = time.time()
            time.sleep(poll)
            if time.time() - slept > 5:
                last_disk = time.time()         # a 1 s sleep took 5 s or more: the box stalled
        log.info("OSA %s supervisor stopped", self.name)

    def _on_term(self, *_):
        self.exit = True


# ------------------------------------------------------------------------------------------------
# Command line
# ------------------------------------------------------------------------------------------------
def describe_status(state, running_pid, now=None):
    now = now or time.time()
    lines = []
    if not running_pid:
        lines.append("Manager: NOT RUNNING")
    else:
        flags = ' PAUSED' if state.get('paused') else ''
        flags += ' DRAINING' if state.get('draining') else ''
        lines.append(f"Manager: running, pid {running_pid}, since {datetime.datetime.fromtimestamp(state.get('started', now)):%m/%d %H:%M}{flags}")
    r = state.get('run')
    if r and running_pid:
        p = r.get('progress') or {}
        prog = p.get('stage', 'start')
        if p.get('total'):
            prog += f" {p.get('done', 0)}/{p['total']}"
        if p.get('ticker'):
            prog += f" ({p['ticker']})"
        eta = r.get('eta')
        lines.append(f"Run:     pid {r['pid']}, {r['profile']} profile, {r['kind']} ({r['reason']})")
        lines.append(f"         started {hms(r['start'])}, up {minutes(now - r['start'])}, stage {prog}")
        lines.append(f"         expected {minutes(r['estimate'])}, ETA {hms(eta)}" +
                     (f" (in {minutes(max(0, eta - now))})" if eta else ''))
        lines.append(f"         log {r['log']}")
    elif state.get('external') and running_pid:
        e = state['external']
        lines.append(f"Run:     another SIP run (not started by the manager), pid {e.get('pid')}, seen since {hms(e.get('start'))}")
    else:
        lines.append("Run:     none")
    n = state.get('next')
    if n and running_pid:
        lines.append(f"Next:    {hms(n['time'])} {n['profile']} profile, {n['kind']} ({n['reason']})")
    d = state.get('decision')
    if d and running_pid:
        lines.append(f"Now:     {d['action']} - {d['reason']}")
    gate = state.get('gate') or {}
    if running_pid and not gate.get('ok', True):
        lines.append(f"Gate:    NO RUNS ON THIS NODE: {gate.get('reason')} "
                     f"(asked {hms(gate['checked']) if gate.get('checked') else '?'})")
    est = state.get('estimates') or {}
    if est:
        lines.append("Expected run time: " + ', '.join(f"{p} {minutes(s)}" for p, s in
                                                     sorted(est.items(), key=lambda x: -x[1])))
    last = state.get('last')
    if last:
        lines.append(f"Last run: {datetime.datetime.fromtimestamp(last['start']):%m/%d %H:%M:%S}-{hms(last['end'])}"
                     f" {last['profile']} {last['kind']}: {last['result']} (exit {last['rc']}), {minutes(last['duration'])}")
    return '\n'.join(lines)


def setup_logging(log_dir, foreground):
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter('%(asctime)s %(levelname)-7s %(message)s', '%Y-%m-%d %H:%M:%S')
    os.makedirs(log_dir, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(os.path.join(log_dir, 'osa_sip_manager.log'),
                                                   maxBytes=5 * 1024 * 1024, backupCount=5)
    handler.setFormatter(fmt)
    root.addHandler(handler)
    if foreground:
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)


def log_dir_from_env():
    return os.environ.get('OSAlogs') or os.path.join(os.environ.get('OSA_DATA') or
                                                     os.path.expanduser('~/osa_data'), 'logs')


def daemonize():
    """Classic double fork: detach from the terminal and from cron's process (no root needed)."""
    if os.fork() > 0:
        return False
    os.setsid()
    if os.fork() > 0:
        os._exit(0)
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(devnull, fd)
    os.chdir(os.path.expanduser('~'))
    return True


def build_parser():
    p = argparse.ArgumentParser(prog='osa_sip_manager', description='OSA SIP process manager')
    p.add_argument('--dir', default=None, help='State folder (default $OSA_SIP_MANAGER_DIR or $OSAvar/osa_sip_manager)')
    p.add_argument('--config', default=None, help='Config JSON (default <dir>/config.json)')
    p.add_argument('--core', default=None, help='SIP core whose runs it manages (default: $OSA_CORE, else the '
                                                'production core); a dev core keeps its state in cores/<name>/var')
    sub = p.add_subparsers(dest='command')
    s = sub.add_parser('start', help='Start the manager in the background')
    s.add_argument('--foreground', action='store_true', help='Stay in the foreground (log to the console too)')
    s.add_argument('--no-supervisor', action='store_true',
                   help='Run the manager alone, without the supervisor that restarts it (debugging)')
    sub.add_parser('ensure', help='Process check for cron: start the supervisor and manager if they are not '
                                  'running, restart them if the manager is hung and nothing fixed it')
    s = sub.add_parser('stop', help='Stop the manager: no new runs, the current one gets --wait seconds')
    s.add_argument('--wait', type=float, default=0, help='Seconds to let the current run finish (default 0)')
    s = sub.add_parser('status', help='What the manager and the current run are doing')
    s.add_argument('--json', action='store_true')
    s = sub.add_parser('run', help='Start a run now (when the current one is done)')
    s.add_argument('profile', nargs='?', default='auto', help='full, fast, slim or auto (default: what fits)')
    sub.add_parser('pause', help='No new runs until resume (a running run finishes)')
    sub.add_parser('resume', help='Undo pause')
    sub.add_parser('drain', help='No new runs until resume or stop (used by osa_update.sh)')
    sub.add_parser('stop-run', help='Stop the current run now')
    sub.add_parser('reload', help='Re-read the config file')
    sub.add_parser('config', help='Print the configuration in effect (JSON)')
    s = sub.add_parser('history', help='The last finished runs')
    s.add_argument('-n', type=int, default=20)
    s = sub.add_parser('plan', help="Simulate a day's schedule with the current run-time estimates")
    s.add_argument('--date', default=None, help='YYYY-MM-DD (default today)')
    s.add_argument('--minutes', default='', help='Fixed run times, e.g. full=8,fast=5,slim=3')
    s.add_argument('--slow', default='', help='Runs starting in a time range take longer, e.g. 05:00-05:30=36')
    return p


def main(argv=None):
    # 12/11 D3: the AI agents' keys out of this process's environment before any child starts (ai_keys.py); only the
    # agent jobs that need one get it
    ai_keys.take()
    if 'TZ' not in os.environ:
        os.environ['TZ'] = 'America/New_York'
    if hasattr(time, 'tzset'):
        time.tzset()
    args = build_parser().parse_args(argv)
    try:
        registry.activate(args.core)    # a dev core: OSA_DATA, OSAvar ... (and every run's) point at its root
    except registry.CoreError as error:
        print(f"ERROR - {error}")
        return 64
    files = Files(args.dir or default_root())
    config_path = args.config or files.config
    cmd = args.command or 'status'
    pid = manager_pid(files)

    if cmd in ('start', 'ensure'):
        sup = supervisor_pid(files)
        age = heartbeat_age(files)
        try:
            hang = load_config(config_path)['hang_sec']
        except (OSError, ValueError) as error:
            print(f"ERROR - bad config {config_path}: {error}")
            return 1
        stale = age is not None and age > hang
        grace = load_config(config_path)['supervisor_grace_sec']
        hung_alert = ''
        if cmd == 'ensure' and ((sup and stale and age > hang + grace) or (not sup and pid and stale)):
            # Hung, and no supervisor fixed it in time: kill what is there and start fresh
            setup_logging(log_dir_from_env(), False)
            log.error("process check: no manager heartbeat for %.0fs (supervisor %s, manager %s); restarting",
                      age, sup or '-', pid or '-')
            print(f"The SIP manager is hung (no heartbeat for {age:.0f}s) - restarting it")
            if sup:
                try:
                    os.kill(sup, signal.SIGKILL)
                except OSError:
                    pass
            if pid and not kill_hung(pid, files):
                print(f"ERROR - could not stop the hung SIP manager (pid {pid})")
                return 1
            hung_alert = restart_hung_cleanup(files, 'SIP manager', age)
            logging.getLogger().handlers.clear()
            sup = pid = None
        if sup or (pid and getattr(args, 'no_supervisor', False)):
            if cmd == 'start':
                print(f"The SIP manager is already running (supervisor {sup or '-'}, manager {pid or '-'})")
            return 0
        if fcntl is None:
            print("ERROR - the SIP manager needs a Unix system (fcntl)")
            return 1
        foreground = cmd == 'start' and args.foreground
        alone = cmd == 'start' and args.no_supervisor
        if not foreground and not daemonize():
            for _ in range(50):   # the parent waits until the daemon is up
                time.sleep(0.1)
                pid = manager_pid(files)
                if pid and (alone or supervisor_pid(files)):
                    break
            ok = bool(pid)
            ensure_alert(files, hung_alert)
            if cmd == 'start':
                print(f"Started the SIP manager, pid {pid}" + ('' if alone else f", supervisor {supervisor_pid(files)}")
                      if ok else "ERROR - the SIP manager did not start (see its log)")
            return 0 if ok else 1
        if alone:
            manager = Manager(files, config_path)
            setup_logging(manager.log_dir, foreground)
            if not manager.acquire():
                log.error("another SIP manager is running")
                return 1
            manager.serve()
            return 0
        setup_logging(log_dir_from_env(), foreground)
        supervisor = Supervisor(files, config_path, foreground)
        if not supervisor.acquire():
            log.error("another SIP supervisor is running")
            return 1
        supervisor.serve()
        return 0

    if cmd == 'stop':
        sup = supervisor_pid(files)
        if not pid and not sup:
            print("The SIP manager is not running")
            return 0
        send(files, 'stop', wait=args.wait)

        def up():
            return manager_pid(files) or supervisor_pid(files)
        deadline = time.time() + args.wait + 60
        while time.time() < deadline and up():
            time.sleep(0.5)
        for target in (supervisor_pid(files), manager_pid(files)):
            if target:
                os.kill(target, signal.SIGTERM)
        for _ in range(60):
            if not up():
                break
            time.sleep(0.5)
        if up():
            print(f"ERROR - the SIP manager did not stop (supervisor {supervisor_pid(files)}, "
                  f"manager {manager_pid(files)})")
            return 1
        line = stopped_children_line(files, 'SIP manager')
        if line:
            print(line)
        print("Stopped the SIP manager")
        return 0

    if cmd == 'status':
        state = read_json(files.state, {}) or {}
        sup = supervisor_pid(files)
        if args.json:
            state['manager_running'] = bool(pid)
            state['supervisor_pid'] = sup
            print(json.dumps(state, indent=1, sort_keys=True))
        else:
            print(describe_status(state, pid))
            if sup:
                print(f"Supervisor: pid {sup} (restarts the manager if it crashes or hangs)")
            elif pid:
                print("Supervisor: NOT RUNNING (the cron 'ensure' check starts one)")
            else:
                print("Supervisor: not running")
            age = heartbeat_age(files)
            if pid and age is not None and age > load_config(config_path)['hang_sec']:
                print(f"WARNING: no heartbeat for {age:.0f}s - the manager looks hung "
                      f"(the cron 'ensure' check restarts it)")
        return 0 if pid or sup else 3

    if cmd in ('run', 'pause', 'resume', 'drain', 'stop-run', 'reload'):
        if not pid and not supervisor_pid(files):
            print("ERROR - the SIP manager is not running (start it with: osa_sip_manager.sh start)")
            return 1
        if cmd == 'run':
            config = load_config(config_path)
            if args.profile != 'auto' and args.profile not in config['profiles']:
                print(f"ERROR - unknown profile {args.profile} (one of: auto, {', '.join(config['profile_order'])})")
                return 64
            send(files, 'run', profile=args.profile)
        else:
            send(files, cmd)
        print(f"Sent '{cmd}' to the SIP manager (pid {pid or 'restarting'})")
        return 0

    if cmd == 'config':
        print(json.dumps(load_config(config_path), indent=1))
        return 0

    if cmd == 'history':
        for h in read_history(files.history, args.n):
            print(f"{datetime.datetime.fromtimestamp(h['start']):%m/%d %H:%M:%S}-{hms(h['end'])} "
                  f"{minutes(h['duration']):>9} {h['profile']:<5} {h['kind']:<20} {h['result']} (exit {h['rc']})")
        return 0

    if cmd == 'plan':
        config = load_config(config_path)
        day = datetime.datetime.strptime(args.date, '%Y-%m-%d').date() if args.date else datetime.date.today()
        history = read_history(files.history)
        est = Estimator(config, history)
        fixed = dict(kv.split('=') for kv in args.minutes.split(',') if kv)
        slow = []
        for item in (s for s in args.slow.split(',') if s):
            span, mins = item.split('=')
            a, b = span.split('-')
            slow.append((a, b, float(mins)))

        def duration(start, profile):
            for a, b, mins in slow:
                if at_time(day, a) <= start < at_time(day, b):
                    return mins * 60
            if profile in fixed:
                return float(fixed[profile]) * 60
            return est.seconds(profile, start)
        # stepped like the real loop (tick_sec), so a one-tick window such as the pre-open start shows as it will run
        runs = simulate(config, day, duration, history, step=config['tick_sec'])
        print(f"Simulated SIP schedule for {day} ({len(runs)} runs):")
        print(format_runs(runs))
        return 0
    return 64


if __name__ == '__main__':
    sys.exit(main())
