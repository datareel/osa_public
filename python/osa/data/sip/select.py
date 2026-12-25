# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""select: which stocks a SIP run analyzes: the requested tickers, the universe's best `candidates` (all of a seed
list), the top daytrade_gainers of the gainers screen by change, the news hot list's up-rated stocks (then every
other hot stock) and the hot picks of the run's session."""
import functools

from osa.data.sip.base import NAN, jbool, jnum, jstr, session_phase, cint


def up_rating(r):
    return r in ("explode", "up_lot")


def hot_rating(e):
    """the instant check's rating after, else the news rating"""
    a = e.get("rating_after")
    if isinstance(a, str) and a:
        return a
    r = e.get("rating")
    return r if isinstance(r, str) else ""


def _pick_cmp(a, b):
    def manual(p):
        return jstr(p, "source").startswith("manual:")
    ma, mb = manual(a), manual(b)
    if ma != mb:
        return -1 if ma else 1
    pa, pb = jnum(a, "priority", 0.0), jnum(b, "priority", 0.0)
    if pa != pb:
        return -1 if pa > pb else 1
    ca, cb = jstr(a, "created"), jstr(b, "created")
    if ca != cb:
        return -1 if ca < cb else 1
    ta, tb = jstr(a, "ticker"), jstr(b, "ticker")
    return -1 if ta < tb else (1 if tb < ta else 0)


def pick_kind(source):
    """the hot pick kinds by the pick's source (the selection switches sel_picks_<kind>): finviz (finviz:<screen>),
    news (manual:news_hot), premarket (manual:pm_trigger), gap (manual:gap_plan), owner (any other)"""
    if source.startswith("finviz:"):
        return "finviz"
    return {"manual:news_hot": "news", "manual:pm_trigger": "premarket", "manual:gap_plan": "gap"}.get(source, "owner")


def pick_kind_on(st, p):
    if st is None:
        return True
    return jbool(st, "sel_picks_" + pick_kind(jstr(p, "source")), True)


