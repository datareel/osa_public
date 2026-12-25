# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""etf: the SIP day trade ETF list (var/osa_sip_run_cpp/etf_effective.json). The SIP plan producer and trader read it
("only fast 3x ETFs are day traded").

Each 3x pool ETF gets speed numbers from its daily bars: ATR % and intraday range % over etf_lookback sessions, the
ATR % over etf_norm_lookback for the norm, speed_ratio = ATR / norm, speed_score = (ATR + range) / 2 * ratio. One
that passes the floors (sessions, average volume, dollar volume, ATR %, range %) and is a 3x fund by its name (or a
reviewed override) is ranked by speed; the fastest are selected up to etf_max, a bull/bear pair together.
"""
import json
import math
import re
from dataclasses import dataclass, field

from osa.core import json_io
from osa.data.lists.common import ascii_upper, commas0, py_dumps, py_float, py_fsum, py_round2

# ticker -> (sector, the other side of its pair): public fund facts
POOL_INFO = {
    "SOXL": ("Semiconductors", "SOXS"), "SOXS": ("Semiconductors", "SOXL"),
    "TECL": ("Technology", "TECS"), "TECS": ("Technology", "TECL"),
    "TQQQ": ("Nasdaq 100", "SQQQ"), "SQQQ": ("Nasdaq 100", "TQQQ"),
    "SPXL": ("S&P 500", "SPXS"), "SPXS": ("S&P 500", "SPXL"),
    "UPRO": ("S&P 500", "SPXU"), "SPXU": ("S&P 500", "UPRO"),
    "UDOW": ("Dow 30", "SDOW"), "SDOW": ("Dow 30", "UDOW"),
    "TNA": ("Small caps", "TZA"), "TZA": ("Small caps", "TNA"),
    "URTY": ("Small caps", "SRTY"), "SRTY": ("Small caps", "URTY"),
    "LABU": ("Biotech", "LABD"), "LABD": ("Biotech", "LABU"),
    "FNGU": ("FANG+", "FNGD"), "FNGD": ("FANG+", "FNGU"),
    "BULZ": ("FANG & Innovation", "BERZ"), "BERZ": ("FANG & Innovation", "BULZ"),
    "GDXU": ("Gold miners", "GDXD"), "GDXD": ("Gold miners", "GDXU"),
    "YINN": ("China", "YANG"), "YANG": ("China", "YINN"),
    "OILU": ("Oil & gas E&P", "OILD"), "OILD": ("Oil & gas E&P", "OILU"),
    "NRGU": ("Big oil", ""), "WTID": ("Energy", ""),
    "FAS": ("Financials", "FAZ"), "FAZ": ("Financials", "FAS"),
    "DPST": ("Regional banks", ""),
    "EDC": ("Emerging markets", "EDZ"), "EDZ": ("Emerging markets", "EDC"),
    "TMF": ("20+ year Treasuries", "TMV"), "TMV": ("20+ year Treasuries", "TMF"),
    "DRN": ("Real estate", "DRV"), "DRV": ("Real estate", "DRN"),
    "CURE": ("Healthcare", ""), "PILL": ("Pharma", ""), "NAIL": ("Homebuilders", ""), "RETL": ("Retail", ""),
    "KORU": ("South Korea", ""), "WEBL": ("Internet", ""), "DFEN": ("Aerospace & defense", ""),
    "SHNY": ("Gold", ""), "HIBS": ("S&P 500 high beta", ""), "UTSL": ("Utilities", ""), "JETD": ("Airlines", ""),
}


def norm_name(s):
    """ASCII lower case, runs of ASCII white space as one space, trimmed."""
    words = re.split(r"[ \t\n\v\f\r]+", s)
    return " ".join(ascii_lower(w) for w in words if w)


def ascii_lower(s):
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)


_A = re.ASCII
_FACTOR = re.compile(r"(\d+(?:\.\d+)?)\s*x\b", _A)
_PERCENT = re.compile(r"\b(\d{3})%", _A)
_LEVERAGED_N = re.compile(r"\b(\d+(?:\.\d+)?)\s+leveraged\b", _A)
_ULTRAPRO = re.compile(r"\bultra\s?pro\b", _A)
_ULTRASHORT = re.compile(r"\bultrashort\b", _A)
_ULTRA = re.compile(r"\bultra\b", _A)
_SHORTW = re.compile(r"\bshort\b", _A)
_SHORT_NOT_INVERSE = re.compile(
    r"\bshort[\s-]*(term|duration|maturity|income|dated|government|bond|treasury|municipal|fixed)\b|long\s*/\s*short"
    r"|\bshort\s+option\b", _A)
_FACTOR_SHORT = re.compile(r"\d(?:\.\d+)?\s*x\s+(daily\s+)?short\b|\bshort\b[^,;]*?\b\d(?:\.\d+)?\s*x\b", _A)
_INVERSE_WORD = re.compile(r"\b(bear|bearish|inverse)\b", _A)
_LEVERAGE_WORD = re.compile(r"\b(leveraged|daily\s+target|bull|bear)\b", _A)
_ISSUER_LEVER = re.compile(r"\b(daily|long|short)\b", _A)
_LEVERED = re.compile(r"\b(leveraged|daily)\b", _A)
_ISSUER = re.compile(r"^(direxion|graniteshares|leverage\s+shares|defiance\s+daily|tradr|t-rex|microsectors|max\b)", _A)


def _alnum(c):
    return c.isascii() and c.isalnum()


def leverage_from_name(company):
    """The leverage a fund's name says: (leverage, inverse, note)."""
    n = norm_name(company)
    have = sign_minus = False
    lev, note = 0.0, ""
    for m in _FACTOR.finditer(n):
        s = m.start()
        if s > 0 and (n[s - 1].isdigit() and n[s - 1].isascii() or n[s - 1] == "."):
            continue   # part of a bigger number
        lev = float(m.group(1))
        have = True
        sign_minus = s > 0 and n[s - 1] == "-" and (s == 1 or not _alnum(n[s - 2]))
        note = "name factor " + m.group(0)
        break
    if not have:
        m = _PERCENT.search(n)
        if m:
            lev, have, note = float(m.group(1)) / 100.0, True, "name " + m.group(0)
    if not have:
        m = _LEVERAGED_N.search(n)
        if m:
            lev, have, note = float(m.group(1)), True, "name " + m.group(0)
    proshares = n.startswith("proshares")
    durational = bool(_SHORT_NOT_INVERSE.search(n))
    inverse = sign_minus or bool(_INVERSE_WORD.search(n))
    if proshares:
        if _ULTRAPRO.search(n):
            if not have:
                lev, have, note = 3.0, True, "ProShares UltraPro"
            if _SHORTW.search(n):
                inverse = True
        elif _ULTRASHORT.search(n):
            if not have:
                lev, have, note = 2.0, True, "ProShares UltraShort"
            inverse = True
        elif _ULTRA.search(n):
            if not have:
                lev, have, note = 2.0, True, "ProShares Ultra"
        elif _SHORTW.search(n):
            if not have:
                lev, have, note = 1.0, True, "ProShares Short"
            inverse = True
    if not inverse and have and not durational and _FACTOR_SHORT.search(n):
        inverse = True
    issuer = bool(_ISSUER.search(n)) and bool(_ISSUER_LEVER.search(n))
    looks = bool(_LEVERAGE_WORD.search(n)) or issuer or inverse
    if not have:
        if inverse and not _LEVERED.search(n) and not issuer:
            lev, note = 1.0, "inverse word, no factor: 1x"
        elif looks:
            lev, note = 0.0, "looks leveraged, no factor"
        else:
            lev, note = 1.0, "no leverage words"
    return lev, inverse, note


