# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""halts: a stock's newest trading halt of the day, from the halts osa_prod's news service already keeps
($OSA_PUBLIC_DATA/news/items/<US Eastern day>.jsonl, items of kind "halt"; the engine's store/halts.h, CHANGELOG
A493). Read only, no request. Used by the rules day cores: halt_cancel and halt_wait_min (cores/switches.py)."""
import json
import os
import re
from dataclasses import dataclass

from osa.calendar import market as cal
from osa.core.json_io import append_jsonl, read_jsonl


@dataclass
class Halt:
    halted: int = 0     # 0: no halt known
    resumed: int = 0    # when trading resumes or resumed (0: not said yet; it may be later than now)
    text: str = ""      # the item's title


class HaltSource:
    def get(self, symbol, now):
        """the newest halt of `symbol` known at `now` (halted 0: none)"""
        raise NotImplementedError


def _text(j, k):
    v = j.get(k)
    return v if isinstance(v, str) else ""


_UTC = re.compile(r"\s*([+-]?\d{1,4})-\s*([+-]?\d{1,2})-\s*([+-]?\d{1,2})T\s*([+-]?\d{1,2}):\s*([+-]?\d{1,2}):"
                  r"\s*([+-]?\d{1,2})")
_RESUME = re.compile(r"\s*([+-]?\d{1,2})/\s*([+-]?\d{1,2})/\s*([+-]?\d{1,4})\s+([+-]?\d{1,2}):\s*([+-]?\d{1,2}):"
                     r"\s*([+-]?\d{1,2})")


def utc_of(s):
    """"2026-12-23T14:30:37Z" -> UTC seconds (0: not a time)"""
    m = _UTC.match(s)
    if not m:
        return 0
    y, mo, d, h, mi, se = (int(x) for x in m.groups())
    return cal.days_from_civil(cal.Date(y, mo, d)) * 86400 + h * 3600 + mi * 60 + se


def resume_of(s):
    """"12/23/2026 09:40:37" (US Eastern) -> UTC seconds (0: no time of day: "12/23/2026", or empty)"""
    m = _RESUME.match(s)
    if not m:
        return 0
    mo, d, y, h, mi, se = (int(x) for x in m.groups())
    return cal.from_et(cal.Date(y, mo, d), h * 60 + mi) + se


def key_of(symbol, h):
    return "%s|%d|%d" % (symbol, h.halted, h.resumed)


def parse_halt_item(item):
    """One store line: (symbol, Halt, fetched) or None when it is no halt item. fetched: when the news service got it
    (it is known from then on)"""
    if not isinstance(item, dict) or _text(item, "kind") != "halt":
        return None
    sy = item.get("symbols")
    if not isinstance(sy, list) or not sy or not isinstance(sy[0], str):
        return None
    h = Halt(halted=utc_of(_text(item, "time")), text=_text(item, "title"))
    fetched = utc_of(_text(item, "fetched"))
    ex = item.get("extra")
    h.resumed = resume_of(_text(ex, "resumed")) if isinstance(ex, dict) else 0
    if h.halted > 0 and fetched > 0:
        return sy[0], h, fetched
    return None


class FileHaltSource(HaltSource):
    """The live source. record: the core's inputs.jsonl: the first time a halt is given out, a "halt" record says at
    which minute, so a restart's replay of the day sees it at the same minute."""

    def __init__(self, prod_data, day, record=""):
        self.file = os.path.join(prod_data, "news", "items", cal.iso(day) + ".jsonl")
        self.record = record
        self.offset = 0          # the file is only appended to: whole lines read so far
        self.items = {}          # symbol -> [(Halt, known from)] in file order
        self.given = {}          # symbol|halted|resumed -> the minute it was first given out
        if record:
            recs, _ = read_jsonl(record)
            for r in recs:
                t = r.get("t") if isinstance(r, dict) else None
                if _text(r, "type") == "halt" and isinstance(t, int) and not isinstance(t, bool):
                    self.given[_text(r, "key")] = t

    def _refresh(self):
        try:
            size = os.path.getsize(self.file)
        except OSError:
            return
        if size == self.offset:
            return
        if size < self.offset:   # written again
            self.offset = 0
            self.items = {}
        try:
            with open(self.file, "rb") as fh:
                fh.seek(self.offset)
                data = fh.read(size - self.offset)
        except OSError:
            return
        a = 0
        while True:   # a line still being written waits
            b = data.find(b"\n", a)
            if b < 0:
                break
            line = data[a:b]
            a = b + 1
            if not line or b'"halt"' not in line:
                continue
            try:
                item = json.loads(line.decode("utf-8", errors="replace"))
            except ValueError:
                continue
            got = parse_halt_item(item)
            if got is not None:
                self.items.setdefault(got[0], []).append((got[1], got[2]))
        self.offset += a

    def get(self, symbol, now):
        self._refresh()
        best = Halt()
        for h, frm in self.items.get(symbol, ()):
            if self.given.get(key_of(symbol, h), frm) > now:
                continue
            if h.halted >= best.halted:   # the last line of a halt has its newest state
                best = h
        if best.halted > 0 and self.record:
            k = key_of(symbol, best)
            if k not in self.given:
                self.given[k] = now
                append_jsonl(self.record, {"type": "halt", "symbol": symbol, "key": k, "t": now, "text": best.text})
        return Halt(best.halted, best.resumed, best.text)


class FixedHaltSource(HaltSource):
    """Tests: items symbol -> [(known from, Halt)] in order."""

    def __init__(self, items=None):
        self.items = dict(items or {})

    def get(self, symbol, now):
        h = Halt()
        for frm, x in self.items.get(symbol, ()):
            if frm <= now:
                h = x
        return h
