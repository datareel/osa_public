# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP process checker: did the SIP processing of a day run the way the schedule says it should?

Reads what the SIP jobs leave behind and checks it against the schedule:

  - the SIP process manager (osa_sip/manager.py): its history.jsonl (one line per run), its config
    (cadence windows, the 9:30 / 16:00 / 20:00 anchor runs, the pre-open / pre-close runs, the
    profiles), its log, and whether it and its supervisor are up;
  - every SIP run's own log ($OSAlogs/run_osa_sip_model_mgr_<stamp>.log, or the gzipped copy that
    osa_log_rotate.sh moves to $OSAlogs/archive/<YYYYmmdd>/): the Finviz Elite universe, the gainers
    screen of the right session phase, the number of stocks analyzed against the run's profile
    (--candidates, --daytrade-gainers), tracebacks, errors, rate limits, the website upload;
  - the SIP jobs that stay on cron (the crontab, osa_sip_validate.sh at 5:32, the quote poller, the
    SIP trader's 15:55 / 19:50 flatten);
  - SIP archiving: each good run's archived report set under screeners/sip/reports/archive, the
    pipeline's keep-runs pruning into archive/history, the website update stamp, osa_archive.sh
    (20:30, archive and log purge) and the free disk space;
  - log rotation and purging (osa_log_rotate.sh rotate at 01:10, purge at 01:40), the size of the
    rotating logs and per-run logs that outlived the retention window.

Every check is one row: date, time, category, check, status, detail. Status is one of
  PASS       the check passed                                     (green)
  FAIL       the schedule or a requirement was not met            (red, bold)
  ERROR      a processing error (a failed run, a traceback ...)   (red)
  WARN       worth a look, the data was still produced            (yellow)
  NO IMPACT  something went wrong but was recovered (a retried upload, a ticker skipped) (blue)
  INFO       facts (counts, sizes) and checks that are not due yet (blue)

Writes, under --out (default $OSAproc/admin/osa_process_checking/sip):
  sip_process_check_<YYYYmmdd>.csv   the check rows, by time
  sip_process_runs_<YYYYmmdd>.csv    one row per SIP run (start, end, profile, kind, result ...)
  sip_process_check_<YYYYmmdd>.txt   the terminal report without colors
  sip_process_check_<YYYYmmdd>.png   timeline of the runs and jobs, run times, status per category
  sip_process_check_index.json       the checked days, newest first (read by the website)

Standard library only (Python 3.6+, RHEL 8-10) except the PNG, which needs matplotlib (the OSA
Python, OSA_PYTHON); without it the PNG is skipped with an INFO row. Run it through
automate/osa_sip_process_check.sh, which sets up the OSA environment.
"""

import argparse
import csv
import collections
import datetime
import glob
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import time

from . import manager as mgr
from . import trader_names     # the trader wrappers' names (old and new) in crontab lines
from .news_paths import news_tree_of_data

PASS, FAIL, ERROR, WARN, NOIMPACT, INFO = 'PASS', 'FAIL', 'ERROR', 'WARN', 'NO IMPACT', 'INFO'
STATUSES = (FAIL, ERROR, WARN, NOIMPACT, INFO, PASS)
SEVERITY = {PASS: 0, INFO: 0, NOIMPACT: 1, WARN: 2, ERROR: 3, FAIL: 4}
ANSI = {PASS: '\033[32m', FAIL: '\033[1;31m', ERROR: '\033[31m', WARN: '\033[33m', NOIMPACT: '\033[34m',
        INFO: '\033[34m'}
BOLD, RESET = '\033[1m', '\033[0m'
CATEGORIES = ('manager', 'schedule', 'runs', 'run log', 'cron', 'news', 'archive', 'logs')

# osa_sip/config.py Settings defaults (not imported: config.py needs Python 3.7+) and the
# --keep-runs that automate/run_osa_sip_model.sh passes
DEFAULT_CANDIDATES = 50
DEFAULT_GAINERS = 40         # = config.Settings.daytrade_gainers (tests/test_fast_gainers.py checks)
DEFAULT_KEEP_RUNS = 60

# Cron jobs checked, with the time they run when the crontab cannot be read (past days)
CRON_JOBS = {
    'validate': {'script': 'osa_sip_validate.sh', 'at': '05:32', 'weekdays': True, 'log': 'osa_sip_validate_'},
    'archive': {'script': 'osa_archive.sh', 'at': '20:30', 'weekdays': False, 'log': 'osa_archive_'},
    'log rotate': {'script': 'osa_log_rotate.sh', 'at': '01:10', 'weekdays': False, 'log': 'osa_log_rotate_',
                   'arg': 'rotate'},
    'log purge': {'script': 'osa_log_rotate.sh', 'at': '01:40', 'weekdays': False, 'log': 'osa_log_purge_',
                  'arg': 'purge'},
}
STAMP_RE = re.compile(r'_(\d{8})_(\d{6})\.')


# ------------------------------------------------------------------------------------------------
# Small helpers
# ------------------------------------------------------------------------------------------------
def hm(ts):
    return datetime.datetime.fromtimestamp(ts).strftime('%H:%M:%S') if ts else ''


def mins(sec):
    return f"{sec / 60:.1f} min"


def stamp_time(name):
    """Unix time of the _YYYYmmdd_HHMMSS stamp in a file name, or None."""
    m = STAMP_RE.search(os.path.basename(name))
    if not m:
        return None
    try:
        return time.mktime(datetime.datetime.strptime(m.group(1) + m.group(2), '%Y%m%d%H%M%S').timetuple())
    except ValueError:
        return None


def read_text(path):
    """Text of a log, gzipped or not ('' when it cannot be read)."""
    try:
        if path.endswith('.gz'):
            with gzip.open(path, 'rt', encoding='utf-8', errors='replace') as handle:
                return handle.read()
        with open(path, encoding='utf-8', errors='replace') as handle:
            return handle.read()
    except (OSError, EOFError):
        return ''


def human_bytes(n):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return f"{n:.0f} {unit}" if unit == 'B' else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} TB"


def tree_size(path):
    total, count = 0, 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
                count += 1
            except OSError:
                pass
    return total, count


def cron_field_has(field, value):
    """True when a simple cron field (*, N, N-M, lists, */S, N-M/S) includes value."""
    for part in field.split(','):
        step = 1
        if '/' in part:
            part, s = part.split('/', 1)
            step = int(s) if s.isdigit() else 1
        if part == '*':
            lo, hi = 0, 59
        elif '-' in part:
            a, b = part.split('-', 1)
            if not (a.isdigit() and b.isdigit()):
                continue
            lo, hi = int(a), int(b)
        elif part.isdigit():
            lo = hi = int(part)
            if step > 1:
                hi = 59
        else:
            continue
        if lo <= value <= hi and (value - lo) % step == 0:
            return True
    return False


class Checker:
    """Checks one day. rows: the check rows; runs: the SIP runs of the day (history records)."""

    def __init__(self, day, now, data_dir, logs_dir, manager_dir, repo, config, crontab, log_keep_days,
                 is_today):
        self.day = day
        self.now = now
        self.data_dir = data_dir
        self.logs = logs_dir
        self.files = mgr.Files(manager_dir)
        self.repo = repo
        self.config = config
        self.crontab = crontab        # active crontab lines (None: could not be read)
        self.log_keep_days = log_keep_days
        self.is_today = is_today
        self.day_start = mgr.at_time(day, '00:00')
        self.day_end = mgr.at_time(day + datetime.timedelta(days=1), '00:00')
        self.active = day.weekday() in config['days'] and day.isoformat() not in config['holidays']
        self.rows = []
        self.runs = []
        self.history = mgr.read_history(self.files.history, 5000)
        self.est = mgr.Estimator(config, [h for h in self.history if h.get('start', 0) < self.day_start])

    # -- rows -------------------------------------------------------------------------------------
    def add(self, category, check, status, detail, ts=None):
        self.rows.append({'date': self.day.isoformat(), 'time': hm(ts) if ts else '', 'category': category,
                          'check': check, 'status': status, 'detail': detail, '_ts': ts or 0})

    def due(self, ts, grace=0):
        """True when ts (+ grace seconds) has passed."""
        return self.now >= ts + grace

    def at(self, hhmm):
        """HH:MM on the checked day; on an early close day (market_calendar.py) the close-keyed times move like the
        managers' and the cron twins' (16:00 -> 13:00, 15:55 -> 12:55, 16:35 -> 13:35, 20:00 -> 17:00)."""
        from . import market_calendar
        close = market_calendar.close_minute(self.day, market_calendar.merge((self.config or {}).get('early_closes')))
        return mgr.at_time(self.day, market_calendar.shift_hhmm(hhmm, close))

    # -- logs -------------------------------------------------------------------------------------
    def find_log(self, path):
        """The path of a per-run log: where it was written, or rotated to archive/<YYYYmmdd>/(.gz)."""
        if path and os.path.exists(path):
            return path
        if not path:
            return None
        base = os.path.basename(path)
        t = stamp_time(base)
        folders = [datetime.datetime.fromtimestamp(t).strftime('%Y%m%d')] if t else []
        for folder in folders + ['*']:
            for cand in (base + '.gz', base):
                hits = sorted(glob.glob(os.path.join(self.logs, 'archive', folder, cand)))
                if hits:
                    return hits[-1]
        return None

    def day_logs(self, prefix):
        """[(time, path)] of the <prefix><YYYYmmdd>_<HHMMSS>.log files of the day, live or rotated."""
        d = self.day.strftime('%Y%m%d')
        found = {}
        for pattern in (os.path.join(self.logs, f'{prefix}{d}_*.log'),
                        os.path.join(self.logs, 'archive', '*', f'{prefix}{d}_*.log'),
                        os.path.join(self.logs, 'archive', '*', f'{prefix}{d}_*.log.gz')):
            for p in glob.glob(pattern):
                key = os.path.basename(p).replace('.gz', '')
                found.setdefault(key, p)
        out = []
        for p in found.values():
            t = stamp_time(p)
            if t is not None and t <= self.now:
                out.append((t, p))
        return sorted(out)

    # -- the checks -------------------------------------------------------------------------------
    def run_all(self):
        self.load_runs()
        if self.is_today:
            self.check_manager_process()
            self.check_crontab()
            if os.environ.get('OSA_PROC_CHECK_KEYS', '1') != '0':
                self.check_keys()
        self.check_manager_log()
        if self.active:
            self.check_anchors()
            self.check_cadence()
            self.check_coverage()
        else:
            what = 'a market holiday' if self.day.isoformat() in self.config['holidays'] else 'a weekend day'
            if self.runs:
                self.add('schedule', 'trading day', WARN,
                         f"{self.day:%A} is {what} in the manager config, yet {len(self.runs)} SIP run(s) ran")
            else:
                self.add('schedule', 'trading day', INFO, f"{self.day:%A} is {what}: no SIP runs expected, none ran")
        self.check_runs()
        self.check_publish()
        if self.is_today:
            self.check_finviz()
            self.check_feed_health()
            self.check_scheduled_steps()
            self.check_premarket_ready()
        self.check_run_logs()
        self.check_cron_jobs()
        self.check_archive()
        self.check_public_lists()
        self.check_logs()
        self.rows.sort(key=lambda r: (r['_ts'] == 0, r['_ts'], CATEGORIES.index(r['category'])
                                      if r['category'] in CATEGORIES else 99))
        return self

    def load_runs(self):
        end = min(self.day_end, self.now + 1)
        self.runs = sorted((h for h in self.history if self.day_start <= h.get('start', 0) < end),
                           key=lambda h: h['start'])
        if self.is_today:
            state = mgr.read_json(self.files.state) or {}
            r = state.get('run')
            if r and mgr.manager_pid(self.files) and r.get('start', 0) >= self.day_start:
                self.runs.append({'start': r['start'], 'end': None, 'duration': self.now - r['start'],
                                  'profile': r.get('profile'), 'kind': r.get('kind'), 'reason': r.get('reason'),
                                  'rc': None, 'result': 'running', 'estimate': r.get('estimate'),
                                  'log': r.get('log'), 'stages': r.get('stages') or {}})

    # manager --------------------------------------------------------------------------------------
    def check_keys(self):
        """The API keys load from the secrets database (automate/osa_keys.sh) in a clean, cron-like environment:
        names only, never values (keys_check.py). A failure here shows before the first run that needs the key."""
        try:
            from osa_sip import keys_check
        except ImportError:
            import keys_check                       # noqa: F401 - run from the package folder
        for ok, name, detail in keys_check.check(self.repo):
            self.add('manager', name, PASS if ok else FAIL, detail, self.now)

    def check_manager_process(self):
        pid = mgr.manager_pid(self.files)
        sup = mgr.supervisor_pid(self.files)
        state = mgr.read_json(self.files.state) or {}
        if pid:
            age = mgr.heartbeat_age(self.files)
            if age is not None and age > self.config['hang_sec']:
                self.add('manager', 'manager process', FAIL,
                         f"manager pid {pid} is running but its heartbeat is {age:.0f} s old (hang_sec "
                         f"{self.config['hang_sec']}): it is hung", self.now)
            else:
                self.add('manager', 'manager process', PASS,
                         f"manager pid {pid} running, heartbeat {age:.0f} s ago" if age is not None
                         else f"manager pid {pid} running", self.now)
        elif self.active:
            self.add('manager', 'manager process', FAIL,
                     "the SIP process manager is NOT running: no SIP runs start until the every-minute "
                     "'osa_sip_manager.sh ensure' cron line (or osa_sip_manager.sh start) brings it back", self.now)
        else:
            self.add('manager', 'manager process', WARN, "the SIP process manager is not running", self.now)
        if sup:
            self.add('manager', 'supervisor process', PASS, f"supervisor pid {sup} running", self.now)
        else:
            self.add('manager', 'supervisor process', WARN if pid else FAIL,
                     "the supervisor is not running: a crashed or hung manager is restarted only by the "
                     "every-minute cron 'ensure' line", self.now)
        if pid and state.get('paused'):
            self.add('manager', 'paused', WARN, "the manager is PAUSED: no new SIP runs start until "
                     "osa_sip_manager.sh resume", self.now)
        if pid and state.get('draining'):
            self.add('manager', 'draining', WARN, "the manager is draining for a code update (osa_update.sh)",
                     self.now)

    def check_manager_log(self):
        d = self.day.isoformat()
        paths = sorted(glob.glob(os.path.join(self.logs, 'osa_sip_manager.log*')) +
                       glob.glob(os.path.join(self.logs, 'archive', '*', 'osa_sip_manager.log*')))
        if not paths:
            self.add('manager', 'manager log', WARN if self.active else INFO,
                     f"no osa_sip_manager.log in {self.logs}")
            return
        errors, warnings, restarts, starts = [], [], [], []
        seen = set()
        for p in paths:
            for line in read_text(p).splitlines():
                if not line.startswith(d) or line in seen:
                    continue
                seen.add(line)
                try:
                    ts = time.mktime(datetime.datetime.strptime(line[:19], '%Y-%m-%d %H:%M:%S').timetuple())
                except ValueError:
                    continue
                level = line[20:27].strip()
                msg = line[28:]
                if 'is hung' in msg or 'is gone after' in msg:
                    restarts.append((ts, msg))
                elif msg.startswith('started the SIP manager') or msg.startswith('OSA SIP manager started'):
                    starts.append(ts)
                elif level in ('ERROR', 'CRITICAL'):
                    errors.append((ts, msg))
                elif level == 'WARNING':
                    warnings.append((ts, msg))
        for ts, msg in restarts:
            self.add('manager', 'manager restart', WARN, f"supervisor: {msg}", ts)
        for ts, msg in errors[:20]:
            self.add('manager', 'manager log error', ERROR, msg[:300], ts)
        if len(errors) > 20:
            self.add('manager', 'manager log error', ERROR, f"... and {len(errors) - 20} more ERROR lines")
        for ts, msg in warnings[:10]:
            self.add('manager', 'manager log warning', WARN, msg[:300], ts)
        if not errors and not restarts:
            self.add('manager', 'manager log', PASS,
                     f"no errors, crashes or hangs logged by the manager on {d}"
                     + (f" ({len(starts)} start(s))" if starts else ''))

    def check_crontab(self):
        if self.crontab is None:
            self.add('cron', 'crontab', WARN, "could not read the crontab (crontab -l)", self.now)
            return
        lines = self.crontab
        ensure = [l for l in lines if 'osa_sip_manager.sh' in l and 'ensure' in l]
        every_minute = [l for l in ensure if l.split()[:5] == ['*'] * 5]
        boot = [l for l in ensure if l.startswith('@reboot')]
        if every_minute:
            self.add('cron', 'manager process check line', PASS,
                     "'* * * * * osa_sip_manager.sh ensure' is installed (the every-minute backstop)", self.now)
        else:
            self.add('cron', 'manager process check line', FAIL,
                     "the every-minute 'osa_sip_manager.sh ensure' line is not in the crontab: a stopped manager "
                     "is never brought back. Merge automate/osa_models_prod2.crontab with osa_update.sh", self.now)
        if not boot:
            self.add('cron', 'manager boot line', WARN, "no '@reboot osa_sip_manager.sh ensure' line: after a "
                     "reboot the manager waits for the every-minute line", self.now)
        old = [l for l in lines if 'run_osa_sip_model.sh' in l]
        if old:
            self.add('cron', 'old SIP cron lines', FAIL,
                     f"{len(old)} active run_osa_sip_model.sh cron line(s): cron and the manager both start SIP "
                     "runs, and a cron run holds the run lock at the 9:30 / 16:00 anchors. Comment them out",
                     self.now)
        else:
            self.add('cron', 'old SIP cron lines', PASS, "no SIP run lines left on cron (the manager starts them)",
                     self.now)
        for name, job in CRON_JOBS.items():
            have = self.cron_lines(job)
            if have:
                self.add('cron', f'{name} cron line', PASS, f"installed: {have[0][:160]}", self.now)
            elif job['script'] == 'osa_log_rotate.sh' and \
                    not os.path.exists(os.path.join(self.repo, 'automate', job['script'])):
                self.add('cron', f'{name} cron line', INFO, f"{job['script']} is not in this code yet", self.now)
            else:
                self.add('cron', f'{name} cron line', WARN, f"no active cron line runs {job['script']}"
                         + (f" {job['arg']}" if job.get('arg') else ''), self.now)

    def cron_lines(self, job):
        if not self.crontab:
            return []
        out = []
        for l in self.crontab:
            if job['script'] not in l:
                continue
            if job.get('arg') and not re.search(r'%s\s+%s\b' % (re.escape(job['script']), job['arg']), l):
                continue
            out.append(l)
        return out

    def cron_time(self, job):
        """The HH:MM the crontab runs a job at (plain minute and hour fields), else the default."""
        for l in self.cron_lines(job):
            f = l.split()
            if len(f) >= 5 and f[0].isdigit() and f[1].isdigit():
                return f"{int(f[1]):02d}:{int(f[0]):02d}"
        return job['at']

    # schedule -------------------------------------------------------------------------------------
    def kind_runs(self, kind):
        return [r for r in self.runs if r.get('kind') == kind]

    def check_anchors(self):
        cfg = self.config
        for a in cfg['anchors']:
            t = self.at(a['at'])
            name = a['name']
            runs = self.kind_runs(name)
            first = runs[0] if runs else None
            if first is None:
                if not self.due(t, cfg['late_minutes'] * 60):
                    self.add('schedule', f'{name} run', INFO, f"not due yet: starts at {a['at']}:00", t)
                else:
                    self.add('schedule', f'{name} run', FAIL,
                             f"no {name} run: one must start at {a['at']}:00 (within {cfg['late_minutes']} min)", t)
            else:
                delay = first['start'] - t
                desc = (f"started {hm(first['start'])} ({delay:+.0f} s), {first.get('profile')} profile, "
                        f"{self.result_text(first)}")
                if delay < -5 or delay > cfg['late_minutes'] * 60:
                    self.add('schedule', f'{name} run', FAIL, desc + f": must start at {a['at']}:00", first['start'])
                elif delay > 60:
                    self.add('schedule', f'{name} run', WARN, desc + " - late (more than 60 s)", first['start'])
                elif first.get('result') in ('failed', 'stopped'):
                    self.add('schedule', f'{name} run', ERROR, desc + " - started on time but did not finish",
                             first['start'])
                else:
                    self.add('schedule', f'{name} run', PASS, desc, first['start'])
                within = a.get('publish_within_min')
                if within and first.get('result') == 'ok' and first.get('duration', 0) > within * 60 + 30:
                    self.add('schedule', f'{name} run publish time', WARN,
                             f"published after {mins(first['duration'])}, the limit is {within} min "
                             "(publish_within_min): the profiles are slower than the estimate", first.get('end'))
            if a.get('preempt'):
                lead = t - cfg['preempt_lead_sec']
                blockers = [r for r in self.runs if r is not first and r['start'] < lead and
                            (r.get('end') or self.now) > t + 2]
                for r in blockers:
                    self.add('schedule', f'{name} lock free', FAIL,
                             f"the run started {hm(r['start'])} was still going at {a['at']}:00 (it should have "
                             f"been stopped {cfg['preempt_lead_sec']} s before)", t)
            if a.get('finish_before'):
                self.check_pre_anchor(a, t)

    def check_pre_anchor(self, a, t):
        cfg = self.config
        kind = f"pre-{a['name']}"
        target = t - cfg['finish_margin_sec']
        runs = self.kind_runs(kind)
        if not runs:
            if self.due(t):
                self.add('schedule', f'{kind} run', WARN,
                         f"no {kind} run timed to finish by {hm(target)}: the last picks before {a['at']} "
                         "are older than planned", target)
            else:
                self.add('schedule', f'{kind} run', INFO, f"not due yet: finishes by {hm(target)}", target)
            return
        r = runs[-1]
        if r.get('result') == 'running':
            self.add('schedule', f'{kind} run', INFO, f"running since {hm(r['start'])}, must finish by {hm(target)}",
                     r['start'])
            return
        early = target - r['end']
        desc = f"{hm(r['start'])}-{hm(r['end'])}, {r.get('profile')} profile, {self.result_text(r)}"
        if r.get('result') != 'ok':
            self.add('schedule', f'{kind} run', ERROR if r.get('result') == 'failed' else WARN,
                     desc + f": no fresh picks before {a['at']}", r['start'])
        elif early < -2:
            self.add('schedule', f'{kind} run', WARN, desc + f": finished {-early:.0f} s after the {hm(target)} target",
                     r['start'])
        elif early > 15 * 60:
            self.add('schedule', f'{kind} run', WARN, desc + f": finished {mins(early)} before {hm(target)}, "
                     "the picks are staler than planned", r['start'])
        else:
            self.add('schedule', f'{kind} run', PASS, desc + f": done {early:.0f} s before the {hm(target)} target",
                     r['start'])

    def check_cadence(self):
        cfg = self.config
        gap, retry = cfg['min_gap_sec'], cfg['fail_retry_sec']
        starts = [r['start'] for r in self.runs]
        zones = []
        for a in cfg['anchors']:
            if a.get('finish_before'):
                t = self.at(a['at'])
                pre = self.kind_runs(f"pre-{a['name']}")
                full = self.est.seconds(cfg['profile_order'][0], t - 600)
                s_pre = pre[-1]['start'] if pre else t - cfg['finish_margin_sec'] - full
                # cadence runs that cannot finish before the pre-anchor run starts wait for it
                zones.append((s_pre - full - 60, t))
        for start, end, every in cfg['windows']:
            s, e = self.at(start), self.at(end)
            slots, missed, late = 0, [], []
            for k in range(int((e - s) // (every * 60)) + 1):
                slot = s + k * every * 60
                if slot >= e:
                    break
                if any(z0 <= slot < z1 for z0, z1 in zones):
                    continue
                allow = every * 60 + gap + 90
                running = [r for r in self.runs if r['start'] < slot < (r.get('end') or self.now)]
                if running:
                    allow += (running[0].get('end') or self.now) - slot
                if any(r.get('result') in ('failed', 'stopped', 'busy') and
                       slot - every * 60 <= (r.get('end') or 0) <= slot + allow for r in self.runs):
                    allow += retry
                if not self.due(slot, allow):
                    continue
                slots += 1
                hit = [x for x in starts if slot - 1 <= x <= slot + allow] or running
                if not hit:
                    missed.append(slot)
            label = f"cadence {start}-{end} /{every}m"
            if slots == 0:
                if not self.due(s):
                    self.add('schedule', label, INFO, "not due yet", s)
                continue
            in_window = [x for x in starts if s <= x < e]
            if not in_window and len(missed) == slots:
                self.add('schedule', label, FAIL, f"no SIP run in the window ({slots} slot(s) due)", s)
            elif missed:
                lst = ', '.join(hm(x)[:5] for x in missed[:12]) + (' ...' if len(missed) > 12 else '')
                status = FAIL if len(missed) > max(1, slots // 4) else WARN
                self.add('schedule', label, status,
                         f"{slots - len(missed)} of {slots} slot(s) served, {len(in_window)} run(s); no run started "
                         f"within the cadence after: {lst}", s)
            else:
                self.add('schedule', label, PASS,
                         f"all {slots} slot(s) served, {len(in_window)} run(s) started in the window", s)

    def check_coverage(self):
        cfg = self.config
        first_slot = min(self.at(w[0]) for w in cfg['windows'])
        good = [r for r in self.runs if r.get('result') in ('ok', 'running')]
        if not self.due(first_slot, 15 * 60):
            self.add('schedule', 'first run of the day', INFO, f"not due yet ({hm(first_slot)[:5]})", first_slot)
        elif not self.runs:
            self.add('schedule', 'first run of the day', FAIL, f"no SIP run since {hm(first_slot)[:5]}", first_slot)
        else:
            f = self.runs[0]['start']
            self.add('schedule', 'first run of the day', PASS if f <= first_slot + 15 * 60 else WARN,
                     f"first run at {hm(f)} (the day starts at {hm(first_slot)[:5]})", f)
        runs = sorted((r for r in self.runs if r.get('end')), key=lambda r: r['start'])
        overlaps = 0
        for prev, cur in zip(runs, runs[1:]):
            if cur['start'] < prev['end'] - 1:
                overlaps += 1
                self.add('schedule', 'overlapping runs', FAIL,
                         f"the run at {hm(cur['start'])} started before the run at {hm(prev['start'])} ended "
                         f"({hm(prev['end'])})", cur['start'])
        if runs and not overlaps:
            self.add('schedule', 'overlapping runs', PASS, f"no two of the {len(runs)} run(s) overlapped")
        if self.is_today and good:
            last = max(r['start'] for r in good)
            idle = self.now - max((r.get('end') or self.now) for r in self.runs)
            in_window = self.manager_in_window(self.now)
            if in_window and idle > 45 * 60:
                self.add('schedule', 'runs going', FAIL,
                         f"no SIP run for {mins(idle)} inside a cadence window (last start {hm(last)})", self.now)

    def manager_in_window(self, ts):
        for start, end, _ in self.config['windows']:
            if self.at(start) <= ts < self.at(end):
                return True
        return False

    # runs -----------------------------------------------------------------------------------------
    def result_text(self, r):
        res = r.get('result')
        if res == 'running':
            return 'still running'
        rc = r.get('rc')
        if res == 'ok' and rc == 2:
            return f"ok, some tickers failed (exit 2), {mins(r.get('duration') or 0)}"
        return f"{res} (exit {rc}), {mins(r.get('duration') or 0)}"

    def stop_cause(self, r):
        """Why a run was stopped, from its end time: 'preempt', 'timeout' or 'other'."""
        cfg = self.config
        for a in cfg['anchors']:
            if a.get('preempt'):
                t = self.at(a['at'])
                if t - cfg['preempt_lead_sec'] - 5 <= (r.get('end') or 0) <= t + cfg['stop_grace_sec'] + 20:
                    return 'preempt', a
        if (r.get('duration') or 0) >= cfg['max_run_minutes'] * 60 - 5:
            return 'timeout', None
        return 'other', None

    def check_publish(self):
        """Who published each C++ production run ($OSAvar/osa_sip_run_cpp/production.jsonl, runner.record): a run whose
        C++ publish AND Python fallback failed (fallback_error) published nothing - FAIL when it is the day's last
        record, WARN when a later run published again; Python fallbacks that worked are counted (INFO). No row when
        the day has no records (the Python runner, or no runs yet)."""
        path = os.path.join(os.path.dirname(self.files.root), 'osa_sip_run_cpp', 'production.jsonl')
        day = self.day.isoformat()
        recs = []
        for line in read_text(path).splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and str(rec.get('time', '')).startswith(day):
                recs.append(rec)
        if not recs:
            return

        def when(rec):
            try:
                return datetime.datetime.fromisoformat(rec['time']).timestamp()
            except (KeyError, TypeError, ValueError):
                return None
        bad = [r for r in recs if r.get('published') == 'python' and r.get('fallback_error')]
        fallbacks = sum(1 for r in recs if r.get('published') == 'python' and not r.get('fallback_error'))
        for r in bad:
            last = r is recs[-1]
            self.add('runs', 'publish failed', FAIL if last else WARN,
                     f"run {r.get('stamp')}: nothing published - the C++ publish failed ({r.get('why') or '?'}) and the "
                     f"Python fallback failed: {r.get('fallback_error')}"
                     + ('' if last else '; a later run published again'), when(r))
        if not bad:
            self.add('runs', 'publish', PASS if not fallbacks else INFO,
                     f"{len(recs)} production run(s) published: C++ {len(recs) - fallbacks}, Python fallback "
                     f"{fallbacks}", self.now)

    def check_runs(self):
        cfg = self.config
        if not self.runs:
            if self.active and self.due(min(self.at(w[0]) for w in cfg['windows']), 15 * 60):
                self.add('runs', 'SIP runs', FAIL, "no SIP runs on this trading day")
            return
        counts = {}
        for r in self.runs:
            counts[r.get('result')] = counts.get(r.get('result'), 0) + 1
        profiles = {}
        for r in self.runs:
            profiles[r.get('profile')] = profiles.get(r.get('profile'), 0) + 1
        summary = ', '.join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda x: str(x[0])))
        partial = sum(1 for r in self.runs if r.get('result') == 'ok' and r.get('rc') == 2)
        self.add('runs', 'SIP runs', ERROR if counts.get('failed') else PASS,
                 f"{len(self.runs)} run(s): {summary}" + (f" ({partial} with some tickers failed)" if partial else '')
                 + "; profiles " + ', '.join(f"{k} {v}" for k, v in sorted(profiles.items(), key=lambda x: str(x[0]))))
        slow = []
        for r in self.runs:
            res = r.get('result')
            if res == 'failed':
                self.add('runs', 'run failed', ERROR, f"{r.get('kind')} run, {r.get('profile')} profile: "
                         f"{self.result_text(r)}; log {r.get('log')}", r['start'])
            elif res == 'busy':
                self.add('runs', 'run lock busy', NOIMPACT, f"{r.get('kind')} run exited 3 (another SIP run held "
                         "the run lock); the manager retried", r['start'])
            elif res == 'stopped':
                cause, a = self.stop_cause(r)
                if cause == 'preempt':
                    self.add('runs', 'run stopped', NOIMPACT,
                             f"{r.get('kind')} run stopped at {hm(r.get('end'))} to free the run lock for the "
                             f"{a['name']} run at {a['at']} (as designed)", r['start'])
                elif cause == 'timeout':
                    self.add('runs', 'run stopped', ERROR, f"{r.get('kind')} run stopped after "
                             f"{mins(r.get('duration') or 0)}: longer than max_run_minutes "
                             f"({cfg['max_run_minutes']})", r['start'])
                else:
                    self.add('runs', 'run stopped', WARN, f"{r.get('kind')} run stopped at {hm(r.get('end'))} "
                             "(by hand, stop-run, or a code update)", r['start'])
            elif res == 'ok':
                est = r.get('estimate') or 0
                if est and r.get('duration', 0) > max(1.5 * est, est + 120):
                    slow.append(r)
        if slow:
            lst = ', '.join(f"{hm(r['start'])[:5]} {r.get('profile')} {mins(r['duration'])} (est {mins(r['estimate'])})"
                            for r in slow[:8])
            self.add('runs', 'slow runs', WARN, f"{len(slow)} run(s) took over 1.5x the expected time: {lst}"
                     + (' ...' if len(slow) > 8 else ''))
        elif any(r.get('result') == 'ok' for r in self.runs):
            self.add('runs', 'run times', PASS, "every good run finished within 1.5x its expected time")

    # run logs -------------------------------------------------------------------------------------
    def profile_limits(self, profile):
        args = list(self.config['profiles'].get(profile) or []) + list(self.config.get('extra_args') or [])
        cand, gain = DEFAULT_CANDIDATES, DEFAULT_GAINERS
        for i, a in enumerate(args[:-1]):
            try:
                if a == '--candidates':
                    cand = int(args[i + 1])
                elif a == '--daytrade-gainers':
                    gain = int(args[i + 1])
            except ValueError:
                pass
        return cand, gain

    @staticmethod
    def expected_phase(ts):
        d = datetime.datetime.fromtimestamp(ts)
        m = d.hour * 60 + d.minute
        return 'pre' if m < 570 else 'regular' if m < 960 else 'post'

    def scan_log(self, text):
        info = {}
        m = re.search(r'run (\d{8}_\d{6}): (\d+) stocks pass the pre-screen \(([^)]*)\), analyzing (\d+)', text)
        if m:
            info.update(stamp=m.group(1), universe=int(m.group(2)), source=m.group(3), analyzed=int(m.group(4)))
        m = re.search(r'gainers screen \((\w+)\): analyzing the top (\d+) gainers', text)
        if m:
            info.update(phase=m.group(1), gainers=int(m.group(2)))
        m = re.search(r'day trade list: (\d+) stocks', text)
        if m:
            info['daytrade'] = int(m.group(1))
        # the day trade 3x ETFs the run adds to its tickers (etf_policy, etf_add_to_run; 11/05): they are analyzed on
        # top of --candidates + --daytrade-gainers
        m = re.search(r'day trade ETFs: ([A-Z0-9., ]+?) \(list', text)
        info['etfs'] = len([t for t in m.group(1).split(',') if t.strip()]) if m else 0
        m = re.search(r'premium names: ([A-Z0-9., -]+?) \(list', text)      # premium_policy (premium_add_to_run)
        info['etfs'] += len([t for t in m.group(1).split(',') if t.strip() and t.strip() != 'none']) if m else 0
        info['token_missing'] = 'Finviz Elite token not set' in text
        info['gainers_failed'] = bool(re.search(r'gainers screen: (Finviz Elite client unavailable|\S+ table failed)',
                                                text))
        info['tracebacks'] = len(re.findall(r'Traceback \(most recent call last\)', text))
        info['rate_limit'] = len(re.findall(r'\b429\b|Too Many Requests|rate.?limit', text, re.IGNORECASE))
        info['skipped'] = len(re.findall(r': skipped - ', text))
        errors = []
        for line in text.splitlines():
            if ': skipped - ' in line or 'another SIP run is in progress' in line:
                continue
            if re.match(r'^\S+ \S+ (ERROR|CRITICAL)\s', line) or line.startswith('ERROR - '):
                errors.append(line.strip())
        info['errors'] = errors
        info['upload_ok'] = 'Upload of ' in text and ' complete' in text
        info['upload_failed'] = 'ERROR - Upload failed' in text
        info['upload_retries'] = len(re.findall(r'WARNING - Upload attempt', text))
        info['finished'] = 'Finished at ' in text
        return info

    def check_run_logs(self):
        if not self.runs:
            return
        missing, token, fallback, opt_bad, phase_bad, tb, errs, rl, up_fail, up_retry, empty = \
            [], [], [], [], [], 0, 0, 0, [], 0, []
        skipped = 0
        checked = 0
        for r in self.runs:
            if r.get('result') == 'running':
                continue
            path = self.find_log(r.get('log'))
            if not path:
                missing.append(r)
                continue
            info = self.scan_log(read_text(path))
            r['_info'] = info
            checked += 1
            ts = r['start']
            if info['token_missing']:
                token.append(r)
            if info.get('source') and not info['source'].lower().startswith('finviz'):
                fallback.append((r, info['source']))
            if 'analyzed' in info:
                cand, gain = self.profile_limits(r.get('profile'))
                limit = cand + gain + info.get('etfs', 0)
                low = min(cand, info.get('universe', cand))
                if info['analyzed'] > limit:
                    opt_bad.append(f"{hm(ts)[:5]} {r.get('profile')}: analyzed {info['analyzed']} > {limit} "
                                   f"(--candidates {cand} + --daytrade-gainers {gain} + ETFs and premium {info.get('etfs', 0)})")
                elif info['analyzed'] < low:
                    opt_bad.append(f"{hm(ts)[:5]} {r.get('profile')}: analyzed {info['analyzed']} < {low} "
                                   f"(--candidates {cand}, universe {info.get('universe')})")
                if 'gainers' in info and info['gainers'] > gain:
                    opt_bad.append(f"{hm(ts)[:5]} {r.get('profile')}: {info['gainers']} gainers > "
                                   f"--daytrade-gainers {gain}")
            if info.get('phase') and info['phase'] != self.expected_phase(ts):
                phase_bad.append(f"{hm(ts)[:5]} ran the {info['phase']} gainers screen, expected "
                                 f"{self.expected_phase(ts)}")
            if info['tracebacks']:
                tb += 1
                self.add('run log', 'traceback', ERROR, f"{info['tracebacks']} Python traceback(s) in the "
                         f"{r.get('kind')} run log {os.path.basename(path)}", ts)
            if info['errors'] and r.get('result') != 'busy':
                errs += 1
                self.add('run log', 'errors logged', ERROR if r.get('result') == 'failed' else WARN,
                         f"{len(info['errors'])} ERROR line(s), first: {info['errors'][0][:220]}", ts)
            if info['rate_limit']:
                rl += 1
            skipped += info['skipped']
            if info['upload_failed']:
                up_fail.append(r)
                self.add('run log', 'website upload', ERROR, "the upload failed: the website kept the previous "
                         f"data ({os.path.basename(path)})", ts)
            elif info['upload_retries']:
                up_retry += 1
                self.add('run log', 'website upload', NOIMPACT,
                         f"{info['upload_retries']} upload attempt(s) failed and were retried, then it uploaded"
                         if info['upload_ok'] else f"{info['upload_retries']} upload attempt(s) failed", ts)
            if r.get('result') == 'ok' and info.get('daytrade') == 0:
                empty.append(r)
        n = len([r for r in self.runs if r.get('result') != 'running'])
        if missing:
            self.add('run log', 'run logs found', WARN, f"{len(missing)} of {n} run log(s) not found (live or "
                     "rotated), first: " + str(missing[0].get('log')))
        else:
            self.add('run log', 'run logs found', PASS, f"all {n} run log(s) found and read")
        if token:
            self.add('run log', 'Finviz Elite token', ERROR, f"{len(token)} run(s) had no FINVIZ_AUTH_TOKEN "
                     f"(first at {hm(token[0]['start'])}): they used the unreliable free scrape and no gainers screen")
        elif checked:
            self.add('run log', 'Finviz Elite token', PASS, "every run had the Finviz Elite token")
        if fallback:
            self.add('run log', 'universe source', WARN, f"{len(fallback)} run(s) did not get the Finviz universe, "
                     "e.g. " + ', '.join(f"{hm(r['start'])[:5]} {s}" for r, s in fallback[:5]))
        elif checked:
            self.add('run log', 'universe source', PASS, "every run screened the Finviz universe")
        if opt_bad:
            self.add('run log', 'profile options', FAIL, "the stocks analyzed do not match the run's profile "
                     "options: " + '; '.join(opt_bad[:6]) + (' ...' if len(opt_bad) > 6 else ''))
        elif checked:
            self.add('run log', 'profile options', PASS, "the stocks analyzed and gainers match each run's profile "
                     "(--candidates, --daytrade-gainers)")
        gfail = sum(1 for r in self.runs if r.get('_info', {}).get('gainers_failed'))
        if gfail:
            self.add('run log', 'gainers screen', WARN, f"the Finviz gainers screen failed in {gfail} run(s): "
                     "extended-hours runners may be missing from those lists")
        if phase_bad:
            self.add('run log', 'gainers session phase', FAIL, '; '.join(phase_bad[:6]))
        elif checked:
            self.add('run log', 'gainers session phase', PASS, "each run's gainers screen matched its session "
                     "(pre-market / intraday / after-hours)")
        if rl:
            self.add('run log', 'rate limits', WARN, f"{rl} run(s) logged rate limiting (429 / Too Many Requests): "
                     "add --daytrade-candidates 15 or thin the cadence if it keeps happening")
        if skipped:
            self.add('run log', 'tickers skipped', NOIMPACT, f"{skipped} ticker analysis(es) skipped over the day "
                     "(no data); the runs carried on")
        if empty:
            self.add('run log', 'day trade list', WARN, f"{len(empty)} good run(s) published an EMPTY day trade "
                     f"list (first {hm(empty[0]['start'])})")
        if checked and not up_fail and not errs and not tb:
            self.add('run log', 'run log errors', PASS, f"no tracebacks, errors or failed uploads in {checked} run log(s)")

    # cron jobs ------------------------------------------------------------------------------------
    def check_cron_jobs(self):
        weekday = self.day.weekday() < 5
        for name, job in CRON_JOBS.items():
            if job['weekdays'] and not weekday:
                continue
            if job['script'] == 'osa_log_rotate.sh' and \
                    not os.path.exists(os.path.join(self.repo, 'automate', job['script'])) and \
                    not self.day_logs(job['log']):
                self.add('logs' if 'log' in name else 'cron', name, INFO,
                         f"{job['script']} is not in this code yet: nothing to check")
                continue
            category = 'logs' if name.startswith('log') else 'archive' if name == 'archive' else 'cron'
            at = self.cron_time(job)
            t = self.at(at)
            logs = self.day_logs(job['log'])
            if not logs:
                if self.due(t, 30 * 60):
                    self.add(category, name, FAIL, f"{job['script']} did not run (no {job['log']}*.log for the day; "
                             f"the crontab runs it at {at})", t)
                else:
                    self.add(category, name, INFO, f"not due yet ({job['script']} at {at})", t)
                continue
            ts, path = logs[0]
            text = read_text(path)
            off = ts - t
            when = f"ran {hm(ts)}" + (f" ({off / 60:+.0f} min from {at})" if abs(off) > 120 else '')
            fin = re.search(r'Finished at [^\n]*', text)
            errors = [l for l in text.splitlines() if l.startswith('ERROR -')]
            warns = [l for l in text.splitlines() if l.startswith('WARNING -')]
            m_err = re.search(r'(\d+) error\(s\)', fin.group(0)) if fin else None
            n_err = int(m_err.group(1)) if m_err else len(errors)
            if not fin:
                running = self.is_today and self.now - ts < 3600
                self.add(category, name, INFO if running else ERROR,
                         f"{when}: still running" if running else f"{when}: no 'Finished at' line - the job died or "
                         f"was killed ({os.path.basename(path)})", ts)
            elif n_err or errors:
                self.add(category, name, ERROR, f"{when}: {n_err or len(errors)} error(s): "
                         + (errors[0][8:200] if errors else fin.group(0)[:200]), ts)
            elif warns:
                self.add(category, name, WARN, f"{when}: {len(warns)} warning(s): {warns[0][10:200]}", ts)
            elif abs(off) > 15 * 60:
                self.add(category, name, WARN, f"{when}: ran at an unexpected time; {fin.group(0)[:160]}", ts)
            else:
                self.add(category, name, PASS, f"{when}: {fin.group(0)[:200]}", ts)
            if len(logs) > 1:
                self.add(category, f'{name} runs', INFO, f"{len(logs)} {job['script']} runs on this day (by hand or "
                         "a retry)", logs[-1][0])
        if self.is_today:
            self.check_cron_log_freshness()
            self.check_trader_managers()
            self.check_hold_managers()
            self.check_news_manager()
            self.check_news_learn()

    def check_finviz(self):
        """The Finviz hot picks feed (on / off) and the standing Finviz check after each run (finviz_picks.status):
        INFO with the counts, WARN when a tradable Finviz top-10 gainer was not on our lists 2 runs in a row."""
        try:
            from . import finviz_picks
            rows = finviz_picks.status(self.data_dir, self.now)
        except Exception as error:      # noqa: BLE001 - a report row only
            rows = [('INFO', f"Finviz check: status not read ({error})", '')]
        for level, name, detail in rows:
            self.add('runs', name, WARN if level == 'WARN' else INFO, detail, self.now)

    def check_feed_health(self):
        """The 5 minute gainer pickup (FAIL: no successful pass in fast_gainers_health_min, 15, minutes inside
        04:00-20:00 of a trading day) and the Finviz profile table (FAIL: under profile_min_rows, 5,000, rows):
        feed_health.py, the rows osa_ctl shows too."""
        from . import feed_health
        status = {'PASS': PASS, 'FAIL': FAIL, 'WARN': WARN, 'INFO': INFO}
        rows = feed_health.fast_gainers_rows(os.path.join(self.files.root, 'fast_gainers'), self.now, self.active,
                                             float(self.config.get('fast_gainers_health_min', 15)),
                                             bool(self.config.get('fast_gainers_enabled', True)))
        rows += feed_health.profile_rows(self.data_dir, self.now, self.active, self.config.get('profile_min_rows'))
        for level, name, detail in rows:
            self.add('runs', name, status.get(level, INFO), detail, self.now)

    def check_scheduled_steps(self):
        """The one-shot operations steps (automate/osa_scheduled_steps.sh, scheduled_steps.py): the upcoming ones
        (INFO; WARN when one is due within 15 minutes and its preconditions look wrong) and FAIL for a step missed
        or failed in the last 24 h - the same rows osa_ctl.sh check shows."""
        from . import scheduled_steps
        status = {'PASS': PASS, 'FAIL': FAIL, 'WARN': WARN, 'INFO': INFO}
        try:
            # the whole crontab (self.crontab keeps only the active lines; the #HALT_ lines matter here)
            text = scheduled_steps.read_crontab() if self.crontab is not None else None
            rows = scheduled_steps.status_rows(now=self.now, crontab_text=text, data=self.data_dir)
        except Exception as error:      # noqa: BLE001 - a report row only
            rows = [('WARN', 'scheduled steps: not read', str(error))]
        for level, name, detail in rows:
            self.add('cron', name, status.get(level, INFO), detail, self.now)

    def check_premarket_ready(self):
        """The premarket readiness preflight (automate/osa_premarket_ready.sh, premarket_ready.py: the 22:00, 02:30
        and 03:30 steps): its last result, $OSAproc/admin/premarket_ready.json. Within 12 h its own verdict (FAIL when
        a check failed, WARN with warnings), older or missing INFO."""
        proc = os.environ.get('OSAproc') or os.path.join(self.data_dir, 'proc')
        path = os.path.join(proc, 'admin', 'premarket_ready.json')
        try:
            with open(path, encoding='utf-8') as handle:
                doc = json.load(handle)
        except (OSError, ValueError):
            self.add('schedule', 'premarket readiness', INFO, 'no result yet (osa_premarket_ready.sh)', self.now)
            return
        age = self.now - float(doc.get('ts') or 0)
        counts = doc.get('counts') or {}
        bad = [f"{c.get('num')} {c.get('check')}: {c.get('detail')}" for c in doc.get('checks') or []
               if c.get('level') in ('FAIL', 'WARN')]
        detail = f"{doc.get('time')}: {doc.get('summary', '')}" + (' | ' + '; '.join(bad[:4]) if bad else '')
        if age > 12 * 3600:
            status = INFO
            detail = f"last result {mins(age)} old: " + detail
        else:
            status = FAIL if counts.get('FAIL') else WARN if counts.get('WARN') else PASS
        self.add('schedule', 'premarket readiness', status, detail[:400], self.now)

    def check_news_learn(self):
        """The nightly news learning (automate/osa_news_learn.sh, cron 04:30 Tue-Sat): its last finished run
        ($OSAvar/osa_news_learn_last.txt) after today's 04:30 on those days (FAIL from 06:00 when missing), the
        learning database and the priors that give the overnight list its run probability (WARN when missing)."""
        if not any('osa_news_learn.sh' in l and not l.lstrip().startswith('#') for l in (self.crontab or [])):
            return
        var = os.path.dirname(self.files.root)              # $OSAvar
        now_dt = datetime.datetime.fromtimestamp(self.now)
        try:
            with open(os.path.join(var, 'osa_news_learn_last.txt'), encoding='utf-8') as h:
                last = float(h.read().strip())
        except (OSError, ValueError):
            last = None
        due = self.day.weekday() in (1, 2, 3, 4, 5) and now_dt.time() >= datetime.time(6, 0)
        since = datetime.datetime.combine(self.day, datetime.time(4, 30)).timestamp()
        if last and last >= since:
            self.add('news', 'news learning', PASS, f"finished {hm(last)}", last)
        elif due:
            self.add('news', 'news learning', FAIL, "no finished run since 04:30 " +
                     (f"(the last finished {datetime.datetime.fromtimestamp(last):%m/%d %H:%M})" if last else '(never)') +
                     ": see logs/osa_news_learn_*.log", last or self.now)
        else:
            self.add('news', 'news learning', INFO, ('last finished ' + datetime.datetime.fromtimestamp(last).strftime(
                '%m/%d %H:%M')) if last else 'no run yet', last or self.now)
        priors = os.path.join(self.data_dir, 'learn', 'priors', 'priors.json')
        db = os.path.join(var, 'osa_learn', 'commit.bin')
        missing = [n for n, p in (('priors', priors), ('learning database', db)) if not os.path.exists(p)]
        if missing:
            self.add('news', 'news learning output', WARN, ', '.join(missing) + " missing: the overnight run probability "
                     "stays empty and the osa_learn window reads the JSONL", self.now)
        else:
            self.add('news', 'news learning output', PASS, f"priors {hm(os.path.getmtime(priors))}, database "
                     f"{hm(os.path.getmtime(db))}", os.path.getmtime(priors))

    def check_cron_log_freshness(self):
        """Jobs that only write an overwritten cron log: the quote poller and the trader's flatten."""
        now_dt = datetime.datetime.fromtimestamp(self.now)
        weekday = self.day.weekday() < 5
        poller = [l for l in (self.crontab or []) if 'osa_sip_quote_poller.sh' in l]
        p = os.path.join(self.logs, 'osa_sip_quote_poller_cron.log')
        if poller and weekday and 4 <= now_dt.hour <= 20:
            age = self.now - os.path.getmtime(p) if os.path.exists(p) else None
            if age is None or age > 15 * 60:
                self.add('cron', 'quote poller', WARN, "the quote poller (every 5 min) has not written its cron log "
                         + ("at all" if age is None else f"for {mins(age)}"), self.now)
            else:
                self.add('cron', 'quote poller', PASS, f"the quote poller ran {mins(age)} ago", self.now)
        flatten = [l for l in (self.crontab or []) if trader_names.trader_line(l) and 'flatten' in l]
        # 15:55, plus 19:50 (19:55 before 11/13) when a flatten line runs then too (extended hours: "50 19 ... flatten
        # --scheduled", or the old "55 15,19"; each run writes the log, the one that is not the day's time a no-op)
        times = ['15:55'] + [f"19:{mm}" for mm in ('50', '55')
                             if any(re.match(r'\s*' + mm + r'\s+(\S*,)?19(,\S*)?\s', l) for l in flatten)]
        p = os.path.join(self.logs, 'osa_sip_trader_flatten_cron.log')
        mt = os.path.getmtime(p) if os.path.exists(p) else 0
        for at in times if flatten and weekday else []:
            t = self.at(at)
            name = f'trader {at} flatten'
            if not self.due(t, 5 * 60):
                self.add('cron', name, INFO, f"not due yet ({at})", t)
            elif mt >= t - 60:
                self.add('cron', name, PASS, f"the SIP trader flatten ran ({hm(mt)})", mt)
            else:
                self.add('cron', name, FAIL, f"the SIP trader {at} flatten did not write its cron "
                         "log today: positions may not have been closed", t)

    def check_trader_managers(self):
        """The SIP trader process managers that cron backs up ('osa_trader_manager.sh --mode M ensure'):
        running with a fresh heartbeat, the day's 15:55 / 19:50 flatten started, and their commands' results."""
        modes = sorted({m.group(1) for l in (self.crontab or []) if trader_names.trader_manager_line(l) and 'ensure' in l
                        for m in [re.search(r'--mode\s+(\w+)', l)] if m})
        weekday = self.day.weekday() < 5
        root = os.path.join(os.path.dirname(self.files.root), 'osa_sip_trader_manager')
        for mode in modes:
            files = mgr.Files(os.path.join(root, mode))
            label = f'trader manager ({mode})'
            pid, age = mgr.manager_pid(files), mgr.heartbeat_age(files)
            hours = 4 <= datetime.datetime.fromtimestamp(self.now).hour < 20
            if pid and (age is None or age <= 120):
                self.add('manager', label, PASS, f"pid {pid} running, heartbeat {age or 0:.0f} s ago", self.now)
            elif pid:
                self.add('manager', label, FAIL, f"pid {pid} is running but its heartbeat is {age:.0f} s old: hung "
                         "(its supervisor or the cron 'ensure' line restarts it)", self.now)
            else:
                self.add('manager', label, FAIL if weekday and hours else WARN,
                         "NOT running: no trader cycles, fast passes or flatten until the every-minute 'ensure' "
                         "cron line brings it back", self.now)
            hist = [h for h in mgr.read_history(files.history, 5000)
                    if self.day_start <= h.get('start', 0) < self.day_end]
            try:                                # the manager's own flatten times (its config file, else defaults)
                from . import trader_manager as tmgr
                flat_times = list(tmgr.load_config(files.config)['flatten_times'])
            except Exception:                   # noqa: BLE001
                flat_times = ['15:55', '19:50']
            for at in flat_times if weekday else []:
                t = self.at(at)
                done = [h for h in hist if h.get('kind') == 'flatten' and t - 60 <= h['start'] <= t + 300]
                name = f'{label} {at} flatten'
                if done:
                    self.add('manager', name, PASS if done[0].get('rc') == 0 else FAIL,
                             f"flatten ran {hm(done[0]['start'])}: {done[0].get('result')} "
                             f"{done[0].get('summary', '')}"[:200], done[0]['start'])
                elif not self.due(t, 5 * 60):
                    self.add('manager', name, INFO, f"not due yet ({at})", t)
                else:
                    self.add('manager', name, FAIL, f"the {at} flatten did not run: positions may not have been "
                             "closed", t)
            if hist:
                kinds = collections.Counter(h.get('kind') for h in hist)
                bad = [h for h in hist if h.get('rc') != 0]
                detail = (f"{kinds.get('cycle', 0)} cycle(s), {kinds.get('fast', 0)} fast pass(es), "
                          f"{kinds.get('flatten', 0)} flatten(s) today")
                if bad:
                    self.add('manager', f'{label} commands', WARN, detail + f"; {len(bad)} ended badly, the last "
                             f"{hm(bad[-1]['start'])} {bad[-1]['kind']}: {bad[-1].get('result')}", bad[-1]['start'])
                else:
                    self.add('manager', f'{label} commands', PASS, detail + ', all ok', hist[-1]['start'])

    def check_hold_managers(self):
        """The TAM / FAM hold process managers that cron backs up ('osa_hold_manager.sh --model M ensure'): running
        with a fresh heartbeat, each core's full runs of the day on time, the follow runs and (with trader_mode set)
        the hold trader cycles due vs run, the stop watch passes, the agent points and the website uploads. Nothing
        without an ensure line. osa_prod's osa_proc_check check_hold_managers is the twin. DEV (12/04/2026): the
        hold managers' cores lists and state are DEV's ($OSA_DEV_DATA/etc and var/osa_hold_manager/<model>)."""
        hold_py = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'osa_hold')
        if hold_py not in sys.path:
            sys.path.insert(0, hold_py)
        from osa_hold import manager as hmg
        from . import market_calendar
        models = sorted({m.group(1) for l in (self.crontab or []) if 'osa_hold_manager.sh' in l and 'ensure' in l
                         for m in [re.search(r'--model\s+(\w+)', l)] if m})
        weekday = self.day.weekday() < 5
        hours = 9 <= datetime.datetime.fromtimestamp(self.now).hour < 22
        for model in models:
            files = mgr.Files(hmg.default_root(model))      # DEV's state ($OSA_DEV_DATA/var, 12/04/2026)
            name = model.upper()
            label = f'{name} hold manager'
            pid, age = mgr.manager_pid(files), mgr.heartbeat_age(files)
            if pid and (age is None or age <= 120):
                self.add('manager', label, PASS, f"pid {pid} running, heartbeat {age or 0:.0f} s ago", self.now)
            elif pid:
                self.add('manager', label, FAIL, f"pid {pid} is running but its heartbeat is {age:.0f} s old: hung",
                         self.now)
            else:
                self.add('manager', label, FAIL if weekday and hours else WARN,
                         f"NOT running: no {name} runs, hold trader cycles or stop watch until the every-minute "
                         "'ensure' cron line brings it back", self.now)
            try:
                config = hmg.load_config(model, hmg.config_file(model))
            except (OSError, ValueError) as error:
                self.add('manager', f'{label} config', ERROR, f"bad config: {error}", self.now)
                continue
            if not weekday or self.day.weekday() not in config['days']:
                continue
            hist = [h for h in mgr.read_history(files.history, 5000)
                    if self.day_start <= h.get('start', 0) < self.day_end]
            close = market_calendar.close_minute(self.day, hmg.early_closes(config))
            slots = [(k, a) for k, a in hmg.day_slots(config, self.day)
                     if k == 'full' or close >= market_calendar.REGULAR_CLOSE or hmg.hhmm_minutes(a) < close]
            for kind, at in [x for x in slots if x[0] == 'full']:
                ts = mgr.at_time(self.day, at)
                for core in config['cores']:
                    done = [h for h in hist if h.get('kind') == 'full' and h.get('at') == at and h.get('core') == core]
                    check = f"{name} full run {at}" + ('' if core == 'main' else f" ({core})")
                    if done:
                        late = done[0]['start'] - ts
                        self.add('manager', check, PASS if done[0].get('result') == 'ok' else FAIL,
                                 f"ran {hm(done[0]['start'])}" + (f" ({late / 60:.0f} min late: SIP's run lock, a "
                                 "yield window or a busy child)" if late > 300 else '') + f": {done[0].get('result')}",
                                 done[0]['start'])
                    elif self.due(ts, config['full_catch_up_min'] * 60):
                        self.add('manager', check, FAIL, f"the {at} full run did not run", ts)
                    else:
                        self.add('manager', check, INFO, f"not due yet ({at})", ts)
            kinds = [('follow', 'follow runs', 'follow_catch_up_min')]
            if config['trader_mode'] != 'off':
                kinds.append(('cycle', 'hold trader cycles', 'trader_catch_up_min'))
            for kind, what, window in kinds:
                want = sum(len(config['cores']) for k, a in slots
                           if k == kind and self.due(mgr.at_time(self.day, a), config[window] * 60))
                got = [h for h in hist if h.get('kind') == kind and h.get('at') != 'by hand']
                bad = [h for h in got if h.get('result') != 'ok']
                if not want and not got:
                    continue
                status = PASS if len(got) >= want and not bad else WARN if got else FAIL
                self.add('manager', f'{name} {what}', status,
                         f"{len(got)} of {want} due ran" + (f"; {len(bad)} ended badly, the last "
                         f"{hm(bad[-1]['start'])}: {bad[-1].get('result')}" if bad else ''),
                         got[-1]['start'] if got else self.now)
            if config['trader_mode'] == 'off':
                continue
            for test, what in ((lambda k: k == 'stops', 'stop watch'), (lambda k: k.startswith('agent:'), 'agent points'),
                               (lambda k: k == 'upload', 'website uploads')):
                got = [h for h in hist if test(h.get('kind') or '')]
                if not got:
                    continue
                bad = [h for h in got if h.get('result') not in ('ok', 'busy')]
                self.add('manager', f'{name} {what}', WARN if bad else PASS,
                         f"{len(got)} today" + (f"; {len(bad)} ended badly, the last {hm(bad[-1]['start'])}: "
                         f"{bad[-1].get('result')}" if bad else ''), got[-1]['start'])

    def check_news_manager(self):
        """The news manager that cron keeps up ('osa_news_manager.sh ensure', python/osa_news): running with a
        fresh heartbeat, each news API polled within 3 of its intervals (WARN when stale or failing), and the
        news database written in the last store_stale_sec (30 min) during the regular session (FAIL)."""
        if not any('osa_news_manager.sh' in l and 'ensure' in l for l in (self.crontab or [])):
            return
        files = mgr.Files(os.path.join(os.path.dirname(self.files.root), 'osa_news_manager'))
        config = mgr.read_json(files.config, {}) or {}
        state = mgr.read_json(files.state, {}) or {}
        now_dt = datetime.datetime.fromtimestamp(self.now)
        weekday = self.day.weekday() < 5
        pid, age = mgr.manager_pid(files), mgr.heartbeat_age(files)
        if pid and (age is None or age <= 120):
            self.add('news', 'news manager', PASS, f"pid {pid} running, heartbeat {age or 0:.0f} s ago, "
                     f"{(state.get('watch') or {}).get('symbols', 0)} symbols watched: {state.get('reason', '')}", self.now)
        elif pid:
            self.add('news', 'news manager', FAIL, f"pid {pid} is running but its heartbeat is {age:.0f} s old: hung "
                     "(its supervisor or the cron 'ensure' line restarts it)", self.now)
            return
        else:
            self.add('news', 'news manager', FAIL if weekday and 4 <= now_dt.hour < 20 else WARN,
                     "NOT running: SIP falls back to fetching news itself, TAM / FAM news goes stale", self.now)
            return
        fast = bool(state.get('fast_window'))
        for name, a in sorted((state.get('apis') or {}).items()):
            if a.get('available') != 'yes' or not state.get('active'):
                continue
            every = float((a.get('poll_sec') if fast else a.get('slow_poll_sec')) or a.get('poll_sec') or 300)
            last = a.get('last_success')
            label = f'news API {name}'
            if a.get('failures'):
                self.add('news', label, WARN, f"{a['failures']} failed poll(s) in a row: {a.get('last_error', '')}"[:200],
                         a.get('last_error_time') or self.now)
            elif not last or self.now - last > 3 * max(every, 60) + 120:
                self.add('news', label, WARN, "stale: no good poll " + (f"since {hm(last)}" if last else 'yet'),
                         last or self.now)
            else:
                self.add('news', label, PASS, f"last poll {hm(last)}: {a.get('last_items', 0)} items, "
                         f"{a.get('new_today', 0)} new today", last)
        store = state.get('store') or {}
        written = store.get('last_write')
        stale = float(config.get('store_stale_sec') or 1800)
        session = weekday and datetime.time(10, 0) <= now_dt.time() < datetime.time(16, 0)
        if session and (not written or self.now - written > stale):
            self.add('news', 'news database', FAIL, "no new news item stored " +
                     (f"since {hm(written)}" if written else 'today') + f" (more than {stale / 60:.0f} min in the "
                     "regular session): the APIs are failing or the manager is not polling", written or self.now)
        elif written:
            self.add('news', 'news database', PASS, f"last new item {hm(written)}, {store.get('today_items', 0)} items "
                     f"today, {store.get('symbols', 0)} symbols indexed", written)
        self.check_news_ingest(state)
        self.check_news_db(state)

    def check_news_db(self, state: dict):
        """The news object database writer (cpp/bin/osa_news_db --follow, in shadow) the news manager keeps running:
        the process (WARN when down: nothing reads it yet), its last commit (WARN when none for 30 min in the
        4:00-20:00 weekday window, after its first pass), and `osa_news_db --check` on yesterday's day (the last
        closed day: FAIL when it is not sound). Only when the news manager reports it."""
        ndb = state.get('news_db')
        if not ndb:
            return
        if ndb.get('enabled') is False:
            self.add('news', 'news object database', INFO, "off (news_db_enabled false in the news manager config)",
                     self.now)
            return
        now_dt = datetime.datetime.fromtimestamp(self.now)
        busy = self.day.weekday() < 5 and 4 <= now_dt.hour < 20
        if not ndb.get('running') and ndb.get('last_exit') == 4:
            # 11/13 vet: exit 4 = 20 failed passes in a row (a line that always fails): it will fail again after the
            # restart; automate/osa_news_db_alert.py sends one alert per outage (the readiness check: a WARN only)
            self.add('news', 'news object database writer', FAIL,
                     "osa_news_db exited 4: 20 failed passes in a row (a line that always fails; its log: "
                     "logs/osa_news_db.log); the news manager restarts it with a backoff", self.now)
        elif not ndb.get('running'):
            self.add('news', 'news object database writer', WARN,
                     f"osa_news_db is NOT running (last exit {ndb.get('last_exit')}): the news manager restarts it "
                     "(shadow: nothing reads it yet)", self.now)
        else:
            extra = (f", {ndb['restarts']} restart(s)" if ndb.get('restarts') else '') + \
                    (f", {ndb['hangs']} hang(s) killed" if ndb.get('hangs') else '')
            self.add('news', 'news object database writer', WARN if extra else PASS,
                     f"osa_news_db pid {ndb.get('pid')} running ({ndb.get('phase') or 'starting'}){extra}", self.now)
            last = ndb.get('last_commit')
            if ndb.get('phase') != 'follow':
                self.add('news', 'news object database commits', INFO,
                         "first pass (every open store day, ~15 min the first time)", self.now)
            elif not last:
                self.add('news', 'news object database commits', WARN if busy else INFO, "no commit yet", self.now)
            else:
                age = self.now - float(last)
                self.add('news', 'news object database commits', WARN if busy and age > 1800 else PASS,
                         f"last commit {age / 60:.0f} min ago", float(last))
        binary = os.path.join(self.repo, 'cpp', 'bin', 'osa_news_db')
        if not os.access(binary, os.X_OK):
            return
        yday = (datetime.date.fromtimestamp(self.now) - datetime.timedelta(days=1)).isoformat()
        try:
            r = subprocess.run(['nice', '-n', '10', binary, '--check', yday, '--data', self.data_dir],
                               capture_output=True, text=True, timeout=180)
        except (OSError, subprocess.TimeoutExpired) as error:
            self.add('news', 'news object database check', WARN, f"--check {yday} did not finish: {error}", self.now)
            return
        text = (r.stdout.strip() or r.stderr.strip()).splitlines()
        what = text[-1] if text else f"rc {r.returncode}"
        if r.returncode == 0:
            self.add('news', 'news object database check', PASS, what, self.now)
        elif r.returncode == 2:
            self.add('news', 'news object database check', INFO, f"no database for {yday} yet", self.now)
        else:
            self.add('news', 'news object database check', FAIL, what, self.now)

    def check_news_ingest(self, state: dict):
        """The realtime object database writer the news manager keeps running (cpp/bin/osa_ingest --follow): the
        process, its commit block's heartbeat (FAIL when stale: the C++ news window falls back to the day file),
        how far it is behind today's day file, the news gate table's heartbeat (WARN when stale: the trader's news
        gate falls back to the JSON files) and day folders left unarchived. Only when the news manager reports it."""
        ing = state.get('ingest')
        if not ing:
            return
        var = os.path.dirname(self.files.root)              # $OSAvar
        realtime = os.path.join(var, 'osa_monitor', 'realtime')
        day = datetime.date.fromtimestamp(self.now).isoformat()
        now_dt = datetime.datetime.fromtimestamp(self.now)
        busy = self.day.weekday() < 5 and 4 <= now_dt.hour < 20
        if not ing.get('running'):
            self.add('news', 'object database writer', FAIL if busy else WARN,
                     f"osa_ingest is NOT running (last exit {ing.get('last_exit')}): the news manager restarts it; "
                     "until then the news gate and the news window read the JSON files", self.now)
            return
        self.add('news', 'object database writer', PASS if not ing.get('restarts') else WARN,
                 f"osa_ingest pid {ing.get('pid')} running" +
                 (f", {ing['restarts']} restart(s) today" if ing.get('restarts') else ''), self.now)
        import struct
        commit = os.path.join(realtime, day, 'commit.bin')
        try:
            with open(commit, 'rb') as h:
                raw = h.read(64)
            magic, _ver, gen, records, last_seq, _eof, beat = struct.unpack_from('<IIQQQqq', raw, 0)
        except (OSError, struct.error):
            magic = None
        if magic != 0x4D43534F:
            self.add('news', 'object database', WARN, f"no database for {day} yet ({commit})", self.now)
        else:
            age = self.now - beat / 1e6
            lines = 0
            try:
                with open(news_tree_of_data(self.data_dir, 'store') / day / 'news.jsonl', 'rb') as h:
                    lines = sum(1 for line in h if line.strip())
            except OSError:
                pass
            behind = max(0, lines - records)
            if age > 60:
                self.add('news', 'object database', FAIL, f"commit block of {day} not beating for {age:.0f} s "
                         f"(generation {gen}): the writer is stuck", beat / 1e6)
            elif behind > 20:
                self.add('news', 'object database', WARN, f"{records} records, the day file has {lines} lines: "
                         f"{behind} behind", self.now)
            else:
                self.add('news', 'object database', PASS, f"{records} records today (the day file: {lines} lines), "
                         f"beat {age:.0f} s ago", beat / 1e6)
        try:
            with open(os.path.join(realtime, 'news_gate.bin'), 'rb') as h:
                magic, _ver, gen, beat, _slots, _size, _pid, used = struct.unpack('<IIQqIIiI', h.read(40))
            age = self.now - beat / 1e6
            if magic == 0x474E534F and age <= 60:
                self.add('news', 'news gate table', PASS, f"{used} tickers, beat {age:.0f} s ago", beat / 1e6)
            else:
                self.add('news', 'news gate table', WARN, f"stale ({age:.0f} s) or not a table: the trader's news gate "
                         "reads the JSON files", self.now)
        except (OSError, struct.error):
            self.add('news', 'news gate table', WARN, "news_gate.bin missing: the news gate reads the JSON files",
                     self.now)
        cutoff = (datetime.date.fromtimestamp(self.now) - datetime.timedelta(days=6)).isoformat()
        old = sorted(d for d in (os.listdir(realtime) if os.path.isdir(realtime) else [])
                     if re.match(r'\d{4}-\d\d-\d\d$', d) and d < cutoff)
        if old:
            self.add('news', 'object database archive', WARN, f"{len(old)} day folder(s) not archived "
                     f"({old[0]}{' .. ' + old[-1] if len(old) > 1 else ''})", self.now)

    # archive --------------------------------------------------------------------------------------
    def archive_stamps(self):
        sip = os.path.join(self.data_dir, 'screeners', 'sip', 'reports', 'archive')
        live, hist = set(), set()
        for folder, store in ((sip, live), (os.path.join(sip, 'history'), hist)):
            for p in glob.glob(os.path.join(folder, 'sip_*_[0-9]*_[0-9]*.*')):
                m = re.search(r'_(\d{8}_\d{6})\.(csv|html|png)$', p)
                if m:
                    store.add(m.group(1))
        return sip, live, hist

    def check_public_lists(self):
        """The open website's price-free lists (public.py): WARN when a list was skipped because it would show a price
        (the site keeps showing the older list)."""
        import json
        path = os.path.join(os.path.dirname(self.files.root), 'osa_sip_public_status.json')
        try:
            with open(path, encoding='utf-8') as h:
                state = json.load(h)
        except (OSError, ValueError):
            return
        for phase, e in sorted(state.items()):
            if e.get('skipped'):
                self.add('website', f'public {phase} list', WARN,
                         f"public list skipped: price found at {e['skipped']} ({', '.join(e.get('leaks', [])[:3])})")

    def check_archive(self):
        sip, live, hist = self.archive_stamps()
        if not os.path.isdir(sip):
            self.add('archive', 'SIP report archive', WARN if self.runs else INFO, f"no {sip}")
            return
        allstamps = live | hist
        missing = []
        for r in self.runs:
            if r.get('result') != 'ok':
                continue
            stamp = r.get('_info', {}).get('stamp')
            if stamp:
                ok = stamp in allstamps
            else:
                lo, hi = r['start'] - 5, (r.get('end') or self.now) + 5
                ok = any(lo <= (stamp_time(f"x_{s}.csv") or 0) <= hi for s in allstamps)
            if not ok:
                missing.append(r)
        good = sum(1 for r in self.runs if r.get('result') == 'ok')
        if missing:
            self.add('archive', 'run archived', ERROR, f"{len(missing)} of {good} good run(s) have no archived report "
                     f"set in screeners/sip/reports/archive (first {hm(missing[0]['start'])})", missing[0]['start'])
        elif good:
            self.add('archive', 'run archived', PASS, f"all {good} good run(s) have their archived report set")
        keep = DEFAULT_KEEP_RUNS
        if len(live) > keep + 2:
            self.add('archive', 'archive pruning', WARN, f"{len(live)} runs in reports/archive, more than --keep-runs "
                     f"{keep}: older runs are not being moved to archive/history")
        else:
            self.add('archive', 'archive pruning', PASS, f"{len(live)} run(s) in reports/archive (keep {keep}), "
                     f"{len(hist)} in archive/history")
        if self.is_today:
            size, count = tree_size(os.path.join(self.data_dir, 'screeners', 'sip'))
            self.add('archive', 'SIP data size', INFO, f"screeners/sip holds {count} files, {human_bytes(size)}")
            try:
                du = shutil.disk_usage(self.data_dir)
                free = du.free / float(du.total) if du.total else 1
                status = ERROR if free < 0.05 else WARN if free < 0.10 else PASS
                self.add('archive', 'disk space', status, f"{human_bytes(du.free)} free of {human_bytes(du.total)} "
                         f"({free * 100:.0f}%) on the osa_data file system")
            except OSError as error:
                self.add('archive', 'disk space', WARN, f"could not read the disk usage: {error}")
            self.check_update_stamp()

    def check_update_stamp(self):
        good = [r for r in self.history if r.get('result') == 'ok' and r.get('end')]
        if not good:
            return
        last = good[-1]
        p = os.path.join(self.data_dir, 'all_stocks', 'osa_sip_last_update.txt')
        try:
            with open(p) as handle:
                stamp = float(handle.read().strip())
        except (OSError, ValueError):
            self.add('archive', 'website update stamp', WARN, f"cannot read {p}")
            return
        if stamp < last['end'] - 300:
            self.add('archive', 'website update stamp', ERROR,
                     f"osa_sip_last_update.txt says {datetime.datetime.fromtimestamp(stamp):%m/%d %H:%M}, but the "
                     f"last good run ended {datetime.datetime.fromtimestamp(last['end']):%m/%d %H:%M}: its stamp "
                     "was not written", last['end'])
        else:
            self.add('archive', 'website update stamp', PASS,
                     f"osa_sip_last_update.txt {datetime.datetime.fromtimestamp(stamp):%m/%d %H:%M:%S} matches the "
                     "last good run")

    # logs -----------------------------------------------------------------------------------------
    def check_logs(self):
        if not os.path.isdir(self.logs):
            self.add('logs', 'log folder', ERROR, f"no log folder {self.logs}")
            return
        if self.is_today:
            size, count = tree_size(self.logs)
            self.add('logs', 'log folder size', INFO, f"{count} files, {human_bytes(size)} under {self.logs}")
            for name, limit in (('osa_sip.log', 10), ('osa_sip_manager.log', 5)):
                p = os.path.join(self.logs, name)
                if os.path.exists(p):
                    s = os.path.getsize(p)
                    self.add('logs', f'{name} size', PASS if s <= limit * 1.1 * 2 ** 20 else WARN,
                             f"{human_bytes(s)} (rotates at {limit} MB)")
            cutoff = self.now - (self.log_keep_days + 1) * 86400
            old = [p for p in glob.glob(os.path.join(self.logs, '*_[0-9]*_[0-9]*.log'))
                   if (stamp_time(p) or self.now) < cutoff]
            if old:
                self.add('logs', 'log purge backlog', WARN, f"{len(old)} per-run log(s) older than {self.log_keep_days} "
                         f"days are still in {self.logs} (e.g. {os.path.basename(sorted(old)[0])}): the purge is not "
                         "keeping up")
            else:
                self.add('logs', 'log purge backlog', PASS, f"no per-run logs older than {self.log_keep_days} days")
            rotate_on = os.path.exists(os.path.join(self.repo, 'automate', 'osa_log_rotate.sh')) and \
                self.cron_lines(CRON_JOBS['log rotate'])
            if rotate_on and self.due(self.at(self.cron_time(CRON_JOBS['log rotate'])), 30 * 60):
                stale = [p for p in glob.glob(os.path.join(self.logs, '*_[0-9]*_[0-9]*.log'))
                         if (stamp_time(p) or self.now) < self.day_start - 86400]
                if stale:
                    self.add('logs', 'log rotation backlog', WARN, f"{len(stale)} per-run log(s) from before yesterday "
                             "were not moved to logs/archive by the rotation")
            arch = [d for d in glob.glob(os.path.join(self.logs, 'archive', '[0-9]' * 8)) if os.path.isdir(d)]
            old_days = []
            for d in arch:
                try:
                    dd = datetime.datetime.strptime(os.path.basename(d), '%Y%m%d').date()
                except ValueError:
                    continue
                if (self.day - dd).days > self.log_keep_days + 1:
                    old_days.append(os.path.basename(d))
            if old_days:
                self.add('logs', 'log archive purge', WARN, f"{len(old_days)} logs/archive day folder(s) older than "
                         f"{self.log_keep_days} days remain (oldest {min(old_days)})")
            elif arch:
                self.add('logs', 'log archive purge', PASS, f"{len(arch)} logs/archive day folder(s), none past "
                         f"{self.log_keep_days} days")
        logs = len(self.day_logs('run_osa_sip_model_mgr_'))
        n = len(self.runs)
        if n or logs:
            self.add('logs', 'SIP run logs of the day', PASS if logs >= n else WARN,
                     f"{logs} run_osa_sip_model_mgr log(s) for {n} run(s)")

    # summary --------------------------------------------------------------------------------------
    def counts(self):
        c = dict((s, 0) for s in STATUSES)
        for r in self.rows:
            c[r['status']] = c.get(r['status'], 0) + 1
        return c

    def overall(self):
        worst = max((SEVERITY[r['status']] for r in self.rows), default=0)
        for s in (FAIL, ERROR, WARN):     # recovered (NO IMPACT) items leave the day a PASS
            if SEVERITY[s] == worst:
                return s
        return PASS


