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

// broker_tradestation.h: the TradeStation broker of the trader's API stack in C++, over TradeStation's API v3
// (REST, OAuth 2). Trade setting api = "tradestation"; any model's trader (SIP first, TAM / FAM as users).
//
//   - paper = TradeStation's simulator (https://sim-api.tradestation.com, orders allowed); live =
//     https://api.tradestation.com READ-ONLY until the owner's go (place / replace / cancel / preview refuse).
//   - Keys from the environment only (secrets group tradestation, record tradestation/app): TRADESTATION_CLIENT_ID /
//     TRADESTATION_CLIENT_SECRET, TRADESTATION_REDIRECT_URI (the app's callback, default http://localhost);
//     the account: TRADESTATION_PAPER_ACCOUNT_ID / TRADESTATION_LIVE_ACCOUNT_ID, or the login's only equities
//     account. Tokens: broker_http.h OAuth (access 20 min; the refresh token keeps working: one osa_broker_login).
//   - Orders: LIMIT / STOP_LOSS / MARKET -> Limit / StopMarket / Market, TimeInForce DAY; session ALL -> DYP (day +
//     pre / post market, limit only), NIGHT refused; an OCO exit pair -> an order group of type OCO. TradeStation
//     keeps an order's id through a replace; our id -> its ids in trading/tradestation/<mode>/order_map.json.
//   - Endpoints per api.tradestation.com/docs; to be checked on the owner's account at setup.
#ifndef OSA_TRADER_BROKER_TRADESTATION_H
#define OSA_TRADER_BROKER_TRADESTATION_H

#include <cmath>
#include <set>

#include "broker_http.h"

