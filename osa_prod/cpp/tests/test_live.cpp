// SPDX-License-Identifier: GPL-3.0-or-later
// Live protection (docs/live_path.md): PROD needs a complete etc/live_limits.json, a core only tightens a ceiling,
// the circuit breaker (cancel, flatten, no new entry, alert), an entry without a stop refused, the resting stop
// rule, the rate limits, HALT, promotion (a record, never the switch), the gate, and a broker change only when flat.
// Every file is a temp copy; nothing here reaches a broker.
#include <filesystem>

#include "broker_switches.h"
#include "live_guard.h"
#include "live_limits.h"
#include "scenario.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

static J full_limits() {
  return J{{"max_position_dollars", 1000}, {"max_total_exposure", 3000}, {"max_risk_per_trade", 50},
           {"max_daily_loss", 100},        {"max_drawdown_from_peak", 150}, {"min_price", 1},
           {"max_price", 100},             {"max_shares", 500},            {"max_open_positions", 2},
           {"max_orders_per_minute", 5},   {"max_orders_per_day", 10}};
}

static void write(const std::string &path, const J &j) { atomic_write(path, j.dump(1) + "\n"); }

static J paper_core(const std::string &name) {
  return J{{"name", name}, {"run_mode", "paper"}, {"broker", "alpaca"}, {"model", "sip_rules"},
           {"settings", {{"max_position_dollars", 2000}, {"max_risk_per_trade", 40}, {"max_daily_loss", 300}}}};
}

static CoreConfig load(const J &j) {
  CoreConfig c;
  std::vector<std::string> e;
  if(!load_core_config(j, c, e))
    for(auto &x : e) std::cout << "load: " << x << "\n";
  return c;
}

static bool has(const std::string &s, const std::string &w) { return s.find(w) != std::string::npos; }

TEST(missing_or_incomplete_live_limits_refuses_prod) {
  std::string root = osa_test::scratch("live_lim");
  CoreConfig c = load(paper_core("p1"));
  ProdDecision d = prod_gate(c, root);
  CHECK(d.prod && d.refuse);
  CHECK(has(d.reason, "is missing"));
  J l = full_limits();
  l.erase("max_shares");
  write(live_limits_path(root), l);
  d = prod_gate(c, root);
  CHECK(d.refuse && has(d.reason, "max_shares: missing"));
  l = full_limits();
  l["max_daily_loss"] = 0;
  write(live_limits_path(root), l);
  CHECK(has(prod_gate(c, root).reason, "max_daily_loss: must be a number above 0"));
  atomic_write(live_limits_path(root), "{not json");
  CHECK(prod_gate(c, root).refuse);
  l = full_limits();
  l["account_id"] = 5;
  write(live_limits_path(root), l);
  CHECK(has(prod_gate(c, root).reason, "no key or account detail"));
  // the core host refuses the core (it never runs) and names why
  write(live_limits_path(root), full_limits());
  l.erase("account_id");
  l.erase("max_price");
  write(live_limits_path(root), l);
  write(root + "/cores/p1/core.json", paper_core("p1"));
  CoreHost host(root, false);
  auto ch = host.begin_cycle(scen::at(9, 0));
  CHECK_EQ(ch.size(), size_t(1));
  CHECK_EQ(ch[0].action, std::string("refused"));
  CHECK(has(ch[0].detail, "max_price: missing"));
  CHECK(host.running().empty());
  // virtual cores never need the file
  CHECK(!prod_gate(load(J{{"name", "v1"}, {"model", "sip_rules"}}), root).refuse);
}

