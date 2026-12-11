# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The candlestick-only core (candle_mode; design rule 11/02: "a candle stick only core", "buy a lot of shares and get in
and out quickly", "the candle stops and gain targets need to be set by the candle pattern detected", "all the
candle trading is learned from the book examples").

Candidates: the session list's rows and the Alpaca SIP gainers (screeners/sip/gainers/alpaca_gainers.json), priced
candle_min_price to candle_max_price (filtered first: no pattern work on the rest). For each, patterns.signal
pattern_checks on the stock's closed 1 / 5 minute bars; an entry is a LONG item whose use is 'entry' and that comes
from the books: its own book_ref (the pattern thread's field), else the BOOK_REFS fallback below (the charting
summary's detector map, claude_code_docs charting/charting_from_books.md: short refs only, no book text). With
candle_rule_source 'book_only' an item must say rule_source 'book'; with 'book_entry' its entry must be the book's
(rule_source 'book' or 'entry book, ...'; the general-only rows are out). The item's entry trigger (entry, else its
level, else the bar's price) must be crossed by the last price. Of several, the highest score.

Levels: the buy a marketable limit candle_entry_pad_pct over the last price; the stop the pattern's stop (stop,
else pattern_stop), at least candle_min_stop_pct under the buy (else candle_fallback_stop_pct with no stop); the
target the pattern's target, else 2R from that stop. The row carries Model 'candle' (entry_type 'candle') and its
own rules in the trader: candle_shares shares, at most max_risk_per_trade lost at the stop (shares()), the cash
still caps it; no list score / tech / plan gates, an
unfilled buy cancelled after candle_entry_ttl_min, a time stop after candle_max_hold_min held, one exit pair, and a
use=exit pattern on the held stock tightens the stop (pattern_exit). The 15:55 / 19:55 flattens stay.
"""
from __future__ import annotations

import json
from pathlib import Path

from .strategy import num, px

CANDLE = 'candle'

# Detector pattern -> the short book reference of the charting summary's detector map (A = Aziz-HTDTL, B = Aziz-ATDT,
# C = QSG), for items without their own book_ref. Long entries only.
BOOK_REFS = {
    'hammer': 'Aziz-HTDTL 1.7; Aziz-ATDT 1.4',
    'dragonfly_doji': 'Aziz-HTDTL 1.7; Aziz-ATDT 1.4',
    'bull_engulfing': 'Aziz-ATDT 1.5',
    'abcd_bull': 'Aziz-HTDTL 2.1; Aziz-ATDT 2.3',
    'abcd_bull_reversal': 'Aziz-HTDTL 2.1; Aziz-ATDT 2.3',
    'bull_flag': 'Aziz-HTDTL 2.2; Aziz-ATDT 2.6; QSG 2.10',
    'bull_pennant': 'Aziz-HTDTL 2.2; Aziz-ATDT 2.6',
    'bottom_reversal': 'Aziz-HTDTL 3.3; Aziz-ATDT 3.10',
    'vwap_reclaim': 'Aziz-ATDT 3.3; Aziz-ATDT 3.5',
    'vwap_bounce': 'Aziz-HTDTL 3.6; Aziz-ATDT 3.2',
    'orb_break_up': 'Aziz-HTDTL 3.9; Aziz-ATDT 3.1',
    'hod_break': 'Aziz-HTDTL 3.12; Aziz-ATDT 3.14',
    'premarket_high_break': 'Aziz-HTDTL 2.4; Aziz-ATDT 3.9',
    'support_bounce': 'Aziz-HTDTL 3.7',
    'ema9_pullback': 'Aziz-HTDTL 3.5; QSG 3.9',
    'ema20_pullback': 'Aziz-HTDTL 3.5; QSG 3.9',
    'double_bottom': 'QSG 2.8',
    'inverse_head_shoulders': 'QSG 3.2',
    'ascending_triangle': 'QSG 3.7',
    'symmetric_triangle_up': 'QSG 3.7',
    'prior_high_break': 'QSG 3.13',
}


def book_ref(item: dict) -> str:
    return str(item.get('book_ref') or BOOK_REFS.get(str(item.get('name') or ''), '') or '')


def trigger(item: dict):
    """The item's entry trigger price: entry (the book rule's; an item that has the field with no value - a bearish
    or an unruled pattern - never triggers), else (patterns without the book fields) its level, else the bar's
    price."""
    if 'entry' in item:
        return num(item.get('entry'))
    for k in ('level', 'price'):
        v = num(item.get(k))
        if v:
            return v
    return None


def pick(items: list, last, settings, use_of) -> dict | None:
    """The entry item: long, use=entry, from the books, triggered (last >= trigger); the highest score."""
    if last is None:
        return None
    source = str(getattr(settings, 'candle_rule_source', 'book_or_general') or '')
    ok = []
    for i in items or []:
        if i.get('direction') != 'long' or use_of(i) != 'entry' or not book_ref(i):
            continue
        rs = str(i.get('rule_source') or '')
        if source == 'book_only' and rs != 'book':
            continue
        if source == 'book_entry' and not (rs == 'book' or rs.startswith('entry book')):
            continue
        t = trigger(i)
        if t is None or (last < t and str(i.get('entry_rule') or '') != 'close'):    # 'close': triggered at the bar close
            continue
        rr = num(i.get('reward_risk'))
        if rr is not None and rr < float(getattr(settings, 'candle_min_reward_risk', 0) or 0):
            continue
        ok.append(i)
    return max(ok, key=lambda i: float(i.get('score') or 0)) if ok else None


def levels(item: dict, last: float, settings) -> dict:
    """Buy (marketable), stop and target from the pattern (see the module)."""
    buy = px(last * (1 + float(settings.candle_entry_pad_pct or 0) / 100))
    stop = num(item.get('stop')) or num(item.get('pattern_stop'))     # the book stop (bar low / level), else the detector's
    floor = buy * (1 - float(settings.candle_min_stop_pct or 0) / 100)
    if not stop or stop >= buy:
        stop = buy * (1 - float(settings.candle_fallback_stop_pct or 20) / 100)
    stop = px(min(stop, floor))
    target = num(item.get('target'))
    if not target or target <= buy:
        target = buy + 2 * (buy - stop)
    target = px(target)
    return {'Buy_Start': buy, 'Add_Price': buy, 'Stop_Exit': stop, 'Sell_Target_1': target, 'Sell_Target_2': target,
            'Reward_Risk': round((target - buy) / (buy - stop), 2) if buy > stop else None}


def row(base: dict, ticker: str, item: dict, last: float, settings, day, phase) -> dict:
    lv = levels(item, last, settings)
    name = f"{item.get('name')}@{item.get('tf')}"
    return {**base, **lv, 'Ticker': ticker, 'Model': CANDLE, 'Session_Day': str(day), 'Session_Phase': phase,
            'Day_Trade_Score': 100.0, 'Session_Score': 100.0, 'Direction': 'Bullish', 'Intraday_Trend': 'Bullish',
            'Entry_Style': 'Full size', 'Entry_State': f"Candle: {name}", 'Peak_Broken': False, 'Higher_Low': True,
            'Intraday_Last': last, 'Reference_Price': base.get('Reference_Price') or last,
            'Close': base.get('Close') or last, 'Pattern_Names': name, 'Pattern_Signal': item.get('score'),
            'Book_Ref': book_ref(item), 'Rule_Source': item.get('rule_source') or ('book' if item.get('book_ref') else 'map'),
            'Entry_Rule': item.get('entry_rule') or '', 'Stop_Rule': item.get('stop_rule') or '',
            'Target_Rule': item.get('target_rule') or ''}


def in_range(r: dict, settings):
    """The candidate's price when it is within candle_min_price .. candle_max_price, else None."""
    for k in ('Intraday_Last', 'Price', 'Close', 'Reference_Price', 'Buy_Start'):
        p = num(r.get(k))
        if p:
            return p if float(settings.candle_min_price) <= p <= float(settings.candle_max_price) else None
    return None


