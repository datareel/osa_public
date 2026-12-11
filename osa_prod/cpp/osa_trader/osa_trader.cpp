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
// osa_trader: the SIP trader in C++ (osa_prod). The C++ production version of python/osa_sip/osa_sip/broker/cli.py's
// trading commands, for every core (the production core and the production candidates, cpp/osa_cores/cores.h):
//
//   osa_trader cycle|fast|flatten [--scheduled]|status|check|goal|kill [--reason R] [--flatten]|unkill|manual|manual-cancel --ticket ID
//              --mode dry_run|virtual|paper|live [--core NAME] [--data-dir DIR] [--plan-file F] [--settings-file F] [--api NAME] [--force]
//
// The broker is the Webull SDK broker behind the Python bridge (broker/bridge.py: the only Python left, the SDK is
// Python only); dry_run is the C++ dry run broker, virtual the C++ simulated account (virtual.h). Market data: Alpaca SIP (alpaca_data.h, osa_fetch's history
// requests); the keys come from the environment (the wrappers load them from the encrypted secrets database).
// Exit codes as cli.py: 0 done, 1 broker error, 2 configuration error, 3 refused by the node gate.
// Every command of cli.py is here. --core NAME / OSA_CORE: a candidate core trades its own cores/<name> root, never
// live, paper only with its own broker account (core.json run_mode paper + broker_accounts), else virtual.
// ----------------------------------------------------------- //

#include <fcntl.h>
#include <signal.h>
#include <sys/file.h>
#include <sys/wait.h>
#include <unistd.h>

#include <cstdio>
#include <cstdlib>
#include <iostream>

#include "../osa_fetch/alpaca_bars.h"
#include "alpaca_data.h"
#include "tox_sources.h"
#include "report.h"
#include "fillcheck.h"
#include "manual_view.h"
#include "manual_form.h"
#include "manual_flatten.h"
#include "alert_pipe.h"
#include "night.h"
#include "trader.h"
#include "replay.h"
#include "broker_alpaca.h"
#include "broker_webull.h"
#include "broker_apis.h"
#include "broker_schwab.h"
#include "broker_tradestation.h"
#include "live_switch.h"
#include "virtual.h"
#include "cores.h"
#include "hot_reload.h"

using namespace otr;
namespace fs = std::filesystem;

// Live trading: the runtime switch per broker in the data folder (live_switch.h; off by default, on with a typed
// confirm); no compile-time flag (12/10/2026)

struct Args {
    std::string command, mode = "off", core, data_dir, plan_file, settings_file, api, reason = "manual", ticket, since, ticker, interval = "5m", quote;
    std::string day, replay_from, now, out, record, inputs, work_dir;          // replay
    bool flatten = false, scheduled = false, force = false, preview_only = false, all = false;
};

static std::string env(const char *k) { const char *v = std::getenv(k); return v ? std::string(v) : std::string(); }

static std::string eastern_now() {
    double utc = std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
    double et = entry_discipline::utc_to_et(utc);
    double fl = std::floor(et);
    long long us = (long long)std::llround((et - fl) * 1e6);
    std::string s = secs_iso(fl);
    char b[16];
    std::snprintf(b, sizeof b, ".%06lld", std::min(us, 999999LL));
    return s + b;
}

// cli.node_gate: (true, '') when this node may trade now (automate/drtrade_node_gate.sh)
static std::pair<bool, std::string> node_gate(const std::string &command, const std::string &mode, const std::string &repo) {
    if(env("OSA_NODE_GATED") == "1" || env("DRTRADE_NODE_GATE") == "off") return {true, ""};
    std::string script = (fs::path(repo) / "automate" / "drtrade_node_gate.sh").string();
    std::error_code ec;
    if(!fs::exists(script, ec)) {
        // a DRCM node without its gate script fails closed (the managers' gate 'auto' does the same); the DRCM
        // cluster info file decides (OSA_DRCM_CLUSTER_INFO for tests)
        std::string info = env("OSA_DRCM_CLUSTER_INFO");
        if(info.empty()) info = "/etc/drcm/my_cluster_conf/my_cluster_info.sh";
        if(fs::exists(info, ec)) return {false, "node gate missing (" + script + ") on a DRCM node: refused (fails closed)"};
        return {true, ""};
    }
    pid_t pid = fork();
    if(pid < 0) return {false, "node gate failed: fork"};
    if(pid == 0) {
        int dn = open("/dev/null", O_RDWR);
        dup2(dn, 0); dup2(dn, 1); dup2(dn, 2);
        alarm(40);
        std::string tag = "osa_sip_trader_" + command + "_" + mode;
        execl(script.c_str(), script.c_str(), tag.c_str(), (char *)nullptr);
        _exit(127);
    }
    int st = 0;
    waitpid(pid, &st, 0);
    int rc = WIFEXITED(st) ? WEXITSTATUS(st) : 1;
    return {rc == 0, rc == 0 ? "" : "node gate refused (see /var/log/drcm/drtrade_node_gate.log)"};
}

// trader.default_alert: automate/osa_alert_push.sh and osa_alert_mail.sh (paper and live only), fire and forget
// (alert_pipe.h: SIGPIPE ignored around the write)
static void default_alert(const std::string &repo, const std::string &mode, const std::string &subject, const std::string &text) {
    alert_pipe::default_alert(repo, mode, subject, text);
}

// The paper / live broker of the trade setting `api` (broker_apis.h): Alpaca, Schwab, TradeStation in C++ over their
// REST APIs (live read-only), Webull over its OpenAPI in C++ too (broker_webull.h, 11/20: no Python broker bridge)
static std::unique_ptr<broker::Broker> real_broker(const std::string &repo, const std::string &data_dir, const settings::TradePaths &tp,
                                                   const std::string &mode, bool read_only, bool kill_path = false) {
    const broker::ApiInfo *info = broker::api_info(tp.api);
    if(!info) throw broker::BrokerError("unknown broker API '" + tp.api + "' (" + broker::api_names() + ")", J(), "CONFIG");
    if(!broker::usable(*info, repo))
        throw broker::BrokerError("the " + std::string(info->title) + " API is a framework only (not built yet): no connection", J(), "CONFIG");
    std::string api_settings = (fs::path(tp.root()) / tp.api / "api_settings.json").string();
    // the switch (live_switch.h): live off = nothing is sent, not even a read; live view = reads only; every order
    // then goes through the gate (the switch again, the throttles, the gate log)
    // The kill (PI2-1, review 12/10): the broker is made at every switch level (off and view too) and writable, so the
    // kill can cancel the working orders OSA placed before a halt; the gate still refuses every new order unless live
    // is on, so a kill never opens anything (and its --flatten sells only while live is on).
    if(kill_path) read_only = false;
    else {
        std::string off = live_switch::open_refusal(tp.root(), tp.api, mode, read_only);
        if(!off.empty()) throw broker::BrokerError("TradeConfigError: " + off, J(), "CONFIG");
    }
    if(tp.api == "alpaca") return live_switch::gated(broker::alpaca::make_broker(mode, tp.mode_dir(mode), api_settings, read_only), tp.root(), tp.api, mode, kill_path);
    if(tp.api == "schwab") return live_switch::gated(broker::schwab::make_broker(mode, tp.mode_dir(mode), api_settings), tp.root(), tp.api, mode, kill_path);     // always read-only for now
    if(tp.api == "tradestation") return live_switch::gated(broker::tradestation::make_broker(mode, tp.mode_dir(mode), api_settings, read_only), tp.root(), tp.api, mode, kill_path);
    if(tp.api == "webull") return live_switch::gated(broker::webull_api::make_broker(mode, tp.root(), read_only, kill_path), tp.root(), tp.api, mode, kill_path);
    throw broker::BrokerError("the " + std::string(info->title) + " API has no C++ broker", J(), "CONFIG");
}

// quotes.resolve_bars on the provider (Alpaca SIP first): 5 minute bars with the extended hours, naive ET
static std::optional<mtf::TB> alpaca_5m(const std::string &symbol, const J &settings) {
    std::string period = py_str(attr_or(settings, "intraday_period", J("5d"))), interval = py_str(attr_or(settings, "intraday_interval", J("5m")));
    int64_t now = (int64_t)std::time(nullptr);
    const char *md = std::getenv("OSA_MARKET_DATA");
    if(md && std::string(md) == "yahoo") return yahoo_child::bars(symbol, period, interval);   // Yahoo alone
    auto ans = osafetch::history_many({symbol}, period, interval, true, now);
    auto it = ans.bars.find(symbol);
    // the provider's Yahoo backup (yfinance through the Python child) when Alpaca can't answer
    if(it == ans.bars.end() || it->second.empty()) return yahoo_child::bars(symbol, period, interval);
    mtf::TB tb;
    for(auto &b : it->second) tb.push(entry_discipline::utc_to_et(double(b.t)), b.o, b.h, b.l, b.c, double(b.v));
    return tb;
}

// cli.cached_loader: each symbol's 5 minute bars loaded once per run (the trader and the virtual broker share them)
using BarsFn = std::function<std::optional<mtf::TB>(const std::string &)>;
static BarsFn cached_bars(const J &settings) {
    auto seen = std::make_shared<std::map<std::string, std::optional<mtf::TB>>>();
    J sett = settings;
    return [seen, sett](const std::string &sym) {
        auto it = seen->find(sym);
        if(it != seen->end()) return it->second;
        std::optional<mtf::TB> got;
        try { got = alpaca_5m(sym, sett); } catch(const std::exception &) { got = std::nullopt; }
        (*seen)[sym] = got;
        return got;
    };
}

