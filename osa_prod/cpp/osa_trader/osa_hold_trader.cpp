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

// osa_hold_trader: the TAM / FAM hold trader (hold_trader.h; automate/osa_hold_trader.sh), the C++ twin of osa_public's
// python/osa_sip/osa_sip/broker/hold.py (osa_sip_trader.py hold).
//
//   osa_hold_trader COMMAND --model tam|fam [--core NAME] [--mode off|dry_run|virtual] [--api webull] [--data-dir DIR] [--json]
//   COMMAND: cycle | stops | status | results | kill [--reason TEXT] | unkill
//            replay --from YYYY-MM-DD [--to YYYY-MM-DD] [--out DIR] [--bars-file FILE]
//   osa_hold_trader script SCRIPT.json WORK      the parity driver (automate/tests/run_osa_hold_trader_tests.sh)
//
// Exit 0 done, 2 a refused mode / bad setting / error, 3 another hold trader run active, 64 usage.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include <sys/file.h>
#include <fcntl.h>
#include <unistd.h>

#include <cstdio>
#include <ctime>
#include <iostream>
#include <regex>

#include "../osa_fetch/alpaca_bars.h"
#include "hold_agent.h"
#include "yahoo_child.h"

using namespace otr;
using namespace otr::holdtr;

static std::string env_s(const char *k) { const char *v = std::getenv(k); return v ? std::string(v) : std::string(); }

struct Args {
    std::string command, model, mode = "off", core, api = "webull", data_dir, first, last, out, bars_file, reason = "manual";
    bool json = false;
};

static int usage(const std::string &why) {
    std::fprintf(stderr, "usage: osa_hold_trader {cycle,stops,status,results,replay,kill,unkill} --model {fam,tam} [--mode MODE] [--core NAME] ...\n");
    if(!why.empty()) std::fprintf(stderr, "osa_hold_trader: error: %s\n", why.c_str());
    return 64;
}

static double now_et() {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    return entry_discipline::utc_to_et(double(ts.tv_sec));
}

// bars rows [[ISO ET, o, h, l, c, v], ...] -> TB
static std::map<std::string, mtf::TB> read_bars_file(const std::string &path) {
    std::map<std::string, mtf::TB> out;
    J doc = pyjson::read_json(path);
    for(auto it = doc.begin(); it != doc.end(); ++it) {
        mtf::TB tb;
        if(it->is_array()) for(auto &r : *it) tb.push(entry_discipline::naive_et(py_str(r[0])), fnum(r[1], "o"), fnum(r[2], "h"), fnum(r[3], "l"), fnum(r[4], "c"), fnum(r[5], "v"));
        out[it.key()] = tb;
    }
    return out;
}
// the bars that exist at the clock's time (no look-ahead)
static HoldTrader::Bars bars_until(const std::map<std::string, mtf::TB> &all, const double &clock) {
    return [&all, &clock](const std::string &sym) -> std::optional<mtf::TB> {
        auto it = all.find(sym);
        if(it == all.end() || it->second.empty()) return std::nullopt;
        const mtf::TB &b = it->second;
        return b.where([&](size_t i) { return b.t[i] < clock; });
    };
}

// the live bars: the provider's 5 minute bars with extended hours (Alpaca, Yahoo backup), once per symbol
static HoldTrader::Bars live_bars() {
    auto cache = std::make_shared<std::map<std::string, std::optional<mtf::TB>>>();
    return [cache](const std::string &symbol) -> std::optional<mtf::TB> {
        auto it = cache->find(symbol);
        if(it != cache->end()) return it->second;
        std::optional<mtf::TB> got;
        try {
            if(env_s("OSA_MARKET_DATA") == "yahoo") got = yahoo_child::bars(symbol, "5d", "5m");
            else {
                auto ans = osafetch::history_many({symbol}, "5d", "5m", true, (int64_t)std::time(nullptr));
                auto f = ans.bars.find(symbol);
                if(f == ans.bars.end() || f->second.empty()) got = yahoo_child::bars(symbol, "5d", "5m");
                else {
                    mtf::TB tb;
                    for(auto &b : f->second) tb.push(entry_discipline::utc_to_et(double(b.t)), b.o, b.h, b.l, b.c, double(b.v));
                    got = tb;
                }
            }
        } catch(const std::exception &) { got = std::nullopt; }
        (*cache)[symbol] = got;
        return got;
    };
}

