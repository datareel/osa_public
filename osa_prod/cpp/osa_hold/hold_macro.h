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

// hold_macro.h: the macro events (CPI, FOMC) for the TAM / FAM hold side: advice a hold core may act on, per its
// core.json "macro" block. The C++ production version of osa_public python/osa_macro/osa_macro/hold.py (which stays
// the development version and the reference; parity: automate/tests/run_osa_macro_tests.sh).
//
// It reads only the published contract (proc/macro/events.json of the production data: OSA_CORE_MAIN_DATA, else
// OSA_DATA; cpp/osa_macro/macro.h load_published). Off by default: "macro": {"enabled": false, "mode": "shadow"}.
//   entry_advice  a buy-by on an event day (or entry_window_days before one): wait_release or smaller; after a hot /
//                 hawkish reading of the last reading_days: smaller (reading_size_factor)
//   hold_advice   a held plan with an event within hold_window_days: hold_through hold | tighten | reduce; after a hot /
//                 hawkish reading a watch in the watch_groups
//   score_tilt    points (never over 0) by sector group and reading direction
//   macro_line    the card / CSV line ("Macro: CPI 12/10 08:30 (in 2 days); last FOMC 10/28 hawkish Fed (+1, reaction)")
// Advice only waits, shrinks, tightens or warns; any error = no advice.
//
// Called at the hold stages (parity-hold-macro; the block is the hold settings' "macro", trading/hold_settings_<model>.json):
// hold_run.h MacroHooks (scoring: score_tilt; report: the summary's macro line) and hold_trader.h (plan / trading:
// entry_advice before the day's buys; warnings / follow: hold_advice on held plans). Only when active(cfg) is shadow or on,
// so with the default block nothing changes. (Hooks below stays for other callers.)

#ifndef OSA_HOLD_HOLD_MACRO_H
#define OSA_HOLD_HOLD_MACRO_H

#include "../osa_macro/macro.h"

