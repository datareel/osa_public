// SPDX-License-Identifier: GPL-3.0-or-later
// Golden P&L scenarios: one hand-computed day per ported core, on the virtual broker, with the repo's own
// cores/<name>/core.json. Every number below is worked out by hand in the comments.
#include <algorithm>
#include <filesystem>
#include <memory>
#include <set>

#include "scenario.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

// open_momentum: rr = (11-10)/(10-9.5) = 2 >= split_min_reward_risk 2 -> half at T1, half at T2.
// 500 shares (250 / 0.50 risk; 8250 / 10 = 825 cap). Buy fills 09:37 at 10.00. T1 250 @ 11.00 at 09:40; the high
// 11.05 >= 10 + 2R (11.00) turns the exit trail on: T2 is cancelled, the stop trails to 11.05 - 2 x 0.50 = 10.05.
// 09:42 trades down to 10.00: the stop sells 250 @ 10.05.  P&L = 250 x 1.00 + 250 x 0.05 = 262.50
TEST(golden_open_momentum_t1_then_trailing_stop) {
  scen::Source src;
  src.row(9, 36, 5, "TEST", 10.00, 9.50, 11.00, 12.00);
  src.bar("TEST", 9, 36, 10.20, 10.30, 10.10, 10.20);
  src.bar("TEST", 9, 37, 10.10, 10.10, 9.95, 10.00);
  src.bar("TEST", 9, 38, 10.20, 10.40, 10.20, 10.40);
  src.bar("TEST", 9, 39, 10.50, 10.70, 10.50, 10.70);
  src.bar("TEST", 9, 40, 10.80, 11.05, 10.80, 11.00);
  src.bar("TEST", 9, 41, 11.00, 11.00, 10.60, 10.70);
  src.bar("TEST", 9, 42, 10.50, 10.50, 10.00, 10.10);
  src.flat("TEST", 9 * 60 + 43, 15 * 60 + 59, 10.10);
  std::string out = osa_test::scratch("g_om");
  DaySummary s = run_day(scen::core("open_momentum"), src, scen::day(), out);
  std::vector<std::string> want = {"BUY 500@10.0 b1", "SELL 250@11.0 t1", "SELL 250@10.05 sl"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(262.50));
  CHECK_EQ(s.round_trips, 1);
  CHECK_EQ(s.wins, 1);
}

// open_momentum: no entry before regular_entry_not_before 09:35 or after entry_end 11:30; a row seen at 09:31 waits
// and is placed at 09:35. Its stop 9.90 is only 1% under the buy: min_stop_pct 3 widens it to 9.70 (risk 0.30,
// 833 shares by risk, 825 by the $8,250 cap -> 825). The stop sells 825 @ 9.70: -0.30 x 825 = -247.50
TEST(golden_open_momentum_window_and_min_stop) {
  scen::Source src;
  src.row(9, 31, 0, "WIN", 10.00, 9.90, 10.50, 10.50);
  src.row(11, 31, 0, "LATE", 5.00, 4.80, 5.50, 5.50);
  src.flat("WIN", 9 * 60 + 30, 9 * 60 + 35, 10.20);
  src.bar("WIN", 9, 36, 10.05, 10.05, 9.99, 10.00);
  src.bar("WIN", 9, 37, 9.80, 9.80, 9.60, 9.65);
  src.flat("WIN", 9 * 60 + 38, 15 * 60 + 59, 9.65);
  src.flat("LATE", 11 * 60 + 30, 12 * 60, 4.90);
  // the window and min_stop rules alone: confirm_entry (A55) off here; the core as configured is checked below
  CoreConfig plain = scen::core("open_momentum");
  plain.trade.confirm_entry = false;
  std::string out = osa_test::scratch("g_om2");
  DaySummary s = run_day(plain, src, scen::day(), out);
  std::vector<std::string> want = {"BUY 825@10.0 b1", "SELL 825@9.7 sl"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(-247.50));
  CHECK_EQ(s.losses, 1);
  // open_momentum as configured (confirm_entry on, A55, the old OSA trader_enter.inc:524-556): at 09:35 the one finished
  // 5 minute bar closes 10.20, 2% over the buy, so the row waits for a confirmation break (4 bars needed); at 09:40
  // the last 5 minute close is 9.65 (under the 1% run): the plain limit 10.00 would be placed, but its stop 9.70
  // (min_stop_pct 3 from 10.00) is already over the last price 9.65, so the entry waits (A163; before it, it filled
  // at the 09:41 open 9.65 and was stopped out at once, BUY / SELL 825 @ 9.65). WIN stays at 9.65: no trade.
  std::string out2 = osa_test::scratch("g_om2c");
  DaySummary s2 = run_day(scen::core("open_momentum"), src, scen::day(), out2);
  std::vector<std::string> want2 = {};
  CHECK(scen::fills(out2) == want2);
  CHECK_EQ(s2.realized, 0);
}

