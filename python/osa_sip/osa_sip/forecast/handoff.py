# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP run's hand-off to the forecast cone: the Python port of osa_prod's cpp/osa_sip_run/sip_run_cone.h.

After every list is written the run writes the cone's inputs and starts the cone (forecast/cone.py) detached, never
waited for: the cone's own failure can never block or change the lists or the trader.

  <data>/proc/osa_forecast/inputs/<stamp>/bars_5m.csv   every pick + SPY: the run's intraday bars, today from 04:00 to
      the last closed bar and the prior regular session (symbol,time_et,open,high,low,close,volume,final; time_et =
      bar start, US Eastern). Internal: vendor bars never go to the website, so not under screeners/.
  <data>/proc/osa_forecast/inputs/<stamp>/windows.json  per pick and list: the entry / peak / bounce windows (minutes)
      and the run-up / dip percentiles (the typical path).

Off unless OSA_SIP_CONE=on or the file <data>/var/osa_sip_run_cpp/cone.on exists (OSA_SIP_CONE=off wins), the same
switch as osa_prod's C++ run. The cone runs under `timeout 20`; a waiter process appends its exit code to
<data>/logs/osa_sip_cone.log and the cone's own output goes to <data>/logs/osa_sip_cone.out, as in osa_prod.

The bars are the run's own answers as the C++ run reads them from its inputs folder (run_inputs.write: bars.jsonl, the
history answers plus the Finviz quote-store fallback lines, run_inputs.finviz_fallback), so both runs give the cone
the same file on the same recorded run (run_parity.py stage cone).
"""

from __future__ import annotations

import datetime
import json
import math
import re
import os
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

KEYS = ("Entry_Window_Min", "Peak_Window_Min", "Bounce_Window_Min", "Runup_P50", "Runup_P70", "Runup_P85",
        "Runup_P95", "Dip_P40", "Dip_P75", "Dip_P90", "Profile_Days", "Session_Phase")
TIMEOUT_SEC = 20


def enabled(data_root, env=None) -> bool:
    """cone_enabled(): OSA_SIP_CONE on / off wins, else the file <data>/var/osa_sip_run_cpp/cone.on."""
    env = os.environ if env is None else env
    v = (env.get('OSA_SIP_CONE') or '').lower()
    if v in ('off', '0', 'no'):
        return False
    if v in ('on', '1', 'yes'):
        return True
    return (Path(data_root) / 'var' / 'osa_sip_run_cpp' / 'cone.on').exists()


def _cell(x) -> str:
    """printf %.10g; a missing value (NaN in the C++ run) is empty."""
    return '' if x is None or x != x else '%.10g' % x


def _num(j: dict, k: str):
    x = j.get(k)
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


ET = ZoneInfo('America/New_York')


def _local(ts):
    """(yyyymmdd, hour, minute) in US Eastern (the C++ run sets TZ=America/New_York: use_market_tz)."""
    x = datetime.datetime.fromtimestamp(ts, ET)
    return x.year * 10000 + x.month * 100 + x.day, x.hour, x.minute


def _jstr(j: dict, k: str) -> str:
    v = j.get(k)
    return v if isinstance(v, str) else ''


def minute_bars(lines) -> dict:
    """RunBars.minute: {"SYM|period|interval": [feed line, ...]} of the intraday ("k" != "d") lines, in their order.
    lines: bars.jsonl lines (text or dicts)."""
    out = {}
    for line in lines:
        if isinstance(line, str):
            if not line:
                continue
            try:
                line = json.loads(line)
            except ValueError:
                continue
        if not isinstance(line, dict) or _jstr(line, 'k') == 'd':
            continue
        out.setdefault(f"{_jstr(line, 's')}|{_jstr(line, 'p')}|{_jstr(line, 'i')}", []).append(line)
    return out


def bars_csv(minute: dict, symbols, interval: str, now_s: float) -> str:
    """bars_5m.csv: write_cone_inputs() step for step (the times in US Eastern whatever the process TZ)."""
    want = {'SPY'} | set(symbols)
    step = 300
    m = re.match(r'\s*([+-]?\d+)', interval)              # atoi
    n = int(m.group(1)) if m else 0
    if n > 0:
        step = n * (3600 if 'h' in interval else 60)
    by: dict = {}
    for key in sorted(minute, key=lambda k: k.encode()):          # std::map order: bytewise
        a, b = key.find('|'), key.rfind('|')
        if a < 0 or b == a:
            continue
        sym, iv = key[:a], key[b + 1:]
        if iv != interval or sym not in want:
            continue
        for j in minute[key]:
            ts = j.get('ts')
            if not isinstance(ts, (int, float)) or isinstance(ts, bool):
                continue
            f = j.get('f', 1)
            by.setdefault(sym, {})[int(ts)] = (int(ts), _num(j, 'o'), _num(j, 'h'), _num(j, 'l'), _num(j, 'c'),
                                               _num(j, 'v'), int(f) if isinstance(f, (int, float)) else 1)
    today = _local(math.floor(float(int(now_s * 1e9)) / 1e9))[0]
    csv = ["symbol,time_et,open,high,low,close,volume,final\n"]
    for sym in sorted(by, key=lambda s: s.encode()):
        bars = by[sym]
        local = {ts: _local(ts) for ts in bars}
        prior = 0
        for ts in sorted(bars):
            d, hh, mm = local[ts]
            m = hh * 60 + mm
            if d < today and 570 <= m < 960 and d > prior:
                prior = d
        for ts in sorted(bars):
            d, hh, mm = local[ts]
            m = hh * 60 + mm
            is_today = d == today and m >= 240 and float(ts + step) <= now_s
            before = prior and d == prior and 570 <= m < 960
            if not is_today and not before:
                continue
            _, o, h, lo, c, v, f = bars[ts]
            t = f"{d // 10000:04d}-{d // 100 % 100:02d}-{d % 100:02d} {hh:02d}:{mm:02d}"
            csv.append(f"{sym},{t},{_cell(o)},{_cell(h)},{_cell(lo)},{_cell(c)},{_cell(v)},{f}\n")
    return ''.join(csv)


def _plain(v):
    """A row value as nlohmann holds it: tuples as lists, NaN / inf as null, numpy scalars as numbers."""
    if v is None or isinstance(v, (str, bool)):
        return v
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if hasattr(v, 'item') and not isinstance(v, (int, float)):
        try:
            v = v.item()
        except (TypeError, ValueError):
            return str(v)
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    try:
        import pandas as pd
        if v is pd.NaT or (pd.isna(v) is True):
            return None
    except (ImportError, TypeError, ValueError):
        pass
    return str(v)


def windows_json(picks) -> str:
    """windows.json: one object per (list, row) pick, keys in osa_prod's order (ordered_json: Ticker, List, KEYS),
    dump(1) and a newline."""
    out = []
    for lst, row in picks:
        o = {'Ticker': _plain(row.get('Ticker')) if row.get('Ticker') is not None else '', 'List': lst}
        if not isinstance(o['Ticker'], str):
            o['Ticker'] = ''
        for k in KEYS:
            o[k] = _plain(row[k]) if k in row else None
        out.append(o)
    return json.dumps(out, indent=1, ensure_ascii=False) + '\n'


def write_inputs(data_root, stamp: str, picks, lines, interval: str, now_s: float) -> Path:
    """The two files; raises OSError on a write error. picks: [(list name, row)]: the day list as 'day', then the
    session list under its phase. lines: the run's bars.jsonl lines."""
    root = Path(data_root)
    folder = root / 'proc' / 'osa_forecast' / 'inputs' / stamp
    folder.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(root / 'proc' / 'osa_forecast', 0o700)
    except OSError:
        pass
    symbols = [r.get('Ticker') if isinstance(r.get('Ticker'), str) else '' for _, r in picks]
    for name, body in (('bars_5m.csv', bars_csv(minute_bars(lines), symbols, interval, now_s)),
                       ('windows.json', windows_json(picks))):
        tmp = folder / (name + '.tmp')
        with open(tmp, 'w', encoding='utf-8', newline='') as fh:
            fh.write(body)
        os.replace(tmp, folder / name)
    return folder