// the replay's download: 5 minute bars from three days before the first day (cached in DIR/bars.json)
static std::map<std::string, mtf::TB> fetch_bars(const std::vector<std::string> &tickers, long long first, const std::string &cache) {
    J have = J::object();
    std::error_code ec;
    if(fs::exists(cache, ec)) { try { have = pyjson::read_json(cache); } catch(const std::exception &) { have = J::object(); } }
    std::vector<std::string> want;
    for(auto &t : tickers) if(!have.contains(t)) want.push_back(t);
    if(!want.empty()) {
        auto ans = osafetch::history_many(want, "60d", "5m", false, (int64_t)std::time(nullptr), "sip", 15, first - 3);
        for(auto &t : want) {
            J rows = J::array();
            auto f = ans.bars.find(t);
            if(f != ans.bars.end())
                for(auto &b : f->second)
                    rows.push_back(J::array({iso_s(entry_discipline::utc_to_et(double(b.t))), double(b.o), double(b.h), double(b.l), double(b.c), double(b.v)}));
            have[t] = rows;
        }
        fs::create_directories(fs::path(cache).parent_path());
        std::ofstream(cache) << dumps_compact(have);
    }
    std::string tmp = cache + ".read";
    std::ofstream(tmp) << dumps_compact(have);
    auto out = read_bars_file(tmp);
    fs::remove(tmp, ec);
    return out;
}

// ---- replay (hold_replay.py) ----
struct ReplayOut { J rows; std::string summary; };
static ReplayOut replay(const std::string &model, const std::vector<J> &plans, long long first, long long last, const std::string &out,
                        Settings s, const std::map<std::string, mtf::TB> &bars, const std::string &core, const std::string &api) {
    s.start_day = virt::date_s(first);
    Paths paths{out + "/data", model, "virtual", api, true};
    static double clock;
    clock = virt::at(first, OPEN);
    auto bf = bars_until(bars, clock);
    auto broker = make_broker("virtual", paths, s, core, bf, [] { return clock; });
    HoldTrader tr(model, paths, s, broker.get(), bf, [] { return clock; }, core, [plans] { return plans; });
    for(long long day : trading_days(first, last)) {
        for(auto &[t, kind] : schedule(model, day, s)) {
            clock = t;
            tr.clear_bars();
            if(kind == "cycle") tr.cycle(t);
            else tr.stops(t);
        }
    }
    double end = virt::at(last, CLOSE) + 300;
    clock = end;
    tr.clear_bars();
    J pmap = J::object();
    for(auto &p : plans) pmap[py_str(p["id"])] = p;
    J rows = tr.results(pmap, end);
    return {rows, summarize(model, rows, tr)};
}

static long long parse_day(const std::string &d) {
    std::regex re("^\\d{4}-\\d{2}-\\d{2}$");
    if(!std::regex_match(d, re)) throw HoldError("Invalid isoformat string: " + pyjson::py_repr(d));
    return day_of(entry_discipline::naive_et(d + "T00:00:00"));
}

static int replay_command(const Args &a, const Core &core, const Settings &s) {
    if(a.first.empty()) { std::cout << "ERROR: replay needs --from YYYY-MM-DD\n"; return 64; }
    long long first = parse_day(a.first);
    long long last = a.last.empty() ? day_of(now_et()) : parse_day(a.last);
    std::string folder = a.out;
    if(folder.empty()) {
        std::string tmpl = (fs::temp_directory_path() / ("hold_replay_" + a.model + "_XXXXXX")).string();
        std::vector<char> buf(tmpl.begin(), tmpl.end());
        buf.push_back(0);
        if(!mkdtemp(buf.data())) throw HoldError("cannot make a replay folder");
        folder = buf.data();
    }
    fs::create_directories(folder);
    std::vector<J> plans;
    double start = virt::at(first, 0);
    for(auto &p : load_plans(core.root + "/screeners/" + a.model + "/reports/" + a.model + "_plans.json"))
        if(naive(p["issued"]) >= start - 86400) plans.push_back(p);
    std::map<std::string, mtf::TB> bars;
    if(!a.bars_file.empty()) bars = read_bars_file(a.bars_file);
    else {
        std::set<std::string> t;
        for(auto &p : plans) t.insert(py_str(p["product"]));
        bars = fetch_bars(std::vector<std::string>(t.begin(), t.end()), first, folder + "/bars.json");
    }
    ReplayOut r = replay(a.model, plans, first, last, folder, s, bars, core.name, a.api);
    if(!r.rows.empty()) std::ofstream(folder + "/results.csv", std::ios::binary) << results_csv(r.rows);
    std::string text;
    reg::dump_value(text, r.rows, 0, false);
    std::ofstream(folder + "/results.json", std::ios::binary) << text;
    std::ofstream(folder + "/summary.txt", std::ios::binary) << r.summary;
    std::cout << r.summary << "written: " << folder << "\n";
    return 0;
}

