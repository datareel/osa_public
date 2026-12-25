// SPDX-License-Identifier: GPL-3.0-or-later
// The AI cores (docs/ai_cores.md). Part 1, decision D18: an ai_trader core in virtual sets its own risk. Kept: the
// cash / buying power, the plan check (validate_trade_plan) and the daily AI cost cap. Paper / live keep the rules
// gate (the loader refuses those modes today, so the tests set run_mode on a CoreConfig in code).
// No test calls an AI command-line tool or any AI API: StubModel and small test models only.
#include <algorithm>
#include <set>

#include <chrono>
#include <cmath>
#include <cstdlib>
#include <csignal>
#include <thread>
#include <filesystem>
#include <fstream>

#include "ai_limits.h"
#include "broker_switches.h"
#include "core_host.h"
#include "api_live.h"
#include "api_model.h"
#include "level2_book.h"
#include "level2_context.h"
#include "scenario.h"
#include "screeners.h"
#include "test_main.h"

namespace fs = std::filesystem;

using namespace osa;

namespace {

// One core's session at a time of day, with last prices, to apply plans to directly
struct Desk {
  CoreConfig cfg;
  std::string folder;
  Session session;
  MarketBook book;
  explicit Desk(CoreConfig c, const std::string &name)
      : cfg(c), folder(osa_test::scratch(name)), session(c, folder, scen::day()) {}
  void last(const std::string &s, double p, int hh = 10, int mm = 0) {
    book.add(s, Bar{scen::at(hh, mm) - 60, px(p), px(p), px(p), px(p), 1000});
  }
  StrategyContext ctx(int hh = 10, int mm = 0) { return StrategyContext(session, book, scen::at(hh, mm)); }
  std::vector<J> decisions() const { return read_jsonl(folder + "/decisions.jsonl"); }
  int count(const std::string &result) const {
    int n = 0;
    for(const J &r : decisions())
      if(r.value("result", "") == result) n++;
    return n;
  }
  std::vector<const Order *> entries() const {
    std::vector<const Order *> v;
    for(const Order *o : session.open_orders())
      if(o->in.purpose == Purpose::Entry) v.push_back(o);
    return v;
  }
};

CoreConfig ai_core() {
  CoreConfig c = scen::core("ai_trader");   // the repo's core: max_position_dollars 2500, 2 positions, rr 2.5, stop 6%
  c.ai.backend = AiBackend::Stub;
  return c;
}

J plan(J entries) { return J{{"schema", "trade_plan/1"}, {"day", "2026-12-11"}, {"entries", std::move(entries)}}; }

AiTraderStrategy strategy() {
  return AiTraderStrategy(std::make_unique<StubModel>(J{{"schema", "trade_plan/1"}, {"entries", J::array()}}), "", "");
}

}  // namespace

TEST(gate_mode_ai_virtual_is_free_rules_otherwise) {
  CoreConfig c = ai_core();
  CHECK(gate_mode(c) == GateMode::AiVirtualFree);
  c.run_mode = RunMode::Paper;
  CHECK(gate_mode(c) == GateMode::Rules);
  c.run_mode = RunMode::Live;
  CHECK(gate_mode(c) == GateMode::Rules);
  CHECK(gate_mode(scen::core("public")) == GateMode::Rules);   // a rules core in virtual keeps its rules
}

// D55 (owner, 12/15): once in PROD a core can trade live, so the production core is on the rules gate even in virtual.
// A dev AI core in virtual: free (cash and the market open only); the same core as production: its own settings and
// the one-entry rule; paper: the rules gate. The flag survives a config change (it is the manager's, not core.json's).
TEST(gate_mode_ai_production_is_on_the_rules_gate) {
  CoreConfig c = ai_core();   // max_risk_per_trade 75, max_position_dollars 2500
  OrderIntent big;
  big.symbol = "BIG";
  big.side = Side::Buy;
  big.type = OrderType::Limit;
  big.limit = px(10);
  big.qty = 200;               // 2,000 at 10.00, stop 9.00: risk 200, over max_risk_per_trade 75
  big.purpose = Purpose::Entry;
  big.risk_stop = px(9);
  DayState d;
  d.cash = px(25000);
  Ts t = scen::at(10, 0);
  CHECK(gate_mode(c) == GateMode::AiVirtualFree);
  CHECK_EQ(risk_check(c.trade, big, d, {}, t, gate_mode(c)), std::string(""));
  c.production = true;
  CHECK(gate_mode(c) == GateMode::Rules);
  CHECK_EQ(risk_check(c.trade, big, d, {}, t, gate_mode(c)), std::string("over max_risk_per_trade"));
  c.production = false;
  c.run_mode = RunMode::Paper;
  CHECK(gate_mode(c) == GateMode::Rules);
  CHECK_EQ(risk_check(c.trade, big, d, {}, t, gate_mode(c)), std::string("over max_risk_per_trade"));
  // through the Session: set_production switches the gate, and a config change keeps it
  Session s(ai_core(), "", scen::day());
  CHECK(s.submit(big, t).ok);
  s.set_production(true);
  OrderIntent other = big;
  other.symbol = "OTH";
  SubmitResult r = s.submit(other, t);
  CHECK(!r.ok && r.reason == "over max_risk_per_trade");
  s.apply_config(ai_core(), J::array(), t, "");
  CHECK(s.config().production);
  CHECK(gate_mode(s.config()) == GateMode::Rules);
  s.set_production(false);
  CHECK(gate_mode(s.config()) == GateMode::AiVirtualFree);
}

// The one-entry rule (D20) is a rules-gate rule: an AI core in virtual (not production) may still add to a position
// (owner, 12/15: restrictions on an AI core only when it can trade live)
TEST(ai_virtual_may_add_to_a_position) {
  Session s(ai_core(), "", scen::day());
  Ts t = scen::at(10, 0);
  OrderIntent b;
  b.symbol = "ADD";
  b.side = Side::Buy;
  b.type = OrderType::Limit;
  b.limit = px(10);
  b.qty = 100;
  b.purpose = Purpose::Entry;
  CHECK(s.submit(b, t).ok);
  CHECK(s.submit(b, t).ok);   // a second working entry
  s.on_bar("ADD", Bar{t, px(10), px(10), px(10), px(10), 1000});
  CHECK_EQ(s.held("ADD"), Qty(200));
  CHECK(s.submit(b, t + 60).ok);   // an add to the held position
  // the same core in paper: the rules gate refuses the add
  CoreConfig p = ai_core();
  p.run_mode = RunMode::Paper;
  Session sp(p, "", scen::day());
  b.risk_stop = px(9.8);
  CHECK(sp.submit(b, t).ok);
  SubmitResult r = sp.submit(b, t);
  CHECK(!r.ok && r.reason.rfind("one entry per position", 0) == 0);
}

namespace {

// C8 / D25: a model that answers one plan at or after `from` (later calls: nothing new)
class OncePlan : public AiModel {
public:
  OncePlan(J plan, Ts from) : plan_(std::move(plan)), from_(from) {}
  ModelReply decide(const std::string &, const J &, const std::string &, Ts now) override {
    ModelReply r;
    r.ok = true;
    if(!sent_ && now >= from_) {
      r.fresh = sent_ = true;
      r.decision = plan_;
    }
    return r;
  }

private:
  J plan_;
  Ts from_;
  bool sent_ = false;
};

// One day of the AI core with a plan at 10:00 (HOLD fills at 10.00 and stays over its stop all day; WAIT's buy at
// 9.00 never fills; NOSTOP names no stop and no target)
struct AiDay {
  std::string out;
  DaySummary sum;
  std::vector<J> dec;
  std::vector<std::string> fills;
  AiDay(RunMode mode, const std::string &name) : out(osa_test::scratch(name)) {
    CoreConfig c = ai_core();
    c.run_mode = mode;
    scen::Source src;
    for(const char *s : {"HOLD", "WAIT", "NOSTOP", "NOTGT"}) src.flat(s, 570, 1199, 10.00);
    J p = plan(J::array({J{{"ticker", "HOLD"}, {"buy", 10.00}, {"stop", 9.50}, {"target", 11.50}, {"shares", 100}},
                         J{{"ticker", "WAIT"}, {"buy", 9.00}, {"stop", 8.60}, {"target", 10.50}, {"shares", 100}},
                         J{{"ticker", "NOSTOP"}, {"buy", 9.00}, {"shares", 10}},
                         J{{"ticker", "NOTGT"}, {"buy", 9.00}, {"stop", 8.50}, {"shares", 10}}}));
    AiTraderStrategy st(std::make_unique<OncePlan>(p, scen::at(10, 0)), "", "");
    sum = run_day(c, src, scen::day(), out, "", &st);
    dec = read_jsonl(out + "/decisions.jsonl");
    fills = scen::fills(out);
  }
  int count(const std::string &key, const std::string &value, const std::string &symbol = "") const {
    int n = 0;
    for(const J &r : dec)
      if(r.value(key, "") == value && (symbol.empty() || r.value("symbol", "") == symbol)) n++;
    return n;
  }
  bool fill(const std::string &text) const { return std::find(fills.begin(), fills.end(), text) != fills.end(); }
  std::string result(const std::string &symbol) const {
    for(const J &r : dec)
      if(r.value("symbol", "") == symbol && r.value("model", "") == "ai_trader") return r.value("result", "");
    return "";
  }
};

}  // namespace

TEST(ai_virtual_has_no_flatten_ttl_or_required_stop) {
  // C8 (D25): in virtual the AI core keeps HOLD past 15:55 and 19:55, WAIT's entry works all day (no 30 minute time
  // limit) and NOSTOP is placed without a stop. D47: at the 20:00 day end HOLD is not sold either: it is carried into
  // the next session (carry_out with its stop 9.50 and target 11.50)
  AiDay v(RunMode::Virtual, "c8_virtual");
  CHECK(v.result("HOLD") == "placed");
  CHECK(v.result("WAIT") == "placed");
  CHECK(v.result("NOSTOP") == "placed");
  CHECK(v.result("NOTGT") == "placed");   // no target needed in virtual
  CHECK(v.fill("BUY 100@10.0 b1"));
  CHECK(!v.fill("SELL 100@10.0 flat"));
  CHECK(!v.fill("SELL 100@10.0 session_end"));   // held overnight (D47)
  CHECK_EQ(v.count("action", "entry_expired"), 0);
  CHECK_EQ(v.count("action", "flatten_skipped"), 2);   // flatten_at and post_flatten_at, logged
  CHECK_EQ(v.sum.round_trips, 0);
  CHECK(v.sum.carried.size() == 1 && v.sum.carried[0]["symbol"] == "HOLD" && v.sum.carried[0]["qty"] == 100);
  std::vector<Carry> out = carried_out(v.out);
  CHECK(out.size() == 1 && out[0].symbol == "HOLD" && out[0].cost == px(1000.0) && out[0].plan.value("stop", Px(0)) == px(9.50) &&
        out[0].plan.value("t1", Px(0)) == px(11.50));
  // WAIT's entry is cancelled only by the day end
  std::set<long long> wait_ids;
  std::vector<std::string> wait_cancels;
  for(const J &r : read_jsonl(v.out + "/journal.jsonl")) {
    if(r.value("type", "") == "order" && r.value("symbol", "") == "WAIT") wait_ids.insert(r["id"].get<long long>());
    if(r.value("type", "") == "cancel" && wait_ids.count(r["id"].get<long long>())) wait_cancels.push_back(r.value("why", ""));
  }
  CHECK_EQ(wait_ids.size(), size_t(1));
  CHECK(wait_cancels == std::vector<std::string>{"day end"});
}

TEST(ai_live_keeps_flatten_ttl_and_required_stop) {
  // C8: the same day in paper and in live: NOSTOP is refused (a stop is required), WAIT expires at its 30 minute time
  // limit (ai.entry_ttl_min) and HOLD is sold at flatten_at 15:55
  for(RunMode m : {RunMode::Paper, RunMode::Live}) {
    AiDay p(m, std::string("c8_") + run_mode_name(m));
    CHECK(p.result("HOLD") == "placed");
    CHECK(p.result("WAIT") == "placed");
    CHECK(p.result("NOSTOP") == "refused");
    CHECK(p.result("NOTGT") == "refused");   // paper / live still refuse a plan without a target (D47)
    CHECK_EQ(p.count("action", "entry_expired", "WAIT"), 1);
    CHECK(p.fill("SELL 100@10.0 flat"));
    CHECK(!p.fill("SELL 100@10.0 session_end"));
    CHECK_EQ(p.count("action", "flatten_skipped"), 0);
    CHECK(carried_out(p.out).empty() && p.sum.carried.empty());   // paper / live keep the day-end flatten (D47)
  }
  // and a rules core in virtual is flattened as always
  CoreConfig c = scen::core("public");
  CHECK(gate_mode(c) == GateMode::Rules);
}

TEST(ai_two_r_plan_is_placed) {
  Desk d(ai_core(), "ai_2r");
  d.last("TWO", 10.00);
  AiTraderStrategy st = strategy();
  StrategyContext ctx = d.ctx();
  // rr 2 (under the core's min_entry_reward_risk 2.5, which no longer applies in virtual)
  st.apply(ctx, plan(J::array({J{{"ticker", "TWO"}, {"buy", 10.00}, {"stop", 9.50}, {"target", 11.00}, {"shares", 100}}})));
  CHECK_EQ(d.count("placed"), 1);
  CHECK_EQ(d.entries().size(), size_t(1));
  CHECK_EQ(d.entries()[0]->in.qty, Qty(100));
}

