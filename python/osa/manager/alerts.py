# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""alerts: the ONE alert path (no alert scripts on cron lines, no second channel). Anything that needs the owner's eye
calls AlertLog.raise_(key, level, text, now); the alert is appended to $OSA_PUBLIC_DATA/var/alerts.jsonl as one JSON line:
  {"time": "2026-12-11T11:00:30", "day": "2026-12-11", "key": "job_fail_streak:regression_fit",
   "level": "warn", "text": "...", "source": self._source}
Each key is written at most daily_cap times per US Eastern day, then once every 4 hours while it is still raised
(A414); further raises of that key that day are only counted
("suppressed" in the status). The counts are rebuilt from the file, so a restart does not reset the cap. Delivery is
a later job that reads this file; this code makes no network call."""
from osa.calendar import market as cal
from osa.core import json_io

ALERT_REPEAT_SEC = 4 * 3600   # past the cap: at most one line per key in this time


class AlertLog:
    def __init__(self, path, daily_cap=3):
        self._path = path
        self._cap = daily_cap
        self._day = ""
        self._written = {}
        self._suppressed = {}
        self._last = {}   # key -> the time of today's last line
        self._source = "osa_manager"

    def set_source(self, source):
        """A210: the "source" of each line (default osa_manager; the ai group's manager writes osa_manager_ai)."""
        self._source = source

    def set_cap(self, cap):
        self._cap = cap

    def cap(self):
        return self._cap

    def path(self):
        return self._path

    def _load_day(self, day):
        self._day = day
        self._written = {}
        self._suppressed = {}
        self._last = {}
        for r in json_io.read_jsonl(self._path)[0]:
            if isinstance(r, dict) and r.get("day", "") == day:
                k = r.get("key", "")
                self._written[k] = self._written.get(k, 0) + 1
                t = cal.parse_time(r.get("time", "")) if isinstance(r.get("time"), str) else None
                if t is not None:
                    self._last[k] = max(self._last.get(k, 0), t)

    def raise_(self, key, level, text, now):
        """True when the alert was written; False when the key's cap for today is used up (it is counted instead)."""
        day = cal.iso(cal.to_et(now).date)
        if day != self._day:
            self._load_day(day)
        # A414: a key past its cap is written again when its last line is hours old: a problem that lasts, or comes
        # back in the evening, is not silent because the morning used up the day's lines
        if self._written.get(key, 0) >= self._cap and now - self._last.get(key, 0) < ALERT_REPEAT_SEC:
            self._suppressed[key] = self._suppressed.get(key, 0) + 1
            return False
        rec = {"time": cal.et_iso(now), "day": day, "key": key, "level": level, "text": text, "source": self._source}
        if not json_io.append_jsonl(self._path, rec)[0]:
            return False
        self._written[key] = self._written.get(key, 0) + 1
        self._last[key] = now
        return True

    def written_today(self, key):
        return self._written.get(key, 0)

    def suppressed_today(self, key):
        return self._suppressed.get(key, 0)

    def status(self):
        return {"day": self._day, "daily_cap": self._cap, "written": dict(sorted(self._written.items())),
                "suppressed": dict(sorted(self._suppressed.items()))}