// Python's repr of the cycle's summary dict {'time': ..., 'placed': n, 'killed': ...}
static std::string dict_repr(const J &d) {
    std::string out = "{";
    bool first = true;
    for(auto it = d.begin(); it != d.end(); ++it) {
        out += (first ? "" : ", ") + pyjson::py_repr(it.key()) + ": " + py_repr_value(*it);
        first = false;
    }
    return out + "}";
}
static std::string dumps_indent(const J &v) { std::string t; reg::dump_value(t, v, 0, false); return t; }

// a Claude_AI hold core's agent (hold_agent.h): a dev core whose hold settings turn it on; else none
static HoldTrader::AgentFn agent_fn(const Settings &s, bool production, const std::string &root, const std::string &model) {
    if(production || !py_truthy(get(s.agent, "enabled"))) return nullptr;
    J cfg = hold_agent::agent_config(s.agent);
    return [cfg, root, model](double now, const std::vector<J> &plans, const J &book) -> std::optional<Controls> {
        return hold_agent::controls(root, model, now, cfg, hold_agent::limits_for(plans, book));
    };
}
// an ai_trader hold core (agent.own_trades, 11/24): its agent's own plans instead of the model's; else none (the model's)
static HoldTrader::PlansFn own_plans_fn(const Settings &s, bool production, const std::string &root, const std::string &model,
                                        HoldTrader::Clock clock) {
    if(production || !py_truthy(get(s.agent, "own_trades"))) return nullptr;
    J cfg = hold_agent::agent_config(s.agent);
    return [cfg, root, model, clock] { return hold_agent::own_plans(root, model, clock(), cfg); };
}
static void put_file(const std::string &path, const std::string &text, const std::string &mtime) {
    fs::create_directories(fs::path(path).parent_path());
    std::ofstream(path, std::ios::binary) << text;
    struct tm t{};
    std::sscanf(mtime.c_str(), "%d-%d-%dT%d:%d:%d", &t.tm_year, &t.tm_mon, &t.tm_mday, &t.tm_hour, &t.tm_min, &t.tm_sec);
    t.tm_year -= 1900; t.tm_mon -= 1; t.tm_isdst = -1;
    struct timespec ts[2];
    ts[0].tv_sec = ts[1].tv_sec = mktime(&t);
    ts[0].tv_nsec = ts[1].tv_nsec = 0;
    utimensat(AT_FDCWD, path.c_str(), ts, 0);
}

