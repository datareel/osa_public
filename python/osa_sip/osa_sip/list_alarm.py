# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Stale-list alarm (11/02: the screener crashed 09:18-10:51 and nothing said so; the traders kept the 09:17 lists).

On a weekday (not a holiday in the SIP manager's config), during a session's hours, warns when that session's SIP
list (screeners/sip/reports/sip_daytrade_top10_<phase>.csv) or the Alpaca gainers scan
(screeners/sip/gainers/alpaca_gainers.json) is older than max_age_min (15), counted from the session's first
expected list (the session start + grace_min), and when a SIP run log of the last 30 minutes has a traceback.
Writes $OSAvar/osa_monitor/list_alarm.json ({'time', 'ok', 'warnings'}) for the cockpit and the health checks, and
prints one WARN line each (exit 1 when any).

    python3 -m osa_sip.list_alarm [--quiet]          (automate/osa_list_alarm.sh; cron every 5 minutes 4-20)
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time
from pathlib import Path

SESSIONS = (('pre', (4, 0), (9, 30)), ('regular', (9, 30), (16, 0)), ('post', (16, 0), (20, 0)))
MAX_AGE_MIN = 15
GRACE_MIN = 12              # a session's first list comes a few minutes after it starts
TRACEBACK_MIN = 30


def _phase(now: datetime.datetime):
    t = now.time()
    for name, a, b in SESSIONS:
        if datetime.time(*a) <= t < datetime.time(*b):
            return name, datetime.datetime.combine(now.date(), datetime.time(*a))
    return None, None


def _holidays(data: Path) -> set:
    try:
        from .manager import state_config          # etc/osa_sip_manager/config.json, else the old var/ one
        return set(json.loads(Path(state_config(data / 'var' / 'osa_sip_manager')).read_text()).get('holidays') or [])
    except (OSError, ValueError):
        return set()


def check(data: Path, now: datetime.datetime, max_age_min: float = MAX_AGE_MIN, grace_min: float = GRACE_MIN,
          logs: Path | None = None) -> list[str]:
    """The warnings now ([] = fine or outside the sessions). now: naive US Eastern."""
    if now.weekday() >= 5 or now.strftime('%Y-%m-%d') in _holidays(data):
        return []
    phase, start = _phase(now)
    if not phase or now < start + datetime.timedelta(minutes=grace_min):
        return []
    out = []
    reports = data / 'screeners' / 'sip' / 'reports'
    files = [(reports / f'sip_daytrade_top10_{phase}.csv', f'the {phase} SIP list'),
             (data / 'screeners' / 'sip' / 'gainers' / 'alpaca_gainers.json', 'the Alpaca gainers scan')]
    for path, what in files:
        try:
            age = (now - datetime.datetime.fromtimestamp(path.stat().st_mtime)).total_seconds() / 60
        except OSError:
            out.append(f"{what} is missing ({path})")
            continue
        if age > max_age_min:
            out.append(f"{what} is {age:.0f} min old (over {max_age_min:g}): {path.name}")
    logs = logs or data / 'logs'
    since = time.mktime(now.timetuple()) - TRACEBACK_MIN * 60
    for p in sorted(logs.glob('run_osa_sip_model_mgr_*.log')):
        try:
            if p.stat().st_mtime >= since and 'Traceback' in p.read_text(errors='replace'):
                out.append(f"a SIP run crashed in the last {TRACEBACK_MIN} min: {p.name}")
        except OSError:
            continue
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--quiet', action='store_true')
    a = ap.parse_args(argv)
    data = Path(os.environ.get('OSA_DATA') or Path.home() / 'osa_data')
    now = datetime.datetime.now()
    warns = check(data, now)
    var = Path(os.environ.get('OSAvar') or data / 'var') / 'osa_monitor'
    try:
        var.mkdir(parents=True, exist_ok=True)
        tmp = var / '.list_alarm.json.tmp'
        tmp.write_text(json.dumps({'time': now.isoformat(timespec='seconds'), 'ok': not warns, 'warnings': warns}))
        os.replace(tmp, var / 'list_alarm.json')
    except OSError:
        pass
    for w in warns:
        print(f"WARN  lists stale: {w}")
    if not warns and not a.quiet:
        print("PASS  SIP lists and the Alpaca gainers scan are fresh")
    return 1 if warns else 0


if __name__ == '__main__':
    sys.exit(main())
