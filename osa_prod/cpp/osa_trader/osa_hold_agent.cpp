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

// osa_hold_agent: a Claude_AI hold core's agent at one decision point (hold_agent.h; automate/osa_hold_trader.sh agent),
// the C++ twin of osa_public's `osa_sip_trader.py hold agent` (cores/hold_agent.py run): writes the point's context,
// asks the agent through the backend of the hold settings' agent config (agent_runner.h: claude_code, the default,
// headless with its tools limited to the day's folder and the one decision file; api built but off), then reads the
// decision as the trader will (applied or the fallback, and why, logged once in decisions.jsonl).
//
//   osa_hold_agent --model tam|fam --core NAME --point P [--mode dry_run|virtual] [--data-dir DIR] [--now ISO]
//   P: pick_review | entry_review | warning_review | plan_adjust | nightly_tune
//
// Only a dev hold core (osa_hold_core.sh init) with "agent": {"enabled": true} in its trading/hold_settings_<model>.json;
// never main. Prints the run's JSON; exit 0 applied, 1 fell back, 2 refused, 64 usage. Nothing here schedules anything
// (the hold manager's agent_points does).
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include <cstdio>
#include <iostream>
#include <map>
#include <fstream>

#include "agent_runner.h"
#include <regex>
#include <sstream>
#include "hold_agent.h"

using namespace otr;
using namespace otr::holdtr;

// The universe of an agent_sip_free AI hold core: each stock's raw daily facts, in ticker order (unranked): last close
// and its date, the change over 5, 20 and 60 trading days (%), the distance from the 1 year high and low (%), the 20 day
// average volume. No score, rank, rating or level: the AI judges for itself. Sources, the first that has the stock:
// the model's own bars (<main>/var/osa_hold/<model>/bars_latest.json), the watched stocks' daily bars
// (<main>/all_stocks/<T>/<T>_bars_<stamp>.csv, the newest), the screener table's market columns
// (<main>/screeners/<model>/reports/<model>_candidates.csv: its price, 30 / 90 day change, RSI, ADX, ATR %, 50 / 200
// day averages, 52 week high, dollar volume, sector, next earnings; never its score, rating or reasons).
struct DayBar { std::string date; double h = 0, l = 0, c = 0, v = 0; };

static J facts_of(const std::string &ticker, const std::vector<DayBar> &bars) {
    size_t n = bars.size();
    if(!n || !(bars[n - 1].c > 0)) return J();
    auto r1 = [](double x) { return std::round(x * 10) / 10; };
    double last = bars[n - 1].c;
    J row = J{{"ticker", ticker}, {"date", bars[n - 1].date}, {"close", last}};
    for(size_t k : {5, 20, 60}) if(n > k && bars[n - 1 - k].c > 0) row["chg_" + std::to_string(k) + "d_pct"] = r1((last / bars[n - 1 - k].c - 1) * 100);
    double hi = 0, lo = 1e300, vol = 0;
    for(size_t i = n > 252 ? n - 252 : 0; i < n; i++) { hi = std::max(hi, bars[i].h); if(bars[i].l > 0) lo = std::min(lo, bars[i].l); }
    for(size_t i = n > 20 ? n - 20 : 0; i < n; i++) vol += bars[i].v;
    if(hi > 0) row["from_1y_high_pct"] = r1((last / hi - 1) * 100);
    if(lo > 0 && lo < 1e300) row["from_1y_low_pct"] = r1((last / lo - 1) * 100);
    row["avg_volume_20d"] = std::llround(vol / double(std::min<size_t>(n, 20)));
    return row;
}

static std::vector<std::string> split_csv(const std::string &line) {
    std::vector<std::string> out;
    std::string cur;
    bool q = false;
    for(char ch : line) {
        if(ch == '"') q = !q;
        else if(ch == ',' && !q) { out.push_back(cur); cur.clear(); }
        else if(ch != '\r') cur += ch;
    }
    out.push_back(cur);
    return out;
}

static double dnum(const std::string &s) {
    try { size_t k = 0; double v = std::stod(s, &k); return k ? v : 0; } catch(...) { return 0; }
}