// ---- the parity driver: a script of passes on given plans and bars ----
// SCRIPT: {"model", "mode": virtual | dry_run, "core", "production", "settings": {...}, "plans": [...],
//          "bars": {SYM: [[ISO ET, o, h, l, c, v], ...]}, "steps": [{"now": ISO, "op": cycle | stops | status | results}]}
// WORK gets the core's data root (WORK/data: trading/...) and out.jsonl (one result per step).
static int script_command(const std::string &script_path, const std::string &work) {
    J sc = pyjson::read_json(script_path);
    std::string model = py_str(sc["model"]), mode = sc.contains("mode") ? py_str(sc["mode"]) : "virtual";
    std::string core = sc.contains("core") ? py_str(sc["core"]) : "main";
    bool production = sc.contains("production") ? py_truthy(sc["production"]) : true;
    std::string root = work + "/data";
    fs::create_directories(root + "/trading");
    std::ofstream(root + "/trading/hold_settings_" + model + ".json") << dumps_compact(sc.contains("settings") ? sc["settings"] : J::object());
    if(sc.contains("events") && !sc["events"].is_null()) {      // the macro events (hold_macro.h reads OSA_CORE_MAIN_DATA's)
        fs::create_directories(root + "/proc/macro");
        std::ofstream(root + "/proc/macro/events.json") << dumps_compact(sc["events"]);
        setenv("OSA_CORE_MAIN_DATA", root.c_str(), 1);
    }
    Paths paths{root, model, mode, "webull", production};
    Settings s = Settings::load(paths.settings());
    std::string tmp = work + "/.bars.json";
    std::ofstream(tmp) << dumps_compact(sc.contains("bars") ? sc["bars"] : J::object());
    auto bars = read_bars_file(tmp);
    fs::remove(tmp);
    std::vector<J> plans;
    for(auto &p : sc["plans"]) plans.push_back(p);
    static double clock;
    clock = entry_discipline::naive_et(py_str(sc["steps"][0]["now"]));
    auto bf = bars_until(bars, clock);
    auto broker = make_broker(mode, paths, s, core, bf, [] { return clock; });
    HoldTrader::PlansFn pf = own_plans_fn(s, production, root, model, [] { return clock; });
    if(!pf) pf = [plans] { return plans; };
    HoldTrader tr(model, paths, s, broker.get(), bf, [] { return clock; }, core, pf, agent_fn(s, production, root, model));
    // the canned decisions of a Claude_AI hold core's cases: {"path" (under the root), "text", "mtime" (naive local ISO)}
    if(sc.contains("agent_files")) for(auto &af : sc["agent_files"]) put_file(root + "/" + py_str(af["path"]), py_str(af["text"]), py_str(af["mtime"]));
    std::string out;
    for(auto &step : sc["steps"]) {
        clock = entry_discipline::naive_et(py_str(step["now"]));
        tr.clear_bars();
        std::string op = py_str(step["op"]);
        J rec = J::object();
        rec["op"] = op;
        if(op == "cycle") rec["ok"] = tr.cycle(clock);
        else if(op == "stops") { J sold = J::array(); for(auto &x : tr.stops(clock)) sold.push_back(x); rec["ok"] = sold; }
        else if(op == "status") rec["ok"] = tr.status();
        else if(op == "results") rec["ok"] = tr.results(std::nullopt, clock);
        else if(op == "write_status") rec["ok"] = write_status(tr, root, s.owner, clock);
        else { std::fprintf(stderr, "unknown op %s\n", op.c_str()); return 2; }
        out += dumps_compact(rec) + "\n";
    }
    std::ofstream(work + "/out.jsonl", std::ios::binary) << out;
    return 0;
}

