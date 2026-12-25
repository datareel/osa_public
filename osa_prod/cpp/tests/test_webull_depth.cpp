// SPDX-License-Identifier: GPL-3.0-or-later
// The Webull Level 2 shadow read (CHANGELOG A90, cpp/src/brokerapi/api_depth.h), on a stub transport only: no
// Webull call, no bridge, no key value from anywhere but the test's own strings.
#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <regex>
#include <sstream>

#include "api_depth.h"
#include "broker_switches.h"
#include "calendar.h"
#include "json_io.h"
#include "level2_book.h"
#include "test_main.h"

using namespace osa;
using namespace osa::brokerapi;
namespace fs = std::filesystem;

namespace {

const char *kKey = "TESTKEY-0123456789abcdef";
const char *kSecret = "TESTSECRET-fedcba9876543210";

struct Rig {
  std::string base, repo, prod_root, out, osa;
  int env_reads = 0, calls = 0;
  std::vector<Json> requests;
  std::vector<std::vector<std::pair<std::string, std::string>>> keys_seen;
  explicit Rig(const std::string &name) {
    base = osa_test::scratch("webull_depth_" + name);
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
  EnvFn env() {
    return [this](const std::string &k) {
      env_reads++;
      if(k == "WEBULL_LIVE_APP_KEY") return std::string(kKey);
      if(k == "WEBULL_LIVE_APP_SECRET") return std::string(kSecret);
      return std::string();
    };
  }
  DepthTransport stub(const Json &answer) {
    return [this, answer](const Json &rq, const std::vector<std::pair<std::string, std::string>> &keys) {
      calls++;
      requests.push_back(rq);
      keys_seen.push_back(keys);
      return answer;
    };
  }
  DepthRunOptions opts(std::vector<std::string> syms = {"abc"}) {
    DepthRunOptions o;
    o.repo = repo;
    o.prod_data = prod_root;
    o.out_root = out;
    o.protected_root = osa;
    o.symbols = std::move(syms);
    o.now = cal::from_et(cal::Date{2026, 12, 15}, 10 * 60 + 5, 7);
    return o;
  }
};

// n levels a side around 10.00: bids 9.99 down, asks 10.01 up; bid sizes `bsz`, ask sizes `asz`
Json book(int n, double bsz = 300, double asz = 100) {
  Json bids = Json::array(), asks = Json::array();
  for(int i = 0; i < n; i++) {
    bids.push_back({{"price", std::to_string(9.99 - 0.01 * i)}, {"size", std::to_string((int)bsz)}});
    asks.push_back({{"price", std::to_string(10.01 + 0.01 * i)}, {"size", std::to_string((int)asz)}});
  }
  return Json{{"symbol", "ABC"}, {"bids", bids}, {"asks", asks}};
}

bool contains_key(const std::string &s) { return s.find(kKey) != std::string::npos || s.find(kSecret) != std::string::npos; }

std::string slurp(const std::string &p) {
  std::string t;
  read_text(p, t);
  return t;
}

}  // namespace

// Every "off" of the gate: no call, no key read, nothing written (the old OSA: off = nothing sent to the live host,
// not even a read, and the live keys are not even loaded)
TEST(switch_off_means_no_call_and_no_key_read) {
  struct Case {
    const char *name;
    std::function<void(Rig &, DepthOptions &)> set;
  };
  std::vector<Case> cases = {
      {"no_switch_file", [](Rig &r, DepthOptions &) { r.network(true); }},
      {"switch_off", [](Rig &r, DepthOptions &) { r.switch_to("off"); r.network(true); }},
      {"switch_bad_value", [](Rig &r, DepthOptions &) { r.switch_to("yes"); r.network(true); }},
      {"switch_unreadable", [](Rig &r, DepthOptions &) { r.file(r.prod_root + "/etc/broker_switches.json", "{not json"); r.network(true); }},
      {"depth_shadow_off", [](Rig &r, DepthOptions &o) { r.switch_to("view"); r.network(true); o.depth_shadow = false; }},
      {"halt", [](Rig &r, DepthOptions &) {
         r.switch_to("view");
         r.network(true);
         std::string err;
         CHECK(set_halt(r.prod_root, "test", 1, err));
       }},
      {"network_off", [](Rig &r, DepthOptions &) { r.switch_to("view"); r.network(false); }},
      {"network_missing", [](Rig &r, DepthOptions &) { r.switch_to("on"); }},
  };
  for(auto &c : cases) {
    Rig r(std::string("off_") + c.name);
    DepthOptions o;
    c.set(r, o);
    DepthRun run = run_depth_shadow(r.opts(), o, r.env(), r.stub(book(50)));
    if(run.gate.go || r.calls != 0 || r.env_reads != 0 || run.keys_read) std::cout << "  case " << c.name << ": " << run.gate.why << "\n";
    CHECK(!run.gate.go);
    CHECK(!run.gate.why.empty());
    CHECK_EQ(r.calls, 0);
    CHECK_EQ(r.env_reads, 0);
    CHECK(!run.keys_read);
    CHECK(run.reads.empty());
    CHECK(!fs::exists(depth_calls_path(r.prod_root)));
    CHECK(!fs::exists(r.out + "/proc"));
  }
}

// view (and on): one call a symbol, the old OSA's request, the keys handed to the transport only, parsed to 50 levels
TEST(view_one_call_parsed_to_50_levels_by_default) {
  for(const char *lvl : {"view", "on"}) {
    Rig r(std::string("view_") + lvl);
    r.switch_to(lvl);
    r.network(true);
    DepthOptions o;   // the defaults
    CHECK_EQ(o.depth_levels, 50);
    CHECK(o.depth_shadow);
    DepthRun run = run_depth_shadow(r.opts(), o, r.env(), r.stub(book(60)));
    CHECK(run.gate.go);
    CHECK_EQ(std::string(level_name(run.gate.level)), std::string(lvl));
    CHECK(run.keys_read);
    CHECK_EQ(r.calls, 1);
    CHECK_EQ(r.env_reads, 2);
    CHECK_EQ(r.requests.size(), size_t(1));
    CHECK_EQ(r.requests[0], (Json{{"symbol", "ABC"}, {"category", "US_STOCK"}, {"depth", 50}, {"overnight_required", false}}));
    CHECK_EQ(r.keys_seen[0].size(), size_t(2));
    CHECK_EQ(r.keys_seen[0][0].first, std::string("WEBULL_LIVE_APP_KEY"));
    CHECK_EQ(r.keys_seen[0][1].first, std::string("WEBULL_LIVE_APP_SECRET"));
    CHECK_EQ(run.reads.size(), size_t(1));
    CHECK(run.reads[0].ok);
    CHECK_EQ(run.reads[0].bids, 50);
    CHECK_EQ(run.reads[0].asks, 50);
    CHECK_EQ(run.reads[0].buckets["book"], Json("level2"));
  }
  // the parse itself: bids high -> low, asks low -> high, a list or "data" wrapper, bad levels dropped
  Json body = {{"data", Json::array({Json{{"bids", {{{"price", "9.98"}, {"size", "5"}}, {{"price", "9.99"}, {"size", "7"}}, {{"price", "x"}, {"size", "1"}}}},
                                          {"asks", {{{"price", 10.02}, {"size", 3}}, {{"price", 10.01}, {"size", 4}}, {{"price", -1}, {"size", 1}}}}}})}};
  Book b = parse_depth(body, 50);
  CHECK_EQ(b.bids.size(), size_t(2));
  CHECK_EQ(b.asks.size(), size_t(2));
  CHECK(b.bids[0].price > b.bids[1].price);
  CHECK(b.asks[0].price < b.asks[1].price);
}

// The shadow line: the old OSA's forecast_level2 format (time, ticker, source, core + 11 buckets), words only, in
// <output root>/proc/osa_forecast/<day>/level2.jsonl; the calls log carries no price, size or level either
TEST(shadow_file_format) {
  Rig r("format");
  r.switch_to("view");
  r.network(true);
  DepthOptions o;
  DepthRun run = run_depth_shadow(r.opts({"abc", "xyz"}), o, r.env(), r.stub(book(50, 300, 100)));
  CHECK_EQ(run.reads.size(), size_t(2));
  std::string p = r.out + "/proc/osa_forecast/2026-12-15/level2.jsonl";
  CHECK_EQ(shadow_path(r.out, "2026-12-15"), p);
  std::vector<J> lines = read_jsonl(p);
  CHECK_EQ(lines.size(), size_t(2));
  std::vector<std::string> want = {"buy_wall_price_down", "core", "full_book", "imbalance", "sell_wall_price_up", "source", "spoof_seen", "spread",
                                   "spread_trend", "tape_side", "ticker", "time", "turnover_vs_spread", "wall_above_within_pct", "wall_below_within_pct"};
  for(const J &l : lines) {
    std::vector<std::string> keys;
    for(auto it = l.begin(); it != l.end(); ++it) {
      keys.push_back(it.key());
      CHECK(it.value().is_string());   // words only: never a price, size, level or count
    }
    CHECK(keys == want);
    CHECK(std::regex_match(l["time"].get<std::string>(), std::regex("2026-12-15T10:05:07")));
    CHECK_EQ(l["source"], J("depth_shadow"));
    CHECK_EQ(l["core"], J("main"));
    CHECK_EQ(l["full_book"], J("buyers_strong"));   // 3x the bid shares over the ask shares
    CHECK_EQ(l["imbalance"], J("strong_bid"));
    CHECK_EQ(l["spread"], J("tight"));
    CHECK_EQ(l["spread_trend"], J("unknown"));      // needs history: one snapshot a run
    CHECK_EQ(l["tape_side"], J("unknown"));
  }
  CHECK_EQ(lines[0]["ticker"], J("ABC"));
  CHECK_EQ(lines[1]["ticker"], J("XYZ"));
  std::string text = slurp(p) + slurp(depth_calls_path(r.prod_root));
  CHECK(text.find("9.99") == std::string::npos && text.find("10.01") == std::string::npos);
  std::vector<J> calls = read_jsonl(depth_calls_path(r.prod_root));
  CHECK_EQ(calls.size(), size_t(2));
  CHECK_EQ(calls[0]["result"], J("ok"));
  // a one-level book (no Level 2): read, logged, no line (the old OSA writes a label only for a Level 2 book)
  Rig r1("format_l1");
  r1.switch_to("view");
  r1.network(true);
  run = run_depth_shadow(r1.opts(), o, r1.env(), r1.stub(book(1)));
  CHECK(run.reads[0].ok && !run.reads[0].written);
  CHECK(!fs::exists(r1.out + "/proc/osa_forecast/2026-12-15/level2.jsonl"));
  // the old OSA's data root is never written unless the takeover handed it over
  Rig r2("format_protected");
  r2.switch_to("view");
  r2.network(true);
  DepthRunOptions ro = r2.opts();
  ro.out_root = r2.osa;
  run = run_depth_shadow(ro, o, r2.env(), r2.stub(book(50)));
  CHECK_EQ(r2.calls, 0);
  CHECK(!run.error.empty());
}

// depth_levels 1-50 (default 50; the old OSA's default is 20), and the other settings' ranges and refusals
TEST(depth_levels_bounds) {
  auto parse = [](const J &j, DepthOptions &o) {
    std::vector<std::string> e;
    return parse_depth_options(j, o, e);
  };
  DepthOptions o;
  CHECK(parse(J::object(), o));
  CHECK_EQ(o.depth_levels, 50);
  for(int ok : {1, 20, 50}) {
    CHECK(parse(J{{"depth_levels", ok}}, o));
    CHECK_EQ(o.depth_levels, ok);
  }
  for(const J &bad : {J(0), J(51), J(-1), J(20.5), J("20"), J(true), J(nullptr)}) {
    DepthOptions keep;
    keep.depth_levels = 7;
    CHECK(!parse(J{{"depth_levels", bad}}, keep));
    CHECK_EQ(keep.depth_levels, 7);   // a refused file changes nothing
  }
  CHECK(!parse(J{{"rate_calls", 61}}, o));
  CHECK(!parse(J{{"rate_calls", 0}}, o));
  CHECK(!parse(J{{"rate_window_sec", 59}}, o));
  CHECK(!parse(J{{"max_symbols", 51}}, o));
  CHECK(!parse(J{{"depth_shadow", 1}}, o));
  CHECK(!parse(J{{"levels", 20}}, o));                  // unknown
  CHECK(!parse(J{{"app_key", "x"}}, o));                // a credential is refused
  CHECK(!parse(J{{"schema", "webull_depth/2"}}, o));
  CHECK(parse(J{{"schema", "webull_depth/1"}, {"depth_shadow", false}, {"depth_levels", 1}, {"rate_calls", 30}, {"rate_window_sec", 120}, {"max_symbols", 15}}, o));
  CHECK(!o.depth_shadow && o.depth_levels == 1 && o.rate_calls == 30 && o.rate_window_sec == 120 && o.max_symbols == 15);
  // the parse caps a longer answer at the levels asked
  CHECK_EQ(parse_depth(book(60), 20).bids.size(), size_t(20));
  CHECK_EQ(parse_depth(book(60), 99).asks.size(), size_t(50));
  // the request asks for the setting's levels
  Rig r("bounds");
  r.switch_to("view");
  r.network(true);
  DepthOptions o20;
  o20.depth_levels = 20;
  DepthRun run = run_depth_shadow(r.opts(), o20, r.env(), r.stub(book(50)));
  CHECK_EQ(r.requests.at(0)["depth"], J(20));
  CHECK_EQ(run.reads.at(0).bids, 20);
  // the repository's etc/webull_depth.json loads and keeps the defaults
  DepthOptions repo;
  std::vector<std::string> e;
  CHECK(load_depth_options(OSA_BUILD_REPO, "", repo, e));
  for(auto &x : e) std::cout << x << "\n";
  CHECK(repo.depth_shadow && repo.depth_levels == 50 && repo.rate_calls == 60 && repo.rate_window_sec == 60 && repo.max_symbols == 4);
}

// A refusal (the transport's error, a crash in it, a missing key): the error kept and logged never holds the key
TEST(error_path_never_contains_the_key) {
  Rig r("error");
  r.switch_to("view");
  r.network(true);
  DepthOptions o;
  int n = 0;
  DepthTransport bad = [&](const Json &, const std::vector<std::pair<std::string, std::string>> &keys) -> Json {
    n++;
    if(n == 1) throw BrokerError("depth: HTTP 401 app key " + keys[0].second + " secret " + keys[1].second + " refused", "auth", 401);
    throw std::runtime_error(std::string("bridge died holding ") + kKey);
  };
  DepthRun run = run_depth_shadow(r.opts({"abc", "def"}), o, r.env(), bad);
  CHECK_EQ(run.reads.size(), size_t(2));
  CHECK(!run.reads[0].ok && run.reads[0].error_class == "auth");
  CHECK(run.reads[0].error.find("<redacted>") != std::string::npos);
  CHECK(!contains_key(run.reads[0].error));
  CHECK(!contains_key(run.reads[1].error));
  CHECK(!contains_key(slurp(depth_calls_path(r.prod_root))));
  CHECK(!fs::exists(r.out + "/proc"));
  // a key that is not there: nothing sent, the message names the key, never a value
  Rig r2("error_nokey");
  r2.switch_to("view");
  r2.network(true);
  EnvFn half = [](const std::string &k) { return k == "WEBULL_LIVE_APP_KEY" ? std::string(kKey) : std::string(); };
  run = run_depth_shadow(r2.opts(), o, half, r2.stub(book(50)));
  CHECK_EQ(r2.calls, 0);
  CHECK(run.error.find("WEBULL_LIVE_APP_SECRET") != std::string::npos);
  CHECK(!contains_key(run.error));
}

// The rate window counts the calls log, so it holds across runs; max_symbols caps a run
TEST(rate_window_and_symbol_cap) {
  Rig r("rate");
  r.switch_to("view");
  r.network(true);
  DepthOptions o;
  o.rate_calls = 3;
  DepthRun run = run_depth_shadow(r.opts({"a", "b"}), o, r.env(), r.stub(book(50)));
  CHECK_EQ(r.calls, 2);
  CHECK(!run.window_full);
  run = run_depth_shadow(r.opts({"c", "d"}), o, r.env(), r.stub(book(50)));   // the same second: one more fits
  CHECK_EQ(r.calls, 3);
  CHECK(run.error.find("rate window") != std::string::npos);
  CHECK(run.window_full);   // our own window: the command says so and exits 0 (157 failed runs on 12/24 came from it and BRK-B)
  DepthRunOptions later = r.opts({"e"});
  later.now += 61;
  run_depth_shadow(later, o, r.env(), r.stub(book(50)));
  CHECK_EQ(r.calls, 4);
  Rig r2("cap");
  r2.switch_to("view");
  r2.network(true);
  DepthOptions o2;
  run_depth_shadow(r2.opts({"a", "b", "a", "c", "d", "e", "bad symbol!"}), o2, r2.env(), r2.stub(book(50)));
  CHECK_EQ(r2.calls, 4);   // max_symbols 4, duplicates and bad symbols dropped
}

// 12/24 (13:02-13:08: 49, 11, 50, 10 calls a minute): each call was stamped with its run's start, so a run that started
// a minute after the last one began counted all of the last run's calls and stopped after about 10. Each call now has
// its own time, and a full window is waited out up to the deadline: two runs a minute apart read 50 each, and no 60 s
// span ever holds over 60 calls
TEST(depth_calls_have_their_own_time_and_are_paced_in_the_window) {
  Rig r("paced");
  r.switch_to("view");
  r.network(true);
  DepthOptions o;
  o.max_symbols = 50;
  std::vector<std::string> fifty;
  for(int i = 0; i < 50; i++) fifty.push_back("S" + std::string(1, static_cast<char>('A' + i / 26)) + std::string(1, static_cast<char>('A' + i % 26)));
  Ts clk = 0;
  int n = 0, slept = 0;
  Json answer = book(50);
  DepthTransport timed = [&](const Json &, const std::vector<std::pair<std::string, std::string>> &) {
    if(++n % 5 == 0) clk++;   // 5 reads a second: 50 in 10 s, as on 12/24
    return answer;
  };
  auto run_at = [&](Ts start, bool pace) {
    DepthRunOptions ro = r.opts(fifty);
    ro.now = clk = start;
    ro.clock = [&clk]() { return clk; };
    if(pace) {
      ro.sleep_sec = [&](int sec) {
        slept += sec;
        clk += sec;
      };
      ro.deadline = start + 45;
    }
    return run_depth_shadow(ro, o, r.env(), timed);
  };
  Ts t0 = r.opts().now;
  DepthRun a = run_at(t0, true);
  CHECK_EQ(a.reads.size(), size_t(50));
  DepthRun b = run_at(t0 + 58, true);   // the next minute's run, started 2 s early
  CHECK_EQ(b.reads.size(), size_t(50));
  CHECK(!b.window_full);
  CHECK(slept > 0 && slept < 45);
  // every call has its own time, and no 60 s span holds over 60 calls
  std::vector<Ts> ts;
  for(const J &l : read_jsonl(depth_calls_path(r.prod_root))) ts.push_back(l.value("ts", Ts(0)));
  CHECK_EQ(ts.size(), size_t(100));
  CHECK(ts.front() == t0 && ts[49] == t0 + 9);   // the first run's calls spread over its 10 s
  int most = 0;
  for(Ts t : ts) {
    int k = 0;
    for(Ts u : ts) k += u >= t - o.rate_window_sec && u <= t;
    most = std::max(most, k);
  }
  CHECK(most <= o.rate_calls);
  // with no time to wait (no pacing): only the room the real times leave, and the run says the window is full
  DepthRun c = run_at(clk + 1, false);
  CHECK(c.window_full);
  CHECK(c.reads.size() < size_t(50));
}

// 12/24: public_l2 refused XRX (13:07-13:21) and RGP (05:27-07:12) for "no fresh book", and the depth job never read
// them (held, AI candidates, then the day list in turn). The wanted list, OFF by default: a refusal for no fresh book
// writes the symbol (only with the data root's wanted_list true), and the depth run reads it right after the held
// names, inside max_symbols; old wants drop off after 15 minutes
TEST(level2_wanted_list_is_read_after_held_and_off_by_default) {
  DepthOptions d;
  CHECK(!d.wanted_list);
  std::vector<std::string> errors;
  DepthOptions o;
  CHECK(parse_depth_options(J{{"wanted_list", true}}, o, errors) && o.wanted_list);
  CHECK(!parse_depth_options(J{{"wanted_list", "yes"}}, o, errors));
  J shipped;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/webull_depth.json", shipped));
  CHECK(shipped.contains("wanted_list") && shipped["wanted_list"] == false);
  // the order: held, then wanted, then the AI candidates and the day list
  std::vector<std::string> s = depth_symbols({"HELD"}, {"AICA"}, {"LIST1", "LIST2"}, 3, 0, {}, {"XRX", "HELD"});
  CHECK(s == std::vector<std::string>({"HELD", "XRX", "AICA"}));
  CHECK(depth_symbols({"HELD"}, {"AICA"}, {"LIST1"}, 3, 0) == std::vector<std::string>({"HELD", "AICA", "LIST1"}));
  // the writer: nothing while the setting is off, the symbol (newest first) once it is on
  Rig r("wanted");
  cal::Date day{2026, 12, 24};
  Ts t = cal::from_et(day, 13 * 60 + 7);
  FileLevel2Source src(r.prod_root, day);
  Level2Source &l2 = src;
  l2.want("XRX", t);
  CHECK(!fs::exists(level2_wanted_path(r.prod_root, day)));
  CHECK(level2_wanted(r.prod_root, day, t).empty());
  // the setting on: a depth run (here a dry run, no key, no call) sets the flag the cores' side reads
  r.file(r.prod_root + "/etc/webull_depth.json", J{{"schema", "webull_depth/1"}, {"wanted_list", true}}.dump());
  std::ostringstream o1, e1;
  CHECK_EQ(depth_shadow_command({"--dry-run", "--symbols", "SPY"}, r.repo, r.prod_root, r.osa, t, o1, e1), 0);
  CHECK(level2_wanted_on(r.prod_root));
  l2.want("RGP", t);
  l2.want("XRX", t + 60);
  CHECK(level2_wanted(r.prod_root, day, t + 60) == std::vector<std::string>({"XRX", "RGP"}));
  CHECK(level2_wanted(r.prod_root, day, t + 60 + kLevel2WantedKeepSec) == std::vector<std::string>({"XRX"}));   // RGP's want is old
  CHECK(level2_wanted(r.prod_root, day, t + 61 + kLevel2WantedKeepSec).empty());
  // the setting off again: the next depth run removes the flag, the cores stop writing
  r.file(r.prod_root + "/etc/webull_depth.json", J{{"schema", "webull_depth/1"}, {"wanted_list", false}}.dump());
  CHECK_EQ(depth_shadow_command({"--dry-run", "--symbols", "SPY"}, r.repo, r.prod_root, r.osa, t, o1, e1), 0);
  CHECK(!level2_wanted_on(r.prod_root));
}

// The manager job is shipped disabled at the old OSA's cadence, and is not one of the feed test's jobs
TEST(job_disabled_and_not_in_the_feed_test) {
  J j;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/jobs.json", j));
  int found = 0;
  for(const J &job : j["jobs"])
    if(job.value("name", "") == "webull_depth_shadow") {
      found++;
      CHECK_EQ(job["enabled"], J(false));
      CHECK_EQ(job["every_min"], J(1));
      CHECK_EQ(job["command"], (J{"osa", "broker", "depth-shadow"}));
      CHECK(!job.value("not_in_build", "").empty());
    }
  CHECK_EQ(found, 1);
}

TEST_MAIN()

// Level 2 trading (docs/level2.md): each level 2 read writes its derived numbers (ratios and percents: no price,
// size, level or count) to var/level2/<day>.jsonl; a rate refusal stops the run and backs off 120 s
TEST(level2_metrics_and_rate_backoff) {
  Json m = depth_metrics(parse_depth(book(50, 300, 100), 50));
  CHECK_EQ(m.value("full_book", ""), std::string("buyers_strong"));
  CHECK(std::abs(m.value("ratio", 0.0) - 3.0) < 1e-9);
  CHECK(std::abs(m.value("near_ratio", 0.0) - 2.8571) < 1e-3);   // within 2%: 20 bid levels (9.99-9.80) x 300 over 21 ask levels (10.01-10.21) x 100
  CHECK(std::abs(m.value("spread_pct", 0.0) - 0.2) < 1e-3);
  for(const char *k : {"price", "size", "bids", "asks", "levels"}) CHECK(!m.contains(k));
  CHECK(!depth_metrics(parse_depth(book(1), 50)).contains("ratio"));   // one level a side: no full-book ratio
  Rig r("l2metrics");
  r.switch_to("view");
  r.network(true);
  DepthOptions o;
  DepthRunOptions ro = r.opts({"abc", "def"});
  run_depth_shadow(ro, o, r.env(), r.stub(book(50, 100, 300)));
  std::string p = level2_metrics_path(r.prod_root, cal::iso(cal::to_et(ro.now).date));
  std::vector<J> lines = read_jsonl(p);
  CHECK_EQ(lines.size(), size_t(2));
  CHECK_EQ(lines[0].value("symbol", ""), std::string("ABC"));
  CHECK_EQ(lines[0].value("full_book", ""), std::string("sellers_strong"));
  CHECK_EQ(lines[0].value("t", Ts(0)), ro.now);
  std::string text = slurp(p);
  CHECK(text.find("9.99") == std::string::npos && text.find("10.01") == std::string::npos);   // no price kept
  // a rate refusal: the run stops, nothing more is asked until the back-off ends
  Rig b("l2backoff");
  b.switch_to("view");
  b.network(true);
  int calls = 0;
  DepthTransport refuse = [&](const Json &, const std::vector<std::pair<std::string, std::string>> &) -> Json {
    calls++;
    throw BrokerError("too many requests", "rate", 429);
  };
  DepthRun run = run_depth_shadow(b.opts({"abc", "def", "ghi"}), o, b.env(), refuse);
  CHECK_EQ(calls, 1);
  CHECK(run.error.find("backing off") != std::string::npos);
  J bo;
  CHECK(read_json(level2_backoff_path(b.prod_root), bo));
  DepthRunOptions soon = b.opts({"abc"});
  soon.now += 60;
  run = run_depth_shadow(soon, o, b.env(), b.stub(book(50)));
  CHECK_EQ(b.calls, 0);
  CHECK(run.error.find("backing off") != std::string::npos);
  DepthRunOptions after = b.opts({"abc"});
  after.now += kRateBackoffSec + 1;
  run_depth_shadow(after, o, b.env(), b.stub(book(50)));
  CHECK_EQ(b.calls, 1);
}

// A501: a symbol Webull refuses as INVALID_SYMBOL (BRK-B on 12/24) is not a failure: kept in the day's list, not
// asked again that day, while the other symbols are still read
TEST(level2_not_a_webull_symbol_is_skipped) {
  DepthOptions o;
  Rig r("l2notsym");
  r.switch_to("view");
  r.network(true);
  std::vector<std::string> asked;
  DepthTransport t = [&](const Json &req, const std::vector<std::pair<std::string, std::string>> &) -> Json {
    std::string s = req.dump();
    asked.push_back(s);
    if(s.find("BRK-B") != std::string::npos)
      throw BrokerError("depth: ServerException: HTTP Status: 417, Code: INVALID_SYMBOL, Msg: The symbol does not exist in the category.", "reject", 417);
    return book(50);
  };
  DepthRunOptions ro = r.opts({"abc", "brk-b", "def"});
  DepthRun run = run_depth_shadow(ro, o, r.env(), t);
  CHECK_EQ(asked.size(), static_cast<size_t>(3));
  CHECK_EQ(run.reads.size(), static_cast<size_t>(3));
  int ok = 0, nots = 0;
  for(const auto &d : run.reads) {
    if(d.ok) ok++;
    if(d.not_a_symbol) {
      nots++;
      CHECK_EQ(d.symbol, std::string("BRK-B"));
    }
  }
  CHECK_EQ(ok, 2);
  CHECK_EQ(nots, 1);
  J ns;
  CHECK(read_json(level2_not_symbols_path(r.prod_root, cal::iso(cal::to_et(ro.now).date)), ns));
  CHECK(ns.dump().find("BRK-B") != std::string::npos);
  // the next run that day: BRK-B is not asked, the others are
  asked.clear();
  DepthRunOptions next = r.opts({"abc", "brk-b", "def"});
  next.now += 60;
  run = run_depth_shadow(next, o, r.env(), t);
  CHECK_EQ(asked.size(), static_cast<size_t>(2));
  for(const auto &a : asked) CHECK(a.find("BRK-B") == std::string::npos);
  // any other refusal is still a failure
  CHECK(!depth_not_a_symbol("reject", "HTTP 400 bad request"));
  CHECK(!depth_not_a_symbol("auth", "INVALID_SYMBOL"));
  CHECK(depth_not_a_symbol("reject", "Code: INVALID_SYMBOL"));
}

// The open day positions first: the managers' day_symbols files
TEST(level2_day_position_symbols) {
  Rig r("l2held");
  r.file(r.prod_root + "/var/cores/day_symbols.json", J{{"schema", "day_symbols/1"}, {"symbols", {"abc", "DEF"}}}.dump());
  r.file(r.prod_root + "/var/cores/day_symbols_ai.json", J{{"schema", "day_symbols/1"}, {"symbols", {"DEF", "XYZ", "bad sym"}}}.dump());
  std::vector<std::string> s = day_position_symbols(r.prod_root);
  CHECK_EQ(s.size(), size_t(3));
  CHECK_EQ(s[0], std::string("ABC"));
  CHECK_EQ(s[2], std::string("XYZ"));
  CHECK(day_position_symbols(r.base + "/none").empty());
}

// The read order of a run: 1) open positions, 2) the day AI candidates, 3) the day list in turn, 4) the hold AI ideas;
// never more than max_symbols (the rate window: 60 reads a minute at most), no repeats
TEST(level2_depth_symbols_priority_and_cap) {
  std::vector<std::string> held{"aaa", "BBB"}, ai{"BBB", "CCC", "DDD"}, list{"DDD", "EEE", "FFF", "GGG", "HHH"};
  std::vector<std::string> s = depth_symbols(held, ai, list, 2, 0);
  CHECK(s == std::vector<std::string>({"AAA", "BBB"}));   // the positions fill a small cap
  s = depth_symbols(held, ai, list, 4, 0);
  CHECK(s == std::vector<std::string>({"AAA", "BBB", "CCC", "DDD"}));   // then the AI candidates, before the day list
  s = depth_symbols(held, ai, list, 6, 0);
  CHECK_EQ(s.size(), size_t(6));
  CHECK(std::vector<std::string>(s.begin(), s.begin() + 4) == std::vector<std::string>({"AAA", "BBB", "CCC", "DDD"}));
  CHECK(s[4] == "EEE" && s[5] == "FFF");   // DDD is not read twice
  std::vector<std::string> next = depth_symbols(held, ai, list, 6, 60);
  CHECK(next[4] == "GGG" && next[5] == "HHH");   // the day list in turn, minute by minute
  CHECK_EQ(depth_symbols(held, ai, list, 50, 0).size(), size_t(8));   // all of them when the cap allows
  std::vector<std::string> many;
  for(int i = 0; i < 80; i++) many.push_back("S" + std::to_string(i));
  CHECK_EQ(depth_symbols(many, many, many, 50, 0, many).size(), size_t(50));
  // 4) the hold AI ideas last, only with the room the day list leaves
  std::vector<std::string> hold{"HHH", "III", "JJJ"};
  s = depth_symbols(held, ai, list, 9, 0, hold);
  CHECK(s == std::vector<std::string>({"AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG", "HHH", "III"}));
  s = depth_symbols(held, ai, list, 7, 0, hold);
  CHECK_EQ(s.size(), size_t(7));
  CHECK(std::find(s.begin(), s.end(), "III") == s.end());   // a short cap: the day list first, no hold idea
}

// The AI cores' candidates: the newest context of today of each ai_trader / hold_ai core; no other model, no other day
TEST(level2_ai_candidate_symbols) {
  Rig r("l2ai");
  cal::Date day;
  CHECK(cal::parse_date("2026-12-23", day));
  r.file(r.prod_root + "/cores/ai_trader/core.json", J{{"model", "ai_trader"}}.dump());
  r.file(r.prod_root + "/cores/ai_trader/2026-12-23/ai/context_2026_12_23_10_00_00.json", J{{"candidates", {{{"ticker", "old"}}}}}.dump());
  r.file(r.prod_root + "/cores/ai_trader/2026-12-23/ai/context_2026_12_23_10_05_00.json",
         J{{"candidates", {{{"ticker", "abc"}}, {{"ticker", "bad sym"}}, {{"ticker", "DEF"}}}}}.dump());
  r.file(r.prod_root + "/cores/ai_trader/2026-12-22/ai/context_2026_12_22_15_00_00.json", J{{"candidates", {{{"ticker", "YDAY"}}}}}.dump());
  r.file(r.prod_root + "/cores/tam_ai/core.json", J{{"model", "hold_ai"}}.dump());
  r.file(r.prod_root + "/cores/tam_ai/hold/ai/2026-12-23/context_2026_12_23_09_40_20.json",
         J{{"ideas", {{{"ticker", "DEF"}}, {{"ticker", "BRK-B"}}}}}.dump());
  r.file(r.prod_root + "/cores/public/core.json", J{{"model", "sip_rules"}}.dump());
  r.file(r.prod_root + "/cores/public/2026-12-23/ai/context_2026_12_23_10_05_00.json", J{{"candidates", {{{"ticker", "RULE"}}}}}.dump());
  std::vector<std::string> s = ai_candidate_symbols(r.prod_root, day);
  CHECK(s == std::vector<std::string>({"ABC", "DEF", "BRK-B"}));
  CHECK(ai_candidate_symbols(r.prod_root, day, "ai_trader") == std::vector<std::string>({"ABC", "DEF"}));
  CHECK(ai_candidate_symbols(r.prod_root, day, "hold_ai") == std::vector<std::string>({"DEF", "BRK-B"}));
  CHECK(ai_candidate_symbols(r.base + "/none", day).empty());
}
