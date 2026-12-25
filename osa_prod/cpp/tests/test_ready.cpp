// SPDX-License-Identifier: GPL-3.0-or-later
// `osa ready`, the daily readiness check (docs/readiness.md, CHANGELOG A27, D23): a pass and a fail fixture for
// every check, the missing-key and auth-error-in-log cases, a paid fallback (FAIL), a free fallback with a backup
// (WARN), a stale status file, the feeds owner rule, the PROD core's entries held after a FAIL (from that run on),
// and dev cores not held (a shadow record). Every data root is a scratch folder; the AI tool is never run (a stand-in
// answer, and a fake tool script for the login reader); nothing is fetched.
#include <sys/file.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>
#include <utime.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <type_traits>

#include "api_registry.h"
#include "daily_report.h"
#include "feeds_registry.h"
#include "ready.h"
#include "ready_guard.h"
#include "regime_guard.h"
#include "scenario.h"
#include "sip_manager.h"
#include "test_main.h"

namespace fs = std::filesystem;
using namespace osa;

static void put(const std::string &path, const std::string &text) {
  fs::create_directories(fs::path(path).parent_path());
  std::ofstream(path, std::ios::binary) << text;
}
static void touch_at(const std::string &path, Ts t) {
  struct utimbuf u{static_cast<time_t>(t), static_cast<time_t>(t)};
  ::utime(path.c_str(), &u);
}
static Ts T(int hh, int mm) { return scen::at(hh, mm); }   // Friday 2026-12-11, a trading day

static void make_core(const std::string &prod_root, const std::string &name, const J &extra = J::object(), const std::string &from = "public") {
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/" + from + "/core.json", j);
  j["name"] = name;
  for(auto it = extra.begin(); it != extra.end(); ++it) j[it.key()] = it.value();
  put(prod_root + "/cores/" + name + "/core.json", j.dump(2) + "\n");
}

// A data root that passes everything that can pass at 09:00 on 12/11: two cores (p = PROD, d = dev), the repo's
// jobs.json (all disabled) and ready.json, the regime kept, fresh bars, plan rows for today, news, the OOA feed,
// yesterday's report, a manager lock held by this test with a fresh status
struct Root {
  std::string base, prod_root, osa, ooa;
  int lock_fd = -1;
  explicit Root(const std::string &name, Ts now = T(9, 0)) {
    base = osa_test::scratch("ready_" + name);
    prod_root = base + "/prod_root";
    osa = base + "/osa";
    ooa = base + "/ooa";
    make_core(prod_root, "p", J{{"osa_core", "x"}});
    make_core(prod_root, "d", J{{"osa_core", "x"}});
    put(prod_root + "/cores/registry.json", "{\"production\": \"p\"}\n");
    std::string jobs;
    read_text(std::string(OSA_BUILD_REPO) + "/etc/jobs.json", jobs);
    put(prod_root + "/etc/jobs.json", jobs);
    std::string rc;
    read_text(std::string(OSA_BUILD_REPO) + "/etc/ready.json", rc);
    put(prod_root + "/etc/ready.json", rc);
    Regime r;
    r.label = RegimeLabel::Bull;
    r.day = "2026-12-11";
    r.why = "SPY over its 20 day average";
    put(prod_root + "/regime/2026-12-11.json", r.to_json().dump());
    put(osa + "/var/osa_sip/cache/bars1m/2026-12-11/AAA.json", "[]");
    touch_at(osa + "/var/osa_sip/cache/bars1m/2026-12-11/AAA.json", now - 120);
    put(osa + "/var/osa_sip/cache/bars1m/2026-12-10/AAA.json", "[]");
    put(osa + "/cores/x/screeners/sip/reports/sip_daytrade_top10.csv",
        "Ticker,Session_Day,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Day_Trade_Score,Direction\n"
        "AAA,2026-12-11,10.00,,9.50,11.00,12.00,2,50,Bullish\n");
    put(osa + "/db/news/store/2026-12-11/news.jsonl", "{}\n");
    touch_at(osa + "/db/news/store/2026-12-11/news.jsonl", now - 300);
    put(ooa + "/feed/options/latest.json", "{\"schema\": \"ooa_shared_options_latest/1\", \"day\": \"2026-12-10\"}");
    put(prod_root + "/cores/p/2026-12-10/summary.json", "{}");
    put(prod_root + "/reports/report_2026-12-10.json", "{\"day\": \"2026-12-10\", \"cores\": {\"p\": {}, \"d\": {}}}");
    manager(now);
  }
  ~Root() {
    if(lock_fd >= 0) ::close(lock_fd);
  }
  void manager(Ts now) {
    put(prod_root + "/var/manager.pid", std::to_string(::getpid()) + "\n");
    put(prod_root + "/var/manager_status.json", J{{"time", cal::et_iso(now - 5)}, {"jobs_error", ""}, {"health", J{{"flags", J::array()}}}}.dump());
    if(lock_fd < 0) {
      lock_fd = ::open((prod_root + "/var/manager.lock").c_str(), O_CREAT | O_RDWR, 0644);
      ::flock(lock_fd, LOCK_EX | LOCK_NB);
    }
  }
  void stop_manager() {
    if(lock_fd >= 0) ::close(lock_fd);
    lock_fd = -1;
  }
  // the manager's environment: a scratch /proc/<this pid>/environ with these names set (values are dummies)
  void manager_env(const std::vector<std::string> &names, const std::string &value = "dummy") {
    std::string block;
    for(const std::string &n : names) block += n + "=" + value + std::string(1, '\0');
    block += "PATH=/bin" + std::string(1, '\0');
    put(base + "/proc/" + std::to_string(::getpid()) + "/environ", block);
  }
  void jobs_enable(const std::vector<std::string> &names) {
    J j;
    read_json(prod_root + "/etc/jobs.json", j);
    for(J &x : j["jobs"])
      if(std::find(names.begin(), names.end(), x.value("name", "")) != names.end()) x["enabled"] = true;
    put(prod_root + "/etc/jobs.json", j.dump(1));
  }
  void ready_config(const std::function<void(J &)> &edit) {
    J j;
    read_json(prod_root + "/etc/ready.json", j);
    edit(j);
    put(prod_root + "/etc/ready.json", j.dump(1));
  }
  ReadyOptions opts(Ts now = T(9, 0), bool logged_in = true) const {
    ReadyOptions o;
    o.prod_data = prod_root;
    o.osa_data = osa;
    o.ooa_data = ooa;
    o.repo = OSA_BUILD_REPO;
    o.now = now;
    o.proc_root = base + "/proc";
    o.ai_login_probe = [logged_in] {
      AiLogin l;
      l.ran = true;
      l.ok = logged_in;
      l.reason = logged_in ? "AI CLI logged in" : "AI CLI not logged in (exit 1)";
      return l;
    };
    return o;
  }
};

static J row(const J &run, const std::string &id) {
  for(const J &r : run["checks"])
    if(r.value("id", "") == id) return r;
  return J(nullptr);
}
static std::string st(const J &run, const std::string &id) {
  J r = row(run, id);
  return r.is_object() ? r.value("status", "") : std::string("(no row)");
}

// ---------------- the config ----------------

TEST(repo_config_loads_and_bad_keys_are_refused) {
  J j;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/ready.json", j));
  ReadyConfig c;
  std::vector<std::string> errs;
  CHECK(load_ready_config(j, c, errs));
  for(const std::string &e : errs) std::cout << "  " << e << "\n";
  CHECK(!c.live_probes && !c.broker_probes);   // shipped off
  CHECK(c.providers.size() >= 10);
  CHECK(c.providers.front().paid);             // paid first
  for(const Provider &p : c.providers) CHECK(p.probe.empty());
  J bad = j;
  bad["live_probe"] = true;   // a typo
  ReadyConfig c2;
  errs.clear();
  CHECK(!load_ready_config(bad, c2, errs));
  J bad2 = j;
  bad2["providers"][0]["backup"] = J::array({"nobody"});
  errs.clear();
  CHECK(!load_ready_config(bad2, c2, errs));
  // the owner's first broker (12/15): Webull; a name that is no adapter is refused
  CHECK_EQ(c.first_broker, std::string("webull"));
  J bad3 = j;
  bad3["first_broker"] = "robinhood";
  errs.clear();
  CHECK(!load_ready_config(bad3, c2, errs));
}

// ---------------- the whole run on a good root ----------------

TEST(good_root_passes_and_the_dry_run_writes_nothing) {
  Root r("good");
  auto listing = [&] {
    std::vector<std::string> v;
    for(auto &e : fs::recursive_directory_iterator(r.prod_root)) v.push_back(e.path().string());
    std::sort(v.begin(), v.end());
    return v;
  };
  std::vector<std::string> before = listing();
  J run = run_ready(r.opts());
  CHECK(listing() == before);   // run_ready (what --print runs) writes nothing
  CHECK_EQ(run["schema"].get<std::string>(), std::string("ready/1"));
  CHECK_EQ(run["run"].get<std::string>(), std::string("0900"));
  for(const J &x : run["checks"])
    if(x["status"] == "FAIL") std::cout << "  unexpected FAIL " << x.dump() << "\n";
  CHECK_EQ(run["counts"]["fail"].get<int>(), 0);
  CHECK(!run["blocks_prod"].get<bool>());
  CHECK_EQ(st(run, "cores"), std::string("PASS"));
  CHECK_EQ(st(run, "regime"), std::string("PASS"));
  CHECK_EQ(st(run, "bars"), std::string("PASS"));
  CHECK_EQ(st(run, "plans:p"), std::string("PASS"));
  CHECK_EQ(st(run, "news"), std::string("PASS"));
  CHECK_EQ(st(run, "ooa_feed"), std::string("PASS"));
  CHECK_EQ(st(run, "ai_login"), std::string("PASS"));
  CHECK_EQ(st(run, "scorecard"), std::string("PASS"));
  CHECK_EQ(st(run, "memory"), std::string("PASS"));
  CHECK_EQ(st(run, "manager"), std::string("PASS"));
  CHECK_EQ(st(run, "jobs"), std::string("PASS"));
  CHECK_EQ(st(run, "replication"), std::string("SKIP"));
  CHECK_EQ(row(run, "replication")["reason"].get<std::string>(), std::string("replication off"));
  CHECK_EQ(st(run, "live"), std::string("SKIP"));
  CHECK_EQ(st(run, "feeds_owner"), std::string("PASS"));
  CHECK_EQ(st(run, "key:finviz"), std::string("SKIP"));   // not used until takeover
  CHECK(row(run, "key:finviz")["reason"].get<std::string>().find("FINVIZ_AUTH_TOKEN set") != std::string::npos);   // mapped in etc/key_map.json (A153)
  CHECK(row(run, "key:finviz")["reason"].get<std::string>().find("probe: none") != std::string::npos);
  CHECK_EQ(st(run, "ssh:backup_node"), std::string("SKIP"));
  CHECK(run["probes"]["broker"].get<std::string>().find("broker probes off") != std::string::npos);
  // every broker adapter has a row, paid first: the first key rows are paid
  int brokers = 0;
  for(const J &x : run["checks"])
    if(x.value("id", "").rfind("broker:", 0) == 0) brokers++;
  CHECK_EQ(brokers, static_cast<int>(brokerapi::apis().size()));
  std::string text = render_ready_text(run);
  CHECK(text.find("== WARN") != std::string::npos || text.find("== PASS") != std::string::npos);
}

// ---------------- 1 cores ----------------

TEST(cores_bad_dev_file_fails_without_blocking_bad_prod_blocks) {
  Root r("cores");
  put(r.prod_root + "/cores/d/core.json", "{\"name\": \"d\", \"no_such_key\": 1}");
  J run = run_ready(r.opts());
  J x = row(run, "core:d");
  CHECK_EQ(x.value("status", ""), std::string("FAIL"));
  CHECK_EQ(x.value("scope", ""), std::string("dev:d"));
  CHECK(!x.value("blocks", true));
  CHECK(!run["blocks_prod"].get<bool>());
  put(r.prod_root + "/cores/p/core.json", "{not json");
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "core:p"), std::string("FAIL"));
  CHECK(!row(run, "core:p").value("blocks", false));   // A284: never blocks
  CHECK(!run["blocks_prod"].get<bool>());   // A284: readiness never blocks
}

// ---------------- 2 regime ----------------

TEST(regime_known_passes_unknown_warns) {
  Root r("regime");
  CHECK_EQ(st(run_ready(r.opts()), "regime"), std::string("PASS"));
  fs::remove(r.prod_root + "/regime/2026-12-11.json");   // and no the old OSA feed to compute it from
  J run = run_ready(r.opts());
  CHECK_EQ(st(run, "regime"), std::string("WARN"));
  // a PROD regime mismatch is named (the regime guard will hold its entries)
  make_core(r.prod_root, "p", J{{"osa_core", "x"}, {"regime", "bear"}});
  Regime b;
  b.label = RegimeLabel::Bull;
  b.day = "2026-12-11";
  put(r.prod_root + "/regime/2026-12-11.json", b.to_json().dump());
  run = run_ready(r.opts());
  CHECK(row(run, "regime")["reason"].get<std::string>().find("PROD regime guard") != std::string::npos);
}

// ---------------- 3 inputs ----------------