// cli.cache_1m_loader: today's 1 minute bars from the shared bar cache of the MAIN root (refreshed first when the
// clock is the wall clock): the virtual broker's session edge fills
static BarsFn cache_1m_bars(const std::string &main_root) {
    return [main_root](const std::string &sym) -> std::optional<mtf::TB> {
        std::string now = eastern_now();
        double t = entry_discipline::naive_et(now);
        if(mtf_feed::is_live(t)) {
            bar_cache::Fetch fetch = [](const std::vector<std::string> &syms, double begin_utc) {
                mtf_feed::BarsQuery q;
                q.symbols = syms;
                q.start = mtf_feed::utc_iso(begin_utc);
                q.timeout = mtf_feed::FETCH_TIMEOUT;
                return alpaca_data::bars_many(q);
            };
            try { bar_cache::refresh(main_root, {sym}, now, fetch); } catch(const std::exception &) {}
        }
        J rows = bar_cache::read(main_root, now.substr(0, 10), sym);
        if(!rows.is_array() || rows.empty()) return std::nullopt;
        return provider::to_frame(rows, true);
    };
}

// cli.make_broker for --mode virtual: the local simulated account trading/<api>/virtual/account.json (no broker API)
static std::unique_ptr<broker::Broker> virtual_broker(const settings::TradePaths &tp, const J &sett, const std::string &data_dir, BarsFn bars) {
    std::string main_root = env("OSA_CORE_MAIN_DATA").empty() ? data_dir : env("OSA_CORE_MAIN_DATA");
    fs::create_directories(tp.mode_dir("virtual"));
    return std::make_unique<virt::VirtualBroker>((fs::path(tp.mode_dir("virtual")) / "account.json").string(),
                                                 fnum(sett.at("virtual_cash"), "virtual_cash"), std::move(bars),
                                                 []() { return entry_discipline::naive_et(eastern_now()); },
                                                 virt::Model::from_settings(sett), tp.mode_dir("virtual"), cache_1m_bars(main_root));
}

// cli.broker_off: why the broker takes no new orders by its own switch ('' when it is on): a framework API, or
// turned off in its API settings (trading/<api>/api_settings.json 'enabled'). Exits, the flatten and kill still run.
// the repo of this binary (<repo>/cpp/bin/osa_trader), or OSA_REPO
static std::string self_repo() {
    std::string r = env("OSA_REPO");
    if(!r.empty()) return r;
    char buf[4096];
    ssize_t n = readlink("/proc/self/exe", buf, sizeof buf - 1);
    if(n <= 0) return "";
    buf[n] = 0;
    return fs::path(buf).parent_path().parent_path().parent_path().string();
}
static std::string broker_off(const settings::TradePaths &tp) {
    const broker::ApiInfo *info = broker::api_info(tp.api);
    if(!info) return "";
    const std::string title = info->title;
    if(!broker::usable(*info, self_repo())) return "the " + title + " API is a framework only (not built yet)";
    fs::path f = fs::path(tp.root()) / tp.api / "api_settings.json";
    std::error_code ec;
    if(!fs::exists(f, ec)) return "";
    try {
        J d = pyjson::read_json(f.string());
        if(d.is_object() && d.contains("enabled") && !py_truthy(d.at("enabled"))) return title + " is turned off in its API settings";
    } catch(const std::exception &e) {
        return title + " API settings: cannot read " + f.string() + ": " + e.what();
    }
    return "";
}
static std::string api_title(const std::string &api) {
    const broker::ApiInfo *info = broker::api_info(api);
    return info ? info->title : api;
}

// cli.fill_bars: the provider's 5 minute bars with extended hours reaching back to `first` (Alpaca, Yahoo backup)
static std::optional<mtf::TB> fill_bars(const std::string &symbol, const std::string &period) {
    const char *md = std::getenv("OSA_MARKET_DATA");
    if(md && std::string(md) == "yahoo") return yahoo_child::bars(symbol, period, "5m");
    auto ans = osafetch::history_many({symbol}, period, "5m", true, (int64_t)std::time(nullptr));
    auto it = ans.bars.find(symbol);
    if(it == ans.bars.end() || it->second.empty()) return yahoo_child::bars(symbol, period, "5m");
    mtf::TB tb;
    for(auto &b : it->second) tb.push(entry_discipline::utc_to_et(double(b.t)), b.o, b.h, b.l, b.c, double(b.v));
    return tb;
}


// ---- replay: validate.replay_trader in C++ (osa_sip_validate's trader section; osa_sip.validate_cpp replay is the
// Python reference). The day re-run through the trader (replay.h) with the mode's settings over the archived lists and
// the day's 5 minute bars: provider.history(symbol, '1mo' or '60d', '5m', prepost=True), Alpaca SIP then Yahoo, or a
// recorded bars_replay.jsonl (--inputs DIR); --record DIR appends every answer there. Prints (or writes --out) the
// ReplayResult JSON {ok, lists, trades, total, refused, unfilled, missing, cycles}. Exit 0 (a failure is ok: false).

// one answer's lines (validate_cpp.frame_lines): {"s", "ts" (UTC seconds), "o", "h", "l", "c", "v"} or {"s", "empty"}
static std::string bar_lines(const std::string &s, const std::optional<mtf::TB> &tb) {
    if(!tb || tb->size() == 0) return dumps_compact(J{{"s", s}, {"empty", true}}) + "\n";
    std::string out;
    for(size_t i = 0; i < tb->size(); i++) {
        J x = J::object();
        x["s"] = s;
        x["ts"] = (long long)std::llround(flatten_price::et_to_utc(tb->t[i]));
        x["o"] = tb->o[i]; x["h"] = tb->h[i]; x["l"] = tb->l[i]; x["c"] = tb->c[i];
        x["v"] = std::isnan(tb->v[i]) ? 0LL : (long long)tb->v[i];
        out += dumps_compact(x) + "\n";
    }
    return out;
}

// the recorded answers of a folder's bars_replay.jsonl: symbol -> its lines in order
static std::map<std::string, std::vector<J>> recorded_lines(const std::string &dir) {
    std::map<std::string, std::vector<J>> out;
    std::ifstream f(fs::path(dir) / "bars_replay.jsonl");
    std::string line;
    while(std::getline(f, line)) {
        if(strip(line).empty()) continue;
        J r = pyjson::loads(line);
        out[py_str(r.at("s"))].push_back(r);
    }
    return out;
}

// the 5 minute bars fetch of the replay and the fill check: --inputs DIR replays bars_replay.jsonl, else the provider
// (fill_bars), appended to --record DIR's bars_replay.jsonl the first time a symbol is asked
static replay::BarStore::Fetch bars_fetch(const Args &a, const std::string &period) {
    auto rec = std::make_shared<std::map<std::string, std::vector<J>>>();
    bool canned = !a.inputs.empty();
    if(canned) *rec = recorded_lines(a.inputs);
    auto seen = std::make_shared<std::set<std::string>>();
    if(!a.record.empty()) {
        fs::create_directories(a.record);
        for(auto &kv : recorded_lines(a.record)) seen->insert(kv.first);
    }
    std::string record = a.record;
    return [rec, canned, seen, record, period](const std::string &sym) -> std::optional<mtf::TB> {
        if(canned) {
            auto it = rec->find(sym);
            if(it == rec->end()) return mtf::TB();
            std::string err;
            mtf::TB tb;
            bool any = false;
            for(auto &x : it->second) {
                if(x.contains("error") && err.empty()) err = py_str(x.at("error"));
                if(!x.contains("ts")) continue;
                any = true;
                tb.push(entry_discipline::utc_to_et(fnum(x.at("ts"), "ts")), fnum(x.at("o"), "o"), fnum(x.at("h"), "h"), fnum(x.at("l"), "l"),
                        fnum(x.at("c"), "c"), fnum(x.at("v"), "v"));
            }
            if(!any && !err.empty()) throw RuleError("DataError: " + err);
            return tb;
        }
        std::optional<mtf::TB> got;
        std::string err;
        try { got = fill_bars(sym, period); } catch(const std::exception &e) { err = mtf_feed::py_str_error(e); }
        if(!record.empty() && seen->insert(sym).second) {
            std::ofstream o(fs::path(record) / "bars_replay.jsonl", std::ios::app);
            o << (err.empty() ? bar_lines(sym, got) : dumps_compact(J{{"s", sym}, {"error", err.substr(0, 300)}}) + "\n");
        }
        if(!err.empty()) throw RuleError(err);
        return got;
    };
}

// ---- fills: pipeline.check_fills in C++ (osa_sip_validate's fill check; osa_sip.validate_cpp fills is the Python
// reference): the day's fills of paper and live (where their ledgers have the day) against the 5 minute bars
// (provider.history(symbol, '1mo' or '60d', '5m', prepost=True): Alpaca SIP then Yahoo, or --inputs / --record as the
// replay), trader/fills/<mode>_<day>.csv and sip_trader_fills_<mode>.csv written. Prints (or writes --out)
// {"ok": true, "fills": [[mode, rows], ...]}; a mode that fails is left out (logged), as the Python.
static int fills_command(const Args &a, const std::string &data_dir) {
    J doc;
    try {
        static const std::regex day_rx(R"(^\d{4}-\d{2}-\d{2}$)");
        if(!std::regex_match(a.day, day_rx)) throw RuleError("ValueError: fills needs --day YYYY-MM-DD");
        std::string now = a.now.empty() ? eastern_now() : a.now;
        long long age = mtf::day_of(entry_discipline::naive_et(now.substr(0, 10) + "T12:00:00")) - mtf::day_of(entry_discipline::naive_et(a.day + "T12:00:00"));
        std::string period = age <= 25 ? "1mo" : "60d";
        auto fetch = bars_fetch(a, period);
        settings::TradePaths tp{data_dir, "webull"};
        fs::path rd = fs::path(data_dir) / "screeners" / "sip" / "trader";
        J out = J::array();
        for(const char *mode : {"paper", "live"}) {
            try {
                auto rows = fillcheck::run(data_dir, rd.string(), tp.mode_dir(mode), mode, {a.day}, fetch);
                if(!rows.empty()) { J r = J::array(); for(auto &x : rows) r.push_back(x); out.push_back(J::array({mode, r})); }
            } catch(const std::exception &e) {
                std::fprintf(stderr, "ERROR fill check of %s %s failed: %s\n", mode, a.day.c_str(), e.what());
            }
        }
        doc = J{{"ok", true}, {"fills", out}};
    } catch(const std::exception &e) {
        doc = J{{"ok", false}, {"error", std::string(mtf_feed::py_str_error(e)).substr(0, 500)}};
    }
    std::string text = dumps_compact(doc);
    if(!a.out.empty()) { std::ofstream o(a.out); o << text; } else std::printf("%s\n", text.c_str());
    return 0;
}

