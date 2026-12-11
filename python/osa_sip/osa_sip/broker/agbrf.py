# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
AGBRF: the adjustable goal based risk factor. Pure functions, except history() which reads past ledgers.

Trading is sized and stopped by an earnings goal for a period (daily, weekly, monthly or yearly) instead
of being open ended:

- The period's target is the goal less the excess carried over from the last period. Each day gets an
  even share of what is still missing (remaining / trading days left, capped at a multiple of the plain
  daily share so a bad start is never chased on the last day).
- Risk per trade is what today still needs, spread over the entries left today at the strategy's
  expected edge: (day target - today's P/L) / (entries left * (win rate * reward:risk - loss rate)).
  Closer to the goal the risk goes down, further from it the risk goes up, always between a floor and a
  cap of a percent of current capital (and never above max_risk_per_trade).
- Goal met for the period (or today's share, by default): no new entries until the next period (day).
  The excess carries into the next period, up to a cap, so the next target, and its risk, start lower.
- Capital under the base capital lowers the goal in proportion; winning it back restores the goal.
  Under the capital floor nothing new is entered.
- The over trading guard caps new entries per session (pre-market, regular, after hours), since each
  session trades differently. Reaching a session's cap blocks new entries only: working buys keep working.

Trading days are weekdays that are not market holidays (osa_hold.market_days; PROD agbrf.h 11/20: Thanksgiving
week has 4 trading days, not 5).
"""

from __future__ import annotations

import datetime
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .settings import TradeConfigError

PERIODS = ('daily', 'weekly', 'monthly', 'yearly')
PERIOD_NAMES = {'daily': 'day', 'weekly': 'week', 'monthly': 'month', 'yearly': 'year'}
SESSION_NAMES = {'pre': 'pre-market', 'regular': 'regular session', 'post': 'after-hours'}


def session_entry_limit(settings, session: str | None) -> int | None:
    """New entries allowed in a session (None outside the sessions)."""
    return {'pre': settings.goal_trades_pre, 'regular': settings.goal_trades_regular,
            'post': settings.goal_trades_post}.get(session)


class GoalConfigError(TradeConfigError):
    """A goal setting that can't work (unknown period, no edge, ...)."""


# ---- calendar ----

def is_trading_day(d: datetime.date) -> bool:
    """A NYSE trading day (osa_hold.market_days: weekends and the exchange holidays); weekdays without it."""
    try:
        import sys
        from pathlib import Path
        py = Path(__file__).resolve().parents[3]
        if str(py / 'osa_hold') not in sys.path:
            sys.path.insert(0, str(py / 'osa_hold'))
        from osa_hold.market_days import is_trading_day as _is
        return bool(_is(d))
    except Exception:                           # noqa: BLE001 - without the calendar: weekdays
        return d.weekday() < 5


def trading_days(start: datetime.date, end: datetime.date) -> list[datetime.date]:
    """Trading days from start to end, both included (market holidays are not trading days)."""
    days, d = [], start
    while d <= end:
        if is_trading_day(d):
            days.append(d)
        d += datetime.timedelta(days=1)
    return days


def period_bounds(day: datetime.date, period: str) -> tuple[datetime.date, datetime.date]:
    """First and last calendar day of the goal period holding `day`."""
    if period == 'daily':
        return day, day
    if period == 'weekly':
        start = day - datetime.timedelta(days=day.weekday())
        return start, start + datetime.timedelta(days=6)
    if period == 'monthly':
        start = day.replace(day=1)
        nxt = (start + datetime.timedelta(days=32)).replace(day=1)
        return start, nxt - datetime.timedelta(days=1)
    if period == 'yearly':
        return day.replace(month=1, day=1), day.replace(month=12, day=31)
    raise GoalConfigError(f"unknown goal period {period!r} (use {', '.join(PERIODS)})")


def next_trading_day(day: datetime.date) -> datetime.date:
    d = day + datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d += datetime.timedelta(days=1)
    return d


# ---- the rules ----

def edge(settings) -> float:
    """Expected profit per dollar risked: win rate * reward:risk - loss rate."""
    w = settings.goal_win_rate
    return w * settings.goal_reward_risk - (1 - w)


def adjusted_goal(settings, capital: float) -> float:
    """The goal, lowered in proportion while capital is under the base capital (never raised above it)."""
    base = settings.goal_base_capital
    ratio = min(1.0, capital / base) if base > 0 else 1.0
    return settings.goal_amount * max(0.0, ratio)


def carry_out(settings, pnl: float, target: float) -> float:
    """What a closed period carries into the next: its excess over target, capped. Shortfalls don't carry."""
    cap = settings.goal_amount * settings.goal_max_carryover_pct / 100
    return max(0.0, min(pnl - target, cap))


def risk_cap(settings, capital: float) -> float:
    return max(0.0, min(settings.max_risk_per_trade, capital * settings.goal_max_risk_pct / 100))


def risk_for(settings, need: float, entries_left: int, capital: float) -> tuple[float, str]:
    """Risk per trade for what is still needed today, and which bound set it ('' when the formula did)."""
    cap = risk_cap(settings, capital)
    raw = need / (max(1, entries_left) * edge(settings)) if need > 0 else 0.0
    if raw > cap:
        return round(cap, 2), 'capped'
    if raw < settings.goal_min_risk:
        return round(min(settings.goal_min_risk, cap), 2), 'floor'
    return round(raw, 2), ''


# ---- history from the ledgers ----

@dataclass
class Period:
    """One closed goal period."""
    start: str
    goal: float
    carry_in: float
    target: float
    pnl: float
    carry_out: float


@dataclass
class History:
    """Everything before today: day P/L folded into periods, carryover and capital."""
    capital: float                    # base capital + every day's P/L since goal_start, at today's open
    carry_in: float                   # carried into the current period
    period_pnl: float                 # current period, before today
    periods: list = field(default_factory=list)


def fold(day_pnls: dict, today: datetime.date, settings) -> History:
    """Fold past day P/L (date -> dollars, days before today only) into the goal history."""
    start = _start(settings, day_pnls, today)
    capital, carry, period_pnl = settings.goal_base_capital, 0.0, 0.0
    periods: list[Period] = []
    current = period_bounds(today, settings.goal_period)[0]
    open_start, goal = None, adjusted_goal(settings, capital)

    def close(p_start):
        nonlocal carry, period_pnl
        target = max(0.0, goal - carry)
        out = carry_out(settings, period_pnl, target)
        periods.append(Period(str(p_start), round(goal, 2), round(carry, 2), round(target, 2),
                              round(period_pnl, 2), round(out, 2)))
        carry, period_pnl = out, 0.0

    for d in trading_days(start, today - datetime.timedelta(days=1)):
        p_start = period_bounds(d, settings.goal_period)[0]
        if open_start is not None and p_start != open_start:
            close(open_start)
        open_start = p_start
        goal = adjusted_goal(settings, capital)          # set by the capital at the start of each day
        capital += day_pnls.get(d, 0.0)
        period_pnl += day_pnls.get(d, 0.0)
    if open_start is not None and open_start != current:
        close(open_start)
    return History(capital=round(capital, 2), carry_in=round(carry, 2), period_pnl=round(period_pnl, 2),
                   periods=periods)


def _start(settings, day_pnls: dict, today: datetime.date) -> datetime.date:
    if settings.goal_start:
        return datetime.date.fromisoformat(settings.goal_start)
    past = [d for d in day_pnls if d < today]
    return min(past) if past else today


def ledger_day_pnls(mode_dir: Path, before: datetime.date) -> dict:
    """date -> realized P/L of each past day's ledger in a mode directory (YYYY-MM-DD.jsonl)."""
    from .ledger import Ledger
    out = {}
    for path in sorted(Path(mode_dir).glob('*.jsonl')):
        try:
            day = datetime.date.fromisoformat(path.stem)
        except ValueError:
            continue
        if day < before:
            out[day] = Ledger(path).state().day_pnl()
    return out


# ---- today's decision ----

@dataclass
class GoalPlan:
    """What AGBRF allows right now. stop is '' while new entries are allowed."""
    period: str
    period_start: str
    goal_amount: float
    capital: float
    goal: float                        # after the capital adjustment
    carry_in: float
    target: float                      # goal - carry_in: what this period has to make
    period_pnl: float                  # including today
    remaining: float                   # target - period_pnl
    days_left: int                     # trading days left in the period, today included
    day_target: float                  # today's share, fixed at the open
    today_pnl: float
    entries_today: int
    entries_left: int                  # entries the risk is sized over (goal_trades_per_day less today's)
    risk_per_trade: float
    risk_bound: str                    # '' (formula), 'capped' or 'floor'
    stop: str = ''
    stop_kind: str = ''                # capital / goal / day_target / entries ('' while trading is allowed)
    session: str = ''                  # pre / regular / post ('' outside the sessions)
    session_entries: int = 0
    session_limit: int | None = None

    def record(self) -> dict:
        return asdict(self)

    def summary(self) -> str:
        name = PERIOD_NAMES[self.period]
        head = (f"AGBRF {name} goal {self.goal:.2f} (target {self.target:.2f} after {self.carry_in:.2f} carried), "
                f"{name} P/L {self.period_pnl:.2f}, {self.remaining:.2f} to go in {self.days_left} day(s); "
                f"today {self.today_pnl:.2f} of {self.day_target:.2f}")
        if self.stop:
            return f"{head}; no new trades: {self.stop}"
        bound = f" ({self.risk_bound})" if self.risk_bound else ''
        left = ''
        if self.session_limit is not None:
            left = (f", {SESSION_NAMES[self.session]} entries {self.session_entries} of {self.session_limit}")
        return f"{head}; risk {self.risk_per_trade:.2f}/trade{bound}{left}"


def day_target(settings, goal: float, remaining_at_open: float, today: datetime.date) -> tuple[float, int]:
    """Today's share of what the period still needs, and the trading days left (today included)."""
    p_start, p_end = period_bounds(today, settings.goal_period)
    left = len(trading_days(today, p_end)) or 1
    if remaining_at_open <= 0:
        return 0.0, left
    even = goal / max(1, len(trading_days(p_start, p_end)))
    return min(remaining_at_open / left, even * settings.goal_max_day_multiple), left


def plan(settings, today: datetime.date, hist: History, today_pnl: float = 0.0, entries_today: int = 0,
         session: str | None = None, session_entries: int = 0) -> GoalPlan:
    """The goal state and risk per trade for the next entry today. session_entries are the entries placed
    in the current session, which its over trading cap counts."""
    if settings.goal_period not in PERIODS:
        raise GoalConfigError(f"unknown goal period {settings.goal_period!r} (use {', '.join(PERIODS)})")
    if edge(settings) <= 0:
        raise GoalConfigError(f"win rate {settings.goal_win_rate} with reward:risk {settings.goal_reward_risk} "
                              "has no edge: every trade loses on average, so no risk can reach a goal")
    capital = hist.capital
    goal = adjusted_goal(settings, capital)
    target = max(0.0, goal - hist.carry_in)
    remaining_open = target - hist.period_pnl
    share, left = day_target(settings, goal, remaining_open, today)
    remaining = remaining_open - today_pnl
    entries_left = max(0, settings.goal_trades_per_day - entries_today)
    risk, bound = risk_for(settings, share - today_pnl, entries_left, capital + today_pnl)
    name = PERIOD_NAMES[settings.goal_period]
    _, p_end = period_bounds(today, settings.goal_period)
    stop, kind = '', ''
    limit = session_entry_limit(settings, session)
    floor = settings.goal_base_capital * settings.goal_min_capital_pct / 100
    if capital + today_pnl < floor:
        kind = 'capital'
        stop = (f"capital {capital + today_pnl:.2f} is under the floor {floor:.2f} "
                f"({settings.goal_min_capital_pct:.0f}% of {settings.goal_base_capital:.2f})")
    elif remaining <= 0:
        kind = 'goal'
        stop = f"{name} goal met; trading resumes {next_trading_day(p_end)}"
    elif settings.goal_period != 'daily' and settings.goal_stop_on_day_target and today_pnl >= share:
        kind = 'day_target'
        stop = f"today's target {share:.2f} met; trading resumes {next_trading_day(today)}"
    elif limit is not None and session_entries >= limit:
        kind = 'entries'
        stop = f"{limit} {SESSION_NAMES[session]} entries (overtrading guard)"
    return GoalPlan(period=settings.goal_period, period_start=str(period_bounds(today, settings.goal_period)[0]),
                    goal_amount=settings.goal_amount, capital=round(capital + today_pnl, 2), goal=round(goal, 2),
                    carry_in=hist.carry_in, target=round(target, 2), period_pnl=round(hist.period_pnl + today_pnl, 2),
                    remaining=round(remaining, 2), days_left=left, day_target=round(share, 2),
                    today_pnl=round(today_pnl, 2), entries_today=entries_today, entries_left=entries_left,
                    risk_per_trade=0.0 if stop else risk, risk_bound='' if stop else bound, stop=stop,
                    stop_kind=kind, session=session or '', session_entries=session_entries, session_limit=limit)


# ---- projections ----

def projection_days(settings, today: datetime.date) -> list[datetime.date]:
    """The trading days the projection grid has rows for: the rest of the period (yearly: month starts)."""
    p_start, p_end = period_bounds(today, settings.goal_period)
    days = trading_days(p_start, p_end)
    if settings.goal_period == 'yearly':
        firsts = {}
        for d in days:
            firsts.setdefault(d.month, d)
        days = sorted(firsts.values())
    return days


def projection(settings, today: datetime.date, hist: History, steps: int = 7) -> dict:
    """
    Risk per trade at the open of each day of the period, for a range of period P/L so far. Rows are the
    period's days, columns the P/L the period has made before that day (from a loss of the whole target to
    a gain of the whole target). Also what the period is expected to make at these settings.
    """
    goal = adjusted_goal(settings, hist.capital)
    target = max(0.0, goal - hist.carry_in)
    points = [round(target * (-1 + 2 * i / (steps - 1)), 2) for i in range(steps)] if steps > 1 else [0.0]
    rows = []
    for d in projection_days(settings, today):
        cells = []
        for pnl in points:
            capital = hist.capital + pnl
            cell_target = max(0.0, adjusted_goal(settings, capital) - hist.carry_in)
            share, _ = day_target(settings, adjusted_goal(settings, capital), cell_target - pnl, d)
            if cell_target - pnl <= 0:
                cells.append(None)                       # goal met: no trading
            else:
                cells.append(risk_for(settings, share, settings.goal_trades_per_day, capital)[0])
        rows.append({'day': str(d), 'weekday': d.strftime('%a'), 'risk': cells})
    cap = risk_cap(settings, hist.capital)
    p_start, p_end = period_bounds(today, settings.goal_period)
    n_days = len(trading_days(p_start, p_end))
    expected_at_cap = cap * edge(settings) * settings.goal_trades_per_day * n_days
    return {'period': settings.goal_period, 'goal': round(goal, 2), 'carry_in': hist.carry_in,
            'target': round(target, 2), 'capital': hist.capital, 'edge': round(edge(settings), 3),
            'risk_cap': round(cap, 2), 'period_pnl_columns': points, 'rows': rows,
            'expected_at_cap': round(expected_at_cap, 2),
            'reachable': expected_at_cap >= target,
            'losing_trades_to_floor': _losses_to_floor(settings, hist.capital)}


def _losses_to_floor(settings, capital: float) -> int:
    """Full-risk losing trades in a row before capital reaches the floor (risk shrinks with capital)."""
    floor = settings.goal_base_capital * settings.goal_min_capital_pct / 100
    n = 0
    while capital > floor and n < 1000 and risk_cap(settings, capital) > 0:
        capital -= risk_cap(settings, capital)
        n += 1
    return n


def format_projection(p: dict) -> str:
    """The projection grid as text."""
    name = PERIOD_NAMES[p['period']]
    lines = [f"AGBRF {name} goal {p['goal']:.2f}, carried in {p['carry_in']:.2f}, target {p['target']:.2f}; "
             f"capital {p['capital']:.2f}, risk cap {p['risk_cap']:.2f}/trade, edge {p['edge']:.2f} per $ risked",
             f"Risk per trade at the open, by {name} P/L so far:"]
    cols = p['period_pnl_columns']
    lines.append('            ' + ''.join(f"{c:>10.0f}" for c in cols))
    for r in p['rows']:
        cells = ''.join(f"{'stop':>10}" if v is None else f"{v:>10.2f}" for v in r['risk'])
        lines.append(f"{r['weekday']} {r['day']}" + cells)
    verdict = 'reachable' if p['reachable'] else 'NOT reachable at the risk cap'
    lines.append(f"At the cap every trade, the {name} is expected to make {p['expected_at_cap']:.2f}: the target "
                 f"is {verdict}. {p['losing_trades_to_floor']} full-risk losses in a row reach the capital floor.")
    return '\n'.join(lines)

