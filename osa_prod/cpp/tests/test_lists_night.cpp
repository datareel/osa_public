// SPDX-License-Identifier: GPL-3.0-or-later
// test_lists_night: the overnight list (docs/lists.md "Overnight list"). The parity gate is the old OSA's 22:30 night run
// of 2026-12-14 (fixtures/night_2026-12-14): its CSV, full CSV and website fragment against osa_prod's build from the same
// inputs (the hot list, the evening's after-hours lists) with the old OSA's own reads (the recorded planner: the broker
// view, the after-hours bars, the plan levels and the daily reads, taken from the old OSA's full CSV of that run).
// Computed by osa_prod and checked: the candidates, the price floors, the night score and its news / technical points, the
// technical check and its texts, the gate, the ranking, the CSV files and the HTML, byte for byte.
#include <chrono>
#include <cmath>
#include <ctime>
#include <filesystem>
#include <set>

#include "calendar.h"
#include "json_io.h"
#include "night_list.h"
#include "night_provider.h"
#include "news_hot_list.h"
#include "night_service.h"
#include "test_main.h"

using namespace osa;
using namespace osa::lists;
namespace N = osa::lists::night;
namespace fs = std::filesystem;

namespace {

const std::string FIX = std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/fixtures/night_2026-12-14";
const Ts RUN = 1797305403;   // 2026-12-14 22:30:03 ET

std::string slurp(const std::string &p) {
  std::string t;
  read_text(p, t);
  return t;
}

void set_mtime(const std::string &path, Ts t) {
  auto sys = std::chrono::system_clock::time_point(std::chrono::seconds(t));
  fs::last_write_time(path, fs::file_time_type::clock::now() + (sys - std::chrono::system_clock::now()));
}

// the after-hours lists as the old OSA had them that evening (written 20:01:52; a checkout's mtime is today)
std::string reports_copy(const std::string &name) {
  std::string dir = osa_test::scratch(name) + "/reports";
  fs::create_directories(dir);
  for(const char *f : {"sip_daytrade_top10_post.csv", "sip_movers_post.csv"}) {
    fs::copy_file(FIX + "/osa_data/screeners/sip/reports/" + f, dir + "/" + f);
    set_mtime(dir + "/" + f, 1797296512);
  }
  return dir;
}

N::NightPlanner planner(const std::string &csv_text) {
  N::NightPlanner p;
  std::string why;
  CHECK(N::recorded_planner(csv_text, p, why));
  return p;
}

}  // namespace

TEST(night_list_parity_2026_12_14_2230) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(night_window_and_session_day) {
  auto at = [](int y, int m, int d, int hh, int mm) { return cal::from_et(cal::Date{y, m, d}, hh * 60 + mm); };
  CHECK(N::in_night(at(2026, 12, 14, 22, 30)));                 // Monday night
  CHECK(N::in_night(at(2026, 12, 15, 2, 0)));                   // still Monday's evening
  CHECK(!N::in_night(at(2026, 12, 15, 4, 0)));
  CHECK(!N::in_night(at(2026, 12, 14, 19, 59)));
  CHECK(!N::in_night(at(2026, 12, 18, 21, 0)));                 // Friday: no session on Saturday
  CHECK(N::in_night(at(2026, 12, 20, 21, 0)));                  // Sunday night before Monday
  CHECK(!N::in_night(at(2026, 12, 24, 21, 0)));                 // the evening before a holiday
  CHECK_EQ(cal::iso(cal::civil_from_days(N::session_day(at(2026, 12, 15, 2, 0)))), std::string("2026-12-15"));
  CHECK_EQ(N::generated_text(RUN), std::string("Mon Dec 14, 2026 10:30 PM ET"));
}

