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

// broker_webull.h: the Webull broker of the trader's API stack in C++ (Webull OpenAPI over libcurl, the requests
// signed by webull_sign.h). The C++ replacement of python/osa_webull (webull.py + base.py + bridge.py on the Webull
// Python SDK): the same calls, answers, errors, rate budget files, caches and token file, so the trader around it does
// not change (the owner 11/20: "get the remaining python parts converted").
//
//   - paper: api.sandbox.webull.com; live: api.webull.com, only while the live switch allows it (live_switch.h:
//     off = no call at all, view = read-only, on = orders; trading/live_switches.json). The host comes
//     from the mode here, never from a setting, so paper keys never reach the live host.
//   - Keys from the environment only (osa_keys.sh): WEBULL_<MODE>_APP_KEY / _APP_SECRET / _ACCOUNT_ID (live needs the
//     account id), WEBULL_OPENAPI_TOKEN_DIR (paper; else trading/webull/<mode>/token). Never in a log or an error: every
//     error text is redacted.
//   - The 2FA access token (token, expires, status), as the SDK kept it in <token dir>/token.txt, now only in OSA's
//     encrypted key store (session_tokens.h, record webull/<mode>/token; owner 12/10/2026: a session token is a key,
//     encrypted at rest), in memory while the run holds it; a plain token.txt left from before is refused and names
//     the one-time migration (automate/osa_webull_2fa_migrate.sh). The token lock is in /dev/shm/osa-<uid>/webull/
//     <mode> (memory). A live mode run needs the live switch not off when its keys come from the
//     environment (live_switch.h). At start /openapi/config
//     says whether the token check is on, then /auth/tokens/create (with the saved token) and, while PENDING, /auth/
//     tokens/check every 5 s for up to 300 s (approve it in the Webull app).
//   - Rate: the per-account RateBudget (trading/webull/rate/<sha256(app key)[:12]>/rate_budget.json) and Webull's
//     per-endpoint sliding windows (<endpoint>.json in the same folder), the same locked files the Python used.
//   - API settings trading/webull/api_settings.json over the defaults (unknown, secret-like or out-of-range values refused).
//   - Errors as the Python's: "<what>: ServerException: HTTP Status: S, Code: C, Msg: M, RequestID: R" (status, code), a
//     transport failure "<what>: ClientException: SDK.HttpError <reason>"; a 429 on a read is retried with backoff by
//     the run's priority; a place, replace or cancel is never retried.
#ifndef OSA_TRADER_BROKER_WEBULL_H
#define OSA_TRADER_BROKER_WEBULL_H

#include <curl/curl.h>
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

#include <chrono>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <functional>
#include <map>
#include <random>
#include <set>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include "broker.h"
#include "live_switch.h"
#include "session_tokens.h"
#include "webull_sign.h"

