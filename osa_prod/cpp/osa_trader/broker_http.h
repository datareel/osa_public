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

// broker_http.h: the shared pieces of the trader's REST brokers (Schwab, TradeStation; Alpaca keeps its own key
// header transport): one HTTPS call with libcurl (no redirects, TLS checked, the answer's headers kept), form
// encoding, and the OAuth 2 token store + refresh both brokers use.
//
// Tokens (the owner 11/18: Schwab and TradeStation log in with OAuth): the account owner logs in once in a browser
// (osa_broker_login), the access + refresh tokens go to OSA's encrypted key store (session_tokens.h, record
// <api>/<mode>/oauth; owner 12/10/2026: a session token is a key, encrypted at rest; they were in
// trading/<api>/<mode>/token/oauth.json, which is now refused and named for the one-time migration,
// automate/osa_webull_2fa_migrate.sh), the client id / secret stay in the secrets database (environment only). The
// trader refreshes the access token itself; when the refresh token is gone or expired, the broker raises an auth
// error naming osa_broker_login, and the trader takes no new orders (exits and the flatten keep trying).
#ifndef OSA_TRADER_BROKER_HTTP_H
#define OSA_TRADER_BROKER_HTTP_H

#include <curl/curl.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include <ctime>
#include <filesystem>
#include <fstream>
#include <functional>
#include <map>
#include <sstream>
#include <string>
#include <vector>

#include "broker.h"
#include "session_tokens.h"

