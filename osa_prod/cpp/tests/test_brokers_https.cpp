// SPDX-License-Identifier: GPL-3.0-or-later
// test_brokers_https.cpp: the REST adapters (Alpaca paper + live, Schwab live with OAuth 2, TradeStation sim + live
// with OAuth 2) through the REAL HTTPS transport (api_https.h, libcurl) to a loopback HTTPS mock (https_mock.h) that
// answers with the recorded / mock APIs of broker_sim.h: the whole conformance suite (broker_conformance.h), then
// the transport's own rules: TLS verification, timeouts, retries only for GETs, the size cap, the network switch,
// the PROD check, paper / live hosts, request ids and redaction. Every call goes to the loopback address with a TEST
// ONLY CA made when the test starts (https_mock.h certs()); no host name is resolved, no key store is read, the keys
// are made-up strings.
#include <thread>

#include "api_https.h"
#include "broker_conformance.h"
#include "https_mock.h"
#include "live_limits.h"
#include "prod_venue.h"

namespace {

bool has(const std::string &s, const std::string &w) { return s.find(w) != std::string::npos; }

void put(const std::string &path, const std::string &text) { osa::atomic_write(path, text); }

// a "repo" whose etc/broker_network.json is on (the conformance runs; the shipped one is off: tested below)
std::string net_on_repo() {
  static std::string d = [] {
    std::string r = osa_test::scratch("https_net_on");
    put(r + "/etc/broker_network.json", "{\"schema\": \"broker_network/1\", \"enabled\": true}\n");
    return r;
  }();
  return d;
}

HttpsOptions loopback(int port) {
  HttpsOptions o;
  o.loopback_port = port;
  o.loopback_ca_file = mock::fixture("ca.pem");
  o.timeout_ms = 20000;   // the machine may be busy: the conformance must not time out
  o.retry_backoff_ms = 10;
  return o;
}

NetGate gate(const std::string &api, Mode mode, const std::string &repo = net_on_repo()) {
  NetGate g;
  g.api = api;
  g.mode = mode;
  g.repo = repo;
  g.prod = [](Mode) { return std::string(); };   // the PROD conditions are tested with the venue below
  return g;
}

// the mock API (the sim) answers what reached the loopback server
mock::Response answer(const Transport &api, const mock::Request &r) {
  Headers hs(r.headers.begin(), r.headers.end());
  Reply rep = api(r.method, "https://" + r.host + r.target, hs, r.body, r.header("Content-Type"));
  mock::Response a;
  a.status = rep.status;
  a.body = rep.text;
  for(const auto &h : rep.headers) a.headers.push_back(h);
  return a;
}

// A conformance harness whose adapter talks HTTPS to its own loopback mock
template <class H>
struct Https : H {
  std::shared_ptr<Transport> slot_ = std::make_shared<Transport>();   // the sim the adapter was given last
  std::shared_ptr<mock::Server> srv;
  Https() {
    auto slot = slot_;
    srv = std::make_shared<mock::Server>([slot](const mock::Request &r) { return answer(*slot, r); });
    NetGate g = gate(this->api, this->mode);
    int port = srv->port();
    this->wrap = [slot, g, port](Transport sim_api) {
      *slot = std::move(sim_api);
      return https_transport(g, loopback(port));
    };
  }
};

}  // namespace

std::vector<std::unique_ptr<Harness>> harnesses() {
  std::vector<std::unique_ptr<Harness>> h;
  h.push_back(std::make_unique<Https<AlpacaH>>());
  h.push_back(std::make_unique<Https<AlpacaLiveH>>());
  h.push_back(std::make_unique<Https<SchwabH>>());
  h.push_back(std::make_unique<Https<TradeStationH>>());
  h.push_back(std::make_unique<Https<TradeStationLiveH>>());
  return h;   // Webull runs through its own bridge (test_brokers.cpp), never this transport
}

// ---- every conformance call really crossed TLS to the loopback mock, on the host of the harness's mode

template <class H>
void crossed(const std::string &host, const std::string &oauth_host = "") {
  Https<H> h;
  auto b = h.make();
  b->positions();
  b->account();
  CHECK(h.srv->requests() >= 2);
  CHECK_EQ(h.srv->handshakes_failed(), 0);
  bool own = false;
  for(const auto &r : h.srv->seen()) {
    CHECK(r.host == host || r.host == oauth_host);
    own |= r.host == host;
    CHECK(!r.header("X-Request-ID").empty());
  }
  CHECK(own);
  CHECK_EQ(h.srv->seen().size(), h.book.urls.size());   // every call the sim answered came over the socket
}