namespace otr {
namespace broker {
namespace tradestation {

inline const char *SIM_HOST = "https://sim-api.tradestation.com";
inline const char *LIVE_HOST = "https://api.tradestation.com";
inline const char *AUTHORIZE_URL = "https://signin.tradestation.com/authorize";
inline const char *TOKEN_URL = "https://signin.tradestation.com/oauth/token";
inline const char *LIVE_WRITE_REFUSED = "TradeStation live trading is refused: the live account is read-only until the owner's go";

inline std::string status_of(const J &o) {
    std::string s = upper(py_str(get(o, "Status")));
    if(s == "FLL") return "FILLED";
    if(s == "FPR") return "PARTIAL_FILLED";
    if(s == "REJ") return "FAILED";
    if(s == "CAN" || s == "EXP" || s == "OUT" || s == "BRO" || s == "TSC" || s == "SCN") return "CANCELLED";
    return "SUBMITTED";        // ACK, DON, OPN, UCN (cancel sent), UCH, RSN, ...
}
inline std::string qty_of(const J &q) { return std::to_string((long long)std::floor(fnum(q, "quantity"))); }
inline std::string session_of(const J &o) { return o.contains("support_trading_session") ? py_str(o["support_trading_session"]) : "CORE"; }

inline J single(const J &o, const std::string &account) {
    static const std::map<std::string, std::string> TYPES = {{"LIMIT", "Limit"}, {"STOP_LOSS", "StopMarket"}, {"MARKET", "Market"}};
    auto t = TYPES.find(py_str(o["order_type"]));
    if(t == TYPES.end()) throw BrokerError("place: order type " + py_str(o["order_type"]) + " is not supported on TradeStation", J(400), "BAD_ORDER");
    std::string session = session_of(o);
    if(session == "NIGHT") throw BrokerError("place: the overnight session is not traded on TradeStation", J(400), "SESSION");
    if(session == "ALL" && t->second != "Limit")
        throw BrokerError("place: outside 9:30-16:00 TradeStation takes limit orders only (the trader watches the stop)", J(400), "SESSION");
    J b = {{"AccountID", account}, {"Symbol", upper(py_str(o["symbol"]))}, {"Quantity", qty_of(o["quantity"])}, {"OrderType", t->second},
           {"TradeAction", upper(py_str(o["side"]))}, {"TimeInForce", {{"Duration", session == "ALL" ? "DYP" : "DAY"}}}, {"Route", "Intelligent"}};
    if(t->second == "Limit") b["LimitPrice"] = o["limit_price"];
    if(t->second == "StopMarket") b["StopPrice"] = o["stop_price"];
    return b;
}
// {"path", "body"}: one order (/orderexecution/orders) or an OCO exit pair (/orderexecution/ordergroups)
inline std::pair<std::string, J> to_tradestation(const J &orders, const J &combo, const std::string &account) {
    if(orders.is_array() && orders.size() == 2 && py_truthy(combo)) {
        const J *target = nullptr, *stop = nullptr;
        for(const auto &o : orders) {
            if(py_str(o["order_type"]) == "LIMIT" && !target) target = &o;
            if(py_str(o["order_type"]) == "STOP_LOSS" && !stop) stop = &o;
        }
        if(!target || !stop || py_str((*target)["side"]) != "SELL" || py_str((*stop)["side"]) != "SELL" ||
           qty_of((*target)["quantity"]) != qty_of((*stop)["quantity"]) || py_str((*target)["symbol"]) != py_str((*stop)["symbol"]))
            throw BrokerError("place: a TradeStation OCO pair is a SELL limit target and a SELL stop of the same size", J(400), "BAD_OCO");
        if(session_of(*target) != "CORE") throw BrokerError("place: TradeStation OCO exits trade 9:30-16:00 only", J(400), "SESSION");
        return {"/v3/orderexecution/ordergroups", {{"Type", "OCO"}, {"Orders", J::array({single(*target, account), single(*stop, account)})}}};
    }
    if(!orders.is_array() || orders.size() != 1) throw BrokerError("place: TradeStation takes one order or one OCO pair a call", J(400), "BAD_ORDER");
    return {"/v3/orderexecution/orders", single(orders[0], account)};
}

struct Options { double timeout_sec = 15, retry_sec = 2, cache_sec = 15; int retries = 2; bool use_quotes = true; };
inline Options load_options(const std::string &file) {
    Options o;
    std::ifstream f(file);
    if(!f) return o;
    std::stringstream ss;
    ss << f.rdbuf();
    J d;
    if(!reg::loads(ss.str(), d) || !d.is_object()) return o;
    auto n = [&](const char *k, double &v, double lo, double hi) { if(d.contains(k) && d[k].is_number()) v = std::min(hi, std::max(lo, d[k].get<double>())); };
    n("timeout_sec", o.timeout_sec, 2, 60); n("retry_sec", o.retry_sec, 0.5, 30); n("cache_sec", o.cache_sec, 0, 120);
    double r = o.retries;
    n("retries", r, 0, 6);
    o.retries = (int)r;
    if(d.contains("use_quotes") && d["use_quotes"].is_boolean()) o.use_quotes = d["use_quotes"].get<bool>();
    return o;
}

class TradeStationBroker : public Broker {
public:
    TradeStationBroker(const std::string &mode, const std::string &mode_dir, http::Transport t, std::shared_ptr<http::OAuth> auth,
                       std::string account = "", bool read_only = false, Options opt = Options(), std::function<void(double)> sleep = nullptr)
        : mode_(mode), read_only_(read_only || mode == "live"), http_(std::move(t)), auth_(std::move(auth)), want_(std::move(account)), opt_(opt),
          map_((std::filesystem::path(mode_dir) / "order_map.json").string()),
          sleep_(sleep ? std::move(sleep) : [](double s) { if(s > 0) usleep((useconds_t)(s * 1e6)); }) {
        if(mode == "paper") host_ = SIM_HOST;
        else if(mode == "live") host_ = LIVE_HOST;
        else throw BrokerError("TradeStation runs paper (its simulator) or live (read-only), not " + mode, J(), "CONFIG");
    }
    const std::string &host() const { return host_; }
    bool read_only() const { return read_only_; }
    long long calls = 0;