static int replay_command(const Args &a, const std::string &data_dir, const std::string &repo) {
    (void)repo;
    J doc;
    try {
        if(a.mode != "paper" && a.mode != "live" && a.mode != "dry_run") throw RuleError("ValueError: replay --mode paper, live or dry_run");
        static const std::regex day_rx(R"(^\d{4}-\d{2}-\d{2}$)"), hm_rx(R"(^\d{2}:\d{2}$)");
        if(!std::regex_match(a.day, day_rx)) throw RuleError("ValueError: replay needs --day YYYY-MM-DD");
        if(!a.replay_from.empty() && !std::regex_match(a.replay_from, hm_rx)) throw RuleError("ValueError: --replay-from HH:MM");
        std::string now = a.now.empty() ? eastern_now() : a.now;
        long long age = mtf::day_of(entry_discipline::naive_et(now.substr(0, 10) + "T12:00:00")) - mtf::day_of(entry_discipline::naive_et(a.day + "T12:00:00"));
        std::string period = age <= 25 ? "1mo" : "60d";            // 5 minute bars go back 60 days at most
        settings::TradePaths real{data_dir, "webull"};
        J sett = settings::load_for_mode(real, a.mode, a.settings_file);
        // the bars: the recording, else the provider (recorded when --record)
        std::map<std::string, std::vector<J>> rec;
        bool canned = !a.inputs.empty();
        if(canned) rec = recorded_lines(a.inputs);
        std::set<std::string> seen;
        if(!a.record.empty()) {
            fs::create_directories(a.record);
            for(auto &kv : recorded_lines(a.record)) seen.insert(kv.first);
        }
        replay::BarStore::Fetch fetch = [&](const std::string &sym) -> std::optional<mtf::TB> {
            if(canned) {
                auto it = rec.find(sym);
                if(it == rec.end()) return mtf::TB();
                std::string err;
                mtf::TB tb;
                bool any = false;
                for(auto &x : it->second) {
                    if(x.contains("error") && err.empty()) err = py_str(x.at("error"));
                    if(!x.contains("ts")) continue;
                    any = true;
                    tb.push(entry_discipline::utc_to_et(fnum(x.at("ts"), "ts")), fnum(x.at("o"), "o"), fnum(x.at("h"), "h"), fnum(x.at("l"), "l"),
                            fnum(x.at("c"), "c"), fnum(x.at("v"), "v"));
                }
                if(!any && !err.empty()) throw RuleError("DataError: " + err);
                return tb;
            }
            std::optional<mtf::TB> got;
            std::string err;
            try { got = fill_bars(sym, period); } catch(const std::exception &e) { err = mtf_feed::py_str_error(e); }
            if(!a.record.empty() && seen.insert(sym).second) {
                std::ofstream o(fs::path(a.record) / "bars_replay.jsonl", std::ios::app);
                o << (err.empty() ? bar_lines(sym, got) : dumps_compact(J{{"s", sym}, {"error", err.substr(0, 300)}}) + "\n");
            }
            if(!err.empty()) throw RuleError(err);
            return got;
        };
        trader::Io io;
        io.sleep = [](double) {};
        io.bars_many = [](const mtf_feed::BarsQuery &q) { return alpaca_data::bars_many(q); };
        io.tox_sources = [data_dir](const std::string &news_root) { return tox_sources::default_sources(news_root, data_dir); };
        if(a.mode == "paper" || a.mode == "live") io.sip_quotes = [](const std::vector<std::string> &s) { return alpaca_data::sip_quotes(s); };
        io.alert = [](const std::string &, const std::string &, const std::string &) {};      // a replay sends no alerts
        io.slot_fetch = alpaca_data::slot_fetch;
        io.broker_has = [](const std::string &n) { return n == "update_prices" || n == "prices"; };
        std::string work = a.work_dir;
        bool own = work.empty();
        if(own) {
            char tmpl[] = "/tmp/osa_trader_replay_XXXXXX";
            if(!mkdtemp(tmpl)) throw RuleError("OSError: cannot make a scratch folder");
            work = tmpl;
        }
        replay::Result r;
        try {
            replay::replay_day(data_dir, a.day, fetch, a.mode, sett, work, io, true, a.replay_from, &r);
        } catch(...) {
            std::error_code ec;
            if(own) fs::remove_all(work, ec);
            throw;
        }
        std::error_code ec;
        if(own) fs::remove_all(work, ec);
        J unf = J::array(), mis = J::array();
        for(auto &u : r.unfilled) unf.push_back(u);
        for(auto &m : r.missing) mis.push_back(m);
        J trades = J::array();
        for(auto &t : r.trades) trades.push_back(t);
        doc = J::object();
        doc["ok"] = true; doc["lists"] = r.lists; doc["trades"] = trades; doc["total"] = r.total; doc["refused"] = r.refused;
        doc["unfilled"] = unf; doc["missing"] = mis; doc["cycles"] = r.cycles;
    } catch(const std::exception &e) {
        std::string m = mtf_feed::py_str_error(e);
        std::fprintf(stderr, "trader replay of %s failed: %s\n", a.day.c_str(), m.c_str());
        doc = J{{"ok", false}, {"error", m.substr(0, 500)}};
    }
    std::string text = dumps_compact(doc);
    if(a.out.empty()) std::printf("%s\n", text.c_str());
    else { std::ofstream o(a.out); o << text; }
    return 0;
}

// The manual trade tools (osa_public osa_sip_manual_trade.py check / submit / tickets / history / list / show), for the
// manual trade window and the shell: the ticket files and the manual ledger only, never a broker call or an order.
//   manual-check  < {"form": {...}, "last": 1.23, "view": {...}}   the ticket, its errors, warnings and preview (JSON)
//   manual-submit < the same: writes the ticket (trading/<api>/<mode>/manual/tickets/) when it has no errors
//   manual-tickets                 every ticket's summary, newest first (JSON)
//   manual-history --ticket ID     one ticket as entered and its manual ledger lines (JSON)
//   manual-list [--all]            the open (--all: every) ticket, one line each
//   manual-show --ticket ID        one ticket (indented JSON) and its ledger lines
// --mode paper (the default), dry_run, virtual or live (a live submit needs the broker's live switch on). --now sets the
// clock of the session warnings and the ticket stamp (tests).
static int manual_tools_command(const Args &a, const std::string &data_dir) {
    std::string mode = a.mode == "off" ? "paper" : a.mode;
    if(mode != "paper" && mode != "dry_run" && mode != "live" && mode != "virtual") {
        std::fprintf(stderr, "osa_trader: error: argument --mode: invalid choice: '%s' (choose from 'paper', 'dry_run', 'live', 'virtual')\n", mode.c_str());
        return 2;
    }
    bool form = a.command == "manual-check" || a.command == "manual-submit";
    settings::TradePaths tp{data_dir, a.api.empty() ? "webull" : a.api};
    J sett;
    try {
        sett = settings::load_for_mode(tp, mode, a.settings_file);
        if(!a.api.empty()) sett["api"] = a.api;
        tp.api = py_str(sett.at("api"));        // the folder the trader works (its settings' api)
    } catch(const std::exception &e) {
        std::string w = e.what();
        const std::string tag = "TradeConfigError: ";
        if(w.rfind(tag, 0) == 0) w = w.substr(tag.size());
        if(form) { std::printf("%s\n", dumps_compact(J{{"ok", false}, {"error", "settings: " + w}}).c_str()); return 2; }
        std::printf("ERROR: settings: %s\n", w.c_str());
        return 2;
    }
    std::string mode_dir = tp.mode_dir(mode);
    if(a.command == "manual-tickets") { std::printf("%s\n", dumps_compact(manual::summaries(mode_dir)).c_str()); return 0; }
    if(a.command == "manual-history" || a.command == "manual-show") {
        if(a.command == "manual-show" && a.ticket.empty()) { std::fprintf(stderr, "osa_trader: error: manual-show needs --ticket ID\n"); return 2; }
        auto h = manual_form::ticket_history(mode_dir, a.ticket);
        if(a.command == "manual-history") {
            std::printf("%s\n", dumps_compact(J{{"ticket", h.first}, {"lines", h.second}}).c_str());
            return h.first.is_null() ? 1 : 0;
        }
        if(h.first.is_null()) { std::printf("no ticket %s\n", a.ticket.c_str()); return 1; }
        std::printf("%s\n", dumps_indent(h.first, 2).c_str());
        for(const auto &r : h.second) std::printf("%s\n", dumps_compact(r).c_str());
        return 0;
    }
    if(a.command == "manual-list") {
        J rows = J::array();
        for(const auto &s : manual::summaries(mode_dir))
            if(a.all || !manual_form::FINAL().count(py_str(s.at("status")))) rows.push_back(s);
        if(rows.empty()) std::printf("%s: no %smanual tickets\n", mode.c_str(), a.all ? "" : "open ");
        auto pad = [](const std::string &x, size_t n, bool right) {
            if(x.size() >= n) return x;
            return right ? std::string(n - x.size(), ' ') + x : x + std::string(n - x.size(), ' ');
        };
        for(const auto &s : rows) {
            std::string created = py_str(s.at("created")).substr(0, 16);
            for(auto &c : created) if(c == 'T') c = ' ';
            J why = py_truthy(s.at("reason")) ? s.at("reason") : s.at("note");
            std::printf("%s  %s  %s %s %s %s bought %s sold %s held %s open %s  %s\n", py_str(s.at("id")).c_str(), created.c_str(),
                        pad(py_str(s.at("side")), 4, false).c_str(), pad(py_str(s.at("shares")), 6, true).c_str(),
                        pad(py_str(s.at("ticker")), 6, false).c_str(), pad(py_str(s.at("status")), 9, false).c_str(),
                        py_str(s.at("bought")).c_str(), py_str(s.at("sold")).c_str(), py_str(s.at("held")).c_str(),
                        py_str(s.at("open_orders")).c_str(), py_str(why).c_str());
        }
        return 0;
    }
    // manual-check / manual-submit (osa_sip_manual_trade.py form_command)
    std::string in((std::istreambuf_iterator<char>(std::cin)), std::istreambuf_iterator<char>());
    J data;
    try {
        data = strip(in).empty() ? J::object() : pyjson::loads(in);
    } catch(const std::exception &e) {
        std::printf("%s\n", dumps_compact(J{{"ok", false}, {"error", std::string("input is not JSON: ") + e.what()}}).c_str());
        return 2;
    }
    if(!data.is_object()) data = J::object();
    J view = manual_form::obj_get(data, "view");
    if(!py_truthy(view)) view = J::object();
    Opt last = manual_form::num(manual_form::obj_get(data, "last"));
    J formv = manual_form::obj_get(data, "form");
    if(!py_truthy(formv)) formv = J::object();
    std::string now = a.now.empty() ? eastern_now() : a.now;
    manual::Ticket t;
    try {
        t = manual_form::build(formv, last, view, mode);
    } catch(const std::exception &e) {
        std::printf("%s\n", dumps_compact(J{{"ok", false}, {"error", std::string(e.what())}}).c_str());
        return 1;
    }
    auto errors = t.errors();
    for(auto &e : manual_form::short_errors(t, view)) errors.push_back(e);
    auto warns = manual_form::warnings(t, mode, view, sett, last, now);
    J ej = J::array(), wj = J::array();
    for(auto &e : errors) ej.push_back(e);
    for(auto &w : warns) wj.push_back(w);
    J out = J{{"ok", errors.empty()}, {"errors", ej}, {"warnings", wj}, {"ticket", t.to_dict()}, {"preview", manual_form::preview(t, last)}};
    if(a.command == "manual-submit") {
        if(!errors.empty()) { std::printf("%s\n", dumps_compact(out).c_str()); return 1; }
        if(mode == "live" && live_switch::level(tp.root(), tp.api, "live") != "on") {
            out["ok"] = false;
            out["error"] = "the live switch of " + tp.api + " is not on: live is " + live_switch::level(tp.root(), tp.api, "live") +
                           " (" + live_switch::enable_hint(tp.api, "live", "on") + ")";
            std::printf("%s\n", dumps_compact(out).c_str());
            return 1;
        }
        t.warnings = wj;
        std::string path;
        try {
            path = manual::submit(mode_dir, mode, t, now);
        } catch(const std::exception &e) {
            out["ok"] = false;
            out["error"] = std::string(e.what());
            std::printf("%s\n", dumps_compact(out).c_str());
            return 1;
        }
        // submit() fills in the mode, the id and the stamp on its own copy: the same on this one (as the Python ticket)
        t.mode = mode;
        std::string stem = fs::path(path).stem().string();
        t.id = stem.substr(stem.rfind('_') + 1);
        if(!py_truthy(t.created)) t.created = now.substr(0, 19);
        out["id"] = t.id;
        out["file"] = path;
        out["ticket"] = t.to_dict();
    }
    std::printf("%s\n", dumps_compact(out).c_str());
    return 0;
}

