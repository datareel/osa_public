// SPDX-License-Identifier: GPL-3.0-or-later
// `osa jobs check` (manager/job_check.h, CHANGELOG A419): the day's job slots against the manager's log, the lists' age by
// session (half day too), the alerts told once. The day is 2026-12-22 (a Tuesday) unless named.
#include <utime.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <sstream>

#include "job_check.h"
#include "json_io.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

static cal::Date D(const char *s) {
  cal::Date d;
  cal::parse_date(s, d);
  return d;
}
static Ts at(const char *day, int hh, int mm) { return cal::from_et(D(day), hh * 60 + mm); }
static JobSpec daily(const char *name, const char *when) {
  JobSpec j;
  j.name = name;
  j.command = {"true"};
  j.at = {when};
  return j;
}
static std::string line(const char *day, const std::string &hhmm, const std::string &job, const std::string &what) {
  return std::string(day) + "T" + hhmm + ":02 job " + job + ": " + what;
}
static const JobDay *row(const std::vector<JobDay> &v, const std::string &job) {
  for(const JobDay &r : v)
    if(r.job == job) return &r;
  return nullptr;
}
static void put(const std::string &p, const std::string &text, Ts t) {
  fs::create_directories(fs::path(p).parent_path());
  std::ofstream(p) << text;
  struct utimbuf u {static_cast<time_t>(t), static_cast<time_t>(t)};
  ::utime(p.c_str(), &u);
}

TEST(a_daily_job_that_did_not_run_is_a_fail) {
  const char *d = "2026-12-22";
  std::vector<JobSpec> jobs{daily("good", "09:00"), daily("silent", "09:00"), daily("bad", "09:00"), daily("later", "15:00"),
                            daily("lost", "09:00"), daily("new", "09:00")};
  std::vector<std::string> log{line(d, "09:00", "good", "started (due 09:00)"), line(d, "09:01", "good", "exit 0"),
                               line(d, "09:00", "bad", "started (due 09:00)"), line(d, "09:01", "bad", "exit 3"),
                               line(d, "10:00", "lost", "missed due 09:00 (the manager was not running)"), "2026-12-22T09:00:00 health: x", "short"};
  auto v = check_job_day(jobs, log, D(d), at(d, 12, 0), at("2026-12-01", 0, 0));
  CHECK_EQ(v.size(), size_t(5));   // "later" is not due yet
  CHECK_EQ(row(v, "good")->verdict, std::string("PASS"));
  CHECK_EQ(row(v, "silent")->verdict, std::string("FAIL"));
  CHECK(row(v, "silent")->alert);
  CHECK(row(v, "silent")->text.find("1 of 1 not run (09:00)") != std::string::npos);
  CHECK(row(v, "bad")->verdict == "FAIL" && !row(v, "bad")->alert);     // job_fail_streak tells it
  CHECK(row(v, "lost")->verdict == "FAIL" && !row(v, "lost")->alert);   // jobs_missed tells it
  // the job list changed at 11:00: a job with no line at all may be new
  v = check_job_day(jobs, log, D(d), at(d, 12, 0), at(d, 11, 0));
  CHECK_EQ(row(v, "new")->verdict, std::string("WARN"));
  CHECK(!row(v, "new")->alert);
  // a slot counts 3 minutes after its time
  CHECK(check_job_day({daily("silent", "09:00")}, {}, D(d), at(d, 9, 2), 1).empty());
  CHECK_EQ(check_job_day({daily("silent", "09:00")}, {}, D(d), at(d, 9, 3), 1).size(), size_t(1));
  // a day the job does not run on (a holiday), and a disabled one
  CHECK(check_job_day({daily("silent", "09:00")}, {}, D("2026-12-25"), at("2026-12-25", 12, 0), 1).empty());
  JobSpec off = daily("off", "09:00");
  off.enabled = false;
  CHECK(check_job_day({off}, {}, D(d), at(d, 12, 0), 1).empty());
}

