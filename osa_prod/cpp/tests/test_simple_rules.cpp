// SPDX-License-Identifier: GPL-3.0-or-later
// simple_rules golden days: each rule of the shared simple model on a hand-built day, with the repo's
// cores/public_simple/core.json (sized from the stop: max_risk_per_trade 250, max_position_dollars 8250).
// Every number is worked out by hand in the comments. Plus the regime function and the simple block's loader.
#include "regime.h"
#include "scenario.h"
#include "simple_rules.h"
#include "test_main.h"

using namespace osa;

namespace {

J regime_j(const std::string &label) {
  return J{{"schema", "regime/1"}, {"day", "2026-12-11"}, {"regime", label}, {"why", "test"}};
}

class RSource : public scen::Source {
public:
  explicit RSource(std::string label = "bull") : label_(std::move(label)) {}
  J regime_info(const cal::Date &) override { return regime_j(label_); }
  J daily_info(const cal::Date &) override { return daily; }
  J daily;

private:
  std::string label_;
};

CoreConfig simple_core(const std::string &mode = "enforce") {
  CoreConfig c = scen::core("public_simple");
  c.simple.regime_mode = mode == "shadow" ? RegimeMode::Shadow : RegimeMode::Enforce;
  return c;
}

std::vector<J> decisions(const std::string &folder, const std::string &type = "") {
  std::vector<J> v;
  for(const J &r : read_jsonl(folder + "/decisions.jsonl"))
    if(type.empty() || r.value("type", "") == type) v.push_back(r);
  return v;
}

bool refused_with(const std::string &folder, const std::string &symbol, const std::string &part) {
  for(const J &r : decisions(folder))
    if(r.value("symbol", "") == symbol && r.value("result", "") == "refused" && r.value("why", "").find(part) != std::string::npos)
      return true;
  return false;
}

}  // namespace

// The whole plan: buy 10.00, stop 9.50 (R 0.50), T1 11.00 (rr 2), T2 12.00. 250 / 0.50 = 500 shares (5,000 < 8,250).
// Exits reshaped: half at +1.5R = 10.75, the rest at min(12.00, +3R = 11.50) = 11.50.
// 10:01 fills 500 @ 10.00; 10:02 high 10.30 >= +0.5R 10.25 -> stop to 10.00; 10:03 high 10.80: 250 @ 10.75;
// 10:05 high 11.60: 250 @ 11.50.  P&L = 250 x 0.75 + 250 x 1.50 = 562.50
TEST(simple_half_at_1_5r_rest_at_3r_cap) {
  RSource src;
  src.row(9, 59, 30, "WIN", 10.00, 9.50, 11.00, 12.00);
  src.flat("WIN", 9 * 60 + 35, 10 * 60, 10.20);
  src.bar("WIN", 10, 1, 10.05, 10.05, 9.98, 10.00);
  src.bar("WIN", 10, 2, 10.10, 10.30, 10.10, 10.30);
  src.bar("WIN", 10, 3, 10.40, 10.80, 10.40, 10.70);
  src.bar("WIN", 10, 4, 10.90, 11.20, 10.90, 11.20);
  src.bar("WIN", 10, 5, 11.30, 11.60, 11.30, 11.55);
  src.flat("WIN", 10 * 60 + 6, 15 * 60 + 59, 11.55);
  std::string out = osa_test::scratch("s_win");
  DaySummary s = run_day(simple_core(), src, scen::day(), out);
  std::vector<std::string> want = {"BUY 500@10.0 b1", "SELL 250@10.75 t1", "SELL 250@11.5 t2"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(562.50));
  CHECK_EQ(s.wins, 1);
}

// Break-even: the same plan; the high 10.30 moves the stop to 10.00, then 10:03 trades down to 9.90:
// the stop sells 500 @ 10.00.  P&L 0
TEST(simple_breakeven_at_half_r) {
  RSource src;
  src.row(9, 59, 30, "BE", 10.00, 9.50, 11.00, 12.00);
  src.flat("BE", 9 * 60 + 35, 10 * 60, 10.20);
  src.bar("BE", 10, 1, 10.05, 10.05, 9.98, 10.00);
  src.bar("BE", 10, 2, 10.10, 10.30, 10.10, 10.20);
  src.bar("BE", 10, 3, 10.10, 10.10, 9.90, 9.95);
  src.flat("BE", 10 * 60 + 4, 15 * 60 + 59, 9.95);
  std::string out = osa_test::scratch("s_be");
  DaySummary s = run_day(simple_core(), src, scen::day(), out);
  std::vector<std::string> want = {"BUY 500@10.0 b1", "SELL 500@10.0 sl"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, 0);
}

