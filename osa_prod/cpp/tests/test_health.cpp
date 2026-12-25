// SPDX-License-Identifier: GPL-3.0-or-later
// The manager's health checks (docs/health.md), each one for an old OSA failure that went unnoticed for days:
// job failure streaks, service heartbeats, a core with every entry refused, fail-safe inputs, the one alert path
// with its daily cap. Everything runs on a simulated clock (12/11/2026, a Friday trading day); the manager tests
// fork short-lived children ("false", "sleep") that the runner stops at the end.
#include <sys/stat.h>
#include <utime.h>

#include <fstream>

#include "scenario.h"
#include "sip_manager.h"
#include "watchdog.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

static Ts T(int hh, int mm, int ss = 0) { return scen::at(hh, mm) + ss; }
static int lines_with(const std::string &path, const std::string &key) {
  int n = 0;
  for(const J &r : read_jsonl(path))
    if(r.value("key", "") == key) n++;
  return n;
}

// ---------------- (5) the one alert path ----------------

TEST(alerts_daily_cap_per_key) {
  std::string d = osa_test::scratch("hl_alerts");
  std::string path = d + "/var/alerts.jsonl";
  {
    AlertLog a(path, 3);
    // "a" five times at 10:00: the cap is 3 a day, so 3 lines are written and 2 counted as suppressed
    for(int i = 0; i < 5; i++) a.raise("a", "warn", "x", T(10, 0, i));
    a.raise("b", "warn", "y", T(10, 1));
    CHECK_EQ(a.written_today("a"), 3);
    CHECK_EQ(a.suppressed_today("a"), 2);
    CHECK_EQ(a.written_today("b"), 1);
    CHECK_EQ(read_jsonl(path).size(), size_t(4));   // 3 x a + 1 x b
  }
  {
    // a restart the same day reads the counts back from the file: "a" stays capped, "b" has 2 left
    AlertLog a(path, 3);
    CHECK(!a.raise("a", "warn", "x", T(11, 0)));
    CHECK(a.raise("b", "warn", "y", T(11, 0)));
    CHECK(a.raise("b", "warn", "y", T(11, 1)));
    CHECK(!a.raise("b", "warn", "y", T(11, 2)));
    CHECK_EQ(read_jsonl(path).size(), size_t(6));   // 4 + 2 x b
    // the next US Eastern day (12/12 00:00:30 ET) starts a new count
    cal::Date sat;
    cal::parse_date("2026-12-12", sat);
    CHECK(a.raise("a", "warn", "x", cal::from_et(sat, 0) + 30));
    CHECK_EQ(lines_with(path, "a"), 4);
  }
  // A414: past the cap a key is written again once its last line is 4 hours old, also after a restart
  {
    std::string p2 = d + "/var/alerts2.jsonl";
    { AlertLog a(p2, 3);
      for(int i = 0; i < 5; i++) a.raise("r", "error", "x", T(8, 0, i)); }
    AlertLog a(p2, 3);
    CHECK(!a.raise("r", "error", "x", T(12, 0)));    // 3:59:58 after the last line of 08:00:02
    CHECK(a.raise("r", "error", "x", T(12, 0, 2)));
    CHECK(!a.raise("r", "error", "x", T(12, 1)));
    CHECK(a.raise("r", "error", "x", T(22, 0)));     // the evening's readiness FAIL is written
    CHECK_EQ(lines_with(p2, "r"), 5);
  }
  J r = read_jsonl(path).front();
  CHECK_EQ(r["day"].get<std::string>(), std::string("2026-12-11"));
  CHECK_EQ(r["time"].get<std::string>(), std::string("2026-12-11T10:00:00"));
}

// ---------------- (1) job failure streaks ----------------

