/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// broker_oauth_test: offline tests of the OAuth brokers (broker_http.h OAuth + order map, broker_schwab.h,
// broker_tradestation.h): a fake transport, scratch token / map files; no network, no keys.
//   osa_broker_oauth_test            exit 0 when every check passes
#include <cstdio>
#include <unistd.h>

#include "broker_schwab.h"
#include "broker_tradestation.h"

using namespace otr;
using namespace otr::broker;
namespace fs = std::filesystem;

static int pass = 0, failn = 0;
static void check(const char *what, bool ok) { std::printf("%s %s\n", ok ? "ok  " : "FAIL", what); (ok ? pass : failn)++; }
template <class F> static std::string throws(F f) { try { f(); } catch(const std::exception &e) { return e.what(); } return ""; }

struct Fake {
    struct Sent { std::string method, url, body; std::vector<std::string> headers; };
    std::vector<Sent> sent;
    std::map<std::string, std::vector<http::Reply>> answers;     // "METHOD url-without-query" -> replies
    http::Transport t() {
        return [this](const std::string &m, const std::string &url, const std::vector<std::string> &h, const std::string &b) {
            sent.push_back({m, url, b, h});
            std::string key = m + " " + url.substr(0, url.find('?'));
            auto it = answers.find(key);
            http::Reply r;
            if(it == answers.end() || it->second.empty()) { r.status = 404; r.body = {{"message", "no fake for " + key}}; return r; }
            r = it->second.front();
            it->second.erase(it->second.begin());
            return r;
        };
    }
    void on(const std::string &k, long st, J body, std::map<std::string, std::string> hdr = {}) {
        http::Reply r; r.status = st; r.body = std::move(body); r.headers = std::move(hdr); answers[k].push_back(r);
    }
    bool sent_header(size_t i, const std::string &h) const { for(auto &x : sent[i].headers) if(x == h) return true; return false; }
};

static J order(const std::string &cid, const std::string &type, const std::string &side, const std::string &qty, J limit, J stop, const std::string &session = "CORE") {
    J o = {{"client_order_id", cid}, {"symbol", "abc"}, {"order_type", type}, {"side", side}, {"quantity", qty}, {"support_trading_session", session}};
    if(!limit.is_null()) o["limit_price"] = limit;
    if(!stop.is_null()) o["stop_price"] = stop;
    return o;
}

