// SPDX-License-Identifier: GPL-3.0-or-later
// The manager's job list (the old crontab): calendar-aware times (holiday skip, early close shift), no overlapping
// runs, missed runs not run late, services restarted by policy, the file reloaded without a restart.
#include <unistd.h>

#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <thread>

#include "job_check.h"
#include "scheduler.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

static cal::Date D(const char *s) {
  cal::Date d;
  cal::parse_date(s, d);
  return d;
}
static JobSpec job(const char *name, std::vector<std::string> at, DayRule days = DayRule::Trading) {
  JobSpec j;
  j.name = name;
  j.command = {"true"};
  j.at = std::move(at);
  j.days = days;
  return j;
}
static auto never_running = [](const std::string &) { return false; };
static auto no_exit = [](const std::string &) { return -1; };

TEST(holiday_skip) {
  JobSpec t = job("t", {"09:00"});
  CHECK(fire_minutes(t, D("2026-12-25")).empty());     // Christmas (a Friday): no trading
  CHECK(fire_minutes(t, D("2026-12-26")).empty());     // Saturday
  CHECK_EQ(fire_minutes(t, D("2026-12-28")).size(), size_t(1));
  JobSpec w = job("w", {"09:00"}, DayRule::Weekdays);
  CHECK_EQ(fire_minutes(w, D("2026-12-25")).size(), size_t(1));   // weekdays: a holiday still runs
  JobSpec d = job("d", {"01:10"}, DayRule::Daily);
  CHECK_EQ(fire_minutes(d, D("2026-12-26")).size(), size_t(1));
  JobSpec sat = job("s", {"17:17"});
  sat.days = DayRule::List;
  sat.weekdays = {6};
  CHECK_EQ(fire_minutes(sat, D("2026-12-26")).size(), size_t(1));
  CHECK(fire_minutes(sat, D("2026-12-28")).empty());
}

TEST(early_close_shift) {
  JobSpec j = job("nextday_close", {"close+5", "post_end+10", "close-30"});
  std::vector<int> normal = fire_minutes(j, D("2026-12-23")), early = fire_minutes(j, D("2026-12-24"));
  CHECK(normal == (std::vector<int>{930, 965, 1210}));   // 15:30, 16:05, 20:10
  CHECK(early == (std::vector<int>{750, 785, 1030}));    // 12:30, 13:05, 17:10 on the half day
  CHECK_EQ(resolve_anchor("open+5", D("2026-12-23")), 575);
  CHECK_EQ(resolve_anchor("25:00", D("2026-12-23")), -1);
}

TEST(every_n_minutes_window) {
  JobSpec j = job("q", {});
  j.every_min = 5;
  j.from = "04:00";
  j.to = "close";
  auto n = fire_minutes(j, D("2026-12-23")), e = fire_minutes(j, D("2026-12-24"));
  CHECK_EQ(n.front(), 240);
  CHECK_EQ(n.back(), 960);
  CHECK_EQ(e.back(), 780);   // stops at the early close
}

TEST(due_once_and_overlap_prevented) {
  Scheduler s;
  JobSpec j = job("j", {"10:00", "10:01"});
  s.set_jobs({j});
  Ts t0 = cal::from_et(D("2026-12-23"), 600);
  auto a = s.tick(t0 - 60, never_running, no_exit);
  CHECK(a.empty());
  a = s.tick(t0 + 5, never_running, no_exit);
  CHECK(a.size() == 1 && a[0].action == "start");
  CHECK(s.tick(t0 + 30, never_running, no_exit).empty());   // the same minute again: nothing
  auto busy = [](const std::string &) { return true; };
  a = s.tick(t0 + 65, busy, no_exit);                        // 10:01 due while the 10:00 run is still going
  CHECK(a.size() == 1 && a[0].action == "skip_running");
}

TEST(missed_runs_are_not_run_late) {
  Scheduler s;
  s.set_jobs({job("j", {"10:00"})});
  auto a = s.tick(cal::from_et(D("2026-12-23"), 610), never_running, no_exit);   // the manager came up at 10:10
  CHECK(a.size() == 1 && a[0].action == "missed");
}

TEST(a_new_jobs_first_day_counts_from_when_it_was_added) {   // A432
  const cal::Date d = D("2026-12-23");
  auto at = [&](int m) { return cal::from_et(d, m) + 5; };
  JobSpec a = job("a", {"10:00"}), b = job("b", {});
  b.every_min = 60;
  b.from = "00:07";
  b.to = "23:07";
  Scheduler s;
  s.set_jobs({a});
  CHECK(s.tick(at(540), never_running, no_exit).empty());
  s.set_jobs({a, b});   // added at 09:30: its 10 earlier slots are not missed
  CHECK(s.tick(at(570), never_running, no_exit).empty());
  J kept = s.done_state();
  auto v = s.tick(at(607), never_running, no_exit);   // 10:07; a's 10:00 passed unseen: missed
  CHECK_EQ(v.size(), size_t(2));
  CHECK(v[0].job == "a" && v[0].action == "missed" && v[1].job == "b" && v[1].action == "start");
  // the manager goes down before b's first slot and comes back at 11:30: 10:07 and 11:07 are missed
  Scheduler next;
  next.set_jobs({b});
  next.restore_done(J::parse(kept.dump()));
  v = next.tick(at(690), never_running, no_exit);
  CHECK(v.size() == 2 && v[0].action == "missed" && v[1].action == "missed");
  // a job added while the manager is down is new too; one added within the catch-up minutes of its slot still runs
  Scheduler fresh;
  fresh.set_jobs({a, b, job("c", {"11:29"})});
  fresh.restore_done(J{{"schema", "scheduler_done/1"}, {"jobs", {{"a", kept["jobs"]["a"]}}}});
  v = fresh.tick(at(690), never_running, no_exit);
  CHECK(v.size() == 2 && v[0].job == "a" && v[0].action == "missed" && v[1].job == "c" && v[1].action == "start");
  // switched off at 11:40 and on again at 14:20: 12:07 .. 14:07 are not missed
  JobSpec off = b;
  off.enabled = false;
  fresh.set_jobs({off});
  CHECK(fresh.tick(at(700), never_running, no_exit).empty());
  fresh.set_jobs({b});
  CHECK(fresh.tick(at(860), never_running, no_exit).empty());
  CHECK_EQ(fresh.tick(at(907), never_running, no_exit).size(), size_t(1));
}