TEST(ai_plan_without_a_stop_is_placed_in_virtual) {
  Desk d(ai_core(), "ai_nostop");
  d.last("NOSTOP", 20.00);
  AiTraderStrategy st = strategy();
  StrategyContext ctx = d.ctx();
  st.apply(ctx, plan(J::array({J{{"ticker", "NOSTOP"}, {"buy", 20.00}, {"shares", 50}}})));   // no stop, no target
  CHECK_EQ(d.count("placed"), 1);
  // filled: no stop and no target order is placed; the AI exits it itself
  for(const Fill &f : d.session.on_bar("NOSTOP", Bar{scen::at(10, 0), px(20), px(20.1), px(19.9), px(20), 1000})) st.on_fill(ctx, f);
  CHECK_EQ(d.session.held("NOSTOP"), Qty(50));
  CHECK(d.session.open_orders("NOSTOP").empty());
  st.apply(ctx, J{{"schema", "trade_plan/1"}, {"exit", J::array({"NOSTOP"})}});
  std::vector<const Order *> o = d.session.open_orders("NOSTOP");
  CHECK_EQ(o.size(), size_t(1));
  CHECK(o[0]->in.type == OrderType::Market && o[0]->in.side == Side::Sell && o[0]->in.qty == 50);
}

// The owner 12/23 ("AI cores make their own rules"): an AI short sale in virtual needs only its sale price, as a
// long. No stop and no target: placed; filled, no cover stop or target is placed and the AI covers it itself. A
// sale limit 20% under the last price (over the rules cores' short_limit_band_pct) is its own call too. A stop that
// is not over the sale is still refused (not a valid order), and paper refuses a short without a stop.
TEST(ai_short_without_stop_or_target_is_placed_in_virtual) {
  CoreConfig c = ai_core();
  c.ai.own_short_levels = true;   // shipped off: ai_short_levels_ship_off
  c.trade.allow_short = true;
  c.trade.short_limit_band_pct = 10;
  Desk d(c, "ai_short_nostop");
  d.last("SHRT", 20.00);
  d.last("DEEP", 20.00);
  d.last("BADS", 20.00);
  AiTraderStrategy st = strategy();
  StrategyContext ctx = d.ctx();
  st.apply(ctx, plan(J::array({J{{"ticker", "SHRT"}, {"side", "short"}, {"buy", 20.00}, {"shares", 50}},
                               J{{"ticker", "DEEP"}, {"side", "short"}, {"buy", 16.00}, {"shares", 10}},
                               J{{"ticker", "BADS"}, {"side", "short"}, {"buy", 20.00}, {"stop", 19.00}, {"shares", 10}}})));
  CHECK_EQ(d.count("placed"), 2);
  CHECK_EQ(d.count("refused"), 1);
  for(const Fill &f : d.session.on_bar("SHRT", Bar{scen::at(10, 0), px(20), px(20.1), px(19.9), px(20), 1000})) st.on_fill(ctx, f);
  CHECK_EQ(d.session.held_short("SHRT"), Qty(50));
  CHECK(d.session.open_orders("SHRT").empty());   // no cover stop, no cover target
  // later bars far over and under the sale: no break-even, no trail, no stop placed (no R)
  for(int m = 1; m <= 3; m++)
    for(const Fill &f : d.session.on_bar("SHRT", Bar{scen::at(10, m), px(15), px(25), px(14), px(15), 1000})) st.on_fill(ctx, f);
  CHECK_EQ(d.session.held_short("SHRT"), Qty(50));
  CHECK(d.session.open_orders("SHRT").empty());
  st.apply(ctx, J{{"schema", "trade_plan/1"}, {"exit", J::array({"SHRT"})}});
  std::vector<const Order *> o = d.session.open_orders("SHRT");
  CHECK_EQ(o.size(), size_t(1));
  CHECK(o[0]->in.type == OrderType::Market && o[0]->in.side == Side::Cover && o[0]->in.qty == 50);
  // the same short in paper: the rules side refuses it (no stop)
  CoreConfig paper = c;
  paper.run_mode = RunMode::Paper;
  Desk p(paper, "ai_short_nostop_paper");
  p.last("SHRT", 20.00);
  AiTraderStrategy sp = strategy();
  StrategyContext pc = p.ctx();
  sp.apply(pc, plan(J::array({J{{"ticker", "SHRT"}, {"side", "short"}, {"buy", 20.00}, {"shares", 50}}})));
  CHECK_EQ(p.count("placed"), 0);
}

// Shipped off (the owner's rule of 12/24): with ai.own_short_levels false (the default) an AI short in virtual still
// needs its stop and target, as before, and the sale price band applies
TEST(ai_short_levels_ship_off) {
  CHECK(!AiSettings().own_short_levels);
  CoreConfig c = ai_core();
  c.trade.allow_short = true;
  c.trade.short_limit_band_pct = 10;
  Desk d(c, "ai_short_levels_off");
  d.last("SHRT", 20.00);
  d.last("DEEP", 20.00);
  AiTraderStrategy st = strategy();
  StrategyContext ctx = d.ctx();
  st.apply(ctx, plan(J::array({J{{"ticker", "SHRT"}, {"side", "short"}, {"buy", 20.00}, {"shares", 50}},
                               J{{"ticker", "DEEP"}, {"side", "short"}, {"buy", 16.00}, {"stop", 17.00}, {"target", 15.00}, {"shares", 10}}})));
  CHECK_EQ(d.count("placed"), 0);   // SHRT: no stop; DEEP: 20% under the last price, over the 10% band
}

TEST(ai_plan_over_the_old_ceilings_is_placed_in_virtual) {
  // ai_trader: max_position_dollars 2,500, max_risk_per_trade 75, max_open_positions 2, max_stop_pct 6,
  // min_entry_reward_risk 2.5 and a 15:00 entry end. Three plans of 6,000 each (18,000 of 25,000 cash), a 10% stop,
  // rr 0.5, at 15:30: all placed; only the cash limits them.
  Desk d(ai_core(), "ai_big");
  for(const char *s : {"AAA", "BBB", "CCC"}) d.last(s, 10.00, 15, 30);
  AiTraderStrategy st = strategy();
  StrategyContext ctx = d.ctx(15, 30);
  J e = J::array();
  for(const char *s : {"AAA", "BBB", "CCC"}) e.push_back(J{{"ticker", s}, {"buy", 10.00}, {"stop", 9.00}, {"target", 10.50}, {"dollars", 6000}});
  st.apply(ctx, plan(e));
  CHECK_EQ(d.count("placed"), 3);
  CHECK_EQ(d.entries().size(), size_t(3));
  for(const Order *o : d.entries()) CHECK_EQ(o->in.qty, Qty(600));
  // the same plans in paper: the rules gate and the rules executor refuse them (rr 0.5, a 10% stop)
  CoreConfig paper = ai_core();
  paper.run_mode = RunMode::Paper;
  Desk p(paper, "ai_big_paper");
  for(const char *s : {"AAA", "BBB", "CCC"}) p.last(s, 10.00, 15, 30);
  AiTraderStrategy sp = strategy();
  StrategyContext pc = p.ctx(15, 30);
  sp.apply(pc, plan(e));
  CHECK_EQ(p.count("placed"), 0);
  CHECK(p.entries().empty());
}

TEST(ai_plan_the_cash_cannot_pay_is_refused) {
  Desk d(ai_core(), "ai_cash");
  d.last("BIG", 10.00);
  AiTraderStrategy st = strategy();
  StrategyContext ctx = d.ctx();
  st.apply(ctx, plan(J::array({J{{"ticker", "BIG"}, {"buy", 10.00}, {"stop", 9.00}, {"target", 12.00}, {"shares", 3000}}})));
  CHECK_EQ(d.count("refused"), 1);
  CHECK(d.entries().empty());
  bool why = false;
  for(const J &r : d.decisions()) why = why || r.value("why", "").rfind("not enough cash", 0) == 0;
  CHECK(why);
  // the gate itself: a free-mode entry over the cash is refused, one inside it passes
  TradeSettings t = ai_core().trade;
  DayState day;
  day.cash = px(25000);
  OrderIntent o;
  o.symbol = "BIG";
  o.side = Side::Buy;
  o.type = OrderType::Limit;
  o.limit = px(10);
  o.qty = 2600;
  o.purpose = Purpose::Entry;
  CHECK_EQ(risk_check(t, o, day, {}, scen::at(10, 0), GateMode::AiVirtualFree), std::string("not enough cash"));
  o.qty = 2400;   // 24,000: over every old ceiling, inside the cash
  CHECK_EQ(risk_check(t, o, day, {}, scen::at(10, 0), GateMode::AiVirtualFree), std::string(""));
  CHECK_EQ(risk_check(t, o, day, {}, scen::at(10, 0), GateMode::Rules), std::string("over max_position_dollars"));
  // the market must be open for the session the order is in (20:30 is closed)
  CHECK_EQ(risk_check(t, o, day, {}, cal::from_et(scen::day(), 20 * 60 + 30), GateMode::AiVirtualFree), std::string("the market is closed"));
}

TEST(ai_malformed_plan_is_rejected_and_logged) {
  CHECK_EQ(validate_trade_plan(plan(J::array({J{{"ticker", "OK"}, {"buy", 10.0}}}))), std::string(""));
  CHECK(validate_trade_plan(J::array()) != "");
  CHECK(validate_trade_plan(J{{"schema", "trade_plan/2"}}) != "");
  CHECK(validate_trade_plan(plan(J::array({J{{"ticker", "lower"}, {"buy", 10.0}}}))) != "");
  CHECK(validate_trade_plan(plan(J::array({J{{"ticker", "NOBUY"}}}))) != "");
  CHECK(validate_trade_plan(plan(J::array({J{{"ticker", "MKT"}, {"entry", "marketable"}}}))) == "");
  CHECK(validate_trade_plan(plan(J::array({J{{"ticker", "NEG"}, {"buy", 10.0}, {"stop", -1}}}))) != "");
  CHECK(validate_trade_plan(plan(J::array({J{{"ticker", "STR"}, {"buy", "10"}}}))) != "");
  CHECK(validate_trade_plan(J{{"schema", "trade_plan/1"}, {"cancel", "ABC"}}) != "");
  CHECK(validate_trade_plan(J{{"schema", "trade_plan/1"}, {"entries", nullptr}, {"side", "both"}}) == "");
  // one bad entry rejects the whole plan: the good one is not placed either
  Desk d(ai_core(), "ai_bad");
  d.last("GOOD", 10.00);
  AiTraderStrategy st = strategy();
  StrategyContext ctx = d.ctx();
  st.apply(ctx, plan(J::array({J{{"ticker", "GOOD"}, {"buy", 10.00}, {"stop", 9.50}, {"target", 11.00}},
                               J{{"ticker", "BAD"}, {"buy", 10.00}, {"shares", "lots"}}})));
  CHECK(d.entries().empty());
  CHECK_EQ(d.count("rejected"), 1);
  bool logged = false;
  for(const J &r : d.decisions())
    if(r.value("result", "") == "rejected") logged = r.value("why", "").find("entries[1] BAD: shares") != std::string::npos;
  CHECK(logged);
}

namespace {
// Counts its calls; each costs `cost` (no AI is called)
class CostModel : public AiModel {
public:
  explicit CostModel(double cost) : cost_(cost) {}
  ModelReply decide(const std::string &, const J &, const std::string &, Ts) override {
    calls++;
    ModelReply r;
    r.ok = true;
    r.fresh = true;
    r.cost_usd = cost_;
    r.decision = J{{"schema", "trade_plan/1"}, {"entries", J::array()}};
    return r;
  }
  int calls = 0;

private:
  double cost_;
};
}  // namespace

TEST(ai_cost_cap_stops_the_calls) {
  CoreConfig c = ai_core();
  c.ai.every_min = 1;
  c.ai.max_cost_usd_per_day = 2.5;
  Desk d(c, "ai_cap");
  auto m = std::make_unique<CostModel>(1.0);
  CostModel *cm = m.get();
  AiTraderStrategy st(std::move(m), "", "");
  for(int i = 0; i < 10; i++) {
    StrategyContext ctx = d.ctx(10, i);
    st.on_minute(ctx);
  }
  CHECK_EQ(cm->calls, 3);   // 0 -> 1 -> 2 -> 3 (3 >= 2.5: no more calls)
  CHECK_EQ(st.cost_today(), 3.0);
  CHECK_EQ(d.count("stopped"), 1);   // logged once
}

TEST(ai_context_tells_the_own_risk_in_virtual_and_the_limits_in_paper) {
  Desk d(ai_core(), "ai_ctx");
  AiTraderStrategy st = strategy();
  StrategyContext ctx = d.ctx();
  J c = st.context(ctx);
  CHECK(c["risk"]["mode"] == "own");
  CHECK(!c.contains("limits"));
  CHECK(c["risk"]["buying_power"] == 25000.0);
  CoreConfig p = ai_core();
  p.run_mode = RunMode::Paper;
  Desk dp(p, "ai_ctx_p");
  StrategyContext pc = dp.ctx();
  J cp = st.context(pc);
  CHECK(cp["risk"]["mode"] == "rules");
  CHECK(cp.contains("limits"));
}

TEST(ai_reenters_a_ticker_after_its_position_closed) {
  Desk d(ai_core(), "ai_reenter");
  d.last("RE", 10.00);
  AiTraderStrategy st = strategy();
  StrategyContext ctx = d.ctx();
  st.apply(ctx, plan(J::array({J{{"ticker", "RE"}, {"buy", 10.00}, {"stop", 9.50}, {"target", 11.00}, {"shares", 10}}})));
  for(const Fill &f : d.session.on_bar("RE", Bar{scen::at(10, 0), px(10), px(10), px(10), px(10), 1000})) st.on_fill(ctx, f);
  // a second plan while held: one position per ticker
  st.apply(ctx, plan(J::array({J{{"ticker", "RE"}, {"buy", 10.10}, {"stop", 9.50}, {"target", 11.00}, {"shares", 10}}})));
  CHECK_EQ(d.count("refused"), 1);
  for(const Fill &f : d.session.on_bar("RE", Bar{scen::at(10, 1), px(9.6), px(9.6), px(9.4), px(9.45), 1000})) st.on_fill(ctx, f);
  CHECK_EQ(d.session.held("RE"), Qty(0));   // stopped out
  st.apply(ctx, plan(J::array({J{{"ticker", "RE"}, {"buy", 9.50}, {"stop", 9.20}, {"target", 10.00}, {"shares", 10}}})));
  CHECK_EQ(d.count("placed"), 2);
}

