// SPDX-License-Identifier: GPL-3.0-or-later
// Core config changes apply on the next model cycle, never by a restart (owner rule, docs/core_settings.md):
// a changed value is used by the next cycle; a bad value is refused, the last good config kept and the error shown
// in the core's status; enable / disable / add / remove apply on the next cycle; every change is journaled.
#include <fstream>

#include "scenario.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

static J om_file() {
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/open_momentum/core.json", j);
  return j;
}
static void put(const std::string &root, const std::string &name, J j) {
  j["name"] = name;
  fs::create_directories(fs::path(root) / "cores" / name);
  std::ofstream(fs::path(root) / "cores" / name / "core.json") << j.dump(2);
}
static void put_text(const std::string &root, const std::string &name, const std::string &text) {
  std::ofstream(fs::path(root) / "cores" / name / "core.json") << text;
}
static const CoreHost::Change *find(const std::vector<CoreHost::Change> &v, const std::string &core) {
  for(const auto &c : v)
    if(c.core == core) return &c;
  return nullptr;
}
static J status(const std::string &root, const std::string &name) {
  J j;
  read_json(root + "/cores/" + name + "/var/status.json", j);
  return j;
}

TEST(value_change_is_used_by_the_next_cycle) {
  std::string root = osa_test::scratch("ch_value");
  put(root, "a", om_file());
  CoreHost h(root);
  auto c1 = h.begin_cycle(scen::at(9, 30), "t");
  CHECK(find(c1, "a") && find(c1, "a")->action == "started");
  CHECK_EQ(h.core("a")->cfg.trade.max_risk_per_trade, 250.0);
  CHECK(h.begin_cycle(scen::at(9, 31), "t").empty());   // nothing changed: nothing to do
  J j = om_file();
  j["settings"]["max_risk_per_trade"] = 100;
  put(root, "a", j);
  auto c2 = h.begin_cycle(scen::at(9, 32), "t");
  const CoreHost::Change *u = find(c2, "a");
  CHECK(u && u->action == "updated");
  CHECK_EQ(h.core("a")->cfg.trade.max_risk_per_trade, 100.0);
  CHECK(u && u->changes.size() == 1);
  if(u && u->changes.size() == 1) {
    CHECK_EQ(u->changes[0]["key"].get<std::string>(), std::string("settings.max_risk_per_trade"));
    CHECK_EQ(u->changes[0]["old"].get<double>(), 250.0);
    CHECK_EQ(u->changes[0]["new"].get<double>(), 100.0);
  }
  auto recs = read_jsonl(root + "/cores/a/var/config_journal.jsonl");
  CHECK_EQ(recs.size(), size_t(2));
  CHECK_EQ(recs.back()["action"].get<std::string>(), std::string("updated"));
  CHECK_EQ(status(root, "a")["config_ok"].get<bool>(), true);
}

TEST(bad_value_keeps_the_last_good_config_and_reports_it) {
  std::string root = osa_test::scratch("ch_bad");
  put(root, "a", om_file());
  CoreHost h(root);
  h.begin_cycle(scen::at(9, 30), "t");
  std::string good;
  read_text(root + "/cores/a/core.json", good);
  J j = om_file();
  j["settings"]["max_risk_per_trade"] = -5;
  put(root, "a", j);
  auto c = h.begin_cycle(scen::at(9, 31), "t");
  const CoreHost::Change *r = find(c, "a");
  CHECK(r && r->action == "refused");
  CHECK(r && r->detail.find("max_risk_per_trade") != std::string::npos);
  CHECK(r && r->detail.find("keeps its last good config") != std::string::npos);
  CHECK_EQ(h.core("a")->cfg.trade.max_risk_per_trade, 250.0);   // still the good one
  CHECK(h.running() == std::vector<std::string>{"a"});            // and still running
  J st = status(root, "a");
  CHECK_EQ(st["config_ok"].get<bool>(), false);
  CHECK(st["config_error"].get<std::string>().find("max_risk_per_trade") != std::string::npos);
  CHECK(h.begin_cycle(scen::at(9, 32), "t").empty());   // the same bad file is not reported every cycle
  put_text(root, "a", "{ not json");
  auto c3 = h.begin_cycle(scen::at(9, 33), "t");
  CHECK(find(c3, "a") && find(c3, "a")->detail.find("not valid JSON") != std::string::npos);
  put_text(root, "a", good);   // put back: no change to apply, the error is cleared
  CHECK(h.begin_cycle(scen::at(9, 34), "t").empty());
  CHECK_EQ(status(root, "a")["config_ok"].get<bool>(), true);
  // a core whose first file is bad never starts
  J k = om_file();
  k["settings"]["no_such_setting"] = 1;
  put(root, "b", k);
  auto c4 = h.begin_cycle(scen::at(9, 35), "t");
  CHECK(find(c4, "b") && find(c4, "b")->action == "refused");
  CHECK(h.running() == std::vector<std::string>{"a"});
}

