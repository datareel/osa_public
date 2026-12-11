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

// news_gate.h: the news gate. Before every entry, long and short, the trader looks at the stock's fresh news and
// refuses an entry the news goes against (a long on fresh down_lot / dumped news, a short on fresh explode / up_lot
// news); in news_only_sessions an entry also needs fresh news for its side.
//
// The C++ production version of python/osa_sip/osa_sip/broker/news_gate.py (the Python file stays the development
// version and the reference; tests: python/osa_sip/tests/test_trader_news_gate_cpp.py). Sources, in order: the news
// gate table $OSAvar/osa_monitor/realtime/news_gate.bin (cpp/osa_ingest, read with mmap), else the JSON files
// <data>/db/news/by_symbol/<SYM>.json (news/by_symbol before the migration) and news/hot/hot_list.json. Bad news data
// fails open: it never refuses an entry or stops a cycle.

#ifndef OSA_TRADER_NEWS_GATE_H
#define OSA_TRADER_NEWS_GATE_H

#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include <chrono>
#include <cstdint>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <functional>
#include <set>
#include <fstream>
#include <map>
#include <memory>
#include <regex>
#include <sstream>
#include <thread>

#include "pandas_lite.h"
#include "trader_py.h"

namespace otr {
namespace news_gate {

namespace fs = std::filesystem;

struct Unhashable : std::runtime_error {
    Unhashable() : std::runtime_error("unhashable type") {}
};

// ---------------------------------------------------------------- text helpers (Python str semantics on UTF-8)

// bytes.decode('utf-8', 'replace'): each maximal invalid subpart becomes U+FFFD
inline std::string utf8_replace(const std::string &in) {
    std::string out;
    const unsigned char *s = (const unsigned char *)in.data();
    size_t n = in.size(), i = 0;
    while(i < n) {
        unsigned char c = s[i];
        if(c < 0x80) { out += char(c); i++; continue; }
        int need = 0;
        unsigned char lo = 0x80, hi = 0xBF;
        if(c >= 0xC2 && c <= 0xDF) need = 1;
        else if(c == 0xE0) { need = 2; lo = 0xA0; }
        else if(c >= 0xE1 && c <= 0xEC) need = 2;
        else if(c == 0xED) { need = 2; hi = 0x9F; }
        else if(c >= 0xEE && c <= 0xEF) need = 2;
        else if(c == 0xF0) { need = 3; lo = 0x90; }
        else if(c >= 0xF1 && c <= 0xF3) need = 3;
        else if(c == 0xF4) { need = 3; hi = 0x8F; }
        else { out += "\xEF\xBF\xBD"; i++; continue; }
        size_t j = i + 1;
        int got = 0;
        bool bad = false;
        while(got < need) {
            if(j >= n) { bad = true; break; }
            unsigned char d = s[j];
            unsigned char l = got == 0 ? lo : 0x80, h = got == 0 ? hi : 0xBF;
            if(d < l || d > h) { bad = true; break; }
            j++; got++;
        }
        if(bad) { out += "\xEF\xBF\xBD"; i = j; continue; }
        out.append(in, i, j - i);
        i = j;
    }
    return out;
}

// the code point starts of a valid UTF-8 string (and its end)
inline std::vector<size_t> cp_starts(const std::string &s) {
    std::vector<size_t> v;
    for(size_t i = 0; i < s.size(); i++)
        if(((unsigned char)s[i] & 0xC0) != 0x80) v.push_back(i);
    v.push_back(s.size());
    return v;
}

// s[a:b] counted in code points (a, b >= 0)
inline std::string cp_slice(const std::string &s, size_t a, size_t b) {
    auto st = cp_starts(s);
    size_t len = st.size() - 1;
    if(a > len) a = len;
    if(b > len) b = len;
    if(b <= a) return "";
    return s.substr(st[a], st[b] - st[a]);
}

// str(x).upper() (ASCII letters; tickers are ASCII)
inline std::string upper_str(const J &v) { return upper(py_str(v)); }

// a hashable key for a JSON value as a dict key / set member (1 == 1.0 == True); a list or dict raises
inline std::string idkey(const J &v) {
    switch(v.type()) {
    case J::value_t::null: return "n";
    case J::value_t::string: return "s" + v.get<std::string>();
    case J::value_t::boolean: return v.get<bool>() ? "i1" : "i0";
    case J::value_t::number_integer: return "i" + std::to_string(v.get<int64_t>());
    case J::value_t::number_unsigned: return "i" + std::to_string(v.get<uint64_t>());
    case J::value_t::number_float: {
        double d = v.get<double>();
        if(std::floor(d) == d && std::fabs(d) < 9.2e18) return "i" + std::to_string((long long)d);
        return "f" + reg::float_repr(d);
    }
    default: break;
    }
    throw Unhashable();
}

inline const J &dget(const J &d, const char *k) {
    static const J none;
    if(!d.is_object()) throw std::runtime_error("AttributeError: get");
    auto it = d.find(k);
    return it == d.end() ? none : *it;
}

// ---------------------------------------------------------------- time

inline std::string iso_z(long long secs) {
    long long days = (long long)std::floor(double(secs) / 86400.0);
    while(days * 86400 > secs) days--;
    while((days + 1) * 86400 <= secs) days++;
    long long sod = secs - days * 86400;
    int y, m, d;
    civil_from_days(days, y, m, d);
    char b[40];
    std::snprintf(b, sizeof b, "%04d-%02d-%02dT%02lld:%02lld:%02lldZ", y, m, d, sod / 3600, sod / 60 % 60, sod % 60);
    return b;
}

inline long long floordiv(long long a, long long b) { long long q = a / b; if((a % b != 0) && ((a < 0) != (b < 0))) q--; return q; }

// An ISO time with a zone (Z or +hh:mm) or naive (the local zone, like datetime.astimezone()) -> epoch microseconds
inline long long parse_now_us(const std::string &t) {
    std::smatch m;
    static const std::regex re(R"(^(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d)(?::(\d\d)(?:\.(\d{1,6}))?)?(Z|[+-]\d\d:?\d\d)?$)");
    if(!std::regex_match(t, m, re)) throw RuleError("bad time " + t);
    int y = std::stoi(m[1]), mo = std::stoi(m[2]), d = std::stoi(m[3]), H = std::stoi(m[4]), M = std::stoi(m[5]);
    int S = m[6].matched ? std::stoi(m[6]) : 0;
    long long us = 0;
    if(m[7].matched) { std::string f = m[7].str(); while(f.size() < 6) f += '0'; us = std::stoll(f); }
    long long secs;
    if(m[8].matched) {
        std::string z = m[8].str();
        long long off = 0;
        if(z != "Z") {
            std::string digits;
            for(char c : z) if(std::isdigit((unsigned char)c)) digits += c;
            off = std::stoll(digits.substr(0, 2)) * 3600 + std::stoll(digits.substr(2, 2)) * 60;
            if(z[0] == '-') off = -off;
        }
        secs = days_from_civil(y, mo, d) * 86400LL + H * 3600 + M * 60 + S - off;
    } else {
        std::tm tm{};
        tm.tm_year = y - 1900; tm.tm_mon = mo - 1; tm.tm_mday = d; tm.tm_hour = H; tm.tm_min = M; tm.tm_sec = S;
        tm.tm_isdst = -1;
        secs = (long long)std::mktime(&tm);
    }
    return secs * 1000000LL + us;
}

inline double wall_clock() {
    return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
}

// _ts(value): an ISO UTC time string, else '' (never fresh)
inline std::string ts_of(const J &v) {
    static const std::regex iso(R"(^\d{4}-\d\d-\d\dT\d\d:\d\d)");
    if(!v.is_string()) return "";
    const std::string &s = v.get_ref<const std::string &>();
    return std::regex_search(s, iso) ? s : "";
}

// ---------------------------------------------------------------- paths

inline std::string env_or(const char *k) { const char *v = std::getenv(k); return v ? v : ""; }

inline fs::path news_root(const std::string &data_dir) {
    std::string main = env_or("OSA_CORE_MAIN_DATA");
    return fs::path(main.empty() ? data_dir : main) / "news";
}

// news_paths.news_tree: <data>/db/news/<tree> when it exists, else the old <data>/news/<tree> when that exists
inline fs::path news_tree(const fs::path &news_dir, const std::string &name) {
    fs::path nd = fs::absolute(news_dir);
    fs::path nw = nd.parent_path() / "db" / "news" / name, old = nd / name;
    std::error_code ec;
    if(fs::exists(nw, ec)) return nw;
    if(fs::exists(old, ec)) return old;
    return nw;
}

inline fs::path table_path(const std::string &data_dir) {
    std::string main = env_or("OSA_CORE_MAIN_DATA");
    return fs::path(main.empty() ? data_dir : main) / "var" / "osa_monitor" / "realtime" / "news_gate.bin";
}

// json.loads(path.read_text('utf-8')); false on any read or parse error (Python: OSError / ValueError)
inline bool read_json(const fs::path &p, J &out) {
    std::ifstream f(p, std::ios::binary);
    if(!f) return false;
    std::stringstream ss;
    ss << f.rdbuf();
    std::string text = ss.str();
    if(text.size() >= 3 && (unsigned char)text[0] == 0xEF && (unsigned char)text[1] == 0xBB && (unsigned char)text[2] == 0xBF)
        return false;                       // json.loads refuses a BOM
    try { out = J::parse(text); } catch(...) { return false; }
    return true;
}

// ---------------------------------------------------------------- the gate table (cpp/osa_ingest osa_gate_table.h)

class GateTable {
public:
    static constexpr uint32_t MAGIC = 0x474E534F, VERSION = 1, SLOT = 256;
    double max_age_sec;

