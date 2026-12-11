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
// osa_ctl: one READ-ONLY look at the running OSA, in C++ for osa_prod (the production twin of osa_public's
// python/osa_sip/osa_sip/osa_ctl.py, pointed at osa_prod: its managers, programs and trader settings.h; the osa_public
// rows about the Python shadow runs are gone, osa_prod has none).
//
//   osa_ctl stats  [--core NAME | --all] [--json]   per core: managers (pid, build, up since, heartbeat), cycles today
//                                                   (last, rc, avg / max, overruns, failed), trades today vs the quota,
//                                                   open positions, P&L today, the last error line
//   osa_ctl params [--core NAME] [--diff] [--json]  the effective trading profile: value + source (default / file),
//                                                   --diff: only what differs from main paper; the core engine's params
//   osa_ctl check  [--json]                         processes, feeds, the core engine, the Finviz check, the gainer
//                                                   pass, the profile table, API keys, clock, disk, paused cron, the
//                                                   scheduled steps, the live switches (report only), a stuck stop / update,
//                                                   programs replaced under a running process, studies
//   osa_ctl jobs   [--json]                         what every OSA process runs now and for how long, with the
//                                                   safe-to-abort / must-finish class osa_update.sh stop uses
//   osa_ctl finviz-status [--json]                  finviz_picks.status: the hot picks feed switch and today's Finviz
//                                                   check (osa_sip_finviz_picks.sh status; exit 1 on a WARN row)
//   osa_ctl settings-check FILE [KEY=VALUE ...]     the preflight step's paper settings rows (LEVEL<TAB>detail)
//   osa_ctl settings-migrate FILE --dry-run|--run   the one-shot rename of the old quota keys (the old *_quota* names ->
//                                                   personal_quota*, DEV's spelling) in one trade settings file
//
// Only READS: no lock taken, nothing written, nothing signalled, no broker or network call (the key check sources
// osa_keys.sh in a clean shell and reports names only). Exit 0 fine, 1 a WARN / FAIL in check, 64 bad options.
// The one exception is settings-migrate --run: it rewrites the one FILE it is given (a copy of the old file is kept
// next to it as FILE.bak_before_settings_migrate).
// ----------------------------------------------------------- //
#include <fcntl.h>
#include <glob.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstring>
#include <functional>
#include <array>
#include <cstdarg>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <regex>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "personal_quota.h"
#include "ledger.h"
#include "settings.h"
#include "settings_defaults.h"

