// SPDX-License-Identifier: GPL-3.0-or-later
// The options lean (CHANGELOG A44, docs/osa_inputs.md "Options lean"): read from fixture copies of OOA's shared
// activity files and the old OSA's profile table only. The label rule; absent (never a refusal) when a file is missing,
// stale, torn or of another schema; the entry filter only when options_lean_filter is on; every read kept so a
// restart answers the same; the lean in the AI trader's context per candidate and on every trade_memory record.
#include <filesystem>
#include <utime.h>
#include <fstream>

#include "models.h"
#include "options_lean.h"
#include "scenario.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

static std::string fx() { return std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/fixtures/options_lean"; }
static std::string feed() { return fx() + "/ooa_data/feed/options"; }
static J osa_inputs() {
  J j;
  read_json(fx() + "/osa_data/market/inputs/inputs.json", j);
  return j;
}
static Ts NOW() { return scen::at(10, 0); }   // the fixtures were written at 09:59 ET (epoch 60 s before)

TEST(lean_label_rule) {
  CHECK_EQ(lean_label({"heavy_call_volume", "near_expiry_calls"}), std::string("bullish"));
  CHECK_EQ(lean_label({"heavy_call_volume"}), std::string("neutral"));   // one flag is not a lean
  CHECK_EQ(lean_label({"heavy_put_volume", "put_buying_at_ask"}), std::string("bearish"));
  CHECK_EQ(lean_label({"heavy_call_volume", "call_buying_at_ask", "heavy_put_volume"}), std::string("neutral"));
  CHECK_EQ(lean_label({"volume_over_open_interest", "volume_over_open_interest"}), std::string("neutral"));
  CHECK_EQ(lean_label({}), std::string("neutral"));
  std::string why;
  lean_label({"otm_call_buying", "call_buying_at_ask", "near_expiry_puts"}, &why);
  CHECK_EQ(why, std::string("2 bullish, 1 bearish flags (net 1)"));
}

TEST(reader_gives_ratio_flags_short_interest_and_lean) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(missing_stale_torn_or_other_files_give_an_absent_lean) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

static OrderIntent entry(const std::string &sym, Side side) {
  OrderIntent o;
  o.symbol = sym;
  o.side = side;
  o.type = OrderType::Limit;
  o.qty = 100;
  o.limit = px(10.00);
  o.risk_stop = side == Side::Buy ? px(9.50) : px(10.50);
  o.purpose = Purpose::Entry;
  o.tag = side == Side::Buy ? "b1" : "s1";
  return o;
}

static std::string try_entry(bool filter, OptionsLeanSource *src, const std::string &sym, Side side = Side::Buy) {
  CoreConfig c = scen::core("open_momentum");
  c.trade.options_lean_filter = filter;
  c.trade.allow_short = true;
  Session s(c, "", scen::day());
  s.set_options_lean(src);
  SubmitResult r = s.submit(entry(sym, side), NOW());
  return r.ok ? "" : r.reason;
}

TEST(filter_refuses_only_entries_against_a_present_lean) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(reads_are_kept_and_a_restart_answers_the_same) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(ai_context_shows_the_lean_per_candidate) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(every_trade_memory_record_carries_the_lean) {
  std::string dir = osa_test::scratch("lean_mem");
  TradeMemory mem(dir + "/trades.jsonl");
  CoreConfig c = scen::core("open_momentum");
  scen::Source src;
  src.row(9, 40, 0, "AAA", 10.00, 9.50, 11.00, 12.00);
  src.row(9, 41, 0, "BBB", 10.00, 9.50, 11.00, 12.00);
  src.flat("AAA", 9 * 60 + 40, 15 * 60 + 59, 10.00);
  src.flat("BBB", 9 * 60 + 41, 15 * 60 + 59, 10.00);
  FixedOptionsLeanSource lean;
  OptionsLean bull;
  bull.lean = "bullish";
  lean.m_["AAA"] = bull;                     // BBB has none: recorded as absent
  SipRulesStrategy st(&mem);
  DayRunner run(c, scen::day(), dir + "/day", &st, nullptr, true);
  run.session().set_options_lean(&lean);
  std::vector<PlanRow> plan = src.plan(scen::day());
  size_t next = 0;
  for(int m = 240; m < 1200; m++) {
    Ts start = cal::from_et(scen::day(), m);
    std::vector<PlanRow> rows;
    while(next < plan.size() && plan[next].time <= start + 60) rows.push_back(plan[next++]);
    std::vector<std::pair<std::string, Bar>> bars;
    for(const std::string &s : src.symbols(scen::day()))
      for(const Bar &b : src.bars(s, scen::day()))
        if(b.t == start) bars.push_back({s, b});
    run.minute(m, bars, rows);
  }
  run.finish();
  std::map<std::string, std::string> got;
  for(const TradeRecord &r : mem.records()) got[r.symbol] = r.options_lean;
  CHECK_EQ(got.size(), size_t(2));
  CHECK_EQ(got["AAA"], std::string("bullish"));
  CHECK_EQ(got["BBB"], std::string("absent"));
  // stored in the record, and a lookup can match on it
  TradeMemory back(dir + "/trades.jsonl");
  CHECK_EQ(back.records().size(), size_t(2));
  for(const TradeRecord &r : back.records()) CHECK(r.to_json().contains("options_lean"));
  TradeRecord q;
  q.options_lean = "bullish";
  cal::Date next_day{2026, 12, 14};
  CHECK_EQ(back.lookup(q, {"options_lean"}, next_day, 30).n, 1);
  // a record without the key (made before it was kept) reads as unknown
  TradeRecord old;
  J oj = back.records()[0].to_json();
  oj.erase("options_lean");
  CHECK(TradeRecord::from_json(oj, old));
  CHECK_EQ(old.options_lean, std::string("unknown"));
}

// A200 (ocacore_sim finding 5): the manager reads OOA's file every cycle, but trades a minute lag_sec after it ends.
// A poll keeps each reading with its epoch; a minute is answered from the newest reading at or before its end, never
// one written after it (bearish here), and the file read when the minute is traded no longer makes it "from the future"
static void activity(const std::string &feed_dir, const std::string &sym, Ts epoch, bool bull) {
  fs::create_directories(feed_dir + "/activity/2026-12-11");
  J j{{"schema", "ooa_options_activity/1"}, {"ticker", sym}, {"epoch", epoch}, {"near_call_volume", bull ? 3000 : 100},
      {"near_put_volume", bull ? 500 : 3000}, {"call_volume", 4000}, {"put_volume", 800},
      {"flags", bull ? J::array({"heavy_call_volume", "call_buying_at_ask"}) : J::array({"heavy_put_volume", "put_buying_at_ask"})}};
  std::string f = feed_dir + "/activity/2026-12-11/" + sym + ".json";
  std::ofstream(f) << j.dump();
  static time_t bump = 1000000000;   // a new mtime for each write
  struct utimbuf u{bump, bump};
  bump += 10;
  ::utime(f.c_str(), &u);
}

TEST(polled_readings_answer_a_minute_from_its_past_only) {
  std::string feed_dir = osa_test::scratch("lean_poll") + "/feed/options";
  Ts t0 = scen::at(10, 0);
  FileOptionsLeanSource src(feed_dir, "");
  activity(feed_dir, "AAA", t0 - 20, true);
  src.poll({"AAA"}, t0 - 15);
  activity(feed_dir, "AAA", t0 + 50, false);   // written after the 09:59 minute ended
  src.poll({"AAA"}, t0 + 55);
  src.poll({"AAA"}, t0 + 60);                  // unchanged: no second reading
  // the 09:59 minute (it ends at t0), traded 75 s later: the bullish reading from before its end
  OptionsLean a = src.get("AAA", t0);
  CHECK_EQ(a.lean, std::string("bullish"));
  CHECK_EQ(a.age_sec, 20LL);
  CHECK_EQ(src.get("AAA", t0 + 60).lean, std::string("bearish"));   // the 10:00 minute: the newer one
  CHECK_EQ(src.get("AAA", t0 - 60).lean, std::string("absent"));    // before any reading
  CHECK_EQ(src.get("BBB", t0).lean, std::string("absent"));
  CHECK_EQ(src.get("AAA", t0 + 2000).lean, std::string("absent"));  // stale (over 15 minutes)
  // before A200 the same file read at the trade time was refused for the minute
  CHECK_EQ(read_options_lean(feed_dir, J(), "AAA", t0 - 30).lean, std::string("absent"));
}

TEST_MAIN()
