# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Swing / long hold plans: creation, hour by hour tracking and the plan book.

A plan is issued when a stock makes the top 10 (or a watch list) and keeps its levels and dates until it
closes, so "buy by", "sell around" and "time stop" mean the same thing on every run:

  entry       buy entry_weight (half) of the full size between entry_low and entry_high, until entry_by
  adds        average down: buy the rest in chunks at lower levels (only before the first sell point)
  stop        TAM: any trade at or below it (an hourly low); FAM: a weekly close below it (thesis broken)
  targets     sell points: each sells `part` of what is held then, with an expected date (eta)
  time_stop   TAM: sell if Sell 1 has not been reached by then
  max_hold    sell what is left by then
  warnings    the model's sell signals, each with the time it fired: WATCH (heads up), TRIM (sell part),
              SELL (sell the rest now; the plan closes at that price)

Tracking replays the regular session hourly bars since the last check, oldest first: the entry, the adds, the stop
(checked before the sell points, so a bar that touches both counts as the stop), then the sell points. Every
fill and sell is an event with its time. Sizes are fractions of the full planned size (1.0); the result is
measured on the dollars put in.

The plan book (<model>_plans.json) holds the active plans by ticker, the closed ones (newest first) and a
short cooldown per stock after a stop or a sell signal, so a broken setup is not bought again at once.