TEST(inputs_stale_bars_fail_missing_plans_and_feeds_warn) {
  Root r("inputs");
  touch_at(r.osa + "/var/osa_sip/cache/bars1m/2026-12-11/AAA.json", T(9, 0) - 3600);
  put(r.osa + "/cores/x/screeners/sip/reports/sip_daytrade_top10.csv",
      "Ticker,Session_Day,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Day_Trade_Score,Direction\n"
      "AAA,2026-12-14,10.00,,9.50,11.00,12.00,2,50,Bullish\n");
  fs::remove(r.ooa + "/feed/options/latest.json");
  touch_at(r.osa + "/db/news/store/2026-12-11/news.jsonl", T(9, 0) - 4 * 3600);
  J run = run_ready(r.opts());
  CHECK_EQ(st(run, "bars"), std::string("FAIL"));           // stale data that would mislead
  CHECK(!row(run, "bars").value("blocks", false));   // A284: never blocks
  CHECK_EQ(st(run, "plans:p"), std::string("WARN"));        // a missing input is reported, not a refusal
  CHECK(row(run, "plans:p")["reason"].get<std::string>().find("no row for Session_Day 2026-12-11") != std::string::npos);
  CHECK_EQ(st(run, "ooa_feed"), std::string("WARN"));
  CHECK_EQ(st(run, "news"), std::string("WARN"));
  // before the session the cache is judged by the last day's folder
  fs::remove_all(r.osa + "/var/osa_sip/cache/bars1m/2026-12-11");
  CHECK_EQ(st(run_ready(r.opts(T(3, 30))), "bars"), std::string("PASS"));
  CHECK_EQ(st(run_ready(r.opts(T(9, 0))), "bars"), std::string("WARN"));   // no folder of today in the session
}

// The status file contract (service_status/1)
static J svc(const std::string &updated, bool on_fb, bool paid_fb, const std::string &primary, bool ok = true) {
  return J{{"schema", "service_status/1"}, {"service", "news"}, {"updated", updated}, {"ok", ok},
           {"provider", on_fb ? "finnhub" : primary}, {"primary", primary}, {"on_fallback", on_fb},
           {"paid_fallback", paid_fb}, {"last_ok", updated}, {"last_error", on_fb ? "HTTP 401" : ""}};
}

TEST(service_status_paid_fallback_fails_free_fallback_warns_stale_fails) {
  ReadyConfig cfg;
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/etc/ready.json", j);
  std::vector<std::string> errs;
  CHECK(load_ready_config(j, cfg, errs));
  std::set<std::string> paid{"finviz", "alpaca"};
  Ts now = T(10, 0);
  std::string fresh = cal::et_iso(now - 30);
  CHECK_EQ(service_status_row("news", svc(fresh, false, false, "finviz"), now, cfg, paid).status, std::string("PASS"));
  CHECK_EQ(service_status_row("news", svc(fresh, true, true, "finviz"), now, cfg, paid).status, std::string("FAIL"));    // paid fallback
  CHECK_EQ(service_status_row("news", svc(fresh, true, false, "finviz"), now, cfg, paid).status, std::string("FAIL"));   // a paid primary off
  CHECK_EQ(service_status_row("news", svc(fresh, true, false, "nasdaq"), now, cfg, paid).status, std::string("WARN"));   // free on its backup
  CHECK_EQ(service_status_row("news", svc(fresh, false, false, "finviz", false), now, cfg, paid).status, std::string("FAIL"));
  // stale: news is judged at 300 s (etc/ready.json, A156) -> older than 15 min in its hours is a FAIL
  std::string old = cal::et_iso(now - 1200);
  CHECK_EQ(service_status_row("news", svc(old, false, false, "finviz"), now, cfg, paid).status, std::string("FAIL"));
  // an unknown service: 300 s x 3 = 15 min by default
  CHECK_EQ(service_status_row("quotes", svc(cal::et_iso(now - 600), false, false, "x"), now, cfg, paid).status, std::string("PASS"));
  // A156: a daily service is judged by its job (36 h), the screener by its 30 min job (90 min)
  CHECK_EQ(service_status_row("calendar", svc(cal::et_iso(now - 5 * 3600), false, false, "finnhub"), now, cfg, paid).status, std::string("PASS"));
  CHECK_EQ(service_status_row("screener", svc(cal::et_iso(now - 40 * 60), false, false, "finviz"), now, cfg, paid).status, std::string("PASS"));
  CHECK_EQ(service_status_row("screener", svc(cal::et_iso(now - 100 * 60), false, false, "finviz"), now, cfg, paid).status, std::string("FAIL"));
  CHECK_EQ(service_status_row("quotes", svc(cal::et_iso(now - 1000), false, false, "x"), now, cfg, paid).status, std::string("FAIL"));
  // outside its hours an old file is not stale
  CHECK_EQ(service_status_row("news", svc(cal::et_iso(T(2, 0)), false, false, "finviz"), T(3, 30), cfg, paid).status, std::string("PASS"));
  CHECK_EQ(service_status_row("news", J{{"schema", "x"}}, now, cfg, paid).status, std::string("FAIL"));
}

// A229: the nightly FAM services are judged by their nightly run on trading days (etc/ready.json nightly_at), not by
// the 300 s default (3 x 300 s failed them at every daytime run) and not by a 36 h age (Monday after Friday's run)
TEST(nightly_fam_services_are_judged_by_their_nightly_run) {
  ReadyConfig cfg;
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/etc/ready.json", j);
  std::vector<std::string> errs;
  CHECK(load_ready_config(j, cfg, errs));
  CHECK(errs.empty());
  CHECK_EQ(cfg.services["quotes_history_fam"].nightly_at, 20 * 60 + 55);
  CHECK_EQ(cfg.services["fundamentals_fam"].nightly_at, 20 * 60 + 45);
  std::set<std::string> paid{"finviz_elite", "alpaca_sip"};
  const cal::Date thu{2026, 12, 10}, fri{2026, 12, 11}, mon{2026, 12, 14}, wed{2026, 12, 9};
  auto row = [&](const std::string &svc_name, Ts up, Ts now) {
    return service_status_row(svc_name, svc(cal::et_iso(up), false, false, "finviz_elite"), now, cfg, paid);
  };
  for(const char *name : {"quotes_history_fam", "fundamentals_fam"}) {
    // the morning after its run: PASS (the old default called a 12 h old file stale)
    CHECK_EQ(row(name, cal::from_et(thu, 21 * 60 + 20), cal::from_et(fri, 9 * 60)).status, std::string("PASS"));
    // Monday morning after Friday's run (60 h): still PASS, the weekend has no run
    ReadyRow m = row(name, cal::from_et(fri, 21 * 60 + 20), cal::from_et(mon, 9 * 60));
    CHECK_EQ(m.status, std::string("PASS"));
    CHECK(m.reason.find("nightly at") != std::string::npos);
    // a missed run: Wednesday's file read on Friday morning (Thursday's run is due)
    ReadyRow miss = row(name, cal::from_et(wed, 21 * 60 + 20), cal::from_et(fri, 9 * 60));
    CHECK_EQ(miss.status, std::string("FAIL"));
    CHECK(miss.reason.find("not written since its nightly run of 2026-12-10T20:") != std::string::npos);
    // within the grace after tonight's run time: not yet due; after it, today's run is wanted
    CHECK_EQ(row(name, cal::from_et(fri, 21 * 60 + 20), cal::from_et(mon, 21 * 60 + 30)).status, std::string("PASS"));
    CHECK_EQ(row(name, cal::from_et(fri, 21 * 60 + 20), cal::from_et(mon, 22 * 60)).status, std::string("FAIL"));
    // a failed run is still a FAIL at once (not ok)
    CHECK_EQ(service_status_row(name, svc(cal::et_iso(cal::from_et(fri, 21 * 60)), false, false, "finviz_elite", false), cal::from_et(mon, 9 * 60), cfg,
                                paid)
                 .status,
             std::string("FAIL"));
  }
  // a bad nightly_at is refused
  J bad = j;
  bad["services"]["fundamentals_fam"]["nightly_at"] = "25:99";
  ReadyConfig c2;
  std::vector<std::string> e2;
  load_ready_config(bad, c2, e2);
  CHECK(!e2.empty());
}

TEST(service_status_files_are_read_in_the_run) {
  Root r("svc");
  put(r.prod_root + "/services/news/status.json", svc(cal::et_iso(T(9, 0) - 20), true, true, "finviz").dump());
  put(r.prod_root + "/services/quotes/status.json", svc(cal::et_iso(T(9, 0) - 20), true, false, "nasdaq").dump());
  J run = run_ready(r.opts());
  CHECK_EQ(st(run, "service:news"), std::string("FAIL"));
  CHECK_EQ(st(run, "service:quotes"), std::string("WARN"));
  CHECK(!run["blocks_prod"].get<bool>());   // A284: readiness never blocks
}

// A193: once osa_prod owns the feeds, an email source that reads only is a WARN (the mail piles up), one that marks or
// moves the mail passes; no row while the old OSA owns the feeds or the job is off
TEST(email_source_read_only_after_the_takeover_warns) {
  Root r("email_ro");
  put(r.prod_root + "/news/email/api_settings.json", "{\"enabled\": true, \"mark_seen\": false, \"processed_mailbox\": \"\", \"rules\": []}");
  CHECK_EQ(st(run_ready(r.opts()), "news_email"), std::string("(no row)"));   // feeds owner the old OSA
  put(r.prod_root + "/etc/feeds_owner.json", "{\"schema\": \"feeds_owner/1\", \"owner\": \"osa\"}");
  CHECK_EQ(st(run_ready(r.opts()), "news_email"), std::string("(no row)"));   // the job is off
  r.jobs_enable({"news_source_email"});
  J run = run_ready(r.opts());
  CHECK_EQ(st(run, "news_email"), std::string("WARN"));
  CHECK(row(run, "news_email").value("reason", "").find("OSA/processed_news") != std::string::npos);
  put(r.prod_root + "/news/email/api_settings.json",
      "{\"enabled\": true, \"mark_seen\": true, \"processed_mailbox\": \"OSA/processed_news\", \"rules\": []}");
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "news_email"), std::string("PASS"));
  CHECK(row(run, "news_email").value("reason", "").find("moves it to OSA/processed_news") != std::string::npos);
}

// A95: a status written in a feed test (chain.json "feeds_owner": "osa") read while osa_prod does not own the feeds is a WARN
// "from the feed test at <time>, not current", never a FAIL; once osa_prod owns the feeds the normal rules apply again
TEST(a_feed_test_status_is_a_warn_while_old_osa_owns_the_feeds) {
  Root r("svc_ft");
  std::string at = cal::et_iso(T(9, 0) - 20);
  J bad = {{"schema", "service_status/1"}, {"service", "sip_screens"}, {"updated", at}, {"ok", false}, {"provider", ""},
           {"primary", "finviz_elite"}, {"on_fallback", false}, {"paid_fallback", false}, {"last_ok", ""},
           {"last_error", "finviz_elite: 3 of 10 exports failed"}};
  put(r.prod_root + "/services/sip_screens/status.json", bad.dump());
  put(r.prod_root + "/services/sip_screens/chain.json", J{{"service", "sip_screens"}, {"feeds_owner", "osa"}, {"level", "FAIL"}}.dump());
  J run = run_ready(r.opts());   // no etc/feeds_owner.json: the old OSA owns the feeds
  CHECK_EQ(st(run, "service:sip_screens"), std::string("WARN"));
  std::string why = row(run, "service:sip_screens").value("reason", "");
  CHECK(why.find("from the feed test at " + at + ", not current") != std::string::npos);
  CHECK(why.find("3 of 10 exports failed") != std::string::npos);
  put(r.prod_root + "/etc/feeds_owner.json", "{\"schema\": \"feeds_owner/1\", \"owner\": \"old_osa\"}");
  CHECK_EQ(st(run_ready(r.opts()), "service:sip_screens"), std::string("WARN"));
  // the same status written while the old OSA owned the feeds (chain "feeds_owner": "old_osa") is no leftover: FAIL as before
  put(r.prod_root + "/services/sip_screens/chain.json", J{{"service", "sip_screens"}, {"feeds_owner", "old_osa"}}.dump());
  CHECK_EQ(st(run_ready(r.opts()), "service:sip_screens"), std::string("FAIL"));
  // osa_prod owns the feeds again: a fresh failing status FAILs as normal, and an old one follows the stale rule
  put(r.prod_root + "/services/sip_screens/chain.json", J{{"service", "sip_screens"}, {"feeds_owner", "osa"}}.dump());
  put(r.prod_root + "/etc/feeds_owner.json", "{\"schema\": \"feeds_owner/1\", \"owner\": \"osa\"}");
  CHECK_EQ(st(run_ready(r.opts()), "service:sip_screens"), std::string("FAIL"));
  ReadyConfig cfg;
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/etc/ready.json", j);
  std::vector<std::string> errs;
  CHECK(load_ready_config(j, cfg, errs));
  std::set<std::string> paid{"finviz", "alpaca"};
  Ts now = T(10, 0);
  J good_old = svc(cal::et_iso(now - 1200), false, false, "finviz");
  CHECK_EQ(service_status_row("news", good_old, now, cfg, paid, "").status, std::string("FAIL"));   // osa_prod owns: stale is a FAIL
  ReadyRow lo = service_status_row("news", good_old, now, cfg, paid, "from the feed test at x, not current");
  CHECK_EQ(lo.status, std::string("WARN"));
  CHECK(lo.reason.find("from the feed test at x, not current") == 0);
}

// ---------------- the feeds registry: disabled is DISABLED, not failed (etc/feeds.json) ----------------

