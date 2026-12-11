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

// broker_alpaca_test: offline tests of broker_alpaca.h (a fake transport, a scratch order map; no network, no keys).
//   osa_broker_alpaca_test            exit 0 when every check passes
//   osa_broker_alpaca_test --paper-roundtrip DIR
//                                     against the REAL Alpaca paper account of ALPACA_PAPER_KEY_ID / _SECRET: a 1 share
//                                     SPY limit buy at $1.00 (never fills), replaced to $1.01, read back, cancelled;
//                                     the order map in DIR (an extended-hours order: Alpaca refuses to replace a
//                                     regular-hours order queued outside 9:30-16:00). Prints no key or account id.
//   osa_broker_alpaca_test --paper-cancel DIR CID      cancel one test order of DIR's order map
#include <cstdio>
#include <filesystem>
#include <unistd.h>

#include "broker_alpaca.h"
#include "keystore.h"

using namespace otr;
using namespace otr::broker;
namespace fs = std::filesystem;

static int pass = 0, failn = 0;
static void check(const char *what, bool ok) {
    std::printf("%s %s\n", ok ? "ok  " : "FAIL", what);
    (ok ? pass : failn)++;
}
template <class F> static std::string throws(F f) {
    try { f(); } catch(const std::exception &e) { return e.what(); }
    return "";
}

struct Fake {
    std::vector<std::tuple<std::string, std::string, J>> sent;      // method, url, body
    std::map<std::string, std::vector<alpaca::Reply>> answers;       // "METHOD path" -> replies (front first)
    alpaca::Transport t() {
        return [this](const std::string &m, const std::string &url, const J *body) {
            sent.emplace_back(m, url, body ? *body : J());
            std::string path = url.substr(url.find(".markets") + 8);
            std::string key = m + " " + path.substr(0, path.find('?'));
            auto it = answers.find(key);
            if(it == answers.end() || it->second.empty()) { alpaca::Reply r; r.status = 404; r.body = {{"message", "not found " + key}}; return r; }
            alpaca::Reply r = it->second.front();
            it->second.erase(it->second.begin());
            return r;
        };
    }
    void on(const std::string &k, long st, J body, double ra = -1) { alpaca::Reply r; r.status = st; r.body = std::move(body); r.retry_after = ra; answers[k].push_back(r); }
};

static J order(const std::string &cid, const std::string &type, const std::string &side, const std::string &qty, J limit, J stop,
               const std::string &session = "CORE") {
    J o = {{"client_order_id", cid}, {"symbol", "ABC"}, {"order_type", type}, {"side", side}, {"quantity", qty}, {"support_trading_session", session}};
    if(!limit.is_null()) o["limit_price"] = limit;
    if(!stop.is_null()) o["stop_price"] = stop;
    return o;
}

static int roundtrip(const std::string &dir) {
    auto b = alpaca::make_broker("paper", dir, dir + "/api_settings.json", false);
    std::string cid = "osa-rt-" + std::to_string((long long)time(nullptr));
    J o = J::array({{{"client_order_id", cid}, {"symbol", "SPY"}, {"order_type", "LIMIT"}, {"side", "BUY"}, {"quantity", "1"},
                     {"limit_price", "1.00"}, {"support_trading_session", "ALL"}}});
    struct Guard { alpaca::AlpacaBroker *b; std::string cid; bool done = false;
                   ~Guard() { if(!done) try { b->cancel(cid); std::printf("cleanup: test order cancelled\n"); } catch(...) {} } } guard{b.get(), cid};
    b->preview(o, J());
    J p = b->place(o, J());
    check("paper: placed (an Alpaca order id came back)", py_truthy(get(p, "order_id")));
    J s1 = b->order(cid);
    check("paper: the order reads back working", s1["status"] == "SUBMITTED" && s1["filled_qty"] == J(0.0));
    b->replace(cid, J(), J(1.01), J());
    usleep(1500000);
    J s2 = b->order(cid);
    check("paper: replaced, the chain's newest order working", s2["status"] == "SUBMITTED" && s2["order_id"] != s1["order_id"]);
    J om = b->call("open_order_map", J::object());
    b->cancel(cid);
    guard.done = true;
    usleep(1500000);
    J s3 = b->order(cid);
    check("paper: cancelled", s3["status"] == "CANCELLED");
    std::printf("== %d passed, %d failed (paper round trip)\n", pass, failn);
    return failn ? 1 : 0;
}

