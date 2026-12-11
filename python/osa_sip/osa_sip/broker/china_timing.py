# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The China small cap timing core (china_timing_mode; design rule 11/03: "I don't trade China stocks - can a bot time them
better?"). VIRTUAL money only: the preset 'china_timing' (cores/registry.py) runs it on its own dev core, off by
default (cores/china_timing/var/managers.off) until the owner turns it on; live and paper never run it (live_settings
turns it off).

Universe: the session list's rows and the Alpaca SIP gainers that are China small caps (toxicity.china_small_cap on
the row with the Finviz facts: China / Hong Kong / Macau, market cap under $300M). Inside this core the
china_small_cap_no_long switch is OFF (the preset), so step 1 of the pre-buy check does not refuse them; every other
hard flag (late filing, share capital increase / reverse split, ATM, shelf, bankruptcy, the post-spike lock) still
refuses as on every path.

Longs: quick scalps only.
  entry      a China small cap with at least china_timing_min_aligned (3) of the 4 timeframes of the mtf grid bullish
             (mtf_matrix: 1m, 5m, 15m, 4h; a timeframe without data does NOT count here: fail closed) and the last
             1 minute close at or over the day's VWAP; a marketable limit china_timing_entry_pad_pct over the last
             price, cancelled unfilled after china_timing_entry_ttl_min; no new entry once the session ends within
             china_timing_max_hold_min + 5 minutes (it could not be sold by the time stop before the end), and none
             after a no-catalyst / toxic first spike of the ticker today (the post-spike lock,
             china_timing_post_spike_lock)
  size       fixed dollars: effective_dollars() = min(china_timing_position_dollars, china_timing_daily_loss_cap /
             (china_timing_gap_pct / 100)). The halt-risk rule: a China small cap can be halted and reopen 90 % lower,
             so one position must not lose more than the day's cap even then. With personal's $1,000 a trade and the
             -$100 daily cap, a 90 % gap would lose $900 - 9x the cap - so the cap wins: $100 / 0.9 = $111.11 a
             trade. Both are settings; raising the size means raising the cap (or accepting the halt risk).
  exits      one exit, T1 all out (china_timing_target_pct over the buy); the hard max loss china_timing_max_loss_pct
             (3 %) as a mental stop (the trader sells at a marketable limit once the last price is at or under it, in
             every session) and a resting disaster stop (the regular session's OCO stop, china_timing_disaster_extra_pct
             wider; 0 = the same 3 %); a time stop after china_timing_max_hold_min (10) held; and an immediate exit on
             the first confirmed reversal after the fill: a 1 minute bearish reversal pattern (patterns.signal,
             REVERSAL_PATTERNS below) or a closed 1 minute bar back under the VWAP
  session    session_only: flat before its session ends (the trader's session_only exit 5 minutes before 09:29 /
             15:55 / 19:55, and the day's flatten with the virtual broker's session-edge fill, broker/virtual.py)
  daily cap  the day's P&L at -china_timing_daily_loss_cap (and max_daily_loss, the lower) trips the core's kill
             switch (category daily_loss: clears at the next pre-market start) - no new entries for the day

Shorts (china_timing_short, default OFF; the virtual broker supports shorts: virtual_margin, on by default): the
first_spike_short - a China small cap whose first spike of the session (tox_flags.first_spike: +25 % on 5x volume)
came with no fresh headline (24 h) or on a toxic ticker (toxicity at or over toxicity_threshold), shorted once
within china_timing_short_window_min after the spike, at a limit at the last price, the stop
china_timing_short_stop_pct over the spike high, the cover target china_timing_short_target_pct under the entry,
sized like the longs (halt risk the other way: a squeeze). After the spike: no long (the post-spike lock).
The short side is the core's short trader (broker/short_trader.py) on these rows only; it needs the margin flag.

