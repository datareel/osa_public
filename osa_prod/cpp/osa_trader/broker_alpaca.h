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

// broker_alpaca.h: the Alpaca broker of the trader's API stack in C++, over Alpaca's Trading API (REST v2, libcurl).
// The C++ production twin of osa_public's python/osa_sip/osa_sip/broker/apis/alpaca.py (the development version and
// the reference). It answers the same Broker interface as the Webull bridge, so any model's trader (SIP today, TAM
// and FAM next: the owner 11/18, "the trader ... will be shared with the TAM and FAM models") trades through it by the
// trade setting api = "alpaca".
//
//   - paper: https://paper-api.alpaca.markets, orders allowed. live: https://api.alpaca.markets READ-ONLY (account,
//     positions, orders, quotes); place / replace / cancel / preview refuse until the owner's go (a code change; on top
//     of that the live switch, live_switch.h, decides whether the live host is called at all). The hosts come from this file, never from a setting or the environment. the owner 11/18: the
//     Alpaca live account is a CASH account; enabling live writes must also refuse a non-CASH account (multiplier > 1).
//   - Keys from the environment only (osa_keys.sh loads them from the encrypted secrets database): paper
//     ALPACA_PAPER_KEY_ID / ALPACA_PAPER_SECRET, live ALPACA_LIVE_KEY_ID / ALPACA_LIVE_SECRET. Never in a file, argv or
//     log: they go as headers and every error text has them redacted.
//   - The trader's Webull-shaped orders (planner.h to_webull) are translated: LIMIT / STOP_LOSS / MARKET -> limit /
//     stop / market, time_in_force day; support_trading_session ALL -> extended_hours (limit orders only, as Alpaca
//     takes them; a stop or market order outside 9:30-16:00 is refused, the trader watches the stop); NIGHT refused.
//     An OCO exit pair (SELL limit target + SELL stop, one combo id) is one order_class=oco order.
//   - Alpaca's replace makes a new order: our client_order_id keeps pointing at the newest through the order map
//     trading/alpaca/<mode>/order_map.json (ids only); the filled quantity of a chain is the sum over the chain.
//   - API settings trading/alpaca/api_settings.json (all optional): enabled, timeout_sec, retries, retry_sec,
//     cache_sec, use_quotes, quote_feed_sip.
#ifndef OSA_TRADER_BROKER_ALPACA_H
#define OSA_TRADER_BROKER_ALPACA_H

#include <curl/curl.h>
#include <unistd.h>

#include <chrono>
#include <cmath>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <functional>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "broker.h"
#include "key_source.h"

