// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 11/24/2026
// Date Last Modified: 11/24/2026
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
// osa_trade_report: the SIP trader's trade and P/L report, a short Pushover summary and a detailed email (personal 11/24:
// "hourly trade and P/L updates starting at 4AM to 8AM, than 15 minute update from 8:30 to 10:30, than hourly updates
// from 11AM to 4PM. For after hours and overnight trading only need an update if a trade is being made"). The OSA
// twin of oca_prod's oca_hourly_report; it reads the trader's ledgers only (no broker call, no trader lock).
//
//   osa_trade_report [--send] [--force] [--now YYYY-MM-DDTHH:MM | UNIX] [--data DIR] [--state FILE] [--why]
//
// The schedule (US Eastern, cron runs it every 5 minutes, automate/osa_trade_report.sh):
//   trading day (Mon-Fri, not in the SIP manager's "holidays"): 04:00 05:00 06:00 07:00 08:00, every 15 minutes
//   08:30-10:30, then 11:00 12:00 13:00 14:00 15:00 16:00. An early close (market_calendar.h: 11/27, 12/24) ends the
//   hourly reports at its close (13:00). A slot is sent once, by the first run in the 10 minutes after it.
//   After the close, before 04:00, weekends and holidays: a report only when the ledgers have a fill (a trade) that
//   no report has carried yet (the state file keeps the last reported fill).
// Accounts: every API folder under $OSA_DATA/trading with a paper or live ledger, labelled PAPER / LIVE (LIVE is
// always named, "no trades" when it has no ledger). Ledgers: today's day ledger (<mode>/<day>.jsonl) and the night
// session's (<mode>/night/<evening>.jsonl). Unrealized P/L marks the held shares at the last 1-minute bar close in the
// trader's bar cache ($OSAvar/osa_sip/cache/bars1m/<day>/<SYM>.json), else the last SIP quote tick
// (screeners/sip/quotes/<day>.csv), else at cost (said in the email).
//
// The first run (no state file) outside a scheduled slot records the fills so far as reported and sends nothing.
// Without --send: a dry run, prints the decision, the push line and the email; nothing is sent or recorded.
// --force builds the report whatever the schedule says. --why prints only the decision.
// Senders: OSA_ALERT_MAIL_CMD / OSA_ALERT_PUSH_CMD (default automate/osa_alert_mail.sh "subject" < body and
// automate/osa_alert_push.sh < text, priority 0: a report, not an alarm). Tests point both at stubs.
// State: --state FILE, else $OSA_TRADE_REPORT_STATE, else $OSAvar/osa_trade_report/state.json; recorded only after a
// sender returned 0.
// Exit: 0 sent or nothing due, 1 every sender failed, 2 no sender configured, 64 bad options.
// ----------------------------------------------------------- //
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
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

#include "alpaca_data.h"
#include "china_timing.h"
#include "personal_quota.h"
#include "ledger.h"
#include "market_calendar.h"
#include "report.h"