TEST(disabled_feeds_show_as_disabled_not_failed) {
  ReadyConfig cfg;
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/etc/ready.json", j);
  std::vector<std::string> errs;
  CHECK(load_ready_config(j, cfg, errs));
  std::set<std::string> paid{"finviz", "alpaca"};
  Ts now = T(10, 0);
  std::string fresh = cal::et_iso(now - 30);
  // the status file of a chain: one provider disabled (PASS, named), every one (DISABLED), every paid one (FAIL)
  J one = svc(fresh, false, false, "alpaca");
  one["disabled"] = J::array({"finviz"});
  ReadyRow r1 = service_status_row("news", one, now, cfg, paid);
  CHECK_EQ(r1.status, std::string("PASS"));
  CHECK(r1.reason.find("disabled: finviz") != std::string::npos);
  J all = svc(fresh, false, false, "", false);
  all["all_disabled"] = true;
  all["disabled"] = J::array({"ooa_opra", "yfinance_options"});
  CHECK_EQ(service_status_row("options", all, now, cfg, paid).status, std::string("DISABLED"));
  J nopaid = svc(fresh, false, false, "yfinance");
  nopaid["paid_disabled"] = true;
  CHECK_EQ(service_status_row("quotes", nopaid, now, cfg, paid).status, std::string("FAIL"));
  // the run: a disabled key row and broker are DISABLED (keys not checked), counted apart, nothing blocks
  Root r("feeds");
  osa::data::FeedChange ch;
  std::string why;
  CHECK(osa::data::set_feed(r.prod_root, OSA_BUILD_REPO, "news/wires", false, "the wire pages moved", "2026-12-15", ch, why));
  CHECK(osa::data::set_feed(r.prod_root, OSA_BUILD_REPO, "broker/schwab", false, "no account", "2026-12-15", ch, why));
  ReadyOptions o = r.opts();
  o.only = {"keys", "feeds"};
  J run = run_ready(o);
  CHECK_EQ(st(run, "key:wires"), std::string("DISABLED"));
  CHECK(row(run, "key:wires")["reason"].get<std::string>().find("the wire pages moved") != std::string::npos);
  CHECK_EQ(st(run, "broker:schwab"), std::string("DISABLED"));
  CHECK_EQ(st(run, "key:schwab_live"), std::string("DISABLED"));
  CHECK_EQ(st(run, "key:sec"), std::string("SKIP"));   // the others as before
  CHECK_EQ(st(run, "feeds"), std::string("PASS"));
  CHECK(row(run, "feeds")["reason"].get<std::string>().find("2 disabled") != std::string::npos);
  CHECK(run["counts"]["disabled"].get<int>() >= 3);
  CHECK(!run["blocks_prod"].get<bool>());
  CHECK(render_ready_text(run).find("disabled") != std::string::npos);
  // the last paid provider of a chain disabled: check 17 FAILs (and blocks the PROD core's new entries, D23)
  CHECK(osa::data::set_feed(r.prod_root, OSA_BUILD_REPO, "market/alpaca_sip", false, "plan cancelled", "2026-12-15", ch, why));
  run = run_ready(o);
  CHECK_EQ(st(run, "feeds_paid:quotes"), std::string("FAIL"));
  CHECK(!run["blocks_prod"].get<bool>());   // A284: readiness never blocks
}

// ---------------- 4 AI login ----------------

TEST(ai_login_reader_never_shows_the_account) {
  std::string d = osa_test::scratch("ready_ai_login");
  put(d + "/ai_cli_in", "#!/bin/sh\n[ -z \"$VENDOR_API_KEY\" ] || exit 3\n"
                        "echo '{\"loggedIn\": true, \"authMethod\": \"oauth\", \"email\": \"someone@example.org\", \"orgName\": \"Org\"}'\n");
  put(d + "/ai_cli_out", "#!/bin/sh\necho '{\"loggedIn\": false}'\nexit 1\n");
  fs::permissions(d + "/ai_cli_in", fs::perms::owner_all);
  fs::permissions(d + "/ai_cli_out", fs::perms::owner_all);
  ::setenv("VENDOR_API_KEY", "not-handed-to-the-tool", 1);
  AiLogin in = ai_login(d + "/ai_cli_in", 10);
  ::unsetenv("VENDOR_API_KEY");
  CHECK(in.ran && in.ok);
  CHECK(in.reason.find("someone") == std::string::npos && in.reason.find("Org") == std::string::npos);
  CHECK(in.reason.find("oauth") != std::string::npos);
  AiLogin out = ai_login(d + "/ai_cli_out", 10);
  CHECK(out.ran && !out.ok);
  AiLogin none = ai_login(d + "/no_such_ai_cli", 10);
  CHECK(!none.ok);
}

TEST(ai_login_fails_for_an_ai_core_and_blocks_only_an_ai_prod) {
  Root r("ai_login");
  make_core(r.prod_root, "ai", J{{"osa_core", "x"}}, "ai_trader");
  J run = run_ready(r.opts(T(9, 0), false));
  bool ai_enabled = row(run, "ai_login")["reason"].get<std::string>().find("cannot decide") != std::string::npos;
  if(ai_enabled) {   // the repo's AI core runs the AI CLI: a FAIL for the dev core, not a block
    CHECK_EQ(st(run, "ai_login"), std::string("FAIL"));
    CHECK(!row(run, "ai_login").value("blocks", false));
    // A159: the paid-key row for the AI CLI is scoped as the login row: a dev AI core's FAIL never holds PROD
    CHECK_EQ(st(run, "key:ai"), std::string("FAIL"));
    CHECK_EQ(row(run, "key:ai").value("scope", ""), std::string("dev:ai"));
    CHECK(!row(run, "key:ai").value("blocks", false));
    put(r.prod_root + "/cores/registry.json", "{\"production\": \"ai\"}\n");
    run = run_ready(r.opts(T(9, 0), false));
    CHECK(!row(run, "ai_login").value("blocks", false));   // A284: never blocks
    CHECK(!row(run, "key:ai").value("blocks", false));   // A284: never blocks
  } else {
    CHECK_EQ(st(run, "ai_login"), std::string("WARN"));
  }
  CHECK(st(run, "key:ai") != "PASS");
}

// ---------------- 5 scorecard ----------------

// A202: a row cannot be made without a scope, and every row of a run names a known one
static_assert(!std::is_default_constructible_v<ReadyRow>, "a ReadyRow names its scope when it is made (A202)");

TEST(every_row_names_a_known_scope) {
  CHECK(valid_ready_scope("system") && valid_ready_scope("prod") && valid_ready_scope("site") && valid_ready_scope("dev:ai"));
  CHECK(!valid_ready_scope("") && !valid_ready_scope("dev:") && !valid_ready_scope("System") && !valid_ready_scope("public"));
  Root r("scopes");
  make_core(r.prod_root, "ai", J{{"osa_core", "x"}}, "ai_trader");
  for(int hh : {3, 9, 16}) {
    J run = run_ready(r.opts(T(hh, 30), false));
    CHECK(run["checks"].size() > 10);
    for(const J &x : run["checks"]) {
      std::string sc = x.value("scope", "");
      if(!valid_ready_scope(sc)) std::cout << "  bad scope " << x.dump() << "\n";
      CHECK(valid_ready_scope(sc));
      // only a system or prod row can hold the PROD core
      if(x.value("blocks", false)) CHECK(sc == "system" || sc == "prod");
    }
    // the two AI CLI rows share one scope: the cores that call the AI CLI (A159)
    CHECK_EQ(row(run, "key:ai").value("scope", ""), row(run, "ai_login").value("scope", ""));
  }
}

TEST(scorecard_missing_report_and_every_entry_refused_fail) {
  Root r("score");
  fs::remove(r.prod_root + "/reports/report_2026-12-10.json");
  J run = run_ready(r.opts());
  CHECK_EQ(st(run, "scorecard"), std::string("FAIL"));
  Root r2("score2");
  std::string jr;
  for(int i = 0; i < 25; i++) jr += J{{"type", "refused"}, {"symbol", "S" + std::to_string(i)}, {"purpose", "entry"}, {"reason", "x"}}.dump() + "\n";
  put(r2.prod_root + "/cores/d/2026-12-10/journal.jsonl", jr);
  run = run_ready(r2.opts());
  CHECK_EQ(st(run, "refused:d"), std::string("FAIL"));
  CHECK(!row(run, "refused:d").value("blocks", true));   // a dev core: flagged, not a block
  CHECK_EQ(st(run, "refused:p"), std::string("(no row)"));
}

// ---------------- 6 memory ----------------

TEST(memory_jsonl_readable_passes_damaged_fails) {
  Root r("mem");
  put(r.prod_root + "/memory/trades.jsonl", "{\"id\": \"a\"}\n{\"id\": \"b\"}\n");
  CHECK_EQ(st(run_ready(r.opts()), "memory"), std::string("PASS"));
  put(r.prod_root + "/memory/trades.jsonl", "{\"id\": \"a\"}\nnot json\n{\"id\": \"b\"}\n");
  CHECK_EQ(st(run_ready(r.opts()), "memory"), std::string("FAIL"));
  put(r.prod_root + "/memory/store.json", "{\"backend\": \"nosuch\"}");
  CHECK_EQ(st(run_ready(r.opts()), "memory"), std::string("FAIL"));
}

// ---------------- 7 disk ----------------

TEST(disk_under_the_limit_fails) {
  Root r("disk");
  // limits of 0 GB: any free space passes, whatever the test machine's disk holds (a statvfs that fails would FAIL)
  r.ready_config([](J &j) {
    j["disk_fail_gb"] = 0;
    j["disk_warn_gb"] = 0;
  });
  CHECK_EQ(st(run_ready(r.opts()), "disk"), std::string("PASS"));
  r.ready_config([](J &j) {
    j["disk_fail_gb"] = 99999;
    j["disk_warn_gb"] = 99999;
  });
  CHECK_EQ(st(run_ready(r.opts()), "disk"), std::string("FAIL"));
}

// ---------------- 8 manager ----------------

TEST(manager_not_running_stale_status_and_bad_jobs_fail) {
  Root r("mgr");
  r.stop_manager();
  CHECK_EQ(st(run_ready(r.opts()), "manager"), std::string("FAIL"));
  r.manager(T(9, 0) - 600);   // running, status 10 min old
  CHECK_EQ(st(run_ready(r.opts()), "manager"), std::string("FAIL"));
  r.manager(T(9, 0));
  CHECK_EQ(st(run_ready(r.opts()), "manager"), std::string("PASS"));
  put(r.prod_root + "/etc/jobs.json", "{\"jobs\": [{\"name\": \"x\", \"command\": [\"true\"], \"bogus\": 1}]}");
  CHECK_EQ(st(run_ready(r.opts()), "jobs"), std::string("FAIL"));
}

// A210: the ai group's manager row: only when the cores run in two processes; a WARN that does not block, unless the
// production core is an AI core (then FAIL, scope prod, blocking)
TEST(manager_ai_row_when_the_managers_are_split) {
  Root r("mgr_ai");
  CHECK_EQ(st(run_ready(r.opts()), "manager_ai"), std::string("(no row)"));   // one manager (all): the rows of before
  put(r.prod_root + "/var/manager_status.json",
      J{{"time", cal::et_iso(T(9, 0) - 5)}, {"group", "rules"}, {"jobs_error", ""}, {"health", J{{"flags", J::array()}}}}.dump());
  J run = run_ready(r.opts());
  CHECK_EQ(st(run, "manager"), std::string("PASS"));
  CHECK_EQ(st(run, "manager_ai"), std::string("WARN"));
  CHECK(!row(run, "manager_ai").value("blocks", true));
  int fd = ::open((r.prod_root + "/var/manager_ai.lock").c_str(), O_CREAT | O_RDWR, 0644);
  ::flock(fd, LOCK_EX | LOCK_NB);
  put(r.prod_root + "/var/manager_ai.pid", std::to_string(::getpid()) + "\n");
  put(r.prod_root + "/var/manager_ai_status.json", J{{"time", cal::et_iso(T(9, 0) - 600)}, {"group", "ai"}}.dump());
  CHECK_EQ(st(run_ready(r.opts()), "manager_ai"), std::string("WARN"));   // its status is 10 minutes old
  put(r.prod_root + "/var/manager_ai_status.json", J{{"time", cal::et_iso(T(9, 0) - 5)}, {"group", "ai"}}.dump());
  CHECK_EQ(st(run_ready(r.opts()), "manager_ai"), std::string("PASS"));
  ::close(fd);
  // the production core is an AI core: its manager down blocks
  make_core(r.prod_root, "p", J{{"osa_core", "x"}}, "ai_trader");
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "manager_ai"), std::string("FAIL"));
  CHECK(!row(run, "manager_ai").value("blocks", false));   // A284: never blocks
  CHECK_EQ(row(run, "manager_ai").value("scope", ""), std::string("prod"));
}

// ---------------- 9 replication ----------------

TEST(replication_off_skips_on_needs_its_job) {
  Root r("repl");
  CHECK_EQ(st(run_ready(r.opts()), "replication"), std::string("SKIP"));
  put(r.prod_root + "/etc/replication.json", "{\"enabled\": true}");
  std::string key = r.prod_root + "/backup_node_key";   // the repo names the backup alias's key: here a file of the test's own
  r.ready_config([&](J &j) {
    for(J &k : j["ssh_keys"])
      if(k["name"] == "backup_node") k["path"] = key;
  });
  J run = run_ready(r.opts());
  CHECK_EQ(st(run, "replication"), std::string("FAIL"));   // the send job is disabled
  CHECK_EQ(st(run, "ssh:backup_node"), std::string("FAIL"));   // replication on: its key must be there
  CHECK(row(run, "ssh:backup_node")["reason"].get<std::string>().find("key file missing") != std::string::npos);
  put(key, "not a key\n");
  fs::permissions(key, fs::perms::owner_read | fs::perms::owner_write);
  CHECK_EQ(st(run_ready(r.opts()), "ssh:backup_node"), std::string("PASS"));   // present, mode 600 (never opened)
  r.jobs_enable({"memory_repl_send"});
  put(r.prod_root + "/logs/jobs/memory_repl_send.log", "sent 0\n");
  touch_at(r.prod_root + "/logs/jobs/memory_repl_send.log", T(9, 0) - 30);
  CHECK_EQ(st(run_ready(r.opts()), "replication"), std::string("PASS"));
}

// ---------------- 10 live cores ----------------