TEST(job_fail_streak_flags_once) {
  JobHealth h;
  // fail_alert_after 3: the alert comes on the 3rd failure in a row, not before, not again on the 4th
  CHECK(!h.on_exit("fit", 1, 3));
  CHECK(!h.on_exit("fit", 1, 3));
  CHECK(h.on_exit("fit", 1, 3));
  CHECK(!h.on_exit("fit", 1, 3));
  CHECK_EQ(h.get("fit")->streak, 4);
  CHECK(h.get("fit")->flagged);
  // one good run clears it; three more failures alert again
  CHECK(!h.on_exit("fit", 0, 3));
  CHECK(!h.get("fit")->flagged);
  CHECK_EQ(h.get("fit")->streak, 0);
  CHECK(!h.on_exit("fit", 2, 3));
  CHECK(!h.on_exit("fit", 2, 3));
  CHECK(h.on_exit("fit", 2, 3));
  CHECK_EQ(h.get("fit")->runs, 8);
  CHECK_EQ(h.get("fit")->failures, 7);
  // fail_alert_after 1: the first failure alerts
  CHECK(h.on_exit("once", 1, 1));
}

// clear_after: a flagged job stays flagged until that many good runs in a row, and a failure in between raises no
// new alert (the Level 2 job flapped on 12/24: 3 failures, 1 good run, 3 failures ... an alert each time)
TEST(job_fail_streak_clears_after_k_good_runs) {
  JobHealth h;
  CHECK(!h.on_exit("l2", 1, 3, 3));
  CHECK(!h.on_exit("l2", 1, 3, 3));
  CHECK(h.on_exit("l2", 1, 3, 3));           // the alert
  CHECK(!h.on_exit("l2", 0, 3, 3));
  CHECK(h.get("l2")->flagged);               // one good run: still flagged
  CHECK(!h.on_exit("l2", 1, 3, 3));
  CHECK(!h.on_exit("l2", 1, 3, 3));
  CHECK(!h.on_exit("l2", 1, 3, 3));          // the flap: no second alert
  CHECK(h.get("l2")->flagged);
  CHECK(!h.on_exit("l2", 0, 3, 3));
  CHECK(!h.on_exit("l2", 0, 3, 3));
  CHECK(h.get("l2")->flagged);
  CHECK(!h.on_exit("l2", 0, 3, 3));          // the third good run in a row clears it
  CHECK(!h.get("l2")->flagged);
  CHECK(!h.on_exit("l2", 1, 3, 3));
  CHECK(!h.on_exit("l2", 1, 3, 3));
  CHECK(h.on_exit("l2", 1, 3, 3));           // a new outage alerts again
}

static void write_jobs(const std::string &prod_root, const J &jobs) {
  fs::create_directories(prod_root + "/etc");
  std::ofstream(prod_root + "/etc/jobs.json") << J{{"jobs", jobs}}.dump(2);
}
static ManagerOptions jobs_only(const std::string &prod_root) {
  ManagerOptions o;
  o.prod_data = prod_root;
  o.osa_data = prod_root + "/no_osa_data";
  o.repo = OSA_BUILD_REPO;
  o.run_jobs = true;
  return o;
}
// cycle at `now` until `done` holds (the children are real processes; at most ~3 s)
template <class F> static bool cycle_until(SipManager &m, Ts now, F done) {
  for(int i = 0; i < 300; i++) {
    m.cycle(now);
    if(done()) return true;
    ::usleep(10000);
  }
  return false;
}

TEST(manager_alerts_a_failing_job_once) {
  // the regression fit in the old OSA failed ~280 times a day for 10 days and nobody saw it. Here "fit" runs
  // `false` (exit 1) every minute: 6 runs from 10:00 to 10:05 -> flagged at the 3rd, exactly one alert line
  std::string prod_root = osa_test::scratch("hl_streak");
  write_jobs(prod_root, J::array({J{{"name", "fit"}, {"command", {"false"}}, {"days", "daily"}, {"every_min", 1},
                             {"from", "10:00"}, {"to", "10:05"}, {"fail_alert_after", 3}}}));
  SipManager m(jobs_only(prod_root));
  for(int k = 0; k < 6; k++) {
    Ts now = T(10, k, 5);
    CHECK(cycle_until(m, now, [&] { return m.job_health().get("fit") && m.job_health().get("fit")->runs == k + 1; }));
    if(k == 1) CHECK(!m.job_health().get("fit")->flagged);   // 2 failures: not yet
  }
  CHECK_EQ(m.job_health().get("fit")->streak, 6);
  CHECK_EQ(lines_with(prod_root + "/var/alerts.jsonl", "job_fail_streak:fit"), 1);
  J st = m.status(T(10, 6));
  CHECK_EQ(st["health"]["jobs"]["fit"]["fail_streak"].get<int>(), 6);
  CHECK(st["health"]["flags"].dump().find("job fit: failed 6 runs in a row") != std::string::npos);
}

