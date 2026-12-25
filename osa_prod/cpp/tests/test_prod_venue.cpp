// SPDX-License-Identifier: GPL-3.0-or-later
// test_prod_venue.cpp: a PROD core's broker account as its order venue (prod_venue.h), on the recorded Alpaca API
// (broker_sim.h): sends with deterministic ids, fills and partials into the journal, cancel, reject, a lost
// answer, a restart that never sends twice, the positions reconcile, the owner's switch, one core per account,
// and the gate (no venue unless PROD + limits + promotion + switch; an error, never a silent virtual fallback).
#include <cmath>
#include <filesystem>

#include "api_rest.h"
#include "broker_sim.h"
#include "broker_switches.h"
#include "executor.h"
#include "ext_exit.h"
#include "live_limits.h"
#include "feeds_registry.h"
#include "prod_venue.h"
#include "scenario.h"
#include "sip_manager.h"
#include "test_main.h"

using namespace osa;
namespace ba = osa::brokerapi;
namespace fs = std::filesystem;

static void write(const std::string &path, const J &j) { atomic_write(path, j.dump(1) + "\n"); }
static bool has(const std::string &s, const std::string &w) { return s.find(w) != std::string::npos; }

static J limits() {
  return J{{"max_position_dollars", 1000}, {"max_total_exposure", 3000}, {"max_risk_per_trade", 50},
           {"max_daily_loss", 100},        {"max_drawdown_from_peak", 150}, {"min_price", 1},
           {"max_price", 100},             {"max_shares", 500},            {"max_open_positions", 2},
           {"max_orders_per_minute", 10},  {"max_orders_per_day", 50}};
}

static J core_json(const std::string &name, const std::string &broker = "alpaca") {
  return J{{"name", name}, {"run_mode", "paper"}, {"broker", broker}, {"model", "sip_rules"},
           {"settings", {{"max_position_dollars", 900}, {"max_risk_per_trade", 40}, {"max_daily_loss", 80},
                         {"max_total_exposure", 2000}, {"max_open_positions", 2}, {"max_shares", 400},
                         {"min_price", 2}, {"max_price", 50}}}};
}

static CoreConfig load(const J &j) {
  CoreConfig c;
  std::vector<std::string> e;
  if(!load_core_config(j, c, e))
    for(auto &x : e) std::cout << "load: " << x << "\n";
  return c;
}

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

// One PROD core on the recorded Alpaca paper account
struct Rig {
  std::string root, folder, name;
  sim::SimBook *book;
  CoreConfig cfg;
  std::unique_ptr<Session> s;
  std::unique_ptr<ProdVenue> v;
  std::function<ba::Reply(const std::string &, const std::string &)> intercept;   // a failure before the API
  Rig(const std::string &n, sim::SimBook &b, std::string r = "") : name(n), book(&b) {
    root = r.empty() ? osa_test::scratch(n) : r;
    folder = root + "/cores/" + n + "/days/2026-12-11";
    fs::create_directories(folder);
    write(live_limits_path(root), limits());
    J sw;
    read_json(live_switch_path(root), sw);
    if(!sw.is_object()) sw = J::object();
    sw[n] = "paper";   // the owner's switch on (the gate is tested on its own below)
    write(live_switch_path(root), sw);
    cfg = load(core_json(n));
  }
  std::unique_ptr<ba::ApiBroker> broker() {
    auto inner = sim::alpaca(*book, "https://paper-api.alpaca.markets");   // public-endpoint: Alpaca (test)
    ba::Transport t = [this, inner](const std::string &m, const std::string &u, const ba::Headers &h, const std::string &body,
                                    const std::string &ct) {
      if(intercept) {
        ba::Reply r = intercept(m, u);
        if(r.status != -1) return r;
      }
      return inner(m, u, h, body, ct);
    };
    auto b = std::make_unique<ba::AlpacaBroker>(ba::Mode::Paper, "AKSIMKEY0001", "SIMSECRETalpaca99", t, root + "/brokers/alpaca/paper");
    b->budget().now = [x = 0.0]() mutable { return x += 10; };   // the call budget never runs dry here
    return b;
  }
  // recover: the session reads its journal back before the venue starts (a restart that recovered the day)
  std::function<Ts()> clock;
  std::string start(bool replaying = false, bool recover = false) {
    LiveLimits l;
    std::vector<std::string> e;
    load_live_limits(live_limits_path(root), l, e);
    ProdLimits pl = effective_limits(cfg, l);
    cfg.trade = pl.trade;
    s = std::make_unique<Session>(cfg, folder, scen::day());
    if(recover) s->recover();
    VenueOptions o;
    o.root = root;
    o.folder = folder;
    o.clock = clock;
    v = std::make_unique<ProdVenue>(cfg, broker(), pl, o);
    std::string why = v->start(*s, replaying);
    if(why.empty()) s->set_venue(v.get());
    return why;
  }
  void stop() {
    s.reset();
    v.reset();
  }
  std::string cid(std::uint64_t id) { return v->cid_of(id); }
  int alerts(const std::string &w) {
    int n = 0;
    for(const J &a : read_jsonl(root + "/var/alerts.jsonl"))
      if(has(a.value("key", ""), w)) n++;
    return n;
  }
  Qty qty(const std::string &sym) {
    auto it = s->day_state().positions.find(sym);
    return it == s->day_state().positions.end() ? 0 : it->second.qty;
  }
};

