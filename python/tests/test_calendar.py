# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The calendar against the NYSE tables for 2026-2027 (holidays) and 2026-2028 (early closes), the DST switch and the
sessions (the engine's test_calendar, case for case)."""
import unittest

from osa.calendar import market as cal
from osa.calendar.market import Session


def D(s):
    return cal.parse_date(s)


def days(a, b):
    for z in range(cal.days_from_civil(D(a)), cal.days_from_civil(D(b)) + 1):
        yield cal.civil_from_days(z)


class Calendar(unittest.TestCase):
    def test_holidays_2026_2027(self):
        want = {"2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03",
                "2026-09-07", "2026-11-26", "2026-12-25", "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26",
                "2027-05-31", "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"}
        got = {cal.iso(d) for d in days("2026-01-01", "2027-12-31") if cal.is_holiday(d) and cal.weekday(d) not in (0, 6)}
        self.assertEqual(got, want)

    def test_early_closes(self):
        want = {"2026-11-27", "2026-12-24", "2027-11-26", "2028-07-03", "2028-11-24"}
        got = {cal.iso(d) for d in days("2026-01-01", "2028-12-31") if cal.is_early_close(d)}
        self.assertEqual(got, want)
        self.assertEqual(cal.close_minute(D("2026-11-27")), 780)
        self.assertEqual(cal.close_minute(D("2026-12-11")), 960)
        self.assertEqual(cal.session_end_minute(D("2026-11-27"), Session.Post), 1020)

    def test_saturday_new_year_not_observed(self):
        # 2028-01-01 is a Saturday: NYSE does not close on Friday 2027-12-31
        self.assertFalse(cal.is_holiday(D("2027-12-31")))
        self.assertTrue(cal.is_trading_day(D("2027-12-31")))

    def test_eastern_time_and_dst(self):
        t = cal.parse_time("2026-12-11T14:35:00Z")
        e = cal.to_et(t)
        self.assertEqual(cal.iso(e.date), "2026-12-11")
        self.assertEqual(e.minute, 9 * 60 + 35)   # EST: UTC-5
        self.assertEqual(cal.to_et(cal.parse_time("2026-07-01T13:35:00Z")).minute, 9 * 60 + 35)   # EDT: UTC-4
        self.assertEqual(cal.et_iso(cal.from_et(D("2026-12-11"), 575)), "2026-12-11T09:35:00")
        self.assertEqual(cal.et_iso(cal.parse_time("2026-12-11T09:35:10")), "2026-12-11T09:35:10")
        # the 2026 switches: 03-08 and 11-01
        self.assertEqual(cal.et_offset(cal.from_et(D("2026-03-09"), 600)), -4 * 3600)
        self.assertEqual(cal.et_offset(cal.from_et(D("2026-03-06"), 600)), -5 * 3600)
        self.assertEqual(cal.et_offset(cal.from_et(D("2026-11-02"), 600)), -5 * 3600)

    def test_sessions(self):
        d = D("2026-12-11")
        self.assertEqual(cal.session_at(cal.from_et(d, 239)), Session.Closed)
        self.assertEqual(cal.session_at(cal.from_et(d, 240)), Session.Pre)
        self.assertEqual(cal.session_at(cal.from_et(d, 570)), Session.Regular)
        self.assertEqual(cal.session_at(cal.from_et(d, 960)), Session.Post)
        self.assertEqual(cal.session_at(cal.from_et(d, 1200)), Session.Closed)
        self.assertEqual(cal.session_at(cal.from_et(D("2026-12-12"), 600)), Session.Closed)   # Saturday
        self.assertEqual(cal.session_at(cal.from_et(D("2026-11-27"), 800)), Session.Post)     # after the 13:00 early close
        self.assertEqual(cal.parse_hhmm("09:35"), 575)
        self.assertEqual(cal.parse_hhmm("9:35"), -1)
        self.assertEqual(cal.parse_hhmm("24:00"), -1)

    # the twin's own checks of the ported date arithmetic
    def test_civil_round_trip_and_weekday(self):
        for z in range(-800000, 800000, 997):
            self.assertEqual(cal.days_from_civil(cal.civil_from_days(z)), z)
        self.assertEqual(cal.days_from_civil(cal.Date(1970, 1, 1)), 0)
        self.assertEqual(cal.weekday(cal.Date(1970, 1, 1)), 4)    # a Thursday
        self.assertEqual(cal.weekday(cal.Date(1969, 12, 28)), 0)  # a Sunday, before day 0
        self.assertEqual(cal.weekday(cal.Date(2026, 12, 15)), 2)  # a Tuesday

    def test_matches_the_system_time_zone_rules(self):
        try:
            from zoneinfo import ZoneInfo
            tz = ZoneInfo("America/New_York")
        except Exception:
            self.skipTest("no time zone data on this system")
        import datetime
        for utc in range(cal.parse_time("2026-01-01T00:00:00Z"), cal.parse_time("2028-12-31T00:00:00Z"), 3600 * 7 + 60):
            off = datetime.datetime.fromtimestamp(utc, tz).utcoffset().total_seconds()
            self.assertEqual(cal.et_offset(utc), off, cal.et_iso(utc))

    def test_parse_date_and_time_edges(self):
        self.assertIsNone(cal.parse_date("2026-02-30"))
        self.assertIsNone(cal.parse_date("2026-13-01"))
        self.assertIsNone(cal.parse_date("2026-1-1"))       # shorter than 10 characters
        self.assertEqual(cal.parse_date("2026-12-15T10:00"), cal.Date(2026, 12, 15))
        self.assertIsNone(cal.parse_time("2026-12-15"))
        self.assertIsNone(cal.parse_time("2026-12-15T24:00"))
        self.assertEqual(cal.parse_time("2026-12-15 09:30"), cal.from_et(D("2026-12-15"), 570))
        self.assertEqual(cal.hhmm(575), "09:35")


    def test_overnight_session_only_before_a_trading_day(self):
        # the overnight venue (A98): 20:00 ET on a day whose next day is a trading day, to 04:00 ET of that day
        def at(day, h, m=0):
            return cal.overnight_open(cal.from_et(D(day), h * 60 + m))
        self.assertFalse(at("2026-12-18", 21))        # Friday 21:00: Saturday is no trading day
        self.assertFalse(at("2026-12-19", 1))         # Saturday 01:00 (the 12/19 feed test)
        self.assertFalse(at("2026-12-19", 21))        # Saturday 21:00
        self.assertFalse(at("2026-12-20", 1))         # Sunday 01:00
        self.assertFalse(at("2026-12-20", 19, 59))    # Sunday 19:59: not yet
        self.assertTrue(at("2026-12-20", 20))         # Sunday 20:00: the night before Monday opens
        self.assertTrue(at("2026-12-20", 21))
        self.assertTrue(at("2026-12-21", 2))          # Monday 02:00
        self.assertTrue(at("2026-12-21", 3, 59))
        self.assertFalse(at("2026-12-21", 4))         # Monday 04:00: the overnight session ended
        self.assertFalse(at("2026-12-21", 12))        # the day
        self.assertTrue(at("2026-12-21", 21))         # Monday 21:00
        self.assertTrue(at("2026-12-18", 2))          # Friday 02:00: Friday is a trading day
        self.assertFalse(at("2026-12-24", 21))        # Thursday 21:00 before Christmas (a holiday)
        self.assertFalse(at("2026-12-25", 2))         # Christmas 02:00
        self.assertFalse(at("2026-12-27", 19))
        self.assertTrue(at("2026-12-27", 20))         # Sunday 2026-12-27 20:00 before Monday 12-28
        self.assertFalse(at("2026-11-25", 22))        # the night before Thanksgiving
        self.assertTrue(at("2026-11-26", 22))         # Thanksgiving night before the 11-27 early close day
        self.assertEqual(cal.iso(cal.overnight_day(cal.from_et(D("2026-12-18"), 21 * 60))), "2026-12-19")
        self.assertEqual(cal.iso(cal.overnight_day(cal.from_et(D("2026-12-19"), 60))), "2026-12-19")

    def test_before_first_input_only_in_the_grace_of_the_pre_market(self):
        # 12/24 04:00:15: the first runs ran before the day's first snapshot / scan (the newest was the evening's). In
        # the first grace minutes of a trading day's pre-market an input from before 04:00 is a wait; after the
        # grace, on an input of today, or on a closed day it is not (a stale input fails as before)
        evening = cal.from_et(D("2026-12-23"), 19 * 60 + 59)
        t = cal.from_et(D("2026-12-24"), 4 * 60) + 15
        self.assertTrue(cal.before_first_input(t, evening, 5))
        self.assertTrue(cal.before_first_input(t, 0, 5))                                  # no input at all yet
        self.assertFalse(cal.before_first_input(cal.from_et(D("2026-12-24"), 4 * 60 + 5), evening, 5))   # grace over
        self.assertTrue(cal.before_first_input(cal.from_et(D("2026-12-24"), 4 * 60 + 9), evening, 10))
        self.assertFalse(cal.before_first_input(t, cal.from_et(D("2026-12-24"), 4 * 60), 5))   # today's input, stale
        self.assertFalse(cal.before_first_input(cal.from_et(D("2026-12-24"), 3 * 60 + 59), evening, 5))
        self.assertFalse(cal.before_first_input(cal.from_et(D("2026-12-25"), 4 * 60) + 15, evening, 5))   # a holiday


if __name__ == "__main__":
    unittest.main()
