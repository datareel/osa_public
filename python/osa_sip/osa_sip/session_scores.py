# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Session scores: how the day trade lists did in each session of a trading day, updated through the day.

Each weekday has three sessions, and each one trades its own list (daytrade.session_list):

  pre       4:00-9:30 AM   the first pre-market list of the day, replayed from the time it was made
  regular   9:30-4:00 PM   the list a trader had at the open (validate.find_list_for_day), from 9:30
  post      4:00-8:00 PM   the first after-hours list of the day, replayed from the time it was made

Every pick is replayed with validate.simulate on that session's own 5 minute bars, to the plan and
with the same fixed share size as the daily validation. A session that is still going is scored on
the bars so far, with any open position marked at the last price ("live"). Once the session has
ended its score is final and frozen: later runs never recompute it. The combined score pools every
trade of the day's three sessions, so a session with more trades counts for more.

The score (0-100) is built like the confidence level, from that session's trades only:
  win rate        up to 55  (60% win rate or better scores full)
  average result  up to 30  (+1.5% per trade or better scores full)
  Target 1 hit    up to 15  (60% of trades reaching Target 1 or better scores full)
A session with no trades taken has no score. The pick and trade counts are shown next to every score,
since pre-market and after-hours lists are often short.

The scores of the last HISTORY_DAYS trading days are kept in validation/sip_session_scores.json, so
one bad session is seen next to the days before it. Not financial advice: an estimate from past bars.
"""

from __future__ import annotations

import datetime
import json
import logging

import pandas as pd

from . import validate
from .config import Paths

log = logging.getLogger('osa_sip.session_scores')

SCORES_JSON = 'sip_session_scores.json'
HISTORY_DAYS = 30          # trading days kept in the JSON
SHOWN_DAYS = 10            # trading days shown in the history table
PHASES = ('night', 'pre', 'regular', 'post')
PHASE_LABEL = {'night': 'Overnight', 'pre': 'Pre-market', 'regular': 'Day', 'post': 'After-hours'}
# Session windows in minutes after midnight, US Eastern. The night before a day (its overnight list, made from
# 20:00 the evening before to 04:00: LIST_WINDOW) is replayed on that day's pre-market bars (04:00-09:30), since
# the overnight session has no SIP bars: did the night's picks run by the open.
WINDOW = {'night': (240, 570), 'pre': (240, 570), 'regular': (570, 960), 'post': (960, 1200)}
LIST_WINDOW = {'night': (-240, 240)}


def window(phase: str, day: datetime.date) -> tuple[int, int]:
    """WINDOW of `day`: the day session ends at the early close (780 on a 13:00 close) and after hours runs from the
    close for 4 hours (PROD session_scores.inc, review 11/20: the 13:00-16:00 bars were counted as the session)."""
    if phase in ('night', 'pre'):
        return WINDOW[phase]
    from . import market_calendar
    close = market_calendar.close_minute(day)
    return (570, close) if phase == 'regular' else (close, close + 240)


def list_window(phase: str, day: datetime.date) -> tuple[int, int]:
    return LIST_WINDOW['night'] if phase == 'night' else window(phase, day)
SETTLE_MIN = 5             # minutes after a session's end before its last bar is taken as complete
WIN = 0.002                # net above this counts as a win (as the confidence model)


def session_score(trades: list[dict]) -> float | None:
    """0-100 from the taken trades of a session (see the module notes), None when none were taken."""
    nets = [t['Net_Pct'] for t in trades if t.get('Entered') and t.get('Net_Pct') is not None]
    if not nets:
        return None
    win_rate = sum(1 for n in nets if n > WIN) / len(nets)
    avg = sum(nets) / len(nets)
    t1 = sum(1 for t in trades if t.get('Entered') and t.get('Net_Pct') is not None
             and (t.get('Targets_Hit') or 0) >= 1) / len(nets)
    score = 55 * min(win_rate / 0.60, 1.0) + 30 * max(0.0, min(avg / 0.015, 1.0)) + 15 * min(t1 / 0.60, 1.0)
    return round(max(0.0, min(100.0, score)), 1)


def summarize(trades: list[dict], picks: int) -> dict:
    """Counts, win rate, average result, net dollars and the score of a set of replayed picks."""
    taken = [t for t in trades if t.get('Entered') and t.get('Net_Pct') is not None]
    wins = [t for t in taken if t['Net_Pct'] > WIN]
    return {'picks': picks, 'taken': len(taken), 'wins': len(wins),
            'win_rate': round(len(wins) / len(taken), 4) if taken else None,
            'avg_result': round(sum(t['Net_Pct'] for t in taken) / len(taken), 4) if taken else None,
            'net_dollars': round(sum(t.get('Net_Dollars') or 0 for t in taken), 2),
            'score': session_score(trades)}


def _local(now: datetime.datetime) -> datetime.datetime:
    """`now` as a naive US Eastern time (naive times are taken to be Eastern already)."""
    if now.tzinfo is None:
        return now
    return pd.Timestamp(now).tz_convert(validate.MARKET_TZ).tz_localize(None).to_pydatetime()


def _at(day: datetime.date, minute: int) -> datetime.datetime:
    return datetime.datetime.combine(day, datetime.time(minute // 60, minute % 60))


def session_state(day: datetime.date, phase: str, now: datetime.datetime) -> str:
    """'waiting' before the session starts, 'live' while it runs, 'ended' once its bars are complete."""
    start, end = window(phase, day)
    if phase == 'night':
        start = LIST_WINDOW['night'][0]
    if now < _at(day, 0) + datetime.timedelta(minutes=start):
        return 'waiting'
    if now < _at(day, end) + datetime.timedelta(minutes=SETTLE_MIN):
        return 'live'
    return 'ended'


def find_session_list(paths: Paths, day: datetime.date, phase: str) -> tuple[datetime.datetime | None, pd.DataFrame | None]:
    """
    (from, picks): the list a session trades and the time its replay starts. Pre-market and after hours:
    the first non-empty list of that session made for `day`, from its run time. The day session: the
    list a trader had at the open (as the daily validation), from 9:30.
    """
    start, end = list_window(phase, day)
    if phase == 'regular':
        picks = validate.find_list_for_day(paths, day)
        return (_at(day, start), picks) if picks is not None and not picks.empty else (None, None)
    pattern = rf'sip_daytrade_top10_{phase}_\d{{8}}_\d{{6}}\.csv'
    for path in validate.archived_lists(paths, day, pattern, days_before=1 if phase == 'night' else 0):
        stamp = validate._run_stamp(path)
        first = _at(day, 0) + datetime.timedelta(minutes=start)
        if stamp is None or not (first <= stamp < _at(day, 0) + datetime.timedelta(minutes=end)):
            continue
        try:
            df = pd.read_csv(path, dtype={'Ticker': str})
        except Exception:
            continue
        if df.empty or 'Ticker' not in df.columns:
            continue
        if 'Session_Day' in df.columns:
            df = df[df['Session_Day'].astype(str).str[:10] == day.isoformat()].reset_index(drop=True)
        if not df.empty:
            return stamp, df
    return None, None


def replay_session(paths: Paths, provider, day: datetime.date, phase: str, now: datetime.datetime,
                   shares: int = 1000, bar_cache: dict | None = None) -> dict:
    """One session's entry: its list, every pick replayed on the session's bars so far, and the totals."""
    state = session_state(day, phase, now)
    entry = {'phase': phase, 'label': PHASE_LABEL[phase], 'status': 'waiting', 'list_time': None,
             'updated': now.strftime('%Y-%m-%d %H:%M'), 'trades': [], 'missing': [],
             **summarize([], 0)}
    if state == 'waiting':
        return entry
    since, picks = find_session_list(paths, day, phase)
    if picks is None:
        entry['status'] = 'no list' if state == 'ended' else 'live'
        if state == 'ended':
            entry['final'] = True
        return entry
    start, end = window(phase, day)
    entry['list_time'] = since.strftime('%H:%M')
    # the replay starts at the first bar that opens at or after the list was made (the night's list: at 04:00)
    first = start if since.date() < day else max(start, since.hour * 60 + since.minute + (1 if since.second else 0))
    trades = []
    bar_cache = {} if bar_cache is None else bar_cache
    for pick in picks.to_dict(orient='records'):
        symbol = str(pick['Ticker'])
        if symbol not in bar_cache:
            try:
                bar_cache[symbol] = provider.history_day(symbol, day, '5m')
            except Exception as error:
                log.warning("%s: no intraday bars for %s: %s", symbol, day, error)
                bar_cache[symbol] = None
        bars = validate.session_bars(bar_cache[symbol], day, first, end)
        if state == 'live':      # only bars that have closed by now
            bars = bars[bars.index.tz_localize(None) + pd.Timedelta(minutes=5) <= pd.Timestamp(now)] \
                if not bars.empty else bars
        if bars.empty:
            if state == 'ended':
                entry['missing'].append(symbol)
            continue
        sim = validate.simulate(pick, bars, shares)
        outcome, why = validate.classify(sim)
        if state == 'live' and sim['Entered'] and not sim['Stopped'] and not str(sim['Exit_Reason']).startswith('hit '):
            why += ' (open, marked at the last price)'
        trades.append({'Rank': pick.get('DT_Rank'), 'Ticker': symbol, 'Outcome': outcome, 'Why': why,
                       'Entered': sim['Entered'], 'Net_Pct': sim['Net_Pct'], 'Net_Dollars': sim['Net_Dollars'],
                       'Targets_Hit': sim['Targets_Hit'], 'Stopped': sim['Stopped']})
    entry.update(summarize(trades, len(picks)))
    entry['trades'] = trades
    entry['status'] = 'final' if state == 'ended' else 'live'
    if state == 'ended':
        entry['final'] = True
    return entry


COMBINED = ('pre', 'regular', 'post')      # the combined score's sessions (the overnight has its own card)


def combined(sessions: dict) -> dict:
    """The day's combined entry: every trade of the pre-market, day and after-hours sessions pooled (the night
    before is scored on its own, so the combined score stays comparable with its history and its final never
    waits for the night)."""
    sessions = {k: v for k, v in sessions.items() if k in COMBINED}
    trades = [t for s in sessions.values() for t in s.get('trades', [])]
    picks = sum(s.get('picks') or 0 for s in sessions.values())
    out = {'phase': 'day', 'label': 'Combined', **summarize(trades, picks)}
    statuses = [s.get('status') for s in sessions.values()]
    out['status'] = ('final' if all(s.get('final') for s in sessions.values())
                     else 'live' if any(st in ('live', 'final') for st in statuses) else 'waiting')
    out['sessions_scored'] = sum(1 for s in sessions.values() if s.get('score') is not None)
    return out


def load(paths: Paths) -> dict:
    path = paths.validation / SCORES_JSON
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(data, dict) and isinstance(data.get('days'), dict):
            return data
    except (OSError, ValueError):
        pass
    return {'days': {}}


def trading_days(now: datetime.datetime, count: int) -> list[datetime.date]:
    """The last `count` weekdays up to and including today (weekends skipped), oldest first."""
    out, day = [], now.date()
    while len(out) < count:
        if day.weekday() < 5:
            out.append(day)
        day -= datetime.timedelta(days=1)
    return sorted(out)


def update(paths: Paths, provider, now: datetime.datetime | None = None, shares: int = 1000,
           days: list[datetime.date] | None = None, catch_up: int = 3) -> dict:
    """
    Scores every session of `days` (default: today and the `catch_up` weekdays before it, so a missed
    run still finalizes yesterday's after hours) that is not final yet; final sessions are kept as they
    are. Returns the whole store, newest day first, pruned to HISTORY_DAYS.
    """
    now = _local(now or datetime.datetime.now())
    store = load(paths)
    days = days or [d for d in trading_days(now, catch_up + 1) if d <= now.date()]
    for day in days:
        key = day.isoformat()
        record = store['days'].get(key) or {'day': key, 'sessions': {}}
        sessions = record.setdefault('sessions', {})
        bar_cache: dict = {}
        for phase in PHASES:
            if (sessions.get(phase) or {}).get('final'):
                continue          # frozen once its session ended
            sessions[phase] = replay_session(paths, provider, day, phase, now, shares, bar_cache)
            s = sessions[phase]
            log.info("%s %-11s %-8s %s picks, %s taken, score %s", key, s['label'], s['status'], s['picks'],
                     s['taken'], s['score'] if s['score'] is not None else 'n/a')
        record['combined'] = combined(sessions)
        record['updated'] = now.strftime('%Y-%m-%d %H:%M')
        # a weekday with no list in any session (a holiday) is not kept
        if all(s.get('status') == 'no list' for s in sessions.values()):
            store['days'].pop(key, None)
            continue
        store['days'][key] = record
    keep = sorted(store['days'], reverse=True)[:HISTORY_DAYS]
    store['days'] = {k: store['days'][k] for k in keep}
    store['updated'] = now.strftime('%Y-%m-%d %H:%M')
    store['shares'] = shares
    return store


def history(store: dict, count: int = SHOWN_DAYS) -> dict:
    """Averages over the last `count` days of final scores per session, and the days they cover."""
    days = sorted(store.get('days', {}), reverse=True)[:count]
    out = {}
    for phase in PHASES + ('day',):
        scores, taken = [], 0
        for d in days:
            rec = store['days'][d]
            s = rec.get('combined') if phase == 'day' else rec.get('sessions', {}).get(phase)
            if s and s.get('status') == 'final' and s.get('score') is not None:
                scores.append(s['score'])
                taken += s.get('taken') or 0
        out[phase] = {'avg_score': round(sum(scores) / len(scores), 1) if scores else None,
                      'days': len(scores), 'taken': taken}
    return out

