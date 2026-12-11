// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 12/02/2026
// Date Last Modified: 12/02/2026
// Copyright (c) 2001-2026 DataReel Software Development
// ----------------------------------------------------------- //
/*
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
// osa_trade_status: the current SIP, TAM and FAM trading status of every core, on the command line (personal 12/02:
// "a command line tool in osa_prod that allows me to get the current status on SIP, TAM, and FAM trading listing all
// cores", like the 8:39 AM pre-market update). Read only: it reads the ledgers, the account files, the managers'
// state files and the AI traders' agent folders. No broker call, no lock, nothing written.
//
//   osa_trade_status [--brief] [--core NAME] [--model sip|tam|fam] [--day YYYY-MM-DD] [--now T] [--stale MIN]
//                    [--data DIR]
//
// What it prints:
//   the overall health: is every manager running, did every SIP core cycle in the last --stale minutes (default 10)
//   in its trading hours (04:00-20:00 ET on a trading day), any error records in today's ledgers, any manager run
//   that ended with a non-zero exit code today;
//   a one-line summary per core (the 8:39 AM style);
//   then per core: P/L today (realized + open at the last bar or quote), fills (side, shares, price, time), open
//   positions, orders placed / working / filled, the AI trader's run count, cost and its current plan, and the
//   refusal reasons (grouped, the most common first) when it did not trade.
// SIP cores: PROD (the main data folder, paper; live too when it has a ledger) and every core in
// cores/registry.json (cores/<core>/trading/<api>/<run_mode>/<day>.jsonl; the night session's ledger
// night/<evening>.jsonl when it has fills). TAM / FAM: the cores in etc/osa_hold_manager/<model>.json
// (cores/hold/<model>/<core>/trading/<api>/<mode>/{account.json, hold_<model>/book.json, hold_<model>/<day>.jsonl}).
// --brief: the health lines and the one-line summaries only. --core: one core (PROD, main or a core name).
// --model: one section. --day: a past day (the health checks are skipped). --now: YYYY-MM-DDTHH:MM (US Eastern) or
// a Unix time (the tests). --data: the data folder (default $OSA_DATA, $OSAdata, ~/osa_data).
// Exit: 0 healthy, 1 a problem was found (a stopped manager, a core not cycling, an error), 64 bad options.
// ----------------------------------------------------------- //
#include <signal.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "ledger.h"

namespace ts {
using otr::J;
namespace fs = std::filesystem;
namespace ledger = otr::ledger;

// ---- small helpers ----
std::string envne(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? std::string(v) : d; }
std::string read_text(const std::string &p) { std::ifstream in(p, std::ios::binary); std::stringstream ss; ss << in.rdbuf(); return ss.str(); }
J read_json(const std::string &p) {
    std::string t = read_text(p);
    if(t.empty()) return J();
    try { return J::parse(t); } catch(...) { return J(); }
}
J read_lines(const std::string &p) {      // a JSON-lines file; a bad line is skipped
    J out = J::array();
    std::ifstream in(p);
    std::string l;
    while(std::getline(in, l)) {
        if(l.find_first_not_of(" \t\r") == std::string::npos) continue;
        try { out.push_back(J::parse(l)); } catch(...) {}
    }
    return out;
}
double jnum(const J &j, const char *k, double d = 0) {
    if(!j.is_object() || !j.contains(k)) return d;
    const J &v = j[k];
    if(v.is_number()) return v.get<double>();
    if(v.is_string()) { try { return std::stod(v.get<std::string>()); } catch(...) {} }
    return d;
}
std::string jstr(const J &j, const char *k) {
    if(!j.is_object() || !j.contains(k)) return "";
    const J &v = j[k];
    return v.is_string() ? v.get<std::string>() : (v.is_null() ? "" : v.dump());
}
bool exists(const std::string &p) { std::error_code ec; return fs::exists(p, ec); }

std::string commas(double v, int nd) {
    char b[64];
    snprintf(b, sizeof b, "%.*f", nd, std::fabs(v));
    std::string s = b, frac;
    size_t dot = s.find('.');
    if(dot != std::string::npos) { frac = s.substr(dot); s = s.substr(0, dot); }
    std::string o;
    for(size_t i = 0; i < s.size(); i++) { if(i && (s.size() - i) % 3 == 0) o += ','; o += s[i]; }
    return o + frac;
}
std::string money(double v) { if(std::fabs(v) < 0.005) return "$0.00"; return std::string(v < 0 ? "-" : "+") + "$" + commas(v, 2); }
std::string dollars(double v) { return std::string(v < 0 ? "-" : "") + "$" + commas(v, 2); }
std::string price(double v) { char b[32]; snprintf(b, sizeof b, v < 1 ? "%.4f" : "%.2f", v); return b; }
std::string qty(double v) { char b[32]; if(std::fabs(v - std::round(v)) < 1e-9) snprintf(b, sizeof b, "%.0f", v); else snprintf(b, sizeof b, "%.4g", v); return b; }
std::string clip(std::string s, size_t n) {
    for(auto &c : s) if(c == '\n' || c == '\r' || c == '\t') c = ' ';
    if(s.size() <= n) return s;
    return s.substr(0, n - 3) + "...";
}
std::string clock_of(const std::string &iso) { return iso.size() >= 16 ? iso.substr(11, 5) : "?"; }
std::string join(const std::vector<std::string> &v, const std::string &sep) {
    std::string o;
    for(size_t i = 0; i < v.size(); i++) { if(i) o += sep; o += v[i]; }
    return o;
}

// ---- the clock (US Eastern; the wrapper sets TZ) ----
struct Et { long long epoch = 0; std::string day, hm, iso, utc; int minute = 0, wday = 0; };   // wday 0 = Sunday
Et et_of(long long secs) {
    time_t t = (time_t)secs;
    struct tm l;
    localtime_r(&t, &l);
    Et e;
    e.epoch = secs;
    char b[32];
    strftime(b, sizeof b, "%Y-%m-%d", &l); e.day = b;
    strftime(b, sizeof b, "%H:%M", &l); e.hm = b;
    strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S", &l); e.iso = b;
    struct tm g;
    gmtime_r(&t, &g);
    strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S", &g); e.utc = b;
    e.minute = l.tm_hour * 60 + l.tm_min;
    e.wday = l.tm_wday;
    return e;
}
bool parse_now(const std::string &s, long long &out) {
    if(!s.empty() && s.find_first_not_of("0123456789") == std::string::npos) { out = std::stoll(s); return true; }
    struct tm l{};
    int y, mo, d, h = 0, mi = 0, se = 0;
    if(sscanf(s.c_str(), "%d-%d-%dT%d:%d:%d", &y, &mo, &d, &h, &mi, &se) < 5 && sscanf(s.c_str(), "%d-%d-%d %d:%d:%d", &y, &mo, &d, &h, &mi, &se) < 5) return false;
    l.tm_year = y - 1900; l.tm_mon = mo - 1; l.tm_mday = d; l.tm_hour = h; l.tm_min = mi; l.tm_sec = se; l.tm_isdst = -1;
    out = (long long)mktime(&l);
    return true;
}
std::string add_days(const std::string &day, int n) {
    struct tm l{};
    sscanf(day.c_str(), "%d-%d-%d", &l.tm_year, &l.tm_mon, &l.tm_mday);
    l.tm_year -= 1900; l.tm_mon -= 1; l.tm_mday += n; l.tm_hour = 12; l.tm_isdst = -1;
    mktime(&l);
    char b[16];
    strftime(b, sizeof b, "%Y-%m-%d", &l);
    return b;
}
long long epoch_of_iso(const std::string &iso) { long long e = 0; return parse_now(iso.substr(0, 19), e) ? e : 0; }
std::string ago(long long secs) {
    if(secs < 0) secs = 0;
    if(secs < 90) return std::to_string(secs) + " s ago";
    if(secs < 2 * 3600) return std::to_string(secs / 60) + " min ago";
    if(secs < 48 * 3600) return std::to_string(secs / 3600) + " h ago";
    return std::to_string(secs / 86400) + " days ago";
}
std::string session_of(int m) {
    if(m < 4 * 60) return "overnight";
    if(m < 9 * 60 + 30) return "pre-market";
    if(m < 16 * 60) return "regular session";
    if(m < 20 * 60) return "after hours";
    return "night session";
}
bool pid_alive(long long pid) { return pid > 0 && (kill((pid_t)pid, 0) == 0 || errno == EPERM); }

// ---- options ----
struct Opts {
    std::string data, etc, var, core, model, day;
    bool brief = false, today = true;
    int stale_min = 10;
    Et now;
    std::set<std::string> holidays;
    bool trading_day = true;
};

// ---- ledgers ----
struct Fill { std::string time, ticker, side, purpose; double qty = 0, px = 0; };
std::vector<Fill> fills_of(const J &records) {
    std::map<std::string, J> orders;
    std::map<std::string, double> done;
    std::vector<Fill> out;
    for(const auto &r : records) {
        std::string ev = jstr(r, "event");
        if(ev == "placed" && r.contains("intent") && r["intent"].is_object()) {
            orders[jstr(r["intent"], "client_order_id")] = r["intent"];
        } else if(ev == "status") {
            std::string cid = jstr(r, "client_order_id");
            double q = jnum(r, "filled_qty");
            if(!r.contains("filled_price") || !r["filled_price"].is_number()) continue;
            double prev = done.count(cid) ? done[cid] : 0;
            if(q - prev <= 1e-9) continue;
            done[cid] = q;
            Fill f;
            f.time = jstr(r, "time"); f.qty = q - prev; f.px = r["filled_price"].get<double>();
            f.ticker = jstr(r, "ticker");
            auto it = orders.find(cid);
            if(it != orders.end()) {
                f.side = jstr(it->second, "side"); f.purpose = jstr(it->second, "purpose");
                if(f.ticker.empty()) f.ticker = jstr(it->second, "ticker");
            }
            out.push_back(f);
        }
    }
    return out;
}
J records_until(const std::string &path, const Opts &o) {
    J out = J::array();
    if(!exists(path)) return out;
    J all = ledger::Writer::read_records_py(path);
    for(auto &r : all) { std::string t = jstr(r, "time"); if(!o.today || t.empty() || t.substr(0, 19) <= o.now.iso) out.push_back(r); }
    return out;
}

// the last SIP quote tick per ticker (screeners/sip/quotes/<day>.csv: Time,Ticker,Price,Volume)
std::map<std::string, double> quotes_for(const std::string &data, const std::string &day, const std::string &upto) {
    std::map<std::string, double> q;
    std::ifstream in(data + "/screeners/sip/quotes/" + day + ".csv");
    std::string l;
    if(!std::getline(in, l)) return q;
    while(std::getline(in, l)) {
        std::vector<std::string> v;
        std::stringstream ss(l);
        std::string x;
        while(std::getline(ss, x, ',')) v.push_back(x);
        if(v.size() < 3 || v[0].size() < 19) continue;
        if(v[0].substr(0, 19) > upto) continue;
        try { q[v[1]] = std::stod(v[2]); } catch(...) {}
    }
    return q;
}
// the last close in a trader's 1-minute bar cache (<var>/osa_sip/cache/bars1m/<day>/<SYM>.json, times in UTC)
bool bar_price(const std::string &var, const std::string &day, const std::string &sym, const std::string &upto_utc, double &px) {
    J bars = read_json(var + "/osa_sip/cache/bars1m/" + day + "/" + sym + ".json");
    if(!bars.is_array()) return false;
    bool found = false;
    for(auto &b : bars) {
        std::string t = jstr(b, "t");
        if(t.size() < 19 || t.substr(0, 19) > upto_utc || !b.contains("c") || !b["c"].is_number()) continue;
        px = b["c"].get<double>();
        found = true;
    }
    return found;
}

// refusal reasons grouped: the parenthesized parts and the numbers dropped, so "list runner (+14%): no break of the
// session high 6.44" and "... (+150%): ... 3" are one reason
std::string reason_key(const std::string &r) {
    std::string s;
    int depth = 0;
    for(char c : r) {
        if(c == '(') { depth++; continue; }
        if(c == ')') { if(depth) depth--; continue; }
        if(!depth) s += c;
    }
    std::stringstream ss(s);
    std::string w;
    std::vector<std::string> keep;
    while(ss >> w) {
        size_t i = w.find_first_not_of("+-$~<>=");
        if(i == std::string::npos || isdigit((unsigned char)w[i])) {   // a number or a lone operator   // a number (keep a trailing colon)
            if(w.back() == ':' && !keep.empty()) keep.back() += ":";
            continue;
        }
        keep.push_back(w);
    }
    std::string o = join(keep, " ");
    size_t p;
    while((p = o.find(" :")) != std::string::npos) o.erase(p, 1);
    return o.empty() ? r : o;
}
struct Reasons {
    long long total = 0;
    std::map<std::string, long long> count;
    std::map<std::string, std::string> example;
    std::set<std::string> tickers;
    void add(const std::string &ticker, const std::string &reason) {
        if(reason.empty()) return;
        total++;
        std::string k = reason_key(reason);
        count[k]++;
        example[k] = (ticker.empty() ? "" : ticker + ": ") + reason;
        if(!ticker.empty()) tickers.insert(ticker);
    }
    std::vector<std::pair<std::string, long long>> top(size_t n) const {
        std::vector<std::pair<std::string, long long>> v(count.begin(), count.end());
        std::stable_sort(v.begin(), v.end(), [](auto &a, auto &b) { return a.second > b.second; });
        if(v.size() > n) v.resize(n);
        return v;
    }
};

// ---- the AI trader ----
struct Agent {
    bool configured = false, enabled = false, killed = false;
    std::string model, windows;
    int every = 0;
    double cap = 0;
    long long runs = 0, failed = 0;
    double cost = 0;
    std::string last_time, last_error;
    int last_rc = 0;
    std::string plan_time, plan_reason;
    std::vector<std::string> plan_entries;
};
std::string stamp_time(const std::string &name) {   // trade_plan_20261202_085119.json -> 08:51
    size_t u = name.rfind('_');
    if(u == std::string::npos || name.size() < u + 5) return "?";
    return name.substr(u + 1, 2) + ":" + name.substr(u + 3, 2);
}
Agent load_agent(const J &cfg, const std::string &root, const std::string &day_dir) {
    Agent a;
    if(cfg.is_object()) {
        a.configured = true;
        a.enabled = cfg.contains("enabled") && cfg["enabled"].is_boolean() && cfg["enabled"].get<bool>();
        a.model = jstr(cfg, "model");
        if(a.model.empty() && cfg.contains("command") && cfg["command"].is_array()) {   // a command backend: its --model
            const J &c = cfg["command"];
            for(size_t i = 0; i + 1 < c.size(); i++) if(c[i] == "--model" && c[i + 1].is_string()) a.model = c[i + 1].get<std::string>();
        }
        if(a.model.empty()) a.model = jstr(cfg, "backend");
        if(cfg.contains("windows") && cfg["windows"].is_array()) {
            std::vector<std::string> w;
            for(auto &x : cfg["windows"]) if(x.is_array() && x.size() == 2 && x[0].is_string() && x[1].is_string()) w.push_back(x[0].get<std::string>() + "-" + x[1].get<std::string>());
            a.windows = join(w, ", ");
        }
        a.every = (int)jnum(cfg, "every_min");
        a.cap = jnum(cfg, "max_cost_usd_per_day");
    }
    a.killed = exists(root + "/KILL");
    if(!exists(day_dir)) return a;
    a.configured = true;
    for(auto &c : read_lines(day_dir + "/costs.jsonl")) a.cost += jnum(c, "cost_usd");
    J runs = read_lines(day_dir + "/runs.log");
    long long ncost = (long long)read_lines(day_dir + "/costs.jsonl").size();
    a.runs = runs.empty() ? ncost : (long long)runs.size();
    for(auto &r : runs) {
        int rc = (int)jnum(r, "rc");
        if(rc != 0) a.failed++;
        a.last_time = clock_of(jstr(r, "time"));
        a.last_rc = rc;
        if(rc != 0) {
            std::string e = jstr(r, "stderr");
            if(e.empty()) e = jstr(r, "stdout");
            a.last_error = clip(e, 160);
        }
    }
    std::vector<std::string> plans;
    std::error_code ec;
    for(auto &e : fs::directory_iterator(day_dir, ec)) {
        std::string n = e.path().filename().string();
        if(n.rfind("trade_plan_", 0) == 0 && n.size() > 5 && n.substr(n.size() - 5) == ".json") plans.push_back(n);
    }
    std::sort(plans.begin(), plans.end());
    if(!plans.empty()) {
        J p = read_json(day_dir + "/" + plans.back());
        a.plan_time = stamp_time(plans.back().substr(0, plans.back().size() - 5));
        a.plan_reason = jstr(p, "reason");
        if(p.contains("entries") && p["entries"].is_array())
            for(auto &e : p["entries"]) {
                std::string t = jstr(e, "ticker"), s;
                if(e.contains("buy")) s = t + " buy " + price(jnum(e, "buy"));
                else if(e.contains("entry_low")) s = t + " buy " + price(jnum(e, "entry_low")) + "-" + price(jnum(e, "entry_high"));
                else if(e.contains("short")) s = t + " short " + price(jnum(e, "short"));
                else s = t;
                if(e.contains("stop")) s += " stop " + price(jnum(e, "stop"));
                if(e.contains("target")) s += " target " + price(jnum(e, "target"));
                if(e.contains("targets") && e["targets"].is_array()) {
                    std::vector<std::string> tg;
                    for(auto &x : e["targets"]) if(x.is_number()) tg.push_back(price(x.get<double>()));
                    if(!tg.empty()) s += " targets " + join(tg, "/");
                }
                a.plan_entries.push_back(s);
            }
    }
    return a;
}
void print_agent(const Agent &a, const std::string &ind) {
    if(!a.configured || (!a.enabled && !a.runs && !a.killed)) return;
    std::string head = ind + "AI trader: ";
    if(a.killed) head += "KILLED (agent/KILL), ";
    else if(!a.enabled) head += "off, ";
    if(!a.model.empty()) head += a.model + ", ";
    if(!a.windows.empty()) head += "window " + a.windows + (a.every ? " every " + std::to_string(a.every) + " min" : "") + ", ";
    char b[96];
    snprintf(b, sizeof b, "%lld run%s today, $%.2f", a.runs, a.runs == 1 ? "" : "s", a.cost);
    head += b;
    if(a.cap > 0) { snprintf(b, sizeof b, " of the $%.2f daily cap", a.cap); head += b; }
    if(!a.last_time.empty()) head += "; last run " + a.last_time + (a.last_rc ? " FAILED (rc " + std::to_string(a.last_rc) + ")" : " ok");
    std::cout << head << "\n";
    if(a.failed) std::cout << ind << "  " << a.failed << " failed run" << (a.failed == 1 ? "" : "s") << " today" << (a.last_error.empty() ? "" : "; last error: " + a.last_error) << "\n";
    if(!a.plan_time.empty()) {
        std::cout << ind << "  Plan " << a.plan_time << ": " << (a.plan_entries.empty() ? "no entries" : join(a.plan_entries, "; ")) << "\n";
        if(!a.plan_reason.empty()) std::cout << ind << "    " << clip(a.plan_reason, 220) << "\n";
    }
}

// ---- health ----
struct Health { std::vector<std::string> problems, notes; };
// a manager's state.json: running (its pid alive, its clock moving), paused, gated off
J manager_health(const std::string &state_path, const std::string &who, const Opts &o, Health &h, std::string &line) {
    J s = read_json(state_path);
    if(!s.is_object()) { line = "no manager state (" + state_path + ")"; if(o.today) h.problems.push_back(who + ": no manager state file"); return J(); }
    long long pid = (long long)jnum(s, "pid");
    double now = jnum(s, "now");
    bool alive = pid_alive(pid);
    long long age = now > 0 ? o.now.epoch - (long long)now : -1;
    line = std::string("manager ") + (alive ? "running (pid " + std::to_string(pid) + ")" : "NOT running");
    if(age >= 0) line += ", state " + ago(age);
    if(s.contains("paused") && s["paused"].is_boolean() && s["paused"].get<bool>()) line += ", PAUSED";
    if(s.contains("stopped") && s["stopped"].is_boolean() && s["stopped"].get<bool>()) line += ", STOPPED";
    if(s.contains("gate") && s["gate"].is_object() && s["gate"].contains("ok") && s["gate"]["ok"].is_boolean() && !s["gate"]["ok"].get<bool>())
        line += ", gated off (" + jstr(s["gate"], "reason") + ")";
    if(!o.today) return s;
    if(!alive) h.problems.push_back(who + ": manager not running");
    else if(age > 5 * 60) h.problems.push_back(who + ": manager state not updated for " + ago(age));
    return s;
}
// a manager run summary without the data-feed notes ("INFO data_feeds: paid (...) | no new entries; ...")
std::string run_summary(const std::string &sum) {
    std::vector<std::string> keep;
    size_t a = 0;
    while(a <= sum.size()) {
        size_t b = sum.find(" | ", a);
        std::string part = sum.substr(a, b == std::string::npos ? std::string::npos : b - a);
        if(!part.empty() && part.rfind("INFO ", 0) != 0) keep.push_back(part);
        if(b == std::string::npos) break;
        a = b + 3;
    }
    return join(keep, "; ");
}
// a manager's history.jsonl: the runs today that ended with a non-zero exit code
struct RunFails { long long n = 0, warn = 0; std::string last; };
RunFails history_fails(const std::string &path, const Opts &o, const std::string &core = "") {
    RunFails f;
    long long midnight = epoch_of_iso(o.day + "T00:00:00");
    for(auto &r : read_lines(path)) {
        if(!core.empty() && jstr(r, "core") != core) continue;
        if(jnum(r, "start") < midnight || jnum(r, "start") >= midnight + 86400) continue;
        int rc = (int)jnum(r, "rc");
        if(rc == 0) continue;
        std::string kind = jstr(r, "kind"), sum = jstr(r, "summary");
        // a hold model run exits 2 when some stocks could not be analyzed: a warning, not a failure
        if(rc == 2 && kind == "full") { f.warn++; continue; }
        f.n++;
        size_t e = sum.find("ERROR");
        f.last = kind + " rc " + std::to_string(rc) + ": " + clip(e != std::string::npos ? sum.substr(e) : sum, 140);
    }
    return f;
}
bool active_hours(const Opts &o) { return o.today && o.trading_day && o.now.minute >= 4 * 60 + 5 && o.now.minute < 20 * 60; }

// ---- SIP cores ----
struct Held { std::string ticker, stop; double shares = 0, avg = 0, last = 0; bool marked = false; };
struct SipCore {
    std::string name, label, mode, api, mode_dir, var, state_path;
    bool is_prod = false;
    J records = J::array();
    std::vector<Fill> fills;
    std::vector<Held> held;
    std::vector<std::string> working;
    double realized = 0, unrealized = 0, spendable = -1;
    long long placed = 0, filled_orders = 0, cancelled = 0, errors = 0;
    std::string last_error, last_cycle, manager_line, manager_last;
    Reasons refused;
    Agent agent;
    bool night_fills = false;
};
std::string core_label(const std::string &name) {
    if(name == "ai_core_a") return "Claude AI";
    if(name == "ai_core_b") return "Gemini AI";
    if(name == "main" || name == "public") return "PROD";
    return name;
}

void load_sip(SipCore &c, const Opts &o, Health &h) {
    c.records = records_until(c.mode_dir + "/" + o.day + ".jsonl", o);
    // the night session (20:00-04:00) is its own ledger, named by the evening it started
    std::string evening = add_days(o.day, -1);
    J night = records_until(c.mode_dir + "/night/" + evening + ".jsonl", o);
    std::vector<Fill> nf = fills_of(night);
    for(auto &f : nf) { c.fills.push_back(f); c.night_fills = true; }
    // its fills count today too: the night records go ahead of the day's, in their own (file) order, so a night
    // order is folded before its fill (one at a time at the front reversed them: a filled night order read as working)
    if(!nf.empty()) c.records.insert(c.records.begin(), night.begin(), night.end());
    ledger::DayState st = ledger::fold(c.records);
    for(auto &f : fills_of(c.records)) if(std::find_if(nf.begin(), nf.end(), [&](const Fill &n) { return n.time == f.time && n.ticker == f.ticker; }) == nf.end()) c.fills.push_back(f);
    std::sort(c.fills.begin(), c.fills.end(), [](const Fill &a, const Fill &b) { return a.time < b.time; });
    c.placed = st.placed;
    for(const auto &k : st.orders.keys) {
        const J &od = *st.orders.find(k);
        std::string s = otr::py_str(otr::get(od, "status"));
        if(s == "FILLED") c.filled_orders++;
        else if(s == "CANCELLED") c.cancelled++;
    }
    for(const J *od : st.open_orders()) {
        std::string w = jstr(*od, "side") + " " + qty(jnum(*od, "quantity")) + " " + jstr(*od, "ticker");
        std::string ot = jstr(*od, "order_type");
        if(ot == "STOP_LOSS") w += " stop " + price(jnum(*od, "stop_price"));
        else if(od->contains("limit_price") && (*od)["limit_price"].is_number()) w += " @ " + price(jnum(*od, "limit_price"));
        double fq = jnum(*od, "filled_qty");
        if(fq > 0) w += " (" + qty(fq) + " filled)";
        w += " since " + clock_of(jstr(*od, "placed_at"));
        c.working.push_back(w);
    }
    for(const auto &k : st.holdings.keys) c.realized += st.holdings.find(k)->realized();
    std::map<std::string, double> q;
    bool q_loaded = false;
    for(auto &p : st.held()) {
        Held x;
        x.ticker = p.first; x.shares = (double)p.second->shares(); x.avg = p.second->avg_cost();
        double px = 0;
        if(bar_price(c.var, o.day, x.ticker, o.today ? o.now.utc : "9999", px) ||
           bar_price(o.var, o.day, x.ticker, o.today ? o.now.utc : "9999", px)) { x.last = px; x.marked = true; }
        else {
            if(!q_loaded) { q = quotes_for(o.data, o.day, o.today ? o.now.iso : "9999"); q_loaded = true; }
            auto it = q.find(x.ticker);
            if(it != q.end()) { x.last = it->second; x.marked = true; } else x.last = x.avg;
        }
        if(st.stops.has(x.ticker)) { const J &s = *st.stops.find(x.ticker); if(s.is_number()) x.stop = price(s.get<double>()); }
        c.unrealized += x.shares * (x.last - x.avg);
        c.held.push_back(x);
    }
    for(auto &r : c.records) {
        std::string ev = jstr(r, "event");
        if(ev == "refused" || ev == "risk_refusal" || ev == "quota_skip") c.refused.add(jstr(r, "ticker"), jstr(r, "reason"));
        else if(ev == "error") {
            c.errors++;
            std::string m = jstr(r, "message");
            if(m.empty()) m = jstr(r, "error");
            if(m.empty()) m = jstr(r, "reason");
            c.last_error = clock_of(jstr(r, "time")) + " " + clip(m, 140);
        } else if(ev == "cycle_ok") c.last_cycle = jstr(r, "time");
        else if(ev == "cash") c.spendable = jnum(r, "spendable", -1);
    }
    // health
    std::string who = "SIP " + c.label;
    J ms = manager_health(c.state_path, who, o, h, c.manager_line);
    // a core with extended hours off cycles before the open without writing its ledger: the manager's own last
    // cycle counts too (state last_start.cycle, or last when it was a cycle)
    if(o.today && ms.is_object()) {
        long long mc = 0;
        if(ms.contains("last_start") && ms["last_start"].is_object()) mc = (long long)jnum(ms["last_start"], "cycle");
        if(ms.contains("last") && ms["last"].is_object()) {
            const J &l = ms["last"];
            if(jstr(l, "kind") == "cycle") mc = std::max(mc, (long long)jnum(l, "start"));
            c.manager_last = clip(run_summary(jstr(l, "summary")), 160);
            if((int)jnum(l, "rc") != 0 || (l.contains("result") && jstr(l, "result") != "ok"))
                h.problems.push_back(who + ": last manager " + jstr(l, "kind") + " ended " + jstr(l, "result") + " rc " + std::to_string((int)jnum(l, "rc")));
        }
        if(mc > 0 && mc <= o.now.epoch && (c.last_cycle.empty() || mc > epoch_of_iso(c.last_cycle))) c.last_cycle = et_of(mc).iso;
    }
    if(o.today) {
        if(c.errors) h.problems.push_back(who + ": " + std::to_string(c.errors) + " error record" + (c.errors == 1 ? "" : "s") + " today (last " + c.last_error + ")");
        if(active_hours(o)) {
            long long age = c.last_cycle.empty() ? -1 : o.now.epoch - epoch_of_iso(c.last_cycle);
            if(age < 0) h.problems.push_back(who + ": no cycle today");
            else if(age > o.stale_min * 60) h.problems.push_back(who + ": last cycle " + clock_of(c.last_cycle) + " (" + ago(age) + ")");
        }
        RunFails rf = history_fails(fs::path(c.state_path).parent_path().string() + "/history.jsonl", o);
        if(rf.n) h.problems.push_back(who + ": " + std::to_string(rf.n) + " manager run" + (rf.n == 1 ? "" : "s") + " failed today (last " + rf.last + ")");
    }
}

std::vector<SipCore> sip_cores(const Opts &o) {
    std::vector<SipCore> out;
    // PROD: the main data folder, every API's paper (and live, when it has today's ledger)
    std::vector<std::string> apis;
    std::error_code ec;
    if(fs::is_directory(o.data + "/trading", ec))
        for(auto &e : fs::directory_iterator(o.data + "/trading", ec)) if(e.is_directory()) apis.push_back(e.path().filename().string());
    std::sort(apis.begin(), apis.end());
    for(const char *mode : {"paper", "live"})
        for(auto &api : apis) {
            std::string md = o.data + "/trading/" + api + "/" + mode;
            if(!fs::is_directory(md, ec)) continue;
            if(std::string(mode) == "live" && !exists(md + "/" + o.day + ".jsonl")) continue;
            SipCore c;
            c.name = "PROD"; c.is_prod = true; c.mode = mode; c.api = api; c.mode_dir = md; c.var = o.var;
            c.label = std::string("PROD") + (std::string(mode) == "live" ? " LIVE" : "");
            c.state_path = o.var + "/osa_sip_trader_manager/" + mode + "/state.json";
            out.push_back(c);
        }
    J reg = read_json(o.data + "/cores/registry.json");
    std::string prod = jstr(reg, "production");
    if(reg.contains("cores") && reg["cores"].is_object())
        for(auto it = reg["cores"].begin(); it != reg["cores"].end(); ++it) {
            std::string name = it.key();
            if(name == prod || name == "public") continue;
            std::string dir = o.data + "/cores/" + name;
            J cj = read_json(dir + "/core.json");
            SipCore c;
            c.name = name; c.label = core_label(name);
            c.mode = jstr(cj, "run_mode"); if(c.mode.empty()) c.mode = "virtual";
            c.api = "webull";
            if(cj.contains("broker_profiles") && cj["broker_profiles"].is_array() && !cj["broker_profiles"].empty() && cj["broker_profiles"][0].is_string())
                c.api = cj["broker_profiles"][0].get<std::string>();
            c.mode_dir = dir + "/trading/" + c.api + "/" + c.mode;
            c.var = dir + "/var";
            c.state_path = c.var + "/osa_sip_trader_manager/" + c.mode + "/state.json";
            if(cj.contains("agent")) c.agent = load_agent(cj["agent"], dir + "/agent", dir + "/agent/" + o.day);
            out.push_back(c);
        }
    return out;
}

std::string fills_brief(const std::vector<Fill> &fills) {
    std::vector<std::string> v;
    for(auto &f : fills) v.push_back((f.side == "BUY" ? "bought " : f.side == "SELL" ? "sold " : f.side + " ") + qty(f.qty) + " " + f.ticker + " at $" + price(f.px) + " (" + clock_of(f.time) + ")");
    if(v.size() > 6) { size_t n = v.size(); v.resize(5); v.push_back("and " + std::to_string(n - 5) + " more"); }
    return join(v, ", ");
}
std::string top_reason(const Reasons &r) {
    auto t = r.top(1);
    if(t.empty()) return "";
    return "\"" + t[0].first + "\" (" + std::to_string(t[0].second) + " of " + std::to_string(r.total) + " refusals)";
}

std::string sip_summary(const SipCore &c) {
    std::string s = c.label + ": ";
    double pnl = c.realized + c.unrealized;
    if(!c.fills.empty()) {
        std::set<std::string> tk;
        for(auto &f : c.fills) tk.insert(f.ticker);
        s += money(pnl) + " on " + join(std::vector<std::string>(tk.begin(), tk.end()), ", ") + ". " + fills_brief(c.fills) + ". ";
        if(c.held.empty()) s += "Flat now.";
        else {
            std::vector<std::string> h;
            for(auto &x : c.held) h.push_back(qty(x.shares) + " " + x.ticker);
            s += "Holding " + join(h, ", ") + ".";
        }
        if(!c.working.empty()) s += " " + std::to_string(c.working.size()) + " order" + (c.working.size() == 1 ? "" : "s") + " working.";
    } else if(c.placed > 0) {
        s += "placed " + std::to_string(c.placed) + " order" + (c.placed == 1 ? "" : "s") + ", none filled";
        s += c.working.empty() ? "." : " (" + std::to_string(c.working.size()) + " still working).";
    } else {
        s += "no trades.";
        if(c.refused.total) s += " Top refusal: " + top_reason(c.refused) + ".";
        else if(!c.manager_last.empty()) s += " Manager: " + c.manager_last + ".";
    }
    if(c.agent.configured && (c.agent.enabled || c.agent.runs)) {
        char b[64];
        snprintf(b, sizeof b, " AI: %lld runs, $%.2f", c.agent.runs, c.agent.cost);
        s += b;
        if(c.agent.killed) s += ", KILLED";
        if(!c.agent.plan_time.empty()) s += "; plan " + c.agent.plan_time + ": " + (c.agent.plan_entries.empty() ? "no entries" : join(c.agent.plan_entries, "; "));
        s += ".";
    }
    return s;
}

void print_sip(const SipCore &c, const Opts &o) {
    std::cout << "\n== " << c.label << (c.label != c.name ? " (" + c.name + ")" : "") << "  [" << c.mode << ", " << c.api << "] ==\n";
    std::string cyc = c.last_cycle.empty() ? "no cycle today" : "last cycle " + clock_of(c.last_cycle) + (o.today ? " (" + ago(o.now.epoch - epoch_of_iso(c.last_cycle)) + ")" : "");
    std::cout << "  Health: " << c.manager_line << "; " << cyc << "; " << c.errors << " error" << (c.errors == 1 ? "" : "s") << " today\n";
    if(!c.manager_last.empty()) std::cout << "  Manager's last run: " << c.manager_last << "\n";
    std::cout << "  P/L today: " << money(c.realized + c.unrealized) << " (realized " << money(c.realized) << ", open " << money(c.unrealized) << ")";
    if(c.spendable >= 0) std::cout << "; spendable cash " << dollars(c.spendable);
    std::cout << "\n";
    if(c.fills.empty()) std::cout << "  Fills: none\n";
    else {
        std::cout << "  Fills (" << c.fills.size() << (c.night_fills ? ", incl. last night's session" : "") << "):\n";
        for(auto &f : c.fills) {
            char b[160];
            snprintf(b, sizeof b, "    %s  %-4s %6s %-6s @ %-9s %s", clock_of(f.time).c_str(), f.side.c_str(), qty(f.qty).c_str(), f.ticker.c_str(), price(f.px).c_str(), f.purpose.c_str());
            std::cout << b << "\n";
        }
    }
    if(c.held.empty()) std::cout << "  Open positions: none (flat)\n";
    else {
        std::cout << "  Open positions:\n";
        for(auto &x : c.held) {
            char b[200];
            snprintf(b, sizeof b, "    %-6s %6s sh  avg %-9s last %-9s%s open %s%s", x.ticker.c_str(), qty(x.shares).c_str(), price(x.avg).c_str(), price(x.last).c_str(),
                     x.marked ? "" : "(no quote)", money(x.shares * (x.last - x.avg)).c_str(), x.stop.empty() ? "" : ("  stop " + x.stop).c_str());
            std::cout << b << "\n";
        }
    }
    std::cout << "  Orders: " << c.placed << " placed today, " << c.filled_orders << " filled, " << c.cancelled << " cancelled, " << c.working.size() << " working\n";
    for(auto &w : c.working) std::cout << "    working: " << w << "\n";
    if(c.refused.total) {
        std::cout << "  Refused: " << c.refused.total << " checks on " << c.refused.tickers.size() << " tickers; most common:\n";
        for(auto &p : c.refused.top(c.fills.empty() ? 5 : 3)) std::cout << "    " << p.second << " x " << clip(p.second == 1 ? c.refused.example.at(p.first) : p.first, 110) << "\n";
    }
    print_agent(c.agent, "  ");
}

// ---- TAM / FAM (the hold models) ----
struct HoldCore {
    std::string model, name, label, mode, dir, mode_dir;
    bool trader_off = false, missing = false;
    double cash = 0, start_cash = 0, equity = 0, open_pnl = 0, realized_closed = 0;
    std::vector<std::string> positions, working;
    std::vector<Fill> fills;
    long long placed = 0, shorts = 0;
    Reasons skipped;
    Agent agent;
    std::string last_run;
    RunFails fails;
};

std::vector<HoldCore> hold_cores(const std::string &model, const Opts &o, Health &h, std::string &mgr_line) {
    std::vector<HoldCore> out;
    J cfg = read_json(o.etc + "/osa_hold_manager/" + model + ".json");
    std::string mode = jstr(cfg, "trader_mode");
    if(mode.empty()) mode = "virtual";
    bool trader_main = cfg.contains("trader_main") && cfg["trader_main"].is_boolean() && cfg["trader_main"].get<bool>();
    std::string up = model == "tam" ? "TAM" : "FAM";
    manager_health(o.var + "/osa_hold_manager/" + model + "/state.json", up, o, h, mgr_line);
    J st = read_json(o.var + "/osa_hold_manager/" + model + "/state.json");
    if(st.contains("next") && st["next"].is_object()) mgr_line += ", next " + jstr(st["next"], "kind") + " at " + jstr(st["next"], "at");
    std::string hist = o.var + "/osa_hold_manager/" + model + "/history.jsonl";
    J history = read_lines(hist);
    if(!cfg.contains("cores") || !cfg["cores"].is_array()) return out;
    for(auto &cj : cfg["cores"]) {
        if(!cj.is_string()) continue;
        HoldCore c;
        c.model = model; c.name = cj.get<std::string>(); c.label = core_label(c.name); c.mode = mode;
        bool is_main = c.name == "main";
        c.dir = is_main ? o.data : o.data + "/cores/hold/" + model + "/" + c.name;
        c.mode_dir = c.dir + "/trading/webull/" + mode;
        c.fails = history_fails(hist, o, c.name);
        for(auto &r : history)
            if(jstr(r, "core") == c.name && jnum(r, "start") < o.now.epoch + 1) {
                time_t t = (time_t)jnum(r, "end");
                struct tm l;
                localtime_r(&t, &l);
                char b[32];
                strftime(b, sizeof b, "%m/%d %H:%M", &l);
                c.last_run = jstr(r, "kind") + " " + b + " rc " + std::to_string((int)jnum(r, "rc"));
            }
        std::string who = up + " " + c.label;
        if(o.today && c.fails.n) h.problems.push_back(who + ": " + std::to_string(c.fails.n) + " run" + (c.fails.n == 1 ? "" : "s") + " failed today (last " + c.fails.last + ")");
        if(is_main && !trader_main) { c.trader_off = true; out.push_back(c); continue; }
        J acct = read_json(c.mode_dir + "/account.json");
        if(!acct.is_object()) { c.missing = true; out.push_back(c); continue; }
        c.cash = jnum(acct, "cash"); c.start_cash = jnum(acct, "start_cash");
        double unsettled = 0;
        if(acct.contains("unsettled") && acct["unsettled"].is_array()) for(auto &u : acct["unsettled"]) unsettled += jnum(u, "amount");
        J last = acct.contains("last") ? acct["last"] : J::object();
        J book = read_json(c.mode_dir + "/hold_" + model + "/book.json");
        J bpos = book.contains("positions") && book["positions"].is_object() ? book["positions"] : J::object();
        double mv = 0;
        if(acct.contains("positions") && acct["positions"].is_object())
            for(auto it = acct["positions"].begin(); it != acct["positions"].end(); ++it) {
                std::string t = it.key();
                double sh = jnum(it.value(), "shares"), cost = jnum(it.value(), "cost");
                double avg = sh ? cost / sh : 0, lp = jnum(last, t.c_str(), avg);
                mv += sh * lp;
                double pnl = sh * lp - cost;
                c.open_pnl += pnl;
                std::string stop, targets;
                for(auto p = bpos.begin(); p != bpos.end(); ++p)
                    if(jstr(p.value(), "ticker") == t && jstr(p.value(), "status") == "open") {
                        if(jnum(p.value(), "stop") > 0) stop = price(jnum(p.value(), "stop"));
                        if(p.value().contains("plan_id")) targets = jstr(p.value(), "plan_id").rfind("manual", 0) == 0 ? "manual" : "";
                    }
                char b[220];
                snprintf(b, sizeof b, "%-6s %6s sh  avg %-9s last %-9s open %s%s%s", t.c_str(), qty(sh).c_str(), price(avg).c_str(), price(lp).c_str(), money(pnl).c_str(),
                         stop.empty() ? "" : ("  stop " + stop).c_str(), targets.empty() ? "" : ("  (" + targets + ")").c_str());
                c.positions.push_back(b);
            }
        if(acct.contains("shorts") && acct["shorts"].is_object()) c.shorts = (long long)acct["shorts"].size();
        if(book.contains("closed") && book["closed"].is_array()) for(auto &x : book["closed"]) c.realized_closed += jnum(x, "realized");
        c.equity = c.cash + unsettled + mv;
        J recs = records_until(c.mode_dir + "/hold_" + model + "/" + o.day + ".jsonl", o);
        c.fills = fills_of(recs);
        ledger::DayState ds = ledger::fold(recs);
        c.placed = ds.placed;
        for(const J *od : ds.open_orders())
            c.working.push_back(jstr(*od, "side") + " " + qty(jnum(*od, "quantity")) + " " + jstr(*od, "ticker") +
                                (jstr(*od, "order_type") == "STOP_LOSS" ? " stop " + price(jnum(*od, "stop_price")) : " @ " + price(jnum(*od, "limit_price"))) +
                                " since " + clock_of(jstr(*od, "placed_at")));
        for(auto &r : recs) {
            std::string ev = jstr(r, "event");
            if(ev == "hold_skip" || ev == "risk_refusal" || ev == "virtual_miss") c.skipped.add(jstr(r, "ticker"), jstr(r, "reason"));
        }
        std::string adir = c.dir + "/agent";
        J core_cfg = read_json(o.data + "/cores/" + c.name + "/core.json");
        J acfg = core_cfg.contains("agent") ? core_cfg["agent"] : J();
        if(acfg.is_object()) {   // the hold agent runs at the manager's agent_points, not the SIP window
            acfg.erase("windows"); acfg.erase("every_min"); acfg.erase("max_cost_usd_per_day");
            acfg["enabled"] = exists(adir);
        }
        if(exists(adir)) c.agent = load_agent(acfg, adir, adir + "/hold_" + model + "/" + o.day);
        out.push_back(c);
    }
    return out;
}

std::string hold_summary(const HoldCore &c) {
    std::string s = c.label + ": ";
    if(c.trader_off) return s + "the PROD hold trader is off (trader_main false); model runs only.";
    if(c.missing) return s + "no account file.";
    s += "equity " + dollars(c.equity) + " (" + money(c.equity - c.start_cash) + " since the start), " + std::to_string(c.positions.size()) + " open position" + (c.positions.size() == 1 ? "" : "s") + " (open " + money(c.open_pnl) + ")";
    if(!c.fills.empty()) s += "; today " + fills_brief(c.fills);
    else s += "; no fills today";
    if(c.placed) s += ", " + std::to_string(c.placed) + " order" + (c.placed == 1 ? "" : "s") + " placed";
    if(c.fills.empty() && c.skipped.total) s += "; top skip: " + top_reason(c.skipped);
    if(c.agent.configured && (c.agent.runs || c.agent.failed)) {
        char b[64];
        snprintf(b, sizeof b, "; AI %lld run%s, $%.2f", c.agent.runs, c.agent.runs == 1 ? "" : "s", c.agent.cost);
        s += b;
        if(c.agent.failed) s += ", " + std::to_string(c.agent.failed) + " FAILED";
    }
    return s + ".";
}

void print_hold(const HoldCore &c) {
    std::cout << "\n== " << c.label << (c.label != c.name ? " (" + c.name + ")" : "") << "  [" << c.model << ", " << c.mode << "] ==\n";
    std::cout << "  Last manager run: " << (c.last_run.empty() ? "none" : c.last_run);
    if(c.fails.n) std::cout << "; " << c.fails.n << " failed today (last " << c.fails.last << ")";
    if(c.fails.warn) std::cout << "; " << c.fails.warn << " model run" << (c.fails.warn == 1 ? "" : "s") << " with skipped stocks (rc 2)";
    std::cout << "\n";
    if(c.trader_off) { std::cout << "  Trader: off for PROD (trader_main false in etc/osa_hold_manager/" << c.model << ".json)\n"; return; }
    if(c.missing) { std::cout << "  No account file in " << c.mode_dir << "\n"; return; }
    std::cout << "  Account: equity " << dollars(c.equity) << ", cash " << dollars(c.cash) << ", start " << dollars(c.start_cash) << ", P/L since the start " << money(c.equity - c.start_cash)
              << " (open " << money(c.open_pnl) << ", closed trades " << money(c.realized_closed) << ")\n";
    if(c.positions.empty()) std::cout << "  Open positions: none\n";
    else { std::cout << "  Open positions (" << c.positions.size() << "):\n"; for(auto &p : c.positions) std::cout << "    " << p << "\n"; }
    if(c.shorts) std::cout << "  Shorts: " << c.shorts << "\n";
    if(c.fills.empty()) std::cout << "  Fills today: none\n";
    else {
        std::cout << "  Fills today:\n";
        for(auto &f : c.fills) {
            char b[160];
            snprintf(b, sizeof b, "    %s  %-4s %6s %-6s @ %-9s %s", clock_of(f.time).c_str(), f.side.c_str(), qty(f.qty).c_str(), f.ticker.c_str(), price(f.px).c_str(), f.purpose.c_str());
            std::cout << b << "\n";
        }
    }
    std::cout << "  Orders: " << c.placed << " placed today, " << c.working.size() << " working\n";
    for(auto &w : c.working) std::cout << "    working: " << w << "\n";
    if(c.skipped.total) {
        std::cout << "  Skipped / refused: " << c.skipped.total << "; most common:\n";
        for(auto &p : c.skipped.top(3)) std::cout << "    " << p.second << " x " << clip(p.second == 1 ? c.skipped.example.at(p.first) : p.first, 110) << "\n";
    }
    print_agent(c.agent, "  ");
}

int usage(int rc) {
    std::cerr << "usage: osa_trade_status [--brief] [--core NAME] [--model sip|tam|fam] [--day YYYY-MM-DD] [--now T] [--stale MIN] [--data DIR]\n"
                 "  the current SIP, TAM and FAM trading status of every core (read only)\n";
    return rc;
}

int run(int argc, char **argv) {
    Opts o;
    long long now = (long long)time(nullptr);
    for(int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto val = [&](std::string &dst) { if(i + 1 >= argc) return false; dst = argv[++i]; return true; };
        std::string v;
        if(a == "--brief" || a == "-b") o.brief = true;
        else if(a == "--core") { if(!val(o.core)) return usage(64); }
        else if(a == "--model") { if(!val(o.model)) return usage(64); for(auto &ch : o.model) ch = (char)tolower(ch); if(o.model != "sip" && o.model != "tam" && o.model != "fam") return usage(64); }
        else if(a == "--day") { if(!val(o.day)) return usage(64); }
        else if(a == "--now") { if(!val(v) || !parse_now(v, now)) return usage(64); }
        else if(a == "--stale") { if(!val(v)) return usage(64); o.stale_min = std::max(1, atoi(v.c_str())); }
        else if(a == "--data") { if(!val(o.data)) return usage(64); }
        else if(a == "-h" || a == "--help") return usage(0);
        else { std::cerr << "osa_trade_status: unknown option " << a << "\n"; return usage(64); }
    }
    if(o.data.empty()) o.data = envne("OSA_DATA", envne("OSAdata", envne("HOME") + "/osa_data"));
    o.etc = envne("OSAetc", o.data + "/etc");
    o.var = envne("OSAvar", o.data + "/var");
    o.now = et_of(now);
    if(o.day.empty() || o.day == o.now.day) o.day = o.now.day;
    else { o.today = false; o.now = et_of(epoch_of_iso(o.day + "T23:59:59")); }
    for(auto &p : {o.etc + "/osa_sip_manager/config.json", o.var + "/osa_sip_manager/config.json"}) {
        if(!exists(p)) continue;
        J d = read_json(p);
        if(d.contains("holidays") && d["holidays"].is_array()) for(auto &x : d["holidays"]) if(x.is_string()) o.holidays.insert(x.get<std::string>());
        break;
    }
    o.trading_day = o.now.wday != 0 && o.now.wday != 6 && !o.holidays.count(o.day);
    std::string want = o.core == "main" || o.core == "public" || o.core == "prod" ? "PROD" : o.core;
    auto match = [&](const std::string &name, const std::string &label) {
        return want.empty() || name == want || label == want || (want == "PROD" && (name == "main" || name == "PROD"));
    };

    Health h;
    std::vector<SipCore> sip;
    if(o.model.empty() || o.model == "sip")
        for(auto &c : sip_cores(o)) if(match(c.name, c.label)) { load_sip(c, o, h); sip.push_back(c); }
    std::vector<std::pair<std::string, std::vector<HoldCore>>> hold;
    std::map<std::string, std::string> hold_mgr;
    for(const char *m : {"tam", "fam"}) {
        if(!o.model.empty() && o.model != m) continue;
        Health hh;
        std::vector<HoldCore> all = hold_cores(m, o, hh, hold_mgr[m]);
        std::vector<HoldCore> keep;
        for(auto &c : all) if(match(c.name, c.label)) keep.push_back(c);
        if(!keep.empty() || want.empty()) {
            hold.push_back({m, keep});
            for(auto &p : hh.problems) {   // a core filter keeps the manager's problems and that core's only
                bool mine = want.empty() || p.find(": manager") != std::string::npos || p.find(": no manager") != std::string::npos;
                for(auto &c : keep) if(p.find(" " + c.label + ":") != std::string::npos) mine = true;
                if(mine) h.problems.push_back(p);
            }
        }
    }
    if(sip.empty() && hold.empty()) { std::cerr << "osa_trade_status: no core named " << o.core << "\n"; return 64; }

    // the header and the overall health
    char hb[64];
    gethostname(hb, sizeof hb);
    hb[sizeof hb - 1] = 0;
    std::string host = hb;
    host = host.substr(0, host.find('.'));
    std::cout << "OSA trading status, " << o.day << " " << (o.today ? o.now.hm + " ET (" + (o.trading_day ? session_of(o.now.minute) : std::string("no market today")) + ")" : std::string("(end of day)"))
              << " on " << host << "\n";
    long long cycling = 0;
    for(auto &c : sip) if(!c.last_cycle.empty() && (!o.today || o.now.epoch - epoch_of_iso(c.last_cycle) <= o.stale_min * 60)) cycling++;
    if(!o.today) std::cout << "Past day: the health checks are skipped.\n";
    else if(h.problems.empty()) {
        if(!sip.empty()) {
            if(active_hours(o)) std::cout << "All " << sip.size() << " SIP core" << (sip.size() == 1 ? " is" : "s are") << " cycling with no errors";
            else std::cout << "SIP: " << sip.size() << " core" << (sip.size() == 1 ? "" : "s") << " (outside 04:00-20:00 trading hours), no errors";
            std::cout << (hold.empty() ? "." : "; the TAM/FAM managers are running with no failed runs.") << "\n";
        } else std::cout << "The TAM/FAM managers are running with no failed runs.\n";
    } else {
        std::cout << h.problems.size() << " problem" << (h.problems.size() == 1 ? "" : "s") << " (" << cycling << " of " << sip.size() << " SIP cores cycled in the last " << o.stale_min << " min):\n";
        for(auto &p : h.problems) std::cout << "  ! " << p << "\n";
    }

    std::cout << "\n";
    if(!sip.empty()) { std::cout << "SIP (day trading):\n"; for(auto &c : sip) std::cout << "* " << sip_summary(c) << "\n"; }
    for(auto &m : hold) {
        std::cout << (m.first == "tam" ? "TAM (swing trades)" : "FAM (fundamental holds)") << ": " << hold_mgr[m.first] << "\n";
        for(auto &c : m.second) std::cout << "* " << hold_summary(c) << "\n";
    }
    if(o.brief) return h.problems.empty() ? 0 : 1;

    if(!sip.empty()) {
        std::cout << "\n---------------- SIP cores ----------------";
        for(auto &c : sip) print_sip(c, o);
    }
    for(auto &m : hold) {
        std::cout << "\n---------------- " << (m.first == "tam" ? "TAM" : "FAM") << " cores ----------------";
        for(auto &c : m.second) print_hold(c);
    }
    std::cout << "\nOpen P/L marks: the last 1-minute bar close in the trader's bar cache, else the last SIP quote, else cost.\n";
    return h.problems.empty() ? 0 : 1;
}
}  // namespace ts

int main(int argc, char **argv) {
    try {
        return ts::run(argc, argv);
    } catch(const std::exception &e) {
        std::cerr << "osa_trade_status: " << e.what() << "\n";
        return 2;
    }
}
