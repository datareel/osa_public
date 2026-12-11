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

// cores.h: the SIP core registry in C++ for osa_prod: which cores exist, which one is production, where each one's
// data lives, the environment that selects a core, the live / paper gates, promotion.
//
// The production twin of osa_public's python/osa_sip/osa_sip/cores/registry.py (the Python file stays the
// development version; `osa_core list|show|env|devcores|webinfo|keygate` print what it prints, checked by
// automate/tests/run_osa_core_tests.sh). The files are the same:
//
//   $OSA_DATA/cores/registry.json      {"version": 1, "production": "public", "cores": {"public": {...}, ...}}
//   $OSA_DATA/cores/<name>/core.json   the core's manifest (manifest_defaults() below)
//
// No registry file = one core, 'public', production, on the main $OSA_DATA. The registry's "production" alone
// decides the role. In osa_prod every core runs on the C++ managers and trader: a core that is not production is a
// production CANDIDATE (the owner 2026-11-18: "they want be dev cores they will be prod candidates"); the files still
// say role "dev" (the word the Python side and the website read), the C++ side calls it a candidate.
//
// Differences from the Python file, on purpose:
//   - API names are the trader's broker registry (osa_trader/broker_apis.h: webull, alpaca, ibkr, tradier, schwab,
//     tradestation, public, etrade), a superset of the Python list
//   - the broker credential pattern adds TRADESTATION_ and ETRADE_
//   - `env` for a candidate unsets the broker variables but keeps the Alpaca MARKET DATA pair (as broker_env does;
//     the Python `env` unsets it too) and unsets the other cores' Alpaca paper pairs (a core without its own
//     accounts gets none, a core with its own keeps only its own)
//   - promote checks no "C++ run matches the Python run": every osa_prod core already runs the C++ code

#ifndef OSA_CORES_H
#define OSA_CORES_H

#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <map>
#include <regex>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

#include "broker_apis.h"
#include "ledger.h"
#include "plain_keys.h"
#include "reg_py.h"

extern char **environ;

