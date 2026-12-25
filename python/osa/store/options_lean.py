# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""A per-ticker options lean read from files the options project already writes (files only: no fetch, no request
file, no write anywhere but the twin's own record).

Inputs (read only):
  <feed>/activity/<YYYY-MM-DD ET>/<SYM>.json   the options project's unusual options activity of the ticker, schema
      ooa_options_activity/1: "epoch" (UTC s of the write), "near_call_volume" / "near_put_volume" (contracts
      expiring within 7 days), "call_volume" / "put_volume", "flags".
  <osa data>/market/inputs/inputs.json         the stock project's profile table: symbols.<SYM>.shortPercentOfFloat
      (a fraction), shortRatio (days to cover), "updated".

The lean label (lean_label): bullish flags heavy_call_volume, call_buying_at_ask, otm_call_buying, near_expiry_calls;
bearish flags heavy_put_volume, put_buying_at_ask, near_expiry_puts; net = bullish - bearish; bullish when net >= 2,
bearish when net <= -2, else neutral. The lean is "absent" (with why) when the feed folder is not set, or the file is
missing, unreadable, of another schema or stale. Absent never blocks a trade.
"""
import copy
import math
import os
from dataclasses import dataclass, field

from osa.calendar import market as cal
from osa.core.cnum import cround, is_int, is_num
from osa.core.json_io import append_jsonl, read_json, read_jsonl

OPTIONS_LEAN_MAX_AGE_SEC = 900

BULL_FLAGS = ("heavy_call_volume", "call_buying_at_ask", "otm_call_buying", "near_expiry_calls")
BEAR_FLAGS = ("heavy_put_volume", "put_buying_at_ask", "near_expiry_puts")
LEANS = ("bullish", "bearish", "neutral")


def _whole(o, k):
    v = o.get(k)
    if not is_num(v):
        return 0
    d = float(v)
    return int(cround(d)) if math.isfinite(d) and d > 0 else 0


def _number(o, k):
    """The finite number at o[k], or None."""
    v = o.get(k)
    if not is_num(v):
        return None
    d = float(v)
    return d if math.isfinite(d) else None


def _r2(x):
    return cround(x * 100) / 100


@dataclass
class OptionsLean:
    lean: str = "absent"
    why: str = ""
    near_call_volume: int = 0
    near_put_volume: int = 0
    call_volume: int = 0
    put_volume: int = 0
    near_call_put_ratio: float = 0.0
    flags: list = field(default_factory=list)
    short_interest: object = None
    age_sec: int = -1

    def present(self):
        return self.lean != "absent"

    def to_json(self):
        j = {"lean": self.lean, "why": self.why}
        if not self.present():
            return j
        j.update(near_call_volume=self.near_call_volume, near_put_volume=self.near_put_volume,
                 near_call_put_ratio=float(self.near_call_put_ratio), call_volume=self.call_volume,
                 put_volume=self.put_volume, flags=list(self.flags), short_interest=self.short_interest,
                 age_sec=self.age_sec)
        return j

    @staticmethod
    def from_json(j):
        if not isinstance(j, dict):
            return absent("not recorded")
        lean = j.get("lean", "absent")
        l = OptionsLean(lean=lean if lean in LEANS else "absent")
        l.why = j["why"] if isinstance(j.get("why"), str) else ""
        l.near_call_volume, l.near_put_volume = _whole(j, "near_call_volume"), _whole(j, "near_put_volume")
        l.call_volume, l.put_volume = _whole(j, "call_volume"), _whole(j, "put_volume")
        r = _number(j, "near_call_put_ratio")
        if r is not None:
            l.near_call_put_ratio = r
        if isinstance(j.get("flags"), list):
            l.flags = [f for f in j["flags"] if isinstance(f, str)]
        l.short_interest = j.get("short_interest")
        l.age_sec = j["age_sec"] if is_int(j.get("age_sec")) else -1
        return l


def absent(why):
    return OptionsLean(why=why)


def lean_label(flags, with_why=False):
    """flags -> bullish | bearish | neutral (with_why: (label, why))."""
    bull = sum(1 for f in BULL_FLAGS if f in flags)
    bear = sum(1 for f in BEAR_FLAGS if f in flags)
    net = bull - bear
    lean = "bullish" if net >= 2 else "bearish" if net <= -2 else "neutral"
    if with_why:
        return lean, "%d bullish, %d bearish flags (net %d)" % (bull, bear, net)
    return lean


def short_interest_of(inputs, sym):
    """{short_pct_of_float, days_to_cover, as_of} of one symbol from the profile table, or None."""
    if not isinstance(inputs, dict) or not isinstance(inputs.get("symbols"), dict):
        return None
    it = inputs["symbols"].get(sym)
    if not isinstance(it, dict):
        return None
    pct, ratio = _number(it, "shortPercentOfFloat"), _number(it, "shortRatio")
    if pct is None and ratio is None:
        return None
    out = {"short_pct_of_float": _r2(pct * 100) if pct is not None else None,
           "days_to_cover": _r2(ratio) if ratio is not None else None}
    if isinstance(inputs.get("updated"), str):
        out["as_of"] = inputs["updated"]
    return out


def read_options_lean(feed_dir, osa_inputs, sym, now, max_age_sec=OPTIONS_LEAN_MAX_AGE_SEC):
    """One read: the activity file of `sym` on the US Eastern day of `now`. Never raises; a failed read is an
    absent lean with why."""
    if not feed_dir:
        return absent("no options feed folder (OSA_PUBLIC_OOA_DATA not set)")
    if not sym or "/" in sym or ".." in sym:
        return absent("bad ticker")
    day = cal.iso(cal.to_et(now).date)
    path = os.path.join(feed_dir, "activity", day, sym + ".json")
    if not os.path.exists(path):
        return absent("no activity file for " + day)
    doc, _ = read_json(path)
    if not isinstance(doc, dict):
        return absent("activity file unreadable")
    if doc.get("schema") != "ooa_options_activity/1":
        return absent("activity file of another schema")
    epoch = _number(doc, "epoch")
    if epoch is None:
        return absent("activity file without a time")
    age = int(now) - int(epoch)
    if age > max_age_sec:
        return absent("stale: %d s old" % age)
    if age < -60:
        return absent("activity file from the future (%d s)" % -age)
    l = OptionsLean(age_sec=max(age, 0))
    l.near_call_volume, l.near_put_volume = _whole(doc, "near_call_volume"), _whole(doc, "near_put_volume")
    l.call_volume, l.put_volume = _whole(doc, "call_volume"), _whole(doc, "put_volume")
    if l.near_put_volume > 0:
        l.near_call_put_ratio = _r2(l.near_call_volume / l.near_put_volume)
    else:
        l.near_call_put_ratio = 99.0 if l.near_call_volume > 0 else 0.0
    if isinstance(doc.get("flags"), list):
        l.flags = [f for f in doc["flags"] if isinstance(f, str)]
    l.lean, l.why = lean_label(l.flags, True)
    l.short_interest = short_interest_of(osa_inputs, sym)
    return l


class OptionsLeanSource:
    """Where a Session gets a ticker's lean: one answer per (symbol, minute)."""

    def get(self, sym, now):
        raise NotImplementedError

    def poll(self, syms, wall):
        """A200: the manager's cycle at the wall time `wall`: the activity files of these symbols are read when they
        change and each reading kept with its epoch (a source that keeps none ignores it)"""
        return None


