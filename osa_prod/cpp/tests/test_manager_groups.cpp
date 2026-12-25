// SPDX-License-Identifier: GPL-3.0-or-later
// A210: the manager in two groups (osa manager --group rules|ai) on one data root. The rules manager runs the rules
// cores, the hold rules cores, the jobs, the ready marker and the day-end scoring; the ai manager runs the AI cores
// only. Their core sets are disjoint and together equal the all manager's; each core's files are written by one of
// them, with the same journals as the all manager; the shared files (day_symbols, hold_symbols) are split by group.
// (The process plumbing, locks and stop are in test_manager_groups_cli.sh.)
#include <chrono>
#include <fstream>
#include <thread>

#include "json_get.h"
#include "scenario.h"
#include "sip_manager.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

static const char *HDR = "Ticker,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Day_Trade_Score,Direction\n";

namespace {
// test_manager.cpp's world: rules core a (open_momentum on osa core x), plus an AI core b (ai_trader, stub backend), a
// rules hold core tam (tam_public) and an AI hold core tamai (tam_ai, stub backend)
struct World {
  std::string osa, prod_root;
  explicit World(const std::string &n) : osa(osa_test::scratch(n + "_osa")), prod_root(osa_test::scratch(n + "_prod_root")) {
    fs::create_directories(osa + "/cores/x/screeners/sip/reports");
    fs::create_directories(osa + "/var/osa_sip/cache/bars1m/2026-12-11");
    J j;
    read_json(std::string(OSA_BUILD_REPO) + "/cores/open_momentum/core.json", j);
    j["name"] = "a";
    j["osa_core"] = "x";
    put_core("a", j);
    read_json(std::string(OSA_BUILD_REPO) + "/cores/ai_trader/core.json", j);
    j["name"] = "b";
    j["osa_core"] = "x";
    j["enabled"] = true;
    j["ai"]["backend"] = "stub";
    put_core("b", j);
    read_json(std::string(OSA_BUILD_REPO) + "/cores/tam_public/core.json", j);
    j["name"] = "tam";
    put_core("tam", j);
    read_json(std::string(OSA_BUILD_REPO) + "/cores/tam_ai/core.json", j);
    j["name"] = "tamai";
    j["enabled"] = true;
    j["ai"]["backend"] = "stub";
    j["ai"]["memory"] = false;
    put_core("tamai", j);
    plan(std::string(HDR) + "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\n");
    J a = J::array(), b = J::array();
    for(int m = 9 * 60 + 30; m < 16 * 60; m++) {
      double p = m < 10 * 60 + 30 ? 10.0 : m == 10 * 60 + 30 ? 11.05 : 10.5;
      Ts t = cal::from_et(scen::day(), m);
      char iso[32];
      time_t tt = t;
      strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%SZ", gmtime(&tt));
      a.push_back(J{{"t", iso}, {"o", p}, {"h", p}, {"l", p}, {"c", p}, {"v", 100}});
      b.push_back(J{{"t", iso}, {"o", 5.0}, {"h", 5.0}, {"l", 5.0}, {"c", 5.0}, {"v", 100}});
    }
    std::ofstream(osa + "/var/osa_sip/cache/bars1m/2026-12-11/AAA.json") << a.dump();
    std::ofstream(osa + "/var/osa_sip/cache/bars1m/2026-12-11/BBB.json") << b.dump();
  }
  void put_core(const std::string &name, const J &j) {
    fs::create_directories(prod_root + "/cores/" + name);
    std::ofstream(prod_root + "/cores/" + name + "/core.json") << j.dump(2);
  }
  void plan(const std::string &text) { std::ofstream(osa + "/cores/x/screeners/sip/reports/sip_daytrade_top10.csv") << text; }
  ManagerOptions opts(ManagerGroup g = ManagerGroup::All) const {
    ManagerOptions o;
    o.group = g;
    o.prod_data = prod_root;
    o.osa_data = osa;
    o.repo = OSA_BUILD_REPO;
    o.run_jobs = false;
    return o;
  }
  std::string text(const std::string &rel) const {
    std::string t;
    read_text(prod_root + "/" + rel, t);
    return t;
  }
};

void cycle_at(SipManager &m, World &w, int mm, const cal::Date &day = scen::day()) {
  if(mm == 10 * 60) w.plan(std::string(HDR) + "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\nBBB,5.00,,4.80,5.60,5.60,3,60,Bullish\n");
  m.cycle(cal::from_et(day, mm) + 30);
}

std::set<std::string> keys(const J &o) {
  std::set<std::string> s;
  if(o.is_object())
    for(auto it = o.begin(); it != o.end(); ++it) s.insert(it.key());
  return s;
}

int lines_of(const std::string &path) { return static_cast<int>(read_jsonl(path).size()); }
}  // namespace