TEST(live_core_keys_in_the_managers_environment_and_probe_off) {
  Root r("live");
  const brokerapi::ApiInfo *api = nullptr;
  for(const auto &a : brokerapi::apis())
    if(a.paper && !api) api = &a;
  CHECK(api != nullptr);
  make_core(r.prod_root, "p", J{{"osa_core", "x"}, {"run_mode", "paper"}, {"broker", api->name}});
  r.manager_env({});
  J run = run_ready(r.opts());
  CHECK_EQ(st(run, "live_keys:p"), std::string("FAIL"));   // missing key
  CHECK(!row(run, "live_keys:p").value("blocks", false));   // A284: never blocks
  CHECK_EQ(st(run, "broker_probe:p"), std::string("SKIP"));
  CHECK_EQ(row(run, "broker_probe:p")["reason"].get<std::string>(), std::string("broker probes off"));
  CHECK_EQ(st(run, "live_limits:p"), std::string("FAIL"));
  CHECK_EQ(st(run, "broker:" + api->name), std::string("FAIL"));
  std::vector<std::string> names;
  for(const auto &k : brokerapi::keys_for(api->name, brokerapi::Mode::Paper)) names.push_back(k.name);
  r.manager_env(names, "SECRET_VALUE_never_shown");
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "live_keys:p"), std::string("PASS"));
  CHECK_EQ(st(run, "broker:" + api->name), std::string("PASS"));
  CHECK(run.dump().find("SECRET_VALUE") == std::string::npos);   // names only, never a value
  CHECK(row(run, "live_keys:p")["reason"].get<std::string>().find("the manager's environment") != std::string::npos);
}

// ---------------- 11 keys ----------------

// The broker key rows (etc/ready.json group broker): one per broker and mode, the key NAMES each adapter looks up
// (brokerapi keys_for), set / missing in the manager's environment; SKIP unless a paper / live core names that broker
// at that mode, then FAIL on a required key missing; optional keys never fail; no value shown, no probe
TEST(broker_key_rows_names_only_and_skip_unless_used) {
  Root r("bkeys");
  r.manager_env({});
  const std::vector<std::string> rows = {"alpaca_paper", "alpaca_live", "schwab_live", "tradestation_paper", "tradestation_live",
                                         "webull_paper", "webull_live"};
  J run = run_ready(r.opts());
  for(const std::string &n : rows) {
    CHECK_EQ(st(run, "key:" + n), std::string("SKIP"));   // every core is virtual
    CHECK(row(run, "key:" + n)["reason"].get<std::string>().find("probe: off (no network)") != std::string::npos);
  }
  CHECK(row(run, "key:alpaca_paper")["reason"].get<std::string>().find("ALPACA_PAPER_KEY_ID missing") != std::string::npos);
  CHECK(row(run, "key:alpaca_live")["reason"].get<std::string>().find("key store record broker/alpaca-live") != std::string::npos);
  CHECK(row(run, "key:schwab_live")["reason"].get<std::string>().find("SCHWAB_ACCOUNT_NUMBER missing (optional)") != std::string::npos);
  CHECK(row(run, "key:schwab_paper").is_null());   // Schwab has no paper account: no row
  // a paper Alpaca core: its paper keys are checked, the live ones still SKIP
  make_core(r.prod_root, "p", J{{"osa_core", "x"}, {"run_mode", "paper"}, {"broker", "alpaca"}});
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "key:alpaca_paper"), std::string("FAIL"));
  CHECK(!row(run, "key:alpaca_paper").value("blocks", false));   // A284: never blocks   // p is the PROD core
  CHECK(row(run, "key:alpaca_paper")["reason"].get<std::string>().find("missing ALPACA_PAPER_KEY_ID, ALPACA_PAPER_SECRET") != std::string::npos);
  CHECK_EQ(st(run, "key:alpaca_live"), std::string("SKIP"));
  r.manager_env({"ALPACA_PAPER_KEY_ID", "ALPACA_PAPER_SECRET"}, "SECRET_VALUE_never_shown");
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "key:alpaca_paper"), std::string("PASS"));
  CHECK(run.dump().find("SECRET_VALUE") == std::string::npos);
  // a live Schwab core (dev): the OAuth client id / secret and refresh token are required, the account number not
  make_core(r.prod_root, "d", J{{"osa_core", "x"}, {"run_mode", "live"}, {"broker", "schwab"}});
  r.manager_env({"ALPACA_PAPER_KEY_ID", "ALPACA_PAPER_SECRET", "SCHWAB_APP_KEY", "SCHWAB_APP_SECRET"});
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "key:schwab_live"), std::string("FAIL"));
  CHECK_EQ(row(run, "key:schwab_live").value("scope", ""), std::string("dev:d"));
  CHECK(row(run, "key:schwab_live")["reason"].get<std::string>().find("missing SCHWAB_REFRESH_TOKEN") != std::string::npos);
  r.manager_env({"ALPACA_PAPER_KEY_ID", "ALPACA_PAPER_SECRET", "SCHWAB_APP_KEY", "SCHWAB_APP_SECRET", "SCHWAB_REFRESH_TOKEN"});
  CHECK_EQ(st(run_ready(r.opts()), "key:schwab_live"), std::string("PASS"));
  // TradeStation on the simulator, Webull live (its account id is required live)
  make_core(r.prod_root, "d", J{{"osa_core", "x"}, {"run_mode", "paper"}, {"broker", "tradestation"}});
  make_core(r.prod_root, "w", J{{"osa_core", "x"}, {"run_mode", "live"}, {"broker", "webull"}});
  r.manager_env({"ALPACA_PAPER_KEY_ID", "ALPACA_PAPER_SECRET", "TRADESTATION_CLIENT_ID", "TRADESTATION_CLIENT_SECRET",
                 "TRADESTATION_REFRESH_TOKEN", "WEBULL_LIVE_APP_KEY", "WEBULL_LIVE_APP_SECRET"});
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "key:tradestation_paper"), std::string("PASS"));
  CHECK_EQ(st(run, "key:tradestation_live"), std::string("SKIP"));
  CHECK_EQ(st(run, "key:webull_live"), std::string("FAIL"));
  CHECK(row(run, "key:webull_live")["reason"].get<std::string>().find("missing WEBULL_LIVE_ACCOUNT_ID") != std::string::npos);
  CHECK_EQ(st(run, "key:webull_paper"), std::string("SKIP"));
  CHECK_EQ(st(run, "key:schwab_live"), std::string("SKIP"));   // no live Schwab core any more
}

TEST(broker_key_rows_must_match_the_adapters) {
  J j;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/ready.json", j));
  ReadyConfig c;
  std::vector<std::string> errs;
  CHECK(load_ready_config(j, c, errs));
  int n = 0;
  for(const Provider &p : c.providers)
    if(p.group == "broker") {
      n++;
      CHECK(p.probe.empty());
      for(const ProviderKey &k : p.keys) CHECK(k.from == "env" && k.process == "manager");
    }
  CHECK_EQ(n, 7);   // alpaca paper + live, schwab live, tradestation paper + live, webull paper + live
  auto refused = [&](const std::function<void(J &)> &edit) {
    J b = j;
    for(J &p : b["providers"])
      if(p.value("group", "") == "broker" && p.value("name", "") == "schwab_live") edit(p);
    ReadyConfig c2;
    std::vector<std::string> e;
    return !load_ready_config(b, c2, e);
  };
  CHECK(refused([](J &p) { p["keys"].erase(2); }));                                 // a key name dropped
  CHECK(refused([](J &p) { p["keys"][0]["name"] = "SCHWAB_CLIENT_ID"; }));          // a name the adapter doesn't read
  CHECK(refused([](J &p) { p["mode"] = "paper"; }));                                // no paper account
  CHECK(refused([](J &p) { p["probe"] = J::array({"curl", "x"}); }));               // no probe: no network
  CHECK(refused([](J &p) { p["broker"] = "robinhood"; }));
  CHECK(refused([](J &p) { p["keys"][0]["from"] = "key_store"; }));
}

// A provider whose osa_prod job is enabled (with the feeds owned by osa_prod): its env key missing is a paid FAIL; set, it passes;
static void append_line(const std::string &f, const std::string &line) {
  std::ofstream(f, std::ios::app) << line << "\n";
}

// an auth error in its own log is a FAIL even with the key set
TEST(keys_missing_key_and_auth_error_in_log) {
  Root r("keys");
  put(r.prod_root + "/etc/feeds_owner.json", "{\"schema\": \"feeds_owner/1\", \"owner\": \"osa\"}");
  r.jobs_enable({"news_chain", "news_source_finnhub"});   // finnhub: a free supplement (D46); nasdaq: the chain's free backup
  r.ready_config([](J &j) {
    for(J &p : j["providers"])
      if(p["name"] == "finviz" || p["name"] == "finnhub") p["keys"] = J::array({J{{"name", p["name"] == "finviz" ? "PAID_TOKEN" : "FREE_TOKEN"}, {"from", "env"}}});
  });
  r.manager_env({});
  J run = run_ready(r.opts());
  CHECK_EQ(st(run, "key:finviz"), std::string("WARN"));   // paid, missing; A284: nasdaq (same news chain) answers: a WARN
  CHECK(row(run, "key:finviz")["reason"].get<std::string>().find("PAID_TOKEN missing") != std::string::npos);
  CHECK(!row(run, "key:finviz").value("blocks", false));   // A284: never blocks
  CHECK_EQ(st(run, "key:nasdaq"), std::string("PASS"));   // free, no key, nothing in its log
  // free and missing, but nasdaq (used, healthy) backs it up: a WARN
  CHECK_EQ(st(run, "key:finnhub"), std::string("WARN"));
  r.manager_env({"PAID_TOKEN", "FREE_TOKEN"}, "SECRET_VALUE_never_shown");
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "key:finviz"), std::string("PASS"));
  CHECK_EQ(st(run, "key:finnhub"), std::string("PASS"));
  CHECK(run.dump().find("SECRET_VALUE") == std::string::npos);
  // an auth error in the process's own log today (yesterday's line does not count)
  put(r.prod_root + "/logs/jobs/news_chain.log", "2026-12-10T09:00:00 \"source\":\"finviz\" HTTP 401 unauthorized\n2026-12-11T08:58:00 \"source\":\"finviz\" poll ok 10 items\n2026-12-11T08:58:00 \"source\":\"alpaca\" HTTP 401 unauthorized\n");
  CHECK_EQ(st(run_ready(r.opts()), "key:finviz"), std::string("PASS"));
  put(r.prod_root + "/logs/jobs/news_chain.log", "2026-12-11T08:58:00 \"source\":\"finviz\" HTTP 401 Unauthorized\n");
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "key:finviz"), std::string("WARN"));   // A284: backed up by the chain's other sources
  CHECK(row(run, "key:finviz")["reason"].get<std::string>().find("1 auth errors") != std::string::npos);
  // a fallback line in a free source's log: finnhub (healthy, used) backs it up -> WARN
  append_line(r.prod_root + "/logs/jobs/news_chain.log", "2026-12-11T08:59:00 \"source\":\"nasdaq\" falling back to the RSS search");
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "key:nasdaq"), std::string("WARN"));    // finnhub (its backup) is fine
  append_line(r.prod_root + "/logs/jobs/news_source_finnhub.log", "2026-12-11T08:59:00 \"source\":\"finnhub\" HTTP 403 forbidden");
  run = run_ready(r.opts());
  r.ready_config([](J &j) {   // alpaca (paid, no key store yet) and google are listed too: keep the two backups under test
    for(J &p : j["providers"])
      if(p["name"] == "finnhub") p["backup"] = J::array({"finviz", "nasdaq"});
  });
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "key:finnhub"), std::string("FAIL"));   // its backups: finviz failing, nasdaq on a fallback
  r.ready_config([](J &j) {
    for(J &p : j["providers"])
      if(p["name"] == "nasdaq") p["backup"] = J::array({"finnhub"});
  });
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "key:nasdaq"), std::string("WARN"));    // A284: the news chain's other sources answer
  // an auth error in the source's status file counts too
  put(r.prod_root + "/news/status/sec.json", "{\"failures_in_row\": 2, \"last_error\": \"HTTP 403\"}");
  r.jobs_enable({"news_source_sec"});
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "key:sec"), std::string("FAIL"));       // free, nothing backs up the filings
}

// A497: every provider row carries the facts its level came from (the readiness rules script reads them)
TEST(provider_rows_carry_their_facts) {
  Root r("facts");
  put(r.prod_root + "/etc/feeds_owner.json", "{\"schema\": \"feeds_owner/1\", \"owner\": \"osa\"}");
  r.jobs_enable({"news_chain"});
  r.manager_env({});
  put(r.prod_root + "/logs/jobs/news_chain.log", "2026-12-11T08:58:00 \"source\":\"benzinga\" HTTP 401 from benzinga_news: key refused\n");
  J run = run_ready(r.opts());
  J f = row(run, "key:benzinga")["facts"];
  CHECK_EQ(f.value("provider", ""), std::string("benzinga"));
  CHECK_EQ(f.value("group", ""), std::string("news"));
  CHECK(f.value("used", false) && f.value("bad", false) && !f.value("disabled", true) && f.value("backed", false));
  CHECK(row(run, "key:benzinga")["reason"].get<std::string>().rfind(f.value("reason_base", "x"), 0) == 0);
  CHECK(!row(run, "key:finviz")["facts"].value("bad", true));
  CHECK(!row(run, "disk").contains("facts"));   // a row with no facts writes none
}

