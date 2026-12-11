# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The trader page: paper (or dry run) results from the trader's ledgers, for the website (screeners/sip/trader).

  sip_trader.inc.html / sip_trader.html   goal progress, account, P&L curve, every week, day and trade, open now
  sip_trader_trades.csv                   one row per ticker per day (the round trip)
  sip_trader_days.csv                     one row per trading day
  sip_trader.json                         the headline numbers (the site's data status page)

Paper writes these names; another mode adds its name (sip_trader_dry_run.inc.html, ...). The page reads
the ledgers only: no broker call, so it runs while trading is off. Open positions count at their cost.
The public page never names the broker (personal, 2026-10-26): keep the broker's name out of every text here.
"""

from __future__ import annotations

import datetime
import os
import json
from pathlib import Path

import pandas as pd

from ..htmlkit import (CSS_FILE, TABLE_SCRIPT, badge, crumbs, esc, fragment, money, pct, sortable_table,
                       standalone_page)
from ..storage import atomic_write_csv, atomic_write_text
from .ledger import Ledger
from .risk import session_of

TITLE = 'SIP trader'
DESCRIPTION = 'The OSA SIP trader: paper trading results of the SIP day trade top 10'
BACK = ('Stocks in play', '../reports/sip_report.inc.html')
MODE_NAMES = {'paper': 'Paper trading', 'dry_run': 'Dry run', 'virtual': 'Virtual (simulated account)', 'live': 'Live'}
SESSION_NAMES = {'pre': 'Pre-market', 'regular': 'Day', 'post': 'After hours'}
# Trading days in a goal period, to turn the AGBRF goal into a daily and a weekly goal
PERIOD_DAYS = {'daily': 1, 'weekly': 5, 'monthly': 21, 'yearly': 252}

TRADE_TABLE = [
    ('Day', 'Day', 'date'), ('Ticker', 'Ticker', 'ticker'), ('Session', 'Session', 'text'),
    ('Entry', 'Entry', 'text'), ('Exit_Mode', 'Exit plan', 'text'), ('Result', 'Result', 'badge'),
    ('Net', 'Net $', 'money'), ('Net_Pct', 'Net %', 'spct'), ('Shares', 'Shares', 'int'),
    ('Cost', 'Bought $', 'money'), ('Avg_Buy', 'Avg buy', 'dec2'), ('Avg_Sell', 'Avg sell', 'dec2'),
    ('Exits', 'Exits', 'text'),
]
DAY_TABLE = [
    ('Day', 'Day', 'date'), ('Trades', 'Trades', 'int'), ('Wins', 'Wins', 'int'), ('Win_Rate', 'Win rate', 'pct'),
    ('Net', 'Net $', 'money'), ('Goal', 'Goal $', 'money'), ('Goal_Pct', 'Of goal', 'pct'),
    ('Cumulative', 'Cumulative $', 'money'), ('Orders', 'Orders', 'int'), ('Note', 'Note', 'text'),
]
WEEK_TABLE = [
    ('Week', 'Week of', 'date'), ('Days', 'Days', 'int'), ('Trades', 'Trades', 'int'), ('Wins', 'Wins', 'int'),
    ('Net', 'Net $', 'money'), ('Goal', 'Goal $', 'money'), ('Goal_Pct', 'Of goal', 'pct'),
]
OPEN_TABLE = [
    ('Ticker', 'Ticker', 'ticker'), ('What', 'Order', 'text'), ('Shares', 'Shares', 'int'),
    ('Limit', 'Limit', 'dec2'), ('Stop', 'Stop', 'dec2'), ('Status', 'Status', 'text'),
]
HELD_TABLE = [('Ticker', 'Ticker', 'ticker'), ('Shares', 'Shares', 'int'), ('Avg_Buy', 'Avg buy', 'dec2'),
              ('Cost', 'Cost $', 'money'), ('Stop', 'Stop', 'dec2')]


def report_name(mode: str) -> str:
    return 'sip_trader' if mode == 'paper' else f"sip_trader_{mode}"


def goals(settings) -> tuple[float | None, float | None]:
    """(daily goal, weekly goal) from the AGBRF goal_amount / goal_period, or (None, None) when goals are off."""
    if settings is None or not getattr(settings, 'goal_enabled', True):
        return None, None
    days = PERIOD_DAYS.get(settings.goal_period, 5)
    daily = float(settings.goal_amount) / days
    return round(daily, 2), round(daily * 5, 2)


# The Exits labels: what sold each filled sell, from the ledger events (11/09: every trail / toxic exit read "stop")
#   T1, T2, ...      a target leg (x1t, x2t, ...) filled
#   flatten          the day-end / kill switch flatten
#   trail            the exit trail: its 2 5m closes under EMA9 (plan_exit exit_plan exit_trail), or a resting stop
#                    the trail (or the plan's ratchet) raised over the cost
#   explosive_trail  the explosive runner / partial rules: the EMA9 trail (plan_exit exit_plan runner | partial) or
#                    the explosive runner's trailing stop
#   breakeven        a stop at the cost (breakeven_at_r, "Target 1 filled: stop to cost", a ratchet at the cost)
#   toxic            toxic_loss_exit (the session end sell of a toxic loser)
#   time_stop        the runner / low bounce / forced quota time stops
#   plan             another plan exit (China rules, pattern, pressure), session_end the session-only sell,
#                    fallback the sell after a refused exit
#   stop             the first (protective) stop, a watched stop under the cost, anything unknown
STOP_SELL_TRIGGERS = ('plan_exit', 'toxic_loss_exit', 'session_only_exit', 'ext_stop', 'exit_fallback')
TIME_STOP_MODELS = ('runner_hod', 'low_bounce', 'forced')
BREAKEVEN_BAND = 0.005                  # a stop within 0.5 % of the cost is a breakeven stop


def _stop_kind(stop, avg_cost, note: str = '') -> str:
    """breakeven / trail / explosive_trail / stop for a stop that sold, from the stop_level note that set it; the
    plan's ratchet ("plan: stop raised") by its price against the cost; no note: the plan's own stop."""
    note = note or ''
    if note.startswith('explosive runner trail'):
        return 'explosive_trail'
    if note.startswith('exit trail'):
        return 'trail'
    if note.startswith('breakeven') or note.startswith('Target 1 filled: stop to cost'):
        return 'breakeven'
    if not note.startswith('plan: stop raised'):
        return 'stop'                       # the plan's own stop (no stop_level moved it), news stop, pattern, ...
    try:
        stop, avg_cost = float(stop), float(avg_cost)
    except (TypeError, ValueError):
        return 'stop'
    if avg_cost <= 0 or stop < avg_cost * (1 - BREAKEVEN_BAND):
        return 'stop'
    return 'breakeven' if stop <= avg_cost * (1 + BREAKEVEN_BAND) else 'trail'


def _trigger_label(rec: dict, state, records: list, avg_cost) -> str:
    ev = rec.get('event')
    if ev == 'toxic_loss_exit':
        return 'toxic'
    if ev == 'session_only_exit':
        return 'toxic' if str(rec.get('reason') or '').startswith('toxic_loss_exit') else 'session_end'
    if ev == 'exit_fallback':
        return 'fallback'
    if ev == 'ext_stop':                    # the watched stop: its level sold
        return _sold_stop(state, records, rec.get('ticker'), rec.get('stop'), rec.get('time'), avg_cost)
    plan, model = rec.get('exit_plan') or '', rec.get('model') or ''
    if plan == 'exit_trail':
        return 'trail'
    if plan in ('runner', 'partial'):
        return 'explosive_trail'
    if model in TIME_STOP_MODELS or 'time stop' in str(rec.get('reason') or ''):
        return 'time_stop'
    return 'plan'


def _stop_note(records: list, ticker: str, until: str | None, stop) -> tuple:
    """(note, time) of the last stop_level of the ticker at or before `until` that set this stop price
    (('', None) if none)."""
    for r in reversed(records):
        if r.get('event') != 'stop_level' or r.get('ticker') != ticker:
            continue
        if until and (r.get('time') or '') > until:
            continue
        try:
            if stop is not None and abs(float(r.get('stop_price')) - float(stop)) > 0.0051:
                continue
        except (TypeError, ValueError):
            continue
        return str(r.get('note') or ''), r.get('time')
    return '', None


def _avg_cost_at(state, records: list, ticker: str, until: str | None):
    """The average buy price of the ticker's open round just before `until` (from the fills in the ledger; a round
    ends when the shares reach 0), else None."""
    shares = cost = 0.0
    seen = {}
    for r in records:
        if r.get('event') != 'status' or r.get('ticker') != ticker or (until and (r.get('time') or '') >= until):
            continue
        o = state.orders.get(r.get('client_order_id'))
        if o is None:
            continue
        q = float(r.get('filled_qty') or 0)
        new = q - seen.get(o['client_order_id'], 0.0)
        if new <= 0:
            continue
        seen[o['client_order_id']] = q
        if o['side'] == 'BUY':
            shares, cost = shares + new, cost + new * float(r.get('filled_price') or o.get('limit_price') or 0)
        else:
            avg = cost / shares if shares else 0.0
            shares = max(0.0, shares - new)
            cost = avg * shares
    return cost / shares if shares > 0 else None


def _sold_stop(state, records: list, ticker: str, stop, when: str | None, avg) -> str:
    """_stop_kind of a stop that sold at `when`: against the cost of the round when the stop was set (a stop set
    in one round can sell a later buy: 11/02 CLRO's 6.05 breakeven over its 5.32 third buy)."""
    note, set_at = _stop_note(records, ticker, when, stop)
    return _stop_kind(stop, _avg_cost_at(state, records, ticker, set_at or when) or avg, note)


def exit_labels(state, ticker: str, records=None) -> list[str]:
    """The label of each filled sell of a ticker, in the order placed (see the table above). Without the ledger
    records only flatten / T1, T2 / stop can be told apart (the old labels)."""
    records = list(records or [])
    h = state.holdings.get(ticker)
    avg = h.avg_cost if h is not None else None
    filled_at = {}
    for r in records:
        if r.get('event') == 'status' and r.get('status') == 'FILLED':
            filled_at.setdefault(r.get('client_order_id'), r.get('time'))
    out = []
    for o in state.orders.values():
        if o['ticker'] != ticker or o['side'] != 'SELL' or o['status'] != 'FILLED':
            continue
        if o['purpose'] == 'flatten':
            out.append('flatten')
        elif o['leg'].endswith('t'):
            out.append(f"T{o['leg'][1:-1]}")
        elif not records:
            out.append('stop')
        elif o['order_type'] == 'STOP_LOSS':
            when = filled_at.get(o['client_order_id'])
            out.append(_sold_stop(state, records, ticker, o.get('stop_price'), when, avg))
        else:                               # a marketable stop-out sell (leg xs): what asked for it
            placed = o.get('placed_at') or ''
            rec = next((r for r in reversed(records) if r.get('event') in STOP_SELL_TRIGGERS
                        and r.get('ticker') == ticker and (r.get('time') or '') <= placed), None)
            if rec is not None and rec.get('event') == 'session_only_exit':      # written with its toxic_loss_exit
                tox = next((r for r in reversed(records) if r.get('event') == 'toxic_loss_exit'
                            and r.get('ticker') == ticker and r.get('time') == rec.get('time')), None)
                rec = tox or rec
            out.append(_trigger_label(rec, state, records, avg) if rec is not None else 'stop')
    return out


def _exits(state, ticker: str, records=None) -> str:
    """'T1, trail' from the filled sells of a ticker (exit_labels)."""
    return ', '.join(exit_labels(state, ticker, records))


def _entry_session(state, ticker: str) -> str:
    """The session of the ticker's first entry buy that filled."""
    times = [o.get('placed_at') for o in state.orders.values()
             if o['ticker'] == ticker and o['purpose'] == 'entry' and (o.get('filled_qty') or 0) > 0]
    times = sorted(t for t in times if t)
    if not times:
        return ''
    return SESSION_NAMES.get(session_of(datetime.datetime.fromisoformat(times[0])), '')


def day_trades(day: datetime.date, ledger: Ledger, daily_goal: float | None = None) -> tuple[list[dict], dict]:
    """The round trips of one day's ledger and the day's totals."""
    state = ledger.state()
    trades = []
    for ticker, h in state.holdings.items():
        if h.bought <= 0:
            continue
        net = h.realized                      # open shares count at cost: no unrealized P&L without a price
        trades.append({'Day': str(day), 'Ticker': ticker, 'Session': _entry_session(state, ticker),
                       'Entry': state.entry_modes.get(ticker, ''), 'Exit_Mode': state.exit_modes.get(ticker, ''),
                       'Result': 'Open' if h.shares else 'Win' if net > 0 else 'Loss',
                       'Net': round(net, 2), 'Net_Pct': round(net / h.cost, 5) if h.cost else None,
                       'Shares': int(round(h.bought)), 'Cost': round(h.cost, 2), 'Avg_Buy': round(h.avg_cost, 4),
                       'Avg_Sell': round(h.proceeds / h.sold, 4) if h.sold else None, 'Exits': _exits(state, ticker, ledger.records)})
    closed = [t for t in trades if t['Result'] != 'Open']
    wins = sum(1 for t in closed if t['Result'] == 'Win')
    net = round(sum(t['Net'] for t in trades), 2)
    kills = [r.get('reason') for r in ledger.records if r['event'] == 'kill']
    stop = next((r for r in reversed(ledger.records) if r['event'] == 'goal' and r.get('stop')), None)
    note = '; '.join(filter(None, [f"kill switch: {kills[-1]}" if kills else '',
                                   f"AGBRF: {stop['stop']}" if stop else '',
                                   'flattened' if state.flattened else '']))
    total = {'Day': str(day), 'Trades': len(trades), 'Wins': wins,
             'Win_Rate': wins / len(closed) if closed else None, 'Net': net, 'Goal': daily_goal,
             'Goal_Pct': net / daily_goal if daily_goal else None, 'Orders': state.placed, 'Note': note}
    return trades, total


def ledger_days(mode_dir: Path) -> list[tuple[datetime.date, Path]]:
    out = []
    for path in sorted(Path(mode_dir).glob('*.jsonl')):
        try:
            out.append((datetime.date.fromisoformat(path.stem), path))
        except ValueError:
            continue
    return out


def collect(mode_dir: Path, daily_goal: float | None = None) -> tuple[list[dict], list[dict]]:
    """Every trade and every day of the ledgers in mode_dir, oldest first."""
    trades, days, cum = [], [], 0.0
    for day, path in ledger_days(mode_dir):
        t, total = day_trades(day, Ledger(path), daily_goal)
        cum += total['Net']
        total['Cumulative'] = round(cum, 2)
        trades += t
        days.append(total)
    return trades, days


def weeks(days: list[dict], weekly_goal: float | None = None) -> list[dict]:
    """The days summed by week (Monday to Friday), oldest first."""
    out: dict[str, dict] = {}
    for d in days:
        day = datetime.date.fromisoformat(d['Day'])
        key = str(day - datetime.timedelta(days=day.weekday()))
        w = out.setdefault(key, {'Week': key, 'Days': 0, 'Trades': 0, 'Wins': 0, 'Net': 0.0, 'Goal': weekly_goal})
        w['Days'] += 1
        w['Trades'] += d['Trades']
        w['Wins'] += d['Wins']
        w['Net'] = round(w['Net'] + d['Net'], 2)
    for w in out.values():
        w['Goal_Pct'] = w['Net'] / weekly_goal if weekly_goal else None
    return list(out.values())


def today_status(ledger: Ledger, kill_reason: str | None) -> dict:
    """What is open now and the latest AGBRF and cash lines of today's ledger."""
    state = ledger.state()
    records = ledger.records
    last = lambda event: next((r for r in reversed(records) if r['event'] == event), None)   # noqa: E731
    open_rows = [{'Ticker': o['ticker'], 'What': f"{o['leg']} {o['side'].lower()} {o['order_type'].lower()}",
                  'Shares': o['quantity'] - (o.get('filled_qty') or 0), 'Limit': o.get('limit_price'),
                  'Stop': o.get('stop_price'), 'Status': o['status']} for o in state.open_orders()]
    held = [{'Ticker': t, 'Shares': h.shares, 'Avg_Buy': h.avg_cost, 'Cost': round(h.shares * h.avg_cost, 2),
             'Stop': state.stops.get(t)} for t, h in state.held().items()]
    cycle = next((r['time'] for r in reversed(records) if r['event'] in ('cycle_ok', 'flattened')), None)
    return {'open_orders': open_rows, 'held': held, 'day_pnl': round(state.day_pnl(), 2),
            'start_cash': state.start_cash, 'goal': last('goal'), 'cash': last('cash'), 'last_cycle': cycle,
            'kill': kill_reason or 'clear', 'orders_today': state.placed}


def pnl_svg(days: list[dict], daily_goal: float | None) -> str:
    """Cumulative net by day, with the goal's pace (daily goal x trading days) as a dashed line."""
    if not days:
        return ''
    values = [0.0] + [d['Cumulative'] for d in days]
    pace = [daily_goal * i for i in range(len(values))] if daily_goal else []
    labels = ['start'] + [d['Day'][5:] for d in days]
    w, h, left, right, top, bottom = 760, 220, 64, 12, 12, 28
    lo, hi = min(values + pace), max(values + pace)
    pad = max((hi - lo) * 0.1, 10.0)
    lo, hi = lo - pad, hi + pad
    x = lambda i: left + (w - left - right) * i / max(len(values) - 1, 1)   # noqa: E731
    y = lambda v: top + (h - top - bottom) * (hi - v) / (hi - lo)          # noqa: E731
    line = lambda vs: ' '.join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(vs))   # noqa: E731
    step = max(1, len(labels) // 8)
    anchor = lambda i: 'start' if i == 0 else 'end' if i == len(labels) - 1 else 'middle'   # noqa: E731
    ticks = ''.join(f'<text class="osa-eq-label" x="{x(i):.1f}" y="{h - 8}" text-anchor="{anchor(i)}">{esc(lab)}</text>'
                    for i, lab in enumerate(labels) if i % step == 0 or i == len(labels) - 1)
    grid = ''.join(f'<line class="osa-eq-grid" x1="{left}" x2="{w - right}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>'
                   f'<text class="osa-eq-label" x="{left - 6}" y="{y(v) + 4:.1f}" text-anchor="end">{v:,.0f}</text>'
                   for v in (lo + (hi - lo) * k / 3 for k in range(4)))
    zero = f'<line class="osa-eq-zero" x1="{left}" x2="{w - right}" y1="{y(0):.1f}" y2="{y(0):.1f}"/>'
    goal = f'<polyline class="osa-eq-goal" points="{line(pace)}"/>' if pace else ''
    dots = ''.join(f'<circle class="osa-eq-dot" cx="{x(i):.1f}" cy="{y(v):.1f}" r="3"/>' for i, v in enumerate(values))
    return (f'<svg class="osa-eq" viewBox="0 0 {w} {h}" role="img" aria-label="Cumulative net P&amp;L by day '
            f'against the goal pace">{grid}{zero}{goal}<polyline class="osa-eq-pnl" points="{line(values)}"/>'
            f'{dots}{ticks}</svg>')


def _goal_meter(label: str, value: float, goal: float | None) -> str:
    if not goal:
        return f'<dt>{esc(label)}</dt><dd>{money(value)}</dd>'
    share = value / goal
    width = max(0.0, min(100.0, 100 * share))
    cls = 'osa-up' if value >= goal else 'osa-down' if value < 0 else ''
    return (f'<div class="osa-goal"><div class="osa-goal-head"><span>{esc(label)}</span>'
            f'<span class="{cls}">{money(value)} of {money(goal)} ({pct(share, 0)})</span></div>'
            f'<div class="osa-meter-track" role="img" aria-label="{esc(label)}: {share:.0%} of the goal">'
            f'<div class="osa-meter-fill{" osa-goal-met" if value >= goal else ""}" style="width:{width:.0f}%"></div>'
            f'</div></div>')


PUBLIC_TRADE_TABLE = [c for c in TRADE_TABLE if c[0] not in ('Shares', 'Cost', 'Avg_Buy', 'Avg_Sell', 'Exits', 'Entry')]


def _live_tables(status: dict) -> str:
    return f"""<h2 style="margin-top:22px">Holding now</h2>
{sortable_table('osa-trader-held', HELD_TABLE, status.get('held') or [], 'Ticker', descending=False, search=False, empty='Nothing held.')}
<h2 style="margin-top:22px">Open orders</h2>
{sortable_table('osa-trader-open', OPEN_TABLE, status.get('open_orders') or [], 'Ticker', descending=False, search=False, empty='No open orders.')}"""


FILL_TABLE = [('Day', 'Day', 'text'), ('Ticker', 'Ticker', 'ticker'), ('Leg', 'Leg', 'text'),
              ('Session', 'Session', 'text'), ('Placed', 'Placed', 'text'), ('Seen', 'Fill seen', 'text'),
              ('Shares', 'Shares', 'int'), ('Order_Price', 'Order price', 'dec2'), ('Fill_Price', 'Fill', 'dec2'),
              ('Bar_Low', 'Bars low', 'dec2'), ('Bar_High', 'Bars high', 'dec2'),
              ('Minutes_Late', 'Min late', 'dec2'), ('Gap_Dollars', 'Gap $', 'money'), ('Flags', 'Why', 'text')]


def _fill_section(fills: list[dict] | None) -> str:
    """The fill check (fillcheck.py): every broker fill against the 5 minute bars; the suspect ones listed."""
    if not fills:
        return ''
    suspect = [f for f in fills if str(f.get('Suspect')).lower() == 'true']
    gap = sum(float(f.get('Gap_Dollars') or 0) for f in fills)
    stats = (badge(f"{len(fills)} fills checked", '') + badge(f"{len(suspect)} suspect", 'osa-sell' if suspect else 'osa-buy')
             + badge(f"gap {money(gap)}", ''))
    return f"""<h2 style="margin-top:22px">Fill check</h2>
<div class="osa-badges">{stats}</div>
{sortable_table('osa-trader-fills', FILL_TABLE, list(reversed(suspect)), 'Day', search=True, empty='No suspect fills.')}
<p class="osa-note">Each fill the broker reported, held against the 5 minute bars from the order to the cycle that saw
the fill. Suspect: a buy limit filled over its limit or a sell limit under it, a fill outside the bars' range, or a fill
seen more than 15 minutes after the price first went through the order's price (cycles run every 5 minutes, so up to a
cycle of that is ours). Gap: what the fill cost against the order's price or the bars. Checked by the validation and by
<code>osa_sip_trader.py fillcheck</code>; it never changes an order.</p>"""


def render(mode: str, trades: list[dict], days: list[dict], week_rows: list[dict], status: dict,
           daily_goal: float | None, weekly_goal: float | None, generated: str, public: bool = False,
           fills: list[dict] | None = None) -> str:
    """The trader page as an include fragment. public: the open website's copy (vendor data review 2026-11-04):
    the account's own results, without order / fill prices, costs, held positions or open orders."""
    closed = [t for t in trades if t['Result'] != 'Open']
    wins = sum(1 for t in closed if t['Result'] == 'Win')
    net = round(sum(d['Net'] for d in days), 2)
    na = '&ndash;'
    today = days[-1] if days else None
    this_week = week_rows[-1] if week_rows else None
    is_today = today is not None and today['Day'] == generated[:10]
    day_net = today['Net'] if is_today else 0.0
    week_start = datetime.date.fromisoformat(generated[:10])
    week_start = str(week_start - datetime.timedelta(days=week_start.weekday()))
    week_net = this_week['Net'] if this_week and this_week['Week'] == week_start else 0.0
    kill = status.get('kill') or 'clear'
    cls = 'osa-up' if net > 0 else 'osa-down' if net < 0 else ''
    stats = (badge(MODE_NAMES.get(mode, mode), 'osa-hold')
             + badge('Kill switch clear' if kill == 'clear' else f'Kill switch: {kill}',
                     'osa-buy' if kill == 'clear' else 'osa-sell'))
    goal_rec = status.get('goal') or {}
    cash = status.get('cash') or {}
    agbrf = ''
    if goal_rec:
        agbrf = (f"AGBRF today: target {money(goal_rec.get('day_target'))}, risk {money(goal_rec.get('risk_per_trade'))} "
                 f"per trade, {esc(goal_rec.get('entries_left', na))} entries left"
                 + (f"; no new trades: {esc(goal_rec['stop'])}" if goal_rec.get('stop') else ''))
    goal_text = (f"The goal is {money(daily_goal)} a day ({money(weekly_goal)} a week)." if daily_goal else
                 'AGBRF goals are off.')
    cash_rows = ''
    if cash:
        unsettled = cash.get('unsettled') if cash.get('unsettled') is not None else cash.get('sold_today')
        cash_rows = (f"<dt>Settled cash</dt><dd>{money(cash.get('settled'))}</dd>"
                     f"<dt>Unsettled (sales, T+1)</dt><dd>{money(unsettled)}</dd>"
                     f"<dt>Spendable now</dt><dd>{money(cash.get('spendable'))}</dd>")
    body = f"""{crumbs(BACK, (TITLE, None))}
<section class="osa-hero">
<div>
<h1>{esc(TITLE)}: {esc(MODE_NAMES.get(mode, mode).lower())}</h1>
<div class="osa-badges">{stats}</div>
<p class="osa-why">The trader takes the SIP day trade top 10 of each session (pre-market, day, after
hours) with the SIP risk rules: scale-in limit buys at the plan's levels, exits at the targets with a stop,
everything sold by the day's flatten time, and the AGBRF goal sets the risk per trade. {goal_text}
{'Paper trading: orders and fills on a paper account; no real money.' if mode == 'paper' else ''}</p>
</div>
<div class="osa-hero-side">
<span class="osa-dt-total {cls}">Net {money(net)}</span>
<span class="osa-muted">Updated {esc(generated)} ET</span>
</div></section>
<div class="osa-grid" style="margin-top:16px">
<section class="osa-card"><h2>Goal</h2>
{_goal_meter('Today', day_net, daily_goal)}
{_goal_meter('This week', week_net, weekly_goal)}
<p class="osa-small">{agbrf}</p></section>
<section class="osa-card"><h2>Today</h2><dl class="osa-kv">
<dt>Day P&amp;L</dt><dd>{money(status.get('day_pnl'))}</dd>
<dt>Holding</dt><dd>{esc(', '.join(h['Ticker'] for h in status.get('held') or []) or 'nothing')}</dd>
<dt>Open orders</dt><dd>{len(status.get('open_orders') or [])}</dd>
<dt>Orders placed</dt><dd>{esc(status.get('orders_today', 0))}</dd>
{cash_rows}
<dt>Last trader cycle</dt><dd>{esc((status.get('last_cycle') or na).replace('T', ' ')) if status.get('last_cycle') else na}</dd>
</dl></section>
<section class="osa-card"><h2>Since the start</h2><dl class="osa-kv">
<dt>Net</dt><dd>{money(net)}</dd>
<dt>Trades</dt><dd>{len(trades)} ({len(closed)} closed)</dd>
<dt>Win rate</dt><dd>{pct(wins / len(closed), 0) if closed else na}</dd>
<dt>Trading days</dt><dd>{len(days)}</dd>
<dt>Days at the goal</dt><dd>{sum(1 for d in days if daily_goal and d['Net'] >= daily_goal)} of {len(days)}</dd>
<dt>Best day</dt><dd>{money(max(d['Net'] for d in days)) if days else na}</dd>
<dt>Worst day</dt><dd>{money(min(d['Net'] for d in days)) if days else na}</dd>
</dl></section>
</div>
{f'<section class="osa-card osa-wide" style="margin-top:16px"><h2>Net P&amp;L against the goal</h2>{pnl_svg(days, daily_goal)}<p class="osa-small"><span class="osa-eq-key osa-eq-key-pnl"></span> cumulative net <span class="osa-eq-key osa-eq-key-goal"></span> goal pace ({money(daily_goal)} a day)</p></section>' if days else ''}
{'' if public else _live_tables(status)}
<h2 style="margin-top:22px">Week by week</h2>
{sortable_table('osa-trader-weeks', WEEK_TABLE, list(reversed(week_rows)), 'Week', search=False, empty='No trading weeks yet.')}
<h2 style="margin-top:22px">Day by day</h2>
{sortable_table('osa-trader-days', DAY_TABLE, list(reversed(days)), 'Day', search=False, empty='No trading days yet.')}
{'' if public else _fill_section(fills)}
<h2 style="margin-top:22px">Every trade</h2>
{sortable_table('osa-trader-trades', PUBLIC_TRADE_TABLE if public else TRADE_TABLE, list(reversed(trades)), 'Day', search=True, empty='No trades yet.')}
<p class="osa-note">One row per ticker per day: every buy and sell of the ticker that day. Net is realized
(no commissions); shares still held count at their cost until they are sold. The session is
the one of the first entry buy that filled. The page is rebuilt every 15 minutes from the trader's own
ledger. Rules based automation from public market data, not financial advice.</p>
{TABLE_SCRIPT}"""
    return fragment('trader', body)


def write(report_dir: Path, mode: str, mode_dir: Path, today: datetime.date, settings, kill_reason: str | None,
          generated: str, broker: str = '', css_up: int = 1) -> dict:
    """Writes every trader page file. Returns the headline numbers. broker: the broker's name in the page title
    ('' for WeBull, whose page keeps its first title); css_up: folders between the page and screeners/sip."""
    title = f"{TITLE} ({broker})" if broker else TITLE
    daily_goal, weekly_goal = goals(settings)
    trades, days = collect(mode_dir, daily_goal)
    week_rows = weeks(days, weekly_goal)
    ledger_path = Path(mode_dir) / f"{today:%Y-%m-%d}.jsonl"
    status = today_status(Ledger(ledger_path), kill_reason)
    from . import fillcheck
    html = render(mode, trades, days, week_rows, status, daily_goal, weekly_goal, generated,
                  fills=fillcheck.read_all(report_dir, mode))
    name = report_name(mode)
    report_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(report_dir / f"{name}.inc.html", html)
    if os.environ.get('OSA_PUBLIC_FRAGMENTS', 'on').strip().lower() not in ('off', '0', 'no', 'false'):
        atomic_write_text(report_dir / f"{name}_public.inc.html",
                          render(mode, trades, days, week_rows, status, daily_goal, weekly_goal, generated, public=True))
    atomic_write_text(report_dir / f"{name}.html", standalone_page(title, html, f"{'../' * css_up}css/{CSS_FILE}", DESCRIPTION))
    atomic_write_csv(pd.DataFrame(trades, columns=[k for k, _, _ in TRADE_TABLE]), report_dir / f"{name}_trades.csv")
    atomic_write_csv(pd.DataFrame(days, columns=[k for k, _, _ in DAY_TABLE]), report_dir / f"{name}_days.csv")
    closed = [t for t in trades if t['Result'] != 'Open']
    head = {'mode': mode, 'generated': generated, 'days': len(days), 'trades': len(trades),
            'wins': sum(1 for t in closed if t['Result'] == 'Win'), 'closed': len(closed),
            'net': round(sum(d['Net'] for d in days), 2), 'daily_goal': daily_goal, 'weekly_goal': weekly_goal,
            'kill': status['kill']}
    atomic_write_text(report_dir / f"{name}.json", json.dumps(head, indent=1) + '\n')
    return head
