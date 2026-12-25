# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""What the owner sets by hand on one core (A485): a pause of new entries (all, or one session), a blocked stock, a
smaller size for a stock or for the whole core. They come as manual_order/1 requests and do nothing until the owner
uses them: they are no rules. Only new entries are held: a held position keeps its exits, a working entry stays
(cancel is its own action), and an order the owner gives by hand goes ahead. A day core's last for the day; a hold
core's until the owner lifts them.

File: cores/<core>/manual/controls.json, {"schema": "owner_controls/1", "day": "YYYY-MM-DD" ("" = until lifted),
"controls": {"paused": [...], "blocked": [...], "size": {ticker ("" = every stock): part}}} (the engine's format).
"""
import math
import os
from dataclasses import dataclass, field

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.cnum import is_num


def _percent(part):
    return "%d%%" % int(math.floor(part * 100 + 0.5))


@dataclass
class OwnerControls:
    paused: set = field(default_factory=set)    # all | pre | regular | post
    blocked: set = field(default_factory=set)   # tickers
    size: dict = field(default_factory=dict)    # ticker ("" = every stock) -> 0 < part < 1

    def none(self):
        return not self.paused and not self.blocked and not self.size

    def holds(self, symbol, now, day_core=True):
        """Why a new entry is held now, "" when it may go. day_core false: its pause has no sessions."""
        if "all" in self.paused:
            return "paused by the owner"
        if day_core and self.paused:
            s = cal.session_at(now)
            name = {cal.Session.Pre: "pre", cal.Session.Regular: "regular", cal.Session.Post: "post"}.get(s, "")
            if name in self.paused:
                return "paused by the owner (" + name + " session)"
        if symbol in self.blocked:
            return "blocked by the owner: " + symbol
        return ""

    def part(self, symbol):
        """1 = the full size; the smaller of the core's and the stock's."""
        p = 1.0
        for k in ("", symbol):
            if k in self.size:
                p = min(p, self.size[k])
        return p

    def sized(self, symbol, qty):
        """qty at that part, whole shares: at least 1 while qty is."""
        p = self.part(symbol)
        if qty <= 0 or p >= 1:
            return qty
        return max(1, int(math.floor(float(qty) * p + 1e-9)))

    def apply(self, action, symbol, session, part):
        """One request: pause | resume (session), block | unblock (symbol), size (symbol or "", part; 1 = full again).
        (ok, the words for the answer); ok False: refused, nothing changed."""
        if action in ("pause", "resume"):
            s = session or "all"
            if s not in ("all", "pre", "regular", "post"):
                return False, "session: must be all, pre, regular or post"
            which = "all sessions" if s == "all" else "the " + s + " session"
            if action == "pause":
                ok = s not in self.paused
                self.paused.add(s)
                return ok, ("no new entries in " + which + "; held positions and working entries stay" if ok
                            else which + " is paused already")
            if s == "all":
                ok = bool(self.paused)
                self.paused.clear()
                return ok, "new entries are allowed again" if ok else "nothing is paused"
            if "all" in self.paused:
                return False, "all sessions are paused: resume all"
            ok = s in self.paused
            self.paused.discard(s)
            return ok, "new entries are allowed again in " + which if ok else which + " is not paused"
        if action in ("block", "unblock"):
            if not symbol:
                return False, "a symbol is needed"
            if action == "block":
                ok = symbol not in self.blocked
                self.blocked.add(symbol)
                return ok, ("no new entry in " + symbol + "; a held position keeps its exits" if ok
                            else symbol + " is blocked already")
            ok = symbol in self.blocked
            self.blocked.discard(symbol)
            return ok, "new entries in " + symbol + " are allowed again" if ok else symbol + " is not blocked"
        if not (part > 0 and part <= 1):
            return False, "the size must be over 0% and at most 100%"
        what = symbol or "every stock"
        if part == 1:
            ok = symbol in self.size
            self.size.pop(symbol, None)
            return ok, ("new entries in " + what + " have their full size again" if ok
                        else what + " has its full size already")
        self.size[symbol] = float(part)
        return True, "new entries in " + what + " at " + _percent(part) + " of their size"

    def to_json(self):
        return {"paused": sorted(self.paused), "blocked": sorted(self.blocked),
                "size": {k: self.size[k] for k in sorted(self.size)}}

    @staticmethod
    def from_json(j):
        c = OwnerControls()
        if not isinstance(j, dict):
            return c
        for k, dest in (("paused", c.paused), ("blocked", c.blocked)):
            if isinstance(j.get(k), list):
                dest.update(x for x in j[k] if isinstance(x, str))
        if isinstance(j.get("size"), dict):
            for k, v in j["size"].items():
                if is_num(v) and 0 < v < 1:
                    c.size[k] = float(v)
        return c


def is_owner_control(action):
    return action in ("pause", "resume", "block", "unblock", "size")


def owner_controls_path(core_dir):
    return os.path.join(core_dir, "manual", "controls.json")


def write_owner_controls(core_dir, day, c):
    return json_io.atomic_write(owner_controls_path(core_dir),
                                json_io.dump1({"schema": "owner_controls/1", "day": day, "controls": c.to_json()}) + "\n")


def read_owner_controls(core_dir, day):
    """The controls in force on `day` (a day core's of another day: none)."""
    j, _ = json_io.read_json(owner_controls_path(core_dir))
    if not isinstance(j, dict) or not isinstance(j.get("day"), str) or "controls" not in j:
        return OwnerControls()
    d = j["day"]
    return OwnerControls.from_json(j["controls"]) if (not d or d == day) else OwnerControls()
