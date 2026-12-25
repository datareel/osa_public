#!/usr/bin/env python3
# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Writes the synthetic day-replay folders of this fixture: days/<core>/{plan.jsonl, bars/<SYMBOL>.json,
decisions.jsonl}, the layout `osa replay --fixture` reads (FixtureSource). Everything is invented and seeded: the
tickers (QZ..), the prices, the volumes and the AI Trader's recorded trade plans. The day is Wednesday 2026-12-16.

Each symbol's path is a list of waypoints (ET minute, price) joined by straight lines with a small seeded wobble,
so a replay meets the situations the frozen real days covered:
  QZAA  long winner: rises through T1 and T2 in the morning
  QZAB  long loser: fills, then trades through its stop
  QZAC  never fills: the plan's buy is a pullback that does not come
  QZAD  sub-dollar long: one bar gaps through the stop
  QZAE  bars stop after the entry (no prints 09:41-10:59), then resume
  QZAF  slow grind: held to the 15:55 flatten
  QZSA  short winner: fades to Cover_Target_1
  QZSB  short loser: squeezes through Stop_Cover
  QZIX  a 3x inverse fund the AI Trader buys in the afternoon
Bars run 04:00-16:00 ET: every third minute before 09:30, every minute after.
Run: python3 make_inputs.py (writes next to this script)."""
import json
import os
import random

DAY = "2026-12-16"
UTC_OFF = 5   # EST

PATHS = {
    "QZAA": [(240, 4.90), (500, 5.05), (570, 5.10), (590, 5.32), (620, 5.55), (660, 5.78), (780, 5.60), (960, 5.52)],
    "QZAB": [(240, 12.10), (560, 12.00), (575, 12.18), (600, 11.85), (615, 11.40), (700, 11.55), (960, 11.70)],
    "QZAC": [(240, 3.05), (570, 3.12), (640, 3.24), (800, 3.31), (960, 3.28)],
    "QZAD": [(240, 0.792), (570, 0.805), (585, 0.845), (601, 0.847), (602, 0.712), (700, 0.735), (960, 0.74)],
    "QZAE": [(240, 7.40), (570, 7.52), (580, 7.60), (600, 7.68), (720, 7.95), (960, 7.90)],
    "QZAF": [(240, 19.80), (570, 20.02), (600, 20.05), (900, 20.31), (960, 20.34)],
    "QZSA": [(240, 30.40), (570, 30.10), (580, 30.32), (610, 29.20), (680, 27.60), (960, 27.90)],
    "QZSB": [(240, 8.05), (570, 8.00), (585, 7.92), (620, 8.40), (700, 9.05), (960, 8.95)],
    "QZIX": [(240, 40.20), (570, 40.00), (780, 40.30), (840, 41.40), (900, 41.65), (960, 41.20)],
}
GAPS = {"QZAE": (581, 659)}   # ET minutes with no prints

# plan rows (ET clock, levels); the long rows read like the SIP day trade list, the short rows like short_levels
LONG_PLAN = [
    ("04:05:11", "QZAA", dict(buy=5.10, add=5.02, stop=4.98, t1=5.45, t2=5.70, rr=2.9, direction="Bullish", entry_style="Scale in")),
    ("04:05:12", "QZAB", dict(buy=12.15, add=12.05, stop=11.88, t1=12.60, t2=12.95, rr=1.7, direction="Bullish", entry_style="Scale in")),
    ("04:05:13", "QZAC", dict(buy=2.80, add=2.74, stop=2.69, t1=3.05, t2=3.20, rr=2.3, direction="Bullish", entry_style="Pullback")),
    ("09:31:02", "QZAD", dict(buy=0.8100, add=0.8000, stop=0.7900, t1=0.8600, t2=0.8900, rr=2.5, direction="Bullish", entry_style="Breakout")),
    ("09:36:40", "QZAE", dict(buy=7.55, add=7.48, stop=7.36, t1=7.90, t2=8.10, rr=1.8, direction="Bullish", entry_style="Scale in")),
    ("10:01:05", "QZAF", dict(buy=20.05, add=19.98, stop=19.80, t1=20.60, t2=20.90, rr=2.2, direction="Bullish", entry_style="Scale in")),
]
SHORT_PLAN = [
    ("09:35:20", "QZSA", dict(buy=30.25, stop=30.75, t1=28.10, t2=None, score=62)),
    ("09:40:05", "QZSB", dict(buy=7.95, stop=8.25, t1=7.40, t2=None, score=55)),
    ("09:41:00", "QZSA", dict(buy=30.25, stop=30.75, t1=28.10, t2=None, score=38)),   # a later row under the score floor
]

# the AI Trader's recorded trade plans (trade_plan/1), as a live day would have kept them
DECISIONS = [
    ("09:38:09", dict(side="long", phase="regular", reason="Two clean longs on the list; small size.",
                      today_picks=["QZAA", "QZAF", "QZIX"], entries=[
                          dict(ticker="QZAA", buy=5.12, stop=4.98, target=5.50, shares=300, entry="marketable",
                               reason="[momentum long] over the premarket high on rising volume, 2.7R."),
                          dict(ticker="QZAB", buy=12.17, stop=11.90, target=12.70, dollars=2000, entry="marketable",
                               reason="[momentum long] holds the open's range, ~2R.")],
                      lessons=[dict(kind="lesson", ticker="", text="12-16 09:38: wait for the open's range before a second long.")])),
    ("11:05:00", dict(side="long", phase="regular", reason="No new entries; QZAC never pulled back.",
                      today_picks=["QZAC"], entries=[], cancel=[], cancel_all=False)),
    ("13:10:30", dict(side="long", phase="regular", reason="Index proxy weak; one small inverse fund entry.",
                      today_picks=["QZIX"], entries=[
                          dict(ticker="QZIX", buy=40.35, stop=39.95, target=41.50, dollars=2500, entry="marketable",
                               reason="[inverse fund] over its VWAP, ~2.9R.")])),
]

CORES_LONG = ("open_momentum", "private_rules", "public")


def et_to_z(et_min):
    h, m = divmod(et_min + UTC_OFF * 60, 60)
    return "%sT%02d:%02d:00Z" % (DAY, h, m)


def price_at(path, m):
    for (m0, p0), (m1, p1) in zip(path, path[1:]):
        if m0 <= m <= m1:
            return p0 + (p1 - p0) * (m - m0) / float(m1 - m0)
    return path[-1][1]


def rnd(p, ref):
    return round(p, 4 if ref < 1 else 2)


def bars_for(sym, rng):
    path, gap = PATHS[sym], GAPS.get(sym)
    out, prev = [], None
    for m in range(240, 960):
        if m < 570 and m % 3:
            continue
        if gap and gap[0] <= m <= gap[1]:
            continue
        ref = path[0][1]
        c = price_at(path, m) * (1 + rng.uniform(-0.0015, 0.0015))
        o = prev if prev is not None else c
        # a gap bar opens where it closes (the jump happens between bars)
        if abs(c - o) / o > 0.05:
            o = c
        h = max(o, c) * (1 + rng.uniform(0, 0.002))
        l = min(o, c) * (1 - rng.uniform(0, 0.002))
        base = 400 if m < 570 else 3000
        v = int(base * rng.uniform(0.3, 1.7) * (2.5 if 570 <= m < 600 else 1))
        o, h, l, c = rnd(o, ref), rnd(h, ref), rnd(l, ref), rnd(c, ref)
        out.append({"t": et_to_z(m), "o": o, "h": max(o, h, c), "l": min(o, l, c), "c": c, "v": v,
                    "vw": round((h + l + c) / 3.0, 6)})
        prev = c
    return out


def jline(o):
    return json.dumps(o, sort_keys=True)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def plan_lines(rows, short):
    out = []
    for t, sym, lv in rows:
        r = {"ticker": sym, "time": "%sT%s" % (DAY, t)}
        r.update(lv)
        if short:
            r["side"] = "short"
        else:
            r.setdefault("exit_plan", "")
            r.setdefault("score", None)
        out.append(jline(r))
    return "\n".join(out) + "\n"


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    rng = random.Random(20261216)
    bars = {s: json.dumps(bars_for(s, rng)) + "\n" for s in sorted(PATHS)}
    longs = ["QZAA", "QZAB", "QZAC", "QZAD", "QZAE", "QZAF"]
    days = {c: (longs, plan_lines(LONG_PLAN, False), None) for c in CORES_LONG}
    days["short_bias"] = (["QZSA", "QZSB"], plan_lines(SHORT_PLAN, True), None)
    dec = "".join(jline({"time": "%sT%s" % (DAY, t), "decision": dict(d, schema="trade_plan/1", day=DAY)}) + "\n"
                  for t, d in DECISIONS)
    days["ai_trader"] = (["QZAA", "QZAB", "QZAC", "QZIX"], plan_lines(LONG_PLAN[:3], False), dec)
    for core, (syms, plan, decisions) in sorted(days.items()):
        d = os.path.join(here, "days", core)
        write(os.path.join(d, "plan.jsonl"), plan)
        for s in syms:
            write(os.path.join(d, "bars", s + ".json"), bars[s])
        if decisions:
            write(os.path.join(d, "decisions.jsonl"), decisions)
    print("replay inputs written in %s/days" % here)


if __name__ == "__main__":
    main()