int main(int argc, char **argv) {
    std::vector<std::string> av(argv + 1, argv + argc);
    if(!av.empty() && av[0] == "script") {
        if(av.size() != 3) return usage("script SCRIPT.json WORK");
        try { return script_command(av[1], av[2]); }
        catch(const std::exception &e) { std::fprintf(stderr, "ERROR: %s\n", e.what()); return 2; }
    }
    Args a;
    static const std::set<std::string> commands = {"cycle", "stops", "status", "results", "replay", "kill", "unkill"};
    for(size_t i = 0; i < av.size(); i++) {
        const std::string &x = av[i];
        auto val = [&](std::string &into) { if(i + 1 >= av.size()) throw std::runtime_error("argument " + x + ": expected one argument"); into = av[++i]; };
        try {
            if(x == "--model") val(a.model);
            else if(x == "--mode") val(a.mode);
            else if(x == "--core") val(a.core);
            else if(x == "--api") val(a.api);
            else if(x == "--data-dir") { val(a.data_dir); a.data_dir = expand(a.data_dir); }
            else if(x == "--from") val(a.first);
            else if(x == "--to") val(a.last);
            else if(x == "--out") { val(a.out); a.out = expand(a.out); }
            else if(x == "--bars-file") { val(a.bars_file); a.bars_file = expand(a.bars_file); }
            else if(x == "--reason") val(a.reason);
            else if(x == "--log-level") { std::string ignored; val(ignored); }
            else if(x == "--json") a.json = true;
            else if(!x.empty() && x[0] != '-' && a.command.empty()) a.command = x;
            else return usage("unrecognized arguments: " + x);
        } catch(const std::exception &e) { return usage(e.what()); }
    }
    if(!commands.count(a.command)) return usage("argument command: invalid choice: " + pyjson::py_repr(a.command));
    if(a.model != "tam" && a.model != "fam") return usage("the following arguments are required: --model");
    static const std::set<std::string> modes = {"off", "dry_run", "virtual", "paper", "live"};
    if(!modes.count(a.mode)) return usage("argument --mode: invalid choice: " + pyjson::py_repr(a.mode));
    Core core;
    try {
        check_hold_mode(a.mode);
        core = resolve_core(a.model, a.core, a.data_dir);
    } catch(const HoldError &e) { std::cout << "ERROR: " << e.what() << "\n"; return 2; }
    Paths paths{core.root, a.model, a.mode != "off" ? a.mode : "virtual", a.api, core.production};
    Settings s;
    try { s = Settings::load(paths.settings()); }
    catch(const HoldError &e) { std::cout << "ERROR: " << e.what() << "\n"; return 2; }
    if(a.command == "kill" || a.command == "unkill") {
        std::error_code ec;
        if(a.command == "kill") {
            fs::create_directories(fs::path(paths.kill()).parent_path(), ec);
            std::ofstream(paths.kill()) << iso_s(now_et()) << " " << a.reason << "\n";
        } else if(fs::exists(paths.kill(), ec)) fs::remove(paths.kill(), ec);
        std::cout << a.command << ": " << paths.kill() << "\n";
        return 0;
    }
    try {
        if(a.command == "replay") return replay_command(a, core, s);
        if(a.mode == "off" && (a.command == "cycle" || a.command == "stops")) { std::cout << "mode off: nothing to do\n"; return 0; }
        if(a.mode == "off") {           // status / results in mode off: read the virtual book, write nothing
            broker::DryRunBroker dry(s.cash(), "");
            HoldTrader tr(a.model, paths, s, &dry, live_bars(), now_et, core.name);
            J r = a.command == "status" ? tr.status() : tr.results();
            std::cout << dumps_indent(r) << "\n";
            return 0;
        }
        fs::create_directories(paths.dir());
        int fd = ::open(paths.lock().c_str(), O_WRONLY | O_CREAT | O_CLOEXEC, 0644);
        if(fd < 0 || flock(fd, LOCK_EX | LOCK_NB) != 0) { std::cout << "another hold trader run is active\n"; return 3; }
        auto bars = live_bars();
        std::unique_ptr<broker::Broker> broker;
        std::unique_ptr<HoldTrader> tr;
        try {
            broker = make_broker(paths.mode, paths, s, core.name, bars, now_et);
            tr = std::make_unique<HoldTrader>(a.model, paths, s, broker.get(), bars, now_et, core.name,
                                              own_plans_fn(s, core.production, core.root, a.model, now_et),
                                              agent_fn(s, core.production, core.root, a.model));
        } catch(const std::exception &e) { std::cout << "ERROR: " << e.what() << "\n"; return 2; }
        J result;
        if(a.command == "cycle") result = tr->cycle();
        else if(a.command == "stops") { result = J::object(); J sold = J::array(); for(auto &x : tr->stops()) sold.push_back(x); result["sold"] = sold; }
        else if(a.command == "results") result = tr->results();
        else result = tr->status();
        try { write_status(*tr, core.main, s.owner, now_et()); }      // the website's status file (h6); never stops the trader
        catch(const std::exception &e) { std::fprintf(stderr, "WARNING hold status file not written: %s\n", e.what()); }
        if(a.json || a.command != "cycle") std::cout << dumps_indent(result) << "\n";
        else std::cout << "hold " << a.model << " " << core.name << " " << paths.mode << ": " << dict_repr(result) << "\n";
        return 0;
    } catch(const std::exception &e) {
        std::cout << "ERROR: " << e.what() << "\n";
        return 2;
    }
}