// ---------------- Part 2: the AI core's own memory (A23) ----------------

namespace {

// A memory folder under a scratch data root
std::unique_ptr<AiMemory> mem_of(const std::string &prod_root, const std::string &core, int notes_kb = 16, int setups_kb = 16,
                                 bool ro = false) {
  MemoryCaps c;
  c.max_notes_bytes = notes_kb * 1024L;
  c.max_setups_bytes = setups_kb * 1024L;
  return open_ai_memory(prod_root, core, c, ro);
}

// decide: counts calls, costs `cost`; review: writes `notes` (and setups) to the staging folder at `review_cost`
class MemModel : public AiModel {
public:
  ModelReply decide(const std::string &, const J &ctx, const std::string &, Ts) override {
    calls++;
    last_context = ctx;
    ModelReply r;
    r.ok = r.fresh = true;
    r.cost_usd = cost;
    r.decision = J{{"schema", "trade_plan/1"}, {"entries", J::array()}};
    return r;
  }
  ModelReply review(const std::string &, const J &ctx, const std::string &staging, Ts) override {
    reviews++;
    last_review = ctx;
    atomic_write(staging + "/notes.md", notes);
    if(!setups.empty()) atomic_write(staging + "/setups.json", setups);
    ModelReply r;
    r.ok = true;
    r.cost_usd = review_cost;
    return r;
  }
  bool can_review() const override { return true; }
  int calls = 0, reviews = 0;
  double cost = 0, review_cost = 0;
  std::string notes = "# lessons\n- inverse ETFs worked in a correction tape\n", setups;
  J last_context, last_review;
};

CoreConfig mem_core(const std::string &name = "ai_trader") {
  CoreConfig c = ai_core();
  c.name = name;
  return c;
}

}  // namespace

TEST(ai_memory_notes_are_read_into_the_context) {
  std::string prod_root = osa_test::scratch("am_ctx");
  auto m = mem_of(prod_root, "ai_trader");
  std::string id, why;
  CHECK(m->write_notes_version("2026-12-10", "- buy the dip only over VWAP\n", R"({"avoid": ["sub 2 dollar movers"]})", "manual",
                               scen::at(17, 0), id, &why));
  CHECK_EQ(id, std::string("2026-12-10_1"));
  Desk d(mem_core(), "am_ctx_desk");
  auto model = std::make_unique<MemModel>();
  MemModel *mm = model.get();
  AiTraderStrategy st(std::move(model), "", "");
  st.set_memory(std::move(m), {}, "review");
  StrategyContext ctx = d.ctx();
  J c = st.context(ctx);
  CHECK(c["memory"]["notes"] == "- buy the dip only over VWAP\n");
  CHECK(c["memory"]["setups"]["avoid"][0] == "sub 2 dollar movers");
  CHECK(c["memory"]["version"] == "2026-12-10_1");
  CHECK(c["memory"]["files"]["notes"].get<std::string>() == prod_root + "/cores/ai_trader/memory/notes.md");
  CHECK(!c.contains("shared_memory"));
  // the model may read the memory folder (its own only)
  CHECK(mm->read_paths() == std::vector<std::string>{prod_root + "/cores/ai_trader/memory"});
}

TEST(ai_memory_records_the_cores_own_trades) {
  std::string prod_root = osa_test::scratch("am_trades");
  Desk d(mem_core(), "am_trades_desk");
  d.last("WIN", 10.00);
  AiTraderStrategy st(std::make_unique<MemModel>(), "", "");
  st.set_memory(mem_of(prod_root, "ai_trader"), {}, "");
  StrategyContext ctx = d.ctx();
  st.apply(ctx, plan(J::array({J{{"ticker", "WIN"}, {"buy", 10.00}, {"stop", 9.50}, {"target", 11.00}, {"shares", 100},
                                 {"reason", "[vwap reclaim] holds VWAP"}}})));
  for(const Fill &f : d.session.on_bar("WIN", Bar{scen::at(10, 0), px(10), px(10), px(10), px(10), 1000})) st.on_fill(ctx, f);
  StrategyContext c2 = d.ctx(10, 5);
  for(const Fill &f : d.session.on_bar("WIN", Bar{scen::at(10, 4), px(10.5), px(11.2), px(10.5), px(11), 1000})) st.on_fill(c2, f);
  std::vector<TradeRecord> t = st.memory()->trades();
  CHECK_EQ(t.size(), size_t(1));
  CHECK_EQ(t[0].setup, std::string("vwap reclaim"));
  CHECK_EQ(t[0].core, std::string("ai_trader"));
  CHECK_EQ(t[0].pnl, 100.0);
  CHECK(std::abs(t[0].r_mult - 2.0) < 1e-9);   // +1.00 a share over a 0.50 risk
  // a record of another core is refused (the store is the core's own)
  TradeRecord other = t[0];
  other.core = "someone_else";
  std::string why;
  CHECK(!st.memory()->add_trade(other, &why));
}

// A short's trade record says "short", with its R over the risk above the sale (before 12/25 an AI short was kept as a
// long with a negative risk, so no R; those records stay as they were kept)
TEST(ai_memory_records_a_short_as_a_short) {
  std::string prod_root = osa_test::scratch("am_short");
  CoreConfig c = mem_core();
  c.trade.allow_short = true;
  Desk d(c, "am_short_desk");
  d.last("SHO", 10.00);
  AiTraderStrategy st(std::make_unique<MemModel>(), "", "");
  st.set_memory(mem_of(prod_root, "ai_trader"), {}, "");
  StrategyContext ctx = d.ctx();
  st.apply(ctx, plan(J::array({J{{"ticker", "SHO"}, {"side", "short"}, {"buy", 10.00}, {"stop", 10.50}, {"target", 9.00},
                                 {"shares", 100}, {"reason", "[fade] fails at VWAP"}}})));
  for(const Fill &f : d.session.on_bar("SHO", Bar{scen::at(10, 0), px(10), px(10), px(10), px(10), 1000})) st.on_fill(ctx, f);
  CHECK_EQ(d.session.held_short("SHO"), Qty(100));
  StrategyContext c2 = d.ctx(10, 5);
  for(const Fill &f : d.session.on_bar("SHO", Bar{scen::at(10, 4), px(9.5), px(9.5), px(8.8), px(9), 1000})) st.on_fill(c2, f);
  std::vector<TradeRecord> t = st.memory()->trades();
  CHECK_EQ(t.size(), size_t(1));
  if(t.empty()) return;
  CHECK_EQ(t[0].side, std::string("short"));
  CHECK_EQ(t[0].pnl, 100.0);
  CHECK(std::abs(t[0].r_mult - 2.0) < 1e-9);   // +1.00 a share over a 0.50 risk above the sale
}

TEST(ai_memory_daily_review_writes_a_new_dated_version) {
  std::string prod_root = osa_test::scratch("am_review");
  Desk d(mem_core(), "am_review_desk");
  d.last("ABC", 10.00);
  auto model = std::make_unique<StubModel>(J{{"schema", "trade_plan/1"}, {"entries", J::array()}});
  StubModel *sm = model.get();
  sm->set_review("# lessons\n- one\n", R"({"setups": [{"name": "vwap reclaim", "status": "use"}]})", 0.75);
  AiTraderStrategy st(std::move(model), "", "");
  st.set_memory(mem_of(prod_root, "ai_trader"), {}, "the review prompt");
  StrategyContext ctx = d.ctx();
  st.apply(ctx, plan(J::array({J{{"ticker", "ABC"}, {"buy", 9.00}, {"shares", 10}}})));   // a proposal today
  StrategyContext before = d.ctx(16, 29);
  st.on_minute(before);
  CHECK_EQ(sm->reviews, 0);   // not before review_at (16:30)
  StrategyContext at = d.ctx(16, 30);
  st.on_minute(at);
  CHECK_EQ(sm->reviews, 1);
  AiMemory *m = st.memory();
  CHECK_EQ(m->current_version(), std::string("2026-12-11_1"));
  CHECK_EQ(m->notes(), std::string("# lessons\n- one\n"));
  CHECK(m->setups()["setups"][0]["status"] == "use");
  CHECK(std::filesystem::exists(prod_root + "/cores/ai_trader/memory/notes/2026-12-11_1.md"));
  CHECK(std::filesystem::exists(prod_root + "/cores/ai_trader/memory/setups/2026-12-11_1.json"));
  CHECK_EQ(st.cost_today(), 0.75);
  CHECK(sm->last_review_context["staging"]["notes"].get<std::string>() == prod_root + "/cores/ai_trader/memory/staging/notes.md");
  CHECK(sm->last_review_context["results"]["entries_proposed_today"] == 1);
  StrategyContext later = d.ctx(17, 0);
  st.on_minute(later);
  CHECK_EQ(sm->reviews, 1);   // once a day
  // a restart the same day: the review is not run again, its cost counts again
  auto model2 = std::make_unique<StubModel>(J{{"schema", "trade_plan/1"}, {"entries", J::array()}});
  StubModel *sm2 = model2.get();
  sm2->set_review("# other\n", "", 0.5);
  AiTraderStrategy again(std::move(model2), "", "");
  again.set_memory(mem_of(prod_root, "ai_trader"), {}, "the review prompt");
  StrategyContext a2 = d.ctx(16, 31);
  again.on_minute(a2);
  CHECK_EQ(sm2->reviews, 0);
  CHECK_EQ(again.cost_today(), 0.75);
  CHECK_EQ(again.memory()->current_version(), std::string("2026-12-11_1"));
  int logged = 0;
  for(const J &r : d.decisions())
    if(r.value("action", "") == "memory_review" && r.value("result", "") == "saved") logged++;
  CHECK_EQ(logged, 1);
}

TEST(ai_memory_over_the_size_cap_keeps_the_previous_version) {
  std::string prod_root = osa_test::scratch("am_cap");
  CoreConfig c = mem_core();
  c.ai.max_notes_kb = 1;
  Desk d(c, "am_cap_desk");
  auto m = mem_of(prod_root, "ai_trader", 1, 1);
  std::string id, why;
  CHECK(m->write_notes_version("2026-12-10", "- short and good\n", "", "manual", scen::at(17, 0), id, &why));
  auto model = std::make_unique<MemModel>();
  MemModel *mm = model.get();
  mm->notes = std::string(2000, 'x');   // 2,000 bytes > 1 KB
  AiTraderStrategy st(std::move(model), "", "");
  st.set_memory(std::move(m), {}, "");
  d.last("ABC", 10.00);
  StrategyContext ctx = d.ctx();
  st.apply(ctx, plan(J::array({J{{"ticker", "ABC"}, {"buy", 9.00}, {"shares", 10}}})));
  StrategyContext at = d.ctx(16, 30);
  st.on_minute(at);
  CHECK_EQ(mm->reviews, 1);
  CHECK_EQ(st.memory()->current_version(), std::string("2026-12-10_1"));
  CHECK_EQ(st.memory()->notes(), std::string("- short and good\n"));
  CHECK_EQ(st.memory()->versions().size(), size_t(1));
  J last = st.memory()->reviews().back();
  CHECK(last["result"] == "refused");
  CHECK(last["why"].get<std::string>().find("over max_notes_kb") != std::string::npos);
  // setups that are not JSON are refused the same way
  CHECK(!st.memory()->write_notes_version("2026-12-11", "- ok\n", "{not json", "manual", scen::at(17, 0), id, &why));
  CHECK(why.find("not valid JSON") != std::string::npos);
  CHECK_EQ(st.memory()->current_version(), std::string("2026-12-10_1"));
  // the review is told when the notes are near the cap (80% or more): the prompt asks it to summarize
  auto m2 = mem_of(prod_root, "near", 1, 1);
  CHECK(m2->write_notes_version("2026-12-10", std::string(900, 'y'), "", "manual", scen::at(17, 0), id, &why));
  Desk d2(mem_core("near"), "am_cap_near");
  auto model2 = std::make_unique<MemModel>();
  MemModel *m2p = model2.get();
  AiTraderStrategy s2(std::move(model2), "", "");
  s2.set_memory(std::move(m2), {}, "");
  d2.last("ABC", 10.00);
  StrategyContext c2 = d2.ctx();
  s2.apply(c2, plan(J::array({J{{"ticker", "ABC"}, {"buy", 9.00}, {"shares", 10}}})));
  StrategyContext r2 = d2.ctx(16, 30);
  s2.review(r2);
  CHECK(m2p->last_review["caps"]["notes_full"] == true);
  CHECK(m2p->last_review["caps"]["setups_full"] == false);
}

TEST(ai_memory_rollback_saves_an_old_version_as_the_newest) {
  std::string prod_root = osa_test::scratch("am_rollback");
  auto m = mem_of(prod_root, "ai_trader");
  std::string id, why;
  CHECK(m->write_notes_version("2026-12-10", "v1\n", R"({"a": 1})", "review", scen::at(16, 30), id, &why));
  CHECK(m->write_notes_version("2026-12-11", "osa_prod\n", "", "review", scen::at(16, 30), id, &why));
  CHECK(m->write_notes_version("2026-12-11", "v3\n", R"([1, 2])", "review", scen::at(16, 40), id, &why));
  CHECK_EQ(id, std::string("2026-12-11_2"));
  CHECK(m->setups().is_array());
  CHECK(m->rollback("2026-12-10_1", scen::at(18, 0), &why));
  std::vector<MemoryVersion> v = m->versions();
  CHECK_EQ(v.size(), size_t(4));   // every version kept
  CHECK_EQ(v.back().id, std::string("2026-12-11_3"));
  CHECK_EQ(v.back().source, std::string("rollback"));
  CHECK_EQ(v.back().note, std::string("rollback of 2026-12-10_1"));
  CHECK_EQ(m->current_version(), std::string("2026-12-11_3"));
  CHECK_EQ(m->notes(), std::string("v1\n"));
  CHECK(m->setups()["a"] == 1);
  CHECK(!m->rollback("2026-01-01_1", scen::at(18, 0), &why));
  CHECK(why.find("no version") != std::string::npos);
}