namespace osacore {

namespace fs = std::filesystem;
using J = reg::J;

struct CoreError : std::runtime_error {
    using std::runtime_error::runtime_error;
};

inline const char *PUBLIC = "public";
inline const char *REGISTRY_FILE = "registry.json";
inline const char *MANIFEST_FILE = "core.json";
inline const char *CORES_DIR = "cores";
inline const std::vector<std::string> RESERVED = {"cores", "all", "none", "main"};
inline const std::vector<std::string> ROLES = {"production", "dev"};
inline const std::vector<std::string> RUN_MODES = {"live", "paper", "virtual", "replay"};
inline const std::vector<std::string> DATA_MODES = {"shadow", "independent"};
inline const std::vector<std::string> STAGES = {"screener", "indicators", "sip_score", "daytrade", "lists",
                                                "intraday", "regression", "trading", "risk"};
inline const std::vector<std::string> LIST_KEYS = {"daytrade_top", "short_top"};
inline const std::vector<std::string> AGENT_BACKENDS = {"claude_code", "api", "command"};
inline const std::vector<std::string> AGENT_KEYS = {"enabled", "backend", "model", "deadlines", "max_age_min",
                                                    "timeout_sec", "max_turns", "auth", "windows", "own_trades", "live_ok",
                                                    "command", "reply", "key_env", "key_file", "every_min",
                                                    "max_cost_usd_per_day", "kill_if_net_negative_days", "price_usd_per_mtok", "self_tune"};
inline const std::vector<std::string> AGENT_REPLIES = {"file", "stdout"};
inline const std::vector<std::string> AGENT_AUTHS = {"api_key", "cli"};
inline const std::vector<std::string> MARKET_DATA_ENV = {"APCA_API_KEY_ID", "APCA_API_SECRET_KEY"};

inline bool has(const std::vector<std::string> &v, const std::string &s) {
    return std::find(v.begin(), v.end(), s) != v.end();
}
inline std::string join(const std::vector<std::string> &v, const std::string &sep) {
    std::string o;
    for(size_t i = 0; i < v.size(); i++) o += (i ? sep : "") + v[i];
    return o;
}

inline std::vector<std::string> api_names() {
    std::vector<std::string> out;
    for(const auto &a : otr::broker::apis()) out.push_back(a.name);
    return out;
}

inline bool broker_env_name(const std::string &k) {
    static const std::regex re("^(WEBULL|ALPACA|APCA|IBKR|SCHWAB|TRADIER|TRADESTATION|ETRADE)_|^OSA_WEBULL_LIVE$");
    return std::regex_search(k, re);
}
inline bool core_paper_env_name(const std::string &k) {
    static const std::regex re("^OSA_CORE_[A-Z0-9_]+_ALPACA_PAPER_(KEY_ID|SECRET)$");
    return std::regex_match(k, re);
}

// ------------------------------------------------------------------ json as Python's json.dumps writes it
// indent < 0: one line with ', ' and ': ' (json.dumps default); else indent spaces a level
inline void pydump(std::string &o, const J &v, int indent, bool sort_keys, int level = 0) {
    auto nl = [&](int lv) {
        if(indent < 0) return;
        o += '\n';
        o.append(size_t(lv * indent), ' ');
    };
    const char *item_sep = indent < 0 ? ", " : ",";
    if(v.is_array()) {
        if(v.empty()) { o += "[]"; return; }
        o += '[';
        bool first = true;
        for(const auto &x : v) {
            if(!first) o += item_sep;
            first = false;
            nl(level + 1);
            pydump(o, x, indent, sort_keys, level + 1);
        }
        nl(level);
        o += ']';
        return;
    }
    if(v.is_object()) {
        if(v.empty()) { o += "{}"; return; }
        std::vector<std::pair<std::string, const J *>> items;
        for(auto it = v.begin(); it != v.end(); ++it) items.emplace_back(it.key(), &it.value());
        if(sort_keys) std::stable_sort(items.begin(), items.end(),
                                       [](const auto &a, const auto &b) { return a.first < b.first; });
        o += '{';
        bool first = true;
        for(const auto &kv : items) {
            if(!first) o += item_sep;
            first = false;
            nl(level + 1);
            reg::dump_string(o, kv.first);
            o += ": ";
            pydump(o, *kv.second, indent, sort_keys, level + 1);
        }
        nl(level);
        o += '}';
        return;
    }
    reg::dump_value(o, v, level, sort_keys);      // scalars
}
inline std::string pydumps(const J &v, int indent = -1, bool sort_keys = false) {
    std::string o;
    pydump(o, v, indent, sort_keys);
    return o;
}
// Python's repr of a str (the {!r} in the error messages)
inline std::string pyrepr(const J &v) {
    if(v.is_null()) return "None";
    if(v.is_boolean()) return v.get<bool>() ? "True" : "False";
    if(!v.is_string()) return pydumps(v);
    const std::string &s = v.get_ref<const std::string &>();
    bool sq = s.find('\'') != std::string::npos && s.find('"') == std::string::npos;
    std::string o(1, sq ? '"' : '\'');
    for(char c : s) {
        if(c == '\\') o += "\\\\";
        else if(c == '\n') o += "\\n";
        else if(c == '\t') o += "\\t";
        else if(c == '\r') o += "\\r";
        else if(c == '\'' && !sq) o += "\\'";
        else o += c;
    }
    o += sq ? '"' : '\'';
    return o;
}

// ------------------------------------------------------------------ files
inline std::string env_get(const char *k) {
    const char *v = std::getenv(k);
    return v ? v : "";
}
inline std::string expand_user(const std::string &p) {
    if(p.empty() || p[0] != '~') return p;
    if(p.size() > 1 && p[1] != '/') return p;
    return env_get("HOME") + p.substr(1);
}
// os.path.abspath: absolute, normalised, no symlinks resolved, no trailing slash
inline std::string abspath(const std::string &p) {
    fs::path a = fs::path(p).is_absolute() ? fs::path(p) : fs::current_path() / p;
    std::string s = a.lexically_normal().string();
    while(s.size() > 1 && s.back() == '/') s.pop_back();
    return s;
}
inline std::string join_path(const std::string &a, const std::string &b) { return b.empty() ? a + "/" : a + "/" + b; }

inline bool read_json_file(const std::string &path, J &out) {
    std::ifstream f(path);
    if(!f) throw CoreError("cannot read " + path);
    std::stringstream ss;
    ss << f.rdbuf();
    if(!reg::loads(ss.str(), out)) throw CoreError("cannot read " + path + ": not valid JSON");
    return true;
}

inline void atomic_write(const std::string &path, const std::string &text) {
    std::string dir = fs::path(path).parent_path().string();
    std::string tmpl = dir + "/." + fs::path(path).filename().string() + ".XXXXXX";
    std::vector<char> buf(tmpl.begin(), tmpl.end());
    buf.push_back(0);
    int fd = mkstemp(buf.data());
    if(fd < 0) throw CoreError("cannot write " + path);
    std::string tmp(buf.data());
    size_t done = 0;
    while(done < text.size()) {
        ssize_t n = ::write(fd, text.data() + done, text.size() - done);
        if(n <= 0) { ::close(fd); ::unlink(tmp.c_str()); throw CoreError("cannot write " + path); }
        done += size_t(n);
    }
    ::fchmod(fd, 0644 & ~[] { mode_t m = umask(0); umask(m); return m; }());
    ::close(fd);
    if(::rename(tmp.c_str(), path.c_str()) != 0) { ::unlink(tmp.c_str()); throw CoreError("cannot write " + path); }
}

// ------------------------------------------------------------------ registry
inline std::string main_data_dir() {
    std::string v = env_get("OSA_CORE_MAIN_DATA");
    if(v.empty()) v = env_get("OSA_DATA");
    if(v.empty()) v = env_get("OSAdata");
    if(v.empty()) v = "~/osa_data";
    return abspath(expand_user(v));
}
inline std::string cores_dir(const std::string &main) { return join_path(main, CORES_DIR); }
inline std::string registry_path(const std::string &main) { return join_path(cores_dir(main), REGISTRY_FILE); }
inline std::string manifest_path(const std::string &main, const std::string &name) {
    return join_path(join_path(cores_dir(main), name), MANIFEST_FILE);
}

inline const std::string &check_name(const std::string &name) {
    static const std::regex re("^[a-z][a-z0-9_-]{0,31}$");
    if(!std::regex_match(name, re) || has(RESERVED, name))
        throw CoreError("bad core name " + pyrepr(J(name)) + ": lower case letters, digits, - and _, starting with a "
                        "letter, at most 32 (not " + join(RESERVED, ", ") + ")");
    return name;
}

inline J default_registry() {
    J r = J::object();
    r["version"] = 1;
    r["production"] = PUBLIC;
    r["cores"] = J::object();
    r["cores"][PUBLIC] = J{{"owner", ""}, {"node", ""}};
    return r;
}

inline J load_registry(const std::string &main) {
    std::string path = registry_path(main);
    if(!fs::exists(path)) return default_registry();
    J data;
    read_json_file(path, data);
    if(!data.is_object() || !data.contains("cores") || !data["cores"].is_object() || data["cores"].empty())
        throw CoreError(path + ": needs a \"cores\" object with at least one core");
    for(auto it = data["cores"].begin(); it != data["cores"].end(); ++it) {
        check_name(it.key());
        if(!it.value().is_object()) throw CoreError(path + ": core " + it.key() + " must be an object");
    }
    J prod = data.contains("production") ? data["production"] : J();
    if(!prod.is_string() || !data["cores"].contains(prod.get<std::string>()))
        throw CoreError(path + ": production core " + pyrepr(prod) + " is not in its cores");
    return data;
}

inline std::vector<std::string> core_names(const J &reg) {
    std::vector<std::string> out;
    for(auto it = reg["cores"].begin(); it != reg["cores"].end(); ++it) out.push_back(it.key());
    std::sort(out.begin(), out.end());
    return out;
}

inline void save_registry(const std::string &main, const J &data) {
    fs::create_directories(cores_dir(main));
    atomic_write(registry_path(main), pydumps(data, 2, true) + "\n");
}

// ------------------------------------------------------------------ manifests
inline J manifest_defaults() {
    J m = J::object();
    m["name"] = "";
    m["owner"] = "";
    m["base"] = PUBLIC;
    m["version"] = 1;
    m["role"] = "dev";
    m["run_mode"] = "virtual";
    m["data_mode"] = "shadow";
    m["node"] = "";
    m["broker_profiles"] = J::array({"webull"});
    m["sip_settings"] = J::array();
    m["lists"] = J::object();
    m["weights"] = J::object();
    m["keys"] = J::array();
    m["runner"] = "";
    m["stages"] = J::object();
    m["hotstart"] = J{{"enabled", true}, {"direct", true}};
    m["broker_accounts"] = J::object();
    m["paper_api"] = "";
    m["live_api"] = "";
    m["web"] = J::object();
    m["agent"] = J::object();
    return m;
}

inline std::string sval(const J &m, const char *k) {
    return m.contains(k) && m[k].is_string() ? m[k].get<std::string>() : "";
}
// Python truth of a JSON value (bool / number / string / container)
inline bool truthy(const J &v) { return reg::truthy(v); }

// Raise CoreError on a manifest the scripts can't trust; return the warnings
inline std::vector<std::string> check_manifest(const J &m, bool production, std::string where = "") {
    if(where.empty()) where = m.contains("name") && m["name"].is_string() ? m["name"].get<std::string>() : "?";
    const J defaults = manifest_defaults();
    std::vector<std::string> unknown;
    for(auto it = m.begin(); it != m.end(); ++it) if(!defaults.contains(it.key())) unknown.push_back(it.key());
    std::sort(unknown.begin(), unknown.end());
    if(!unknown.empty()) throw CoreError(where + ": unknown manifest keys: " + join(unknown, ", "));
    const std::vector<std::string> apis = api_names();
    auto in = [](const J &v, const std::vector<std::string> &opts) { return v.is_string() && has(opts, v.get<std::string>()); };
    if(!in(m["run_mode"], RUN_MODES))
        throw CoreError(where + ": run_mode " + pyrepr(m["run_mode"]) + " is not one of " + join(RUN_MODES, ", "));
    std::string run_mode = m["run_mode"].get<std::string>();
    if(run_mode == "live" && !production)
        throw CoreError(where + ": a dev core cannot ask for live (only the production core trades live)");
    if(!in(m["data_mode"], DATA_MODES))
        throw CoreError(where + ": data_mode " + pyrepr(m["data_mode"]) + " is not one of " + join(DATA_MODES, ", "));
    if(!in(m["role"], ROLES))
        throw CoreError(where + ": role " + pyrepr(m["role"]) + " is not one of " + join(ROLES, ", "));
    const J &ss = m["sip_settings"];
    bool ss_ok = ss.is_array();
    if(ss_ok) for(const auto &a : ss) if(!a.is_string()) ss_ok = false;
    if(!ss_ok) throw CoreError(where + ": sip_settings must be a list of analyzer options (strings)");
    for(const auto &a : ss) {
        std::string s = a.get<std::string>();
        if(s == "--core" || s.rfind("--core=", 0) == 0 || s == "--data-dir" || s.rfind("--data-dir=", 0) == 0)
            throw CoreError(where + ": sip_settings cannot set --core or --data-dir");
    }
    bool bp_ok = m["broker_profiles"].is_array();
    if(bp_ok) for(const auto &b : m["broker_profiles"]) if(!in(b, apis)) bp_ok = false;
    if(!bp_ok) throw CoreError(where + ": broker_profiles must be a list of " + join(apis, ", "));
    const J &lists = m["lists"];
    bool l_ok = lists.is_object();
    if(l_ok) for(auto it = lists.begin(); it != lists.end(); ++it) {
        const J &v = it.value();
        if(!has(LIST_KEYS, it.key()) || !v.is_number_integer() || v.get<int64_t>() < 1 || v.get<int64_t>() > 50) l_ok = false;
    }
    if(!l_ok) throw CoreError(where + ": lists takes " + join(LIST_KEYS, ", ") + " as whole numbers 1-50");
    const J &web = m["web"];
    bool w_ok = web.is_object();
    if(w_ok) for(auto it = web.begin(); it != web.end(); ++it) if(it.key() != "upload" || !it.value().is_boolean()) w_ok = false;
    if(!w_ok) throw CoreError(where + ": web takes {\"upload\": true|false}");
    for(const char *key : {"weights", "stages", "hotstart"})
        if(!m[key].is_object()) throw CoreError(where + ": " + key + " must be an object");
    const J &accounts = m["broker_accounts"];
    bool a_ok = accounts.is_object();
    if(a_ok) for(auto it = accounts.begin(); it != accounts.end(); ++it) if(!has(apis, it.key())) a_ok = false;
    if(!a_ok) throw CoreError(where + ": broker_accounts takes " + join(apis, ", "));
    static const std::regex var_re("^[A-Z][A-Z0-9_]*$");
    for(auto it = accounts.begin(); it != accounts.end(); ++it) {
        const J &acct = it.value();
        bool ok = acct.is_object();
        if(ok) {
            J id = acct.contains("account_id") ? acct["account_id"] : J();
            std::string ids = id.is_string() ? id.get<std::string>() : (id.is_null() || (id.is_boolean() && !id.get<bool>()) ? "" : reg::py_str(id));
            if(reg::strip(ids).empty()) ok = false;
            for(auto k = acct.begin(); k != acct.end(); ++k) if(k.key() != "account_id" && k.key() != "env") ok = false;
            if(acct.contains("env")) {
                if(!acct["env"].is_object()) ok = false;
                else for(auto e = acct["env"].begin(); e != acct["env"].end(); ++e)
                    if(!broker_env_name(e.key()) || !e.value().is_string() || !std::regex_search(e.value().get<std::string>(), var_re)) ok = false;
            }
        }
        if(!ok) throw CoreError(where + ": broker_accounts." + it.key() + " needs an account_id and optionally env "
                                "{STANDARD_NAME: CORE_VARIABLE}");
    }
    const J &agent = m["agent"];
    bool g_ok = agent.is_object();
    if(g_ok) {
        for(auto it = agent.begin(); it != agent.end(); ++it) if(!has(AGENT_KEYS, it.key())) g_ok = false;
        if(agent.contains("backend") && !in(agent["backend"], AGENT_BACKENDS)) g_ok = false;
        if(agent.contains("model") && !agent["model"].is_string()) g_ok = false;
        if(agent.contains("deadlines") && !agent["deadlines"].is_object()) g_ok = false;
        if(agent.contains("enabled") && !agent["enabled"].is_boolean()) g_ok = false;
        if(agent.contains("auth") && !in(agent["auth"], AGENT_AUTHS)) g_ok = false;
        if(agent.contains("windows") && !agent["windows"].is_array()) g_ok = false;
        for(const char *b : {"own_trades", "live_ok", "self_tune"}) if(agent.contains(b) && !agent[b].is_boolean()) g_ok = false;
        if(agent.contains("reply") && !in(agent["reply"], AGENT_REPLIES)) g_ok = false;
        if(agent.contains("command")) {
            if(!agent["command"].is_array()) g_ok = false;
            else for(const auto &a : agent["command"]) if(!a.is_string()) g_ok = false;
        }
        for(const char *k : {"key_env", "key_file"}) if(agent.contains(k) && !agent[k].is_string()) g_ok = false;
        if(agent.contains("every_min") && (!agent["every_min"].is_number() || agent["every_min"].is_boolean() ||
                                           agent["every_min"].get<double>() < 1)) g_ok = false;
        if(agent.contains("backend") && agent["backend"] == J("command") &&
           (!agent.contains("command") || !agent["command"].is_array() || agent["command"].empty())) g_ok = false;
    }
    if(!g_ok) throw CoreError(where + ": agent takes " + join(AGENT_KEYS, ", ") + " (backend " + join(AGENT_BACKENDS, " or ") + ")");
    bool agent_on = agent.contains("enabled") && truthy(agent["enabled"]);
    bool live_ok = agent.is_object() && agent.contains("live_ok") && agent["live_ok"].is_boolean() && agent["live_ok"].get<bool>();
    if(agent_on && production && run_mode == "live" && !live_ok)
        throw CoreError(where + ": an agent core does not trade live unless its agent.live_ok is true (promote it after its "
                        "virtual results)");
    for(const char *key : {"paper_api", "live_api"}) {
        const J &v = m[key];
        if(truthy(v) && !in(v, apis))
            throw CoreError(where + ": " + key + " must be one of " + join(apis, ", ") + " (or empty: the trading profile's api)");
    }
    if(truthy(m["live_api"]) && !production)
        throw CoreError(where + ": live_api is the production core's only (a dev core is never live)");
    std::string paper_api = sval(m, "paper_api");
    if(!paper_api.empty() && !production && run_mode == "paper" && !accounts.contains(paper_api))
        throw CoreError(where + ": paper_api " + paper_api + " needs the core's own " + paper_api + " account in broker_accounts");
    if(run_mode == "paper" && !production && accounts.empty())
        throw CoreError(where + ": run_mode paper needs the core's own broker_accounts (the paper account belongs to "
                        "the production core)");
    std::vector<std::string> stray;
    for(auto it = m["stages"].begin(); it != m["stages"].end(); ++it) if(!has(STAGES, it.key())) stray.push_back(it.key());
    std::sort(stray.begin(), stray.end());
    if(!stray.empty()) throw CoreError(where + ": unknown stages: " + join(stray, ", ") + " (stages: " + join(STAGES, ", ") + ")");
    std::vector<std::string> warnings;
    std::string want = production ? "production" : "dev";
    if(m["role"].get<std::string>() != want)
        warnings.push_back("manifest role " + m["role"].get<std::string>() + " differs from the registry (" + want +
                           "): the registry decides");
    return warnings;
}

// The core's manifest: the defaults (production: role production, run_mode paper, data_mode independent) with the
// file laid over them, in the defaults' key order plus nothing else (check_manifest refuses unknown keys)
inline J load_manifest(const std::string &main, const std::string &name, bool production,
                       std::vector<std::string> *warnings = nullptr) {
    J m = manifest_defaults();
    if(production) {
        m["role"] = "production";
        m["run_mode"] = "paper";
        m["data_mode"] = "independent";
    }
    m["name"] = name;
    std::string path = manifest_path(main, name);
    if(fs::exists(path)) {
        J data;
        read_json_file(path, data);
        if(!data.is_object()) throw CoreError(path + " must hold a JSON object");
        if(data.contains("name") && data["name"] != J(name))
            throw CoreError(path + ": name " + pyrepr(data["name"]) + " is not the folder's " + pyrepr(J(name)));
        for(auto it = data.begin(); it != data.end(); ++it) m[it.key()] = it.value();
    }
    auto w = check_manifest(m, production, path);
    if(warnings) *warnings = w;
    return m;
}

// ------------------------------------------------------------------ resolved cores
struct Core {
    std::string name, root, main;
    J manifest;
    bool production = false;
    std::vector<std::string> warnings;
    std::map<std::pair<std::string, std::string>, std::string> production_accounts;   // (api, mode) -> id
    bool production_accounts_set = false;

