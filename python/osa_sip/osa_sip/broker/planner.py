# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Day trade rows + strategy -> order intents (Webull stock order requests). Pure functions, no I/O."""

from __future__ import annotations

import dataclasses

import hashlib
import math
import re
from dataclasses import asdict, dataclass

from . import strategy
from .strategy import px, num

MAX_CLIENT_ID = 32      # Webull client_order_id limit


@dataclass
class OrderIntent:
    """One Webull order the trader wants to place, with the bookkeeping the ledger needs."""
    ticker: str
    leg: str                    # b1 b2 b3 (buy chunks), x1t x1s x2t x2s (exit target / stop), fl (flatten)
    side: str                   # BUY / SELL
    order_type: str             # LIMIT / STOP_LOSS / MARKET
    quantity: int
    client_order_id: str
    limit_price: float | None = None
    stop_price: float | None = None
    combo_type: str = 'NORMAL'  # NORMAL, or OCO for an exit target + stop pair
    combo_id: str = ''          # client_combo_order_id of an OCO pair
    purpose: str = 'entry'      # entry / exit / flatten
    session: str = 'CORE'       # support_trading_session: CORE (9:30-16:00) or ALL (pre-market + after hours too)

    def to_webull(self) -> dict:
        """The new_orders[] item of a Webull place / preview request."""
        order = {'client_order_id': self.client_order_id, 'combo_type': self.combo_type,
                 'symbol': self.ticker, 'instrument_type': 'EQUITY', 'market': 'US',
                 'order_type': self.order_type, 'side': self.side, 'quantity': str(int(self.quantity)),
                 'entrust_type': 'QTY', 'time_in_force': 'DAY', 'support_trading_session': self.session}
        if self.limit_price is not None:
            order['limit_price'] = price_text(self.limit_price)
        if self.stop_price is not None:
            order['stop_price'] = price_text(self.stop_price)
        return order

    def record(self) -> dict:
        return asdict(self)


def price_text(price: float) -> str:
    """An order price as the broker takes it: 2 decimals, 4 under $1 (px rounds a sub-dollar price to 4)."""
    return f"{price:.4f}" if price < 1 else f"{price:.2f}"


def client_order_id(day, ticker: str, leg: str) -> str:
    """'osa' + yymmdd + ticker + leg: the same order always gets the same id, so a re-run can't duplicate it."""
    clean = re.sub(r'[^A-Z0-9]', '', ticker.upper())
    cid = f"osa{day:%y%m%d}{clean}{leg}"
    if len(cid) > MAX_CLIENT_ID:
        digest = hashlib.sha1(cid.encode()).hexdigest()
        cid = f"osa{day:%y%m%d}{digest}"[:MAX_CLIENT_ID]
    return cid


NEWS_UP = ('explode', 'up_lot')


def news_pick(row: dict) -> bool:
    """A news hot pick (python/osa_news): explode / up_lot news after the instant check."""
    return str(row.get('News_Hot_Rating') or '').strip() in NEWS_UP


def hot_pick(row: dict) -> bool:
    """A hot pick of the list (osa_sip/picks.py): the row's Pick_Source."""
    v = row.get('Pick_Source')
    return isinstance(v, str) and v.strip() not in ('', 'nan')


def pick_size_factor(row: dict, settings) -> float:
    """A hot pick's size factor for its entry: its Pick_Size_Factor, at least 0.1, never above
    settings.pick_size_factor_max (default 1); 1 for a row that is not a pick."""
    if not hot_pick(row):
        return 1.0
    f = num(row.get('Pick_Size_Factor'))
    if f is None or f <= 0:
        return 1.0
    cap = max(0.1, float(getattr(settings, 'pick_size_factor_max', 1.0) or 1.0))
    return max(0.1, min(f, cap))