namespace otr {
namespace broker {
namespace alpaca {

inline const char *PAPER_HOST = "https://paper-api.alpaca.markets";
inline const char *LIVE_HOST = "https://api.alpaca.markets";
inline const char *DATA_HOST = "https://data.alpaca.markets";
inline const char *LIVE_WRITE_REFUSED =
    "Alpaca live trading is refused: the live account is read-only until the owner's go (and the owner's cash / margin choice)";

// Alpaca order status -> the trader's (ledger OPEN / DONE statuses)
inline std::string status_of(const J &o) {
    static const std::map<std::string, std::string> S = {
        {"new", "SUBMITTED"}, {"accepted", "SUBMITTED"}, {"pending_new", "SUBMITTED"}, {"accepted_for_bidding", "SUBMITTED"},
        {"held", "SUBMITTED"}, {"calculated", "SUBMITTED"}, {"pending_cancel", "SUBMITTED"}, {"pending_replace", "SUBMITTED"},
        {"partially_filled", "PARTIAL_FILLED"}, {"filled", "FILLED"}, {"canceled", "CANCELLED"}, {"expired", "CANCELLED"},
        {"done_for_day", "CANCELLED"}, {"stopped", "CANCELLED"}, {"suspended", "CANCELLED"}, {"rejected", "FAILED"}};
    auto it = S.find(lower(o.is_object() && o.contains("status") ? py_str(o["status"]) : ""));
    return it == S.end() ? "SUBMITTED" : it->second;
}

// a number from Alpaca's JSON (they send numbers as strings): nullopt when missing / not a number
inline Opt num(const J &o, const char *key) {
    if(!o.is_object() || !o.contains(key)) return Opt();
    const J &v = o[key];
    double d;
    if(v.is_number()) return v.get<double>();
    if(v.is_string() && reg::py_float_str(v.get<std::string>(), d)) return d;
    return Opt();
}
inline std::string price_text(double p) { return fmt(p < 1 ? "%.4f" : "%.2f", p); }
inline std::string qty_text(const J &q) { return std::to_string((long long)std::floor(fnum(q, "quantity"))); }
inline std::string session_of(const J &o) { return o.contains("support_trading_session") ? py_str(o["support_trading_session"]) : "CORE"; }

// One Alpaca order request for the trader's order dicts: one plain order, or an OCO exit pair (to_alpaca)
inline J to_alpaca(const J &orders, const J &combo_id) {
    if(orders.is_array() && orders.size() == 2 && py_truthy(combo_id)) {
        const J *target = nullptr, *stop = nullptr;
        for(const auto &o : orders) {
            if(py_str(o["order_type"]) == "LIMIT" && !target) target = &o;
            if(py_str(o["order_type"]) == "STOP_LOSS" && !stop) stop = &o;
        }
        if(!target || !stop || py_str((*target)["side"]) != "SELL" || py_str((*stop)["side"]) != "SELL" ||
           qty_text((*target)["quantity"]) != qty_text((*stop)["quantity"]) || py_str((*target)["symbol"]) != py_str((*stop)["symbol"]))
            throw BrokerError("place: an Alpaca OCO pair is a SELL limit target and a SELL stop of the same size", J(400), "BAD_OCO");
        if(session_of(*target) != "CORE") throw BrokerError("place: Alpaca OCO orders trade 9:30-16:00 only", J(400), "SESSION");
        J b = J::object();
        b["symbol"] = (*target)["symbol"]; b["qty"] = qty_text((*target)["quantity"]); b["side"] = "sell"; b["type"] = "limit";
        b["time_in_force"] = "day"; b["order_class"] = "oco"; b["limit_price"] = (*target)["limit_price"];
        b["take_profit"] = J{{"limit_price", (*target)["limit_price"]}};
        b["stop_loss"] = J{{"stop_price", (*stop)["stop_price"]}};
        b["client_order_id"] = (*target)["client_order_id"];
        return b;
    }
    if(!orders.is_array() || orders.size() != 1)
        throw BrokerError("place: Alpaca takes one order or one OCO pair a call (" + std::to_string(orders.is_array() ? orders.size() : 0) +
                          " given)", J(400), "BAD_ORDER");
    const J &o = orders[0];
    static const std::map<std::string, std::string> TYPES = {{"LIMIT", "limit"}, {"STOP_LOSS", "stop"}, {"MARKET", "market"}};
    auto t = TYPES.find(py_str(o["order_type"]));
    if(t == TYPES.end()) throw BrokerError("place: order type " + py_str(o["order_type"]) + " is not supported on Alpaca", J(400), "BAD_ORDER");
    std::string session = session_of(o);
    if(session == "NIGHT") throw BrokerError("place: the overnight session is not traded on Alpaca", J(400), "SESSION");
    J b = J::object();
    b["symbol"] = o["symbol"]; b["qty"] = qty_text(o["quantity"]); b["side"] = lower(py_str(o["side"])); b["type"] = t->second;
    b["time_in_force"] = "day"; b["client_order_id"] = o["client_order_id"];
    if(o.contains("limit_price") && !o["limit_price"].is_null()) b["limit_price"] = o["limit_price"];
    if(o.contains("stop_price") && !o["stop_price"].is_null()) b["stop_price"] = o["stop_price"];
    if(session == "ALL") {
        if(t->second != "limit")
            throw BrokerError("place: outside 9:30-16:00 Alpaca takes limit orders only (the trader watches the stop)", J(400), "SESSION");
        b["extended_hours"] = true;
    }
    return b;
}

// One HTTP answer: status (0 = no answer), the parsed body, Retry-After seconds (< 0 none), a transport error text
struct Reply { long status = 0; J body; double retry_after = -1; std::string error; };
using Transport = std::function<Reply(const std::string &method, const std::string &url, const J *body)>;

// The real transport: libcurl, the key headers, no redirects (the keys never follow one), TLS checked
inline Transport curl_transport(const std::string &key_id, const std::string &secret, double timeout_sec) {
    return [key_id, secret, timeout_sec](const std::string &method, const std::string &url, const J *body) -> Reply {
        Reply r;
        CURL *c = curl_easy_init();
        if(!c) { r.error = "curl init failed"; return r; }
        std::string out, hdr, payload;
        struct curl_slist *h = nullptr;
        h = curl_slist_append(h, ("APCA-API-KEY-ID: " + key_id).c_str());
        h = curl_slist_append(h, ("APCA-API-SECRET-KEY: " + secret).c_str());
        h = curl_slist_append(h, "Accept: application/json");
        if(body) { payload = dumps_compact(*body); h = curl_slist_append(h, "Content-Type: application/json"); }
        auto wcb = +[](char *p, size_t s, size_t n, void *ud) -> size_t { ((std::string *)ud)->append(p, s * n); return s * n; };
        curl_easy_setopt(c, CURLOPT_URL, url.c_str());
        curl_easy_setopt(c, CURLOPT_HTTPHEADER, h);
        curl_easy_setopt(c, CURLOPT_CUSTOMREQUEST, method.c_str());
        if(body) { curl_easy_setopt(c, CURLOPT_POSTFIELDS, payload.c_str()); curl_easy_setopt(c, CURLOPT_POSTFIELDSIZE, (long)payload.size()); }
        curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, wcb);
        curl_easy_setopt(c, CURLOPT_WRITEDATA, &out);
        curl_easy_setopt(c, CURLOPT_HEADERFUNCTION, wcb);
        curl_easy_setopt(c, CURLOPT_HEADERDATA, &hdr);
        curl_easy_setopt(c, CURLOPT_TIMEOUT_MS, (long)(timeout_sec * 1000));
        curl_easy_setopt(c, CURLOPT_FOLLOWLOCATION, 0L);
        curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
        curl_easy_setopt(c, CURLOPT_USERAGENT, "osa_trader/1.0");
        CURLcode rc = curl_easy_perform(c);
        curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &r.status);
        curl_slist_free_all(h);
        curl_easy_cleanup(c);
        if(rc != CURLE_OK) { r.status = 0; r.error = std::string(rc == CURLE_OPERATION_TIMEDOUT ? "timeout: " : "network: ") + curl_easy_strerror(rc); return r; }
        std::string t = strip(out);
        if(!t.empty() && !reg::loads(t, r.body)) r.body = J();
        std::istringstream hs(hdr);
        std::string line;
        while(std::getline(hs, line)) {
            std::string l = lower(line);
            if(l.rfind("retry-after:", 0) == 0) { double v; if(reg::py_float_str(strip(line.substr(12)), v)) r.retry_after = v; }
        }
        return r;
    };
}

struct Options {
    bool enabled = true, use_quotes = true, quote_feed_sip = true;
    double timeout_sec = 15, retry_sec = 2, cache_sec = 15;
    int retries = 2;
};
// trading/alpaca/api_settings.json over the defaults, each value clamped to its limits (API_LIMITS)
inline Options load_options(const std::string &file) {
    Options o;
    std::ifstream f(file);
    if(!f) return o;
    std::stringstream ss;
    ss << f.rdbuf();
    J d;
    if(!reg::loads(ss.str(), d) || !d.is_object()) return o;
    auto b = [&](const char *k, bool &v) { if(d.contains(k) && d[k].is_boolean()) v = d[k].get<bool>(); };
    auto n = [&](const char *k, double &v, double lo, double hi) { if(d.contains(k) && d[k].is_number()) v = std::min(hi, std::max(lo, d[k].get<double>())); };
    b("enabled", o.enabled); b("use_quotes", o.use_quotes); b("quote_feed_sip", o.quote_feed_sip);
    n("timeout_sec", o.timeout_sec, 2, 60); n("retry_sec", o.retry_sec, 0.5, 30); n("cache_sec", o.cache_sec, 0, 120);
    double r = o.retries;
    n("retries", r, 0, 6);
    o.retries = (int)r;
    return o;
}

inline std::string urlq(const std::string &s) {
    static const char *hex = "0123456789ABCDEF";
    std::string o;
    for(unsigned char c : s) {
        if(std::isalnum(c) || c == '-' || c == '_' || c == '.' || c == '~') o += (char)c;
        else { o += '%'; o += hex[c >> 4]; o += hex[c & 15]; }
    }
    return o;
}

class AlpacaBroker : public Broker {
public:
    // mode paper | live (live is read-only whatever read_only says); mode_dir: trading/alpaca/<mode>
    AlpacaBroker(const std::string &mode, const std::string &mode_dir, Transport http, bool read_only = false, Options opt = Options(),
                 std::vector<std::string> secrets = {}, std::function<void(double)> sleep = nullptr)
        : mode_(mode), read_only_(read_only || mode == "live"), opt_(opt), http_(std::move(http)), secrets_(std::move(secrets)),
          sleep_(sleep ? std::move(sleep) : [](double s) { if(s > 0) usleep((useconds_t)(s * 1e6)); }) {
        if(mode == "paper") host_ = PAPER_HOST;
        else if(mode == "live") host_ = LIVE_HOST;
        else throw BrokerError("Alpaca runs paper or live (read-only), not " + mode, J(), "CONFIG");
        map_file_ = (std::filesystem::path(mode_dir) / "order_map.json").string();
        if(!opt_.use_quotes) quotes_off_ = "Alpaca quotes are off in the Alpaca API settings";
    }
    long long calls = 0;
    double rate_waits = 0;

