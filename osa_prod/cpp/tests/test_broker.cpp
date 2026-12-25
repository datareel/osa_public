// SPDX-License-Identifier: GPL-3.0-or-later
// The virtual broker's fill rules on one bar.
#include "broker.h"
#include "calendar.h"
#include "test_main.h"

using namespace osa;

// a regular-session time (12/11 10:00 ET): the stops below rest at the broker (outside the regular session a stop is
// watched instead, extended_session_stop_is_watched_next_bar_open)
static Ts reg_time() {
  cal::Date d;
  cal::parse_date("2026-12-11", d);
  return cal::from_et(d, 10 * 60);
}
static const Ts R = reg_time();
static Bar bar(Ts t, double o, double h, double l, double c) { return Bar{t, px(o), px(h), px(l), px(c), 100}; }
static OrderIntent oi(Side s, OrderType t, double price, Qty q) {
  OrderIntent o;
  o.symbol = "S";
  o.side = s;
  o.type = t;
  o.qty = q;
  if(t == OrderType::Stop) o.stop = px(price);
  else o.limit = px(price);
  return o;
}

TEST(market_fills_at_open) {
  VirtualBroker b;
  b.submit(oi(Side::Buy, OrderType::Market, 0, 10), R + 60);
  auto f = b.on_bar("S", bar(R + 60, 5, 6, 4, 5.5));
  CHECK_EQ(f.size(), size_t(1));
  CHECK_EQ(f[0].price, px(5));
}

TEST(not_before_it_was_placed) {
  VirtualBroker b;
  b.submit(oi(Side::Buy, OrderType::Market, 0, 10), R + 120);
  CHECK(b.on_bar("S", bar(R + 60, 5, 6, 4, 5.5)).empty());
  CHECK_EQ(b.on_bar("S", bar(R + 120, 5, 6, 4, 5.5)).size(), size_t(1));
}

TEST(limits_and_gaps) {
  VirtualBroker b;
  b.submit(oi(Side::Buy, OrderType::Limit, 5.0, 10), R);
  auto f = b.on_bar("S", bar(R + 60, 4.8, 4.9, 4.7, 4.8));   // gapped under the limit: the open
  CHECK_EQ(f[0].price, px(4.8));
  VirtualBroker s;
  s.submit(oi(Side::Sell, OrderType::Limit, 6.0, 10), R);
  CHECK(s.on_bar("S", bar(R + 60, 5.5, 5.99, 5.4, 5.9)).empty());
  CHECK_EQ(s.on_bar("S", bar(R + 120, 6.2, 6.3, 6.1, 6.2))[0].price, px(6.2));
  VirtualBroker st;
  st.submit(oi(Side::Sell, OrderType::Stop, 4.5, 10), R);
  CHECK_EQ(st.on_bar("S", bar(R + 60, 4.3, 4.4, 4.2, 4.3))[0].price, px(4.3));   // gapped through the stop
}

TEST(stop_before_target_in_the_same_bar) {
  VirtualBroker b;
  b.submit(oi(Side::Sell, OrderType::Limit, 6.0, 10), R);
  b.submit(oi(Side::Sell, OrderType::Stop, 4.5, 10), R);
  auto f = b.on_bar("S", bar(R + 60, 5, 6.5, 4.0, 5));
  CHECK_EQ(f.size(), size_t(2));
  CHECK_EQ(f[0].price, px(4.5));   // the stop first (the careful assumption)
}

TEST(cancel) {
  VirtualBroker b;
  auto id = b.submit(oi(Side::Buy, OrderType::Limit, 5.0, 10), R);
  CHECK(b.cancel(id));
  CHECK(!b.cancel(id));
  CHECK(b.on_bar("S", bar(R + 60, 4, 4, 4, 4)).empty());
}