static J hold_universe(const std::string &mainr, const std::string &model) {
    std::map<std::string, J> rows;
    // 1. the model's own bars
    try {
        J doc = pyjson::read_json(mainr + "/var/osa_hold/" + model + "/bars_latest.json");
        const J &d = get(doc, "1d");
        if(d.is_object()) for(auto it = d.begin(); it != d.end(); ++it) {
            std::vector<DayBar> bars;
            if(it.value().is_array()) for(auto &b : it.value()) {
                DayBar x;
                x.date = py_str(b[0]); x.h = fnum(b[2], "high"); x.l = fnum(b[3], "low"); x.c = fnum(b[4], "close"); x.v = fnum(b[5], "volume");
                bars.push_back(x);
            }
            J r = facts_of(it.key(), bars);
            if(!r.is_null()) rows[it.key()] = r;
        }
    } catch(const std::exception &) {}
    // 2. the watched stocks' daily bars
    std::error_code ec;
    for(fs::directory_iterator di(mainr + "/all_stocks", ec), end; !ec && di != end; di.increment(ec)) {
        std::string tk = di->path().filename().string();
        if(rows.count(tk) || !di->is_directory(ec)) continue;
        std::string newest;
        std::error_code ec2;
        for(fs::directory_iterator fi(di->path(), ec2), fend; !ec2 && fi != fend; fi.increment(ec2)) {
            std::string n = fi->path().filename().string();
            if(n.rfind(tk + "_bars_", 0) == 0 && n.size() > 4 && n.substr(n.size() - 4) == ".csv" && n > newest) newest = n;
        }
        if(newest.empty()) continue;
        std::ifstream f((di->path() / newest).string());
        std::string line;
        if(!std::getline(f, line)) continue;
        auto head = split_csv(line);
        auto col = [&](const char *name) { for(size_t i = 0; i < head.size(); i++) if(head[i] == name) return (int)i; return -1; };
        int cd = col("Date"), ch = col("High"), cl = col("Low"), cc = col("Close"), cv = col("Volume");
        if(cd < 0 || ch < 0 || cl < 0 || cc < 0 || cv < 0) continue;
        std::vector<DayBar> bars;
        while(std::getline(f, line)) {
            auto c = split_csv(line);
            if((int)c.size() <= std::max({cd, ch, cl, cc, cv})) continue;
            DayBar x;
            x.date = c[cd]; x.h = dnum(c[ch]); x.l = dnum(c[cl]); x.c = dnum(c[cc]); x.v = dnum(c[cv]);
            if(x.c > 0) bars.push_back(x);
        }
        J r = facts_of(tk, bars);
        if(!r.is_null()) rows[tk] = r;
    }
    // 3. the screener table's market columns (never its judgment)
    std::ifstream f(mainr + "/screeners/" + model + "/reports/" + model + "_candidates.csv");
    std::string line;
    if(std::getline(f, line)) {
        auto head = split_csv(line);
        static const std::vector<std::pair<std::string, std::string>> KEEP = {
            {"Price", "close"}, {"Change_30d", "chg_30d"}, {"Change_90d", "chg_90d"}, {"RSI_14", "rsi_14"}, {"ADX_14", "adx_14"},
            {"ATR_Pct", "atr_pct"}, {"SMA_50", "sma_50"}, {"SMA_200", "sma_200"}, {"High_52W", "high_52w"},
            {"Dollar_Volume", "dollar_volume"}, {"Sector", "sector"}, {"Next_Earnings", "next_earnings"}};
        while(std::getline(f, line)) {
            auto c = split_csv(line);
            if(c.empty() || c[0].empty() || rows.count(c[0])) continue;
            J r = J{{"ticker", c[0]}};
            for(const auto &kv : KEEP)
                for(size_t i = 0; i < head.size() && i < c.size(); i++)
                    if(head[i] == kv.first && !c[i].empty()) {
                        if(kv.first == "Sector" || kv.first == "Next_Earnings") r[kv.second] = c[i];
                        else r[kv.second] = std::round(dnum(c[i]) * 1000) / 1000;
                    }
            rows[c[0]] = r;
        }
    }
    J out = J::array();
    for(auto &kv : rows) out.push_back(kv.second);       // std::map: ticker order
    return out;
}