    // ---- the account
    J account() { return cached("account", [&] { J a = request("account", "GET", "/v2/account"); return a.is_object() ? a : J::object(); }); }
    J account_id() override {
        J a = account();
        if(a.contains("account_number") && py_truthy(a["account_number"])) return py_str(a["account_number"]);
        return a.contains("id") ? J(py_str(a["id"])) : J("");
    }
    J account_type() override {
        Opt m = num(account(), "multiplier");
        if(!m) return J();
        return *m <= 1 ? "CASH" : "MARGIN";
    }
    // the cash the trader may spend without margin: the cash, never more than the non-marginable buying power
    J settled_cash() override {
        J a = account();
        Opt cash = num(a, "cash"), nmbp = num(a, "non_marginable_buying_power");
        if(!cash) return J();
        return std::max(0.0, nmbp ? std::min(*cash, *nmbp) : *cash);
    }
    J cash_balances() override {
        Opt cash = num(account(), "cash");
        return {{"settled", settled_cash()}, {"unsettled", nullptr}, {"cash_balance", cash ? J(*cash) : J()}};
    }
    J positions() override {
        return cached("positions", [&] {
            J out = J::object();
            J list = request("positions", "GET", "/v2/positions");
            if(list.is_array())
                for(const auto &p : list) {
                    Opt q = num(p, "qty");
                    std::string sym = upper(p.contains("symbol") ? py_str(p["symbol"]) : "");
                    std::string side = lower(p.contains("side") ? py_str(p["side"]) : "long");
                    if(sym.empty() || !q || *q <= 0 || side != "long") continue;
                    out[sym] = (out.contains(sym) ? out[sym].get<double>() : 0.0) + *q;
                }
            return out;
        });
    }

