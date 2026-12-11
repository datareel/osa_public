// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 12/04/2026
// Date Last Modified: 12/10/2026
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
// osa_ocacore_export: the trader cores' results for https://ocacore.com/ (the "Live AI trader cores" strip on the
// home page and the "OSA trader model cores" panel on /stocks/), one small JSON file in the shared contract
// ocacore-site/1 (websites repo tools/ocacore/SITE_EXPORT_CONTRACT.md; personal 12/04/2026 "lets proceed with all
// recommendations"). Read only on the trading data: the ledgers, the account files, the hold books, the AI traders'
// plans and costs and the managers' state files. It writes only the export (atomically, .tmp then rename).
//
//   osa_ocacore_export [--data DIR] [--out FILE] [--var DIR] [--config FILE] [--repo DIR] [--now T] [--cores KEY,KEY]
//                      [--print] [--list] [--list-public]
//
// The public file (no --cores; personal 12/10/2026: OSA is research that shows rule based trading side by side with AI
// trading, the same layout as OCA and OOA): the rule based trader and ONE AI trader, each only under its code name:
//   sip_rules  "SIP Rule Based Trader": the registry's production core (cores/registry.json "production"; its book is
//              the main root, trading/webull/paper; capital = goal_base_capital from goal_start). Switching the
//              production core switches the published code name with no code change.
//   tam_rules, fam_rules  "TAM / FAM Rule Based Trader" (personal 12/10/2026, as on /crypto/): the production core's
//              hold books (hold manager core "main", only when etc/osa_hold_manager/<model>.json "trader_main" is true;
//              trading/webull/virtual_<model>/account.json, trading/webull/virtual/hold_<model>/book.json). Virtual only.
//   sip_ai     "SIP AI Trader": the site config's "ai_core" (cores/<ai_core>; its account.json start_cash)
//   tam_ai, fam_ai  "TAM / FAM AI Trader": the same AI core's hold books (cores/hold/<model>/<ai_core>), same code name
// The site config, $OSA_DATA/etc/ocacore_site.json (--config), is the single source of the code names and the AI switch:
//   {"show_ai": true, "ai_core": "ai_core_a",
//    "code_names": {"public": "phobos", "personal": "tshark", "ai_core_a": "deimos"}}
// Fail closed: a core with no valid code name (1-24 letters, digits, spaces, "_", "-"; never a real core name or an AI
// model name) is not published at all, never under its real name; no config file = nothing published. "show_ai": false
// leaves the AI trader out of the file (the next upload replaces the old file, so the site has no AI data left; the
// site's own guard also drops AI rows when the file says show_ai false). An AI production core is never published as
// the rule based trader. The file carries "code_name" per core, "public_names": true and "show_ai".
// Private text guard: a trade reason that names a real core or an AI model, quotes 8 words in a row of the private AI
// prompts (cpp/osa_trader/prompts/) or the core presets (cpp/osa_cores/core_presets.json), or names a preset setting,
// is replaced by "AI trade plan" / "Rule based entry". --repo: the repo with those files (default $OSA_REPO, else the
// repo this binary is in). Internal keys (--cores only; tests and private checks, never the public file):
//   sip_claude_code_ai  cores/ai_core_a (its run mode, virtual; account.json start_cash)
//   sip_gemini_ai       cores/ai_core_b
//   tam_claude_code_ai, fam_claude_code_ai, tam_gemini_ai, fam_gemini_ai
//                       cores/hold/<model>/<core>/trading/webull/<trader_mode>/{account.json, hold_<model>/book.json}
// the author's own cores (SIP and hold) are never exported, except as the production core under its code name (tshark).
//
// Per core: score (equity, P&L, realized, open, today, win rate, max drawdown, AI cost and the P&L net of it, the
// scoreboard's measure), days (one end-of-day equity per trading day since the start, today left out: the site adds
// the live score.equity), the open positions with their stop and targets, and the last 50 closed round trips with
// the entry reason (the AI plan's reason for the ticker, else the rules' entry read) and the exit reason.
// SIP round trips are paired across every ledger in time order (the day book, the short book, the night session),
// so a carried position closes on the day it is sold. A SIP core's day equity is start + the realized P&L to that day
// (the SIP traders flatten at the end of the day). A hold core's day equity is rebuilt from its plans' fills by day:
// start + realized + the shares held marked at that day's close (all_stocks/<T>/<T>_bars_*.csv).
// Public data only: no account or order ids, no file paths, host names, prompts or playbooks.
//
// --data: the data folder (default $OSA_DATA, $OSAdata, ~/osa_data). --var: the state folder (default <data>/var).
// --out: the export (default <data>/ocacore/osa_cores.json). --now: YYYY-MM-DDTHH:MM[:SS] (US Eastern) or a Unix
// time (the tests). --print: print the JSON, write nothing. --list: the known core keys. --list-public: the public
// keys the site config publishes (sip_ai only when show_ai is on).
// Exit: 0 written, 1 nothing could be written, 64 bad options.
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

#include "nlohmann/json.hpp"

