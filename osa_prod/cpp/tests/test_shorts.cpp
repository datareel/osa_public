// SPDX-License-Identifier: GPL-3.0-or-later
// Short selling: the virtual broker's short fills, the session's short book and cash, the risk gate's short rules,
// the executor's mirrored short plan, the short list reader and the short_bias core (cores/short_bias/core.json).
// Every number in the golden days is worked out by hand in the comments.
#include <filesystem>
#include <set>

#include "scenario.h"
#include "short_rules.h"
#include "test_main.h"

using namespace osa;

// ---------------- the broker ----------------

static OrderIntent intent(const std::string &s, Side side, OrderType t, Qty q, double limit, double stop, Purpose p) {
  OrderIntent o;
  o.symbol = s;
  o.side = side;
  o.type = t;
  o.qty = q;
  o.limit = px(limit);
  o.stop = px(stop);
  o.purpose = p;
  return o;
}

// a short sale limit fills as a sell limit (high >= limit, at max(open, limit)); a cover stop as a buy stop
// (high >= stop, at max(open, stop): a gap over the stop fills at the open); a cover limit as a buy limit
TEST(broker_short_fill_rules) {
  VirtualBroker b;
  Ts t0 = scen::at(10, 0);
  b.submit(intent("A", Side::Short, OrderType::Limit, 100, 10.00, 0, Purpose::Entry), t0);
  std::vector<Fill> f = b.on_bar("A", Bar{t0, px(9.90), px(9.99), px(9.80), px(9.95), 1000});
  CHECK(f.empty());
  f = b.on_bar("A", Bar{t0 + 60, px(10.20), px(10.30), px(10.10), px(10.20), 1000});
  CHECK_EQ(f.size(), size_t(1));
  CHECK(f[0].side == Side::Short);
  CHECK_EQ(f[0].price, px(10.20));   // opened over the limit: the open
  b.submit(intent("A", Side::Cover, OrderType::Stop, 100, 0, 10.50, Purpose::Stop), t0 + 120);
  f = b.on_bar("A", Bar{t0 + 120, px(10.70), px(10.80), px(10.60), px(10.75), 1000});
  CHECK_EQ(f.size(), size_t(1));
  CHECK_EQ(f[0].price, px(10.70));   // a gap over the stop: the open
  b.submit(intent("B", Side::Cover, OrderType::Limit, 50, 9.00, 0, Purpose::Target), t0);
  f = b.on_bar("B", Bar{t0, px(9.20), px(9.30), px(8.90), px(9.00), 1000});
  CHECK_EQ(f.size(), size_t(1));
  CHECK_EQ(f[0].price, px(9.00));
}

// in one bar touching both, the cover stop fills before the cover target (the careful assumption, as the long side)
TEST(broker_cover_stop_before_cover_target) {
  VirtualBroker b;
  Ts t0 = scen::at(10, 0);
  std::uint64_t tg = b.submit(intent("A", Side::Cover, OrderType::Limit, 100, 9.00, 0, Purpose::Target), t0);
  std::uint64_t sl = b.submit(intent("A", Side::Cover, OrderType::Stop, 100, 0, 10.50, Purpose::Stop), t0);
  std::vector<Fill> f = b.on_bar("A", Bar{t0, px(10.00), px(10.60), px(8.90), px(9.50), 1000});
  CHECK_EQ(f.size(), size_t(2));
  CHECK_EQ(f[0].order_id, sl);
  CHECK_EQ(f[1].order_id, tg);
}

// ---------------- the session: the short book and the cash ----------------

static CoreConfig short_cfg() {
  CoreConfig c;
  c.name = "t";
  c.trade.allow_short = true;
  c.trade.max_position_dollars = 10000;
  c.trade.max_risk_per_trade = 500;
  c.trade.max_total_exposure = 25000;
  c.trade.max_open_positions = 2;
  c.trade.short_max_positions = 2;
  c.trade.split_min_reward_risk = 99;
  return c;
}

// the old OSA's virtual account arithmetic, margin 150%: SHORT 100 @ 10.00 holds 1,500 (the 1,000 proceeds + 500 from
// the cash): cash 25,000 - 500 = 24,500. COVER 100 @ 9.00 gives back the 1,500 held less the 900 it pays: 24,500 +
// 600 = 25,100 = 25,000 + (10.00 - 9.00) x 100. realized +100, one winning round trip on the short side.
TEST(session_short_cash_and_pnl) {
  Session s(short_cfg(), "", scen::day());
  Ts t0 = scen::at(10, 0);
  OrderIntent o = intent("A", Side::Short, OrderType::Limit, 100, 10.00, 0, Purpose::Entry);
  o.risk_stop = px(10.50);
  CHECK(s.submit(o, t0).ok);
  s.on_bar("A", Bar{t0, px(10.00), px(10.00), px(10.00), px(10.00), 1000});
  CHECK_EQ(s.held_short("A"), Qty(100));
  CHECK_EQ(s.held("A"), Qty(0));
  CHECK_EQ(s.day_state().cash, px(24500));
  CHECK_EQ(s.day_state().entries, 1);
  // a cover for more than is short, and a sale of shares not held, are refused
  CHECK(!s.submit(intent("A", Side::Cover, OrderType::Limit, 101, 9.00, 0, Purpose::Target), t0 + 60).ok);
  CHECK(!s.submit(intent("A", Side::Sell, OrderType::Limit, 100, 9.00, 0, Purpose::Target), t0 + 60).ok);
  CHECK(s.submit(intent("A", Side::Cover, OrderType::Limit, 100, 9.00, 0, Purpose::Target), t0 + 60).ok);
  s.on_bar("A", Bar{t0 + 60, px(9.10), px(9.10), px(8.90), px(9.00), 1000});
  CHECK_EQ(s.held_short("A"), Qty(0));
  CHECK_EQ(s.day_state().cash, px(25100));
  CHECK_EQ(s.day_state().realized, px(100));
  CHECK_EQ(s.day_state().closed.size(), size_t(1));
  CHECK(s.day_state().closed[0].side == Dir::Short);
  CHECK_EQ(s.day_state().losses, 0);
}

