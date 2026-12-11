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

// broker_schwab.h: the Schwab broker of the trader's API stack in C++, over the Schwab Trader API (REST, OAuth 2).
// Trade setting api = "schwab"; any model's trader (SIP first, TAM / FAM as users: the owner 11/18) can use it.
//
//   - Schwab has no paper account: mode live only, READ-ONLY (account, positions, orders, quotes) until the owner's go;
//     place / replace / cancel / preview refuse. paper and dry_run are refused (the dry run is the trader's own).
//   - Keys from the environment only (secrets group schwab, record schwab/live): SCHWAB_APP_KEY / SCHWAB_APP_SECRET
//     (the app's client id / secret), SCHWAB_ACCOUNT_NUMBER (which account when the login sees several),
//     SCHWAB_REDIRECT_URI (the app's callback, default https://127.0.0.1). Tokens: broker_http.h OAuth (access 30 min,
//     refresh 7 days: osa_broker_login --api schwab once a week; check_lines warns 2 days ahead).
//   - Orders: the trader's Webull-shaped dicts -> Schwab orders (LIMIT / STOP_LOSS / MARKET -> LIMIT / STOP / MARKET,
//     duration DAY; session CORE -> NORMAL, ALL -> SEAMLESS (limit only), NIGHT refused; an OCO exit pair ->
//     orderStrategyType OCO with two children). Schwab has no client order id: our id -> Schwab's order ids in
//     trading/schwab/live/order_map.json, each order's body in order_specs.json (a replace is a PUT of the whole order
//     and makes a new order id). The filled quantity of a chain is summed over the chain.
//   - Endpoints per the Schwab Trader API (developer.schwab.com); to be checked on the owner's account at setup.
#ifndef OSA_TRADER_BROKER_SCHWAB_H
#define OSA_TRADER_BROKER_SCHWAB_H

#include <cmath>
#include <set>

#include "broker_http.h"