TEST(a_restart_does_not_report_handled_slots_as_missed) {   // A204
  JobSpec j = job("j", {});
  j.every_min = 1;
  j.from = "09:00";
  j.to = "16:00";
  cal::Date d = D("2026-12-23");
  Scheduler s;
  s.set_jobs({j});
  for(int m = 540; m <= 600; m++) s.tick(cal::from_et(d, m) + 5, never_running, no_exit);   // 09:00 .. 10:00, each started
  CHECK(s.done_changed());
  J kept = s.done_state();
  CHECK_EQ(kept["jobs"]["j"][1].get<int>(), 600);
  // the old manager (no record): every slot before 10:15 - 2 is reported missed, also the 61 that ran
  Scheduler old;
  old.set_jobs({j});
  int old_missed = 0;
  for(const JobAction &a : old.tick(cal::from_et(d, 615) + 5, never_running, no_exit)) old_missed += a.action == "missed";
  CHECK_EQ(old_missed, 73);
  // with the record: only 10:01 .. 10:12, the minutes the manager was down, are missed; 10:13 .. 10:15 start
  Scheduler next;
  next.set_jobs({j});
  next.restore_done(J::parse(kept.dump()));
  int missed = 0, started = 0;
  std::string first;
  for(const JobAction &a : next.tick(cal::from_et(d, 615) + 5, never_running, no_exit)) {
    if(a.action == "missed" && first.empty()) first = a.detail;
    missed += a.action == "missed";
    started += a.action == "start";
  }
  CHECK_EQ(missed, 12);
  CHECK_EQ(started, 3);
  CHECK(first.find("10:01") != std::string::npos);
  // a bad record restores nothing
  Scheduler bad;
  bad.restore_done(J{{"schema", "other"}});
  bad.restore_done(J::parse("{\"schema\": \"scheduler_done/1\", \"jobs\": {\"j\": \"x\"}}"));
  CHECK_EQ(bad.done_state()["jobs"].size(), 0u);
}

TEST(before_trading_runs_the_evening_before_a_trading_day) {   // A205
  JobSpec j = job("evening", {"22:00"}, DayRule::BeforeTrading);
  CHECK(fire_minutes(j, D("2026-12-18")).empty());        // Friday: Saturday does not trade
  CHECK(fire_minutes(j, D("2026-12-20")).size() == 1);    // Sunday: Monday 12/21 trades
  CHECK(fire_minutes(j, D("2026-12-23")).size() == 1);    // Wednesday: Thursday 12/24 (early close) trades
  CHECK(fire_minutes(j, D("2026-12-24")).empty());        // Thursday: Christmas does not trade
  CHECK(fire_minutes(j, D("2026-12-27")).size() == 1);    // Sunday: Monday 12/28 trades
  std::vector<JobSpec> out;
  std::vector<std::string> errs;
  CHECK(load_jobs(J::parse(R"({"jobs": [{"name": "e", "command": ["true"], "days": "before_trading", "at": ["22:00"]}]})"), out, errs));
  CHECK(errs.empty() && out.size() == 1 && out[0].days == DayRule::BeforeTrading);
}

TEST(service_restart_policy) {
  JobSpec always;
  always.name = "a";
  always.command = {"true"};
  always.kind = JobKind::Service;
  always.restart = Restart::Always;
  JobSpec onf = always, never = always;
  onf.name = "f";
  onf.restart = Restart::OnFailure;
  never.name = "n";
  never.restart = Restart::Never;
  Scheduler s;
  s.set_jobs({always, onf, never});
  Ts t = cal::from_et(D("2026-12-23"), 600);
  CHECK_EQ(s.tick(t, never_running, no_exit).size(), size_t(3));   // all start the first time
  auto ok_exit = [](const std::string &) { return 0; };
  auto a = s.tick(t + 60, never_running, ok_exit);                   // all ended with 0
  CHECK(a.size() == 1 && a[0].job == "a");
  auto bad_exit = [](const std::string &) { return 1; };
  a = s.tick(t + 120, never_running, bad_exit);
  CHECK(a.size() == 2);   // a and f
}

