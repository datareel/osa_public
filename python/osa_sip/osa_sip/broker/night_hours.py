# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Webull's overnight session hours (broker/night.py) and the night ledger's state: standard library only, so the
trader manager (trader_manager.py) can ask without pandas.
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path

NIGHT_START = datetime.time(20, 0)
NIGHT_END = datetime.time(4, 0)
NIGHT_EVENINGS = (6, 0, 1, 2, 3)            # Sunday to Thursday evenings


def evening_of(now: datetime.datetime) -> datetime.date:
    """The evening a night belongs to: today from 20:00, else yesterday (the night that ended at 4:00)."""
    return now.date() if now.time() >= NIGHT_START else now.date() - datetime.timedelta(days=1)


def night_ok(evening: datetime.date, holidays=()) -> bool:
    """Does Webull's overnight session run on this evening: Sunday to Thursday, the next morning a trading day."""
    morning = evening + datetime.timedelta(days=1)
    return evening.weekday() in NIGHT_EVENINGS and morning.isoformat() not in set(holidays or ())


def in_night(now: datetime.datetime, holidays=()) -> bool:
    """Is `now` (naive US Eastern) inside an overnight session."""
    t = now.time()
    return (t >= NIGHT_START or t < NIGHT_END) and night_ok(evening_of(now), holidays)


def holidays_from(var_dir) -> list:
    """The SIP manager's market holidays ($OSAetc/osa_sip_manager/config.json, else the old one in
    $OSAvar/osa_sip_manager), [] when unreadable."""
    try:
        from ..manager import state_config
        doc = json.loads(Path(state_config(Path(var_dir) / 'osa_sip_manager')).read_text(encoding='utf-8'))
        return [str(d) for d in doc.get('holidays') or []]
    except Exception:                       # noqa: BLE001 - no holiday list: the weekdays decide
        return []


def something_open(paths, mode: str, now: datetime.datetime) -> bool:
    """The night ledger of the evening `now` belongs to shows shares held or orders working."""
    try:
        state = _ledger()(paths.night_ledger_file(mode, evening_of(now))).state()
        return bool(state.held() or state.open_orders())
    except Exception:                       # noqa: BLE001 - unreadable: let the night pass look
        return True


def _ledger():
    from .ledger import Ledger
    return Ledger
