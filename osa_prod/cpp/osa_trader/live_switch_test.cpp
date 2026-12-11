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

// live_switch_test: offline tests of live_switch.h (the switch, the confirm, halt, the gate's throttles and its log)
// on a scratch folder, with a dry-run broker standing in for the real one (no network, no key).
//   osa_live_switch_test WORK_DIR

#include <cstdio>
#include <iostream>

#include "live_switch.h"

using namespace otr;
namespace fs = std::filesystem;

static int ok = 0, bad = 0;
static void check(bool c, const std::string &what) {
    std::cout << (c ? "ok   " : "FAIL ") << what << "\n";
    (c ? ok : bad)++;
}

// A stand-in for a real broker: counts what reaches it
class CountingBroker : public broker::Broker {
public:
    int reads = 0, places = 0, orders = 0, replaces = 0, cancels = 0;
    J last;
    J account_id() override { reads++; return "ACCT-MADE-UP-1234"; }
    J settled_cash() override { reads++; return 12345.67; }
    J cash_balances() override { reads++; return J::object(); }
    J positions() override { reads++; return J::object(); }
    J preview(const J &, const J &) override { reads++; return J::object(); }
    J place(const J &o, const J &) override { places++; orders += (int)o.size(); last = o; return J{{"order_id", "x"}}; }
    J replace(const std::string &, const J &, const J &, const J &) override { replaces++; return J::object(); }
    J cancel(const std::string &) override { cancels++; return J::object(); }
    J order(const std::string &) override { reads++; return J::object(); }
};

static J order(const std::string &sym, const std::string &side, const std::string &type = "LIMIT") {
    return J{{"client_order_id", "c" + sym}, {"symbol", sym}, {"side", side}, {"order_type", type}, {"quantity", "1"}, {"limit_price", "1.00"}};
}

static std::string slurp(const std::string &p) {
    std::ifstream f(p);
    std::stringstream ss;
    ss << f.rdbuf();
    return ss.str();
}