// The stop at the broker caps the loss at 1R: 500 @ 10.00, the stop 9.50 sells 500 at 10:02 (the bar opens 9.70,
// trades to 9.40).  P&L = -0.50 x 500 = -250 (= max_risk_per_trade)
TEST(simple_stop_is_minus_1r) {
  RSource src;
  src.row(9, 59, 30, "LOSS", 10.00, 9.50, 11.00, 12.00);
  src.flat("LOSS", 9 * 60 + 35, 10 * 60, 10.20);
  src.bar("LOSS", 10, 1, 10.05, 10.05, 9.98, 10.00);
  src.bar("LOSS", 10, 2, 9.70, 9.70, 9.40, 9.45);
  src.flat("LOSS", 10 * 60 + 3, 15 * 60 + 59, 9.45);
  std::string out = osa_test::scratch("s_loss");
  DaySummary s = run_day(simple_core(), src, scen::day(), out);
  std::vector<std::string> want = {"BUY 500@10.0 b1", "SELL 500@9.5 sl"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(-250.0));
  CHECK_EQ(s.losses, 1);
}

// A191: the stop works on the bar its entry filled in. The 10:01 bar fills the buy at 10.00 and trades to 9.40 under
// the 9.50 stop: the stop sells there, in the same bar, at its price. Before, the stop worked from 10:02 only and
// the position (still under its stop) was held into the next bars.
TEST(stop_works_on_the_entry_fill_bar) {
  RSource src;
  src.row(9, 59, 30, "FB", 10.00, 9.50, 11.00, 12.00);
  src.flat("FB", 9 * 60 + 35, 10 * 60, 10.20);
  src.bar("FB", 10, 1, 10.05, 10.05, 9.40, 9.60);
  src.bar("FB", 10, 2, 9.60, 9.90, 9.55, 9.80);
  src.flat("FB", 10 * 60 + 3, 15 * 60 + 59, 9.80);
  std::string out = osa_test::scratch("s_fill_bar");
  DaySummary s = run_day(simple_core(), src, scen::day(), out);
  std::vector<std::string> want = {"BUY 500@10.0 b1", "SELL 500@9.5 sl"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(-250.0));
  bool noted = false;
  for(const J &r : read_jsonl(out + "/journal.jsonl"))
    if(r.value("type", "") == "fill" && r.value("tag", "") == "sl") {
      noted = r.value("why", "").find("A191") != std::string::npos;
      CHECK_EQ(r.value("time", ""), std::string("2026-12-11T10:02:00"));   // the 10:01 bar's fill time
    }
  CHECK(noted);
}

// Reward/risk: T1 10.70 is 1.4R (refused); T1 10.75 is exactly 1.5R (taken: 500 @ 10.00, flat at 15:55 at 10.10:
// +50; with T1 = +1.5R = 10.75 and the last target 10.75 too, everything sells at 10.75 if reached; it is not)
TEST(simple_min_reward_risk_1_5) {
  RSource src;
  src.row(9, 59, 30, "LOWRR", 10.00, 9.50, 10.70, 10.70);
  src.row(9, 59, 30, "OKRR", 10.00, 9.50, 10.75, 10.75);
  src.flat("LOWRR", 9 * 60 + 35, 15 * 60 + 59, 10.00);
  src.flat("OKRR", 9 * 60 + 35, 10 * 60, 10.20);
  src.bar("OKRR", 10, 1, 10.05, 10.05, 9.98, 10.00);
  src.flat("OKRR", 10 * 60 + 2, 15 * 60 + 59, 10.10);
  std::string out = osa_test::scratch("s_rr");
  DaySummary s = run_day(simple_core(), src, scen::day(), out);
  std::vector<std::string> want = {"BUY 500@10.0 b1", "SELL 500@10.1 flat"};
  CHECK(scen::fills(out) == want);
  CHECK(refused_with(out, "LOWRR", "reward/risk 1.40 under min_reward_risk 1.50"));
  CHECK_EQ(s.realized, px(50.0));
}

