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

// ----------------------------------------------------------- //
// osa_journal: the trading journal's scorer in C++ for osa_prod (the production twin of osa_public's
// python/osa_sip/osa_sip/journal.py): how every stock a trader refused did afterwards, a scorecard of the trader's
// rules from that, and the session list picks the traders missed with why. The same files, the same JSON:
//   $OSAvar/osa_monitor/journal/ refusals/<day>.json, missed/<day>.json, scorecard.json, bars/<day>.json (the cache),
//   published (changed files only, tmp + fsync + rename) to $OSAdb/journal (else $OSA_DATA/db/journal).
// The day's loss review (scorecard 'losses', loss_review.h: $OSA_DATA/journal/losses/<day>.jsonl / .md).
//
//   osa_journal [--from DAY] [--to DAY] [--data DIR] [--out DIR] [--publish-to DIR] [--no-publish] [--loop N]
//   osa_journal loss-review [--day DAY] [--data DIR] [--force] [--cache DIR]     (loss_review.py's command line)
//   osa_journal view --day DAY [--days N] [--core NAME|public|all] [--data DIR]   the Journal window's data (JSON)
//   osa_journal totals --day DAY [--core ...] | note --day DAY --key KEY [--text T]   (journal_view.h)
//   osa_journal export|packet --day DAY [--core NAME|all|public] [--out DIR] [--losses] [--trade ID] [--data DIR]
//       the day's Word file and the trade packets (journal_export.h; journal_export.py's command line)
// Exit 0, 64 bad options. Internal only: nothing here goes to the website.
// ----------------------------------------------------------- //
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <optional>
#include <regex>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "alpaca_data.h"
#include "china_timing.h"
#include "personal_quota.h"
#include "ledger.h"
#include "report.h"
#include "sip_run_csv.h"

