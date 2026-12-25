# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The Level 2 readings for trading (docs/level2.md), the twin of cpp/src/trading/level2_book.* and the BookRead of
session.h. The engine's depth job writes one line of derived numbers per book read to
$OSA_PUBLIC_DATA/var/level2/<day>.jsonl ({t, time, symbol, book, ratio, near_ratio, spread_pct, full_book,
imbalance, spread, wall_above, wall_below}); this reads them back: the newest read of a symbol at or before a time,
missing when older than a maximum age. The twin has no depth job of its own: it only reads such a file.

12/24, the wanted list: an entry a core refused for "no fresh book" puts its symbol in
$OSA_PUBLIC_DATA/var/level2/wanted_<YYYY-MM-DD>.json ({"schema": "level2_wanted/1", "symbols": {SYM: last epoch}});
the engine's depth job reads the symbols wanted in the last LEVEL2_WANTED_KEEP_SEC right after the held ones. OFF
unless the depth job's setting wanted_list is true: each depth run sets or removes var/level2/wanted_list.on from it,
and the cores write only while that flag is there, so the setting lives in one place."""
import json
import os
from dataclasses import dataclass

from osa.calendar import market as cal
from osa.core.cnum import cround
from osa.core.json_io import append_jsonl, atomic_write, dumps, read_json, read_jsonl

LEVEL2_WANTED_KEEP_SEC = 900


@dataclass
class BookRead:
    known: bool = False
    why: str = ""            # known False: "no book read", "stale: 300 s old", ...
    t: int = 0               # when it was read
    age_sec: int = 0
    ratio: float = 0.0
    near_ratio: float = 0.0
    spread_pct: float = 0.0
    full_book: str = ""
    imbalance: str = ""
    spread: str = ""
    wall_above: bool = False
    wall_below: bool = False


def _r4(v):
    return cround(v * 10000) / 10000


def book_read_json(b):
    if not b.known:
        return {"missing": b.why or "no book read"}
    return {"t": b.t, "age_sec": b.age_sec, "ratio": _r4(b.ratio), "near_ratio": _r4(b.near_ratio),
            "spread_pct": _r4(b.spread_pct), "full_book": b.full_book, "imbalance": b.imbalance, "spread": b.spread,
            "wall_above": b.wall_above, "wall_below": b.wall_below}


def _v(j, k, d):
    x = j.get(k, d)
    if isinstance(d, bool):
        return x if isinstance(x, bool) else d
    if isinstance(d, str):
        return x if isinstance(x, str) else d
    if isinstance(d, int):
        return int(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else d
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else d


def book_read_from_json(j):
    if not isinstance(j, dict) or "missing" in j:
        return BookRead(why=_v(j, "missing", "no book read") if isinstance(j, dict) else "no book read")
    return BookRead(True, "", _v(j, "t", 0), _v(j, "age_sec", 0), _v(j, "ratio", 0.0), _v(j, "near_ratio", 0.0),
                    _v(j, "spread_pct", 0.0), _v(j, "full_book", "unknown"), _v(j, "imbalance", "unknown"),
                    _v(j, "spread", "unknown"), _v(j, "wall_above", False), _v(j, "wall_below", False))


def level2_day_path(prod_data, day):
    return os.path.join(prod_data, "var", "level2", cal.iso(day) + ".jsonl")


def level2_labeled_path(prod_data, day):
    return os.path.join(prod_data, "var", "level2", cal.iso(day) + ".labeled.jsonl")


def level2_wanted_path(prod_data, day):
    return os.path.join(prod_data, "var", "level2", "wanted_" + cal.iso(day) + ".json")


def level2_wanted_flag_path(prod_data):
    """var/level2/wanted_list.on"""
    return os.path.join(prod_data, "var", "level2", "wanted_list.on")


def level2_wanted_on(prod_data):
    """The flag is there."""
    return bool(prod_data) and os.path.exists(level2_wanted_flag_path(prod_data))


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _read_wanted(path):
    j, _ = read_json(path)
    if not isinstance(j, dict) or not isinstance(j.get("symbols"), dict):
        j = {"schema": "level2_wanted/1", "symbols": {}}
    return j


def level2_want(prod_data, day, symbol, now):
    """Put symbol in the day's wanted list (the old ones drop off). True when written."""
    if not prod_data or not symbol:
        return False
    path = level2_wanted_path(prod_data, day)
    j = _read_wanted(path)
    keep = {k: v for k, v in j["symbols"].items() if _num(v) and now - int(v) <= LEVEL2_WANTED_KEEP_SEC}
    keep[symbol] = now
    j["symbols"] = keep
    return atomic_write(path, dumps(j) + "\n")[0]