namespace otr {
namespace broker {
namespace webull_api {

namespace fs = std::filesystem;
using otr::webull::Pairs;

inline const char *PAPER_HOST = "api.sandbox.webull.com";
inline const char *LIVE_HOST = "api.webull.com";
inline const char *CANCEL_REFUSED_CODE = "OPENAPI_ORDER_CAN_NOT_BE_CANCEL";

inline double now_s() {
    return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
}
inline double mono_s() {
    return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
}
inline void sleep_s(double s) { if(s > 0) std::this_thread::sleep_for(std::chrono::duration<double>(s)); }

// a config / credential problem: the trader refuses to run (the Python TradeConfigError, answered as a bridge error)
inline BrokerError config_error(const std::string &m) {
    BrokerError e("TradeConfigError: " + m);
    e.bridge_class = "bridge";
    return e;
}

// _f: float(value) or nullopt
inline Opt f_(const J &v) {
    double d;
    if(v.is_number()) return v.get<double>();
    if(v.is_boolean()) return v.get<bool>() ? 1.0 : 0.0;
    if(v.is_string() && reg::py_float_str(v.get<std::string>(), d)) return d;
    return Opt();
}
inline J fj(const J &v) { Opt x = f_(v); return x ? J(*x) : J(); }
inline const J &g(const J &o, const char *k) { static const J n; return o.is_object() && o.contains(k) ? o[k] : n; }
inline bool truthy(const J &v) { return py_truthy(v); }

// _items: a list, or the first list under data / items / list / positions / accounts
inline J items(const J &d) {
    if(d.is_array()) return d;
    if(d.is_object())
        for(const char *k : {"data", "items", "list", "positions", "accounts"})
            if(d.contains(k) && d[k].is_array()) return d[k];
    return J::array();
}

// ---- the API settings (api_settings.json over API_DEFAULTS, checked like api_settings.check_settings)
struct Options {
    bool enabled = true, use_quotes = true, depth_shadow = true;
    double retry_sec = 2.5, backoff_max_sec = 30.0, cache_sec = 30.0, open_orders_cache_sec = 1.5, rate_limit_share = 1.0;
    int retries_flatten = 4, retries_cycle = 3, retries_manual = 2, retries_fast = 1, depth_levels = 20;
};
inline Options load_options(const std::string &path) {
    Options o;
    std::error_code ec;
    if(!fs::exists(path, ec)) return o;
    std::ifstream f(path);
    std::stringstream ss;
    ss << f.rdbuf();
    J d;
    if(!f || !reg::loads(ss.str(), d)) throw config_error("cannot read " + path);
    if(!d.is_object()) throw config_error(path + " must hold a JSON object");
    struct Lim { char kind; double lo, hi; };
    static const std::map<std::string, Lim> L = {
        {"enabled", {'b', 0, 0}}, {"retry_sec", {'f', 0.5, 30}}, {"backoff_max_sec", {'f', 1, 120}}, {"retries_flatten", {'i', 0, 8}},
        {"retries_cycle", {'i', 0, 8}}, {"retries_manual", {'i', 0, 8}}, {"retries_fast", {'i', 0, 8}}, {"cache_sec", {'f', 0, 120}},
        {"open_orders_cache_sec", {'f', 0, 10}}, {"rate_limit_share", {'f', 0.25, 1.0}}, {"use_quotes", {'b', 0, 0}},
        {"depth_shadow", {'b', 0, 0}}, {"depth_levels", {'i', 1, 50}}};
    std::vector<std::string> secret, unknown;
    for(auto it = d.begin(); it != d.end(); ++it) {
        if(!it.key().empty() && it.key()[0] == '_') continue;
        std::string k = lower(it.key());
        for(const char *w : {"key", "secret", "token", "password", "account"}) if(k.find(w) != std::string::npos) { secret.push_back(it.key()); break; }
    }
    if(!secret.empty()) throw config_error(path + " must not hold credentials; use the environment variables instead");
    for(auto it = d.begin(); it != d.end(); ++it) {
        if(!it.key().empty() && it.key()[0] == '_') continue;
        auto l = L.find(it.key());
        if(l == L.end()) { unknown.push_back(it.key()); continue; }
        const J &v = it.value();
        if(l->second.kind == 'b') {
            if(!v.is_boolean()) throw config_error(path + ": " + it.key() + " must be true or false");
        } else {
            if(!v.is_number() || (l->second.kind == 'i' && v.get<double>() != std::floor(v.get<double>())))
                throw config_error(path + ": " + it.key() + " must be a " + (l->second.kind == 'i' ? "whole " : "") + "number");
            double x = v.get<double>();
            if(x < l->second.lo || x > l->second.hi) throw config_error(path + ": " + it.key() + " is outside its range");
        }
    }
    if(!unknown.empty()) throw config_error("unknown settings in " + path + ": " + unknown.front());
    auto b = [&](const char *k, bool &v) { if(d.contains(k)) v = d[k].get<bool>(); };
    auto n = [&](const char *k, double &v) { if(d.contains(k)) v = d[k].get<double>(); };
    auto i = [&](const char *k, int &v) { if(d.contains(k)) v = (int)d[k].get<double>(); };
    b("enabled", o.enabled); b("use_quotes", o.use_quotes); b("depth_shadow", o.depth_shadow);
    n("retry_sec", o.retry_sec); n("backoff_max_sec", o.backoff_max_sec); n("cache_sec", o.cache_sec);
    n("open_orders_cache_sec", o.open_orders_cache_sec); n("rate_limit_share", o.rate_limit_share);
    i("retries_flatten", o.retries_flatten); i("retries_cycle", o.retries_cycle); i("retries_manual", o.retries_manual);
    i("retries_fast", o.retries_fast); i("depth_levels", o.depth_levels);
    return o;
}

// ---- the shared rate files (base.py RateBudget / EndpointLimiter: the same files, formats and locks)
template <class Fn>
inline J locked_json(const fs::path &path, const J &empty, Fn fn) {
    std::error_code ec;
    fs::create_directories(path.parent_path(), ec);
    int fd = ::open(path.c_str(), O_RDWR | O_CREAT | O_CLOEXEC, 0644);
    if(fd < 0) return fn(empty).first;
    ::flock(fd, LOCK_EX);
    std::string text;
    char buf[4096];
    ssize_t n;
    ::lseek(fd, 0, SEEK_SET);
    while((n = ::read(fd, buf, sizeof buf)) > 0) text.append(buf, (size_t)n);
    J saved;
    if(text.empty() || !reg::loads(text, saved)) saved = empty;
    auto res = fn(saved);       // (result, new content or null = unchanged)
    if(!res.second.is_null()) {
        std::string out = res.second.dump();
        if(::ftruncate(fd, 0) == 0) { ::lseek(fd, 0, SEEK_SET); ssize_t w = ::write(fd, out.data(), out.size()); (void)w; }
    }
    ::flock(fd, LOCK_UN);
    ::close(fd);
    return res.first;
}

class RateBudget {
public:
    RateBudget(fs::path path, double capacity = 6, double per_sec = 0.5, double reserve = 3, double max_wait = 20)
        : path_(std::move(path)), cap_(capacity), per_(per_sec), reserve_(reserve), max_wait_(max_wait) {}
    // grab(tokens) -> (new tokens, result)
    J update(const std::function<std::pair<double, J>(double)> &grab) {
        return locked_json(path_, J::object(), [&](const J &saved) {
            double now = now_s();
            double t0 = saved.is_object() && saved.contains("tokens") && saved["tokens"].is_number() ? saved["tokens"].get<double>() : cap_;
            double at = saved.is_object() && saved.contains("time") && saved["time"].is_number() ? saved["time"].get<double>() : now;
            double tokens = std::min(cap_, t0 + std::max(0.0, now - at) * per_);
            auto r = grab(tokens);
            return std::make_pair(r.second, J{{"tokens", py_round(r.first, 3)}, {"time", now}});
        });
    }
    // one token; the seconds waited. A fast pass gives way (RateBudgetYield) instead of waiting.
    double take(const std::string &priority) {
        double waited = 0;
        while(true) {
            double floor = priority == "fast" ? reserve_ : 0.0;
            J wait = update([&](double t) { return t - 1 >= floor ? std::make_pair(t - 1, J()) : std::make_pair(t, J((floor + 1 - t) / per_)); });
            if(wait.is_null()) return waited;
            if(priority == "fast") throw BrokerError("rate budget: " + path_.filename().string() + " low, the fast pass gives way to the cycle", J(429), "RATE_BUDGET");
            if(waited >= max_wait_) return waited;
            double step = std::min(wait.get<double>(), max_wait_ - waited);
            sleep_s(step);
            waited += step;
        }
    }
    bool try_take(double floor) { return truthy(update([&](double t) { return t - 1 >= floor ? std::make_pair(t - 1, J(true)) : std::make_pair(t, J(false)); })); }
    void drain() { update([](double) { return std::make_pair(0.0, J()); }); }

private:
    fs::path path_;
    double cap_, per_, reserve_, max_wait_;
};

class EndpointLimiter {
public:
    EndpointLimiter(fs::path folder, std::map<std::string, std::pair<int, double>> limits, double max_wait = 65)
        : folder_(std::move(folder)), limits_(std::move(limits)), max_wait_(max_wait) {}
    double take(const std::string &endpoint) {
        auto it = limits_.find(endpoint);
        if(it == limits_.end()) return 0;
        double waited = 0;
        while(true) {
            J wait = locked_json(path(endpoint), J::array(), [&](const J &saved) { return step(saved, it->second, waited >= max_wait_); });
            if(wait.is_null()) return waited;
            double w = std::min(wait.get<double>(), it->second.second + 0.05);   // never more than one window (a clock step back)
            sleep_s(w);
            waited += w;
        }
    }
    bool try_take(const std::string &endpoint) {
        auto it = limits_.find(endpoint);
        if(it == limits_.end()) return true;
        J r = locked_json(path(endpoint), J::array(), [&](const J &saved) {
            auto s = step(saved, it->second, false);
            return s.first.is_null() ? std::make_pair(J(true), s.second) : std::make_pair(J(false), J());
        });
        return truthy(r);
    }

private:
    fs::path path(const std::string &e) const {
        std::string n = e;
        for(auto &c : n) if(c == ' ') c = '_';
        return folder_ / (n + ".json");
    }
    // (null = taken, else the seconds to wait; the new list or null)
    static std::pair<J, J> step(const J &saved, std::pair<int, double> lim, bool force) {
        double now = now_s();
        std::vector<double> times;
        if(saved.is_array()) for(auto &t : saved) if(t.is_number()) times.push_back(t.get<double>());
        std::vector<double> keep;
        for(double t : times) if(now - t < lim.second) keep.push_back(t);
        if((int)keep.size() > lim.first) keep.erase(keep.begin(), keep.end() - lim.first);
        if((int)keep.size() < lim.first || force) {
            keep.push_back(now);
            if((int)keep.size() > lim.first) keep.erase(keep.begin(), keep.end() - lim.first);
            J out = J::array();
            for(double t : keep) out.push_back(py_round(t, 3));
            return {J(), out};
        }
        return {J(lim.second - (now - keep.front()) + 0.05), J()};
    }
    fs::path folder_;
    std::map<std::string, std::pair<int, double>> limits_;
    double max_wait_;
};

// Webull's published limits ("N calls in T s", per endpoint and app key); quotes lower in the sandbox
inline std::map<std::string, std::pair<int, double>> endpoint_limits(const std::string &host, double share) {
    std::map<std::string, std::pair<int, double>> L = {
        {"account list", {10, 30}}, {"balance", {2, 2}}, {"positions", {2, 2}}, {"open orders", {2, 2}}, {"order detail", {2, 2}},
        {"order history", {2, 2}}, {"preview", {150, 10}}, {"place", {600, 60}}, {"replace", {600, 60}}, {"cancel", {600, 60}}};
    std::pair<int, double> q = host.find("sandbox") != std::string::npos ? std::make_pair(30, 60.0) : std::make_pair(60, 60.0);
    for(const char *k : {"quotes", "instruments", "depth", "ticks"}) L[k] = q;
    if(share < 1) for(auto &kv : L) kv.second.first = std::max(1, (int)(kv.second.first * share));
    return L;
}

// ---- the HTTP transport (libcurl; no redirects, TLS checked, gzip, connect 5 s, read 10 s like the SDK)
struct Reply { long status = 0; std::string body, request_id, error; };
using Transport = std::function<Reply(const otr::webull::Request &)>;

inline Transport curl_transport() {
    return [](const otr::webull::Request &rq) -> Reply {
        Reply r;
        CURL *c = curl_easy_init();
        if(!c) { r.error = "curl init failed"; return r; }
        std::string out, hdr;
        struct curl_slist *h = nullptr;
        for(auto &kv : rq.headers) h = curl_slist_append(h, (kv.first + ": " + kv.second).c_str());
        h = curl_slist_append(h, "Expect:");
        auto wcb = +[](char *p, size_t s, size_t n, void *ud) -> size_t { ((std::string *)ud)->append(p, s * n); return s * n; };
        curl_easy_setopt(c, CURLOPT_URL, rq.url.c_str());
        curl_easy_setopt(c, CURLOPT_HTTPHEADER, h);
        curl_easy_setopt(c, CURLOPT_CUSTOMREQUEST, rq.method.c_str());
        if(!rq.body.empty()) {
            curl_easy_setopt(c, CURLOPT_POSTFIELDS, rq.body.c_str());
            curl_easy_setopt(c, CURLOPT_POSTFIELDSIZE, (long)rq.body.size());
        }
        if(curl_easy_setopt(c, CURLOPT_ACCEPT_ENCODING, "gzip") != CURLE_OK) {     // never a compressed body read as JSON
            curl_slist_free_all(h);
            curl_easy_cleanup(c);
            r.error = "libcurl cannot decode gzip";
            return r;
        }
        curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, wcb);
        curl_easy_setopt(c, CURLOPT_WRITEDATA, &out);
        curl_easy_setopt(c, CURLOPT_HEADERFUNCTION, wcb);
        curl_easy_setopt(c, CURLOPT_HEADERDATA, &hdr);
        curl_easy_setopt(c, CURLOPT_CONNECTTIMEOUT_MS, 5000L);
        // IPv4: this node's IPv6 route to Webull hangs until the connect timeout (11/20: 5 s, then "Timeout was reached")
        curl_easy_setopt(c, CURLOPT_IPRESOLVE, (long)CURL_IPRESOLVE_V4);
        curl_easy_setopt(c, CURLOPT_TIMEOUT_MS, 15000L);
        curl_easy_setopt(c, CURLOPT_FOLLOWLOCATION, 0L);
        curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
        CURLcode rc = curl_easy_perform(c);
        curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &r.status);
        curl_slist_free_all(h);
        curl_easy_cleanup(c);
        if(rc != CURLE_OK) { r.status = 0; r.error = curl_easy_strerror(rc); return r; }
        r.body = out;
        std::istringstream hs(hdr);
        std::string line;
        while(std::getline(hs, line)) {
            std::string l = lower(line);
            if(l.rfind("x-request-id:", 0) == 0) r.request_id = strip(line.substr(13));
        }
        return r;
    };
}

// ---- the answers (webull.py parse_* / find_order)
inline J order_fields(const J &n) {
    Opt fq = f_(n.contains("filled_quantity") ? n["filled_quantity"] : g(n, "filled_qty"));
    // _f(x, 0) or 0: a float when it is not zero, else the int 0
    return J{{"status", g(n, "status")}, {"filled_qty", fq && *fq != 0 ? J(*fq) : J(0)},
             {"filled_price", fj(n.contains("filled_price") ? n["filled_price"] : g(n, "avg_filled_price"))}, {"order_id", g(n, "order_id")}};
}
// the stack walk the Python does (pop from the end, push the children in order): the same order of discovery
template <class Fn>
inline void walk(const J &data, Fn fn) {
    std::vector<const J *> stack{&data};
    while(!stack.empty()) {
        const J *node = stack.back();
        stack.pop_back();
        if(node->is_object()) {
            if(fn(*node)) return;
            for(auto it = node->begin(); it != node->end(); ++it) if(it.value().is_object() || it.value().is_array()) stack.push_back(&it.value());
        } else if(node->is_array()) {
            for(auto &x : *node) stack.push_back(&x);
        }
    }
}
inline J parse_open_orders(const J &data) {
    J out = J::object();
    walk(data, [&](const J &n) { if(truthy(g(n, "client_order_id")) && n.contains("status")) out[py_str(n["client_order_id"])] = order_fields(n); return false; });
    return out;
}
inline J parse_open_order_details(const J &data) {
    J out = J::object();
    walk(data, [&](const J &n) {
        const J &cid = g(n, "client_order_id");
        if(truthy(cid) && n.contains("status")) {
            Opt q = f_(n.contains("total_quantity") ? n["total_quantity"] : n.contains("quantity") ? n["quantity"] : g(n, "qty"));
            J d = order_fields(n);
            d["client_order_id"] = cid;
            J sym = g(n, "symbol");
            d["symbol"] = truthy(sym) ? sym : g(g(n, "instrument"), "symbol");
            d["side"] = g(n, "side");
            d["order_type"] = g(n, "order_type");
            d["quantity"] = q ? J((long long)*q) : J();
            d["limit_price"] = fj(g(n, "limit_price"));
            d["stop_price"] = fj(g(n, "stop_price"));
            d["combo_type"] = g(n, "combo_type");
            d["session"] = g(n, "support_trading_session");
            out[py_str(cid)] = d;
        }
        return false;
    });
    return out;
}
inline J find_order(const J &data, const std::string &cid) {
    J out = J::object();
    walk(data, [&](const J &n) {
        if(n.contains("client_order_id") && n["client_order_id"] == J(cid) && n.contains("status")) { out = order_fields(n); return true; }
        return false;
    });
    return out;
}
inline J parse_settled_cash(const J &bal) {
    for(auto &a : items(g(bal, "account_currency_assets").is_array() ? g(bal, "account_currency_assets") : J::array())) {
        std::string cur = a.contains("currency") ? py_str(a["currency"]) : "USD";
        Opt s = f_(g(a, "settled_cash"));
        if(cur == "USD" && s) {
            double settled = *s;
            Opt total = f_(g(a, "cash_balance")), unsettled = f_(g(a, "unsettled_cash"));
            if(total && unsettled) settled = std::min(settled, *total - *unsettled);
            return std::max(0.0, settled);
        }
    }
    return J();
}
inline J parse_cash(const J &bal) {
    for(auto &a : (g(bal, "account_currency_assets").is_array() ? g(bal, "account_currency_assets") : J::array())) {
        std::string cur = a.contains("currency") ? py_str(a["currency"]) : "USD";
        if(cur == "USD") return J{{"settled", parse_settled_cash(bal)}, {"unsettled", fj(g(a, "unsettled_cash"))}, {"cash_balance", fj(g(a, "cash_balance"))}};
    }
    return J{{"settled", J()}, {"unsettled", J()}, {"cash_balance", J()}};
}
inline J parse_positions(const J &data) {
    J out = J::object();
    for(auto &p : items(data)) {
        std::string it = p.contains("instrument_type") ? py_str(p["instrument_type"]) : "EQUITY";
        if(it == "EQUITY" && truthy(g(p, "symbol"))) {
            std::string s = upper(py_str(p["symbol"]));
            Opt q = f_(g(p, "quantity"));
            J prev = out.contains(s) ? out[s] : J(0);
            if(q && *q != 0) out[s] = prev.get<double>() + *q;      // out.get(s, 0) + (_f(q, 0) or 0)
            else out[s] = prev;
        }
    }
    return out;
}
inline J parse_account_type(const J &acc) {
    for(const char *k : {"account_type", "account_class", "account_category", "type"}) {
        std::string t = upper(truthy(g(acc, k)) ? py_str(g(acc, k)) : "");
        if(t.find("MARGIN") != std::string::npos) return "MARGIN";
        if(t.find("CASH") != std::string::npos) return "CASH";
    }
    return J();
}
inline J parse_tradability(const J &data) {
    J out = J::object();
    for(auto &q : items(data)) {
        std::string st = upper(strip(truthy(g(q, "status")) ? py_str(g(q, "status")) : ""));
        if(truthy(g(q, "symbol")) && !st.empty()) out[upper(py_str(q["symbol"]))] = st;
    }
    return out;
}
inline std::string pyrepr_value(const J &v) {        // f"{k}={v}": str() of the value (repr inside a list / dict)
    return v.is_array() || v.is_object() ? py_repr(v) : py_str(v);
}

// ---- the broker
class WebullBroker : public Broker {
public:
    // env: tests only (made-up keys; then not a key source the live key rule covers). tokens: tests give
    // session_tokens::memory_store(); the default is OSA's encrypted key store.
    WebullBroker(const std::string &mode, const std::string &trading_root, bool read_only, Transport http = curl_transport(),
                 std::function<std::string(const char *)> env = nullptr, session_tokens::Store tokens = {})
        : mode_(mode), root_(trading_root), http_(std::move(http)),
          tokens_(tokens.get ? std::move(tokens) : session_tokens::encrypted_store()) {
        signal(SIGPIPE, SIG_IGN);       // as the bridge did: a closed pipe (an alert child) never kills the trader (review 11/20)
        auto E = [&](const char *k) { if(env) return env(k); const char *v = std::getenv(k); return std::string(v ? v : ""); };
        // the keys (12/10/2026, as OOA): only through osa::keys::live_key() (the environment, then OSA's encrypted key
        // store; never a plain file); the account id and the token folder are settings, from the environment
        auto K = [&](const std::string &k) { if(env) return env(k.c_str()); return osa::keys::live_key(k); };
        try {
            if(mode != "paper" && mode != "live") throw config_error("WebullBroker runs in paper or live mode (asked for '" + mode + "')");
            // live keys (12/10/2026): accepted for the user's own account (no source switch, no owner's record), only
            // while the live switch is not off (nothing reaches the live host then, not even a read)
            if(mode == "live" && !env && live_switch::level(root_, "webull", "live") == "off")
                throw config_error("Webull live: the live switch is off: nothing is sent to the live host (" +
                                   live_switch::enable_hint("webull", "live", "view") + ")");
            opt_ = load_options((fs::path(root_) / "webull" / "api_settings.json").string());
            std::string p = "WEBULL_" + upper(mode) + "_";
            key_ = strip(K(p + "APP_KEY"));
            secret_ = key_.empty() ? std::string() : strip(K(p + "APP_SECRET"));
            if(key_.empty() || secret_.empty())
                throw config_error("set " + p + "APP_KEY and " + p + "APP_SECRET in the environment or OSA's key store (osa_keys.sh loads them)");
            account_id_ = strip(E((p + "ACCOUNT_ID").c_str()));
            if(mode == "live" && account_id_.empty()) throw config_error("set " + p + "ACCOUNT_ID in the environment (the live cash account to trade)");
            std::string td = mode == "paper" ? strip(E("WEBULL_OPENAPI_TOKEN_DIR")) : "";
            token_dir_ = td.empty() ? (fs::path(root_) / "webull" / mode / "token").string() : td;
            host_ = mode == "paper" ? PAPER_HOST : LIVE_HOST;
            live_on_ = mode == "live" && live_switch::level(root_, "webull", "live") == "on";
            read_only_ = read_only || (mode == "live" && !live_on_);
            std::string h = otr::webull::sha256_hex_upper(key_);
            for(auto &c : h) c = (char)std::tolower((unsigned char)c);
            fs::path rate = fs::path(root_) / "webull" / "rate" / h.substr(0, 12);
            budget_ = std::make_unique<RateBudget>(rate / "rate_budget.json");
            limiter_ = std::make_unique<EndpointLimiter>(rate, endpoint_limits(host_, opt_.rate_limit_share));
            if(!opt_.use_quotes) quotes_off_ = "Webull quotes are off in the Webull API settings";
        } catch(const BrokerError &e) {
            start_error_ = e.what();       // answered by every call, like a bridge that could not start
        }
    }

