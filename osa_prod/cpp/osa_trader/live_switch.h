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

// live_switch.h: the safeguards between the trader and a real broker (12/10/2026; docs/safeguards.md).
//
//   - The switch, per broker and mode, in the data folder: $OSA_DATA/trading/live_switches.json
//       live:  off (the default: nothing is sent to the live host, not even a read)
//              view (read-only calls: account, positions, quotes; no order)
//              on   (orders)
//       paper: on (the default) | off (no new order or replace; a cancel still goes)
//     Turning a switch up (off -> view -> on) needs the typed confirm "LIVE <BROKER>" (paper: "PAPER <BROKER>");
//     turning it down never does. Every change is a line in trading/live_switch_log.jsonl.
//   - halt(): the switch-level kill switch: every matching switch off at once, one save, one log line, no confirm.
//   - Gate / GatedBroker: every order the trader, the manual tickets, the short book or a flatten sends to a real
//     broker goes through admit(): the switch, then the throttles (per minute on every order: places, replaces and
//     cancels, closes too; per day on opening orders), live tighter than paper. A risk-reducing order (a cancel, a
//     stop replace, a place with no opening order: a protective stop, a closing sell) is counted but never refused
//     by the throttle, and a cancel passes the switch at every level (review 12/10 PI2-1/PI2-2: after a halt OSA
//     must still be able to cancel its own working orders); a new order never passes a switch that is not on. Each answer is one line in
//     trading/gate/<day>.jsonl: the time, broker, mode, what, how many, the symbols and the gate's answer. Never a
//     key, an account number or a balance (no telemetry: the file stays on this computer).
//
// The trader's own order caps (order_guard.h: order_cap_per_min, max_orders_per_day, ...) still apply inside; these
// are the hard backstop that no core setting changes.

#ifndef OSA_TRADER_LIVE_SWITCH_H
#define OSA_TRADER_LIVE_SWITCH_H

#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

#include <ctime>
#include <filesystem>
#include <fstream>
#include <functional>
#include <map>
#include <memory>
#include <sstream>
#include <string>
#include <vector>

#include "broker.h"
#include "trader_py.h"