// A415: a service that dies at once was started again every cycle, all day
TEST(a_service_that_keeps_ending_backs_off) {
  JobSpec sv;
  sv.name = "s";
  sv.command = {"true"};
  sv.kind = JobKind::Service;
  sv.restart = Restart::Always;
  Scheduler s;
  s.set_jobs({sv});
  Ts t = cal::from_et(D("2026-12-23"), 600);
  auto bad = [](const std::string &) { return 1; };
  std::vector<Ts> starts;
  for(Ts k = 0; k < 2000; k++)   // it has always ended by the next second
    if(!s.tick(t + k, never_running, bad).empty()) starts.push_back(k);
  // 3 restarts at once, then waits of 5, 10, 20, 40, 80, 160, 300, 300 ... s after the look that found it ended
  std::vector<Ts> want{0, 1, 2, 3, 9, 20, 41, 82, 163, 324, 625, 926, 1227, 1528, 1829};
  CHECK_EQ(starts.size(), want.size());
  CHECK(starts == want);
  // a run of 10 minutes clears it: the next end restarts at once
  bool up = true;
  auto running = [&](const std::string &) { return up; };
  for(Ts k = 2000; k < 2700; k++) CHECK(s.tick(t + k, running, bad).empty());
  up = false;
  CHECK_EQ(s.tick(t + 2700, running, bad).size(), size_t(1));
}

static void wait_end(ProcessRunner &r, const std::string &name, Ts now) {
  for(int i = 0; i < 250 && r.running(name); i++) {
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    r.poll(now);
  }
}

// A416: a restart of the manager killed the night's archive job and nothing ran it again
TEST(a_surviving_run_goes_on_and_is_taken_over) {
  std::string dir = osa_test::scratch("sched_survive");
  JobSpec j = job("arch", {"10:00"});
  j.command = {"sh", "-c", "sleep 0.5; printf '%s' \"$1\"; exit 4", "x", "a b; $HOME `id`"};   // words, never shell text
  j.survive_restart = true;
  JobSpec plain = job("plain", {"10:00"});
  plain.command = {"sh", "-c", "sleep 0.5; echo late"};
  {
    ProcessRunner r(dir);
    CHECK(r.start(j, 1000));
    CHECK(r.start(plain, 1000));
  }   // the manager stops
  CHECK(fs::exists(dir + "/arch.run"));
  ProcessRunner r(dir);   // the next one
  CHECK(r.running("arch"));
  CHECK(!r.running("plain"));
  std::string why, log;
  CHECK(!r.start(j, 1001, &why));   // not twice
  CHECK_EQ(why, std::string("still running"));
  wait_end(r, "arch", 1002);
  CHECK(!r.running("arch"));
  CHECK_EQ(r.last_exit("arch"), 4);   // its own exit status
  read_text(dir + "/arch.log", log);
  CHECK_EQ(log, std::string("a b; $HOME `id`"));
  log.clear();
  read_text(dir + "/plain.log", log);
  CHECK_EQ(log, std::string(""));   // the plain job was stopped with the manager
  CHECK(!fs::exists(dir + "/arch.run") && !fs::exists(dir + "/arch.exit"));
  ProcessRunner again(dir);
  CHECK(!again.running("arch"));
}

TEST(a_surviving_run_that_ended_or_was_killed_meanwhile) {
  std::string dir = osa_test::scratch("sched_survive2");
  JobSpec j = job("arch", {"10:00"});
  j.survive_restart = true;
  j.command = {"sh", "-c", "exit 5"};
  { ProcessRunner r(dir); CHECK(r.start(j, 1000)); }
  for(int i = 0; i < 250 && !fs::exists(dir + "/arch.exit"); i++) std::this_thread::sleep_for(std::chrono::milliseconds(20));
  {
    ProcessRunner r(dir);   // it ended while no manager ran: its status is still known
    wait_end(r, "arch", 1001);
    CHECK_EQ(r.last_exit("arch"), 5);
  }
  // the machine went down: no exit file, and the pid is another process now (this test, with another start time)
  std::ofstream(dir + "/arch.run") << ::getpid() << " 1000 60 1\n";
  {
    ProcessRunner r(dir);
    r.poll(5000);   // past its timeout too: the other process must not be stopped
    CHECK(!r.running("arch"));
    CHECK_EQ(r.last_exit("arch"), 128 + 9);
  }
  // the timeout still holds after the take over
  j.command = {"sleep", "30"};
  j.timeout_sec = 60;
  { ProcessRunner r(dir); CHECK(r.start(j, 1000)); }
  ProcessRunner r(dir);
  r.poll(1030);
  CHECK(r.running("arch"));
  auto notes = r.poll(1061);
  CHECK(!notes.empty() && notes[0].find("timeout") != std::string::npos);
  wait_end(r, "arch", 1062);
  CHECK(!r.running("arch"));
  CHECK(r.last_exit("arch") != 0);
}