namespace ox {
using json = nlohmann::json;
namespace fs = std::filesystem;

// ---- small helpers ----
std::string envne(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? std::string(v) : d; }
std::string slurp(const std::string &p) { std::ifstream in(p, std::ios::binary); std::stringstream ss; ss << in.rdbuf(); return ss.str(); }
json read_json(const std::string &p) {
    std::string t = slurp(p);
    if(t.empty()) return json();
    try { return json::parse(t); } catch(...) { return json(); }
}
bool exists(const std::string &p) { std::error_code ec; return fs::exists(p, ec); }
bool isdir(const std::string &p) { std::error_code ec; return fs::is_directory(p, ec); }
const json &at(const json &o, const char *k) {
    static const json null;
    return o.is_object() && o.contains(k) ? o[k] : null;
}
double num(const json &v, double d = 0) {
    if(v.is_number()) return v.get<double>();
    if(v.is_string()) { try { return std::stod(v.get<std::string>()); } catch(...) {} }
    return d;
}
double jnum(const json &o, const char *k, double d = 0) { return num(at(o, k), d); }
std::string jstr(const json &o, const char *k) {
    const json &v = at(o, k);
    return v.is_string() ? v.get<std::string>() : "";
}
bool truthy(const json &v) { return v.is_boolean() ? v.get<bool>() : v.is_number() ? v.get<double>() != 0 : v.is_string() ? !v.get<std::string>().empty() : false; }
double r2(double v) { return std::round(v * 100.0) / 100.0; }
double r1(double v) { return std::round(v * 10.0) / 10.0; }
double rpx(double v) { return std::fabs(v) < 10 ? std::round(v * 10000.0) / 10000.0 : r2(v); }   // a price: 4 decimals under $10
double rqty(double v) { return std::fabs(v - std::round(v)) < 1e-9 ? std::round(v) : std::round(v * 1e6) / 1e6; }
std::string clip(std::string s, size_t n) {
    for(auto &c : s) if(c == '\n' || c == '\r' || c == '\t') c = ' ';
    size_t a = s.find_first_not_of(' ');
    if(a == std::string::npos) return "";
    s = s.substr(a, s.find_last_not_of(' ') - a + 1);
    if(s.size() <= n) return s;
    size_t cut = n - 3;
    while(cut > 0 && (static_cast<unsigned char>(s[cut]) & 0xC0) == 0x80) cut--;   // not inside a UTF-8 character
    return s.substr(0, cut) + "...";
}
std::vector<std::string> list_dir(const std::string &d) {
    std::vector<std::string> v;
    std::error_code ec;
    if(isdir(d)) for(auto &e : fs::directory_iterator(d, ec)) v.push_back(e.path().filename().string());
    std::sort(v.begin(), v.end());
    return v;
}
bool is_day(const std::string &s) { return s.size() == 10 && s[4] == '-' && s[7] == '-' && isdigit((unsigned char)s[0]); }
bool write_atomic(const std::string &p, const std::string &body) {
    std::error_code ec;
    fs::create_directories(fs::path(p).parent_path(), ec);
    std::string tmp = p + ".tmp";
    {
        std::ofstream o(tmp, std::ios::binary | std::ios::trunc);
        if(!o) return false;
        o << body;
        o.flush();
        if(!o) return false;
    }
    fs::rename(tmp, p, ec);
    if(ec) { fs::remove(tmp, ec); return false; }
    return true;
}
bool pid_alive(long long pid) { return pid > 0 && (kill((pid_t)pid, 0) == 0 || errno == EPERM); }

// ---- the clock (US Eastern; the wrapper sets TZ) ----
struct Now { long long epoch = 0; std::string day, iso, utc; int minute = 0, wday = 0; };
Now now_of(long long secs) {
    time_t t = (time_t)secs;
    struct tm l, g;
    localtime_r(&t, &l);
    gmtime_r(&t, &g);
    Now n;
    n.epoch = secs;
    char b[40];
    strftime(b, sizeof b, "%Y-%m-%d", &l); n.day = b;
    strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S", &l); n.iso = b;
    strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%SZ", &g); n.utc = b;
    n.minute = l.tm_hour * 60 + l.tm_min;
    n.wday = l.tm_wday;
    return n;
}
bool parse_time(const std::string &s, long long &out) {
    if(!s.empty() && s.find_first_not_of("0123456789") == std::string::npos) { out = std::stoll(s); return true; }
    struct tm l{};
    int y, mo, d, h = 0, mi = 0, se = 0;
    if(sscanf(s.c_str(), "%d-%d-%dT%d:%d:%d", &y, &mo, &d, &h, &mi, &se) < 3 && sscanf(s.c_str(), "%d-%d-%d %d:%d:%d", &y, &mo, &d, &h, &mi, &se) < 3) return false;
    l.tm_year = y - 1900; l.tm_mon = mo - 1; l.tm_mday = d; l.tm_hour = h; l.tm_min = mi; l.tm_sec = se; l.tm_isdst = -1;
    out = (long long)mktime(&l);
    return true;
}
// a naive ISO time (ET) cut to seconds; an offset ("2026-12-01T03:42:32.295699-05:00") is dropped
std::string et_iso(const std::string &s) { return s.size() >= 19 ? s.substr(0, 19) : (is_day(s) ? s + "T00:00:00" : s); }

// ---- the cores this export knows ----
struct Spec {
    std::string key, label, model, kind, source, core, link, description;
};
const std::vector<Spec> &specs() {
    static const std::vector<Spec> v = {
        // the public file (personal 12/10/2026): the rule based trader and ONE AI trader side by side, as research, each
        // under its code name only (etc/ocacore_site.json "code_names"); "@production" = the registry's production
        // core (its book is the main root), "@ai" = the site config's "ai_core"
        {"sip_rules", "SIP Rule Based Trader", "SIP", "rules", "sip", "@production", "/stocks/sip/trader.php",
         "Fixed rules, no AI: trades the SIP day trade top 10 on a paper account with an entry, a stop and targets on every trade, flat by the end of the day."},
        {"tam_rules", "TAM Rule Based Trader", "TAM", "rules", "tam", "@production", "/stocks/tam/",
         "Fixed rules, no AI: holds stocks from the TAM swing top 10 for days to weeks, with an entry, average-down levels, sell points and a stop. Virtual account."},
        {"fam_rules", "FAM Rule Based Trader", "FAM", "rules", "fam", "@production", "/stocks/fam/",
         "Fixed rules, no AI: holds stocks from the FAM long-hold top 10 for weeks to months, with an entry, average-down levels, sell points and a stop. Virtual account."},
        {"sip_ai", "SIP AI Trader", "SIP", "ai", "sip", "@ai", "/stocks/",
         "Fully AI, no fixed rules: plans its own day trades from the SIP stocks in play list, each with an entry, a stop and targets. Virtual account."},
        {"tam_ai", "TAM AI Trader", "TAM", "ai", "tam", "@ai", "/stocks/tam/",
         "Fully AI, no fixed rules: holds stocks from the TAM model for days to weeks, each with its own entry, stop and targets. Virtual account."},
        {"fam_ai", "FAM AI Trader", "FAM", "ai", "fam", "@ai", "/stocks/fam/",
         "Fully AI, no fixed rules: holds stocks from the FAM model for weeks, each with its own entry, stop and targets. Virtual account."},
        // internal keys (--cores only: tests and private checks; never in the public file)
        {"sip_claude_code_ai", "SIP Claude AI trader", "SIP", "ai", "sip", "ai_core_a", "/stocks/",
         "Claude AI day trader on the stocks in play list: plans each trade with an entry, a stop and targets. Virtual account."},
        {"sip_gemini_ai", "SIP Gemini AI trader", "SIP", "ai", "sip", "ai_core_b", "/stocks/",
         "Gemini AI day trader on the stocks in play list: plans each trade with an entry, a stop and targets. Virtual account."},
        {"tam_claude_code_ai", "TAM Claude AI trader", "TAM", "ai", "tam", "ai_core_a", "/stocks/",
         "Claude AI swing trader on the TAM top 10: an entry range, a stop and two targets per stock, held for days to weeks. Virtual account."},
        {"fam_claude_code_ai", "FAM Claude AI trader", "FAM", "ai", "fam", "ai_core_a", "/stocks/",
         "Claude AI long hold trader on the FAM top 10: an entry range, a stop and two targets per stock, held for weeks. Virtual account."},
        {"tam_gemini_ai", "TAM Gemini AI trader", "TAM", "ai", "tam", "ai_core_b", "/stocks/",
         "Gemini AI swing trader on the TAM top 10: an entry range, a stop and two targets per stock, held for days to weeks. Virtual account."},
        {"fam_gemini_ai", "FAM Gemini AI trader", "FAM", "ai", "fam", "ai_core_b", "/stocks/",
         "Gemini AI long hold trader on the FAM top 10: an entry range, a stop and two targets per stock, held for weeks. Virtual account."},
    };
    return v;
}
// the public file's cores (no --cores): the rule based trader and one AI trader (personal 12/08 + 12/10/2026)
std::vector<std::string> public_keys() { return {"sip_rules", "tam_rules", "fam_rules", "sip_ai", "tam_ai", "fam_ai"}; }
bool public_spec(const Spec &s) { return s.core == "@production" || s.core == "@ai"; }
// the author's own cores stay behind his User Login (12/04/2026): never exported, except as the production rule core under
// its code name (personal 12/09/2026: promoting personal to production must show tshark)
bool private_core(const std::string &core) { return core == "personal" || core == "personal"; }   // osa_public names it personal

// ---- the public site config: $OSA_DATA/etc/ocacore_site.json (docs/automation/osa_ocacore_export.md) ----
//   {"show_ai": true, "ai_core": "ai_core_a",
//    "code_names": {"public": "phobos", "personal": "tshark", "ai_core_a": "deimos"}}
// The single source of the code names: a core shows only under its code name, never its real name, and a core with no
// valid code name is not published at all (fail closed). show_ai false: no AI trader in the file at all.
struct SiteConfig {
    bool show_ai = true;
    std::string ai_core;
    std::map<std::string, std::string> code_names;
    std::string production = "public";        // the registry's production core
    std::set<std::string> real_names;         // every core name we know (registry, cores/, hold cores): never published
};
std::string lower(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(), [](unsigned char ch) { return (char)std::tolower(ch); });
    return s;
}
// AI model and vendor names, never on the public site (personal 12/08/2026); the site's own guard is
// websites php/ocacore_public_names.php ocacore_scrub_ai_text()
const std::vector<std::string> &ai_words() {
    static const std::vector<std::string> v = {"claude", "anthropic", "gemini", "google ai", "openai", "chatgpt", "chat gpt",
                                               "gpt-", "gpt4", "gpt5", "sonnet", "opus", "haiku", "fable", "llama", "mistral",
                                               "grok", "deepseek"};
    return v;
}
bool word_char(char ch) { return std::isalnum((unsigned char)ch) || ch == '_'; }
// s (lower case) holds w (lower case) as a whole word
bool has_word(const std::string &s, const std::string &w) {
    if(w.empty()) return false;
    for(size_t i = s.find(w); i != std::string::npos; i = s.find(w, i + 1)) {
        bool a = i == 0 || !word_char(s[i - 1]), b = i + w.size() >= s.size() || !word_char(s[i + w.size()]);
        if(a && b) return true;
    }
    return false;
}
bool has_ai_word(const std::string &low) {
    for(auto &w : ai_words()) if(low.find(w) != std::string::npos) return true;
    return false;
}
// a valid code name: 1-24 letters, digits, spaces, "_" or "-", starting with a letter or digit; never an AI model or
// vendor name and never a real core name
std::string code_name_ok(const std::string &v, const SiteConfig &cfg) {
    if(v.empty() || v.size() > 24 || !std::isalnum((unsigned char)v[0])) return "";
    for(char ch : v) if(!std::isalnum((unsigned char)ch) && ch != ' ' && ch != '_' && ch != '-') return "";
    std::string low = lower(v);
    if(has_ai_word(low)) return "";
    for(auto &n : cfg.real_names) if(lower(n) == low) return "";
    return v;
}
SiteConfig load_site_config(const std::string &data, const std::string &file) {
    SiteConfig cfg;
    json reg = read_json(data + "/cores/registry.json");
    if(!jstr(reg, "production").empty()) cfg.production = jstr(reg, "production");
    cfg.real_names = {"public", "personal", "personal", cfg.production};
    if(at(reg, "cores").is_object()) for(auto it = reg["cores"].begin(); it != reg["cores"].end(); ++it) cfg.real_names.insert(it.key());
    for(auto &n : list_dir(data + "/cores")) if(isdir(data + "/cores/" + n) && n != "hold") cfg.real_names.insert(n);
    for(auto &m : list_dir(data + "/cores/hold")) for(auto &n : list_dir(data + "/cores/hold/" + m)) cfg.real_names.insert(n);
    json j = read_json(file);
    if(at(j, "show_ai").is_boolean()) cfg.show_ai = j["show_ai"].get<bool>();
    cfg.ai_core = jstr(j, "ai_core");
    if(at(j, "code_names").is_object())
        for(auto it = j["code_names"].begin(); it != j["code_names"].end(); ++it)
            if(it.value().is_string()) cfg.code_names[it.key()] = it.value().get<std::string>();
    return cfg;
}
std::string code_name_of(const std::string &core, const SiteConfig &cfg) {
    auto it = cfg.code_names.find(core);
    return it == cfg.code_names.end() ? "" : code_name_ok(it->second, cfg);
}

