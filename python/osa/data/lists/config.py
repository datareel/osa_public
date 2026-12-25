# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""lists config: the list builders' typed settings (<data>/etc/lists.json; every key optional). Unknown keys, wrong
kinds and out-of-range values are refused on load; a key that looks like a credential is refused (the key store
holds those, never this file).

The ETF and premium list files copy their settings into a "params" block. A key's kind (whole number or float) is
part of that file's text ("etf_lookback": 10 but "etf_min_atr_pct": 4.0), so each field has one declared kind and is
written with it.

The default 3x ETF pool is a list of public leveraged fund tickers. The default premium seed is EMPTY in this public
copy: a seed is a curated list, so each user writes their own in etc/lists.json ("premium_seed").
"""
import copy
import json
import re

from osa.core import json_io

DEFAULT_ETF_POOL_3X = (
    "SOXL", "SOXS", "TECL", "TECS", "TQQQ", "SQQQ", "SPXL", "SPXS", "UPRO", "SPXU", "UDOW", "SDOW", "TNA", "TZA",
    "URTY", "SRTY", "LABU", "LABD", "FNGU", "FNGD", "BULZ", "BERZ", "GDXU", "GDXD", "YINN", "YANG", "OILU", "OILD",
    "NRGU", "WTID", "FAS", "FAZ", "DPST", "EDC", "EDZ", "TMF", "TMV", "DRN", "DRV", "CURE", "PILL", "NAIL", "RETL",
    "KORU", "WEBL", "DFEN", "SHNY", "HIBS", "UTSL", "JETD")


class ListsConfig:
    def __init__(self):
        # ETF list (etf_effective.json): the 3x pool ranked by speed
        self.etf_pool_3x = list(DEFAULT_ETF_POOL_3X)
        self.etf_allowlist = []
        self.etf_denylist = []
        self.etf_lookback = 10
        self.etf_norm_lookback = 20
        self.etf_max = 6
        self.etf_max_age_hours = 36
        self.etf_min_atr_pct = 4.0
        self.etf_min_intraday_range_pct = 3.5
        self.etf_min_avg_volume = 1000000
        self.etf_min_dollar_volume = 100000000
        self.etf_add_to_run = True
        # premium list (premium_effective.json)
        self.premium_seed = []   # a curated list: empty in the public copy (write your own in etc/lists.json)
        self.premium_allowlist = []
        self.premium_denylist = []
        self.premium_max = 20
        self.premium_atr_days = 14
        self.premium_volume_days = 20
        self.premium_min_price = 20.0
        self.premium_min_atr_usd = 4.0
        self.premium_min_dollar_volume = 500000000.0
        self.premium_min_market_cap = 2000000000.0
        self.premium_max_age_hours = 84.0
        # asset names (asset_names.json): an answer with fewer names never counts
        self.asset_names_min = 5000
        # overnight list
        self.night_news_min_price = 0.0   # no price rule (owner 12/23: no rule on stock price)
        self.night_min_price = 0.0
        self.night_top = 10
        self.night_tech_gate = True
        self.night_max_adr = 5.0
        self.night_max_rsi = 85.0
        self.night_min_hold = 0.5
        self.night_low_slack = 0.002
        self.night_min_bars = 6
        self.night_min_data = 3
        # the key store record a fetch would name; never a key value (the twin makes no fetch)
        self.alpaca_key_record = "lists/alpaca"

    def etf_params(self):
        return {k: copy.deepcopy(getattr(self, k)) for k in sorted((
            "etf_add_to_run", "etf_allowlist", "etf_denylist", "etf_lookback", "etf_max", "etf_max_age_hours",
            "etf_min_atr_pct", "etf_min_avg_volume", "etf_min_dollar_volume", "etf_min_intraday_range_pct",
            "etf_norm_lookback", "etf_pool_3x"))}

    def premium_params(self):
        return {k: copy.deepcopy(getattr(self, k)) for k in sorted((
            "premium_allowlist", "premium_atr_days", "premium_denylist", "premium_max", "premium_max_age_hours",
            "premium_min_atr_usd", "premium_min_dollar_volume", "premium_min_market_cap", "premium_min_price",
            "premium_seed", "premium_volume_days"))}


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _whole(lo, hi):
    def set_(v):
        if not _is_int(v):
            return None, "must be a whole number"
        if v < lo or v > hi:
            return None, "must be between %d and %d" % (lo, hi)
        return v, ""
    return set_


def _real(lo, hi):
    def set_(v):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None, "must be a number"
        x = float(v)
        if not (x == x and abs(x) != float("inf")) or x < lo or x > hi:
            return None, "must be between %s and %s" % (repr(float(lo)), repr(float(hi)))
        return x, ""
    return set_


def _flag(v):
    if not isinstance(v, bool):
        return None, "must be true or false"
    return v, ""


_TICKER = re.compile(r"[A-Z][A-Z0-9.]{0,9}\Z")
_RECORD = re.compile(r"[a-z0-9_]+/[a-z0-9_]+\Z")


def _tickers(v):
    if not isinstance(v, list):
        return None, "must be a list of tickers"
    for x in v:
        if not isinstance(x, str) or not _TICKER.match(x):
            return None, "must be a list of upper-case tickers"
    return list(v), ""


def _record(v):
    if not isinstance(v, str) or not _RECORD.match(v):
        return None, "must be a key store record name like lists/alpaca"
    return v, ""


FIELDS = {
    "etf_pool_3x": _tickers, "etf_allowlist": _tickers, "etf_denylist": _tickers,
    "etf_lookback": _whole(2, 250), "etf_norm_lookback": _whole(2, 250), "etf_max": _whole(0, 50),
    "etf_max_age_hours": _whole(1, 240), "etf_min_atr_pct": _real(0, 100),
    "etf_min_intraday_range_pct": _real(0, 100), "etf_min_avg_volume": _whole(0, 10000000000),
    "etf_min_dollar_volume": _whole(0, 1000000000000), "etf_add_to_run": _flag,
    "premium_seed": _tickers, "premium_allowlist": _tickers, "premium_denylist": _tickers,
    "premium_max": _whole(0, 200), "premium_atr_days": _whole(1, 250), "premium_volume_days": _whole(1, 250),
    "premium_min_price": _real(0, 100000), "premium_min_atr_usd": _real(0, 10000),
    "premium_min_dollar_volume": _real(0, 1e13), "premium_min_market_cap": _real(0, 1e14),
    "premium_max_age_hours": _real(1, 720), "asset_names_min": _whole(1, 100000),
    "night_news_min_price": _real(0, 100000), "night_min_price": _real(0, 100000), "night_top": _whole(0, 100),
    "night_tech_gate": _flag, "night_max_adr": _real(0, 100), "night_max_rsi": _real(0, 100),
    "night_min_hold": _real(0, 1), "night_low_slack": _real(0, 1), "night_min_bars": _whole(1, 1000),
    "night_min_data": _whole(0, 7), "alpaca_key_record": _record,
}

_CRED = re.compile(r"(key|secret|token|password|passwd)", re.I)


def looks_like_credential(k):
    return bool(_CRED.search(k)) and k != "alpaca_key_record"


def parse_lists_config(obj):
    """(ListsConfig, "") or (None, why)."""
    if not isinstance(obj, dict):
        return None, "lists.json is not a JSON object"
    c = ListsConfig()
    for k in sorted(obj):
        if k.startswith("_"):
            continue
        if looks_like_credential(k):
            return None, k + ": credentials never go in lists.json (the key store holds them)"
        f = FIELDS.get(k)
        if f is None:
            return None, k + ": unknown key"
        v, bad = f(obj[k])
        if bad:
            return None, k + ": " + bad
        setattr(c, k, v)
    return c, ""


def load_lists_config(prod_data):
    """<prod_data>/etc/lists.json (a missing file = the defaults). (ListsConfig, "") or (None, why)."""
    path = prod_data + "/etc/lists.json"
    text = json_io.read_text(path)
    if text is None:
        return ListsConfig(), ""
    try:
        obj = json.loads(text)
    except ValueError:
        return None, path + ": not JSON"
    c, why = parse_lists_config(obj)
    if c is None:
        return None, path + ": " + why
    return c, ""