// Outside the regular session a sell stop is not filled at its price: a post-market bar through it triggers it (no
// fill), and it sells at the NEXT bar's open. A regular-session bar fills it at the stop as before.
TEST(extended_session_stop_is_watched_next_bar_open) {
  cal::Date d;
  cal::parse_date("2026-12-11", d);
  Ts post = cal::from_et(d, 17 * 60), reg = cal::from_et(d, 10 * 60);
  VirtualBroker b;
  std::uint64_t id = b.submit(oi(Side::Sell, OrderType::Stop, 9.50, 10), post - 600);
  CHECK(b.on_bar("S", bar(post, 9.8, 9.8, 9.4, 9.45)).empty());   // triggered, not filled at 9.50
  CHECK(b.triggered(id));
  CHECK_EQ(b.take_triggered().size(), size_t(1));
  CHECK(b.take_triggered().empty());
  auto f = b.on_bar("S", bar(post + 60, 9.6, 9.7, 9.55, 9.6));   // back over the stop: still sells, at the open
  CHECK_EQ(f.size(), size_t(1));
  if(!f.empty()) CHECK_EQ(f[0].price, px(9.6));
  VirtualBroker r;
  r.submit(oi(Side::Sell, OrderType::Stop, 9.50, 10), reg - 600);
  auto g = r.on_bar("S", bar(reg, 9.8, 9.8, 9.4, 9.45));
  CHECK_EQ(g.size(), size_t(1));
  if(!g.empty()) CHECK_EQ(g[0].price, px(9.5));
  // a cover stop (a short's exit) is watched the same way; an entry buy stop is not
  VirtualBroker c;
  OrderIntent cv = oi(Side::Cover, OrderType::Stop, 10.50, 10);
  c.submit(cv, post - 600);
  CHECK(c.on_bar("S", bar(post, 10.2, 10.6, 10.2, 10.55)).empty());
  VirtualBroker e;
  e.submit(oi(Side::Buy, OrderType::Stop, 10.50, 10), post - 600);
  CHECK_EQ(e.on_bar("S", bar(post, 10.2, 10.6, 10.2, 10.55)).size(), size_t(1));
}

// A435 (H8): the realistic rules (5 bps half spread, at least half a cent, 2 bps slippage, 10% of the volume)
static std::vector<FillRules> real_rules(Ts since) {
  FillRules r;
  r.since = since;
  r.realistic = true;
  return {r};
}
static Bar vbar(Ts t, double o, double h, double l, double c, std::int64_t v) { return Bar{t, px(o), px(h), px(l), px(c), v}; }

TEST(a435_market_and_stop_fills_pay_the_spread) {
  VirtualBroker b;
  b.set_fill_rules(real_rules(R));
  b.submit(oi(Side::Buy, OrderType::Market, 0, 10), R);
  CHECK_EQ(b.on_bar("S", vbar(R + 60, 100, 101, 99, 100, 100000))[0].price, px(100.07));   // 0.05 + 0.02
  VirtualBroker s;
  s.set_fill_rules(real_rules(R));
  s.submit(oi(Side::Sell, OrderType::Stop, 99, 10), R);
  CHECK_EQ(s.on_bar("S", vbar(R + 60, 100, 101, 98, 98.5, 100000))[0].price, px(99 - 0.0693));
  VirtualBroker big;   // 30,000 shares into 100,000: three times the 10% part, 30 bps more; it still fills
  big.set_fill_rules(real_rules(R));
  big.submit(oi(Side::Sell, OrderType::Market, 0, 30000), R);
  CHECK_EQ(big.on_bar("S", vbar(R + 60, 100, 101, 99, 100, 100000))[0].price, px(100 - 0.37));
}

TEST(a435_a_touched_limit_does_not_fill) {
  VirtualBroker b;
  b.set_fill_rules(real_rules(R));
  b.submit(oi(Side::Buy, OrderType::Limit, 10, 10), R);
  CHECK(b.on_bar("S", vbar(R + 60, 10.2, 10.3, 10.0, 10.1, 100000)).empty());
  auto f = b.on_bar("S", vbar(R + 120, 10.2, 10.3, 9.99, 10.1, 100000));
  CHECK(f.size() == 1 && f[0].price == px(10));
  VirtualBroker g;   // the open is beyond the limit: the open and the spread, never over the limit
  g.set_fill_rules(real_rules(R));
  g.submit(oi(Side::Buy, OrderType::Limit, 10, 10), R);
  CHECK_EQ(g.on_bar("S", vbar(R + 60, 9.90, 10.3, 9.8, 10.1, 100000))[0].price, px(9.905));
  VirtualBroker t;
  t.set_fill_rules(real_rules(R));
  t.submit(oi(Side::Sell, OrderType::Limit, 11, 10), R);
  CHECK(t.on_bar("S", vbar(R + 60, 10.5, 11.0, 10.4, 10.9, 100000)).empty());
  CHECK_EQ(t.on_bar("S", vbar(R + 120, 10.9, 11.01, 10.4, 10.9, 1))[0].price, px(11));   // an exit is not held by volume
}