# ------------------------------------------------------------------------------------------------
# Output
# ------------------------------------------------------------------------------------------------
def color(text, status, on):
    return f"{ANSI[status]}{text}{RESET}" if on else text


def render(checker, use_color, width=None):
    width = width or shutil.get_terminal_size((140, 40)).columns
    c = checker.counts()
    overall = checker.overall()
    title = f"OSA SIP process check  {checker.day:%a %m/%d/%Y}"
    now = datetime.datetime.fromtimestamp(checker.now).strftime('%m/%d/%Y %H:%M:%S %Z')
    lines = [color(title, INFO, False) if not use_color else f"{BOLD}{title}{RESET}",
             f"checked {now}   overall: " + color(overall, overall, use_color), '-' * min(width, 120)]
    head = f"{'TIME':<8}  {'STATUS':<9}  {'CATEGORY':<8}  {'CHECK':<28}  DETAIL"
    lines.append(f"{BOLD}{head}{RESET}" if use_color else head)
    indent = 8 + 2 + 9 + 2 + 8 + 2 + 28 + 2
    dwidth = max(40, width - indent)
    for r in checker.rows:
        detail = r['detail']
        chunks = []
        while len(detail) > dwidth:
            cut = detail.rfind(' ', 0, dwidth)
            cut = cut if cut > dwidth // 2 else dwidth
            chunks.append(detail[:cut])
            detail = detail[cut:].lstrip()
        chunks.append(detail)
        status = color(f"{r['status']:<9}", r['status'], use_color)
        lines.append(f"{r['time'] or '--':<8}  {status}  {r['category']:<8}  {r['check'][:28]:<28}  {chunks[0]}")
        for ch in chunks[1:]:
            lines.append(' ' * indent + ch)
    lines.append('-' * min(width, 120))
    lines.append('  '.join(color(f"{s} {c[s]}", s, use_color) for s in STATUSES) +
                 f"   {len(checker.runs)} SIP run(s)")
    return '\n'.join(lines)


