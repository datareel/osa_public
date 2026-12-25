// SPDX-License-Identifier: GPL-3.0-or-later
// A SIP core's picks to its Webull watch list (CHANGELOG A211, cpp/src/brokerapi/api_watchlist.h), on a stub
// transport only: no Webull call, no bridge, no key value from anywhere but the test's own strings.
#include <filesystem>
#include <fstream>
#include <map>

#include "api_watchlist.h"
#include "broker_switches.h"
#include "calendar.h"
#include "json_io.h"
#include "test_main.h"

using namespace osa;
using namespace osa::brokerapi;
namespace fs = std::filesystem;

namespace {

const char *kKey = "TESTKEY-0123456789abcdef";
const char *kSecret = "TESTSECRET-fedcba9876543210";

const char *kHead = "DT_Rank,Session_Day,Ticker,Company,Exit\n";

// A fake Webull: watch lists by name, each an ordered symbol list; records every call
struct FakeWebull {
  std::map<std::string, std::vector<std::string>> lists;
  std::vector<std::string> calls;
  std::vector<Json> args;
  int next_id = 100;
  std::map<std::string, std::string> ids;   // name -> id
  std::string fail_on;                      // a call that answers an error with the key in its text
  Json list_answer() {
    Json a = Json::array();
    for(const auto &kv : lists) a.push_back({{"name", kv.first}, {"watchlist_id", ids[kv.first]}});
    return a;
  }
  std::string name_of(const Json &id) {
    for(const auto &kv : ids)
      if(Json(kv.second) == id) return kv.first;
    return "";
  }
  Json answer(const std::string &call, const Json &a) {
    calls.push_back(call);
    args.push_back(a);
    if(call == fail_on) throw BrokerError(std::string("HTTP 401 bad key ") + kKey + " / " + kSecret, "auth", 401);
    if(call == "watchlists") return list_answer();
    if(call == "watchlist_create") {
      std::string n = a["name"];
      lists[n];
      ids[n] = "wl" + std::to_string(next_id++);
      return Json{{"watchlist_id", ids[n]}};
    }
    std::string n = name_of(a["watchlist_id"]);
    auto &v = lists[n];
    if(call == "watchlist_items") {
      Json items = Json::array();
      for(const auto &s : v) items.push_back({{"symbol", s}, {"category", "US_STOCK"}});
      return Json{{"watchlist_id", a["watchlist_id"]}, {"instruments", items}};
    }
    if(call == "watchlist_remove") {
      for(const auto &x : a["instruments"]) v.erase(std::remove(v.begin(), v.end(), x["symbol"].get<std::string>()), v.end());
      return Json::object();
    }
    if(call == "watchlist_add") {
      for(const auto &x : a["instruments"]) v.push_back(x["symbol"]);
      return Json::object();
    }
    if(call == "watchlist_sort") return Json::object();
    throw BrokerError("not a watch list call: " + call, "config");
  }
};

struct Rig {
  std::string base, repo, prod_root, out, osa;
  int env_reads = 0;
  FakeWebull wb;
  std::vector<Keys> keys_seen;
  explicit Rig(const std::string &name) {
    base = osa_test::scratch("webull_watchlist_" + name);
    repo = base + "/repo";
    prod_root = base + "/prod_root";
    out = base + "/out";
    osa = base + "/osa_data";
    for(const auto &d : {repo + "/etc", prod_root + "/etc", out, osa}) fs::create_directories(d);
  }
  void file(const std::string &p, const std::string &text) {
    fs::create_directories(fs::path(p).parent_path());
    std::ofstream(p) << text;
  }
  void switch_to(const std::string &level) { file(prod_root + "/etc/broker_switches.json", J{{"switches", {{"webull", {{"live", level}}}}}}.dump()); }
  void network(bool on) { file(prod_root + "/etc/broker_network.json", J{{"schema", "broker_network/1"}, {"enabled", on}}.dump()); }
  void all_on() {
    switch_to("view");
    network(true);
  }
  std::string core_root(const std::string &core) { return core == "main" ? out : out + "/cores/" + core; }
  void config(const std::string &core, const Json &cfg) { file(core_root(core) + "/etc/webull_watchlist.json", cfg.dump()); }
  // a picks file: tickers in file order with the ranks given
  void picks(const std::string &core, const std::string &name, const std::vector<std::pair<std::string, std::string>> &rows) {
    std::string t = kHead;
    for(const auto &r : rows) t += r.second + ",2026-12-21," + r.first + ",\"Co, Inc\",\"EXIT below 4.77\n second line\"\n";
    file(core_root(core) + "/screeners/sip/reports/" + name, t);
  }
  EnvFn env() {
    return [this](const std::string &k) {
      env_reads++;
      if(k == "WEBULL_LIVE_APP_KEY") return std::string(kKey);
      if(k == "WEBULL_LIVE_APP_SECRET") return std::string(kSecret);
      return std::string();
    };
  }
  WatchlistTransport stub() {
    return [this](const std::string &call, const Json &args, const Keys &keys) {
      keys_seen.push_back(keys);
      return wb.answer(call, args);
    };
  }
  WatchlistRunOptions opts(int et_minute = 10 * 60 + 5) {
    WatchlistRunOptions o;
    o.repo = repo;
    o.prod_data = prod_root;
    o.out_root = out;
    o.protected_root = osa;
    o.now = cal::from_et(cal::Date{2026, 12, 21}, et_minute, 7);
    return o;
  }
  WatchlistRun run(const WatchlistRunOptions &o) { return run_watchlist(o, env(), stub()); }
};

std::string slurp(const std::string &p) {
  std::string t;
  read_text(p, t);
  return t;
}
bool contains_key(const std::string &s) { return s.find(kKey) != std::string::npos || s.find(kSecret) != std::string::npos; }

}  // namespace