def level2_wanted(prod_data, day, now):
    """The symbols wanted in the last LEVEL2_WANTED_KEEP_SEC, newest first (ties by symbol)."""
    j = _read_wanted(level2_wanted_path(prod_data, day))
    v = []
    for k, x in j["symbols"].items():
        if _num(x):
            t = int(x)
            if t <= now and now - t <= LEVEL2_WANTED_KEEP_SEC:
                v.append((t, k))
    v.sort(key=lambda p: (-p[0], p[1]))
    return [p[1] for p in v]


class Level2File:
    """One day's file, read as it grows (only the new lines each time)."""

    def __init__(self, path=""):
        self._path = path
        self._offset = 0
        self._partial = b""
        self._reads = {}   # symbol -> [BookRead] in file order

    def set_path(self, p):
        if p == self._path:
            return
        self._path, self._offset, self._partial, self._reads = p, 0, b"", {}

    def path(self):
        return self._path

    def _refresh(self):
        if not self._path:
            return
        try:
            size = os.path.getsize(self._path)
        except OSError:
            return
        if size < self._offset:   # a new file in its place: read it again
            self._offset, self._partial, self._reads = 0, b"", {}
        if size == self._offset:
            return
        try:
            with open(self._path, "rb") as f:
                f.seek(self._offset)
                chunk = f.read(size - self._offset)
        except OSError:
            return
        self._offset += len(chunk)
        self._partial += chunk
        *lines, self._partial = self._partial.split(b"\n")
        for line in lines:
            try:
                j = json.loads(line.decode("utf-8", "replace"))
            except ValueError:
                continue
            if not isinstance(j, dict) or not isinstance(j.get("symbol"), str) or "t" not in j:
                continue
            b = BookRead(t=_v(j, "t", 0), full_book=_v(j, "full_book", "unknown"), imbalance=_v(j, "imbalance", "unknown"),
                         spread=_v(j, "spread", "unknown"), ratio=_v(j, "ratio", 0.0), near_ratio=_v(j, "near_ratio", 0.0),
                         spread_pct=_v(j, "spread_pct", 0.0), wall_above=_v(j, "wall_above", False),
                         wall_below=_v(j, "wall_below", False))
            b.known = _v(j, "book", "") == "level2"
            if not b.known:
                b.why = "no level 2 book"
            self._reads.setdefault(j["symbol"], []).append(b)

    def latest(self, symbol, now, max_age_sec):
        """The newest read at or before now (never one from after it); missing otherwise."""
        self._refresh()
        best = None
        for r in reversed(self._reads.get(symbol, [])):
            if r.t <= now:
                best = r
                break
        if best is None:
            return BookRead(why="no book read")
        out = BookRead(**vars(best))
        out.age_sec = int(now - best.t)
        if out.known and out.age_sec > max_age_sec:
            out.known = False
            out.why = "stale: %d s old" % out.age_sec
        return out


class FileLevel2Source:
    """The manager's source for a core: the day's file, every answer kept in the core's inputs.jsonl
    ({"type": "level2", "symbol", "now", "max_age_sec", "book"}) so a restart's replay answers the same."""

    def __init__(self, prod_data, day, record=""):
        self._file = Level2File(level2_day_path(prod_data, day))
        self._record = record
        self._seen = {}
        self._prod_data = prod_data
        self._day = day
        self._wanted = {}   # symbol -> the minute last written (once a minute at most)
        if record:
            for r in read_jsonl(record)[0]:
                if isinstance(r, dict) and r.get("type") == "level2" and "symbol" in r and "now" in r:
                    self._seen["%s|%d|%d" % (r["symbol"], r["now"], _v(r, "max_age_sec", 0))] = \
                        book_read_from_json(r.get("book"))

    def get(self, symbol, now, max_age_sec):
        key = "%s|%d|%d" % (symbol, now, max_age_sec)
        if key in self._seen:
            return self._seen[key]
        b = self._file.latest(symbol, now, max_age_sec)
        self._seen[key] = b
        if self._record:
            append_jsonl(self._record, {"type": "level2", "symbol": symbol, "now": now, "max_age_sec": max_age_sec,
                                        "book": book_read_json(b)})
        return b

    def want(self, symbol, now):
        """The wanted list, when level2_wanted_on (the flag read each time: no restart needed)."""
        minute = now - now % 60
        if self._wanted.get(symbol) == minute:
            return
        self._wanted[symbol] = minute
        if level2_wanted_on(self._prod_data):
            level2_want(self._prod_data, self._day, symbol, now)


class FixedLevel2Source:
    """Fixed answers (tests): symbol -> BookRead; any other symbol is missing."""

    def __init__(self, m=None):
        self.m = dict(m or {})

    def get(self, symbol, now, max_age_sec):
        return self.m.get(symbol) or BookRead(why="no book read")

    def want(self, symbol, now):
        """An entry refused for no fresh book asks for the book (the wanted list). Default: nothing."""
