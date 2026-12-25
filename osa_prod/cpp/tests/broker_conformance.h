// SPDX-License-Identifier: GPL-3.0-or-later
// broker_conformance.h: ONE conformance suite for every broker adapter, included by test_brokers.cpp (each adapter
// on its recorded / mock API in memory, Webull through the real bridge) and by test_brokers_https.cpp (the REST
// adapters through the real HTTPS transport to a loopback HTTPS mock that answers with the same API). The program
// defines harnesses(). No network, no key store: the keys are made-up strings.
#ifndef OSA_BROKER_CONFORMANCE_H
#define OSA_BROKER_CONFORMANCE_H

#include <cmath>
#include <filesystem>
#include <fstream>
#include <functional>
#include <memory>

#include "api_bridge.h"
#include "api_registry.h"
#include "api_rest.h"
#include "broker_sim.h"
#include "json_io.h"
#include "test_main.h"

namespace fs = std::filesystem;
using namespace osa::brokerapi;


double fixed_now() { return 1000.0; }

// Live writes are off in code (and Schwab has no paper account), so the conformance writes of a LIVE harness reach
// the adapter's own do_* calls directly (the base class's guard is the same code for every adapter and is tested on
// its own)
template <class B>
struct Open : B {
  using B::B;
  using B::do_cancel;
  using B::do_place;
  using B::do_replace;
};
using OpenSchwab = Open<SchwabBroker>;
using OpenAlpaca = Open<AlpacaBroker>;
using OpenTradeStation = Open<TradeStationBroker>;

struct Harness {
  std::string api, dir;
  virtual ~Harness() = default;
  virtual std::unique_ptr<ApiBroker> make() = 0;   // the same state folder each time (a restart)
  virtual OrderStatus place(ApiBroker &b, const StockOrder &o) { return b.place(o); }
  virtual OrderStatus cancel(ApiBroker &b, const std::string &cid) { return b.cancel(cid); }
  virtual OrderStatus replace(ApiBroker &b, const std::string &cid, const OrderChange &c) { return b.replace(cid, c); }
  virtual void fill(ApiBroker &b, const std::string &cid, double q, double p) = 0;
  virtual void reject_next() = 0;
  virtual void rate_next() = 0;
  virtual void echo_next(const std::string &text) = 0;
  virtual int places() = 0;
  virtual std::vector<std::string> asked() = 0;   // every URL (REST) or SDK call (Webull) the adapter made
  virtual double resting_stop(ApiBroker &b, const std::string &cid) = 0;
  virtual std::string secret() = 0;               // one key the adapter holds (must never show in an error)
};

struct RestHarness : Harness {
  sim::SimBook book;
  std::string host;
  Mode mode = Mode::Paper;
  // the transport the adapter gets around the mock API: none (the sim in memory) or the real HTTPS transport to a
  // loopback HTTPS server that answers with the sim (test_brokers_https.cpp)
  std::function<Transport(Transport)> wrap = [](Transport t) { return t; };
  Transport http(Transport sim_api) { return wrap(std::move(sim_api)); }
  double resting_stop(ApiBroker &b, const std::string &cid) override {
    const sim::SimOrder &o = book.orders.at(b.order(cid).broker_order_id);
    return o.stop;
  }
  void fill(ApiBroker &b, const std::string &cid, double q, double p) override { book.fill(b.order(cid).broker_order_id, q, p); }
  void reject_next() override { book.reject_next = true; }
  void rate_next() override { book.rate_next = true; }
  void echo_next(const std::string &t) override { book.echo_next = t; }
  int places() override { return book.places; }
  std::vector<std::string> asked() override { return book.urls; }
};

struct AlpacaH : RestHarness {
  AlpacaH() {
    api = "alpaca";
    dir = osa_test::scratch("brk_alpaca");
    host = "https://paper-api.alpaca.markets";   // public-endpoint: Alpaca (test)
  }
  std::unique_ptr<ApiBroker> make() override {
    auto b = std::make_unique<AlpacaBroker>(Mode::Paper, "AKSIMKEY0001", "SIMSECRETalpaca99", http(sim::alpaca(book, host)), dir);
    return b;
  }
  std::string secret() override { return "SIMSECRETalpaca99"; }
};