// ---- the private text guard: the AI prompts (cpp/osa_trader/prompts/) and the core presets
// (cpp/osa_cores/core_presets.json) are private (personal 12/09/2026); an AI plan's free text could quote them ----
struct PrivateText {
    std::set<std::string> shingles;     // every 8 words in a row of the prompts
    std::set<std::string> keys;         // the presets' setting names (runner_max_capital_pct, ...)
};
std::vector<std::string> words_of(const std::string &s) {
    std::vector<std::string> v;
    std::string w;
    for(char ch : s) {
        if(std::isalnum((unsigned char)ch)) w += (char)std::tolower((unsigned char)ch);
        else if(!w.empty()) { v.push_back(w); w.clear(); }
    }
    if(!w.empty()) v.push_back(w);
    return v;
}
const size_t SHINGLE = 8;
void add_shingles(std::set<std::string> &out, const std::string &text) {
    auto w = words_of(text);
    for(size_t i = 0; i + SHINGLE <= w.size(); i++) {
        std::string k;
        for(size_t j = 0; j < SHINGLE; j++) k += (j ? " " : "") + w[i + j];
        out.insert(k);
    }
}
void add_preset_keys(std::set<std::string> &out, const json &v) {
    if(v.is_object()) for(auto it = v.begin(); it != v.end(); ++it) {
        if(it.key().find('_') != std::string::npos) out.insert(lower(it.key()));
        add_preset_keys(out, it.value());
    } else if(v.is_array()) for(auto &x : v) add_preset_keys(out, x);
}
PrivateText load_private_text(const std::string &repo) {
    PrivateText p;
    if(repo.empty()) return p;
    for(auto &n : list_dir(repo + "/cpp/osa_trader/prompts"))
        if(n.size() > 3 && n.substr(n.size() - 3) == ".md") add_shingles(p.shingles, slurp(repo + "/cpp/osa_trader/prompts/" + n));
    std::string presets = slurp(repo + "/cpp/osa_cores/core_presets.json");
    add_shingles(p.shingles, presets);
    try { if(!presets.empty()) add_preset_keys(p.keys, json::parse(presets)); } catch(...) {}
    return p;
}
// TRUE when s quotes private text: a real core name, 8 words in a row of a prompt or the presets, or a preset's name
bool private_text(const std::string &s, const SiteConfig &cfg, const PrivateText &pt) {
    std::string low = lower(s);
    for(auto &n : cfg.real_names) if(has_word(low, lower(n))) return true;
    for(auto &k : pt.keys) if(has_word(low, k)) return true;
    auto w = words_of(s);
    for(size_t i = 0; i + SHINGLE <= w.size(); i++) {
        std::string k;
        for(size_t j = 0; j < SHINGLE; j++) k += (j ? " " : "") + w[i + j];
        if(pt.shingles.count(k)) return true;
    }
    return false;
}
// a public core's free text: a reason that quotes private text or names an AI model is replaced by a plain one
void guard_public_core(json &core, const SiteConfig &cfg, const PrivateText &pt) {
    bool ai = jstr(core, "kind") == "ai";
    for(auto &t : core["trades"]) {
        for(const char *k : {"reason", "exit_reason"}) {
            std::string v = jstr(t, k);
            if(v.empty()) continue;
            if(private_text(v, cfg, pt) || has_ai_word(lower(v)))
                t[k] = std::string(k) == "reason" ? (ai ? "AI trade plan" : "Rule based entry") : "exit";
        }
    }
}

struct Opts {
    std::string data, var, out, config, repo;
    Now now;
    std::vector<std::string> keys;
    bool print = false;
};

// ---- an exported core under construction ----
struct Trip {      // one round trip (or one open position)
    std::string symbol, side = "long", opened, closed, close_day, reason;
    std::vector<std::string> exits;
    double qty = 0, in_qty = 0, in_val = 0, out_qty = 0, out_val = 0, mark = 0, stop = 0;
    std::vector<double> targets;
    std::string last_day;
    double fixed_pnl = NAN;      // a hold trade: the book's own realized
    double pnl() const {
        if(!std::isnan(fixed_pnl)) return fixed_pnl;
        double basis = in_qty > 0 ? in_val / in_qty : 0;
        return side == "short" ? basis * out_qty - out_val : out_val - basis * out_qty;
    }
};
struct Core {
    Spec spec;
    std::string mode, started;
    bool running = false;
    std::string status = "active";
    double start_cash = 0, equity = 0, realized = 0, unrealized = 0, ai_cost = 0;
    bool has_ai = false;
    json days = json::array(), positions = json::array(), trades = json::array();
    long long wins = 0, losses = 0, closes = 0, entries = 0;
};

std::string exit_kind(const json &o) {
    std::string leg = jstr(o, "leg"), type = jstr(o, "order_type"), purpose = jstr(o, "purpose");
    if(purpose == "flatten" || leg.rfind("fl", 0) == 0 || leg.find("fl") != std::string::npos) return "flatten";
    if(type == "STOP_LOSS" || (!leg.empty() && leg.back() == 's') || leg.rfind("xs", 0) == 0 || leg == "ps" || leg.find("xrs") != std::string::npos) return "stop";
    if(!leg.empty() && leg.back() == 't') {
        for(char c : leg) if(isdigit((unsigned char)c)) return std::string("target ") + c;
        return "target";
    }
    return "exit";
}
std::string exits_text(const std::vector<std::string> &v) {
    std::vector<std::string> u;
    for(auto &k : v) if(u.empty() || u.back() != k) u.push_back(k);
    std::string o;
    for(size_t i = 0; i < u.size(); i++) o += (i ? ", then " : "") + u[i];
    return o.empty() ? "exit" : o;
}
std::string humanize(std::string s) {
    for(auto &c : s) if(c == '_') c = ' ';
    return s;
}
std::string cap_first(std::string s) { if(!s.empty() && s[0] >= 'a' && s[0] <= 'z') s[0] = (char)(s[0] - 'a' + 'A'); return s; }

