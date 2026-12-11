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

// osa_macro: the macro events command line (automate/osa_macro.sh), the C++ production version of osa_public
// python/osa_macro/osa_macro/cli.py. Same commands, options and output:
//
//   list [--from DAY] [--days N] [--types all|CPI,FOMC]   the calendar's events (enabled types unless --types)
//   next [--from DAY]                                       the next CPI and FOMC
//   check [--file PATH]                                     validate the calendar (exit 1 on errors)
//   set DAY EVENT [STEP] [--consensus k=v ...] [--actual k=v ...] [--prior k=v ...] [--tone N] [--source TEXT]
//                                                           record a reading (STEP: -2..2 or a name; 'clear' removes
//                                                           the manual step), then publish
//   react DAY EVENT [--dry-run] [--bars FILE]               the market reaction from Alpaca 1 minute bars (SPY, QQQ,
//                                                           TLT, UUP; keys from the environment only); --bars: a saved
//                                                           {symbol: [bars]} file instead (PROD test option)
//   show DAY [EVENT]                                        the day's readings
//   publish                                                 rebuild $OSA_DATA/proc/macro/events.json
//   install [--yes] [--force]                               copy the repo calendar to $OSA_DATA/etc (dry run unless --yes)
//   news [--from DAY] [--days N]                            PROD only: the calendar's CPI / FOMC next to the news
//                                                           calendar's (db/news/calendar, cpp/bin/osa_news_calendar):
//                                                           a date or time the two disagree on is flagged
//
// Test options (never in production): OSA_MACRO_NOW=YYYY-MM-DDTHH:MM:SS fixes the clock; OSA_MACRO_BARS=FILE is react's
// bars ({symbol: [Alpaca bars]}) instead of a fetch.

#include <sys/wait.h>

#include <fstream>
#include <iostream>
#include <sstream>

#include "alpaca_bars.h"
#include "macro.h"

namespace mc = osa_macro;
namespace fs = std::filesystem;
using mc::J;

static mc::When clock_now() {
    std::string fixed = mc::env("OSA_MACRO_NOW");
    return fixed.empty() ? mc::now_local() : mc::parse_when(fixed);
}

static int usage(const std::string &why = "") {
    if(!why.empty()) std::fprintf(stderr, "osa_macro.sh: error: %s\n", why.c_str());
    std::fprintf(stderr, "usage: osa_macro.sh {list,next,check,set,react,show,publish,install,news} ...\n");
    return 2;
}

struct Args {
    std::vector<std::string> pos;
    std::map<std::string, std::string> opt;
    std::map<std::string, std::vector<std::string>> many;
    std::set<std::string> flags;
};
// argparse-like: --x V options, nargs='*' lists, switches
static bool parse(int argc, char **argv, int from, const std::set<std::string> &with_value, const std::set<std::string> &lists,
                  const std::set<std::string> &switches, Args &a, std::string &err) {
    for(int i = from; i < argc; i++) {
        std::string s = argv[i];
        if(s.rfind("--", 0) == 0) {
            std::string k = s, v;
            size_t eq = s.find('=');
            bool inl = eq != std::string::npos;
            if(inl) { k = s.substr(0, eq); v = s.substr(eq + 1); }
            if(with_value.count(k)) {
                if(!inl) { if(i + 1 >= argc) { err = "argument " + k + ": expected one argument"; return false; } v = argv[++i]; }
                a.opt[k] = v;
            } else if(lists.count(k)) {
                auto &l = a.many[k];
                if(inl) l.push_back(v);
                while(i + 1 < argc && std::string(argv[i + 1]).rfind("--", 0) != 0) l.push_back(argv[++i]);
            } else if(switches.count(k) && !inl) a.flags.insert(k);
            else { err = "unrecognized arguments: " + s; return false; }
        } else a.pos.push_back(s);
    }
    return true;
}

// _kv: name=number items -> {name: float}; null when none
static J kv(const Args &a, const std::string &k, bool &bad, std::string &what) {
    auto it = a.many.find(k);
    if(it == a.many.end() || it->second.empty()) return J();
    J out = J::object();
    for(auto &item : it->second) {
        size_t eq = item.find('=');
        std::string name = eq == std::string::npos ? item : item.substr(0, eq), v = eq == std::string::npos ? "" : item.substr(eq + 1);
        double f;
        if(!reg::py_float_str(v, f)) { bad = true; what = otr::py_repr_str(item) + ": expected name=number"; return J(); }
        out[mc::strip(name)] = f;
    }
    return out;
}

static long today_or(const Args &a) {
    auto it = a.opt.find("--from");
    return it != a.opt.end() && !it->second.empty() ? mc::day_num(it->second) : clock_now().day;
}