TEST(a435_an_entry_needs_volume_at_its_price) {
  VirtualBroker b;
  b.set_fill_rules(real_rules(R));
  b.submit(oi(Side::Buy, OrderType::Limit, 10, 500), R);
  CHECK(b.on_bar("S", vbar(R + 60, 9.9, 10, 9.8, 9.9, 3000)).empty());        // 300 of 500
  CHECK(b.on_bar("S", vbar(R + 120, 10.5, 10.6, 10.4, 10.5, 90000)).empty());   // not at its price: does not count
  CHECK_EQ(b.on_bar("S", vbar(R + 180, 9.9, 10, 9.8, 9.9, 2000)).size(), size_t(1));
}

TEST(a435_rules_hold_from_their_time) {
  VirtualBroker b;
  b.set_fill_rules(real_rules(R + 120));
  b.submit(oi(Side::Sell, OrderType::Limit, 6, 10), R);
  b.submit(oi(Side::Sell, OrderType::Limit, 7, 10), R);
  CHECK_EQ(b.on_bar("S", vbar(R + 60, 5.5, 6, 5.4, 5.9, 1000)).size(), size_t(1));   // before: a touch fills
  CHECK(b.on_bar("S", vbar(R + 120, 6.5, 7, 6.4, 6.9, 1000)).empty());
}

// The old fill gave a profit no account could have: the entry filled at the open 9.00, the stop at 9.50 on the same bar
TEST(a435_no_profit_from_a_buy_that_opened_under_its_stop) {
  VirtualBroker b;
  Bar x = vbar(R + 60, 9.0, 9.6, 8.8, 9.2, 100000);
  b.submit(oi(Side::Buy, OrderType::Limit, 10, 10), R);
  CHECK_EQ(b.on_bar("S", x)[0].price, px(9));
  b.submit(oi(Side::Sell, OrderType::Stop, 9.5, 10), R + 120);
  CHECK_EQ(b.stops_on_fill_bar("S", x)[0].price, px(9));
}

TEST(a435_the_setting_file) {
  std::vector<FillRules> v;
  std::string why;
  CHECK(load_fill_rules(std::string(OSA_BUILD_REPO) + "/etc/virtual_fills.json", v, why));
  CHECK(v.size() == 2 && v[0].realistic && v[1].realistic);
  std::vector<FillRules> again;
  CHECK(parse_fill_rules(fill_rules_json(v), again, why) && again.size() == 2 && again[0].since == v[0].since);
  CHECK(!fill_rules_at(v, v[0].since - 1) && fill_rules_at(v, v[0].since));
  J j = fill_rules_json(v);
  j["changes"].push_back(J{{"since", "2027-01-04 09:30"}, {"mode", "simple"}});
  CHECK(parse_fill_rules(j, v, why) && !fill_rules_at(v, v[2].since) && fill_rules_at(v, v[2].since - 60));
  j["changes"][2]["since"] = "2026-01-04 09:30";
  CHECK(!parse_fill_rules(j, v, why));
  CHECK(!parse_fill_rules(J{{"changes", {{{"since", "2026-12-24 00:00"}, {"mode", "real"}}}}}, v, why));
  CHECK(load_fill_rules("/nonexistent/x.json", v, why) && v.empty());
}

TEST_MAIN()

