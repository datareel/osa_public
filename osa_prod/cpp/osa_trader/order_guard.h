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

// order_guard.h: broker-layer order safety (the order-rate cap and the position-count check before any BUY), and
// the broker's per-symbol trade permission cache (tradable).
//
// The C++ production versions of python/osa_sip/osa_sip/broker/order_guard.py and tradable.py (the Python files stay
// the development versions and the reference; tests: python/osa_sip/tests/test_trader_order_guard_cpp.py). The
// order-rate counter (<mode>/order_rate.json under order_rate.json.lock) and the tradability cache
// (<mode>/tradable/tradable_<day>.json) are the same files in the same format, so the Python and the C++ processes
// share them (one counter for every process of a mode, as before). The broker calls (positions, open orders, the
// instrument lookup) are the caller's: they come in as values or as a callback.

#ifndef OSA_TRADER_ORDER_GUARD_H
#define OSA_TRADER_ORDER_GUARD_H

#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>

#include <ctime>
#include <filesystem>
#include <fstream>
#include <functional>
#include <map>
#include <regex>
#include <set>
#include <sstream>

#include "pandas_lite.h"
#include "trader_py.h"

namespace otr {
namespace order_guard {

namespace fs = std::filesystem;

inline long long ival(const J &s, const char *k) {
    J v = attr_or(s, k, J(0));
    return py_truthy(v) ? (long long)fnum(v, k) : 0;
}
// The tighter of two caps, where 0 means off
inline long long positive_min(long long a, long long b) { return (a && b) ? std::min(a, b) : (a ? a : b); }

// (per 60 s, per 10 min) for this mode; 0 is off
inline std::pair<long long, long long> caps(const J &s, const std::string &mode) {
    if(mode == "virtual") return {ival(s, "virtual_order_cap_per_min"), ival(s, "virtual_order_cap_per_10min")};
    long long per_min = ival(s, "order_cap_per_min"), per_10 = ival(s, "order_cap_per_10min");
    if(mode == "live") {
        per_min = positive_min(per_min, ival(s, "live_order_cap_per_min"));
        per_10 = positive_min(per_10, ival(s, "live_order_cap_per_10min"));
    }
    return {per_min, per_10};
}

// The hard cap of distinct tickers held or with a working buy at the broker; 0 is off
inline long long position_cap(const J &s, const std::string &mode) {
    long long base = ival(s, "max_broker_positions");
    if(mode == "live") base = positive_min(base, ival(s, "live_max_broker_positions"));
    if(!base) return 0;
    long long slots = ival(s, "max_open_positions");
    if(py_truthy(attr_or(s, "dynamic_positions", J(false)))) slots = std::max(slots, ival(s, "position_slots_max"));
    long long books = slots + ival(s, "news_slots");
    if(py_truthy(attr_or(s, "news_book", J(false)))) books += ival(s, "news_max_open_positions");
    return std::max(base, books);
}

// The mode's rolling submit counter, shared by every process (order_rate.json + its lock file)
class OrderRate {
public:
    OrderRate(const std::string &folder, const J &settings, const std::string &mode,
              std::function<double()> clock = nullptr)
        : folder_(folder), mode_(mode), clock_(std::move(clock)) {
        auto c = caps(settings, mode);
        per_min_ = c.first;
        per_10min_ = c.second;
    }
    // {min: n, 10min: n}
    J counts() {
        double now = epoch();
        Lock l(folder_);
        auto rows = read(now);
        J o = J::object();
        o["min"] = count(rows, now, 60);
        o["10min"] = count(rows, now, 600);
        return o;
    }
    // Take n slots for a request of this kind: '' when admitted (and counted), else why refused (nothing counted)
    std::string admit(const std::string &kind, long long n = 1, bool reducing = false) {
        if(!(per_min_ || per_10min_) || n <= 0) return "";
        double now = epoch();
        Lock l(folder_);
        auto rows = read(now);
        const std::pair<int, long long> windows[] = {{60, per_min_}, {600, per_10min_}};
        for(auto &w : windows) {
            if(!w.second) continue;
            long long used = count(rows, now, w.first);
            long long limit = reducing ? w.second * 2 : w.second;
            if(used + n > limit) {
                std::string span = w.first == 60 ? "60 s" : "10 min";
                return "order-rate cap: " + std::to_string(used) + " orders in the last " + span + ", " + kind + " of " +
                       std::to_string(n) + " more would pass the " + mode_ + " cap of " + std::to_string(w.second) +
                       " per " + span + (reducing ? " (twice the cap for exits, cancels and stop / target moves)" : "");
            }
        }
        for(long long i = 0; i < n; i++) rows.push_back({now, kind});
        write(rows);
        return "";
    }

private:
    struct Lock {
        int fd = -1;
        explicit Lock(const std::string &folder) {
            fs::create_directories(folder);
            fd = ::open((fs::path(folder) / "order_rate.json.lock").c_str(), O_RDWR | O_CREAT | O_APPEND, 0644);
            if(fd >= 0) ::flock(fd, LOCK_EX);
        }
        ~Lock() { if(fd >= 0) { ::flock(fd, LOCK_UN); ::close(fd); } }
    };
    double epoch() const {
        if(clock_) return clock_();
        struct timespec ts;
        clock_gettime(CLOCK_REALTIME, &ts);
        return double(ts.tv_sec) + ts.tv_nsec / 1e9;
    }
    static long long count(const std::vector<std::pair<double, std::string>> &rows, double now, int sec) {
        long long n = 0;
        for(auto &r : rows) if(r.first > now - sec) n++;
        return n;
    }
    std::vector<std::pair<double, std::string>> read(double now) const {
        std::vector<std::pair<double, std::string>> rows;
        std::ifstream f(fs::path(folder_) / "order_rate.json");
        if(!f) return rows;
        std::stringstream ss;
        ss << f.rdbuf();
        J doc;
        if(!reg::loads(ss.str(), doc) || !doc.is_object()) return rows;
        const J &times = get(doc, "times");
        if(!times.is_array()) return {};
        try {
            for(const auto &x : times) {
                if(!x.is_array() || x.size() != 2) return {};
                double t = reg::to_float(x[0], "time");
                rows.push_back({t, py_str(x[1])});
            }
        } catch(const std::exception &) {
            return {};
        }
        std::vector<std::pair<double, std::string>> keep;
        for(auto &r : rows) if(now - 600 < r.first && r.first <= now + 1) keep.push_back(r);
        return keep;
    }
    void write(const std::vector<std::pair<double, std::string>> &rows) const {
        J times = J::array();
        for(auto &r : rows) times.push_back(J::array({py_round(r.first, 3), r.second}));
        J doc = {{"times", times}};
        fs::path tmp = fs::path(folder_) / (".order_rate.json." + std::to_string(::getpid()) + ".tmp");
        {
            std::ofstream o(tmp);
            o << dumps_compact(doc);
        }
        fs::rename(tmp, fs::path(folder_) / "order_rate.json");
    }
    std::string folder_, mode_;
    long long per_min_ = 0, per_10min_ = 0;
    std::function<double()> clock_;
};

// One open entry a ticker: why n more entry buys of this ticker are refused, or ''
inline std::string entry_buys_refusal(const J &s, const std::string &ticker, long long n, const J &ledger_open) {
    long long per_ticker = ival(s, "max_entry_buys_per_ticker");
    if(!per_ticker) return "";
    long long have = 0;
    for(const auto &o : ledger_open) {
        if(py_str(get(o, "ticker")) != ticker) continue;
        std::string side = upper(py_truthy(get(o, "side")) ? py_str(get(o, "side")) : "BUY");
        std::string purpose = o.contains("purpose") ? py_str(o["purpose"]) : "entry";
        if(side == "BUY" && purpose == "entry") have++;
    }
    if(have + n > per_ticker)
        return ticker + ": " + std::to_string(have) + " working entry buys already, " + std::to_string(n) +
               " more would pass max_entry_buys_per_ticker " + std::to_string(per_ticker) + " (one open entry a ticker)";
    return "";
}

// Before a BUY submit: (why refused or '', runaway). buys: [[ticker, n], ...] in request order; held: the broker's
// tickers with a position > 0 (null: positions unavailable, refused); working: the broker's tickers with a working BUY
inline std::pair<std::string, bool> check_buys(const J &s, const std::string &mode, const J &buys, const J &ledger_open,
                                               const J &held_in, const std::vector<std::string> &broker_working,
                                               bool per_ticker = true, const std::string &positions_error = "") {
    if(!buys.is_array() || buys.empty()) return {"", false};
    if(per_ticker)
        for(const auto &b : buys) {
            std::string why = entry_buys_refusal(s, py_str(b[0]), (long long)fnum(b[1], "n"), ledger_open);
            if(!why.empty()) return {why, false};
        }
    long long cap = position_cap(s, mode);
    if(!cap) return {"", false};
    if(!positions_error.empty()) return {"broker positions unavailable (" + positions_error + "): buy not sent", false};
    std::set<std::string> held;
    if(held_in.is_object())
        for(auto it = held_in.begin(); it != held_in.end(); ++it) {
            Opt q = num(*it);
            if(py_truthy(*it) && q && *q > 0) held.insert(it.key());
        }
    std::set<std::string> working(broker_working.begin(), broker_working.end());
    for(const auto &o : ledger_open) {
        std::string side = upper(py_truthy(get(o, "side")) ? py_str(get(o, "side")) : "BUY");
        if(py_truthy(get(o, "ticker")) && side == "BUY") working.insert(py_str(o["ticker"]));
    }
    if((long long)held.size() > cap) {
        std::string list;
        size_t k = 0;
        for(const auto &t : held) { if(k++ >= 12) break; list += (list.empty() ? "" : ", ") + t; }
        return {"runaway: the broker shows " + std::to_string(held.size()) + " positions, over the hard cap of " +
                    std::to_string(cap) + " (" + list + ")",
                true};
    }
    std::set<std::string> book = held;
    book.insert(working.begin(), working.end());
    std::vector<std::string> fresh;
    for(const auto &b : buys) { std::string t = py_str(b[0]); if(!book.count(t)) fresh.push_back(t); }
    if(!fresh.empty() && (long long)(book.size() + fresh.size()) > cap) {
        long long wnh = 0;
        for(const auto &t : working) if(!held.count(t)) wnh++;
        std::string list;
        for(size_t i = 0; i < fresh.size(); i++) list += (i ? ", " : "") + fresh[i];
        return {"position cap: " + std::to_string(held.size()) + " positions + " + std::to_string(wnh) +
                    " working buys at the broker, " + list + " would pass the hard cap of " + std::to_string(cap),
                false};
    }
    return {"", false};
}

}  // namespace order_guard

// ------------------------------------------------------------------ tradable.py
namespace tradable {

namespace fs = std::filesystem;

inline bool strict(const std::string &mode) { return mode.rfind("live", 0) == 0; }

inline std::string classify(const std::string &status_in) {
    std::string s = upper(strip(status_in));
    if(s == "OC") return "open";
    if(s == "CO" || s == "NT") return "blocked";
    return "unknown";
}

inline fs::path cache_file(const std::string &mode_dir, const std::string &day) {
    return fs::path(mode_dir) / "tradable" / ("tradable_" + day + ".json");
}

// (statuses, tries) of the day's cache; a missing or wrongly shaped file is an empty cache
inline void load(const std::string &mode_dir, const std::string &day, J &statuses, J &tries) {
    statuses = J::object();
    tries = J::object();
    std::ifstream f(cache_file(mode_dir, day));
    if(!f) return;
    std::stringstream ss;
    ss << f.rdbuf();
    J doc;
    if(!reg::loads(ss.str(), doc) || !doc.is_object()) return;
    const J &rs = py_truthy(get(doc, "status")) ? doc["status"] : J::object();
    const J &rt = py_truthy(get(doc, "tries")) ? doc["tries"] : J::object();
    if(rs.is_object())
        for(auto it = rs.begin(); it != rs.end(); ++it)
            if(it->is_string() && !strip(it->get<std::string>()).empty()) statuses[upper(it.key())] = upper(strip(it->get<std::string>()));
    if(rt.is_object())
        for(auto it = rt.begin(); it != rt.end(); ++it) {
            const J &v = *it;
            if(!v.is_array() || v.size() < 2) continue;
            double n;
            if(v[0].is_number()) n = v[0].get<double>();
            else continue;
            tries[upper(it.key())] = J::array({(long long)n, py_str(v[1])});
        }
}

inline void save(const std::string &mode_dir, const std::string &day, const J &known, const J &tries) {
    fs::path path = cache_file(mode_dir, day);
    J t = J::object();
    for(auto it = tries.begin(); it != tries.end(); ++it) t[it.key()] = *it;
    J doc = {{"status", known}, {"tries", t}};
    std::error_code ec;
    fs::create_directories(path.parent_path(), ec);
    fs::path tmp = path;
    tmp.replace_extension("." + std::to_string(::getpid()) + ".tmp");
    {
        std::ofstream o(tmp);
        o << reg::dumps(doc);
    }
    fs::rename(tmp, path, ec);
    if(ec) return;
    // drop the caches older than KEEP_DAYS (5) days
    int y, m, d;
    if(std::sscanf(day.c_str(), "%d-%d-%d", &y, &m, &d) != 3) return;
    std::tm tmv{};
    tmv.tm_year = y - 1900; tmv.tm_mon = m - 1; tmv.tm_mday = d - 5; tmv.tm_hour = 12;
    timegm(&tmv);
    char oldest[64];
    std::snprintf(oldest, sizeof oldest, "tradable_%04d-%02d-%02d.json", tmv.tm_year + 1900, tmv.tm_mon + 1, tmv.tm_mday);
    static const std::regex name(R"(^tradable_.{4}-.{2}-.{2}\.json$)");
    for(const auto &e : fs::directory_iterator(path.parent_path(), ec)) {
        std::string n = e.path().filename().string();
        if(std::regex_match(n, name) && n < oldest) fs::remove(e.path(), ec);
    }
}

inline const std::map<std::string, std::string> &BLOCKED() {
    static const std::map<std::string, std::string> m = {{"CO", "closing orders only"}, {"NT", "not tradable"}};
    return m;
}

// Tradability: one trader run's view (the day's cache, one lookup per ticker per run, retries after RETRY_MIN, at most
// MAX_TRIES a day). fn: the broker's tradability(symbols) (empty: the broker has no lookup, every status 'off').
// unavailable: tradable.Unavailable (every status unknown, no lookups).
class Tradability {
public:
    static constexpr int RETRY_MIN = 10, MAX_TRIES = 6;
    std::function<J(const J &)> fn;
    std::string mode, mode_dir, day, error;
    std::function<std::string()> clock;          // naive ET ISO
    J known = J::object(), tries = J::object();
    std::set<std::string> asked;
    bool fetch = true, unavailable = false;