namespace otr {
namespace live_switch {

namespace fs = std::filesystem;

// The throttle defaults: true in the private osa_prod (the production numbers, measured from its paper order logs:
// docs/safeguards.md), false in the published copy (osa_public's osa_prod_staging_sync.sh turns it false).
inline constexpr bool PROD_LIMITS = false;

// Open question 8.1 (AI cores live), decided 12/10/2026 (the owner: the same key setup as OOA and OCA): Option B =
// true: any core, an AI (agent) core included, may go live on the user's own account behind the same live switch,
// typed confirm, limits, throttles and kill switch. To flip back to Option A (an AI core trades virtual / paper
// only and the live gate refuses it), set this one line false.
inline constexpr bool AI_CORES_MAY_TRADE_LIVE = true;

inline const char *FILE_NAME = "live_switches.json";
inline const char *LOG_NAME = "live_switch_log.jsonl";

inline const std::vector<std::string> &brokers() {
    static const std::vector<std::string> b = {"webull", "alpaca", "schwab", "tradestation"};
    return b;
}
inline bool known_broker(const std::string &api) {
    for(const auto &b : brokers()) if(b == api) return true;
    return false;
}

struct Limits {
    long long per_min = 0;      // every order (place, replace, cancel) in any 60 s
    long long per_day = 0;      // opening orders a day
};

inline Limits default_limits(const std::string &mode) {
    if(mode == "live") return PROD_LIMITS ? Limits{20, 60} : Limits{5, 20};
    return PROD_LIMITS ? Limits{60, 200} : Limits{30, 150};
}

inline std::string path(const std::string &trading) { return (fs::path(trading) / FILE_NAME).string(); }
inline std::string log_path(const std::string &trading) { return (fs::path(trading) / LOG_NAME).string(); }
inline std::string gate_dir(const std::string &trading) { return (fs::path(trading) / "gate").string(); }

inline std::string local_time(const char *fmt, time_t t = 0) {
    if(!t) t = std::time(nullptr);
    struct tm tmv;
    localtime_r(&t, &tmv);
    char buf[64];
    std::strftime(buf, sizeof buf, fmt, &tmv);
    return buf;
}
inline std::string now_text() { return local_time("%Y-%m-%dT%H:%M:%S"); }
inline std::string today() { return local_time("%Y-%m-%d"); }
inline double epoch_now() {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    return double(ts.tv_sec) + ts.tv_nsec / 1e9;
}

// An exclusive lock on <file>.lock while it lives (one writer at a time across processes)
struct FileLock {
    int fd = -1;
    explicit FileLock(const std::string &file) {
        std::error_code ec;
        fs::create_directories(fs::path(file).parent_path(), ec);
        fd = ::open((file + ".lock").c_str(), O_RDWR | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
        if(fd >= 0) ::flock(fd, LOCK_EX);
    }
    ~FileLock() { if(fd >= 0) { ::flock(fd, LOCK_UN); ::close(fd); } }
    FileLock(const FileLock &) = delete;
    FileLock &operator=(const FileLock &) = delete;
};

inline J read_json_file(const std::string &file) {
    std::ifstream f(file);
    if(!f) return J::object();
    std::stringstream ss;
    ss << f.rdbuf();
    J doc;
    if(!reg::loads(ss.str(), doc) || !doc.is_object()) return J::object();
    return doc;
}

// The switch file ({} when missing or unreadable: every live switch off, paper on)
inline J read_doc(const std::string &trading) { return read_json_file(path(trading)); }

inline void write_doc(const std::string &trading, const J &doc) {
    fs::create_directories(trading);
    fs::path tmp = fs::path(trading) / (std::string(".") + FILE_NAME + "." + std::to_string(::getpid()) + ".tmp");
    {
        std::ofstream o(tmp);
        o << doc.dump(2) << "\n";
        if(!o) throw std::runtime_error("cannot write " + tmp.string());
    }
    fs::rename(tmp, path(trading));
}

// One JSON line appended; false when it could not be written whole (the gate then fails closed for opening orders)
inline bool append_line(const std::string &file, const J &row) {
    std::error_code ec;
    fs::create_directories(fs::path(file).parent_path(), ec);
    std::string line = row.dump() + "\n";
    int fd = ::open(file.c_str(), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    if(fd < 0) return false;
    ssize_t w = ::write(fd, line.data(), line.size());
    bool ok = w == (ssize_t)line.size();
    if(::close(fd) != 0) ok = false;
    return ok;
}

// The level of one switch: live off | view | on, paper on | off; virtual and dry_run never reach a broker ("on")
inline std::string level(const J &doc, const std::string &api, const std::string &mode) {
    if(mode != "live" && mode != "paper") return "on";
    const J &v = get(get(get(doc, "switches"), api), mode);
    std::string s = v.is_string() ? v.get<std::string>() : "";
    if(mode == "live") return (s == "on" || s == "view") ? s : "off";
    return s == "off" ? "off" : "on";
}
inline std::string level(const std::string &trading, const std::string &api, const std::string &mode) {
    return level(read_doc(trading), api, mode);
}
inline int rank(const std::string &lvl) { return lvl == "on" ? 2 : lvl == "view" ? 1 : 0; }

// The throttles of a mode: the defaults, or the file's own (limits.<mode>.max_orders_minute /
// max_opening_orders_day, set by the person in their own copy; a looser number is their own risk)
inline Limits limits(const J &doc, const std::string &mode) {
    Limits l = default_limits(mode);
    const J &m = get(get(doc, "limits"), mode);
    const J &pm = get(m, "max_orders_minute"), &pd = get(m, "max_opening_orders_day");
    if(pm.is_number_integer() && pm.get<long long>() > 0) l.per_min = pm.get<long long>();
    if(pd.is_number_integer() && pd.get<long long>() > 0) l.per_day = pd.get<long long>();
    return l;
}

inline std::string confirm_text(const std::string &api, const std::string &mode) {
    return std::string(mode == "live" ? "LIVE " : "PAPER ") + upper(api);
}

inline std::string enable_hint(const std::string &api, const std::string &mode, const std::string &to) {
    return "automate/osa_trader.sh switch " + api + " --mode " + mode + " --" + to + " --confirm \"" + confirm_text(api, mode) + "\"";
}

// Set one switch. "" when done (msg says what changed), else why it was refused (nothing changed).
inline std::string set(const std::string &trading, const std::string &api, const std::string &mode, const std::string &to,
                       const std::string &confirm, const std::string &by, const std::string &reason, std::string *msg = nullptr) {
    if(!known_broker(api)) {
        std::string all;
        for(const auto &b : brokers()) all += (all.empty() ? "" : ", ") + b;
        return "unknown broker '" + api + "' (" + all + ")";
    }
    if(mode != "live" && mode != "paper") return "a switch is live or paper (asked for '" + mode + "')";
    if(to != "off" && to != "on" && !(to == "view" && mode == "live"))
        return mode == "live" ? "a live switch is off, view or on" : "a paper switch is off or on";
    FileLock lock(path(trading));
    J doc = read_doc(trading);
    std::string from = level(doc, api, mode);
    if(rank(to) > rank(from) && confirm != confirm_text(api, mode))
        return "turning " + api + " " + mode + " " + to + " needs the typed confirm: --confirm \"" + confirm_text(api, mode) + "\"" +
               (mode == "live" ? " (real money: losses are real and the broker may not undo a fill)" : "");
    if(!doc.contains("switches") || !doc["switches"].is_object()) doc["switches"] = J::object();
    if(!doc["switches"].contains(api) || !doc["switches"][api].is_object()) doc["switches"][api] = J::object();
    doc["switches"][api][mode] = to;
    doc["updated"] = now_text();
    write_doc(trading, doc);
    append_line(log_path(trading), J{{"time", now_text()}, {"action", "set"}, {"api", api}, {"mode", mode}, {"from", from},
                                     {"to", to}, {"by", by}, {"reason", reason}});
    if(msg) *msg = api + " " + mode + ": " + from + " -> " + to;
    return "";
}

// The switch-level kill switch: every matching switch off (api: a broker or "all"; mode: live, paper or all), one
// save, one log line, no confirm. Returns the switches it turned off ([api, mode, was], ...).
inline J halt(const std::string &trading, const std::string &api, const std::string &mode, const std::string &by,
              const std::string &reason) {
    if(api != "all" && !known_broker(api)) throw std::runtime_error("unknown broker '" + api + "'");
    if(mode != "live" && mode != "paper" && mode != "all") throw std::runtime_error("halt --mode is live, paper or all");
    FileLock lock(path(trading));
    J doc = read_doc(trading);
    J changed = J::array();
    if(!doc.contains("switches") || !doc["switches"].is_object()) doc["switches"] = J::object();
    for(const auto &b : brokers()) {
        if(api != "all" && api != b) continue;
        for(const char *m : {"live", "paper"}) {
            if(mode != "all" && mode != m) continue;
            std::string was = level(doc, b, m);
            if(!doc["switches"].contains(b) || !doc["switches"][b].is_object()) doc["switches"][b] = J::object();
            doc["switches"][b][m] = "off";
            if(was != "off") changed.push_back(J::array({b, m, was}));
        }
    }
    doc["updated"] = now_text();
    doc["halted"] = J{{"time", now_text()}, {"by", by}, {"reason", reason}};
    write_doc(trading, doc);
    append_line(log_path(trading), J{{"time", now_text()}, {"action", "halt"}, {"api", api}, {"mode", mode}, {"changed", changed},
                                     {"by", by}, {"reason", reason}});
    return changed;
}

// Every switch as one JSON object (status): {switches: {api: {live, paper}}, limits: {live, paper}, ...}
inline J status(const std::string &trading) {
    J doc = read_doc(trading);
    J out = J::object(), sw = J::object(), lim = J::object();
    for(const auto &b : brokers()) sw[b] = J{{"live", level(doc, b, "live")}, {"paper", level(doc, b, "paper")}};
    for(const char *m : {"live", "paper"}) {
        Limits l = limits(doc, m), d = default_limits(m);
        lim[m] = J{{"max_orders_minute", l.per_min}, {"max_opening_orders_day", l.per_day},
                   {"looser_than_default", l.per_min > d.per_min || l.per_day > d.per_day}};
    }
    out["switches"] = sw;
    out["limits"] = lim;
    out["file"] = path(trading);
    if(doc.contains("halted")) out["halted"] = doc["halted"];
    return out;
}

// Is an order an opening one? The caller's own mark (osa_open), else: a short sale, or a buy that is not a stop
// (a protective buy stop covers a short)
inline bool opening(const J &o) {
    const J &mark = get(o, "osa_open");
    if(mark.is_boolean()) return mark.get<bool>();
    std::string side = upper(py_str(get(o, "side"))), type = upper(py_str(get(o, "order_type")));
    if(side == "SHORT" || side == "SELL_SHORT") return true;
    return side == "BUY" && type.find("STOP") == std::string::npos;
}

// ---- the order gate (the switch, then the throttles), one per broker + mode, shared by every process through
// trading/gate/<day>.jsonl under its lock
class Gate {
public:
    Gate(std::string trading, std::string api, std::string mode, std::function<double()> clock = nullptr)
        : trading_(std::move(trading)), api_(std::move(api)), mode_(std::move(mode)), clock_(std::move(clock)) {}

    // "" when the orders may be sent (and are counted), else why not (logged, nothing counted). reduces: every order
    // of the call only lowers risk (a cancel, a stop replace, a place with no opening order): counted, never refused
    // by a throttle, and the lock / log failing does not stop it. A cancel passes the switch at every level; any
    // other order needs live on (paper: on).
    std::string admit(const std::string &what, long long n, long long opens, const J &symbols, bool reduces = false) {
        if(mode_ != "live" && mode_ != "paper") return "";
        if(what == "cancel") reduces = true;
        if(opens > 0) reduces = false;
        J doc = read_doc(trading_);
        std::string lvl = level(doc, api_, mode_);
        std::string why;
        if(mode_ == "live" && lvl == "off" && what != "cancel")
            why = "the live switch of " + api_ + " is off: no order is sent, only cancels (" + enable_hint(api_, mode_, "on") + ")";
        else if(mode_ == "live" && lvl == "view" && what != "cancel")
            why = "the live switch of " + api_ + " is view only: no order is sent, only cancels (" + enable_hint(api_, mode_, "on") + ")";
        else if(mode_ == "paper" && lvl == "off" && what != "cancel")
            why = "the paper switch of " + api_ + " is off (halted): no new order (" + enable_hint(api_, mode_, "on") + ")";
        double now = clock_ ? clock_() : epoch_now();
        std::string day = local_time("%Y-%m-%d", (time_t)now);
        std::string file = (fs::path(gate_dir(trading_)) / (day + ".jsonl")).string();
        FileLock lock(file);
        if(why.empty() && lock.fd < 0 && !reduces)      // fail closed: no count can be trusted without the lock
            why = "the gate cannot lock " + file + ".lock: no opening order is sent (risk-reducing orders still go)";
        if(why.empty() && !reduces) {
            Limits l = limits(doc, mode_);
            long long min_used = 0, day_opens = 0;
            std::ifstream in(file);
            std::string line;
            while(std::getline(in, line)) {
                J r;
                if(!reg::loads(line, r) || !r.is_object()) continue;
                if(py_str(get(r, "api")) != api_ || py_str(get(r, "mode")) != mode_ || py_str(get(r, "answer")) != "sent") continue;
                const J &t = get(r, "t"), &on = get(r, "orders"), &op = get(r, "opens");
                long long k = on.is_number() ? on.get<long long>() : 0;
                if(t.is_number() && t.get<double>() > now - 60 && t.get<double>() <= now + 1) min_used += k;
                day_opens += op.is_number() ? op.get<long long>() : 0;
            }
            if(l.per_min > 0 && min_used + n > l.per_min)
                why = "throttle: " + std::to_string(min_used) + " orders in the last 60 s, " + std::to_string(n) + " more would pass the " +
                      mode_ + " limit of " + std::to_string(l.per_min) + " a minute (every order counts, closes too; risk-reducing orders are never refused)";
            else if(opens > 0 && l.per_day > 0 && day_opens + opens > l.per_day)
                why = "throttle: " + std::to_string(day_opens) + " opening orders today, " + std::to_string(opens) +
                      " more would pass the " + mode_ + " limit of " + std::to_string(l.per_day) + " a day";
        }
        J syms = symbols.is_array() ? symbols : J::array();
        bool logged = append_line(file, J{{"time", local_time("%Y-%m-%dT%H:%M:%S", (time_t)now)}, {"t", py_round(now, 3)}, {"api", api_}, {"mode", mode_},
                                          {"what", what}, {"orders", n}, {"opens", opens}, {"reduces", reduces}, {"symbols", syms},
                                          {"answer", why.empty() ? std::string("sent") : "refused: " + why}});
        // fail closed (PI2-5): an order the gate could not count is not sent, unless it only lowers risk
        if(why.empty() && !logged && !reduces) why = "the gate cannot write " + file + ": no opening order is sent (risk-reducing orders still go)";
        return why;
    }

private:
    std::string trading_, api_, mode_;
    std::function<double()> clock_;
};

struct GateRefused : broker::BrokerError {
    explicit GateRefused(const std::string &m) : broker::BrokerError(m, J(400), "OSA_GATE_REFUSED") {}
};

// A real broker behind the gate: reads pass while the switch allows them, orders go through Gate::admit
class GatedBroker : public broker::Broker {
public:
    // kill_path: the broker of `osa_trader kill` (PI2-1): made at any live switch level so OSA can still cancel its own
    // working orders after a halt; reads pass at every level, cancels pass the switch, a new order still needs live on
    GatedBroker(std::unique_ptr<broker::Broker> b, const std::string &trading, const std::string &api, const std::string &mode,
                std::function<double()> clock = nullptr, bool kill_path = false)
        : b_(std::move(b)), trading_(trading), api_(api), mode_(mode), gate_(trading, api, mode, std::move(clock)), kill_path_(kill_path) {}

    J account_id() override { read_ok(); return b_->account_id(); }
    J account_type() override { read_ok(); return b_->account_type(); }
    J settled_cash() override { read_ok(); return b_->settled_cash(); }
    J cash_balances() override { read_ok(); return b_->cash_balances(); }
    J positions() override { read_ok(); return b_->positions(); }
    J preview(const J &orders, const J &combo_id) override { read_ok(); return b_->preview(clean(orders), combo_id); }
    J order(const std::string &cid) override { read_ok(); return b_->order(cid); }
    J call(const std::string &name, const J &args) override {
        if(name != "has" && name != "attr" && name != "set_priority" && name != "invalidate_cache") read_ok();
        return b_->call(name, args);
    }
    J place(const J &orders, const J &combo_id) override {
        long long n = orders.is_array() ? (long long)orders.size() : 1, opens = 0;
        J syms = J::array();
        if(orders.is_array())
            for(const auto &o : orders) {
                if(opening(o)) opens++;
                syms.push_back(get(o, "symbol").is_null() ? get(o, "ticker") : get(o, "symbol"));
            }
        // a place with no opening order (a protective stop, a target, a closing sell) only lowers risk
        std::string why = gate_.admit("place", n, opens, syms, orders.is_array() && !orders.empty() && opens == 0);
        if(!why.empty()) throw GateRefused(refusal(why));
        J res = b_->place(clean(orders), combo_id);
        if(orders.is_array())
            for(const auto &o : orders) {
                const J &cid = get(o, "client_order_id");
                if(cid.is_string()) closing_[cid.get<std::string>()] = !opening(o);
            }
        return res;
    }
    // a replace lowers risk when it moves a stop (a protective stop raised) or changes an order this broker placed as
    // a closing one; a replace of an entry (a limit chase) is throttled like an opening order
    J replace(const std::string &cid, const J &quantity, const J &limit_price, const J &stop_price) override {
        auto it = closing_.find(cid);
        bool reduces = !stop_price.is_null() || (it != closing_.end() && it->second);
        std::string why = gate_.admit("replace", 1, 0, J::array(), reduces);
        if(!why.empty()) throw GateRefused(refusal(why));
        return b_->replace(cid, quantity, limit_price, stop_price);
    }
    J cancel(const std::string &cid) override {
        std::string why = gate_.admit("cancel", 1, 0, J::array());
        if(!why.empty()) throw GateRefused(why);
        return b_->cancel(cid);
    }
    broker::Broker &inner() { return *b_; }

private:
    std::string refusal(const std::string &why) const {
        return kill_path_ ? why + " (the kill cancels working orders at every switch level; a flatten sells only while the live switch is on)" : why;
    }
    void read_ok() {
        if(kill_path_) return;
        if(mode_ == "live" && level(trading_, api_, mode_) == "off")
            throw GateRefused("the live switch of " + api_ + " is off: nothing is sent, not even a read (" + enable_hint(api_, "live", "view") + ")");
    }
    static J clean(const J &orders) {
        if(!orders.is_array()) return orders;
        J out = orders;
        for(auto &o : out) if(o.is_object()) o.erase("osa_open");
        return out;
    }
    std::unique_ptr<broker::Broker> b_;
    std::string trading_, api_, mode_;
    Gate gate_;
    bool kill_path_ = false;
    std::map<std::string, bool> closing_;       // client order id -> placed as a closing order (this process)
};

// Before a real broker is made: why this mode may not reach the broker at all ("" = it may). Live off refuses even
// a read; live view allows reads only (read_only is forced); paper off allows reads and cancels.
inline std::string open_refusal(const std::string &trading, const std::string &api, const std::string &mode, bool &read_only) {
    if(mode != "live" && mode != "paper") return "";
    std::string lvl = level(trading, api, mode);
    if(mode == "live") {
        if(lvl == "off") return "the live switch of " + api + " is off: nothing is sent to the live host, not even a read (" +
                                enable_hint(api, mode, "view") + " for reads, --on for orders)";
        if(lvl == "view") read_only = true;
    }
    return "";
}

inline std::unique_ptr<broker::Broker> gated(std::unique_ptr<broker::Broker> b, const std::string &trading, const std::string &api,
                                             const std::string &mode, bool kill_path = false) {
    if(mode != "live" && mode != "paper") return b;
    return std::make_unique<GatedBroker>(std::move(b), trading, api, mode, nullptr, kill_path);
}

}  // namespace live_switch
}  // namespace otr

#endif