// Price: a 1.90 buy is under min_price 2 (refused); no new long after 14:00 (a 14:05 row is refused, a 13:50 row
// is placed: 250 / 0.20 = 1250 shares @ 4.00, flat 15:55 at 4.00: 0)
TEST(simple_min_price_and_no_longs_after_14) {
  RSource src;
  src.row(10, 0, 0, "PENNY", 1.90, 1.80, 2.20, 2.20);
  src.flat("PENNY", 9 * 60 + 35, 15 * 60 + 59, 1.90);
  src.row(13, 50, 0, "EARLY", 4.00, 3.80, 4.40, 4.40);
  src.flat("EARLY", 13 * 60 + 50, 15 * 60 + 59, 4.00);
  src.row(14, 5, 0, "LATE", 5.00, 4.80, 5.40, 5.40);   // (rows come in time order, as in a plan file)
  src.flat("LATE", 14 * 60, 15 * 60 + 59, 5.00);
  std::string out = osa_test::scratch("s_time");
  CoreConfig c = simple_core();
  c.simple.min_price = 2;   // a core's own setting (the default 0 is no price rule)
  DaySummary s = run_day(c, src, scen::day(), out);
  std::vector<std::string> want = {"BUY 1250@4.0 b1", "SELL 1250@4.0 flat"};
  CHECK(scen::fills(out) == want);
  CHECK(refused_with(out, "PENNY", "min_price"));
  CHECK_EQ(s.realized, 0);
}

// The daily brake: two losing round trips (A and B, -250 each) and the third row (C) is not bought
TEST(simple_daily_brake_two_losses) {
  RSource src;
  const char *syms[] = {"AAA", "BBB", "CCC"};
  int mins[] = {10 * 60, 10 * 60 + 10, 10 * 60 + 20};
  for(int i = 0; i < 3; i++) {
    int m = mins[i];
    src.row(m / 60, m % 60 - 1, 30, syms[i], 10.00, 9.50, 11.00, 12.00);
    src.flat(syms[i], 9 * 60 + 35, m, 10.20);
    src.bar(syms[i], (m + 1) / 60, (m + 1) % 60, 10.05, 10.05, 9.98, 10.00);
    src.bar(syms[i], (m + 2) / 60, (m + 2) % 60, 9.70, 9.70, 9.40, 9.45);
    src.flat(syms[i], m + 3, 15 * 60 + 59, 9.45);
  }
  std::string out = osa_test::scratch("s_brake");
  DaySummary s = run_day(simple_core(), src, scen::day(), out);
  std::vector<std::string> want = {"BUY 500@10.0 b1", "SELL 500@9.5 sl", "BUY 500@10.0 b1", "SELL 500@9.5 sl"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.losses, 2);
  CHECK_EQ(s.realized, px(-500.0));
}

// Flat at 15:55: bought 500 @ 10.00, never reaches a target or the stop; sold at 15:55 at the bar's open 10.20: +100
TEST(simple_flatten_1555) {
  RSource src;
  src.row(9, 59, 30, "HOLD", 10.00, 9.50, 11.00, 12.00);
  src.flat("HOLD", 9 * 60 + 35, 10 * 60, 10.20);
  src.bar("HOLD", 10, 1, 10.05, 10.05, 9.98, 10.00);
  src.flat("HOLD", 10 * 60 + 2, 15 * 60 + 54, 10.20);
  src.flat("HOLD", 15 * 60 + 55, 15 * 60 + 59, 10.20);
  std::string out = osa_test::scratch("s_flat");
  DaySummary s = run_day(simple_core(), src, scen::day(), out);
  std::vector<std::string> want = {"BUY 500@10.0 b1", "SELL 500@10.2 flat"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(100.0));
}