    // ---- the account
    std::string account() {
        if(!acct_.empty()) return acct_;
        J d = request("accounts", "GET", "/v3/brokerage/accounts");
        std::vector<std::pair<std::string, std::string>> eq;     // equities accounts: id, type
        const J &list = get(d, "Accounts");
        if(list.is_array())
            for(const auto &a : list) {
                std::string t = py_str(get(a, "AccountType"));
                if(t == "Cash" || t == "Margin" || t == "DVP") eq.push_back({py_str(get(a, "AccountID")), t});
            }
        if(!want_.empty()) {
            for(auto &a : eq) if(a.first == want_) { type_ = a.second; return acct_ = a.first; }
            throw BrokerError("TradeStation: the account id set in the environment is not one of the login's equities accounts", J(), "CONFIG");
        }
        if(eq.empty()) throw BrokerError("TradeStation: the login sees no equities account", J(), "AUTH");
        if(eq.size() > 1) throw BrokerError("TradeStation: the login sees several equities accounts: set TRADESTATION_" + upper(mode_) + "_ACCOUNT_ID", J(), "CONFIG");
        type_ = eq[0].second;
        return acct_ = eq[0].first;
    }
    J balances() {
        return cached("balances", [&] {
            J d = request("balances", "GET", "/v3/brokerage/accounts/" + account() + "/balances");
            const J &b = get(d, "Balances");
            return b.is_array() && !b.empty() ? b[0] : J::object();
        });
    }
    J account_id() override { return account(); }
    J account_type() override { account(); return type_.empty() ? J() : J(upper(type_)); }
    J settled_cash() override {
        J b = balances();
        Opt cash = http::num(b, "CashBalance"), bp = http::num(b, "BuyingPower");
        if(!cash) return J();
        return std::max(0.0, bp ? std::min(*cash, *bp) : *cash);
    }
    J cash_balances() override {
        J b = balances();
        Opt cash = http::num(b, "CashBalance");
        Opt uns = http::num(get(b, "BalanceDetail"), "UnsettledFunds");
        return {{"settled", settled_cash()}, {"unsettled", uns ? J(*uns) : J()}, {"cash_balance", cash ? J(*cash) : J()}};
    }
    J positions() override {
        return cached("positions", [&] {
            J out = J::object();
            J d = request("positions", "GET", "/v3/brokerage/accounts/" + account() + "/positions");
            const J &p = get(d, "Positions");
            if(p.is_array())
                for(const auto &x : p) {
                    Opt q = http::num(x, "Quantity");
                    std::string sym = upper(py_str(get(x, "Symbol")));
                    if(sym.empty() || !q || *q <= 0 || lower(py_str(get(x, "LongShort"))) == "short") continue;
                    out[sym] = (out.contains(sym) ? out[sym].get<double>() : 0.0) + *q;
                }
            return out;
        });
    }

    // ---- orders
    J preview(const J &orders, const J &combo) override { writable("preview"); to_tradestation(orders, combo, "X"); return {{"ok", true}, {"checked_locally", true}}; }
    J place(const J &orders, const J &combo) override {
        writable("place");
        auto req = to_tradestation(orders, combo, account());
        cache_.erase("balances");
        J res = raw("place", "POST", req.first, dumps_compact(req.second), false, {200, 201}).body;
        const J &placed = get(res, "Orders");
        if(get(res, "Errors").is_array() && !get(res, "Errors").empty())
            throw BrokerError("place: TradeStation refused: " + py_str(get(get(res, "Errors")[0], "Message")), J(400), "REJECT");
        if(!placed.is_array() || placed.size() != (req.first.find("ordergroups") != std::string::npos ? 2u : 1u))
            throw BrokerError("place: TradeStation returned no order id");
        std::string first;
        if(placed.size() == 2) {
            std::string tcid, scid;
            for(const auto &o : orders) (py_str(o["order_type"]) == "LIMIT" ? tcid : scid) = py_str(o["client_order_id"]);
            map_.remember(tcid, py_str(get(placed[0], "OrderID")), false);
            map_.remember(scid, py_str(get(placed[1], "OrderID")), false);
            first = tcid;
        } else {
            first = py_str(orders[0]["client_order_id"]);
            map_.remember(first, py_str(get(placed[0], "OrderID")), false);
        }
        return {{"client_order_id", first}, {"order_id", get(placed[0], "OrderID")}};
    }
    J replace(const std::string &cid, const J &q, const J &l, const J &s) override {
        writable("replace");
        auto chain = map_.ids(cid);
        if(chain.empty()) throw BrokerError("replace: no TradeStation order for " + cid, J(404), "NOT_FOUND");
        J body = J::object();
        if(!q.is_null()) body["Quantity"] = qty_of(q);
        if(!l.is_null()) body["LimitPrice"] = price(fnum(l, "limit"));
        if(!s.is_null()) body["StopPrice"] = price(fnum(s, "stop"));
        cache_.erase("balances");
        J res = raw("replace", "PUT", "/v3/orderexecution/orders/" + chain.back(), dumps_compact(body), false, {200}).body;
        std::string oid = py_str(get(res, "OrderID"));
        if(!oid.empty() && oid != chain.back()) map_.remember(cid, oid, true);
        return {{"client_order_id", cid}, {"order_id", oid.empty() ? chain.back() : oid}};
    }
    J cancel(const std::string &cid) override {
        writable("cancel");
        auto chain = map_.ids(cid);
        if(chain.empty()) throw BrokerError("cancel: no TradeStation order for " + cid, J(404), "NOT_FOUND");
        cache_.erase("balances");
        raw("cancel", "DELETE", "/v3/orderexecution/orders/" + chain.back(), "", false, {200});
        return {{"client_order_id", cid}};
    }
    J order(const std::string &cid) override {
        auto chain = map_.ids(cid);
        if(chain.empty()) return J::object();
        double filled = 0, value = 0;
        J last = J::object();
        for(auto &oid : chain) {
            J d = request("order detail", "GET", "/v3/brokerage/accounts/" + account() + "/orders/" + oid);
            const J &list = get(d, "Orders");
            J o = list.is_array() && !list.empty() ? list[0] : J::object();
            const J &legs = get(o, "Legs");
            if(legs.is_array())
                for(const auto &g : legs) { Opt q = http::num(g, "ExecQuantity"), p = http::num(g, "ExecutionPrice"); if(q && *q > 0) { filled += *q; value += *q * (p ? *p : 0); } }
            last = o;
        }
        return {{"status", status_of(last)}, {"filled_qty", filled}, {"filled_price", filled ? J(std::round(value / filled * 1e6) / 1e6) : J()},
                {"order_id", py_str(get(last, "OrderID"))}};
    }