    // ---- orders
    J preview(const J &orders, const J &combo) override {        // Alpaca has no preview: built and checked here
        writable("preview");
        to_alpaca(orders, combo);
        return {{"ok", true}, {"checked_locally", true}};
    }
    J place(const J &orders, const J &combo) override {
        writable("place");
        J body = to_alpaca(orders, combo);
        cache_.erase("account");
        J res = request("place", "POST", "/v2/orders", &body, false);
        if(!res.is_object() || !py_truthy(get(res, "id"))) throw BrokerError("place: Alpaca returned no order id");
        std::string cid = py_str(body["client_order_id"]);
        remember(cid, py_str(res["id"]), false);
        if(eq(body, "order_class", "oco")) {
            std::string stop_cid;
            for(const auto &o : orders) if(py_str(o["order_type"]) == "STOP_LOSS") stop_cid = py_str(o["client_order_id"]);
            std::string leg;
            if(res.contains("legs") && res["legs"].is_array())
                for(const auto &g : res["legs"]) { std::string t = py_str(get(g, "type")); if((t == "stop" || t == "stop_limit") && py_truthy(get(g, "id"))) { leg = py_str(g["id"]); break; } }
            if(leg.empty()) throw BrokerError("place: Alpaca returned the OCO order without its stop leg");
            remember(stop_cid, leg, false);
        }
        return {{"client_order_id", cid}, {"order_id", res["id"]}};
    }
    J replace(const std::string &cid, const J &q, const J &l, const J &s) override {
        writable("replace");
        auto chain = ids(cid);
        if(chain.empty()) throw BrokerError("replace: no Alpaca order for " + cid, J(404), "NOT_FOUND");
        J body = J::object();
        if(!q.is_null()) body["qty"] = qty_text(q);
        if(!l.is_null()) body["limit_price"] = price_text(fnum(l, "limit"));
        if(!s.is_null()) body["stop_price"] = price_text(fnum(s, "stop"));
        body["client_order_id"] = cid + "-r" + std::to_string(chain.size());   // a new order: its own client id
        cache_.erase("account");
        J res = request("replace", "PATCH", "/v2/orders/" + chain.back(), &body, false);
        if(!res.is_object() || !py_truthy(get(res, "id"))) throw BrokerError("replace: Alpaca returned no order id");
        remember(cid, py_str(res["id"]), true);
        return {{"client_order_id", cid}, {"order_id", res["id"]}};
    }
    J cancel(const std::string &cid) override {
        writable("cancel");
        auto chain = ids(cid);
        if(chain.empty()) throw BrokerError("cancel: no Alpaca order for " + cid, J(404), "NOT_FOUND");
        cache_.erase("account");
        request("cancel", "DELETE", "/v2/orders/" + chain.back(), nullptr, false, {200, 204});
        return {{"client_order_id", cid}};
    }
    // the newest order of the chain; filled quantity over the whole chain, the price volume weighted
    J order(const std::string &cid) override {
        auto chain = ids(cid);
        if(chain.empty()) return J::object();
        double filled = 0, value = 0;
        J last = J::object();
        for(auto &oid : chain) {
            J o = request("order detail", "GET", "/v2/orders/" + oid);
            if(!o.is_object()) o = J::object();
            Opt q = num(o, "filled_qty"), p = num(o, "filled_avg_price");
            filled += q ? *q : 0;
            value += (q ? *q : 0) * (p ? *p : 0);
            last = o;
        }
        return {{"status", status_of(last)}, {"filled_qty", filled},
                {"filled_price", filled ? J(std::round(value / filled * 1e6) / 1e6) : J()}, {"order_id", get(last, "id")}};
    }
    // {client_order_id: order} of every working order (OCO legs too) in one call; a replaced chain is left out (the
    // trader asks it by order(), its earlier fills are not in the open list)
    J open_order_map() {
        J data = request("open orders", "GET", "/v2/orders?status=open&nested=true&limit=500");
        std::map<std::string, std::string> ours;
        J m = load_map();
        for(auto it = m.begin(); it != m.end(); ++it) if(it->is_array() && it->size() == 1) ours[py_str((*it)[0])] = it.key();
        J out = J::object();
        std::vector<J> stack;
        if(data.is_array()) for(const auto &o : data) stack.push_back(o);
        while(!stack.empty()) {
            J o = stack.back();
            stack.pop_back();
            if(o.contains("legs") && o["legs"].is_array()) for(const auto &g : o["legs"]) stack.push_back(g);
            auto it = ours.find(py_str(get(o, "id")));
            if(it == ours.end()) continue;
            Opt q = num(o, "filled_qty"), p = num(o, "filled_avg_price");
            out[it->second] = {{"status", status_of(o)}, {"filled_qty", q ? *q : 0.0}, {"filled_price", p ? J(*p) : J()}, {"order_id", o["id"]}};
        }
        return out;
    }