// The day-end sale is a window: a 15:54 minute that never reaches the runner (its 15:55 start missed) still sells,
// at the next minute (15:57), once; before, only the exact minute sold and the position stayed open
TEST(simple_flatten_missed_minute_still_sells) {
  RSource src;
  src.row(9, 59, 30, "HOLD", 10.00, 9.50, 11.00, 12.00);
  src.flat("HOLD", 9 * 60 + 35, 10 * 60, 10.20);
  src.bar("HOLD", 10, 1, 10.05, 10.05, 9.98, 10.00);
  src.flat("HOLD", 10 * 60 + 2, 15 * 60 + 59, 10.20);
  std::string out = osa_test::scratch("s_flat_missed");
  cal::Date day = scen::day();
  CoreConfig cfg = simple_core();
  std::unique_ptr<Strategy> st = make_strategy(cfg, src, day, out, "");
  DayRunner run(cfg, day, out, st.get(), nullptr, true);
  std::map<Ts, std::vector<std::pair<std::string, Bar>>> by_min;
  for(const std::string &s : src.symbols(day))
    for(const Bar &b : src.bars(s, day)) by_min[b.t].push_back({s, b});
  std::vector<PlanRow> plan = src.plan(day);
  size_t next_row = 0;
  static const std::vector<std::pair<std::string, Bar>> none;
  for(int m = 240; m < 1200; m++) {
    Ts start = cal::from_et(day, m);
    std::vector<PlanRow> rows;
    while(next_row < plan.size() && plan[next_row].time <= start + 60) rows.push_back(plan[next_row++]);
    if(m == 15 * 60 + 54) continue;   // the minute that would start 15:55 never comes
    auto it = by_min.find(start);
    run.minute(m, it != by_min.end() ? it->second : none, rows);
  }
  DaySummary s = run.finish();
  std::vector<std::string> want = {"BUY 500@10.0 b1", "SELL 500@10.2 flat"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(100.0));
}

// The regime filter: bear + enforce refuses the long (no fill); bear + shadow buys it and logs "filter refuse"
TEST(simple_regime_enforce_and_shadow) {
  for(std::string mode : {"enforce", "shadow"}) {
    RSource src("bear");
    src.row(9, 59, 30, "RG", 10.00, 9.50, 11.00, 12.00);
    src.flat("RG", 9 * 60 + 35, 10 * 60, 10.20);
    src.bar("RG", 10, 1, 10.05, 10.05, 9.98, 10.00);
    src.flat("RG", 10 * 60 + 2, 15 * 60 + 59, 10.20);
    std::string out = osa_test::scratch("s_rg_" + mode);
    DaySummary s = run_day(simple_core(mode), src, scen::day(), out);
    std::vector<J> rg = decisions(out, "regime");
    CHECK_EQ(rg.size(), 1u);
    if(!rg.empty()) {
      CHECK_EQ(rg[0].value("regime", ""), std::string("bear"));
      CHECK_EQ(rg[0].value("filter", ""), std::string("refuse"));
      CHECK_EQ(rg[0].value("mode", ""), mode);
    }
    if(mode == "enforce") {
      CHECK(scen::fills(out).empty());
      CHECK(refused_with(out, "RG", "regime bear"));
    } else {
      CHECK_EQ(scen::fills(out).size(), 2u);
      CHECK_EQ(s.realized, px(100.0));
    }
  }
}

// Regular session only: a pre-market row (08:00) is not bought before 09:35 (it fills at 09:36 at 10.00)
TEST(simple_regular_session_only) {
  RSource src;
  src.row(8, 0, 0, "PRE", 10.00, 9.50, 11.00, 12.00);
  src.flat("PRE", 8 * 60, 9 * 60 + 35, 9.90);   // under the buy all pre-market: an extended-hours core would fill
  src.bar("PRE", 9, 36, 10.05, 10.05, 9.98, 10.00);
  src.flat("PRE", 9 * 60 + 37, 15 * 60 + 59, 10.00);
  std::string out = osa_test::scratch("s_pre");
  run_day(simple_core(), src, scen::day(), out);
  std::vector<J> f;
  for(const J &r : read_jsonl(out + "/journal.jsonl"))
    if(r.value("type", "") == "fill") f.push_back(r);
  CHECK(!f.empty());
  if(!f.empty()) CHECK(f[0].value("time", "") >= std::string("2026-12-11T09:35"));
}

