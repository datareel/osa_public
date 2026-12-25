# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The per-ticker exposure cap across cores. One file, etc/ticker_cap.json (the data folder's own copy, else the
repo's reviewed one):
  mode                    off | shadow | enforce (default shadow)
  max_dollars_per_ticker  the dollars all cores may have in one ticker (0 = no dollar cap)
  max_cores_per_ticker    how many cores may be in one ticker at once (0 = no core cap)
A rules core's new entry is checked against what the OTHER cores of its group hold or have working in the ticker,
plus its own. Over a cap: shadow writes one "ticker_cap" decision per symbol and the order goes ahead; enforce refuses
it. Exits are never checked; AI cores are never checked, and what they hold never counts toward the rules cores' cap
(A192: each group counts only its own).
"""
import enum
import json
import os
from dataclasses import dataclass, field

from osa.core.cnum import is_int, is_num
from osa.core.json_io import append_jsonl, read_jsonl, read_text
from osa.core.types import PX_SCALE, dollars, px


class TickerCapMode(enum.Enum):
    Off = "off"
    Shadow = "shadow"
    Enforce = "enforce"


def ticker_cap_mode_name(m):
    return m.value


@dataclass
class TickerCapSettings:
    mode: TickerCapMode = TickerCapMode.Shadow
    max_dollars_per_ticker: float = 16500
    max_cores_per_ticker: int = 2


def load_ticker_cap(j):
    """(settings, []) or (None, every error)."""
    if not isinstance(j, dict):
        return None, ["ticker_cap.json must be a JSON object"]
    n = TickerCapSettings()
    errors = []
    for k in sorted(j):
        v = j[k]
        if k == "description":
            continue
        if k == "mode":
            m = v if isinstance(v, str) else ""
            if m in ("off", "shadow", "enforce"):
                n.mode = TickerCapMode(m)
            else:
                errors.append("mode: must be off, shadow or enforce")
        elif k == "max_dollars_per_ticker":
            if not is_num(v) or v < 0 or v > 10000000:
                errors.append("max_dollars_per_ticker: a number from 0 to 10000000")
            else:
                n.max_dollars_per_ticker = float(v)
        elif k == "max_cores_per_ticker":
            if not is_int(v) or v < 0 or v > 100:
                errors.append("max_cores_per_ticker: a whole number from 0 to 100")
            else:
                n.max_cores_per_ticker = v
        else:
            errors.append('unknown key "%s"' % k)
    return (None, errors) if errors else (n, [])


def ticker_cap_json(s):
    return {"mode": ticker_cap_mode_name(s.mode), "max_dollars_per_ticker": float(s.max_dollars_per_ticker),
            "max_cores_per_ticker": s.max_cores_per_ticker}


def ticker_cap_path(prod_data, repo):
    own = os.path.join(prod_data, "etc", "ticker_cap.json")
    if prod_data and os.path.exists(own):
        return own
    return os.path.join(repo, "etc", "ticker_cap.json")


class TickerCapFile:
    """Re-read when the text changes; a bad file keeps the last good settings (error says why); no file = defaults."""

    def __init__(self, path):
        self.path = path
        self.error = ""
        self._seen = None   # never read

    def reload(self, holder):
        """holder: a one-item list [settings]; replaced when the file gives new settings. True when replaced."""
        text = read_text(self.path) or ""
        if text == self._seen:
            return False
        self._seen = text
        if not text:
            self.error = ""
            holder[0] = TickerCapSettings()
            return True
        try:
            j = json.loads(text)
        except ValueError:
            j, errs = None, ["ticker_cap.json is not valid JSON"]
        else:
            nxt, errs = load_ticker_cap(j)
        if errs:
            self.error = "; ".join(errs) + " (keeps the last good ticker cap settings)"
            return False
        self.error = ""
        holder[0] = nxt
        return True


@dataclass
class TickerHolders:
    dollars: int = 0
    cores: list = field(default_factory=list)

    def to_json(self):
        return {"dollars": self.dollars, "cores": list(self.cores)}

    @staticmethod
    def from_json(j):
        h = TickerHolders()
        if not isinstance(j, dict):
            return h
        if is_int(j.get("dollars")):
            h.dollars = j["dollars"]
        if isinstance(j.get("cores"), list):
            h.cores = [c for c in j["cores"] if isinstance(c, str)]
        return h


class TickerExposure:
    """The cores' exposures, shared by the cores of one manager: core -> fn(symbol) -> Money."""

    def __init__(self):
        self.m = {}
        self.ai = {}

    def set(self, core, fn):
        self.m[core] = fn

    def set_ai(self, core, ai):
        """A192: the core's group (AI: ai_trader, hold_ai; else rules). A core counts only toward the cap of the cores
        of its own group (the AI cores and the rules cores each run on their own). Unset: rules."""
        self.ai[core] = bool(ai)

    def clear(self):
        self.m.clear()
        self.ai.clear()

    def others(self, symbol, core):
        """The cores other than `core`, of its group, with exposure in `symbol`."""
        h = TickerHolders()
        ai = self.ai.get(core, False)
        for name in sorted(self.m):
            fn = self.m[name]
            if name == core or fn is None:
                continue
            if self.ai.get(name, False) != ai:
                continue   # A192: another group's holdings never count
            d = fn(symbol)
            if d <= 0:
                continue
            h.dollars += d
            h.cores.append(name)
        return h


class TickerCapSource:
    def settings(self):
        raise NotImplementedError

    def others(self, symbol, now):
        raise NotImplementedError


class BookTickerCap(TickerCapSource):
    """The manager's source for one core: answers from the shared book; record: the core's inputs.jsonl (each first
    answer for (symbol, now) appended; the ones already in it answer a replay). settings_holder: [settings], read at
    each check."""

    def __init__(self, book, settings_holder, core, record=""):
        self.book, self.holder, self.core, self.record = book, settings_holder, core, record
        self.seen = {}
        if record:
            for r in read_jsonl(record)[0]:
                if (isinstance(r, dict) and r.get("type") == "ticker_cap" and is_int(r.get("t"))
                        and isinstance(r.get("symbol"), str)):
                    self.seen[(r["symbol"], r["t"])] = TickerHolders.from_json(r.get("others"))

    def settings(self):
        return self.holder[0]

    def others(self, symbol, now):
        key = (symbol, now)
        if key in self.seen:
            return self.seen[key]
        h = self.book.others(symbol, self.core) if self.book is not None else TickerHolders()
        self.seen[key] = h
        if self.record:
            append_jsonl(self.record, {"type": "ticker_cap", "t": now, "symbol": symbol, "others": h.to_json()})
        return h


class FixedTickerCap(TickerCapSource):
    """Fixed answers (tests): symbol -> the other cores' exposure."""

    def __init__(self):
        self.s = TickerCapSettings()
        self.m = {}

    def settings(self):
        return self.s

    def others(self, symbol, now):
        return self.m.get(symbol, TickerHolders())


def ticker_cap_over(s, others, own, add):
    """"" when within the caps, else why it is over."""
    if s.mode == TickerCapMode.Off:
        return ""
    cores = len(others.cores) + 1
    if s.max_cores_per_ticker > 0 and cores > s.max_cores_per_ticker:
        return "%d cores in the ticker over max_cores_per_ticker %d" % (cores, s.max_cores_per_ticker)
    total = others.dollars + own + add
    if s.max_dollars_per_ticker > 0 and total > px(s.max_dollars_per_ticker) + PX_SCALE:
        return "%s dollars in the ticker over max_dollars_per_ticker %s" % (
            json.dumps(dollars(total)), json.dumps(float(s.max_dollars_per_ticker)))
    return ""
