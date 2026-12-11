# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Safety limits, cash account rules and the kill switch. Pure checks except the kill file itself."""

from __future__ import annotations

import datetime
import json
import math
import os
from pathlib import Path

from .ledger import DayState
from .strategy import px, tick


def hhmm(text: str) -> datetime.time:
    h, m = text.split(':')
    return datetime.time(int(h), int(m))


def in_window(now: datetime.datetime, start: str, end: str) -> bool:
    return hhmm(start) <= now.time() < hhmm(end)


def session_of(now: datetime.datetime) -> str | None:
    """'pre' (4:00-9:30), 'regular' (9:30-16:00), 'post' (16:00-20:00) US Eastern, else None; on an early close
    day (market_calendar.py) regular ends at the early close and post 4 hours later (13:00 / 17:00)."""
    from .. import market_calendar
    return market_calendar.session_of_minute(now.hour * 60 + now.minute, market_calendar.close_minute(now.date()))


def entry_window(settings, phase: str | None) -> tuple[str, str] | None:
    """The new-entry window of a session, or None when that session takes no new entries."""
    if phase == 'regular':
        return settings.entry_start, settings.entry_end
    if settings.extended_hours and phase == 'pre':     # open_bridge: to the open, no 09:25-09:35 hole (P4)
        return settings.pre_entry_start, ('09:30' if getattr(settings, 'open_bridge', False) else settings.pre_entry_end)
    if settings.extended_hours and phase == 'post':
        return settings.post_entry_start, settings.post_entry_end
    return None


def bridge_open(settings, phase: str | None, now: datetime.datetime) -> bool:
    """open_bridge (P4): 9:30 up to entry_start in the regular session, when the trader keeps trading today's
    Pre-market tab rows (extended hours on)."""
    return bool(getattr(settings, 'open_bridge', False) and settings.extended_hours and phase == 'regular'
                and in_window(now, '09:30', settings.entry_start))


def end_times(settings) -> tuple[str, str]:
    """(manage_end, flatten_at) for the day: the after-hours ones when extended hours are on."""
    if settings.extended_hours:
        return settings.ext_manage_end, settings.ext_flatten_at
    return settings.manage_end, settings.flatten_at


def ai_live_entry_refusal(mode: str, ai: bool, core: str, hard_path: str, hard_state: str) -> str:
    """12/11 decision D2 (osa_prod risk.h ai_live_entry_refusal, the same text): an ai_trader core in LIVE trades only
    under the owner's hard limits file. With no file (hard_state "missing") or a file that is not a JSON object
    ("unreadable") every live ENTRY of the core is refused, nothing is clamped; exits, stops, cancels and closing orders
    never come here and still go. Virtual, paper and dry_run never refuse here. '' = the entry may go on to the limits
    check. core: the core's name for the message; hard_path: the file it looked for."""
    if not ai or mode != 'live' or hard_state == 'ok':
        return ''
    what = 'is not a JSON object of limits' if hard_state == 'unreadable' else 'is missing'
    return (f"AI core {core}: live entry refused, the hard limits file {hard_path} {what} (no clamp: every live entry "
            "of an AI core waits for that file; exits, stops and cancels still go). Create it, owner-only, with your own "
            'caps, e.g. {"max_position_dollars": 1000, "max_total_exposure": 5000, "max_open_positions": 5, '
            '"max_orders_per_day": 20, "max_risk_per_trade": 50} (docs/safeguards.md)')


def ai_live_hard_state(path) -> str:
    """'ok' when the hard limits file holds a JSON object, 'unreadable' when it exists but does not, else 'missing'."""
    path = Path(path)
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError, UnicodeDecodeError):
        return 'unreadable' if os.path.exists(path) else 'missing'
    return 'ok' if isinstance(doc, dict) else 'unreadable'


