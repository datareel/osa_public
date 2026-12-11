# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP trader's short side (design rule 2026-10-30): trades a core's short day trade list (shorts.py,
sip_daytrade_short_top10[_<phase>].csv) beside the long trader, with its own ledger
(trading/<api>/<mode>/<day>_short.jsonl, every line side "short"), so the long trader, its ledger and its
reports stay exactly as they were. It runs after the long cycle and at the flatten, only with the trade setting
allow_short (default false).

Gates, all in code (short_gate):
  - allow_short is true
  - the broker reports a MARGIN account (a cash account is long only; an unknown or unreadable type refuses);
    the virtual account reports its margin flag
  - live: the pattern day trader rule - with account equity under $25,000, no new short entry once the account
    made 3 day trades in the last 5 business days (both sides counted, from the ledgers)
  - the long trader's kill switch
Each refusal is logged once a day ('short_gate' ledger line).

Orders (client ids end in an s-leg so they never collide with the long side's):
  entry        a SHORT limit at Short_Entry, sized by max_position_dollars (x short_size_factor, x ext_size_factor
               in extended hours) and max_risk_per_trade over (Stop_Cover - Short_Entry); at most
               short_max_positions shorts; entries only inside the session's entry window
  exits        regular session: an OCO pair, a BUY limit at Cover_Target_1 and a BUY STOP_LOSS at Stop_Cover;
               pre-market / after hours: a BUY limit (session ALL) at Cover_Target_1 and a WATCHED stop - once the
               last price is at or over Stop_Cover the target is cancelled and a BUY limit goes in
               ext_stop_slippage_pct over the last price
  flatten      at the day's flatten time every short is covered (MARKET in the regular session, else a limit
               ext_flatten_slippage_pct over the last price) and working short orders are cancelled
NOTICE: rules based automation from public market data, not financial advice.
"""

from __future__ import annotations

import datetime
import json
import logging
from pathlib import Path

import pandas as pd

from . import order_guard, risk
from .base import BrokerError
from .ledger import Ledger
from .planner import OrderIntent, client_order_id
from .strategy import px

log = logging.getLogger('osa_sip.broker.short')

SIDE = 'short'
WORKING = ('PLACED', 'SUBMITTED', 'PENDING', 'PARTIAL_FILLED')
PDT_EQUITY = 25000.0
PDT_MAX_DAY_TRADES = 3              # day trades allowed in 5 business days under PDT_EQUITY


def short_ledger_file(tpaths, mode: str, day) -> Path:
    return tpaths.mode_dir(mode) / f"{day:%Y-%m-%d}_short.jsonl"


def read_list(tpaths, phase: str | None) -> list[dict]:
    """The session's short list (else the blended one), best first; [] when there is none."""
    reports = tpaths.data_dir / 'screeners' / 'sip' / 'reports'
    for name in ([f'sip_daytrade_short_top10_{phase}.csv'] if phase else []) + ['sip_daytrade_short_top10.csv']:
        path = reports / name
        if path.exists():
            try:
                frame = pd.read_csv(path)
            except (OSError, ValueError):
                continue
            return frame.to_dict(orient='records')
    return []


def day_trades(tpaths, mode: str, today: datetime.date, days: int = 5) -> int:
    """Day trades (a ticker bought and sold, or shorted and covered, the same day) in the last `days` business
    days, both sides, from the ledgers."""
    count, day, seen = 0, today, 0
    manual = _manual_fills_by_day(tpaths, mode)
    while seen < days:
        if day.weekday() < 5:
            seen += 1
            count += sum(1 for s in manual.get(str(day), {}).values() if len(s) >= 2)
            for path in (tpaths.ledger_file(mode, day), short_ledger_file(tpaths, mode, day)):
                if not path.exists():
                    continue
                placed, sides = {}, {}
                for line in path.read_text().splitlines():
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if r.get('event') == 'placed':
                        placed[r['intent']['client_order_id']] = r['intent']
                    elif r.get('event') == 'status' and r.get('status') == 'FILLED' and r.get('client_order_id') in placed:
                        it = placed[r['client_order_id']]
                        sides.setdefault(it['ticker'], set()).add(it['side'])
                count += sum(1 for s in sides.values() if len(s) >= 2)
        day -= datetime.timedelta(days=1)
    return count


