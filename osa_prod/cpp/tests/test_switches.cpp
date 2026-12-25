// SPDX-License-Identifier: GPL-3.0-or-later
// The old OSA core switches the kept cores have on (CHANGELOG D6, A55; cpp/src/cores/switches.h). Each test shows
// the switch off vs on changing the decision as the old OSA's rule does (the old OSA source is cited per test), and
// one test shows a change in the core's config used from the next cycle.
#include <set>
#include <algorithm>
#include <filesystem>
#include <fstream>

#include "scenario.h"
#include "halts.h"
#include "models.h"
#include "switches.h"
#include "test_main.h"

using namespace osa;

namespace {

PlanRow long_row(const std::string &s, double buy, double stop, double t1, double t2) {
  PlanRow r;
  r.time = scen::at(9, 31);
  r.symbol = s;
  r.buy = px(buy);
  r.stop = px(stop);
  r.t1 = px(t1);
  r.t2 = px(t2);
  r.direction = "Bullish";
  return r;
}

EntryPlan plan_of(const PlanRow &r) {
  EntryPlan p;
  p.symbol = r.symbol;
  p.buy = r.buy;
  p.stop = r.stop;
  p.t1 = r.t1;
  p.t2 = r.t2;
  return p;
}

// one 1 minute bar at hh:mm
Bar bar(int hh, int mm, double o, double h, double l, double c, std::int64_t v = 1000) {
  return Bar{scen::at(hh, mm), px(o), px(h), px(l), px(c), v};
}

// A config feed that hands over `next` once, at `when` (as the CoreHost does for a changed core.json)
class ChangeAt : public ConfigFeed {
public:
  ChangeAt(Ts when, CoreConfig next) : when_(when), next_(std::move(next)) {}
  bool poll(Ts now, CoreConfig &cfg, J &changes) override {
    if(done_ || now < when_) return false;
    done_ = true;
    cfg = next_;
    changes = J::array({J{{"key", "settings"}, {"old", "test"}, {"new", "test"}}});
    return true;
  }

private:
  Ts when_;
  CoreConfig next_;
  bool done_ = false;
};

std::vector<std::string> buys(const std::string &folder) {
  std::vector<std::string> v;
  for(const std::string &f : scen::fills(folder))
    if(f.rfind("BUY", 0) == 0) v.push_back(f);
  return v;
}

}  // namespace

// price_qty_tiers (the old OSA planner.h:254-283 share_limit): the tier with the highest PRICE at or under the buy caps
// the shares; private_rules / public "100:10,20:50,5:100,0:500"
TEST(price_qty_tiers_cap_the_shares) {
  TradeSettings s;
  CHECK_EQ(price_qty_cap(s, px(5.00)), Qty(-1));   // off
  s.price_qty_tiers = {{100, 10}, {20, 50}, {5, 100}, {0, 500}};
  CHECK_EQ(price_qty_cap(s, px(150.00)), Qty(10));
  CHECK_EQ(price_qty_cap(s, px(100.00)), Qty(10));   // at PRICE: that tier
  CHECK_EQ(price_qty_cap(s, px(99.99)), Qty(50));
  CHECK_EQ(price_qty_cap(s, px(5.00)), Qty(100));
  CHECK_EQ(price_qty_cap(s, px(4.99)), Qty(500));
  CHECK_EQ(price_qty_cap(s, px(0.50)), Qty(500));
  s.price_qty_tiers = {{5, 100}};
  CHECK_EQ(price_qty_cap(s, px(2.00)), Qty(-1));   // no tier at or under the price: no cap
}

// private_rules's day: AAA bought at 5.00 with its stop 4.80. Off: $25,000 / 5.00 = 5,000 shares (-1,000 at the stop).
// On (private_rules's tiers): 5.00 is in the "5:100" tier, 100 shares (-20.00 at the stop)
TEST(price_qty_tiers_on_vs_off_in_a_day) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// stop_tiers "3,7,10" (the old OSA trader_enter.inc:1817-1878, the ATR path): ATR % under 6 -> 3%, under 15 -> 7%, else
// 10%, whatever the plan's stop was (tighter or wider). Buy 10.00: 9.70 / 9.30 / 9.00. No ATR_Pct: the plan's stop
TEST(stop_tiers_by_atr_pct) {
  TradeSettings s;
  PlanRow r = long_row("T", 10.00, 9.50, 11.00, 12.00);
  r.atr_pct = 4;
  EntryPlan p = plan_of(r);
  std::string why;
  CHECK(!apply_stop_tier(s, r, p, why));   // off
  CHECK_EQ(p.stop, px(9.50));
  s.stop_tiers = {3, 7, 10};
  CHECK(apply_stop_tier(s, r, p, why));
  CHECK_EQ(p.stop, px(9.70));
  for(auto c : std::vector<std::pair<double, double>>{{5.99, 9.70}, {6, 9.30}, {14.9, 9.30}, {15, 9.00}, {40, 9.00}}) {
    r.atr_pct = c.first;
    p = plan_of(r);
    CHECK(apply_stop_tier(s, r, p, why));
    CHECK_EQ(p.stop, px(c.second));
  }
  // A188: the plan's ATR_Pct as a fraction (12/21 WIMI 0.1684 = 16.8 %: the last tier, not the first)
  for(auto c : std::vector<std::pair<double, double>>{{0.04, 9.70}, {0.0599, 9.70}, {0.06, 9.30}, {0.149, 9.30},
                                                        {0.15, 9.00}, {0.1684, 9.00}, {1.0, 9.00}}) {
    r.atr_pct = c.first;
    p = plan_of(r);
    CHECK(apply_stop_tier(s, r, p, why));
    CHECK_EQ(p.stop, px(c.second));
  }
  r.atr_pct = 0.1684;
  p = plan_of(r);
  CHECK(apply_stop_tier(s, r, p, why));
  CHECK(why.find("ATR 16.8%") != std::string::npos);
  s.stop_tiers = {10, 3};   // the old OSA sorts the tiers
  r.atr_pct = 4;
  p = plan_of(r);
  CHECK(apply_stop_tier(s, r, p, why));
  CHECK_EQ(p.stop, px(9.70));
  r.atr_pct = NAN;   // no input: the plan's stop (fail-safe; the old OSA read it as 10)
  p = plan_of(r);
  CHECK(!apply_stop_tier(s, r, p, why));
  CHECK_EQ(p.stop, px(9.50));
}