static void allow(const std::string &root, const std::string &core, const std::string &broker = "alpaca") {
  write(root + "/cores/" + core + "/core.json", core_json(core, broker));
  PromoteResult r = promote_core(OSA_BUILD_REPO, root, core, "2026-12-11", "2026-12-11T08:00:00");
  for(auto &c : r.checks)
    if(!c.ok) std::cout << "promote " << c.name << ": " << c.detail << "\n";
  write(live_switch_path(root), J{{core, "paper"}});
}

TEST(client_order_ids_are_deterministic_and_short) {
  std::string a = client_order_id("pv_core", scen::day(), "ABCD", "b1", 0);
  CHECK_EQ(a, client_order_id("pv_core", scen::day(), "ABCD", "b1", 0));
  CHECK(a != client_order_id("pv_core", scen::day(), "ABCD", "b1", 1));
  CHECK(a != client_order_id("other", scen::day(), "ABCD", "b1", 0));
  CHECK(a.rfind("op261211", 0) == 0);
  CHECK(a.size() <= 32);
  std::string l = client_order_id("pv_core", scen::day(), "LONGSYMBOL", "very_long_tag_name", 123);
  CHECK(l.size() <= 32);
  for(char c : l) CHECK(std::isalnum(static_cast<unsigned char>(c)));
}

TEST(send_fills_and_partials_reach_the_journal) {
  sim::SimBook book;
  Rig r("pv_fill", book);
  CHECK_EQ(r.start(), std::string());
  Ts t = scen::at(10, 0);
  SubmitResult x = r.s->submit(entry("ABCD", 10, 10, 9.8), t);
  CHECK(x.ok);
  CHECK_EQ(book.places, 1);
  std::string cid = r.cid(x.id);
  CHECK(!cid.empty());
  CHECK_EQ(book.orders.begin()->second.cid, cid);
  J ids;
  CHECK(read_json(r.folder + "/broker_orders.json", ids));
  CHECK_EQ(ids[cid].value("state", ""), std::string("sent"));
  CHECK(r.s->cycle(t + 60, {{"ABCD", px(10)}}).empty());   // no virtual fill in PROD
  book.fill(book.by_cid(cid), 4, 10.0);
  auto f = r.s->cycle(t + 120, {{"ABCD", px(10)}});
  CHECK_EQ(f.size(), size_t(1));
  if(!f.empty()) CHECK_EQ(f[0].qty, Qty(4));
  CHECK_EQ(r.qty("ABCD"), Qty(4));
  book.fill(book.by_cid(cid), 6, 9.9);
  f = r.s->cycle(t + 180, {{"ABCD", px(10)}});
  CHECK_EQ(f.size(), size_t(1));
  if(!f.empty()) {
    CHECK_EQ(f[0].qty, Qty(6));
    CHECK_EQ(f[0].price, px(9.9));   // the increment's own price, from the broker's averages
  }
  CHECK_EQ(r.qty("ABCD"), Qty(10));
  CHECK(r.s->open_orders("ABCD").empty() || r.s->open_orders("ABCD")[0]->in.type == OrderType::Stop);
  int fills = 0;
  for(const J &j : read_jsonl(r.folder + "/journal.jsonl")) fills += j.value("type", "") == "fill";
  CHECK_EQ(fills, 2);
  CHECK(!r.v->guard().blocked());   // the books and the account agree
}

TEST(cancel_and_reject) {
  sim::SimBook book;
  Rig r("pv_cancel", book);
  r.start();
  Ts t = scen::at(10, 0);
  SubmitResult x = r.s->submit(entry("ABCD", 10, 10, 9.8), t);
  CHECK(r.s->cancel(x.id, t + 30, "test"));
  CHECK_EQ(book.orders[book.by_cid(r.cid(x.id))].status, std::string("cancelled"));
  CHECK(r.s->open_orders().empty());
  book.reject_next = true;
  SubmitResult y = r.s->submit(entry("EFGH", 10, 10, 9.8), t + 60);
  CHECK(!y.ok);
  CHECK(has(y.reason, "reject"));
  CHECK(r.s->open_orders().empty());
}

// A453 (L2): a buy that filled while it was being cancelled is handed to the strategy by the next poll
TEST(a453_a_fill_found_by_a_cancel_reaches_the_strategy) {
  sim::SimBook book;
  Rig r("pv_late", book);
  r.start();
  Ts t = scen::at(10, 0);
  SubmitResult x = r.s->submit(entry("ABCD", 10, 10, 9.8), t);
  book.fill(book.by_cid(r.cid(x.id)), 10, 10.0);
  r.s->cancel(x.id, t + 30, "test");
  CHECK_EQ(r.qty("ABCD"), Qty(10));
  auto f = r.s->cycle(t + 60, {{"ABCD", px(10)}});
  CHECK(f.size() == 1 && f[0].qty == 10 && f[0].side == Side::Buy);
  CHECK(r.s->cycle(t + 120, {{"ABCD", px(10)}}).empty());   // once
}

// A452 (L11): a fill reported without a price is booked at the order's limit, never at $0
TEST(a452_a_fill_without_a_price_is_not_booked_at_zero) {
  sim::SimBook book;
  Rig r("pv_noprice", book);
  r.start();
  Ts t = scen::at(10, 0);
  SubmitResult x = r.s->submit(entry("ABCD", 10, 10, 9.8), t);
  book.fill(book.by_cid(r.cid(x.id)), 10, 0.0);
  auto f = r.s->cycle(t + 60, {{"ABCD", px(9.95)}});
  CHECK(f.size() == 1 && f[0].price == px(10));
  CHECK_EQ(r.s->day_state().positions.at("ABCD").cost, px(10) * 10);
  CHECK_EQ(r.alerts("fill_no_price"), 1);
}