int main(int argc, char **argv) {
    setvbuf(stdout, nullptr, _IONBF, 0);
    if(argc == 4 && std::string(argv[1]) == "--paper-cancel") {       // cancel one test order of the map in DIR
        try { alpaca::make_broker("paper", argv[2], std::string(argv[2]) + "/api_settings.json", false)->cancel(argv[3]); std::printf("cancelled\n"); return 0; }
        catch(const std::exception &e) { std::printf("cancel failed: %s\n", e.what()); return 1; }
    }
    if(argc == 3 && std::string(argv[1]) == "--paper-roundtrip") {
        try { return roundtrip(argv[2]); } catch(const std::exception &e) { std::printf("FAIL paper round trip: %s\n", e.what()); return 1; }
    }
    char tmpl[] = "/tmp/osa_alpaca_test.XXXXXX";
    std::string dir = mkdtemp(tmpl);
    std::vector<double> slept;
    auto sleeper = [&](double s) { slept.push_back(s); };

    // ---- translation (to_alpaca)
    J b = alpaca::to_alpaca(J::array({order("e1", "LIMIT", "BUY", "100", "2.50", J(), "ALL")}), J());
    check("limit buy in extended hours -> limit day extended_hours, qty text", b["type"] == "limit" && b["side"] == "buy" && b["qty"] == "100" &&
                                                                                 b["extended_hours"] == true && b["time_in_force"] == "day" && b["limit_price"] == "2.50");
    check("a stop outside 9:30-16:00 is refused (SESSION)", throws([] { alpaca::to_alpaca(J::array({order("s", "STOP_LOSS", "SELL", "5", J(), "1.00", "ALL")}), J()); }).find("limit orders only") != std::string::npos);
    check("the overnight session is refused", throws([] { alpaca::to_alpaca(J::array({order("n", "LIMIT", "BUY", "5", "1.00", J(), "NIGHT")}), J()); }).find("overnight") != std::string::npos);
    J oco = alpaca::to_alpaca(J::array({order("t1", "LIMIT", "SELL", "50", "3.10", J()), order("s1", "STOP_LOSS", "SELL", "50", J(), "2.40")}), "c1");
    check("an OCO exit pair -> one order_class=oco order (target parent, stop leg)",
          oco["order_class"] == "oco" && oco["take_profit"]["limit_price"] == "3.10" && oco["stop_loss"]["stop_price"] == "2.40" && oco["client_order_id"] == "t1");
    check("an OCO pair of different sizes is refused",
          throws([] { alpaca::to_alpaca(J::array({order("t", "LIMIT", "SELL", "50", "3.10", J()), order("s", "STOP_LOSS", "SELL", "40", J(), "2.40")}), "c"); }).find("same size") != std::string::npos);
    check("an unknown order type is refused", throws([] { alpaca::to_alpaca(J::array({order("x", "TRAILING", "SELL", "5", J(), J())}), J()); }).find("not supported") != std::string::npos);

    // ---- account, positions, cash
    Fake f;
    f.on("GET /v2/account", 200, {{"account_number", "PA123"}, {"cash", "1000.50"}, {"non_marginable_buying_power", "800"}, {"multiplier", "1"}, {"status", "ACTIVE"}});
    f.on("GET /v2/positions", 200, J::array({{{"symbol", "abc"}, {"qty", "10"}, {"side", "long"}}, {{"symbol", "XYZ"}, {"qty", "-5"}, {"side", "short"}}}));
    alpaca::AlpacaBroker bk("paper", dir + "/paper", f.t(), false, alpaca::Options(), {"SECRETKEY"}, sleeper);
    check("account id, CASH type (multiplier 1)", bk.account_id() == "PA123" && bk.account_type() == "CASH");
    check("settled cash = min(cash, non-marginable buying power)", bk.settled_cash() == J(800.0));
    J pos = bk.positions();
    check("positions: longs only, symbol upper", pos.size() == 1 && pos["ABC"] == J(10.0));
    size_t n0 = f.sent.size();
    bk.account();
    check("the account is cached within cache_sec", f.sent.size() == n0);

    // ---- place, order map, replace chain, fills over the chain, cancel
    f.on("POST /v2/orders", 200, {{"id", "A1"}, {"status", "new"}});
    J pr = bk.place(J::array({order("e1", "LIMIT", "BUY", "100", "2.50", J())}), J());
    check("place: our client id -> Alpaca's id, kept in the order map", pr["order_id"] == "A1" && fs::exists(dir + "/paper/order_map.json"));
    f.on("PATCH /v2/orders/A1", 200, {{"id", "A2"}});
    bk.replace("e1", J(), J(2.555), J());
    J patch = std::get<2>(f.sent.back());
    check("replace PATCHes the newest id with a new client id and the price text", std::get<1>(f.sent.back()).find("/v2/orders/A1") != std::string::npos &&
                                                                                       patch["client_order_id"] == "e1-r1" && patch["limit_price"] == "2.56");
    f.on("GET /v2/orders/A1", 200, {{"id", "A1"}, {"status", "replaced"}, {"filled_qty", "40"}, {"filled_avg_price", "2.50"}});
    f.on("GET /v2/orders/A2", 200, {{"id", "A2"}, {"status", "partially_filled"}, {"filled_qty", "20"}, {"filled_avg_price", "2.56"}});
    J st = bk.order("e1");
    check("order(): status of the newest, filled summed over the chain, price volume weighted",
          st["status"] == "PARTIAL_FILLED" && st["filled_qty"] == J(60.0) && std::fabs(st["filled_price"].get<double>() - 2.52) < 1e-9 && st["order_id"] == "A2");
    f.on("DELETE /v2/orders/A2", 204, J());
    bk.cancel("e1");
    check("cancel DELETEs the newest order (204 ok)", std::get<0>(f.sent.back()) == "DELETE" && std::get<1>(f.sent.back()).find("/v2/orders/A2") != std::string::npos);
    f.on("POST /v2/orders", 200, {{"id", "P1"}, {"legs", J::array({{{"id", "L1"}, {"type", "stop"}}})}});
    bk.place(J::array({order("t1", "LIMIT", "SELL", "50", "3.10", J()), order("s1", "STOP_LOSS", "SELL", "50", J(), "2.40")}), "c1");
    f.on("GET /v2/orders", 200, J::array({{{"id", "P1"}, {"status", "new"}, {"filled_qty", "0"}, {"legs", J::array({{{"id", "L1"}, {"status", "held"}, {"filled_qty", "0"}}})}}}));
    J om = bk.call("open_order_map", J::object());
    check("open_order_map: the OCO target and its stop leg by our ids", om.contains("t1") && om.contains("s1") && om["s1"]["order_id"] == "L1");

    // ---- errors, retries, redaction
    f.on("GET /v2/orders/ZZ", 429, J(), 1.5);
    f.on("GET /v2/orders/ZZ", 200, {{"id", "ZZ"}, {"status", "filled"}, {"filled_qty", "1"}, {"filled_avg_price", "1"}});
    slept.clear();
    {
        Fake g;
        g.on("GET /v2/orders:by_client_order_id", 200, {{"id", "ZZ"}});
        g.on("GET /v2/orders/ZZ", 429, J(), 1.5);
        g.on("GET /v2/orders/ZZ", 200, {{"id", "ZZ"}, {"status", "filled"}, {"filled_qty", "1"}, {"filled_avg_price", "1"}});
        alpaca::AlpacaBroker b2("paper", dir + "/paper2", g.t(), false, alpaca::Options(), {}, sleeper);
        J o = b2.order("lost");
        check("a read retries a 429 after Retry-After; a lost map entry is found by client id", o["status"] == "FILLED" && slept.size() == 1 && slept[0] == 1.5);
        g.on("POST /v2/orders", 503, {{"message", "down"}});
        std::string e = throws([&] { b2.place(J::array({order("q", "LIMIT", "BUY", "1", "1.00", J())}), J()); });
        check("an order is never retried (503 raised at once)", e.find("HTTP 503") != std::string::npos);
        g.on("POST /v2/orders", 403, {{"message", "forbidden key SECRETKEY"}, {"code", 40310000}});
        alpaca::AlpacaBroker b3("paper", dir + "/paper3", g.t(), false, alpaca::Options(), {"SECRETKEY"}, sleeper);
        try { b3.place(J::array({order("q", "LIMIT", "BUY", "1", "1.00", J())}), J()); check("403 raises", false); }
        catch(const BrokerError &be) { check("403 = auth class, the key redacted from the text", be.error_class() == "auth" && std::string(be.what()).find("SECRETKEY") == std::string::npos); }
    }

    // ---- read-only, live refused, modes
    alpaca::AlpacaBroker ro("paper", dir + "/ro", f.t(), true);
    check("read-only paper refuses place", throws([&] { ro.place(J::array({order("r", "LIMIT", "BUY", "1", "1.00", J())}), J()); }).find("read-only") != std::string::npos);
    alpaca::AlpacaBroker lv("live", dir + "/live", f.t(), false);
    check("live: the live host, always read-only", lv.host() == std::string(alpaca::LIVE_HOST) && lv.read_only());
    check("live refuses place / cancel / preview whatever read_only says",
          throws([&] { lv.place(J::array({order("r", "LIMIT", "BUY", "1", "1.00", J())}), J()); }).find("refused") != std::string::npos &&
              throws([&] { lv.cancel("x"); }).find("refused") != std::string::npos &&
              throws([&] { lv.preview(J::array({order("r", "LIMIT", "BUY", "1", "1.00", J())}), J()); }).find("refused") != std::string::npos);
    check("dry_run is not an Alpaca mode", throws([&] { alpaca::AlpacaBroker x("dry_run", dir, f.t()); }).find("paper or live") != std::string::npos);
    unsetenv("ALPACA_PAPER_KEY_ID");
    check("make_broker without keys names the variables, no value", throws([&] { alpaca::make_broker("paper", dir, dir + "/none.json", false); }).find("ALPACA_PAPER_KEY_ID") != std::string::npos);
    // the keys only through osa::keys::live_key() (12/10/2026, as OOA): the environment, then OSA's encrypted store
    {
        unsetenv("ALPACA_PAPER_SECRET");
        setenv("OSA_KEYS_DB", (dir + "/keys/none.ehd").c_str(), 1);
        osa::keys::reset_key_source();
        std::string e = throws([&] { alpaca::make_broker("paper", dir, dir + "/none.json", false); });
        check("no key anywhere: make_broker names the store, no value", e.find("key store") != std::string::npos && e.find("no keys database") != std::string::npos);
        if(osa::keys::KeyStore("", osa::keys::Auth()).tool_found()) {
            osa::keys::Auth a;
            a.method = osa::keys::Auth::Method::KeyFile;
            a.file = dir + "/keys/secret/osa_keys.key";
            const std::string db = dir + "/keys/osa_keys.ehd";
            osa::keys::KeyStore ks(db, a);
            std::string rk, fk, rs, fs_;
            bool made = ks.create().ok && osa::keys::record_for("ALPACA_PAPER_KEY_ID", rk, fk) && osa::keys::record_for("ALPACA_PAPER_SECRET", rs, fs_) &&
                        ks.set(rk, {{fk, "MADE-UP-STORE-ID"}}).ok && (rs == rk ? ks.set(rk, {{fk, "MADE-UP-STORE-ID"}, {fs_, "MADE-UP-STORE-SECRET"}}).ok
                                                                               : ks.set(rs, {{fs_, "MADE-UP-STORE-SECRET"}}).ok);
            check("scratch key store made (fake values)", made);
            setenv("OSA_KEYS_DB", db.c_str(), 1);
            setenv("OSA_KEYS_KEY_FILE", a.file.c_str(), 1);
            osa::keys::reset_key_source();
            std::unique_ptr<alpaca::AlpacaBroker> sb;
            std::string se = throws([&] { sb = alpaca::make_broker("paper", dir + "/store", dir + "/none.json", false); });
            check("keys not in the environment: make_broker reads them from the store through live_key()", se.empty() && sb != nullptr);
            unsetenv("OSA_KEYS_KEY_FILE");
        } else {
            std::printf("skip: no epdb_auth_tool, the store case of live_key() is not run\n");
        }
        unsetenv("OSA_KEYS_DB");
        osa::keys::reset_key_source();
    }

    // ---- quotes
    f.on("GET /v2/stocks/snapshots", 200, {{"ABC", {{"latestTrade", {{"p", 2.5}, {"t", "2026-11-18T15:30:00.5Z"}}}}}});
    J q = bk.call("quote_details", {{"symbols", J::array({"abc"})}});
    check("quote_details from the data host: price + time", q["ABC"]["price"] == J(2.5) && std::fabs(q["ABC"]["time"].get<double>() - 1795015800.5) < 1e-6 &&
                                                                std::get<1>(f.sent.back()).rfind(alpaca::DATA_HOST, 0) == 0);
    check("has: the extras this broker answers", bk.call("has", {{"name", "open_order_map"}}) == J(true) && bk.call("has", {{"name", "tradability"}}) == J(false));

    fs::remove_all(dir);
    std::printf("== %d passed, %d failed\n", pass, failn);
    return failn ? 1 : 0;
}