TEST(night_checks_and_verdict) {
  N::Settings s;
  J row = {{"Session_Move", 0.02}, {"ADR_Pct", 0.05}, {"RSI_14", 60.0}, {"Direction", "Bullish"}};
  // quotes: up from the 8 PM base 10.00 to 10.40 and holding most of it; higher lows over 6 quotes
  std::vector<double> path = {10.05, 10.10, 10.20, 10.30, 10.40, 10.35};
  J v = N::verdict(N::night_checks(row, s, path, 10.0), s);
  CHECK_EQ(v["Tech_Checks"].get<std::string>(), std::string("vwap=na;hold=pass;rvol=na;higher_lows=pass;extension=pass;rsi=pass;trend=pass"));
  CHECK_EQ(v["Tech_Passed"].get<std::string>(), std::string("5/5"));
  CHECK_EQ(v["Tech_Reasons"].get<std::string>(),
           std::string("Holding gains, higher lows, room to 5x ADR (0.7x now), RSI 60, daily trend up"));
  CHECK(v["Tech_Pass"].get<bool>());
  // gave it back, overextended, overheated, bearish
  row = {{"ADR_Pct", 0.001}, {"RSI_14", 90.0}, {"Direction", "Bearish"}};
  v = N::verdict(N::night_checks(row, s, {10.0, 11.0, 10.1}, 10.0), s);
  CHECK(!v["Tech_Pass"].get<bool>());
  CHECK_EQ(v["Tech_Refusal"].get<std::string>(),
           std::string("technical check failed: gave back the session's gains (holds 10%), extended 10.0x ADR > 5x, RSI 90 > 85, "
                       "daily trend bearish"));
  // nothing known: not enough data
  v = N::verdict(N::night_checks(J::object(), s, {}, J()), s);
  CHECK_EQ(v["Tech_Refusal"].get<std::string>(), std::string("insufficient technical data (0 of 3 checks have data)"));
  CHECK_EQ(v["Tech_Reasons"].get<std::string>(), std::string("No technical confirmation yet"));
  CHECK_EQ(N::move_points(J(0.25)), 15.0);
  CHECK_EQ(N::move_points(J(0.03)), 5.0);
  CHECK_EQ(N::move_points(J(0.001)), 2.0);
  CHECK_EQ(N::move_points(J(-0.1)), 0.0);
  CHECK_EQ(N::move_points(J()), 0.0);
}

TEST(night_after_hours_read) {
  std::vector<N::IntradayBar> bars = {{100, 955, 0, 0, 0, 9.0, 1000}, {101, 955, 0, 0, 0, 10.0, 1000}, {101, 960, 0, 0, 0, 10.5, 300},
                                      {101, 1195, 0, 0, 0, 11.0, 200}, {101, 1200, 0, 0, 0, 12.0, 50}};
  J ah = N::after_hours_from_bars(bars);
  CHECK_EQ(ah["AH_Last"].get<double>(), 11.0);
  CHECK_EQ(ah["AH_Volume"].get<long long>(), 500LL);
  CHECK_EQ(ah["AH_Change"].get<double>(), 11.0 / 10.0 - 1);
  CHECK_EQ(ah["AH_Day"].get<std::string>(), std::string("1970-04-12"));
  CHECK(N::after_hours_from_bars({{1, 600, 0, 0, 0, 1, 1}}).empty());
}

TEST(night_hot_candidates_fresh_up_latest) {
  Ts now = RUN;
  J doc = {{"items",
            J::array({{{"symbol", "aaa"}, {"rating_after", "up_lot"}, {"published", "2026-12-14T20:00:00Z"}, {"run_prob", 0.1}},
                      {{"symbol", "AAA"}, {"rating_after", "up_little"}, {"published", "2026-12-15T01:00:00Z"}, {"run_prob", "0.2"}},
                      {{"symbol", "OLD"}, {"rating", "explode"}, {"published", "2026-12-12T20:00:00Z"}},
                      {{"symbol", "LATER"}, {"rating", "explode"}, {"published", "2026-12-12T20:00:00Z"}, {"fresh_at", "2026-12-16T09:00:00Z"}},
                      {{"symbol", "NOW"}, {"rating", "explode"}, {"published", "2026-12-12T20:00:00Z"}, {"fresh_at", "2026-12-14T09:00:00Z"}},
                      {{"symbol", "DOWN"}, {"rating_after", "down_lot"}, {"published", "2026-12-15T01:00:00Z"}},
                      {{"symbol", "A;B"}, {"rating_after", "up_lot"}, {"published", "2026-12-15T01:00:00Z"}}})}};
  J c = N::hot_candidates(doc, now);
  CHECK_EQ(c.size(), (size_t)2);
  CHECK_EQ(c["AAA"]["News_Hot_Rating"].get<std::string>(), std::string("up_little"));   // the latest published item
  CHECK_EQ(c["AAA"]["Run_Prob"].get<double>(), 0.2);
  CHECK(c.contains("NOW"));
}

