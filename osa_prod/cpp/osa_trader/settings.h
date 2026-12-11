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

// settings.h: the trade settings (defaults, the mode's own file or the shared one, live's fixed rules, every check
// with its message) and the trading folder layout.
//
// The C++ production version of python/osa_sip/osa_sip/broker/settings.py (the Python file stays the development
// version and the reference; tests: python/osa_sip/tests/test_trader_settings_cpp.py). The settings are one JSON
// object in TradeSettings field order (settings_defaults.h, generated from the dataclass), the same object every
// C++ trader module reads its settings from.

#ifndef OSA_TRADER_SETTINGS_H
#define OSA_TRADER_SETTINGS_H

#include <filesystem>
#include <regex>
#include <set>

#include "cone_gate.h"
#include "macro_gate.h"
#include "personal_quota.h"
#include "pre_buy.h"
#include "pyjson.h"
#include "regime.h"
#include "settings_defaults.h"
#include "trader_py.h"
#include "broker_apis.h"

namespace otr {
namespace settings {

namespace fs = std::filesystem;

// Live trading is a runtime switch per broker in the data folder (live_switch.h: trading/live_switches.json, off by
// default, turned on only with a typed confirm); there is no compile-time live flag any more (12/10/2026).

struct TradeConfigError : std::runtime_error {
    explicit TradeConfigError(const std::string &m) : std::runtime_error(m) {}
};

inline const J &defaults() {
    static const J d = [] { J x; if(!reg::loads(DEFAULTS_JSON, x)) throw std::runtime_error("settings_defaults.h: bad JSON"); return x; }();
    return d;
}

// pre_vwap_mode: list_runner_pre_vwap as off | shadow | on (old bool files: false = off, true = on)
inline std::string pre_vwap_mode(const J &v) {
    if(v.is_boolean() || v.is_null()) return py_truthy(v) ? "on" : "off";
    std::string t = lower(strip(py_str(v)));
    return (t == "off" || t == "shadow" || t == "on") ? t : "off";
}

inline const std::vector<std::string> &GATE_ENTRY_TYPES() {
    static const std::vector<std::string> v{"plan_limit", "candle", "china_timing", "quota_forced", "runner_hod", "list_runner_hod",
                                            "runner_pullback", "list_runner_wide", "news_play", "news_slot", "surge_slot", "news_pick",
                                            "low_bounce", "confirm_break", "runner_first_pullback"};
    return v;
}

// pre_buy.validate_profiles: '' or why a pre_buy_profiles value is not usable
inline std::string validate_profiles(const J &value) {
    static const std::vector<std::string> TYPES{"plan_limit", "news_play", "runner", "candle", "ma_reversion", "night", "short"};
    static const std::vector<std::string> SW{"sub1", "turnover5x", "tox_high", "strong_4h"};
    static const std::vector<std::string> KEYS{"enabled", "weights", "threshold", "vetoes", "switches", "exits"};
    auto in = [](const std::vector<std::string> &v, const std::string &x) { return std::find(v.begin(), v.end(), x) != v.end(); };
    auto join = [](const std::vector<std::string> &v, const char *sep) { std::string o; for(size_t i = 0; i < v.size(); i++) o += (i ? sep : "") + v[i]; return o; };
    const auto &C = pre_buy::COMPONENTS;
    auto comps_ok = [&](const J &list) {
        if(!list.is_array()) return false;
        for(const auto &x : list) if(!x.is_string() || !in(C, x.get<std::string>())) return false;
        return true;
    };
    if(!value.is_object()) return "pre_buy_profiles must be a JSON object {entry type: profile}";
    for(auto it = value.begin(); it != value.end(); ++it) {
        const std::string &t = it.key();
        const J &p = it.value();
        if(!in(TYPES, t)) return "unknown entry type " + py_repr_str(t) + " (one of " + join(TYPES, ", ") + ")";
        if(!p.is_object()) return t + ": the profile must be an object";
        std::vector<std::string> bad;
        for(auto k = p.begin(); k != p.end(); ++k) if(!in(KEYS, k.key())) bad.push_back(k.key());
        std::sort(bad.begin(), bad.end());
        if(!bad.empty()) return t + ": unknown keys " + join(bad, ", ") + " (allowed: " + join(KEYS, ", ") + ")";
        for(const char *k : {"enabled", "vetoes"})
            if(p.contains(k) && !comps_ok(p.at(k))) return t + "." + k + ": a list of components (" + join(C, ", ") + ")";
        if(p.contains("weights")) {
            const J &w = p.at("weights");
            bool ok = w.is_object();
            if(ok) for(auto x = w.begin(); x != w.end(); ++x) if(!in(C, x.key()) || !x.value().is_number()) ok = false;
            if(!ok) return t + ".weights: {component: number}";
        }
        if(p.contains("threshold") && !p.at("threshold").is_number()) return t + ".threshold: a number";
        J sw = p.contains("switches") ? p.at("switches") : J::object();
        bool ok = sw.is_object();
        if(ok)
            for(auto x = sw.begin(); x != sw.end(); ++x) {
                if(!in(SW, x.key()) || !x.value().is_object()) { ok = false; break; }
                for(auto y = x.value().begin(); y != x.value().end(); ++y) if(y.key() != "off" && y.key() != "on") ok = false;
                for(const char *k : {"off", "on"}) {
                    J l = x.value().contains(k) ? x.value().at(k) : J::array();
                    if(!comps_ok(l)) ok = false;
                }
            }
        if(!ok) return t + ".switches: {" + join(SW, "|") + ": {'off': [components], 'on': [components]}}";
        if(p.contains("exits") && !p.at("exits").is_object()) return t + ".exits: an object (reserved for the exit styles)";
    }
    return "";
}

// The keys a settings file sets (none when missing or unreadable)
inline std::set<std::string> file_keys(const std::string &path) {
    std::set<std::string> out;
    try {
        J d = pyjson::read_json(path);
        if(d.is_object()) for(auto it = d.begin(); it != d.end(); ++it) out.insert(it.key());
    } catch(...) {
    }
    return out;
}

// Python's `for x in v` over a JSON value: list items, dict keys, str characters; anything else is a TypeError
inline std::vector<J> py_iter(const J &v, const char *what) {
    std::vector<J> out;
    if(v.is_array()) { for(const auto &x : v) out.push_back(x); return out; }
    if(v.is_object()) { for(auto it = v.begin(); it != v.end(); ++it) out.push_back(it.key()); return out; }
    if(v.is_string()) {
        const std::string &t = v.get_ref<const std::string &>();
        auto st = news_gate::cp_starts(t);
        for(size_t i = 0; i + 1 < st.size(); i++) out.push_back(t.substr(st[i], st[i + 1] - st[i]));
        return out;
    }
    throw RuleError(std::string("TypeError: '") + human::type_name(v) + "' object is not iterable (" + what + ")");
}

inline bool is_num(const J &v) { return v.is_number(); }          // isinstance(v, (int, float)) and not bool
inline bool is_int(const J &v) { return v.is_number_integer(); }

inline std::vector<std::string> csv_parts(const J &v) {
    std::vector<std::string> out;
    std::string s = py_truthy(v) ? py_str(v) : "", cur;
    std::stringstream ss(s);
    while(std::getline(ss, cur, ',')) out.push_back(cur);
    if(!s.empty() && s.back() == ',') out.push_back("");
    return out;
}

// TradeSettings.load: defaults, overridden by the JSON file when it exists, normalized and checked
// TradeSettings.regime_overlays (_regime_overlay): the file's settings with regime_overlays[<the market state now>]
// laid over them. Without a data folder, a regime record or an overlay for the state: the file as it is. An overlay
// key that is not a setting (or regime_overlays / regime_state / live_* / secret-like) is a warning and ignored.
inline J regime_overlay(J data, const J &known, const std::string &path, const std::string &data_dir) {
    if(!data.contains("regime_overlays") || data_dir.empty()) return data;
    const J &over = data["regime_overlays"];
    if(!py_truthy(over)) return data;
    bool shape = over.is_object();
    if(shape) for(auto it = over.begin(); it != over.end(); ++it) if(!it->is_object()) shape = false;
    if(!shape) throw TradeConfigError(path + ": regime_overlays must be {state: {setting: value}}");
    static const std::vector<std::string> STATES = {"bull", "pullback", "correction", "bear"};
    std::vector<std::string> bad;
    for(auto it = over.begin(); it != over.end(); ++it) if(std::find(STATES.begin(), STATES.end(), it.key()) == STATES.end()) bad.push_back(it.key());
    if(!bad.empty()) {
        std::sort(bad.begin(), bad.end());
        std::string b;
        for(size_t i = 0; i < bad.size(); i++) b += (i ? ", " : "") + bad[i];
        throw TradeConfigError(path + ": regime_overlays states are bull, pullback, correction, bear, not " + b);
    }
    J rec;
    try { rec = regime::read(data_dir); } catch(const std::exception &) { rec = J(); }
    if(rec.is_null()) {
        const char *m = std::getenv("OSA_CORE_MAIN_DATA");          // a candidate core: the shared regime of the main root
        if(m && *m) { try { rec = regime::read(m); } catch(const std::exception &) { rec = J(); } }
    }
    const char *env = std::getenv("OSA_REGIME_STATE");
    std::string state = env && *env ? std::string(env) : regime::trend_state(rec);
    if(!over.contains(state) || !py_truthy(over.at(state))) { data["regime_state"] = ""; return data; }
    static const std::regex secret("key|secret|token|password", std::regex::icase);
    std::vector<std::string> skip;
    J layer = over.at(state);
    for(auto it = layer.begin(); it != layer.end(); ++it) {
        const std::string &k = it.key();
        bool live = k.rfind("live_", 0) == 0 && k.rfind("live_night", 0) != 0;
        if(!known.contains(k) || k == "regime_overlays" || k == "regime_state" || live || std::regex_search(k, secret)) skip.push_back(k);
    }
    std::sort(skip.begin(), skip.end());
    if(!skip.empty()) {
        std::string b;
        for(size_t i = 0; i < skip.size(); i++) b += (i ? ", " : "") + skip[i];
        std::fprintf(stderr, "WARNING %s: regime_overlays.%s keys ignored: %s\n", path.c_str(), state.c_str(), b.c_str());
    }
    for(auto it = layer.begin(); it != layer.end(); ++it) if(std::find(skip.begin(), skip.end(), it.key()) == skip.end()) data[it.key()] = it.value();
    data["regime_state"] = state;
    return data;
}

// session_overlays (personal 11/25: "each session trades differently"): {pre|regular|post|night: {setting: value}} laid
// over the settings for that session when the trader starts its pass (session_overlay; night = outside the three
// sessions). Off when empty (every core but personal). Same key rules as regime_overlays.
inline void check_session_overlays(const J &over, const std::string &path) {
    if(over.is_null() || (over.is_object() && over.empty())) return;
    bool shape = over.is_object();
    if(shape) for(auto it = over.begin(); it != over.end(); ++it) if(!it->is_object()) shape = false;
    if(!shape) throw TradeConfigError(path + ": session_overlays must be {session: {setting: value}}");
    for(auto it = over.begin(); it != over.end(); ++it)
        if(it.key() != "pre" && it.key() != "regular" && it.key() != "post" && it.key() != "night")
            throw TradeConfigError(path + ": session_overlays sessions are pre, regular, post, night, not " + it.key());
}
inline J session_overlay(J s, const std::string &phase) {
    const J &over = s.contains("session_overlays") ? s["session_overlays"] : J();
    std::string key = phase.empty() ? "night" : phase;
    if(!over.is_object() || !over.contains(key) || !over.at(key).is_object()) return s;
    static const std::regex secret("key|secret|token|password", std::regex::icase);
    J layer = over.at(key);
    for(auto it = layer.begin(); it != layer.end(); ++it) {
        const std::string &k = it.key();
        bool live = k.rfind("live_", 0) == 0 && k.rfind("live_night", 0) != 0;
        if(!s.contains(k) || k == "session_overlays" || k == "regime_overlays" || k == "regime_state" || live || std::regex_search(k, secret)) continue;
        s[k] = it.value();
    }
    return s;
}

inline J load(const std::string &path, bool own_file = false, bool strict = false, const std::string &data_dir = "") {
    J out = defaults();
    std::error_code ec;
    if(path.empty() || !fs::exists(path, ec)) return out;
    J data;
    try { data = pyjson::read_json(path); }
    catch(const pyjson::PyError &e) { throw TradeConfigError("cannot read " + path + ": " + e.what()); }
    if(!data.is_object()) throw TradeConfigError(path + " must hold a JSON object");
    static const std::regex secret("key|secret|token|password", std::regex::icase);
    std::vector<std::string> sec;
    for(auto it = data.begin(); it != data.end(); ++it) if(std::regex_search(it.key(), secret)) sec.push_back(it.key());
    auto join = [](const std::vector<std::string> &v) { std::string o; for(size_t i = 0; i < v.size(); i++) o += (i ? ", " : "") + v[i]; return o; };
    if(!sec.empty()) throw TradeConfigError(path + " must not hold credentials (" + join(sec) + "); use the environment variables instead");
    std::vector<std::string> unknown;
    for(auto it = data.begin(); it != data.end(); ++it) if(!out.contains(it.key())) unknown.push_back(it.key());
    std::sort(unknown.begin(), unknown.end());
    unknown.erase(std::unique(unknown.begin(), unknown.end()), unknown.end());
    if(!unknown.empty() && strict) throw TradeConfigError("unknown settings in " + path + ": " + join(unknown));
    std::vector<std::string> shared;
    for(auto it = data.begin(); it != data.end(); ++it)
        if(out.contains(it.key()) && it.key().rfind("live_", 0) == 0 && it.key().rfind("live_night", 0) != 0) shared.push_back(it.key());
    std::sort(shared.begin(), shared.end());
    if(own_file && !shared.empty())
        throw TradeConfigError(path + " is one account's own file: set the plain settings (max_position_dollars, goal_amount, ...) instead of " + join(shared));
    data = regime_overlay(data, out, path, data_dir);
    if(data.contains("session_overlays")) check_session_overlays(data["session_overlays"], path);
    for(auto it = data.begin(); it != data.end(); ++it) if(out.contains(it.key())) out[it.key()] = it.value();
    if(!out["api"].is_string() || !broker::api_info(out["api"].get<std::string>()))
        throw TradeConfigError(path + ": api " + py_repr(out["api"]) + " is not a SIP trader broker API (" + broker::api_names() + ")");
    auto list_of = [&](const char *k, bool up) {
        J o = J::array();
        for(const auto &x : py_iter(out[k], k)) o.push_back(up ? pyjson::py_upper(strip(py_str(x))) : py_str(x));
        out[k] = o;
    };
    list_of("symbol_denylist", true);
    {
        J o = J::array();
        for(const auto &x : py_iter(out["news_only_sessions"], "news_only_sessions")) {
            std::string v = lower(strip(py_str(x)));
            if(v == "pre" || v == "regular" || v == "post") o.push_back(v);
        }
        out["news_only_sessions"] = o;
    }
    list_of("virtual_hard_to_borrow", true);
    auto oneof = [&](const char *k, std::initializer_list<const char *> ok, const std::string &msg) {
        const J &v = out[k];
        for(const char *x : ok) if(v.is_string() && v.get<std::string>() == x) return;
        throw TradeConfigError(path + ": " + msg);
    };
    oneof("live_night_exit", {"flatten_by_0355", "carry"}, "live_night_exit must be flatten_by_0355 or carry");
    if(!is_num(out["night_min_settled_cash"]) || out["night_min_settled_cash"].get<double>() < 0)
        throw TradeConfigError(path + ": night_min_settled_cash must be a number of dollars, 0 or more");
    oneof("pre_buy_mode", {"vetoes", "score"}, "pre_buy_mode must be vetoes or score");
    oneof("resting_recheck_mode", {"any", "hard"}, "resting_recheck_mode must be any or hard");
    if(!is_num(out["regular_entry_ttl_away_pct"]) || out["regular_entry_ttl_away_pct"].get<double>() < 0)
        throw TradeConfigError(path + ": regular_entry_ttl_away_pct must be a percent, 0 or more");
    if(!is_int(out["regular_entry_ttl_hard_min"]) || out["regular_entry_ttl_hard_min"].get<long long>() < 0)
        throw TradeConfigError(path + ": regular_entry_ttl_hard_min must be whole minutes, 0 or more");
    oneof("vwap_ext_block_mode", {"block", "half"}, "vwap_ext_block_mode must be block or half");
    oneof("bot_toolkit", {"off", "auto", "shadow"}, "bot_toolkit must be off, auto or shadow");
    oneof("similar_setups", {"off", "log", "gate"}, "similar_setups must be off, log or gate");
    if(!is_int(out["similar_gate_min"]) || !(1 <= out["similar_gate_min"].get<long long>() && out["similar_gate_min"].get<long long>() <= 50))
        throw TradeConfigError(path + ": similar_gate_min must be a whole number, 1 to 50");
    for(const char *k : {"similar_skip_win_rate", "similar_half_win_rate", "similar_boost_win_rate"})
        if(!is_num(out[k]) || out[k].get<double>() < 0 || out[k].get<double>() > 1) throw TradeConfigError(path + ": " + k + " must be a number from 0 to 1");
    if(!is_num(out["similar_boost_factor"]) || out["similar_boost_factor"].get<double>() < 1 || out["similar_boost_factor"].get<double>() > 3)
        throw TradeConfigError(path + ": similar_boost_factor must be a number from 1 to 3");
    if(!is_int(out["similar_days"]) || !(1 <= out["similar_days"].get<long long>() && out["similar_days"].get<long long>() <= 60))
        throw TradeConfigError(path + ": similar_days must be whole days, 1 to 60");
    std::string why = cone_gate::validate(out, path + ": ");
    if(!why.empty()) throw TradeConfigError(why);
    {
        const J &v = out["list_runner_pre_vwap"];
        std::string t = lower(strip(py_str(v)));
        if(!v.is_boolean() && !(t == "off" || t == "shadow" || t == "on"))
            throw TradeConfigError(path + ": list_runner_pre_vwap must be off, shadow or on (or false / true)");
        out["list_runner_pre_vwap"] = pre_vwap_mode(v);
    }
    oneof("explosive_runner", {"off", "shadow", "on"}, "explosive_runner must be off, shadow or on");
    oneof("runner_first_pullback", {"off", "shadow", "on"}, "runner_first_pullback must be off, shadow or on");
    oneof("runner_fp_trigger", {"either", "turn", "vwap"}, "runner_fp_trigger must be either, turn or vwap");
    oneof("explosive_stop_mode", {"highest", "lowest"}, "explosive_stop_mode must be highest or lowest");
    oneof("runner_size_cap", {"off", "on"}, "runner_size_cap must be off or on");
    oneof("align_bypass", {"off", "shadow", "on"}, "align_bypass must be off, shadow or on");
    oneof("low_bounce_target", {"usd", "vwap"}, "low_bounce_target must be usd or vwap");
    oneof("low_bounce", {"off", "shadow", "on"}, "low_bounce must be off, shadow or on");
    why = macro_gate::validate(out, path + ": ");
    if(!why.empty()) throw TradeConfigError(why);
    oneof("tier_sizing", {"off", "on"}, "tier_sizing must be off or on");
    {
        std::vector<std::string> bad;
        for(const auto &x : csv_parts(out["price_tier_exempt"])) {
            std::string s = lower(strip(x));
            if(!strip(x).empty() && !(s == "gainer" || s == "news" || s == "etf" || s == "pick" || s == "gainer_screen")) bad.push_back(x);
        }
        if(!bad.empty()) throw TradeConfigError(path + ": price_tier_exempt takes gainer, news, etf, pick, gainer_screen (not " + join(bad) + ")");
    }
    oneof("price_tier_sessions", {"pre", "all"}, "price_tier_sessions must be pre or all");
    oneof("big_gainer_exit", {"off", "on"}, "big_gainer_exit must be off or on");
    oneof("exit_trail", {"off", "on", "partial"}, "exit_trail must be off, on or partial");
    if(!is_int(out["trail_closes"]) || out["trail_closes"].get<long long>() < 1)
        throw TradeConfigError(path + ": trail_closes must be a whole number, 1 or more");
    for(const char *k : {"trail_activate_r", "trail_stop_r", "explosive_trail_stop_r", "breakeven_at_r"})
        if(!is_num(out[k]) || out[k].get<double>() < 0) throw TradeConfigError(path + ": " + k + " must be a number, 0 or more");
    {
        static const std::regex hhmm(R"(\d\d:\d\d)");
        const J &v = out["regular_entry_not_before"];
        std::string s = py_truthy(v) ? py_str(v) : "";
        if(!std::regex_match(s, hhmm) || !(v.is_string() && "09:30" <= s && s <= "16:00"))
            throw TradeConfigError(path + ": regular_entry_not_before must be HH:MM from 09:30 to 16:00");
    }
    for(const char *k : {"big_day_gain_pct", "big_day_gain_pullback_pct"})
        if(!is_num(out[k]) || out[k].get<double>() < 0) throw TradeConfigError(path + ": " + k + " must be a number, 0 or more");
    for(const char *k : {"hod_break_volume", "short_trap"})
        if(!(out[k] == J("off") || out[k] == J("on"))) throw TradeConfigError(path + ": " + k + " must be off or on");
    if(!is_num(out["short_trap_target_r"]) || out["short_trap_target_r"].get<double>() < 0.5 || out["short_trap_target_r"].get<double>() > 10)
        throw TradeConfigError(path + ": short_trap_target_r must be a number from 0.5 to 10");
    if(!(out["leveraged_mode"] == J("off") || out["leveraged_mode"] == J("on"))) throw TradeConfigError(path + ": leveraged_mode must be off or on");
    if(!is_num(out["leveraged_catastrophe_pct"]) || out["leveraged_catastrophe_pct"].get<double>() < 2 || out["leveraged_catastrophe_pct"].get<double>() > 50)
        throw TradeConfigError(path + ": leveraged_catastrophe_pct must be a number from 2 to 50");
    if(!is_num(out["leveraged_min_breadth"]) || out["leveraged_min_breadth"].get<double>() < 0 || out["leveraged_min_breadth"].get<double>() > 1)
        throw TradeConfigError(path + ": leveraged_min_breadth must be a number from 0 to 1");
    if(!is_int(out["leveraged_min_members"]) || out["leveraged_min_members"].get<long long>() < 1 || out["leveraged_min_members"].get<long long>() > 12)
        throw TradeConfigError(path + ": leveraged_min_members must be a whole number, 1 to 12");
    oneof("confirm_entry", {"off", "on", "only"}, "confirm_entry must be off, on or only");
    {
        struct R { const char *k; double lo, hi; const char *lo_s, *hi_s; };
        for(const R &r : {R{"confirm_min_run_pct", 0, 50, "0", "50"}, R{"confirm_target_r", 0.5, 10, "0.5", "10"}})
            if(!is_num(out[r.k]) || out[r.k].get<double>() < r.lo || out[r.k].get<double>() > r.hi)
                throw TradeConfigError(path + ": " + r.k + " must be a number from " + r.lo_s + " to " + r.hi_s);
        static const std::regex hhmm2(R"(\d\d:\d\d)");
        const J &v = out["confirm_until"];
        std::string cu = py_truthy(v) ? py_str(v) : "";
        if(!std::regex_match(cu, hhmm2) || !(v.is_string() && "09:30" <= cu && cu <= "16:00"))
            throw TradeConfigError(path + ": confirm_until must be HH:MM from 09:30 to 16:00");
    }
    for(const char *k : {"max_stop_pct", "min_entry_reward_risk"})
        if(!is_num(out[k]) || out[k].get<double>() < 0) throw TradeConfigError(path + ": " + k + " must be a number, 0 or more");
    if(!out["max_losses_per_day"].is_number_integer() || out["max_losses_per_day"].get<long long>() < 0)
        throw TradeConfigError(path + ": max_losses_per_day must be a whole number, 0 or more");
    if(!out["no_reentry_after_stop"].is_boolean()) throw TradeConfigError(path + ": no_reentry_after_stop must be true or false");
    for(const char *k : {"regular_entry_not_before_exempt", "entry_types_off"}) {
        std::vector<std::string> bad;
        for(const auto &x : csv_parts(out[k])) {
            std::string s = strip(x);
            if(!s.empty() && std::find(GATE_ENTRY_TYPES().begin(), GATE_ENTRY_TYPES().end(), s) == GATE_ENTRY_TYPES().end()) bad.push_back(s);
        }
        if(!bad.empty()) {
            std::string types;
            for(size_t i = 0; i < GATE_ENTRY_TYPES().size(); i++) types += (i ? ", " : "") + GATE_ENTRY_TYPES()[i];
            throw TradeConfigError(path + ": " + k + " takes entry types (" + types + "), not " + join(bad));
        }
    }
    for(const char *k : {"entry_discipline", "entry_vwap_chase", "entry_vwap_no_reclaim"}) {
        if(out[k].is_string()) out[k] = lower(strip(out[k].get<std::string>()));
        oneof(k, {"off", "shadow", "on"}, std::string(k) + " must be off, shadow or on");
    }
    struct Top { const char *k; double top; };
    for(const Top &x : {Top{"entry_ext_max_price", -1}, Top{"entry_ext_min_cap", -1}, Top{"entry_ext_max_toxicity", 100},
                        Top{"entry_ext_prenews_dollars", -1}, Top{"entry_vwap_band_pct", 5}, Top{"entry_vwap_max_ext_pct", -1}}) {
        const J &v = out[x.k];
        if(!is_num(v) || v.get<double>() < 0 || (x.top >= 0 && v.get<double>() > x.top))
            throw TradeConfigError(path + ": " + x.k + " must be a number from 0" + (x.top >= 0 ? " to " + fmt_g(x.top) : ""));
    }
    for(const Top &x : {Top{"entry_vwap_hold_bars", 20}, Top{"entry_vwap_min_bars", 60}, Top{"entry_vwap_pattern_bars", 120}}) {
        const J &v = out[x.k];
        if(!is_int(v) || !(1 <= v.get<long long>() && double(v.get<long long>()) <= x.top))
            throw TradeConfigError(path + ": " + x.k + " must be a whole number from 1 to " + fmt_g(x.top));
    }
    if(!is_int(out["max_positions_per_theme"]) || out["max_positions_per_theme"].get<long long>() < 0)
        throw TradeConfigError(path + ": max_positions_per_theme must be a whole number, 0 or more");
    oneof("missed_entry", {"refuse", "half"}, "missed_entry must be refuse or half");
    {
        J o = J::array();
        for(const auto &x : py_iter(out["explosive_sessions"], "explosive_sessions")) { std::string v = lower(strip(py_str(x))); if(v == "pre" || v == "regular" || v == "post") o.push_back(v); }
        out["explosive_sessions"] = o;
        J k = J::array();
        std::vector<std::string> bad;
        for(const auto &x : py_iter(out["explosive_skip"], "explosive_skip")) {
            std::string v = lower(strip(py_str(x)));
            k.push_back(v);
            if(!(v == "step2" || v == "vwap_ext" || v == "direction")) bad.push_back(v);
        }
        out["explosive_skip"] = k;
        if(!bad.empty()) throw TradeConfigError(path + ": explosive_skip takes step2, vwap_ext and direction only (not " + join(bad) + ")");
    }
    why = validate_profiles(out["pre_buy_profiles"]);
    if(!why.empty()) throw TradeConfigError(path + ": " + why);
    why = personal_quota::schedule_check(out["personal_quota_schedule"]);
    if(!why.empty()) throw TradeConfigError(path + ": personal_quota_schedule " + why);
    {
        static const std::regex q(R"((09:[3-5][0-9]|1[0-5]:[0-5][0-9]))");
        if(!std::regex_match(py_str(out["personal_quota_force_until"]), q))
            throw TradeConfigError(path + ": personal_quota_force_until must be HH:MM between 09:30 and 15:59");
    }
    for(const char *k : {"news_night_last_entry", "news_night_flatten"}) {
        static const std::regex n(R"(0[0-3]:[0-5][0-9])");
        if(!std::regex_match(py_str(out[k]), n)) throw TradeConfigError(path + ": " + k + " must be HH:MM between 00:00 and 03:59");
    }
    return out;
}

inline J replace(J s, const J &changes) { for(auto it = changes.begin(); it != changes.end(); ++it) s[it.key()] = it.value(); return s; }

inline double fv(const J &s, const char *k) { return fnum(s.at(k), k); }

inline J live_night(const J &s) {
    return J{{"news_overnight", py_truthy(s.at("live_night"))}, {"news_night_size_factor", s.at("live_night_size_factor")},
             {"news_night_max_positions", s.at("live_night_max_positions")},
             {"news_night_flatten", eq(s, "live_night_exit", "carry") ? J("03:59") : s.at("news_night_flatten")}};
}

inline J shadow_of(const J &s, const char *k) { return eq(s, k, "off") ? J("off") : J("shadow"); }

// the rules both live forms share
inline J live_common(const J &s) {
    J c = J{{"skip_account_held", true}, {"news_size_factor", 1.0}, {"news_outside_trade_counts", false}, {"runner_ladder_shares", J::array()},
            {"news_min_price", std::max(1.0, fv(s, "min_price"))}, {"news_book", false}, {"news_unlimited_trades", false},
            {"account_floor_pct", 0.0}, {"news_only_sessions", J::array()}, {"news_only", false}, {"news_slots", 0},
            {"list_runner_min_gain_pct", 0.0}, {"list_runner_pre_vwap", "off"}, {"pattern_mode", "off"}, {"toxicity_day_only", false},
            {"toxicity_hard_flags", false}, {"toxicity_no_buy", false}, {"candle_mode", false}, {"bar_cache_mode", "off"},
            {"china_timing_mode", false}, {"china_timing_short", false}, {"personal_quota", false},
            {"explosive_runner", shadow_of(s, "explosive_runner")}, {"big_gainer_exit", "off"}, {"align_bypass", shadow_of(s, "align_bypass")},
            {"entry_discipline", shadow_of(s, "entry_discipline")}, {"tier_sizing", "off"}, {"exit_trail", "off"},
            {"low_bounce", shadow_of(s, "low_bounce")}, {"macro_mode", shadow_of(s, "macro_mode")}, {"macro_rate_sensitive", "off"},
            {"open_bridge", false}, {"carry_adopt", false}};
    J n = live_night(s);
    for(auto it = n.begin(); it != n.end(); ++it) c[it.key()] = it.value();
    return c;
}

// Python's max(1.0, x) keeps 1.0 unless x is larger; min(a, b) keeps a unless b is smaller
inline J pymin(const J &a, const J &b) { return fnum(b, "b") < fnum(a, "a") ? b : a; }

// live_settings: the shared file's live_* limits and goal, full size in every session, positions by conditions
inline J live_settings(const J &s) {
    J c = J{{"max_position_dollars", s.at("live_position_dollars")}, {"ext_size_factor", 1.0}, {"max_open_positions", s.at("live_max_positions")},
            {"position_slots_max", s.at("live_max_positions")}, {"dynamic_positions", true}, {"max_risk_per_trade", s.at("live_max_risk_per_trade")},
            {"max_daily_loss", s.at("live_max_daily_loss")}, {"max_orders_per_day", s.at("live_max_orders_per_day")},
            {"goal_period", s.at("live_goal_period")}, {"goal_amount", s.at("live_goal_amount")}};
    J prod = J(fv(s, "live_position_dollars") * fv(s, "live_max_positions"));
    if(s.at("live_position_dollars").is_number_integer() && s.at("live_max_positions").is_number_integer())
        prod = s.at("live_position_dollars").get<long long>() * s.at("live_max_positions").get<long long>();
    c["max_total_exposure"] = pymin(s.at("max_total_exposure"), prod);
    J out = replace(s, c);
    J news_min = !(fv(s, "min_price") > 1.0) ? J(1.0) : s.at("min_price");
    J common = live_common(s);
    common["news_min_price"] = news_min;
    return replace(out, common);
}

inline J live_rules(const J &s) {
    J c = J{{"ext_size_factor", 1.0}, {"dynamic_positions", true}, {"position_slots_max", s.at("max_open_positions")}};
    J prod = J(fv(s, "max_position_dollars") * fv(s, "max_open_positions"));
    if(s.at("max_position_dollars").is_number_integer() && s.at("max_open_positions").is_number_integer())
        prod = s.at("max_position_dollars").get<long long>() * s.at("max_open_positions").get<long long>();
    c["max_total_exposure"] = pymin(s.at("max_total_exposure"), prod);
    J out = replace(s, c);
    J news_min = !(fv(s, "min_price") > 1.0) ? J(1.0) : s.at("min_price");
    J common = live_common(s);
    common["news_min_price"] = news_min;
    return replace(out, common);
}

inline J for_mode(const J &s, const std::string &mode) { return mode == "live" ? live_settings(s) : s; }

// ---- the trading folder layout (TradePaths)
struct TradePaths {
    std::string data_dir, api = "webull";
    std::string root() const { return (fs::path(data_dir) / "trading").string(); }
    std::string own() const { return api == "webull" ? root() : (fs::path(root()) / api).string(); }
    std::string settings_file() const { return (fs::path(own()) / "trade_settings.json").string(); }
    std::string mode_settings_file(const std::string &mode) const {
        return (fs::path(own()) / (mode == "live" ? "trade_settings_live.json" : "trade_settings_paper.json")).string();
    }
    std::string settings_source(const std::string &mode, const std::string &path = "") const {
        std::error_code ec;
        if(path.empty() && fs::exists(mode_settings_file(mode), ec)) return mode_settings_file(mode);
        return path.empty() ? settings_file() : path;
    }
    std::string kill_file() const { return (fs::path(root()) / "KILL").string(); }
    std::string mode_kill_file(const std::string &mode) const { return (fs::path(own()) / ("KILL_" + mode)).string(); }
    std::string lock_file(const std::string &mode) const { return (fs::path(own()) / ("trader_" + mode + ".lock")).string(); }
    std::string mode_dir(const std::string &mode) const { return (fs::path(root()) / api / mode).string(); }
    std::string ledger_file(const std::string &mode, const std::string &day) const { return (fs::path(mode_dir(mode)) / (day + ".jsonl")).string(); }
    std::string night_dir(const std::string &mode) const { return (fs::path(mode_dir(mode)) / "night").string(); }
    std::string night_ledger_file(const std::string &mode, const std::string &evening) const {
        return (fs::path(night_dir(mode)) / (evening + ".jsonl")).string();
    }
    std::string token_dir(const std::string &mode) const { return (fs::path(mode_dir(mode)) / "token").string(); }
};

// TradeSettings.load_for_mode: the mode's own file (live with its fixed rules), else the shared one (live: live_*)
inline J load_for_mode(const TradePaths &p, const std::string &mode, const std::string &path = "") {
    bool strict = mode == "live";
    std::error_code ec;
    std::string src;
    J out;
    if(path.empty() && fs::exists(p.mode_settings_file(mode), ec)) {
        src = p.mode_settings_file(mode);
        J own = load(src, true, strict, p.data_dir);
        out = mode == "live" ? live_rules(own) : own;
    } else {
        src = path.empty() ? p.settings_file() : path;
        out = for_mode(load(src, false, strict, p.data_dir), mode);
    }
    if(!file_keys(src).count("etf_unnamed_refuse")) out["etf_unnamed_refuse"] = true;
    return out;
}

// live_level: the broker's live switch (live_switch::level: off | view | on)
inline std::string live_night_refusal(const J &s, const std::string &live_level) {
    if(live_level != "on") return "the live switch is not on (" + (live_level.empty() ? std::string("off") : live_level) + ")";
    if(!py_truthy(attr_or(s, "live_night", J(false)))) return "live overnight trading is off (live_night)";
    return "";
}

}  // namespace settings
}  // namespace otr

#endif
