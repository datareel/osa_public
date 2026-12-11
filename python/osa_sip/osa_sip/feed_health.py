# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Health rows for two feeds that failed silently (11/07): the 5 minute gainer pickup (fast_gainers.py: every pass
logged "scan failed (No module named 'osa_news')" and exited 0) and the Finviz profile table (profile_source.py:
the widened export was refused, "Finviz profile: 0 tickers", the C++ run published with no profile fields).
Stdlib only; proc_check.py and osa_ctl.py both show these rows.

    fast_gainers_rows(fg_dir, now, active, max_age_min=15)  FAIL when no successful pass in max_age_min minutes
                                                              inside 04:00-20:00 ET of a trading day; a SIP run
                                                              (running, or the last OK one) covers the gap, since
                                                              both managers skip the pass within every_min of a
                                                              run start (the run scans gainers itself)
    profile_rows(data_root, now, active, min_rows=None)      FAIL when the last profile download (or the newest
                                                              table) has fewer than min_rows rows (5,000)
Each returns [(level PASS | FAIL | WARN | INFO, name, detail)].
"""

import datetime
import glob
import json
import os
import re
import time

FAST_GAINERS_MAX_AGE_MIN = 15
WINDOW = (datetime.time(4, 0), datetime.time(20, 0))
PROFILE_MIN_ROWS = 5000                 # = profile_source.PROFILE_MIN_ROWS
PROFILE_RE = re.compile(r'^finviz(?:finance|elite)_profile_stock_table_\d{8}_\d{6}_(\d+)\.csv$')


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as h:
            return json.load(h)
    except (OSError, ValueError):
        return None


def _epoch(iso):
    try:
        return datetime.datetime.fromisoformat(str(iso)).timestamp()
    except (TypeError, ValueError):
        return None


def _hm(ts):
    return datetime.datetime.fromtimestamp(ts).strftime('%H:%M') if ts else '-'


def in_window(now):
    """04:00-20:00 local time (the wrappers and cron run in America/New_York)."""
    t = datetime.datetime.fromtimestamp(now).time()
    return WINDOW[0] <= t < WINDOW[1]


def _history_tail(path, size=65536):
    """The last JSON lines of a history.jsonl (newest last); [] when unreadable."""
    try:
        with open(path, 'rb') as h:
            h.seek(0, os.SEEK_END)
            h.seek(max(0, h.tell() - size))
            lines = h.read().decode('utf-8', 'replace').splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict):
            out.append(doc)
    return out


def _num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def sip_run_start(sip_dir, now=None):
    """Start time (Unix) of the SIP manager's newest run that covers the gainer scan: the one running now
    (state.json "run" or "external"), else the last run that finished OK (state.json "last", else history.jsonl).
    None when nothing is recorded. Both managers' FastGainersJob.due() skip the pass while now - last OK run
    start < every_min, so on the 5 minute cadence the runs themselves are the gainer scan."""
    if not sip_dir:
        return None
    st = _read_json(os.path.join(sip_dir, 'state.json')) or {}
    best = None

    def take(doc):
        nonlocal best
        try:
            t = float((doc or {}).get('start') or 0)
        except (TypeError, ValueError, AttributeError):
            return
        if t > 0 and (best is None or t > best):
            best = t

    for key in ('run', 'external'):
        if isinstance(st.get(key), dict):
            take(st[key])
            # the pass never starts during a run, however long: a run in progress covers up to the state's own
            # time (a manager that stopped writing state does not keep it covered)
            take({'start': min(_num(st.get('updated')), now or time.time())})
    last = st.get('last')
    if isinstance(last, dict) and last.get('result') == 'ok':
        take(last)
    else:
        for doc in reversed(_history_tail(os.path.join(sip_dir, 'history.jsonl'))):
            if doc.get('result') == 'ok':
                take(doc)
                break
    return best


def fast_gainers_rows(fg_dir, now=None, active=True, max_age_min=FAST_GAINERS_MAX_AGE_MIN, enabled=True,
                      sip_dir=None):
    """sip_dir: the SIP manager's state dir (state.json, history.jsonl); default the parent of fg_dir when fg_dir
    is its fast_gainers/ subdir (the manager layout)."""
    now = now or time.time()
    if sip_dir is None and os.path.basename(os.path.normpath(fg_dir)) == 'fast_gainers':
        sip_dir = os.path.dirname(os.path.normpath(fg_dir))
    name = 'fast gainers pass'
    if not enabled:
        return [('INFO', name + ': off (fast_gainers_enabled false)', '')]
    st = _read_json(os.path.join(fg_dir, 'state.json')) or {}
    last_ok = _epoch(st.get('last_ok'))
    if last_ok is None and st and 'ok' not in st:      # a state written before last_ok existed: its pass time
        last_ok = _epoch(st.get('at'))
    err = st.get('error') if st.get('ok') is False else ''
    detail = f"last pass {_hm(_epoch(st.get('at')))}" + (f" FAILED: {err}" if err else '') if st else 'no pass yet'
    start = datetime.datetime.combine(datetime.date.fromtimestamp(now), WINDOW[0]).timestamp()
    due = active and in_window(now) and now - start >= max_age_min * 60
    age = None if last_ok is None else now - last_ok
    if age is not None and age <= max_age_min * 60:
        return [('PASS', f"{name}: last success {_hm(last_ok)}", detail)]
    run = sip_run_start(sip_dir, now)
    if run is not None and run <= now + 60 and now - run <= max_age_min * 60:
        return [('PASS', f"{name}: covered by the SIP run at {_hm(run)}",
                 detail + '; the manager skips the pass within every_min of a run start')]
    what = f"no success since {_hm(last_ok)}" if last_ok else 'no successful pass'
    if due:
        return [('FAIL', f"{name}: {what} (over {max_age_min} min in 04:00-20:00)",
                 detail + '; see logs/osa_sip_fast_gainers.log')]
    return [('INFO', f"{name}: {what}", detail)]


def newest_profile_table(market_dir):
    best = None
    for p in glob.glob(os.path.join(market_dir, 'finviz*_profile_stock_table_*.csv')):
        m = PROFILE_RE.match(os.path.basename(p))
        if m and (best is None or int(m.group(1)) > best[0]):
            best = (int(m.group(1)), p)
    return best


def _rows(path):
    try:
        with open(path, 'rb') as h:
            return max(0, sum(1 for line in h if line.strip()) - 1)
    except OSError:
        return 0


def market_dir_of(root):
    new, old = os.path.join(root, 'var', 'stock_market_data'), os.path.join(root, 'proc', 'stock_market_data')
    return new if os.path.isdir(new) or not os.path.isdir(old) else old


def profile_rows(root, now=None, active=True, min_rows=None):
    now = now or time.time()
    try:
        floor = int(min_rows or os.environ.get('OSA_SIP_PROFILE_MIN_ROWS') or PROFILE_MIN_ROWS)
    except ValueError:
        floor = PROFILE_MIN_ROWS
    st = _read_json(os.path.join(root, 'var', 'osa_sip_run_cpp', 'profile_state.json'))
    newest = newest_profile_table(market_dir_of(root))
    if st:
        tries = ', '.join(f"{t.get('kind')} {t.get('rows')} rows" for t in st.get('tries') or [])
        rows, at = int(st.get('rows') or 0), st.get('at')
        detail = f"download {_hm(at)}: {tries}" + (' (narrow fallback)' if st.get('wide_on') and
                                                    st.get('kind') == 'narrow' and st.get('ok') else '')
    elif newest:
        rows, at = _rows(newest[1]), newest[0]
        detail = f"newest table {os.path.basename(newest[1])}"
    else:
        return [('INFO', 'Finviz profile: no download recorded', '')]
    name = f"Finviz profile: {rows} rows"
    if rows >= floor:
        fell = bool(st and st.get('wide_on') and st.get('kind') == 'narrow')
        return [('WARN' if fell else 'PASS', name + (': the widened export failed' if fell else ''), detail)]
    return [('FAIL' if active else 'WARN', f"{name}, under {floor}",
             detail + '; profile fields (float, market cap, short %, sector, earnings) missing')]
