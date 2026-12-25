# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""shorts: the short day trade list: the day trade top list mirrored for the short side, written only for a core
whose settings carry short_top > 0 (0, the default, writes nothing).

Levels, from the same daily profile the long plan uses, from the reference price (else the last close):
  Short entry   reference x (1 + run-up 50th percentile)
  Short add     reference x (1 + run-up 70th percentile)
  Stop (cover)  reference x (1 + run-up 95th percentile), at least 0.25 ATR over the add
  Cover 1..4    reference x (1 - dip 40th / 75th / 90th percentile), the fourth 0.25 ATR under the third
Short score (0-100): move 25, volume 15, catalyst 15, momentum 15, setup 10, fade 10, price 10, minus the squeeze
and trend penalties. Rules based automation from public market data, not financial advice."""
from osa.data.sip.base import (NAN, f0, fk, get, isnan, make_table, py_obj_str, py_round, r4or2, round4, to_csv,
                                truthy, write_file, ymd_iso)
from osa.data.sip.daytrade import DILUTION_RE, next_session, steps
from osa.data.sip.derived import derived_table

CSV_COLUMNS = [
    "ST_Rank", "Side", "Session_Day", "Session_Phase", "Ticker", "Company", "Short_Score", "Squeeze_Risk",
    "Short_Entry", "Short_Add", "Stop_Cover", "Average_Short", "Cover_Target_1", "Cover_Target_2",
    "Cover_Target_3", "Cover_Target_4", "Reward_Risk", "Risk_From_Average_Pct", "Reference_Price",
    "Close", "Change", "RVOL", "ATR_Pct", "ATR_14", "RSI_14", "Direction", "Short_Warnings", "Reasons",
    "ST_Move", "ST_Volume", "ST_Catalyst", "ST_Momentum", "ST_Setup", "ST_Fade", "ST_Price", "ST_Penalty"]


def f_or(r, k, d):
    v = fk(r, k)
    return v if (v is not None and v != 0) else d


def text_of(v):
    if not truthy(v):
        return ""
    if isnan(v):
        return "nan"
    return py_obj_str(v)


def eq_text(r, k, s):
    v = get(r, k)
    return isinstance(v, str) and v == s


def _st(pairs):
    return [(float(a), float(b)) for a, b in pairs]


_MOVE = _st([(0.10, 25), (0.07, 20), (0.05, 14), (0.03, 8), (0, 3)])
_VOL = _st([(5, 15), (3, 12), (2, 9), (1.5, 5)])
_MOM = _st([(0.05, 15), (0.02, 10), (0.000001, 5)])


def _min(v):
    m = v[0]
    for x in v[1:]:
        if x < m:
            m = x
    return m


def _max(v):
    m = v[0]
    for x in v[1:]:
        if m < x:
            m = x
    return m


def short_score(r):
    ext = [v for v in (fk(r, "PM_Change"), fk(r, "AH_Change")) if v is not None]
    drop = _min(ext) if ext else None
    price = f_or(r, "Reference_Price", f_or(r, "Close", 0.0))
    headline = text_of(get(r, "Latest_News")) + " " + text_of(get(r, "News_Tags"))
    rsi, adr = fk(r, "RSI_14"), fk(r, "ADR_Pct")
    ups = list(ext)
    c = fk(r, "Change")
    if c is not None:
        ups.append(c)
    up_move = _max(ups) if ups else None
    st_move = steps(fk(r, "Dip_P75"), _MOVE)
    st_volume = steps(fk(r, "RVOL"), _VOL)
    st_catalyst = 15.0 if DILUTION_RE.search(headline) else (6.0 if truthy(get(r, "News_Count")) else 0.0)
    if drop is not None and drop < 0:
        st_momentum = steps(-drop, _MOM)
    else:
        cl = f_or(r, "Close_Location", 1.0)
        st_momentum = 8.0 if cl <= 0.2 else 4.0 if cl <= 0.4 else 0.0
    st_setup = py_round(10 * f_or(r, "Setup_Score", 0.0) / 40, 1) if eq_text(r, "Side", "Short") else 0.0
    st_fade = ((5.0 if (rsi is not None and rsi >= 75) else 0.0) +
               (5.0 if (up_move is not None and adr is not None and adr != 0 and up_move >= 2 * adr) else 0.0))
    st_price = (10.0 if 1 <= price < 10 else 7.0 if 10 <= price < 20 else 3.0 if 20 <= price < 50 else 0.0)
    warnings = []
    penalty = 0.0
    si = f_or(r, "Short_Percent_Of_Float", 0.0)
    flt = f_or(r, "Float_Shares", 1e12)
    if si >= 0.20 or flt < 10e6:
        warnings.append("Squeeze risk (short interest %.0f%% of the float, float %.0fM): a short can be run over "
                        "fast; small size, firm stop" % (si * 100, flt / 1e6))
        penalty += 12
    if eq_text(r, "Direction", "Bullish"):
        warnings.append("The daily trend is bullish: only a quick fade, no holding")
        penalty += 10
    total = max(0.0, st_move + st_volume + st_catalyst + st_momentum + st_setup + st_fade + st_price - penalty)
    risk = "High" if (penalty >= 12 or len(warnings) >= 2) else "Moderate" if warnings else "Low"
    r["Short_Score"] = py_round(total, 1)
    r["ST_Penalty"] = penalty
    r["ST_Move"] = st_move
    r["ST_Volume"] = st_volume
    r["ST_Catalyst"] = st_catalyst
    r["ST_Momentum"] = st_momentum
    r["ST_Setup"] = st_setup
    r["ST_Fade"] = st_fade
    r["ST_Price"] = st_price
    r["Squeeze_Risk"] = risk
    r["Short_Warnings"] = warnings


def short_plan(r):
    p0 = f_or(r, "Reference_Price", f_or(r, "Close", 0.0))
    if p0 == 0:
        return False
    atr = f_or(r, "ATR_14", 0.0)

    def g(k):
        return max(f_or(r, k, 0.0), 0.0)
    entry = p0 * (1 + g("Runup_P50"))
    add = max(p0 * (1 + g("Runup_P70")), entry + 0.1 * atr)
    stop = max(p0 * (1 + g("Runup_P95")), add + 0.25 * atr)
    cv = [p0 * (1 - g("Dip_P40")), p0 * (1 - g("Dip_P75")), p0 * (1 - g("Dip_P90")), 0.0]
    cv[0] = min(cv[0], entry - 0.25 * atr)
    for i in (1, 2):
        cv[i] = min(cv[i], cv[i - 1] - 0.1 * atr)
    cv[3] = cv[2] - 0.25 * atr
    cv = [max(x, 0.01) for x in cv]
    avg = (entry + add) / 2
    risk = stop - avg
    r["Reference_Price"] = r4or2(p0)
    r["Short_Entry"] = r4or2(entry)
    r["Short_Add"] = r4or2(add)
    r["Stop_Cover"] = r4or2(stop)
    r["Average_Short"] = r4or2(avg)
    for i in range(4):
        r["Cover_Target_%d" % (i + 1)] = r4or2(cv[i])
    r["Risk_From_Average_Pct"] = py_round(stop / avg - 1, 4) if avg != 0 else NAN
    r["Reward_Risk"] = py_round((avg - cv[1]) / risk, 2) if risk > 0 else NAN
    return True


def build(rows, S, c, phase):
    """the short_top best with Short_Score short_min_score or more, best first; [] when short_top is 0"""
    top = int(S.num("short_top", 0))
    if top <= 0:
        return []
    floor, min_price = S.num("short_min_score", 40.0), S.num("min_price", 0.0)
    session_day = next_session(c)[0]
    out = []
    for src in rows:
        price = f_or(src, "Reference_Price", f_or(src, "Close", 0.0))
        if not (price > 0) or price < min_price:   # no price: bad data
            continue
        r = {k: v for k, v in src.items() if not k.startswith("_")}
        short_score(r)
        if not short_plan(r):
            continue
        if not truthy(get(r, "Short_Entry")) or f0(r, "Short_Score") < floor:
            continue
        out.append(r)

    def tk(r):
        t = get(r, "Ticker")
        return t if isinstance(t, str) else ""
    out.sort(key=lambda r: (-f0(r, "Short_Score"), tk(r)))
    out = out[:top]
    for i, r in enumerate(out):
        r["ST_Rank"] = i + 1
        r["Side"] = "short"
        r["Session_Day"] = ymd_iso(session_day)
        r["Session_Phase"] = phase
    return out


def frame(rows):
    """the CSV columns present, the warnings joined with " | ", round(4)"""
    if not rows:
        return make_table([], CSV_COLUMNS)
    rs, present = [], set()
    for r in rows:
        o = dict(r)
        w = get(r, "Short_Warnings")
        if isinstance(w, list):
            o["Short_Warnings"] = " | ".join(w)
        present.update(o.keys())
        rs.append(o)
    t = make_table(rs, [c for c in CSV_COLUMNS if c in present])
    round4(t)
    return t


def write(data, rows, phase, stamp, archive=True):
    t = frame(rows)
    body, derived = to_csv(t), to_csv(derived_table(t))   # A226: the derived-only copy (derived.py)
    ok = True
    for name in ("sip_daytrade_short_top10", "sip_daytrade_short_top10_" + phase):
        ok = write_file(data + "/screeners/sip/reports/" + name + ".csv", body) and ok
        ok = write_file(data + "/screeners/sip/reports/" + name + "_derived.csv", derived) and ok
        if archive:
            ok = write_file(data + "/screeners/sip/reports/archive/" + name + "_" + stamp + ".csv", body) and ok
    return ok
