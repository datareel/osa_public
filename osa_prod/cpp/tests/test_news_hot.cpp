// SPDX-License-Identifier: GPL-3.0-or-later
// test_news_hot: the news/hot files OTT reads (news_hot.h), against the old OSA's own code on a recorded day.
// fixtures/news/hot: the bars1m cache of 149 stocks (12/11 15:30-20:00, 12/14), snapshots rebuilt from those bars
// (12/11 post passes every 10 minutes, the 12/14 premarket from 04:01), overnight snapshots rebuilt from the old OSA's
// overnight files (12/11 and 12/13 evenings), the store lines and facts the gap plan and the runners read.
// expected/: what the old OSA's pm_trigger.h and runners.h wrote for the same passes (their Alpaca / Yahoo reads
// pointed at the same files; generator and harness in fixtures/news/hot/tools). recorded/: the old OSA's own files.
#include <array>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <vector>

#include "calendar.h"
#include "json_io.h"
#include "news_hot.h"
#include "news_hot_list.h"
#include "picks.h"
#include "test_main.h"

using namespace osa;
using namespace osa::news;
using namespace osa::news::hot;
namespace fs = std::filesystem;

static const std::string FX = std::string(OSA_BUILD_REPO) + "/tests/fixtures/news/hot";

namespace {

std::string slurp(const std::string &p) {
  std::string t;
  read_text(p, t);
  return t;
}
OJ parse(const std::string &t) { return OJ::parse(t); }

// field-equal: same keys in the same order, same strings / booleans / nulls, numbers equal to 1e-9 (relative);
// `skip` keys are not compared; differences go to `why`
bool same(const OJ &a, const OJ &b, const std::string &at, std::string &why, const std::vector<std::string> &skip = {}) {
  if(a.is_number() && b.is_number()) {
    double x = a.get<double>(), y = b.get<double>();
    if(std::fabs(x - y) <= 1e-9 * std::max(1.0, std::fabs(y))) return true;
    why = at + ": " + a.dump() + " vs " + b.dump();
    return false;
  }
  if(a.type() != b.type()) {
    why = at + ": " + a.dump().substr(0, 80) + " vs " + b.dump().substr(0, 80);
    return false;
  }
  if(a.is_object()) {
    std::vector<std::string> ka, kb;
    for(auto it = a.begin(); it != a.end(); ++it) ka.push_back(it.key());
    for(auto it = b.begin(); it != b.end(); ++it) kb.push_back(it.key());
    if(ka != kb) {
      why = at + ": keys " + OJ(ka).dump() + " vs " + OJ(kb).dump();
      return false;
    }
    for(auto &k : ka) {
      if(std::find(skip.begin(), skip.end(), k) != skip.end()) continue;
      if(!same(a[k], b[k], at + "." + k, why, skip)) return false;
    }
    return true;
  }
  if(a.is_array()) {
    if(a.size() != b.size()) {
      why = at + ": " + std::to_string(a.size()) + " vs " + std::to_string(b.size()) + " entries";
      return false;
    }
    for(size_t i = 0; i < a.size(); i++)
      if(!same(a[i], b[i], at + "[" + std::to_string(i) + "]", why, skip)) return false;
    return true;
  }
  if(a != b) {
    why = at + ": " + a.dump().substr(0, 80) + " vs " + b.dump().substr(0, 80);
    return false;
  }
  return true;
}

Bars flat(Ts s0, int from, int to, double c, double v, double vw) {
  Bars b;
  for(int i = from; i < to; i++) b.push_back({s0 + i * 60, c, c, c, c, v, vw});
  return b;
}

// the fixture's passes run by osa_prod into root; the runner documents kept by name
std::map<std::string, OJ> run_fixture(const std::string &root) {
  FileMarket m(FX + "/bars", FX + "/snapshots", FX + "/assets.json");
  OJ facts = load_facts(FX + "/facts.json");
  OJ cfg = defaults();
  std::map<std::string, OJ> runners;
  for(auto &p : parse(slurp(FX + "/passes.json"))) {
    double at = p["at"].get<double>();
    Ts now = static_cast<Ts>(at);
    std::string kind = p["kind"];
    if(kind == "runners") {
      runners[p["name"].get<std::string>()] = detect_runners(root, runner_inputs(FX + "/items", now, OJ::object()), facts, OJ::object(), m, at);
      continue;
    }
    CatalystFn cat = [&](const std::string &sym, const std::string &since) { return store_catalyst(FX + "/items", sym, since, now); };
    FloatFn flt = [&](const std::string &sym) {
      const OJ &f = facts.contains(sym) ? facts[sym] : OJ();
      return f.is_object() && f.contains("float_shares") && f["float_shares"].is_number() ? f["float_shares"].get<double>() : 0.0;
    };
    PassResult r = pass(root, now, cfg, kind, m, cat, flt, true);
    CHECK(r.error.empty());
  }
  return runners;
}

}  // namespace

TEST(trigger_rule_as_old_osas_canned_bars) {
  OJ cfg = defaults();
  const Ts s0 = 1796720400;
  {   // a quiet stock, then a 10 % pop on 10x its volume with $60K traded: fires
    Bars b = flat(s0, 0, 60, 1.00, 2000, 1.00), p = flat(s0, 60, 65, 1.10, 11000, 1.08);
    b.insert(b.end(), p.begin(), p.end());
    Eval e = evaluate(b, 1.10, 1.00, s0, s0 + 65 * 60, cfg);
    CHECK(e.trigger);
    CHECK(e.recent > 0.09 && e.ratio > 3);
  }
  {   // the same pop on $10K: no fire
    Bars b = flat(s0, 0, 60, 1.00, 200, 1.00), p = flat(s0, 60, 65, 1.10, 1800, 1.08);
    b.insert(b.end(), p.begin(), p.end());
    CHECK(!evaluate(b, 1.10, 1.00, s0, s0 + 65 * 60, cfg).trigger);
  }
  {   // a 04:00 gapper: no bars before the lookback, every print is new volume
    Bars b = {{s0, 1.40, 1.40, 1.40, 1.40, 30000, 1.40}, {s0 + 60, 1.45, 1.45, 1.45, 1.45, 20000, 1.44}};
    Eval e = evaluate(b, 1.45, 1.00, s0, s0 + 120, cfg);
    CHECK(e.trigger && e.moving);
    CHECK_EQ(e.ratio, 99.0);
  }
  {   // down on the day: no fire on a bounce
    Bars b = flat(s0, 0, 60, 0.80, 2000, 0.80), p = flat(s0, 60, 65, 0.90, 30000, 0.90);
    b.insert(b.end(), p.begin(), p.end());
    CHECK(!evaluate(b, 0.90, 1.00, s0, s0 + 65 * 60, cfg).trigger);
  }
  CHECK_EQ(window_of("04:00-09:30,16:00-20:00", 4 * 60), std::string("pre"));
  CHECK_EQ(window_of("04:00-09:30,16:00-20:00", 9 * 60 + 30), std::string(""));
  CHECK_EQ(window_of("04:00-09:30,16:00-20:00", 19 * 60 + 59), std::string("post"));
  CHECK_EQ(window_of("09:30-16:00", 10 * 60), std::string("regular"));
  // A446: 12/24 closes at 13:00 and its after-hours session ends at 17:00; 12/23 is a whole day
  const cal::Date half{2026, 12, 24}, whole{2026, 12, 23};
  const std::string w = "04:00-09:30,09:30-16:00,16:00-20:00";
  CHECK_EQ(window_of(w, 12 * 60 + 59, half), std::string("regular"));
  CHECK_EQ(window_of(w, 13 * 60, half), std::string("post"));
  CHECK_EQ(window_of(w, 16 * 60 + 59, half), std::string("post"));
  CHECK_EQ(window_of(w, 17 * 60, half), std::string(""));
  CHECK_EQ(window_of(w, 13 * 60, whole), std::string("regular"));
  CHECK_EQ(window_of(w, 19 * 60, whole), std::string("post"));
  CHECK_EQ(session_phase(cal::from_et(half, 13 * 60 + 5)), std::string("post"));
  CHECK_EQ(session_phase(cal::from_et(whole, 13 * 60 + 5)), std::string("regular"));
}