Logging: every entry line carries entry_type 'china_timing' and a 'china' field (country, sector, industry, the
China reason, the aligned timeframes, the VWAP, the size and why). graduation() is the scorecard's section
(journal.py): n trades, the win rate on its entry filter, the expectancy after slippage, and the bar (n >= 100,
win >= 90 %, positive expectancy) with graduated yes / no.
NOTICE: rules based automation from public market data, not financial advice.
"""
from __future__ import annotations

import datetime
import json
import logging
from pathlib import Path

import pandas as pd

from .strategy import num, px

log = logging.getLogger('osa_sip.broker.china_timing')

CHINA = 'china_timing'              # the row's Model and the entry_type
TFS = ('1m', '5m', '15m', '4h')
SESSION_END_LEAD_MIN = 5
# The 1 minute bearish reversal patterns that count as a confirmed reversal (catalog.py, direction -1): the 2+ bar
# reversals and the rejections; the single bars that need a confirmation (shooting star, hanging man, gravestone
# doji, a long upper shadow) do not count alone
REVERSAL_PATTERNS = frozenset((
    'bear_engulfing', 'dark_cloud_cover', 'tweezer_top', 'bear_kicker', 'bear_counterattack', 'evening_star',
    'evening_doji_star', 'bear_abandoned_baby', 'three_black_crows', 'three_inside_down', 'three_outside_down',
    'abcd_bear_reversal', 'top_reversal', 'vwap_rejection', 'green_to_red', 'resistance_reject', 'ema9_loss'))
# The graduation bar (design rule 11/03): enough trades, a high win rate on the entry filter, positive expectancy
GRAD_MIN_TRADES = 100
GRAD_MIN_WIN_PCT = 90.0


# ---- sizing ----

def effective_dollars(settings) -> float:
    """The position in dollars: min(china_timing_position_dollars, china_timing_daily_loss_cap / gap) - a halt
    that reopens china_timing_gap_pct lower must not lose more than the day's cap (see the module notes)."""
    size = max(0.0, float(getattr(settings, 'china_timing_position_dollars', 1000.0) or 0))
    cap = abs(float(getattr(settings, 'china_timing_daily_loss_cap', 100.0) or 0))
    gap = float(getattr(settings, 'china_timing_gap_pct', 90.0) or 0) / 100
    if cap > 0 and gap > 0:
        size = min(size, cap / gap)
    return round(size, 2)


def sizing_note(settings) -> str:
    """Why the size is what it is (the entry line, the settings script)."""
    want = float(settings.china_timing_position_dollars)
    cap = abs(float(settings.china_timing_daily_loss_cap))
    gap = float(settings.china_timing_gap_pct)
    eff = effective_dollars(settings)
    if eff < want:
        return (f"${eff:,.2f} (halt risk: a {gap:g}% gap on ${want:,.0f} would lose ${want * gap / 100:,.0f}, over the "
                f"${cap:,.0f} daily cap; ${cap:,.0f} / {gap / 100:g} = ${eff:,.2f})")
    return f"${eff:,.2f} (a {gap:g}% gap loses ${eff * gap / 100:,.2f}, within the ${cap:,.0f} daily cap)"


def daily_cap(settings) -> float:
    """The day's loss that kills the core: the lower of china_timing_daily_loss_cap and max_daily_loss."""
    cap = abs(float(settings.china_timing_daily_loss_cap or 0))
    md = abs(float(settings.max_daily_loss or 0))
    return min(x for x in (cap, md) if x > 0) if (cap or md) else 0.0


# ---- the universe ----

_SECTOR: dict = {}


def facts(news_root, ticker: str) -> dict:
    """The ticker's Finviz facts (tox_flags.finviz_facts: Market_Cap, Country, ...) plus Sector and Industry."""
    from .. import tox_flags
    out = dict(tox_flags.finviz_facts(news_root, ticker) or {})
    try:
        from osa_news.facts import Facts
        data = str(Path(news_root).parent)
        if data not in _SECTOR:
            _SECTOR[data] = Facts(data)
        f = _SECTOR[data].get(ticker) or {}
        for k, key in (('sector', 'Sector'), ('industry', 'Industry'), ('company', 'Company')):
            if f.get(k) not in (None, ''):
                out[key] = f[k]
    except Exception:                       # noqa: BLE001 - no sector: logged as ''
        pass
    return out


