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

// prod_requests_dump: the cases of osa_prod's cpp/osa_trader/broker_oauth_test.cpp run on PROD's C++ brokers
// (broker_http.h, broker_schwab.h, broker_tradestation.h) with a fake transport, printing every request each fake
// saw (method, URL, headers, body), the token files and the results / error texts as one JSON object. Its output is
// prod_requests.json, which tests/test_broker_oauth.py replays on DEV's Python port and compares byte for byte.
// No network, no keys. Regenerate (read only on osa_prod; nothing is written there):
//   P=<osa_prod checkout>/cpp
//   c++ -std=gnu++17 -O1 -ffp-contract=off -I$P/osa_trader -I$P/osa_regression_fit -I$P/osa_managers \
//       -I$P/osa_core_eval -I$P/osa_sip_run -I$P/osa_fetch -I$P/3plibs/third_party prod_requests_dump.cpp \
//       -lcurl -o <scratch>/prod_requests_dump && <scratch>/prod_requests_dump <scratch dir> | \
//       sed "s/<the owner's login name>'s go/the owner's go/g" > prod_requests.json
// (PROD's refusal texts name the owner; DEV's files name no one, so the one word is replaced, nothing else.)
#include <cstdio>
#include <unistd.h>

#include "broker_schwab.h"
#include "broker_tradestation.h"

using namespace otr;
using namespace otr::broker;
namespace fs = std::filesystem;

template <class F> static std::string throws(F f) { try { f(); } catch(const std::exception &e) { return e.what(); } return ""; }

