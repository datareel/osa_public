# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The forecast cone's specification in code: the inputs, the features and the evaluation of forecast_model.json.
cpp/osa_sip_cone/cone_model.h implements the same steps in the same order; tests/test_forecast.py checks that
the two agree to 1e-6 on the same inputs. Change one, change the other.

Times are US Eastern wall clock: a bar is (date 'YYYY-MM-DD', start minute of the day); a run stamp is
YYYYmmdd_HHMMSS. The origin of a forecast is the last FINAL bar that ended at or before the run time, so a
forecast never sees a bar that was still open.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import math
import os
import re

HORIZONS = (5, 15, 30, 60)                 # minutes: the bars model (forecast_model.json, fit.py)
CONE_HORIZONS = HORIZONS + (120, 240)      # every cone horizon (the C++ cone_model.h HORIZONS; 120 / 240: the class
                                           # cones, SIP spike 11/25): the bars model cuts the two past 60 minutes
TAUS = (0.10, 0.25, 0.50, 0.75, 0.90)      # quantiles: 10-90% band, 25-75% band, median
TAU_KEYS = ('q10', 'q25', 'q50', 'q75', 'q90')
SESSIONS = ('pre', 'regular', 'post')
SESSION_START = {'pre': 4 * 60, 'regular': 9 * 60 + 30, 'post': 16 * 60}
SESSION_END = {'pre': 9 * 60 + 30, 'regular': 16 * 60, 'post': 20 * 60}
BAR_MIN = 5
RV_BARS = 12                    # realized volatility over the last 12 returns
RV_MIN_RETURNS = 3
BARS_PER_DAY = 78               # regular session 5 minute bars: spreads the daily ATR over a day
SIGMA_DEFAULT = 0.004           # per 5 min bar when nothing else is known
SIGMA_FLOOR = 0.0005
TOD_BUCKET_MIN = 30             # time of day volatility profile: 30 minute buckets from 4:00
TOD_BUCKETS = 32
FEATURE_CLIP = 5.0
CAL_MIN, CAL_MAX = 0.5, 2.5     # calibration factors
NORMAL_Z = (-1.2815515655446004, -0.6744897501960817, 0.0, 0.6744897501960817, 1.2815515655446004)
DIP_DEFAULT_Z = 0.6744897501960817   # median of the largest drop of a random walk over the window, in sigmas
MODEL_FORMAT = 1

FEATURES = ('r1', 'r3', 'r6', 'vwap', 'open', 'rvol', 'gap', 'score', 'buy', 't1', 'stop', 'spy', 'minutes',
            'regadj')

NAN = float('nan')


def isnum(x) -> bool:
    return isinstance(x, (int, float)) and not math.isnan(x) and not math.isinf(x)


def num(text) -> float:
    """A list cell as a number: '', 'nan', '12.3%', '$4.10', '1,234' and junk handled; NaN when not a number."""
    if text is None:
        return NAN
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text).strip().replace(',', '').replace('$', '').rstrip('%').strip()
    if not s:
        return NAN
    try:
        v = float(s)
    except ValueError:
        return NAN
    return v if not (math.isnan(v) or math.isinf(v)) else NAN


# ---------------------------------------------------------------- stamps, sessions

STAMP_RE = re.compile(r'(\d{8})_(\d{6})')


def parse_stamp(stamp: str):
    """YYYYmmdd_HHMMSS -> ('YYYY-MM-DD', minute of the day, seconds of the day)."""
    m = STAMP_RE.search(stamp or '')
    if not m:
        raise ValueError(f"bad stamp {stamp!r} (YYYYmmdd_HHMMSS)")
    d, t = m.group(1), m.group(2)
    secs = int(t[0:2]) * 3600 + int(t[2:4]) * 60 + int(t[4:6])
    return f"{d[0:4]}-{d[4:6]}-{d[6:8]}", secs // 60, secs


def phase_at(minute: int) -> str:
    """The session a run time belongs to: before 9:30 pre, before 16:00 regular, else post."""
    if minute < SESSION_END['pre']:
        return 'pre'
    if minute < SESSION_END['regular']:
        return 'regular'
    return 'post'


def session_of_end(end_min: int) -> str:
    """The session a bar ending at end_min belongs to (a bar ending exactly at 9:30 is pre-market)."""
    if end_min <= SESSION_END['pre']:
        return 'pre'
    if end_min <= SESSION_END['regular']:
        return 'regular'
    return 'post'


