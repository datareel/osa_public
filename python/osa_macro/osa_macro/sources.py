# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Pluggable expectation / actual sources for the readings (consensus, prior, actual).

A source is a callable (day: date, event: str) -> dict | None, returning any of
{'consensus': {...}, 'prior': {...}, 'actual': {...}, 'source': 'name'} with the readings' number names (core_mom,
mom, core_yoy, yoy; FOMC expected_bp / change_bp / tone; jobs payrolls_k). register(name, fn) adds one; fill(day,
event) asks them in order and writes the first answer into the readings file.

Built in: none that fetch. 11/10 check (code only, no request made): no API the repo uses has an economic calendar
client (python/osa_news/apis, get_market_data/finviz*). Candidates for the owner to choose from, each needing its own
client and its key in the EPDB: Finviz's economic calendar page (calendar.ashx shows Actual / Expected / Prior; an
Elite export of it is not confirmed), Finnhub /calendar/economic (paid tier), Benzinga economics calendar
(consensus, a separate product), Alpha Vantage CPI / FEDERAL_FUNDS_RATE (actuals only, no consensus); FOMC
market-implied odds need a futures-based source (CME FedWatch, no free API). Until one is wired: `osa_macro.sh set
DAY EVENT --consensus ... --actual ...` by hand, or the reaction alone (osa_macro.sh react).
"""

from __future__ import annotations

from . import calendar_db as cdb

_SOURCES: list = []


def register(name: str, fn) -> None:
    _SOURCES.append((name, fn))


def names() -> list:
    return [n for n, _ in _SOURCES]


def fill(day, event: str, write: bool = True) -> dict | None:
    """The first source's answer for the event (written into the readings unless write=False); None when none
    answers. A failing source is skipped."""
    for name, fn in _SOURCES:
        try:
            got = fn(day, event)
        except Exception:               # noqa: BLE001 - one bad source never stops the others
            continue
        if got:
            got = {**got, 'source': got.get('source') or name}
            if write:
                cdb.update_reading(day, cdb.group_of(event), **{k: got.get(k) for k in
                                                                ('consensus', 'prior', 'actual', 'source')})
            return got
    return None
