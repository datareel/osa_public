// SPDX-License-Identifier: GPL-3.0-or-later
// Extended-hours behavior of a rules core that trades the extended sessions (cores/private_rules: extended_hours true,
// flatten_at 15:55, post_entry_end 19:30, post_flatten_at 19:55):
//   * a position from the regular session is NOT carried into the post-market: it is sold at 15:55
//   * outside the regular session no broker rests a plain stop, so the virtual broker does not fill a stop at its
//     price on a pre / post bar: a bar through the stop triggers it (journal "stop_watch") and it fills as a
//     marketable exit at the NEXT bar's open, never at the stop price (CHANGELOG A76, broker.h); with no bar before
//     the flatten it goes at the flatten
//   * whatever is still held is sold at 19:55 (post_flatten_at); no post entry after 19:30
//   * a regular-session stop fills at the stop as before
// private_rules sizes 25,000 / 10.00 = 2500 shares (risk 1,250 under max_risk_per_trade 25,000); everything at target 1.
// The tests run private_rules without its price_qty_tiers (A55: at 10.00 they would cap it at 100 shares; the caps have
// their own tests in test_switches.cpp), so the share counts stay those of the cash sizing.
// Paper / live refuse an extended-hours entry (live_guard: "outside the regular session this broker can't hold a
// stop") on every broker in this build, so this models the virtual cores only.
#include "scenario.h"
#include "test_main.h"

using namespace osa;

namespace {

struct FillAt {
  std::string what, time, tag;
};

std::vector<FillAt> fills_at(const std::string &folder) {
  std::vector<FillAt> v;
  for(const J &r : read_jsonl(folder + "/journal.jsonl"))
    if(r.value("type", "") == "fill")
      v.push_back({r["side"].get<std::string>() + " " + std::to_string(r["qty"].get<long long>()) + "@" +
                       J(dollars(r["price"].get<long long>())).dump(),
                   r.value("time", ""), r.value("tag", "")});
  return v;
}

// the HH:MM of an ET iso time ("2026-12-11T17:01:00-05:00" -> "17:01")
// cores/private_rules as configured, without the price tier caps (A55)
CoreConfig private_rules() {
  CoreConfig c = scen::core("private_rules");
  c.trade.price_qty_tiers.clear();
  return c;
}

std::string hhmm(const std::string &iso) { return iso.size() >= 16 ? iso.substr(11, 5) : iso; }

bool stop_order_working_after(const std::string &folder, const std::string &symbol, const std::string &at) {
  for(const J &r : read_jsonl(folder + "/journal.jsonl"))
    if(r.value("type", "") == "order" && r.value("symbol", "") == symbol && r.value("purpose", "") == "stop" &&
       hhmm(r.value("time", "")) <= at)
      return true;
  return false;
}

}  // namespace

// A regular-session position is sold at 15:55 (flatten_at), never held into the post-market
TEST(extended_regular_position_sold_at_1555) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// A post-market position: the 17:00 bar trades through the 9.50 stop (low 9.40). Not filled at 9.50: the stop is
// triggered (stop_watch) and sells at the 17:01 bar's open 9.45.  P&L = 2500 x -0.55 = -1,375 (worse than -1R: the
// price the watched exit could really get)
TEST(extended_post_position_stop_watched_next_bar_open) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// A gap: the 17:00 bar opens at 9.20 under the stop; the watched exit sells at the 17:01 open 9.10 (no stop-price
// fill, no fill on the trigger bar).  P&L = 2500 x -0.90 = -2,250
TEST(extended_post_gap_fills_next_open) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// No bar after the trigger until after 19:55: the flatten cancels the watched stop and sells at the market (the
// 19:57 bar's open 9.30).  P&L = 2500 x -0.70 = -1,750
TEST(extended_post_trigger_then_flatten) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// A pre-market stop is watched the same way: bought 08:00 at 10.00, the 08:30 bar trades to 9.40; sold at the 08:31
// open 9.45
TEST(extended_pre_stop_watched_next_bar_open) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// A post-market position that never reaches its stop or target is sold at 19:55 (post_flatten_at), not held
// overnight
TEST(extended_post_position_flattened_at_1955) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// No post-market entry after post_entry_end 19:30
TEST(extended_no_post_entry_after_1930) {
  scen::Source src;
  src.row(19, 35, 0, "LATE", 10.00, 9.50, 11.00, 11.00);
  src.flat("LATE", 19 * 60 + 35, 19 * 60 + 59, 10.00);
  std::string out = osa_test::scratch("xh_late");
  run_day(private_rules(), src, scen::day(), out);
  CHECK(fills_at(out).empty());
}