TEST(core_can_only_tighten_a_ceiling) {
  LiveLimits l;
  std::vector<std::string> e;
  std::string root = osa_test::scratch("live_tight");
  write(live_limits_path(root), full_limits());
  CHECK(load_live_limits(live_limits_path(root), l, e));
  J j = paper_core("p2");
  j["settings"]["min_price"] = 0.5;            // lower than the floor: the floor wins
  j["settings"]["max_open_positions"] = 1;     // stricter: kept
  j["live"] = J{{"max_orders_per_minute", 50}, {"max_orders_per_day", 3}};
  CoreConfig c = load(j);
  ProdLimits p = effective_limits(c, l);
  CHECK_EQ(p.trade.max_position_dollars, 1000.0);   // core 2000 (build ceiling 2500) -> the owner's 1000
  CHECK_EQ(p.trade.max_risk_per_trade, 40.0);       // the core's own is stricter
  CHECK_EQ(p.trade.max_daily_loss, 100.0);
  CHECK_EQ(p.trade.min_price, 1.0);
  CHECK_EQ(p.trade.max_price, 100.0);   // the core sets none (0): the owner's ceiling still applies for real money
  CHECK_EQ(p.trade.max_shares, 500LL);
  CHECK_EQ(p.trade.max_open_positions, 1);
  CHECK_EQ(p.trade.max_total_exposure, 3000.0);
  CHECK_EQ(p.max_orders_per_minute, 5);
  CHECK_EQ(p.max_orders_per_day, 3);
  CHECK_EQ(p.max_drawdown_from_peak, 150.0);
  CHECK(!over_ceiling(c, l).empty());   // promote lists what the core asked over a ceiling
  {
    bool none = false;
    for(const std::string &x : over_ceiling(c, l)) none = none || x.find("max_price: the core asks none") != std::string::npos;
    CHECK(none);
  }
  // the core host runs it under the effective values
  write(root + "/cores/p2/core.json", j);
  CoreHost host(root, false);
  host.begin_cycle(scen::at(9, 0));
  CHECK(host.core("p2") && host.core("p2")->good);
  CHECK_EQ(host.core("p2")->cfg.trade.max_position_dollars, 1000.0);
}

TEST(settings_prod_rules) {
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(!load_core_config(J{{"name", "a"}, {"model", "sip_rules"}, {"run_mode", "paper"}}, c, e));   // no broker
  J s = paper_core("s");
  s["broker"] = "schwab";
  CHECK(!load_core_config(s, c, e));   // no paper account at Schwab
  bool named = false;
  for(auto &x : e) named = named || has(x, "has no paper account");
  CHECK(named);
  s["run_mode"] = "live";
  CHECK(load_core_config(s, c, e));
  CHECK(!load_core_config(J{{"name", "a"}, {"model", "sip_rules"}, {"broker", "alpaca"}}, c, e));   // virtual + broker
  CHECK(!load_core_config(J{{"name", "a"}, {"model", "sip_rules"}, {"broker", "nope"}, {"run_mode", "live"}}, c, e));
  CHECK(!load_core_config(J{{"name", "a"}, {"model", "sip_rules"}, {"live", {{"max_orders_per_day", 1}}}}, c, e));
}

// A venue with the guard and no broker: sends are recorded, fills are injected by the test
struct GuardVenue : OrderVenue {
  explicit GuardVenue(GuardOptions o) : g(std::move(o)) {}
  LiveGuard g;
  std::vector<Order> sent;
  int cancels = 0;
  std::string pre_submit(const OrderIntent &o, const Session &s, Ts now) override { return g.check(o, s, now); }
  std::string send(const Order &o, Session &, Ts now) override {
    if(!g.count_send("place", o.in, "c" + std::to_string(o.id), now)) return "not logged";
    sent.push_back(o);
    return "";
  }
  bool cancel(const Order &o, Session &, Ts now) override {
    g.count_send("cancel", o.in, "c" + std::to_string(o.id), now);
    cancels++;
    return true;
  }
  std::vector<Fill> poll(Session &s, Ts now, const std::map<std::string, Px> &last) override {
    g.on_cycle(s, now, last);
    return {};
  }
  std::string describe() const override { return "test"; }
};

static OrderIntent entry(const std::string &sym, double price, Qty q, double stop) {
  OrderIntent o;
  o.symbol = sym;
  o.side = Side::Buy;
  o.type = OrderType::Limit;
  o.limit = px(price);
  o.qty = q;
  o.purpose = Purpose::Entry;
  o.risk_stop = px(stop);
  o.tag = "b1";
  return o;
}

