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
// osa_param_check: is a settings change HOT (picked up at the next cycle) or does it need a RESTART? The production
// twin of osa_public's python/osa_sip/osa_sip/hot_reload.py (check / table / classify / stale; the Python stays the
// development version and the reference), pointed at osa_prod: its C++ managers, trader and core engine.
//
//   osa_param_check check --core NAME | --all [--file SETTINGS.json] [--key K --value V] [--confirm [--timeout S]]
//                         [--no-code] [--data DIR] [--repo DIR]
//   osa_param_check table                    the audit table: every parameter source, who reads it, when
//   osa_param_check classify --core NAME FILE...   core-only / inert / shared (files from stdin when none)
//   osa_param_check stale [--repo DIR] [--format text|hc]   long-running processes holding an old binary, by core
//
// A proposed --key/--value is validated with the reader's own loader (otr::settings::load for a trading profile, the
// managers' load_config, the core registry's check_manifest, osa_core_eval --params) and classified; without it, the
// pending edits (a file changed since the running processes last loaded it: var/hot_reload/state) and the processes
// running a binary replaced since they started are. The last line is exactly "RESTART NEEDED: none" |
// "RESTART NEEDED: core <name>[,<name>]" | "RESTART NEEDED: full". Read-only: it never edits a settings file.
// Exit: 0 none, 1 an invalid value, 2 core restart, 3 full restart, 4 --confirm not confirmed, 64 bad options.
//
// osa_prod differences from the Python: every long-running process is native, so "holds old code" means its binary
// was rebuilt or replaced after it started (the Python's git-reflog check of Python modules has nothing to look at
// here); a state record's sha is matched as the Python's sha256 prefix or the C++ managers' FNV-1a one; the settings
// catalog's range checks come with the settings windows (cpp/osa_settings), the loaders' checks are made here.
// ----------------------------------------------------------- //
#include <fnmatch.h>
#include <openssl/evp.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <regex>
#include <set>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include "cores.h"
#include "settings.h"
#include "settings_defaults.h"
#include "sip_manager.h"
#include "trader_manager.h"
#include "regression_manager.h"
#include "news_plan.h"