// a restart rebuilds the short book and the cash from the journal (SHORT / COVER records)
TEST(session_short_recovery) {
  std::string dir = osa_test::scratch("sh_recover");
  Ts t0 = scen::at(10, 0);
  {
    Session s(short_cfg(), dir, scen::day());
    OrderIntent o = intent("A", Side::Short, OrderType::Limit, 200, 10.00, 0, Purpose::Entry);
    o.risk_stop = px(10.50);
    CHECK(s.submit(o, t0).ok);
    s.on_bar("A", Bar{t0, px(10.00), px(10.10), px(9.90), px(10.00), 1000});
    CHECK(s.submit(intent("A", Side::Cover, OrderType::Stop, 200, 0, 10.50, Purpose::Stop), t0 + 60).ok);
  }
  Session r(short_cfg(), dir, scen::day());
  std::string why;
  CHECK(r.recover(&why));
  CHECK_EQ(r.held_short("A"), Qty(200));
  CHECK_EQ(r.day_state().cash, px(25000 - 1000));
  CHECK_EQ(r.open_orders("A").size(), size_t(1));
  CHECK(r.open_orders("A")[0]->in.side == Side::Cover);
}

// ---------------- the risk gate ----------------

static OrderIntent short_entry(const std::string &s, double price, Qty q, double stop) {
  OrderIntent o = intent(s, Side::Short, OrderType::Limit, q, price, 0, Purpose::Entry);
  o.risk_stop = px(stop);
  return o;
}
static OrderIntent long_entry(const std::string &s, double price, Qty q, double stop) {
  OrderIntent o = intent(s, Side::Buy, OrderType::Limit, q, price, 0, Purpose::Entry);
  o.risk_stop = px(stop);
  return o;
}
static DayState cash(double c) {
  DayState d;
  d.cash = px(c);
  return d;
}

TEST(risk_short_rules) {
  TradeSettings t = short_cfg().trade;
  Ts now = scen::at(10, 0);
  CHECK_EQ(risk_check(t, short_entry("A", 10, 400, 10.50), cash(25000), {}, now), std::string(""));
  CHECK_EQ(risk_check(t, short_entry("A", 10, 400, 10.00), cash(25000), {}, now), std::string("the stop is not over the sale"));
  CHECK_EQ(risk_check(t, short_entry("A", 10, 400, 11.50), cash(25000), {}, now), std::string("over max_risk_per_trade"));
  TradeSettings off = t;
  off.allow_short = false;
  CHECK_EQ(risk_check(off, short_entry("A", 10, 400, 10.50), cash(25000), {}, now), std::string("allow_short is off"));
  TradeSettings htb = t;
  htb.hard_to_borrow = {"A"};
  CHECK_EQ(risk_check(htb, short_entry("A", 10, 400, 10.50), cash(25000), {}, now), std::string("hard to borrow"));
  CHECK_EQ(risk_check(htb, short_entry("B", 10, 400, 10.50), cash(25000), {}, now), std::string(""));
  // never short a ticker held long, never buy one held short
  DayState d = cash(20000);
  d.positions["A"] = Position{100, px(1000), 0, 0};
  CHECK_EQ(risk_check(t, short_entry("A", 10, 100, 10.50), d, {}, now), std::string("held long: a short sale would sell those shares"));
  DayState e = cash(24500);
  e.shorts["B"] = Position{100, px(1000), 0, px(1500)};
  CHECK_EQ(risk_check(t, long_entry("B", 10, 100, 9.50), e, {}, now), std::string("held short: a buy would cover it"));
  // the window applies to shorts as to longs
  CHECK(risk_check(t, short_entry("A", 10, 400, 10.50), cash(25000), {}, scen::at(9, 31)).rfind("outside the entry window", 0) == 0);
}

// exposure counts the short side's sale value; the cash a short needs is its margin part (150%: half its value)
TEST(risk_short_cash_and_exposure) {
  TradeSettings t = short_cfg().trade;
  Ts now = scen::at(10, 0);
  // 20,000 held long (cash 5,000 left): a 6,000 short is 26,000 of exposure > 25,000
  DayState d = cash(5000);
  d.positions["L"] = Position{2000, px(20000), 0, 0};
  t.max_open_positions = 5;
  CHECK_EQ(risk_check(t, short_entry("S", 10, 600, 10.20), d, {}, now), std::string("over max_total_exposure"));
  // 5,000 of short: exposure 25,000 (at the cap), its margin 2,500 <= the 5,000 cash: it goes
  CHECK_EQ(risk_check(t, short_entry("S", 10, 500, 10.20), d, {}, now), std::string(""));
  // cash 2,000: the 2,500 margin is not there
  DayState e = cash(2000);
  e.positions["L"] = Position{1000, px(10000), 0, 0};
  CHECK_EQ(risk_check(t, short_entry("S", 10, 500, 10.20), e, {}, now), std::string("not enough cash"));
  // a working short sale holds its margin from a later buy's cash: cash 3,000, a working 5,000 short (2,500), a
  // 1,000 buy needs 3,500 > 3,000
  VirtualBroker b;
  b.submit(short_entry("S", 10, 500, 10.20), now);
  DayState f = cash(3000);
  CHECK_EQ(risk_check(t, long_entry("L", 10, 100, 9.50), f, b.open_orders(), now), std::string("not enough cash"));
  CHECK_EQ(risk_check(t, long_entry("L", 10, 50, 9.50), f, b.open_orders(), now), std::string(""));
  // the short side's own position limit (short_max_positions 2): two shorts held + one working refuse a third name
  DayState g = cash(20000);
  g.shorts["S1"] = Position{10, px(100), 0, px(150)};
  g.shorts["S2"] = Position{10, px(100), 0, px(150)};
  CHECK_EQ(risk_check(t, short_entry("S3", 10, 10, 10.50), g, {}, now), std::string("short_max_positions reached"));
}

