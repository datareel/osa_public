# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The live price a manual ticket is checked against (A464; the manual trade window and `osa order`). Twin of the
live_price part of cpp/src/gui/manual_check.{h,cpp}: files only, no broker and no fetch. The engine's ticket notes
(ticket_notes, stock_halted) are not in the twin."""
import json
import math
import os
import re
from dataclasses import dataclass

from osa.calendar import market as cal
from osa.report.last_prices import last_bar_prices


@dataclass
class LivePrice:
    price: float = 0.0   # 0: none known today
    t: int = 0           # when it was good (a minute bar: its end)
    source: str = ""     # "price feed" | "quotes" | "the core's last bar"


def _tail(path, span):
    """the last `span` bytes of a file from the first whole line, without a last line still being written"""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = size - span if size > span else 0
            f.seek(start)
            b = f.read(size - start)
    except OSError:
        return ""
    end = b.rfind(b"\n")
    b = b[:end + 1] if end >= 0 else b""
    if start > 0:
        b = b[b.find(b"\n") + 1:]
    return b.decode("utf-8", "replace")


def _newest_first(text):
    """the lines of a text that ends with a newline, newest first"""
    return reversed(text.split("\n")[:-1]) if text else []


def _atof(s):
    m = re.match(r"[ \t\n\v\f\r]*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)", s)
    return float(m.group(1)) if m else 0.0


def _isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def live_price(data, osa_data, core, symbol, now):
    """The newest price of a stock today: the price feed's bars (<osa data>/market/feed/<day>/bars.jsonl), the quote
    poller (<osa data>/screeners/sip/quotes/<day>.csv) or the core's own last bar, whichever is latest."""
    out = LivePrice()
    if not symbol:
        return out
    day = cal.iso(cal.to_et(now).date)

    def take(p, t, source):
        nonlocal out
        if p > 0 and math.isfinite(p) and t > out.t and t <= now + 60:
            out = LivePrice(p, t, source)

    own = last_bar_prices(os.path.join(data, "cores", core, day), [symbol])
    if symbol in own:
        take(own[symbol].price, own[symbol].t + 60, "the core's last bar")
    if not osa_data:
        return out
    key = '"s": "' + symbol + '"'
    for line in _newest_first(_tail(os.path.join(osa_data, "market", "feed", day, "bars.jsonl"), 1 << 20)):
        if key not in line or '"k": "m"' not in line:
            continue
        try:
            j = json.loads(line)
        except ValueError:
            continue
        if not isinstance(j, dict) or not _isnum(j.get("c")) or not _isnum(j.get("ts")):
            continue
        # the bar is 5 minutes long and still growing until then: its price is as old as now at most
        take(float(j["c"]), min(int(j["ts"]) + 300, now), "price feed")
        break
    for line in _newest_first(_tail(os.path.join(osa_data, "screeners", "sip", "quotes", day + ".csv"), 1 << 18)):
        a = line.find(",")
        b = line.find(",", a + 1) if a >= 0 else -1
        if b < 0 or line[a + 1:b] != symbol:
            continue
        d = cal.parse_date(line[:10])
        m = re.match(r"[ \t]*([+-]?\d+):[ \t]*([+-]?\d+):[ \t]*([+-]?\d+)", line[11:])
        if a < 19 or d is None or m is None:
            continue
        h, mi, s = (int(x) for x in m.groups())
        take(_atof(line[b + 1:]), cal.from_et(d, h * 60 + mi, s), "quotes")
        break
    return out