def spendable_cash(state: DayState, settled_cash: float | None) -> float:
    """
    Cash a new buy may use in a cash account: settled cash only, and never today's sale proceeds (T+1
    settlement; spending them and selling before they settle is a good faith violation). The lower of the
    broker's settled cash and the start-of-day settled cash less everything bought or working today.
    """
    start = state.start_cash if state.start_cash is not None else (settled_cash or 0.0)
    from_ledger = start - state.bought_cost() - state.working_buy_cost()
    return max(0.0, min(from_ledger, settled_cash if settled_cash is not None else from_ledger))


def check_entry(intents: list, row: dict, state: DayState, settings, settled_cash: float | None,
                prices: dict, scope=None, reentry: bool = False) -> list[str]:
    """Reasons to refuse a new position (empty means it may be placed). scope(ticker) -> bool: count only that
    book's positions, orders and exposure (broker/news_book.py; None = every ticker, as before); settled cash is
    always the whole account's. reentry: a news play bought again after a sell-out (news_unlimited_trades)."""
    reasons = []
    if not intents:
        return ['position size rounds to 0 shares']
    ticker = intents[0].ticker
    cost = sum(i.quantity * (i.limit_price or 0) for i in intents)
    mine = scope or (lambda t: True)
    if ticker in state.tickers_traded() and not reentry:
        reasons.append('already traded today')
    held = [t for t in state.held() if mine(t)]
    working = {o['ticker'] for o in state.open_orders(purpose='entry') if mine(o['ticker'])}
    placed = state.placed if scope is None else sum(1 for o in state.orders.values() if mine(o['ticker']))
    if len(held) + len(working) >= settings.max_open_positions:
        reasons.append(f"{settings.max_open_positions} positions already open or working")
    if placed + len(intents) > settings.max_orders_per_day:
        reasons.append(f"would pass {settings.max_orders_per_day} orders today")
    if cost > settings.max_position_dollars + 0.01:
        reasons.append(f"cost {cost:.2f} over the {settings.max_position_dollars:.2f} position limit")
    exposure_cap = settings.max_total_exposure
    if state.start_cash is not None:
        exposure_cap = min(exposure_cap, state.start_cash)
    if scope is None:
        exposure = state.exposure(prices)
    else:
        p = prices or {}
        exposure = sum(h.shares * (p.get(t) or h.avg_cost) for t, h in state.held().items() if mine(t)) + \
            sum(((o.get('quantity') or 0) - (o.get('filled_qty') or 0)) * (o.get('limit_price') or 0)
                for o in state.open_orders(purpose='entry') if mine(o['ticker']))
    if exposure + cost > exposure_cap + 0.01:
        reasons.append(f"exposure would pass {exposure_cap:.2f}")
    cash = spendable_cash(state, settled_cash)
    if cost > cash + 0.01:
        reasons.append(f"cost {cost:.2f} over the settled cash available today {cash:.2f}")
    last = prices.get(ticker)
    top = max(i.limit_price or 0 for i in intents)
    if last and top > last * (1 + settings.max_limit_drift_pct / 100):
        reasons.append(f"buy limit {top:.2f} is more than {settings.max_limit_drift_pct}% above the last price {last:.2f}")
    return reasons


# Kill switch categories (the kill file's "category"); which ones reset on their own is AUTO_RESET
INFRA, AUTH, REJECT_STORM, DAILY_LOSS, MISMATCH, MANUAL = (
    'infra', 'auth', 'reject_storm', 'daily_loss', 'position_mismatch', 'manual')
ORDER_CAP = 'order_cap'     # the order-rate cap or the position hard cap (broker/order_guard.py): a runaway
# Cleared at the next pre-market session start (4:00 ET on a weekday); the rest only by `unkill`.
# Live keeps a daily loss trip and an order_cap trip until the owner clears it. Paper's order_cap trip clears at the
# next 4:00 like its other non-live categories (11/11 review); virtual stays the same as paper (test_virtual).
AUTO_RESET = {'live': (INFRA, REJECT_STORM), 'paper': (INFRA, REJECT_STORM, DAILY_LOSS, ORDER_CAP),
              'dry_run': (INFRA, REJECT_STORM, DAILY_LOSS, ORDER_CAP),
              'virtual': (INFRA, REJECT_STORM, DAILY_LOSS, ORDER_CAP)}   # live: an order_cap trip by hand