// The cross-core cap: with max_cores_per_ticker 1 a second core is refused the ticker the first entered
TEST(simple_cross_core_ticker_cap) {
  TickerBook book;
  book.add("2026-12-11", "XYZ", "private_rules_simple");
  CHECK_EQ(book.others("2026-12-11", "XYZ", "public_simple"), 1);
  CHECK_EQ(book.others("2026-12-11", "XYZ", "private_rules_simple"), 0);
  CHECK_EQ(book.others("2026-12-12", "XYZ", "public_simple"), 0);
}

// Mirrored for a short list core (short_bias_simple, bear regime): short 10.00, cover stop 10.50 (R 0.50), cover
// T1 9.00 (rr 2), T2 8.00. 500 shares. Exits: half at -1.5R = 9.25, the rest at max(8.00, -3R = 8.50) = 8.50.
// 10:00 fills SHORT 500 @ 10.00; 10:01 low 9.74 <= -0.5R 9.75 -> the cover stop to 10.00; 10:02 low 9.20: COVER 250
// @ 9.25; 10:03 low 8.45: COVER 250 @ 8.50.  P&L = 250 x 0.75 + 250 x 1.50 = 562.50
TEST(simple_short_mirrored) {
  CoreConfig cfg = scen::core("short_bias_simple");
  cfg.simple.short_levels = "plan";   // the list's own levels (the core file uses its own: simple_short_own_levels)
  RSource src("bear");
  src.flat("SHS", 9 * 60 + 35, 9 * 60 + 59, 9.80);
  src.short_row(9, 59, 30, "SHS", 10.00, 10.50, 9.00, 8.00, 60);
  src.bar("SHS", 10, 0, 9.90, 10.05, 9.88, 10.00);
  src.bar("SHS", 10, 1, 9.90, 9.90, 9.74, 9.80);
  src.bar("SHS", 10, 2, 9.60, 9.60, 9.20, 9.30);
  src.bar("SHS", 10, 3, 9.00, 9.00, 8.45, 8.60);
  src.flat("SHS", 10 * 60 + 4, 15 * 60 + 59, 8.60);
  std::string out = osa_test::scratch("s_short");
  DaySummary s = run_day(cfg, src, scen::day(), out);
  std::vector<std::string> want = {"SHORT 500@10.0 s1", "COVER 250@9.25 t1", "COVER 250@8.5 t2"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(562.50));
  // a bull day: the short is refused in enforce
  RSource bull("bull");
  bull.flat("SHS", 9 * 60 + 35, 9 * 60 + 59, 9.80);
  bull.short_row(9, 59, 30, "SHS", 10.00, 10.50, 9.00, 8.00, 60);
  bull.flat("SHS", 10 * 60, 15 * 60 + 59, 10.00);
  std::string out2 = osa_test::scratch("s_short_bull");
  run_day(cfg, bull, scen::day(), out2);
  CHECK(scen::fills(out2).empty());
  CHECK(refused_with(out2, "SHS", "regime bull"));
}