// target_mode realistic (the old OSA trader_enter.inc:1880-1926, the chart path): target 1 = the nearest of Resistance /
// Session_High more than 1% over the buy, target 2 the next one (one level: one more step); else half a daily ATR
TEST(target_mode_realistic_from_the_chart) {
  TradeSettings s;
  PlanRow r = long_row("T", 10.00, 9.50, 12.00, 13.00);
  r.resistance = 11.00;
  r.session_high = 10.50;
  r.atr14 = 0.80;
  EntryPlan p = plan_of(r);
  std::string why;
  CHECK(!apply_realistic_target(s, r, p, why));   // off: the plan's targets
  CHECK_EQ(p.t1, px(12.00));
  s.target_mode = "realistic";
  CHECK(apply_realistic_target(s, r, p, why));
  CHECK_EQ(p.t1, px(10.50));
  CHECK_EQ(p.t2, px(11.00));
  r.session_high = 10.05;   // under 1% over the buy: not a level
  p = plan_of(r);
  CHECK(apply_realistic_target(s, r, p, why));
  CHECK_EQ(p.t1, px(11.00));
  CHECK_EQ(p.t2, px(12.00));   // 11.00 + (11.00 - 10.00)
  r.resistance = NAN;
  p = plan_of(r);
  CHECK(apply_realistic_target(s, r, p, why));   // no level: half a daily ATR, then a full one
  CHECK_EQ(p.t1, px(10.40));
  CHECK_EQ(p.t2, px(10.80));
  r.atr14 = NAN;
  p = plan_of(r);
  CHECK(!apply_realistic_target(s, r, p, why));   // nothing known: the plan's targets (the old OSA: 5% over the buy)
  CHECK_EQ(p.t1, px(12.00));
}

namespace {
// The regular session in single 1 minute bars, one per 5 minute bucket: 09:30 and 09:35 up, 09:40 a red pullback bar
// (high 10.35), 09:45 the break (close 10.45 over 10.35 and over the VWAP, on twice the volume)
std::vector<Bar> confirm_bars(std::int64_t break_vol = 2000) {
  return {bar(9, 30, 10.10, 10.20, 10.05, 10.15), bar(9, 35, 10.15, 10.30, 10.10, 10.25),
          bar(9, 40, 10.30, 10.35, 10.12, 10.18), bar(9, 45, 10.20, 10.50, 10.18, 10.45, break_vol)};
}
}  // namespace

// confirm_entry (the old OSA trader_enter.inc:524-556, runner.h:337-376): a row whose price ran 1% over its buy is bought
// only on a confirmation break. At 09:50 the four finished 5 minute bars show the break: buy 10.45 x 1.002 = 10.47,
// stop 10.12 x 0.995 = 10.07 (risk 0.40), target 1 = max(the plan's 11.00, 10.47 + 2R = 11.27) = 11.27, target 2 11.67
TEST(confirm_entry_on_vs_off) {
  TradeSettings s;
  PlanRow r = long_row("C", 10.00, 9.60, 11.00, 11.50);
  std::vector<Bar> b = confirm_bars();
  EntryPlan p = plan_of(r);
  std::string why;
  CHECK(confirm_entry(s, b, scen::at(9, 50), p, why) == Confirm::NotApplicable);   // off
  s.confirm_entry = true;
  CHECK(confirm_entry(s, b, scen::at(9, 50), p, why) == Confirm::Enter);
  CHECK_EQ(p.buy, px(10.47));
  CHECK_EQ(p.stop, px(10.07));
  CHECK_EQ(p.t1, px(11.27));
  CHECK_EQ(p.t2, px(11.67));
  // 09:45: three finished bars: it waits
  p = plan_of(r);
  CHECK(confirm_entry(s, b, scen::at(9, 45), p, why) == Confirm::Wait);
  CHECK_EQ(why, std::string("confirm: not enough bars this session"));
  CHECK_EQ(p.buy, px(10.00));
  // the break on under the average volume: it waits
  p = plan_of(r);
  CHECK(confirm_entry(s, confirm_bars(500), scen::at(9, 50), p, why) == Confirm::Wait);
  CHECK_EQ(why, std::string("confirm: the break bar has under the average volume"));
  // the price not 1% over the buy (buy 10.40: 10.45 < 10.504): the plain limit, as without the switch
  PlanRow near = long_row("C", 10.40, 10.00, 11.00, 11.50);
  p = plan_of(near);
  CHECK(confirm_entry(s, b, scen::at(9, 50), p, why) == Confirm::NotApplicable);
  // after confirm_until (15:00) or before regular_entry_not_before (09:35): not applicable
  p = plan_of(r);
  CHECK(confirm_entry(s, b, scen::at(15, 0), p, why) == Confirm::NotApplicable);
  CHECK(confirm_entry(s, b, scen::at(9, 34), p, why) == Confirm::NotApplicable);
}

// open_momentum's day: the row (buy 10.00) arrives at 09:31 while the stock trades 10.15-10.45. Off: a limit at 10.00
// that never fills. On: it waits for the break and buys at 09:50 at 10.47 (risk 0.40: 250 / 0.40 = 625 shares)
TEST(confirm_entry_on_vs_off_in_a_day) {
  auto run = [](bool on, const std::string &name) {
    scen::Source src;
    src.row(9, 31, 0, "CNF", 10.00, 9.60, 11.00, 11.50);
    for(const Bar &b : confirm_bars())
      for(int m = 0; m < 5; m++) {
        cal::EtTime et = cal::to_et(b.t);
        int hh = et.minute / 60, mm = et.minute % 60 + m;
        double o = dollars(m == 0 ? b.o : b.c), c = dollars(b.c);
        src.bar("CNF", hh, mm, o, std::max(o, m == 2 ? dollars(b.h) : c), std::min(o, m == 3 ? dollars(b.l) : c), c);
      }
    src.flat("CNF", 9 * 60 + 50, 15 * 60 + 59, 10.47);
    CoreConfig c = scen::core("open_momentum");
    c.trade.confirm_entry = on;
    std::string out = osa_test::scratch(name);
    run_day(c, src, scen::day(), out);
    return buys(out);
  };
  CHECK(run(false, "sw_cf_off").empty());
  CHECK(run(true, "sw_cf_on") == (std::vector<std::string>{"BUY 625@10.47 b1"}));
}

// big_day_gain_pct (the old OSA trader_enter.inc:1232-1250): previous close 2.00, the day's high 5.00 (+150%): the
// price 4.50 (10% under the high) waits; 3.50 (30% under, past big_day_gain_pullback_pct 20) goes on
TEST(big_day_gain_on_vs_off) {
  TradeSettings s;
  std::vector<Bar> b = {bar(4, 30, 2.10, 3.00, 2.10, 3.00), bar(9, 40, 4.00, 5.00, 4.00, 4.60)};
  CHECK(big_day_gain_reason(s, b, px(4.50), 2.00).empty());   // off
  s.big_day_gain_pct = 100;
  CHECK(!big_day_gain_reason(s, b, px(4.50), 2.00).empty());
  CHECK(big_day_gain_reason(s, b, px(3.50), 2.00).empty());
  CHECK(big_day_gain_reason(s, b, px(4.50), 3.00).empty());   // +67%: under 100%
  CHECK(big_day_gain_reason(s, b, px(4.50), 0).empty());      // no previous close: no check (fail-safe)
}

