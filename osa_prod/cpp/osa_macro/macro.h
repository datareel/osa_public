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

// macro.h: the OSA macro events (CPI, FOMC) in C++: the calendar, the readings, the surprise / reaction scale, the SIP
// run's macro record and the published events.json. The C++ production version of osa_public python/osa_macro
// (calendar_db.py, scale.py, published.py, reaction.py; that package stays the development version and the
// reference). docs/automation/osa_macro.md; parity: automate/tests/run_osa_macro_tests.sh.
//
//   calendar   $OSA_DATA/etc/macro_calendar.json (OSA_MACRO_CALENDAR overrides; else the repo copy
//              data/macro/macro_calendar.json): "types" {CPI: {label, enabled, group, kind, session}} and "events"
//              [{date, event, time (HH:MM US Eastern), ref, source, confirmed}]
//   readings   $OSA_DATA/db/macro/readings.json (OSA_MACRO_READINGS overrides; durable): consensus / prior / actual,
//              manual_step, reaction {moves, step, score, confidence}
//   events     $OSA_DATA/proc/macro/events.json: the published contract the TAM / FAM hold side reads
//
// Times are US Eastern wall clock, compared with the trader's naive Eastern clock (seconds of the day here: every
// comparison is inside one day), so a DST change never moves an event. Steps -2..+2, + = hot inflation / a hawkish
// Fed: measured, never forecast. Every rule built on them may only block, shrink or tighten.

#ifndef OSA_MACRO_MACRO_H
#define OSA_MACRO_MACRO_H

#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <map>
#include <optional>
#include <regex>
#include <set>
#include <string>
#include <vector>

#include "../osa_trader/pyjson.h"

