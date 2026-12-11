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

// bar_cache.h: the shared 1-minute bar cache ($OSA_DATA/var/osa_sip/cache/bars1m/<day>/<SYMBOL>.json, Alpaca SIP
// bars [{t, o, h, l, c, v, vw}]): read, merge-write, refresh (one batched fetch from the earliest missing minute),
// the trader's frames (frame: today's minute bars when fresh; frame5: resampled to 5 minutes on the provider's
// grid), prune. Plus the moved-tree paths (var_paths.py) and the provider's to_frame / session_resample.
//
// The C++ production version of python/osa_sip/osa_sip/bar_cache.py, var_paths.py and the frame helpers of
// python/get_market_data/alpaca/provider.py (the Python files stay the development versions and the reference;
// tests: python/osa_sip/tests/test_trader_bar_cache_cpp.py). The fetch is passed in (the Alpaca client is the
// trader's market data I/O). Frames are naive US Eastern (mtf::TB).

#ifndef OSA_TRADER_BAR_CACHE_H
#define OSA_TRADER_BAR_CACHE_H

#include <unistd.h>

#include <cstdlib>

#include <filesystem>
#include <fstream>
#include <functional>
#include <map>
#include <set>
#include <vector>

#include "htf.h"
#include "mtf.h"
#include "pyjson.h"
#include "trader_py.h"

