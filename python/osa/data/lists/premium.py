# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""premium: the SIP premium list (var/osa_sip_run_cpp/premium_effective.json). The SIP plan producer and trader read
it ("price tier: over $X, not premium"), and so does the level map.

Candidates: the seed, then the allowlist, then the stocks of the newest SIP run universe that pass the premium
numbers on the screen (price, ATR $, dollar volume, market cap), not on the denylist and not a 3x pool ETF. Each gets
its daily numbers (14 day ATR $, 20 day dollar volume); the passing ones are ranked seeds first, then by ATR %, then
by ticker, and selected up to premium_max. (The public copy ships no seed: see config.py.)
"""
import json
import math
import os
from dataclasses import dataclass, field

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.lists.common import ascii_upper, commas0, parse_csv, parse_float_text, py_dumps, py_float, py_fsum, \
    py_round2


@dataclass
class UniverseRow:
    ticker: str = ""
    price: float = None
    atr: float = None
    avg_volume: float = None
    market_cap: float = None


@dataclass
class Universe:
    snapshot: str = ""   # the driver run folder name ("" = none)
    have: bool = False
    rows: list = field(default_factory=list)


def universe_from_csv(snapshot, csv_text):
    u = Universe(snapshot=snapshot)
    t = parse_csv(csv_text)
    if not t.rows:
        return u
    u.have = True
    tc, pc, ac, vc, mc = (t.col(c) for c in ("Ticker", "Price", "ATR", "Avg_Volume", "Market_Cap"))

    def num(r, c):
        return parse_float_text(t.cell(r, c)) if c >= 0 else None

    for r in range(len(t.rows)):
        u.rows.append(UniverseRow(ascii_upper(t.cell(r, tc).strip()), num(r, pc), num(r, ac), num(r, vc), num(r, mc)))
    return u


def _run_finished(run):
    """A run that finished: old_osa's driver wrote out/lists.json; the gather writes gather.json last (no "error": the
    inputs are whole). A438 (H12): only old_osa's form was taken, so the list stayed on old_osa's last run."""
    if os.path.exists(os.path.join(run, "out", "lists.json")):
        return True
    text = json_io.read_text(os.path.join(run, "gather.json"))
    if text is None:
        return False
    try:
        g = json.loads(text)
    except ValueError:
        return False
    return isinstance(g, dict) and "error" not in g


def universe_age_days(u, today):
    """Calendar days from the run to today (YYYY-MM-DD); -1: no run."""
    s = u.snapshot
    a = cal.parse_date(s[:4] + "-" + s[4:6] + "-" + s[6:8]) if len(s) >= 8 else None
    b = cal.parse_date(today)
    if a is None or b is None:
        return -1
    return cal.days_from_civil(b) - cal.days_from_civil(a)


def read_universe(osa_data):
    """The newest finished SIP run (var/osa_sip_run_cpp/driver/<stamp> with inputs/universe.csv and gather.json, or
    old_osa's out/lists.json), read only."""
    d = os.path.join(osa_data, "var", "osa_sip_run_cpp", "driver")
    try:
        names = os.listdir(d)
    except OSError:
        names = []
    runs = sorted(n for n in names if os.path.isdir(os.path.join(d, n))
                  and os.path.exists(os.path.join(d, n, "inputs", "universe.csv"))
                  and _run_finished(os.path.join(d, n)))
    if not runs:
        return Universe()
    text = json_io.read_text(os.path.join(d, runs[-1], "inputs", "universe.csv"))
    if text is None:
        return Universe(snapshot=runs[-1])
    return universe_from_csv(runs[-1], text)


@dataclass
class Candidate:
    ticker: str = ""
    market_cap: float = None


def premium_candidates(cfg, u, profile):
    """Seed + allowlist + universe passes, in that order, once each."""
    found = []   # the universe stocks that pass the premium numbers on the screen, first-seen order
    if u.have:
        for r in u.rows:
            if not r.ticker or r.price is None or r.atr is None or r.avg_volume is None:
                continue
            if (r.price >= cfg.premium_min_price and r.atr >= cfg.premium_min_atr_usd
                    and r.avg_volume * r.price >= cfg.premium_min_dollar_volume
                    and (r.market_cap is None or r.market_cap >= cfg.premium_min_market_cap)):
                hit = next((c for c in found if c.ticker == r.ticker), None)
                if hit is None:
                    found.append(Candidate(r.ticker, r.market_cap))
                else:
                    hit.market_cap = r.market_cap   # a repeated ticker keeps its place, its last cap
    order = list(cfg.premium_seed) + list(cfg.premium_allowlist) + [c.ticker for c in found]
    out = []
    for t in order:
        if any(c.ticker == t for c in out) or t in cfg.premium_denylist or t in cfg.etf_pool_3x:
            continue
        fi = next((c for c in found if c.ticker == t), None)
        if fi is not None:
            out.append(Candidate(fi.ticker, fi.market_cap))
        else:
            p = profile.get(t)
            out.append(Candidate(t, p.market_cap if p is not None else None))
    return out


@dataclass
class PremiumMetrics:
    sessions: int = 0
    last_close: float = None
    atr_usd: float = None
    atr_pct: float = None
    dollar_volume: float = None
    last_day: str = ""


def premium_metrics(allbars, atr_days, volume_days):
    bars = [b for b in allbars if all(math.isfinite(x) for x in (b.o, b.h, b.l, b.c, b.v))]
    m = PremiumMetrics()
    if len(bars) < 2:
        return m
    tr = []
    for i in range(1, len(bars)):
        pc = bars[i - 1].c
        tr.append(max(bars[i].h, pc) - min(bars[i].l, pc))
    m.sessions = len(tr)
    m.last_close = bars[-1].c
    m.last_day = bars[-1].day
    r0 = len(tr) - atr_days if len(tr) > atr_days else 0
    recent = tr[r0:]
    m.atr_usd = py_fsum(recent) / float(len(recent))
    if m.last_close > 0:
        m.atr_pct = m.atr_usd / m.last_close * 100
    v0 = len(bars) - volume_days if len(bars) > volume_days else 0
    dv = [b.c * b.v for b in bars[v0:]]
    m.dollar_volume = py_fsum(dv) / float(len(dv))
    return m


def _isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def premium_metrics_from_json(row):
    m = PremiumMetrics()
    s = row.get("sessions", 0)
    m.sessions = int(s) if _isnum(s) else 0
    for k in ("last_close", "atr_usd", "atr_pct", "dollar_volume"):
        v = row.get(k)
        setattr(m, k, float(v) if _isnum(v) else None)
    ld = row.get("last_day", "")
    m.last_day = ld if isinstance(ld, str) else ""
    return m


@dataclass
class PremiumInputs:
    candidates: list = field(default_factory=list)
    metrics: dict = field(default_factory=dict)   # a missing one = no bars
    generated: str = ""
    source: str = ""     # where the bars came from; "; universe <snapshot>" is added
    snapshot: str = ""
    generated_epoch: float = 0.0


def misses(cfg, m, cap):
    """Why a candidate is not on the list ([] = it passes)."""
    if m.sessions < cfg.premium_atr_days:
        return ["%d sessions of bars (needs %d)" % (m.sessions, cfg.premium_atr_days)]
    why = []
    for v, floor, label in ((m.last_close, cfg.premium_min_price, "price"), (m.atr_usd, cfg.premium_min_atr_usd, "ATR $"),
                            (m.dollar_volume, cfg.premium_min_dollar_volume, "dollar volume")):
        if v is None or v < floor:
            why.append("%s %s under %s" % (label, py_float(py_round2(v)) if v is not None else "None", "%g" % floor))
    if cap is not None and cap < cfg.premium_min_market_cap:
        why.append("market cap %.1fB under %gB" % (cap / 1e9, cfg.premium_min_market_cap / 1e9))
    return why


def build_premium_doc(cfg, inp):
    rows = []
    passing = []
    for c in inp.candidates:
        m = inp.metrics.get(c.ticker, PremiumMetrics())
        r = {"c": c, "m": m, "seed": c.ticker in cfg.premium_seed, "in": False, "rank": 0}
        w = misses(cfg, m, c.market_cap)
        r["why"] = "; ".join(w)
        if not w:
            passing.append(len(rows))
        rows.append(r)

    def key(k):
        x = rows[k]
        a = x["m"].atr_pct
        return (not x["seed"], -(a if a is not None and a != 0 else 0.0), x["c"].ticker)

    passing.sort(key=key)
    selected = []
    i = 0
    for k in passing:
        r = rows[k]
        i += 1
        r["rank"] = i
        if len(selected) >= cfg.premium_max:
            r["why"] = "rank %d: no room under premium_max %d" % (i, cfg.premium_max)
            continue
        m = r["m"]
        if m.atr_pct is None:   # a close of 0 passes no price floor, so a passing row always has its ATR %
            r["why"] = "no ATR %"
            continue
        selected.append(r["c"].ticker)
        r["in"] = True
        r["why"] = "%sATR $%.2f (%.1f%%), close %.2f, $%sM a day" % (
            "seed, " if r["seed"] else "", m.atr_usd, m.atr_pct, m.last_close, commas0(m.dollar_volume / 1e6))

    def opt(v):
        return None if v is None else float(v)

    stocks = {}
    for r in rows:
        m = r["m"]
        stocks[r["c"].ticker] = {
            "sessions": int(m.sessions), "last_close": opt(m.last_close), "last_day": m.last_day,
            "atr_usd": opt(m.atr_usd), "atr_pct": opt(m.atr_pct), "dollar_volume": opt(m.dollar_volume),
            "seed": r["seed"], "market_cap": opt(r["c"].market_cap), "in": r["in"],
            "rank": r["rank"] if r["rank"] else None, "why": r["why"]}
    return {"version": 1, "generated": inp.generated, "generated_epoch": float(inp.generated_epoch),
            "source": inp.source + "; universe " + (inp.snapshot or "none"), "params": cfg.premium_params(),
            "selected": selected, "stocks": stocks}


def premium_file_text(doc):
    return py_dumps(doc, 1) + "\n"


_MDAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def period_first_day(today, sessions_needed):
    """The fetch window of both lists: the first day of a "Nmo" period ending today (DateOffset(months=N) - 1 day)."""
    months = max(1, (sessions_needed * 7) // 5 // 30 + 1)
    d = cal.parse_date(today)
    if d is None:
        return ""
    total = d.y * 12 + (d.m - 1) - months
    ny, nm = total // 12, total % 12 + 1
    lim = _MDAYS[nm - 1] + (1 if nm == 2 and ((ny % 4 == 0 and ny % 100 != 0) or ny % 400 == 0) else 0)
    first = cal.Date(ny, nm, min(d.d, lim))
    return cal.iso(cal.civil_from_days(cal.days_from_civil(first) - 1))
