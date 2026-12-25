// SPDX-License-Identifier: GPL-3.0-or-later
// The shared executor's entry rules: level checks, min/max stop, reward/risk, missed entry, sizing, two legs,
// and the entry time limits (run through run_day on hand-built days).
#include "scenario.h"
#include "test_main.h"

using namespace osa;

static CoreConfig base() {
  CoreConfig c;
  c.name = "t";
  c.trade.max_position_dollars = 10000;
  c.trade.max_risk_per_trade = 100;
  c.trade.max_total_exposure = 25000;
  c.trade.max_open_positions = 5;
  c.trade.split_min_reward_risk = 99;
  return c;
}

struct Rig {
  CoreConfig cfg;
  Session s;
  MarketBook book;
  Executor ex;
  explicit Rig(CoreConfig c) : cfg(c), s(c, "", scen::day()) {}
  OfferResult offer(double buy, double stop, double t1, double add = 0, const std::string &sym = "A") {
    StrategyContext ctx(s, book, scen::at(10, 0));
    EntryPlan p;
    p.symbol = sym;
    p.buy = px(buy);
    p.stop = px(stop);
    p.t1 = px(t1);
    p.t2 = px(t1);
    p.add = px(add);
    return ex.offer(ctx, p);
  }
  std::vector<const Order *> orders() { return s.open_orders(); }
};

// A163: a long entry waits (Retry, nothing placed) while the last price is at or under its stop; it is placed once the
// price is back over the stop. Before, it was placed, filled under the stop and was stopped out at once.
TEST(long_entry_waits_while_the_last_price_is_under_the_stop) {
  Rig r(base());
  r.book.add("A", Bar{scen::at(9, 59), px(8.95), px(8.95), px(8.95), px(8.95), 1});
  OfferResult o = r.offer(10, 9, 11);
  CHECK(o.status == Offer::Retry);
  CHECK_EQ(o.reason, std::string("the last price is at or under the stop"));
  CHECK(r.orders().empty());
  r.book.add("A", Bar{scen::at(9, 59), px(9.00), px(9.00), px(9.00), px(9.00), 1});
  CHECK(r.offer(10, 9, 11).status == Offer::Retry);   // at the stop: still waits
  r.book.add("A", Bar{scen::at(9, 59), px(9.50), px(9.50), px(9.50), px(9.50), 1});
  CHECK(r.offer(10, 9, 11).status == Offer::Placed);
}

// A189: nor while the last bar's low is at or under the stop (12/21 WIMI: close 2.30 over the 2.23 stop, low 2.21)
TEST(long_entry_waits_while_the_last_bar_traded_under_the_stop) {
  Rig r(base());
  r.book.add("A", Bar{scen::at(9, 59), px(9.40), px(9.60), px(8.98), px(9.50), 1});
  OfferResult o = r.offer(10, 9, 11);
  CHECK(o.status == Offer::Retry);
  CHECK_EQ(o.reason, std::string("the last bar's low is at or under the stop"));
  CHECK(r.orders().empty());
  r.book.add("A", Bar{scen::at(9, 59), px(9.50), px(9.60), px(9.00), px(9.55), 1});
  CHECK(r.offer(10, 9, 11).status == Offer::Retry);   // the low at the stop: still waits
  r.book.add("A", Bar{scen::at(9, 59), px(9.50), px(9.60), px(9.01), px(9.55), 1});
  CHECK(r.offer(10, 9, 11).status == Offer::Placed);
}

TEST(level_checks) {
  Rig r(base());
  CHECK_EQ(r.offer(10, 10, 11).reason, std::string("the stop is not under the buy"));
  CHECK_EQ(r.offer(10, 9, 10).reason, std::string("target 1 is not over the buy"));
  CHECK(r.offer(10, 9, 11).status == Offer::Placed);
  CHECK_EQ(r.offer(10, 9, 11).reason, std::string("working"));
}

TEST(stop_distance_and_reward_risk) {
  CoreConfig c = base();
  c.trade.max_stop_pct = 5;
  c.trade.min_entry_reward_risk = 2;
  Rig r(c);
  CHECK_EQ(r.offer(10, 9.40, 12).reason, std::string("the stop is farther than max_stop_pct"));
  CHECK_EQ(r.offer(10, 9.60, 10.70).reason, std::string("reward/risk under min_entry_reward_risk"));
  CHECK(r.offer(10, 9.60, 10.80).status == Offer::Placed);
  CHECK_EQ(r.orders()[0]->in.qty, Qty(250));   // 100 / 0.40
}

TEST(min_stop_widens) {
  CoreConfig c = base();
  c.trade.min_stop_pct = 4;
  Rig r(c);
  CHECK(r.offer(10, 9.90, 11).status == Offer::Placed);   // widened to 9.60: risk 0.40
  CHECK_EQ(r.orders()[0]->in.qty, Qty(250));
  CHECK_EQ(r.orders()[0]->in.risk_stop, px(9.60));
}

TEST(sizing_by_cost_cash_and_max_shares) {
  CoreConfig c = base();
  c.trade.max_risk_per_trade = 10000;
  Rig r(c);
  r.offer(10, 9, 11);
  CHECK_EQ(r.orders()[0]->in.qty, Qty(1000));   // 10,000 / 10
  CoreConfig d = base();
  d.trade.max_shares = 30;
  Rig q(d);
  q.offer(10, 9, 11);
  CHECK_EQ(q.orders()[0]->in.qty, Qty(30));
}

