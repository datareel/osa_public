# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The core interface. A core is a Strategy; it sees the market and acts ONLY through its StrategyContext (orders go
through the session and its risk gate; it never touches files, brokers or other cores)."""


class MarketBook:
    """The day's bars seen so far, per symbol (the context's read-only market view)."""

    def __init__(self):
        self._bars = {}
        self._last = {}

    def add(self, symbol, b):
        self._bars.setdefault(symbol, []).append(b)
        self._last[symbol] = b.c

    def last(self, symbol):
        return self._last.get(symbol, 0)

    def bars(self, symbol):
        return self._bars.get(symbol, [])

    def lasts(self):
        return self._last


class StrategyContext:
    def __init__(self, session, market, now):
        self._s, self._m, self._now = session, market, now

    def submit(self, o):
        return self._s.submit(o, self._now)

    def cancel(self, oid, why):
        return self._s.cancel(oid, self._now, why)

    def held(self, symbol):
        return self._s.held(symbol)

    def avg_cost(self, symbol):
        p = self._s.day_state().positions.get(symbol)
        return p.avg() if p is not None else 0

    def held_short(self, symbol):
        return self._s.held_short(symbol)

    def avg_short(self, symbol):
        p = self._s.day_state().shorts.get(symbol)
        return p.avg() if p is not None else 0

    def day(self):
        return self._s.day_state()

    def open_orders(self, symbol=""):
        return self._s.open_orders(symbol)

    def order(self, oid):
        return self._s.broker.order(oid)

    def last(self, symbol):
        return self._m.last(symbol)

    def market(self):
        return self._m

    def settings(self):
        return self._s.config().trade

    def config(self):
        return self._s.config()

    def now(self):
        return self._now

    def day_date(self):
        return self._s.day()

    def decide(self, record):
        self._s.decision(record, self._now)

    def flag(self, key, text):
        self._s.flag(key, text)

    def owner(self):
        """A485: the owner's own controls (none until used)."""
        return self._s.owner()

    def halt(self, symbol):
        """A493: its newest trading halt today (None: none known)."""
        return self._s.halt(symbol, self._now)

    def day_folder(self):
        return self._s.folder()

    def options_lean(self, symbol):
        return self._s.options_lean(symbol, self._now)


class Strategy:
    _day_regime = ""

    def name(self):
        raise NotImplementedError

    def wants_daily(self, symbol):
        """A277: the strategy uses a symbol's levels before the day and does not know the symbol yet."""
        return False

    def add_daily(self, symbol, stats):
        pass

    def wants_tech(self, symbol):
        """The technical entry checks (cores/tech_checks.py): the strategy uses a symbol's bars before the day and
        has none for it yet."""
        return False

    def add_tech(self, symbol, bars):
        """bars: a tech_bars/1 file's "bars", given once."""

    def wants_adv20(self, symbol):
        """min_avg_dollar_volume_20d with adv20_source feed_then_store: the strategy has no 20-day dollar volume of
        the symbol yet (the hourly bar store's is asked for)."""
        return False

    def add_adv20(self, symbol, v):
        pass

    def on_list(self, ctx, rows):
        """A258: the whole plan list of a new file version (today's rows), before that version's new rows."""

    def on_news_wake(self, ctx, detail):
        """A250b: a strong news item on the bus, before the minute's bars."""

    def watch(self):
        """The symbols the model needs bars of before it holds or orders them ([]: the plan rows only)."""
        return []

    def set_day_regime(self, r):
        """The day's market regime (regime_name), set by the manager; the trade records carry it. "": not known."""
        self._day_regime = r

    def day_regime(self):
        return self._day_regime

    def on_plan(self, ctx, row):
        pass

    def on_bar(self, ctx, symbol, bar):
        pass

    def on_fill(self, ctx, fill):
        pass

    def on_minute(self, ctx):
        """Once a minute, after the bars and the plan rows."""

    def on_disable(self, ctx):
        """The core was disabled: drop the working entries (held shares keep their stops and targets)."""

    def on_day_end(self, ctx):
        pass

    def status(self):
        return None

    def executor(self):
        return None

    def carry_info(self, symbol):
        return None

    def on_carry_in(self, ctx, carry):
        return False

    def on_carried_exit(self, ctx, carry):
        """A position carried in only to be closed at its next bar or quote: its order is placed already."""