// The old OSA bug osa_prod fixes: the old OSA refused short entries with "N positions already open or working" from the
// long side's limits. In osa_prod a core's short entry is limited by its short_max_positions, its real exposure and its
// cash only: a long book at max_open_positions does not refuse a short.
TEST(short_not_blocked_by_own_long_limits) {
  TradeSettings t = short_cfg().trade;   // max_open_positions 2
  Ts now = scen::at(10, 0);
  DayState d = cash(19000);
  d.positions["L1"] = Position{100, px(1000), 0, 0};
  d.positions["L2"] = Position{100, px(1000), 0, 0};
  VirtualBroker b;
  b.submit(long_entry("L3", 10, 100, 9.5), now - 60);   // a third long working (the long side is over its limit)
  CHECK_EQ(risk_check(t, long_entry("L4", 10, 100, 9.5), d, b.open_orders(), now), std::string("max_open_positions reached"));
  CHECK_EQ(risk_check(t, short_entry("S", 10, 500, 10.5), d, b.open_orders(), now), std::string(""));
  // the same through a session and the executor: two long positions filled, then a short plan is placed
  CoreConfig c = short_cfg();
  c.trade.max_total_exposure = 40000;   // room for the short beside two 10,000 longs
  Session s(c, "", scen::day());
  MarketBook book;
  Executor ex;
  for(const char *sym : {"L1", "L2"}) {
    StrategyContext ctx(s, book, now);
    EntryPlan p;
    p.symbol = sym;
    p.buy = px(10);
    p.stop = px(9.5);
    p.t1 = px(11);
    p.t2 = px(11);
    CHECK(ex.offer(ctx, p).status == Offer::Placed);
    std::vector<Fill> f = s.on_bar(sym, Bar{now, px(10), px(10), px(10), px(10), 1000});
    StrategyContext c2(s, book, now + 60);
    for(const Fill &x : f) ex.on_fill(c2, x);
  }
  CHECK_EQ(s.held("L1"), Qty(1000));   // 500 risk / 0.50
  CHECK_EQ(s.held("L2"), Qty(1000));
  StrategyContext ctx(s, book, now + 60);
  EntryPlan lp;
  lp.symbol = "L3";
  lp.buy = px(10);
  lp.stop = px(9.5);
  lp.t1 = px(11);
  CHECK(ex.offer(ctx, lp).status == Offer::Retry);   // the long side waits for a slot
  EntryPlan sp;
  sp.symbol = "S";
  sp.side = Dir::Short;
  sp.buy = px(10);
  sp.stop = px(10.5);
  sp.t1 = px(9);
  OfferResult r = ex.offer(ctx, sp);
  CHECK(r.status == Offer::Placed);
  CHECK_EQ(r.reason, std::string("placed"));
}

// D20 at the gate: one entry per position is enforced by Session::submit's risk check, not only by the executor.
// A second opening order on the same side (same symbol, same core) while the position is held or its entry is still
// working is refused; exits are allowed; after a flat close the gate lets a new entry through (the executor's own
// "already entered today" rule decides the re-entry, as before).
TEST(one_entry_per_position_at_submit) {
  CoreConfig c = short_cfg();
  c.trade.max_total_exposure = 40000;
  Session s(c, "", scen::day());
  Ts t0 = scen::at(10, 0);
  auto lbuy = [](double p) {
    OrderIntent o = intent("A", Side::Buy, OrderType::Limit, 100, p, 0, Purpose::Entry);
    o.risk_stop = px(p - 0.5);
    return o;
  };
  auto sshort = [](double p) {
    OrderIntent o = intent("B", Side::Short, OrderType::Limit, 100, p, 0, Purpose::Entry);
    o.risk_stop = px(p + 0.5);
    return o;
  };
  // a working entry: a second buy (an add at another price) is refused before any fill
  CHECK(s.submit(lbuy(10.00), t0).ok);
  SubmitResult r = s.submit(lbuy(9.80), t0);
  CHECK(!r.ok);
  CHECK(r.reason.rfind("one entry per position: A already has a working entry", 0) == 0);
  // held: a second buy is refused
  s.on_bar("A", Bar{t0, px(10.00), px(10.00), px(10.00), px(10.00), 1000});
  CHECK_EQ(s.held("A"), Qty(100));
  r = s.submit(lbuy(9.90), t0 + 60);
  CHECK(!r.ok);
  CHECK(r.reason.rfind("one entry per position: A is already held", 0) == 0);
  // the short side: a working short sale, then a held short, refuse a second short sale
  CHECK(s.submit(sshort(20.00), t0 + 60).ok);
  r = s.submit(sshort(20.20), t0 + 60);
  CHECK(!r.ok);
  CHECK(r.reason.rfind("one entry per position: B already has a working entry", 0) == 0);
  s.on_bar("B", Bar{t0 + 60, px(20.00), px(20.00), px(20.00), px(20.00), 1000});
  CHECK_EQ(s.held_short("B"), Qty(100));
  r = s.submit(sshort(20.10), t0 + 120);
  CHECK(!r.ok);
  CHECK(r.reason.rfind("one entry per position: B is already held", 0) == 0);
  // exits are allowed: a stop and a target on the long, a cover on the short
  CHECK(s.submit(intent("A", Side::Sell, OrderType::Stop, 100, 0, 9.50, Purpose::Stop), t0 + 120).ok);
  CHECK(s.submit(intent("A", Side::Sell, OrderType::Limit, 100, 11.00, 0, Purpose::Target), t0 + 120).ok);
  CHECK(s.submit(intent("B", Side::Cover, OrderType::Limit, 100, 19.00, 0, Purpose::Target), t0 + 120).ok);
  s.on_bar("A", Bar{t0 + 120, px(11.00), px(11.10), px(10.90), px(11.00), 1000});
  s.on_bar("B", Bar{t0 + 120, px(19.00), px(19.10), px(18.90), px(19.00), 1000});
  CHECK_EQ(s.held("A"), Qty(0));
  CHECK_EQ(s.held_short("B"), Qty(0));
  // flat again: the open stop is cancelled with the close; a new entry passes the gate on either side
  for(const Order *w : s.open_orders()) s.cancel(w->id, t0 + 180, "flat");
  CHECK(s.submit(lbuy(10.50), t0 + 180).ok);
  CHECK(s.submit(sshort(19.50), t0 + 180).ok);
}

// ---------------- the short_bias core: golden days ----------------

static std::vector<std::string> run_fills(scen::Source &src, const CoreConfig &cfg, const std::string &name, DaySummary &sum) {
  std::string out = osa_test::scratch(name);
  sum = run_day(cfg, src, scen::day(), out);
  return scen::fills(out);
}

// short_bias: sell short at 10.00, stop 10.50, target 9.00. 500 shares (250 risk / 0.50; 8,250 / 10 = 825; the
// cash 25,000 / 5.00 margin a share = 5,000). The row comes at 09:36:00; the 09:36 bar rises to 10.05: SHORT 500 @
// 10.00. The 09:38 bar falls to 8.95: the cover target buys 500 @ 9.00.  P&L = 500 x (10.00 - 9.00) = +500
TEST(golden_short_target_cover) {
  scen::Source src;
  src.flat("SHRT", 9 * 60 + 30, 9 * 60 + 35, 9.80);
  src.short_row(9, 36, 0, "SHRT", 10.00, 10.50, 9.00, 0, 60);
  src.bar("SHRT", 9, 36, 9.90, 10.05, 9.88, 10.00);
  src.bar("SHRT", 9, 37, 9.80, 9.85, 9.50, 9.60);
  src.bar("SHRT", 9, 38, 9.40, 9.40, 8.95, 9.00);
  src.flat("SHRT", 9 * 60 + 39, 15 * 60 + 59, 9.00);
  DaySummary s;
  std::vector<std::string> want = {"SHORT 500@10.0 s1", "COVER 500@9.0 t1"};
  CHECK(run_fills(src, scen::core("short_bias"), "g_sb_t1", s) == want);
  CHECK_EQ(s.realized, px(500));
  CHECK_EQ(s.round_trips, 1);
  CHECK_EQ(s.wins, 1);
  CHECK_EQ(s.trades[0].value("side", ""), std::string("short"));
}