TEST(conformance_calls_cross_tls_to_the_mode_host) {
  crossed<AlpacaH>("paper-api.alpaca.markets");
  crossed<AlpacaLiveH>("api.alpaca.markets");
  crossed<SchwabH>("api.schwabapi.com");
  crossed<TradeStationH>("sim-api.tradestation.com", "signin.tradestation.com");
  crossed<TradeStationLiveH>("api.tradestation.com", "signin.tradestation.com");
}

// ---- TLS

Reply raw_get(int port, const std::string &url = "https://paper-api.alpaca.markets/v2/positions", HttpsOptions o = HttpsOptions(),   // public-endpoint: Alpaca (test)
              bool keep = false) {
  HttpsOptions l = loopback(port);
  if(keep) {
    l.timeout_ms = o.timeout_ms;
    l.get_retries = o.get_retries;
    l.max_response_bytes = o.max_response_bytes;
    l.log = o.log;
  }
  return https_transport(gate("alpaca", Mode::Paper), l)("GET", url, {}, "", "");
}

TEST(tls_untrusted_certificate_is_refused) {
  mock::Server s([](const mock::Request &) { return mock::respond(200, "[]"); }, "untrusted");
  Reply r = raw_get(s.port());
  CHECK_EQ(r.status, 0);
  CHECK(has(r.error, "TLS refused"));
  CHECK_EQ(s.requests(), 0);       // no request was ever sent
  CHECK_EQ(s.connections(), 1);    // and no retry, even for a GET
  // the adapter sees no answer (infra) and its error names TLS
  sim::SimBook book;
  AlpacaBroker a(Mode::Paper, "AKSIMKEY0001", "SIMSECRETalpaca99", https_transport(gate("alpaca", Mode::Paper), loopback(s.port())), "");
  std::string msg;
  CHECK_EQ(err_class([&] { a.positions(); }, &msg), std::string("infra"));
  CHECK(has(msg, "TLS"));
  CHECK_EQ(s.requests(), 0);
}

TEST(tls_wrong_host_name_is_refused) {
  mock::Server s([](const mock::Request &) { return mock::respond(200, "[]"); }, "wronghost");   // test CA, localhost only
  Reply r = raw_get(s.port());
  CHECK_EQ(r.status, 0);
  CHECK(has(r.error, "TLS refused"));
  CHECK_EQ(s.requests(), 0);
}

TEST(tls_without_the_test_ca_is_refused) {
  mock::Server s([](const mock::Request &) { return mock::respond(200, "[]"); });
  HttpsOptions o = loopback(s.port());
  o.loopback_ca_file = mock::fixture("untrusted.pem");   // trusting another certificate: the test CA's is refused
  Reply r = https_transport(gate("alpaca", Mode::Paper), o)("GET", "https://paper-api.alpaca.markets/v2/positions", {}, "", "");   // public-endpoint: Alpaca (test)
  CHECK_EQ(r.status, 0);
  CHECK(has(r.error, "TLS refused"));
  CHECK_EQ(s.requests(), 0);
}

// ---- timeouts and retries

bool wait_for(const std::function<bool()> &f, int ms = 5000) {
  for(int i = 0; i < ms / 20; i++) {
    if(f()) return true;
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
  }
  return f();
}

TEST(timeout_get_is_retried_then_no_answer) {
  mock::Server s([](const mock::Request &) {
    mock::Response a = mock::respond(200, "[]");
    a.delay_ms = 3000;
    return a;
  });
  HttpsOptions o;
  o.timeout_ms = 300;
  o.get_retries = 2;
  Reply r = raw_get(s.port(), "https://paper-api.alpaca.markets/v2/positions", o, true);   // public-endpoint: Alpaca (test)
  CHECK_EQ(r.status, 0);
  CHECK(has(r.error, "timeout"));
  CHECK(wait_for([&] { return s.requests() >= 3; }));
  CHECK_EQ(s.requests(), 3);   // 1 + 2 retries
  std::string rid;
  for(const auto &q : s.seen()) {   // the same request id on every attempt
    if(rid.empty()) rid = q.header("X-Request-ID");
    CHECK_EQ(q.header("X-Request-ID"), rid);
  }
}