// A454 (L12): "suspended" and "stopped" are not over: the order stays booked and its later fill counts
TEST(a454_a_suspended_order_still_fills) {
  sim::SimBook book;
  Rig r("pv_susp", book);
  std::string say;
  r.intercept = [&](const std::string &m, const std::string &u) {
    ba::Reply x;
    x.status = -1;
    if(m == "GET" && !say.empty() && has(u, "/v2/orders") && !book.orders.empty()) {
      J o = sim::alpaca_order(book.orders.begin()->second);
      o["status"] = say;
      return sim::json_reply(200, o);
    }
    return x;
  };
  r.start();
  Ts t = scen::at(10, 0);
  SubmitResult x = r.s->submit(entry("ABCD", 10, 10, 9.8), t);
  for(const char *w : {"suspended", "stopped"}) {
    say = w;
    r.s->cycle(t + 60, {{"ABCD", px(10)}});
    CHECK_EQ(r.s->open_orders("ABCD").size(), size_t(1));
  }
  say.clear();
  book.fill(book.by_cid(r.cid(x.id)), 10, 10.0);
  r.s->cycle(t + 120, {{"ABCD", px(10)}});
  CHECK_EQ(r.qty("ABCD"), Qty(10));
}

// A456 (L9): 2,000 of cash; 900 of ABCD bought and sold for 900: 1,100 is settled. A buy of 900 goes, then one of 300 not
TEST(a456_cash_from_a_sale_is_not_spent_the_same_day) {
  sim::SimBook book;
  Rig r("pv_settle", book);
  r.cfg.trade.virtual_cash = 2000;
  r.start();
  Ts t = scen::at(10, 0);
  SubmitResult x = r.s->submit(entry("ABCD", 10, 90, 9.9), t);
  book.fill(book.by_cid(r.cid(x.id)), 90, 10.0);
  r.s->cycle(t + 60, {{"ABCD", px(10)}});
  OrderIntent o;
  o.symbol = "ABCD";
  o.side = Side::Sell;
  o.type = OrderType::Market;
  o.qty = 90;
  o.purpose = Purpose::Exit;
  o.tag = "x";
  SubmitResult y = r.s->submit(o, t + 90);
  CHECK(y.ok);
  book.fill(book.by_cid(r.cid(y.id)), 90, 10.0);
  r.s->cycle(t + 120, {{"ABCD", px(10)}});
  CHECK_EQ(r.qty("ABCD"), Qty(0));
  CHECK_EQ(r.s->day_state().sold, px(900));
  CHECK(r.s->submit(entry("EFGH", 10, 90, 9.9), t + 180).ok);
  SubmitResult z = r.s->submit(entry("IJKL", 10, 30, 9.9), t + 200);
  CHECK(!z.ok);
  CHECK(has(z.reason, "settled cash"));
}

// A457 (L6): a restart runs the day again and decides an entry it did not make live: not sent for a past minute; a
// new minute's entry is
TEST(a457_a_replayed_entry_of_a_past_minute_is_not_sent) {
  sim::SimBook book;
  Rig r("pv_replay", book);
  r.clock = [] { return scen::at(11, 0); };
  r.start(true);
  SubmitResult x = r.s->submit(entry("ABCD", 10, 10, 9.8), scen::at(10, 0));
  CHECK(!x.ok);
  CHECK(has(x.reason, "past minute"));
  CHECK_EQ(book.places, 0);
  CHECK(r.s->submit(entry("EFGH", 10, 10, 9.8), scen::at(10, 59)).ok);
  CHECK_EQ(book.places, 1);
}

TEST(a_lost_answer_is_read_again_then_ended) {
  sim::SimBook book;
  Rig r("pv_lost", book);
  r.start();
  Ts t = scen::at(10, 0);
  bool fail_post = true;
  r.intercept = [&](const std::string &m, const std::string &) {
    ba::Reply x;
    x.status = -1;
    if(m == "POST" && fail_post) {
      fail_post = false;
      x.status = 0;   // no answer: a timeout (the place never reached the broker here)
      x.error = "timeout";
    }
    return x;
  };
  SubmitResult x = r.s->submit(entry("ABCD", 10, 10, 9.8), t);
  CHECK(x.ok);                                  // kept booked: it may have been taken
  CHECK_EQ(r.s->open_orders("ABCD").size(), size_t(1));
  CHECK_EQ(r.alerts("place_unknown"), 1);
  for(int i = 1; i <= 3; i++) r.s->cycle(t + 60 * i, {{"ABCD", px(10)}});
  CHECK(r.s->open_orders("ABCD").empty());      // not at the broker after 3 reads: ended
  CHECK_EQ(book.places, 0);
}

TEST(restart_never_sends_twice) {
  sim::SimBook book;
  Rig r("pv_restart", book);
  r.start();
  Ts t = scen::at(10, 0);
  SubmitResult x = r.s->submit(entry("ABCD", 10, 10, 9.8), t);
  std::string cid = r.cid(x.id);
  CHECK_EQ(book.places, 1);
  r.stop();
  // the manager restarts: a fresh journal, the day's minutes replayed: the same decision, the same id
  fs::remove(r.folder + "/journal.jsonl");
  CHECK_EQ(r.start(true), std::string());
  SubmitResult y = r.s->submit(entry("ABCD", 10, 10, 9.8), t);
  CHECK(y.ok);
  CHECK_EQ(r.cid(y.id), cid);
  CHECK_EQ(book.places, 1);   // adopted, never sent again
  book.fill(book.by_cid(cid), 10, 10.0);
  auto f = r.s->cycle(t + 60, {{"ABCD", px(10)}});
  CHECK_EQ(f.size(), size_t(1));
  CHECK_EQ(r.qty("ABCD"), Qty(10));
  bool adopted = false;
  for(const J &j : read_jsonl(r.folder + "/journal.jsonl")) adopted = adopted || j.value("type", "") == "broker_adopted";
  CHECK(adopted);
  // a restart that recovered its journal continues the sequence: a new order gets a new id (another ticker: a
  // second buy of ABCD while it is held is refused by the one-entry rule, D20)
  r.stop();
  CHECK_EQ(r.start(false), std::string());
  CHECK(r.s->recover());
  CHECK(!r.s->submit(entry("ABCD", 10, 5, 9.8), t + 120).ok);
  SubmitResult z = r.s->submit(entry("EFGH", 10, 5, 9.8), t + 120);
  CHECK(z.ok);
  CHECK(r.cid(z.id) != cid);
  CHECK_EQ(book.places, 2);
}