// No price rule (owner 12/23): a $0.0004 and a $500,000 entry size to whole shares, never 0 or an overflow; the
// sub-dollar levels keep their 1/10000 tick, the dollar ones whole cents, each on its side of the buy
TEST(no_price_rule_sizes_and_ticks_at_both_ends) {
  CoreConfig c = base();
  c.trade.max_shares = 100000000;
  Rig r(c);
  CHECK(r.offer(0.0004, 0.0003, 0.0006, 0, "TINY").status == Offer::Placed);
  const Order *o = r.orders().back();
  CHECK_EQ(o->in.limit, Px(4));
  CHECK_EQ(o->in.risk_stop, Px(3));
  CHECK(o->in.qty > 0);
  CHECK(o->in.qty <= Qty(25000000));                  // max_position_dollars 10,000 / 0.0004
  CHECK(o->in.qty * o->in.limit <= px(10000));         // its cost fits (no overflow in Money)
  CoreConfig d = base();
  d.trade.max_position_dollars = 1000000;
  d.trade.max_total_exposure = 1000000;
  d.trade.max_risk_per_trade = 100000;
  d.trade.virtual_cash = 2000000;
  Rig q(d);
  OfferResult big = q.offer(500000, 490000, 520000, 0, "HUGE");
  CHECK(big.status == Offer::Placed);
  CHECK_EQ(q.orders().back()->in.qty, Qty(2));         // 1,000,000 / 500,000
  CHECK_EQ(q.orders().back()->in.limit, px(500000));
  // too small an account for one share: refused or waits, never a 0-share order
  Rig poor(base());
  OfferResult p = poor.offer(500000, 490000, 520000, 0, "HUGE");
  CHECK(p.status != Offer::Placed);
  CHECK(poor.orders().empty());
}

// A min_stop_pct widening that rounds back onto the buy (the cent tick at $1 and over) is refused, never a 0 risk
// (a divide by zero in the size); under $1 the 1/10000 tick keeps the stop under the buy
TEST(a_stop_rounding_onto_the_buy_is_refused) {
  CoreConfig c = base();
  c.trade.min_stop_pct = 0.1;   // 0.002 at 2.00: the cent tick rounds 1.998 to 2.00
  Rig r(c);
  OfferResult o = r.offer(2.00, 1.999, 2.10);
  CHECK(o.status == Offer::Refused);
  CHECK_EQ(o.reason, std::string("the stop or target 1 rounds onto the buy"));
  CHECK(r.orders().empty());
  Rig s(c);
  CHECK(s.offer(0.50, 0.4999, 0.60, 0, "SUB").status == Offer::Placed);   // widened to 0.4995
  CHECK_EQ(s.orders().back()->in.risk_stop, px(0.4995));
  CHECK(s.orders().back()->in.risk_stop < s.orders().back()->in.limit);
}

TEST(missed_entry_half_or_refuse) {
  Rig r(base());
  r.book.add("A", Bar{scen::at(9, 59), px(11), px(11), px(11), px(11), 1});
  r.offer(10, 9, 11);
  CHECK_EQ(r.orders()[0]->in.qty, Qty(50));   // 100 / 1 x 0.5
  CoreConfig c = base();
  c.trade.missed_entry = MissedEntry::Refuse;
  Rig q(c);
  q.book.add("A", Bar{scen::at(9, 59), px(11), px(11), px(11), px(11), 1});
  CHECK_EQ(q.offer(10, 9, 11).reason, std::string("missed: the price is at target 1"));
}

// D20: one entry per position; the plan's add price never makes a second leg
TEST(one_leg_even_with_an_add_price) {
  Rig r(base());
  CHECK_EQ(r.offer(10, 9, 11, 9.5).reason, std::string("placed"));
  CHECK_EQ(r.orders().size(), size_t(1));
}

TEST(entry_hard_ttl) {
  scen::Source src;
  src.row(10, 0, 0, "TTL", 10.00, 9.50, 11.00, 11.00);
  src.flat("TTL", 10 * 60, 10 * 60 + 40, 10.05);   // never at 10.00 for 40 minutes
  src.flat("TTL", 10 * 60 + 41, 11 * 60, 9.90);
  CoreConfig c = base();
  c.trade.entry_ttl_min = 0;
  c.trade.entry_ttl_hard_min = 30;
  std::string out = osa_test::scratch("ex_ttl");
  DaySummary s = run_day(c, src, scen::day(), out);
  CHECK_EQ(s.fills, 0);
}

// CHANGELOG A97 (12/17-12/18, core public): an entry whose ticker gets no bars was never aged (the time limit ran only
// in the bar handler), so it worked from 04:01 to the 15:55 flatten and held a max_open_positions slot all day. Now it
// expires at entry_ttl_hard_min ("entry expired (no bars)") and the slot goes to the next row.
TEST(entry_with_no_bars_expires_and_frees_the_slot) {
  scen::Source src;
  src.row(10, 0, 0, "NOBAR", 10.00, 9.50, 11.00, 11.00);    // no bar of NOBAR all day
  src.row(10, 5, 0, "OTHER", 20.00, 19.00, 22.00, 22.00);   // waits: max_open_positions 1
  src.flat("OTHER", 10 * 60, 10 * 60 + 39, 20.05);
  src.bar("OTHER", 10, 40, 20.05, 20.05, 19.95, 20.00);     // the buy at 20.00 fills here (once placed)
  src.flat("OTHER", 10 * 60 + 41, 15 * 60 + 59, 20.00);
  CoreConfig c = base();
  c.trade.max_open_positions = 1;
  c.trade.entry_ttl_min = 15;
  c.trade.entry_ttl_away_pct = 1.5;
  c.trade.entry_ttl_hard_min = 30;
  std::string out = osa_test::scratch("ex_ttl_nobars");
  DaySummary s = run_day(c, src, scen::day(), out);
  std::map<long long, std::string> sym;
  std::string nobar_cancel;
  std::string nobar_cancel_t;
  bool other_bought = false;
  for(const J &r : read_jsonl(out + "/journal.jsonl")) {
    std::string type = r.value("type", "");
    if(type == "order") sym[r["id"].get<long long>()] = r.value("symbol", "");
    if(type == "cancel" && sym[r["id"].get<long long>()] == "NOBAR") {
      nobar_cancel = r.value("why", "");
      nobar_cancel_t = r.value("time", "");
    }
    if(type == "fill" && r.value("symbol", "") == "OTHER" && r.value("side", "") == "BUY") other_bought = true;
  }
  CHECK_EQ(nobar_cancel, std::string("entry expired (no bars)"));
  CHECK_EQ(nobar_cancel_t, cal::et_iso(scen::at(10, 30)));
  CHECK(other_bought);
  CHECK(s.fills >= 1);
}