// the open positions' prices: the trader's 1-minute bar cache (times in UTC), else the SIP quote ticks
bool bar_price(const std::string &var, const std::string &day, const std::string &sym, const std::string &upto_utc, double &px) {
    json bars = read_json(var + "/osa_sip/cache/bars1m/" + day + "/" + sym + ".json");
    if(!bars.is_array()) return false;
    bool found = false;
    for(auto &b : bars) {
        std::string t = jstr(b, "t");
        if(t.size() < 19 || t.substr(0, 19) > upto_utc.substr(0, 19) || !at(b, "c").is_number()) continue;
        px = b["c"].get<double>();
        found = true;
    }
    return found;
}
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
        if(v.size() < 3 || v[0].size() < 19 || v[0].substr(0, 19) > upto) continue;
        try { q[v[1]] = std::stod(v[2]); } catch(...) {}
    }
    return q;
}

// a manager's state.json: running when its pid is alive and its clock moved in the last 10 minutes
bool manager_running(const std::string &state_path, const Opts &o, bool &paused) {
    json s = read_json(state_path);
    paused = truthy(at(s, "paused")) || truthy(at(s, "stopped"));
    if(!s.is_object()) return false;
    double now = jnum(s, "now");
    return pid_alive((long long)jnum(s, "pid")) && now > 0 && o.now.epoch - (long long)now < 600;
}

// an AI core's spend: agent/<day>/costs.jsonl (cost_usd, API-equivalent dollars), the days from the start
double ai_cost_since(const std::string &agent_days, const std::string &since_day, const std::string &until_day) {
    double c = 0;
    for(auto &d : list_dir(agent_days)) {
        if(!is_day(d) || d < since_day || d > until_day) continue;
        std::ifstream in(agent_days + "/" + d + "/costs.jsonl");
        std::string l;
        while(std::getline(in, l)) { try { json r = json::parse(l); c += jnum(r, "cost_usd"); } catch(...) {} }
    }
    return c;
}

// the max drawdown in dollars over the day equities and the current equity
double max_drawdown(double start, const json &days, double equity) {
    double peak = start, dd = 0;
    auto step = [&](double e) { peak = std::max(peak, e); dd = std::max(dd, peak - e); };
    for(auto &d : days) step(jnum(d, "equity"));
    step(equity);
    return dd;
}

void finish_trades(Core &c, std::vector<Trip> &closed) {
    std::stable_sort(closed.begin(), closed.end(), [](const Trip &a, const Trip &b) { return a.closed < b.closed; });
    for(auto &t : closed) {
        double p = t.pnl();
        c.closes++;
        if(p > 0) c.wins++; else c.losses++;
    }
    size_t from = closed.size() > 50 ? closed.size() - 50 : 0;
    for(size_t i = from; i < closed.size(); i++) {
        const Trip &t = closed[i];
        double entry = t.in_qty > 0 ? t.in_val / t.in_qty : 0, exitp = t.out_qty > 0 ? t.out_val / t.out_qty : 0, p = t.pnl();
        json j = {{"symbol", t.symbol}, {"side", t.side}, {"qty", rqty(t.in_qty)}, {"entry", rpx(entry)}, {"exit", rpx(exitp)},
                  {"opened", et_iso(t.opened)}, {"closed", et_iso(t.closed)}, {"pnl", r2(p)},
                  {"pnl_pct", entry > 0 ? r2(100.0 * p / (entry * t.out_qty)) : 0.0}};
        if(!t.reason.empty()) j["reason"] = clip(t.reason, 300);
        j["exit_reason"] = exits_text(t.exits);
        c.trades.push_back(j);
    }
}

// ---- a SIP core: the day ledgers, paired into round trips ----
struct PlanCache {
    std::string agent_dir;
    std::map<std::string, std::vector<std::pair<std::string, json>>> by_day;   // day -> (HHMMSS, plan), sorted
    const std::vector<std::pair<std::string, json>> &day(const std::string &d) {
        auto it = by_day.find(d);
        if(it != by_day.end()) return it->second;
        auto &v = by_day[d];
        for(auto &n : list_dir(agent_dir + "/" + d)) {
            if(n.rfind("trade_plan_", 0) != 0 || n.size() < 5 || n.substr(n.size() - 5) != ".json") continue;
            std::string stem = n.substr(0, n.size() - 5);
            size_t u = stem.rfind('_');
            if(u == std::string::npos) continue;
            json p = read_json(agent_dir + "/" + d + "/" + n);
            if(p.is_object()) v.push_back({stem.substr(u + 1), p});
        }
        std::sort(v.begin(), v.end(), [](auto &a, auto &b) { return a.first < b.first; });
        return v;
    }
    // the reason of the last plan before the entry that named the ticker (any plan that day when none before it)
    std::string reason(const std::string &d, const std::string &time, const std::string &ticker) {
        if(agent_dir.empty()) return "";
        std::string hms = time.size() >= 19 ? time.substr(11, 2) + time.substr(14, 2) + time.substr(17, 2) : "235959";
        std::string before, any;
        for(auto &p : day(d)) {
            const json &es = at(p.second, "entries");
            if(!es.is_array()) continue;
            for(auto &e : es)
                if(jstr(e, "ticker") == ticker && !jstr(e, "reason").empty()) {
                    any = jstr(e, "reason");
                    if(p.first <= hms) before = any;
                }
        }
        return before.empty() ? any : before;
    }
};

