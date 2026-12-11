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

// similar.h: similar setups from the learning object database, the C++ production version of
// python/osa_sip/osa_sip/similar.py (docs/automation/osa_similar.md; design rule 11/12: "The learning database should
// be where we go to find similar setups").
//
// It reads the learning database's nightly text exports ($OSAdata/db/learning/export/YYYY/MM/DD[.vN].txt,
// cpp/osa_learn_db/FORMAT.md) for the days before the setup, the loss labels and lessons in
// $OSAdata/journal/losses/annotations.jsonl and, for market cap, float and outstanding shares, the SIP run inputs
// (screeners/sip/reports/archive/history/*.csv). It returns the k nearest past setups (taken, refused or missed
// decisions with their setup snapshot) with what happened, and ONE plain-words line:
//
//     "8 similar (post, 31 past setups searched): taken 3: win rate 1/3 (33%), avg -9.0% P&L; ..."
//
// Typed objects + plain words, NO learned thresholds: the distance is a fixed, hand-set scale per feature (FEATURES;
// nothing is fitted). The search always returns the nearest setups with their counts. Read only, except the trader
// hook's setup cache ($OSAvar/osa_similar/setups, one small JSON file a day, the same file DEV writes).
//
// The trader's similar_setups 'log' (TraderHook, log_line): one 'similar' ledger line per ticker and decision, written
// only when the line's substance changes. A log line only: it never changes a decision or an order.
// Tests: automate/tests/run_osa_similar_tests.sh (recorded DEV outputs on fixture exports).

#ifndef OSA_TRADER_SIMILAR_H
#define OSA_TRADER_SIMILAR_H

#include <fnmatch.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include "csv_frame.h"
#include "evidence.h"
#include "trader_py.h"

