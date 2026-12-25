// SPDX-License-Identifier: GPL-3.0-or-later
// The risk gate (risk_check): every entry goes through it; each limit refuses an over-limit order.
#include <algorithm>
#include <cmath>

#include "scenario.h"
#include "test_main.h"

using namespace osa;

static OrderIntent buy(const std::string &s, double price, Qty q, double stop) {
  OrderIntent o;
  o.symbol = s;
  o.side = Side::Buy;
  o.type = OrderType::Limit;
  o.limit = px(price);
  o.qty = q;
  o.purpose = Purpose::Entry;
  o.risk_stop = px(stop);
  return o;
}

static TradeSettings ts() {
  TradeSettings t;
  t.max_position_dollars = 5000;
  t.max_risk_per_trade = 100;
  t.max_daily_loss = 300;
  t.max_total_exposure = 8000;
  t.max_open_positions = 2;
  t.max_losses_per_day = 2;
  t.max_trades_per_day = 3;
  return t;
}

static DayState day0() {
  DayState d;
  d.cash = px(25000);
  return d;
}

TEST(passes_inside_every_limit) {
  CHECK_EQ(risk_check(ts(), buy("A", 10, 400, 9.80), day0(), {}, scen::at(10, 0)), std::string(""));
}

TEST(refuses_over_position_and_risk) {
  CHECK_EQ(risk_check(ts(), buy("A", 10, 600, 9.95), day0(), {}, scen::at(10, 0)), std::string("over max_position_dollars"));
  CHECK_EQ(risk_check(ts(), buy("A", 10, 400, 9.50), day0(), {}, scen::at(10, 0)), std::string("over max_risk_per_trade"));
  CHECK_EQ(risk_check(ts(), buy("A", 10, 400, 10.0), day0(), {}, scen::at(10, 0)), std::string("the stop is not under the buy"));
}

TEST(refuses_outside_the_window) {
  std::string w = risk_check(ts(), buy("A", 10, 100, 9.5), day0(), {}, scen::at(9, 31));
  CHECK(w.rfind("outside the entry window", 0) == 0);
  CHECK(risk_check(ts(), buy("A", 10, 100, 9.5), day0(), {}, scen::at(15, 31)).rfind("outside the entry window", 0) == 0);
  CHECK(risk_check(ts(), buy("A", 10, 100, 9.5), day0(), {}, scen::at(7, 0)).rfind("outside the entry window", 0) == 0);
  TradeSettings e = ts();
  e.extended_hours = true;
  CHECK_EQ(risk_check(e, buy("A", 10, 100, 9.5), day0(), {}, scen::at(7, 0)), std::string(""));
}

TEST(refuses_after_daily_loss_losses_and_trades) {
  DayState d = day0();
  d.realized = px(-300);
  CHECK(risk_check(ts(), buy("A", 10, 100, 9.5), d, {}, scen::at(10, 0)).rfind("max_daily_loss reached", 0) == 0);
  d = day0();
  d.losses = 2;
  CHECK_EQ(risk_check(ts(), buy("A", 10, 100, 9.5), d, {}, scen::at(10, 0)), std::string("max_losses_per_day reached"));
  d = day0();
  d.entries = 3;
  CHECK_EQ(risk_check(ts(), buy("A", 10, 100, 9.5), d, {}, scen::at(10, 0)), std::string("max_trades_per_day reached"));
}

TEST(refuses_over_open_positions_exposure_and_cash) {
  DayState d = day0();
  d.positions["X"] = Position{100, px(10) * 100, 0};
  d.positions["Y"] = Position{100, px(10) * 100, 0};
  CHECK_EQ(risk_check(ts(), buy("A", 10, 100, 9.5), d, {}, scen::at(10, 0)), std::string("max_open_positions reached"));
  // adding to a held one is refused by the one-entry rule (D20), before the position count
  CHECK(risk_check(ts(), buy("X", 10, 100, 9.5), d, {}, scen::at(10, 0)).rfind("one entry per position: X is already held", 0) == 0);
  DayState e = day0();
  e.positions["X"] = Position{500, px(10) * 500, 0};   // $5,000 held
  CHECK_EQ(risk_check(ts(), buy("A", 10, 300, 9.8), e, {}, scen::at(10, 0)), std::string(""));   // 5,000 + 3,000 = 8,000
  CHECK_EQ(risk_check(ts(), buy("A", 10, 400, 9.8), e, {}, scen::at(10, 0)), std::string("over max_total_exposure"));
  OrderIntent big = buy("A", 10, 400, 9.8);
  TradeSettings t = ts();
  t.max_total_exposure = 8500;
  CHECK_EQ(risk_check(t, big, e, {}, scen::at(10, 0)), std::string("over max_total_exposure"));
  DayState poor = day0();
  poor.cash = px(1000);
  CHECK_EQ(risk_check(ts(), buy("A", 10, 400, 9.8), poor, {}, scen::at(10, 0)), std::string("not enough cash"));
}