TEST(night_build_with_quotes_history_and_gate) {
  J hot = {{"items", J::array({{{"symbol", "AAA"}, {"rating_after", "up_lot"}, {"published", "2026-12-15T01:00:00Z"}, {"run_prob", 0.5}},
                               {{"symbol", "BBB"}, {"rating_after", "up_lot"}, {"published", "2026-12-15T01:00:00Z"}},
                               {{"symbol", "CCC"}, {"rating_after", "up_lot"}, {"published", "2026-12-15T01:00:00Z"}},
                               {{"symbol", "PNY"}, {"rating_after", "up_lot"}, {"published", "2026-12-15T01:00:00Z"}}})}};
  N::NightPlanner p;
  p.view = [](const std::vector<std::string> &) {
    N::View v;
    v.supported = {{"AAA", true}, {"BBB", true}, {"CCC", false}, {"PNY", true}};
    v.quotes = {{"AAA", 10.6}, {"BBB", 20.0}, {"PNY", 0.5}};
    return v;
  };
  p.after_hours = [](const std::string &t) {
    return J{{"AH_Last", t == "PNY" ? 0.5 : 10.0}, {"AH_Change", 0.01}, {"AH_Volume", 1000}, {"AH_Day", "2026-12-14"}, {"Bars_Source", "test"}};
  };
  p.levels = [](const J &row) { return J{{"Reference_Price", row["AH_Last"]}, {"Buy_Start", 10.0}, {"Stop_Exit", 9.5}, {"Sell_Target_1", 11.0}}; };
  p.daily = [](const std::string &t) { return t == "BBB" ? J{{"RSI_14", 95.0}} : J{{"RSI_14", 50.0}, {"ADR_Pct", 0.05}, {"Direction", "Sideways"}}; };
  std::vector<J> history = {J::parse(R"({"time": "x", "quotes": {"AAA": {"q": 10.2, "base": 10.0}}})")};
  N::Build b = N::build(hot, osa_test::scratch("night_build"), history, N::Settings(), p, RUN);
  // CCC: not traded overnight; BBB: refused by the gate; PNY ($0.50) stays: a news pick's floor is $0.01
  CHECK_EQ(b.rows.size(), (size_t)2);
  CHECK_EQ(b.rows[0]["Ticker"].get<std::string>(), std::string("AAA"));   // run probability first
  CHECK_EQ(b.rows[0]["Reference_Source"].get<std::string>(), std::string("overnight quote"));
  CHECK_EQ(b.rows[0]["Night_Score"].get<double>(), 56.0);                // 60 x 0.5 + 18 + 8 (+6%)
  CHECK_EQ(b.rows[0]["Tech_Checks"].get<std::string>(), std::string("vwap=na;hold=pass;rvol=na;higher_lows=na;extension=pass;rsi=pass;trend=pass"));
  CHECK_EQ(b.rows[1]["Ticker"].get<std::string>(), std::string("PNY"));
  bool refused = false;
  for(auto &l : b.log) refused = refused || l.find("night BBB refused: technical check failed: RSI 95 > 85") != std::string::npos;
  CHECK(refused);
  CHECK_EQ(N::history_line(b.rows, RUN),
           std::string("{\"time\": \"2026-12-14T22:30:03-05:00\", \"quotes\": {\"AAA\": {\"q\": 10.6, \"base\": 10.0}, \"PNY\": {\"q\": 0.5, \"base\": 0.5}}}\n"));
  // the empty list's fragment
  CHECK(N::html({}, RUN).find("No overnight setups yet tonight.") != std::string::npos);
}