def write_csv(path, fields, rows):
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, 'w', newline='', encoding='utf-8') as handle:
        w = csv.DictWriter(handle, fieldnames=fields, extrasaction='ignore')
        w.writeheader()
        for r in rows:
            w.writerow(r)
    os.replace(tmp, path)


RUN_FIELDS = ['date', 'start', 'end', 'minutes', 'expected_min', 'profile', 'kind', 'reason', 'result', 'rc',
              'analyzed', 'gainers', 'daytrade', 'source', 'errors', 'log']


def run_rows(checker):
    out = []
    for r in checker.runs:
        info = r.get('_info', {})
        out.append({'date': checker.day.isoformat(), 'start': hm(r['start']), 'end': hm(r.get('end')),
                    'minutes': f"{(r.get('duration') or 0) / 60:.2f}",
                    'expected_min': f"{(r.get('estimate') or 0) / 60:.2f}", 'profile': r.get('profile'),
                    'kind': r.get('kind'), 'reason': r.get('reason'), 'result': r.get('result'), 'rc': r.get('rc'),
                    'analyzed': info.get('analyzed', ''), 'gainers': info.get('gainers', ''),
                    'daytrade': info.get('daytrade', ''), 'source': info.get('source', ''),
                    'errors': len(info.get('errors', [])) if info else '', 'log': r.get('log') or ''})
    return out