namespace osa_hold_macro {

namespace mc = osa_macro;
using J = mc::J;

struct MacroConfigError : std::runtime_error {
    using std::runtime_error::runtime_error;
};

inline J DEFAULTS() {
    return J{{"enabled", false}, {"mode", "shadow"}, {"kinds", J::array({"cpi", "fomc"})}, {"entry_timing", "wait_release"},
             {"entry_window_days", 1}, {"event_size_factor", 1.0}, {"reading_days", 3}, {"reading_size_factor", 1.0},
             {"hold_through", "hold"}, {"hold_window_days", 1}, {"watch_min_step", 1}, {"watch_groups", J::array({"tech_growth"})},
             {"score_tilt", J::object()}, {"macro_drift", "off"}};
}
inline const std::vector<std::string> &GROUPS() {
    static const std::vector<std::string> g{"small_caps", "tech_growth", "financials", "regional_banks", "homebuilders", "reits", "utilities"};
    return g;
}
inline bool in(const std::vector<std::string> &v, const std::string &x) { return std::find(v.begin(), v.end(), x) != v.end(); }
inline bool is_num(const J &v) { return v.is_number() || v.is_boolean(); }     // isinstance(v, (int, float))
inline double nv(const J &v) { return reg::to_float(v, "number"); }
inline bool is_str_in(const J &v, std::initializer_list<const char *> c) {
    if(!v.is_string()) return false;
    for(auto x : c) if(v.get<std::string>() == x) return true;
    return false;
}

// config: the core's macro block over DEFAULTS; MacroConfigError on a bad value
inline J config(const J &manifest) {
    J block = mc::truthy(mc::get(manifest, "macro")) ? mc::get(manifest, "macro") : J::object();
    if(!block.is_object()) throw MacroConfigError("macro: not an object");
    J d = DEFAULTS();
    std::vector<std::string> unknown;
    for(auto it = block.begin(); it != block.end(); ++it) if(!d.contains(it.key())) unknown.push_back(it.key());
    std::sort(unknown.begin(), unknown.end());
    if(!unknown.empty()) throw MacroConfigError("macro: unknown keys " + mc::join(unknown, ", "));
    J cfg = d;
    for(auto it = block.begin(); it != block.end(); ++it) cfg[it.key()] = it.value();
    if(!is_str_in(cfg["mode"], {"off", "shadow", "on"})) throw MacroConfigError("macro.mode must be off, shadow or on");
    if(!is_str_in(cfg["entry_timing"], {"off", "wait_release", "smaller"})) throw MacroConfigError("macro.entry_timing must be off, wait_release, smaller");
    if(!is_str_in(cfg["hold_through"], {"hold", "tighten", "reduce"})) throw MacroConfigError("macro.hold_through must be hold, tighten, reduce");
    if(!is_str_in(cfg["macro_drift"], {"off", "shadow"})) throw MacroConfigError("macro.macro_drift must be off or shadow");
    for(const char *k : {"event_size_factor", "reading_size_factor"})
        if(!is_num(cfg[k]) || !(0 < nv(cfg[k]) && nv(cfg[k]) <= 1)) throw MacroConfigError(std::string("macro.") + k + " must be over 0 and at most 1");
    J tilt = mc::truthy(cfg["score_tilt"]) ? cfg["score_tilt"] : J::object();
    for(auto it = tilt.begin(); it != tilt.end(); ++it) {
        const J &by = it.value();
        bool bad = !in(GROUPS(), it.key()) || !by.is_object();
        if(!bad) for(auto jt = by.begin(); jt != by.end(); ++jt)
            if((jt.key() != "hot" && jt.key() != "cool") || !is_num(jt.value()) || nv(jt.value()) > 0) { bad = true; break; }
        if(bad) throw MacroConfigError("macro.score_tilt." + it.key() + ": a group of " + mc::join(GROUPS(), ", ") + " with hot / cool points <= 0");
    }
    std::vector<std::string> badg;
    for(auto &g : cfg["watch_groups"]) if(!g.is_string() || !in(GROUPS(), g.get<std::string>())) badg.push_back(mc::py_str(g));
    if(!badg.empty()) throw MacroConfigError("macro.watch_groups: unknown " + mc::join(badg, ", "));
    return cfg;
}

inline std::string active(const J &cfg) { return mc::truthy(mc::get(cfg, "enabled")) ? mc::py_str(cfg.at("mode")) : "off"; }

// groups_of: the sector groups of a TAM / FAM row (sorted: Python's set, joined sorted where it is printed)
inline std::set<std::string> groups_of(const J &row) {
    std::string sector = mc::lower(mc::truthy(mc::get(row, "Sector")) ? mc::py_str(mc::get(row, "Sector")) : "");
    std::string industry = mc::lower(mc::truthy(mc::get(row, "Industry")) ? mc::py_str(mc::get(row, "Industry")) : "");
    auto has = [](const std::string &s, const char *x) { return s.find(x) != std::string::npos; };
    std::set<std::string> out;
    if(sector == "technology" || sector == "communication services" || has(industry, "software")) out.insert("tech_growth");
    if(sector == "financial") out.insert("financials");
    if(has(industry, "banks - regional")) out.insert("regional_banks");
    if(has(industry, "residential construction") || (has(industry, "home") && has(industry, "build"))) out.insert("homebuilders");
    if(sector == "real estate" || has(industry, "reit")) out.insert("reits");
    if(sector == "utilities") out.insert("utilities");
    const J &c = mc::get(row, "Market_Cap");
    double cap;
    bool ok = false;
    if(c.is_string()) ok = reg::py_float_str(c.get<std::string>(), cap);
    else if(c.is_number() || c.is_boolean()) { cap = nv(c); ok = true; }
    if(ok && 0 < cap && cap < 2e9) out.insert("small_caps");
    return out;
}

// default_doc: events.json of the production data (a dev core reads production's)
inline J default_doc() {
    std::string root = !mc::env("OSA_CORE_MAIN_DATA").empty() ? mc::env("OSA_CORE_MAIN_DATA") : !mc::env("OSA_DATA").empty() ? mc::env("OSA_DATA") : mc::env("OSAdata");
    return mc::load_published(mc::events_path(root));
}

inline bool has_key(const J &e, const char *k) { return e.is_object() && e.contains(k); }
inline mc::When at_of(const J &e) {
    std::string t = has_key(e, "time_et") ? mc::py_str(e.at("time_et")) : "00:00";
    auto p = mc::split(t, ':');
    if(p.size() != 2) throw mc::ValueError("not enough values to unpack");
    long long h, m;
    if(!mc::py_int_str(p[0], h) || !mc::py_int_str(p[1], m)) throw mc::ValueError("invalid literal for int()");
    if(h < 0 || h > 23 || m < 0 || m > 59) throw mc::ValueError("hour / minute out of range");
    mc::When w;
    w.day = mc::day_num(mc::py_str(e.at("date")));
    w.sec = h * 3600.0 + m * 60.0;
    return w;
}

inline std::vector<J> events_of(const J &cfg, const J &doc) {
    std::vector<J> out;
    const J &evs = mc::get(doc, "events");
    if(!mc::truthy(evs) || !evs.is_array()) return out;
    for(const J &e : evs) {
        if(!e.is_object()) continue;
        bool kind_ok = false;
        for(auto &k : cfg.at("kinds")) if(k == mc::get(e, "kind") && !mc::get(e, "kind").is_null()) kind_ok = true;
        if(!kind_ok) continue;
        if(!mc::truthy(mc::get_or(e, "enabled", J(true))) || !mc::truthy(mc::get(e, "date"))) continue;
        out.push_back(e);
    }
    return out;
}
inline std::vector<J> first_per_group(std::vector<J> evs) {
    std::stable_sort(evs.begin(), evs.end(), [](const J &a, const J &b) { return at_of(a) < at_of(b); });
    std::set<std::pair<std::string, std::string>> seen;
    std::vector<J> out;
    for(auto &e : evs) {
        J g = mc::truthy(mc::get(e, "group")) ? mc::get(e, "group") : mc::get(e, "event");
        std::pair<std::string, std::string> key{mc::dumps_compact(e.at("date")), mc::dumps_compact(g)};
        if(!seen.count(key)) { seen.insert(key); out.push_back(e); }
    }
    return out;
}
// next_events: each group's first release from now through now + days (not yet released; to 23:59 of the last day)
inline std::vector<J> next_events(const J &cfg, const mc::When &now, long days, const J &doc) {
    mc::When end = now;
    end.day += days;
    end.sec = 23 * 3600.0 + 59 * 60.0 + std::fmod(now.sec, 60.0);
    std::vector<J> got;
    for(auto &e : events_of(cfg, doc)) { mc::When a = at_of(e); if(now < a && a <= end) got.push_back(e); }
    return first_per_group(got);
}
// last_reading: the newest released event with a surprise in the last `days` days, or null
inline J last_reading(const J &cfg, const mc::When &now, long days, const J &doc) {
    mc::When lo = now;
    lo.day -= days;
    J best;
    for(auto &e : events_of(cfg, doc)) {
        if(mc::get(e, "status") != J("released") || mc::get(e, "surprise").is_null()) continue;
        mc::When a = at_of(e);
        if(!(lo <= a && a <= now)) continue;
        if(best.is_null() || at_of(best) < a) best = e;
    }
    return best;
}
inline long long iv(const J &v) { return (long long)std::trunc(nv(v)); }   // int(cfg[k])
inline std::string g_of(const J &v) { return v.is_number_integer() ? std::to_string(v.get<long long>()) : mc::fmt_g(nv(v)); }   // f"{v:g}"

inline J entry_advice(const J &cfg, long buy_by, const mc::When &now, const J &row = J(), const J *doc_in = nullptr) {
    J out = J{{"action", "none"}, {"factor", 1.0}, {"event", ""}, {"reason", ""}};
    try {
        J doc = doc_in ? *doc_in : default_doc();
        auto with = [&](const J &kv) { J o = out; for(auto it = kv.begin(); it != kv.end(); ++it) o[it.key()] = it.value(); return o; };
        if(cfg.at("entry_timing") != J("off")) {
            long win = iv(cfg.at("entry_window_days"));
            auto ahead = next_events(cfg, now, win + std::max(0L, buy_by - now.day), doc);
            std::vector<J> hit;
            for(auto &e : ahead) {
                long d = mc::day_num(mc::py_str(e.at("date")));
                if((0 <= d - buy_by && double(d - buy_by) <= nv(cfg.at("entry_window_days"))) || d == now.day) hit.push_back(e);
            }
            if(!hit.empty()) {
                const J &e = hit[0];
                if(cfg.at("entry_timing") == J("wait_release"))
                    return with(J{{"action", "wait_release"}, {"event", e.at("id")},
                                  {"reason", "macro: " + mc::py_str(e.at("event")) + " " + mc::py_str(e.at("date")) + " " + mc::py_str(e.at("time_et")) + ": enter after the release"}});
                if(nv(cfg.at("event_size_factor")) < 1)
                    return with(J{{"action", "smaller"}, {"factor", nv(cfg.at("event_size_factor"))}, {"event", e.at("id")},
                                  {"reason", "macro: " + mc::py_str(e.at("event")) + " " + mc::py_str(e.at("date")) + ": x" + g_of(cfg.at("event_size_factor"))}});
            }
        }
        J r = last_reading(cfg, now, iv(cfg.at("reading_days")), doc);
        if(!r.is_null() && nv(r.at("surprise")) >= 1 && nv(cfg.at("reading_size_factor")) < 1)
            return with(J{{"action", "smaller"}, {"factor", nv(cfg.at("reading_size_factor"))}, {"event", r.at("id")},
                          {"reason", "macro: " + mc::py_str(r.at("event")) + " " + mc::py_str(r.at("label")) + ": x" + g_of(cfg.at("reading_size_factor"))}});
    } catch(const std::exception &) {
        return out;
    }
    return out;
}

inline J hold_advice(const J &cfg, const mc::When &now, const J &row = J(), const J *doc_in = nullptr) {
    J out = J{{"action", "none"}, {"event", ""}, {"reason", ""}};
    try {
        J doc = doc_in ? *doc_in : default_doc();
        if(cfg.at("hold_through") != J("hold")) {
            auto ahead = next_events(cfg, now, iv(cfg.at("hold_window_days")), doc);
            if(!ahead.empty()) {
                const J &e = ahead[0];
                return J{{"action", cfg.at("hold_through")}, {"event", e.at("id")},
                         {"reason", "macro: " + mc::py_str(e.at("event")) + " " + mc::py_str(e.at("date")) + " " + mc::py_str(e.at("time_et")) + " ahead (" +
                                        mc::py_str(cfg.at("hold_through")) + ")"}};
            }
        }
        J r = last_reading(cfg, now, iv(cfg.at("reading_days")), doc);
        if(!r.is_null() && nv(r.at("surprise")) >= nv(cfg.at("watch_min_step"))) {
            std::vector<std::string> both;
            auto gs = groups_of(row.is_object() ? row : J::object());
            for(auto &g : gs) for(auto &w : cfg.at("watch_groups")) if(w == J(g)) { both.push_back(g); break; }
            if(!both.empty())
                return J{{"action", "watch"}, {"event", r.at("id")},
                         {"reason", "macro: " + mc::py_str(r.at("event")) + " " + mc::py_str(r.at("date")) + " " + mc::py_str(r.at("label")) + ": WATCH (" +
                                        mc::join(both, ", ") + ")"}};
        }
    } catch(const std::exception &) {
        return out;
    }
    return out;
}

inline double score_tilt(const J &cfg, const mc::When &now, const J &row, const J *doc_in = nullptr) {
    try {
        J doc = doc_in ? *doc_in : default_doc();
        J r = last_reading(cfg, now, iv(cfg.at("reading_days")), doc);
        if(r.is_null() || !mc::truthy(r.at("surprise"))) return 0.0;
        std::string side = nv(r.at("surprise")) > 0 ? "hot" : "cool";
        double best = 0.0;
        for(auto &g : groups_of(row)) {
            J by = mc::truthy(mc::get(cfg.at("score_tilt"), g)) ? mc::get(cfg.at("score_tilt"), g) : J::object();
            double p = nv(mc::get_or(by, side, J(0)));
            if(p <= 0 && p < best) best = p;
        }
        return best;
    } catch(const std::exception &) {
        return 0.0;
    }
}

inline J macro_line_cfg(const std::vector<std::string> &kinds) {
    J cfg = DEFAULTS();
    cfg["kinds"] = J::array();
    for(auto &k : kinds) cfg["kinds"].push_back(k);
    return cfg;
}
inline std::string mmdd(long day) { std::string d = mc::civil_from_days(day); return d.substr(5, 2) + "/" + d.substr(8, 2); }
inline std::string macro_line(const mc::When &now, const J *doc_in = nullptr, long days = 7, const std::vector<std::string> &kinds = {"cpi", "fomc"}) {
    try {
        J doc = doc_in ? *doc_in : default_doc();
        J cfg = macro_line_cfg(kinds);
        std::vector<std::string> parts;
        auto ne = next_events(cfg, now, days, doc);
        for(size_t i = 0; i < ne.size() && i < 2; i++) {
            const J &e = ne[i];
            long d = mc::day_num(mc::py_str(e.at("date")));
            long n = d - now.day;
            std::string when = n == 0 ? "today" : n > 1 ? "in " + std::to_string(n) + " days" : "tomorrow";
            parts.push_back(mc::py_str(e.at("event")) + " " + mmdd(d) + " " + mc::py_str(e.at("time_et")) + " (" + when + ")");
        }
        J r = last_reading(cfg, now, days, doc);
        if(!r.is_null()) {
            const J &s = r.at("surprise");
            if(!s.is_number_integer()) throw mc::ValueError("Unknown format code 'd'");
            parts.push_back("last " + mc::py_str(r.at("event")) + " " + mmdd(mc::day_num(mc::py_str(r.at("date")))) + " " + mc::py_str(mc::get(r, "label")) + " (" +
                            mc::plus_d(int(s.get<long long>())) + ", " + mc::py_str(mc::get(r, "surprise_basis")) + ")");
        }
        return parts.empty() ? "" : "Macro: " + mc::join(parts, "; ");
    } catch(const std::exception &) {
        return "";
    }
}

// The hooks a hold trader / manager calls at each stage; no advice unless active(cfg) != off (the default block)
struct Hooks {
    J cfg;
    explicit Hooks(const J &manifest) {
        try { cfg = config(manifest); } catch(const std::exception &) { cfg = DEFAULTS(); }
    }
    std::string mode() const { return active(cfg); }
    J entry(long buy_by, const mc::When &now, const J &row) const {             // plan / trading
        if(mode() == "off") return J{{"action", "none"}, {"factor", 1.0}, {"event", ""}, {"reason", ""}};
        return entry_advice(cfg, buy_by, now, row);
    }
    J hold(const mc::When &now, const J &row) const {                           // warnings / follow
        if(mode() == "off") return J{{"action", "none"}, {"event", ""}, {"reason", ""}};
        return hold_advice(cfg, now, row);
    }
    double tilt(const mc::When &now, const J &row) const { return mode() == "off" ? 0.0 : score_tilt(cfg, now, row); }   // scoring
    std::string line(const mc::When &now) const { return mode() == "off" ? "" : macro_line(now); }                    // report
};

}  // namespace osa_hold_macro

#endif