// etc/sip_plan.json legacy_columns false (one entry per position, CHANGELOG D20): the public CSV and its internal twin
// leave out Add_Price; every other byte of each row is the legacy file's. The full CSV (osa_prod's own folder) keeps it.
TEST(night_list_one_entry_drops_add_price) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- A154: the live planner from osa_prod's own files (boats snapshots, the bar caches, the news store, the movers) ----
namespace {

std::string iso_utc(Ts t) {
  std::time_t tt = (std::time_t)t;
  std::tm g{};
  gmtime_r(&tt, &g);
  char b[32];
  std::strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%SZ", &g);
  return b;
}

struct LiveRoot {
  std::string prod_root, out;
  Ts now = cal::from_et(cal::Date{2026, 12, 20}, 22 * 60);   // Sunday 22:00 ET: the night before Monday 12/21
  explicit LiveRoot(const std::string &name) {
    prod_root = osa_test::scratch(name) + "/prod_root";
    out = osa_test::scratch(name) + "/out";
    CHECK(atomic_write(prod_root + "/etc/feeds_owner.json", R"({"schema": "feeds_owner/1", "owner": "osa"})"));
    auto item = [&](const std::string &id, const std::string &syms, Ts t, const std::string &rating) {
      // an up_little item is a reaction watch only with a react rule (A155: the old OSA's hot list rules)
      return J{{"id", id}, {"symbols", J::parse(syms)}, {"time", iso_utc(t)}, {"fetched", iso_utc(t + 60)}, {"title", "item " + id},
               {"rating", rating}, {"rating_rule", rating == "up_little" ? "good words" : "rule_" + id}, {"rating_conf", 0.6}}.dump() + "\n";
    };
    std::string items = item("i1", R"(["GOOD"])", now - 7200, "up_lot") +
                        item("i2", R"(["RA", "RB", "RC", "RD"])", now - 7200, "up_lot") +   // a round-up: not about one stock
                        item("i3", R"(["OLD"])", now - 30 * 3600, "explode") +             // older than 24 hours
                        item("i4", R"(["DOWN"])", now - 3600, "down_lot") +                // not rated up
                        item("i5", R"(["NOOV"])", now - 3600, "up_little") +               // no overnight session
                        item("i6", R"(["LATE"])", now + 600, "up_lot");                    // after the run (a replay)
    CHECK(atomic_write(prod_root + "/news/items/2026-12-20.jsonl", items));
    // the boats snapshots 2 minutes before the run: GOOD traded tonight, MOVR (an overnight mover) too
    J snap = {{"GOOD", {{"latestTrade", {{"p", 10.5}, {"t", iso_utc(now - 300)}}}, {"dailyBar", {{"c", 10.5}, {"t", iso_utc(now - 3600)}}}}},
              {"MOVR", {{"latestTrade", {{"p", 2.4}, {"t", iso_utc(now - 400)}}}, {"dailyBar", {{"c", 2.4}, {"t", iso_utc(now - 3600)}}}}},
              {"QUIET", {{"latestTrade", {{"p", 5.0}, {"t", iso_utc(now - 3 * 86400)}}}}}};
    CHECK(atomic_write(out + "/market/snapshots/boats/" + std::to_string((long long)(now - 120)) + ".json", snap.dump()));
    CHECK(atomic_write(out + "/news/hot/ah_watch/overnight_2026-12-20.json",
                       J{{"evening", "2026-12-20"}, {"symbols", {{"MOVR", {{"close", 2.0}, {"last", 2.4}}}}}}.dump()));
    // the 1 minute cache: Friday 12/18, the regular session's last bar, then the after-hours session
    J m1 = J::array();
    auto bar = [&](int minute, double c, double v) {
      m1.push_back({{"t", iso_utc(cal::from_et(cal::Date{2026, 12, 18}, minute))}, {"o", c}, {"h", c}, {"l", c}, {"c", c}, {"v", v}, {"n", 1}, {"vw", c}});
    };
    bar(959, 9.8, 1000);
    bar(960, 10.0, 500);
    bar(1100, 10.1, 700);
    bar(1199, 10.2, 300);
    CHECK(atomic_write(out + "/var/osa_sip/cache/mtf/2026-12-20/GOOD.json", m1.dump()));
    // the daily cache: 120 weekdays ending Friday 12/18, an uptrend with pullbacks
    std::vector<J> days;
    long d = cal::days_from_civil(cal::Date{2026, 12, 18});
    for(int n = 0; (int)days.size() < 120; d--) {
      cal::Date dt = cal::civil_from_days(d);
      if(cal::weekday(dt) == 0 || cal::weekday(dt) == 6) continue;
      double c = 10.0 - 0.012 * n + 0.25 * std::sin(n * 0.7);
      days.insert(days.begin(), J{{"t", cal::iso(dt) + "T05:00:00Z"}, {"o", c * 0.99}, {"h", c * 1.03}, {"l", c * 0.97}, {"c", c}, {"v", 1e6}});
      n++;
    }
    CHECK(atomic_write(out + "/var/osa_sip/cache/htf/2026-12-20/GOOD.json", J{{"daily", days}, {"m60", J::array()}}.dump()));
  }
};

}  // namespace

TEST(night_live_store_candidates) {
  LiveRoot r("night_live_store");
  J doc = N::store_hot_doc(r.prod_root + "/news/items", "", r.now);
  std::set<std::string> syms;
  for(auto &e : doc["items"]) syms.insert(e["symbol"].get<std::string>());
  // the hot list keeps down ratings too (hold warnings); A273: OLD (Saturday 16:00, the weekend) is kept until a day
  // after Monday's 04:00, but the night list still judges it by its publication (30 hours: not a candidate)
  CHECK(syms == (std::set<std::string>{"GOOD", "NOOV", "DOWN", "OLD"}));
  J c = N::hot_candidates(doc, r.now);
  CHECK(c.contains("GOOD"));
  CHECK(!c.contains("OLD"));
  CHECK_EQ(c["GOOD"]["News_Hot_Rating"], J("up_lot"));
  CHECK_EQ(c["GOOD"]["News_Hot_Rule"], J("rule_i1"));
  auto mv = N::overnight_movers(r.out, cal::days_from_civil(cal::Date{2026, 12, 20}));
  CHECK_EQ(mv.size(), (size_t)1);
  CHECK(mv["MOVR"] == std::vector<std::string>{"overnight mover"});
  CHECK(N::overnight_movers(r.out, cal::days_from_civil(cal::Date{2026, 12, 19})).empty());   // not that evening's file
}