Plan fields keep the names of the OCA plan engine they were ported from: `product` is the ticker.
"""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path

import pandas as pd

from .data import bar_end
from .htmlkit import clean_for_json
from .market_days import et
from .storage import atomic_write_text

log = logging.getLogger('osa_hold.plans')

FEE = 0.0005                   # the break-even stop sits a hair over the average cost (spread, fees)
LEVEL_RANK = {'WATCH': 1, 'TRIM': 2, 'SELL': 3}
ACTIVE = ('WAITING', 'OPEN')
KEEP_CLOSED = 300              # closed plans kept in the book
TIME_FORMAT = '%a %b %d %Y %H:%M ET'


def iso(ts) -> str:
    return et(ts).isoformat()


def when(text) -> pd.Timestamp | None:
    return None if not text else et(pd.Timestamp(text))


def fmt_time(text, date_only: bool = False) -> str:
    """'2026-10-30T16:00:00-04:00' -> 'Fri Oct 30 2026 16:00 ET'."""
    t = when(text)
    if t is None:
        return ''
    return t.strftime('%a %b %d %Y') if date_only else t.strftime(TIME_FORMAT)


def px(value) -> str:
    """A price in the plan texts: 2 decimals (4 under $1)."""
    return f"{value:,.2f}" if abs(value) >= 1 else f"{value:.4f}"


def _f(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v


# ------------------------------------------------------------------ creation
def new_plan(model: str, product: str, now, price: float, row: dict, levels: dict) -> dict:
    """
    A fresh plan. `levels` (from the model): entry_low, entry_high, entry_by, entry_weight, adds [(label, price,
    weight)], stop, stop_rule ('low' | 'weekly_close'), stop_text, targets [(label, price, part, eta)],
    time_stop, time_stop_text, max_hold, reviews [times], breakeven_after (sell point number or None),
    runner (text or None), notes [text], cooldown_days.
    """
    now = et(now)
    plan = {
        'id': f"{model}-{product}-{now:%Y%m%d%H%M}",
        'model': model, 'product': product, 'name': row.get('Name') or '',
        'issued': iso(now), 'issued_price': float(price),
        'score': _f(row.get('Score')), 'rating': row.get('Rating') or '', 'reasons': row.get('Reasons') or '',
        'entry_low': float(levels['entry_low']), 'entry_high': float(levels['entry_high']),
        'entry_by': iso(levels['entry_by']), 'entry_weight': float(levels.get('entry_weight', 0.5)),
        'adds': [{'label': label, 'price': float(p), 'weight': float(w), 'filled': None}
                 for label, p, w in levels.get('adds', [])],
        'stop': float(levels['stop']), 'stop_rule': levels.get('stop_rule', 'low'),
        'stop_text': levels.get('stop_text', ''),
        'targets': [{'label': label, 'price': float(p), 'part': float(part), 'eta': iso(eta), 'hit': None}
                    for label, p, part, eta in levels['targets']],
        'runner': levels.get('runner'),
        'time_stop': iso(levels['time_stop']) if levels.get('time_stop') is not None else None,
        'time_stop_text': levels.get('time_stop_text', ''),
        'max_hold': iso(levels['max_hold']),
        'reviews': [iso(t) for t in levels.get('reviews', [])],
        'breakeven_after': levels.get('breakeven_after'),
        'notes': list(levels.get('notes', [])),
        'meta': dict(levels.get('meta', {})),          # what the model checks later (rank, supply ...)
        'cooldown_days': float(levels.get('cooldown_days', 3)),
        # state
        'status': 'WAITING', 'entered': None, 'current_stop': float(levels['stop']),
        'held': 0.0, 'filled_weight': 0.0, 'cost': 0.0, 'proceeds': 0.0,
        'events': [], 'warnings': {}, 'checked': iso(now),
        'closed': None, 'close_reason': '', 'close_price': None, 'result_pct': None,
    }
    event(plan, now, 'issued', f"Plan issued at {px(price)}", price)
    if price <= plan['entry_high']:            # already in the buy zone: bought at the issue price
        _fill(plan, 'Entry', price, plan['entry_weight'], now)
    return plan


def event(plan: dict, time, kind: str, text: str, price=None) -> None:
    plan['events'].append({'time': iso(time), 'kind': kind, 'text': text,
                           'price': None if price is None else float(price)})


# ------------------------------------------------------------------ accounting
def average_cost(plan: dict) -> float | None:
    return plan['cost'] / plan['filled_weight'] if plan['filled_weight'] > 0 else None


def result(plan: dict, mark: float | None = None) -> float | None:
    """Gain on the dollars put in: realized sales plus what is held at `mark` (the close price if closed)."""
    if plan['cost'] <= 0:
        return None
    mark = plan.get('close_price') if mark is None else mark
    held_value = plan['held'] * (mark or 0.0)
    return (plan['proceeds'] + held_value) / plan['cost'] - 1


def _fill(plan: dict, label: str, price: float, weight: float, time) -> None:
    plan['cost'] += weight * price
    plan['filled_weight'] += weight
    plan['held'] += weight
    if plan['status'] == 'WAITING':
        plan['status'] = 'OPEN'
        plan['entered'] = iso(time)
    event(plan, time, 'buy', f"{label}: bought {weight:.0%} of the full size at {px(price)}", price)


def _sell(plan: dict, label: str, price: float, part: float, time) -> float:
    qty = plan['held'] * part
    plan['held'] -= qty
    if plan['held'] < 1e-9:
        plan['held'] = 0.0
    plan['proceeds'] += qty * price
    event(plan, time, 'sell', f"{label}: sold {part:.0%} of the holding ({qty:.0%} of the full size) at "
                              f"{px(price)}", price)
    return qty


def close(plan: dict, reason: str, price: float | None, time, status: str = 'CLOSED') -> None:
    """Ends the plan; whatever is still held is sold at `price`."""
    if plan['held'] > 0 and price is not None:
        _sell(plan, reason, price, 1.0, time)
    plan['status'] = status
    plan['closed'] = iso(time)
    plan['close_reason'] = reason
    plan['close_price'] = None if price is None else float(price)
    plan['result_pct'] = result(plan, price)
    event(plan, time, 'close', reason, price)


# ------------------------------------------------------------------ tracking
def track(plan: dict, bars: pd.DataFrame, now) -> None:
    """Replays hourly bars (US Eastern index, bar start) that end after the last check. The bar the plan was
    issued in is skipped: the issue price already came from it."""
    if plan['status'] not in ACTIVE:
        return
    checked, issued = when(plan['checked']), when(plan['issued'])
    for t, bar in bars.iterrows():
        t = et(t)
        if bar_end(t) <= checked or t < issued:
            continue
        if not _bar(plan, t, float(bar['Open']), float(bar['High']), float(bar['Low'])):
            break
    plan['checked'] = iso(now)


def _bar(plan: dict, t, open_: float, high: float, low: float) -> bool:
    """One hourly bar. Returns False once the plan is no longer active."""
    if plan['status'] == 'WAITING':
        if t > when(plan['entry_by']):
            close(plan, 'Expired: the entry zone was not reached by the buy-by time', None, plan['entry_by'],
                  'EXPIRED')
            return False
        if low <= plan['entry_high']:
            _fill(plan, 'Entry', min(plan['entry_high'], open_), plan['entry_weight'], t)
    if plan['status'] != 'OPEN':
        return True
    if not any(x['hit'] for x in plan['targets']):          # average down only before the first sell point
        for add in plan['adds']:
            if add['filled'] is None and low <= add['price']:
                add['filled'] = iso(t)
                _fill(plan, add['label'], min(add['price'], open_), add['weight'], t)
    if plan['stop_rule'] == 'low' and low <= plan['current_stop']:
        close(plan, f"Stop hit at {px(plan['current_stop'])}", min(plan['current_stop'], open_), t, 'STOPPED')
        return False
    for i, target in enumerate(plan['targets'], start=1):
        if target['hit'] is None and high >= target['price']:
            target['hit'] = iso(t)
            _sell(plan, target['label'], max(target['price'], open_), target['part'], t)
            if plan.get('breakeven_after') == i:
                stop = average_cost(plan) * (1 + 2 * FEE)
                if stop > plan['current_stop']:
                    plan['current_stop'] = stop
                    event(plan, t, 'stop', f"Stop raised to break-even {px(stop)} after {target['label']}", stop)
    if plan['held'] <= 0 and plan['filled_weight'] > 0:
        close(plan, 'Every sell point reached', None, t, 'CLOSED')
        return False
    return True


def weekly_stop(plan: dict, weekly: pd.DataFrame, close_time) -> None:
    """FAM: closes the plan at the first weekly close below the stop after the entry."""
    if plan['status'] != 'OPEN' or plan['stop_rule'] != 'weekly_close' or weekly.empty:
        return
    entered = when(plan['entered'])
    for label, bar in weekly.iterrows():
        t = close_time(label)
        if t <= entered or t <= when(plan['checked']) - pd.Timedelta(days=8):
            continue
        if float(bar['Close']) < plan['current_stop']:
            close(plan, f"Weekly close {px(float(bar['Close']))} below the stop {px(plan['current_stop'])}",
                  float(bar['Close']), t, 'STOPPED')
            return


def apply_warnings(plan: dict, warnings: list[dict], now, price: float) -> None:
    """
    The model's warnings for this stock now: [{code, level, text, time, price}]. New ones become events. A SELL
    warning closes an open plan at the warning's price (at its time, unless the plan moved later than that) and
    cancels a plan still waiting for its entry.
    """
    if plan['status'] not in ACTIVE:
        return
    old = plan.get('warnings') or {}
    current = {}
    entered = when(plan['entered'])
    for w in warnings:
        if plan['status'] == 'WAITING' and w['level'] == 'TRIM':
            continue                     # taking profit means nothing before the entry
        if entered is not None and w.get('time') is not None and et(w['time']) <= entered:
            continue                     # only daily closes after the entry count against a position
        since = old.get(w['code'], {}).get('since') or iso(w.get('time') or now)
        current[w['code']] = {'level': w['level'], 'text': w['text'], 'since': since}
        if w['code'] not in old:
            event(plan, when(since), 'warning', f"{w['level']}: {w['text']}", w.get('price'))
    plan['warnings'] = current
    sells = [dict(v, code=k, time=v['since'], price=next((w.get('price') for w in warnings if w['code'] == k), None))
             for k, v in current.items() if v['level'] == 'SELL']
    if not sells:
        return
    w = sells[0]
    if plan['status'] == 'WAITING':
        close(plan, f"Cancelled before the entry: {w['text']}", None, now, 'CANCELLED')
        return
    t, p = et(w.get('time') or now), _f(w.get('price'))
    last = max((when(e['time']) for e in plan['events']), default=t)
    if p is None or t < last:
        t, p = et(now), price
    close(plan, f"Sell signal: {w['text']}", p, t, 'SOLD')


def time_checks(plan: dict, now, price: float) -> None:
    """Buy-by, time stop and max hold."""
    now = et(now)
    if plan['status'] == 'WAITING' and now > when(plan['entry_by']):
        close(plan, 'Expired: the entry zone was not reached by the buy-by time', None, plan['entry_by'], 'EXPIRED')
    elif plan['status'] == 'OPEN':
        stop_at = when(plan.get('time_stop'))
        if stop_at is not None and now >= stop_at and not any(x['hit'] for x in plan['targets']):
            close(plan, f"Time stop: {plan['targets'][0]['label']} not reached by {fmt_time(plan['time_stop'])}",
                  price, now, 'SOLD')
        elif now >= when(plan['max_hold']):
            close(plan, f"Max hold reached ({fmt_time(plan['max_hold'], True)})", price, now, 'SOLD')


def update(plan: dict, bars: pd.DataFrame | None, warnings: list[dict], now, price: float,
           weekly: pd.DataFrame | None = None, close_time=None) -> dict:
    """One run for one plan: hourly bars, the weekly stop, warnings, then the time limits."""
    if bars is not None:
        track(plan, bars, now)
    if weekly is not None and close_time is not None:
        weekly_stop(plan, weekly, close_time)
    apply_warnings(plan, warnings, now, price)
    time_checks(plan, now, price)
    if plan['status'] in ACTIVE:
        plan['checked'] = iso(now)
    return plan


# ------------------------------------------------------------------ what to do now
STATUS_BADGE = {'BUY NOW': 'osa-buy', 'WAIT FOR ENTRY': '', 'HOLD': 'osa-hold', 'TRIM': 'osa-warn',
                'SELL': 'osa-sell', 'STOPPED': 'osa-sell', 'SOLD': '', 'CLOSED': 'osa-buy', 'EXPIRED': '',
                'CANCELLED': ''}


def action(plan: dict, price: float | None) -> tuple[str, str]:
    """(status label, what to do now), for the cards and tables."""
    st = plan['status']
    if st not in ACTIVE:
        res = plan.get('result_pct')
        tail = f" Result {res:+.1%}." if res is not None else ''
        return st, f"{plan['close_reason']} ({fmt_time(plan['closed'])}).{tail}"
    worst = max((w['level'] for w in plan['warnings'].values()), key=lambda lv: LEVEL_RANK.get(lv, 0), default=None)
    if st == 'WAITING':
        zone = f"{px(plan['entry_low'])} to {px(plan['entry_high'])}"
        if price is not None and price <= plan['entry_high']:
            return 'BUY NOW', (f"In the buy zone ({zone}): buy {plan['entry_weight']:.0%} of the full size by "
                               f"{fmt_time(plan['entry_by'])}.")
        return 'WAIT FOR ENTRY', (f"Buy {plan['entry_weight']:.0%} of the full size in the zone {zone} by "
                                  f"{fmt_time(plan['entry_by'])}; skip the trade if it is not reached by then.")
    nxt = next((t for t in plan['targets'] if t['hit'] is None), None)
    avg = average_cost(plan)
    held = f"Holding {plan['held']:.0%} of the full size at an average {px(avg)}" if avg else 'Holding'
    if worst == 'TRIM':
        return 'TRIM', f"{held}. Take some profit: sell about a third of what you hold now (see the warnings)."
    step = (f"next: sell {nxt['part']:.0%} of the holding at {px(nxt['price'])} ({nxt['label']}, around "
            f"{fmt_time(nxt['eta'], True)})" if nxt else
            (f"the rest rides: {plan['runner']}" if plan.get('runner') else 'every sell point reached'))
    stop = f"stop {px(plan['current_stop'])}{' on a weekly close' if plan['stop_rule'] == 'weekly_close' else ''}"
    return 'HOLD', f"{held}; {step}; {stop}."


def next_add(plan: dict) -> dict | None:
    if any(x['hit'] for x in plan['targets']):
        return None
    return next((a for a in plan['adds'] if a['filled'] is None), None)


# ------------------------------------------------------------------ the plan book
def load_book(path: Path) -> dict:
    book = {'active': {}, 'closed': [], 'cooldown': {}}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            for key in book:
                if isinstance(data.get(key), type(book[key])):
                    book[key] = data[key]
        except (OSError, ValueError) as error:
            log.error("unreadable plan book %s (%s): starting a new one; the old file is kept as .bad", path, error)
            try:
                path.replace(path.with_suffix('.json.bad'))
            except OSError:
                pass
    return book


def save_book(path: Path, book: dict) -> Path:
    book['closed'] = book['closed'][:KEEP_CLOSED]
    return atomic_write_text(path, json.dumps(clean_for_json(book), indent=1, default=str, allow_nan=False))


def retire(book: dict, now) -> list[dict]:
    """Moves the plans that closed this run to the closed list (newest first) and sets the cooldowns."""
    done = [p for p in book['active'].values() if p['status'] not in ACTIVE]
    for plan in done:
        del book['active'][plan['product']]
        book['closed'].insert(0, plan)
        if plan['status'] in ('STOPPED', 'SOLD', 'CANCELLED'):
            book['cooldown'][plan['product']] = iso(et(now) + pd.Timedelta(days=plan.get('cooldown_days', 3)))
    now = et(now)
    book['cooldown'] = {k: v for k, v in book['cooldown'].items() if when(v) > now}
    return done


def cooling(book: dict, product: str, now) -> bool:
    until = when(book['cooldown'].get(product))
    return until is not None and until > et(now)