struct Fake {
    J sent = J::array();
    std::map<std::string, std::vector<http::Reply>> answers;
    http::Transport t() {
        return [this](const std::string &m, const std::string &url, const std::vector<std::string> &h, const std::string &b) {
            J hs = J::array();
            for(auto &x : h) hs.push_back(x);
            sent.push_back({{"method", m}, {"url", url}, {"headers", hs}, {"body", b}});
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
};

static J order(const std::string &cid, const std::string &type, const std::string &side, const std::string &qty, J limit, J stop, const std::string &session = "CORE") {
    J o = {{"client_order_id", cid}, {"symbol", "abc"}, {"order_type", type}, {"side", side}, {"quantity", qty}, {"support_trading_session", session}};
    if(!limit.is_null()) o["limit_price"] = limit;
    if(!stop.is_null()) o["stop_price"] = stop;
    return o;
}
static std::string slurp(const std::string &f) { std::ifstream i(f); std::stringstream s; s << i.rdbuf(); return s.str(); }

int main(int argc, char **argv) {
    if(argc != 2) { std::fprintf(stderr, "usage: prod_requests_dump SCRATCH_DIR\n"); return 64; }
    std::string dir = std::string(argv[1]) + "/prod_requests_dump";
    fs::remove_all(dir);
    fs::create_directories(dir);
    double now = 1800000000;
    auto clock = [&now] { return now; };
    auto nosleep = [](double) {};
    J V = J::object();

    // ---- OAuth
    http::OAuthConfig sc = schwab::oauth_config();
    sc.client_id = "APPKEY123"; sc.client_secret = "APPSECRET456"; sc.redirect_uri = "https://127.0.0.1";
    Fake f;
    auto auth = std::make_shared<http::OAuth>(sc, dir + "/schwab/token/oauth.json", f.t(), clock);
    V["no_token"] = throws([&] { auth->access_token(); });
    V["login_url"] = auth->login_url("st8");
    f.on(std::string("POST ") + schwab::TOKEN_URL, 200, {{"access_token", "ACC1TOKEN"}, {"refresh_token", "REF1TOKEN"}, {"expires_in", 1800}});
    auth->login_with("https://127.0.0.1/?code=C0DE%40x&session=s&state=st8");
    V["token_after_login"] = slurp(dir + "/schwab/token/oauth.json");
    V["fresh_access"] = auth->access_token();
    V["refresh_days"] = auth->refresh_days_left();
    now += 1700;
    f.on(std::string("POST ") + schwab::TOKEN_URL, 200, {{"access_token", "ACC2TOKEN"}, {"refresh_token", "REF1TOKEN"}, {"expires_in", 1800}});
    V["refreshed_access"] = auth->access_token();
    V["token_after_refresh"] = slurp(dir + "/schwab/token/oauth.json");
    now += 8 * 86400;
    V["refresh_expired"] = throws([&] { auth->access_token(); });

    // ---- Schwab broker
    now = 1800000000;
    Fake g;
    auto sa = std::make_shared<http::OAuth>(sc, dir + "/s2/token/oauth.json", g.t(), clock);
    g.on(std::string("POST ") + schwab::TOKEN_URL, 200, {{"access_token", "SACC"}, {"refresh_token", "SREF"}, {"expires_in", 1800}});
    sa->login_with("SCODE");
    V["schwab_paper"] = throws([&] { schwab::SchwabBroker x("paper", dir + "/s2", g.t(), sa); });
    schwab::SchwabBroker sb("live", dir + "/s2", g.t(), sa, "", schwab::Options(), nosleep);
    std::string base = std::string(schwab::HOST) + "/trader/v1/accounts";
    g.on("GET " + base + "/accountNumbers", 200, J::array({{{"accountNumber", "12345678"}, {"hashValue", "HASHX"}}}));
    g.on("GET " + base + "/HASHX", 200, {{"securitiesAccount", {{"type", "CASH"}, {"currentBalances", {{"cashAvailableForTrading", 900.5}, {"cashBalance", 1000.0}, {"unsettledCash", 99.5}}},
                                                                 {"positions", J::array({{{"longQuantity", 10}, {"instrument", {{"symbol", "abc"}}}}, {{"longQuantity", 0}, {"shortQuantity", 5}, {"instrument", {{"symbol", "XYZ"}}}}})}}}});
    V["schwab_type"] = sb.account_type();
    V["schwab_settled"] = sb.settled_cash();
    V["schwab_cash"] = sb.cash_balances();
    V["schwab_positions"] = sb.positions();
    V["schwab_account_id"] = sb.account_id();
    V["schwab_check_lines"] = sb.check_lines();
    V["schwab_live_place"] = throws([&] { sb.place(J::array({order("e1", "LIMIT", "BUY", "100", "2.50", J())}), J()); });
    V["schwab_live_preview"] = throws([&] { sb.preview(J::array({order("e1", "LIMIT", "BUY", "100", "2.50", J())}), J()); });
    V["to_schwab_all"] = dumps_compact(schwab::to_schwab(J::array({order("e1", "LIMIT", "BUY", "100", "2.50", J(), "ALL")}), J()));
    V["to_schwab_oco"] = dumps_compact(schwab::to_schwab(J::array({order("t1", "LIMIT", "SELL", "50", "3.10", J()), order("s1", "STOP_LOSS", "SELL", "50", J(), "2.40")}), "c1"));
    V["to_schwab_night"] = throws([&] { schwab::to_schwab(J::array({order("e1", "LIMIT", "BUY", "100", "2.50", J(), "NIGHT")}), J()); });
    V["to_schwab_stop_all"] = throws([&] { schwab::to_schwab(J::array({order("e1", "STOP_LOSS", "SELL", "100", J(), "2.40", "ALL")}), J()); });
    V["to_schwab_bad_oco"] = throws([&] { schwab::to_schwab(J::array({order("t1", "LIMIT", "SELL", "50", "3.10", J()), order("s1", "STOP_LOSS", "SELL", "40", J(), "2.40")}), "c1"); });
    schwab::SchwabBroker::test_writes() = true;
    g.on("POST " + base + "/HASHX/orders", 201, J(), {{"location", base + "/HASHX/orders/1001"}});
    V["schwab_place"] = sb.place(J::array({order("e1", "LIMIT", "BUY", "100", "2.50", J())}), J());
    g.on("PUT " + base + "/HASHX/orders/1001", 201, J(), {{"location", base + "/HASHX/orders/1002"}});
    V["schwab_replace"] = sb.replace("e1", J(), J(2.555), J());
    g.on("GET " + base + "/HASHX/orders/1001", 200, {{"orderId", 1001}, {"status", "REPLACED"}, {"orderActivityCollection", J::array({{{"executionLegs", J::array({{{"quantity", 40}, {"price", 2.5}}})}}})}});
    g.on("GET " + base + "/HASHX/orders/1002", 200, {{"orderId", 1002}, {"status", "WORKING"}, {"filledQuantity", 20}, {"orderActivityCollection", J::array({{{"executionLegs", J::array({{{"quantity", 20}, {"price", 2.56}}})}}})}});
    V["schwab_order"] = sb.order("e1");
    g.on("DELETE " + base + "/HASHX/orders/1002", 200, J());
    V["schwab_cancel"] = sb.cancel("e1");
    g.on("POST " + base + "/HASHX/orders", 201, J(), {{"location", base + "/HASHX/orders/2000"}});
    g.on("GET " + base + "/HASHX/orders/2000", 200, {{"orderId", 2000}, {"childOrderStrategies", J::array({{{"orderId", 2001}}, {{"orderId", 2002}}})}});
    V["schwab_oco_place"] = sb.place(J::array({order("t1", "LIMIT", "SELL", "50", "3.10", J()), order("s1", "STOP_LOSS", "SELL", "50", J(), "2.40")}), "c1");
    g.on("GET " + base + "/HASHX/orders/2002", 200, {{"orderId", 2002}, {"status", "WORKING"}});
    V["schwab_oco_stop"] = sb.order("s1");
    g.on("GET " + base + "/HASHX/orders/2002", 401, {{"message", "expired"}});
    g.on(std::string("POST ") + schwab::TOKEN_URL, 200, {{"access_token", "SACC2"}, {"refresh_token", "SREF"}, {"expires_in", 1800}});
    g.on("GET " + base + "/HASHX/orders/2002", 200, {{"orderId", 2002}, {"status", "FILLED"}, {"orderActivityCollection", J::array({{{"executionLegs", J::array({{{"quantity", 50}, {"price", 2.4}}})}}})}});
    V["schwab_after_401"] = sb.order("s1");
    g.on("POST " + base + "/HASHX/orders", 400, {{"message", "bad SACC2 token"}});
    V["schwab_redacted"] = throws([&] { sb.place(J::array({order("q", "LIMIT", "BUY", "1", "1.00", J())}), J()); });
    schwab::SchwabBroker::test_writes() = false;
    V["schwab_order_map"] = slurp(dir + "/s2/order_map.json");
    V["schwab_order_specs"] = slurp(dir + "/s2/order_specs.json");
    V["schwab_token"] = slurp(dir + "/s2/token/oauth.json");

    // ---- TradeStation (simulator = paper)
    http::OAuthConfig tc = tradestation::oauth_config();
    tc.client_id = "TSID"; tc.client_secret = "TSSECRET";
    Fake h;
    auto ta = std::make_shared<http::OAuth>(tc, dir + "/ts/token/oauth.json", h.t(), clock);
    h.on(std::string("POST ") + tradestation::TOKEN_URL, 200, {{"access_token", "TACC"}, {"refresh_token", "TREF"}, {"expires_in", 1200}});
    ta->login_with("http://localhost/?code=TCODE");
    V["ts_login_url"] = ta->login_url("s");
    V["ts_token"] = slurp(dir + "/ts/token/oauth.json");
    tradestation::TradeStationBroker tb("paper", dir + "/ts", h.t(), ta, "", false, tradestation::Options(), nosleep);
    V["ts_host"] = tb.host();
    std::string ts = std::string(tradestation::SIM_HOST) + "/v3";
    h.on("GET " + ts + "/brokerage/accounts", 200, {{"Accounts", J::array({{{"AccountID", "SIM111F"}, {"AccountType", "Futures"}}, {{"AccountID", "SIM111M"}, {"AccountType", "Cash"}}})}});
    h.on("GET " + ts + "/brokerage/accounts/SIM111M/balances", 200, {{"Balances", J::array({{{"CashBalance", "5000"}, {"BuyingPower", "4000"}, {"Equity", "5100"}, {"BalanceDetail", {{"UnsettledFunds", "1000"}}}}})}});
    V["ts_account_id"] = tb.account_id();
    V["ts_type"] = tb.account_type();
    V["ts_settled"] = tb.settled_cash();
    V["ts_cash"] = tb.cash_balances();
    V["ts_check_lines"] = tb.check_lines();
    h.on("GET " + ts + "/brokerage/accounts/SIM111M/positions", 200, {{"Positions", J::array({{{"Symbol", "abc"}, {"Quantity", "30"}, {"LongShort", "Long"}}, {{"Symbol", "XYZ"}, {"Quantity", "5"}, {"LongShort", "Short"}}})}});
    V["ts_positions"] = tb.positions();
    h.on("GET " + ts + "/marketdata/quotes/ABC%2CXYZ", 200, {{"Quotes", J::array({{{"Symbol", "ABC"}, {"Last", "2.61"}, {"TradeTime", "2026-11-20T15:59:58Z"}}, {{"Symbol", "XYZ"}, {"Last", "0"}}})}});
    V["ts_quotes"] = tb.call("quote_details", {{"symbols", J::array({"xyz", " abc", ""})}});
    h.on("POST " + ts + "/orderexecution/orders", 200, {{"Orders", J::array({{{"OrderID", "777"}, {"Message", "sent"}}})}});
    V["ts_place"] = tb.place(J::array({order("e1", "LIMIT", "BUY", "100", "2.50", J(), "ALL")}), J());
    h.on("PUT " + ts + "/orderexecution/orders/777", 200, {{"OrderID", "777"}});
    V["ts_replace"] = tb.replace("e1", J(), J(2.6), J());
    h.on("GET " + ts + "/brokerage/accounts/SIM111M/orders/777", 200, {{"Orders", J::array({{{"OrderID", "777"}, {"Status", "FPR"}, {"Legs", J::array({{{"ExecQuantity", "30"}, {"ExecutionPrice", "2.6"}}})}}})}});
    V["ts_order"] = tb.order("e1");
    h.on("POST " + ts + "/orderexecution/ordergroups", 200, {{"Orders", J::array({{{"OrderID", "801"}}, {{"OrderID", "802"}}})}});
    V["ts_oco_place"] = tb.place(J::array({order("t1", "LIMIT", "SELL", "50", "3.10", J()), order("s1", "STOP_LOSS", "SELL", "50", J(), "2.40")}), "c1");
    h.on("DELETE " + ts + "/orderexecution/orders/802", 200, J());
    V["ts_cancel"] = tb.cancel("s1");
    h.on("POST " + ts + "/orderexecution/orders", 200, {{"Errors", J::array({{{"Message", "Insufficient buying power"}}})}});
    V["ts_refused"] = throws([&] { tb.place(J::array({order("e9", "LIMIT", "BUY", "1", "1.00", J())}), J()); });
    h.on("GET " + ts + "/brokerage/accounts/SIM111M/orders/801", 503, {{"Message", "busy"}}, {{"retry-after", "3"}});
    h.on("GET " + ts + "/brokerage/accounts/SIM111M/orders/801", 503, {{"Message", "busy"}});
    h.on("GET " + ts + "/brokerage/accounts/SIM111M/orders/801", 503, {{"Error", "still busy"}});
    V["ts_503"] = throws([&] { tb.order("t1"); });
    tradestation::TradeStationBroker tl("live", dir + "/tsl", h.t(), ta);
    V["ts_live_host"] = tl.host();
    V["ts_live_place"] = throws([&] { tl.place(J::array({order("x", "LIMIT", "BUY", "1", "1.00", J())}), J()); });
    V["ts_bad_mode"] = throws([&] { tradestation::TradeStationBroker x("dry_run", dir + "/tsx", h.t(), ta); });
    V["ts_order_map"] = slurp(dir + "/ts/order_map.json");

    J out = {{"oauth", f.sent}, {"schwab", g.sent}, {"tradestation", h.sent}, {"values", V}};
    std::printf("%s\n", out.dump(1).c_str());
    fs::remove_all(dir);
    return 0;
}