def hhmm(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


# ---------------------------------------------------------------- readers

def _open_text(path):
    if str(path).endswith('.gz'):
        return io.TextIOWrapper(gzip.open(path, 'rb'), encoding='utf-8', newline='')
    return open(path, 'r', encoding='utf-8', newline='')


def read_bars(path) -> dict:
    """bars_5m.csv (symbol,time_et,open,high,low,close,volume,final) -> {SYMBOL: [bar, ...]} sorted by time,
    duplicates (same symbol and time) keep the last line. bar = dict(date, start, end, o, h, l, c, v, final)."""
    out = {}
    with _open_text(path) as fh:
        for row in csv.DictReader(fh):
            sym = (row.get('symbol') or '').strip().upper()
            t = (row.get('time_et') or '').strip()
            if not sym or len(t) < 16:
                continue
            try:
                start = int(t[11:13]) * 60 + int(t[14:16])
            except ValueError:
                continue
            o, h, l, c, v = (num(row.get(k)) for k in ('open', 'high', 'low', 'close', 'volume'))
            if not all(isnum(x) and x > 0 for x in (o, h, l, c)):
                continue
            fin = (row.get('final') or '').strip().lower() not in ('0', 'false', 'no')   # empty = final
            out.setdefault(sym, {})[(t[0:10], start)] = dict(date=t[0:10], start=start, end=start + BAR_MIN, o=o,
                                                               h=h, l=l, c=c, v=v if isnum(v) else 0.0, final=fin)
    return {s: [b[k] for k in sorted(b)] for s, b in out.items()}


def read_list(path) -> list:
    """A SIP list CSV -> rows (dicts of strings), tickers upper case. Missing file -> []."""
    if not path or not os.path.exists(path):
        return []
    with _open_text(path) as fh:
        rows = []
        for row in csv.DictReader(fh):
            t = (row.get('Ticker') or '').strip().upper()
            if t:
                row['Ticker'] = t
                rows.append(row)
        return rows


def load_json(path, default=None):
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


# ---------------------------------------------------------------- the state at the origin

def origin_index(bars: list, day: str, now_min: int) -> int:
    """Index of the last final bar of `day` that ended at or before now_min (and from 4:00), else -1."""
    best = -1
    for i, b in enumerate(bars):
        if b['date'] == day and b['final'] and b['start'] >= SESSION_START['pre'] and b['end'] <= now_min:
            best = i
    return best


def today_upto(bars: list, day: str, k: int) -> list:
    """Today's bars from 4:00 up to and including index k."""
    return [b for b in bars[:k + 1] if b['date'] == day and b['start'] >= SESSION_START['pre']]


def realized_sigma(closes: list) -> float:
    """Root mean square of the last RV_BARS log returns of `closes`; NaN with fewer than RV_MIN_RETURNS."""
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(max(1, len(closes) - RV_BARS), len(closes))]
    if len(rets) < RV_MIN_RETURNS:
        return NAN
    return math.sqrt(sum(r * r for r in rets) / len(rets))


def base_sigma(today: list, atr_pct: float) -> float:
    """The per bar volatility before the time of day factor."""
    rv = realized_sigma([b['c'] for b in today])
    atr5 = atr_pct / 100.0 / math.sqrt(BARS_PER_DAY) if isnum(atr_pct) and atr_pct > 0 else NAN
    if isnum(rv) and isnum(atr5):
        s = math.sqrt(0.5 * rv * rv + 0.5 * atr5 * atr5)
    elif isnum(rv):
        s = rv
    elif isnum(atr5):
        s = atr5
    else:
        s = SIGMA_DEFAULT
    return max(s, SIGMA_FLOOR)