// short_bias: sell short at 20.00, stop 21.00, target 18.00: 250 shares (250 / 1.00; 8,250 / 20 = 412). Filled on
// the 09:41 rise; the 09:43 bar trades up to 21.20: the cover stop buys 250 @ 21.00.  P&L = 250 x (20 - 21) = -250
// (a losing round trip: losses 1)
TEST(golden_short_stop_cover) {
  scen::Source src;
  src.flat("STP", 9 * 60 + 30, 9 * 60 + 40, 19.50);
  src.short_row(9, 40, 30, "STP", 20.00, 21.00, 18.00);
  src.bar("STP", 9, 41, 19.60, 20.10, 19.60, 20.05);
  src.bar("STP", 9, 42, 20.30, 20.60, 20.20, 20.50);
  src.bar("STP", 9, 43, 20.80, 21.20, 20.70, 21.10);
  src.flat("STP", 9 * 60 + 44, 15 * 60 + 59, 21.10);
  DaySummary s;
  std::vector<std::string> want = {"SHORT 250@20.0 s1", "COVER 250@21.0 sl"};
  CHECK(run_fills(src, scen::core("short_bias"), "g_sb_sl", s) == want);
  CHECK_EQ(s.realized, px(-250));
  CHECK_EQ(s.losses, 1);
}

// short_bias: sell short at 5.00, stop 5.40, target 4.00: 625 shares (250 / 0.40; 8,250 / 5 = 1,650). It drifts
// to 4.80 and never reaches the target: at flatten_at 15:55 every short is covered at the market, the 15:55 bar's
// open 4.70.  P&L = 625 x (5.00 - 4.70) = +187.50
TEST(golden_short_flatten_cover) {
  scen::Source src;
  src.flat("FLT", 9 * 60 + 30, 9 * 60 + 59, 4.90);
  src.short_row(10, 0, 0, "FLT", 5.00, 5.40, 4.00);
  src.bar("FLT", 10, 0, 4.95, 5.02, 4.95, 5.00);
  src.flat("FLT", 10 * 60 + 1, 15 * 60 + 54, 4.80);
  src.bar("FLT", 15, 55, 4.70, 4.72, 4.68, 4.70);
  src.flat("FLT", 15 * 60 + 56, 15 * 60 + 59, 4.70);
  DaySummary s;
  std::vector<std::string> want = {"SHORT 625@5.0 s1", "COVER 625@4.7 flat"};
  CHECK(run_fills(src, scen::core("short_bias"), "g_sb_flat", s) == want);
  CHECK_EQ(s.realized, px(187.50));
}

// short_bias: the same short, but its bars end at 15:50 (last close 4.90): the 15:55 market cover never fills; at
// the day's end (20:00) it is cancelled and the short is carried to the next session, covered there at its first real
// price (owner 12/25; before, a cover at the last price, 4.90, was booked at 20:00: +62.50).  P&L of this day = 0
TEST(golden_short_end_of_day_carry) {
  scen::Source src;
  src.flat("EOD", 9 * 60 + 30, 9 * 60 + 59, 4.90);
  src.short_row(10, 0, 0, "EOD", 5.00, 5.40, 4.00);
  src.bar("EOD", 10, 0, 4.95, 5.02, 4.95, 5.00);
  src.flat("EOD", 10 * 60 + 1, 15 * 60 + 50, 4.90);
  DaySummary s;
  std::vector<std::string> want = {"SHORT 625@5.0 s1"};
  CHECK(run_fills(src, scen::core("short_bias"), "g_sb_eod", s) == want);
  CHECK_EQ(s.realized, px(0));
  CHECK_EQ(s.carried.size(), size_t(1));
  CHECK(!s.carried.empty() && s.carried[0].value("side", "") == "short" && s.carried[0].value("qty", 0) == 625);
}

// the mirrored exit rules (off in short_bias, on here): split_min_reward_risk 2 with rr = (10 - 9) / 0.5 = 2 covers
// half at T1 9.00 and half at T2 8.50; breakeven_at_r 1 moves the stop to the sale price 10.00 once the low is 1R
// (0.50) under it. 500 shares: 250 @ 9.00 (+250), the bounce to 10.10 covers the other 250 at the break-even stop
// 10.00 (0).  P&L = +250
TEST(golden_short_split_and_breakeven) {
  CoreConfig c = scen::core("short_bias");
  c.trade.split_min_reward_risk = 2;
  c.trade.breakeven_at_r = 1;
  scen::Source src;
  src.flat("SPL", 9 * 60 + 30, 9 * 60 + 35, 9.80);
  src.short_row(9, 36, 0, "SPL", 10.00, 10.50, 9.00, 8.50);
  src.bar("SPL", 9, 36, 9.90, 10.05, 9.88, 10.00);
  src.bar("SPL", 9, 37, 9.60, 9.60, 9.40, 9.45);   // low 9.40 <= 10.00 - 0.50: break-even
  src.bar("SPL", 9, 38, 9.30, 9.30, 8.95, 9.00);   // T1
  src.bar("SPL", 9, 39, 9.50, 10.10, 9.50, 10.05); // back over 10.00: the stop
  src.flat("SPL", 9 * 60 + 40, 15 * 60 + 59, 10.05);
  DaySummary s;
  std::vector<std::string> want = {"SHORT 500@10.0 s1", "COVER 250@9.0 t1", "COVER 250@10.0 sl"};
  CHECK(run_fills(src, c, "g_sb_split", s) == want);
  CHECK_EQ(s.realized, px(250));
}

// ---------------- the short_bias core's ported switches ----------------

// short_min_score 40: a row with Short_Score 35 is not traded, 45 is; a row with no score known is traded (an
// unknown input is no refusal reason)
TEST(short_bias_min_score) {
  scen::Source src;
  for(const char *s : {"LOW", "HIGH", "NONE"}) src.flat(s, 9 * 60 + 30, 15 * 60 + 59, 9.80);
  src.short_row(9, 40, 0, "HIGH", 10.00, 10.50, 9.00, 0, 45);
  src.short_row(9, 40, 0, "LOW", 10.00, 10.50, 9.00, 0, 35);
  src.short_row(9, 40, 0, "NONE", 10.00, 10.50, 9.00);
  std::string out = osa_test::scratch("sb_score");
  run_day(scen::core("short_bias"), src, scen::day(), out);
  std::set<std::string> placed;
  for(const J &r : read_jsonl(out + "/journal.jsonl"))
    if(r.value("type", "") == "order" && r.value("side", "") == "SHORT") placed.insert(r.value("symbol", ""));
  CHECK(placed == (std::set<std::string>{"HIGH", "NONE"}));
}