static OrderIntent stop_order(const std::string &sym, double stop, Qty q) {
  OrderIntent o;
  o.symbol = sym;
  o.side = Side::Sell;
  o.type = OrderType::Stop;
  o.stop = px(stop);
  o.qty = q;
  o.purpose = Purpose::Stop;
  o.tag = "sl";
  return o;
}

struct Rig {
  std::string root;
  CoreConfig cfg;
  std::unique_ptr<Session> s;
  std::unique_ptr<GuardVenue> v;
  explicit Rig(const std::string &name, J limits = full_limits(), J settings = J::object()) {
    root = osa_test::scratch(name);
    write(live_limits_path(root), limits);
    J core = paper_core(name);
    for(auto it = settings.begin(); it != settings.end(); ++it) core["settings"][it.key()] = it.value();
    cfg = load(core);
    LiveLimits l;
    std::vector<std::string> e;
    load_live_limits(live_limits_path(root), l, e);
    GuardOptions o;
    o.root = root;
    o.core = name;
    o.account = "test/paper";
    o.cfg = cfg;
    o.limits = effective_limits(cfg, l);
    cfg.trade = o.limits.trade;
    s = std::make_unique<Session>(cfg, "", scen::day());
    v = std::make_unique<GuardVenue>(o);
    s->set_venue(v.get());
  }
  int alerts(const std::string &w) {
    int n = 0;
    for(const J &a : read_jsonl(root + "/var/alerts.jsonl"))
      if(has(a.value("key", ""), w)) n++;
    return n;
  }
};

TEST(entry_without_a_stop_refused_in_prod_only) {
  Rig r("live_nostop");
  SubmitResult x = r.s->submit(entry("AAA", 10, 10, 0), scen::at(10, 0));
  CHECK(!x.ok);
  CHECK(has(x.reason, "without a stop"));
  CHECK(r.v->sent.empty());
  CHECK(r.s->submit(entry("AAA", 10, 10, 9.8), scen::at(10, 0)).ok);
  CHECK_EQ(r.v->sent.size(), size_t(1));
  // virtual: nothing of this (no stop needed, no ceiling)
  CoreConfig vc = load(J{{"name", "v"}, {"model", "sip_rules"}});
  Session vs(vc, "", scen::day());
  CHECK(vs.submit(entry("AAA", 10, 10, 0), scen::at(10, 0)).ok);
  // outside the regular session the broker can't hold a stop: no entry
  Rig e("live_ext");
  CHECK(has(e.v->g.check(entry("BBB", 10, 10, 9.8), *e.s, scen::at(8, 0)), "outside the regular session"));
}

TEST(breaker_trips_on_daily_loss_cancels_flattens_blocks_alerts) {
  Rig r("live_breaker");
  Ts t = scen::at(10, 0);
  auto e1 = r.s->submit(entry("AAA", 10, 50, 9.5), t);
  CHECK(e1.ok);
  CHECK(r.s->submit(entry("BBB", 20, 10, 19.5), t).ok);   // still working when the breaker trips
  bool ok = false;
  r.s->external_fill(e1.id, 50, px(10), t + 30, true, &ok);
  CHECK(ok);
  CHECK(r.s->submit(stop_order("AAA", 9.5, 50), t + 30).ok);
  r.s->cycle(t + 60, {{"AAA", px(9.6)}});                 // -20: fine
  CHECK(!r.v->g.tripped());
  r.s->cycle(t + 120, {{"AAA", px(7.9)}});                // -105 (gapped through the stop): over max_daily_loss 100
  CHECK(r.v->g.tripped());
  CHECK(has(r.v->g.trip_reason(), "max_daily_loss"));
  CHECK_EQ(r.v->cancels, 2);                              // the working entry and the stop
  bool flat_sent = false;
  for(const Order &o : r.v->sent) flat_sent = flat_sent || (o.in.purpose == Purpose::Flatten && o.in.qty == 50);
  CHECK(flat_sent);
  CHECK_EQ(r.alerts("breaker"), 1);
  SubmitResult again = r.s->submit(entry("CCC", 10, 5, 9.9), t + 180);
  CHECK(!again.ok && has(again.reason, "breaker tripped"));
}

