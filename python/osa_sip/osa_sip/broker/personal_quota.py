# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The per-session trade quota of the personal core (personal_quota; design rule 11/03). VIRTUAL money only: the setting is read
from the personal core's own trade_settings_paper.json, and it acts only when the trader runs as that core
(OSA_CORE=personal, QUOTA_CORE) in virtual or dry_run mode. Code default off; live and paper never run it
(live_settings / live_rules turn it off, and active() refuses any other mode or core).

  pre-market   04:00-09:29   up to personal_quota_pre_max (10) entries, NEWS-BASED ONLY: an entry needs a qualifying
                             fresh news catalyst for the ticker (news_gate.NewsGate.qualifying: a fresh explode /
                             up_lot item within news_gate_hours and no fresh down_lot / dumped one). No forcing;
                             fewer is fine. Every normal gate (step 1 hard toxicity flags included) still applies.
  regular      09:30-15:55   personal_quota_regular_target (25) entries, forced. The pacing schedule
                             (personal_quota_schedule, {"HH:MM": cumulative minimum}; default linear, 10:00 -> 2,
                             10:30 -> 4 ... 15:30 -> 25): when the session's entries are under the minimum due now,
                             the trader takes the best-ranked current candidate (the session list by Day_Trade_Score,
                             then the Alpaca SIP gainers by rank; not traded today) even when it fails the gates.
                             Organic entries count toward the target; entries stop at the target.
  after hours  16:00-19:55   news-only entries (the same qualifying news as the pre-market), no quota, no forcing.