// private_rules: everything sells at T1 (split 99); $25,000 per position, risk $25,000, and the old OSA's price_qty_tiers
// "100:10,20:50,5:100,0:500" (A55; before A55 this day was 5000 + 12000 shares, +200). A: 5.00 is in the 5:100 tier,
// 100 @ 5.00, the stop 4.80 fills: -20. B at 10:00: 2.00 is in the 0:500 tier, 500 @ 2.00; it never reaches T1 2.50
// and is flattened at 15:55 at the bar's open 2.10: +50.  Day: +30 (cash sizing: price_qty_tiers_on_vs_off_in_a_day)
TEST(golden_private_rules_stop_cash_sizing_and_flatten) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// private_rules: missed_entry refuse: a row whose price is already at T1 is not bought
TEST(golden_private_rules_missed_entry_refused) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// A124 (the old OSA planner.h): a row whose Entry_State is "Below stop" is refused at the plan, never offered. GAP's
// 10:00 row (buy 10.00, stop 9.50) comes with the price already at 9.40: before A124 the buy limit 10.00 over the
// price filled at the 10:01 open 9.40 (under the stop) before the executor's entry_broken check could cancel it.
// OKAY's row in the same minute with "Buy window" is placed and filled as always; GAP's later 10:30 row with the
// state cleared (the price back over the stop) is offered again.
TEST(golden_below_stop_row_refused) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// public: the exit trail from 0.5R. 50 @ 20.00 (250 / 1.00 = 250, capped by price_qty_tiers' 20:50 tier, A55; before
// A55 250 shares and +250.00). 20.60 >= 20.50 turns the trail on (T1 22.00 is
// cancelled); the stop trails to 21.50 - 1R = 20.50. A plateau at 21.50 until 10:45 lifts the EMA9 of the 5 minute
// closes to ~21.5; then the price sits at 21.00: two finished 5 minute closes under the EMA9 sell everything at the
// next bar's open, 21.00.  P&L = 50 x 1.00 = 50.00
TEST(golden_public_exit_trail_closes) {
  scen::Source src;
  src.row(9, 36, 0, "PUB", 20.00, 19.00, 22.00, 22.00);
  src.bar("PUB", 9, 37, 20.05, 20.05, 19.95, 20.00);
  src.bar("PUB", 9, 38, 20.20, 20.60, 20.20, 20.60);
  src.flat("PUB", 9 * 60 + 39, 10 * 60 + 44, 21.50);
  src.flat("PUB", 10 * 60 + 45, 15 * 60 + 59, 21.00);
  std::string out = osa_test::scratch("g_pub");
  DaySummary s = run_day(scen::core("public"), src, scen::day(), out);
  std::vector<std::string> want = {"BUY 50@20.0 b1", "SELL 50@21.0 x"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(50.0));
}