TEST(runner_overlap_and_timeout_with_real_processes) {
  std::string dir = osa_test::scratch("sched_run");
  ProcessRunner r(dir);
  JobSpec slow = job("slow", {"10:00"});
  slow.command = {"sleep", "30"};
  slow.timeout_sec = 1;
  Ts now = 1000;
  CHECK(r.start(slow, now));
  std::string why;
  CHECK(!r.start(slow, now, &why));   // never twice at once
  CHECK_EQ(why, std::string("still running"));
  CHECK(r.running("slow"));
  auto notes = r.poll(now + 2);         // past its timeout: TERM
  CHECK(!notes.empty() && notes[0].find("timeout") != std::string::npos);
  for(int i = 0; i < 100 && r.running("slow"); i++) {
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    r.poll(now + 3);
  }
  CHECK(!r.running("slow"));
  CHECK_EQ(r.last_exit("slow"), 128 + 15);
  JobSpec quick = job("quick", {"10:00"});
  quick.command = {"sh", "-c", "echo hi; exit 3"};
  CHECK(r.start(quick, now));
  for(int i = 0; i < 100 && r.running("quick"); i++) {
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    r.poll(now);
  }
  CHECK_EQ(r.last_exit("quick"), 3);
  std::string log;
  read_text(dir + "/quick.log", log);
  CHECK_EQ(log, std::string("hi\n"));
}

// A215: a job sees the roots the manager uses: export_job_roots sets OSA_PROD_DATA / OSA_OOA_DATA only when the
// environment lacks them (a given value is kept), and the job (fork + exec) inherits them
TEST(job_inherits_the_manager_roots) {
  std::string dir = osa_test::scratch("sched_env");
  const char *pv = std::getenv("OSA_PROD_DATA"), *po = std::getenv("OSA_OOA_DATA");
  std::string keep_v = pv ? pv : "", keep_o = po ? po : "";
  ::setenv("OSA_PROD_DATA", "/given/prod_root", 1);
  ::unsetenv("OSA_OOA_DATA");
  export_job_roots("/mgr/prod_root", "/mgr/ooa_data");
  ProcessRunner r(dir);
  JobSpec env = job("env", {"10:00"});
  env.command = {"sh", "-c", "printf '%s|%s' \"$OSA_PROD_DATA\" \"$OSA_OOA_DATA\""};
  CHECK(r.start(env, 1000));
  for(int i = 0; i < 100 && r.running("env"); i++) {
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    r.poll(1000);
  }
  std::string log;
  read_text(dir + "/env.log", log);
  CHECK_EQ(log, std::string("/given/prod_root|/mgr/ooa_data"));
  ::unsetenv("OSA_OOA_DATA");
  export_job_roots("/mgr/prod_root", "");   // no OOA root: nothing set
  CHECK(std::getenv("OSA_OOA_DATA") == nullptr);
  if(pv) ::setenv("OSA_PROD_DATA", keep_v.c_str(), 1);
  else ::unsetenv("OSA_PROD_DATA");
  if(po) ::setenv("OSA_OOA_DATA", keep_o.c_str(), 1);
}

TEST(job_file_reload_keeps_last_good) {
  std::string dir = osa_test::scratch("sched_file");
  std::string p = dir + "/jobs.json";
  std::ofstream(p) << R"({"jobs":[{"name":"a","command":["true"],"at":["10:00"]}]})";
  JobFile f(p);
  std::vector<JobSpec> jobs;
  CHECK(f.reload(jobs));
  CHECK_EQ(jobs.size(), size_t(1));
  CHECK(!f.reload(jobs));   // unchanged
  std::ofstream(p) << R"({"jobs":[{"name":"a","command":["true"],"at":["close+5"]},{"name":"b","command":["true"],"every_min":5}]})";
  CHECK(f.reload(jobs));
  CHECK_EQ(jobs.size(), size_t(2));
  std::ofstream(p) << R"({"jobs":[{"name":"a","command":["true"],"at":["close+5"],"oops":1}]})";
  std::string why;
  CHECK(!f.reload(jobs, &why));
  CHECK(why.find("oops: unknown key") != std::string::npos);
  CHECK_EQ(jobs.size(), size_t(2));   // the last good list
}

TEST(load_jobs_checks) {
  std::vector<JobSpec> v;
  std::vector<std::string> e;
  J bad = J::parse(R"({"jobs":[{"name":"A b","command":[],"at":["noon"]},{"name":"x","command":["t"],"kind":"service","at":["10:00"]},
                    {"name":"y","command":["t"]},{"name":"y","command":["t"],"at":["10:00"],"days":["funday"]}]})");
  CHECK(!load_jobs(bad, v, e));
  std::string all;
  for(auto &x : e) all += x + "\n";
  CHECK(all.find("name must be") != std::string::npos);
  CHECK(all.find("command must be") != std::string::npos);
  CHECK(all.find("at: not a time") != std::string::npos);
  CHECK(all.find("a service has no at") != std::string::npos);
  CHECK(all.find("needs at or every_min") != std::string::npos);
  CHECK(all.find("used twice") != std::string::npos);
  CHECK(all.find("not a day name") != std::string::npos);
}

