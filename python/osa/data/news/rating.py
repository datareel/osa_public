# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""rating: the rating of a news item (explode, up_lot, up_little, down_little, down_lot, dumped) with its rule and
confidence, and the catalyst tags. The first rule of the rule table (rules_table.py) that matches the title + summary
rates the item; the move rules (plunge, surge) count only in a sentence with no longer time frame; a halt is rated by
its reason code. A280: the per-symbol ratings (symbol_ratings) by ticker only (the company-name tables are not
ported); subjects are not written ("subjects": [], read through item.about_by_text, A257)."""
import re

from osa.data.news import rules_table as T
from osa.data.news.item import upper

_I = re.IGNORECASE
RULES = [(r, n, re.compile(p, _I), c) for r, n, p, c in T.RULES]
TAGS = [(n, re.compile(p, _I)) for n, p in T.TAGS]
TIMEFRAME = re.compile(T.TIMEFRAME, _I)
TODAY = re.compile(T.TODAY, _I)
CLINICAL = re.compile(T.CLINICAL, _I)
TRIAL_STRONG = re.compile(T.TRIAL_STRONG, _I)
GOOD = re.compile(T.GOOD, _I)
BAD = re.compile(T.BAD, _I)


def tag_text(text):
    """the catalyst tags found in a text"""
    return [n for n, rx in TAGS if rx.search(text)]


def sentences(text):
    out = []
    start = i = 0
    n = len(text)
    while i < n:
        if text[i] in ".!?;" and i + 1 < n and text[i + 1] in " \t\n\r\f\v":
            out.append(text[start:i + 1])
            j = i + 1
            while j < n and text[j] in " \t\n\r\f\v":
                j += 1
            start = i = j
            continue
        i += 1
    out.append(text[start:])
    return out


_STRONG = ("explode", "up_lot", "down_lot", "dumped")
_TICKER_RX = {}


def ticker_in(symbol, text):
    """whether the ticker is written in the text (a one-letter ticker only as (X), "X stock", "X shares" or ": X)")"""
    rx = _TICKER_RX.get(symbol)
    if rx is None:
        u = upper(symbol)
        s = "".join(ch if ch.isascii() and ch.isalnum() else "\\" + ch for ch in u)
        pat = (r"\(" + s + r"\)|\b" + s + r" stock\b|\b" + s + r" shares\b|:\s*" + s + r"\)" if len(u) == 1
               else r"(?<![A-Za-z0-9])" + s + r"(?![A-Za-z0-9])")
        rx = _TICKER_RX[symbol] = re.compile(pat)
    return bool(rx.search(text))


def rate_for(i, symbol):
    """A280: the item's (rating, rule, conf) for one of its symbols. A strong rating (explode, up_lot, down_lot,
    dumped) of an item with 2+ symbols (not a filing or halt) stands for a symbol only when a sentence where the rule
    matches names its ticker; otherwise up_little / down_little, rule "<rule> (about another company)", conf <= 0.3"""
    rating, rule, conf = i.rating, i.rating_rule, i.rating_conf
    if not rating:
        c = i.copy()
        rate_rule(c)
        rating, rule, conf = c.rating, c.rating_rule, c.rating_conf
    if rating not in _STRONG or i.kind in ("filing", "halt") or len(i.symbols) <= 1:
        return rating, rule, conf
    pattern = next((rx for _r, n, rx, _c in RULES if n == rule), None)
    if pattern is None:
        return rating, rule, conf
    move = rule in ("plunge", "surge")
    long_head = bool(TIMEFRAME.search(i.title + " . " + sentences(i.summary)[0])) and not TODAY.search(i.title)
    for s in sentences(i.title + " . " + i.summary):
        hit = (pattern.search(s) and not TIMEFRAME.search(s) and (not long_head or TODAY.search(s))) if move \
            else pattern.search(s)
        if hit and ticker_in(symbol, s):
            return rating, rule, conf
    return ("up_little" if rating in ("explode", "up_lot") else "down_little"), rule + " (about another company)", \
        min(0.3, conf)


def set_symbol_ratings(i):
    """symbol_ratings: {symbol: rating} where it differs from the item's, else none"""
    m = {}
    if i.rating in _STRONG and i.kind not in ("filing", "halt") and len(i.symbols) > 1:
        for sym in i.symbols:
            mine = rate_for(i, sym)[0]
            if mine != i.rating:
                m[sym] = mine
    i.symbol_ratings = m or None


def rate(i):
    """rating, rating_rule, rating_conf, symbol_ratings in place"""
    rate_rule(i)
    set_symbol_ratings(i)


def rate_rule(i):
    """rating, rating_rule, rating_conf in place"""
    if i.kind == "halt":
        code = upper(i.extra["reason"]) if isinstance(i.extra, dict) and isinstance(i.extra.get("reason"), str) else ""
        for c, r, n, conf in T.HALT_RULES:
            if code == c:
                i.rating, i.rating_rule, i.rating_conf = r, n, conf
                return
        i.rating = "up_little"
        i.rating_rule = "halt " + (code or "?") + ": direction unknown"
        i.rating_conf = 0.2
        return
    text = i.title + " . " + i.summary
    head = i.title + " . " + sentences(i.summary)[0]
    long_head = bool(TIMEFRAME.search(head)) and not TODAY.search(i.title)
    for rating, name, rx, conf in RULES:
        if not rx.search(text):
            continue
        ok = True
        if name in ("plunge", "surge"):
            ok = any(rx.search(s) and not TIMEFRAME.search(s) and (not long_head or TODAY.search(s))
                     for s in sentences(text))
        elif name == "trial failure":
            ok = bool(TRIAL_STRONG.search(text) or CLINICAL.search(text))
        if not ok:
            continue
        i.rating, i.rating_rule, i.rating_conf = rating, name, conf
        return
    good, bad = len(GOOD.findall(text)), len(BAD.findall(text))
    if bad > good:
        i.rating, i.rating_rule, i.rating_conf = "down_little", "bad words", 0.3
    else:
        i.rating = "up_little"
        i.rating_rule = "good words" if good else "no rule (neutral)"
        i.rating_conf = 0.2 if good else 0.1
