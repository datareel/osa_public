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

// carry.h: the overnight carry (what the day trader still holds or has working after its last flatten, and the next
// trading day's adoption of it) and Webull's overnight session hours.
//
// The C++ production versions of python/osa_sip/osa_sip/broker/carry.py and night_hours.py (the Python files stay
// the development versions and the reference; tests: python/osa_sip/tests/test_trader_carry_cpp.py). Times are
// naive US Eastern ISO text.

#ifndef OSA_TRADER_CARRY_H
#define OSA_TRADER_CARRY_H

#include <algorithm>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <set>
#include <sstream>

#include "ledger.h"
#include "pandas_lite.h"
#include "trader_py.h"

namespace otr {

// json.dumps(v, indent=n): ',' / ': ' separators, one item a line, ensure_ascii
inline void dump_indent(std::string &o, const J &v, int indent, int level) {
    std::string pad(size_t(indent * (level + 1)), ' '), end(size_t(indent * level), ' ');
    if(v.is_array()) {
        if(v.empty()) { o += "[]"; return; }
        o += "[\n";
        bool first = true;
        for(const auto &x : v) { if(!first) o += ",\n"; first = false; o += pad; dump_indent(o, x, indent, level + 1); }
        o += "\n" + end + "]";
        return;
    }
    if(v.is_object()) {
        if(v.empty()) { o += "{}"; return; }
        o += "{\n";
        bool first = true;
        for(auto it = v.begin(); it != v.end(); ++it) {
            if(!first) o += ",\n";
            first = false;
            o += pad;
            reg::dump_string(o, it.key());
            o += ": ";
            dump_indent(o, it.value(), indent, level + 1);
        }
        o += "\n" + end + "}";
        return;
    }
    reg::dump_value(o, v, 0, false);
}
inline std::string dumps_indent(const J &v, int indent) {
    std::string o;
    dump_indent(o, v, indent, 0);
    return o;
}

inline long long day_num(const std::string &d) {
    return days_from_civil(std::stoi(d.substr(0, 4)), std::stoi(d.substr(5, 2)), std::stoi(d.substr(8, 2)));
}

namespace night_hours {

namespace fs = std::filesystem;

// The evening a night belongs to: today from 20:00, else yesterday (the night that ended at 4:00)
inline std::string evening_of(const std::string &now) {
    std::string day = now.substr(0, 10);
    return now.substr(11, 8) >= "20:00:00" ? day : civil_date(day_num(day) - 1);
}

// Does Webull's overnight session run on this evening: Sunday to Thursday, the next morning a trading day
inline bool night_ok(const std::string &evening, const std::vector<std::string> &holidays = {}) {
    long long d = day_num(evening);
    int w = weekday_of(d);
    std::string morning = civil_date(d + 1);
    return (w == 6 || w == 0 || w == 1 || w == 2 || w == 3) &&
           std::find(holidays.begin(), holidays.end(), morning) == holidays.end();
}

// Is now inside an overnight session
inline bool in_night(const std::string &now, const std::vector<std::string> &holidays = {}) {
    std::string t = now.size() > 11 ? now.substr(11) : "00:00:00";
    return (t >= "20:00:00" || t < "04:00:00") && night_ok(evening_of(now), holidays);
}

// manager.etc_twin: <root>/var/osa_x[/sub] -> <root>/etc/osa_x[/sub], '' when not var/osa_*
inline std::string etc_twin(const std::string &state_dir) {
    std::string p = fs::path(state_dir).lexically_normal().string();
    if(p.size() > 1 && p.back() == '/') p.pop_back();
    std::vector<std::string> parts;
    std::stringstream ss(p);
    std::string x;
    while(std::getline(ss, x, '/')) parts.push_back(x);
    for(int i = int(parts.size()) - 2; i >= 0; i--) {
        if(parts[i] == "var" && parts[i + 1].rfind("osa_", 0) == 0) {
            std::string out;
            for(int k = 0; k < (int)parts.size(); k++) {
                if(k) out += "/";
                out += k == i ? "etc" : parts[k];
            }
            return out.empty() ? "/" : out;
        }
    }
    return "";
}

// The SIP manager's market holidays (etc/osa_sip_manager/config.json, else the old var one), [] when unreadable
inline std::vector<std::string> holidays_from(const std::string &var_dir) {
    std::vector<std::string> out;
    try {
        std::string state = (fs::path(var_dir) / "osa_sip_manager").string();
        std::string old = (fs::path(state) / "config.json").string(), twin = etc_twin(state), path = old;
        std::error_code ec;
        if(!twin.empty()) {
            std::string nw = (fs::path(twin) / "config.json").string();
            path = fs::exists(nw, ec) ? nw : fs::exists(old, ec) ? old : nw;
        }
        std::ifstream f(path, std::ios::binary);
        if(!f) return {};
        std::stringstream b;
        b << f.rdbuf();
        J doc;
        if(!reg::loads(b.str(), doc) || !doc.is_object()) return {};
        const J &h = get(doc, "holidays");
        if(!py_truthy(h)) return {};
        if(!h.is_array()) return {};
        for(const auto &d : h) out.push_back(py_str(d));
    } catch(...) {
        return {};
    }
    return out;
}

inline std::string night_ledger_file(const std::string &mode_dir, const std::string &evening) {
    return (fs::path(mode_dir) / "night" / (evening + ".jsonl")).string();
}

// The night ledger of the evening now belongs to shows shares held or orders working (unreadable: true)
inline bool something_open(const std::string &mode_dir, const std::string &now) {
    try {
        ledger::DayState st = ledger::fold(ledger::Writer::read_records_py(night_ledger_file(mode_dir, evening_of(now))));
        return !st.held().empty() || !st.open_orders().empty();
    } catch(...) {
        return true;
    }
}

}  // namespace night_hours

namespace carry {

namespace fs = std::filesystem;

inline std::string carry_file(const std::string &mode_dir, const std::string &day) {
    return (fs::path(mode_dir) / ("carry_" + day + ".json")).string();
}

// {'held': {ticker: {shares, avg_cost, broker_shares, reference}}, 'working': [{order}]}
inline J snapshot(const ledger::DayState &st, const J &positions, const J &refs = J()) {
    J held = J::object();
    auto h = st.held();
    std::sort(h.begin(), h.end(), [](const auto &a, const auto &b) { return a.first < b.first; });
    for(const auto &p : h) {
        J row = J::object();
        row["shares"] = p.second->shares();
        row["avg_cost"] = py_round(p.second->avg_cost(), 4);
        if(!positions.is_null()) {
            const J &v = get(positions, p.first);
            row["broker_shares"] = py_truthy(v) ? fnum(v, "broker_shares") : 0.0;
        }
        if(py_truthy(refs) && py_truthy(get(refs, p.first))) row["reference"] = get(refs, p.first);
        held[p.first] = row;
    }
    auto open = st.open_orders();
    std::stable_sort(open.begin(), open.end(), [](const J *a, const J *b) {
        return py_str(get(*a, "client_order_id")) < py_str(get(*b, "client_order_id"));
    });
    J working = J::array();
    for(const J *o : open) {
        J w = J::object();
        for(const char *k : {"client_order_id", "ticker", "leg", "side", "order_type", "quantity", "limit_price", "status",
                             "purpose", "filled_qty"})
            w[k] = get(*o, k);
        working.push_back(w);
    }
    return J{{"held", held}, {"working", working}};
}

inline std::string describe(const J &snap) {
    std::string held, work;
    const J &h = get(snap, "held");
    if(h.is_object())
        for(auto it = h.begin(); it != h.end(); ++it)
            held += (held.empty() ? "" : ", ") + it.key() + " " + py_str(it.value().at("shares")) + " @ " +
                    py_str(it.value().at("avg_cost"));
    const J &w = get(snap, "working");
    if(w.is_array())
        for(const auto &o : w)
            work += (work.empty() ? "" : ", ") + py_str(o.at("ticker")) + " " + py_str(o.at("leg")) + " " +
                    py_str(o.at("side")) + " " + py_str(o.at("quantity")) + " @ " + py_str(get(o, "limit_price"));
    std::vector<std::string> parts;
    if(!held.empty()) parts.push_back("held " + held);
    if(!work.empty()) parts.push_back("working " + work);
    std::string out;
    for(size_t i = 0; i < parts.size(); i++) out += (i ? "; " : "") + parts[i];
    return out.empty() ? "nothing" : out;
}

inline std::string write(const std::string &mode_dir, const std::string &day, const std::string &mode,
                         const std::string &stage, const J &snap, const std::string &when) {
    std::string path = carry_file(mode_dir, day);
    std::error_code ec;
    fs::create_directories(fs::path(path).parent_path(), ec);
    J doc = J{{"day", day}, {"mode", mode}, {"stage", stage}, {"time", when}};
    for(auto it = snap.begin(); it != snap.end(); ++it) doc[it.key()] = it.value();
    std::string tmp = path.substr(0, path.size() - 5) + ".json.tmp";
    {
        std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
        f << dumps_indent(doc, 1);
    }
    fs::rename(tmp, path);
    return path;
}

// The carry file's object, else null
inline J read(const std::string &mode_dir, const std::string &day) {
    std::string path = carry_file(mode_dir, day);
    std::ifstream f(path, std::ios::binary);
    if(!f) return J();
    std::stringstream b;
    b << f.rdbuf();
    J d;
    if(!reg::loads(b.str(), d) || !d.is_object()) return J();
    return d;
}

// The newest weekday before day (up to back days) with a ledger or a carry file: '' when none
inline std::string previous_day(const std::string &mode_dir, const std::string &day, int back = 6) {
    long long d0 = day_num(day);
    for(int n = 1; n <= back; n++) {
        long long d = d0 - n;
        if(weekday_of(d) >= 5) continue;
        std::string ds = civil_date(d);
        std::error_code ec;
        if(fs::exists(fs::path(mode_dir) / (ds + ".jsonl"), ec) || fs::exists(carry_file(mode_dir, ds), ec)) return ds;
    }
    return "";
}

// The old days' client order id prefixes an adopted carry widens the reconcile to (carry_checked lines)
inline std::vector<std::string> old_prefixes(const J &records) {
    std::set<std::string> s;
    for(const auto &r : records)
        if(eq(r, "event", "carry_checked") && py_truthy(get(r, "prefix"))) s.insert(py_str(r.at("prefix")));
    return {s.begin(), s.end()};
}

}  // namespace carry
}  // namespace otr

#endif
