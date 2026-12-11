# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The manual trade form: a ticket built from the fields the owner enters, its warnings and its preview.
Shared by the Tk window (manual_gui.py) and the C++ window (cpp/osa_manual_trade), which calls it through
`osa_sip_manual_trade.py check` and `submit` (JSON on stdin), so both build the same tickets.

The form fields (all strings, as typed):
  side BUY | SELL | SHORT (sell short: a margin account and allow_short, see short_errors), ticker, order_type LIMIT | MARKET, amount, unit shares | dollars | % of free shares,
  tranches, first, step, step_kind % | $, weight even | heavier,
  stop, targets, target_first, target_step, target_kind % | $, target_weight even | heavier,
  extended (bool), duration day | gtc, note
The account view is `osa_sip_trader.py manual-status` (cash, positions, who holds what, kill switch).
"""

from __future__ import annotations

import datetime

from . import manual
from .settings import TradeSettings

FORM_DEFAULTS = {'side': 'BUY', 'ticker': '', 'order_type': 'LIMIT', 'amount': '100', 'unit': 'shares',
                 'tranches': '1', 'first': '', 'step': '1', 'step_kind': '%', 'weight': 'even', 'stop': '',
                 'targets': '0', 'target_first': '', 'target_step': '2', 'target_kind': '%',
                 'target_weight': 'even', 'extended': False, 'duration': 'day', 'note': ''}


def num(text):
    """A number from what was typed ('' or junk: None); $ and commas are allowed."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    text = str(text).strip().replace(',', '').replace('$', '')
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


TICKER_CHARS = frozenset('ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-')
SIDES = ('long', 'short')


def checked_ticker(ticker: str) -> str:
    """The ticker uppercased, or ValueError: A-Z, 0-9, '.' and '-', 1 to 12 characters (as osa_manual_trade)."""
    t = str(ticker or '').strip().upper()
    if not t or len(t) > 12 or not set(t) <= TICKER_CHARS:
        raise ValueError(f"bad ticker {ticker!r}: use A-Z, 0-9, '.' and '-', at most 12 characters")
    return t


def checked_side(side: str) -> str:
    """'long' or 'short' (any case), or ValueError."""
    s = str(side or '').strip().lower()
    if s not in SIDES:
        raise ValueError(f"bad side {side!r}: use long or short")
    return s



def free_shares(view: dict, ticker: str):
    """(account position, SIP trader shares, other tickets' shares, free to sell), or None without a view."""
    if not view:
        return None
    pos = int((view.get('positions') or {}).get(ticker, 0))
    auto = int((view.get('auto_held') or {}).get(ticker, 0))
    tickets = int((view.get('tickets_selling') or {}).get(ticker, 0))
    return pos, auto, tickets, max(pos - auto - tickets, 0)


def build(form: dict, last: float | None, view: dict, mode: str) -> manual.Ticket:
    """The ticket from the form (raises ValueError with a readable message)."""
    v = {**FORM_DEFAULTS, **(form or {})}
    side, kind = str(v['side']).upper(), str(v['order_type']).upper()
    ticker = str(v['ticker']).strip().upper()
    count = 1 if kind == 'MARKET' else int(num(v['tranches']) or 1)
    first = num(v['first']) if kind == 'LIMIT' else None
    if kind == 'LIMIT' and not first:
        raise ValueError('enter the first limit price (or Use last price)')
    step = num(v['step']) or 0.0
    step_kind = 'pct' if v['step_kind'] == '%' else 'usd'
    amount = num(v['amount']) or 0
    weight = 'heavier' if v['weight'] in ('heavier', 'more at better prices') else 'even'
    if v['unit'] == 'dollars':
        probe = manual.ladder(first or last or 0, step, count, count, side, step_kind)
        prices = [t['price'] for t in probe] if kind == 'LIMIT' else [last]
        if not all(prices):
            raise ValueError('a size in dollars needs a price: Quote the ticker first')
        shares = manual.shares_for_dollars(amount, prices)
    elif str(v['unit']).startswith('%'):
        if side == 'SHORT':
            raise ValueError('a short is sized in shares or dollars (a % of the free shares is for a sell)')
        held = free_shares(view, ticker)
        if not held:
            raise ValueError('a size in % of the free shares needs the account: Refresh account')
        shares = int(held[3] * amount / 100)
    else:
        shares = int(amount)
    if shares <= 0:
        raise ValueError('the size comes to 0 shares')
    if kind == 'MARKET':
        tranches = [{'price': None, 'shares': shares}]
    else:
        tranches = manual.ladder(first, step, count, shares, side, step_kind, weight)
    targets = []
    if side in ('BUY', 'SHORT') and int(num(v['targets']) or 0) > 0:
        tf = num(v['target_first'])
        if not tf:
            raise ValueError('enter the first target price (or set the targets to 0)')
        filled = sum(t['shares'] for t in tranches)
        tweight = 'heavier' if v['target_weight'] in ('heavier', 'more at better prices') else 'even'
        # a long's targets climb (sells); a short's step down (buys to cover)
        targets = manual.ladder(tf, num(v['target_step']) or 0.0, int(num(v['targets'])), filled,
                                'BUY' if side == 'SHORT' else 'SELL', 'pct' if v['target_kind'] == '%' else 'usd', tweight)
    duration = 'gtc' if v['duration'] in ('gtc', 'until cancelled') else 'day'
    return manual.Ticket(ticker=ticker, side=side, tranches=tranches, order_type=kind, stop=num(v['stop']),
                         targets=targets, extended=bool(v['extended']), duration=duration,
                         note=str(v['note']).strip(), mode=mode)


