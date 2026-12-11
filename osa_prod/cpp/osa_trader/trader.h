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

// trader.h: the SIP trader's cycle: read the day trade plan, refresh the trend reads, sync our orders, place exits for
// what we hold, enter new positions inside the entry window, and flatten at the end of the day (extended hours: three
// sessions, each traded from its own list, limit orders and a watched stop outside 9:30-16:00).
//
// The C++ production version of python/osa_sip/osa_sip/broker/trader.py (the Python file stays the development
// version and the reference; tests: python/osa_sip/tests/test_trader_cycle_cpp.py). One Trader per run, as cron and
// the trader manager start it; all state lives in the day's ledger. The class is split over trader_*.inc fragments
// (included inside the class body), one per area of trader.py.

#ifndef OSA_TRADER_TRADER_H
#define OSA_TRADER_TRADER_H

#include <filesystem>
#include <functional>
#include <map>
#include <optional>
#include <regex>
#include <set>

#include "../osa_sip_run/sip_run_intraday.h"
#include "agbrf.h"
#include "analogs.h"
#include "agent.h"
#include "bar_cache.h"
#include "bots.h"
#include "broker.h"
#include "carry.h"
#include "csv_frame.h"
#include "depth.h"
#include "facts.h"
#include "flatten_price.h"
#include "human.h"
#include "kill.h"
#include "ledger.h"
#include "leveraged.h"
#include "manual.h"
#include "market_calendar.h"
#include "news_gate.h"
#include "mtf.h"
#include "mtf_feed.h"
#include "news.h"
#include "order_guard.h"
#include "patterns.h"
#include "planner.h"
#include "pre_buy.h"
#include "pyre.h"
#include "risk.h"
#include "settings.h"
#include "setups.h"
#include "strategy.h"
#include "tox_flags.h"
#include "toxicity.h"
#include "china_timing.h"
#include "personal_quota.h"
#include "explosive.h"
#include "plan_rules.h"
#include "corrections.h"
#include "etf_fast.h"
#include "evidence.h"
#include "regime.h"
#include "news_slots.h"
#include "runner.h"
#include "techcheck.h"
#include "entry_discipline.h"
#include "cone_gate.h"
#include "macro_gate.h"
#include "htf.h"
#include "similar.h"
#include "trader_py.h"