// A199: a late bar checks the exits only: a sell stop it reached fills at min(open, stop), a sell limit at max(open,
// limit); a working buy is never filled on it, and an order placed after the bar started is not checked
TEST(late_bar_checks_exits_only) {
  VirtualBroker b;
  b.submit(oi(Side::Buy, OrderType::Limit, 5.0, 10), R);          // an entry: not on a late bar
  b.submit(oi(Side::Sell, OrderType::Stop, 4.5, 10), R);
  b.submit(oi(Side::Sell, OrderType::Stop, 4.4, 10), R + 600);    // placed after the bar: not checked
  auto f = b.exits_on_late_bar("S", bar(R + 60, 4.6, 4.7, 4.3, 4.4));
  CHECK_EQ(f.size(), size_t(1));
  CHECK_EQ(f[0].price, px(4.5));
  CHECK(f[0].side == Side::Sell);
  CHECK_EQ(f[0].t, R + 60);
  VirtualBroker t;
  t.submit(oi(Side::Sell, OrderType::Limit, 6.0, 10), R);
  CHECK(t.exits_on_late_bar("S", bar(R + 60, 5.5, 5.9, 5.4, 5.8)).empty());
  CHECK_EQ(t.exits_on_late_bar("S", bar(R + 120, 6.2, 6.3, 6.1, 6.2))[0].price, px(6.2));
  VirtualBroker c;   // a cover stop mirrored
  c.submit(oi(Side::Cover, OrderType::Stop, 5.5, 10), R);
  CHECK_EQ(c.exits_on_late_bar("S", bar(R + 60, 5.6, 5.8, 5.5, 5.7))[0].price, px(5.6));
}

// A214: a held symbol with no bar: its exits checked against the quote, exits only. A long's stop on bid <= stop and
// its target on bid >= target fill at the bid; a short's cover stop on ask >= stop and its target on ask <= target
// fill at the ask; an entry, a market order and an order placed after the quote was seen are never filled.
static Quote qt(double bid, double ask, Ts seen) { return Quote{"S", px(bid), px(ask), seen - 10, seen}; }
TEST(quote_checks_exits_only) {
  VirtualBroker b;
  b.submit(oi(Side::Buy, OrderType::Limit, 5.0, 10), R);          // an entry: never on a quote
  b.submit(oi(Side::Sell, OrderType::Stop, 4.5, 10), R);
  b.submit(oi(Side::Sell, OrderType::Stop, 4.6, 10), R + 600);    // placed after the quote was seen: not checked
  b.submit(oi(Side::Sell, OrderType::Market, 0, 10), R);          // a market order waits for a bar
  CHECK(b.exits_on_quote(qt(4.51, 4.55, R + 50), R).empty());     // the bid over the stop: nothing
  auto f = b.exits_on_quote(qt(4.40, 4.48, R + 50), R);
  CHECK_EQ(f.size(), size_t(1));
  CHECK_EQ(f[0].price, px(4.40));                                // at the bid, under the stop
  CHECK(f[0].side == Side::Sell);
  CHECK_EQ(f[0].t, R);
  CHECK(b.exits_on_quote(qt(4.40, 4.48, R + 50), R).empty());     // filled once
  VirtualBroker t;   // a long's target: bid >= target, at the bid
  t.submit(oi(Side::Sell, OrderType::Limit, 6.0, 10), R);
  CHECK(t.exits_on_quote(qt(5.99, 6.05, R + 50), R).empty());     // the ask over the target is not enough
  CHECK_EQ(t.exits_on_quote(qt(6.02, 6.05, R + 50), R)[0].price, px(6.02));
  VirtualBroker c;   // a short's cover stop: ask >= stop, at the ask
  c.submit(oi(Side::Cover, OrderType::Stop, 5.5, 10), R);
  CHECK(c.exits_on_quote(qt(5.45, 5.49, R + 50), R).empty());
  CHECK_EQ(c.exits_on_quote(qt(5.48, 5.53, R + 50), R)[0].price, px(5.53));
  VirtualBroker g;   // a short's target: ask <= target, at the ask
  g.submit(oi(Side::Cover, OrderType::Limit, 4.0, 10), R);
  CHECK(g.exits_on_quote(qt(3.95, 4.01, R + 50), R).empty());
  CHECK_EQ(g.exits_on_quote(qt(3.95, 3.99, R + 50), R)[0].price, px(3.99));
  VirtualBroker d;   // apply false (a PROD core): what it would fill, nothing filled
  d.submit(oi(Side::Sell, OrderType::Stop, 4.5, 10), R);
  CHECK_EQ(d.exits_on_quote(qt(4.40, 4.48, R + 50), R, false).size(), size_t(1));
  CHECK_EQ(d.open_orders("S").size(), size_t(1));
}