// sub1_min_dollar_volume (the old OSA planner.h:237-244 + trader_enter.inc:191-208): a row priced under $1 needs the
// session's dollar volume (finished 5 minute bars) over the floor. Reference_Price 0.50: 100,000 shares = $50,000
// under 250,000 waits; 1,000,000 shares = $500,000 goes on; a $1.20 row or no session volume: no check
TEST(sub1_min_dollar_volume_on_vs_off) {
  TradeSettings s;
  PlanRow r = long_row("P", 0.50, 0.45, 0.60, 0.70);
  r.reference_price = 0.50;
  std::vector<Bar> thin = {bar(9, 30, 0.5, 0.5, 0.5, 0.5, 100000)}, thick = {bar(9, 30, 0.5, 0.5, 0.5, 0.5, 1000000)};
  Ts now = scen::at(9, 40);
  CHECK(sub1_volume_reason(s, r, thin, now).empty());   // off
  s.sub1_min_dollar_volume = 250000;
  CHECK_EQ(sub1_volume_reason(s, r, thin, now), std::string("under $1: session $ volume 50000 under 250000"));
  CHECK(sub1_volume_reason(s, r, thick, now).empty());
  CHECK(sub1_volume_reason(s, r, {}, now).empty());
  CHECK(sub1_volume_reason(s, r, thin, scen::at(9, 32)).empty());   // the 09:30 bar's 5 minutes not finished yet
  r.reference_price = 1.20;
  CHECK(sub1_volume_reason(s, r, thin, now).empty());
}

// min_avg_dollar_volume_20d (the owner's coordinator 12/23; no price rule): a day rules core skips a LONG entry on a
// stock whose 20-session mean of (volume x close) is under the floor; no 20-session history, a short row or 0: no check
TEST(min_avg_dollar_volume_20d_reason) {
  TradeSettings s;
  PlanRow r = long_row("THIN", 5.00, 4.50, 6.00, 7.00);
  CHECK(min_adv20_reason(s, r, 100000).empty());   // 0: off
  s.min_avg_dollar_volume_20d = 1000000;
  CHECK_EQ(min_adv20_reason(s, r, 100000), std::string("20-day average $ volume 100000 under min_avg_dollar_volume_20d 1000000"));
  CHECK(min_adv20_reason(s, r, 2000000).empty());   // over the floor
  CHECK(min_adv20_reason(s, r, 0).empty());         // no 20-session history: allowed
  r.side = Dir::Short;
  CHECK(min_adv20_reason(s, r, 100000).empty());    // a short row: never checked
}

// In a day: private_rules with the floor buys LIQ (adv20 5,000,000) and NEW (no history) and not THIN (adv20 200,000); with 0
// it buys all three; ai_trader (an AI core) with the floor still places its own long on THIN
TEST(min_avg_dollar_volume_20d_in_a_day_and_not_for_ai) {
  auto run = [](double floor, const std::string &name) {
    scen::Source src;
    for(const char *s : {"LIQ", "THIN", "NEW"}) {
      src.row(9, 36, 0, s, 10.00, 9.00, 11.00, 11.00);
      src.flat(s, 9 * 60 + 35, 15 * 60 + 59, 10.00);
    }
    J sym = J::object();
    sym["LIQ"] = J{{"atr", 0.5}, {"prior_high", 10.2}, {"prior_low", 9.8}, {"prior_close", 10.0}, {"asof", "2026-12-10"}, {"adv20", 5000000.0}};
    sym["THIN"] = J{{"atr", 0.5}, {"prior_high", 10.2}, {"prior_low", 9.8}, {"prior_close", 10.0}, {"asof", "2026-12-10"}, {"adv20", 200000.0}};
    src.daily = J{{"schema", "daily_stats/1"}, {"symbols", sym}};
    CoreConfig c = scen::core("private_rules");
    c.trade.min_avg_dollar_volume_20d = floor;
    std::string out = osa_test::scratch(name);
    run_day(c, src, scen::day(), out);
    std::set<std::string> got;
    for(const J &f : read_jsonl(out + "/journal.jsonl"))
      if(f.value("type", "") == "fill" && f.value("side", "") == "BUY") got.insert(f.value("symbol", ""));
    return got;
  };
  CHECK(run(0, "sw_adv20_off") == (std::set<std::string>{"LIQ", "NEW", "THIN"}));
  CHECK(run(1000000, "sw_adv20_on") == (std::set<std::string>{"LIQ", "NEW"}));
  CoreConfig c = scen::core("ai_trader");
  c.ai.backend = AiBackend::Stub;
  c.trade.min_avg_dollar_volume_20d = 1e12;
  Session session(c, osa_test::scratch("sw_adv20_ai"), scen::day());
  MarketBook book;
  book.add("THIN", Bar{scen::at(10, 0) - 60, px(10), px(10), px(10), px(10), 1000});
  StrategyContext ctx(session, book, scen::at(10, 0));
  AiTraderStrategy st(std::make_unique<StubModel>(J{{"schema", "trade_plan/1"}, {"entries", J::array()}}), "", "");
  st.apply(ctx, J{{"schema", "trade_plan/1"}, {"day", "2026-12-11"},
                  {"entries", J::array({J{{"ticker", "THIN"}, {"buy", 10.00}, {"stop", 9.00}, {"target", 12.00}, {"shares", 10}}})}});
  CHECK_EQ(session.open_orders("THIN").size(), size_t(1));   // the AI core's own buy: no floor
}

// max_limit_drift_pct (the old OSA risk.h:188-199): a buy limit 10.00 while the stock trades at 9.40 (6.4% under it) waits
// with 5; at 9.60 (4.2%) it is placed. Off: placed at once and filled at 9.40 (the next bar's open)
TEST(max_limit_drift_on_vs_off_in_a_day) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// The direction rule: a rules core buys a "Bullish" row (or one with no direction) and refuses a "Bearish" one
TEST(a466_a_bearish_row_is_not_bought) {
  auto run = [](const std::string &direction, const std::string &name) {
    scen::Source src;
    src.row(9, 36, 0, "DIR", 10.00, 9.00, 11.00, 11.00);
    src.set_direction(direction);
    src.flat("DIR", 9 * 60 + 35, 15 * 60 + 59, 9.60);
    std::string out = osa_test::scratch(name);
    run_day(scen::core("private_rules"), src, scen::day(), out);
    return buys(out).size();
  };
  CHECK_EQ(run("Bullish", "sw_dir_bull"), std::size_t(1));
  CHECK_EQ(run("", "sw_dir_none"), std::size_t(1));
  CHECK_EQ(run("Bearish", "sw_dir_bear"), std::size_t(0));
}

