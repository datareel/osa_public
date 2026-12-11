# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA macro events (the owner 11/10: "FOMC and CPI needs to be accounted for volatility swings, especially at 8:30 on CPI
days"; docs/automation/osa_macro.md).

One shared package for every trader (the SIP day trader, the TAM / FAM hold traders):

  calendar   the scheduled US macro events with their US Eastern times (CPI 08:30, FOMC 14:00 + press 14:30, PPI,
             jobs, minutes): $OSA_DATA/etc/macro_calendar.json (input, hand-kept; repo template in data/)
  readings   what was measured: consensus / prior / actual, the surprise step -2..+2 (+ = hot / hawkish), the market
             reaction (1/5/15 min SPY, QQQ, TLT, UUP) and its own step: $OSA_DATA/db/macro/readings.json (durable)
  events     the published contract for other readers: $OSA_DATA/proc/macro/events.json (rebuilt from the two above;
             proc/ is temporary, the durable copy is the readings file)

The steps are a measured SURPRISE / REACTION scale, never a forecast of the number (the owner 11/05: patterns, not
predictions). Every trader rule built on them may only block, shrink or extend; never loosen a limit.

Small API (standard library only):

    from osa_macro import events, upcoming, reading, windows      # calendar + readings, live
    from osa_macro.published import load, upcoming, latest, on_day  # the events.json reader (hold side)
"""

from .calendar_db import (Event, Window, calendar_path, events, group_of, load_calendar, readings_path,  # noqa: F401
                          reading, upcoming, validate, windows)
from .scale import Reading, cpi_step, fomc_step, label_of, reaction_step  # noqa: F401

SCHEMA_VERSION = 1