// The same with the entry's track lost (an orphaned working entry order): the clock cancels it at the hard limit too
TEST(orphaned_entry_order_expires) {
  CoreConfig c = base();
  c.trade.entry_ttl_hard_min = 30;
  Rig r(c);
  OrderIntent o;
  o.symbol = "ORPH";
  o.side = Side::Buy;
  o.type = OrderType::Limit;
  o.limit = px(10);
  o.qty = 10;
  o.purpose = Purpose::Entry;
  o.tag = "b1";
  o.risk_stop = px(9);
  StrategyContext c0(r.s, r.book, scen::at(10, 0));
  CHECK(c0.submit(o).ok);   // not through the executor: no track
  CHECK(r.offer(20, 19, 22, 0, "TRK").status == Offer::Placed);   // tracked, no bars either
  StrategyContext c29(r.s, r.book, scen::at(10, 29));
  r.ex.on_clock(c29);
  CHECK_EQ(r.orders().size(), size_t(2));   // 29 minutes: both still work (no price: the away test waits for the hard limit)
  StrategyContext c30(r.s, r.book, scen::at(10, 30));
  r.ex.on_clock(c30);
  CHECK_EQ(r.orders().size(), size_t(0));
  CHECK(!r.ex.working("TRK"));
}

// The soft limit with a price but no bar this minute: entry_ttl_min and entry_ttl_away_pct still apply
TEST(entry_ttl_away_runs_without_a_bar) {
  CoreConfig c = base();
  c.trade.entry_ttl_min = 15;
  c.trade.entry_ttl_away_pct = 1.5;
  c.trade.entry_ttl_hard_min = 30;
  Rig r(c);
  r.book.add("A", Bar{scen::at(9, 59), px(10.50), px(10.50), px(10.50), px(10.50), 1});
  CHECK(r.offer(10, 9, 12).status == Offer::Placed);
  StrategyContext c14(r.s, r.book, scen::at(10, 14));
  r.ex.on_clock(c14);
  CHECK(r.ex.working("A"));
  StrategyContext c15(r.s, r.book, scen::at(10, 15));
  r.ex.on_clock(c15);   // 15 minutes, the last price 5% over the buy: expired
  CHECK(!r.ex.working("A"));
  CHECK_EQ(r.orders().size(), size_t(0));
}

// C8: an AI core in virtual keeps no entry time limit, tracked or not, bars or none
TEST(ai_virtual_entry_does_not_expire_on_the_clock) {
  CoreConfig c = base();
  c.model = ModelType::AiTrader;
  c.run_mode = RunMode::Virtual;
  c.trade.entry_ttl_min = 15;
  c.trade.entry_ttl_hard_min = 30;
  CHECK(gate_mode(c) == GateMode::AiVirtualFree);
  Rig r(c);
  StrategyContext c0(r.s, r.book, scen::at(10, 0));
  EntryPlan p;
  p.symbol = "AI";
  p.buy = px(10);
  p.stop = px(9);
  p.t1 = px(12);
  p.shares = 10;
  p.own_risk = true;
  CHECK(r.ex.offer(c0, p).status == Offer::Placed);
  for(int m : {30, 60, 300}) {
    StrategyContext cm(r.s, r.book, scen::at(10, 0) + m * 60);
    r.ex.on_clock(cm);
  }
  CHECK(r.ex.working("AI"));
  CHECK_EQ(r.orders().size(), size_t(1));
}

// cancel_entries_at_cutoff_since: from that time a rules core's working entry is cancelled at the last entry time
// (12/24 short_bias CRML: a 09:35 short filled at 12:49, 19 minutes after its 12:30 cutoff). The day before it, an
// AI core and a fill made before the cutoff are untouched.
static CoreConfig cutoff_cfg(const char *since) {
  CoreConfig c = base();
  c.trade.entry_end = 12 * 60 + 30;
  c.trade.flatten_at = 15 * 60 + 55;
  c.trade.entry_ttl_min = 0;
  c.trade.entry_ttl_hard_min = 0;
  c.trade.cancel_entries_at_cutoff_since = since;
  return c;
}
TEST(entry_cutoff_cancels_a_working_entry) {
  Rig r(cutoff_cfg("2026-12-11 04:00"));   // scen::day() is 12/11
  CHECK(r.offer(10, 9, 12).status == Offer::Placed);
  StrategyContext c29(r.s, r.book, scen::at(12, 29));
  r.ex.on_clock(c29);
  CHECK(r.ex.working("A"));
  StrategyContext c30(r.s, r.book, scen::at(12, 30));
  r.ex.on_clock(c30);
  CHECK(!r.ex.working("A"));
  CHECK_EQ(r.orders().size(), size_t(0));
  Rig before(cutoff_cfg("2026-12-12 04:00"));   // the day before its time: as it ran, the entry keeps working
  CHECK(before.offer(10, 9, 12).status == Offer::Placed);
  StrategyContext b30(before.s, before.book, scen::at(12, 30));
  before.ex.on_clock(b30);
  CHECK(before.ex.working("A"));
  Rig off(cutoff_cfg(""));   // "" never
  CHECK(off.offer(10, 9, 12).status == Offer::Placed);
  StrategyContext o30(off.s, off.book, scen::at(15, 0));
  off.ex.on_clock(o30);
  CHECK(off.ex.working("A"));
  CHECK_EQ(TradeSettings().cancel_entries_at_cutoff_since, std::string("2026-12-28 04:00"));   // 12/24 replays as it ran
  CHECK(et_stamp("2026-12-24 19:59") < et_stamp(TradeSettings().cancel_entries_at_cutoff_since));
}

