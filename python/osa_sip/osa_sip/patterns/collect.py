# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Collects a day into the pattern database: the day's tickers (every archived SIP list made for it and every
gainers scan / screen file of that day, plus any given), our own 1 minute candles for every session, 5 minute
and session candles built from them, detections on 1m / 5m / daily bars, labels for the detections whose
horizon is over, and the baseline labels the study compares against. Safe to run again: keys are written once.

  collect_day(day, ...)        one day; used by `osa_patterns.sh collect --from D --to D` and the nightly run
"""

from __future__ import annotations

import datetime
import logging
import re
from pathlib import Path

import numpy as np
import pandas as pd

from . import bars as B
from . import detect, outcome, store
from .context import POST_END, PRE_START, minutes

log = logging.getLogger(__name__)
STAMP_RE = re.compile(r'_(\d{8})_(\d{6})\.csv$')
LIST_GLOBS = ('sip_daytrade_top10*.csv',)
SCAN_GLOBS = ('*gainers*.csv', '*scan*.csv', 'sip_candidates_*.csv')
GAINER_MIN_CHANGE = 10.0    # a candidates row counts as a gainer from +10% (or a Source naming a gainers screen)
BASELINE_EVERY = 5          # 1 minute bars: every 5th bar of 4:00-20:00 is a baseline entry; 5 minute: every bar


def _scan(sip_reports: Path, day: datetime.date) -> dict[str, tuple[str, datetime.datetime]]:
    """{ticker: (origin, the first run time a file of the day named it)} (archive and archive/history)."""
    stamp = day.strftime('%Y%m%d')
    out: dict[str, tuple[str, datetime.datetime]] = {}
    folders = [sip_reports / 'archive' / 'history', sip_reports / 'archive']
    for origin, globs in (('gainers', SCAN_GLOBS), ('list', LIST_GLOBS)):
        for folder in folders:
            if not folder.is_dir():
                continue
            for g in globs:
                for path in folder.glob(g):
                    m = STAMP_RE.search(path.name)
                    if not m or m.group(1) != stamp:
                        continue
                    run = datetime.datetime.strptime(m.group(1) + m.group(2), '%Y%m%d%H%M%S')
                    try:
                        df = pd.read_csv(path, dtype={'Ticker': str, 'Source': str},
                                         usecols=lambda c: c in ('Ticker', 'Session_Day', 'Source', 'Change'))
                    except Exception:            # noqa: BLE001
                        continue
                    if 'Ticker' not in df:
                        continue
                    if path.name.startswith('sip_candidates_'):
                        df = df[_gainer_rows(df)]
                    if 'Session_Day' in df:
                        df = df[df['Session_Day'].astype(str).isin([day.isoformat(), 'nan'])]
                    for t in df['Ticker'].dropna().astype(str):
                        t = t.strip().upper()
                        if t and re.fullmatch(r'[A-Z][A-Z0-9.\-]{0,9}', t):
                            first = min(run, out[t][1]) if t in out else run
                            out[t] = (origin, first)   # the list wins over a scan (written last)
    return out


def day_tickers(sip_reports: Path, day: datetime.date) -> dict[str, str]:
    """{ticker: 'list' | 'gainers'} from the archived files stamped with the day (archive and archive/history)."""
    return {t: v[0] for t, v in _scan(sip_reports, day).items()}


def first_seen(sip_reports: Path, day: datetime.date) -> dict[str, datetime.datetime]:
    """{ticker: the first run (ET, naive) of the day whose list or gainers file named it}: the study counts only
    what fired after that (a ticker added at 11:00 because it ran all morning must not credit the morning's
    patterns: the trader could not have been watching it)."""
    return {t: v[1] for t, v in _scan(sip_reports, day).items()}


def _change_pct(x) -> float:
    try:
        if isinstance(x, str):
            x = x.strip()
            return float(x.rstrip('%')) if x.endswith('%') else float(x) * (100 if abs(float(x)) < 5 else 1)
        f = float(x)
        return f * 100 if abs(f) < 5 else f          # the Elite export's -1.15% arrives as -0.0115
    except (TypeError, ValueError):
        return float('nan')


def _gainer_rows(df: pd.DataFrame):
    mask = pd.Series(False, index=df.index)
    if 'Source' in df:
        mask |= df['Source'].fillna('').str.lower().str.contains('gainer')
    if 'Change' in df:
        mask |= df['Change'].map(_change_pct) >= GAINER_MIN_CHANGE
    return mask


def _prev_levels(daily: pd.DataFrame | None, day: datetime.date):
    if daily is None or daily.empty:
        return None, None, None
    before = daily[daily.index.date < day]
    if before.empty:
        return None, None, None
    last = before.iloc[-1]
    return float(last['Close']), float(last['High']), float(last['Low'])


def _outcome_record(det: dict, lab: dict) -> dict:
    rec = {k: det[k] for k in ('day', 'ticker', 'tf', 'time', 'pattern', 'pattern_id', 'family', 'direction',
                               'source', 'strength', 'features', 'price', 'stop', 'universe') if k in det}
    rec.update(type='outcome', key='out:' + det['key'][4:], det_key=det['key'], **lab)
    return rec


def label_intraday(df: pd.DataFrame, dets: list[dict], bar_minutes: int, complete: bool) -> list[dict]:
    if not complete or df is None or df.empty:
        return []
    end = len(df)
    out = []
    for d in dets:
        lab = outcome.label(df, d['bar'], d['direction'], end, d.get('stop'), bar_minutes)
        if lab is not None:
            out.append(_outcome_record(d, lab))
    return out


def baseline(df: pd.DataFrame, ticker: str, day: datetime.date, tf: str, every: int, ctx_phase) -> list[dict]:
    m = minutes(df.index)
    on_day = np.asarray(df.index.date == day) & (m >= PRE_START) & (m < POST_END)
    idx = np.flatnonzero(on_day)[::every]
    out = []
    bm = detect.tf_minutes(tf)
    for i in idx:
        for direction in (1, -1):
            lab = outcome.label(df, int(i), direction, len(df), None, bm)
            if lab is None:
                continue
            out.append({'type': 'baseline', 'day': day.isoformat(), 'ticker': ticker, 'tf': tf,
                        'time': df.index[i].isoformat(), 'phase': ctx_phase(int(m[i])), 'direction': direction,
                        **{k: lab[k] for k in ('labels', 'mfe_pct', 'mae_pct', 'ret_end_pct', 'ret_15', 'ret_60')}})
    return out


def collect_day(day: datetime.date, tickers: dict[str, str], provider=None, data_dir=None,
                daily: dict | None = None, now: datetime.datetime | None = None, minute: dict | None = None,
                with_baseline: bool = True, refresh: bool = False) -> dict:
    """Detections, labels, candles and baseline for one day. tickers = {ticker: universe}. Returns counts."""
    from .context import phase_of
    now = now or datetime.datetime.now()
    complete = now.date() > day or (now.date() == day and now.hour >= 20)
    syms = list(tickers)
    if minute is None:
        minute = B.minute_bars(syms, day, provider, data_dir, refresh=refresh)
    if daily is None:
        try:
            daily = B.daily_bars(syms, day, provider)
        except Exception as error:      # noqa: BLE001
            log.warning("daily bars for %s failed: %s", day, error)
            daily = {}
    dets_all, outs_all, cand_all, base_all = [], [], [], []
    for s in syms:
        universe = tickers[s]
        pc, ph, pl = _prev_levels(daily.get(s), day)
        df1 = minute.get(s)
        if df1 is not None and not df1.empty:
            cand_all += B.session_candles(df1, s, day, pc)
            for tf, frame in (('1m', df1), ('5m', B.resample(df1, 5))):
                try:
                    dets = detect.detect_frame(frame, s, tf, day, pc, ph, pl)
                except Exception as error:   # noqa: BLE001 - one bad frame never stops the day
                    log.warning("%s %s %s detection failed: %s", s, day, tf, error)
                    continue
                for d in dets:
                    d['universe'] = universe
                dets_all += dets
                outs_all += label_intraday(frame, dets, detect.tf_minutes(tf), complete)
                if with_baseline and complete:
                    base_all += baseline(frame, s, day, tf, BASELINE_EVERY if tf == '1m' else 1, phase_of)
        dd = daily.get(s)
        if dd is not None and not dd.empty and (dd.index.date == day).any():
            upto = dd[dd.index.date <= day]
            dets = detect.detect_frame(upto, s, '1d', day)
            for d in dets:
                d['universe'] = universe
            dets_all += dets
            i_day = len(upto) - 1
            full = dd[dd.index.date <= day + datetime.timedelta(days=10)]
            if len(full) >= i_day + 6:                       # 5 sessions after the day
                for d in dets:
                    lab = outcome.label(full, i_day, d['direction'], i_day + 6, d.get('stop'), 390)
                    if lab is not None:
                        outs_all.append(_outcome_record(d, lab))
    ds = day.isoformat()
    counts = {
        'tickers': len(syms), 'with_bars': sum(1 for s in syms if minute.get(s) is not None and not minute[s].empty),
        'detections': store.append_unique(store.day_file('detections', ds, data_dir), dets_all),
        'outcomes': store.append_unique(store.day_file('outcomes', ds, data_dir), outs_all),
        'candles': store.append_unique(store.day_file('candles', ds, data_dir), cand_all),
    }
    if base_all:
        store.write_gz_jsonl(store.root(data_dir) / 'baseline' / f'{ds}.jsonl.gz', base_all)
    counts['baseline'] = len(base_all)
    return counts