namespace otr {
namespace broker {
namespace http {

struct Reply {
    long status = 0;                          // 0 = no answer (error says why)
    J body;                                   // the parsed JSON body (null when empty / not JSON)
    std::string text;                         // the raw body
    std::map<std::string, std::string> headers;   // lower-case names
    std::string error;
    double retry_after() const {
        auto it = headers.find("retry-after");
        double v;
        return it != headers.end() && reg::py_float_str(strip(it->second), v) ? v : -1;
    }
};
// method, url, headers, raw body (empty = none)
using Transport = std::function<Reply(const std::string &, const std::string &, const std::vector<std::string> &, const std::string &)>;

inline Transport curl_transport(double timeout_sec) {
    return [timeout_sec](const std::string &method, const std::string &url, const std::vector<std::string> &headers, const std::string &body) {
        Reply r;
        CURL *c = curl_easy_init();
        if(!c) { r.error = "curl init failed"; return r; }
        std::string out, hdr;
        struct curl_slist *h = nullptr;
        for(auto &x : headers) h = curl_slist_append(h, x.c_str());
        auto wcb = +[](char *p, size_t s, size_t n, void *ud) -> size_t { ((std::string *)ud)->append(p, s * n); return s * n; };
        curl_easy_setopt(c, CURLOPT_URL, url.c_str());
        curl_easy_setopt(c, CURLOPT_HTTPHEADER, h);
        curl_easy_setopt(c, CURLOPT_CUSTOMREQUEST, method.c_str());
        if(!body.empty() || method == "POST" || method == "PUT") {
            curl_easy_setopt(c, CURLOPT_POSTFIELDS, body.c_str());
            curl_easy_setopt(c, CURLOPT_POSTFIELDSIZE, (long)body.size());
        }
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
        r.text = out;
        std::string t = strip(out);
        if(!t.empty() && !reg::loads(t, r.body)) r.body = J();
        std::istringstream hs(hdr);
        std::string line;
        while(std::getline(hs, line)) {
            auto p = line.find(':');
            if(p == std::string::npos) continue;
            r.headers[lower(strip(line.substr(0, p)))] = strip(line.substr(p + 1));
        }
        return r;
    };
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
inline std::string urldecode(const std::string &s) {
    std::string o;
    for(size_t i = 0; i < s.size(); i++) {
        if(s[i] == '+') o += ' ';
        else if(s[i] == '%' && i + 2 < s.size()) { o += (char)std::stoi(s.substr(i + 1, 2), nullptr, 16); i += 2; }
        else o += s[i];
    }
    return o;
}
inline std::string form(const std::vector<std::pair<std::string, std::string>> &kv) {
    std::string o;
    for(auto &p : kv) o += (o.empty() ? "" : "&") + urlq(p.first) + "=" + urlq(p.second);
    return o;
}
inline std::string base64(const std::string &in) {
    static const char *t = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string o;
    int val = 0, bits = -6;
    for(unsigned char c : in) {
        val = (val << 8) + c;
        bits += 8;
        while(bits >= 0) { o += t[(val >> bits) & 0x3F]; bits -= 6; }
    }
    if(bits > -6) o += t[((val << 8) >> (bits + 8)) & 0x3F];
    while(o.size() % 4) o += '=';
    return o;
}
inline std::string redact(std::string t, const std::vector<std::string> &secrets) {
    for(auto &s : secrets) {
        if(s.size() < 4) continue;
        size_t p;
        while((p = t.find(s)) != std::string::npos) t.replace(p, s.size(), "<redacted>");
    }
    return t;
}
inline std::string env(const std::string &n) { const char *v = std::getenv(n.c_str()); return v ? strip(v) : std::string(); }
// A broker key (app key / secret, OAuth client id / secret): only through osa::keys::live_key() (the environment,
// then OSA's encrypted key store; never a plain file). Settings (account ids, redirect URIs) stay env().
inline std::string key(const std::string &n) { return strip(osa::keys::live_key(n)); }

// ---- OAuth 2: the token file and the refresh
struct OAuthConfig {
    std::string api, title;            // "schwab", "Schwab"
    std::string token_url;             // the token endpoint
    std::string authorize_url;         // the browser login page (osa_broker_login)
    std::string client_id, client_secret, redirect_uri, scope;
    std::string extra_query;           // more authorize parameters (TradeStation: audience=...)
    bool basic_auth = true;            // client id:secret as HTTP Basic (Schwab) or in the form (TradeStation)
    double refresh_life_sec = 0;       // > 0: the refresh token's own life (Schwab 7 days), for the warning
};

class OAuth {
public:
    // token_file: where the plain file used to be (trading/<api>/<mode>/token/oauth.json): only checked, never read or
    // written; its mode folder names the store record <api>/<mode>/oauth. store: tests give
    // session_tokens::memory_store(); the default is OSA's encrypted key store.
    OAuth(OAuthConfig cfg, std::string token_file, Transport http, std::function<double()> clock = nullptr,
          session_tokens::Store store = {})
        : cfg_(std::move(cfg)), file_(std::move(token_file)), http_(std::move(http)),
          clock_(clock ? std::move(clock) : [] { return (double)std::time(nullptr); }),
          store_(store.get ? std::move(store) : session_tokens::encrypted_store()),
          record_(session_tokens::record(cfg_.api, std::filesystem::path(file_).parent_path().parent_path().filename().string(), "oauth")) {}
    const std::string &record() const { return record_; }
    std::vector<std::string> secrets() const {
        std::vector<std::string> s = {cfg_.client_secret};
        J t = load();
        for(const char *k : {"access_token", "refresh_token"}) if(t.contains(k)) s.push_back(py_str(t[k]));
        return s;
    }
    // a valid access token (refreshed when under 2 minutes are left); throws an auth BrokerError naming the login
    std::string access_token() {
        J t = load();
        if(!load_error_.empty()) throw BrokerError(cfg_.title + " token: " + load_error_, J(401), "AUTH");
        double now = clock_();
        if(t.contains("access_token") && t.contains("expires_at") && t["expires_at"].is_number() && t["expires_at"].get<double>() - 120 > now)
            return py_str(t["access_token"]);
        // about to refresh: read the store again first (another run may have refreshed it meanwhile)
        loaded_ = false;
        t = load();
        if(!load_error_.empty()) throw BrokerError(cfg_.title + " token: " + load_error_, J(401), "AUTH");
        if(t.contains("access_token") && t.contains("expires_at") && t["expires_at"].is_number() && t["expires_at"].get<double>() - 120 > now)
            return py_str(t["access_token"]);
        if(!t.contains("refresh_token") || !py_truthy(t["refresh_token"])) throw need_login("no token yet");
        if(t.contains("refresh_expires_at") && t["refresh_expires_at"].is_number() && t["refresh_expires_at"].get<double>() <= now)
            throw need_login("the refresh token expired");
        return exchange({{"grant_type", "refresh_token"}, {"refresh_token", py_str(t["refresh_token"])}}, t);
    }
    // the browser login: the URL to open, then the redirect URL (or its code) the owner pastes back
    std::string login_url(const std::string &state) const {
        std::string u = cfg_.authorize_url + "?response_type=code&client_id=" + urlq(cfg_.client_id) + "&redirect_uri=" + urlq(cfg_.redirect_uri);
        if(!cfg_.scope.empty()) u += "&scope=" + urlq(cfg_.scope);
        if(!cfg_.extra_query.empty()) u += "&" + cfg_.extra_query;
        return u + "&state=" + urlq(state);
    }
    void login_with(const std::string &pasted) {
        std::string code = pasted;
        auto p = pasted.find("code=");
        if(p != std::string::npos) { code = pasted.substr(p + 5); code = code.substr(0, code.find('&')); code = urldecode(code); }
        code = strip(code);
        if(code.empty()) throw BrokerError(cfg_.title + " login: no code in what was pasted", J(), "AUTH");
        exchange({{"grant_type", "authorization_code"}, {"code", code}, {"redirect_uri", cfg_.redirect_uri}}, J::object(), true);
    }
    // days left on the refresh token (-1 unknown): check_lines warns before the weekly re-login
    double refresh_days_left() const {
        J t = load();
        if(!t.contains("refresh_expires_at") || !t["refresh_expires_at"].is_number()) return -1;
        return (t["refresh_expires_at"].get<double>() - clock_()) / 86400.0;
    }
    const std::string &file() const { return file_; }
    // the access token was refused (HTTP 401): the next access_token() refreshes it
    void expire() { J t = load(); if(t.contains("access_token")) { t["expires_at"] = 0.0; save(t); } }

private:
    BrokerError need_login(const std::string &why) const {
        BrokerError e(cfg_.title + " login needed (" + why + "): run osa_broker_login --api " + cfg_.api + " and sign in", J(401), "AUTH");
        return e;
    }
    std::string exchange(std::vector<std::pair<std::string, std::string>> kv, J old, bool fresh = false) {
        std::vector<std::string> h = {"Content-Type: application/x-www-form-urlencoded", "Accept: application/json"};
        if(cfg_.basic_auth) h.push_back("Authorization: Basic " + base64(cfg_.client_id + ":" + cfg_.client_secret));
        else { kv.push_back({"client_id", cfg_.client_id}); kv.push_back({"client_secret", cfg_.client_secret}); }
        Reply r = http_("POST", cfg_.token_url, h, form(kv));
        if(r.status != 200 || !r.body.is_object() || !r.body.contains("access_token")) {
            std::string why = r.status ? "HTTP " + std::to_string(r.status) : r.error;
            if(r.body.is_object() && r.body.contains("error")) why += " " + py_str(r.body["error"]);
            if(r.status == 400 || r.status == 401) throw need_login("token refresh refused: " + why);
            throw BrokerError(redact(cfg_.title + " token: " + why, secrets()), r.status ? J(r.status) : J());
        }
        double now = clock_();
        J t = old.is_object() ? old : J::object();
        t["access_token"] = r.body["access_token"];
        double life = r.body.contains("expires_in") && r.body["expires_in"].is_number() ? r.body["expires_in"].get<double>() : 1200;
        t["expires_at"] = now + life;
        if(r.body.contains("refresh_token") && py_truthy(r.body["refresh_token"])) {
            bool rotated = !t.contains("refresh_token") || t["refresh_token"] != r.body["refresh_token"];
            t["refresh_token"] = r.body["refresh_token"];
            if((fresh || rotated) && cfg_.refresh_life_sec > 0) t["refresh_expires_at"] = now + cfg_.refresh_life_sec;
        }
        if(fresh) t["login_time"] = now;
        save(t);
        return py_str(t["access_token"]);
    }
    // the tokens from the store, held in memory for the run (never throws: a refused plain file or a store that cannot
    // be read leaves load_error_, which access_token() raises as an auth error)
    J load() const {
        if(loaded_) return cache_;
        loaded_ = true;
        cache_ = J::object();
        load_error_ = session_tokens::plaintext_refusal(file_, cfg_.title + " OAuth token");
        if(!load_error_.empty()) return cache_;
        std::string v, why;
        if(!store_.get(record_, v, why)) { load_error_ = "the token store (" + store_.name + "): " + why; return cache_; }
        J d;
        if(!v.empty() && reg::loads(v, d) && d.is_object()) cache_ = d;
        session_tokens::wipe(v);
        return cache_;
    }
    void save(const J &t) const {
        std::string s = dumps_compact(t), why;
        bool ok = store_.put(record_, s, why);
        session_tokens::wipe(s);
        if(!ok) throw BrokerError(cfg_.title + " token: cannot save it in the token store (" + store_.name + "): " + why);
        cache_ = t;
        loaded_ = true;
    }
    OAuthConfig cfg_;
    std::string file_;
    Transport http_;
    std::function<double()> clock_;
    session_tokens::Store store_;
    std::string record_;
    mutable J cache_ = J::object();
    mutable bool loaded_ = false;
    mutable std::string load_error_;
};

// ---- the order map of brokers without a client order id: our client_order_id -> the broker's order ids (newest last)
class OrderMap {
public:
    explicit OrderMap(std::string file) : file_(std::move(file)) {}
    J load() const {
        std::ifstream f(file_);
        if(!f) return J::object();
        std::stringstream ss;
        ss << f.rdbuf();
        J d;
        return reg::loads(ss.str(), d) && d.is_object() ? d : J::object();
    }
    std::vector<std::string> ids(const std::string &cid) const {
        J d = load();
        std::vector<std::string> out;
        if(d.contains(cid) && d[cid].is_array()) for(const auto &x : d[cid]) out.push_back(py_str(x));
        return out;
    }
    void remember(const std::string &cid, const std::string &oid, bool replaced) {
        J d = load();
        J chain = replaced && d.contains(cid) && d[cid].is_array() ? d[cid] : J::array();
        chain.push_back(oid);
        d[cid] = chain;
        namespace fs = std::filesystem;
        std::error_code ec;
        fs::create_directories(fs::path(file_).parent_path(), ec);
        std::string tmp = file_ + ".tmp." + std::to_string(getpid());
        { std::ofstream o(tmp); o << dumps_compact(d); }
        fs::rename(tmp, file_, ec);
        if(ec) throw BrokerError("order map: cannot write " + file_ + ": " + ec.message());
    }
    // our id of a broker order id (a single-order chain only, as Alpaca's open_order_map)
    std::map<std::string, std::string> reverse_single() const {
        std::map<std::string, std::string> out;
        J d = load();
        for(auto it = d.begin(); it != d.end(); ++it) if(it->is_array() && it->size() == 1) out[py_str((*it)[0])] = it.key();
        return out;
    }

private:
    std::string file_;
};

inline Opt num(const J &o, const char *key) {
    if(!o.is_object() || !o.contains(key)) return Opt();
    const J &v = o[key];
    double d;
    if(v.is_number()) return v.get<double>();
    if(v.is_string() && reg::py_float_str(v.get<std::string>(), d)) return d;
    return Opt();
}

}  // namespace http
}  // namespace broker
}  // namespace otr

#endif