namespace tr {
using otr::J;
namespace fs = std::filesystem;
namespace ledger = otr::ledger;

const int LATE_MIN = 10;                  // a slot is due for this many minutes after its time

std::string envne(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? std::string(v) : d; }
std::string read_text(const std::string &p) { std::ifstream in(p, std::ios::binary); std::stringstream ss; ss << in.rdbuf(); return ss.str(); }
J read_json(const std::string &p) {
    std::string t = read_text(p);
    if(t.empty()) return J();
    try { return J::parse(t); } catch(...) { return J(); }
}
bool write_atomic(const std::string &path, const std::string &text) {
    std::error_code ec;
    fs::create_directories(fs::path(path).parent_path(), ec);
    std::string tmp = path + ".tmp";
    { std::ofstream o(tmp, std::ios::binary); o << text; if(!o) return false; }
    return std::rename(tmp.c_str(), path.c_str()) == 0;
}
double jnum(const J &j, const char *k, double d = 0) {
    if(!j.is_object() || !j.contains(k)) return d;
    const J &v = j[k];
    return v.is_number() ? v.get<double>() : d;
}
std::string jstr(const J &j, const char *k) {
    if(!j.is_object() || !j.contains(k)) return "";
    const J &v = j[k];
    return v.is_string() ? v.get<std::string>() : (v.is_null() ? "" : v.dump());
}

// ---- number formats ----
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
std::string pctx(double v) { char b[32]; snprintf(b, sizeof b, "%+.2f%%", v * 100); return b; }
std::string pad(std::string s, size_t n) { if(s.size() >= n) return s + " "; return s + std::string(n - s.size(), ' '); }

// ---- the clock (US Eastern) ----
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
std::string clock_of(const std::string &iso) { return iso.size() >= 16 ? iso.substr(11, 5) : "?"; }
std::string hm_of(int m) { char b[8]; snprintf(b, sizeof b, "%02d:%02d", m / 60, m % 60); return b; }

// ---- the schedule ----
struct Calendar { std::set<std::string> holidays; osacal::Closes closes; };
Calendar load_calendar(const std::string &data) {
    Calendar c;
    std::string etc = envne("OSAetc", data + "/etc"), var = envne("OSAvar", data + "/var");
    for(auto &p : {etc + "/osa_sip_manager/config.json", var + "/osa_sip_manager/config.json"}) {   // state_config's order
        if(!fs::exists(p)) continue;
        J d = read_json(p);
        if(d.is_object() && d.contains("holidays") && d["holidays"].is_array())
            for(auto &h : d["holidays"]) if(h.is_string()) c.holidays.insert(h.get<std::string>());
        break;
    }
    c.closes = osacal::from_env();
    return c;
}
bool trading_day(const Et &e, const Calendar &c) { return e.wday >= 1 && e.wday <= 5 && !c.holidays.count(e.day); }

// the day's report times (minutes after midnight); the hourly run ends at the close (16:00, or 13:00 on an early close)
std::vector<int> slots_for(int close) {
    std::vector<int> s;
    for(int m = 4 * 60; m <= 8 * 60; m += 60) s.push_back(m);
    for(int m = 8 * 60 + 30; m <= 10 * 60 + 30; m += 15) if(m <= close) s.push_back(m);
    for(int m = 11 * 60; m <= close; m += 60) s.push_back(m);
    return s;
}
struct Decision {
    bool trading = false, scheduled_period = false;
    int close = osacal::REGULAR_CLOSE;
    int slot = -1;                        // the slot this run would send (minutes), -1 none
    std::string slot_key, window;         // "YYYY-MM-DD HH:MM", the schedule part's name
};
std::string window_of(int m, int close) {
    if(m < 8 * 60 + 30) return "pre-market hourly";
    if(m <= 10 * 60 + 30) return "opening 15 minutes";
    return m == close ? "the close" : "midday hourly";
}
Decision decide(const Et &e, const Calendar &c) {
    Decision d;
    d.trading = trading_day(e, c);
    d.close = osacal::close_minute(e.day, c.closes);
    if(!d.trading) return d;
    d.scheduled_period = e.minute >= 4 * 60 && e.minute <= d.close;
    int last = -1;
    for(int s : slots_for(d.close)) if(s <= e.minute) last = s;
    if(last >= 0 && e.minute - last < LATE_MIN) {
        d.slot = last;
        d.slot_key = e.day + " " + hm_of(last);
        d.window = window_of(last, d.close);
    }
    return d;
}

// ---- the ledgers ----
struct Fill { std::string time, ticker, side, purpose, cid, session; double qty = 0, px = 0; };
struct HeldRow { std::string ticker; double shares = 0, avg = 0, last = 0; bool quoted = false; std::string stop; };
struct Ledger {
    std::string label, path;
    bool exists = false;
    J records = J::array();
    std::vector<J> trades;                // report::day_trades rows (one per ticker: the round trip)
    std::vector<Fill> fills;
    std::vector<HeldRow> held;
    double realized = 0, unrealized = 0;
    long long placed = 0, open_orders = 0;
    int wins = 0, losses = 0, open_n = 0;
    J goal, cash;
};
struct Account { std::string api, mode; std::vector<Ledger> ledgers; };

std::vector<Fill> fills_of(const J &records) {
    std::map<std::string, J> orders;
    std::map<std::string, double> done;
    std::vector<Fill> out;
    for(const auto &r : records) {
        std::string ev = jstr(r, "event");
        if(ev == "placed" && r.contains("intent") && r["intent"].is_object()) {
            std::string cid = jstr(r["intent"], "client_order_id");
            orders[cid] = r["intent"];
        } else if(ev == "status") {
            std::string cid = jstr(r, "client_order_id");
            double q = jnum(r, "filled_qty");
            if(!r.contains("filled_price") || !r["filled_price"].is_number()) continue;
            double prev = done.count(cid) ? done[cid] : 0;
            if(q - prev <= 1e-9) continue;
            done[cid] = q;
            Fill f;
            f.time = jstr(r, "time"); f.cid = cid; f.qty = q - prev; f.px = r["filled_price"].get<double>();
            f.ticker = jstr(r, "ticker");
            auto it = orders.find(cid);
            if(it != orders.end()) {
                f.side = jstr(it->second, "side"); f.purpose = jstr(it->second, "purpose"); f.session = jstr(it->second, "session");
                if(f.ticker.empty()) f.ticker = jstr(it->second, "ticker");
            }
            out.push_back(f);
        }
    }
    return out;
}

// the last SIP quote tick per ticker at or before NOW (screeners/sip/quotes/<day>.csv: Time,Ticker,Price,Volume)
std::map<std::string, std::pair<double, std::string>> quotes_for(const std::string &data, const std::string &day, const std::string &now_iso) {
    std::map<std::string, std::pair<double, std::string>> q;
    std::ifstream in(data + "/screeners/sip/quotes/" + day + ".csv");
    std::string l;
    if(!std::getline(in, l)) return q;
    while(std::getline(in, l)) {
        std::vector<std::string> v;
        std::stringstream ss(l);
        std::string x;
        while(std::getline(ss, x, ',')) v.push_back(x);
        if(v.size() < 3 || v[0].size() < 19) continue;
        std::string t = v[0].substr(0, 19);
        if(t > now_iso) continue;
        try { q[v[1]] = {std::stod(v[2]), t.substr(11, 5)}; } catch(...) {}
    }
    return q;
}

// the last close at or before NOW in the trader's 1-minute bar cache ($OSAvar/osa_sip/cache/bars1m/<day>/<SYM>.json,
// Alpaca SIP bars [{t (UTC), c, ...}]); false when the ticker has no cached bar
bool bar_price(const std::string &data, const std::string &day, const std::string &sym, const Et &now, double &px, std::string &at) {
    std::string var = envne("OSAvar", data + "/var");
    J bars = read_json(var + "/osa_sip/cache/bars1m/" + day + "/" + sym + ".json");
    if(!bars.is_array()) return false;
    bool found = false;
    for(auto &b : bars) {
        std::string t = jstr(b, "t");
        if(t.size() < 19 || t.substr(0, 19) > now.utc || !b.contains("c") || !b["c"].is_number()) continue;
        px = b["c"].get<double>();
        at = t.substr(11, 5) + " UTC";
        found = true;
    }
    if(found) {   // the bar time in ET
        struct tm g{};
        sscanf(at.c_str(), "%d:%d", &g.tm_hour, &g.tm_min);
        sscanf(day.c_str(), "%d-%d-%d", &g.tm_year, &g.tm_mon, &g.tm_mday);
        g.tm_year -= 1900; g.tm_mon -= 1;
        time_t u = timegm(&g);
        struct tm l;
        localtime_r(&u, &l);
        char b[8];
        strftime(b, sizeof b, "%H:%M", &l);
        at = b;
    }
    return found;
}

Ledger load_ledger(const std::string &label, const std::string &path, const std::string &day, const std::string &data, const Et &now,
                   const osacal::Closes &closes, std::string &quote_note) {
    Ledger L;
    L.label = label; L.path = path;
    L.exists = fs::exists(path);
    if(!L.exists) return L;
    {   // the records up to NOW only (a dry run with an earlier --now sees the ledger as it was then)
        J all = ledger::Writer::read_records_py(path);
        for(auto &r : all) { std::string t = jstr(r, "time"); if(t.empty() || t.substr(0, 19) <= now.iso) L.records.push_back(r); }
    }
    ledger::DayState st = ledger::fold(L.records);
    L.trades = otr::report::day_trades(day, L.records, J(), closes).trades;
    L.fills = fills_of(L.records);
    L.placed = st.placed;
    L.open_orders = (long long)st.open_orders().size();
    for(const auto &k : st.holdings.keys) L.realized += st.holdings.find(k)->realized();
    auto q = quotes_for(data, now.day, now.iso);
    if(q.empty() && day != now.day) q = quotes_for(data, day, now.iso);
    for(auto &p : st.held()) {
        HeldRow h;
        h.ticker = p.first; h.shares = (double)p.second->shares(); h.avg = p.second->avg_cost();
        auto it = q.find(p.first);
        double bp = 0;
        std::string bat;
        if(bar_price(data, now.day, p.first, now, bp, bat)) { h.last = bp; h.quoted = true; if(quote_note.empty() || bat > quote_note) quote_note = bat; }
        else if(it != q.end()) { h.last = it->second.first; h.quoted = true; if(quote_note.empty() || it->second.second > quote_note) quote_note = it->second.second; }
        else h.last = h.avg;
        if(st.stops.has(p.first)) { const J &s = *st.stops.find(p.first); h.stop = s.is_number() ? price(s.get<double>()) : ""; }
        L.unrealized += h.shares * (h.last - h.avg);
        L.held.push_back(h);
    }
    for(auto &t : L.trades) {
        std::string r = otr::py_str(t.at("Result"));
        if(r == "Win") L.wins++; else if(r == "Loss") L.losses++; else L.open_n++;
    }
    for(auto it = L.records.rbegin(); it != L.records.rend(); ++it) {
        std::string ev = jstr(*it, "event");
        if(ev == "goal" && L.goal.is_null()) L.goal = *it;
        if(ev == "cash" && L.cash.is_null()) L.cash = *it;
        if(!L.goal.is_null() && !L.cash.is_null()) break;
    }
    return L;
}

std::vector<Account> load_accounts(const std::string &data, const Et &now, const osacal::Closes &closes, std::string &quote_note) {
    std::vector<Account> out;
    std::vector<std::string> apis;
    std::error_code ec;
    std::string trading = data + "/trading";
    if(fs::is_directory(trading, ec))
        for(auto &e : fs::directory_iterator(trading, ec)) if(e.is_directory()) apis.push_back(e.path().filename().string());
    std::sort(apis.begin(), apis.end());
    std::string evening = now.minute >= 20 * 60 ? now.day : add_days(now.day, -1);
    for(const char *mode : {"paper", "live"}) {
        for(auto &api : apis) {
            std::string md = trading + "/" + api + "/" + mode;
            if(!fs::is_directory(md, ec)) continue;
            Account a;
            a.api = api; a.mode = mode;
            a.ledgers.push_back(load_ledger("Day " + now.day, md + "/" + now.day + ".jsonl", now.day, data, now, closes, quote_note));
            a.ledgers.push_back(load_ledger("Night session (evening of " + evening + ")", md + "/night/" + evening + ".jsonl", evening, data, now, closes, quote_note));
            out.push_back(a);
        }
    }
    return out;
}

// a small CSV reader (quoted fields, "" inside quotes): rows as column -> text
std::vector<std::string> split_csv(const std::string &l) {
    std::vector<std::string> out;
    std::string cur;
    bool q = false;
    for(size_t i = 0; i < l.size(); i++) {
        char c = l[i];
        if(q) { if(c == '"') { if(i + 1 < l.size() && l[i + 1] == '"') { cur += '"'; i++; } else q = false; } else cur += c; }
        else if(c == '"') q = true; else if(c == ',') { out.push_back(cur); cur.clear(); } else if(c != '\r') cur += c;
    }
    out.push_back(cur);
    return out;
}
std::vector<std::map<std::string, std::string>> csv_rows(const std::string &p) {
    std::vector<std::map<std::string, std::string>> rows;
    std::ifstream in(p);
    std::string l;
    if(!std::getline(in, l)) return rows;
    auto h = split_csv(l);
    while(std::getline(in, l)) {
        if(l.empty()) continue;
        auto v = split_csv(l);
        std::map<std::string, std::string> r;
        for(size_t i = 0; i < h.size(); i++) r[h[i]] = i < v.size() ? v[i] : "";
        rows.push_back(r);
    }
    return rows;
}

// the AGBRF capital at the start of the day: a goal record's capital already holds that day's P/L so far (today_pnl)
double start_capital(const J &goal) { return jnum(goal, "capital") - jnum(goal, "today_pnl"); }

// ---- the state ----
struct State { std::string last_slot, last_fill_time; std::set<std::string> last_fill_ids; long long last_sent = 0; std::string last_kind; };
State load_state(const std::string &p) {
    State s;
    J d = read_json(p);
    if(!d.is_object()) return s;
    s.last_slot = jstr(d, "last_slot");
    s.last_fill_time = jstr(d, "last_fill_time");
    if(d.contains("last_fill_ids") && d["last_fill_ids"].is_array())
        for(auto &x : d["last_fill_ids"]) if(x.is_string()) s.last_fill_ids.insert(x.get<std::string>());
    s.last_sent = (long long)jnum(d, "last_sent");
    s.last_kind = jstr(d, "last_kind");
    return s;
}
bool save_state(const std::string &p, const State &s) {
    J d = J::object();
    d["last_slot"] = s.last_slot;
    d["last_fill_time"] = s.last_fill_time;
    J ids = J::array();
    for(auto &x : s.last_fill_ids) ids.push_back(x);
    d["last_fill_ids"] = ids;
    d["last_sent"] = s.last_sent;
    d["last_kind"] = s.last_kind;
    return write_atomic(p, d.dump(1) + "\n");
}
std::string fill_id(const std::string &acct, const Fill &f) { return acct + "|" + f.cid + "|" + qty(f.qty); }
bool fill_is_new(const State &s, const std::string &id, const std::string &time) {
    if(time > s.last_fill_time) return true;
    return time == s.last_fill_time && !s.last_fill_ids.count(id);
}

// ---- sending ----
int run_sender(const std::string &cmd, const std::vector<std::string> &args, const std::string &body) {
    int fds[2];
    if(pipe(fds) != 0) return 1;
    pid_t p = fork();
    if(p < 0) { close(fds[0]); close(fds[1]); return 1; }
    if(p == 0) {
        dup2(fds[0], 0);
        for(int fd = 3; fd < 1024; fd++) close(fd);
        setenv("OSA_ALERT_PUSH_PRIORITY", "0", 1);          // a report, not an alarm: normal priority, quiet hours kept
        std::vector<char *> av;
        std::string to = "/usr/bin/timeout", secs = "150";
        av.push_back((char *)to.c_str()); av.push_back((char *)secs.c_str()); av.push_back((char *)cmd.c_str());
        for(auto &a : args) av.push_back((char *)a.c_str());
        av.push_back(nullptr);
        execv(to.c_str(), av.data());
        _exit(127);
    }
    close(fds[0]);
    if(write(fds[1], body.data(), body.size()) < 0) {}
    close(fds[1]);
    int st = 0;
    waitpid(p, &st, 0);
    return WIFEXITED(st) ? WEXITSTATUS(st) : 1;
}

}  // namespace tr