namespace otr {
namespace trader {

namespace fs = std::filesystem;

inline const int RATE_WARN_MINUTES = 15, RATE_WARN_COUNT = 5;
inline const std::vector<std::string> &LEVEL_KEYS() {
    static const std::vector<std::string> v{"Buy_Start", "Add_Price", "Stop_Exit", "Sell_Target_1", "Sell_Target_2", "Reward_Risk",
                                            "Direction", "Exit_Plan", "Trail_Cap", "Align_Bypass", "Stop_Tier", "Target_Basis"};
    return v;
}
inline const std::vector<std::string> &READ_KEYS() {
    static const std::vector<std::string> v{"Entry_Style", "Intraday_Trend", "Selloff_Type", "Peak_Broken", "Higher_Low", "Entry_State",
                                            "Intraday_Last"};
    return v;
}
inline const char *STOP_THROUGH_CODE = "STOP_PRICE_MUST_BE_LESS_THAN_MARKET_PRICE";
inline const char *CANCEL_REFUSED_CODE = "OPENAPI_ORDER_CAN_NOT_BE_CANCEL";

// read_plan: the day trade top 10 rows, best first (DT_Rank, NaN last, stable), Ticker stripped and upper; [] when
// the file is missing or unreadable
inline J read_plan(const std::string &path) {
    std::string text;
    if(!csv::read_text(path, text)) return J::array();
    J rows;
    try { rows = csv::records(text); } catch(const std::exception &) { return J::array(); }
    if(rows.empty() || !rows[0].contains("Ticker")) {
        if(rows.empty()) {
            auto raw = csv::rows(text);
            if(raw.empty() || std::find(raw[0].begin(), raw[0].end(), "Ticker") == raw[0].end()) return J::array();
            return J::array();
        }
        return J::array();
    }
    std::vector<J> v(rows.begin(), rows.end());
    if(rows[0].contains("DT_Rank")) {
        auto key = [](const J &r) { const J &x = r.at("DT_Rank"); return x.is_number() ? x.get<double>() : NaN; };
        std::stable_sort(v.begin(), v.end(), [&](const J &a, const J &b) {
            double x = key(a), y = key(b);
            if(x != x) return false;
            if(y != y) return true;
            return x < y;
        });
    }
    J out = J::array();
    for(auto &r : v) {
        r["Ticker"] = pyjson::py_upper(strip(py_str(r.at("Ticker"))));
        out.push_back(r);
    }
    return out;
}

// _ago: elapsed minutes as 'XmYYs', the seconds rounded down
inline std::string ago(double minutes) {
    long long sec = (long long)(std::max(0.0, minutes) * 60);
    char b[32];
    std::snprintf(b, sizeof b, "%lldm%02lld", sec / 60, sec % 60);
    return std::string(b) + "s";
}

// _step_of: the pre-buy step a refusal came from (1 toxicity, 2 the 4-chart grid, 3 the path's own rules)
inline int step_of(const std::string &r) {
    if(r.rfind("step1 ", 0) == 0) return 1;
    if(r.rfind("step2 ", 0) == 0 || r.rfind("override block", 0) == 0) return 2;
    return 3;
}

// _flags_in: the toxicity flag names in a step 1 / gate reason
inline std::vector<std::string> flags_in(const std::string &w) {
    std::vector<std::string> out;
    static const std::regex hard(R"(^hard flags ([\w, ]+))"), tox(R"(^toxicity (\S+))");
    std::smatch m;
    if(std::regex_search(w, m, hard)) {
        std::stringstream ss(m[1].str());
        std::string x;
        while(std::getline(ss, x, ',')) { x = strip(x); if(!x.empty()) out.push_back(x); }
        return out;
    }
    for(const char *n : {"distressed_post_spike_lock", "china_small_cap"}) if(w.rfind(n, 0) == 0) return {n};
    size_t hf = w.find("hard flags:");
    if(hf != std::string::npos) {
        std::string rest = w.substr(hf + 11), x;
        std::stringstream ss(rest);
        while(std::getline(ss, x, ';')) {
            x = strip(x);
            if(!x.empty()) out.push_back(x.substr(0, x.find(' ')));
        }
        return out;
    }
    if(w.rfind("session only", 0) == 0) return {"session_only"};
    if(std::regex_search(w, m, tox)) return {"toxicity " + m[1].str()};
    if(!w.empty()) return {w.substr(0, w.find(':'))};
    return {};
}

inline bool stop_through(const broker::BrokerError &e) {
    return e.code.find(STOP_THROUGH_CODE) != std::string::npos || std::string(e.what()).find(STOP_THROUGH_CODE) != std::string::npos;
}
inline bool duplicate(const broker::BrokerError &e) {
    std::string t = upper(e.code + " " + e.what());
    return t.find("DUPLICATE") != std::string::npos || (t.find("CLIENT_ORDER_ID") != std::string::npos && t.find("EXIST") != std::string::npos);
}

// _order_price / _protective / _order_info of an order record or an intent's record
inline J order_price(const J &o) { return eq(o, "order_type", "LIMIT") ? get(o, "limit_price") : get(o, "stop_price"); }
inline bool protective(const J &o) { return eq(o, "purpose", "exit") || eq(o, "purpose", "flatten"); }
inline J order_info(const J &o, const std::string &action) {
    return J{{"ticker", get(o, "ticker")}, {"side", get(o, "side")}, {"order_type", get(o, "order_type")}, {"price", order_price(o)},
             {"purpose", get(o, "purpose")}, {"leg", get(o, "leg")}, {"action", action}};
}
inline J intent_key(const planner::OrderIntent &i) { return ledger::reject_key(order_info(i.record(), "place")); }

// a tuple key with Python's equality for numbers (100 == 100.0, True == 1)
inline std::string twin_key(const J &k) {
    J n = J::array();
    for(const auto &v : k) {
        if(v.is_boolean()) n.push_back((long long)v.get<bool>());
        else if(v.is_number_float() && std::isfinite(v.get<double>()) && v.get<double>() == std::floor(v.get<double>()) && std::fabs(v.get<double>()) < 9e15)
            n.push_back((long long)v.get<double>());
        else n.push_back(v);
    }
    return dumps_compact(n);
}

// _no_twins: no two orders of the same side, type, price and quantity (a twin moves a tick away from the market)
inline std::vector<planner::OrderIntent> no_twins(const std::vector<planner::OrderIntent> &intents, std::set<std::string> seen) {
    auto key = [](const planner::OrderIntent &i) {
        return twin_key(J::array({i.ticker, i.side, i.order_type, opt_json(i.limit_price), opt_json(i.stop_price), i.quantity}));
    };
    std::vector<planner::OrderIntent> out;
    for(auto i : intents) {
        std::string k;
        while(true) {
            k = key(i);
            if(!seen.count(k)) break;
            double down = (i.side == "BUY" || i.order_type == "STOP_LOSS") ? -1 : 1;
            if(i.order_type == "STOP_LOSS") i.stop_price = strategy::px(*i.stop_price + down * strategy::tick(i.stop_price));
            else i.limit_price = strategy::px(*i.limit_price + down * strategy::tick(i.limit_price));
        }
        seen.insert(k);
        out.push_back(i);
    }
    return out;
}

// _reads: the row's read keys (a NaN as null)
inline J reads_of(const J &row) {
    J out = J::object();
    for(auto it = row.begin(); it != row.end(); ++it) {
        if(std::find(READ_KEYS().begin(), READ_KEYS().end(), it.key()) == READ_KEYS().end()) continue;
        const J &v = it.value();
        out[it.key()] = (v.is_number_float() && std::isnan(v.get<double>())) ? J() : v;
    }
    return out;
}

// _tox: the ledger fields of a row's toxicity score
inline J tox_fields(const J &row) {
    J out = J::object();
    const J &t = get(row, "Toxicity");
    if(py_truthy(t)) {
        out["toxicity"] = t;
        out["toxicity_reasons"] = py_truthy(get(row, "Toxicity_Reasons")) ? row.at("Toxicity_Reasons") : J("");
    }
    if(py_truthy(get(row, "Session_Only"))) out["session_only"] = row.at("Session_Only");
    return out;
}

inline std::string cash_line(const J &cash) {
    double unsettled = !cash.at("unsettled").is_null() ? fnum(cash.at("unsettled"), "u") : fnum(cash.at("sold_today"), "s");
    std::string settled = !cash.at("settled").is_null() ? fmt("%.2f", fnum(cash.at("settled"), "s")) : "n/a";
    return "cash settled " + settled + ", unsettled " + fmt("%.2f", unsettled) + ", spendable " + fmt("%.2f", fnum(cash.at("spendable"), "sp"));
}

// What the trader is handed besides its settings and broker (the cron command's / manager's I/O)
struct Io {
    std::function<std::string()> clock;                                     // naive US Eastern ISO
    std::function<void(double)> sleep = [](double) {};
    std::function<std::optional<mtf::TB>(const std::string &)> bars_loader;  // 5 minute bars (regular + extended)
    std::function<std::optional<mtf::TB>(const std::string &)> bars1m;       // 1 minute bars with volume (none: the bar cache)
    std::function<J(const std::vector<std::string> &)> sip_quotes;          // {symbol: {price, time}} or null fn
    std::function<void(const std::string &, const std::string &, const std::string &)> alert;   // (mode, subject, text)
    std::function<bool(const std::string &)> broker_has;                    // hasattr(broker, name)
    osacal::Closes closes = osacal::from_env();   // the SIP manager config.json early_closes too, like the virtual broker / replay (review round 3)
    mtf_feed::BarsMany bars_many;                                           // osa_news.bars.alpaca_bars_many
    std::function<std::vector<std::pair<std::string, tox_flags::Source>>(const std::string &)> tox_sources;   // Checker.default_sources
    // patterns.signal.pattern_checks(ticker, day, bars, tfs, lookback; -1 = its default): [{name, tf, ...}]
    std::function<J(const std::string &, const std::string &, const Frame &, const J &, int)> pattern_checks;
    std::function<J(const Frame &)> candle_checks;                          // patterns.signal.candle_checks(session bars)
    // news_slots._fetch(ticker, start, end, yahoo_period): ([[aware ISO time, volume]] 5 minute volumes, source) from
    // Alpaca SIP (else Yahoo); start / end in UTC seconds (end none: to now)
    std::function<std::pair<J, std::string>(const std::string &, double, Opt, const std::string &)> slot_fetch;
};

class Trader {
public:
    std::string mode;
    J settings, base_settings;
    settings::TradePaths paths;
    broker::Broker &b;
    Io io;
    std::string plan_file;
    bool session_plans = false;
    double throttle = 0;
    std::string now, day, phase;                // phase '' = outside the sessions
    std::map<std::string, std::string> SESSION_ENDS;
    ledger::Writer ledger;
    std::unique_ptr<kill::KillSwitch> own_kill;
    kill::KillSwitch *kill;
    kill::KillSwitch news_kill;
    order_guard::OrderRate order_rate;
    J prices = J::object();                     // the cycle's last prices
    bool infra_seen = false;
    bool flatten_incomplete = false;     // a held ticker the flatten could not sell (its exit still working): exit 3
    std::map<std::string, long long> flat_steps;
    std::set<std::string> stale_logged, candle_passed, vwap_warned, human_selling;
    human::HumanControls hum;
    // similar_setups 'log' (similar.h): the process's hook (one per data root and window) and the lines already seen
    similar::TraderHook *similar_hook_obj = nullptr;
    similar::Seen similar_seen;
    std::map<std::string, std::pair<std::string, std::string>> similar_gate_seen;
    // the AI agent core's decisions (agent.h): only for a dev core whose core.json turns the agent on, in virtual or
    // dry_run; they reach the trader as the most careful of the owner's and the agent's controls
    agent::Config agent_cfg;