    explicit GateTable(const fs::path &path, double max_age = 10.0) : max_age_sec(max_age) {
        int fd = ::open(path.c_str(), O_RDONLY);
        if(fd < 0) return;
        struct stat st;
        if(::fstat(fd, &st) == 0 && st.st_size > 0) {
            void *p = ::mmap(nullptr, (size_t)st.st_size, PROT_READ, MAP_SHARED, fd, 0);
            if(p != MAP_FAILED) { map_ = (const unsigned char *)p; len_ = (size_t)st.st_size; }
        }
        ::close(fd);
    }
    ~GateTable() { if(map_) ::munmap((void *)map_, len_); }
    GateTable(const GateTable &) = delete;
    GateTable &operator=(const GateTable &) = delete;

    static uint32_t slot_of(const std::string &ticker, uint32_t slots) {
        uint32_t h = 2166136261u;
        for(unsigned char b : ticker) h = (h ^ b) * 16777619u;
        return h % slots;
    }

    // the heartbeat (epoch seconds), or false when unreadable
    bool heartbeat(double &beat) const {
        if(!map_ || len_ < 64) return false;
        beat = double(rd<int64_t>(16)) / 1e6;
        return true;
    }

    // lookup(ticker): false = the table can't be used now; else up / down (null when none)
    bool lookup(const std::string &ticker, J &up, J &down) const {
        if(!map_ || len_ < 64) return false;
        std::string key = ticker.substr(0, 15);
        for(int attempt = 0; attempt < 50; attempt++) {
            uint32_t magic = rd<uint32_t>(0), version = rd<uint32_t>(4), slots = rd<uint32_t>(24), size = rd<uint32_t>(28);
            uint64_t gen = rd<uint64_t>(8);
            int64_t beat = rd<int64_t>(16);
            if(magic != MAGIC || version != VERSION || size != SLOT || !slots || len_ < 64 + (size_t)slots * size) return false;
            if(gen & 1) { std::this_thread::sleep_for(std::chrono::microseconds(500)); continue; }
            if(wall_clock() - double(beat) / 1e6 > max_age_sec) return false;
            uint32_t i = slot_of(key, slots);
            const unsigned char *found = nullptr;
            for(uint32_t n = 0; n < slots; n++) {
                size_t off = 64 + (size_t)i * size;
                std::string name((const char *)map_ + off, 16);
                name = name.substr(0, name.find('\0'));
                if(name.empty()) break;
                if(name == key) { found = map_ + off + 16; break; }
                i = (i + 1) % slots;
            }
            if(rd<uint64_t>(8) != gen) continue;
            if(!found) { up = J(); down = J(); return true; }
            up = item(found);
            down = item(found + 120);
            return true;
        }
        return false;
    }

private:
    const unsigned char *map_ = nullptr;
    size_t len_ = 0;