    ~WebullBroker() override {       // the token and the keys are zeroed before the memory is freed
        session_tokens::wipe(token_);
        session_tokens::wipe(key_);
        session_tokens::wipe(secret_);
    }

    // ---- the Broker interface
    J account_id() override { start(); return account_id_str(); }
    J account_type() override { start(); return parse_account_type(account()); }
    J settled_cash() override { start(); return parse_settled_cash(balance()); }
    J cash_balances() override { start(); return parse_cash(balance()); }
    J positions() override {
        start();
        return cached("positions", opt_.cache_sec, [&] { return parse_positions(get_json("positions", "/trading/assets/positions/list", {{"account_id", account_id_str()}})); });
    }
    J preview(const J &orders, const J &combo) override {
        start();
        writable("preview");
        J body = order_body("new_orders", orders, combo);
        if(combo.is_null()) body["client_combo_order_id"] = J();      // the SDK's preview request always sends it (null)
        return post_json("preview", "/trading/orders/preview", body);
    }
    J place(const J &orders, const J &combo) override {
        start();
        writable("place");
        order_changed();
        Pairs extra;
        if(orders.is_array() && !orders.empty() && orders[0].is_object()) {
            const J &o = orders[0];
            if(o.contains("market") && o.contains("instrument_type") && o["market"].is_string() && o["instrument_type"].is_string())
                extra.push_back({"category", o["market"].get<std::string>() + "_" + o["instrument_type"].get<std::string>()});
        }
        return post_json("place", "/trading/orders/place", order_body("new_orders", orders, combo), extra);
    }
    J replace(const std::string &cid, const J &quantity, const J &limit_price, const J &stop_price) override {
        start();
        writable("replace");
        order_changed();
        J change = {{"client_order_id", cid}};
        auto checked = [&](const J &v, const char *what) {        // a finite value above 0 only (review 11/20)
            double x = fnum(v, what);
            if(!std::isfinite(x) || x <= 0) {
                BrokerError e(std::string("ValueError: replace ") + what + " must be a number above 0, not " + v.dump());
                e.bridge_class = "bridge";
                throw e;
            }
            return x;
        };
        if(!quantity.is_null()) change["quantity"] = std::to_string((long long)checked(quantity, "quantity"));
        if(!limit_price.is_null()) change["limit_price"] = price_text(checked(limit_price, "limit_price"));
        if(!stop_price.is_null()) change["stop_price"] = price_text(checked(stop_price, "stop_price"));
        J body = {{"account_id", account_id_str()}, {"modify_orders", J::array({change})}};
        return post_json("replace", "/trading/orders/replace", body);
    }
    J cancel(const std::string &cid) override {
        start();
        writable("cancel");
        order_changed();
        try {
            return post_json("cancel", "/trading/orders/cancel", J{{"account_id", account_id_str()}, {"client_order_id", cid}});
        } catch(BrokerError &error) {
            if(error.code != CANCEL_REFUSED_CODE) throw;
            sleep_s(1.0);
            J detail;
            try { detail = order(cid); } catch(const BrokerError &) { throw error; }
            std::string status = upper(truthy(g(detail, "status")) ? py_str(detail["status"]) : "");
            if(status == "FILLED" || status == "CANCELLED" || status == "FAILED" || status == "REJECTED" || status == "EXPIRED") {
                J fin = detail;
                fin["status"] = status;
                return J{{"client_order_id", cid}, {"cancel_refused", true}, {"final", fin}};
            }
            BrokerError e2(std::string(error.what()) + " (status re-read: " + (status.empty() ? "unknown" : status) + ")", error.status, error.code);
            e2.retry_after = error.retry_after;
            throw e2;
        }
    }
    J order(const std::string &cid) override {
        start();
        return find_order(get_json("order detail", "/trading/orders/get", {{"account_id", account_id_str()}, {"client_order_id", cid}}), cid);
    }

