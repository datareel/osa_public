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

// journal_view.h: the data of the OSA Journal window in C++ (the production twin of osa_public's
// python/osa_sip/osa_sip/journal_view.py; personal 11/23/2026: every window in PROD and DEV): the fills, round trips and
// loss reviews of a model (core) over some days, read only, as one JSON document the window (cpp/bin/osa_journal_app)
// reads, and the per-trade notes (journal/notes/<day>.json, the only file it writes).
//
//   osa_journal view --day YYYY-MM-DD [--days N] [--core NAME|public|all] [--data DIR]
//       {"core", "cores": [[name, on]], "days": [every ledger day of the core], "shown": [the days shown],
//        "trips": [round trips], "rows": [one per fill, its round trip's fields], "notes": {day: {key: {text, saved}}}}
//   osa_journal note --day YYYY-MM-DD --key KEY [--text TEXT] [--data DIR]     (no text: the note is removed)
//
// Included by osa_journal.cpp after journal_export.h (jx: trades, loss_reviews, review_for).
namespace jv {

using otr::J;
namespace fs = std::filesystem;

using jx::get;
using jx::sget;
using jx::truthy;
using jx::fnum;

inline std::string data_root(const std::string &given) { return given.empty() ? jx::data_root() : given; }

// [(name, on)]: production first, then the cores (off: managers.off)
inline J cores(const std::string &data) {
    J out = J::array();
    out.push_back(J::array({"public", true}));
    std::vector<std::string> names;
    J reg;
    std::ifstream f(data + "/cores/registry.json");
    std::stringstream ss;
    ss << f.rdbuf();
    std::string prod = "public";
    if(f && reg::loads(ss.str(), reg) && reg.is_object()) {
        if(reg.contains("production") && reg["production"].is_string()) prod = reg["production"].get<std::string>();
        if(reg.contains("cores") && reg["cores"].is_object())
            for(auto it = reg["cores"].begin(); it != reg["cores"].end(); ++it) if(it.key() != prod) names.push_back(it.key());
    } else {
        std::error_code ec;
        for(auto &e : fs::directory_iterator(data + "/cores", ec))
            if(fs::exists(e.path() / "core.json", ec)) names.push_back(e.path().filename().string());
    }
    std::sort(names.begin(), names.end());
    for(auto &n : names) out.push_back(J::array({n, !jx::core_off(data, n)}));
    return out;
}

// every day with a ledger of the core, oldest first
inline J ledger_days(const std::string &data, const std::string &core) {
    std::set<std::string> days;
    auto scan = [&](const fs::path &trading) {
        std::error_code ec;
        if(!fs::is_directory(trading, ec)) return;
        for(auto &api : fs::directory_iterator(trading, ec)) {
            if(!api.is_directory(ec)) continue;
            for(auto &mode : fs::directory_iterator(api.path(), ec)) {
                if(!mode.is_directory(ec)) continue;
                std::vector<fs::path> dirs = {mode.path(), mode.path() / "night"};
                for(auto &d : dirs)
                    for(auto &f : fs::directory_iterator(d, ec)) {
                        std::string n = f.path().filename().string();
                        if(n.size() == 16 && n.compare(10, 6, ".jsonl") == 0 && n[0] == '2' && n[4] == '-' && n[7] == '-') days.insert(n.substr(0, 10));
                    }
            }
        }
    };
    std::string c = jx::lower(core.empty() ? "all" : core);
    if(c == "all" || c == "public" || c == "production") scan(fs::path(data) / "trading");
    std::error_code ec;
    for(auto &e : fs::directory_iterator(fs::path(data) / "cores", ec)) {
        std::string n = e.path().filename().string();
        if(c == "all" || c == n) scan(e.path() / "trading");
    }
    J out = J::array();
    for(auto &d : days) out.push_back(d);
    return out;
}

inline std::string leg_kind(const std::string &leg, const std::string &side, const std::string &order_type) {
    if(side == "BUY") return "buy";
    if(!leg.empty() && leg.back() == 't') return "target";
    if((!leg.empty() && leg.back() == 's') || order_type == "STOP_LOSS") return leg.rfind("xs", 0) == 0 ? "stop-out" : "stop";
    for(auto &pk : std::vector<std::pair<std::string, std::string>>{{"nb", "buy"}, {"b", "buy"}, {"xs", "stop-out"}, {"ps", "stop"}, {"fl", "flatten"}})
        if(leg.rfind(pk.first, 0) == 0) return pk.second;
    return "sell";
}

inline long long day_num(const std::string &iso) {          // days since 1970-01-01 of YYYY-MM-DD (0: unreadable)
    int y = 0, m = 0, d = 0;
    if(std::sscanf(iso.c_str(), "%d-%d-%d", &y, &m, &d) != 3) return 0;
    y -= m <= 2;
    long long era = (y >= 0 ? y : y - 399) / 400, yoe = y - era * 400, doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
    return era * 146097 + yoe * 365 + yoe / 4 - yoe / 100 + doy - 719468;
}
inline std::string now_local_iso() {
    time_t t = time(nullptr);
    struct tm l;
    localtime_r(&t, &l);
    char b[32];
    strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S", &l);
    return b;
}

inline J num_or_null(const J &v) { auto x = fnum(v); return x ? J(*x) : J(); }
inline double r2(double v) { return std::round(v * 100.0) / 100.0; }
inline double r1(double v) { return std::round(v * 10.0) / 10.0; }

// seconds since the epoch of a naive ISO time (US Eastern, the ledgers' clock); nullopt when unreadable
inline std::optional<double> iso_secs(const std::string &t) {
    if(t.size() < 19) return std::nullopt;
    struct tm tm {};
    if(!strptime(t.substr(0, 19).c_str(), "%Y-%m-%dT%H:%M:%S", &tm)) return std::nullopt;
    tm.tm_isdst = -1;
    double frac = 0;
    if(t.size() > 20 && t[19] == '.') {             // fractional seconds, as Python's fromisoformat
        size_t e = 20;
        while(e < t.size() && std::isdigit((unsigned char)t[e])) e++;
        frac = std::atof(("0." + t.substr(20, e - 20)).c_str());
    }
    return (double)mktime(&tm) + frac;
}

inline J first_of(const J &d, std::initializer_list<const char *> keys) {
    for(auto k : keys) if(d.is_object() && d.contains(k) && !d[k].is_null() && !(d[k].is_string() && d[k].get<std::string>().empty())) return d[k];
    return J();
}

// book_line (personal 11/25): the Level 2 narrative line the trader wrote for this ticker (journal/book/<TICKER>.jsonl
// in the account's core root): the newest of that kind at or before the fill time, on the same day; '' when none
inline std::string book_line(const std::string &data, const std::string &account, const std::string &ticker, const std::string &time,
                             const std::string &kind) {
    std::string root = data;
    if(account.rfind("core:", 0) == 0) {
        size_t e = account.find(':', 5);
        root = data + "/cores/" + account.substr(5, e == std::string::npos ? std::string::npos : e - 5);
    }
    std::ifstream f(root + "/journal/book/" + ticker + ".jsonl");
    std::string line, best;
    while(std::getline(f, line)) {
        J x = J::parse(line, nullptr, false);
        if(x.is_discarded() || !x.is_object()) continue;
        std::string t = jx::pstr(get(x, "time"));
        if(t.substr(0, 10) == time.substr(0, 10) && t <= time.substr(0, 19) && jx::pstr(get(x, "kind")) == kind) best = jx::pstr(get(x, "text"));
    }
    return best;
}

// (trips, rows) of a core on a day (journal_view.day_trades + rows)
inline void day(const std::string &data, const std::string &core, const std::string &d, J &trips, J &rows) {
    static const std::map<std::string, std::string> EXIT = {{"ext_stop", "stop"}, {"flattened", "flatten"}, {"exit_fallback", "exit refused: fallback sell"},
                                                            {"exit_protect", "exit orders failed: plain stop"}};
    J ts = jx::trades(data, d, core);
    auto reviews = jx::loss_reviews(data, d);
    std::vector<J> day_rows;
    for(auto &t : ts) {
        J rev = jx::review_for(reviews, t);
        // the fills: each order's filled quantity grows with its partial fills: count each part once
        std::map<std::string, double> seen;
        J fills = J::array();
        for(auto &f : t["fills"]) {
            std::string coid = jx::pstr(get(f, "client_order_id"));
            double q = fnum(get(f, "qty")).value_or(0);
            double add = q - (seen.count(coid) ? seen[coid] : 0.0);
            if(add <= 0) continue;
            seen[coid] = q;
            std::string side = sget(f, "side");
            if(side.empty()) side = coid.size() >= 3 && coid.substr(coid.size() - 3).find('b') != std::string::npos ? "BUY" : "SELL";
            auto price = fnum(get(f, "price"));
            J x = {{"account", t["account"]}, {"ticker", t["ticker"]}, {"time", get(f, "time")}, {"side", side},
                   {"kind", leg_kind(sget(f, "leg"), side, sget(f, "order_type"))}, {"leg", sget(f, "leg")},
                   {"order_type", sget(f, "order_type")}, {"qty", add}, {"price", price ? J(*price) : J()},
                   {"value", price && *price ? J(r2(add * *price)) : J()}, {"order_id", coid}};
            fills.push_back(x);
        }
        std::string entry_t, exit_t, last_sell;
        for(auto &f : fills) if(f["side"] == "BUY") { entry_t = jx::pstr(f["time"]); break; }
        for(auto &f : fills) if(f["side"] != "BUY") { exit_t = jx::pstr(f["time"]); last_sell = f["kind"].get<std::string>(); }
        std::string result = sget(t, "result");
        if(result == "Open") exit_t.clear();
        J hold;
        if(!entry_t.empty() && !exit_t.empty()) {
            auto a = iso_secs(entry_t), b = iso_secs(exit_t);
            if(a && b) hold = r1((*b - *a) / 60.0);
        }
        const J &lv = t["plan"];
        auto buy = fnum(get(lv, "Buy_Start")), stop = fnum(get(lv, "Stop_Exit"));
        auto avg_buy = fnum(get(t, "avg_buy"));
        double shares = fnum(get(t, "shares")).value_or(0), net = fnum(get(t, "net")).value_or(0);
        J r_mult;
        if(stop && *stop && avg_buy && *avg_buy > *stop && result != "Open") {
            double risk = (*avg_buy - *stop) * shares;
            if(risk) r_mult = r2(net / risk);
        }
        std::string reason;
        for(auto &e : t["exits"]) {
            std::string ev = sget(e, "event");
            if(ev == "plan_exit") reason = truthy(get(e, "reason")) ? jx::pstr(e["reason"]) : "plan exit";
            else if(ev == "ext_stop") reason = "stop " + jx::pstr(get(e, "stop"));
            else if(EXIT.count(ev)) reason = EXIT.at(ev);
        }
        std::string exit_reason = truthy(get(rev, "exit_reason")) ? jx::pstr(rev["exit_reason"]) : !reason.empty() ? reason : last_sell;
        J trip = {{"account", t["account"]}, {"core", t["core"]}, {"ticker", t["ticker"]}, {"day", d}, {"entry_type", t["entry_type"]},
                  {"session", t["session"]}, {"shares", t["shares"]}, {"avg_buy", t["avg_buy"]}, {"avg_sell", t["avg_sell"]},
                  {"net", t["net"]}, {"net_pct", t["net_pct"]}, {"result", result},
                  {"entry_time", entry_t.empty() ? J() : J(entry_t)}, {"exit_time", exit_t.empty() ? J() : J(exit_t)}, {"hold_min", hold},
                  {"plan", {{"buy", buy ? J(*buy) : J()}, {"stop", stop ? J(*stop) : J()}, {"t1", num_or_null(get(lv, "Sell_Target_1"))},
                            {"t2", num_or_null(get(lv, "Sell_Target_2"))}}},
                  {"exit_reason", exit_reason}, {"r_multiple", r_mult}, {"review", rev},
                  {"mtf", truthy(t["mtf"]) ? t["mtf"] : get(rev, "mtf_entry")}};
        trip["key"] = jx::pstr(trip["account"]) + "|" + jx::pstr(trip["ticker"]) + "|" + entry_t;
        {                                               // the trade driver scorecard (drivers.jsonl) of this round trip
            static std::map<std::string, std::map<std::string, J>> dcache;
            auto &dm = dcache[data + "|" + d];
            if(dm.empty()) for(auto &x : jx::drivers_of(data, d, "all")) dm[jx::drivers_key(x)] = x;
            dm.emplace("", J());
            auto it = dm.find(jx::pstr(trip["core"]) + "|" + d + "|" + jx::pstr(trip["ticker"]));
            trip["drivers"] = it != dm.end() ? J{{"scores", get(it->second, "scores")}, {"parts", get(it->second, "parts")}} : J();
        }
        trip["book_entry"] = entry_t.empty() ? std::string() : book_line(data, jx::pstr(trip["account"]), jx::pstr(trip["ticker"]), entry_t, "entry");
        trip["book_exit"] = exit_t.empty() ? std::string() : book_line(data, jx::pstr(trip["account"]), jx::pstr(trip["ticker"]), exit_t, "exit");
        trips.push_back(trip);
        J tech = first_of(rev, {"tech_entry", "entry_technicals"});
        if(!tech.is_object()) tech = get(get(rev, "technicals"), "entry");
        if(!tech.is_object()) tech = J::object();
        J pats = first_of(rev, {"patterns_entry"});
        if(!pats.is_array()) pats = get(get(rev, "patterns"), "entry");
        std::string ptxt;
        if(pats.is_array()) for(auto &p : pats) if(p.is_object()) ptxt += (ptxt.empty() ? "" : ", ") + jx::pstr(get(p, "name")) + "@" + jx::pstr(get(p, "tf"));
        J news = get(rev, "news");
        std::string ntxt = news.is_array() && !news.empty() ? std::to_string(news.size()) + " (" + jx::pstr(get(news.back(), "time")) + ")" : "";
        for(auto &f : fills) {
            std::string tm = jx::pstr(f["time"]);
            J row = f;
            row["day"] = tm.substr(0, 10);
            row["clock"] = tm.size() >= 19 ? tm.substr(11, 8) : "";
            row["key"] = trip["key"];
            for(const char *k : {"entry_type", "result", "net", "net_pct", "r_multiple", "hold_min", "plan"}) row[k] = trip[k];
            row["exit_reason"] = f["side"] != "BUY" ? trip["exit_reason"] : J("");
            row["vwap"] = num_or_null(first_of(tech, {"vwap"}));
            row["ema9"] = num_or_null(first_of(tech, {"ema9_5m", "ema9"}));
            row["ema20"] = num_or_null(first_of(tech, {"ema20_5m", "ema20"}));
            row["sma50"] = num_or_null(first_of(tech, {"sma50_5m", "sma50"}));
            row["macd_hist"] = num_or_null(first_of(tech, {"macd_hist_5m", "macd_hist"}));
            row["macd_slope"] = num_or_null(first_of(tech, {"macd_hist_slope3_5m", "macd_hist_slope3"}));
            row["rsi"] = num_or_null(first_of(tech, {"rsi14_5m", "rsi14"}));
            row["from_hod"] = num_or_null(first_of(tech, {"pct_from_hod"}));
            row["rel_vol"] = num_or_null(first_of(tech, {"rel_volume_1m", "rel_volume"}));
            row["patterns"] = ptxt;
            row["toxicity"] = get(rev, "toxicity");
            row["news"] = ntxt;
            row["book"] = book_line(data, jx::pstr(trip["account"]), jx::pstr(f["ticker"]), tm, f["side"] == "BUY" ? "entry" : "exit");
            for(auto &n : jx::DRIVER_NAMES()) row["drv_" + n] = get(get(trip["drivers"], "scores"), n);
            day_rows.push_back(row);
        }
    }
    std::stable_sort(day_rows.begin(), day_rows.end(), [](const J &a, const J &b) {
        auto k = [](const J &r) { return jx::pstr(r["time"]) + "\x01" + jx::pstr(r["account"]) + "\x01" + jx::pstr(r["ticker"]); };
        return k(a) < k(b);
    });
    for(auto &r : day_rows) rows.push_back(r);
}

inline std::string notes_path(const std::string &data, const std::string &d) { return data + "/journal/notes/" + d + ".json"; }
inline J load_notes(const std::string &data, const std::string &d) {
    std::ifstream f(notes_path(data, d));
    std::stringstream ss;
    ss << f.rdbuf();
    J j;
    return f && reg::loads(ss.str(), j) && j.is_object() ? j : J::object();
}

inline int view_main(int argc, char **argv) {
    std::string d = jr::today_et(), core = "public", data;
    long n = 1;
    for(int i = 2; i < argc; i++) {
        std::string a = argv[i];
        if(a == "--day" && i + 1 < argc) d = argv[++i];
        else if(a == "--days" && i + 1 < argc) n = std::max(1L, std::atol(argv[++i]));
        else if(a == "--core" && i + 1 < argc) core = argv[++i];
        else if(a == "--data" && i + 1 < argc) data = argv[++i];
        else { std::fprintf(stderr, "osa_journal view: bad option %s\n", a.c_str()); return 64; }
    }
    data = data_root(data);
    J days = ledger_days(data, core), shown = J::array();
    {   // the n ledger days at or before the day (within n * 3 calendar days), else the day itself
        long long end = day_num(d);
        std::vector<std::string> pick;
        for(auto &x : days) {
            long long dd = day_num(x.get<std::string>());
            if(dd <= end && dd > end - n * 3) pick.push_back(x.get<std::string>());
        }
        if((long)pick.size() > n) pick.erase(pick.begin(), pick.end() - n);
        if(pick.empty()) pick.push_back(d);
        for(auto &p : pick) shown.push_back(p);
    }
    J trips = J::array(), rows = J::array(), notes = J::object();
    for(auto &x : shown) {
        day(data, core, x.get<std::string>(), trips, rows);
        notes[x.get<std::string>()] = load_notes(data, x.get<std::string>());
    }
    J attempts = J::array();                            // every attempted entry of the shown days, filled or not (drivers.jsonl)
    for(auto &x : shown) for(auto &dd : jx::drivers_of(data, x.get<std::string>(), core)) attempts.push_back(dd);
    J out = {{"core", core}, {"data", data}, {"cores", cores(data)}, {"days", days}, {"shown", shown}, {"trips", trips}, {"rows", rows}, {"notes", notes}, {"attempts", attempts}};
    std::string s;
    otr::dump_compact(s, out);
    std::printf("%s\n", s.c_str());
    return 0;
}

// the day's net per round trip for the window's "to date" line: {day: [[result, net]]} over every ledger day <= day
inline int totals_main(int argc, char **argv) {
    std::string d = jr::today_et(), core = "public", data;
    for(int i = 2; i < argc; i++) {
        std::string a = argv[i];
        if(a == "--day" && i + 1 < argc) d = argv[++i];
        else if(a == "--core" && i + 1 < argc) core = argv[++i];
        else if(a == "--data" && i + 1 < argc) data = argv[++i];
        else { std::fprintf(stderr, "osa_journal totals: bad option %s\n", a.c_str()); return 64; }
    }
    data = data_root(data);
    J out = J::array();
    for(auto &x : ledger_days(data, core)) {
        if(x.get<std::string>() > d) continue;
        for(auto &t : jx::trades(data, x.get<std::string>(), core)) out.push_back(J::array({t["result"], t["net"]}));
    }
    std::string s;
    otr::dump_compact(s, out);
    std::printf("%s\n", s.c_str());
    return 0;
}

inline int note_main(int argc, char **argv) {
    std::string d, key, text, data;
    for(int i = 2; i < argc; i++) {
        std::string a = argv[i];
        if(a == "--day" && i + 1 < argc) d = argv[++i];
        else if(a == "--key" && i + 1 < argc) key = argv[++i];
        else if(a == "--text" && i + 1 < argc) text = argv[++i];
        else if(a == "--data" && i + 1 < argc) data = argv[++i];
        else { std::fprintf(stderr, "osa_journal note: bad option %s\n", a.c_str()); return 64; }
    }
    if(d.empty() || key.empty()) { std::fprintf(stderr, "osa_journal note: --day and --key are needed\n"); return 64; }
    data = data_root(data);
    J notes = load_notes(data, d);
    auto trim = [](std::string s) { size_t b = s.find_first_not_of(" \t\r\n"); if(b == std::string::npos) return std::string(); return s.substr(b, s.find_last_not_of(" \t\r\n") - b + 1); };
    text = trim(text);
    if(!text.empty()) notes[key] = {{"text", text}, {"saved", now_local_iso()}};
    else notes.erase(key);
    // sort_keys + indent 2 (json.dumps(notes, indent=2, sort_keys=True))
    std::function<J(const J &)> sorted = [&](const J &v) -> J {
        if(!v.is_object()) return v;
        std::vector<std::string> ks;
        for(auto it = v.begin(); it != v.end(); ++it) ks.push_back(it.key());
        std::sort(ks.begin(), ks.end());
        J o = J::object();
        for(auto &k : ks) o[k] = sorted(v[k]);
        return o;
    };
    std::string p = notes_path(data, d);
    std::error_code ec;
    fs::create_directories(fs::path(p).parent_path(), ec);
    std::string tmp = fs::path(p).parent_path().string() + "/." + fs::path(p).filename().string() + "." + std::to_string(getpid()) + ".tmp";
    { std::ofstream f(tmp); f << sorted(notes).dump(2); }
    fs::rename(tmp, p, ec);
    if(ec) { std::fprintf(stderr, "osa_journal note: cannot write %s\n", p.c_str()); return 1; }
    std::printf("OUTPUT %s\n", p.c_str());
    return 0;
}

}  // namespace jv