TEST(entry_cutoff_keeps_an_ai_core_and_an_orphan_goes) {
  CoreConfig a = cutoff_cfg("2026-12-11 04:00");
  a.model = ModelType::AiTrader;
  a.run_mode = RunMode::Paper;   // not virtual-free: only the AI exemption keeps it
  CHECK(gate_mode(a) != GateMode::AiVirtualFree);
  Rig r(a);
  StrategyContext c0(r.s, r.book, scen::at(10, 0));
  EntryPlan p;
  p.symbol = "AI";
  p.buy = px(10);
  p.stop = px(9);
  p.t1 = px(12);
  p.shares = 10;
  p.own_risk = true;
  CHECK(r.ex.offer(c0, p).status == Offer::Placed);
  StrategyContext c31(r.s, r.book, scen::at(12, 31));
  r.ex.on_clock(c31);
  CHECK(r.ex.working("AI"));
  Rig o(cutoff_cfg("2026-12-11 04:00"));   // a rules core's entry with no track, and a manual buy
  OrderIntent oi;
  oi.symbol = "ORPH";
  oi.side = Side::Buy;
  oi.type = OrderType::Limit;
  oi.limit = px(10);
  oi.qty = 10;
  oi.purpose = Purpose::Entry;
  oi.tag = "b1";
  oi.risk_stop = px(9);
  StrategyContext s0(o.s, o.book, scen::at(10, 0));
  CHECK(s0.submit(oi).ok);
  OrderIntent man = oi;
  man.symbol = "MAN";
  man.tag = "manual";
  CHECK(s0.submit(man).ok);
  StrategyContext s30(o.s, o.book, scen::at(12, 30));
  o.ex.on_clock(s30);
  CHECK_EQ(o.orders().size(), size_t(1));
  CHECK_EQ(o.orders()[0]->in.symbol, std::string("MAN"));
}

// A live (PROD) rules core is untouched unless cancel_entries_at_cutoff_live (the owner's call, off by default)
TEST(entry_cutoff_leaves_a_live_core_by_default) {
  CoreConfig l = cutoff_cfg("2026-12-11 04:00");
  l.run_mode = RunMode::Live;
  CHECK(!l.trade.cancel_entries_at_cutoff_live);
  Rig r(l);
  CHECK(r.offer(10, 9, 12).status == Offer::Placed);
  StrategyContext c30(r.s, r.book, scen::at(12, 30));
  r.ex.on_clock(c30);
  CHECK(r.ex.working("A"));
  l.trade.cancel_entries_at_cutoff_live = true;
  Rig on(l);
  CHECK(on.offer(10, 9, 12).status == Offer::Placed);
  StrategyContext o30(on.s, on.book, scen::at(12, 30));
  on.ex.on_clock(o30);
  CHECK(!on.ex.working("A"));
  CoreConfig x;
  std::vector<std::string> e;
  CHECK(load_core_config(J{{"name", "t"}, {"model", "sip_rules"}, {"settings", {{"cancel_entries_at_cutoff_live", true}}}}, x, e));
  CHECK(x.trade.cancel_entries_at_cutoff_live);
}

TEST(entry_cutoff_keeps_a_fill_made_before_it) {
  scen::Source src;
  src.row(10, 0, 0, "FIL", 10.00, 9.00, 13.00, 13.00);
  src.bar("FIL", 10, 1, 10.00, 10.00, 9.95, 10.00);   // bought before the cutoff
  src.flat("FIL", 10 * 60 + 2, 15 * 60 + 59, 10.20);
  std::string out = osa_test::scratch("ex_cutoff_fill");
  DaySummary d = run_day(cutoff_cfg("2026-12-11 04:00"), src, scen::day(), out);
  CHECK(d.fills >= 1);
  bool bought = false, cut = false;
  for(const J &j : read_jsonl(out + "/journal.jsonl")) {
    if(j.value("type", "") == "fill" && j.value("side", "") == "BUY") bought = true;
    if(j.value("type", "") == "cancel" && j.value("why", "").find("last entry time") != std::string::npos) cut = true;
  }
  CHECK(bought);
  CHECK(!cut);   // the position's stop and target are exits: never cancelled by the cutoff
  CoreConfig x;
  std::vector<std::string> e;
  CHECK(load_core_config(J{{"name", "t"}, {"model", "sip_rules"}, {"settings", {{"cancel_entries_at_cutoff_since", ""}}}}, x, e));
  CHECK(x.trade.cancel_entries_at_cutoff_since.empty());
  CHECK(!load_core_config(J{{"name", "t"}, {"model", "sip_rules"}, {"settings", {{"cancel_entries_at_cutoff_since", "12/28"}}}}, x, e));
}