TEST(fired_state_is_read_back_from_the_triggers_file) {
  std::string root = osa_test::scratch("hot_fired");
  std::string p = root + "/pm.jsonl";
  std::ofstream(p) << "{\"symbol\": \"ABC\", \"last\": 2.0, \"time\": \"2026-12-14T09:10:00Z\", \"n\": 1}\n"
                   << "{\"symbol\": \"OLD\", \"last\": 2.0, \"time\": \"2026-12-11T21:10:00Z\", \"n\": 1}\n";
  auto f = fired_from(p, "2026-12-14");
  OJ cfg = defaults();
  Ts t = 0;
  cal::parse_time("2026-12-14T09:10:00Z", t);
  CHECK(f.count("ABC") && !f.count("OLD"));
  CHECK(!may_fire(f, "ABC", 2.2, t + 3600, cfg));    // not 15 % higher
  CHECK(!may_fire(f, "ABC", 2.4, t + 300, cfg));     // not 10 minutes later
  CHECK(may_fire(f, "ABC", 2.4, t + 600, cfg));
  CHECK(may_fire(f, "NEW", 1.0, t, cfg));
  f["ABC"].n = 3;
  CHECK(!may_fire(f, "ABC", 9.0, t + 3600, cfg));    // 3 a symbol a day
}

TEST(indent1_is_pythons) {
  OJ d = OJ::parse(R"({"a": 1, "b": [], "c": [{"x": 1.5, "y": null}], "d": {}, "e": "é"})");
  CHECK_EQ(py_dumps_indent1(d), std::string("{\n \"a\": 1,\n \"b\": [],\n \"c\": [\n  {\n   \"x\": 1.5,\n   \"y\": null\n  }\n ],\n"
                                            " \"d\": {},\n \"e\": \"\\u00e9\"\n}"));
}

TEST(no_live_snapshots_without_the_market_data_port) {
  std::string root = osa_test::scratch("hot_live");
  FileMarket live(FX + "/bars", "", "");
  Ts now = cal::from_et(cal::Date{2026, 12, 14}, 4 * 60 + 5);
  PassResult r = pass(root, now, defaults(), "minute", live, nullptr, nullptr, true);
  CHECK(r.error.find("market data port") != std::string::npos);
  CHECK(!fs::exists(root + "/news/hot/pm_triggers.jsonl"));
}

TEST(every_file_field_equal_to_old_osas_on_the_recorded_day) {
  std::string root = osa_test::scratch("hot_parity");
  auto runners = run_fixture(root);
  std::string exp = FX + "/expected", hot = root + "/news/hot", why;
  // pm_triggers.jsonl: line by line
  {
    std::istringstream a(slurp(hot + "/pm_triggers.jsonl")), b(slurp(exp + "/pm_triggers.jsonl"));
    std::string la, lb;
    int n = 0;
    while(std::getline(b, lb)) {
      CHECK(std::getline(a, la));
      bool ok = same(parse(la), parse(lb), "pm_triggers line " + std::to_string(++n), why);
      if(!ok) std::cerr << why << "\n";
      CHECK(ok);
    }
    CHECK(!std::getline(a, la));
    CHECK(n >= 20);
    std::cerr << "pm_triggers.jsonl: " << n << " fires field-equal\n";
  }
  // ah_watch (after hours, closes, overnight) and the gap plan: every file the old OSA wrote, and no other
  for(const char *sub : {"ah_watch", "gap_plan"}) {
    int files = 0;
    for(auto &e : fs::directory_iterator(exp + "/" + sub)) {
      std::string name = e.path().filename().string(), mine = hot + "/" + sub + "/" + name;
      if(name == "overnight_2026-12-11.json") {   // A98: a Friday night has no overnight session; the old OSA's worker
        CHECK(!fs::exists(mine));                 // scanned it by the clock (an empty file), osa_prod skips it
        CHECK(parse(slurp(e.path().string()))["symbols"].empty());
        continue;
      }
      CHECK(fs::exists(mine));
      OJ a = parse(slurp(mine)), b = parse(slurp(e.path().string()));
      if(std::string(sub) == "gap_plan") {   // the folder differs; the file names must not
        CHECK_EQ(fs::path(a["after_hours_file"].get<std::string>()).filename(), fs::path(b["after_hours_file"].get<std::string>()).filename());
        CHECK_EQ(fs::path(a["overnight_file"].get<std::string>()).filename(), fs::path(b["overnight_file"].get<std::string>()).filename());
        CHECK(!b["ranked"].empty());
      }
      bool ok = same(a, b, name, why, {"after_hours_file", "overnight_file"});
      if(!ok) std::cerr << why << "\n";
      CHECK(ok);
      files++;
    }
    int mine = 0;
    for(auto &e : fs::directory_iterator(hot + "/" + sub)) mine += e.is_regular_file();
    CHECK_EQ(mine, files);
    std::cerr << sub << ": " << files << " files field-equal\n";
  }
  // runners.json: the evening and the premarket pass ("seconds" is the pass's own run time)
  for(auto &kv : runners) {
    OJ b = parse(slurp(exp + "/" + kv.first));
    bool ok = same(kv.second, b, kv.first, why, {"seconds"});
    if(!ok) std::cerr << why << "\n";
    CHECK(ok);
    std::cerr << kv.first << ": " << b["runners"].size() << " runners of " << b["candidates"] << " candidates, field-equal\n";
  }
  CHECK_EQ(runners.size(), static_cast<size_t>(2));
  // the file written last is the evening's: the text is Python's json.dumps(indent=1)
  CHECK_EQ(slurp(hot + "/runners.json").substr(0, 3), std::string("{\n "));
}

