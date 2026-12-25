# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""alert: the news service's alerts, appended to $OSA_PUBLIC_DATA/var/alerts.jsonl as
  {"time": "<US Eastern ISO>", "key": "...", "level": "info|warning|error", "text": "..."}
with a daily cap per key (a key raised more than cap times in one US Eastern day is counted, not written again). The
count-then-append runs under a lock (json_io.with_lock), so two processes never both write the last allowed alert."""
from osa.calendar import market as cal
from osa.core import json_io


def alerts_path(prod_data):
    return prod_data + "/var/alerts.jsonl"


def alerts_today(prod_data, now, key):
    """how many times key was written on the US Eastern day of now"""
    day = cal.et_iso(now)[:10]
    return sum(1 for r in json_io.read_jsonl(alerts_path(prod_data))[0]
               if isinstance(r, dict) and r.get("key", "") == key and str(r.get("time", ""))[:10] == day)


def raise_alert(prod_data, now, key, level, text, daily_cap=3):
    """True when the alert was written; False when the key already reached cap today (or the file cannot be written)"""
    wrote = [False]
    path = alerts_path(prod_data)

    def go():
        if alerts_today(prod_data, now, key) >= daily_cap:
            return
        wrote[0] = json_io.append_jsonl(path, {"time": cal.et_iso(now), "key": key, "level": level, "text": text})[0]
    try:
        json_io.with_lock(path, go)
    except OSError:
        return False
    return wrote[0]
