# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Stock splits (CHANGELOG A433), the engine's core/splits.h. The file <osa_data>/market/splits.json (schema splits/1,
written by the engine's `osa_services market splits`) and the arithmetic a holder needs: on the ex date a position of q
shares becomes q x new / old shares, every price of its plan is divided by the same ratio, and what it cost does not
change. The hold book (hold/book.py apply_splits) uses it."""
import math
from dataclasses import dataclass

from osa.core import json_io
from osa.core.cnum import is_num
from osa.core.types import _llround


@dataclass
class Split:
    symbol: str = ""
    ex_date: str = ""      # YYYY-MM-DD: the first day the stock trades at the new price
    new_rate: float = 0.0  # new_rate shares for old_rate shares (4 for 1; a reverse split 1 for 10)
    old_rate: float = 0.0

    def ratio(self):
        return self.new_rate / self.old_rate if self.old_rate > 0 else 0.0

    def ok(self):
        """A ratio no real split has is a data error, never applied."""
        r = self.ratio()
        return (bool(self.symbol) and len(self.ex_date) == 10 and math.isfinite(r) and 0.0001 <= r <= 10000
                and abs(r - 1) > 1e-9)


def splits_path(osa_data):
    return osa_data + "/market/splits.json"


def split_json(s):
    return {"symbol": s.symbol, "ex_date": s.ex_date, "new_rate": float(s.new_rate), "old_rate": float(s.old_rate)}


def parse_splits(lst):
    """The usable splits of a list of split_json objects, oldest ex date first, one a symbol and day."""
    out = []
    if not isinstance(lst, list):
        return out
    for x in lst:
        if not (isinstance(x, dict) and isinstance(x.get("symbol"), str) and isinstance(x.get("ex_date"), str)
                and is_num(x.get("new_rate")) and is_num(x.get("old_rate"))):
            continue
        s = Split(x["symbol"], x["ex_date"], float(x["new_rate"]), float(x["old_rate"]))
        if s.ok():
            out.append(s)
    out.sort(key=lambda s: (s.ex_date, s.symbol))
    uniq = []
    for s in out:   # std::unique: consecutive repeats of a symbol and day
        if uniq and uniq[-1].symbol == s.symbol and uniq[-1].ex_date == s.ex_date:
            continue
        uniq.append(s)
    return uniq


def load_splits(path):
    """(splits, "") or (None, why) when the file is missing or is not a splits/1 file."""
    j, why = json_io.read_json(path)
    if j is None:
        return None, why
    if not isinstance(j, dict) or j.get("schema") != "splits/1" or "splits" not in j:
        return None, path + ": not a splits/1 file"
    return parse_splits(j["splits"]), ""


@dataclass
class Dividend:
    """A439: a cash dividend, in the same file ("dividends": [{"symbol", "ex_date", "rate"}], dollars a share). Who
    held the stock before the ex date is paid."""
    symbol: str = ""
    ex_date: str = ""
    rate: float = 0.0


def dividend_json(d):
    return {"symbol": d.symbol, "ex_date": d.ex_date, "rate": float(d.rate)}


def parse_dividends(lst):
    """The usable rows, oldest first; two payments of one day (a special with the regular one) are one sum."""
    out = []
    if not isinstance(lst, list):
        return out
    for x in lst:
        if not (isinstance(x, dict) and isinstance(x.get("symbol"), str) and isinstance(x.get("ex_date"), str)
                and is_num(x.get("rate"))):
            continue
        d = Dividend(x["symbol"], x["ex_date"], float(x["rate"]))
        if not d.symbol or len(d.ex_date) != 10 or not math.isfinite(d.rate) or d.rate <= 0 or d.rate > 10000:
            continue
        same = next((o for o in out if o.symbol == d.symbol and o.ex_date == d.ex_date), None)
        if same is None:
            out.append(d)
        else:
            same.rate += d.rate
    out.sort(key=lambda d: (d.ex_date, d.symbol))   # stable, as std::stable_sort
    return out


def load_dividends(path):
    """The known dividends, or None when there is no splits/1 file with a "dividends" list."""
    j, _ = json_io.read_json(path)
    if not isinstance(j, dict) or j.get("schema") != "splits/1" or "dividends" not in j:
        return None
    return parse_dividends(j["dividends"])


def split_price(p, s):
    """A price of before the split at the new scale (0 stays 0: no price)."""
    return p * s.old_rate / s.new_rate


def split_px(p, s):
    return _llround(split_price(float(p), s))


def split_qty(q, s):
    """(whole shares after the split, the part of a new share left over (paid in cash))."""
    v = float(q) * s.new_rate / s.old_rate
    whole = math.floor(v + 1e-6)
    frac = 0.0 if max(0.0, v - whole) < 1e-6 else v - whole
    return int(whole), frac


def before_split_scale(price, known_before, s):
    """True when price is at the scale from before the split, judged against a known price of before it (the nearer
    one by ratio): a bar provider may adjust its history hours after the ex date begins."""
    if not price > 0 or not known_before > 0:
        return False
    return abs(math.log(price / known_before)) < abs(math.log(price / split_price(known_before, s)))