TEST(a_write_is_never_retried) {
  for(const char *m : {"POST", "PUT", "PATCH", "DELETE"}) {
    mock::Server s([](const mock::Request &) {
      mock::Response a = mock::respond(200, "{}");
      a.delay_ms = 3000;
      return a;
    });
    HttpsOptions o = loopback(s.port());
    o.timeout_ms = 300;
    o.get_retries = 5;
    std::string url = std::string(m) == "POST" ? "https://paper-api.alpaca.markets/v2/orders" : "https://paper-api.alpaca.markets/v2/orders/123";   // public-endpoint: Alpaca (test)
    Reply r = https_transport(gate("alpaca", Mode::Paper), o)(m, url, {}, std::string(m) == "DELETE" ? "" : "{\"qty\":\"1\"}", "application/json");
    CHECK_EQ(r.status, 0);
    CHECK(has(r.error, "timeout"));
    std::this_thread::sleep_for(std::chrono::milliseconds(500));
    CHECK_EQ(s.requests(), 1);
    if(!s.seen().empty()) CHECK_EQ(s.seen()[0].method, std::string(m));
  }
}

TEST(server_errors_retry_gets_only) {
  std::atomic<int> n{0};
  mock::Server s([&](const mock::Request &) { return ++n <= 2 ? mock::respond(503, "{\"message\":\"busy\"}") : mock::respond(200, "[]"); });
  Reply r = raw_get(s.port());
  CHECK_EQ(r.status, 200);   // two 503s, then the answer
  CHECK_EQ(s.requests(), 3);
  n = 0;
  Reply w = https_transport(gate("alpaca", Mode::Paper), loopback(s.port()))("POST", "https://paper-api.alpaca.markets/v2/orders", {}, "{}",   // public-endpoint: Alpaca (test)
                                                                                 "application/json");
  CHECK_EQ(w.status, 503);   // a write: once, the 503 goes back (the adapter reads the order again)
  CHECK_EQ(s.requests(), 4);
  mock::Server busy([](const mock::Request &) { return mock::respond(429, "{\"message\":\"too many\"}", {{"Retry-After", "3"}}); });
  Reply q = raw_get(busy.port());
  CHECK_EQ(q.status, 429);   // the broker's rate limit is not retried here (classed rate by the adapter)
  CHECK_EQ(busy.requests(), 1);
  CHECK_EQ(q.retry_after(), 3.0);
}

TEST(an_answer_over_the_cap_is_refused) {
  mock::Server s([](const mock::Request &) {
    mock::Response a = mock::respond(200, "[");
    a.pad_bytes = 3 << 20;
    return a;
  });
  HttpsOptions o;
  o.timeout_ms = 20000;
  o.get_retries = 2;
  o.max_response_bytes = 1 << 20;
  Reply r = raw_get(s.port(), "https://paper-api.alpaca.markets/v2/positions", o, true);   // public-endpoint: Alpaca (test)
  CHECK_EQ(r.status, 0);
  CHECK(has(r.error, "over 1048576 bytes"));
  CHECK(r.text.empty());
  CHECK_EQ(s.requests(), 1);   // not retried
}

// ---- the network switch (etc/broker_network.json)

TEST(the_shipped_switch_is_off) {
  NetworkSwitch n = load_broker_network(OSA_BUILD_REPO, "");
  CHECK(!n.enabled);
  CHECK(has(n.why, "\"enabled\" is false"));
  osa::J j;
  CHECK(osa::read_json(std::string(OSA_BUILD_REPO) + "/etc/broker_network.json", j));
  CHECK(j.is_object() && j["enabled"] == false);
}

TEST(gate_off_refuses_before_any_connection) {
  mock::Server s([](const mock::Request &) { return mock::respond(200, "[]"); });
  std::string off = osa_test::scratch("https_net_off");
  put(off + "/etc/broker_network.json", "{\"enabled\": false}\n");
  for(const std::string &repo : {off, std::string(OSA_BUILD_REPO), osa_test::scratch("https_net_none")}) {
    Transport t = https_transport(gate("alpaca", Mode::Paper, repo), loopback(s.port()));
    std::string msg;
    CHECK_EQ(err_class([&] { t("GET", "https://paper-api.alpaca.markets/v2/positions", {}, "", ""); }, &msg), std::string("config"));   // public-endpoint: Alpaca (test)
    CHECK(has(msg, "broker network off"));
    CHECK(has(msg, "nothing sent"));
    AlpacaBroker a(Mode::Paper, "AKSIMKEY0001", "SIMSECRETalpaca99", t, "");
    CHECK_EQ(err_class([&] { a.place(buy("opc1ABCDoffn0")); }), std::string("config"));
  }
  CHECK_EQ(s.connections(), 0);
}

