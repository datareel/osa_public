# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""hv_universe: a core's universe from the hourly volume picks (sel_universe "hourly_volume"; the engine's
sip_hv_universe.h, docs/sip_plan.md "Hourly volume universe").

The run's inputs carry the newest picks (hv_picks.json, hv_picks/1). With sel_universe "hourly_volume" a core's run
lists from them alone:
  - the universe is the picks, in their order: Source "Hourly volume", Pre_Score 100, Price / Change / Volume /
    Avg_Volume from the picks; candidates = the picks' count;
  - the gainers are kept only when they are picks or have strong news (explode / up_lot in the news hot list);
  - sel_hv_x_score (default true): the picks' x_score settings replace the run's, so the list keeps the picks' order.
Without picks the universe is empty. The default ("screener") changes nothing."""
from osa.data.sip.base import Table, jbool, jstr
from osa.data.sip.select import hot_rating, up_rating


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _dump_float(x):
    return repr(float(x))


def hv_cell(v):
    if isinstance(v, str):
        return v
    if isinstance(v, int) and not isinstance(v, bool):
        return str(v) + ".0"
    if _is_num(v):
        return _dump_float(v)
    return ""


def apply_hv_universe(inp):
    """in place; the number of picks used, -1 when the core's universe is not "hourly_volume\""""
    if jstr(inp.settings, "sel_universe", "screener") != "hourly_volume":
        return -1
    hv = inp.hv_picks if isinstance(inp.hv_picks, dict) else None
    picks = hv["picks"] if hv is not None and isinstance(hv.get("picks"), list) else []
    u = Table()
    u.columns = list(inp.universe.columns)
    for c in ("Ticker", "Price", "Change", "Volume", "Avg_Volume", "Rel_Volume", "Source", "Pre_Score"):
        if c not in u.columns:
            u.columns.append(c)
    u.index = {c: i for i, c in enumerate(u.columns)}
    keep = set()
    for p in picks:
        if not isinstance(p, dict):
            continue
        t = jstr(p, "symbol")
        if not t or t in keep:
            continue
        keep.add(t)
        row = [""] * len(u.columns)

        def put(c, v):
            row[u.index[c]] = v
        put("Ticker", t)
        put("Price", hv_cell(p.get("price")))
        put("Change", hv_cell(p.get("change")))
        dv, av = p.get("day_volume"), p.get("avg_volume")
        put("Volume", hv_cell(dv))
        put("Avg_Volume", hv_cell(av))
        if _is_num(dv) and _is_num(av) and av > 0:
            put("Rel_Volume", _dump_float(dv / av))
        put("Source", "Hourly volume")
        put("Pre_Score", "100.0")
        u.rows.append(row)
    for e in inp.news_hot:     # the gainers: the picks and the stocks with strong news
        if isinstance(e, dict) and isinstance(e.get("symbol"), str) and up_rating(hot_rating(e)):
            keep.add(e["symbol"])
    g = Table()
    g.columns = list(inp.gainers.columns)
    g.index = dict(inp.gainers.index)
    g.rows = [inp.gainers.rows[r] for r in range(inp.gainers.size()) if inp.gainers.cell(r, "Ticker") in keep]
    inp.universe = u
    inp.gainers = g
    inp.settings = dict(inp.settings)
    inp.settings["candidates"] = float(len(u.rows))
    if jbool(inp.settings, "sel_hv_x_score", True) and hv is not None and isinstance(hv.get("x_score"), dict):
        inp.settings["x_score"] = hv["x_score"]
    return len(u.rows)