// Every "off" of the gate: no call, no key read, nothing written (the old OSA: the live key is not loaded while the
// Webull live switch is off, so its push failed before any call)
TEST(gate_off_means_no_call_and_no_key_read) {
  struct Case {
    const char *name;
    std::function<void(Rig &)> set;
  };
  std::vector<Case> cases = {
      {"no_switch_file", [](Rig &r) { r.network(true); }},
      {"switch_off", [](Rig &r) { r.switch_to("off"); r.network(true); }},
      {"switch_bad_value", [](Rig &r) { r.switch_to("yes"); r.network(true); }},
      {"switch_unreadable", [](Rig &r) { r.file(r.prod_root + "/etc/broker_switches.json", "{not json"); r.network(true); }},
      {"halt", [](Rig &r) {
         r.all_on();
         std::string err;
         CHECK(set_halt(r.prod_root, "test", 1, err));
       }},
      {"network_off", [](Rig &r) { r.switch_to("view"); r.network(false); }},
      {"network_missing", [](Rig &r) { r.switch_to("on"); }},
  };
  for(auto &c : cases) {
    Rig r(std::string("off_") + c.name);
    c.set(r);
    r.config("dev1", {{"list", "OSA SIP"}, {"top", 10}});
    r.picks("dev1", "sip_daytrade_top10.csv", {{"AAA", "1"}, {"BBB", "2"}});
    WatchlistRun run = r.run(r.opts());
    CHECK(!run.gate.go);
    CHECK(!run.gate.why.empty());
    CHECK(r.wb.calls.empty());
    CHECK_EQ(r.env_reads, 0);
    CHECK(!run.keys_read);
    CHECK_EQ(run.pushes.size(), size_t(1));
    CHECK(!run.pushes[0].pushed);
    CHECK_EQ(run.pushes[0].skipped, run.gate.why);
    CHECK(!fs::exists(r.out + "/cores/dev1/var"));
    CHECK(!fs::exists(r.prod_root + "/brokers/webull"));
  }
}