TEST(network_switch_file_is_strict) {
  std::string repo = osa_test::scratch("https_net_repo"), data = osa_test::scratch("https_net_data");
  put(repo + "/etc/broker_network.json", "{\"enabled\": true}\n");
  CHECK(load_broker_network(repo, data).enabled);
  for(const char *bad : {"{\"enabled\": \"true\"}", "{\"enabled\": 1}", "{\"enabled\": true, \"verify_tls\": false}", "[true]", "not json",
                         "{\"schema\": \"broker_network/2\", \"enabled\": true}", "{}"}) {
    put(data + "/etc/broker_network.json", bad);   // the data root's copy counts first, and a bad one is off
    NetworkSwitch n = load_broker_network(repo, data);
    CHECK(!n.enabled);
    CHECK(has(n.why, "broker network off"));
  }
  put(data + "/etc/broker_network.json", "{\"enabled\": false}");
  CHECK(!load_broker_network(repo, data).enabled);   // the owner's data root copy turns it off over the repo
  put(repo + "/etc/broker_network.json", "{\"enabled\": false}\n");
  put(data + "/etc/broker_network.json", "{\"schema\": \"broker_network/1\", \"enabled\": true, \"description\": \"owner\"}");
  CHECK(load_broker_network(repo, data).enabled);   // the owner's step to turn it on
}

TEST(a_prod_check_refusal_sends_nothing) {
  mock::Server s([](const mock::Request &) { return mock::respond(200, "[]"); });
  NetGate g = gate("alpaca", Mode::Paper);
  g.prod = [](Mode) { return std::string("not promoted"); };
  std::string msg;
  CHECK_EQ(err_class([&] { https_transport(g, loopback(s.port()))("GET", "https://paper-api.alpaca.markets/v2/positions", {}, "", ""); }, &msg),   // public-endpoint: Alpaca (test)
           std::string("config"));
  CHECK(has(msg, "not promoted"));
  g.prod = nullptr;   // no check at all: refused too (fail closed)
  CHECK_EQ(err_class([&] { https_transport(g, loopback(s.port()))("GET", "https://paper-api.alpaca.markets/v2/positions", {}, "", ""); }, &msg),   // public-endpoint: Alpaca (test)
           std::string("config"));
  CHECK_EQ(s.connections(), 0);
}

// ---- paper / live hosts and trading paths only