TEST(jobs_json_health_keys_are_checked) {
  auto load = [](const J &job) {
    std::vector<JobSpec> v;
    std::vector<std::string> e;
    load_jobs(J{{"jobs", J::array({job})}}, v, e);
    return e;
  };
  J svc{{"name", "w"}, {"command", {"x"}}, {"kind", "service"}, {"heartbeat_file", "var/w.beat"}, {"stale_sec", 60}};
  CHECK(load(svc).empty());
  J a = svc;
  a.erase("stale_sec");
  CHECK(!load(a).empty());   // heartbeat_file without stale_sec
  J b = svc;
  b["heartbeat_file"] = "/tmp/w.beat";
  CHECK(!load(b).empty());   // outside $OSA_PROD_DATA
  J c = svc;
  c["heartbeat_file"] = "../w.beat";
  CHECK(!load(c).empty());
  J s{{"name", "s"}, {"command", {"x"}}, {"at", {"10:00"}}, {"heartbeat_file", "var/s"}, {"stale_sec", 5}};
  CHECK(!load(s).empty());   // a scheduled job has no heartbeat
  J f{{"name", "f"}, {"command", {"x"}}, {"at", {"10:00"}}, {"fail_alert_after", 0}};
  CHECK(!load(f).empty());   // 1..1000
  f["fail_alert_after"] = 5;
  CHECK(load(f).empty());
}

// ---------------- (2) service heartbeats ----------------

TEST(heartbeat_age_and_stale) {
  // started 1000, no file: the age counts from the start; 30 s allowed
  CHECK_EQ(heartbeat_age(1000, -1, 1020), 20L);
  CHECK(!heartbeat_stale(1000, -1, 30, 1030));   // 30 is not over 30
  CHECK(heartbeat_stale(1000, -1, 30, 1031));
  // a beat at 1025: at 1050 it is 25 s old
  CHECK_EQ(heartbeat_age(1000, 1025, 1050), 25L);
  CHECK(!heartbeat_stale(1000, 1025, 30, 1050));
  CHECK(heartbeat_stale(1000, 1025, 30, 1056));
  // a file older than the start (left by the last run) counts from the start
  CHECK_EQ(heartbeat_age(1000, 900, 1010), 10L);
  CHECK(!heartbeat_stale(1000, 900, 0, 99999));   // stale_sec 0 = no heartbeat check
}

static void touch_at(const std::string &p, Ts t) {
  fs::create_directories(fs::path(p).parent_path());
  std::ofstream(p, std::ios::app) << "";
  struct utimbuf u {static_cast<time_t>(t), static_cast<time_t>(t)};
  ::utime(p.c_str(), &u);
}