    // ---- quotes, check lines, the extras
    J quote_details(const J &symbols) {
        std::set<std::string> s;
        if(symbols.is_array()) for(const auto &x : symbols) { std::string t = upper(strip(py_str(x))); if(!t.empty()) s.insert(t); }
        J out = J::object();
        if(s.empty() || !opt_.use_quotes) return out;
        std::string list;
        for(auto &t : s) list += (list.empty() ? "" : ",") + t;
        J d;
        try { d = request("quotes", "GET", "/v3/marketdata/quotes/" + http::urlq(list)); } catch(const BrokerError &) { return out; }
        const J &q = get(d, "Quotes");
        if(!q.is_array()) return out;
        for(const auto &x : q) {
            Opt p = http::num(x, "Last");
            if(!p || *p <= 0) continue;
            J when;
            std::string t = py_str(get(x, "TradeTime"));
            struct tm tm = {};
            if(!t.empty() && strptime(t.c_str(), "%Y-%m-%dT%H:%M:%S", &tm)) when = (double)timegm(&tm);
            out[upper(py_str(get(x, "Symbol")))] = {{"price", *p}, {"time", when}};
        }
        return out;
    }
    J check_lines() {
        J b = balances();
        std::string kv;
        for(const char *k : {"CashBalance", "BuyingPower", "Equity"}) if(b.is_object() && b.contains(k)) kv += (kv.empty() ? "" : ", ") + std::string(k) + "=" + py_str(b[k]);
        return J::array({"  broker API tradestation: account type " + py_str(account_type()) + " (" + kv + ")",
                         "  host " + host_ + " (" + (mode_ == "paper" ? std::string("simulator") : mode_) + "), " + (read_only_ ? "read-only" : "trading enabled")});
    }
    J call(const std::string &name, const J &args) override {
        static const std::set<std::string> HAS = {"quotes", "quote_details", "check_lines", "invalidate_cache", "priority"};
        if(name == "has") return HAS.count(py_str(get(args, "name"))) > 0;
        if(name == "attr") { if(get(args, "name") == J("priority")) return priority_; throw BrokerError("attribute " + py_str(get(args, "name")) + " is not allowed"); }
        if(name == "set_priority") { priority_ = get(args, "priority"); return J(); }
        if(name == "invalidate_cache") { cache_.clear(); return J(); }
        if(name == "quote_details") return quote_details(get(args, "symbols"));
        if(name == "quotes") { J o = J::object(), d = quote_details(get(args, "symbols")); for(auto it = d.begin(); it != d.end(); ++it) o[it.key()] = (*it)["price"]; return o; }
        if(name == "check_lines") return check_lines();
        return Broker::call(name, args);
    }

private:
    static std::string price(double p) { return fmt(p < 1 ? "%.4f" : "%.2f", p); }
    void writable(const std::string &what) const {
        if(mode_ == "live") throw BrokerError(what + " refused: " + LIVE_WRITE_REFUSED, J(), "CONFIG");
        if(read_only_) throw BrokerError(what + " refused: the " + mode_ + " broker is read-only", J(), "CONFIG");
    }
    http::Reply raw(const std::string &what, const std::string &method, const std::string &path, const std::string &body, bool read, std::set<long> ok) {
        int retries = read ? opt_.retries : 0;
        bool refreshed = false;
        for(int attempt = 0;; attempt++) {
            calls++;
            std::vector<std::string> h = {"Authorization: Bearer " + auth_->access_token(), "Accept: application/json"};
            if(!body.empty()) h.push_back("Content-Type: application/json");
            http::Reply r = http_(method, host_ + path, h, body);
            if(r.status == 0) {
                if(attempt < retries) { wait(attempt, -1); continue; }
                throw BrokerError(http::redact(what + ": " + r.error, auth_->secrets()));
            }
            if(ok.count(r.status)) return r;
            if(r.status == 401 && !refreshed) { refreshed = true; auth_->expire(); attempt--; continue; }
            std::string msg = r.body.is_object() ? py_str(r.body.contains("Message") ? r.body["Message"] : get(r.body, "Error")) : "";
            BrokerError err(http::redact(strip(what + ": HTTP " + std::to_string(r.status) + " " + msg), auth_->secrets()), J(r.status));
            if(r.retry_after() >= 0) err.retry_after = r.retry_after();
            if((r.status == 429 || r.status >= 500) && attempt < retries) { wait(attempt, r.retry_after()); continue; }
            throw err;
        }
    }
    J request(const std::string &what, const std::string &method, const std::string &path) { return raw(what, method, path, "", true, {200}).body; }
    void wait(int attempt, double ra) { sleep_(std::min(ra > 0 ? ra : opt_.retry_sec * std::pow(2.0, attempt), 60.0)); }
    J cached(const std::string &name, const std::function<J()> &f) {
        double now = std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
        auto it = cache_.find(name);
        if(it != cache_.end() && now - it->second.first < opt_.cache_sec) return it->second.second;
        J v = f();
        cache_[name] = {now, v};
        return v;
    }