static int cmd_list(const Args &a) {
    long day = today_or(a);
    long days = a.opt.count("--days") ? std::stol(a.opt.at("--days")) : 45;
    std::string types = a.opt.count("--types") ? a.opt.at("--types") : "";
    J cal = mc::load_calendar();
    auto evs = mc::upcoming(day, days, types.empty() ? J() : J(types), cal);
    J rd = mc::load_readings();
    for(auto &e : evs) {
        mc::Reading r = mc::reading(e.date, e.event, rd, cal);
        std::printf("%s %s %s ET  %s %s %s%s\n", e.date_iso().c_str(), mc::weekday_abbr(e.date).c_str(), e.time.c_str(), mc::ljust(e.event, 13).c_str(),
                    mc::ljust(e.label, 24).c_str(), e.confirmed ? "" : "(tentative) ", r.text().c_str());
    }
    if(evs.empty()) std::printf("no events from %s for %ld days\n", mc::civil_from_days(day).c_str(), days);
    return 0;
}

static int cmd_next(const Args &a) {
    long today = today_or(a);
    J cal = mc::load_calendar();
    auto evs = mc::upcoming(today, 800, J("all"), cal);
    for(const char *g : {"CPI", "FOMC"}) {
        const mc::Event *nx = nullptr;
        for(auto &e : evs) if(e.group == g) { nx = &e; break; }
        if(nx) std::printf("%s: %s %s ET (%s)\n", g, nx->date_iso().c_str(), nx->time.c_str(), nx->ref.c_str());
        else std::printf("%s: none in the calendar\n", g);
    }
    return 0;
}

static int cmd_check(const Args &a) {
    std::string path = a.opt.count("--file") ? a.opt.at("--file") : mc::calendar_path();
    J doc;
    try { doc = otr::pyjson::read_json(path); } catch(const std::exception &e) {
        std::printf("ERROR %s: %s\n", path.c_str(), e.what());
        return 1;
    }
    auto ve = mc::validate(doc);
    auto evs = mc::all_events(doc);
    std::vector<std::string> types;
    J td = mc::get(doc, "types");
    if(mc::truthy(td) && td.is_object())
        for(auto it = td.begin(); it != td.end(); ++it) types.push_back(it.key() + (mc::truthy(mc::get(it.value(), "enabled")) ? "" : " (off)"));
    std::printf("%s: %zu events, types %s\n", path.c_str(), evs.size(), mc::join(types, ", ").c_str());
    for(const char *g : {"CPI", "FOMC", "PPI", "NFP", "PCE"}) {
        std::vector<long> ds;
        for(auto &e : evs) if(e.group == g) ds.push_back(e.date);
        std::string line = "  " + mc::ljust(g, 5) + " " + mc::rjust(std::to_string(ds.size()), 3);
        if(!ds.empty()) line += "  " + mc::civil_from_days(*std::min_element(ds.begin(), ds.end())) + " .. " + mc::civil_from_days(*std::max_element(ds.begin(), ds.end()));
        else line += "  (none: the owner to fill)";
        std::printf("%s\n", line.c_str());
    }
    for(auto &w : ve.second) std::printf("WARN  %s\n", w.c_str());
    for(auto &e : ve.first) std::printf("ERROR %s\n", e.c_str());
    if(ve.first.empty()) std::printf("OK\n");
    else std::printf("%zu errors\n", ve.first.size());
    return ve.first.empty() ? 0 : 1;
}