TEST(manager_restarts_a_hung_service) {
  // the old OSA's news_db writer hung 6-24 h while its alert said OK. Here "writer" (restart always) and "watcher"
  // (restart never) are `sleep 30` services with stale_sec 30 whose heartbeat stops at 10:00:05.
  std::string prod_root = osa_test::scratch("hl_beat");
  J jobs = J::array();
  for(const char *n : {"writer", "watcher"})
    jobs.push_back(J{{"name", n}, {"command", {"sleep", "30"}}, {"kind", "service"}, {"heartbeat_file", std::string("var/") + n + ".beat"},
                     {"stale_sec", 30}, {"restart", std::string(n) == "writer" ? "always" : "never"}});
  write_jobs(prod_root, jobs);
  SipManager m(jobs_only(prod_root));
  Ts t0 = T(10, 0);
  m.cycle(t0);   // both start at 10:00:00 (simulated)
  touch_at(prod_root + "/var/writer.beat", t0 + 5);
  touch_at(prod_root + "/var/watcher.beat", t0 + 5);
  m.cycle(t0 + 20);   // last beat 15 s ago: fine
  J st = m.status(t0 + 20);
  CHECK_EQ(st["health"]["services"]["writer"]["heartbeat_age_sec"].get<long>(), 15L);
  CHECK(!st["health"]["services"]["writer"]["stale"].get<bool>());
  // 10:00:40: the beat is 35 s old > 30: both flagged and alerted; the writer is stopped and started again
  Ts t1 = t0 + 40;
  m.cycle(t1);
  st = m.status(t1);
  CHECK(st["health"]["services"]["watcher"]["stale"].get<bool>());
  CHECK_EQ(st["health"]["services"]["writer"]["stale_restarts"].get<int>(), 1);
  CHECK(cycle_until(m, t1, [&] { return m.job_health().get("writer") != nullptr; }));   // the TERM'd run reaped
  CHECK_EQ(m.job_health().get("writer")->last_exit, 128 + 15);
  m.cycle(t1 + 1);   // the new run started at 10:00:40: its age counts from there
  st = m.status(t1 + 1);
  CHECK(!st["health"]["services"]["writer"]["stale"].get<bool>());
  CHECK_EQ(st["health"]["services"]["writer"]["heartbeat_age_sec"].get<long>(), 1L);
  // the watcher (restart never) is left running, still flagged; it is not alerted twice for the same run
  CHECK(st["health"]["services"]["watcher"]["stale"].get<bool>());
  CHECK(m.job_health().get("watcher") == nullptr);   // never ended
  m.cycle(t1 + 60);
  CHECK_EQ(lines_with(prod_root + "/var/alerts.jsonl", "service_stale:watcher"), 1);
  // the writer's new run was never beaten either: stale again at 10:01:11 (31 s after 10:00:40), a second alert
  CHECK_EQ(lines_with(prod_root + "/var/alerts.jsonl", "service_stale:writer"), 2);
}

// ---------------- (3) a core with every entry refused ----------------

TEST(core_watch_flags_at_the_check_time) {
  HealthSettings s;   // 11:00, 20 refusals
  CoreWatch w;
  CHECK(!w.check("n", "d", 10 * 60 + 59, 25, 0, s));   // 10:59: before the check time
  CHECK(!w.check("n", "d", 11 * 60, 19, 0, s));        // 11:00: 19 < 20
  CHECK(w.check("n", "d", 11 * 60 + 1, 20, 0, s));     // 11:01: 20 refusals, 0 placed: flagged
  CHECK(!w.check("n", "d", 11 * 60 + 2, 21, 0, s));    // once
  CHECK(w.flagged("n", "d"));
  CHECK(!w.check("p", "d", 12 * 60, 300, 1, s));       // one placed entry: the core is trading
  CHECK(w.check("n", "d2", 11 * 60, 20, 0, s));        // a new day is a new check
}

TEST(count_refusals_from_day_files) {
  std::string d = osa_test::scratch("hl_count");
  // decisions: 3 refused, 1 placed; journal: 2 entry refusals (also in decisions), 1 target refusal (not an
  // entry), 1 entry order, 1 stop order -> refusals = max(3, 2) = 3, placed = 1
  for(const char *r : {"refused", "refused", "placed", "refused"}) append_jsonl(d + "/decisions.jsonl", J{{"result", r}});
  append_jsonl(d + "/journal.jsonl", J{{"type", "refused"}, {"purpose", "entry"}});
  append_jsonl(d + "/journal.jsonl", J{{"type", "refused"}, {"purpose", "entry"}});
  append_jsonl(d + "/journal.jsonl", J{{"type", "refused"}, {"purpose", "target"}});
  append_jsonl(d + "/journal.jsonl", J{{"type", "order"}, {"purpose", "entry"}});
  append_jsonl(d + "/journal.jsonl", J{{"type", "order"}, {"purpose", "stop"}});
  int r = -1, p = -1;
  count_refusals(d, r, p);
  CHECK_EQ(r, 3);
  CHECK_EQ(p, 1);
  count_refusals(d + "/missing", r, p);   // no files: 0 and 0
  CHECK_EQ(r, 0);
  CHECK_EQ(p, 0);
}

