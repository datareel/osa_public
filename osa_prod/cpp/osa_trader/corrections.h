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

// corrections.h: the SIP trader regression's corrections a trader cycle applies (the session's score floor raise,
// the size factor, the buy limit offset toward the market), read from $OSA_DATA/var/osa_regression/sip_trader/
// corrections.json (or the owner's frozen copy) with the owner's override (db/regression/sip_trader/human.json).
// A missing, stale (over 36 h), future or invalid file applies nothing; OSA_REGRESSION=off turns it all off.
//
// The C++ production version of python/osa_sip/osa_sip/regression/apply.py (TraderCorrections, trader_corrections,
// _trader_fit, _phase_from), store.read_path / override_file and human.load / read (the Python files stay the
// development versions and the reference; tests: python/osa_sip/tests/test_trader_corrections_cpp.py).

#ifndef OSA_TRADER_CORRECTIONS_H
#define OSA_TRADER_CORRECTIONS_H

#include <chrono>
#include <ctime>
#include <filesystem>
#include <map>

#include "htf.h"
#include "pyjson.h"
#include "trader_py.h"

namespace otr {
namespace corrections {

namespace fs = std::filesystem;

inline const double MAX_AGE_HOURS = 36.0;
inline const long long SCHEMA = 1;

inline bool enabled(const std::map<std::string, std::string> *env = nullptr) {
    std::string v;
    if(env) { auto it = env->find("OSA_REGRESSION"); if(it != env->end()) v = it->second; }
    else if(const char *e = std::getenv("OSA_REGRESSION")) v = e;
    v = lower(strip(v));
    return !(v == "off" || v == "0" || v == "no" || v == "false");
}

// store.num: float(value), None for NaN / inf / not a number
inline Opt snum(const J &v) {
    if(v.is_null()) return Opt();
    try {
        double f = reg::to_float(v, "float");
        if(std::isnan(f) || std::isinf(f)) return Opt();
        return f;
    } catch(const std::exception &) { return Opt(); }
}
inline double clamp(double x, double lo, double hi) { return std::max(lo, std::min(hi, x)); }

inline std::string override_file(const std::string &model, const std::string &name, const std::string &data_dir) {
    fs::path nw = fs::path(data_dir) / "db" / "regression" / model / name;
    fs::path old = fs::path(data_dir) / "var" / "osa_regression" / model / name;
    std::error_code ec;
    if(fs::exists(nw, ec) || !fs::exists(old, ec)) return nw.string();
    return old.string();
}

struct Override {
    bool apply = true;
    std::vector<std::string> phases_off;
    double strength = 1.0;
    bool freeze = false;
    std::string reason;
    bool present = false;
    std::string note() const {
        std::vector<std::string> parts;
        if(!apply) parts.push_back("off");
        else {
            if(freeze) parts.push_back("frozen fit");
            if(strength < 1) parts.push_back("strength " + fmt("%.2f", strength));
            if(!phases_off.empty()) {
                std::string p;
                for(size_t i = 0; i < phases_off.size(); i++) p += (i ? ", " : "") + phases_off[i];
                parts.push_back("off in " + p);
            }
        }
        if(parts.empty()) return "";
        std::string s;
        for(size_t i = 0; i < parts.size(); i++) s += (i ? ", " : "") + parts[i];
        return "human: " + s + (reason.empty() ? "" : " (" + reason + ")");
    }
};

inline Override load_override(const std::string &model, const std::string &data_dir) {
    std::string path = override_file(model, "human.json", data_dir);
    std::error_code ec;
    if(!fs::exists(path, ec)) return Override();
    J d;
    try { d = pyjson::read_json(path); } catch(const std::exception &) { return Override(); }
    if(!d.is_object()) return Override();
    Override o;
    o.present = true;
    o.apply = !(d.contains("apply") && d.at("apply").is_boolean() && !d.at("apply").get<bool>());
    const J &po = get(d, "phases_off");
    if(py_truthy(po)) for(const auto &p : po) if(p == J("pre") || p == J("regular") || p == J("post")) o.phases_off.push_back(p.get<std::string>());
    Opt s = snum(get(d, "strength"));
    o.strength = s ? clamp(*s, 0.0, 1.0) : 1.0;
    o.freeze = get(d, "freeze") == J(true) && get(d, "freeze").is_boolean();
    o.reason = py_truthy(get(d, "reason")) ? py_str(d.at("reason")) : "";
    return o;
}

// a naive time is this machine's local time (store.aware)
inline double local_epoch(int y, int mo, int d, int h, int mi, double s) {
    std::tm t{};
    t.tm_year = y - 1900; t.tm_mon = mo - 1; t.tm_mday = d; t.tm_hour = h; t.tm_min = mi; t.tm_sec = (int)std::floor(s);
    t.tm_isdst = -1;
    return double(std::mktime(&t)) + (s - std::floor(s));
}
inline double wall_epoch() { return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count(); }

// store.read_path: (doc, '') or ({}, why not)
inline std::pair<J, std::string> read_path(const std::string &path, const std::string &model, Opt now_epoch = Opt(), double max_age_hours = MAX_AGE_HOURS) {
    std::error_code ec;
    if(!fs::exists(path, ec)) return {J::object(), "no corrections file yet"};
    J doc;
    try { doc = pyjson::read_json(path); }
    catch(const pyjson::PyError &e) { return {J::object(), std::string("unreadable corrections file: ") + e.what()}; }
    catch(const std::exception &e) { return {J::object(), std::string("unreadable corrections file: ") + e.what()}; }
    if(!doc.is_object() || !py_eq(get(doc, "schema"), J(SCHEMA)) || get(doc, "model") != J(model)) return {J::object(), "corrections file of another schema or model"};
    double made;
    try {
        std::string g = py_str(get(doc, "generated"));
        static const std::regex re(R"(^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,6}))?)?)?(Z|[+-]\d{2}:\d{2})?$)");
        std::smatch m;
        if(!std::regex_match(g, m, re)) throw RuleError("ValueError");
        if(m[8].matched) made = htf::utc_secs(g);
        else {
            double sec = (m[6].matched ? std::stoi(m[6]) : 0) + (m[7].matched ? std::stod("0." + m[7].str()) : 0.0);
            made = local_epoch(std::stoi(m[1]), std::stoi(m[2]), std::stoi(m[3]), m[4].matched ? std::stoi(m[4]) : 0, m[5].matched ? std::stoi(m[5]) : 0, sec);
        }
    } catch(const std::exception &) { return {J::object(), "corrections file without a time"}; }
    double now = now_epoch ? *now_epoch : wall_epoch();
    double age = (now - made) / 3600;
    if(age > max_age_hours) return {J::object(), "corrections are " + fmt("%.0f", age) + " h old (over " + fmt("%.0f", max_age_hours) + " h): not used"};
    if(age < -1) return {J::object(), "corrections file from the future (clock?)"};
    return {doc, ""};
}

struct PhaseCorrection {
    double entry_offset_pct = 0.0, size_factor = 1.0, floor_raise = 0.0;
    bool operator!=(const PhaseCorrection &o) const { return entry_offset_pct != o.entry_offset_pct || size_factor != o.size_factor || floor_raise != o.floor_raise; }
    J record() const { return J{{"entry_offset_pct", entry_offset_pct}, {"size_factor", size_factor}, {"floor_raise", floor_raise}}; }
};

struct TraderCorrections {
    std::vector<std::pair<std::string, PhaseCorrection>> phases;
    std::string source;
    PhaseCorrection phase(const std::string &p) const {
        std::string k = p.empty() ? "regular" : p;
        for(auto &kv : phases) if(kv.first == k) return kv.second;
        return PhaseCorrection();
    }
    // the settings with this session's score floor raise
    J settings_for(const J &settings, const std::string &p) const {
        PhaseCorrection c = phase(p);
        if(c.floor_raise <= 0) return settings;
        const char *key = (p == "pre" || p == "post") ? "ext_min_session_score" : "min_day_trade_score";
        J out = settings;
        out[key] = fnum(attr(settings, key), key) + c.floor_raise;
        return out;
    }
    Opt entry_price(Opt price, Opt last, const std::string &p) const {
        double off = phase(p).entry_offset_pct;
        if(off <= 0 || !price || !*price) return price;
        double nw = *price * (1 + off / 100);
        if(last && *last) nw = std::min(nw, *last);
        nw = std::max(nw, *price);
        return nw < 1 ? py_round(nw, 4) : py_round(nw, 2);
    }
    J summary() const {
        J out = J::object();
        for(auto &kv : phases) out[kv.first] = kv.second.record();
        return out;
    }
};

inline PhaseCorrection phase_from(const J &d, bool risk_only) {
    PhaseCorrection c;
    auto take = [&](const char *k, double lo, double hi, double &dst) {
        Opt v = snum(get(py_truthy(d) ? d : J::object(), k));
        if(v) dst = clamp(*v, lo, hi);
    };
    if(!risk_only) take("entry_offset_pct", 0.0, 0.5, c.entry_offset_pct);
    take("size_factor", 0.5, 1.0, c.size_factor);
    take("floor_raise", 0.0, 10.0, c.floor_raise);
    return c;
}

inline TraderCorrections trader_fit(const J &doc, const std::string &mode, const std::string &api) {
    std::string base = mode == "live_preview" ? "live" : mode;
    J apis = py_truthy(get(doc, "apis")) ? doc.at("apis") : J::object();
    J fits = py_truthy(get(apis, api)) ? apis.at(api) : J::object();
    J own = py_truthy(get(fits, base)) ? fits.at(base) : J::object();
    TraderCorrections out;
    out.source = base + " fit of " + py_str(get(doc, "generated")) + " (" + py_str(get(doc, "host")) + ")";
    auto phases_of = [&](const J &fit, bool risk_only) {
        const J &ph = get(fit, "phases");
        if(py_truthy(ph)) for(auto it = ph.begin(); it != ph.end(); ++it) out.phases.push_back({it.key(), phase_from(it.value(), risk_only)});
    };
    if(py_truthy(get(own, "active"))) phases_of(own, false);
    else if(base != "paper" && py_truthy(get(get(fits, "paper"), "active"))) {
        phases_of(fits.at("paper"), true);
        out.source = "paper fit of " + py_str(get(doc, "generated")) + " (" + py_str(get(doc, "host")) + "), risk-reducing parts only";
    } else out.source = base + ": not enough trades yet (fit of " + py_str(get(doc, "generated")) + ")";
    return out;
}

inline TraderCorrections trader_corrections(const std::string &data_dir, const std::string &mode, const std::string &api,
                                            Opt now_epoch = Opt(), const std::map<std::string, std::string> *env = nullptr) {
    TraderCorrections none;
    if(!enabled(env)) { none.source = "off (OSA_REGRESSION)"; return none; }
    const std::string model = "sip_trader";
    Override o = load_override(model, data_dir);
    std::pair<J, std::string> r;
    if(!o.apply) r = {J::object(), o.note()};
    else if(o.freeze) {
        r = read_path(override_file(model, "frozen.json", data_dir), model, now_epoch);
        if(!r.second.empty()) r.second = "frozen fit: " + r.second;
    } else r = read_path((fs::path(data_dir) / "var" / "osa_regression" / model / "corrections.json").string(), model, now_epoch);
    if(!r.second.empty()) { none.source = "none (" + r.second + ")"; return none; }
    TraderCorrections out = trader_fit(r.first, mode, api);
    std::string note = o.note();
    if(!note.empty()) {
        for(auto &p : o.phases_off)
            out.phases.erase(std::remove_if(out.phases.begin(), out.phases.end(), [&](const auto &kv) { return kv.first == p; }), out.phases.end());
        double s = o.strength;
        if(s < 1)
            for(auto &kv : out.phases) {
                PhaseCorrection c = kv.second;
                kv.second.entry_offset_pct = c.entry_offset_pct * s;
                kv.second.size_factor = 1 - (1 - c.size_factor) * s;
                kv.second.floor_raise = c.floor_raise * s;
            }
        out.source += "; " + note;
    }
    return out;
}

}  // namespace corrections
}  // namespace otr

#endif