TEST(reconcile_mismatch_blocks_entries_and_clears) {
  sim::SimBook book;
  Rig r("pv_recon", book);
  r.start();
  Ts t = scen::at(10, 0);
  book.pos["ZZZZ"] = 7;   // a position the books don't have (a manual trade, a missed fill)
  r.s->cycle(t, {});
  CHECK(!r.v->guard().blocked());   // once may be a race with a fill: not yet
  r.s->cycle(t + 60, {});
  CHECK(r.v->guard().blocked());
  CHECK(r.alerts("reconcile") >= 1);
  SubmitResult x = r.s->submit(entry("ABCD", 10, 10, 9.8), t + 61);
  CHECK(!x.ok);
  CHECK(has(x.reason, "differ"));
  book.pos.erase("ZZZZ");
  r.s->cycle(t + 120, {});
  CHECK(!r.v->guard().blocked());
  CHECK(r.s->submit(entry("ABCD", 10, 10, 9.8), t + 121).ok);
}

TEST(switch_off_blocks_entries_at_once) {
  sim::SimBook book;
  Rig r("pv_switch", book);
  r.start();
  write(live_switch_path(r.root), J{{"pv_switch", "paper"}});
  Ts t = scen::at(10, 0);
  r.s->cycle(t, {});
  CHECK(r.s->submit(entry("ABCD", 10, 10, 9.8), t + 1).ok);
  write(live_switch_path(r.root), J{{"pv_switch", "off"}});
  r.s->cycle(t + 60, {});
  CHECK(!r.s->submit(entry("EFGH", 10, 10, 9.8), t + 61).ok);
  write(live_switch_path(r.root), J{{"pv_switch", "paper"}});
  r.s->cycle(t + 120, {});
  CHECK(r.s->submit(entry("EFGH", 10, 10, 9.8), t + 121).ok);
}

TEST(short_sales_stay_virtual) {
  sim::SimBook book;
  Rig r("pv_short", book);
  r.cfg.trade.allow_short = true;   // the core may short (virtual); the venue still refuses the send
  r.start();
  OrderIntent o = entry("ABCD", 10, 10, 10.2);
  o.side = Side::Short;
  SubmitResult x = r.s->submit(o, scen::at(10, 0));
  CHECK(!x.ok);
  CHECK(has(x.reason, "not sent to a broker"));
  CHECK_EQ(book.places, 0);
}

TEST(halt_refuses_the_send_itself) {
  sim::SimBook book;
  Rig r("pv_halt", book);
  r.start();
  std::string err;
  CHECK(set_halt(r.root, "test", scen::at(9, 0), err));
  CHECK(!r.s->submit(entry("ABCD", 10, 10, 9.8), scen::at(10, 0)).ok);
  CHECK_EQ(book.places, 0);
}

TEST(one_prod_core_per_account) {
  sim::SimBook book;
  Rig a("pv_lock_a", book);
  CHECK_EQ(a.start(), std::string());
  Rig b("pv_lock_b", book, a.root);
  CHECK(has(b.start(), "one PROD core per broker account"));
  a.stop();
  CHECK_EQ(b.start(), std::string());
}

TEST(gate_decides_the_venue) {
  std::string root = osa_test::scratch("pv_gate");
  int made = 0;
  BrokerMaker maker = [&](const std::string &api, ba::Mode m) -> std::unique_ptr<ba::ApiBroker> {
    made++;
    CHECK_EQ(api, std::string("alpaca"));
    CHECK(m == ba::Mode::Paper);
    static sim::SimBook book;
    return std::make_unique<ba::AlpacaBroker>(m, "AKSIMKEY0001", "SIMSECRETalpaca99", sim::alpaca(book, "https://paper-api.alpaca.markets"), "");   // public-endpoint: Alpaca (test)
  };
  // virtual: the VirtualBroker, no error
  VenueChoice c = make_order_venue(load(J{{"name", "gv"}, {"model", "sip_rules"}}), root, "", OSA_BUILD_REPO, maker);
  CHECK(!c.venue && c.error.empty());
  CoreConfig p = load(core_json("gp"));
  // PROD without live_limits: refused (the core does not run)
  c = make_order_venue(p, root, "", OSA_BUILD_REPO, maker);
  CHECK(!c.venue && has(c.error, "PROD refused"));
  write(live_limits_path(root), limits());
  // limits, not promoted: virtual
  c = make_order_venue(p, root, "", OSA_BUILD_REPO, maker);
  CHECK(!c.venue && c.error.empty());
  write(live_switch_path(root), J{{"gp", "paper"}});
  c = make_order_venue(p, root, "", OSA_BUILD_REPO, maker);
  CHECK(!c.venue && c.error.empty());   // the switch alone does nothing
  CHECK_EQ(made, 0);
  allow(root, "gp");
  c = make_order_venue(p, root, "", OSA_BUILD_REPO, maker);
  CHECK(c.venue != nullptr);
  CHECK(c.error.empty());
  CHECK_EQ(made, 1);
  // promoted and switched on, but the broker can't be made (keys missing): an error, never virtual
  c = make_order_venue(p, root, "", OSA_BUILD_REPO);   // the real factory: this test's environment has no keys
  CHECK(!c.venue);
  CHECK(has(c.error, "ALPACA_PAPER_KEY_ID"));
}