TEST(groups_names_parse) {
  ManagerGroup g = ManagerGroup::All;
  CHECK(parse_manager_group("rules", g) && g == ManagerGroup::Rules);
  CHECK(parse_manager_group("ai", g) && g == ManagerGroup::Ai);
  CHECK(parse_manager_group("all", g) && g == ManagerGroup::All);
  CHECK(!parse_manager_group("jobs", g));
  CHECK_EQ(std::string(manager_group_name(ManagerGroup::Rules)), std::string("rules"));
  CHECK_EQ(day_symbols_path("/d"), std::string("/d/var/cores/day_symbols.json"));
  CHECK_EQ(day_symbols_path("/d", "_ai"), std::string("/d/var/cores/day_symbols_ai.json"));
  CHECK_EQ(hold_symbols_path("/d", "_ai"), std::string("/d/var/hold/hold_symbols_ai.json"));
}

// items 1, 5, 9, 10 and 11 of the design: the cores split, the union equals all, the journals equal all's, each
// core's config journal and status written once, the symbols files split
TEST(groups_split_the_cores) {
  World one("grp_all"), two("grp_split");
  {
    SipManager all(one.opts());
    for(int mm = 4 * 60; mm <= 20 * 60 + 5; mm++) cycle_at(all, one, mm);
    J st = all.status(cal::from_et(scen::day(), 20 * 60 + 5));
    CHECK(!st.contains("group"));   // the all manager's file is the file of before
    CHECK(keys(st["cores"]) == (std::set<std::string>{"a", "b"}));
    CHECK(keys(st["hold"]) == (std::set<std::string>{"tam", "tamai"}));
  }
  J rs, as;
  {
    SipManager rules(two.opts(ManagerGroup::Rules)), ai(two.opts(ManagerGroup::Ai));
    for(int mm = 4 * 60; mm <= 20 * 60 + 5; mm++) {
      cycle_at(rules, two, mm);
      cycle_at(ai, two, mm);
    }
    Ts t = cal::from_et(scen::day(), 20 * 60 + 5);
    rs = rules.status(t);
    as = ai.status(t);
  }
  CHECK_EQ(rs.value("group", ""), std::string("rules"));
  CHECK_EQ(as.value("group", ""), std::string("ai"));
  CHECK(keys(rs["cores"]) == (std::set<std::string>{"a"}));
  CHECK(keys(as["cores"]) == (std::set<std::string>{"b"}));
  CHECK(keys(rs["hold"]) == (std::set<std::string>{"tam"}));
  CHECK(keys(as["hold"]) == (std::set<std::string>{"tamai"}));
  CHECK(rs["health"].contains("jobs"));
  CHECK(!as["health"].contains("jobs"));   // the jobs are the rules manager's
  // the same day as the all manager, core by core
  for(const char *c : {"a", "b"}) {
    std::string rel = std::string("cores/") + c + "/2026-12-11/journal.jsonl";
    CHECK(!one.text(rel).empty());
    CHECK(scen::fills(one.prod_root + "/cores/" + c + "/2026-12-11") == scen::fills(two.prod_root + "/cores/" + c + "/2026-12-11"));
    CHECK(one.text(std::string("cores/") + c + "/2026-12-11/summary.json") == two.text(std::string("cores/") + c + "/2026-12-11/summary.json"));
  }
  // each core's config journal: one "started" line, written by its own manager only (as the all manager's)
  for(const char *c : {"a", "b", "tam", "tamai"}) {
    CHECK_EQ(lines_of(two.prod_root + "/cores/" + c + "/var/config_journal.jsonl"), 1);
    CHECK_EQ(lines_of(one.prod_root + "/cores/" + c + "/var/config_journal.jsonl"), 1);
    CHECK(fs::exists(two.prod_root + "/cores/" + c + "/var/status.json"));
  }
  // the symbols files: the all manager writes only the files of before; the ai manager its own
  CHECK(fs::exists(day_symbols_path(one.prod_root)) && !fs::exists(day_symbols_path(one.prod_root, "_ai")));
  CHECK(fs::exists(hold_symbols_path(one.prod_root)) && !fs::exists(hold_symbols_path(one.prod_root, "_ai")));
  CHECK(fs::exists(day_symbols_path(two.prod_root, "_ai")));
  CHECK(fs::exists(hold_symbols_path(two.prod_root, "_ai")));
  J dj;
  CHECK(read_json(day_symbols_path(two.prod_root), dj) && keys(dj["cores"]) == (std::set<std::string>{"a"}));
  CHECK(read_json(day_symbols_path(two.prod_root, "_ai"), dj) && keys(dj["cores"]) == (std::set<std::string>{"b"}));
  CHECK(read_json(hold_symbols_path(two.prod_root), dj) && keys(dj["cores"]) == (std::set<std::string>{"tam"}));
  CHECK(read_json(hold_symbols_path(two.prod_root, "_ai"), dj) && keys(dj["cores"]) == (std::set<std::string>{"tamai"}));
  // the ready marker and the day-end scoring: the rules manager's (as the all manager's)
  CHECK(one.text("var/ready/full_virtual_session.ok").rfind("2026-12-11", 0) == 0);
  CHECK(one.text("var/ready/full_virtual_session.ok") == two.text("var/ready/full_virtual_session.ok"));
  CHECK(fs::exists(two.prod_root + "/reports") == fs::exists(one.prod_root + "/reports"));
}

