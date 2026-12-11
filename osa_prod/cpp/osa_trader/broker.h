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

// broker.h: the SIP trader's broker API stack in C++: the error classes, the broker interface, the bridge to a Python
// broker API (the Webull SDK: python/osa_sip/osa_sip/broker/bridge.py) and the dry run broker.
//
// The C++ production versions of BrokerError and DryRunBroker in python/osa_sip/osa_sip/broker/base.py (the Python
// file stays the development version and the reference; tests: python/osa_sip/tests/test_trader_broker_cpp.py). The
// dry run broker keeps the same state file (dry_run_orders_<day>.json) in the same format, so a day can switch between
// the Python and the C++ trader. Every call takes and returns JSON values in the shapes the Python broker uses.

#ifndef OSA_TRADER_BROKER_H
#define OSA_TRADER_BROKER_H

#include <poll.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

#include <filesystem>
#include <fstream>
#include <sstream>

#include "market_calendar.h"
#include "trader_py.h"

namespace otr {
namespace broker {

const char *INFRA = "infra", *AUTH = "auth", *REJECT = "reject", *RATE = "rate";
const char *CLOSING_ONLY_CODE = "OPENAPI_CAN_NOT_CREATE_A_OPEN_ORDER";

struct BrokerError : std::runtime_error {
    J status;                 // HTTP status or null
    std::string code;
    J retry_after;            // seconds or null
    std::string bridge_class; // set when the bridge itself failed ('bridge')
    BrokerError(const std::string &m, J st = J(), std::string c = "") : std::runtime_error(m), status(std::move(st)), code(std::move(c)) {}
    long long st() const { return status.is_number() ? (long long)status.get<double>() : -1; }
    bool auth_failure() const { return st() == 401 || st() == 403; }
    bool rate_limited() const {
        std::string c = upper(code);
        for(const char *p : {"RATE", "TOO_MANY", "FREQUEN", "THROTTL"}) if(c.find(p) != std::string::npos) return true;
        return st() == 429;
    }
    bool closing_only() const {
        return code == CLOSING_ONLY_CODE || lower(what()).find("restricted to closing orders") != std::string::npos;
    }
    std::string error_class() const {
        if(!bridge_class.empty()) return bridge_class;
        if(auth_failure()) return AUTH;
        if(closing_only()) return REJECT;
        std::string c = upper(code);
        if(rate_limited()) return RATE;
        if(st() >= 500) return INFRA;
        bool part = false;
        for(const char *p : {"ORDER", "PRICE", "QTY", "QUANTITY", "BUYING_POWER", "INSUFFICIENT", "POSITION", "DUPLICATE", "CAN_NOT_CREATE"})
            if(c.find(p) != std::string::npos) part = true;
        if(!c.empty() && (st() == 400 || st() == 417 || st() == 422 || part)) return REJECT;
        return INFRA;
    }
};

// What every broker of the stack answers (the Python BrokerAPI, plus the Webull extras the trader uses)
class Broker {
public:
    virtual ~Broker() = default;
    virtual J account_id() = 0;
    virtual J account_type() { return J(); }
    virtual J settled_cash() = 0;
    virtual J cash_balances() = 0;
    virtual J positions() = 0;
    virtual J preview(const J &orders, const J &combo_id) = 0;
    virtual J place(const J &orders, const J &combo_id) = 0;
    virtual J replace(const std::string &cid, const J &quantity, const J &limit_price, const J &stop_price) = 0;
    virtual J cancel(const std::string &cid) = 0;
    virtual J order(const std::string &cid) = 0;
    virtual J call(const std::string &name, const J &args) {      // the extras (quotes, tradability, ...)
        throw BrokerError("this broker has no " + name);
    }
};

// ---- the bridge to a Python broker API (one child process, JSON lines both ways)
class BridgeBroker : public Broker {
public:
    // argv: e.g. {"python3", "-m", "osa_sip.broker.bridge", "--mode", "paper"}; pythonpath: python/osa_sip
    BridgeBroker(const std::vector<std::string> &argv, const std::string &pythonpath, double timeout_sec = 120)
        : timeout_(timeout_sec) {
        int in[2], out[2];
        if(pipe(in) || pipe(out)) throw BrokerError("bridge: pipe failed");
        pid_ = fork();
        if(pid_ < 0) throw BrokerError("bridge: fork failed");
        if(pid_ == 0) {
            dup2(in[0], 0);
            dup2(out[1], 1);
            ::close(in[0]); ::close(in[1]); ::close(out[0]); ::close(out[1]);
            if(!pythonpath.empty()) setenv("PYTHONPATH", pythonpath.c_str(), 1);
            std::vector<char *> a;
            for(auto &s : argv) a.push_back(const_cast<char *>(s.c_str()));
            a.push_back(nullptr);
            execvp(a[0], a.data());
            _exit(127);
        }
        ::close(in[0]);
        ::close(out[1]);
        wfd_ = in[1];
        rfd_ = out[0];
        signal(SIGPIPE, SIG_IGN);
    }
    ~BridgeBroker() override {
        if(wfd_ >= 0) ::close(wfd_);           // EOF: the bridge ends
        if(rfd_ >= 0) ::close(rfd_);
        if(pid_ > 0) {
            int st;
            for(int i = 0; i < 50; i++) { if(waitpid(pid_, &st, WNOHANG) == pid_) return; usleep(100000); }
            kill(pid_, SIGTERM);
            waitpid(pid_, &st, 0);
        }
    }
    J request(const std::string &name, const J &args) {
        J req = {{"id", ++id_}, {"call", name}, {"args", args.is_null() ? J::object() : args}};
        std::string line = dumps_compact(req) + "\n";
        size_t off = 0;
        while(off < line.size()) {
            ssize_t n = ::write(wfd_, line.data() + off, line.size() - off);
            if(n <= 0) throw BrokerError("bridge: write failed (the bridge exited?)", J(), "BRIDGE_DOWN");
            off += (size_t)n;
        }
        J r;
        while(true) {
            std::string resp = read_line();
            if(!reg::loads(resp, r) || !r.is_object()) throw BrokerError("bridge: bad answer: " + resp.substr(0, 200), J(), "BRIDGE_BAD");
            const J &rid = get(r, "id");
            // a late answer to an earlier request that timed out (review 11/20: it used to poison every later call
            // with "out of order"): dropped, the read goes on to this request's answer
            if(rid.is_number_integer() && rid.get<long long>() < id_) continue;
            if(rid != J(id_)) throw BrokerError("bridge: answer out of order", J(), "BRIDGE_BAD");
            break;
        }
        if(py_truthy(get(r, "ok"))) return get(r, "result");
        const J &e = get(r, "error");
        BrokerError err(py_str(get(e, "message")), get(e, "status"), py_truthy(get(e, "code")) ? py_str(get(e, "code")) : "");
        err.retry_after = get(e, "retry_after");
        if(eq(e, "class", "bridge")) err.bridge_class = "bridge";
        throw err;
    }
    J account_id() override { return request("account_id", J::object()); }
    J account_type() override { return request("account_type", J::object()); }
    J settled_cash() override { return request("settled_cash", J::object()); }
    J cash_balances() override { return request("cash_balances", J::object()); }
    J positions() override { return request("positions", J::object()); }
    J preview(const J &orders, const J &combo) override { return request("preview", {{"orders", orders}, {"combo_id", combo}}); }
    J place(const J &orders, const J &combo) override { return request("place", {{"orders", orders}, {"combo_id", combo}}); }
    J replace(const std::string &cid, const J &q, const J &l, const J &s) override {
        return request("replace", {{"client_order_id", cid}, {"quantity", q}, {"limit_price", l}, {"stop_price", s}});
    }
    J cancel(const std::string &cid) override { return request("cancel", {{"client_order_id", cid}}); }
    J order(const std::string &cid) override { return request("order", {{"client_order_id", cid}}); }
    J call(const std::string &name, const J &args) override { return request(name, args); }

private:
    std::string read_line() {
        while(true) {
            auto nl = buf_.find('\n');
            if(nl != std::string::npos) { std::string l = buf_.substr(0, nl); buf_.erase(0, nl + 1); return l; }
            struct pollfd p = {rfd_, POLLIN, 0};
            int rc = ::poll(&p, 1, (int)(timeout_ * 1000));
            if(rc == 0) throw BrokerError("bridge: no answer in " + fmt_g(timeout_) + " s", J(), "BRIDGE_TIMEOUT");
            if(rc < 0) throw BrokerError("bridge: poll failed", J(), "BRIDGE_DOWN");
            char tmp[65536];
            ssize_t n = ::read(rfd_, tmp, sizeof(tmp));
            if(n <= 0) throw BrokerError("bridge: the bridge exited", J(), "BRIDGE_DOWN");
            buf_.append(tmp, (size_t)n);
        }
    }
    pid_t pid_ = -1;
    int wfd_ = -1, rfd_ = -1;
    long long id_ = 0;
    double timeout_;
    std::string buf_;
};

// ---- the dry run broker: orders kept in memory (and the day's state file), filled against the cycle's prices
inline Opt f_(const J &v) {
    double d;
    if(v.is_number() || v.is_boolean()) return reg::to_float(v, "f");
    if(v.is_string() && reg::py_float_str(v.get<std::string>(), d)) return d;
    return Opt();
}

class DryRunBroker : public Broker {
public:
    DryRunBroker(double cash, const std::string &state_file, osacal::Closes closes = osacal::builtin())
        : cash_(cash), state_file_(state_file), closes_(std::move(closes)) {
        orders_ = J::object();
        prices_ = J::object();
        if(!state_file_.empty()) {
            std::ifstream f(state_file_);
            if(f) {
                std::stringstream ss;
                ss << f.rdbuf();
                J saved;
                if(reg::loads(ss.str(), saved) && saved.is_object()) {
                    if(saved.contains("orders")) orders_ = saved["orders"];
                    if(saved.contains("prices")) prices_ = saved["prices"];
                }
            }
        }
    }
    J calls = J::array();
    void update_prices(const J &prices, const std::string &now = "") {
        if(prices.is_object()) for(auto it = prices.begin(); it != prices.end(); ++it) if(py_truthy(*it)) prices_[it.key()] = *it;
        now_ = now;
        save();
    }
    J account_id() override { return "DRYRUN"; }
    J settled_cash() override { return cash_; }
    J cash_balances() override { return {{"settled", cash_}, {"unsettled", nullptr}, {"cash_balance", nullptr}}; }
    J positions() override {
        J held = J::object();
        for(auto it = orders_.begin(); it != orders_.end(); ++it) {
            const J &o = *it;
            if(!py_truthy(o["filled_qty"])) continue;
            double sign = py_str(o["side"]) == "BUY" ? 1 : -1;
            std::string sym = py_str(o["symbol"]);
            J cur = held.contains(sym) ? held[sym] : J(0);
            held[sym] = add(cur, sign, o["filled_qty"]);
        }
        J out = J::object();
        for(auto it = held.begin(); it != held.end(); ++it) if(fnum(*it, "pos") > 0) out[it.key()] = *it;
        return out;
    }
    J preview(const J &orders, const J &) override {
        J ids = J::array();
        for(const auto &o : orders) ids.push_back(o["client_order_id"]);
        calls.push_back(J::array({"preview", ids}));
        return {{"ok", true}};
    }
    J place(const J &orders, const J &combo) override {
        J ids = J::array();
        for(const auto &o : orders) ids.push_back(o["client_order_id"]);
        calls.push_back(J::array({"place", ids}));
        for(const auto &o : orders)
            if(orders_.contains(py_str(o["client_order_id"])))
                throw BrokerError("place: duplicate client_order_id " + py_str(o["client_order_id"]), J(417), "DUPLICATE");
        for(const auto &o : orders) {
            J r = o;
            r["combo"] = combo; r["status"] = "SUBMITTED"; r["filled_qty"] = 0; r["filled_price"] = nullptr;
            orders_[py_str(o["client_order_id"])] = r;
        }
        save();
        std::string first = py_str(orders[0]["client_order_id"]);
        return {{"client_order_id", first}, {"order_id", "DRY-" + first}};
    }
    J replace(const std::string &cid, const J &q, const J &l, const J &s) override {
        calls.push_back(J::array({"replace", cid}));
        if(!orders_.contains(cid)) throw RuleError("KeyError '" + cid + "'");
        J &o = orders_[cid];
        if(!q.is_null()) o["quantity"] = std::to_string((long long)fnum(q, "q"));
        if(!l.is_null()) { double v = fnum(l, "l"); o["limit_price"] = fmt(v < 1 ? "%.4f" : "%.2f", v); }
        if(!s.is_null()) { double v = fnum(s, "s"); o["stop_price"] = fmt(v < 1 ? "%.4f" : "%.2f", v); }
        save();
        return {{"client_order_id", cid}};
    }
    J cancel(const std::string &cid) override {
        calls.push_back(J::array({"cancel", cid}));
        if(orders_.contains(cid)) {
            J &o = orders_[cid];
            std::string st = py_str(o["status"]);
            if(st == "SUBMITTED" || st == "PARTIAL_FILLED") o["status"] = "CANCELLED";
        }
        save();
        return {{"client_order_id", cid}};
    }
    J order(const std::string &cid) override {
        match();
        save();
        if(!orders_.contains(cid)) return J::object();
        const J &o = orders_[cid];
        return {{"status", o["status"]}, {"filled_qty", o["filled_qty"]}, {"filled_price", o["filled_price"]}, {"order_id", "DRY-" + cid}};
    }
    const J &orders_state() const { return orders_; }
    // the Python object's other attributes the trader reaches (update_prices, the prices dict)
    J call(const std::string &name, const J &args) override {
        if(name == "update_prices") { update_prices(get(args, "prices"), get(args, "now").is_string() ? args.at("now").get<std::string>() : std::string()); return J(); }
        if(name == "attr" && get(args, "name") == J("prices")) return prices_;
        if(name == "has") { const J &n = get(args, "name"); return n == J("update_prices") || n == J("prices"); }
        return Broker::call(name, args);
    }

protected:
    // held[sym] + sign * filled_qty keeping Python's int / float result type
    static J add(const J &cur, double sign, const J &q) {
        if(cur.is_number_integer() && q.is_number_integer()) return cur.get<long long>() + (long long)sign * q.get<long long>();
        return fnum(cur, "c") + sign * fnum(q, "q");
    }
    void save() {
        if(state_file_.empty()) return;
        std::filesystem::create_directories(std::filesystem::path(state_file_).parent_path());
        std::ofstream o(state_file_);
        o << dumps_compact({{"orders", orders_}, {"prices", prices_}});
    }
    virtual void match() {
        bool core = true, night = false;
        if(!now_.empty()) {
            int m = std::stoi(now_.substr(11, 2)) * 60 + std::stoi(now_.substr(14, 2));
            int close = osacal::close_minute(now_.substr(0, 10), closes_);
            core = (570 <= m && m < close);
            night = m >= 20 * 60 || m < 4 * 60;
        }
        for(auto it = orders_.begin(); it != orders_.end(); ++it) {
            J &o = *it;
            std::string sym = py_str(o["symbol"]);
            if(py_str(o["status"]) != "SUBMITTED" || !prices_.contains(sym) || !py_truthy(prices_[sym])) continue;
            double last = fnum(prices_[sym], "last");
            std::string kind = py_str(o["order_type"]), side = py_str(o["side"]);
            std::string session = o.contains("support_trading_session") ? py_str(o["support_trading_session"]) : "CORE";
            if(!core && (kind != "LIMIT" || session != (night ? "NIGHT" : "ALL"))) continue;
            Opt limit = f_(get(o, "limit_price")), stop = f_(get(o, "stop_price"));
            bool hit = kind == "MARKET" || (kind == "LIMIT" && side == "BUY" && limit && last <= *limit) ||
                       (kind == "LIMIT" && side == "SELL" && limit && last >= *limit) ||
                       (kind == "STOP_LOSS" && stop && (side == "BUY" ? last >= *stop : last <= *stop));   // a BUY stop (short cover) triggers up
            if(kind == "LIMIT" && (side == "BUY" || side == "SELL") && !limit) throw RuleError("TypeError: comparing a price with None");
            if(kind == "STOP_LOSS" && !stop) throw RuleError("TypeError: comparing a price with None");
            if(!hit) continue;
            o["status"] = "FILLED";
            o["filled_qty"] = fnum(o["quantity"], "quantity");
            o["filled_price"] = kind == "LIMIT" ? J(*limit) : J(last);
            if(py_truthy(get(o, "combo")))
                for(auto jt = orders_.begin(); jt != orders_.end(); ++jt)
                    if(jt.key() != it.key() && get(*jt, "combo") == o["combo"] && py_str((*jt)["status"]) == "SUBMITTED")
                        (*jt)["status"] = "CANCELLED";
        }
    }
    double cash_;
    std::string state_file_, now_;
    osacal::Closes closes_;
    J orders_, prices_;
};

}  // namespace broker
}  // namespace otr

#endif