TEST(a_frequent_job_may_miss_a_few) {
  const char *d = "2026-12-22";
  JobSpec j;
  j.name = "f";
  j.command = {"true"};
  j.every_min = 5;
  j.from = "10:00";
  j.to = "11:35";   // 20 slots
  auto run = [&](int skip_from, int skip_to, bool lines_say_skipped) {
    std::vector<std::string> log;
    for(int m = 600; m <= 695; m += 5) {
      bool out = m >= skip_from && m < skip_to;
      if(!out) log.push_back(line(d, cal::hhmm(m), "f", "started (due " + cal::hhmm(m) + ")")), log.push_back(line(d, cal::hhmm(m), "f", "exit 0"));
      else if(lines_say_skipped) log.push_back(line(d, cal::hhmm(m), "f", "skip_running due " + cal::hhmm(m) + ": the last run is still going"));
    }
    return check_job_day({j}, log, D(d), at(d, 12, 0), 1).at(0);
  };
  CHECK_EQ(run(0, 0, false).verdict, std::string("PASS"));
  CHECK_EQ(run(630, 640, false).verdict, std::string("WARN"));   // 2 of 20
  JobDay r = run(630, 655, false);                                // 5 of 20: over a fifth
  CHECK(r.verdict == "FAIL" && r.alert && r.silent == 5);
  CHECK_EQ(run(630, 635, true).verdict, std::string("PASS"));    // 1 skip
  CHECK_EQ(run(630, 655, true).verdict, std::string("WARN"));
  r = run(605, 660, true);                                        // 11 of 20 skipped: the run before hangs
  CHECK(r.verdict == "FAIL" && r.alert && r.skipped == 11);
  // a job that takes longer than its interval skips two slots of three, all day, and does its work: no alert
  JobSpec sl;
  sl.name = "slow";
  sl.command = {"true"};
  sl.every_min = 1;
  sl.from = "10:00";
  sl.to = "11:59";
  std::vector<std::string> log;
  for(int m = 600, k = 0; m < 720; m++, k++)
    log.push_back(line(d, cal::hhmm(m), "slow", k % 3 ? "skip_running due " + cal::hhmm(m) + ": the last run is still going" : "started (due " + cal::hhmm(m) + ")"));
  r = check_job_day({sl}, log, D(d), at(d, 12, 30), 1).at(0);
  // each skip falls inside the own run's timeout (the default hour): busy, not failing (12/24 news polls)
  CHECK(r.verdict == "PASS" && !r.alert && r.overlap == 80 && r.skipped == 0);
}

// 12/24: news_source_massive (every 1 min, timeout 540 s) skipped 02:07-02:10 while its 02:06 poll ran to 02:10:53, each
// hour; finnhub and sec the same. A slot skipped while the job's own run is inside its timeout is no failure; a slot
// skipped while that run is past its timeout (the stop did not end it) is a stuck run: FAIL with job_check:<job>. And
// the check's own exit 1 (other rows failed) does not make its own row fail the next hour.
TEST(a_skip_inside_the_own_timeout_is_no_failure_but_a_stuck_run_is) {
  const char *d = "2026-12-24";
  JobSpec j;
  j.name = "news_source_massive";
  j.command = {"true"};
  j.every_min = 1;
  j.from = "02:00";
  j.to = "02:59";
  j.days = DayRule::Daily;
  j.timeout_sec = 540;
  auto at_s = [&](int m, int sec) { return std::string(d) + "T" + cal::hhmm(m) + ":" + (sec < 10 ? "0" : "") + std::to_string(sec); };
  auto jl = [&](int m, int sec, const std::string &what) { return at_s(m, sec) + " job " + j.name + ": " + what; };
  // every slot polls 5 s, but the 02:06 and the 02:36 polls take almost 5 minutes
  auto day_log = [&](int long_run_min) {
    std::vector<std::string> log;
    for(int m = 120; m < 180; m++) {
      bool busy = (m > 126 && m <= 130) || (m > 156 && m < 156 + long_run_min);
      if(busy) log.push_back(jl(m, 3, "skip_running due " + cal::hhmm(m) + ": the last run is still going"));
      else {
        log.push_back(jl(m, 2, "started (due " + cal::hhmm(m) + ")"));
        int len = m == 126 ? 291 : m == 156 ? long_run_min * 60 - 7 : 5;
        int end = m * 60 + 2 + len;
        log.push_back(jl(end / 60, end % 60, "exit 0"));
      }
    }
    std::stable_sort(log.begin(), log.end());
    return log;
  };
  JobDay r = check_job_day({j}, day_log(5), D(d), at(d, 3, 30), 1).at(0);
  CHECK_EQ(r.verdict, std::string("PASS"));
  CHECK(!r.alert);
  CHECK_EQ(r.overlap, 8);
  CHECK_EQ(r.skipped + r.stuck, 0);
  CHECK(r.text.find("within its timeout (not a failure)") != std::string::npos);
  // the 02:36 run hangs 12 minutes, past its 540 s timeout (+60 s slack): its last skips are a stuck run
  r = check_job_day({j}, day_log(12), D(d), at(d, 3, 30), 1).at(0);
  CHECK_EQ(r.verdict, std::string("FAIL"));
  CHECK(r.alert);
  CHECK(r.stuck >= 1);
  CHECK(r.text.find("past its 540 s timeout") != std::string::npos);
  // the hourly check itself: exit 1 (other rows failed) keeps its own row PASS; exit 2 (cannot read) still fails
  JobSpec c = daily("job_check", "02:07");
  c.at = {};
  c.every_min = 60;
  c.from = "00:07";
  c.to = "23:07";
  c.days = DayRule::Daily;
  std::vector<std::string> cl;
  for(int h = 0; h < 4; h++) {
    cl.push_back(line(d, cal::hhmm(h * 60 + 7), "job_check", "started (due " + cal::hhmm(h * 60 + 7) + ")"));
    cl.push_back(line(d, cal::hhmm(h * 60 + 7), "job_check", "exit 1"));
  }
  r = check_job_day({c}, cl, D(d), at(d, 3, 30), 1).at(0);
  CHECK_EQ(r.verdict, std::string("PASS"));
  CHECK_EQ(r.failed, 0);
  cl.back() = line(d, "03:07", "job_check", "exit 2");
  r = check_job_day({c}, cl, D(d), at(d, 3, 30), 1).at(0);
  CHECK_EQ(r.verdict, std::string("FAIL"));
}