    // ---- the extras (bridge.py CALLS / ATTRS, `has`, `attr`, `set_priority`)
    J call(const std::string &name, const J &args) override {
        static const std::set<std::string> METHODS = {
            "accounts", "account", "account_type", "balance", "open_order_map", "open_order_details", "open_orders", "quotes", "quote_details",
            "depth_quote", "ticks", "overnight_supported", "borrow_status", "tradability", "account_id", "settled_cash", "cash_balances",
            "positions", "preview", "place", "replace", "cancel", "order", "check_lines", "invalidate_cache", "depth_options", "priority",
            "snapshot_rows"};
        if(name == "has") return METHODS.count(py_str(get(args, "name"))) > 0;
        if(name == "attr") {
            std::string a = py_str(get(args, "name"));
            if(a == "priority") return priority_;
            if(a == "depth_options") return J{{"depth_shadow", opt_.depth_shadow}, {"depth_levels", opt_.depth_levels}};
            if(a == "prices") return J();
            BrokerError e("ValueError: attribute '" + a + "' is not allowed");
            e.bridge_class = "bridge";
            throw e;
        }
        if(name == "set_priority") { priority_ = get(args, "priority"); return J(); }
        if(name == "invalidate_cache") { cache_.clear(); return J(); }
        start();
        if(name == "open_order_map") return open_order_map(max_pages(args));
        if(name == "open_order_details") { open_order_map(max_pages(args)); return open_details_; }
        if(name == "open_orders") return items(get_json("open orders", "/trading/orders/open-orders/list", {{"account_id", account_id_str()}}, "v2"));
        if(name == "quotes") { J out = J::object(); J d = quote_details(get(args, "symbols")); for(auto it = d.begin(); it != d.end(); ++it) out[it.key()] = it.value()["price"]; return out; }
        if(name == "quote_details") return quote_details(get(args, "symbols"));
        if(name == "snapshot_rows") {       // the raw market data snapshot rows (osa_trader manual-flatten reads bid / ask / last / close)
            std::vector<std::string> s = symbols_of(get(args, "symbols"));
            if(s.empty()) return J::array();
            return items(get_json("quotes", "/market-data/stocks/snapshots/list", {{"symbols", joined(s, 0, 100)}, {"category", "US_STOCK"}, {"extend_hour_required", "True"}}));
        }
        if(name == "depth_quote") return depth_quote(args);
        if(name == "ticks") return ticks(args);
        if(name == "overnight_supported") return overnight_supported(get(args, "symbols"));
        if(name == "borrow_status") return borrow_status(get(args, "symbols"));
        if(name == "tradability") return tradability(get(args, "symbols"));
        if(name == "check_lines") return check_lines(py_str(get(args, "mode")));
        if(name == "account_type") return account_type();
        if(name == "settled_cash") return settled_cash();
        if(name == "cash_balances") return cash_balances();
        if(name == "positions") return positions();
        if(name == "account_id") return account_id();
        BrokerError e("ValueError: call '" + name + "' is not allowed");
        e.bridge_class = "bridge";
        throw e;
    }