# Colors of the PNG: status steps of the OSA chart palette (each also labeled in the chart)
PNG_STATUS = {PASS: '#0ca30c', FAIL: '#d03b3b', ERROR: '#ec835a', WARN: '#fab219', NOIMPACT: '#2a78d6',
              INFO: '#9b9a95'}
PNG_RESULT = {'ok': '#0ca30c', 'running': '#2a78d6', 'busy': '#2a78d6', 'stopped': '#fab219', 'failed': '#d03b3b'}


def plot(checker, path):
    """Timeline, run times and status counts. Returns None, or why the PNG was skipped."""
    try:
        import matplotlib
        matplotlib.use('Agg')
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.patches import Patch
        from matplotlib.lines import Line2D
    except ImportError as error:
        return f"matplotlib is not installed for {sys.executable} ({error})"
    ink, muted, grid, surface = '#0b0b0b', '#52514e', '#e4e3df', '#fcfcfb'
    fig = Figure(figsize=(14, 9.6), dpi=110, facecolor=surface)
    FigureCanvasAgg(fig)
    gs = fig.add_gridspec(3, 1, height_ratios=[2.2, 1.4, 1.5], hspace=0.55, left=0.09, right=0.98, top=0.92,
                          bottom=0.06)
    ax, ax2, ax3 = fig.add_subplot(gs[0]), fig.add_subplot(gs[1]), fig.add_subplot(gs[2])
    for a in (ax, ax2, ax3):
        a.set_facecolor(surface)
        for s in ('top', 'right'):
            a.spines[s].set_visible(False)
        for s in ('left', 'bottom'):
            a.spines[s].set_color(grid)
        a.tick_params(colors=muted, labelsize=8.5)
    overall = checker.overall()
    fig.text(0.09, 0.965, f"OSA SIP process check - {checker.day:%A %m/%d/%Y}", fontsize=15, color=ink,
             weight='bold', va='center')
    c = checker.counts()
    fig.text(0.98, 0.965, f"overall {overall}   " + '  '.join(f"{s} {c[s]}" for s in STATUSES if c[s]),
             fontsize=10, color=muted, ha='right', va='center')

    def hrs(ts):
        return (ts - checker.day_start) / 3600.0

    # 1. timeline: windows, anchors, runs by profile, cron jobs
    profiles = list(checker.config['profile_order'])
    for r in checker.runs:
        if r.get('profile') not in profiles:
            profiles.append(r.get('profile'))
    rows = profiles + ['cron jobs']
    y = {p: len(rows) - 1 - i for i, p in enumerate(rows)}
    for i, (start, end, every) in enumerate(checker.config['windows']):
        s, e = hrs(checker.at(start)), hrs(checker.at(end))
        if i % 2 == 0:
            ax.axvspan(s, e, color='#f0efec', zorder=0)
        ax.text((s + e) / 2, len(rows) - 0.35, f"{every}m", ha='center', va='bottom', fontsize=7.5, color=muted)
    for a in checker.config['anchors']:
        t = hrs(checker.at(a['at']))
        ax.axvline(t, color=muted, lw=1, ls='--', zorder=1)
        ax.text(t + 0.08, -0.88, f"{a['at']} {a['name']}", ha='left', va='center', fontsize=7.5, color=muted)
    for r in checker.runs:
        s = hrs(r['start'])
        w = max((r.get('duration') or 0) / 3600.0, 0.02)
        ax.barh(y.get(r.get('profile'), 0), w, left=s, height=0.6, color=PNG_RESULT.get(r.get('result'), '#9b9a95'),
                edgecolor=surface, linewidth=0.6, zorder=3)
    jobs = [row for row in checker.rows if row['_ts'] and row['check'] in CRON_JOBS]
    for i, row in enumerate(sorted(jobs, key=lambda r: r['_ts'])):
        t = hrs(row['_ts'])
        ax.plot([t], [y['cron jobs']], marker='D', ms=8, color=PNG_STATUS[row['status']],
                markeredgecolor=surface, zorder=4)
        # neighbours (log rotate 01:10, log purge 01:40) alternate above and below the marker
        ax.text(t, y['cron jobs'] + (0.3 if i % 2 == 0 else -0.42), row['check'], ha='center',
                va='bottom' if i % 2 == 0 else 'top', fontsize=7.5, color=ink)
    ax.set_yticks([y[p] for p in rows])
    ax.set_yticklabels(rows)
    ax.set_ylim(-1.1, len(rows) - 0.1)
    ax.set_xlim(0, 24)
    ax.set_xticks(range(0, 25, 2))
    ax.set_xticklabels([f"{h:02d}:00" for h in range(0, 25, 2)])
    ax.set_title('Runs by profile and cron jobs (US Eastern); shading = cadence windows, dashed = anchor runs',
                 fontsize=10, color=ink, loc='left')
    handles = [Patch(color=PNG_RESULT[k], label=k) for k in ('ok', 'stopped', 'failed', 'busy')]
    handles += [Line2D([], [], marker='D', ls='', color=PNG_STATUS[s], label=f"job {s}") for s in (PASS, WARN, FAIL)]
    ax.legend(handles=handles, loc='upper left', bbox_to_anchor=(0, -0.16), ncol=7, fontsize=8, frameon=False)

    # 2. run time per run against the expected time
    xs = [hrs(r['start']) for r in checker.runs]
    ys = [(r.get('duration') or 0) / 60.0 for r in checker.runs]
    es = [(r.get('estimate') or 0) / 60.0 for r in checker.runs]
    if xs:
        ax2.bar(xs, ys, width=0.07, color=[PNG_RESULT.get(r.get('result'), '#9b9a95') for r in checker.runs],
                zorder=3)
        ax2.plot(xs, es, ls='', marker='_', ms=10, mew=2, color=ink, zorder=4, label='expected')
        ax2.legend(loc='upper right', fontsize=8, frameon=False)
    else:
        ax2.text(12, 0.5, 'no SIP runs', ha='center', va='center', color=muted)
    ax2.set_xlim(0, 24)
    ax2.set_xticks(range(0, 25, 2))
    ax2.set_xticklabels([f"{h:02d}:00" for h in range(0, 25, 2)])
    ax2.set_ylabel('minutes', color=muted, fontsize=9)
    ax2.grid(axis='y', color=grid, lw=0.8)
    ax2.set_axisbelow(True)
    ax2.set_title('Run time of each SIP run (bar) and the expected time (tick)', fontsize=10, color=ink, loc='left')

    # 3. status count per category, stacked
    cats = [k for k in CATEGORIES if any(r['category'] == k for r in checker.rows)]
    order = [PASS, INFO, NOIMPACT, WARN, ERROR, FAIL]
    left = [0] * len(cats)
    for s in order:
        vals = [sum(1 for r in checker.rows if r['category'] == k and r['status'] == s) for k in cats]
        if any(vals):
            ax3.barh(range(len(cats)), vals, left=left, color=PNG_STATUS[s], edgecolor=surface, linewidth=2,
                     label=s, height=0.6)
            left = [a + b for a, b in zip(left, vals)]
    ax3.set_yticks(range(len(cats)))
    ax3.set_yticklabels(cats)
    ax3.invert_yaxis()
    ax3.grid(axis='x', color=grid, lw=0.8)
    ax3.set_axisbelow(True)
    ax3.set_title('Checks by category and status', fontsize=10, color=ink, loc='left')
    ax3.legend(loc='lower right', ncol=6, fontsize=8, frameon=False, bbox_to_anchor=(1, 1.0))
    tmp = f"{path}.{os.getpid()}.tmp.png"
    fig.savefig(tmp, facecolor=surface)
    os.replace(tmp, path)
    return None