def run_picks(entries, phase, st=None):
    """picks.run_picks: side long, the run's session among the pick's sessions, one per ticker; st: the run's
    settings (the sel_picks_<kind> switches), None = every kind"""
    allp = [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []
    allp = sorted(allp, key=functools.cmp_to_key(_pick_cmp))
    out, seen = [], set()
    for p in allp:
        t = jstr(p, "ticker")
        if not t or t in seen or jstr(p, "side", "long") != "long" or not pick_kind_on(st, p):
            continue
        ins = True
        ss = p.get("sessions")
        if isinstance(ss, list) and ss:
            ins = any(isinstance(x, str) and x == phase for x in ss)
        if not ins:
            continue
        seen.add(t)
        out.append(p)
    return out


class Entry:
    __slots__ = ("origin", "row", "source", "gainer_change")

    def __init__(self, origin="", row=-1, source=""):
        self.origin, self.row, self.source = origin, row, source
        self.gainer_change = NAN


class Selection:
    def __init__(self):
        self.symbols = []
        self.screened = {}
        self.added_gainers, self.added_news_hot, self.added_picks, self.top_gainers = [], [], [], []
        self.added_screen = []
        self.limit = 0


def select(inp):
    s = Selection()
    st = inp.settings
    seen = set()

    def add(t):
        if not t or t in seen:
            return False
        seen.add(t)
        s.symbols.append(t)
        return True
    u = inp.universe
    for r in range(u.size()):
        t = u.cell(r, "Ticker")
        if not t or t in s.screened:
            continue
        s.screened[t] = Entry()
    for r in range(u.size()):
        t = u.cell(r, "Ticker")
        if not t:
            continue
        e = s.screened.setdefault(t, Entry())
        e.origin, e.row, e.source = "universe", r, u.cell(r, "Source")
    s.limit = u.size() if jstr(st, "source") == "seed" else cint(max(0.0, jnum(st, "candidates", 50.0)))
    # sel_active_by hourly_growth: a wider pool of the most active stocks (sel_growth_pool), cut to `candidates` by
    # their hourly volume growth once their bars are read (daytrade.build)
    if jstr(st, "sel_active_by", "avg_volume") == "hourly_growth" and jstr(st, "source") != "seed":
        s.limit = cint(max(0.0, jnum(st, "sel_growth_pool", 150.0)))
    # sel_tickers: the run's own fixed tickers as a list source
    tick = inp.meta.get("tickers") if isinstance(inp.meta, dict) else None
    if jbool(st, "sel_tickers", True) and isinstance(tick, list):
        for t in tick:
            if isinstance(t, str):
                add(t)
    # sel_active_stocks: the universe's most active stocks; sel_movers: the movers screen's rows among them
    active, movers = jbool(st, "sel_active_stocks", True), jbool(st, "sel_movers", True)
    for r in range(min(u.size(), s.limit)):
        mover = "mover" in "".join(chr(ord(ch) + 32) if "A" <= ch <= "Z" else ch for ch in u.cell(r, "Source"))
        if movers if mover else active:
            add(u.cell(r, "Ticker"))
    g = inp.gainers
    ng = cint(jnum(st, "daytrade_gainers", 40.0))
    if not jbool(st, "sel_gainers", True):   # sel_gainers: the top gainers as a list source
        ng = 0
    if not g.empty() and ng > 0 and g.has("Change"):
        chg = [g.num(r, "Change") for r in range(g.size())]

        def cmp(a, b):
            na, nb = chg[a] != chg[a], chg[b] != chg[b]
            if na or nb:
                if not na and nb:
                    return -1
                if not nb and na:
                    return 1
                return 0
            if chg[a] > chg[b]:
                return -1
            if chg[b] > chg[a]:
                return 1
            return 0
        ix = sorted(range(g.size()), key=functools.cmp_to_key(cmp))
        for k in range(min(len(ix), ng)):
            r = ix[k]
            t = g.cell(r, "Ticker")
            s.top_gainers.append(t)
            e = s.screened.get(t)
            if e is None:
                e = Entry("gainers", r, g.cell(r, "Source") or "Finviz gainers")
                s.screened[t] = e
            e.gainer_change = chg[r]
            if add(t):
                s.added_gainers.append(t)
    if jbool(st, "news_hot", True) and jbool(st, "sel_news", True):   # sel_news: strong news as a list source
        for e in inp.news_hot:
            if not isinstance(e, dict) or not isinstance(e.get("symbol"), str):
                continue
            t = e["symbol"]
            if not t or not up_rating(hot_rating(e)):
                continue
            if t not in s.screened:
                s.screened[t] = Entry("news_hot", -1, "News hot")
            if add(t):
                s.added_news_hot.append(t)
        if jbool(st, "news_hot_all", True):
            room, n = cint(jnum(st, "news_hot_all_max", 0.0)), 0
            for e in inp.news_hot:
                if not isinstance(e, dict) or not isinstance(e.get("symbol"), str):
                    continue
                t = e["symbol"]
                if not t:
                    continue
                if room > 0 and n >= room:
                    break
                if t not in s.screened:
                    s.screened[t] = Entry("news_hot", -1, "News hot")
                if add(t):
                    s.added_news_hot.append(t)
                    n += 1
    for p in run_picks(inp.picks, inp.phase or session_phase(inp.now), st):
        t = jstr(p, "ticker")
        if t not in s.screened:
            s.screened[t] = Entry("picks", -1, "Hot pick")
        if add(t):
            s.added_picks.append(t)
    # the active screener's picks (screen.json in the run's inputs, written when an AI screener is in use): every pick
    # is analyzed, its rank kept on its row (Screen_Rank)
    scr = getattr(inp, "screen", None)
    if isinstance(scr, dict) and isinstance(scr.get("picks"), list):
        for p in scr["picks"]:
            t = p if isinstance(p, str) else jstr(p, "symbol")
            if not t:
                continue
            if t not in s.screened:
                s.screened[t] = Entry("screen", -1, "Screen " + jstr(scr, "screener"))
            if add(t):
                s.added_screen.append(t)
    return s


def selection_json(inp, s):
    out = {"stamp": inp.stamp, "phase": session_phase(inp.now), "limit": s.limit, "symbols": s.symbols,
           "top_gainers": s.top_gainers, "added_gainers": s.added_gainers, "added_news_hot": s.added_news_hot,
           "added_picks": s.added_picks}
    if s.added_screen:
        out["added_screen"] = s.added_screen
    ent = {}
    for t in s.symbols:
        e = s.screened.get(t)
        x = {}
        if e is not None:
            x["origin"] = e.origin
            x["source"] = e.source
            if e.gainer_change == e.gainer_change:
                x["gainer_change"] = e.gainer_change
        else:
            x["origin"] = ""
        ent[t] = x
    out["entries"] = ent
    return out
