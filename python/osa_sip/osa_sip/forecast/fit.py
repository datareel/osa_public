# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Fitting forecast_model.json: samples from the archived SIP lists and 5 minute bars, the model fit, and the
walk-forward backtest that decides whether the cone beats the baseline (a random walk at recent volatility).

Samples: every pick of every archived list (sip_daytrade_top10[_pre|_regular|_post]_<stamp>.csv[.gz] under the
archive folders), one origin at the list's run time and one every 5 minutes after it while the list was the
newest of its kind, for at most --follow-min minutes and never past the session end. Labels come from the bars
that closed after the origin: the return at 5 / 15 / 30 / 60 minutes, Target 1 before the stop, a new session
high, and the largest drop, all within the 60 minute window (cut at the session end).

The model (spec.py evaluates it):
  tod       per session, 32 half-hour volatility factors from 4:00 (median |next 5 min return| / sigma vs a
            normal's 0.6745), shrunk to 1 by n / (n + 30)
  quant     per session, horizon and quantile: a pinball-loss ridge regression of the scaled return on the
            standardized features (MM algorithm), slopes shrunk by n / (n + 1000), the intercept re-set so the
            quantile holds in sample; 40-149 samples: intercept only; fewer: no head (normal quantiles)
  t1_first, new_high   ridge logistic regressions, the same shrinkage and fallbacks
  dip       the median largest drop in sigmas (a quantile head at 0.5)

Head selection (fit_selected, what `osa_forecast.sh fit` writes): a walk-forward backtest over the same days
decides which heads stay. A session / horizon whose cone does not beat the baseline's interval score out of
sample, or has fewer than SELECT_MIN_N scored samples, loses its quantile heads (the cone there is the baseline:
recent volatility, no lean), and a plan odd whose Brier score does not beat its base rate is dropped (not shown).
So the model is never knowingly worse than the baseline it is measured against.
"""

from __future__ import annotations

import datetime
import glob
import json
import math
import os
import re

import numpy as np

from . import spec

FOLLOW_MIN = 60
SHRINK_N0 = 1000
FULL_MIN_N = 150
INTERCEPT_MIN_N = 40
RIDGE = 25.0
TOD_N0 = 30
LIST_RE = re.compile(r'sip_daytrade_top10(?:_(pre|regular|post))?_(\d{8}_\d{6})\.csv(?:\.gz)?$')


# ---------------------------------------------------------------- inputs

def archived_lists(dirs: list) -> list:
    """[(stamp, kind, path)] for every archived list file, oldest first; kind = 'pre' / 'regular' / 'post' for a
    session list, 'day' for the blended day list. A stamp seen twice (archive and archive/history) keeps one."""
    found = {}
    for d in dirs:
        for path in glob.glob(os.path.join(d, '**', 'sip_daytrade_top10*'), recursive=True):
            m = LIST_RE.search(os.path.basename(path))
            if m:
                found[(m.group(2), m.group(1) or 'day')] = path
    return sorted((s, k, p) for (s, k), p in found.items())


def day_bars(bars_dirs: list, day: str) -> dict:
    """{SYMBOL: bars} for a day: <dir>/<day>.csv[.gz] files, and the newest proc/osa_forecast/inputs/<stamp>/
    bars_5m.csv of that day when a directory holds run inputs. Later sources fill symbols the earlier lacked."""
    out = {}
    compact = day.replace('-', '')
    for d in bars_dirs:
        cands = [os.path.join(d, f'{day}.csv'), os.path.join(d, f'{day}.csv.gz')]
        runs = sorted(glob.glob(os.path.join(d, f'{compact}_*', 'bars_5m.csv')))
        if runs:
            cands.append(runs[-1])
        for c in cands:
            if os.path.exists(c):
                for sym, bars in spec.read_bars(c).items():
                    mine = [b for b in bars if b['date'] == day]
                    if mine and len(mine) > len(out.get(sym, [])):
                        out[sym] = mine
    return out


class Sample:
    __slots__ = ('day', 'session', 'row', 'today', 'spy_today', 'origin_end', 'p0', 'sigma0', 'labels')

    def sigma(self, model) -> float:
        return self.sigma0 * spec.tod_factor(model, self.session, self.origin_end)

    def x(self, model) -> list:
        raw = spec.raw_features(self.row, self.session, self.today, self.sigma(model), self.spy_today,
                                self.origin_end)
        return spec.standardize(raw, model)

    def raw(self, model) -> list:
        return spec.raw_features(self.row, self.session, self.today, self.sigma(model), self.spy_today,
                                 self.origin_end)


def _labels(bars: list, k: int, session: str, row: dict) -> dict | None:
    """Outcomes after origin bar k (all from bars of the same day); None when no later bar exists."""
    o = bars[k]
    day, end0, p0 = o['date'], o['end'], o['c']
    later = [b for b in bars[k + 1:] if b['date'] == day]
    if not later:
        return None
    last_end = later[-1]['end']
    send = spec.SESSION_END[session]
    lab = {'ret': {}}
    for h in spec.HORIZONS:
        t = end0 + h
        if t > send or last_end < t:
            continue
        upto = [b for b in later if b['end'] <= t]
        lab['ret'][h] = math.log((upto[-1]['c'] if upto else p0) / p0)
    win = min(60, send - end0)
    if win < spec.BAR_MIN or last_end < end0 + win:
        return lab if lab['ret'] else None
    window = [b for b in later if b['end'] <= end0 + win]
    lab['win'] = win
    lo = min([b['l'] for b in window] + [p0])
    lab['mae'] = max(0.0, math.log(p0 / lo))
    sess_start = spec.SESSION_START[session]
    sess_bars = [b for b in bars[:k + 1] if b['date'] == day and b['start'] >= sess_start]
    high = max(b['h'] for b in sess_bars) if sess_bars else o['h']
    lab['new_high'] = 1 if any(b['h'] > high for b in window) else 0
    t1, stop = spec.pick_value(row, 'Sell_Target_1'), spec.pick_value(row, 'Stop_Exit')
    if spec.isnum(t1) and spec.isnum(stop) and t1 > p0 > stop:
        hit = 0
        for b in window:
            if b['l'] <= stop:        # stop first when one bar touches both
                break
            if b['h'] >= t1:
                hit = 1
                break
        lab['t1_first'] = hit
    return lab


def collect(archive_dirs: list, bars_dirs: list, follow_min: int = FOLLOW_MIN, days: set | None = None,
            log=None) -> list:
    """Every sample the archives and bars allow."""
    lists = archived_lists(archive_dirs)
    by_day = {}
    for stamp, kind, path in lists:
        day = spec.parse_stamp(stamp)[0]
        if days is None or day in days:
            by_day.setdefault(day, []).append((stamp, kind, path))
    samples = []
    for day in sorted(by_day):
        bars = day_bars(bars_dirs, day)
        if not bars:
            if log:
                log(f"{day}: no bars, skipped")
            continue
        spy = bars.get('SPY', [])
        entries = by_day[day]
        n0 = len(samples)
        for i, (stamp, kind, path) in enumerate(entries):
            _, minute, _ = spec.parse_stamp(stamp)
            session = spec.phase_at(minute)
            nxt = [spec.parse_stamp(s)[1] for s, k2, _ in entries[i + 1:] if k2 == kind]
            stop_at = min([minute + follow_min, spec.SESSION_END[session]] + nxt[:1])
            for row in spec.read_list(path):
                sb = bars.get(row['Ticker'])
                if not sb:
                    continue
                seen = set()
                for now_min in range(minute, stop_at + 1, spec.BAR_MIN):
                    if now_min >= stop_at and now_min != minute:
                        break
                    k = spec.origin_index(sb, day, now_min)
                    if k < 0 or k in seen:
                        continue
                    seen.add(k)
                    if spec.session_of_end(sb[k]['end']) != session and session != 'post':
                        continue
                    lab = _labels(sb, k, session, row)
                    if lab is None:
                        continue
                    s = Sample()
                    s.day, s.session, s.row, s.labels = day, session, row, lab
                    s.today = spec.today_upto(sb, day, k)
                    ks = spec.origin_index(spy, day, now_min) if spy else -1
                    s.spy_today = spec.today_upto(spy, day, ks) if ks >= 0 else []
                    s.origin_end, s.p0 = sb[k]['end'], sb[k]['c']
                    s.sigma0 = spec.base_sigma(s.today, spec.pick_value(row, 'ATR_Pct'))
                    samples.append(s)
        if log:
            log(f"{day}: {len(entries)} lists, {len(samples) - n0} samples")
    return samples


# ---------------------------------------------------------------- estimators

def qfit(X: np.ndarray, y: np.ndarray, tau: float, lam: float | None = None, iters: int = 60) -> np.ndarray:
    """Ridge-penalized linear quantile regression by majorize-minimize; returns [intercept, slopes...]."""
    lam = RIDGE if lam is None else lam
    n, p = X.shape
    A = np.hstack([np.ones((n, 1)), X])
    P = np.eye(p + 1) * lam
    P[0, 0] = 0.0
    b = np.linalg.solve(A.T @ A + P, A.T @ y)
    eps = max(1e-6, 1e-3 * float(np.std(y) or 1.0))
    ones = A.sum(axis=0)
    for _ in range(iters):
        r = y - A @ b
        w = 1.0 / (eps + np.abs(r))
        lhs = (A.T * (w / 2.0)) @ A + 2.0 * P
        rhs = A.T @ (w * y / 2.0) + (tau - 0.5) * ones
        nb = np.linalg.solve(lhs, rhs)
        if np.max(np.abs(nb - b)) < 1e-7:
            b = nb
            break
        b = nb
    return b


def logit_fit(X: np.ndarray, y: np.ndarray, lam: float | None = None, iters: int = 50) -> np.ndarray:
    lam = RIDGE if lam is None else lam
    n, p = X.shape
    A = np.hstack([np.ones((n, 1)), X])
    P = np.eye(p + 1) * lam
    P[0, 0] = 0.0
    b = np.zeros(p + 1)
    for _ in range(iters):
        z = np.clip(A @ b, -30, 30)
        mu = 1.0 / (1.0 + np.exp(-z))
        W = mu * (1 - mu) + 1e-9
        g = A.T @ (y - mu) - P @ b
        H = (A.T * W) @ A + P
        step = np.linalg.solve(H, g)
        b = b + step
        if np.max(np.abs(step)) < 1e-8:
            break
    return b


def _shrink_quant(X, y, tau, n0=None):
    n0 = SHRINK_N0 if n0 is None else n0
    n = len(y)
    if n < INTERCEPT_MIN_N:
        return None
    if n < FULL_MIN_N:
        return [float(np.quantile(y, tau))] + [0.0] * X.shape[1]
    b = qfit(X, y, tau)
    slopes = b[1:] * (n / (n + n0))
    icpt = float(np.quantile(y - X @ slopes, tau))
    return [icpt] + [float(v) for v in slopes]


def _shrink_logit(X, y, n0=None):
    n0 = SHRINK_N0 if n0 is None else n0
    n = len(y)
    if n < INTERCEPT_MIN_N:
        return None
    rate = min(0.98, max(0.02, float(np.mean(y))))
    if n < FULL_MIN_N:
        return [math.log(rate / (1 - rate))] + [0.0] * X.shape[1]
    b = logit_fit(X, y)
    slopes = b[1:] * (n / (n + n0))
    off = X @ slopes
    c = math.log(rate / (1 - rate))
    for _ in range(50):           # intercept so the mean probability is the base rate
        mu = 1.0 / (1.0 + np.exp(-np.clip(c + off, -30, 30)))
        g = float(np.sum(y - mu))
        h = float(np.sum(mu * (1 - mu))) + 1e-9
        c += g / h
        if abs(g / h) < 1e-9:
            break
    return [c] + [float(v) for v in slopes]


# ---------------------------------------------------------------- the fit

def fit_tod(samples: list) -> dict:
    out = {}
    for sess in spec.SESSIONS:
        buckets = [[] for _ in range(spec.TOD_BUCKETS)]
        for s in samples:
            if s.session == sess and 5 in s.labels['ret']:
                buckets[spec.tod_bucket(s.origin_end)].append(abs(s.labels['ret'][5]) / s.sigma0)
        prof = []
        for vals in buckets:
            n = len(vals)
            if n == 0:
                prof.append(1.0)
                continue
            f = float(np.median(vals)) / 0.6744897501960817
            f = max(0.3, min(3.0, f)) if f > 0 else 1.0
            prof.append(1.0 + (f - 1.0) * n / (n + TOD_N0))
        out[sess] = prof
    return out


def fit(samples: list, fit_date: str, version: str = '') -> dict:
    """forecast_model.json from samples (the caller decides which days they cover)."""
    model = {'format': spec.MODEL_FORMAT, 'fit_date': fit_date, 'features': list(spec.FEATURES),
             'version': version or f"forecast-{fit_date}", 'mean': [], 'sd': [], 'sessions': {}, 'n': {}}
    model['tod'] = fit_tod(samples)
    raws = np.array([s.raw(model) for s in samples], dtype=float) if samples else np.zeros((0, len(spec.FEATURES)))
    for i in range(len(spec.FEATURES)):
        col = raws[:, i] if len(raws) else np.array([])
        col = col[np.isfinite(col)]
        model['mean'].append(float(np.mean(col)) if len(col) else 0.0)
        model['sd'].append(float(np.std(col)) if len(col) > 1 and np.std(col) > 0 else 1.0)
    for sess in spec.SESSIONS:
        ss = [s for s in samples if s.session == sess]
        node = {'quant': {}}
        counts = {}
        xs = {id(s): np.array(s.x(model)) for s in ss}
        for h in spec.HORIZONS:
            sub = [s for s in ss if h in s.labels['ret']]
            counts[str(h)] = len(sub)
            if not sub:
                continue
            X = np.array([xs[id(s)] for s in sub])
            y = np.array([s.labels['ret'][h] / (s.sigma(model) * math.sqrt(h / spec.BAR_MIN)) for s in sub])
            heads = {}
            for tau, tk in zip(spec.TAUS, spec.TAU_KEYS):
                c = _shrink_quant(X, y, tau)
                if c is not None:
                    heads[tk] = c
            if len(heads) == len(spec.TAUS):
                node['quant'][str(h)] = heads
        for name in ('t1_first', 'new_high'):
            sub = [s for s in ss if name in s.labels]
            counts[name] = len(sub)
            if sub:
                c = _shrink_logit(np.array([xs[id(s)] for s in sub]), np.array([s.labels[name] for s in sub], float))
                if c is not None:
                    node[name] = c
        sub = [s for s in ss if 'mae' in s.labels]
        counts['dip'] = len(sub)
        if sub:
            y = np.array([s.labels['mae'] / (s.sigma(model) * math.sqrt(s.labels['win'] / spec.BAR_MIN)) for s in sub])
            c = _shrink_quant(np.array([xs[id(s)] for s in sub]), y, 0.5)
            if c is not None:
                node['dip'] = c
        model['sessions'][sess] = node
        model['n'][sess] = counts
    return model


def needed_scale(z: float, qs: list, outer: bool) -> float:
    """The band factor that would just have covered z (the calibration's nonconformity score)."""
    m = qs[2]
    lo, hi = (qs[0], qs[4]) if outer else (qs[1], qs[3])
    if z >= m:
        return (z - m) / (hi - m) if hi > m else (0.0 if z == m else 99.0)
    return (m - z) / (m - lo) if m > lo else 99.0


def calibrate(model: dict, samples: list) -> dict:
    """Band factors that make the 25-75% and 10-90% bands cover 50% / 80% of these (held out) samples."""
    cal = {}
    for sess in spec.SESSIONS:
        cal[sess] = {}
        for h in spec.HORIZONS:
            need50, need80 = [], []
            for s in samples:
                if s.session != sess or h not in s.labels['ret']:
                    continue
                qs, _ = spec.quantiles_z(model, {}, sess, h, s.x(model))
                z = s.labels['ret'][h] / (s.sigma(model) * math.sqrt(h / spec.BAR_MIN))
                need50.append(needed_scale(z, qs, False))
                need80.append(needed_scale(z, qs, True))
            if len(need80) >= 30:
                c50 = float(np.quantile(need50, 0.5))
                c80 = float(np.quantile(need80, 0.8))
            else:
                c50 = c80 = 1.0
            cal[sess][str(h)] = {'c50': min(spec.CAL_MAX, max(spec.CAL_MIN, c50)),
                                 'c80': min(spec.CAL_MAX, max(spec.CAL_MIN, c80)), 'n': len(need80)}
    return cal


def fit_with_holdout(samples: list, fit_date: str, holdout_days: int = 2):
    """The model on every day, and calibration factors measured on the last holdout_days by a model fit on the
    days before them (so the factors are honest out of sample)."""
    days = sorted({s.day for s in samples})
    if len(days) > holdout_days + 2:
        cut = days[-holdout_days]
        train = [s for s in samples if s.day < cut]
        test = [s for s in samples if s.day >= cut]
        cal = calibrate(fit(train, fit_date), test)
    else:
        cal = {sess: {str(h): {'c50': 1.0, 'c80': 1.0, 'n': 0} for h in spec.HORIZONS} for sess in spec.SESSIONS}
    return fit(samples, fit_date), cal


# ---------------------------------------------------------------- walk-forward backtest

def pinball(y, q, tau):
    d = y - q
    return max(tau * d, (tau - 1) * d)


def interval_score(y, lo, hi, alpha=0.2):
    s = hi - lo
    if y < lo:
        s += 2 / alpha * (lo - y)
    elif y > hi:
        s += 2 / alpha * (y - hi)
    return s


def backtest(samples: list, min_train_days: int = 3, log=None) -> dict:
    """Walk forward one day at a time: fit (with an inner holdout for the factors) on the days before D,
    score on D. Model and baseline are scored on the same samples, in z units."""
    days = sorted({s.day for s in samples})
    rows = []
    for i in range(min_train_days, len(days)):
        d = days[i]
        train = [s for s in samples if s.day < d]
        test = [s for s in samples if s.day == d]
        model, cal = fit_with_holdout(train, days[i - 1], holdout_days=1)
        acc = {}
        for s in test:
            x = s.x(model)
            for h, r in s.labels['ret'].items():
                z = r / (s.sigma(model) * math.sqrt(h / spec.BAR_MIN))
                qs, _ = spec.quantiles_z(model, cal, s.session, h, x)
                a = acc.setdefault((s.session, h), dict(n=0, c50=0, c80=0, b50=0, b80=0, pin=0.0, bpin=0.0,
                                                         isc=0.0, bisc=0.0))
                bq = spec.NORMAL_Z
                a['n'] += 1
                a['c50'] += qs[1] <= z <= qs[3]
                a['c80'] += qs[0] <= z <= qs[4]
                a['b50'] += bq[1] <= z <= bq[3]
                a['b80'] += bq[0] <= z <= bq[4]
                a['pin'] += sum(pinball(z, q, t) for q, t in zip(qs, spec.TAUS)) / 5
                a['bpin'] += sum(pinball(z, q, t) for q, t in zip(bq, spec.TAUS)) / 5
                a['isc'] += interval_score(z, qs[0], qs[4])
                a['bisc'] += interval_score(z, bq[0], bq[4])
            if 't1_first' in s.labels:
                coef = spec._head(model, s.session, 't1_first')
                base = [t for t in train if t.session == s.session and 't1_first' in t.labels]
                rate = sum(t.labels['t1_first'] for t in base) / len(base) if base else 0.5
                p = spec.sigmoid(spec.linear(coef, x)) if coef else rate
                a = acc.setdefault((s.session, 't1'), dict(n=0, brier=0.0, bbrier=0.0, hits=0))
                a['n'] += 1
                a['hits'] += s.labels['t1_first']
                a['brier'] += (p - s.labels['t1_first']) ** 2
                a['bbrier'] += (rate - s.labels['t1_first']) ** 2
        for (sess, h), a in sorted(acc.items(), key=lambda kv: (kv[0][0], str(kv[0][1]))):
            rows.append(dict(day=d, session=sess, horizon=h, **a))
        if log:
            log(f"backtest {d}: {len(test)} samples")
    return {'rows': rows, 'summary': summarize(rows)}


def summarize(rows: list) -> list:
    tot = {}
    for r in rows:
        key = (r['session'], r['horizon'])
        t = tot.setdefault(key, {})
        for k, v in r.items():
            if k not in ('day', 'session', 'horizon'):
                t[k] = t.get(k, 0) + v
    out = []
    for (sess, h), t in sorted(tot.items(), key=lambda kv: (kv[0][0], str(kv[0][1]))):
        n = t['n'] or 1
        if h == 't1':
            out.append(dict(session=sess, horizon='t1_first', n=t['n'], hit_rate=t['hits'] / n,
                            brier=t['brier'] / n, base_brier=t['bbrier'] / n,
                            brier_skill=1 - t['brier'] / t['bbrier'] if t['bbrier'] > 0 else 0.0))
        else:
            out.append(dict(session=sess, horizon=h, n=t['n'], cover50=t['c50'] / n, cover80=t['c80'] / n,
                            base_cover50=t['b50'] / n, base_cover80=t['b80'] / n, pinball=t['pin'] / n,
                            base_pinball=t['bpin'] / n, interval=t['isc'] / n, base_interval=t['bisc'] / n,
                            interval_skill=1 - t['isc'] / t['bisc'] if t['bisc'] > 0 else 0.0))
    return out


SELECT_MIN_N = 200


def fit_selected(samples: list, fit_date: str, holdout_days: int = 2, min_train_days: int = 3, log=None):
    """fit_with_holdout, then drop the heads the walk-forward backtest says do not beat the baseline."""
    model, cal = fit_with_holdout(samples, fit_date, holdout_days)
    days = sorted({s.day for s in samples})
    selection = {}
    if len(days) > min_train_days:
        summary = backtest(samples, min_train_days, log)['summary']
    else:
        summary = []
    for sess in spec.SESSIONS:
        node = model['sessions'].get(sess, {})
        for h in spec.HORIZONS:
            row = next((r for r in summary if r['session'] == sess and r['horizon'] == h), None)
            keep = row is not None and row['n'] >= SELECT_MIN_N and row['interval_skill'] > 0
            selection[f"{sess}/{h}"] = {'kept': keep, 'n': row['n'] if row else 0,
                                        'interval_skill': row['interval_skill'] if row else None}
            if not keep:
                node.get('quant', {}).pop(str(h), None)
        row = next((r for r in summary if r['session'] == sess and r['horizon'] == 't1_first'), None)
        keep = row is not None and row['n'] >= SELECT_MIN_N and row['brier_skill'] > 0
        selection[f"{sess}/t1_first"] = {'kept': keep, 'n': row['n'] if row else 0,
                                         'brier_skill': row['brier_skill'] if row else None}
        if not keep:
            node.pop('t1_first', None)
    model['selection'] = selection
    model['backtest'] = summary
    return model, cal


def write_whole(path: str, text: str, tmp: str | None = None, newline: str | None = None) -> None:
    """Write text to path whole: a temp file, flushed and synced, then renamed. A failed write (disk full) never renames
    a truncated file over the good one: the temp file is removed and OSError raised (PROD osa_forecast_fit /
    osa_forecast_score write checks, review 11/20)."""
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    tmp = tmp or f"{path}.tmp.{os.getpid()}"
    try:
        with open(tmp, 'w', encoding='utf-8', newline=newline) as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise OSError(f"cannot write {path}: {e}") from e


def write_model(model: dict, path: str):
    write_whole(path, json.dumps(model, indent=1, sort_keys=True) + '\n')


def today_iso() -> str:
    return datetime.date.today().isoformat()