TEST(runners_go_on_the_bus_once_a_day) {   // A206
  std::string root = osa_test::scratch("hot_runner_bus");
  FileMarket m(FX + "/bars", FX + "/snapshots", FX + "/assets.json");
  OJ facts = load_facts(FX + "/facts.json");
  double at = 1797296368.29685;   // the fixture's evening runner pass
  Ts now = static_cast<Ts>(at);
  OJ doc = detect_runners(root, runner_inputs(FX + "/items", now, OJ::object()), facts, OJ::object(), m, at);
  std::set<std::string> want;
  for(auto &x : doc["runners"]) want.insert(x["Ticker"].get<std::string>());
  CHECK(!want.empty());
  auto spikes = [&] {
    std::vector<std::string> v;
    for(auto &l : read_jsonl(root + "/news/bus/events.jsonl"))
      if(l["kind"] == "spike" && l["source"] == "runner_detector") {
        CHECK(l["rating"] == "runner");
        CHECK_EQ(l["title"].get<std::string>(), l["symbols"][0].get<std::string>() + ": a runner (volume and price spike)");
        v.push_back(l["symbols"][0].get<std::string>());
      }
    return v;
  };
  std::vector<std::string> first = spikes();
  CHECK(std::set<std::string>(first.begin(), first.end()) == want);
  CHECK_EQ(first.size(), want.size());
  CHECK_EQ(first.front(), doc["runners"][0]["Ticker"].get<std::string>());   // the highest score first
  // the next pass the same day (its own process: the sent list is read back from the bus): nothing again
  detect_runners(root, runner_inputs(FX + "/items", now + 60, OJ::object()), facts, OJ::object(), m, at + 60);
  CHECK_EQ(spikes().size(), want.size());
  CHECK(runner_spikes_sent(root, now) == want);
  CHECK(runner_spikes_sent(root, now + 86400).empty());   // another day: none sent yet
  // bus off: the file only
  std::string quiet = osa_test::scratch("hot_runner_bus_off");
  detect_runners(quiet, runner_inputs(FX + "/items", now, OJ::object()), facts, OJ::object(), m, at, false);
  CHECK(!fs::exists(quiet + "/news/bus/events.jsonl"));
}

TEST(what_ott_reads_is_there) {
  std::string root = osa_test::scratch("hot_ott");
  run_fixture(root);
  std::string hot = root + "/news/hot";
  // runners_scan.h: runners.json "at" (its first 10 = the session day), runners[].Ticker / Last / Runner_Score /
  // Runner_Reasons; gap_plan/<YYYY-MM-DD>.json (15 characters) "made", ranked[].symbol; ah_watch/<day>.json and
  // overnight_<day>.json (26 characters) symbols {first, close, day, dollars}; pm_triggers lines trigger, symbol,
  // time, day, phase
  OJ r = parse(slurp(hot + "/runners.json"));
  CHECK(r["at"].is_string() && r["at"].get<std::string>().size() == 20);
  for(auto &x : r["runners"])
    CHECK(x["Ticker"].is_string() && x["Last"].is_number() && x["Runner_Score"].is_number() && x["Runner_Reasons"].is_string());
  int plans = 0, overnight = 0, ah = 0;
  for(auto &e : fs::directory_iterator(hot + "/gap_plan")) {
    CHECK_EQ(e.path().filename().string().size(), static_cast<size_t>(15));
    OJ g = parse(slurp(e.path().string()));
    CHECK(g["made"].is_string());
    for(auto &x : g["ranked"]) CHECK(x["symbol"].is_string());
    plans++;
  }
  for(auto &e : fs::directory_iterator(hot + "/ah_watch")) {
    std::string n = e.path().filename().string();
    if(n.rfind("closes_", 0) == 0) continue;
    if(n.rfind("overnight_", 0) == 0) {
      // the old OSA's name, overnight_YYYY-MM-DD.json: 25 characters. OTT's reader (runners_scan.h:534) wants 26, so it
      // skips the old OSA's files today as well: an OTT bug, reported; osa_prod keeps the old OSA's name
      CHECK_EQ(n.size(), static_cast<size_t>(25));
      overnight++;
    } else ah++;
    for(auto &s : parse(slurp(e.path().string()))["symbols"])
      CHECK(s["first"].is_string() && s["close"].is_number() && s["day"].is_number() && s["dollars"].is_number());
  }
  CHECK(plans == 1 && overnight == 1 && ah == 1);   // A98: the Sunday night only (Friday 12/11 has no session)
  for(auto &l : read_jsonl(hot + "/pm_triggers.jsonl"))
    CHECK(l["trigger"] == true && l["symbol"].is_string() && l["time"].is_string() && l["day"].is_number() && l["phase"].is_string());
  // the bus: one spike event a fire, one gap_plan event; the wake file names the last
  int spikes = 0, plan_events = 0;
  for(auto &l : read_jsonl(root + "/news/bus/events.jsonl")) {
    spikes += l["kind"] == "spike" && l["source"] == "pm_trigger_1m";
    plan_events += l["kind"] == "gap_plan" && l["source"] == "pm_gap_plan";
  }
  CHECK_EQ(spikes, static_cast<int>(read_jsonl(hot + "/pm_triggers.jsonl").size()));
  CHECK_EQ(plan_events, 1);
  J w;
  CHECK(read_json(root + "/news/bus/wake", w) && w.contains("kind"));
}