// one core "a" on old_osa-shaped files (as test_manager.cpp): plan row AAA buy 10.00 stop 9.50 (5 %)
struct World {
  std::string osa, prod_root;
  World(const std::string &n, double max_stop_pct) : osa(osa_test::scratch(n + "_osa")), prod_root(osa_test::scratch(n + "_prod_root")) {
    fs::create_directories(osa + "/cores/x/screeners/sip/reports");
    fs::create_directories(osa + "/var/osa_sip/cache/bars1m/2026-12-11");
    J j;
    read_json(std::string(OSA_BUILD_REPO) + "/cores/open_momentum/core.json", j);
    j["name"] = "a";
    j["osa_core"] = "x";
    j["settings"]["max_stop_pct"] = max_stop_pct;
    j["settings"]["confirm_entry"] = "off";   // the price runs 2% over the buy all day: no confirmation wait (A55)
    fs::create_directories(prod_root + "/cores/a");
    std::ofstream(prod_root + "/cores/a/core.json") << j.dump(2);
    std::ofstream(osa + "/cores/x/screeners/sip/reports/sip_daytrade_top10.csv")
        << "Ticker,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Day_Trade_Score,Direction\n"
           "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\n";
    J a = J::array();
    for(int m = 9 * 60 + 30; m < 16 * 60; m++) {
      time_t tt = cal::from_et(scen::day(), m);
      char iso[32];
      strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%SZ", gmtime(&tt));
      a.push_back(J{{"t", iso}, {"o", 10.2}, {"h", 10.2}, {"l", 10.2}, {"c", 10.2}, {"v", 100}});
    }
    std::ofstream(osa + "/var/osa_sip/cache/bars1m/2026-12-11/AAA.json") << a.dump();
    fs::create_directories(prod_root + "/etc");
    std::ofstream(prod_root + "/etc/health.json") << R"({"refusal_check_at": "10:00", "refusal_min": 1})";
  }
  ManagerOptions opts() const {
    ManagerOptions o;
    o.prod_data = prod_root;
    o.osa_data = osa;
    o.repo = OSA_BUILD_REPO;
    o.run_jobs = false;
    return o;
  }
};

TEST(manager_flags_a_core_that_refuses_everything) {
  // news_trader in the old OSA: every entry refused by max_stop_pct for 3 weeks, 0 trades, no alert. Here core "a"
  // has max_stop_pct 4 and the only row's stop is 5 % under the buy: refused (1 refusal, 0 placed). With
  // refusal_check_at 10:00 and refusal_min 1 it is flagged at 10:00 and alerted once (cycles to 10:30).
  World w("hl_refuse", 4);
  SipManager m(w.opts());
  for(int mm = 4 * 60; mm <= 10 * 60 + 30; mm++) m.cycle(cal::from_et(scen::day(), mm) + 30);
  std::string alerts = w.prod_root + "/var/alerts.jsonl";
  CHECK_EQ(lines_with(alerts, "core_all_refused:a"), 1);
  J st = m.status(T(10, 31));
  CHECK(st["cores"]["a"]["health"]["all_refused"].get<bool>());
  CHECK_EQ(st["cores"]["a"]["health"]["placed_entries"].get<int>(), 0);
  CHECK(st["health"]["flags"].dump().find("core a: every entry refused") != std::string::npos);
  // the same day with max_stop_pct 6: the 5 % stop is fine, the entry is placed, nothing is flagged
  World ok("hl_refuse_ok", 6);
  SipManager m2(ok.opts());
  for(int mm = 4 * 60; mm <= 10 * 60 + 30; mm++) m2.cycle(cal::from_et(scen::day(), mm) + 30);
  CHECK_EQ(lines_with(ok.prod_root + "/var/alerts.jsonl", "core_all_refused:a"), 0);
  // placed at least once (A285: an entry that expires unfilled may be placed again, so the count can be more)
  CHECK(m2.status(T(10, 31))["cores"]["a"]["health"]["placed_entries"].get<int>() >= 1);
}