    // ---- quotes (the fast pass): the snapshot's latest trade {SYM: {price, time}}
    J quote_details(const J &symbols) {
        std::set<std::string> s;
        if(symbols.is_array()) for(const auto &x : symbols) { std::string t = upper(strip(py_str(x))); if(!t.empty()) s.insert(t); }
        J out = J::object();
        if(s.empty() || !quotes_off_.empty()) return out;
        std::string list;
        int n = 0;
        for(auto &t : s) { if(n++ == 100) break; list += (list.empty() ? "" : ",") + t; }
        std::string feed = opt_.quote_feed_sip ? "sip" : "iex";
        J data;
        try {
            data = request("quotes", "GET", "/v2/stocks/snapshots?symbols=" + urlq(list) + "&feed=" + feed, nullptr, true, {200}, DATA_HOST);
        } catch(const BrokerError &e) {
            if(e.st() == 401 || e.st() == 403) quotes_off_ = "no Alpaca " + feed + " data for these keys";
            return out;
        }
        if(!data.is_object()) return out;
        for(auto it = data.begin(); it != data.end(); ++it) {
            const J &trade = get(*it, "latestTrade");
            Opt p = num(trade, "p");
            if(!p || !*p) continue;
            J when;
            if(trade.is_object() && trade.contains("t") && trade["t"].is_string()) {
                std::string t = trade["t"].get<std::string>();
                struct tm tm = {};
                const char *e = strptime(t.c_str(), "%Y-%m-%dT%H:%M:%S", &tm);
                if(e) {
                    double frac = 0;
                    if(*e == '.') { std::string f = "0"; while(*e && std::isdigit((unsigned char)*++e)) f += *e; if(f.size() > 1) f.insert(1, "."), frac = std::atof(f.c_str()); }
                    when = (double)timegm(&tm) + frac;
                }
            }
            out[upper(it.key())] = {{"price", *p}, {"time", when}};
        }
        return out;
    }
    J quotes(const J &symbols) {
        J out = J::object(), d = quote_details(symbols);
        for(auto it = d.begin(); it != d.end(); ++it) out[it.key()] = (*it)["price"];
        return out;
    }
    J check_lines() {
        J a = account();
        std::string kv;
        for(const char *k : {"status", "currency", "cash", "non_marginable_buying_power", "buying_power", "multiplier", "pattern_day_trader",
                             "trading_blocked", "shorting_enabled"})
            if(a.contains(k)) kv += (kv.empty() ? "" : ", ") + std::string(k) + "=" + (a[k].is_string() ? a[k].get<std::string>() : py_str(a[k]));
        J open = request("open orders", "GET", "/v2/orders?status=open&limit=500");
        J t = account_type();
        return J::array({"  broker API alpaca: account type " + (t.is_null() ? std::string("unknown") : py_str(t)) + " (" + kv + ")",
                         "  open orders at Alpaca: " + std::to_string(open.is_array() ? open.size() : 0),
                         "  host " + host_ + " (" + mode_ + "), " + (read_only_ ? "read-only" : "trading enabled")});
    }