TEST(gap_plan_from_old_osas_own_watch_files) {
  // the old OSA's real ah_watch/2026-12-11.json and overnight_2026-12-13.json, the 04:01 snapshots rebuilt from the
  // cache: the plan's after-hours / overnight rows (symbol, moves, from, catalyst, float, the points but the
  // premarket move's and the float, which facts.json has changed since) match the old OSA's gap_plan/2026-12-14.json
  std::string root = osa_test::scratch("hot_recorded");
  fs::create_directories(root + "/news/hot/ah_watch");
  fs::copy_file(FX + "/recorded/2026-12-11.json", root + "/news/hot/ah_watch/2026-12-11.json");
  fs::copy_file(FX + "/recorded/overnight_2026-12-13.json", root + "/news/hot/ah_watch/overnight_2026-12-13.json");
  FileMarket m(FX + "/bars", FX + "/snapshots", FX + "/assets.json");
  OJ facts = load_facts(FX + "/facts.json");
  Ts now = cal::from_et(cal::Date{2026, 12, 14}, 4 * 60 + 1) + 11;
  CatalystFn cat = [&](const std::string &sym, const std::string &since) { return store_catalyst(FX + "/items", sym, since, now); };
  FloatFn flt = [&](const std::string &sym) {
    return facts.contains(sym) && facts[sym].contains("float_shares") ? facts[sym]["float_shares"].get<double>() : 0.0;
  };
  PassResult r = pass(root, now, defaults(), "minute", m, cat, flt, false);
  CHECK(r.error.empty() && r.gap_plan.is_object());
  OJ rec = parse(slurp(FX + "/recorded/gap_plan_2026-12-14.json"));
  std::map<std::string, OJ> mine;
  for(auto &x : r.gap_plan["ranked"]) mine[x["symbol"].get<std::string>()] = x;
  int compared = 0;
  std::string why;
  for(auto &x : rec["ranked"]) {
    OJ from = OJ::array();
    for(auto &f : x["from"])
      if(f != "04:00 prints") from.push_back(f);
    if(from.empty()) continue;   // a 04:00 prints row: its snapshot is not in the cache
    std::string sym = x["symbol"];
    CHECK(mine.count(sym));
    if(!mine.count(sym)) continue;
    const OJ &a = mine[sym];
    for(const char *k : {"after_hours", "overnight", "catalyst"}) {   // float: facts.json has changed since 04:01
      bool ok = same(a[k], x[k], sym + "." + k, why);
      if(!ok) std::cerr << why << "\n";
      CHECK(ok);
    }
    OJ fa = OJ::array();
    for(auto &f : a["from"])
      if(f != "04:00 prints") fa.push_back(f);
    CHECK(fa == from);
    CHECK(same(a["points"]["catalyst"], x["points"]["catalyst"], sym, why));
    compared++;
  }
  std::cerr << "gap plan 2026-12-14: " << compared << " after-hours / overnight rows field-equal with the old OSA's file\n";
  CHECK(compared >= 10);
}

TEST(live_snapshots_from_the_market_data_port) {
  // <output root>/market/snapshots/<feed>/<epoch>.json: Alpaca's document plus "_source" (skipped); the newest at or
  // before now, refused when older than max_age_sec
  std::string d = osa_test::scratch("hot_live_snaps");
  std::filesystem::create_directories(d + "/sip");
  std::ofstream(d + "/sip/1797000000.json")
      << R"({"_source": "alpaca_sip", "AAA": {"latestTrade": {"p": 5.5, "t": "2026-12-11T14:59:00Z"},)"
         R"( "dailyBar": {"t": "2026-12-11T05:00:00Z", "c": 5.5, "v": 100000, "vw": 5.2}, "prevDailyBar": {"c": 4.0}}})";
  FileMarket m("", d, d + "/assets.json");
  m.max_age_sec = 600;
  std::map<std::string, Snap> s;
  std::string why;
  CHECK(m.snapshots("sip", 1797000300, s, why));
  CHECK_EQ(s.size(), size_t(1));
  CHECK(s.count("AAA") && s["AAA"].prev_c == 4.0 && s["AAA"].last == 5.5);
  s.clear();
  CHECK(!m.snapshots("sip", 1797000601, s, why));
  CHECK(why.find("older than 600 s") != std::string::npos);
  CHECK(!m.snapshots("boats", 1797000300, s, why));
}

TEST(boats_waits_outside_the_overnight_session_and_before_its_first_snapshots) {
  // the old OSA's worker runs the overnight scan only 20:00-04:00 ET; osa_prod's job runs all day: before 20:00, and in the
  // session's first kBoatsWaitSec while the newest boats snapshots are the last session's (or none), the pass is ok
  // with a "waiting" note and writes nothing; after that a missing or stale snapshot is still an error
  std::string root = osa_test::scratch("hot_boats_wait"), snaps = root + "/snaps";
  fs::create_directories(snaps + "/boats");
  fs::create_directories(root + "/news/hot/ah_watch");
  std::ofstream(root + "/news/hot/ah_watch/closes_2026-12-15.json") << R"({"AAA": 4.0})";
  const cal::Date d{2026, 12, 15};
  Ts last_night = cal::from_et(cal::Date{2026, 12, 15}, 3 * 60 + 55);   // the last session's last snapshot
  std::ofstream(snaps + "/boats/" + std::to_string(last_night) + ".json") << R"({"AAA": {"latestTrade": {"p": 4.0}}})";
  FileMarket m("", snaps, "");
  m.max_age_sec = 600;
  auto run = [&](Ts now) { return pass(root, now, defaults(), "boats", m, nullptr, nullptr, false); };
  for(int minute : {4 * 60, 12 * 60, 19 * 60 + 55}) {   // outside the session: waiting, exit 0
    PassResult r = run(cal::from_et(d, minute));
    CHECK(r.error.empty());
    CHECK(r.note.find("waiting: the overnight session") != std::string::npos);
  }
  {   // 20:05: no snapshot of this session yet (the newest is this morning's): waiting
    PassResult r = run(cal::from_et(d, 20 * 60 + 5));
    CHECK(r.error.empty());
    CHECK(r.note.find("no boats snapshots since") != std::string::npos);
  }
  {   // 20:11 (past the wait): the morning's snapshot is stale, an error again
    PassResult r = run(cal::from_et(d, 20 * 60 + 11));
    CHECK(r.note.empty());
    CHECK(r.error.find("older than 600 s") != std::string::npos);
  }
  CHECK(!fs::exists(root + "/news/hot/ah_watch/overnight_2026-12-15.json"));
  {   // the session's first snapshot at 20:02: the 20:05 pass scans it
    Ts t = cal::from_et(d, 20 * 60 + 2);
    std::ofstream(snaps + "/boats/" + std::to_string(t) + ".json")
        << R"({"AAA": {"latestTrade": {"p": 5.0, "t": "2026-12-16T01:02:00Z"}, "dailyBar": {"t": "2026-12-16T01:00:00Z", "c": 5.0, "v": 100000, "vw": 5.0}}})";
    PassResult r = run(cal::from_et(d, 20 * 60 + 5));
    CHECK(r.error.empty() && r.note.empty());
    CHECK_EQ(r.scanned, 1L);
    CHECK(fs::exists(root + "/news/hot/ah_watch/overnight_2026-12-15.json"));
  }
  {   // 03:00 the next morning, the 20:02 snapshot 7 h old: stale when one is expected
    PassResult r = run(cal::from_et(cal::Date{2026, 12, 16}, 3 * 60));
    CHECK(r.error.find("older than 600 s") != std::string::npos);
  }
  {   // a new day's dir with no file at all, past the wait: the error names the missing snapshots
    std::string root2 = osa_test::scratch("hot_boats_none");
    fs::create_directories(root2 + "/snaps/boats");
    fs::create_directories(root2 + "/news/hot/ah_watch");
    std::ofstream(root2 + "/news/hot/ah_watch/closes_2026-12-15.json") << R"({"AAA": 4.0})";
    FileMarket m2("", root2 + "/snaps", "");
    CHECK(pass(root2, cal::from_et(d, 20 * 60 + 3), defaults(), "boats", m2, nullptr, nullptr, false).note.find("waiting") == 0);
    PassResult r = pass(root2, cal::from_et(d, 20 * 60 + 30), defaults(), "boats", m2, nullptr, nullptr, false);
    CHECK(r.error.find("no boats snapshots at or before") != std::string::npos);
  }
}

