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

// hold_trader.h: the TAM / FAM hold trader in C++ (cpp/bin/osa_hold_trader, automate/osa_hold_trader.sh): the
// model's top 10 plans (the plan book screeners/<model>/reports/<model>_plans.json of cpp/osa_hold) traded on the
// hold core's own virtual account (virtual.h hold_account_path, owner {model, core}).
//
// The C++ production version of osa_public's python/osa_sip/osa_sip/broker/hold.py and hold_replay.py (the Python
// stays the development version and the reference). The book (book.json, sorted keys), the day ledgers (<day>.jsonl,
// the SIP trader's record format), the virtual account and the replay's results.json / results.csv / summary.txt are
// the same byte for byte on the same plan book and bars (automate/tests/run_osa_hold_trader_tests.sh).
//
//   cores     main on the main data root; a dev core (automate/osa_hold_core.sh init) on $OSAdata/cores/hold/MODEL/CORE
//   modes     off (the default: nothing), dry_run, virtual; paper and live are refused for holds
//   files     trading/<api>/<mode>/hold_<model>/ book.json, <day>.jsonl, hold.lock; trading/hold_settings_<model>.json;
//             trading/KILL and trading/KILL_hold_<model> stop it
//   orders    every one DAY, re-placed each trading day: the entry (a limit at entry_high, at most the last + 1 %, for
//             entry_weight of plan_dollars, until buy-by), adds (until Sell 1 fills), Sell 1-3 (each target's part of
//             what is held), the watched TAM stop (a closed 5 minute bar at or under it: a STOP_LOSS from that bar,
//             fill_from), FAM's Friday weekly-close stop, break-even after Sell 1 (TAM), the model's closes
//   money     plan_dollars 2,500 a plan, max_open_plans 10, max_exposure 25,000, buys only with settled cash net of the
//             working buys (T+1 in a cash account: no good-faith violation)
//   agent     a Claude_AI hold core's Controls (hold_agent.h) only ever tighten: drop, hold back, cut size, sell / trim
//             now, raise a stop, lower a target, shorten max hold
//
// Times are naive US Eastern seconds (entry_discipline::naive_et), as in virtual.h.

#ifndef OSA_TRADER_HOLD_TRADER_H
#define OSA_TRADER_HOLD_TRADER_H

#include <openssl/sha.h>

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <functional>
#include <map>
#include <optional>
#include <regex>
#include <set>
#include <string>
#include <vector>

#include "ledger.h"
#include "pyjson.h"
#include "virtual.h"
#include "../osa_hold/hold_time.h"
#include "../osa_hold/hold_macro.h"