// Live reload (AGENTS.md rule 7): price_qty_tiers turned on in the day applies from the next cycle, no restart.
// Two rows at 5.00 (stop 4.80): AAA at 09:36 with the tiers off (5,000 shares), BBB at 10:00 after the change at
// 09:50 (100 shares)
TEST(switch_change_applies_on_the_next_cycle) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// allow_short on the AI core (the old OSA short_trader.h:187-191): a short entry in the plan is refused with
// allow_short off, and sold short with it on (ai_trader has it on, as in the old OSA)
TEST(ai_allow_short_on_vs_off) {
  for(bool on : {false, true}) {
    CoreConfig c = scen::core("ai_trader");
    c.ai.backend = AiBackend::Stub;
    CHECK(c.trade.allow_short);   // the repo's core
    c.trade.allow_short = on;
    Session session(c, osa_test::scratch(on ? "sw_ai_short_on" : "sw_ai_short_off"), scen::day());
    MarketBook book;
    book.add("SHT", Bar{scen::at(10, 0) - 60, px(20), px(20), px(20), px(20), 1000});
    StrategyContext ctx(session, book, scen::at(10, 0));
    AiTraderStrategy st(std::make_unique<StubModel>(J{{"schema", "trade_plan/1"}, {"entries", J::array()}}), "", "");
    st.apply(ctx, J{{"schema", "trade_plan/1"}, {"day", "2026-12-11"}, {"side", "short"},
                    {"entries", J::array({J{{"ticker", "SHT"}, {"buy", 20.00}, {"stop", 21.00}, {"target", 18.00}, {"shares", 50}}})}});
    std::vector<const Order *> o = session.open_orders("SHT");
    if(!on) {
      CHECK(o.empty());
      bool refused = false;
      for(const J &r : read_jsonl(session.folder() + "/decisions.jsonl"))
        if(r.value("why", "") == "allow_short is off") refused = true;
      CHECK(refused);
      continue;
    }
    CHECK_EQ(o.size(), size_t(1));
    CHECK(o[0]->in.side == Side::Short && o[0]->in.qty == 50 && o[0]->in.limit == px(20.00));
    // filled, then the plan's exit covers it at the market
    for(const Fill &f : session.on_bar("SHT", Bar{scen::at(10, 0), px(20), px(20.1), px(19.9), px(20), 1000})) st.on_fill(ctx, f);
    CHECK_EQ(session.held_short("SHT"), Qty(50));
    st.apply(ctx, J{{"schema", "trade_plan/1"}, {"exit", J::array({"SHT"})}});
    bool cover = false;
    for(const Order *x : session.open_orders("SHT"))
      if(x->in.side == Side::Cover && x->in.type == OrderType::Market && x->in.qty == 50) cover = true;
    CHECK(cover);
  }
}

// A489: the entry filters, each off at its default
TEST(a489_the_trend_filter) {
  TradeSettings s;
  PlanRow r = long_row("T", 10, 9.5, 11, 12);
  std::vector<Bar> down, up;
  for(int m = 0; m < 240; m++) {
    const double p = 10 - m * 0.01, q = 10 + m * 0.01;
    down.push_back(bar(8 + m / 60, m % 60, p, p, p, p));
    up.push_back(bar(8 + m / 60, m % 60, q, q, q, q));
  }
  const Ts now = scen::at(12, 0);
  CHECK(entry_filter_reason(s, r, down, 0, now).empty());   // off
  s.trend_bear_frames = 4;
  CHECK_EQ(entry_filter_reason(s, r, down, 0, now), std::string("trend_bear_frames: the 5, 15, 30, 60 minute charts point down"));
  CHECK(entry_filter_reason(s, r, up, 0, now).empty());
  CHECK(entry_filter_reason(s, r, {}, 0, now).empty());   // no bars: no check
  std::vector<Bar> early(down.begin(), down.begin() + 60);   // one hour: two 30 minute bars, one of 60: not counted
  CHECK(entry_filter_reason(s, r, early, 0, scen::at(9, 0)).empty());
  s.trend_bear_frames = 2;
  CHECK_EQ(entry_filter_reason(s, r, early, 0, scen::at(9, 0)), std::string("trend_bear_frames: the 5, 15 minute charts point down"));
}

TEST(a489_the_vwap_filter) {
  TradeSettings s;
  PlanRow r = long_row("V", 10, 9.5, 11, 12);
  std::vector<Bar> b = {bar(9, 0, 5, 5, 5, 5, 1000000), bar(9, 30, 10, 10, 10, 10, 1000), bar(9, 31, 10, 10, 10, 10, 1000)};
  const Ts now = scen::at(9, 32);
  CHECK(entry_filter_reason(s, r, b, px(12), now).empty());   // off
  s.vwap_max_over_pct = 5;
  CHECK_EQ(entry_filter_reason(s, r, b, px(12), now), std::string("vwap_max_over_pct: 12 is 20.0% over the VWAP 10 (at most 5%)"));   // the early session is not in it
  CHECK(entry_filter_reason(s, r, b, px(10.4), now).empty());
  CHECK(entry_filter_reason(s, r, {}, px(12), now).empty());
}

TEST(a489_toxicity_and_fund_lists) {
  TradeSettings s;
  std::vector<PlanRow> rows = parse_plan_csv("Ticker,Company,Buy_Start,Stop_Exit,Toxicity,Toxicity_Reasons\n"
                                             "BAD,Bad Corp,10,9,65,price under $1\nFND,Direxion Daily Bull 3X Shares,10,9,,\nOK,Fine Inc,10,9,5,\n", 1);
  CHECK_EQ(rows.size(), size_t(3));
  CHECK(!rows.at(0).fund && rows.at(1).fund && !rows.at(2).fund);
  auto why = [&](int i) { return entry_filter_reason(s, rows.at(static_cast<size_t>(i)), {}, 0, scen::at(10, 0)); };
  for(int i = 0; i < 3; i++) CHECK(why(i).empty());   // off
  s.toxicity_limit = 65;
  CHECK_EQ(why(0), std::string("toxicity_limit: 65 of 65 (price under $1)"));
  CHECK(why(1).empty() && why(2).empty());   // not known, and low
  s = TradeSettings();
  s.etf_allow = {"SPY"};
  CHECK(why(0).empty() && !why(1).empty() && why(2).empty());
  s.etf_allow = {"SPY", "FND"};
  CHECK(why(1).empty());
  s.etf_deny = {"FND"};
  CHECK(!why(1).empty());
}