// A415: how many failures in a row raise the alert, by how often the job runs; A416: survive_restart
TEST(fail_alert_default_follows_the_runs_a_day) {
  auto load = [](const char *extra) {
    std::vector<JobSpec> v;
    std::vector<std::string> e;
    load_jobs(J::parse(std::string(R"({"jobs":[{"name":"a","command":["true"],)") + extra + "}]}"), v, e);
    for(auto &x : e) std::cout << x << "\n";
    return v.empty() ? JobSpec{} : v[0];
  };
  CHECK_EQ(load(R"("at":["10:00"])").fail_alert_after, 1);
  CHECK_EQ(load(R"("at":["10:00"],"days":["sat"])").fail_alert_after, 1);
  CHECK_EQ(load(R"("every_min":60,"from":"10:00","to":"14:00")").fail_alert_after, 2);   // 5 runs
  CHECK_EQ(load(R"("every_min":5,"from":"10:00","to":"14:00")").fail_alert_after, 3);
  CHECK_EQ(load(R"("at":["10:00"],"fail_alert_after":3)").fail_alert_after, 3);          // a given value stands
  CHECK_EQ(load(R"("kind":"service")").fail_alert_after, 3);
  CHECK_EQ(load(R"("at":["10:00"])").clear_after, 1);                                    // the first good run clears
  CHECK_EQ(load(R"("every_min":1,"clear_after":10)").clear_after, 10);
  CHECK(load(R"("at":["10:00"],"survive_restart":true)").survive_restart);
  CHECK(!load(R"("at":["10:00"])").survive_restart);
  std::vector<JobSpec> v;
  std::vector<std::string> e;
  CHECK(!load_jobs(J::parse(R"({"jobs":[{"name":"a","command":["t"],"kind":"service","survive_restart":true}]})"), v, e));
  v.clear();
  CHECK(!load_jobs(J::parse(R"({"jobs":[{"name":"a","command":["t"],"at":["10:00"],"survive_restart":"yes"}]})"), v, e));
}

TEST(repo_job_list_loads) {
  J j;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/jobs.json", j));
  std::vector<JobSpec> v;
  std::vector<std::string> e;
  bool ok = load_jobs(j, v, e);
  for(auto &x : e) std::cout << x << "\n";
  CHECK(ok);
  CHECK(v.size() >= 20);
  // A250 (owner 12/22: strong news wakes every active core): the SIP list run and the TAM / FAM follow jobs
  std::map<std::string, int> want = {{"sip_gather", 2}, {"hold_tam_follow", 15}, {"hold_fam_follow", 15}};
  int found = 0;
  for(const JobSpec &x : v) {
    auto it = want.find(x.name);
    if(it == want.end()) continue;
    found++;
    CHECK(x.wake_on.count("news_strong"));
    CHECK_EQ(x.wake_gap_min, it->second);
  }
  CHECK_EQ(found, 3);
}

// ---------------- A250: the news bus wakes a job ----------------

static Ts et_at(const char *day, int hh, int mm, int ss = 0) { return cal::from_et(D(day), hh * 60 + mm) + ss; }
static WakeEvent bus(Ts t, const std::string &kind, const std::string &rating, const std::string &sym = "ACME") {
  return wake_event_of(J{{"id", "x"}, {"ts", static_cast<double>(t)}, {"kind", kind}, {"symbols", J::array({sym})}, {"rating", rating},
                         {"title", sym + " news"}, {"source", "[\"finviz\"]"}});
}
static JobSpec waker(const char *name, int every, int gap) {
  JobSpec j = job(name, {});
  j.every_min = every;
  j.from = "04:00";
  j.to = "20:00";
  j.wake_on = {"news_strong"};
  j.wake_gap_min = gap;
  return j;
}
static int count(const std::vector<JobAction> &v, const std::string &action) {
  int n = 0;
  for(auto &a : v) n += a.action == action;
  return n;
}

TEST(a250_bus_line_words) {
  WakeEvent e = bus(100, "news", "up_lot");
  CHECK(e.matches == (std::set<std::string>{"any", "news", "news_strong"}));
  CHECK_EQ(e.time, (Ts)100);
  CHECK(e.detail.find("news up_lot ACME") == 0);
  CHECK(bus(100, "news", "up_little").matches == (std::set<std::string>{"any", "news"}));
  CHECK(bus(100, "spike", "runner").matches == (std::set<std::string>{"any", "spike"}));
  // A475: a macro release, and an event of any kind the owner sent
  CHECK(bus(100, "macro", "").matches == (std::set<std::string>{"any", "macro"}));
  CHECK(wake_event_of(J{{"ts", 100.0}, {"kind", "manual"}, {"source", "owner"}, {"title", "x"}}).matches == (std::set<std::string>{"any", "owner"}));
  CHECK(wake_event_of(J{{"kind", "news"}}).matches.empty());   // no time: nothing
  CHECK(wake_event_of(J("not a line")).matches.empty());
  // the file: wake_on words checked, a service refused
  std::vector<JobSpec> out;
  std::vector<std::string> errs;
  CHECK(load_jobs(J::parse(R"({"jobs": [{"name": "a", "command": ["true"], "every_min": 5, "from": "04:00", "to": "20:00",
                                         "wake_on": ["news_strong", "halt"], "wake_gap_min": 2}]})"), out, errs));
  CHECK(out[0].wake_on == (std::set<std::string>{"news_strong", "halt"}) && out[0].wake_gap_min == 2 && out[0].wake_from == "04:00");
  errs.clear();
  CHECK(!load_jobs(J::parse(R"({"jobs": [{"name": "a", "command": ["true"], "at": ["09:00"], "wake_on": ["earthquake"]}]})"), out, errs));
  errs.clear();
  CHECK(!load_jobs(J::parse(R"({"jobs": [{"name": "a", "command": ["true"], "kind": "service", "wake_on": ["news"]}]})"), out, errs));
  errs.clear();
  CHECK(!load_jobs(J::parse(R"({"jobs": [{"name": "a", "command": ["true"], "at": ["09:00"], "wake_to": "late"}]})"), out, errs));
}