// --dry-run: the configs and the picks, with every switch on: still no key read, no call, nothing written
TEST(dry_run_reads_no_key_and_sends_nothing) {
  Rig r("dry");
  r.all_on();
  r.config("dev1", {{"list", "OSA SIP"}, {"top", 3}, {"pull", {{"Today", "etc/max_price_exempt.txt"}}}});
  r.picks("dev1", "sip_daytrade_top10.csv", {{"AAA", "1"}, {"BBB", "2"}, {"CCC", "3"}, {"DDD", "4"}});
  WatchlistRunOptions o = r.opts();
  o.dry_run = true;
  WatchlistRun run = r.run(o);
  CHECK(run.gate.go);
  CHECK(r.wb.calls.empty());
  CHECK_EQ(r.env_reads, 0);
  CHECK(!run.keys_read);
  CHECK_EQ(run.pushes.size(), size_t(1));
  CHECK(run.pushes[0].due);
  CHECK((run.pushes[0].symbols) == (std::vector<std::string>{"AAA", "BBB", "CCC"}));
  CHECK(!fs::exists(r.out + "/cores/dev1/var"));
  CHECK(!fs::exists(r.out + "/cores/dev1/etc/max_price_exempt.txt"));
}

// the old OSA's picks: the file of the time (pre / day / post), DT_Rank order, each once, the first `top`
TEST(picks_are_old_osas) {
  CHECK_EQ(picks_file_for(9 * 60 + 29), std::string("sip_daytrade_top10_pre.csv"));
  CHECK_EQ(picks_file_for(9 * 60 + 30), std::string("sip_daytrade_top10.csv"));
  CHECK_EQ(picks_file_for(15 * 60 + 59), std::string("sip_daytrade_top10.csv"));
  CHECK_EQ(picks_file_for(16 * 60), std::string("sip_daytrade_top10_post.csv"));
  // A492: an early close day, from 13:00 on
  CHECK_EQ(picks_file_for(12 * 60 + 59, 780), std::string("sip_daytrade_top10.csv"));
  CHECK_EQ(picks_file_for(13 * 60, 780), std::string("sip_daytrade_top10_post.csv"));
  Rig r("picks");
  r.picks("main", "sip_daytrade_top10.csv", {{"ccc", "3"}, {"AAA", "1"}, {" BBB ", "2"}, {"AAA", "4"}, {"", "0"}, {"NORANK", ""}, {"DDD", "5"}});
  WatchlistPicks p = watchlist_picks(r.out, 10 * 60, 10);
  CHECK((p.symbols) == (std::vector<std::string>{"AAA", "BBB", "CCC", "DDD", "NORANK"}));
  CHECK(!p.stamp.empty());
  p = watchlist_picks(r.out, 10 * 60, 2);
  CHECK((p.symbols) == (std::vector<std::string>{"AAA", "BBB"}));
  p = watchlist_picks(r.out, 8 * 60, 10);   // no _pre file: no picks
  CHECK(p.symbols.empty());
  CHECK(p.source.find("sip_daytrade_top10_pre.csv") != std::string::npos);
}