// A broker account disabled in etc/feeds.json (feeds_registry.h): a promoted, switched-on paper core gets no broker and
// no key is read (the maker is not called); an error, never virtual. Enabled again: the broker is made on the next try.
TEST(disabled_broker_account_makes_no_broker) {
  std::string root = osa_test::scratch("pv_feeds");
  write(live_limits_path(root), limits());
  CoreConfig p = load(core_json("gf"));
  allow(root, "gf");
  int made = 0;
  BrokerMaker maker = [&](const std::string &, ba::Mode m) -> std::unique_ptr<ba::ApiBroker> {
    made++;
    static sim::SimBook book;
    return std::make_unique<ba::AlpacaBroker>(m, "AKSIMKEY0001", "SIMSECRETalpaca99", sim::alpaca(book, "https://paper-api.alpaca.markets"), "");   // public-endpoint: Alpaca (test)
  };
  data::FeedChange ch;
  std::string why;
  CHECK(data::set_feed(root, OSA_BUILD_REPO, "broker/alpaca", false, "account closed", "2026-12-15", ch, why));
  VenueChoice c = make_order_venue(p, root, "", OSA_BUILD_REPO, maker);
  CHECK(!c.venue);
  CHECK(has(c.error, "disabled in etc/feeds.json"));
  CHECK(has(c.error, "account closed"));
  CHECK_EQ(made, 0);
  CHECK(data::set_feed(root, OSA_BUILD_REPO, "broker/alpaca", true, "", "2026-12-15", ch, why));
  c = make_order_venue(p, root, "", OSA_BUILD_REPO, maker);   // the same process: the change is read at once
  CHECK(c.venue != nullptr);
  CHECK_EQ(made, 1);
}

// Webull, through its SDK bridge. A promoted, switched-on paper core still starts no
// bridge while the broker network switch is off (as shipped): an error, never virtual, and no process, no key handed over
TEST(webull_bridge_held_by_the_network_switch) {
  std::string root = osa_test::scratch("pv_webull");
  write(live_limits_path(root), limits());
  CoreConfig p = load(core_json("gw", "webull"));
  allow(root, "gw", "webull");
  VenueChoice c = make_order_venue(p, root, "", OSA_BUILD_REPO);   // the real factory
  CHECK(!c.venue);
  CHECK(has(c.error, "PROD webull"));
  CHECK(has(c.error, "broker network switch is off"));
  CHECK(has(c.error, "bridge not started"));
  CHECK(!fs::exists(root + "/brokers/webull/paper/bridge.log"));
}

TEST(manager_attaches_the_venue_and_never_falls_back) {
  std::string root = osa_test::scratch("pv_attach");
  struct Nop : Strategy {
    std::string name() const override { return "nop"; }
  } nop;
  struct NoFeed : ConfigFeed {
    bool poll(Ts, CoreConfig &, J &) override { return false; }
  } feed;
  ManagerOptions mo;
  mo.prod_data = root;
  mo.repo = OSA_BUILD_REPO;
  AlertLog alerts(root + "/var/alerts.jsonl");
  auto day_for = [&](const CoreConfig &cfg) {
    auto d = std::make_unique<CoreDay>();
    d->core = cfg.name;
    d->day = scen::day();
    d->folder = root + "/cores/" + cfg.name + "/2026-12-11";
    fs::create_directories(d->folder);
    d->runner = std::make_unique<DayRunner>(cfg, d->day, d->folder, &nop, &feed, true);
    return d;
  };
  // virtual: nothing attached
  CoreConfig v = load(J{{"name", "av"}, {"model", "sip_rules"}});
  auto dv = day_for(v);
  CHECK_EQ(attach_venue(*dv, v, mo, false, alerts, scen::at(9, 0)), std::string());
  CHECK(!dv->venue && !dv->runner->session().venue());
  // PROD, gated in, broker made: the ProdVenue
  write(live_limits_path(root), limits());
  allow(root, "ap");
  CoreConfig p = load(core_json("ap"));
  sim::SimBook book;
  BrokerMaker maker = [&](const std::string &, ba::Mode m) -> std::unique_ptr<ba::ApiBroker> {
    return std::make_unique<ba::AlpacaBroker>(m, "AKSIMKEY0001", "SIMSECRETalpaca99", sim::alpaca(book, "https://paper-api.alpaca.markets"), "");   // public-endpoint: Alpaca (test)
  };
  auto dp = day_for(p);
  CHECK_EQ(attach_venue(*dp, p, mo, false, alerts, scen::at(9, 0), maker), std::string());
  CHECK(dp->venue && dp->runner->session().venue() == dp->venue.get());
  CHECK(has(dp->venue->describe(), "alpaca paper"));
  dp.reset();   // releases the account lock
  // PROD, gated in, the broker can't be made (no keys here): refused, an alert, nothing virtual
  auto dr = day_for(p);
  std::string why = attach_venue(*dr, p, mo, false, alerts, scen::at(9, 0));
  CHECK(has(why, "PROD refused"));
  CHECK(dr->venue && has(dr->venue->describe(), "refused"));
  SubmitResult x = dr->runner->session().submit(entry("ABCD", 10, 10, 9.8), scen::at(10, 0));
  CHECK(!x.ok && has(x.reason, "PROD refused"));
  int n = 0;
  for(const J &a : read_jsonl(root + "/var/alerts.jsonl")) n += has(a.value("key", ""), "venue");
  CHECK_EQ(n, 1);
}