    template <class T> T rd(size_t off) const { T v; std::memcpy(&v, map_ + off, sizeof v); return v; }

    static J item(const unsigned char *raw) {
        static const std::map<int, const char *> NAMES = {{3, "explode"}, {2, "up_lot"}, {1, "up_little"},
                                                          {-1, "down_little"}, {-2, "down_lot"}, {-3, "dumped"}};
        int64_t ev; uint64_t id64; int8_t rating;
        std::memcpy(&ev, raw, 8);
        std::memcpy(&id64, raw + 8, 8);
        std::memcpy(&rating, raw + 16, 1);
        if(!id64) return J();
        long long secs = floordiv(ev, 1000000LL);
        if(secs < -62135596800LL || secs > 253402300799LL) throw RuleError("year out of range");
        char idb[20];
        std::snprintf(idb, sizeof idb, "%016llx", (unsigned long long)id64);
        std::string title((const char *)raw + 24, 96);
        title = title.substr(0, title.find('\0'));
        auto it = NAMES.find(rating);
        return J{{"id", idb}, {"time", iso_z(secs)}, {"gate_rating", it == NAMES.end() ? "" : it->second},
                 {"title", utf8_replace(title)}};
    }
};

// ---------------------------------------------------------------- the gate

inline const std::vector<std::string> &UP() { static const std::vector<std::string> v{"explode", "up_lot"}; return v; }
inline const std::vector<std::string> &DOWN() { static const std::vector<std::string> v{"down_lot", "dumped"}; return v; }

// symbol_rating(item, ticker): the item's symbol_ratings entry for the ticker, else its own rating
inline std::string symbol_rating(const J &item, const std::string &ticker) {
    const J &m = dget(item, "symbol_ratings");
    if(m.is_object()) {
        auto it = m.find(ticker);
        if(it != m.end() && it->is_string()) return it->get<std::string>();
    }
    const J &r = dget(item, "rating");
    return py_truthy(r) ? py_str(r) : "";
}

// Python `t in subs` for a JSON value (list: equality, str: substring, dict: key); a number raises
inline bool py_contains(const J &subs, const std::string &t) {
    if(subs.is_array()) { for(const auto &x : subs) if(x.is_string() && x.get<std::string>() == t) return true; return false; }
    if(subs.is_string()) return subs.get<std::string>().find(t) != std::string::npos;
    if(subs.is_object()) return subs.contains(t);
    throw RuleError("TypeError: argument of type is not iterable");
}

class NewsGate {
public:
    static constexpr double TABLE_KEEP_SEC = 80 * 3600;
    std::string source = "json";            // where the last answer came from: table | json