TEST(health_json_is_checked) {
  HealthSettings s;
  std::vector<std::string> e;
  CHECK(load_health(J{{"refusal_check_at", "10:30"}, {"refusal_min", 5}, {"alert_daily_cap", 2}}, s, e));
  CHECK_EQ(s.refusal_check_minute, 630);
  CHECK_EQ(s.refusal_min, 5);
  CHECK(!load_health(J{{"refusal_min", 5}, {"typo", 1}}, s, e));   // unknown key
  e.clear();
  CHECK(!load_health(J{{"refusal_check_at", "25:00"}}, s, e));
  e.clear();
  CHECK(!load_health(J{{"alert_daily_cap", 0}}, s, e));
  CHECK_EQ(s.refusal_min, 5);   // a refused file changes nothing
  // the file: missing = defaults; a bad edit keeps the last good settings and says why
  std::string d = osa_test::scratch("hl_hfile");
  HealthFile f(d + "/health.json");
  HealthSettings cur;
  CHECK(f.reload(cur));
  CHECK_EQ(cur.refusal_min, 20);
  std::ofstream(d + "/health.json") << R"({"refusal_min": 7})";
  CHECK(f.reload(cur));
  CHECK_EQ(cur.refusal_min, 7);
  std::ofstream(d + "/health.json") << R"({"refusal_min": -1})";
  CHECK(!f.reload(cur));
  CHECK_EQ(cur.refusal_min, 7);
  CHECK(!f.error().empty());
  // the repo's reviewed copy loads
  J repo;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/health.json", repo));
  e.clear();
  CHECK(load_health(repo, s, e));
}

// ---------------- (4) fail-safe inputs ----------------

TEST(no_bar_yet_is_not_a_refusal) {
  // The rule (AGENTS.md 11): a missing or failed input never refuses an entry by itself (the old OSA's depth gate
  // refused 6,071 entries on UNAUTHORIZED reads). A plan row that arrives before any bar of its symbol (last = 0)
  // is placed: buy 10.00, stop 9.00, risk 100 -> 100 / 1.00 = 100 shares.
  CoreConfig c;
  c.name = "t";
  c.trade.max_position_dollars = 10000;
  c.trade.max_risk_per_trade = 100;
  c.trade.max_total_exposure = 25000;
  c.trade.max_open_positions = 5;
  c.trade.split_min_reward_risk = 99;
  Session s(c, "", scen::day());
  MarketBook book;   // empty: no bar seen
  StrategyContext ctx(s, book, scen::at(10, 0));
  CHECK_EQ(ctx.last("NEW"), Px(0));
  Executor ex;
  EntryPlan p;
  p.symbol = "NEW";
  p.buy = px(10);
  p.stop = px(9);
  p.t1 = px(11);
  p.t2 = px(11);
  OfferResult r = ex.offer(ctx, p);
  CHECK(r.status == Offer::Placed);
  CHECK_EQ(s.open_orders().size(), size_t(1));
  CHECK_EQ(s.open_orders()[0]->in.qty, Qty(100));
  CHECK_EQ(s.refusals(), 0);
  // and the risk gate alone, with an empty day (no positions, no fills, no bars): the entry may go
  OrderIntent o;
  o.symbol = "NEW2";
  o.limit = px(10);
  o.qty = 100;
  o.risk_stop = px(9);
  DayState empty;
  empty.cash = px(25000);
  CHECK_EQ(risk_check(c.trade, o, empty, {}, scen::at(10, 0)), std::string(""));
}

// ---------------- (6) the maintenance jobs point at the script ----------------

TEST(maint_jobs_point_at_the_script) {
  J j;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/jobs.json", j));
  std::vector<JobSpec> v;
  std::vector<std::string> e;
  CHECK(load_jobs(j, v, e));
  int n = 0;
  for(const JobSpec &s : v)
    if(s.name == "archive" || s.name == "log_rotate" || s.name == "log_purge") {
      CHECK_EQ(s.command[0], std::string("osa_prod/automate/osa_maint.sh"));
      n++;
    }
  CHECK_EQ(n, 3);
  CHECK(::access((std::string(OSA_BUILD_REPO) + "/osa_prod/automate/osa_maint.sh").c_str(), X_OK) == 0);
}

