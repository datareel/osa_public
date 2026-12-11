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

// webull_sign.h: the Webull OpenAPI request signing and request building in C++ (the wire format of the official
// Python SDK, webull-openapi-python-sdk 3.0.4: core/auth/composer/default_signature_composer.py and core/client.py),
// so osa_prod's Webull broker needs no Python (the owner 11/20: "get the remaining python parts converted").
//
// A request: the path, the query (in order), an optional JSON body (compact, as json.dumps(separators=(',', ':'),
// ensure_ascii=False)), and the headers x-version v3, x-app-key, x-timestamp (UTC, YYYY-MM-DDTHH:MM:SSZ),
// x-signature-version 1.0, x-signature-algorithm HMAC-SHA256, x-signature-nonce (a UUID), x-signature, x-access-token
// (when the 2FA token is set), x-webull-client-source sdk; a place adds category <market>_<instrument_type>.
//
// The signature: the sign params are the five x- sign headers and host (keys lower case) plus the query values
// (a query key equal to a header key joins as "header&query"); string_to_sign = path & key=value... (sorted by key)
// [& SHA256(body) in upper hex]; quoted with every character but A-Z a-z 0-9 - . _ ~ as %XX; then HMAC-SHA256 with
// the key "<app secret>&", base64. Parity: automate/tests/run_osa_webull_tests.sh (the SDK's own requests, captured
// offline with a fixed time and nonce, against these).
#ifndef OSA_TRADER_WEBULL_SIGN_H
#define OSA_TRADER_WEBULL_SIGN_H

#include <openssl/evp.h>
#include <openssl/hmac.h>
#include <openssl/rand.h>
#include <openssl/sha.h>