TEST(price_limits) {
  TradeSettings t = ts();
  t.min_price = 2;
  CHECK_EQ(risk_check(t, buy("A", 1.5, 100, 1.4), day0(), {}, scen::at(10, 0)), std::string("price under min_price"));
  t.max_price = 50;
  CHECK_EQ(risk_check(t, buy("A", 60, 10, 59), day0(), {}, scen::at(10, 0)), std::string("price over max_price"));
}

// No price rule (owner 12/23): min_price / max_price 0 (the defaults) refuse no price; a price of 0 is still bad data
TEST(price_limits_zero_is_none) {
  TradeSettings t = ts();
  CHECK_EQ(t.min_price, 0.0);
  CHECK_EQ(t.max_price, 0.0);
  CHECK_EQ(risk_check(t, buy("A", 0.0004, 100000, 0.0003), day0(), {}, scen::at(10, 0)), std::string());
  CHECK_EQ(risk_check(t, buy("A", 0.0004, 100000, 0), day0(), {}, scen::at(10, 0)) != "price under min_price", true);
  TradeSettings big = t;
  big.max_position_dollars = 1000000;
  big.max_total_exposure = 1000000;
  big.max_risk_per_trade = 100000;
  DayState rich = day0();
  rich.cash = px(1000000);
  CHECK_EQ(risk_check(big, buy("A", 500000, 1, 490000), rich, {}, scen::at(10, 0)), std::string());
  CHECK_EQ(risk_check(t, buy("A", 0, 10, 0), day0(), {}, scen::at(10, 0)), std::string("no price"));
}

TEST(session_submit_refuses_and_journals) {
  CoreConfig c;
  c.name = "t";
  c.trade = ts();
  std::string out = osa_test::scratch("risk_s");
  Session s(c, out, scen::day());
  SubmitResult r = s.submit(buy("A", 10, 600, 9.95), scen::at(10, 0));
  CHECK(!r.ok);
  CHECK_EQ(s.refusals(), 1);
  auto recs = read_jsonl(out + "/journal.jsonl");
  CHECK_EQ(recs.size(), size_t(1));
  CHECK_EQ(recs[0].value("type", ""), std::string("refused"));
  // a sell of shares not held is refused too
  OrderIntent sell;
  sell.symbol = "A";
  sell.side = Side::Sell;
  sell.type = OrderType::Market;
  sell.qty = 10;
  sell.purpose = Purpose::Exit;
  CHECK(!s.submit(sell, scen::at(10, 0)).ok);
}

// The cash and exposure limits free up when a position closes: they must never quietly block every later entry
// (TAM/FAM review 12/14). $10,000 account, $8,000 exposure: A 800 @ 10 uses it all; B is refused; A sells at 10.50
// (+400); B 800 @ 10 then passes both limits (cash 10,400, nothing held).
TEST(cash_and_exposure_free_up_after_a_sale) {
  CoreConfig c;
  c.name = "t";
  c.trade = ts();
  c.trade.virtual_cash = 10000;
  c.trade.max_position_dollars = 8000;
  c.trade.max_risk_per_trade = 1000;
  Session s(c, "", scen::day());
  CHECK(s.submit(buy("A", 10, 800, 9.0), scen::at(10, 0)).ok);
  s.on_bar("A", Bar{scen::at(10, 0), px(10), px(10), px(10), px(10), 100});
  CHECK_EQ(s.held("A"), Qty(800));
  CHECK(!s.submit(buy("B", 10, 100, 9.0), scen::at(10, 1)).ok);   // 8,000 + 1,000 > 8,000 exposure
  OrderIntent sell;
  sell.symbol = "A";
  sell.side = Side::Sell;
  sell.type = OrderType::Limit;
  sell.limit = px(10.5);
  sell.qty = 800;
  sell.purpose = Purpose::Target;
  CHECK(s.submit(sell, scen::at(10, 2)).ok);
  s.on_bar("A", Bar{scen::at(10, 2), px(10.5), px(10.6), px(10.5), px(10.5), 100});
  CHECK_EQ(s.held("A"), Qty(0));
  CHECK_EQ(s.day_state().cash, px(10400));
  CHECK(s.submit(buy("B", 10, 800, 9.0), scen::at(10, 3)).ok);
}