// ---------------- (4) the contract files other programs read ----------------

// A contract file that is missing, or older than its reader's limit, is reported (OTT would fall back to its own
// fetch without a word); a fresh one, and a file with no age limit at any age, is not
TEST(contract_file_missing_or_stale_is_reported) {
  std::string root = osa_test::scratch("contracts");
  Ts now = T(10, 0);
  auto touch = [&](const std::string &rel, Ts mtime) {
    fs::create_directories(fs::path(root + "/" + rel).parent_path());
    std::ofstream(root + "/" + rel) << "x\n";
    struct utimbuf u{static_cast<time_t>(mtime), static_cast<time_t>(mtime)};
    utime((root + "/" + rel).c_str(), &u);
  };
  // nothing there: every default file is missing
  std::vector<std::string> bad = contract_file_problems(root, now);
  CHECK_EQ(bad.size(), contract_files().size());
  for(const auto &b : bad) CHECK(b.rfind("missing: ", 0) == 0);
  // all present and fresh (sip_candidates has no age limit: 3 days old is fine)
  touch("screeners/sip/reports/sip_candidates.csv", now - 3 * 86400);
  touch("screeners/tam/reports/tam_top10.csv", now - 3600);
  touch("screeners/fam/reports/fam_top10.csv", now - 26 * 3600);   // exactly at the limit: still fresh
  touch("market/inputs/inputs.json", now - 60);
  CHECK(contract_file_problems(root, now).empty());
  // one too old, one gone
  touch("screeners/tam/reports/tam_top10.csv", now - 30 * 3600);
  fs::remove(root + "/market/inputs/inputs.json");
  bad = contract_file_problems(root, now);
  CHECK_EQ(bad.size(), static_cast<size_t>(2));
  if(bad.size() == 2) {
    CHECK_EQ(bad[0], std::string("stale: screeners/tam/reports/tam_top10.csv is 30 h old, the limit is 26 h (OTT hold list)"));
    CHECK(bad[1].rfind("missing: market/inputs/inputs.json", 0) == 0);
  }
  // a caller's own list and limit
  touch("news/watch.json", now - 600);
  CHECK_EQ(contract_file_problems(root, now, {{"news/watch.json", 300, "OTT news watch"}}).size(), static_cast<size_t>(1));
  CHECK(contract_file_problems(root, now, {{"news/watch.json", 900, "OTT news watch"}}).empty());
}


// ---------------- A182: the loop watchdog ----------------

TEST(loop_watch_notes_slow_cycles_and_alerts_stalls) {
  std::string d = osa_test::scratch("hl_loop");
  AlertLog a(d + "/var/alerts.jsonl", 3);
  HealthSettings hs;   // warn 30 s, alert 120 s
  LoopWatch w;
  std::vector<std::string> notes;
  w.tick(0.4, T(10, 0), hs, a, notes);
  CHECK(notes.empty());
  w.tick(31.0, T(10, 1), hs, a, notes);   // slow: a note, no alert
  CHECK_EQ(notes.size(), size_t(1));
  CHECK_EQ(lines_with(a.path(), "loop_stall"), 0);
  w.tick(305.0, T(10, 7), hs, a, notes);   // a stall: noted and alerted
  CHECK_EQ(notes.size(), size_t(2));
  CHECK_EQ(lines_with(a.path(), "loop_stall"), 1);
  J s = w.status();
  CHECK_EQ(s["slow_today"].get<int>(), 1);
  CHECK_EQ(s["stalls_today"].get<int>(), 1);
  CHECK(s["max_cycle_sec_today"].get<double>() == 305.0);
  CHECK(s["last_cycle_sec"].get<double>() == 305.0);
  w.tick(0.2, T(10, 8) + 86400, hs, a, notes);   // the next day starts its own counts
  CHECK_EQ(w.status()["stalls_today"].get<int>(), 0);
}