TEST(night_live_planner_reads) {
  LiveRoot r("night_live_planner");
  N::NightPlanner p;
  std::string why;
  CHECK(N::provider_planner(r.prod_root, r.out, r.now, p, why));
  N::View v = p.view({"GOOD", "MOVR", "QUIET", "NOOV"});
  CHECK(v.supported["GOOD"] && v.supported["MOVR"] && v.supported["QUIET"]);
  CHECK(!v.supported["NOOV"]);
  CHECK_EQ(v.quotes["GOOD"], 10.5);
  CHECK(!v.quotes.count("QUIET"));   // its last trade is not tonight's
  J ah = p.after_hours("GOOD");
  CHECK_EQ(ah["AH_Last"].get<double>(), 10.2);
  CHECK_EQ(ah["AH_Day"], J("2026-12-18"));
  CHECK_EQ(ah["Bars_Source"], J("1 minute cache"));
  CHECK(p.after_hours("MOVR").empty());   // not in the market feed's symbols
  J dr = p.daily("GOOD");
  CHECK(dr["RSI_14"].is_number() && dr["ADR_Pct"].is_number() && dr["Direction"].is_string());
  CHECK(p.daily("MOVR").empty());
  J lv = p.levels(J{{"Ticker", "GOOD"}, {"AH_Last", 10.5}});
  CHECK(!lv.contains("Plan_Problem"));
  CHECK_EQ(lv["Reference_Price"].get<double>(), 10.5);
  CHECK(lv["Buy_Start"].get<double>() < 10.5 && lv["Stop_Exit"].get<double>() < lv["Buy_Start"].get<double>());
  CHECK(lv["Sell_Target_2"].get<double>() > lv["Buy_Start"].get<double>());
  // the build: news + the overnight mover, NOOV left out (no overnight session); without the gate both are kept
  N::Settings s;
  s.gate = false;
  N::Build b = N::build(N::store_hot_doc(r.prod_root + "/news/items", "", r.now), r.out + "/none", {}, s, p, r.now,
                        N::overnight_movers(r.out, cal::days_from_civil(cal::Date{2026, 12, 20})));
  CHECK_EQ(b.rows.size(), (size_t)2);
  CHECK_EQ(b.rows[0]["Ticker"], J("GOOD"));   // rated up first
  CHECK_EQ(b.rows[0]["Sources"], J("news"));
  CHECK_EQ(b.rows[0]["Night_Last"].get<double>(), 10.5);
  CHECK_EQ(b.rows[0]["Reference_Source"], J("overnight quote"));
  CHECK_EQ(b.rows[1]["Ticker"], J("MOVR"));
  CHECK_EQ(b.rows[1]["Sources"], J("overnight mover"));
  bool noov = false;
  for(auto &l : b.log) noov = noov || l.find("not traded overnight: NOOV") != std::string::npos;
  CHECK(noov);
  // stale snapshots (over 15 minutes at the run) and a missing feeds owner refuse
  CHECK(!N::provider_planner(r.prod_root, r.out, r.now + 3600, p, why));
  CHECK(why.find("older than") != std::string::npos);
  fs::remove(r.prod_root + "/etc/feeds_owner.json");
  CHECK(!N::provider_planner(r.prod_root, r.out, r.now, p, why));
}

TEST(night_live_service_run) {
  LiveRoot r("night_live_service");
  N::NightOptions o;
  o.prod_data = r.prod_root;
  o.osa_data = r.out;
  o.staging = r.out;
  o.now = r.now;
  N::NightResult res = N::run(o);
  CHECK_EQ(res.rc, 0);
  CHECK(res.message.find("picks written") != std::string::npos);
  CHECK(fs::is_regular_file(N::public_csv_path(r.out)));
  CHECK(fs::is_regular_file(N::html_path(r.out)));
  CHECK(fs::is_regular_file(N::stamp_path(r.out)));
  J st;
  CHECK(read_json(r.prod_root + "/lists/status/night.json", st));
  CHECK_EQ(st["last_source"], J("live"));
  CHECK_EQ(st["last_rc"], J(0));
  fs::remove(r.prod_root + "/etc/feeds_owner.json");   // the old OSA owns the feeds: refused, nothing fetched
  CHECK_EQ(N::run(o).rc, 2);
}