    Trader(const std::string &mode_, const J &settings_, const settings::TradePaths &paths_, broker::Broker &broker_,
           const std::string &plan_file_, Io io_, kill::KillSwitch *kill_ = nullptr, double throttle_ = 0, bool session_plans_ = false)
        : mode(mode_), paths(paths_), b(broker_), io(std::move(io_)), plan_file(plan_file_), session_plans(session_plans_), throttle(throttle_),
          now(io.clock()), day(now.substr(0, 10)),
          ledger(paths_.ledger_file(mode_, now.substr(0, 10)), io.clock),
          news_kill((fs::path(paths_.own()) / ("KILL_NEWS_" + mode_)).string(), {}, "", std::map<std::string, std::string>{}),
          order_rate(paths_.mode_dir(mode_), settings_, mode_, [this]() { return double(news_gate::parse_now_us(io.clock())) / 1e6; }) {
        int close = osacal::close_minute(day, io.closes);
        settings = shift_settings(settings_, close);
        for(auto kv : std::vector<std::pair<const char *, const char *>>{{"pre", "09:29"}, {"regular", "15:55"}, {"post", "19:55"}})
            SESSION_ENDS[kv.first] = osacal::shift_hhmm(kv.second, close);
        phase = risk::session_of(now, close);
        settings = settings::session_overlay(settings, phase);      // the session's own adjustments (session_overlays)
        // live safety limits (personal 11/27: "For live we the option to let core use its limits or override with safety
        // limits"): in live mode, <data>/etc/live_safety_limits.json ({setting: number}) caps the core's own limits
        // (the lower value wins). No file: the core's own limits. The live settings file itself is never changed
        if(mode_ == "live") {
            try {
                std::string lp = (fs::path(paths_.data_dir) / "etc" / "live_safety_limits.json").string();
                if(fs::exists(lp)) {
                    J cap = pyjson::read_json(lp);
                    if(cap.is_object())
                        for(auto it = cap.begin(); it != cap.end(); ++it) {
                            if(!it.value().is_number() || !settings.contains(it.key()) || !settings[it.key()].is_number()) continue;
                            double v = it.value().get<double>(), cur = settings[it.key()].get<double>();
                            if(cur <= 0 || v < cur) settings[it.key()] = settings[it.key()].is_number_integer() ? J((long long)v) : J(v);
                        }
                }
            } catch(const std::exception &) {}
        }
        base_settings = settings;
        if(kill_) kill = kill_;
        else {
            own_kill = std::make_unique<kill::KillSwitch>(paths.mode_kill_file(mode), std::vector<std::string>{paths.kill_file()});
            kill = own_kill.get();
        }
        hum.source = "not loaded";
        agent_cfg = agent::trader_config(mode);
        try { news_slots::FLOOR_SHARES() = fnum(attr_or(settings, "news_slot_floor_shares", J(2000.0)), "floor"); } catch(const std::exception &) {}
    }

