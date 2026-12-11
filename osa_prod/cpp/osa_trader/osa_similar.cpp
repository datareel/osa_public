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

// osa_similar: similar past setups from the learning database (read only), the C++ production version of
// `python -m osa_sip.similar` (osa_public; docs/automation/osa_similar.md). automate/osa_similar.sh runs it.
//
//   osa_similar --ticker NSPR --day 2026-11-12 --time 16:08          the ticker's decision at that minute
//   osa_similar --day 2026-11-13 --session post --price 0.9 --rsi 85 --toxicity 55 ...   a feature vector
//   osa_similar --label dilution_offering [--days 10]                  the setups with that label
//   options: --days N (default 5) -k N (default 8) --summary --same-day --all-decisions
//            --exports DIR --annotations FILE --history DIR
//   features: --session --price --vs_vwap_pct --rsi --from_high_pct --day_change_pct --toxicity --market_cap
//             --float_pct --news_rating --news_age_min --spy_vs_vwap_pct --spy_day_pct
//
// Test mode (automate/tests/run_osa_similar_tests.sh): osa_similar --hook-test SCRIPT.json runs the trader's hook
// (similar::TraderHook + similar::log_line, the code cpp/bin/osa_trader runs) on a script of entry decisions and
// prints one JSON line per decision: the 'similar' ledger line's data, or null.
//
// Exit codes: 0 done, 1 an error (a bad export), 2 bad options.

#include <cstdio>
#include <iostream>

#include "similar.h"

using namespace otr;
using similar::Setup;

namespace {

const char *USAGE =
    "usage: osa_similar [-h] [--ticker TICKER] [--day DAY] [--time TIME] [--days DAYS] [-k K] [--label LABEL]\n"
    "                   [--same-day] [--all-decisions] [--exports EXPORTS] [--annotations ANNOTATIONS]\n"
    "                   [--history HISTORY] [--summary] [--session SESSION] [--price PRICE]\n"
    "                   [--vs_vwap_pct VS_VWAP_PCT] [--rsi RSI] [--from_high_pct FROM_HIGH_PCT]\n"
    "                   [--day_change_pct DAY_CHANGE_PCT] [--toxicity TOXICITY] [--market_cap MARKET_CAP]\n"
    "                   [--float_pct FLOAT_PCT] [--news_rating NEWS_RATING] [--news_age_min NEWS_AGE_MIN]\n"
    "                   [--spy_vs_vwap_pct SPY_VS_VWAP_PCT] [--spy_day_pct SPY_DAY_PCT]\n";

[[noreturn]] void usage_error(const std::string &msg) {
    std::fputs(USAGE, stderr);
    std::fprintf(stderr, "osa_similar: error: %s\n", msg.c_str());
    std::exit(2);
}

std::string today() {
    std::time_t t = std::time(nullptr);
    std::tm lt{};
    localtime_r(&t, &lt);
    char b[16];
    std::snprintf(b, sizeof b, "%04d-%02d-%02d", lt.tm_year + 1900, lt.tm_mon + 1, lt.tm_mday);
    return b;
}

int to_int(const std::string &opt, const std::string &v) {
    std::string s = strip(v);
    size_t k = (!s.empty() && (s[0] == '+' || s[0] == '-')) ? 1 : 0;
    bool ok = s.size() > k;
    for(size_t i = k; i < s.size() && ok; i++) if(!std::isdigit((unsigned char)s[i]) && s[i] != '_') ok = false;
    if(!ok) usage_error("argument " + opt + ": invalid int value: '" + v + "'");
    std::string t;
    for(char c : s) if(c != '_') t += c;
    return std::stoi(t);
}

int hook_test(const std::string &path) {
    std::string text;
    J doc;
    if(!similar::read_file(path, text) || !reg::loads(text, doc) || !doc.is_object()) { std::fprintf(stderr, "osa_similar: cannot read %s\n", path.c_str()); return 1; }
    similar::BACKGROUND() = get(doc, "background").is_boolean() ? get(doc, "background").get<bool>() : false;
    auto s = [&](const char *k) { return get(doc, k).is_string() ? get(doc, k).get<std::string>() : std::string(); };
    int days = get(doc, "days").is_number() ? (int)get(doc, "days").get<double>() : 5;
    similar::TraderHook &hook = similar::hook_for(s("exports"), s("annotations"), s("history"), s("cache_dir"), days);
    similar::Seen seen;
    J records = get(doc, "records").is_array() ? get(doc, "records") : J::array();
    for(auto &ev : get(doc, "events")) {
        if(ev.contains("prime")) { hook.prime(ev.at("prime").get<std::string>()); continue; }
        if(ev.contains("wait")) { bool ok = hook.wait(ev.at("wait").get<double>()); std::printf("%s\n", ok ? "ready" : "not ready"); continue; }
        auto line = similar::log_line(hook, seen, records, py_str(ev.at("ticker")), get(ev, "row"), py_str(get(ev, "session")), get(ev, "last"),
                                      py_str(ev.at("now")), py_str(ev.at("decision")));
        if(line) {
            J rec = J{{"event", "similar"}};
            for(auto it = line->begin(); it != line->end(); ++it) rec[it.key()] = it.value();
            records.push_back(rec);
        }
        std::printf("%s\n", line ? dumps_compact(*line).c_str() : "null");
    }
    return 0;
}

}  // namespace