namespace otr {
namespace broker {
namespace schwab {

inline const char *HOST = "https://api.schwabapi.com";
inline const char *AUTHORIZE_URL = "https://api.schwabapi.com/v1/oauth/authorize";
inline const char *TOKEN_URL = "https://api.schwabapi.com/v1/oauth/token";
inline const char *LIVE_WRITE_REFUSED = "Schwab live trading is refused: the account is read-only until the owner's go";

inline std::string status_of(const J &o) {
    std::string s = upper(o.is_object() && o.contains("status") ? py_str(o["status"]) : "");
    if(s == "FILLED") return "FILLED";
    if(s == "REJECTED") return "FAILED";
    if(s == "CANCELED" || s == "EXPIRED" || s == "REPLACED") return "CANCELLED";
    Opt f = http::num(o, "filledQuantity");
    if(f && *f > 0) return "PARTIAL_FILLED";
    return "SUBMITTED";        // WORKING, QUEUED, ACCEPTED, PENDING_*, AWAITING_*, NEW
}

inline std::string qty_of(const J &q) { return std::to_string((long long)std::floor(fnum(q, "quantity"))); }
inline std::string session_of(const J &o) { return o.contains("support_trading_session") ? py_str(o["support_trading_session"]) : "CORE"; }

// one trader order dict -> a Schwab SINGLE order
inline J single(const J &o) {
    static const std::map<std::string, std::string> TYPES = {{"LIMIT", "LIMIT"}, {"STOP_LOSS", "STOP"}, {"MARKET", "MARKET"}};
    auto t = TYPES.find(py_str(o["order_type"]));
    if(t == TYPES.end()) throw BrokerError("place: order type " + py_str(o["order_type"]) + " is not supported on Schwab", J(400), "BAD_ORDER");
    std::string session = session_of(o);
    if(session == "NIGHT") throw BrokerError("place: the overnight session is not traded through the Schwab API", J(400), "SESSION");
    if(session == "ALL" && t->second != "LIMIT")
        throw BrokerError("place: outside 9:30-16:00 Schwab takes limit orders only (the trader watches the stop)", J(400), "SESSION");
    J b = J::object();
    b["orderType"] = t->second;
    b["session"] = session == "ALL" ? "SEAMLESS" : "NORMAL";
    b["duration"] = "DAY";
    b["orderStrategyType"] = "SINGLE";
    if(t->second == "LIMIT") b["price"] = o["limit_price"];
    if(t->second == "STOP") b["stopPrice"] = o["stop_price"];
    b["orderLegCollection"] = J::array({{{"instruction", upper(py_str(o["side"]))}, {"quantity", std::stoll(qty_of(o["quantity"]))},
                                         {"instrument", {{"symbol", upper(py_str(o["symbol"]))}, {"assetType", "EQUITY"}}}}});
    return b;
}
// the request of one order or one OCO exit pair (target LIMIT + STOP_LOSS, both SELL, same size)
inline J to_schwab(const J &orders, const J &combo) {
    if(orders.is_array() && orders.size() == 2 && py_truthy(combo)) {
        const J *target = nullptr, *stop = nullptr;
        for(const auto &o : orders) {
            if(py_str(o["order_type"]) == "LIMIT" && !target) target = &o;
            if(py_str(o["order_type"]) == "STOP_LOSS" && !stop) stop = &o;
        }
        if(!target || !stop || py_str((*target)["side"]) != "SELL" || py_str((*stop)["side"]) != "SELL" ||
           qty_of((*target)["quantity"]) != qty_of((*stop)["quantity"]) || py_str((*target)["symbol"]) != py_str((*stop)["symbol"]))
            throw BrokerError("place: a Schwab OCO pair is a SELL limit target and a SELL stop of the same size", J(400), "BAD_OCO");
        if(session_of(*target) != "CORE") throw BrokerError("place: Schwab OCO exits trade 9:30-16:00 only", J(400), "SESSION");
        return {{"orderStrategyType", "OCO"}, {"childOrderStrategies", J::array({single(*target), single(*stop)})}};
    }
    if(!orders.is_array() || orders.size() != 1)
        throw BrokerError("place: Schwab takes one order or one OCO pair a call", J(400), "BAD_ORDER");
    return single(orders[0]);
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

class SchwabBroker : public Broker {
public:
    SchwabBroker(const std::string &mode, const std::string &mode_dir, http::Transport t, std::shared_ptr<http::OAuth> auth,
                 std::string account_number = "", Options opt = Options(), std::function<void(double)> sleep = nullptr)
        : mode_(mode), http_(std::move(t)), auth_(std::move(auth)), want_account_(std::move(account_number)), opt_(opt),
          map_((std::filesystem::path(mode_dir) / "order_map.json").string()), specs_file_((std::filesystem::path(mode_dir) / "order_specs.json").string()),
          sleep_(sleep ? std::move(sleep) : [](double s) { if(s > 0) usleep((useconds_t)(s * 1e6)); }) {
        if(mode != "live") throw BrokerError("Schwab has no paper account: the Schwab API runs mode live (read-only until the owner's go), not " + mode, J(), "CONFIG");
    }
    long long calls = 0;

    // ---- the account
    std::string account_hash() {
        if(!hash_.empty()) return hash_;
        J list = request("account numbers", "GET", "/trader/v1/accounts/accountNumbers");
        std::vector<std::pair<std::string, std::string>> found;
        if(list.is_array()) for(const auto &a : list) found.push_back({py_str(get(a, "accountNumber")), py_str(get(a, "hashValue"))});
        if(found.empty()) throw BrokerError("Schwab: the login sees no account", J(), "AUTH");
        if(!want_account_.empty()) {
            for(auto &f : found) if(f.first == want_account_) { number_ = f.first; return hash_ = f.second; }
            throw BrokerError("Schwab: SCHWAB_ACCOUNT_NUMBER is not one of the login's accounts", J(), "CONFIG");
        }
        if(found.size() > 1) throw BrokerError("Schwab: the login sees " + std::to_string(found.size()) + " accounts: set SCHWAB_ACCOUNT_NUMBER", J(), "CONFIG");
        number_ = found[0].first;
        return hash_ = found[0].second;
    }
    J account() {
        return cached("account", [&] {
            J a = request("account", "GET", "/trader/v1/accounts/" + account_hash() + "?fields=positions");
            return a.is_object() && a.contains("securitiesAccount") ? a["securitiesAccount"] : J::object();
        });
    }
    J account_id() override { account_hash(); return number_; }
    J account_type() override {
        J a = account();
        std::string t = upper(py_str(get(a, "type")));
        return t.empty() ? J() : J(t);
    }
    J settled_cash() override {
        J a = account();                       // kept: get() returns a reference into it
        const J &b = get(a, "currentBalances");
        Opt v = http::num(b, "cashAvailableForTrading");
        if(!v) v = http::num(b, "cashBalance");
        return v ? J(std::max(0.0, *v)) : J();
    }
    J cash_balances() override {
        J a = account();
        const J &b = get(a, "currentBalances");
        Opt u = http::num(b, "unsettledCash"), c = http::num(b, "cashBalance");
        return {{"settled", settled_cash()}, {"unsettled", u ? J(*u) : J()}, {"cash_balance", c ? J(*c) : J()}};
    }
    J positions() override {
        J out = J::object();
        J a = account();
        const J &p = get(a, "positions");
        if(p.is_array())
            for(const auto &x : p) {
                Opt q = http::num(x, "longQuantity");
                std::string sym = upper(py_str(get(get(x, "instrument"), "symbol")));
                if(!sym.empty() && q && *q > 0) out[sym] = (out.contains(sym) ? out[sym].get<double>() : 0.0) + *q;
            }
        return out;
    }

    // ---- orders (refused in live until the owner's go)
    J preview(const J &orders, const J &combo) override { writable("preview"); to_schwab(orders, combo); return {{"ok", true}, {"checked_locally", true}}; }
    J place(const J &orders, const J &combo) override {
        writable("place");
        J body = to_schwab(orders, combo);
        cache_.erase("account");
        http::Reply r = raw("place", "POST", "/trader/v1/accounts/" + account_hash() + "/orders", dumps_compact(body), false, {200, 201});
        std::string oid = id_from_location(r);
        if(oid.empty()) throw BrokerError("place: Schwab returned no order id (Location)");
        if(eq(body, "orderStrategyType", "OCO")) {
            // the children's ids from the parent order: target first, stop second (the request's order)
            J parent = request("order detail", "GET", "/trader/v1/accounts/" + account_hash() + "/orders/" + oid);
            const J &kids = get(parent, "childOrderStrategies");
            if(!kids.is_array() || kids.size() != 2) throw BrokerError("place: Schwab returned the OCO order without its two legs");
            std::string tcid, scid;
            for(const auto &o : orders) (py_str(o["order_type"]) == "LIMIT" ? tcid : scid) = py_str(o["client_order_id"]);
            map_.remember(tcid, py_str(get(kids[0], "orderId")), false);
            map_.remember(scid, py_str(get(kids[1], "orderId")), false);
            save_spec(tcid, body["childOrderStrategies"][0]);
            save_spec(scid, body["childOrderStrategies"][1]);
            return {{"client_order_id", tcid}, {"order_id", oid}};
        }
        std::string cid = py_str(orders[0]["client_order_id"]);
        map_.remember(cid, oid, false);
        save_spec(cid, body);
        return {{"client_order_id", cid}, {"order_id", oid}};
    }
    J replace(const std::string &cid, const J &q, const J &l, const J &s) override {
        writable("replace");
        auto chain = map_.ids(cid);
        J spec = load_specs()[cid];
        if(chain.empty() || !spec.is_object()) throw BrokerError("replace: no Schwab order for " + cid, J(404), "NOT_FOUND");
        if(!q.is_null()) spec["orderLegCollection"][0]["quantity"] = std::stoll(qty_of(q));
        if(!l.is_null()) spec["price"] = price(fnum(l, "limit"));
        if(!s.is_null()) spec["stopPrice"] = price(fnum(s, "stop"));
        cache_.erase("account");
        http::Reply r = raw("replace", "PUT", "/trader/v1/accounts/" + account_hash() + "/orders/" + chain.back(), dumps_compact(spec), false, {200, 201});
        std::string oid = id_from_location(r);
        if(oid.empty()) throw BrokerError("replace: Schwab returned no order id (Location)");
        map_.remember(cid, oid, true);
        save_spec(cid, spec);
        return {{"client_order_id", cid}, {"order_id", oid}};
    }
    J cancel(const std::string &cid) override {
        writable("cancel");
        auto chain = map_.ids(cid);
        if(chain.empty()) throw BrokerError("cancel: no Schwab order for " + cid, J(404), "NOT_FOUND");
        cache_.erase("account");
        raw("cancel", "DELETE", "/trader/v1/accounts/" + account_hash() + "/orders/" + chain.back(), "", false, {200, 204});
        return {{"client_order_id", cid}};
    }
    J order(const std::string &cid) override {
        auto chain = map_.ids(cid);
        if(chain.empty()) return J::object();
        double filled = 0, value = 0;
        J last = J::object();
        for(auto &oid : chain) {
            J o = request("order detail", "GET", "/trader/v1/accounts/" + account_hash() + "/orders/" + oid);
            if(!o.is_object()) o = J::object();
            const J &acts = get(o, "orderActivityCollection");
            if(acts.is_array())
                for(const auto &a : acts) {
                    const J &legs = get(a, "executionLegs");
                    if(legs.is_array()) for(const auto &g : legs) { Opt q = http::num(g, "quantity"), p = http::num(g, "price"); if(q && p) { filled += *q; value += *q * *p; } }
                }
            last = o;
        }
        return {{"status", status_of(last)}, {"filled_qty", filled}, {"filled_price", filled ? J(std::round(value / filled * 1e6) / 1e6) : J()},
                {"order_id", py_str(get(last, "orderId"))}};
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
        try { d = request("quotes", "GET", "/marketdata/v1/quotes?symbols=" + http::urlq(list)); } catch(const BrokerError &) { return out; }
        if(!d.is_object()) return out;
        for(auto it = d.begin(); it != d.end(); ++it) {
            const J &q = get(*it, "quote");
            Opt p = http::num(q, "lastPrice"), t = http::num(q, "tradeTime");
            if(p && *p > 0) out[upper(it.key())] = {{"price", *p}, {"time", t ? J(*t / 1000.0) : J()}};
        }
        return out;
    }
    J check_lines() {
        J a = account();
        const J &b = get(a, "currentBalances");
        std::string kv;
        for(const char *k : {"cashAvailableForTrading", "cashBalance", "unsettledCash", "buyingPower"})
            if(b.is_object() && b.contains(k)) kv += (kv.empty() ? "" : ", ") + std::string(k) + "=" + py_str(b[k]);
        double left = auth_->refresh_days_left();
        J lines = J::array({"  broker API schwab: account type " + py_str(account_type()) + " (" + kv + ")",
                            "  host " + std::string(HOST) + " (live), read-only"});
        if(left >= 0) lines.push_back(fmt("  login: %.1f days left on the refresh token", left) + (left < 2 ? " - run osa_broker_login --api schwab" : ""));
        return lines;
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
    static std::string id_from_location(const http::Reply &r) {
        auto it = r.headers.find("location");
        if(it == r.headers.end()) return "";
        std::string l = it->second;
        return l.substr(l.rfind('/') + 1);
    }
    void writable(const std::string &what) const {
        if(!test_writes()) throw BrokerError(what + " refused: " + LIVE_WRITE_REFUSED, J(), "CONFIG");
    }

public:
    // set only by the offline test program (a fake transport): production has no way to turn Schwab writes on
    static bool &test_writes() { static bool on = false; return on; }

private:
    http::Reply raw(const std::string &what, const std::string &method, const std::string &path, const std::string &body, bool read, std::set<long> ok) {
        int retries = read ? opt_.retries : 0;
        bool refreshed = false;
        for(int attempt = 0;; attempt++) {
            calls++;
            std::vector<std::string> h = {"Authorization: Bearer " + auth_->access_token(), "Accept: application/json"};
            if(!body.empty()) h.push_back("Content-Type: application/json");
            http::Reply r = http_(method, std::string(HOST) + path, h, body);
            if(r.status == 0) {
                if(attempt < retries) { wait(attempt, -1); continue; }
                throw BrokerError(http::redact(what + ": " + r.error, auth_->secrets()));
            }
            if(ok.count(r.status)) return r;
            if(r.status == 401 && !refreshed) { refreshed = true; force_refresh(); attempt--; continue; }
            std::string msg = r.body.is_object() ? py_str(r.body.contains("message") ? r.body["message"] : get(r.body, "error")) : "";
            BrokerError err(http::redact(strip(what + ": HTTP " + std::to_string(r.status) + " " + msg), auth_->secrets()), J(r.status));
            if(r.retry_after() >= 0) err.retry_after = r.retry_after();
            if((r.status == 429 || r.status >= 500) && attempt < retries) { wait(attempt, r.retry_after()); continue; }
            throw err;
        }
    }
    J request(const std::string &what, const std::string &method, const std::string &path) { return raw(what, method, path, "", true, {200}).body; }
    void force_refresh() { auth_->expire(); }      // a 401: refresh the access token once, then retry
    void wait(int attempt, double ra) { sleep_(std::min(ra > 0 ? ra : opt_.retry_sec * std::pow(2.0, attempt), 60.0)); }
    J cached(const std::string &name, const std::function<J()> &f) {
        double now = std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
        auto it = cache_.find(name);
        if(it != cache_.end() && now - it->second.first < opt_.cache_sec) return it->second.second;
        J v = f();
        cache_[name] = {now, v};
        return v;
    }
    J load_specs() const {
        std::ifstream f(specs_file_);
        if(!f) return J::object();
        std::stringstream ss;
        ss << f.rdbuf();
        J d;
        return reg::loads(ss.str(), d) && d.is_object() ? d : J::object();
    }
    void save_spec(const std::string &cid, const J &spec) {
        J d = load_specs();
        d[cid] = spec;
        std::string tmp = specs_file_ + ".tmp." + std::to_string(getpid());
        { std::ofstream o(tmp); o << dumps_compact(d); }
        std::error_code ec;
        std::filesystem::rename(tmp, specs_file_, ec);
    }

    std::string mode_;
    http::Transport http_;
    std::shared_ptr<http::OAuth> auth_;
    std::string want_account_, hash_, number_;
    Options opt_;
    http::OrderMap map_;
    std::string specs_file_;
    std::function<void(double)> sleep_;
    std::map<std::string, std::pair<double, J>> cache_;
    J priority_ = "cycle";
};

inline http::OAuthConfig oauth_config() {
    http::OAuthConfig c;
    c.api = "schwab"; c.title = "Schwab"; c.token_url = TOKEN_URL; c.authorize_url = AUTHORIZE_URL;
    c.client_id = http::key("SCHWAB_APP_KEY"); c.client_secret = c.client_id.empty() ? std::string() : http::key("SCHWAB_APP_SECRET");
    c.redirect_uri = http::env("SCHWAB_REDIRECT_URI").empty() ? "https://127.0.0.1" : http::env("SCHWAB_REDIRECT_URI");
    c.basic_auth = true;
    c.refresh_life_sec = 7 * 86400.0;
    return c;
}
inline std::string token_file(const std::string &mode_dir) { return (std::filesystem::path(mode_dir) / "token" / "oauth.json").string(); }

inline std::unique_ptr<SchwabBroker> make_broker(const std::string &mode, const std::string &mode_dir, const std::string &settings_file) {
    if(mode != "live") throw BrokerError("Schwab has no paper account: the Schwab API runs mode live (read-only until the owner's go), not " + mode, J(), "CONFIG");
    http::OAuthConfig c = oauth_config();
    if(c.client_id.empty() || c.client_secret.empty())
        throw BrokerError("set SCHWAB_APP_KEY and SCHWAB_APP_SECRET in the environment or OSA's key store (osa_keys.sh schwab loads them from the secrets database)", J(), "CONFIG");
    Options o = load_options(settings_file);
    auto t = http::curl_transport(o.timeout_sec);
    auto auth = std::make_shared<http::OAuth>(c, token_file(mode_dir), t);
    return std::make_unique<SchwabBroker>(mode, mode_dir, t, auth, http::env("SCHWAB_ACCOUNT_NUMBER"), o);
}

}  // namespace schwab
}  // namespace broker
}  // namespace otr

#endif