TEST(ai_memory_is_isolated_unless_shared) {
  std::string prod_root = osa_test::scratch("am_iso");
  std::string id, why;
  {
    auto a = mem_of(prod_root, "core_a");
    CHECK(a->write_notes_version("2026-12-10", "A's secret lesson\n", "", "review", scen::at(16, 30), id, &why));
  }
  // core B without memory_share_from: only its own (empty) memory; it may read only its own folder
  Desk d(mem_core("core_b"), "am_iso_desk");
  auto mb = std::make_unique<MemModel>();
  MemModel *pb = mb.get();
  AiTraderStrategy b(std::move(mb), "", "");
  b.set_memory(mem_of(prod_root, "core_b"), {}, "");
  StrategyContext ctx = d.ctx();
  J c = b.context(ctx);
  CHECK(c["memory"]["notes"] == "");
  CHECK(!c.contains("shared_memory"));
  CHECK(c.dump().find("A's secret lesson") == std::string::npos);
  CHECK(pb->read_paths() == std::vector<std::string>{prod_root + "/cores/core_b/memory"});
  // shared (ai.memory_share_from ["core_a"]): A's notes, read only
  auto ms = std::make_unique<MemModel>();
  MemModel *ps = ms.get();
  AiTraderStrategy bs(std::move(ms), "", "");
  std::vector<std::unique_ptr<AiMemory>> shared;
  shared.push_back(mem_of(prod_root, "core_a", 16, 16, true));
  bs.set_memory(mem_of(prod_root, "core_b"), std::move(shared), "");
  J cs = bs.context(ctx);
  CHECK(cs["shared_memory"][0]["core"] == "core_a");
  CHECK(cs["shared_memory"][0]["notes"] == "A's secret lesson\n");
  CHECK(cs["shared_memory"][0]["recent_trades"].empty());   // notes and setups only, not its trade list
  CHECK(ps->read_paths() == (std::vector<std::string>{prod_root + "/cores/core_b/memory", prod_root + "/cores/core_a/memory"}));
  auto ro = mem_of(prod_root, "core_a", 16, 16, true);
  CHECK(!ro->write_notes_version("2026-12-11", "B writes into A\n", "", "review", scen::at(16, 30), id, &why));
  CHECK_EQ(ro->notes(), std::string("A's secret lesson\n"));
  // the loader: a core may not share from itself; review_at must be after the close
  J j = J{{"name", "core_b"}, {"model", "ai_trader"}, {"ai", {{"memory_share_from", J::array({"core_b"})}}}};
  CoreConfig cfg;
  std::vector<std::string> errs;
  CHECK(!load_core_config(j, cfg, errs));
  j = J{{"name", "core_b"}, {"model", "ai_trader"}, {"ai", {{"review_at", "15:00"}}}};
  errs.clear();
  CHECK(!load_core_config(j, cfg, errs));
  j = J{{"name", "core_b"}, {"model", "ai_trader"}, {"ai", {{"memory_share_from", J::array({"core_a"})}, {"review_at", "16:45"}}}};
  errs.clear();
  CHECK(load_core_config(j, cfg, errs));
  CHECK(cfg.ai.memory_share_from == std::vector<std::string>{"core_a"});
}

TEST(ai_memory_review_runs_every_trading_day_with_the_days_decisions) {
  // A29: a day with no trade and no entry proposed is reviewed too; its context has the day's decisions (here a
  // rejected plan) and the entries the risk gate refused
  std::string prod_root = osa_test::scratch("am_every");
  Desk d(mem_core(), "am_every_desk");
  auto model = std::make_unique<MemModel>();
  MemModel *mm = model.get();
  AiTraderStrategy st(std::move(model), "", "");
  st.set_memory(mem_of(prod_root, "ai_trader"), {}, "");
  StrategyContext ctx = d.ctx();
  st.apply(ctx, J{{"schema", "trade_plan/2"}});   // malformed: rejected (not a proposal)
  OrderIntent o;
  o.symbol = "GATE";
  o.side = Side::Buy;
  o.type = OrderType::Limit;
  o.limit = px(5.00);
  o.qty = 0;
  o.purpose = Purpose::Entry;
  CHECK(!d.session.submit(o, scen::at(10, 5)).ok);   // the risk gate refuses it (journaled)
  StrategyContext at = d.ctx(16, 30);
  st.on_minute(at);
  CHECK_EQ(mm->reviews, 1);
  const J &today = mm->last_review["today"];
  CHECK_EQ(today["decisions_total"].get<long>(), 1L);
  CHECK(today["decisions"][0]["result"] == "rejected");
  CHECK_EQ(today["decision_counts"]["rejected"].get<int>(), 1);
  CHECK_EQ(today["refused_total"].get<long>(), 1L);
  CHECK(today["refused_entries"][0]["symbol"] == "GATE");
  CHECK(mm->last_review["results"]["entries_proposed_today"] == 0);
  CHECK(st.memory()->reviews().back()["result"] == "saved");
  // a day with nothing at all: reviewed as well (an empty day), once
  std::string v3 = osa_test::scratch("am_every_empty");
  Desk e(mem_core(), "am_every_empty_desk");
  auto m2 = std::make_unique<MemModel>();
  MemModel *p2 = m2.get();
  AiTraderStrategy s2(std::move(m2), "", "");
  s2.set_memory(mem_of(v3, "ai_trader"), {}, "");
  for(int m = 30; m < 35; m++) {
    StrategyContext x = e.ctx(16, m);
    s2.on_minute(x);
  }
  CHECK_EQ(p2->reviews, 1);
  CHECK(p2->last_review["today"]["decisions"].empty());
  CHECK(p2->last_review["today"]["refused_entries"].empty());
}

// A281 (H19): the review is told what the core bought and still holds: it was given closed trades only, so a buy held
// overnight read as "never filled" (12/22: a saved note that ASTS never filled)
TEST(a281_the_review_sees_the_days_fills_and_what_is_held) {
  std::string prod_root = osa_test::scratch("am_a281");
  Desk d(mem_core(), "am_a281_desk");
  d.last("ASTS", 10.00);
  auto model = std::make_unique<MemModel>();
  MemModel *mm = model.get();
  AiTraderStrategy st(std::move(model), "", "");
  st.set_memory(mem_of(prod_root, "ai_trader"), {}, "");
  StrategyContext ctx = d.ctx();
  st.apply(ctx, plan(J::array({J{{"ticker", "ASTS"}, {"buy", 10.00}, {"stop", 9.50}, {"t1", 11.00}, {"shares", 10}}})));
  for(const Fill &f : d.session.on_bar("ASTS", Bar{scen::at(10, 0), px(10), px(10.1), px(9.9), px(10), 1000})) st.on_fill(ctx, f);
  CHECK_EQ(d.session.held("ASTS"), (Qty)10);
  StrategyContext at = d.ctx(16, 30);
  st.on_minute(at);
  CHECK_EQ(mm->reviews, 1);
  const J &res = mm->last_review["results"];
  CHECK(res["trades_today"].empty());   // nothing closed
  CHECK_EQ(res["fills_today_total"].get<long>(), 1L);
  CHECK(res["fills_today"][0]["symbol"] == "ASTS" && res["fills_today"][0]["side"] == "BUY");
  CHECK_EQ(res["holding_now"].size(), (size_t)1);
  CHECK(res["holding_now"][0]["symbol"] == "ASTS" && res["holding_now"][0]["qty"] == 10 && res["holding_now"][0]["side"] == "long");
  CHECK_EQ(res["holding_now"][0]["avg"].get<double>(), 10.0);
}

TEST(ai_memory_seed_from_old_osa_stays_within_the_caps) {
  // A29: build_old_osa_seed reads a scratch the old OSA root only: the playbook, valid setups, and the newest lessons
  // of the core until the notes reach 3/4 of max_notes_kb; another core's lessons and bad setups are left out
  std::string osa = osa_test::scratch("seed_osa");
  std::string ag = osa + "/cores/old_ai/agent";
  std::filesystem::create_directories(ag);
  std::filesystem::create_directories(osa + "/var/osa_agent_learning");
  atomic_write(ag + "/playbook.md", "MISSION: test\n");
  atomic_write(ag + "/setups.json", R"({"setups": [{"name": "gap hold", "status": "use"}]})");
  std::string lines;
  for(int i = 0; i < 50; i++)
    lines += J{{"time", "2026-12-14T10:" + std::string(i < 10 ? "0" : "") + std::to_string(i) + ":00"}, {"core", i % 5 ? "old_ai" : "x"},
               {"kind", "lesson"}, {"ticker", "T" + std::to_string(i)}, {"text", "lesson number " + std::to_string(i) + std::string(40, '.')}}.dump() + "\n";
  atomic_write(osa + "/var/osa_agent_learning/lessons.jsonl", lines);
  MemoryCaps caps;
  caps.max_notes_bytes = 1024;
  MemorySeed s = build_old_osa_seed(osa, "old_ai", caps, "2026-12-14");
  CHECK(s.why.empty());
  CHECK_EQ(s.lessons_found, 40);
  CHECK(s.lessons_used > 0 && s.lessons_used < 40);
  CHECK(static_cast<long>(s.notes.size()) <= caps.max_notes_bytes * 3 / 4);
  CHECK(s.notes.find("MISSION: test") != std::string::npos);
  CHECK(s.notes.find("T49: lesson number 49") != std::string::npos);   // the newest first
  CHECK(s.notes.find("T45:") == std::string::npos);                    // another core's
  CHECK(J::parse(s.setups_text)["setups"][0]["name"] == "gap hold");
  // the current notes are kept first; bad setups are left out
  atomic_write(ag + "/setups.json", "[not json");
  MemorySeed t = build_old_osa_seed(osa, "old_ai", caps, "2026-12-14", "# my own lesson\n");
  CHECK(t.notes.rfind("# my own lesson\n", 0) == 0);
  CHECK(t.setups_text.empty());
  // seeded already: the same sections in the current notes give the current notes back (nothing new)
  MemorySeed again = build_old_osa_seed(osa, "old_ai", caps, "2026-12-15", t.notes);
  CHECK(again.notes == t.notes);
  // it saves as a version of its own source
  std::string prod_root = osa_test::scratch("seed_prod_root");
  auto m = mem_of(prod_root, "ai_trader");
  std::string id, why;
  CHECK(m->write_notes_version("2026-12-14", s.notes, s.setups_text, "old_osa seed", scen::at(20, 0), id, &why));
  CHECK(m->versions().back().source == "old_osa seed");
  // nothing there: nothing to import
  MemorySeed n = build_old_osa_seed(osa, "no_core", caps, "2026-12-14");
  CHECK(n.notes.empty() && !n.why.empty());
}

TEST(ai_memory_review_cost_counts_against_the_cap) {
  std::string prod_root = osa_test::scratch("am_cost");
  CoreConfig c = mem_core();
  c.ai.every_min_ext = 1;
  c.ai.max_cost_usd_per_day = 2.0;
  Desk d(c, "am_cost_desk");
  auto model = std::make_unique<MemModel>();
  MemModel *mm = model.get();
  mm->cost = 0.5;
  mm->review_cost = 1.75;
  AiTraderStrategy st(std::move(model), "", "");
  st.set_memory(mem_of(prod_root, "ai_trader"), {}, "");
  d.last("ABC", 10.00);
  StrategyContext ctx = d.ctx();
  st.apply(ctx, plan(J::array({J{{"ticker", "ABC"}, {"buy", 9.00}, {"shares", 10}}})));
  StrategyContext a = d.ctx(16, 29);
  st.on_minute(a);   // one decision call: 0.5
  CHECK_EQ(mm->calls, 1);
  StrategyContext b = d.ctx(16, 30);
  st.on_minute(b);   // the review (1.75): 2.25 >= the 2.0 cap; no decision call after it
  CHECK_EQ(mm->reviews, 1);
  CHECK_EQ(st.cost_today(), 2.25);
  for(int m = 31; m < 40; m++) {
    StrategyContext x = d.ctx(16, m);
    st.on_minute(x);
  }
  CHECK_EQ(mm->calls, 1);
  // with the cap already reached the review itself is skipped
  std::string v3 = osa_test::scratch("am_cost2");
  CoreConfig c2 = mem_core();
  c2.ai.max_cost_usd_per_day = 0.4;
  Desk d2(c2, "am_cost2_desk");
  auto m2 = std::make_unique<MemModel>();
  MemModel *p2 = m2.get();
  p2->cost = 0.5;
  AiTraderStrategy s2(std::move(m2), "", "");
  s2.set_memory(mem_of(v3, "ai_trader"), {}, "");
  StrategyContext e = d2.ctx(16, 29);
  s2.on_minute(e);   // 0.5 >= 0.4
  StrategyContext f = d2.ctx(16, 30);
  s2.on_minute(f);
  CHECK_EQ(p2->reviews, 0);
  CHECK(s2.memory()->reviews().back()["why"] == "max_cost_usd_per_day reached");
}