def eligible(row: dict, settings) -> str:
    """'' when the pick may be traded, else the reason it is skipped."""
    ticker = str(row.get('Ticker', '')).upper()
    score = num(row.get('Day_Trade_Score')) or 0
    price = num(row.get('Reference_Price')) or num(row.get('Close'))
    if ticker in settings.symbol_denylist:
        return 'on the deny list'
    from .. import etf_policy                       # second guard: only the fast 3x ETFs are day traded
    why = etf_policy.trader_exclusion(row, refuse_unnamed=bool(getattr(settings, 'etf_unnamed_refuse', None)))
    if why:
        return why
    news = news_pick(row)
    if getattr(settings, 'news_only', False) and not news:
        return 'news_only: no explode / up_lot news'
    session = row.get('Session_Phase') in ('pre', 'post')
    floor = settings.ext_min_session_score if session else settings.min_day_trade_score
    if news and getattr(settings, 'news_min_score', 0) > 0:
        floor = min(floor, settings.news_min_score)
    if hot_pick(row):                               # a hot pick: its own floor (its list spot passed the gate)
        floor = min(floor, getattr(settings, 'pick_min_score', 0.0))
    if score < floor:
        return f"{'session' if session else 'day trade'} score {score:.0f} under {floor:.0f}"
    # news picks and runners trade down to news_min_price (4 decimal prices under $1); the rest from min_price
    low = settings.min_price
    if news or row.get('Runner_Gain_Pct') not in (None, ''):
        low = min(low, getattr(settings, 'news_min_price', low))
    if price is None or not low <= price <= settings.max_price:
        return f"price {price} outside {low}-{settings.max_price}"
    floor_usd = getattr(settings, 'sub1_min_dollar_volume', 0.0) or 0.0
    if floor_usd > 0 and price < 1:
        # the session's shares (the trader fills Session_Volume from its bars; a list row has no volume column):
        # unknown (no bars with volume) is not refused here
        vol = num(row.get('Session_Volume'))
        if vol is None:
            vol = num(row.get('Volume'))
        if vol is not None and vol * price < floor_usd:
            return f"under $1: session $ volume {vol * price:,.0f} under {floor_usd:,.0f}"
    if row.get('Direction') == 'Bearish':
        return 'daily direction is bearish'
    if not strategy.buy_levels(row, strategy.FULL):
        return 'no buy / stop levels'
    if row.get('Entry_State') == 'Below stop' or \
            (row.get('Entry_State') == 'Missed' and getattr(settings, 'missed_entry', 'refuse') != 'half'):
        return f"entry state {row.get('Entry_State')}"      # Missed with missed_entry 'half': a half size buy
    return ''


def position_size(levels: list[float], stop: float, settings, gap_pct: float = 0.0) -> int:
    """Whole shares for the full planned position: risk to the stop and position cost both capped."""
    if not levels or stop is None:
        return 0
    avg = sum(levels) / len(levels)
    if avg <= stop or avg <= 0:
        return 0
    # gap_pct (an extended-hours buy: ext_gap_risk_pct, SIP review 12/07): the risk per share is the stop distance plus
    # that % of the price (no broker stop outside 9:30-16:00; the watched stop sells into a thin book)
    gap = avg * max(0.0, gap_pct) / 100
    shares = max(0, math.floor(min(settings.max_risk_per_trade / (avg - stop + gap), settings.max_position_dollars / avg)))
    lim = share_limit(avg, settings)
    return min(shares, lim) if lim >= 0 else shares


_C_FLOAT = re.compile(r'\s*[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?')
_C_INT = re.compile(r'\s*[+-]?\d+')


def share_limit(avg: float, settings) -> int:
    """The most shares one entry may take at an average buy price `avg`: max_shares and price_qty_tiers; -1 = no share
    limit (the C++ planner::share_limit). price_qty_tiers "PRICE:QTY,...": the most shares at a buy price at or over
    PRICE (the highest PRICE that applies wins); empty: off. Each number is read as C++ std::stod / std::stoll (a
    leading number, the rest ignored; a part without one is skipped)."""
    cap = int(getattr(settings, 'max_shares', 0) or 0)
    shares = cap if cap > 0 else -1
    spec = getattr(settings, 'price_qty_tiers', '') or ''
    if isinstance(spec, str) and spec:
        best_p, best_q = -1.0, -1
        for part in spec.split(','):
            if ':' not in part:
                continue
            ptxt, qtxt = part.split(':', 1)
            mp, mq = _C_FLOAT.match(ptxt), _C_INT.match(qtxt)
            if not mp or not mq:
                continue
            p, q = float(mp.group()), int(mq.group())
            if avg >= p and p > best_p:
                best_p, best_q = p, q
        if best_q >= 0:
            shares = best_q if shares < 0 else min(shares, best_q)
    return shares