namespace jr {
using otr::J;
namespace fs = std::filesystem;

const char *FIRST_DAY = "2026-10-26";
const double DEFAULT_TARGET_PCT = 5.0, DEFAULT_STOP_PCT = 3.0, ATR_TARGET_MULT = 2.5, ATR_STOP_MULT = 1.5, OPEN_MOVE_PCT = 2.0;
const int TRAIL_CLOSES = 2;
const std::vector<std::string> MODES = {"paper", "live", "dry_run", "virtual"};
struct Rule { std::string id, label; std::regex re; };
const std::vector<Rule> &rules() {
    static const std::vector<Rule> R = [] {
        std::vector<std::pair<std::string, std::pair<std::string, std::string>>> raw = {
            {"china_timing", {"China timing entry filter", "^china_timing"}}, {"personal_quota", {"personal quota (news basis / session caps)", "^personal_quota"}},
            {"runner", {"Runner rule", "runner"}}, {"news_gate", {"News gate (bad news)", "^news gate"}}, {"news_only", {"News-only sessions", "^news_only"}},
            {"direction", {"Daily direction bearish", "daily direction is bearish"}}, {"day_score", {"Day trade score too low", "day trade score"}},
            {"session_score", {"Session score too low", "session score"}}, {"ext_stop_rr", {"Extended-hours stop / reward-risk", "extended.hours stop"}},
            {"price_tier", {"Price tier (over $10, not premium)", "^price tier"}}, {"missed", {"Entry state Missed", "entry state missed"}},
            {"below_stop", {"Entry state Below stop", "entry state below stop"}}, {"downtrend", {"Strong downtrend", "strong downtrend"}},
            {"price_range", {"Price outside the range", "^price .* outside"}}, {"positions", {"Too many positions (capacity)", "positions already open or working"}},
            {"cash", {"Not enough settled cash (capacity)", "over the settled cash"}}, {"position_limit", {"Position size limit (capacity)", "position limit"}},
            {"exposure", {"Exposure limit (capacity)", "exposure would pass"}}};
        std::vector<Rule> out;
        for(auto &r : raw) out.push_back({r.first, r.second.first, std::regex(r.second.second, std::regex::icase | std::regex::ECMAScript)});
        return out;
    }();
    return R;
}
const std::set<std::string> CAPACITY = {"positions", "cash", "position_limit", "exposure"};
std::string rule_label(const std::string &id) { for(auto &r : rules()) if(r.id == id) return r.label; return id == "other" ? "Other" : id; }
std::string rule_of(const std::string &reason) {
    for(auto &r : rules()) if(std::regex_search(reason, r.re)) return r.id;
    return "other";
}
std::string core_group(const std::string &acct) {
    if(acct.rfind("core:", 0) == 0) { std::string r = acct.substr(5); return r.substr(0, r.find(':')); }
    return "production";
}
std::string envne(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? std::string(v) : d; }

// ---- JSON as Python writes it
std::string dumps_indent1(const J &v) { std::string o; reg::dump_value(o, v, 0, false); return o; }
void dump_compact(std::string &o, const J &v) {
    switch(v.type()) {
    case J::value_t::object: {
        o += '{';
        bool first = true;
        for(auto it = v.begin(); it != v.end(); ++it) { if(!first) o += ','; first = false; reg::dump_string(o, it.key()); o += ':'; dump_compact(o, it.value()); }
        o += '}';
        return;
    }
    case J::value_t::array: {
        o += '[';
        bool first = true;
        for(auto &x : v) { if(!first) o += ','; first = false; dump_compact(o, x); }
        o += ']';
        return;
    }
    default: reg::dump_value(o, v, 0, false);
    }
}
bool write_file_atomic(const std::string &path, const std::string &text, const std::string &tmp_name = "") {
    std::error_code ec;
    fs::create_directories(fs::path(path).parent_path(), ec);
    std::string tmp = tmp_name.empty() ? path + ".tmp" : tmp_name;
    { std::ofstream o(tmp, std::ios::binary); o << text; if(!o) return false; }
    return std::rename(tmp.c_str(), path.c_str()) == 0;
}
void write_json(const std::string &path, const J &doc) { write_file_atomic(path, dumps_indent1(doc)); }
J read_json(const std::string &path, bool &ok) {
    std::ifstream f(path);
    ok = false;
    if(!f) return J();
    std::stringstream ss;
    ss << f.rdbuf();
    J d;
    ok = reg::loads(ss.str(), d);
    return d;
}

// ---- times
double now_utc() { return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count(); }
// datetime.now(ET).isoformat(timespec='seconds'): 2026-11-18T18:40:00-05:00
std::string now_et_iso() {
    time_t t = time(nullptr);
    struct tm l;
    localtime_r(&t, &l);
    char b[40], z[8];
    strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S", &l);
    strftime(z, sizeof z, "%z", &l);
    std::string zz = z;
    return std::string(b) + zz.substr(0, 3) + ":" + zz.substr(3);
}
std::string today_et() { time_t t = time(nullptr); struct tm l; localtime_r(&t, &l); char b[16]; strftime(b, sizeof b, "%Y-%m-%d", &l); return b; }
std::string add_days(const std::string &day, int n) {
    struct tm t = {};
    strptime(day.c_str(), "%Y-%m-%d", &t);
    t.tm_mday += n; t.tm_hour = 12; t.tm_isdst = -1;
    time_t x = mktime(&t);
    struct tm l;
    localtime_r(&x, &l);
    char b[16];
    strftime(b, sizeof b, "%Y-%m-%d", &l);
    return b;
}
// an ISO time: naive = US Eastern local (ledger_time), 'Z' / offset = that zone; UTC seconds, nullopt when unreadable
std::optional<double> parse_time(const std::string &text, bool naive_is_et) {
    static const std::regex re(R"(^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?(Z|[+-]\d{2}:?\d{2})?$)");
    std::smatch m;
    if(!std::regex_match(text, m, re)) {
        static const std::regex date_only(R"(^(\d{4})-(\d{2})-(\d{2})$)");
        if(!std::regex_match(text, m, date_only)) return std::nullopt;
        struct tm t = {};
        t.tm_year = std::stoi(m[1]) - 1900; t.tm_mon = std::stoi(m[2]) - 1; t.tm_mday = std::stoi(m[3]); t.tm_isdst = -1;
        return naive_is_et ? (double)mktime(&t) : (double)timegm(&t);
    }
    struct tm t = {};
    t.tm_year = std::stoi(m[1]) - 1900; t.tm_mon = std::stoi(m[2]) - 1; t.tm_mday = std::stoi(m[3]);
    t.tm_hour = std::stoi(m[4]); t.tm_min = std::stoi(m[5]); t.tm_sec = m[6].matched ? std::stoi(m[6]) : 0;
    double frac = m[7].matched ? std::stod("0." + m[7].str()) : 0;
    if(!m[8].matched) {
        if(naive_is_et) { t.tm_isdst = -1; return (double)mktime(&t) + frac; }
        return (double)timegm(&t) + frac;
    }
    double base = (double)timegm(&t) + frac;
    std::string z = m[8];
    if(z == "Z") return base;
    int sign = z[0] == '-' ? -1 : 1, hh = std::stoi(z.substr(1, 2)), mm = std::stoi(z.substr(z.size() - 2));
    return base - sign * (hh * 3600 + mm * 60);
}
// aware UTC datetime.isoformat(): 2026-11-17T14:35:00+00:00
std::string utc_iso(double t) {
    time_t x = (time_t)std::floor(t);
    struct tm g;
    gmtime_r(&x, &g);
    char b[40];
    strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S+00:00", &g);
    return b;
}

// ---- the ledgers
std::string account_name(const std::string &api, const std::string &mode, const std::string &core = "", bool night = false) {
    if(!core.empty()) return "core:" + core + (mode == "virtual" ? "" : ":" + mode);
    return (api == "webull" ? mode : api + ":" + mode) + (night ? "-night" : "");
}
std::vector<std::pair<std::string, std::string>> ledgers(const std::string &data, const std::string &day) {
    std::vector<std::pair<std::string, std::string>> out;
    auto modes = [&](const fs::path &trading, const std::string &core) {
        std::error_code ec;
        if(!fs::is_directory(trading, ec)) return;
        std::vector<fs::path> apis;
        for(auto &e : fs::directory_iterator(trading, ec)) if(e.is_directory(ec)) apis.push_back(e.path());
        std::sort(apis.begin(), apis.end());
        for(auto &api : apis) {
            for(auto &m : MODES) { fs::path f = api / m / (day + ".jsonl"); if(fs::is_regular_file(f, ec)) out.push_back({account_name(api.filename().string(), m, core), f.string()}); }
            fs::path f = api / "paper" / "night" / (day + ".jsonl");
            if(fs::is_regular_file(f, ec) && core.empty()) out.push_back({account_name(api.filename().string(), "paper", "", true), f.string()});
        }
    };
    modes(fs::path(data) / "trading", "");
    std::error_code ec;
    fs::path cores = fs::path(data) / "cores";
    if(fs::is_directory(cores, ec)) {
        std::vector<fs::path> cs;
        for(auto &e : fs::directory_iterator(cores, ec)) if(e.is_directory(ec)) cs.push_back(e.path());
        std::sort(cs.begin(), cs.end());
        for(auto &c : cs) modes(c / "trading", c.filename().string());
    }
    return out;
}
J read_ledger(const std::string &path) {
    J out = J::array();
    std::ifstream f(path);
    std::string l;
    while(std::getline(f, l)) { J j; if(reg::loads(l, j) && j.is_object()) out.push_back(j); }
    return out;
}
std::string jstr(const J &o, const char *k) { return o.is_object() && o.contains(k) && o[k].is_string() ? o[k].get<std::string>() : ""; }
J jget(const J &o, const char *k) { return o.is_object() && o.contains(k) ? o[k] : J(); }
std::optional<double> num(const J &v) {
    double d;
    if(v.is_number()) { d = v.get<double>(); return d == d ? std::optional<double>(d) : std::nullopt; }
    if(v.is_string() && reg::py_float_str(v.get<std::string>(), d)) return d == d ? std::optional<double>(d) : std::nullopt;
    return std::nullopt;
}

// ListLevels: the day's archived lists, a ticker's row on the newest list at or before a time
struct ListLevels {
    std::vector<std::pair<std::string, std::string>> files;     // (stamp, path), sorted
    std::map<std::string, std::map<std::string, J>> rows;
    ListLevels(const std::string &data, const std::string &day) {
        std::string stamp = day;
        stamp.erase(std::remove(stamp.begin(), stamp.end(), '-'), stamp.end());
        static const std::regex re(R"(^sip_daytrade_top10(?:_(pre|regular|post))?_(\d{8})_(\d{6})\.csv$)");
        fs::path rep = fs::path(data) / "screeners" / "sip" / "reports";
        std::map<std::string, std::pair<std::string, std::string>> seen;
        for(auto folder : {rep / "archive" / "history", rep / "archive"}) {
            std::error_code ec;
            if(!fs::is_directory(folder, ec)) continue;
            for(auto &e : fs::directory_iterator(folder, ec)) {
                std::string n = e.path().filename().string();
                std::smatch m;
                if(n.find("_" + stamp + "_") == std::string::npos || n.rfind("sip_daytrade_top10", 0) != 0 || !std::regex_match(n, m, re)) continue;
                std::string hhmmss = m[3];
                seen[n] = {day + "T" + hhmmss.substr(0, 2) + ":" + hhmmss.substr(2, 2) + ":" + hhmmss.substr(4), e.path().string()};
            }
        }
        for(auto &kv : seen) files.push_back(kv.second);
        std::sort(files.begin(), files.end());
    }
    const std::map<std::string, J> &read(const std::string &path) {
        auto it = rows.find(path);
        if(it != rows.end()) return it->second;
        std::map<std::string, J> out;
        siprun::Table t;
        std::string err;
        if(siprun::read_csv(path, t, err) && t.has("Ticker")) {
            for(size_t r = 0; r < t.size(); r++) {
                std::string tk = otr::upper(otr::strip(t.cell(r, "Ticker")));
                if(tk.empty() || out.count(tk)) continue;
                J row = J::object();
                for(const char *k : {"Stop_Exit", "Sell_Target_1", "Sell_Target_2", "ATR_14", "Close"}) {
                    double d;
                    if(t.has(k) && reg::py_float_str(otr::strip(t.cell(r, k)), d) && d == d) row[k] = d;
                    else row[k] = nullptr;
                }
                out[tk] = row;
            }
        }
        return rows[path] = out;
    }
    J at(const std::string &ticker, const std::string &when) {
        for(auto it = files.rbegin(); it != files.rend(); ++it) {
            if(!when.empty() && it->first > when.substr(0, 19)) continue;
            auto &rs = read(it->second);
            auto r = rs.find(otr::upper(ticker));
            if(r != rs.end()) {
                J o = J::object();
                for(auto jt = r->second.begin(); jt != r->second.end(); ++jt) if(!jt->is_null()) o[jt.key()] = *jt;
                o["list"] = fs::path(it->second).filename().string();
                return o;
            }
        }
        return J::object();
    }
};

J refusals(const std::string &data, const std::string &day) {
    J out = J::array();
    std::map<std::tuple<std::string, std::string, std::string>, size_t> index;
    ListLevels lists(data, day);
    for(auto &al : ledgers(data, day)) {
        std::map<std::string, J> levels;
        for(auto &j : read_ledger(al.second)) {
            std::string ev = jstr(j, "event"), tk = jstr(j, "ticker");
            if((ev == "entry_levels" || ev == "entry_mode") && !tk.empty() && j.contains("levels") && j["levels"].is_object()) levels[tk] = j["levels"];
            if(ev != "refused" || tk.empty()) continue;
            std::string reason = j.contains("reason") && !j["reason"].is_null() ? otr::py_str(j["reason"]) : "";
            std::string rid = rule_of(reason);
            auto key = std::make_tuple(al.first, tk, rid);
            auto it = index.find(key);
            if(it != index.end()) {
                J &rec = out[it->second];
                rec["times"] = rec["times"].get<long long>() + 1;
                rec["last_time"] = jget(j, "time");
                continue;
            }
            J rec = J::object();
            rec["day"] = day; rec["account"] = al.first; rec["ticker"] = tk; rec["time"] = jget(j, "time"); rec["last_time"] = jget(j, "time");
            rec["rule"] = rid; rec["rule_label"] = rule_label(rid); rec["capacity"] = CAPACITY.count(rid) > 0; rec["reason"] = reason;
            rec["times"] = 1; rec["levels"] = levels.count(tk) ? levels[tk] : J::object();
            J lv = lists.at(tk, jstr(j, "time"));
            if(!lv.empty()) rec["list_levels"] = lv;
            index[key] = out.size();
            out.push_back(rec);
        }
    }
    return out;
}
// {ticker: [accounts]} with an entry buy filled that day
std::map<std::string, std::vector<std::string>> entered(const std::string &data, const std::string &day) {
    std::map<std::string, std::vector<std::string>> out;
    for(auto &al : ledgers(data, day)) {
        std::map<std::string, std::string> coids;
        for(auto &j : read_ledger(al.second)) {
            std::string ev = jstr(j, "event");
            if(ev == "placed") {
                J it = jget(j, "intent");
                if(it.is_object() && jstr(it, "side") == "BUY") coids[it.contains("client_order_id") ? otr::py_str(it["client_order_id"]) : "None"] = jstr(it, "ticker");
            } else if(ev == "status") {
                std::string c = j.contains("client_order_id") ? otr::py_str(j["client_order_id"]) : "None";
                auto q = num(jget(j, "filled_qty"));
                if(coids.count(c) && q && *q > 0) {
                    auto &v = out[coids[c]];
                    if(std::find(v.begin(), v.end(), al.first) == v.end()) v.push_back(al.first);
                }
            }
        }
    }
    return out;
}

// ---- prices
struct Bar { double t; std::string ts; double o, h, l, c; };
std::vector<Bar> bars_of(const J &arr) {
    std::vector<Bar> out;
    if(!arr.is_array()) return out;
    for(auto &b : arr) {
        auto t = parse_time(jstr(b, "t"), false);
        if(!t) continue;
        out.push_back({*t, jstr(b, "t"), num(jget(b, "o")).value_or(0), num(jget(b, "h")).value_or(0), num(jget(b, "l")).value_or(0), num(jget(b, "c")).value_or(0)});
    }
    return out;
}
J fetch_bars(const std::vector<std::string> &syms_in, const std::string &day, const std::string &cache_dir, const std::string &today) {
    std::set<std::string> s(syms_in.begin(), syms_in.end());
    std::vector<std::string> symbols(s.begin(), s.end());
    J out = J::object();
    if(symbols.empty()) return out;
    std::string cache = cache_dir + "/" + day + ".json";
    J have = J::object();
    if(day < today) { bool ok; J h = read_json(cache, ok); if(ok && h.is_object()) have = h; }
    std::vector<std::string> need;
    for(auto &x : symbols) if(!have.contains(x)) need.push_back(x);
    if(!need.empty()) {
        // the day's 4:00-20:00 ET window (not past now)
        struct tm t = {};
        strptime(day.c_str(), "%Y-%m-%d", &t);
        t.tm_hour = 4; t.tm_isdst = -1;
        double start = (double)mktime(&t);
        t.tm_hour = 20; t.tm_isdst = -1;
        double end = std::min((double)mktime(&t), now_utc());
        J got = J::object();
        for(size_t i = 0; i < need.size(); i += 100) {
            otr::mtf_feed::BarsQuery q;
            q.symbols.assign(need.begin() + i, need.begin() + std::min(need.size(), i + 100));
            q.start = utc_iso(start).substr(0, 19) + "Z";
            q.end = utc_iso(end).substr(0, 19) + "Z";
            q.timeout = 20;
            J g = otr::alpaca_data::bars_many(q);
            for(auto it = g.begin(); it != g.end(); ++it) got[it.key()] = it.value();
        }
        for(auto &x : need) have[x] = got.contains(x) && !got[x].is_null() ? got[x] : J::array();
        if(day < today) { std::string o; dump_compact(o, have); write_file_atomic(cache, o, cache_dir + "/" + day + ".tmp"); }
    }
    for(auto &x : symbols) out[x] = have.contains(x) && !have[x].is_null() ? have[x] : J::array();
    return out;
}
struct Five { double t; double o, h, l, c, ema9 = 0; };
std::vector<Five> five(const std::vector<Bar> &bars) {
    std::map<double, Five> out;
    for(auto &b : bars) {
        double k = std::floor(b.t / 300.0) * 300.0;
        auto it = out.find(k);
        if(it == out.end()) out[k] = {k, b.o, b.h, b.l, b.c};
        else { it->second.h = std::max(it->second.h, b.h); it->second.l = std::min(it->second.l, b.l); it->second.c = b.c; }
    }
    std::vector<Five> v;
    for(auto &kv : out) v.push_back(kv.second);
    return v;
}
std::optional<double> atr5_pct(const std::vector<Bar> &before, double ref, size_t n = 14) {
    auto f = five(before);
    if(f.size() < 4 || ref <= 0) return std::nullopt;
    std::vector<double> trs = {f[0].h - f[0].l};
    for(size_t i = 1; i < f.size(); i++) trs.push_back(std::max({f[i].h - f[i].l, std::fabs(f[i].h - f[i - 1].c), std::fabs(f[i].l - f[i - 1].c)}));
    if(trs.size() > n) trs.erase(trs.begin(), trs.end() - n);
    double s = 0;
    for(double x : trs) s += x;
    return 100.0 * (s / trs.size()) / ref;
}
// (target %, stop %, source)
std::tuple<double, double, std::string> bracket(const J &rec, double ref, const std::vector<Bar> &before) {
    std::optional<double> tgt, stop;
    std::string src;
    for(auto &nl : std::vector<std::pair<std::string, J>>{{"trader", rec.contains("levels") && rec["levels"].is_object() ? rec["levels"] : J::object()},
                                                          {"list", rec.contains("list_levels") && rec["list_levels"].is_object() ? rec["list_levels"] : J::object()}}) {
        const J &lv = nl.second;
        std::optional<double> t, s;
        for(const char *k : {"Sell_Target_1", "Sell_Target_2"}) { auto v = num(jget(lv, k)); if(v && *v != 0 && *v > ref) { t = *v; break; } }
        auto se = num(jget(lv, "Stop_Exit"));
        if(se && *se != 0 && 0 < *se && *se < ref) s = *se;
        bool truthy_t1 = otr::py_truthy(jget(lv, "Sell_Target_1")), truthy_se = otr::py_truthy(jget(lv, "Stop_Exit"));
        if(src.empty() && ((t || s) || (nl.first == "trader" && (truthy_t1 || truthy_se)))) src = nl.first;
        if(!tgt && t) tgt = (*t / ref - 1) * 100;
        if(!stop && s) stop = (1 - *s / ref) * 100;
    }
    if(!tgt || !stop) {
        auto a = atr5_pct(before, ref);
        if(a && *a) {
            if(src.empty()) src = "atr";
            if(!tgt) tgt = std::max(DEFAULT_TARGET_PCT, ATR_TARGET_MULT * *a);
            if(!stop) stop = std::min(95.0, std::max(DEFAULT_STOP_PCT, ATR_STOP_MULT * *a));
        }
    }
    return {tgt ? *tgt : DEFAULT_TARGET_PCT, stop ? *stop : DEFAULT_STOP_PCT, src.empty() ? "default" : src};
}
std::tuple<std::string, J, std::string> bracket_result(const std::vector<const Bar *> &after, double ref, double tgt_pct, double stop_pct, double close) {
    double tgt_px = ref * (1 + tgt_pct / 100), stop_px = ref * (1 - stop_pct / 100);
    std::string result = "open";
    J rt;
    for(auto *b : after) {
        bool ht = b->h >= tgt_px, hs = b->l <= stop_px;
        if(hs) { result = "loss"; rt = b->ts; break; }
        if(ht) { result = "win"; rt = b->ts; break; }
    }
    std::string verdict = result == "open" ? (std::fabs(close) < OPEN_MOVE_PCT ? "flat" : close > 0 ? "cost" : "saved") : (result == "win" ? "cost" : "saved");
    return {result, rt, verdict};
}
J trail_exit(const std::vector<Bar> &bars, double at, double ref, double stop_px, int n = TRAIL_CLOSES) {
    auto f = five(bars);
    std::optional<double> ema;
    for(auto &y : f) { ema = ema ? 0.2 * y.c + 0.8 * *ema : y.c; y.ema9 = *ema; }
    double start = std::floor(at / 300.0) * 300.0 + 300;
    std::vector<Five *> held;
    for(auto &y : f) if(y.t >= start) held.push_back(&y);
    if(held.empty() || ref <= 0) return J::object();
    int cnt = 0;
    for(auto *y : held) {
        if(y->l <= stop_px) { double px = std::min(stop_px, y->o); return {{"exit_pct", otr::py_round((px / ref - 1) * 100, 2)}, {"exit_time", utc_iso(y->t)}, {"why", "stop"}}; }
        cnt = y->c < y->ema9 ? cnt + 1 : 0;
        if(cnt >= n) return {{"exit_pct", otr::py_round((y->c / ref - 1) * 100, 2)}, {"exit_time", utc_iso(y->t + 300)}, {"why", std::to_string(n) + " closes under EMA9"}};
    }
    Five *y = held.back();
    return {{"exit_pct", otr::py_round((y->c / ref - 1) * 100, 2)}, {"exit_time", utc_iso(y->t + 300)}, {"why", "last bar"}};
}
J follow_up(const J &rec, const J &bars_j) {
    auto at = parse_time(jstr(rec, "time"), true);
    auto rows = bars_of(bars_j);
    if(!at || rows.empty()) return {{"scored", false}, {"why", "no bars"}};
    std::vector<Bar> before;
    std::vector<const Bar *> after;
    for(auto &b : rows) { if(b.t <= *at) before.push_back(b); else after.push_back(&b); }
    if(after.empty()) return {{"scored", false}, {"why", "no bars after the refusal yet"}};
    double ref = !before.empty() ? before.back().c : after[0]->o;
    if(ref <= 0) return {{"scored", false}, {"why", "no price"}};
    auto br = bracket(rec, ref, before);
    auto pct = [&](double p) { return otr::py_round((p / ref - 1) * 100, 2); };
    double close = pct(after.back()->c);
    auto res = bracket_result(after, ref, std::get<0>(br), std::get<1>(br), close);
    auto old = bracket_result(after, ref, DEFAULT_TARGET_PCT, DEFAULT_STOP_PCT, close);
    double mx = -1e300, mn = 1e300;
    for(auto *b : after) { mx = std::max(mx, b->h); mn = std::min(mn, b->l); }
    J out = J::object();
    out["scored"] = true; out["ref_price"] = otr::py_round(ref, 4); out["max_up_pct"] = pct(mx); out["max_down_pct"] = pct(mn); out["last_pct"] = close;
    out["last_time"] = after.back()->ts; out["target_pct"] = otr::py_round(std::get<0>(br), 2); out["stop_pct"] = otr::py_round(std::get<1>(br), 2);
    out["levels_from"] = std::get<2>(br); out["result"] = std::get<0>(res); out["result_time"] = std::get<1>(res); out["verdict"] = std::get<2>(res);
    out["default_bracket"] = {{"target_pct", DEFAULT_TARGET_PCT}, {"stop_pct", DEFAULT_STOP_PCT}, {"result", std::get<0>(old)}, {"result_time", std::get<1>(old)}, {"verdict", std::get<2>(old)}};
    out["trail"] = trail_exit(rows, *at, ref, ref * (1 - std::get<1>(br) / 100));
    return out;
}

// ---- missed picks
J missed_picks(const std::string &data, const std::string &day, const J &refs, const J &scores) {
    J sessions = J::object();
    if(scores.contains("days") && scores["days"].is_object() && scores["days"].contains(day) && scores["days"][day].is_object())
        sessions = scores["days"][day].value("sessions", J::object());
    auto took = entered(data, day);
    for(auto &kv : entered(data, add_days(day, -1)))
        for(auto &a : kv.second) if(a.size() > 6 && a.compare(a.size() - 6, 6, "-night") == 0) took[kv.first].push_back(a);
    std::map<std::string, std::vector<const J *>> by_ticker;
    for(auto &r : refs) by_ticker[jstr(r, "ticker")].push_back(&r);
    J out = J::array();
    for(const char *phase : {"night", "pre", "regular", "post"}) {
        J s = sessions.is_object() && sessions.contains(phase) && sessions[phase].is_object() ? sessions[phase] : J::object();
        J trades = s.contains("trades") && s["trades"].is_array() ? s["trades"] : J::array();
        for(auto &t : trades) {
            std::string tk = jstr(t, "Ticker");
            if(tk.empty() || took.count(tk)) continue;
            auto why = by_ticker.count(tk) ? by_ticker[tk] : std::vector<const J *>();
            J reasons = J::array();
            std::set<std::string> by;
            for(auto *r : why) {
                J f = r->contains("follow") ? (*r)["follow"] : J::object();
                reasons.push_back({{"account", (*r)["account"]}, {"rule", (*r)["rule"]}, {"rule_label", (*r)["rule_label"]}, {"reason", (*r)["reason"]},
                                   {"time", (*r)["time"]}, {"times", (*r)["times"]}, {"verdict", f.is_object() && f.contains("verdict") ? f["verdict"] : J("")}});
                by.insert(jstr(*r, "account"));
            }
            J rec = J::object();
            rec["day"] = day; rec["phase"] = phase; rec["session"] = s.contains("label") ? s["label"] : J(phase); rec["rank"] = jget(t, "Rank");
            rec["ticker"] = tk; rec["list_outcome"] = jget(t, "Outcome"); rec["list_why"] = jget(t, "Why"); rec["list_entered"] = otr::py_truthy(jget(t, "Entered"));
            rec["list_net_pct"] = jget(t, "Net_Pct"); rec["list_net_dollars"] = jget(t, "Net_Dollars"); rec["reasons"] = reasons;
            rec["refused_by"] = J(std::vector<std::string>(by.begin(), by.end()));
            out.push_back(rec);
        }
    }
    return out;
}

// ---- the scorecard
struct Bucket {
    long long refusals = 0, scored = 0, n_trail = 0;
    std::map<std::string, long long> counts;     // verdicts and default_<verdict>
    double sum_up = 0, sum_last = 0, sum_trail = 0;
    bool has_up = false, has_last = false, has_trail = false;
    std::set<std::pair<std::string, std::string>> missed_keys;
    J misses = J::array();
    bool has_misses = false;
};
J finish(const Bucket &b, const std::string &rid) {
    long long n = b.scored;
    auto c = [&](const std::string &k) { auto it = b.counts.find(k); return it == b.counts.end() ? 0LL : it->second; };
    J out = J::object();
    out["rule"] = rid; out["label"] = rule_label(rid); out["capacity"] = CAPACITY.count(rid) > 0; out["refusals"] = b.refusals; out["scored"] = n;
    out["saved"] = c("saved"); out["cost"] = c("cost"); out["flat"] = c("flat");
    out["avg_max_up_pct"] = n ? J(otr::py_round(b.sum_up / n, 2)) : J();
    out["avg_last_pct"] = n ? J(otr::py_round(b.sum_last / n, 2)) : J();
    out["right_pct"] = n ? J(otr::py_round(100.0 * (c("saved") + c("flat")) / n, 1)) : J();
    out["avg_trail_pct"] = b.n_trail ? J(otr::py_round(b.sum_trail / b.n_trail, 2)) : J();
    out["default_bracket"] = {{"saved", c("default_saved")}, {"cost", c("default_cost")}, {"flat", c("default_flat")}};
    if(b.has_misses) {
        std::vector<J> m(b.misses.begin(), b.misses.end());
        std::stable_sort(m.begin(), m.end(), [](const J &x, const J &y) { return x["max_up_pct"].get<double>() > y["max_up_pct"].get<double>(); });
        if(m.size() > 8) m.resize(8);
        out["biggest_misses"] = m;
    }
    return out;
}
J scorecard(const std::map<std::string, J> &days) {
    std::map<std::string, Bucket> rules_b;
    std::map<std::string, std::map<std::string, Bucket>> per_day;
    std::vector<std::string> day_order;
    for(auto &dr : days) {
        for(auto &r : dr.second) {
            J f = r.contains("follow") && r["follow"].is_object() ? r["follow"] : J::object();
            std::string rid = jstr(r, "rule");
            for(Bucket *b : {&rules_b[rid], &per_day[dr.first][rid]}) {
                b->refusals++;
                if(!otr::py_truthy(jget(f, "scored"))) continue;
                b->scored++;
                b->counts[jstr(f, "verdict")]++;
                b->sum_up += f["max_up_pct"].get<double>();
                b->sum_last += f["last_pct"].get<double>();
                J tr = f.contains("trail") && f["trail"].is_object() && f["trail"].contains("exit_pct") ? f["trail"]["exit_pct"] : J();
                if(!tr.is_null()) { b->n_trail++; b->sum_trail += tr.get<double>(); }
                J db = f.contains("default_bracket") && f["default_bracket"].is_object() ? f["default_bracket"] : J::object();
                std::string old = jstr(db, "verdict");
                if(!old.empty()) b->counts["default_" + old]++;
            }
            if(jstr(f, "verdict") == "cost") {
                Bucket &b = rules_b[rid];
                auto key = std::make_pair(dr.first, jstr(r, "ticker"));
                if(!b.missed_keys.count(key)) {
                    b.missed_keys.insert(key);
                    b.has_misses = true;
                    b.misses.push_back({{"day", dr.first}, {"ticker", r["ticker"]}, {"account", r["account"]}, {"max_up_pct", f["max_up_pct"]}, {"last_pct", f["last_pct"]}});
                }
            }
        }
    }
    std::vector<std::string> order;
    for(auto &r : rules()) order.push_back(r.id);
    order.push_back("other");
    J out = J::object();
    J rl = J::array();
    for(auto &r : order) if(rules_b.count(r)) rl.push_back(finish(rules_b[r], r));
    out["rules"] = rl;
    J dd = J::object();
    for(auto &kv : per_day) {          // per_day in day order (insertion = sorted days)
        J a = J::array();
        for(auto &r : order) if(kv.second.count(r)) a.push_back(finish(kv.second.at(r), r));
        dd[kv.first] = a;
    }
    out["days"] = dd;
    return out;
}

// ---- shadow fields, entry types, trips
const std::vector<std::pair<std::string, std::string>> SHADOW_FIELDS = {
    {"vwap_ext_gt8", "VWAP extension > 8 % (shadow)"}, {"full_size_after_peak", "Full-size entry after the burst peak (shadow)"},
    {"tape_burst", "Tape burst (Alpaca SIP trades, shadow)"}, {"tape_odd_lot_heavy", "Odd lots >= 50 % of prints (Alpaca SIP trades, shadow)"},
    {"toxicity_flag", "Toxicity flag (would have refused, shadow)"}};
J scrub_shadow(const J &sh) {
    if(!sh.is_object()) return sh;
    static const std::set<std::string> NON = {"spread_pct", "spread_trend", "top_of_book_imbalance", "spread_wide", "spread_widening", "tob_ask_heavy", "depth_levels", "ask_wall", "ask_wall_price",
                                              "ask_wall_x", "bid_stack_depth", "depth_liquidity_shares", "thin_stop_liquidity", "wall_absorbed", "wall_pulled", "spoof_suspect_ask",
                                              "spoof_suspect_bid", "pulled_walls_10m", "wall_cancel_ratio", "book_reliability", "book_unreliable"};
    static const std::set<std::string> TAPE = {"tape_avg_size", "tape_odd_lot_share", "tape_prints_per_min", "tape_burst", "tape_odd_lot_heavy", "tape_source"};
    J out = J::object();
    for(auto it = sh.begin(); it != sh.end(); ++it) if(!NON.count(it.key())) out[it.key()] = *it;
    if(jstr(out, "tape_source") != "alpaca") for(auto &k : TAPE) out.erase(k);
    return out;
}
std::map<std::string, std::string> entry_types(const J &records) {
    std::map<std::string, std::string> state, news, slot, out;
    for(auto &r : records) {
        std::string ev = jstr(r, "event");
        std::string t = r.contains("ticker") ? otr::py_str(r["ticker"]) : "None";
        if(ev == "entry_mode") { J rd = jget(r, "reads"); state[t] = rd.is_object() && rd.contains("Entry_State") && otr::py_truthy(rd["Entry_State"]) ? otr::py_str(rd["Entry_State"]) : ""; }
        else if(ev == "news_entry") {
            if(otr::py_truthy(jget(r, "night")) || jstr(r, "entry_type") == "night_news") { out[t] = "night_news"; continue; }
            news[t] = jstr(r, "book") == "news" ? "news_play" : "news_pick";
        } else if(ev == "slot_entry") slot[t] = jstr(r, "slot") == "surge" ? "surge_slot" : "news_slot";
        else if(ev == "entry_levels") {
            if(otr::py_truthy(jget(r, "entry_type"))) { out[t] = otr::py_str(r["entry_type"]); continue; }
            std::string st = state.count(t) ? state[t] : "";
            J lv = jget(r, "levels");
            if(jstr(r, "model") == "candle") out[t] = "candle";
            else if(jstr(r, "model") == "china_timing") out[t] = "china_timing";
            else if(jstr(r, "model") == "runner_hod" || (lv.is_object() && jstr(lv, "Model") == "runner_hod")) out[t] = st.rfind("List runner", 0) == 0 ? "list_runner_hod" : "runner_hod";
            else if(st.rfind("Runner pullback", 0) == 0) out[t] = "runner_pullback";
            else if(slot.count(t)) out[t] = slot[t];
            else if(news.count(t)) out[t] = news[t];
            else if(st.find("(list runner:") != std::string::npos) out[t] = "list_runner_wide";
            else out[t] = "plan_limit";
        }
    }
    return out;
}
std::vector<J> day_rows(const std::string &day, const J &records) {
    return otr::report::day_trades(day, records, J(), osacal::builtin()).trades;
}
J shadow_trips(const std::string &data, const std::string &day) {
    J out = J::array();
    for(auto &al : ledgers(data, day)) {
        J recs;
        std::vector<J> rows;
        try { recs = otr::ledger::read_records(al.second); rows = day_rows(day, recs); } catch(...) { continue; }
        std::map<std::string, J> first;
        std::set<std::string> tox;
        for(auto &j : recs) if(jstr(j, "event") == "toxicity_shadow" && otr::py_truthy(jget(j, "ticker"))) tox.insert(otr::py_str(j["ticker"]));
        for(auto &j : recs) {
            J sh = scrub_shadow(jget(j, "shadow"));
            std::string ev = jstr(j, "event");
            if((ev == "entry_levels" || ev == "news_entry") && otr::py_truthy(jget(j, "ticker")) && sh.is_object()) {
                bool any = false;
                for(auto &f : SHADOW_FIELDS) if(sh.contains(f.first)) any = true;
                if(any && !first.count(otr::py_str(j["ticker"]))) first[otr::py_str(j["ticker"])] = sh;
            }
        }
        for(auto &r : rows) {
            std::string tk = jstr(r, "Ticker");
            J sh = first.count(tk) ? first[tk] : J();
            if(!tox.empty()) { J s2 = sh.is_object() ? sh : J::object(); s2["toxicity_flag"] = tox.count(tk) > 0; sh = s2; }
            if(sh.is_null()) continue;
            J shadow = J::object();
            for(auto &f : SHADOW_FIELDS) shadow[f.first] = sh.contains(f.first) ? sh[f.first] : J();
            out.push_back({{"day", day}, {"account", al.first}, {"ticker", tk}, {"result", jget(r, "Result")}, {"net", otr::py_truthy(jget(r, "Net")) ? r["Net"] : J(0.0)}, {"shadow", shadow}});
        }
    }
    return out;
}
J shadow_stats(const std::vector<const J *> &trips, const std::string &key) {
    std::vector<const J *> known, flag, rest;
    for(auto *t : trips) { std::string res = jstr(*t, "result"); if((res == "Win" || res == "Loss") && !(*t)["shadow"][key].is_null()) known.push_back(t); }
    for(auto *t : known) (otr::py_truthy((*t)["shadow"][key]) ? flag : rest).push_back(t);
    auto lost = [](const std::vector<const J *> &ts) { long long n = 0; for(auto *t : ts) if(jstr(*t, "result") == "Loss") n++; return n; };
    // round(sum(...), 2): the empty sum is Python's int 0
    auto pnl = [](const std::vector<const J *> &ts) -> J { if(ts.empty()) return J(0LL); std::vector<double> v; for(auto *t : ts) v.push_back((*t)["net"].get<double>()); return J(otr::py_round(otr::py_sum(v), 2)); };
    long long open = 0, unknown = 0;
    for(auto *t : trips) { std::string res = jstr(*t, "result"); if(res != "Win" && res != "Loss") open++; else if((*t)["shadow"][key].is_null()) unknown++; }
    J o = J::object();
    o["trips"] = known.size(); o["flagged"] = flag.size(); o["flagged_lost"] = lost(flag);
    o["flagged_lost_pct"] = flag.empty() ? J() : J(otr::py_round(100.0 * lost(flag) / flag.size(), 1));
    o["pnl_flagged"] = pnl(flag); o["unflagged"] = rest.size();
    o["unflagged_lost_pct"] = rest.empty() ? J() : J(otr::py_round(100.0 * lost(rest) / rest.size(), 1));
    o["pnl_unflagged"] = pnl(rest); o["open"] = open; o["unknown"] = unknown;
    return o;
}
J shadow_card(const std::map<std::string, J> &days) {
    std::vector<const J *> every;
    for(auto &kv : days) for(auto &t : kv.second) every.push_back(&t);
    J fields = J::array();
    for(auto &f : SHADOW_FIELDS) {
        J dd = J::object();
        for(auto &kv : days) {
            if(kv.second.empty()) continue;
            std::vector<const J *> ts;
            for(auto &t : kv.second) ts.push_back(&t);
            dd[kv.first] = shadow_stats(ts, f.first);
        }
        fields.push_back({{"field", f.first}, {"label", f.second}, {"to_date", shadow_stats(every, f.first)}, {"days", dd}});
    }
    return {{"fields", fields}};
}
std::vector<std::string> all_days(const std::string &first, const std::string &last) {
    std::vector<std::string> out;
    for(std::string d = first; d <= last; d = add_days(d, 1)) out.push_back(d);
    return out;
}
// Python's round(sum([]), 2) is the int 0: the shared C++ graduation / quota stats give 0.0 for an empty set
void int_zero_if_empty(J &o, const char *value_key, const std::vector<const char *> &count_keys) {
    if(!o.is_object() || !o.contains(value_key) || !o[value_key].is_number_float() || o[value_key].get<double>() != 0.0) return;
    for(auto k : count_keys) if(!o.contains(k) || !o[k].is_number() || o[k].get<double>() != 0) return;
    o[value_key] = 0LL;
}
void fix_quota_zero(J &card) {
    if(!card.is_object()) return;
    for(auto it = card.begin(); it != card.end(); ++it) {
        if(!it->is_object()) continue;
        for(auto jt = it->begin(); jt != it->end(); ++jt) if(jt->is_object()) int_zero_if_empty(*jt, "pnl", {"n"});
    }
}
J graduation_card(const std::string &data, const std::string &first, const std::string &last) {
    J trips = J::array();
    for(auto &day : all_days(first, last))
        for(auto &al : ledgers(data, day)) {
            if(core_group(al.first) != "china_timing") continue;
            try {
                J recs = otr::ledger::read_records(al.second);
                auto rows = day_rows(day, recs);
                auto types = entry_types(recs);
                for(auto &r : rows) {
                    std::string tk = jstr(r, "Ticker");
                    if(types.count(tk) && types[tk] == "china_timing")
                        trips.push_back({{"day", day}, {"ticker", tk}, {"result", jget(r, "Result")}, {"net", otr::py_truthy(jget(r, "Net")) ? r["Net"] : J(0.0)},
                                         {"cost", otr::py_truthy(jget(r, "Cost")) ? r["Cost"] : J(0.0)}});
                }
            } catch(...) {}
        }
    J g = otr::china_timing::graduation(trips, 100, 90.0, 0.0);
    int_zero_if_empty(g, "net", {"trades", "open"});
    g["first"] = first; g["last"] = last;
    std::set<std::string> ds;
    for(auto &t : trips) ds.insert(jstr(t, "day"));
    g["days"] = J(std::vector<std::string>(ds.begin(), ds.end()));
    return {{"china_timing", g}};
}
J quota_card(const std::string &data, const std::string &first, const std::string &last) {
    J trips = J::array();
    for(auto &day : all_days(first, last))
        for(auto &al : ledgers(data, day)) {
            if(core_group(al.first) != otr::personal_quota::quota_core()) continue;
            try {
                J recs = otr::ledger::read_records(al.second);
                auto rows = day_rows(day, recs);
                std::map<std::string, J> tags;
                for(auto &r : recs) if(jstr(r, "event") == "entry_levels" && otr::py_truthy(jget(r, "quota"))) { std::string tk = r.contains("ticker") ? otr::py_str(r["ticker"]) : "None"; if(!tags.count(tk)) tags[tk] = r["quota"]; }
                for(auto &r : rows) {
                    std::string tk = jstr(r, "Ticker");
                    if(!tags.count(tk)) continue;
                    J q = tags[tk];
                    trips.push_back({{"day", day}, {"ticker", tk}, {"session", jget(q, "session")}, {"forced", otr::py_truthy(jget(q, "forced"))}, {"basis", jget(q, "basis")},
                                     {"result", jget(r, "Result")}, {"net", otr::py_truthy(jget(r, "Net")) ? r["Net"] : J(0.0)}});
                }
            } catch(...) {}
        }
    if(trips.empty()) return J::object();
    J card = otr::personal_quota::scorecard(trips);
    fix_quota_zero(card);
    std::set<std::string> ds;
    for(auto &t : trips) ds.insert(jstr(t, "day"));
    card["first"] = first; card["last"] = last; card["days"] = J(std::vector<std::string>(ds.begin(), ds.end())); card["trades"] = trips.size();
    return {{otr::personal_quota::quota_core(), card}};
}

}  // namespace jr