// ---------------- The api backend (api_model.h, core ai_alt: shipped disabled; CHANGELOG A85) ----------------
// No test sends a request or reads a key: CountPost / CountKey stand in for the HTTPS post and the key store and
// count every use.
namespace {

class CountPost : public AiPost {
public:
  Reply post(const std::string &url, const std::vector<std::string> &headers, const std::string &body, int) override {
    calls++;
    last_url = url;
    last_headers = headers;
    last_body = body;
    Reply r;
    if(!statuses.empty()) {
      r.status = statuses.front();
      statuses.erase(statuses.begin());
    } else {
      r.status = 200;
    }
    r.body = r.status == 200 ? answer : R"({"error": {"code": 403, "message": "denied"}})";
    return r;
  }
  int calls = 0;
  std::vector<int> statuses;   // the next answers' HTTP status (then 200)
  std::string answer, last_url, last_body;
  std::vector<std::string> last_headers;
};

class CountKey : public AiKey {
public:
  bool get(std::string &out, std::string &) override {
    reads++;
    out = "TESTKEY-not-a-real-one";
    return true;
  }
  int reads = 0;
};

// an answer in the neutral example format (api_model.h) whose text is `text`, with token counts
std::string api_answer(const std::string &text, long tin = 1000, long tout = 200) {
  J usage = J::object();
  usage["input_tokens"] = tin;
  usage["output_tokens"] = tout;
  J a = J::object();
  a["output"] = text;
  a["usage"] = usage;
  return a.dump();
}

struct ApiRig {
  std::shared_ptr<CountPost> post = std::make_shared<CountPost>();
  std::shared_ptr<CountKey> key = std::make_shared<CountKey>();
  std::vector<int> slept;
  ApiDeps deps(std::function<std::string()> blocked = nullptr) {
    ApiDeps d;
    d.post = post;
    d.key = key;
    d.blocked = std::move(blocked);
    d.sleep = [this](int s) { slept.push_back(s); };
    return d;
  }
};

// the repo's core, switched on in code (the file keeps it off)
CoreConfig alt_on() {
  CoreConfig c = scen::core("ai_alt");
  c.enabled = true;
  return c;
}

}  // namespace

TEST(api_core_file_loads_disabled_and_off_the_registry) {
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(load_core_file(std::string(OSA_BUILD_REPO) + "/cores/ai_alt/core.json", c, e));
  CHECK(e.empty());
  CHECK_EQ(c.name, std::string("ai_alt"));
  CHECK(!c.enabled);
  CHECK(c.model == ModelType::AiTrader);
  CHECK(c.ai.backend == AiBackend::Api);
  CHECK(c.run_mode == RunMode::Virtual);
  CHECK_EQ(c.osa_core, std::string("ai_alt_trader"));   // baselines, ledgers and the archive's keep rule see it
  CHECK_EQ(c.ai.max_cost_usd_per_day, 3.0);
  CHECK(c.ai.price_in_usd_per_mtok > 0 && c.ai.price_out_usd_per_mtok > 0);
  CHECK(c.ai.memory);   // its own learning store
  CHECK(gate_mode(c) == GateMode::AiVirtualFree);   // the same AI-core rules as ai_trader (D18) once it runs
  // not the production core, and the core host does not run it
  std::string root = osa_test::scratch("api_host");   // the repo's core and registry, in a scratch root
  fs::create_directories(root + "/cores/ai_alt");
  fs::copy_file(std::string(OSA_BUILD_REPO) + "/cores/ai_alt/core.json", root + "/cores/ai_alt/core.json");
  fs::copy_file(std::string(OSA_BUILD_REPO) + "/cores/registry.json", root + "/cores/registry.json");
  CoreHost host(root, false);
  host.begin_cycle(scen::at(10, 0));
  CHECK(host.production() != "ai_alt");
  const CoreState *st = host.core("ai_alt");
  CHECK(st != nullptr && st->good && !st->cfg.enabled);
  auto run = host.running();
  CHECK(std::find(run.begin(), run.end(), std::string("ai_alt")) == run.end());
}

TEST(api_disabled_core_makes_no_call_and_reads_no_key) {
  CoreConfig c = scen::core("ai_alt");   // enabled false, as shipped
  ApiRig g;
  g.post->answer = api_answer(R"({"schema": "trade_plan/1", "entries": []})");
  ApiDeps deps = g.deps();
  auto m = make_model(c, {}, &deps);
  Desk d(c, "api_off");
  AiTraderStrategy st(std::move(m), "", "");
  for(int i = 0; i < 5; i++) {
    StrategyContext ctx = d.ctx(9, 50 + i);
    st.on_minute(ctx);
  }
  ModelReply r = ApiModel(c.ai, c.enabled, g.deps()).review("", J::object(), osa_test::scratch("api_off_stage"), scen::at(16, 30));
  CHECK(!r.ok);
  CHECK(r.error.find("disabled") != std::string::npos);
  CHECK_EQ(g.post->calls, 0);
  CHECK_EQ(g.key->reads, 0);
  // a replay or a test without a transport: no call either (and no key object to read)
  CoreConfig on = alt_on();
  ModelReply n = make_model(on, {})->decide("", J::object(), "", scen::at(10, 0));
  CHECK(!n.ok && n.error.find("no AI API transport") != std::string::npos);
}

TEST(api_kill_switch_makes_no_call_and_reads_no_key) {
  std::string prod_root = osa_test::scratch("api_halt");
  std::string err;
  CHECK(set_halt(prod_root, "test stop", scen::at(9, 0), err));
  ApiRig g;
  g.post->answer = api_answer(R"({"schema": "trade_plan/1", "entries": []})");
  CoreConfig c = alt_on();
  c.ai.every_min = 1;
  ApiModel *gm = nullptr;
  auto m = std::make_unique<ApiModel>(c.ai, true, g.deps(ai_halt_gate(prod_root)));   // the manager's gate (api_live.h)
  gm = m.get();
  Desk d(c, "api_halt_desk");
  AiTraderStrategy st(std::move(m), "", "");
  for(int i = 0; i < 3; i++) {
    StrategyContext ctx = d.ctx(10, i);
    st.on_minute(ctx);
  }
  CHECK_EQ(g.post->calls, 0);
  CHECK_EQ(g.key->reads, 0);
  CHECK_EQ(gm->calls(), 0);
  bool said = false;
  for(const J &r : d.decisions())
    if(r.value("result", "") == "error" && r.value("why", "").find("kill switch on (HALT since") == 0 &&
       r.value("why", "").find("test stop): no AI API call") != std::string::npos)
      said = true;
  CHECK(said);
  // resumed: the next cycle calls (one key read per call)
  CHECK(clear_halt(prod_root, "RESUME", scen::at(10, 5), err));
  StrategyContext ctx = d.ctx(10, 6);
  st.on_minute(ctx);
  CHECK_EQ(g.post->calls, 1);
  CHECK_EQ(g.key->reads, 1);
}

// A87: the live (CLI) backend makes no AI call under HALT either (its entries were held already). A fake AI CLI
// (OSA_AI_CLI) leaves a mark each time it is started: none while HALT is on, one after the resume. (The fake writes no
// decision, so that call ends in an error; nothing real is called.)
TEST(cli_kill_switch_makes_no_call) {
  std::string prod_root = osa_test::scratch("cli_halt");
  std::string bin = osa_test::scratch("cli_halt_bin"), mark = bin + "/started";
  atomic_write(bin + "/ai_cli", "#!/bin/sh\necho started >> \"" + mark + "\"\nexit 0\n");
  fs::permissions(bin + "/ai_cli", fs::perms::owner_all);
  const char *old_cli = std::getenv("OSA_AI_CLI");
  std::string old = old_cli ? old_cli : "";
  ::setenv("OSA_AI_CLI", (bin + "/ai_cli").c_str(), 1);
  std::string err;
  CHECK(set_halt(prod_root, "test stop", scen::at(9, 0), err));
  CoreConfig c = scen::core("ai_trader");
  c.ai.backend = AiBackend::Live;
  c.ai.every_min = 1;
  c.ai.timeout_sec = 10;
  Desk d(c, "cli_halt_desk");
  std::string folder = osa_test::scratch("cli_halt_ai");
  AiTraderStrategy st(make_model(c, {}, nullptr, ai_halt_gate(prod_root)), "", folder);   // as the manager makes it
  for(int i = 0; i < 3; i++) {
    StrategyContext ctx = d.ctx(10, i);
    st.on_minute(ctx);
  }
  CHECK(!fs::exists(mark));
  CHECK(fs::is_empty(folder));   // not even a context file
  int said = 0;
  for(const J &r : d.decisions())
    if(r.value("result", "") == "error" && r.value("why", "").find("kill switch on (HALT since") == 0 &&
       r.value("why", "").find("test stop): no AI CLI call") != std::string::npos)
      said++;
  CHECK_EQ(said, 3);
  CHECK(clear_halt(prod_root, "RESUME", scen::at(10, 5), err));
  StrategyContext ctx = d.ctx(10, 6);
  st.on_minute(ctx);
  for(int i = 7; i < 50 && st.waiting(); i++) {   // A165: the call runs on its own; later minutes poll it
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
    StrategyContext later = d.ctx(10, i);
    st.on_minute(later);
  }
  std::string m;
  CHECK(read_text(mark, m) && m == "started\n");
  if(old_cli) ::setenv("OSA_AI_CLI", old.c_str(), 1);
  else ::unsetenv("OSA_AI_CLI");
}

TEST(api_cost_cap_stops_the_calls) {
  CoreConfig c = alt_on();   // prices 0.30 / 2.50 per million tokens, cap 3 dollars
  c.ai.every_min = 1;
  c.ai.price_in_usd_per_mtok = 1.0;
  c.ai.price_out_usd_per_mtok = 0.0001;   // the loader requires both over 0
  c.ai.max_cost_usd_per_day = 2.5;
  ApiRig g;
  g.post->answer = api_answer(R"({"schema": "trade_plan/1", "entries": []})", 1000000, 0);   // 1.00 a call
  Desk d(c, "api_cap");
  AiTraderStrategy st(std::make_unique<ApiModel>(c.ai, true, g.deps()), "", "");
  for(int i = 0; i < 10; i++) {
    StrategyContext ctx = d.ctx(10, i);
    st.on_minute(ctx);
  }
  CHECK_EQ(g.post->calls, 3);   // 0 -> 1 -> 2 -> 3 (3 >= 2.5: no more calls), as ai_trader (ai_cost_cap_stops_the_calls)
  CHECK_EQ(st.cost_today(), 3.0);
  CHECK_EQ(d.count("stopped"), 1);
  CHECK_EQ(g.key->reads, 3);
  // the price math: 1000 tokens in at 0.30, 200 out at 2.50 per million
  std::string text, why;
  double cost = 0;
  CHECK(ApiModel::parse_reply(api_answer("{}", 1000, 200), 0.30, 2.50, text, cost, why));
  CHECK(std::fabs(cost - 0.0008) < 1e-9);
}

TEST(api_decision_is_read_and_placed_and_errors_name_no_key) {
  CoreConfig c = alt_on();
  ApiRig g;
  g.post->answer = api_answer("```json\n" + plan(J::array({J{{"ticker", "GOOD"}, {"buy", 10.00}, {"stop", 9.50}, {"target", 11.00}}})).dump() + "\n```");
  std::string folder = osa_test::scratch("api_dec_ai");
  Desk d(c, "api_dec");
  d.last("GOOD", 10.00);
  AiTraderStrategy st(std::make_unique<ApiModel>(c.ai, true, g.deps()), "the prompt", folder);
  StrategyContext ctx = d.ctx(10, 0);
  st.on_minute(ctx);
  CHECK_EQ(g.post->calls, 1);
  CHECK_EQ(d.entries().size(), static_cast<size_t>(1));
  CHECK_EQ(g.post->last_url, std::string());   // no vendor endpoint shipped: the transport owns it
  CHECK(std::find(g.post->last_headers.begin(), g.post->last_headers.end(), "Authorization: Bearer TESTKEY-not-a-real-one") != g.post->last_headers.end());
  J body = J::parse(g.post->last_body);
  CHECK(body["format"] == "json");
  CHECK(body["model"] == "example-model");
  CHECK(body["input"].get<std::string>().rfind("the prompt\n\nContext (JSON):\n", 0) == 0);
  bool kept = false;   // the decision kept in the run's folder, as the CLI backend does
  for(const auto &e : fs::directory_iterator(folder)) kept = kept || e.path().filename().string().rfind("decision_", 0) == 0;
  CHECK(kept);
  // busy answers are tried again (15 s, then 45 s); a refusal is not, and its error names no key
  ApiRig b;
  b.post->statuses = {503, 503};
  b.post->answer = api_answer(R"({"schema": "trade_plan/1"})");
  ModelReply ok = ApiModel(c.ai, true, b.deps()).decide("", J::object(), "", scen::at(10, 0));
  CHECK(ok.ok);
  CHECK_EQ(b.post->calls, 3);
  CHECK(b.slept == std::vector<int>({15, 45}));
  ApiRig f;
  f.post->statuses = {403};
  ModelReply no = ApiModel(c.ai, true, f.deps()).decide("", J::object(), "", scen::at(10, 0));
  CHECK(!no.ok);
  CHECK_EQ(no.error, std::string("the AI API answered HTTP 403"));
  CHECK_EQ(f.post->calls, 1);
  CHECK(no.error.find("TESTKEY") == std::string::npos);
}

TEST(api_review_writes_the_staged_notes) {
  CoreConfig c = alt_on();
  ApiRig g;
  g.post->answer = api_answer(R"({"notes": "- wait for the 10:00 range\n", "setups": {"avoid": ["late gap fills"]}})");
  std::string staging = osa_test::scratch("api_review");
  ApiModel m(c.ai, true, g.deps());
  CHECK(m.can_review());
  ModelReply r = m.review("review prompt", J{{"schema", "review_context/1"}}, staging, scen::at(16, 30));
  CHECK(r.ok);
  std::string notes, setups;
  CHECK(read_text(staging + "/notes.md", notes) && notes == "- wait for the 10:00 range\n");
  CHECK(read_text(staging + "/setups.json", setups) && J::parse(setups)["avoid"][0] == "late gap fills");
}