// item 7: the rules manager waits for the AI core's day (its summary.json on disk) before it writes the marker and
// scores the day (or scores at 20:30 in any case)
TEST(groups_ready_marker_waits_for_the_ai_core) {
  World w("grp_marker");
  SipManager rules(w.opts(ManagerGroup::Rules)), ai(w.opts(ManagerGroup::Ai));
  for(int mm = 4 * 60; mm <= 12 * 60; mm++) cycle_at(ai, w, mm);
  for(int mm = 4 * 60; mm <= 20 * 60 + 10; mm++) cycle_at(rules, w, mm);
  CHECK(fs::exists(w.prod_root + "/cores/a/2026-12-11/summary.json"));
  CHECK(!fs::exists(w.prod_root + "/cores/b/2026-12-11/summary.json"));
  CHECK(!fs::exists(w.prod_root + "/var/ready/full_virtual_session.ok"));   // b has not finished
  bool scored = fs::exists(w.prod_root + "/reports");
  CHECK(!scored);
  for(int mm = 12 * 60 + 1; mm <= 20 * 60 + 5; mm++) cycle_at(ai, w, mm);
  CHECK(fs::exists(w.prod_root + "/cores/b/2026-12-11/summary.json"));
  CHECK(!fs::exists(w.prod_root + "/var/ready/full_virtual_session.ok"));   // the ai manager never writes it
  cycle_at(rules, w, 20 * 60 + 11);
  std::string marker = w.text("var/ready/full_virtual_session.ok");
  CHECK(marker.rfind("2026-12-11", 0) == 0);
  CHECK(marker.find(" a") != std::string::npos && marker.find(" b") != std::string::npos);
}

// item 8: a core whose model moves across the groups in the day stays with the manager its day started in (the
// config_start record); the next day the other manager runs it
TEST(groups_cross_group_model_switch_keeps_the_day) {
  World w("grp_switch");
  SipManager rules(w.opts(ManagerGroup::Rules)), ai(w.opts(ManagerGroup::Ai));
  auto both = [&](int mm, const cal::Date &d) {
    cycle_at(rules, w, mm, d);
    cycle_at(ai, w, mm, d);
  };
  for(int mm = 4 * 60; mm <= 11 * 60; mm++) both(mm, scen::day());
  CHECK(ai.days().count("b") && !rules.days().count("b"));
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/open_momentum/core.json", j);   // b becomes a rules core
  j["name"] = "b";
  j["osa_core"] = "x";
  w.put_core("b", j);
  for(int mm = 11 * 60 + 1; mm <= 11 * 60 + 10; mm++) both(mm, scen::day());
  CHECK(ai.days().count("b") && !rules.days().count("b"));
  // the change was logged once, by the manager that owns the day
  int updated = 0;
  for(const J &r : read_jsonl(w.prod_root + "/cores/b/var/config_journal.jsonl")) updated += r.value("action", "") == "updated";
  CHECK_EQ(updated, 1);
  // Monday 12/14: a rules core from its first minute
  cal::Date mon{2026, 12, 14};
  both(4 * 60 + 1, mon);
  CHECK(rules.days().count("b") && rules.days().at("b")->day == mon);
  CHECK(!(ai.days().count("b") && ai.days().at("b")->day == mon));
}