// A155: the hot list from osa_prod's store with the old OSA's entry rules (news_hot_list.h)
TEST(hot_list_from_the_store_rules) {
  std::string dir = osa_test::scratch("hot_list_rules") + "/items";
  Ts now = cal::from_et(cal::Date{2026, 12, 21}, 8 * 60);   // Monday 08:00 ET
  auto item = [&](const std::string &id, const std::string &syms, Ts t, Ts seen, const std::string &rating, const std::string &rule,
                  double conf) {
    return J{{"id", id}, {"symbols", J::parse(syms)}, {"time", iso_utc(t)}, {"fetched", iso_utc(seen)}, {"title", "t" + id},
             {"rating", rating}, {"rating_rule", rule}, {"rating_conf", conf}, {"url", "u"}, {"publisher", "p"},
             {"apis", J::array({"finviz"})}, {"kind", "news"}, {"tags", J::array()}}.dump() + "\n";
  };
  std::string text = item("a", R"(["AAA"])", now - 600, now - 540, "up_lot", "surge", 0.6) +             // in
                     item("b", R"(["BBB"])", now - 600, now - 540, "up_lot", "surge", 0.3) +             // confidence under 0.5
                     item("c", R"(["CCC"])", now - 900, now - 840, "up_little", "no rule (neutral)", 0.2) +   // neutral: out
                     item("d", R"(["DDD"])", now - 900, now - 840, "up_little", "contract / launch", 0.2) +   // a reaction watch
                     item("e", R"(["EEE"])", now - 9000, now - 300, "up_little", "good words", 0.2) +   // watch seen too late
                     item("f", R"(["FFF"])", now - 1200, now - 1100, "dumped", "bankruptcy", 0.9) +       // in (down)
                     item("g", R"(["G1", "G2", "G3", "G4"])", now - 600, now - 540, "explode", "FDA approval", 0.9) +   // round-up
                     item("h", R"(["HHH"])", now - 26 * 3600, now - 26 * 3600, "up_lot", "surge", 0.9) +   // older than 24 h
                     item("i", R"(["III"])", now - 6 * 3600, now - 600, "up_lot", "surge", 0.9) +   // seen 6 h after: old news
                     item("j", R"(["LOW"])", now - 600, now - 540, "explode", "FDA approval", 0.9) +   // thin: avg volume
                     item("k", R"(["AAA"])", now + 60, now + 120, "up_lot", "surge", 0.9);   // after the run
  CHECK(atomic_write(dir + "/2026-12-21.jsonl", text));
  news::OJ facts = news::OJ::parse(R"({"symbols": {"LOW": {"avg_volume": 1000}, "AAA": {"avg_volume": 5000000, "float_shares": 1e7}}})");
  news::OJ doc = news::hot::build_hot_list(dir, facts, now);
  std::vector<std::string> keys;
  for(auto &e : doc["items"]) keys.push_back(e["key"].get<std::string>());
  // newest first; A273: h (Sunday 06:00, the weekend) ages from Monday 04:00, so it is still in
  CHECK(keys == (std::vector<std::string>{"a:AAA", "d:DDD", "f:FFF", "h:HHH"}));
  {
    news::hot::HotListSettings off;   // closed_max_hours 0: aged from its publication, as before (26 hours: out)
    off.closed_max_hours = 0;
    std::vector<std::string> k0;
    news::OJ d0 = news::hot::build_hot_list(dir, facts, now, off);
    for(auto &e : d0["items"]) k0.push_back(e["key"].get<std::string>());
    CHECK(k0 == (std::vector<std::string>{"a:AAA", "d:DDD", "f:FFF"}));
  }
  CHECK_EQ(doc["items"][0]["liquidity"].get<std::string>(), std::string("ok"));
  CHECK_EQ(doc["items"][0]["float_shares"].get<double>(), 1e7);
  CHECK_EQ(doc["items"][1]["liquidity"].get<std::string>(), std::string("unknown"));
  CHECK(doc["items"][1]["react"].get<bool>());
  CHECK_EQ(doc["items"][2]["score"].get<int>(), -3);
  CHECK_EQ(doc["source"].get<std::string>(), std::string("osa_prod news store"));
  // the SIP gather's reader takes the file as the old OSA's (symbol, rating, published, title, rule, id)
  for(auto &e : doc["items"])
    for(const char *k : {"key", "id", "symbol", "rating", "rule", "published", "title", "check"}) CHECK(e.contains(k));
}