@dataclass
class EtfClass:
    etf: bool = False
    inverse: bool = False
    leverage: float = 1.0
    source: str = "none"
    note: str = "not a fund"


@dataclass
class Override:
    leverage: float = 0.0
    inverse: bool = False
    note: str = ""


def _isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def load_overrides(path):
    """The reviewed overrides file ({TICKER: {leverage, inverse, note}}; keys starting "_" skipped); {} when missing
    or bad."""
    out = {}
    text = json_io.read_text(path)
    if text is None:
        return out
    try:
        doc = json.loads(text)
    except ValueError:
        return out
    if not isinstance(doc, dict):
        return out
    for k in sorted(doc):
        v = doc[k]
        if k.startswith("_") or not isinstance(v, dict):
            continue
        lev = v.get("leverage")
        if not _isnum(lev) or lev < 0:
            continue
        note = v.get("note")
        out[ascii_upper(k.strip())] = Override(abs(float(lev)), v.get("inverse") is True,
                                               note if isinstance(note, str) else "")
    return out


def classify_fund(ticker, company, ov):
    """The class of a fund by its override, else by its name (every pool name is a fund)."""
    c = EtfClass(etf=True)
    o = ov.get(ascii_upper(ticker.strip()))
    if o is not None:
        c.leverage, c.inverse, c.source = o.leverage, o.inverse, "override"
        c.note = o.note or "override"
        return c
    c.leverage, c.inverse, c.note = leverage_from_name(company)
    c.source = "name"
    return c