// The push: the list made exactly the picks in order (the old OSA's remove, add, re-sort with sort 100 - index),
// created when missing; the keys handed to the transport only; last.json in the old OSA's shape
TEST(push_makes_the_list_the_picks) {
  Rig r("push");
  r.all_on();
  r.config("dev1", {{"list", "OSA SIP"}, {"top", 3}});
  r.picks("dev1", "sip_daytrade_top10.csv", {{"AAA", "1"}, {"BBB", "2"}, {"CCC", "3"}});
  r.wb.lists["Other"] = {"ZZZ"};
  r.wb.ids["Other"] = "wl1";
  WatchlistRun run = r.run(r.opts());
  CHECK(run.gate.go);
  CHECK(run.keys_read);
  CHECK_EQ(r.env_reads, 2);
  CHECK_EQ(run.pushes.size(), size_t(1));
  const WatchlistPush &p = run.pushes[0];
  if(!p.error.empty()) std::cout << "  error: " << p.error << "\n";
  CHECK(p.pushed);
  CHECK(p.created);
  CHECK((r.wb.lists["OSA SIP"]) == (std::vector<std::string>{"AAA", "BBB", "CCC"}));
  CHECK((r.wb.lists["Other"]) == (std::vector<std::string>{"ZZZ"}));   // another list is never touched
  CHECK((r.wb.calls) == (std::vector<std::string>{"watchlists", "watchlist_create", "watchlists", "watchlist_items", "watchlist_add"}));
  CHECK_EQ(r.wb.args[4]["instruments"][0], (Json{{"symbol", "AAA"}, {"category", "US_STOCK"}, {"sort", 100}}));
  CHECK_EQ(r.wb.args[4]["instruments"][2]["sort"], Json(98));
  for(const auto &k : r.keys_seen) {
    CHECK_EQ(k.size(), size_t(2));
    CHECK_EQ(k[0].first, std::string("WEBULL_LIVE_APP_KEY"));
    CHECK_EQ(k[1].first, std::string("WEBULL_LIVE_APP_SECRET"));
  }
  for(const auto &c : r.wb.calls) {
    const auto &ok = watchlist_calls();
    CHECK(std::find(ok.begin(), ok.end(), c) != ok.end());
  }
  J last;
  CHECK(read_json(r.out + "/cores/dev1/var/osa_webull_watchlist/last.json", last));
  CHECK_EQ(last["list"], J("OSA SIP"));
  CHECK_EQ(last["now"], (J{"AAA", "BBB", "CCC"}));
  CHECK_EQ(last["added"], (J{"AAA", "BBB", "CCC"}));
  CHECK_EQ(last["dry_run"], J(false));
  CHECK(last["source"].get<std::string>().find("cores/dev1/screeners/sip/reports/sip_daytrade_top10.csv") != std::string::npos);
  std::string calls = slurp(r.prod_root + "/brokers/webull/live/watchlist_calls.jsonl");
  CHECK(!calls.empty());
  CHECK(!contains_key(calls));
  CHECK(!contains_key(slurp(r.out + "/cores/dev1/var/osa_webull_watchlist/last.json")));

  // the same list run again: nothing sent; a new list run: removed, added, the kept ones re-sorted
  size_t n = r.wb.calls.size();
  run = r.run(r.opts(10 * 60 + 6));
  CHECK_EQ(r.wb.calls.size(), n);
  CHECK(!run.pushes[0].due);
  CHECK(!run.pushes[0].skipped.empty());
  fs::last_write_time(r.out + "/cores/dev1/screeners/sip/reports/sip_daytrade_top10.csv", fs::file_time_type::clock::now() - std::chrono::hours(1));
  r.picks("dev1", "sip_daytrade_top10.csv", {{"DDD", "1"}, {"BBB", "2"}, {"AAA", "3"}});
  run = r.run(r.opts(10 * 60 + 7));
  CHECK(run.pushes[0].pushed);
  CHECK(!run.pushes[0].created);
  CHECK((run.pushes[0].removed) == (std::vector<std::string>{"CCC"}));
  CHECK((run.pushes[0].added) == (std::vector<std::string>{"DDD"}));
  std::vector<std::string> tail(r.wb.calls.begin() + n, r.wb.calls.end());
  CHECK((tail) == (std::vector<std::string>{"watchlists", "watchlist_items", "watchlist_remove", "watchlist_add", "watchlist_sort"}));
  CHECK_EQ(r.wb.args.back()["instruments"], (Json{{{"symbol", "BBB"}, {"category", "US_STOCK"}, {"sort", 99}},
                                                  {{"symbol", "AAA"}, {"category", "US_STOCK"}, {"sort", 98}}}));
  // after 16:00 the post list is the picks: a new source, so a push
  r.picks("dev1", "sip_daytrade_top10_post.csv", {{"EEE", "1"}});
  run = r.run(r.opts(16 * 60 + 1));
  CHECK(run.pushes[0].pushed);
  CHECK((r.wb.lists["OSA SIP"]) == (std::vector<std::string>{"EEE"}));
}

