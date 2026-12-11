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

// nh_py.h: the Python behavior the news hot list worker depends on (python/osa_news/osa_news/*.py of osa_public, the
// development version and the reference).
//
//   times      aware datetimes as int64 microseconds since the epoch (Python's own resolution), so
//              total_seconds() and the comparisons are exact; iso() / parse_iso() as items.py; US Eastern through
//              the system time zone database (zoneinfo reads the same files)
//   JSON       json.load (ints stay ints, NaN, keys in file order) and json.dump with indent=1, the default
//              separators, sort_keys, ensure_ascii (reg_py.h / trader_py.h)
//   format     f-string specs (.1f, .0%, +.1%, ...) through printf (CPython's rounding)
//   files      the write-a-temporary-then-rename pattern of hot.py / check.py, append lines
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#ifndef OSA_NEWS_HOT_NH_PY_H
#define OSA_NEWS_HOT_NH_PY_H

#include <sys/stat.h>
#include <unistd.h>

#include <atomic>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <map>
#include <mutex>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include "pyjson.h"
#include "trader_py.h"

namespace nh {

using J = otr::J;
using Tus = long long;                  // an aware time: microseconds since the epoch (UTC)
using OptT = std::optional<Tus>;
namespace fs = std::filesystem;

struct PyErr : std::runtime_error {     // a Python exception: type and message ("<type>: <message>")
    std::string type;
    PyErr(std::string t, const std::string &m) : std::runtime_error(m), type(std::move(t)) {}
    std::string text() const { return type + ": " + what(); }
};

// ------------------------------------------------------------------ the clock (tests set a fake one)
inline std::atomic<long long> &fake_clock() { static std::atomic<long long> v{0}; return v; }
inline Tus now_us() {
    long long f = fake_clock().load();
    if(f) return f;
    return std::chrono::duration_cast<std::chrono::microseconds>(
               std::chrono::system_clock::now().time_since_epoch()).count();
}
inline double time_time() { return double(now_us()) / 1e6; }     // time.time()
inline double mono() {
    return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
}
inline Tus from_ts(double ts) {         // datetime.fromtimestamp(ts, utc): round half even to the microsecond
    // CPython splits off the fraction (modf) and rounds it half even to the microsecond
    double ip = std::floor(ts), frac = ts - ip;
    double fus = std::nearbyint(frac * 1e6);
    return (long long)ip * 1000000LL + (long long)fus;
}
inline double to_ts(Tus t) { return double(t) / 1e6; }            // dt.timestamp()
inline double secs(Tus a) { return double(a) / 1e6; }             // timedelta.total_seconds()

// ------------------------------------------------------------------ dates
inline long long days_from_civil(long long y, unsigned m, unsigned d) {
    y -= m <= 2;
    const long long era = (y >= 0 ? y : y - 399) / 400;
    const unsigned yoe = unsigned(y - era * 400);
    const unsigned doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
    const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    return era * 146097 + (long long)doe - 719468;
}
inline void civil_from_days(long long z, int &y, int &m, int &d) {
    z += 719468;
    const long long era = (z >= 0 ? z : z - 146096) / 146097;
    const unsigned doe = unsigned(z - era * 146097);
    const unsigned yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    const long long yy = (long long)yoe + era * 400;
    const unsigned doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    const unsigned mp = (5 * doy + 2) / 153;
    d = int(doy - (153 * mp + 2) / 5 + 1);
    m = int(mp < 10 ? mp + 3 : mp - 9);
    y = int(yy + (m <= 2));
}
inline std::string ymd(int y, int m, int d) {
    char b[32];
    std::snprintf(b, sizeof b, "%04d-%02d-%02d", y, m, d);
    return b;
}
// a 'YYYY-MM-DD' day as days since the epoch (date.fromisoformat); throws on anything else
inline long long day_num(const std::string &s) {
    int y, m, d;
    if(s.size() != 10 || std::sscanf(s.c_str(), "%4d-%2d-%2d", &y, &m, &d) != 3) throw PyErr("ValueError", "Invalid isoformat string: " + otr::pyjson::py_repr(s));
    return days_from_civil(y, unsigned(m), unsigned(d));
}
inline std::string day_str(long long n) { int y, m, d; civil_from_days(n, y, m, d); return ymd(y, m, d); }
inline int weekday_of_day(long long n) { return int(((n % 7) + 7 + 3) % 7); }   // Monday = 0 (1970-01-01 a Thursday)

// iso(): 'YYYY-MM-DDTHH:MM:SSZ' of the UTC time (seconds floored)
inline std::string iso(Tus t) {
    long long s = t >= 0 ? t / 1000000 : -((-t + 999999) / 1000000);
    long long dn = s >= 0 ? s / 86400 : -((-s + 86399) / 86400);
    long long rem = s - dn * 86400;
    int y, m, d;
    civil_from_days(dn, y, m, d);
    char b[40];
    std::snprintf(b, sizeof b, "%04d-%02d-%02dT%02d:%02d:%02dZ", y, m, d, int(rem / 3600), int(rem / 60 % 60), int(rem % 60));
    return b;
}

// items.parse_iso: datetime.fromisoformat(text.replace('Z', '+00:00')), naive = UTC; None when unreadable
inline OptT parse_iso(const std::string &raw) {
    if(raw.empty()) return std::nullopt;
    std::string s;
    for(char c : raw) { if(c == 'Z') s += "+00:00"; else s += c; }
    auto dig = [&](size_t p, size_t n, int &out) -> bool {
        if(p + n > s.size()) return false;
        int v = 0;
        for(size_t i = 0; i < n; i++) { char c = s[p + i]; if(c < '0' || c > '9') return false; v = v * 10 + (c - '0'); }
        out = v;
        return true;
    };
    int y, mo, d, H = 0, M = 0, S = 0, us = 0;
    size_t p = 0;
    if(!dig(0, 4, y)) return std::nullopt;
    p = 4;
    bool ext = p < s.size() && s[p] == '-';
    if(ext) { if(!dig(5, 2, mo) || s.size() < 10 || s[7] != '-' || !dig(8, 2, d)) return std::nullopt; p = 10; }
    else { if(!dig(4, 2, mo) || !dig(6, 2, d)) return std::nullopt; p = 8; }
    if(mo < 1 || mo > 12 || d < 1) return std::nullopt;
    static const int dim[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    int maxd = dim[mo - 1] + (mo == 2 && ((y % 4 == 0 && y % 100 != 0) || y % 400 == 0));
    if(d > maxd || y < 1) return std::nullopt;
    long long off = 0;
    if(p < s.size()) {
        p++;                                            // the separator (any one character)
        if(!dig(p, 2, H)) return std::nullopt;
        p += 2;
        if(p < s.size() && s[p] == ':') { if(!dig(p + 1, 2, M)) return std::nullopt; p += 3;
            if(p < s.size() && s[p] == ':') { if(!dig(p + 1, 2, S)) return std::nullopt; p += 3;
                if(p < s.size() && (s[p] == '.' || s[p] == ',')) {
                    size_t q = p + 1, n = 0;
                    std::string f;
                    while(q < s.size() && s[q] >= '0' && s[q] <= '9') { f += s[q]; q++; n++; }
                    if(n == 0) return std::nullopt;
                    while(f.size() < 6) f += '0';
                    us = std::atoi(f.substr(0, 6).c_str());
                    p = q;
                }
            }
        }
        if(H > 24 || M > 59 || S > 59) return std::nullopt;
        if(p < s.size()) {
            char sg = s[p];
            if(sg != '+' && sg != '-') return std::nullopt;
            int oh = 0, om = 0, os_ = 0;
            if(!dig(p + 1, 2, oh)) return std::nullopt;
            size_t q = p + 3;
            if(q < s.size() && s[q] == ':') { if(!dig(q + 1, 2, om)) return std::nullopt; q += 3;
                if(q < s.size() && s[q] == ':') { if(!dig(q + 1, 2, os_)) return std::nullopt; q += 3; } }
            else if(q < s.size()) { if(!dig(q, 2, om)) return std::nullopt; q += 2; }
            if(q != s.size()) return std::nullopt;
            off = (oh * 3600LL + om * 60 + os_) * (sg == '-' ? -1 : 1);
        }
        if(H == 24) { if(M || S || us) return std::nullopt; }
    }
    long long sec = days_from_civil(y, unsigned(mo), unsigned(d)) * 86400LL + H * 3600LL + M * 60LL + S - off;
    return sec * 1000000LL + us;
}
inline OptT parse_iso(const J &v) {
    if(v.is_null()) return std::nullopt;
    if(v.is_string()) return parse_iso(v.get<std::string>());
    return parse_iso(otr::py_str(v));
}

// ------------------------------------------------------------------ US Eastern (TZ=America/New_York, zoneinfo)
struct Et { int y, m, d, H, M, S, us, wday; long long dn; };      // wday Monday = 0
inline void set_eastern() { if(!std::getenv("TZ")) setenv("TZ", "America/New_York", 1); tzset(); }
// localtime_r: the process runs with TZ=America/New_York (main sets it when TZ is not set, as mgr_core's init_tz
// does for the managers, whose children inherit it), so local time is US Eastern for the ET helpers and for
// date.today() / date.fromtimestamp() alike
inline Et et(Tus t) {
    long long s = t >= 0 ? t / 1000000 : -((-t + 999999) / 1000000);
    int us = int(t - s * 1000000);
    std::tm tm{};
    time_t tt = time_t(s);
    localtime_r(&tt, &tm);
    Et e{tm.tm_year + 1900, tm.tm_mon + 1, tm.tm_mday, tm.tm_hour, tm.tm_min, tm.tm_sec, us, (tm.tm_wday + 6) % 7, 0};
    e.dn = days_from_civil(e.y, unsigned(e.m), unsigned(e.d));
    return e;
}
// the UTC time of a US Eastern wall time (fold 0: the first of two in the fall-back hour)
inline Tus et_to_utc(long long dn, int H, int M, int S, int us = 0) {
    long long wall = dn * 86400LL + H * 3600LL + M * 60LL + S;
    // try the two offsets US Eastern has (-4 h, -5 h); keep the one whose local time is this wall time, DST first
    for(long long off : {4LL * 3600, 5LL * 3600}) {
        Tus t = (wall + off) * 1000000LL + us;
        Et e = et(t);
        if(e.dn == dn && e.H == H && e.M == M && e.S == S) return t;
    }
    return (wall + 5LL * 3600) * 1000000LL + us;                 // a wall time in the spring gap: standard time
}
inline std::string et_day(Tus t) { Et e = et(t); return ymd(e.y, e.m, e.d); }
inline std::string et_hm(Tus t) { Et e = et(t); char b[8]; std::snprintf(b, sizeof b, "%02d:%02d", e.H, e.M); return b; }

// The process's local time zone (date.today(), date.fromtimestamp)
inline long long local_day_num(double ts) {
    time_t tt = time_t(std::floor(ts));
    std::tm tm{};
    localtime_r(&tt, &tm);
    return days_from_civil(tm.tm_year + 1900, unsigned(tm.tm_mon + 1), unsigned(tm.tm_mday));
}

// ------------------------------------------------------------------ JSON in Python's forms
inline J loads(const std::string &text) { return otr::pyjson::loads(text); }
// json.load of a file: throws PyErr OSError / ValueError
inline J load_file(const std::string &path) {
    std::string b;
    try { b = otr::pyjson::read_bytes(path); }
    catch(const std::exception &e) { throw PyErr("OSError", e.what()); }
    try { return otr::pyjson::loads(b); }
    catch(const std::exception &e) { throw PyErr("ValueError", e.what()); }
}
inline bool try_load(const std::string &path, J &out) {
    try { out = load_file(path); return true; } catch(const std::exception &) { return false; }
}
inline std::string dump_indent1(const J &v, bool sort = false) { std::string o; reg::dump_value(o, v, 0, sort); return o; }
inline std::string dumps(const J &v) { return otr::dumps_compact(v); }              // json.dumps(v)
inline std::string dumps_tight(const J &v) { return otr::dumps_tight(v); }
// json.dumps(v, sort_keys=True) (one line, default separators)
inline void dump_sorted(std::string &o, const J &v) {
    if(v.is_object()) {
        std::vector<std::pair<std::string, const J *>> items;
        for(auto it = v.begin(); it != v.end(); ++it) items.emplace_back(it.key(), &it.value());
        std::stable_sort(items.begin(), items.end(), [](const auto &a, const auto &b) { return a.first < b.first; });
        o += '{';
        bool first = true;
        for(auto &kv : items) { if(!first) o += ", "; first = false; reg::dump_string(o, kv.first); o += ": "; dump_sorted(o, *kv.second); }
        o += '}';
    } else if(v.is_array()) {
        o += '[';
        bool first = true;
        for(auto &x : v) { if(!first) o += ", "; first = false; dump_sorted(o, x); }
        o += ']';
    } else reg::dump_value(o, v, 0, false);
}
inline std::string dumps_sorted(const J &v) { std::string o; dump_sorted(o, v); return o; }

inline void makedirs(const std::string &d) { std::error_code ec; fs::create_directories(d, ec); }
inline bool write_text(const std::string &path, const std::string &text, bool append = false) {
    FILE *f = std::fopen(path.c_str(), append ? "ab" : "wb");
    if(!f) return false;
    bool ok = std::fwrite(text.data(), 1, text.size(), f) == text.size();
    ok = std::fclose(f) == 0 && ok;
    return ok;
}
// write to "<path>.<pid>.tmp" (or the given tmp), then rename over path
inline void write_replace(const std::string &path, const std::string &text, const std::string &tmp_name = "") {
    std::string tmp = tmp_name.empty() ? path + "." + std::to_string(getpid()) + ".tmp" : tmp_name;
    if(!write_text(tmp, text)) throw PyErr("OSError", std::string("[Errno ") + std::to_string(errno) + "] " + std::strerror(errno) + ": " + otr::pyjson::py_repr(tmp));
    if(std::rename(tmp.c_str(), path.c_str()) != 0) throw PyErr("OSError", std::string("[Errno ") + std::to_string(errno) + "] " + std::strerror(errno));
}
inline void append_line(const std::string &path, const std::string &line) {
    if(!write_text(path, line + "\n", true)) throw PyErr("OSError", std::string("[Errno ") + std::to_string(errno) + "] " + std::strerror(errno) + ": " + otr::pyjson::py_repr(path));
}
inline bool exists(const std::string &p) { struct stat st; return ::stat(p.c_str(), &st) == 0; }
inline std::optional<double> mtime(const std::string &p) {
    struct stat st;
    if(::stat(p.c_str(), &st) != 0) return std::nullopt;
    return double(st.st_mtim.tv_sec) + double(st.st_mtim.tv_nsec) * 1e-9;   // os.path.getmtime
}
inline std::string join(const std::string &a, const std::string &b) { return a.empty() ? b : (a.back() == '/' ? a + b : a + "/" + b); }

// ------------------------------------------------------------------ dict access in Python's terms
inline const J &get(const J &d, const char *k) { return reg::get(d, k); }
inline const J &get(const J &d, const std::string &k) { return reg::get(d, k.c_str()); }
inline bool truthy(const J &v) { return reg::truthy(v); }
inline std::string str_or(const J &d, const char *k, const std::string &dflt = "") {      // d.get(k) or dflt, as text
    const J &v = get(d, k);
    if(!truthy(v)) return dflt;
    return v.is_string() ? v.get<std::string>() : otr::py_str(v);
}
inline std::string sget(const J &d, const char *k, const std::string &dflt = "") {         // d.get(k, dflt) of a str
    if(!d.is_object() || !d.contains(k)) return dflt;
    const J &v = d.at(k);
    if(v.is_string()) return v.get<std::string>();
    if(v.is_null()) return "None";
    return otr::py_str(v);
}
inline double fnum(const J &v) {        // float(v)
    if(v.is_boolean()) return v.get<bool>() ? 1.0 : 0.0;
    if(v.is_number()) return v.get<double>();
    if(v.is_string()) { double f; if(reg::py_float_str(v.get<std::string>(), f)) return f; }
    throw PyErr("ValueError", "could not convert to float");
}
inline J or_list(const J &v) { return truthy(v) && v.is_array() ? v : J::array(); }
inline std::string fmt(const char *spec, double x) { char b[128]; std::snprintf(b, sizeof b, spec, x); return b; }
inline std::string pct(double x, int prec, bool plus = false) { return reg::pct(x, prec, plus); }
inline std::string repr(const J &v) { return otr::py_str(v); }        // str(value) / f"{value}"
inline std::string py_upper(const std::string &s) { return otr::pyjson::py_upper(s); }
// text[:n] in code points
inline std::string head(const std::string &s, size_t n) {
    size_t i = 0, c = 0;
    while(i < s.size() && c < n) {
        unsigned char b = (unsigned char)s[i];
        i += b < 0x80 ? 1 : (b >> 5) == 6 ? 2 : (b >> 4) == 14 ? 3 : (b >> 3) == 30 ? 4 : 1;
        c++;
    }
    return s.substr(0, std::min(i, s.size()));
}
inline size_t ulen(const std::string &s) {
    size_t c = 0;
    for(unsigned char b : s) if((b & 0xC0) != 0x80) c++;
    return c;
}
inline bool in(const std::string &x, std::initializer_list<const char *> xs) {
    for(auto *s : xs) if(x == s) return true;
    return false;
}

// ------------------------------------------------------------------ the log (worker answers carry it)
struct LogSink {
    std::mutex mu;
    J lines = J::array();
    void add(const char *level, const std::string &msg) { std::lock_guard<std::mutex> g(mu); lines.push_back(J::array({level, msg})); }
    J drain() { std::lock_guard<std::mutex> g(mu); J out = lines; lines = J::array(); return out; }
};
inline LogSink &logs() { static LogSink s; return s; }
inline void log_info(const std::string &m) { logs().add("INFO", m); }
inline void log_warn(const std::string &m) { logs().add("WARNING", m); }
inline void log_error(const std::string &m) { logs().add("ERROR", m); }
inline void log_debug(const std::string &) {}

// ------------------------------------------------------------------ paths (paths.py, datapaths.py)
inline std::string env(const char *n) { const char *v = std::getenv(n); return v ? v : ""; }
inline std::string home() { return env("HOME"); }
inline std::string data_dir() {
    for(const char *n : {"OSA_CORE_MAIN_DATA", "OSA_DATA", "OSAdata"}) { std::string v = env(n); if(!v.empty()) return v; }
    return home() + "/osa_data";
}
inline std::string pick(const std::string &nw, const std::string &old) {     // datapaths.pick
    std::error_code ec;
    if(fs::exists(nw, ec)) return nw;
    if(fs::exists(old, ec)) return old;
    return nw;
}
inline std::string news_root(const std::string &data) { return join(data, "news"); }
inline std::string abspath(const std::string &p) {
    std::string x = p;
    if(!x.empty() && x[0] == '~') x = home() + x.substr(1);
    return fs::path(x).lexically_normal().string();
}
inline std::string news_tree(const std::string &news_dir, const std::string &name) {
    std::string nd = fs::absolute(abspath(news_dir)).lexically_normal().string();
    while(nd.size() > 1 && nd.back() == '/') nd.pop_back();
    std::string data = fs::path(nd).parent_path().string();
    return pick(join(join(join(data, "db"), "news"), name), join(nd, name));
}
inline std::string store_root(const std::string &data) { return news_tree(news_root(data), "store"); }
inline std::string by_symbol_root(const std::string &data) { return news_tree(news_root(data), "by_symbol"); }
inline std::string sec_root(const std::string &data) { return news_tree(news_root(data), "sec"); }
inline std::string var_dir(const std::string &data, bool explicit_data) {
    if(!explicit_data && !env("OSAvar").empty()) return env("OSAvar");
    return join(data, "var");
}
inline std::string hot_dir(const std::string &data) { return join(news_root(data), "hot"); }

}  // namespace nh

#endif