// A strong item wakes the job at once; a wake run takes no slot (done_state the same); the gap holds the next wake,
// which still runs when the gap ends while it is under 10 minutes old; an older one is dropped; a weak item wakes nothing
TEST(a250_a_wake_runs_at_once_and_takes_no_slot) {
  const char *d = "2026-12-22";
  Scheduler s;
  s.set_jobs({waker("hold_ai", 60, 15)});
  s.tick(et_at(d, 10, 2), never_running, no_exit);   // the first look: the slots to 10:00 handled (told as missed or run)
  CHECK(s.tick(et_at(d, 10, 2, 30), never_running, no_exit).empty());   // nothing more is due
  J before = s.done_state();
  s.wake(bus(et_at(d, 10, 3), "news", "up_little"));   // weak: nothing
  CHECK(s.tick(et_at(d, 10, 3, 30), never_running, no_exit).empty());
  s.wake(bus(et_at(d, 10, 4), "news", "dumped"));
  auto a = s.tick(et_at(d, 10, 4, 5), never_running, no_exit);
  CHECK_EQ(count(a, "wake"), 1);
  CHECK(a[0].detail.rfind("asked: news dumped ACME", 0) == 0);
  CHECK(s.done_state() == before);   // A204 / A432: no slot taken or moved
  s.wake(bus(et_at(d, 10, 10), "news", "explode"));
  CHECK(s.tick(et_at(d, 10, 10, 5), never_running, no_exit).empty());   // inside the 15-minute gap: waits
  CHECK_EQ(count(s.tick(et_at(d, 10, 19, 5), never_running, no_exit), "wake"), 1);   // the gap ended, 9 minutes old: runs
  s.wake(bus(et_at(d, 10, 25), "news", "explode"));
  CHECK(s.tick(et_at(d, 10, 30), never_running, no_exit).empty());
  CHECK(s.tick(et_at(d, 10, 35, 1), never_running, no_exit).empty());   // the gap ended at 10:34; 10 minutes old: dropped
  CHECK(s.tick(et_at(d, 10, 40), never_running, no_exit).empty());
  // the 11:00 slot runs as before
  auto b = s.tick(et_at(d, 11, 0, 10), never_running, no_exit);
  CHECK_EQ(count(b, "start"), 1);
  CHECK_EQ(b[0].detail, std::string("due 11:00"));
}

// A wake waits while the job runs and runs when it ends; before 04:00, after 20:00 or on a holiday it runs nothing
// then (A273: it is queued for the next session, see below)
TEST(a250_a_wake_waits_for_a_running_job_and_keeps_the_window) {
  const char *d = "2026-12-22";
  Scheduler s;
  s.set_jobs({waker("sip", 5, 2)});
  s.tick(et_at(d, 9, 0, 10), never_running, no_exit);
  bool busy = true;
  auto run = [&](const std::string &) { return busy; };
  s.wake(bus(et_at(d, 9, 1), "news", "up_lot"));
  CHECK(s.tick(et_at(d, 9, 1, 5), run, no_exit).empty());   // running: kept
  busy = false;
  CHECK_EQ(count(s.tick(et_at(d, 9, 3), run, no_exit), "wake"), 1);
  Scheduler night;
  night.set_jobs({waker("sip", 5, 2)});
  night.tick(et_at(d, 3, 0), never_running, no_exit);
  night.wake(bus(et_at(d, 3, 1), "news", "up_lot"));
  CHECK(night.tick(et_at(d, 3, 1, 5), never_running, no_exit).empty());
  CHECK(night.tick(et_at(d, 4, 0, 5), never_running, no_exit).size() <= 1);   // the 04:00 slot only
  night.wake(bus(et_at(d, 20, 30), "news", "up_lot"));
  CHECK_EQ(count(night.tick(et_at(d, 20, 30, 5), never_running, no_exit), "wake"), 0);
  Scheduler xmas;
  xmas.set_jobs({waker("sip", 5, 2)});
  xmas.tick(et_at("2026-12-25", 9, 0), never_running, no_exit);
  xmas.wake(bus(et_at("2026-12-25", 9, 1), "news", "up_lot"));
  CHECK(xmas.tick(et_at("2026-12-25", 9, 1, 5), never_running, no_exit).empty());
}

