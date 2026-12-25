# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""corrections: the regression corrections document of a run, checked: {"phases": {...}, "sip_caps": {...}}, or
{} with the reason (refused or missing)."""
import math

from osa.data.sip.base import is_num, read_json


def _corr_num(o, k, where):
    """"" when o[k] is missing, null or a finite number, else why"""
    if k not in o or o[k] is None:
        return ""
    v = o[k]
    if is_num(v) and math.isfinite(float(v)):
        return ""
    return where + "." + k + " is not a number"


def check_corrections(doc):
    """(document, "") or ({}, why)"""
    if not isinstance(doc, dict):
        return {}, "not a JSON object"
    out = {}
    if "phases" not in doc:
        return out, ""
    if not isinstance(doc["phases"], dict):
        return {}, "phases is not an object"
    phases = {}
    for ph in ("pre", "regular", "post"):
        if ph not in doc["phases"]:
            continue
        fit = doc["phases"][ph]
        at = "phases." + ph
        if fit is None:
            continue
        if not isinstance(fit, dict):
            return {}, at + " is not an object"
        k = {}
        for n in ("score_offset", "dip_factor", "target_factor", "stop_factor"):
            why = _corr_num(fit, n, at)
            if why:
                return {}, why
            if n in fit:
                k[n] = fit[n]
        if "features_active" in fit:
            if not isinstance(fit["features_active"], bool):
                return {}, at + ".features_active is not true / false"
            k["features_active"] = fit["features_active"]
        if fit.get("features") is not None:
            if not isinstance(fit["features"], dict):
                return {}, at + ".features is not an object"
            fe = {}
            for name, x0 in fit["features"].items():
                if not isinstance(x0, dict):
                    return {}, at + ".features." + name + " is not an object"
                x = {}
                for n in ("mean", "sd", "points_per_sd"):
                    why = _corr_num(x0, n, at + ".features." + name)
                    if why:
                        return {}, why
                    if n in x0:
                        x[n] = x0[n]
                fe[name] = x
            k["features"] = fe
        phases[ph] = k
    out["phases"] = phases
    if doc.get("sip_caps") is not None:
        c = doc["sip_caps"]
        if not isinstance(c, dict):
            return {}, "sip_caps is not an object"
        caps = {}
        for n in ("feature_each", "feature_total", "total", "total_up"):
            why = _corr_num(c, n, "sip_caps")
            if why:
                return {}, why
            if n in c:
                caps[n] = c[n]
        for n in ("dip", "target", "stop"):
            if n not in c:
                continue
            r = c[n]
            if (not isinstance(r, list) or len(r) != 2 or not is_num(r[0]) or not is_num(r[1]) or
                    float(r[0]) > float(r[1])):
                return {}, "sip_caps." + n + " is not a [low, high] range"
            caps[n] = r
        out["sip_caps"] = caps
    return out, ""


def load_corrections(path):
    """(document, "") or ({}, why)"""
    doc, why = read_json(path)
    if doc is None:
        return {}, why
    return check_corrections(doc)