// order_delay_sec: an order dated at the end of the minute it was decided on is written lag_sec (75) later by the SIP
// manager. With the delay set, no bar that started before the order existed fills it: not an entry, not a stop or a
// target, not on a late bar, not on a quote. 0 (no key) is the rule before it: the bar that starts at the date fills.
static std::vector<FillRules> delay_rules(Ts since, bool realistic, int delay) {
  FillRules r;
  r.since = since;
  r.realistic = realistic;
  r.order_delay_sec = delay;
  return {r};
}
TEST(order_delay_no_fill_from_before_the_order_existed) {
  VirtualBroker b;   // simple mode, delay 75: orders dated R + 60 exist from R + 135, so the first bar is R + 180
  b.set_fill_rules(delay_rules(R, false, 75));
  b.submit(oi(Side::Buy, OrderType::Market, 0, 10), R + 60);
  b.submit(oi(Side::Sell, OrderType::Stop, 4.5, 10), R + 60);
  b.submit(oi(Side::Sell, OrderType::Limit, 6.0, 10), R + 60);
  CHECK(b.on_bar("S", bar(R + 60, 5, 6.5, 4, 5.5)).empty());      // over before they were written
  CHECK(b.on_bar("S", bar(R + 120, 5, 6.5, 4, 5.5)).empty());     // started 15 s before they were written
  CHECK(b.exits_on_late_bar("S", bar(R + 120, 5, 6.5, 4, 5.5)).empty());
  CHECK(b.exits_on_quote(qt(4.40, 4.48, R + 130), R + 120).empty());   // seen before the stop existed
  CHECK_EQ(b.open_orders("S").size(), size_t(3));
  auto f = b.on_bar("S", bar(R + 180, 5.1, 5.2, 5.0, 5.1));
  CHECK(f.size() == 1 && f[0].price == px(5.1) && f[0].t == R + 180);   // the market buy, at this bar's open
  CHECK_EQ(b.exits_on_quote(qt(4.40, 4.48, R + 140), R + 120).size(), size_t(1));   // seen after: the stop fills
  VirtualBroker z;   // no key (0): today's rule, the bar that starts at the date fills
  z.set_fill_rules(delay_rules(R, false, 0));
  z.submit(oi(Side::Buy, OrderType::Market, 0, 10), R + 60);
  CHECK_EQ(z.on_bar("S", bar(R + 60, 5, 6, 4, 5.5)).size(), size_t(1));
  VirtualBroker r;   // realistic, the delay from its time on only: a bar before the change fills as before
  r.set_fill_rules(delay_rules(R + 600, true, 75));
  r.submit(oi(Side::Sell, OrderType::Limit, 6.0, 10), R + 60);
  CHECK_EQ(r.on_bar("S", vbar(R + 60, 6.2, 6.3, 6.1, 6.2, 1000)).size(), size_t(1));
  r.submit(oi(Side::Sell, OrderType::Limit, 6.0, 10), R + 600);
  CHECK(r.on_bar("S", vbar(R + 660, 6.2, 6.3, 6.1, 6.2, 1000)).empty());
  CHECK_EQ(r.on_bar("S", vbar(R + 720, 6.2, 6.3, 6.1, 6.2, 1000)).size(), size_t(1));
}