TEST(paper_and_live_host_selection) {
  auto ok = [](const std::string &api, Mode m, const std::string &method, const std::string &url) {
    return net_gate_check(gate(api, m), method, url);
  };
  CHECK_EQ(ok("alpaca", Mode::Paper, "GET", "https://paper-api.alpaca.markets/v2/positions"), std::string());   // public-endpoint: Alpaca (test)
  CHECK_EQ(ok("alpaca", Mode::Paper, "GET", "https://paper-api.alpaca.markets/v2/orders:by_client_order_id?client_order_id=x"), std::string());   // public-endpoint: Alpaca (test)
  CHECK_EQ(ok("alpaca", Mode::Live, "POST", "https://api.alpaca.markets/v2/orders"), std::string());   // public-endpoint: Alpaca (test)
  CHECK(has(ok("alpaca", Mode::Paper, "GET", "https://api.alpaca.markets/v2/positions"), "is a live host"));   // public-endpoint: Alpaca (test)
  CHECK(has(ok("alpaca", Mode::Live, "GET", "https://paper-api.alpaca.markets/v2/positions"), "is a paper host"));   // public-endpoint: Alpaca (test)
  CHECK(has(ok("schwab", Mode::Paper, "GET", "https://api.schwabapi.com/trader/v1/accounts"), "no paper host"));   // public-endpoint: Schwab (test)
  CHECK_EQ(ok("schwab", Mode::Live, "GET", "https://api.schwabapi.com/trader/v1/accounts/accountNumbers"), std::string());   // public-endpoint: Schwab (test)
  CHECK_EQ(ok("schwab", Mode::Live, "POST", "https://api.schwabapi.com/v1/oauth/token"), std::string());   // public-endpoint: Schwab (test)
  CHECK_EQ(ok("tradestation", Mode::Paper, "GET", "https://sim-api.tradestation.com/v3/brokerage/accounts"), std::string());   // public-endpoint: TradeStation (test)
  CHECK_EQ(ok("tradestation", Mode::Paper, "POST", "https://signin.tradestation.com/oauth/token"), std::string());   // public-endpoint: TradeStation (test)
  CHECK_EQ(ok("tradestation", Mode::Live, "POST", "https://signin.tradestation.com/oauth/token"), std::string());   // public-endpoint: TradeStation (test)
  CHECK(has(ok("tradestation", Mode::Paper, "GET", "https://api.tradestation.com/v3/brokerage/accounts"), "is a live host"));   // public-endpoint: TradeStation (test)
  CHECK(has(ok("tradestation", Mode::Live, "GET", "https://sim-api.tradestation.com/v3/brokerage/accounts"), "is a paper host"));   // public-endpoint: TradeStation (test)
  // never a quote, bar or any other host or path; webull never uses this transport
  CHECK(has(ok("alpaca", Mode::Paper, "GET", "https://data.alpaca.markets/v2/stocks/bars"), "not a host of alpaca"));   // public-endpoint: Alpaca (test)
  CHECK(has(ok("alpaca", Mode::Paper, "GET", "https://paper-api.alpaca.markets/v2/assets"), "not a trading path"));   // public-endpoint: Alpaca (test)
  CHECK(has(ok("schwab", Mode::Live, "GET", "https://api.schwabapi.com/marketdata/v1/quotes"), "not a trading path"));   // public-endpoint: Schwab (test)
  CHECK(has(ok("tradestation", Mode::Live, "GET", "https://api.tradestation.com/v3/marketdata/barcharts/X"), "not a trading path"));   // public-endpoint: TradeStation (test)
  CHECK(!ok("webull", Mode::Paper, "GET", "https://example.invalid/x").empty());
  // URL shapes
  CHECK(has(ok("alpaca", Mode::Paper, "GET", "http://paper-api.alpaca.markets/v2/positions"), "not an https URL"));   // public-endpoint: Alpaca (test)
  CHECK(has(ok("alpaca", Mode::Paper, "GET", "https://paper-api.alpaca.markets:8443/v2/positions"), "port"));   // public-endpoint: Alpaca (test)
  CHECK(has(ok("alpaca", Mode::Paper, "GET", "https://u" "@paper-api.alpaca.markets/v2/positions"), "user"));   // a user part
  CHECK(has(ok("alpaca", Mode::Paper, "GET", "https://paper-api.alpaca.markets/v2/orders/../assets"), "dot segment"));   // public-endpoint: Alpaca (test)
  CHECK(has(ok("alpaca", Mode::Paper, "GET", "https://paper-api.alpaca.markets/v2/positions x"), "space"));   // public-endpoint: Alpaca (test)
  CHECK(has(ok("alpaca", Mode::Paper, "TRACE", "https://paper-api.alpaca.markets/v2/positions"), "method"));   // public-endpoint: Alpaca (test)
}

TEST(adapters_reach_the_host_of_their_mode_over_https) {
  for(Mode m : {Mode::Paper, Mode::Live}) {
    sim::SimBook book;
    std::string host = m == Mode::Live ? "api.alpaca.markets" : "paper-api.alpaca.markets";
    Transport api = sim::alpaca(book, "https://" + host);
    mock::Server s([&](const mock::Request &r) { return answer(api, r); });
    AlpacaBroker a(m, "AKSIMKEY0001", "SIMSECRETalpaca99", https_transport(gate("alpaca", m), loopback(s.port())), "");
    a.positions();
    CHECK_EQ(s.requests(), 1);
    if(!s.seen().empty()) CHECK_EQ(s.seen()[0].host, host);
    // the same adapter with the other mode's transport is refused before any connection
    Mode other = m == Mode::Live ? Mode::Paper : Mode::Live;
    AlpacaBroker crossed(m, "AKSIMKEY0001", "SIMSECRETalpaca99", https_transport(gate("alpaca", other), loopback(s.port())), "");
    CHECK_EQ(err_class([&] { crossed.positions(); }), std::string("config"));
    CHECK_EQ(s.connections(), 1);
  }
}