def _manual_fills_by_day(tpaths, mode: str) -> dict:
    """{day: {ticker: sides filled}} of the manual tickets (manual.py's ledger, every day in one file): the owner's
    own day trades count toward the pattern day trader rule too."""
    path = tpaths.mode_dir(mode) / 'manual' / 'manual.jsonl'
    out = {}
    if not path.exists():
        return out
    placed = {}
    for line in path.read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get('event') == 'placed' and isinstance(r.get('intent'), dict):
            placed[r['intent'].get('client_order_id')] = r['intent']
        elif r.get('event') == 'status' and r.get('status') == 'FILLED' and r.get('client_order_id') in placed:
            it = placed[r['client_order_id']]
            out.setdefault(str(r.get('time', ''))[:10], {}).setdefault(it['ticker'], set()).add(it['side'])
    return out


def short_gate(settings, broker, mode: str, tpaths, day: datetime.date, kill=None, manual: bool = False) -> str:
    """'' when a new short sale may go in now, else why not: allow_short, a MARGIN account, the kill switch and
    on live the pattern day trader rule. The short trader's gate, and the manual tickets' (manual.py: a manual
    short takes allow_short only, never the China timing core's switch)."""
    s = settings
    china = getattr(s, 'china_timing_mode', False) and getattr(s, 'china_timing_short', False)
    if not getattr(s, 'allow_short', False) and (manual or not china):
        return 'allow_short is off'
    try:
        kind = broker.account_type() if hasattr(broker, 'account_type') else None
    except BrokerError as error:
        kind = None
        log.warning("account type unreadable: %s", error)
    if kind != 'MARGIN':
        return f"the account is {kind or 'of an unknown type'}: a cash account trades long only"
    if kill is not None and kill.tripped():
        return f"kill switch: {kill.reason()}"
    if mode == 'live':
        try:
            cash = broker.cash_balances()
            equity = float(cash.get('cash_balance') or cash.get('settled') or 0)
        except BrokerError:
            equity = 0.0
        if equity < PDT_EQUITY:
            trades = day_trades(tpaths, mode, day)
            if trades >= PDT_MAX_DAY_TRADES:
                return (f"pattern day trader rule: {trades} day trades in 5 business days with equity "
                        f"{equity:,.0f} under {PDT_EQUITY:,.0f}")
    return ''