// A restart pinned to its journal (A187) keeps the trail: the held PUB had its trail on and its stop at 20.50
// (21.50 - 1R) when the run restarted at 10:00; the price then goes to 23.00, so the stop trails to 22.00 and the
// 10:15 drop sells there, as in the run that never restarted. Before, the pin took the risk from the working stop
// (20.50 over the 20.00 buy: none), so the trail was off and the stop stayed at 20.50 (sold at 15:55 at 21.90).
TEST(golden_public_trail_survives_a_restart_pin) {
  auto source = [](scen::Source &src) {
    src.row(9, 36, 0, "PUB", 20.00, 19.00, 22.00, 22.00);
    src.bar("PUB", 9, 37, 20.05, 20.05, 19.95, 20.00);
    src.bar("PUB", 9, 38, 20.20, 20.60, 20.20, 20.60);
    src.flat("PUB", 9 * 60 + 39, 10 * 60 + 9, 21.50);
    src.flat("PUB", 10 * 60 + 10, 10 * 60 + 14, 23.00);
    src.bar("PUB", 10, 15, 23.00, 23.00, 21.90, 21.90);
    src.flat("PUB", 10 * 60 + 16, 15 * 60 + 59, 21.90);
  };
  auto drive = [](DayRunner &run, scen::Source &src, int from, int to) {
    std::map<Ts, std::vector<std::pair<std::string, Bar>>> by_min;
    for(const std::string &s : src.symbols(scen::day()))
      for(const Bar &b : src.bars(s, scen::day())) by_min[b.t].push_back({s, b});
    static const std::vector<std::pair<std::string, Bar>> none;
    std::vector<PlanRow> plan = src.plan(scen::day());
    for(int m = from; m <= to; m++) {
      Ts start = cal::from_et(scen::day(), m);
      std::vector<PlanRow> rows;
      for(const PlanRow &r : plan)
        if(r.time > start && r.time <= start + 60) rows.push_back(r);
      auto it = by_min.find(start);
      run.minute(m, it != by_min.end() ? it->second : none, rows);
    }
  };
  std::vector<std::string> want = {"BUY 50@20.0 b1", "SELL 50@22.0 sl"};
  scen::Source one;
  source(one);
  std::string a = osa_test::scratch("g_pin_trail_one");
  run_day(scen::core("public"), one, scen::day(), a);
  CHECK(scen::fills(a) == want);   // the run that never restarted

  scen::Source two;
  source(two);
  std::string b = osa_test::scratch("g_pin_trail_before"), c = osa_test::scratch("g_pin_trail_after");
  CoreConfig cfg = scen::core("public");
  {
    std::unique_ptr<Strategy> st = make_strategy(cfg, two, scen::day(), b, "");
    DayRunner run(cfg, scen::day(), b, st.get(), nullptr, true);
    drive(run, two, 240, 599);   // traded to 10:00, then the manager stopped
  }
  fs::copy_file(b + "/journal.jsonl", b + "/prev.jsonl", fs::copy_options::overwrite_existing);
  std::unique_ptr<Strategy> st = make_strategy(cfg, two, scen::day(), c, "");
  DayRunner run(cfg, scen::day(), c, st.get(), nullptr, true);
  drive(run, two, 240, 599);
  std::string why;
  CHECK(run.pin_to_journal(b + "/prev.jsonl", why));
  drive(run, two, 600, 1199);
  run.finish();
  std::vector<std::string> got = scen::fills(c);
  CHECK(got == want);
  if(got != want)
    for(auto &f : got) std::cout << "  fill " << f << "\n";
}

// T6: an entry that expired unfilled stays done for the day after a restart pinned to its journal (A187), when
// reenter_after_unfilled is false (every live rules core). RUN's 09:36 buy (10.00) expires at 09:52 (the price 4% over
// it); the manager stops at 10:00 and the restart pins the journal; the list's 10:20 row for RUN must be refused
// ("already entered today") as in the run that never restarted, so the 10:31 drop to 9.90 fills nothing. Before, the
// pin's reset() forgot the expired track and the 10:20 row placed the entry again (BUY 50@9.9 b1). With
// reenter_after_unfilled true the same day places the 10:20 row (the test reaches the re-entry path).
static void t6_drive(DayRunner &run, scen::Source &src, int from, int to) {
  std::map<Ts, std::vector<std::pair<std::string, Bar>>> by_min;
  for(const std::string &s : src.symbols(scen::day()))
    for(const Bar &b : src.bars(s, scen::day())) by_min[b.t].push_back({s, b});
  static const std::vector<std::pair<std::string, Bar>> none;
  std::vector<PlanRow> plan = src.plan(scen::day());
  for(int m = from; m <= to; m++) {
    Ts start = cal::from_et(scen::day(), m);
    std::vector<PlanRow> rows;
    for(const PlanRow &r : plan)
      if(r.time > start && r.time <= start + 60) rows.push_back(r);
    auto it = by_min.find(start);
    run.minute(m, it != by_min.end() ? it->second : none, rows);
  }
}

static void t6_source(scen::Source &src) {
  src.row(9, 36, 0, "RUN", 10.00, 9.50, 11.00, 11.00);
  src.flat("RUN", 9 * 60 + 36, 10 * 60 + 30, 10.40);   // never back to 10.00: the entry expires
  src.row(10, 20, 0, "RUN", 10.00, 9.50, 11.00, 11.00);  // the list's next row, after the restart
  src.flat("RUN", 10 * 60 + 31, 15 * 60 + 59, 9.90);    // would fill an entry placed again
}

