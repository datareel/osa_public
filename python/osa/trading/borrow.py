# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The borrow check (the engine's BorrowFacts of session.h and the short-sale check of Session::submit, a441448):
the day's borrow facts, the broker's asset list of which stocks it lets the account sell short. Each reading is kept
in the day's inputs.jsonl ({"type": "borrow", "at", "known", "asof", "not_shortable"}; "at": the first order time it
applies to), so a restart and a replay see what the live run saw at each minute. known False: no list from that day
yet (status "unknown": written, never refused).

From settings.shortable_check_since a rules core's short sale is refused "not shortable at the broker" (unless
settings.allow_locate_shorts) when the day's list says so (a broker fact); a missing or stale list is "unknown" and
refuses nothing (a missing input never refuses an entry by itself; the manager raises one WARN after
borrow_list_warn_after). An AI core's status is written, not refused. Every short entry's
status is written once a symbol a day (a "borrow" decision). The whole check lives here so a change to it stays in
this one file. The twin has no broker: its manager gives a session these facts only from recorded inputs."""
from dataclasses import dataclass, field

from osa.settings.settings import et_stamp, is_ai_model


@dataclass
class BorrowList:
    at: int = 0                  # applies to orders at or after this time
    known: bool = False
    asof: str = ""               # when the list was refreshed (US Eastern), "" when none
    not_shortable: set = field(default_factory=set)   # shortable false at the broker


@dataclass
class BorrowFacts:
    lists: list = field(default_factory=list)   # BorrowList in "at" order

    def at(self, now):
        b = None
        for l in self.lists:
            if l.at <= now:
                b = l
        return b

    def status(self, symbol, now):
        """unknown | not_shortable | shortable"""
        b = self.at(now)
        if b is None or not b.known:
            return "unknown"
        return "not_shortable" if symbol in b.not_shortable else "shortable"

    def known(self):
        return bool(self.lists) and self.lists[-1].known


def borrow_list_from_record(r):
    """A "borrow" record of inputs.jsonl as a BorrowList."""
    at = r.get("at", 0)
    names = r.get("not_shortable")
    return BorrowList(at=at if isinstance(at, int) and not isinstance(at, bool) else 0,
                      known=r.get("known") is True,
                      asof=r.get("asof") if isinstance(r.get("asof"), str) else "",
                      not_shortable={s for s in names if isinstance(s, str)} if isinstance(names, list) else set())


def borrow_record(bl):
    """The inputs.jsonl record of a reading."""
    return {"type": "borrow", "at": bl.at, "known": bl.known, "asof": bl.asof, "not_shortable": sorted(bl.not_shortable)}


def borrow_facts_from_records(recs):
    """The day's borrow facts from its inputs records (the "borrow" ones, in file order)."""
    return BorrowFacts([borrow_list_from_record(r) for r in recs if isinstance(r, dict) and r.get("type") == "borrow"])


def borrow_check_since(t):
    """The time the check starts (settings.shortable_check_since); 0: never."""
    return et_stamp(t.shortable_check_since) if t.shortable_check_since else 0


def borrow_wanted(cfg, day_end):
    """True when a core's day needs the borrow facts: it may sell short and the check starts by day_end (the day's
    last minute)."""
    since = borrow_check_since(cfg.trade)
    return cfg.trade.allow_short and since > 0 and day_end >= since


def borrow_check(cfg, facts, symbol, now):
    """(status, asof, why) of a short entry: why "" passes. An AI core is never refused (owner 12/24; flip here)."""
    st = facts.status(symbol, now)
    bl = facts.at(now)
    asof = bl.asof if bl is not None else ""
    why = ""
    if not is_ai_model(cfg.model):
        if st == "not_shortable" and not cfg.trade.allow_locate_shorts:
            why = "not shortable at the broker (asset list " + asof + ")"
    return st, asof, why