def boost_intents(intents: list, factor: float, settings, stop, gap_pct: float = 0.0, fits=None) -> list:
    """The similar-setups gate's boost (similar_setups 'gate', a win rate at or over similar_boost_win_rate; release
    gate decision 3, a line-for-line twin of the C++ planner::boost_intents): every leg times up to `factor` (whole
    shares, rounded down), capped by the same per-entry limits the unboosted size had: the entry's own `settings`
    max_position_dollars, max_risk_per_trade to the `stop` (plus gap_pct of the price, as position_size) and
    max_shares / price_qty_tiers. `fits(intents)` re-runs the entry's cash and position checks (True = it may be
    placed) on the boosted size. A boost that does not fit shrinks to the biggest factor that does; none (no share over
    the unboosted size): the unboosted intents, which already passed every check. Pure but for `fits`."""
    base_q = sum(int(i.quantity) for i in intents)
    cost = sum(int(i.quantity) * (i.limit_price or 0.0) for i in intents)
    lsum = sum((i.limit_price or 0.0) for i in intents)
    cap = float(getattr(settings, 'max_position_dollars', 0) or 0)
    if not intents or base_q <= 0 or cost <= 0 or cap <= 0 or not factor > 1.0:
        return intents
    top = min(factor, cap / cost)
    if not top > 1.0:
        return intents
    risk_cap = float(getattr(settings, 'max_risk_per_trade', 0) or 0)
    lim = share_limit(lsum / len(intents), settings)

    def scaled(f: float) -> list:
        return [dataclasses.replace(i, quantity=math.floor(int(i.quantity) * f)) for i in intents]

    def total(v: list) -> int:
        return sum(i.quantity for i in v)

    def fit(v: list) -> bool:
        c = r = 0.0
        for i in v:
            p = i.limit_price or 0.0
            c += i.quantity * p
            if stop is not None:
                r += i.quantity * max(0.0, p - stop + p * max(0.0, gap_pct) / 100)
        if c > cap + 0.01:
            return False
        if stop is None or r > risk_cap + 0.01:
            return False
        if lim >= 0 and total(v) > lim:
            return False
        return fits is None or bool(fits(v))

    best = scaled(top)
    if total(best) <= base_q:
        return intents
    if fit(best):
        return best
    # shrink to fit: every check only gets easier with fewer shares, so the biggest factor that fits is a bisection
    lo, hi, found = 1.0, top, []
    k = 0
    while k < 40 and hi - lo > 1e-9:
        mid = (lo + hi) / 2
        v = scaled(mid)
        k += 1
        if total(v) <= base_q:          # no share added yet: not a boost, look bigger
            lo = mid
            continue
        if fit(v):
            lo, found = mid, v
        else:
            hi = mid
    return found or intents


def split(total: int, parts: int) -> list[int]:
    """total shares in `parts` chunks, the remainder on the first chunks."""
    base, extra = divmod(int(total), parts)
    return [base + (1 if i < extra else 0) for i in range(parts)]