TEST(order_delay_setting) {
  std::vector<FillRules> v;
  std::string why;
  J j{{"schema", "virtual_fills/1"}, {"changes", {{{"since", "2026-12-28 00:00"}, {"mode", "realistic"}, {"order_delay_sec", 75}}}}};
  CHECK(parse_fill_rules(j, v, why) && v.size() == 1 && v[0].order_delay_sec == 75);
  CHECK_EQ(order_delay_at(v, v[0].since - 1), 0);
  CHECK_EQ(order_delay_at(v, v[0].since), 75);
  CHECK_EQ(fill_rules_json(v)["changes"][0]["order_delay_sec"].get<int>(), 75);
  j["changes"][0].erase("order_delay_sec");
  CHECK(parse_fill_rules(j, v, why) && v[0].order_delay_sec == 0);
  CHECK(!fill_rules_json(v)["changes"][0].contains("order_delay_sec"));   // a snapshot without the key is unchanged
  j["changes"][0]["order_delay_sec"] = 75.5;
  CHECK(!parse_fill_rules(j, v, why));
  j["changes"][0]["order_delay_sec"] = 601;
  CHECK(!parse_fill_rules(j, v, why));
}

// the repo's setting (owner 12/24): realistic fills from 12/24 00:00 with no delay, the 75 s delay from 12/25 04:00.
// A day dated 12/24 (its post-market too) fills as it did; 12/28 waits for the first bar that starts after the write.
static Ts et_at(const char *day, int minute) {
  cal::Date d;
  cal::parse_date(day, d);
  return cal::from_et(d, minute);
}
TEST(order_delay_from_12_25_not_on_12_24) {
  std::vector<FillRules> v;
  std::string why;
  CHECK(load_fill_rules(std::string(OSA_BUILD_REPO) + "/etc/virtual_fills.json", v, why));
  CHECK(v.size() == 2 && v[0].order_delay_sec == 0 && v[1].order_delay_sec == 75);
  CHECK(v[1].since == et_at("2026-12-25", 4 * 60));
  CHECK(fill_rules_json(v)["changes"][1]["order_delay_sec"].get<int>() == 75 && !fill_rules_json(v)["changes"][0].contains("order_delay_sec"));
  CHECK_EQ(order_delay_at(v, et_at("2026-12-24", 10 * 60)), 0);
  CHECK_EQ(order_delay_at(v, et_at("2026-12-24", 19 * 60 + 59)), 0);   // the last post-market bar of 12/24
  CHECK_EQ(order_delay_at(v, et_at("2026-12-28", 4 * 60)), 75);
  const Ts d24 = et_at("2026-12-24", 10 * 60), d28 = et_at("2026-12-28", 10 * 60);
  VirtualBroker a;   // 12/24: the bar that starts at the order's date fills it, as live did
  a.set_fill_rules(v);
  a.submit(oi(Side::Sell, OrderType::Limit, 6.0, 10), d24 + 60);
  CHECK_EQ(a.on_bar("S", vbar(d24 + 60, 6.2, 6.3, 6.1, 6.2, 1000)).size(), size_t(1));
  VirtualBroker b;   // 12/28: not that bar, nor the next (it started before the write); the one after
  b.set_fill_rules(v);
  b.submit(oi(Side::Sell, OrderType::Limit, 6.0, 10), d28 + 60);
  CHECK(b.on_bar("S", vbar(d28 + 60, 6.2, 6.3, 6.1, 6.2, 1000)).empty());
  CHECK(b.on_bar("S", vbar(d28 + 120, 6.2, 6.3, 6.1, 6.2, 1000)).empty());
  CHECK_EQ(b.on_bar("S", vbar(d28 + 180, 6.2, 6.3, 6.1, 6.2, 1000)).size(), size_t(1));
  VirtualBroker c;   // a stop carried from 12/24 (dated then) is not held by the delay on 12/28: the first bar, pre-market,
  c.set_fill_rules(v);   // triggers it (watched outside the regular session), the next bar's open fills it
  c.submit(oi(Side::Sell, OrderType::Stop, 5.0, 10), et_at("2026-12-24", 19 * 60 + 59));
  CHECK(c.on_bar("S", vbar(et_at("2026-12-28", 4 * 60), 4.9, 5.0, 4.8, 4.9, 1000)).empty());
  auto cf = c.on_bar("S", vbar(et_at("2026-12-28", 4 * 60 + 1), 4.85, 4.9, 4.8, 4.85, 1000));
  CHECK(cf.size() == 1 && cf[0].t == et_at("2026-12-28", 4 * 60 + 1) && cf[0].price < px(4.85));   // the open, less the costs
}
