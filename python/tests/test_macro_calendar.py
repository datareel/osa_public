# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The macro calendar: one file loaded strictly (unknown keys refused, the whole file refused on any error); the
data root's own copy wins over the repo's; the pause window (the engine's test_macro_pause, calendar part)."""
import os
import shutil
import tempfile
import unittest

from osa.calendar import macro
from osa.calendar import market as cal
from osa.core import json_io

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repository root
DAY = cal.Date(2026, 12, 11)


class MacroCalendar(unittest.TestCase):
    def test_calendar_loads_strictly(self):
        v, e = macro.load_macro_calendar({"schema": "macro_calendar/1", "events": [
            {"date": "2026-12-16", "time": "14:00", "name": "FOMC decision", "major": True}]})
        self.assertEqual(e, [])
        self.assertEqual(len(v), 1)
        self.assertEqual(v[0].at, cal.from_et(cal.Date(2026, 12, 16), 14 * 60))
        ev = lambda **kw: {"schema": "macro_calendar/1", "events": [dict({"date": "2026-12-16", "time": "14:00", "name": "X", "major": True}, **kw)]}
        no_name = ev()
        del no_name["events"][0]["name"]
        for doc, why in [({"schema": "macro_calendar/1", "events": [], "types": {}}, "types: unknown key"),
                         ({"schema": "macro_calendar/2", "events": []}, "schema: must be"),
                         ({"schema": "macro_calendar/1"}, "events: must be a list"),
                         (ev(group="FOMC"), "events[0].group: unknown key"),
                         (ev(time="2pm"), "events[0].time"),
                         (ev(date="2026-13-16"), "events[0].date"),
                         (ev(major="yes"), "events[0].major"),
                         (no_name, "events[0].name")]:
            out, errs = macro.load_macro_calendar(doc)
            self.assertEqual(out, [])   # refused whole: no event is used
            self.assertTrue(any(why in x for x in errs), "want %r in %r" % (why, errs))

    def test_repo_calendar_is_valid_and_has_major_events(self):
        v, e = macro.load_macro_calendar_file(os.path.join(REPO, "etc", "macro_calendar.json"))
        self.assertEqual(e, [])
        self.assertGreater(sum(1 for m in v if m.major), 0)
        self.assertEqual([m.at for m in v], sorted(m.at for m in v))

    def test_data_root_copy_wins(self):
        prod_root = tempfile.mkdtemp(prefix="osa_macro_")
        try:
            self.assertEqual(macro.macro_calendar_path(prod_root, REPO), os.path.join(REPO, "etc/macro_calendar.json"))
            ok, why = json_io.atomic_write(prod_root + "/etc/macro_calendar.json", "{}")
            self.assertTrue(ok, why)
            self.assertEqual(macro.macro_calendar_path(prod_root, REPO), os.path.join(prod_root, "etc/macro_calendar.json"))
        finally:
            shutil.rmtree(prod_root, ignore_errors=True)

    def test_major_events_and_pause_window(self):
        v, e = macro.load_macro_calendar_file(os.path.join(REPO, "tests", "fixtures", "macro_calendar_small.json"))
        self.assertEqual(e, [])
        major = macro.major_events_on(v, DAY)
        self.assertEqual([m.name for m in major], ["FOMC decision"])
        fomc = cal.from_et(DAY, 14 * 60)
        self.assertIsNone(macro.macro_pause_at(major, fomc - 15 * 60 - 1))
        self.assertEqual(macro.macro_pause_at(major, fomc - 15 * 60).name, "FOMC decision")
        self.assertEqual(macro.macro_pause_at(major, fomc + 15 * 60 - 1).name, "FOMC decision")
        self.assertIsNone(macro.macro_pause_at(major, fomc + 15 * 60))
        self.assertIsNotNone(macro.macro_pause_at(major, fomc + 29 * 60, window_min=30))
        back = macro.macro_events_from_json(macro.macro_events_json(major))
        self.assertEqual([(m.date, m.time, m.name, m.major, m.at) for m in back],
                         [(m.date, m.time, m.name, m.major, m.at) for m in major])


if __name__ == "__main__":
    unittest.main()