namespace {

// A model that answers each of its plans once, at or after the plan's time
class TimedPlans : public AiModel {
public:
  explicit TimedPlans(std::vector<std::pair<Ts, J>> plans) : plans_(std::move(plans)) {}
  ModelReply decide(const std::string &, const J &, const std::string &, Ts now) override {
    ModelReply r;
    r.ok = true;
    if(next_ < plans_.size() && now >= plans_[next_].first) {
      r.fresh = true;
      r.decision = plans_[next_++].second;
    }
    return r;
  }

private:
  std::vector<std::pair<Ts, J>> plans_;
  size_t next_ = 0;
};

}  // namespace

// CHANGELOG A121: HALT (the manager's "halt" entry guard with cancel_working) applies to an AI core in virtual
// (gate mode AiVirtualFree, ai_trader) exactly as to a rules core. Its working entry (WAIT, a buy at 9.00 under a
// 10.00 tape, placed 10:00) is cancelled from the HALT's time (10:30), its next plan's entry (NEW at 11:00) is refused
// "halt: ...", and HOLD (filled 10:00, before the HALT) keeps its stop and target (exits still go). The guard is
// checked in Session::submit before the risk gate, so the AI path's early return in risk_check never skips it.
TEST(halt_holds_and_cancels_ai_virtual_entries) {
  CoreConfig c = ai_core();
  CHECK(gate_mode(c) == GateMode::AiVirtualFree);
  std::string out = osa_test::scratch("ai_halt_runner");
  J p1 = plan(J::array({J{{"ticker", "HOLD"}, {"buy", 10.00}, {"stop", 9.50}, {"target", 11.50}, {"shares", 100}},
                        J{{"ticker", "WAIT"}, {"buy", 9.00}, {"stop", 8.60}, {"target", 10.50}, {"shares", 100}}}));
  J p2 = plan(J::array({J{{"ticker", "NEW"}, {"buy", 10.00}, {"stop", 9.50}, {"target", 11.50}, {"shares", 50}}}));
  AiTraderStrategy st(std::make_unique<TimedPlans>(std::vector<std::pair<Ts, J>>{{scen::at(10, 0), p1}, {scen::at(11, 0), p2}}), "", "");
  DayRunner run(c, scen::day(), out, &st, nullptr, true);
  EntryGuard h;
  h.kind = "halt";
  h.enforce = true;
  h.why = "HALT is on (test)";
  h.from = scen::at(10, 30);
  h.cancel_working = true;
  run.session().set_entry_guards({h});
  static const std::vector<PlanRow> none;
  for(int m = 9 * 60 + 30; m < 11 * 60 + 30; m++) {
    std::vector<std::pair<std::string, Bar>> bars;
    Ts t = cal::from_et(scen::day(), m);
    for(const char *s : {"HOLD", "WAIT", "NEW"}) bars.push_back({s, Bar{t, px(10), px(10), px(10), px(10), 1000}});
    run.minute(m, bars, none);
  }
  std::vector<std::string> f = scen::fills(out);
  CHECK(std::find(f.begin(), f.end(), "BUY 100@10.0 b1") != f.end());   // HOLD, before the HALT
  for(const std::string &x : f) CHECK(x.find("BUY 50@") != 0);         // NEW: held by the HALT
  CHECK_EQ(run.session().held("HOLD"), Qty(100));
  bool wait_cancelled = false, new_refused = false, hold_stop = false;
  for(const J &r : read_jsonl(out + "/journal.jsonl")) {
    if(r.value("type", "") == "cancel" && r.value("why", "").rfind("halt: HALT is on", 0) == 0) wait_cancelled = true;
    if(r.value("type", "") == "refused" && r.value("symbol", "") == "NEW" && r.value("reason", "").rfind("halt: ", 0) == 0) new_refused = true;
  }
  for(const Order *o : run.session().open_orders()) {
    CHECK(o->in.purpose != Purpose::Entry);   // no working entry under the HALT
    if(o->in.symbol == "HOLD" && o->in.side == Side::Sell) hold_stop = true;
  }
  CHECK(wait_cancelled);
  CHECK(new_refused);
  CHECK(hold_stop);   // the exits stay
}

// A141: a plan field given as null counts as left out (validate_trade_plan passes it) and apply reads it typed: no
// throw. Before, e.value("side", ...) / e.value("entry", "") / d.value("cancel_all", false) threw type_error.302 on a
// null, nothing caught it, and the manager aborted on every restart (the reply is kept in inputs.jsonl). Numbers
// over the sane maxima are rejected (they would overflow px() and the share cast).
TEST(ai_plan_null_fields_are_left_out_and_never_throw) {
  std::vector<J> plans = {
      J{{"schema", "trade_plan/1"}, {"entries", J::array({J{{"ticker", "AAA"}, {"buy", 10.0}, {"stop", 9.0}, {"target", 12.0}, {"side", nullptr}}})}},
      J{{"schema", "trade_plan/1"}, {"entries", J::array({J{{"ticker", "AAA"}, {"buy", 10.0}, {"stop", 9.0}, {"target", 12.0}, {"entry", nullptr}}})}},
      J{{"schema", "trade_plan/1"}, {"side", nullptr}, {"cancel_all", nullptr}, {"cancel", nullptr}, {"exit", nullptr},
        {"entries", J::array({J{{"ticker", "AAA"}, {"buy", 10.0}, {"stop", 9.0}, {"target", 12.0}, {"shares", nullptr},
                                {"dollars", nullptr}, {"setup", nullptr}, {"reason", nullptr}}})}},
  };
  int i = 0;
  for(const J &p : plans) {
    CHECK_EQ(validate_trade_plan(p), std::string(""));
    Desk d(ai_core(), "ai_null_" + std::to_string(i++));
    d.last("AAA", 10.00);
    AiTraderStrategy st = strategy();
    StrategyContext ctx = d.ctx();
    bool threw = false;
    try {
      st.apply(ctx, p);
    } catch(...) {
      threw = true;
    }
    CHECK(!threw);
    CHECK_EQ(d.entries().size(), 1u);   // placed as a long limit
    CHECK_EQ(d.count("placed"), 1);
  }
  auto entry = [](J e) { return J{{"schema", "trade_plan/1"}, {"entries", J::array({e})}}; };
  CHECK(validate_trade_plan(entry(J{{"ticker", "AAA"}, {"buy", 10.0}, {"shares", 1e30}})).find("shares is over") != std::string::npos);
  CHECK(validate_trade_plan(entry(J{{"ticker", "AAA"}, {"buy", 10.0}, {"dollars", 1e30}})).find("dollars is over") != std::string::npos);
  CHECK(validate_trade_plan(entry(J{{"ticker", "AAA"}, {"buy", 1e30}})).find("buy is over") != std::string::npos);
  CHECK(validate_trade_plan(entry(J{{"ticker", "AAA"}, {"buy", 10.0}, {"stop", 2e7}})).find("stop is over") != std::string::npos);
  CHECK(validate_trade_plan(entry(J{{"ticker", "AAA"}, {"buy", 10.0}, {"target", 2e7}})).find("target is over") != std::string::npos);
  CHECK_EQ(validate_trade_plan(entry(J{{"ticker", "AAA"}, {"buy", 999999.0}, {"shares", 1e7}, {"dollars", 1e9}})), std::string(""));
  CHECK_EQ(validate_trade_plan(entry(J{{"ticker", "AAA"}, {"buy", 2e6}, {"stop", 1.9e6}})), std::string(""));   // no price rule: a $2,000,000 stock
}

// A143: an AI CLI call killed at ai.timeout_sec reports no cost, but it ran: ai.timeout_cost_usd counts toward
// max_cost_usd_per_day (logged in its error decision), so timeouts cannot run past the daily cap. A fake AI CLI on
// PATH sleeps past the time limit (nothing real is called).
TEST(claude_timeout_counts_toward_the_cost_cap) {
  std::string bin = osa_test::scratch("claude_slow_bin"), mark = bin + "/started";
  atomic_write(bin + "/ai_cli", "#!/bin/sh\necho started >> \"" + mark + "\"\nexec sleep 30\n");
  fs::permissions(bin + "/ai_cli", fs::perms::owner_all);
  std::string old_path = std::getenv("PATH") ? std::getenv("PATH") : "";
  ::setenv("PATH", (bin + ":" + old_path).c_str(), 1);
  ::setenv("OSA_AI_CLI", "ai_cli", 1);   // the fake on PATH
  CoreConfig c = scen::core("ai_trader");
  c.ai.backend = AiBackend::Live;
  c.ai.every_min = 1;
  c.ai.timeout_sec = 1;   // under the loader's 10: set in code for a short test
  c.ai.timeout_cost_usd = 0.6;
  c.ai.max_cost_usd_per_day = 1.0;
  Desk d(c, "claude_slow_desk");
  std::string folder = osa_test::scratch("claude_slow_ai");
  AiTraderStrategy st(make_model(c, {}, nullptr, nullptr), "", folder);
  // A165: the call runs without holding on_minute; each minute polls it. Real time passes between minutes so the
  // 1 s limit (+ the kill grace) is reached
  for(int i = 0; i < 120 && d.count("stopped") == 0; i++) {
    StrategyContext ctx = d.ctx(10 + i / 60, i % 60);
    st.on_minute(ctx);
    std::this_thread::sleep_for(std::chrono::milliseconds(300));
  }
  ::setenv("PATH", old_path.c_str(), 1);
  ::unsetenv("OSA_AI_CLI");
  std::string m;
  CHECK(read_text(mark, m) && m == "started\nstarted\n");   // 0.6, 1.2 >= 1.0: no third call
  CHECK(std::fabs(st.cost_today() - 1.2) < 1e-9);
  int timed = 0;
  for(const J &r : d.decisions())
    if(r.value("result", "") == "error" && r.value("why", "") == "timed out" && r.value("cost_estimated", false) &&
       std::fabs(r.value("cost_usd", 0.0) - 0.6) < 1e-9)
      timed++;
  CHECK_EQ(timed, 2);
  CHECK_EQ(d.count("stopped"), 1);
  CoreConfig loaded;
  std::vector<std::string> errs;
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/ai_trader/core.json", j);
  CHECK(load_core_config(j, loaded, errs) && loaded.ai.timeout_cost_usd == 0.5);   // the default
  j["ai"]["timeout_cost_usd"] = 51;
  CHECK(!load_core_config(j, loaded, errs));
}

// A157: an AI CLI that ignores SIGTERM after its time limit is SIGKILLed (whole process group) after the grace: the
// manager's loop is never held past timeout + grace. A fake AI CLI on PATH traps TERM and keeps sleeping.
TEST(claude_timeout_kills_a_child_that_ignores_sigterm) {
  std::string bin = osa_test::scratch("claude_stubborn_bin");
  atomic_write(bin + "/ai_cli", "#!/bin/sh\ntrap '' TERM\nwhile :; do sleep 1; done\n");
  fs::permissions(bin + "/ai_cli", fs::perms::owner_all);
  std::string old_path = std::getenv("PATH") ? std::getenv("PATH") : "";
  ::setenv("PATH", (bin + ":" + old_path).c_str(), 1);
  ::setenv("OSA_AI_CLI", "ai_cli", 1);   // the fake on PATH
  CliModel m("cli-test", 1);
  m.set_kill_grace_sec(1);
  std::string folder = osa_test::scratch("claude_stubborn_ai");
  auto t0 = std::chrono::steady_clock::now();
  ModelReply r = m.decide("", J::object(), folder, scen::at(10, 0));
  double secs = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  ::setenv("PATH", old_path.c_str(), 1);
  ::unsetenv("OSA_AI_CLI");
  CHECK_EQ(r.error, std::string("timed out"));
  CHECK(!r.ok);
  CHECK(r.cost_estimated);
  CHECK(secs < 6.0);   // 1 s limit + 1 s grace (+ scheduling slack); before A157 this never returned
}

// A165: the AI CLI call does not hold the caller. on_minute starts it and returns at once; later minutes only poll;
// the plan is applied at the first minute after the AI CLI ends. A fake AI CLI on PATH waits for the test's go file
// (A246: written after a poll showed the caller returned with the call running, so nothing depends on the machine's
// speed; a caller that waited on the AI CLI would never return), then writes the decision file the prompt names (an entry
// for AAA) and a reply with its cost.
TEST(claude_call_is_asynchronous_and_its_plan_applied_when_it_ends) {
  std::string bin = osa_test::scratch("claude_async_bin");
  std::string go = bin + "/go";
  atomic_write(bin + "/ai_cli",
               "#!/bin/sh\n"
               "dec=$(printf '%s' \"$2\" | sed -n 's/.*Write your decision as JSON to \\(.*\\) and nothing else\\./\\1/p')\n"
               "while [ ! -e '" + go + "' ]; do sleep 0.1; done\n"
               "printf '%s' '{\"schema\": \"trade_plan/1\", \"entries\": [{\"ticker\": \"AAA\", \"buy\": 10.0, \"stop\": 9.0, "
               "\"target\": 12.0, \"shares\": 10}]}' > \"$dec\"\n"
               "echo '{\"total_cost_usd\": 0.25}'\n");
  fs::permissions(bin + "/ai_cli", fs::perms::owner_all);
  std::string old_path = std::getenv("PATH") ? std::getenv("PATH") : "";
  ::setenv("PATH", (bin + ":" + old_path).c_str(), 1);
  ::setenv("OSA_AI_CLI", "ai_cli", 1);   // the fake on PATH
  CoreConfig c = scen::core("ai_trader");
  c.ai.backend = AiBackend::Live;
  c.ai.every_min = 1;
  c.ai.timeout_sec = 120;
  Desk d(c, "claude_async_desk");
  d.last("AAA", 10.2, 10, 0);
  std::string folder = osa_test::scratch("claude_async_ai");
  AiTraderStrategy st(make_model(c, {}, nullptr, nullptr), "", folder);
  auto t0 = std::chrono::steady_clock::now();
  {
    StrategyContext ctx = d.ctx(10, 0);
    st.on_minute(ctx);
  }
  // the call runs; the caller does not wait for it (the AI CLI cannot answer before the go file). The bound is a
  // backstop far under the 120 s limit a waiting caller would hold for, wide enough for a loaded machine
  double start_s = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  CHECK(start_s < 15.0);
  CHECK(st.waiting());
  {   // a poll while the AI CLI still waits: returns, still waiting
    StrategyContext ctx = d.ctx(10, 1);
    st.on_minute(ctx);
  }
  CHECK(st.waiting());
  std::ofstream(go) << "go\n";
  int minute = 2;
  while(st.waiting() && minute < 60) {   // each later minute only polls (a manager cycle is never held)
    auto p0 = std::chrono::steady_clock::now();
    StrategyContext ctx = d.ctx(10, minute++);
    st.on_minute(ctx);
    CHECK(std::chrono::duration<double>(std::chrono::steady_clock::now() - p0).count() < 15.0);   // a backstop, as above
    if(st.waiting()) std::this_thread::sleep_for(std::chrono::milliseconds(minute % 30 < 10 ? 400 : 2000));
  }
  ::setenv("PATH", old_path.c_str(), 1);
  ::unsetenv("OSA_AI_CLI");
  CHECK(!st.waiting());
  CHECK(std::fabs(st.cost_today() - 0.25) < 1e-9);
  CHECK_EQ(d.entries().size(), size_t(1));   // the plan's AAA entry, placed when the reply came
  CHECK_EQ(d.count("error"), 0);
}