namespace {
using otr::J;
namespace fs = std::filesystem;

const char *HOT = "hot", *CORE = "core restart", *FULL = "full restart";
int order_of(const std::string &e) { return e == FULL ? 2 : e == CORE ? 1 : 0; }
std::string worse(const std::string &a, const std::string &b) { return order_of(a) >= order_of(b) ? a : b; }

std::string envne(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? std::string(v) : d; }
std::string home() { return envne("HOME"); }
std::string main_data_dir() { return envne("OSA_CORE_MAIN_DATA", envne("OSA_DATA", envne("OSAdata", home() + "/osa_data"))); }
std::string default_repo() { return envne("OSA_REPO", home() + "/git/osa_prod"); }
std::string realp(const std::string &p) { std::error_code ec; auto r = fs::weakly_canonical(fs::absolute(p), ec); return ec ? p : r.string(); }
std::string absp(const std::string &p) { std::error_code ec; auto r = fs::absolute(p, ec); return ec ? p : r.lexically_normal().string(); }
bool isfile(const std::string &p) { std::error_code ec; return fs::is_regular_file(p, ec); }
double mtime_of(const std::string &p) { struct stat st; return ::stat(p.c_str(), &st) == 0 ? (double)st.st_mtim.tv_sec + st.st_mtim.tv_nsec / 1e9 : -1; }
std::string slurp(const std::string &p, bool &ok) {
    std::ifstream f(p, std::ios::binary);
    ok = (bool)f;
    if(!ok) return "";
    std::stringstream ss;
    ss << f.rdbuf();
    return ss.str();
}
std::string fmt_local(double ts, const char *f) {
    time_t t = (time_t)std::floor(ts);
    struct tm l;
    localtime_r(&t, &l);
    char b[64];
    strftime(b, sizeof b, f, &l);
    return b;
}
std::string replace_all(std::string s, const std::string &a, const std::string &b) {
    for(size_t at = 0; (at = s.find(a, at)) != std::string::npos; at += b.size()) s.replace(at, a.size(), b);
    return s;
}
std::string sorted_dump(const J &v) {        // json.dumps(v, sort_keys=True) for comparing values
    if(v.is_object()) {
        std::vector<std::string> keys;
        for(auto it = v.begin(); it != v.end(); ++it) keys.push_back(it.key());
        std::sort(keys.begin(), keys.end());
        std::string out = "{";
        for(size_t i = 0; i < keys.size(); i++) out += (i ? ", " : "") + reg::dumps(J(keys[i])) + ": " + sorted_dump(v[keys[i]]);
        return out + "}";
    }
    if(v.is_array()) {
        std::string out = "[";
        for(size_t i = 0; i < v.size(); i++) out += (i ? ", " : "") + sorted_dump(v[i]);
        return out + "]";
    }
    return reg::dumps(v);
}
std::string short_text(const J &v, size_t width = 60) {
    std::string t = v.is_string() ? v.get<std::string>() : sorted_dump(v);
    return t.size() <= width ? t : t.substr(0, width - 3) + "...";
}

// ---- hashes: a state record's sha is the Python's sha256 prefix or the C++ managers' FNV-1a (mgr_core.cpp sha16)
std::string sha256_16(const std::string &text) {
    unsigned char md[EVP_MAX_MD_SIZE];
    unsigned int n = 0;
    EVP_Digest(text.data(), text.size(), md, &n, EVP_sha256(), nullptr);
    char hex[65];
    for(unsigned i = 0; i < 8 && i < n; i++) std::snprintf(hex + 2 * i, 3, "%02x", md[i]);
    return std::string(hex, 16);
}
std::string fnv_16(const std::string &text) {
    unsigned long long h = 1469598103934665603ULL;
    for(unsigned char c : text) { h ^= c; h *= 1099511628211ULL; }
    char b[20];
    std::snprintf(b, sizeof b, "%016llx", h);
    return b;
}
struct Sha { std::string sha256, fnv; bool ok = false; };
Sha file_sha(const std::string &p) {
    bool ok;
    std::string t = slurp(p, ok);
    Sha s;
    if(!ok) return s;
    s.ok = true; s.sha256 = sha256_16(t); s.fnv = fnv_16(t);
    return s;
}
bool same_sha(const Sha &s, const J &rec) {
    if(!s.ok || !rec.is_object() || !rec.contains("sha") || !rec["sha"].is_string()) return false;
    std::string r = rec["sha"].get<std::string>();
    return r == s.sha256 || r == s.fnv;
}

J flat(const J &cfg) {
    J out = J::object();
    if(!cfg.is_object()) return out;
    for(auto it = cfg.begin(); it != cfg.end(); ++it) if(it.key().empty() || it.key()[0] != '_') out[it.key()] = it.value();
    return out;
}
J read_values(const std::string &p) {
    bool ok;
    std::string t = slurp(p, ok);
    J d;
    if(!ok || !reg::loads(t, d) || !d.is_object()) return J::object();
    return flat(d);
}
// {key: [old, new]} of the keys whose values differ ('(default)' for a key one side lacks)
std::map<std::string, std::pair<J, J>> diff(const J &a0, const J &b0) {
    J a = flat(a0), b = flat(b0);
    std::set<std::string> keys;
    for(auto it = a.begin(); it != a.end(); ++it) keys.insert(it.key());
    for(auto it = b.begin(); it != b.end(); ++it) keys.insert(it.key());
    std::map<std::string, std::pair<J, J>> out;
    for(auto &k : keys) {
        J x = a.contains(k) ? a[k] : J("(default)"), y = b.contains(k) ? b[k] : J("(default)");
        if(sorted_dump(x) != sorted_dump(y)) out[k] = {x, y};
    }
    return out;
}
std::string describe_changes(const J &changed, size_t limit = 12) {
    std::vector<std::string> parts;
    if(changed.is_object())
        for(auto it = changed.begin(); it != changed.end(); ++it)
            if(it.value().is_array() && it.value().size() == 2)
                parts.push_back(it.key() + " " + short_text(it.value()[0]) + " -> " + short_text(it.value()[1]));
    std::sort(parts.begin(), parts.end());
    std::string out;
    for(size_t i = 0; i < parts.size() && i < limit; i++) out += (i ? "; " : "") + parts[i];
    if(parts.size() > limit) out += "; (+" + std::to_string(parts.size() - limit) + " more)";
    return out;
}

// ---- records (written by the C++ managers, mgr_core.cpp write_reload_record, and by osa_public's Python processes)
std::string records_dir(const std::string &data) { return data + "/var/hot_reload"; }
std::vector<J> read_states(const std::string &data) {
    std::vector<J> out;
    std::error_code ec;
    std::vector<std::string> names;
    for(auto &e : fs::directory_iterator(records_dir(data) + "/state", ec)) if(e.path().extension() == ".json") names.push_back(e.path().string());
    std::sort(names.begin(), names.end());
    for(auto &n : names) {
        bool ok;
        J d;
        if(reg::loads(slurp(n, ok), d) && ok && d.is_object()) out.push_back(d);
    }
    return out;
}
std::vector<J> read_records(const std::string &data, size_t limit = 5000) {
    std::ifstream f(records_dir(data) + "/loads.jsonl");
    std::vector<std::string> lines;
    std::string l;
    while(std::getline(f, l)) lines.push_back(l);
    std::vector<J> out;
    for(size_t i = lines.size() > limit ? lines.size() - limit : 0; i < lines.size(); i++) { J d; if(reg::loads(lines[i], d) && d.is_object()) out.push_back(d); }
    return out;
}
std::string jstr(const J &d, const char *k) { return d.is_object() && d.contains(k) && d[k].is_string() ? d[k].get<std::string>() : ""; }
double jnum(const J &d, const char *k) { return d.is_object() && d.contains(k) && d[k].is_number() ? d[k].get<double>() : 0; }
// The newest ok state record of `path` from any process (its values: what the running code last applied)
bool last_loaded(const std::string &data, const std::string &path, J &best) {
    bool found = false;
    for(auto &st : read_states(data)) {
        if(absp(jstr(st, "file")) != absp(path)) continue;
        if(st.contains("ok") && st["ok"].is_boolean() && !st["ok"].get<bool>()) continue;
        if(!found || jnum(st, "ts") > jnum(best, "ts")) { best = st; found = true; }
    }
    return found;
}

// ------------------------------------------------------------------------------------------------------------------
// The audit table: every parameter source a running OSA process reads, who reads it, when a change takes effect.
// restart: keys of the source that still need a restart; every other key is HOT within `within_sec` of the write.
// path: relative to the core's data root ({mode}: paper / virtual / ...; {api}: webull / ...; {core}: the core).
// ------------------------------------------------------------------------------------------------------------------
struct Restart { const char *effect; std::string why; };
struct Source {
    std::string name, title;
    std::vector<std::string> paths;
    std::string readers;
    int within_sec;
    std::string when, before, validate;
    std::map<std::string, Restart> restart;
    std::string process;
};
const std::vector<Source> &sources() {
    static const std::vector<Source> S = {
        {"trade_settings", "trading profile (trade_settings_paper.json: every trade setting - stops, sizing, toxicity points, "
                           "pre_buy_profiles / grid weights, personal_quota_*, china_timing_*, candle_*, *_kill flags)",
         {"trading/trade_settings_paper.json", "trading/{api}/trade_settings_paper.json", "trading/trade_settings.json"},
         "every trader run (cpp/bin/osa_trader through osa_trader.sh: cycle / fast / flatten / night / report, a fresh process "
         "each run); the trader manager (news_overnight for the night slot)",
         300, "the next trader run: the next 5 minute cycle (a fast pass within 30 s while something is held or working); "
              "the trader manager on its next 1 s tick",
         "already per run (no restart)", "trade", {}, "trader"},
        {"api_settings", "a broker API's settings (trading/<api>/api_settings.json: rate share, enabled)",
         {"trading/{api}/api_settings.json"}, "every trader run and fast pass (make_broker reads it before the credentials)",
         300, "the next trader run / fast pass", "already per run", "json", {}, "trader"},
        {"kill_flags", "kill switches (trading/KILL, trading/KILL_<mode>, trading/<api>/KILL_<mode>)",
         {"trading/KILL", "trading/KILL_{mode}", "trading/{api}/KILL_{mode}"},
         "every trader run and fast pass (the kill check comes first)", 300, "the next trader run / fast pass",
         "already per run", "flag", {}, "trader"},
        {"trader_manager_config", "trader manager config (etc/osa_sip_trader_manager/<mode>/config.json: cycle grid, fast_sec, "
                                  "timeouts, night_cycles, gate)",
         {"etc/osa_sip_trader_manager/{mode}/config.json", "var/osa_sip_trader_manager/{mode}/config.json"},
         "the trader manager (cpp/bin/osa_sip_trader_manager, long-running) and its supervisor (hang_sec)", 5,
         "the manager's next 1 s tick (mtime check)", "START-ONLY before 11/03: read when the manager started",
         "trader_manager", {}, "trader_manager"},
        {"sip_manager_config", "SIP manager config (etc/osa_sip_manager/config.json: profiles, anchors, windows, night_list_*)",
         {"etc/osa_sip_manager/config.json", "var/osa_sip_manager/config.json"},
         "the SIP manager (cpp/bin/osa_sip_manager, long-running) and its supervisor (hang_sec)", 10,
         "the manager's next tick (tick_sec, 2 s; mtime check)", "START-ONLY before 11/03: read at start; 'reload' / SIGHUP",
         "sip_manager", {}, "sip_manager"},
        {"regression_manager_config", "regression manager config (etc/osa_regression/config.json, production only)",
         {"etc/osa_regression/config.json", "var/osa_regression/config.json"},
         "the two regression managers (cpp/bin/osa_sip_regression_manager: sip, sip_trader)", 5,
         "the manager's next 1 s tick (mtime check)", "START-ONLY before 11/03: read at start", "regression_manager", {},
         "regression_manager"},
        {"news_manager_config", "news manager config (etc/osa_news_manager/config.json, production only)",
         {"etc/osa_news_manager/config.json", "var/osa_news_manager/config.json"}, "the news manager (cpp/bin/osa_news_manager)",
         5, "the manager's next 1 s tick (mtime check)", "START-ONLY before 11/03: read at start", "news_manager", {},
         "news_manager"},
        {"news_hot_settings", "news hot list settings (news/hot/settings.json)", {"news/hot/settings.json"},
         "the news manager (the hot list detector, cpp/bin/osa_news_hot)", 5, "the news manager's next tick (mtime check)",
         "START-ONLY before 11/03: read at start", "json", {}, "news_manager"},
        {"news_overnight_poll", "news_overnight as the news manager reads it (production's trade_settings_paper.json)", {},
         "the news manager (night polling)", 5, "the news manager's next tick (mtime check)", "cached 300 s (TTL)", "none", {},
         "news_manager"},
        {"core_manifest", "a dev core's manifest (cores/<name>/core.json)", {"{main}/cores/{core}/core.json"},
         "the core's SIP manager (data_mode, agent) and trader manager (agent); production's managers (DevCores: node, the "
         "AI key gate, every 60 s); every run (sip_settings, lists, broker_accounts)",
         60, "the core's managers' next tick; production's DevCores within 60 s",
         "data_mode (shadow) and agent.enabled were START-ONLY in the core's managers", "manifest",
         {{"run_mode", {CORE, "the trader manager's --mode (virtual / paper) is chosen when it starts: osa_core.sh managers "
                              "restart {core}"}},
          {"broker_accounts", {CORE, "the core's trader manager keeps the broker environment it started with"}},
          {"name", {FULL, "a core is never renamed in place"}}},
         "sip_manager"},
        {"registry", "the core registry (cores/registry.json)", {"{main}/cores/registry.json"},
         "production's managers (DevCores: the dev cores to keep running, every 60 s); every process at start (which core it is)",
         60, "production's DevCores within 60 s (a new or removed dev core)",
         "the production / dev role of a running manager was fixed at its start (it still is)", "json",
         {{"production", {FULL, "a promotion moves the production role: osa_update.sh stop / start (osa_core.sh promote never "
                                "runs in the no-switch windows)"}}},
         "sip_manager"},
        {"managers_off", "a dev core's on / off flag (cores/<name>/var/managers.off)", {"{main}/cores/{core}/var/managers.off"},
         "production's managers (DevCores: never start an off core, every 60 s); the core's own managers", 60,
         "the core's own managers stop on their next tick after it appears; production's DevCores starts the core within 60 s "
         "after it is removed",
         "a running core's managers ignored it", "flag", {}, "trader_manager"},
        {"broker_env", "broker credentials source: the secrets database ~/.drsecrets/drtrade_secrets.ehd (osa_keys.sh; only its "
                       "mtime is looked at, never its contents)",
         {}, "every trader run (the wrapper loads it via osa_keys.sh)", 300, "the next trader run", "already per run", "none",
         {}, "trader"},
        {"finviz_auth", "Finviz token (osa_keys.sh finviz)", {}, "every SIP run (the SIP manager sources it in the child)", 600,
         "the next SIP run", "already per run", "none", {}, "sip"},
        {"engine_params", "the core engine's rules for a core ({engine}/<core>/params.json: score steps, thresholds, fresh_bars, "
                          "min_bars, daytrade_lookback, stop_atr, ...; osa_core_eval --defaults lists them)",
         {"{engine}/{ecore}/params.json"}, "the core's resident evaluator (osa_core_eval --core <core> --follow)", 60,
         "the evaluator's next pass: it re-reads the file when it changes (and on SIGHUP: osa_core_engine.sh reload <core>), a "
         "pass at least every 60 s",
         "hot from the start (11/03); a bad file is refused and the last good params stay (status.json params_error)", "engine",
         {}, "engine_eval"},
        {"engine_bridge", "the SIP run bridge mode ({engine}/sip_engine_mode: off | shadow | use; OSA_SIP_ENGINE in a run's "
                          "environment wins)",
         {"{engine}/sip_engine_mode"}, "every SIP run (when the run starts)", 600,
         "the next SIP run (osa_core_engine.sh bridge off|shadow|use)", "per run", "engine_mode", {}, "sip"},
        {"engine_cores", "the core engine's cores ({engine}/cores.txt, one per line; default main) and its off flags",
         {"{engine}/cores.txt"}, "osa_core_engine.sh ensure (cron, every minute)", 60,
         "the next ensure (within a minute) starts a core added; a core taken out keeps running until 'osa_core_engine.sh "
         "stop <core>'",
         "per ensure", "none", {}, "engine"},
    };
    return S;
}
const Source *source_by_name(const std::string &n) {
    for(auto &s : sources()) if(s.name == n) return &s;
    return nullptr;
}

struct ProcKind { std::string kind; bool long_running; std::string what, how; };
const std::vector<ProcKind> &proc_kinds() {
    static const std::vector<ProcKind> P = {
        {"trader_run", false, "osa_trader.sh cycle / fast / flatten / night / report (a trader manager child): a fresh "
                              "cpp/bin/osa_trader each run", "automatic at its next run"},
        {"sip_run", false, "a SIP run (osa_sip_manager child: run_osa_sip_model.sh, cpp/bin/osa_sip_driver)", "automatic at its next run"},
        {"cron_job", false, "every other crontab script (TAM, FAM, screeners, archive, journal, session scores, ...)", "automatic at its next run"},
        {"sip_manager", true, "cpp/bin/osa_sip_manager (and its supervisor)", "rebuild, then restart (osa_update.sh stop / start)"},
        {"trader_manager", true, "cpp/bin/osa_sip_trader_manager (and its supervisor)", "rebuild, then restart"},
        {"regression_manager", true, "cpp/bin/osa_sip_regression_manager (production)", "full restart"},
        {"news_manager", true, "cpp/bin/osa_news_manager (production; osa_news_hot and osa_ingest are its children)", "full restart"},
        {"hold_manager", true, "cpp/bin/osa_hold_manager (TAM / FAM)", "restart (osa_hold_manager.sh --model M stop, then ensure)"},
        {"osa_ingest", true, "cpp/bin/osa_ingest --follow (started by the news manager; reads no trading params)", "full restart (news manager)"},
        {"news_hot", true, "cpp/bin/osa_news_hot worker (started by the news manager)", "full restart (news manager)"},
        {"gui", true, "the C++ windows (osa_cockpit, osa_trader_flow, osa_trades, osa_manual_trade, osa_regression, osa_confidence, "
                      "osa_validation, osa_sip, osa_news, osa_learn, osa_settings)", "close and open the window again"},
        {"engine_feed", true, "the core engine feeder (cpp/bin/osa_market_feed, osa_core_engine.sh feed)", "osa_core_engine.sh restart feed"},
        {"engine_market", true, "the core engine bar store writer (cpp/bin/osa_market --follow)", "rebuild, then osa_core_engine.sh restart market"},
        {"engine_eval", true, "a core's engine evaluator (osa_core_eval --core X --follow)", "rebuild, then osa_core_engine.sh swap X BINARY (one core) or restart X"},
    };
    return P;
}
bool long_running(const std::string &kind) {
    for(auto &p : proc_kinds()) if(p.kind == kind) return p.long_running;
    return false;
}

// ---- the code-file table of a per-core hot update: first match wins; anything not listed is SHARED
const char *INERT = "inert", *CORE_ONLY = "core-only", *SHARED = "shared";
struct CodeRow { std::string pattern; const char *cls; std::string core, why; };
const std::vector<CodeRow> &code_table() {
    static const std::vector<CodeRow> T = {
        {"docs/*", INERT, "", ""}, {"*.md", INERT, "", ""}, {"automate/tests/*", INERT, "", ""},
        {"cpp/*/test_*", INERT, "", ""}, {"cpp/*/tests/*", INERT, "", ""},
        {"cpp/osa_trader/china_timing.h", CORE_ONLY, "china_timing", ""},
        {"cpp/osa_trader/personal_quota.h", CORE_ONLY, "personal", ""},
        {"cores/{core}/*", CORE_ONLY, "{core}", ""},
        {"cpp/osa_market_feed/*", SHARED, "", "core engine: the one feeder of every core"},
        {"automate/osa_core_engine.sh", SHARED, "", "core engine: the cron ensure line of every core"},
        {"automate/osa_market_keys.sh", SHARED, "", "core engine: the feeder's market data key"},
        {"cpp/osa_market/*", SHARED, "", "core engine: the bar store writer (one per node; rebuild + restart market)"},
        {"cpp/osa_core_eval/*", SHARED, "", "core engine: the evaluator of every core (rebuild, then swap per core)"},
        {"cpp/bin/osa_market", SHARED, "", "core engine: the bar store writer"},
        {"cpp/bin/osa_core_eval", SHARED, "", "core engine: the evaluator of every core"},
    };
    return T;
}
std::pair<std::string, std::string> classify_file(std::string path, const std::string &core) {
    while(path.rfind("./", 0) == 0) path = path.substr(2);
    while(!path.empty() && path[0] == '/') path = path.substr(1);
    for(auto &e : code_table()) {
        std::string pat = replace_all(e.pattern, "{core}", core);
        if(fnmatch(pat.c_str(), path.c_str(), 0) != 0) continue;
        std::string owner = replace_all(e.core, "{core}", core);
        if(std::string(e.cls) == CORE_ONLY && owner != core)
            return {SHARED, "core-only for " + owner + " (another core: a hot update of " + owner + " does not cover it)"};
        return {e.cls, e.why.empty() ? e.pattern : e.why};
    }
    return {SHARED, "not in the core-only table (unknown = shared)"};
}

// ---- paths
std::string engine_root(const std::string &main) {
    std::string var = envne("OSAvar");
    if(var.empty() || realp(main) != realp(main_data_dir())) var = main + "/var";
    return var + "/osa_core_engine";
}
std::string engine_core(const std::string &core, bool production) { return production ? "main" : core; }
std::string expand(const std::string &pat, const std::string &root, const std::string &main, const std::string &core) {
    bool production = realp(root) == realp(main);
    if(pat.rfind("{engine}", 0) == 0)
        return engine_root(main) + "/" + replace_all(pat.substr(std::string("{engine}/").size()), "{ecore}", engine_core(core, production));
    std::string base = pat.rfind("{main}", 0) == 0 ? main : root;
    return base + "/" + replace_all(replace_all(pat, "{main}/", ""), "{core}", core);
}
std::string regex_escape(const std::string &s) {
    static const std::string special = R"(\^$.|?*+()[]{})";
    std::string out;
    for(char c : s) { if(special.find(c) != std::string::npos) out += '\\'; out += c; }
    return out;
}
std::string source_of(const std::string &path, const std::string &root, const std::string &main, const std::string &core) {
    for(auto &s : sources())
        for(auto &pat : s.paths) {
            std::string full = expand(pat, root, main, core);
            std::string rx = replace_all(replace_all(regex_escape(full), "\\{mode\\}", "[^/]+"), "\\{api\\}", "[^/]+");
            if(std::regex_match(absp(path), std::regex(rx))) return s.name;
        }
    return "";
}
std::vector<std::string> glob_paths(const std::string &p) {
    // {mode} / {api} = one path segment: list the folder at that point
    std::vector<std::string> out;
    size_t at = std::min(p.find("{mode}"), p.find("{api}"));
    if(at == std::string::npos) { out.push_back(p); return out; }
    std::string head = p.substr(0, at);
    size_t slash = head.rfind('/');
    std::string dir = head.substr(0, slash), prefix = head.substr(slash + 1);
    size_t end = p.find('/', at);
    std::string rest = end == std::string::npos ? "" : p.substr(end);
    std::string token_end = p.substr(at, (end == std::string::npos ? p.size() : end) - at);
    std::string suffix = token_end.substr(token_end.find('}') + 1);
    std::error_code ec;
    std::vector<std::string> names;
    for(auto &e : fs::directory_iterator(dir, ec)) {
        std::string n = e.path().filename().string();
        if(n.rfind(prefix, 0) != 0 || n.size() < prefix.size() + suffix.size()) continue;
        if(!suffix.empty() && n.compare(n.size() - suffix.size(), suffix.size(), suffix) != 0) continue;
        names.push_back(n);
    }
    std::sort(names.begin(), names.end());
    for(auto &n : names) for(auto &x : glob_paths(dir + "/" + n + rest)) out.push_back(x);
    return out;
}
std::vector<std::pair<std::string, std::string>> watched_files(const std::string &root, const std::string &main, const std::string &core, bool production) {
    std::vector<std::pair<std::string, std::string>> out;
    for(const char *name : {"trade_settings", "trader_manager_config", "sip_manager_config", "core_manifest", "registry",
                            "regression_manager_config", "news_manager_config", "news_hot_settings", "api_settings", "engine_params"}) {
        const Source *s = source_by_name(name);
        std::string n = name;
        for(auto &pat : s->paths) {
            if(production && pat.rfind("{main}/cores/{core}", 0) == 0) continue;
            if(!production && (n == "regression_manager_config" || n == "news_manager_config" || n == "news_hot_settings" || n == "registry")) continue;
            auto cands = glob_paths(expand(pat, root, main, core));
            bool any = false;
            for(auto &c : cands)
                if(isfile(c)) {
                    any = true;
                    if(std::find(out.begin(), out.end(), std::make_pair(n, c)) == out.end()) out.push_back({n, c});
                }
            if(any && n != "trader_manager_config" && n != "api_settings") break;     // the first existing path is the one read
        }
    }
    return out;
}

// ---- running processes (Linux /proc): kind, core, start time, exe
struct Proc { long pid = 0; std::string kind, core, exe; double start = 0; std::vector<std::string> argv; };
std::string base_name(const std::string &p) { return fs::path(p).filename().string(); }
bool has_arg(const std::vector<std::string> &argv, const std::string &a, size_t upto = 1000) {
    for(size_t i = 0; i < argv.size() && i < upto; i++) if(argv[i] == a) return true;
    return false;
}
std::string proc_kind(const std::vector<std::string> &argv, const std::string &repo) {
    static const std::map<std::string, std::string> MANAGERS = {
        {"osa_sip_manager", "sip_manager"}, {"osa_sip_trader_manager", "trader_manager"},
        {"osa_sip_regression_manager", "regression_manager"}, {"osa_news_manager", "news_manager"}, {"osa_hold_manager", "hold_manager"}};
    static const std::set<std::string> GUIS = {"osa_cockpit", "osa_trader_flow", "osa_trades", "osa_manual_trade", "osa_news",
                                               "osa_regression", "osa_sip", "osa_validation", "osa_confidence", "osa_learn",
                                               "osa_settings", "osa_launcher"};
    if(argv.empty()) return "";
    std::string b0 = base_name(argv[0]);
    std::string joined;
    for(auto &a : argv) joined += a + " ";
    auto m = MANAGERS.find(b0);
    if(m != MANAGERS.end() && !has_arg(argv, "plan-only", 6) && !has_arg(argv, "replay", 6) && !has_arg(argv, "news-grid", 6)) return m->second;
    if(b0 == "osa_trader") return "trader_run";
    for(size_t i = 0; i < argv.size() && i < 3; i++) if(base_name(argv[i]) == "osa_trader.sh") return "trader_run";
    if(b0 == "osa_ingest" && has_arg(argv, "--follow")) return "osa_ingest";
    if(b0 == "osa_news_hot" && has_arg(argv, "worker", 3)) return "news_hot";
    if(b0 == "osa_market" && has_arg(argv, "--follow")) return "engine_market";
    if(b0 == "osa_core_eval" && has_arg(argv, "--follow")) return "engine_eval";
    if(b0 == "osa_market_feed") return "engine_feed";
    if(GUIS.count(b0)) return "gui";
    if(joined.find(repo + "/automate/") != std::string::npos) return "cron_job";
    return "";
}
std::vector<Proc> processes(const std::string &repo) {
    std::vector<Proc> out;
    long boot = 0;
    {
        std::ifstream f("/proc/stat");
        std::string l;
        while(std::getline(f, l)) if(l.rfind("btime", 0) == 0) boot = std::atol(l.c_str() + 5);
    }
    long tick = sysconf(_SC_CLK_TCK);
    if(tick <= 0) tick = 100;
    uid_t uid = getuid();
    pid_t me = getpid();
    std::error_code ec;
    std::string rrepo = realp(repo);
    for(auto &e : fs::directory_iterator("/proc", ec)) {
        std::string n = e.path().filename().string();
        if(n.empty() || !std::all_of(n.begin(), n.end(), ::isdigit)) continue;
        long pid = std::atol(n.c_str());
        if(pid == me) continue;
        struct stat st;
        if(::stat(e.path().c_str(), &st) != 0 || st.st_uid != uid) continue;
        bool ok;
        std::string cmd = slurp(e.path().string() + "/cmdline", ok);
        if(!ok || cmd.empty()) continue;
        Proc p;
        p.pid = pid;
        size_t at = 0;
        while(at < cmd.size()) {
            size_t z = cmd.find('\0', at);
            if(z == std::string::npos) z = cmd.size();
            if(z > at) p.argv.push_back(cmd.substr(at, z - at));
            at = z + 1;
        }
        char buf[4096];
        ssize_t len = readlink((e.path().string() + "/exe").c_str(), buf, sizeof buf - 1);
        if(len > 0) { buf[len] = 0; p.exe = buf; }
        // a native process belongs to this checkout only when its binary is under the repo; a script when the repo's
        std::string exe_clean = p.exe.size() > 10 && p.exe.compare(p.exe.size() - 10, 10, " (deleted)") == 0 ? p.exe.substr(0, p.exe.size() - 10) : p.exe;
        bool mine = exe_clean.rfind(rrepo + "/", 0) == 0;
        for(auto &a : p.argv) if(a.rfind(rrepo + "/", 0) == 0 || a.rfind(repo + "/", 0) == 0) mine = true;
        if(!mine) continue;
        p.kind = proc_kind(p.argv, repo);
        if(p.kind.empty()) continue;
        for(size_t i = 0; i < p.argv.size(); i++) {
            if(p.argv[i] == "--core" && i + 1 < p.argv.size()) p.core = p.argv[i + 1];
            else if(p.argv[i].rfind("--core=", 0) == 0) p.core = p.argv[i].substr(7);
        }
        if(p.core.empty()) {
            std::string env = slurp(e.path().string() + "/environ", ok);
            for(size_t a = 0; ok && a < env.size();) {
                size_t z = env.find('\0', a);
                if(z == std::string::npos) z = env.size();
                if(env.compare(a, 9, "OSA_CORE=") == 0) p.core = env.substr(a + 9, z - a - 9);
                a = z + 1;
            }
        }
        std::string stat_text = slurp(e.path().string() + "/stat", ok);
        size_t rp = stat_text.rfind(')');
        if(ok && rp != std::string::npos) {
            std::istringstream ss(stat_text.substr(rp + 1));
            std::string f;
            for(int i = 0; i < 20 && (ss >> f); i++) if(i == 19) p.start = boot + std::atof(f.c_str()) / (double)tick;
        }
        out.push_back(p);
    }
    return out;
}

const double BINARY_SLACK_SEC = 2.0;
std::string native_exe(const Proc &p) {
    if(p.exe.empty() || p.argv.empty()) return "";
    std::string e = p.exe.size() > 10 && p.exe.compare(p.exe.size() - 10, 10, " (deleted)") == 0 ? p.exe.substr(0, p.exe.size() - 10) : p.exe;
    std::string b = base_name(e);
    for(const char *interp : {"python", "bash", "sh", "dash", "zsh", "perl", "env"}) if(b.rfind(interp, 0) == 0) return "";
    if(b != base_name(p.argv[0])) return "";
    return p.exe;
}
std::pair<bool, std::string> binary_replaced(const Proc &p) {
    std::string exe = native_exe(p);
    if(exe.empty()) return {false, ""};
    if(exe.size() > 10 && exe.compare(exe.size() - 10, 10, " (deleted)") == 0) return {true, "binary replaced after start"};
    double m = mtime_of(exe);
    if(m < 0) return {false, ""};
    if(p.start > 0 && m > p.start + BINARY_SLACK_SEC)
        return {true, "binary rebuilt " + fmt_local(m, "%m/%d %H:%M") + " after start " + fmt_local(p.start, "%m/%d %H:%M")};
    return {false, ""};
}
std::string restart_fix(const Proc &p) {
    if(p.kind == "osa_ingest" || p.kind == "news_hot") return "restart the news manager (it starts " + p.kind + ")";
    if(p.kind == "gui") return "close and open the window again";
    if(p.kind == "engine_feed") return "osa_core_engine.sh restart feed";
    if(p.kind == "engine_market") return "osa_core_engine.sh restart market";
    if(p.kind == "engine_eval") return "osa_core_engine.sh restart " + (p.core.empty() ? std::string("main") : p.core) + " (or swap it)";
    return "restart " + (p.argv.empty() ? p.kind : base_name(p.argv[0])) + " (osa_update.sh stop / start)";
}
struct Stale { Proc p; std::string effect, fix, why; };
std::vector<Stale> stale(const std::vector<Proc> &procs) {
    std::vector<Stale> out;
    for(auto &p : procs) {
        if(!long_running(p.kind) || native_exe(p).empty()) continue;
        auto r = binary_replaced(p);
        if(!r.first) continue;
        std::string eff = p.kind == "engine_eval" && !p.core.empty() && p.core != "main" ? CORE : FULL;
        out.push_back({p, eff, restart_fix(p), r.second});
    }
    return out;
}

// ---- validation: the readers' own loaders
std::string core_run_mode(const std::string &main, const std::string &core) {
    if(main.empty() || core.empty()) return "paper";
    J m = read_values(main + "/cores/" + core + "/core.json");
    std::string mode = jstr(m, "run_mode");
    return mode == "virtual" || mode == "replay" ? mode : "paper";
}
std::string tmp_copy(const std::string &path, const J &values, std::string &dir) {
    char tmpl[] = "/tmp/osa_param_check.XXXXXX";
    char *d = mkdtemp(tmpl);
    if(!d) return "";
    dir = d;
    std::string f = dir + "/" + base_name(path);
    std::ofstream o(f);
    o << reg::dumps(values);
    return f;
}
std::vector<std::string> engine_params_errors(const std::string &repo, const std::string &path, const J &values) {
    if(!values.is_object()) return {path + ": the params file is not a JSON object"};
    std::string bin = repo + "/cpp/bin/osa_core_eval";
    if(access(bin.c_str(), X_OK) != 0) return {};
    std::string cmd = "'" + bin + "' --batch /dev/null --params '" + path + "' 2>&1 >/dev/null";
    FILE *f = popen(cmd.c_str(), "r");
    if(!f) return {"osa_core_eval: cannot run"};
    std::string err;
    char b[512];
    while(fgets(b, sizeof b, f)) err += b;
    int rc = pclose(f);
    if(rc == 0) return {};
    std::vector<std::string> lines;
    std::istringstream ss(err);
    std::string l;
    while(std::getline(ss, l)) if(!otr::strip(l).empty()) lines.push_back(otr::strip(l));
    return {lines.empty() ? "refused (exit " + std::to_string(WIFEXITED(rc) ? WEXITSTATUS(rc) : rc) + ")" : lines.back()};
}
// The kind of each trade setting against its default (the catalog's "is not a number" class of errors: the trader's
// loader takes any JSON value): a number default wants a number, a boolean a boolean, a list a list, an object an
// object. Strings and null defaults are not checked (several take "auto" or a number). Unknown keys are left to the
// loader (strict on live) and to the unknown-key warning.
std::vector<std::string> trade_type_errors(const J &values) {
    std::vector<std::string> out;
    if(!values.is_object()) return out;
    J defaults;
    reg::loads(otr::settings::DEFAULTS_JSON, defaults);
    for(auto it = values.begin(); it != values.end(); ++it) {
        if(!defaults.contains(it.key())) continue;
        const J &d = defaults[it.key()], &v = it.value();
        const char *want = nullptr;
        if(d.is_boolean() && !v.is_boolean()) want = "true or false";
        else if(d.is_number() && (!v.is_number() || v.is_boolean())) want = "a number";
        else if(d.is_array() && !v.is_array()) want = "a list";
        else if(d.is_object() && !v.is_object()) want = "an object";
        if(want) out.push_back(it.key() + ": " + (v.is_string() ? "'" + v.get<std::string>() + "'" : reg::dumps(v)) + " is not " + want);
    }
    return out;
}
std::vector<std::string> validate(const std::string &src, const std::string &path, const J &values, const std::string &main,
                                  const std::string &core, const std::string &repo) {
    const Source *s = source_by_name(src);
    std::string kind = s ? s->validate : "json";
    std::vector<std::string> errors;
    if(kind == "flag" || kind == "none") return errors;
    std::string dir;
    std::string f = tmp_copy(path, values, dir);
    if(f.empty()) return {"cannot write a temporary copy"};
    try {
        if(kind == "trade") {
            std::string b = base_name(path);
            bool own = b.rfind("trade_settings_", 0) == 0 && b.size() > 5 && b.compare(b.size() - 5, 5, ".json") == 0;
            bool live = b.size() >= 10 && b.compare(b.size() - 10, 10, "_live.json") == 0;
            otr::settings::load(f, own, live);
            errors = trade_type_errors(values);
        } else if(kind == "trader_manager") {
            osam::trader::load_config(f);
        } else if(kind == "sip_manager") {
            osam::sip::load_config(f);
        } else if(kind == "regression_manager") {
            osam::regression::load_config(f);
        } else if(kind == "news_manager") {
            osam::news::load_config(f);
        } else if(kind == "engine") {
            errors = engine_params_errors(repo, f, values);
        } else if(kind == "engine_mode") {
            std::string text = values.is_string() ? values.get<std::string>() : "";
            if(text.empty()) { bool ok; text = slurp(path, ok).substr(0, 64); }
            std::istringstream ss(text);
            std::string w;
            ss >> w;
            std::transform(w.begin(), w.end(), w.begin(), ::tolower);
            if(w != "off" && w != "shadow" && w != "use") errors.push_back(path + ": the bridge mode is off, shadow or use");
        } else if(kind == "manifest") {
            J merged = osacore::manifest_defaults();
            for(auto it = values.begin(); values.is_object() && it != values.end(); ++it) merged[it.key()] = it.value();
            merged["name"] = core;
            osacore::check_manifest(merged, false, path);
        } else if(kind == "json") {
            if(!values.is_object() && !values.is_array()) errors.push_back(path + ": not JSON");
        }
    } catch(const std::exception &e) {
        errors.push_back(replace_all(e.what(), f, path));
    }
    std::error_code ec;
    fs::remove_all(dir, ec);
    return errors;
}
const std::set<std::string> &engine_keys() {      // osa_core_lib.h Params
    static const std::set<std::string> K = {
        "version", "fresh_bars", "min_score", "min_bars", "daytrade_lookback", "volume_steps", "move_steps", "range_steps",
        "short_steps", "catalyst_tagged", "catalyst_news", "sar_fresh", "sar_aligned", "macd_fresh", "macd_rising", "macd_aligned",
        "trend_strong_adx", "trend_adx", "trend_strong", "trend_aligned", "trend_weak", "breakout_full", "breakout_near",
        "breakout_near_long", "breakout_near_short", "squeeze_max", "small_float", "small_float_points", "stop_atr",
        "direction_votes", "comment", "comments", "core", "updated", "updated_by"};
    return K;
}
std::set<std::string> unknown_keys(const std::string &src, const J &values) {
    std::set<std::string> out;
    const Source *s = source_by_name(src);
    if(!s || !values.is_object()) return out;
    if(s->validate == "engine") {
        for(auto it = values.begin(); it != values.end(); ++it) if(!engine_keys().count(it.key())) out.insert(it.key());
    } else if(s->validate == "trade") {
        J defaults;
        reg::loads(otr::settings::DEFAULTS_JSON, defaults);
        for(auto it = values.begin(); it != values.end(); ++it)
            if(!defaults.contains(it.key()) && (it.key().empty() || it.key()[0] != '_')) out.insert(it.key());
    }
    return out;
}
std::pair<std::string, std::string> effect_of(const std::string &src, const std::string &key, const std::string &core) {
    const Source *s = source_by_name(src);
    auto it = s->restart.find(key);
    if(it != s->restart.end()) return {it->second.effect, replace_all(it->second.why, "{core}", core)};
    return {HOT, s->when};
}
std::vector<Proc> readers(const std::string &src, const std::vector<Proc> &procs, const std::string &core) {
    const Source *s = source_by_name(src);
    std::map<std::string, std::vector<std::string>> want = {
        {"trader", {"trader_manager"}}, {"trader_manager", {"trader_manager"}}, {"sip_manager", {"sip_manager"}},
        {"regression_manager", {"regression_manager"}}, {"news_manager", {"news_manager"}}, {"sip", {"sip_manager"}},
        {"engine_eval", {"engine_eval"}}};
    std::vector<Proc> out;
    auto w = want.find(s->process);
    if(w == want.end()) return out;
    for(auto &p : procs) {
        if(std::find(w->second.begin(), w->second.end(), p.kind) == w->second.end()) continue;
        if(p.kind == "engine_eval" ? (p.core.empty() ? std::string("main") : p.core) == engine_core(core, core.empty()) : p.core == core) out.push_back(p);
    }
    return out;
}

double iso_ts(const std::string &t) {
    struct tm tm{};
    const char *e = strptime(t.c_str(), "%Y-%m-%dT%H:%M:%S", &tm);
    if(!e) return -1;
    tm.tm_isdst = -1;
    return (double)mktime(&tm);
}
struct Row { std::string core, src, key, change, valid, effect, who; };

bool engine_pending(const std::string &main, const std::string &name, bool production, const std::string &path, std::vector<Row> &rows) {
    std::string ecore = engine_core(name, production);
    J st = read_values(engine_root(main) + "/" + ecore + "/status.json");
    if(st.empty()) return false;
    if(st.contains("params_error") && !st["params_error"].is_null() && reg::truthy(st["params_error"])) {
        rows.push_back({name, "engine_params", "(file)", "refused by the evaluator", "INVALID: " + short_text(st["params_error"], 400), HOT,
                        "engine core " + ecore + ": the last good params (version " + short_text(st.value("params_version", J()), 12) +
                            ") stay in use until the file is fixed"});
        return true;
    }
    double started = iso_ts(jstr(st, "started")), m = mtime_of(path);
    if(m < 0) return false;
    if(started >= 0 && m > started) {
        J v = read_values(path);
        rows.push_back({name, "engine_params", "(file)", "version " + short_text(st.value("params_version", J()), 12) + " -> " +
                                                             short_text(v.value("version", J()), 12),
                        "valid", HOT, "pending since " + fmt_local(m, "%H:%M:%S") + ": " + source_by_name("engine_params")->when});
    }
    if(st.contains("params_unknown_keys") && st["params_unknown_keys"].is_array()) {
        std::vector<std::string> ks;
        for(auto &k : st["params_unknown_keys"]) if(k.is_string()) ks.push_back(k.get<std::string>());
        std::sort(ks.begin(), ks.end());
        for(auto &k : ks) rows.push_back({name, "engine_params", k, "(kept, not used)", "WARN: unknown key, the evaluator ignores it", HOT, "engine core " + ecore});
    }
    return false;
}

struct CheckArgs {
    std::string core, file, key, value, data, repo;
    bool all = false, have_value = false, confirm = false, no_code = false;
    double timeout = 360;
};
struct Pending { std::string root, path, src; Sha sha; };

bool confirm_load(const std::string &root, const std::string &path, const Sha &sha, double timeout) {
    double deadline = (double)time(nullptr) + timeout;
    std::printf("waiting up to %ds for the next cycle to load %s ...\n", (int)timeout, path.c_str());
    for(;;) {
        auto recs = read_records(root);
        for(auto r = recs.rbegin(); r != recs.rend(); ++r) {
            if(absp(jstr(*r, "file")) != absp(path) || !same_sha(sha, *r)) continue;
            std::string at = jstr(*r, "at");
            at = at.size() > 11 ? at.substr(11) : at;
            if(r->contains("ok") && (*r)["ok"].is_boolean() && (*r)["ok"].get<bool>()) {
                std::string ch = describe_changes(r->value("changed", J::object()));
                std::printf("applied at %s by %s pid %lld: %s\n", at.c_str(), jstr(*r, "process").c_str(), (long long)jnum(*r, "pid"),
                            ch.empty() ? "loaded" : ch.c_str());
                return true;
            }
            std::printf("REFUSED at %s by %s pid %lld: %s\n", at.c_str(), jstr(*r, "process").c_str(), (long long)jnum(*r, "pid"),
                        jstr(*r, "error").c_str());
            return false;
        }
        if((double)time(nullptr) >= deadline) {
            std::printf("NOT confirmed: no process loaded it within %ds (outside the trading hours no cycle runs)\n", (int)timeout);
            return false;
        }
        std::this_thread::sleep_for(std::chrono::seconds(2));
    }
}

J parse_value(const std::string &t) {
    J v;
    if(reg::loads(t, v)) return v;
    return J(t);
}

int check(const CheckArgs &a) {
    std::string main = a.data.empty() ? main_data_dir() : a.data;
    std::string repo = a.repo.empty() ? default_repo() : a.repo;
    J reg_doc;
    std::string prod_name = "public";
    try { reg_doc = osacore::load_registry(main); prod_name = reg_doc["production"].get<std::string>(); }
    catch(const std::exception &e) {
        if(fs::exists(main + "/cores/registry.json")) { std::fprintf(stderr, "ERROR - core registry: %s\n", e.what()); return 64; }
        reg_doc = osacore::load_registry("/nonexistent");
    }
    std::vector<std::string> names = a.all ? osacore::core_names(reg_doc) : std::vector<std::string>{a.core};
    std::vector<std::tuple<std::string, std::string, bool>> cores;
    for(auto &n : names) {
        if(!reg_doc["cores"].contains(n)) {
            std::string all;
            for(auto &c : osacore::core_names(reg_doc)) all += (all.empty() ? "" : ", ") + c;
            std::fprintf(stderr, "ERROR - unknown core '%s' (cores: %s)\n", n.c_str(), all.c_str());
            return 64;
        }
        bool prod = n == prod_name;
        cores.emplace_back(n, prod ? main : main + "/cores/" + n, prod);
    }
    auto procs = processes(repo);
    std::vector<Row> rows;
    bool invalid = false;
    std::map<std::string, std::string> restart;
    std::vector<Pending> pending;
    for(auto &[name, root, production] : cores) {
        std::string core_key = production ? "" : name;
        std::vector<Proc> cprocs;
        for(auto &p : procs) {
            bool engine = p.kind.rfind("engine_", 0) == 0;
            if(p.core == core_key || (production && p.core == prod_name) || (production && engine && (p.core.empty() || p.core == "main")))
                cprocs.push_back(p);
        }
        auto files = watched_files(root, main, name, production);
        if(!a.file.empty() || !a.key.empty()) {
            std::string path;
            if(!a.file.empty()) path = absp(a.file);
            else {
                for(auto &f : files) if(f.first == "trade_settings") { path = f.second; break; }
                if(path.empty()) path = root + "/trading/trade_settings_paper.json";
            }
            std::string src = source_of(path, root, main, name);
            if(src.empty()) {
                rows.push_back({name, "file", base_name(path), "(not a settings file this tool knows)", "-", FULL, "unknown file: treated as a full restart"});
                restart[name] = FULL;
                continue;
            }
            J values = read_values(path), nv = values;
            std::map<std::string, std::pair<J, J>> changes;
            if(!a.key.empty()) {
                nv[a.key] = parse_value(a.value);
                changes = diff(values, nv);
                if(changes.empty()) changes[a.key] = {values.contains(a.key) ? values[a.key] : J("(default)"), nv[a.key]};
            } else {
                J last;
                if(last_loaded(root, path, last)) changes = diff(last.value("values", J::object()), values);
            }
            auto errors = validate(src, path, nv, main, name, repo);
            auto unknown = unknown_keys(src, nv);
            for(auto &[k, ab] : changes) {
                std::vector<std::string> mine;
                for(auto &e : errors) if(e.find(k) != std::string::npos) mine.push_back(e);
                if(mine.empty()) mine = errors;
                auto [eff, why] = effect_of(src, k, name);
                auto who = readers(src, cprocs, core_key);
                std::string state;
                if(!errors.empty()) { state = "INVALID: "; for(size_t i = 0; i < mine.size(); i++) state += (i ? "; " : "") + mine[i]; }
                else state = unknown.count(k) ? "WARN: unknown key, the trader ignores it" : "valid";
                if(!who.empty() && eff == HOT) {
                    std::string w;
                    for(auto &p : who) w += (w.empty() ? "" : ", ") + p.kind + " " + std::to_string(p.pid);
                    why += " (" + w + ")";
                }
                rows.push_back({name, src, k, short_text(ab.first, 30) + " -> " + short_text(ab.second, 30), state, eff, why});
                if(!errors.empty()) invalid = true;
                else if(eff != HOT) restart[name] = worse(restart.count(name) ? restart[name] : HOT, eff);
            }
            continue;
        }
        // pending edits: each file vs what the running processes last loaded
        for(auto &[src, path] : files) {
            if(src == "engine_params") { if(engine_pending(main, name, production, path, rows)) invalid = true; continue; }
            J last;
            if(!last_loaded(root, path, last)) continue;
            Sha sha = file_sha(path);
            if(same_sha(sha, last)) continue;
            J values = read_values(path);
            auto changes = diff(last.value("values", J::object()), values);
            if(changes.empty()) continue;       // the other hash kind on a file whose values are the same: nothing pending
            auto errors = validate(src, path, values, main, name, repo);
            for(auto &[k, ab] : changes) {
                auto [eff, why] = effect_of(src, k, name);
                std::string state = "valid";
                if(!errors.empty()) { state = "INVALID: "; for(size_t i = 0; i < errors.size(); i++) state += (i ? "; " : "") + errors[i]; }
                rows.push_back({name, src, k, short_text(ab.first, 30) + " -> " + short_text(ab.second, 30), state, eff,
                                "pending since " + fmt_local(mtime_of(path), "%H:%M:%S") + ": " + why});
                if(!errors.empty()) invalid = true;
                else if(eff != HOT) restart[name] = worse(restart.count(name) ? restart[name] : HOT, eff);
            }
            if(errors.empty()) pending.push_back({root, path, src, sha});
        }
        // code: long-running processes of this core running a binary replaced since they started
        if(!a.no_code)
            for(auto &s : stale(cprocs)) {
                rows.push_back({name, "code", s.p.kind, "binary -> rebuilt", "-", s.effect,
                                "pid " + std::to_string(s.p.pid) + " started " + fmt_local(s.p.start, "%m/%d %H:%M") + " holds old code: " +
                                    native_exe(s.p) + " (" + s.why + "; fix: " + s.fix + ")"});
                restart[name] = worse(restart.count(name) ? restart[name] : HOT, s.effect);
            }
    }
    const int widths[6] = {14, 22, 28, 34, 10, 12};
    const char *head[6] = {"core", "source", "key", "change", "valid", "effect"};
    std::string line;
    auto cell = [](const std::string &v, int w) { std::string s = v.substr(0, (size_t)w); s.resize((size_t)w, ' '); return s; };
    for(int i = 0; i < 6; i++) line += cell(head[i], widths[i]) + "  ";
    std::printf("%swho / when\n", line.c_str());
    for(auto &r : rows) {
        std::string cols[6] = {r.core, r.src, r.key, r.change, r.valid.substr(0, r.valid.find(':')), r.effect};
        line.clear();
        for(int i = 0; i < 6; i++) line += cell(cols[i], widths[i]) + "  ";
        std::printf("%s%s\n", line.c_str(), r.who.c_str());
        if(r.valid.rfind("INVALID", 0) == 0 || r.valid.rfind("WARN", 0) == 0) std::printf("    %s\n", r.valid.c_str());
    }
    if(rows.empty()) std::printf("(no pending settings change and no process holding old code)\n");
    if(invalid) std::printf("INVALID value(s): the running processes keep the last good configuration until the file is fixed\n");
    int unconfirmed = 0;
    if(a.confirm && !invalid) {
        if(pending.empty()) std::printf("--confirm: no pending edit to confirm (every file is what the processes last loaded)\n");
        for(auto &p : pending) if(!confirm_load(p.root, p.path, p.sha, a.timeout)) unconfirmed++;
    }
    std::string worst = HOT;
    for(auto &r : restart) worst = worse(worst, r.second);
    if(worst == FULL) { std::printf("RESTART NEEDED: full\n"); return invalid ? 1 : 3; }
    std::vector<std::string> core_names;
    for(auto &r : restart) if(r.second == CORE) core_names.push_back(r.first);
    if(!core_names.empty()) {
        std::string cmds, list;
        for(auto &n : core_names) { cmds += (cmds.empty() ? "" : " ; ") + std::string("osa_core.sh managers restart ") + n; list += (list.empty() ? "" : ",") + n; }
        std::printf("  run: %s\n", cmds.c_str());
        std::printf("RESTART NEEDED: core %s\n", list.c_str());
        return invalid ? 1 : 2;
    }
    std::printf("RESTART NEEDED: none\n");
    return invalid ? 1 : (unconfirmed ? 4 : 0);
}

void print_table() {
    std::printf("Parameter sources (hot = picked up without a restart):\n");
    for(auto &s : sources()) {
        std::printf("  %-26s %s\n      read by: %s\n      takes effect: %s\n      before 11/03: %s\n", s.name.c_str(), s.title.c_str(),
                    s.readers.c_str(), s.when.c_str(), s.before.c_str());
        for(auto &[k, r] : s.restart) {
            std::string e = r.effect;
            std::transform(e.begin(), e.end(), e.begin(), ::toupper);
            std::printf("      %s -> %s: %s\n", k.c_str(), e.c_str(), r.why.c_str());
        }
    }
    std::printf("\nProcesses:\n");
    for(auto &p : proc_kinds())
        std::printf("  %-19s %-13s %s - new code: %s\n", p.kind.c_str(), p.long_running ? "long-running" : "per run", p.what.c_str(), p.how.c_str());
    std::printf("\nCode files of a per-core hot update (first match; anything else is shared):\n");
    for(auto &e : code_table()) std::printf("  %-50s %-10s %s\n", e.pattern.c_str(), e.cls, e.why.empty() ? e.core.c_str() : e.why.c_str());
}

int usage(int rc) {
    std::fprintf(rc ? stderr : stdout,
                 "usage: osa_param_check check --core NAME | --all [--file F] [--key K --value V] [--confirm [--timeout S]] [--no-code]\n"
                 "                             [--data DIR] [--repo DIR]\n"
                 "       osa_param_check table | classify --core NAME [FILE...] | stale [--repo DIR] [--format text|hc]\n");
    return rc;
}
}  // namespace