static int cmd_set(const Args &a) {
    if(a.pos.size() < 2) return usage("the following arguments are required: day, event");
    if(a.pos.size() > 3) return usage("unrecognized arguments: " + a.pos[3]);
    long day = mc::day_num(a.pos[0]);
    std::string name = mc::upper(a.pos[1]);
    J cal = mc::load_calendar();
    J td = mc::truthy(mc::get(cal, "types")) ? mc::get(cal, "types") : J::object();
    if(!td.contains(name)) {
        std::vector<std::string> ks;
        for(auto it = td.begin(); it != td.end(); ++it) ks.push_back(it.key());
        std::printf("unknown event type %s (the calendar has %s)\n", name.c_str(), mc::join(ks, ", ").c_str());
        return 2;
    }
    bool clear = false;
    J manual;
    if(a.pos.size() == 3) {
        if(a.pos[2] == "clear") clear = true;
        else {
            mc::OptI s = mc::step_from_name(a.pos[2]);
            if(!s) {
                std::printf("%s is not a step (-2..2, very_hot / hot / in_line / cool / very_cool, very_hawkish / hawkish / neutral / dovish / very_dovish)\n",
                            otr::py_repr_str(a.pos[2]).c_str());
                return 2;
            }
            manual = *s;
        }
    }
    bool bad = false;
    std::string what;
    J consensus = kv(a, "--consensus", bad, what), prior, actual;
    if(!bad) prior = kv(a, "--prior", bad, what);
    if(!bad) actual = kv(a, "--actual", bad, what);
    if(bad) { std::fprintf(stderr, "%s\n", what.c_str()); return 1; }
    if(!mc::truthy(actual)) actual = J::object();
    if(a.opt.count("--tone")) {
        double t;
        if(!reg::py_float_str(a.opt.at("--tone"), t)) return usage("argument --tone: invalid float value: " + otr::py_repr_str(a.opt.at("--tone")));
        actual["tone"] = t;
    }
    J fields = J{{"consensus", consensus}, {"prior", prior}, {"actual", actual.empty() ? J() : actual},
                 {"source", a.opt.count("--source") ? J(a.opt.at("--source")) : J()}, {"manual_step", manual}};
    mc::When now = clock_now();
    J rec = mc::update_reading(day, name, "", fields, now.iso_seconds());
    if(clear) {
        J doc = mc::read_json(mc::readings_path());
        std::string key = mc::civil_from_days(day) + "/" + name;
        doc["readings"][key].erase("manual_step");
        mc::atomic_write_json(mc::readings_path(), doc);
    }
    mc::Reading r = mc::reading(day, name, mc::load_readings(), mc::load_calendar());
    std::string t = r.text();
    std::printf("%s %s: %s  %s\n", mc::civil_from_days(day).c_str(), name.c_str(), t.empty() ? "no reading" : t.c_str(), mc::dumps_compact(rec).c_str());
    mc::write_published(now);
    return 0;
}

// the day's 1 minute bars of the reaction symbols, 07:30-16:05 ET (cli.fetch_rows: Alpaca SIP, raw; the keys from the
// environment only, never printed): {symbol: [{t, o, h, l, c, v, ...}]}
static J fetch_rows(long day, std::string &err) {
    std::string key = osafetch::secret("APCA_API_KEY_ID"), sec = osafetch::secret("APCA_API_SECRET_KEY");
    if(key.empty() || sec.empty()) { err = "no Alpaca keys in the environment (osa_market_keys.sh)"; return J(); }
    int64_t start = osafetch::et_epoch(day, 7, 30), end = osafetch::et_epoch(day, 16, 5);
    std::string syms;
    for(auto &sg : mc::REACTION_SIGNS()) syms += (syms.empty() ? "" : ",") + sg.first;
    J out = J::object();
    for(auto &sg : mc::REACTION_SIGNS()) out[sg.first] = J::array();
    std::string token;
    try {
        for(int page = 0; page < 50; page++) {
            std::vector<std::pair<std::string, std::string>> q = {{"symbols", syms}, {"timeframe", "1Min"}, {"start", osafetch::iso_utc(start)},
                {"end", osafetch::iso_utc(end)}, {"limit", "10000"}, {"feed", "sip"}, {"adjustment", "raw"}, {"sort", "asc"}};
            if(!token.empty()) q.push_back({"page_token", token});
            std::string body = osafetch::http_get(std::string(osafetch::BARS_URL) + "?" + osafetch::query(q),
                                                  {"APCA-API-KEY-ID: " + key, "APCA-API-SECRET-KEY: " + sec, "Accept: application/json"}, 30, {key, sec});
            J doc = otr::pyjson::loads(body);
            if(doc.contains("bars") && doc["bars"].is_object())
                for(auto it = doc["bars"].begin(); it != doc["bars"].end(); ++it)
                    if(it->is_array()) for(auto &r : *it) out[it.key()].push_back(r);
            token = doc.contains("next_page_token") && doc["next_page_token"].is_string() ? doc["next_page_token"].get<std::string>() : "";
            if(token.empty()) break;
        }
    } catch(const std::exception &e) { err = e.what(); return J(); }
    return out;
}

