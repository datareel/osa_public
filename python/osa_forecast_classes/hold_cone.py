# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
hold_cone.py - the TAM and FAM class forecast cones (the owner 11/25: "lets produce 3 cone classes SIP, TAM, and FAM").

  python3 hold_cone.py --class tam|fam [--data OSA_DATA] [--out OSA_DEV_DATA] [--refit] [--print]

DEV (osa_public, the twin of osa_prod's python/osa_forecast_classes/hold_cone.py, 12/04/2026): --data is the main root
(production's TAM / FAM bars, top 10 lists and Level 2 reads, only read); everything is written to DEV's own root,
--out (default $OSA_DEV_DATA, ~/osa_public_data): the model <out>/var/osa_forecast/<class>_model.json, the cone
<out>/var/internal/screeners/<class>/reports/forecast/ and the options' open interest record
<out>/var/osa_options/oi. An --out outside $OSA_DEV_DATA is refused (python/osa_devdb.py check_dev_write) before any
work. The model, the cone and the page are osa_prod's: the same fixtures give the same files
(python/osa_sip/tests/test_hold_cone.py runs both). automate/osa_class_cone.sh tam|fam runs it (DEV's hold manager,
after each ok full or follow run of the main core).

TAM (medium risk, held days to weeks): "a longer chart study is useful". FAM (positive EPS, blue chip or near):
"the 2 week history means the most". Level 2 matters only on the sell day (reported, not in the odds).

THE MODEL (one per class, refit once a day): every trading day of every stock in the class's daily bars
(var/osa_hold/<class>/bars_latest.json, the hold run's own Yahoo history: TAM about 1.5 years, FAM 5 years) is a
sample. At its close:
  rv     the root mean square of the daily log returns over RV_DAYS (TAM 20; FAM 10, the last 2 weeks)
  trend  above both the 50 and 200 day averages / between / under both          (up / mixed / down)
  mom    the 2 week (10 day) return / (rv x sqrt(10)): MOM_EDGES                 (the last 2 weeks)
  dd     the close / its 52 week high - 1: DD_EDGES                               (how beaten down)
The outcomes: z = the log return to each horizon / (rv x sqrt(days)); for each (Sell 1 %, stop %) of the grid,
whether a daily high reached Sell 1 before a daily low reached the stop within the longest horizon (both in one day:
the stop). Cells: (trend, mom, dd), then (trend, mom), (trend), all; a cell needs MIN_N samples. Calibration: the
cells fitted without the last CAL_DAYS days, scored on them, widen the 50% / 80% bands to their nominal cover.
THE CONE of each top 10 stock (var/internal/screeners/<class>/reports/<class>_top10.csv): from its last close, the
price quantiles at each horizon (z x rv x sqrt(days)), its odds of Sell 1 before the stop from its own plan, and
the latest Level 2 read (sell day only). Writes var/internal/screeners/<class>/reports/forecast/
<class>_forecast_latest.json and <class>_forecast_<stamp>.json; the model var/osa_forecast/<class>_model.json.
NOTICE: Rules based research from public market data. It is not financial advice.
"""
import argparse
import bisect
import csv
import datetime
import json
import math
import os
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))       # python/: osa_devdb.py
import osa_devdb  # noqa: E402

CLASSES = {
    'tam': {'horizons': [1, 3, 5, 10, 20], 'rv_days': 20, 'label': 'TAM: days to weeks', 'option_days': 30},
    'fam': {'horizons': [5, 10, 20, 40, 60], 'rv_days': 10, 'label': 'FAM: weeks, the last 2 weeks weighted most', 'option_days': 60},
}


def options_of(sym, price, days, oi_root=None):
    """The option chain read (the owner 11/25: "lets not forget the options chains for TAM and FAM"): python/osa_options/
    options_flow.py on the contracts expiring within `days` days: call / put volume, ratio, near the money, the
    busiest strikes, a heavy_calls / heavy_puts / balanced / thin tag. None without the Alpaca keys or on a failure."""
    key, secret = os.environ.get('APCA_API_KEY_ID', ''), os.environ.get('APCA_API_SECRET_KEY', '')
    if not key or not secret:
        return None
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'osa_options'))
        import options_flow as of
        day = datetime.date.today().isoformat()
        rec = of.read(of.snapshots(sym.replace('-', '.'), day, key, secret, days), price, day, {})   # BRK-B -> BRK.B
        # DEV: the open interest record is DEV's (<out>/var/osa_options/oi; options_flow.oi_change checks it)
        oi = of.oi_change(Path(oi_root or osa_devdb.dev_root()), sym.replace('-', '.'), day)
        if oi:
            rec['oi'] = oi
        return rec
    except Exception as e:      # noqa: BLE001 - best effort: never stops the cone
        return {'error': type(e).__name__}
MOM_EDGES = [-1.0, 0.0, 1.0]
DD_EDGES = [-0.30, -0.10]
T1_GRID = [2, 4, 7, 10, 15, 25, 40]
STOP_GRID = [2, 4, 7, 10, 15, 25]
TAUS = [0.10, 0.25, 0.50, 0.75, 0.90]
LEVELS = [('trend', 'mom', 'dd'), ('trend', 'mom'), ('trend',), ()]
MIN_N = 300
CAL_DAYS = 40
NORMAL_Z = [-1.2815515655446004, -0.6744897501960817, 0.0, 0.6744897501960817, 1.2815515655446004]


def rms(rs):
    return math.sqrt(sum(r * r for r in rs) / len(rs)) if rs else None


def sma(c, n):
    return sum(c[-n:]) / n if len(c) >= n else None


def features(closes, highs, rv_days):
    """(features, rv) at the last close, or (None, None) with too little history."""
    if len(closes) < 60:
        return None, None
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - rv_days, len(closes))]
    rv = max(rms(rets) or 0, 0.002)
    c = closes[-1]
    s50, s200 = sma(closes, 50), sma(closes, 200)
    above = [c > s for s in (s50, s200) if s]
    trend = 'up' if above and all(above) else ('down' if above and not any(above) else 'mixed')
    mom = math.log(c / closes[-11]) / (rv * math.sqrt(10))
    dd = c / max(highs[-252:]) - 1
    return {'trend': trend, 'mom': bisect.bisect_right(MOM_EDGES, mom), 'dd': bisect.bisect_right(DD_EDGES, dd)}, rv


def load_bars(data, cls):
    doc = json.loads((data / 'var' / 'osa_hold' / cls / 'bars_latest.json').read_text())
    out = {}
    for sym, rows in (doc.get('1d') or {}).items():
        rows = [r for r in rows if r and len(r) >= 5 and all(isinstance(x, (int, float)) and x > 0 for x in r[1:5])]
        if len(rows) >= 80:
            out[sym] = rows
    return out


def features_at(closes, highs, lr, csum, i, rv_days):
    """features() at index i without copying (lr: daily log returns, lr[j] = log(c[j] / c[j - 1]); csum: prefix sums)."""
    if i < 59:
        return None, None
    rv = max(rms(lr[i - rv_days + 1:i + 1]) or 0, 0.002)
    c = closes[i]
    s50 = (csum[i + 1] - csum[i + 1 - 50]) / 50 if i + 1 >= 50 else None
    s200 = (csum[i + 1] - csum[i + 1 - 200]) / 200 if i + 1 >= 200 else None
    above = [c > x for x in (s50, s200) if x]
    trend = 'up' if above and all(above) else ('down' if above and not any(above) else 'mixed')
    mom = math.log(c / closes[i - 10]) / (rv * math.sqrt(10))
    dd = c / max(highs[max(0, i - 251):i + 1]) - 1
    return {'trend': trend, 'mom': bisect.bisect_right(MOM_EDGES, mom), 'dd': bisect.bisect_right(DD_EDGES, dd)}, rv


def samples(bars, spec):
    hz, rvd = spec['horizons'], spec['rv_days']
    longest = max(hz)
    out = []
    for sym, rows in bars.items():
        closes = [r[4] for r in rows]
        highs = [r[2] for r in rows]
        lows = [r[3] for r in rows]
        lr = [0.0] + [math.log(closes[j] / closes[j - 1]) for j in range(1, len(closes))]
        csum = [0.0]
        for c in closes:
            csum.append(csum[-1] + c)
        for i in range(60, len(rows) - 1):
            f, rv = features_at(closes, highs, lr, csum, i, rvd)
            if not f:
                continue
            c = closes[i]
            z = {}
            for h in hz:
                if i + h < len(rows):
                    z[h] = math.log(closes[i + h] / c) / (rv * math.sqrt(h))
            hits = {}
            if i + longest < len(rows):
                rmax, rmin, mh, ml = [], [], 0.0, float('inf')
                for j in range(i + 1, i + longest + 1):          # the running high (rising) and low (falling)
                    mh, ml = max(mh, highs[j]), min(ml, lows[j])
                    rmax.append(mh)
                    rmin.append(-ml)
                first_dn = {st: bisect.bisect_left(rmin, -c * (1 - st / 100)) for st in STOP_GRID}
                for t1 in T1_GRID:
                    fu = bisect.bisect_left(rmax, c * (1 + t1 / 100))
                    for st in STOP_GRID:
                        hits[(t1, st)] = 1 if fu < longest and fu < first_dn[st] else 0
            out.append({'sym': sym, 'day': rows[i][0], 'f': f, 'z': z, 'hits': hits})
    return out


def quant(xs, t):
    xs = sorted(xs)
    p = t * (len(xs) - 1)
    a = int(math.floor(p))
    b = min(a + 1, len(xs) - 1)
    return xs[a] + (xs[b] - xs[a]) * (p - a)


def cell_stats(ss, hz):
    st = {'n': len(ss), 'h': {}}
    for h in hz:
        v = [s['z'][h] for s in ss if h in s['z']]
        if len(v) >= 50:
            st['h'][str(h)] = {'n': len(v), 'q': [round(quant(v, t), 5) for t in TAUS], 'p_up': round(sum(1 for x in v if x > 0) / len(v), 4)}
    grid = []
    for t1 in T1_GRID:
        row = []
        for s in STOP_GRID:
            v = [x['hits'][(t1, s)] for x in ss if (t1, s) in x['hits']]
            row.append(round(sum(v) / len(v), 4) if len(v) >= 50 else None)
        grid.append(row)
    st['hit'] = grid
    return st


def build_cells(ss, hz):
    cells = {}
    for lv in LEVELS:
        g = defaultdict(list)
        for s in ss:
            g['|'.join(f"{k}={s['f'][k]}" for k in lv)].append(s)
        for key, v in g.items():
            if len(v) >= MIN_N or not lv:
                cells[key] = cell_stats(v, hz)
    return cells


def lookup(cells, f, pred):
    for lv in LEVELS:
        key = '|'.join(f"{k}={f[k]}" for k in lv)
        if key in cells and pred(cells[key]):
            return key, cells[key]
    return None, None


def calibrate(ss, hz):
    days = sorted({s['day'] for s in ss})
    if len(days) <= CAL_DAYS + 60:
        return {}
    cut = days[-CAL_DAYS]
    cells = build_cells([s for s in ss if s['day'] < cut], hz)
    out = {}
    for h in hz:
        hk, devs = str(h), []
        for s in ss:
            if s['day'] < cut or h not in s['z']:
                continue
            _, c = lookup(cells, s['f'], lambda x: hk in x['h'])
            if c:
                q = c['h'][hk]['q']
                devs.append((s['z'][h] - q[2], q[2] - q[1], q[3] - q[2], q[2] - q[0], q[4] - q[2]))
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


def fit(data, cls, out=None):
    spec = CLASSES[cls]
    bars = load_bars(data, cls)
    ss = samples(bars, spec)
    model = {'format': 1, 'class': cls.upper(), 'kind': 'daily', 'fit_date': datetime.date.today().isoformat(),
             'stocks': len(bars), 'samples': len(ss), 'horizons_days': spec['horizons'], 'rv_days': spec['rv_days'],
             'mom_edges': MOM_EDGES, 'dd_edges': DD_EDGES, 't1_grid': T1_GRID, 'stop_grid': STOP_GRID, 'taus': TAUS,
             'levels': [list(x) for x in LEVELS], 'calibration': calibrate(ss, spec['horizons']),
             'cells': build_cells(ss, spec['horizons'])}
    p = Path(out or osa_devdb.dev_root()) / 'var' / 'osa_forecast' / f'{cls}_model.json'      # DEV's
    osa_devdb.check_dev_write(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(model, indent=1, sort_keys=True) + '\n')
    tmp.replace(p)
    return model


def grid_odds(model, cell, t1_pct, stop_pct):
    g, tg, sg = cell['hit'], model['t1_grid'], model['stop_grid']
    def loc(grid, x):
        x = max(grid[0], min(grid[-1], x))
        a = 0
        while a + 1 < len(grid) - 1 and grid[a + 1] < x:
            a += 1
        return a, (x - grid[a]) / (grid[a + 1] - grid[a])
    ta, tw = loc(tg, t1_pct)
    sa, sw = loc(sg, stop_pct)
    tb, sb = min(ta + 1, len(tg) - 1), min(sa + 1, len(sg) - 1)
    v = [g[ta][sa], g[ta][sb], g[tb][sa], g[tb][sb]]
    if any(x is None for x in v):
        return None
    return (1 - tw) * ((1 - sw) * v[0] + sw * v[1]) + tw * ((1 - sw) * v[2] + sw * v[3])


def num(x):
    try:
        v = float(x)
        return v if math.isfinite(v) and v > 0 else None
    except (TypeError, ValueError):
        return None


def level2_of(data, sym):
    """The newest Level 2 labels of the ticker today (proc/osa_forecast/<day>/level2.jsonl)."""
    p = data / 'proc' / 'osa_forecast' / datetime.date.today().isoformat() / 'level2.jsonl'
    best = None
    try:
        for line in open(p):
            if f'"{sym}"' in line:
                try:
                    x = json.loads(line)
                    if x.get('ticker') == sym:
                        best = x
                except ValueError:
                    pass
    except OSError:
        return None
    if not best:
        return None
    return {k: best.get(k) for k in ('time', 'full_book', 'imbalance', 'spread', 'sell_wall_price_up', 'buy_wall_price_down', 'turnover_vs_spread', 'tape_side')}


SELL_NEAR_PCT = 3.0          # a held stock within this % of its stop or its next sell is "a sale day" candidate


def session_now():
    n = datetime.datetime.now()
    return n.weekday() < 5 and 4 * 60 <= n.hour * 60 + n.minute < 20 * 60


def live_book(data, tickers):
    """{ticker: {text, read}} from cpp/bin/osa_trader book-read (the 50-level book in words; OSA_DEPTH_APP_KEY,
    which osa_class_cone.sh sets when etc/book_depth.on is there); {} without the key or out of session."""
    if not tickers or not os.environ.get('OSA_DEPTH_APP_KEY') or not session_now():
        return {}
    import subprocess
    repo = Path(os.environ.get('OSA_REPO') or Path(__file__).resolve().parents[2])
    try:
        r = subprocess.run([str(repo / 'cpp' / 'bin' / 'osa_trader'), 'book-read'] + tickers[:15], capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    out = {}
    for line in (r.stdout or '').splitlines():
        try:
            x = json.loads(line)
            out[x['ticker']] = {'text': x.get('text'), 'read': x.get('read')}
        except (ValueError, KeyError):
            pass
    return out


def sale_hint(kind, read):
    """the owner 11/25: on the day of a sale, Level 2 to maximize the gain (a sale at a profit) or to minimize the loss (at a
    loss). A rules-based hint from the full-book read, not advice."""
    fb = (read or {}).get('full_book') or 'unknown'
    if fb == 'unknown':
        return 'no Level 2 read'
    if kind == 'loss':
        if fb.startswith('sellers'):
            return 'sellers lead the full book: the price tends to drop, a loss sale sooner rather than later limits it'
        if fb.startswith('buyers'):
            return 'buyers lead the full book: a bounce is likelier, a limit nearer the ask may cut the loss'
        return 'the book is balanced: no edge either way'
    if fb.startswith('buyers'):
        return 'buyers lead the full book: the price tends to rise, holding the sell limit at or over the target may get more'
    if fb.startswith('sellers'):
        return 'sellers lead the full book: taking the gain now protects it'
    return 'the book is balanced: no edge either way'


def evaluate(data, cls, model, out=None):
    spec = CLASSES[cls]
    bars = load_bars(data, cls)
    reports = data / 'var' / 'internal' / 'screeners' / cls / 'reports'
    rows = list(csv.DictReader(open(reports / f'{cls}_top10.csv')))
    # the held stocks near a stop or a sell: a live book read (the day of a sale)
    near = {}
    for r in rows:
        sym, px = (r.get('Ticker') or '').strip().upper(), num(r.get('Price'))
        held = str(r.get('Status') or '').upper().startswith('HOLD') or num(r.get('Held'))
        if not (sym and px and held):
            continue
        stop = num(r.get('Stop'))
        sells = [num(r.get(k)) for k in ('Sell_1', 'Sell_2', 'Sell_3') if num(r.get(k)) and not r.get(k + '_Hit')]
        if stop and (px / stop - 1) * 100 <= SELL_NEAR_PCT:
            near[sym] = 'loss' if num(r.get('Average_Cost')) and stop < num(r.get('Average_Cost')) else 'gain'
        elif sells and (1 - px / min(sells)) * 100 <= SELL_NEAR_PCT:
            near[sym] = 'gain'
    books = live_book(data, sorted(near))
    out = []
    for r in rows:
        sym = (r.get('Ticker') or '').strip().upper()
        b = bars.get(sym)
        if not b:
            continue
        closes, highs = [x[4] for x in b], [x[2] for x in b]
        f, rv = features(closes, highs, spec['rv_days'])
        if not f:
            continue
        p0 = closes[-1]
        hz_out, key0 = {}, None
        for h in spec['horizons']:
            hk = str(h)
            key, c = lookup(model['cells'], f, lambda x: hk in x['h'])
            if not c:
                continue
            key0 = key0 or key
            q = c['h'][hk]['q']
            # a horizon too long to score on the calibration days takes the longest scored horizon's factors
            calm = model.get('calibration', {})
            done = [int(k) for k in calm if int(k) <= h]
            cal = calm.get(hk) or (calm.get(str(max(done))) if done else {}) or {}
            c50, c80 = cal.get('c50', 1.0), cal.get('c80', 1.0)
            md = q[2]
            z = [md - c80 * (md - q[0]), md - c50 * (md - q[1]), md, md + c50 * (q[3] - md), md + c80 * (q[4] - md)]
            sc = rv * math.sqrt(h)
            node = {k: round(p0 * math.exp(zz * sc), 4) for k, zz in zip(('q10', 'q25', 'q50', 'q75', 'q90'), z)}
            node.update({'cut': False, 'days': h, 'sigma': round((z[4] - z[0]) * sc / (2 * 1.2815515655446004), 6),
                         'base': [round(p0 * math.exp(nz * sc), 4) for nz in NORMAL_Z], 'p_up': c['h'][hk]['p_up']})
            hz_out[hk] = node
        stop, t1 = num(r.get('Stop')), num(r.get('Sell_1'))
        p_t1 = None
        if stop and t1 and t1 > p0 > stop:
            _, c = lookup(model['cells'], f, lambda x: grid_odds(model, x, (t1 / p0 - 1) * 100, (1 - stop / p0) * 100) is not None)
            if c:
                p_t1 = round(grid_odds(model, c, (t1 / p0 - 1) * 100, (1 - stop / p0) * 100), 4)
        opts = options_of(sym, p0, spec['option_days'], out)
        out.append({'options': opts, 'ticker': sym, 'class': cls.upper(), 'model': 'daily', 'origin_time': b[-1][0], 'origin_price': round(p0, 4),
                    'rv_daily': round(rv, 5), 'features': f, 'cell': key0, 'horizons': hz_out, 'p_t1_first': p_t1,
                    'window_days': max(spec['horizons']), 'baseline': not hz_out,
                    'levels': {'entry_low': num(r.get('Entry_Low')), 'entry_high': num(r.get('Entry_High')), 'stop': stop,
                               't1': t1, 't2': num(r.get('Sell_2')), 't3': num(r.get('Sell_3'))},
                    'status': r.get('Status'), 'sale_day': near.get(sym),
                    'level2_sell_day': ({'text': books[sym]['text'], 'full_book': (books[sym].get('read') or {}).get('full_book'),
                                         'hint': sale_hint(near[sym], books[sym].get('read'))} if sym in books else level2_of(data, sym))})
    return out


def draw_charts(data, cls, picks, out_dir, days_back=90):
    """One PNG per pick: the last days_back daily candles, the cone fan to its last horizon (the 80% and 50% bands
    and the median), the plan's entry zone, stop and sells. charts/<cls>_forecast_<TICKER>.png. Best effort."""
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
    except ImportError:
        return 0
    bars = load_bars(data, cls)
    cdir = out_dir / 'charts'
    cdir.mkdir(parents=True, exist_ok=True)
    drawn = 0
    for p in picks:
        b = bars.get(p['ticker'])
        if not b or not p['horizons']:
            continue
        b = b[-days_back:]
        fig, ax = plt.subplots(figsize=(10, 5.2), dpi=110)
        for i, (d, o, h, l, c, *_) in enumerate(b):
            col = '#2a8c4a' if c >= o else '#c0392b'
            ax.vlines(i, l, h, color=col, linewidth=0.8)
            ax.add_patch(plt.Rectangle((i - 0.3, min(o, c)), 0.6, max(abs(c - o), 1e-9), color=col))
        x0, p0 = len(b) - 1, p['origin_price']
        hs = sorted(p['horizons'].items(), key=lambda kv: int(kv[0]))
        xs = [x0] + [x0 + int(k) for k, _ in hs]
        q = {k: [p0] + [v[k] for _, v in hs] for k in ('q10', 'q25', 'q50', 'q75', 'q90')}
        ax.fill_between(xs, q['q10'], q['q90'], color='#3b6fd8', alpha=0.15, label='80% band')
        ax.fill_between(xs, q['q25'], q['q75'], color='#3b6fd8', alpha=0.30, label='50% band')
        ax.plot(xs, q['q50'], color='#3b6fd8', linewidth=1.6, label='median')
        lv = p.get('levels') or {}
        if lv.get('entry_low') and lv.get('entry_high'):
            ax.axhspan(lv['entry_low'], lv['entry_high'], color='#f0b429', alpha=0.18, label='entry zone')
        if lv.get('stop'):
            ax.axhline(lv['stop'], color='#c0392b', linestyle='--', linewidth=1, label='stop')
        for k, name in (('t1', 'Sell 1'), ('t2', 'Sell 2'), ('t3', 'Sell 3')):
            if lv.get(k):
                ax.axhline(lv[k], color='#2a8c4a', linestyle=':', linewidth=1)
                ax.text(xs[-1] + 0.5, lv[k], name, fontsize=8, va='center', color='#2a8c4a')
        ticks = list(range(0, len(b), max(1, len(b) // 6)))
        ax.set_xticks(ticks + [xs[-1]])
        ax.set_xticklabels([b[i][0][5:] for i in ticks] + [f"+{hs[-1][0]}d"], fontsize=8)
        ax.set_xlim(-1, xs[-1] + 6)
        odds = p.get('p_t1_first')
        f = p.get('features') or {}
        ax.set_title(f"{p['ticker']}  {cls.upper()} cone  {p0:.2f}  |  Sell 1 before stop: "
                     f"{'-' if odds is None else f'{odds * 100:.0f}%'}  |  trend {f.get('trend', '-')}  |  {p.get('status') or ''}", fontsize=10)
        ax.legend(loc='upper left', fontsize=7)
        ax.grid(alpha=0.25)
        fig.text(0.01, 0.01, f"{p['origin_time']}: horizons in trading days. Rules-based research, not financial advice.", fontsize=7, color='#666')
        fig.tight_layout()
        png = cdir / f"{cls}_forecast_{p['ticker']}.png"
        tmp = cdir / (png.name + '.tmp.png')
        fig.savefig(tmp)
        plt.close(fig)
        tmp.replace(png)
        drawn += 1
    return drawn


def write_page(cls, doc, out_dir):
    """<cls>_cone.html: every pick's chart and its cone in words (the launcher tile opens it)."""
    rows = []
    for p in doc['picks']:
        hz = ', '.join(f"{k}d {v['q10']:.2f}-{v['q90']:.2f} (median {v['q50']:.2f})" for k, v in sorted(p['horizons'].items(), key=lambda kv: int(kv[0])))
        odds = p.get('p_t1_first')
        l2 = p.get('level2_sell_day') or {}
        sale = p.get('sale_day')
        o = p.get('options') or {}
        otxt = ''
        if o and 'tag' in o:
            tc, tp = o.get('top_call') or {}, o.get('top_put') or {}
            otxt = (f" Options (to {CLASSES[cls]['option_days']} days): {o['tag'].replace('_', ' ')}, calls {o['call_volume']:,} / puts {o['put_volume']:,}"
                    f"{(', call/put ' + str(o['call_put_ratio'])) if o.get('call_put_ratio') else ''}"
                    f"{(', busiest call ' + str(tc.get('strike')) + ' ' + str(tc.get('expiry'))) if tc else ''}"
                    f"{(', busiest put ' + str(tp.get('strike')) + ' ' + str(tp.get('expiry'))) if tp else ''}.")
            oi = o.get('oi') or {}
            if oi.get('change'):
                otxt += f" Open interest: {oi['change']}" + (f" since {oi['since']}" if oi.get('since') else '') + '.'
            ne = o.get('near_expiry') or {}
            if ne:
                otxt += (f" This week's expiry ({ne.get('expiry')}): {str(ne.get('tag')).replace('_', ' ')}"
                         f"{(', call/put ' + str(ne['call_put_ratio'])) if ne.get('call_put_ratio') else ''}"
                         f"{(', busiest strike ' + str(ne['busiest_strike']) + ' (' + format(ne['strike_vs_price_pct'], '+.1f') + '% from the price)') if ne.get('busiest_strike') and ne.get('strike_vs_price_pct') is not None else ''}.")
        rows.append(f"<section><h2>{p['ticker']} <small>{p.get('status') or ''}</small></h2>"
                    f"<p>Last close {p['origin_price']:.2f} ({p['origin_time']}). Sell 1 before the stop: "
                    f"{'-' if odds is None else f'{odds * 100:.0f}%'}. Trend {p['features'].get('trend')}. 80% ranges: {hz}."
                    f"{(' Level 2 (sell day): ' + str(l2.get('full_book'))) if l2 else ''}{otxt}</p>"
                    f"{('<p><b>Sale day (' + sale + '):</b> ' + str(l2.get('text') or 'no Level 2 read') + '. ' + str(l2.get('hint') or '') + '</p>') if sale else ''}"
                    f"<img src='charts/{cls}_forecast_{p['ticker']}.png' alt='{p['ticker']} cone' loading='lazy'></section>")
    html = (f"<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{cls.upper()} forecast cone</title><style>body{{font-family:sans-serif;max-width:1150px;margin:16px auto;padding:0 16px;"
            f"background:#fff;color:#222}}img{{max-width:100%;border:1px solid #ddd}}small{{color:#666;font-weight:normal}}"
            f"@media (prefers-color-scheme:dark){{body{{background:#121212;color:#ddd}}}}</style>"
            f"<h1>{cls.upper()} forecast cone</h1><p>{doc['cone']}. Model {doc['model_version']} ({doc['samples']:,} samples). "
            f"Run {doc['stamp']}. Rules-based research, not financial advice.</p>" + ''.join(rows))
    tmp = out_dir / f'{cls}_cone.html.tmp'
    tmp.write_text(html)
    tmp.replace(out_dir / f'{cls}_cone.html')


def main(argv=None):
    ap = argparse.ArgumentParser(prog='hold_cone')
    ap.add_argument('--class', dest='cls', required=True, choices=sorted(CLASSES))
    ap.add_argument('--data', default=os.environ.get('OSAdata', str(Path.home() / 'osa_data')),
                    help='the main root: its bars, top 10 and Level 2 reads are only read')
    ap.add_argument('--out', default=None, help="DEV's root, where everything is written (default $OSA_DEV_DATA; "
                    'outside it: refused)')
    ap.add_argument('--refit', action='store_true')
    ap.add_argument('--print', action='store_true')
    a = ap.parse_args(argv)
    data = Path(a.data)
    out = Path(a.out).expanduser() if a.out else osa_devdb.dev_root()
    d = out / 'var' / 'internal' / 'screeners' / a.cls / 'reports' / 'forecast'
    mp = out / 'var' / 'osa_forecast' / f'{a.cls}_model.json'
    try:                                    # DEV: the outputs are DEV's, checked before any work
        for p in (mp, d, out / 'var' / 'osa_options' / 'oi'):
            osa_devdb.check_dev_write(p)
    except osa_devdb.DevWriteRefused as error:
        print(f'ERROR - {error}', file=sys.stderr)
        return 1
    model = None
    if not a.refit:
        try:
            model = json.loads(mp.read_text())
            if model.get('fit_date') != datetime.date.today().isoformat():
                model = None
        except (OSError, ValueError):
            model = None
    if model is None:
        model = fit(data, a.cls, out)
    picks = evaluate(data, a.cls, model, out)
    stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    doc = {'stamp': stamp, 'day': datetime.date.today().isoformat(), 'class': a.cls.upper(), 'cone': CLASSES[a.cls]['label'],
           'model_version': f"{a.cls}-daily-{model['fit_date']}", 'model_fit_date': model['fit_date'],
           'samples': model['samples'], 'horizon_unit': 'trading days', 'picks': picks}
    if a.print:
        print(json.dumps(doc, indent=1))
        return 0
    d.mkdir(parents=True, exist_ok=True)
    text = json.dumps(doc, indent=1) + '\n'
    for name in (f'{a.cls}_forecast_{stamp}.json', f'{a.cls}_forecast_latest.json'):
        tmp = d / (name + '.tmp')
        tmp.write_text(text)
        tmp.replace(d / name)
    drawn = draw_charts(data, a.cls, picks, d)
    write_page(a.cls, doc, d)
    print(json.dumps({'class': a.cls, 'picks': len(picks), 'charts': drawn, 'model': doc['model_version'], 'samples': model['samples']}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
