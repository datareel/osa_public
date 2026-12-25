# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The quote snapshots of every listed stock for the news hot path, through the quotes chain as the service
quotes_snapshots_<feed>:
  alpaca_sip   every tradable listed stock (the asset list cached 20 hours), 1000 symbols a request, feed sip or boats
  yfinance     the free backup, partial: the predefined screens and the watch symbols' quotes, in the same shape (sip only)
  alpaca_iex   the IEX feed (sip only)
The answer {SYM: {latestTrade{p,t}, dailyBar{t,c,v,vw}, prevDailyBar{c}}} plus "_source" goes to
market/snapshots/<feed>/<epoch>.json under the output root, the names to market/snapshots/assets.json; the newest
`keep` files are kept."""
import json
import os

from osa.calendar import market as cal
from osa.core import json_io
from osa.data import provider_chain as pc

from . import sources
from .bars import et_day, iso_utc, valid_symbol
from .gainers import err_of, jnum, scan_phase, tradable_assets
from .pyjson import compact
from .yahoo import parse_quotes, parse_screen


class SnapshotsConfig:
    def __init__(self):
        self.yahoo_screens = ["most_actives", "day_gainers", "day_losers", "small_cap_gainers"]
        self.yahoo_count = 100
        self.yahoo_quote_max = 200
        self.keep = 30


class SnapshotsReport:
    def __init__(self):
        self.cycle = pc.CycleReport()
        self.symbols = 0
        self.file = ""


def snapshots_service(feed):
    return "quotes_snapshots_" + feed


def snapshots_skip(feed, now):
    """Why a feed's cycle at now asks nothing ("" = run it): sip outside 04:00-20:00 ET; boats when the overnight
    venue's session is closed (calendar overnight_open: 20:00 ET before a trading day to 04:00 ET of it; no session
    Friday 20:00 to Sunday 20:00 or the night before a holiday)."""
    if feed == "sip":
        return "" if scan_phase(now) != "closed" else "outside the sip session (sip 04:00-20:00 ET)"
    if cal.overnight_open(now):
        return ""
    e = cal.to_et(now)
    if cal.OVERNIGHT_END_MIN <= e.minute < cal.OVERNIGHT_START_MIN:
        return "no overnight session now (the overnight venue trades 20:00-04:00 ET before a trading day)"
    return ("no overnight session: " + cal.iso(cal.overnight_day(now)) +
            " is not a trading day (the overnight venue trades 20:00-04:00 ET only before a trading day)")


def yahoo_snapshot(q):
    """one Yahoo quote row -> one Alpaca-shaped snapshot (None when it has no price)"""
    price, t = jnum(q, "regularMarketPrice"), int(jnum(q, "regularMarketTime"))
    if price <= 0 or t <= 0:
        return None
    last, last_t = price, t
    for pk, tk in (("preMarketPrice", "preMarketTime"), ("postMarketPrice", "postMarketTime")):
        p, pt = jnum(q, pk), int(jnum(q, tk))
        if p > 0 and pt > last_t:
            last, last_t = p, pt
    day0 = cal.from_et(cal.civil_from_days(et_day(t)), 0)
    s = {"latestTrade": {"p": last, "t": iso_utc(last_t)},
         "dailyBar": {"t": iso_utc(day0), "c": price, "v": jnum(q, "regularMarketVolume")}}
    prev = jnum(q, "regularMarketPreviousClose")
    if prev > 0:
        s["prevDailyBar"] = {"c": prev}
    return s


def _alpaca_snaps(f, source, feed, out_root):
    """-> (Attempt, doc, names)"""
    names, why = tradable_assets(f, os.path.join(out_root, "var/osa_sip/cache/alpaca_assets.json"))
    if names is None:
        return pc.Attempt(False, source + ": " + why), None, None
    syms = sorted(names)
    names_doc = {s: names[s] for s in syms}
    doc = {}
    for i in range(0, len(syms), 1000):
        resp = f.get(sources.snapshots_request(source, syms[i:i + 1000], feed if source == "alpaca_sip" else ""))
        if resp.status != 200:
            return pc.Attempt(False, source + ": snapshots " + err_of(resp)), None, None
        try:
            part = json.loads(resp.body)
        except ValueError:
            part = None
        if not isinstance(part, dict):
            return pc.Attempt(False, source + ": snapshots: not an object"), None, None
        for k, v in part.items():
            if isinstance(v, dict):
                doc[k] = v
    if not doc:
        return pc.Attempt(False, source + ": no snapshots"), None, None
    return pc.Attempt(True, ""), doc, names_doc


def _yahoo_snaps(f, c, watch):
    doc, fails = {}, []
    for screen in c.yahoo_screens:
        resp = f.get(sources.yahoo_screen_request(screen, c.yahoo_count))
        ok, rows, why = parse_screen(resp.body) if resp.status == 200 else (False, [], "")
        if resp.status != 200 or not ok:
            fails.append(screen + ": " + (err_of(resp) if resp.status != 200 else why))
            if resp.status in (429, 0):
                break
            continue
        for q in rows:
            sym = q.get("symbol", "") if isinstance(q.get("symbol"), str) else ""
            s = yahoo_snapshot(q)
            if valid_symbol(sym) and s is not None:
                doc[sym] = s
    rest = []
    for s in watch:
        if valid_symbol(s) and s not in doc and len(rest) < c.yahoo_quote_max:
            rest.append(s)
    for i in range(0, len(rest), 50):
        resp = f.get(sources.yahoo_quote_request(rest[i:i + 50]))
        ok, rows, why = parse_quotes(resp.body) if resp.status == 200 else (False, [], "")
        if resp.status != 200 or not ok:
            fails.append("quote: " + (err_of(resp) if resp.status != 200 else why))
            break
        for q in rows:
            sym = q.get("symbol", "") if isinstance(q.get("symbol"), str) else ""
            s = yahoo_snapshot(q)
            if valid_symbol(sym) and s is not None:
                doc[sym] = s
    if not doc:
        return pc.Attempt(False, "yfinance: " + ("; ".join(fails) if fails else "no quotes")), None
    return pc.Attempt(True, ""), doc


def _prune(d, keep):
    try:
        files = [n for n in os.listdir(d) if len(n) > 5 and n.endswith(".json") and n[:-5].isdigit() and n[:-5].isascii()]
    except OSError:
        return
    files.sort(key=lambda n: -int(n[:-5]))
    for n in files[max(keep, 1):]:
        p = os.path.join(d, n)
        if json_io.write_allowed(p):
            try:
                os.remove(p)
            except OSError:
                pass


def snapshots_cycle(chain, f, cfg, out_root, feed, watch, now):
    rep = SnapshotsReport()
    got = {"doc": None, "names": None}

    def fetch(p):
        got["doc"] = got["names"] = None
        if p.name == "alpaca_sip":
            a, got["doc"], got["names"] = _alpaca_snaps(f, p.name, feed, out_root)
            return a
        if feed == "boats":
            return pc.Attempt(False, p.name + ": no overnight venue snapshots (feed boats is alpaca_sip only)")
        if p.name == "alpaca_iex":
            a, got["doc"], got["names"] = _alpaca_snaps(f, p.name, feed, out_root)
            return a
        if p.name == "yfinance":
            a, got["doc"] = _yahoo_snaps(f, cfg, watch)
            return a
        return pc.Attempt(False, p.name + ": no snapshots from this provider")
    rep.cycle = chain.run(now, fetch)
    doc = got["doc"]
    if not rep.cycle.ok or not isinstance(doc, dict):
        return rep
    rep.symbols = len(doc)
    doc["_source"] = rep.cycle.provider
    d = os.path.join(out_root, "market/snapshots", feed)
    path = os.path.join(d, "%d.json" % now)
    if json_io.atomic_write(path, compact(doc) + "\n")[0]:
        rep.file = path
    if got["names"]:
        json_io.atomic_write(os.path.join(out_root, "market/snapshots/assets.json"), compact(got["names"]) + "\n")
    _prune(d, cfg.keep)
    return rep