int main() {
    setvbuf(stdout, nullptr, _IONBF, 0);
    char tmpl[] = "/tmp/osa_oauth_test.XXXXXX";
    std::string dir = mkdtemp(tmpl);
    double now = 1800000000;
    auto clock = [&now] { return now; };
    auto nosleep = [](double) {};

    // ---- OAuth: login, refresh, expiry, Basic vs form client auth, 401 -> refresh once
    http::OAuthConfig sc = schwab::oauth_config();
    sc.client_id = "APPKEY123"; sc.client_secret = "APPSECRET456"; sc.redirect_uri = "https://127.0.0.1";
    Fake f;
    auto tokens = std::make_shared<std::map<std::string, std::string>>();
    auto auth = std::make_shared<http::OAuth>(sc, dir + "/schwab/live/token/oauth.json", f.t(), clock, session_tokens::memory_store(tokens));
    check("no token yet: an auth error naming osa_broker_login", throws([&] { auth->access_token(); }).find("osa_broker_login --api schwab") != std::string::npos);
    std::string url = auth->login_url("st8");
    check("login URL: authorize page, client id, redirect, state", url.rfind(schwab::AUTHORIZE_URL, 0) == 0 && url.find("client_id=APPKEY123") != std::string::npos &&
                                                                       url.find("redirect_uri=https%3A%2F%2F127.0.0.1") != std::string::npos && url.find("state=st8") != std::string::npos);
    f.on(std::string("POST ") + schwab::TOKEN_URL, 200, {{"access_token", "ACC1TOKEN"}, {"refresh_token", "REF1TOKEN"}, {"expires_in", 1800}});
    auth->login_with("https://127.0.0.1/?code=C0DE%40x&session=s&state=st8");
    check("login: the code (URL-decoded) exchanged with HTTP Basic client auth", f.sent.back().body.find("code=C0DE%40x") != std::string::npos &&
                                                                                    f.sent_header(f.sent.size() - 1, "Authorization: Basic " + http::base64("APPKEY123:APPSECRET456")));
    struct stat st;
    check("the tokens are in the store (schwab/live/oauth), no token file", auth->record() == "schwab/live/oauth" &&
          (*tokens)["schwab/live/oauth"].find("ACC1TOKEN") != std::string::npos && stat((dir + "/schwab/live/token/oauth.json").c_str(), &st) != 0);
    check("a fresh access token is used as is", auth->access_token() == "ACC1TOKEN" && f.sent.size() == 1);
    check("the refresh token has 7 days (Schwab)", std::fabs(auth->refresh_days_left() - 7) < 1e-6);
    now += 1700;
    f.on(std::string("POST ") + schwab::TOKEN_URL, 200, {{"access_token", "ACC2TOKEN"}, {"refresh_token", "REF1TOKEN"}, {"expires_in", 1800}});
    check("under 2 minutes left: refreshed with the refresh token", auth->access_token() == "ACC2TOKEN" && f.sent.back().body.find("grant_type=refresh_token") != std::string::npos);
    now += 8 * 86400;
    check("after 7 days: login needed, no call", throws([&] { auth->access_token(); }).find("refresh token expired") != std::string::npos);

    // ---- a plain oauth.json from before is refused (never read) and names the migration; a store that cannot be read
    {
        std::filesystem::create_directories(dir + "/plain/live/token");
        { std::ofstream o(dir + "/plain/live/token/oauth.json"); o << R"({"access_token":"MADE-UP-PLAIN","expires_at":9999999999})"; }
        auto pa = std::make_shared<http::OAuth>(sc, dir + "/plain/live/token/oauth.json", f.t(), clock, session_tokens::memory_store(tokens));
        std::string e = throws([&] { pa->access_token(); });
        check("a plain oauth.json is refused, names the migration, is never read", e.find("osa_webull_2fa_migrate.sh") != std::string::npos &&
              e.find("MADE-UP-PLAIN") == std::string::npos);
        session_tokens::Store broken;
        broken.get = [](const std::string &, std::string &, std::string &why) { why = "locked (made up)"; return false; };
        broken.put = [](const std::string &, const std::string &, std::string &) { return false; };
        auto ba = std::make_shared<http::OAuth>(sc, dir + "/b/live/token/oauth.json", f.t(), clock, broken);
        check("a store that cannot be read: an auth error, no call", throws([&] { ba->access_token(); }).find("locked (made up)") != std::string::npos);
    }

    // ---- Schwab broker
    now = 1800000000;
    Fake g;
    auto sa = std::make_shared<http::OAuth>(sc, dir + "/s2/token/oauth.json", g.t(), clock, session_tokens::memory_store(tokens));
    g.on(std::string("POST ") + schwab::TOKEN_URL, 200, {{"access_token", "SACC"}, {"refresh_token", "SREF"}, {"expires_in", 1800}});
    sa->login_with("SCODE");
    check("Schwab paper is refused (no paper account)", throws([&] { schwab::SchwabBroker x("paper", dir + "/s2", g.t(), sa); }).find("no paper account") != std::string::npos);
    schwab::SchwabBroker sb("live", dir + "/s2", g.t(), sa, "", schwab::Options(), nosleep);
    std::string base = std::string(schwab::HOST) + "/trader/v1/accounts";
    g.on("GET " + base + "/accountNumbers", 200, J::array({{{"accountNumber", "12345678"}, {"hashValue", "HASHX"}}}));
    g.on("GET " + base + "/HASHX", 200, {{"securitiesAccount", {{"type", "CASH"}, {"currentBalances", {{"cashAvailableForTrading", 900.5}, {"cashBalance", 1000.0}, {"unsettledCash", 99.5}}},
                                                                 {"positions", J::array({{{"longQuantity", 10}, {"instrument", {{"symbol", "abc"}}}}, {{"longQuantity", 0}, {"shortQuantity", 5}, {"instrument", {{"symbol", "XYZ"}}}}})}}}});
    check("Schwab: account type CASH, settled = cash available for trading", sb.account_type() == "CASH" && sb.settled_cash() == J(900.5));
    J p = sb.positions();
    check("Schwab: positions longs only", p.size() == 1 && p["ABC"] == J(10.0));
    check("Schwab: bearer token header", g.sent_header(g.sent.size() - 1, "Authorization: Bearer SACC"));
    check("Schwab live: place refused (read-only until the owner's go)", throws([&] { sb.place(J::array({order("e1", "LIMIT", "BUY", "100", "2.50", J())}), J()); }).find("refused") != std::string::npos);
    J so = schwab::to_schwab(J::array({order("e1", "LIMIT", "BUY", "100", "2.50", J(), "ALL")}), J());
    check("Schwab order: LIMIT, SEAMLESS session outside 9:30-16:00, DAY, leg BUY 100 ABC EQUITY",
          so["orderType"] == "LIMIT" && so["session"] == "SEAMLESS" && so["duration"] == "DAY" && so["price"] == "2.50" &&
              so["orderLegCollection"][0]["instruction"] == "BUY" && so["orderLegCollection"][0]["quantity"] == 100 && so["orderLegCollection"][0]["instrument"]["symbol"] == "ABC");
    J oco = schwab::to_schwab(J::array({order("t1", "LIMIT", "SELL", "50", "3.10", J()), order("s1", "STOP_LOSS", "SELL", "50", J(), "2.40")}), "c1");
    check("Schwab OCO: two SINGLE children (LIMIT target, STOP)", oco["orderStrategyType"] == "OCO" && oco["childOrderStrategies"][1]["orderType"] == "STOP" &&
                                                                     oco["childOrderStrategies"][1]["stopPrice"] == "2.40");
    // the order flow, with the test-only write switch (production can't turn it on)
    schwab::SchwabBroker::test_writes() = true;
    g.on("POST " + base + "/HASHX/orders", 201, J(), {{"location", base + "/HASHX/orders/1001"}});
    J pr = sb.place(J::array({order("e1", "LIMIT", "BUY", "100", "2.50", J())}), J());
    check("Schwab place: the order id from the Location header, kept in the map", pr["order_id"] == "1001");
    g.on("PUT " + base + "/HASHX/orders/1001", 201, J(), {{"location", base + "/HASHX/orders/1002"}});
    sb.replace("e1", J(), J(2.555), J());
    J put = J::parse(g.sent.back().body);
    check("Schwab replace: PUT of the whole order with the new price, a new id", put["price"] == "2.56" && put["orderLegCollection"][0]["quantity"] == 100);
    g.on("GET " + base + "/HASHX/orders/1001", 200, {{"orderId", 1001}, {"status", "REPLACED"}, {"orderActivityCollection", J::array({{{"executionLegs", J::array({{{"quantity", 40}, {"price", 2.5}}})}}})}});
    g.on("GET " + base + "/HASHX/orders/1002", 200, {{"orderId", 1002}, {"status", "WORKING"}, {"filledQuantity", 20}, {"orderActivityCollection", J::array({{{"executionLegs", J::array({{{"quantity", 20}, {"price", 2.56}}})}}})}});
    J os = sb.order("e1");
    check("Schwab order(): PARTIAL_FILLED, 60 filled over the chain, VWAP 2.52", os["status"] == "PARTIAL_FILLED" && os["filled_qty"] == J(60.0) &&
                                                                                   std::fabs(os["filled_price"].get<double>() - 2.52) < 1e-9 && os["order_id"] == "1002");
    g.on("DELETE " + base + "/HASHX/orders/1002", 200, J());
    sb.cancel("e1");
    check("Schwab cancel: DELETE the newest order", g.sent.back().method == "DELETE" && g.sent.back().url.find("/orders/1002") != std::string::npos);
    g.on("POST " + base + "/HASHX/orders", 201, J(), {{"location", base + "/HASHX/orders/2000"}});
    g.on("GET " + base + "/HASHX/orders/2000", 200, {{"orderId", 2000}, {"childOrderStrategies", J::array({{{"orderId", 2001}}, {{"orderId", 2002}}})}});
    sb.place(J::array({order("t1", "LIMIT", "SELL", "50", "3.10", J()), order("s1", "STOP_LOSS", "SELL", "50", J(), "2.40")}), "c1");
    g.on("GET " + base + "/HASHX/orders/2002", 200, {{"orderId", 2002}, {"status", "WORKING"}});
    check("Schwab OCO place: the stop leg's own id is ours s1", sb.order("s1")["order_id"] == "2002");
    // a 401 refreshes once and retries
    g.on("GET " + base + "/HASHX/orders/2002", 401, {{"message", "expired"}});
    g.on(std::string("POST ") + schwab::TOKEN_URL, 200, {{"access_token", "SACC2"}, {"refresh_token", "SREF"}, {"expires_in", 1800}});
    g.on("GET " + base + "/HASHX/orders/2002", 200, {{"orderId", 2002}, {"status", "FILLED"}, {"orderActivityCollection", J::array({{{"executionLegs", J::array({{{"quantity", 50}, {"price", 2.4}}})}}})}});
    J f2 = sb.order("s1");
    check("Schwab: a 401 refreshes the token once and retries", f2["status"] == "FILLED" && g.sent_header(g.sent.size() - 1, "Authorization: Bearer SACC2"));
    schwab::SchwabBroker::test_writes() = false;
    g.on("POST " + base + "/HASHX/orders", 400, {{"message", "bad SACC2 token"}});
    schwab::SchwabBroker::test_writes() = true;
    try { sb.place(J::array({order("q", "LIMIT", "BUY", "1", "1.00", J())}), J()); check("400 raises", false); }
    catch(const BrokerError &e) { check("Schwab errors redact the tokens", std::string(e.what()).find("SACC2") == std::string::npos); }
    schwab::SchwabBroker::test_writes() = false;

    // ---- TradeStation broker (simulator = paper)
    http::OAuthConfig tc = tradestation::oauth_config();
    tc.client_id = "TSID"; tc.client_secret = "TSSECRET";
    Fake h;
    auto ta = std::make_shared<http::OAuth>(tc, dir + "/ts/token/oauth.json", h.t(), clock, session_tokens::memory_store(tokens));
    h.on(std::string("POST ") + tradestation::TOKEN_URL, 200, {{"access_token", "TACC"}, {"refresh_token", "TREF"}, {"expires_in", 1200}});
    ta->login_with("http://localhost/?code=TCODE");
    check("TradeStation login: client id + secret in the form (no Basic)", h.sent.back().body.find("client_secret=TSSECRET") != std::string::npos);
    check("TradeStation login URL has the audience", ta->login_url("s").find("audience=https%3A%2F%2Fapi.tradestation.com") != std::string::npos);
    tradestation::TradeStationBroker tb("paper", dir + "/ts", h.t(), ta, "", false, tradestation::Options(), nosleep);
    check("TradeStation paper = the simulator host", tb.host() == std::string(tradestation::SIM_HOST) && !tb.read_only());
    std::string ts = std::string(tradestation::SIM_HOST) + "/v3";
    h.on("GET " + ts + "/brokerage/accounts", 200, {{"Accounts", J::array({{{"AccountID", "SIM111F"}, {"AccountType", "Futures"}}, {{"AccountID", "SIM111M"}, {"AccountType", "Cash"}}})}});
    h.on("GET " + ts + "/brokerage/accounts/SIM111M/balances", 200, {{"Balances", J::array({{{"CashBalance", "5000"}, {"BuyingPower", "4000"}, {"BalanceDetail", {{"UnsettledFunds", "1000"}}}}})}});
    check("TradeStation: the equities account picked, CASH, settled = min(cash, buying power)", tb.account_id() == "SIM111M" && tb.account_type() == "CASH" && tb.settled_cash() == J(4000.0));
    h.on("POST " + ts + "/orderexecution/orders", 200, {{"Orders", J::array({{{"OrderID", "777"}, {"Message", "sent"}}})}});
    tb.place(J::array({order("e1", "LIMIT", "BUY", "100", "2.50", J(), "ALL")}), J());
    J tbody = J::parse(h.sent.back().body);
    check("TradeStation order: Limit, BUY, DYP outside 9:30-16:00, the account, Quantity text",
          tbody["OrderType"] == "Limit" && tbody["TradeAction"] == "BUY" && tbody["TimeInForce"]["Duration"] == "DYP" && tbody["AccountID"] == "SIM111M" && tbody["Quantity"] == "100");
    h.on("PUT " + ts + "/orderexecution/orders/777", 200, {{"OrderID", "777"}});
    tb.replace("e1", J(), J(2.6), J());
    check("TradeStation replace keeps the order id", J::parse(h.sent.back().body)["LimitPrice"] == "2.60");
    h.on("GET " + ts + "/brokerage/accounts/SIM111M/orders/777", 200, {{"Orders", J::array({{{"OrderID", "777"}, {"Status", "FPR"}, {"Legs", J::array({{{"ExecQuantity", "30"}, {"ExecutionPrice", "2.6"}}})}}})}});
    J to = tb.order("e1");
    check("TradeStation order(): FPR = PARTIAL_FILLED, 30 at 2.6", to["status"] == "PARTIAL_FILLED" && to["filled_qty"] == J(30.0) && to["filled_price"] == J(2.6));
    h.on("POST " + ts + "/orderexecution/ordergroups", 200, {{"Orders", J::array({{{"OrderID", "801"}}, {{"OrderID", "802"}}})}});
    tb.place(J::array({order("t1", "LIMIT", "SELL", "50", "3.10", J()), order("s1", "STOP_LOSS", "SELL", "50", J(), "2.40")}), "c1");
    J grp = J::parse(h.sent.back().body);
    check("TradeStation OCO: an order group of type OCO (Limit + StopMarket)", grp["Type"] == "OCO" && grp["Orders"][1]["OrderType"] == "StopMarket");
    h.on("DELETE " + ts + "/orderexecution/orders/802", 200, J());
    tb.cancel("s1");
    check("TradeStation cancel: the stop leg's own id", h.sent.back().url.find("/orders/802") != std::string::npos);
    h.on("POST " + ts + "/orderexecution/orders", 200, {{"Errors", J::array({{{"Message", "Insufficient buying power"}}})}});
    check("TradeStation: a refused order raises its message", throws([&] { tb.place(J::array({order("e9", "LIMIT", "BUY", "1", "1.00", J())}), J()); }).find("Insufficient") != std::string::npos);
    tradestation::TradeStationBroker tl("live", dir + "/tsl", h.t(), ta);
    check("TradeStation live: the live host, read-only, place refused", tl.host() == std::string(tradestation::LIVE_HOST) && tl.read_only() &&
                                                                          throws([&] { tl.place(J::array({order("x", "LIMIT", "BUY", "1", "1.00", J())}), J()); }).find("refused") != std::string::npos);

    fs::remove_all(dir);
    std::printf("== %d passed, %d failed\n", pass, failn);
    return failn ? 1 : 0;
}
