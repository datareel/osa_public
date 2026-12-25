# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The free backup's answers (saved Yahoo responses): quotes, the quote summary flattened, a predefined screen and an
option chain. Each -> (ok, value, why); the chart reader and the request gate are in fetch.py."""
import json

from .fetch import YahooGate, _yahoo_error, parse_chart, yahoo_interval   # noqa: F401 (one place for every Yahoo piece)


def _doc(body, what):
    try:
        return json.loads(body), ""
    except ValueError:
        return None, "Yahoo " + what + ": not JSON"


def _list(v):
    return v if isinstance(v, list) else []


def _obj(o, k):
    return o.get(k) if isinstance(o, dict) else None


def plain(v):
    """a quoteSummary value: {"raw": x, "fmt": ...} -> x; {} -> None"""
    if isinstance(v, dict):
        if "raw" in v:
            return v["raw"]
        if not v:
            return None
    return v


def parse_quotes(body):
    doc, why = _doc(body, "quote")
    if doc is None:
        return False, [], why
    why = _yahoo_error(doc, "quoteResponse")
    if why:
        return False, [], why
    return True, [r for r in _list(doc["quoteResponse"].get("result")) if isinstance(r, dict)], ""


def _result0(doc, top, what):
    res = _obj(doc[top], "result")
    if not isinstance(res, list) or not res or not isinstance(res[0], dict):
        return None, "Yahoo " + what + ": no result"
    return res[0], ""


def parse_summary(body):
    doc, why = _doc(body, "quoteSummary")
    if doc is None:
        return False, None, why
    why = _yahoo_error(doc, "quoteSummary")
    if why:
        return False, None, why
    r0, why = _result0(doc, "quoteSummary", "quoteSummary")
    if r0 is None:
        return False, None, why
    info = {}
    for m in r0.values():
        if not isinstance(m, dict):
            continue
        for k, v in m.items():
            v = plain(v)
            if v is None or isinstance(v, (dict, list)):
                continue
            if info.get(k) is None:
                info[k] = v
    return True, info, ""


def parse_screen(body):
    doc, why = _doc(body, "screen")
    if doc is None:
        return False, [], why
    why = _yahoo_error(doc, "finance")
    if why:
        return False, [], why
    r0, why = _result0(doc, "finance", "screen")
    if r0 is None:
        return False, [], why
    return True, [q for q in _list(r0.get("quotes", [])) if isinstance(q, dict)], ""


def parse_options(body):
    doc, why = _doc(body, "options")
    if doc is None:
        return False, None, why
    why = _yahoo_error(doc, "optionChain")
    if why:
        return False, None, why
    r0, why = _result0(doc, "optionChain", "options")
    if r0 is None:
        return False, None, why
    calls, puts = [], []
    opts = r0.get("options", [])
    if isinstance(opts, list) and opts and isinstance(opts[0], dict):
        calls, puts = opts[0].get("calls", []), opts[0].get("puts", [])
    return True, {"expirations": r0.get("expirationDates", []), "calls": calls, "puts": puts}, ""