static int cmd_react(const Args &a) {
    if(a.pos.size() != 2) return usage("the following arguments are required: day, event");
    long day = mc::day_num(a.pos[0]);
    std::string ev = mc::upper(a.pos[1]);
    J cal = mc::load_calendar();
    std::vector<mc::Event> evs;
    for(auto &e : mc::events(day, J("all"), cal)) if(e.event == ev || e.group == ev) evs.push_back(e);
    if(evs.empty()) { std::printf("no %s on %s in the calendar\n", a.pos[1].c_str(), mc::civil_from_days(day).c_str()); return 2; }
    const mc::Event &e = evs[0];
    J rows;
    if(!mc::env("OSA_MACRO_BARS").empty()) rows = mc::read_json(mc::env("OSA_MACRO_BARS"));    // test option
    else if(a.opt.count("--bars")) rows = mc::read_json(a.opt.at("--bars"));
    else {
        std::string err;
        rows = fetch_rows(day, err);
        if(rows.is_null()) { std::fprintf(stderr, "react: %s\n", err.c_str()); return 1; }
    }
    J r = mc::reaction_of(rows, e.at());
    std::printf("%s %s %s: step %s score %s confidence %s  %s\n", mc::civil_from_days(day).c_str(), e.event.c_str(), e.time.c_str(),
                mc::py_str(r["step"]).c_str(), mc::py_str(r["score"]).c_str(), mc::py_str(r["confidence"]).c_str(), mc::dumps_compact(r["moves"]).c_str());
    if(!a.flags.count("--dry-run")) {
        mc::When now = clock_now();
        mc::update_reading(day, e.group, "", J{{"reaction", r}}, now.iso_seconds());
        mc::write_published(now);
    }
    return 0;
}

static int cmd_show(const Args &a) {
    if(a.pos.empty()) return usage("the following arguments are required: day");
    J rs = mc::load_readings();
    std::vector<std::string> keys;
    for(auto it = rs.begin(); it != rs.end(); ++it) keys.push_back(it.key());
    std::sort(keys.begin(), keys.end());
    std::string ev = a.pos.size() > 1 ? mc::upper(a.pos[1]) : "";
    for(auto &k : keys) {
        if(k.rfind(a.pos[0], 0) != 0) continue;
        if(!ev.empty() && !(k.size() >= ev.size() + 1 && k.compare(k.size() - ev.size() - 1, std::string::npos, "/" + ev) == 0)) continue;
        std::printf("%s %s\n", k.c_str(), mc::dumps_compact(rs[k]).c_str());
    }
    return 0;
}

static int cmd_publish() {
    std::string p = mc::write_published(clock_now());
    std::printf("wrote %s\n", p.c_str());
    return 0;
}

static bool same_bytes(const std::string &a, const std::string &b) {
    std::ifstream fa(a, std::ios::binary), fb(b, std::ios::binary);
    std::stringstream sa, sb;
    sa << fa.rdbuf();
    sb << fb.rdbuf();
    return fa && fb && sa.str() == sb.str();
}

static int cmd_install(const Args &a) {
    std::string dst = mc::data_root() + "/etc/macro_calendar.json", src = mc::template_path();
    if(mc::exists(dst) && same_bytes(src, dst)) { std::printf("%s is the repo calendar already\n", dst.c_str()); return 0; }
    if(mc::exists(dst) && !a.flags.count("--force")) { std::printf("%s exists and differs (edited by hand?): not replaced without --force\n", dst.c_str()); return 1; }
    if(!a.flags.count("--yes")) { std::printf("DRY RUN: would copy %s -> %s (add --yes)\n", src.c_str(), dst.c_str()); return 0; }
    std::error_code ec;
    fs::create_directories(fs::path(dst).parent_path(), ec);
    if(mc::exists(dst)) {
        mc::When n = clock_now();
        std::string s = n.iso_seconds();
        std::string stamp = s.substr(0, 4) + s.substr(5, 2) + s.substr(8, 2) + s.substr(11, 2) + s.substr(14, 2) + s.substr(17, 2);
        fs::copy_file(dst, dst.substr(0, dst.size() - 5) + ".json." + stamp, fs::copy_options::overwrite_existing, ec);
    }
    fs::copy_file(src, dst, fs::copy_options::overwrite_existing, ec);
    if(ec) { std::printf("copy failed: %s\n", ec.message().c_str()); return 1; }
    std::printf("copied %s -> %s\n", src.c_str(), dst.c_str());
    return 0;
}

