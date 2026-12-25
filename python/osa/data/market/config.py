# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The market data service's typed settings, one field table, read from <data>/etc/market.json (else the repo's
etc/market.json, else the defaults). Unknown keys, wrong kinds, out-of-range values, unknown sources and anything that
looks like a credential are refused: the loader keeps the defaults and says why."""
import copy
import json
import math
import os
import re

from osa.core import json_io

from .bars import valid_symbol

BAR_SOURCE_NAMES = ("alpaca_sip", "alpaca_iex", "yfinance")


class FeedConfig:
    def __init__(self):
        self.every_sec = 60                  # the feed service's poll interval
        self.recent_days = 5                 # daily bars asked again each poll (calendar days back)
        self.history_period = "1y"           # the daily backfill, once a day per symbol
        self.prior_period = "5d"             # the earlier days' 5 minute bars on the day's first poll
        self.index_symbols = ["SPY", "QQQ", "SOXX"]
        self.bars_chain = ["alpaca_sip"]     # paid primary first
        self.bars1m_keep_days = 30           # day folders kept of var/osa_sip/cache/bars1m, mtf and htf
        self.sip_cache = True                # write the trader's mtf / htf caches
        self.sip_cache_symbols = "candidates"   # candidates (sip_candidates.csv) | listed (every listed symbol)
        self.htf_refresh_sec = 1800          # today's htf file asked again when older (0: once a day)
        self.alert_after_failed_polls = 3


class QuotesConfig:
    def __init__(self):
        self.band_pad = 0.25                 # the narrowed export's price band: [low x (1 - pad), high x (1 + pad)]
        self.keep_days = 15                  # quote day files kept
        self.avg_volume_filter = "sh_avgvol_o2000"
        self.retries = 3


class TamOptionsConfig:
    """A231: the TAM report's option contracts (open interest), once per TAM report run, read only"""
    def __init__(self):
        self.max_symbols = 200             # the most tickers a run asks about (the rest go on down the chain)
        self.rate_per_min = 150            # the most requests a minute (contracts and snapshots together)
        self.connect_timeout_sec = 10
        self.request_timeout_sec = 30
        self.max_retries = 3               # a 429, a transport error or a 5xx is sent again at most this often
        self.backoff_base_sec = 5          # the wait after such an answer with no Retry-After, doubled per retry
        self.backoff_cap_sec = 120         # the longest wait
        self.max_pages = 50
        self.snapshot_feed = "paid"        # paid | indicative | none


class GainersSettings:
    """A278: the gainers scan. pool > 0 ranks that many movers, reads their session bars, and keeps the top 40 of
    those at pool_min_price or more with pool_min_dollar_volume or more in the session first (then the rest). 0: the
    engine's old way (the default)"""
    def __init__(self):
        self.pool = 0
        self.pool_min_price = 0.0
        self.pool_min_dollar_volume = 500000.0


class MarketConfig:
    def __init__(self):
        self.gainers = GainersSettings()
        self.feed = FeedConfig()
        self.quotes = QuotesConfig()
        self.tam_options = TamOptionsConfig()


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _integer(lo, hi):
    def f(v, obj, name):
        if not _is_int(v):
            return "must be a whole number"
        if v < lo or v > hi:
            return "must be between %d and %d" % (lo, hi)
        setattr(obj, name, v)
        return ""
    return f


def _boolean(v, obj, name):
    if not isinstance(v, bool):
        return "must be true or false"
    setattr(obj, name, v)
    return ""


def _jnum(x):
    return repr(float(x))


def _number(lo, hi):
    def f(v, obj, name):
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            return "must be a number"
        d = float(v)
        if not math.isfinite(d) or d < lo or d > hi:
            return "must be between %s and %s" % (_jnum(lo), _jnum(hi))
        setattr(obj, name, d)
        return ""
    return f


def _pattern(rx):
    c = re.compile(rx)

    def f(v, obj, name):
        if not isinstance(v, str) or not c.fullmatch(v):
            return "must match " + rx
        setattr(obj, name, v)
        return ""
    return f


def _symbol_list(v, obj, name):
    if not isinstance(v, list):
        return "must be a list of tickers"
    s = []
    for x in v:
        if not isinstance(x, str) or not valid_symbol(x):
            return "must be a list of tickers"
        s.append(x)
    setattr(obj, name, s)
    return ""