def china_of(row: dict, fx: dict) -> tuple[str, dict]:
    """('' or the China small cap reason, the row with the facts it lacked)."""
    from .. import tox_flags, toxicity
    full = tox_flags.enrich(row or {}, fx or {}, {})
    return toxicity.china_small_cap(full), full


# ---- the entry gate ----

def vwap(m1: pd.DataFrame | None) -> float | None:
    """The day's VWAP of the 1 minute bars (typical price x volume), None without volume."""
    if m1 is None or len(m1) == 0:
        return None
    day = m1.index[-1].date()
    d = m1[m1.index.date == day]
    v = d['Volume'].astype(float)
    if float(v.sum()) <= 0:
        return None
    tp = (d['High'].astype(float) + d['Low'].astype(float) + d['Close'].astype(float)) / 3
    return float((tp * v).sum() / v.sum())


def aligned(m: dict | None) -> int | None:
    """How many of the 4 grid timeframes are bullish; None when the grid has no answer (na)."""
    if not m or m.get('na'):
        return None
    return sum(1 for tf in TFS if (m.get(tf) or {}).get('l') == 'bull')


def entry_reason(m: dict | None, last, vw, settings) -> str:
    """'' when the long may go in: min aligned timeframes bullish (fail closed) and the last price at or over the
    VWAP; else why not."""
    need = int(settings.china_timing_min_aligned or 0)
    n = aligned(m)
    if need and (n is None or n < need):
        return f"china_timing: {'no grid,' if n is None else n} of 4 timeframes aligned (< {need})"
    if last is None:
        return 'china_timing: no last price'
    if vw is not None and float(last) < vw:
        return f"china_timing: last {float(last):.4g} under the VWAP {vw:.4g}"
    return ''


def session_room(now: datetime.datetime, phase: str | None, settings, session_ends: dict) -> str:
    """'' when a new long can still be sold by its time stop before its session's end, else why not."""
    if not phase or phase not in session_ends:
        return 'china_timing: outside the sessions'
    hh, mm = (int(x) for x in session_ends[phase].split(':'))
    end = datetime.datetime.combine(now.date(), datetime.time(hh, mm))
    room = datetime.timedelta(minutes=float(settings.china_timing_max_hold_min or 0) + SESSION_END_LEAD_MIN)
    if now >= end - room:
        return (f"china_timing: the {phase} session ends at {session_ends[phase]}: no new entry within "
                f"{room.total_seconds() / 60:g} min of it (session only, never carried)")
    return ''


def levels(last: float, settings) -> dict:
    """The marketable buy, the 3 % hard stop (the resting disaster stop china_timing_disaster_extra_pct wider) and
    T1 (all out)."""
    buy = px(float(last) * (1 + float(settings.china_timing_entry_pad_pct or 0) / 100))
    stop_pct = float(settings.china_timing_max_loss_pct) + float(settings.china_timing_disaster_extra_pct or 0)
    stop = px(buy * (1 - stop_pct / 100))
    target = px(buy * (1 + float(settings.china_timing_target_pct) / 100))
    return {'Buy_Start': buy, 'Add_Price': buy, 'Stop_Exit': stop, 'Sell_Target_1': target, 'Sell_Target_2': target,
            'Reward_Risk': round((target - buy) / (buy - stop), 2) if buy > stop else None}


def row(base: dict, ticker: str, last: float, settings, day, phase, info: dict) -> dict:
    """The plan row of a China timing long (Model 'china_timing')."""
    lv = levels(last, settings)
    return {**base, **lv, 'Ticker': ticker, 'Model': CHINA, 'Session_Day': str(day), 'Session_Phase': phase,
            'Day_Trade_Score': 100.0, 'Session_Score': 100.0, 'Direction': 'Bullish', 'Intraday_Trend': 'Bullish',
            'Entry_Style': 'Full size', 'Entry_State': f"China timing: {info.get('aligned')}/4 aligned",
            'Peak_Broken': False, 'Higher_Low': True, 'Intraday_Last': last,
            'Reference_Price': base.get('Reference_Price') or last, 'Close': base.get('Close') or last,
            'China_Info': info}