// Outside the regular session no broker here takes a market order (extended hours: limit orders only). A flatten or an
// exit sent then goes as a marketable limit with extended_hours on: the last price less 2% for a sale (the old OSA's
// ext_flatten_slippage_pct), tick-rounded. In the regular session it stays a market order. No last price known: it is
// not sent (an alert says to sell by hand), never sent as a market order the broker refuses. (Outside review
// 2026-12-15, finding 1.)
TEST(extended_hours_exit_is_a_marketable_limit) {
  sim::SimBook book;
  Rig r("pv_ext", book);
  CHECK_EQ(r.start(), std::string());
  Ts t = scen::at(10, 0);
  SubmitResult x = r.s->submit(entry("ABCD", 10, 10, 9.8), t);
  CHECK(x.ok);
  book.fill(book.by_cid(r.cid(x.id)), 10, 10.0);
  r.s->cycle(t + 60, {{"ABCD", px(10)}});
  CHECK_EQ(r.qty("ABCD"), Qty(10));
  Ts post = scen::at(17, 0);
  r.s->cycle(post, {{"ABCD", px(10.50)}});
  r.s->flatten(post, "test");
  int sells = 0;
  for(const auto &kv : book.orders) {
    const sim::SimOrder &o = kv.second;
    if(o.side != "sell" || o.type == "stop" || o.status == "cancelled") continue;
    sells++;
    CHECK_EQ(o.type, std::string("limit"));
    CHECK(o.extended_hours);
    CHECK(std::fabs(o.limit - 10.29) < 1e-9);   // 10.50 x 0.98
  }
  CHECK_EQ(sells, 1);
  // the regular session: a market order, no extended hours
  sim::SimBook book2;
  Rig q("pv_ext_reg", book2);
  CHECK_EQ(q.start(), std::string());
  SubmitResult y = q.s->submit(entry("ABCD", 10, 10, 9.8), t);
  book2.fill(book2.by_cid(q.cid(y.id)), 10, 10.0);
  q.s->cycle(t + 60, {{"ABCD", px(10)}});
  q.s->flatten(scen::at(15, 55), "test");
  int markets = 0;
  for(const auto &kv : book2.orders)
    if(kv.second.side == "sell" && kv.second.type == "market") {
      markets++;
      CHECK(!kv.second.extended_hours);
    }
  CHECK_EQ(markets, 1);
  // no price known outside the regular session: nothing sent, an alert
  sim::SimBook book3;
  Rig n("pv_ext_noprice", book3);
  CHECK_EQ(n.start(), std::string());
  SubmitResult z = n.s->submit(entry("ABCD", 10, 10, 9.8), t);
  book3.fill(book3.by_cid(n.cid(z.id)), 10, 10.0);
  n.s->cycle(t + 60, {});
  int before = book3.places;
  n.s->flatten(post, "test");
  for(const auto &kv : book3.orders) CHECK(!(kv.second.side == "sell" && kv.second.type == "market"));
  CHECK_EQ(book3.places, before);
  CHECK(n.alerts("ext_no_price") >= 1);
}