TEST(boats_skips_a_night_with_no_overnight_session) {
  // A98, the 12/19 feed test: Friday 20:00 to Sunday 20:00 and the night before a holiday the overnight venue does
  // not trade and the snapshots job asks nothing: the pass is ok with a "skipped: no overnight session" note and
  // writes nothing; Sunday night (before Monday) a stale snapshot is an error again
  std::string root = osa_test::scratch("hot_boats_closed"), snaps = root + "/snaps";
  fs::create_directories(snaps + "/boats");
  fs::create_directories(root + "/news/hot/ah_watch");
  for(const char *d : {"2026-12-18", "2026-12-19", "2026-12-20", "2026-12-21", "2026-12-24"})
    std::ofstream(root + "/news/hot/ah_watch/closes_" + std::string(d) + ".json") << R"({"AAA": 4.0})";
  Ts thu_night = cal::from_et(cal::Date{2026, 12, 16}, 21 * 60 + 45);   // the 12/19 test's newest: 2026-12-16T02:45Z
  std::ofstream(snaps + "/boats/" + std::to_string(thu_night) + ".json") << R"({"AAA": {"latestTrade": {"p": 4.0}}})";
  FileMarket m("", snaps, "");
  m.max_age_sec = 600;
  auto run = [&](int y, int mo, int d, int minute) {
    return pass(root, cal::from_et(cal::Date{y, mo, d}, minute), defaults(), "boats", m, nullptr, nullptr, false);
  };
  for(auto t : std::vector<std::array<int, 4>>{{2026, 12, 18, 21 * 60}, {2026, 12, 19, 55}, {2026, 12, 19, 85},
                                               {2026, 12, 19, 22 * 60}, {2026, 12, 20, 2 * 60}, {2026, 12, 24, 21 * 60},
                                               {2026, 12, 25, 3 * 60}}) {
    PassResult r = run(t[0], t[1], t[2], t[3]);
    CHECK(r.error.empty());
    CHECK(r.note.find("skipped: no overnight session") == 0);
  }
  CHECK(run(2026, 12, 19, 55).note.find("2026-12-19 is not a trading day") != std::string::npos);
  CHECK(run(2026, 12, 24, 21 * 60).note.find("2026-12-25 is not a trading day") != std::string::npos);
  {   // Sunday 21:00 (Monday is a trading day): the session is open, the old snapshot is an error
    PassResult r = run(2026, 12, 20, 21 * 60);
    CHECK(r.note.empty());
    CHECK(r.error.find("older than 600 s") != std::string::npos);
  }
  {   // Monday 21:00 too
    PassResult r = run(2026, 12, 21, 21 * 60);
    CHECK(r.error.find("older than 600 s") != std::string::npos);
  }
  for(const char *d : {"2026-12-18", "2026-12-19", "2026-12-24"}) CHECK(!fs::exists(root + "/news/hot/ah_watch/overnight_" + std::string(d) + ".json"));
}

// ---- A197: the hot picks of the news hot path, against the old OSA's own request lines
namespace {
namespace P = osa::lists::picks;
const std::string PICKS = std::string(OSA_BUILD_REPO) + "/cpp/tests/fixtures/";
std::string sor(const OJ &o, const char *k) { return o.is_object() && o.contains(k) && o[k].is_string() ? o[k].get<std::string>() : ""; }
std::vector<OJ> ordered_lines(const std::string &path) {   // each line in its own key order
  std::vector<OJ> out;
  std::istringstream in(slurp(path));
  std::string l;
  while(std::getline(in, l))
    if(!l.empty()) out.push_back(OJ::parse(l));
  return out;
}
std::vector<OJ> real_picks(const std::string &file, const std::string &source, const std::string &day) {
  std::vector<OJ> out;
  for(auto &q : ordered_lines(PICKS + file))
    if(sor(q, "source") == source && sor(q, "created").rfind(day, 0) == 0) out.push_back(q);
  return out;
}
std::string iso_et(Ts t) { return cal::et_iso(t); }
}  // namespace