namespace osa_macro {

namespace fs = std::filesystem;
using J = reg::J;
using Opt = std::optional<double>;
using OptI = std::optional<int>;

// ---------------------------------------------------------------- Python helpers

// json.dumps(v) (', ' and ': ', ensure_ascii, keys in order)
inline std::string dumps_compact(const J &v) { return otr::dumps_compact(v); }
// json.dumps(v, indent=1) (keys in order)
inline std::string dumps_indent1(const J &v) {
    std::string o;
    reg::dump_value(o, v, 0, false);
    return o;
}
inline std::string fmt(const char *spec, double x) {
    char b[64];
    std::snprintf(b, sizeof b, spec, x);
    return b;
}
inline std::string fmt_g(double x) { return fmt("%g", x); }
inline std::string plus_d(int v) { return (v >= 0 ? "+" : "") + std::to_string(v); }   // f"{v:+d}"
inline std::string ljust(const std::string &s, size_t n) { return s.size() >= n ? s : s + std::string(n - s.size(), ' '); }
inline std::string rjust(const std::string &s, size_t n) { return s.size() >= n ? s : std::string(n - s.size(), ' ') + s; }
inline std::string upper(const std::string &s) { return otr::upper(s); }
inline std::string lower(const std::string &s) { return otr::lower(s); }
inline std::string strip(const std::string &s) { return otr::strip(s); }
inline std::string py_str(const J &v) { return reg::py_str(v); }
inline bool truthy(const J &v) { return reg::truthy(v); }
inline const J &get(const J &d, const char *k) { return reg::get(d, k); }
inline const J &get(const J &d, const std::string &k) { return reg::get(d, k.c_str()); }
inline bool has(const J &d, const std::string &k) { return d.is_object() && d.contains(k); }
// d.get(k, dflt)
inline J get_or(const J &d, const std::string &k, const J &dflt) { return has(d, k) ? d.at(k) : dflt; }
// float(v) with math.isfinite (scale._num): None otherwise
inline Opt num(const J &v) { reg::Opt r = reg::num(v); return r.has ? Opt(r.v) : Opt(); }

inline std::vector<std::string> split(const std::string &s, char c) {
    std::vector<std::string> out;
    size_t p = 0;
    while(true) {
        size_t q = s.find(c, p);
        out.push_back(s.substr(p, q == std::string::npos ? std::string::npos : q - p));
        if(q == std::string::npos) break;
        p = q + 1;
    }
    return out;
}
inline std::string join(const std::vector<std::string> &v, const std::string &sep) {
    std::string o;
    for(size_t i = 0; i < v.size(); i++) o += (i ? sep : "") + v[i];
    return o;
}

// ---------------------------------------------------------------- dates (proleptic Gregorian day numbers)

inline long days_from_civil(int y, int m, int d) {
    y -= m <= 2;
    long era = (y >= 0 ? y : y - 399) / 400;
    long yoe = y - era * 400;
    long doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
    long doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    return era * 146097 + doe - 719468;
}
inline std::string civil_from_days(long z) {
    z += 719468;
    long era = (z >= 0 ? z : z - 146096) / 146097;
    long doe = z - era * 146097;
    long yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    long y = yoe + era * 400, doy = doe - (365 * yoe + yoe / 4 - yoe / 100), mp = (5 * doy + 2) / 153;
    long d = doy - (153 * mp + 2) / 5 + 1, m = mp + (mp < 10 ? 3 : -9);
    y += m <= 2;
    char b[16];
    std::snprintf(b, sizeof b, "%04ld-%02ld-%02ld", y, m, d);
    return b;
}
// dt.date.fromisoformat(s): the day number; throws ValueError text
struct ValueError : std::runtime_error {
    using std::runtime_error::runtime_error;
};
inline long day_num(const std::string &s) {
    int y, m, d;
    if(!reg::parse_date(s, y, m, d)) throw ValueError("Invalid isoformat string: " + otr::py_repr_str(s));
    return days_from_civil(y, m, d);
}
inline std::string iso_day(const std::string &s) { return civil_from_days(day_num(s)); }   // YYYYMMDD -> YYYY-MM-DD
inline int weekday(long dn) { return int(((dn % 7) + 7 + 3) % 7); }                       // Monday 0 (1970-01-01 Thursday)
inline std::string weekday_abbr(long dn) {
    static const char *n[] = {"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"};
    return n[weekday(dn)];
}

// a naive US Eastern datetime: day number + seconds of the day (microseconds kept)
struct When {
    long day = 0;
    double sec = 0;
    double abs() const { return double(day) * 86400.0 + sec; }
    bool operator<(const When &o) const { return abs() < o.abs(); }
    bool operator<=(const When &o) const { return abs() <= o.abs(); }
    bool operator>=(const When &o) const { return abs() >= o.abs(); }
    When plus_min(double m) const {
        When w = *this;
        w.sec += m * 60.0;
        while(w.sec < 0) { w.sec += 86400; w.day--; }
        while(w.sec >= 86400) { w.sec -= 86400; w.day++; }
        return w;
    }
    std::string date() const { return civil_from_days(day); }
    int minute_of_day() const { return int(std::floor(sec / 60.0 + 1e-9)); }
    std::string hhmm() const {                               // f"{t:%H:%M}"
        long s = (long)std::floor(sec + 1e-6);
        char b[8];
        std::snprintf(b, sizeof b, "%02ld:%02ld", s / 3600, (s / 60) % 60);
        return b;
    }
    std::string iso_seconds() const {                       // isoformat(timespec='seconds')
        long s = (long)std::floor(sec + 1e-6);
        char b[16];
        std::snprintf(b, sizeof b, "T%02ld:%02ld:%02ld", s / 3600, (s / 60) % 60, s % 60);
        return date() + b;
    }
    std::string iso_minutes() const { return iso_seconds().substr(0, 16); }
};
// 'YYYY-MM-DD[T ]HH:MM[:SS[.ffffff]]' (naive; an offset is dropped: the caller passes Eastern wall clock)
inline When parse_when(const std::string &s) {
    reg::IsoTime t;
    if(!reg::parse_iso(s, t)) throw ValueError("Invalid isoformat string: " + otr::py_repr_str(s));
    When w;
    w.day = days_from_civil(t.y, t.mo, t.d);
    w.sec = t.h * 3600.0 + t.mi * 60.0 + t.s + t.us / 1e6;
    return w;
}
inline When at_hhmm(long day, const std::string &hhmm) {
    When w;
    w.day = day;
    w.sec = std::stoi(hhmm.substr(0, 2)) * 3600.0 + std::stoi(hhmm.substr(3, 2)) * 60.0;
    return w;
}
// now as naive local (TZ) wall clock
inline When now_local() {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    struct tm l;
    time_t t = ts.tv_sec;
    localtime_r(&t, &l);
    When w;
    w.day = days_from_civil(l.tm_year + 1900, l.tm_mon + 1, l.tm_mday);
    w.sec = l.tm_hour * 3600.0 + l.tm_min * 60.0 + l.tm_sec + double(ts.tv_nsec / 1000) / 1e6;
    return w;
}

// ---------------------------------------------------------------- scale.py

inline const std::vector<int> &STEPS() { static const std::vector<int> v{-2, -1, 0, 1, 2}; return v; }
inline std::string kind_family(const std::string &kind) { return lower(kind).rfind("fomc", 0) == 0 ? "fomc" : "cpi"; }
inline std::string label_of(const std::string &kind, OptI step, bool long_ = false) {
    if(!step) return "";
    static const std::map<int, std::string> cpi{{2, "very hot"}, {1, "hot"}, {0, "in line"}, {-1, "cool"}, {-2, "very cool"}},
        fomc{{2, "very hawkish"}, {1, "hawkish"}, {0, "neutral"}, {-1, "dovish"}, {-2, "very dovish"}},
        lcpi{{2, "very hot inflation"}, {1, "hot inflation"}, {0, "inflation in line"}, {-1, "cool inflation"}, {-2, "very cool inflation"}},
        lfomc{{2, "very hawkish Fed"}, {1, "hawkish Fed"}, {0, "neutral Fed"}, {-1, "dovish Fed"}, {-2, "very dovish Fed"}};
    bool f = kind_family(kind) == "fomc";
    const auto &m = long_ ? (f ? lfomc : lcpi) : (f ? fomc : cpi);
    auto it = m.find(*step);
    return it == m.end() ? "" : it->second;
}
// NAMES: the settings' step names, family order cpi then fomc, step order 2..-2
inline const std::vector<std::pair<std::string, std::vector<std::pair<int, std::string>>>> &NAMES() {
    static const std::vector<std::pair<std::string, std::vector<std::pair<int, std::string>>>> v{
        {"cpi", {{2, "very_hot"}, {1, "hot"}, {0, "in_line"}, {-1, "cool"}, {-2, "very_cool"}}},
        {"fomc", {{2, "very_hawkish"}, {1, "hawkish"}, {0, "neutral"}, {-1, "dovish"}, {-2, "very_dovish"}}}};
    return v;
}
inline std::string name_of(const std::string &kind, OptI step) {
    if(!step) return "";
    for(auto &f : NAMES()) if(f.first == kind_family(kind)) for(auto &kv : f.second) if(kv.first == *step) return kv.second;
    return "";
}
// int(s) as Python parses it (strip, one sign, digits, '_' between digits)
inline bool py_int_str(const std::string &raw, long long &out) {
    std::string s = strip(raw);
    if(s.empty()) return false;
    size_t i = 0;
    bool neg = false;
    if(s[0] == '+' || s[0] == '-') { neg = s[0] == '-'; i = 1; }
    if(i >= s.size()) return false;
    long long v = 0;
    bool prev_digit = false;
    for(; i < s.size(); i++) {
        char c = s[i];
        if(c >= '0' && c <= '9') { v = v * 10 + (c - '0'); prev_digit = true; if(v > 1000000000000LL) v = 1000000000000LL; }
        else if(c == '_' && prev_digit && i + 1 < s.size() && s[i + 1] >= '0' && s[i + 1] <= '9') prev_digit = false;
        else return false;
    }
    out = neg ? -v : v;
    return true;
}
inline OptI step_from_name(const std::string &name) {
    std::string s = lower(strip(name));
    long long v;
    if(py_int_str(s, v)) {
        if(v >= -2 && v <= 2) return int(v);
        return OptI();
    }
    std::string n = s;
    for(auto &c : n) if(c == ' ' || c == '-') c = '_';
    for(auto &f : NAMES()) for(auto &kv : f.second) if(kv.second == n) return kv.first;
    return OptI();
}
inline int clamp2(int v) { return std::max(-2, std::min(2, v)); }

inline OptI cpi_step(const J &actual, const J &consensus, double step1 = 0.1, double step2 = 0.2) {
    Opt a = num(actual), c = num(consensus);
    if(!a || !c) return OptI();
    double d = reg::py_round(*a - *c, 2);
    if(d >= step2 - 1e-9) return 2;
    if(d >= step1 - 1e-9) return 1;
    if(d <= -step2 + 1e-9) return -2;
    if(d <= -step1 + 1e-9) return -1;
    return 0;
}
inline OptI fomc_step(const J &decision_bp, const J &expected_bp, double step1 = 5.0, double step2 = 15.0, const J &tone = J()) {
    Opt d = num(decision_bp), e = num(expected_bp), t = num(tone);
    if(!d || !e) {
        if(t) return clamp2(int(std::trunc(*t)));
        return OptI();
    }
    double x = reg::py_round(*d - *e, 2);
    int s = x >= step2 ? 2 : x >= step1 ? 1 : x <= -step2 ? -2 : x <= -step1 ? -1 : 0;
    if(t && (long long)std::trunc(*t) != s) s += *t > s ? 1 : -1;
    return clamp2(s);
}

inline const std::vector<std::pair<std::string, int>> &REACTION_SIGNS() {
    static const std::vector<std::pair<std::string, int>> v{{"SPY", -1}, {"QQQ", -1}, {"TLT", -1}, {"UUP", +1}};
    return v;
}
inline const std::map<std::string, double> &REACTION_SCALE_PCT() {
    static const std::map<std::string, double> m{{"SPY", 0.30}, {"QQQ", 0.40}, {"TLT", 0.25}, {"UUP", 0.12}};
    return m;
}
struct React {
    J step, score;            // null or the numbers
    double confidence = 0.0;
};
// scale.reaction_step(moves): (step, score, confidence)
inline React reaction_step(const J &moves, double step1 = 1.0, double step2 = 2.0) {
    std::vector<double> parts;
    for(auto &sg : REACTION_SIGNS()) {
        Opt m = num(get(moves, sg.first));
        double sc = REACTION_SCALE_PCT().at(sg.first);
        if(!m || !sc) continue;
        parts.push_back(double(sg.second) * *m / sc);
    }
    React r;
    if(parts.empty()) return r;
    double score = reg::py_round(reg::py_sum(parts) / double(parts.size()), 3);
    double a = std::fabs(score);
    int step = a < step1 ? 0 : (a >= step2 ? 2 : 1);
    step = score >= 0 ? step : -step;
    double agree = 0.0;
    if(score != 0) {
        int n = 0;
        for(double p : parts) if(p * score > 0) n++;
        agree = double(n) / double(parts.size());
    }
    r.step = step;
    r.score = score;
    r.confidence = reg::py_round(agree, 2);
    return r;
}

struct Reading {
    std::string event, kind;
    OptI step;
    std::string basis = "none";
    double confidence = 0.0;
    J data_step, reaction_step, reaction_score;     // null or the values
    std::string label() const { return label_of(kind, step); }
    std::string name() const { return name_of(kind, step); }
    std::string text() const {
        if(!step) return "";
        return event + " " + label() + " (" + plus_d(*step) + ", " + basis + ")";
    }
};
// int(v) of a JSON number (Python truncates toward zero)
inline int int_of(const J &v) {
    if(v.is_boolean()) return v.get<bool>() ? 1 : 0;
    if(v.is_number_integer() || v.is_number_unsigned()) return int(v.get<long long>());
    return int(std::trunc(reg::to_float(v, "int")));
}
// scale.combine: a manual step wins, then the data step, then the reaction
inline Reading combine(const std::string &event, const std::string &kind, const J &data_step, const std::optional<std::tuple<J, J, double>> &reaction,
                       OptI manual) {
    J rs, score;
    double conf = 0.0;
    if(reaction) { rs = std::get<0>(*reaction); score = std::get<1>(*reaction); conf = std::get<2>(*reaction); }
    Reading r;
    r.event = event;
    r.kind = kind;
    r.data_step = data_step;
    r.reaction_step = rs;
    r.reaction_score = score;
    if(manual) { r.step = *manual; r.basis = "manual"; r.confidence = 1.0; }
    else if(!data_step.is_null()) {
        double ds = reg::to_float(data_step, "data_step");
        bool agree = !rs.is_null() && ((reg::to_float(rs, "rs") == 0 && ds == 0) || reg::to_float(rs, "rs") * ds > 0);
        r.step = int_of(data_step);
        r.basis = "consensus";
        r.confidence = agree ? 1.0 : 0.9;
    } else if(!rs.is_null()) {
        r.step = int_of(rs);
        r.basis = "reaction";
        r.confidence = reg::py_round(reg::py_min(0.6, conf * 0.6), 2);
    }
    return r;
}

// ---------------------------------------------------------------- calendar_db.py: files

inline const char *KINDS[] = {"cpi", "core_cpi", "fomc", "ppi", "jobs", "pce"};

inline std::string env(const char *k) { const char *v = std::getenv(k); return v && *v ? v : ""; }
inline bool exists(const std::string &p) { struct stat sb; return ::stat(p.c_str(), &sb) == 0; }

inline std::string data_root() {
    for(const char *k : {"OSA_DATA", "OSAdata"}) if(!env(k).empty()) return env(k);
    return env("HOME") + "/osa_data";
}
// the repo's calendar (Python's TEMPLATE): OSA_MACRO_TEMPLATE, else $OSA_REPO/data/macro/macro_calendar.json, else
// <this program>/../../data/macro/macro_calendar.json (cpp/bin/X in a checkout)
inline std::string template_path() {
    if(!env("OSA_MACRO_TEMPLATE").empty()) return env("OSA_MACRO_TEMPLATE");
    if(!env("OSA_REPO").empty()) return env("OSA_REPO") + "/data/macro/macro_calendar.json";
    std::error_code ec;
    fs::path exe = fs::read_symlink("/proc/self/exe", ec);
    if(!ec) return (exe.parent_path().parent_path().parent_path() / "data" / "macro" / "macro_calendar.json").string();
    return "data/macro/macro_calendar.json";
}
inline std::string calendar_path(const std::string &root = "") {
    if(root.empty() && !env("OSA_MACRO_CALENDAR").empty()) return env("OSA_MACRO_CALENDAR");
    std::string p = (root.empty() ? data_root() : root) + "/etc/macro_calendar.json";
    return exists(p) ? p : template_path();
}
inline std::string readings_path(const std::string &root = "") {
    if(root.empty() && !env("OSA_MACRO_READINGS").empty()) return env("OSA_MACRO_READINGS");
    return (root.empty() ? data_root() : root) + "/db/macro/readings.json";
}
// the file's JSON; null when missing or unreadable
inline J read_json(const std::string &path) {
    try { return otr::pyjson::read_json(path); } catch(const std::exception &) { return J(); }
}
inline J load_calendar(const std::string &path = "") {
    J doc = read_json(path.empty() ? calendar_path() : path);
    return doc.is_object() ? doc : J::object();
}
inline J load_readings(const std::string &path = "") {
    J doc = read_json(path.empty() ? readings_path() : path);
    if(!doc.is_object() || !get(doc, "readings").is_object()) return J::object();
    return doc.at("readings");
}

struct Event {
    long date = 0;
    std::string event, time, kind, group, label, session;
    bool enabled = false, confirmed = true;
    std::string source, ref;
    std::string date_iso() const { return civil_from_days(date); }
    std::string id() const { return date_iso() + "/" + event; }
    When at() const { return at_hhmm(date, time); }
    std::string tag() const { return event + " " + time; }
};

// a type definition's field as str(t.get(k, dflt)) (t a dict; AttributeError on another value)
struct AttributeError : std::runtime_error {
    using std::runtime_error::runtime_error;
};
inline std::string py_type(const J &v) {
    switch(v.type()) {
    case J::value_t::null: return "NoneType";
    case J::value_t::boolean: return "bool";
    case J::value_t::number_integer: case J::value_t::number_unsigned: return "int";
    case J::value_t::number_float: return "float";
    case J::value_t::string: return "str";
    case J::value_t::array: return "list";
    default: return "dict";
    }
}
inline const J &tget(const J &t, const std::string &k, const J &dflt_store) {
    if(!t.is_object()) throw AttributeError("'" + py_type(t) + "' object has no attribute 'get'");
    auto it = t.find(k);
    return it == t.end() ? dflt_store : *it;
}

// _wanted: the event types a selection means. sel: null / true / 'true' / 'enabled' ... = the calendar's enabled types,
// false / 'off' / 'none' = none, 'all' = every type, else names or groups ('CPI,FOMC' -> CPI, FOMC, FOMC_PRESS)
inline std::set<std::string> wanted(const J &sel, const J &tdefs) {
    std::set<std::string> out;
    J none;
    auto enabled = [&]() {
        for(auto it = tdefs.begin(); it != tdefs.end(); ++it) if(truthy(tget(it.value(), "enabled", none))) out.insert(it.key());
        return out;
    };
    if(sel.is_null() || (sel.is_boolean() && sel.get<bool>())) return enabled();
    std::string low = lower(strip(py_str(sel)));
    if(low == "" || low == "true" || low == "enabled" || low == "on" || low == "default") return enabled();
    if((sel.is_boolean() && !sel.get<bool>()) || low == "false" || low == "off" || low == "none") return out;
    if(low == "all") { for(auto it = tdefs.begin(); it != tdefs.end(); ++it) out.insert(it.key()); return out; }
    std::vector<std::string> names;
    if(sel.is_string()) { for(auto &x : split(sel.get<std::string>(), ',')) if(!strip(x).empty()) names.push_back(upper(strip(x))); }
    else if(sel.is_array()) { for(auto &x : sel) if(!strip(py_str(x)).empty()) names.push_back(upper(strip(py_str(x)))); }
    for(auto it = tdefs.begin(); it != tdefs.end(); ++it) {
        J k = it.key();
        std::string g = upper(py_str(tget(it.value(), "group", k)));
        if(std::find(names.begin(), names.end(), it.key()) != names.end() || std::find(names.begin(), names.end(), g) != names.end()) out.insert(it.key());
    }
    return out;
}
inline J sel_of(const std::string &s) { return J(s); }

// every event of a known type, sorted by (date, time, event); bad rows skipped
inline std::vector<Event> all_events(const J &cal) {
    J tdefs = get(cal, "types");
    if(!truthy(tdefs)) tdefs = J::object();
    const J &evs = get(cal, "events");
    std::vector<Event> out;
    static const std::regex hhmm(R"(\d\d:\d\d)");
    J none, empty_s("");
    if(truthy(evs)) for(const J &e : evs) {
        try {
            if(!e.is_object() || !e.contains("event") || !e.contains("date")) continue;
            std::string name = upper(py_str(e.at("event")));
            if(!tdefs.is_object() || !tdefs.contains(name)) continue;
            const J &t = tdefs.at(name);
            if(!truthy(t)) continue;
            J tm = truthy(get(e, "time")) ? get(e, "time") : truthy(tget(t, "time", none)) ? tget(t, "time", none) : empty_s;
            std::string tms = py_str(tm);
            if(!std::regex_match(tms, hhmm)) continue;
            Event x;
            std::string ds = py_str(e.at("date"));
            x.date = day_num(ds.substr(0, std::min<size_t>(10, ds.size())));
            x.event = name;
            x.time = tms;
            J dk("cpi"), dn(name), ds_("");
            x.kind = py_str(tget(t, "kind", dk));
            x.group = upper(py_str(tget(t, "group", dn)));
            x.label = py_str(tget(t, "label", dn));
            x.session = py_str(tget(t, "session", ds_));
            x.enabled = truthy(tget(t, "enabled", none));
            x.confirmed = truthy(get_or(e, "confirmed", J(true)));
            x.source = py_str(get_or(e, "source", J("")));
            x.ref = py_str(get_or(e, "ref", J("")));
            out.push_back(x);
        } catch(const ValueError &) { continue; }
    }
    std::stable_sort(out.begin(), out.end(), [](const Event &a, const Event &b) {
        if(a.date != b.date) return a.date < b.date;
        if(a.time != b.time) return a.time < b.time;
        return a.event < b.event;
    });
    return out;
}
inline std::vector<Event> events(long day, const J &types, const J &cal) {
    J tdefs = truthy(get(cal, "types")) ? get(cal, "types") : J::object();
    auto want = wanted(types, tdefs);
    std::vector<Event> out;
    for(auto &e : all_events(cal)) if(e.date == day && want.count(e.event)) out.push_back(e);
    return out;
}
inline std::vector<Event> upcoming(long day, long n_days, const J &types, const J &cal) {
    J tdefs = truthy(get(cal, "types")) ? get(cal, "types") : J::object();
    auto want = wanted(types, tdefs);
    std::vector<Event> out;
    for(auto &e : all_events(cal)) if(day <= e.date && e.date <= day + n_days && want.count(e.event)) out.push_back(e);
    return out;
}

// data_step: the data surprise step of a reading record
inline J data_step_of(const std::string &kind, const J &rec, double c1 = 0.1, double c2 = 0.2, double f1 = 5.0, double f2 = 15.0) {
    J a = truthy(get(rec, "actual")) ? get(rec, "actual") : J::object();
    J c = truthy(get(rec, "consensus")) ? get(rec, "consensus") : J::object();
    OptI s;
    if(kind_family(kind) == "fomc") s = fomc_step(get(a, "change_bp"), get(c, "expected_bp"), f1, f2, get(a, "tone"));
    else if(kind == "jobs") {
        auto div = [](const J &v) { Opt x = num(v); return x ? J(*x / 50) : J(); };
        // _div: float(v) / 50 (a non-number -> None); num() also drops NaN / inf, which cpi_step drops too
        s = cpi_step(div(get(a, "payrolls_k")), div(get(c, "payrolls_k")), 1.0, 2.0);
    } else {
        std::string key = (!get(a, "core_mom").is_null() && !get(c, "core_mom").is_null()) ? "core_mom" : "mom";
        s = cpi_step(get(a, key), get(c, key), c1, c2);
    }
    return s ? J(*s) : J();
}

// a manual step as Python's `manual in scale.STEPS` (1.0 and True count)
inline OptI manual_of(const J &m) {
    if(!(m.is_number() || m.is_boolean())) return OptI();
    double v = reg::to_float(m, "manual");
    for(int s : STEPS()) if(v == s) return s;
    return OptI();
}

// reading: manual > consensus vs actual > the market reaction (FOMC_PRESS: FOMC's record)
inline Reading reading(long day, const std::string &event, const J &readings, const J &cal) {
    std::string name = upper(event);
    J tdefs = truthy(get(cal, "types")) ? get(cal, "types") : J::object();
    J t = has(tdefs, name) && truthy(tdefs.at(name)) ? tdefs.at(name) : J::object();
    J dk(name.rfind("FOMC", 0) == 0 ? "fomc" : "cpi"), dn(name);
    std::string kind = py_str(tget(t, "kind", dk));
    std::string d = civil_from_days(day);
    J rec = get(readings, d + "/" + name);
    if(!truthy(rec)) rec = get(readings, d + "/" + upper(py_str(tget(t, "group", dn))));
    if(!truthy(rec)) rec = J::object();
    J ds = get(rec, "data_step");
    if(ds.is_null()) ds = data_step_of(kind, rec);
    J re_ = truthy(get(rec, "reaction")) ? get(rec, "reaction") : J::object();
    std::optional<std::tuple<J, J, double>> react;
    if(!get(re_, "step").is_null()) {
        const J &cf = get(re_, "confidence");
        react = std::make_tuple(get(re_, "step"), get(re_, "score"), truthy(cf) ? reg::to_float(cf, "confidence") : 0.0);
    }
    return combine(name, kind, ds, react, manual_of(get(rec, "manual_step")));
}

struct Window {
    std::string group;
    When start, end, first, last;
    std::vector<Event> evs;
    bool contains(const When &now) const { return start <= now && now < end; }
    std::string tag() const {
        std::vector<std::string> t;
        for(auto &e : evs) t.push_back(e.tag());
        return join(t, "; ");
    }
};
// one window per group of the day's selected events, from before_min before the first release to after_min
// (after_by_group[group]: FOMC 30) after the last; sorted by start
inline std::vector<Window> windows(long day, const J &types, double before_min, double after_min, const std::map<std::string, double> &after_by_group,
                                   const J &cal) {
    std::vector<std::pair<std::string, std::vector<Event>>> by;
    for(auto &e : events(day, types, cal)) {
        auto it = std::find_if(by.begin(), by.end(), [&](auto &p) { return p.first == e.group; });
        if(it == by.end()) by.push_back({e.group, {e}});
        else it->second.push_back(e);
    }
    std::vector<Window> out;
    for(auto &g : by) {
        When first = g.second[0].at(), last = first;
        for(auto &e : g.second) { if(e.at() < first) first = e.at(); if(last < e.at()) last = e.at(); }
        auto it = after_by_group.find(g.first);
        double after = it != after_by_group.end() ? it->second : after_min;
        Window w;
        w.group = g.first;
        w.start = first.plus_min(-before_min);
        w.end = last.plus_min(after);
        w.first = first;
        w.last = last;
        w.evs = g.second;
        out.push_back(w);
    }
    std::stable_sort(out.begin(), out.end(), [](const Window &a, const Window &b) { return a.start < b.start; });
    return out;
}

// validate: (errors, warnings) of a calendar document
inline std::pair<std::vector<std::string>, std::vector<std::string>> validate(const J &cal) {
    std::vector<std::string> errors, warns;
    if(!cal.is_object()) return {{"not a JSON object"}, {}};
    J tdefs = get(cal, "types");
    if(!tdefs.is_object() || tdefs.empty()) { errors.push_back("no \"types\""); tdefs = J::object(); }
    for(auto it = tdefs.begin(); it != tdefs.end(); ++it) {
        const J &t = it.value();
        if(!t.is_object()) { errors.push_back("type " + it.key() + ": not an object"); continue; }
        std::string k = py_str(get_or(t, "kind", J("")));
        bool ok = false;
        for(auto x : KINDS) if(k == x) ok = true;
        if(!ok) errors.push_back("type " + it.key() + ": kind " + otr::py_repr(get(t, "kind")) + " is not one of cpi, core_cpi, fomc, ppi, jobs, pce");
        if(!get_or(t, "enabled", J(false)).is_boolean()) errors.push_back("type " + it.key() + ": enabled must be true or false");
    }
    J evs = get(cal, "events");
    if(!evs.is_array()) { errors.push_back("no \"events\" list"); evs = J::array(); }
    std::set<std::pair<long, std::string>> seen;
    static const std::regex tre(R"(([01]\d|2[0-3]):[0-5]\d)");
    for(size_t i = 0; i < evs.size(); i++) {
        const J &e = evs[i];
        std::string where = "event " + std::to_string(i + 1);
        if(!e.is_object()) { errors.push_back(where + ": not an object"); continue; }
        long d;
        try { d = day_num(py_str(get(e, "date"))); } catch(const ValueError &) {
            errors.push_back(where + ": date " + otr::py_repr(get(e, "date")) + " is not YYYY-MM-DD");
            continue;
        }
        std::string name = upper(py_str(get_or(e, "event", J(""))));
        where = civil_from_days(d) + " " + name;
        if(!tdefs.contains(name)) { warns.push_back(where + ": unknown event type (ignored)"); continue; }
        std::string tm = py_str(get_or(e, "time", J("")));
        if(!std::regex_match(tm, tre)) errors.push_back(where + ": time " + otr::py_repr_str(tm) + " is not HH:MM");
        if(weekday(d) >= 5) errors.push_back(where + ": a weekend day");
        if(seen.count({d, name})) errors.push_back(where + ": listed twice");
        seen.insert({d, name});
        if(!truthy(get(e, "source"))) warns.push_back(where + ": no source");
        if(has(e, "confirmed") && e.at("confirmed").is_boolean() && !e.at("confirmed").get<bool>())
            warns.push_back(where + ": not confirmed (" + (truthy(get(e, "note")) ? py_str(get(e, "note")) : std::string("tentative")) + ")");
    }
    return {errors, warns};
}

// atomic_write_json: a temp file in the same folder, fsync, rename (json.dumps(indent=1) + newline, mode 0644)
inline void atomic_write_json(const std::string &path, const J &doc) {
    fs::path p(path);
    std::error_code ec;
    fs::create_directories(p.parent_path(), ec);
    std::string tmpl = (p.parent_path() / ("." + p.filename().string() + ".XXXXXX.tmp")).string();
    std::vector<char> buf(tmpl.begin(), tmpl.end());
    buf.push_back(0);
    int fd = mkstemps(buf.data(), 4);
    if(fd < 0) throw std::runtime_error("[Errno " + std::to_string(errno) + "] " + std::strerror(errno) + ": " + otr::py_repr_str(path));
    std::string text = dumps_indent1(doc) + "\n";
    bool ok = ::write(fd, text.data(), text.size()) == (ssize_t)text.size();
    ok = ::fsync(fd) == 0 && ok;
    ok = ::close(fd) == 0 && ok;
    ::chmod(buf.data(), 0644);
    if(!ok || ::rename(buf.data(), path.c_str()) != 0) {
        ::unlink(buf.data());
        throw std::runtime_error("write failed: " + path);
    }
}

// update_reading: merge fields into one event's record (null values dropped; a dict merges into a dict) and write
// the file atomically; `updated` is now (naive local, seconds)
inline J update_reading(long day, const std::string &event, const std::string &path_in, const J &fields, const std::string &updated) {
    std::string p = path_in.empty() ? readings_path() : path_in;
    J doc = exists(p) ? read_json(p) : J();
    if(!doc.is_object() || !get(doc, "readings").is_object()) doc = J{{"schema_version", 1}, {"readings", J::object()}};
    std::string key = civil_from_days(day) + "/" + upper(event);
    J rec = truthy(get(doc["readings"], key)) ? doc["readings"][key] : J::object();
    for(auto it = fields.begin(); it != fields.end(); ++it) {
        if(it.value().is_null()) continue;
        if(it.value().is_object() && get(rec, it.key()).is_object()) {
            J m = rec[it.key()];
            for(auto jt = it.value().begin(); jt != it.value().end(); ++jt) m[jt.key()] = jt.value();
            rec[it.key()] = m;
        } else rec[it.key()] = it.value();
    }
    rec["updated"] = updated;
    doc["readings"][key] = rec;
    atomic_write_json(p, doc);
    return rec;
}

// for_run: the SIP run's macro record {day, events [{event, time, group}], tag, surprise, pre_event, error}
inline J for_run(const When &now, const J &types, const J &cal_in, const J *readings_in = nullptr) {
    J out = J{{"day", now.date()}, {"events", J::array()}, {"tag", ""}, {"surprise", ""}, {"pre_event", ""}, {"error", ""}};
    try {
        J cal = cal_in;
        auto evs = events(now.day, types, cal);
        J ev = J::array();
        std::vector<std::string> tags;
        for(auto &e : evs) { ev.push_back(J{{"event", e.event}, {"time", e.time}, {"group", e.group}}); tags.push_back(e.tag()); }
        out["events"] = ev;
        out["tag"] = join(tags, "; ");
        std::vector<std::string> texts;
        std::set<std::string> seen;
        J rd = readings_in ? *readings_in : load_readings();
        for(auto &e : evs) {
            if(seen.count(e.group) || now < e.at()) continue;
            Reading r = reading(e.date, e.group, rd, cal);
            if(r.step) { texts.push_back(r.text()); seen.insert(e.group); }
        }
        out["surprise"] = join(texts, "; ");
        std::string pre;
        for(auto &e : evs) if(e.session == "pre" && now < e.at() && (pre.empty() || e.time < pre)) pre = e.time;
        out["pre_event"] = pre;
    } catch(const std::exception &ex) {
        std::string w = std::string(dynamic_cast<const AttributeError *>(&ex) ? "AttributeError" : dynamic_cast<const ValueError *>(&ex) ? "ValueError" : "Exception") +
                        ": " + ex.what();
        out["error"] = w.substr(0, 200);
    }
    return out;
}

// pipeline.macro_record: for_run plus the pre-market score factor while a pre-market release is still ahead
inline J run_record(const When &now, const J &list_events, const J &pre_score_factor) {
    J rec = J{{"day", ""}, {"events", J::array()}, {"tag", ""}, {"surprise", ""}, {"pre_event", ""}, {"pre_score_factor", 1.0}, {"error", ""}};
    try {
        J got = for_run(now, list_events, load_calendar());
        for(auto it = got.begin(); it != got.end(); ++it) rec[it.key()] = it.value();
        double f = truthy(pre_score_factor) ? reg::to_float(pre_score_factor, "macro_pre_score_factor") : 1.0;
        rec["pre_score_factor"] = (truthy(rec["pre_event"]) && 0 < f && f < 1) ? J(f) : J(1.0);
    } catch(const std::exception &ex) {
        rec["error"] = (std::string("Exception: ") + ex.what()).substr(0, 200);
    }
    return rec;
}

// ---------------------------------------------------------------- published.py

inline std::string events_path(const std::string &root = "") { return (root.empty() ? data_root() : root) + "/proc/macro/events.json"; }

inline J published_record(const Event &e, const J &readings, const When &now, const J &cal_for_reading) {
    J rec = truthy(get(readings, e.id())) ? get(readings, e.id()) : J::object();
    Reading r = reading(e.date, e.event, readings, cal_for_reading);
    J react = truthy(get(rec, "reaction")) ? get(rec, "reaction") : J::object();
    bool released = now >= e.at();
    J o = J::object();
    o["id"] = e.id();
    o["date"] = e.date_iso();
    o["event"] = e.event;
    o["kind"] = e.kind;
    o["time_et"] = e.time;
    o["group"] = e.group;
    o["enabled"] = e.enabled;
    o["consensus"] = get(rec, "consensus");
    o["prior"] = get(rec, "prior");
    o["actual"] = released ? get(rec, "actual") : J();
    o["surprise"] = released && r.step ? J(*r.step) : J();
    o["label"] = released && r.step ? label_of(e.kind, r.step, true) : "";
    o["status"] = released ? "released" : "upcoming";
    o["source"] = truthy(get(rec, "source")) ? get(rec, "source") : J(e.source);
    o["confirmed"] = e.confirmed;
    o["reaction"] = truthy(get(react, "moves")) ? get(react, "moves") : J();
    o["reaction_surprise"] = get(react, "step");
    o["reaction_confidence"] = truthy(get(react, "confidence")) ? get(react, "confidence") : J(0.0);
    o["surprise_basis"] = released && r.step ? J(r.basis) : J();
    return o;
}
// build: every event from now - since_days on. reading() inside reads the default calendar (as published.py does)
inline J build(const When &now, const J &cal, const J &readings, long since_days = 400) {
    J out = J{{"schema_version", 1}, {"generated", now.iso_seconds()}, {"events", J::array()}};
    J dcal = load_calendar();
    for(auto &e : all_events(cal)) if(e.date >= now.day - since_days) out["events"].push_back(published_record(e, readings, now, dcal));
    return out;
}
inline std::string write_published(const When &now, const std::string &path = "") {
    std::string p = path.empty() ? events_path() : path;
    atomic_write_json(p, build(now, load_calendar(), load_readings()));
    return p;
}
// the reader: the document, or null when missing, unreadable or of another schema_version
inline J load_published(const std::string &path = "") {
    J doc = read_json(path.empty() ? events_path() : path);
    if(!doc.is_object() || !(get(doc, "schema_version").is_number_integer() && get(doc, "schema_version").get<long long>() == 1) ||
       !get(doc, "events").is_array())
        return J();
    return doc;
}

// ---------------------------------------------------------------- reaction.py

// an Alpaca bar time (ISO UTC 'Z') -> naive US Eastern (the TZ database through TZ=America/New_York)
inline When et_naive(const std::string &t) {
    reg::IsoTime it;
    std::string s = t;
    if(!reg::parse_iso(s, it)) throw ValueError("Invalid isoformat string: " + otr::py_repr_str(t));
    double epoch = reg::epoch_of(it);
    time_t sec = (time_t)std::floor(epoch);
    struct tm l;
    static bool tz_set = false;
    if(!tz_set) { setenv("TZ", "America/New_York", 1); tzset(); tz_set = true; }
    localtime_r(&sec, &l);
    When w;
    w.day = days_from_civil(l.tm_year + 1900, l.tm_mon + 1, l.tm_mday);
    w.sec = l.tm_hour * 3600.0 + l.tm_min * 60.0 + l.tm_sec + (epoch - std::floor(epoch));
    return w;
}
struct Bar { When t; double o, h, l, c; };
inline std::vector<Bar> series(const J &rows) {
    std::vector<Bar> out;
    if(rows.is_array()) for(const J &r : rows) {
        try {
            if(!r.is_object() || !r.contains("t")) continue;
            Opt o = num(r.at("o")), h = num(r.at("h")), l = num(r.at("l")), c = num(r.at("c"));
            if(!o || !h || !l || !c) continue;
            out.push_back({et_naive(py_str(r.at("t"))), *o, *h, *l, *c});
        } catch(const std::exception &) { continue; }
    }
    std::stable_sort(out.begin(), out.end(), [](const Bar &a, const Bar &b) { return a.t < b.t; });
    return out;
}
inline Opt price_at(const std::vector<Bar> &s, const When &t) {
    Opt p;
    for(auto &b : s) if(b.t < t) p = b.c;
    return p;
}
// moves: {k: percent move k minutes after at} ({} with no bar in the 30 minutes before at)
inline J moves(const J &rows, const When &at, const std::vector<int> &horizons = {1, 5, 15}, double max_gap_min = 30.0) {
    auto s = series(rows);
    const Bar *last = nullptr;
    for(auto &b : s) if(b.t < at) last = &b;
    J out = J::object();
    if(!last || (at.abs() - last->t.abs()) / 60 > max_gap_min) return out;
    double base = last->c;
    for(int k : horizons) {
        Opt p = price_at(s, at.plus_min(k));
        if(p && base) out[std::to_string(k)] = reg::py_round((*p / base - 1) * 100, 4);
    }
    return out;
}
// reaction_of: {'moves': {sym: {1, 5, 15}}, 'step', 'score', 'confidence', 'horizon_min', 'at'}
inline J reaction_of(const J &rows_by_symbol, const When &at, int horizon = 15) {
    J mv = J::object(), at_h = J::object();
    if(rows_by_symbol.is_object())
        for(auto it = rows_by_symbol.begin(); it != rows_by_symbol.end(); ++it) mv[it.key()] = moves(it.value(), at);
    for(auto it = mv.begin(); it != mv.end(); ++it) {
        const J &m = get(it.value(), std::to_string(horizon));
        if(!m.is_null()) at_h[it.key()] = m;
    }
    React r = reaction_step(at_h);
    J ms = J::object();
    for(auto it = mv.begin(); it != mv.end(); ++it) if(!it.value().empty()) ms[it.key()] = it.value();
    return J{{"moves", ms}, {"step", r.step}, {"score", r.score}, {"confidence", r.confidence}, {"horizon_min", horizon}, {"at", at.iso_minutes()}};
}

}  // namespace osa_macro

#endif