PREMARKET_START = datetime.time(4, 0)


def auto_trip(state: DayState, settings, prices: dict, positions: dict | None,
              exclude=()) -> tuple[str, str]:
    """(reason, category) the kill switch should trip on its own for now, or ('', ''). exclude: the news book's
    tickers, whose P&L has its own daily loss (broker/news_book.py)."""
    pnl = state.day_pnl(prices)
    if exclude:
        p = prices or {}
        pnl = sum(h.realized + (h.shares * ((p.get(t) or h.avg_cost) - h.avg_cost) if h.shares > 0 else 0)
                  for t, h in state.holdings.items() if t not in exclude)
    if pnl <= -abs(settings.max_daily_loss):
        return f"daily loss {pnl:.2f} reached the {settings.max_daily_loss:.2f} limit", DAILY_LOSS
    if state.error_streak >= settings.max_api_errors:
        return f"{state.error_streak} broker errors in a row", INFRA
    if positions is not None:
        for ticker, h in state.held().items():
            if positions.get(ticker, 0) + 1e-9 < h.shares:
                return (f"position mismatch: the ledger holds {h.shares} {ticker}, the broker shows "
                        f"{positions.get(ticker, 0)}"), MISMATCH
    return '', ''


def auto_trip_reason(state: DayState, settings, prices: dict, positions: dict | None) -> str:
    """Why the kill switch should trip on its own now, or ''."""
    return auto_trip(state, settings, prices, positions)[0]


def next_premarket(now: datetime.datetime) -> datetime.datetime:
    """The next pre-market session start after `now`: 4:00 ET on the next weekday (holidays not known)."""
    day = now.date() if now.time() < PREMARKET_START else now.date() + datetime.timedelta(days=1)
    while day.weekday() >= 5:
        day += datetime.timedelta(days=1)
    return datetime.datetime.combine(day, PREMARKET_START)


def auto_reset_at(category: str, mode: str, now: datetime.datetime) -> datetime.datetime | None:
    """When a trip of this category clears on its own in this mode, or None (manual unkill only)."""
    if category in AUTO_RESET.get(mode, AUTO_RESET['live']):
        return next_premarket(now)
    return None


# ---- single orders: checks before sending, and the broker's refusals ----

def band_pct(settings, extended: bool) -> float:
    return settings.ext_limit_band_pct if extended else settings.limit_band_pct


def check_order(intent, last: float | None, avg_cost: float | None, band: float) -> str:
    """
    Why a LIMIT order must not go out as it is, or ''. A target sell under the average cost, or a limit
    priced through the market by more than `band` % (a sell under / a buy over the last price: the side
    the broker refuses as "too deviated"; a passive target above the market just waits).
    """
    if intent.order_type != 'LIMIT' or not intent.limit_price:
        return ''
    price = intent.limit_price
    half = tick(price) / 2                     # half a price step: $0.005, or $0.00005 under $1
    if intent.purpose == 'exit' and intent.side == 'SELL' and intent.leg.endswith('t') and avg_cost \
            and price < px(avg_cost) - half:
        return f"{intent.ticker} target {price:.2f} is under the average cost {avg_cost:.2f}"
    if last:
        if intent.side == 'SELL' and price < last * (1 - band / 100) - half:
            return f"{intent.ticker} sell limit {price:.2f} is more than {band:g}% under the last price {last:.2f}"
        if intent.side == 'BUY' and price > last * (1 + band / 100) + half:
            return f"{intent.ticker} buy limit {price:.2f} is more than {band:g}% over the last price {last:.2f}"
    return ''


def safe_target(price: float, last: float | None, avg_cost: float | None, band: float) -> float:
    """A target sell limit moved up to the average cost and to no more than `band` % under the last price."""
    # each floor rounded up at its own tick (100 a dollar, 10,000 a dollar under $1): a $0.95 target under a $1.0049
    # average cost gives 1.01, not 1.0049 -> px 1.00 (under the cost)
    def up(v: float) -> float:
        step = 1 / tick(v)
        return math.ceil(round(v * step, 6)) / step

    floor = [price]
    if avg_cost:
        floor.append(up(avg_cost))
    if last:
        floor.append(up(last * (1 - band / 100)))
    return px(max(floor))