TEST(breakeven_moves_the_stop_up) {
  scen::Source src;
  src.row(10, 0, 0, "BE", 10.00, 9.00, 13.00, 13.00);
  src.bar("BE", 10, 1, 10.00, 10.00, 9.95, 10.00);   // bought 100 (100 / 1.00)
  src.bar("BE", 10, 2, 10.50, 11.00, 10.50, 10.90);  // high 11.00 = 1R: the stop to 10.00
  src.bar("BE", 10, 3, 10.20, 10.20, 9.80, 9.90);    // sold at 10.00, not 9.00
  src.flat("BE", 10 * 60 + 4, 15 * 60 + 59, 9.90);
  CoreConfig c = base();
  c.trade.breakeven_at_r = 1;
  std::string out = osa_test::scratch("ex_be");
  DaySummary s = run_day(c, src, scen::day(), out);
  CHECK_EQ(s.realized, Money(0));
  CHECK_EQ(s.round_trips, 1);
}

// A266: the bar the entry filled in may have made its high before the fill (MOBX was sold a minute after the buy: the
// trail began from that high, over the market). The fill's bar gives only its close; the next bars their highs.
TEST(a266_the_fill_bar_high_before_the_fill_does_not_start_the_trail) {
  auto day = [](bool later_high) {
    scen::Source src;
    src.row(10, 0, 0, "TR", 10.00, 9.00, 13.00, 13.00);
    src.bar("TR", 10, 1, 10.80, 11.60, 9.95, 10.20);   // high 11.60 (1.6R) first, then down to the 10.00 buy
    if(later_high) {
      src.bar("TR", 10, 2, 10.30, 11.50, 10.30, 11.40);   // after the fill: 1.5R turns the trail on, stop 11.00
      src.bar("TR", 10, 3, 11.00, 11.00, 10.80, 10.90);   // sold at 11.00
      src.flat("TR", 10 * 60 + 4, 15 * 60 + 59, 10.90);
    } else {
      src.flat("TR", 10 * 60 + 2, 15 * 60 + 59, 10.20);
    }
    CoreConfig c = base();
    c.trade.exit_trail = true;
    c.trade.trail_activate_r = 1;
    c.trade.trail_stop_r = 0.5;
    std::string out = osa_test::scratch(later_high ? "ex_a266b" : "ex_a266a");
    DaySummary s = run_day(c, src, scen::day(), out);
    int trail_on = 0;
    for(const J &r : read_jsonl(out + "/decisions.jsonl"))
      if(r.value("action", "") == "trail_on") trail_on++;
    return std::make_pair(s, trail_on);
  };
  auto a = day(false);
  CHECK_EQ(a.second, 0);                 // before: trail on at 11.60, stop 11.10 over the 10.20 market, sold at once
  CHECK_EQ(a.first.realized, px(20.0));  // held to the flatten at 10.20
  auto b = day(true);
  CHECK_EQ(b.second, 1);
  CHECK_EQ(b.first.realized, px(100.0));
}

// A268: a DayRunner with its entries held (a core whose day threw): the plan rows go by and no entry is placed, while
// the position it holds keeps its stop (sold at 9.00)
TEST(a268_held_entries_keep_the_exits) {
  scen::Source src;
  src.row(10, 0, 0, "HX", 10.00, 9.00, 13.00, 13.00);
  src.bar("HX", 10, 1, 10.00, 10.00, 9.95, 10.00);    // bought
  src.row(10, 2, 0, "HY", 20.00, 19.00, 23.00, 23.00);
  src.bar("HY", 10, 3, 20.00, 20.00, 19.95, 20.00);   // would buy: held
  src.bar("HX", 10, 4, 9.50, 9.50, 8.90, 8.95);       // the stop
  src.flat("HY", 10 * 60 + 5, 15 * 60 + 59, 20.00);
  CoreConfig c = base();
  std::string out = osa_test::scratch("ex_a268");
  cal::Date day = scen::day();
  std::unique_ptr<Strategy> st = make_strategy(c, src, day, out, "");
  DayRunner run(c, day, out, st.get(), nullptr, true);
  std::map<Ts, std::vector<std::pair<std::string, Bar>>> by_min;
  for(const std::string &s : src.symbols(day))
    for(const Bar &b : src.bars(s, day)) by_min[b.t].push_back({s, b});
  std::vector<PlanRow> plan = src.plan(day);
  size_t next = 0;
  static const std::vector<std::pair<std::string, Bar>> none;
  for(int m = 240; m < 1200; m++) {
    if(m == 10 * 60 + 2) run.hold_entries(true, m, "trading failed: test");
    Ts start = cal::from_et(day, m);
    auto it = by_min.find(start);
    std::vector<PlanRow> rows;
    while(next < plan.size() && plan[next].time <= start + 60) rows.push_back(plan[next++]);
    run.minute(m, it != by_min.end() ? it->second : none, rows);
  }
  run.finish();
  CHECK(run.entries_held());
  std::vector<std::string> f = scen::fills(out);
  CHECK_EQ(f.size(), size_t(2));
  if(f.size() == 2) {
    CHECK(f[0].rfind("BUY 100@10.0", 0) == 0);
    CHECK(f[1].rfind("SELL 100@9.0", 0) == 0);
  }
}

// ---------------- the protective stop is never lost (outside review 2026-12-15, finding 2) ----------------
namespace {
// A PROD venue for the executor's stop: the broker refuses every stop order (a tick rule, a margin check ...) when
// reject_stops; a cancel is answered "pending" (still working at the broker) when pending_cancel; the rest is taken
struct StopVenue : OrderVenue {
  bool reject_stops = false, pending_cancel = false, reject_targets = false;
  int reject_sales = 0;   // the next N market sales are refused (the shares still held for the stop)
  std::string pre_submit(const OrderIntent &, const Session &, Ts) override { return ""; }
  std::string send(const Order &o, Session &, Ts) override {
    if(o.in.type == OrderType::Market && o.in.side == Side::Sell && reject_sales > 0) {
      reject_sales--;
      return "broker reject: insufficient quantity available (test)";
    }
    if(reject_targets && o.in.purpose == Purpose::Target) return "broker reject: the shares are held for the stop (test)";
    return reject_stops && o.in.type == OrderType::Stop ? "broker reject: the stop was refused (test)" : "";
  }
  bool cancel(const Order &, Session &, Ts) override { return !pending_cancel; }
  std::vector<Fill> poll(Session &, Ts, const std::map<std::string, Px> &) override { return {}; }
  std::string describe() const override { return "stop test"; }
};
Qty stop_qty(Session &s, const std::string &sym) {
  Qty q = 0;
  for(const Order *o : s.open_orders(sym))
    if(o->in.side == Side::Sell && o->in.type == OrderType::Stop) q += o->in.qty;
  return q;
}
bool market_exit(Session &s, const std::string &sym) {
  for(const Order *o : s.open_orders(sym))
    if(o->in.side == Side::Sell && o->in.type == OrderType::Market && o->in.purpose == Purpose::Exit) return true;
  return false;
}
}  // namespace

