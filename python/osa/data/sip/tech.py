# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""tech: the technical confirmation gate: vwap, hold, rvol, higher_lows, extension, rsi and trend checks on a
pick's session bars; the Tech_* columns."""
from osa.data.sip.base import (NAN, close_min, div, f, fk, fmtf, fmtg, for_, get, is_num, jbool, jnum, max_high,
                                np_median, np_pairwise_sum, pct, truthy, vol_sum, where)

TECH_CHECKS = ("vwap", "hold", "rvol", "higher_lows", "extension", "rsi", "trend")
HOLD_NOISE = 0.005
SPANS = {"pre": (4 * 60, 9 * 60 + 30), "regular": (9 * 60 + 30, 16 * 60), "post": (16 * 60, 20 * 60)}


class TechSettings:
    def __init__(self):
        self.gate = True
        self.min_rvol, self.min_hold, self.max_adr, self.max_rsi = 1.5, 0.5, 5.0, 85.0
        self.low_slack, self.min_coverage = 0.002, 0.5
        self.min_bars, self.min_data = 6, 3
        self.required = set(TECH_CHECKS)

    @classmethod
    def from_json(cls, st):
        t = cls()
        t.gate = jbool(st, "tech_gate", True)
        t.min_rvol = jnum(st, "tech_min_rvol", 1.5)
        t.min_hold = jnum(st, "tech_min_hold", 0.5)
        t.max_adr = jnum(st, "tech_max_adr", 5.0)
        t.max_rsi = jnum(st, "tech_max_rsi", 85.0)
        t.low_slack = jnum(st, "tech_low_slack", 0.002)
        t.min_coverage = jnum(st, "tech_min_coverage", 0.5)
        t.min_bars = int(jnum(st, "tech_min_bars", 6))
        t.min_data = int(jnum(st, "tech_min_data", 3))
        req = st.get("tech_required") if isinstance(st, dict) else None
        if isinstance(req, list):
            t.required = set(x for x in req if isinstance(x, str))
        return t


class Check:
    __slots__ = ("state", "value")

    def __init__(self, state="na", value=None):
        self.state, self.value = state, value


class SessionBars:
    def __init__(self):
        self.session, self.all = [], []
        self.prev_close = None
        self.has_session = self.has_all = False


def span_of(ph, day):
    """A276: the regular session ends (and the post session starts) at the day's close: 13:00 on an early close day"""
    lo, hi = SPANS[ph]
    if ph == "regular":
        hi = close_min(day)
    if ph == "post":
        lo = close_min(day)
    return lo, hi


def session_bars(bars, phase, now_s, now_day):
    out = SessionBars()
    if not bars or phase not in SPANS:
        return out
    step = 300.0
    if len(bars) > 2:
        d = [float(bars[i].ts - bars[i - 1].ts) for i in range(1, len(bars))]
        step = min(np_median(d), 3600.0)
    b = where(bars, lambda x: float(x.ts) + step <= float(now_s))
    out.all, out.has_all = b, True
    lo, hi = span_of(phase, now_day)
    span = where(b, lambda x: lo <= x.minute < hi)
    if not span:
        return out
    session = where(span, lambda x: x.day == now_day)
    if not session:
        return out
    t0 = session[0].ts

    def regular_before(x):
        rlo, rhi = span_of("regular", x.day)
        return rlo <= x.minute < rhi and x.ts < t0
    before = where(b, regular_before)
    if before:
        out.prev_close = before[-1].c
    out.session, out.has_session = session, True
    return out


