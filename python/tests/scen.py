# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Hand-built test days: times in US Eastern minutes on 2026-12-11, and scratch folders under the temp folder."""
import os
import shutil
import tempfile

from osa.calendar import market as cal

ROOT = os.path.join(tempfile.gettempdir(), "osa_public_tests")


def day():
    return cal.parse_date("2026-12-11")


def at(hh, mm):
    return cal.from_et(day(), hh * 60 + mm)


def scratch(name):
    """A fresh scratch folder for one test."""
    p = os.path.join(ROOT, name)
    shutil.rmtree(p, ignore_errors=True)
    os.makedirs(p)
    return p


REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repository root


class Source:
    """An in-memory MarketSource: bars and plan rows written in US Eastern minutes on the test day."""

    def __init__(self, regime=None, daily=None):
        from osa.store.market_source import MarketSource   # noqa: F401 (the interface this mirrors)
        self._bars = {}
        self._rows = []
        self.dec = []
        self.regime = regime
        self.daily = daily

    def bar(self, s, hh, mm, o, h, l, c):
        from osa.core.types import Bar, px
        self._bars.setdefault(s, []).append(Bar(at(hh, mm), px(o), px(h), px(l), px(c), 1000))

    def flat(self, s, from_min, to_min, p):
        """A flat bar every minute from from_min to to_min (inclusive)."""
        from osa.core.types import Bar, px
        for m in range(from_min, to_min + 1):
            self._bars.setdefault(s, []).append(Bar(cal.from_et(day(), m), px(p), px(p), px(p), px(p), 1000))

    def row(self, hh, mm, ss, s, buy, stop, t1, t2, add=0):
        from osa.core.types import px
        from osa.store.market_source import PlanRow
        self._rows.append(PlanRow(time=at(hh, mm) + ss, symbol=s, buy=px(buy), stop=px(stop), t1=px(t1), t2=px(t2),
                                  add=px(add), direction="Bullish"))

    def short_row(self, hh, mm, ss, s, entry, stop, t1, t2=0, score=float("nan")):
        from osa.core.types import Dir, px
        from osa.store.market_source import PlanRow
        self._rows.append(PlanRow(time=at(hh, mm) + ss, symbol=s, side=Dir.Short, buy=px(entry), stop=px(stop),
                                  t1=px(t1), t2=px(t2), score=score, direction="Bearish"))

    def symbols(self, d):
        return sorted(self._bars)

    def bars(self, s, d):
        return sorted(self._bars.get(s, []), key=lambda b: b.t)

    def plan(self, d):
        return list(self._rows)

    def decisions(self, d):
        return list(self.dec)

    def regime_info(self, d):
        if self.regime is None:
            return None
        return {"schema": "regime/1", "day": "2026-12-11", "regime": self.regime, "why": "test"}

    def daily_info(self, d):
        return self.daily


def core(name):
    """A core of the repo (cores/<name>/core.json)."""
    from osa.settings.settings import load_core_file
    c, errs = load_core_file(os.path.join(REPO, "cores", name, "core.json"))
    if c is None:
        raise AssertionError("core %s: %s" % (name, errs))
    return c


def records(folder, name="journal.jsonl"):
    from osa.core.json_io import read_jsonl
    return [r for r in read_jsonl(os.path.join(folder, name))[0] if isinstance(r, dict)]


def fills(folder):
    """The journal's fills as "SIDE qty@price tag"."""
    import json
    from osa.core.types import dollars
    return ["%s %d@%s %s" % (r["side"], r["qty"], json.dumps(float(dollars(r["price"]))), r.get("tag", ""))
            for r in records(folder) if r.get("type") == "fill"]


def decisions(folder, kind=""):
    return [r for r in records(folder, "decisions.jsonl") if not kind or r.get("type") == kind]