# ---- the exits ----

def mental_stop(avg_cost: float, last, settings) -> str:
    """'' or why the hard max loss is hit (last at or under the cost less china_timing_max_loss_pct)."""
    if not last or not avg_cost:
        return ''
    floor = avg_cost * (1 - float(settings.china_timing_max_loss_pct) / 100)
    if float(last) <= floor:
        return (f"china_timing hard stop: last {float(last):.4g} at or under {floor:.4g} "
                f"({settings.china_timing_max_loss_pct:g}% under the cost {avg_cost:.4g})")
    return ''


def reversal(m1: pd.DataFrame | None, since: datetime.datetime, items: list) -> str:
    """'' or the first confirmed reversal after the fill: a 1 minute bearish reversal pattern on a bar starting at or
    after the fill's minute (items: patterns.signal.pattern_checks on the closed 1 minute bars), or a closed 1 minute
    bar after the fill closing under the day's VWAP."""
    start = pd.Timestamp(since).floor('min')
    for i in items or []:
        if i.get('tf') != '1m' or i.get('direction') != 'short' or i.get('name') not in REVERSAL_PATTERNS:
            continue
        try:
            t = pd.Timestamp(str(i.get('time')))
            t = t.tz_convert('America/New_York').tz_localize(None) if t.tzinfo is not None else t
        except (TypeError, ValueError):
            continue
        if t >= start:
            return f"china_timing reversal: {i['name']}@1m {t:%H:%M}"
    if m1 is not None and len(m1):
        vw = vwap(m1)
        after = m1[m1.index >= start]
        if vw is not None and len(after) and float(after['Close'].iloc[-1]) < vw:
            return (f"china_timing reversal: 1m close {float(after['Close'].iloc[-1]):.4g} back under the VWAP "
                    f"{vw:.4g} ({after.index[-1]:%H:%M})")
    return ''


def held_minutes(fill_time, now: datetime.datetime) -> float | None:
    try:
        return (now - datetime.datetime.fromisoformat(str(fill_time))).total_seconds() / 60
    except (TypeError, ValueError):
        return None


# ---- the first spike (the post-spike lock and the short) ----

def fresh_headline(news_root, ticker: str, now: datetime.datetime, hours: float = 24.0) -> bool:
    """A headline of the ticker in the news database within `hours` (a halt is not news)."""
    try:
        from ..news_paths import news_tree
        import re
        name = re.sub(r'[^A-Z0-9.\-^]', '_', str(ticker).upper())
        doc = json.loads((news_tree(news_root, 'by_symbol') / f"{name}.json").read_text(encoding='utf-8'))
        now_utc = pd.Timestamp(now).tz_localize('America/New_York').tz_convert('UTC') if pd.Timestamp(now).tzinfo \
            is None else pd.Timestamp(now).tz_convert('UTC')
        for i in doc.get('items') or []:
            if not isinstance(i, dict) or i.get('kind') == 'halt':
                continue
            try:
                t = pd.Timestamp(str(i.get('time')))
                t = t.tz_localize('UTC') if t.tzinfo is None else t.tz_convert('UTC')
            except (TypeError, ValueError):
                continue
            if now_utc - pd.Timedelta(hours=hours) <= t <= now_utc + pd.Timedelta(minutes=5):
                return True
    except Exception:                       # noqa: BLE001 - no database: no headline
        return False
    return False


def spike(m1: pd.DataFrame | None, prev_close=None, adv=None):
    """The time of today's first spike in the closed 1 minute bars (tox_flags.first_spike), or None."""
    from .. import tox_flags
    if m1 is None or len(m1) == 0:
        return None
    day = m1.index[-1].date()
    return tox_flags.first_spike(m1[m1.index.date == day], prev_close, adv)


def spike_kind(fresh: bool, toxicity, settings) -> str:
    """'' or why a spike is a first_spike_short / post-spike lock one: no catalyst (no fresh headline) or toxic."""
    if not fresh:
        return 'no catalyst (no headline in 24 h)'
    try:
        if toxicity is not None and float(toxicity) >= float(settings.toxicity_threshold):
            return f"toxic ({float(toxicity):g} >= {float(settings.toxicity_threshold):g})"
    except (TypeError, ValueError):
        pass
    return ''