def tech_rvol(session, bars, phase):
    vol = vol_sum(session)
    if not (vol > 0):
        return None
    # A492: the after-hours session is compared from each day's own close on, over the same minutes since it (13:00
    # on an early close day), so an early close is never compared with the regular session of a full day
    day0 = session[0].day
    now_lo = close_min(day0) if phase == "post" else SPANS[phase][0]
    ln = session[-1].minute - now_lo
    daily = {}
    any_ = False
    for b in bars:
        lo = close_min(b.day) if phase == "post" else now_lo
        if lo <= b.minute <= lo + ln and b.day < day0:
            any_ = True
            daily[b.day] = daily.get(b.day, 0.0) + (b.v if b.v == b.v else 0.0)
    d = [daily[k] for k in sorted(daily) if daily[k] > 0]
    if not any_ or not d:
        return None
    return vol / np_median(d)


def higher_lows(lows, slack, min_bars):
    """np.array_split(lows, 3): the last part's low >= the first part's x (1 - slack); -1 when too few."""
    if len(lows) < max(min_bars, 3):
        return -1
    n = len(lows)
    base, extra = n // 3, n % 3
    n0 = base + (1 if extra > 0 else 0)
    start2 = n - base

    def npmin(a, b):
        m = lows[a]
        for i in range(a, b):
            if lows[i] != lows[i]:
                return NAN
            m = min(m, lows[i])
        return m
    first, last = npmin(0, n0), npmin(start2, n)
    return 1 if last >= first * (1 - slack) else 0


def hold_check(ref, high, last, ts):
    c = Check()
    if not ref:
        return c
    if div(high - ref, ref) < HOLD_NOISE:
        if div(last, ref) - 1 < -HOLD_NOISE:
            c.state, c.value = "fail", -1.0
        return c
    held = div(last - ref, high - ref)
    c.state = "pass" if held >= ts.min_hold else "fail"
    c.value = held
    return c


def tech_fail_text(c, value, ts):
    v = float(value) if is_num(value) else NAN
    if c == "vwap":
        return "under VWAP " + fmtf(v, 2) if truthy(value) else "under VWAP"
    if c == "hold":
        return ("gave back the session's gains (holds " + pct(max(v, -1.0), 0, False) + ")") if value is not None \
            else "gains not held"
    if c == "rvol":
        return "RVOL " + fmtf(v, 1) + "x < " + fmtg(ts.min_rvol) + "x"
    if c == "higher_lows":
        return "lower lows"
    if c == "extension":
        return "extended " + fmtf(v, 1) + "x ADR > " + fmtg(ts.max_adr) + "x"
    if c == "rsi":
        return "RSI " + fmtf(v, 0) + " > " + fmtg(ts.max_rsi)
    if c == "trend":
        return "daily trend bearish"
    return c


def tech_reasons(d, ts):
    out = []
    for c in TECH_CHECKS:
        k = d[c]
        if k.state != "pass":
            continue
        v = float(k.value) if is_num(k.value) else NAN
        if c == "vwap":
            out.append("Above VWAP")
        elif c == "hold":
            out.append("holding gains")
        elif c == "rvol":
            out.append("RVOL " + fmtf(v, 1) + "x" if k.value is not None else "RVOL up")
        elif c == "higher_lows":
            out.append("higher lows")
        elif c == "extension":
            out.append("room to " + fmtg(ts.max_adr) + "x ADR (" + fmtf(v, 1) + "x now)")
        elif c == "rsi":
            out.append("RSI " + fmtf(v, 0))
        elif c == "trend":
            out.append("daily trend up" if k.value == "Bullish" else "daily trend not bearish")
    text = ", ".join(out)
    if not text:
        return "No technical confirmation yet"
    ch = text[0]
    return (chr(ord(ch) - 32) if "a" <= ch <= "z" else ch) + text[1:]