namespace {
using otr::J;
namespace fs = std::filesystem;

const std::vector<std::string> SAFE_ABORT = {
    "osa_sip_validate.sh", "osa_sip_screener.sh", "run_osa_sip_model.sh", "osa_patterns.sh", "osa_pattern_ingest.sh",
    "osa_sip_session_scores.sh", "osa_outcome_labels.sh", "osa_sip_regression.sh", "highrisk_screener.sh", "top10_screener.sh",
    "osa_sip_night_list.sh", "osa_news_learn.sh", "osa_sip_analyzer.py", "osa_sip_regression.py", "osa_sip_run_shadow.sh"};
const std::vector<std::string> ENGINE_NEEDLES = {"osa_market", "osa_core_eval", "market_feed"};

std::string envne(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? std::string(v) : d; }
std::string home() { return envne("HOME"); }
std::string main_data() { return envne("OSA_CORE_MAIN_DATA", envne("OSA_DATA", envne("OSAdata", home() + "/osa_data"))); }
std::string repo_dir() { return envne("OSA_REPO", home() + "/git/osa_prod"); }
double real_now() { struct timespec t; clock_gettime(CLOCK_REALTIME, &t); return (double)t.tv_sec + t.tv_nsec / 1e9; }
std::string pf(const char *f, ...) {
    char b[4096];
    va_list ap;
    va_start(ap, f);
    vsnprintf(b, sizeof b, f, ap);
    va_end(ap);
    return b;
}
std::string slurp(const std::string &p, bool &ok) {
    std::ifstream f(p, std::ios::binary);
    ok = (bool)f;
    if(!ok) return "";
    std::stringstream ss;
    ss << f.rdbuf();
    return ss.str();
}
std::string strip(const std::string &s) { return otr::strip(s); }
J read_json(const std::string &p, J dflt = J::object()) {
    bool ok;
    std::string t = slurp(p, ok);
    J d;
    if(!ok || !reg::loads(t, d)) return dflt;
    return d;
}
std::vector<J> read_jsonl(const std::string &p, size_t limit = 0) {
    std::vector<std::string> lines;
    std::ifstream f(p);
    std::string l;
    while(std::getline(f, l)) lines.push_back(l);
    std::vector<J> out;
    for(size_t i = limit && lines.size() > limit ? lines.size() - limit : 0; i < lines.size(); i++) { J d; if(reg::loads(lines[i], d)) out.push_back(d); }
    return out;
}
bool exists(const std::string &p) { struct stat st; return stat(p.c_str(), &st) == 0; }
double mtime(const std::string &p) { struct stat st; return stat(p.c_str(), &st) == 0 ? (double)st.st_mtim.tv_sec + st.st_mtim.tv_nsec / 1e9 : -1; }
std::string fmt_local(double ts, const char *f) {
    time_t t = (time_t)std::floor(ts);
    struct tm l;
    localtime_r(&t, &l);
    char b[64];
    strftime(b, sizeof b, f, &l);
    return b;
}
std::string hm(const J &ts) { return ts.is_number() && ts.get<double>() > 0 ? fmt_local(ts.get<double>(), "%H:%M:%S") : "-"; }
std::string age_text(const J &sec) {
    if(!sec.is_number()) return "-";
    double s = sec.get<double>();
    long long i = (long long)s;
    if(i < 120) return std::to_string(i) + "s";
    if(i < 7200) return std::to_string(i / 60) + "m";
    return pf("%.1fh", s / 3600);
}
bool pid_alive(long long pid) { return pid > 0 && kill((pid_t)pid, 0) == 0; }
std::string cmdline(long long pid) {
    bool ok;
    std::string c = slurp("/proc/" + std::to_string(pid) + "/cmdline", ok);
    return ok ? c : "";
}
long long lock_file_pid(const std::string &path, const std::string &needle) {
    bool ok;
    std::string t = strip(slurp(path, ok));
    if(!ok || t.empty() || !std::all_of(t.begin(), t.end(), ::isdigit)) return 0;
    long long pid = std::stoll(t);
    if(!pid_alive(pid) || cmdline(pid).find(needle) == std::string::npos) return 0;
    return pid;
}
std::string exe_of(long long pid) {
    char b[4096];
    ssize_t n = readlink(("/proc/" + std::to_string(pid) + "/exe").c_str(), b, sizeof b - 1);
    return n > 0 ? std::string(b, (size_t)n) : "";
}
J proc_build(long long pid) {
    if(!pid) return J();
    std::string e = exe_of(pid);
    if(e.empty()) return J();
    if(e.find("/cpp/bin/osa_") != std::string::npos) return "cpp";
    return fs::path(e).filename().string().find("python") != std::string::npos ? J("python") : J();
}
std::pair<int, std::string> run(const std::vector<std::string> &argv, double timeout, const std::map<std::string, std::string> *env = nullptr,
                                bool clear_env = false) {
    int p[2];
    if(pipe(p) != 0) return {127, ""};
    pid_t pid = fork();
    if(pid == 0) {
        setsid();
        dup2(p[1], 1);
        int dn = open("/dev/null", O_RDWR);
        if(dn >= 0) { dup2(dn, 0); dup2(dn, 2); }
        close(p[0]); close(p[1]);
        if(clear_env) clearenv();
        if(env) for(auto &kv : *env) setenv(kv.first.c_str(), kv.second.c_str(), 1);
        std::vector<char *> a;
        for(auto &s : argv) a.push_back(const_cast<char *>(s.c_str()));
        a.push_back(nullptr);
        execvp(a[0], a.data());
        _exit(127);
    }
    close(p[1]);
    fcntl(p[0], F_SETFL, O_NONBLOCK);
    std::string out;
    char buf[65536];
    double t0 = real_now();
    int status = 0;
    while(true) {
        ssize_t n = read(p[0], buf, sizeof buf);
        if(n > 0) { out.append(buf, (size_t)n); continue; }
        if(waitpid(pid, &status, WNOHANG) == pid) { while((n = read(p[0], buf, sizeof buf)) > 0) out.append(buf, (size_t)n); break; }
        if(real_now() - t0 > timeout) { kill(-pid, SIGKILL); waitpid(pid, &status, 0); close(p[0]); return {124, ""}; }
        usleep(20000);
    }
    close(p[0]);
    return {WIFEXITED(status) ? WEXITSTATUS(status) : 127, out};
}

// ---- cores: (name, root, production) from the registry (no registry: production 'public' only)
struct Core { std::string name, root; bool production; };
std::vector<Core> cores(const std::string &which) {
    std::string main = main_data();
    J reg = read_json(main + "/cores/registry.json", J());
    std::vector<Core> out;
    std::string prod = reg.is_object() ? reg.value("production", "public") : "public";
    std::vector<std::string> names;
    if(reg.is_object() && reg.contains("cores") && reg["cores"].is_object()) for(auto it = reg["cores"].begin(); it != reg["cores"].end(); ++it) names.push_back(it.key());
    else names.push_back(prod);
    std::sort(names.begin(), names.end());
    if(!which.empty() && which != "--all") {
        if(std::find(names.begin(), names.end(), which) == names.end()) {
            std::string all;
            for(auto &n : names) all += (all.empty() ? "" : ", ") + n;
            throw std::runtime_error("unknown core '" + which + "' (cores: " + all + ")");
        }
        names = {which};
    }
    for(auto &n : names) out.push_back({n, n == prod ? main : main + "/cores/" + n, n == prod});
    return out;
}
std::string trader_mode_of(const Core &c) {
    if(c.production) return "paper";
    return read_json(c.root + "/core.json").value("run_mode", "") == "paper" ? "paper" : "virtual";
}
std::string last_error(const std::vector<std::string> &paths) {
    static const std::regex rx(R"(^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,?\d* *(ERROR|CRITICAL))");
    std::string best;
    for(auto &p : paths) {
        std::ifstream f(p);
        std::vector<std::string> lines;
        std::string l;
        while(std::getline(f, l)) { lines.push_back(l); if(lines.size() > 3000) lines.erase(lines.begin()); }
        for(auto &x : lines) if(std::regex_search(x, rx) && x.substr(0, 19) > best.substr(0, std::min<size_t>(19, best.size()))) best = strip(x);
    }
    return best.substr(0, 240);
}
std::vector<std::string> glob_list(const std::string &pat) {
    std::vector<std::string> out;
    glob_t g;
    if(glob(pat.c_str(), 0, nullptr, &g) == 0) for(size_t i = 0; i < g.gl_pathc; i++) out.push_back(g.gl_pathv[i]);
    globfree(&g);
    return out;
}

// ---- stats
J core_stats(const Core &c, double now) {
    std::string mode = trader_mode_of(c), var = c.root + "/var";
    std::string tm = var + "/osa_sip_trader_manager/" + mode, sip = var + "/osa_sip_manager";
    J out = J::object();
    out["core"] = c.name; out["mode"] = mode; out["production"] = c.production;
    out["off"] = !c.production && exists(var + "/managers.off");
    for(auto &k : std::vector<std::array<std::string, 3>>{{"trader_manager", tm, "osa_sip_trader_manager"}, {"sip_manager", sip, "osa_sip_manager"}}) {
        long long pid = lock_file_pid(k[1] + "/manager.lock", k[2]);
        J st = read_json(k[1] + "/state.json");
        double hb = mtime(k[1] + "/heartbeat");
        out[k[0]] = {{"pid", pid ? J(pid) : J()}, {"build", proc_build(pid)}, {"up_since", pid ? J(hm(st.contains("started") ? st["started"] : J())) : J()},
                     {"heartbeat_age", hb >= 0 ? J((long long)std::llround(now - hb)) : J()}};
    }
    time_t t = (time_t)now;
    struct tm l;
    localtime_r(&t, &l);
    l.tm_hour = l.tm_min = l.tm_sec = 0;
    l.tm_isdst = -1;
    double day0 = (double)mktime(&l);
    std::vector<J> hist, cycles;
    for(auto &h : read_jsonl(tm + "/history.jsonl", 3000)) if(h.is_object() && h.contains("start") && h["start"].is_number() && h["start"].get<double>() >= day0) hist.push_back(h);
    for(auto &h : hist) if(h.value("kind", "") == "cycle") cycles.push_back(h);
    std::vector<double> durs;
    for(auto &h : cycles) durs.push_back(h.contains("duration") && h["duration"].is_number() ? h["duration"].get<double>() : 0);
    J last = cycles.empty() ? J() : cycles.back();
    long long over = 0, failed = 0;
    for(auto &h : hist) { if(h.value("result", "") == "timeout") over++; if(h.contains("rc") && !h["rc"].is_null() && h["rc"] != 0) failed++; }
    double sum = 0, mx = 0;
    for(double d : durs) { sum += d; mx = std::max(mx, d); }
    out["cycles"] = {{"today", cycles.size()}, {"last", last.is_null() ? J() : J(hm(last["start"]))}, {"last_rc", last.is_null() ? J() : last.value("rc", J())},
                     {"last_result", last.is_null() ? J() : last.value("result", J())}, {"avg_sec", durs.empty() ? J() : J(std::round(sum / durs.size() * 10) / 10)},
                     {"max_sec", durs.empty() ? J() : J(std::round(mx * 10) / 10)}, {"overruns", over}, {"failed", failed}};
    // the ledger: trades today, the quota, open positions, P&L
    try {
        otr::settings::TradePaths tp{c.root, "webull"};
        std::string day = fmt_local(now, "%Y-%m-%d");
        J recs = otr::ledger::read_records(tp.ledger_file(mode, day));
        otr::ledger::DayState st = otr::ledger::fold(recs);
        J s;
        try { s = otr::settings::load_for_mode(tp, mode); } catch(const std::exception &) { s = J::object(); }
        J trades = {{"entries", st.entries().size()}};
        if(s.is_object() && otr::py_truthy(otr::attr_or(s, "personal_quota", J(false)))) {
            for(auto &q : std::vector<std::pair<std::string, J>>{{"pre", otr::attr_or(s, "personal_quota_pre_max", J())}, {"regular", otr::attr_or(s, "personal_quota_regular_target", J())}, {"post", J()}}) {
                J got = otr::personal_quota::session_entries(recs, st, q.first);
                long long forced = 0;
                for(auto &e : got) if(otr::py_truthy(e["forced"])) forced++;
                trades[q.first] = {{"n", got.size()}, {"quota", q.second}, {"forced", forced}, {"organic", (long long)got.size() - forced}};
            }
        }
        out["trades"] = trades;
        J op = J::object();
        for(auto &h : st.held()) op[h.first] = h.second->shares();
        out["open_positions"] = op;
        out["pnl_today"] = std::round(st.day_pnl(J::object()) * 100) / 100;
    } catch(const std::exception &e) {
        out["trades"] = {{"error", std::string(e.what()).substr(0, 120)}};
    }
    std::vector<std::string> logs = glob_list(c.root + "/logs/osa_sip_trader_manager_*.log");
    logs.push_back(c.root + "/logs/osa_sip_manager.log");
    out["last_error"] = last_error(logs);
    return out;
}
void print_stats(const std::vector<J> &rows) {
    for(auto &r : rows) {
        const J &tm = r["trader_manager"], &sp = r["sip_manager"], &c = r["cycles"];
        auto pidtxt = [](const J &m) { return (m["pid"].is_null() ? std::string("-") : otr::py_str(m["pid"])) + (m["build"].is_null() ? "" : " [" + otr::py_str(m["build"]) + "]"); };
        std::printf("core %s (%s%s%s)\n", otr::py_str(r["core"]).c_str(), otr::py_str(r["mode"]).c_str(), r["production"].get<bool>() ? ", production" : "",
                    r["off"].get<bool>() ? ", OFF (managers.off)" : "");
        std::printf("  trader manager  pid %s up since %s  heartbeat %s\n", pidtxt(tm).c_str(), tm["up_since"].is_null() ? "-" : otr::py_str(tm["up_since"]).c_str(), age_text(tm["heartbeat_age"]).c_str());
        std::printf("  SIP manager     pid %s up since %s\n", pidtxt(sp).c_str(), sp["up_since"].is_null() ? "-" : otr::py_str(sp["up_since"]).c_str());
        std::printf("  cycles today    %s  last %s rc %s (%s)  avg %s max %s  overruns %s  failed %s\n", otr::py_str(c["today"]).c_str(),
                    c["last"].is_null() ? "-" : otr::py_str(c["last"]).c_str(), c["last_rc"].is_null() ? "-" : otr::py_str(c["last_rc"]).c_str(),
                    c["last_result"].is_null() ? "-" : otr::py_str(c["last_result"]).c_str(), age_text(c["avg_sec"]).c_str(), age_text(c["max_sec"]).c_str(),
                    otr::py_str(c["overruns"]).c_str(), otr::py_str(c["failed"]).c_str());
        const J &t = r["trades"];
        std::string q;
        for(auto it = t.begin(); it != t.end(); ++it) {
            if(!it->is_object()) continue;
            const J &v = *it;
            q += (q.empty() ? "" : " ") + it.key() + " " + otr::py_str(v["n"]) + "/" + (v["quota"].is_null() ? "-" : otr::py_str(v["quota"])) + " (forced " +
                 otr::py_str(v["forced"]) + ", organic " + otr::py_str(v["organic"]) + ")";
        }
        std::string ent = t.contains("entries") ? otr::py_str(t["entries"]) : t.contains("error") ? otr::py_str(t["error"]) : "-";
        std::printf("  trades today    %s%s\n", ent.c_str(), q.empty() ? "" : ("  quota: " + q).c_str());
        std::string op;
        if(r.contains("open_positions")) for(auto it = r["open_positions"].begin(); it != r["open_positions"].end(); ++it) op += (op.empty() ? "" : ", ") + it.key() + " " + otr::py_str(*it);
        std::string pnl = r.contains("pnl_today") ? pf("$%.2f", r["pnl_today"].get<double>()) : "-";
        std::printf("  open positions  %s   P&L today %s\n", op.empty() ? "none" : op.c_str(), pnl.c_str());
        std::printf("  last error      %s\n", r["last_error"].get<std::string>().empty() ? "none" : r["last_error"].get<std::string>().c_str());
    }
}

// ---- the core engine
std::string engine_root(const std::string &main) {
    std::string var = envne("OSAvar");
    if(var.empty() || fs::weakly_canonical(main) != fs::weakly_canonical(main_data())) var = main + "/var";
    return var + "/osa_core_engine";
}
long long engine_pid(const std::string &engine, const std::string &name) {
    bool ok;
    std::string t = strip(slurp(engine + "/run/" + name + ".pid", ok));
    if(!ok || t.empty() || !std::all_of(t.begin(), t.end(), ::isdigit)) return 0;
    long long pid = std::stoll(t);
    if(!pid_alive(pid)) return 0;
    std::string st = slurp("/proc/" + std::to_string(pid) + "/status", ok);
    if(!ok || std::regex_search(st, std::regex("(^|\n)State:\\s*Z"))) return 0;
    std::string cmd = cmdline(pid);
    for(auto &n : ENGINE_NEEDLES) if(cmd.find(n) != std::string::npos) return pid;
    return 0;
}
std::vector<std::string> engine_cores(const std::string &main) {
    std::vector<std::string> out;
    std::ifstream f(engine_root(main) + "/cores.txt");
    std::string l;
    while(std::getline(f, l)) { std::string s = strip(l); if(s.empty() || s[0] == '#') continue; out.push_back(s.substr(0, s.find_first_of(" \t"))); }
    if(out.empty()) out.push_back("main");
    return out;
}
using Add = std::function<void(bool, const std::string &, const std::string &, bool, bool)>;
void engine_checks(const std::string &main, double now, bool trading, std::vector<std::array<std::string, 3>> &res) {
    auto add = [&](bool ok, const std::string &n, const std::string &d = "", bool info = false) { res.push_back({info ? "INFO" : ok ? "PASS" : "WARN", n, d}); };
    std::string e = engine_root(main);
    if(!fs::is_directory(e)) { add(true, "core engine: not set up on this node ($OSAvar/osa_core_engine)", "", true); return; }
    bool ok;
    std::string m = strip(slurp(e + "/sip_engine_mode", ok));
    m = m.substr(0, m.find_first_of(" \t\n"));
    if(m != "shadow" && m != "use") m = "off";
    std::string be = envne("OSA_SIP_ENGINE");
    std::string mode = be.empty() ? m : be;
    add(true, "core engine: SIP bridge " + mode + (be.empty() ? "" : " (OSA_SIP_ENGINE here)"), "", true);
    bool off = exists(e + "/engine.off");
    if(off) add(true, "core engine: off (engine.off: ensure starts nothing)", "", true);
    bool need = trading && !off;
    for(const char *n : {"feed", "market"}) {
        long long pid = engine_pid(e, n);
        add(pid || !need, std::string("core engine ") + n + ": " + (pid ? "pid " + std::to_string(pid) : "not running"),
            "the cron ensure line starts it within a minute (osa_core_engine.sh status)");
    }
    for(auto &core : engine_cores(main)) {
        std::string d = e + "/" + core;
        if(!fs::is_directory(d)) continue;
        if(exists(d + "/eval.off")) { add(true, "core engine evaluator " + core + ": off (eval.off; core-update?)", "", true); continue; }
        long long pid = engine_pid(e, core);
        add(pid || !need, "core engine evaluator " + core + ": " + (pid ? "pid " + std::to_string(pid) : "not running"), "osa_core_engine.sh status");
        J st = read_json(d + "/status.json");
        if(pid) {
            std::string hb = strip(slurp(d + "/heartbeat", ok));
            double v;
            J age = ok && reg::py_float_str(hb.substr(0, hb.find_first_of(" \t\n")), v) ? J(now - v) : J();
            add(age.is_number() && age.get<double>() <= 180, "core engine evaluator " + core + ": heartbeat " + age_text(age), "over 180 s: ensure restarts it");
        }
        if(st.contains("params_error") && otr::py_truthy(st["params_error"]))
            res.push_back({"WARN", "core engine evaluator " + core + ": params REFUSED",
                           otr::py_str(st["params_error"]).substr(0, 120) + " (the last good params, version " + otr::py_str(st.value("params_version", J())) + ", stay in use)"});
        if(st.contains("params_unknown_keys") && st["params_unknown_keys"].is_array() && !st["params_unknown_keys"].empty()) {
            std::string k;
            for(auto &x : st["params_unknown_keys"]) k += (k.empty() ? "" : ", ") + otr::py_str(x);
            add(true, "core engine evaluator " + core + ": unknown params keys " + k, "", true);
        }
    }
    // the bar store's daily commit block (osa_bar_store.h MarketCommit, packed '<IIQQQqqi')
    std::ifstream cf(fs::path(e).parent_path() / "osa_market" / "daily" / "commit.bin", std::ios::binary);
    char head[52];
    if(!cf || !cf.read(head, sizeof head)) add(!need, "core engine bar store: no daily store yet", "osa_core_engine.sh start market");
    else {
        uint64_t records; int64_t hb_us, last_us;
        std::memcpy(&records, head + 16, 8);
        std::memcpy(&hb_us, head + 32, 8);
        std::memcpy(&last_us, head + 40, 8);
        J hba = hb_us > 0 ? J(now - hb_us / 1e6) : J(), lba = last_us > 0 ? J(now - last_us / 1e6) : J();
        add(!need || (hba.is_number() && hba.get<double>() <= 120), "core engine bar store writer heartbeat " + age_text(hba) + " (" + std::to_string(records) + " bars)", "the writer beats every 5 s");
        add(!need || (lba.is_number() && lba.get<double>() <= 900), "core engine bar store last bar " + age_text(lba) + " old", "over 15m in trading hours: is the feeder running?");
    }
    auto reports = glob_list(main + "/screeners/sip/engine/engine_parity_*.json");
    if(reports.empty()) add(mode == "off", "core engine parity: no report yet", "the bridge is " + mode + ": a SIP run writes one", mode == "off");
    else {
        std::string last = *std::max_element(reports.begin(), reports.end(), [](const std::string &a, const std::string &b) { return mtime(a) < mtime(b); });
        J rep = read_json(last);
        long long checked = rep.value("checked", 0LL), matched = rep.value("matched", 0LL);
        double age = now - mtime(last);
        std::string basis = rep.value("basis", "resident");
        std::replace(basis.begin(), basis.end(), '_', ' ');
        add(checked == matched, "core engine parity " + age_text(J(age)) + " old: " + std::to_string(matched) + " of " + std::to_string(checked) + " match on " + basis + " (" +
            otr::py_str(rep.value("skipped", J())) + " skipped, " + otr::py_str(rep.value("inputs_differ", J())) + " inputs differ, " +
            otr::py_str(rep.value("bars_differ", J(0))) + " bars differ, " + otr::py_str(rep.value("used", J())) + " taken)",
            std::to_string(checked - matched) + " mismatch(es): " + last);
        if(mode != "off") add(!trading || age <= 1800, "core engine parity report age " + age_text(J(age)), "over 30m in trading hours with the bridge " + mode);
    }
}

// ---- check
bool trading_window(double now) {
    time_t t = (time_t)now;
    struct tm l;
    localtime_r(&t, &l);
    int wd = (l.tm_wday + 6) % 7, m = l.tm_hour * 60 + l.tm_min;
    return wd < 5 && m >= 240 && m < 1200;
}
J newest_mtime(const std::string &dir, const std::string &suffix, bool recursive, const std::string &file = "") {
    double best = -1;
    std::error_code ec;
    if(!file.empty()) { double m = mtime(file); return m >= 0 ? J(m) : J(); }
    if(!fs::is_directory(dir, ec)) return J();
    for(auto it = fs::recursive_directory_iterator(dir, fs::directory_options::skip_permission_denied, ec); it != fs::recursive_directory_iterator(); it.increment(ec)) {
        if(ec) break;
        if(!recursive && it.depth() > 0) continue;
        if(!it->is_regular_file(ec)) continue;
        std::string n = it->path().filename().string();
        if(!suffix.empty() && (n.size() < suffix.size() || n.compare(n.size() - suffix.size(), suffix.size(), suffix) != 0)) continue;
        double m = mtime(it->path().string());
        if(m > best) best = m;
    }
    return best >= 0 ? J(best) : J();
}
double epoch_iso(const J &v) {
    if(!v.is_string()) return -1;
    std::string s = v.get<std::string>();
    struct tm tm = {};
    const char *e = strptime(s.c_str(), "%Y-%m-%dT%H:%M:%S", &tm);
    if(!e) return -1;
    tm.tm_isdst = -1;
    double t = (double)mktime(&tm);
    if(*e == '.') { while(*e && (*e == '.' || std::isdigit((unsigned char)*e))) e++; }
    if(*e == '+' || *e == '-') {                // an offset: the time is that zone's, not local
        int sign = *e == '-' ? -1 : 1, hh = 0, mm = 0;
        if(sscanf(e + 1, "%d:%d", &hh, &mm) >= 1) t = (double)timegm(&tm) - sign * (hh * 3600 + mm * 60);
    } else if(*e == 'Z') t = (double)timegm(&tm);
    return t;
}
std::string hm5(double ts) { return ts > 0 ? fmt_local(ts, "%H:%M") : "-"; }
void fast_gainers_rows(const std::string &main, double now, bool active, std::vector<std::array<std::string, 3>> &res) {
    std::string sip = main + "/var/osa_sip_manager", fg = sip + "/fast_gainers", name = "fast gainers pass";
    J st = read_json(fg + "/state.json");
    double last_ok = epoch_iso(st.value("last_ok", J()));
    if(last_ok < 0 && !st.empty() && !st.contains("ok")) last_ok = epoch_iso(st.value("at", J()));
    std::string err = st.contains("ok") && st["ok"] == false ? otr::py_str(st.value("error", J(""))) : "";
    std::string detail = st.empty() ? "no pass yet" : "last pass " + hm5(epoch_iso(st.value("at", J()))) + (err.empty() ? "" : " FAILED: " + err);
    time_t t = (time_t)now;
    struct tm l;
    localtime_r(&t, &l);
    l.tm_hour = 4; l.tm_min = l.tm_sec = 0; l.tm_isdst = -1;
    double start = (double)mktime(&l);
    int m = 0;
    { struct tm k; localtime_r(&t, &k); m = k.tm_hour * 60 + k.tm_min; }
    bool due = active && m >= 240 && m < 1200 && now - start >= 15 * 60;
    if(last_ok > 0 && now - last_ok <= 15 * 60) { res.push_back({"PASS", name + ": last success " + hm5(last_ok), detail}); return; }
    // the newest SIP run covering the scan (sip_run_start)
    double best = -1;
    J ss = read_json(sip + "/state.json");
    auto take = [&](const J &d) { if(d.is_object() && d.contains("start") && d["start"].is_number()) best = std::max(best, d["start"].get<double>()); };
    for(const char *k : {"run", "external"}) if(ss.contains(k) && ss[k].is_object()) { take(ss[k]); double u = ss.value("updated", 0.0); take(J{{"start", std::min(u, now)}}); }
    if(ss.contains("last") && ss["last"].is_object() && ss["last"].value("result", "") == "ok") take(ss["last"]);
    else { auto h = read_jsonl(sip + "/history.jsonl", 400); for(auto it = h.rbegin(); it != h.rend(); ++it) if(it->is_object() && it->value("result", "") == "ok") { take(*it); break; } }
    if(best > 0 && best <= now + 60 && now - best <= 15 * 60) {
        res.push_back({"PASS", name + ": covered by the SIP run at " + hm5(best), detail + "; the manager skips the pass within every_min of a run start"});
        return;
    }
    std::string what = last_ok > 0 ? "no success since " + hm5(last_ok) : "no successful pass";
    if(due) res.push_back({"FAIL", name + ": " + what + " (over 15 min in 04:00-20:00)", detail + "; see logs/osa_sip_fast_gainers.log"});
    else res.push_back({"INFO", name + ": " + what, detail});
}
void profile_rows(const std::string &root, double, bool active, std::vector<std::array<std::string, 3>> &res) {
    long long floor = 5000;
    std::string fe = envne("OSA_SIP_PROFILE_MIN_ROWS");
    if(!fe.empty() && std::all_of(fe.begin(), fe.end(), ::isdigit)) floor = std::stoll(fe);
    J st = read_json(root + "/var/osa_sip_run_cpp/profile_state.json", J());
    std::string md = fs::is_directory(root + "/var/stock_market_data") || !fs::is_directory(root + "/proc/stock_market_data") ? root + "/var/stock_market_data" : root + "/proc/stock_market_data";
    static const std::regex re(R"(^finviz(?:finance|elite)_profile_stock_table_\d{8}_\d{6}_(\d+)\.csv$)");
    long long nb = -1;
    std::string newest;
    for(auto &p : glob_list(md + "/finviz*_profile_stock_table_*.csv")) {
        std::smatch m;
        std::string b = fs::path(p).filename().string();
        if(std::regex_match(b, m, re) && std::stoll(m[1].str()) > nb) { nb = std::stoll(m[1].str()); newest = p; }
    }
    long long rows;
    std::string detail;
    if(st.is_object() && !st.empty()) {
        std::string tries;
        if(st.contains("tries") && st["tries"].is_array()) for(auto &t : st["tries"]) tries += (tries.empty() ? "" : ", ") + otr::py_str(t.value("kind", J())) + " " + otr::py_str(t.value("rows", J())) + " rows";
        rows = st.contains("rows") && st["rows"].is_number() ? (long long)st["rows"].get<double>() : 0;
        J at = st.value("at", J());
        detail = "download " + (at.is_number() ? hm5(at.get<double>()) : "-") + ": " + tries +
                 (otr::py_truthy(st.value("wide_on", J(false))) && st.value("kind", "") == "narrow" && otr::py_truthy(st.value("ok", J(false))) ? " (narrow fallback)" : "");
    } else if(!newest.empty()) {
        std::ifstream f(newest);
        std::string l;
        rows = -1;
        while(std::getline(f, l)) if(!strip(l).empty()) rows++;
        rows = std::max(0LL, rows);
        detail = "newest table " + fs::path(newest).filename().string();
    } else { res.push_back({"INFO", "Finviz profile: no download recorded", ""}); return; }
    std::string name = "Finviz profile: " + std::to_string(rows) + " rows";
    if(rows >= floor) {
        bool fell = st.is_object() && otr::py_truthy(st.value("wide_on", J(false))) && st.value("kind", "") == "narrow";
        res.push_back({fell ? "WARN" : "PASS", name + (fell ? ": the widened export failed" : ""), detail});
    } else res.push_back({active ? "FAIL" : "WARN", name + ", under " + std::to_string(floor), detail + "; profile fields (float, market cap, short %, sector, earnings) missing"});
}
void finviz_rows(const std::string &main, double now, std::vector<std::array<std::string, 3>> &res) {
    std::string d = main + "/var/osa_sip_run_cpp";
    auto sw = [&](const std::string &part, const char *envname) -> std::pair<bool, std::string> {
        std::string v = otr::lower(strip(envne(envname)));
        if(v == "off" || v == "0" || v == "no") return {false, envname};
        if(v == "on" || v == "1" || v == "yes") return {true, envname};
        if(exists(d + "/finviz_" + part + ".off")) return {false, "finviz_" + part + ".off"};
        if(exists(d + "/finviz_" + part + ".on")) return {true, "finviz_" + part + ".on"};
        return {part == "check", "default"};
    };
    auto feed = sw("picks", "OSA_FINVIZ_PICKS");
    J st = read_json(d + "/finviz_check_state.json");
    J f = st.value("feed", J::object());
    std::string written;
    if(f.contains("written")) { for(auto &x : f["written"]) written += (written.empty() ? "" : ", ") + otr::py_str(x); if(written.empty()) written = "none"; }
    res.push_back({"INFO", "Finviz hot picks feed: " + std::string(feed.first ? "on" : "off") + " (" + feed.second + ")", f.contains("written") ? "last run wrote " + written : ""});
    std::string today = fmt_local(now, "%Y-%m-%d");
    if(st.value("day", "") != today) { res.push_back({"INFO", "Finviz check: no run today", ""}); return; }
    J c = st.value("counts", J::object());
    std::string text;
    for(const char *side : {"gainer", "loser"}) {
        if(!c.contains(side)) continue;
        std::string part;
        for(auto it = c[side].begin(); it != c[side].end(); ++it) if(otr::py_truthy(*it)) part += (part.empty() ? "" : ", ") + it.key() + " " + otr::py_str(*it);
        text += (text.empty() ? "" : "; ") + std::string(side) + "s " + part;
    }
    std::string errs;
    if(st.contains("errors") && st["errors"].is_array()) for(auto &e : st["errors"]) errs += (errs.empty() ? "" : "; ") + otr::py_str(e);
    std::string at = st.value("at", "");
    res.push_back({"INFO", "Finviz check " + (at.size() >= 16 ? at.substr(11, 5) : "") + " (" + otr::py_str(st.value("phase", J())) + "): " + (text.empty() ? "no rows" : text),
                   errs.empty() ? "" : "errors: " + errs});
    if(st.contains("warn") && st["warn"].is_array() && !st["warn"].empty()) {
        std::string w;
        for(auto &t : st["warn"]) w += (w.empty() ? "" : ", ") + otr::py_str(t) + " (" + otr::py_str(st["miss_runs"].value(otr::py_str(t), J())) + ")";
        std::string td = today;
        td.erase(std::remove(td.begin(), td.end(), '-'), td.end());
        res.push_back({"WARN", "Finviz check: tradable top-10 gainer(s) not on our lists 2+ runs in a row: " + w, "see screeners/sip/validation/finviz_check/" + td + ".jsonl"});
    }
}
void key_rows(std::vector<std::array<std::string, 3>> &res) {
    static const std::vector<std::pair<std::string, std::vector<std::string>>> REQ = {
        {"finviz", {"FINVIZ_AUTH_TOKEN"}}, {"news", {"APCA_API_KEY_ID", "APCA_API_SECRET_KEY"}}, {"webull", {"WEBULL_PAPER_APP_KEY", "WEBULL_PAPER_APP_SECRET", "WEBULL_PAPER_ACCOUNT_ID"}}};
    std::string repo = repo_dir(), h = home();
    std::vector<std::string> argv = {"bash", "-c",
                                     ". \"$1/automate/osa_keys.sh\" finviz news webull 2>/dev/null; shift; for v in \"$@\"; do if [ -n \"${!v}\" ]; then echo \"$v set\"; else echo \"$v missing\"; fi; done",
                                     "keys_check", repo};
    for(auto &g : REQ) for(auto &v : g.second) argv.push_back(v);
    std::map<std::string, std::string> env = {{"HOME", h}, {"PATH", "/usr/bin:/bin:" + h + "/bin"}, {"OSA_REPO", repo}, {"LANG", "C"},
                                              {"USER", envne("USER")}, {"LOGNAME", envne("LOGNAME")}};
    auto r = run(argv, 60, &env, true);
    if(r.first == 124 || r.first == 127) { res.push_back({"FAIL", "API keys from the secrets database", "loader did not run"}); return; }
    std::map<std::string, std::string> state;
    std::stringstream ss(r.second);
    std::string l;
    while(std::getline(ss, l)) { auto p = l.find(' '); if(p != std::string::npos) state[l.substr(0, p)] = l.substr(p + 1); }
    for(auto &g : REQ) {
        std::string miss, all;
        for(auto &v : g.second) { if(state[v] != "set") miss += (miss.empty() ? "" : ", ") + v; all += (all.empty() ? "" : ", ") + v; }
        res.push_back({miss.empty() ? "PASS" : "FAIL", "API keys " + g.first + " load from the secrets database", miss.empty() ? all + " set" : "missing: " + miss});
    }
}
// programs replaced under a running OSA process (exe deleted, or the file changed after the start): the osa_prod
// form of the Python version's "holds old code" rows
void program_rows(std::vector<std::array<std::string, 3>> &res) {
    long long btime = 0, hz = sysconf(_SC_CLK_TCK);
    { std::ifstream f("/proc/stat"); std::string l; while(std::getline(f, l)) if(l.rfind("btime", 0) == 0) btime = std::atoll(l.substr(6).c_str()); }
    std::error_code ec;
    for(auto &e : fs::directory_iterator("/proc", ec)) {
        std::string n = e.path().filename().string();
        if(!std::all_of(n.begin(), n.end(), ::isdigit)) continue;
        std::string exe = exe_of(std::stoll(n));
        bool deleted = exe.size() > 10 && exe.compare(exe.size() - 10, 10, " (deleted)") == 0;
        std::string path = deleted ? exe.substr(0, exe.size() - 10) : exe;
        if(path.find("/git/osa_prod/cpp/bin/") == std::string::npos) continue;
        bool ok;
        std::string st = slurp("/proc/" + n + "/stat", ok);
        if(!ok) continue;
        std::stringstream ss(st.substr(st.rfind(')') + 1));
        std::vector<std::string> f;
        std::string w;
        while(ss >> w) f.push_back(w);
        if(f.size() < 20) continue;
        double start = (double)btime + std::atof(f[19].c_str()) / (double)hz;
        std::string base = fs::path(path).filename().string();
        if(deleted) res.push_back({"FAIL", "pid " + n + " " + base + ": its program was replaced after the start (deleted)", "restart it (one manager at a time, between cycles)"});
        else {
            struct stat s2;
            if(stat(path.c_str(), &s2) == 0 && (double)s2.st_ctim.tv_sec > start + 2)
                res.push_back({"FAIL", "pid " + n + " " + base + ": its program changed " + fmt_local((double)s2.st_ctim.tv_sec, "%m/%d %H:%M:%S") + " after its start", "an in-place copy? restart it"});
        }
    }
}
void study_rows(double now, std::vector<std::array<std::string, 3>> &res) {
    std::string root = envne("OSA_STUDY_ROOT", home() + "/osa_data_studies");
    auto files = glob_list(root + "/*/study.json");
    std::sort(files.begin(), files.end());
    for(auto &f : files) {
        J st = read_json(f);
        if(otr::py_truthy(st.value("ended", J()))) continue;
        std::string dir = fs::path(f).parent_path().string(), name = fs::path(dir).filename().string();
        J g = read_json(dir + "/guard.json");
        double started = st.contains("started") && st["started"].is_number() ? st["started"].get<double>() : now;
        double age = now - started;
        std::string state = g.value("state", "?");
        if(state == "exited" || state == "stopped") continue;
        std::vector<std::string> p;
        if(age > 6 * 3600) p.push_back("running over 6 h");
        if(!otr::py_truthy(g.value("limited", J(false)))) p.push_back("NOT limited (cgroup cpu/memory/pids)");
        double checked = g.contains("checked") && g["checked"].is_number() ? g["checked"].get<double>() : 0;
        if(now - checked > 120) p.push_back("guard not updating (unguarded? osa_study.sh stop " + name + ")");
        double mem = g.contains("mem_bytes") && g["mem_bytes"].is_number() ? g["mem_bytes"].get<double>() : 0;
        std::string text = "study " + name + ": " + state + ", cpu " + otr::py_str(g.value("cpu_pct", J("?"))) + "%, mem " + std::to_string((long long)mem / 1048576) +
                           "M, age " + age_text(J(age)) + " (" + otr::py_str(st.value("backend", J("?"))) + ", " + otr::py_str(st.value("cpus", J("?"))) + " cpus, " +
                           otr::py_str(st.value("memory", J("?"))) + ")";
        std::string pj;
        for(auto &x : p) pj += (pj.empty() ? "" : "; ") + x;
        res.push_back({p.empty() ? "INFO" : "WARN", text, pj});
    }
}
std::vector<std::array<std::string, 3>> run_checks(double now, bool keys) {
    std::string main = main_data(), repo = repo_dir();
    bool trading = trading_window(now);
    std::vector<std::array<std::string, 3>> res;
    auto add = [&](bool ok, const std::string &n, const std::string &d = "", bool warn = true, bool info = false) {
        res.push_back({info ? "INFO" : ok ? "PASS" : warn ? "WARN" : "FAIL", n, d});
    };
    for(auto &c : cores("--all")) {
        J st = core_stats(c, now);
        if(st["off"].get<bool>()) { add(true, "core " + c.name + ": off (managers.off)", "", true, true); continue; }
        for(const char *k : {"trader_manager", "sip_manager"}) {
            bool ok = !st[k]["pid"].is_null();
            std::string kn = k;
            std::replace(kn.begin(), kn.end(), '_', ' ');
            add(ok || !trading, "core " + c.name + ": " + kn + " running", ok ? "" : "not running");
        }
        J hb = st["trader_manager"]["heartbeat_age"];
        if(!st["trader_manager"]["pid"].is_null()) add(hb.is_number() && hb.get<double>() <= 180, "core " + c.name + ": trader manager heartbeat " + age_text(hb));
        J rc = st["cycles"]["last_rc"];
        if(!rc.is_null() && rc != 0) add(false, "core " + c.name + ": last cycle rc " + otr::py_str(rc), otr::py_str(st["cycles"]["last"]));
    }
    std::string day = fmt_local(now, "%Y-%m-%d");
    struct Feed { std::string label, dir, suffix, file; bool rec; double limit; };
    std::vector<Feed> feeds = {
        {"SIP bars (var/osa_sip/cache)", main + "/var/osa_sip/cache", "", "", true, 900},
        {"SIP day trade list", "", "", main + "/screeners/sip/reports/sip_daytrade_top10.csv", false, 900},
        {"Webull quotes (screeners/sip/quotes)", "", "", main + "/screeners/sip/quotes/" + day + ".csv", false, 900},
        {"Alpaca gainers scan (screeners/sip/gainers, the cockpit)", "", "", main + "/screeners/sip/gainers/alpaca_gainers.json", false, 900},
        {"news database (db/news/store)", main + "/db/news/store", ".jsonl", "", true, 1800}};
    for(auto &f : feeds) {
        J m = newest_mtime(f.dir, f.suffix, f.rec, f.file);
        J age = m.is_null() ? J() : J(now - m.get<double>());
        add(!trading || (age.is_number() && age.get<double>() <= f.limit), f.label + " " + age_text(age) + " old", trading ? "over " + age_text(J(f.limit)) + " in trading hours" : "");
    }
    engine_checks(main, now, trading, res);
    finviz_rows(main, now, res);
    fast_gainers_rows(main, now, trading, res);
    profile_rows(main, now, trading, res);
    if(keys) key_rows(res);
    auto ts = run({"timedatectl", "show", "-p", "NTPSynchronized", "--value"}, 10);
    if(ts.first == 127 || ts.first == 124) add(true, "clock: timedatectl not available", "", true, true);
    else { std::string s = strip(ts.second); add(s == "yes", "clock synchronized (NTP)", s.empty() ? "unknown" : s); }
    struct statvfs v;
    if(statvfs(main.c_str(), &v) == 0 && v.f_blocks) {
        double pct = 100.0 * (double)(v.f_blocks - v.f_bfree) / (double)v.f_blocks;
        add(pct < 85, pf("disk %s %.0f%% used", main.c_str(), pct), "over 85%");
    }
    auto ct = run({"crontab", "-l"}, 10);
    std::string crontab = ct.first == 0 ? ct.second : "";
    long long paused = 0;
    { std::stringstream ss(crontab); std::string l; while(std::getline(ss, l)) if(l.rfind("#OSA_PAUSED", 0) == 0) paused++; }
    add(!paused, "crontab: no OSA_PAUSED line", std::to_string(paused) + " paused line(s)");
    // the scheduled steps: osa_scheduled_steps status --json (the same rows as the Python status_rows)
    auto sr = run({repo + "/cpp/bin/osa_scheduled_steps", "status", "--json"}, 30);
    J sd;
    if(sr.first == 0 && reg::loads(sr.second, sd) && sd.contains("rows") && sd["rows"].is_array())
        for(auto &r : sd["rows"]) res.push_back({otr::py_str(r["level"]), otr::py_str(r["check"]), otr::py_str(r.value("detail", J("")))});
    else add(true, "scheduled steps: not read (osa_scheduled_steps status rc " + std::to_string(sr.first) + ")", "", true, true);
    {
        // the live switches (trading/live_switches.json, 12/10/2026): report only
        std::string live;
        J sw;
        std::ifstream swf(main + "/trading/live_switches.json");
        std::stringstream sws;
        sws << swf.rdbuf();
        if(swf && reg::loads(sws.str(), sw) && sw.is_object() && sw.contains("switches") && sw["switches"].is_object())
            for(auto it = sw["switches"].begin(); it != sw["switches"].end(); ++it)
                if(it.value().is_object() && it.value().contains("live") && it.value()["live"].is_string() && it.value()["live"] != J("off"))
                    live += (live.empty() ? "" : ", ") + it.key() + " " + it.value()["live"].get<std::string>();
        add(true, "live switches: " + (live.empty() ? std::string("all off") : live) + " (report only)", "", true, true);
    }
    std::string state = main + "/var/osa_update";
    for(auto &p : std::vector<std::pair<std::string, std::string>>{{"paused", "osa_update.sh stop: cron paused"}, {"stopped.list", "jobs waiting for start"},
                                                                    {"engine.stopped", "core engine stopped by osa_update.sh, waiting for start"}}) {
        struct stat s;
        std::string f = state + "/" + p.first;
        if(stat(f.c_str(), &s) == 0 && s.st_size > 0) {
            double age = now - (double)s.st_mtim.tv_sec;
            add(age < 1800, p.second + " for " + age_text(J(age)), "a stuck stop? osa_update.sh status / start");
        }
    }
    for(auto &p : glob_list(state + "/core_update.*")) {
        double age = now - mtime(p);
        add(age < 900, "core-update " + p.substr(p.rfind('.') + 1) + " running for " + age_text(J(age)), "interrupted? see osa_update.sh --help (CORE UPDATE)");
    }
    program_rows(res);
    study_rows(now, res);
    return res;
}

// ---- params
std::string short_text(const J &v, size_t w) {
    std::string t = v.is_string() ? v.get<std::string>() : otr::dumps_compact(v);
    return t.size() <= w ? t : t.substr(0, w - 3) + "...";
}
// {key: value} of a settings file, '_' comment keys left out (hot_reload.flat)
void flat_into(const J &d, const std::string &, J &out) {
    for(auto it = d.begin(); it != d.end(); ++it) if(!it.key().empty() && it.key()[0] != '_') out[it.key()] = *it;
}
J read_values(const std::string &path) {
    J d = read_json(path, J());
    J out = J::object();
    if(d.is_object()) flat_into(d, "", out);
    return out;
}
J effective_params(const std::string &root, std::string &path) {
    otr::settings::TradePaths tp{root, "webull"};
    path = tp.settings_source("paper");
    J fv = read_values(path);
    J defaults;
    reg::loads(otr::settings::DEFAULTS_JSON, defaults);
    J out = J::object();
    std::string rel = fs::path(path).lexically_relative(root).string();
    for(auto it = defaults.begin(); it != defaults.end(); ++it)
        out[it.key()] = fv.contains(it.key()) ? J{{"value", fv[it.key()]}, {"source", rel}} : J{{"value", *it}, {"source", "default"}};
    return out;
}
int params(const std::string &which, bool diff_only, bool as_json) {
    std::string main = main_data(), mp;
    J prod = effective_params(main, mp);
    J rows = J::array();
    for(auto &c : cores(which)) {
        std::string path;
        J eff = effective_params(c.root, path);
        J info = {{"core", c.name}, {"file", path}, {"params_version", eff.contains("params_version") ? eff["params_version"]["value"] : J()}, {"params", J::object()}};
        for(auto it = eff.begin(); it != eff.end(); ++it) {
            J mv = prod.contains(it.key()) ? prod[it.key()]["value"] : J();
            bool differs = reg::dumps((*it)["value"]) != reg::dumps(mv);
            if(diff_only && (c.production || !differs)) continue;
            J v = *it;
            v["main"] = mv;
            v["differs"] = differs;
            info["params"][it.key()] = v;
        }
        std::string ecore = c.production ? "main" : c.name, ed = engine_root(main) + "/" + ecore;
        if(fs::is_directory(ed)) {
            J st = read_json(ed + "/status.json");
            J vals = read_values(ed + "/params.json"), ep = J::object();
            for(auto it = vals.begin(); it != vals.end(); ++it) ep[it.key()] = {{"value", *it}, {"source", "params.json"}};
            info["engine"] = {{"engine_core", ecore}, {"file", ed + "/params.json"}, {"running_version", st.value("params_version", J())},
                              {"error", st.value("params_error", J(""))}, {"unknown_keys", st.value("params_unknown_keys", J::array())}, {"effect", "HOT - the next pass"}, {"params", ep}};
        }
        rows.push_back(info);
    }
    if(as_json) { std::printf("%s\n", reg::dumps(rows).c_str()); return 0; }
    for(auto &r : rows) {
        std::printf("core %s  %s  version %s\n", otr::py_str(r["core"]).c_str(), otr::py_str(r["file"]).c_str(), otr::py_str(r["params_version"]).c_str());
        for(auto it = r["params"].begin(); it != r["params"].end(); ++it) {
            const J &v = *it;
            std::printf("  %-36s %-28s %-40s%s\n", it.key().c_str(), short_text(v["value"], 28).c_str(), otr::py_str(v["source"]).c_str(),
                        v["differs"].get<bool>() ? ("  main: " + short_text(v["main"], 30)).c_str() : "");
        }
        if(r.contains("engine")) {
            const J &e = r["engine"];
            std::printf("  core engine (%s): %s  version in use %s  every key %s%s\n", otr::py_str(e["engine_core"]).c_str(), otr::py_str(e["file"]).c_str(),
                        otr::py_str(e["running_version"]).c_str(), otr::py_str(e["effect"]).c_str(), otr::py_truthy(e["error"]) ? ("  REFUSED: " + otr::py_str(e["error"])).c_str() : "");
            for(auto it = e["params"].begin(); it != e["params"].end(); ++it) std::printf("    %-34s %-28s %s\n", it.key().c_str(), short_text((*it)["value"], 28).c_str(), otr::py_str((*it)["source"]).c_str());
            if(e["params"].empty()) std::printf("    (no params file: the built-in rules, osa_core_engine.sh params %s --show)\n", otr::py_str(e["engine_core"]).c_str());
        }
    }
    return 0;
}

// ---- jobs: every OSA process (either repo's automate scripts, cpp/bin programs and Python modules)
std::vector<J> jobs(double now) {
    long long btime = 0, hz = sysconf(_SC_CLK_TCK);
    { std::ifstream f("/proc/stat"); std::string l; while(std::getline(f, l)) if(l.rfind("btime", 0) == 0) btime = std::atoll(l.substr(6).c_str()); }
    static const std::set<std::string> LONG = {"osa_sip_manager", "osa_sip_trader_manager", "osa_news_manager", "osa_sip_regression_manager", "osa_hold_manager",
                                               "osa_news_hot", "osa_news_db", "osa_ingest", "osa_repl_mux", "osa_market", "osa_market_feed", "osa_core_eval",
                                               "osa_sip_manager.py", "osa_sip_trader_manager.py", "osa_news_manager.py", "osa_sip_regression_manager.py"};
    static const std::set<std::string> ENGINE = {"osa_market", "osa_market_feed", "osa_core_eval"};
    std::vector<J> out;
    std::error_code ec;
    pid_t me = getpid();
    for(auto &e : fs::directory_iterator("/proc", ec)) {
        std::string n = e.path().filename().string();
        if(!std::all_of(n.begin(), n.end(), ::isdigit) || std::stoll(n) == me) continue;
        std::string c = cmdline(std::stoll(n));
        if(c.find("/git/osa_prod/") == std::string::npos && c.find("/git/osa_public/") == std::string::npos) continue;
        std::vector<std::string> argv;
        std::string cur;
        for(char ch : c) { if(ch == '\0') { argv.push_back(cur); cur.clear(); } else cur += ch; }
        if(!cur.empty()) argv.push_back(cur);
        if(argv.empty()) continue;
        std::string script;
        size_t idx = 0;
        for(size_t i = 0; i < argv.size() && i < 3; i++) {
            std::string b = fs::path(argv[i]).filename().string();
            bool sc = (b.size() > 3 && (b.compare(b.size() - 3, 3, ".sh") == 0 || b.compare(b.size() - 3, 3, ".py") == 0)) || argv[i].find("/cpp/bin/") != std::string::npos;
            if(sc) { script = b; idx = i; break; }
        }
        if(script.empty()) continue;
        if(argv[0].find("flock") != std::string::npos || fs::path(argv[0]).filename() == "sh") continue;
        bool osa_prod = c.find("/git/osa_prod/") != std::string::npos;
        std::string cls = ENGINE.count(script) ? "engine daemon" : LONG.count(script) ? "long-running" :
                          std::find(SAFE_ABORT.begin(), SAFE_ABORT.end(), script) != SAFE_ABORT.end() ? "safe-to-abort" : "must-finish";
        std::string core = "public";
        for(size_t i = 0; i + 1 < argv.size(); i++) if(argv[i] == "--core") core = argv[i + 1];
        std::string args;
        for(size_t i = idx + 1; i < argv.size(); i++) args += (args.empty() ? "" : " ") + argv[i];
        bool ok;
        std::string st = slurp("/proc/" + n + "/stat", ok);
        J age;
        if(ok) {
            std::stringstream ss(st.substr(st.rfind(')') + 1));
            std::vector<std::string> f;
            std::string w;
            while(ss >> w) f.push_back(w);
            if(f.size() >= 20) age = (long long)std::llround(now - ((double)btime + std::atof(f[19].c_str()) / (double)hz));
        }
        out.push_back({{"pid", std::stoll(n)}, {"kind", osa_prod ? "osa_prod" : "osa_public"}, {"script", script}, {"core", core}, {"args", args.substr(0, 120)}, {"age_sec", age}, {"class", cls}});
    }
    for(auto &c : cores("--all")) {
        std::vector<std::string> states = glob_list(c.root + "/var/osa_sip_trader_manager/*/state.json");
        states.push_back(c.root + "/var/osa_sip_manager/state.json");
        for(auto &d : states) {
            J st = read_json(d);
            J ch = st.contains("child") && st["child"].is_object() ? st["child"] : st.contains("run") && st["run"].is_object() ? st["run"] : J();
            if(ch.is_null() || otr::py_truthy(st.value("stopped", J(false))) || !ch.contains("start") || !ch["start"].is_number()) continue;
            std::string what = otr::py_str(ch.contains("kind") ? ch["kind"] : ch.value("profile", J(""))) + " (" + otr::py_str(ch.value("reason", J(""))) + ")";
            out.push_back({{"pid", ch.value("pid", J())}, {"core", c.name}, {"kind", "manager child"}, {"script", fs::path(d).parent_path().filename().string()},
                           {"args", what}, {"age_sec", (long long)std::llround(now - ch["start"].get<double>())}, {"class", "running now"}});
        }
    }
    std::sort(out.begin(), out.end(), [](const J &a, const J &b) {
        if(a["core"] != b["core"]) return otr::py_str(a["core"]) < otr::py_str(b["core"]);
        return (a["age_sec"].is_number() ? a["age_sec"].get<double>() : 0) > (b["age_sec"].is_number() ? b["age_sec"].get<double>() : 0);
    });
    return out;
}

// settings-check FILE [KEY=VALUE ...]: the preflight's paper settings rows (LEVEL<TAB>detail): the file parses as an
// object, every key is a trade setting (the C++ defaults table; '_' comments allowed), each expected value matches
int settings_check(const std::string &path, const std::vector<std::string> &expects) {
    bool ok;
    std::string t = slurp(path, ok);
    J data;
    if(!ok) { std::printf("FAIL\tnot readable: %s\n", path.c_str()); return 0; }
    if(!reg::loads(t, data)) { std::printf("FAIL\tnot readable: not JSON\n"); return 0; }
    if(!data.is_object()) { std::printf("FAIL\tnot a JSON object\n"); return 0; }
    J defaults;
    reg::loads(otr::settings::DEFAULTS_JSON, defaults);
    std::vector<std::string> unknown;
    for(auto it = data.begin(); it != data.end(); ++it) if(!defaults.contains(it.key()) && (it.key().empty() || it.key()[0] != '_')) unknown.push_back(it.key());
    std::sort(unknown.begin(), unknown.end());
    if(!unknown.empty()) {
        std::string u;
        for(size_t i = 0; i < unknown.size() && i < 8; i++) u += (i ? ", " : "") + unknown[i];
        std::printf("FAIL\tunknown key(s): %s\n", u.c_str());
    }
    for(auto &x : expects) {
        auto eqp = x.find('=');
        std::string k = x.substr(0, eqp), v = eqp == std::string::npos ? "" : x.substr(eqp + 1);
        J want;
        if(!reg::loads(v, want)) want = v;
        J got = data.contains(k) ? data[k] : J("<missing>");
        bool same = otr::dumps_compact(got) == otr::dumps_compact(want);
        std::printf("%s\t%s = %s%s\n", same ? "PASS" : "FAIL", k.c_str(), otr::dumps_compact(got).c_str(), same ? "" : (" (expected " + otr::dumps_compact(want) + ")").c_str());
    }
    if(unknown.empty()) std::printf("PASS\t%zu key(s), all in the settings catalog\n", data.size());
    return 0;
}

// settings-migrate FILE --dry-run|--run: the old quota keys (OLD_QUOTA, OLD_QUOTA_*) renamed to DEV's spelling
// (personal_quota, personal_quota_*) in one settings file. Only the top level keys are renamed, in the file's own text
// (its order, layout and values stay as written); the result must parse to the same settings under the new names.
// A file that already has a new name next to its old one is refused. Exit 0 done (or nothing to do), 1 refused or
// failed, 64 bad options. --dry-run prints the renames and writes nothing.
const std::string OLD_QUOTA = std::string("doug") + "g_quota";       // the old prefix (spelled out once, here)
const std::string NEW_QUOTA = "personal_quota";
int settings_migrate(const std::string &path, bool run) {
    bool ok;
    std::string t = slurp(path, ok);
    J data;
    if(!ok) { std::printf("FAIL\tnot readable: %s\n", path.c_str()); return 1; }
    if(!reg::loads(t, data) || !data.is_object()) { std::printf("FAIL\tnot a JSON object: %s\n", path.c_str()); return 1; }
    std::map<std::string, std::string> renames;
    for(auto it = data.begin(); it != data.end(); ++it) {
        const std::string &k = it.key();
        if(k.compare(0, OLD_QUOTA.size(), OLD_QUOTA) != 0) continue;
        std::string rest = k.substr(OLD_QUOTA.size());
        if(!rest.empty() && rest[0] != '_') continue;
        renames[k] = NEW_QUOTA + rest;
    }
    if(renames.empty()) { std::printf("PASS\t%s: no old quota keys, nothing to do\n", path.c_str()); return 0; }
    for(auto &r : renames)
        if(data.contains(r.second)) { std::printf("FAIL\t%s has both %s and %s: fix it by hand\n", path.c_str(), r.first.c_str(), r.second.c_str()); return 1; }
    // rename in the text: a key is a quoted name followed by ':' (a string value is never followed by one); the
    // re-parse below proves only the top level keys moved
    std::string out;
    size_t n = 0, at = 0;
    std::regex key_rx("\"(" + OLD_QUOTA + "(_[A-Za-z0-9_]*)?)\"(\\s*:)");
    for(auto m = std::sregex_iterator(t.begin(), t.end(), key_rx); m != std::sregex_iterator(); ++m) {
        std::string k = (*m)[1].str();
        out += t.substr(at, (size_t)m->position() - at);
        if(renames.count(k)) { out += "\"" + renames[k] + "\"" + (*m)[3].str(); n++; }
        else out += m->str();
        at = (size_t)(m->position() + m->length());
    }
    out += t.substr(at);
    J back, want = J::object();
    for(auto it = data.begin(); it != data.end(); ++it) want[renames.count(it.key()) ? renames[it.key()] : it.key()] = it.value();
    if(!reg::loads(out, back) || otr::dumps_compact(back) != otr::dumps_compact(want) || n != renames.size()) {
        std::printf("FAIL\t%s: the renamed text does not read back as the same settings (nothing written)\n", path.c_str());
        return 1;
    }
    for(auto &r : renames) std::printf("%s\t%s -> %s\n", run ? "RENAME" : "WOULD", r.first.c_str(), r.second.c_str());
    if(!run) { std::printf("PASS\t%s: %zu key(s) to rename (dry run: nothing written; --run writes it)\n", path.c_str(), renames.size()); return 0; }
    struct stat sb{};
    bool have_mode = ::stat(path.c_str(), &sb) == 0;
    std::string bak = path + ".bak_before_settings_migrate", tmp = path + ".settings_migrate.tmp";
    auto write_all = [](const std::string &p, const std::string &text) {
        std::ofstream f(p, std::ios::binary | std::ios::trunc);
        f << text;
        f.close();
        return bool(f);
    };
    std::error_code ec;
    if(std::filesystem::exists(bak, ec)) { std::printf("FAIL\t%s exists: an earlier migration's copy (nothing written)\n", bak.c_str()); return 1; }
    if(!write_all(bak, t)) { std::printf("FAIL\tcannot write %s (nothing changed)\n", bak.c_str()); return 1; }
    if(!write_all(tmp, out)) { std::remove(tmp.c_str()); std::printf("FAIL\tcannot write %s (nothing changed)\n", tmp.c_str()); return 1; }
    if(have_mode) ::chmod(tmp.c_str(), sb.st_mode & 07777);
    if(std::rename(tmp.c_str(), path.c_str()) != 0) { std::remove(tmp.c_str()); std::printf("FAIL\tcannot replace %s (nothing changed)\n", path.c_str()); return 1; }
    std::printf("PASS\t%s: %zu key(s) renamed (old file kept as %s)\n", path.c_str(), renames.size(), bak.c_str());
    return 0;
}

int usage() {
    std::fprintf(stderr, "usage: osa_ctl.sh stats [--core NAME | --all] [--json] | params [--core NAME] [--diff] [--json] | check [--json] [--no-keys] | jobs [--json] | finviz-status [--json] | settings-check FILE [KEY=VALUE ...] | settings-migrate FILE --dry-run|--run\n");
    return 64;
}
}  // namespace

