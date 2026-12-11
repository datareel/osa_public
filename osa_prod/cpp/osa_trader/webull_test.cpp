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

// webull_test: the C++ Webull broker against the Python SDK broker it replaced (11/20), offline.
//   webull_test sign FIXTURE_DIR          every request the SDK built (sdk_capture.json: fake key / secret, fixed time and
//                                         nonce) rebuilt by webull_sign.h: URL, body, x- headers and signature equal
//   webull_test broker FIXTURE_DIR N WORK the broker on scripted HTTP answers (broker_scriptN.json) answers every call
//                                         as the Python broker did (broker_expectedN.json, recorded from python/osa_webull
//                                         through bridge.answer), and sends the same requests (method, URL, body, category,
//                                         x-version). WORK: an empty scratch folder (rate files). The 2FA token goes to a
//                                         test store in memory (session_tokens::memory_store), never a file.
//   webull_test tokens WORK               the 2FA token at rest (owner 12/10/2026): a plain token.txt refused unread with no
//                                         call sent; a store that cannot be read stops before /auth/tokens/create; the saved
//                                         token is sent and a refreshed one written back; an unchanged one not rewritten; no
//                                         token file anywhere; a live mode with keys from the real environment refused
//                                         without the owner's record (a test binary has none) and the keys unset.
// Exit 0 all equal, 1 a difference, 64 usage. Never a network call, never a real key.
#include "settings.h"
#include "broker_webull.h"

#include <iostream>

using namespace otr;
using namespace otr::broker;
namespace fs = std::filesystem;
using otr::webull::Pairs;

