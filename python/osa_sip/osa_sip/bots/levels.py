# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The nightly level map (bot toolkit, design rule 11/05 "Think like a BOT"): the obvious levels the bots trade around, per
premium name (var/osa_sip_run_cpp/premium_effective.json) and selected 3x ETF (etf_effective.json), for the next
session -> $OSA_DATA/var/osa_sip_run_cpp/level_map.json. Shadow only: the toolkit logs, it never trades.

Per ticker:
  prior day       pdh / pdl / pdc: the last regular session's high, low, close (09:30-16:00 1 minute bars)
  pre-market      pmh / pml: 04:00-09:30 of the map's own day when its bars exist at build time (the 09:20 refresh),
                  else filled in live from the day's bars (shadow.py)
  round numbers   'round': whole steps (round_step: the smallest of ROUND_STEPS >= ROUND_ATR_FACTOR x the daily ATR)
                  within ROUND_SPAN_ATR daily ATRs of the prior close
  options         call_oi / put_oi: the strikes with the largest open interest of the expiries within OPTIONS_DAYS
                  (Yahoo's chain first, it has the open interest; Alpaca's OPRA snapshots carry only the volume, so
                  the Alpaca fallback ranks by volume and says so: 'options': {'source', 'by'}); skipped with --no-options
  atr             atr_d: the 14 day ATR ($); atr5: the mean true range of the regular-session 5 minute bars of the last
                  ATR5_SESSIONS sessions ($)
Over the group (the 'sweeps' table, from the last --lookback sessions' 1 minute bars): per level type the tests (a
1 minute low under a level the previous close was over), the sweeps (a 1 minute close back over the level within
RECLAIM_BARS bars) and their depth (the level minus the lowest low before the reclaim) in dollars, daily ATRs and
5 minute ATRs: median and p75. A type with under MIN_SWEEPS sweeps falls back to the 11/02-11/05 session-low-bounce
study (median $0.19-0.33 / p75 $0.50-0.76 under obvious levels, about 0.13-0.18 daily ATR at the p75): DEFAULT_SWEEP.