    NewsGate(const std::string &data_dir, const J &settings, long long now_us)
        : data_dir_(data_dir), s_(settings) {
        root_ = news_root(data_dir);
        hours_ = fnum(attr_or(s_, "news_gate_hours", J(6.0)), "news_gate_hours");
        long long delta = (long long)std::nearbyint(hours_ * 3600.0 * 1e6);
        since_ = iso_z(floordiv(now_us - delta, 1000000LL));
        now_ = iso_z(floordiv(now_us, 1000000LL));
        now_ts_ = double(now_us) / 1e6;
        since_ts_ = now_ts_ - hours_ * 3600;
        std::string off = lower(env_or("OSA_NEWS_GATE_TABLE"));
        table_state_ = (off == "off" || off == "0" || off == "no") ? 2 : 0;   // 0 not opened, 1 opened, 2 off
    }

    const std::string &since() const { return since_; }
    const std::string &now() const { return now_; }

    // The ticker's items published since news_gate_hours ago, newest first, each with its gate rating
    const J &fresh(const J &ticker) {
        std::string t = py_truthy(ticker) ? upper_str(ticker) : "";
        auto it = cache_.find(t);
        if(it != cache_.end()) return it->second;
        J items;
        try { items = fresh_(t); } catch(...) { items = J::array(); }
        return cache_[t] = items;
    }

    J qualifying(const J &ticker, const std::string &side = "long") {
        bool lng = side == "long";
        const auto &against = lng ? DOWN() : UP(), &wanted = lng ? UP() : DOWN();
        Finder f = finder(ticker);
        if(!f(against).is_null()) return J();
        return f(wanted);
    }