def update_index(out_dir, entry, keep_days):
    path = os.path.join(out_dir, 'sip_process_check_index.json')
    index = mgr.read_json(path, {}) or {}
    days = [d for d in index.get('days', []) if d.get('date') != entry['date']]
    days.append(entry)
    days.sort(key=lambda d: d['date'], reverse=True)
    index = {'generated': time.time(), 'generated_text': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S %Z'),
             'statuses': list(STATUSES), 'days': days[:keep_days]}
    mgr.write_json(path, index)


def prune_outputs(out_dir, keep_days, today):
    cutoff = (today - datetime.timedelta(days=keep_days)).strftime('%Y%m%d')
    for p in glob.glob(os.path.join(out_dir, 'sip_process_*_[0-9]*.*')):
        m = re.search(r'_(\d{8})\.(csv|png|txt)$', p)
        if m and m.group(1) < cutoff:
            try:
                os.unlink(p)
            except OSError:
                pass


def read_crontab():
    """Active (uncommented) crontab lines of this user, or None when crontab cannot be run."""
    try:
        p = subprocess.Popen(['crontab', '-l'], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             universal_newlines=True)
        out, _ = p.communicate(timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return []    # "no crontab for user"
    lines = []
    for l in out.splitlines():
        l = l.strip()
        if l and not l.startswith('#') and not re.match(r'^[A-Za-z_][A-Za-z0-9_]*=', l):
            lines.append(l)
    return lines


def parse_args(argv):
    p = argparse.ArgumentParser(prog='osa_sip_process_check',
                                description='Checks the SIP processing of a day against the schedule')
    p.add_argument('--date', default=None, help='Day to check: YYYY-MM-DD, today (default) or yesterday')
    p.add_argument('--days', type=int, default=1, help='Check this many days ending with --date (default 1)')
    p.add_argument('--out', default=None, help='Output folder (default $OSAproc/admin/osa_process_checking/sip)')
    p.add_argument('--color', choices=('auto', 'always', 'never'), default='auto', help='Terminal colors')
    p.add_argument('--quiet', action='store_true', help='Print only the one-line summary per day')
    p.add_argument('--no-png', action='store_true', help='Skip the PNG')
    p.add_argument('--keep-days', type=int, default=90, help='Days of output files kept (default 90)')
    p.add_argument('--crontab', default=None, help='Read the crontab from this file instead of crontab -l')
    p.add_argument('--now', default=None, help=argparse.SUPPRESS)   # tests: 'YYYY-MM-DD HH:MM[:SS]'
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if args.days < 1 or args.keep_days < 1:
        print('error: --days and --keep-days must be 1 or more', file=sys.stderr)
        return 64
    if args.now:
        fmt = '%Y-%m-%d %H:%M:%S' if args.now.count(':') == 2 else '%Y-%m-%d %H:%M'
        now = time.mktime(datetime.datetime.strptime(args.now, fmt).timetuple())
    else:
        now = time.time()
    today = datetime.datetime.fromtimestamp(now).date()
    if args.date in (None, 'today'):
        last = today
    elif args.date == 'yesterday':
        last = today - datetime.timedelta(days=1)
    else:
        try:
            last = datetime.datetime.strptime(args.date, '%Y-%m-%d').date()
        except ValueError:
            print(f"error: --date must be YYYY-MM-DD, today or yesterday, not {args.date}", file=sys.stderr)
            return 64
    data_dir = os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or os.path.expanduser('~/osa_data')
    logs = os.environ.get('OSAlogs') or os.path.join(data_dir, 'logs')
    proc = os.environ.get('OSAproc') or os.path.join(data_dir, 'proc')
    out_dir = args.out or os.path.join(proc, 'admin', 'osa_process_checking', 'sip')
    repo = os.environ.get('OSA_PUBLIC_REPO') or os.path.expanduser('~/git/osa_public')
    manager_dir = mgr.default_root()
    files = mgr.Files(manager_dir)
    try:
        config = mgr.load_config(files.config)
    except (ValueError, OSError) as error:
        print(f"error: the SIP manager config: {error}", file=sys.stderr)
        return 1
    if args.crontab:
        try:
            with open(args.crontab) as handle:
                crontab = [l.strip() for l in handle if l.strip() and not l.strip().startswith('#')
                           and not re.match(r'^[A-Za-z_][A-Za-z0-9_]*=', l.strip())]
        except OSError as error:
            print(f"error: {error}", file=sys.stderr)
            return 64
    else:
        crontab = read_crontab()
    try:
        keep_logs = int(os.environ.get('OSA_LOG_KEEP_DAYS', '30'))
    except ValueError:
        keep_logs = 30
    use_color = args.color == 'always' or (args.color == 'auto' and sys.stdout.isatty() and
                                           os.environ.get('TERM') != 'dumb' and not os.environ.get('NO_COLOR'))
    os.makedirs(out_dir, exist_ok=True)
    worst = 0
    for k in range(args.days - 1, -1, -1):
        day = last - datetime.timedelta(days=k)
        if day > today:
            continue
        ch = Checker(day, now, data_dir, logs, manager_dir, repo, config, crontab, keep_logs,
                     is_today=(day == today)).run_all()
        d = day.strftime('%Y%m%d')
        base = os.path.join(out_dir, f"sip_process_check_{d}")
        if not args.no_png:
            why = plot(ch, base + '.png')
            if why:
                ch.add('logs', 'PNG chart', INFO, f"PNG skipped: {why}")
        write_csv(base + '.csv', ['date', 'time', 'category', 'check', 'status', 'detail'], ch.rows)
        write_csv(os.path.join(out_dir, f"sip_process_runs_{d}.csv"), RUN_FIELDS, run_rows(ch))
        text = render(ch, False, 140)
        with open(base + '.txt.tmp', 'w', encoding='utf-8') as handle:
            handle.write(text + '\n')
        os.replace(base + '.txt.tmp', base + '.txt')
        counts = ch.counts()
        update_index(out_dir, {'date': day.isoformat(), 'checked': now, 'overall': ch.overall(), 'counts': counts,
                               'runs': len(ch.runs), 'csv': f"sip_process_check_{d}.csv",
                               'runs_csv': f"sip_process_runs_{d}.csv", 'txt': f"sip_process_check_{d}.txt",
                               'png': f"sip_process_check_{d}.png" if os.path.exists(base + '.png') else None},
                     args.keep_days)
        if args.quiet:
            print(f"{day.isoformat()}  " + color(ch.overall(), ch.overall(), use_color) + '  ' +
                  '  '.join(f"{s} {counts[s]}" for s in STATUSES) + f"  -> {base}.csv")
        else:
            print(render(ch, use_color))
            print(f"Wrote {base}.csv, .txt" + (', .png' if os.path.exists(base + '.png') else '') + '\n')
        worst = max(worst, SEVERITY[ch.overall()])
    prune_outputs(out_dir, args.keep_days, today)
    return 1 if worst >= SEVERITY[ERROR] else 0
