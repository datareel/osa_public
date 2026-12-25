# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""How the virtual broker fills an order (CHANGELOG A435): "simple" is the best case (a touched limit always fills in
full, no spread, no slippage); "realistic" charges what a real account pays. The setting is a list of changes, each
with the time it starts, in $OSA_PUBLIC_DATA/etc/virtual_fills.json, else the repo's etc/. A bar is filled under
the last entry that started by the bar's own time, so a restart that replays the day gives the fills that were made;
a new entry never changes an old day.
"""
import json
import math
import os
import re
from dataclasses import dataclass

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.cnum import is_num


@dataclass
class FillRules:
    since: int = 0
    realistic: bool = False
    half_spread_bps: float = 5.0        # regular session, each side, on market and stop fills
    half_spread_ext_bps: float = 20.0   # pre and post-market
    min_half_spread: float = 0.005      # dollars (a one cent spread)
    slippage_bps: float = 2.0           # market and stop orders, on top of the spread
    participation_pct: float = 10.0     # an entry fills once this part of the volume traded at its price covers it
    impact_bps: float = 10.0            # an exit larger than that part: this much more per multiple of it
    impact_max_bps: float = 100.0
    # the seconds between an order's date (the end of the minute it was decided on) and the time it really exists:
    # the SIP manager trades a minute lag_sec (75) after it ends. 0: an order may fill on the bar that starts at its
    # date (the rule before this key). N: only on a bar that starts N seconds or more after its date, so no fill uses
    # a price from before the order was written. Applies in both modes.
    order_delay_sec: int = 0


def fill_rules_at(rules, t):
    """The realistic rules in force at t, or None (simple)."""
    r = None
    for x in rules:
        if x.since <= t:
            r = x
    return r if r is not None and r.realistic else None


def order_delay_at(rules, t):
    """order_delay_sec of the last change that started by t (either mode); 0 before the first."""
    d = 0
    for x in rules:
        if x.since <= t:
            d = x.order_delay_sec
    return d


_KNOWN = ("since", "mode", "why", "half_spread_bps", "half_spread_ext_bps", "min_half_spread", "slippage_bps",
          "participation_pct", "impact_bps", "impact_max_bps", "order_delay_sec")
_RANGES = (("half_spread_bps", 0, 500), ("half_spread_ext_bps", 0, 1000), ("min_half_spread", 0, 1),
           ("slippage_bps", 0, 500), ("participation_pct", 0.1, 100), ("impact_bps", 0, 500),
           ("impact_max_bps", 0, 2000))


def parse_fill_rules(j):
    """(rules, "") or (None, why) for {"schema": "virtual_fills/1", "changes": [...]}."""
    if not isinstance(j, dict) or not isinstance(j.get("changes"), list):
        return None, 'no "changes" list'
    v = []
    for c in j["changes"]:
        if not isinstance(c, dict) or not isinstance(c.get("since"), str) or not isinstance(c.get("mode"), str):
            return None, 'a change needs "since" and "mode"'
        for k in c:
            if k not in _KNOWN:
                return None, "unknown key " + k
        s, mode = c["since"], c["mode"]
        d = cal.parse_date(s[:10]) if len(s) == 16 and s[10] == " " else None
        m = re.match(r"^(\d{1,2}):(\d{1,2})$", s[11:]) if d is not None else None
        if m is None or not (0 <= int(m.group(1)) <= 23 and 0 <= int(m.group(2)) <= 59):
            return None, 'since "' + s + '" is not YYYY-MM-DD HH:MM'
        r = FillRules(since=cal.from_et(d, int(m.group(1)) * 60 + int(m.group(2))))
        if v and r.since <= v[-1].since:
            return None, "the changes are not in time order at " + s
        if mode not in ("realistic", "simple"):
            return None, 'mode "' + mode + '" is not realistic or simple'
        r.realistic = mode == "realistic"
        for k, lo, hi in _RANGES:
            if k in c:
                x = c[k]
                if not is_num(x) or not (lo <= x <= hi):
                    return None, k + " is out of range"
                setattr(r, k, float(x))
        if "order_delay_sec" in c:
            x = c["order_delay_sec"]
            if not is_num(x) or not (0 <= x <= 600):
                return None, "order_delay_sec is out of range"
            if x != math.floor(x):
                return None, "order_delay_sec is not a whole number of seconds"
            r.order_delay_sec = int(x)
        v.append(r)
    return v, ""


def fill_rules_json(rules):
    a = []
    for r in rules:
        et = cal.to_et(r.since)
        c = {"since": "%s %02d:%02d" % (cal.iso(et.date), et.minute // 60, et.minute % 60),
             "mode": "realistic" if r.realistic else "simple", "half_spread_bps": r.half_spread_bps,
             "half_spread_ext_bps": r.half_spread_ext_bps, "min_half_spread": r.min_half_spread,
             "slippage_bps": r.slippage_bps, "participation_pct": r.participation_pct,
             "impact_bps": r.impact_bps, "impact_max_bps": r.impact_max_bps}
        if r.order_delay_sec:
            c["order_delay_sec"] = r.order_delay_sec   # written only when set: old snapshots stay as they were
        a.append(c)
    return {"schema": "virtual_fills/1", "changes": a}


def fill_rules_path(prod_data, repo):
    own = os.path.join(prod_data, "etc", "virtual_fills.json") if prod_data else ""
    if own and os.path.exists(own):
        return own
    return os.path.join(repo, "etc", "virtual_fills.json") if repo else ""


def load_fill_rules(path):
    """(rules, "") ; no file: ([], "") (simple); a refused file: (None, why)."""
    if not path or not os.path.exists(path):
        return [], ""
    text = json_io.read_text(path)
    if text is None:
        return [], ""
    try:
        j = json.loads(text)
    except ValueError:
        return None, "not JSON"
    return parse_fill_rules(j)