// In a day: the stretched row waits and is bought once the price is back near the VWAP
TEST(a489_the_filters_in_a_day) {
  auto run = [](double over, const std::string &name) {
    scen::Source src;
    src.row(9, 45, 0, "EXT", 12.00, 11.00, 14.00, 15.00);
    src.flat("EXT", 9 * 60 + 30, 9 * 60 + 44, 10.00);
    src.flat("EXT", 9 * 60 + 45, 9 * 60 + 50, 11.90);
    src.flat("EXT", 9 * 60 + 51, 15 * 60 + 59, 11.20);
    CoreConfig c = scen::core("open_momentum");
    c.trade.vwap_max_over_pct = over;
    std::string out = osa_test::scratch(name);
    run_day(c, src, scen::day(), out);
    return buys(out);
  };
  std::vector<std::string> off = run(0, "sw_vwap_off"), on = run(5, "sw_vwap_on");
  CHECK(off.size() == 1 && off[0].find("@11.9 ") != std::string::npos);
  CHECK(on.size() == 1 && on[0].find("@11.2 ") != std::string::npos);
}

// ---- A493: the old OSA's remaining entry rules

TEST(a493_every_new_rule_is_off_but_the_halt_cancel) {
  TradeSettings s;
  CHECK(s.halt_cancel);
  CHECK(s.halt_wait_min == 0 && s.max_positions_per_theme == 0 && !s.dynamic_positions && !s.short_trap);
  CHECK(s.ext_min_stop_pct == 0 && s.ext_stop_atr_mult == 0 && s.ext_min_reward_risk == 0 && s.ext_gap_risk_pct == 0);
  for(const char *core : {"public", "private_rules", "open_momentum", "short_bias"}) {
    const TradeSettings t = scen::core(core).trade;
    CHECK(t.halt_cancel && t.halt_wait_min == 0 && t.max_positions_per_theme == 0 && !t.dynamic_positions && !t.short_trap);
    CHECK(t.ext_min_stop_pct == 0 && t.ext_stop_atr_mult == 0 && t.ext_min_reward_risk == 0 && t.ext_gap_risk_pct == 0);
  }
}

TEST(a493_halted_until_it_trades_again) {
  TradeSettings s;
  Halt h;
  std::vector<Bar> b = {bar(10, 0, 5, 5, 5, 5, 100)};
  CHECK(halt_reason(s, h, b, scen::at(10, 5)).empty());   // no halt known
  h.halted = scen::at(10, 1) + 30;
  CHECK(halt_reason(s, h, b, scen::at(10, 1)).empty());   // not halted yet
  CHECK_EQ(halt_reason(s, h, b, scen::at(10, 3)), std::string("halted since 10:01:30"));
  b.push_back(bar(10, 1, 5, 5, 5, 5, 100));               // the minute of the halt itself
  CHECK(!halt_reason(s, h, b, scen::at(10, 3)).empty());
  h.resumed = scen::at(10, 6) + 30;
  CHECK(!halt_reason(s, h, b, scen::at(10, 6)).empty());  // the time is said, but it is not reached
  CHECK(halt_reason(s, h, b, scen::at(10, 7)).empty());
  h.resumed = 0;
  b.push_back(bar(10, 7, 5, 5, 5, 5, 100));               // no time said: the first bar after the halt
  CHECK(halt_reason(s, h, b, scen::at(10, 8)).empty());
  s.halt_wait_min = 5;
  CHECK_EQ(halt_reason(s, h, b, scen::at(10, 8)), std::string("halt_wait_min: trading again since 10:07:00"));
  CHECK(halt_reason(s, h, b, scen::at(10, 12)).empty());
  s.halt_wait_min = 0;
  s.halt_cancel = false;
  CHECK(halt_reason(s, h, {}, scen::at(10, 3)).empty());  // both off: no check
}

TEST(a493_rules_outside_regular_hours) {
  TradeSettings s;
  PlanRow r = long_row("X", 10, 9.9, 10.5, 11);
  r.atr14 = 1.0;
  r.reference_price = 10;
  std::string how;
  EntryPlan p = plan_of(r);
  CHECK(apply_extended_rules(s, r, scen::at(8, 0), p, how).empty());   // off: nothing changes
  CHECK(p.stop == px(9.9) && p.gap_risk == 0 && how.empty());
  s.ext_min_stop_pct = 3;
  p = plan_of(r);
  CHECK(apply_extended_rules(s, r, scen::at(8, 0), p, how).empty());
  CHECK_EQ(p.stop, px(9.7));
  p = plan_of(r);
  CHECK(apply_extended_rules(s, r, scen::at(10, 0), p, how).empty());   // the regular session is not touched
  CHECK_EQ(p.stop, px(9.9));
  s.ext_stop_atr_mult = 0.5;                                            // half a daily ATR is 5%
  p = plan_of(r);
  apply_extended_rules(s, r, scen::at(17, 0), p, how);
  CHECK_EQ(p.stop, px(9.5));
  s.ext_min_reward_risk = 1.5;
  p = plan_of(r);
  CHECK_EQ(apply_extended_rules(s, r, scen::at(17, 0), p, how), std::string("ext_min_reward_risk: 1.00 under 1.5 outside regular hours"));
  s = TradeSettings();
  s.ext_gap_risk_pct = 3;
  p = plan_of(r);
  apply_extended_rules(s, r, scen::at(17, 0), p, how);
  CHECK_EQ(p.gap_risk, px(0.3));
  CHECK_EQ(p.stop, px(9.9));
}

TEST(a493_positions_in_a_weak_market) {
  TradeSettings s;
  s.max_open_positions = 5;
  CHECK_EQ(regime_positions(s, "bear"), 5);   // off
  s.dynamic_positions = true;
  CHECK_EQ(regime_positions(s, "bull"), 5);
  CHECK_EQ(regime_positions(s, "neutral"), 3);
  CHECK_EQ(regime_positions(s, "bear"), 2);
  CHECK_EQ(regime_positions(s, "unknown"), 5);   // not known: no limit of its own
}

TEST(a493_the_short_trap) {
  TradeSettings s;
  std::vector<Bar> b = {bar(9, 30, 10, 10.2, 9.9, 10.1, 100), bar(9, 35, 10.1, 10.3, 10, 10.2, 100),
                        bar(9, 40, 10.2, 10.6, 10.2, 10.5, 100), bar(9, 45, 10.5, 10.5, 10, 10.1, 100)};
  EntryPlan p;
  p.side = Dir::Short;
  p.buy = px(9), p.stop = px(9.5), p.t1 = px(8);
  std::string why;
  CHECK(!apply_short_trap(s, b, scen::at(9, 50), p, why));   // off
  s.short_trap = true;
  s.confirm_buy_pad_pct = 0;
  s.confirm_stop_buffer_pct = 0;
  CHECK(apply_short_trap(s, b, scen::at(9, 50), p, why));
  CHECK_EQ(why, std::string("short_trap: the break of 10.3 failed"));
  CHECK(p.buy == px(10.1) && p.stop == px(10.6) && p.t1 == px(9.1) && p.source == "short_trap");
  EntryPlan q;
  b[3] = bar(9, 45, 10.5, 10.6, 10.35, 10.4, 100);           // it held over the broken high
  CHECK(!apply_short_trap(s, b, scen::at(9, 50), q, why));
  CHECK(!apply_short_trap(s, b, scen::at(8, 50), q, why));
}