// ---------------- the extended-hours exit price and its ladder (follow-up of the outside review 2026-12-15) -------
// the old OSA cpp/osa_trader/flatten_price.h (assess, ladder_price) and trader_flatten.inc (sell_flatten 152-204,
// flatten_ladder 206-258) with the old OSA's defaults: slippage 2 %, band 10 %, ladder 0 / 1 / 2 / 3 %, final 3 % or
// 5 cents, the final limit in by the session's end less 90 s.
TEST(ext_exit_price_and_ladder_by_hand) {
  ExtExitSettings s;
  // a sale: last 10.00, the prior close 10.50 -> anchor 10.50, floor 9.45; target 10.00 x 0.98 = 9.80
  ExtExitPrice p = ext_exit_assess(Side::Sell, px(10.00), px(10.50), s);
  CHECK_EQ(p.anchor, px(10.50));
  CHECK_EQ(p.bound, px(9.45));
  CHECK(!p.suspect);
  CHECK_EQ(ext_exit_step(p, 0, s).limit, px(9.80));
  CHECK_EQ(ext_exit_step(p, 1, s).limit, px(9.70));   // 9.80 x 0.99 = 9.702
  CHECK_EQ(ext_exit_step(p, 2, s).limit, px(9.60));   // 9.80 x 0.98 = 9.604
  CHECK_EQ(ext_exit_step(p, 3, s).limit, px(9.51));   // 9.80 x 0.97 = 9.506
  // final: 9.80 - max(3 % = 0.294, 0.05) = 9.506, at most 9.80 x 0.97 -> 9.51
  ExtExitStep f = ext_exit_step(p, 4, s);
  CHECK(f.final);
  CHECK_EQ(f.limit, px(9.51));
  CHECK(!ext_exit_step(p, 3, s).final);
  // the price ran away under the band: suspect, every step held at the floor 9.45 (the old OSA: "the floor stands")
  ExtExitPrice q = ext_exit_assess(Side::Sell, px(9.00), px(10.50), s);
  CHECK(q.suspect);
  CHECK(q.note.find("suspect") != std::string::npos);
  CHECK_EQ(ext_exit_step(q, 0, s).limit, px(9.45));
  CHECK_EQ(ext_exit_step(q, 4, s).limit, px(9.45));
  // no prior close (a pre-market exit on a fresh venue): the anchor is the last price itself
  ExtExitPrice n = ext_exit_assess(Side::Sell, px(10.00), 0, s);
  CHECK_EQ(n.bound, px(9.00));
  CHECK_EQ(ext_exit_step(n, 0, s).limit, px(9.80));
  // a buy (a cover) is the mirror: last 10.00, prior 9.50 -> anchor 9.50, ceiling 10.45; target 10.20
  ExtExitPrice b = ext_exit_assess(Side::Cover, px(10.00), px(9.50), s);
  CHECK_EQ(b.bound, px(10.45));
  CHECK_EQ(ext_exit_step(b, 0, s).limit, px(10.20));
  CHECK_EQ(ext_exit_step(b, 1, s).limit, px(10.30));   // 10.20 x 1.01 = 10.302
  CHECK_EQ(ext_exit_step(b, 9, s).limit, px(10.45));   // 10.20 + 0.306 = 10.506, held at the ceiling
  // reprice off: one limit at the last less slippage, no band, the same at every step
  ExtExitSettings off;
  off.reprice = false;
  ExtExitPrice o = ext_exit_assess(Side::Sell, px(9.00), px(10.50), off);
  CHECK(!o.suspect);
  CHECK_EQ(ext_exit_step(o, 0, off).limit, px(8.82));
  CHECK_EQ(ext_exit_step(o, 5, off).limit, px(8.82));
  // no last price: no limit
  CHECK_EQ(ext_exit_step(ext_exit_assess(Side::Sell, 0, px(10.50), s), 0, s).limit, Px(0));
  // the final limit is due from 20:00 - 90 s - one ladder step (30 s) = 19:58:00; never in the regular session
  CHECK(!ext_exit_final_due(scen::at(19, 57), s));
  CHECK(ext_exit_final_due(scen::at(19, 58), s));
  CHECK(!ext_exit_final_due(scen::at(9, 0), s));
  CHECK(ext_exit_final_due(scen::at(9, 28), s));   // the pre-market: 09:30 - 90 s - 30 s = 09:28:00
  CHECK(!ext_exit_final_due(scen::at(12, 0), s));
}

// the working sells at the sim broker that are not stops (the extended-hours exit limit after its replaces)
static std::vector<const sim::SimOrder *> working_sells(const sim::SimBook &b) {
  std::vector<const sim::SimOrder *> v;
  for(const auto &kv : b.orders)
    if(kv.second.side == "sell" && kv.second.type != "stop" && (kv.second.status == "accepted" || kv.second.status == "partially_filled"))
      v.push_back(&kv.second);
  return v;
}
static int patches(const sim::SimBook &b) {   // replaces (the sim marks a replaced order "replaced")
  int n = 0;
  for(const auto &kv : b.orders)
    if(kv.second.status == "replaced") n++;
  return n;
}

// A PROD flatten at 17:00 whose limit the price runs away from is re-priced down the ladder (the broker's replace),
// at most once per ladder_sec, then the final limit; the floor holds a run-away price past the band (an alert); a
// fill after replaces is booked once; a restart continues the ladder from broker_orders.json.
TEST(extended_hours_exit_limit_is_re_priced_on_the_ladder) {
  sim::SimBook book;
  Rig r("pv_ladder", book);
  CHECK_EQ(r.start(), std::string());
  Ts t = scen::at(10, 0);
  SubmitResult x = r.s->submit(entry("ABCD", 10, 10, 9.8), t);
  CHECK(x.ok);
  book.fill(book.by_cid(r.cid(x.id)), 10, 10.0);
  r.s->cycle(scen::at(15, 59), {{"ABCD", px(10.50)}});   // the regular session's last price: the prior close 10.50
  CHECK_EQ(r.qty("ABCD"), Qty(10));
  r.s->cycle(scen::at(17, 0), {{"ABCD", px(10.00)}});
  r.s->flatten(scen::at(17, 0), "test");
  auto w = working_sells(book);
  CHECK_EQ(w.size(), size_t(1));
  CHECK(w[0]->type == "limit" && w[0]->extended_hours);
  CHECK(std::fabs(w[0]->limit - 9.80) < 1e-9);   // step 0: 10.00 x 0.98
  // 20 s later: not yet a ladder step (ladder_sec 30)
  r.s->cycle(scen::at(17, 0) + 20, {{"ABCD", px(10.00)}});
  CHECK_EQ(patches(book), 0);
  // each later cycle: the next step from the fresh last price
  double want[] = {9.70, 9.60};   // 9.80 x 0.99 = 9.702, 9.80 x 0.98 = 9.604
  for(int k = 0; k < 2; k++) {
    r.s->cycle(scen::at(17, 1 + k), {{"ABCD", px(10.00)}});
    w = working_sells(book);
    CHECK_EQ(w.size(), size_t(1));
    CHECK(std::fabs(w[0]->limit - want[k]) < 1e-9);
    CHECK(w[0]->extended_hours);
  }
  CHECK_EQ(patches(book), 2);
  // 17:03 the price ran away under the band (10.50 x 0.90 = 9.45): step 3 (9.00 x 0.98 x 0.97 = 8.56) is held at
  // the floor 9.45, an alert
  r.s->cycle(scen::at(17, 3), {{"ABCD", px(9.00)}});
  w = working_sells(book);
  CHECK_EQ(w.size(), size_t(1));
  CHECK(std::fabs(w[0]->limit - 9.45) < 1e-9);
  CHECK(r.alerts("ext_exit_suspect") >= 1);
  CHECK_EQ(patches(book), 3);
  // a restart keeps the ladder (broker_orders.json): the next step is the final one from the fresh last 10.00
  // (9.80 - max(3 % = 0.294, 0.05) = 9.506 -> 9.51), not step 1 again (9.70)
  r.stop();
  CHECK_EQ(r.start(false, true), std::string());
  r.s->cycle(scen::at(17, 4), {{"ABCD", px(10.00)}});
  w = working_sells(book);
  CHECK_EQ(w.size(), size_t(1));
  CHECK(std::fabs(w[0]->limit - 9.51) < 1e-9);
  CHECK_EQ(patches(book), 4);
  r.s->cycle(scen::at(17, 5), {{"ABCD", px(10.00)}});   // the final limit again at the same price: nothing sent
  CHECK_EQ(patches(book), 4);
  // filled after the replaces: booked once, flat, no reconcile mismatch
  book.fill(w[0]->id, 10, 9.51);
  r.s->cycle(scen::at(17, 6), {{"ABCD", px(9.51)}});
  CHECK_EQ(r.qty("ABCD"), Qty(0));
  CHECK_EQ(r.alerts("block:reconcile"), 0);
}