// A273: news of the closed market reaches the cores at the next session's start. 12/24 is an early close (post
// session to 17:00) and 12/25 a holiday, 12/26-27 a weekend: news at 12/24 18:00 and 12/25 10:00 waits for
// 12/28 04:00, one wake for both; news under the age limit only; a manager started in the closed period reads the
// queued events again from the bus (sip_manager read_bus)
TEST(a273_closed_market_news_wakes_at_the_next_session) {
  CHECK_EQ(cal::news_fresh_from(et_at("2026-12-24", 18, 0)), et_at("2026-12-28", 4, 0));
  CHECK_EQ(cal::news_fresh_from(et_at("2026-12-25", 10, 0)), et_at("2026-12-28", 4, 0));
  CHECK_EQ(cal::news_fresh_from(et_at("2026-12-24", 16, 59)), et_at("2026-12-24", 16, 59));   // the post session
  CHECK_EQ(cal::news_fresh_from(et_at("2026-12-22", 3, 10)), et_at("2026-12-22", 4, 0));     // overnight
  CHECK_EQ(cal::news_fresh_from(et_at("2026-12-22", 20, 0)), et_at("2026-12-23", 4, 0));
  CHECK_EQ(cal::news_fresh_from(et_at("2026-12-22", 12, 0)), et_at("2026-12-22", 12, 0));
  Scheduler s;
  s.set_jobs({waker("sip", 60, 2)});
  s.tick(et_at("2026-12-24", 17, 30), never_running, no_exit);
  s.wake(bus(et_at("2026-12-24", 18, 0), "news", "up_lot", "AAA"));
  s.wake(bus(et_at("2026-12-25", 10, 0), "news", "dumped", "BBB"));
  s.wake(bus(et_at("2026-12-25", 11, 0), "news", "up_little", "CCC"));   // weak: never
  for(const char *d : {"2026-12-25", "2026-12-26", "2026-12-27"})
    CHECK_EQ(count(s.tick(et_at(d, 12, 0), never_running, no_exit), "wake"), 0);
  CHECK_EQ(count(s.tick(et_at("2026-12-28", 3, 59, 30), never_running, no_exit), "wake"), 0);
  auto a = s.tick(et_at("2026-12-28", 4, 0, 20), never_running, no_exit);
  int wakes = 0, starts = 0;
  for(const JobAction &x : a) {
    if(x.action == "wake") wakes++;
    if(x.action == "start") starts++;
  }
  CHECK_EQ(wakes + starts, 1);   // the 04:00 slot's run or one wake: never two runs for the queue
  if(wakes) CHECK(a[0].detail.find("BBB") != std::string::npos);   // the newest of the queued
  CHECK_EQ(count(s.tick(et_at("2026-12-28", 4, 30), never_running, no_exit), "wake"), 0);   // used once
  // a job with a later wake_from gets it then; an age limit of 24 hours drops the 12/24 item (58 hours old)
  JobSpec late = waker("hold", 600, 15);
  late.every_min = 0;
  late.wake_from = "07:00";
  JobSpec strict = waker("tam", 600, 15);
  strict.every_min = 0;
  strict.wake_closed_max_h = 24;
  Scheduler t;
  t.set_jobs({late, strict});
  t.tick(et_at("2026-12-24", 17, 30), never_running, no_exit);
  t.wake(bus(et_at("2026-12-24", 18, 0), "news", "up_lot", "AAA"));
  auto b = t.tick(et_at("2026-12-28", 4, 0, 20), never_running, no_exit);
  CHECK_EQ(count(b, "wake"), 0);
  auto c = t.tick(et_at("2026-12-28", 7, 0, 20), never_running, no_exit);
  CHECK_EQ(count(c, "wake"), 1);
  CHECK(!c.empty() && c[0].job == "hold");
  // the key loads (0..336)
  std::vector<JobSpec> got;
  std::vector<std::string> errs;
  CHECK(load_jobs(J{{"jobs", J::array({J{{"name", "x"}, {"command", J::array({"true"})}, {"days", "daily"}, {"every_min", 5},
                                         {"wake_on", J::array({"news_strong"})}, {"wake_closed_max_h", 48}}})}}, got, errs));
  CHECK(got.size() == 1 && got[0].wake_closed_max_h == 48);
  got.clear();
  errs.clear();
  CHECK(!load_jobs(J{{"jobs", J::array({J{{"name", "x"}, {"command", J::array({"true"})}, {"days", "daily"}, {"every_min", 5},
                                          {"wake_closed_max_h", 400}}})}}, got, errs));
}

// A slot that comes due during a wake run is "covered" (the job did run), never skip_running: job_check counts the
// slots as run and the job passes, with a wake every 5 minutes all day
TEST(a250_wake_runs_never_make_a_job_look_stuck_or_skipped) {
  const char *d = "2026-12-22";
  Scheduler s;
  JobSpec j = waker("sip", 5, 1);
  s.set_jobs({j});
  std::vector<std::string> log;
  bool busy = false;
  auto run = [&](const std::string &) { return busy; };
  auto hhmm = [](Ts t) { return cal::et_iso(t).substr(11, 5); };
  for(int m = 4 * 60; m <= 20 * 60; m++) {   // to 20:00, the last slot (from/to are both slots)
    Ts t = cal::from_et(D(d), m) + 1;
    if(m % 5 == 4) s.wake(bus(t - 1, "news", "up_lot"));   // a wake a minute before each slot
    // a run lasts 2 minutes: a wake at :x4 is still running at the slot :x5
    for(const JobAction &a : s.tick(t, run, no_exit)) {
      std::string what = a.action == "start" ? "started (" + a.detail + ")" : a.action == "wake" ? "started (" + a.detail + ")" : a.action + " " + a.detail;
      log.push_back(std::string(d) + "T" + hhmm(t) + ":02 job sip: " + what);
      if(a.action == "start" || a.action == "wake") busy = true;
    }
    if(m % 5 == 1) busy = false;
  }
  int covered = 0, skipped = 0, woke = 0;
  for(auto &l : log) {
    covered += l.find(": covered") != std::string::npos;
    skipped += l.find("skip_running") != std::string::npos;
    woke += l.find("started (asked") != std::string::npos;
  }
  CHECK(woke > 100);
  CHECK(covered > 100);
  CHECK_EQ(skipped, 0);
  auto v = check_job_day({j}, log, D(d), cal::from_et(D(d), 20 * 60 + 30), 1);
  CHECK_EQ(v.size(), (size_t)1);
  CHECK_EQ(v[0].verdict, std::string("PASS"));
  CHECK_EQ(v[0].skipped, 0);
  CHECK_EQ(v[0].ran, v[0].due);
  // a wake text that says "due 10:30" is no slot
  std::vector<std::string> l2{std::string(d) + "T09:00:02 job sip: started (asked: news up_lot ACME: ACME due 10:30 report)"};
  JobSpec one = job("sip", {"10:30"});
  auto prod_root = check_job_day({one}, l2, D(d), cal::from_et(D(d), 12 * 60), 1);
  CHECK(prod_root.size() == 1 && prod_root[0].ran == 0);
}