def invalid_plan(levels: dict, intents=()) -> str:
    """
    The trader's last plan check before a long entry is sent (defense in depth behind the lists' own guard,
    daytrade.plan_problem): '' when 0 < Stop_Exit < Buy_Start < Sell_Target_1 and every BUY limit of the entry
    is over the stop and under Target 1, else the reason. A missing stop, buy or Target 1 is invalid too.
    """
    stop, buy, t1 = (num((levels or {}).get(k)) for k in ('Stop_Exit', 'Buy_Start', 'Sell_Target_1'))
    missing = [k for k, v in (('Stop_Exit', stop), ('Buy_Start', buy), ('Sell_Target_1', t1)) if v is None]
    if missing:
        return 'no ' + ', '.join(missing)
    if stop <= 0:
        return f"stop {stop:g} at or under 0"
    if not stop < buy:
        return f"stop {stop:g} at or above the buy {buy:g}"
    if not buy < t1:
        return f"Target 1 {t1:g} at or under the buy {buy:g}"
    for i in intents:
        lim = num(i.limit_price) if i.side == 'BUY' and i.purpose == 'entry' else None
        if lim is not None and not stop < lim < t1:
            return f"{i.leg} buy {lim:g} not between the stop {stop:g} and Target 1 {t1:g}"
    return ''


def entry_intents(row: dict, mode: str, settings, day, session: str = 'CORE') -> list[OrderIntent]:
    """The buy chunks of an entry mode, sized for the whole position. Empty when nothing fits.
    session 'ALL' for a pre-market / after-hours buy (Webull fills it outside 9:30-16:00 too)."""
    ticker = str(row['Ticker']).upper()
    levels = strategy.buy_levels(row, mode)
    stop = num(row.get('Stop_Exit'))
    total = position_size(levels, stop, settings,
                          float(getattr(settings, 'ext_gap_risk_pct', 0) or 0) if session == 'ALL' else 0.0)
    out = []
    for i, (price, qty) in enumerate(zip(levels, split(total, len(levels))), start=1):
        if qty > 0:
            leg = f"b{i}"
            out.append(OrderIntent(ticker, leg, 'BUY', 'LIMIT', qty, client_order_id(day, ticker, leg),
                                   limit_price=price, session=session))
    return out