#include "loss_review.h"

namespace jr {
// the day's loss review (loss_review.h) and its summary for the scorecard; best effort
J loss_summary(const std::string &data, const std::string &day, const std::string &cache_dir) {
    try {
        auto recs = lr::review(data, day, cache_dir);
        J s = lr::summary(recs);
        J out = {{"day", day}};
        for(auto it = s.begin(); it != s.end(); ++it) out[it.key()] = *it;
        return out;
    } catch(const std::exception &e) {
        std::printf("loss review %s: failed (%s)\n", day.c_str(), e.what());
        return {{"day", day}, {"error", std::string(e.what()).substr(0, 200)}};
    }
}

double ledgers_mtime(const std::string &data, const std::string &day, const std::string &today_local) {
    double m = 0;
    struct stat st;
    for(auto &al : ledgers(data, day)) if(stat(al.second.c_str(), &st) == 0) m = std::max(m, (double)st.st_mtim.tv_sec + st.st_mtim.tv_nsec / 1e9);
    std::string sc = data + "/screeners/sip/validation/sip_session_scores.json";
    if(day >= add_days(today_local, -3) && stat(sc.c_str(), &st) == 0) m = std::max(m, (double)st.st_mtim.tv_sec + st.st_mtim.tv_nsec / 1e9);
    return m;
}
// publish each result file the destination lacks or has older / of another size (the mtime is kept)
int publish(const std::string &out, const std::string &dest) {
    int n = 0;
    std::vector<std::string> files;
    if(fs::is_regular_file(out + "/scorecard.json")) files.push_back("scorecard.json");
    for(const char *sub : {"refusals", "missed"}) {
        std::error_code ec;
        std::vector<std::string> v;
        for(auto &e : fs::directory_iterator(out + "/" + sub, ec)) { std::string nm = e.path().filename().string(); if(e.is_regular_file() && nm.size() > 5 && nm.compare(nm.size() - 5, 5, ".json") == 0) v.push_back(std::string(sub) + "/" + nm); }
        std::sort(v.begin(), v.end());
        files.insert(files.end(), v.begin(), v.end());
    }
    for(auto &rel : files) {
        std::string src = out + "/" + rel, dst = dest + "/" + rel;
        struct stat a, b;
        if(stat(src.c_str(), &a) != 0) continue;
        if(stat(dst.c_str(), &b) == 0 && b.st_size == a.st_size && b.st_mtim.tv_sec == a.st_mtim.tv_sec) continue;
        std::error_code ec;
        fs::create_directories(fs::path(dst).parent_path(), ec);
        std::string tmp = (fs::path(dst).parent_path() / ("." + fs::path(dst).filename().string() + ".tmp-" + std::to_string(getpid()))).string();
        fs::copy_file(src, tmp, fs::copy_options::overwrite_existing, ec);
        if(ec) { std::printf("publish %s: %s\n", fs::path(src).filename().string().c_str(), ec.message().c_str()); continue; }
        struct timespec ts[2] = {a.st_atim, a.st_mtim};
        utimensat(AT_FDCWD, tmp.c_str(), ts, 0);
        int fd = open(tmp.c_str(), O_RDONLY);
        if(fd >= 0) { fsync(fd); close(fd); }
        if(std::rename(tmp.c_str(), dst.c_str()) != 0) { std::printf("publish %s: rename failed\n", rel.c_str()); continue; }
        int dfd = open(fs::path(dst).parent_path().c_str(), O_RDONLY | O_DIRECTORY);
        if(dfd >= 0) { fsync(dfd); close(dfd); }
        n++;
    }
    return n;
}

J run(const std::string &first, std::string last, const std::string &data, const std::string &out, const std::string &publish_to) {
    std::string today = today_et();
    if(last.empty()) last = today;
    bool ok;
    J scores = read_json(data + "/screeners/sip/validation/sip_session_scores.json", ok);
    if(!ok || !scores.is_object()) scores = J::object();
    std::map<std::string, J> days;
    std::string today_local = today;
    for(auto &day : all_days(first, last)) {
        J refs = refusals(data, day);
        bool has_list = scores.contains("days") && scores["days"].is_object() && scores["days"].contains(day);
        if(refs.empty() && !has_list) continue;
        std::string done = out + "/refusals/" + day + ".json", kept = done;
        if(!fs::is_regular_file(done) && !publish_to.empty()) kept = publish_to + "/refusals/" + day + ".json";
        struct stat st;
        if(day < today && stat(kept.c_str(), &st) == 0 && S_ISREG(st.st_mode) && ((double)st.st_mtim.tv_sec + st.st_mtim.tv_nsec / 1e9) > ledgers_mtime(data, day, today_local)) {
            J d = read_json(kept, ok);
            if(ok && d.is_object() && d.contains("refusals")) { days[day] = d["refusals"]; continue; }
        }
        auto t0 = std::chrono::steady_clock::now();
        J bars = J::object();
        std::string err;
        try {
            std::vector<std::string> syms;
            for(auto &r : refs) syms.push_back(jstr(r, "ticker"));
            bars = fetch_bars(syms, day, out + "/bars", today);
        } catch(const std::exception &e) {
            bars = J::object();
            err = (std::string(dynamic_cast<const otr::alpaca_data::BarsError *>(&e) ? "BarsError" : "Exception") + ": " + e.what()).substr(0, 200);
        }
        for(auto &r : refs) r["follow"] = follow_up(r, bars.contains(jstr(r, "ticker")) ? bars[jstr(r, "ticker")] : J());
        days[day] = refs;
        write_json(done, {{"day", day}, {"updated", now_et_iso()}, {"bars_error", err}, {"refusals", refs}});
        write_json(out + "/missed/" + day + ".json", {{"day", day}, {"picks", missed_picks(data, day, refs, scores)}});
        long long scored = 0;
        for(auto &r : refs) if(otr::py_truthy(r["follow"]["scored"])) scored++;
        double secs = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        std::printf("%s: %zu refusals, %lld scored%s in %.1f s\n", day.c_str(), refs.size(), scored, err.empty() ? "" : (" (" + err + ")").c_str(), secs);
    }
    J card = scorecard(days);
    std::map<std::string, J> sdays;
    for(auto &day : all_days(first, last)) {
        try { sdays[day] = shadow_trips(data, day); }
        catch(const std::exception &e) { std::printf("%s: shadow fields not scored (%s)\n", day.c_str(), e.what()); }
    }
    std::set<std::string> groups;
    for(auto &kv : days) for(auto &r : kv.second) groups.insert(core_group(jstr(r, "account")));
    for(auto &kv : sdays) for(auto &t : kv.second) groups.insert(core_group(jstr(t, "account")));
    J gj = J::object();
    for(auto &g : groups) {
        std::map<std::string, J> sub;
        for(auto &kv : days) { J a = J::array(); for(auto &r : kv.second) if(core_group(jstr(r, "account")) == g) a.push_back(r); sub[kv.first] = a; }
        gj[g] = scorecard(sub);
    }
    card["groups"] = gj;
    card["shadow"] = shadow_card(sdays);
    for(auto &g : groups) {
        std::map<std::string, J> sub;
        for(auto &kv : sdays) { J a = J::array(); for(auto &t : kv.second) if(core_group(jstr(t, "account")) == g) a.push_back(t); sub[kv.first] = a; }
        card["groups"][g]["shadow"] = shadow_card(sub);
    }
    card["updated"] = now_et_iso(); card["first"] = first; card["last"] = last; card["target_pct_default"] = DEFAULT_TARGET_PCT; card["stop_pct_default"] = DEFAULT_STOP_PCT;
    try {
        card["graduation"] = graduation_card(data, first, last);
        for(auto it = card["graduation"].begin(); it != card["graduation"].end(); ++it) {
            const J &g = it.value();
            if(card["groups"].contains(it.key()) || otr::py_truthy(jget(g, "trades")) || otr::py_truthy(jget(g, "open"))) {
                if(!card["groups"].contains(it.key())) card["groups"][it.key()] = scorecard({});
                card["groups"][it.key()]["graduation"] = g;
            }
            std::printf("%s\n", otr::china_timing::graduation_text(g).c_str());
        }
    } catch(const std::exception &e) { std::printf("graduation not scored (%s)\n", e.what()); }
    try {
        card["quota"] = quota_card(data, first, last);
        for(auto it = card["quota"].begin(); it != card["quota"].end(); ++it) {
            if(!card["groups"].contains(it.key())) card["groups"][it.key()] = scorecard({});
            card["groups"][it.key()]["quota"] = it.value();
            std::printf("%s quota: %s\n", it.key().c_str(), otr::personal_quota::scorecard_text(it.value()).c_str());
        }
    } catch(const std::exception &e) { std::printf("quota not scored (%s)\n", e.what()); }
    card["losses"] = loss_summary(data, last, out + "/bars");
    write_json(out + "/scorecard.json", card);
    if(!publish_to.empty()) { int n = publish(out, publish_to); if(n) std::printf("published %d file(s) to %s\n", n, publish_to.c_str()); }
    return card;
}
}  // namespace jr