// A165: a call still running at the day end is stopped (its child killed) and logged; no plan follows
TEST(claude_call_running_at_the_day_end_is_stopped) {
  std::string bin = osa_test::scratch("claude_dayend_bin"), mark = bin + "/pid";
  atomic_write(bin + "/ai_cli", "#!/bin/sh\necho $$ > \"" + mark + "\"\nexec sleep 60\n");
  fs::permissions(bin + "/ai_cli", fs::perms::owner_all);
  std::string old_path = std::getenv("PATH") ? std::getenv("PATH") : "";
  ::setenv("PATH", (bin + ":" + old_path).c_str(), 1);
  ::setenv("OSA_AI_CLI", "ai_cli", 1);   // the fake on PATH
  CoreConfig c = scen::core("ai_trader");
  c.ai.backend = AiBackend::Live;
  c.ai.every_min = 1;
  c.ai.timeout_sec = 60;
  Desk d(c, "claude_dayend_desk");
  AiTraderStrategy st(make_model(c, {}, nullptr, nullptr), "", osa_test::scratch("claude_dayend_ai"));
  {
    StrategyContext ctx = d.ctx(10, 0);
    st.on_minute(ctx);
  }
  ::setenv("PATH", old_path.c_str(), 1);
  ::unsetenv("OSA_AI_CLI");
  CHECK(st.waiting());
  std::string pid_text;
  for(int i = 0; i < 50 && !read_text(mark, pid_text); i++) std::this_thread::sleep_for(std::chrono::milliseconds(100));
  {
    StrategyContext ctx = d.ctx(20, 0);
    st.on_day_end(ctx);
  }
  CHECK(!st.waiting());
  CHECK_EQ(d.count("error"), 1);
  pid_t pid = static_cast<pid_t>(std::atol(pid_text.c_str()));
  CHECK(pid > 0 && ::kill(pid, 0) != 0);   // the child is gone
}

// A181: the 16:30 memory review does not hold the caller either: on_minute starts it and returns at once, later
// minutes only poll, and the staged notes are saved as a new version when the AI CLI ends. A fake AI CLI waits for the
// test's go file (A246, as above), then writes the notes file the prompt names and a reply with its cost.
TEST(claude_review_is_asynchronous_and_saved_when_it_ends) {
  std::string bin = osa_test::scratch("claude_review_bin");
  std::string go = bin + "/go";
  atomic_write(bin + "/ai_cli",
               "#!/bin/sh\n"
               "notes=$(printf '%s' \"$2\" | sed -n 's/.*\\. Edit \\(.*notes\\.md\\) (and .*/\\1/p')\n"
               "while [ ! -e '" + go + "' ]; do sleep 0.1; done\n"
               "printf '# lessons\\n- async\\n' > \"$notes\"\n"
               "echo '{\"total_cost_usd\": 0.4}'\n");
  fs::permissions(bin + "/ai_cli", fs::perms::owner_all);
  std::string old_path = std::getenv("PATH") ? std::getenv("PATH") : "";
  ::setenv("PATH", (bin + ":" + old_path).c_str(), 1);
  ::setenv("OSA_AI_CLI", "ai_cli", 1);   // the fake on PATH
  std::string prod_root = osa_test::scratch("am_review_async");
  CoreConfig c = mem_core();
  c.ai.backend = AiBackend::Live;
  c.ai.timeout_sec = 120;
  Desk d(c, "am_review_async_desk");
  AiTraderStrategy st(make_model(c, {}, nullptr, nullptr), "", osa_test::scratch("am_review_async_ai"));
  st.set_memory(mem_of(prod_root, "ai_trader"), {}, "the review prompt");
  auto t0 = std::chrono::steady_clock::now();
  {
    StrategyContext ctx = d.ctx(16, 30);
    st.on_minute(ctx);
  }
  // the AI CLI cannot answer before the go file: a backstop far under the 120 s limit a waiting caller would hold for
  CHECK(std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count() < 15.0);
  CHECK(st.waiting());
  {   // a poll while the AI CLI still waits: returns, still waiting
    StrategyContext ctx = d.ctx(16, 31);
    st.on_minute(ctx);
  }
  CHECK(st.waiting());
  std::ofstream(go) << "go\n";
  int minute = 32;
  while(st.waiting() && minute < 59) {
    auto p0 = std::chrono::steady_clock::now();
    StrategyContext ctx = d.ctx(16, minute++);
    st.on_minute(ctx);
    CHECK(std::chrono::duration<double>(std::chrono::steady_clock::now() - p0).count() < 15.0);   // a backstop: a poll never waits on it
    if(st.waiting()) std::this_thread::sleep_for(std::chrono::milliseconds(minute % 30 < 10 ? 400 : 2000));
  }
  ::setenv("PATH", old_path.c_str(), 1);
  ::unsetenv("OSA_AI_CLI");
  CHECK(!st.waiting());
  CHECK_EQ(st.memory()->notes(), std::string("# lessons\n- async\n"));
  CHECK_EQ(st.memory()->current_version(), std::string("2026-12-11_1"));
  CHECK(std::fabs(st.cost_today() - 0.4) < 1e-9);
  int saved = 0;
  for(const J &r : d.decisions())
    if(r.value("action", "") == "memory_review" && r.value("result", "") == "saved") saved++;
  CHECK_EQ(saved, 1);
}

// A181: a review still running at the day end is stopped and logged as the day's review (error): not rerun
TEST(claude_review_running_at_the_day_end_is_stopped) {
  std::string bin = osa_test::scratch("claude_review_end_bin");
  atomic_write(bin + "/ai_cli", "#!/bin/sh\nexec sleep 60\n");
  fs::permissions(bin + "/ai_cli", fs::perms::owner_all);
  std::string old_path = std::getenv("PATH") ? std::getenv("PATH") : "";
  ::setenv("PATH", (bin + ":" + old_path).c_str(), 1);
  ::setenv("OSA_AI_CLI", "ai_cli", 1);   // the fake on PATH
  std::string prod_root = osa_test::scratch("am_review_end");
  CoreConfig c = mem_core();
  c.ai.backend = AiBackend::Live;
  c.ai.timeout_sec = 60;
  Desk d(c, "am_review_end_desk");
  AiTraderStrategy st(make_model(c, {}, nullptr, nullptr), "", osa_test::scratch("am_review_end_ai"));
  st.set_memory(mem_of(prod_root, "ai_trader"), {}, "the review prompt");
  {
    StrategyContext ctx = d.ctx(16, 30);
    st.on_minute(ctx);
  }
  ::setenv("PATH", old_path.c_str(), 1);
  ::unsetenv("OSA_AI_CLI");
  CHECK(st.waiting());
  auto t0 = std::chrono::steady_clock::now();
  {
    StrategyContext ctx = d.ctx(20, 0);
    st.on_day_end(ctx);
  }
  CHECK(std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count() < 3.0);   // the 60 s AI CLI is stopped, never waited for
  CHECK(!st.waiting());
  int errors = 0;
  for(const J &r : d.decisions())
    if(r.value("action", "") == "memory_review" && r.value("result", "") == "error") errors++;
  CHECK_EQ(errors, 1);
  CHECK_EQ(st.memory()->reviews().size(), size_t(1));   // logged: a restart does not run it again
}

// H21: the AI core gets what the rules cores see: each candidate's score, change, relative volume, news points,
// reward / risk and entry state from the plan row, and the session so far from the bars (volume, high, low, VWAP, the
// last 30 minutes' move, above VWAP); a strong news item that woke the decision is in "news_now". Unknown values
// (NaN) are left out, not sent as null.
TEST(ai_context_gives_score_change_volume_news_and_trend) {
  Desk d(ai_core(), "ai_ctx_h21");
  for(int m = 0; m <= 40; m++) d.book.add("AAA", Bar{scen::at(9, 30) + m * 60, px(10.0 + m * 0.01), px(10.05 + m * 0.01), px(9.95 + m * 0.01), px(10.0 + m * 0.01), 1000});
  AiTraderStrategy st = strategy();
  StrategyContext ctx = d.ctx(10, 11);
  PlanRow a, b;
  a.symbol = "AAA";
  a.score = 7.5;
  a.change = 0.25;
  a.rvol = 3.2;
  a.catalyst = 2;
  a.reward_risk = 2.5;
  a.entry_state = "Ready";
  b.symbol = "BBB";   // nothing known
  st.on_plan(ctx, a);
  st.on_plan(ctx, b);
  st.on_news_wake(ctx, "news up_lot AAA: AAA wins a contract");
  J c = st.context(ctx);
  CHECK_EQ(c.value("news_now", ""), std::string("news up_lot AAA: AAA wins a contract"));
  bool seen_a = false, seen_b = false;
  for(const J &x : c["candidates"]) {
    if(x["ticker"] == "AAA") {
      seen_a = true;
      CHECK_EQ(x["score"].get<double>(), 7.5);
      CHECK_EQ(x["change_pct"].get<double>(), 25.0);
      CHECK_EQ(x["rvol"].get<double>(), 3.2);
      CHECK_EQ(x["news_points"].get<double>(), 2.0);
      CHECK_EQ(x["reward_risk"].get<double>(), 2.5);
      CHECK(x["entry_state"] == "Ready");
      CHECK_EQ(x["session"]["volume"].get<long long>(), 41000LL);   // 09:30 .. 10:10
      CHECK_EQ(x["session"]["high"].get<double>(), 10.45);
      CHECK_EQ(x["session"]["low"].get<double>(), 9.95);
      CHECK(x["session"]["move_30m_pct"].get<double>() > 0);   // rising: the trend
      CHECK(x["session"]["above_vwap"].get<bool>());
    } else {
      seen_b = true;
      for(const char *k : {"score", "change_pct", "rvol", "news_points", "reward_risk", "entry_state", "session"}) CHECK(!x.contains(k));
    }
  }
  CHECK(seen_a && seen_b);
}

// A476: a day AI core gets the market table, its folder to read, and its list of stocks is kept; without them (a
// replay) the context has neither and a list changes nothing
TEST(a476_the_day_ai_reads_the_market_and_keeps_its_own_list) {
  Desk d(ai_core(), "ai_a476");
  AiTraderStrategy st = strategy();
  StrategyContext ctx = d.ctx(10, 11);
  CHECK(!st.context(ctx).contains("market_table"));
  AiMarket m;
  m.folder = "/tmp/table";
  m.table = [] { return J{{"folder", "/tmp/table"}, {"age_sec", 40}}; };
  st.set_market(m);
  CHECK_EQ(st.context(ctx)["market_table"]["age_sec"].get<int>(), 40);

  int kept = 0;
  J got;
  m.screen = [&](Ts, const J &picks, const std::string &why) {
    kept++;
    got = J{{"picks", picks}, {"why", why}};
    return true;
  };
  J plan{{"schema", "trade_plan/1"}, {"entries", J::array()}, {"screen", J::array({J{{"symbol", "ZZZ"}}})}, {"screen_why", "volume"},
         {"suggest", J::array({J{{"setting", "s"}}})}};
  int suggested = 0;   // A472: the learning tables are named when there are any, a suggestion is kept
  J tables;
  m.learning = [&] { return tables; };
  m.suggest = [&](Ts, const J &list) { return suggested += static_cast<int>(list.size()), true; };
  st.set_market(m);
  CHECK(!st.context(ctx).contains("learning"));
  tables = J{{"folder", "/tmp/learning"}};
  CHECK(st.context(ctx)["learning"] == tables);
  AiTraderStrategy own(std::make_unique<StubModel>(plan), "", d.folder);
  own.set_market(m);
  own.on_minute(ctx);
  CHECK_EQ(kept, 1);
  CHECK_EQ(suggested, 1);
  CHECK(got["picks"][0]["symbol"] == "ZZZ" && got["why"] == "volume");
  AiTraderStrategy replay(std::make_unique<StubModel>(plan), "", d.folder);
  replay.on_minute(ctx);
  CHECK_EQ(kept, 1);
  CHECK_EQ(suggested, 1);
}