// The broker refuses the new stop and no other stop works for the shares: the position is closed at the market (it
// is never left held without a stop), and the refusal is an audit event
TEST(a_refused_stop_closes_the_position) {
  Rig r(base());
  StopVenue v;
  v.reject_stops = true;
  r.s.set_venue(&v);
  CHECK(r.offer(10, 9, 11).status == Offer::Placed);
  std::uint64_t id = r.orders()[0]->id;
  Ts t = scen::at(10, 1);
  bool ok = false;
  Fill f = r.s.external_fill(id, 100, px(10), t, true, &ok);
  CHECK(ok);
  StrategyContext ctx(r.s, r.book, t);
  r.ex.on_fill(ctx, f);
  CHECK_EQ(r.s.held("A"), Qty(100));
  CHECK_EQ(stop_qty(r.s, "A"), Qty(0));
  CHECK(market_exit(r.s, "A"));
}

// A resize after a second partial fill while the old stop's cancel is still pending at the broker: the old stop still
// protects its shares, so nothing is sold; the full stop is placed again on the next bar once the old one is gone
TEST(a_resize_waiting_on_a_pending_cancel_places_the_stop_again) {
  Rig r(base());
  StopVenue v;
  r.s.set_venue(&v);
  CHECK(r.offer(10, 9, 11).status == Offer::Placed);
  std::uint64_t id = r.orders()[0]->id;
  Ts t = scen::at(10, 1);
  bool ok = false;
  Fill f1 = r.s.external_fill(id, 50, px(10), t, false, &ok);
  {
    StrategyContext ctx(r.s, r.book, t);
    r.ex.on_fill(ctx, f1);
  }
  CHECK_EQ(stop_qty(r.s, "A"), Qty(50));
  std::uint64_t old_stop = 0;
  for(const Order *o : r.s.open_orders("A"))
    if(o->in.type == OrderType::Stop) old_stop = o->id;
  v.pending_cancel = true;
  Fill f2 = r.s.external_fill(id, 50, px(10), t + 30, true, &ok);
  {
    StrategyContext ctx(r.s, r.book, t + 30);
    r.ex.on_fill(ctx, f2);
  }
  CHECK_EQ(r.s.held("A"), Qty(100));
  CHECK(!market_exit(r.s, "A"));             // the old stop still works: no sale
  CHECK_EQ(stop_qty(r.s, "A"), Qty(50));
  v.pending_cancel = false;
  r.s.external_end(old_stop, "broker canceled", t + 60);   // the cancel went through at the broker
  {
    Ts tb = scen::at(10, 2);
    StrategyContext ctx(r.s, r.book, tb);
    r.ex.on_bar(ctx, "A", Bar{tb, px(10), px(10), px(10), px(10), 100});
  }
  CHECK_EQ(stop_qty(r.s, "A"), Qty(100));   // every share under a stop again
  CHECK(!market_exit(r.s, "A"));
}

namespace {
// 100 A bought at 10.00, stop 9.00, target 11.00
void hold_a(Rig &r, StopVenue &v, Qty first = 100, bool final = true) {
  r.s.set_venue(&v);
  CHECK(r.offer(10, 9, 11).status == Offer::Placed);
  Ts t = scen::at(10, 1);
  bool ok = false;
  Fill f = r.s.external_fill(r.orders()[0]->id, first, px(10), t, final, &ok);
  CHECK(ok);
  StrategyContext ctx(r.s, r.book, t);
  r.ex.on_fill(ctx, f);
}
Bar flat_bar(int minute, double p) { return Bar{scen::at(10, minute), px(p), px(p), px(p), px(p), 100}; }
}  // namespace

// A458 (L1): the sale is refused while the stop's cancel is pending: tried again every cycle until it is taken
TEST(a458_a_refused_closing_sale_is_tried_again) {
  Rig r(base());
  StopVenue v;
  hold_a(r, v);
  v.reject_sales = 2;
  {
    StrategyContext ctx(r.s, r.book, scen::at(10, 2));
    CHECK(r.ex.exit_position(ctx, "A", "test"));
  }
  CHECK(!market_exit(r.s, "A"));
  r.s.cycle(scen::at(10, 3), {});
  CHECK(!market_exit(r.s, "A"));   // refused a second time
  r.s.cycle(scen::at(10, 4), {});
  CHECK(market_exit(r.s, "A"));
  size_t n = r.s.open_orders("A").size();
  r.s.cycle(scen::at(10, 5), {});
  CHECK_EQ(r.s.open_orders("A").size(), n);   // one sale, not one a minute
  // the broker ends the sale with the shares still held: sold again
  std::uint64_t id = r.s.open_orders("A")[0]->id;
  r.s.external_end(id, "broker rejected", scen::at(10, 6));
  r.s.cycle(scen::at(10, 7), {});
  CHECK(market_exit(r.s, "A"));
}