TEST(breaker_trips_on_drawdown_from_peak) {
  Rig r("live_dd", [] { J l = full_limits(); l["max_daily_loss"] = 1000; l["max_drawdown_from_peak"] = 30; return l; }());
  Ts t = scen::at(10, 0);
  auto e1 = r.s->submit(entry("AAA", 10, 50, 9.5), t);
  r.s->external_fill(e1.id, 50, px(10), t + 30, true);
  r.s->submit(stop_order("AAA", 9.5, 50), t + 30);
  r.s->cycle(t + 60, {{"AAA", px(10.8)}});   // +40: the peak
  CHECK(!r.v->g.tripped());
  r.s->cycle(t + 120, {{"AAA", px(10.15)}}); // +7.5: 32.5 under the peak
  CHECK(r.v->g.tripped());
  CHECK(has(r.v->g.trip_reason(), "max_drawdown_from_peak"));
}

TEST(rate_limits_refuse_orders_but_never_a_stop) {
  J l = full_limits();
  l["max_orders_per_minute"] = 2;
  l["max_orders_per_day"] = 2;
  l["max_open_positions"] = 3;
  Rig r("live_rate", l);
  Ts t = scen::at(10, 0);
  CHECK(r.s->submit(entry("A", 10, 1, 9.9), t).ok);
  CHECK(r.s->submit(entry("B", 10, 1, 9.9), t).ok);
  SubmitResult c = r.s->submit(entry("C", 10, 1, 9.9), t);
  CHECK(!c.ok && has(c.reason, "max_orders_per_minute"));
  auto fa = r.s->open_orders("A")[0]->id;
  r.s->external_fill(fa, 1, px(10), t + 10, true);
  CHECK(r.s->submit(stop_order("A", 9.9, 1), t + 10).ok);   // a stop is never refused by a rate limit
  SubmitResult d = r.s->submit(entry("C", 10, 1, 9.9), t + 120);   // a new minute, but the day's entries are used
  CHECK(!d.ok && has(d.reason, "max_orders_per_day"));
  // the counts come from the shared log: a second guard on the same account sees them
  GuardOptions o;
  o.root = r.root;
  o.core = "other";
  o.account = "test/paper";
  o.limits = r.v->g.limits();
  LiveGuard other(o);
  CHECK(has(other.check(entry("E", 10, 1, 9.9), *r.s, t + 300), "max_orders_per_day"));
}

TEST(position_without_a_resting_stop_gets_one) {
  Rig r("live_guardsl");
  Ts t = scen::at(10, 0);
  auto e1 = r.s->submit(entry("AAA", 10, 20, 9.6), t);
  r.s->external_fill(e1.id, 20, px(10), t + 30, true);
  r.s->cycle(t + 60, {{"AAA", px(10)}});    // first cycle without a stop: the executor's turn
  CHECK(r.s->open_orders("AAA").empty());
  r.s->cycle(t + 120, {{"AAA", px(10)}});   // still none: the guard places it at the entry's stop
  auto open = r.s->open_orders("AAA");
  CHECK_EQ(open.size(), size_t(1));
  CHECK(open[0]->in.type == OrderType::Stop && open[0]->in.stop == px(9.6) && open[0]->in.qty == 20);
  CHECK_EQ(open[0]->in.tag, std::string("guard_sl"));
  CHECK_EQ(r.alerts("no_stop"), 1);
}