// Follow-up 3: a protective stop the broker refuses with none working closes the position. Outside the regular
// session the close goes as the extended-hours exit limit with its ladder (never a market order at the broker); in
// the regular session at the market, as before.
static void refused_stop_close(Rig &r, sim::SimBook &book, Ts second_fill) {
  CHECK_EQ(r.start(), std::string());
  MarketBook mb;
  Executor ex;
  Ts t = scen::at(15, 0);
  {
    StrategyContext ctx(*r.s, mb, t);
    EntryPlan p;
    p.symbol = "ABCD";
    p.buy = px(10);
    p.stop = px(9.8);
    p.t1 = px(11);
    p.t2 = px(11);
    CHECK(ex.offer(ctx, p).status == Offer::Placed);
  }
  std::string eid;
  for(const auto &kv : book.orders)
    if(kv.second.side == "buy") eid = kv.first;
  Qty q = static_cast<Qty>(book.orders.at(eid).qty);
  CHECK(q >= 2);
  // a partial fill: a stop for those shares. (The cycles are under 60 s apart, so the LiveGuard's own resting-stop
  // check, the second line, does not act first: this is the executor's path.)
  book.fill(eid, static_cast<double>(q / 2), 10.0);
  Ts t1 = second_fill - 70;
  for(const Fill &f : r.s->cycle(t1, {{"ABCD", px(10.00)}})) {
    StrategyContext ctx(*r.s, mb, t1);
    ex.on_fill(ctx, f);
  }
  r.s->cycle(second_fill - 35, {{"ABCD", px(10.00)}});   // every share covered: the guard sees nothing missing
  int stops = 0;
  for(const auto &kv : book.orders)
    if(kv.second.type == "stop" && kv.second.status == "accepted") stops++;
  CHECK_EQ(stops, 1);
  // the rest fills; the resize's new stop is refused by the broker and the old one is already cancelled there
  book.fill(eid, static_cast<double>(q - q / 2), 10.0);
  book.reject_next = true;
  for(const Fill &f : r.s->cycle(second_fill, {{"ABCD", px(10.00)}})) {
    StrategyContext ctx(*r.s, mb, second_fill);
    ex.on_fill(ctx, f);
  }
  CHECK_EQ(r.qty("ABCD"), q);
}

TEST(a_refused_stop_outside_the_session_closes_with_the_ext_limit_ladder) {
  sim::SimBook book;
  Rig r("pv_stopfail_post", book);
  refused_stop_close(r, book, scen::at(16, 0) + 30);
  auto w = working_sells(book);
  CHECK_EQ(w.size(), size_t(1));
  CHECK(w[0]->type == "limit" && w[0]->extended_hours);
  CHECK(std::fabs(w[0]->limit - 9.80) < 1e-9);   // 10.00 x 0.98
  for(const auto &kv : book.orders) CHECK(!(kv.second.side == "sell" && kv.second.type == "market"));
  bool rec = false;
  for(const J &d : read_jsonl(r.folder + "/decisions.jsonl"))
    if(d.value("action", "") == "stop_failed") rec = d.value("close", "") == "ext_limit";
  CHECK(rec);
  // the price runs away: re-priced on the ladder (9.50 x 0.98 x 0.99 = 9.217 -> 9.22), then filled and flat
  r.s->cycle(scen::at(16, 6), {{"ABCD", px(9.50)}});
  w = working_sells(book);
  CHECK_EQ(w.size(), size_t(1));
  CHECK(std::fabs(w[0]->limit - 9.22) < 1e-9);
  book.fill(w[0]->id, w[0]->qty, 9.22);
  r.s->cycle(scen::at(16, 7), {{"ABCD", px(9.22)}});
  CHECK_EQ(r.qty("ABCD"), Qty(0));
}

TEST(a_refused_stop_in_the_session_closes_at_the_market) {
  sim::SimBook book;
  Rig r("pv_stopfail_reg", book);
  refused_stop_close(r, book, scen::at(15, 2) + 30);
  auto w = working_sells(book);
  CHECK_EQ(w.size(), size_t(1));
  CHECK(w[0]->type == "market" && !w[0]->extended_hours);
  bool rec = false;
  for(const J &d : read_jsonl(r.folder + "/decisions.jsonl"))
    if(d.value("action", "") == "stop_failed") rec = d.value("close", "") == "market";
  CHECK(rec);
}

TEST_MAIN()