// item 6: the ai manager runs no job, even with run_jobs on; the rules manager runs them
TEST(groups_ai_manager_runs_no_jobs) {
  World w("grp_jobs");
  fs::create_directories(w.prod_root + "/etc");
  std::string touched = w.prod_root + "/touched";
  std::ofstream(w.prod_root + "/etc/jobs.json") << J{{"jobs", J::array({J{{"name", "touch"}, {"command", J::array({"touch", touched})}, {"days", "daily"},
                                                                     {"every_min", 1}, {"from", "09:00"}, {"to", "16:00"}, {"timeout_sec", 60}}})}}.dump();
  ManagerOptions ao = w.opts(ManagerGroup::Ai);
  ao.run_jobs = true;
  {
    SipManager ai(ao);
    for(int mm = 9 * 60 + 58; mm <= 10 * 60 + 3; mm++) cycle_at(ai, w, mm);
    std::this_thread::sleep_for(std::chrono::milliseconds(500));
    CHECK(!fs::exists(touched));
    CHECK(!ai.status(cal::from_et(scen::day(), 10 * 60 + 3))["health"].contains("jobs"));
  }
  ManagerOptions ro = w.opts(ManagerGroup::Rules);
  ro.run_jobs = true;
  SipManager rules(ro);
  for(int mm = 9 * 60 + 58; mm <= 10 * 60 + 3; mm++) cycle_at(rules, w, mm);
  for(int i = 0; i < 50 && !fs::exists(touched); i++) std::this_thread::sleep_for(std::chrono::milliseconds(100));
  CHECK(fs::exists(touched));
}

// alerts of the ai manager carry its own source
TEST(groups_ai_alerts_name_their_source) {
  World w("grp_alerts");
  fs::create_directories(w.prod_root + "/etc");
  std::ofstream(w.prod_root + "/etc/macro_calendar.json") << "not json";   // a refused calendar: one alert per day start
  SipManager ai(w.opts(ManagerGroup::Ai));
  cycle_at(ai, w, 4 * 60 + 1);
  bool seen = false, other = false;
  for(const J &r : read_jsonl(w.prod_root + "/var/alerts.jsonl")) {
    if(r.value("source", "") == "osa_manager_ai") seen = true;
    else other = true;
  }
  CHECK(seen);
  CHECK(!other);
}