namespace otr {

namespace var_paths {
namespace fs = std::filesystem;
inline std::string pick(const fs::path &nw, const fs::path &old) {
    std::error_code ec;
    if(fs::exists(nw, ec)) return nw.string();
    if(fs::exists(old, ec)) return old.string();
    return nw.string();
}
inline std::string tree(const std::string &name, const std::string &root) {
    static const std::map<std::string, std::pair<std::string, std::string>> TREES = {
        {"sip_cache", {"var/osa_sip/cache", "proc/osa_sip/cache"}}, {"sip_night", {"var/osa_sip/night", "proc/osa_sip/night"}},
        {"finviz_gainers", {"var/osa_sip/finviz_gainers", "proc/osa_sip/finviz_gainers"}},
        {"fam_fundamentals", {"var/osa_fam/fundamentals", "proc/osa_fam/fundamentals"}},
        {"market_data", {"var/stock_market_data", "proc/stock_market_data"}}, {"internal", {"var/internal", "proc/internal"}},
        {"tam", {"var/osa_tam", "proc/osa_tam"}}, {"pattern_studies", {"var/osa_pattern_studies", "proc/osa_patterns"}},
        {"compare", {"var/compare", "proc/compare"}}};
    auto it = TREES.find(name);
    if(it == TREES.end()) throw RuleError("KeyError: " + name);
    return pick(fs::path(root) / it->second.first, fs::path(root) / it->second.second);
}
inline std::string sip_cache(const std::string &root) { return tree("sip_cache", root); }
inline std::string sip_night(const std::string &root) { return tree("sip_night", root); }
}  // namespace var_paths

namespace provider {

// to_frame(rows, interval, prepost): Alpaca bars as the intraday frame (seconds precision, 04:00-20:00 with prepost,
// 9:30-16:00 without), duplicates keep the last, sorted; naive US Eastern
inline mtf::TB to_frame(const J &rows, bool prepost = true) {
    std::map<double, std::array<double, 5>> m;
    // pd.to_datetime(list, utc=True) infers one format from the first time: a time in another form (with or without
    // the fraction of a second) is a ValueError, as in Python
    auto form = [](const std::string &t) { return t.find('.') != std::string::npos; };
    if(rows.is_array() && !rows.empty()) {
        bool f0 = form(py_str(get(rows[0], "t")));
        for(const auto &r : rows)
            if(form(py_str(get(r, "t"))) != f0) throw RuleError("ValueError: time data doesn't match the inferred format");
    }
    if(rows.is_array())
        for(const auto &r : rows) {
            double utc = std::floor(htf::utc_secs(py_str(get(r, "t"))));
            double et = entry_discipline::utc_to_et(utc);
            int mins = mtf::minute_of_day(et);
            int lo = prepost ? 240 : 570, hi = prepost ? 1200 : 960;
            if(mins < lo || mins >= hi) continue;
            auto f = [&](const char *k) { return fnum(get(r, k), k); };
            const J &v = get(r, "v");
            double vol = py_truthy(v) ? (v.is_number_integer() ? double(v.get<long long>()) : std::trunc(fnum(v, "v"))) : 0.0;
            m[et] = {f("o"), f("h"), f("l"), f("c"), vol};
        }
    mtf::TB b;
    for(auto &kv : m) b.push(kv.first, kv.second[0], kv.second[1], kv.second[2], kv.second[3], kv.second[4]);
    return b;
}

// session_resample: bars of minutes on Yahoo's grid (before 9:30 and from 16:00 on the clock hour, 9:30-16:00 from 9:30)
inline mtf::TB session_resample(const mtf::TB &df, int minutes) {
    mtf::TB out;
    if(df.empty()) return out;
    std::map<double, std::array<double, 5>> bins;
    std::map<double, bool> have_o;
    const int segs[3][3] = {{0, 570, 0}, {570, 960, 570}, {960, 1440, 960}};
    for(auto &sg : segs) {
        for(size_t i = 0; i < df.size(); i++) {
            int m = mtf::minute_of_day(df.t[i]);
            if(m < sg[0] || m >= sg[1]) continue;
            double day = double(mtf::day_of(df.t[i])) * 86400.0;
            int offs = (m - sg[2]) / minutes * minutes + sg[2];
            double start = day + offs * 60.0;
            auto it = bins.find(start);
            if(it == bins.end()) {
                bins[start] = {df.o[i], df.h[i], df.l[i], df.c[i], df.v[i] == df.v[i] ? df.v[i] : 0.0};
                have_o[start] = df.o[i] == df.o[i];
                continue;
            }
            auto &b = it->second;
            if(!have_o[start] && df.o[i] == df.o[i]) { b[0] = df.o[i]; have_o[start] = true; }
            if(df.h[i] == df.h[i] && (b[1] != b[1] || df.h[i] > b[1])) b[1] = df.h[i];
            if(df.l[i] == df.l[i] && (b[2] != b[2] || df.l[i] < b[2])) b[2] = df.l[i];
            if(df.c[i] == df.c[i]) b[3] = df.c[i];
            if(df.v[i] == df.v[i]) b[4] += df.v[i];
        }
    }
    for(auto &kv : bins) out.push(kv.first, kv.second[0], kv.second[1], kv.second[2], kv.second[3], std::trunc(kv.second[4]));
    return out;
}

}  // namespace provider

namespace bar_cache {

namespace fs = std::filesystem;

inline const int KEEP_DAYS = 3;          // the days a frame read spans
// the day folders kept on disk (12/07/2026, SIP review: 3 days was too few to replay gates and exits; about 11 MB a day)
inline const int PRUNE_KEEP_DAYS = 30;
inline const double FRESH_SEC = 70, MAX_AGE_SEC = 150;

inline std::string root(const std::string &data_dir) { return (fs::path(var_paths::sip_cache(data_dir)) / "bars1m").string(); }
inline std::string path_of(const std::string &data_dir, const std::string &day, const std::string &symbol) {
    return (fs::path(root(data_dir)) / day.substr(0, 10) / (pyjson::py_upper(symbol) + ".json")).string();
}

// OSA_BAR_CACHE_FALLBACK (replays and tests only, never set by the runs; bar_cache.py fallback_root): a folder of the
// same shape (<YYYY-MM-DD>/<SYMBOL>.json) read for a day the cache has no folder for. The cache stays the first source;
// writes always go to the cache.
inline std::string fallback_root() { const char *v = std::getenv("OSA_BAR_CACHE_FALLBACK"); return v && *v ? v : ""; }
inline std::string read_path(const std::string &data_dir, const std::string &day, const std::string &symbol) {
    std::string p = path_of(data_dir, day, symbol), fb = fallback_root();
    std::error_code ec;
    if(!fb.empty() && !fs::is_directory(fs::path(p).parent_path(), ec))
        return (fs::path(fb) / day.substr(0, 10) / (pyjson::py_upper(symbol) + ".json")).string();
    return p;
}
// the cached day folders, plus the fallback's days the cache does not have (sorted)
inline std::vector<std::string> days_of(const std::string &data_dir) {
    std::set<std::string> days;
    std::error_code ec;
    for(const std::string &r : {root(data_dir), fallback_root()}) {
        if(r.empty() || !fs::is_directory(r, ec)) continue;
        for(const auto &e : fs::directory_iterator(r, ec)) if(e.is_directory()) days.insert(e.path().filename().string());
    }
    return std::vector<std::string>(days.begin(), days.end());
}

inline J read(const std::string &data_dir, const std::string &day, const std::string &symbol, bool cache_only = false) {
    try {
        J rows = pyjson::read_json(cache_only ? path_of(data_dir, day, symbol) : read_path(data_dir, day, symbol));
        return rows.is_array() ? rows : J::array();
    } catch(const pyjson::PyError &) {
        return J::array();
    }
}

// Merge the bars into the day's file by their timestamp (a newer copy of a minute wins); the bar count
inline long long put(const std::string &data_dir, const std::string &day, const std::string &symbol, const J &bars) {
    if(!py_truthy(bars)) return 0;
    try {
        std::map<std::string, J> merged;
        for(const auto &r : read(data_dir, day, symbol, true)) {
            if(!r.is_object()) throw RuleError("AttributeError: get");
            const J &t = get(r, "t");
            if(py_truthy(t)) merged[py_str(t)] = r;
        }
        for(const auto &b : bars) {
            const J &t = get(b, "t");
            if(!py_truthy(t)) continue;
            J row = J::object();
            for(const char *k : {"t", "o", "h", "l", "c", "v", "vw"}) row[k] = get(b, k);
            merged[py_str(t)] = row;
        }
        J rows = J::array();
        for(auto &kv : merged) rows.push_back(kv.second);
        std::string path = path_of(data_dir, day, symbol);
        fs::create_directories(fs::path(path).parent_path());
        std::string tmp = (fs::path(path).parent_path() / ("." + fs::path(path).filename().string() + "." + std::to_string(::getpid()) + ".tmp")).string();
        {
            std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
            f << dumps_compact(rows);
        }
        fs::rename(tmp, path);
        return (long long)rows.size();
    } catch(const std::exception &) {
        return 0;
    }
}

inline long long put_many(const std::string &data_dir, const std::string &day, const J &bars) {
    long long n = 0;
    if(bars.is_object()) for(auto it = bars.begin(); it != bars.end(); ++it) if(put(data_dir, day, it.key(), it.value())) n++;
    return n;
}

// the last cached bar's time, US Eastern naive seconds (none without bars)
inline Opt last_et(const J &rows) {
    if(!py_truthy(rows)) return Opt();
    return entry_discipline::utc_to_et(htf::utc_secs(py_str(rows.back().at("t"))));
}

using Fetch = std::function<J(const std::vector<std::string> &, double start_utc)>;

// Bring each symbol's day file up to now (now: naive US Eastern text); {'asked', 'written'}; never raises
inline J refresh(const std::string &data_dir, const std::vector<std::string> &symbols, const std::string &now, Fetch fetch) {
    try {
        double t = entry_discipline::naive_et(now);
        std::string day = civil_date(mtf::day_of(t));
        double session_start = double(mtf::day_of(t)) * 86400.0 + 4 * 3600;
        std::set<std::string> syms;
        for(const auto &x : symbols) if(!x.empty()) syms.insert(pyjson::py_upper(x));
        std::vector<std::string> due;
        std::vector<double> starts;
        for(const auto &s : syms) {
            Opt last = last_et(read(data_dir, day, s));
            if(last && t - *last < FRESH_SEC) continue;
            due.push_back(s);
            starts.push_back(last ? *last : session_start);
        }
        if(due.empty()) return J{{"asked", J::array()}, {"written", 0}};
        double start = *std::min_element(starts.begin(), starts.end());
        J got = fetch(due, flatten_price::et_to_utc(start));
        J asked = J::array();
        for(auto &d : due) asked.push_back(d);
        return J{{"asked", asked}, {"written", put_many(data_dir, day, py_truthy(got) ? got : J::object())}};
    } catch(const std::exception &e) {
        return J{{"asked", J::array()}, {"written", 0}, {"error", e.what()}};
    }
}

// Today's cached minute bars as a frame, or none (no bars, or the last one opened more than max_age ago)
inline std::optional<mtf::TB> frame(const std::string &data_dir, const std::string &symbol, const std::string &now, double max_age = MAX_AGE_SEC) {
    try {
        double t = entry_discipline::naive_et(now);
        J rows = read(data_dir, civil_date(mtf::day_of(t)), symbol);
        Opt last = last_et(rows);
        if(!last || t - *last > max_age) return std::nullopt;
        mtf::TB df = provider::to_frame(rows, true);
        if(df.empty()) return std::nullopt;
        return df;
    } catch(const std::exception &) {
        return std::nullopt;
    }
}

// The cached minute bars resampled to 5 minutes (the earlier cached days too); none unless today's are fresh and at
// least min_days days are cached
inline std::optional<mtf::TB> frame5(const std::string &data_dir, const std::string &symbol, const std::string &now,
                                     double max_age = MAX_AGE_SEC, int min_days = 2) {
    try {
        if(!frame(data_dir, symbol, now, max_age)) return std::nullopt;
        double t = entry_discipline::naive_et(now);
        std::string today = civil_date(mtf::day_of(t));
        if(!fs::is_directory(root(data_dir)) && fallback_root().empty())
            fs::directory_iterator probe(root(data_dir));        // no cache folder: an error, as Python's iterdir()
        std::vector<std::string> days;
        for(const auto &n : days_of(data_dir)) if(n <= today) days.push_back(n);
        J rows = J::array();
        std::set<std::string> dset;
        for(size_t i = days.size() > (size_t)KEEP_DAYS ? days.size() - KEEP_DAYS : 0; i < days.size(); i++)
            for(const auto &r : read(data_dir, days[i], symbol)) { rows.push_back(r); dset.insert(py_str(r.at("t")).substr(0, 10)); }
        if((int)dset.size() < min_days) return std::nullopt;
        mtf::TB df = provider::session_resample(provider::to_frame(rows, true), 5);
        if(df.empty()) return std::nullopt;
        return df;
    } catch(const std::exception &) {
        return std::nullopt;
    }
}

// Remove the day folders beyond the newest keep (PRUNE_KEEP_DAYS)
inline std::vector<std::string> prune(const std::string &data_dir, int keep = PRUNE_KEEP_DAYS) {
    std::vector<std::string> gone, days;
    std::error_code ec;
    for(const auto &e : fs::directory_iterator(root(data_dir), ec)) if(e.is_directory()) days.push_back(e.path().filename().string());
    std::sort(days.begin(), days.end());
    if((int)days.size() > keep)
        for(size_t i = 0; i + keep < days.size(); i++) { fs::remove_all(fs::path(root(data_dir)) / days[i], ec); gone.push_back(days[i]); }
    return gone;
}

inline J tb_json(const mtf::TB &b) {
    J o = J::array();
    for(size_t i = 0; i < b.size(); i++) o.push_back(J::array({secs_iso(b.t[i]), b.o[i], b.h[i], b.l[i], b.c[i], b.v[i]}));
    return o;
}

}  // namespace bar_cache
}  // namespace otr

#endif
