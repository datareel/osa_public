// SPDX-License-Identifier: GPL-3.0-or-later
// The market source: the old OSA's bar cache JSON, the SIP plan CSV (quoted fields), the fixture folders.
#include <fstream>

#include "scenario.h"
#include "test_main.h"

using namespace osa;

TEST(parse_bars_in_time_order) {
  J j = J::parse(R"([{"t":"2026-12-11T14:31:00Z","o":2,"h":2.5,"l":1.9,"c":2.4,"v":10},
                     {"t":"2026-12-11T14:30:00Z","o":1,"h":1.5,"l":0.9,"c":1.4,"v":5}])");
  std::vector<Bar> b = parse_bars(j);
  CHECK_EQ(b.size(), size_t(2));
  CHECK(b[0].t < b[1].t);
  CHECK_EQ(b[0].t, scen::at(9, 30));
  CHECK_EQ(b[1].h, px(2.5));
}

TEST(plan_csv_quoted_fields) {
  std::string csv =
      "Ticker,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Day_Trade_Score,Direction,Entry_Style\n"
      "AAA,10.00,9.80,9.50,11.00,12.00,2.0,55,Bullish,\"Scale in, then add\"\n"
      "BBB,,,,,,,,Bullish,x\n"
      "\"CC\"\"C\",5,,4.5,6,7,2,,Bearish,\r\n";
  auto rows = parse_plan_csv(csv, scen::at(9, 31));
  CHECK_EQ(rows.size(), size_t(2));   // BBB has no buy / stop
  CHECK_EQ(rows[0].symbol, std::string("AAA"));
  CHECK_EQ(rows[0].entry_style, std::string("Scale in, then add"));
  CHECK_EQ(rows[0].score, 55.0);
  CHECK_EQ(rows[0].time, scen::at(9, 31));
  CHECK_EQ(rows[1].symbol, std::string("CC\"C"));
  CHECK(std::isnan(rows[1].score));
  CHECK_EQ(rows[1].stop, px(4.5));
}

// A124: the SIP run's Entry_State column is read with the row (the plan refuses "Below stop"); no column: ""
TEST(plan_csv_entry_state) {
  std::string csv = "Ticker,Buy_Start,Stop_Exit,Sell_Target_1,Entry_State\n"
                    "AAA,10.00,9.50,11.00,Below stop\n"
                    "BBB,5.00,4.80,5.50,Missed\n";
  auto rows = parse_plan_csv(csv, scen::at(9, 31));
  CHECK_EQ(rows.size(), size_t(2));
  CHECK_EQ(rows[0].entry_state, std::string("Below stop"));
  CHECK_EQ(rows[1].entry_state, std::string("Missed"));
  auto none = parse_plan_csv("Ticker,Buy_Start,Stop_Exit,Sell_Target_1\nAAA,10,9.5,11\n", scen::at(9, 31));
  CHECK(none.size() == 1 && none[0].entry_state.empty());
  CHECK_EQ(plan_row_from_json(J{{"ticker", "X"}, {"buy", 10.0}, {"stop", 9.5}, {"entry_state", "Below stop"}}).entry_state,
           std::string("Below stop"));
}

TEST(fixture_source_reads_a_recorded_day) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(osa_file_source_layout) {
  std::string root = osa_test::scratch("ms_osa");
  std::filesystem::create_directories(root + "/var/osa_sip/cache/bars1m/2026-12-11");
  std::ofstream(root + "/var/osa_sip/cache/bars1m/2026-12-11/ZZZ.json")
      << R"([{"t":"2026-12-11T14:30:00Z","o":1,"h":1,"l":1,"c":1,"v":1}])";
  std::string csv = root + "/plan.csv";
  std::ofstream(csv) << "Ticker,Buy_Start,Stop_Exit\nZZZ,1.0,0.9\n";
  OsaFileSource src(root, csv);
  CHECK(src.symbols(scen::day()) == std::vector<std::string>{"ZZZ"});
  CHECK_EQ(src.bars("ZZZ", scen::day()).size(), size_t(1));
  // the CSV rows are stamped with the file's time (today here, so not the 12/11 day)
  CHECK(src.plan(scen::day()).empty());
}

// Lesson from OTT 12/14 (Nasdaq halts 403): when an OSA input is missing or stale osa_prod gets nothing from it and says
// so; it never fetches the data itself (no feeds), so a broken OSA poller can never start a duplicate feed here.
TEST(missing_inputs_give_nothing_and_no_fallback) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST_MAIN()