    long calls = 0;
    double rate_waits = 0;

private:
    // ---- start: the settings / credentials (the constructor) and the 2FA token (the SDK's TradeClient start)
    void start() {
        if(!start_error_.empty()) { BrokerError e(redact(start_error_), J(), "BRIDGE_DOWN"); e.bridge_class = "bridge"; throw e; }
        if(started_) return;
        // an auth start failure (401/403, a 2FA token not approved) is kept for the whole run: never a new phone prompt
        // and 300 s wait on every call; an infra one is tried again at most every 30 s (review round 3 recheck)
        if(last_start_fail_) {
            if(last_start_fail_->auth_failure() || mono_s() - last_start_at_ < 30) throw *last_start_fail_;
        }
        try {
            init_token();
            started_ = true;
            last_start_fail_.reset();
        } catch(const BrokerError &e) {
            // "connect to <host>: ..." as the Python said; not kept: the next call tries the start again (review 11/20:
            // one timeout on /openapi/config made every later call of the run fail, the flatten too)
            // the class stays the error's own (review 11/20): a timeout / 5xx is infra (place_unknown is asked again, the
            // infra kill switch counts it), a 401 / 403 or a token that is not approved is auth; never "bridge"
            BrokerError x(redact(std::string("BrokerError: connect to ") + host_ + ": " + e.what()), e.status, e.code);
            x.retry_after = e.retry_after;
            last_start_fail_ = x;
            last_start_at_ = mono_s();
            throw x;
        }
    }
    // a request that cannot be built (no random nonce, a line break in a header) is a broker error
    static otr::webull::Request build_req(const std::string &method, const std::string &host, const std::string &path, const Pairs &query,
                                          const std::string &body, const std::string &key, const std::string &secret, const std::string &token,
                                          const Pairs &extra = {}, const std::string &ts = "", const std::string &nonce = "",
                                          const std::string &ua = "", const std::string &version = "v3") {
        try { return otr::webull::build(method, host, path, query, body, key, secret, token, extra, ts, nonce, ua, version); }
        catch(const std::exception &e) { BrokerError x(std::string("request: ") + e.what()); x.bridge_class = "bridge"; throw x; }
    }
    std::string token_file() const { return (fs::path(token_dir_) / "token.txt").string(); }
    void init_token() {
        // a plain token.txt from before the encrypted store: refused unread (an auth error, kept for the run: no phone
        // prompt), naming the migration
        std::string plain = session_tokens::plaintext_refusal(token_file(), "Webull 2FA token");
        if(!plain.empty()) throw BrokerError("ClientException: ERROR_PLAIN_TOKEN " + plain, J(401), "ERROR_PLAIN_TOKEN");
        // token.lock: the cycle, fast, flatten, manual and status runs never read the token while another rewrites it
        // (review 11/20: an empty read started a new 2FA wait); in memory (/dev/shm/osa-<uid>/webull/<mode>, 0700)
        std::string why;
        std::string lock_dir = session_tokens::runtime_dir("webull/" + mode_, why);
        if(lock_dir.empty()) throw BrokerError("ClientException: SDK.HttpError the 2FA token lock folder: " + why, J(), "SDK.HttpError");
        int lfd = ::open((fs::path(lock_dir) / "token.lock").c_str(), O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600);
        if(lfd >= 0) {                      // at most 320 s (another run's 2FA wait), then an infra error
            bool got = false;
            for(int i = 0; i < 640 && !got; i++) { got = ::flock(lfd, LOCK_EX | LOCK_NB) == 0; if(!got) sleep_s(0.5); }
            if(!got) { ::close(lfd); throw BrokerError("ClientException: SDK.HttpError the 2FA token is busy in another run (token.lock held 320 s)", J(), "SDK.HttpError"); }
        }
        struct Unlock { int fd; ~Unlock() { if(fd >= 0) { ::flock(fd, LOCK_UN); ::close(fd); } } } unlock{lfd};
        Reply cfg = send(build_req("GET", host_, "/openapi/config", {}, "", key_, secret_, ""));
        if(cfg.status == 0) throw BrokerError("ClientException: SDK.HttpError " + cfg.error, J(), "SDK.HttpError");
        if(cfg.status != 200) throw BrokerError("ClientException: ERROR_CHECK_TOKEN_ENABLE _check_token_enable get_token_config returned non-200 response, raising exception. status_code:" + std::to_string(cfg.status), J(cfg.status ? J(cfg.status) : J()));
        J c;
        if(!reg::loads(cfg.body, c) || !c.is_object() || c.empty()) throw BrokerError("ClientException: ERROR_CHECK_TOKEN_ENABLE _check_token_enable get_token_config result is empty.");
        token_check_ = truthy(g(c, "token_check_enabled"));
        if(!token_check_) return;
        // the saved token from the encrypted store; a store that cannot be opened stops here, before Webull is asked for
        // a token (no phone prompt for a token that could not be saved)
        std::string saved, local;
        if(!tokens_.get(record_(), saved, why))
            throw BrokerError("ClientException: ERROR_LOAD_TOKEN the 2FA token store (" + tokens_.name + "): " + why, J(401), "ERROR_LOAD_TOKEN");
        local = strip(saved.substr(0, saved.find('\n')));
        J created = token_call("/auth/tokens/create", local.empty() ? J() : J(local), "ERROR_CREATE_TOKEN", "create_token");
        session_tokens::wipe(local);
        J tok = created;
        if(py_str(g(created, "status")) != "NORMAL") {
            double start = mono_s();
            while(true) {
                double loop = mono_s();
                J chk = token_call("/auth/tokens/check", g(created, "token"), "ERROR_CHECK_TOKEN", "check_token");
                std::string st = py_str(g(chk, "status"));
                if(st == "INVALID" || st == "EXPIRED") throw BrokerError("ClientException: ERROR_CHECK_TOKEN fetch_token_from_server check_token status invalidate. status:" + st, J(401), "ERROR_CHECK_TOKEN");
                if(st == "NORMAL") { tok = chk; break; }
                if(mono_s() - start >= 300) { tok = created; break; }
                std::fprintf(stderr, "webull: the 2FA token is waiting for approval in the Webull app (%.0f of 300 s)\n", mono_s() - start);
                sleep_s(5 - (mono_s() - loop));
            }
        }
        {
            // the token text as the SDK kept it (token, expires, status), back into the store when it changed
            std::string text = py_str(g(tok, "token")) + "\n" + pyrepr_value(g(tok, "expires")) + "\n" + pyrepr_value(g(tok, "status"));
            std::string old = saved;
            while(!old.empty() && (old.back() == '\n' || old.back() == '\r' || old.back() == ' ')) old.pop_back();
            bool ok = text == old || tokens_.put(record_(), text, why);
            session_tokens::wipe(text);
            session_tokens::wipe(old);
            session_tokens::wipe(saved);
            if(!ok) throw BrokerError("ClientException: ERROR_SAVE_TOKEN save_token_to_local failed (" + tokens_.name + ": " + why + ")");
        }
        token_expires_ = pyrepr_value(g(tok, "expires"));
        token_status_ = pyrepr_value(g(tok, "status"));
        if(py_str(g(tok, "status")) != "NORMAL")
            throw BrokerError("ClientException: ERROR_INIT_TOKEN init_token status not verified error. status:" + py_str(g(tok, "status")), J(401), "ERROR_INIT_TOKEN");
        token_ = py_str(g(tok, "token"));
    }
    std::string record_() const { return session_tokens::record("webull", mode_); }
    J token_call(const std::string &path, const J &token, const char *code, const char *what) {
        J body = J::object();
        body["token"] = token;
        std::string b = token.is_null() ? std::string("{}") : body.dump();
        Reply r = send(build_req("POST", host_, path, {}, b, key_, secret_, ""));
        if(r.status == 0) throw BrokerError("ClientException: SDK.HttpError " + r.error, J(), "SDK.HttpError");
        if(r.status != 200)
            throw BrokerError(std::string("ClientException: ") + code + " fetch_token_from_server " + what + " returned non-200 response, raising exception. status_code:" +
                              std::to_string(r.status), r.status ? J(r.status) : J());
        J d;
        if(!reg::loads(r.body, d) || !d.is_object() || !truthy(g(d, "token")) || !truthy(g(d, "expires")) || g(d, "status").is_null())
            throw BrokerError(std::string("ClientException: ") + code + " fetch_token_from_server " + what + " result is empty.");
        return d;
    }