// CHANGELOG A125: on an early close day (12/24, close 13:00) a regular-hours core flattens at 12:55 (min(flatten_at,
// close - 5)); the entry window ends there too, so nothing is bought after the flatten and held to the day's end.
// Before the fix 12:56 and 12:59 passed (the window was bounded by flatten_at 15:55 only).
TEST(early_close_entry_window_ends_at_the_flatten) {
  cal::Date eve;
  cal::parse_date("2026-12-24", eve);
  auto at = [&](int hh, int mm) { return cal::from_et(eve, hh * 60 + mm); };
  TradeSettings t = ts();
  // A492: the entry end keeps its distance to the flatten (15:30 and 15:55: 12:30 and 12:55)
  CHECK_EQ(risk_check(t, buy("A", 10, 100, 9.5), day0(), {}, at(12, 29)), std::string(""));
  CHECK(risk_check(t, buy("A", 10, 100, 9.5), day0(), {}, at(12, 30)).rfind("outside the entry window (regular)", 0) == 0);
  t.entry_end = t.flatten_at;   // no distance set: up to the flatten
  CHECK_EQ(risk_check(t, buy("A", 10, 100, 9.5), day0(), {}, at(12, 54)), std::string(""));
  for(int mm : {55, 56, 59})
    CHECK(risk_check(t, buy("A", 10, 100, 9.5), day0(), {}, at(12, mm)).rfind("outside the entry window (regular)", 0) == 0);
  // an extended-hours core is flattened before the bell too (A152, owner 12/20): no regular entry from 12:30 (A492); its
  // post window ends 25 minutes before its post flatten, as on other days (19:30 and 19:55: 16:30 and 16:55)
  TradeSettings e = ts();
  e.extended_hours = true;
  e.post_entry_end = 19 * 60 + 30;
  CHECK_EQ(risk_check(e, buy("A", 10, 100, 9.5), day0(), {}, at(12, 29)), std::string(""));
  CHECK(risk_check(e, buy("A", 10, 100, 9.5), day0(), {}, at(12, 58)).rfind("outside the entry window (regular)", 0) == 0);
  CHECK_EQ(risk_check(e, buy("A", 10, 100, 9.5), day0(), {}, at(16, 29)), std::string(""));
  CHECK(risk_check(e, buy("A", 10, 100, 9.5), day0(), {}, at(16, 30)).rfind("outside the entry window (post)", 0) == 0);
}

// A125, the replay a reviewer ran: a regular-hours core (max_open_positions 1) holds AAA from 12:00; BBB's 12:50 row
// waits on max_open_positions; the 12:55 flatten frees the slot. BBB is not bought at 12:56 (before the fix it was,
// never flattened, and sold at 20:00 as "session_end")
TEST(early_close_no_entry_after_the_flatten) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// max_daily_loss counted closed trades only. A virtual core now also checks its open P/L, log only: LOSS (100 @
// 10.00) sits at 9.20, 80.00 open loss against a 50.00 limit, when the 10:00 row for WIN comes. WIN is still bought
// (virtual is not real), and the decision daily_loss_open says the limit was reached with the open positions.
TEST(virtual_daily_loss_with_open_pl_is_logged_not_refused) {
  scen::Source src;
  src.row(9, 36, 0, "LOSS", 10.00, 9.00, 12.00, 12.00);
  src.bar("LOSS", 9, 37, 10.00, 10.00, 10.00, 10.00);
  src.flat("LOSS", 9 * 60 + 38, 15 * 60 + 59, 9.20);
  src.row(10, 0, 0, "WIN", 20.00, 19.00, 22.00, 22.00);
  src.flat("WIN", 9 * 60 + 30, 15 * 60 + 59, 20.00);
  CoreConfig c = scen::core("public");
  c.trade.max_daily_loss = 50;
  std::string out = osa_test::scratch("risk_open_loss");
  run_day(c, src, scen::day(), out);
  bool win = false;
  for(const std::string &f : scen::fills(out)) win = win || f.rfind("BUY 50@20.0", 0) == 0;
  CHECK(win);
  int logged = 0;
  for(const J &r : read_jsonl(out + "/decisions.jsonl"))
    if(r.value("type", "") == "daily_loss_open") {
      logged++;
      CHECK_EQ(r.value("symbol", ""), std::string("WIN"));
      CHECK(std::fabs(r.value("open", 0.0) + 80.0) < 0.01);
      CHECK_EQ(r.value("filter", ""), std::string("shadow_would_refuse"));
    }
  CHECK_EQ(logged, 1);
}

TEST_MAIN()