// Own short levels (short_levels "own"): the list says short 10.00, stop 10.50, cover 9.80 (0.4R: refused as a plan).
// ATR(14) 1.00, the prior session low 9.30 and close 9.20. Stop = max(10.00 + 0.5 ATR = 10.50, the day's high so far
// 9.80 + 0.1 ATR = 9.90) = 10.50, R 0.50. The nearest support at least 1.5R (9.25) under the entry: 9.80 no, 9.30
// no, 9.20 yes -> the target 9.20 (1.6R; the cap at 3R = 8.50 does not bind). Exits: half at -1.5R = 9.25, the rest
// at 9.20. SHORT 500 @ 10.00 (10:00); 10:01 low 9.74 -> the cover stop to 10.00; 10:02 low 9.15: COVER 250 @ 9.25 and
// 250 @ 9.20.  P&L = 250 x 0.75 + 250 x 0.80 = 387.50. Without daily stats for the ticker: refused (no ATR).
TEST(simple_short_own_levels) {
  CoreConfig cfg = scen::core("short_bias_simple");
  cfg.simple.short_levels = "own";
  cfg.simple.stop_atr_mult = 0.5;   // the numbers below
  cfg.simple.stop_high_buffer_atr = 0.1;
  cfg.simple.target_atr_mult = 1.0;
  RSource src("bear");
  src.daily = J{{"schema", "daily_stats/1"}, {"symbols", J{{"OWN", J{{"atr", 1.0}, {"prior_high", 10.2}, {"prior_low", 9.30}, {"prior_close", 9.20}}}}}};
  src.flat("OWN", 9 * 60 + 35, 9 * 60 + 59, 9.80);
  src.short_row(9, 59, 30, "OWN", 10.00, 10.50, 9.80, 0, 60);
  src.bar("OWN", 10, 0, 9.90, 10.05, 9.88, 10.00);
  src.bar("OWN", 10, 1, 9.90, 9.90, 9.74, 9.80);
  src.bar("OWN", 10, 2, 9.50, 9.50, 9.15, 9.30);
  src.flat("OWN", 10 * 60 + 3, 15 * 60 + 59, 9.30);
  src.short_row(10, 29, 30, "NOATR", 10.00, 10.50, 9.80, 0, 60);
  src.flat("NOATR", 10 * 60 + 25, 15 * 60 + 59, 10.00);
  std::string out = osa_test::scratch("s_own");
  DaySummary s = run_day(cfg, src, scen::day(), out);
  std::vector<std::string> want = {"SHORT 500@10.0 s1", "COVER 250@9.25 t1", "COVER 250@9.2 t2"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(387.50));
  std::vector<J> lv = decisions(out, "levels");
  CHECK_EQ(lv.size(), 1u);
  if(!lv.empty()) CHECK_EQ(lv[0].value("target_from", ""), std::string("prior session close"));
  CHECK(refused_with(out, "NOATR", "no ATR"));
}

// The short safeguards: short_min_stop_pct 5 and shorts under 5.00 at half size. Short 4.00, ATR 0.10: stop =
// max(4.00 + 1.0 ATR = 4.10, 4.00 + 5% = 4.20) = 4.20, R 0.20; the prior low 3.65 is the nearest support 1.5R (3.70)
// or more under the entry -> target 3.65 (1.75R). Size 250 x 0.5 / 0.20 = 625. Exits: half (312) at -1.5R = 3.70,
// the rest (313) at 3.65; the 10:01 bar trades to 3.60.  P&L = 312 x 0.30 + 313 x 0.35 = 93.60 + 109.55 = 203.15
TEST(simple_short_min_stop_and_low_price_size) {
  CoreConfig cfg = scen::core("short_bias_simple");
  cfg.simple.short_levels = "own";
  cfg.simple.stop_atr_mult = 1.0;
  cfg.simple.stop_high_buffer_atr = 0.25;
  cfg.simple.short_min_stop_pct = 5;
  cfg.simple.short_low_price = 5;
  cfg.simple.short_low_price_size = 0.5;
  RSource src("bear");
  src.daily = J{{"schema", "daily_stats/1"}, {"symbols", J{{"LOW", J{{"atr", 0.10}, {"prior_high", 4.1}, {"prior_low", 3.65}, {"prior_close", 3.90}}}}}};
  src.flat("LOW", 9 * 60 + 35, 9 * 60 + 59, 3.95);
  src.short_row(9, 59, 30, "LOW", 4.00, 4.50, 3.95, 0, 60);
  src.bar("LOW", 10, 0, 3.96, 4.02, 3.95, 4.00);
  src.bar("LOW", 10, 1, 3.90, 3.90, 3.60, 3.62);
  src.flat("LOW", 10 * 60 + 2, 15 * 60 + 59, 3.62);
  std::string out = osa_test::scratch("s_lowpx");
  DaySummary s = run_day(cfg, src, scen::day(), out);
  std::vector<std::string> want = {"SHORT 625@4.0 s1", "COVER 312@3.7 t1", "COVER 313@3.65 t2"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(203.15));
}