static J load(const std::string &p) { std::ifstream f(p); std::stringstream ss; ss << f.rdbuf(); J j; if(!reg::loads(ss.str(), j)) { std::cerr << "cannot read " << p << "\n"; std::exit(64); } return j; }
static std::string pct_dec(const std::string &s) {
    std::string o;
    for(size_t i = 0; i < s.size(); i++) {
        if(s[i] == '%' && i + 2 < s.size()) { o += (char)std::stoi(s.substr(i + 1, 2), nullptr, 16); i += 2; }
        else if(s[i] == '+') o += ' ';
        else o += s[i];
    }
    return o;
}
static int sign_test(const std::string &dir) {
    J cap = load(dir + "/sdk_capture.json");
    int ok = 0, bad = 0;
    for(auto &r : cap) {
        if(!r.contains("url")) continue;
        std::string url = r["url"], host = "api.sandbox.webull.com";
        std::string rest = url.substr(8 + host.size()), path = rest.substr(0, rest.find('?'));
        Pairs q;
        if(rest.find('?') != std::string::npos) {
            std::string qs = rest.substr(rest.find('?') + 1);
            for(size_t p = 0; p <= qs.size();) {
                size_t a = qs.find('&', p);
                if(a == std::string::npos) a = qs.size();
                std::string kv = qs.substr(p, a - p);
                size_t e = kv.find('=');
                q.push_back({pct_dec(kv.substr(0, e)), pct_dec(kv.substr(e + 1))});
                p = a + 1;
            }
        }
        const J &h = r["headers"];
        Pairs extra;
        if(h.contains("category")) extra.push_back({"category", h["category"]});
        auto c = otr::webull::build(r["method"], host, path, q, r["body"].is_string() ? r["body"].get<std::string>() : "", "APPKEY1234", "SECRET5678",
                                    h.contains("x-access-token") ? h["x-access-token"].get<std::string>() : "", extra, "2026-11-20T09:00:00Z",
                                    "11111111-2222-3333-4444-555555555555", "", h["x-version"]);
        bool same = c.url == url;
        for(auto &kv : c.headers) {
            if(kv.first == "User-Agent" || kv.first == "Accept-Encoding" || kv.first == "Accept") continue;
            if(!h.contains(kv.first) || h[kv.first] != kv.second) same = false;
        }
        std::cout << (same ? "ok   sign " : "FAIL sign ") << py_str(r["call"]) << "\n";
        (same ? ok : bad)++;
    }
    std::cout << "webull sign parity: " << ok << " equal, " << bad << " differ\n";
    return bad ? 1 : 0;
}
static int broker_test(const std::string &dir, const std::string &n, const std::string &work) {
    J script = load(dir + "/broker_script" + n + ".json"), want = load(dir + "/broker_expected" + n + ".json");
    J queue = script["responses"], sent = J::array();
    auto http = [&](const otr::webull::Request &rq) {
        std::string rest = rq.url.substr(rq.url.find('/', 8)), path = rest.substr(0, rest.find('?'));
        J cat, ver;
        for(auto &h : rq.headers) { if(h.first == "category") cat = h.second; if(h.first == "x-version") ver = h.second; }
        sent.push_back({{"method", rq.method}, {"url", rq.url}, {"body", rq.body.empty() ? J() : J(rq.body)}, {"category", cat}, {"x-version", ver}});
        J &q = queue[rq.method + " " + path];
        webull_api::Reply r;
        if(!q.is_array() || q.empty()) { r.status = 404; r.body = "{}"; return r; }
        J a = q[0];
        if(q.size() > 1) q.erase(q.begin());
        r.status = a[0].get<long>();
        r.body = a[1].dump();
        return r;
    };
    std::map<std::string, std::string> envs = {{"WEBULL_PAPER_APP_KEY", "APPKEY1234"}, {"WEBULL_PAPER_APP_SECRET", "SECRET5678"},
                                               {"WEBULL_LIVE_APP_KEY", "APPKEY1234"}, {"WEBULL_LIVE_APP_SECRET", "SECRET5678"},
                                               {"WEBULL_LIVE_ACCOUNT_ID", "LIVE1"}, {"WEBULL_OPENAPI_TOKEN_DIR", work + "/token"}};
    auto env = [&](const char *k) { auto it = envs.find(k); return it == envs.end() ? std::string() : it->second; };
    auto store = std::make_shared<std::map<std::string, std::string>>();
    webull_api::WebullBroker b(script.value("mode", std::string("paper")), work + "/trading", false, http, env, session_tokens::memory_store(store));
    int i = 0, ok = 0, bad = 0;
    for(auto &c : script["calls"]) {
        std::string name = c[0];
        J args = c[1], ans = {{"id", i}};
        try {
            J res;
            if(name == "account_id") res = b.account_id();
            else if(name == "account_type") res = b.account_type();
            else if(name == "settled_cash") res = b.settled_cash();
            else if(name == "cash_balances") res = b.cash_balances();
            else if(name == "positions") res = b.positions();
            else if(name == "order") res = b.order(args["client_order_id"]);
            else if(name == "preview") res = b.preview(args["orders"], args["combo_id"]);
            else if(name == "place") res = b.place(args["orders"], args["combo_id"]);
            else if(name == "replace") res = b.replace(args["client_order_id"], args["quantity"], args["limit_price"], args["stop_price"]);
            else if(name == "cancel") res = b.cancel(args["client_order_id"]);
            else res = b.call(name, args);
            ans["ok"] = true;
            ans["result"] = res;
        } catch(const BrokerError &e) {
            ans["ok"] = false;
            ans["error"] = {{"message", e.what()}, {"status", e.status}, {"code", e.code}, {"class", e.error_class()}, {"auth_failure", e.auth_failure()},
                            {"rate_limited", e.rate_limited()}, {"closing_only", e.closing_only()}, {"retry_after", e.retry_after}};
        }
        std::string got = ans.dump();
        for(size_t p; (p = got.find(work)) != std::string::npos;) got.replace(p, work.size(), "<WORK>");
        nlohmann::json g = nlohmann::json::parse(got), w = nlohmann::json(want["answers"][i]);     // key order free
        bool same = g == w;
        std::cout << (same ? "ok   " : "FAIL ") << name << (same ? "" : "\n  want " + w.dump() + "\n  got  " + g.dump()) << "\n";
        (same ? ok : bad)++;
        i++;
    }
    nlohmann::json gs = nlohmann::json::parse(sent.dump()), ws = nlohmann::json(want["sent"]);
    bool same = gs == ws;
    std::cout << (same ? "ok   " : "FAIL ") << "the requests sent (" << sent.size() << ")\n";
    (same ? ok : bad)++;
    // the 2FA token is in the store, not in a file (the old token dir and the runtime folder hold no token.txt)
    std::string mode = script.value("mode", std::string("paper"));
    bool at_rest = (*store)["webull/" + mode + "/token"] == "TOKEN9\n1795000000000\nNORMAL" &&
                   !fs::exists(work + "/token/token.txt") && !fs::exists(work + "/trading/webull/" + mode + "/token/token.txt");
    std::cout << (at_rest ? "ok   " : "FAIL ") << "the 2FA token in the store, no token file\n";
    (at_rest ? ok : bad)++;
    std::cout << "webull broker parity " << n << ": " << ok << " equal, " << bad << " differ\n";
    return bad ? 1 : 0;
}
static int tokens_test(const std::string &work) {
    int ok = 0, bad = 0;
    auto check = [&](bool c, const std::string &what) { std::cout << (c ? "ok   " : "FAIL ") << what << "\n"; (c ? ok : bad)++; };
    std::vector<std::string> sent;
    J token_body;
    std::string create_status = "NORMAL", create_token = "TOKEN-NEW";
    auto http = [&](const otr::webull::Request &rq) {
        std::string path = rq.url.substr(rq.url.find('/', 8));
        path = path.substr(0, path.find('?'));
        sent.push_back(rq.method + " " + path);
        webull_api::Reply r;
        r.status = 200;
        if(path == "/openapi/config") r.body = R"({"token_check_enabled": true})";
        else if(path == "/auth/tokens/create") {
            token_body = rq.body.empty() ? J() : J(rq.body);
            r.body = J({{"token", create_token}, {"expires", 1795000000000LL}, {"status", create_status}}).dump();
        } else if(path == "/trading/accounts/list") r.body = R"([{"account_id": "ACC1", "account_type": "CASH"}])";
        else { r.status = 404; r.body = "{}"; }
        return r;
    };
    std::map<std::string, std::string> envs = {{"WEBULL_PAPER_APP_KEY", "APPKEY1234"}, {"WEBULL_PAPER_APP_SECRET", "SECRET5678"},
                                               {"WEBULL_OPENAPI_TOKEN_DIR", work + "/token"}};
    auto env = [&](const char *k) { auto it = envs.find(k); return it == envs.end() ? std::string() : it->second; };
    auto store = std::make_shared<std::map<std::string, std::string>>();
    auto err_of = [](webull_api::WebullBroker &b) { try { b.account_id(); return std::string(); } catch(const BrokerError &e) { return std::string(e.what()); } };

    // 1 a plain token.txt from before: refused unread, nothing sent, the migration named
    fs::create_directories(work + "/token");
    { std::ofstream f(work + "/token/token.txt"); f << "MADE-UP-PLAIN\n1795000000000\nNORMAL\n"; }
    {
        webull_api::WebullBroker b("paper", work + "/trading", false, http, env, session_tokens::memory_store(store));
        std::string e = err_of(b);
        check(e.find("ERROR_PLAIN_TOKEN") != std::string::npos && e.find("osa_webull_2fa_migrate.sh") != std::string::npos, "a plain token.txt is refused and names the migration");
        check(sent.empty(), "nothing sent while a plain token file is there");
        check(e.find("MADE-UP-PLAIN") == std::string::npos, "the plain token is never read");
    }
    fs::remove(work + "/token/token.txt");

    // 2 a store that cannot be read: stops after /openapi/config, before Webull is asked for a token
    sent.clear();
    {
        session_tokens::Store broken;
        broken.get = [](const std::string &, std::string &, std::string &why) { why = "locked (made up)"; return false; };
        broken.put = [](const std::string &, const std::string &, std::string &) { return false; };
        webull_api::WebullBroker b("paper", work + "/trading", false, http, env, broken);
        std::string e = err_of(b);
        check(e.find("ERROR_LOAD_TOKEN") != std::string::npos, "a locked store stops the start (ERROR_LOAD_TOKEN)");
        check(sent.size() == 1 && sent[0] == "GET /openapi/config", "no /auth/tokens/create when the store cannot be read");
    }

    // 3 the saved token is sent; the refreshed one goes back to the store
    sent.clear();
    (*store)["webull/paper/token"] = "TOKEN-SAVED\n1700000000000\nNORMAL";
    {
        webull_api::WebullBroker b("paper", work + "/trading", false, http, env, session_tokens::memory_store(store));
        std::string e = err_of(b);
        check(e.empty(), "the start with a saved token");
        check(token_body == J(R"({"token":"TOKEN-SAVED"})"), "the saved token is sent to /auth/tokens/create");
        check((*store)["webull/paper/token"] == "TOKEN-NEW\n1795000000000\nNORMAL", "the refreshed token is written back to the store");
    }
    // 4 an unchanged token is not rewritten
    {
        int puts = 0;
        session_tokens::Store counting = session_tokens::memory_store(store);
        auto inner = counting.put;
        counting.put = [&puts, inner](const std::string &r, const std::string &v, std::string &w) { puts++; return inner(r, v, w); };
        webull_api::WebullBroker b("paper", work + "/trading", false, http, env, counting);
        err_of(b);
        check(puts == 0, "an unchanged token is not written again");
    }
    // 5 no token file anywhere: the old token dir, the trading dir, the lock folder in memory (token.lock only)
    // (the rate files stay on disk: no token in them)
    bool files = false;
    auto holds_token = [](const fs::path &p) {
        std::ifstream f(p);
        std::stringstream ss;
        ss << f.rdbuf();
        return p.filename() == "token.txt" || ss.str().find("TOKEN-") != std::string::npos;
    };
    for(const std::string &d : {work + "/token", work + "/trading"})
        if(fs::exists(d)) for(auto &x : fs::recursive_directory_iterator(d)) if(x.is_regular_file() && holds_token(x.path())) files = true;
    std::string rt = std::getenv("OSA_RUNTIME_DIR") ? std::getenv("OSA_RUNTIME_DIR") : "";
    bool lock_only = true;
    if(!rt.empty() && fs::exists(rt)) for(auto &x : fs::recursive_directory_iterator(rt)) if(x.is_regular_file() && x.path().filename() != "token.lock") lock_only = false;
    check(!files && lock_only, "no token file on disk or in memory (token.lock only)");
    if(!rt.empty()) check((fs::status(rt + "/webull/paper").permissions() & fs::perms::all) == fs::perms::owner_all, "the lock folder is mode 700");

    // 6 live with keys from the real environment: no owner's record any more (12/10/2026); the live switch decides.
    // Off (no trading/live_switches.json): refused before any call. View: reads only, an order refused.
    ::setenv("WEBULL_LIVE_APP_KEY", "MADE-UP-LIVE-KEY", 1);
    ::setenv("WEBULL_LIVE_APP_SECRET", "MADE-UP-LIVE-SECRET", 1);
    ::setenv("WEBULL_LIVE_ACCOUNT_ID", "LIVE1", 1);
    sent.clear();
    {
        webull_api::WebullBroker b("live", work + "/trading", false, http, nullptr, session_tokens::memory_store(store));
        std::string e = err_of(b);
        check(e.find("live switch is off") != std::string::npos && e.find("MADE-UP") == std::string::npos, "live refused while the live switch is off");
        check(sent.empty(), "live switch off: nothing sent, not even a read");
    }
    {
        std::string why = live_switch::set(work + "/trading", "webull", "live", "view", "LIVE WEBULL", "test", "webull_test");
        check(why.empty(), "live switch set to view with its confirm");
        webull_api::WebullBroker b("live", work + "/trading", false, http, nullptr, session_tokens::memory_store(store));
        sent.clear();
        std::string pe;
        try { b.place(J::array({J{{"client_order_id", "x1"}, {"symbol", "AAA"}, {"side", "BUY"}, {"order_type", "LIMIT"}, {"quantity", "1"}, {"limit_price", "1.00"}}}), J()); }
        catch(const std::exception &ex) { pe = ex.what(); }
        check(pe.find("read-only") != std::string::npos && pe.find("live switch is not on") != std::string::npos, "live view: an order is refused (read-only)");
        live_switch::halt(work + "/trading", "all", "all", "test", "webull_test");
    }
    for(const char *v : {"WEBULL_LIVE_APP_KEY", "WEBULL_LIVE_APP_SECRET", "WEBULL_LIVE_ACCOUNT_ID"}) ::unsetenv(v);
    std::cout << "webull 2FA token at rest: " << ok << " ok, " << bad << " failed\n";
    return bad ? 1 : 0;
}

int main(int argc, char **argv) {
    std::string cmd = argc > 1 ? argv[1] : "";
    if(cmd == "tokens" && argc == 3) return tokens_test(argv[2]);
    if(cmd == "sign" && argc == 3) return sign_test(argv[2]);
    if(cmd == "broker" && argc == 5) return broker_test(argv[2], argv[3], argv[4]);
    std::cerr << "usage: webull_test sign DIR | broker DIR N WORK | tokens WORK\n";
    return 64;
}