def _pairs(shares: int, t1, t2, mode: str, first_frac: float) -> list[tuple]:
    """(leg, shares, target) of the exits. Split: half at Target 1, half at Target 2. Partial (the big gainer exit,
    broker/explosive.py): first_frac at Target 1, the rest at Target 2 (the trailed part's resting cap). Else one."""
    if mode == strategy.SPLIT and shares >= 2 and t2 is not None:
        return [('x1', shares - shares // 2, t1), ('x2', shares // 2, t2)]
    if mode == 'partial' and shares >= 2 and t2 is not None:
        q = max(1, min(shares - 1, int(round(shares * first_frac))))
        return [('x1', q, t1), ('x2', shares - q, t2)]
    return [('x1', shares, t1)]


def exit_intents(ticker: str, shares: int, row: dict, mode: str, day, version: int = 1,
                 stop_price: float | None = None, target_override: float | None = None,
                 first_frac: float = 1 / 3) -> list[OrderIntent]:
    """
    OCO exit pairs for `shares` held: a LIMIT sell at the target and a STOP_LOSS sell at the stop for the
    same shares, so a fill on one cancels the other. Split: two pairs, half at Target 1 and half at
    Target 2 (target1 when under 2 shares). `version` makes new ids when the exits are re-placed.
    """
    t1, t2 = num(row.get('Sell_Target_1')), num(row.get('Sell_Target_2'))
    stop = stop_price if stop_price is not None else num(row.get('Stop_Exit'))
    if shares <= 0 or t1 is None or stop is None:
        return []
    t2 = target_override or t2
    if t2 is not None and px(t2) == px(t1):     # one target (e.g. entry_target_pct): one exit - the broker refused a
        mode = strategy.TARGET1                 # second order at the same price (11/02 INO: the exit fallback sold)
    pairs = _pairs(shares, t1, t2, mode, first_frac)
    out = []
    for name, qty, target in pairs:
        combo = client_order_id(day, ticker, f"{name}v{version}")
        out.append(OrderIntent(ticker, f"{name}t", 'SELL', 'LIMIT', qty,
                               client_order_id(day, ticker, f"{name}v{version}t"), limit_price=px(target),
                               combo_type='OCO', combo_id=combo, purpose='exit'))
        out.append(OrderIntent(ticker, f"{name}s", 'SELL', 'STOP_LOSS', qty,
                               client_order_id(day, ticker, f"{name}v{version}s"), stop_price=px(stop),
                               combo_type='OCO', combo_id=combo, purpose='exit'))
    return out


def drop_runner_cap(intents: list, leg: str, day, version: int) -> list:
    """The runner leg with its cap off (explosive.cap_off): its LIMIT target (<leg>t) is dropped. In the regular
    session its stop (<leg>s) stays as a plain stop order (leg xrs, not OCO) that the trailing stop moves; outside
    9:30-16:00 it has no order at all (the trader watches the stop there)."""
    out = []
    for i in intents:
        if i.leg == leg + 't':
            continue
        if i.leg == leg + 's':
            i = dataclasses.replace(i, leg='xrs', combo_type='NORMAL', combo_id='',
                                    client_order_id=client_order_id(day, i.ticker, f'xrv{version}s'))
        out.append(i)
    return out


def ext_exit_intents(ticker: str, shares: int, row: dict, mode: str, day, version: int = 1,
                     target_override: float | None = None, first_frac: float = 1 / 3) -> list[OrderIntent]:
    """
    Pre-market / after-hours exits: LIMIT sells only (Webull takes no stop or market order outside
    9:30-16:00, and a resting stop would not trigger), session ALL. The stop is watched by the trader
    each cycle instead (stop_out_intent). Same legs as the regular exits' targets (x1t, x2t), so Target 1
    and the split read the same way in both sessions.
    """
    t1, t2 = num(row.get('Sell_Target_1')), num(row.get('Sell_Target_2'))
    if shares <= 0 or t1 is None:
        return []
    t2 = target_override or t2
    if t2 is not None and px(t2) == px(t1):     # one target (e.g. entry_target_pct): one exit - the broker refused a
        mode = strategy.TARGET1                 # second order at the same price (11/02 INO: the exit fallback sold)
    pairs = _pairs(shares, t1, t2, mode, first_frac)
    return [OrderIntent(ticker, f"{name}t", 'SELL', 'LIMIT', qty, client_order_id(day, ticker, f"{name}v{version}t"),
                        limit_price=px(target), purpose='exit', session='ALL') for name, qty, target in pairs]


def stop_out_intent(ticker: str, shares: int, last: float, slippage_pct: float, day, version: int = 1) -> OrderIntent:
    """The watched stop in extended hours: a LIMIT sell slippage_pct under the last price (marketable)."""
    price = px(last * (1 - slippage_pct / 100))
    return OrderIntent(ticker, 'xs', 'SELL', 'LIMIT', int(shares), client_order_id(day, ticker, f"xsv{version}"),
                       limit_price=max(price, 0.0001), purpose='exit', session='ALL')   # a sub-penny last: not 0.01 (over the market)


def flatten_intent(ticker: str, shares: int, day, version: int = 1, last: float | None = None,
                   slippage_pct: float | None = None, limit: float | None = None) -> OrderIntent:
    """Sell everything the trader holds in a ticker (end of day, kill --flatten): a market order in the
    regular session; outside it (no market orders) a LIMIT slippage_pct under the last price, session ALL, or at
    `limit` (the sane price ladder, broker/flatten_price.py)."""
    if limit:
        return OrderIntent(ticker, 'fl', 'SELL', 'LIMIT', int(shares), client_order_id(day, ticker, f"flv{version}"),
                           limit_price=max(px(limit), 0.0001), purpose='flatten', session='ALL')
    if last and slippage_pct is not None:
        return OrderIntent(ticker, 'fl', 'SELL', 'LIMIT', int(shares), client_order_id(day, ticker, f"flv{version}"),
                           limit_price=max(px(last * (1 - slippage_pct / 100)), 0.0001), purpose='flatten',
                           session='ALL')
    return OrderIntent(ticker, 'fl', 'SELL', 'MARKET', int(shares),
                       client_order_id(day, ticker, f"flv{version}"), purpose='flatten')