# ---------------- the numbers ----------------

@dataclass
class EtfMetrics:
    sessions: int = 0
    atr_pct: float = None
    range_pct: float = None
    avg_volume: float = None
    dollar_volume: float = None
    norm_atr_pct: float = None
    speed_ratio: float = None
    speed_score: float = None
    last_close: float = None
    last_day: str = ""


def _mean(v):
    return py_fsum(v) / float(len(v))


def tail_from(n, k):
    """a[-k:] of n items: the first index."""
    return 0 if k <= 0 else (n - k if n > k else 0)


def _finite(*xs):
    return all(math.isfinite(x) for x in xs)


def etf_metrics(allbars, lookback, norm_lookback):
    bars = [b for b in allbars if _finite(b.o, b.h, b.l, b.c, b.v)]
    m = EtfMetrics()
    if len(bars) < 2:
        return m
    # true range % per session (none when the previous close is not positive: it keeps its place in the windows)
    tr = []
    for i in range(1, len(bars)):
        pc = bars[i - 1].c
        if pc > 0:
            tr.append((max(bars[i].h, pc) - min(bars[i].l, pc)) / pc * 100)
        else:
            tr.append(None)
    r0 = tail_from(len(bars), lookback)
    rtr = [x for x in tr[tail_from(len(tr), lookback):] if x is not None]
    ntr = [x for x in tr[tail_from(len(tr), norm_lookback):] if x is not None]
    rng, vol, dv = [], [], []
    for b in bars[r0:]:
        if b.o > 0:
            rng.append((b.h - b.l) / b.o * 100)
        vol.append(b.v)
        dv.append(b.c * b.v)
    nrecent = len(bars) - r0
    m.sessions = min(nrecent, len(rtr))
    m.last_close = bars[-1].c
    m.last_day = bars[-1].day
    if rtr:
        m.atr_pct = _mean(rtr)
    if ntr:
        m.norm_atr_pct = _mean(ntr)
    if rng:
        m.range_pct = _mean(rng)
    m.avg_volume = py_fsum(vol) / float(nrecent)
    m.dollar_volume = py_fsum(dv) / float(nrecent)
    if m.atr_pct is not None and m.norm_atr_pct is not None and m.norm_atr_pct != 0:
        m.speed_ratio = m.atr_pct / m.norm_atr_pct
    if m.atr_pct is not None and m.range_pct is not None and m.speed_ratio is not None:
        m.speed_score = (m.atr_pct + m.range_pct) / 2 * m.speed_ratio
    return m


_METRIC_KEYS = ("atr_pct", "range_pct", "avg_volume", "dollar_volume", "norm_atr_pct", "speed_ratio", "speed_score",
                "last_close")


