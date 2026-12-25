# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The Finviz hot picks feed (A196; the engine's picks_feed.cpp, docs/lists.md "Hot picks"). After each SIP run the
session's top tradable gainers become hot picks of source finviz:<screen> (premarket_gainers, gainers,
afterhours_gainers) for this session, until its end; the feed's own picks of that screen that left the top are removed
(a feed remove drops its own picks only); a ticker with an active pick of another source, or kept out by a manual
remove, is skipped and does not count. The SIP run's caller gives the gainers and the tradable rules; this file only
knows the picks folder."""
import math
import os
from dataclasses import dataclass

from osa.data.lists.common import ascii_upper, commas0, fmt, py_strip
from osa.data.lists.picks import PickError, RequestArgs, append, fold_state, make_request, read_requests, s_of


@dataclass
class Gainer:
    """One row of the session's gainers screen, ranked by change (1 = the biggest gain)."""
    rank: int = 0
    ticker: str = ""
    company: str = ""
    industry: str = ""
    country: str = ""
    price: float = 0.0
    change: float = 0.0
    volume: float = 0.0   # NaN when the screen had none


def rank_gainers(rows):
    """finviz_picks.normalize: Ticker upper case and stripped, the first of a repeated ticker, rows without a change or
    not up dropped, sorted by change (high first; the ticker on a tie), ranked from 1."""
    out, seen = [], set()
    for r in rows:
        r.ticker = ascii_upper(py_strip(r.ticker))
        if not r.ticker or r.ticker in seen:   # drop_duplicates('Ticker'): the first
            continue
        seen.add(r.ticker)
        if math.isnan(r.change) or not r.change > 0:
            continue
        out.append(r)
    out.sort(key=lambda g: (-g.change, g.ticker))
    for i, g in enumerate(out):
        g.rank = i + 1
    return out


def feed_screen(phase):
    return "premarket_gainers" if phase == "pre" else "afterhours_gainers" if phase == "post" else "gainers"


class FeedRules:
    def __init__(self, max_=5, min_change=0.10, why_not=None):
        self.max = max_                 # sip.finviz_picks_max
        self.min_change = min_change    # sip.finviz_picks_min_change
        self.why_not = why_not          # the tradable rules without the change floor: "" = tradable


def feed_why_not(g, rules):
    """The change floor, then rules.why_not (finviz_picks Rules.why_not(row, change_floor=True))."""
    if math.isnan(g.change):
        return "no change"
    if g.change < rules.min_change:
        return "change %+.1f%% under %.0f%%" % (g.change * 100.0, rules.min_change * 100.0)
    return rules.why_not(g) if rules.why_not else ""


def feed(folder, gainers, phase, rules, now, id_suffix=""):
    """finviz_picks.feed on the picks folder at now (one append for every request of the pass):
    {"written": [...], "removed": [...], "kept": [...], "skipped": {ticker: why}}."""
    screen = feed_screen(phase)
    source = "finviz:" + screen
    st = fold_state(read_requests(folder, None), now)
    mine, other, other_source = set(), set(), {}
    for p in st.picks:
        t, src = s_of(p, "ticker"), s_of(p, "source")
        if src == source:
            mine.add(t)
        else:
            other.add(t)
            other_source.setdefault(t, src)
    words = screen.replace("_", " ")
    kept, skipped, want, reqs = [], {}, [], []
    for r in gainers:
        if len(want) >= rules.max:
            break
        t = r.ticker
        why = feed_why_not(r, rules)
        if not why and t in other:
            why = "already a hot pick (%s)" % other_source[t]
        if not why and isinstance(st.blocked, dict) and t in st.blocked:
            why = "removed by hand"
        if why:
            skipped[t] = why
            continue
        want.append(t)
        if t in mine:
            kept.append(t)
            continue
        reason = "Finviz %s #%d: %+.1f%%, volume %s, $%s" % (words, r.rank, r.change * 100.0, commas0(r.volume),
                                                          fmt("%.2f", r.price))
        try:
            reqs.append(make_request(RequestArgs(ticker=t, action="add", side="long", reason=reason, source=source,
                                                 expires=phase, sessions=phase, id_suffix=id_suffix), now))
        except PickError as e:
            want.pop()
            skipped[t] = str(e)
    wanted = set(want)
    removed = []
    for t in sorted(mine):   # sorted(mine - set(want))
        if t not in wanted:
            reqs.append(make_request(RequestArgs(ticker=t, action="remove", side="long",
                                                 reason="left the Finviz top %d" % rules.max, source=source,
                                                 expires=phase, id_suffix=id_suffix), now))
            removed.append(t)
    if reqs:
        append(folder, reqs, now)
    written = [s_of(q, "ticker") for q in reqs if s_of(q, "action") == "add"]
    return {"written": written, "removed": removed, "kept": kept, "skipped": skipped}


def feed_switch(run_dir):
    """The switch (finviz_picks.switch, file part): <run dir>/finviz_picks.off, else finviz_picks.on, else off (run
    dir: <output root>/var/osa_sip_run_cpp). (on, why)."""
    if os.path.exists(run_dir + "/finviz_picks.off"):
        return False, "finviz_picks.off"
    if os.path.exists(run_dir + "/finviz_picks.on"):
        return True, "finviz_picks.on"
    return False, "default"