// Alpaca on its live host (writes through do_*: live orders are off in code)
struct AlpacaLiveH : RestHarness {
  AlpacaLiveH() {
    api = "alpaca";
    mode = Mode::Live;
    dir = osa_test::scratch("brk_alpaca_live");
    host = "https://api.alpaca.markets";   // public-endpoint: Alpaca (test)
  }
  std::unique_ptr<ApiBroker> make() override {
    return std::make_unique<OpenAlpaca>(Mode::Live, "AKSIMKEY0002", "SIMSECRETalpacaLV", http(sim::alpaca(book, host)), dir);
  }
  OpenAlpaca &o(ApiBroker &b) { return static_cast<OpenAlpaca &>(b); }
  OrderStatus place(ApiBroker &b, const StockOrder &x) override { return o(b).do_place(x); }
  OrderStatus cancel(ApiBroker &b, const std::string &cid) override { return o(b).do_cancel(cid); }
  OrderStatus replace(ApiBroker &b, const std::string &cid, const OrderChange &c) override { return o(b).do_replace(cid, c); }
  std::string secret() override { return "SIMSECRETalpacaLV"; }
};

struct SchwabH : RestHarness {
  SchwabH() {
    api = "schwab";
    mode = Mode::Live;
    dir = osa_test::scratch("brk_schwab");
  }
  std::unique_ptr<ApiBroker> make() override {
    auto auth = std::make_shared<OAuth>("https://api.schwabapi.com/v1/oauth/token", "SIMAPPKEY01", "SIMSECRETschwab77", "SIMREFRESH-1",   // public-endpoint: Schwab (test)
                                        "SCHWAB_REFRESH_TOKEN", http(sim::schwab(book)), fixed_now);
    return std::make_unique<OpenSchwab>(Mode::Live, auth, "87654321", http(sim::schwab(book)), dir);
  }
  OpenSchwab &o(ApiBroker &b) { return static_cast<OpenSchwab &>(b); }
  OrderStatus place(ApiBroker &b, const StockOrder &x) override { return o(b).do_place(x); }
  OrderStatus cancel(ApiBroker &b, const std::string &cid) override { return o(b).do_cancel(cid); }
  OrderStatus replace(ApiBroker &b, const std::string &cid, const OrderChange &c) override { return o(b).do_replace(cid, c); }
  std::string secret() override { return "SIMSECRETschwab77"; }
};

struct TradeStationH : RestHarness {
  TradeStationH() {
    api = "tradestation";
    dir = osa_test::scratch("brk_ts");
    host = "https://sim-api.tradestation.com";   // public-endpoint: TradeStation (test)
  }
  std::unique_ptr<ApiBroker> make() override {
    auto auth = std::make_shared<OAuth>("https://signin.tradestation.com/oauth/token", "SIMCLIENT01", "SIMSECRETts55", "SIMREFRESH-1",   // public-endpoint: TradeStation (test)
                                        "TRADESTATION_REFRESH_TOKEN", http(sim::tradestation(book, host)), fixed_now);
    return std::make_unique<TradeStationBroker>(Mode::Paper, auth, "SIM1234567M", http(sim::tradestation(book, host)), dir);
  }
  std::string secret() override { return "SIMSECRETts55"; }
};

// TradeStation on its live host (writes through do_*: live orders are off in code)
struct TradeStationLiveH : RestHarness {
  TradeStationLiveH() {
    api = "tradestation";
    mode = Mode::Live;
    dir = osa_test::scratch("brk_ts_live");
    host = "https://api.tradestation.com";   // public-endpoint: TradeStation (test)
  }
  std::unique_ptr<ApiBroker> make() override {
    auto auth = std::make_shared<OAuth>("https://signin.tradestation.com/oauth/token", "SIMCLIENT02", "SIMSECRETtsLV", "SIMREFRESH-2",   // public-endpoint: TradeStation (test)
                                        "TRADESTATION_REFRESH_TOKEN", http(sim::tradestation(book, host)), fixed_now);
    return std::make_unique<OpenTradeStation>(Mode::Live, auth, "SIM1234567M", http(sim::tradestation(book, host)), dir);
  }
  OpenTradeStation &o(ApiBroker &b) { return static_cast<OpenTradeStation &>(b); }
  OrderStatus place(ApiBroker &b, const StockOrder &x) override { return o(b).do_place(x); }
  OrderStatus cancel(ApiBroker &b, const std::string &cid) override { return o(b).do_cancel(cid); }
  OrderStatus replace(ApiBroker &b, const std::string &cid, const OrderChange &c) override { return o(b).do_replace(cid, c); }
  std::string secret() override { return "SIMSECRETtsLV"; }
};