TEST(halt_refuses_entries_and_lets_stops_go) {
  Rig r("live_halt");
  std::string err;
  Ts t = scen::at(10, 0);
  auto e1 = r.s->submit(entry("AAA", 10, 20, 9.6), t);
  CHECK(e1.ok);
  CHECK(set_halt(r.root, "test", t, err));
  SubmitResult x = r.s->submit(entry("BBB", 10, 20, 9.6), t + 5);
  CHECK(!x.ok && has(x.reason, "HALT"));
  r.s->external_fill(e1.id, 10, px(10), t + 10, false);   // a partial fill of the working entry
  CHECK(r.s->submit(stop_order("AAA", 9.6, 10), t + 10).ok);
  r.s->cycle(t + 60, {{"AAA", px(10)}});                   // the working entry (10 left) is cancelled
  bool entry_open = false;
  for(const Order *o : r.s->open_orders("AAA")) entry_open = entry_open || o->in.purpose == Purpose::Entry;
  CHECK(!entry_open);
  CHECK(!clear_halt(r.root, "yes", t, err));
  CHECK(clear_halt(r.root, "RESUME", t, err));
  CHECK(!halt_on(r.root));
}

TEST(promote_writes_a_record_and_never_the_switch) {
  std::string root = osa_test::scratch("live_promote");
  write(root + "/cores/p3/core.json", paper_core("p3"));
  PromoteResult r = promote_core(OSA_BUILD_REPO, root, "p3", "2026-12-14", "2026-12-14T10:00:00");
  CHECK(!r.ok);   // no live_limits yet
  CHECK(r.record.empty());
  write(live_limits_path(root), full_limits());
  J j = paper_core("p3");
  j["settings"] = J{{"max_position_dollars", 900}, {"max_risk_per_trade", 40}, {"max_daily_loss", 80},
                    {"max_total_exposure", 2000}, {"max_open_positions", 2}, {"max_shares", 400},
                    {"min_price", 2}, {"max_price", 50}};   // within every ceiling
  write(root + "/cores/p3/core.json", j);
  r = promote_core(OSA_BUILD_REPO, root, "p3", "2026-12-14", "2026-12-14T10:00:00");
  for(auto &c : r.checks)
    if(!c.ok) std::cout << "check " << c.name << ": " << c.detail << "\n";
  CHECK(r.ok);
  CHECK(fs::exists(root + "/cores/p3/promotions/2026-12-14.json"));
  CHECK(!fs::exists(live_switch_path(root)));
  CHECK_EQ(latest_promotion(root, "p3"), std::string("2026-12-14"));
  CoreConfig c = load(j);
  ProdDecision d = prod_gate(c, root);
  CHECK(!d.refuse && !d.use_broker);   // promoted, but the owner's switch is off
  CHECK(has(d.reason, "no live switch file"));
  write(live_switch_path(root), J{{"p3", "live"}});
  d = prod_gate(c, root);
  CHECK(d.use_broker && d.mode == RunMode::Paper);   // run_mode paper: the lower of the two
  write(live_switch_path(root), J{{"p3", "off"}});
  CHECK(!prod_gate(c, root).use_broker);
  // not promoted: the switch alone does nothing
  write(root + "/cores/p4/core.json", paper_core("p4"));
  write(live_switch_path(root), J{{"p4", "live"}});
  CHECK(!prod_gate(load(paper_core("p4")), root).use_broker);
}