TEST(key_store_keys_follow_the_key_map) {   // A153: a mapped record is read by its job at use: set, not missing
  Root r("keymap");
  put(r.prod_root + "/etc/feeds_owner.json", "{\"schema\": \"feeds_owner/1\", \"owner\": \"osa\"}");
  r.jobs_enable({"news_chain"});
  r.manager_env({});
  J run = run_ready(r.opts());   // the repo's etc/key_map.json maps news/finviz -> FINVIZ_AUTH_TOKEN
  CHECK_EQ(st(run, "key:finviz"), std::string("PASS"));
  CHECK(row(run, "key:finviz")["reason"].get<std::string>().find("FINVIZ_AUTH_TOKEN set") != std::string::npos);
  CHECK(!row(run, "key:finviz").value("blocks", false));
  // $OSA_PROD_DATA's own key map wins: a record it does not map is missing (paid: a FAIL that blocks)
  put(r.prod_root + "/etc/key_map.json", "{\"schema\": \"key_map/1\", \"records\": {\"news/finviz\": {\"group\": \"finviz\", \"fields\": {\"auth_token\": \"OTHER_NAME\"}}}}");
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "key:finviz"), std::string("WARN"));   // A284: the chain's other sources answer: a WARN
  CHECK(row(run, "key:finviz")["reason"].get<std::string>().find("does not map FINVIZ_AUTH_TOKEN in etc/key_map.json") != std::string::npos);
  CHECK(!row(run, "key:finviz").value("blocks", false));   // A284: never blocks
  // a mapped key's auth error in its job's log still fails it
  put(r.prod_root + "/etc/key_map.json", "{\"schema\": \"key_map/1\", \"records\": {\"news/finviz\": {\"group\": \"finviz\", \"fields\": {\"auth_token\": \"FINVIZ_AUTH_TOKEN\"}}}}");
  put(r.prod_root + "/logs/jobs/news_chain.log", "2026-12-11T08:58:00 \"source\":\"finviz\" HTTP 401 Unauthorized\n");
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "key:finviz"), std::string("WARN"));   // A284: backed up
}

// A228: the news chain writes one JSON line a cycle for all its sources; another source's 401 on that line (here
// benzinga resting after an HTTP 401, as the live log had it) is counted against benzinga only, never against the
// finviz and alpaca polls on the same line that answered
TEST(shared_news_log_counts_an_auth_error_only_for_its_source) {
  const std::string line =
      "{\"chain\":\"news\",\"event\":\"\",\"level\":\"FAIL\",\"polls\":[{\"error\":\"\",\"failed\":0,\"items\":401,\"new\":1,\"ok\":40,"
      "\"ran\":true,\"skipped\":\"\",\"source\":\"finviz\"},{\"error\":\"\",\"failed\":0,\"items\":254,\"new\":4,\"ok\":17,\"ran\":true,"
      "\"skipped\":\"\",\"source\":\"alpaca\"}],\"provider\":\"finviz\",\"tried\":[\"finviz: ok\",\"benzinga: resting until "
      "2026-12-11T11:03:01 (HTTP 401 from benzinga_news: blocked 300 s)\",\"alpaca: ok\"]}";
  std::string part;
  CHECK(source_part_of_line(line, "\"source\":\"finviz\"", part));
  CHECK(part.find("401") == std::string::npos);            // "items":401 is a count, and benzinga's 401 is not finviz's
  CHECK(part.find("finviz: ok") != std::string::npos);
  CHECK(source_part_of_line(line, "\"source\":\"benzinga\"", part));
  CHECK(part.find("HTTP 401 from benzinga_news") != std::string::npos);
  CHECK(!source_part_of_line("2026-12-11 \"source\":\"finviz\" HTTP 401", "\"source\":\"finviz\"", part));   // text: the whole line
  CHECK(!source_part_of_line(line, "finviz", part));      // another tag form: the whole line
  std::string d = osa_test::scratch("ready_scan_split");
  put(d + "/news_chain.log", line + "\n");
  const std::string re = ReadyConfig{}.auth_patterns;
  CHECK_EQ(scan_lines({d + "/news_chain.log"}, "2026-12-11", re, nullptr, "\"source\":\"finviz\""), 0);
  CHECK_EQ(scan_lines({d + "/news_chain.log"}, "2026-12-11", re, nullptr, "\"source\":\"alpaca\""), 0);
  std::string ex;
  CHECK_EQ(scan_lines({d + "/news_chain.log"}, "2026-12-11", re, &ex, "\"source\":\"benzinga\""), 1);   // not a poll of it: its tried entry
  CHECK(ex.rfind("benzinga: resting", 0) == 0);
  // a poll's own error counts for its source
  std::string own = line;
  own.replace(own.find("\"error\":\"\""), 10, "\"error\":\"HTTP 403 forbidden\"");   // the first poll is finviz's
  put(d + "/news_chain.log", own + "\n");
  CHECK_EQ(scan_lines({d + "/news_chain.log"}, "2026-12-11", re, nullptr, "\"source\":\"finviz\""), 1);
  CHECK_EQ(scan_lines({d + "/news_chain.log"}, "2026-12-11", re, nullptr, "\"source\":\"alpaca\""), 0);
  // the readiness rows: finviz and alpaca PASS, benzinga FAIL
  Root r("keys_split");
  put(r.prod_root + "/etc/feeds_owner.json", "{\"schema\": \"feeds_owner/1\", \"owner\": \"osa\"}");
  r.jobs_enable({"news_chain"});
  r.manager_env({});
  std::string many;
  for(int i = 0; i < 47; i++) many += line + "\n";
  put(r.prod_root + "/logs/jobs/news_chain.log", many);
  J run = run_ready(r.opts());
  CHECK_EQ(st(run, "key:finviz"), std::string("PASS"));
  CHECK_EQ(st(run, "key:alpaca"), std::string("PASS"));
  CHECK_EQ(st(run, "key:benzinga"), std::string("WARN"));   // A284: finviz and alpaca answer: backed up
  CHECK(row(run, "key:benzinga")["reason"].get<std::string>().find("47 auth errors") != std::string::npos);
}

TEST(keys_unused_skip_and_ssh_keys_by_mode_only) {
  Root r("ssh");
  put(r.base + "/keys/upload", "x");
  ::chmod((r.base + "/keys/upload").c_str(), 0644);
  r.ready_config([&](J &j) { j["ssh_keys"][0]["path"] = r.base + "/keys/upload"; });
  J run = run_ready(r.opts());
  CHECK_EQ(st(run, "ssh:site_upload"), std::string("WARN"));
  ::chmod((r.base + "/keys/upload").c_str(), 0600);
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "ssh:site_upload"), std::string("PASS"));
  CHECK_EQ(st(run, "key:pushover"), std::string("SKIP"));
  CHECK(row(run, "key:pushover")["reason"].get<std::string>().find("the job alert_push and automate/osa_alert_push.sh") != std::string::npos);
  // a quota-tight provider is not probed after 05:00, and no probe runs while the old OSA owns the feeds
  CHECK(row(run, "key:marketaux")["reason"].get<std::string>().find("probe: none") != std::string::npos);
}

// ---------------- 12 feeds owner and the live probes ----------------

TEST(feeds_owner_rules_and_probes) {
  Root r("owner");
  J run = run_ready(r.opts());
  CHECK_EQ(st(run, "feeds_owner"), std::string("PASS"));   // no file = the old OSA, no fetcher job on
  CHECK_EQ(run["feeds_owner"].get<std::string>(), std::string("old_osa"));
  r.jobs_enable({"news_source_sec"});
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "feeds_owner"), std::string("FAIL"));   // that would duplicate the feeds
  CHECK(!run["blocks_prod"].get<bool>());   // A284: readiness never blocks
  // probes: set in the config, still off while the old OSA owns the feeds
  Root p("probes");
  p.jobs_enable({"news_chain"});
  p.ready_config([](J &j) {
    j["live_probes"] = true;
    for(J &x : j["providers"])
      if(x["name"] == "finviz") x["probe"] = J::array({"false"});
  });
  run = run_ready(p.opts());
  CHECK(row(run, "key:finviz")["reason"].get<std::string>().find("probe: off (live_probes is set in etc/ready.json but the old OSA owns the feeds)") != std::string::npos);
  CHECK(run["probes"]["data"].get<std::string>().rfind("off", 0) == 0);
  // osa_prod owns them: the probe runs (exit 1 = a failed answer: paid FAIL; exit 0 = answered)
  put(p.prod_root + "/etc/feeds_owner.json", "{\"schema\": \"feeds_owner/1\", \"owner\": \"osa\"}");
  run = run_ready(p.opts());
  CHECK_EQ(st(run, "feeds_owner"), std::string("PASS"));
  CHECK(row(run, "key:finviz")["reason"].get<std::string>().find("probe: failed (exit 1)") != std::string::npos);
  p.ready_config([](J &j) {
    for(J &x : j["providers"])
      if(x["name"] == "finviz") {
        x["probe"] = J::array({"true"});
        x["keys"] = J::array();
      }
  });
  run = run_ready(p.opts());
  CHECK(row(run, "key:finviz")["reason"].get<std::string>().find("probe: answered") != std::string::npos);
  CHECK_EQ(st(run, "key:finviz"), std::string("PASS"));
  // a bad owner file reads as the old OSA (a WARN)
  put(p.prod_root + "/etc/feeds_owner.json", "{\"owner\": \"someone\"}");
  CHECK_EQ(read_feeds_owner(p.prod_root), std::string("old_osa"));
}

// ---------------- the files, the alert and the PROD entry block (D23) ----------------

TEST(write_ready_files_alert_and_block) {
  Root r("write");
  r.jobs_enable({"news_source_sec"});   // feeds owner FAIL: blocks
  J run = run_ready(r.opts(T(3, 30)));
  CHECK(!run["blocks_prod"].get<bool>());   // A284: readiness never blocks
  CHECK(write_ready(r.prod_root, run));
  CHECK(fs::exists(r.prod_root + "/var/ready/2026-12-11_0330.json"));
  CHECK(read_ready_latest(r.prod_root).value("run", "") == "0330");
  // A284: the FAIL is one error alert that says every core keeps trading; no hold, no guard
  int alerts = 0;
  for(const J &a : read_jsonl(r.prod_root + "/var/alerts.jsonl"))
    if(a.value("key", "") == "ready_fail:2026-12-11" && a.value("level", "") == "error" &&
       a.value("text", a.value("message", "")).find("keeps trading") != std::string::npos)
      alerts++;
  CHECK_EQ(alerts, 1);
  ReadyBlock b = read_ready_block(r.prod_root, "2026-12-11");
  CHECK(!b.block && !b.held);
  CHECK(ready_guards_for(true, b).empty() && ready_guards_for(false, b).empty());
  CHECK(ready_line(read_ready_latest(r.prod_root)).find("FAIL") != std::string::npos);
  // a passing run writes no alert
  Root g("write_ok");
  J ok = run_ready(g.opts());
  CHECK(write_ready(g.prod_root, ok));
  CHECK(read_jsonl(g.prod_root + "/var/alerts.jsonl").empty());
  CHECK(!read_ready_block(g.prod_root, "2026-12-11").block);
}

// A156: a release ends the hold at its time; a release may waive named checks for the day; a NEW blocking check
// opens a new hold; the release is refused while the newest run still blocks on a check not waived
static J fake_run(const std::string &hm, Ts ts, const std::vector<std::pair<std::string, bool>> &fails) {
  J checks = J::array();
  bool blocks = false;
  for(const auto &f : fails) {
    checks.push_back(J{{"id", f.first}, {"name", f.first}, {"status", "FAIL"}, {"blocks", f.second}});
    blocks = blocks || f.second;
  }
  checks.push_back(J{{"id", "regime"}, {"name", "regime"}, {"status", "PASS"}, {"blocks", false}});
  return J{{"schema", "ready/1"}, {"day", "2026-12-11"}, {"run", hm}, {"ts", ts}, {"blocks_prod", blocks},
           {"verdict", fails.empty() ? "PASS" : "FAIL"}, {"checks", checks}};
}

TEST(ready_release_is_an_acknowledgement) {
  // A284: nothing is held, so osa ready release always succeeds (scripts keep working): it closes an old run file's
  // hold, records its waivers as given and needs only a reason
  std::string prod_root = osa_test::scratch("ready_release");
  auto put_run = [&](const J &r) { put(prod_root + "/var/ready/2026-12-11_" + r.value("run", "") + ".json", r.dump()); };
  std::string out;
  CHECK(!release_ready_hold(prod_root, "2026-12-10", T(8, 0), " ", {}, out));   // a reason is still required
  CHECK(release_ready_hold(prod_root, "2026-12-10", T(8, 0), "nothing held", {}, out));
  CHECK(out.rfind("acknowledged:", 0) == 0);
  // an old binary's run file that blocked: the release closes its hold, waivers taken as given (no refusal)
  put_run(fake_run("0330", T(3, 30), {{"key:benzinga", true}, {"feed_probe", true}}));
  CHECK(read_ready_block(prod_root, "2026-12-11").held);
  CHECK(release_ready_hold(prod_root, "2026-12-11", T(8, 5), "backup news works", {"key:benzinga", "feed_probe"}, out));
  CHECK(out.find("0330") != std::string::npos && out.find("key:benzinga") != std::string::npos);
  ReadyBlock b = read_ready_block(prod_root, "2026-12-11");
  CHECK(!b.held && b.spans.size() == 1 && b.spans[0].until == T(8, 5));
  CHECK_EQ(read_ready_releases(prod_root, "2026-12-11").size(), size_t(1));
  // and any guard of it is a shadow record only
  for(const EntryGuard &g : ready_guards_for(true, b, false)) CHECK(!g.enforce);
  CHECK(release_ready_hold(prod_root, "2026-12-11", T(8, 6), "again", {"anything"}, out));
}

// The guard with an end: entries before `from` and at or after `until` go through (the release time on)
TEST(ready_guard_ends_at_the_release) {
  CoreConfig cfg = scen::core("open_momentum");
  Session s(cfg, "", scen::day());
  EntryGuard g{"ready_guard", true, "readiness check 0330 failed", T(3, 30)};
  g.until = T(8, 5);
  s.set_entry_guards({g});
  OrderIntent o;
  o.symbol = "AAA";
  o.side = Side::Buy;
  o.type = OrderType::Limit;
  o.qty = 10;
  o.limit = px(5);
  o.stop = 0;
  o.risk_stop = px(4.8);
  o.purpose = Purpose::Entry;
  SubmitResult held = s.submit(o, T(8, 4));
  CHECK(!held.ok && held.reason.rfind("ready_guard", 0) == 0);
  OrderIntent o2 = o;
  o2.symbol = "BBB";
  SubmitResult after = s.submit(o2, T(8, 5));
  CHECK(after.reason.rfind("ready_guard", 0) != 0);
}