int main(int argc, char **argv) {
    if(argc != 2) { std::cerr << "usage: osa_live_switch_test WORK_DIR\n"; return 64; }
    std::string trading = (fs::path(argv[1]) / "trading").string();
    fs::remove_all(trading);
    fs::create_directories(trading);

    // 1 live off by default, paper on by default
    for(const auto &b : live_switch::brokers()) {
        check(live_switch::level(trading, b, "live") == "off", b + ": live is off by default (no file)");
        check(live_switch::level(trading, b, "paper") == "on", b + ": paper is on by default");
    }
    bool ro = false;
    check(!live_switch::open_refusal(trading, "webull", "live", ro).empty(), "live off: the broker is never made (not even a read)");

    // 2 turning live on needs the typed confirm; down never does
    check(!live_switch::set(trading, "webull", "live", "on", "", "test", "t").empty(), "live on without a confirm: refused");
    check(!live_switch::set(trading, "webull", "live", "on", "LIVE ALPACA", "test", "t").empty(), "live on with another broker's confirm: refused");
    check(!live_switch::set(trading, "webull", "live", "on", "live webull", "test", "t").empty(), "the confirm is exact (case)");
    check(live_switch::level(trading, "webull", "live") == "off", "  still off after the refusals");
    check(!live_switch::set(trading, "webull", "live", "view", "", "test", "t").empty(), "live view without a confirm: refused");
    check(live_switch::set(trading, "webull", "live", "view", "LIVE WEBULL", "test", "t").empty(), "live view with LIVE WEBULL");
    ro = false;
    check(live_switch::open_refusal(trading, "webull", "live", ro).empty() && ro, "live view: reads only (read_only forced)");
    check(live_switch::set(trading, "webull", "live", "on", "LIVE WEBULL", "test", "t").empty(), "live on with LIVE WEBULL");
    check(live_switch::level(trading, "webull", "live") == "on", "  webull live is on");
    check(live_switch::level(trading, "alpaca", "live") == "off", "  alpaca live is still off (per broker)");
    check(live_switch::set(trading, "webull", "live", "view", "", "test", "t").empty(), "on -> view needs no confirm");
    check(live_switch::set(trading, "webull", "live", "off", "", "test", "t").empty(), "view -> off needs no confirm");
    check(live_switch::set(trading, "webull", "paper", "off", "", "test", "t").empty(), "paper off needs no confirm");
    check(!live_switch::set(trading, "webull", "paper", "on", "", "test", "t").empty(), "paper on again needs PAPER WEBULL");
    check(live_switch::set(trading, "webull", "paper", "on", "PAPER WEBULL", "test", "t").empty(), "paper on with PAPER WEBULL");
    check(!live_switch::set(trading, "ibkr", "live", "on", "LIVE IBKR", "test", "t").empty(), "an unknown broker is refused");
    check(!live_switch::set(trading, "webull", "paper", "view", "PAPER WEBULL", "test", "t").empty(), "paper has no view");

    // 3 the gated broker: live off sends nothing, view reads only, on sends through the throttles
    {
        auto *inner = new CountingBroker;
        live_switch::GatedBroker g(std::unique_ptr<broker::Broker>(inner), trading, "webull", "live");
        bool refused = false;
        try { g.account_id(); } catch(const live_switch::GateRefused &) { refused = true; }
        check(refused && inner->reads == 0, "live off: a read is refused before the broker");
        refused = false;
        try { g.place(J::array({order("AAA", "BUY")}), J()); } catch(const live_switch::GateRefused &) { refused = true; }
        check(refused && inner->places == 0, "live off: an order is refused before the broker");
        live_switch::set(trading, "webull", "live", "view", "LIVE WEBULL", "test", "t");
        check(g.account_id() == J("ACCT-MADE-UP-1234") && inner->reads == 1, "live view: a read goes through");
        refused = false;
        try { g.place(J::array({order("AAA", "BUY")}), J()); } catch(const live_switch::GateRefused &e) { refused = std::string(e.what()).find("view only") != std::string::npos; }
        check(refused && inner->places == 0, "live view: an order is refused");
        bool cancelled = false;
        try { g.cancel("c1"); cancelled = true; } catch(const live_switch::GateRefused &) {}
        check(cancelled && inner->cancels == 1, "live view: a cancel still goes (PI2-1: OSA can cancel its own working orders)");
        refused = false;
        try { g.replace("c1", J("1"), J(), J("0.90")); } catch(const live_switch::GateRefused &) { refused = true; }
        check(refused && inner->replaces == 0, "live view: a stop replace is refused (only cancels pass the switch)");
        live_switch::set(trading, "webull", "live", "off", "", "test", "t");
        cancelled = false;
        try { g.cancel("c2"); cancelled = true; } catch(const live_switch::GateRefused &) {}
        check(cancelled && inner->cancels == 2, "live off: a cancel still goes");
        refused = false;
        try { g.place(J::array({order("AAA", "SELL", "STOP_LOSS")}), J()); } catch(const live_switch::GateRefused &) { refused = true; }
        check(refused && inner->places == 0, "live off: a protective stop (a new order) is refused");
        live_switch::set(trading, "webull", "live", "view", "LIVE WEBULL", "test", "t");
        live_switch::set(trading, "webull", "live", "on", "LIVE WEBULL", "test", "t");
        J r = g.place(J::array({order("AAA", "BUY")}), J());
        check(inner->places == 1 && !inner->last[0].contains("osa_open"), "live on: an order goes through (the osa_open mark is not sent)");
    }

    // 4 throttles: a burst stops at the per-minute limit (every order, closes too), opening orders a day
    {
        live_switch::Limits l = live_switch::default_limits("live"), p = live_switch::default_limits("paper");
        check(l.per_min < p.per_min && l.per_day < p.per_day, "live limits are tighter than paper");
        double now = 1.8e9;
        auto *inner = new CountingBroker;
        live_switch::GatedBroker g(std::unique_ptr<broker::Broker>(inner), trading, "alpaca", "paper", [&now] { return now; });
        int sent = 0, refused = 0;
        for(int i = 0; i < p.per_min + 10; i++) {      // limit replaces of entries (not risk-reducing)
            try { g.replace("E" + std::to_string(i), J("1"), J("1.00"), J()); sent++; }
            catch(const live_switch::GateRefused &e) { refused++; }
        }
        check(sent == p.per_min && refused == 10, "paper burst of entry replaces: " + std::to_string(sent) + " sent, " + std::to_string(refused) +
                                                      " refused at " + std::to_string(p.per_min) + " a minute");
        // PI2-2: risk-reducing orders over the limit are counted but never refused
        bool cr = true;
        try { g.cancel("x"); } catch(const live_switch::GateRefused &) { cr = false; }
        check(cr && inner->cancels == 1, "  a cancel over the minute limit still goes (risk-reducing)");
        bool sr = true;
        try { g.replace("st", J("1"), J(), J("0.95")); } catch(const live_switch::GateRefused &) { sr = false; }
        check(sr, "  a stop replace over the minute limit still goes");
        bool ps = true;
        try { g.place(J::array({order("P1", "SELL", "STOP_LOSS"), order("P1", "SELL", "LIMIT")}), J()); } catch(const live_switch::GateRefused &) { ps = false; }
        check(ps, "  a protective stop + target (no opening order) over the limit still goes");
        bool tr = true;
        try { g.replace("cP1", J("1"), J("1.10"), J()); } catch(const live_switch::GateRefused &) { tr = false; }
        check(tr, "  a limit replace of an order placed as a closing one still goes");
        bool ob = false;
        try { g.place(J::array({order("OB", "BUY")}), J()); } catch(const live_switch::GateRefused &e) { ob = std::string(e.what()).find("throttle") != std::string::npos; }
        check(ob, "  an opening buy over the minute limit is refused");
        now += 61;
        bool after = true;
        try { g.place(J::array({order("Z", "SELL")}), J()); } catch(const live_switch::GateRefused &) { after = false; }
        check(after, "  a minute later orders go again");
        // opening orders a day: one a minute so the minute limit never binds
        int opens = 0, oref = 0;
        std::string why;
        for(int i = 0; i < p.per_day + 3; i++) {
            now += 61;
            try { g.place(J::array({order("O" + std::to_string(i), "BUY")}), J()); opens++; }
            catch(const live_switch::GateRefused &e) { oref++; why = e.what(); }
        }
        check(opens == p.per_day && oref == 3 && why.find("opening orders today") != std::string::npos,
              "opening orders stop at " + std::to_string(p.per_day) + " a day (" + std::to_string(oref) + " refused)");
        now += 61;
        bool stop_ok = true;
        try { g.place(J::array({order("O1", "SELL", "STOP_LOSS")}), J()); } catch(const live_switch::GateRefused &) { stop_ok = false; }
        check(stop_ok, "  a closing order still goes after the day's opening limit");
        bool cover_ok = true;
        try { J o = order("SH", "BUY", "LIMIT"); o["osa_open"] = false; g.place(J::array({o}), J()); } catch(const live_switch::GateRefused &) { cover_ok = false; }
        check(cover_ok, "  a buy marked osa_open false (a cover) is not an opening order");
        check(live_switch::opening(order("A", "SHORT")) && !live_switch::opening(order("A", "BUY", "STOP_LOSS")) && !live_switch::opening(order("A", "SELL")),
              "opening(): a short sale opens, a buy stop and a sell do not");
    }
    {   // live burst: the live limit
        live_switch::set(trading, "tradestation", "live", "on", "LIVE TRADESTATION", "test", "t");
        live_switch::Limits l = live_switch::default_limits("live");
        double now = 1.9e9;
        auto *inner = new CountingBroker;
        live_switch::GatedBroker g(std::unique_ptr<broker::Broker>(inner), trading, "tradestation", "live", [&now] { return now; });
        int sent = 0;
        for(int i = 0; i < l.per_min + 5; i++) {
            try { g.replace("c" + std::to_string(i), J("1"), J("1.00"), J()); sent++; } catch(const live_switch::GateRefused &) {}
        }
        check(sent == l.per_min && inner->replaces == l.per_min, "live burst of replaces stops at " + std::to_string(l.per_min) + " a minute");
    }
    {   // the person's own limits in the file (their copy, their risk): read, flagged looser
        J doc = live_switch::read_doc(trading);
        doc["limits"]["live"] = J{{"max_orders_minute", 999}, {"max_opening_orders_day", 3}};
        live_switch::write_doc(trading, doc);
        live_switch::Limits l = live_switch::limits(live_switch::read_doc(trading), "live");
        check(l.per_min == 999 && l.per_day == 3, "the file's own limits are used");
        check(py_truthy(live_switch::status(trading)["limits"]["live"]["looser_than_default"]), "  a looser limit is flagged in status");
        doc.erase("limits");
        live_switch::write_doc(trading, doc);
    }

    // 5 halt: every switch off at once, no confirm, logged; paper with --mode all
    {
        live_switch::set(trading, "webull", "live", "on", "LIVE WEBULL", "test", "t");
        live_switch::set(trading, "schwab", "live", "view", "LIVE SCHWAB", "test", "t");
        J ch = live_switch::halt(trading, "all", "live", "test", "unit halt");
        bool all_off = true;
        for(const auto &b : live_switch::brokers()) if(live_switch::level(trading, b, "live") != "off") all_off = false;
        check(all_off && ch.size() >= 3, "halt --mode live: every live switch off (" + std::to_string(ch.size()) + " turned off)");
        check(live_switch::level(trading, "webull", "paper") == "on", "  paper untouched by a live halt");
        live_switch::halt(trading, "all", "all", "test", "unit halt all");
        bool paper_off = true;
        for(const auto &b : live_switch::brokers()) if(live_switch::level(trading, b, "paper") != "off") paper_off = false;
        check(paper_off, "halt --mode all: every paper switch off too");
        auto *inner = new CountingBroker;
        live_switch::GatedBroker g(std::unique_ptr<broker::Broker>(inner), trading, "webull", "paper");
        bool refused = false, cancelled = false;
        try { g.place(J::array({order("AAA", "BUY")}), J()); } catch(const live_switch::GateRefused &) { refused = true; }
        try { g.cancel("c1"); cancelled = true; } catch(const live_switch::GateRefused &) {}
        check(refused && cancelled && inner->places == 0 && inner->cancels == 1, "paper halted: no new order, a cancel still goes");
        std::string log = slurp(live_switch::log_path(trading));
        check(log.find("\"action\":\"halt\"") != std::string::npos && log.find("unit halt all") != std::string::npos, "the halts are in the switch log");
    }

    // 5b the kill path (PI2-1): made at live off, reads and cancels pass, a new order (a flatten sell too) is refused
    {
        std::string kt = (fs::path(argv[1]) / "kill_trading").string();
        fs::remove_all(kt);
        auto *inner = new CountingBroker;
        live_switch::GatedBroker g(std::unique_ptr<broker::Broker>(inner), kt, "webull", "live", nullptr, true);
        bool read = true, cancelled = true, refused = false;
        try { g.order("c1"); } catch(const live_switch::GateRefused &) { read = false; }
        try { g.cancel("c1"); } catch(const live_switch::GateRefused &) { cancelled = false; }
        std::string why;
        try { g.place(J::array({order("AAA", "SELL")}), J()); } catch(const live_switch::GateRefused &e) { refused = true; why = e.what(); }
        check(read && cancelled && inner->cancels == 1, "kill path, live off: the order read and the cancel go");
        check(refused && inner->places == 0 && why.find("the kill cancels working orders") != std::string::npos,
              "kill path, live off: a flatten sell is refused with the kill's own message");
        bool ro = false;
        check(!live_switch::open_refusal(kt, "webull", "live", ro).empty(), "  live off still refuses every other broker (open_refusal)");
    }
    // 5c the gate fails closed for opening orders when it cannot lock / log (PI2-5); risk-reducing orders still go
    {
        std::string bt = (fs::path(argv[1]) / "bad_trading").string();
        fs::remove_all(bt);
        fs::create_directories(bt);
        { std::ofstream f((fs::path(bt) / "gate").string()); f << "not a folder\n"; }      // gate/<day>.jsonl can't be made
        auto *inner = new CountingBroker;
        live_switch::GatedBroker g(std::unique_ptr<broker::Broker>(inner), bt, "webull", "paper");
        bool refused = false, cancelled = true, stop = true;
        try { g.place(J::array({order("AAA", "BUY")}), J()); } catch(const live_switch::GateRefused &e) { refused = std::string(e.what()).find("the gate cannot") != std::string::npos; }
        try { g.cancel("c1"); } catch(const live_switch::GateRefused &) { cancelled = false; }
        try { g.place(J::array({order("AAA", "SELL", "STOP_LOSS")}), J()); } catch(const live_switch::GateRefused &) { stop = false; }
        check(refused && inner->places == 1, "gate log unwritable: an opening buy is refused (fails closed)");
        check(cancelled && stop && inner->cancels == 1, "  a cancel and a protective stop still go");
    }

    // 6 the logs hold the order and the gate's answer, never a key, an account number or a balance
    {
        ::setenv("WEBULL_LIVE_APP_KEY", "MADE-UP-KEY-VALUE-XYZ", 1);
        std::string all;
        for(const auto &e : fs::recursive_directory_iterator(trading))
            if(e.is_regular_file() && e.path().extension() == ".jsonl") all += slurp(e.path().string());
        check(!all.empty() && all.find("\"answer\":\"sent\"") != std::string::npos && all.find("refused: throttle") != std::string::npos,
              "the gate log has the orders and the answers");
        check(all.find("MADE-UP-KEY-VALUE-XYZ") == std::string::npos && all.find("ACCT-MADE-UP-1234") == std::string::npos &&
                  all.find("12345.67") == std::string::npos && all.find("account") == std::string::npos && all.find("cash") == std::string::npos &&
                  all.find("balance") == std::string::npos,
              "no key, account number or balance in any log");
        ::unsetenv("WEBULL_LIVE_APP_KEY");
    }

    std::cout << "live switch: " << ok << " ok, " << bad << " failed\n";
    return bad ? 1 : 0;
}