// A459 (L3): the rest of an entry filled in part expires like any entry, and the part held keeps its stop
TEST(a459_the_rest_of_a_part_fill_expires) {
  CoreConfig c = base();
  c.trade.entry_ttl_min = 15;
  Rig r(c);
  StopVenue v;
  hold_a(r, v, 40, false);
  auto entries = [&] {
    int n = 0;
    for(const Order *o : r.s.open_orders("A")) n += o->in.purpose == Purpose::Entry;
    return n;
  };
  CHECK_EQ(entries(), 1);
  {
    StrategyContext ctx(r.s, r.book, scen::at(10, 10));
    r.ex.on_clock(ctx);
  }
  CHECK_EQ(entries(), 1);
  {
    StrategyContext ctx(r.s, r.book, scen::at(10, 16));
    r.ex.on_clock(ctx);
  }
  CHECK_EQ(entries(), 0);
  CHECK_EQ(stop_qty(r.s, "A"), Qty(40));
}

// A460 (L4, L10): the broker takes the stop and refuses the target: a bar at the target sells at the market
TEST(a460_a_refused_target_is_watched_here) {
  Rig r(base());
  StopVenue v;
  v.reject_targets = true;
  hold_a(r, v);
  CHECK_EQ(stop_qty(r.s, "A"), Qty(100));
  {
    StrategyContext ctx(r.s, r.book, scen::at(10, 2));
    r.ex.on_bar(ctx, "A", flat_bar(2, 10.90));
  }
  CHECK(!market_exit(r.s, "A"));
  {
    StrategyContext ctx(r.s, r.book, scen::at(10, 3));
    r.ex.on_bar(ctx, "A", flat_bar(3, 11.05));
  }
  CHECK(market_exit(r.s, "A"));
  CHECK_EQ(stop_qty(r.s, "A"), Qty(0));
}

// ---------------- the manual switches (docs/manual_switches.md): off by default, rules cores only ----------------
namespace {
EntryPlan entry(const std::string &sym, double buy, double stop, double t1, const std::string &source, Dir side = Dir::Long) {
  EntryPlan p;
  p.symbol = sym;
  p.side = side;
  p.buy = px(buy);
  p.stop = px(stop);
  p.t1 = px(t1);
  p.t2 = px(t1);
  p.source = source;
  return p;
}
OfferResult offer_at_ten(Rig &r, const EntryPlan &p) {
  StrategyContext ctx(r.s, r.book, scen::at(10, 0));
  return r.ex.offer(ctx, p);
}
// an AI Trader in paper: its plans go through the rules path (not the virtual own-risk one), so only the AI exemption
// keeps a switch off it
CoreConfig ai_paper() {
  CoreConfig c = base();
  c.model = ModelType::AiTrader;
  c.run_mode = RunMode::Paper;
  return c;
}
CoreConfig shorts(CoreConfig c) {
  c.trade.allow_short = true;
  return c;
}
Px target_limit(Session &s, const std::string &sym) {
  for(const Order *o : s.open_orders(sym))
    if(o->in.purpose == Purpose::Target) return o->in.limit;
  return 0;
}
bool cover_exit(Session &s, const std::string &sym) {
  for(const Order *o : s.open_orders(sym))
    if(o->in.side == Side::Cover && o->in.type == OrderType::Market && o->in.purpose == Purpose::Exit) return true;
  return false;
}
// the entry of `p` filled in full at its price at 10:01 (a PROD venue: the stop and the targets only rest)
void fill_entry(Rig &r, const std::string &sym, Px price) {
  std::uint64_t id = 0;
  Qty q = 0;
  for(const Order *o : r.s.open_orders(sym))
    if(o->in.purpose == Purpose::Entry) id = o->id, q = o->in.qty;
  CHECK(id != 0);
  bool ok = false;
  Fill f = r.s.external_fill(id, q, price, scen::at(10, 1), true, &ok);
  CHECK(ok);
  StrategyContext ctx(r.s, r.book, scen::at(10, 1));
  r.ex.on_fill(ctx, f);
}
}  // namespace

// entry_types_off: off (the default), every entry rule is placed; on, an entry from a named rule is refused before
// anything is touched, the other rules' entries are placed, and an AI core's entry is never refused for it
TEST(entry_types_off_refuses_the_named_entry_rule) {
  CHECK(TradeSettings().entry_types_off.empty());
  Rig off(base());
  CHECK(offer_at_ten(off, entry("A", 10, 9, 11, "sip_plan")).status == Offer::Placed);
  CoreConfig c = base();
  c.trade.entry_types_off = {"sip_plan"};
  Rig on(c);
  OfferResult r = offer_at_ten(on, entry("A", 10, 9, 11, "sip_plan"));
  CHECK(r.status == Offer::Refused);
  CHECK_EQ(r.reason, std::string("entry type sip_plan off (entry_types_off)"));
  CHECK(on.orders().empty());
  CHECK(offer_at_ten(on, entry("B", 10, 9, 11, "confirm_break")).status == Offer::Placed);   // another rule
  CoreConfig sc = shorts(base());
  sc.trade.entry_types_off = {"sip_short_plan"};
  Rig sh(sc);
  CHECK_EQ(offer_at_ten(sh, entry("S", 10, 11, 9, "sip_short_plan", Dir::Short)).reason,
           std::string("entry type sip_short_plan off (entry_types_off)"));
  CHECK(offer_at_ten(sh, entry("T", 10, 11, 9, "short_trap", Dir::Short)).status == Offer::Placed);
  CoreConfig ai = ai_paper();
  ai.trade.entry_types_off = {"sip_plan"};
  Rig a(ai);
  CHECK(offer_at_ten(a, entry("A", 10, 9, 11, "sip_plan")).status == Offer::Placed);   // AI cores: never
}