bool load_sip(Core &c, const Opts &o) {
    bool main = c.spec.core == "main";
    std::string root = main ? o.data : o.data + "/cores/" + c.spec.core;
    if(!main && !exists(root + "/core.json")) return false;
    json cj = main ? json() : read_json(root + "/core.json");
    c.mode = main ? "paper" : jstr(cj, "run_mode");
    if(c.mode.empty()) c.mode = "virtual";
    if(c.mode != "virtual" && c.mode != "paper" && c.mode != "live") c.mode = "virtual";
    std::string api = "webull";
    if(at(cj, "broker_profiles").is_array() && !cj["broker_profiles"].empty() && cj["broker_profiles"][0].is_string()) api = cj["broker_profiles"][0].get<std::string>();
    std::string ldir = root + "/trading/" + api + "/" + c.mode;
    if(!isdir(ldir)) return false;
    // the capital: production paper = the AGBRF capital (goal_base_capital from goal_start); a core = its account
    std::string start_day;
    if(main) {
        json s = read_json(o.data + "/trading/trade_settings_paper.json");
        c.start_cash = jnum(s, "goal_base_capital", 10000.0);
        start_day = jstr(s, "goal_start");
    } else {
        json a = read_json(ldir + "/account.json");
        c.start_cash = jnum(a, "start_cash", 0);
        start_day = jstr(a, "created").substr(0, std::min<size_t>(10, jstr(a, "created").size()));
    }
    std::vector<std::string> days;
    for(auto &n : list_dir(ldir))
        if(n.size() >= 16 && is_day(n.substr(0, 10)) && (n.substr(10) == ".jsonl" || n.substr(10) == "_short.jsonl")) days.push_back(n.substr(0, 10));
    for(auto &n : list_dir(ldir + "/night")) if(n.size() == 16 && is_day(n.substr(0, 10)) && n.substr(10) == ".jsonl") days.push_back(n.substr(0, 10));
    std::sort(days.begin(), days.end());
    days.erase(std::unique(days.begin(), days.end()), days.end());
    if(!is_day(start_day)) start_day = days.empty() ? o.now.day : days.front();
    if(c.start_cash <= 0) c.start_cash = 10000.0;
    c.started = start_day + "T04:00:00";
    PlanCache plans;
    if(c.spec.kind == "ai") plans.agent_dir = root + "/agent";

    std::map<std::string, json> orders;                 // client_order_id -> intent + filled
    std::map<std::string, Trip> open;                   // side|ticker -> the trip
    std::vector<Trip> closed;
    std::map<std::string, double> real_day;             // day -> realized
    std::map<std::string, long long> closes_day;
    struct Levels { std::string text; double stop = 0, t1 = 0, t2 = 0; };
    std::map<std::string, Levels> levels;               // ticker -> the last entry read
    std::set<std::string> news;
    std::string last_ledger_day;
    for(auto &d : days) {
        if(d < start_day || d > o.now.day) continue;
        last_ledger_day = d;
        news.clear();
        struct F { std::string path; bool short_book; };
        for(const F &f : {F{ldir + "/" + d + ".jsonl", false}, F{ldir + "/" + d + "_short.jsonl", true}, F{ldir + "/night/" + d + ".jsonl", false}}) {
            std::ifstream in(f.path);
            std::string line;
            while(std::getline(in, line)) {
                if(line.find_first_not_of(" \t\r") == std::string::npos) continue;
                json r;
                try { r = json::parse(line); } catch(...) { continue; }
                std::string ev = jstr(r, "event"), time = jstr(r, "time"), tk = jstr(r, "ticker");
                if(!time.empty() && time.substr(0, 19) > o.now.iso) continue;
                if(ev == "news_entry") news.insert(tk);
                else if(ev == "entry_mode" || ev == "entry_levels") {
                    Levels &L = levels[tk];
                    const json &lv = at(r, "levels");
                    std::vector<std::string> parts;
                    std::string state = jstr(at(r, "reads"), "Entry_State");
                    if(!state.empty()) parts.push_back(state);
                    else if(!jstr(r, "entry_type").empty()) parts.push_back(humanize(jstr(r, "entry_type")) + " entry");
                    if(ev == "entry_mode" && !jstr(r, "mode").empty()) parts.push_back(jstr(r, "mode") + " size");
                    if(jnum(lv, "Reward_Risk") > 0) { char b[48]; snprintf(b, sizeof b, "reward/risk %.2f", jnum(lv, "Reward_Risk")); parts.push_back(b); }
                    std::string t;
                    for(size_t i = 0; i < parts.size(); i++) t += (i ? ", " : "") + parts[i];
                    if(!t.empty() && (ev == "entry_mode" || L.text.empty())) L.text = cap_first(t);
                    if(jnum(lv, "Stop_Exit") > 0) L.stop = jnum(lv, "Stop_Exit");
                    if(jnum(lv, "Sell_Target_1") > 0) L.t1 = jnum(lv, "Sell_Target_1");
                    if(jnum(lv, "Sell_Target_2") > 0) L.t2 = jnum(lv, "Sell_Target_2");
                } else if(ev == "placed") {
                    json in2 = at(r, "intent");
                    if(!in2.is_object()) continue;
                    in2["_filled"] = 0.0;
                    in2["_short"] = f.short_book || jstr(in2, "side") == "SHORT" || jstr(in2, "position_side") == "short";
                    in2["_placed"] = time;
                    orders[jstr(in2, "client_order_id")] = in2;
                } else if(ev == "status") {
                    auto it = orders.find(jstr(r, "client_order_id"));
                    if(it == orders.end()) continue;
                    json &od = it->second;
                    od["_status"] = jstr(r, "status");
                    double q = jnum(r, "filled_qty"), prev = jnum(od, "_filled");
                    if(!(q > prev + 1e-9) || !at(r, "filled_price").is_number()) continue;
                    double dq = q - prev, px = r["filled_price"].get<double>();
                    od["_filled"] = q;
                    std::string side = jstr(od, "side"), sym = jstr(od, "ticker");
                    if(sym.empty()) sym = tk;
                    bool shortb = truthy(od["_short"]);
                    std::string pside = shortb ? "short" : "long";
                    bool opening = shortb ? side != "BUY" : side == "BUY";
                    Trip &t = open[pside + "|" + sym];
                    if(opening) {
                        if(t.qty <= 1e-9) {
                            t = Trip();
                            t.symbol = sym; t.side = pside; t.opened = time;
                            t.reason = plans.reason(d, time, sym);
                            if(t.reason.empty()) {
                                auto L = levels.find(sym);
                                t.reason = L != levels.end() ? L->second.text : "";
                                if(news.count(sym)) t.reason = t.reason.empty() ? "News book entry" : t.reason + ", news book";
                            }
                            auto L = levels.find(sym);
                            if(L != levels.end()) {
                                t.stop = L->second.stop;
                                for(double x : {L->second.t1, L->second.t2}) if(x > 0 && std::find(t.targets.begin(), t.targets.end(), x) == t.targets.end()) t.targets.push_back(x);
                            }
                        }
                        t.qty += dq; t.in_qty += dq; t.in_val += dq * px; t.last_day = d;
                    } else {
                        if(t.qty <= 1e-9) continue;                 // a position from before the start
                        double cq = std::min(dq, t.qty);
                        t.qty -= cq; t.out_qty += cq; t.out_val += cq * px; t.last_day = d;
                        t.exits.push_back(exit_kind(od));
                        if(t.qty <= 1e-6) {
                            t.closed = time; t.close_day = d;
                            real_day[d] += t.pnl();
                            closes_day[d]++;
                            closed.push_back(t);
                            open.erase(pside + "|" + sym);
                        }
                    }
                } else if(ev == "adopted_carry" && !f.short_book) {
                    Trip &t = open["long|" + tk];
                    if(t.qty > 1e-9) { t.last_day = d; continue; }     // carried from a ledger this export read
                    double sh = jnum(r, "shares"), m = jnum(r, "mark", jnum(r, "avg_cost"));
                    if(sh <= 0 || m <= 0) { open.erase("long|" + tk); continue; }
                    t = Trip();
                    t.symbol = tk; t.opened = time; t.qty = sh; t.in_qty = sh; t.in_val = sh * m; t.last_day = d;
                    t.reason = "Carried from the day before the start";
                }
            }
        }
    }
    // the stops and targets still working on the open positions (the last placed for the ticker that is not done)
    for(auto &kv : orders) {
        const json &od = kv.second;
        std::string st = jstr(od, "_status");
        if(st == "CANCELLED" || st == "FILLED" || st == "REJECTED" || st == "EXPIRED") continue;
        std::string pside = truthy(od["_short"]) ? "short" : "long";
        auto it = open.find(pside + "|" + jstr(od, "ticker"));
        if(it == open.end() || it->second.qty <= 1e-9) continue;
        std::string k = exit_kind(od);
        if(k == "stop" && jnum(od, "stop_price") > 0) it->second.stop = jnum(od, "stop_price");
        else if(k == "stop" && jnum(od, "limit_price") > 0 && jstr(od, "order_type") != "LIMIT") it->second.stop = jnum(od, "limit_price");
        else if(k.rfind("target", 0) == 0 && jnum(od, "limit_price") > 0) {
            auto &tg = it->second.targets;
            double x = jnum(od, "limit_price");
            if(std::find(tg.begin(), tg.end(), x) == tg.end()) tg.push_back(x);
        }
    }
    finish_trades(c, closed);
    for(auto &kv : real_day) c.realized += kv.second;
    // open now: positions touched by the last ledger (an older one never closed is a lost carry: left out)
    std::map<std::string, double> q;
    bool q_loaded = false;
    std::string var = main ? o.var : root + "/var";
    for(auto &kv : open) {
        Trip &t = kv.second;
        if(t.qty <= 1e-9 || t.last_day != last_ledger_day || last_ledger_day.empty()) continue;
        double avg = t.in_val / t.in_qty, px = 0;
        std::string upto_utc = o.now.utc;
        if(!(bar_price(var, o.now.day, t.symbol, upto_utc, px) || bar_price(o.var, o.now.day, t.symbol, upto_utc, px))) {
            if(!q_loaded) { q = quotes_for(o.data, o.now.day, o.now.iso); q_loaded = true; }
            auto qi = q.find(t.symbol);
            px = qi != q.end() ? qi->second : avg;
        }
        // the open part's basis; a partial exit's P&L is already in the realized total
        double part = t.out_qty > 0 ? t.pnl() : 0;
        if(part != 0) c.realized += part;
        double un = t.side == "short" ? t.qty * (avg - px) : t.qty * (px - avg);
        c.unrealized += un;
        json p = {{"symbol", t.symbol}, {"side", t.side}, {"qty", rqty(t.qty)}, {"entry", rpx(avg)}, {"mark", rpx(px)},
                  {"unrealized", r2(un)}, {"unrealized_pct", avg > 0 ? r2(100.0 * un / (avg * t.qty)) : 0.0}, {"opened", et_iso(t.opened)}};
        if(t.stop > 0) p["stop"] = rpx(t.stop);
        json tg = json::array();
        std::sort(t.targets.begin(), t.targets.end());
        if(t.side == "short") std::reverse(t.targets.begin(), t.targets.end());
        for(double x : t.targets) if(tg.size() < 5) tg.push_back(rpx(x));
        p["targets"] = tg;
        c.positions.push_back(p);
        c.entries++;
    }
    c.entries += c.closes;
    // the days: every ledger day from the start up to yesterday; flat at the close, so equity = start + realized
    double cum = 0;
    for(auto &d : days) {
        if(d < start_day || d >= o.now.day) continue;
        double rd = real_day.count(d) ? real_day[d] : 0;
        cum += rd;
        c.days.push_back({{"date", d}, {"equity", r2(c.start_cash + cum)}, {"realized", r2(rd)}, {"pnl", r2(rd)},
                          {"trades", closes_day.count(d) ? closes_day[d] : 0}});
    }
    c.equity = c.start_cash + c.realized + c.unrealized;
    // running: the core's SIP trader manager
    bool paused = false;
    c.running = manager_running(var + "/osa_sip_trader_manager/" + c.mode + "/state.json", o, paused);
    if(c.spec.kind == "ai") {
        c.has_ai = true;
        c.ai_cost = ai_cost_since(root + "/agent", start_day, o.now.day);
        bool enabled = truthy(at(at(cj, "agent"), "enabled"));
        if(exists(root + "/agent/KILL") || !enabled) { c.status = "stopped"; c.running = false; }
    }
    if(c.status == "active" && paused) { c.status = "paused"; c.running = false; }
    if(c.status == "active" && !c.running) c.status = "stopped";
    return true;
}