    Reply send(const otr::webull::Request &rq) {
        Reply r = http_(rq);
        return r;
    }

    // ---- one call under the rate budget (WebullBroker._call / _call_once)
    J call_json(const std::string &what, const std::string &method, const std::string &path, const Pairs &query, const std::string &body,
                const Pairs &extra = {}, const std::string &version = "v3") {
        static const std::set<std::string> READS = {"order detail", "balance", "positions", "open orders", "account list", "quotes", "instruments"};
        int retries = READS.count(what) ? retries_for(py_str(priority_)) : 0;
        for(int attempt = 0;; attempt++) {
            rate_waits += limiter_->take(what);
            rate_waits += budget_->take(py_str(priority_));
            calls++;
            try {
                return call_once(what, method, path, query, body, extra, version);
            } catch(BrokerError &error) {
                if(!error.rate_limited()) throw;
                budget_->drain();
                if(attempt >= retries) throw;
                double wait;
                if(error.retry_after.is_number()) wait = error.retry_after.get<double>();
                else {
                    static thread_local std::mt19937 rng{std::random_device{}()};
                    double jitter = 0.5 + std::uniform_real_distribution<double>(0, 1)(rng);
                    wait = attempt == 0 ? opt_.retry_sec : std::min(opt_.backoff_max_sec, opt_.retry_sec * std::pow(2.0, attempt)) * jitter;
                }
                std::fprintf(stderr, "bridge WARNING %s: HTTP 429 (too many requests), retry %d of %d in %.1f s\n", what.c_str(), attempt + 1, retries, wait);
                sleep_s(wait);
                rate_waits += wait;
            }
        }
    }
    J call_once(const std::string &what, const std::string &method, const std::string &path, const Pairs &query, const std::string &body,
                const Pairs &extra, const std::string &version) {
        otr::webull::Request rq = build_req(method, host_, path, query, body, key_, secret_, token_, extra, "", "", "", version);
        Reply r = send(rq);
        if(r.status == 0) throw BrokerError(redact(what + ": ClientException: SDK.HttpError " + r.error), J(), "SDK.HttpError");
        J d;
        bool parsed = !r.body.empty() && reg::loads(r.body, d);
        if(r.status < 200 || r.status >= 300) {
            std::string code = parsed && truthy(g(d, "error_code")) ? py_str(d["error_code"]) : "SDK.UnknownServerError";
            std::string msg = parsed && truthy(g(d, "message")) ? py_str(d["message"]) : "";
            std::string rid = r.request_id.empty() ? "None" : r.request_id;
            throw BrokerError(redact(what + ": ServerException: HTTP Status: " + std::to_string(r.status) + ", Code: " + code + ", Msg: " + msg +
                                     ", RequestID: " + rid), J(r.status), code);
        }
        bool write = method == "POST";
        if(r.status != 200) {
            std::string code = parsed ? py_str(g(d, "error_code")) : "", msg = parsed ? py_str(g(d, "message")) : r.body;
            // a 2xx that is not 200 on an order call may have been taken: class infra (no code), so the trader keeps it
            // as place_unknown and asks again (review 11/20), never a reject
            throw BrokerError(redact(strip(what + ": HTTP " + std::to_string(r.status) + " " + code + " " + msg)), J(r.status), write ? "" : code);
        }
        // a 200 whose body is empty or not JSON (a proxy page, a cut answer) is an infra error, never "no positions / no
        // orders" (review 11/20; the Python read it as {})
        if(!parsed) throw BrokerError(redact(what + ": HTTP 200 with " + (r.body.empty() ? std::string("an empty body") : "a body that is not JSON")));
        return d;
    }
    J get_json(const std::string &what, const std::string &path, const Pairs &query, const std::string &version = "v3") {
        return call_json(what, "GET", path, query, "", {}, version);
    }
    J post_json(const std::string &what, const std::string &path, const J &body, const Pairs &extra = {}) {
        return call_json(what, "POST", path, {}, body.dump(-1, ' ', false, J::error_handler_t::replace), extra);
    }
    J order_body(const char *key, const J &orders, const J &combo) {
        J b = {{"account_id", account_id_str()}};
        b[key] = orders;
        if(!combo.is_null()) b["client_combo_order_id"] = combo;
        return b;
    }
    int retries_for(const std::string &p) const {
        if(p == "flatten") return opt_.retries_flatten;
        if(p == "cycle") return opt_.retries_cycle;
        if(p == "manual") return opt_.retries_manual;
        if(p == "fast") return opt_.retries_fast;
        return 0;
    }
public:
    // The kill path (osa_trader kill, PI2-1 review 12/10): a cancel goes whatever the live switch level, so after a
    // halt OSA can still cancel its own working orders; place / replace stay read-only unless the switch is on (and the
    // gate, live_switch.h, still sends no new order)
    void allow_kill_cancels() { cancel_ok_ = true; }

private:
    void writable(const std::string &what) const {
        if(read_only_ && !(what == "cancel" && cancel_ok_)) {
            BrokerError e("TradeConfigError: " + what + " refused: the " + mode_ + " broker is read-only" +
                          (live_on_ || mode_ != "live" ? "" : " (the live switch is not on)"));
            e.bridge_class = "bridge";
            throw e;
        }
    }
    void order_changed() { cache_.erase("balance"); cache_.erase("open orders"); cache_.erase("positions"); }   // positions too (review 11/20)
    J cached(const std::string &name, double max_age, const std::function<J()> &fetch) {
        auto it = cache_.find(name);
        if(it != cache_.end() && mono_s() - it->second.first < max_age) return it->second.second;
        J v = fetch();
        cache_[name] = {mono_s(), v};
        return v;
    }
    J accounts() {
        if(accounts_.is_null()) accounts_ = items(get_json("account list", "/trading/accounts/list", {}));
        return accounts_;
    }
    std::string account_id_str() {
        if(account_id_.empty()) {
            J a = accounts();
            if(a.empty()) throw BrokerError("account list: no accounts for these credentials");
            account_id_ = py_str(g(a[0], "account_id"));
        }
        return account_id_;
    }
    J account() {
        std::string id = account_id_str();
        for(auto &a : accounts()) if(py_str(g(a, "account_id")) == id) return a;
        return J::object();
    }
    J balance() {
        return cached("balance", opt_.cache_sec, [&] { return get_json("balance", "/trading/assets/balances/get", {{"account_id", account_id_str()}}); });
    }
    static int max_pages(const J &args) { const J &m = get(args, "max_pages"); return m.is_number() ? (int)m.get<double>() : 10; }
    J open_order_map(int pages) {
        return cached("open orders", opt_.open_orders_cache_sec, [&] {
            J out = J::object();
            open_details_ = J::object();
            std::string key;
            for(int i = 0; i < pages; i++) {
                Pairs q = {{"account_id", account_id_str()}};
                if(!key.empty()) q.push_back({"pagination_key", key});
                J data = get_json("open orders", "/trading/orders/open-orders/list", q);
                J m = parse_open_orders(data), d = parse_open_order_details(data);
                for(auto it = m.begin(); it != m.end(); ++it) out[it.key()] = it.value();
                for(auto it = d.begin(); it != d.end(); ++it) open_details_[it.key()] = it.value();
                key = data.is_object() && truthy(g(data, "pagination_key")) ? py_str(data["pagination_key"]) : "";
                if(key.empty()) break;
                if(i + 1 == pages)
                    std::fprintf(stderr, "bridge WARNING open orders: %d pages read and Webull has more: the list is incomplete\n", pages);
                sleep_s(1.0);
            }
            return out;
        });
    }
    static std::vector<std::string> symbols_of(const J &syms) {
        std::set<std::string> s;
        if(syms.is_array()) for(auto &x : syms) if(truthy(x)) s.insert(upper(py_str(x)));
        if(syms.is_string() && truthy(syms)) s.insert(upper(syms.get<std::string>()));
        return std::vector<std::string>(s.begin(), s.end());
    }
    static std::string joined(const std::vector<std::string> &v, size_t from, size_t n) {
        std::string s;
        for(size_t i = from; i < v.size() && i < from + n; i++) s += (i > from ? "," : "") + v[i];
        return s;
    }
    J quote_details(const J &syms) {
        std::vector<std::string> s = symbols_of(syms);
        if(s.empty() || !quotes_off_.empty()) return J::object();
        J data;
        try {
            data = get_json("quotes", "/market-data/stocks/snapshots/list", {{"symbols", joined(s, 0, 100)}, {"category", "US_STOCK"}, {"extend_hour_required", "True"}});
        } catch(const BrokerError &e) {
            if(e.st() == 403 || std::string(e.what()).find("NOT_SUBSCRIBED") != std::string::npos) {
                quotes_off_ = "no OpenAPI quote subscription";
                std::fprintf(stderr, "bridge WARNING Webull quotes unavailable (%s): using bars\n", quotes_off_.c_str());
            } else {
                std::fprintf(stderr, "bridge WARNING Webull quotes failed (%s): using bars this time\n", e.what());
            }
            return J::object();
        }
        J out = J::object();
        for(auto &q : items(data)) {
            Opt p = f_(g(q, "price"));
            if(!p || !*p) p = f_(g(q, "extend_hour_last_price"));
            if(!p || !*p) p = f_(g(q, "close"));
            if(!truthy(g(q, "symbol")) || !p || !*p) continue;
            Opt ext = f_(g(q, "extend_hour_last_price"));
            Opt ms;
            if(ext && *ext && std::fabs(*ext - *p) < 1e-9) ms = f_(g(q, "extend_hour_last_trade_time"));
            if(!ms || !*ms) ms = f_(g(q, "last_trade_time"));
            J row = {{"price", *p}, {"time", ms && *ms ? J(*ms / 1000) : J()}};
            for(auto &kn : std::vector<std::pair<const char *, std::vector<const char *>>>{
                    {"bid", {"bid"}}, {"ask", {"ask"}}, {"close", {"close"}}, {"prev_close", {"pre_close", "prev_close"}}}) {
                for(const char *n : kn.second) { Opt v = f_(g(q, n)); if(v && *v) { row[kn.first] = *v; break; } }
            }
            out[upper(py_str(q["symbol"]))] = row;
        }
        return out;
    }
    // the shadow reads: never wait, never retry
    J try_call(const std::string &what, const std::string &path, const Pairs &query) {
        if(!limiter_->try_take(what)) return J();
        if(!budget_->try_take(4.0)) return J();
        calls++;
        try {
            return call_once(what, "GET", path, query, "", {}, "v3");
        } catch(const BrokerError &e) {
            if(e.rate_limited()) budget_->drain();
            throw;
        }
    }
    J depth_quote(const J &args) {
        std::string sym = upper(py_str(get(args, "symbol")));
        int depth = (int)fnum(get(args, "depth"), "depth");
        bool overnight = get(args, "overnight").is_null() ? true : truthy(get(args, "overnight"));
        return try_call("depth", "/market-data/stocks/depths/list", {{"symbol", sym}, {"category", "US_STOCK"}, {"depth", std::to_string(depth)},
                                                                     {"overnight_required", overnight ? "True" : "False"}});
    }
    J ticks(const J &args) {
        std::string sym = upper(py_str(get(args, "symbol")));
        long long n = get(args, "count").is_null() ? 200 : (long long)fnum(get(args, "count"), "count");
        return try_call("ticks", "/market-data/stocks/ticks/list", {{"symbol", sym}, {"category", "US_STOCK"}, {"count", std::to_string(n)}});
    }
    J instruments(const std::string &symbols) {
        return get_json("instruments", "/trading/instruments/stocks/profiles/list", {{"symbols", symbols}, {"category", "US_STOCK"}});
    }
    J overnight_supported(const J &syms) {
        std::vector<std::string> s = symbols_of(syms);
        J out = J::object();
        for(size_t i = 0; i < s.size(); i += 100) {
            J data;
            try { data = instruments(joined(s, i, 100)); }
            catch(const BrokerError &e) { std::fprintf(stderr, "bridge WARNING Webull instruments failed (%s): overnight support unknown\n", e.what()); return out; }
            for(auto &q : items(data)) {
                const J &flag = g(q, "overnight_trading_supported");
                if(truthy(g(q, "symbol")) && flag.is_boolean()) out[upper(py_str(q["symbol"]))] = flag;
            }
        }
        return out;
    }
    J borrow_status(const J &syms) {
        std::vector<std::string> s = symbols_of(syms);
        if(s.empty()) return J::object();
        J data;
        try { data = instruments(joined(s, 0, 100)); } catch(const std::exception &) { return J::object(); }
        J out = J::object();
        for(auto &q : items(data)) {
            if(!truthy(g(q, "symbol"))) continue;
            const J &sh = g(q, "shortable"), &etb = g(q, "easy_to_borrow");
            out[upper(py_str(q["symbol"]))] = J{{"shortable", sh}, {"easy_to_borrow", etb}, {"htb", truthy(sh) && etb.is_boolean() && !etb.get<bool>()}};
        }
        return out;
    }
    J tradability(const J &syms) {
        std::vector<std::string> s = symbols_of(syms);
        J out = J::object();
        for(size_t i = 0; i < s.size(); i += 100) {
            J t = parse_tradability(instruments(joined(s, i, 100)));
            for(auto it = t.begin(); it != t.end(); ++it) out[it.key()] = it.value();
        }
        return out;
    }
    J check_lines(const std::string &mode) {
        J acc = account();
        std::vector<std::string> keys;
        for(auto it = acc.begin(); it != acc.end(); ++it) if(it.key() != "account_id") keys.push_back(it.key());
        std::sort(keys.begin(), keys.end());
        std::string rec;
        for(size_t i = 0; i < keys.size(); i++) rec += (i ? ", " : "") + keys[i] + "=" + pyrepr_value(acc[keys[i]]);
        J at = parse_account_type(acc);
        J bal = balance();
        std::map<std::string, J> sum;
        if(bal.is_object()) for(auto it = bal.begin(); it != bal.end(); ++it) if(!it.value().is_array() && !it.value().is_object()) sum[it.key()] = it.value();
        for(auto &a : (g(bal, "account_currency_assets").is_array() ? g(bal, "account_currency_assets") : J::array())) {
            std::string cur = a.contains("currency") ? py_str(a["currency"]) : "USD";
            if(cur == "USD") for(auto it = a.begin(); it != a.end(); ++it) if(!it.value().is_array() && !it.value().is_object()) sum["usd." + it.key()] = it.value();
        }
        std::string b;
        for(auto &kv : sum) b += (b.empty() ? "" : ", ") + kv.first + "=" + pyrepr_value(kv.second);
        J lines = J::array();
        lines.push_back("  broker API webull: account type " + (at.is_null() ? std::string("unknown") : at.get<std::string>()) + " (record fields: " + rec + ")");
        lines.push_back("  balance: " + b);
        lines.push_back("  open orders at Webull: " + std::to_string(open_order_map(10).size()));
        lines.push_back("  host " + host_ + ", token store " + record_() + ", " + (read_only_ ? "read-only" : "trading enabled"));
        // the 2FA token's expiry and status (never the token), for osa_ready's check 7
        lines.push_back(token_check_ ? "  2FA token: expires " + token_expires_ + " status " + token_status_ : std::string("  2FA token: off (2FA is off for this app)"));
        if(mode == "live" && at != J("CASH")) lines.push_back("  WARNING: not shown as a cash account: live cycles will refuse to trade it");
        return lines;
    }
    std::string redact(std::string t) const {
        for(const std::string &s : {key_, secret_, token_}) {
            if(s.size() < 4) continue;
            size_t p;
            while((p = t.find(s)) != std::string::npos) t.replace(p, s.size(), "***");
        }
        return t;
    }
    static std::string price_text(double p) { return fmt(p < 1 ? "%.4f" : "%.2f", p); }