// short_max_positions 3: four rows, three short sales work; the fourth waits for a slot and goes once one closes
TEST(short_bias_max_positions_and_retry) {
  scen::Source src;
  for(const char *s : {"A", "B", "C", "D"}) src.flat(s, 9 * 60 + 30, 9 * 60 + 39, 9.80);
  for(const char *s : {"A", "B", "C", "D"}) src.short_row(9, 40, 0, s, 10.00, 10.50, 9.00);
  src.flat("A", 9 * 60 + 40, 9 * 60 + 44, 9.80);
  src.bar("A", 9, 45, 9.90, 10.05, 9.90, 10.00);   // A sold short
  src.bar("A", 9, 46, 9.20, 9.20, 8.90, 9.00);     // A covered at its target: a slot frees
  src.flat("A", 9 * 60 + 47, 15 * 60 + 59, 9.00);
  for(const char *s : {"B", "C", "D"}) src.flat(s, 9 * 60 + 40, 15 * 60 + 59, 9.80);
  std::string out = osa_test::scratch("sb_slots");
  run_day(scen::core("short_bias"), src, scen::day(), out);
  std::vector<std::pair<std::string, std::string>> orders;   // (symbol, placed time) of the short entries
  for(const J &r : read_jsonl(out + "/journal.jsonl"))
    if(r.value("type", "") == "order" && r.value("side", "") == "SHORT") orders.push_back({r.value("symbol", ""), r.value("time", "")});
  CHECK_EQ(orders.size(), size_t(4));
  CHECK_EQ(orders[3].first, std::string("D"));
  CHECK_EQ(orders[3].second, std::string("2026-12-11T09:47:00"));   // the minute after A's cover
}

// short_size_factor 0.5: half the shares (500 -> 250); allow_short off refuses the core file (plan_side short
// needs it)
TEST(short_bias_size_factor_and_allow_short) {
  CoreConfig c = scen::core("short_bias");
  c.trade.short_size_factor = 0.5;
  scen::Source src;
  src.flat("H", 9 * 60 + 30, 9 * 60 + 35, 9.80);
  src.short_row(9, 36, 0, "H", 10.00, 10.50, 9.00);
  src.bar("H", 9, 36, 9.90, 10.05, 9.88, 10.00);
  src.flat("H", 9 * 60 + 37, 15 * 60 + 59, 9.90);
  DaySummary s;
  std::vector<std::string> f = run_fills(src, c, "sb_half", s);
  CHECK(!f.empty() && f[0] == "SHORT 250@10.0 s1");
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/short_bias/core.json", j);
  j["settings"]["allow_short"] = false;
  CoreConfig x;
  std::vector<std::string> e;
  CHECK(!load_core_config(j, x, e));
  CHECK(!e.empty() && e[0] == "settings: plan_side short needs allow_short true");
}

// the old OSA's short trader waits while the last price is at or over the stop, and its virtual broker refuses a sale
// limit more than 10% under the last price: both wait (the row is offered again each minute)
TEST(short_bias_waits_over_stop_and_price_band) {
  scen::Source src;
  src.flat("OVR", 9 * 60 + 30, 9 * 60 + 41, 10.60);   // over the 10.50 stop until 09:41
  src.flat("OVR", 9 * 60 + 42, 15 * 60 + 59, 9.90);
  src.short_row(9, 40, 0, "OVR", 10.00, 10.50, 9.00);
  src.flat("BND", 9 * 60 + 30, 9 * 60 + 44, 11.50);   // 10.00 is 13% under 11.50
  src.flat("BND", 9 * 60 + 45, 15 * 60 + 59, 10.80);  // 10.00 >= 0.9 x 10.80 = 9.72
  src.short_row(9, 40, 0, "BND", 10.00, 12.00, 9.00);
  std::string out = osa_test::scratch("sb_wait");
  CoreConfig band10 = scen::core("short_bias");
  band10.trade.short_limit_band_pct = 10;   // A285: the band as it was (default 15 now)
  run_day(band10, src, scen::day(), out);
  std::map<std::string, std::string> placed;
  for(const J &r : read_jsonl(out + "/journal.jsonl"))
    if(r.value("type", "") == "order" && r.value("side", "") == "SHORT") placed[r.value("symbol", "")] = r.value("time", "");
  CHECK_EQ(placed["OVR"], std::string("2026-12-11T09:43:00"));
  CHECK_EQ(placed["BND"], std::string("2026-12-11T09:46:00"));
  bool waited = false;
  for(const J &r : read_jsonl(out + "/decisions.jsonl"))
    if(r.value("symbol", "") == "BND" && r.value("result", "") == "waiting") waited = true;
  CHECK(waited);
  // A285: with the default 15% band, BND (13% under) does not wait for the price to come in
  std::string out15 = osa_test::scratch("sb_wait15");
  run_day(scen::core("short_bias"), src, scen::day(), out15);
  std::string bnd15;
  for(const J &r : read_jsonl(out15 + "/journal.jsonl"))
    if(r.value("type", "") == "order" && r.value("side", "") == "SHORT" && r.value("symbol", "") == "BND") bnd15 = r.value("time", "");
  CHECK(!bnd15.empty() && bnd15 < std::string("2026-12-11T09:46:00"));
}

// missed_entry full (short_bias: the old OSA's short trader has no missed entry rule): the price already at target 1
// still gets the full size; half halves it
TEST(short_bias_missed_entry_full) {
  for(int half = 0; half < 2; half++) {
    CoreConfig c = scen::core("short_bias");
    if(half) c.trade.missed_entry = MissedEntry::Half;
    scen::Source src;
    src.flat("M", 9 * 60 + 30, 9 * 60 + 39, 8.90);
    src.short_row(9, 40, 0, "M", 9.50, 10.00, 9.00);   // 500 shares by risk (0.50)
    src.flat("M", 9 * 60 + 40, 15 * 60 + 59, 8.90);
    std::string out = osa_test::scratch(half ? "sb_miss_h" : "sb_miss_f");
    run_day(c, src, scen::day(), out);
    Qty q = 0;
    for(const J &r : read_jsonl(out + "/journal.jsonl"))
      if(r.value("type", "") == "order" && r.value("side", "") == "SHORT") q = r.value("qty", Qty(0));
    CHECK_EQ(q, half ? Qty(250) : Qty(500));
  }
}