#include "journal_export.h"
#include "journal_view.h"

int main(int argc, char **argv) {
    using namespace jr;
    if(envne("TZ").empty()) setenv("TZ", "America/New_York", 1);
    tzset();
    // the Word export and the trade packets (journal_export.h; automate/osa_journal_export.sh)
    if(argc >= 2 && (std::string(argv[1]) == "export" || std::string(argv[1]) == "packet")) return jx::main(argc, argv);
    // the OSA Journal window's data and notes (journal_view.h)
    if(argc >= 2 && std::string(argv[1]) == "view") return jv::view_main(argc, argv);
    if(argc >= 2 && std::string(argv[1]) == "totals") return jv::totals_main(argc, argv);
    if(argc >= 2 && std::string(argv[1]) == "note") return jv::note_main(argc, argv);
    if(argc >= 2 && std::string(argv[1]) == "loss-review") {
        std::string day = today_et(), data, cache;
        bool force = false;
        for(int i = 2; i < argc; i++) {
            std::string a = argv[i];
            if(a == "--day" && i + 1 < argc) day = argv[++i];
            else if(a == "--data" && i + 1 < argc) data = argv[++i];
            else if(a == "--cache" && i + 1 < argc) cache = argv[++i];
            else if(a == "--force") force = true;
            else { std::fprintf(stderr, "osa_journal loss-review: bad option %s\n", a.c_str()); return 64; }
        }
        std::string root = data.empty() ? envne("OSA_DATA", envne("OSAdata", envne("HOME") + "/osa_data")) : data;
        if(cache.empty()) cache = envne("OSAvar", root + "/var") + "/osa_monitor/journal/bars";
        auto recs = lr::review(root, day, cache, force);
        J s = lr::summary(recs);
        std::printf("%s: %s losses, $%s -> %s\n", day.c_str(), lr::pyv(s["losses"]).c_str(), lr::fmt_money(s["pnl"].get<double>()).c_str(), (root + "/journal/losses/" + day + ".md").c_str());
        return 0;
    }
    std::string first = FIRST_DAY, last, data, out, publish_to;
    bool no_publish = false;
    long loop = 0;
    for(int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto val = [&](std::string &v) { if(i + 1 >= argc) return false; v = argv[++i]; return true; };
        bool ok = true;
        if(a == "--from") ok = val(first);
        else if(a == "--to") ok = val(last);
        else if(a == "--data") ok = val(data);
        else if(a == "--out") ok = val(out);
        else if(a == "--publish-to") ok = val(publish_to);
        else if(a == "--no-publish") no_publish = true;
        else if(a == "--loop") { std::string v; ok = val(v) && !v.empty() && std::all_of(v.begin(), v.end(), ::isdigit); if(ok) loop = std::stol(v); }
        else if(a == "-h" || a == "--help") { std::printf("usage: osa_journal [--from DAY] [--to DAY] [--data DIR] [--out DIR] [--publish-to DIR] [--no-publish] [--loop N]\n"); return 0; }
        else ok = false;
        if(!ok) { std::fprintf(stderr, "osa_journal: bad option %s\n", a.c_str()); return 64; }
    }
    std::string root = data.empty() ? envne("OSA_DATA", envne("OSAdata", envne("HOME") + "/osa_data")) : data;
    std::string var = envne("OSAvar", root + "/var");
    std::string jdir = var + "/osa_monitor/journal";
    std::string dbj = envne("OSAdb").empty() ? root + "/db/journal" : envne("OSAdb") + "/journal";
    bool out_given = !out.empty();
    if(!out_given && publish_to.empty()) publish_to = data.empty() ? dbj : data + "/db/journal";
    if(out.empty()) out = jdir;
    if(no_publish) publish_to.clear();
    setvbuf(stdout, nullptr, _IOLBF, 0);
    while(true) {
        J card = run(first, last, root, out, publish_to);
        std::printf("scorecard: %zu rules, updated %s\n", card["rules"].size(), card["updated"].get<std::string>().c_str());
        if(loop <= 0) return 0;
        sleep((unsigned)loop);
    }
}
