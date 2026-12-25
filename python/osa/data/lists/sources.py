# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""sources: the provider requests of the list builders and the parsers of their answers (docs/lists.md).

The twin makes NO network call. A source builds its requests (a label and a path, never a host) and parses the
answers it is given; the answers come from a Fetcher passed in. The one fetcher here is DirFetcher: saved answers
read from a folder (tests and replays). Anything that would reach a provider stays outside the twin.
"""
import json
import os
import re
from dataclasses import dataclass, field

from osa.calendar import market as cal
from osa.data.lists.asset_names import names_from_assets
from osa.data.lists.common import DailyBar

CHUNK = 100
# the key store record's fields a request names (placeholders, never values); the twin sends nothing
KEY_HEADERS = (("key_id", "{key:key_id}"), ("secret", "{key:secret_key}"), ("Accept", "application/json"))


@dataclass
class Request:
    source: str = ""
    label: str = ""             # what the saved answers are named by
    path: str = ""              # the provider's path (no scheme, no host)
    params: list = field(default_factory=list)    # [(name, value)]
    headers: list = field(default_factory=list)   # placeholders only ({key:...}); never a key value
    key_record: str = ""
    symbols: list = field(default_factory=list)


@dataclass
class Response:
    status: int = 0     # HTTP status; 0 = no answer
    body: str = ""
    error: str = ""


class DirFetcher:
    """Saved answers: the k-th request of a label is answered by DIR/<label>.<k>.json (k from 1). A missing file
    answers status 0 "no recorded answer". (A file DIR/<label>.<k>.status may hold another HTTP status.)"""

    def __init__(self, d):
        self.dir = d
        self.asked = []
        self._seq = {}

    def get(self, r):
        self.asked.append(r)
        k = self._seq.get(r.label, 0) + 1
        self._seq[r.label] = k
        base = os.path.join(self.dir, "%s.%d" % (r.label, k))
        out = Response()
        try:
            with open(base + ".json", "rb") as f:
                out.body = f.read().decode("utf-8", "surrogateescape")
        except OSError:
            out.error = "no recorded answer %s.%d" % (r.label, k)
            return out
        try:
            with open(base + ".status") as f:
                st = f.read()
            m = re.match(r"\s*([+-]?\d+)", st)
            out.status = int(m.group(1)) if m else 0
        except OSError:
            out.status = 200
        return out


# ---------------- daily bars (1Day, split and dividend adjusted) ----------------

@dataclass
class DailyFetch:
    bars: dict = field(default_factory=dict)      # symbol -> [DailyBar]
    missing: list = field(default_factory=list)   # asked, no bars (or not a symbol the provider knows)
    invalid: list = field(default_factory=list)   # the provider called it invalid (also missing)
    error: str = ""                               # the last request's failure ("" = every request answered)
    requests: int = 0
    failed: int = 0


_BAD = re.compile(r"[\^=/]")
_FOREIGN = re.compile(r"\.[A-Z]{1,3}$")
_INVALID = re.compile(r"invalid symbol: ([^\"\s,]+)")


def alpaca_symbol(s):
    """The provider's symbol; "" when it cannot be asked about it."""
    if not s or len(s.encode("utf-8")) > 10 or _BAD.search(s) or _FOREIGN.search(s):
        return ""
    o = []
    for c in s:
        if c == "-":
            c = "."
        if "a" <= c <= "z":
            c = c.upper()
        if not (c.isascii() and (c.isalnum() or c == ".")):
            return ""
        o.append(c)
    return "".join(o)