// ---- headers kept, request ids, redaction

TEST(headers_and_request_ids_are_kept) {
  sim::SimBook book;
  Transport api = sim::alpaca(book, "https://paper-api.alpaca.markets");   // public-endpoint: Alpaca (test)
  mock::Server s([&](const mock::Request &r) { return answer(api, r); });
  Transport t = https_transport(gate("alpaca", Mode::Paper), loopback(s.port()));
  AlpacaBroker a(Mode::Paper, "AKSIMKEY0001", "SIMSECRETalpaca99", t, "");
  a.place(buy("opc1ABCDhdrn0"));
  auto seen = s.seen();
  CHECK_EQ(seen.size(), 1u);
  if(!seen.empty()) {
    CHECK_EQ(seen[0].header("APCA-API-KEY-ID"), std::string("AKSIMKEY0001"));   // the caller's headers go as they are   // public-endpoint: Alpaca (its key header name)
    CHECK_EQ(seen[0].header("Content-Type"), std::string("application/json"));
    CHECK(has(seen[0].body, "\"client_order_id\":\"opc1ABCDhdrn0\""));         // our client order id, untouched
    CHECK_EQ(seen[0].header("X-Request-ID").rfind("osa-", 0), 0u);
    CHECK(seen[0].header("Expect").empty());
  }
  Reply r = t("GET", "https://paper-api.alpaca.markets/v2/positions", {{"X-Request-ID", "caller-id-1"}}, "", "");   // public-endpoint: Alpaca (test)
  CHECK_EQ(s.seen().back().header("X-Request-ID"), std::string("caller-id-1"));   // a caller's id is kept
  CHECK_EQ(r.header("X-Request-ID").rfind("mock-", 0), 0u);                       // the broker's id comes back
  std::string msg;
  CHECK_EQ(err_class([&] { t("GET", "https://paper-api.alpaca.markets/v2/positions", {{"X-Evil", "a\r\nInjected: 1"}}, "", ""); }, &msg),   // public-endpoint: Alpaca (test)
           std::string("config"));
}

TEST(log_lines_are_redacted) {
  sim::SimBook book;
  Transport api = sim::schwab(book);
  mock::Server s([&](const mock::Request &r) { return answer(api, r); });
  std::vector<std::string> lines;
  HttpsOptions o = loopback(s.port());
  o.log = [&](const std::string &l) { lines.push_back(l); };
  Transport t = https_transport(gate("schwab", Mode::Live), o);
  double now = 1000;
  auto auth = std::make_shared<OAuth>("https://api.schwabapi.com/v1/oauth/token", "SIMAPPKEY01", "SIMSECRETschwab77", "SIMREFRESH-1",   // public-endpoint: Schwab (test)
                                      "SCHWAB_REFRESH_TOKEN", t, [&] { return now; });
  OpenSchwab sb(Mode::Live, auth, "87654321", t, osa_test::scratch("https_redact"));
  sb.positions();
  sb.do_place(buy("opc1ABCDlogn0"));
  book.echo_next = "bad request for SIMSECRETschwab77";
  std::string msg;
  err_class([&] { sb.positions(); }, &msg);
  CHECK(!has(msg, "SIMSECRETschwab77"));
  CHECK(lines.size() >= 4);
  for(const auto &l : lines) {
    for(const char *bad : {"SIMAPPKEY01", "SIMSECRETschwab77", "SIMREFRESH", "SIMACCESS", "Bearer", "Authorization", "grant_type",
                           "refresh_token", "access_token", "87654321", "client_order_id", "?"})
      if(has(l, bad)) {
        std::cout << "  log shows " << bad << ": " << l << "\n";
        CHECK(false);
      }
    CHECK(has(l, "request id osa-"));
  }
  bool path = false;
  for(const auto &l : lines) path |= has(l, "api.schwabapi.com/v1/oauth/token -> 200");
  CHECK(path);
  // a secret header value is redacted even from a refusal line
  std::vector<std::string> l2;
  HttpsOptions o2 = loopback(s.port());
  o2.log = [&](const std::string &l) { l2.push_back(l); };
  NetGate g = gate("schwab", Mode::Live);
  g.prod = [](Mode) { return std::string("switch off"); };
  err_class([&] { https_transport(g, o2)("GET", "https://api.schwabapi.com/trader/v1/accounts", {{"Authorization", "Bearer SIMACCESS77"}}, "", ""); });   // public-endpoint: Schwab (test)
  CHECK_EQ(l2.size(), 1u);
  for(const auto &l : l2) CHECK(!has(l, "SIMACCESS77"));
}