    // market_calendar.shift_settings: every 'HH:MM' text setting moved for an early close day
    static J shift_settings(const J &s, int close) {
        if(close >= 960) return s;
        J out = s;
        static const std::regex hhmm(R"(^\d\d:\d\d$)");
        for(auto it = out.begin(); it != out.end(); ++it)
            if(it.value().is_string() && std::regex_match(it.value().get<std::string>(), hhmm))
                it.value() = osacal::shift_hhmm(it.value().get<std::string>(), close);
        return out;
    }

    bool extended() const { return phase != "regular"; }
    J phase_j() const { return phase.empty() ? J() : J(phase); }
    bool has(const char *name) const { return io.broker_has && io.broker_has(name); }
    double sf(const char *k) const { return fnum(attr(settings, k), k); }
    bool st(const char *k, bool dflt = false) const { return py_truthy(attr_or(settings, k, J(dflt))); }
    std::string ss(const char *k) const { return py_str(attr(settings, k)); }

    ledger::DayState state() const { return ledger::fold(ledger.records); }

#include "trader_core.inc"
#include "trader_place.inc"
#include "trader_gates.inc"
#include "trader_flatten.inc"
#include "trader_exits.inc"
#include "trader_enter.inc"
#include "trader_enter_main.inc"
#include "trader_macro.inc"
#include "trader_cycle.inc"
};

}  // namespace trader
}  // namespace otr

#endif