int main(int argc, char **argv) {
    std::vector<std::string> args(argv + 1, argv + argc);
    if(args.size() == 2 && args[0] == "--hook-test") return hook_test(args[1]);
    static const std::vector<std::string> VALUED = {"--ticker", "--day", "--time", "--days", "--label", "--exports", "--annotations", "--history",
                                                    "--session", "--price", "--vs_vwap_pct", "--rsi", "--from_high_pct", "--day_change_pct",
                                                    "--toxicity", "--market_cap", "--float_pct", "--news_rating", "--news_age_min",
                                                    "--spy_vs_vwap_pct", "--spy_day_pct"};
    static const std::vector<std::string> FLAGS = {"--same-day", "--all-decisions", "--summary", "--help"};
    std::map<std::string, std::string> val;
    std::set<std::string> flag;
    for(size_t i = 0; i < args.size(); i++) {
        std::string a = args[i], v;
        bool has_v = false;
        if(a == "-h") { std::fputs(USAGE, stdout); std::printf("\nSimilar setups from the learning database (read only).\n"); return 0; }
        if(a.rfind("-k", 0) == 0 && a.rfind("--", 0) != 0) {
            std::string rest = a.substr(2);
            if(!rest.empty() && rest[0] == '=') rest = rest.substr(1);
            if(rest.empty()) {
                if(i + 1 >= args.size()) usage_error("argument -k: expected one argument");
                rest = args[++i];
            }
            val["-k"] = rest;
            continue;
        }
        if(a.rfind("--", 0) != 0) usage_error("unrecognized arguments: " + a);
        size_t eq = a.find('=');
        if(eq != std::string::npos) { v = a.substr(eq + 1); a = a.substr(0, eq); has_v = true; }
        std::vector<std::string> hits;
        for(auto &o : VALUED) if(o == a) hits = {o};
        for(auto &o : FLAGS) if(o == a) hits = {o};
        if(hits.empty()) {
            for(auto &o : VALUED) if(o.rfind(a, 0) == 0) hits.push_back(o);
            for(auto &o : FLAGS) if(o.rfind(a, 0) == 0) hits.push_back(o);
        }
        if(hits.empty()) usage_error("unrecognized arguments: " + args[i]);
        if(hits.size() > 1) {
            std::string m;
            for(size_t k = 0; k < hits.size(); k++) m += (k ? ", " : "") + hits[k];
            usage_error("ambiguous option: " + a + " could match " + m);
        }
        std::string o = hits[0];
        if(std::find(FLAGS.begin(), FLAGS.end(), o) != FLAGS.end()) {
            if(has_v) usage_error("argument " + o + ": ignored explicit argument '" + v + "'");
            if(o == "--help") { std::fputs(USAGE, stdout); std::printf("\nSimilar setups from the learning database (read only).\n"); return 0; }
            flag.insert(o);
            continue;
        }
        if(!has_v) {
            if(i + 1 >= args.size() || (args[i + 1].size() > 1 && args[i + 1][0] == '-' && !std::isdigit((unsigned char)args[i + 1][1]) && args[i + 1][1] != '.'))
                usage_error("argument " + o + ": expected one argument");
            v = args[++i];
        }
        val[o] = v;
    }
    auto opt = [&](const char *k, const std::string &d = "") { auto it = val.find(k); return it == val.end() ? d : it->second; };
    int days = val.count("--days") ? to_int("--days", val["--days"]) : 5;
    int k = val.count("-k") ? to_int("-k", val["-k"]) : 8;
    std::string ticker = opt("--ticker"), label = opt("--label"), tm = opt("--time");
    try {
        std::string day = val.count("--day") ? similar::civil_from_days(similar::day_number(val["--day"])) : today();
        int minute = 24 * 60 - 1;
        if(!tm.empty()) {
            bool ok = (tm.size() == 4 || tm.size() == 5);
            size_t c = tm.find(':');
            if(ok) ok = c != std::string::npos && (c == 1 || c == 2) && tm.size() - c - 1 == 2;
            for(size_t i = 0; ok && i < tm.size(); i++) if(i != c && !std::isdigit((unsigned char)tm[i])) ok = false;
            if(!ok) usage_error("--time is HH:MM");
            minute = std::stoi(tm.substr(0, c)) * 60 + std::stoi(tm.substr(c + 1));
        }
        similar::Library lib(opt("--exports"), opt("--annotations"), opt("--history"));
        std::shared_ptr<Setup> found = (!ticker.empty() && !tm.empty()) ? similar::query_from_db(lib, day, ticker, minute) : nullptr;
        Setup q;
        if(found) q = *found;
        else { q.day = day; q.ticker = ticker.empty() ? "-" : ticker; q.time = similar::hhmm(minute); q.minute = minute; q.outcome = "flags"; }
        for(const char *name : similar::FLAG_FEATURES) {
            auto it = val.find(std::string("--") + name);
            if(it == val.end()) continue;
            std::string n = name;
            if(n == "session" || n == "news_rating") q.features[n] = it->second;
            else if(n == "market_cap") q.features[n] = opt_json(similar::cap_number(it->second));
            else q.features[n] = opt_json(similar::num_(J(it->second)));
        }
        if(q.features.empty() && label.empty()) usage_error("no setup: give --ticker/--day/--time of a decision in the learning DB, feature flags or --label");
        similar::Result r = similar::search(lib, q, k, days, label, flag.count("--same-day") > 0, !flag.count("--all-decisions"));
        std::string out = flag.count("--summary") ? r.summary : similar::format_result(r);
        std::fwrite(out.data(), 1, out.size(), stdout);
        std::fputc('\n', stdout);
        return 0;
    } catch(const std::exception &e) {
        std::fprintf(stderr, "osa_similar: %s\n", e.what());
        return 1;
    }
}
