# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Scoring the forecast cone: every forecast in proc/osa_forecast/<day>/forecasts.jsonl is scored once the bars
cover its horizon (the newest run input bars of the day, proc/osa_forecast/inputs/<stamp>/bars_5m.csv, or a
bars folder), one line per horizon and one for the plan odds in scores.jsonl. Each scored horizon moves its
session's band factors in calibration.json a small step toward 50% / 80% coverage (adaptive conformal
inference), and forecast_scores.json keeps the Calibration Score per session for today, 5 and 10 days:

  Coverage  40  20 per band: full within 5 points of 50% / 80%, none at 20 points off
  Skill     40  the 10-90% interval score against the baseline cone: full at 20% better, none at no better
  Direction 20  the Brier score of "Target 1 before the stop" against its base rate: full at 10% better
  (a session with no scored plan odds is scored on the first 80 points, scaled to 100)
"""

from __future__ import annotations

import datetime
import glob
import json
import math
import os
import shutil
import subprocess

from . import spec
from .fit import interval_score, pinball

GAMMA = 0.02
WINDOWS = (('today', 1), ('5d', 5), ('10d', 10))


def _read_jsonl(path) -> list:
    out = []
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


def _write_atomic(path, text):
    from .fit import write_whole
    write_whole(path, text)


def day_bars(data: str, day: str, extra_dirs=()) -> dict:
    from .fit import day_bars as fb
    dirs = [os.path.join(data, 'proc', 'osa_forecast', 'inputs')] + list(extra_dirs)
    return fb(dirs, day)


def _minute(t: str) -> int:
    return int(t[11:13]) * 60 + int(t[14:16])


def score_forecast(f: dict, bars: list) -> list:
    """The score lines a forecast can have now (horizons the bars cover; the plan odds once the window is over)."""
    day = f['day']
    end0 = _minute(f['origin_time'])
    p0 = f['origin_price']
    mine = [b for b in bars if b['date'] == day]
    if not mine:
        return []
    last_end = mine[-1]['end']
    out = []
    for hk, node in (f.get('horizons') or {}).items():
        if node.get('cut', True):
            continue
        h = int(hk)
        t = end0 + h
        if last_end < t:
            continue
        upto = [b for b in mine if end0 < b['end'] <= t]
        price = upto[-1]['c'] if upto else p0
        sig = node['sigma']
        z = math.log(price / p0) / sig
        qz = [math.log(node[k] / p0) / sig for k in spec.TAU_KEYS]
        bz = [math.log(v / p0) / sig for v in node['base']]
        rank = sum(1 for q in qz if z > q)            # 0..5: below q10 .. above q90
        out.append({'type': 'score', 'id': f"{f['id']}|{h}", 'forecast_id': f['id'], 'day': day,
                    'ticker': f['ticker'], 'session': f['session'], 'event_time': f"{day} {spec.hhmm(t)}",
                    'horizon': h, 'price': price, 'z': z, 'rank': rank,
                    'in50': int(qz[1] <= z <= qz[3]), 'in80': int(qz[0] <= z <= qz[4]),
                    'base_in80': int(bz[0] <= z <= bz[4]),
                    'pinball': sum(pinball(z, q, t_) for q, t_ in zip(qz, spec.TAUS)) / 5,
                    'interval': interval_score(z, qz[0], qz[4]), 'base_interval': interval_score(z, bz[0], bz[4]),
                    'baseline': bool(f.get('baseline'))})
    win = f.get('window_min') or 0
    if win >= spec.BAR_MIN and last_end >= end0 + win:
        window = [b for b in mine if end0 < b['end'] <= end0 + win]
        line = {'type': 'score', 'id': f"{f['id']}|plan", 'forecast_id': f['id'], 'day': day, 'ticker': f['ticker'],
                'session': f['session'], 'event_time': f"{day} {spec.hhmm(end0 + win)}", 'horizon': 'plan',
                'window_min': win, 'baseline': bool(f.get('baseline'))}
        lo = min([b['l'] for b in window] + [p0])
        line['dip_pct'] = 100.0 * (1 - lo / p0)
        line['worst_dip_pct'] = f.get('worst_dip_pct')
        sess_start = spec.SESSION_START[f['session']]
        before = [b for b in mine if sess_start <= b['start'] and b['end'] <= end0]
        high = max([b['h'] for b in before] + [p0])
        line['new_high'] = int(any(b['h'] > high for b in window))
        line['p_new_high'] = f.get('p_new_high')
        lv = f.get('levels') or {}
        t1, stop = lv.get('t1'), lv.get('stop')
        if t1 and stop and t1 > p0 > stop:
            hit = 0
            for b in window:
                if b['l'] <= stop:
                    break
                if b['h'] >= t1:
                    hit = 1
                    break
            line['t1_first'] = hit
            line['p_t1_first'] = f.get('p_t1_first')
        out.append(line)
    return out


def update_calibration(cal: dict, lines: list) -> dict:
    for s in lines:
        if s.get('horizon') == 'plan' or s.get('baseline'):
            continue
        node = cal.setdefault(s['session'], {}).setdefault(str(s['horizon']), {'c50': 1.0, 'c80': 1.0})
        for key, hit, target in (('c50', s['in50'], 0.5), ('c80', s['in80'], 0.8)):
            c = node.get(key, 1.0)
            c = c * math.exp(GAMMA * ((1 - hit) - (1 - target)))
            node[key] = min(spec.CAL_MAX, max(spec.CAL_MIN, c))
        node['n'] = node.get('n', 0) + 1
    cal['updated'] = datetime.datetime.now().isoformat(timespec='seconds')
    return cal


def _band_points(cov, target):
    err = abs(cov - target) * 100
    return 20.0 * max(0.0, min(1.0, 1 - (err - 5) / 15))


def calibration_score(lines: list) -> dict:
    hz = [s for s in lines if s.get('horizon') != 'plan']
    plan = [s for s in lines if s.get('horizon') == 'plan' and 't1_first' in s and s.get('p_t1_first') is not None]
    out = {'n': len(hz), 'plan_n': len(plan)}
    if not hz:
        out['score'] = None
        return out
    c50 = sum(s['in50'] for s in hz) / len(hz)
    c80 = sum(s['in80'] for s in hz) / len(hz)
    isc = sum(s['interval'] for s in hz) / len(hz)
    bis = sum(s['base_interval'] for s in hz) / len(hz)
    skill = 1 - isc / bis if bis > 0 else 0.0
    pts = _band_points(c50, 0.5) + _band_points(c80, 0.8) + 40.0 * max(0.0, min(1.0, skill / 0.2))
    out.update(cover50=c50, cover80=c80, interval_skill=skill)
    by_h = {}
    for s in hz:
        by_h.setdefault(str(s['horizon']), []).append(s)
    out['by_horizon'] = {h: {'n': len(v), 'cover50': sum(x['in50'] for x in v) / len(v),
                             'cover80': sum(x['in80'] for x in v) / len(v)} for h, v in sorted(by_h.items())}
    if plan:
        rate = sum(s['t1_first'] for s in plan) / len(plan)
        brier = sum((s['p_t1_first'] - s['t1_first']) ** 2 for s in plan) / len(plan)
        base = sum((rate - s['t1_first']) ** 2 for s in plan) / len(plan)
        bss = 1 - brier / base if base > 0 else 0.0
        out.update(t1_rate=rate, brier_t1=brier, brier_t1_base=base, brier_skill=bss)
        pts += 20.0 * max(0.0, min(1.0, bss / 0.1))
        out['score'] = round(pts, 1)
    else:
        out['score'] = round(pts * 100 / 80, 1)
    return out


def score(data: str, day: str | None = None, extra_bar_dirs=(), var: str | None = None, ingest: bool = True,
          log=None) -> dict:
    """Score what can be scored for a day (default today), update the calibration, rewrite forecast_scores.json."""
    day = day or datetime.date.today().isoformat()
    root = os.path.join(data, 'proc', 'osa_forecast')
    ddir = os.path.join(root, day)
    forecasts = _read_jsonl(os.path.join(ddir, 'forecasts.jsonl'))
    spath = os.path.join(ddir, 'scores.jsonl')
    done = {s['id'] for s in _read_jsonl(spath) if 'id' in s}
    new = []
    if forecasts:
        bars = day_bars(data, day, extra_bar_dirs)
        for f in forecasts:
            for s in score_forecast(f, bars.get(f['ticker'], [])):
                if s['id'] not in done:
                    done.add(s['id'])
                    new.append(s)
    if new:
        os.makedirs(ddir, exist_ok=True)
        with open(spath, 'a', encoding='utf-8') as fh:
            for s in new:
                fh.write(json.dumps(s, sort_keys=True) + '\n')
        cpath = os.path.join(spec.model_dir(data), 'calibration.json')   # beside the model, as the C++ step reads it
        cal = update_calibration(spec.load_json(cpath, {}) or {}, new)
        _write_atomic(cpath, json.dumps(cal, indent=1, sort_keys=True) + '\n')
    report = report_scores(data, day)
    if ingest:
        ingest_db(data, var)
    if log:
        log(f"{day}: {len(new)} new score lines, {len(forecasts)} forecasts")
    return {'new': len(new), 'report': report}


def report_scores(data: str, day: str) -> dict:
    root = os.path.join(data, 'proc', 'osa_forecast')
    days = sorted(d for d in os.listdir(root) if len(d) == 10 and d <= day) if os.path.isdir(root) else []
    days = [d for d in days if os.path.exists(os.path.join(root, d, 'scores.jsonl'))]
    out = {'day': day, 'updated': datetime.datetime.now().isoformat(timespec='seconds'), 'sessions': {}}
    for sess in spec.SESSIONS:
        node = {}
        for name, n in WINDOWS:
            use = days[-n:]
            lines = [s for d in use for s in _read_jsonl(os.path.join(root, d, 'scores.jsonl'))
                     if s.get('session') == sess]
            node[name] = dict(calibration_score(lines), days=use)
        out['sessions'][sess] = node
    _write_atomic(os.path.join(root, 'forecast_scores.json'), json.dumps(out, indent=1, sort_keys=True) + '\n')
    return out


def ingest_db(data: str, var: str | None = None):
    """osa_forecast_db --once (the object database) when the program is built; quiet when it is not."""
    repo = os.environ.get('OSA_PUBLIC_REPO') or os.path.abspath(os.path.join(os.path.dirname(__file__), *['..'] * 4))
    prog = os.path.join(repo, 'cpp', 'bin', 'osa_forecast_db')
    if not os.path.exists(prog):
        prog = shutil.which('osa_forecast_db') or ''
    if not prog:
        return None
    cmd = [prog, '--once', '--data', data] + (['--var', var] if var else [])
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60).returncode
    except (OSError, subprocess.TimeoutExpired):
        return None
