// SPDX-License-Identifier: GPL-3.0-or-later
// test_brokers.cpp: the conformance suite (broker_conformance.h) for every broker adapter (Alpaca paper and live,
// Schwab, TradeStation sim and live), each against a recorded / mock API in memory (broker_sim.h; the Webull SDK
// bridge is not in this tree), and the registry, keys and
// guard. No network, no key store: the keys are made-up strings in a fake environment.
#include "broker_conformance.h"

std::vector<std::unique_ptr<Harness>> harnesses() {
  std::vector<std::unique_ptr<Harness>> h;
  h.push_back(std::make_unique<AlpacaH>());
  h.push_back(std::make_unique<AlpacaLiveH>());
  // Webull runs through the Python bridge, which this tree does not ship: its harness (WebullH) is left out here
  h.push_back(std::make_unique<SchwabH>());
  h.push_back(std::make_unique<TradeStationH>());
  h.push_back(std::make_unique<TradeStationLiveH>());
  return h;
}

// ---- the guard in the base class, the registry, the keys, OAuth

TEST(live_writes_are_off_in_code) {
  CHECK(!kLiveOrdersEnabled);
  sim::SimBook book;
  AlpacaBroker live(Mode::Live, "AKSIMKEY0001", "SIMSECRETalpaca99", sim::alpaca(book, "https://api.alpaca.markets"), "");   // public-endpoint: Alpaca (test)
  CHECK(live.read_only());
  CHECK_EQ(err_class([&] { live.place(buy("opc1ABCDentryn9")); }), std::string("config"));
  CHECK_EQ(err_class([&] { live.cancel("opc1ABCDentryn9"); }), std::string("config"));
  CHECK_EQ(book.places, 0);
  CHECK(book.urls.empty());
  live.positions();   // reads work live
  CHECK_EQ(book.urls.size(), 1u);
  CHECK(book.urls[0].rfind("https://api.alpaca.markets/", 0) == 0);   // public-endpoint: Alpaca (test)
}

TEST(paper_and_live_hosts_come_from_the_mode) {
  sim::SimBook p;
  AlpacaBroker a(Mode::Paper, "AKSIMKEY0001", "SIMSECRETalpaca99", sim::alpaca(p, "https://paper-api.alpaca.markets"), "");   // public-endpoint: Alpaca (test)
  a.positions();
  CHECK(p.urls.at(0).rfind("https://paper-api.alpaca.markets/", 0) == 0);   // public-endpoint: Alpaca (test)
  sim::SimBook t;
  auto auth = std::make_shared<OAuth>("https://signin.tradestation.com/oauth/token", "C", "SIMSECRETts55", "R", "N",   // public-endpoint: TradeStation (test)
                                      sim::tradestation(t, "https://sim-api.tradestation.com"), fixed_now);   // public-endpoint: TradeStation (test)
  TradeStationBroker ts(Mode::Paper, auth, "", sim::tradestation(t, "https://sim-api.tradestation.com"), "");   // public-endpoint: TradeStation (test)
  ts.positions();
  bool sim_host = false;
  for(const auto &u : t.urls) sim_host |= u.rfind("https://sim-api.tradestation.com/", 0) == 0;   // public-endpoint: TradeStation (test)
  CHECK(sim_host);
}

TEST(a_guard_refuses_writes_before_the_adapter) {
  sim::SimBook book;
  AlpacaBroker a(Mode::Paper, "AKSIMKEY0001", "SIMSECRETalpaca99", sim::alpaca(book, "https://paper-api.alpaca.markets"), "");   // public-endpoint: Alpaca (test)
  a.set_guard([](const std::string &w) { return w == "place" ? std::string("HALT is on") : std::string(); });
  CHECK_EQ(err_class([&] { a.place(buy("opc1ABCDentryn8")); }), std::string("config"));
  CHECK_EQ(book.places, 0);
}

TEST(schwab_has_no_paper_account) {
  MakeOptions o;
  o.env = [](const std::string &k) { return k.rfind("SCHWAB_", 0) == 0 ? std::string("SIMVALUE") : std::string(); };
  std::string msg;
  CHECK_EQ(err_class([&] { make_api_broker("schwab", Mode::Paper, o); }, &msg), std::string("config"));
  CHECK(msg.find("no paper") != std::string::npos);
  CHECK(!api_info("schwab")->paper);
  for(const char *a : {"alpaca", "webull", "tradestation"}) CHECK(api_info(a)->paper);
  auto live = make_api_broker("schwab", Mode::Live, o);   // live is made (and read-only: live orders are off)
  CHECK(live->read_only());
}