    Tradability() = default;
    Tradability(std::function<J(const J &)> fn_, const std::string &mode_, const std::string &mode_dir_, const std::string &day_,
                std::function<std::string()> clock_)
        : fn(std::move(fn_)), mode(mode_), mode_dir(mode_dir_), day(day_), clock(std::move(clock_)) {
        if(enabled()) load(mode_dir, day, known, tries);
    }
    static Tradability make_unavailable(const std::string &why) {
        Tradability t;
        t.unavailable = true;
        t.error = why;
        t.fetch = false;
        return t;
    }
    void new_cycle() { if(unavailable) return; asked.clear(); error.clear(); fetch = true; }
    bool enabled() const { return unavailable || bool(fn); }

    // naive ISO 'YYYY-MM-DDTHH:MM:SS[.ffffff]' -> microseconds (a time line)
    static long long us_of(const std::string &iso) {
        int y = 0, mo = 0, d = 0, h = 0, mi = 0, se = 0;
        if(std::sscanf(iso.c_str(), "%d-%d-%d%*c%d:%d:%d", &y, &mo, &d, &h, &mi, &se) < 3) throw RuleError("ValueError: Invalid isoformat string: '" + iso + "'");
        long long us = 0;
        size_t dot = iso.find('.', 19 <= iso.size() ? 18 : iso.size());
        if(dot != std::string::npos) {
            std::string f = iso.substr(dot + 1, 6);
            while(f.size() < 6) f += '0';
            us = std::atoll(f.c_str());
        }
        y -= mo <= 2;
        long long era = (y >= 0 ? y : y - 399) / 400, yoe = y - era * 400;
        long long doy = (153 * (mo + (mo > 2 ? -3 : 9)) + 2) / 5 + d - 1, doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
        long long days = era * 146097 + doe - 719468;
        return ((days * 86400 + h * 3600 + mi * 60 + se) * 1000000LL) + us;
    }