int main(int argc, char **argv) {
    using namespace tr;
    setenv("TZ", "America/New_York", 1);
    tzset();
    bool do_send = false, force = false, why_only = false;
    long long now_unix = (long long)time(nullptr);
    std::string data = envne("OSAdata", envne("OSA_DATA", envne("HOME") + "/osa_data")), state_path;
    const char *USAGE = "usage: osa_trade_report [--send] [--force] [--now YYYY-MM-DDTHH:MM|UNIX] [--data DIR] [--state FILE] [--why]\n";
    for(int i = 1; i < argc; i++) {
        std::string a = argv[i];
        if(a == "--send") do_send = true;
        else if(a == "--force") force = true;
        else if(a == "--why") why_only = true;
        else if(a == "--now" && i + 1 < argc) { if(!parse_now(argv[++i], now_unix)) { std::cerr << USAGE; return 64; } }
        else if(a == "--data" && i + 1 < argc) data = argv[++i];
        else if(a == "--state" && i + 1 < argc) state_path = argv[++i];
        else { std::cerr << USAGE; return 64; }
    }
    if(state_path.empty()) state_path = envne("OSA_TRADE_REPORT_STATE", envne("OSAvar", data + "/var") + "/osa_trade_report/state.json");
    std::string repo = envne("OSA_REPO");
    if(repo.empty()) { std::error_code ec; repo = fs::canonical("/proc/self/exe", ec).parent_path().parent_path().parent_path().string(); }
    Et now = et_of(now_unix);
    Calendar cal = load_calendar(data);
    Decision d = decide(now, cal);
    bool have_state = fs::exists(state_path);
    State st = load_state(state_path);

    std::string quote_note;
    std::vector<Account> accounts = load_accounts(data, now, cal.closes, quote_note);

    // the new fills: not yet carried by a report
    int new_fills = 0;
    std::string max_time;
    std::set<std::string> ids_at_max;
    for(auto &a : accounts)
        for(auto &L : a.ledgers)
            for(auto &f : L.fills) {
                std::string id = fill_id(a.api + "/" + a.mode, f);
                if(fill_is_new(st, id, f.time)) new_fills++;
                if(f.time > max_time) { max_time = f.time; ids_at_max.clear(); }
                if(f.time == max_time) ids_at_max.insert(id);
            }

    // the decision
    std::string kind, reason;
    if(d.slot >= 0 && st.last_slot != d.slot_key) { kind = "scheduled"; reason = "scheduled " + hm_of(d.slot) + " (" + d.window + ")"; }
    else if(!d.scheduled_period && new_fills > 0) {
        kind = "trade";
        std::string part = !d.trading ? (now.wday == 0 || now.wday == 6 ? "weekend" : "market holiday")
                                      : (now.minute < 4 * 60 ? "overnight" : (now.minute < d.close + 4 * 60 ? "after hours" : "overnight"));
        reason = std::to_string(new_fills) + " new fill" + (new_fills == 1 ? "" : "s") + " (" + part + ": reported only on a trade)";
    } else if(force) { kind = "forced"; reason = "--force"; }
    std::string why;
    {
        std::ostringstream w;
        w << now.day << " " << now.hm << " ET: " << (d.trading ? "trading day, close " + hm_of(d.close) : "no market (weekend or holiday)") << "; ";
        if(!kind.empty()) w << "due: " << reason;
        else if(d.slot >= 0) w << "not due: " << hm_of(d.slot) << " already sent";
        else if(d.scheduled_period) w << "not due: between the scheduled reports";
        else w << "not due: no new fill since the last report";
        why = w.str();
    }
    // the first run with no state outside a scheduled slot: today's fills so far count as reported (recorded, nothing
    // sent), so an install in the evening does not send the whole day as "new trades"
    if(!have_state && kind == "trade" && !force) {
        why += " (first run: the fills so far are recorded as reported, nothing sent)";
        if(do_send && !why_only) {
            st.last_fill_time = max_time;
            st.last_fill_ids = ids_at_max;
            st.last_sent = 0;
            st.last_kind = "seed";
            if(!save_state(state_path, st)) { std::cerr << "osa_trade_report: could not write " << state_path << "\n"; return 1; }
        }
        std::cout << why << "\n";
        return 0;
    }
    if(why_only) { std::cout << why << "\n"; return 0; }
    if(kind.empty()) { std::cout << why << "\n"; return 0; }

    // ---- the push line ----
    auto acct_name = [](const Account &a) {
        std::string m = a.mode == "live" ? "LIVE" : "PAPER";
        return a.api == "webull" ? m : m + " " + a.api;
    };
    std::vector<std::string> parts;
    bool live_named = false;
    double paper_total = 0;
    bool any_paper = false;
    for(auto &a : accounts) {
        int fills = 0, trades = 0, wins = 0, losses = 0;
        size_t held = 0;
        double real = 0, unr = 0;
        bool any = false;
        J goal;
        for(auto &L : a.ledgers) {
            if(!L.exists) continue;
            any = true;
            fills += (int)L.fills.size(); trades += (int)L.trades.size(); wins += L.wins; losses += L.losses;
            held += L.held.size(); real += L.realized; unr += L.unrealized;
            if(goal.is_null() && !L.goal.is_null()) goal = L.goal;
        }
        if(a.mode == "live") live_named = true;
        if(!any) { if(a.mode == "live") parts.push_back(acct_name(a) + " no trades"); continue; }
        if(a.mode == "paper") { any_paper = true; paper_total += real + unr; }
        std::ostringstream p;
        p << acct_name(a) << " " << fills << " fill" << (fills == 1 ? "" : "s") << ", " << trades << " trade" << (trades == 1 ? "" : "s");
        if(wins + losses) p << " " << wins << "W/" << losses << "L";
        p << ", P/L real " << money(real) << " unreal " << money(unr) << ", " << held << " open";
        if(!goal.is_null() && goal.contains("capital") && goal["capital"].is_number()) p << ", acct " << dollars(start_capital(goal) + real + unr);
        parts.push_back(p.str());
    }
    if(!live_named) parts.push_back("LIVE no trades");
    std::string head = std::string("OSA ") + now.day.substr(5) + " " + now.hm + (kind == "trade" ? " trade" : "") + ": ";
    std::string push = head;
    for(size_t i = 0; i < parts.size(); i++) push += (i ? " | " : "") + parts[i];
    if(accounts.empty()) push += "no trader ledgers";

    // ---- the email ----
    std::ostringstream m;
    m << push << "\n\n";
    m << "OSA trade report, " << now.day << " " << now.hm << " ET (" << reason << ")\n";
    m << (d.trading ? "Trading day, regular close " + hm_of(d.close) + (d.close != osacal::REGULAR_CLOSE ? " (early close)" : "") + ", after hours to " + hm_of(d.close + 4 * 60)
                    : std::string("No regular session today (weekend or market holiday)")) << "\n";
    bool any_held = false;
    for(auto &a : accounts) for(auto &L : a.ledgers) if(!L.held.empty()) any_held = true;
    if(any_held) m << "Unrealized P/L: held shares at the last 1-minute bar close (else the last SIP quote tick)" << (quote_note.empty() ? " (no quote today: at cost)" : " (latest " + quote_note + " ET)") << "\n";
    for(auto &a : accounts) {
        m << "\n== " << acct_name(a) << " (" << a.api << " " << a.mode << ") ==\n";
        bool any = false;
        for(auto &L : a.ledgers) {
            if(!L.exists) continue;
            any = true;
            if(L.fills.empty() && L.held.empty() && L.trades.empty() && L.open_orders == 0 && L.placed == 0) {
                m << "\n-- " << L.label << ": no orders, no trades --\n";
                continue;
            }
            m << "\n-- " << L.label << " --\n";
            m << "P/L: realized " << money(L.realized) << ", unrealized " << money(L.unrealized) << ", total " << money(L.realized + L.unrealized) << "\n";
            m << "Orders placed " << L.placed << ", fills " << L.fills.size() << ", open orders " << L.open_orders << "; round trips " << L.trades.size()
              << " (" << L.wins << " win, " << L.losses << " loss, " << L.open_n << " open)\n";
            if(!L.goal.is_null()) {
                double cap = start_capital(L.goal);
                m << "Account (AGBRF): start-of-day capital " << dollars(cap) << " + today " << money(L.realized + L.unrealized) << " = " << dollars(cap + L.realized + L.unrealized)
                  << "; day target " << dollars(jnum(L.goal, "day_target")) << ", goal P/L " << money(jnum(L.goal, "today_pnl")) << " at " << clock_of(jstr(L.goal, "time")) << ", entries left "
                  << (long long)jnum(L.goal, "entries_left") << (jstr(L.goal, "stop").empty() ? "" : ", stop: " + jstr(L.goal, "stop")) << "\n";
            }
            if(!L.cash.is_null())
                m << "Broker cash (" << clock_of(jstr(L.cash, "time")) << "): balance " << dollars(jnum(L.cash, "cash_balance")) << ", settled "
                  << dollars(jnum(L.cash, "settled")) << ", spendable " << dollars(jnum(L.cash, "spendable")) << ", bought today " << dollars(jnum(L.cash, "bought_today"))
                  << ", sold today " << dollars(jnum(L.cash, "sold_today")) << "\n";
            m << "\nOpen positions:\n";
            if(L.held.empty()) m << "  none\n";
            else {
                m << "  " << pad("Ticker", 8) << pad("Shares", 9) << pad("Avg cost", 10) << pad("Last", 10) << pad("Unrealized", 12) << "Stop\n";
                for(auto &h : L.held)
                    m << "  " << pad(h.ticker, 8) << pad(qty(h.shares), 9) << pad(price(h.avg), 10) << pad(h.quoted ? price(h.last) : "(cost)", 10)
                      << pad(money(h.shares * (h.last - h.avg)), 12) << (h.stop.empty() ? "-" : h.stop) << "\n";
            }
            m << "\nRound trips (one row per ticker):\n";
            if(L.trades.empty()) m << "  none\n";
            else {
                m << "  " << pad("Ticker", 8) << pad("Session", 12) << pad("Entry", 10) << pad("Exit plan", 10) << pad("Result", 7) << pad("Net", 10) << pad("Net %", 9)
                  << pad("Shares", 8) << pad("Cost", 11) << pad("Avg buy", 9) << pad("Avg sell", 9) << "Exits\n";
                for(auto &t : L.trades) {
                    auto s = [&](const char *k) { return t.contains(k) ? otr::py_str(t.at(k)) : std::string(); };
                    auto n = [&](const char *k) { return t.contains(k) && t.at(k).is_number() ? t.at(k).get<double>() : 0.0; };
                    m << "  " << pad(s("Ticker"), 8) << pad(s("Session"), 12) << pad(s("Entry"), 10) << pad(s("Exit_Mode"), 10) << pad(s("Result"), 7)
                      << pad(money(n("Net")), 10) << pad(t.at("Net_Pct").is_number() ? pctx(n("Net_Pct")) : "-", 9) << pad(s("Shares"), 8)
                      << pad(dollars(n("Cost")), 11) << pad(price(n("Avg_Buy")), 9) << pad(t.at("Avg_Sell").is_number() ? price(n("Avg_Sell")) : "-", 9) << s("Exits") << "\n";
                }
            }
            m << "\nFills:\n";
            if(L.fills.empty()) m << "  none\n";
            else {
                m << "  " << pad("Time", 9) << pad("Ticker", 8) << pad("Side", 5) << pad("Shares", 9) << pad("Price", 10) << pad("Value", 12) << pad("Purpose", 8) << "New\n";
                for(auto &f : L.fills)
                    m << "  " << pad(f.time.size() >= 19 ? f.time.substr(11, 8) : f.time, 9) << pad(f.ticker, 8) << pad(f.side, 5) << pad(qty(f.qty), 9) << pad(price(f.px), 10)
                      << pad(dollars(f.qty * f.px), 12) << pad(f.purpose, 8) << (fill_is_new(st, fill_id(a.api + "/" + a.mode, f), f.time) ? "*" : "") << "\n";
            }
        }
        if(!any) m << "No ledger today" << (a.mode == "live" ? ": no live trades (live trading is off unless personal turns it on)" : "") << "\n";
        // since the start: the trader page's headline numbers (rebuilt every 15 minutes 04-20 by the report cron line)
        std::string rd = data + "/screeners/sip/trader" + (a.api == "webull" ? "" : "/" + a.api);
        std::string name = otr::report::report_name(a.mode);
        J hd = read_json(rd + "/" + name + ".json");
        if(hd.is_object()) {
            m << "\nSince the start (trader page, " << jstr(hd, "generated") << "): " << (long long)jnum(hd, "trades") << " trades over " << (long long)jnum(hd, "days")
              << " days, " << (long long)jnum(hd, "wins") << " wins of " << (long long)jnum(hd, "closed") << " closed, net " << money(jnum(hd, "net"))
              << ", kill switch " << jstr(hd, "kill") << "\n";
            auto days = csv_rows(rd + "/" + name + "_days.csv");
            if(!days.empty()) {
                m << "Last days:\n  " << pad("Day", 11) << pad("Trades", 7) << pad("Wins", 5) << pad("Net", 11) << pad("Cumulative", 13) << "Note\n";
                auto n = [](const std::string &x) { try { return std::stod(x); } catch(...) { return 0.0; } };
                for(size_t i = days.size() > 5 ? days.size() - 5 : 0; i < days.size(); i++) {
                    auto &r = days[i];
                    m << "  " << pad(r["Day"], 11) << pad(r["Trades"], 7) << pad(r["Wins"], 5) << pad(money(n(r["Net"])), 11) << pad(money(n(r["Cumulative"])), 13) << r["Note"] << "\n";
                }
            }
        }
    }
    if(!live_named) m << "\n== LIVE ==\nNo live ledger: no live trades (live trading is off unless personal turns it on)\n";
    m << "\nSchedule (ET, trading days): hourly 04:00-08:00, every 15 minutes 08:30-10:30, hourly 11:00-16:00 (to 13:00 on an early close);"
         " after hours, overnight, weekends and holidays only when there is a new fill (marked * above).\n";
    std::string subject = "OSA trades " + now.day + " " + now.hm + " ET" + (kind == "trade" ? " (new trade)" : "") +
                          (any_paper ? ": paper P/L " + money(paper_total) : "");

    if(!do_send) {
        std::cout << "decision: " << why << "\n" << "push: " << push << "\n\nSubject: " << subject << "\n\n" << m.str();
        return 0;
    }
    std::string mail = envne("OSA_ALERT_MAIL_CMD", repo + "/automate/osa_alert_mail.sh");
    std::string pushc = envne("OSA_ALERT_PUSH_CMD", repo + "/automate/osa_alert_push.sh");
    int rm = run_sender(mail, {subject}, m.str());
    int rp = run_sender(pushc, {}, push + "\n");
    std::cout << why << "\nsent: " << subject << " (mail rc " << rm << ", push rc " << rp << ")\n";
    if(rm != 0 && rp != 0) return (rm == 2 && rp == 2) ? 2 : 1;
    if(kind == "scheduled") st.last_slot = d.slot_key;
    if(!max_time.empty() && max_time >= st.last_fill_time) {
        if(max_time > st.last_fill_time) st.last_fill_ids.clear();
        st.last_fill_time = max_time;
        for(auto &x : ids_at_max) st.last_fill_ids.insert(x);
    }
    st.last_sent = now_unix;
    st.last_kind = kind;
    if(!save_state(state_path, st)) { std::cerr << "osa_trade_report: could not write " << state_path << "\n"; }
    return 0;
}