// a ticker keeps the levels its short entry was placed with (the old OSA's short trader); a long row is not traded
TEST(short_bias_keeps_first_levels) {
  scen::Source src;
  src.flat("K", 9 * 60 + 30, 15 * 60 + 59, 9.80);
  src.short_row(9, 40, 0, "K", 10.00, 10.50, 9.00);
  src.short_row(9, 50, 0, "K", 10.20, 10.80, 9.20);
  src.row(9, 50, 0, "LNG", 10.00, 9.50, 11.00, 11.00);
  std::string out = osa_test::scratch("sb_keep");
  run_day(scen::core("short_bias"), src, scen::day(), out);
  int orders = 0;
  for(const J &r : read_jsonl(out + "/journal.jsonl"))
    if(r.value("type", "") == "order") {
      orders++;
      CHECK_EQ(r.value("limit", Px(0)), px(10.00));
    }
  CHECK_EQ(orders, 1);
}

// ---------------- the short list reader ----------------

TEST(parse_short_list_csv) {
  std::string csv =
      "ST_Rank,Side,Session_Day,Session_Phase,Ticker,Company,Short_Score,Squeeze_Risk,Short_Entry,Short_Add,Stop_Cover,"
      "Average_Short,Cover_Target_1,Cover_Target_2,Cover_Target_3,Cover_Target_4,Reward_Risk,Risk_From_Average_Pct,"
      "Reference_Price,Close,Change,RVOL,ATR_Pct,ATR_14,RSI_14,Direction,Short_Warnings,Reasons\n"
      "1,short,2026-12-15,post,XPRO,Expro Ltd,62.0,Low,10.13,10.21,10.4,10.17,9.76,9.61,9.41,9.23,2.47,0.0223,9.92,9.92,"
      "-0.1221,3.7439,0.0746,0.74,23.3629,Bearish,,\"volume 3.7x average; moved -12.2%\"\n"
      "2,long,2026-12-15,post,SKIP,Other,62.0,Low,10.13,10.21,10.4,10.17,9.76,9.61,9.41,9.23,2.47,0.0223,9.92,9.92,"
      "-0.1221,3.7439,0.0746,0.74,23.3629,Bearish,,\n";
  std::vector<PlanRow> rows = parse_plan_csv(csv, 1000);
  CHECK_EQ(rows.size(), size_t(1));
  const PlanRow &r = rows[0];
  CHECK(r.side == Dir::Short);
  CHECK_EQ(r.symbol, std::string("XPRO"));
  CHECK_EQ(r.buy, px(10.13));
  CHECK_EQ(r.add, px(10.21));
  CHECK_EQ(r.stop, px(10.40));
  CHECK_EQ(r.t1, px(9.76));
  CHECK_EQ(r.t2, px(9.61));
  CHECK(r.score == 62.0);
  CHECK_EQ(r.session_day, std::string("2026-12-15"));
  CHECK_EQ(r.direction, std::string("Bearish"));
  CHECK_EQ(r.time, Ts(1000));
  // a long list row stays a long row
  std::vector<PlanRow> l = parse_plan_csv("Ticker,Buy_Start,Stop_Exit,Sell_Target_1\nAAA,10,9.5,11\n", 5);
  CHECK_EQ(l.size(), size_t(1));
  CHECK(l[0].side == Dir::Long);
  // a fixture row names its side
  CHECK(plan_row_from_json(J{{"ticker", "A"}, {"side", "short"}, {"buy", 10.0}}).side == Dir::Short);
  CHECK(plan_row_from_json(J{{"ticker", "A"}, {"buy", 10.0}}).side == Dir::Long);
}

TEST(short_plan_csv_path) {
  std::string root = osa_test::scratch("sb_paths");
  std::string rep = root + "/screeners/sip/reports";
  std::filesystem::create_directories(rep);
  CHECK_EQ(plan_csv_path(root, false), rep + "/sip_daytrade_top10.csv");
  CHECK_EQ(plan_csv_path(root, true, "regular"), rep + "/sip_daytrade_short_top10.csv");   // no session file yet
  atomic_write(rep + "/sip_daytrade_short_top10_regular.csv", "x\n");
  CHECK_EQ(plan_csv_path(root, true, "regular"), rep + "/sip_daytrade_short_top10_regular.csv");
  CHECK_EQ(plan_csv_path(root, true, "pre"), rep + "/sip_daytrade_short_top10.csv");
}

// ---------------- settings ----------------

TEST(short_settings_load) {
  CoreConfig c = scen::core("short_bias");
  CHECK_EQ(c.name, std::string("short_bias"));
  CHECK_EQ(c.osa_core, std::string("short_bias"));
  CHECK_EQ(c.trade.plan_side, std::string("short"));
  CHECK(c.trade.allow_short);
  CHECK_EQ(c.trade.short_max_positions, 3);
  CHECK(c.trade.short_min_score == 40);
  CHECK(c.trade.short_margin_pct == 150);
  CHECK(c.trade.missed_entry == MissedEntry::Full);
  J j{{"name", "x"}, {"model", "sip_rules"},
      {"settings", {{"plan_side", "sideways"}, {"short_margin_pct", 50}, {"hard_to_borrow", J::array({"abc", "XYZ"})}}}};
  std::vector<std::string> e;
  CoreConfig x;
  CHECK(!load_core_config(j, x, e));
  CHECK_EQ(e.size(), size_t(2));
  j["settings"].erase("plan_side");
  j["settings"].erase("short_margin_pct");
  CHECK(load_core_config(j, x, e));
  CHECK(x.trade.hard_to_borrow == (std::vector<std::string>{"ABC", "XYZ"}));
  CHECK(!x.trade.allow_short);   // off unless a core turns it on
  CHECK_EQ(x.trade.plan_side, std::string("long"));
  J ai{{"name", "x"}, {"model", "ai_trader"}, {"settings", {{"plan_side", "short"}, {"allow_short", true}}}};
  CHECK(!load_core_config(ai, x, e));
}

