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

// mtf_feed.h: the bars the trader's grid and higher-timeframe reads are built from: the day's 1 minute bar cache, the
// prior days' 1 minute bars (cached per day under var/osa_sip/cache/mtf), the daily + 60 minute bars (cached per day
// under var/osa_sip/cache/htf), each fetched through one Alpaca bars call (BarsMany) when the cache has none. Plus
// mtf_matrix.for_ticker (the grid of a symbol now, memoized per minute) and today_bars.
//
// The C++ production version of mtf_matrix.for_ticker / prior_m1 / today_bars / _prior_days and htf_context.fetch
// (python/osa_sip/osa_sip; the Python files stay the development versions and the reference; tests:
// python/osa_sip/tests/test_trader_mtf_feed_cpp.py).

#ifndef OSA_TRADER_MTF_FEED_H
#define OSA_TRADER_MTF_FEED_H

#include <sys/stat.h>

#include <chrono>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <functional>
#include <map>
#include <regex>

#include "bar_cache.h"
#include "htf.h"
#include "mtf.h"
#include "pyjson.h"

namespace otr {
namespace mtf_feed {

namespace fs = std::filesystem;

inline const int PRIOR_DAYS = 3;
inline const double FETCH_TIMEOUT = 6, TODAY_TTL_SEC = 1800;

// osa_news.bars.alpaca_bars_many(symbols, start, end, feed='sip', timeout=, timeframe=, adjustment=): {symbol: [bars]}.
// start / end: Python's datetime.isoformat() of what the Python code passes (an ET offset or naive); end '' = None.
struct BarsQuery {
    std::vector<std::string> symbols;
    std::string start, end, timeframe = "1Min", adjustment;
    double timeout = FETCH_TIMEOUT;
};
using BarsMany = std::function<J(const BarsQuery &)>;

// the wall clock (naive ET seconds and date text); a test sets its own
inline std::function<double()> &wall_et() {
    static std::function<double()> f = [] {
        double utc = std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
        return entry_discipline::utc_to_et(utc);
    };
    return f;
}
inline std::function<double()> &wall_utc() {
    static std::function<double()> f = [] { return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count(); };
    return f;
}

inline std::string et_offset_iso(long long day, int hour) {
    // datetime(y, m, d, hour, tzinfo=ZoneInfo('America/New_York')).isoformat()
    double naive = double(day) * 86400.0 + hour * 3600.0;
    double utc = naive + 5 * 3600.0;            // EST, else EDT (00:00 and 04:00 are never in a DST gap)
    if(std::fabs(entry_discipline::utc_to_et(utc) - naive) > 0.5) utc = naive + 4 * 3600.0;
    long long off = (long long)std::llround(naive - utc);       // -18000 or -14400
    char b[64];
    std::snprintf(b, sizeof b, "%sT%02d:00:00-%02lld:%02lld", civil_date(day).c_str(), hour, (-off) / 3600, ((-off) % 3600) / 60);
    return b;
}

// _prior_days: the n weekdays before day, oldest first
inline std::vector<std::string> prior_days(const std::string &day, int n = PRIOR_DAYS) {
    long long d = mtf::day_of(entry_discipline::naive_et(day + "T00:00:00"));
    std::vector<std::string> out;
    while((int)out.size() < n) {
        d -= 1;
        long long wd = ((d % 7) + 7 + 3) % 7;      // 1970-01-01 was a Thursday (weekday 3)
        if(wd < 5) out.push_back(civil_date(d));
    }
    std::sort(out.begin(), out.end());
    return out;
}

inline bool write_atomic(const fs::path &f, const std::string &text, const std::string &tmp_name) {
    std::error_code ec;
    fs::create_directories(f.parent_path(), ec);
    fs::path tmp = f.parent_path() / tmp_name;
    {
        std::ofstream o(tmp);
        if(!o) return false;
        o << text;
        if(!o) return false;
    }
    fs::rename(tmp, f, ec);
    return !ec;
}

// prior_m1: the 1 minute bars of the PRIOR_DAYS weekdays before day (one request per symbol per day, cached)
inline J prior_m1(const std::string &symbol, const std::string &day, const std::string &data_dir, const BarsMany &bars) {
    fs::path f = fs::path(var_paths::sip_cache(data_dir)) / "mtf" / day / (symbol + ".json");
    try { return pyjson::read_json(f.string()); } catch(const pyjson::PyError &) {}
    auto days = prior_days(day);
    long long d0 = mtf::day_of(entry_discipline::naive_et(days[0] + "T00:00:00")), d1 = mtf::day_of(entry_discipline::naive_et(day + "T00:00:00"));
    if(!bars) throw RuleError("RuntimeError: no bars source");
    BarsQuery q;
    q.symbols = {symbol};
    q.start = et_offset_iso(d0, 4);
    q.end = et_offset_iso(d1, 0);
    J got = bars(q);
    J rows = py_truthy(get(got, symbol)) ? got.at(symbol) : J::array();
    write_atomic(f, dumps_compact(rows), f.filename().string() + ".tmp");
    return rows;
}

inline double mtime(const fs::path &f) {
    struct stat st;
    if(::stat(f.c_str(), &st) != 0) throw RuleError("OSError: stat");
    return double(st.st_mtim.tv_sec) + double(st.st_mtim.tv_nsec) * 1e-9;
}

// htf_context.fetch: {symbol: [daily bars, 60 minute bars]} (Alpaca records), cached per day
inline std::map<std::string, std::pair<J, J>> htf_fetch(std::vector<std::string> symbols, const std::string &day, const std::string &data_dir,
                                                        const BarsMany &bars) {
    std::sort(symbols.begin(), symbols.end());
    symbols.erase(std::unique(symbols.begin(), symbols.end()), symbols.end());
    fs::path root = fs::path(var_paths::sip_cache(data_dir)) / "htf" / day;
    std::map<std::string, std::pair<J, J>> out;
    std::vector<std::string> need;
    std::string today = civil_date(mtf::day_of(wall_et()()));
    for(const auto &s : symbols) {
        fs::path f = root / (s + ".json");
        try {
            if(day >= today && wall_utc()() - mtime(f) > TODAY_TTL_SEC) throw RuleError("stale");
            J doc = pyjson::read_json(f.string());
            if(!doc.is_object() || !doc.contains("daily") || !doc.contains("m60")) throw RuleError("KeyError");
            out[s] = {doc.at("daily"), doc.at("m60")};
        } catch(const std::exception &) {
            need.push_back(s);
        }
    }
    if(!need.empty()) {
        if(!bars) throw RuleError("RuntimeError: no bars source");
        long long d0 = mtf::day_of(entry_discipline::naive_et(day + "T00:00:00"));
        auto naive = [](long long d) { return civil_date(d) + "T00:00:00"; };
        BarsQuery qd;
        qd.symbols = need; qd.start = naive(d0 - 430); qd.end = naive(d0 + 1); qd.timeframe = "1Day"; qd.adjustment = "split"; qd.timeout = 60;
        J daily = bars(qd);
        BarsQuery qh = qd;
        qh.start = naive(d0 - 95); qh.timeframe = "1Hour";
        J m60 = bars(qh);
        for(const auto &s : need) {
            J dl = py_truthy(get(daily, s)) ? daily.at(s) : J::array(), hl = py_truthy(get(m60, s)) ? m60.at(s) : J::array();
            out[s] = {dl, hl};
            std::error_code ec;
            fs::create_directories(root, ec);
            std::ofstream o(root / (s + ".json"));
            if(o) o << dumps_compact(J{{"daily", dl}, {"m60", hl}});
        }
    }
    return out;
}

// Alpaca records -> the rows mtf::from_rows reads (htf_context._frame: a duplicate time keeps the first)
inline J alpaca_rows(const J &bars, bool keep_first) {
    J rows = J::array();
    std::map<double, size_t> at;
    if(bars.is_array())
        for(const auto &b : bars) {
            double t = htf::utc_secs(py_str(get(b, "t")));
            J v = keep_first ? get(b, "v") : (py_truthy(get(b, "v")) ? b.at("v") : J(0));
            J r = J::array({get(b, "t"), get(b, "o"), get(b, "h"), get(b, "l"), get(b, "c"), v});
            auto it = at.find(t);
            if(it != at.end()) { if(!keep_first) rows[it->second] = r; continue; }
            at[t] = rows.size();
            rows.push_back(r);
        }
    return rows;
}

inline std::string utc_iso(double utc) {
    long long d = (long long)std::floor(utc / 86400.0);
    double sod = utc - double(d) * 86400.0;
    long long us = std::llround(sod * 1e6);
    char b[64];
    std::snprintf(b, sizeof b, "%sT%02lld:%02lld:%02lld.%06lld+00:00", civil_date(d).c_str(), us / 3600000000LL, us / 60000000LL % 60, us / 1000000LL % 60, us % 1000000LL);
    return b;
}

// str(error) of a RuleError 'TypeName: message' (the name is Python's type(error).__name__)
inline std::string py_str_error(const std::exception &e) {
    static const std::regex re(R"(^[A-Za-z_][A-Za-z0-9_.]*(Error|Exception|Warning|Interrupt|Exit): ([\s\S]*)$)");
    std::string w = e.what();
    std::smatch m;
    return std::regex_match(w, m, re) ? m[2].str() : w;
}

inline bool is_live(double now_et) { return std::fabs(wall_et()() - now_et) < 600; }

inline std::map<std::string, J> &memo() { static std::map<std::string, J> m; return m; }

// for_ticker: the grid of symbol at now (naive ET text) from the bar cache (refreshed when stale and live), the prior
// days' bars and the 60 minute bars; memoized per symbol per minute; never raises (na on failure)
inline J for_ticker(const std::string &symbol, const std::string &now, const std::string &data_dir, const BarsMany &bars, bool refresh = true,
                    bar_cache::Fetch cache_fetch = nullptr) {
    double t = entry_discipline::naive_et(now);
    std::string sym = pyjson::py_upper(symbol), minute = mtf::fmt_t(t);
    std::string key = sym + "|" + minute + "|" + data_dir;
    auto &M = memo();
    auto hit = M.find(key);
    if(hit != M.end()) return hit->second;
    auto t0 = std::chrono::steady_clock::now();
    std::string day = civil_date(mtf::day_of(t));
    std::vector<std::string> errors;
    J rows = J::array();
    try {
        rows = bar_cache::read(data_dir, day, sym);
        int hm = mtf::minute_of_day(t);
        Opt last = bar_cache::last_et(rows);
        if(refresh && is_live(t) && hm >= 240 && hm < 1200 && (!last || t - *last > bar_cache::MAX_AGE_SEC)) {
            if(!cache_fetch && bars)
                cache_fetch = [bars](const std::vector<std::string> &syms, double begin_utc) {
                    BarsQuery q;
                    q.symbols = syms;
                    q.start = utc_iso(begin_utc);
                    q.timeout = FETCH_TIMEOUT;
                    return bars(q);
                };
            bar_cache::refresh(data_dir, {sym}, now, cache_fetch);
            rows = bar_cache::read(data_dir, day, sym);
        }
    } catch(const std::exception &e) {
        rows = J::array();
        errors.push_back("1m: " + py_str_error(e));
    }
    J prior = J::array();
    try { prior = prior_m1(sym, day, data_dir, bars); } catch(const std::exception &e) { prior = J::array(); errors.push_back("prior: " + py_str_error(e)); }
    J dly, m60;
    bool have_htf = false;
    try {
        auto pair = htf_fetch({sym}, day, data_dir, bars).at(sym);
        dly = alpaca_rows(pair.first, true);
        m60 = alpaca_rows(pair.second, true);
        have_htf = true;
    } catch(const std::exception &e) { errors.push_back("60m: " + py_str_error(e)); }
    J out;
    try {
        J all = J::array();
        for(const auto &r : prior) all.push_back(r);
        for(const auto &r : rows) all.push_back(r);
        mtf::TB m1 = mtf::from_rows(alpaca_rows(all, false));
        mtf::TB h = have_htf ? mtf::from_rows(m60) : mtf::TB(), d = have_htf ? mtf::from_rows(dly) : mtf::TB();
        out = mtf::matrix(m1, h, t, true, have_htf ? &d : nullptr);
    } catch(const std::exception &e) {
        out = mtf::na(std::string(e.what()));
    }
    if(!errors.empty()) {
        std::string s;
        for(size_t i = 0; i < errors.size(); i++) s += (i ? "; " : "") + errors[i];
        out["err"] = news_gate::cp_slice(s, 0, 200);
    }
    out["ms"] = (long long)(1000 * std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count());
    if(M.size() > 2000) M.clear();
    M[key] = out;
    return out;
}

// today_bars: today's cached 1 minute bars closed by now (no network); empty when none
inline mtf::TB today_bars(const std::string &data_dir, const std::string &symbol, const std::string &now) {
    try {
        double t = entry_discipline::naive_et(now);
        mtf::TB m1 = mtf::from_rows(alpaca_rows(bar_cache::read(data_dir, civil_date(mtf::day_of(t)), pyjson::py_upper(symbol)), false));
        return m1.where([&](size_t i) { return m1.t[i] + 60 <= t; });
    } catch(const std::exception &) {
        return mtf::TB();
    }
}

}  // namespace mtf_feed
}  // namespace otr

#endif