// The loader: the simple block owns its trade settings
TEST(simple_loader_rules) {
  J base = J::parse(R"({"name": "x_simple", "model": "simple_rules", "simple": {"min_price": 3, "last_long_entry": "13:30"}})");
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(load_core_config(base, c, e));
  CHECK_EQ(c.trade.min_price, 3.0);
  CHECK_EQ(c.trade.entry_end, 810);
  CHECK_EQ(c.trade.max_losses_per_day, 2);
  CHECK_EQ(c.trade.flatten_at, 955);
  CHECK(!c.trade.extended_hours);
  CHECK(!c.trade.exit_trail);   // target 1 always stays (the trail would cancel the targets)
  J trail = base;
  trail["settings"] = J{{"exit_trail", true}};
  CHECK(!load_core_config(trail, c, e));
  J owned = base;
  owned["settings"] = J{{"breakeven_at_r", 1}};
  CHECK(!load_core_config(owned, c, e));
  J bad = base;
  bad["simple"]["long_regimes"] = J::array({"bull", "sideways"});
  CHECK(!load_core_config(bad, c, e));
  J bad2 = base;
  bad2["simple"]["partial_r"] = 3;
  CHECK(!load_core_config(bad2, c, e));
  J bad3 = base;
  bad3["simple"]["regime_mode"] = "maybe";
  CHECK(!load_core_config(bad3, c, e));
  J sip = J::parse(R"({"name": "y", "model": "sip_rules", "simple": {}})");
  CHECK(!load_core_config(sip, c, e));
}

// The approved simple rules (owner, 12/15) in every repo *_simple core: -1R stop sizing, break-even at +0.5R, half at
// +1.5R, the last target at most 3R, reward/risk >= 1.5, price >= 2, no new long after 14:00, the regular session
// only, 2 losses a day, flat at 15:55, and no trail (target 1 always placed)
TEST(simple_repo_cores_hold_the_approved_rules) {
  for(const char *n : {"public_simple", "open_momentum_simple", "short_bias_simple"}) {   // the private rules core ships as a stub
    CoreConfig c = scen::core(n);
    CHECK(c.model == ModelType::SimpleRules);
    CHECK_EQ(c.simple.min_reward_risk, 1.5);
    CHECK_EQ(c.simple.max_target_r, 3.0);
    CHECK_EQ(c.simple.partial_r, 1.5);
    CHECK_EQ(c.simple.breakeven_r, 0.5);
    CHECK_EQ(c.trade.min_price, 2.0);
    CHECK_EQ(c.trade.entry_end, 840);
    CHECK_EQ(c.trade.max_losses_per_day, 2);
    CHECK_EQ(c.trade.flatten_at, 955);
    CHECK(!c.trade.extended_hours);
    CHECK(!c.trade.exit_trail);
    CHECK(c.trade.max_risk_per_trade > 0);
  }
}

// The regime function: no look-ahead (the day's own close is ignored), SMA20, the drawdown rule, too little data
TEST(regime_classify) {
  cal::Date d;
  cal::parse_date("2026-02-02", d);
  std::vector<std::pair<std::string, double>> c;
  for(int i = 0; i < 25; i++) c.emplace_back(cal::iso(cal::civil_from_days(cal::days_from_civil(d) - 40 + i)), 100.0);
  c.back().second = 105;   // last close over the average of 20 (100.25): bull
  Regime r = classify_regime(c, d);
  CHECK(r.label == RegimeLabel::Bull);
  CHECK_EQ(r.sessions, 25);
  c.emplace_back(cal::iso(d), 50.0);   // the day itself: ignored
  CHECK(classify_regime(c, d).label == RegimeLabel::Bull);
  c.pop_back();
  c.back().second = 95;   // under the average: bear
  CHECK(classify_regime(c, d).label == RegimeLabel::Bear);
  RegimeParams band;
  band.band_pct = 10;   // within 10%: neutral
  CHECK(classify_regime(c, d, band).label == RegimeLabel::Neutral);
  c.back().second = 79;   // 21% under the high 100: bear by drawdown even with a huge band
  band.band_pct = 50;
  CHECK(classify_regime(c, d, band).label == RegimeLabel::Bear);
  std::vector<std::pair<std::string, double>> few(c.begin(), c.begin() + 10);
  CHECK(classify_regime(few, d).label == RegimeLabel::Unknown);
}