// Level 2 as data (docs/level2.md "The AI cores"): the context always has a "level2" section; nothing published (a
// replay) says why, and with the manager's publish each candidate gets the newest fresh book read of the depth file
TEST(level2_the_ai_context_carries_the_book_of_its_candidates) {
  Desk d(ai_core(), "ai_level2");
  AiTraderStrategy st = strategy();
  StrategyContext ctx = d.ctx(10, 11);
  PlanRow a;
  a.symbol = "AAA";
  st.on_plan(ctx, a);
  J c = st.context(ctx);
  CHECK(c.contains("level2"));
  CHECK(c["level2"].contains("missing"));
  const std::string sym = "AAA";
  const std::string prod_root = osa_test::scratch("ai_level2_root"), p = level2_day_path(prod_root, ctx.day_date());
  std::filesystem::create_directories(std::filesystem::path(p).parent_path());
  std::ofstream(p) << J{{"t", ctx.now() - 30}, {"symbol", sym}, {"book", "level2"}, {"ratio", 2.5}, {"near_ratio", 3.0},
                        {"spread_pct", 0.4}, {"full_book", "buyers_strong"}}.dump() << "\n";
  level2::publish(prod_root, ctx.now(), 120);
  J l2 = st.context(ctx)["level2"];
  CHECK(!l2.contains("missing"));
  CHECK_EQ(l2["symbols"][sym]["ratio"].get<double>(), 2.5);
  level2::publish("", 0);   // unpublish: the other tests see no book
}

// A492: the AI is told the day's real hours: a fact, no rule
TEST(a492_the_context_tells_the_days_hours) {
  Desk d(ai_core(), "ai_hours");
  AiTraderStrategy st = strategy();
  StrategyContext ctx = d.ctx();
  J c = st.context(ctx);
  CHECK_EQ(c["hours"]["regular_close"].get<std::string>(), std::string("16:00"));
  CHECK_EQ(c["hours"]["day_end"].get<std::string>(), std::string("20:00"));
  CHECK(c["hours"]["early_close"] == false);
  cal::Date eve{2026, 12, 24};
  Session s(ai_core(), osa_test::scratch("ai_hours_eve"), eve);
  MarketBook b;
  StrategyContext ec(s, b, cal::from_et(eve, 10 * 60));
  J e = st.context(ec);
  CHECK_EQ(e["hours"]["regular_close"].get<std::string>(), std::string("13:00"));
  CHECK_EQ(e["hours"]["day_end"].get<std::string>(), std::string("17:00"));
  CHECK(e["hours"]["early_close"] == true);
}

TEST_MAIN()

// The owner 12/23 ("it's not the AI costs it the rate limits"): a rate limit / usage limit / overload answer of the
// AI CLI blocks every AI CLI call of the login (one file, var/ai_limits/ai_cli.json): the call is not retried,
// the next ones are skipped without starting the AI CLI until the block ends (the reset time the answer names, else
// 5 minutes doubled per answer in a row, at most 60), and a normal answer clears the count. A fake AI CLI on PATH.
TEST(cli_rate_limit_blocks_every_call_until_the_reset) {
  // the reply reader: only an error reply counts; the CLI's "usage limit reached|<epoch>" names the reset
  Ts reset = 0;
  std::string what;
  CHECK(cli_reply_limited(R"({"type":"result","is_error":true,"api_error_status":429,"result":"API Error: 429 rate_limit_error"})", reset, what));
  CHECK(what == "rate limited" && reset == 0);
  CHECK(cli_reply_limited(R"({"is_error":true,"result":"AI usage limit reached|1798050000"})", reset, what));
  CHECK(what == "usage limit reached" && reset == 1798050000);
  CHECK(cli_reply_limited(R"({"is_error":true,"api_error_status":529,"result":"Overloaded"})", reset, what));
  CHECK(what == "overloaded");
  CHECK(!cli_reply_limited(R"({"is_error":false,"result":"I hit no rate limit today"})", reset, what));
  CHECK(!cli_reply_limited(R"({"is_error":true,"result":"some other failure"})", reset, what));
  // the backoff: 300, 600, 1200, 2400, 3600, 3600 s; ok clears it
  std::string dir = osa_test::scratch("ai_limits_backoff");
  set_ai_limits_dir(dir);
  Ts t0 = 1798000000;
  CHECK_EQ(ai_limit_why("ai_cli", t0), std::string(""));
  std::vector<Ts> got;
  for(int i = 0; i < 6; i++) got.push_back(ai_limit_hit("ai_cli", t0, 0, "rate limited") - t0);
  CHECK(got == std::vector<Ts>({300, 600, 1200, 2400, 3600, 3600}));
  CHECK(ai_limit_why("ai_cli", t0 + 100).find("ai_cli rate limited until") == 0);
  CHECK_EQ(ai_limit_why("ai_cli", t0 + 3601), std::string(""));
  CHECK_EQ(ai_limit_why("ai_api", t0 + 100), std::string(""));   // per agent
  ai_limit_ok("ai_cli");
  CHECK_EQ(ai_limit_hit("ai_cli", t0, 0, "rate limited") - t0, Ts(300));   // the count starts again
  CHECK_EQ(ai_limit_hit("ai_cli", t0, t0 + 7200, "usage limit reached"), t0 + 7200);   // the answer's reset wins
  ai_limit_ok("ai_cli");
  // through the model: a fake AI CLI that answers a 429 (and counts its starts)
  set_ai_limits_dir(osa_test::scratch("ai_limits_model"));
  std::string bin = osa_test::scratch("cli_429_bin"), mark = bin + "/started";
  atomic_write(bin + "/ai_cli", "#!/bin/sh\necho started >> \"" + mark +
                                    "\"\necho '{\"type\":\"result\",\"is_error\":true,\"api_error_status\":429,\"result\":\"API Error: 429\"}'\nexit 1\n");
  fs::permissions(bin + "/ai_cli", fs::perms::owner_all);
  std::string old_path = std::getenv("PATH") ? std::getenv("PATH") : "";
  ::setenv("PATH", (bin + ":" + old_path).c_str(), 1);
  const char *old_cli = std::getenv("OSA_AI_CLI");
  std::string old_cli_v = old_cli ? old_cli : "";
  ::setenv("OSA_AI_CLI", "ai_cli", 1);   // the fake on PATH
  std::string folder = osa_test::scratch("cli_429_ai");
  CliModel m("test-model", 20);
  ModelReply r = m.decide("p", J::object(), folder, scen::at(10, 0));
  CHECK(!r.ok && r.limited);
  CHECK(r.error.find("rate limited, no AI CLI call until") != std::string::npos);
  ModelReply r2 = m.decide("p", J::object(), folder, scen::at(10, 1));   // skipped: the AI CLI is not started again
  CHECK(!r2.ok && r2.limited);
  CHECK(r2.error.find("ai_cli rate limited until") == 0);
  CliModel other("test-model", 20);   // another core on the same login waits too
  ModelReply r3 = other.decide("p", J::object(), folder, scen::at(10, 2));
  CHECK(!r3.ok && r3.limited);
  ::setenv("PATH", old_path.c_str(), 1);
  if(old_cli) ::setenv("OSA_AI_CLI", old_cli_v.c_str(), 1);
  else ::unsetenv("OSA_AI_CLI");
  std::string started;
  CHECK(read_text(mark, started) && started == "started\n");
  set_ai_limits_dir("");
}

// Shipped off (the owner's rule of 12/24): with no etc/ai_limits.json in the data root there is no cooldown (no file is
// read or written, the old AI API 429 retry and the old error texts stay); {"enabled": true} turns it on
TEST(ai_cooldown_ships_off) {
  const char *was = std::getenv("OSA_PROD_DATA");
  std::string old = was ? was : "";
  std::string root = osa_test::scratch("ai_limits_off");
  fs::create_directories(root + "/etc");
  ::setenv("OSA_PROD_DATA", root.c_str(), 1);
  reset_ai_limits_dir();
  CHECK(!ai_limits_on());
  CHECK(ai_limit_why("ai_cli", 1798000000).empty());
  std::ofstream(root + "/etc/ai_limits.json") << "{\"enabled\": false}";
  CHECK(!ai_limits_on());
  std::ofstream(root + "/etc/ai_limits.json") << "{\"enabled\": true}";
  CHECK(ai_limits_on());
  CHECK_EQ(ai_limits_dir(), root + "/var/ai_limits");
  if(was) ::setenv("OSA_PROD_DATA", old.c_str(), 1);
  else ::unsetenv("OSA_PROD_DATA");
  set_ai_limits_dir("");
}

// The owner 12/23: one active screener, ours (rules) or any AI agent's. The registry (etc/screeners.json) names the
// active one; an agent screener with no usable screen for today falls back to rules (with the reason); the lease is
// granted only to the screener in use and is lost at once by one that is no longer active (never two).
TEST(one_active_screener_registry_lease_and_fallback) {
  // the repo's registry: valid, rules active
  ScreenerRegistry repo = load_screeners(OSA_BUILD_REPO, "");
  CHECK(repo.errors.empty());
  CHECK_EQ(repo.active, std::string("rules"));
  CHECK(repo.find("ai_trader") && repo.find("ai_trader")->kind == "agent" && repo.find("ai_trader")->agent == "ai");
  CHECK(repo.find("ai_alt") && repo.find("ai_alt")->key == "ai/api");
  // checks: rules must exist, active must name one, an agent names its agent, keys are names
  ScreenerRegistry r;
  CHECK(!check_screeners(J{{"schema", "screeners/1"}, {"active", "x"}, {"screeners", J::array({J{{"name", "x"}, {"kind", "agent"}, {"agent", "ai"}}})}}, r).empty());
  CHECK(!check_screeners(J{{"schema", "screeners/1"}, {"active", "nope"}, {"screeners", J::array({J{{"name", "rules"}, {"kind", "rules"}}})}}, r).empty());
  CHECK(!check_screeners(J{{"schema", "screeners/1"}, {"active", "rules"},
                           {"screeners", J::array({J{{"name", "rules"}, {"kind", "rules"}}, J{{"name", "g"}, {"kind", "agent"}, {"agent", "api"}, {"key", "PlainKeyValue1234"}}})}},
                         r).empty());
  // a data root whose registry makes ai_trader active
  std::string prod_root = osa_test::scratch("screeners_prod_root");
  J doc;
  read_json(std::string(OSA_BUILD_REPO) + "/etc/screeners.json", doc);
  doc["active"] = "ai_trader";
  atomic_write(prod_root + "/etc/screeners.json", doc.dump(1));
  ScreenerRegistry reg = load_screeners(OSA_BUILD_REPO, prod_root);
  CHECK(reg.errors.empty() && reg.active == "ai_trader" && reg.path == prod_root + "/etc/screeners.json");
  Ts now = scen::at(10, 0);
  // no screen yet: rules is used, and the reason says why; the lease goes to rules only
  ActiveScreener a = active_screener(reg, prod_root, now);
  CHECK(a.name == "rules" && a.fallback && a.configured == "ai_trader");
  CHECK(a.why.find("ai_trader has no usable screen") == 0);
  std::string why;
  CHECK(!screener_lease(OSA_BUILD_REPO, prod_root, "ai_trader", now, &why));
  CHECK(screener_lease(OSA_BUILD_REPO, prod_root, "rules", now, &why));
  // a screen of another day: still rules
  J scr{{"schema", "screen/1"}, {"screener", "ai_trader"}, {"day", "2026-12-10"}, {"time", "2026-12-10T10:00:00"},
        {"picks", J::array({J{{"symbol", "abc"}}, J{{"symbol", "BAD TICKER"}}, J{{"symbol", "XYZ"}, {"side", "short"}, {"score", 7}}})}};
  atomic_write(screen_path(prod_root, "ai_trader"), scr.dump());
  CHECK(active_screener(reg, prod_root, now).why.find("has no screen for today") != std::string::npos);
  // today's screen (fresh file): ai_trader is in use; the lease moves to it and rules loses it at once
  scr["day"] = cal::iso(cal::to_et(now).date);
  atomic_write(screen_path(prod_root, "ai_trader"), scr.dump());
  ScreenResult s;
  CHECK(read_screen(prod_root, "ai_trader", s, &why));
  CHECK_EQ(s.picks.size(), size_t(2));   // the bad ticker left out with a note; abc upper-cased
  CHECK(s.picks[0].symbol == "ABC" && s.picks[0].side == "long" && !s.picks[0].has_score);
  CHECK(s.picks[1].symbol == "XYZ" && s.picks[1].side == "short" && s.picks[1].has_score && s.picks[1].score == 7);
  CHECK_EQ(s.notes.size(), size_t(1));
  // the age check uses the file's real time (just written: fresh)
  a = active_screener(reg, prod_root, now);
  CHECK(a.name == "ai_trader" && !a.fallback);
  CHECK(!screener_lease(OSA_BUILD_REPO, prod_root, "rules", now + 60, &why));   // rules is no longer active: refused, released
  CHECK(why.find("the active screener is ai_trader") == 0);
  CHECK(screener_lease(OSA_BUILD_REPO, prod_root, "ai_trader", now + 60, &why));
  J lease;
  CHECK(read_json(prod_root + "/var/screeners/lease.json", lease) && lease["holder"] == "ai_trader");
  // switching back is one value (hot): rules takes the lease, ai_trader is refused
  doc["active"] = "rules";
  atomic_write(prod_root + "/etc/screeners.json", doc.dump(1));
  CHECK(!screener_lease(OSA_BUILD_REPO, prod_root, "ai_trader", now + 120, &why));
  CHECK(screener_lease(OSA_BUILD_REPO, prod_root, "rules", now + 120, &why));
  // a bad data-root registry: the repo's is used, the reasons kept
  atomic_write(prod_root + "/etc/screeners.json", "{\"schema\": \"screeners/1\", \"active\": \"zzz\", \"screeners\": []}");
  reg = load_screeners(OSA_BUILD_REPO, prod_root);
  CHECK(reg.path == std::string(OSA_BUILD_REPO) + "/etc/screeners.json" && !reg.errors.empty() && reg.active == "rules");
}
