# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""etf: the SIP day trade ETF rule. Only the fast 3x ETFs of the nightly list (settings.etf_effective, as the run
read it) + sip.etf_allowlist - sip.etf_denylist may be on the day trade lists; every other ETF is dropped from the
pool."""
import re

from osa.data.sip.base import get, is_num, pystr, strtod_value, truthy

_WS = " \t\n\v\f\r"


class EtfClass:
    def __init__(self):
        self.ticker = ""
        self.etf = self.inverse = self.leveraged = False
        self.leverage = self.factor = 1.0
        self.source, self.note = "none", "not a fund"

    def to_json(self):
        return {"ticker": self.ticker, "etf": self.etf, "leverage": self.leverage, "inverse": self.inverse,
                "factor": self.factor, "leveraged": self.leveraged, "source": self.source, "note": self.note}


def etf_norm(s):
    """ASCII lower case, runs of ASCII white space as one space, trimmed"""
    words, word = [], []
    for ch in s:
        if ch in _WS:
            if word:
                words.append("".join(word))
                word = []
            continue
        word.append(chr(ord(ch) + 32) if "A" <= ch <= "Z" else ch)
    if word:
        words.append("".join(word))
    return " ".join(words)


def _re(p):
    return re.compile(p, re.A)


class EtfRegex:
    factor = _re(r"(\d+(?:\.\d+)?)\s*x\b")
    percent = _re(r"\b(\d{3})%")
    leveraged_n = _re(r"\b(\d+(?:\.\d+)?)\s+leveraged\b")
    fund_word = _re(r"\bet[fn]s?\b")
    ultrapro = _re(r"\bultra\s?pro\b")
    ultrashort = _re(r"\bultrashort\b")
    ultra = _re(r"\bultra\b")
    shortw = _re(r"\bshort\b")
    short_not_inverse = _re(r"\bshort[\s-]*(term|duration|maturity|income|dated|government|bond|treasury|municipal|"
                            r"fixed)\b|long\s*/\s*short|\bshort\s+option\b")
    factor_short = _re(r"\d(?:\.\d+)?\s*x\s+(daily\s+)?short\b|\bshort\b[^,;]*?\b\d(?:\.\d+)?\s*x\b")
    inverse_word = _re(r"\b(bear|bearish|inverse)\b")
    leverage_word = _re(r"\b(leveraged|daily\s+target|bull|bear)\b")
    issuer_lever = _re(r"\b(daily|long|short)\b")
    levered = _re(r"\b(leveraged|daily)\b")
    issuer = _re(r"^(direxion|graniteshares|leverage\s+shares|defiance\s+daily|tradr|t-rex|microsectors|max\b)")


R = EtfRegex


class NameLeverage:
    def __init__(self):
        self.leverage, self.inverse, self.looks, self.note = 1.0, False, False, ""


def _alnum(c):
    return c.isascii() and c.isalnum()


def leverage_from_name(company):
    n = etf_norm(company)
    have = sign_minus = False
    lev, note = 0.0, ""
    for m in R.factor.finditer(n):
        s = m.start(0)
        if s > 0 and (n[s - 1].isdigit() and n[s - 1].isascii() or n[s - 1] == "."):
            continue
        lev = strtod_value(m.group(1))
        have = True
        sign_minus = s > 0 and n[s - 1] == "-" and (s == 1 or not _alnum(n[s - 2]))
        note = "name factor " + m.group(0)
        break
    if not have:
        m = R.percent.search(n)
        if m:
            lev, have, note = strtod_value(m.group(1)) / 100.0, True, "name " + m.group(0)
    if not have:
        m = R.leveraged_n.search(n)
        if m:
            lev, have, note = strtod_value(m.group(1)), True, "name " + m.group(0)
    proshares = n.startswith("proshares")
    durational = bool(R.short_not_inverse.search(n))
    inverse = sign_minus or bool(R.inverse_word.search(n))
    if proshares:
        if R.ultrapro.search(n):
            if not have:
                lev, have, note = 3.0, True, "ProShares UltraPro"
            if R.shortw.search(n):
                inverse = True
        elif R.ultrashort.search(n):
            if not have:
                lev, have, note = 2.0, True, "ProShares UltraShort"
            inverse = True
        elif R.ultra.search(n):
            if not have:
                lev, have, note = 2.0, True, "ProShares Ultra"
        elif R.shortw.search(n):
            if not have:
                lev, have, note = 1.0, True, "ProShares Short"
            inverse = True
    if not inverse and have and not durational and R.factor_short.search(n):
        inverse = True
    issuer = bool(R.issuer.search(n)) and bool(R.issuer_lever.search(n))
    looks = bool(R.leverage_word.search(n)) or issuer or inverse
    if not have:
        if inverse and not R.levered.search(n) and not issuer:
            lev, note = 1.0, "inverse word, no factor: 1x"
        elif looks:
            lev, note = 0.0, "looks leveraged, no factor"
        else:
            lev, note = 1.0, "no leverage words"
    out = NameLeverage()
    out.leverage, out.inverse, out.looks, out.note = lev, inverse, looks or lev != 1.0, note
    return out


def etf_is_fund(industry, company):
    if etf_norm(industry) == "exchange traded fund":
        return True
    return bool(R.fund_word.search(etf_norm(company)))


def etf_ticker(t):
    """str(t).strip().upper()"""
    s = t.strip(_WS)
    return "".join(chr(ord(c) - 32) if "a" <= c <= "z" else c for c in s)


def etf_classify(ticker, company, industry, overrides):
    """overrides: {TICKER: {"leverage": n, "inverse": bool, "note": str}}"""
    c = EtfClass()
    c.ticker = etf_ticker(ticker)
    ov = overrides.get(c.ticker) if isinstance(overrides, dict) else None
    if isinstance(ov, dict) and ov:
        c.etf = True
        c.leverage = float(ov["leverage"]) if is_num(ov.get("leverage")) else 0.0
        c.inverse = "inverse" in ov and truthy(ov["inverse"])
        c.factor = -c.leverage if c.inverse else c.leverage
        c.leveraged = c.leverage != 1.0 or c.inverse
        c.source = "override"
        note = ov.get("note") if isinstance(ov.get("note"), str) else ""
        c.note = note or "override"
        return c
    if not etf_is_fund(industry, company):
        return c
    r = leverage_from_name(company)
    c.etf = True
    c.leverage, c.inverse = r.leverage, r.inverse
    c.factor = -c.leverage if c.inverse else c.leverage
    c.leveraged = c.leverage != 1.0 or c.inverse
    c.source, c.note = "name", r.note
    return c


def py_g(x):
    return "%g" % x


class EtfRule:
    def __init__(self):
        self.pool, self.allowlist, self.denylist, self.allow = [], [], [], []
        self.overrides = {}
        self.list_rule = False

    def set_allowed(self, rec, max_age_hours):
        """etf_policy.allowed: the file's list while fresh, + the allowlist, - the denylist"""
        self.allow = []
        age = get(rec, "age_hours")
        fresh = (isinstance(rec, dict) and bool(rec) and not truthy(get(rec, "error")) and is_num(age) and
                 age <= max_age_hours)
        src = []
        if fresh and isinstance(rec.get("selected"), list):
            src += [t for t in rec["selected"] if isinstance(t, str)]
        src += list(self.allowlist)
        for t in src:
            if t not in self.allow and t not in self.denylist:
                self.allow.append(t)

    def exclusion(self, r):
        tk, co, ind = get(r, "Ticker"), get(r, "Company"), get(r, "Industry")
        t = etf_ticker(pystr(tk) if truthy(tk) else "")
        known = t in self.pool or t in self.allowlist or t in self.denylist
        c = etf_classify(t, pystr(co) if truthy(co) else "", pystr(ind) if truthy(ind) else "", self.overrides)
        if not c.etf and not known:
            return ""
        if t in self.denylist:
            return "ETF on the denylist"
        if t in self.allow:
            return ""
        if c.etf and c.leverage != 3.0:
            return "ETF (" + py_g(c.leverage) + "x): only fast 3x ETFs are day traded"
        return "ETF not on the fast 3x list"

    def list_exclusion(self, r):
        if self.list_rule:
            return self.exclusion(r)
        tk = get(r, "Ticker")
        return "ETF on the denylist" if etf_ticker(pystr(tk) if truthy(tk) else "") in self.denylist else ""