class FileOptionsLeanSource(OptionsLeanSource):
    """The live source: the feed folder and the profile table (re-read when its mtime changes). record: a JSON lines
    file (in the twin's data folder) each first read of a (symbol, minute) is appended to; reads already in it (a
    restart) are answered from it, so a replay sees what the first run saw."""

    def __init__(self, feed_dir, osa_inputs_path, record=""):
        self.feed, self.inputs_path, self.record = feed_dir, osa_inputs_path, record
        self.inputs = None
        self.inputs_mtime = -1
        self.seen = {}
        self.polled = False
        self.history = {}       # A200: symbol -> [(epoch, lean)] oldest first (the last 400 kept)
        self.file_mtime = {}    # the activity file's mtime at its last poll
        if record:
            for r in read_jsonl(record)[0]:
                if (isinstance(r, dict) and r.get("type") == "options_lean" and is_int(r.get("t"))
                        and isinstance(r.get("symbol"), str)):
                    self.seen[(r["symbol"], r["t"])] = OptionsLean.from_json(r.get("lean"))

    def _reload_inputs(self):
        if not self.inputs_path:
            return
        try:
            m = os.stat(self.inputs_path).st_mtime_ns
        except OSError:
            m = -1
        if m != self.inputs_mtime:
            self.inputs_mtime = m
            self.inputs = read_json(self.inputs_path)[0] if m >= 0 else None

    def poll(self, syms, wall):
        """A200: without poll() get() reads the file as it is now (refused when its epoch is over 60 s after `now`);
        after a poll() get() answers the newest reading whose epoch is at or before `now`, so a minute traded lag_sec
        after it ends never sees a file written after it and never reads as "from the future"."""
        self.polled = True
        if not self.feed:
            return
        self._reload_inputs()
        day = cal.iso(cal.to_et(wall).date)
        for sym in sorted(syms):
            if not sym or "/" in sym or ".." in sym:
                continue
            path = os.path.join(self.feed, "activity", day, sym + ".json")
            try:
                mt = os.stat(path).st_mtime_ns
            except OSError:
                continue
            if self.file_mtime.get(path) == mt:
                continue
            doc, _ = read_json(path)
            if not isinstance(doc, dict):      # torn: the next cycle reads it again
                continue
            epoch = _number(doc, "epoch")
            if epoch is None:
                continue
            self.file_mtime[path] = mt
            e = int(epoch)
            if e > wall + 60:     # a clock ahead of ours: not a reading of the past
                continue
            l = read_options_lean(self.feed, self.inputs, sym, e)   # read at its own epoch: age 0, the same checks
            if not l.present():
                continue
            h = self.history.setdefault(sym, [])
            if h and h[-1][0] >= e:   # the same (or an older) version
                continue
            h.append((e, l))
            if len(h) > 400:
                del h[:len(h) - 400]

    def get(self, sym, now):
        key = (sym, now)
        if key in self.seen:
            return self.seen[key]
        self._reload_inputs()
        if not self.polled:
            l = read_options_lean(self.feed, self.inputs, sym, now)
        elif not self.feed:
            l = absent("no options feed folder (OSA_PUBLIC_OOA_DATA not set)")
        else:
            h = self.history.get(sym)
            best = None
            for r in h or ():
                if r[0] <= now:
                    best = r
            if best is None:
                l = absent("no activity file read for " + sym if h is None else
                           "no reading of the activity file at or before this minute")
            elif now - best[0] > OPTIONS_LEAN_MAX_AGE_SEC:
                l = absent("stale: %d s old" % (now - best[0]))
            else:
                l = copy.copy(best[1])
                l.age_sec = now - best[0]
        self.seen[key] = l
        if self.record:
            append_jsonl(self.record, {"type": "options_lean", "t": now, "symbol": sym, "lean": l.to_json()})
        return l


class FixedOptionsLeanSource(OptionsLeanSource):
    """Fixed answers (tests, replays): sym -> lean; any other symbol is absent."""

    def __init__(self, m=None):
        self.m = dict(m or {})

    def get(self, sym, now):
        return self.m.get(sym) or absent("no lean for " + sym)