// A214: the liquidity floor. The window is the last 30 minutes cut at the session's start, the floor scaled to the
// part inside it; a rules core's entry under it is refused (journaled, one liquidity_floor decision); an AI core, a
// session without a source and an unknown symbol (no bar file read) are never refused; exits never.
struct FixedLiquidity : LiquiditySource {
  std::map<std::string, Liquidity> m;
  std::vector<std::pair<Ts, Ts>> asked;
  Liquidity get(const std::string &s, Ts from, Ts to) override {
    asked.push_back({from, to});
    auto it = m.find(s);
    return it == m.end() ? Liquidity() : it->second;
  }
};
TEST(liquidity_floor_refuses_thin_entries) {
  TradeSettings t;
  Ts from = 0, to = 0;
  CHECK_EQ(liquidity_window(t, scen::at(10, 0), from, to), 30);
  CHECK_EQ(from, scen::at(9, 30));
  CHECK_EQ(liquidity_window(t, scen::at(9, 45), from, to), 15);   // cut at 09:30
  CHECK_EQ(from, scen::at(9, 30));
  CHECK_EQ(liquidity_window(t, scen::at(4, 10), from, to), 10);    // cut at 04:00 (pre-market)
  Liquidity thin{true, 6, px(8900)}, full{true, 30, px(60000)};
  CHECK(!liquidity_floor_check(t, thin, 30).empty());
  CHECK(liquidity_floor_check(t, full, 30).empty());
  CHECK(liquidity_floor_check(t, Liquidity{true, 8, px(5000)}, 15).empty());    // 15 min: 8 bars, $5,000 needed
  CHECK(!liquidity_floor_check(t, Liquidity{true, 7, px(5000)}, 15).empty());
  CHECK(!liquidity_floor_check(t, Liquidity{true, 8, px(4999)}, 15).empty());
  CHECK(liquidity_floor_check(t, Liquidity{false, 0, 0}, 30).empty());          // no bar file read: not applied
  TradeSettings bars_only = t;
  bars_only.liquidity_min_dollars = 0;
  CHECK(liquidity_floor_check(bars_only, Liquidity{true, 15, 0}, 30).empty());
  CHECK_EQ(liquidity_floor_check(t, thin, 30), std::string("6 bars and $8900 in the last 30 min (floor 15 bars, $10000)"));

  CoreConfig c;
  c.name = "t";
  c.trade = ts();
  c.trade.max_open_positions = 10;
  c.trade.max_trades_per_day = 0;
  c.trade.liquidity_floor_refuse = true;   // A285: the floor refuses only with this (default: logged only)
  FixedLiquidity src;
  src.m["THIN"] = thin;
  src.m["FULL"] = full;
  std::string out = osa_test::scratch("risk_liq");
  Session s(c, out, scen::day());
  Session s0(c, "", scen::day());
  CHECK(s0.submit(buy("THIN", 10, 10, 9.5), scen::at(10, 0)).ok);   // no source: the floor does not apply
  s.set_liquidity(&src);
  SubmitResult r = s.submit(buy("THIN", 10, 10, 9.5), scen::at(10, 1));
  CHECK(!r.ok);
  CHECK(r.reason.rfind("liquidity_floor: 6 bars", 0) == 0);
  CHECK(s.submit(buy("FULL", 10, 10, 9.5), scen::at(10, 1)).ok);
  CHECK(s.submit(buy("NONE", 10, 10, 9.5), scen::at(10, 1)).ok);   // unknown to the cache
  int dec = 0;
  for(const J &d : read_jsonl(out + "/decisions.jsonl"))
    if(d.value("type", "") == "liquidity_floor" && d.value("symbol", "") == "THIN") dec++;
  CHECK_EQ(dec, 1);
  CoreConfig off = c;
  off.trade.liquidity_floor = false;
  Session so(off, "", scen::day());
  so.set_liquidity(&src);
  CHECK(so.submit(buy("THIN", 10, 10, 9.5), scen::at(10, 1)).ok);
  CoreConfig ai = c;
  ai.model = ModelType::AiTrader;
  Session sa(ai, "", scen::day());
  sa.set_liquidity(&src);
  CHECK(sa.submit(buy("THIN", 10, 10, 9.5), scen::at(10, 1)).ok);   // an AI core sets its own risk
  // A285: the default logs the floor (a shadow_would_refuse decision) and the entry goes on
  CoreConfig logonly = c;
  logonly.trade.liquidity_floor_refuse = false;
  std::string out2 = osa_test::scratch("risk_liq_log");
  Session sl(logonly, out2, scen::day());
  sl.set_liquidity(&src);
  CHECK(sl.submit(buy("THIN", 10, 10, 9.5), scen::at(10, 1)).ok);
  int shadow = 0;
  for(const J &d : read_jsonl(out2 + "/decisions.jsonl"))
    if(d.value("type", "") == "liquidity_floor" && d.value("filter", "") == "shadow_would_refuse") shadow++;
  CHECK_EQ(shadow, 1);
}
