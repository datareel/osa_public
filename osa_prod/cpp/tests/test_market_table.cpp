// SPDX-License-Identifier: GPL-3.0-or-later
// The market table (A469): the snapshot as four files, what is not known left empty, and a screener's list
#include <filesystem>
#include <fstream>
#include "market_table.h"
#include "test_main.h"

namespace fs = std::filesystem;
using namespace osa;

static Ts AT(int hh, int mm) { return cal::from_et(cal::Date{2026, 12, 8}, hh * 60 + mm); }

static J stock(double last, const char *trade_t, double o, double c, double v, const char *bar_t, double prev) {
  return J{{"latestTrade", {{"p", last}, {"t", trade_t}}}, {"latestQuote", {{"bp", last - 0.01}, {"ap", 0}}},
           {"dailyBar", {{"o", o}, {"h", o + 1}, {"l", o - 1}, {"c", c}, {"v", v}, {"t", bar_t}}}, {"prevDailyBar", {{"c", prev}, {"v", 700}}}};
}

static std::vector<std::string> lines(const std::string &file) {
  std::vector<std::string> v;
  std::ifstream in(file);
  for(std::string s; std::getline(in, s);) v.push_back(s);
  return v;
}

TEST(a469_the_table_is_the_newest_snapshot_known) {
  const std::string root = osa_test::scratch("market_table"), osa = root + "/osa", prod_root = root + "/prod_root", dir = osa + "/market/snapshots";
  std::string why;
  CHECK(!refresh_market_table(osa, prod_root, AT(10, 0), &why) && !why.empty());
  fs::create_directories(dir + "/sip");
  fs::create_directories(osa + "/screeners/sip/reports/archive");
  std::ofstream(dir + "/assets.json") << R"({"UP": "Up, \"Inc\"", "OLD": "Old Co"})";
  J all{{"UP", stock(12, "2026-12-08T14:58:30.5Z", 11, 12, 1000, "2026-12-08T05:00:00Z", 10)},
        {"DOWN", stock(9, "2026-12-08T14:59:00Z", 9.5, 9, 9000, "2026-12-08T05:00:00Z", 10)},
        {"OLD", stock(5, "2026-12-07T20:00:00Z", 5, 5, 300, "2026-12-07T05:00:00Z", 4)},   // no trade yet today
        {"ODD", {{"latestTrade", "none"}, {"dailyBar", nullptr}}}, {"BAD", "text"}};
  std::ofstream(dir + "/sip/" + std::to_string(AT(9, 59)) + ".json") << all.dump();
  std::ofstream(dir + "/sip/" + std::to_string(AT(10, 0)) + ".json") << "{\"UP\": {";   // still being written
  std::ofstream(dir + "/sip/" + std::to_string(AT(11, 0)) + ".json") << "{}";             // later than now
  std::ofstream(osa + "/screeners/sip/reports/archive/sip_universe_20261208_095000.csv")
      << "Ticker,Company,Sector,Industry,Market_Cap,Avg_Volume,Rel_Volume,Float,Short_Float\nUP,Up,Energy,\"Oil, Gas\",1000000.0,500.0,2.0,,0.25\nDOWN,Down,Cut\n";
  fs::create_directories(osa + "/var/osa_sip/cache");
  std::ofstream(osa + "/var/osa_sip/cache/alpaca_assets.json")
      << R"([{"symbol": "UP", "shortable": true, "easy_to_borrow": false}, {"symbol": "DOWN", "shortable": false, "easy_to_borrow": false}, {"symbol": "OLD"}])";
  std::ofstream(osa + "/screeners/sip/reports/archive/sip_universe_20261208_103000.csv") << "Ticker,Sector\nUP,Later\n";
  CHECK(refresh_market_table(osa, prod_root, AT(10, 1), &why));
  const std::string t = market_table_dir(prod_root);
  std::vector<std::string> v = lines(t + "/all.csv");
  CHECK_EQ(v.size(), 6u);
  CHECK_EQ(v[0], std::string("# market_table/1 2026-12-08T09:59:00 rows=4 screener=2026-12-08T09:50:00"));
  CHECK_EQ(v[2], std::string("DOWN,,9,-10,-5,9.5,10.5,8.5,9000,81000,10,700,8.99,,,,,,,,,no"));
  CHECK_EQ(v[3], std::string("ODD,,,,,,,,,,,,,,,,,,,,,"));
  CHECK_EQ(v[4], std::string("OLD,Old Co,5,0,,,,,,,5,300,4.99,,,,,,,,,"));
  CHECK_EQ(v[5], std::string("UP,\"Up, \"\"Inc\"\"\",12,20,10,11,12,10,1000,12000,10,700,11.99,,Energy,\"Oil, Gas\",1000000,,25,500,2,hard"));
  auto order = [&](const char *f) {
    std::string s;
    for(const std::string &x : lines(t + "/" + f))
      if(x[0] != '#' && x.rfind("symbol,", 0) != 0) s += x.substr(0, x.find(',')) + " ";
    return s;
  };
  CHECK_EQ(order("by_change.csv"), std::string("UP OLD DOWN ODD "));
  CHECK_EQ(order("by_dollar_volume.csv"), std::string("DOWN UP ODD OLD "));
  CHECK_EQ(order("by_gap.csv"), std::string("UP DOWN ODD OLD "));
  Ts at = 0;
  CHECK_EQ(table_price("UP", &at), px(12));
  CHECK_EQ(cal::et_iso(at), std::string("2026-12-08T09:58:30"));
  CHECK(table_price("ODD", &at) == 0 && at == 0);
  CHECK_EQ(market_table_time(), AT(9, 59));
  fs::remove(t + "/all.csv");   // the same snapshot: nothing is written again
  CHECK(refresh_market_table(osa, prod_root, AT(10, 2)));
  CHECK(!fs::exists(t + "/all.csv"));
}

TEST(a469_a_screeners_list) {
  const std::string prod_root = osa_test::scratch("screen_file");
  int left = 0;
  const J picks = clean_screen_picks(J::array({J{{"ticker", "abc"}, {"side", "short"}, {"score", 3}, {"reason", "r"}, {"other", 1}}, "BRK.B", 5, "",
                                               J{{"symbol", "../x"}}, J{{"symbol", "ABC"}}, J{{"symbol", "D"}, {"side", "up"}, {"score", "x"}}}), &left);
  CHECK_EQ(picks.dump(), std::string(R"([{"reason":"r","score":3,"side":"short","symbol":"ABC"},{"symbol":"BRK.B"},{"symbol":"D"}])"));
  CHECK_EQ(left, 3);
  CHECK(write_screen(prod_root, "one", AT(10, 0), AT(9, 59), picks, "why"));
  CHECK(write_screen(prod_root, "one", AT(11, 0), 0, J::array(), ""));
  J j;
  CHECK(read_json(prod_root + "/screeners/one/screen.json", j));
  CHECK(j.value("schema", "") == "screen/1" && j.value("day", "") == "2026-12-08" && j["picks"].empty() && j["table_time"].is_null());
  CHECK_EQ(lines(prod_root + "/screeners/one/2026-12-08.jsonl").size(), 2u);
}

TEST_MAIN()