struct WebullH : Harness {
  WebullH() {
    api = "webull";
    dir = osa_test::scratch("brk_webull");
  }
  std::string sim_path() const { return (fs::path(dir) / "sim.json").string(); }
  osa::J load() const {
    osa::J j;
    if(!osa::read_json(sim_path(), j) || !j.is_object()) j = {{"orders", osa::J::object()}, {"pos", osa::J::object()}, {"places", 0}, {"next", 500}, {"calls", osa::J::array()}};
    return j;
  }
  void save(const osa::J &j) const { osa::atomic_write(sim_path(), j.dump()); }
  std::unique_ptr<ApiBroker> make() override {
    MakeOptions o;
    o.state_dir = dir;
    o.repo_dir = OSA_BUILD_REPO;
    o.bridge_argv = {"python3", std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/webull_mock_bridge.py", "--api", "webull", "--mode", "paper",
                     "--state-dir", dir};
    o.bridge_timeout_sec = 30;
    o.env = [](const std::string &k) -> std::string {
      if(k == "WEBULL_PAPER_APP_KEY") return "SIMWBKEY0001";
      if(k == "WEBULL_PAPER_APP_SECRET") return "SIMSECRETwebull33";
      return "";
    };
    return make_api_broker("webull", Mode::Paper, o);
  }
  void fill(ApiBroker &, const std::string &cid, double q, double p) override {
    osa::J j = load();
    osa::J &o = j["orders"][cid];
    o["filled"] = o["filled"].get<double>() + q;
    o["cost"] = o["cost"].get<double>() + q * p;
    o["status"] = o["filled"].get<double>() >= o["qty"].get<double>() ? "FILLED" : "PARTIAL_FILLED";
    std::string sym = o["symbol"];
    double sign = o["side"] == "BUY" ? 1 : -1;
    j["pos"][sym] = j["pos"].value(sym, 0.0) + sign * q;
    save(j);
  }
  void reject_next() override {
    osa::J j = load();
    j["reject_next"] = true;
    save(j);
  }
  void rate_next() override {
    osa::J j = load();
    j["rate_next"] = true;
    save(j);
  }
  void echo_next(const std::string &t) override {
    osa::J j = load();
    j["echo_next"] = t;
    save(j);
  }
  int places() override { return load().value("places", 0); }
  std::vector<std::string> asked() override {
    std::vector<std::string> out;
    for(const auto &c : load()["calls"]) out.push_back(c.get<std::string>());
    return out;
  }
  double resting_stop(ApiBroker &, const std::string &cid) override {
    osa::J o = load()["orders"][cid];
    return o.value("type", "") == "STOP_LOSS" ? std::stod(o["stop_price"].get<std::string>()) : 0;
  }
  std::string secret() override { return "SIMSECRETwebull33"; }
};

// the harnesses of this test program (test_brokers.cpp: every adapter on the in-memory API; test_brokers_https.cpp:
// the REST adapters through the HTTPS transport and a loopback HTTPS mock)
std::vector<std::unique_ptr<Harness>> harnesses();

StockOrder buy(const std::string &cid, long long q = 100, double limit = 10.0) {
  StockOrder o;
  o.client_order_id = cid;
  o.symbol = "ABCD";
  o.side = "buy";
  o.quantity = q;
  o.type = "limit";
  o.limit_price = limit;
  return o;
}

// one conformance case for every adapter; a failing case names its adapter
#define EACH(body)                                                 \
  for(auto &hp : harnesses()) {                                    \
    Harness &h = *hp;                                              \
    std::cout << "  [" << h.api << "]\n";                         \
    try {                                                          \
      body                                                         \
    } catch(const BrokerError &e) {                                \
      std::cout << "  unexpected " << e.error_class << ": " << e.what() << "\n"; \
      CHECK(false);                                                \
    }                                                              \
  }