// the old OSA's 12/18 fires (its news/hot/pm_triggers.jsonl lines of that day, 88 fires in 47 passes) through osa_prod's
// selection: the best 5 of a pass by dollars traded, no pick after the close, 30 an hour; the 40 picks, their order
// and reasons equal the old OSA's manual:pm_trigger lines of 12/18, each made within two minutes of its pass (the 04:01 pass with its gap plan took a minute)
TEST(trigger_picks_as_old_osa_made_them_2026_12_18) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// the gap plan's picks: the old OSA's own plan files of 12/14 and 12/18 (its top 8) give its manual:gap_plan lines
TEST(gap_plan_picks_as_old_osa_made_them) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// a live pass writes the picks into root/picks (the fixture's 12/14 premarket: its fires and its 04:01 gap plan);
// the budget is read back from the picks folder; a replay (picks off) writes none
TEST(minute_passes_write_the_hot_picks) {
  std::string root = osa_test::scratch("hot_picks"), plain = osa_test::scratch("hot_no_picks");
  FileMarket m(FX + "/bars", FX + "/snapshots", FX + "/assets.json");
  OJ facts = load_facts(FX + "/facts.json");
  OJ cfg = defaults();
  cfg["pm_max_picks_per_hour"] = 4;
  size_t fires = 0, picked = 0;
  for(auto &p : parse(slurp(FX + "/passes.json"))) {
    if(p["kind"] != "minute") continue;
    Ts now = static_cast<Ts>(p["at"].get<double>());
    if(cal::to_et(now).date.d != 14) continue;   // the premarket passes
    CatalystFn cat = [&](const std::string &sym, const std::string &since) { return store_catalyst(FX + "/items", sym, since, now); };
    FloatFn flt = [&](const std::string &sym) {
      const OJ &f = facts.contains(sym) ? facts[sym] : OJ();
      return f.is_object() && f.contains("float_shares") && f["float_shares"].is_number() ? f["float_shares"].get<double>() : 0.0;
    };
    PassResult r = pass(root, now, cfg, "minute", m, cat, flt, false, true);
    CHECK(r.error.empty() && r.picks_error.empty());
    fires += r.triggers.size();
    OJ moving = parse(slurp(root + "/news/hot/movers_1m.json"));   // A474
    CHECK(moving["movers"] == r.movers && moving["updated"].get<double>() == static_cast<double>(now) && moving["phase"] == r.phase);
    picked += r.picks.size();
    pass(plain, now, cfg, "minute", m, cat, flt, false, false);
  }
  CHECK(!fs::exists(plain + "/picks"));
  auto reqs = P::read_requests(root + "/picks", nullptr);
  CHECK_EQ(reqs.size(), picked);
  size_t trig = 0, gap = 0;
  for(auto &q : reqs) {
    std::string src = sor(q, "source");
    trig += src == "manual:pm_trigger";
    gap += src == "manual:gap_plan";
    CHECK_EQ(q["priority"].get<long long>(), 3LL);
    CHECK_EQ(sor(q, "expires_at"), std::string("2026-12-14T20:00:00"));
  }
  OJ plan = parse(slurp(root + "/news/hot/gap_plan/2026-12-14.json"));
  CHECK_EQ(gap, plan["top"].size());
  CHECK(trig > 0 && trig < fires);
  // the budget of 4 in any hour, across passes (read back from the folder)
  for(auto &q : reqs) {
    if(sor(q, "source") != "manual:pm_trigger") continue;
    P::Naive t = *P::parse_naive(sor(q, "created"));
    CHECK(P::adds_since(reqs, "manual:pm_trigger", t, 3600) <= 4);
  }
  CHECK(fs::exists(root + "/picks/active.json"));
  std::cerr << "12/14 premarket: " << fires << " fires, " << trig << " trigger picks (budget 4 an hour), " << gap << " gap plan picks\n";
}

// the news hot picks (worker.h wake + add_pick): the wake rules on osa_prod's hot list
TEST(news_hot_list_picks_follow_the_wake_rules) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A257: the gap plan's catalyst on osa_prod's own store ("subjects": [] on every item): every gap plan entry of 12/21 and
// 12/22 had catalyst score 0.0 with real news in the store. fixtures/news/store_osa_2026-12-22: the live 12/22 lines for
// CGEM and PEPG. PEPG's own up_lot item ("PepGen (PEPG) Stock Soars 19.4% in Premarket Trading") scores 3; a roundup
// naming PEPG among 10 tickers is not about it.
TEST(a257_gap_plan_catalyst_on_the_osa_store) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A479: the feed follows the stocks with strong fresh news (up or down), newest first, each once
TEST(a479_stocks_in_the_news_go_to_the_feed) {
  Ts now = 0;
  CHECK(osa::cal::parse_time("2026-12-22T15:00:00Z", now));
  auto e = [](const char *sym, const char *rating, const char *at) { return OJ{{"symbol", sym}, {"rating", rating}, {"published", at}}; };
  OJ list{{"items", OJ::array({e("AAA", "up_lot", "2026-12-22T14:59:00Z"), e("BBB", "up_little", "2026-12-22T14:58:00Z"),
                               e("CCC", "dumped", "2026-12-22T14:00:00Z"), e("AAA", "explode", "2026-12-22T13:30:00Z"),
                               e("OLD", "explode", "2026-12-22T12:00:00Z")})}};
  OJ moving = e("MOV", "up_little", "2026-12-22T14:00:00Z");
  moving["rating_after"] = "up_lot";
  list["items"].push_back(moving);
  CHECK(news_feed_symbols(list, now) == (std::vector<std::string>{"AAA", "CCC", "MOV"}));
  CHECK_EQ(news_feed_symbols(list, now, 120, 1).size(), static_cast<size_t>(1));
  CHECK(news_feed_symbols(OJ(), now).empty());
  std::string prod_root = osa_test::scratch("a479"), text;
  CHECK(write_news_symbols(prod_root, {"AAA"}) && osa::read_text(prod_root + "/var/news/news_symbols.json", text));
  CHECK(text.find("news_symbols/1") != std::string::npos);
}