// max_target_r 2: buy 10.00, stop 9.00 (1 R), target 15.00 (5 R): target 1 pulled in to 12.00 (2 R), and the target
// order rests there once bought. A target already inside 2 R is kept; a short is mirrored (sale 10.00, stop 11.00,
// cover 5.00 -> 8.00); off, or an AI core: the plan's own target
TEST(max_target_r_pulls_the_targets_in) {
  CHECK_EQ(TradeSettings().max_target_r, 0.0);
  {
    Rig r(base());
    StopVenue v;
    r.s.set_venue(&v);
    CHECK_EQ(offer_at_ten(r, entry("A", 10, 9, 15, "sip_plan")).reason, std::string("placed"));
    fill_entry(r, "A", px(10));
    CHECK_EQ(target_limit(r.s, "A"), px(15));
  }
  CoreConfig c = base();
  c.trade.max_target_r = 2;
  {
    Rig r(c);
    StopVenue v;
    r.s.set_venue(&v);
    CHECK_EQ(offer_at_ten(r, entry("A", 10, 9, 15, "sip_plan")).reason, std::string("placed; max_target_r: target 1 15 -> 12 (2 R)"));
    fill_entry(r, "A", px(10));
    CHECK_EQ(target_limit(r.s, "A"), px(12));
    CHECK_EQ(offer_at_ten(r, entry("B", 10, 9, 11.5, "sip_plan")).reason, std::string("placed"));   // 1.5 R: kept
  }
  {
    Rig r(shorts(c));
    CHECK_EQ(offer_at_ten(r, entry("S", 10, 11, 5, "sip_short_plan", Dir::Short)).reason,
             std::string("placed; max_target_r: target 1 5 -> 8 (2 R)"));
  }
  CoreConfig ai = ai_paper();
  ai.trade.max_target_r = 2;
  Rig a(ai);
  CHECK_EQ(offer_at_ten(a, entry("A", 10, 9, 15, "ai")).reason, std::string("placed"));
}

// max_loss_r 1: 100 A bought at 10.00, stop 9.00 (1 R). The stop rests at the broker and does not fill (gapped
// through, or not working outside the session): a bar closing at 9.05 (0.95 R) keeps the position; one closing at
// 8.90 (1.1 R) closes it at the market (its stop cancelled). Off, an AI core and a manual order: never; a short is
// mirrored (a close of 11.10 over a 10.00 sale with its stop at 11.00)
TEST(max_loss_r_closes_the_position_at_n_r) {
  CHECK_EQ(TradeSettings().max_loss_r, 0.0);
  {
    Rig r(base());
    StopVenue v;
    hold_a(r, v);
    StrategyContext ctx(r.s, r.book, scen::at(10, 2));
    r.ex.on_bar(ctx, "A", flat_bar(2, 8.90));
    CHECK(!market_exit(r.s, "A"));   // off: the stop's own business
    CHECK_EQ(stop_qty(r.s, "A"), Qty(100));
  }
  CoreConfig c = base();
  c.trade.max_loss_r = 1;
  {
    Rig r(c);
    StopVenue v;
    hold_a(r, v);
    {
      StrategyContext ctx(r.s, r.book, scen::at(10, 2));
      r.ex.on_bar(ctx, "A", flat_bar(2, 9.05));
    }
    CHECK(!market_exit(r.s, "A"));
    {
      StrategyContext ctx(r.s, r.book, scen::at(10, 3));
      r.ex.on_bar(ctx, "A", flat_bar(3, 8.90));
    }
    CHECK(market_exit(r.s, "A"));
    CHECK_EQ(stop_qty(r.s, "A"), Qty(0));
  }
  {
    CoreConfig ai = ai_paper();
    ai.trade.max_loss_r = 1;
    Rig r(ai);
    StopVenue v;
    hold_a(r, v);
    StrategyContext ctx(r.s, r.book, scen::at(10, 2));
    r.ex.on_bar(ctx, "A", flat_bar(2, 8.90));
    CHECK(!market_exit(r.s, "A"));   // AI cores: never
  }
  {
    Rig r(c);
    StopVenue v;
    r.s.set_venue(&v);
    EntryPlan m = entry("M", 10, 9, 11, "manual");
    m.shares = 100;
    StrategyContext c0(r.s, r.book, scen::at(10, 0));
    CHECK_EQ(r.ex.manual_entry(c0, m).status, std::string("placed"));
    fill_entry(r, "M", px(10));
    StrategyContext ctx(r.s, r.book, scen::at(10, 2));
    r.ex.on_bar(ctx, "M", Bar{scen::at(10, 2), px(8.90), px(8.90), px(8.90), px(8.90), 100});
    CHECK(!market_exit(r.s, "M"));   // the owner's manual order: never
  }
  {
    Rig r(shorts(c));
    StopVenue v;
    r.s.set_venue(&v);
    CHECK(offer_at_ten(r, entry("S", 10, 11, 9, "sip_short_plan", Dir::Short)).status == Offer::Placed);
    fill_entry(r, "S", px(10));
    CHECK_EQ(r.s.held_short("S"), Qty(100));
    {
      StrategyContext ctx(r.s, r.book, scen::at(10, 2));
      r.ex.on_bar(ctx, "S", Bar{scen::at(10, 2), px(10.95), px(10.95), px(10.95), px(10.95), 100});
    }
    CHECK(!cover_exit(r.s, "S"));
    {
      StrategyContext ctx(r.s, r.book, scen::at(10, 3));
      r.ex.on_bar(ctx, "S", Bar{scen::at(10, 3), px(11.10), px(11.10), px(11.10), px(11.10), 100});
    }
    CHECK(cover_exit(r.s, "S"));
  }
}

TEST_MAIN()