namespace {

// a day of the rules strategy with its rows on the list all day, bars from `price` (0: no bar), and halts
struct RuleDay {
  std::vector<std::string> buys, sells, cancels;   // "HH:MM SYM"
};
RuleDay rule_day(const CoreConfig &c, const std::vector<PlanRow> &rows, FixedHaltSource &halts, const std::string &name,
                 const std::function<Bar(int, const std::string &)> &price, const std::string &regime = "bull",
                 const std::function<std::string(const std::string &)> &theme = nullptr) {
  const std::string out = osa_test::scratch(name);
  SipRulesStrategy st;
  if(theme) st.set_themes(theme);
  st.set_day_regime(regime);
  DayRunner r(c, scen::day(), out, &st);
  r.session().set_halts(&halts);
  for(int m = 9 * 60 + 30; m <= 10 * 60 + 30; m++) {
    std::vector<std::pair<std::string, Bar>> bars;
    for(const PlanRow &row : rows) {
      const Bar b = price(m, row.symbol);
      if(b.c > 0) bars.push_back({row.symbol, b});
    }
    r.minute(m, bars, {}, m == 9 * 60 + 35 ? &rows : nullptr);
  }
  RuleDay d;
  for(const J &x : read_jsonl(out + "/journal.jsonl")) {
    if(x.value("type", "") != "fill") continue;
    (x.value("side", "") == "BUY" ? d.buys : d.sells).push_back(x.value("time", "").substr(11, 5) + " " + x.value("symbol", ""));
  }
  for(const J &x : read_jsonl(out + "/decisions.jsonl"))
    if(x.value("action", "") == "entry_halted") d.cancels.push_back(x.value("symbol", ""));
  return d;
}

Bar flat_at(int m, double p) {
  return Bar{cal::from_et(scen::day(), m), px(p), px(p), px(p), px(p), 1000};
}

}  // namespace

// The buy at 10 works while the price is 10.10; halted from 9:50:30 to 9:56, known at 9:52; it falls to 9.95 at 10:00
TEST(a493_a_halt_takes_a_working_buy_back) {
  const std::vector<PlanRow> rows = {long_row("HLT", 10, 9.5, 11, 12)};
  auto price = [](int m, const std::string &) { return flat_at(m, m > 590 && m < 596 ? 0 : m < 600 ? 10.10 : 9.95); };
  auto run = [&](bool cancel, int wait, const std::string &name) {
    FixedHaltSource h;
    Halt x;
    x.halted = scen::at(9, 50) + 30;
    x.text = "HLT trading halted (LUDP)";
    h.items["HLT"].push_back({scen::at(9, 52), x});
    CoreConfig c = scen::core("public");
    c.trade.halt_cancel = cancel;
    c.trade.halt_wait_min = wait;
    return rule_day(c, rows, h, name, price);
  };
  RuleDay on = run(true, 0, "sw_halt_on"), off = run(false, 0, "sw_halt_off"), wait = run(true, 10, "sw_halt_wait");
  CHECK_EQ(on.cancels.size(), size_t(1));
  CHECK((on.buys) == (std::vector<std::string>{"10:00 HLT"}) || on.buys == (std::vector<std::string>{"10:01 HLT"}));   // offered again after it
  CHECK(off.cancels.empty() && off.buys.size() == 1);
  CHECK_EQ(wait.cancels.size(), size_t(1));
  CHECK(wait.buys.size() == 1 && wait.buys[0] >= std::string("10:06"));
}

TEST(a493_a_halt_of_another_time_changes_nothing) {
  const std::vector<PlanRow> rows = {long_row("HLT", 10, 9.5, 11, 12)};
  auto price = [](int m, const std::string &) { return flat_at(m, m < 600 ? 10.10 : 9.95); };
  FixedHaltSource h;
  Halt x;
  x.halted = scen::at(9, 31);
  x.resumed = scen::at(9, 36);
  h.items["HLT"].push_back({scen::at(9, 40), x});   // told late: it was over before the stock was offered again
  RuleDay d = rule_day(scen::core("public"), rows, h, "sw_halt_old", price);
  CHECK(d.cancels.empty());
  CHECK_EQ(d.buys.size(), size_t(1));
}

TEST(a493_themes_and_a_weak_market_hold_entries_back) {
  std::vector<PlanRow> rows = {long_row("AAA", 10, 9.5, 11, 12), long_row("BBB", 10, 9.5, 11, 12), long_row("CCC", 10, 9.5, 11, 12),
                               long_row("NNN", 10, 9.5, 11, 12)};
  auto price = [](int m, const std::string &) { return flat_at(m, 10); };
  auto theme = [](const std::string &s) { return std::string(s == "NNN" ? "" : s == "CCC" ? "energy" : "fund"); };
  FixedHaltSource h;
  CoreConfig c = scen::core("public");
  c.trade.max_open_positions = 4;
  CHECK_EQ(rule_day(c, rows, h, "sw_room_off", price, "bear", theme).buys.size(), size_t(4));
  c.trade.max_positions_per_theme = 1;
  RuleDay d = rule_day(c, rows, h, "sw_theme", price, "bear", theme);
  CHECK_EQ(d.buys.size(), size_t(3));   // one fund, the energy stock and the one with no theme
  CHECK(std::none_of(d.buys.begin(), d.buys.end(), [](const std::string &x) { return x.find("BBB") != std::string::npos; }));
  c.trade.max_positions_per_theme = 0;
  c.trade.dynamic_positions = true;
  CHECK_EQ(rule_day(c, rows, h, "sw_bear", price, "bear", theme).buys.size(), size_t(1));      // 4 x 0.3
  CHECK_EQ(rule_day(c, rows, h, "sw_neutral", price, "neutral", theme).buys.size(), size_t(2));   // 4 x 0.6
  CHECK_EQ(rule_day(c, rows, h, "sw_bull", price, "bull", theme).buys.size(), size_t(4));
}

// the old OSA: a raised stop at or over the market sells at once. Here the stop is placed over the market and the next
// minute sells the shares: the position is never left waiting under its stop
TEST(a493_a_raised_stop_over_the_market_sells_at_once) {
  const std::vector<PlanRow> rows = {long_row("UPP", 10, 9.5, 12, 13)};
  auto price = [](int m, const std::string &) {
    if(m < 590) return flat_at(m, 10);
    if(m == 590) return Bar{cal::from_et(scen::day(), m), px(10), px(10.60), px(9.90), px(9.90), 1000};   // over 1 R, back under the cost
    return flat_at(m, 9.90);
  };
  FixedHaltSource h;
  CoreConfig c = scen::core("public");
  c.trade.breakeven_at_r = 1;
  c.trade.exit_trail = false;
  RuleDay d = rule_day(c, rows, h, "sw_raised_stop", price);
  CHECK_EQ(d.buys.size(), size_t(1));
  CHECK((d.sells) == (std::vector<std::string>{"09:51 UPP"}) || d.sells == (std::vector<std::string>{"09:52 UPP"}));
}