TEST(the_lists_are_checked_in_their_session) {
  std::string root = osa_test::scratch("jc_lists"), sip = root + "/screeners/sip/";
  const char *d = "2026-12-22";
  auto fresh = [&](const char *day, const char *s, int hh, int mm) {
    put(sip + "reports/sip_daytrade_top10_" + s + ".csv", "x", at(day, hh, mm));
    put(sip + "gainers/alpaca_gainers.json", "{}", at(day, hh, mm));
  };
  CHECK(stale_lists(root, at(d, 3, 0)).empty());
  CHECK(stale_lists(root, at(d, 4, 11)).empty());                 // the first 12 minutes
  CHECK_EQ(stale_lists(root, at(d, 4, 12)).size(), size_t(2));   // both missing
  fresh(d, "regular", 11, 0);
  CHECK(stale_lists(root, at(d, 11, 15)).empty());
  auto v = stale_lists(root, at(d, 11, 16));
  CHECK_EQ(v.size(), size_t(2));
  CHECK_EQ(v["sip_regular"], std::string("sip_daytrade_top10_regular.csv is 16 minutes old (limit 15)"));
  // a half day: the post session from 13:00 to 17:00
  const char *h = "2026-12-24";
  fresh(h, "post", 14, 0);
  CHECK(stale_lists(root, at(h, 13, 5)).empty());
  CHECK(stale_lists(root, at(h, 14, 10)).empty());
  CHECK_EQ(stale_lists(root, at(h, 15, 0)).size(), size_t(2));
  CHECK(stale_lists(root, at(h, 17, 1)).empty());
  CHECK(stale_lists(root, at("2026-12-25", 11, 0)).empty());
}

TEST(each_problem_is_told_once_while_it_lasts) {
  std::string prod_root = osa_test::scratch("jc_run");
  const char *d = "2026-12-22";
  put(prod_root + "/etc/jobs.json", R"({"jobs":[{"name":"nightly","command":["true"],"at":["10:00"]}]})", at("2026-12-01", 0, 0));
  put(prod_root + "/logs/osa_manager.log", line(d, "10:00", "other", "started (due 10:00)") + "\n", at(d, 10, 0));
  auto lines = [&](const std::string &key) {
    int n = 0;
    for(const J &r : read_jsonl(prod_root + "/var/alerts.jsonl")) n += r.value("key", "") == key;
    return n;
  };
  JobCheckOptions o;
  o.prod_data = prod_root;
  o.osa_root = prod_root + "/osa";
  std::ostringstream out;
  auto lists = [&](int hh, int mm) {
    put(o.osa_root + "/screeners/sip/reports/sip_daytrade_top10_regular.csv", "x", at(d, hh, mm));
    put(o.osa_root + "/screeners/sip/gainers/alpaca_gainers.json", "{}", at(d, hh, mm));
  };
  lists(11, 0);
  o.now = at(d, 11, 7);
  o.print_only = true;
  CHECK_EQ(run_job_check(o, out), 1);
  CHECK(!fs::exists(prod_root + "/var"));   // --print writes nothing
  o.print_only = false;
  CHECK_EQ(run_job_check(o, out), 1);
  CHECK_EQ(lines("job_check:nightly"), 1);
  o.now = at(d, 12, 7);
  run_job_check(o, out);             // an hour later: the same job is not told again, the stale lists are
  CHECK_EQ(lines("job_check:nightly"), 1);
  CHECK_EQ(lines("list_stale:sip_regular"), 1);
  o.lists_only = true;
  o.now = at(d, 12, 10);
  run_job_check(o, out);
  CHECK_EQ(lines("list_stale:sip_regular"), 1);
  lists(12, 14);
  o.now = at(d, 12, 15);
  CHECK_EQ(run_job_check(o, out), 0);   // fresh again
  o.now = at(d, 12, 40);
  run_job_check(o, out);                // and stale again: told again
  CHECK_EQ(lines("list_stale:sip_regular"), 2);
  o.lists_only = false;
  o.now = at(d, 13, 7);
  run_job_check(o, out);
  CHECK_EQ(lines("job_check:nightly"), 1);   // the lists' runs did not forget it
  J rep;
  CHECK(read_json(prod_root + "/var/job_check/2026-12-22.json", rep));
  CHECK_EQ(rep["jobs"][0]["verdict"].get<std::string>(), std::string("FAIL"));
  o.now = at("2026-12-23", 2, 7);            // before 04:00: the day before
  out.str("");
  run_job_check(o, out);
  CHECK(out.str().find("jobs 2026-12-22:") != std::string::npos);
  put(prod_root + "/etc/jobs.json", "{", at(d, 0, 0));
  CHECK_EQ(run_job_check(o, out), 2);
}

TEST_MAIN()