// The diff alone (the old OSA's)
TEST(diff_is_old_osas) {
  WatchlistDiff d = watchlist_diff({"A", "B", "C"}, {"C", "D", "A"});
  CHECK((d.removed) == (std::vector<std::string>{"B"}));
  CHECK((d.added) == (std::vector<std::string>{"D"}));
  CHECK_EQ(d.sort, (Json{{{"symbol", "C"}, {"category", "US_STOCK"}, {"sort", 100}}, {{"symbol", "A"}, {"category", "US_STOCK"}, {"sort", 98}}}));
  CHECK_EQ(d.add, (Json{{{"symbol", "D"}, {"category", "US_STOCK"}, {"sort", 99}}}));
  CHECK_EQ(d.remove, (Json{{{"symbol", "B"}, {"category", "US_STOCK"}}}));
  // the answers' shapes (a list, or under a key)
  CHECK((parse_instruments(Json::array({{{"symbol", "a"}}}))) == (std::vector<std::string>{"A"}));
  CHECK((parse_instruments(Json{{"data", {{"instruments", {{{"symbol", "B"}}}}}}})) == (std::vector<std::string>{"B"}));
  CHECK_EQ(parse_watchlists(Json{{"data", {{{"name", "X"}, {"watchlist_id", 7}}}}}).size(), size_t(1));
}

// The pull: other Webull lists' symbols to files under the core root (the old OSA's), read only on those lists
TEST(pull_writes_the_named_lists) {
  Rig r("pull");
  r.all_on();
  r.config("dev1", {{"list", "OSA SIP"}, {"pull", {{"Today", "etc/max_price_exempt.txt"}, {"Gone", "etc/gone.txt"}}}});
  r.picks("dev1", "sip_daytrade_top10.csv", {{"AAA", "1"}});
  r.wb.lists["Today"] = {"TSLA", "COIN"};
  r.wb.ids["Today"] = "wl7";
  r.wb.lists["OSA SIP"] = {"AAA"};
  r.wb.ids["OSA SIP"] = "wl8";
  WatchlistRun run = r.run(r.opts());
  CHECK(run.pushes[0].pushed);
  std::string t = slurp(r.out + "/cores/dev1/etc/max_price_exempt.txt");
  CHECK(t.rfind("# Webull list Today, pulled 2026-12-21T10:05:07\n", 0) == 0);
  CHECK(t.find("\nTSLA\nCOIN\n") != std::string::npos);
  CHECK_EQ(run.pushes[0].pulled["Gone"], Json("no such Webull list"));
  CHECK(!fs::exists(r.out + "/cores/dev1/etc/gone.txt"));
  CHECK((r.wb.lists["Today"]) == (std::vector<std::string>{"TSLA", "COIN"}));
  for(size_t i = 0; i < r.wb.calls.size(); i++)   // nothing but reads on the pulled list
    if(r.wb.args[i].contains("watchlist_id") && r.wb.args[i]["watchlist_id"] == Json("wl7")) CHECK_EQ(r.wb.calls[i], std::string("watchlist_items"));
}

// A failed call: the error is redacted everywhere, the attempt kept, retried only after kWatchlistRetrySec
TEST(error_path_never_holds_the_key_and_waits_to_retry) {
  Rig r("error");
  r.all_on();
  r.config("main", {{"list", "OSA SIP"}});
  r.picks("main", "sip_daytrade_top10.csv", {{"AAA", "1"}});
  r.wb.fail_on = "watchlists";
  WatchlistRun run = r.run(r.opts());
  CHECK(!run.pushes[0].pushed);
  CHECK(!run.pushes[0].error.empty());
  CHECK(!contains_key(run.pushes[0].error));
  CHECK(run.pushes[0].error.find("<redacted>") != std::string::npos || run.pushes[0].error.find("redacted") != std::string::npos);
  CHECK(!contains_key(slurp(r.prod_root + "/brokers/webull/live/watchlist_calls.jsonl")));
  CHECK(!contains_key(slurp(r.out + "/var/osa_webull_watchlist/attempt.json")));
  CHECK(!fs::exists(r.out + "/var/osa_webull_watchlist/last.json"));
  size_t n = r.wb.calls.size();
  run = r.run(r.opts(10 * 60 + 10));
  CHECK_EQ(r.wb.calls.size(), n);   // within the retry wait: nothing sent
  r.wb.fail_on.clear();
  run = r.run(r.opts(10 * 60 + 21));
  CHECK(run.pushes[0].pushed);
  CHECK(!fs::exists(r.out + "/var/osa_webull_watchlist/attempt.json"));
}