def etf_metrics_json(m):
    d = {"sessions": int(m.sessions), "last_day": m.last_day}
    for k in _METRIC_KEYS:
        v = getattr(m, k)
        d[k] = None if v is None else float(v)
    return d


def etf_metrics_from_json(row):
    """A row of an etf_effective.json."""
    m = EtfMetrics()
    s = row.get("sessions", 0)
    m.sessions = int(s) if _isnum(s) else 0
    for k in _METRIC_KEYS:
        v = row.get(k)
        setattr(m, k, float(v) if _isnum(v) else None)
    ld = row.get("last_day", "")
    m.last_day = ld if isinstance(ld, str) else ""
    return m


@dataclass
class EtfInputs:
    metrics: dict = field(default_factory=dict)    # per pool ETF (a missing one = no bars)
    names: dict = field(default_factory=dict)      # Ticker -> Company from the newest profile table
    overrides: dict = field(default_factory=dict)
    generated: str = ""
    source: str = ""
    generated_epoch: float = 0.0


def build_etf_doc(cfg, inp):
    """The whole etf_effective.json document."""
    pool = cfg.etf_pool_3x
    lb = cfg.etf_lookback
    rows = {}
    passing = []
    for t in pool:
        m = etf_metrics_json(inp.metrics.get(t, EtfMetrics()))
        sector, pair = POOL_INFO.get(t, ("Other", ""))
        m["sector"] = sector
        m["pair"] = pair if pair and pair in pool else ""
        m["in"] = False
        m["rank"] = None
        why = []
        if t in inp.names:
            c = classify_fund(t, inp.names[t], inp.overrides)
            m["company"] = inp.names[t]
            if c.leverage != 3.0:
                why.append("not a 3x fund by its name (" + c.note + ")")
        sessions = m["sessions"]
        if sessions < lb:
            why.append("%d sessions of bars (needs %d)" % (sessions, lb))
        else:
            for key, label, floor in (("avg_volume", "average volume", float(cfg.etf_min_avg_volume)),
                                      ("dollar_volume", "dollar volume", float(cfg.etf_min_dollar_volume)),
                                      ("atr_pct", "ATR %", cfg.etf_min_atr_pct),
                                      ("range_pct", "intraday range %", cfg.etf_min_intraday_range_pct)):
                v = m[key]
                if v is None or v < floor:
                    val = "None" if v is None else py_float(py_round2(v))
                    why.append("%s %s under %s" % (label, val, "%g" % floor))
        m["why"] = "; ".join(why)
        rows[t] = m
        if not why and m["speed_score"] is not None:
            passing.append(t)
    passing.sort(key=lambda a: (-rows[a]["speed_score"], a))
    for i, t in enumerate(passing):
        rows[t]["rank"] = i + 1
    selected = []
    cap = cfg.etf_max
    nlb = str(cfg.etf_norm_lookback)
    for t in passing:
        if t in selected:
            continue
        pair = rows[t]["pair"]
        unit = [t, pair] if pair and pair in passing and pair not in selected else [t]
        if len(selected) + len(unit) > cap:
            rows[t]["why"] = "speed rank %d: no room under etf_max %d%s" % (
                rows[t]["rank"], cap, " for the %s/%s pair" % (t, pair) if len(unit) == 2 else "")
            continue
        for u in unit:
            selected.append(u)
            r = rows[u]
            r["in"] = True
            r["why"] = ("speed rank %d (%.2f): ATR %.1f%%, range %.1f%%, x%.2f its %s session norm, $%sM a day%s" % (
                r["rank"], r["speed_score"], r["atr_pct"], r["range_pct"], r["speed_ratio"], nlb,
                commas0(r["dollar_volume"] / 1e6), "; kept with its pair " + t if u != t else ""))
    return {"version": 1, "generated": inp.generated, "generated_epoch": float(inp.generated_epoch),
            "source": inp.source, "params": cfg.etf_params(), "selected": selected, "etfs": rows}


def etf_file_text(doc):
    """json.dumps(indent=1, sort_keys=True) + "\\n"."""
    return py_dumps(doc, 1) + "\n"
