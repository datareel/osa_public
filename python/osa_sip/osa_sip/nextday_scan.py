# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The next-day runner scan (design rule 2026-11-06: "What clues do we have from yesterday that led to all bounces today? ...
We need to be able to find with a high degree of certainty who the next runners will be.").

Study: claude_code_docs OSA_1106_CLUES.md. 11/05 was a semis / AI margin-call crash (every name closed at its low on
2-3x last-hour volume); 11/06 bounced (SOXL +19 % gap, AMD +10 %, MU / CRDO / SNDK +8-11 % gaps). The two years of
daily bars say the price washout plus a crowded group crash is the best of the simple rules (about 2 in 3 next
days close up, about 3 in 4 run 5 % above the close), and the options flow alone has no edge. This scan is a
ranked watch list, not a buy signal.

After the close (16:05) and after hours (20:00) it scores the premium list, the 3x / 2x ETFs and the day's
runners / gainers / losers on four signal families (on an early close day the session's times follow the close:
market_calendar, as osa_prod's osa_sip_nextday):

  (a) options   OTM call volume against its own 10-day average, the freshest OTM call strike (today's volume
                against all earlier volume of that contract: the open interest proxy that replays), call $ against
                put $ (OTM, nearest weekly expiry), put/call against the group's median
  (b) capitulation  close location in the day range, last-30-minute volume share, a new low in the last 30
                minutes, the share of the group whose low came in the last 30 minutes (synchronized lows)
  (c) oversold  RSI(2), StochRSI, 3-day move, distance under the 20-day average and under the day's VWAP,
                200-day hold, relative strength against the group
  (d) after hours  the 16:00-20:00 move, and the news tone since 09:30

Outputs (nothing is installed; the crontab lines in automate/osa_models_prod2.crontab are commented out):

  screeners/sip/nextday/nextday_watchlist.csv / .json     the ranked "tomorrow long" list the pre-market reads
  screeners/sip/nextday/archive/nextday_<stamp>.csv        every run
  screeners/sip/validation/nextday/learning.jsonl          one 'nextday_pick' record per row and run; the 20:00
                                                           review adds 'nextday_outcome' records for the day before
  screeners/sip/validation/nextday/summary.json            rolling hit rates per signal (the review)

Commands (python/osa_sip/osa_sip_nextday_scan.py):
  scan    [--phase close|after] [--now ISO]        the list
  review  [--day YYYY-MM-DD]                        scores the list of the trading day before --day (default today)
  replay  --start D --end D [--options]             replays the rules on past days and prints the hit rates

  scan / review --record DIR    also write the inputs it fetched (bars, OPRA bars, meta) to DIR
  scan / review --inputs DIR    read the inputs from DIR instead of fetching them (parity with the C++ twin)

C++ (osa_prod's osa_sip_nextday, the twin of scan and review; replay stays Python). 11/23/2026: no switch file;
only OSA_SIP_NEXTDAY=cpp in the environment (a parity / dev hook, $OSA_PROD_REPO/cpp/bin) runs it. With cpp, scan / review run cpp/bin/osa_sip_nextday with the same arguments; a missing binary, a
non-zero exit or a run past OSA_SIP_NEXTDAY_TIMEOUT (900 s) = this module runs instead (the fallback). One line per
use in <data>/var/osa_sip_run_cpp/nextday_engine.jsonl.

NOTICE: Output is a rules based estimate from past bars. It is not financial advice.
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import math
import os
import statistics as st
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger('osa_sip.nextday')

ET = 'America/New_York'
LEVERAGED = ['SOXL', 'TQQQ', 'TECL', 'UPRO', 'SPXL', 'TNA', 'LABU', 'FAS', 'FNGU', 'NVDL', 'AMDL', 'TSLL', 'MSTU',
             'CONL', 'PLTU', 'MUU']
WIDE_BAND = {'SOXL', 'TQQQ', 'TECL', 'UPRO', 'SPXL', 'TNA', 'LABU', 'FAS', 'FNGU', 'NVDL', 'AMDL', 'TSLL', 'MSTU',
             'CONL', 'PLTU', 'MUU'}
GROUPS = {
    'semis_ai': ['NVDA', 'AMD', 'MU', 'AVGO', 'ARM', 'ALAB', 'MRVL', 'CRDO', 'SNDK', 'LITE', 'INTC', 'SMCI', 'SOXL',
                 'SMH', 'COHR', 'QCOM', 'TER', 'STX', 'MTSI', 'VRT', 'CRWV', 'NBIS', 'BE', 'CLS', 'TSM', 'PLTR', 'NVDL',
                 'AMDL', 'MUU', 'TECL', 'CBRS', 'PLTU', 'WDC', 'ANET', 'ON', 'AMAT', 'LRCX', 'KLAC'],
    'crypto': ['COIN', 'MSTR', 'CONL', 'MSTU', 'IREN', 'HOOD', 'MARA', 'RIOT', 'CLSK'],
    'index': ['TQQQ', 'UPRO', 'SPXL', 'TNA', 'FNGU', 'FAS', 'QQQ', 'SPY'],
    'tesla': ['TSLA', 'TSLL'],
    'mega': ['META', 'AAPL', 'MSFT', 'AMZN', 'GOOGL', 'NFLX'],
}
GROUP_OF = {s: g for g, names in GROUPS.items() for s in names}
OPTIONS_MAX = 40                      # option chains pulled per run (the most traded names first)
OPRA_BARS = 'https://data.alpaca.markets/v1beta1/options/bars'
MIN_PRICE, MIN_DOLLAR_VOL = 5.0, 20e6
LIST_SIZE = 25

# Signal points (the 11/06 study; see the doc). Options get small weights: alone they showed no edge in replay.
POINTS = {
    'washout_3d': 15, 'under_20d': 10, 'rsi2_lt10': 10,                     # (c) oversold
    'close_at_low': 8, 'late_low_on_volume': 7, 'rvol_2x': 5,             # (b) capitulation
    'group_crash': 10, 'group_sync_lows': 5,                               # crowded group
    'holds_200d': 3, 'stoch_oversold': 3, 'under_vwap': 2, 'rs_vs_group': 3,
    'ah_up_2': 10, 'ah_up_5': 5, 'ah_down_2': -10,                         # (d) after hours
    'news_up': 3, 'news_down': -5,
    'opt_call_over_put': 5, 'opt_pc_low_vs_group': 3, 'opt_fresh_strike': 2, 'opt_call_surge': 2,   # (a)
}
DEPTH_POINTS, AH_POINTS = 10, 10      # continuous: the 3-day drop (to -40 %) and the after-hours move (to +8 %),
                                       # the two best rank correlates of the 11/06 run inside the crashed group
MAX_POINTS = sum(v for v in POINTS.values() if v > 0) + DEPTH_POINTS + AH_POINTS


# --------------------------------------------------------------------------------------------- paths
def out_dir(root: Path) -> Path:
    return Path(root) / 'screeners' / 'sip' / 'nextday'


def learn_dir(root: Path) -> Path:
    return Path(root) / 'screeners' / 'sip' / 'validation' / 'nextday'


# ----------------------------------------------------------------------------------------- indicators
def rsi(close, n: int = 14) -> float:
    c = np.asarray(close, dtype=float)
    if len(c) <= n:
        return float('nan')
    d = np.diff(c)
    g, l = np.clip(d, 0, None), np.clip(-d, 0, None)
    ag, al = g[:n].mean(), l[:n].mean()
    for i in range(n, len(d)):
        ag, al = (ag * (n - 1) + g[i]) / n, (al * (n - 1) + l[i]) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def stoch_rsi_k(close, n: int = 14) -> float:
    c = list(map(float, close))
    if len(c) < 3 * n:
        return float('nan')
    r = [rsi(c[:i + 1], n) for i in range(len(c) - n - 2, len(c))]
    lo, hi = min(r[-n:]), max(r[-n:])
    return 50.0 if hi == lo else 100 * (r[-1] - lo) / (hi - lo)


# ----------------------------------------------------------------------------------------- features
def daily_features(df: pd.DataFrame, day: datetime.date) -> dict | None:
    """Features of `day` from daily bars (Open/High/Low/Close/Volume, a date index). None without 25 bars."""
    if df is None or df.empty:
        return None
    df = df[df.index.date <= day]
    if len(df) < 25 or df.index[-1].date() != day:
        return None
    c, h, l, v, o = (df[k].to_numpy(dtype=float) for k in ('Close', 'High', 'Low', 'Volume', 'Open'))
    rets = c[1:] / c[:-1] - 1
    sd = float(np.std(rets[-21:-1])) if len(rets) > 21 else float('nan')
    tr = np.maximum(h[1:], c[:-1]) - np.minimum(l[1:], c[:-1])
    f = dict(close=c[-1], open=o[-1], high=h[-1], low=l[-1], prev_close=c[-2], chg=c[-1] / c[-2] - 1,
             chg3=c[-1] / c[-4] - 1, loc=(c[-1] - l[-1]) / (h[-1] - l[-1]) if h[-1] > l[-1] else 0.5,
             rvol=v[-1] / v[-21:-1].mean() if v[-21:-1].mean() else float('nan'), dollar_vol=v[-1] * c[-1],
             rsi14=rsi(c[-150:]), rsi2=rsi(c[-60:], 2), stoch_k=stoch_rsi_k(c[-80:]),
             atr=float(tr[-14:].mean()), d20=c[-1] / c[-20:].mean() - 1,
             d50=c[-1] / c[-50:].mean() - 1 if len(c) >= 50 else float('nan'),
             d200=c[-1] / c[-200:].mean() - 1 if len(c) >= 200 else float('nan'))
    f['z'] = f['chg'] / sd if sd and sd == sd else float('nan')
    f['atr_pct'] = f['atr'] / c[-1]
    return f


def early_closes(root=None) -> dict:
    """The early closes (market_calendar: the SIP manager's config over the built-in NYSE list): $OSAvar, else the
    data folder's var (osa_prod's osa_sip_nextday early_closes)."""
    from . import market_calendar
    var = os.environ.get('OSAvar') or (str(Path(root) / 'var') if root is not None else None)
    return market_calendar.closes(var)


def default_phase(now: datetime.datetime, table=None) -> str:
    """'after' from 19:00 (16:00 on a 13:00 early close: the after-hours end moves with the close), else 'close'."""
    from . import market_calendar
    close = market_calendar.close_minute(now.date(), table)
    return 'after' if now.hour * 60 + now.minute >= market_calendar.shift_minute(19 * 60, close) else 'close'


def intraday_features(df: pd.DataFrame, day: datetime.date, table=None) -> dict:
    """Last-hour volume, a late low, VWAP distance and the after-hours move from 5m / 30m bars of `day` (ET index;
    pre/post bars allowed). The regular session is 9:30 to the day's close and the after hours the close to 4 hours
    later (16:00-20:00, on a 13:00 early close 13:00-17:00); the last 30 / 60 minutes are the session's own (12:30 /
    12:00 on an early close). table: the early closes (market_calendar; None: its default)."""
    if df is None or df.empty:
        return {}
    from . import market_calendar
    close_m = market_calendar.close_minute(day, table)
    ah_end = close_m + (market_calendar.EXTENDED_END - market_calendar.REGULAR_CLOSE)
    d = df[df.index.date == day]
    t = d.index.hour * 60 + d.index.minute
    reg, ah = d[(t >= 570) & (t < close_m)], d[(t >= close_m) & (t < ah_end)]
    if reg.empty:
        return {}
    rt = reg.index.hour * 60 + reg.index.minute
    vol = float(reg['Volume'].sum()) or 1.0
    last30, last60 = reg[rt >= close_m - 30], reg[rt >= close_m - 60]
    lo = float(reg['Low'].min())
    tp = (reg['High'] + reg['Low'] + reg['Close']) / 3
    close = float(reg['Close'].iloc[-1])
    f = dict(last30=float(last30['Volume'].sum()) / vol, last60=float(last60['Volume'].sum()) / vol,
             low_last30=bool(len(last30) and float(last30['Low'].min()) <= lo * 1.001),
             vwap_dist=close / float((tp * reg['Volume']).sum() / vol) - 1)
    if not ah.empty:
        f.update(ah_move=float(ah['Close'].iloc[-1]) / close - 1, ah_low=float(ah['Low'].min()),
                 ah_high=float(ah['High'].max()), ah_vol_share=float(ah['Volume'].sum()) / vol)
    return f


def group_features(rows: list[dict]) -> None:
    """Adds the group's crash breadth, synchronized late lows and each row's move against its group median."""
    by = {}
    for r in rows:
        by.setdefault(r['group'], []).append(r)
    every = [r for r in rows if r.get('z') == r.get('z') and r.get('z') is not None]
    breadth_all = sum(r['z'] <= -1.5 for r in every) / len(every) if every else 0.0
    for g, rs in by.items():
        zs = [r for r in rs if r.get('z') == r.get('z') and r.get('z') is not None]
        breadth = sum(r['z'] <= -1.5 for r in zs) / len(zs) if len(zs) >= 3 else breadth_all
        late = [r for r in rs if 'low_last30' in r]
        sync = sum(bool(r['low_last30']) for r in late) / len(late) if len(late) >= 3 else float('nan')
        med = st.median(r['chg'] for r in rs) if rs else 0.0
        for r in rs:
            r['group_breadth'], r['group_sync'], r['rs_group'] = breadth, sync, r['chg'] - med
            r['market_breadth'] = breadth_all


# ------------------------------------------------------------------------------------ options (OPRA bars)
def _strike_grid(px: float) -> float:
    return 0.5 if px < 25 else 1.0 if px < 100 else 2.5 if px < 300 else 5.0


def next_expiry(day: datetime.date) -> datetime.date:
    """The first Friday after `day` (a holiday Friday's contracts expire on Thursday: then no bars are found)."""
    return day + datetime.timedelta(days=((4 - day.weekday()) % 7) or 7)


def occ(sym: str, exp: datetime.date, kind: str, strike: float) -> str:
    return f"{sym}{exp.strftime('%y%m%d')}{kind}{int(round(strike * 1000)):08d}"


def opra_bars(names: list[str], start: datetime.date, end: datetime.date, keys: tuple, opener=urllib.request.urlopen,
              pause: float = 0.35) -> dict:
    """{contract: [{t, v, vw, c}]} daily bars from the Alpaca options data API (headers only, never logged)."""
    out = {}
    for i in range(0, len(names), 100):
        token = None
        while True:
            q = {'symbols': ','.join(names[i:i + 100]), 'timeframe': '1Day', 'start': start.isoformat(),
                 'end': end.isoformat(), 'limit': 10000}
            if token:
                q['page_token'] = token
            req = urllib.request.Request(OPRA_BARS + '?' + urllib.parse.urlencode(q),
                                         headers={'APCA-API-KEY-ID': keys[0], 'APCA-API-SECRET-KEY': keys[1]})
            doc = None
            for attempt in range(4):
                try:
                    with opener(req, timeout=30) as resp:
                        doc = json.loads(resp.read().decode())
                    break
                except Exception as error:      # noqa: BLE001 - retried, then the chain is skipped
                    log.debug('OPRA bars retry %d: %s', attempt, type(error).__name__)
                    time.sleep(3 * (attempt + 1))
            if doc is None:
                break
            for name, bars in (doc.get('bars') or {}).items():
                out.setdefault(name, []).extend(bars)
            token = doc.get('next_page_token')
            time.sleep(pause)
            if not token:
                break
    return out


_OPRA_CACHE: dict = {}


def option_features(sym: str, day: datetime.date, closes: dict, keys: tuple, opener=urllib.request.urlopen,
                    cache: bool = False) -> dict:
    """Options flow of `day` on the nearest weekly expiry, with a 10-day baseline of the same measures.
    closes: {date: close} of the underlying. Same definitions as the replay."""
    days = sorted(d for d in closes if d <= day)[-11:]
    if not days or days[-1] != day:
        return {}
    band = 0.30 if sym in WIDE_BAND else 0.15
    per_day = {}
    for exp in sorted({next_expiry(d) for d in days}):
        ds = [d for d in days if next_expiry(d) == exp]
        bars = _OPRA_CACHE.get((sym, exp)) if cache else None
        if bars is None:
            # the strikes around every close of the expiry's week (a replay fetches the whole week once; the band
            # filter below uses only the day's own close, so the wider fetch looks at no later data)
            week = [d for d in closes if next_expiry(d) == exp]
            lo, hi = min(closes[d] for d in week) * (1 - band), max(closes[d] for d in week) * (1 + band)
            g = _strike_grid(st.mean(closes[d] for d in week))
            k, names = math.floor(lo / g) * g, []
            while k <= hi:
                names += [occ(sym, exp, 'C', k), occ(sym, exp, 'P', k)]
                k += g
            bars = _opra(sym, exp, names, exp - datetime.timedelta(days=14), exp, keys, opener)
            if cache:
                _OPRA_CACHE[(sym, exp)] = bars
        for d in ds:
            px = closes[d]
            m = dict(cv=0.0, pv=0.0, cprem=0.0, pprem=0.0, fresh=0.0, fresh_strike=None)
            for name, bs in bars.items():
                kind, strike = name[-9], int(name[-8:]) / 1000
                today = [b for b in bs if b['t'][:10] == d.isoformat()]
                if not today:
                    continue
                v, vw = float(today[0]['v']), float(today[0].get('vw') or today[0]['c'])
                prior = sum(float(b['v']) for b in bs if b['t'][:10] < d.isoformat())
                if kind == 'C' and px < strike <= px * (1 + band):
                    m['cv'] += v
                    m['cprem'] += v * vw * 100
                    if v >= 1000 and v / (prior + 1) > m['fresh']:
                        m['fresh'], m['fresh_strike'] = v / (prior + 1), strike
                elif kind == 'P' and px * (1 - band) <= strike < px:
                    m['pv'] += v
                    m['pprem'] += v * vw * 100
            per_day[d] = m
    f = per_day.get(day)
    if not f:
        return {}
    prev = [per_day[d] for d in days[:-1] if d in per_day]
    avg = lambda k: st.mean(p[k] for p in prev) if len(prev) >= 5 else 0.0
    f = dict(f)
    f['pc'] = f['pv'] / f['cv'] if f['cv'] else float('nan')
    f['cv_rel'] = f['cv'] / avg('cv') if avg('cv') else float('nan')
    f['cprem_rel'] = f['cprem'] / avg('cprem') if avg('cprem') else float('nan')
    return {'opt_' + k: v for k, v in f.items()}


def options_vs_group(rows: list[dict]) -> None:
    pcs = [r['opt_pc'] for r in rows if r.get('opt_pc') == r.get('opt_pc') and r.get('opt_pc') is not None]
    med = st.median(pcs) if pcs else float('nan')
    for r in rows:
        if r.get('opt_pc') is not None:
            r['opt_pc_vs_group'] = r['opt_pc'] / med if med else float('nan')


# ------------------------------------------------------------------------------------------------ news
RATING = {'explode': 2, 'up_big': 2, 'up_lot': 1.5, 'up': 1, 'up_little': 0.5, 'down_little': -0.5, 'down': -1,
          'down_lot': -1.5, 'down_big': -2}


def news_tone(news_store: Path, days: list[datetime.date], since_iso: str, until_iso: str) -> dict:
    """{ticker: (count, mean rating)} of the news store items between the two UTC ISO times."""
    seen, out = set(), {}
    for d in days:
        p = Path(news_store) / d.isoformat() / 'news.jsonl'
        if not p.exists():
            continue
        with open(p) as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get('id') in seen or not (since_iso <= r.get('time', '') <= until_iso):
                    continue
                seen.add(r.get('id'))
                for s in r.get('subjects') or r.get('symbols') or []:
                    a = out.setdefault(s, [0, 0.0])
                    a[0] += 1
                    a[1] += RATING.get(r.get('rating') or '', 0)
    return {s: (n, tot / n) for s, (n, tot) in out.items()}


# --------------------------------------------------------------------------------------------- scoring
def _ok(x) -> bool:
    return x is not None and x == x


def signals(r: dict) -> dict:
    """Which signals fire for a feature row ({name: True})."""
    s = {
        'washout_3d': r['chg3'] <= -0.15, 'under_20d': r['d20'] <= -0.20, 'rsi2_lt10': r['rsi2'] < 10,
        'close_at_low': r['loc'] <= 0.05,
        'late_low_on_volume': bool(r.get('low_last30')) and r.get('last30', 0) >= 0.15,
        'rvol_2x': r['rvol'] >= 2, 'group_crash': r.get('group_breadth', 0) >= 0.40,
        'group_sync_lows': _ok(r.get('group_sync')) and r['group_sync'] >= 0.5,
        'holds_200d': _ok(r.get('d200')) and r['d200'] >= -0.03,
        'stoch_oversold': _ok(r.get('stoch_k')) and r['stoch_k'] <= 10,
        'under_vwap': _ok(r.get('vwap_dist')) and r['vwap_dist'] <= -0.02,
        'rs_vs_group': r.get('rs_group', 0) >= 0.02 and r['chg'] < 0,
        'ah_up_2': r.get('ah_move', 0) >= 0.02, 'ah_up_5': r.get('ah_move', 0) >= 0.05,
        'ah_down_2': r.get('ah_move', 0) <= -0.02,
        'news_up': r.get('news_n', 0) > 0 and r.get('news_tone', 0) > 0.3,
        'news_down': r.get('news_n', 0) > 0 and r.get('news_tone', 0) < -0.3,
        'opt_call_over_put': r.get('opt_cprem', 0) >= 2 * max(r.get('opt_pprem', 0), 1) and r.get('opt_cv', 0) > 0,
        'opt_pc_low_vs_group': _ok(r.get('opt_pc_vs_group')) and r['opt_pc_vs_group'] <= 0.6,
        'opt_fresh_strike': r.get('opt_fresh', 0) >= 20,
        'opt_call_surge': _ok(r.get('opt_cv_rel')) and r['opt_cv_rel'] >= 2,
    }
    return {k: True for k, v in s.items() if v}


def rule_bucket(r: dict, sig: dict) -> str:
    """The study's rule the row meets (the strongest first): R6 > R8 > R5 > R1 > down day > none.
    R6 = R5 in a crowded group crash; R8 = R1 with the day's low in the last 30 minutes on >= 15 % of the volume."""
    r5 = sig.get('washout_3d') and sig.get('under_20d') and sig.get('rsi2_lt10')
    if r5 and sig.get('group_crash'):
        return 'R6'
    r1 = _ok(r.get('z')) and r['z'] <= -2 and r['loc'] <= 0.10 and r['rvol'] >= 2
    if r1 and sig.get('late_low_on_volume'):
        return 'R8'
    if r5:
        return 'R5'
    if r1:
        return 'R1'
    if _ok(r.get('z')) and r['z'] <= -2:
        return 'down'
    return ''


def score_row(r: dict) -> dict:
    sig = signals(r)
    pts = sum(POINTS[k] for k in sig)
    pts += DEPTH_POINTS * min(1.0, max(0.0, -r['chg3'] / 0.40))
    pts += AH_POINTS * min(1.0, max(0.0, (r.get('ah_move') or 0.0) / 0.08))
    r['signals'] = sorted(sig)
    r['rule'] = rule_bucket(r, sig)
    r['score'] = round(max(0.0, 100.0 * pts / MAX_POINTS), 1)
    # a setup only when a measured rule fires; the rest is 'watch' (replay: a daily top 5 without a rule = coin flip)
    # bad news on the name (an earnings collapse, not a crowd washout) never makes a setup
    r['kind'] = ('setup' if r['rule'] in SETUP_RULES and not sig.get('news_down') else
                 'watch' if r['rule'] or sig.get('rsi2_lt10') or sig.get('ah_up_5') else '')
    return r


def levels(r: dict) -> dict:
    """Entry levels for the pre-market: buy-at-close, the flush limit, the reclaim trigger, stop and targets."""
    c, atr = r['close'], r['atr']
    flush = min(r.get('ah_low', c), c - 0.5 * atr)
    return dict(entry_close=round(c, 2), entry_flush=round(flush, 2),
                entry_reclaim=round(max(c, r.get('ah_high', c)), 2),
                stop=round(min(r['low'], flush) - 0.25 * atr, 2),
                target_1=round(c + 0.75 * atr, 2), target_2=round(max(r['open'], c + 1.5 * atr), 2))


# -------------------------------------------------------------------------------------------- universe
def universe(root: Path, day: datetime.date) -> dict:
    """{symbol: source} from the premium list, the 3x / 2x ETFs and the day's SIP candidates / Finviz movers."""
    root = Path(root)
    out = {}
    try:
        prem = json.loads((root / 'var' / 'osa_sip_run_cpp' / 'premium_effective.json').read_text())['selected']
        out.update({s: 'premium' for s in prem})
    except (OSError, ValueError, KeyError):
        log.warning('no premium list')
    for s in LEVERAGED:
        out.setdefault(s, 'leveraged')
    cand = root / 'screeners' / 'sip' / 'reports' / 'sip_candidates.csv'
    if cand.exists():
        try:
            df = pd.read_csv(cand)
            # stable: equal scores keep the file's order (numpy's quicksort orders ties by CPU; the C++ twin sorts
            # stably too)
            df = df[(df['Close'] >= MIN_PRICE)].sort_values('SIP_Score', ascending=False, kind='stable').head(40)
            for s in df['Ticker']:
                out.setdefault(str(s), 'sip_candidate')
        except Exception as error:      # noqa: BLE001
            log.warning('candidates: %s', error)
    fv = root / 'screeners' / 'sip' / 'validation' / 'finviz_check' / f"{day.strftime('%Y%m%d')}.jsonl"
    if fv.exists():
        for line in fv.read_text().splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get('tradable') and (r.get('price') or 0) >= MIN_PRICE:
                out.setdefault(r['ticker'], 'finviz_' + r.get('side', ''))
    for s in ('SPY', 'QQQ', 'SMH'):
        out.setdefault(s, 'reference')
    return out


# ------------------------------------------------------------------------------------------------- scan
def _keys(env=os.environ) -> tuple | None:
    k, s = env.get('APCA_API_KEY_ID'), env.get('APCA_API_SECRET_KEY')
    return (k, s) if k and s else None


def build_rows(day: datetime.date, uni: dict, daily: dict, intraday: dict, tone: dict, keys: tuple | None,
               with_options: bool = True, cache: bool = False, closes: dict | None = None) -> list[dict]:
    rows = []
    for s, src in uni.items():
        f = daily_features(daily.get(s), day)
        if not f:
            continue
        f.update(intraday_features(intraday.get(s), day, closes))
        f.update(sym=s, source=src, group=GROUP_OF.get(s, 'other'))
        n, t = tone.get(s, (0, 0.0))
        f.update(news_n=n, news_tone=t)
        rows.append(f)
    group_features(rows)
    if with_options and keys:
        liquid = sorted((r for r in rows if r['close'] >= MIN_PRICE and r['source'] != 'reference'),
                        key=lambda r: -r['dollar_vol'])[:OPTIONS_MAX]
        for r in liquid:
            df = daily[r['sym']]
            closes = {d.date(): float(c) for d, c in zip(df.index, df['Close'])}
            try:
                r.update(option_features(r['sym'], day, closes, keys, cache=cache))
            except Exception as error:      # noqa: BLE001 - a missing chain only drops the options points
                log.warning('options %s: %s', r['sym'], type(error).__name__)
        options_vs_group(rows)
    for r in rows:
        score_row(r)
    return rows


def rank(rows: list[dict], size: int = LIST_SIZE) -> list[dict]:
    keep = [r for r in rows if r['kind'] and r['source'] != 'reference' and r['close'] >= MIN_PRICE
            and r['dollar_vol'] >= MIN_DOLLAR_VOL and r['sym'] not in ('SOXS', 'SQQQ')]
    order = {'R6': 0, 'R8': 1, 'R5': 2, 'R1': 3, 'down': 4, '': 5}
    keep.sort(key=lambda r: (r['kind'] != 'setup', order[r['rule']], -r['score']))
    out = keep[:size]
    for i, r in enumerate(out, 1):
        r['rank'] = i
        r.update(levels(r))
    return out


COLUMNS = ['rank', 'sym', 'kind', 'rule', 'score', 'odds', 'group', 'source', 'close', 'chg', 'chg3', 'loc', 'rvol',
           'rsi2', 'rsi14', 'stoch_k', 'd20', 'd200', 'last30', 'low_last30', 'vwap_dist', 'group_breadth',
           'group_sync', 'ah_move', 'news_n', 'news_tone', 'opt_pc', 'opt_pc_vs_group', 'opt_cv_rel', 'opt_fresh',
           'opt_fresh_strike', 'entry_close', 'entry_flush', 'entry_reclaim', 'stop', 'target_1', 'target_2',
           'signals']


SETUP_RULES = ('R6', 'R8', 'R5', 'R1')
# Measured 2026-11-06 (OSA_1106_CLUES.md): premium list + 3x / 2x ETFs, next day after the signal close.
# R6 / R5 / R1 from the module replay 2025-11-03..2026-11-05 (daily bars), R8 from the 2-year 30-minute study.
# `replay --write-odds` replaces them with odds.json.
DEFAULT_ODDS = {
    'R6': dict(n=76, days=22, up=0.71, run5=0.67, fp=0.14),
    'R8': dict(n=16, days=11, up=0.75, run5=0.75, fp=0.06),
    'R5': dict(n=161, days=53, up=0.61, run5=0.60, fp=0.22),
    'R1': dict(n=25, days=16, up=0.64, run5=0.36, fp=0.28),
}


def load_odds(root: Path) -> dict:
    p = learn_dir(root) / 'odds.json'
    try:
        return {**DEFAULT_ODDS, **json.loads(p.read_text())}
    except (OSError, ValueError):
        return dict(DEFAULT_ODDS)


def write_outputs(root: Path, now: datetime.datetime, phase: str, day: datetime.date, picks: list[dict]) -> Path:
    od, ld = out_dir(root), learn_dir(root)
    (od / 'archive').mkdir(parents=True, exist_ok=True)
    ld.mkdir(parents=True, exist_ok=True)
    odds = load_odds(root)
    for r in picks:
        o = odds.get(r['rule'])
        r['odds'] = f"{o['up']:.0%} up / {o['run5']:.0%} run>=5% (n={o['n']}, {o['days']}d)" if o else ''
    df = pd.DataFrame([{k: (';'.join(r[k]) if k == 'signals' else r.get(k)) for k in COLUMNS} for r in picks],
                      columns=COLUMNS)
    stamp = now.strftime('%Y%m%d_%H%M%S')
    tmp = od / '.nextday_watchlist.csv.tmp'
    df.to_csv(tmp, index=False, float_format='%.4f')
    os.replace(tmp, od / 'nextday_watchlist.csv')
    df.to_csv(od / 'archive' / f'nextday_{stamp}.csv', index=False, float_format='%.4f')
    doc = dict(generated=now.isoformat(), phase=phase, day=day.isoformat(),
               notice='Rules based estimate from past bars. Not financial advice.',
               picks=json.loads(df.to_json(orient='records')))
    tmp = od / '.nextday_watchlist.json.tmp'
    tmp.write_text(json.dumps(doc, indent=1))
    os.replace(tmp, od / 'nextday_watchlist.json')
    with open(ld / 'learning.jsonl', 'a') as fh:
        for r in picks:
            fh.write(json.dumps(dict(kind='nextday_pick', day=day.isoformat(), phase=phase, stamp=stamp,
                                     ticker=r['sym'], rank=r['rank'], score=r['score'], rule=r['rule'],
                                     pick_kind=r['kind'], signals=r['signals'], close=r['close'],
                                     levels={k: r[k] for k in ('entry_close', 'entry_flush', 'entry_reclaim', 'stop',
                                                               'target_1', 'target_2')})) + '\n')
    return od / 'nextday_watchlist.csv'


def fetch_bars(symbols: list[str], period: str, interval: str, prepost: bool) -> dict:
    from .alpaca_bars import history_many          # Alpaca bars in Python (osa_fetch is osa_prod's)
    key = _bars_key(period, interval)
    if _IO['replay'] is not None:
        return _load_bars(_IO['replay'] / f'{key}.jsonl', symbols, interval)
    out = {}
    for i in range(0, len(symbols), 40):
        got, tail = history_many(symbols[i:i + 40], period, interval, prepost)
        out.update(got)
    if _IO['record'] is not None:
        _save_bars(_IO['record'] / f'{key}.jsonl', out, interval)
    return out


# ------------------------------------------------------------------- recorded inputs (--record / --inputs)
# The folder: meta.json {now, today, phase, keys}, bars_<period>_1d.jsonl / bars_5m.jsonl (osa_fetch bars lines:
# k, s, d or ts, o, h, l, c, v), opra.json {"SYM|EXPIRY": {contract: [bars]}} (each chain as the API answered it,
# in its order). The C++ twin reads and writes the same files.
_IO: dict = {'record': None, 'replay': None, 'opra': {}, 'meta': {}}


def _bars_key(period: str, interval: str) -> str:
    return 'bars_5m' if interval == '5m' else f'bars_{period}_{interval}'


def _save_bars(path: Path, frames: dict, interval: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w') as fh:
        for s, df in frames.items():
            for t, row in zip(df.index, df.itertuples(index=False)):
                line = {'k': 'd', 's': s, 'd': t.date().isoformat()} if interval == '1d' else \
                    {'k': 'm', 's': s, 'ts': int(t.timestamp())}
                line.update(o=float(row.Open), h=float(row.High), l=float(row.Low), c=float(row.Close), v=int(row.Volume))
                fh.write(json.dumps(line) + '\n')


def _load_bars(path: Path, symbols, interval: str) -> dict:
    from .cpp_fetch import frame_from_lines
    want, per = set(symbols), {}
    if path.exists():
        for x in path.read_text().splitlines():
            if x.strip():
                line = json.loads(x)
                if line['s'] in want:
                    per.setdefault(line['s'], []).append(line)
    return {s: frame_from_lines(v, interval) for s, v in per.items()}


def _opra(sym, exp, names, start, end, keys, opener) -> dict:
    key = f'{sym}|{exp.isoformat()}'
    if _IO['replay'] is not None:
        return _IO['opra'].get(key, {})
    bars = opra_bars(names, start, end, keys, opener)
    if _IO['record'] is not None:
        _IO['opra'][key] = bars
    return bars


def set_inputs(record=None, replay=None) -> None:
    _IO.update(record=Path(record) if record else None, replay=Path(replay) if replay else None, opra={}, meta={})
    if replay:
        _IO['meta'] = json.loads((Path(replay) / 'meta.json').read_text())
        p = Path(replay) / 'opra.json'
        _IO['opra'] = json.loads(p.read_text()) if p.exists() else {}


def _write_record(now: datetime.datetime, phase: str, keys: bool) -> None:
    rec = _IO['record']
    if rec is None:
        return
    rec.mkdir(parents=True, exist_ok=True)
    meta = dict(now=now.isoformat(), today=datetime.datetime.now(now.tzinfo).date().isoformat(), phase=phase,
                keys=keys, engine='python')
    (rec / 'meta.json').write_text(json.dumps(meta, indent=1))
    (rec / 'opra.json').write_text(json.dumps(_IO['opra']))


def _scan_keys() -> tuple | None:
    if _IO['replay'] is not None:
        return ('replay', 'replay') if _IO['meta'].get('keys') else None
    return _keys()


def last_session(now: datetime.datetime, daily: dict) -> datetime.date:
    ref = daily.get('SPY')
    if ref is not None and not ref.empty:
        return max(d.date() for d in ref.index if d.date() <= now.date())
    return now.date()


def scan(root: Path, now: datetime.datetime, phase: str, with_options: bool = True) -> list[dict]:
    uni = universe(root, now.date())
    syms = sorted(uni)
    daily = fetch_bars(syms, '1y', '1d', False)
    day = last_session(now, daily)
    today = datetime.datetime.now(now.tzinfo).date()       # osa_fetch periods count back from the real clock
    intraday = fetch_bars(syms, '1d' if day == today else '5d', '5m', True)
    store = Path(root) / 'db' / 'news' / 'store'
    tone = news_tone(store, [day, day + datetime.timedelta(days=1)], f'{day.isoformat()}T13:30',
                     now.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
    keys = _scan_keys()
    rows = build_rows(day, uni, daily, intraday, tone, keys, with_options, closes=early_closes(root))
    picks = rank(rows)
    path = write_outputs(root, now, phase, day, picks)
    _write_record(now, phase, bool(keys))
    log.info('next-day scan %s %s: %d scored, %d listed -> %s', day, phase, len(rows), len(picks), path)
    return picks


# ----------------------------------------------------------------------------------------------- review
def outcome(daily_df: pd.DataFrame, day: datetime.date, close: float) -> dict | None:
    if daily_df is None or daily_df.empty:         # no bars for the ticker (pd.DataFrame() has no date index)
        return None
    nxt = daily_df[daily_df.index.date > day]
    if nxt.empty:
        return None
    n = nxt.iloc[0]
    o, h, l, c = (float(n[k]) for k in ('Open', 'High', 'Low', 'Close'))
    return dict(next_day=nxt.index[0].date().isoformat(), gap=o / close - 1, o2h=h / o - 1, c2c=c / close - 1,
                maxrun=h / close - 1, flush=l / close - 1)


def review(root: Path, day: datetime.date, run5: float = 0.05) -> dict:
    """Scores the picks made on the trading day before `day` against `day`'s bars; appends outcome records and
    rewrites summary.json (hit rates per signal and per rule over every reviewed pick)."""
    ld = learn_dir(root)
    path = ld / 'learning.jsonl'
    recs = [json.loads(x) for x in path.read_text().splitlines() if x.strip()] if path.exists() else []
    picks = [r for r in recs if r['kind'] == 'nextday_pick']
    done = {(r['day'], r['phase'], r['ticker']) for r in recs if r['kind'] == 'nextday_outcome'}
    todo = [r for r in picks if r['day'] < day.isoformat() and (r['day'], r['phase'], r['ticker']) not in done]
    if todo:
        daily = fetch_bars(sorted({r['ticker'] for r in todo}), '1mo', '1d', False)
        with open(path, 'a') as fh:
            for r in todo:
                o = outcome(daily.get(r['ticker'], pd.DataFrame()), datetime.date.fromisoformat(r['day']), r['close'])
                if not o:
                    continue
                o.update(kind='nextday_outcome', day=r['day'], phase=r['phase'], ticker=r['ticker'], rule=r['rule'],
                         signals=r['signals'], score=r['score'], hit_up=bool(o['c2c'] > 0), hit_run=bool(o['maxrun'] >= run5),
                         flush_filled=bool(o['flush'] <= r['levels']['entry_flush'] / r['close'] - 1))
                fh.write(json.dumps(o) + '\n')
                recs.append(o)
    if _IO['record'] is not None:
        _IO['record'].mkdir(parents=True, exist_ok=True)
        if not todo:
            (_IO['record'] / 'bars_1mo_1d.jsonl').write_text('')
        (_IO['record'] / 'meta.json').write_text(json.dumps(dict(day=day.isoformat(), engine='python'), indent=1))
    outs = [r for r in recs if r['kind'] == 'nextday_outcome']
    summ = {'reviewed': len(outs), 'days': len({r['day'] for r in outs}), 'run_threshold': run5,
            'by_rule': _rates(outs, lambda r: [r['rule'] or 'none']),
            'by_signal': _rates(outs, lambda r: r['signals'])}
    (ld / 'summary.json').write_text(json.dumps(summ, indent=1))
    return summ


def _rates(outs: list[dict], keys_of) -> dict:
    agg = {}
    for r in outs:
        for k in keys_of(r):
            agg.setdefault(k, []).append(r)
    return {k: dict(n=len(v), up=sum(x['hit_up'] for x in v) / len(v), run=sum(x['hit_run'] for x in v) / len(v),
                    avg_c2c=st.mean(x['c2c'] for x in v), avg_maxrun=st.mean(x['maxrun'] for x in v))
            for k, v in sorted(agg.items())}


# ----------------------------------------------------------------------------------------------- replay
def replay(root: Path, start: datetime.date, end: datetime.date, with_options: bool, symbols: list[str] | None = None,
           run5: float = 0.05, write_odds: bool = False) -> dict:
    """Rebuilds the daily features (no intraday, no news: not stored that far back) and, with --options, the OPRA
    flow for every day of the range; reports each signal alone and the rules, with next-day outcomes."""
    syms = symbols or sorted(set(universe(root, end)) - {'SOXS', 'SQQQ'})
    daily = fetch_bars(syms, '2y', '1d', False)
    keys = _keys() if with_options else None
    ref = daily.get('SPY')
    days = [d.date() for d in ref.index if start <= d.date() <= end] if ref is not None else []
    events = []
    for day in days:
        uni = {s: 'replay' for s in syms if s not in ('SPY', 'QQQ', 'SMH')}
        rows = build_rows(day, uni, daily, {}, {}, keys, with_options, cache=True)
        for r in rows:
            o = outcome(daily[r['sym']], day, r['close'])
            if o:
                r.update(o, day=day.isoformat())
                events.append(r)
    rep = {}
    names = ['all'] + list(POINTS) + ['R1', 'R5', 'R6', 'top5_score']
    top5 = set()
    for day in days:
        ds = [r for r in events if r['day'] == day.isoformat() and r['kind']]
        top5 |= {(r['day'], r['sym']) for r in sorted(ds, key=lambda r: -r['score'])[:5]}
    for name in names:
        if name == 'all':
            sel = events
        elif name in ('R1', 'R5', 'R6'):
            sel = [r for r in events if r['rule'] == name or (name == 'R5' and r['rule'] == 'R6')]
        elif name == 'top5_score':
            sel = [r for r in events if (r['day'], r['sym']) in top5]
        else:
            sel = [r for r in events if name in r['signals']]
        if not sel:
            continue
        rep[name] = dict(n=len(sel), days=len({r['day'] for r in sel}), up=sum(r['c2c'] > 0 for r in sel) / len(sel),
                         run5=sum(r['maxrun'] >= run5 for r in sel) / len(sel),
                         fp=sum(r['maxrun'] < 0.02 for r in sel) / len(sel),
                         avg_gap=st.mean(r['gap'] for r in sel), avg_o2h=st.mean(r['o2h'] for r in sel),
                         avg_c2c=st.mean(r['c2c'] for r in sel), avg_maxrun=st.mean(r['maxrun'] for r in sel))
    if write_odds:
        learn_dir(root).mkdir(parents=True, exist_ok=True)
        (learn_dir(root) / 'odds.json').write_text(json.dumps({k: rep[k] for k in ('R1', 'R5', 'R6') if k in rep},
                                                              indent=1))
    return rep


# ------------------------------------------------------------------------------------- the C++ twin
from . import prod_bin  # noqa: E402
CPP_BINARY = prod_bin.prod_bin('osa_sip_nextday')
ENGINES = ('python', 'cpp')


def engine(data_root, env=None) -> tuple[str, str]:
    """(engine, why): OSA_SIP_NEXTDAY (a parity / dev hook: osa_prod's binary), else python (11/23/2026: no switch file)."""
    env = os.environ if env is None else env
    v = env.get('OSA_SIP_NEXTDAY', '').strip().lower()
    if v in ENGINES:
        return v, 'OSA_SIP_NEXTDAY'
    return 'python', 'default'


def run_cpp(args: list, binary=None, timeout: float | None = None) -> tuple[bool, str]:
    """Runs the C++ twin (its output goes to this process's stdout / stderr). (ok, why not)."""
    import subprocess
    import sys
    binary = Path(binary or CPP_BINARY)
    timeout = timeout or float(os.environ.get('OSA_SIP_NEXTDAY_TIMEOUT') or 900)
    if not (binary.exists() and os.access(binary, os.X_OK)):
        return False, f'no binary {binary}'
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        r = subprocess.run([str(binary)] + [str(x) for x in args], timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f'timeout after {timeout:.0f} s'
    except OSError as error:
        return False, f'{type(error).__name__}: {error}'
    return (True, '') if r.returncode == 0 else (False, f'exit {r.returncode}')


def _engine_line(data_root, line: dict) -> None:
    try:
        d = Path(data_root) / 'var' / 'osa_sip_run_cpp'
        d.mkdir(parents=True, exist_ok=True)
        with open(d / 'nextday_engine.jsonl', 'a') as fh:
            fh.write(json.dumps(line) + '\n')
    except OSError:
        pass


def _cpp_args(a, root) -> list:
    out = [a.command, '--data-dir', str(root)]
    for opt in ('phase', 'now', 'day', 'record', 'inputs'):
        v = getattr(a, opt)
        if v:
            out += ['--' + opt, str(v)]
    if a.no_options:
        out.append('--no-options')
    return out


# ------------------------------------------------------------------------------------------------- main
def main(argv=None) -> int:
    from .config import default_data_dir
    ap = argparse.ArgumentParser(description='OSA SIP next-day runner scan')
    ap.add_argument('command', choices=('scan', 'review', 'replay'))
    ap.add_argument('--data-dir', type=Path, default=None)
    ap.add_argument('--phase', choices=('close', 'after'), default=None)
    ap.add_argument('--now', default=None, help='ISO time (ET) instead of the clock')
    ap.add_argument('--day', default=None)
    ap.add_argument('--start', default=None)
    ap.add_argument('--end', default=None)
    ap.add_argument('--symbols', default=None)
    ap.add_argument('--options', action='store_true', help='replay: also the OPRA flow (slow: about 3 calls per name-day week)')
    ap.add_argument('--no-options', action='store_true', help='scan: skip the option chains')
    ap.add_argument('--write-odds', action='store_true', help='replay: store the R1/R5/R6 odds the list shows')
    ap.add_argument('--record', default=None, help='scan / review: also write the fetched inputs to this folder')
    ap.add_argument('--inputs', default=None, help='scan / review: read recorded inputs instead of fetching')
    ap.add_argument('--log-level', default='INFO')
    a = ap.parse_args(argv)
    logging.basicConfig(level=a.log_level, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    os.environ.setdefault('TZ', ET)
    root = a.data_dir or default_data_dir()
    tz = __import__('zoneinfo').ZoneInfo(ET)
    now = datetime.datetime.fromisoformat(a.now).replace(tzinfo=tz) if a.now else datetime.datetime.now(tz)
    if a.command in ('scan', 'review'):
        name, why = engine(root)
        if name == 'cpp':
            t0 = time.time()
            ok, error = run_cpp(_cpp_args(a, root))
            _engine_line(root, dict(at=datetime.datetime.now(tz).isoformat(timespec='seconds'), command=a.command,
                                    engine='cpp', why=why, ok=ok, error=error, seconds=round(time.time() - t0, 1),
                                    published='cpp' if ok else 'python'))
            if ok:
                return 0
            log.warning('next-day %s: the C++ twin failed (%s): the Python %s (FALLBACK)', a.command, error, a.command)
        set_inputs(a.record, a.inputs)
    if a.command == 'scan':
        phase = a.phase or default_phase(now, early_closes(root))
        picks = scan(root, now, phase, not a.no_options)
        for r in picks:
            print(f"{r['rank']:2} {r['sym']:6} {r['rule'] or '-':4} {r['score']:5.1f} close {r['close']:.2f} "
                  f"flush {r['entry_flush']:.2f} stop {r['stop']:.2f} t1 {r['target_1']:.2f}  {','.join(r['signals'])}")
        return 0
    if a.command == 'review':
        summ = review(root, datetime.date.fromisoformat(a.day) if a.day else now.date())
        print(json.dumps({k: summ[k] for k in ('reviewed', 'days')}), json.dumps(summ['by_rule'], indent=1))
        return 0
    start = datetime.date.fromisoformat(a.start or (now.date() - datetime.timedelta(days=365)).isoformat())
    end = datetime.date.fromisoformat(a.end or now.date().isoformat())
    rep = replay(root, start, end, a.options, a.symbols.split(',') if a.symbols else None, write_odds=a.write_odds)
    print(f"{'signal':22} {'n':>5} {'days':>4} {'up':>5} {'run5':>5} {'FP':>5} {'gap':>6} {'o2h':>6} {'c2c':>6} {'maxrun':>6}")
    for k, v in rep.items():
        print(f"{k:22} {v['n']:5} {v['days']:4} {v['up']:5.0%} {v['run5']:5.0%} {v['fp']:5.0%} {v['avg_gap']:+6.1%} "
              f"{v['avg_o2h']:6.1%} {v['avg_c2c']:+6.1%} {v['avg_maxrun']:6.1%}")
    return 0