// manual-flatten: the one-off PAPER flatten of carried positions (manual_flatten.h; osa_public osa_manual_flatten.py).
// The same options as the Python; a dry run unless --place. Its own argument parser (positional TICKER:SHARES).
static int manual_flatten_main(int argc, char **argv) {
    manual_flatten::Options o;
    auto usage = [](const std::string &why) {
        std::fprintf(stderr, "usage: osa_trader manual-flatten --day YYYY-MM-DD [--stale-prefix P] [--first-pct 3] [--second-pct 5] [--min-cents 5]\n"
                             "       [--bid-band-pct 10] [--confirm-drop-pct 25] [--reprice-after 150] [--reprices 2] [--place | --dry-run]\n"
                             "       [--fake-broker] [--no-alert] TICKER:SHARES [...]\n"
                             "osa_trader manual-flatten: error: %s\n", why.c_str());
        return 64;      // usage (manual_flatten.h, osa_steps/manual_flatten.sh); 2 is "no bid"
    };
    for(int i = 2; i < argc; i++) {
        std::string s = argv[i];
        auto val = [&](std::string &dst) { if(i + 1 >= argc) return false; dst = argv[++i]; return true; };
        auto num = [&](double &dst) {
            std::string v;
            if(!val(v)) return false;
            try { size_t n; dst = std::stod(v, &n); return n == v.size(); } catch(...) { return false; }
        };
        bool ok = true;
        if(s == "--day") ok = val(o.day);
        else if(s == "--stale-prefix") ok = val(o.stale_prefix);
        else if(s == "--first-pct") ok = num(o.first_pct);
        else if(s == "--second-pct") ok = num(o.second_pct);
        else if(s == "--min-cents") ok = num(o.min_cents);
        else if(s == "--bid-band-pct") ok = num(o.bid_band_pct);
        else if(s == "--confirm-drop-pct") ok = num(o.confirm_drop_pct);
        else if(s == "--reprice-after") ok = num(o.reprice_after);
        else if(s == "--reprices") { double d = 0; ok = num(d) && d == std::floor(d) && d >= 0; o.reprices = (long long)d; }
        else if(s == "--place") o.place = true;
        else if(s == "--dry-run") o.dry_run = true;
        else if(s == "--fake-broker") o.fake_broker = true;
        else if(s == "--no-alert") o.no_alert = true;
        else if(s.rfind("--", 0) == 0) return usage("unrecognized arguments: " + s);
        else o.positions.push_back(s);
        if(!ok) return usage("argument " + s + ": a value is missing or not a number" + (s == "--reprices" ? " (a whole number, 0 or more)" : ""));
    }
    if(o.day.empty()) return usage("the following arguments are required: --day");
    if(o.positions.empty()) return usage("the following arguments are required: positions");
    // the core (OSA_CORE), as every other trading command: a candidate's environment points at its own root with its
    // broker variables scrubbed, and only the production core or a candidate with its own Webull paper account reaches
    // the paper account (review 11/20: a dev core's shell sold on the production paper account)
    if(env("OSA_CORE") == "main") unsetenv("OSA_CORE");
    osacore::Core core;
    try {
        core = osacore::activate("");
    } catch(const osacore::CoreError &e) {
        std::printf("ERROR: %s\n", e.what());
        return 3;
    }
    if(!core.production) {
        std::string why = osacore::paper_refusal();
        const J &accts = core.manifest["broker_accounts"];
        if(why.empty() && !(accts.is_object() && accts.contains("webull") && osacore::truthy(accts["webull"])))
            why = "core " + core.name + " has no own webull account (broker_accounts in its core.json)";
        if(!why.empty()) { std::printf("ERROR: %s: manual-flatten not run\n", why.c_str()); return 3; }
    }
    std::string data = env("OSA_DATA");
    if(data.empty()) data = (fs::path(env("HOME")) / "osa_data").string();
    std::string repo = env("OSA_REPO");
    if(repo.empty()) {
        char buf[4096];
        ssize_t n = readlink("/proc/self/exe", buf, sizeof buf - 1);
        if(n > 0) { buf[n] = 0; repo = fs::path(buf).parent_path().parent_path().parent_path().string(); }
    }
    bool write = o.place && !o.dry_run;
    if(write && !o.fake_broker) {
        auto g = node_gate("manual_flatten", "paper", repo);
        if(!g.first) { std::printf("this node is not trading the paper account (%s): manual-flatten not run\n", g.second.c_str()); return 3; }
    }
    std::unique_ptr<broker::Broker> paper;
    auto make = [&](bool read_only) -> std::unique_ptr<manual_flatten::FlatBroker> {
        if(o.fake_broker) return std::make_unique<manual_flatten::FakeBroker>();
        settings::TradePaths tp{data, "webull"};
        bool ro = read_only;
        std::string off = live_switch::open_refusal(tp.root(), "webull", "paper", ro);
        if(!off.empty()) throw broker::BrokerError(off, J(), "CONFIG");
        paper = live_switch::gated(broker::webull_api::make_broker("paper", tp.root(), ro), tp.root(), "webull", "paper");      // PAPER only: the mode is fixed here
        if(!core.production) {      // a candidate trades only its own account (registry.own_account_refusal)
            std::string why = osacore::own_account_refusal(core, "webull", "paper", {py_str(paper->account_id())});
            if(!why.empty()) throw osacore::CoreError(why);
        }
        return std::make_unique<manual_flatten::PaperBroker>(*paper, [](const std::vector<std::string> &s) { return alpaca_data::sip_quotes(s); });
    };
    try {
        return manual_flatten::run(o, data, make, repo, [](double s) { if(s > 0) usleep((useconds_t)(s * 1e6)); });
    } catch(const osacore::CoreError &e) {
        std::printf("ERROR: %s: manual-flatten not run\n", e.what());
        return 3;
    } catch(const broker::BrokerError &e) {
        std::printf("BROKER ERROR: %s\n", e.what());
        return 1;
    } catch(const std::exception &e) {
        std::printf("ERROR: %s\n", e.what());
        return 1;
    }
}