def _chain_list(v, obj, name):
    if not isinstance(v, list) or not v:
        return "must be a non-empty list of bar sources"
    s = []
    for x in v:
        if not isinstance(x, str) or x not in BAR_SOURCE_NAMES:
            return "unknown bar source (known: alpaca_sip, alpaca_iex)"
        s.append(x)
    setattr(obj, name, s)
    return ""


FEED_FIELDS = {
    "every_sec": _integer(15, 3600),
    "recent_days": _integer(1, 30),
    "history_period": _pattern(r"^[0-9]{1,2}(d|wk|mo|y)$"),
    "prior_period": _pattern(r"^[0-9]{1,2}d$"),
    "index_symbols": _symbol_list,
    "bars_chain": _chain_list,
    "bars1m_keep_days": _integer(3, 365),
    "sip_cache": _boolean,
    "sip_cache_symbols": _pattern(r"^(candidates|listed)$"),
    "htf_refresh_sec": _integer(0, 86400),
    "alert_after_failed_polls": _integer(1, 100),
}
QUOTE_FIELDS = {
    "band_pad": _number(0.0, 1.0),
    "keep_days": _integer(1, 365),
    "avg_volume_filter": _pattern(r"^(sh_avgvol_[a-z0-9]+)?$"),
    "retries": _integer(0, 5),
}
TAM_OPTION_FIELDS = {
    "max_symbols": _integer(1, 2000),
    "rate_per_min": _integer(1, 200),
    "connect_timeout_sec": _integer(1, 60),
    "request_timeout_sec": _integer(5, 120),
    "max_retries": _integer(0, 10),
    "backoff_base_sec": _integer(1, 300),
    "backoff_cap_sec": _integer(1, 900),
    "max_pages": _integer(1, 200),
    "snapshot_feed": _pattern(r"^(paid|indicative|none)$"),
}
GAINER_FIELDS = {
    "pool": _integer(0, 1000),
    "pool_min_price": _number(0, 10000),
    "pool_min_dollar_volume": _number(0, 1e12),
}
_CREDENTIAL = re.compile(r"(key|secret|token|auth|password|passwd)", re.I)


def _apply(obj, fields, where, out):
    if not isinstance(obj, dict):
        return where + " must be an object"
    tmp = copy.deepcopy(out)
    for k, v in obj.items():
        if _CREDENTIAL.search(k):
            return where + "." + k + ": keys never go in a config file (the key store only)"
        f = fields.get(k)
        if f is None:
            return where + "." + k + ": unknown setting"
        e = f(v, tmp, k)
        if e:
            return where + "." + k + ": " + e
    out.__dict__.update(tmp.__dict__)
    return ""


def parse_config(j, out):
    """Parse a config object into out (a MarketConfig). -> (ok, why); nothing is applied from a refused object."""
    if not isinstance(j, dict):
        return False, "the market config must be an object"
    tmp = MarketConfig()
    for k, v in j.items():
        if k == "feed":
            why = _apply(v, FEED_FIELDS, "feed", tmp.feed)
        elif k == "quotes":
            why = _apply(v, QUOTE_FIELDS, "quotes", tmp.quotes)
        elif k == "tam_options":
            why = _apply(v, TAM_OPTION_FIELDS, "tam_options", tmp.tam_options)
            if not why and tmp.tam_options.backoff_cap_sec < tmp.tam_options.backoff_base_sec:
                why = "tam_options.backoff_cap_sec: must not be below backoff_base_sec"
        elif k == "gainers":   # A278
            why = _apply(v, GAINER_FIELDS, "gainers", tmp.gainers)
        elif k == "comment":
            continue
        else:
            why = k + ": unknown section (feed, quotes, tam_options, gainers)"
        if why:
            return False, why
    out.feed, out.quotes, out.tam_options, out.gainers = tmp.feed, tmp.quotes, tmp.tam_options, tmp.gainers
    return True, ""


def load_config(prod_data, repo_dir):
    """(config, why): the config file in use and its values (defaults when there is none); why says what was refused."""
    c = MarketConfig()
    for p in (os.path.join(prod_data, "etc/market.json"), os.path.join(repo_dir, "etc/market.json")):
        text = json_io.read_text(p)
        if text is None:
            continue
        try:
            j = json.loads(text)
        except ValueError:
            return c, p + ": not valid JSON (defaults used)"
        ok, why = parse_config(j, c)
        return c, "" if ok else p + ": " + why + " (defaults used)"
    return c, ""