def tod_bucket(minute: int) -> int:
    return min(TOD_BUCKETS - 1, max(0, (minute - SESSION_START['pre']) // TOD_BUCKET_MIN))


def tod_factor(model: dict, session: str, minute: int) -> float:
    prof = ((model or {}).get('tod') or {}).get(session)
    if not prof or len(prof) != TOD_BUCKETS:
        return 1.0
    f = prof[tod_bucket(minute)]
    return f if isnum(f) and f > 0 else 1.0


def ret_n(closes: list, n: int) -> float:
    if len(closes) <= n:
        return NAN
    return math.log(closes[-1] / closes[-1 - n])


def pick_value(row: dict, *names) -> float:
    for n in names:
        v = num(row.get(n))
        if isnum(v):
            return v
    return NAN


def raw_features(row: dict, session: str, today: list, sigma: float, spy_today: list, origin_end: int) -> list:
    """The raw (unstandardized) features, in FEATURES order; NaN when not available."""
    closes = [b['c'] for b in today]
    p0 = closes[-1]
    f = {}
    f['r1'] = ret_n(closes, 1) / sigma
    f['r3'] = ret_n(closes, 3) / (sigma * math.sqrt(3))
    f['r6'] = ret_n(closes, 6) / (sigma * math.sqrt(6))
    vol = sum(b['v'] for b in today)
    if vol > 0:
        vwap = sum((b['h'] + b['l'] + b['c']) / 3.0 * b['v'] for b in today) / vol
    else:
        vwap = sum((b['h'] + b['l'] + b['c']) / 3.0 for b in today) / len(today)
    f['vwap'] = math.log(p0 / vwap) / sigma
    f['open'] = math.log(p0 / today[0]['o']) / (sigma * math.sqrt(len(today)))
    rvol = pick_value(row, 'RVOL', 'Rel_Volume')
    f['rvol'] = math.log1p(rvol) if isnum(rvol) and rvol > -1 else NAN
    gap_names = {'pre': ('PM_Change', 'Change'), 'post': ('AH_Change', 'Change'), 'regular': ('Change',)}[session]
    gap, atr = pick_value(row, *gap_names), pick_value(row, 'ATR_Pct')
    f['gap'] = gap / atr if isnum(gap) and isnum(atr) and atr > 0 else NAN
    score_names = ('Day_Trade_Score', 'Session_Score') if session == 'regular' else ('Session_Score', 'Day_Trade_Score')
    sc = pick_value(row, *score_names)
    f['score'] = sc / 100.0 if isnum(sc) else NAN
    buy, t1, stop = pick_value(row, 'Buy_Start'), pick_value(row, 'Sell_Target_1'), pick_value(row, 'Stop_Exit')
    f['buy'] = math.log(p0 / buy) / sigma if isnum(buy) and buy > 0 else NAN
    f['t1'] = math.log(t1 / p0) / sigma if isnum(t1) and t1 > 0 else NAN
    f['stop'] = math.log(p0 / stop) / sigma if isnum(stop) and stop > 0 else NAN
    if spy_today:
        sc_ = [b['c'] for b in spy_today]
        ss = realized_sigma(sc_)
        ss = max(ss, SIGMA_FLOOR) if isnum(ss) else NAN
        f['spy'] = ret_n(sc_, 3) / (ss * math.sqrt(3)) if isnum(ss) else NAN
    else:
        f['spy'] = NAN
    f['minutes'] = (origin_end - SESSION_START[session]) / 60.0
    ra = pick_value(row, 'Regression_Adj')
    f['regadj'] = ra / 10.0 if isnum(ra) else NAN
    return [f[n] for n in FEATURES]


def standardize(raw: list, model: dict) -> list:
    """(x - mean) / sd, clipped to +-FEATURE_CLIP; NaN or no statistics -> 0 (the mean)."""
    mean = (model or {}).get('mean') or []
    sd = (model or {}).get('sd') or []
    out = []
    for i, x in enumerate(raw):
        if not isnum(x) or i >= len(mean) or i >= len(sd) or not isnum(sd[i]) or sd[i] <= 0:
            out.append(0.0)
            continue
        z = (x - mean[i]) / sd[i]
        out.append(max(-FEATURE_CLIP, min(FEATURE_CLIP, z)))
    return out


def linear(coef, x: list) -> float:
    """coef = [intercept, b1..bn]; a shorter or longer vector uses what both have."""
    s = coef[0]
    for i in range(1, min(len(coef), len(x) + 1)):
        s += coef[i] * x[i - 1]
    return s


def sigmoid(v: float) -> float:
    if v >= 0:
        return 1.0 / (1.0 + math.exp(-v))
    e = math.exp(v)
    return e / (1.0 + e)


def _head(model, session, *path):
    node = ((model or {}).get('sessions') or {}).get(session)
    for p in path:
        if not isinstance(node, dict):
            return None
        node = node.get(p)
    if isinstance(node, list) and node and all(isnum(c) for c in node):
        return node
    return None


def cal_factors(calibration: dict, session: str, horizon: int):
    node = ((calibration or {}).get(session) or {}).get(str(horizon)) or {}
    c50, c80 = node.get('c50', 1.0), node.get('c80', 1.0)
    c50 = min(CAL_MAX, max(CAL_MIN, c50)) if isnum(c50) else 1.0
    c80 = min(CAL_MAX, max(CAL_MIN, c80)) if isnum(c80) else 1.0
    return c50, c80


def quantiles_z(model, calibration, session: str, horizon: int, x: list):
    """The five z quantiles (standardized log return) at a horizon, calibrated and ordered; and whether the model
    had a head for it (False = the baseline normal quantiles)."""
    zs, fitted = [], True
    for i, tk in enumerate(TAU_KEYS):
        coef = _head(model, session, 'quant', str(horizon), tk)
        if coef is None:
            fitted = False
            break
        zs.append(linear(coef, x))
    if not fitted:
        zs = list(NORMAL_Z)
    zs.sort()
    c50, c80 = cal_factors(calibration, session, horizon)
    m = zs[2]
    q25 = m - c50 * (m - zs[1])
    q75 = m + c50 * (zs[3] - m)
    q10 = m - c80 * (m - zs[0])
    q90 = m + c80 * (zs[4] - m)
    q10 = min(q10, q25)
    q90 = max(q90, q75)
    return [q10, q25, m, q75, q90], fitted


def p_above_zero(qs_ret: list) -> float:
    """P(return > 0) read off five return quantiles by linear interpolation of the CDF between the knots,
    0.95 / 0.05 beyond the outer ones."""
    if qs_ret[0] >= 0:
        return 0.95
    if qs_ret[4] <= 0:
        return 0.05
    for i in range(4):
        a, b = qs_ret[i], qs_ret[i + 1]
        if a <= 0 <= b:
            tau = TAUS[i] if b == a else TAUS[i] + (TAUS[i + 1] - TAUS[i]) * (0 - a) / (b - a)
            return 1.0 - tau
    return 0.5


def evaluate(model: dict, calibration: dict, row: dict, session: str, bars: list, spy_bars: list, day: str,
             now_min: int) -> dict | None:
    """One pick's forecast, or None when it has no final bar today at the run time."""
    k = origin_index(bars, day, now_min)
    if k < 0:
        return None
    today = today_upto(bars, day, k)
    origin = bars[k]
    p0 = origin['c']
    atr = pick_value(row, 'ATR_Pct')
    sigma0 = base_sigma(today, atr)
    sigma = sigma0 * tod_factor(model, session, origin['end'])
    spy_today = []
    if spy_bars:
        ks = origin_index(spy_bars, day, now_min)
        if ks >= 0:
            spy_today = today_upto(spy_bars, day, ks)
    raw = raw_features(row, session, today, sigma, spy_today, origin['end'])
    x = standardize(raw, model)
    end = SESSION_END[session]
    out = {'ticker': row['Ticker'], 'session': session, 'origin_time': f"{origin['date']} {hhmm(origin['end'])}",
           'origin_price': p0, 'sigma_5m': sigma, 'horizons': {}, 'baseline': True}
    fitted_any = False
    last_valid = None
    for h in CONE_HORIZONS:
        if h not in HORIZONS or origin['end'] + h > end:     # the bars model: 5 to 60 minutes
            out['horizons'][str(h)] = {'cut': True}
            continue
        sh = sigma * math.sqrt(h / BAR_MIN)
        zs, fitted = quantiles_z(model, calibration, session, h, x)
        fitted_any = fitted_any or fitted
        rets = [z * sh for z in zs]
        node = {'cut': False, 'sigma': sh}
        for tk, r in zip(TAU_KEYS, rets):
            node[tk] = p0 * math.exp(r)
        node['base'] = [p0 * math.exp(z * sh) for z in NORMAL_Z]
        node['p_up'] = p_above_zero(rets)
        out['horizons'][str(h)] = node
        last_valid = h
    out['baseline'] = not fitted_any
    hz = out['horizons'].get('60', {})
    out['p_up_60'] = hz.get('p_up') if not hz.get('cut', True) else None
    # plan odds over the next 60 minutes (cut at the session end)
    win = min(60, end - origin['end'])
    t1, stop = pick_value(row, 'Sell_Target_1'), pick_value(row, 'Stop_Exit')
    coef = _head(model, session, 't1_first')
    if win >= BAR_MIN and coef is not None and isnum(t1) and isnum(stop) and t1 > p0 > stop:
        out['p_t1_first'] = sigmoid(linear(coef, x))
    else:
        out['p_t1_first'] = None
    coef = _head(model, session, 'new_high')
    out['p_new_high'] = sigmoid(linear(coef, x)) if win >= BAR_MIN and coef is not None else None
    if win >= BAR_MIN:
        coef = _head(model, session, 'dip')
        dz = linear(coef, x) if coef is not None else DIP_DEFAULT_Z
        sw = sigma * math.sqrt(win / BAR_MIN)
        out['worst_dip_pct'] = 100.0 * (1.0 - math.exp(-max(0.0, dz) * sw))
    else:
        out['worst_dip_pct'] = None
    out['window_min'] = win
    out['last_horizon'] = last_valid
    out['levels'] = {'buy_start': _or_none(pick_value(row, 'Buy_Start')), 't1': _or_none(t1),
                     't2': _or_none(pick_value(row, 'Sell_Target_2')),
                     't3': _or_none(pick_value(row, 'Sell_Target_3')), 'stop': _or_none(stop)}
    return out


def _or_none(v):
    return v if isnum(v) else None


# ---------------------------------------------------------------- the run's inputs (same defaults as the C++ step)

def internal_root(data: str) -> str:
    """The internal twin root (storage.internal_twin): <data>/var/internal (since the 2026-11-02n migration), else
    <data>/proc/internal when only that exists."""
    v, p = os.path.join(data, 'var', 'internal'), os.path.join(data, 'proc', 'internal')
    return v if os.path.isdir(v) or not os.path.isdir(p) else p


def forecast_dir(data: str) -> str:
    """Where osa_sip_cone writes sip_forecast_<stamp>.json / sip_forecast_latest.json and the charts."""
    return os.path.join(internal_root(data), 'screeners', 'sip', 'reports', 'forecast')


def list_paths(data: str, phase: str) -> list:
    """The internal twin lists a cone reads: the session list first (its rows win), then the day list."""
    rep = os.path.join(internal_root(data), 'screeners', 'sip', 'reports')
    return [os.path.join(rep, f'sip_daytrade_top10_{phase}.csv'), os.path.join(rep, 'sip_daytrade_top10.csv')]


def merged_rows(paths: list) -> list:
    seen, rows = set(), []
    for p in paths:
        for r in read_list(p):
            if r['Ticker'] not in seen:
                seen.add(r['Ticker'])
                rows.append(r)
    return rows


def model_dir(data: str) -> str:
    return os.path.join(data, 'var', 'osa_forecast')


MODEL_MAX_AGE_DAYS = 7


def usable_model(model, day: str):
    """The model if it is this format and was fit at most MODEL_MAX_AGE_DAYS before `day`, else None
    (the cone then draws the baseline: recent volatility, no lean)."""
    import datetime
    if not isinstance(model, dict) or model.get('format') != MODEL_FORMAT:
        return None
    try:
        fit = datetime.date.fromisoformat(str(model.get('fit_date', ''))[:10])
        d = datetime.date.fromisoformat(day)
    except ValueError:
        return None
    if (d - fit).days > MODEL_MAX_AGE_DAYS or (d - fit).days < 0:
        return None
    return model


def run_forecasts(data: str, stamp: str, phase: str, model=None, calibration=None, lists=None, bars_path=None):
    """Every pick's forecast for a run, as the C++ step computes it (the reference for the parity test)."""
    day, now_min, _ = parse_stamp(stamp)
    if model is None:
        model = load_json(os.path.join(model_dir(data), 'forecast_model.json'))
    model = usable_model(model, day)
    if calibration is None:
        calibration = load_json(os.path.join(model_dir(data), 'calibration.json'), {})
    rows = merged_rows(lists if lists is not None else list_paths(data, phase))
    if bars_path is None:
        bars_path = os.path.join(data, 'proc', 'osa_forecast', 'inputs', stamp, 'bars_5m.csv')
    bars = read_bars(bars_path) if os.path.exists(bars_path) else {}
    spy = bars.get('SPY', [])
    out = []
    for r in rows:
        f = evaluate(model, calibration, r, phase, bars.get(r['Ticker'], []), spy, day, now_min)
        if f is not None:
            out.append(f)
    return out