// PROD (a venue set): a short still held at the day's end is not covered by a made-up fill. The shares are still short
// at the broker, so the books keep them and the journal says so ("held_at_day_end", side short), as for a long, and
// nothing is carried out by the books. A virtual core carries the short to its next session instead (owner 12/25). (Outside review 2026-12-15, finding 4. This build sends
// no short sale to a broker, ProdVenue::pre_submit, so in PROD such a short is one from before that rule.)
namespace {
struct PassVenue : OrderVenue {
  std::string pre_submit(const OrderIntent &, const Session &, Ts) override { return ""; }
  std::string send(const Order &, Session &, Ts) override { return ""; }
  bool cancel(const Order &, Session &, Ts) override { return true; }
  std::vector<Fill> poll(Session &, Ts, const std::map<std::string, Px> &) override { return {}; }
  std::string describe() const override { return "pass"; }
};
}  // namespace

TEST(prod_day_end_keeps_a_short_without_a_made_up_cover) {
  std::string dir = osa_test::scratch("sh_prod_day_end");
  Session s(short_cfg(), dir, scen::day());
  Ts t0 = scen::at(10, 0);
  OrderIntent o = intent("A", Side::Short, OrderType::Limit, 100, 10.00, 0, Purpose::Entry);
  o.risk_stop = px(10.50);
  CHECK(s.submit(o, t0).ok);
  s.on_bar("A", Bar{t0, px(10.00), px(10.00), px(10.00), px(10.00), 1000});
  CHECK_EQ(s.held_short("A"), Qty(100));
  PassVenue v;
  s.set_venue(&v);
  s.end_of_day(scen::at(20, 0), {{"A", px(9.00)}}, {});
  CHECK_EQ(s.held_short("A"), Qty(100));   // still short at the broker: still short in the books
  CHECK_EQ(s.day_state().realized, px(0));
  int covers = 0, held = 0;
  for(const J &r : read_jsonl(dir + "/journal.jsonl")) {
    if(r.value("type", "") == "fill" && r.value("side", "") == "COVER") covers++;
    CHECK(r.value("type", "") != "carry_out");
    if(r.value("type", "") == "held_at_day_end" && r.value("symbol", "") == "A" && r.value("side", "") == "short") {
      held++;
      CHECK_EQ(r.value("qty", Qty(0)), Qty(100));
    }
  }
  CHECK_EQ(covers, 0);
  CHECK_EQ(held, 1);
  // virtual (no venue): nothing is booked either; the short is carried out (before 12/25: covered at 9.00, +100)
  std::string vdir = osa_test::scratch("sh_virtual_day_end");
  Session vs(short_cfg(), vdir, scen::day());
  CHECK(vs.submit(o, t0).ok);
  vs.on_bar("A", Bar{t0, px(10.00), px(10.00), px(10.00), px(10.00), 1000});
  vs.end_of_day(scen::at(20, 0), {{"A", px(9.00)}}, {});
  CHECK_EQ(vs.held_short("A"), Qty(100));
  CHECK_EQ(vs.day_state().realized, px(0));
  std::vector<Carry> out = carried_out(vdir);
  CHECK_EQ(out.size(), size_t(1));
  if(out.empty()) return;
  CHECK(out[0].side == Dir::Short && carried_for_next_bar(out[0]) && carried_days(out[0]) == 1);
  CHECK_EQ(out[0].qty, Qty(100));
  CHECK_EQ(out[0].cost, px(10.00) * 100);
  // the next session starts with the short and the cash of the day before; a buy or a second short sale of it is not
  // open while it waits, and a cover at 9.00 gives +100 in cash and in P&L
  Session ns(short_cfg(), "", scen::day());
  Money start = ns.day_state().cash;
  ns.carry_in(out, scen::at(4, 0));
  CHECK_EQ(ns.held_short("A"), Qty(100));
  CHECK_EQ(ns.held("A"), Qty(0));
  CHECK_EQ(start - ns.day_state().cash, px(25000) - vs.day_state().cash);
  OrderIntent cv = intent("A", Side::Cover, OrderType::Market, 100, 0, 0, Purpose::Flatten);
  cv.tag = "carried";
  CHECK(ns.submit(cv, scen::at(9, 29)).ok);
  ns.on_bar("A", Bar{scen::at(9, 30), px(9.00), px(9.00), px(9.00), px(9.00), 1000});
  CHECK_EQ(ns.held_short("A"), Qty(0));
  CHECK_EQ(ns.day_state().realized, px(100));
  CHECK_EQ(ns.day_state().cash - start, px(100));
  CHECK(ns.day_state().carried_short.empty());
  // a record of a side it does not know is refused, never read as a long
  J bad = out[0].to_json();
  bad["side"] = "sideways";
  Carry c;
  CHECK(!Carry::from_json(bad, c));
}

// 12/23 RETO: short_bias's row (sell short 7.78, cover stop 107.82, target 1 0.01, from an ATR off the price's
// scale) was shorted 2 shares at 7.80 with a stop that could never protect it. The executor now clamps a level more
// than max_level_distance_pct (50) from the entry: stop 7.78 x 1.5 = 11.67, target 1 7.78 x 0.5 = 3.89; 64 shares
// (250 / 3.89). The 09:37 squeeze to 12.00 covers at the stop, 11.67. Decision levels_clamped, once.
TEST(reto_far_levels_are_clamped_not_refused) {
  scen::Source src;
  src.flat("RETO", 9 * 60 + 30, 9 * 60 + 35, 7.70);
  src.short_row(9, 36, 0, "RETO", 7.78, 107.82, 0.01, 0.01, 60);
  src.bar("RETO", 9, 36, 7.70, 7.85, 7.70, 7.80);
  src.bar("RETO", 9, 37, 8.00, 12.00, 8.00, 11.80);
  src.flat("RETO", 9 * 60 + 38, 15 * 60 + 59, 11.80);
  std::string out = osa_test::scratch("g_reto_clamp");
  run_day(scen::core("short_bias"), src, scen::day(), out);
  std::vector<std::string> want = {"SHORT 64@7.78 s1", "COVER 64@11.67 sl"};
  std::vector<std::string> got = scen::fills(out);
  CHECK(got == want);
  if(got != want)
    for(auto &f : got) std::cout << "  fill " << f << "\n";
  int clamped = 0;
  for(const J &r : read_jsonl(out + "/decisions.jsonl"))
    if(r.value("action", "") == "levels_clamped") {
      clamped++;
      CHECK_EQ(r["new"].value("stop", 0.0), 11.67);
      CHECK_EQ(r["new"].value("t1", 0.0), 3.89);
      CHECK_EQ(r["old"].value("stop", 0.0), 107.82);
    }
  CHECK_EQ(clamped, 1);
}

TEST_MAIN()