    std::string mode_, host_;
    bool read_only_;
    http::Transport http_;
    std::shared_ptr<http::OAuth> auth_;
    std::string want_, acct_, type_;
    Options opt_;
    http::OrderMap map_;
    std::function<void(double)> sleep_;
    std::map<std::string, std::pair<double, J>> cache_;
    J priority_ = "cycle";
};

inline http::OAuthConfig oauth_config() {
    http::OAuthConfig c;
    c.api = "tradestation"; c.title = "TradeStation"; c.token_url = TOKEN_URL; c.authorize_url = AUTHORIZE_URL;
    c.client_id = http::key("TRADESTATION_CLIENT_ID"); c.client_secret = c.client_id.empty() ? std::string() : http::key("TRADESTATION_CLIENT_SECRET");
    c.redirect_uri = http::env("TRADESTATION_REDIRECT_URI").empty() ? "http://localhost" : http::env("TRADESTATION_REDIRECT_URI");
    c.scope = "openid offline_access profile MarketData ReadAccount Trade";
    c.extra_query = "audience=" + http::urlq("https://api.tradestation.com");
    c.basic_auth = false;
    return c;
}
inline std::string token_file(const std::string &mode_dir) { return (std::filesystem::path(mode_dir) / "token" / "oauth.json").string(); }

inline std::unique_ptr<TradeStationBroker> make_broker(const std::string &mode, const std::string &mode_dir, const std::string &settings_file, bool read_only) {
    http::OAuthConfig c = oauth_config();
    if(c.client_id.empty() || c.client_secret.empty())
        throw BrokerError("set TRADESTATION_CLIENT_ID and TRADESTATION_CLIENT_SECRET in the environment or OSA's key store (osa_keys.sh tradestation loads them from the secrets database)",
                          J(), "CONFIG");
    Options o = load_options(settings_file);
    auto t = http::curl_transport(o.timeout_sec);
    auto auth = std::make_shared<http::OAuth>(c, token_file(mode_dir), t);
    return std::make_unique<TradeStationBroker>(mode, mode_dir, t, auth, http::env("TRADESTATION_" + upper(mode) + "_ACCOUNT_ID"), read_only, o);
}

}  // namespace tradestation
}  // namespace broker
}  // namespace otr

#endif