def short_row(ticker: str, m1: pd.DataFrame, at, now: datetime.datetime, settings, why: str, info: dict) -> dict | None:
    """The short trader's row of a first_spike_short (Short_Entry at the last close, Stop_Cover over the spike high,
    Cover_Target_1 under the entry, Position_Dollars the halt-risk size), or None outside its window."""
    t = pd.Timestamp(at)
    t = t.tz_convert('America/New_York').tz_localize(None) if t.tzinfo is not None else t
    if pd.Timestamp(now) - t > pd.Timedelta(minutes=float(settings.china_timing_short_window_min or 0)):
        return None
    after = m1[m1.index >= t]
    if after.empty:
        return None
    high = float(after['High'].max())
    last = float(after['Close'].iloc[-1])
    if last >= high:
        return None                         # still at the high: no fade yet
    entry = px(last)
    stop = px(high * (1 + float(settings.china_timing_short_stop_pct) / 100))
    target = px(entry * (1 - float(settings.china_timing_short_target_pct) / 100))
    dollars = float(settings.china_timing_short_dollars or 0) or effective_dollars(settings)
    return {'Ticker': ticker, 'Short_Entry': entry, 'Stop_Cover': stop, 'Cover_Target_1': target,
            'Short_Score': 100.0, 'Position_Dollars': dollars, 'Model': CHINA, 'Spike_At': str(t),
            'Spike_Why': why, 'China_Info': info, 'Close': last}


# ---- the graduation report ----

def graduation(trips: list, min_trades: int = GRAD_MIN_TRADES, min_win_pct: float = GRAD_MIN_WIN_PCT,
               extra_slippage_pct: float = 0.0) -> dict:
    """The core's scorecard section from its closed round trips [{result, net, cost}] of entry_type 'china_timing'
    (the entry filter's trades). Expectancy after slippage: the average net per trade (the virtual fills already pay
    the model's slippage) less extra_slippage_pct of the cost on each side. The bar: n >= min_trades, win rate >=
    min_win_pct, expectancy > 0."""
    closed = [t for t in trips if t.get('result') in ('Win', 'Loss')]
    n = len(closed)
    nets = [float(t.get('net') or 0) - 2 * float(t.get('cost') or 0) * extra_slippage_pct / 100 for t in closed]
    wins = sum(1 for x in nets if x > 0)
    win_pct = round(100.0 * wins / n, 1) if n else None
    exp = round(sum(nets) / n, 2) if n else None
    avg_w = round(sum(x for x in nets if x > 0) / wins, 2) if wins else None
    avg_l = round(sum(x for x in nets if x <= 0) / (n - wins), 2) if n - wins else None
    checks = {'trades': n >= min_trades, 'win_rate': win_pct is not None and win_pct >= min_win_pct,
              'expectancy': exp is not None and exp > 0}
    return {'core': CHINA, 'entry_type': CHINA, 'trades': n, 'open': len(trips) - n, 'wins': wins,
            'win_pct': win_pct, 'expectancy': exp, 'avg_win': avg_w, 'avg_loss': avg_l,
            'net': round(sum(nets), 2), 'extra_slippage_pct': extra_slippage_pct,
            'bar': {'min_trades': min_trades, 'min_win_pct': min_win_pct, 'expectancy': '> 0'},
            'checks': checks, 'graduated': 'yes' if all(checks.values()) else 'no'}


def graduation_text(g: dict) -> str:
    return (f"china_timing graduation: n {g['trades']} (>= {g['bar']['min_trades']}), win "
            f"{'-' if g['win_pct'] is None else g['win_pct']}% (>= {g['bar']['min_win_pct']:g}%), expectancy "
            f"{'-' if g['expectancy'] is None else '$' + format(g['expectancy'], ',.2f')} after slippage (> 0): "
            f"graduated: {g['graduated']}")