// ---- a TAM / FAM hold core: its account, its book and its plans ----
json hold_plan_entry(const std::string &agent_dir, const std::string &plan_id, const std::string &ticker) {
    // ai-<model>-<TICKER>-<YYYYMMDD>_<HHMMSS> -> agent/hold_<model>/<YYYY-MM-DD>/trade_plan_<YYYYMMDD>_<HHMMSS>.json
    size_t u = plan_id.rfind('-');
    if(plan_id.rfind("ai-", 0) != 0 || u == std::string::npos || plan_id.size() < u + 16) return json();
    std::string stamp = plan_id.substr(u + 1);
    if(stamp.size() != 15 || stamp[8] != '_') return json();
    std::string day = stamp.substr(0, 4) + "-" + stamp.substr(4, 2) + "-" + stamp.substr(6, 2);
    json p = read_json(agent_dir + "/" + day + "/trade_plan_" + stamp + ".json");
    for(auto &e : at(p, "entries").is_array() ? p["entries"] : json::array())
        if(jstr(e, "ticker") == ticker) return e;
    return json();
}
std::string hold_exit_reason(const std::string &why) {
    std::string w = why;
    std::transform(w.begin(), w.end(), w.begin(), [](unsigned char ch) { return (char)std::tolower(ch); });
    if(w.find("stop") != std::string::npos) return "stop";
    if(w.find("target 2") != std::string::npos || w.find("target2") != std::string::npos) return "target 2";
    if(w.find("target 1") != std::string::npos || w.find("target1") != std::string::npos) return "target 1";
    if(w.find("target") != std::string::npos) return "target";
    if(w.find("max hold") != std::string::npos || w.find("time") != std::string::npos || w.find("expired") != std::string::npos) return "time exit";
    if(w.find("manual") != std::string::npos) return "manual";
    return why.empty() ? "exit" : clip(why, 80);
}

// a stock's close on a day: the newest all_stocks/<T>/<T>_bars_<stamp>.csv (Date,Time,Timezone,Open,High,Low,Close,...)
double daily_close(const std::string &data, const std::string &ticker, const std::string &day) {
    static std::map<std::string, std::map<std::string, double>> cache;
    auto it = cache.find(ticker);
    if(it == cache.end()) {
        auto &m = cache[ticker];
        std::string dir = data + "/all_stocks/" + ticker, newest;
        for(auto &n : list_dir(dir)) if(n.rfind(ticker + "_bars_", 0) == 0 && n.size() > 4 && n.substr(n.size() - 4) == ".csv") newest = n;
        if(!newest.empty()) {
            std::ifstream in(dir + "/" + newest);
            std::string l;
            std::getline(in, l);
            while(std::getline(in, l)) {
                if(l.size() < 10 || !is_day(l.substr(0, 10))) continue;
                std::vector<std::string> v;
                std::stringstream ss(l);
                std::string x;
                for(int i = 0; i < 7 && std::getline(ss, x, ','); i++) v.push_back(x);
                if(v.size() == 7) { try { m[v[0]] = std::stod(v[6]); } catch(...) {} }
            }
        }
        it = cache.find(ticker);
    }
    auto d = it->second.upper_bound(day);           // the last close on or before the day
    if(d == it->second.begin()) return 0;
    return std::prev(d)->second;
}