#include <algorithm>
#include <cstdio>
#include <ctime>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace otr {
namespace webull {

using Pairs = std::vector<std::pair<std::string, std::string>>;

// urllib.parse.quote(s, safe=''): every byte but A-Z a-z 0-9 - . _ ~ as %XX
inline std::string quote_all(const std::string &s) {
    static const char *hex = "0123456789ABCDEF";
    std::string o;
    for(unsigned char c : s) {
        if((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-' || c == '.' || c == '_' || c == '~') o += (char)c;
        else { o += '%'; o += hex[c >> 4]; o += hex[c & 15]; }
    }
    return o;
}
// urllib.parse.urlencode (quote_plus): as quote_all, a space as +
inline std::string quote_plus(const std::string &s) {
    std::string o;
    for(char c : s) o += c == ' ' ? std::string("+") : quote_all(std::string(1, c));
    return o;
}
inline std::string sha256_hex_upper(const std::string &s) {
    unsigned char d[SHA256_DIGEST_LENGTH];
    SHA256(reinterpret_cast<const unsigned char *>(s.data()), s.size(), d);
    static const char *hex = "0123456789ABCDEF";
    std::string o;
    for(unsigned char c : d) { o += hex[c >> 4]; o += hex[c & 15]; }
    return o;
}
inline std::string base64(const unsigned char *p, size_t n) {
    std::string o(4 * ((n + 2) / 3), '\0');
    int len = EVP_EncodeBlock(reinterpret_cast<unsigned char *>(&o[0]), p, (int)n);
    o.resize(len > 0 ? (size_t)len : 0);
    return o;
}
inline std::string hmac_sha256_b64(const std::string &key, const std::string &msg) {
    unsigned char out[EVP_MAX_MD_SIZE];
    unsigned int len = 0;
    HMAC(EVP_sha256(), key.data(), (int)key.size(), reinterpret_cast<const unsigned char *>(msg.data()), msg.size(), out, &len);
    return base64(out, len);
}
// common.get_iso_8601_date: the UTC time to the second
inline std::string iso8601_now() {
    time_t t = time(nullptr);
    struct tm g;
    gmtime_r(&t, &g);
    char b[32];
    strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%SZ", &g);
    return b;
}
// a random (version 4) UUID: a fresh nonce each request (the SDK's is a uuid5 of the host name and a uuid1)
inline std::string uuid4() {
    unsigned char r[16];
    if(RAND_bytes(r, sizeof r) != 1) throw std::runtime_error("no random bytes for the request nonce");   // never a guessable nonce
    r[6] = (unsigned char)((r[6] & 0x0f) | 0x40);
    r[8] = (unsigned char)((r[8] & 0x3f) | 0x80);
    char b[40];
    std::snprintf(b, sizeof b, "%02x%02x%02x%02x-%02x%02x-%02x%02x-%02x%02x-%02x%02x%02x%02x%02x%02x", r[0], r[1], r[2], r[3], r[4], r[5],
                  r[6], r[7], r[8], r[9], r[10], r[11], r[12], r[13], r[14], r[15]);
    return b;
}

struct Request {
    std::string method, url, body;   // body empty: none
    Pairs headers;                   // in the SDK's order (requests adds User-Agent, Accept-Encoding, Accept, Connection)
    std::string string_to_sign;      // kept for tests (never logged: it holds no secret, but the signature is near)
};

// _build_sign_string + _gen_signature
inline std::string signature(const std::string &path, const Pairs &sign_params, const std::string &body, const std::string &secret,
                             std::string *string_to_sign = nullptr) {
    Pairs sorted = sign_params;
    std::stable_sort(sorted.begin(), sorted.end(), [](const auto &a, const auto &b) { return a.first < b.first; });
    std::string s = path;
    std::string joined;
    for(size_t i = 0; i < sorted.size(); i++) joined += (i ? "&" : "") + sorted[i].first + "=" + sorted[i].second;
    s = s.empty() ? joined : s + "&" + joined;
    if(!body.empty()) s += "&" + sha256_hex_upper(body);
    std::string q = quote_all(s);
    if(string_to_sign) *string_to_sign = q;
    return hmac_sha256_b64(secret + "&", q);
}

// One signed request. query: the query parameters in order (values as the SDK's str(v): True / False for booleans);
// extra: request headers set before signing (category for a place); token: x-access-token, empty = none.
inline Request build(const std::string &method, const std::string &host, const std::string &path, const Pairs &query, const std::string &body,
                     const std::string &app_key, const std::string &secret, const std::string &token, const Pairs &extra = {},
                     const std::string &timestamp = "", const std::string &nonce = "", const std::string &user_agent = "",
                     const std::string &version = "v3") {
    Request r;
    r.method = method;
    r.body = body;
    r.url = "https://" + host + path;
    if(!query.empty()) {
        r.url += "?";
        for(size_t i = 0; i < query.size(); i++) r.url += (i ? "&" : "") + quote_plus(query[i].first) + "=" + quote_plus(query[i].second);
    }
    std::string ts = timestamp.empty() ? iso8601_now() : timestamp, n = nonce.empty() ? uuid4() : nonce;
    Pairs sign = {{"x-app-key", app_key}, {"x-timestamp", ts}, {"x-signature-version", "1.0"}, {"x-signature-algorithm", "HMAC-SHA256"},
                  {"x-signature-nonce", n}, {"host", host}};
    for(auto &q : query) {
        auto it = std::find_if(sign.begin(), sign.end(), [&](const auto &p) { return p.first == q.first; });
        if(it != sign.end()) it->second += "&" + q.second;
        else sign.push_back(q);
    }
    std::string sig = signature(path, sign, body, secret, &r.string_to_sign);
    r.headers.push_back({"User-Agent", user_agent.empty() ? std::string("osa_prod WebullCpp/1.0") : user_agent});
    r.headers.push_back({"Accept", "*/*"});
    r.headers.push_back({"x-version", version});      // v2 for the old open order list (get_order_open)
    for(auto &e : extra) r.headers.push_back(e);
    r.headers.push_back({"x-app-key", app_key});
    r.headers.push_back({"x-timestamp", ts});
    r.headers.push_back({"x-signature-version", "1.0"});
    r.headers.push_back({"x-signature-algorithm", "HMAC-SHA256"});
    r.headers.push_back({"x-signature-nonce", n});
    r.headers.push_back({"x-signature", sig});
    if(!token.empty()) r.headers.push_back({"x-access-token", token});
    r.headers.push_back({"x-webull-client-source", "sdk"});
    if(!body.empty()) r.headers.push_back({"Content-Type", "application/json"});
    for(auto &h : r.headers)            // a header value with CR / LF (a server token, an id) is refused
        if(h.second.find_first_of("\r\n") != std::string::npos) throw std::runtime_error("a request header holds a line break");
    return r;
}

}  // namespace webull
}  // namespace otr

#endif
