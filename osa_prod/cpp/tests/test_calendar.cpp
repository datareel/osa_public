// SPDX-License-Identifier: GPL-3.0-or-later
// The calendar against the old OSA's own tables (osa_managers/sip_manager.cpp NYSE holidays 2026-2027 and
// market_calendar.h early closes), the DST switch and the sessions.
#include <set>

#include "calendar.h"
#include "test_main.h"

using namespace osa;
using namespace osa::cal;

static Date D(const char *s) {
  Date d;
  parse_date(s, d);
  return d;
}

TEST(holidays_match_old_osa_2026_2027) {
  std::set<std::string> want = {"2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19",
                                "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25", "2027-01-01", "2027-01-18",
                                "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05", "2027-09-06",
                                "2027-11-25", "2027-12-24"};
  std::set<std::string> got;
  for(long z = days_from_civil(D("2026-01-01")); z <= days_from_civil(D("2027-12-31")); z++) {
    Date d = civil_from_days(z);
    if(is_holiday(d) && weekday(d) != 0 && weekday(d) != 6) got.insert(iso(d));
  }
  CHECK(got == want);
}

TEST(early_closes_match_old_osa) {
  std::set<std::string> want = {"2026-11-27", "2026-12-24", "2027-11-26", "2028-07-03", "2028-11-24"};
  std::set<std::string> got;
  for(long z = days_from_civil(D("2026-01-01")); z <= days_from_civil(D("2028-12-31")); z++) {
    Date d = civil_from_days(z);
    if(is_early_close(d)) got.insert(iso(d));
  }
  CHECK(got == want);
  CHECK_EQ(close_minute(D("2026-11-27")), 780);
  CHECK_EQ(close_minute(D("2026-12-11")), 960);
  CHECK_EQ(session_end_minute(D("2026-11-27"), Session::Post), 1020);
}

TEST(saturday_new_year_not_observed) {
  // 2028-01-01 is a Saturday: NYSE does not close on Friday 2027-12-31
  CHECK(!is_holiday(D("2027-12-31")));
  CHECK(is_trading_day(D("2027-12-31")));
}

TEST(eastern_time_and_dst) {
  Ts t;
  CHECK(parse_time("2026-12-11T14:35:00Z", t));
  EtTime e = to_et(t);
  CHECK_EQ(iso(e.date), std::string("2026-12-11"));
  CHECK_EQ(e.minute, 9 * 60 + 35);   // EST: UTC-5
  CHECK(parse_time("2026-07-01T13:35:00Z", t));
  CHECK_EQ(to_et(t).minute, 9 * 60 + 35);   // EDT: UTC-4
  Ts back = from_et(D("2026-12-11"), 575);
  CHECK_EQ(et_iso(back), std::string("2026-12-11T09:35:00"));
  CHECK(parse_time("2026-12-11T09:35:10", t));
  CHECK_EQ(et_iso(t), std::string("2026-12-11T09:35:10"));
  // the 2026 switches: 03-08 and 11-01
  CHECK_EQ(et_offset(from_et(D("2026-03-09"), 600)), -4 * 3600);
  CHECK_EQ(et_offset(from_et(D("2026-03-06"), 600)), -5 * 3600);
  CHECK_EQ(et_offset(from_et(D("2026-11-02"), 600)), -5 * 3600);
}

TEST(sessions) {
  Date d = D("2026-12-11");
  CHECK(session_at(from_et(d, 239)) == Session::Closed);
  CHECK(session_at(from_et(d, 240)) == Session::Pre);
  CHECK(session_at(from_et(d, 570)) == Session::Regular);
  CHECK(session_at(from_et(d, 960)) == Session::Post);
  CHECK(session_at(from_et(d, 1200)) == Session::Closed);
  CHECK(session_at(from_et(D("2026-12-12"), 600)) == Session::Closed);   // Saturday
  CHECK(session_at(from_et(D("2026-11-27"), 800)) == Session::Post);     // after the 13:00 early close
  CHECK_EQ(parse_hhmm("09:35"), 575);
  CHECK_EQ(parse_hhmm("9:35"), -1);
  CHECK_EQ(parse_hhmm("24:00"), -1);
}

TEST(overnight_session_only_before_a_trading_day) {
  // the overnight venue (A98): 20:00 ET on a day whose next day is a trading day, to 04:00 ET of that day
  auto at = [](const char *day, int h, int m = 0) { return overnight_open(from_et(D(day), h * 60 + m)); };
  CHECK(!at("2026-12-18", 21));        // Friday 21:00: Saturday is no trading day
  CHECK(!at("2026-12-19", 1));         // Saturday 01:00 (the 12/19 feed test)
  CHECK(!at("2026-12-19", 21));        // Saturday 21:00
  CHECK(!at("2026-12-20", 1));         // Sunday 01:00
  CHECK(!at("2026-12-20", 19, 59));    // Sunday 19:59: not yet
  CHECK(at("2026-12-20", 20));         // Sunday 20:00: the night before Monday opens
  CHECK(at("2026-12-20", 21));         // Sunday 21:00
  CHECK(at("2026-12-21", 2));          // Monday 02:00
  CHECK(at("2026-12-21", 3, 59));
  CHECK(!at("2026-12-21", 4));         // Monday 04:00: the overnight session ended
  CHECK(!at("2026-12-21", 12));        // the day
  CHECK(at("2026-12-21", 21));         // Monday 21:00
  CHECK(at("2026-12-18", 2));          // Friday 02:00: Friday is a trading day
  CHECK(!at("2026-12-24", 21));        // Thursday 21:00 before Christmas (Friday 2026-12-25, a holiday)
  CHECK(!at("2026-12-25", 2));         // Christmas 02:00
  CHECK(!at("2026-12-27", 19));
  CHECK(at("2026-12-27", 20));         // Sunday 2026-12-27 20:00 before Monday 12-28
  CHECK(!at("2026-11-25", 22));        // the night before Thanksgiving
  CHECK(at("2026-11-26", 22));         // Thanksgiving night before the 11-27 early close day
  CHECK_EQ(iso(overnight_day(from_et(D("2026-12-18"), 21 * 60))), std::string("2026-12-19"));
  CHECK_EQ(iso(overnight_day(from_et(D("2026-12-19"), 60))), std::string("2026-12-19"));
}

// 12/24 04:00:15: news_hot_minute and sip_fast_gainers ran before the day's first snapshot / scan (the newest was the
// evening's). In the first grace minutes of a trading day's pre-market an input from before 04:00 is a wait; after
// the grace, on an input of today, or on a closed day it is not (a stale input fails as before)
TEST(before_first_input_only_in_the_grace_of_the_pre_market) {
  Ts evening = from_et(D("2026-12-23"), 19 * 60 + 59);
  Ts t = from_et(D("2026-12-24"), 4 * 60) + 15;
  CHECK(before_first_input(t, evening, 5));
  CHECK(before_first_input(t, 0, 5));                                      // no input at all yet
  CHECK(!before_first_input(from_et(D("2026-12-24"), 4 * 60 + 5), evening, 5));   // the grace is over: a failure
  CHECK(before_first_input(from_et(D("2026-12-24"), 4 * 60 + 9), evening, 10));
  CHECK(!before_first_input(t, from_et(D("2026-12-24"), 4 * 60), 5));     // today's input, stale: not a wait
  CHECK(!before_first_input(from_et(D("2026-12-24"), 3 * 60 + 59), evening, 5));
  CHECK(!before_first_input(from_et(D("2026-12-25"), 4 * 60) + 15, evening, 5));   // a holiday
}

TEST_MAIN()