def _iso_utc(t):
    days = t // 86400
    sec = t - days * 86400
    d = cal.civil_from_days(days)
    return "%04d-%02d-%02dT%02d:%02d:%02dZ" % (d.y, d.m, d.d, sec // 3600, (sec // 60) % 60, sec % 60)


def _fnum(r, k):
    v = r.get(k)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    x = float(v)
    return x if x == x and abs(x) != float("inf") else None


def parse_daily_page(body, out):
    """One page of an answer: {"bars": {SYM: [{"t", "o", "h", "l", "c", "v"}]}, "next_page_token"}. Adds to out
    (symbol -> [DailyBar]); (ok, next_token, why)."""
    try:
        doc = json.loads(body)
    except ValueError:
        doc = None
    if not isinstance(doc, dict):
        return False, "", "the bars answer is not a JSON object"
    if "bars" not in doc:
        m = doc.get("message")
        return False, "", m if isinstance(m, str) else "no bars in the answer"
    bars = doc["bars"]
    if isinstance(bars, dict):
        for sym in sorted(bars):
            rows = bars[sym]
            if not isinstance(rows, list):
                continue
            for r in rows:
                if not isinstance(r, dict) or not isinstance(r.get("t"), str):
                    continue
                t = cal.parse_time(r["t"])
                if t is None:
                    continue
                vals = [_fnum(r, k) for k in ("o", "h", "l", "c")]
                if any(x is None for x in vals):
                    continue
                v = _fnum(r, "v")
                b = DailyBar(cal.iso(cal.to_et(t).date), *vals, float(int(v)) if v is not None else 0.0)
                out.setdefault(sym, []).append(b)
    tok = doc.get("next_page_token")
    return True, tok if isinstance(tok, str) else "", ""


def fetch_daily_bars(f, symbols, first_day, key_record):
    """The bars of symbols from first_day (US Eastern midnight) on, 100 symbols a request, every page; a request that
    fails leaves its symbols missing; an "invalid symbol: X" answer asks again without X."""
    out = DailyFetch()
    names = {}   # the provider's symbol -> the list's symbol
    for s in symbols:
        a = alpaca_symbol(s)
        if not a:
            out.missing.append(s)
        else:
            names[a] = s
    names = dict(sorted(names.items()))
    d0 = cal.parse_date(first_day)
    if d0 is None:
        out.error = "bad first day " + first_day
        out.missing.extend(names.values())
        return out
    start = _iso_utc(cal.from_et(d0, 0))
    keys = list(names)
    raw = {}
    invalid = set()
    for i in range(0, len(keys), CHUNK):
        ck = keys[i:i + CHUNK]
        attempt = 0
        while attempt < 6 and ck:
            attempt += 1
            got = {}   # one request's pages: all of them or none
            token, why, ok = "", "", True
            for _page in range(200):
                params = [("symbols", ",".join(ck)), ("timeframe", "1Day"), ("start", start), ("limit", "10000"),
                          ("feed", "sip"), ("adjustment", "all"), ("sort", "asc")]
                if token:
                    params.append(("page_token", token))
                r = Request("alpaca_daily", "alpaca_daily", "/v2/stocks/bars", params, list(KEY_HEADERS), key_record,
                            list(ck))
                out.requests += 1
                a = f.get(r)
                if a.status != 200:
                    why = ("HTTP %d" % a.status + (": " + a.body[:200] if a.body else "")) if a.status else a.error
                    ok = False
                    break
                good, token, why = parse_daily_page(a.body, got)
                if not good:
                    ok = False
                    break
                if not token:
                    break
            if ok:
                for k, v in got.items():
                    raw.setdefault(k, []).extend(v)
                break
            m = _INVALID.search(why)
            bad = m.group(1) if m else ""
            if bad and bad in ck:   # again without it
                invalid.add(bad)
                ck.remove(bad)
                continue
            out.error = why
            out.failed += 1
            break
    for b in sorted(invalid):
        out.invalid.append(names.get(b, ""))
    for a, s in names.items():
        by_day = {}   # one bar a day: the last kept
        for b in raw.get(a, []):
            by_day[b.day] = b
        if not by_day:
            out.missing.append(s)
            continue
        out.bars[s] = [by_day[d] for d in sorted(by_day)]
    out.bars = dict(sorted(out.bars.items()))
    return out


# ---------------- the assets list (names, no prices) ----------------

@dataclass
class AssetsFetch:
    names: dict = field(default_factory=dict)
    source: str = ""     # what answered, or why nothing did
    ok: bool = False     # an answer with at least min_names names


def fetch_asset_names(f, key_record, min_names):
    out = AssetsFetch()
    r = Request("alpaca_assets", "alpaca_assets", "/v2/assets", [("status", "active"), ("asset_class", "us_equity")],
                list(KEY_HEADERS), key_record)
    a = f.get(r)
    if a.status != 200:
        out.source = "Alpaca trading API: " + ("HTTP %d" % a.status if a.status else a.error)
        return out
    try:
        doc = json.loads(a.body)
    except ValueError:
        out.source = "Alpaca trading API: the answer is not JSON"
        return out
    got = names_from_assets(doc, False)
    if len(got) < min_names:
        out.source = "Alpaca trading API: only %d names" % len(got)
        return out
    out.names = got
    out.ok = True
    out.source = "Alpaca trading API /v2/assets (%d names)" % len(got)
    return out
