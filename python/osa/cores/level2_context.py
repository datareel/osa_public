# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The Level 2 data an AI core's context carries (a "level2" section; docs/level2.md), the twin of
cpp/src/cores/level2_context.*. Data only: no rule reads it for an AI core. The manager publishes where the readings
are and the time of its cycle (publish); context_for answers from the depth job's file (trading/level2_book.py).
Nothing published (a replay): {"missing": "level2 not published by the manager"}."""
import threading

from osa.calendar import market as cal
from osa.trading.level2_book import Level2File, book_read_json, level2_day_path

_mu = threading.Lock()
_g = {"prod_data": "", "now": 0, "max_age": 120}
_file = Level2File()


def publish(prod_data, now, max_age_sec=120):
    """The manager, each cycle: the data root and the cycle's time (0: unpublished)."""
    with _mu:
        _g.update(prod_data=prod_data, now=now, max_age=max_age_sec)
        if now > 0 and prod_data:
            _file.set_path(level2_day_path(prod_data, cal.to_et(now).date))


def context_for(symbols):
    with _mu:
        if _g["now"] <= 0 or not _g["prod_data"]:
            return {"missing": "level2 not published by the manager"}
        if not symbols:
            return {"missing": "no symbols asked"}
        syms, known = {}, 0
        for s in symbols:
            b = _file.latest(s, _g["now"], _g["max_age"])
            known += 1 if b.known else 0
            syms[s] = book_read_json(b)
        out = {"as_of": cal.et_iso(_g["now"])[:19], "max_age_sec": _g["max_age"], "symbols": syms}
        if not known:
            out["note"] = "no fresh Level 2 book for these symbols"
        return out