TEST(enable_disable_add_remove_between_cycles) {
  std::string root = osa_test::scratch("ch_enable");
  put(root, "a", om_file());
  CoreHost h(root);
  h.begin_cycle(scen::at(9, 30), "t");
  J off = om_file();
  off["enabled"] = false;
  put(root, "a", off);
  auto c1 = h.begin_cycle(scen::at(9, 31), "t");
  CHECK(find(c1, "a") && find(c1, "a")->action == "stopped" && find(c1, "a")->detail == "disabled");
  CHECK(h.running().empty());
  CHECK_EQ(status(root, "a")["running"].get<bool>(), false);
  put(root, "a", om_file());
  auto c2 = h.begin_cycle(scen::at(9, 32), "t");
  CHECK(find(c2, "a") && find(c2, "a")->action == "started");
  CHECK(h.running() == std::vector<std::string>{"a"});
  put(root, "b", om_file());   // a new core: started on the next cycle
  auto c3 = h.begin_cycle(scen::at(9, 33), "t");
  CHECK(find(c3, "b") && find(c3, "b")->action == "started");
  fs::remove_all(fs::path(root) / "cores" / "b");
  auto c4 = h.begin_cycle(scen::at(9, 34), "t");
  CHECK(find(c4, "b") && find(c4, "b")->action == "stopped" && find(c4, "b")->detail == "removed");
  CHECK(h.running() == std::vector<std::string>{"a"});
}

TEST(config_diff_flattens_keys) {
  J a = om_file(), b = om_file();
  b["settings"]["max_shares"] = 50;
  b["description"] = "x";
  J d = config_diff(a, b);
  CHECK_EQ(d.size(), size_t(2));
  CHECK_EQ(d[0]["key"].get<std::string>(), std::string("description"));
  CHECK_EQ(d[1]["key"].get<std::string>(), std::string("settings.max_shares"));
}

// ---- the same rule inside a trading day: the runner's minute cycle picks the change up ----

// Writes the given core.json text at a set time (as an owner editing the file mid-day), then the host's cycle
struct EditAt : ConfigFeed {
  EditAt(CoreHost &h, std::string root) : feed(h, "a", "minute"), root(std::move(root)) {}
  std::vector<std::pair<Ts, std::string>> edits;   // (time, file text)
  bool poll(Ts now, CoreConfig &cfg, J &changes) override {
    for(auto &e : edits)
      if(e.first == now) put_text(root, "a", e.second);
    return feed.poll(now, cfg, changes);
  }
  HostConfigFeed feed;
  std::string root;
};

// Two rows, buy 10.00 stop 9.50 (risk 0.50): A at 09:36, B at 10:00. Everything stays at 10.00 and is flattened
static void two_rows(scen::Source &src) {
  src.row(9, 36, 0, "AAA", 10.00, 9.50, 11.00, 12.00);
  src.row(10, 0, 0, "BBB", 10.00, 9.50, 11.00, 12.00);
  src.row(11, 10, 0, "CCC", 10.00, 9.50, 11.00, 12.00);
  src.flat("AAA", 9 * 60 + 36, 15 * 60 + 59, 10.00);
  src.flat("BBB", 10 * 60, 15 * 60 + 59, 10.00);
  src.flat("CCC", 11 * 60 + 10, 15 * 60 + 59, 10.00);
}
static std::vector<std::string> buys(const std::string &folder) {
  std::vector<std::string> v;
  for(const std::string &f : scen::fills(folder))
    if(f.rfind("BUY", 0) == 0) v.push_back(f);
  return v;
}
static int config_records(const std::string &folder) {
  int n = 0;
  for(const J &r : read_jsonl(folder + "/journal.jsonl"))
    if(r.value("type", "") == "config") n++;
  return n;
}