def cone_command(stamp: str, phase: str, data_root) -> list:
    """The cone (forecast/cone.py, its own osa_sip_cone arguments), as osa_prod starts cpp/bin/osa_sip_cone."""
    return [sys.executable, '-m', 'osa_sip.forecast.cone', '--stamp', stamp, '--phase', phase,
            '--data', str(data_root)]


_WAITER = r'''
out="$1"; log="$2"; stamp="$3"; phase="$4"; shift 4
timeout %d "$@" >> "$out" 2>&1 < /dev/null
rc=$?
note=""
[ "$rc" = 124 ] && note=" (timed out at %d s)"
echo "${stamp} ${phase} exit ${rc}${note}" >> "$log"
''' % (TIMEOUT_SEC, TIMEOUT_SEC)


def spawn(stamp: str, phase: str, data_root, command: list | None = None) -> subprocess.Popen | None:
    """spawn_cone(): a waiter in its own session runs `timeout 20 <cone>`, then appends '<stamp> <phase> exit <rc>' to
    logs/osa_sip_cone.log. Never waited for, never raises (None when it could not start)."""
    root = Path(data_root)
    try:
        (root / 'logs').mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        pkg = str(Path(__file__).resolve().parents[2])           # python/osa_sip: osa_sip importable in the child
        env['PYTHONPATH'] = pkg + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
        return subprocess.Popen(['/bin/sh', '-c', _WAITER, 'osa_sip_cone_waiter', str(root / 'logs' / 'osa_sip_cone.out'),
                                 str(root / 'logs' / 'osa_sip_cone.log'), stamp, phase]
                                + list(command or cone_command(stamp, phase, root)),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True, close_fds=True, env=env)
    except Exception:       # noqa: BLE001 - the cone never fails the run
        return None


def run_lines(history: dict, settings: dict, now, data_dir) -> list:
    """The bars.jsonl lines the C++ run would read for this run (run_inputs.write's bar lines, plus the Finviz
    quote-store fallback lines of run_inputs.finviz_fallback). history: the recorder's {(sym, period, interval,
    prepost): (kind, frame)}."""
    from .. import run_inputs
    fv, _ = run_inputs.finviz_fallback({'settings': settings, 'history': history, 'now': now}, data_dir)
    lines = []
    for (symbol, period, interval, _prepost), (kind, value) in {**history, **fv}.items():
        if kind != 'error' and value is not None:
            lines += run_inputs.bar_lines(symbol, period, interval, value)
    return lines


def forecast_cone(data_root, stamp: str, phase: str, picks, lines, interval: str, now_s: float, log=None,
                  env=None, command: list | None = None):
    """The whole hand-off, after the run's outputs: never raises, never changes the run's outcome. Returns the cone
    process (None: off, or the inputs not written)."""
    if not enabled(data_root, env):
        return None
    try:
        write_inputs(data_root, stamp, picks, lines, interval, now_s)
    except Exception as error:      # noqa: BLE001
        if log is not None:
            log.warning("forecast cone inputs not written: %s", error)
        return None
    return spawn(stamp, phase, data_root, command)
