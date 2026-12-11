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

// picks.h: the hot picks input (osa_public python/osa_sip/osa_sip/picks.py): the request lines of
// $OSA_DATA/picks/requests.jsonl (append-only, under the folder lock) and their fold into active.json (one pick per
// ticker, a manual pick wins over a feed pick and a feed never overwrites it, a manual remove keeps the feeds out until
// its own expiry). The SIP run's reader of active.json is cpp/osa_sip_driver (read_picks); this is the writer side.
// Times are naive US Eastern, ISO text without a zone (the Python files' form).
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#ifndef OSA_SIP_JOBS_PICKS_H
#define OSA_SIP_JOBS_PICKS_H

#include <fcntl.h>
#include <pwd.h>
#include <sys/file.h>

#include <random>
#include <sstream>
#include <regex>

#include "nh_py.h"

namespace sj {
namespace picks {

using nh::J;
using nh::get;

struct PickError : std::runtime_error { using std::runtime_error::runtime_error; };

const char *const SESSIONS[] = {"pre", "regular", "post"};
const double SIZE_MIN = 0.1, SIZE_HARD_MAX = 3.0;
const int MANUAL_PRIORITY = 5, FEED_PRIORITY = 1, REASON_MAX = 300;

// a naive ET time: seconds of the wall clock (as if UTC)
using Naive = long long;
inline Naive naive_of(nh::Tus t) {
    nh::Et e = nh::et(t);
    return nh::days_from_civil(e.y, unsigned(e.m), unsigned(e.d)) * 86400 + e.H * 3600 + e.M * 60 + e.S;
}
inline std::string iso(Naive n) {                       // datetime.isoformat() of a whole-second naive time
    long long d = n >= 0 ? n / 86400 : -((-n + 86399) / 86400);
    long long s = n - d * 86400;
    int y, m, dd;
    nh::civil_from_days(d, y, m, dd);
    char b[32];
    std::snprintf(b, sizeof b, "%04d-%02d-%02dT%02d:%02d:%02d", y, m, dd, int(s / 3600), int(s / 60 % 60), int(s % 60));
    return b;
}
// datetime.fromisoformat (naive: as is; aware: to US Eastern); throws PickError's caller on ValueError
inline std::optional<Naive> parse_naive(const std::string &text) {
    bool aware = false;
    std::string t = text;
    if(t.size() > 10) {
        std::string tail = t.substr(10);
        aware = tail.find('Z') != std::string::npos || tail.find('+') != std::string::npos || tail.find('-') != std::string::npos;
    }
    auto u = nh::parse_iso(t);                          // naive text is read as UTC: the wall clock itself
    if(!u) return std::nullopt;
    if(aware) return naive_of(*u);
    long long s = *u >= 0 ? *u / 1000000 : -((-*u + 999999) / 1000000);
    return s;                                           // microseconds of a naive time are dropped by _iso anyway
}

inline Naive session_end(Naive now, const std::string &which) {
    int hh = which == "pre" ? 9 : which == "regular" ? 16 : 20, mm = which == "pre" ? 30 : 0;
    long long day = now >= 0 ? now / 86400 : -((-now + 86399) / 86400);
    for(;;) {
        Naive end = day * 86400 + hh * 3600 + mm * 60;
        if(nh::weekday_of_day(day) < 5 && end > now) return end;
        day++;
    }
}
inline std::string lower(std::string s) { for(auto &c : s) c = char(std::tolower((unsigned char)c)); return s; }
inline Naive resolve_expires(const std::string &expires, Naive now) {
    std::string text = otr::strip(expires.empty() ? std::string("day") : expires);
    std::string l = lower(text);
    if(l == "pre" || l == "regular" || l == "post" || l == "day") return session_end(now, l);
    auto t = parse_naive(text);
    if(!t) throw PickError("expires " + otr::pyjson::py_repr(text) + ": an ISO time (2026-11-05T15:30) or pre / regular / post / day");
    if(*t <= now) throw PickError("expires " + text + ": already past (" + iso(now) + ")");
    return *t;
}
inline bool is_manual(const std::string &source) { return source.rfind("manual:", 0) == 0; }
inline const std::regex &SOURCE_RE() { static const std::regex r(R"(^(manual|finviz):[A-Za-z0-9_.@-]{1,40}$)"); return r; }
inline const std::regex &TICKER_RE() { static const std::regex r(R"(^[A-Z][A-Z0-9.\-]{0,9}$)"); return r; }
inline std::string normalize_ticker(const std::string &ticker) {
    std::string t = nh::py_upper(otr::strip(ticker));
    if(!std::regex_match(t, TICKER_RE())) throw PickError("ticker " + otr::pyjson::py_repr(ticker) + " is not a ticker");
    return t;
}
inline std::string manual_source(const std::string &user_in) {
    std::string user = user_in;
    if(user.empty()) user = nh::env("OSA_PICKS_USER");
    if(user.empty()) { const char *l = getlogin(); struct passwd *pw = getpwuid(getuid()); user = pw ? pw->pw_name : (l ? l : ""); }
    if(user.empty()) user = "user";
    std::string u;
    for(unsigned char c : user) if(std::isalnum(c) || c == '_' || c == '.' || c == '@' || c == '-') u += char(c);
    u = u.substr(0, 40);
    return "manual:" + (u.empty() ? std::string("user") : u);
}
inline std::string hex6() {
    std::string fixed = nh::env("OSA_PICKS_TEST_ID");       // the parity test's fixed suffix
    if(!fixed.empty()) return fixed;
    std::random_device rd;
    char b[8];
    std::snprintf(b, sizeof b, "%06x", unsigned(rd()) & 0xffffffu);
    return b;
}

// picks.make_request
inline J make_request(const std::string &ticker_in, const std::string &action, const std::string &side_in, const std::string &reason_in,
                      const std::string &source_in, const std::string &expires, const J &size_factor_in, const J &sessions_in,
                      const J &priority_in, Naive now, const std::string &target_id = "") {
    if(action != "add" && action != "remove") throw PickError("action " + otr::pyjson::py_repr(action) + ": add or remove");
    std::string source = source_in.empty() ? manual_source("") : source_in;
    if(!std::regex_match(source, SOURCE_RE())) throw PickError("source " + otr::pyjson::py_repr(source) + ": manual:<user> or finviz:<screen>");
    std::string ticker = (!ticker_in.empty() || action == "add") ? normalize_ticker(ticker_in) : "";
    std::string side = lower(otr::strip(side_in.empty() ? std::string("long") : side_in));
    if(side != "long" && side != "short") throw PickError("side " + otr::pyjson::py_repr(side) + ": long or short");
    double sf;
    try { sf = nh::fnum(size_factor_in); } catch(...) { throw PickError("size factor " + nh::repr(size_factor_in) + " is not a number"); }
    if(!(SIZE_MIN <= sf && sf <= SIZE_HARD_MAX))
        throw PickError("size factor " + otr::py_str(J(sf)) + ": 0.1-1 (above 1 up to 3.0, and the trader caps it at its pick_size_factor_max)");
    std::vector<std::string> ses;
    if(sessions_in.is_null() || (sessions_in.is_string() && sessions_in.get<std::string>().empty()) || (sessions_in.is_array() && sessions_in.empty()))
        ses = {"pre", "regular", "post"};
    else if(sessions_in.is_string()) {
        static const std::regex SPLIT(R"([,\s]+)");
        std::string s = sessions_in.get<std::string>();
        std::sregex_token_iterator it(s.begin(), s.end(), SPLIT, -1), end;
        for(; it != end; ++it) if(!it->str().empty()) ses.push_back(it->str());
    } else for(auto &x : sessions_in) ses.push_back(nh::repr(x));
    std::vector<std::string> norm, bad;
    for(auto &s : ses) { std::string x = lower(otr::strip(s)); norm.push_back(x); if(x != "pre" && x != "regular" && x != "post") bad.push_back(x); }
    if(!bad.empty()) { std::string b; for(auto &x : bad) b += (b.empty() ? "" : ", ") + x; throw PickError("sessions " + b + ": pre, regular, post"); }
    J sj = J::array();
    for(const char *s : SESSIONS) if(std::find(norm.begin(), norm.end(), s) != norm.end()) sj.push_back(s);
    long long pr;
    if(priority_in.is_null()) pr = is_manual(source) ? MANUAL_PRIORITY : FEED_PRIORITY;
    else {
        try {
            if(priority_in.is_number_integer()) pr = priority_in.get<long long>();
            else if(priority_in.is_number_float()) pr = (long long)priority_in.get<double>();
            else { std::string t = otr::strip(nh::repr(priority_in)); size_t pos; pr = std::stoll(t, &pos); if(pos != t.size()) throw 1; }
        } catch(...) { throw PickError("priority " + nh::repr(priority_in) + " is not a whole number"); }
    }
    if(pr < 0 || pr > 9) throw PickError("priority " + std::to_string(pr) + ": 0-9");
    std::string reason;
    {
        std::istringstream in(reason_in);
        std::string w;
        while(in >> w) reason += (reason.empty() ? "" : " ") + w;
        reason = nh::head(reason, REASON_MAX);
    }
    std::string created = iso(now);
    std::string stamp = created.substr(0, 4) + created.substr(5, 2) + created.substr(8, 2) + created.substr(11, 2) + created.substr(14, 2) + created.substr(17, 2);
    J r = J::object();
    r["id"] = stamp + "-" + (ticker.empty() ? std::string("X") : ticker) + "-" + hex6();
    r["ticker"] = ticker;
    r["side"] = side;
    r["reason"] = reason;
    r["source"] = source;
    r["created"] = created;
    r["expires"] = expires.empty() ? std::string("day") : expires;
    r["expires_at"] = iso(resolve_expires(expires, now));
    r["size_factor"] = reg::py_round(sf, 4);
    r["sessions"] = sj;
    r["priority"] = pr;
    r["action"] = action;
    if(!target_id.empty()) r["target_id"] = target_id;
    return r;
}

inline bool valid_line(const J &r) {
    if(!r.is_object()) return false;
    std::string a = nh::sget(r, "action");
    if(a != "add" && a != "remove") return false;
    if(!std::regex_match(nh::sget(r, "source", ""), SOURCE_RE())) return false;
    if(!get(r, "created").is_string() || !get(r, "expires_at").is_string()) return false;
    return a == "remove" || std::regex_match(nh::sget(r, "ticker", ""), TICKER_RE());
}
inline std::string folder(const std::string &root) { return nh::join(root, "picks"); }

inline std::vector<J> read_requests(const std::string &root, std::vector<std::string> *warnings = nullptr) {
    std::string path = nh::join(folder(root), "requests.jsonl");
    std::vector<J> out;
    std::ifstream in(path);
    if(!in) return out;
    std::string line;
    int n = 0;
    while(std::getline(in, line)) {
        n++;
        if(otr::strip(line).empty()) continue;
        J r;
        try { r = nh::loads(line); }
        catch(...) { if(warnings) warnings->push_back(path + " line " + std::to_string(n) + ": not JSON, skipped"); continue; }
        if(valid_line(r)) out.push_back(r);
        else if(warnings) warnings->push_back(path + " line " + std::to_string(n) + ": not a pick request, skipped");
    }
    return out;
}

inline std::string s_of(const J &p, const char *k) { const J &v = get(p, k); return v.is_null() ? std::string() : (v.is_string() ? v.get<std::string>() : nh::repr(v)); }
// order_key: manual first, priority high first, the oldest, the ticker
inline bool order_less(const J &a, const J &b) {
    int ma = is_manual(s_of(a, "source")) ? 0 : 1, mb = is_manual(s_of(b, "source")) ? 0 : 1;
    if(ma != mb) return ma < mb;
    long long pa = nh::truthy(get(a, "priority")) ? (long long)nh::fnum(a["priority"]) : 0, pb = nh::truthy(get(b, "priority")) ? (long long)nh::fnum(b["priority"]) : 0;
    if(-pa != -pb) return -pa < -pb;
    std::string ca = s_of(a, "created"), cb = s_of(b, "created");
    if(ca != cb) return ca < cb;
    return s_of(a, "ticker") < s_of(b, "ticker");
}

// picks.fold_state: (the active picks, {ticker: until} of the manual removes keeping the feeds out now)
inline std::pair<std::vector<J>, J> fold_state(const std::vector<J> &requests, Naive now) {
    std::vector<std::pair<std::string, J>> entries;                     // id -> request, insertion order
    std::map<std::string, std::pair<std::string, std::string>> blocks;
    std::vector<std::string> block_order;
    auto find = [&](const std::string &id) { for(size_t i = 0; i < entries.size(); i++) if(entries[i].first == id) return (long)i; return -1L; };
    for(auto &r : requests) {
        std::string t = s_of(r, "ticker");
        if(r["action"] == J("add")) {
            auto b = blocks.find(t);
            std::string created = s_of(r, "created");
            if(!is_manual(s_of(r, "source")) && b != blocks.end() && b->second.first <= created && created < b->second.second) continue;
            std::string id = s_of(r, "id");
            long i = find(id);
            if(i >= 0) entries[size_t(i)].second = r; else entries.push_back({id, r});
            continue;
        }
        bool manual = is_manual(s_of(r, "source"));
        std::string target = s_of(r, "target_id");
        std::vector<std::pair<std::string, J>> keep;
        for(auto &e : entries) {
            bool match = (!target.empty() && e.first == target) || (target.empty() && !t.empty() && s_of(e.second, "ticker") == t);
            if(match && (manual || s_of(e.second, "source") == s_of(r, "source"))) {
                if(!target.empty()) t = s_of(e.second, "ticker");
                continue;
            }
            keep.push_back(e);
        }
        entries = keep;
        if(manual && !t.empty()) {
            if(!blocks.count(t)) block_order.push_back(t);
            blocks[t] = {s_of(r, "created"), s_of(r, "expires_at")};
        }
    }
    std::vector<std::string> best_order;
    std::map<std::string, J> best;
    for(auto &kv : entries) {
        const J &e = kv.second;
        auto ex = parse_naive(s_of(e, "expires_at"));
        if(!ex) continue;
        if(*ex <= now) continue;
        std::string tk = s_of(e, "ticker");
        auto it = best.find(tk);
        if(it == best.end()) { best[tk] = e; best_order.push_back(tk); continue; }
        auto rank = [](const J &p) { return std::make_tuple(is_manual(s_of(p, "source")) ? 1 : 0, s_of(p, "created"), s_of(p, "id")); };
        if(rank(e) > rank(it->second)) it->second = e;
    }
    std::vector<J> out;
    for(auto &t : best_order) out.push_back(best[t]);
    std::stable_sort(out.begin(), out.end(), order_less);
    J blocked = J::object();
    std::string n = iso(now);
    for(auto &t : block_order) { auto &b = blocks[t]; if(b.first <= n && n < b.second) blocked[t] = b.second; }
    return {out, blocked};
}

inline void write_atomic(const std::string &path, const std::string &text) {
    std::string dir = nh::fs::path(path).parent_path().string();
    nh::makedirs(dir);
    std::string tmpl = nh::join(dir, "." + nh::fs::path(path).filename().string() + ".XXXXXX");
    std::vector<char> buf(tmpl.begin(), tmpl.end());
    buf.push_back(0);
    int fd = mkstemp(buf.data());
    if(fd < 0) throw std::runtime_error(std::string("cannot write ") + path + ": " + std::strerror(errno));
    std::string tmp(buf.data());
    bool ok = ::write(fd, text.data(), text.size()) == (ssize_t)text.size() && ::fsync(fd) == 0;
    ::close(fd);
    if(!ok || ::chmod(tmp.c_str(), 0644) != 0 || std::rename(tmp.c_str(), path.c_str()) != 0) {
        ::unlink(tmp.c_str());
        throw std::runtime_error(std::string("cannot write ") + path + ": " + std::strerror(errno));
    }
}

struct Lock {
    int fd = -1;
    explicit Lock(const std::string &root) {
        nh::makedirs(folder(root));
        fd = ::open(nh::join(folder(root), ".lock").c_str(), O_WRONLY | O_CREAT | O_APPEND, 0666);
        if(fd >= 0) ::flock(fd, LOCK_EX);
    }
    ~Lock() { if(fd >= 0) { ::flock(fd, LOCK_UN); ::close(fd); } }
};

inline J write_active(const std::string &root, Naive now, const std::vector<J> *requests_in = nullptr) {
    std::vector<J> requests = requests_in ? *requests_in : read_requests(root);
    auto st = fold_state(requests, now);
    J doc = J::object();
    doc["generated"] = iso(now);
    doc["picks"] = J(st.first);
    doc["blocked"] = st.second;
    long manual = 0;
    for(auto &p : st.first) manual += is_manual(s_of(p, "source"));
    J counts = J::object();
    counts["active"] = (long)st.first.size();
    counts["manual"] = manual;
    counts["feed"] = (long)st.first.size() - manual;
    counts["requests"] = (long)requests.size();
    doc["counts"] = counts;
    write_atomic(nh::join(folder(root), "active.json"), nh::dump_indent1(doc) + "\n");
    return doc;
}

inline J read_active(const std::string &root) {
    J doc;
    if(!nh::try_load(nh::join(folder(root), "active.json"), doc) || !doc.is_object()) return J::object();
    return doc;
}

inline J append(const std::string &root, const std::vector<J> &requests, Naive now) {
    if(requests.empty()) return read_active(root);
    Lock lk(root);
    std::string text;
    for(auto &r : requests) text += nh::dumps(r) + "\n";
    std::string path = nh::join(folder(root), "requests.jsonl");
    int fd = ::open(path.c_str(), O_WRONLY | O_CREAT | O_APPEND, 0666);
    if(fd < 0) throw std::runtime_error("cannot open " + path + ": " + std::strerror(errno));
    bool ok = ::write(fd, text.data(), text.size()) == (ssize_t)text.size() && ::fsync(fd) == 0;
    ::close(fd);
    if(!ok) throw std::runtime_error("cannot write " + path);
    return write_active(root, now);
}

}  // namespace picks
}  // namespace sj

#endif