Pure builders (bars in, dicts out) + a CLI (`python -m osa_sip.bots.levels build`) that fetches Alpaca SIP bars.
"""

from __future__ import annotations

import datetime
import json
import logging
import math
import os
import statistics
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger('osa_sip.bots.levels')

ET = ZoneInfo('America/New_York')
UTC = datetime.timezone.utc
VAR_DIR = 'var/osa_sip_run_cpp'
FILE_NAME = 'level_map.json'
OPEN, CLOSE, PRE = datetime.time(9, 30), datetime.time(16, 0), datetime.time(4, 0)
LEVEL_TYPES = ('pdh', 'pdl', 'pdc', 'pmh', 'pml', 'round', 'call_oi', 'put_oi')
ROUND_STEPS = (0.5, 1.0, 5.0, 10.0, 25.0, 50.0, 100.0)
ROUND_ATR_FACTOR = 0.2
ROUND_SPAN_ATR = 2.0
ATR5_SESSIONS = 2
RECLAIM_BARS = 10
MIN_SWEEPS = 8
OPTIONS_DAYS = 8
# the 11/02-11/05 study (premium names, 1 minute bars): median and p75 sweep depth under obvious levels
DEFAULT_SWEEP = {'n': 0, 'median_usd': 0.25, 'p75_usd': 0.62, 'median_atr': 0.055, 'p75_atr': 0.15,
                 'source': 'study 11/02-11/05 (default)'}


def map_path(data_root) -> Path:
    return Path(data_root) / VAR_DIR / FILE_NAME


# ------------------------------------------------------------------ bars
def et_rows(bars) -> list[dict]:
    """Alpaca bar dicts (t ISO UTC, o h l c v vw) -> [{'ts' naive ET datetime, o, h, l, c, v, vw}] sorted, unique."""
    out = {}
    for b in bars or []:
        try:
            t = datetime.datetime.fromisoformat(str(b['t']).replace('Z', '+00:00'))
            if t.tzinfo is None:
                t = t.replace(tzinfo=UTC)
            ts = t.astimezone(ET).replace(tzinfo=None)
            out[ts] = {'ts': ts, 'o': float(b['o']), 'h': float(b['h']), 'l': float(b['l']), 'c': float(b['c']),
                       'v': float(b.get('v') or 0), 'vw': float(b.get('vw') or 0) or None}
        except (KeyError, TypeError, ValueError):
            continue
    return [out[k] for k in sorted(out)]


def rth(rows) -> list[dict]:
    return [r for r in rows if OPEN <= r['ts'].time() < CLOSE]


def pre(rows) -> list[dict]:
    return [r for r in rows if PRE <= r['ts'].time() < OPEN]


def by_day(rows) -> dict:
    out = {}
    for r in rows:
        out.setdefault(r['ts'].date(), []).append(r)
    return out


def five(rows) -> list[dict]:
    """1 minute rows -> 5 minute rows (o h l c v) on the :00/:05 grid."""
    out = {}
    for r in rows:
        k = r['ts'].replace(minute=r['ts'].minute - r['ts'].minute % 5, second=0, microsecond=0)
        b = out.get(k)
        if b is None:
            out[k] = {'ts': k, 'o': r['o'], 'h': r['h'], 'l': r['l'], 'c': r['c'], 'v': r['v']}
        else:
            b['h'], b['l'], b['c'], b['v'] = max(b['h'], r['h']), min(b['l'], r['l']), r['c'], b['v'] + r['v']
    return [out[k] for k in sorted(out)]


def atr5(sessions: list[list[dict]]) -> float | None:
    """Mean true range ($) of the regular-session 5 minute bars of these sessions (lists of 1 minute rows)."""
    trs = []
    for s in sessions:
        prev = None
        for b in five(rth(s)):
            tr = b['h'] - b['l'] if prev is None else max(b['h'], prev) - min(b['l'], prev)
            trs.append(tr)
            prev = b['c']
    return round(sum(trs) / len(trs), 4) if trs else None


def atr_daily(daily: list[dict], n: int = 14) -> float | None:
    """Wilder-free simple n day ATR ($) of daily rows (o h l c) oldest first."""
    if not daily or len(daily) < 2:
        return None
    trs = [max(b['h'], a['c']) - min(b['l'], a['c']) for a, b in zip(daily, daily[1:])]
    trs = trs[-n:]
    return round(sum(trs) / len(trs), 4) if trs else None


# ------------------------------------------------------------------ levels
def round_step(atr_d: float | None, price: float) -> float:
    want = ROUND_ATR_FACTOR * (atr_d if atr_d else price * 0.03)
    for s in ROUND_STEPS:
        if s >= want:
            return s
    return ROUND_STEPS[-1]


def rounds(center: float, step: float, span: float) -> list[float]:
    lo, hi = center - span, center + span
    k = math.ceil(lo / step)
    out = []
    while k * step <= hi:
        if k * step > 0:
            out.append(round(k * step, 2))
        k += 1
    return out


def is_round(price: float, tol: float = 0.05) -> bool:
    """Within tol of a whole or half dollar (the obvious stop places)."""
    frac = (price * 2) % 1.0 / 2           # distance over the half-dollar grid, 0..0.5
    return frac <= tol + 1e-9 or 0.5 - frac <= tol + 1e-9


def option_walls(contracts: list, price: float | None, top: int = 3) -> dict:
    """{'call_oi': [[strike, oi], ...], 'put_oi': [...], 'by': 'oi' | 'volume'} from option contracts
    ({'type' 'C'|'P', 'strike', 'oi', 'volume'}): open interest summed per strike, the largest first; ranked by
    volume when no contract carries an open interest (Alpaca's snapshots)."""
    if not contracts:
        return {}
    by = 'oi' if any((c.get('oi') or 0) > 0 for c in contracts) else 'volume'
    agg = {'C': {}, 'P': {}}
    for c in contracts:
        if c.get('type') in agg and c.get('strike'):
            d = agg[c['type']]
            d[float(c['strike'])] = d.get(float(c['strike']), 0.0) + float(c.get(by) or 0)
    out = {'by': by}
    for typ, key in (('C', 'call_oi'), ('P', 'put_oi')):
        ranked = sorted(((k, v) for k, v in agg[typ].items() if v > 0), key=lambda kv: -kv[1])
        if price:      # walls near the price only (within 25 %): far strikes are not intraday levels
            ranked = [kv for kv in ranked if abs(kv[0] / price - 1) <= 0.25]
        out[key] = [[round(k, 2), int(v)] for k, v in ranked[:top]]
    return out


def ticker_levels(prior: list[dict], today_pre: list[dict], daily: list[dict], recent: list[list[dict]],
                  walls: dict | None = None) -> dict:
    """One ticker's map entry: prior = the last regular session's 1 minute rows (any hours; RTH is taken),
    today_pre = the map day's pre-market rows so far, daily = daily rows oldest first (through the prior day),
    recent = the last sessions' 1 minute rows (for atr5), walls = option_walls()."""
    p = rth(prior)
    if not p:
        return {}
    pdh, pdl, pdc = max(r['h'] for r in p), min(r['l'] for r in p), p[-1]['c']
    a_d = atr_daily(daily)
    a_5 = atr5(recent[-ATR5_SESSIONS:] if recent else [prior])
    step = round_step(a_d, pdc)
    lv = [{'type': 'pdh', 'price': round(pdh, 2)}, {'type': 'pdl', 'price': round(pdl, 2)},
          {'type': 'pdc', 'price': round(pdc, 2)}]
    pm = pre(today_pre or [])
    if pm:
        lv += [{'type': 'pmh', 'price': round(max(r['h'] for r in pm), 2)},
               {'type': 'pml', 'price': round(min(r['l'] for r in pm), 2)}]
    lv += [{'type': 'round', 'price': x} for x in rounds(pdc, step, ROUND_SPAN_ATR * (a_d or pdc * 0.03))]
    for key in ('call_oi', 'put_oi'):
        for strike, _ in ((walls or {}).get(key) or [])[:1]:
            lv.append({'type': key, 'price': float(strike)})
    out = {'prior_day': str(p[-1]['ts'].date()), 'pdh': round(pdh, 2), 'pdl': round(pdl, 2), 'pdc': round(pdc, 2),
           'pmh': round(max(r['h'] for r in pm), 2) if pm else None,
           'pml': round(min(r['l'] for r in pm), 2) if pm else None,
           'atr_d': a_d, 'atr5': a_5, 'round_step': step, 'levels': sorted(lv, key=lambda x: -x['price'])}
    if walls:
        out['options'] = walls
    return out


def day_levels(prior: list[dict], day: list[dict], atr_d: float | None) -> list[dict]:
    """The obvious levels of a past session for the sweep measure: the prior session's H/L/C, the day's own
    pre-market H/L, the round numbers near the prior close."""
    p, pm = rth(prior), pre(day)
    if not p:
        return []
    pdc = p[-1]['c']
    out = [('pdh', max(r['h'] for r in p)), ('pdl', min(r['l'] for r in p)), ('pdc', pdc)]
    if pm:
        out += [('pmh', max(r['h'] for r in pm)), ('pml', min(r['l'] for r in pm))]
    out += [('round', x) for x in rounds(pdc, round_step(atr_d, pdc), ROUND_SPAN_ATR * (atr_d or pdc * 0.03))]
    return [{'type': t, 'price': round(x, 2)} for t, x in out]


def sweeps_of_day(day: list[dict], levels: list[dict], reclaim_bars: int = RECLAIM_BARS) -> list[dict]:
    """The first test of each level in the regular session (a 1 minute low under it with the previous close over
    it): {'type', 'level', 'swept' (closed back over within reclaim_bars), 'depth' ($, the lowest low under the
    level until the reclaim or the window's end), 'at'}."""
    s = rth(day)
    out = []
    for lv in levels:
        L = lv['price']
        for i in range(1, len(s)):
            if s[i - 1]['c'] > L and s[i]['l'] < L:
                low = s[i]['l']
                swept = s[i]['c'] > L
                j = i
                while not swept and j + 1 < len(s) and j + 1 <= i + reclaim_bars:
                    j += 1
                    low = min(low, s[j]['l'])
                    swept = s[j]['c'] > L
                out.append({'type': lv['type'], 'level': L, 'swept': swept, 'depth': round(L - low, 4),
                            'at': s[i]['ts'].strftime('%H:%M')})
                break
    return out


def _q(xs: list, q: float) -> float:
    xs = sorted(xs)
    if len(xs) == 1:
        return xs[0]
    k = (len(xs) - 1) * q
    f = math.floor(k)
    return xs[f] + (xs[min(f + 1, len(xs) - 1)] - xs[f]) * (k - f)


def sweep_table(events: list[dict]) -> dict:
    """{type: {'tests', 'n' (sweeps), 'reclaim_pct', 'median_usd', 'p75_usd', 'median_atr', 'p75_atr',
    'median_atr5', 'p75_atr5', 'source'}} over events carrying 'depth', 'atr_d', 'atr5'; a type with under
    MIN_SWEEPS sweeps takes DEFAULT_SWEEP (its own counts kept). 'all' pools every type."""
    out = {}
    types = sorted({e['type'] for e in events}) + ['all']
    for t in types:
        ev = [e for e in events if t == 'all' or e['type'] == t]
        sw = [e for e in ev if e['swept']]
        row = {'tests': len(ev), 'n': len(sw), 'reclaim_pct': round(100 * len(sw) / len(ev), 1) if ev else None}
        if len(sw) >= MIN_SWEEPS:
            d = [e['depth'] for e in sw]
            da = [e['depth'] / e['atr_d'] for e in sw if e.get('atr_d')]
            d5 = [e['depth'] / e['atr5'] for e in sw if e.get('atr5')]
            row.update(median_usd=round(statistics.median(d), 3), p75_usd=round(_q(d, 0.75), 3),
                       median_atr=round(statistics.median(da), 4) if da else None,
                       p75_atr=round(_q(da, 0.75), 4) if da else None,
                       median_atr5=round(statistics.median(d5), 3) if d5 else None,
                       p75_atr5=round(_q(d5, 0.75), 3) if d5 else None, source='measured')
        else:
            row.update({k: v for k, v in DEFAULT_SWEEP.items() if k != 'n'})
        out[t] = row
    for t in LEVEL_TYPES:
        out.setdefault(t, dict(DEFAULT_SWEEP, tests=0, reclaim_pct=None))
    return out


def measure_sweeps(m1: dict, daily: dict, days: list) -> list[dict]:
    """Sweep events over the group: m1 = {ticker: {date: [rows]}}, daily = {ticker: [daily rows]}, days = the
    sessions to measure (each needs its prior session in m1)."""
    events = []
    for tk, per in m1.items():
        sessions = sorted(d for d in per if rth(per[d]))
        for d in days:
            if d not in per or d not in sessions or sessions.index(d) == 0:
                continue
            prior = per[sessions[sessions.index(d) - 1]]
            a_d = atr_daily([r for r in daily.get(tk, []) if r['date'] < d])
            a_5 = atr5([prior])
            for e in sweeps_of_day(per[d], day_levels(prior, per[d], a_d)):
                e.update(ticker=tk, day=str(d), atr_d=a_d, atr5=a_5)
                events.append(e)
    return events


def build(tickers: list, m1: dict, daily: dict, day: datetime.date, walls: dict | None = None,
          inverse: set | None = None, lookback: int = 5, now: datetime.datetime | None = None) -> dict:
    """The map for session `day` from m1 = {ticker: {date: rows}} (the sessions before `day`, plus `day`'s
    pre-market when it exists), daily = {ticker: [{'date', o h l c}]}, walls = {ticker: option_walls()}."""
    doc = {'version': 1, 'day': str(day), 'generated': (now or datetime.datetime.now(ET)).isoformat(timespec='seconds'),
           'tickers': {}, 'inverse': sorted(inverse or []), 'lookback': lookback}
    measured_days = set()
    for tk in tickers:
        per = m1.get(tk) or {}
        sessions = sorted(d for d in per if d < day and rth(per[d]))
        if not sessions:
            continue
        dl = [r for r in daily.get(tk, []) if r['date'] < day]
        entry = ticker_levels(per[sessions[-1]], per.get(day, []), dl,
                              [per[d] for d in sessions[-ATR5_SESSIONS:]], (walls or {}).get(tk))
        if entry:
            entry['inverse'] = tk in (inverse or set())
            doc['tickers'][tk] = entry
        measured_days.update(sessions[-lookback:])
    events = measure_sweeps({tk: {d: r for d, r in (m1.get(tk) or {}).items() if d < day} for tk in tickers},
                            daily, sorted(measured_days)[-lookback:])
    doc['sweeps'] = sweep_table(events)
    doc['sweep_days'] = [str(d) for d in sorted(measured_days)[-lookback:]]
    return doc


def write_map(doc: dict, data_root) -> Path:
    path = map_path(data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    os.replace(tmp, path)
    return path


def read_map(data_root, day: datetime.date | None = None) -> dict | None:
    """The map file when it is for `day` (any day when None), else None."""
    try:
        doc = json.loads(map_path(data_root).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if day is not None and doc.get('day') != str(day):
        return None
    return doc


# ------------------------------------------------------------------ the group and the fetch
def group(data_root) -> tuple[list, set]:
    """(tickers, inverse ETFs): premium_effective.json's selected + etf_effective.json's selected (the crowded
    group); the premium seed when the premium file is missing."""
    root = Path(data_root) / VAR_DIR
    names, inverse = [], set()
    try:
        names += json.loads((root / 'premium_effective.json').read_text())['selected']
    except (OSError, ValueError, KeyError):
        from ..premium_policy import SEED
        names += list(SEED)
    try:
        doc = json.loads((root / 'etf_effective.json').read_text())
        from ..etf_class import classify
        for tk in doc.get('selected') or []:
            names.append(tk)
            info = (doc.get('etfs') or {}).get(tk) or {}
            if classify(tk, info.get('company') or '', 'Exchange Traded Fund').get('inverse'):
                inverse.add(tk)
    except (OSError, ValueError, KeyError):
        pass
    seen = []
    for n in names:
        if n not in seen:
            seen.append(n)
    return seen, inverse


def _py_paths() -> None:
    py = Path(__file__).resolve().parents[3]
    for p in (str(py), str(py / 'osa_news')):
        if p not in sys.path:
            sys.path.insert(0, p)


def fetch_m1(tickers: list, start: datetime.date, end: datetime.date) -> dict:
    """{ticker: {date: rows}} of 04:00-20:00 1 minute SIP bars, one batched request per day."""
    _py_paths()
    from osa_news import bars as B
    out = {}
    d = start
    while d <= end:
        if d.weekday() < 5:
            st = datetime.datetime.combine(d, PRE, ET)
            got = B.alpaca_bars_many(tickers, st, st + datetime.timedelta(hours=16), feed='sip', timeout=60,
                                     max_pages=400)
            for tk, bars in got.items():
                rows = et_rows(bars)
                if rows:
                    out.setdefault(tk, {})[d] = rows
        d += datetime.timedelta(days=1)
    return out


def fetch_daily(tickers: list, end: datetime.date, days: int = 45) -> dict:
    _py_paths()
    from osa_news import bars as B
    st = datetime.datetime.combine(end - datetime.timedelta(days=days), datetime.time(0), UTC)
    got = B.alpaca_bars_many(tickers, st, datetime.datetime.combine(end, datetime.time(23, 59), UTC), feed='sip',
                             timeout=60, timeframe='1Day', adjustment='split')
    out = {}
    for tk, bars in got.items():
        out[tk] = [{'date': datetime.date.fromisoformat(str(b['t'])[:10]), 'o': float(b['o']), 'h': float(b['h']),
                    'l': float(b['l']), 'c': float(b['c'])} for b in bars]
    return out


def reader_contracts(tk: str, today: datetime.date, O, run=None) -> tuple[list, str]:
    """(contracts, source) as PROD's level map asks them (osa_sip_level_map.cpp): `news_options TK TODAY OPTIONS_DAYS 2`
    of the market reader (get_market_data/alpaca_reader.py: Alpaca OPRA + open interest) first and Yahoo's chains as
    the backup, or Yahoo first with the free data feeds (get_market_data/market_reader.py); 60 s for both."""
    from get_market_data import market_reader as MR

    def yahoo(args, limit):
        rows = O.yahoo_contracts(tk, today, near_days=OPTIONS_DAYS, max_expiries=2)
        if not rows:
            raise MR.ChildError('DataError', 'no contracts from yfinance')
        return {'contracts': [{**c, 'expiry': str(c['expiry'])} for c in rows], 'source': 'yahoo'}

    doc = (run or MR.run)(['news_options', tk, today.isoformat(), str(OPTIONS_DAYS), '2'], 60, yfinance=yahoo)
    contracts = []
    for c in doc.get('contracts') or []:
        try:
            contracts.append({'type': str(c.get('type') or '')[:1].upper(),
                              'expiry': datetime.date.fromisoformat(str(c.get('expiry'))[:10]),
                              'strike': float(c.get('strike')), 'volume': float(c.get('volume') or 0),
                              'oi': float(c.get('oi') or 0)})
        except (TypeError, ValueError):
            continue
    src = str(doc.get('source') or 'yahoo')
    return contracts, 'yahoo' if src in ('yahoo', 'yfinance') else src


def fetch_walls(tickers: list, prices: dict, today: datetime.date) -> dict:
    """{ticker: option_walls()} from Yahoo's chains (open interest), Alpaca's OPRA snapshots (volume) when Yahoo
    fails; a ticker with neither is left out."""
    _py_paths()
    from osa_news import options as O
    out = {}
    for tk in tickers:
        src, contracts = None, []
        try:
            contracts, src = reader_contracts(tk, today, O)
        except Exception as error:      # noqa: BLE001
            log.info("%s: options failed (%s)", tk, error)
        if not contracts:
            try:
                contracts, src = O.alpaca_contracts(tk, today, near_days=OPTIONS_DAYS), 'alpaca'
            except Exception as error:  # noqa: BLE001
                log.info("%s: alpaca options failed (%s)", tk, error)
        w = option_walls(contracts, prices.get(tk))
        if w.get('call_oi') or w.get('put_oi'):
            w['source'] = src
            out[tk] = w
    return out


def next_session(d: datetime.date) -> datetime.date:
    d += datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d += datetime.timedelta(days=1)
    return d


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog='python -m osa_sip.bots.levels',
                                 description='The bot toolkit level map (shadow only): build (nightly / 09:20) or show')
    ap.add_argument('command', choices=['build', 'show'])
    ap.add_argument('--data', type=Path, default=Path(os.environ.get('OSA_DATA') or '~/osa_data').expanduser())
    ap.add_argument('--out', type=Path, help='write under this root instead of --data')
    ap.add_argument('--day', help='the session the map is for (default: today before 09:30 on a weekday, else the next)')
    ap.add_argument('--lookback', type=int, default=5, help='sessions of 1 minute bars for the sweep table')
    ap.add_argument('--no-options', action='store_true')
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if a.command == 'show':
        doc = read_map(a.out or a.data)
        print(json.dumps(doc, indent=1) if doc else 'no level map')
        return 0 if doc else 1
    now = datetime.datetime.now(ET)
    if now.weekday() < 5 and OPEN <= now.time() < CLOSE:
        print('refusing a fetch in market hours (09:30-16:00 ET)', file=sys.stderr)
        return 2
    if a.day:
        day = datetime.date.fromisoformat(a.day)
    elif now.weekday() < 5 and now.time() < OPEN:
        day = now.date()
    else:
        day = next_session(now.date())
    tickers, inverse = group(a.data)
    start = day - datetime.timedelta(days=int(a.lookback * 1.6) + 4)
    m1 = fetch_m1(tickers, start, min(day, now.date()))
    daily = fetch_daily(tickers, day - datetime.timedelta(days=1))
    walls = {}
    if not a.no_options:
        prices = {tk: rth(per[max(per)])[-1]['c'] for tk, per in m1.items() if per and rth(per[max(per)])}
        walls = fetch_walls(tickers, prices, now.date())
    doc = build(tickers, m1, daily, day, walls, inverse, a.lookback, now)
    path = write_map(doc, a.out or a.data)
    print(f"{path}: {len(doc['tickers'])} tickers for {day}, options for {len(walls)}, "
          f"sweeps (all): {doc['sweeps']['all']}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