// ---- OAuth 2 over HTTPS: the token kept in memory, refreshed on expiry and after a 401, the renewed refresh token saved

template <class B>
void oauth_over_https(const std::string &api_name, Mode m, const std::string &token_url, const std::string &host) {
  sim::SimBook book;
  Transport api = api_name == "schwab" ? sim::schwab(book) : sim::tradestation(book, host);
  mock::Server s([&](const mock::Request &r) { return answer(api, r); });
  Transport t = https_transport(gate(api_name, m), loopback(s.port()));
  double now = 1000;
  std::vector<std::pair<std::string, std::string>> saved;
  auto auth = std::make_shared<OAuth>(token_url, "SIMCLIENTX", "SIMSECRETxx99", "SIMREFRESH-1", "REFRESH_NAME", t, [&] { return now; },
                                      [&](const std::string &n, const std::string &v) { saved.push_back({n, v}); });
  B b(m, auth, "", t, osa_test::scratch("https_oauth_" + api_name));
  b.budget().now = [x = 0.0]() mutable { return x += 10; };
  b.positions();
  b.positions();
  CHECK_EQ(book.token_calls, 1);   // kept in memory
  CHECK_EQ(saved.size(), 1u);      // the renewed refresh token goes to the saver (the key store), never a file
  now += 1800;                     // expired
  b.positions();
  CHECK_EQ(book.token_calls, 2);
  book.unauth_next = true;         // a 401: one refresh, one retry, the call succeeds
  b.positions();
  CHECK_EQ(book.token_calls, 3);
  int token_posts = 0;
  for(const auto &r : s.seen())
    if(r.method == "POST" && (r.target == "/v1/oauth/token" || r.target == "/oauth/token")) {
      token_posts++;
      CHECK_EQ(r.header("Content-Type"), std::string("application/x-www-form-urlencoded"));
      CHECK(has(r.body, "grant_type=refresh_token"));
    }
  CHECK_EQ(token_posts, 3);
  for(const auto &r : s.seen())
    if(r.target.find("oauth") == std::string::npos) CHECK(has(r.header("Authorization"), "Bearer SIMACCESS"));
}

TEST(oauth_refresh_over_https) {
  oauth_over_https<Open<SchwabBroker>>("schwab", Mode::Live, "https://api.schwabapi.com/v1/oauth/token", "https://api.schwabapi.com");   // public-endpoint: Schwab (test)
  oauth_over_https<TradeStationBroker>("tradestation", Mode::Paper, "https://signin.tradestation.com/oauth/token",   // public-endpoint: TradeStation (test)
                                       "https://sim-api.tradestation.com");   // public-endpoint: TradeStation (test)
  oauth_over_https<TradeStationBroker>("tradestation", Mode::Live, "https://signin.tradestation.com/oauth/token", "https://api.tradestation.com");   // public-endpoint: TradeStation (test)
}

// ---- the registry with the HTTPS transport

TEST(registry_builds_rest_brokers_on_https) {
  sim::SimBook book;
  Transport api = sim::alpaca(book, "https://paper-api.alpaca.markets");   // public-endpoint: Alpaca (test)
  mock::Server s([&](const mock::Request &r) { return answer(api, r); });
  MakeOptions o;
  o.state_dir = osa_test::scratch("https_registry");
  o.http = https_transport(gate("alpaca", Mode::Paper), loopback(s.port()));
  o.env = [](const std::string &k) { return k.rfind("ALPACA_PAPER_", 0) == 0 ? std::string("SIMVALUE01") : std::string(); };
  auto b = make_api_broker("alpaca", Mode::Paper, o);
  b->place(buy("opc1ABCDregn0"));
  CHECK_EQ(b->order("opc1ABCDregn0").status, std::string("accepted"));
  CHECK_EQ(book.places, 1);
  CHECK_EQ(s.requests(), 2);
}

// ---- the PROD venue's transport: switch + the core's PROD conditions, before every attempt