static std::vector<std::string> t6_run(bool reenter, bool restart, const std::string &tag, J *pinned = nullptr) {
  CoreConfig cfg = scen::core("public");
  cfg.trade.reenter_after_unfilled = reenter;
  scen::Source src;
  t6_source(src);
  std::string b = osa_test::scratch("g_t6_" + tag + "_before"), c = osa_test::scratch("g_t6_" + tag + "_after");
  if(!restart) {
    std::unique_ptr<Strategy> st = make_strategy(cfg, src, scen::day(), b, "");
    DayRunner run(cfg, scen::day(), b, st.get(), nullptr, true);
    t6_drive(run, src, 240, 1199);
    run.finish();
    return scen::fills(b);
  }
  {
    std::unique_ptr<Strategy> st = make_strategy(cfg, src, scen::day(), b, "");
    DayRunner run(cfg, scen::day(), b, st.get(), nullptr, true);
    t6_drive(run, src, 240, 599);   // traded to 10:00, then the manager stopped
  }
  fs::copy_file(b + "/journal.jsonl", b + "/prev.jsonl", fs::copy_options::overwrite_existing);
  std::unique_ptr<Strategy> st = make_strategy(cfg, src, scen::day(), c, "");
  DayRunner run(cfg, scen::day(), c, st.get(), nullptr, true);
  t6_drive(run, src, 240, 599);
  std::string why;
  CHECK(run.pin_to_journal(b + "/prev.jsonl", why));
  t6_drive(run, src, 600, 1199);
  run.finish();
  if(pinned)
    for(const J &r : read_jsonl(c + "/journal.jsonl"))
      if(r.value("type", "") == "replay_pinned") *pinned = r;
  return scen::fills(c);
}

TEST(golden_t6_expired_entry_stays_done_after_a_pinned_restart) {
  CHECK(t6_run(false, false, "norestart").empty());   // the run that never restarted: the 10:20 row is refused
  J pinned;
  std::vector<std::string> got = t6_run(false, true, "pinned", &pinned);
  CHECK(got.empty());
  for(auto &f : got) std::cout << "  fill " << f << "\n";
  // the pin says what it kept done: RUN, expired
  CHECK(pinned.contains("done") && pinned["done"].size() == 1);
  if(pinned.contains("done") && pinned["done"].size() == 1) {
    CHECK_EQ(pinned["done"][0].value("symbol", ""), std::string("RUN"));
    CHECK(pinned["done"][0].value("expired", false));
  }
}

TEST(golden_t6_reenter_after_unfilled_true_places_again_with_or_without_a_pin) {
  std::vector<std::string> one = t6_run(true, false, "re_norestart"), two = t6_run(true, true, "re_pinned");
  CHECK(!one.empty());     // the 10:20 row is placed again and fills on the drop
  CHECK(one == two);       // a pinned restart trades it the same way
  if(one != two)
    for(auto &f : two) std::cout << "  fill " << f << "\n";
}

// public: a buy placed in the pre-market (09:15, 20.00) no longer works into the open on its pre-market levels.
// The list's first regular-session row (09:36, buy 20.40, stop 19.40) cancels it, and the new entry is placed
// and fills at the next bar's open, 20.20: 50 shares (1.00 risk, the 20:50 price tier); flattened at 15:55 at 20.20.
// Before, the 20.00 order kept working (the new levels were refused as "working") and expired unfilled at 09:45.
TEST(golden_public_premarket_entry_replaced_at_the_open) {
  scen::Source src;
  src.row(9, 15, 0, "PRE", 20.00, 19.00, 22.00, 22.00);
  src.flat("PRE", 9 * 60, 9 * 60 + 29, 20.10);
  src.row(9, 36, 0, "PRE", 20.40, 19.40, 22.40, 22.40);
  src.flat("PRE", 9 * 60 + 30, 15 * 60 + 59, 20.20);
  std::string out = osa_test::scratch("g_pre_open");
  run_day(scen::core("public"), src, scen::day(), out);
  std::vector<std::string> want = {"BUY 50@20.2 b1", "SELL 50@20.2 flat"};
  std::vector<std::string> got = scen::fills(out);
  CHECK(got == want);
  if(got != want)
    for(auto &f : got) std::cout << "  fill " << f << "\n";
}

// public: an entry still working after 15 min with the price more than 1.5% over its limit is cancelled
TEST(golden_public_entry_ttl) {
  scen::Source src;
  src.row(9, 36, 0, "RUN", 10.00, 9.50, 11.00, 11.00);
  src.flat("RUN", 9 * 60 + 36, 10 * 60 + 30, 10.40);   // never back to 10.00, 4% over
  src.flat("RUN", 10 * 60 + 31, 11 * 60, 9.90);         // after the cancel: no fill
  std::string out = osa_test::scratch("g_ttl");
  run_day(scen::core("public"), src, scen::day(), out);
  CHECK(scen::fills(out).empty());
  bool expired = false;
  for(const J &r : read_jsonl(out + "/decisions.jsonl"))
    if(r.value("action", "") == "entry_expired") expired = true;
  CHECK(expired);
}