    // '' when the entry may go ahead, else why the news gate refuses it
    std::string reason(const J &ticker, const std::string &side, const J &phase, bool news_only = true) {
        bool lng = side == "long";
        const auto &against = lng ? DOWN() : UP(), &wanted = lng ? UP() : DOWN();
        Finder f = finder(ticker);
        if(py_truthy(attr_or(s_, "news_gate", J(true)))) {
            J bad = f(against);
            if(!bad.is_null()) return "news gate: " + says(bad);
        }
        if(news_only && py_truthy(phase)) {
            J sessions = attr_or(s_, "news_only_sessions", J());
            std::string p = py_str(phase);
            bool in = false;
            if(py_truthy(sessions)) {
                if(sessions.is_array()) { for(auto &x : sessions) if(x.is_string() && x.get<std::string>() == p) in = true; }
                else if(sessions.is_string()) in = sessions.get<std::string>().find(p) != std::string::npos;
                else if(sessions.is_object()) in = sessions.contains(p);
            }
            if(in && f(wanted).is_null())
                return "news_only_sessions (" + p + "): no fresh " + wanted[0] + " / " + wanted[1] + " news in " +
                       fmt_g(fnum(attr_or(s_, "news_gate_hours", J(6.0)), "news_gate_hours")) + " h";
        }
        return "";
    }

private:
    using Finder = std::function<J(const std::vector<std::string> &)>;

    std::string data_dir_;
    J s_;
    fs::path root_;
    double hours_, now_ts_, since_ts_;
    std::string since_, now_;
    bool hot_loaded_ = false;
    std::map<std::pair<std::string, std::string>, J> hot_;
    std::map<std::string, std::vector<J>> requeued_;
    std::map<std::string, J> cache_;
    int table_state_;
    std::unique_ptr<GateTable> table_;

    void hot() {
        if(hot_loaded_) return;
        hot_loaded_ = true;
        try {
            J doc;
            if(!read_json(root_ / "hot" / "hot_list.json", doc)) throw RuleError("hot");
            const J &items = dget(doc, "items");
            if(!py_truthy(items)) return;
            if(!items.is_array()) throw RuleError("items");
            for(const auto &e : items) {
                if(!e.is_object()) throw RuleError("entry");
                if(py_truthy(dget(e, "rating_after"))) {
                    J sym = dget(e, "symbol");
                    std::string s;
                    if(py_truthy(sym)) s = py_str(sym);
                    else {
                        const J &k = dget(e, "key");
                        std::string ks = py_truthy(k) ? py_str(k) : "";
                        size_t c = ks.find(':');
                        s = c == std::string::npos ? "" : ks.substr(c + 1);
                    }
                    hot_[{idkey(dget(e, "id")), upper(s)}] = e.at("rating_after");
                }
                if(py_truthy(dget(e, "fresh_at"))) {
                    std::string sym = e.contains("symbol") ? upper_str(e.at("symbol")) : "";
                    requeued_[sym].push_back(e);
                }
            }
        } catch(...) {
            hot_.clear();
            requeued_.clear();
        }
    }

    const J *hot_get(const std::string &id, const std::string &sym) {
        auto it = hot_.find({id, sym});
        return it == hot_.end() ? nullptr : &it->second;
    }