bool load_hold(Core &c, const Opts &o) {
    std::string m = c.spec.source;
    // the production core's hold book is the main root (hold manager core "main"; personal 12/10/2026: the production
    // hold trader trades TAM / FAM on its own virtual accounts, trading/webull/virtual_<model>/account.json)
    bool prod = c.spec.core == "main";
    std::string dir = prod ? o.data : o.data + "/cores/hold/" + m + "/" + c.spec.core;
    json cfg = read_json(o.data + "/etc/osa_hold_manager/" + m + ".json");
    c.mode = jstr(cfg, "trader_mode");
    if(c.mode.empty()) c.mode = "virtual";
    if(c.mode != "virtual") return false;          // holds trade virtual only (osa_hold_trader refuses paper / live)
    if(prod && !(at(cfg, "trader_main").is_boolean() && cfg["trader_main"].get<bool>())) return false;   // its trader is off
    std::string mdir = dir + "/trading/webull/" + c.mode;
    json acct = read_json(prod ? o.data + "/trading/webull/virtual_" + m + "/account.json" : mdir + "/account.json");
    if(!acct.is_object()) return false;
    json book = read_json(mdir + "/hold_" + m + "/book.json");
    std::string agent = dir + "/agent/hold_" + m;
    c.start_cash = jnum(acct, "start_cash", 0);
    std::string start_day = jstr(book, "start_day");
    if(!is_day(start_day)) start_day = jstr(acct, "created").substr(0, std::min<size_t>(10, jstr(acct, "created").size()));
    if(!is_day(start_day)) start_day = o.now.day;
    c.started = jstr(acct, "created").size() >= 19 && jstr(acct, "created").substr(0, 10) == start_day ? et_iso(jstr(acct, "created")) : start_day + "T09:30:00";
    // the equity: cash + unsettled + the positions at the last price
    double unsettled = 0;
    if(at(acct, "unsettled").is_array()) for(auto &u : acct["unsettled"]) unsettled += jnum(u, "amount");
    const json &last = at(acct, "last");
    double mv = 0;
    json bpos = at(book, "positions").is_object() ? book["positions"] : json::object();
    auto book_pos = [&](const std::string &t) -> json {
        json best;
        for(auto it = bpos.begin(); it != bpos.end(); ++it)
            if(jstr(it.value(), "ticker") == t && jstr(it.value(), "status") == "open") best = it.value();
        return best;
    };
    for(int pass = 0; pass < 2; pass++) {
        const json &ps = at(acct, pass == 0 ? "positions" : "shorts");
        if(!ps.is_object()) continue;
        for(auto it = ps.begin(); it != ps.end(); ++it) {
            std::string t = it.key();
            double sh = jnum(it.value(), "shares");
            if(sh <= 0) continue;
            double basis = pass == 0 ? jnum(it.value(), "cost") : jnum(it.value(), "proceeds", jnum(it.value(), "cost"));
            double avg = basis / sh, px = jnum(last, t.c_str(), avg);
            double un = pass == 0 ? sh * px - basis : basis - sh * px;
            mv += pass == 0 ? sh * px : -sh * px;
            json bp = book_pos(t);
            json p = {{"symbol", t}, {"side", pass == 0 ? "long" : "short"}, {"qty", rqty(sh)}, {"entry", rpx(avg)}, {"mark", rpx(px)},
                      {"unrealized", r2(un)}, {"unrealized_pct", basis > 0 ? r2(100.0 * un / basis) : 0.0}};
            if(jnum(bp, "stop") > 0) p["stop"] = rpx(jnum(bp, "stop"));
            std::vector<double> tg;
            json pe = hold_plan_entry(agent, jstr(bp, "plan_id"), t);
            if(at(pe, "targets").is_array()) for(auto &x : pe["targets"]) if(num(x) > 0) tg.push_back(num(x));
            if(tg.empty() && at(bp, "orders").is_object())      // else the target sells last placed
                for(auto oi = bp["orders"].begin(); oi != bp["orders"].end(); ++oi) {
                    std::string leg = jstr(oi.value(), "leg");
                    if(!leg.empty() && leg.back() == 't' && jnum(oi.value(), "limit") > 0) {
                        double x = jnum(oi.value(), "limit");
                        if(std::find(tg.begin(), tg.end(), x) == tg.end()) tg.push_back(x);
                    }
                }
            std::sort(tg.begin(), tg.end());
            json tj = json::array();
            for(double x : tg) if(tj.size() < 5) tj.push_back(rpx(x));
            p["targets"] = tj;
            std::string opened = jstr(bp, "entered").empty() ? jstr(bp, "adopted") : jstr(bp, "entered");
            if(!opened.empty()) p["opened"] = et_iso(opened);
            c.positions.push_back(p);
            c.unrealized += un;
            c.entries++;
        }
    }
    // pass 1 added the short value as a liability: mv already nets it
    c.equity = jnum(acct, "cash") + unsettled + mv;
    // the closed round trips (filled ones: a plan cancelled before its entry has no cost)
    std::vector<Trip> closed;
    double realized_closed = 0;
    if(at(book, "closed").is_array())
        for(auto &x : book["closed"]) {
            double cost = jnum(x, "cost"), proceeds = jnum(x, "proceeds");
            double bq = 0, sq = 0;
            if(at(x, "orders").is_object())
                for(auto oi = x["orders"].begin(); oi != x["orders"].end(); ++oi) {
                    double fq = jnum(oi.value(), "filled_qty");
                    (jstr(oi.value(), "side") == "BUY" ? bq : sq) += fq;
                }
            if(cost <= 0 && bq <= 0) continue;
            double rz = at(x, "realized").is_number() ? jnum(x, "realized") : proceeds - cost;
            realized_closed += rz;
            Trip t;
            t.symbol = jstr(x, "ticker"); t.side = jstr(x, "side").empty() ? "long" : jstr(x, "side");
            if(bq <= 0) bq = jnum(x, "bought_shares", jnum(x, "sells_for"));
            if(sq <= 0) sq = bq;
            t.in_qty = bq > 0 ? bq : 1; t.in_val = cost; t.out_qty = sq > 0 ? sq : t.in_qty; t.out_val = proceeds;
            if(t.side == "short") { t.in_val = proceeds; t.out_val = cost; }
            t.opened = jstr(x, "entered").empty() ? jstr(x, "adopted") : jstr(x, "entered");
            t.closed = jstr(x, "closed");
            json pe = hold_plan_entry(agent, jstr(x, "plan_id"), t.symbol);
            t.reason = jstr(pe, "reason");
            t.exits = {hold_exit_reason(jstr(x, "close_reason"))};
            t.fixed_pnl = rz;
            closed.push_back(t);
        }
    finish_trades(c, closed);
    double realized_open = 0;
    for(auto it = bpos.begin(); it != bpos.end(); ++it)
        if(jstr(it.value(), "status") == "open") realized_open += jnum(it.value(), "realized");
    c.realized = realized_closed + realized_open;
    c.entries += c.closes;
    // the days: the hold ledger days from the start up to yesterday. Each plan's fills by day (its orders: day, side,
    // filled qty and price) give the shares held and the realized P&L at each day's end; the open shares are marked
    // at that day's close (all_stocks/<T>/<T>_bars_*.csv, the newest file), at cost when there is none
    std::vector<std::string> days;
    for(auto &n : list_dir(mdir + "/hold_" + m)) if(n.size() == 16 && is_day(n.substr(0, 10)) && n.substr(10) == ".jsonl") days.push_back(n.substr(0, 10));
    struct Fl { std::string day; bool buy; double q, px; };
    struct Plan { std::string ticker; bool shrt = false; std::vector<Fl> fills; };
    std::vector<Plan> plans;
    auto add_plan = [&](const json &x) {
        Plan pl;
        pl.ticker = jstr(x, "ticker");
        pl.shrt = jstr(x, "side") == "short";
        if(at(x, "orders").is_object())
            for(auto oi = x["orders"].begin(); oi != x["orders"].end(); ++oi) {
                double fq = jnum(oi.value(), "filled_qty"), fp = jnum(oi.value(), "filled_price");
                if(fq > 0 && fp > 0) pl.fills.push_back({jstr(oi.value(), "day"), jstr(oi.value(), "side") == "BUY", fq, fp});
            }
        if(!pl.fills.empty()) plans.push_back(pl);
    };
    for(auto it = bpos.begin(); it != bpos.end(); ++it) add_plan(it.value());
    if(at(book, "closed").is_array()) for(auto &x : book["closed"]) add_plan(x);
    for(auto &d : days) {
        if(d < start_day || d >= o.now.day) continue;
        double real = 0, unreal = 0;
        for(auto &pl : plans) {
            double inq = 0, inv = 0, outq = 0, outv = 0;
            for(auto &f : pl.fills) {
                if(f.day.empty() || f.day > d) continue;
                bool opening = pl.shrt ? !f.buy : f.buy;
                if(opening) { inq += f.q; inv += f.q * f.px; } else { outq += f.q; outv += f.q * f.px; }
            }
            if(inq <= 0) continue;
            double avg = inv / inq, held = inq - outq;
            real += pl.shrt ? avg * outq - outv : outv - avg * outq;
            if(held > 1e-9) {
                double cl = daily_close(o.data, pl.ticker, d);
                if(cl <= 0) cl = avg;
                unreal += pl.shrt ? held * (avg - cl) : held * (cl - avg);
            }
        }
        c.days.push_back({{"date", d}, {"equity", r2(c.start_cash + real + unreal)}, {"realized", r2(real)}, {"unrealized", r2(unreal)}});
    }
    // running: the hold manager runs this core
    bool listed = false;
    if(at(cfg, "cores").is_array()) for(auto &x : cfg["cores"]) if(x.is_string() && x.get<std::string>() == c.spec.core) listed = true;
    bool paused = false;
    c.running = listed && manager_running(o.var + "/osa_hold_manager/" + m + "/state.json", o, paused);
    c.has_ai = c.spec.kind == "ai";
    if(c.has_ai) c.ai_cost = ai_cost_since(agent, start_day, o.now.day);
    if(!listed || (!prod && exists(dir + "/agent/KILL"))) { c.status = "stopped"; c.running = false; }
    else if(paused) { c.status = "paused"; c.running = false; }
    else if(!c.running) c.status = "stopped";
    return true;
}