// F12: stops past the close. A stop is a resting stop order at the broker from the fill on; after 16:00 it is never
// cancelled and replaced by a stop the program watches (the old OSA's extended-hours habit). The post-market rule per
// core (cores/<name>/core.json):
//   private_rules, public                extended_hours true: post-market entries until post_entry_end 19:30, the resting
//                                stop works after 16:00, anything still held is flattened at post_flatten_at 19:55
//   open_momentum, short_bias    extended_hours false: flattened at flatten_at 15:55, nothing held or working past
//                                the close
//   ai_trader (virtual)          not flattened (C8): held to its exit, its stop or the 20:00 day end, the stop resting
//   *_simple, TAM / FAM          their own day / hold rules (test_simple_rules.cpp, test_hold.cpp)
// private_rules: a post-market row at 16:05 buys 100 @ 5.00 (price_qty_tiers' 5:100 tier, A55) at 16:06; its one stop order
// (4.80) rests until the 17:00 bar trades through it; outside the regular session that triggers it and it fills at
// the next bar's open, 4.75 (A76), not at the stop: -25
TEST(golden_stop_rests_past_the_close) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// ai_trader in virtual (D18): the AI sets its own risk, so all three entries are placed; the plans give no size, so
// each gets the core's default size (max_position_dollars 2,500 / buy, and max_risk_per_trade 75 / the stop distance).
// ENTRY: 9.70 stop, target 10.90: min(250, 75 / 0.30 = 250) = 250; fills at 10.00, sells at 10.90: +225.
// LOWRR: target 10.40 (rr 1.33; was refused under min_entry_reward_risk 2.5): 250 shares at 10.00, no bar after
// 10:00, sold at the day's end at its last price 10.00: 0. WIDE: stop 9.00 (10%; was refused over max_stop_pct 6):
// min(250, 75 / 1.00 = 75) = 75 at 10.00, sold at the end at 10.00: 0. Three positions (max_open_positions 2 does
// not apply in virtual). Realized +225, no refusal. The old refusals are kept for paper / live: test_ai_cores.cpp.
TEST(golden_ai_trader_entries_through_the_gate) {
  scen::Source src;
  src.flat("ENTRY", 9 * 60 + 30, 9 * 60 + 39, 10.05);
  src.bar("ENTRY", 9, 40, 10.02, 10.02, 9.98, 10.00);
  src.flat("ENTRY", 9 * 60 + 41, 9 * 60 + 59, 10.40);
  src.bar("ENTRY", 10, 0, 10.80, 10.95, 10.80, 10.90);
  src.flat("ENTRY", 10 * 60 + 1, 15 * 60 + 59, 10.50);
  src.flat("LOWRR", 9 * 60 + 30, 10 * 60, 10.00);
  src.flat("WIDE", 9 * 60 + 30, 10 * 60, 10.00);
  RecordedDecision d;
  d.time = scen::at(9, 35);
  d.decision = J{{"schema", "trade_plan/1"},
                 {"entries", J::array({J{{"ticker", "ENTRY"}, {"buy", 10.00}, {"stop", 9.70}, {"target", 10.90}},
                                       J{{"ticker", "LOWRR"}, {"buy", 10.00}, {"stop", 9.70}, {"target", 10.40}},
                                       J{{"ticker", "WIDE"}, {"buy", 10.00}, {"stop", 9.00}, {"target", 13.00}}})}};
  src.dec_ = {d};
  CoreConfig c = scen::core("ai_trader");
  c.ai.backend = AiBackend::Recorded;   // never calls the AI tool in a test
  std::string out = osa_test::scratch("g_ai");
  DaySummary s = run_day(c, src, scen::day(), out);
  std::vector<std::string> f = scen::fills(out);
  auto has = [&](const std::string &x) { return std::find(f.begin(), f.end(), x) != f.end(); };
  CHECK(has("BUY 250@10.0 b1"));
  CHECK(has("SELL 250@10.9 t1"));
  CHECK(has("BUY 75@10.0 b1"));
  CHECK_EQ(s.realized, px(225.0));
  int refused = 0, placed = 0;
  for(const J &r : read_jsonl(out + "/decisions.jsonl")) {
    if(r.value("result", "") == "refused") refused++;
    if(r.value("result", "") == "placed") placed++;
  }
  CHECK_EQ(refused, 0);
  CHECK_EQ(placed, 3);
}

TEST_MAIN()