    J fresh_(const std::string &t) {
        J items = J::array();
        std::string name;
        for(char c : t) {
            bool ok = (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '-' || c == '^';
            if(ok) name += c;
            else if(((unsigned char)c & 0xC0) != 0x80) name += '_';     // one '_' per code point
        }
        J doc;
        if(read_json(news_tree(root_, "by_symbol") / (name + ".json"), doc) && doc.is_object()) {
            const J &list = dget(doc, "items");
            if(py_truthy(list)) {
                if(list.is_number() || list.is_boolean()) throw RuleError("TypeError: not iterable");
                if(list.is_array()) {
                    for(const auto &i : list) {
                        if(!i.is_object()) break;           // AttributeError: the items so far
                        const J &subs = dget(i, "subjects");
                        if(!subs.is_null() && !py_contains(subs, t)) continue;
                        std::string ts = ts_of(dget(i, "time"));
                        if(!ts.empty() && ts >= since_) {
                            hot();
                            std::string id = idkey(dget(i, "id"));
                            const J *h = hot_get(id, t);
                            if(!(h && py_truthy(*h))) h = hot_get(id, "");
                            std::string gr = (h && py_truthy(*h)) ? py_str(*h) : symbol_rating(i, t);
                            J o = i;
                            o["time"] = ts;
                            o["gate_rating"] = gr;
                            items.push_back(o);
                        }
                    }
                }
                // a str / dict items value: its first element fails .get (AttributeError): no items
            }
        }
        hot();
        std::set<std::string> seen;
        for(const auto &i : items) seen.insert(idkey(dget(i, "id")));
        auto rq = requeued_.find(t);
        if(rq != requeued_.end()) {
            for(const auto &e : rq->second) {
                try {
                    std::string fr = ts_of(dget(e, "fresh_at"));
                    if(!fr.empty() && since_ <= fr && fr <= now_ && !seen.count(idkey(dget(e, "id")))) {
                        J ra = dget(e, "rating_after"), r = dget(e, "rating");
                        std::string gr = py_truthy(ra) ? py_str(ra) : py_truthy(r) ? py_str(r) : "";
                        items.push_back(J{{"id", dget(e, "id")}, {"time", fr},
                                          {"title", e.contains("title") ? e.at("title") : J("")}, {"rating", r},
                                          {"gate_rating", gr}, {"kind", dget(e, "kind")}, {"subjects", J::array({t})}});
                    }
                } catch(...) {
                    continue;
                }
            }
        }
        std::vector<J> v(items.begin(), items.end());
        auto key = [](const J &i) { const J &x = dget(i, "time"); return py_truthy(x) ? py_str(x) : std::string(); };
        std::stable_sort(v.begin(), v.end(), [&](const J &a, const J &b) { return key(a) > key(b); });
        return J(v);
    }

    J first_json(const J &ticker, const std::vector<std::string> &ratings) {
        for(const auto &i : fresh(ticker)) {
            const J &g = dget(i, "gate_rating");
            if(g.is_string() && (g.get<std::string>() == ratings[0] || g.get<std::string>() == ratings[1])) return i;
        }
        return J();
    }

    GateTable *table() {
        if(table_state_ == 0) {
            table_state_ = 1;
            try { table_ = std::make_unique<GateTable>(table_path(data_dir_)); } catch(...) { table_state_ = 2; }
        }
        return table_state_ == 1 ? table_.get() : nullptr;
    }

    bool covers(const GateTable &t) const {
        double beat;
        if(!t.heartbeat(beat)) return true;
        return now_ts_ <= beat + t.max_age_sec && since_ts_ >= beat - TABLE_KEEP_SEC;
    }

    // (newest fresh up item, newest fresh down item) from the table, or false (then the JSON files)
    bool newest(const J &ticker, J &up, J &down) {
        GateTable *t = table();
        if(!t) return false;
        try {
            if(!covers(*t)) return false;
            if(!t->lookup(py_truthy(ticker) ? upper_str(ticker) : "", up, down)) return false;
        } catch(...) {
            return false;
        }
        for(const J *i : {&up, &down})
            if(!i->is_null() && i->at("time").get<std::string>() > now_) return false;
        for(J *i : {&up, &down})
            if(!i->is_null() && !(i->at("time").get<std::string>() >= since_)) *i = J();
        return true;
    }

    Finder finder(const J &ticker) {
        J up, down;
        bool ok = newest(ticker, up, down);
        source = ok ? "table" : "json";
        if(!ok) return [this, ticker](const std::vector<std::string> &r) { return first_json(ticker, r); };
        return [up, down](const std::vector<std::string> &r) { return &r == &UP() ? up : down; };
    }

    static std::string says(const J &item) {
        const J &tm = dget(item, "time");
        std::string t = py_truthy(tm) ? py_str(tm) : "";
        std::string title = item.contains("title") ? py_str(item.at("title")) : "";
        return py_str(dget(item, "gate_rating")) + " news " + cp_slice(t, 11, 16) + "Z: " + cp_slice(title, 0, 90);
    }
};

}  // namespace news_gate
}  // namespace otr

#endif