def reject_storm(state: DayState, now: datetime.datetime, settings) -> str:
    """Refusals on reject_storm_tickers distinct tickers within reject_storm_minutes: the reason, or ''."""
    since = (now - datetime.timedelta(minutes=settings.reject_storm_minutes)).isoformat(timespec='seconds')
    tickers = sorted({r['ticker'] for r in state.rejects if (r.get('time') or '') >= since and r.get('ticker')})
    if len(tickers) >= settings.reject_storm_tickers:
        return (f"broker refused orders on {len(tickers)} tickers in {settings.reject_storm_minutes} min "
                f"({', '.join(tickers)})")
    return ''


def locked_out(state: DayState, ticker: str, session: str | None) -> bool:
    """The ticker is locked out for this session (too many refusals): no entries, no new exit orders."""
    return state.lockouts.get(ticker) == (session or 'closed')


class KillSwitch:
    """A kill file ($OSA_DATA/trading/KILL_<mode>): while it exists no new orders are placed. It holds
    {reason, category, time, auto_reset_at}: a trip with an auto_reset_at clears at that time (the next
    pre-market start, see AUTO_RESET), the rest only by hand. A file without a category (older ones) is a
    manual trip. `also`: kill files that block too without being this switch's own (the every-mode KILL);
    trip, clear and auto_reset touch only the switch's own file. `off`: why the broker is turned off in its API
    settings ('' when on), which blocks new orders like a kill file and is cleared there, not here."""

    def __init__(self, path: Path, env=None, also=(), off: str = ''):
        self.path = Path(path)
        self.env = env
        self.also = [Path(p) for p in also]
        self.off = off

    def _present(self) -> list:
        return [p for p in [self.path, *self.also] if p.exists()]

    @staticmethod
    def _read(path: Path) -> dict | None:
        try:
            data = json.loads(path.read_text())
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def tripped(self) -> bool:
        env = os.environ if self.env is None else self.env
        return bool(self._present()) or bool(self.off) or env.get('OSA_TRADING_DISABLED', '').strip() not in ('', '0')

    def info(self) -> dict:
        """This switch's own kill file ({} when not tripped); category 'manual' when the file has none."""
        if not self.path.exists():
            return {}
        data = self._read(self.path) or {}
        return {**data, 'category': data.get('category') or MANUAL}

    def reason(self) -> str:
        present = self._present()
        if not present:
            return self.off or ('OSA_TRADING_DISABLED is set' if self.tripped() else '')
        out = [self.off] if self.off else []
        for p in present:
            data = self._read(p)
            if data is None:
                text = 'kill file present'
            else:
                text = f"{data.get('reason', '?')} (at {data.get('time', '?')})"
                if data.get('category'):
                    reset = data.get('auto_reset_at')
                    text += f" [{data['category']}, " + (f"auto reset {reset}]" if reset else "clear by hand]")
            out.append(text if p == self.path else f"{p.name}: {text}")
        return '; '.join(out)

    def trip(self, reason: str, now: datetime.datetime, category: str = MANUAL,
             auto_reset: datetime.datetime | None = None) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text(json.dumps({
                'reason': reason, 'category': category, 'time': now.isoformat(timespec='seconds'),
                'auto_reset_at': auto_reset.isoformat(timespec='seconds') if auto_reset else None}) + '\n')

    def auto_reset(self, now: datetime.datetime) -> str:
        """Clear this switch's own file when its auto_reset_at has come: the reason it held, or ''."""
        data = self._read(self.path) if self.path.exists() else None
        if not data or not data.get('auto_reset_at'):
            return ''
        try:
            due = datetime.datetime.fromisoformat(str(data['auto_reset_at']))
        except ValueError:
            return ''
        if now < due:
            return ''
        return self.clear()

    def clear(self) -> str:
        reason = self.reason() if self.path.exists() else ''
        if self.path.exists():
            self.path.unlink()
        return reason