int main(int argc, char **argv) {
    std::vector<std::string> args(argv + 1, argv + argc);
    if(args.empty() || args[0] == "-h" || args[0] == "--help") return usage(args.empty() ? 64 : 0);
    std::string cmd = args[0];
    auto val = [&](size_t &i) -> std::string {
        if(i + 1 >= args.size()) throw std::invalid_argument(args[i] + " needs a value");
        return args[++i];
    };
    try {
        if(cmd == "check") {
            CheckArgs a;
            for(size_t i = 1; i < args.size(); i++) {
                const std::string &x = args[i];
                if(x == "--core") a.core = val(i);
                else if(x == "--all") a.all = true;
                else if(x == "--file") a.file = val(i);
                else if(x == "--key") a.key = val(i);
                else if(x == "--value") { a.value = val(i); a.have_value = true; }
                else if(x == "--confirm") a.confirm = true;
                else if(x == "--timeout") a.timeout = std::stod(val(i));
                else if(x == "--no-code") a.no_code = true;
                else if(x == "--data") a.data = val(i);
                else if(x == "--repo") a.repo = val(i);
                else { std::fprintf(stderr, "ERROR - unknown argument %s\n", x.c_str()); return usage(64); }
            }
            if(a.all == !a.core.empty()) { std::fprintf(stderr, "ERROR - one of --core NAME / --all\n"); return usage(64); }
            if(!a.key.empty() && !a.have_value) { std::printf("ERROR - --key needs --value\n"); return 64; }
            return check(a);
        }
        if(cmd == "table") { print_table(); return 0; }
        if(cmd == "classify") {
            std::string core;
            std::vector<std::string> files;
            for(size_t i = 1; i < args.size(); i++) {
                if(args[i] == "--core") core = val(i);
                else files.push_back(args[i]);
            }
            if(core.empty()) { std::fprintf(stderr, "ERROR - classify needs --core NAME\n"); return usage(64); }
            if(files.empty()) { std::string l; while(std::getline(std::cin, l)) if(!otr::strip(l).empty()) files.push_back(otr::strip(l)); }
            int worst = 0;
            for(auto &f : files) {
                if(otr::strip(f).empty()) continue;
                auto [cls, why] = classify_file(f, core);
                std::printf("%-10s %s  (%s)\n", cls.c_str(), f.c_str(), why.c_str());
                worst = std::max(worst, cls == SHARED ? 2 : cls == CORE_ONLY ? 1 : 0);
            }
            const char *names[3] = {INERT, CORE_ONLY, SHARED};
            std::printf("RESULT %s\n", names[worst]);
            return worst == 2 ? 3 : 0;
        }
        if(cmd == "stale") {
            std::string repo = default_repo(), format = "text";
            for(size_t i = 1; i < args.size(); i++) {
                if(args[i] == "--repo") repo = val(i);
                else if(args[i] == "--format") format = val(i);
                else { std::fprintf(stderr, "ERROR - unknown argument %s\n", args[i].c_str()); return usage(64); }
            }
            if(format != "text" && format != "hc") return usage(64);
            auto rows = stale(processes(repo));
            std::map<std::string, std::vector<Stale>> by_core;
            for(auto &r : rows) by_core[r.p.core.empty() ? "public" : r.p.core].push_back(r);
            for(auto &[core, items] : by_core) {
                bool all_core = std::all_of(items.begin(), items.end(), [](const Stale &s) { return s.effect == CORE; });
                std::string fix = all_core ? "osa_core.sh managers restart " + core : "osa_update.sh stop / start (full)";
                std::string what;
                for(auto &s : items) what += (what.empty() ? "" : ", ") + s.p.kind + " " + std::to_string(s.p.pid);
                if(format == "hc") std::printf("%s\t%zu\t%s\t%s\n", core.c_str(), items.size(), what.c_str(), fix.c_str());
                else std::printf("core %s: %zu process(es) hold old code (%s): %s\n", core.c_str(), items.size(), what.c_str(), fix.c_str());
            }
            return rows.empty() ? 0 : 1;
        }
    } catch(const std::exception &e) {
        std::fprintf(stderr, "ERROR - %s\n", e.what());
        return 64;
    }
    return usage(64);
}