TEST(mid_day_value_change_used_by_the_next_cycle) {
  std::string root = osa_test::scratch("ch_day");
  put(root, "a", om_file());
  CoreHost h(root);
  h.begin_cycle(scen::at(4, 0), "start");
  J j = om_file();
  j["name"] = "a";
  j["settings"]["max_risk_per_trade"] = 100;   // 250 -> 100: 500 shares -> 200 shares
  EditAt feed(h, root);
  feed.edits.push_back({scen::at(9, 50), j.dump(2)});
  scen::Source src;
  two_rows(src);
  std::string out = osa_test::scratch("ch_day_out");
  run_day(h.core("a")->cfg, src, scen::day(), out, "", nullptr, &feed);
  std::vector<std::string> want = {"BUY 500@10.0 b1", "BUY 200@10.0 b1", "BUY 200@10.0 b1"};
  CHECK(buys(out) == want);
  CHECK_EQ(config_records(out), 1);
  for(const J &r : read_jsonl(out + "/journal.jsonl"))
    if(r.value("type", "") == "config") {
      CHECK_EQ(r["changes"][0]["key"].get<std::string>(), std::string("settings.max_risk_per_trade"));
      CHECK_EQ(r["time"].get<std::string>().substr(11, 5), std::string("09:50"));
    }
}

TEST(mid_day_bad_value_keeps_trading_on_the_last_good_config) {
  std::string root = osa_test::scratch("ch_daybad");
  put(root, "a", om_file());
  CoreHost h(root);
  h.begin_cycle(scen::at(4, 0), "start");
  J j = om_file();
  j["name"] = "a";
  j["settings"]["max_risk_per_trade"] = "lots";
  EditAt feed(h, root);
  feed.edits.push_back({scen::at(9, 50), j.dump(2)});
  scen::Source src;
  two_rows(src);
  std::string out = osa_test::scratch("ch_daybad_out");
  run_day(h.core("a")->cfg, src, scen::day(), out, "", nullptr, &feed);
  std::vector<std::string> want = {"BUY 500@10.0 b1", "BUY 500@10.0 b1", "BUY 500@10.0 b1"};
  CHECK(buys(out) == want);
  CHECK_EQ(config_records(out), 0);
  CHECK_EQ(status(root, "a")["config_ok"].get<bool>(), false);
}

TEST(mid_day_disable_then_enable) {
  std::string root = osa_test::scratch("ch_dayoff");
  put(root, "a", om_file());
  CoreHost h(root);
  h.begin_cycle(scen::at(4, 0), "start");
  J off = om_file(), on = om_file();
  off["name"] = "a";
  off["enabled"] = false;
  on["name"] = "a";
  EditAt feed(h, root);
  feed.edits.push_back({scen::at(9, 50), off.dump(2)});   // off: BBB at 10:00 is not bought
  feed.edits.push_back({scen::at(11, 0), on.dump(2)});    // on again: CCC at 11:10 is bought
  scen::Source src;
  two_rows(src);
  std::string out = osa_test::scratch("ch_dayoff_out");
  DaySummary s = run_day(h.core("a")->cfg, src, scen::day(), out, "", nullptr, &feed);
  std::vector<std::string> want = {"BUY 500@10.0 b1", "BUY 500@10.0 b1"};
  CHECK(buys(out) == want);
  std::vector<std::string> all = scen::fills(out);
  CHECK(all.size() == 4);   // AAA (held while off) and CCC both flattened at 15:55
  CHECK_EQ(s.round_trips, 2);
  CHECK_EQ(config_records(out), 2);
}

TEST_MAIN()