TEST(a493_halts_come_from_the_news_store) {
  const std::string prod_root = osa_test::scratch("sw_halt_store"), file = prod_root + "/news/items/2026-12-23.jsonl", rec = prod_root + "/inputs.jsonl";
  std::filesystem::create_directories(prod_root + "/news/items");
  auto line = [&](const char *sym, const char *time, const char *fetched, const char *resumed) {
    std::ofstream(file, std::ios::app) << J{{"id", "x"}, {"symbols", {sym}}, {"time", time}, {"title", std::string(sym) + " trading halted (LUDP)"}, {"kind", "halt"},
                                            {"fetched", fetched}, {"extra", {{"reason", "LUDP"}, {"resumed", resumed}}}}.dump() << "\n";
  };
  const cal::Date day{2026, 12, 23};
  auto at = [&](int m) { return cal::from_et(day, m); };
  line("BLIV", "2026-12-23T14:30:37Z", "2026-12-23T14:31:02Z", "12/23/2026");
  std::ofstream(file, std::ios::app) << "{\"id\":\"n\",\"kind\":\"news\",\"symbols\":[\"BLIV\"],\"title\":\"no \\\"halt\\\" item\"}\n";
  FileHaltSource s(prod_root, day, rec);
  CHECK_EQ(s.get("BLIV", at(571)).halted, 0);                       // fetched at 9:31:02
  Halt h = s.get("BLIV", at(572));
  CHECK_EQ(h.halted, at(570) + 37);
  CHECK_EQ(h.resumed, 0);                                           // only the date is said
  CHECK_EQ(s.get("AAA", at(572)).halted, 0);
  line("BLIV", "2026-12-23T14:30:37Z", "2026-12-23T14:41:01Z", "12/23/2026 09:40:37");
  CHECK_EQ(s.get("BLIV", at(581)).resumed, 0);
  CHECK_EQ(s.get("BLIV", at(583)).resumed, at(580) + 37);           // first asked at 9:43, though known at 9:41:01
  FileHaltSource again(prod_root, day, rec);                               // a restart sees each at the same minute
  CHECK_EQ(again.get("BLIV", at(572)).resumed, 0);
  CHECK_EQ(again.get("BLIV", at(582)).resumed, 0);
  CHECK_EQ(again.get("BLIV", at(583)).resumed, at(580) + 37);
  CHECK_EQ(FileHaltSource(prod_root + "/none", day).get("BLIV", at(583)).halted, 0);
}

// adv20 from the hourly bar store: the 20 newest stored days before the day; each stock's mean of the day's sum of
// slot volume x slot close; a day without the stock counts 0; a stock on none is absent; fewer days: nothing known
TEST(adv20_from_the_hourly_store) {
  std::string dir = osa_test::scratch("adv20_store");
  auto write_day = [&](const cal::Date &d, bool with_bbb) {
    std::vector<double> v(32, 0.0), c(32, NAN);
    v[0] = 1000;
    c[0] = 10;   // AAA: 1000 x 10 = 10,000 dollars a day
    v[20] = 500;
    c[20] = 12;  // + 500 x 12 = 6,000: 16,000
    J closes_a = J::array();
    for(double x : c) closes_a.push_back(std::isnan(x) ? J(nullptr) : J(x));
    J doc = {{"schema", "halfhour_bars/1"}, {"day", cal::iso(d)},
             {"symbols", {{"AAA", v}}}, {"closes", {{"AAA", closes_a}}}};
    if(with_bbb) {
      doc["symbols"]["BBB"] = std::vector<double>{2000};   // 2000 x 5 = 10,000 on the days it is there
      doc["closes"]["BBB"] = J::array({5.0});
    }
    atomic_write(dir + "/" + cal::iso(d) + ".json", doc.dump());
  };
  cal::Date day{2026, 12, 22};
  std::vector<cal::Date> days;
  for(long z = cal::days_from_civil(day) - 1; days.size() < 20; z--) {
    cal::Date d = cal::civil_from_days(z);
    if(cal::is_trading_day(d)) days.push_back(d);
  }
  for(size_t i = 0; i < 19; i++) write_day(days[i], i < 10);
  CHECK(adv20_from_hourly_store(dir, day).empty());   // 19 days stored: not known
  write_day(days[19], false);
  write_day(day, true);   // the day itself is never counted
  std::map<std::string, double> a = adv20_from_hourly_store(dir, day);
  CHECK_EQ(a.size(), size_t(2));
  CHECK_EQ(a["AAA"], 16000.0);
  CHECK_EQ(a["BBB"], 5000.0);   // 10 days of 10,000, 10 days absent (0): 100,000 / 20
  CHECK(!a.count("CCC"));
}

// min_avg_dollar_volume_20d 1,000,000 with adv20_source feed_then_store: the feed's adv20 wins when it has one; a stock
// the feed lacks takes the store's (a thin one waits); a stock in neither is allowed (adv20_src none); feed_only
// ignores the store. AAA's row at 09:36, buy 5.00, flat at 4.98
TEST(adv20_source_feed_then_store) {
  auto run = [](const std::string &name, double feed, double store, const std::string &source) {
    scen::Source src;
    src.row(9, 36, 0, "AAA", 5.00, 4.80, 5.50, 5.80);
    src.flat("AAA", 9 * 60 + 30, 9 * 60 + 50, 4.98);
    CoreConfig c = scen::core("public");
    c.trade.min_avg_dollar_volume_20d = 1000000;
    c.trade.adv20_source = source;
    std::map<std::string, DailyStats> daily;
    if(feed > 0) {
      DailyStats st;
      st.prior_close = 4.9;
      st.prior_high = 5;
      st.prior_low = 4.8;
      st.atr = 0.2;
      st.adv20 = feed;
      daily["AAA"] = st;
    }
    SipRulesStrategy st(nullptr, daily);
    CHECK_EQ(st.wants_adv20("AAA"), !(feed > 0));
    if(store > 0) st.add_adv20("AAA", store);
    std::string out = osa_test::scratch(name);
    run_day(c, src, scen::day(), out, "", &st);
    std::string why;
    for(const J &x : read_jsonl(out + "/decisions.jsonl"))
      if(x.value("symbol", "") == "AAA" && (x.value("result", "") == "placed" || x.value("result", "") == "waiting")) {
        why = x.value("result", "") + ": " + x.value("why", "");
        break;
      }
    return why;
  };
  std::string w = run("adv_feed_wins", 2e6, 5e5, "feed_then_store");   // in both: the feed's 2,000,000
  CHECK(w.rfind("placed", 0) == 0 && w.find("adv20_src feed 2000000") != std::string::npos);
  w = run("adv_store_thin", 0, 5e5, "feed_then_store");                // the store only: 500,000 < 1,000,000
  CHECK(w.rfind("waiting", 0) == 0 && w.find("(adv20_src store)") != std::string::npos);
  w = run("adv_store_ok", 0, 3e6, "feed_then_store");
  CHECK(w.rfind("placed", 0) == 0 && w.find("adv20_src store 3000000") != std::string::npos);
  w = run("adv_none", 0, 0, "feed_then_store");                        // in neither: allowed (rule 11)
  CHECK(w.rfind("placed", 0) == 0 && w.find("adv20_src none") != std::string::npos);
  w = run("adv_feed_only", 0, 5e5, "feed_only");                       // the store is not used
  CHECK(w.rfind("placed", 0) == 0 && w.find("adv20_src none") != std::string::npos);
  {   // the setting: two values, the default feed_then_store
    CoreConfig x;
    std::vector<std::string> e;
    CHECK(load_core_config(J{{"name", "t"}, {"model", "sip_rules"}, {"settings", {{"adv20_source", "feed_only"}}}}, x, e));
    CHECK_EQ(x.trade.adv20_source, std::string("feed_only"));
    CHECK(!load_core_config(J{{"name", "t"}, {"model", "sip_rules"}, {"settings", {{"adv20_source", "store"}}}}, x, e));
    CHECK_EQ(TradeSettings().adv20_source, std::string("feed_then_store"));
  }
  w = run("adv_feed_thin", 4e5, 3e6, "feed_then_store");               // the feed's thin value wins over the store's
  CHECK(w.rfind("waiting", 0) == 0 && w.find("(adv20_src feed)") != std::string::npos);
}