TEST(loop_hung_is_judged_from_the_status_age_after_the_start_grace) {
  HealthSettings hs;   // alert 120 s, grace 900 s
  CHECK(loop_hung_reason(10, 5000, hs).empty());     // a fresh status
  CHECK(!loop_hung_reason(300, 5000, hs).empty());   // a cycle that has not returned for 5 minutes
  CHECK(loop_hung_reason(300, 600, hs).empty());     // the start replays the day: in the grace
  CHECK(!loop_hung_reason(-1, 1000, hs).empty());    // past the grace with no status ever written
  CHECK(loop_hung_reason(-1, -1, hs).empty());       // nothing known: no alert
  HealthSettings s;
  std::vector<std::string> errs;
  CHECK(load_health(J{{"loop_warn_sec", 20}, {"loop_alert_sec", 60}, {"loop_start_grace_sec", 0}}, s, errs));
  CHECK(s.loop_warn_sec == 20 && s.loop_alert_sec == 60 && s.loop_start_grace_sec == 0);
  CHECK(!loop_hung_reason(61, 1, s).empty());
  errs.clear();
  CHECK(!load_health(J{{"loop_warn_sec", 90}, {"loop_alert_sec", 60}}, s, errs));   // alert under warn
}

// A418: the watchdog outside the manager
TEST(a_hung_manager_is_restarted_but_not_over_and_over) {
  HealthSettings hs;
  WatchState s;
  Ts st = T(10, 0);   // the status file's last change
  CHECK(!hung_restart_due(s, st, hs, T(10, 16)));        // 16 minutes old, but seen for the first time (the computer slept)
  CHECK(!hung_restart_due(s, st, hs, T(10, 19)));        // seen for 3 minutes
  CHECK(hung_restart_due(s, st, hs, T(10, 20)));         // 4 minutes: restart
  Ts st2 = T(10, 21);
  CHECK(!hung_restart_due(s, st2, hs, T(10, 31)));
  CHECK(!hung_restart_due(s, st2, hs, T(10, 35)));       // 14 minutes old: not yet loop_restart_sec
  CHECK(!hung_restart_due(s, st2, hs, T(10, 40)));       // hung again, but 20 minutes after the last restart
  CHECK(hung_restart_due(s, st2, hs, T(10, 51)));
  hung_restart_due(s, T(11, 0), hs, T(11, 30));
  CHECK(hung_restart_due(s, T(11, 0), hs, T(11, 40)));   // the third
  hung_restart_due(s, T(12, 0), hs, T(13, 0));
  CHECK(!hung_restart_due(s, T(12, 0), hs, T(14, 0)));   // no fourth in 24 hours: only the alert
  CHECK_EQ(s.restarts.size(), size_t(3));
  WatchState off;
  hs.loop_restart_sec = 0;
  hung_restart_due(off, st, hs, T(11, 0));
  CHECK(!hung_restart_due(off, st, hs, T(12, 0)));
}
TEST(the_watch_state_is_kept_and_a_broken_file_starts_empty) {
  std::string d = osa_test::scratch("hl_watch"), p = d + "/manager_watch.json";
  WatchState s;
  CHECK(!crash_loop_on_start(s, T(10, 0)));
  CHECK(!crash_loop_on_start(s, T(10, 1)));
  CHECK(!crash_loop_on_start(s, T(10, 2)));
  CHECK(save_watch(p, s));
  s = load_watch(p);
  CHECK(crash_loop_on_start(s, T(10, 3)));              // the 4th start in 15 minutes
  CHECK(!crash_loop_on_start(s, T(10, 40)));            // the old ones are forgotten
  CHECK_EQ(s.starts.size(), size_t(1));
  std::ofstream(p) << "{broken";
  CHECK(load_watch(p).starts.empty());
  CHECK(!push_is_stale(0, T(10, 0)));                    // the push job never ran here
  CHECK(!push_is_stale(T(10, 0), T(10, 5)));
  CHECK(push_is_stale(T(10, 0), T(10, 6)));
  std::ofstream(d + "/arch.run") << "4321 1000 60 77\n";
  std::ofstream(d + "/arch.log") << "99\n";
  CHECK(surviving_groups(d) == std::set<pid_t>{4321});
}

TEST_MAIN()