int main(int argc, char **argv) {
    std::vector<std::string> av(argv + 1, argv + argc);
    std::string model, core_name, point, mode = "off", data_dir, now_s, api = "webull";
    bool have_point = false;
    for(size_t i = 0; i < av.size(); i++) {
        const std::string &x = av[i];
        auto val = [&](std::string &into) {
            if(i + 1 >= av.size()) { std::fprintf(stderr, "osa_hold_agent: error: argument %s: expected one argument\n", x.c_str()); std::exit(64); }
            into = av[++i];
        };
        if(x == "--model") val(model);
        else if(x == "--core") val(core_name);
        else if(x == "--point") { val(point); have_point = true; }
        else if(x == "--mode") val(mode);
        else if(x == "--data-dir") { val(data_dir); data_dir = expand(data_dir); }
        else if(x == "--now") val(now_s);
        else if(x == "--api") val(api);
        else if(x == "--log-level" || x == "--reason") { std::string ignored; val(ignored); }
        else if(x == "--json") {}
        else { std::fprintf(stderr, "osa_hold_agent: error: unrecognized arguments: %s\n", x.c_str()); return 64; }
    }
    if(model != "tam" && model != "fam") { std::fprintf(stderr, "osa_hold_agent: error: --model tam|fam is required\n"); return 64; }
    Core core;
    try {
        check_hold_mode(mode);
        core = resolve_core(model, core_name, data_dir);
    } catch(const HoldError &e) { std::cout << "ERROR: " << e.what() << "\n"; return 2; }
    Paths paths{core.root, model, mode != "off" ? mode : "virtual", api, core.production};
    Settings s;
    try { s = Settings::load(paths.settings()); }
    catch(const HoldError &e) { std::cout << "ERROR: " << e.what() << "\n"; return 2; }
    if(core.production || !py_truthy(get(s.agent, "enabled"))) {
        std::cout << "ERROR: " << model << " core " << core.name << " has no agent (a dev hold core with agent.enabled in "
                  << fs::path(paths.settings()).filename().string() << ")\n";
        return 2;
    }
    if(!have_point || !hold_agent::has(hold_agent::POINTS(), point)) {
        std::cout << "ERROR: unknown point " << (have_point ? point : std::string("None")) << "\n";
        return 2;
    }
    try {
        J cfg = hold_agent::agent_config(s.agent);
        double now;
        if(!now_s.empty()) now = entry_discipline::naive_et(now_s);
        else now = double(agent::wall_now_us() / 1000000);
        std::string why = agent::killed(core.root);
        if(why.empty()) why = agent::outside_windows(cfg, agent::iso_us(hold_agent::us_of(now), true).substr(11, 5));
        if(why.empty()) why = agent::cost_cap(cfg, hold_agent::day_dir(core.root, model, agent::iso_us(hold_agent::us_of(now), true).substr(0, 10)));
        if(!why.empty()) {                  // no agent call outside its windows (11/24): nothing changes
            std::cout << agent::dumps_indent1(J{{"backend", get(cfg, "backend")}, {"ok", true}, {"skipped", why}, {"status", "skipped"}, {"why", why}}) << "\n";
            return 1;
        }
        J book = J::object();
        std::error_code ec;
        if(fs::exists(paths.book(), ec)) book = pyjson::read_json(paths.book());
        else book = empty_book(model, core.name, paths.mode);
        std::vector<J> plans = load_plans(paths.plans());
        J payload = hold_agent::build_context(model, point, now, plans, book);
        // the blank slate (personal 11/27: "The new AI setup will apply to the TAM and FAM models"): the class cone (with
        // its option chains and the sale-day Level 2), the core's own settings and playbook
        // a hold core's etc/ is often the main etc/ (a symlink), so the hold settings' agent keys turn these on too:
        // "blank_slate": true, "sip_free": true (personal 11/30/2026)
        bool blank = point == "trade_plan" && (fs::exists(fs::path(core.root) / "etc" / "agent_blank_slate.on", ec) ||
                                               py_truthy(get(s.agent, "blank_slate")) || py_truthy(get(s.agent, "sip_free")));
        if(blank) {
            const char *m = std::getenv("OSA_CORE_MAIN_DATA");
            std::string mainr = (m && *m) ? std::string(m) : core.root;
            std::string cp = mainr + "/var/internal/screeners/" + model + "/reports/forecast/" + model + "_forecast_latest.json";
            // personal 11/30/2026: "the same will apply for the AI traders under TAM and FAM": the
            // AI hold core (hold settings agent "sip_free": true) is bound by none of the model's judgment: the model's plans keep only the ticker and its last
            // price (no score, rating, reasons, levels, warnings), the model's cone is left out, and "universe" adds the
            // class's whole stock universe as raw daily facts in ticker order (unranked). Its trade plan may name any stock.
            bool sip_free = py_truthy(get(s.agent, "sip_free"));
            if(sip_free) {
                J bare = J::array();
                for(auto &p : payload["plans"]) bare.push_back(J{{"ticker", get(p, "ticker")}, {"last_price", get(p, "last_price")}});
                payload["plans"] = bare;
                payload["universe"] = hold_universe(mainr, model);
                payload["sip_free"] = "The model's judgment is left out: plans[] are only the tickers the model watches, universe[] is "
                                      "raw market data in ticker order. No model rule applies to you: only the limits you set.";
            }
            else try { if(fs::exists(cp, ec)) payload["cone"] = pyjson::read_json(cp); } catch(const std::exception &) {}
            try { payload["your_settings"] = pyjson::read_json(paths.settings()); } catch(const std::exception &) {}
            std::ifstream pf((fs::path(core.root) / "agent" / (model + "_playbook.md")).string());
            std::stringstream ss;
            ss << pf.rdbuf();
            payload["your_playbook"] = ss.str().empty() ? J("(empty: you have not written one yet)") : J(ss.str());
        }
        std::string context = hold_agent::write_context(core.root, model, point, now, payload, cfg);
        std::string decision = py_str(pyjson::read_json(context)["decision_file"]);
        std::string prompt = agent::prompt_text(blank ? "hold_trade_plan_blank" : "hold_" + point);
        J out = py_eq(get(cfg, "backend"), J("api"))       ? agent::run_api(cfg, prompt, context, decision)
                : py_eq(get(cfg, "backend"), J("command")) ? agent::run_command(cfg, prompt, context, decision)
                                                           : agent::run_claude_code(cfg, prompt, context, decision);
        agent::record_cost(fs::path(context).parent_path().string(), point, out);
        long long when = hold_agent::us_of(now);
        if(fs::exists(decision, ec)) { auto m = agent::mtime_us(decision); if(m) when = *m; }
        long long at = std::max(hold_agent::us_of(now), when);
        agent::Decision d = hold_agent::read(core.root, model, point, py_str(payload["key"]), at, cfg, hold_agent::limits_for(plans, book));
        hold_agent::log_decision(core.root, model, hold_agent::us_of(now), d);
        if(d.status == "applied" && blank) {
            // its playbook (agent/<model>_playbook.md), its own settings (any top-level hold setting, same type; never
            // live_ or secret-like keys; backed up and logged) and its screener suggestions
            const J &pb = get(d.value, "playbook");
            if(pb.is_string() && !pb.get<std::string>().empty()) {
                fs::create_directories(fs::path(core.root) / "agent", ec);
                std::ofstream(fs::path(core.root) / "agent" / (model + "_playbook.md"), std::ios::binary) << pb.get<std::string>().substr(0, 6000) << "\n";
            }
            const J &st = get(d.value, "settings");
            if(st.is_array() && !st.empty() && paths.mode != "live") {
                try {
                    J sj = pyjson::read_json(paths.settings());
                    static const std::regex secret("(key|secret|token|password|account)", std::regex::icase);
                    J applied = J::array();
                    for(const auto &p : st) {
                        std::string k = py_str(get(p, "setting"));
                        const J &v = get(p, "value");
                        if(k.empty() || !sj.contains(k) || k.rfind("live_", 0) == 0 || std::regex_search(k, secret) || sj[k].is_object()) continue;
                        bool same = (sj[k].is_number() && v.is_number()) || (sj[k].is_boolean() && v.is_boolean()) ||
                                    (sj[k].is_string() && v.is_string()) || (sj[k].is_array() && v.is_array());
                        if(!same) continue;
                        applied.push_back(J{{"setting", k}, {"old", sj[k]}, {"new", v}, {"reason", get(p, "reason")}});
                        sj[k] = v;
                    }
                    if(!applied.empty()) {
                        std::string stamp = agent::stamp_of_us(hold_agent::us_of(now));
                        fs::copy_file(paths.settings(), paths.settings() + ".bak_self_tune_" + stamp, fs::copy_options::overwrite_existing, ec);
                        std::ofstream(paths.settings() + ".tmp", std::ios::binary) << sj.dump(1) << "\n";
                        fs::rename(paths.settings() + ".tmp", paths.settings(), ec);
                        std::ofstream(fs::path(fs::path(context).parent_path()) / "self_tune.jsonl", std::ios::app) << J{{"applied", applied}}.dump() << "\n";
                        out["self_tune"] = applied;
                    }
                } catch(const std::exception &) {}
            }
            const J &sg = get(d.value, "screener_suggestions");
            if(sg.is_array() && !sg.empty()) {
                const char *m = std::getenv("OSA_CORE_MAIN_DATA");
                fs::path dir = ((m && *m) ? fs::path(m) : fs::path(core.root)) / "var" / "osa_agent_learning";
                fs::create_directories(dir, ec);
                std::ofstream f((dir / "screener_suggestions.jsonl").string(), std::ios::app);
                for(const auto &x : sg) f << J{{"core", core.name}, {"model", model}, {"suggestion", py_str(get(x, "suggestion"))}, {"reason", py_str(get(x, "reason"))}}.dump() << "\n";
            }
        }
        out["context"] = context;
        out["decision"] = decision;
        out["status"] = d.status;
        out["why"] = d.why;
        J notes = J::array();
        for(auto &n : d.notes) notes.push_back(n);
        out["notes"] = notes;
        std::cout << agent::dumps_indent1(out) << "\n";
        return d.status == "applied" ? 0 : 1;
    } catch(const std::exception &e) {
        std::cout << "ERROR: " << e.what() << "\n";
        return 2;
    }
}