    // the trader's extras through the generic call (the same names the Webull bridge answers)
    J call(const std::string &name, const J &args) override {
        static const std::set<std::string> HAS = {"quotes", "quote_details", "open_order_map", "check_lines", "invalidate_cache", "priority"};
        if(name == "has") return HAS.count(py_str(get(args, "name"))) > 0;
        if(name == "attr") { if(get(args, "name") == J("priority")) return priority_; throw BrokerError("attribute " + py_str(get(args, "name")) + " is not allowed"); }
        if(name == "set_priority") { priority_ = get(args, "priority"); return J(); }
        if(name == "invalidate_cache") { cache_.clear(); return J(); }
        if(name == "open_order_map") return open_order_map();
        if(name == "quotes") return quotes(get(args, "symbols"));
        if(name == "quote_details") return quote_details(get(args, "symbols"));
        if(name == "check_lines") return check_lines();
        return Broker::call(name, args);
    }
    const std::string &host() const { return host_; }
    bool read_only() const { return read_only_; }

private:
    J request(const std::string &what, const std::string &method, const std::string &path, const J *body = nullptr, bool read = true,
              std::set<long> ok = {200}, const std::string &host = "") {
        std::string url = (host.empty() ? host_ : host) + path;
        int retries = read ? opt_.retries : 0;
        for(int attempt = 0;; attempt++) {
            calls++;
            Reply r = http_(method, url, body);
            if(r.status == 0) {
                if(attempt < retries) { wait(attempt, -1); continue; }
                throw BrokerError(redact(what + ": " + (r.error.empty() ? std::string("no answer") : r.error)));
            }
            if(ok.count(r.status) || (ok == std::set<long>{200} && r.status >= 200 && r.status < 300)) return r.body;
            std::string msg = r.body.is_object() && r.body.contains("message") ? py_str(r.body["message"]) : "";
            std::string code = r.body.is_object() && r.body.contains("code") ? py_str(r.body["code"]) : "";
            BrokerError err(redact(strip(what + ": HTTP " + std::to_string(r.status) + " " + msg)), J(r.status), code);
            if(r.retry_after >= 0) err.retry_after = r.retry_after;
            if((r.status == 429 || r.status >= 500) && attempt < retries) { wait(attempt, r.retry_after); continue; }
            throw err;
        }
    }
    void wait(int attempt, double retry_after) {
        double w = retry_after > 0 ? retry_after : opt_.retry_sec * std::pow(2.0, attempt);
        sleep_(std::min(w, 60.0));
        rate_waits += w;
    }
    std::string redact(std::string t) const {
        for(auto &s : secrets_) {
            if(s.empty()) continue;
            size_t p;
            while((p = t.find(s)) != std::string::npos) t.replace(p, s.size(), "<redacted>");
        }
        return t;
    }
    void writable(const std::string &what) const {
        if(mode_ == "live") throw BrokerError(what + " refused: " + LIVE_WRITE_REFUSED, J(), "CONFIG");
        if(read_only_) throw BrokerError(what + " refused: the " + mode_ + " broker is read-only", J(), "CONFIG");
    }
    J cached(const std::string &name, const std::function<J()> &fetch) {
        double now = std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
        auto it = cache_.find(name);
        if(it != cache_.end() && now - it->second.first < opt_.cache_sec) return it->second.second;
        J v = fetch();
        cache_[name] = {now, v};
        return v;
    }
    // ---- the order map: our client_order_id -> Alpaca's order ids (the newest last)
    J load_map() const {
        std::ifstream f(map_file_);
        if(!f) return J::object();
        std::stringstream ss;
        ss << f.rdbuf();
        J d;
        return reg::loads(ss.str(), d) && d.is_object() ? d : J::object();
    }
    void save_map(const J &d) const {
        namespace fs = std::filesystem;
        std::error_code ec;
        fs::create_directories(fs::path(map_file_).parent_path(), ec);
        std::string tmp = map_file_ + ".tmp." + std::to_string(getpid());
        { std::ofstream o(tmp); o << dumps_compact(d); }
        fs::rename(tmp, map_file_, ec);
        if(ec) throw BrokerError("order map: cannot write " + map_file_ + ": " + ec.message());
    }
    void remember(const std::string &cid, const std::string &oid, bool replaced) {
        J d = load_map();
        J chain = replaced && d.contains(cid) && d[cid].is_array() ? d[cid] : J::array();
        chain.push_back(oid);
        d[cid] = chain;
        save_map(d);
    }
    std::vector<std::string> ids(const std::string &cid) {
        J d = load_map();
        std::vector<std::string> out;
        if(d.contains(cid) && d[cid].is_array()) for(const auto &x : d[cid]) out.push_back(py_str(x));
        if(!out.empty()) return out;
        J o;       // not in the map (a lost file): Alpaca finds a parent order by our id
        try {
            o = request("order detail", "GET", "/v2/orders:by_client_order_id?client_order_id=" + urlq(cid));
        } catch(const BrokerError &e) {
            if(e.st() == 404) return out;
            throw;
        }
        if(o.is_object() && py_truthy(get(o, "id"))) { remember(cid, py_str(o["id"]), false); out.push_back(py_str(o["id"])); }
        return out;
    }