    std::string role() const { return production ? "production" : "dev"; }
    // what osa_prod calls a core that is not production
    std::string kind() const { return production ? "production" : "candidate"; }
    std::string run_mode() const { return sval(manifest, "run_mode"); }
    std::string data_mode() const { return sval(manifest, "data_mode"); }
    bool on_main_root() const {
        std::error_code e1, e2;
        auto a = fs::weakly_canonical(root, e1), b = fs::weakly_canonical(main, e2);
        return a == b;
    }
    J record() const {
        J r = J::object();
        r["name"] = name;
        r["role"] = role();
        r["root"] = root;
        r["main"] = main;
        r["manifest"] = manifest;
        r["warnings"] = J::array();
        for(const auto &w : warnings) r["warnings"].push_back(w);
        return r;
    }
};

// --core NAME, else OSA_CORE, else '' (the production core)
inline std::string requested_name(const std::string &name) {
    std::string n = reg::strip(name.empty() ? env_get("OSA_CORE") : name);
    return n;
}

inline Core resolve(const std::string &name_in = "") {
    Core c;
    c.main = main_data_dir();
    J reg = load_registry(c.main);
    std::string name = requested_name(name_in);
    if(name.empty()) name = reg["production"].get<std::string>();
    check_name(name);
    if(!reg["cores"].contains(name))
        throw CoreError("unknown core " + pyrepr(J(name)) + " (cores: " + join(core_names(reg), ", ") + ")");
    c.name = name;
    c.production = name == reg["production"].get<std::string>();
    c.root = c.production ? c.main : join_path(cores_dir(c.main), name);
    c.manifest = load_manifest(c.main, name, c.production, &c.warnings);
    return c;
}

// 'production', 'own' (run_mode paper with its own broker accounts) or 'none'
inline std::string broker_access(const Core &c) {
    if(c.production) return "production";
    if(c.run_mode() == "paper" && !c.manifest["broker_accounts"].empty()) return "own";
    return "none";
}

// NEWS-TRADER -> NEWS_TRADER
inline std::string core_env_name(const std::string &name) {
    std::string o;
    for(char ch : name) o += std::isalnum((unsigned char)ch) ? char(std::toupper((unsigned char)ch)) : '_';
    return o;
}

// standard credential name -> the core's own variable for one of its broker accounts ({} = production's app keys)
inline std::map<std::string, std::string> account_env(const Core &c, const std::string &api, const J &acct) {
    std::map<std::string, std::string> m;
    if(acct.is_object() && acct.contains("env") && acct["env"].is_object())
        for(auto it = acct["env"].begin(); it != acct["env"].end(); ++it) m[it.key()] = it.value().get<std::string>();
    if(m.empty() && api == "alpaca") {
        std::string n = core_env_name(c.name);
        m["ALPACA_PAPER_KEY_ID"] = "OSA_CORE_" + n + "_ALPACA_PAPER_KEY_ID";
        m["ALPACA_PAPER_SECRET"] = "OSA_CORE_" + n + "_ALPACA_PAPER_SECRET";
    }
    return m;
}

inline std::vector<std::string> environ_names() {
    std::vector<std::string> out;
    for(char **e = environ; e && *e; ++e) {
        std::string s(*e);
        size_t eq = s.find('=');
        if(eq != std::string::npos) out.push_back(s.substr(0, eq));
    }
    std::sort(out.begin(), out.end());
    return out;
}

// The names `osa_core env` unsets for a candidate (names only, never values)
inline std::vector<std::string> scrub_names(const Core &c) {
    std::vector<std::string> out;
    if(c.production) return out;
    std::set<std::string> own;
    if(broker_access(c) == "own")
        for(auto it = c.manifest["broker_accounts"].begin(); it != c.manifest["broker_accounts"].end(); ++it)
            for(auto &kv : account_env(c, it.key(), it.value())) own.insert(kv.second);
    for(const auto &k : environ_names()) {
        if(broker_env_name(k) && !has(MARKET_DATA_ENV, k)) out.push_back(k);
        else if(core_paper_env_name(k) && !own.count(k)) out.push_back(k);
    }
    return out;
}

// Scrub this process's broker credentials for a candidate (the trader at start): every broker variable goes; a
// core with its own accounts gets them back from its own variables (or production's app keys without a mapping),
// with <API>_PAPER_ACCOUNT_ID its own account. Records production's configured account ids first. Production:
// untouched.
inline void broker_env(Core &c) {
    if(c.production) return;
    if(!c.production_accounts_set) {
        for(const auto &api : api_names())
            for(const char *mode : {"PAPER", "LIVE"}) {
                std::string v = reg::strip(env_get((reg::upper(api) + "_" + mode + "_ACCOUNT_ID").c_str()));
                if(!v.empty()) c.production_accounts[{api, reg::lower(mode)}] = v;
            }
        c.production_accounts_set = true;
    }
    std::map<std::string, std::string> keep;
    if(broker_access(c) == "own") {
        for(auto it = c.manifest["broker_accounts"].begin(); it != c.manifest["broker_accounts"].end(); ++it) {
            std::string api = it.key(), prefix = reg::upper(api) + "_PAPER_";
            auto mapping = account_env(c, api, it.value());
            if(!mapping.empty()) {
                for(auto &kv : mapping) keep[kv.first] = env_get(kv.second.c_str());
            } else {
                for(const auto &k : environ_names()) if(k.rfind(prefix, 0) == 0) keep[k] = env_get(k.c_str());
            }
            keep[prefix + "ACCOUNT_ID"] = reg::strip(reg::py_str(it.value()["account_id"]));
            keep.erase(reg::upper(api) + "_LIVE_APP_KEY");
        }
    }
    for(const auto &k : environ_names())
        if((broker_env_name(k) && !has(MARKET_DATA_ENV, k)) || core_paper_env_name(k)) ::unsetenv(k.c_str());
    for(auto &kv : keep) if(!kv.second.empty()) ::setenv(kv.first.c_str(), kv.second.c_str(), 1);
}

// The broker API the core trades in this mode ('' = the trading profile's api)
inline std::string trade_api(const Core &c, const std::string &mode) {
    if(mode == "live" && !c.production) return "";
    if(mode != "paper" && mode != "live") return "";
    return sval(c.manifest, (mode + "_api").c_str());
}

// '' when a candidate may trade api in mode on these accounts (first = the default), else why not
inline std::string own_account_refusal(const Core &c, const std::string &api, const std::string &mode,
                                       const std::vector<std::string> &ids) {
    if(c.production) return "";
    if(mode != "paper") return "core " + c.name + " is a dev core: no " + mode + " trading";
    const J &accts = c.manifest["broker_accounts"];
    if(!accts.contains(api) || !truthy(accts[api]))
        return "core " + c.name + " has no own " + api + " account (broker_accounts in its core.json)";
    const J &acct = accts[api];
    std::string declared = reg::strip(reg::py_str(acct["account_id"]));
    if(std::find(ids.begin(), ids.end(), declared) == ids.end())
        return "core " + c.name + ": account " + declared + " is not an account of its " + api + " credentials";
    std::set<std::string> prod;
    auto it = c.production_accounts.find({api, mode});
    if(it != c.production_accounts.end() && !it->second.empty()) prod.insert(it->second);
    if(account_env(c, api, acct).empty() && !ids.empty()) prod.insert(ids[0]);
    if(prod.count(declared))
        return "core " + c.name + ": account " + declared + " is the production core's " + api + " " + mode +
               " account; a dev core needs an account of its own";
    return "";
}

// The environment a core runs with: {} for production, the core's root for every OSA root variable otherwise
inline std::map<std::string, std::string> core_env(const Core &c) {
    std::map<std::string, std::string> out;
    if(c.production) return out;
    bool web = c.manifest["web"].is_object() && c.manifest["web"].contains("upload") && truthy(c.manifest["web"]["upload"]);
    out["OSA_CORE"] = c.name;
    out["OSA_CORE_MAIN_DATA"] = c.main;
    out["OSA_UPLOAD"] = web ? "1" : "0";
    out["OSA_UPLOAD_PREFIX"] = web ? std::string(CORES_DIR) + "/" + c.name : "";
    out["OSA_CORE_NO_BROKER"] = broker_access(c) == "none" ? "1" : "0";
    const std::vector<std::pair<const char *, const char *>> roots = {
        {"OSA_DATA", ""}, {"OSAdata", ""}, {"OSAvar", "var"}, {"OSAlogs", "logs"}, {"OSAproc", "proc"},
        {"OSAetc", "etc"}, {"OSAdb", "db"}, {"OSAscreeners", "screeners"}, {"OSAall_stocks", "all_stocks"},
        {"OSAprofiles", "profiles"}};
    for(auto &r : roots) out[r.first] = *r.second ? c.root + "/" + r.second : c.root;
    out["OSA_SIP_MANAGER_DIR"] = c.root + "/var/osa_sip_manager";
    out["OSA_TRADER_MANAGER_DIR"] = c.root + "/var/osa_sip_trader_manager";
    return out;
}

// Resolve and, for a candidate, point this process's environment (and every child's) at its root (made), with the
// broker credentials scrubbed (broker_env). Production: the environment exactly as it is.
inline Core activate(const std::string &name = "") {
    Core c = resolve(name);
    for(auto &kv : core_env(c)) ::setenv(kv.first.c_str(), kv.second.c_str(), 1);
    broker_env(c);
    if(!c.production)
        for(const char *sub : {"", "var", "logs"}) fs::create_directories(*sub ? c.root + "/" + sub : c.root);
    return c;
}

inline std::string realpath_of(const std::string &p) {
    std::error_code ec;
    auto r = fs::weakly_canonical(fs::path(expand_user(p)), ec);
    return ec ? abspath(expand_user(p)) : r.string();
}

// '' when the selected core may trade live: only the registry's production core, on the main data root
inline std::string live_refusal(const std::string &data_dir = "", bool check_dir = false) {
    Core c;
    try {
        c = resolve("");
    } catch(const CoreError &e) {
        return std::string("core registry: ") + e.what();
    }
    if(!c.production) return "core " + c.name + " is a dev core: only the production core trades live";
    if(!c.on_main_root()) return "core " + c.name + " is not on the main data root";
    if(check_dir) {
        std::string real = realpath_of(data_dir);
        if(real != realpath_of(c.main)) return "data directory " + data_dir + " is not the main data root " + c.main;
        fs::path parent = fs::path(real).parent_path();
        if(parent.filename() == CORES_DIR && fs::exists(parent / REGISTRY_FILE))
            return "data directory " + data_dir + " is a dev core's root";
    }
    return "";
}

// '' when the selected core may use a broker's paper account
inline std::string paper_refusal() {
    Core c;
    try {
        c = resolve("");
    } catch(const CoreError &e) {
        return std::string("core registry: ") + e.what();
    }
    if(c.production || broker_access(c) == "own") return "";
    return "core " + c.name + " runs " + c.run_mode() + ": the broker's paper account belongs to the production core "
           "(a dev core trades paper only with run_mode paper and its own account in broker_accounts)";
}

// '' when a core may run its managers: an AI core (agent.enabled) needs its key (agent.key_env, default
// ANTHROPIC_API_KEY) in the environment, which automate/drsecrets.sh fills from the encrypted secrets store
// (automate/osa_ai_keys.sh in the managers). A plaintext key file (agent.key_file, or the old default
// ~/.config/osa/<key_env in lower case>) is refused with the migration command (plain_keys.h; owner 12/10/2026)
inline std::string key_gate(const J &manifest) {
    const J &agent = manifest.contains("agent") ? manifest["agent"] : J();
    if(!agent.is_object() || !agent.contains("enabled") || !truthy(agent["enabled"])) return "";
    std::string kf = agent.contains("key_file") && agent["key_file"].is_string() ? agent["key_file"].get<std::string>() : "";
    if(!kf.empty()) return plainkeys::refusal("", kf);
    if(agent.contains("auth") && agent["auth"] == J("cli") && !(agent.contains("backend") && agent["backend"] == J("api")))
        return "";      // 11/24: the logged-in Claude Code CLI (as a Remote Control session) instead of a key
    // the agent's own key (agent.key_env, 11/24: another AI agent's), else Anthropic's
    std::string ke = agent.contains("key_env") && truthy(agent["key_env"]) ? agent["key_env"].get<std::string>() : "ANTHROPIC_API_KEY";
    std::string why = plainkeys::refusal(ke, "");
    if(!why.empty()) return why;
    if(!reg::strip(env_get(ke.c_str())).empty()) return "";
    return "no API key";
}

// ------------------------------------------------------------------ promotion
struct Eastern {
    struct tm tm{};
    long usec = 0;
    std::string iso(bool micro = true) const {
        char b[64];
        std::strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S", &tm);
        std::string s = b;
        if(micro && usec) { char u[16]; std::snprintf(u, sizeof u, ".%06ld", usec); s += u; }
        long off = tm.tm_gmtoff;
        char o[16];
        std::snprintf(o, sizeof o, "%c%02ld:%02ld", off < 0 ? '-' : '+', std::labs(off) / 3600, (std::labs(off) % 3600) / 60);
        return s + o;
    }
    std::string day() const { char b[16]; std::strftime(b, sizeof b, "%Y-%m-%d", &tm); return b; }
};
inline Eastern eastern_now() {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    // tests only: OSA_CORE_TEST_NOW = "YYYY-MM-DD HH:MM" (US Eastern) as the clock
    if(const char *tn = std::getenv("OSA_CORE_TEST_NOW")) {
        int y, mo, d, h, mi;
        if(std::sscanf(tn, "%d-%d-%d %d:%d", &y, &mo, &d, &h, &mi) == 5) {
            std::string old = env_get("TZ");
            bool had = std::getenv("TZ") != nullptr;
            ::setenv("TZ", "America/New_York", 1);
            tzset();
            struct tm t{};
            t.tm_year = y - 1900; t.tm_mon = mo - 1; t.tm_mday = d; t.tm_hour = h; t.tm_min = mi; t.tm_isdst = -1;
            ts.tv_sec = mktime(&t);
            ts.tv_nsec = 0;
            if(had) ::setenv("TZ", old.c_str(), 1); else ::unsetenv("TZ");
            tzset();
        }
    }
    std::string old = env_get("TZ");
    bool had = std::getenv("TZ") != nullptr;
    ::setenv("TZ", "America/New_York", 1);
    tzset();
    Eastern e;
    localtime_r(&ts.tv_sec, &e.tm);
    e.usec = ts.tv_nsec / 1000;
    if(had) ::setenv("TZ", old.c_str(), 1); else ::unsetenv("TZ");
    tzset();
    return e;
}

// '' inside the promotion window (weekday 20:00-04:00 US Eastern, or a weekend)
inline std::string promote_window_refusal(const Eastern &now) {
    int wd = now.tm.tm_wday;               // 0 Sunday
    if(wd == 0 || wd == 6) return "";
    int h = now.tm.tm_hour;
    if(h >= 20 || h < 4) return "";
    char b[64];
    std::strftime(b, sizeof b, "%a %H:%M", &now.tm);
    return std::string(b) + " is inside the trading day: promote after 20:00 or on the weekend (--force switches now)";
}

// [(api, mode, what)] for every trader ledger of day under root/trading still holding shares or working orders
inline std::vector<std::vector<std::string>> open_trading(const std::string &root, const std::string &day) {
    std::vector<std::vector<std::string>> found;
    std::string trading = root + "/trading";
    if(!fs::is_directory(trading)) return found;
    std::vector<std::string> apis;
    for(auto &e : fs::directory_iterator(trading)) apis.push_back(e.path().filename().string());
    std::sort(apis.begin(), apis.end());
    for(const auto &api : apis)
        for(const char *mode : {"dry_run", "virtual", "paper", "live"}) {
            std::string path = trading + "/" + api + "/" + mode + "/" + day + ".jsonl";
            if(!fs::exists(path)) continue;
            std::string what;
            try {
                J recs = otr::ledger::read_records(path);
                otr::ledger::DayState st = otr::ledger::fold(recs);
                std::vector<std::pair<std::string, long long>> held;
                for(auto &p : st.held()) held.push_back({p.first, p.second->shares()});
                std::sort(held.begin(), held.end());
                auto working = st.open_orders();
                std::vector<std::string> parts;
                if(!held.empty()) {
                    std::string h = "holds ";
                    for(size_t i = 0; i < held.size(); i++) h += (i ? ", " : "") + held[i].first + " " + std::to_string(held[i].second);
                    parts.push_back(h);
                }
                if(!working.empty()) parts.push_back(std::to_string(working.size()) + " working order(s)");
                what = join(parts, "; ");
            } catch(const std::exception &e) {
                what = std::string("ledger unreadable (") + e.what() + ")";
            }
            if(!what.empty()) found.push_back({api, mode, what});
        }
    return found;
}

inline std::string login_user() {
    std::string u = env_get("LOGNAME");
    if(u.empty()) u = env_get("USER");
    return u;
}

// Make name the production core (a registry switch: no data moves). Refused outside the promotion window and
// while production's root trades today, unless force. Returns the messages.
inline std::vector<std::string> set_production(const std::string &main, const std::string &name, bool force,
                                               const std::string &note, const Eastern &now) {
    check_name(name);
    J reg = load_registry(main);
    if(!reg["cores"].contains(name))
        throw CoreError("unknown core " + pyrepr(J(name)) + " (cores: " + join(core_names(reg), ", ") + ")");
    std::string old = reg["production"].get<std::string>();
    if(name == old) return {name + " is already the production core"};
    std::vector<std::string> messages;
    std::string why = promote_window_refusal(now);
    if(!why.empty()) {
        if(!force) throw CoreError(why);
        messages.push_back("forced: " + why);
    }
    auto open_now = open_trading(main, now.day());
    if(!open_now.empty()) {
        std::vector<std::string> p;
        for(auto &o : open_now) p.push_back(o[0] + "/" + o[1] + " " + o[2]);
        why = "the production root still trades today: " + join(p, "; ");
        if(!force) throw CoreError(why + " (--force switches anyway)");
        messages.push_back("forced: " + why);
    }
    load_manifest(main, name, true);     // valid as production
    reg["production"] = name;
    if(!reg.contains("history") || !reg["history"].is_array()) reg["history"] = J::array();
    J h = J::object();
    h["time"] = now.iso();
    h["from"] = old;
    h["to"] = name;
    h["forced"] = !messages.empty();
    h["user"] = login_user();
    h["note"] = note;
    reg["history"].push_back(h);
    while(reg["history"].size() > 50) reg["history"].erase(reg["history"].begin());
    save_registry(main, reg);
    messages.push_back("production core: " + old + " -> " + name + " (data stays where it is; phase 1 moves no files)");
    return messages;
}

// ------------------------------------------------------------------ init / presets (cpp/osa_cores/core_presets.json)
inline J load_presets(const std::string &repo) {
    J p;
    std::string path = repo + "/cpp/osa_cores/core_presets.json";
    read_json_file(path, p);
    if(!p.is_object() || !p.contains("presets") || !p["presets"].is_object()) throw CoreError(path + ": no presets");
    return p;
}
inline std::vector<std::string> preset_names(const J &p) {
    std::vector<std::string> out;
    for(auto it = p["presets"].begin(); it != p["presets"].end(); ++it) out.push_back(it.key());
    std::sort(out.begin(), out.end());
    return out;
}

inline std::string read_text(const std::string &path) {
    std::ifstream f(path);
    std::stringstream ss;
    ss << f.rdbuf();
    return ss.str();
}
inline J read_settings(const std::string &path) {
    J s;
    try {
        std::ifstream f(path);
        if(!f || !reg::loads(read_text(path), s) || !s.is_object()) s = J::object();
    } catch(...) {
        s = J::object();
    }
    return s;
}

struct Change { std::string key; J old, now; };

// Lay a preset over an existing candidate's trade_settings_paper.json (virtual / replay cores only)
inline std::vector<Change> apply_preset(const std::string &main, const std::string &name, const J &presets,
                                        const std::string &preset, bool apply, std::string &path, const Eastern &now) {
    if(!presets["presets"].contains(preset))
        throw CoreError("unknown preset " + preset + " (known: " + join(preset_names(presets), ", ") + ")");
    J reg = load_registry(main);
    bool prod = reg["production"] == J(name);
    J manifest = load_manifest(main, name, prod);
    std::string rm = sval(manifest, "run_mode");
    if(prod || (rm != "virtual" && rm != "replay"))
        throw CoreError("core " + name + " is production or not virtual / replay: presets only go on dev cores");
    path = cores_dir(main) + "/" + name + "/trading/trade_settings_paper.json";
    J settings = read_settings(path);
    std::vector<Change> changes;
    const J &p = presets["presets"][preset];
    std::vector<std::string> keys;
    for(auto it = p.begin(); it != p.end(); ++it) keys.push_back(it.key());
    std::sort(keys.begin(), keys.end());
    for(const auto &k : keys) {
        J old = settings.contains(k) ? settings[k] : J();
        if(old != p[k]) changes.push_back({k, old, p[k]});
    }
    if(apply && !changes.empty()) {
        if(fs::exists(path)) {
            char b[32];
            std::strftime(b, sizeof b, "%Y%m%d_%H%M%S", &now.tm);
            atomic_write(path + ".bak_" + b, read_text(path));
        }
        for(auto it = p.begin(); it != p.end(); ++it) settings[it.key()] = it.value();
        atomic_write(path, pydumps(settings, 2, true) + "\n");
    }
    return changes;
}

inline std::string short_host() {
    std::string h = env_get("DRTRADE_GATE_HOST");
    if(h.empty()) { char b[256] = {0}; gethostname(b, sizeof b - 1); h = b; }
    return h.substr(0, h.find('.'));
}

// Add a candidate core and lay out its root (as the Python init_core); returns the files made from production's
inline std::vector<std::string> init_core(const std::string &main, const std::string &name, const std::string &owner,
                                          const std::string &run_mode, const std::string &data_mode,
                                          const J &presets, const std::string &preset, std::string &root,
                                          const Eastern &now) {
    if(!preset.empty() && !presets["presets"].contains(preset))
        throw CoreError("unknown preset " + preset + " (known: " + join(preset_names(presets), ", ") + ")");
    check_name(name);
    J reg = load_registry(main);
    root = cores_dir(main) + "/" + name;
    if(reg["cores"].contains(name) || fs::exists(root + "/" + MANIFEST_FILE)) throw CoreError("core " + name + " exists already");
    J manifest = manifest_defaults();
    manifest["name"] = name;
    manifest["owner"] = owner;
    manifest["base"] = PUBLIC;
    manifest["run_mode"] = run_mode;
    manifest["data_mode"] = data_mode;
    manifest["node"] = short_host();
    check_manifest(manifest, false, name);
    for(const char *sub : {"screeners/sip/reports", "screeners/sip/watchlists", "screeners/sip/validation", "var", "logs", "hotstart"})
        fs::create_directories(root + "/" + sub);
    for(const auto &api : manifest["broker_profiles"]) fs::create_directories(root + "/trading/" + api.get<std::string>() + "/virtual");
    std::vector<std::string> made;
    bool off = false;
    if(presets.contains("off_by_default")) for(const auto &o : presets["off_by_default"]) if(o == J(preset)) off = true;
    if(off) {
        std::string f = root + "/var/managers.off";
        atomic_write(f, "off by default (preset " + preset + "): osa_core.sh managers ensure " + name + " turns it on\n");
        made.push_back(f);
    }
    std::string src = main + "/trading/trade_settings_paper.json", dst = root + "/trading/trade_settings_paper.json";
    if(fs::exists(src) && !fs::exists(dst)) {
        atomic_write(dst, read_text(src));
        made.push_back(dst);
    }
    if(!preset.empty()) {
        J settings = read_settings(dst);
        const J &p = presets["presets"][preset];
        for(auto it = p.begin(); it != p.end(); ++it) settings[it.key()] = it.value();
        atomic_write(dst, pydumps(settings, 2, true) + "\n");
        if(std::find(made.begin(), made.end(), dst) == made.end()) made.push_back(dst);
    }
    atomic_write(root + "/" + MANIFEST_FILE, pydumps(manifest, 2, true) + "\n");
    reg["cores"][name] = J{{"owner", owner}, {"node", ""}, {"added", now.iso(false)}};
    save_registry(main, reg);
    return made;
}

// The paper trade settings files the paper settings scripts may change (production's, then each candidate's not
// turned off, unless include_off)
inline std::vector<std::string> paper_settings_files(const std::string &main, bool include_off = false) {
    std::vector<std::string> out = {main + "/trading/trade_settings_paper.json"};
    std::string base = cores_dir(main);
    if(!fs::is_directory(base)) return out;
    std::vector<std::string> names;
    for(auto &e : fs::directory_iterator(base)) names.push_back(e.path().filename().string());
    std::sort(names.begin(), names.end());
    for(const auto &n : names) {
        std::string p = base + "/" + n + "/trading/trade_settings_paper.json";
        if(!fs::exists(p)) continue;
        if(!include_off && fs::exists(base + "/" + n + "/var/managers.off")) continue;
        out.push_back(p);
    }
    return out;
}

// The analyzer options a manifest adds before a run's own
inline std::vector<std::string> analyzer_options(const J &m) {
    std::vector<std::string> out;
    if(m.contains("sip_settings")) for(const auto &a : m["sip_settings"]) out.push_back(a.get<std::string>());
    if(m.contains("lists") && m["lists"].is_object()) {
        if(m["lists"].contains("daytrade_top") && truthy(m["lists"]["daytrade_top"]))
            out.insert(out.end(), {"--daytrade-top", reg::py_str(m["lists"]["daytrade_top"])});
        if(m["lists"].contains("short_top") && truthy(m["lists"]["short_top"]))
            out.insert(out.end(), {"--short-top", reg::py_str(m["lists"]["short_top"])});
    }
    return out;
}

}  // namespace osacore

#endif