// A474: a stock already moving: its news passes the volume floor, a weak rating and a "little" item get in, and the
// little one is a hot pick; without the movers file, or on a small move, the list is as before
TEST(a474_news_of_a_moving_stock) {
  std::string root = osa_test::scratch("hot_list_a474"), dir = root + "/items";
  Ts now = cal::from_et(cal::Date{2026, 12, 21}, 8 * 60);
  auto item = [&](const std::string &id, const std::string &sym, Ts age, const std::string &rating, const std::string &rule, double conf) {
    return J{{"id", id}, {"symbols", J::array({sym})}, {"time", iso_utc(now - age)}, {"fetched", iso_utc(now - age + 60)}, {"title", sym + " says something new"},
             {"rating", rating}, {"rating_rule", rule}, {"rating_conf", conf}, {"apis", J::array({"finviz"})}, {"tags", J::array()}}.dump() + "\n";
  };
  CHECK(atomic_write(dir + "/2026-12-21.jsonl", item("a", "THIN", 600, "up_lot", "surge", 0.6) + item("b", "WEAK", 700, "up_lot", "surge", 0.3) +
                                                    item("c", "TINY", 800, "up_little", "no rule (neutral)", 0.2) + item("d", "SLOW", 900, "up_little", "no rule (neutral)", 0.2) +
                                                    item("e", "DOWN", 950, "down_little", "no rule (neutral)", 0.2)));
  news::OJ facts = news::OJ::parse(R"({"symbols": {"THIN": {"avg_volume": 1000}}})");
  const std::string movers = R"({"THIN": {"day": 0.4, "dollars": 90000}, "WEAK": {"day": 0.12, "dollars": 60000}, "TINY": {"day": 0.25, "dollars": 80000},
    "SLOW": {"day": 0.06, "dollars": 900000}, "DOWN": {"day": 0.5, "dollars": 900000}})";
  CHECK(news::hot::build_hot_list(dir, facts, now)["items"].empty());
  CHECK(news::hot::load_movers(root, now).empty());
  CHECK(atomic_write(root + "/news/hot/movers_1m.json", "{\"updated\": " + std::to_string(now - 60) + ".0, \"phase\": \"pre\", \"movers\": " + movers + "}"));
  CHECK(news::hot::load_movers(root, now + 600).empty());   // too old: nothing is moving
  news::OJ doc = news::hot::build_hot_list(dir, facts, now, {}, news::hot::load_movers(root, now));
  std::vector<std::string> keys;
  for(auto &e : doc["items"]) keys.push_back(e["key"].get<std::string>());
  CHECK(keys == (std::vector<std::string>{"a:THIN", "b:WEAK", "c:TINY"}));
  if(keys.size() != 3) return;
  CHECK_EQ(doc["items"][0]["liquidity"].get<std::string>(), std::string("moving"));
  CHECK_EQ(doc["items"][2]["rating"].get<std::string>(), std::string("up_little"));
  CHECK_EQ(doc["items"][2]["rating_after"].get<std::string>(), std::string("up_lot"));
  CHECK(news::hot::wake_picks(root, doc, now) == (std::vector<std::string>{"TINY", "WEAK", "THIN"}));
}

// A474: the same story from several sources is one entry; another story, the other direction and a correction are not
TEST(a474_copies_of_a_story_are_one_entry) {
  using news::hot::same_story;
  CHECK(same_story("Acme Corp wins $40 million Navy contract", "ACME Corp Wins $40 Million Navy Contract - Reuters"));
  CHECK(!same_story("Acme Corp wins $40 million Navy contract", "Correction: Acme Corp wins $40 million Navy contract"));
  CHECK(!same_story("Acme Corp wins $40 million Navy contract", "Acme names a new finance chief"));
  std::string dir = osa_test::scratch("hot_list_a474_copies") + "/items";
  Ts now = cal::from_et(cal::Date{2026, 12, 21}, 15 * 60);
  auto item = [&](const std::string &id, Ts age, const std::string &api, const std::string &title, const std::string &rating, const std::string &rule) {
    return J{{"id", id}, {"symbols", J::array({"ACME"})}, {"time", iso_utc(now - age)}, {"fetched", iso_utc(now - age + 60)}, {"title", title},
             {"rating", rating}, {"rating_rule", rule}, {"rating_conf", 0.8}, {"apis", J::array({api})}, {"tags", J::array()}}.dump() + "\n";
  };
  CHECK(atomic_write(dir + "/2026-12-21.jsonl", item("a", 7200, "wire", "Acme Corp wins $40 million Navy contract", "up_lot", "contract / launch") +
                                                    item("b", 7000, "finviz", "ACME Corp Wins $40 Million Navy Contract - Reuters", "up_lot", "surge") +
                                                    item("c", 6000, "alpaca", "Navy picks Acme for a big order", "up_lot", "contract / launch") +
                                                    item("d", 5000, "wire", "FDA approves Acme drug", "explode", "FDA approval") +
                                                    item("e", 4000, "wire", "Acme prices a share offering", "dumped", "offering")));
  news::OJ doc = news::hot::build_hot_list(dir, news::OJ::object(), now);
  std::vector<std::string> keys;
  for(auto &e : doc["items"]) keys.push_back(e["key"].get<std::string>());
  CHECK(keys == (std::vector<std::string>{"e:ACME", "d:ACME", "a:ACME"}));
  if(keys.size() != 3) return;
  CHECK_EQ(doc["items"][2]["copies"].get<int>(), 2);
  CHECK(doc["items"][2]["apis"] == news::OJ::array({"alpaca", "finviz", "wire"}));
  news::hot::HotListSettings off;
  off.story_hours = 0;
  CHECK_EQ(news::hot::build_hot_list(dir, news::OJ::object(), now, off)["items"].size(), size_t(5));
}