A forced entry bypasses the strategy gates: the pre-buy check (step 1 toxicity, step 2 grid / score, step 3 path
rules), the list score / tech gates, the plan rules, AGBRF and the earlier refusals. explain() still runs them and the
entry line records the ones it would have failed ('failed_gates'). Only technical impossibilities skip a candidate:
a halt (halted now, a resumption still ahead, under HALT_RESUME_MIN / halt_guard_resume_min since it resumed, or
halt_guard's refusal when on), no quote, a stale quote (the price is refreshed from the freshest bars just before
the buy: over QUOTE_MAX_AGE_SEC since the last bar closed skips it), no bars (the virtual broker can't fill it), the cash, the broker's order size limit (the
liquidity refusal) and an order the broker refuses. One open position at a time (personal_quota_max_open, default 1;
the personal core sets 3): no forced
entry while that many positions are held or working. Normal sizing, the normal exits and the session-end flatten.
personal_quota_forced_time_stop_min (0 = off): a forced position held that long with no progress (its high since the
fill never reached the average cost + 1R, R = the forced row's Buy_Start - Stop_Exit) is sold at a marketable limit
(the normal stop-out path, plan_exit reason 'quota_time_stop') so the slot can take the next forced entry.
The kill switch and the owner's pause / block still stop it.

Every entry line of the core carries 'quota': {session, forced, basis (news / forced / organic), failed_gates,
news}. scorecard() is the journal's split of the core's round trips by session and forced vs organic: n, win rate,
P&L, expectancy.
NOTICE: rules based automation from public market data, not financial advice.
"""
from __future__ import annotations

import datetime
import os
import re

QUOTA_CORE = 'personal'                    # the default core the quota acts in
MODES = ('virtual', 'dry_run')          # never paper or live
SESSIONS = ('pre', 'regular', 'post')
FORCED_TYPE = 'quota_forced'            # the entry_type of a forced entry
QUOTE_MAX_AGE_SEC = 90                  # a forced buy's price: its last bar closed no longer ago than this
HALT_RESUME_MIN = 5.0                   # no forced buy this soon after a halt resumed (halt_guard_resume_min 0)
_HHMM = re.compile(r'^([01]\d|2[0-3]):[0-5]\d$')


def linear_schedule(target: int = 25, start: str = '10:00', end: str = '15:30', step_min: int = 30) -> dict:
    """{"HH:MM": cumulative minimum}: every step_min from start to end, linear, the last one the target
    (25: 10:00 -> 2, 10:30 -> 4, 11:00 -> 6 ... 15:00 -> 22, 15:30 -> 25)."""
    s = datetime.datetime.strptime(start, '%H:%M')
    e = datetime.datetime.strptime(end, '%H:%M')
    points = []
    while s <= e:
        points.append(s.strftime('%H:%M'))
        s += datetime.timedelta(minutes=step_min)
    n = len(points)
    return {p: (int(target) if i == n - 1 else int(target * (i + 1) // n)) for i, p in enumerate(points)}


def schedule_check(value) -> str:
    """'' or why a personal_quota_schedule is not usable: {"HH:MM": whole number >= 0}, inside 09:30-16:00, the
    minimums never falling as the day goes on."""
    if not isinstance(value, dict):
        return 'must be an object {"HH:MM": cumulative entries}'
    last = -1
    for k in sorted(value):
        v = value[k]
        if not _HHMM.match(str(k)) or not '09:30' <= k < '16:00':
            return f"{k!r} is not a time HH:MM in the regular session (09:30-16:00)"
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            return f"{k}: {v!r} is not a whole number of entries"
        if v < last:
            return f"{k}: {v} is under the {last} due earlier (the minimums are cumulative)"
        last = v
    return ''


def quota_core(env=None) -> str:
    """The core the quota acts in, the same for every caller (cron, a shell, the cockpit, the journal): OSA_QUOTA_CORE
    when set, else the first word of the MAIN data root's flags/quota_core ($OSA_CORE_MAIN_DATA, else $OSA_DATA, else
    ~/osa_data: a dev core's trader has OSA_DATA on cores/<name>/ after registry.activate(), and must still read the
    main root's flag; a site whose personal core has another name writes it there), else QUOTA_CORE (as osa_prod
    personal_quota.h quota_core)."""
    env = os.environ if env is None else env
    v = str(env.get('OSA_QUOTA_CORE') or '').strip()
    if v:
        return v
    root = env.get('OSA_CORE_MAIN_DATA') or env.get('OSA_DATA') or os.path.join(env.get('HOME') or os.path.expanduser('~'), 'osa_data')
    try:
        with open(os.path.join(root, 'flags', 'quota_core'), encoding='utf-8') as handle:
            for line in handle:
                words = line.split('#', 1)[0].split()
                if words:
                    return words[0]
    except OSError:
        pass
    return QUOTA_CORE


def active(settings, mode: str, env=None) -> bool:
    """The quota acts: personal_quota on, the trader running as the personal core, virtual or dry_run."""
    env = os.environ if env is None else env
    return bool(getattr(settings, 'personal_quota', False)) and mode in MODES and \
        str(env.get('OSA_CORE') or '').strip() == quota_core(env)


def required(settings, now: datetime.datetime) -> int:
    """The cumulative regular-session minimum due at `now` (the last schedule point at or before it), never over the
    target."""
    target = int(getattr(settings, 'personal_quota_regular_target', 25) or 0)
    sched = getattr(settings, 'personal_quota_schedule', None) or linear_schedule(target)
    t = now.strftime('%H:%M')
    due = [int(v) for k, v in sched.items() if k <= t]
    return min(target, max(due)) if due else 0


def cap(settings, session: str | None):
    """The session's entry cap: pre personal_quota_pre_max, regular the target, post None (no quota)."""
    if session == 'pre':
        return int(getattr(settings, 'personal_quota_pre_max', 10) or 0)
    if session == 'regular':
        return int(getattr(settings, 'personal_quota_regular_target', 25) or 0)
    return None


def _session_of(time_text: str) -> str | None:
    from .risk import session_of
    try:
        return session_of(datetime.datetime.fromisoformat(str(time_text)))
    except (TypeError, ValueError):
        return None


def session_entries(records: list, state, session: str) -> list:
    """The session's entries today, each {ticker, time, forced, basis}: an entry_levels line (its quota tag's session,
    else its time's) with a buy that filled or still works - a buy cancelled unfilled gives the entry back."""
    lines = [r for r in records if r.get('event') == 'entry_levels']
    out = []
    for i, r in enumerate(lines):
        q = r.get('quota') or {}
        if (q.get('session') or _session_of(r.get('time'))) != session:
            continue
        t, start = r.get('ticker'), str(r.get('time') or '')
        nxt = next((str(x.get('time') or '') for x in lines[i + 1:] if x.get('ticker') == t), None)
        ok = False
        for o in state.orders.values():
            if o.get('ticker') != t or o.get('purpose') != 'entry':
                continue
            at = str(o.get('placed_at') or '')
            if at < start or (nxt is not None and at >= nxt and nxt != start):
                continue
            if float(o.get('filled_qty') or 0) > 0 or o.get('status') in ('PLACED', 'SUBMITTED', 'PENDING',
                                                                         'PARTIAL_FILLED'):
                ok = True
                break
        if ok:
            out.append({'ticker': t, 'time': start, 'forced': bool(q.get('forced')),
                        'basis': q.get('basis') or 'organic'})
    return out


def tag(session: str | None, forced: bool, basis: str, failed=(), news: dict | None = None) -> dict:
    """The entry line's 'quota' field."""
    out = {'session': session, 'forced': bool(forced), 'basis': basis, 'failed_gates': list(failed or [])}
    if news:
        out['news'] = news
    return out


def news_info(item: dict | None) -> dict | None:
    if not item:
        return None
    return {'rating': item.get('gate_rating') or item.get('rating'), 'time': item.get('time'),
            'title': str(item.get('title') or '')[:160]}


def ranked(plan: list, gainers: list) -> list:
    """The forced candidates, best first: the session list's rows by Day_Trade_Score (then its rank), then the
    Alpaca SIP gainers not on the list in their scan order (biggest change first)."""
    def score(r):
        try:
            return float(r.get('Day_Trade_Score'))
        except (TypeError, ValueError):
            return float('-inf')
    rows = sorted([r for r in plan if r.get('Ticker')], key=lambda r: -score(r))
    seen = {str(r['Ticker']).upper() for r in rows}
    g = []
    for i, x in enumerate(gainers or []):
        t = str(x.get('Ticker') or '').upper()
        if t and t not in seen:
            seen.add(t)
            g.append({'Ticker': t, 'Close': x.get('Price'), 'Reference_Price': x.get('Price'),
                      'Intraday_Last': x.get('Price'), 'Gainer_Change': x.get('Change'), 'Gainer_Rank': i + 1,
                      'Source': 'Alpaca SIP gainers', 'Direction': 'Bullish'})
    return rows + g


def forced_row(row: dict, last: float, settings) -> dict:
    """The plan row of a forced buy: a marketable limit personal_quota_entry_pad_pct over the last price; the list's
    stop and targets when they still bracket it, else a stop min_stop_pct (3 % without one) under the buy and the
    targets at 2R / 3R."""
    from .strategy import num, px
    buy = px(float(last) * (1 + float(getattr(settings, 'personal_quota_entry_pad_pct', 0.3) or 0) / 100))
    stop, t1, t2 = (num(row.get(k)) for k in ('Stop_Exit', 'Sell_Target_1', 'Sell_Target_2'))
    if not (stop and t1 and stop < buy < t1):
        pct = float(getattr(settings, 'min_stop_pct', 0) or 0) or 3.0
        stop = px(buy * (1 - pct / 100))
        t1, t2 = px(buy + 2 * (buy - stop)), px(buy + 3 * (buy - stop))
    if not t2 or t2 < t1:
        t2 = t1
    return {**row, 'Buy_Start': buy, 'Add_Price': buy, 'Stop_Exit': stop, 'Sell_Target_1': t1, 'Sell_Target_2': t2,
            'Reward_Risk': round((t1 - buy) / (buy - stop), 2) if buy > stop else None,
            'Entry_Style': 'Full size', 'Intraday_Last': float(last)}


TIME_STOP = 'quota_time_stop'           # the plan_exit reason of the forced time stop


def time_stop_reason(settings, held_min, avg_cost, buy, stop, high) -> str:
    """personal_quota_forced_time_stop_min (0 = off): '' or why a forced position is sold to free its slot. No progress =
    the high since the fill (high: the held bars' high and the last price) never reached avg_cost + 1R, R = the
    entry's Buy_Start - Stop_Exit (the forced row's planned risk; 3 % of the buy without a usable stop). Held under the
    limit, or no fill time: ''."""
    limit = int(getattr(settings, 'personal_quota_forced_time_stop_min', 0) or 0)
    if limit <= 0 or held_min is None or held_min < limit or not avg_cost:
        return ''
    r = (buy - stop) if buy and stop is not None and buy > stop else 0.03 * float(buy or avg_cost)
    goal = float(avg_cost) + r
    if high is not None and high >= goal - 1e-9:
        return ''                       # it traded at +1R: progress, the normal exits manage it
    return (f"{TIME_STOP}: held {held_min:.0f} min, high {high if high is not None else float('nan'):.4g} never "
            f"reached +1R {goal:.4g} (personal_quota_forced_time_stop_min {limit})")


# ---- the scorecard (journal.py) ----

def _stats(trips: list) -> dict:
    closed = [t for t in trips if t.get('result') in ('Win', 'Loss')]
    n = len(closed)
    wins = sum(1 for t in closed if t.get('result') == 'Win')
    net = round(sum(float(t.get('net') or 0) for t in closed), 2)
    return {'n': n, 'open': len(trips) - n, 'wins': wins, 'win_pct': round(100.0 * wins / n, 1) if n else None,
            'pnl': net, 'expectancy': round(net / n, 2) if n else None}


def scorecard(trips: list) -> dict:
    """The personal core's round trips [{session, forced, result, net}] split by session and forced vs organic:
    {session: {'forced': stats, 'organic': stats, 'all': stats}, 'all': {...}}; stats = n (closed), open, wins,
    win_pct, pnl, expectancy."""
    out = {}
    for s in SESSIONS + ('all',):
        mine = [t for t in trips if s == 'all' or t.get('session') == s]
        out[s] = {'forced': _stats([t for t in mine if t.get('forced')]),
                  'organic': _stats([t for t in mine if not t.get('forced')]), 'all': _stats(mine)}
    return out


def scorecard_text(card: dict) -> str:
    def one(x):
        return (f"n {x['n']}, win {'-' if x['win_pct'] is None else x['win_pct']}%, P&L ${x['pnl']:,.2f}, "
                f"exp {'-' if x['expectancy'] is None else '$' + format(x['expectancy'], ',.2f')}")
    return '; '.join(f"{s} forced: {one(card[s]['forced'])} | organic: {one(card[s]['organic'])}"
                     for s in SESSIONS if card[s]['all']['n'] or card[s]['all']['open'])