json core_json(Core &c) {
    json s;
    double pnl = c.equity - c.start_cash;
    double prev = c.days.empty() ? c.start_cash : jnum(c.days.back(), "equity");
    s["equity"] = r2(c.equity);
    s["pnl"] = r2(pnl);
    s["realized"] = r2(c.realized);
    s["unrealized"] = r2(c.unrealized);
    s["today_pnl"] = r2(c.equity - prev);
    s["win_rate"] = c.closes ? json(r1(100.0 * c.wins / c.closes)) : json();
    s["wins"] = c.wins; s["losses"] = c.losses; s["closes"] = c.closes; s["entries"] = c.entries;
    s["max_drawdown"] = r2(max_drawdown(c.start_cash, c.days, c.equity));
    s["fees"] = 0;
    if(c.has_ai) { s["ai_cost"] = r2(c.ai_cost); s["net_after_ai"] = r2(pnl - c.ai_cost); }
    if(c.days.size() > 400) c.days.erase(c.days.begin(), c.days.begin() + (c.days.size() - 400));
    json j = {{"key", c.spec.key}, {"label", c.spec.label}, {"model", c.spec.model}, {"kind", c.spec.kind}, {"mode", c.mode},
              {"status", c.status}, {"running", c.running}, {"description", c.spec.description}, {"currency", "USD"},
              {"starting_cash", r2(c.start_cash)}, {"started", c.started}, {"link", c.spec.link}, {"score", s},
              {"days", c.days}, {"positions", c.positions}, {"trades", c.trades}};
    return j;
}

int usage(int rc) {
    (rc ? std::cerr : std::cout) << "usage: osa_ocacore_export [--data DIR] [--out FILE] [--var DIR] [--config FILE] [--repo DIR] [--now T] [--cores KEY,KEY] [--print] [--list] [--list-public]\n";
    return rc;
}

int run(int argc, char **argv) {
    Opts o;
    std::string now_s, cores_s;
    bool list_public = false, cores_given = false;
    for(int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto val = [&](std::string &dst) -> bool { if(i + 1 >= argc) return false; dst = argv[++i]; return true; };
        if(a == "--data") { if(!val(o.data)) return usage(64); }
        else if(a == "--out") { if(!val(o.out)) return usage(64); }
        else if(a == "--var") { if(!val(o.var)) return usage(64); }
        else if(a == "--config") { if(!val(o.config)) return usage(64); }
        else if(a == "--repo") { if(!val(o.repo)) return usage(64); }
        else if(a == "--now") { if(!val(now_s)) return usage(64); }
        else if(a == "--cores") { if(!val(cores_s)) return usage(64); cores_given = true; }
        else if(a == "--print") o.print = true;
        else if(a == "--list") { for(auto &s : specs()) std::cout << s.key << "\t" << s.label << "\n"; return 0; }
        else if(a == "--list-public") list_public = true;
        else if(a == "-h" || a == "--help") return usage(0);
        else { std::cerr << "osa_ocacore_export: unknown option " << a << "\n"; return usage(64); }
    }
    if(o.data.empty()) o.data = envne("OSA_DATA", envne("OSAdata", envne("HOME", ".") + "/osa_data"));
    if(o.var.empty()) o.var = o.data + "/var";
    if(o.out.empty()) o.out = o.data + "/ocacore/osa_cores.json";
    if(o.config.empty()) o.config = o.data + "/etc/ocacore_site.json";
    if(o.repo.empty()) {
        o.repo = envne("OSA_REPO");
        std::error_code ec;
        if(o.repo.empty()) { auto exe = fs::read_symlink("/proc/self/exe", ec); if(!ec) o.repo = exe.parent_path().parent_path().parent_path().string(); }
    }
    SiteConfig cfg = load_site_config(o.data, o.config);
    if(list_public) {     // the public keys this config publishes (the wrapper's hide list subtracts from these)
        for(auto &k : public_keys()) {
            const Spec *sp = nullptr;
            for(auto &s : specs()) if(s.key == k) sp = &s;
            if(sp && (sp->core != "@ai" || cfg.show_ai)) std::cout << k << "\n";
        }
        return 0;
    }
    long long now_e = (long long)time(nullptr);
    if(!now_s.empty() && !parse_time(now_s, now_e)) { std::cerr << "osa_ocacore_export: bad --now " << now_s << "\n"; return 64; }
    o.now = now_of(now_e);
    // a given --cores is the whole set, even when empty (review 12/10 F1: the wrapper's hide list that hides every
    // public core passes --cores "" and the file is written with no core; before, an empty set meant all of them)
    if(cores_given) {
        std::stringstream ss(cores_s);
        std::string k;
        while(std::getline(ss, k, ',')) if(!k.empty()) o.keys.push_back(k);
        for(auto &k2 : o.keys) {
            bool known = false;
            for(auto &s : specs()) known = known || s.key == k2;
            if(!known) { std::cerr << "osa_ocacore_export: unknown core " << k2 << " (--list)\n"; return 64; }
        }
    } else o.keys = public_keys();
    PrivateText pt = load_private_text(o.repo);

    json cores = json::array();
    std::vector<std::string> skipped, withheld;
    for(auto &k : o.keys) {
        const Spec *sp = nullptr;
        for(auto &s : specs()) if(s.key == k) sp = &s;
        if(!sp) continue;
        Core c;
        c.spec = *sp;
        std::string code;
        if(public_spec(*sp)) {
            // a public trader: its real core, its code name (fail closed: no code name, not published)
            std::string real;
            if(sp->core == "@production") {
                real = cfg.production;
                // the production core must be a rules core: an AI production core is never shown as rule based
                json pm = read_json(o.data + "/cores/" + real + "/core.json");
                if(truthy(at(at(pm, "agent"), "enabled"))) { withheld.push_back(k + " (production core is an AI core)"); continue; }
                c.spec.core = "main";                  // the production core's book is the main root
            } else {
                if(!cfg.show_ai) { withheld.push_back(k + " (show_ai off)"); continue; }
                real = cfg.ai_core;
                if(real.empty()) { withheld.push_back(k + " (no ai_core)"); continue; }
                if(real == cfg.production || private_core(real)) { withheld.push_back(k + " (ai_core not allowed)"); continue; }
                c.spec.core = real;
            }
            code = code_name_of(real, cfg);
            if(code.empty()) { withheld.push_back(k + " (no code name)"); continue; }
        } else if(private_core(sp->core)) continue;
        bool ok = c.spec.source == "sip" ? load_sip(c, o) : load_hold(c, o);
        if(!ok) { skipped.push_back(k); continue; }
        if(cores.size() >= 12) break;
        json cj = core_json(c);
        if(public_spec(*sp)) {
            cj["code_name"] = code;
            guard_public_core(cj, cfg, pt);
        }
        cores.push_back(cj);
    }
    json out = {{"schema", "ocacore-site/1"}, {"project", "osa"}, {"generated_utc", o.now.utc}, {"generated_epoch", o.now.epoch},
                {"public_names", true}, {"show_ai", cfg.show_ai}, {"cores", cores}};
    std::string body = out.dump(1) + "\n";
    if(o.print) { std::cout << body; return 0; }
    if(!write_atomic(o.out, body)) { std::cerr << "osa_ocacore_export: cannot write " << o.out << "\n"; return 1; }
    std::cout << "osa_ocacore_export: " << cores.size() << " cores -> " << o.out << " (" << body.size() << " bytes)";
    if(!skipped.empty()) {
        std::cout << "; no data for";
        for(auto &s : skipped) std::cout << " " << s;
    }
    if(!withheld.empty()) {
        std::cout << "; not published:";
        for(auto &s : withheld) std::cout << " " << s;
    }
    std::cout << "\n";
    return 0;
}

}  // namespace ox

int main(int argc, char **argv) {
    try {
        return ox::run(argc, argv);
    } catch(const std::exception &e) {
        std::cerr << "osa_ocacore_export: ERROR " << e.what() << "\n";
        return 1;
    }
}