// the old OSA parity (hold_manager.cpp event_wake, trader_manager.cpp bus_event): an event wakes when under 10 minutes
// old, weekdays 04:00-20:00, at most once every event_wake_gap_min (15) for the hold cores and every bus_gap_sec (120)
// for the SIP trader; a wake inside the gap is kept and runs when the gap ends
TEST(a250_old_features_of_the_wake_rules) {
  const char *d = "2026-12-22";
  for(int gap : {15, 2}) {
    Scheduler s;
    s.set_jobs({waker("j", 60, gap)});
    s.tick(et_at(d, 12, 0, 5), never_running, no_exit);
    int runs = 0;
    for(int sec = 0; sec < 3600; sec += 5) {   // an event every minute for an hour
      Ts t = et_at(d, 12, 1) + sec;
      if(sec % 60 == 0) s.wake(bus(t, "news", "down_lot"));
      runs += count(s.tick(t + 1, never_running, no_exit), "wake");
    }
    CHECK_EQ(runs, 60 / gap);   // one at once, then one at each gap's end
  }
}

// A job's time moved earlier, past now (10:00 -> 09:00 at 09:30): no false "missed"; a later time still runs
TEST(a_moved_time_is_counted_from_the_change) {
  const cal::Date d = D("2026-12-23");
  auto at = [&](int m) { return cal::from_et(d, m) + 5; };
  Scheduler s;
  s.set_jobs({job("a", {"10:00"}), job("b", {"12:00"})});
  CHECK(s.tick(at(540), never_running, no_exit).empty());
  s.set_jobs({job("a", {"09:00"}), job("b", {"12:00"})});   // moved at 09:30 to 09:00 (passed)
  CHECK(s.tick(at(570), never_running, no_exit).empty());
  CHECK(s.tick(at(600), never_running, no_exit).empty());   // 10:00 is no slot any more
  s.set_jobs({job("a", {"09:00"}), job("b", {"13:00"})});   // moved later: runs at the new time
  CHECK(s.tick(at(720), never_running, no_exit).empty());
  auto v = s.tick(at(780), never_running, no_exit);
  CHECK(v.size() == 1 && v[0].job == "b" && v[0].action == "start");
  // the same times set again change nothing: a slot passed while the manager is down is still told
  s.set_jobs({job("a", {"09:00", "14:00"}), job("b", {"13:00"})});
  CHECK(s.tick(at(781), never_running, no_exit).empty());
  s.set_jobs({job("a", {"09:00", "14:00"}), job("b", {"13:00"})});
  v = s.tick(at(14 * 60 + 30), never_running, no_exit);
  CHECK(v.size() == 1 && v[0].job == "a" && v[0].action == "missed");
}

// The spring-forward day (2027-03-14: 02:00-02:59 does not exist): the slots of that hour are never "missed"; the
// job runs once at 03:00, as cron does
TEST(the_spring_forward_hour_runs_once_at_three) {
  const cal::Date d = D("2027-03-14");
  JobSpec j = job("x", {}, DayRule::Daily);
  j.every_min = 20;
  j.from = "01:10";   // 01:10, 01:30, 01:50, (02:10, 02:30, 02:50), 03:10, 03:30, 03:50
  j.to = "04:00";
  Scheduler s;
  s.set_jobs({j});
  Ts t0 = cal::from_et(d, 60) + 5;   // 01:00 EST
  std::vector<JobAction> all;
  for(Ts t = t0; t < t0 + 3 * 3600; t += 60)   // real time: 01:00 EST .. 04:59 EDT (02:xx never seen)
    for(const JobAction &a : s.tick(t, never_running, no_exit)) all.push_back(a);
  int missed = 0, starts = 0, spring = 0;
  for(auto &a : all) {
    missed += a.action == "missed";
    starts += a.action == "start";
    spring += a.detail.find("spring-forward") != std::string::npos;
  }
  CHECK_EQ(missed, 0);
  CHECK_EQ(spring, 1);
  CHECK_EQ(starts, 3 + 1 + 3);   // 01:10-01:50, the hour once at 03:00, 03:10-03:50
  // a job with its own 03:00 slot runs once then, not twice
  JobSpec k = job("y", {"02:30", "03:00"}, DayRule::Daily);
  Scheduler s2;
  s2.set_jobs({k});
  int y = 0;
  for(Ts t = t0; t < t0 + 3 * 3600; t += 60)
    for(const JobAction &a : s2.tick(t, never_running, no_exit)) {
      CHECK(a.action == "start");
      y++;
    }
  CHECK_EQ(y, 1);
}

TEST_MAIN()