// A280: a hot list row takes the item's rating for its symbol (symbol_ratings): a roundup's "dumped" that its sentence
// gives ACME is no event row for the listed MSFT (12/21: such rows ended FAM/TAM plans, B1)
TEST(a280_hot_list_takes_the_symbol_rating) {
  std::string dir = osa_test::scratch("hot_list_a280") + "/items";
  Ts now = cal::from_et(cal::Date{2026, 12, 21}, 10 * 60);
  J it{{"id", "r1"}, {"symbols", J::array({"ACME", "MSFT"})}, {"time", iso_utc(now - 600)}, {"fetched", iso_utc(now - 540)},
       {"title", "ACME CEO indicted"}, {"rating", "dumped"}, {"rating_rule", "fraud / charges"}, {"rating_conf", 0.8},
       {"symbol_ratings", J{{"MSFT", "down_little"}}}, {"url", "u"}, {"publisher", "p"}, {"apis", J::array({"finviz"})},
       {"kind", "news"}, {"tags", J::array()}};
  CHECK(atomic_write(dir + "/2026-12-21.jsonl", it.dump() + "\n"));
  news::OJ doc = news::hot::build_hot_list(dir, news::OJ::object(), now);
  std::vector<std::string> keys;
  for(auto &e : doc["items"]) keys.push_back(e["key"].get<std::string>());
  CHECK(keys == (std::vector<std::string>{"r1:ACME"}));
  CHECK_EQ(doc["items"][0]["rating"].get<std::string>(), std::string("dumped"));
}

// A273: news of the closed market reaches the cores at the next session's start: an item of the 12/25 holiday is on
// the 12/28 04:00 hot list, aged from then ("fresh_at": what sip_gather's read_hot, the hold run and the night list
// age it from); with closed_max_hours 0 it ages from its publication (68 hours: gone, as before)
TEST(a273_holiday_news_is_on_the_next_sessions_hot_list) {
  std::string dir = osa_test::scratch("hot_list_a273") + "/items";
  Ts pub = cal::from_et(cal::Date{2026, 12, 25}, 10 * 60), now = cal::from_et(cal::Date{2026, 12, 28}, 6 * 60);
  J it{{"id", "h1"}, {"symbols", J::array({"ACME"})}, {"time", iso_utc(pub)}, {"fetched", iso_utc(pub + 60)},
       {"title", "ACME wins a big contract"}, {"rating", "up_lot"}, {"rating_rule", "contract / launch"}, {"rating_conf", 0.8},
       {"url", "u"}, {"publisher", "p"}, {"apis", J::array({"finviz"})}, {"kind", "news"}, {"tags", J::array()}};
  CHECK(atomic_write(dir + "/2026-12-25.jsonl", it.dump() + "\n"));
  news::OJ doc = news::hot::build_hot_list(dir, news::OJ::object(), now);
  CHECK_EQ(doc["items"].size(), size_t(1));
  if(!doc["items"].empty())
    CHECK_EQ(doc["items"][0].value("fresh_at", std::string()), iso_utc(cal::from_et(cal::Date{2026, 12, 28}, 4 * 60)));
  news::hot::HotListSettings off;
  off.closed_max_hours = 0;
  CHECK(news::hot::build_hot_list(dir, news::OJ::object(), now, off)["items"].empty());
  // the next day it is a day old from 04:00: gone (keep_hours 24)
  CHECK(news::hot::build_hot_list(dir, news::OJ::object(), cal::from_et(cal::Date{2026, 12, 29}, 4 * 60 + 1))["items"].empty());
  // in-session news is aged from its publication as before (no fresh_at)
  Ts t2 = cal::from_et(cal::Date{2026, 12, 28}, 5 * 60);
  J in2 = it;
  in2["id"] = "h2";
  in2["time"] = iso_utc(t2);
  in2["fetched"] = iso_utc(t2 + 60);
  CHECK(atomic_write(dir + "/2026-12-28.jsonl", in2.dump() + "\n"));
  news::OJ d2 = news::hot::build_hot_list(dir, news::OJ::object(), now);
  bool plain = false;
  for(auto &e : d2["items"])
    if(e["id"] == "h2") plain = !e.contains("fresh_at");
  CHECK(plain);
}

// A276: on the half day (12/24/2026) the after hours start at 13:00, so the after-hours list is not empty 13:00-16:00
TEST(a276_after_hours_from_bars_on_the_half_day) {
  long eve = cal::days_from_civil(cal::Date{2026, 12, 24});
  std::vector<N::IntradayBar> bars = {{eve, 700, 0, 0, 0, 9.0, 1000}, {eve, 779, 0, 0, 0, 10.0, 1000}, {eve, 780, 0, 0, 0, 10.5, 300},
                                      {eve, 900, 0, 0, 0, 11.0, 200}};
  J ah = N::after_hours_from_bars(bars);
  CHECK(!ah.empty());
  CHECK_EQ(ah["AH_Last"].get<double>(), 11.0);
  CHECK_EQ(ah["AH_Volume"].get<long long>(), 500LL);
  CHECK_EQ(ah["AH_Change"].get<double>(), 11.0 / 10.0 - 1);   // against the 12:59 bar, the half day's regular close
  CHECK_EQ(ah["AH_Day"].get<std::string>(), std::string("2026-12-24"));
}

TEST_MAIN()
