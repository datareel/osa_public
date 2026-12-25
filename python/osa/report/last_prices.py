# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The last price a core itself traded on: the last bar close of each symbol in a day folder's inputs.jsonl (the
windows, the trade report). Twin of cpp/src/report/last_prices.{h,cpp}."""
import json
import os

from osa.calendar import market as cal
from osa.core.types import dollars


class LastPrice:
    def __init__(self, price=0.0, t=0, at=""):
        self.price, self.t, self.at = price, t, at   # at: HH:MM:SS ET


def _int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def last_bar_prices(day_folder, symbols, tail_bytes=262144):
    """{symbol: LastPrice}; a symbol with no bar is left out. The last tail_bytes of the file are read first, the
    whole file only when a symbol is not in them."""
    out = {}
    want = set(symbols)
    if not want:
        return out
    path = os.path.join(day_folder, "inputs.jsonl")
    span = tail_bytes
    while True:
        try:
            with open(path, "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                frm = size - span if span > 0 and size > span else 0
                f.seek(frm)
                text = f.read(size - frm)
        except OSError:
            return out
        end = text.rfind(b"\n")   # after it: a line still being written
        while end != -1 and len(out) < len(want):
            nl = -1 if end == 0 else text.rfind(b"\n", 0, end)
            if nl == -1 and frm > 0:
                break   # the first line of a tail is cut
            try:
                r = json.loads(text[nl + 1:end].decode("utf-8", "replace"))
            except ValueError:
                r = None
            if isinstance(r, dict) and r.get("type") == "minute" and isinstance(r.get("bars"), list):
                for b in r["bars"]:
                    if (isinstance(b, list) and len(b) >= 6 and isinstance(b[0], str) and _int(b[1]) and _int(b[5])
                            and b[0] in want):
                        cur = out.get(b[0])
                        if cur is None or b[1] >= cur.t:
                            out[b[0]] = LastPrice(dollars(b[5]), b[1], cal.et_iso(b[1])[11:19])
            if nl == -1:
                break
            end = nl
        if frm == 0 or len(out) == len(want):
            return out
        out = {}
        span = 0