// A131: a newest feed day file without the daily history (the feed did not write it into the new day's file) is
// filled from the older day files: the regime and the daily levels are the same as from a whole file, a newer
// file's bar of a date wins, and a whole newest file is read alone (an older file's extra symbol is not added)
TEST(regime_and_daily_stats_fill_a_short_day_file_from_older_ones) {
  std::string od = osa_test::scratch("regime_fallback");
  cal::Date day{2026, 12, 18};
  long dn = cal::days_from_civil(day);
  auto line = [](const std::string &s, const std::string &d, double c) {
    return "{\"k\": \"d\", \"s\": \"" + s + "\", \"d\": \"" + d + "\", \"o\": " + std::to_string(c) + ", \"h\": " +
           std::to_string(c + 1) + ", \"l\": " + std::to_string(c - 1) + ", \"c\": " + std::to_string(c) + ", \"v\": 1000, \"f\": 1}\n";
  };
  // 12/17's file: 40 sessions of SPY and AAA (a rising close) and OLD (in this file only)
  std::string f17, f18;
  std::vector<std::string> dates;
  for(long d = dn - 60; d < dn; d++)
    if(cal::is_trading_day(cal::civil_from_days(d))) dates.push_back(cal::iso(cal::civil_from_days(d)));
  CHECK(dates.size() >= 40u);
  for(size_t i = 0; i < dates.size(); i++)
    for(const char *s : {"SPY", "AAA", "OLD"}) f17 += line(s, dates[i], 100.0 + static_cast<double>(i));
  // 12/18's file (the bug): only the last 3 sessions, the last one revised
  for(size_t i = dates.size() - 3; i < dates.size(); i++)
    for(const char *s : {"SPY", "AAA"}) f18 += line(s, dates[i], 100.0 + static_cast<double>(i) + (i + 1 == dates.size() ? 50 : 0));
  atomic_write(od + "/market/feed/2026-12-17/bars.jsonl", f17);
  atomic_write(od + "/market/feed/2026-12-18/bars.jsonl", f18);
  auto closes = load_daily_closes(od, day);
  CHECK_EQ(closes.size(), dates.size());
  CHECK_EQ(closes.back().first, dates.back());
  CHECK_EQ(closes.back().second, 100.0 + static_cast<double>(dates.size() - 1) + 50);   // 12/18's bar wins
  Regime r = market_regime(od, "", day);
  CHECK(r.label == RegimeLabel::Bull);
  CHECK_EQ(r.sessions, static_cast<int>(dates.size()));
  auto st = daily_stats(od, "", day);
  CHECK(st.count("SPY") && st.count("AAA"));
  CHECK(!st.count("OLD"));   // not in the newest file: only its short symbols are filled
  CHECK_EQ(st["AAA"].asof, dates.back());
  CHECK_EQ(st["AAA"].prior_close, 100.0 + static_cast<double>(dates.size() - 1) + 50);
  // the newest file whole (every symbol 20 bars or more): read alone, as before
  std::string whole;
  for(size_t i = 0; i < dates.size(); i++) whole += line("AAA", dates[i], 200.0);
  atomic_write(od + "/market/feed/2026-12-18/bars.jsonl", whole);
  st = daily_stats(od, "", day);
  CHECK_EQ(st.size(), 1u);
  CHECK_EQ(st["AAA"].prior_close, 200.0);
  CHECK_EQ(st["AAA"].adv20, 200000.0);   // min_avg_dollar_volume_20d: 20 sessions x (1000 x 200.00)
  CHECK_EQ(daily_stats_from_json(daily_stats_json(st))["AAA"].adv20, 200000.0);
  {   // bars with no volume: adv20 not known (0), the levels as before
    std::string novol;
    for(size_t i = 0; i < dates.size(); i++) {
      std::string l = line("AAA", dates[i], 200.0);
      novol += l.replace(l.find(", \"v\": 1000"), 11, "");
    }
    atomic_write(od + "/market/feed/2026-12-18/bars.jsonl", novol);
    auto nv = daily_stats(od, "", day);
    CHECK_EQ(nv["AAA"].prior_close, 200.0);
    CHECK_EQ(nv["AAA"].adv20, 0.0);
    CHECK(!daily_stats_json(nv)["symbols"]["AAA"].contains("adv20"));
  }
  CHECK_EQ(load_daily_closes(od, day, "OLD").size(), dates.size());   // not there at all: the older file's
  // an empty newest file: the older file's symbols
  atomic_write(od + "/market/feed/2026-12-18/bars.jsonl", "");
  CHECK_EQ(daily_stats(od, "", day).size(), 3u);
}

TEST_MAIN()