// news: the calendar's CPI / FOMC beside the news calendar's (PROD only; the news calendar is cpp/osa_news_calendar's
// day files <db>/news/calendar/<day>/calendar.jsonl, the last line of each id the current state)
static int cmd_news(const Args &a) {
    long day = today_or(a);
    long days = a.opt.count("--days") ? std::stol(a.opt.at("--days")) : 45;
    std::string db = !mc::env("OSAdb").empty() ? mc::env("OSAdb") : mc::data_root() + "/db";
    std::string dir = !mc::env("OSA_MACRO_NEWS_CALENDAR").empty() ? mc::env("OSA_MACRO_NEWS_CALENDAR") : db + "/news/calendar";
    J cal = mc::load_calendar();
    int bad = 0;
    for(long d = day; d <= day + days; d++) {
        std::string ds = mc::civil_from_days(d);
        std::map<std::string, J> last;
        std::ifstream f(dir + "/" + ds + "/calendar.jsonl");
        std::string line;
        while(std::getline(f, line)) {
            J j;
            try { j = otr::pyjson::loads(line); } catch(const std::exception &) { continue; }
            if(j.is_object() && j.contains("id")) last[mc::py_str(j["id"])] = j;
        }
        std::vector<std::pair<std::string, std::string>> news;     // (group, time_et)
        for(auto &kv : last) {
            const J &j = kv.second;
            std::string kind = mc::py_str(mc::get(j, "kind")), name = mc::lower(mc::py_str(mc::get(j, "name")));
            std::string g;
            if(kind == "central_bank" && name.find("fomc") != std::string::npos) g = "FOMC";
            else if(kind == "macro_release" && (name.find("consumer price index") != std::string::npos || name.find("cpi") == 0)) g = "CPI";
            if(!g.empty()) news.push_back({g, mc::py_str(mc::get(j, "time_et"))});
        }
        std::vector<mc::Event> mine;
        for(auto &e : mc::events(d, J("CPI,FOMC"), cal)) if(e.event == "CPI" || e.event == "FOMC") mine.push_back(e);
        for(auto &e : mine) {
            auto it = std::find_if(news.begin(), news.end(), [&](auto &n) { return n.first == e.group; });
            std::string note = it == news.end() ? "not in the news calendar" : it->second == e.time ? "same" : "news time " + it->second + " DIFFERS";
            if(note != "same") bad++;
            std::printf("%s %s %s ET  macro calendar; news calendar: %s\n", ds.c_str(), mc::ljust(e.event, 5).c_str(), e.time.c_str(), note.c_str());
        }
        for(auto &n : news) {
            bool in = std::any_of(mine.begin(), mine.end(), [&](auto &e) { return e.group == n.first; });
            if(!in) { bad++; std::printf("%s %s %s ET  news calendar only: NOT in the macro calendar\n", ds.c_str(), mc::ljust(n.first, 5).c_str(), n.second.c_str()); }
        }
    }
    std::printf("%s\n", bad ? (std::to_string(bad) + " to look at").c_str() : "the two calendars agree");
    return bad ? 1 : 0;
}

int main(int argc, char **argv) {
    if(mc::env("TZ").empty()) { setenv("TZ", "America/New_York", 1); tzset(); }   // osa_macro.sh's default
    if(argc < 2) return usage("the following arguments are required: cmd");
    std::string cmd = argv[1];
    if(cmd == "-h" || cmd == "--help") {
        std::printf("usage: osa_macro.sh {list,next,check,set,react,show,publish,install,news} ...\n");
        return 0;
    }
    Args a;
    std::string err;
    bool ok = true;
    try {
        if(cmd == "list") { ok = parse(argc, argv, 2, {"--from", "--days", "--types"}, {}, {}, a, err); if(ok && !a.pos.empty()) return usage("unrecognized arguments: " + a.pos[0]); if(ok) return cmd_list(a); }
        else if(cmd == "next") { ok = parse(argc, argv, 2, {"--from"}, {}, {}, a, err); if(ok) return cmd_next(a); }
        else if(cmd == "check") { ok = parse(argc, argv, 2, {"--file"}, {}, {}, a, err); if(ok) return cmd_check(a); }
        else if(cmd == "set") { ok = parse(argc, argv, 2, {"--tone", "--source"}, {"--consensus", "--actual", "--prior"}, {}, a, err); if(ok) return cmd_set(a); }
        else if(cmd == "react") { ok = parse(argc, argv, 2, {"--bars"}, {}, {"--dry-run"}, a, err); if(ok) return cmd_react(a); }
        else if(cmd == "show") { ok = parse(argc, argv, 2, {}, {}, {}, a, err); if(ok) return cmd_show(a); }
        else if(cmd == "publish") return cmd_publish();
        else if(cmd == "install") { ok = parse(argc, argv, 2, {}, {}, {"--yes", "--force"}, a, err); if(ok) return cmd_install(a); }
        else if(cmd == "news") { ok = parse(argc, argv, 2, {"--from", "--days"}, {}, {}, a, err); if(ok) return cmd_news(a); }
        else return usage("argument cmd: invalid choice: " + otr::py_repr_str(cmd));
    } catch(const std::exception &e) {
        std::fprintf(stderr, "osa_macro: %s\n", e.what());
        return 1;
    }
    return usage(err);
}
