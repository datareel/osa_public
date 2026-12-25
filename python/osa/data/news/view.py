# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""view: what a core asks about news before a long entry: is there fresh dilution / offering / bankruptcy /
delisting news on this stock? The view reads the day files (today and yesterday, US Eastern) and the service's
status.json, and answers {veto, reason, stale}. It fails safe: when the news is stale (status.json missing, older
than 15 min, or saying stale) the answer says stale with the reason, and news_gate() applies the core's typed
news_stale_policy (block: refuse, allow: let it through, but the decision carries "news stale" in its reason).
Never a silent pass.

The veto rules: rating_rule offering, ATM program, authorized share increase, bankruptcy, delisting / going concern;
or an SEC filing whose form is 424B*, S-1, S-3, F-1 or F-3 (with /A)."""
import re

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.news.item import et_day, upper
from osa.data.news.store import Store

_RULES = {"offering", "ATM program", "authorized share increase", "bankruptcy", "delisting / going concern"}
_FORM = re.compile(r"(424B\d?|S-1|S-3|F-1|F-3)(/A)?", re.I | re.A)


def veto_item(i):
    if i.rating_rule in _RULES:
        return True
    if i.kind == "filing" and isinstance(i.extra, dict) and isinstance(i.extra.get("form"), str):
        return bool(_FORM.fullmatch(i.extra["form"]))
    return False


class NewsVerdict:
    def __init__(self):
        self.veto = False
        self.reason = ""
        self.stale = False


class NewsView:
    def __init__(self, prod_data, status_max_age_min=15):
        self._prod_root = prod_data
        self._max_age = status_max_age_min
        self._stale = True
        self._reason = "news not read yet"
        self._by_symbol = {}

    def stale(self):
        return self._stale

    def stale_reason(self):
        return self._reason

    def refresh(self, now):
        """read what is new (the day files of now's day and the day before, status.json)"""
        st, _ = json_io.read_json(self._prod_root + "/news/status.json")
        t = st.get("time", 0) if isinstance(st, dict) else 0
        t = int(t) if isinstance(t, (int, float)) and not isinstance(t, bool) else 0
        if not isinstance(st, dict) or "time" not in st:
            self._stale = True
            self._reason = "news status missing (" + self._prod_root + "/news/status.json)"
        elif now - t > self._max_age * 60:
            self._stale = True
            self._reason = "news status is %d min old (the news check is not running)" % int((now - t) / 60)
        elif st.get("stale", True) is not False:
            self._stale = True
            r = st.get("reason", "?")
            self._reason = "news is stale: " + (r if isinstance(r, str) else "?")
        else:
            self._stale = False
            self._reason = ""
        self._by_symbol = {}
        store = Store(self._prod_root)
        for d in (now - 86400, now):
            for i in store.day_items(et_day(d)):
                if not veto_item(i):
                    continue
                for s in i.symbols:
                    self._by_symbol.setdefault(s, []).append(i)

    def check(self, symbol, now, hours):
        v = NewsVerdict()
        v.stale = self._stale
        for i in self._by_symbol.get(upper(symbol), []):
            if now - hours * 3600 <= i.time <= now + 600:
                v.veto = True
                v.reason = i.rating_rule + ": " + i.title.encode("utf-8", "surrogateescape")[:120].decode("utf-8", "ignore") + " (" + i.api + ", " + cal.et_iso(i.time) + " ET)"
                break
        if not v.veto and v.stale:
            v.reason = self._reason
        return v


class NewsGate:
    def __init__(self):
        self.refuse = False
        self.reason = ""   # "" only when the veto is off, or the news is fresh and clean


def news_gate(t, v):
    """The core's decision from its settings (TradeSettings) and the verdict (news_veto off: never refuses)"""
    g = NewsGate()
    if not t.news_veto:
        return g
    if v.veto:
        g.refuse = True
        g.reason = "news veto: " + v.reason
        return g
    if v.stale:
        g.refuse = t.news_stale_policy != "allow"
        g.reason = ("news stale, entry blocked (news_stale_policy block): " if g.refuse else
                    "news stale, entry allowed (news_stale_policy allow): ") + v.reason
    return g