std::string err_class(const std::function<void()> &f, std::string *msg = nullptr) {
  try {
    f();
  } catch(const BrokerError &e) {
    if(msg) *msg = e.what();
    return e.error_class;
  }
  return "";
}

TEST(place_ack_partial_fill) {
  EACH({
    auto b = h.make();
    OrderStatus s = h.place(*b, buy("opc1ABCDentryn0"));
    CHECK(!s.broker_order_id.empty());
    CHECK(!s.terminal());
    OrderStatus r = b->order("opc1ABCDentryn0");
    CHECK(r.status == "new" || r.status == "accepted");
    CHECK_EQ(r.filled_qty, 0.0);
    h.fill(*b, "opc1ABCDentryn0", 40, 10.0);
    r = b->order("opc1ABCDentryn0");
    CHECK_EQ(r.status, std::string("partially_filled"));
    CHECK_EQ(r.filled_qty, 40.0);
    h.fill(*b, "opc1ABCDentryn0", 60, 9.95);
    r = b->order("opc1ABCDentryn0");
    CHECK_EQ(r.status, std::string("filled"));
    CHECK_EQ(r.filled_qty, 100.0);
    CHECK(r.avg_fill_price && std::fabs(*r.avg_fill_price - 9.97) < 1e-6);
    auto pos = b->positions();
    CHECK_EQ(pos.size(), 1u);
    if(!pos.empty()) {
      CHECK_EQ(pos[0].symbol, std::string("ABCD"));
      CHECK_EQ(pos[0].quantity, 100.0);
    }
    CHECK_EQ(h.places(), 1);
  })
}

TEST(cancel_a_working_order) {
  EACH({
    auto b = h.make();
    h.place(*b, buy("opc1ABCDentryn1"));
    CHECK_EQ(b->open_orders().size(), 1u);
    OrderStatus c = h.cancel(*b, "opc1ABCDentryn1");
    CHECK_EQ(c.status, std::string("cancelled"));
    CHECK_EQ(b->order("opc1ABCDentryn1").status, std::string("cancelled"));
    CHECK_EQ(b->open_orders().size(), 0u);
  })
}

TEST(replace_keeps_our_id_and_the_fills) {
  EACH({
    auto b = h.make();
    h.place(*b, buy("opc1ABCDentryn2", 100, 10.0));
    h.fill(*b, "opc1ABCDentryn2", 30, 10.0);
    OrderChange c;
    c.quantity = 70;   // the rest
    c.limit_price = 10.05;
    OrderStatus r = h.replace(*b, "opc1ABCDentryn2", c);
    CHECK(!r.terminal());
    CHECK_EQ(r.filled_qty, 30.0);   // the fill before the replace is still ours (a chain at Alpaca and Schwab)
    h.fill(*b, "opc1ABCDentryn2", 70, 10.05);
    r = b->order("opc1ABCDentryn2");
    CHECK_EQ(r.status, std::string("filled"));
    CHECK_EQ(r.filled_qty, 100.0);
  })
}

TEST(reject_is_classed_reject_and_nothing_is_working) {
  EACH({
    auto b = h.make();
    h.reject_next();
    std::string msg;
    CHECK_EQ(err_class([&] { h.place(*b, buy("opc1ABCDentryn3")); }, &msg), std::string("reject"));
    CHECK_EQ(b->open_orders().size(), 0u);
    // never known at the broker: a lookup is a reject (not found), so a restart doesn't adopt it
    CHECK_EQ(err_class([&] { b->order("opc1ABCDentryn3"); }), std::string("reject"));
  })
}

TEST(restart_finds_the_order_by_our_id) {
  EACH({
    {
      auto b = h.make();
      h.place(*b, buy("opc1ABCDentryn4"));
    }
    auto b2 = h.make();   // a new process: the order is found by our id (order map or the broker's own)
    OrderStatus r = b2->order("opc1ABCDentryn4");
    CHECK(!r.broker_order_id.empty());
    CHECK(!r.terminal());
    h.fill(*b2, "opc1ABCDentryn4", 100, 10.0);
    CHECK_EQ(b2->order("opc1ABCDentryn4").status, std::string("filled"));
    CHECK_EQ(h.places(), 1);
  })
}

