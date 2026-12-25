# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""regress: the SIP regression's corrections on a pick: score offset (+ feature points on the day list) and the
buy / target / stop factors on the levels. The corrections document is a run input (corrections.json: the fit in
effect at the run's time, with the human override applied) and the caps come with it."""
import math

from osa.data.sip.base import (NAN, clamp, div, fk, fmtf, fmtpf, get, is_num, jnum, num_or_nan, py_round, pystr,
                                r4or2, rstr, truthy)


def feature_value(name, r, warning_count):
    if name == "RVOL":
        v = fk(r, "RVOL")
        return math.log1p(max(v if v is not None else 0.0, 0.0))
    if name == "Warning_Count":
        return warning_count
    if name == "High_Collapse_Risk":
        return 1.0 if rstr(r, "Collapse_Risk") == "High" else 0.0
    if name in ("ATR_Pct", "Runup_P70", "Gain_To_Peak_Pct", "Reward_Risk", "PM_Change", "AH_Change"):
        return fk(r, name)
    return None


def feature_points(row, fit, caps):
    feats = fit.get("features") if isinstance(fit, dict) else None
    if not truthy(feats) or not truthy(get(fit, "features_active")):
        return 0.0
    w = get(row, "Warnings")
    count = 0.0
    if isinstance(w, list):
        count = float(len(w))
    else:
        s = pystr(w) if truthy(w) else ""
        for part in s.split(";"):
            if part.strip(" \t\n\r"):
                count += 1
    each, tot, total = jnum(caps, "feature_each", 4.0), jnum(caps, "feature_total", 8.0), 0.0
    for name, fe in feats.items():
        sd = num_or_nan(fe.get("sd")) if truthy(get(fe, "sd")) else 0.0
        if not (sd > 0):
            continue
        v = feature_value(name, row, count)
        if v is None:
            continue
        z = clamp((v - num_or_nan(fe.get("mean"))) / sd, -3.0, 3.0)
        total += clamp(num_or_nan(fe.get("points_per_sd")) * z, -each, each)
    return clamp(total, -tot, tot)


def regress_levels(row, dip, tgt, stp, notes):
    ref, buy, add, stop = fk(row, "Reference_Price"), fk(row, "Buy_Start"), fk(row, "Add_Price"), fk(row, "Stop_Exit")
    targets = [fk(row, "Sell_Target_%d" % i) for i in range(1, 5)]
    if buy is None or not buy or stop is None or add is None or stop >= buy:
        return
    if any(t is None for t in targets):
        return
    nb = ref - (ref - buy) * dip if (ref is not None and ref and ref > buy) else buy
    na, ns = nb - (buy - add) * stp, nb - (buy - stop) * stp
    if ns <= 0 or na <= ns:
        return
    nt, prev = [], nb
    for t in targets:
        x = max(nb + (t - buy) * tgt, prev * 1.001)
        nt.append(x)
        prev = x
    avg = (nb + na) / 2
    row["Buy_Start"] = r4or2(nb)
    row["Add_Price"] = r4or2(na)
    row["Stop_Exit"] = r4or2(max(ns, 0.01))
    row["Average_Entry"] = r4or2(avg)
    for i in range(4):
        row["Sell_Target_%d" % (i + 1)] = r4or2(nt[i])
    row["Gain_To_Peak_Pct"] = py_round(div(nt[3], nb) - 1, 4)
    row["Gain_To_T2_From_Average_Pct"] = py_round(div(nt[1], avg) - 1, 4)
    row["Risk_From_Average_Pct"] = py_round(1 - div(ns, avg), 4)
    row["Reward_Risk"] = py_round(div(nt[1] - avg, avg - ns), 2) if avg > ns else NAN
    for name, fv in (("buy", dip), ("targets", tgt), ("stop", stp)):
        if abs(fv - 1) >= 0.005:
            notes.append(name + " x" + fmtf(fv, 2))


def sip_row(row, doc, phase):
    """regression.sip_row: doc = {"phases": {...}, "caps": {...}} ({} = no corrections)"""
    if not isinstance(doc, dict) or not isinstance(doc.get("phases"), dict):
        return
    fit = doc["phases"].get(phase)
    if not truthy(fit) or not truthy(get(row, "Buy_Start")):
        return
    caps = doc["sip_caps"] if "sip_caps" in doc else {}
    notes = []
    key = "Day_Trade_Score" if phase == "regular" else "Session_Score"
    raw = fk(row, key)
    if raw is not None:
        off = num_or_nan(fit.get("score_offset")) if truthy(get(fit, "score_offset")) else 0.0
        adj = clamp(off + (feature_points(row, fit, caps) if phase == "regular" else 0.0), -jnum(caps, "total", 12.0),
                    jnum(caps, "total_up", 5.0))
        if abs(adj) >= 0.05:
            nv = py_round(clamp(raw + adj, 0.0, 100.0), 1)
            row[key] = nv
            if phase != "regular":
                row["Day_Trade_Score"] = nv
            notes.append("score " + fmtpf(adj, 1))
        row["Regression_Adj"] = py_round(adj, 1)

    def factor(k):
        return num_or_nan(fit.get(k)) if truthy(get(fit, k)) else 1.0

    def capped(v, k, lo, hi):
        if v != v:
            return 1.0
        c = caps.get(k) if isinstance(caps, dict) else None
        if isinstance(c, list) and len(c) == 2 and is_num(c[0]) and is_num(c[1]):
            lo, hi = float(c[0]), float(c[1])
        return clamp(v, lo, hi)
    dip = capped(factor("dip_factor"), "dip", 0.70, 1.15)
    tgt = capped(factor("target_factor"), "target", 0.80, 1.15)
    stp = capped(factor("stop_factor"), "stop", 0.90, 1.20)
    if max(abs(dip - 1), abs(tgt - 1), abs(stp - 1)) >= 0.005:
        regress_levels(row, dip, tgt, stp, notes)
    if notes:
        row["Regression_Note"] = "regression (" + phase + "): " + ", ".join(notes)