TEST(promote_checks_the_regime_and_the_gate) {
  std::string root = osa_test::scratch("live_promote_rg");
  write(live_limits_path(root), full_limits());
  J j = paper_core("p5");
  j["settings"] = J{{"max_position_dollars", 900}, {"max_risk_per_trade", 40}, {"max_daily_loss", 80},
                    {"max_total_exposure", 2000}, {"max_open_positions", 2}, {"max_shares", 400},
                    {"min_price", 2}, {"max_price", 50}};
  j["regime"] = "bull";
  write(root + "/cores/p5/core.json", j);
  PromoteOptions o;
  o.regime_known = true;
  o.market_regime = "bear";
  PromoteResult r = promote_core(OSA_BUILD_REPO, root, "p5", "2026-12-14", "2026-12-14T10:00:00", o);
  CHECK(!r.ok);   // a bull core in a bear market
  CHECK(r.record.empty());
  bool named = false;
  for(auto &c : r.checks) named = named || (c.name == "regime matches the market" && !c.ok && has(c.detail, "--override"));
  CHECK(named);
  // the gate record missing: a warning, not a refusal
  bool warned = false;
  for(auto &c : r.checks) warned = warned || (c.name == "go-live gate" && c.ok && c.warn);
  CHECK(warned);
  // --override "reason": promoted, the reason in the record
  o.override_reason = "owner: bull core tested through the bear week";
  r = promote_core(OSA_BUILD_REPO, root, "p5", "2026-12-14", "2026-12-14T10:00:00", o);
  CHECK(r.ok);
  J rec;
  CHECK(read_json(r.record, rec));
  CHECK_EQ(rec.value("override", ""), o.override_reason);
  CHECK_EQ(rec.value("market_regime", ""), std::string("bear"));
  // a matching regime needs no override; "any" matches everything; an unknown market matches only "any"
  std::string d;
  CHECK(promote_regime_matches("bull", "bull", d));
  CHECK(promote_regime_matches("any", "bear", d));
  CHECK(promote_regime_matches("", "", d));
  CHECK(!promote_regime_matches("bull", "", d));
  CHECK(!promote_regime_matches("sideways", "bull", d));
  // the gate fails (two red weeks): refused, and --override does not lift it
  write(root + "/cores/p5/var/gate.json", J{{"pass", false}, {"reason", "two red weeks in a row"}});
  r = promote_core(OSA_BUILD_REPO, root, "p5", "2026-12-15", "2026-12-15T10:00:00", o);
  CHECK(!r.ok);
  CHECK(!fs::exists(root + "/cores/p5/promotions/2026-12-15.json"));
  write(root + "/cores/p5/var/gate.json", J{{"status", "red"}});
  CHECK_EQ(promote_gate_state(root, "p5", d), -1);
  atomic_write(root + "/cores/p5/var/gate.json", "{not json");
  CHECK_EQ(promote_gate_state(root, "p5", d), -1);   // unreadable: fail closed
  write(root + "/cores/p5/var/gate.json", J{{"pass", true}});
  CHECK_EQ(promote_gate_state(root, "p5", d), 1);
  o.market_regime = "bull";
  o.override_reason.clear();
  r = promote_core(OSA_BUILD_REPO, root, "p5", "2026-12-15", "2026-12-15T10:00:00", o);
  CHECK(r.ok);
  // a bad regime value is refused by the loader
  CoreConfig c;
  std::vector<std::string> e;
  J bad = j;
  bad["regime"] = "up";
  CHECK(!load_core_config(bad, c, e));
}

TEST(broker_change_waits_until_flat) {
  std::string root = osa_test::scratch("live_flat");
  write(live_limits_path(root), full_limits());
  CoreConfig v = load(J{{"name", "fl"}, {"model", "sip_rules"}});
  struct Nop : Strategy {
    std::string name() const override { return "nop"; }
  } nop;
  struct Feed : ConfigFeed {
    bool give = false;
    CoreConfig next;
    bool poll(Ts, CoreConfig &cfg, J &changes) override {
      if(!give) return false;
      give = false;
      cfg = next;
      changes = J::array();
      return true;
    }
  } feed;
  DayRunner run(v, scen::day(), "", &nop, &feed, true);
  int switched = 0;
  run.on_broker_change([&](const CoreConfig &) { switched++; });
  run.session().submit(entry("AAA", 10, 10, 9.8), scen::at(10, 0));   // a working order: not flat
  feed.next = load(paper_core("fl"));
  feed.give = true;
  run.minute(600, {}, {});
  CHECK(run.broker_change_pending());
  CHECK(run.session().config().broker == BrokerName::Virtual);
  CHECK_EQ(switched, 0);
  run.session().cancel(run.session().open_orders()[0]->id, scen::at(10, 1), "test");
  run.minute(601, {}, {});
  CHECK(!run.broker_change_pending());
  CHECK(run.session().config().broker == BrokerName::Alpaca);
  CHECK_EQ(switched, 1);
}

TEST_MAIN()
