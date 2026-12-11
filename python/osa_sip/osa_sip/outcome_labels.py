# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Outcome labels of the session gainers and losers (design rule 11/02: the bounce and runner studies read history
directly). Each evening (cron 20:12, automate/osa_outcome_labels.sh) every (date, session, ticker, side) record of
the Alpaca SIP scan gets what its NEXT session did: pre -> the regular session, regular -> after hours, after hours
-> the next trading day's pre-market.

Inputs, per day and session (the scan keeps a copy of each session's last list):
    screeners/sip/gainers/history/<day>/alpaca_gainers_<session>.json
    screeners/sip/losers/history/<day>/alpaca_losers_<session>.json
falling back to the latest snapshot (screeners/sip/gainers/alpaca_gainers.json, screeners/sip/losers/
alpaca_losers_<session>.json) when its 'local' / 'at' date is the day and its 'phase' / 'session' the session.
Rows: Ticker, Price (the record's price), and whatever else they carry (Change, Rank, Toxicity, ...).

Output: screeners/sip/labels/<day>.jsonl, one line per (date, session, ticker, side) with
    next_session, next_day, ref_price, session_close, next_close, max_up_pct, max_down_pct, close_to_close_pct,
    up3_before_dn5 (True: +3 % touched first; False: -5 % first; None: neither), first_touch_min
Idempotent: a record already labelled is never rewritten; one whose next session has not finished is left for the
next run. Prices: Alpaca SIP 1 minute bars (osa_news.bars), one batched request a (day, session window).
"""
from __future__ import annotations

import argparse
import datetime
import json
import logging
import os
import sys
from pathlib import Path

log = logging.getLogger('osa_sip.outcome_labels')

ET = 'America/New_York'
SESSIONS = {'pre': ((4, 0), (9, 30)), 'regular': ((9, 30), (16, 0)), 'post': ((16, 0), (20, 0))}
NEXT = {'pre': 'regular', 'regular': 'post', 'post': 'pre'}
SIDES = {'gainers': ('gainers', 'alpaca_gainers'), 'losers': ('losers', 'alpaca_losers')}
UP, DOWN = 3.0, 5.0


def next_trading_day(day: datetime.date) -> datetime.date:
    d = day + datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d += datetime.timedelta(days=1)
    return d


def next_session(day: datetime.date, session: str) -> tuple[datetime.date, str]:
    """(day, session) of the session after this one."""
    nxt = NEXT[session]
    return (next_trading_day(day) if session == 'post' else day), nxt


def window(day: datetime.date, session: str) -> tuple[datetime.datetime, datetime.datetime]:
    """The session's start and end as naive US Eastern datetimes."""
    (h0, m0), (h1, m1) = SESSIONS[session]
    return (datetime.datetime.combine(day, datetime.time(h0, m0)), datetime.datetime.combine(day, datetime.time(h1, m1)))


def _et(stamp: str) -> datetime.datetime:
    import pandas as pd
    return pd.Timestamp(stamp).tz_convert(ET).tz_localize(None).to_pydatetime()


def records(data: Path, day: datetime.date, session: str, side: str) -> list[dict]:
    """The (side, session) list of the day: its history copy, else the latest snapshot when it is that list."""
    folder, stem = SIDES[side]
    base = Path(data) / 'screeners' / 'sip' / folder
    paths = [base / 'history' / str(day) / f'{stem}_{session}.json']
    paths += [base / f'{stem}_{session}.json', base / f'{stem}.json']
    for p in paths:
        try:
            doc = json.loads(p.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if 'history' not in p.parts:
            when = str(doc.get('local') or doc.get('at') or '')[:10]
            phase = str(doc.get('phase') or doc.get('session') or '')
            if when != str(day) or phase != session:
                continue
        return [r for r in doc.get('rows') or [] if r.get('Ticker')]
    return []


def label(ref: float, session_close, bars: list[dict]) -> dict:
    """The next session's moves from ref (the record's price) on its 1 minute bars (t, h, l, c)."""
    if not bars or not ref:
        return {}
    hi = max(float(b['h']) for b in bars)
    lo = min(float(b['l']) for b in bars)
    close = float(bars[-1]['c'])
    first, first_min, start = None, None, _et(bars[0]['t'])
    for b in bars:
        up = float(b['h']) >= ref * (1 + UP / 100)
        dn = float(b['l']) <= ref * (1 - DOWN / 100)
        if up or dn:
            first = True if up and not dn else (False if dn and not up else None)   # both in one bar: unknown
            first_min = round((_et(b['t']) - start).total_seconds() / 60, 1)
            break
    base = session_close or ref
    return {'next_close': round(close, 4), 'max_up_pct': round((hi / ref - 1) * 100, 2),
            'max_down_pct': round((lo / ref - 1) * 100, 2),
            'close_to_close_pct': round((close / base - 1) * 100, 2) if base else None,
            'up3_before_dn5': first, 'first_touch_min': first_min}


def _bars_fn():
    from osa_news import bars as B

    def fetch(symbols, start, end):
        import pandas as pd
        s = pd.Timestamp(start).tz_localize(ET).tz_convert('UTC').to_pydatetime()
        e = pd.Timestamp(end).tz_localize(ET).tz_convert('UTC').to_pydatetime()
        out = {}
        syms = sorted(set(symbols))
        for i in range(0, len(syms), 200):
            out.update(B.alpaca_bars_many(syms[i:i + 200], s, e, feed='sip', timeout=30))
        return out
    return fetch


def _in(bars: list[dict], start: datetime.datetime, end: datetime.datetime) -> list[dict]:
    return [b for b in bars if start <= _et(b['t']) < end]


def run_day(data: Path, day: datetime.date, now: datetime.datetime, fetch=None) -> dict:
    """Label the day's records whose next session has finished; returns counts."""
    out_path = Path(data) / 'screeners' / 'sip' / 'labels' / f'{day}.jsonl'
    done = set()
    try:
        for line in out_path.read_text(encoding='utf-8').splitlines():
            r = json.loads(line)
            done.add((r['session'], r['side'], r['ticker']))
    except (OSError, ValueError):
        pass
    todo = {}                                       # (session, side) -> rows
    for session in SESSIONS:
        for side in SIDES:
            rows = [r for r in records(data, day, session, side)
                    if (session, side, str(r['Ticker']).upper()) not in done]
            if rows:
                todo[(session, side)] = rows
    counts = {'labelled': 0, 'waiting': 0, 'done_before': len(done)}
    if not todo:
        return counts
    fetch = fetch or _bars_fn()
    new = []
    for session in SESSIONS:
        group = {side: todo.get((session, side), []) for side in SIDES}
        syms = {str(r['Ticker']).upper() for rows in group.values() for r in rows}
        if not syms:
            continue
        nday, nsess = next_session(day, session)
        s0, s1 = window(day, session)
        n0, n1 = window(nday, nsess)
        if now < n1:                                # the next session has not finished: next run
            counts['waiting'] += sum(len(v) for v in group.values())
            continue
        bars = fetch(sorted(syms), s0, n1)
        for side, rows in group.items():
            for r in rows:
                t = str(r['Ticker']).upper()
                b = bars.get(t) or []
                own, nxt = _in(b, s0, s1), _in(b, n0, n1)
                ref = float(r.get('Price') or 0) or (float(own[-1]['c']) if own else 0)
                sc = float(own[-1]['c']) if own else None
                lab = label(ref, sc, nxt)
                rec = {'date': str(day), 'session': session, 'ticker': t, 'side': side, 'next_day': str(nday),
                       'next_session': nsess, 'ref_price': ref, 'session_close': sc,
                       'change': r.get('Change'), 'rank': r.get('Rank'), 'toxicity': r.get('Toxicity'),
                       'no_bars': not nxt, **lab}
                new.append(rec)
    if new:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, 'a', encoding='utf-8') as fh:
            for rec in new:
                fh.write(json.dumps(rec) + '\n')
    counts['labelled'] = len(new)
    return counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='Outcome labels of the session gainers and losers (next session).')
    ap.add_argument('--day', help='YYYY-MM-DD (default: today and the days before, see --days)')
    ap.add_argument('--days', type=int, default=3, help='days back to (re)label (default 3)')
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)-7s [%(name)s] %(message)s')
    data = Path(os.environ.get('OSA_DATA') or Path.home() / 'osa_data')
    import pandas as pd
    now = pd.Timestamp.now(tz=ET).tz_localize(None).to_pydatetime()
    days = [datetime.date.fromisoformat(a.day)] if a.day else \
        [now.date() - datetime.timedelta(days=i) for i in range(a.days)]
    for d in sorted(days):
        if d.weekday() >= 5:
            continue
        try:
            c = run_day(data, d, now)
        except Exception as error:      # noqa: BLE001 - one day failing never stops the others
            log.warning("outcome labels %s: %s", d, error)
            continue
        log.info("outcome labels %s: %d labelled, %d waiting for their next session, %d before", d, c['labelled'],
                 c['waiting'], c['done_before'])
    return 0


if __name__ == '__main__':
    sys.exit(main())