    std::string mode_, host_, map_file_, quotes_off_;
    bool read_only_;
    Options opt_;
    Transport http_;
    std::vector<std::string> secrets_;
    std::function<void(double)> sleep_;
    std::map<std::string, std::pair<double, J>> cache_;
    J priority_ = "cycle";
};

// The broker of a mode from its keys (paper: ALPACA_PAPER_KEY_ID / _SECRET; live: ALPACA_LIVE_KEY_ID / _SECRET,
// read-only), read only through osa::keys::live_key() (the environment, then OSA's encrypted key store; never a plain
// file). mode_dir: trading/alpaca/<mode>; settings_file: trading/alpaca/api_settings.json
inline std::unique_ptr<AlpacaBroker> make_broker(const std::string &mode, const std::string &mode_dir, const std::string &settings_file,
                                                 bool read_only) {
    std::string pre = mode == "live" ? "ALPACA_LIVE_" : "ALPACA_PAPER_";
    if(mode != "paper" && mode != "live") throw BrokerError("Alpaca runs paper or live (read-only), not " + mode, J(), "CONFIG");
    std::string why;
    std::string key = strip(osa::keys::live_key(pre + "KEY_ID", &why));
    std::string sec = key.empty() ? std::string() : strip(osa::keys::live_key(pre + "SECRET", &why));
    if(key.empty() || sec.empty())
        throw BrokerError("set " + pre + "KEY_ID and " + pre + "SECRET in the environment or OSA's key store (osa_keys.sh loads them from the secrets database): " +
                              why, J(), "CONFIG");
    Options o = load_options(settings_file);
    return std::make_unique<AlpacaBroker>(mode, mode_dir, curl_transport(key, sec, o.timeout_sec), read_only, o, std::vector<std::string>{key, sec});
}

}  // namespace alpaca
}  // namespace broker
}  // namespace otr

#endif