def tech_verdict(d, ts):
    failed = [c for c in TECH_CHECKS if d[c].state == "fail" and c in ts.required]
    passed = [c for c in TECH_CHECKS if d[c].state == "pass"]
    known = [c for c in TECH_CHECKS if d[c].state != "na"]
    okv = not failed and len(known) >= ts.min_data
    refusal = ""
    if failed:
        refusal = "technical check failed: " + ", ".join(tech_fail_text(c, d[c].value, ts) for c in failed)
    elif not okv:
        refusal = "insufficient technical data (%d of %d checks have data)" % (len(known), ts.min_data)
    checks = ";".join(c + "=" + d[c].state for c in TECH_CHECKS)
    detail = {c: [d[c].state, d[c].value] for c in TECH_CHECKS}
    return {"Tech_Pass": okv, "Tech_Passed": "%d/%d" % (len(passed), len(known)), "Tech_Checks": checks,
            "Tech_Reasons": tech_reasons(d, ts), "Tech_Refusal": refusal, "Tech_Detail": detail}


def tech_evaluate(row, phase, ts, now_s, now_day, bars):
    """techcheck.evaluate for 'pre' / 'regular' / 'post' (bars: the row's 5 minute bars, possibly None)."""
    d = {c: Check() for c in TECH_CHECKS}
    move = None
    sb = session_bars(bars or [], phase, now_s, now_day)
    n = len(sb.session) if sb.has_session else 0
    sp = SPANS[phase]
    if phase == "regular":      # A492: 13:00 on an early close day
        sp = (sp[0], close_min(now_day))
    if phase == "post":
        sp = (close_min(now_day), sp[1])
    coverage = 0.0
    if n:
        end = sb.session[-1].minute + 5
        slots = max(1.0, float(min(end, sp[1]) - sp[0]) / 5)
        coverage = float(n) / slots
    enough = n >= ts.min_bars
    dense = enough and coverage >= ts.min_coverage
    if n:
        s = sb.session
        last = s[-1].c
        vols, prods, typs = [], [], []
        for b in s:
            v = b.v if b.v == b.v else 0.0
            typ = (b.h + b.l + b.c) / 3
            vols.append(v)
            prods.append(typ * v if b.v == b.v else 0.0)
            typs.append(typ)
        vs, tv, tsum = np_pairwise_sum(vols), np_pairwise_sum(prods), np_pairwise_sum(typs)
        vwap = tv / vs if vs > 0 else tsum / float(len(s))
        if dense:
            d["vwap"] = Check("pass" if last >= vwap else "fail", vwap)
        start, high = s[0].o, max_high(s)
        pc = sb.prev_close
        ref = pc if (pc is not None and pc and phase != "regular") else start
        if enough or phase != "regular":
            d["hold"] = hold_check(ref, high, last, ts)
        rv = tech_rvol(s, sb.all, phase)
        if rv is not None:
            d["rvol"] = Check("pass" if rv >= ts.min_rvol else "fail", rv)
        if dense:
            hl = higher_lows([b.l for b in s], ts.low_slack, ts.min_bars)
            if hl >= 0:
                d["higher_lows"].state = "pass" if hl else "fail"
        if pc is not None and pc:
            move = div(last, pc) - 1
    if d["rvol"].state == "na" and phase == "regular" and enough and fk(row, "RVOL") is not None:
        rv = fk(row, "RVOL")
        d["rvol"] = Check("pass" if rv >= ts.min_rvol else "fail", rv)
    if move is None:
        move = fk(row, "Session_Move") if phase != "regular" else fk(row, "Change")
    adr = for_(row, "ADR_Pct", NAN)
    if adr != adr:
        adr = for_(row, "ATR_Pct", NAN)
    if adr == adr and adr > 0 and move is not None:
        mult = max(move, 0.0) / adr
        d["extension"] = Check("pass" if mult <= ts.max_adr else "fail", mult)
    rsi = fk(row, "RSI_14")
    if rsi is not None:
        d["rsi"] = Check("pass" if rsi <= ts.max_rsi else "fail", rsi)
    dr = get(row, "Direction")
    if isinstance(dr, str) and dr and dr != "Warmup":
        d["trend"] = Check("fail" if dr == "Bearish" else "pass", dr)
    return tech_verdict(d, ts)