namespace {
osa::CoreConfig core_cfg(const std::string &name, const std::string &run_mode) {
  osa::J j = {{"name", name}, {"run_mode", run_mode}, {"broker", "alpaca"}, {"model", "sip_rules"},
               {"settings", {{"max_position_dollars", 900}, {"max_risk_per_trade", 40}, {"max_daily_loss", 80}, {"max_total_exposure", 2000},
                             {"max_open_positions", 2}, {"max_shares", 400}, {"min_price", 2}, {"max_price", 50}}}};
  osa::CoreConfig c;
  std::vector<std::string> e;
  if(!osa::load_core_config(j, c, e))
    for(auto &x : e) std::cout << "load: " << x << "\n";
  return c;
}
}  // namespace

TEST(venue_transport_needs_the_switch_and_prod) {
  using osa::J;
  sim::SimBook book;
  Transport api = sim::alpaca(book, "https://paper-api.alpaca.markets");   // public-endpoint: Alpaca (test)
  mock::Server s([&](const mock::Request &r) { return answer(api, r); });
  std::string root = osa_test::scratch("https_venue");
  auto call = [&](const osa::CoreConfig &cfg, Mode m, std::string *msg) {
    Transport t = osa::venue_transport(cfg, root, OSA_BUILD_REPO, "alpaca", m, loopback(s.port()));
    std::string host = m == Mode::Live ? "https://api.alpaca.markets" : "https://paper-api.alpaca.markets";   // public-endpoint: Alpaca (test)
    return err_class([&] { t("GET", host + "/v2/positions", {}, "", ""); }, msg);
  };
  osa::CoreConfig paper = core_cfg("hv_core", "paper");
  std::string msg;
  CHECK_EQ(call(paper, Mode::Paper, &msg), std::string("config"));   // the shipped switch (repo etc) is off
  CHECK(has(msg, "broker network off"));
  put(root + "/etc/broker_network.json", "{\"enabled\": true}");      // the owner's switch in the data root
  CHECK_EQ(call(paper, Mode::Paper, &msg), std::string("config"));   // no live_limits.json
  CHECK(has(msg, "PROD refused"));
  put(osa::live_limits_path(root),
      J{{"max_position_dollars", 1000}, {"max_total_exposure", 3000}, {"max_risk_per_trade", 50}, {"max_daily_loss", 100},
        {"max_drawdown_from_peak", 150}, {"min_price", 1}, {"max_price", 100}, {"max_shares", 500}, {"max_open_positions", 2},
        {"max_orders_per_minute", 10}, {"max_orders_per_day", 50}}.dump());
  CHECK_EQ(call(paper, Mode::Paper, &msg), std::string("config"));
  CHECK(has(msg, "not promoted"));
  put(root + "/cores/hv_core/promotions/2026-12-11.json", J{{"core", "hv_core"}, {"ok", true}}.dump());
  CHECK_EQ(call(paper, Mode::Paper, &msg), std::string("config"));
  CHECK(has(msg, "switch"));
  put(osa::live_switch_path(root), J{{"hv_core", "paper"}}.dump());
  CHECK_EQ(s.connections(), 0);
  CHECK_EQ(call(paper, Mode::Paper, &msg), std::string());            // all four: the paper host is called
  CHECK_EQ(s.requests(), 1);
  CHECK_EQ(call(paper, Mode::Live, &msg), std::string("config"));     // a paper core never reaches a live host
  CHECK(has(msg, "runs paper"));
  osa::CoreConfig live = core_cfg("hv_core", "live");
  CHECK_EQ(call(live, Mode::Live, &msg), std::string("config"));      // live run_mode + switch paper = paper
  CHECK(has(msg, "runs paper"));
  put(osa::live_switch_path(root), J{{"hv_core", "live"}}.dump());
  CHECK_EQ(call(live, Mode::Paper, &msg), std::string("config"));     // live now: the paper host is refused
  CHECK(!osa::prod_net_check(live, root, osa::RunMode::Virtual).empty());
  put(osa::live_switch_path(root), J{{"hv_core", "off"}}.dump());    // the switch off stops the next call at once
  CHECK_EQ(call(paper, Mode::Paper, &msg), std::string("config"));
  CHECK_EQ(s.requests(), 1);
  // one redacted line per attempt in the broker folder
  auto log = osa::read_jsonl(root + "/brokers/alpaca/paper/https_calls.jsonl");
  CHECK(!log.empty());
}

TEST(library_version) {
  std::string v = https_library_version();
  std::cout << "  " << v << "\n";
  CHECK(has(v, "libcurl "));
}

TEST_MAIN()