// The re-check of the reaction watches (news_hot_list.h recheck_watches; the old OSA worker.h recheck_react, check.h
// react_read). Monday 2026-12-21 (EST, UTC-5): the items are published 10:00 ET and seen 10:01 ET (t0); the window
// ends 10:00 + react_window_min 60 = 11:00. The bars are the market feed's bars1m files, read by FileMarket.
namespace {
const cal::Date kRecheckDay{2026, 12, 21};
Ts et_at(int minute, int sec = 0) { return cal::from_et(kRecheckDay, minute, sec); }
// bars1m/<day>/<SYM>.json as the market feed writes it
void write_bars(const std::string &dir, const std::string &sym, const Bars &bars) {
  OJ a = OJ::array();
  for(const hot::Bar &b : bars) a.push_back(OJ{{"t", iso_utc(b.t)}, {"o", b.o}, {"h", b.h}, {"l", b.l}, {"c", b.c}, {"v", b.v}, {"vw", b.vw}});
  CHECK(atomic_write(dir + "/2026-12-21/" + sym + ".json", a.dump()));
}
std::string watch_item(const std::string &id, const std::string &sym) {
  return OJ{{"id", id}, {"symbols", OJ::array({sym})}, {"time", iso_utc(et_at(10 * 60))}, {"fetched", iso_utc(et_at(10 * 60 + 1))},
            {"title", sym + " beats estimates " + id}, {"rating", "up_little"}, {"rating_rule", "beat"}, {"rating_conf", 0.2},
            {"apis", OJ::array({"finviz"})}, {"tags", OJ::array()}}.dump() + "\n";
}
// UPP: 09:30-10:00 (31 bars) at 10.00 on 1000 shares (vwap 10); 10:01 at 10.10 on 3000 (vwap 10.10); 10:02 at 10.35
// on 6000 (vwap 10.30); 10:03-11:29 back at 9.90 on 1000. FLAT: 09:30-11:29 at 10.00 on 1000 (vwap 10).
// Hand calculation for UPP, t0 10:01: base = the 10:00 close 10.00; the 30 minutes before t0 (09:31-10:00, 30 bars)
// hold 30000 shares: 1000 a minute.
//   10:01 bar: move 10.10 / 10 - 1 = 1.0% (< 3%); volume 3000 / max(1000 x 1, 2000) = 1.5x; dollars 3000 x 10.10 = 30300
//   10:02 bar: move 10.35 / 10 - 1 = 3.5% (>= 3%); volume (3000 + 6000) / max(1000 x 2, 2000) = 4.5x (>= 2);
//              dollars 30300 + 6000 x 10.30 = 92100 (>= 50000): promoted at the bar's end, 10:03
// FLAT, the window's 59 bars 10:01-10:59: move 0, volume 59000 / max(1000 x 59, 2000) = 1.0x, dollars 59 x 10000 = 590000
std::string recheck_fixture(const std::string &name) {
  std::string root = osa_test::scratch(name);
  Ts s0 = et_at(9 * 60 + 30);
  Bars up = flat(s0, 0, 31, 10.00, 1000, 10.00);
  up.push_back({et_at(10 * 60 + 1), 10.10, 10.10, 10.10, 10.10, 3000, 10.10});
  up.push_back({et_at(10 * 60 + 2), 10.35, 10.35, 10.35, 10.35, 6000, 10.30});
  for(const hot::Bar &b : flat(s0, 33, 120, 9.90, 1000, 9.90)) up.push_back(b);
  write_bars(root + "/bars1m", "UPP", up);
  write_bars(root + "/bars1m", "FLAT", flat(s0, 0, 120, 10.00, 1000, 10.00));
  // newest first by id order in the list does not matter here: all are published at 10:00
  CHECK(atomic_write(root + "/items/2026-12-21.jsonl", watch_item("a", "UPP") + watch_item("b", "FLAT") + watch_item("c", "NOB")));
  return root;
}
OJ recheck_pass(const std::string &root, Ts now, const HotListSettings &s) {
  OJ doc = build_hot_list(root + "/items", OJ::object(), now, s);
  Ts from = 0;
  std::vector<std::string> syms = recheck_symbols(doc, now, s, from);
  FileMarket m(root + "/bars1m", "", "");
  recheck_watches(doc, syms.empty() ? std::map<std::string, Bars>() : m.bars(syms, from, now), now, s);
  return doc;
}
const OJ *entry_of(const OJ &doc, const std::string &key) {
  for(const OJ &e : doc["items"])
    if(e.value("key", "") == key) return &e;
  return nullptr;
}
bool near(const OJ &v, double x) { return v.is_number() && std::fabs(v.get<double>() - x) < 1e-9; }
HotListSettings recheck_on() {
  HotListSettings s;
  s.recheck = true;
  return s;
}
}  // namespace

// (a) off, as shipped: the list is the one of before, byte for byte, with bars that would promote UPP
TEST(recheck_off_leaves_the_hot_list_as_before) {
  std::string root = recheck_fixture("recheck_off");
  Ts now = et_at(10 * 60 + 30);
  HotListSettings off;
  CHECK(!off.recheck);
  OJ before = build_hot_list(root + "/items", OJ::object(), now);
  OJ doc = before;
  Ts from = 0;
  CHECK(recheck_symbols(doc, now, off, from).empty());
  FileMarket m(root + "/bars1m", "", "");
  CHECK(recheck_watches(doc, m.bars({"UPP", "FLAT", "NOB"}, et_at(9 * 60), now), now, off).is_null());
  CHECK_EQ(doc.dump(1), before.dump(1));
  CHECK_EQ(recheck_pass(root, now, off).dump(1), before.dump(1));
  CHECK_EQ(before["items"].size(), (size_t)3);   // the three watches, up_little
  for(const OJ &e : before["items"]) CHECK(!e.contains("rating_after") && !e.contains("recheck"));
  // the repo's etc/news_hot.json ships it off; a bad kind is refused
  WakePickSettings w;
  HotListSettings hs;
  std::string why;
  CHECK(load_wake_settings(root + "/no_osa_etc", OSA_BUILD_REPO, w, why, &hs));
  CHECK(!hs.recheck);
  CHECK_EQ(hs.recheck_max, 20);
  std::string prod_root = osa_test::scratch("recheck_settings");
  CHECK(atomic_write(prod_root + "/etc/news_hot.json", "{\"recheck\": true, \"recheck_max\": 5, \"recheck_min_move\": 0.05}"));
  CHECK(load_wake_settings(prod_root, OSA_BUILD_REPO, w, why, &hs));
  CHECK(hs.recheck);
  CHECK_EQ(hs.recheck_max, 5);
  CHECK(std::fabs(hs.recheck_min_move - 0.05) < 1e-12);
  CHECK(atomic_write(prod_root + "/etc/news_hot.json", "{\"recheck\": \"yes\"}"));
  CHECK(!load_wake_settings(prod_root, OSA_BUILD_REPO, w, why, &hs));
  CHECK(!load_wake_settings(prod_root, OSA_BUILD_REPO, w, why));   // checked without a list too
}