    std::string mode_, root_, key_, secret_, account_id_, token_dir_, host_, token_, start_error_, quotes_off_;
    std::string token_expires_, token_status_;
    bool read_only_ = true, started_ = false, token_check_ = false, live_on_ = false, cancel_ok_ = false;
    std::optional<BrokerError> last_start_fail_;
    double last_start_at_ = 0;
    Options opt_;
    Transport http_;
    session_tokens::Store tokens_;
    std::unique_ptr<RateBudget> budget_;
    std::unique_ptr<EndpointLimiter> limiter_;
    J priority_ = "cycle", accounts_, open_details_ = J::object();
    std::map<std::string, std::pair<double, J>> cache_;
};

inline std::unique_ptr<Broker> make_broker(const std::string &mode, const std::string &trading_root, bool read_only, bool kill_path = false) {
    auto b = std::make_unique<WebullBroker>(mode, trading_root, read_only);
    if(kill_path) b->allow_kill_cancels();
    return b;
}

// DepthReader (personal core 11/25, "we need to get that implemented ASAP"): the Level 2 book and the ticks for a
// virtual core's book narrative, from the live host with the live app key (OSA_DEPTH_APP_KEY / _SECRET, which
// automate/osa_trader.sh sets only for a core with etc/book_depth.on). Market data only: no account, no 2FA token,
// no order call exists here. What it reads stays in the trader's memory (depth.h, NON-DISPLAY).
class DepthReader {
public:
    DepthReader(std::string key, std::string secret, Transport http = curl_transport())
        : key_(strip(key)), secret_(strip(secret)), http_(std::move(http)) {}
    bool ok() const { return !key_.empty() && !secret_.empty(); }
    J depth_quote(const std::string &symbol, int depth) {
        return get("depth", "/market-data/stocks/depths/list", {{"symbol", upper(symbol)}, {"category", "US_STOCK"},
                                                                 {"depth", std::to_string(depth)}, {"overnight_required", "False"}});
    }
    J ticks(const std::string &symbol, int count) {
        return get("ticks", "/market-data/stocks/ticks/list", {{"symbol", upper(symbol)}, {"category", "US_STOCK"}, {"count", std::to_string(count)}});
    }
private:
    std::string key_, secret_;
    Transport http_;
    J get(const std::string &what, const std::string &path, const Pairs &query) {
        otr::webull::Request rq = otr::webull::build("GET", LIVE_HOST, path, query, "", key_, secret_, "", {}, "", "", "", "v3");
        Reply r = http_(rq);
        if(r.status == 0) throw BrokerError(what + ": ClientException: SDK.HttpError " + r.error, J(), "SDK.HttpError");
        J d;
        bool parsed = !r.body.empty() && reg::loads(r.body, d);
        if(r.status != 200) {
            std::string code = parsed && truthy(g(d, "error_code")) ? py_str(d["error_code"]) : "SDK.UnknownServerError";
            std::string msg = parsed && truthy(g(d, "message")) ? py_str(d["message"]) : "";
            throw BrokerError(what + ": ServerException: HTTP Status: " + std::to_string(r.status) + ", Code: " + code + ", Msg: " + msg, J(r.status), code);
        }
        if(!parsed) throw BrokerError(what + ": HTTP 200 with a body that is not JSON");
        return d;
    }
};

}  // namespace webull_api
}  // namespace broker
}  // namespace otr

#endif
