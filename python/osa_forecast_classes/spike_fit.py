# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
spike_fit.py - the SIP class forecast cone (the spike cone), fitted from every past spike of every SIP pick.

the owner 11/25: SIP stocks (negative EPS, high debt, no cash) grind toward zero on low volume until a catalyst; then
they spike. "the day trades only need a forecast from the start of the spike or somewhere in the dramatic
percentage gains so at most we are looking a 4 hour intervals"; "A 2 week study of a toxic asset will tell us
nothing"; for a beaten-down stock "the only thing that will matter is the daily and 4 hour chart starting the
rebound confirmed with most recent level 2 data".

So the model is not a fit of one stock's history: it pools the spikes of every SIP pick we have bars for
(proc/osa_forecast/inputs/*/bars_5m.csv and proc/osa_forecast/bars/*.csv) and, for each moment of a spike, records
what happened in the next 5 minutes to 4 hours. A forecast looks up the spikes most like the one now (cells, with
fallbacks when a cell is thin).

  python3 spike_fit.py [--data OSA_DATA] [--out var/osa_forecast/spike_model.json] [--min-n 30]

DEV (osa_public, the twin of osa_prod's python/osa_forecast_classes/spike_fit.py, 12/04/2026): --data is the main
root (production's bars, lists and caches, only read); the model is written to DEV's own root, by default
$OSA_DEV_DATA/var/osa_forecast/spike_model.json, and an --out outside $OSA_DEV_DATA is refused (python/osa_devdb.py
check_dev_write). automate/osa_class_cone.sh sip-fit runs it (the SIP manager's sip_spike_fit daily job, 20:20).

THE SPIKE (cpp/osa_sip_cone/cone_spike.h does the same steps; change one, change the other):
  bars: the symbol's 5 minute bars of the day (04:00-20:00 ET) and of the day before, final bars only
  baseline: the median 5 minute volume of the day before (24+ bars), else of the day's bars before the candidate
            (12+ bars); none: no spike
  start s: the first bar of the day with volume >= SPIKE_VOL_X x baseline and close >= SPIKE_RUN x reference
           (reference: the day before's last close, else the day's first open)
  base: the open of bar s
FEATURES at an origin bar k (s <= k, k - s <= 48 bars):
  session  pre (< 09:30) / regular / post (>= 16:00) of the origin bar's start
  age      minutes since s (bucket edges AGE_EDGES)
  run      close_k / base - 1 (RUN_EDGES)
  off      close_k / the highest high since s - 1 (OFF_EDGES: how far it has come off the spike high)
  volr     the mean volume since s / baseline (VOLR_EDGES)
  turn     the daily and 4 hour charts turning up (var/osa_sip/cache/htf/<day>/<SYM>.json when there):
           both / one / none / unknown (daily: the day before's close > its daily EMA9; 4 hour: the last 4 hour bar
           closed before the day > its 4 hour EMA9)
SCALE: rv, the root mean square of the last 12 five-minute log returns up to the origin (cone_model.h
  realized_sigma; at least 3; floor 0.0005, none: 0.004): every return is kept as z = log return / (rv x sqrt(h / 5)),
  so a cell's quantiles fit a quiet and a wild spike alike (held out 11/18-11/25: 80% band 79% at 30 min vs 73% raw)
CALIBRATION: the cells fitted on all but the last CAL_DAYS days, scored on those days: per horizon, the factors that
  widen the 50% and 80% bands to their nominal cover (1 to 2.5); the final cells use every day.
  short    the short interest (Short_Percent_Of_Float of the day's SIP list rows, archive/): SHORT_EDGES, or unknown
  cover    the shares traded since s / the shorted shares (short % x Float_Shares): COVER_EDGES, or unknown
           (the owner 11/25: these stocks are heavily shorted; "the question is when the shorts will have to cover,
           typically causing a massive spike after the first spike")
OUTCOMES from close_k, same day only (to 20:00): log returns at HORIZONS minutes; for each (T1 %, stop %) of the
grid, whether a high reached T1 before a low reached the stop within 240 minutes (both in one bar: the stop);
a new spike high within 60 minutes; the worst dip within 60 minutes; a squeeze leg: a high 10%+ over the spike high
within 240 minutes.
NOTICE: Rules based research from public market data. It is not financial advice.
"""
import argparse
import bisect
import csv
import datetime
import glob
import json
import math
import os
import statistics
import sys
from collections import defaultdict
from pathlib import Path

SPIKE_VOL_X = 8.0
SPIKE_RUN = 1.05
MAX_AGE_BARS = 48
HORIZONS = [5, 15, 30, 60, 120, 240]
AGE_EDGES = [15, 45, 90]                     # minutes: [0,15) [15,45) [45,90) [90,240]
RUN_EDGES = [0.05, 0.15, 0.35, 0.75]
OFF_EDGES = [-0.20, -0.08, -0.02]
VOLR_EDGES = [5.0, 15.0]
T1_GRID = [3, 5, 8, 12, 20, 35, 60]          # percent over the origin price
STOP_GRID = [2, 4, 6, 10, 15, 25]            # percent under it
TAUS = [0.10, 0.25, 0.50, 0.75, 0.90]
CAL_DAYS = 5
SHORT_EDGES = [0.05, 0.15, 0.30]
COVER_EDGES = [0.5, 2.0]
SQUEEZE_X = 1.10
RV_BARS, RV_MIN, SIGMA_FLOOR, SIGMA_DEFAULT = 12, 3, 0.0005, 0.004
LEVELS = [('session', 'age', 'run', 'off', 'volr', 'turn'), ('age', 'run', 'off', 'short', 'cover'),
          ('session', 'age', 'run', 'off', 'volr'), ('age', 'run', 'off', 'volr'), ('age', 'run', 'short', 'cover'),
          ('age', 'run', 'off'), ('age', 'run'), ('age',), ()]


def bucket(x, edges):
    return bisect.bisect_right(edges, x)


def session_of(minute):
    return 'pre' if minute < 570 else ('post' if minute >= 960 else 'regular')


def read_bars(data):
    """{(sym, day): {minute: (o, h, l, c, v)}} from every archived 5 minute bar file (final bars only)."""
    out = defaultdict(dict)
    files = sorted(glob.glob(str(data / 'proc' / 'osa_forecast' / 'inputs' / '*' / 'bars_5m.csv')))
    files += sorted(glob.glob(str(data / 'proc' / 'osa_forecast' / 'bars' / '*.csv')))
    for f in files:
        try:
            for r in csv.DictReader(open(f)):
                if str(r.get('final', '1')).strip().lower() in ('0', 'false', 'no'):
                    continue
                t = (r.get('time_et') or '').strip()
                if len(t) < 16:
                    continue
                try:
                    o, h, l, c = (float(r[k]) for k in ('open', 'high', 'low', 'close'))
                    v = float(r.get('volume') or 0)
                except (ValueError, KeyError):
                    continue
                if min(o, h, l, c) <= 0:
                    continue
                out[(r['symbol'].strip().upper(), t[:10])][int(t[11:13]) * 60 + int(t[14:16])] = (o, h, l, c, v)
        except OSError:
            continue
    return out


def ema_last(closes, n):
    if not closes:
        return None
    k, e = 2.0 / (n + 1), closes[0]
    for c in closes[1:]:
        e = c * k + e * (1 - k)
    return e


def realized_sigma(closes):
    n = len(closes)
    fr = max(n - RV_BARS if n > RV_BARS else 1, 1)
    rs = [math.log(closes[i] / closes[i - 1]) for i in range(fr, n)]
    if len(rs) < RV_MIN:
        return SIGMA_DEFAULT
    return max(math.sqrt(sum(r * r for r in rs) / len(rs)), SIGMA_FLOOR)


def turn_of(data, sym, day):
    """both / one / none / unknown: the daily and 4 hour charts turning up before the day (the HTF cache)."""
    p = data / 'var' / 'osa_sip' / 'cache' / 'htf' / day / f'{sym}.json'
    try:
        doc = json.loads(p.read_text())
    except (OSError, ValueError):
        return 'unknown'
    daily = [b for b in doc.get('daily') or [] if str(b.get('t', ''))[:10] < day]
    m60 = [b for b in doc.get('m60') or [] if str(b.get('t', ''))[:10] < day]
    if len(daily) < 10 or len(m60) < 40:
        return 'unknown'
    dc = [float(b['c']) for b in daily]
    d_up = dc[-1] > ema_last(dc, 9)
    h4 = []                                    # 4 hour closes from the hourly bars (4 at a time, oldest first)
    for i in range(len(m60) % 4, len(m60), 4):
        h4.append(float(m60[i + 3]['c']) if i + 3 < len(m60) else float(m60[-1]['c']))
    h_up = len(h4) >= 9 and h4[-1] > ema_last(h4, 9)
    return 'both' if d_up and h_up else ('one' if d_up or h_up else 'none')


def spike_start(today, prior):
    """(start minute index into today's sorted minutes, baseline volume) or None."""
    mins = sorted(today)
    pv = [prior[m][4] for m in sorted(prior)] if prior else []
    ref = prior[max(prior)][3] if prior else today[mins[0]][0]
    base_prior = statistics.median(pv) if len(pv) >= 24 else None
    for i, m in enumerate(mins):
        base = base_prior
        if base is None:
            if i < 12:
                continue
            base = statistics.median(today[x][4] for x in mins[:i])
        if base and base > 0 and today[m][4] >= SPIKE_VOL_X * base and today[m][3] >= SPIKE_RUN * ref:
            return i, base
    return None


def shorts(data):
    """{(SYM, day): (short fraction of float, float shares)} from every archived SIP day trade list."""
    out = {}
    pats = [data / 'screeners' / 'sip' / 'reports' / 'archive', data / 'var' / 'internal' / 'screeners' / 'sip' / 'reports' / 'archive']
    for d in pats:
        for f in sorted(glob.glob(str(d / '**' / '*daytrade*.csv'), recursive=True)):
            try:
                for r in csv.DictReader(open(f)):
                    t, day = (r.get('Ticker') or '').strip().upper(), str(r.get('Session_Day') or '')[:10]
                    try:
                        si, fl = float(r.get('Short_Percent_Of_Float') or 'nan'), float(r.get('Float_Shares') or 'nan')
                    except ValueError:
                        continue
                    if t and day and si == si and si >= 0:
                        out[(t, day)] = (si, fl if fl == fl and fl > 0 else None)
            except OSError:
                continue
    return out


def short_feats(si, fl, vsum):
    """(short bucket, cover bucket) or 'unknown'"""
    if si is None:
        return 'unknown', 'unknown'
    sb = str(bucket(si, SHORT_EDGES))
    if not fl or si <= 0:
        return sb, 'unknown'
    return sb, str(bucket(vsum / (si * fl), COVER_EDGES))


def events(bars, data):
    """One record per (spike, origin bar): its features and outcomes."""
    out = []
    sh = shorts(data)
    for (sym, day), today in bars.items():
        if len(today) < 6:
            continue
        d = datetime.date.fromisoformat(day)
        prior = None
        for back in range(1, 5):
            pd = (d - datetime.timedelta(days=back)).isoformat()
            if (sym, pd) in bars and len(bars[(sym, pd)]) >= 6:
                prior = bars[(sym, pd)]
                break
        got = spike_start(today, prior)
        if not got:
            continue
        si, base_v = got
        mins = sorted(today)
        base = today[mins[si]][0]
        turn = turn_of(data, sym, day)
        s_int, s_float = sh.get((sym, day), (None, None))
        hi, vsum = 0.0, 0.0
        for k in range(si, min(len(mins), si + MAX_AGE_BARS + 1)):
            m = mins[k]
            o, h, l, c, v = today[m]
            hi = max(hi, h)
            vsum += v
            age = m - mins[si]
            if age > 240:
                break
            rv = realized_sigma([today[x][3] for x in mins[:k + 1]])
            sb, cb = short_feats(s_int, s_float, vsum)
            f = {'short': sb, 'cover': cb, 'session': session_of(m), 'age': bucket(age, AGE_EDGES), 'run': bucket(c / base - 1, RUN_EDGES),
                 'off': bucket(c / hi - 1, OFF_EDGES), 'volr': bucket(vsum / (k - si + 1) / base_v, VOLR_EDGES), 'turn': turn}
            fut = [(x, today[x]) for x in mins[k + 1:] if x - m <= 240]
            rets = {}
            last_min = fut[-1][0] if fut else m
            for hz in HORIZONS:                  # the close of the last bar starting at or before m + hz
                if last_min < m + hz:
                    continue                     # the day (or the data) ends first
                at = [b for x, b in fut if x <= m + hz]
                rets[hz] = math.log((at[-1] if at else today[m])[3] / c) / (rv * math.sqrt(hz / 5.0))
            hits = {}
            for t1 in T1_GRID:
                for st in STOP_GRID:
                    up, dn, res = c * (1 + t1 / 100), c * (1 - st / 100), 0
                    for x, b in fut:
                        if b[2] <= dn:
                            res = 0
                            break
                        if b[1] >= up:
                            res = 1
                            break
                    else:
                        res = 0 if fut else None
                    if res is not None:
                        hits[(t1, st)] = res
            f60 = [b for x, b in fut if x - m <= 60]
            new_high = (1 if any(b[1] > hi for b in f60) else 0) if f60 else None
            dip = (min(b[2] for b in f60) / c - 1) if f60 else None
            squeeze = (1 if any(b[1] >= hi * SQUEEZE_X for x, b in fut) else 0) if fut else None
            out.append({'sym': sym, 'day': day, 'spike': f"{sym}|{day}", 'f': f, 'rets': rets, 'hits': hits,
                        'new_high': new_high, 'dip': dip, 'squeeze': squeeze})
    return out


def quant(xs, t):
    xs = sorted(xs)
    if not xs:
        return None
    p = t * (len(xs) - 1)
    a = int(math.floor(p))
    b = min(a + 1, len(xs) - 1)
    return xs[a] + (xs[b] - xs[a]) * (p - a)


def build_cells(evs, min_n):
    cells = {}
    for lv in LEVELS:
        groups = defaultdict(list)
        for e in evs:
            groups['|'.join(f"{k}={e['f'][k]}" for k in lv)].append(e)
        for key, g in groups.items():
            if len({e['spike'] for e in g}) >= min_n or not lv:
                cells[key] = cell_stats(g)
    return cells


def lookup(cells, f, pred):
    for lv in LEVELS:
        key = '|'.join(f"{k}={f[k]}" for k in lv)
        if key in cells and pred(cells[key]):
            return cells[key]
    return None


def calibrate(evs, min_n):
    """{h: {c50, c80}}: fit on all but the last CAL_DAYS days, widen to the nominal cover on those days."""
    days = sorted({e['day'] for e in evs})
    if len(days) <= CAL_DAYS + 5:
        return {}
    cut = days[-CAL_DAYS]
    cells = build_cells([e for e in evs if e['day'] < cut], min_n)
    out = {}
    for h in HORIZONS:
        hk, devs = str(h), []
        for e in evs:
            if e['day'] < cut or h not in e['rets']:
                continue
            c = lookup(cells, e['f'], lambda x: hk in x['h'])
            if c:
                q = c['h'][hk]['q']
                devs.append((e['rets'][h] - q[2], q[2] - q[1], q[3] - q[2], q[2] - q[0], q[4] - q[2]))
        if len(devs) < 200:
            continue
        def factor(inner, nominal):
            lo, hi = 1.0, 2.5
            for _ in range(40):
                mid = (lo + hi) / 2
                cov = sum(1 for d in devs if -mid * d[1 + 2 * inner] <= d[0] <= mid * d[2 + 2 * inner]) / len(devs)
                lo, hi = (mid, hi) if cov < nominal else (lo, mid)
            return round(hi, 4)
        out[hk] = {'c50': factor(0, 0.50), 'c80': factor(1, 0.80), 'n': len(devs)}
    return out


def cell_stats(evs):
    st = {'n': len(evs), 'spikes': len({e['spike'] for e in evs})}
    hz = {}
    for h in HORIZONS:
        r = [e['rets'][h] for e in evs if h in e['rets']]
        if len(r) >= 10:
            hz[str(h)] = {'n': len(r), 'q': [round(quant(r, t), 6) for t in TAUS], 'p_up': round(sum(1 for x in r if x > 0) / len(r), 4)}
    st['h'] = hz
    grid = []
    for t1 in T1_GRID:
        row = []
        for s in STOP_GRID:
            v = [e['hits'][(t1, s)] for e in evs if (t1, s) in e['hits']]
            row.append(round(sum(v) / len(v), 4) if len(v) >= 10 else None)
        grid.append(row)
    st['hit'] = grid
    nh = [e['new_high'] for e in evs if e['new_high'] is not None]
    st['new_high'] = round(sum(nh) / len(nh), 4) if len(nh) >= 10 else None
    sq = [e['squeeze'] for e in evs if e.get('squeeze') is not None]
    st['squeeze'] = round(sum(sq) / len(sq), 4) if len(sq) >= 10 else None
    dp = [e['dip'] for e in evs if e['dip'] is not None]
    st['dip_q50'] = round(quant(dp, 0.5), 6) if len(dp) >= 10 else None
    return st


def main(argv=None):
    ap = argparse.ArgumentParser(prog='spike_fit')
    ap.add_argument('--data', default=os.environ.get('OSAdata', str(Path.home() / 'osa_data')))
    ap.add_argument('--out', default='')
    ap.add_argument('--min-n', type=int, default=30, help='the fewest distinct spikes a cell needs')
    a = ap.parse_args(argv)
    data = Path(a.data)
    # DEV: the model goes to DEV's root, never the main root (production's); checked before any work
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))       # python/: osa_devdb.py
    import osa_devdb
    out = Path(a.out) if a.out else osa_devdb.dev_root() / 'var' / 'osa_forecast' / 'spike_model.json'
    try:
        osa_devdb.check_dev_write(out)
    except osa_devdb.DevWriteRefused as error:
        print(f'ERROR - {error}', file=sys.stderr)
        return 1
    bars = read_bars(data)
    evs = events(bars, data)
    cal = calibrate(evs, a.min_n)
    cells = build_cells(evs, a.min_n)
    doc = {'format': 2, 'scale': 'z = log return / (rv x sqrt(h / 5))', 'calibration': cal, 'class': 'SIP', 'kind': 'spike', 'fit_date': datetime.date.today().isoformat(),
           'symbol_days': len(bars), 'spikes': len({e['spike'] for e in evs}), 'events': len(evs),
           'days': sorted({k[1] for k in bars}), 'spike_vol_x': SPIKE_VOL_X, 'spike_run': SPIKE_RUN,
           'horizons': HORIZONS, 'taus': TAUS, 'age_edges': AGE_EDGES, 'run_edges': RUN_EDGES, 'off_edges': OFF_EDGES,
           'volr_edges': VOLR_EDGES, 'short_edges': SHORT_EDGES, 'cover_edges': COVER_EDGES, 'squeeze_x': SQUEEZE_X, 't1_grid': T1_GRID, 'stop_grid': STOP_GRID, 'levels': [list(x) for x in LEVELS],
           'min_spikes': a.min_n, 'cells': cells}
    doc['days'] = [doc['days'][0], doc['days'][-1]] if doc['days'] else []
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + '\n')
    tmp.replace(out)
    print(json.dumps({'spike_model': str(out), 'spikes': doc['spikes'], 'events': doc['events'], 'cells': len(cells)}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
