# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news book (personal, 2026-10-31: "for news we do not want the same kill and stop rules"; "the news plays can happen
anytime and we need to be able to trade them outside the normal limits"). Paper and virtual only: live has no news
book (live_settings / live_rules turn it off) and trades news inside the normal limits as before.

News plays are the SIP list's news hot picks (News_Hot_Rating explode / up_lot) and the news runner detector's
runners (Runner_Score). Each one is booked to the news book by a 'news_entry' ledger line written before its buys
(book 'news' on its order lines too), for the rest of the day. The two books:

                   regular book                         news book
  limits           max_position_dollars, ...           news_max_position_dollars, news_max_risk_per_trade,
                                                        news_max_total_exposure, news_max_open_positions,
                                                        news_max_orders_per_day, news_max_trades_per_day (0 none)
  counted          the regular tickers only             the news tickers only
  daily loss       max_daily_loss on the regular P&L    news_max_daily_loss on the news P&L
  kill switch      KILL_<mode> (and trading/KILL)       KILL_NEWS_<mode>: stops news entries only
  re-entries       one buy a ticker a day               news_unlimited_trades: again after a sell-out, up to
                                                        news_max_reentries rounds (the runner's pullback or the
                                                        reopen after a halt brings it back)
  hours            the entry windows                    4:00-20:00 (pre / post with extended_hours)

Shared: settled cash (a cash account), and the account-wide emergency floor: the whole day's P&L at
-account_floor_pct of the day's starting cash trips both kill switches and flattens everything (0 = off).
A regular kill switch does not stop news trades, except one the broker caused (infra, auth, a position mismatch):
then the broker itself is in trouble. A news kill does not stop regular trades.
"""

from __future__ import annotations

import dataclasses

from . import planner, risk

BROKER_TROUBLE = (risk.INFRA, risk.AUTH, risk.MISMATCH)
LIMIT_MAP = {
    'max_position_dollars': 'news_max_position_dollars',
    'max_risk_per_trade': 'news_max_risk_per_trade',
    'max_total_exposure': 'news_max_total_exposure',
    'max_open_positions': 'news_max_open_positions',
    'max_orders_per_day': 'news_max_orders_per_day',
    'max_trades_per_day': 'news_max_trades_per_day',
    'max_daily_loss': 'news_max_daily_loss',
}


def enabled(settings) -> bool:
    return bool(getattr(settings, 'news_book', False))


def is_play(row: dict) -> bool:
    """A news play: an explode / up_lot news pick, or a news runner detector runner."""
    return planner.news_pick(row) or row.get('Runner_Score') not in (None, '')


def limits(settings):
    """The settings a news play is checked and sized with: the news book's own limits in the normal names."""
    return dataclasses.replace(settings, **{k: getattr(settings, v) for k, v in LIMIT_MAP.items()},
                               dynamic_positions=False, position_pct_of_capital=0.0)


def tickers(records) -> set:
    """The tickers booked to the news book today ('news_entry' ledger lines)."""
    return {r['ticker'] for r in records if r.get('event') == 'news_entry'}


def pnl(state, prices: dict, book: set, inside: bool) -> float:
    """Day P&L of the tickers in `book` (inside) or of all the others."""
    prices = prices or {}
    total = 0.0
    for t, h in state.holdings.items():
        if (t in book) != inside:
            continue
        total += h.realized
        if h.shares > 0:
            total += h.shares * ((prices.get(t) or h.avg_cost) - h.avg_cost)
    return total


def scope(book: set, inside: bool):
    """A ticker predicate for risk.check_entry: the book's tickers, or everything else."""
    return (lambda t: t in book) if inside else (lambda t: t not in book)


def floor_breached(state, prices: dict, settings) -> str:
    """Why the account-wide emergency floor trips, or ''."""
    pct = float(getattr(settings, 'account_floor_pct', 0) or 0)
    if pct <= 0 or not state.start_cash:
        return ''
    total = state.day_pnl(prices)
    limit = state.start_cash * pct / 100
    if total <= -limit:
        return f"emergency floor: the day's P&L {total:.2f} reached -{pct:g}% of the account ({limit:.2f})"
    return ''


def news_kill(paths, mode: str):
    """The news book's own kill switch, KILL_NEWS_<mode> next to the mode's KILL_<mode>."""
    return risk.KillSwitch(paths.own / f'KILL_NEWS_{mode}', env={})