def short_errors(t: manual.Ticket, view: dict) -> list[str]:
    """Why a short ticket can't go (empty: it can), from the account view (manual-status 'short': the
    short_gate answer, 'positions', 'auto_held'): sell short needs allow_short and a margin account, and never
    a ticker held long. Not a short: []."""
    if t.side != 'SHORT':
        return []
    if not view:
        return ['account not read yet: whether this account may sell short is unknown']
    gate = view.get('short')
    if not isinstance(gate, dict):
        return ['this account view has no short gate (an older trader): sell short is not available']
    out = []
    if not gate.get('allowed'):
        out.append(f"sell short not available: {gate.get('why') or 'refused'}")
    held = free_shares(view, t.ticker)
    if held and (held[0] > 0 or held[1] > 0):
        out.append(f"the account holds {held[0]} {t.ticker} long (SIP trader {held[1]}): a short sale would sell "
                   "those shares")
    return out


def warnings(t: manual.Ticket, mode: str, view: dict, settings: TradeSettings, last: float | None,
             now: datetime.datetime) -> list[str]:
    """What to watch before sending: live, the kill switch, the session, cash and reserves, free shares, limits."""
    out = []
    if mode == 'live':
        out.append('LIVE account: real money')
    if view.get('kill'):
        out.append(f"kill switch is on ({view['kill']}): "
                   + ('buys wait until it is cleared' if t.side == 'BUY' else 'sells still go in'))
    out += manual.session_warnings(t, now)
    if t.side == 'BUY':
        cash = (view.get('cash') or {}).get('settled') if view else None
        if view:
            out += manual.buy_warnings(settings, cash, t.cost(last), view.get('auto_working_buys') or 0,
                                       view.get('manual_working_buys') or 0)
        else:
            out.append('account not read yet: cannot check the capital reserve')
        if not t.stop:
            out.append('no stop: nothing sells these shares if the trade goes against you')
    elif t.side == 'SHORT':
        out.append('sell short: borrowed shares, the loss grows as the price rises (the stop buys them back)')
        if not t.targets:
            out.append('no cover target: only the stop (or you) buys the shares back; manual shorts are never '
                       'covered at the end of the day')
    else:
        held = free_shares(view, t.ticker)
        if held is None:
            out.append('account not read yet: the shares free to sell are unknown')
        elif t.shares > held[3]:
            out.append(f"sells {t.shares} but only {held[3]} {t.ticker} are free: the trader will refuse it")
    out += manual.limit_warnings(t, last, settings.max_limit_drift_pct)
    return out


def preview(t: manual.Ticket, last: float | None) -> dict:
    """The numbers of the preview: each order with its value, cost and average, targets with their gain,
    the stop's risk (a buy), or the proceeds (a sell)."""
    orders = []
    for tr in t.tranches:
        price = tr['price'] or last
        orders.append({'shares': tr['shares'], 'price': tr['price'],
                       'value': round(tr['shares'] * price, 2) if price else None})
    out = {'side': t.side, 'ticker': t.ticker, 'shares': t.shares, 'order_type': t.order_type,
           'extended': t.extended, 'duration': t.duration, 'orders': orders, 'stop': t.stop}
    if t.side == 'SHORT':
        proceeds = round(sum(x['shares'] * (x['price'] or last or 0) for x in t.tranches), 2)
        avg = proceeds / t.shares if t.shares and proceeds else None
        out.update(proceeds=proceeds, average=round(avg, 4) if avg else None,
                   targets=[{'shares': x['shares'], 'price': x['price'],
                             'gain': round((avg - x['price']) * x['shares'], 2) if avg else None} for x in t.targets],
                   risk=round((t.stop - avg) * t.shares, 2) if avg and t.stop else None)
    elif t.side == 'BUY':
        cost = t.cost(last)
        prices = [x['price'] or last for x in t.tranches if x['price'] or last]
        avg = cost / t.shares if t.shares and prices else None
        out.update(cost=round(cost, 2), average=round(avg, 4) if avg else None,
                   targets=[{'shares': x['shares'], 'price': x['price'],
                             'gain': round((x['price'] - avg) * x['shares'], 2) if avg else None} for x in t.targets],
                   risk=round((avg - t.stop) * t.shares, 2) if avg and t.stop else None)
    else:
        out['proceeds'] = round(sum(x['shares'] * (x['price'] or last or 0) for x in t.tranches), 2)
    return out