    bool due(const std::string &t, const std::string &now) const {
        if(known.contains(t) || asked.count(t)) return false;
        if(!tries.contains(t)) return true;
        const J &v = tries.at(t);
        if((long long)fnum(v[0], "n") >= MAX_TRIES) return false;
        return us_of(now) - us_of(py_str(v[1])) >= (long long)RETRY_MIN * 60 * 1000000LL;
    }
    void prefetch(const std::vector<std::string> &tickers) {
        if(unavailable) return;
        try { prefetch_(tickers); }
        catch(const std::exception &e) { if(error.empty()) error = std::string("tradability prefetch failed: ") + e.what(); }
    }
    void prefetch_(const std::vector<std::string> &tickers) {
        if(!enabled() || !fetch) return;
        std::string now = clock();
        std::set<std::string> ask_set;
        for(auto &t : tickers) if(!t.empty()) { std::string u = upper(t); if(due(u, now)) ask_set.insert(u); }
        if(ask_set.empty()) return;
        J ask = J::array();
        for(auto &t : ask_set) { ask.push_back(t); asked.insert(t); }
        J got = J::object();
        try {
            J res = fn(ask);
            if(res.is_object())
                for(auto it = res.begin(); it != res.end(); ++it) if(py_truthy(*it)) got[upper(it.key())] = py_str(*it);
        } catch(const std::exception &e) {
            error = e.what();
            got = J::object();
        }
        for(auto it = got.begin(); it != got.end(); ++it) known[it.key()] = *it;
        for(auto &t : ask_set) {
            if(got.contains(t)) tries.erase(t);
            else {
                long long n = tries.contains(t) ? (long long)fnum(tries[t][0], "n") : 0;
                tries[t] = J::array({n + 1, now.substr(0, 19)});
            }
        }
        save(mode_dir, day, known, tries);
    }
    // (kind, status): 'open' / 'blocked' / 'unknown', or ('off', null)
    std::pair<std::string, J> status(const std::string &ticker) {
        if(unavailable) return {"unknown", J()};
        if(!enabled()) return {"off", J()};
        try {
            std::string t = upper(ticker);
            if(!known.contains(t)) prefetch({t});
            J s = known.contains(t) ? known[t] : J();
            return {classify(s.is_null() ? "" : py_str(s)), s};
        } catch(const std::exception &e) {
            if(error.empty()) error = std::string("tradability check failed: ") + e.what();
            return {"unknown", J()};
        }
    }
};

}  // namespace tradable
}  // namespace otr

#endif