// No key in the environment: nothing sent
TEST(missing_key_sends_nothing) {
  Rig r("nokey");
  r.all_on();
  r.config("main", {{"list", "OSA SIP"}});
  r.picks("main", "sip_daytrade_top10.csv", {{"AAA", "1"}});
  WatchlistRun run = run_watchlist(r.opts(), [](const std::string &) { return std::string(); }, r.stub());
  CHECK(r.wb.calls.empty());
  CHECK(run.keys_read);
  CHECK(!run.error.empty());
  CHECK(!run.pushes[0].pushed);
}

// The config: the old OSA's keys only; credentials, unknown keys, bad kinds and unsafe pull paths refused
TEST(config_is_checked) {
  WatchlistConfig c;
  std::vector<std::string> e;
  CHECK(parse_watchlist_config(Json{{"list", "OSA SIP"}, {"top", 10}, {"pull", {{"Today", "etc/max_price_exempt.txt"}}}}, c, e));
  CHECK_EQ(c.list, std::string("OSA SIP"));
  CHECK_EQ(c.top, 10);
  CHECK_EQ(c.pull.size(), size_t(1));
  for(const Json &bad : {Json{{"top", 10}}, Json{{"list", ""}}, Json{{"list", "X"}, {"top", 0}}, Json{{"list", "X"}, {"top", kWatchlistTopMax + 1}},
                         Json{{"list", "X"}, {"top", "10"}}, Json{{"list", "X"}, {"app_key", "x"}}, Json{{"list", "X"}, {"colour", 1}},
                         Json{{"list", "X"}, {"pull", {{"T", "/etc/passwd"}}}}, Json{{"list", "X"}, {"pull", {{"T", "../x.txt"}}}},
                         Json{{"list", "X"}, {"pull", {{"X", "etc/x.txt"}}}}, Json::array()}) {
    e.clear();
    WatchlistConfig d;
    if(parse_watchlist_config(bad, d, e)) std::cout << "  accepted: " << bad.dump() << "\n";
    CHECK(!e.empty());
  }
}

// The cores: production (the output root) and each cores/<name> with a config; --core one only
TEST(targets_are_the_cores_with_a_config) {
  Rig r("targets");
  r.config("main", {{"list", "A"}});
  r.config("dev2", {{"list", "B"}});
  r.config("dev1", {{"list", "C"}});
  fs::create_directories(r.out + "/cores/none/etc");
  auto t = watchlist_targets(r.out);
  CHECK_EQ(t.size(), size_t(3));
  CHECK_EQ(t[0].core, std::string("main"));
  CHECK_EQ(t[1].core, std::string("dev1"));
  CHECK_EQ(t[2].core, std::string("dev2"));
  CHECK_EQ(watchlist_targets(r.out, "dev2").size(), size_t(1));
  CHECK_EQ(watchlist_targets(r.out, "main").size(), size_t(1));
  CHECK(watchlist_targets(r.out, "none").empty());
}

// The bridge transport refuses every call that is not a watch list call before a bridge is started
TEST(bridge_transport_refuses_other_calls) {
  WatchlistTransport t = bridge_watchlist_transport("/nonexistent-repo");
  for(const char *c : {"place", "cancel", "replace", "account", "positions", "order", "open_orders", "depth_quote", "delete_watchlist", "update_watchlist"}) {
    bool refused = false;
    try {
      t(c, Json::object(), Keys{});
    } catch(const BrokerError &e) {
      refused = e.error_class == "config" && std::string(e.what()).find("not a watch list call") != std::string::npos;
    }
    CHECK(refused);
  }
}

// The manager job is shipped disabled, runs every minute over the core list window, and is not a feed test job
TEST(job_disabled_and_not_in_the_feed_test) {   // not in the public tree: the watch list job and the takeover script are not shipped (see cpp/tests/README.md)
}

TEST_MAIN()