namespace otr {
namespace similar {

namespace fs = std::filesystem;

struct SimilarError : std::runtime_error {
    using std::runtime_error::runtime_error;
};

inline const std::vector<std::string> &SESSIONS() {
    static const std::vector<std::string> *v = new std::vector<std::string>{"overnight", "pre", "regular", "post", "night"};
    return *v;
}
// news_rating as an order (the SIP's ratings, worst to best); '' = no rated news
inline int news_order(const J &v) {
    if(!v.is_string()) return 0;
    static const std::map<std::string, int> *m = new std::map<std::string, int>{
        {"dumped", -3}, {"down_lot", -2}, {"down_little", -1}, {"", 0}, {"none", 0}, {"up_little", 1}, {"up_lot", 2}, {"explode", 3}};
    auto it = m->find(v.get<std::string>());
    return it == m->end() ? 0 : it->second;
}

// name: (weight, scale, kind). A term is |query - candidate| / scale, capped at TERM_CAP; 'log' compares ln(value);
// 'cat' is 0 when equal, else 1; 'age' compares ln(1 + minutes), no news vs news = 1. Hand set, fixed.
struct Feature { const char *name; double weight, scale; const char *kind; };
inline const std::vector<Feature> &FEATURES() {
    static const std::vector<Feature> *f = new std::vector<Feature>{
        {"session", 2.0, 1.0, "cat"},
        {"price", 1.0, std::log(2.0), "log"},
        {"vs_vwap_pct", 1.0, 5.0, "lin"},
        {"rsi", 1.0, 15.0, "lin"},
        {"from_high_pct", 1.0, 10.0, "lin"},
        {"day_change_pct", 1.0, 20.0, "lin"},
        {"toxicity", 1.0, 25.0, "lin"},
        {"market_cap", 0.5, std::log(4.0), "log"},
        {"float_pct", 0.5, 25.0, "lin"},
        {"news_rating", 1.0, 2.0, "lin"},
        {"news_age_min", 0.5, std::log(4.0), "age"},
        {"spy_vs_vwap_pct", 0.5, 0.5, "lin"},
        {"spy_day_pct", 0.5, 1.0, "lin"},
        {"employees_band", 0.5, 1.0, "cat"},
        {"tiny_staff", 1.0, 1.0, "cat"},
        {"tiny_lab", 1.0, 1.0, "cat"},
    };
    return *f;
}
inline const double TERM_CAP = 3.0;
inline const double MISSING_TERM = TERM_CAP;
inline const char *const NOT_AVAILABLE = "sector ETF trend";
inline const char *const FLAG_FEATURES[] = {"session", "price", "vs_vwap_pct", "rsi", "from_high_pct", "day_change_pct", "toxicity",
                                            "market_cap", "float_pct", "news_rating", "news_age_min", "spy_vs_vwap_pct", "spy_day_pct"};

inline std::string data_root() {
    const char *a = std::getenv("OSAdata");
    if(a && *a) return a;
    const char *b = std::getenv("OSA_DATA");
    if(b && *b) return b;
    const char *h = std::getenv("HOME");
    return (fs::path(h ? h : "") / "osa_data").string();
}

// float(v) when finite, else none (similar._num)
inline Opt num_(const J &v) {
    reg::Opt r = reg::num(v);
    return r ? Opt(r.v) : Opt();
}
inline Opt num_(const J *v) { return v ? num_(*v) : Opt(); }

// '35.98M' / '1.2B' / '35980000' -> float (similar._cap_number)
inline Opt cap_number(const std::string &v) {
    std::string s = strip(v), t;
    for(char c : s) if(c != ',') t += c;
    double mult = 0;
    if(!t.empty()) {
        char c = (char)std::toupper((unsigned char)t.back());
        mult = c == 'K' ? 1e3 : c == 'M' ? 1e6 : c == 'B' ? 1e9 : c == 'T' ? 1e12 : 0;
    }
    if(mult) {
        Opt a = num_(J(t.substr(0, t.size() - 1)));
        if(a) return Opt(*a * mult);
    }
    return num_(J(t));
}

inline std::string pyfmt(const char *spec, double x) {
    char b[64];
    std::snprintf(b, sizeof b, spec, x);
    return b;
}

// ------------------------------------------------------------------------------------------------ dates
inline long long days_from_civil(int y, unsigned m, unsigned d) {
    y -= m <= 2;
    const long long era = (y >= 0 ? y : y - 399) / 400;
    const unsigned yoe = (unsigned)(y - era * 400);
    const unsigned doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
    const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    return era * 146097 + (long long)doe - 719468;
}
inline std::string civil_from_days(long long z) {
    z += 719468;
    const long long era = (z >= 0 ? z : z - 146096) / 146097;
    const unsigned doe = (unsigned)(z - era * 146097);
    const unsigned yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    long long y = (long long)yoe + era * 400;
    const unsigned doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    const unsigned mp = (5 * doy + 2) / 153;
    const unsigned d = doy - (153 * mp + 2) / 5 + 1;
    const unsigned m = mp < 10 ? mp + 3 : mp - 9;
    y += m <= 2;
    char b[16];
    std::snprintf(b, sizeof b, "%04lld-%02u-%02u", y, m, d);
    return b;
}
// date.fromisoformat for YYYY-MM-DD; throws on anything else
inline long long day_number(const std::string &s) {
    int y, mo, d;
    if(!reg::parse_date(s, y, mo, d)) throw SimilarError("ValueError: Invalid isoformat string: '" + s + "'");
    return days_from_civil(y, (unsigned)mo, (unsigned)d);
}
inline std::vector<std::string> days_back(const std::string &day, int n) {
    long long z = day_number(day);
    std::vector<std::string> out;
    for(int i = n; i >= 0; i--) out.push_back(civil_from_days(z - i));
    return out;
}
inline std::string hhmm(int minute) {
    char b[16];
    std::snprintf(b, sizeof b, "%02d:%02d", minute / 60, minute % 60);
    return b;
}

// ------------------------------------------------------------------------------------------------ the exports
inline std::string unesc(const std::string &s) {
    std::string out;
    for(size_t i = 0; i < s.size(); i++) {
        char c = s[i];
        if(c == '\\' && i + 1 < s.size()) {
            i++;
            char n = s[i];
            out += n == 't' ? '\t' : n == 'n' ? '\n' : n == 'r' ? '\r' : n;
        } else out += c;
    }
    return out;
}
inline std::string unquote(const std::string &t) {
    if(t.size() < 2 || t.front() != '"' || t.back() != '"') throw SimilarError("ExportError: not a quoted string");
    std::string out;
    for(size_t i = 1; i + 1 < t.size(); i++) {
        char c = t[i];
        if(c == '\\') {
            i++;
            char n = t[i];
            out += n == 't' ? '\t' : n == 'n' ? '\n' : n == 'r' ? '\r' : n;
        } else out += c;
    }
    return out;
}
inline J split_list(const std::string &t) {
    if(t.size() < 2 || t.front() != '[' || t.back() != ']') throw SimilarError("ExportError: not a list");
    J out = J::array();
    size_t i = 1, end = t.size() - 1;
    while(i < end) {
        size_t j = i + 1;
        while(j < end) {
            if(t[j] == '\\') { j += 2; continue; }
            if(t[j] == '"') break;
            j++;
        }
        out.push_back(unquote(t.substr(i, j + 1 - i)));
        i = j + 1;
        if(i < end && t[i] == ',') i++;
    }
    return out;
}
// the members field: name=value separated by spaces -> [(name, raw token)] (osa_learn_db_reader.parse_members)
inline std::vector<std::pair<std::string, std::string>> parse_members(const std::string &s) {
    std::vector<std::pair<std::string, std::string>> out;
    size_t i = 0, n = s.size();
    while(i < n) {
        while(i < n && s[i] == ' ') i++;
        size_t eq = s.find('=', i);
        if(eq == std::string::npos) break;
        std::string name = s.substr(i, eq - i);
        size_t j = eq + 1;
        int depth = 0;
        bool inq = false;
        while(j < n) {
            char c = s[j];
            if(inq) {
                if(c == '\\') j++;
                else if(c == '"') inq = false;
            } else if(c == '"') inq = true;
            else if(c == '[') depth++;
            else if(c == ']') depth--;
            else if(c == ' ' && depth == 0) break;
            j++;
        }
        if(j > n) j = n;
        out.emplace_back(name, s.substr(eq + 1, j - eq - 1));
        i = j;
    }
    return out;
}
// the reader's _value: '-' None, "..." str, [..] list, @id a reference outside the day ({"@": id}), else int / float
inline J token_value(const std::string &tok) {
    if(tok == "-") return J();
    if(!tok.empty() && tok[0] == '"') return unquote(tok);
    if(!tok.empty() && tok[0] == '[') return split_list(tok);
    if(!tok.empty() && tok[0] == '@') return J{{"@", tok.substr(1)}};
    {
        std::string t = strip(tok);
        bool isint = !t.empty();
        size_t k = (!t.empty() && (t[0] == '+' || t[0] == '-')) ? 1 : 0;
        if(k >= t.size()) isint = false;
        for(size_t q = k; q < t.size() && isint; q++) if(!std::isdigit((unsigned char)t[q])) isint = false;
        if(isint) {
            try { return J((long long)std::stoll(t)); } catch(const std::exception &) { /* a huge int: as a float */ }
        }
    }
    double f;
    if(reg::py_float_str(tok, f)) return J(f);
    throw SimilarError("ValueError: could not convert string to float: '" + tok + "'");
}

struct LDay;
struct LObj {
    std::string cls;
    long long lid = 0;
    std::map<std::string, std::string> raw;
    std::map<std::string, J> m;
    std::optional<long long> parent;
    std::string narrative;
    const LDay *day = nullptr;
    const J *attr(const std::string &k) const { auto it = m.find(k); return it == m.end() ? nullptr : &it->second; }
    // getattr(obj, name): the member, or AttributeError
    const J &req(const std::string &k) const {
        auto it = m.find(k);
        if(it == m.end()) throw SimilarError("AttributeError: '" + cls + "' has no attribute '" + k + "'");
        return it->second;
    }
    std::string str(const std::string &k, const std::string &dflt = "") const {     // str(getattr(o, k, dflt))
        const J *v = attr(k);
        return v ? py_str(*v) : dflt;
    }
    bool known(const std::string &k) const {
        const J *v = attr(k);
        const J *miss = attr("missing");
        if(miss && miss->is_array()) for(auto &x : *miss) if(x.is_string() && x.get<std::string>() == k) return false;
        return !(v && v->is_number_float() && std::isnan(v->get<double>()));
    }
    const LObj *ref(const std::string &name) const;
};
struct LDay {
    std::string day;
    std::vector<std::unique_ptr<LObj>> objects;
    std::map<long long, const LObj *> by_lid;
    std::map<std::string, const LObj *> by_id;
    const LObj *root = nullptr;
};
inline const LObj *LObj::ref(const std::string &name) const {
    auto it = raw.find(name);
    if(it == raw.end() || it->second == "-") return nullptr;
    const std::string &tok = it->second;
    if(!tok.empty() && tok[0] == '@') {
        auto f = day->by_id.find(tok.substr(1));
        return f == day->by_id.end() ? nullptr : f->second;          // ('@', id): not a LearnObject
    }
    long long lid;
    try { lid = std::stoll(tok); } catch(const std::exception &) { throw SimilarError("ValueError: invalid literal for int(): '" + tok + "'"); }
    auto f = day->by_lid.find(lid);
    return f == day->by_lid.end() ? nullptr : f->second;
}

inline bool read_file(const std::string &path, std::string &out) {
    std::ifstream f(path, std::ios::binary);
    if(!f) return false;
    std::stringstream ss;
    ss << f.rdbuf();
    out = ss.str();
    return true;
}

// The export's decision side only (TradingDay, Decision, SetupSnapshot, Trade, LossReview); the checksum is not
// checked here (cpp/bin/osa_learn_db --check does). similar.load_day.
inline std::unique_ptr<LDay> load_day(const std::string &path) {
    std::string text;
    if(!read_file(path, text)) throw SimilarError("FileNotFoundError: " + path);
    auto d = std::make_unique<LDay>();
    size_t pos = 0;
    auto next_line = [&](std::string &line) -> bool {
        if(pos >= text.size()) return false;
        size_t e = text.find('\n', pos);
        if(e == std::string::npos) { line = text.substr(pos); pos = text.size(); }
        else { line = text.substr(pos, e - pos + 1); pos = e + 1; }
        return true;
    };
    std::string head;
    if(!next_line(head) || head.rfind("#osa-learn-export ", 0) != 0) throw SimilarError("ValueError: " + path + ": not a learning export");
    {
        std::istringstream hs(head);
        std::string w;
        int k = 0;
        while(hs >> w) {
            if(k++ < 2) continue;
            size_t eq = w.find('=');
            if(eq == std::string::npos) throw SimilarError("ValueError: dictionary update sequence element has length 1; 2 is required");
            if(w.substr(0, eq) == "day") d->day = w.substr(eq + 1);
        }
    }
    // never destroyed: the background day load reads this, and a process can exit while that thread runs (12/09 SEGV)
    static const std::set<std::string> &WANTED = *new std::set<std::string>{"TradingDay", "Decision", "SetupSnapshot", "Trade", "LossReview"};
    std::string line;
    while(next_line(line)) {
        size_t tab = line.find('\t');
        std::string cls = tab == std::string::npos ? line.substr(0, line.empty() ? 0 : line.size() - 1) : line.substr(0, tab);
        if(!WANTED.count(cls)) continue;
        if(!line.empty() && line.back() == '\n') line.pop_back();
        std::vector<std::string> p;
        size_t a = 0;
        for(int k = 0; k < 4; k++) {
            size_t t = line.find('\t', a);
            if(t == std::string::npos) break;
            p.push_back(line.substr(a, t - a));
            a = t + 1;
        }
        if(p.size() != 4) continue;
        p.push_back(line.substr(a));
        auto o = std::make_unique<LObj>();
        o->day = d.get();
        o->cls = p[0];
        try { o->lid = std::stoll(p[1]); } catch(const std::exception &) { throw SimilarError("ValueError: invalid literal for int(): '" + p[1] + "'"); }
        for(auto &kv : parse_members(p[2])) { o->raw[kv.first] = kv.second; o->m[kv.first] = token_value(kv.second); }
        std::string parent = p[3].size() > 7 ? p[3].substr(7) : "";
        if(parent != "-") {
            try { o->parent = std::stoll(parent); } catch(const std::exception &) { throw SimilarError("ValueError: invalid literal for int(): '" + parent + "'"); }
        }
        o->narrative = unesc(p[4]);
        const J &eid = o->req("event_id");
        const LObj *op = o.get();
        d->by_lid[o->lid] = op;
        d->by_id[eid.is_string() ? eid.get<std::string>() : py_str(eid)] = op;
        if(o->cls == "TradingDay") d->root = op;
        d->objects.push_back(std::move(o));
    }
    return d;
}

// The day's export, the last version (DD.vN.txt over DD.txt); "" when none
inline std::string export_path(const std::string &exports, const std::string &day) {
    fs::path dir = fs::path(exports) / day.substr(0, 4) / day.substr(5, 2);
    std::string dd = day.substr(8, 2);
    std::error_code ec;
    if(!fs::is_directory(dir, ec)) return "";
    std::vector<std::string> names;
    for(auto it = fs::directory_iterator(dir, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) names.push_back(it->path().filename().string());
    std::sort(names.begin(), names.end());
    std::string best;
    long long best_v = -1;
    for(auto &n : names) {
        // ^(\d\d)(?:\.v(\d+))?\.txt$ with group 1 == DD
        if(n.size() < 6 || n.compare(0, 2, dd) != 0 || n.compare(n.size() - 4, 4, ".txt") != 0) continue;
        std::string mid = n.substr(2, n.size() - 6);
        long long v = 1;
        if(!mid.empty()) {
            if(mid.size() < 3 || mid.compare(0, 2, ".v") != 0) continue;
            std::string digits = mid.substr(2);
            bool ok = !digits.empty();
            for(char c : digits) if(!std::isdigit((unsigned char)c)) ok = false;
            if(!ok) continue;
            try { v = std::stoll(digits); } catch(const std::exception &) { continue; }
        }
        if(v > best_v) { best = (dir / n).string(); best_v = v; }
    }
    return best;
}

// ------------------------------------------------------------------------------------------------ annotations
// annotations.jsonl -> {(day, ticker): [record, ...]} (the last record of each id wins, in the first one's place)
using Ann = std::map<std::pair<std::string, std::string>, std::vector<J>>;
inline Ann load_annotations(const std::string &path) {
    Ann out;
    std::string text;
    if(!read_file(path, text)) return out;
    std::vector<std::string> order;
    std::map<std::string, J> by_id;
    size_t pos = 0;
    while(pos <= text.size()) {
        size_t e = text.find('\n', pos);
        std::string line = text.substr(pos, e == std::string::npos ? std::string::npos : e - pos);
        pos = e == std::string::npos ? text.size() + 1 : e + 1;
        line = strip(line);
        if(line.empty()) continue;
        J r;
        if(!reg::loads(line, r)) continue;
        if(!r.is_object()) throw SimilarError("AttributeError: annotation is not an object");
        const J &id = get(r, "id");
        if(!py_truthy(id)) continue;
        std::string key = dumps_compact(id);
        if(!by_id.count(key)) order.push_back(key);
        by_id[key] = r;
    }
    for(auto &k : order) {
        const J &r = by_id[k];
        std::string sid = py_str(r.at("id"));
        std::vector<std::string> parts;
        size_t a = 0;
        while(true) {
            size_t b = sid.find('|', a);
            parts.push_back(sid.substr(a, b == std::string::npos ? std::string::npos : b - a));
            if(b == std::string::npos) break;
            a = b + 1;
        }
        const J &dj = get(r, "day"), &tj = get(r, "ticker");
        if((py_truthy(dj) && !dj.is_string()) || (py_truthy(tj) && !tj.is_string())) continue;     // never matches a str key
        std::string day = py_truthy(dj) ? dj.get<std::string>() : parts.front();
        std::string ticker = py_truthy(tj) ? tj.get<std::string>() : parts.back();
        out[{day, ticker}].push_back(r);
    }
    return out;
}

// ------------------------------------------------------------------------------------------------ run inputs
// {ticker: {market_cap, float_shares, outstanding, sector, industry, employees}} from the day's SIP lists and the
// day's last universe file (archive/history). Missing files = {}. Kept per process (past inputs never change).
inline std::vector<std::string> glob_dir(const std::string &dir, const std::string &pattern) {
    std::vector<std::string> out;
    std::error_code ec;
    if(!fs::is_directory(dir, ec)) return out;
    for(auto it = fs::directory_iterator(dir, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) {
        std::string n = it->path().filename().string();
        if(!n.empty() && n[0] == '.') continue;
        if(fnmatch(pattern.c_str(), n.c_str(), 0) == 0) out.push_back((fs::path(dir) / n).string());
    }
    std::sort(out.begin(), out.end());
    return out;
}
inline std::shared_ptr<const J> load_inputs(const std::string &history, const std::string &day) {
    static std::mutex *mu = new std::mutex;
    static auto *memo = new std::map<std::pair<std::string, std::string>, std::shared_ptr<const J>>;
    {
        std::lock_guard<std::mutex> g(*mu);
        auto it = memo->find({history, day});
        if(it != memo->end()) return it->second;
    }
    auto out = std::make_shared<J>(J::object());
    std::string stamp = day.substr(0, 4) + day.substr(5, 2) + day.substr(8, 2);
    std::vector<std::string> files = glob_dir(history, "sip_daytrade_top10*_" + stamp + "_*.csv");
    for(auto &f : glob_dir(history, "sip_candidates_" + stamp + "_*.csv")) files.push_back(f);
    std::sort(files.begin(), files.end());
    std::vector<std::string> uni = glob_dir(history, "sip_universe_" + stamp + "_*.csv");
    if(!uni.empty()) files.push_back(uni.back());
    static const std::vector<std::pair<std::string, std::vector<std::string>>> &COLS = *new std::vector<std::pair<std::string, std::vector<std::string>>>{     // never destroyed (see WANTED)
        {"market_cap", {"Market_Cap"}}, {"float_shares", {"Float_Shares", "Float"}}, {"outstanding", {"Outstanding"}},
        {"sector", {"Sector"}}, {"industry", {"Industry"}}, {"employees", {"Employees"}}};
    for(auto &fn : files) {
        std::string text;
        if(!read_file(fn, text)) continue;
        auto rows = csv::rows(text);
        if(rows.empty()) continue;
        std::map<std::string, size_t> col;
        for(size_t i = 0; i < rows[0].size(); i++) col[rows[0][i]] = i;
        auto cell = [&](const std::vector<std::string> &row, const std::string &name, std::string &v) -> bool {
            auto it = col.find(name);
            if(it == col.end() || it->second >= row.size()) return false;
            v = row[it->second];
            return true;
        };
        for(size_t r = 1; r < rows.size(); r++) {
            std::string t;
            if(!cell(rows[r], "Ticker", t) || t.empty()) continue;
            J &rec = (*out)[t];
            if(!rec.is_object()) rec = J::object();
            for(auto &nc : COLS) {
                for(auto &c : nc.second) {
                    std::string v;
                    if(!cell(rows[r], c, v) || v.empty() || v == "nan" || v == "-") continue;
                    if(nc.first == "sector" || nc.first == "industry") rec[nc.first] = v;
                    else { Opt x = cap_number(v); rec[nc.first] = x ? J(*x) : J(); }
                }
            }
        }
    }
    std::lock_guard<std::mutex> g(*mu);
    (*memo)[{history, day}] = out;
    return out;
}

// ------------------------------------------------------------------------------------------------ setups
struct Setup {
    std::string day, ticker, time;
    int minute = 0;
    std::string account, outcome;           // taken / refused / missed / query / flags
    J features = J::object();
    Opt result_pct, pnl;
    std::string result_text;
    std::vector<std::string> labels, lessons;
    std::string narrative, event_id;
    double distance = 0.0;
    int shared = 0;
    std::string short_() const { return ticker + " " + day.substr(5, 2) + "/" + day.substr(8, 2); }
};

inline J setup_json(const Setup &s) {                  // dataclasses.asdict order
    J o = J::object();
    o["day"] = s.day; o["ticker"] = s.ticker; o["time"] = s.time; o["minute"] = s.minute;
    o["account"] = s.account; o["outcome"] = s.outcome; o["features"] = s.features;
    o["result_pct"] = opt_json(s.result_pct); o["pnl"] = opt_json(s.pnl); o["result_text"] = s.result_text;
    o["labels"] = s.labels; o["lessons"] = s.lessons; o["narrative"] = s.narrative; o["event_id"] = s.event_id;
    o["distance"] = s.distance; o["shared"] = s.shared;
    return o;
}
inline Setup setup_from(const J &x) {                  // Setup(**x): every field, the right types, else TypeError
    static const std::vector<std::string> &KEYS = *new std::vector<std::string>{"day", "ticker", "time", "minute", "account", "outcome", "features", "result_pct", "pnl",
                                                  "result_text", "labels", "lessons", "narrative", "event_id", "distance", "shared"};
    if(!x.is_object() || x.size() != KEYS.size()) throw SimilarError("TypeError: Setup()");
    for(auto &k : KEYS) if(!x.contains(k)) throw SimilarError("TypeError: Setup()");
    Setup s;
    auto str = [&](const char *k) { const J &v = x.at(k); if(!v.is_string()) throw SimilarError("TypeError"); return v.get<std::string>(); };
    s.day = str("day"); s.ticker = str("ticker"); s.time = str("time");
    if(!x.at("minute").is_number_integer()) throw SimilarError("TypeError");
    s.minute = (int)x.at("minute").get<long long>();
    s.account = str("account"); s.outcome = str("outcome");
    if(!x.at("features").is_object()) throw SimilarError("TypeError");
    s.features = x.at("features");
    auto opt = [&](const char *k) { const J &v = x.at(k); if(v.is_null()) return Opt(); if(!v.is_number()) throw SimilarError("TypeError"); return Opt(v.get<double>()); };
    s.result_pct = opt("result_pct"); s.pnl = opt("pnl");
    s.result_text = str("result_text");
    for(auto &v : x.at("labels")) s.labels.push_back(v.is_string() ? v.get<std::string>() : py_str(v));
    for(auto &v : x.at("lessons")) s.lessons.push_back(v.is_string() ? v.get<std::string>() : py_str(v));
    s.narrative = str("narrative"); s.event_id = str("event_id");
    if(!x.at("distance").is_number()) throw SimilarError("TypeError");
    s.distance = x.at("distance").get<double>();
    s.shared = x.at("shared").is_number() ? (int)x.at("shared").get<double>() : 0;
    return s;
}

inline std::string session_of(const std::string &event_id) {
    std::vector<std::string> p;
    size_t a = 0;
    while(true) {
        size_t b = event_id.find(':', a);
        p.push_back(event_id.substr(a, b == std::string::npos ? std::string::npos : b - a));
        if(b == std::string::npos) break;
        a = b + 1;
    }
    if(p.size() > 2) for(auto &s : SESSIONS()) if(p[2] == s) return s;
    return "";
}

// The decision's own minute (its event id ends HHMMSS), else the snapshot's
inline int decision_minute(const LObj &dec, const LObj *snap) {
    std::string eid = py_str(dec.req("event_id"));
    size_t c = eid.rfind(':');
    std::string tail = c == std::string::npos ? eid : eid.substr(c + 1);
    bool dig = tail.size() == 6;
    for(char ch : tail) if(!std::isdigit((unsigned char)ch)) dig = false;
    if(dig) return std::stoi(tail.substr(0, 2)) * 60 + std::stoi(tail.substr(2, 2));
    if(!snap) return 0;
    const J *m = snap->attr("minute_of_day");
    if(!m || !py_truthy(*m)) return 0;
    return (int)std::trunc(reg::to_float(*m, "int"));
}

// employees.similar_features: employees_band, tiny_staff, tiny_lab; an unknown count leaves all three out
inline std::string employees_band(long long n) {
    static const std::pair<long long, const char *> BANDS[] = {{10, "under 10"}, {50, "10-49"}, {100, "50-99"}, {500, "100-499"}, {1000, "500-999"}};
    for(auto &b : BANDS) if(n < b.first) return b.second;
    return "1000+";
}
inline void employee_features(J &f, const J &emp, const J &sector, const J &industry) {
    auto n = evidence::employees::count(emp);
    if(!n) return;
    J nj = J(*n);
    f["employees_band"] = employees_band(*n);
    f["tiny_staff"] = evidence::employees::tiny_staff(nj, evidence::employees::DEFAULT_MAX);
    f["tiny_lab"] = evidence::employees::tiny_lab(sector, industry, nj, evidence::employees::DEFAULT_MAX);
}

inline J features_of(const LObj &dec, const LObj *snap, const LObj *tday, const J &inputs, const J &facts) {
    J f = J::object();
    std::string s = session_of(py_str(dec.req("event_id")));
    if(!s.empty()) f["session"] = s;
    if(snap) {
        static const std::pair<const char *, const char *> MEMBERS[] = {
            {"price", "price"}, {"vs_vwap_pct", "vwap_dist_pct"}, {"rsi", "rsi14"}, {"from_high_pct", "pct_from_hod"},
            {"day_change_pct", "pct_from_prior_close"}, {"spy_vs_vwap_pct", "spy_vs_vwap_pct"}};
        for(auto &nm : MEMBERS) {
            Opt v = num_(snap->attr(nm.second));
            if(v && snap->known(nm.second) && !(std::string(nm.first) == "price" && *v <= 0)) f[nm.first] = *v;
        }
        const J *src = snap->attr("source");
        if(src && src->is_string() && src->get<std::string>() == "none") {      // no bars: the snapshot's zeros mean nothing
            J g = J::object();
            if(f.contains("session")) g["session"] = f["session"];
            f = g;
        }
        const J *nr = snap->attr("news_rating");
        f["news_rating"] = (nr && py_truthy(*nr)) ? *nr : J("");
        const J *agej = snap->attr("news_age_min");
        Opt age = agej ? num_(*agej) : Opt(-1.0);
        f["news_age_min"] = (age && *age >= 0) ? J(*age) : J();       // None = no news item
    }
    Opt tox = num_(dec.attr("toxicity"));
    const J *reasons = dec.attr("toxicity_reasons");
    if(tox && (*tox > 0 || (reasons && py_truthy(*reasons)))) f["toxicity"] = *tox;
    else if(facts.is_object() && facts.contains("toxicity")) { Opt t = num_(facts.at("toxicity")); f["toxicity"] = opt_json(t); }
    if(tday) {
        Opt v = num_(tday->attr("spy_change_pct"));
        const J *rg = tday->attr("regime");
        bool unknown = !rg || (rg->is_string() && rg->get<std::string>() == "unknown");
        if(v && !unknown) f["spy_day_pct"] = *v;
    }
    const J &ticker = dec.req("ticker");
    const J &inp = ticker.is_string() && inputs.contains(ticker.get<std::string>()) ? inputs.at(ticker.get<std::string>()) : reg::null_json();
    Opt fmc = num_(get(facts, "market_cap"));
    J mc = (fmc && *fmc != 0.0) ? J(*fmc) : get(inp, "market_cap");
    if(py_truthy(mc)) f["market_cap"] = mc;
    Opt fp = num_(get(facts, "float_pct_of_total"));
    if(!fp && py_truthy(get(inp, "float_shares")) && py_truthy(get(inp, "outstanding")))
        fp = 100.0 * get(inp, "float_shares").get<double>() / get(inp, "outstanding").get<double>();
    if(fp) f["float_pct"] = *fp;
    const J &emp = (facts.is_object() && facts.contains("employees")) ? facts.at("employees") : get(inp, "employees");
    employee_features(f, emp, get(inp, "sector"), get(inp, "industry"));
    J out = J::object();
    for(auto it = f.begin(); it != f.end(); ++it) if(!it.value().is_null() || it.key() == "news_age_min") out[it.key()] = it.value();
    return out;
}

struct Outcome { Opt pct, pnl; std::string words; };
inline Outcome outcome_of(const LObj &dec) {
    std::string outcome = py_str(dec.req("outcome"));
    if(outcome == "taken") {
        const LObj *t = dec.ref("trade");
        if(t) {
            Opt pct = num_(t->attr("pnl_pct")), pnl = num_(t->attr("pnl"));
            if(!pct) throw SimilarError("TypeError: unsupported format string passed to NoneType.__format__");
            double p = pnl ? *pnl : 0.0;
            return {pct, pnl, std::string("took it: ") + (p >= 0 ? "+" : "-") + "$" + pyfmt("%.0f", std::fabs(p)) + " (" + pyfmt("%+.1f", *pct) + "%)"};
        }
        return {Opt(), Opt(), "took it: not filled"};
    }
    const J *lo = dec.attr("list_outcome");
    if(outcome == "missed" && lo && py_truthy(*lo)) {
        Opt pct = num_(dec.req("list_net_pct"));
        if(!pct) throw SimilarError("TypeError: unsupported format string passed to NoneType.__format__");
        return {pct, Opt(), "missed; the list's result " + py_str(*lo) + " (" + pyfmt("%+.1f", *pct) + "%)"};
    }
    Opt pct = num_(dec.attr("after_last_pct"));
    Opt upo = num_(dec.attr("after_max_up_pct"));
    double up = (upo && *upo != 0.0) ? *upo : 0.0;
    const J *verdict = dec.attr("verdict");
    if(!pct || (*pct == 0 && up == 0 && !(verdict && py_truthy(*verdict))))
        return {Opt(), Opt(), outcome + "; afterwards not available"};
    return {pct, Opt(), outcome + "; afterwards " + pyfmt("%+.1f", up) + "% at best, ended " + pyfmt("%+.1f", *pct) + "%"};
}

// str(c).strip().lower() with \W+ -> '_' (a byte >= 0x80 is taken as a word character)
inline std::string label_of(const std::string &c) {
    std::string s = lower(strip(c)), out;
    bool in_w = false;
    for(unsigned char ch : s) {
        bool w = std::isalnum(ch) || ch == '_' || ch >= 0x80;
        if(w) { out += (char)ch; in_w = false; }
        else if(!in_w) { out += '_'; in_w = true; }
    }
    return out;
}
// iterate a JSON value as Python iterates `x or []` (a list's items; a string's characters)
inline std::vector<std::string> items_of(const J &v) {
    std::vector<std::string> out;
    if(!py_truthy(v)) return out;
    if(v.is_array()) { for(auto &x : v) out.push_back(py_str(x)); return out; }
    if(v.is_string()) {
        const std::string &s = v.get_ref<const std::string &>();
        for(size_t i = 0; i < s.size();) {
            size_t n = 1;
            unsigned char c = (unsigned char)s[i];
            if(c >= 0xF0) n = 4; else if(c >= 0xE0) n = 3; else if(c >= 0xC0) n = 2;
            out.push_back(s.substr(i, n));
            i += n;
        }
        return out;
    }
    if(v.is_object()) { for(auto it = v.begin(); it != v.end(); ++it) out.push_back(it.key()); return out; }
    throw SimilarError("TypeError: not iterable");
}
inline void dedupe(std::vector<std::string> &v) {
    std::vector<std::string> out;
    std::set<std::string> seen;
    for(auto &x : v) if(seen.insert(x).second) out.push_back(x);
    v = out;
}

inline void labels_of(const LObj &dec, const Ann &ann, std::vector<std::string> &labels, std::vector<std::string> &lessons) {
    std::string ticker = py_str(dec.req("ticker")), outcome = py_str(dec.req("outcome"));
    auto it = ann.find({dec.day->day, ticker});
    if(it != ann.end()) {
        for(auto &r : it->second) {
            std::string id = py_str(r.contains("id") ? r.at("id") : J(""));
            std::vector<std::string> acct;
            size_t a = 0;
            while(true) {
                size_t b = id.find('|', a);
                acct.push_back(id.substr(a, b == std::string::npos ? std::string::npos : b - a));
                if(b == std::string::npos) break;
                a = b + 1;
            }
            if(acct.size() == 3 && acct[1] != dec.str("account") && outcome == "taken") continue;     // another account's trade
            const J &learn = get(r, "learn");
            if(learn.is_boolean() && !learn.get<bool>()) continue;     // personal: not a lesson
            for(auto &x : items_of(get(r, "labels"))) labels.push_back(x);
            for(auto &x : items_of(get(r, "lessons"))) lessons.push_back(x);
        }
    }
    const LObj *t = outcome == "taken" ? dec.ref("trade") : nullptr;
    const LObj *lr = t ? t->ref("loss_review") : nullptr;
    if(lr) {
        const J *lc = lr->attr("likely_cause");
        if(lc) for(auto &c : items_of(*lc)) labels.push_back(label_of(c));
        const J *ls = lr->attr("lesson");
        if(ls && py_truthy(*ls)) lessons.push_back(py_str(*ls));
    }
    dedupe(labels);
    dedupe(lessons);
}

inline std::vector<Setup> day_setups(const LDay &day, const Ann &ann, const J &inputs) {
    std::vector<Setup> out;
    for(auto &op : day.objects) {
        const LObj &dec = *op;
        if(dec.cls != "Decision") continue;
        std::string outcome = py_str(dec.req("outcome"));
        if(outcome != "taken" && outcome != "refused" && outcome != "missed") continue;
        const LObj *snap = dec.ref("snapshot");
        std::string ticker = py_str(dec.req("ticker"));
        J facts = J::object();
        auto it = ann.find({day.day, ticker});
        if(it != ann.end()) for(auto &r : it->second) {
            const J &learn = get(r, "learn");
            if(learn.is_boolean() && !learn.get<bool>()) continue;     // learn false: neither lessons nor facts
            const J &fc = get(r, "facts");
            if(fc.is_object()) for(auto f = fc.begin(); f != fc.end(); ++f) facts[f.key()] = f.value();
        }
        int m = decision_minute(dec, snap);
        Outcome oc = outcome_of(dec);
        Setup s;
        labels_of(dec, ann, s.labels, s.lessons);
        s.features = features_of(dec, snap, day.root, inputs, facts);
        for(const char *k : {"tiny_staff", "tiny_lab"}) {        // employees.similar_labels
            const J &v = get(s.features, k);
            if(v.is_boolean() && v.get<bool>()) s.labels.push_back(k);
        }
        dedupe(s.labels);
        s.day = day.day; s.ticker = ticker; s.time = hhmm(m); s.minute = m;
        s.account = dec.str("account");
        s.outcome = outcome;
        s.result_pct = oc.pct; s.pnl = oc.pnl; s.result_text = oc.words;
        s.narrative = dec.narrative;
        s.event_id = py_str(dec.req("event_id"));
        out.push_back(std::move(s));
    }
    return out;
}

// ------------------------------------------------------------------------------------------------ distance
inline bool cat_equal(const J &q, const J &c) { return py_eq(q, c); }
inline double term(const Feature &ft, const J &q, const J &c) {
    std::string kind = ft.kind;
    if(kind == "cat") return cat_equal(q, c) ? 0.0 : 1.0;
    if(kind == "age") {
        if(q.is_null() || c.is_null()) return q.is_null() && c.is_null() ? 0.0 : 1.0;
        return reg::py_min(TERM_CAP, std::fabs(std::log1p(reg::to_float(q, "age")) - std::log1p(reg::to_float(c, "age"))) / ft.scale);
    }
    double qv, cv;
    if(std::string(ft.name) == "news_rating") { qv = news_order(q); cv = news_order(c); }
    else {
        if(kind == "log" && (!py_truthy(q) || !py_truthy(c))) return MISSING_TERM;
        qv = reg::to_float(q, ft.name); cv = reg::to_float(c, ft.name);
    }
    if(kind == "log") {
        if(qv == 0 || cv == 0 || qv <= 0 || cv <= 0) return MISSING_TERM;
        return reg::py_min(TERM_CAP, std::fabs(std::log(qv) - std::log(cv)) / ft.scale);
    }
    return reg::py_min(TERM_CAP, std::fabs(qv - cv) / ft.scale);
}
// (distance, features shared): the weighted root mean square of the terms over the query's features
inline std::pair<double, int> distance(const J &q, const J &c) {
    double n = 0.0, d = 0.0;
    int shared = 0;
    for(auto &ft : FEATURES()) {
        if(!q.contains(ft.name)) continue;
        double t;
        if(c.contains(ft.name)) { t = term(ft, q.at(ft.name), c.at(ft.name)); shared++; }
        else t = MISSING_TERM;
        n += ft.weight * t * t;
        d += ft.weight;
    }
    return {d ? std::sqrt(n / d) : 0.0, shared};
}

// ------------------------------------------------------------------------------------------------ the library
inline bool stat_of(const std::string &p, long long &size, long long &mtime) {
    struct stat st;
    if(::stat(p.c_str(), &st) != 0) return false;
    size = (long long)st.st_size;
    mtime = (long long)st.st_mtim.tv_sec;
    return true;
}

using SetupList = std::vector<std::shared_ptr<Setup>>;
struct DayGot { bool has = false; std::string day; SetupList setups; };

// The past setups of a window of days (loaded once per day; past exports never change). cache_dir (the trader hook:
// $OSAvar/osa_similar/setups): each day's setups as a small JSON file keyed by its export's name, size and mtime.
class Library {
public:
    std::string exports, annotations, history, cache_dir;
    Ann ann;

    Library(const std::string &exports_ = "", const std::string &annotations_ = "", const std::string &history_ = "", const std::string &cache_dir_ = "") {
        std::string root = data_root();
        exports = !exports_.empty() ? exports_ : (fs::path(root) / "db" / "learning" / "export").string();
        annotations = !annotations_.empty() ? annotations_ : (fs::path(root) / "journal" / "losses" / "annotations.jsonl").string();
        history = !history_.empty() ? history_ : (fs::path(root) / "screeners" / "sip" / "reports" / "archive" / "history").string();
        cache_dir = cache_dir_;
        ann = load_annotations(annotations);
        long long sz, mt;
        ann_sig_ = stat_of(annotations, sz, mt) ? std::to_string(sz) + ":" + std::to_string(mt) : "-";
    }

    std::string signature(const std::string &p) const {
        long long sz, mt;
        if(!stat_of(p, sz, mt)) throw SimilarError("FileNotFoundError: " + p);
        return fs::path(p).filename().string() + ":" + std::to_string(sz) + ":" + std::to_string(mt) + ":" + ann_sig_;
    }

    // the day is in memory or in a current cache file (no export to parse)
    bool cached(const std::string &d) {
        {
            std::lock_guard<std::mutex> g(mu_);
            if(days_.count(d)) return true;
        }
        std::string p = export_path(exports, d);
        if(p.empty()) return true;
        if(cache_dir.empty()) return false;
        std::string text;
        if(!read_file((fs::path(cache_dir) / (d + ".json")).string(), text)) return false;
        J doc;
        if(!reg::loads(text, doc) || !doc.is_object()) return false;
        try { return get(doc, "sig").is_string() && get(doc, "sig").get<std::string>() == signature(p); } catch(const std::exception &) { return false; }
    }

    DayGot day(const std::string &d) {
        {
            std::lock_guard<std::mutex> g(mu_);
            auto it = days_.find(d);
            if(it != days_.end()) return it->second;
        }
        std::string p = export_path(exports, d);
        DayGot got;
        if(!p.empty()) {
            if(!from_cache(d, p, got)) got = from_export(d, p);
        }
        std::lock_guard<std::mutex> g(mu_);
        days_[d] = got;
        return got;
    }

private:
    std::string ann_sig_;
    std::mutex mu_;
    std::map<std::string, DayGot> days_;

    DayGot from_export(const std::string &d, const std::string &p) {
        auto ld = load_day(p);
        DayGot got;
        got.has = true;
        got.day = !ld->day.empty() ? ld->day : d;
        for(auto &s : day_setups(*ld, ann, *load_inputs(history, d))) got.setups.push_back(std::make_shared<Setup>(std::move(s)));
        if(!cache_dir.empty()) {
            try {
                std::error_code ec;
                fs::create_directories(cache_dir, ec);
                std::ostringstream tid;
                tid << std::this_thread::get_id();
                fs::path tmp = fs::path(cache_dir) / ("." + d + ".json." + std::to_string(::getpid()) + "." + tid.str() + ".tmp");
                J doc = J::object();
                doc["sig"] = signature(p);
                doc["day"] = got.day;
                J arr = J::array();
                for(auto &s : got.setups) arr.push_back(setup_json(*s));
                doc["setups"] = arr;
                std::string text = dumps_compact(doc);
                {
                    std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
                    if(!f) throw SimilarError("OSError");
                    f << text;
                    if(!f) throw SimilarError("OSError");
                }
                fs::rename(tmp, fs::path(cache_dir) / (d + ".json"), ec);
            } catch(const std::exception &) { /* OSError: no cache */ }
        }
        return got;
    }

    bool from_cache(const std::string &d, const std::string &p, DayGot &got) {
        if(cache_dir.empty()) return false;
        try {
            std::string text;
            if(!read_file((fs::path(cache_dir) / (d + ".json")).string(), text)) return false;
            J doc;
            if(!reg::loads(text, doc) || !doc.is_object()) return false;
            if(!(get(doc, "sig").is_string() && get(doc, "sig").get<std::string>() == signature(p))) return false;
            if(!doc.contains("day") || !doc.contains("setups") || !doc.at("setups").is_array()) return false;
            DayGot g;
            g.has = true;
            g.day = py_str(doc.at("day"));
            for(auto &x : doc.at("setups")) g.setups.push_back(std::make_shared<Setup>(setup_from(x)));
            got = g;
            return true;
        } catch(const std::exception &) { return false; }
    }
};

// The ticker's decision at or before HH:MM on that day (the last one; a taken decision wins within its minute)
inline std::shared_ptr<Setup> query_from_db(Library &lib, const std::string &day, const std::string &ticker, int minute) {
    DayGot g = lib.day(day);
    std::vector<std::shared_ptr<Setup>> mine;
    for(auto &s : g.setups) if(s->ticker == ticker && s->minute <= minute) mine.push_back(s);
    if(mine.empty()) return nullptr;
    int last = -1;
    for(auto &s : mine) last = std::max(last, s->minute);
    std::shared_ptr<Setup> pick_last;
    for(auto &s : mine) if(s->minute == last) { if(s->outcome == "taken") return s; pick_last = s; }
    return pick_last;
}

// ------------------------------------------------------------------------------------------------ the search
struct Result {
    Setup query;
    std::vector<Setup> nearest;
    int searched = 0;
    std::vector<std::string> days, not_available;
    std::string summary, key;
};

inline std::string rate(const std::vector<const Setup *> &group, const std::string &what, const std::string &unit) {
    std::vector<double> vals;
    for(auto *s : group) if(s->result_pct) vals.push_back(*s->result_pct);
    if(vals.empty()) return what + " " + std::to_string(group.size()) + ": no result recorded";
    long long wins = 0;
    for(double v : vals) if(v > 0) wins++;
    double avg = py_sum(vals) / double(vals.size());
    return what + " " + std::to_string(group.size()) + ": win rate " + std::to_string(wins) + "/" + std::to_string(vals.size()) + " (" +
           pyfmt("%.0f", 100.0 * double(wins) / double(vals.size())) + "%), avg " + pyfmt("%+.1f", avg) + "% " + unit;
}
inline std::vector<std::pair<std::string, int>> top_labels(const std::vector<Setup> &nearest) {
    std::vector<std::pair<std::string, int>> c;
    for(auto &s : nearest) for(auto &lb : s.labels) {
        auto it = std::find_if(c.begin(), c.end(), [&](const std::pair<std::string, int> &p) { return p.first == lb; });
        if(it == c.end()) c.emplace_back(lb, 1); else it->second++;
    }
    std::stable_sort(c.begin(), c.end(), [](const std::pair<std::string, int> &a, const std::pair<std::string, int> &b) { return a.second > b.second; });
    if(c.size() > 3) c.resize(3);
    return c;
}
// ONE line: n similar, then taken trades (their P&L %) and refused / missed setups (the move afterwards) apart, each
// with its win rate and average, then the top labels
inline std::string summarize(const Setup &query, const std::vector<Setup> &nearest, int searched, const std::string &label = "") {
    const J &sj = get(query.features, "session");
    std::string sess = py_truthy(sj) ? py_str(sj) : "";
    std::string what = std::to_string(nearest.size()) + " similar" + (!label.empty() ? " labelled " + label : "");
    std::vector<const Setup *> taken, other;
    for(auto &s : nearest) (s.outcome == "taken" ? taken : other).push_back(&s);
    std::vector<std::string> tops;
    for(auto &lc : top_labels(nearest)) {
        std::vector<std::string> who;
        for(auto &s : nearest) {
            if(who.size() >= 2) break;
            if(std::find(s.labels.begin(), s.labels.end(), lc.first) != s.labels.end()) who.push_back(s.short_());
        }
        std::string w;
        for(size_t i = 0; i < who.size(); i++) w += (i ? ", " : "") + who[i];
        tops.push_back(lc.first + " x" + std::to_string(lc.second) + " (" + w + ")");
    }
    std::string where = !sess.empty() ? sess + ", " : "";
    std::string t;
    for(size_t i = 0; i < tops.size(); i++) t += (i ? "; " : "") + tops[i];
    return what + " (" + where + std::to_string(searched) + " past setups searched): " + rate(taken, "taken", "P&L") + "; " +
           rate(other, "refused/missed", "afterwards") + "; top labels: " + (tops.empty() ? "none" : t);
}
// the line's substance without prices or ages: changes only when n, a win count or the top labels change
// similar.win_counts: (wins, with a result) over every nearest setup that has one (taken and refused / missed together)
inline std::pair<long long, long long> win_counts(const std::vector<Setup> &nearest) {
    long long w = 0, n = 0;
    for(auto &x : nearest) if(x.result_pct) { n++; if(*x.result_pct > 0) w++; }
    return {w, n};
}

// similar.gate (similar_setups 'gate', 11/24): ("skip" | "half" | "boost" | "none", the reason); too few results: "none"
inline std::pair<std::string, std::string> gate(const std::vector<Setup> &nearest, long long min_n, double skip_rate, double half_rate, double boost_rate = 0.0) {
    auto wn = win_counts(nearest);
    auto f0 = [](double v) { char b[64]; std::snprintf(b, sizeof b, "%.0f", v); return std::string(b); };
    if(wn.second < min_n) return {"none", "similar setups: " + std::to_string(wn.second) + " with a result (< " + std::to_string(min_n) + ")"};
    double rate = double(wn.first) / double(wn.second);
    std::string what = "similar setups: " + std::to_string(wn.first) + "/" + std::to_string(wn.second) + " won (" + f0(100.0 * rate) + "%)";
    if(rate <= skip_rate) return {"skip", what + " <= " + f0(100.0 * skip_rate) + "% (similar_skip_win_rate)"};
    if(rate <= half_rate) return {"half", what + " <= " + f0(100.0 * half_rate) + "% (similar_half_win_rate): size x 0.5"};
    if(boost_rate > 0 && rate >= boost_rate) return {"boost", what + " >= " + f0(100.0 * boost_rate) + "% (similar_boost_win_rate)"};
    return {"none", what};
}

inline std::string summary_key(const std::vector<Setup> &nearest) {
    long long tw = 0, tn = 0, ow = 0, on = 0;
    for(auto &s : nearest) {
        if(!s.result_pct) continue;
        if(s.outcome == "taken") { tn++; if(*s.result_pct > 0) tw++; }
        else { on++; if(*s.result_pct > 0) ow++; }
    }
    std::string labels;
    auto tops = top_labels(nearest);
    for(size_t i = 0; i < tops.size(); i++) labels += (i ? "," : "") + tops[i].first;
    return std::to_string(nearest.size()) + "|" + std::to_string(tw) + "/" + std::to_string(tn) + "|" + std::to_string(ow) + "/" + std::to_string(on) + "|" + labels;
}

// The k nearest setups in the `days` calendar days before the query's day (and, include_same_day, the query day
// before its minute: no look-ahead). The query's own ticker on its own day is the same event: left out. A query with
// a session only compares setups of that session. per_event: one setup per (day, ticker), its nearest decision.
inline Result search(Library &lib, const Setup &query, int k = 8, int days = 5, const std::string &label = "", bool include_same_day = false,
                     bool per_event = true) {
    std::vector<std::string> window = days_back(query.day, days);
    if(!include_same_day) window.pop_back();
    std::vector<std::shared_ptr<Setup>> cands;
    std::vector<std::string> read_days;
    bool qsess = query.features.contains("session");
    for(auto &d : window) {
        DayGot g = lib.day(d);
        if(!g.has) continue;
        read_days.push_back(d);
        for(auto &s : g.setups) {
            if(s->day == query.day && (s->ticker == query.ticker || s->minute >= query.minute)) continue;
            if(!label.empty() && std::find(s->labels.begin(), s->labels.end(), label) == s->labels.end()) continue;
            if(qsess && !py_eq(get(s->features, "session"), query.features.at("session"))) continue;
            cands.push_back(s);
        }
    }
    for(auto &s : cands) { auto dd = distance(query.features, s->features); s->distance = dd.first; s->shared = dd.second; }
    auto by_near = [](const std::shared_ptr<Setup> &a, const std::shared_ptr<Setup> &b) {
        if(a->distance != b->distance) return a->distance < b->distance;
        if(a->day != b->day) return a->day < b->day;
        return a->minute < b->minute;
    };
    std::stable_sort(cands.begin(), cands.end(), by_near);
    std::vector<std::shared_ptr<Setup>> kept;
    int events;
    if(per_event) {                 // one per event: its taken decision (the real result), else its nearest
        std::vector<std::pair<std::string, std::string>> order;
        std::map<std::pair<std::string, std::string>, std::shared_ptr<Setup>> best;
        for(auto &s : cands) {
            auto key = std::make_pair(s->day, s->ticker);
            auto it = best.find(key);
            if(it == best.end()) { order.push_back(key); best[key] = s; continue; }
            auto &b = it->second;
            if(s->outcome == "taken" && s->result_pct && !(b->outcome == "taken" && b->result_pct)) b = s;
        }
        for(auto &key : order) kept.push_back(best[key]);
        std::stable_sort(kept.begin(), kept.end(), by_near);
        events = (int)kept.size();
    } else {
        kept = cands;
        events = (int)cands.size();
    }
    if(!label.empty() && query.features.empty())
        std::stable_sort(kept.begin(), kept.end(), [](const std::shared_ptr<Setup> &a, const std::shared_ptr<Setup> &b) {
            if(a->day != b->day) return a->day > b->day;
            return a->minute > b->minute;
        });
    Result r;
    r.query = query;
    for(size_t i = 0; i < kept.size() && (int)i < std::max(0, k); i++) r.nearest.push_back(*kept[i]);
    r.searched = events;
    r.days = read_days;
    r.not_available.push_back(NOT_AVAILABLE);
    for(auto &ft : FEATURES()) if(!query.features.contains(ft.name)) r.not_available.push_back(ft.name);
    r.summary = summarize(query, r.nearest, events, label);
    r.key = summary_key(r.nearest);
    return r;
}

inline std::string fmt_value(const J &v) {
    if(v.is_number_float()) {
        double x = v.get<double>();
        if(std::isnan(x)) return "nan";
        if(std::isinf(x)) return x > 0 ? "inf" : "-inf";
        return pyfmt(std::fabs(x) < 1e5 ? "%.4g" : "%.3g", x);
    }
    if(v.is_null()) return "None";
    if(v.is_string() && v.get<std::string>().empty()) return "''";
    return py_str(v);
}
inline std::string features_text(const J &f) {
    std::string o;
    bool first = true;
    for(auto it = f.begin(); it != f.end(); ++it) { o += (first ? "" : ", ") + it.key() + "=" + fmt_value(it.value()); first = false; }
    return o;
}
inline std::string join(const std::vector<std::string> &v, const std::string &sep) {
    std::string o;
    for(size_t i = 0; i < v.size(); i++) o += (i ? sep : "") + v[i];
    return o;
}
inline std::string format_result(const Result &r) {
    const Setup &q = r.query;
    std::vector<std::string> lines;
    lines.push_back("query: " + q.ticker + " " + q.day + " " + q.time + " (" + (q.outcome.empty() ? "flags" : q.outcome) + "): " + features_text(q.features));
    lines.push_back("days read: " + (r.days.empty() ? std::string("none") : join(r.days, ", ")) + "; not available: " + join(r.not_available, ", "));
    lines.push_back("");
    int i = 0;
    for(auto &s : r.nearest) {
        i++;
        char b[16];
        std::snprintf(b, sizeof b, "%2d", i);
        lines.push_back(std::string(b) + ". d=" + pyfmt("%.2f", s.distance) + " (" + std::to_string(s.shared) + " shared) " + s.ticker + " " + s.day + " " + s.time + " " +
                        s.account + " " + s.outcome + ": " + s.result_text);
        lines.push_back("    " + s.narrative);
        lines.push_back("    features: " + features_text(s.features));
        if(!s.labels.empty() || !s.lessons.empty())
            lines.push_back("    labels: " + (s.labels.empty() ? std::string("-") : join(s.labels, ", ")) + "; lessons: " + (s.lessons.empty() ? std::string("-") : join(s.lessons, " | ")));
    }
    lines.push_back("");
    lines.push_back(r.summary);
    return join(lines, "\n");
}

// ------------------------------------------------------------------------------------------------ the trader hook
// now: the trader's naive US Eastern ISO time (YYYY-MM-DDTHH:MM:SS...)
inline int now_minute(const std::string &now) { return std::stoi(now.substr(11, 2)) * 60 + std::stoi(now.substr(14, 2)); }

// A SIP list row (the trader's pick) -> query features. % vs VWAP, SPY vs VWAP and the intraday RSI are not on the
// row: left out (similar.row_features).
inline J row_features(const J &row, const std::string &session, const J &last, const std::string &now) {
    J f = J::object();
    if(!session.empty()) f["session"] = session;
    // price = last or _num(Intraday_Last) or _num(Close): a truthy last (NaN too) is the price
    Opt price;
    if(py_truthy(last) && (last.is_number() || last.is_boolean())) price = reg::to_float(last, "price");
    else {
        Opt a = num_(get(row, "Intraday_Last"));
        if(a && *a != 0.0) price = a;
        else { Opt c = num_(get(row, "Close")); if(c && *c != 0.0) price = c; }
    }
    bool price_truthy = price && *price != 0.0;          // NaN is truthy
    if(price_truthy && *price > 0) f["price"] = *price;
    for(auto nc : std::vector<std::pair<const char *, const char *>>{{"day_change_pct", "Change"}, {"toxicity", "Toxicity"}}) {
        const J &v = get(row, nc.second);
        std::string s = row.is_object() && row.contains(nc.second) ? py_str(v) : "";
        while(!s.empty() && s.back() == '%') s.pop_back();
        Opt x = num_(J(s));
        if(x) f[nc.first] = *x;
    }
    Opt hi = num_(get(row, "Session_High"));
    if(price_truthy && hi && *hi != 0.0 && *hi > 0) f["from_high_pct"] = 100.0 * (*price - *hi) / *hi;
    const J &mcj = get(row, "Market_Cap");
    bool absent = mcj.is_null() || (mcj.is_string() && mcj.get<std::string>().empty());
    if(!absent) { Opt mc = cap_number(py_str(mcj)); if(mc && *mc != 0.0) f["market_cap"] = *mc; }
    const J &nr = get(row, "News_Rating");
    f["news_rating"] = py_truthy(nr) ? py_str(nr) : std::string();
    const J &ht = get(row, "News_Hot_Time");
    std::string t = py_truthy(ht) ? py_str(ht) : "";
    J age;
    if(!now.empty() && t.size() >= 5 && std::isdigit((unsigned char)t[0]) && std::isdigit((unsigned char)t[1]) && t[2] == ':' &&
       std::isdigit((unsigned char)t[3]) && std::isdigit((unsigned char)t[4])) {
        int a = now_minute(now) - (std::stoi(t.substr(0, 2)) * 60 + std::stoi(t.substr(3, 2)));
        if(a >= 0) age = a;
    }
    f["news_age_min"] = age;
    employee_features(f, get(row, "Employees"), get(row, "Sector"), get(row, "Industry"));
    return f;
}

// Cache files of days before the window (and stray tmp files older than an hour) go: the cache is temporary
inline void prune_cache(const std::string &cache_dir, const std::string &oldest) {
    std::error_code ec;
    if(cache_dir.empty() || !fs::is_directory(cache_dir, ec)) return;
    double nowt = (double)std::time(nullptr);
    std::vector<fs::path> files;
    for(auto it = fs::directory_iterator(cache_dir, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) files.push_back(it->path());
    for(auto &p : files) {
        std::string n = p.filename().string();
        if(n.size() > 0 && n[0] == '.' && n.size() >= 4 && n.compare(n.size() - 4, 4, ".tmp") == 0) {
            long long sz, mt;
            if(stat_of(p.string(), sz, mt) && nowt - (double)mt > 3600) fs::remove(p, ec);
        } else if(p.extension() == ".json") {
            try {
                if(day_number(p.stem().string()) < day_number(oldest)) fs::remove(p, ec);
            } catch(const std::exception &) { /* not a day's file */ }
        }
    }
}

inline bool &BACKGROUND() { static bool *b = new bool(true); return *b; }     // the day loading runs in a thread (tests: false)
inline double WARM_WAIT = 1.5;

// The day loads still running in their detached threads. A process must not return from main (exit() runs the static
// destructors and unloads libraries) while one runs: 12/09/2026 04:01 and 04:02 the SIP trader's cycle ended during the
// first cold load of the day and the load thread read freed memory (SIGSEGV). drain() waits for them; never destroyed.
struct Inflight {
    std::mutex mu;
    std::condition_variable cv;
    int n = 0;
};
inline Inflight &INFLIGHT() { static Inflight *f = new Inflight; return *f; }
// wait up to timeout seconds for every background day load to finish; true when none is left running
inline bool drain(double timeout = 60.0) {
    Inflight &f = INFLIGHT();
    std::unique_lock<std::mutex> g(f.mu);
    return f.cv.wait_for(g, std::chrono::duration<double>(timeout), [&] { return f.n == 0; });
}          // seconds: the one wait per process, only when every day is cached

struct Box {
    std::mutex mu;
    std::condition_variable cv;
    bool ready = false, warm = false;
    std::shared_ptr<Library> lib;
};

// similar_setups 'log': one plain-words line per entry decision for the trader's ledger. prime(day), early in the
// trader's cycle, starts a background thread that loads the past days (the setup cache, else the exports); until it
// is done result() returns none. When every day of the window was already cached (warm), the first result() of the
// process may wait once, at most WARM_WAIT seconds; a cold load is never waited for. Each day's load fills its own box,
// so an old thread at a day rollover cannot mark the new day ready. Never throws, never changes a decision.
class TraderHook {
public:
    int days, k;
    TraderHook(const std::string &exports, const std::string &annotations, const std::string &history, const std::string &cache_dir, int days_ = 5, int k_ = 8)
        : days(days_), k(k_), exports_(exports), annotations_(annotations), history_(history), cache_dir_(cache_dir), box_(std::make_shared<Box>()) {}

    void prime(const std::string &day) {
        try {
            if(day_ == day) return;
            auto box = std::make_shared<Box>();
            auto lib = std::make_shared<Library>(exports_, annotations_, history_, cache_dir_);
            std::vector<std::string> past = days_back(day, days);
            past.pop_back();
            bool warm = true;
            for(auto &d : past) if(!lib->cached(d)) { warm = false; break; }
            box->warm = warm;
            day_ = day;
            box_ = box;                         // the old day's box serves no one from here on
            if(!BACKGROUND()) { load(day, box, lib, days); return; }
            {
                std::lock_guard<std::mutex> g(INFLIGHT().mu);
                INFLIGHT().n++;
            }
            try {
                std::thread(&TraderHook::load_counted, day, box, lib, days).detach();
            } catch(...) {
                { std::lock_guard<std::mutex> g(INFLIGHT().mu); INFLIGHT().n--; }
                INFLIGHT().cv.notify_all();
                throw;
            }
        } catch(const std::exception &) { return; }
    }
    void start(const std::string &day) { prime(day); }

    bool wait(double timeout = 10.0) {
        auto box = box_;
        std::unique_lock<std::mutex> g(box->mu);
        return box->cv.wait_for(g, std::chrono::duration<double>(timeout), [&] { return box->ready; });
    }

    // the Result, or none while loading
    std::optional<Result> result(const std::string &ticker, const J &row, const std::string &session, const J &last, const std::string &now) {
        try {
            prime(now.substr(0, 10));
            auto box = box_;
            std::shared_ptr<Library> lib;
            {
                std::unique_lock<std::mutex> g(box->mu);
                if(!box->ready && box->warm && !waited_) {
                    waited_ = true;             // once per process, a warm cache only
                    box->cv.wait_for(g, std::chrono::duration<double>(WARM_WAIT), [&] { return box->ready; });
                }
                if(!box->ready || !box->lib) return std::nullopt;
                lib = box->lib;
            }
            Setup q;
            q.day = now.substr(0, 10); q.ticker = ticker; q.time = now.substr(11, 5); q.minute = now_minute(now);
            q.outcome = "query";
            q.features = row_features(row, session, last, now);
            std::lock_guard<std::mutex> sg(search_mu_);
            return search(*lib, q, k, days, "", false);
        } catch(const std::exception &) { return std::nullopt; }
    }
    std::optional<std::string> line(const std::string &ticker, const J &row, const std::string &session, const J &last, const std::string &now) {
        auto r = result(ticker, row, session, last, now);
        if(!r) return std::nullopt;
        return r->summary;
    }

private:
    std::string exports_, annotations_, history_, cache_dir_, day_;
    std::shared_ptr<Box> box_;
    bool waited_ = false;
    std::mutex search_mu_;

    static void load(std::string day, std::shared_ptr<Box> box, std::shared_ptr<Library> lib, int days) {
        std::shared_ptr<Library> got;
        try {
            std::vector<std::string> past = days_back(day, days);
            past.pop_back();
            for(auto &d : past) lib->day(d);
            prune_cache(lib->cache_dir, past.empty() ? day : past.front());
            got = lib;
        } catch(...) { got = nullptr; }
        {
            std::lock_guard<std::mutex> g(box->mu);
            box->lib = got;
            box->ready = true;
        }
        box->cv.notify_all();
    }
    static void load_counted(std::string day, std::shared_ptr<Box> box, std::shared_ptr<Library> lib, int days) {
        load(std::move(day), std::move(box), std::move(lib), days);
        { std::lock_guard<std::mutex> g(INFLIGHT().mu); INFLIGHT().n--; }
        INFLIGHT().cv.notify_all();
    }
};

// One hook per data root and window in a process (the trader keeps its loaded days). Never destroyed (a loading
// thread may still hold it at exit).
inline TraderHook &hook_for(const std::string &exports, const std::string &annotations, const std::string &history, const std::string &cache_dir, int days) {
    static std::mutex *mu = new std::mutex;
    static auto *hooks = new std::map<std::string, TraderHook *>;
    std::lock_guard<std::mutex> g(*mu);
    std::string key = annotations + "\n" + cache_dir + "\n" + std::to_string(days) + "\n" + exports + "\n" + history;
    auto it = hooks->find(key);
    if(it != hooks->end()) return *it->second;
    TraderHook *h = new TraderHook(exports, annotations, history, cache_dir, days);
    (*hooks)[key] = h;
    return *h;
}
// the trader's hook for a data root: exports, annotations and run inputs under it, the cache under $OSAvar (else
// <root>/var)/osa_similar/setups
inline TraderHook &trader_hook(const std::string &root, int days) {
    const char *v = std::getenv("OSAvar");
    fs::path var = (v && *v) ? fs::path(v) : fs::path(root) / "var";
    return hook_for((fs::path(root) / "db" / "learning" / "export").string(), (fs::path(root) / "journal" / "losses" / "annotations.jsonl").string(),
                    (fs::path(root) / "screeners" / "sip" / "reports" / "archive" / "history").string(), (var / "osa_similar" / "setups").string(), days);
}

// The trader's _similar_log: the 'similar' ledger line's data when the line's substance (n, the win counts, the top
// labels) changed for this ticker and decision, else none. seen: (ticker, decision) -> key, filled once per process
// from the day's ledger records.
struct Seen {
    bool loaded = false;
    std::map<std::pair<std::string, std::string>, std::string> keys;
};
inline std::optional<J> log_line(TraderHook &hook, Seen &seen, const J &ledger_records, const std::string &ticker, const J &row, const std::string &session,
                                 const J &last, const std::string &now, const std::string &decision) {
    auto r = hook.result(ticker, row, session, last, now);
    if(!r) return std::nullopt;
    if(!seen.loaded) {                  // once per process: the lines already in today's ledger
        if(ledger_records.is_array())
            for(auto &x : ledger_records)
                if(x.is_object() && get(x, "event").is_string() && get(x, "event").get<std::string>() == "similar")
                    seen.keys[{dumps_compact(get(x, "ticker")), dumps_compact(get(x, "decision"))}] = dumps_compact(get(x, "key"));
        seen.loaded = true;
    }
    auto k = std::make_pair(dumps_compact(J(ticker)), dumps_compact(J(decision)));
    std::string key = dumps_compact(J(r->key));
    auto it = seen.keys.find(k);
    if(it != seen.keys.end() && it->second == key) return std::nullopt;     // same n, win counts and labels: no new line
    seen.keys[k] = key;
    return J{{"ticker", ticker}, {"decision", decision}, {"key", r->key}, {"reason", r->summary}};
}

}  // namespace similar
}  // namespace otr

#endif