// (b) a watch whose stock rose 3.5% on 4.5x its volume pace and 92100 traded: up_lot from the 10:02 bar on
TEST(recheck_promotes_a_watch_the_stock_answered) {
  std::string root = recheck_fixture("recheck_promote");
  // 10:02:30: the 10:02 bar is not closed yet (it ends 10:03): only 10:01 read, 1.0%: waiting
  OJ early = recheck_pass(root, et_at(10 * 60 + 2, 30), recheck_on());
  CHECK(!entry_of(early, "a:UPP")->contains("rating_after"));
  CHECK(early["recheck"]["waiting"] == OJ::array({"a:UPP", "b:FLAT", "c:NOB"}));
  // 10:30: promoted at the 10:02 bar's end, though UPP fell back to 9.90 after it (the first bar that met the rule)
  OJ doc = recheck_pass(root, et_at(10 * 60 + 30), recheck_on());
  const OJ *e = entry_of(doc, "a:UPP");
  CHECK(e != nullptr);
  if(e) {
    CHECK_EQ((*e)["rating"].get<std::string>(), std::string("up_little"));
    CHECK_EQ((*e)["rating_after"].get<std::string>(), std::string("up_lot"));
    CHECK_EQ((*e)["check"]["verdict"].get<std::string>(), std::string("upgrade"));
    const OJ &r = (*e)["recheck"];
    CHECK_EQ(r["at"].get<std::string>(), iso_utc(et_at(10 * 60 + 3)));
    CHECK(near(r["move"], 0.035));
    CHECK(near(r["dollars"], 92100));
    CHECK(near(r["volume_ratio"], 4.5));
    CHECK(near(r["minutes"], 2));
    CHECK(near(r["base"], 10.0));
    CHECK(near(r["price"], 10.35));
  }
  CHECK(doc["recheck"]["promoted"] == OJ::array({"a:UPP"}));
  CHECK_EQ(doc["recheck"]["checked"].get<int>(), 3);
  // a promoted watch is a strong stock for the feed and a hot pick like any up_lot entry
  CHECK(news_feed_symbols(doc, et_at(10 * 60 + 30)) == std::vector<std::string>{"UPP"});
  // the same bars give the same list (a restart, a replay)
  CHECK_EQ(recheck_pass(root, et_at(10 * 60 + 30), recheck_on()).dump(1), doc.dump(1));
  // a 4% rule: 3.5% is not enough (the best close, 10.35, is 3.5% up)
  HotListSettings four = recheck_on();
  four.recheck_min_move = 0.04;
  CHECK(!entry_of(recheck_pass(root, et_at(10 * 60 + 30), four), "a:UPP")->contains("rating_after"));
}

// (c) a watch whose stock did not move: waiting inside the window (to 11:00), after it confirmed as it was (the old OSA:
// up_little, kept, with its last read); a stock with no bars is kept as before (no read, unmarked)
TEST(recheck_confirms_a_watch_the_window_passed_without_a_reaction) {
  std::string root = recheck_fixture("recheck_confirm");
  OJ in_window = recheck_pass(root, et_at(10 * 60 + 59, 59), recheck_on());
  CHECK(entry_of(in_window, "b:FLAT") != nullptr);
  CHECK(!entry_of(in_window, "b:FLAT")->contains("rating_after"));
  CHECK(in_window["recheck"]["waiting"] == OJ::array({"b:FLAT", "c:NOB"}));
  CHECK(!entry_of(in_window, "b:FLAT")->contains("recheck"));
  OJ after = recheck_pass(root, et_at(11 * 60), recheck_on());
  const OJ *flat_e = entry_of(after, "b:FLAT");
  CHECK(flat_e != nullptr);   // kept, as it was
  if(flat_e) {
    CHECK_EQ((*flat_e)["rating"].get<std::string>(), std::string("up_little"));
    CHECK(!flat_e->contains("rating_after"));
    CHECK((*flat_e)["check"].is_null());
    const OJ &r = (*flat_e)["recheck"];
    CHECK_EQ(r["verdict"].get<std::string>(), std::string("confirmed"));
    CHECK_EQ(r["at"].get<std::string>(), iso_utc(et_at(11 * 60)));   // the window end
    CHECK(near(r["move"], 0));
    CHECK(near(r["dollars"], 590000));
    CHECK(near(r["volume_ratio"], 1.0));
    CHECK(near(r["minutes"], 59));
    CHECK(near(r["base"], 10.0));
    CHECK(near(r["price"], 10.0));
  }
  CHECK(entry_of(after, "a:UPP") != nullptr);   // promoted before: stays
  const OJ *nob = entry_of(after, "c:NOB");
  CHECK(nob != nullptr && !nob->contains("recheck"));   // no bars at all: as before
  CHECK(after["recheck"]["no_bars"] == OJ::array({"c:NOB"}));
  CHECK_EQ(after["recheck"]["confirmed"].size(), (size_t)1);
  if(after["recheck"]["confirmed"].size() == 1) {
    const OJ &d = after["recheck"]["confirmed"][0];
    CHECK_EQ(d["key"].get<std::string>(), std::string("b:FLAT"));
    CHECK(near(d["move"], 0));
    CHECK(near(d["dollars"], 590000));
    CHECK(near(d["volume_ratio"], 1.0));
    CHECK(near(d["minutes"], 59));
  }
  CHECK_EQ(after["items"].size(), (size_t)3);
  // the next pass gives the same (the confirmation is the bars', not a state)
  CHECK_EQ(recheck_pass(root, et_at(11 * 60 + 5), recheck_on())["items"].dump(1), after["items"].dump(1));
}

// (d) at most recheck_max watches a pass, in the list's order: with 1, only the first is checked, the others stay
// as they were (no promotion, no confirmation) and are named in over_cap
TEST(recheck_respects_the_cap) {
  std::string root = recheck_fixture("recheck_cap");
  HotListSettings one = recheck_on();
  one.recheck_max = 1;
  Ts now = et_at(11 * 60 + 10);
  OJ plain = build_hot_list(root + "/items", OJ::object(), now, one);
  std::vector<std::string> order;
  for(const OJ &e : plain["items"]) order.push_back(e["key"].get<std::string>());
  CHECK_EQ(order.size(), (size_t)3);
  Ts from = 0;
  CHECK_EQ(recheck_symbols(plain, now, one, from).size(), (size_t)1);
  CHECK_EQ(from, et_at(10 * 60 + 1) - 1800);   // 30 minutes before t0
  CHECK(order == (std::vector<std::string>{"a:UPP", "b:FLAT", "c:NOB"}));   // all published 10:00: the store's order
  // 11:10, after the window: a:UPP (the first) is promoted; b:FLAT would be confirmed and c:NOB marked no_bars, but they
  // are past the cap: kept as they were
  OJ doc = recheck_pass(root, now, one);
  CHECK_EQ(doc["recheck"]["checked"].get<int>(), 1);
  CHECK(doc["recheck"]["promoted"] == OJ::array({"a:UPP"}));
  CHECK(doc["recheck"]["over_cap"] == OJ::array({"b:FLAT", "c:NOB"}));
  CHECK(doc["recheck"]["confirmed"].empty() && doc["recheck"]["no_bars"].empty());
  CHECK_EQ(doc["items"].size(), (size_t)3);
  CHECK(*entry_of(doc, "b:FLAT") == plain["items"][1]);
  CHECK(*entry_of(doc, "c:NOB") == plain["items"][2]);
  OJ none = recheck_pass(root, now, [] { HotListSettings s = recheck_on(); s.recheck_max = 0; return s; }());
  CHECK_EQ(none["recheck"]["checked"].get<int>(), 0);
  CHECK_EQ(none["recheck"]["over_cap"].size(), (size_t)3);
  OJ base = build_hot_list(root + "/items", OJ::object(), now);
  CHECK(none["items"] == base["items"]);
}

TEST_MAIN()