// max_order_pct_adv (the old OSA's virtual_max_order_pct_adv, trader_enter_main.inc liquidity_reason): AAA's row at 09:36,
// buy 5.00, stop 4.80. Off, it is placed for Q shares (the core's sizing). At 1%, the volume in shares is adv20 / 5.00:
// adv20 = Q x 500 gives Q x 100 shares a day, 1% = Q: Q is not over it, placed; adv20 = (Q - 1) x 500 gives a limit of
// Q - 1: refused, "liquidity: Q shares over 1% of the average daily volume (Q - 1) x 100 shares (adv20_src feed)"; the
// same from the hourly store says adv20_src store; a stock with no 20-day volume is not limited
// The manager reads the hourly store's adv20 for a core that has either setting using it on (12/24 simulator: with
// max_order_pct_adv alone, stocks the feed had no adv20 for were never limited, as the store was read only for the
// floor); both off, nothing is read and nothing recorded (the days before replay as they ran); feed_only never
TEST(adv20_store_read_for_the_floor_or_the_order_limit) {
  CHECK(!adv20_store_wanted(0, 0, "feed_then_store"));
  CHECK(adv20_store_wanted(1000000, 0, "feed_then_store"));
  CHECK(adv20_store_wanted(0, 1, "feed_then_store"));
  CHECK(adv20_store_wanted(1000000, 1, "feed_then_store"));
  CHECK(!adv20_store_wanted(0, 1, "feed_only"));
  CHECK(!adv20_store_wanted(1000000, 0, "feed_only"));
  TradeSettings t;   // shipped: both off
  CHECK(!adv20_store_wanted(t.min_avg_dollar_volume_20d, t.max_order_pct_adv, t.adv20_source));
}

TEST(max_order_pct_adv_refuses_an_order_over_the_volume) {
  struct Out {
    std::string result, why;
    Qty qty = 0;
  };
  auto run = [](const std::string &name, double pct, double feed, double store) {
    scen::Source src;
    src.row(9, 36, 0, "AAA", 5.00, 4.80, 5.50, 5.80);
    src.flat("AAA", 9 * 60 + 30, 9 * 60 + 50, 4.98);
    CoreConfig c = scen::core("public");
    c.trade.max_order_pct_adv = pct;
    std::map<std::string, DailyStats> daily;
    if(feed > 0) {
      DailyStats st;
      st.prior_close = 4.9;
      st.prior_high = 5;
      st.prior_low = 4.8;
      st.atr = 0.2;
      st.adv20 = feed;
      daily["AAA"] = st;
    }
    SipRulesStrategy st(nullptr, daily);
    if(store > 0) st.add_adv20("AAA", store);
    std::string out = osa_test::scratch(name);
    run_day(c, src, scen::day(), out, "", &st);
    Out o;
    for(const J &x : read_jsonl(out + "/decisions.jsonl"))
      if(x.value("symbol", "") == "AAA" && (x.value("result", "") == "placed" || x.value("result", "") == "refused")) {
        o.result = x.value("result", "");
        o.why = x.value("why", "");
        break;
      }
    for(const J &x : read_jsonl(out + "/journal.jsonl"))
      if(x.value("type", "") == "order" && x.value("symbol", "") == "AAA" && x.value("purpose", "") == "entry") {
        o.qty = x.value("qty", Qty(0));
        break;
      }
    return o;
  };
  Out off = run("adv_cap_off", 0, 0, 0);
  CHECK_EQ(off.result, std::string("placed"));
  Qty q = off.qty;
  CHECK(q > 1);
  Out at = run("adv_cap_at", 1, static_cast<double>(q) * 500, 0);   // the limit is exactly Q: not over it
  CHECK_EQ(at.result, std::string("placed"));
  CHECK_EQ(at.qty, q);
  Out over = run("adv_cap_over", 1, static_cast<double>(q - 1) * 500, 0);
  CHECK_EQ(over.result, std::string("refused"));
  CHECK_EQ(over.qty, Qty(0));
  // (a switch's note may follow it after "; ")
  CHECK(over.why.rfind("liquidity: " + std::to_string(q) + " shares over 1% of the average daily volume " +
                           std::to_string((q - 1) * 100) + " shares (adv20_src feed)", 0) == 0);
  Out store = run("adv_cap_store", 1, 0, static_cast<double>(q - 1) * 500);
  CHECK_EQ(store.result, std::string("refused"));
  CHECK(store.why.find("(adv20_src store)") != std::string::npos);
  Out none = run("adv_cap_none", 1, 0, 0);   // no 20-day volume known: not limited
  CHECK_EQ(none.result, std::string("placed"));
  CHECK_EQ(none.qty, q);
  {   // the setting: 0 (off) by default, 0-100
    CoreConfig x;
    std::vector<std::string> e;
    CHECK(load_core_config(J{{"name", "t"}, {"model", "sip_rules"}, {"settings", {{"max_order_pct_adv", 1}}}}, x, e));
    CHECK_EQ(x.trade.max_order_pct_adv, 1.0);
    CHECK(!load_core_config(J{{"name", "t"}, {"model", "sip_rules"}, {"settings", {{"max_order_pct_adv", 101}}}}, x, e));
    CHECK_EQ(TradeSettings().max_order_pct_adv, 0.0);
  }
}

TEST_MAIN()