int main(int argc, char **argv) {
    if(envne("TZ").empty()) setenv("TZ", "America/New_York", 1);
    tzset();
    if(argc < 2) return usage();
    if(std::string(argv[1]) == "settings-check" && argc >= 3) return settings_check(argv[2], std::vector<std::string>(argv + 3, argv + argc));
    if(std::string(argv[1]) == "settings-migrate") {
        if(argc != 4 || (std::string(argv[3]) != "--dry-run" && std::string(argv[3]) != "--run")) return usage();
        return settings_migrate(argv[2], std::string(argv[3]) == "--run");
    }
    std::string cmd = argv[1], core;
    bool as_json = false, all = false, diff = false, keys = true;
    for(int i = 2; i < argc; i++) {
        std::string a = argv[i];
        if(a == "--json") as_json = true;
        else if(a == "--all") all = true;
        else if(a == "--diff") diff = true;
        else if(a == "--no-keys") keys = false;
        else if(a == "--core" && i + 1 < argc) core = argv[++i];
        else return usage();
    }
    if(all && !core.empty()) return usage();
    double now = real_now();
    try {
        if(cmd == "stats") {
            std::vector<J> rows;
            for(auto &c : cores(core)) rows.push_back(core_stats(c, now));
            if(as_json) { J a = J::array(); for(auto &r : rows) a.push_back(r); std::printf("%s\n", reg::dumps(a).c_str()); }
            else print_stats(rows);
            return 0;
        }
        if(cmd == "params") return params(core, diff, as_json);
        if(cmd == "check") {
            auto res = run_checks(now, keys);
            if(as_json) {
                J a = J::array();
                for(auto &r : res) a.push_back({{"level", r[0]}, {"check", r[1]}, {"detail", r[2]}});
                std::printf("%s\n", reg::dumps(a).c_str());
            } else {
                for(auto &r : res) std::printf("%-4s  %s%s\n", r[0].c_str(), r[1].c_str(), (!r[2].empty() && (r[0] == "WARN" || r[0] == "FAIL")) ? (": " + r[2]).c_str() : "");
                int p = 0, w = 0, f = 0;
                for(auto &r : res) { if(r[0] == "PASS") p++; else if(r[0] == "WARN") w++; else if(r[0] == "FAIL") f++; }
                std::printf("== %d pass, %d warn, %d fail\n", p, w, f);
            }
            for(auto &r : res) if(r[0] == "WARN" || r[0] == "FAIL") return 1;
            return 0;
        }
        if(cmd == "finviz-status") {                // finviz_picks.status / main: "LEVEL name  detail" or the rows as JSON
            std::vector<std::array<std::string, 3>> res;
            finviz_rows(main_data(), now, res);
            if(as_json) {
                J a = J::array();
                for(auto &r : res) a.push_back(J::array({r[0], r[1], r[2]}));
                std::printf("%s\n", otr::dumps_compact(a).c_str());          // json.dumps(rows)
            } else
                for(auto &r : res) std::printf("%-5s %s  %s\n", r[0].c_str(), r[1].c_str(), r[2].c_str());
            for(auto &r : res) if(r[0] == "WARN") return 1;
            return 0;
        }
        if(cmd == "jobs") {
            auto rows = jobs(now);
            if(as_json) { J a = J::array(); for(auto &r : rows) a.push_back(r); std::printf("%s\n", reg::dumps(a).c_str()); return 0; }
            for(auto &r : rows)
                std::printf("%-12s %-7s %7s  %-14s %-16s %s %s\n", otr::py_str(r["core"]).c_str(), r["pid"].is_null() ? "-" : otr::py_str(r["pid"]).c_str(),
                            age_text(r["age_sec"]).c_str(), otr::py_str(r["class"]).c_str(), otr::py_str(r["kind"]).c_str(), otr::py_str(r["script"]).c_str(),
                            otr::py_str(r["args"]).c_str());
            if(rows.empty()) std::printf("(no OSA process running)\n");
            return 0;
        }
    } catch(const std::exception &e) {
        std::fprintf(stderr, "ERROR - %s\n", e.what());
        return 1;
    }
    return usage();
}
