# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The basic value types. Prices are integers (1/10000 of a dollar) so a replay gives the same answer bit for bit on
every machine; quantities are whole shares; times are UTC seconds."""
import enum
import math
from dataclasses import dataclass

PX_SCALE = 10000   # Px: price in 1/10000 dollar; Money: dollars x 10000 (Px x shares); Qty: shares; Ts: UTC seconds


def _llround(x):
    """C llround: halves away from zero (x - floor(x) is exact for a double)."""
    a = abs(x)
    f = math.floor(a)
    r = f + 1 if a - f >= 0.5 else f
    return int(r) if x >= 0 else -int(r)


def px(dollars):
    return _llround(dollars * PX_SCALE)


def dollars(v):
    return v / PX_SCALE


def tick_round(p):
    """A price rounded to a valid tick: whole cents at $1 and over, 1/100 cent under."""
    if p >= PX_SCALE:
        return ((p + 50) // 100) * 100
    return p


@dataclass
class Bar:
    """One 1 minute bar (t = the minute's start)."""
    t: int = 0
    o: int = 0
    h: int = 0
    l: int = 0
    c: int = 0
    v: int = 0


class Side(enum.Enum):
    """Buy / Sell: a long position's entry and exits. Short: a sale of borrowed shares (opens a short position);
    Cover: a buy that closes a short position."""
    Buy = "BUY"
    Sell = "SELL"
    Short = "SHORT"
    Cover = "COVER"


def side_name(s):
    return s.value


def side_of(s):
    return {"BUY": Side.Buy, "SHORT": Side.Short, "COVER": Side.Cover}.get(s, Side.Sell)


def buys(s):
    """Buys (Buy, Cover) pay the price; sales (Sell, Short) take it."""
    return s in (Side.Buy, Side.Cover)


class Dir(enum.Enum):
    """The direction of a plan or a position."""
    Long = "long"
    Short = "short"


def dir_name(d):
    return d.value