// The guard starts at the failed run: an entry before it is not held (a restart's replay gives the same journal)
TEST(ready_guard_applies_from_the_failed_run_only) {
  CoreConfig cfg = scen::core("open_momentum");
  Session s(cfg, "", scen::day());
  EntryGuard g{"ready_guard", true, "readiness check 0900 failed", T(9, 0)};
  s.set_entry_guards({g});
  OrderIntent o;
  o.symbol = "AAA";
  o.side = Side::Buy;
  o.type = OrderType::Limit;
  o.qty = 10;
  o.limit = px(5);
  o.stop = 0;
  o.risk_stop = px(4.8);
  o.purpose = Purpose::Entry;
  SubmitResult before = s.submit(o, T(8, 59));
  CHECK(before.reason.rfind("ready_guard", 0) != 0);
  OrderIntent o2 = o;
  o2.symbol = "BBB";
  SubmitResult after = s.submit(o2, T(9, 1));
  CHECK(!after.ok);
  CHECK(after.reason.rfind("ready_guard: readiness check 0900 failed", 0) == 0);
}

// A284 (owner 12/23: "From this point on the rediness rules do not block anything"): an old blocking run file gives
// a shadow record on every core: production paper or live, virtual, dev
TEST(ready_guard_never_holds_any_core) {
  ReadyBlock b = ready_block({fake_run("0330", T(3, 30), {{"service:quotes", true}})});
  CHECK(b.held);
  std::vector<EntryGuard> paper = ready_guards_for(true, b, false), virt = ready_guards_for(true, b, true),
                          dev = ready_guards_for(false, b, true);
  CHECK(paper.size() == 1 && !paper[0].enforce && paper[0].why.find("keeps trading") != std::string::npos);
  CHECK(virt.size() == 1 && !virt[0].enforce);
  CHECK(dev.size() == 1 && !dev[0].enforce);
  // the production core's entry after the failed run goes through
  CoreConfig cfg = scen::core("open_momentum");
  Session ses(cfg, "", scen::day());
  ses.set_entry_guards(paper);
  OrderIntent o;
  o.symbol = "AAA";
  o.side = Side::Buy;
  o.type = OrderType::Limit;
  o.qty = 10;
  o.limit = px(5);
  o.stop = 0;
  o.risk_stop = px(4.8);
  o.purpose = Purpose::Entry;
  SubmitResult r = ses.submit(o, T(9, 0));
  CHECK(r.reason.rfind("ready_guard", 0) != 0);
}

// A284: Benzinga refusing its key (HTTP 401) while the other news sources answer is a WARN, not a FAIL, and blocks
// nothing (owner 12/23: "We have backup news"). The log line is the news chain's own line shape of 12/23.
TEST(benzinga_401_with_other_news_ok_is_a_warn) {
  Root r("benzinga401");
  put(r.prod_root + "/etc/feeds_owner.json", "{\"schema\": \"feeds_owner/1\", \"owner\": \"osa\"}");
  r.jobs_enable({"news_chain"});
  r.ready_config([](J &j) {
    for(J &p : j["providers"])
      if(p.value("group", "") == "news") p["keys"] = J::array();
  });
  r.manager_env({});
  put(r.prod_root + "/logs/jobs/news_chain.log",
      "{\"chain\":\"news\",\"event\":\"\",\"level\":\"WARN\",\"polls\":[{\"cut\":\"budget 25 s: asked 14 of 40 requests\",\"error\":\"\","
      "\"failed\":0,\"items\":401,\"new\":1,\"ok\":14,\"ran\":true,\"secs\":26.3,\"skipped\":\"\",\"source\":\"finviz\"},{\"cut\":\"\","
      "\"error\":\"\",\"failed\":0,\"items\":384,\"new\":0,\"ok\":16,\"ran\":true,\"secs\":15.1,\"skipped\":\"\",\"source\":\"alpaca\"}],"
      "\"provider\":\"finviz\",\"tried\":[\"finviz: ok\",\"benzinga: resting until 2026-12-11T08:43:03 (HTTP 401 from benzinga_news: key "
      "refused, resting 1800 s)\",\"alpaca: ok\"]}\n");
  J run = run_ready(r.opts());
  CHECK_EQ(st(run, "key:finviz"), std::string("PASS"));   // the chain's JSON line is not finviz's or alpaca's auth error
  CHECK_EQ(st(run, "key:alpaca"), std::string("PASS"));
  CHECK_EQ(st(run, "key:benzinga"), std::string("WARN"));
  CHECK(row(run, "key:benzinga")["reason"].get<std::string>().find("backed up") != std::string::npos);
  CHECK(!run["blocks_prod"].get<bool>());
}

// A284: a feed probe FAIL row whose service another provider answered is a WARN; with the service down it is a FAIL
// (still only an alert)
TEST(feed_probe_backed_row_is_a_warn) {
  std::string prod_root = osa_test::scratch("ready_probe_backed");
  ReadyConfig cfg;
  cal::Date d{2026, 12, 15};
  Ts t0341 = cal::from_et(d, 3 * 60 + 41), t0900 = cal::from_et(d, 9 * 60);
  auto probe = [&](const std::string &news_level) {
    fs::create_directories(prod_root + "/var/ready");
    J rows = J::array({J{{"feed", "benzinga"}, {"status", "FAIL"}, {"covers", J::array({"news:benzinga"})}},
                       J{{"feed", "finviz"}, {"status", "PASS"}, {"covers", J::array({"news:finviz"})}}});
    atomic_write(prod_root + "/var/ready/feed_probe_2026-12-15.json",
                 J{{"schema", "feed_probe/1"}, {"day", "2026-12-15"}, {"run", "0340"}, {"ts", t0341}, {"held", false}, {"verdict", "FAIL"},
                   {"counts", J{{"pass", 19}, {"warn", 0}, {"fail", 1}, {"skip", 0}, {"service_fail", news_level == "FAIL" ? 1 : 0}}},
                   {"rows", rows}, {"services", J{{"news", J{{"level", news_level}}}}}}
                     .dump());
  };
  probe("PASS");
  ReadyRow r = feed_probe_row(prod_root, t0900, "osa", true, cfg);
  CHECK_EQ(r.status, std::string("WARN"));
  CHECK(r.reason.find("backed up") != std::string::npos && r.reason.find("benzinga") != std::string::npos);
  probe("FAIL");
  r = feed_probe_row(prod_root, t0900, "osa", true, cfg);
  CHECK_EQ(r.status, std::string("FAIL"));
  CHECK(!r.blocks());
}

// The manager: a FAIL run at 09:00 on a VIRTUAL production core "a" (A166): it keeps trading with a shadow record
// and the guard goes to the alert path once; the dev core "b" trades with a shadow record, no alert
TEST(manager_virtual_prod_trades_through_a_fail_and_alerts) {
  std::string osa = osa_test::scratch("ready_mgr_osa"), prod_root = osa_test::scratch("ready_mgr_prod_root");
  put(osa + "/cores/x/screeners/sip/reports/sip_daytrade_top10.csv",
      "Ticker,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Day_Trade_Score,Direction\n"
      "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\n");
  J a = J::array();
  for(int m = 9 * 60 + 30; m < 16 * 60; m++) {
    time_t tt = cal::from_et(scen::day(), m);
    char iso[32];
    strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%SZ", gmtime(&tt));
    a.push_back(J{{"t", iso}, {"o", 10.0}, {"h", 10.0}, {"l", 10.0}, {"c", 10.0}, {"v", 100}});
  }
  put(osa + "/var/osa_sip/cache/bars1m/2026-12-11/AAA.json", a.dump());
  for(const char *n : {"a", "b"}) {
    J j;
    read_json(std::string(OSA_BUILD_REPO) + "/cores/open_momentum/core.json", j);
    j["name"] = n;
    j["osa_core"] = "x";
    j["regime"] = "any";
    put(prod_root + "/cores/" + n + "/core.json", j.dump(2));
  }
  put(prod_root + "/cores/registry.json", "{\"production\": \"a\"}\n");
  // the 09:00 run failed (written as osa ready writes it)
  J run{{"schema", "ready/1"}, {"day", "2026-12-11"}, {"run", "0900"}, {"time", "2026-12-11T09:00:00"}, {"ts", T(9, 0)},
        {"verdict", "FAIL"}, {"blocks_prod", true},
        {"checks", J::array({J{{"id", "feeds_owner"}, {"name", "feeds owner"}, {"status", "FAIL"}, {"blocks", true}}})}};
  put(prod_root + "/var/ready/2026-12-11_0900.json", run.dump());
  ManagerOptions o;
  o.prod_data = prod_root;
  o.osa_data = osa;
  o.repo = OSA_BUILD_REPO;
  o.run_jobs = false;
  o.memory = false;
  o.scoring = false;
  {
    SipManager m(o);
    for(int mm = 4 * 60; mm <= 16 * 60 + 5; mm++) m.cycle(cal::from_et(scen::day(), mm) + 30);
  }
  CHECK(!scen::fills(prod_root + "/cores/a/2026-12-11").empty());
  CHECK(!scen::fills(prod_root + "/cores/b/2026-12-11").empty());
  int refused = 0, shadow_a = 0, shadow = 0;
  for(const J &x : read_jsonl(prod_root + "/cores/a/2026-12-11/journal.jsonl"))
    if(x.value("type", "") == "refused" && x.value("reason", "").rfind("ready_guard:", 0) == 0) refused++;
  for(const J &x : read_jsonl(prod_root + "/cores/a/2026-12-11/decisions.jsonl"))
    if(x.value("type", "") == "entry_guard" && x.value("kind", "") == "ready_guard" && x.value("mode", "") == "shadow") shadow_a++;
  for(const J &x : read_jsonl(prod_root + "/cores/b/2026-12-11/decisions.jsonl"))
    if(x.value("type", "") == "entry_guard" && x.value("kind", "") == "ready_guard" && x.value("mode", "") == "shadow") shadow++;
  CHECK_EQ(refused, 0);
  CHECK_EQ(shadow_a, 1);
  CHECK_EQ(shadow, 1);
  int pa = 0, pb = 0;
  for(const J &x : read_jsonl(prod_root + "/var/alerts.jsonl")) {
    if(x.value("key", "") == "ready_guard:a:2026-12-11") pa++;
    if(x.value("key", "").find(":b:") != std::string::npos) pb++;
  }
  CHECK_EQ(pa, 1);
  CHECK_EQ(pb, 0);
}

// ---------------- 13 the /stocks files ----------------

// The row reader on three files: one stale, one missing, one bad JSON (A190: WARN, before the switch and after it)
TEST(site_stale_missing_and_bad_json) {
  std::string d = osa_test::scratch("ready_site");
  ReadyConfig cfg;
  Ts now = T(10, 0);
  J good{{"schema", "ocacore-site/1"}, {"generated_epoch", now}, {"cores", J::array()}};
  put(d + "/stale.json", good.dump());
  touch_at(d + "/stale.json", now - 46 * 60);
  put(d + "/osa_cores.json", "{\"schema\": \"ocacore-site/1\", \"cores\": ");   // cut short: bad JSON
  put(d + "/fresh.json", good.dump());
  touch_at(d + "/fresh.json", now - 60);
  std::vector<ReadyRow> v = site_rows(d, {"stale.json", "missing.json", "osa_cores.json", "fresh.json"}, now, true, cfg);
  CHECK_EQ(v.size(), size_t(4));
  CHECK_EQ(v[0].status, std::string("WARN"));
  CHECK(v[0].reason.find("stale") != std::string::npos);
  CHECK_EQ(v[1].status, std::string("WARN"));
  CHECK(v[1].reason.find("missing") != std::string::npos);
  CHECK_EQ(v[2].status, std::string("WARN"));
  CHECK(v[2].reason.find("not valid") != std::string::npos);
  CHECK_EQ(v[3].status, std::string("PASS"));
  CHECK(!v[0].blocks());   // A150: a site problem is reported, it never holds the PROD core
  CHECK_EQ(v[0].scope, std::string("site"));
  // valid JSON in the wrong schema is not valid either
  put(d + "/osa_cores.json", "{\"schema\": \"other\"}");
  CHECK_EQ(site_rows(d, {"osa_cores.json"}, now, true, cfg)[0].status, std::string("WARN"));
  // outside the export's hours an old file is not stale
  CHECK_EQ(site_rows(d, {"stale.json"}, T(21, 30), true, cfg)[0].status, std::string("PASS"));
  // before the switch (site_export job off): WARN
  CHECK_EQ(site_rows(d, {"missing.json"}, now, false, cfg)[0].status, std::string("WARN"));
}

// In the run: the list comes from the site export (osa_cores.json); the old OSA's file is compared before the switch
TEST(site_check_in_the_run) {
  Root r("site");
  J run = run_ready(r.opts());
  CHECK_EQ(st(run, "site:osa_cores.json"), std::string("WARN"));   // osa_prod's export job is off: the old OSA publishes
  CHECK_EQ(st(run, "site_old_osa"), std::string("WARN"));          // no the old OSA file in this scratch root
  put(r.osa + "/ocacore/osa_cores.json", J{{"schema", "ocacore-site/1"}, {"generated_epoch", T(9, 0)}, {"cores", J::array()}}.dump());
  touch_at(r.osa + "/ocacore/osa_cores.json", T(9, 0) - 300);
  CHECK_EQ(st(run_ready(r.opts()), "site_old_osa"), std::string("PASS"));
  r.jobs_enable({"site_export"});
  run = run_ready(r.opts());
  CHECK_EQ(st(run, "site:osa_cores.json"), std::string("WARN"));   // A190: missing after the switch too
  CHECK(!run["blocks_prod"].get<bool>());   // A150: the site export failing does not stop trading
  CHECK_EQ(st(run, "site_old_osa"), std::string("(no row)"));
  put(r.prod_root + "/website/staging/ocacore/osa_cores.json", J{{"schema", "ocacore-site/1"}, {"generated_epoch", T(9, 0)}, {"cores", J::array()}}.dump());
  touch_at(r.prod_root + "/website/staging/ocacore/osa_cores.json", T(9, 0) - 600);
  CHECK_EQ(st(run_ready(r.opts()), "site:osa_cores.json"), std::string("PASS"));
}