class ShortTrader:
    def __init__(self, mode: str, settings, tpaths, broker, clock, kill=None, bars_loader=None, extra_rows=None):
        self.mode, self.settings, self.paths, self.broker = mode, settings, tpaths, broker
        # the China timing core (china_timing_short): its first_spike_short rows, in place of the short list
        self.extra_rows = list(extra_rows or [])
        self.now = clock()
        self.day = self.now.date()
        self.phase = risk.session_of(self.now)
        self.kill = kill
        self.bars_loader = bars_loader
        self.ledger = Ledger(short_ledger_file(tpaths, mode, self.day), clock=clock)
        # the same mode counter as the long trader (order_guard.py): one cap for every order of the account
        self.order_rate = order_guard.OrderRate(tpaths.mode_dir(mode), settings, mode, clock)

    # ---- state from the short ledger ----

    def orders(self) -> dict:
        out = {}
        for r in self.ledger.records:
            if r['event'] == 'placed':
                out[r['intent']['client_order_id']] = dict(r['intent'], status='PLACED', filled_qty=0.0)
            elif r['event'] == 'status' and r.get('client_order_id') in out:
                o = out[r['client_order_id']]
                o.update(status=r.get('status', o['status']), filled_qty=float(r.get('filled_qty') or 0),
                         filled_price=r.get('filled_price'))
        return out

    def shorts(self, orders=None) -> dict:
        """{ticker: shares short now} from the fills."""
        held = {}
        for o in (orders or self.orders()).values():
            q = o.get('filled_qty') or 0
            if q:
                held[o['ticker']] = held.get(o['ticker'], 0) + (q if o['side'] == 'SHORT' else -q if o['side'] == 'BUY' else 0)
        return {t: int(q) for t, q in held.items() if q > 0}

    # ---- gates ----

    def gate(self) -> str:
        """'' when new short entries may go in now, else why not (short_gate)."""
        return short_gate(self.settings, self.broker, self.mode, self.paths, self.day, self.kill)

    def _log_gate(self, why: str) -> None:
        last = next((r for r in reversed(self.ledger.records) if r['event'] == 'short_gate'), None)
        if (last or {}).get('why') != why:
            self.ledger.append('short_gate', why=why, side=SIDE)
            if why:
                log.info("short entries: %s", why)

    # ---- the cycle ----

    def _last(self, ticker: str, row: dict | None = None) -> float | None:
        if self.bars_loader is not None:
            try:
                bars = self.bars_loader(ticker)
                if bars is not None and not bars.empty:
                    return float(bars['Close'].iloc[-1])
            except Exception:       # noqa: BLE001
                pass
        v = (row or {}).get('Close')
        return float(v) if v == v and v is not None else None

    def _guard(self, kind: str, n: int, reducing: bool, ticker: str) -> bool:
        """The order-rate cap before a short order (order_guard.py): True when refused (kill switch tripped)."""
        why = self.order_rate.admit(kind, n, reducing)
        if why:
            self.ledger.append('order_guard', ticker=ticker, action=kind, reason=why, trip=True, side=SIDE)
            log.error("ORDER GUARD short %s %s: %s: not sent", ticker, kind, why)
            order_guard.trip_kill(self.kill, why, self.mode, self.now)
        return bool(why)

    def _place(self, intents: list, combo: str | None = None) -> None:
        if self._guard('place', len(intents), all(i.side == 'BUY' for i in intents), intents[0].ticker):
            return                              # a buy to cover is the risk-reducing side of a short
        try:
            res = self.broker.place([i.to_webull() for i in intents], combo)
            for i in intents:
                self.ledger.append('placed', intent=i.record(), order_id=(res or {}).get('order_id'), side=SIDE)
        except BrokerError as error:
            for i in intents:
                self.ledger.append('refused', ticker=i.ticker, client_order_id=i.client_order_id, reason=str(error),
                                   code=error.code, side=SIDE)

    def _sync(self, orders: dict) -> None:
        for cid, o in orders.items():
            if o['status'] not in WORKING:
                continue
            try:
                d = self.broker.order(cid)
            except BrokerError as error:
                log.warning("short order %s: %s", cid, error)
                continue
            if d and (d.get('status') != o['status'] or (d.get('filled_qty') or 0) != (o.get('filled_qty') or 0)):
                self.ledger.append('status', client_order_id=cid, ticker=o['ticker'], side=SIDE, **d)

    def _window(self) -> bool:
        win = risk.entry_window(self.settings, self.phase)
        return bool(win) and risk.in_window(self.now, *win)

    def cycle(self) -> str:
        if self.now.weekday() >= 5:
            return 'short: weekend'
        orders = self.orders()
        self._sync(orders)
        orders = self.orders()
        listed = self.extra_rows if getattr(self.settings, 'china_timing_mode', False) else \
            read_list(self.paths, self.phase)
        rows = {str(r.get('Ticker')).upper(): r for r in listed}
        held = self.shorts(orders)
        self._manage_exits(orders, held, rows)
        why = self.gate()
        self._log_gate(why)
        if why or not self._window():
            return f"short: {len(held)} held; {'no entries: ' + why if why else 'outside the entry window'}"
        entered = {o['ticker'] for o in orders.values() if o.get('purpose') == 'entry'}
        working = {o['ticker'] for o in orders.values() if o.get('purpose') == 'entry' and o['status'] in WORKING}
        slots = int(getattr(self.settings, 'short_max_positions', 3)) - len(set(held) | working)
        placed = []
        from .news_gate import NewsGate
        gate = NewsGate(self.paths.data_dir, self.settings, self.now.astimezone())
        for t, r in rows.items():
            if slots <= 0:
                break
            if t in entered or float(r.get('Short_Score') or 0) < getattr(self.settings, 'short_min_score', 40.0):
                continue
            try:
                why = gate.reason(t, 'short', self.phase)
            except Exception as error:      # noqa: BLE001 - fail open: bad news data never blocks a cycle
                log.warning("%s: news gate failed (%s): treated as no news", t, error)
                why = ''
            if why:                         # fresh up news (or no down news in a news-only session)
                if not any(x.get('event') == 'refused' and x.get('ticker') == t and x.get('reason') == why
                           for x in self.ledger.records):
                    self.ledger.append('refused', ticker=t, reason=why, side=SIDE)
                continue
            r = self._trap_row(t, r)
            intent = self._entry(t, r)
            if intent:
                self.ledger.append('short_levels', ticker=t, Short_Entry=r.get('Short_Entry'),
                                   Stop_Cover=r.get('Stop_Cover'), Cover_Target_1=r.get('Cover_Target_1'), side=SIDE,
                                   **({'model': r['Model'], 'entry_type': 'trap_short', 'trap_level': r.get('Trap_Level')}
                                      if r.get('Model') == 'trap_short' else
                                      {'model': r['Model'], 'entry_type': 'china_timing_short',
                                       'spike_at': r.get('Spike_At'), 'spike_why': r.get('Spike_Why'),
                                       'china': r.get('China_Info')} if r.get('Model') else {}))
                self._place([intent])
                placed.append(t)
                slots -= 1
        return f"short: {len(held)} held, entries {', '.join(placed) or 'none'}"

    def _trap_row(self, ticker: str, row: dict) -> dict:
        """short_trap 'on' (settings.py, 11/24): the row with the trap short's levels when its session high break
        failed (runner.failed_breakout), else the row as it is. Never raises."""
        if getattr(self.settings, 'short_trap', 'off') != 'on' or self.phase != 'regular' or self.bars_loader is None:
            return row
        try:
            from . import plan_rules, runner
            full = plan_rules.bars_to(self.bars_loader(ticker), self.now)
            today = full[full.index.date == self.now.date()]
            read, why = runner.failed_breakout(runner.phase_bars(today, self.phase))
            if why:
                return row
            return {**row, **runner.trap_short_levels(read, self.settings)}
        except Exception as error:      # noqa: BLE001
            log.debug("%s: trap short: %s", ticker, error)
            return row

    def _entry(self, ticker: str, row: dict) -> OrderIntent | None:
        s = self.settings
        entry, stop = float(row.get('Short_Entry') or 0), float(row.get('Stop_Cover') or 0)
        last = self._last(ticker, row)
        if entry <= 0 or stop <= entry or (last is not None and last >= stop):
            return None
        factor = getattr(s, 'short_size_factor', 1.0) * (s.ext_size_factor if self.phase != 'regular' else 1.0)
        qty = int(min(s.max_position_dollars * factor / entry, s.max_risk_per_trade * factor / (stop - entry)))
        if row.get('Position_Dollars'):     # a China timing first_spike_short: its own halt-risk size, no factors
            qty = int(float(row['Position_Dollars']) / entry)
        if qty < 1:
            return None
        return OrderIntent(ticker, 'sb1', 'SHORT', 'LIMIT', qty, client_order_id(self.day, ticker, 'sb1'),
                           limit_price=px(entry), purpose='entry',
                           session='ALL' if self.phase != 'regular' else 'CORE')

    def _manage_exits(self, orders: dict, held: dict, rows: dict) -> None:
        for t, qty in held.items():
            exits = [o for o in orders.values() if o['ticker'] == t and o.get('purpose') == 'exit'
                     and o['status'] in WORKING]
            lv = self._entry_row(orders, t)
            row = lv if lv.get('model') == 'trap_short' else (rows.get(t) or lv)    # a trap short keeps its own levels
            target, stop = float(row.get('Cover_Target_1') or 0), float(row.get('Stop_Cover') or 0)
            n = sum(1 for o in orders.values() if o['ticker'] == t and o.get('purpose') == 'exit') + 1
            # the working exits must match what is short now and the session, as the long side's "resize exits": a
            # pre-market target LIMIT (session ALL, DAY) still working at 9:30 left the short with no stop all day (the
            # OCO pair is only placed when there are no exits), and exits placed for a partial fill never grew with the
            # later fills. Cancel them (not a watched-stop cover in progress); the next cycle re-places them for the
            # shares held (an OCO target + stop pair in the regular session).
            covering = any('xsv' in o['client_order_id'] for o in exits)
            covered = sum(float(o['quantity']) - (float(o['filled_qty']) if o.get('filled_qty') else 0)
                          for o in exits if o.get('order_type') == 'LIMIT')
            has_stop = any(o.get('order_type') == 'STOP_LOSS' for o in exits)
            regular = self.phase == 'regular'
            last = None if regular else self._last(t, row)
            breached = not regular and last is not None and bool(stop) and last >= stop   # outside 9:30-16:00 the watched stop goes first
            can_replace = bool(target) and (not regular or bool(stop))     # what the branches below would place
            if exits and not covering and not breached and can_replace and (covered != float(qty) or has_stop != regular):
                for o in exits:
                    self._cancel(o)
                self.ledger.append('short_exits_resize', ticker=t, shares=qty, covered=covered, phase=self.phase,
                                   side=SIDE)
                continue
            if regular:
                if not exits and target and stop:
                    combo = client_order_id(self.day, t, f"sx{n}")
                    self._place([OrderIntent(t, f"sx{n}t", 'BUY', 'LIMIT', qty, client_order_id(self.day, t, f"sx{n}t"),
                                             limit_price=px(target), combo_type='OCO', combo_id=combo, purpose='exit'),
                                 OrderIntent(t, f"sx{n}s", 'BUY', 'STOP_LOSS', qty, client_order_id(self.day, t, f"sx{n}s"),
                                             stop_price=px(stop), combo_type='OCO', combo_id=combo, purpose='exit')],
                                combo)
                continue
            if breached:                                            # the watched stop: cover now
                for o in exits:
                    if 'xsv' not in o['client_order_id']:
                        self._cancel(o)
                if not any('xsv' in o['client_order_id'] for o in exits):
                    price = px(last * (1 + self.settings.ext_stop_slippage_pct / 100))
                    self._place([OrderIntent(t, f"xsv{n}", 'BUY', 'LIMIT', qty, client_order_id(self.day, t, f"xsv{n}"),
                                             limit_price=price, purpose='exit', session='ALL')])
                    self.ledger.append('short_stop', ticker=t, last=last, stop=stop, side=SIDE)
            elif not exits and target:
                self._place([OrderIntent(t, f"sx{n}t", 'BUY', 'LIMIT', qty, client_order_id(self.day, t, f"sx{n}t"),
                                         limit_price=px(target), purpose='exit', session='ALL')])

    def _entry_row(self, orders: dict, ticker: str) -> dict:
        """The levels a short was entered with (from its entry's ledger line), when the list moved on."""
        for r in reversed(self.ledger.records):
            if r['event'] == 'short_levels' and r.get('ticker') == ticker:
                return r
        return {}

    def _cancel(self, o: dict) -> None:
        if self._guard('cancel', 1, True, o.get('ticker', '')):
            return
        try:
            self.broker.cancel(o['client_order_id'])
            self.ledger.append('cancel_requested', client_order_id=o['client_order_id'], ticker=o['ticker'], side=SIDE)
        except BrokerError as error:
            log.warning("short cancel %s: %s", o['client_order_id'], error)

    def flatten(self, reason: str = 'end of day') -> str:
        orders = self.orders()
        self._sync(orders)
        orders = self.orders()
        for o in orders.values():
            if o['status'] in WORKING:
                self._cancel(o)
        held = self.shorts(orders)
        for t, qty in held.items():
            leg = f"sflv{sum(1 for o in orders.values() if o['ticker'] == t) + 1}"
            if self.phase == 'regular':
                intent = OrderIntent(t, leg, 'BUY', 'MARKET', qty, client_order_id(self.day, t, leg), purpose='flatten')
            else:
                last = self._last(t) or 0
                if last <= 0:           # no price outside the regular session: never a BUY LIMIT at 0 (PROD 11/20)
                    log.error("%s: no price for the short flatten outside the regular session: not covered now", t)
                    continue
                intent = OrderIntent(t, leg, 'BUY', 'LIMIT', qty, client_order_id(self.day, t, leg),
                                     limit_price=px(last * (1 + self.settings.ext_flatten_slippage_pct / 100)),
                                     purpose='flatten', session='ALL')
            self._place([intent])
        self.ledger.append('flattened', reason=reason, covered=held, side=SIDE)
        return f"short flatten: covering {', '.join(f'{t} {q}' for t, q in held.items()) or 'nothing'}"