TEST(registry_refuses_unknown_and_missing_keys) {
  MakeOptions o;
  o.env = [](const std::string &) { return std::string(); };
  CHECK_EQ(err_class([&] { make_api_broker("robinhood", Mode::Paper, o); }), std::string("config"));
  std::string msg;
  CHECK_EQ(err_class([&] { make_api_broker("alpaca", Mode::Paper, o); }, &msg), std::string("config"));
  CHECK(msg.find("ALPACA_PAPER_KEY_ID") != std::string::npos);
}

TEST(no_transport_sends_nothing) {
  MakeOptions o;   // as shipped: no transport
  o.env = [](const std::string &k) { return k.rfind("ALPACA_PAPER_", 0) == 0 ? std::string("SIMVALUE01") : std::string(); };
  auto b = make_api_broker("alpaca", Mode::Paper, o);
  std::string msg;
  CHECK_EQ(err_class([&] { b->positions(); }, &msg), std::string("config"));
  CHECK_EQ(err_class([&] { b->place(buy("opc1ABCDentryn7")); }), std::string("config"));
}

TEST(key_check_names_only) {
  auto env = [](const std::string &k) { return k == "WEBULL_LIVE_APP_KEY" ? std::string("SIMVALUE-never-shown") : std::string(); };
  auto c = key_check("webull", Mode::Live, env);
  CHECK_EQ(c.size(), 4u);
  CHECK_EQ(c[0].name, std::string("WEBULL_LIVE_APP_KEY"));
  CHECK(c[0].present);
  CHECK(!c[1].present);
  CHECK(c[2].required);    // the live account id
  CHECK(!c[3].required);   // the session token
  CHECK_EQ(key_group("alpaca", Mode::Paper), std::string("alpaca-paper"));
  CHECK_EQ(key_group("schwab", Mode::Live), std::string("schwab"));
  CHECK_EQ(keys_for("tradestation", Mode::Paper).size(), 4u);
}

TEST(oauth_refreshes_and_saves_a_new_refresh_token) {
  sim::SimBook book;
  double now = 1000;
  std::vector<std::pair<std::string, std::string>> saved;
  auto auth = std::make_shared<OAuth>("https://signin.tradestation.com/oauth/token", "C", "SIMSECRETts55", "SIMREFRESH-1",   // public-endpoint: TradeStation (test)
                                      "TRADESTATION_REFRESH_TOKEN", sim::tradestation(book, "https://sim-api.tradestation.com"),   // public-endpoint: TradeStation (test)
                                      [&] { return now; }, [&](const std::string &n, const std::string &v) { saved.push_back({n, v}); });
  TradeStationBroker ts(Mode::Paper, auth, "", sim::tradestation(book, "https://sim-api.tradestation.com"), "");   // public-endpoint: TradeStation (test)
  ts.positions();
  ts.positions();
  CHECK_EQ(book.token_calls, 1);   // the access token is kept in memory
  CHECK_EQ(saved.size(), 1u);
  if(!saved.empty()) CHECK_EQ(saved[0].first, std::string("TRADESTATION_REFRESH_TOKEN"));
  now += 1800;   // expired
  ts.positions();
  CHECK_EQ(book.token_calls, 2);
}

TEST(error_classes) {
  CHECK_EQ(classify(403, "40310000", "insufficient buying power"), std::string("reject"));
  CHECK_EQ(classify(403, "", "forbidden"), std::string("auth"));
  CHECK_EQ(classify(401, "", "unauthorized"), std::string("auth"));
  CHECK_EQ(classify(429, "", ""), std::string("rate"));
  CHECK_EQ(classify(503, "", ""), std::string("infra"));
  CHECK_EQ(classify(0, "", "timeout"), std::string("infra"));
  CHECK_EQ(classify(417, "ORDER_BUYING_POWER_NOT_ENOUGH", ""), std::string("reject"));
}

TEST(stock_order_validation) {
  StockOrder o = buy("opc1ABCDentryn0");
  CHECK_EQ(o.validate(), std::string());
  o.client_order_id = std::string(33, 'a');
  CHECK(!o.validate().empty());
  o = buy("bad id!");
  CHECK(!o.validate().empty());
  o = buy("opok");
  o.type = "stop";
  o.limit_price.reset();
  o.stop_price = 9.0;
  o.extended_hours = true;   // a stop outside the regular session is not taken
  CHECK(!o.validate().empty());
  CHECK_EQ(price_text(12.5), std::string("12.50"));
  CHECK_EQ(price_text(0.1234), std::string("0.1234"));
}

TEST_MAIN()