// A pre-market position keeps its stop into the regular session; a regular-session bar through it fills AT the
// stop as before (stopped at 09:45 at 9.50)
TEST(extended_pre_position_stop_carries_into_regular) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// A152 (owner 12/20: flatten at 3:55 PM) / A125: the flatten minutes from the calendar. Every core is flattened at
// min(flatten_at, close - 5): 15:55, 12:55 on the early close 12/24. An extended-hours core's post flatten (its
// post-session entries) keeps the same distance before the post session's end: 19:55 -> 16:55 on 12/24 (post to 17:00)
TEST(flatten_minutes_follow_the_calendar) {
  cal::Date normal = scen::day(), eve;
  cal::parse_date("2026-12-24", eve);
  CHECK(cal::is_early_close(eve));
  TradeSettings reg;   // extended_hours off
  CHECK_EQ(regular_flatten_minute(reg, normal), 955);
  CHECK_EQ(regular_flatten_minute(reg, eve), 775);
  CHECK_EQ(post_flatten_minute(reg, normal), -1);
  TradeSettings ext;
  ext.extended_hours = true;
  CHECK_EQ(regular_flatten_minute(ext, normal), 955);
  CHECK_EQ(regular_flatten_minute(ext, eve), 775);
  CHECK_EQ(TradeSettings{}.post_flatten_at, 1195);
  CHECK_EQ(post_flatten_minute(ext, normal), 1195);
  CHECK_EQ(post_flatten_minute(ext, eve), 1015);
}

// On the early close 12/24 an extended-hours core's regular-session position is sold at 12:55, before the 13:00 close
TEST(extended_early_close_sold_before_the_bell) {
  scen::Source src;
  cal::parse_date("2026-12-24", src.on);
  src.row(12, 20, 0, "EVE", 10.00, 9.50, 11.00, 11.00);
  src.flat("EVE", 12 * 60 + 20, 16 * 60 + 59, 10.00);
  std::string out = osa_test::scratch("xh_eve");
  run_day(private_rules(), src, src.on, out);
  std::vector<FillAt> f = fills_at(out);
  CHECK_EQ(f.size(), size_t(2));
  if(f.size() == 2) {
    CHECK_EQ(f[1].tag, std::string("flat"));
    CHECK(hhmm(f[1].time) >= std::string("12:55") && hhmm(f[1].time) < std::string("13:00"));
  }
}

// A492: on an early close day a rules core's last entry keeps its distance to that day's flatten; other days as before
TEST(a492_the_entry_end_keeps_its_distance_on_an_early_close) {
  cal::Date normal = scen::day(), eve;
  cal::parse_date("2026-12-24", eve);
  TradeSettings t;
  t.extended_hours = true;
  CHECK_EQ(regular_entry_end_minute(t, normal), 930);
  CHECK_EQ(regular_entry_end_minute(t, eve), 750);        // 12:30, sold at 12:55
  CHECK_EQ(post_entry_end_minute(t, normal), 1170);
  CHECK_EQ(post_entry_end_minute(t, eve), 990);           // 16:30, sold at 16:55
  t.entry_end = 690;                                      // open_momentum's 11:30 is earlier anyway
  CHECK_EQ(regular_entry_end_minute(t, normal), 690);
  CHECK_EQ(regular_entry_end_minute(t, eve), 690);
  t.entry_end = t.flatten_at;                             // no distance set: up to the flatten
  CHECK_EQ(regular_entry_end_minute(t, eve), 775);
  t.extended_hours = false;
  CHECK_EQ(post_entry_end_minute(t, eve), -1);
  // the gate itself
  OrderIntent o;
  o.symbol = "EVE";
  o.side = Side::Buy;
  o.purpose = Purpose::Entry;
  o.type = OrderType::Limit;
  o.limit = px(10.0);
  o.qty = 10;
  DayState d;
  d.cash = px(100000.0);
  TradeSettings g;
  g.extended_hours = true;
  auto at = [&](int m, GateMode mode) { return risk_check(g, o, d, {}, cal::from_et(eve, m), mode); };
  CHECK_EQ(at(749, GateMode::Rules), std::string());
  CHECK(at(750, GateMode::Rules).find("outside the entry window") == 0);
  CHECK_EQ(at(989, GateMode::Rules), std::string());
  CHECK(at(990, GateMode::Rules).find("outside the entry window") == 0);
  CHECK_EQ(at(770, GateMode::AiVirtualFree), std::string());   // the AI has no entry window
  CHECK_EQ(at(1010, GateMode::AiVirtualFree), std::string());
}

TEST_MAIN()