// switch / halt (live_switch.h; docs/safeguards.md): the live / paper switch per broker and the switch-level kill.
//   osa_trader switch [status] [--json]
//   osa_trader switch BROKER --mode live|paper --off|--view|--on [--confirm "LIVE BROKER"] [--reason TEXT]
//   osa_trader halt [BROKER|all] [--mode live|paper|all] [--reason TEXT] [--by WHO]
// The data folder: --data-dir DIR, else $OSA_DATA / $OSAdata, else ~/osa_data. Turning a switch up needs its typed
// confirm; turning it down (and halt) never does. halt --mode paper|all also turns off the paper switch of every SIP
// core root under <data>/cores/<name>/ (a candidate's own paper account). No broker call, no key. osa_trader.sh halt
// (live or all) then runs the live trader's kill: it cancels the working live orders and trips trading/KILL_live, so
// resuming live needs osa_trader.sh unkill --mode live and then the switch's typed confirm (docs/safeguards.md).
static int switch_main(int argc, char **argv) {
    std::string cmd = argv[1], api, mode, to, confirm, reason, by = "cli", data;
    bool json = false;
    auto usage = [&](const std::string &why) {
        std::fprintf(stderr, "usage: osa_trader switch [status] [--json]\n"
                             "       osa_trader switch BROKER --mode live|paper --off|--view|--on [--confirm \"LIVE BROKER\"] [--reason TEXT]\n"
                             "       osa_trader halt [BROKER|all] [--mode live|paper|all] [--reason TEXT] [--by WHO]\n"
                             "osa_trader %s: error: %s\n", cmd.c_str(), why.c_str());
        return 2;
    };
    for(int i = 2; i < argc; i++) {
        std::string x = argv[i];
        auto val = [&](std::string &dst) { if(i + 1 >= argc) return false; dst = argv[++i]; return true; };
        bool ok = true;
        if(x == "--mode") ok = val(mode);
        else if(x.rfind("--mode=", 0) == 0) mode = x.substr(7);
        else if(x == "--confirm") ok = val(confirm);
        else if(x.rfind("--confirm=", 0) == 0) confirm = x.substr(10);
        else if(x == "--reason") ok = val(reason);
        else if(x == "--by") ok = val(by);
        else if(x == "--data-dir") ok = val(data);
        else if(x == "--off" || x == "--view" || x == "--on") to = x.substr(2);
        else if(x == "--json") json = true;
        else if(x == "--log-level") { std::string ignored; ok = val(ignored); }
        else if(x == "status" && cmd == "switch" && api.empty()) api = "status";
        else if(!x.empty() && x[0] != '-' && api.empty()) api = x;
        else return usage("unknown argument " + x);
        if(!ok) return usage(x + " needs a value");
    }
    if(data.empty()) data = env("OSA_DATA");
    if(data.empty()) data = env("OSAdata");
    if(data.empty()) data = env("HOME") + "/osa_data";
    std::string trading = (fs::path(data) / "trading").string();
    try {
        if(cmd == "halt") {
            if(api.empty()) api = "all";
            if(mode.empty()) mode = "live";
            if(reason.empty()) reason = "halt (by hand)";
            // every root is halted even when one fails (PI2-11): the failures are reported at the end, exit 1
            if(api != "all" && !live_switch::known_broker(api)) throw std::runtime_error("unknown broker '" + api + "'");
            if(mode != "live" && mode != "paper" && mode != "all") throw std::runtime_error("halt --mode is live, paper or all");
            J changed = J::array(), failed = J::array();
            try { changed = live_switch::halt(trading, api, mode, by, reason); }
            catch(const std::exception &e) { failed.push_back(J::array({live_switch::path(trading), e.what()})); }
            long long cores = 0;
            {   // every core root too (a core keeps its own switches under cores/<name>/trading)
                std::error_code ec;
                fs::path cr = fs::path(data) / "cores";
                if(fs::is_directory(cr, ec))
                    for(const auto &e : fs::directory_iterator(cr, ec)) {
                        if(!fs::is_directory(e.path() / "trading", ec)) continue;
                        try {
                            J c = live_switch::halt((e.path() / "trading").string(), api, mode, by, reason + " (with the main root)");
                            for(const auto &r : c) changed.push_back(J::array({e.path().filename().string() + ":" + py_str(r[0]), r[1], r[2]}));
                            cores++;
                        } catch(const std::exception &x) {
                            failed.push_back(J::array({live_switch::path((e.path() / "trading").string()), x.what()}));
                        }
                    }
            }
            if(!failed.empty()) {
                for(const auto &f : failed) std::fprintf(stderr, "ERROR: halt: %s: %s\n", py_str(f[0]).c_str(), py_str(f[1]).c_str());
            }
            if(json) {
                std::printf("%s\n", J{{"halted", failed.empty()}, {"api", api}, {"mode", mode}, {"changed", changed}, {"failed", failed}}.dump().c_str());
                return failed.empty() ? 0 : 1;
            }
            if(!failed.empty()) {
                std::printf("HALT FAILED for %zu root(s): their switches may still be on (the others are off):\n", failed.size());
                for(const auto &f : failed) std::printf("  FAILED  %s: %s\n", py_str(f[0]).c_str(), py_str(f[1]).c_str());
            }
            std::printf("HALTED: every %s switch of %s is off (%s)\n", mode == "all" ? "live and paper" : mode.c_str(),
                        api == "all" ? "every broker" : api.c_str(), live_switch::path(trading).c_str());
            for(const auto &r : changed) std::printf("  off  %s %s (was %s)\n", py_str(r[0]).c_str(), py_str(r[1]).c_str(), py_str(r[2]).c_str());
            if(changed.empty()) std::printf("  (every one was already off)\n");
            if(cores) std::printf("  and the same switches of %lld core roots under %s/cores\n", cores, data.c_str());
            std::printf("No new order is sent from now on.\n");
            if(mode != "paper")
                std::printf("Working live orders at the broker are cancelled by the live trader's kill (osa_trader.sh halt runs it\n"
                            "next; by hand: osa_trader.sh kill --mode live; a cancel passes every switch level). The kill also\n"
                            "trips the live kill switch (trading/KILL_live).\n"
                            "To resume live: osa_trader.sh unkill --mode live, then the switch with its typed confirm:\n"
                            "  osa_trader.sh switch BROKER --mode live --on --confirm \"LIVE BROKER\"\n");
            if(mode != "live")
                std::printf("To resume paper: osa_trader.sh switch BROKER --mode paper --on --confirm \"PAPER BROKER\"\n");
            return failed.empty() ? 0 : 1;
        }
        if(api.empty() || api == "status") {
            J st = live_switch::status(trading);
            if(json) { std::printf("%s\n", st.dump().c_str()); return 0; }
            std::printf("switches (%s):\n", live_switch::path(trading).c_str());
            for(auto it = st["switches"].begin(); it != st["switches"].end(); ++it)
                std::printf("  %-13s live %-5s paper %s\n", it.key().c_str(), py_str(it.value()["live"]).c_str(), py_str(it.value()["paper"]).c_str());
            for(const char *m : {"live", "paper"}) {
                const J &l = st["limits"][m];
                std::printf("  throttle %-5s %s orders a minute (every order), %s opening orders a day%s\n", m, py_str(l["max_orders_minute"]).c_str(),
                            py_str(l["max_opening_orders_day"]).c_str(),
                            py_truthy(l["looser_than_default"]) ? "   WARNING: looser than the shipped default: bigger losses go through before it stops" : "");
            }
            if(st.contains("halted")) std::printf("  last halt: %s (%s)\n", py_str(st["halted"]["time"]).c_str(), py_str(st["halted"]["reason"]).c_str());
            return 0;
        }
        if(mode.empty() || to.empty()) return usage("switch BROKER needs --mode live|paper and --off, --view or --on");
        if(to != "off" && mode == "live" && api != "" ) {
            std::printf("WARNING: live means real money: losses are real and the broker may not undo a fill. Keep the limits and the\n"
                        "kill switch (osa_trader.sh halt) in place; you answer for every order this program sends.\n");
        }
        std::string msg;
        std::string why = live_switch::set(trading, api, mode, to, confirm, by, reason.empty() ? "switch (by hand)" : reason, &msg);
        if(!why.empty()) { std::printf("REFUSED: %s\n", why.c_str()); return 3; }
        std::printf("%s\n", msg.c_str());
        return 0;
    } catch(const std::exception &e) {
        std::printf("ERROR: %s\n", e.what());
        return 1;
    }
}