RISK_OFF = 1e12     # a max_risk_per_trade at or over this (or 0) is off: the candle size is candle_shares alone


def risk_cap(settings) -> float:
    """The risk dollars a candle trade may lose at its stop: max_risk_per_trade, or RISK_OFF when that is 0 / 1e12.
    The trader sizes a candle trade min(candle_shares, floor(risk / (buy - stop))) - planner.position_size."""
    r = float(getattr(settings, 'max_risk_per_trade', 0) or 0)
    return r if 0 < r < RISK_OFF else RISK_OFF


def shares(row: dict, settings) -> int:
    """A candle trade's share count before the cash check: candle_shares, cut to max_risk_per_trade at the row's
    stop (Buy_Start - Stop_Exit) when the risk cap is on and the stop is known."""
    n = int(settings.candle_shares or 0)
    buy, stop, cap = num(row.get('Buy_Start')), num(row.get('Stop_Exit')), risk_cap(settings)
    if cap < RISK_OFF and buy and stop is not None and buy > stop:
        n = min(n, int(cap // (buy - stop)))
    return max(0, n)


def gainers(data_dir) -> list[dict]:
    """The Alpaca SIP gainers scan's rows (passed only), or []."""
    try:
        doc = json.loads((Path(data_dir) / 'screeners' / 'sip' / 'gainers' / 'alpaca_gainers.json').read_text())
        return [dict(r) for r in doc.get('rows') or [] if r.get('Ticker') and r.get('Passed', True)]
    except Exception:          # noqa: BLE001 - no scan: the list alone
        return []