// The daily report lists the day's readiness runs and their FAILs
TEST(daily_report_shows_the_days_readiness) {
  Root r("report");
  r.jobs_enable({"news_source_sec"});
  J run = run_ready(r.opts(T(3, 30)));
  CHECK(write_ready(r.prod_root, run));
  ReportOptions o;
  o.prod_data = r.prod_root;
  o.osa_data = r.osa;
  o.day = "2026-12-11";
  o.now = T(20, 30);
  J rep = build_daily_report(o);
  CHECK_EQ(rep["readiness"].size(), size_t(1));
  CHECK(!rep["readiness"][0]["blocks_prod"].get<bool>());
  std::string text = render_report_text(rep);
  CHECK(text.find("Readiness (osa ready):") != std::string::npos);
  CHECK(text.find("FAIL feeds owner") != std::string::npos);
  o.day = "2026-12-10";
  CHECK(render_report_text(build_daily_report(o)).find("no run this day") != std::string::npos);
}

TEST(env_block_names_only) {
  std::string b = std::string("A=1") + '\0' + "EMPTY=" + '\0' + "B=two=2" + '\0';
  std::set<std::string> n = env_names_from_block(b);
  CHECK(n.count("A") && n.count("B") && !n.count("EMPTY"));
  std::string ex;
  std::string d = osa_test::scratch("ready_scan");
  put(d + "/x.log", "2026-12-10 HTTP 401\n2026-12-11 ok\n2026-12-11 HTTP 403 Forbidden\n");
  put(d + "/y_2026-12-11.log", "HTTP 401\n");
  CHECK_EQ(scan_lines({d + "/x.log", d + "/y_2026-12-11.log"}, "2026-12-11", "\\b(401|403)\\b", &ex), 2);
  CHECK(ex.find("403") != std::string::npos);
}

// ---------------- check 14: the live /stocks pages (a stand-in curl; nothing leaves this machine) ----------------

// A stand-in for curl: logs its argv (argv.log) and each URL (urls.log), answers from answers/<path, / as _>: the
// first line is the HTTP code or "sleep" (hangs) / "exit28" (curl's own timeout), the rest the body. Like the host's
// request filter it answers 406 when the Accept or Accept-Language header is missing. An unknown page: exit 7.
static std::string stub_curl(const std::string &dir) {
  put(dir + "/curl",
      "#!/bin/bash\n"
      "d='" + dir + "'\n"
      "url=''; prev=''; acc=''; lang=''\n"
      "for a in \"$@\"; do\n"
      "  printf '%s\\n' \"$a\" >> \"$d/argv.log\"\n"
      "  [ \"$prev\" = --url ] && url=\"$a\"\n"
      "  case \"$a\" in 'Accept: '*) acc=1;; 'Accept-Language: '*) lang=1;; esac\n"
      "  prev=\"$a\"\n"
      "done\n"
      "echo '----' >> \"$d/argv.log\"\n"
      "echo \"$url\" >> \"$d/urls.log\"\n"
      "[ -n \"$acc\" ] && [ -n \"$lang\" ] || { printf 'Not Acceptable\\n406'; exit 0; }\n"
      "key=$(printf '%s' \"${url#*://*/}\" | tr / _)\n"
      "f=\"$d/answers/$key\"\n"
      "[ -f \"$f\" ] || { printf '\\n000'; exit 7; }\n"
      "mode=$(head -n 1 \"$f\")\n"
      "case \"$mode\" in sleep) sleep 30; exit 0;; exit28) printf '\\n000'; exit 28;; esac\n"
      "tail -n +2 \"$f\"\n"
      "printf '\\n%s' \"$mode\"\n");
  ::chmod((dir + "/curl").c_str(), 0755);
  return dir + "/curl";
}
static void answer(const std::string &dir, const std::string &path, const std::string &code, const std::string &body = "<html>ok</html>") {
  std::string key = path.substr(1);
  std::replace(key.begin(), key.end(), '/', '_');
  put(dir + "/answers/" + key, code + "\n" + body);
}
static std::string stamp_page(const std::string &when, const std::string &msg = "") {
  return "<html><body>" + msg + "<div class=\"osa-card\"><h3>Stocks in play upload</h3>\n    <p class=\"osa-update-time\">" + when +
         "</p>\n<p class=\"osa-update-time\">Thursday, December 10, 2026 5:32:00 AM EST</p></div></body></html>";
}
static Ts on_day(int y, int m, int d, int hh, int mm) { return cal::from_et(cal::Date{y, m, d}, hh * 60 + mm); }

TEST(site_pages_config_loads_and_refuses_bad_entries) {
  J j;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/ready.json", j));
  ReadyConfig c;
  std::vector<std::string> errs;
  CHECK(load_ready_config(j, c, errs));
  const SitePagesConfig &s = c.site_pages;
  CHECK(s.base_url.rfind("https://", 0) == 0);
  CHECK_EQ(s.timeout_sec, 20);
  CHECK(s.pages.size() >= 5 && s.pages.size() <= 20);
  CHECK(s.accept.find("text/html") == 0);
  CHECK(s.accept_language.find("en-US") == 0);
  CHECK(s.user_agent.find("Mozilla/5.0") == 0);
  std::set<std::string> paths;
  for(const SitePage &p : s.pages) {
    CHECK(p.path.rfind("/stocks/", 0) == 0);
    CHECK(paths.insert(p.path).second);
  }
  CHECK(paths.count("/stocks/") && paths.count("/stocks/sip/") && paths.count("/stocks/sip/status.php") && paths.count("/stocks/models/sip.php"));
  auto refused = [&](const std::function<void(J &)> &edit) {
    J b = j;
    edit(b["site_pages"]);
    ReadyConfig x;
    std::vector<std::string> e;
    return !load_ready_config(b, x, e);
  };
  CHECK(refused([](J &p) { p["pages"].push_back(J{{"path", "/stocks/"}}); }));             // twice = two GETs a run
  CHECK(refused([](J &p) { p["base_url"] = "https://example.invalid/stocks"; }));             // a path in the base
  CHECK(refused([](J &p) { p["base_url"] = "ftp://example.invalid"; }));
  CHECK(refused([](J &p) { p["pages"][0]["path"] = "/stocks/../etc"; }));
  CHECK(refused([](J &p) { p["pages"][0]["path"] = "/stocks/?a=$(id)"; }));
  CHECK(refused([](J &p) { p["accept"] = "text/html\r\nX-Evil: 1"; }));
  CHECK(refused([](J &p) { p["timeout_sec"] = 600; }));
  CHECK(refused([](J &p) { p["page"] = J::array(); }));                                   // a typo
  // the job runs the check in its 09:00 run only
  J jobs;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/jobs.json", jobs));
  for(const J &x : jobs["jobs"])
    if(x.value("name", "") == "premarket_ready") {
      CHECK_EQ(x.value("fail_alert_after", 0), 1);   // A448: a check that could not run at all says so the same morning
      CHECK(x["command"] == J::array({"osa_prod/automate/osa_ready_policy.py", "--site-at", "09:00"}));   // A497: through the rules script
      CHECK(!x["enabled"].get<bool>());
    }
}

TEST(site_page_stamp_and_trading_time) {
  Ts t = 0;
  std::string text;
  CHECK_EQ(site_page_stamp(stamp_page("Friday, December 11, 2026 8:45:00 AM EST"), t, &text), 1);
  CHECK_EQ(t, T(8, 45));
  CHECK_EQ(text, std::string("Friday, December 11, 2026 8:45:00 AM EST"));
  CHECK_EQ(site_page_stamp(stamp_page("Friday, December 11, 2026 12:05:09 PM EST"), t), 1);
  CHECK_EQ(t, T(12, 5) + 9);
  CHECK_EQ(site_page_stamp("<p class=\"osa-update-time\">Unknown</p>", t), -1);
  CHECK_EQ(site_page_stamp("<html>no stamp</html>", t), 0);
  // in trading-day time only: Friday 21:30 to Monday 09:00 is 2 h 30 + 9 h; a weekend alone is 0
  CHECK_EQ(trading_seconds(T(21, 30), on_day(2026, 12, 14, 9, 0)), 11LL * 3600 + 1800);
  CHECK_EQ(trading_seconds(on_day(2026, 12, 12, 1, 0), on_day(2026, 12, 13, 23, 0)), 0LL);
  CHECK_EQ(trading_seconds(T(9, 0), T(8, 0)), 0LL);
}

TEST(site_page_rows_pass_fail_stale_weekend) {
  SitePagesConfig c;
  SitePage plain{"/stocks/", 0, false}, st{"/stocks/sip/status.php", 60, true};
  auto got = [](int http, const std::string &body = "<html>ok</html>") {
    SiteGet g;
    g.ran = true;
    g.exit = 0;
    g.http = http;
    g.body = body;
    return g;
  };
  ReadyRow r = site_page_row(plain, "https://site.invalid/stocks/", got(200), T(9, 0), c);
  CHECK_EQ(r.status, std::string("PASS"));
  CHECK_EQ(r.check, 14);
  CHECK_EQ(r.scope, std::string("site"));
  r = site_page_row(plain, "https://site.invalid/stocks/", got(406, "Not Acceptable"), T(9, 0), c);
  CHECK_EQ(r.status, std::string("FAIL"));
  CHECK(r.reason.find("HTTP 406") != std::string::npos && r.reason.find("accept") != std::string::npos);
  CHECK(!r.blocks());   // the website is an output: its FAIL never holds the PROD core
  CHECK_EQ(site_page_row(plain, "u", got(500), T(9, 0), c).status, std::string("FAIL"));
  CHECK_EQ(site_page_row(plain, "u", got(301), T(9, 0), c).status, std::string("FAIL"));
  SiteGet to;
  to.ran = true;
  to.exit = 28;
  to.why = "timed out after 20 s";
  r = site_page_row(plain, "u", to, T(9, 0), c);
  CHECK_EQ(r.status, std::string("FAIL"));
  CHECK(r.reason.find("timed out") != std::string::npos);
  // fresh / stale stamps on a trading day (Friday 12/11 09:00)
  CHECK_EQ(site_page_row(st, "u", got(200, stamp_page("Friday, December 11, 2026 8:45:00 AM EST")), T(9, 0), c).status, std::string("PASS"));
  r = site_page_row(st, "u", got(200, stamp_page("Friday, December 11, 2026 6:15:00 AM EST")), T(9, 0), c);
  CHECK_EQ(r.status, std::string("WARN"));
  CHECK(r.reason.find("stale") != std::string::npos);
  CHECK_EQ(site_page_row(st, "u", got(200, stamp_page("Unknown")), T(9, 0), c).status, std::string("WARN"));
  CHECK_EQ(site_page_row(st, "u", got(200, "<html>no stamp</html>"), T(9, 0), c).status, std::string("WARN"));
  // the page's own warning box
  std::string box = "<div class=\"osa-msg osa-msg-warning\" role=\"alert\">\n  <strong>Behind schedule</strong>";
  r = site_page_row(st, "u", got(200, stamp_page("Friday, December 11, 2026 8:45:00 AM EST", box)), T(9, 0), c);
  CHECK_EQ(r.status, std::string("WARN"));
  CHECK(r.reason.find("Behind schedule") != std::string::npos);
  // Saturday 12/12: the newest stamp is Friday's evening, the page warns: not judged on a non-trading day
  Ts sat = on_day(2026, 12, 12, 9, 0);
  r = site_page_row(st, "u", got(200, stamp_page("Friday, December 11, 2026 8:00:00 PM EST", box)), sat, c);
  CHECK_EQ(r.status, std::string("PASS"));
  CHECK(r.reason.find("not a trading day") != std::string::npos);
  // Monday 09:00 after a Friday 20:00 stamp: 1 h + 9 h of trading-day time, stale for 60 min, fine for 900
  Ts mon = on_day(2026, 12, 14, 9, 0);
  CHECK_EQ(site_page_row(st, "u", got(200, stamp_page("Friday, December 11, 2026 8:00:00 PM EST")), mon, c).status, std::string("WARN"));
  SitePage fam{"/stocks/fam/status.php", 900, false};
  CHECK_EQ(site_page_row(fam, "u", got(200, stamp_page("Friday, December 11, 2026 9:45:00 PM EST")), mon, c).status, std::string("PASS"));
  // a non-200 is a FAIL on a weekend too
  CHECK_EQ(site_page_row(plain, "u", got(500), sat, c).status, std::string("FAIL"));
}