static int trader_main(int argc, char **argv) {
    if(argc > 1 && std::string(argv[1]) == "manual-flatten") return manual_flatten_main(argc, argv);
    if(argc > 1 && (std::string(argv[1]) == "switch" || std::string(argv[1]) == "halt")) return switch_main(argc, argv);
    // book-read TICKER... (personal 11/25: "Make sure the AI cores use the level 2 data"): two Level 2 book reads of each
    // ticker a few seconds apart (OSA_DEPTH_APP_KEY / _SECRET), then one JSON line each: {ticker, text, read}, buckets
    // and words only (NON-DISPLAY: never a price, size, level or count). For the AI agents' inputs (agent_inputs.py)
    if(argc > 1 && std::string(argv[1]) == "book-read") {
        const char *k = std::getenv("OSA_DEPTH_APP_KEY"), *sc = std::getenv("OSA_DEPTH_APP_SECRET");
        if(!k || !sc || !*k || !*sc) { std::fprintf(stderr, "book-read: no OSA_DEPTH_APP_KEY / _SECRET\n"); return 2; }
        auto rd = std::make_shared<otr::broker::webull_api::DepthReader>(k, sc);
        otr::depth::Reads r;
        r.depth_quote = [rd](const std::string &s2, int n) { return rd->depth_quote(s2, n); };
        r.ticks = [rd](const std::string &s2, int n) { return rd->ticks(s2, n); };
        otr::depth::Collector col(r, 50);
        col.owner = true;
        col.log = [](const std::string &) {};
        std::vector<std::string> tickers;
        for(int i = 2; i < argc && tickers.size() < 15; i++) tickers.push_back(argv[i]);
        for(auto &t : tickers) col.sample(t, otr::J(), otr::J(), otr::J(), "held");
        ::sleep(4);
        for(auto &t : tickers) {
            otr::J n = col.book_narrative(t, otr::J(), otr::J(), "BUY", "entry");
            std::string text = otr::depth::narrative_text(n);
            std::printf("%s\n", otr::J{{"ticker", t}, {"text", text.empty() ? "Level 2 not available" : text}, {"read", n}}.dump().c_str());
        }
        return 0;
    }
    // a virtual core's Level 2 reads (etc/book_depth.on: osa_trader.sh sets OSA_DEPTH_APP_KEY / _SECRET for it only)
    otr::depth::virtual_reads() = []() -> std::optional<otr::depth::Reads> {
        const char *k = std::getenv("OSA_DEPTH_APP_KEY"), *sc = std::getenv("OSA_DEPTH_APP_SECRET");
        if(!k || !sc || !*k || !*sc) return std::nullopt;
        static auto reader = std::make_shared<otr::broker::webull_api::DepthReader>(k, sc);
        otr::depth::Reads r;
        auto rp = reader;
        r.depth_quote = [rp](const std::string &s, int n) { return rp->depth_quote(s, n); };
        r.ticks = [rp](const std::string &s, int n) { return rp->ticks(s, n); };
        return r;
    };
    Args a;
    static const std::set<std::string> COMMANDS = {"check", "cycle", "fast", "flatten", "status", "goal", "kill", "unkill", "manual", "manual-cancel",
                                                   "report", "night", "overnight", "manual-status", "manual-bars", "fillcheck", "replay", "fills",
                                                   "manual-check", "manual-submit", "manual-tickets", "manual-history", "manual-list", "manual-show"};
    for(int i = 1; i < argc; i++) {
        std::string s = argv[i];
        auto val = [&](std::string &dst) { if(i + 1 >= argc) { std::fprintf(stderr, "%s needs a value\n", s.c_str()); std::exit(2); } dst = argv[++i]; };
        if(s == "--mode") val(a.mode);
        else if(s == "--data-dir") val(a.data_dir);
        else if(s == "--plan-file") val(a.plan_file);
        else if(s == "--settings-file") val(a.settings_file);
        else if(s == "--api") val(a.api);
        else if(s == "--reason") val(a.reason);
        else if(s == "--ticket") val(a.ticket);
        else if(s == "--since") val(a.since);
        else if(s == "--ticker") val(a.ticker);
        else if(s == "--interval") {
            val(a.interval);
            if(a.interval != "1m" && a.interval != "5m" && a.interval != "15m") {
                std::fprintf(stderr, "osa_trader: error: argument --interval: invalid choice: '%s' (choose from '1m', '5m', '15m')\n", a.interval.c_str());
                return 2;
            }
        }
        else if(s == "--quote") val(a.quote);
        else if(s == "--day") val(a.day);
        else if(s == "--replay-from") val(a.replay_from);
        else if(s == "--now") val(a.now);
        else if(s == "--out") val(a.out);
        else if(s == "--record") val(a.record);
        else if(s == "--inputs") val(a.inputs);
        else if(s == "--work-dir") val(a.work_dir);
        else if(s == "--flatten") a.flatten = true;
        else if(s == "--scheduled") a.scheduled = true;
        else if(s == "--force") a.force = true;
        else if(s == "--preview-only") a.preview_only = true;
        else if(s == "--all") a.all = true;
        else if(s == "--core") val(a.core);
        else if(s == "--log-level") { std::string x; val(x); }
        else if(a.command.empty() && COMMANDS.count(s)) a.command = s;
        else { std::fprintf(stderr, "usage: osa_trader COMMAND --mode MODE [options] (unknown argument %s)\n", s.c_str()); return 2; }
    }
    if(a.command.empty()) { std::fprintf(stderr, "usage: osa_trader COMMAND --mode MODE\n"); return 2; }
    // the core (cli.main: registry.activate): a candidate's root and environment for this run, its broker variables
    // scrubbed; an explicit --data-dir is the main root the cores resolve from. "main" = the production core.
    if(!a.data_dir.empty()) { unsetenv("OSA_CORE_MAIN_DATA"); setenv("OSA_DATA", a.data_dir.c_str(), 1); }
    if(a.core == "main") a.core.clear();
    if(a.core.empty() && env("OSA_CORE") == "main") unsetenv("OSA_CORE");
    osacore::Core core;
    try {
        core = osacore::activate(a.core);
    } catch(const osacore::CoreError &e) {
        std::printf("ERROR: %s\n", e.what());
        return 2;
    }
    // a candidate never reaches a broker account it does not own, not even read-only: live never, paper only with
    // its own account; the ledger-only commands still run
    static const std::set<std::string> TICKET_FILES = {"manual-check", "manual-submit", "manual-tickets", "manual-history", "manual-list", "manual-show"};
    // the ticket readers are ledger-only; manual-submit writes a ticket the paper / live trader acts on: refused as a cycle is.
    // A candidate's ticket command without --mode is the paper ticket manual_tools_command makes of it: the gate sees
    // that mode too (review 11/20: "off" slipped past it and --data-dir put the ticket in the main root's paper book)
    if(!core.production && TICKET_FILES.count(a.command) && a.mode == "off") a.mode = "paper";
    if(!core.production && (a.mode == "paper" || a.mode == "live") && a.command != "report" && a.command != "unkill" &&
       !(TICKET_FILES.count(a.command) && a.command != "manual-submit")) {
        std::string why = a.mode == "live" ? "core " + core.name + " is a dev core: only the production core trades live" : osacore::paper_refusal();
        if(!why.empty()) { std::printf("ERROR: %s\n", why.c_str()); return 2; }
    }
    if(a.api.empty() && (a.mode == "paper" || a.mode == "live")) a.api = osacore::trade_api(core, a.mode);   // core.json paper_api / live_api
    // the repo the program runs from: OSA_REPO (osa_prod's wrapper), else <repo>/cpp/bin/osa_trader (never osa_public)
    std::string repo = env("OSA_REPO");
    if(repo.empty()) {
        char buf[4096];
        ssize_t n = readlink("/proc/self/exe", buf, sizeof buf - 1);
        if(n > 0) { buf[n] = 0; repo = fs::path(buf).parent_path().parent_path().parent_path().string(); }      // <repo>/cpp/bin/osa_trader
    }
    static const std::set<std::string> GATED = {"cycle", "fast", "manual", "manual-cancel", "flatten", "kill", "night"};
    std::string forced;
    if(GATED.count(a.command) && (a.mode == "paper" || a.mode == "live") && !a.preview_only) {
        auto g = node_gate(a.command, a.mode, repo);
        if(!g.first) {
            if(a.force && (a.command == "flatten" || a.command == "kill")) forced = g.second;
            else {
                std::printf("this node is not trading this account (%s): %s --mode %s not run%s\n", g.second.c_str(), a.command.c_str(), a.mode.c_str(),
                            (a.command == "flatten" || a.command == "kill") ? " (--force runs it anyway)" : "");
                return 3;
            }
        }
    }
    std::string data_dir = a.data_dir;
    if(data_dir.empty() && !core.production) data_dir = core.root;
    if(data_dir.empty()) data_dir = env("OSA_DATA");
    if(data_dir.empty()) data_dir = (fs::path(env("HOME")) / "osa_data").string();
    setenv("OSA_DATA", data_dir.c_str(), 1);
    std::string now = eastern_now();
    if(a.command == "manual-bars") {     // the chart's candles, polled every few seconds: no lock or broker
        std::string t = pyjson::py_upper(strip(a.ticker));
        bool ok = !t.empty() && t.size() <= 12;
        for(char c : t) if(!((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '-')) ok = false;
        if(!ok) {
            std::printf("%s\n", dumps_compact(J{{"error", "bad ticker " + pyjson::py_repr(a.ticker) + ": use A-Z, 0-9, '.' and '-', at most 12 characters"}}).c_str());
            return 2;
        }
        // cli.bars_fetcher: quotes.resolve_bars on the provider (Alpaca SIP, the Yahoo backup), the Finviz store last
        manual_view::Got g;
        auto ans = osafetch::history_many({t}, "5d", a.interval, true, (int64_t)std::time(nullptr));
        auto it = ans.bars.find(t);
        if(it != ans.bars.end() && !it->second.empty()) {
            mtf::TB tb;
            for(auto &b : it->second) tb.push(entry_discipline::utc_to_et(double(b.t)), b.o, b.h, b.l, b.c, double(b.v));
            g.bars = tb;
            g.source = "alpaca_sip";
        } else if(auto y = yahoo_child::bars(t, "5d", a.interval); y && y->size()) {
            g.bars = y;
            g.source = "yahoo";
        } else {
            auto fb = manual_view::finviz_bars(data_dir, t, now, 1, std::stoi(a.interval.substr(0, a.interval.size() - 1)));
            g.bars = fb.bars;
            g.source = fb.extrapolated ? "finviz (extrapolated)" : "finviz";
        }
        std::printf("%s\n", dumps_compact(manual_view::manual_bars(t, a.interval, now, g)).c_str());
        return 0;
    }
    if(a.command == "replay") return replay_command(a, data_dir, repo);
    if(a.command == "fills") return fills_command(a, data_dir);
    if(TICKET_FILES.count(a.command)) return manual_tools_command(a, data_dir);
    if(!forced.empty()) std::printf("forced on a node the gate refused (%s)\n", forced.c_str());
    int flatten_rc = 0;     // 3: the flatten left a held ticker unsold (review round 3 recheck)
    try {
        settings::TradePaths tp{data_dir, a.api.empty() ? "webull" : a.api};
        if(a.command == "unkill") {
            std::string path = a.mode == "off" ? tp.kill_file() : tp.mode_kill_file(a.mode);
            kill::KillSwitch ks(path);
            std::string was = ks.clear();
            std::printf("kill switch %s cleared (was: %s)\n", fs::path(path).filename().c_str(), was.empty() ? "not tripped" : was.c_str());
            return 0;
        }
        if(a.command == "kill" && a.mode == "off") {
            kill::KillSwitch(tp.kill_file()).trip(a.reason, now);
            std::printf("kill switch tripped: %s (no orders cancelled: give --mode to cancel them)\n", a.reason.c_str());
            return 0;
        }
        // report / fillcheck: the ledgers only (no broker, no lock), so they work while trading is off
        if(a.command == "report" && a.mode != "off") {
            J sett = hot_reload::load_profile(tp, data_dir, a.mode, a.settings_file, a.command);
            if(!a.api.empty()) sett["api"] = a.api;
            tp.api = py_str(sett.at("api"));
            bool legacy = tp.api == "webull";
            fs::path rd = fs::path(data_dir) / "screeners" / "sip" / "trader";
            if(!legacy) rd /= tp.api;
            std::string off = (a.mode == "dry_run" || a.mode == "virtual") ? "" : broker_off(tp);
            std::string why = kill::KillSwitch(tp.mode_kill_file(a.mode), {tp.kill_file()}, off).reason();
            std::string gen = now.substr(0, 10) + " " + now.substr(11, 5);
            auto h = report::write(data_dir, rd.string(), a.mode, tp.mode_dir(a.mode), now.substr(0, 10), sett, why.empty() ? J() : J(why), gen,
                                   legacy ? "" : api_title(tp.api), legacy ? 1 : 2);
            std::printf("trader page written to %s: %lld trades over %lld day(s), net %.2f\n", rd.c_str(), h.trades, h.days, h.net);
            return 0;
        }
        if(a.command == "fillcheck" && a.mode != "off") {
            long long today = mtf::day_of(entry_discipline::naive_et(now.substr(0, 10) + "T12:00:00")), first = today;
            if(!a.since.empty()) {
                long long us;
                static const std::regex day_rx(R"(^\d{4}-\d{2}-\d{2}$)");
                if(!std::regex_match(a.since, day_rx) || !human::from_iso(a.since, us, false)) { std::printf("ERROR: --since needs a date as YYYY-MM-DD\n"); return 2; }
                first = mtf::day_of(entry_discipline::naive_et(a.since + "T12:00:00"));
            }
            std::vector<std::string> days;
            for(long long d = first; d <= today; d++) if(((d % 7 + 7 + 3) % 7) < 5) days.push_back(civil_date(d));   // pd.bdate_range
            fs::path rd = fs::path(data_dir) / "screeners" / "sip" / "trader";
            if(tp.api != "webull") rd /= tp.api;
            std::string period = today - first <= 25 ? "1mo" : "60d";
            auto rows = fillcheck::run(data_dir, rd.string(), tp.mode_dir(a.mode), a.mode, days,
                                       [&](const std::string &sym) { return fill_bars(sym, period); });
            auto s = fillcheck::summary(rows);
            std::printf("fill check %s %s..%s: %lld fills, %lld suspect (%lld through the limit, %lld outside the bars, %lld late), gap %.2f\n",
                        a.mode.c_str(), days.empty() ? "" : days.front().c_str(), days.empty() ? "" : days.back().c_str(), s.fills, s.suspect,
                        s.through_limit, s.out_of_range, s.late, s.gap);
            return 0;
        }
        if(a.mode == "off") { std::printf("mode is off: nothing to do (use --mode dry_run, paper or live)\n"); return 0; }
        if(a.command == "night" && a.mode != "dry_run" && a.mode != "paper" && a.mode != "live") {
            std::printf("ERROR: overnight trading (night) is not for --mode %s\n", a.mode.c_str());
            return 2;
        }
        if(a.mode != "dry_run" && a.mode != "virtual" && a.mode != "paper" && a.mode != "live") { std::printf("ERROR: unknown mode '%s' (dry_run, virtual, paper, live)\n", a.mode.c_str()); return 2; }
        if(a.command == "night" && a.mode == "live") {
            std::string why;
            try {
                J ns = hot_reload::load_profile(tp, data_dir, a.mode, a.settings_file, a.command);
                why = settings::live_night_refusal(ns, live_switch::level(tp.root(), a.api.empty() ? py_str(attr_or(ns, "api", J("webull"))) : a.api, "live"));
            } catch(const std::exception &e) { why = mtf_feed::py_str_error(e); }
            if(!why.empty()) { std::printf("ERROR: night --mode live refused: %s\n", why.c_str()); return 2; }
        }
        static const std::set<std::string> READ_ONLY = {"check", "status", "goal", "manual-status", "overnight", "manual-bars"};
        bool read_only = READ_ONLY.count(a.command) > 0;
        // OSA_TRADING_DISABLED stops new trading; a kill and a flatten (closing what is held) still run (review 11/20).
        // The live gate (the broker's live switch on, live_switch.h) still holds for a flatten (recheck 11/20); an AI
        // (agent) core is refused live only when live_switch::AI_CORES_MAY_TRADE_LIVE is false (8.1: true, Option B)
        if(a.command != "kill") {
            std::string dis = strip(env("OSA_TRADING_DISABLED"));
            if(a.command != "flatten" && !(dis.empty() || dis == "0")) throw RuleError("TradeConfigError: OSA_TRADING_DISABLED is set");
            if(a.mode == "live" && !read_only) {
                std::string lapi = a.api.empty() ? "webull" : a.api;
                try { lapi = a.api.empty() ? py_str(attr_or(hot_reload::load_profile(tp, data_dir, a.mode, a.settings_file, a.command), "api", J("webull"))) : a.api; } catch(const std::exception &) {}
                std::string lvl = live_switch::level(tp.root(), lapi, "live");
                if(lvl != "on")
                    throw RuleError("TradeConfigError: the live switch of " + lapi + " is " + lvl + ": no live order (" +
                                    live_switch::enable_hint(lapi, "live", "on") + "); use --mode paper");
                const J &agent = get(core.manifest, "agent");
                if(!live_switch::AI_CORES_MAY_TRADE_LIVE && agent.is_object() && py_truthy(get(agent, "enabled")))
                    throw RuleError("TradeConfigError: core " + core.name + " is an AI core: AI cores trade virtual / paper only (live_switch.h AI_CORES_MAY_TRADE_LIVE)");
            }
        }
        J sett = hot_reload::load_profile(tp, data_dir, a.mode, a.settings_file, a.command);
        if(!a.api.empty()) sett["api"] = a.api;
        tp.api = py_str(sett.at("api"));
        fs::create_directories(tp.mode_dir(a.mode));
        if(a.command == "manual-status" || a.command == "overnight") {     // read-only and lock free
            std::unique_ptr<broker::Broker> rb;
            if(a.mode == "dry_run")
                rb = std::make_unique<broker::DryRunBroker>(fnum(sett.at("dry_run_cash"), "cash"),
                                                            (fs::path(tp.mode_dir(a.mode)) / ("dry_run_orders_" + now.substr(0, 10) + ".json")).string());
            else if(a.mode == "virtual")
                rb = virtual_broker(tp, sett, data_dir, cached_bars(sett));
            else
                rb = real_broker(repo, data_dir, tp, a.mode, true);
            bool dry = a.mode == "dry_run";
            broker::Broker *rp = rb.get();
            auto has = [rp, dry](const std::string &n) {
                if(dry) return false;
                try { return py_truthy(rp->call("has", J{{"name", n}})); } catch(const std::exception &) { return false; }
            };
            if(a.command == "overnight") {
                std::printf("%s\n", dumps_compact(manual_view::overnight_view(*rb, a.quote, has)).c_str());
                return 0;
            }
            J quotes = J::object();
            std::string cur;
            for(char c : a.quote + ",") {
                if(c != ',') { cur += c; continue; }
                std::string t = pyjson::py_upper(strip(cur));
                cur.clear();
                if(t.empty()) continue;
                try {
                    auto bars = alpaca_5m(t, sett);
                    quotes[t] = (bars && bars->size()) ? J(bars->c[bars->size() - 1]) : J();
                } catch(const std::exception &) {
                    quotes[t] = J();
                }
            }
            kill::KillSwitch sk(tp.mode_kill_file(a.mode), {tp.kill_file()}, dry ? "" : broker_off(tp));
            std::printf("%s\n", dumps_compact(manual_view::status_view(a.mode, sett, tp.mode_dir(a.mode), *rb, now, &sk, quotes)).c_str());
            return 0;
        }
        if(a.command == "manual-cancel") {
            if(a.ticket.empty()) throw RuleError("TradeConfigError: manual-cancel needs --ticket ID");
            manual::request_cancel(tp.mode_dir(a.mode), a.ticket, now);
            std::printf("cancel requested for manual ticket %s\n", a.ticket.c_str());
        }
        int lfd = open(tp.lock_file(a.mode).c_str(), O_CREAT | O_WRONLY, 0644);
        bool locked = lfd >= 0 && flock(lfd, LOCK_EX | LOCK_NB) == 0;
        // a kill trips the mode's kill file at once, before it waits for the lock: a running cycle stops entering at its
        // next check (review round 3: a kill during a cycle used to exit 0 with no kill file at all)
        if(a.command == "kill") kill::KillSwitch(tp.mode_kill_file(a.mode)).trip(a.reason, now);
        if(!locked && lfd >= 0 && (a.command == "flatten" || a.command == "kill")) {   // a flatten / kill waits for a running
            for(int i = 0; i < 480 && !locked; i++) {             // cycle (up to 240 s) instead of being skipped (review 11/20)
                usleep(500000);
                locked = flock(lfd, LOCK_EX | LOCK_NB) == 0;
            }
            if(!locked) { std::printf("ERROR: %s: another trader run held the lock for 240 s: %s\n", a.command.c_str(),
                                      a.command == "kill" ? "the kill switch is tripped, orders not cancelled" : "not flattened"); return 2; }
        }
        if(!locked) { std::printf("another trader run holds the lock: exiting\n"); return 0; }
        std::vector<std::string> holidays;
        if(a.command == "night") {
            std::string var = env("OSAvar").empty() ? (fs::path(data_dir) / "var").string() : env("OSAvar");
            holidays = night_hours::holidays_from(var);
            if(!py_truthy(attr_or(sett, "news_overnight", J(false)))) { std::printf("night: off (news_overnight)\n"); return 0; }   // no broker connection needed
            if(!night_hours::in_night(now, holidays) && !night_hours::something_open(tp.mode_dir(a.mode), now)) {
                std::printf("night: outside the overnight session, nothing held or working\n");
                return 0;
            }
        }
        if(a.command == "fast") {
            ledger::DayState s = ledger::fold(ledger::read_records(tp.ledger_file(a.mode, now.substr(0, 10))));
            if(s.held().empty() && s.open_orders().empty()) { std::printf("fast: nothing held or working\n"); return 0; }
        }
        std::unique_ptr<broker::Broker> brk;
        std::map<std::string, bool> has_cache;
        BarsFn shared_bars = a.mode == "virtual" ? cached_bars(sett) : BarsFn();
        if(a.mode == "virtual") {
            brk = virtual_broker(tp, sett, data_dir, shared_bars);
        } else if(a.mode == "dry_run") {
            brk = std::make_unique<broker::DryRunBroker>(fnum(sett.at("dry_run_cash"), "cash"),
                                                         (fs::path(tp.mode_dir(a.mode)) / ("dry_run_orders_" + now.substr(0, 10) + ".json")).string());
        } else {
            brk = real_broker(repo, data_dir, tp, a.mode, read_only, a.command == "kill");
            if(!core.production && a.mode == "paper") {      // a candidate trades only its own account (registry.own_account_refusal)
                std::string why = osacore::own_account_refusal(core, tp.api, a.mode, {py_str(brk->account_id())});
                if(!why.empty()) throw RuleError("TradeConfigError: " + why);
            }
        }
        broker::Broker &b = *brk;
        trader::Io io;
        io.clock = eastern_now;
        io.sleep = [](double s) { if(s > 0) usleep((useconds_t)(s * 1e6)); };
        J sett_c = sett;
        if(shared_bars) io.bars_loader = shared_bars;
        else io.bars_loader = [sett_c](const std::string &t) { return alpaca_5m(t, sett_c); };
        io.bars_many = [](const mtf_feed::BarsQuery &q) { return alpaca_data::bars_many(q); };
        // the toxicity check's fresh pull (Checker.default_sources): EDGAR, Yahoo info (Python child), Alpaca splits,
        // daily history, the headline APIs
        io.tox_sources = [data_dir](const std::string &news_root) { return tox_sources::default_sources(news_root, data_dir); };
        if(a.mode == "paper" || a.mode == "live") io.sip_quotes = [](const std::vector<std::string> &s) { return alpaca_data::sip_quotes(s); };
        io.alert = [repo](const std::string &m, const std::string &s1, const std::string &t1) { default_alert(repo, m, s1, t1); };
        io.slot_fetch = alpaca_data::slot_fetch;
        broker::Broker *bp = &b;
        bool dry = a.mode == "dry_run";
        io.broker_has = [bp, dry, &has_cache](const std::string &n) {
            if(dry) return n == "update_prices" || n == "prices";
            auto it = has_cache.find(n);
            if(it != has_cache.end()) return it->second;
            bool v = false;
            try { v = py_truthy(bp->call("has", J{{"name", n}})); } catch(const std::exception &) { v = false; }
            return has_cache[n] = v;
        };
        // the mode's kill switch, blocked too by the every-mode KILL
        kill::KillSwitch mk(tp.mode_kill_file(a.mode), {tp.kill_file()}, a.mode == "dry_run" ? "" : broker_off(tp));
        std::string plan = a.plan_file;
        if(plan.empty()) {          // TradePaths.plan_file: the list's full copy (storage.full_path) when it exists
            fs::path pub = fs::path(data_dir) / "screeners" / "sip" / "reports" / "sip_daytrade_top10.csv";
            fs::path twin = fs::path(var_paths::tree("internal", data_dir)) / pub.lexically_relative(data_dir);
            std::error_code ec2;
            plan = fs::exists(twin, ec2) ? twin.string() : pub.string();
        }
        if(a.command == "night") {          // the overnight news trader (its own ledger: trading/<api>/<mode>/night/<evening>.jsonl)
            night::NightTrader nt(a.mode, settings::session_overlay(sett, ""), tp, b, plan, io, holidays, &mk, a.mode == "paper" ? 1.0 : 0.0);
            std::printf("%s\n", nt.night_cycle().c_str());
            return 0;
        }
        trader::Trader tr(a.mode, sett, tp, b, plan, io, &mk, (a.mode == "paper" || a.mode == "live") ? 1.0 : 0.0, a.plan_file.empty());
        auto short_on = [&] {
            return py_truthy(attr(sett, "allow_short")) || (py_truthy(attr_or(sett, "china_timing_mode", J(false))) && py_truthy(attr_or(sett, "china_timing_short", J(false)))) ||
                   fs::exists(short_trader::short_ledger_file(tp.mode_dir(a.mode), now.substr(0, 10)));
        };
        auto bars_last = [&tr](const std::string &t) -> J {
            if(!tr.io.bars_loader) return J();
            auto bb = tr.io.bars_loader(t);
            return bb && !bb->empty() ? J(bb->c.back()) : J();
        };
        if(a.command == "check") {
            J pos = b.positions();
            std::printf("%s: account %s, settled cash %s, %zu positions, kill switch %s\n", a.mode.c_str(), py_str(b.account_id()).c_str(),
                        py_str(b.settled_cash()).c_str(), pos.is_object() ? pos.size() : 0, mk.reason().empty() ? "clear" : mk.reason().c_str());
            if(io.broker_has("check_lines")) for(const auto &l : b.call("check_lines", J{{"mode", a.mode}})) std::printf("%s\n", py_str(l).c_str());
        } else if(a.command == "cycle") {
            // an error in the SIP cycle (not a broker error) never skips the manual and short traders (review round 3)
            bool cycle_failed = false;
            try { std::printf("%s\n", tr.cycle().c_str()); }
            catch(const broker::BrokerError &) { throw; }
            catch(const LedgerWriteError &) { throw; }
            catch(const std::exception &e) { std::printf("ERROR: cycle: %s\n", e.what()); cycle_failed = true; }
            try {
                manual::ManualTrader mt(a.mode, sett, tp.mode_dir(a.mode), b, io.clock, &mk, bars_last);
                std::printf("%s\n", mt.run().c_str());
            } catch(const LedgerWriteError &) { throw; } catch(const std::exception &e) { std::printf("manual: failed: %s\n", e.what()); }
            if(short_on()) {
                try {
                    short_trader::ShortTrader st2(a.mode, sett, data_dir, tp.mode_dir(a.mode), b, io.clock, &mk, bars_last, tr.china_short_rows);
                st2.bars_frame = [&tr](const std::string &t) -> std::optional<Frame> { return tr.plan_bars(t); };
                    std::printf("%s\n", st2.cycle().c_str());
                } catch(const LedgerWriteError &) { throw; } catch(const std::exception &e) { std::printf("short: failed: %s\n", e.what()); }
            }
            if(cycle_failed) return 2;
        } else if(a.command == "fast") {
            std::printf("%s\n", tr.fast_pass().c_str());
        } else if(a.command == "manual" || a.command == "manual-cancel") {
            manual::ManualTrader mt(a.mode, sett, tp.mode_dir(a.mode), b, io.clock, &mk, bars_last);
            mt.on_place = [&tr](const std::string &t, const std::string &side, long long q) {
                tr.book_narrative(t, otr::get(tr.prices, t), otr::J(q), side, side == "BUY" ? "entry" : "exit");
            };
            std::printf("%s\n", mt.run().c_str());
        } else if(a.command == "flatten") {
            std::printf("%s\n", (a.scheduled ? tr.scheduled_flatten() : tr.flatten()).c_str());
            if(tr.flatten_incomplete) flatten_rc = 3;
            if(short_on()) {
                short_trader::ShortTrader st2(a.mode, sett, data_dir, tp.mode_dir(a.mode), b, io.clock, &mk, bars_last, tr.china_short_rows);
                st2.bars_frame = [&tr](const std::string &t) -> std::optional<Frame> { return tr.plan_bars(t); };
                std::string fa = risk::end_times(sett)[1];
                double due = entry_discipline::naive_et(now.substr(0, 10) + "T00:00:00") + risk::hhmm(fa) * 60.0 - 120;
                if(!a.scheduled || entry_discipline::naive_et(now) >= due) std::printf("%s\n", st2.flatten().c_str());
            }
        } else if(a.command == "goal") {
            auto gp = tr.goal_plan(tr.state(), J::object(), false);
            std::printf("%s\n", gp ? gp->summary().c_str() : "AGBRF goals are off (goal_enabled false in trade_settings.json)");
        } else if(a.command == "status") {
            std::printf("%s\n", dumps_indent(tr.status_json(), 2).c_str());
        } else if(a.command == "kill") {
            std::printf("%s\n", tr.trip(a.reason, a.flatten).c_str());
        }
    } catch(const broker::BrokerError &e) {
        std::printf("BROKER ERROR: %s\n", e.what());
        return 1;
    } catch(const std::exception &e) {
        std::string w = e.what();
        const std::string tag = "TradeConfigError: ";
        std::printf("ERROR: %s\n", w.rfind(tag, 0) == 0 ? w.substr(tag.size()).c_str() : w.c_str());
        return 2;
    }
    return flatten_rc;
}

// 12/09/2026: the similar setups day load runs in a detached thread (similar.h TraderHook::prime). A cycle that ended
// while the first cold load of the day still ran returned from main, exit() freed the statics and the libraries under
// that thread, and the process died with SIGSEGV (04:01 and 04:02, the first premarket cycles). The program now waits
// for the load before it exits; a load that runs long is waited for at most 60 seconds (one cold load a day, ~2 s).
int main(int argc, char **argv) {
    osa::keys::take_store_password();       // PI2-8: the store password leaves the environment before any child starts
    int rc = trader_main(argc, argv);
    std::fflush(nullptr);
    if(!otr::similar::drain(60.0)) {
        // review 12/10 M3: a return here would run exit() and free the statics under the still running load thread
        // (the original SIGSEGV); _Exit ends the process without the static destructors, after the logs are flushed
        std::fprintf(stderr, "osa_trader: the similar setups load still runs after 60 s; exiting without the static destructors\n");
        std::fflush(nullptr);
        std::_Exit(rc);
    }
    return rc;
}