TEST(a_stop_rests_at_the_broker) {
  EACH({
    auto b = h.make();
    StockOrder s;
    s.client_order_id = "opc1ABCDstopn0";
    s.symbol = "ABCD";
    s.side = "sell";
    s.quantity = 100;
    s.type = "stop";
    s.stop_price = 9.5;
    OrderStatus r = h.place(*b, s);
    CHECK(!r.terminal());
    CHECK(std::fabs(h.resting_stop(*b, "opc1ABCDstopn0") - 9.5) < 1e-9);
    OrderChange c;
    c.stop_price = 9.8;   // trail it up
    h.replace(*b, "opc1ABCDstopn0", c);
    CHECK(std::fabs(h.resting_stop(*b, "opc1ABCDstopn0") - 9.8) < 1e-9);
  })
}

TEST(rate_limit_from_the_broker_is_classed_rate) {
  EACH({
    auto b = h.make();
    h.rate_next();
    CHECK_EQ(err_class([&] { b->positions(); }), std::string("rate"));
    CHECK(b->positions().empty());   // the next call goes through
  })
}

TEST(own_call_budget_refuses_before_any_call) {
  EACH({
    auto b = h.make();
    b->budget().now = fixed_now;   // a frozen clock: the bucket never refills
    b->positions();                // warm up (an OAuth login, an account lookup)
    size_t before = h.asked().size();
    int refused = 0;
    for(int i = 0; i < 20; i++)
      if(err_class([&] { b->positions(); }) == "rate") refused++;
    CHECK(refused > 0);
    CHECK(h.asked().size() - before < 20u);   // the refused calls never reached the API
  })
}

// A455 (L5): closing 20 positions at once: every order waits its turn, none is refused for the budget, nor is a read a
// cancel makes. The live harnesses write through do_*, past the budget (live orders are off in code).
TEST(a455_a_write_waits_for_the_call_budget) {
  EACH({
    auto b = h.make();
    double clock = 1000;
    double slept = 0;
    b->budget().now = [&] { return clock; };
    b->budget().sleep = [&](double s) { clock += s; slept += s; };
    if(b->mode() != Mode::Live) {
      int bad = 0;
      for(int i = 0; i < 20; i++)
        if(!err_class([&] { b->place(buy("opc1ABCDentryw" + std::to_string(i))); }).empty()) bad++;
      CHECK(slept > 0);
      for(int i = 0; i < 20; i++)
        if(!err_class([&] { b->cancel("opc1ABCDentryw" + std::to_string(i)); }).empty()) bad++;
      CHECK_EQ(bad, 0);
    }
  })
}

TEST(errors_never_show_a_key) {
  EACH({
    auto b = h.make();
    b->positions();
    h.echo_next("bad request for " + h.secret());
    std::string msg;
    err_class([&] { b->positions(); }, &msg);
    CHECK(!msg.empty());
    CHECK(msg.find(h.secret()) == std::string::npos);
    CHECK(msg.find("<redacted>") != std::string::npos);
  })
}

TEST(no_market_data_is_ever_asked) {
  EACH({
    auto b = h.make();
    h.place(*b, buy("opc1ABCDentryn5"));
    b->order("opc1ABCDentryn5");
    b->open_orders();
    b->positions();
    b->account();
    h.cancel(*b, "opc1ABCDentryn5");
    for(const std::string &u : h.asked())
      for(const char *bad : {"data.alpaca", "marketdata", "/quotes", "quote", "snapshot", "/bars", "pricehistory", "stream"}) {
        bool hit = u.find(bad) != std::string::npos;
        if(hit) std::cout << "  market data asked: " << u << "\n";
        CHECK(!hit);
      }
  })
}

TEST(account_reads_and_masks) {
  EACH({
    auto b = h.make();
    AccountSummary a = b->account();
    CHECK(!a.account_id.empty());
    CHECK(a.equity.has_value());
    std::string shown = a.to_json().dump();
    CHECK(shown.find(a.account_id) == std::string::npos);
  })
}


#endif
