# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Leveraged (2x / 3x) sector ETF rules (11/24, personal: "if you use a stop on 3x ETF you will always lose"; "look at the
sector over all by taking the stocks in the ETF and see how they are trading right now"). leveraged_mode 'on':

  sector read   before an entry in one of the ETFs below, its holdings' session bars are read: a member agrees when it
                trades on the ETF's side of the previous close (up for a bull ETF, down for a bear one) and of its session
                VWAP; under leveraged_min_breadth of the members with bars agreeing (or fewer than leveraged_min_members
                read) refuses the entry
  sizing        no tight stop: the stop moves to leveraged_catastrophe_pct under the buy, so the risk sizing buys a small
                position whose worst case is still the trade's risk, and nothing sits where the noise reaches

'off' (the default): the ETF is traded as any list row. Not financial advice.
"""

from __future__ import annotations

import math

from .strategy import num, px

# ticker: (sector, +1 bull / -1 bear)
LEVERAGED = {
    'SOXL': ('semis', 1), 'SOXS': ('semis', -1), 'TQQQ': ('nasdaq', 1), 'SQQQ': ('nasdaq', -1),
    'TECL': ('tech', 1), 'TECS': ('tech', -1), 'SPXL': ('sp500', 1), 'SPXS': ('sp500', -1),
    'UPRO': ('sp500', 1), 'SPXU': ('sp500', -1), 'FAS': ('financials', 1), 'FAZ': ('financials', -1),
    'FNGU': ('fang', 1), 'FNGD': ('fang', -1), 'UDOW': ('dow', 1), 'SDOW': ('dow', -1),
}
MEMBERS = {
    'semis': ['NVDA', 'AVGO', 'AMD', 'MU', 'TSM', 'QCOM', 'TXN', 'INTC', 'MRVL', 'LRCX', 'AMAT', 'KLAC'],
    'nasdaq': ['AAPL', 'MSFT', 'NVDA', 'AMZN', 'META', 'GOOGL', 'AVGO', 'TSLA', 'COST', 'NFLX'],
    'tech': ['AAPL', 'MSFT', 'NVDA', 'AVGO', 'ORCL', 'CRM', 'AMD', 'ADBE', 'CSCO', 'IBM'],
    'sp500': ['AAPL', 'MSFT', 'NVDA', 'AMZN', 'META', 'GOOGL', 'BRK-B', 'AVGO', 'JPM', 'LLY'],
    'financials': ['JPM', 'BAC', 'WFC', 'GS', 'MS', 'C', 'BLK', 'SCHW', 'AXP', 'SPGI'],
    'fang': ['META', 'AAPL', 'AMZN', 'NFLX', 'GOOGL', 'MSFT', 'NVDA', 'TSLA', 'AVGO', 'CRWD'],
    'dow': ['UNH', 'GS', 'MSFT', 'HD', 'CAT', 'SHW', 'V', 'AMGN', 'MCD', 'AXP'],
}


def info(ticker: str):
    """(sector, direction, members) of a leveraged ETF, else None."""
    t = LEVERAGED.get(str(ticker).upper())
    return (t[0], t[1], MEMBERS[t[0]]) if t else None


def agrees(last: float | None, prev_close: float | None, vwap: float | None, direction: int) -> bool | None:
    """A member on the ETF's side of its previous close and of its VWAP (None: not enough to tell)."""
    if last is None or prev_close is None or vwap is None or not prev_close:
        return None
    return direction * (last - prev_close) > 0 and direction * (last - vwap) > 0


def breadth_reason(votes: list, settings) -> str:
    """'' when enough members agree, else why not (votes: True / False / None per member)."""
    known = [v for v in votes if v is not None]
    if len(known) < settings.leveraged_min_members:
        return f"sector read: {len(known)} members with bars (< {settings.leveraged_min_members})"
    k = sum(1 for v in known if v)
    if k / len(known) < settings.leveraged_min_breadth:
        return (f"sector read: {k}/{len(known)} members agree ({100.0 * k / len(known):.0f}% < "
                f"{100.0 * settings.leveraged_min_breadth:.0f}%)")
    return ''


def sized_row(row: dict, settings) -> dict:
    """The row with its stop at leveraged_catastrophe_pct under the buy (the risk sizing then buys the small size)."""
    buy = num(row.get('Buy_Start'))
    if not buy:
        return row
    stop = px(buy * (1 - settings.leveraged_catastrophe_pct / 100))
    out = {**row, 'Stop_Exit': stop, 'Leveraged_Catastrophe_Stop': stop}
    t1 = num(row.get('Sell_Target_1'))
    if t1 and buy > stop:
        out['Reward_Risk'] = round((t1 - buy) / (buy - stop), 2)
    return out