TEST(site_pages_in_the_run_with_a_stub_curl) {
  Root r("site_pages");
  std::string sd = r.base + "/curl";
  fs::create_directories(sd);
  ReadyOptions o = r.opts(T(9, 0));
  o.curl_bin = stub_curl(sd);
  r.ready_config([](J &j) {
    j["site_pages"]["base_url"] = "http://site.invalid";
    j["site_pages"]["pages"] = J::array({J{{"path", "/stocks/"}}, J{{"path", "/stocks/sip/status.php"}, {"max_age_min", 60}, {"site_msgs", true}},
                                         J{{"path", "/stocks/tam/"}}, J{{"path", "/stocks/fam/"}}, J{{"path", "/stocks/models/sip.php"}}});
  });
  answer(sd, "/stocks/", "200");
  answer(sd, "/stocks/sip/status.php", "200", stamp_page("Friday, December 11, 2026 7:30:00 AM EST"));
  answer(sd, "/stocks/tam/", "500", "Internal Server Error");
  answer(sd, "/stocks/fam/", "404", "Not Found");
  answer(sd, "/stocks/models/sip.php", "exit28");
  // no --site / --site-at: SKIP, curl never runs
  J run = run_ready(o);
  CHECK_EQ(st(run, "site_pages"), std::string("SKIP"));
  CHECK(!fs::exists(sd + "/urls.log"));
  // the 03:30 run of the job (--site-at 09:00): SKIP
  o.site_at = 9 * 60;
  o.now = T(3, 30);
  r.manager(o.now);
  run = run_ready(o);
  CHECK_EQ(st(run, "site_pages"), std::string("SKIP"));
  CHECK(!fs::exists(sd + "/urls.log"));
  // the 09:00 run: one GET per page
  o.now = T(9, 0);
  r.manager(o.now);
  run = run_ready(o);
  CHECK_EQ(st(run, "site_pages"), std::string("(no row)"));
  CHECK_EQ(st(run, "site_page:/stocks/"), std::string("PASS"));
  CHECK_EQ(st(run, "site_page:/stocks/sip/status.php"), std::string("WARN"));   // 90 min old, limit 60
  CHECK_EQ(st(run, "site_page:/stocks/tam/"), std::string("FAIL"));
  CHECK_EQ(st(run, "site_page:/stocks/fam/"), std::string("FAIL"));
  CHECK_EQ(st(run, "site_page:/stocks/models/sip.php"), std::string("FAIL"));
  CHECK(row(run, "site_page:/stocks/models/sip.php")["reason"].get<std::string>().find("timed out") != std::string::npos);
  CHECK(!run["blocks_prod"].get<bool>());   // the site's FAILs hold nothing
  CHECK_EQ(run["verdict"].get<std::string>(), std::string("FAIL"));
  std::string urls;
  read_text(sd + "/urls.log", urls);
  CHECK_EQ(urls, std::string("http://site.invalid/stocks/\nhttp://site.invalid/stocks/sip/status.php\nhttp://site.invalid/stocks/tam/\n"
                             "http://site.invalid/stocks/fam/\nhttp://site.invalid/stocks/models/sip.php\n"));
  // the request: -q first (no .curlrc), browser-like headers, no redirect followed, the 20 s limit
  std::string argv;
  read_text(sd + "/argv.log", argv);
  CHECK_EQ(argv.substr(0, 3), std::string("-q\n"));
  CHECK(argv.find("\nAccept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8\n") != std::string::npos);
  CHECK(argv.find("\nAccept-Language: en-US,en;q=0.9\n") != std::string::npos);
  CHECK(argv.find("\n--user-agent\nMozilla/5.0 ") != std::string::npos);
  CHECK(argv.find("\n--max-time\n20\n") != std::string::npos);
  CHECK(argv.find("\n--max-redirs\n0\n") != std::string::npos);
  // a run later in the window does it again (each run GETs once per page); after 09:30 the job's run would not
  fs::remove(sd + "/urls.log");
  o.now = T(9, 45);
  r.manager(o.now);
  CHECK_EQ(st(run_ready(o), "site_pages"), std::string("SKIP"));
  CHECK(!fs::exists(sd + "/urls.log"));
  // --site by hand: any time, here Saturday (weekend: the old stamp is not judged)
  o.site_at = -1;
  o.site_live = true;
  o.only = {"site_pages"};
  o.now = on_day(2026, 12, 12, 11, 0);
  answer(sd, "/stocks/tam/", "200");
  answer(sd, "/stocks/fam/", "200");
  answer(sd, "/stocks/models/sip.php", "200");
  run = run_ready(o);
  CHECK_EQ(run["counts"]["fail"].get<int>(), 0);
  CHECK_EQ(run["counts"]["warn"].get<int>(), 0);
  CHECK_EQ(st(run, "site_page:/stocks/sip/status.php"), std::string("PASS"));
  read_text(sd + "/urls.log", urls);
  CHECK_EQ(std::count(urls.begin(), urls.end(), '\n'), 5L);
}

TEST(site_get_kills_a_hung_curl) {
  std::string sd = osa_test::scratch("ready_site_hang");
  std::string curl = stub_curl(sd);
  answer(sd, "/stocks/", "sleep");
  SitePagesConfig c;
  c.timeout_sec = 1;
  auto t0 = std::chrono::steady_clock::now();
  SiteGet g = site_get(curl, "http://site.invalid/stocks/", c);
  double sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  CHECK(g.timed_out);
  CHECK(sec < 10);
  CHECK_EQ(site_page_row(SitePage{"/stocks/", 0, false}, "http://site.invalid/stocks/", g, T(9, 0), c).status, std::string("FAIL"));
  // a missing curl is a FAIL that says so
  SiteGet none = site_get(sd + "/no_such_curl", "http://site.invalid/stocks/", c);
  CHECK(!none.ran);
  CHECK(none.why.find("not found") != std::string::npos);
  // the body and code come back apart
  answer(sd, "/stocks/sip/", "200", "<html>line one\nline two</html>");
  SiteGet ok = site_get(curl, "http://site.invalid/stocks/sip/", c);
  CHECK(ok.ran && ok.exit == 0 && ok.http == 200);
  CHECK_EQ(ok.body, std::string("<html>line one\nline two</html>"));
}

// check 16: today's feed probe file. PASS (0 FAIL, after 03:30); before 03:40 a missing or failed probe is a WARN; at
// 09:00 it is a FAIL; held, too early or WARN rows; SKIP while the old OSA owns the feeds and on a non-trading day
TEST(feed_probe_check_three_states) {
  std::string prod_root = osa_test::scratch("ready_probe");
  ReadyConfig cfg;
  cal::Date d{2026, 12, 15};   // a Tuesday
  Ts t0330 = cal::from_et(d, 3 * 60 + 30), t0341 = cal::from_et(d, 3 * 60 + 41), t0900 = cal::from_et(d, 9 * 60);
  std::string f = prod_root + "/var/ready/feed_probe_2026-12-15.json";
  auto probe = [&](Ts ts, int fail, int warn, bool held = false) {
    J rows = J::array();
    if(fail) rows.push_back(J{{"feed", "alpaca_sip"}, {"status", "FAIL"}});
    if(warn) rows.push_back(J{{"feed", "yfinance"}, {"status", "WARN"}});
    fs::create_directories(prod_root + "/var/ready");
    atomic_write(f, J{{"schema", "feed_probe/1"}, {"day", "2026-12-15"}, {"run", "0340"}, {"ts", ts}, {"held", held},
                      {"held_reason", held ? "old_osa owns the feeds" : ""}, {"verdict", fail ? "FAIL" : warn ? "WARN" : "PASS"},
                      {"counts", J{{"pass", 20}, {"warn", warn}, {"fail", fail}, {"skip", 1}, {"service_fail", 0}}}, {"rows", rows}}
                        .dump());
  };
  // missing: WARN in the 03:30 run, FAIL at 09:00
  ReadyRow r = feed_probe_row(prod_root, t0330, "osa", true, cfg);
  CHECK_EQ(r.status, std::string("WARN"));
  CHECK_EQ(r.check, 16);
  r = feed_probe_row(prod_root, t0900, "osa", false, cfg);
  CHECK_EQ(r.status, std::string("FAIL"));
  CHECK(r.reason.find("job feed_probe is OFF") != std::string::npos);
  CHECK(!r.blocks());   // A284: a FAIL row alerts, it never blocks
  // a clean 03:40 run: PASS
  probe(t0341, 0, 0);
  CHECK_EQ(feed_probe_row(prod_root, t0900, "osa", true, cfg).status, std::string("PASS"));
  // WARN rows only: WARN
  probe(t0341, 0, 1);
  r = feed_probe_row(prod_root, t0900, "osa", true, cfg);
  CHECK_EQ(r.status, std::string("WARN"));
  CHECK(r.reason.find("yfinance") != std::string::npos);
  // a FAIL: FAIL at 09:00, WARN in a run before 03:40
  probe(t0341, 1, 0);
  r = feed_probe_row(prod_root, t0900, "osa", true, cfg);
  CHECK_EQ(r.status, std::string("FAIL"));
  CHECK(r.reason.find("alpaca_sip") != std::string::npos);
  probe(t0330 + 60, 1, 0);
  CHECK_EQ(feed_probe_row(prod_root, t0330 + 120, "osa", true, cfg).status, std::string("WARN"));
  // a run before 03:30 is not today's probe
  probe(cal::from_et(d, 3 * 60), 0, 0);
  CHECK_EQ(feed_probe_row(prod_root, t0900, "osa", true, cfg).status, std::string("FAIL"));
  // held: not a probe
  probe(t0341, 0, 0, true);
  r = feed_probe_row(prod_root, t0900, "osa", true, cfg);
  CHECK_EQ(r.status, std::string("FAIL"));
  CHECK(r.reason.find("held") != std::string::npos);
  // the old OSA owns the feeds; a Saturday
  CHECK_EQ(feed_probe_row(prod_root, t0900, "old_osa", false, cfg).status, std::string("SKIP"));
  CHECK_EQ(feed_probe_row(prod_root, cal::from_et(cal::Date{2026, 12, 19}, 9 * 60), "osa", true, cfg).status, std::string("SKIP"));
  // the config keys load, and a due time before the start is refused
  ReadyConfig c2;
  std::vector<std::string> errs;
  CHECK(load_ready_config(J{{"schema", "ready_config/1"}, {"feed_probe_after", "03:15"}, {"feed_probe_due", "03:50"}}, c2, errs));
  CHECK_EQ(c2.feed_probe_due, 3 * 60 + 50);
  errs.clear();
  CHECK(!load_ready_config(J{{"schema", "ready_config/1"}, {"feed_probe_after", "04:00"}, {"feed_probe_due", "03:40"}}, c2, errs));
}

// A230: the economic calendar (one free source, no keyless fallback in the code) is alert only: its failed or stale
// status and its feed probe FAIL are WARNs that do not block; any other FAIL still does. No network: files only.
TEST(calendar_is_alert_only_and_does_not_block) {
  ReadyConfig cfg;
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/etc/ready.json", j);
  std::vector<std::string> errs;
  CHECK(load_ready_config(j, cfg, errs));
  CHECK(cfg.services["calendar"].alert_only);
  CHECK(!cfg.services["news"].alert_only);
  std::set<std::string> paid{"finviz"};
  cal::Date d{2026, 12, 15};
  Ts t0900 = cal::from_et(d, 9 * 60);
  // the live case: the 05:45 run failed (the economic endpoint timed out), last good 18:45 the day before
  J st = svc(cal::et_iso(cal::from_et(d, 5 * 60 + 45)), false, false, "finnhub", false);
  st["last_error"] = "finnhub: finnhub_economic: failed";
  ReadyRow r = service_status_row("calendar", st, t0900, cfg, paid);
  CHECK_EQ(r.status, std::string("WARN"));
  CHECK(!r.blocks());
  CHECK(r.reason.find("alert only") != std::string::npos);
  CHECK(r.reason.find("finnhub_economic") != std::string::npos);
  // stale too: a WARN
  CHECK_EQ(service_status_row("calendar", svc(cal::et_iso(t0900 - 20 * 3600), false, false, "finnhub"), t0900, cfg, paid).status, std::string("WARN"));
  // the same file for another service is still a FAIL
  CHECK_EQ(service_status_row("screener", st, t0900, cfg, paid).status, std::string("FAIL"));
  // a bad alert_only value is refused
  J bad = j;
  bad["services"]["calendar"]["alert_only"] = "yes";
  ReadyConfig c2;
  std::vector<std::string> e2;
  load_ready_config(bad, c2, e2);
  CHECK(!e2.empty());
  // the feed probe: a calendar-only FAIL row and chain are a WARN; with another FAIL it is still a FAIL
  std::string prod_root = osa_test::scratch("ready_cal_alert_only");
  std::string f = prod_root + "/var/ready/feed_probe_2026-12-15.json";
  auto probe = [&](bool other_fail) {
    J rows = J::array({J{{"feed", "calendar_finnhub"}, {"status", "FAIL"}, {"covers", J::array({"calendar:finnhub"})}}});
    J services = J{{"calendar", J{{"level", "FAIL"}}}, {"news", J{{"level", "PASS"}}}};
    if(other_fail) {
      rows.push_back(J{{"feed", "alpaca_sip"}, {"status", "FAIL"}, {"covers", J::array({"quotes:alpaca_sip"})}});
      services["quotes"] = J{{"level", "FAIL"}};
    }
    fs::create_directories(prod_root + "/var/ready");
    atomic_write(f, J{{"schema", "feed_probe/1"}, {"day", "2026-12-15"}, {"run", "0855"}, {"ts", cal::from_et(d, 8 * 60 + 55)}, {"held", false},
                      {"verdict", "FAIL"}, {"counts", J{{"pass", 20}, {"warn", 0}, {"fail", other_fail ? 2 : 1}, {"skip", 1}, {"service_fail", other_fail ? 2 : 1}}},
                      {"rows", rows}, {"services", services}}
                        .dump());
  };
  probe(false);
  r = feed_probe_row(prod_root, t0900, "osa", true, cfg);
  CHECK_EQ(r.status, std::string("WARN"));
  CHECK(!r.blocks());
  CHECK(r.reason.find("alert only (does not block): calendar_finnhub, chain calendar") != std::string::npos);
  probe(true);
  r = feed_probe_row(prod_root, t0900, "osa", true, cfg);
  CHECK_EQ(r.status, std::string("FAIL"));
  CHECK(r.reason.find("1 FAIL: alpaca_sip, chain quotes") != std::string::npos);
  CHECK(r.reason.find("calendar_finnhub") != std::string::npos);   // named, under alert only
}

TEST_MAIN()