// The broker's borrow facts (session.h BorrowList, settings.shortable_check_since; short_bias 12/24: CRML, DDC, NNOX and
// JDZG were sold short though the day's asset list said not shortable). From the setting's time a rules core's short
// of a not-shortable stock is refused; a missing or stale list is "unknown" and the short goes through (AGENTS.md
// rule 11: a missing input never refuses an entry by itself); before it, nothing changes; an AI core is never
// refused; allow_locate_shorts lets a not-shortable stock through
static std::shared_ptr<const BorrowFacts> borrow(bool known, std::set<std::string> no) {
  auto f = std::make_shared<BorrowFacts>();
  BorrowList b;
  b.known = known;
  b.asof = known ? "2026-12-11T04:02:03" : "";
  b.not_shortable = std::move(no);
  f->lists.push_back(std::move(b));
  return f;
}
static OrderIntent borrow_short(const std::string &s) {
  OrderIntent o = intent(s, Side::Short, OrderType::Limit, 100, 10.00, 0, Purpose::Entry);
  o.risk_stop = px(10.50);
  return o;
}

TEST(short_refused_when_the_broker_says_not_shortable) {
  CoreConfig c = short_cfg();
  c.trade.max_open_positions = 5;
  c.trade.short_max_positions = 5;
  c.trade.shortable_check_since = "2026-12-11 04:00";
  Ts t = scen::at(10, 0);
  {
    Session s(c, "", scen::day());
    s.set_borrow(borrow(true, {"CRML", "DDC"}));
    SubmitResult r = s.submit(borrow_short("CRML"), t);
    CHECK(!r.ok);
    CHECK_EQ(r.reason, std::string("not shortable at the broker (asset list 2026-12-11T04:02:03)"));
    CHECK(s.submit(borrow_short("XIFR"), t).ok);   // shortable: as before
  }
  {
    // the list missing or not refreshed today: "unknown", and the short goes through
    Session s(c, "", scen::day());
    s.set_borrow(borrow(false, {}));
    SubmitResult r = s.submit(borrow_short("XIFR"), t);
    CHECK(r.ok);
    CHECK(r.reason.find("borrow") == std::string::npos);
  }
  {
    // before shortable_check_since: no check (the days before it replay as they ran)
    CoreConfig early = c;
    early.trade.shortable_check_since = "2026-12-11 10:01";
    Session s(early, "", scen::day());
    s.set_borrow(borrow(true, {"CRML"}));
    CHECK(s.submit(borrow_short("CRML"), t).ok);
    CoreConfig never = c;
    never.trade.shortable_check_since = "";
    Session n(never, "", scen::day());
    n.set_borrow(borrow(false, {}));
    CHECK(n.submit(borrow_short("CRML"), t).ok);
  }
  {
    // no list given (a recorded day without the record): no check
    Session s(c, "", scen::day());
    CHECK(s.submit(borrow_short("CRML"), t).ok);
  }
  {
    // allow_locate_shorts (the owner's switch): a not-shortable stock goes through; an unknown list passes as always
    CoreConfig loc = c;
    loc.trade.allow_locate_shorts = true;
    Session s(loc, "", scen::day());
    s.set_borrow(borrow(true, {"CRML"}));
    CHECK(s.submit(borrow_short("CRML"), t).ok);
    Session u(loc, "", scen::day());
    u.set_borrow(borrow(false, {}));
    CHECK(u.submit(borrow_short("CRML"), t).ok);
  }
  {
    // an AI core: never refused for borrow (the status is written in its decisions)
    CoreConfig ai = c;
    ai.model = ModelType::AiTrader;
    Session s(ai, "", scen::day());
    s.set_borrow(borrow(true, {"CRML"}));
    SubmitResult r = s.submit(borrow_short("CRML"), t);
    CHECK(r.reason.find("shortable") == std::string::npos);
    CHECK(r.reason.find("borrow") == std::string::npos);
    Session u(ai, "", scen::day());
    u.set_borrow(borrow(false, {}));
    CHECK(u.submit(borrow_short("CRML"), t).reason.find("borrow") == std::string::npos);
  }
}

TEST(shortable_check_settings) {
  CHECK_EQ(TradeSettings().shortable_check_since, std::string("2026-12-25 04:00"));   // 12/24 replays as it ran
  CHECK(et_stamp("2026-12-24 19:59") < et_stamp(TradeSettings().shortable_check_since));
  CHECK(!TradeSettings().allow_locate_shorts);
  CoreConfig x;
  std::vector<std::string> e;
  CHECK(load_core_config(J{{"name", "t"}, {"model", "sip_rules"}, {"settings", {{"shortable_check_since", ""}, {"allow_locate_shorts", true}}}}, x, e));
  CHECK_EQ(x.trade.shortable_check_since, std::string(""));
  CHECK(x.trade.allow_locate_shorts);
  CHECK(!load_core_config(J{{"name", "t"}, {"model", "sip_rules"}, {"settings", {{"shortable_check_since", "12/25"}}}}, x, e));
}

// The readings apply from their time: unknown from 04:01, the day's list from 04:03 (a restart or a replay gives the
// same answers at the same minutes)
TEST(borrow_readings_apply_from_their_minute) {
  auto f = std::make_shared<BorrowFacts>();
  BorrowList u;
  u.at = scen::at(4, 1);
  f->lists.push_back(u);
  BorrowList k;
  k.at = scen::at(4, 3);
  k.known = true;
  k.asof = "2026-12-11T04:02:03";
  k.not_shortable = {"SHRT"};
  f->lists.push_back(k);
  CHECK_EQ(f->status("OKAY", scen::at(4, 0)), std::string("unknown"));   // before the first reading
  CHECK_EQ(f->status("OKAY", scen::at(4, 2)), std::string("unknown"));
  CHECK_EQ(f->status("OKAY", scen::at(4, 3)), std::string("shortable"));
  CHECK_EQ(f->status("SHRT", scen::at(4, 3)), std::string("not_shortable"));
  CoreConfig c = short_cfg();
  c.trade.shortable_check_since = "2026-12-11 00:00";
  c.trade.extended_hours = true;
  Session s(c, "", scen::day());
  s.set_borrow(f);
  CHECK(s.submit(borrow_short("UNKN"), scen::at(4, 2)).reason.find("borrow") == std::string::npos);   // unknown: passes
  CHECK(s.submit(borrow_short("OKAY"), scen::at(4, 3)).reason.find("borrow") == std::string::npos);
  CHECK(s.submit(borrow_short("SHRT"), scen::at(4, 2)).reason.find("not shortable") == std::string::npos);   // not yet known
  CHECK(s.submit(borrow_short("SHRT"), scen::at(4, 3)).reason.rfind("not shortable at the broker", 0) == 0);
}