// A223: in the one (all) manager, as live runs it, the AI hold core's AI CLI call never holds the loop: a hang, a
// failure (exit 1), bad JSON and a malformed hold_plan/1 leave the rules cores (the SIP core a, the hold core tam)
// exactly as beside a stub AI hold core: the same fills and summary for a, the same hold book and journal for tam,
// and no cycle waits. The AI CLI is a fake on PATH (nothing real is called). A246: each fake does its part only once
// the test creates its go file, after a poll showed the cycle returned with the call still running: a cycle that
// waited on the AI CLI would never return, so the test does not depend on how fast the machine is (a 2 s bound on the
// slowest cycle failed once under load).
TEST(groups_hold_ai_claude_failures_never_change_the_rules_cores) {
  World base("grp_aih_base");
  {
    SipManager m(base.opts());
    for(int mm = 4 * 60; mm <= 20 * 60 + 5; mm++) cycle_at(m, base, mm);
  }
  std::string bin = osa_test::scratch("grp_aih_bin");
  std::string old_path = std::getenv("PATH") ? std::getenv("PATH") : "";
  ::setenv("PATH", (bin + ":" + old_path).c_str(), 1);
  ::setenv("OSA_AI_CLI", "ai_cli", 1);   // the fake on PATH
  struct Case {
    const char *name, *body, *result;
  };
  const std::string dec = "dec=$(printf '%s' \"$2\" | sed -n 's/.*Write your decision as JSON to \\(.*\\) and nothing else\\./\\1/p')\n";
  for(const Case &c : {Case{"hang", "trap '' TERM\nwhile :; do sleep 1; done\n", "error"}, Case{"exit1", "exit 1\n", "error"},
                       Case{"badjson", "printf 'not json {' > \"$dec\"\n", "error"},
                       Case{"malformed", "printf '%s' '{\"schema\": \"hold_plan/1\", \"plans\": \"none\"}' > \"$dec\"\n", "rejected"},
                       // A469: a stop over the buy price cannot be an order: that entry alone is left out, the answer stands
                       Case{"notanorder", "printf '%s' '{\"schema\": \"hold_plan/1\", \"plans\": [{\"ticker\": \"BBB\", \"buy\": 5.0, \"stop\": 6.0}]}' > \"$dec\"\n",
                            "ok"}}) {
    std::string go = bin + "/go_" + c.name;
    atomic_write(bin + "/ai_cli", std::string("#!/bin/sh\n") + dec + "while [ ! -e '" + go + "' ]; do sleep 0.1; done\n" + c.body);
    fs::permissions(bin + "/ai_cli", fs::perms::owner_all);
    World w(std::string("grp_aih_") + c.name);
    CliModel model("test-model", 300);
    model.set_kill_grace_sec(1);
    double slowest = 0;
    int waiting = 0;   // cycles that returned with the call running and waiting for the go file
    {
      SipManager m(w.opts());
      m.hold().set_ai_model("tamai", &model);
      for(int mm = 4 * 60; mm <= 20 * 60 + 5; mm++) {
        auto t0 = std::chrono::steady_clock::now();
        cycle_at(m, w, mm);
        slowest = std::max(slowest, std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count());
        auto it = m.hold().cores().find("tamai");
        bool running = it != m.hold().cores().end() && it->second->ai_running();
        // the cycle that started the call and one poll after it returned while it waits: now let it go on
        if(running && !fs::exists(go) && ++waiting == 2) std::ofstream(go) << "go\n";
        // a quick fake ends within a moment once let go: let it, so its reply comes before the close (a hang never ends)
        if(std::string(c.name) != "hang" && running && fs::exists(go)) std::this_thread::sleep_for(std::chrono::milliseconds(200));
      }
    }
    CHECK(waiting == 2);   // no cycle waited on the AI CLI: two returned while it could not answer
    // a backstop: a cycle that waited would hold until the go file (never written) or the 300 s limit; wide enough
    // for a loaded machine
    CHECK(slowest < 15.0);
    J open;
    for(const J &r : read_jsonl(w.prod_root + "/cores/tamai/hold/steps.jsonl"))
      if(r.value("type", "") == "open") open = r;
    CHECK(open.is_object() && open["ai"]["result"] == c.result);
    if(std::string(c.name) == "notanorder") CHECK(open["ai"]["left_out"].is_array() && open["ai"]["left_out"].size() == 1);
    if(std::string(c.name) == "hang") CHECK(open["ai"]["why"] == "the AI call was still running at the close: stopped");
    CHECK(scen::fills(w.prod_root + "/cores/a/2026-12-11") == scen::fills(base.prod_root + "/cores/a/2026-12-11"));
    CHECK(!w.text("cores/a/2026-12-11/summary.json").empty());
    CHECK(w.text("cores/a/2026-12-11/summary.json") == base.text("cores/a/2026-12-11/summary.json"));
    CHECK(w.text("cores/tam/hold/book.json") == base.text("cores/tam/hold/book.json"));
    CHECK(w.text("cores/tam/hold/journal.jsonl") == base.text("cores/tam/hold/journal.jsonl"));
    auto steps = [](const World &x) {   // the steps, less the world's own scratch path (in a plans_error)
      std::string t = x.text("cores/tam/hold/steps.jsonl");
      for(size_t i = t.find(x.osa); i != std::string::npos; i = t.find(x.osa)) t.replace(i, x.osa.size(), "OSA");
      return t;
    };
    CHECK(!steps(w).empty() && steps(w) == steps(base));
  }
  ::setenv("PATH", old_path.c_str(), 1);
  ::unsetenv("OSA_AI_CLI");
}

TEST_MAIN()