// ---- a model change in the day (owner 12/14: no SIP/TAM/FAM restart; picked up on the next model cycle) ----

struct CountingStrategy : Strategy {
  std::string name() const override { return "counting"; }
  void on_plan(StrategyContext &, const PlanRow &) override { rows++; }
  int rows = 0;
};

// runs the day minute by minute with a model-change callback (as the manager does)
static int run_with_switch(const CoreConfig &cfg, scen::Source &src, const std::string &out, ConfigFeed &feed,
                           CountingStrategy &next_st, int &switched_at) {
  auto first = make_strategy(cfg, src, scen::day(), out, "");
  DayRunner run(cfg, scen::day(), out, first.get(), &feed, true);
  int calls = 0, minute_now = 0;
  run.on_model_change([&](const CoreConfig &c) -> Strategy * {
    calls++;
    switched_at = minute_now;
    CHECK(c.model == ModelType::SimpleRules);
    return &next_st;
  });
  std::map<Ts, std::vector<std::pair<std::string, Bar>>> by_min;
  for(const std::string &s : src.symbols(scen::day()))
    for(const Bar &b : src.bars(s, scen::day())) by_min[b.t].push_back({s, b});
  std::vector<PlanRow> plan = src.plan(scen::day());
  size_t next_row = 0;
  static const std::vector<std::pair<std::string, Bar>> none;
  for(int m = 240; m < 1200; m++) {
    minute_now = m;
    Ts start = cal::from_et(scen::day(), m);
    std::vector<PlanRow> rows;
    while(next_row < plan.size() && plan[next_row].time <= start + 60) rows.push_back(plan[next_row++]);
    auto it = by_min.find(start);
    run.minute(m, it != by_min.end() ? it->second : none, rows);
  }
  run.finish();
  return calls;
}

// flat at 09:30 (no row yet): the switch to simple_rules applies on that cycle; the new model gets every later row
TEST(model_change_while_flat_applies_on_the_next_cycle) {
  std::string root = osa_test::scratch("ch_model_flat");
  put(root, "a", om_file());
  CoreHost h(root);
  h.begin_cycle(scen::at(4, 0), "start");
  J j = om_file();
  j["name"] = "a";
  j["model"] = "simple_rules";
  for(const std::string &k : simple_owned_keys()) j["settings"].erase(k);
  EditAt feed(h, root);
  feed.edits.push_back({scen::at(9, 30), j.dump(2)});
  scen::Source src;
  two_rows(src);
  CountingStrategy next_st;
  int at = -1;
  std::string out = osa_test::scratch("ch_model_flat_out");
  CHECK_EQ(run_with_switch(h.core("a")->cfg, src, out, feed, next_st, at), 1);
  CHECK_EQ(at, 9 * 60 + 29);   // the cycle that ends at 09:30
  CHECK_EQ(next_st.rows, 3);
  CHECK(buys(out).empty());    // the old model never saw a row
}

// holding AAA at 09:50: the switch waits (journaled as pending) until the core is flat after the 15:55 flatten
TEST(model_change_while_holding_waits_until_flat) {
  std::string root = osa_test::scratch("ch_model_held");
  put(root, "a", om_file());
  CoreHost h(root);
  h.begin_cycle(scen::at(4, 0), "start");
  J j = om_file();
  j["name"] = "a";
  j["model"] = "simple_rules";
  for(const std::string &k : simple_owned_keys()) j["settings"].erase(k);
  EditAt feed(h, root);
  feed.edits.push_back({scen::at(9, 50), j.dump(2)});
  scen::Source src;
  two_rows(src);
  CountingStrategy next_st;
  int at = -1;
  std::string out = osa_test::scratch("ch_model_held_out");
  CHECK_EQ(run_with_switch(h.core("a")->cfg, src, out, feed, next_st, at), 1);
  CHECK(at >= 15 * 60 + 55);
  bool pending = false;
  for(const J &r : read_jsonl(out + "/journal.jsonl"))
    if(r.value("type", "") == "config" && r.dump().find("pending until the core is flat") != std::string::npos) pending = true;
  CHECK(pending);
}