namespace otr {
namespace holdtr {

namespace fs = std::filesystem;
using virt::BAR;
using virt::day_of;
using virt::sod;
using virt::iso_s;

inline const double OPEN = 570 * 60, CLOSE = 960 * 60;
inline const double FEE = 0.0005;               // the break-even stop sits a hair over the average cost
inline const size_t MAX_CLIENT_ID = 40;
inline const std::vector<std::string> WORKING = {"PLACED", "SUBMITTED", "PENDING", "PARTIAL_FILLED"};
inline bool working_status(const J &s) { std::string x = py_str(s); return std::find(WORKING.begin(), WORKING.end(), x) != WORKING.end(); }

struct HoldError : std::runtime_error { using std::runtime_error::runtime_error; };

struct ModelInfo { std::string prefix, stop_rule, label; };
inline const ModelInfo *model_info(const std::string &m) {
    static const ModelInfo tam{"ost", "low", "TAM"}, fam{"osf", "weekly_close", "FAM"};
    return m == "tam" ? &tam : m == "fam" ? &fam : nullptr;
}

inline std::string date_s(double t) { return virt::date_s(day_of(t)); }
inline double hhmm(const std::string &text) {
    int h = 0, m = 0;
    if(std::sscanf(text.c_str(), "%d:%d", &h, &m) != 2) throw HoldError("bad time " + text);
    return h * 3600.0 + m * 60.0;
}
inline double naive(const J &v) { return entry_discipline::naive_et(py_str(v)); }
inline std::string hm(double t) { return iso_s(t).substr(11, 5); }

// "ost" / "osf" + yymmdd + ticker + leg (+ "r<n>" for a re-placement the same day)
inline std::string client_order_id(const std::string &prefix, double day_t, const std::string &ticker, const std::string &leg, long long n = 0) {
    std::string clean;
    for(char c : upper(ticker)) if((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) clean += c;
    std::string d = date_s(day_t);
    std::string yymmdd = d.substr(2, 2) + d.substr(5, 2) + d.substr(8, 2);
    std::string cid = prefix + yymmdd + clean + leg + (n ? "r" + std::to_string(n) : std::string());
    if(cid.size() > MAX_CLIENT_ID) {
        unsigned char h[SHA_DIGEST_LENGTH];
        SHA1(reinterpret_cast<const unsigned char *>(cid.data()), cid.size(), h);
        std::string hex;
        char b[3];
        for(unsigned char c : h) { std::snprintf(b, sizeof b, "%02x", c); hex += b; }
        cid = prefix + yymmdd + hex.substr(0, MAX_CLIENT_ID - 9);
    }
    return cid;
}

// Python's repr of a str / int / float / None / bool (the cycle's printed summary)
inline std::string py_repr_value(const J &v) {
    if(v.is_null()) return "None";
    if(v.is_boolean()) return v.get<bool>() ? "True" : "False";
    if(v.is_string()) return pyjson::py_repr(v.get<std::string>());
    return py_str(v);
}

// ---------------------------------------------------------------- settings (trading/hold_settings_<model>.json)
struct Settings {
    J virtual_cash = 25000.0, plan_dollars = 2500.0, max_open_plans = 10, max_exposure = 25000.0;
    std::string start_day, entry_at = "09:35", cycle_until = "15:50", fam_stop_at = "15:50";
    J min_price = 1.0, buy_pad_pct = 1.0, sell_pad_pct = 1.0;
    J virtual_knobs = J::object();
    J agent = J::object();          // a Claude_AI hold core's agent config (hold_agent.h); {} = none
    std::string owner;              // the core's owner: the website shows a dev core on its owner's login page
    J macro = J::object();          // the macro events block (hold_macro.h); off by default

    double d(const J &v) const { return fnum(v, "setting"); }
    double cash() const { return d(virtual_cash); }

    static Settings load(const std::string &path) {
        Settings s;
        J data = J::object();
        std::error_code ec;
        if(!path.empty() && fs::exists(path, ec)) {
            try { data = pyjson::read_json(path); }
            catch(const std::exception &e) { throw HoldError("cannot read " + path + ": " + e.what()); }
        }
        if(!data.is_object()) throw HoldError("cannot read " + path + ": not a JSON object");
        static const std::set<std::string> names = {"virtual_cash", "plan_dollars", "max_open_plans", "max_exposure", "start_day",
                                                    "entry_at", "cycle_until", "fam_stop_at", "min_price", "buy_pad_pct",
                                                    "sell_pad_pct", "virtual", "agent", "owner", "macro"};
        std::vector<std::string> unknown;
        for(auto it = data.begin(); it != data.end(); ++it) if(!names.count(it.key())) unknown.push_back(it.key());
        std::sort(unknown.begin(), unknown.end());
        if(!unknown.empty()) {
            std::string n;
            for(size_t i = 0; i < unknown.size(); i++) n += (i ? ", " : "") + unknown[i];
            throw HoldError("unknown hold settings: " + n);
        }
        auto num = [&](const char *k, J &x) { if(data.contains(k)) x = data[k]; };
        auto str = [&](const char *k, std::string &x) { if(data.contains(k)) x = py_str(data[k]); };
        num("virtual_cash", s.virtual_cash); num("plan_dollars", s.plan_dollars); num("max_open_plans", s.max_open_plans);
        num("max_exposure", s.max_exposure); num("min_price", s.min_price); num("buy_pad_pct", s.buy_pad_pct);
        num("sell_pad_pct", s.sell_pad_pct);
        str("owner", s.owner);
        str("start_day", s.start_day); str("entry_at", s.entry_at); str("cycle_until", s.cycle_until); str("fam_stop_at", s.fam_stop_at);
        if(data.contains("virtual")) s.virtual_knobs = data["virtual"];
        if(data.contains("agent")) s.agent = data["agent"];
        if(data.contains("macro")) s.macro = data["macro"];
        if(s.d(s.plan_dollars) <= 0 || s.d(s.max_open_plans) < 1 || s.d(s.virtual_cash) <= 0)
            throw HoldError("plan_dollars, max_open_plans and virtual_cash must be positive");
        static const std::set<std::string> knobs = {"slippage_pct", "fee_per_order", "margin", "short_margin_pct", "borrow_fee_pct",
                                                    "participation_pct", "max_order_pct_adv", "through_cents", "through_pct",
                                                    "touch_fill_prob", "fast_range_atr", "ext_liquidity_factor", "ext_slippage_mult",
                                                    "spread_pct", "max_spread_pct", "min_bar_volume", "open_close_factor",
                                                    "ssr_drop_pct", "hard_to_borrow"};
        std::vector<std::string> bad;
        if(s.virtual_knobs.is_object())
            for(auto it = s.virtual_knobs.begin(); it != s.virtual_knobs.end(); ++it) if(!knobs.count(it.key())) bad.push_back(it.key());
        std::sort(bad.begin(), bad.end());
        if(!bad.empty()) {
            std::string n;
            for(size_t i = 0; i < bad.size(); i++) n += (i ? ", " : "") + bad[i];
            throw HoldError("unknown virtual knobs: " + n);
        }
        if(py_truthy(s.macro)) {
            try { osa_hold_macro::config(J{{"macro", s.macro}}); }
            catch(const osa_hold_macro::MacroConfigError &e) { throw HoldError(e.what()); }
        }
        return s;
    }
    // the virtual fill model: VirtualModel defaults with these knobs (virtual_<knob> as in the trade settings)
    virt::Model model() const {
        J pref = J::object();
        if(virtual_knobs.is_object()) for(auto it = virtual_knobs.begin(); it != virtual_knobs.end(); ++it) pref["virtual_" + it.key()] = *it;
        return virt::Model::from_settings(pref);
    }
};

// ---------------------------------------------------------------- paths
struct Paths {
    std::string root, model, mode, api = "webull";
    bool production = true;
    std::string dir() const { return root + "/trading/" + api + "/" + mode + "/hold_" + model; }
    std::string book() const { return dir() + "/book.json"; }
    std::string ledger(double t) const { return dir() + "/" + date_s(t) + ".jsonl"; }
    std::string lock() const { return dir() + "/hold.lock"; }
    std::string kill_all() const { return root + "/trading/KILL"; }
    std::string kill() const { return root + "/trading/KILL_hold_" + model; }
    std::string settings() const { return root + "/trading/hold_settings_" + model + ".json"; }
    std::string account() const { return virt::hold_account_path(root, api, model, production); }
    std::string plans() const { return root + "/screeners/" + model + "/reports/" + model + "_plans.json"; }
    // the owner's manual tickets (personal 11/30/2026: "We need the manual traders for TAM and FAM"): plans in the model
    // book's shape with "manual": true and a fixed "shares" (automate/osa_hold_manual.py writes them)
    std::string manual() const { return root + "/trading/hold_manual_" + model + ".json"; }
};

inline void check_hold_mode(const std::string &mode) {
    if(mode == "paper" || mode == "live") throw HoldError("--mode " + mode + " is refused for holds in this version (off, dry_run, virtual only)");
    if(mode != "off" && mode != "dry_run" && mode != "virtual") throw HoldError("unknown mode " + pyjson::py_repr(mode));
    const char *td = std::getenv("OSA_TRADING_DISABLED");
    std::string v = td ? strip(td) : "";
    if(!v.empty() && v != "0") throw HoldError("OSA_TRADING_DISABLED is set");
}

// every plan of the model's main (top 10) book, active and closed
inline std::vector<J> load_plans(const std::string &path) {
    std::vector<J> out;
    try {
        J book = pyjson::read_json(path);
        if(book.contains("active") && book["active"].is_object()) for(auto &p : book["active"]) out.push_back(p);
        if(book.contains("closed") && book["closed"].is_array()) for(auto &p : book["closed"]) out.push_back(p);
    } catch(const std::exception &) {}
    return out;
}

struct View {
    double issued = 0, entry_by = 0, max_hold = 0, stop = 0;
    bool known = false, closed = false;
    std::string status, close_reason, stop_rule;
};
inline View plan_view(const J &plan, double now) {
    View v;
    v.issued = naive(plan["issued"]);
    bool has_close = plan.contains("closed") && py_truthy(plan["closed"]);
    double closed = has_close ? naive(plan["closed"]) : 0;
    v.closed = has_close && closed <= now;
    v.known = v.issued <= now;
    v.status = v.closed ? (plan.contains("status") ? py_str(plan["status"]) : "None") : "ACTIVE";
    v.close_reason = v.closed ? (plan.contains("close_reason") ? py_str(plan["close_reason"]) : "") : "";
    v.entry_by = naive(plan["entry_by"]);
    v.max_hold = naive(plan["max_hold"]);
    v.stop = fnum(plan["stop"], "stop");
    v.stop_rule = plan.contains("stop_rule") ? py_str(plan["stop_rule"]) : "low";
    return v;
}

inline J empty_book(const std::string &model, const std::string &core, const std::string &mode) {
    J b = J::object();
    b["version"] = 1; b["model"] = model; b["core"] = core; b["mode"] = mode; b["start_day"] = "";
    b["positions"] = J::object(); b["closed"] = J::array(); b["skipped"] = J::object(); b["checked"] = "";
    return b;
}

// json.dump(obj, f, indent=1, sort_keys=sort, default=str) written atomically (a temp file renamed over it)
inline void write_json_atomic(const std::string &path, const J &v, bool sort_keys) {
    fs::create_directories(fs::path(path).parent_path());
    std::string text;
    reg::dump_value(text, v, 0, sort_keys);
    std::string tmp = path + ".tmp." + std::to_string(::getpid());
    {
        std::ofstream f(tmp, std::ios::binary);
        f << text;
        if(!f) throw HoldError("cannot write " + path);
    }
    fs::rename(tmp, path);
}

// ---------------------------------------------------------------- the agent's controls (hold_agent.h fills them)
struct Controls {
    std::map<std::string, std::string> drop, hold;
    std::map<std::string, double> sizes, stops;
    std::map<std::string, std::vector<double>> targets;
    std::map<std::string, std::vector<std::string>> acts;     // ticker -> (sell | trim, reason, key)
    std::map<std::string, std::string> max_hold;              // ticker -> ISO date
    J decisions = J::array();
};

// a sum of floats as CPython 3.12's sum() adds them (compensated)
inline double fsum(const std::vector<double> &v) { return v.empty() ? 0.0 : reg::py_sum(v); }

// ---------------------------------------------------------------- the trader
class HoldTrader {
public:
    using Bars = std::function<std::optional<mtf::TB>(const std::string &)>;
    using Clock = std::function<double()>;
    using PlansFn = std::function<std::vector<J>()>;
    using AgentFn = std::function<std::optional<Controls>(double now, const std::vector<J> &plans, const J &book)>;

    HoldTrader(const std::string &model, Paths paths, Settings s, broker::Broker *broker, Bars bars, Clock clock,
               const std::string &core = "main", PlansFn plans = nullptr, AgentFn agent = nullptr)
        : model_(model), paths_(std::move(paths)), s_(std::move(s)), broker_(broker), bars_fn_(std::move(bars)),
          clock_(std::move(clock)), core_(core), plans_fn_(std::move(plans)), agent_fn_(std::move(agent)) {
        const ModelInfo *mi = model_info(model);
        if(!mi) throw HoldError("unknown hold model " + pyjson::py_repr(model));
        info_ = *mi;
        if(!plans_fn_) { std::string p = paths_.plans(); plans_fn_ = [p] { return load_plans(p); }; }
        if(!paths_.production) {        // a dev core's manual tickets trade beside its plans (main: none)
            PlansFn base = plans_fn_;
            std::string mp = paths_.manual();
            plans_fn_ = [base, mp] {
                std::vector<J> v = base();
                std::error_code ec;
                if(fs::exists(mp, ec)) {
                    try {
                        J doc = pyjson::read_json(mp);
                        if(doc.contains("tickets") && doc["tickets"].is_array())
                            for(auto &p : doc["tickets"]) if(p.is_object() && p.contains("id")) v.push_back(p);
                    } catch(const std::exception &) {}
                }
                return v;
            };
        }
        virt_ = dynamic_cast<virt::VirtualBroker *>(broker_);
        dry_ = dynamic_cast<broker::DryRunBroker *>(broker_);
        book = load_book();
        // the macro events (docs/automation/osa_macro.md): off unless the hold settings' macro block is enabled; shadow
        // logs the advice (macro_advice ledger lines), on acts on it (only ever more careful)
        if(py_truthy(s_.macro)) {
            macro_cfg_ = osa_hold_macro::config(J{{"macro", s_.macro}});
            macro_mode_ = osa_hold_macro::active(macro_cfg_);
        }
    }

    J book;
    std::optional<Controls> ctl;

    double now() const { return clock_(); }
    void clear_bars() { bars_.clear(); if(virt_) virt_->clear_bars(); }
    const Paths &paths() const { return paths_; }
    const Settings &settings() const { return s_; }
    broker::Broker *broker() const { return broker_; }
    const std::string &core() const { return core_; }
    const std::string &model() const { return model_; }

    J load_book() {
        std::string p = paths_.book();
        std::error_code ec;
        if(fs::exists(p, ec)) {
            J b;
            try { b = pyjson::read_json(p); }
            catch(const std::exception &e) { throw HoldError("cannot read the hold book " + p + ": " + e.what()); }
            if(py_str(get(b, "model")) != model_ || py_str(get(b, "core")) != core_)
                throw HoldError("hold book " + p + " belongs to " + py_str(get(b, "model")) + "/" + py_str(get(b, "core")) + ", not " + model_ + "/" + core_);
            return b;
        }
        return empty_book(model_, core_, paths_.mode);
    }
    void save() { write_json_atomic(paths_.book(), book, true); }

    ledger::Writer ledger_at(double t) {
        std::string stamp = iso_s(t);
        return ledger::Writer(paths_.ledger(t), [stamp] { return stamp; });
    }

    std::string killed() const {
        std::error_code ec;
        for(const auto &p : {paths_.kill_all(), paths_.kill()}) if(fs::exists(p, ec)) return p;
        return "";
    }

    // ---- bars and prices ----
    const mtf::TB &bars(const std::string &ticker) {
        auto it = bars_.find(ticker);
        if(it != bars_.end()) return it->second;
        mtf::TB tb;
        if(bars_fn_) {
            try {
                auto got = bars_fn_(ticker);
                if(got && !got->empty()) tb = *got;
            } catch(const std::exception &) {}
        }
        return bars_[ticker] = tb;
    }
    // regular-session 5 minute bars that started at or after `since` and closed by `now` (indices)
    std::vector<size_t> closed_bars(const mtf::TB &b, double since, double t_now) const {
        std::vector<size_t> out;
        for(size_t i = 0; i < b.size(); i++) {
            double t = b.t[i], s = sod(t);
            if(t >= since && t + BAR <= t_now && s >= OPEN && s < CLOSE) out.push_back(i);
        }
        return out;
    }
    std::optional<double> last_price(const std::string &ticker, double t_now) {
        const mtf::TB &b = bars(ticker);
        std::optional<double> last;
        for(size_t i = 0; i < b.size(); i++) if(b.t[i] + BAR <= t_now) last = b.c[i];
        return last;
    }

    // ---- orders ----
    J intent(J &pos, const std::string &leg, const std::string &side, const std::string &kind, long long qty, double t,
             J limit = J(), J stop = J(), const std::string &purpose = "entry", std::optional<double> fill_from = std::nullopt) {
        if(!pos.contains("versions")) pos["versions"] = J::object();
        std::string vk = date_s(t).substr(0, 4) + date_s(t).substr(5, 2) + date_s(t).substr(8, 2) + leg;
        long long n = pos["versions"].contains(vk) ? pos["versions"][vk].get<long long>() : 0;
        pos["versions"][vk] = n + 1;
        std::string ticker = py_str(pos["ticker"]);
        J in = J::object();
        in["client_order_id"] = client_order_id(info_.prefix, t, ticker, leg, n);
        in["ticker"] = ticker; in["side"] = side; in["purpose"] = purpose; in["leg"] = leg; in["order_type"] = kind;
        in["quantity"] = qty; in["limit_price"] = limit; in["stop_price"] = stop; in["combo_type"] = "NORMAL"; in["combo_id"] = "";
        in["session"] = "CORE"; in["time_in_force"] = "DAY"; in["position_side"] = "long"; in["model"] = model_;
        in["plan_id"] = pos["plan_id"]; in["core"] = core_;
        if(fill_from) in["fill_from"] = iso_s(*fill_from);
        return in;
    }
    static J broker_order(const J &in) {
        J o = J::object();
        o["client_order_id"] = in["client_order_id"]; o["combo_type"] = "NORMAL"; o["symbol"] = in["ticker"];
        o["instrument_type"] = "EQUITY"; o["market"] = "US"; o["order_type"] = in["order_type"]; o["side"] = in["side"];
        o["quantity"] = std::to_string(in["quantity"].get<long long>()); o["entrust_type"] = "QTY"; o["time_in_force"] = "DAY";
        o["support_trading_session"] = "CORE";
        if(!in["limit_price"].is_null()) {
            double l = fnum(in["limit_price"], "limit");
            o["limit_price"] = fmt(l < 1 ? "%.4f" : "%.2f", l);
        }
        if(!in["stop_price"].is_null()) o["stop_price"] = fmt("%.2f", fnum(in["stop_price"], "stop"));
        if(in.contains("fill_from") && py_truthy(in["fill_from"])) o["fill_from"] = in["fill_from"];
        return o;
    }

    bool place(J &pos, const J &in, double t, ledger::Writer &led) {
        J got;
        try {
            got = broker_->place(J::array({broker_order(in)}), J());
        } catch(const broker::BrokerError &e) {
            J r = J::object();
            r["ticker"] = in["ticker"]; r["client_order_id"] = in["client_order_id"]; r["side"] = in["side"];
            r["order_type"] = in["order_type"]; r["price"] = in["limit_price"]; r["message"] = e.what(); r["model"] = model_;
            r["plan_id"] = pos["plan_id"]; r["counts"] = false;
            led.append("reject", r);
            return false;
        }
        J r = J::object();
        r["intent"] = in;
        r["order_id"] = got.is_object() && got.contains("order_id") ? got["order_id"] : J();
        led.append("placed", r);
        J o = J::object();
        o["leg"] = in["leg"]; o["side"] = in["side"]; o["type"] = in["order_type"]; o["qty"] = in["quantity"];
        o["limit"] = in["limit_price"]; o["stop"] = in["stop_price"]; o["day"] = date_s(t); o["status"] = "SUBMITTED";
        o["filled_qty"] = 0; o["filled_price"] = nullptr; o["placed"] = iso_s(t);
        pos["orders"][py_str(in["client_order_id"])] = o;
        return true;
    }

    void cancel(J &pos, const std::string &cid, ledger::Writer &led, const std::string &why) {
        try { broker_->cancel(cid); } catch(const broker::BrokerError &) {}
        sync_order(pos, cid, led);
        J &o = pos["orders"][cid];
        if(working_status(o["status"])) {
            o["status"] = "CANCELLED";
            J r = J::object();
            r["client_order_id"] = cid; r["ticker"] = pos["ticker"]; r["reason"] = why; r["model"] = model_;
            led.append("cancel", r);
        }
    }

    std::vector<std::string> working(const J &pos, const std::string &side = "", const std::set<std::string> *legs = nullptr) const {
        std::vector<std::string> out;
        for(auto it = pos["orders"].begin(); it != pos["orders"].end(); ++it) {
            const J &o = *it;
            if(working_status(o["status"]) && (side.empty() || py_str(o["side"]) == side) && (!legs || legs->count(py_str(o["leg"]))))
                out.push_back(it.key());
        }
        return out;
    }

    J detail(const std::string &cid) {
        if(virt_ && synced_) {
            const J &orders = virt_->state()["orders"];
            if(!orders.contains(cid)) return J::object();
            return virt_->detail(cid, orders[cid]);
        }
        J d = broker_->order(cid);
        return d.is_object() ? d : J::object();
    }

    static double f0(const J &v) { return py_truthy(v) ? fnum(v, "number") : 0.0; }
    static bool has_str(const J &arr, const std::string &x) {
        if(!arr.is_array()) return false;
        for(auto &v : arr) if(v.is_string() && v.get<std::string>() == x) return true;
        return false;
    }

    void sync_order(J &pos, const std::string &cid, ledger::Writer &led) {
        // a pointer, taken again after the fill: a new key in pos (stop_checked, adds_filled, ...) grows its ordered_map
        // vector, which copies the elements (pair<const string, json> has no noexcept move), so an older reference dangles
        J *op = &pos["orders"][cid];
        J d;
        try { d = detail(cid); } catch(const broker::BrokerError &) { return; }
        double filled = d.contains("filled_qty") ? f0(d["filled_qty"]) : 0.0;
        J status = d.contains("status") && py_truthy(d["status"]) ? d["status"] : (*op)["status"];
        double delta = filled - f0((*op)["filled_qty"]);
        if(delta > 0 && d.contains("filled_price") && !d["filled_price"].is_null()) {
            double price = fnum(d["filled_price"], "filled_price");
            double old_value = f0((*op)["filled_qty"]) * f0((*op)["filled_price"]);
            double value = filled * price - old_value;
            long long shares = pos["shares"].get<long long>();
            // read the order before pos changes: any new key in pos moves the order (see op above)
            const std::string leg = py_str((*op)["leg"]);
            const J placed_at = (*op).contains("placed") && py_truthy((*op)["placed"]) ? (*op)["placed"] : J();
            if(py_str((*op)["side"]) == "BUY") {
                pos["shares"] = shares + (long long)std::nearbyint(delta);
                pos["cost"] = py_round(fnum(pos["cost"], "cost") + value, 4);
                pos["bought_value"] = py_round((pos.contains("bought_value") ? fnum(pos["bought_value"], "b") : 0.0) + value, 4);
                if(py_str(pos["status"]) == "waiting") {
                    pos["status"] = "open";
                    pos["entered"] = iso_s(now());
                    double placed = naive(!placed_at.is_null() ? placed_at : pos["entered"]);
                    if(!pos.contains("stop_checked")) pos["stop_checked"] = iso_s(virt::floor_bar(placed));
                }
                if(!leg.empty() && leg[0] == 'a') {
                    if(!pos.contains("adds_filled")) pos["adds_filled"] = J::array();
                    pos["adds_filled"].push_back(leg);
                }
            } else {
                double cost = fnum(pos["cost"], "cost");
                double avg = shares ? cost / double(shares) : 0.0;
                long long n = std::min((long long)std::nearbyint(delta), shares);
                long long left = shares - n;
                pos["shares"] = left;
                pos["cost"] = left ? J(py_round(cost - avg * double(n), 4)) : J(0.0);
                pos["proceeds"] = py_round((pos.contains("proceeds") ? fnum(pos["proceeds"], "p") : 0.0) + value, 4);
                pos["realized"] = py_round((pos.contains("realized") ? fnum(pos["realized"], "r") : 0.0) + value - avg * double(n), 4);
                if(!leg.empty() && leg.back() == 't') {
                    if(!pos.contains("targets_sold")) pos["targets_sold"] = J::array();
                    pos["targets_sold"].push_back(leg);
                }
            }
            op = &pos["orders"][cid];
            (*op)["filled_qty"] = filled;
            (*op)["filled_price"] = fnum(d["filled_price"], "filled_price");
        }
        if(py_str(status) != py_str((*op)["status"]) || delta > 0) {
            J r = J::object();
            r["client_order_id"] = cid; r["ticker"] = pos["ticker"]; r["status"] = status; r["filled_qty"] = filled;
            r["filled_price"] = d.contains("filled_price") ? d["filled_price"] : J(); r["model"] = model_;
            led.append("status", r);
        }
        (*op)["status"] = status;
    }

    void sync(double t, ledger::Writer &led) {
        J prices = J::object();
        for(auto &pos : book["positions"]) {
            auto p = last_price(py_str(pos["ticker"]), t);
            if(p && *p != 0) prices[py_str(pos["ticker"])] = *p;
        }
        if(dry_) dry_->update_prices(prices, iso_s(t));
        else if(virt_) virt_->update_prices(prices);
        synced_ = true;
        std::string today = date_s(t);
        for(auto &pos : book["positions"]) {
            std::vector<std::string> cids;
            for(auto it = pos["orders"].begin(); it != pos["orders"].end(); ++it) cids.push_back(it.key());
            for(const auto &cid : cids) {
                if(!working_status(pos["orders"][cid]["status"])) continue;
                sync_order(pos, cid, led);
                J &o = pos["orders"][cid];
                if(working_status(o["status"]) && py_str(o["day"]) < today) o["status"] = "CANCELLED";
            }
            if(pos["shares"].get<long long>() > 0 && (!pos.contains("first_target_done") || pos["first_target_done"].is_null()) &&
               has_str(get(pos, "targets_sold"), "x1t")) {
                pos["first_target_done"] = iso_s(t);
                J be_after = pos.contains("breakeven_after") ? pos["breakeven_after"] : J(1);
                if(info_.stop_rule == "low" && py_truthy(be_after)) {
                    double be = py_round(fnum(pos["cost"], "cost") / double(pos["shares"].get<long long>()) * (1 + FEE), 4);
                    if(be > fnum(pos["stop"], "stop")) {
                        pos["stop"] = be;
                        J r = J::object();
                        r["ticker"] = pos["ticker"]; r["stop_price"] = be; r["model"] = model_; r["note"] = "Target 1 filled: stop to cost";
                        led.append("stop_level", r);
                    }
                }
            }
        }
    }

    // ---- the stop watch ----
    std::vector<std::string> stops(std::optional<double> at = std::nullopt) {
        double t = at ? *at : now();
        auto led = ledger_at(t);
        if(!killed().empty()) return {};
        sync(t, led);
        auto sold = stop_watch(t, led);
        book["checked"] = iso_s(t);
        save();
        return sold;
    }

    std::vector<std::string> stop_watch(double t, ledger::Writer &led) {
        std::vector<std::string> sold;
        double opened = virt::at(day_of(t), OPEN);
        std::vector<std::string> keys;
        for(auto it = book["positions"].begin(); it != book["positions"].end(); ++it) keys.push_back(it.key());
        for(const auto &k : keys) {
            J &pos = book["positions"][k];
            if(pos["shares"].get<long long>() <= 0 || (pos.contains("exiting") && py_truthy(pos["exiting"]))) continue;
            double stop = fnum(pos["stop"], "stop");
            std::string ticker = py_str(pos["ticker"]);
            if(info_.stop_rule == "low") {
                double since = pos.contains("stop_checked") && py_truthy(pos["stop_checked"]) ? std::max(opened, naive(pos["stop_checked"])) : opened;
                const mtf::TB &b = bars(ticker);
                auto idx = closed_bars(b, since, t);
                if(!idx.empty()) pos["stop_checked"] = iso_s(b.t[idx.back()] + BAR);
                for(size_t i : idx) {
                    if(b.l[i] <= stop) {
                        exit_all(pos, t, led, "stop " + fmt("%.2f", stop) + " hit (" + hm(b.t[i]) + " bar low " + fmt("%.2f", b.l[i]) + ")",
                                 b.t[i], "ext_stop");
                        sold.push_back(ticker);
                        break;
                    }
                }
            } else if(virt::weekday(day_of(t)) == 4 && sod(t) >= hhmm(s_.fam_stop_at) && sod(t) < CLOSE) {
                if(pos.contains("weekly_checked") && py_str(pos["weekly_checked"]) == date_s(t)) continue;
                pos["weekly_checked"] = date_s(t);
                auto last = last_price(ticker, t);
                if(last && *last < stop) {
                    exit_all(pos, t, led, "weekly close " + fmt("%.2f", *last) + " under the stop " + fmt("%.2f", stop), std::nullopt, "ext_stop");
                    sold.push_back(ticker);
                }
            }
        }
        return sold;
    }

    // cancel every working order of the position and sell what it holds: a STOP_LOSS from the bar that crossed the
    // stop (virtual: fill_from), else a market sell
    void exit_all(J &pos, double t, ledger::Writer &led, const std::string &reason, std::optional<double> stop_from = std::nullopt,
                  const std::string &event = "plan_exit") {
        for(const auto &cid : working(pos)) cancel(pos, cid, led, "exit: " + reason);
        long long shares = pos["shares"].get<long long>();
        if(shares <= 0) return;
        J r = J::object();
        if(event == "ext_stop") {
            r["ticker"] = pos["ticker"]; r["stop"] = pos["stop"]; r["reason"] = reason; r["model"] = model_; r["plan_id"] = pos["plan_id"];
            led.append("ext_stop", r);
        } else {
            r["ticker"] = pos["ticker"]; r["reason"] = reason; r["model"] = model_; r["plan_id"] = pos["plan_id"]; r["exit_plan"] = "hold";
            led.append("plan_exit", r);
        }
        J in = stop_from && virt_ ? intent(pos, "x1s", "SELL", "STOP_LOSS", shares, t, J(), J(fnum(pos["stop"], "stop")), "exit", stop_from)
                                  : intent(pos, "xs", "SELL", "MARKET", shares, t, J(), J(), "exit");
        if(place(pos, in, t, led)) {
            pos["exiting"] = reason;
            if(virt_) virt_->update_prices(J::object());
            sync_order(pos, py_str(in["client_order_id"]), led);
        }
    }

    // ---- the cycle ----
    J cycle(std::optional<double> at = std::nullopt) {
        double t = at ? *at : now();
        J out = J::object();
        out["time"] = iso_s(t); out["placed"] = 0; out["killed"] = killed();
        if(!py_truthy(book["start_day"])) book["start_day"] = !s_.start_day.empty() ? s_.start_day : date_s(t);
        if(py_truthy(out["killed"])) return out;
        if(virt::weekday(day_of(t)) >= 5 || !(OPEN <= sod(t) && sod(t) < CLOSE)) { save(); return out; }
        auto led = ledger_at(t);
        sync(t, led);
        stop_watch(t, led);
        std::vector<J> plan_list = plans_fn_();
        J plans = J::object();
        for(auto &p : plan_list) plans[py_str(p["id"])] = p;
        long long before = order_count();
        ctl.reset();
        if(agent_fn_) {
            std::vector<J> vals;
            for(auto &p : plans) vals.push_back(p);
            try { ctl = agent_fn_(t, vals, book); } catch(const std::exception &) { ctl.reset(); }
            if(ctl) agent_tighten(t, led);
        }
        macro_doc_ = macro_mode_ != "off" ? osa_hold_macro::default_doc() : J();
        if(macro_mode_ != "off") macro_hold(plans, t, led);
        plan_exits(plans, t, led);
        if(hhmm(s_.entry_at) <= sod(t) && sod(t) <= hhmm(s_.cycle_until)) {
            adopt(plans, t, led);
            std::vector<std::string> keys;
            for(auto it = book["positions"].begin(); it != book["positions"].end(); ++it) keys.push_back(it.key());
            for(const auto &k : keys) {
                if(!book["positions"].contains(k)) continue;
                J &pos = book["positions"][k];
                std::string pid = py_str(pos["plan_id"]);
                day_orders(pos, plans.contains(pid) ? &plans[pid] : nullptr, t, led);
            }
        }
        retire(t);
        out["placed"] = order_count() - before;
        book["checked"] = iso_s(t);
        save();
        return out;
    }

    long long order_count() const {
        long long n = 0;
        for(auto &p : book["positions"]) n += (long long)p["orders"].size();
        return n;
    }

    void plan_exits(J &plans, double t, ledger::Writer &led) {
        std::vector<std::string> keys;
        for(auto it = book["positions"].begin(); it != book["positions"].end(); ++it) keys.push_back(it.key());
        for(const auto &k : keys) {
            J &pos = book["positions"][k];
            std::string pid = py_str(pos["plan_id"]);
            if(pos.contains("exiting") && py_truthy(pos["exiting"])) continue;
            std::optional<View> view;
            if(plans.contains(pid)) view = plan_view(plans[pid], t);
            std::string ticker = py_str(pos["ticker"]);
            if(pos["shares"].get<long long>() > 0) {
                std::string why;
                if(!view) why = "the plan is gone from the model book";
                else if(view->closed && (view->status == "STOPPED" || view->status == "SOLD")) why = view->close_reason;
                else if(view->closed && (view->status == "CANCELLED" || view->status == "EXPIRED")) why = view->close_reason;
                else if(t >= view->max_hold) why = "max hold " + date_s(view->max_hold) + " reached";
                else if(ctl && ctl->max_hold.count(ticker) && date_s(t) >= ctl->max_hold[ticker])
                    why = "agent: max hold shortened to " + ctl->max_hold[ticker];
                if(!why.empty()) exit_all(pos, t, led, why);
            } else if(py_str(pos["status"]) == "waiting") {
                std::string why;
                if(!view || view->closed) why = view ? view->close_reason : "the plan is gone from the model book";
                else if(t > view->entry_by) why = "buy-by passed";
                if(!why.empty()) {
                    for(const auto &cid : working(pos, "BUY")) cancel(pos, cid, led, why);
                    if(working(pos).empty()) { pos["status"] = "done"; pos["close_reason"] = why; }
                }
            }
        }
    }

    long long open_count() const {
        long long n = 0;
        for(auto &p : book["positions"]) { std::string s = py_str(p["status"]); if(s == "waiting" || s == "open") n++; }
        return n;
    }
    double working_buys() const {
        std::vector<double> v;
        for(auto &p : book["positions"])
            for(auto &o : p["orders"])
                if(working_status(o["status"]) && py_str(o["side"]) == "BUY") v.push_back(double(o["qty"].get<long long>()) * f0(o["limit"]));
        return fsum(v);
    }
    double exposure() const {
        std::vector<double> held;
        for(auto &p : book["positions"]) held.push_back(fnum(p["cost"], "cost"));
        return fsum(held) + working_buys();
    }

    void adopt(J &plans, double t, ledger::Writer &led) {
        long long start = day_of(entry_discipline::naive_et(py_str(book["start_day"]) + "T00:00:00"));
        std::set<std::string> mine;
        for(auto &p : book["positions"]) mine.insert(py_str(p["plan_id"]));
        for(auto &c : book["closed"]) mine.insert(py_str(c["plan_id"]));
        std::vector<std::string> fresh;
        for(auto it = plans.begin(); it != plans.end(); ++it)
            if(!mine.count(it.key()) && !book["skipped"].contains(it.key())) fresh.push_back(it.key());
        std::stable_sort(fresh.begin(), fresh.end(), [&](const std::string &a, const std::string &b) {
            const J &x = plans[a], &y = plans[b];
            std::string ix = py_str(x["issued"]), iy = py_str(y["issued"]);
            if(ix != iy) return ix < iy;
            return -score(x) < -score(y);
        });
        for(const auto &id : fresh) {
            const J &plan = plans[id];
            View view = plan_view(plan, t);
            if(!view.known || day_of(view.issued) < start || view.closed || t > view.entry_by) continue;
            std::string ticker = py_str(plan["product"]);
            if(ctl && ctl->drop.count(ticker)) { skip(plan, led, "agent: dropped in review (" + ctl->drop[ticker] + ")"); continue; }
            bool manual = py_truthy(get(plan, "manual"));       // the owner's ticket: never held back by the plan count
            if(!manual && !ai_free() && double(open_count()) >= s_.d(s_.max_open_plans)) { skip(plan, led, py_str(s_.max_open_plans) + " plans open already"); continue; }
            bool held = false;
            for(auto &p : book["positions"]) {
                std::string s = py_str(p["status"]);
                if(py_str(p["ticker"]) == ticker && (s == "waiting" || s == "open")) held = true;
            }
            if(held) { skip(plan, led, "the ticker is held by another plan"); continue; }
            J pos = J::object();
            pos["plan_id"] = plan["id"]; pos["ticker"] = plan["product"]; pos["issued"] = plan["issued"]; pos["adopted"] = iso_s(t);
            pos["status"] = "waiting"; pos["shares"] = 0; pos["cost"] = 0.0; pos["proceeds"] = 0.0; pos["realized"] = 0.0;
            pos["stop"] = fnum(plan["stop"], "stop"); pos["plan_stop"] = fnum(plan["stop"], "stop");
            pos["breakeven_after"] = plan.contains("breakeven_after") ? plan["breakeven_after"] : J();
            pos["orders"] = J::object(); pos["targets_sold"] = J::array(); pos["adds_filled"] = J::array(); pos["side"] = "long";
            pos["model"] = model_;
            if(manual) pos["manual"] = true;
            book["positions"][id] = pos;
            J r = J::object();
            r["ticker"] = plan["product"]; r["plan_id"] = plan["id"]; r["model"] = model_; r["entry_low"] = plan["entry_low"];
            r["entry_high"] = plan["entry_high"]; r["entry_by"] = plan["entry_by"]; r["stop"] = plan["stop"]; r["side"] = "long";
            led.append("hold_adopt", r);
        }
    }
    static double score(const J &p) { return p.contains("score") && py_truthy(p["score"]) ? fnum(p["score"], "score") : 0.0; }
    // personal 12/07: an ai_trader hold core (agent.own_trades) gets no rules or limits (holds trade only dry_run / virtual):
    // no open plan count, no max exposure (settled cash still applies: it cannot spend money it does not have), no
    // minimum price, no macro wait or shrink; its plan's own "shares" / "dollars" size the buy
    // (review 12/10 L2: virtual / dry_run only, so a later paper / live hold can never trade with no exposure cap)
    bool ai_free() const {
        return (paths_.mode == "virtual" || paths_.mode == "dry_run") && py_truthy(get(s_.agent, "own_trades")) && py_truthy(get(s_.agent, "enabled"));
    }

    void skip(const J &plan, ledger::Writer &led, const std::string &why) {
        book["skipped"][py_str(plan["id"])] = why;
        J r = J::object();
        r["ticker"] = plan["product"]; r["plan_id"] = plan["id"]; r["model"] = model_; r["reason"] = why;
        led.append("hold_skip", r);
    }

    // today's DAY orders of one position, placed once a day (and the sells re-placed when the shares held change)
    void day_orders(J &pos, const J *plan, double t, ledger::Writer &led) {
        std::string st = py_str(pos["status"]);
        if(!plan || (st != "waiting" && st != "open") || (pos.contains("exiting") && py_truthy(pos["exiting"]))) return;
        View view = plan_view(*plan, t);
        std::string ticker = py_str(pos["ticker"]);
        auto last = last_price(ticker, t);
        std::string today = date_s(t);
        bool held_back = ctl && ctl->hold.count(ticker);
        double size = 1.0;
        if(ctl) size = std::min(1.0, ctl->sizes.count(ticker) ? ctl->sizes[ticker] : 1.0);
        std::set<std::string> placed_today;
        for(auto &o : pos["orders"]) if(py_str(o["day"]) == today) placed_today.insert(py_str(o["leg"]));
        auto [macro_wait, macro_factor] = macro_entry(pos, *plan, view, t, led);
        if(ai_free()) { macro_wait = false; macro_factor = 1.0; }
        size *= macro_factor;
        double buy_pad = s_.d(s_.buy_pad_pct), sell_pad = s_.d(s_.sell_pad_pct);
        if(st == "waiting" && !placed_today.count("e") && t <= view.entry_by && !view.closed) {
            if(!last || (!ai_free() && *last < s_.d(s_.min_price)) || *last <= fnum(pos["stop"], "stop")) return;
            if(held_back || macro_wait) return;
            double limit = py_round(std::min(fnum((*plan)["entry_high"], "entry_high"), *last * (1 + buy_pad / 100)), 2);
            double weight = plan->contains("entry_weight") ? fnum((*plan)["entry_weight"], "w") : 0.5;
            long long qty = (long long)std::floor(s_.d(s_.plan_dollars) * weight * size / limit);
            if(py_truthy(get(*plan, "manual")) && py_truthy(get(*plan, "shares")))     // the owner's ticket: its own shares
                qty = (long long)fnum((*plan)["shares"], "shares");
            auto bounded = [](double v) -> long long { return std::isfinite(v) && v > 0 ? (long long)std::min(v, 1e9) : 0; };   // L3
            if(ai_free() && py_truthy(get(*plan, "ai_shares"))) qty = bounded(fnum((*plan)["ai_shares"], "ai_shares"));
            else if(ai_free() && py_truthy(get(*plan, "ai_dollars"))) qty = bounded(std::floor(fnum((*plan)["ai_dollars"], "ai_dollars") / limit));
            if(qty >= 1 && buy_ok(double(qty) * limit, led, pos))
                place(pos, intent(pos, "e", "BUY", "LIMIT", qty, t, J(limit)), t, led);
            return;
        }
        if(st != "open" || pos["shares"].get<long long>() <= 0) return;
        bool sold_any = get(pos, "targets_sold").is_array() && !pos["targets_sold"].empty();
        if(!sold_any && !held_back && !macro_wait) {
            const J &adds = get(*plan, "adds");
            int i = 0;
            if(adds.is_array()) for(auto &add : adds) {
                std::string leg = "a" + std::to_string(++i);
                if(has_str(get(pos, "adds_filled"), leg) || placed_today.count(leg)) continue;
                double limit = py_round(fnum(add["price"], "price"), 2);
                if(last && limit > *last * (1 + buy_pad / 100)) continue;
                long long qty = (long long)std::floor(s_.d(s_.plan_dollars) * fnum(add["weight"], "weight") * size / limit);
                if(qty >= 1 && buy_ok(double(qty) * limit, led, pos))
                    place(pos, intent(pos, leg, "BUY", "LIMIT", qty, t, J(limit)), t, led);
            }
        } else if(sold_any) {
            for(const auto &cid : working(pos, "BUY")) cancel(pos, cid, led, "Sell 1 filled: no more adds");
        }
        static const std::set<std::string> exit_legs = {"xs", "x1s"};
        if(!working(pos, "SELL", &exit_legs).empty()) return;
        auto sells = working(pos, "SELL");
        if(!sells.empty() && pos.contains("sells_for") && pos["sells_for"].is_number() && pos["sells_for"].get<long long>() == pos["shares"].get<long long>())
            return;
        for(const auto &cid : sells) cancel(pos, cid, led, "sells re-placed for the shares held");
        long long left = pos["shares"].get<long long>();
        const J &targets = get(*plan, "targets");
        size_t n = targets.is_array() ? targets.size() : 0;
        std::vector<double> lowered;
        if(ctl && ctl->targets.count(ticker)) lowered = ctl->targets[ticker];
        for(size_t i = 1; i <= n; i++) {
            const J &tg = targets[i - 1];
            std::string leg = "x" + std::to_string(i) + "t";
            if(has_str(get(pos, "targets_sold"), leg)) continue;
            bool last_target = true;
            for(size_t j = i + 1; j <= n; j++) if(!has_str(get(pos, "targets_sold"), "x" + std::to_string(j) + "t")) last_target = false;
            long long qty = last_target ? left : (long long)std::nearbyint(double(left) * fnum(tg["part"], "part"));
            if(qty < 1) continue;
            double limit = fnum(tg["price"], "price");
            if(i - 1 < lowered.size()) limit = std::min(limit, lowered[i - 1]);
            if(last) limit = std::max(limit, *last * (1 - sell_pad / 100));
            if(place(pos, intent(pos, leg, "SELL", "LIMIT", qty, t, J(py_round(limit, 2)), J(), "exit"), t, led)) left -= qty;
        }
        pos["sells_for"] = pos["shares"];
        J st_targets = J::array();
        for(double x : lowered) st_targets.push_back(x);
        pos["sells_targets"] = st_targets;
    }

    // ---- the macro events (hold_macro.h): the entry stage (plan / trading) and the hold stage (warnings / follow)
    static osa_macro::When when_of(double t) { osa_macro::When w; w.day = (long)day_of(t); w.sec = sod(t); return w; }
    // one macro_advice ledger line per position, stage, advice and day; true when it is new
    bool macro_log(J &pos, const std::string &stage, const J &adv, double t, ledger::Writer &led) {
        std::string key = date_s(t) + ":" + stage + ":" + py_str(adv["action"]) + ":" + py_str(adv["event"]);
        if(!pos.contains("macro_logged")) pos["macro_logged"] = J::array();
        J &seen = pos["macro_logged"];
        if(has_str(seen, key)) return false;
        seen.push_back(key);
        while(seen.size() > 20) seen.erase(0);
        J r = J::object();
        r["ticker"] = pos["ticker"]; r["plan_id"] = pos["plan_id"]; r["model"] = model_; r["stage"] = stage; r["action"] = adv["action"];
        r["factor"] = adv.contains("factor") ? adv["factor"] : J(1.0); r["macro_event"] = adv["event"]; r["reason"] = adv["reason"];
        r["mode"] = macro_mode_;
        led.append("macro_advice", r);
        return true;
    }
    // (wait for the release, size factor) for today's buys; shadow: logged only
    std::pair<bool, double> macro_entry(J &pos, const J &plan, const View &view, double t, ledger::Writer &led) {
        if(macro_mode_ == "off") return {false, 1.0};
        J adv = osa_hold_macro::entry_advice(macro_cfg_, (long)day_of(view.entry_by), when_of(t), plan, &macro_doc_);
        std::string action = py_str(adv["action"]);
        if(action == "none") return {false, 1.0};
        macro_log(pos, "entry", adv, t, led);
        if(macro_mode_ != "on") return {false, 1.0};
        return {action == "wait_release", action == "smaller" ? fnum(adv["factor"], "factor") : 1.0};
    }
    // a held position with an event ahead (tighten: the stop to the cost; reduce: sell half) or a hot / hawkish reading
    // in its watch groups (watch: logged); once per event; shadow: logged only
    void macro_hold(J &plans, double t, ledger::Writer &led) {
        std::vector<std::string> keys;
        for(auto it = book["positions"].begin(); it != book["positions"].end(); ++it) keys.push_back(it.key());
        for(const auto &k : keys) {
            J &pos = book["positions"][k];
            if(pos["shares"].get<long long>() <= 0 || (pos.contains("exiting") && py_truthy(pos["exiting"]))) continue;
            std::string pid = py_str(pos["plan_id"]);
            J row = plans.contains(pid) && py_truthy(plans[pid]) ? plans[pid] : J::object();
            J adv = osa_hold_macro::hold_advice(macro_cfg_, when_of(t), row, &macro_doc_);
            std::string action = py_str(adv["action"]);
            if(action == "none") continue;
            macro_log(pos, "hold", adv, t, led);
            if(macro_mode_ != "on" || action == "watch" || has_str(get(pos, "macro_acts"), py_str(adv["event"]))) continue;
            if(!pos.contains("macro_acts")) pos["macro_acts"] = J::array();
            pos["macro_acts"].push_back(adv["event"]);
            long long shares = pos["shares"].get<long long>();
            if(action == "tighten") {
                double be = py_round(fnum(pos["cost"], "cost") / double(shares) * (1 + FEE), 4);
                auto last = last_price(py_str(pos["ticker"]), t);
                if(be > fnum(pos["stop"], "stop") && (!last || be < *last)) {
                    pos["stop"] = be;
                    J r = J::object();
                    r["ticker"] = pos["ticker"]; r["stop_price"] = be; r["model"] = model_; r["note"] = "macro: tighten (" + py_str(adv["reason"]) + ")";
                    led.append("stop_level", r);
                }
            } else {
                long long half = shares / 2;
                if(half >= 1) {
                    for(const auto &cid : working(pos, "SELL")) cancel(pos, cid, led, "macro reduce: sells re-placed after it");
                    J r = J::object();
                    r["ticker"] = pos["ticker"]; r["reason"] = adv["reason"]; r["model"] = model_; r["plan_id"] = pos["plan_id"]; r["exit_plan"] = "hold";
                    led.append("plan_exit", r);
                    place(pos, intent(pos, "xs", "SELL", "MARKET", half, t, J(), J(), "exit"), t, led);
                    pos["sells_for"] = nullptr;
                }
            }
        }
    }

    // the agent's valid decisions on held positions now: a raised stop, a warning review's sell / trim (once per
    // decision), lowered targets (the sells re-placed); only ever more careful
    void agent_tighten(double t, ledger::Writer &led) {
        std::vector<std::string> keys;
        for(auto it = book["positions"].begin(); it != book["positions"].end(); ++it) keys.push_back(it.key());
        for(const auto &k : keys) {
            J &pos = book["positions"][k];
            std::string tk = py_str(pos["ticker"]);
            long long shares = pos["shares"].get<long long>();
            if(ctl->stops.count(tk) && ctl->stops[tk] > fnum(pos["stop"], "stop") && shares > 0) {
                pos["stop"] = py_round(ctl->stops[tk], 4);
                J r = J::object();
                r["ticker"] = tk; r["stop_price"] = pos["stop"]; r["model"] = model_; r["note"] = "agent: plan_adjust raised the stop";
                led.append("stop_level", r);
            }
            J want = J::array();
            if(ctl->targets.count(tk)) for(double x : ctl->targets[tk]) want.push_back(x);
            J have = pos.contains("sells_targets") ? pos["sells_targets"] : J::array();
            if(!py_eq(want, have) && shares > 0) pos["sells_for"] = nullptr;
            if(!ctl->acts.count(tk) || shares <= 0 || (pos.contains("exiting") && py_truthy(pos["exiting"]))) continue;
            const auto &act = ctl->acts[tk];
            if(has_str(get(pos, "agent_acts"), act[2])) continue;
            if(!pos.contains("agent_acts")) pos["agent_acts"] = J::array();
            pos["agent_acts"].push_back(act[2]);
            if(act[0] == "sell") {
                exit_all(pos, t, led, "agent: warning review sell (" + act[1] + ")");
            } else {
                long long half = shares / 2;
                if(half >= 1) {
                    for(const auto &cid : working(pos, "SELL")) cancel(pos, cid, led, "agent trim: sells re-placed after it");
                    J r = J::object();
                    r["ticker"] = tk; r["reason"] = "agent: warning review trim (" + act[1] + ")"; r["model"] = model_;
                    r["plan_id"] = pos["plan_id"]; r["exit_plan"] = "hold";
                    led.append("plan_exit", r);
                    place(pos, intent(pos, "xs", "SELL", "MARKET", half, t, J(), J(), "exit"), t, led);
                    pos["sells_for"] = nullptr;
                }
            }
        }
    }

    bool buy_ok(double cost, ledger::Writer &led, const J &pos) {
        std::string why;
        if(!ai_free() && exposure() + cost > s_.d(s_.max_exposure) + 1e-6) {
            why = "max exposure " + fmt_commas_0f(s_.d(s_.max_exposure));
        } else {
            J settled = broker_->settled_cash();
            double reserved = working_buys();
            if(!settled.is_null() && cost > fnum(settled, "settled") - reserved + 1e-6)
                why = "settled cash " + fmt_commas(fnum(settled, "settled") - reserved, 2) + " under " + fmt_commas(cost, 2) + " (buys only with settled cash)";
        }
        if(!why.empty()) {
            J r = J::object();
            r["ticker"] = pos["ticker"]; r["plan_id"] = pos["plan_id"]; r["model"] = model_; r["reason"] = why; r["counts"] = false;
            led.append("risk_refusal", r);
            return false;
        }
        return true;
    }

    void retire(double t) {
        std::vector<std::string> keys;
        for(auto it = book["positions"].begin(); it != book["positions"].end(); ++it) keys.push_back(it.key());
        for(const auto &k : keys) {
            J &pos = book["positions"][k];
            bool exiting = pos.contains("exiting") && py_truthy(pos["exiting"]);
            bool sold_any = get(pos, "targets_sold").is_array() && !pos["targets_sold"].empty();
            if(pos["shares"].get<long long>() <= 0 && working(pos).empty() && (py_str(pos["status"]) == "done" || exiting || sold_any)) {
                pos["status"] = "closed";
                pos["closed"] = iso_s(t);
                if(!pos.contains("close_reason")) pos["close_reason"] = exiting ? pos["exiting"] : J(sold_any ? "every sell filled" : "done");
                J moved = pos;
                book["closed"].insert(book["closed"].begin(), moved);
                book["positions"].erase(k);
            }
        }
        while(book["closed"].size() > 500) book["closed"].erase(book["closed"].size() - 1);
    }

    // ---- reports ----
    J results(std::optional<J> plans_in = std::nullopt, std::optional<double> at = std::nullopt) {
        double t = at ? *at : now();
        J plans = J::object();
        if(plans_in) plans = *plans_in;
        else for(auto &p : plans_fn_()) plans[py_str(p["id"])] = p;
        J rows = J::array();
        std::vector<const J *> all;
        for(auto &p : book["positions"]) all.push_back(&p);
        for(auto &p : book["closed"]) all.push_back(&p);
        for(const J *pp : all) {
            const J &pos = *pp;
            long long shares = pos["shares"].get<long long>();
            std::optional<double> last;
            if(shares > 0) last = last_price(py_str(pos["ticker"]), t);
            bool has_last = last && *last != 0;
            double invested = pos.contains("bought_value") ? fnum(pos["bought_value"], "b") : 0.0;
            double value = (pos.contains("proceeds") ? fnum(pos["proceeds"], "p") : 0.0) + (has_last ? double(shares) * *last : 0.0);
            std::string pid = py_str(pos["plan_id"]);
            J plan = plans.contains(pid) && py_truthy(plans[pid]) ? plans[pid] : J::object();
            J r = J::object();
            r["model"] = model_; r["core"] = core_; r["plan_id"] = pos["plan_id"]; r["ticker"] = pos["ticker"]; r["side"] = "long";
            r["status"] = pos["status"]; r["shares"] = shares; r["invested"] = py_round(invested, 2);
            r["realized"] = py_round(pos.contains("realized") ? fnum(pos["realized"], "r") : 0.0, 2);
            r["open_value"] = has_last ? J(py_round(double(shares) * *last, 2)) : J();
            r["result_pct"] = invested != 0 ? J(py_round((value / invested - 1) * 100, 2)) : J();
            r["plan_result_pct"] = !plan.contains("result_pct") || plan["result_pct"].is_null() ? J() : J(py_round(fnum(plan["result_pct"], "r") * 100, 2));
            r["plan_status"] = plan.contains("status") ? plan["status"] : J();
            r["close_reason"] = pos.contains("close_reason") ? pos["close_reason"] : J("");
            rows.push_back(r);
        }
        return rows;
    }

    J status() const {
        J open = J::object();
        for(auto &p : book["positions"]) {
            J o = J::object();
            o["status"] = p["status"]; o["shares"] = p["shares"]; o["stop"] = p["stop"]; o["working"] = (long long)working(p).size();
            open[py_str(p["ticker"])] = o;
        }
        J r = J::object();
        r["model"] = model_; r["core"] = core_; r["mode"] = paths_.mode; r["start_day"] = get(book, "start_day");
        r["open"] = open; r["closed"] = (long long)book["closed"].size(); r["checked"] = get(book, "checked");
        return r;
    }

private:
    std::string model_;
    ModelInfo info_;
    Paths paths_;
    Settings s_;
    broker::Broker *broker_;
    virt::VirtualBroker *virt_ = nullptr;
    broker::DryRunBroker *dry_ = nullptr;
    Bars bars_fn_;
    Clock clock_;
    std::string core_;
    PlansFn plans_fn_;
    AgentFn agent_fn_;
    std::map<std::string, mtf::TB> bars_;
    bool synced_ = false;
    J macro_cfg_, macro_doc_;
    std::string macro_mode_ = "off";
};

// ---------------------------------------------------------------- the website's status file (h6)
// proc/admin/osa_hold_trader/<model>_<core>_<mode>.json under the MAIN root, uploaded with the rest of proc/admin
// (automate/osa_admin_upload.sh osa_hold_trader, off the web root; the hold manager runs it after trader passes):
// positions, fills and results only, no keys, no news, no paths (broker/hold.py write_status's twin)
inline const int STATUS_FILL_DAYS = 30;
inline std::string status_path(const std::string &main_root, const std::string &model, const std::string &core, const std::string &mode) {
    return main_root + "/proc/admin/osa_hold_trader/" + model + "_" + core + "_" + mode + ".json";
}
// the filled orders of the last `days` days from the hold ledgers, newest first (at most 200)
inline J recent_fills(const Paths &paths, double now, int days = STATUS_FILL_DAYS) {
    std::vector<J> out;
    for(int back = days; back >= 0; back--) {
        double t = now - double(back) * 86400.0;
        std::string path = paths.ledger(t);
        std::error_code ec;
        if(!fs::exists(path, ec)) continue;
        std::map<std::string, J> intents;
        for(auto &r : ledger::Writer::read_records_py(path)) {
            std::string ev = py_str(get(r, "event"));
            if(ev == "placed") {
                J i = get(r, "intent");
                if(i.is_object()) intents[py_str(get(i, "client_order_id"))] = i;
            } else if(ev == "status" && (py_str(get(r, "status")) == "FILLED" || py_str(get(r, "status")) == "PARTIAL_FILLED") &&
                      r.contains("filled_price") && !r["filled_price"].is_null()) {
                auto it = intents.find(py_str(get(r, "client_order_id")));
                J i = it != intents.end() ? it->second : J::object();
                J f = J::object();
                f["time"] = get(r, "time"); f["ticker"] = get(r, "ticker"); f["side"] = get(i, "side"); f["position_side"] = "long";
                f["leg"] = get(i, "leg"); f["order_type"] = get(i, "order_type"); f["shares"] = get(r, "filled_qty");
                f["price"] = get(r, "filled_price"); f["status"] = get(r, "status"); f["plan_id"] = get(i, "plan_id");
                out.push_back(f);
            }
        }
    }
    std::stable_sort(out.begin(), out.end(), [](const J &a, const J &b) {
        return (a["time"].is_string() ? a["time"].get<std::string>() : "") > (b["time"].is_string() ? b["time"].get<std::string>() : "");
    });
    J arr = J::array();
    for(size_t i = 0; i < out.size() && i < 200; i++) arr.push_back(out[i]);
    return arr;
}
// Python's round(sum(values), 2) keeping its type: the int 0 when no value is a float
inline J round_sum(const std::vector<J> &values) {
    std::vector<double> v;
    bool any_float = false;
    for(auto &x : values) { v.push_back(x.is_null() ? 0.0 : fnum(x, "n")); any_float = any_float || x.is_number_float(); }
    if(!any_float) { long long n = 0; for(double d : v) n += (long long)d; return J(n); }
    return J(py_round(fsum(v), 2));
}
inline std::string write_status(HoldTrader &tr, const std::string &main_root, const std::string &owner, double now) {
    J cash = tr.broker()->cash_balances();
    J rows = tr.results(std::nullopt, now);
    J positions = J::array();
    for(auto &p : tr.book["positions"]) {
        long long shares = p["shares"].get<long long>();
        std::optional<double> last;
        if(shares > 0) last = tr.last_price(py_str(p["ticker"]), now);
        J r = J::object();
        r["ticker"] = p["ticker"]; r["plan_id"] = p["plan_id"]; r["status"] = p["status"]; r["shares"] = shares;
        r["avg_cost"] = shares ? J(py_round(fnum(p["cost"], "cost") / double(shares), 4)) : J();
        r["last"] = last ? J(*last) : J(); r["stop"] = p["stop"]; r["targets_sold"] = p.contains("targets_sold") ? p["targets_sold"] : J::array();
        r["side"] = "long"; r["adopted"] = get(p, "adopted"); r["working"] = (long long)tr.working(p).size();
        positions.push_back(r);
    }
    std::vector<J> ov, real;
    for(auto &r : rows) { ov.push_back(py_truthy(r["open_value"]) ? r["open_value"] : J(0)); real.push_back(r["realized"]); }
    J open_value = round_sum(ov);
    J settled = get(cash, "settled"), unsettled = get(cash, "unsettled");
    J equity;
    if(!settled.is_null())
        equity = py_round((py_truthy(settled) ? fnum(settled, "s") : 0.0) + (py_truthy(unsettled) ? fnum(unsettled, "u") : 0.0) + fnum(open_value, "ov"), 2);
    J account = J::object();
    account["start_cash"] = tr.settings().virtual_cash; account["settled"] = settled; account["unsettled"] = unsettled;
    account["open_value"] = open_value; account["equity"] = equity; account["realized"] = round_sum(real);
    J doc = J::object();
    doc["version"] = 1; doc["model"] = tr.model(); doc["core"] = tr.core(); doc["owner"] = owner; doc["mode"] = tr.paths().mode;
    doc["production"] = tr.paths().production; doc["updated"] = iso_s(now); doc["start_day"] = get(tr.book, "start_day"); doc["side"] = "long";
    doc["account"] = account; doc["positions"] = positions; doc["fills"] = recent_fills(tr.paths(), now); doc["results"] = rows;
    doc["killed"] = !tr.killed().empty();
    std::string path = status_path(main_root, tr.model(), tr.core(), tr.paths().mode);
    write_json_atomic(path, doc, false);
    return path;
}

inline std::unique_ptr<broker::Broker> make_broker(const std::string &mode, const Paths &paths, const Settings &s, const std::string &core,
                                                   HoldTrader::Bars bars, HoldTrader::Clock clock) {
    if(mode == "dry_run") return std::make_unique<broker::DryRunBroker>(s.cash(), paths.dir() + "/dry_run_orders.json");
    J owner = J::object();
    owner["model"] = paths.model;
    owner["core"] = core;
    return std::make_unique<virt::VirtualBroker>(paths.account(), s.cash(), std::move(bars), std::move(clock), s.model(), paths.dir(),
                                                 nullptr, virt::PRICE_BAND_PCT, owner);
}

inline std::string hold_env(const char *k) { const char *v = std::getenv(k); return v ? std::string(v) : std::string(); }
inline std::string expand(const std::string &p) {
    if(!p.empty() && p[0] == '~') return hold_env("HOME") + p.substr(1);
    return p;
}

struct Core { std::string name, root, main; bool production = true; };

// --core NAME, else $OSA_TAM_CORE / $OSA_FAM_CORE, else main; a dev core must exist (osa_hold_core.sh init)
inline Core resolve_core(const std::string &model, const std::string &name_in, const std::string &data_dir) {
    std::string main = !data_dir.empty() ? data_dir : !hold_env("OSA_DATA").empty() ? hold_env("OSA_DATA") : !hold_env("OSAdata").empty() ? hold_env("OSAdata") : "~/osa_data";
    main = expand(main);
    std::string up = model == "tam" ? "OSA_TAM_CORE" : "OSA_FAM_CORE";
    std::string name = !name_in.empty() ? name_in : !hold_env(up.c_str()).empty() ? hold_env(up.c_str()) : "main";
    if(name == "main") return {"main", main, main, true};
    static const std::regex ok("^[A-Za-z0-9_-]+$");
    if(!std::regex_match(name, ok)) throw HoldError("bad core name " + pyjson::py_repr(name) + " (letters, digits, _ -)");
    std::string root = main + "/cores/hold/" + model + "/" + name;
    std::error_code ec;
    if(!fs::is_directory(root, ec)) throw HoldError(model + " core " + name + ": no " + root + " (osa_hold_core.sh init " + model + " " + name + ")");
    return {name, root, main, false};
}

// ---------------------------------------------------------------- the replay (hold_replay.py)
inline std::vector<long long> trading_days(long long first, long long last) {
    std::vector<long long> out;
    for(long long d = first; d <= last; d++) if(::hold::is_trading_day(d)) out.push_back(d);
    return out;
}
// [(time, cycle | stops)] of one day: cycles from entry_at every 15 min (TAM) / hourly (FAM) to cycle_until, at :20;
// TAM a stop watch pass every 5 minutes 09:35-15:55 at :10, FAM one at fam_stop_at :40
inline std::vector<std::pair<double, std::string>> schedule(const std::string &model, long long day, const Settings &s) {
    std::vector<std::pair<double, std::string>> out;
    double step = model == "fam" ? 3600 : 900;
    for(double t = virt::at(day, hhmm(s.entry_at)); t <= virt::at(day, hhmm(s.cycle_until)); t += step) out.push_back({t + 20, "cycle"});
    if(model == "fam") out.push_back({virt::at(day, hhmm(s.fam_stop_at)) + 40, "stops"});
    else for(double t = virt::at(day, 9 * 3600 + 35 * 60); t < virt::at(day, CLOSE); t += BAR) out.push_back({t + 10, "stops"});
    std::sort(out.begin(), out.end());
    return out;
}

// Python's str() of a float / int / None for the summary's '-' columns
inline std::string py_s(const J &v) { return v.is_null() ? "-" : py_str(v); }
inline std::string pad_left(const std::string &s, size_t w) { return s.size() >= w ? s : std::string(w - s.size(), ' ') + s; }
inline std::string pad_right(const std::string &s, size_t w) { return s.size() >= w ? s : s + std::string(w - s.size(), ' '); }
// the first n code points of a UTF-8 text (Python's s[:n])
inline std::string head_cp(const std::string &s, size_t n) {
    size_t i = 0, cps = 0;
    while(i < s.size() && cps < n) {
        unsigned char c = (unsigned char)s[i];
        i += c < 0x80 ? 1 : c < 0xE0 ? 2 : c < 0xF0 ? 3 : 4;
        cps++;
    }
    return s.substr(0, std::min(i, s.size()));
}

inline std::string summarize(const std::string &model, const J &rows, HoldTrader &tr) {
    long long taken = 0, closed = 0;
    std::vector<double> ov, real;
    for(auto &r : rows) {
        if(py_truthy(r["invested"])) taken++;
        if(py_str(r["status"]) == "closed") closed++;
        ov.push_back(r["open_value"].is_null() ? 0.0 : fnum(r["open_value"], "ov"));
        real.push_back(fnum(r["realized"], "r"));
    }
    J cash = tr.broker()->cash_balances();
    J held = tr.broker()->positions();
    double open_value = fsum(ov);
    double settled = fnum(cash["settled"], "settled"), unsettled = py_truthy(cash["unsettled"]) ? fnum(cash["unsettled"], "u") : 0.0;
    double equity = settled + unsettled + open_value;
    double start = tr.settings().cash();
    std::vector<std::string> names;
    for(auto it = held.begin(); it != held.end(); ++it) names.push_back(it.key());
    std::sort(names.begin(), names.end());
    std::string hs;
    for(size_t i = 0; i < names.size(); i++) hs += (i ? ", " : "") + names[i] + " " + py_str(held[names[i]]);
    if(hs.empty()) hs = "-";
    std::string text = "hold replay " + model + ": " + std::to_string(rows.size()) + " plans taken, " + std::to_string(taken) + " with fills, " +
                       std::to_string(closed) + " closed\n";
    text += "virtual account: settled " + fmt("%.2f", settled) + ", unsettled " + fmt("%.2f", fnum(cash["unsettled"], "u")) + ", held " + hs + "\n";
    text += "equity " + fmt("%.2f", equity) + " (" + fmt("%+.2f", equity - start) + ", " + fmt("%+.2f", (equity / start - 1) * 100) +
            "%): realized " + fmt("%.2f", fsum(real)) + ", open positions marked at " + fmt("%.2f", open_value) + "\n";
    for(auto &r : rows) {
        text += "  " + pad_right(py_str(r["ticker"]), 6) + " " + pad_right(py_str(r["status"]), 8) + " inv " + pad_left(fmt("%.2f", fnum(r["invested"], "i")), 9) +
                " real " + pad_left(fmt("%.2f", fnum(r["realized"], "r")), 8) + " open " + pad_left(py_s(r["open_value"]), 9) + " res " +
                pad_left(py_s(r["result_pct"]), 7) + "% plan " + pad_left(py_s(r["plan_result_pct"]), 7) + "% (" +
                (r["plan_status"].is_null() ? "None" : py_str(r["plan_status"])) + ") " + head_cp(py_str(r["close_reason"]), 50) + "\n";
    }
    return text;
}

// csv.DictWriter(f, fieldnames=list(rows[0])) with newline='': str() of each value, None as '', \r\n line ends
inline std::string results_csv(const J &rows) {
    if(rows.empty()) return "";
    auto cell = [](const J &v) {
        std::string s = v.is_null() ? "" : v.is_boolean() ? (v.get<bool>() ? "True" : "False") : py_str(v);
        if(s.find_first_of(",\"\r\n") != std::string::npos) {
            std::string q = "\"";
            for(char c : s) { if(c == '"') q += "\"\""; else q += c; }
            return q + "\"";
        }
        return s;
    };
    std::string out;
    std::vector<std::string> keys;
    for(auto it = rows[0].begin(); it != rows[0].end(); ++it) keys.push_back(it.key());
    for(size_t i = 0; i < keys.size(); i++) out += (i ? "," : "") + cell(J(keys[i]));
    out += "\r\n";
    for(auto &r : rows) {
        for(size_t i = 0; i < keys.size(); i++) out += (i ? "," : "") + cell(r.contains(keys[i]) ? r[keys[i]] : J());
        out += "\r\n";
    }
    return out;
}

}  // namespace holdtr
}  // namespace otr

#endif
