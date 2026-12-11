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
// osa_proc_check: the SIP process checker in C++ for osa_prod (the production twin of osa_public's
// python/osa_sip/osa_sip/proc_check.py): did the SIP processing of a day run the way the schedule says? One row per
// check (date, time, category, check, status, detail; PASS / FAIL / ERROR / WARN / NO IMPACT / INFO), from the SIP
// manager's history / config / log, every run's own log, the cron jobs, the trader / news managers, the archive and
// the logs. Writes under --out (default $OSAproc/admin/osa_process_checking/sip):
//   sip_process_check_<YYYYmmdd>.csv / .txt, sip_process_runs_<YYYYmmdd>.csv, sip_process_check_<YYYYmmdd>.png,
//   sip_process_check_index.json (the checked days, newest first: the website reads it)
//
//   osa_proc_check [--date YYYY-MM-DD|today|yesterday] [--days N] [--out DIR] [--color auto|always|never] [--quiet]
//                  [--no-png] [--keep-days N] [--crontab FILE] [--now "YYYY-MM-DD HH:MM[:SS]"]
// Exit 0 no ERROR / FAIL day, 1 an ERROR / FAIL day, 64 bad options.
// ----------------------------------------------------------- //
#include <fcntl.h>
#include <glob.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/wait.h>
#include <unistd.h>
#include <zlib.h>

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iostream>
#include <map>
#include <optional>
#include <regex>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "market_calendar.h"
#include "hold_manager.h"
#include "mgr_core.h"
#include "sip_manager.h"
#include "trader_manager.h"
#include <cairo.h>

namespace pc {
using osam::json;
namespace fs = std::filesystem;

const char *PASS = "PASS", *FAIL = "FAIL", *ERROR = "ERROR", *WARN = "WARN", *NOIMPACT = "NO IMPACT", *INFO = "INFO";
const std::vector<std::string> STATUSES = {"FAIL", "ERROR", "WARN", "NO IMPACT", "INFO", "PASS"};
int severity(const std::string &s) {
    if(s == "NO IMPACT") return 1;
    if(s == "WARN") return 2;
    if(s == "ERROR") return 3;
    if(s == "FAIL") return 4;
    return 0;
}
const std::vector<std::string> CATEGORIES = {"manager", "schedule", "runs", "run log", "cron", "news", "archive", "logs"};
const int DEFAULT_CANDIDATES = 50, DEFAULT_GAINERS = 40, DEFAULT_KEEP_RUNS = 60;
struct CronJob { std::string name, script, at; bool weekdays; std::string log, arg; };
const std::vector<CronJob> CRON_JOBS = {
    {"validate", "osa_sip_validate.sh", "05:32", true, "osa_sip_validate_", ""},
    {"archive", "osa_archive.sh", "20:30", false, "osa_archive_", ""},
    {"log rotate", "osa_log_rotate.sh", "01:10", false, "osa_log_rotate_", "rotate"},
    {"log purge", "osa_log_rotate.sh", "01:40", false, "osa_log_purge_", "purge"}};

std::string pf(const char *f, ...) {
    char b[8192];
    va_list ap;
    va_start(ap, f);
    vsnprintf(b, sizeof b, f, ap);
    va_end(ap);
    return b;
}
std::string hm(double ts) { return ts ? osam::strftime_local(ts, "%H:%M:%S") : ""; }
std::string hm5(double ts) { return hm(ts).substr(0, 5); }
std::string mins(double sec) { return pf("%.1f min", sec / 60); }
std::string envne(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? std::string(v) : d; }
double jnum(const json &o, const char *k, double d = 0) {
    if(!o.is_object() || !o.contains(k)) return d;
    const json &v = o[k];
    if(v.is_number()) return v.get<double>();
    if(v.is_boolean()) return v.get<bool>() ? 1 : 0;
    return d;
}
std::string jstr(const json &o, const char *k, const std::string &d = "") {
    if(!o.is_object() || !o.contains(k) || o[k].is_null()) return d;
    return o[k].is_string() ? o[k].get<std::string>() : o[k].dump();
}
// Python str() of a JSON value in an f-string: None, True/False, ints without .0, strings plain
std::string pystr(const json &v) {
    if(v.is_null()) return "None";
    if(v.is_boolean()) return v.get<bool>() ? "True" : "False";
    if(v.is_string()) return v.get<std::string>();
    if(v.is_number_integer()) return std::to_string(v.get<long long>());
    if(v.is_number_float()) {
        double d = v.get<double>();
        char b[64];
        snprintf(b, sizeof b, "%.17g", d);
        std::string s = b;
        for(int p = 1; p <= 17; p++) { snprintf(b, sizeof b, "%.*g", p, d); if(std::strtod(b, nullptr) == d) { s = b; break; } }
        if(s.find_first_of(".en") == std::string::npos) s += ".0";
        return s;
    }
    return v.dump();
}
std::string jget(const json &o, const char *k) { return o.is_object() && o.contains(k) ? pystr(o[k]) : "None"; }

std::optional<double> stamp_time(const std::string &name) {
    static const std::regex re(R"(_(\d{8})_(\d{6})\.)");
    std::smatch m;
    std::string b = fs::path(name).filename().string();
    if(!std::regex_search(b, m, re)) return std::nullopt;
    struct tm tm = {};
    std::string s = m[1].str() + m[2].str();
    if(!strptime(s.c_str(), "%Y%m%d%H%M%S", &tm)) return std::nullopt;
    tm.tm_isdst = -1;
    return (double)mktime(&tm);
}
std::string read_text(const std::string &path) {
    if(path.size() > 3 && path.compare(path.size() - 3, 3, ".gz") == 0) {
        gzFile g = gzopen(path.c_str(), "rb");
        if(!g) return "";
        std::string out;
        char buf[65536];
        int n;
        while((n = gzread(g, buf, sizeof buf)) > 0) out.append(buf, (size_t)n);
        gzclose(g);
        return out;
    }
    bool ok;
    return osam::read_text(path, &ok);
}
std::vector<std::string> lines_of(const std::string &t) {
    std::vector<std::string> out;
    std::string cur;
    for(size_t i = 0; i < t.size(); i++) {
        char c = t[i];
        if(c == '\n' || c == '\r') { out.push_back(cur); cur.clear(); if(c == '\r' && i + 1 < t.size() && t[i + 1] == '\n') i++; }
        else cur += c;
    }
    if(!cur.empty()) out.push_back(cur);
    return out;
}
std::string human_bytes(double n) {
    const char *u[] = {"B", "KB", "MB", "GB"};
    for(int i = 0; i < 4; i++) {
        if(n < 1024 || i == 3) return i == 0 ? pf("%.0f %s", n, u[i]) : pf("%.1f %s", n, u[i]);
        n /= 1024.0;
    }
    return pf("%.1f TB", n);
}
std::pair<double, long long> tree_size(const std::string &path) {
    double total = 0;
    long long count = 0;
    std::error_code ec;
    for(auto it = fs::recursive_directory_iterator(path, fs::directory_options::skip_permission_denied, ec); it != fs::recursive_directory_iterator(); it.increment(ec)) {
        if(ec) break;
        struct stat st;
        if(!it->is_directory(ec) && lstat(it->path().c_str(), &st) == 0) { total += st.st_size; count++; }
    }
    return {total, count};
}
std::vector<std::string> globv(const std::string &pat) {
    std::vector<std::string> out;
    glob_t g;
    if(glob(pat.c_str(), 0, nullptr, &g) == 0) for(size_t i = 0; i < g.gl_pathc; i++) out.push_back(g.gl_pathv[i]);
    globfree(&g);
    return out;
}
bool exists(const std::string &p) { struct stat st; return stat(p.c_str(), &st) == 0; }
double mtime(const std::string &p) { auto m = osam::mtime(p); return m ? *m : 0; }
std::vector<std::string> split_ws(const std::string &s) { std::vector<std::string> f; std::stringstream ss(s); std::string w; while(ss >> w) f.push_back(w); return f; }
bool isdigits(const std::string &s) { return !s.empty() && std::all_of(s.begin(), s.end(), ::isdigit); }
std::string strip(const std::string &s) {
    size_t a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
    return a == std::string::npos ? "" : s.substr(a, b - a + 1);
}
std::pair<int, std::string> run(const std::vector<std::string> &argv, double timeout, const std::map<std::string, std::string> *env = nullptr, bool clear = false) {
    int p[2];
    if(pipe(p) != 0) return {127, ""};
    pid_t pid = fork();
    if(pid == 0) {
        setsid();
        dup2(p[1], 1);
        int dn = open("/dev/null", O_RDWR);
        if(dn >= 0) { dup2(dn, 0); dup2(dn, 2); }
        close(p[0]); close(p[1]);
        if(clear) clearenv();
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
    double t0 = osam::wall_now();
    int status = 0;
    while(true) {
        ssize_t n = read(p[0], buf, sizeof buf);
        if(n > 0) { out.append(buf, (size_t)n); continue; }
        if(waitpid(pid, &status, WNOHANG) == pid) { while((n = read(p[0], buf, sizeof buf)) > 0) out.append(buf, (size_t)n); break; }
        if(osam::wall_now() - t0 > timeout) { kill(-pid, SIGKILL); waitpid(pid, &status, 0); close(p[0]); return {124, ""}; }
        usleep(20000);
    }
    close(p[0]);
    return {WIFEXITED(status) ? WEXITSTATUS(status) : 127, out};
}

struct Row { std::string date, time, category, check, status, detail; double ts = 0; };

class Checker {
public:
    osam::Date day;
    double now, day_start, day_end;
    std::string data_dir, logs, repo;
    osam::Files files;
    json config;
    std::optional<std::vector<std::string>> crontab;
    int log_keep_days;
    bool is_today, active;
    std::vector<Row> rows;
    std::vector<json> runs, history;
    std::unique_ptr<osam::sip::Estimator> est;
    osacal::Closes closes;

    Checker(osam::Date d, double n, std::string data, std::string lg, const std::string &manager_dir, std::string rp, json cfg,
            std::optional<std::vector<std::string>> ct, int keep, bool today)
        : day(d), now(n), data_dir(std::move(data)), logs(std::move(lg)), repo(std::move(rp)), files(manager_dir), config(std::move(cfg)), crontab(std::move(ct)),
          log_keep_days(keep), is_today(today) {
        day_start = osam::at_time(day, "00:00");
        day_end = osam::at_time(next_day(day), "00:00");
        int wd = weekday();
        bool in_days = false;
        for(auto &x : config["days"]) if(x.is_number() && x.get<int>() == wd) in_days = true;
        active = in_days && !is_holiday();
        history = osam::read_history(files.history, 5000);
        std::vector<json> before;
        for(auto &h : history) if(jnum(h, "start") < day_start) before.push_back(h);
        est = std::make_unique<osam::sip::Estimator>(&config, before);
        closes = osacal::merge(config.contains("early_closes") ? config["early_closes"] : json());
    }
    static osam::Date next_day(const osam::Date &d) { return d.add_days(1); }
    std::string iso() const { return pf("%04d-%02d-%02d", day.y, day.m, day.d); }
    std::string ymd() const { return pf("%04d%02d%02d", day.y, day.m, day.d); }
    int weekday() const { return day.weekday(); }
    std::string weekday_name() const {
        static const char *N[] = {"Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"};
        return N[weekday()];
    }
    bool is_holiday() const { for(auto &h : config["holidays"]) if(h.is_string() && h.get<std::string>() == iso()) return true; return false; }

    void add(const std::string &cat, const std::string &check, const std::string &status, const std::string &detail, double ts = 0) {
        rows.push_back({iso(), ts ? hm(ts) : "", cat, check, status, detail, ts});
    }
    bool due(double ts, double grace = 0) const { return now >= ts + grace; }
    double at(const std::string &hhmm) const { return osam::at_time(day, osacal::shift_hhmm(hhmm, osacal::close_minute(iso(), closes))); }

    std::string find_log(const std::string &path) const {
        if(path.empty()) return "";
        if(exists(path)) return path;
        std::string base = fs::path(path).filename().string();
        auto t = stamp_time(base);
        std::vector<std::string> folders;
        if(t) folders.push_back(osam::strftime_local(*t, "%Y%m%d"));
        folders.push_back("*");
        for(auto &f : folders)
            for(auto &cand : {base + ".gz", base}) {
                auto hits = globv(logs + "/archive/" + f + "/" + cand);
                std::sort(hits.begin(), hits.end());
                if(!hits.empty()) return hits.back();
            }
        return "";
    }
    std::vector<std::pair<double, std::string>> day_logs(const std::string &prefix) const {
        std::map<std::string, std::string> found;
        std::vector<std::string> order;
        for(auto &pat : {logs + "/" + prefix + ymd() + "_*.log", logs + "/archive/*/" + prefix + ymd() + "_*.log", logs + "/archive/*/" + prefix + ymd() + "_*.log.gz"})
            for(auto &p : globv(pat)) {
                std::string key = fs::path(p).filename().string();
                auto g = key.find(".gz");
                if(g != std::string::npos) key.erase(g, 3);
                if(!found.count(key)) found[key] = p;
            }
        std::vector<std::pair<double, std::string>> out;
        for(auto &kv : found) { auto t = stamp_time(kv.second); if(t && *t <= now) out.push_back({*t, kv.second}); }
        std::sort(out.begin(), out.end());
        return out;
    }

    // ---- run all
    Checker &run_all() {
        load_runs();
        if(is_today) {
            check_manager_process();
            check_crontab();
            if(envne("OSA_PROC_CHECK_KEYS", "1") != "0") check_keys();
        }
        check_manager_log();
        if(active) { check_anchors(); check_cadence(); check_coverage(); }
        else {
            std::string what = is_holiday() ? "a market holiday" : "a weekend day";
            if(!runs.empty()) add("schedule", "trading day", WARN, weekday_name() + " is " + what + " in the manager config, yet " + std::to_string(runs.size()) + " SIP run(s) ran");
            else add("schedule", "trading day", INFO, weekday_name() + " is " + what + ": no SIP runs expected, none ran");
        }
        check_runs();
        check_publish();
        if(is_today) { check_finviz(); check_feed_health(); check_scheduled_steps(); check_premarket_ready(); }
        check_run_logs();
        check_cron_jobs();
        check_archive();
        check_public_lists();
        check_logs();
        auto cat_idx = [](const std::string &c) { auto it = std::find(CATEGORIES.begin(), CATEGORIES.end(), c); return it == CATEGORIES.end() ? 99 : (int)(it - CATEGORIES.begin()); };
        std::stable_sort(rows.begin(), rows.end(), [&](const Row &a, const Row &b) {
            bool az = a.ts == 0, bz = b.ts == 0;
            if(az != bz) return !az;
            if(a.ts != b.ts) return a.ts < b.ts;
            return cat_idx(a.category) < cat_idx(b.category);
        });
        return *this;
    }
    long manager_pid() const { long p = osam::lock_pid(files.lock); return p > 0 && osam::pid_alive(p) ? p : 0; }
    long supervisor_pid() const { long p = osam::lock_pid(files.sup_lock); return p > 0 && osam::pid_alive(p) ? p : 0; }
    void load_runs() {
        double end = std::min(day_end, now + 1);
        for(auto &h : history) { double s = jnum(h, "start"); if(day_start <= s && s < end) runs.push_back(h); }
        std::stable_sort(runs.begin(), runs.end(), [](const json &a, const json &b) { return jnum(a, "start") < jnum(b, "start"); });
        if(is_today) {
            json st = osam::read_json(files.state, json::object());
            if(st.is_object() && st.contains("run") && st["run"].is_object() && manager_pid() && jnum(st["run"], "start") >= day_start) {
                const json &r = st["run"];
                runs.push_back({{"start", r["start"]}, {"end", nullptr}, {"duration", now - jnum(r, "start")}, {"profile", r.value("profile", json())},
                                {"kind", r.value("kind", json())}, {"reason", r.value("reason", json())}, {"rc", nullptr}, {"result", "running"},
                                {"estimate", r.value("estimate", json())}, {"log", r.value("log", json())}, {"stages", r.value("stages", json::object())}});
            }
        }
    }

    // ---- manager
    void check_keys() {
        static const std::vector<std::pair<std::string, std::vector<std::string>>> REQ = {
            {"finviz", {"FINVIZ_AUTH_TOKEN"}}, {"news", {"APCA_API_KEY_ID", "APCA_API_SECRET_KEY"}}, {"webull", {"WEBULL_PAPER_APP_KEY", "WEBULL_PAPER_APP_SECRET", "WEBULL_PAPER_ACCOUNT_ID"}}};
        std::string h = envne("HOME");
        std::vector<std::string> argv = {"bash", "-c", ". \"$1/automate/osa_keys.sh\" finviz news webull 2>/dev/null; shift; for v in \"$@\"; do if [ -n \"${!v}\" ]; then echo \"$v set\"; else echo \"$v missing\"; fi; done", "keys_check", repo};
        for(auto &g : REQ) for(auto &v : g.second) argv.push_back(v);
        std::map<std::string, std::string> env = {{"HOME", h}, {"PATH", "/usr/bin:/bin:" + h + "/bin"}, {"OSA_REPO", repo}, {"LANG", "C"}, {"USER", envne("USER")}, {"LOGNAME", envne("LOGNAME")}};
        auto r = run(argv, 60, &env, true);
        if(r.first == 124 || r.first == 127) { add("manager", "API keys from the secrets database", FAIL, "loader did not run", now); return; }
        std::map<std::string, std::string> st;
        for(auto &l : lines_of(r.second)) { auto p = l.find(' '); if(p != std::string::npos) st[l.substr(0, p)] = l.substr(p + 1); }
        for(auto &g : REQ) {
            std::string miss, all;
            for(auto &v : g.second) { if(st[v] != "set") miss += (miss.empty() ? "" : ", ") + v; all += (all.empty() ? "" : ", ") + v; }
            add("manager", "API keys " + g.first + " load from the secrets database", miss.empty() ? PASS : FAIL, miss.empty() ? all + " set" : "missing: " + miss, now);
        }
    }
    void check_manager_process() {
        long pid = manager_pid(), sup = supervisor_pid();
        json state = osam::read_json(files.state, json::object());
        if(pid) {
            auto age = osam::heartbeat_age(files, osam::wall_now());
            double hang = jnum(config, "hang_sec", 120);
            if(age && *age > hang)
                add("manager", "manager process", FAIL, pf("manager pid %ld is running but its heartbeat is %.0f s old (hang_sec %s): it is hung", pid, *age, pystr(config["hang_sec"]).c_str()), now);
            else add("manager", "manager process", PASS, age ? pf("manager pid %ld running, heartbeat %.0f s ago", pid, *age) : pf("manager pid %ld running", pid), now);
        } else if(active)
            add("manager", "manager process", FAIL, "the SIP process manager is NOT running: no SIP runs start until the every-minute 'osa_sip_manager.sh ensure' cron line (or osa_sip_manager.sh start) brings it back", now);
        else add("manager", "manager process", WARN, "the SIP process manager is not running", now);
        if(sup) add("manager", "supervisor process", PASS, pf("supervisor pid %ld running", sup), now);
        else add("manager", "supervisor process", pid ? WARN : FAIL, "the supervisor is not running: a crashed or hung manager is restarted only by the every-minute cron 'ensure' line", now);
        if(pid && state.is_object() && state.contains("paused") && osam::json(state["paused"]).is_boolean() && state["paused"].get<bool>())
            add("manager", "paused", WARN, "the manager is PAUSED: no new SIP runs start until osa_sip_manager.sh resume", now);
        if(pid && state.is_object() && state.contains("draining") && state["draining"].is_boolean() && state["draining"].get<bool>())
            add("manager", "draining", WARN, "the manager is draining for a code update (osa_update.sh)", now);
    }
    void check_manager_log() {
        std::string d = iso();
        auto paths = globv(logs + "/osa_sip_manager.log*");
        for(auto &p : globv(logs + "/archive/*/osa_sip_manager.log*")) paths.push_back(p);
        std::sort(paths.begin(), paths.end());
        if(paths.empty()) { add("manager", "manager log", active ? WARN : INFO, "no osa_sip_manager.log in " + logs); return; }
        std::vector<std::pair<double, std::string>> errors, warnings, restarts;
        std::vector<double> starts;
        std::set<std::string> seen;
        for(auto &p : paths)
            for(auto &line : lines_of(read_text(p))) {
                if(line.compare(0, d.size(), d) != 0 || seen.count(line)) continue;
                seen.insert(line);
                struct tm tm = {};
                if(line.size() < 19 || !strptime(line.substr(0, 19).c_str(), "%Y-%m-%d %H:%M:%S", &tm)) continue;
                tm.tm_isdst = -1;
                double ts = (double)mktime(&tm);
                std::string level = line.size() > 20 ? strip(line.substr(20, 7)) : "", msg = line.size() > 28 ? line.substr(28) : "";
                if(msg.find("is hung") != std::string::npos || msg.find("is gone after") != std::string::npos) restarts.push_back({ts, msg});
                else if(msg.rfind("started the SIP manager", 0) == 0 || msg.rfind("OSA SIP manager started", 0) == 0) starts.push_back(ts);
                else if(level == "ERROR" || level == "CRITICAL") errors.push_back({ts, msg});
                else if(level == "WARNING") warnings.push_back({ts, msg});
            }
        for(auto &r : restarts) add("manager", "manager restart", WARN, "supervisor: " + r.second, r.first);
        for(size_t i = 0; i < errors.size() && i < 20; i++) add("manager", "manager log error", ERROR, errors[i].second.substr(0, 300), errors[i].first);
        if(errors.size() > 20) add("manager", "manager log error", ERROR, pf("... and %zu more ERROR lines", errors.size() - 20));
        for(size_t i = 0; i < warnings.size() && i < 10; i++) add("manager", "manager log warning", WARN, warnings[i].second.substr(0, 300), warnings[i].first);
        if(errors.empty() && restarts.empty())
            add("manager", "manager log", PASS, "no errors, crashes or hangs logged by the manager on " + d + (starts.empty() ? "" : pf(" (%zu start(s))", starts.size())));
    }
    std::vector<std::string> cron_lines(const CronJob &job) const {
        std::vector<std::string> out;
        if(!crontab) return out;
        for(auto &l : *crontab) {
            if(l.find(job.script) == std::string::npos) continue;
            if(!job.arg.empty() && !std::regex_search(l, std::regex(std::regex_replace(job.script, std::regex(R"([.])"), "\\.") + "\\s+" + job.arg + "\\b"))) continue;
            out.push_back(l);
        }
        return out;
    }
    std::string cron_time(const CronJob &job) const {
        for(auto &l : cron_lines(job)) {
            auto f = split_ws(l);
            if(f.size() >= 5 && isdigits(f[0]) && isdigits(f[1])) return pf("%02d:%02d", std::stoi(f[1]), std::stoi(f[0]));
        }
        return job.at;
    }
    void check_crontab() {
        if(!crontab) { add("cron", "crontab", WARN, "could not read the crontab (crontab -l)", now); return; }
        std::vector<std::string> ensure, every, boot, old;
        for(auto &l : *crontab) {
            if(l.find("osa_sip_manager.sh") != std::string::npos && l.find("ensure") != std::string::npos) {
                ensure.push_back(l);
                auto f = split_ws(l);
                if(f.size() >= 5 && f[0] == "*" && f[1] == "*" && f[2] == "*" && f[3] == "*" && f[4] == "*") every.push_back(l);
                if(l.rfind("@reboot", 0) == 0) boot.push_back(l);
            }
            if(l.find("run_osa_sip_model.sh") != std::string::npos) old.push_back(l);
        }
        if(!every.empty()) add("cron", "manager process check line", PASS, "'* * * * * osa_sip_manager.sh ensure' is installed (the every-minute backstop)", now);
        else add("cron", "manager process check line", FAIL, "the every-minute 'osa_sip_manager.sh ensure' line is not in the crontab: a stopped manager is never brought back. Merge automate/osa_models_prod.crontab with osa_update.sh", now);
        if(boot.empty()) add("cron", "manager boot line", WARN, "no '@reboot osa_sip_manager.sh ensure' line: after a reboot the manager waits for the every-minute line", now);
        if(!old.empty()) add("cron", "old SIP cron lines", FAIL, pf("%zu active run_osa_sip_model.sh cron line(s): cron and the manager both start SIP runs, and a cron run holds the run lock at the 9:30 / 16:00 anchors. Comment them out", old.size()), now);
        else add("cron", "old SIP cron lines", PASS, "no SIP run lines left on cron (the manager starts them)", now);
        for(auto &job : CRON_JOBS) {
            auto have = cron_lines(job);
            if(!have.empty()) add("cron", job.name + " cron line", PASS, "installed: " + have[0].substr(0, 160), now);
            else if(job.script == "osa_log_rotate.sh" && !exists(repo + "/automate/" + job.script)) add("cron", job.name + " cron line", INFO, job.script + " is not in this code yet", now);
            else add("cron", job.name + " cron line", WARN, "no active cron line runs " + job.script + (job.arg.empty() ? "" : " " + job.arg), now);
        }
    }

    // ---- schedule
    std::vector<json *> kind_runs(const std::string &kind) { std::vector<json *> o; for(auto &r : runs) if(jstr(r, "kind") == kind) o.push_back(&r); return o; }
    std::string result_text(const json &r) const {
        std::string res = jstr(r, "result", "None");
        if(res == "running") return "still running";
        if(res == "ok" && r.contains("rc") && r["rc"].is_number() && r["rc"].get<double>() == 2) return "ok, some tickers failed (exit 2), " + mins(jnum(r, "duration"));
        return res + " (exit " + jget(r, "rc") + "), " + mins(jnum(r, "duration"));
    }
    void check_anchors() {
        const json &cfg = config;
        double late = jnum(cfg, "late_minutes");
        for(auto &a : cfg["anchors"]) {
            std::string aat = jstr(a, "at"), name = jstr(a, "name");
            double t = at(aat);
            auto kr = kind_runs(name);
            json *first = kr.empty() ? nullptr : kr[0];
            if(!first) {
                if(!due(t, late * 60)) add("schedule", name + " run", INFO, "not due yet: starts at " + aat + ":00", t);
                else add("schedule", name + " run", FAIL, "no " + name + " run: one must start at " + aat + ":00 (within " + pystr(cfg["late_minutes"]) + " min)", t);
            } else {
                double delay = jnum(*first, "start") - t;
                std::string desc = "started " + hm(jnum(*first, "start")) + " (" + pf("%+.0f", delay) + " s), " + jget(*first, "profile") + " profile, " + result_text(*first);
                std::string res = jstr(*first, "result");
                if(delay < -5 || delay > late * 60) add("schedule", name + " run", FAIL, desc + ": must start at " + aat + ":00", jnum(*first, "start"));
                else if(delay > 60) add("schedule", name + " run", WARN, desc + " - late (more than 60 s)", jnum(*first, "start"));
                else if(res == "failed" || res == "stopped") add("schedule", name + " run", ERROR, desc + " - started on time but did not finish", jnum(*first, "start"));
                else add("schedule", name + " run", PASS, desc, jnum(*first, "start"));
                double within = jnum(a, "publish_within_min");
                if(within && res == "ok" && jnum(*first, "duration") > within * 60 + 30)
                    add("schedule", name + " run publish time", WARN, "published after " + mins(jnum(*first, "duration")) + ", the limit is " + pystr(a["publish_within_min"]) +
                        " min (publish_within_min): the profiles are slower than the estimate", jnum(*first, "end"));
            }
            if(jnum(a, "preempt")) {
                double lead = t - jnum(cfg, "preempt_lead_sec");
                for(auto &r : runs) {
                    if(&r == first) continue;
                    double end = r.contains("end") && r["end"].is_number() ? r["end"].get<double>() : now;
                    if(jnum(r, "start") < lead && end > t + 2)
                        add("schedule", name + " lock free", FAIL, "the run started " + hm(jnum(r, "start")) + " was still going at " + aat + ":00 (it should have been stopped " +
                            pystr(cfg["preempt_lead_sec"]) + " s before)", t);
                }
            }
            if(jnum(a, "finish_before")) check_pre_anchor(a, t);
        }
    }
    void check_pre_anchor(const json &a, double t) {
        std::string kind = "pre-" + jstr(a, "name"), aat = jstr(a, "at");
        double target = t - jnum(config, "finish_margin_sec");
        auto kr = kind_runs(kind);
        if(kr.empty()) {
            if(due(t)) add("schedule", kind + " run", WARN, "no " + kind + " run timed to finish by " + hm(target) + ": the last picks before " + aat + " are older than planned", target);
            else add("schedule", kind + " run", INFO, "not due yet: finishes by " + hm(target), target);
            return;
        }
        json &r = *kr.back();
        if(jstr(r, "result") == "running") { add("schedule", kind + " run", INFO, "running since " + hm(jnum(r, "start")) + ", must finish by " + hm(target), jnum(r, "start")); return; }
        double early = target - jnum(r, "end");
        std::string desc = hm(jnum(r, "start")) + "-" + hm(jnum(r, "end")) + ", " + jget(r, "profile") + " profile, " + result_text(r);
        if(jstr(r, "result") != "ok") add("schedule", kind + " run", jstr(r, "result") == "failed" ? ERROR : WARN, desc + ": no fresh picks before " + aat, jnum(r, "start"));
        else if(early < -2) add("schedule", kind + " run", WARN, desc + pf(": finished %.0f s after the ", -early) + hm(target) + " target", jnum(r, "start"));
        else if(early > 15 * 60) add("schedule", kind + " run", WARN, desc + ": finished " + mins(early) + " before " + hm(target) + ", the picks are staler than planned", jnum(r, "start"));
        else add("schedule", kind + " run", PASS, desc + pf(": done %.0f s before the ", early) + hm(target) + " target", jnum(r, "start"));
    }
    double end_or_now(const json &r) const { return r.contains("end") && r["end"].is_number() ? r["end"].get<double>() : now; }
    void check_cadence() {
        const json &cfg = config;
        double gap = jnum(cfg, "min_gap_sec"), retry = jnum(cfg, "fail_retry_sec");
        std::vector<double> starts;
        for(auto &r : runs) starts.push_back(jnum(r, "start"));
        std::vector<std::pair<double, double>> zones;
        for(auto &a : cfg["anchors"]) {
            if(!jnum(a, "finish_before")) continue;
            double t = at(jstr(a, "at"));
            auto pre = kind_runs("pre-" + jstr(a, "name"));
            double full = est->seconds(cfg["profile_order"][0].get<std::string>(), t - 600);
            double s_pre = !pre.empty() ? jnum(*pre.back(), "start") : t - jnum(cfg, "finish_margin_sec") - full;
            zones.push_back({s_pre - full - 60, t});
        }
        for(auto &w : cfg["windows"]) {
            std::string ws = w[0].get<std::string>(), we = w[1].get<std::string>();
            double every = w[2].get<double>();
            double s = at(ws), e = at(we);
            int slots = 0;
            std::vector<double> missed;
            int kmax = (int)std::floor((e - s) / (every * 60)) + 1;
            for(int k = 0; k < kmax; k++) {
                double slot = s + k * every * 60;
                if(slot >= e) break;
                bool inzone = false;
                for(auto &z : zones) if(z.first <= slot && slot < z.second) inzone = true;
                if(inzone) continue;
                double allow = every * 60 + gap + 90;
                std::vector<const json *> running;
                for(auto &r : runs) if(jnum(r, "start") < slot && slot < end_or_now(r)) running.push_back(&r);
                if(!running.empty()) allow += end_or_now(*running[0]) - slot;
                for(auto &r : runs) {
                    std::string res = jstr(r, "result");
                    double end = r.contains("end") && r["end"].is_number() ? r["end"].get<double>() : 0;
                    if((res == "failed" || res == "stopped" || res == "busy") && slot - every * 60 <= end && end <= slot + allow) { allow += retry; break; }
                }
                if(!due(slot, allow)) continue;
                slots++;
                bool hit = !running.empty();
                for(double x : starts) if(slot - 1 <= x && x <= slot + allow) hit = true;
                if(!hit) missed.push_back(slot);
            }
            std::string label = "cadence " + ws + "-" + we + " /" + pystr(w[2]) + "m";
            if(slots == 0) { if(!due(s)) add("schedule", label, INFO, "not due yet", s); continue; }
            int in_window = 0;
            for(double x : starts) if(s <= x && x < e) in_window++;
            if(!in_window && (int)missed.size() == slots) add("schedule", label, FAIL, pf("no SIP run in the window (%d slot(s) due)", slots), s);
            else if(!missed.empty()) {
                std::string lst;
                for(size_t i = 0; i < missed.size() && i < 12; i++) lst += (i ? ", " : "") + hm5(missed[i]);
                if(missed.size() > 12) lst += " ...";
                add("schedule", label, (int)missed.size() > std::max(1, slots / 4) ? FAIL : WARN,
                    pf("%d of %d slot(s) served, %d run(s); no run started within the cadence after: ", slots - (int)missed.size(), slots, in_window) + lst, s);
            } else add("schedule", label, PASS, pf("all %d slot(s) served, %d run(s) started in the window", slots, in_window), s);
        }
    }
    bool manager_in_window(double ts) const {
        for(auto &w : config["windows"]) if(at(w[0].get<std::string>()) <= ts && ts < at(w[1].get<std::string>())) return true;
        return false;
    }
    void check_coverage() {
        double first_slot = 1e300;
        for(auto &w : config["windows"]) first_slot = std::min(first_slot, at(w[0].get<std::string>()));
        bool any_good = false;
        for(auto &r : runs) { std::string res = jstr(r, "result"); if(res == "ok" || res == "running") any_good = true; }
        if(!due(first_slot, 15 * 60)) add("schedule", "first run of the day", INFO, "not due yet (" + hm5(first_slot) + ")", first_slot);
        else if(runs.empty()) add("schedule", "first run of the day", FAIL, "no SIP run since " + hm5(first_slot), first_slot);
        else { double f = jnum(runs[0], "start"); add("schedule", "first run of the day", f <= first_slot + 15 * 60 ? PASS : WARN, "first run at " + hm(f) + " (the day starts at " + hm5(first_slot) + ")", f); }
        std::vector<const json *> ended;
        for(auto &r : runs) if(r.contains("end") && r["end"].is_number() && r["end"].get<double>()) ended.push_back(&r);
        std::stable_sort(ended.begin(), ended.end(), [](const json *a, const json *b) { return jnum(*a, "start") < jnum(*b, "start"); });
        int overlaps = 0;
        for(size_t i = 1; i < ended.size(); i++) {
            const json &prev = *ended[i - 1], &cur = *ended[i];
            if(jnum(cur, "start") < jnum(prev, "end") - 1) {
                overlaps++;
                add("schedule", "overlapping runs", FAIL, "the run at " + hm(jnum(cur, "start")) + " started before the run at " + hm(jnum(prev, "start")) + " ended (" + hm(jnum(prev, "end")) + ")", jnum(cur, "start"));
            }
        }
        if(!ended.empty() && !overlaps) add("schedule", "overlapping runs", PASS, pf("no two of the %zu run(s) overlapped", ended.size()));
        if(is_today && any_good) {
            double last = 0, lastend = 0;
            for(auto &r : runs) { std::string res = jstr(r, "result"); if(res == "ok" || res == "running") last = std::max(last, jnum(r, "start")); lastend = std::max(lastend, end_or_now(r)); }
            double idle = now - lastend;
            if(manager_in_window(now) && idle > 45 * 60) add("schedule", "runs going", FAIL, "no SIP run for " + mins(idle) + " inside a cadence window (last start " + hm(last) + ")", now);
        }
    }

    // ---- runs
    std::pair<std::string, const json *> stop_cause(const json &r) const {
        for(auto &a : config["anchors"])
            if(jnum(a, "preempt")) {
                double t = at(jstr(a, "at")), end = jnum(r, "end");
                if(t - jnum(config, "preempt_lead_sec") - 5 <= end && end <= t + jnum(config, "stop_grace_sec") + 20) return {"preempt", &a};
            }
        if(jnum(r, "duration") >= jnum(config, "max_run_minutes") * 60 - 5) return {"timeout", nullptr};
        return {"other", nullptr};
    }
    void check_publish() {
        std::string path = fs::path(files.root).parent_path().string() + "/osa_sip_run_cpp/production.jsonl";
        std::vector<json> recs;
        for(auto &l : lines_of(read_text(path))) {
            json r;
            try { r = json::parse(l); } catch(...) { continue; }
            if(r.is_object() && jstr(r, "time").rfind(iso(), 0) == 0) recs.push_back(r);
        }
        if(recs.empty()) return;
        auto when = [](const json &r) -> double {
            std::string t = jstr(r, "time");
            struct tm tm = {};
            const char *e = strptime(t.c_str(), "%Y-%m-%dT%H:%M:%S", &tm);
            if(!e) return 0;
            tm.tm_isdst = -1;
            return (double)mktime(&tm);
        };
        int fallbacks = 0, bad = 0;
        for(auto &r : recs) if(jstr(r, "published") == "python" && !(r.contains("fallback_error") && osam::json(r["fallback_error"]).is_string() && !r["fallback_error"].get<std::string>().empty())) fallbacks++;
        for(size_t i = 0; i < recs.size(); i++) {
            const json &r = recs[i];
            bool ferr = r.contains("fallback_error") && !r["fallback_error"].is_null() && !(r["fallback_error"].is_string() && r["fallback_error"].get<std::string>().empty());
            if(jstr(r, "published") == "python" && ferr) {
                bad++;
                bool last = i + 1 == recs.size();
                add("runs", "publish failed", last ? FAIL : WARN, "run " + jget(r, "stamp") + ": nothing published - the C++ publish failed (" + (jstr(r, "why").empty() ? "?" : jstr(r, "why")) +
                    ") and the Python fallback failed: " + jstr(r, "fallback_error") + (last ? "" : "; a later run published again"), when(r));
            }
        }
        if(!bad) add("runs", "publish", fallbacks ? INFO : PASS, fallbacks ? pf("%zu production run(s) published, %d by an old Python fallback record", recs.size(), fallbacks) : pf("%zu production run(s) published (C++)", recs.size()), now);
    }
    void check_runs() {
        if(runs.empty()) {
            double first_slot = 1e300;
            for(auto &w : config["windows"]) first_slot = std::min(first_slot, at(w[0].get<std::string>()));
            if(active && due(first_slot, 15 * 60)) add("runs", "SIP runs", FAIL, "no SIP runs on this trading day");
            return;
        }
        std::map<std::string, int> counts, profiles;
        int partial = 0;
        for(auto &r : runs) {
            counts[jget(r, "result")]++;
            profiles[jget(r, "profile")]++;
            if(jstr(r, "result") == "ok" && r.contains("rc") && r["rc"].is_number() && r["rc"].get<double>() == 2) partial++;
        }
        std::string summary, prof;
        for(auto &kv : counts) summary += (summary.empty() ? "" : ", ") + kv.first + " " + std::to_string(kv.second);
        for(auto &kv : profiles) prof += (prof.empty() ? "" : ", ") + kv.first + " " + std::to_string(kv.second);
        add("runs", "SIP runs", counts.count("failed") ? ERROR : PASS, pf("%zu run(s): ", runs.size()) + summary + (partial ? pf(" (%d with some tickers failed)", partial) : "") + "; profiles " + prof);
        std::vector<const json *> slow;
        for(auto &r : runs) {
            std::string res = jstr(r, "result");
            double st = jnum(r, "start");
            if(res == "failed") add("runs", "run failed", ERROR, jget(r, "kind") + " run, " + jget(r, "profile") + " profile: " + result_text(r) + "; log " + jget(r, "log"), st);
            else if(res == "busy") add("runs", "run lock busy", NOIMPACT, jget(r, "kind") + " run exited 3 (another SIP run held the run lock); the manager retried", st);
            else if(res == "stopped") {
                auto c = stop_cause(r);
                if(c.first == "preempt") add("runs", "run stopped", NOIMPACT, jget(r, "kind") + " run stopped at " + hm(jnum(r, "end")) + " to free the run lock for the " + jstr(*c.second, "name") + " run at " + jstr(*c.second, "at") + " (as designed)", st);
                else if(c.first == "timeout") add("runs", "run stopped", ERROR, jget(r, "kind") + " run stopped after " + mins(jnum(r, "duration")) + ": longer than max_run_minutes (" + pystr(config["max_run_minutes"]) + ")", st);
                else add("runs", "run stopped", WARN, jget(r, "kind") + " run stopped at " + hm(jnum(r, "end")) + " (by hand, stop-run, or a code update)", st);
            } else if(res == "ok") {
                double e = jnum(r, "estimate");
                if(e && jnum(r, "duration") > std::max(1.5 * e, e + 120)) slow.push_back(&r);
            }
        }
        if(!slow.empty()) {
            std::string lst;
            for(size_t i = 0; i < slow.size() && i < 8; i++)
                lst += (i ? ", " : "") + hm5(jnum(*slow[i], "start")) + " " + jget(*slow[i], "profile") + " " + mins(jnum(*slow[i], "duration")) + " (est " + mins(jnum(*slow[i], "estimate")) + ")";
            add("runs", "slow runs", WARN, pf("%zu run(s) took over 1.5x the expected time: ", slow.size()) + lst + (slow.size() > 8 ? " ..." : ""));
        } else {
            bool any_ok = false;
            for(auto &r : runs) if(jstr(r, "result") == "ok") any_ok = true;
            if(any_ok) add("runs", "run times", PASS, "every good run finished within 1.5x its expected time");
        }
    }

    // ---- run logs
    std::pair<int, int> profile_limits(const std::string &profile) const {
        std::vector<std::string> args;
        if(config["profiles"].contains(profile) && config["profiles"][profile].is_array()) for(auto &a : config["profiles"][profile]) args.push_back(a.is_string() ? a.get<std::string>() : a.dump());
        if(config.contains("extra_args") && config["extra_args"].is_array()) for(auto &a : config["extra_args"]) args.push_back(a.is_string() ? a.get<std::string>() : a.dump());
        int cand = DEFAULT_CANDIDATES, gain = DEFAULT_GAINERS;
        for(size_t i = 0; i + 1 < args.size(); i++) {
            const std::string &n = args[i + 1];
            bool num = !n.empty() && (std::isdigit((unsigned char)n[0]) || ((n[0] == '-' || n[0] == '+') && n.size() > 1)) && n.find_first_not_of("+-0123456789") == std::string::npos;
            if(args[i] == "--candidates" && num) cand = std::stoi(n);
            else if(args[i] == "--daytrade-gainers" && num) gain = std::stoi(n);
        }
        return {cand, gain};
    }
    static std::string expected_phase(double ts) {
        osam::Local l = osam::local(ts);
        int m = l.hour * 60 + l.minute;
        return m < 570 ? "pre" : m < 960 ? "regular" : "post";
    }
    struct LogInfo {
        bool has_stamp = false, has_phase = false, has_daytrade = false, has_analyzed = false;
        std::string stamp, source, phase;
        long long universe = 0, analyzed = 0, gainers = 0, daytrade = 0, etfs = 0;
        bool token_missing = false, gainers_failed = false, upload_ok = false, upload_failed = false, finished = false;
        long long tracebacks = 0, rate_limit = 0, skipped = 0, upload_retries = 0;
        std::vector<std::string> errors;
        bool scanned = false;
    };
    static long long count_re(const std::string &t, const std::regex &re) { return std::distance(std::sregex_iterator(t.begin(), t.end(), re), std::sregex_iterator()); }
    LogInfo scan_log(const std::string &text) const {
        LogInfo i;
        i.scanned = true;
        std::smatch m;
        if(std::regex_search(text, m, std::regex(R"(run (\d{8}_\d{6}): (\d+) stocks pass the pre-screen \(([^)]*)\), analyzing (\d+))"))) {
            i.has_stamp = i.has_analyzed = true;
            i.stamp = m[1]; i.universe = std::stoll(m[2]); i.source = m[3]; i.analyzed = std::stoll(m[4]);
        }
        if(std::regex_search(text, m, std::regex(R"(gainers screen \((\w+)\): analyzing the top (\d+) gainers)"))) { i.has_phase = true; i.phase = m[1]; i.gainers = std::stoll(m[2]); }
        if(std::regex_search(text, m, std::regex(R"(day trade list: (\d+) stocks)"))) { i.has_daytrade = true; i.daytrade = std::stoll(m[1]); }
        auto count_list = [](const std::string &s, bool skip_none) {
            long long n = 0;
            std::stringstream ss(s);
            std::string t;
            while(std::getline(ss, t, ',')) { t = strip(t); if(!t.empty() && !(skip_none && t == "none")) n++; }
            return n;
        };
        if(std::regex_search(text, m, std::regex(R"(day trade ETFs: ([A-Z0-9., ]+?) \(list)"))) i.etfs = count_list(m[1], false);
        if(std::regex_search(text, m, std::regex(R"(premium names: ([A-Z0-9., -]+?) \(list)"))) i.etfs += count_list(m[1], true);
        i.token_missing = text.find("Finviz Elite token not set") != std::string::npos;
        i.gainers_failed = std::regex_search(text, std::regex(R"(gainers screen: (Finviz Elite client unavailable|\S+ table failed))"));
        i.tracebacks = count_re(text, std::regex(R"(Traceback \(most recent call last\))"));
        i.rate_limit = count_re(text, std::regex(R"(\b429\b|Too Many Requests|rate.?limit)", std::regex::icase));
        i.skipped = count_re(text, std::regex(R"(: skipped - )"));
        static const std::regex err_re(R"(^\S+ \S+ (ERROR|CRITICAL)\s)");
        for(auto &line : lines_of(text)) {
            if(line.find(": skipped - ") != std::string::npos || line.find("another SIP run is in progress") != std::string::npos) continue;
            if(std::regex_search(line, err_re) || line.rfind("ERROR - ", 0) == 0) i.errors.push_back(strip(line));
        }
        i.upload_ok = text.find("Upload of ") != std::string::npos && text.find(" complete") != std::string::npos;
        i.upload_failed = text.find("ERROR - Upload failed") != std::string::npos;
        i.upload_retries = count_re(text, std::regex(R"(WARNING - Upload attempt)"));
        i.finished = text.find("Finished at ") != std::string::npos;
        return i;
    }
    std::map<const json *, LogInfo> infos;
    void check_run_logs() {
        if(runs.empty()) return;
        std::vector<const json *> missing, token, up_fail, empty;
        std::vector<std::pair<const json *, std::string>> fallback;
        std::vector<std::string> opt_bad, phase_bad;
        int tb = 0, errs = 0, rl = 0, checked = 0;
        long long skipped = 0;
        for(auto &r : runs) {
            if(jstr(r, "result") == "running") continue;
            std::string path = find_log(jstr(r, "log"));
            if(path.empty()) { missing.push_back(&r); continue; }
            LogInfo info = scan_log(read_text(path));
            infos[&r] = info;
            checked++;
            double ts = jnum(r, "start");
            std::string prof = jget(r, "profile");
            if(info.token_missing) token.push_back(&r);
            if(!info.source.empty()) { std::string s = info.source; std::transform(s.begin(), s.end(), s.begin(), ::tolower); if(s.rfind("finviz", 0) != 0) fallback.push_back({&r, info.source}); }
            if(info.has_analyzed) {
                auto lim = profile_limits(jstr(r, "profile"));
                long long limit = lim.first + lim.second + info.etfs, low = std::min<long long>(lim.first, info.universe);
                if(info.analyzed > limit) opt_bad.push_back(hm5(ts) + " " + prof + pf(": analyzed %lld > %lld (--candidates %d + --daytrade-gainers %d + ETFs and premium %lld)", info.analyzed, limit, lim.first, lim.second, info.etfs));
                else if(info.analyzed < low) opt_bad.push_back(hm5(ts) + " " + prof + pf(": analyzed %lld < %lld (--candidates %d, universe %lld)", info.analyzed, low, lim.first, info.universe));
                if(info.has_phase && info.gainers > lim.second) opt_bad.push_back(hm5(ts) + " " + prof + pf(": %lld gainers > --daytrade-gainers %d", info.gainers, lim.second));
            }
            if(info.has_phase && info.phase != expected_phase(ts)) phase_bad.push_back(hm5(ts) + " ran the " + info.phase + " gainers screen, expected " + expected_phase(ts));
            if(info.tracebacks) { tb++; add("run log", "traceback", ERROR, pf("%lld Python traceback(s) in the ", info.tracebacks) + jget(r, "kind") + " run log " + fs::path(path).filename().string(), ts); }
            if(!info.errors.empty() && jstr(r, "result") != "busy") {
                errs++;
                add("run log", "errors logged", jstr(r, "result") == "failed" ? ERROR : WARN, pf("%zu ERROR line(s), first: ", info.errors.size()) + info.errors[0].substr(0, 220), ts);
            }
            if(info.rate_limit) rl++;
            skipped += info.skipped;
            if(info.upload_failed) { up_fail.push_back(&r); add("run log", "website upload", ERROR, "the upload failed: the website kept the previous data (" + fs::path(path).filename().string() + ")", ts); }
            else if(info.upload_retries) add("run log", "website upload", NOIMPACT, info.upload_ok ? pf("%lld upload attempt(s) failed and were retried, then it uploaded", info.upload_retries) : pf("%lld upload attempt(s) failed", info.upload_retries), ts);
            if(jstr(r, "result") == "ok" && info.has_daytrade && info.daytrade == 0) empty.push_back(&r);
        }
        size_t n = 0;
        for(auto &r : runs) if(jstr(r, "result") != "running") n++;
        if(!missing.empty()) add("run log", "run logs found", WARN, pf("%zu of %zu run log(s) not found (live or rotated), first: ", missing.size(), n) + jget(*missing[0], "log"));
        else add("run log", "run logs found", PASS, pf("all %zu run log(s) found and read", n));
        if(!token.empty()) add("run log", "Finviz Elite token", ERROR, pf("%zu run(s) had no FINVIZ_AUTH_TOKEN (first at ", token.size()) + hm(jnum(*token[0], "start")) + "): they used the unreliable free scrape and no gainers screen");
        else if(checked) add("run log", "Finviz Elite token", PASS, "every run had the Finviz Elite token");
        if(!fallback.empty()) {
            std::string e;
            for(size_t i = 0; i < fallback.size() && i < 5; i++) e += (i ? ", " : "") + hm5(jnum(*fallback[i].first, "start")) + " " + fallback[i].second;
            add("run log", "universe source", WARN, pf("%zu run(s) did not get the Finviz universe, e.g. ", fallback.size()) + e);
        } else if(checked) add("run log", "universe source", PASS, "every run screened the Finviz universe");
        if(!opt_bad.empty()) {
            std::string e;
            for(size_t i = 0; i < opt_bad.size() && i < 6; i++) e += (i ? "; " : "") + opt_bad[i];
            add("run log", "profile options", FAIL, "the stocks analyzed do not match the run's profile options: " + e + (opt_bad.size() > 6 ? " ..." : ""));
        } else if(checked) add("run log", "profile options", PASS, "the stocks analyzed and gainers match each run's profile (--candidates, --daytrade-gainers)");
        int gfail = 0;
        for(auto &kv : infos) if(kv.second.gainers_failed) gfail++;
        if(gfail) add("run log", "gainers screen", WARN, pf("the Finviz gainers screen failed in %d run(s): extended-hours runners may be missing from those lists", gfail));
        if(!phase_bad.empty()) { std::string e; for(size_t i = 0; i < phase_bad.size() && i < 6; i++) e += (i ? "; " : "") + phase_bad[i]; add("run log", "gainers session phase", FAIL, e); }
        else if(checked) add("run log", "gainers session phase", PASS, "each run's gainers screen matched its session (pre-market / intraday / after-hours)");
        if(rl) add("run log", "rate limits", WARN, pf("%d run(s) logged rate limiting (429 / Too Many Requests): add --daytrade-candidates 15 or thin the cadence if it keeps happening", rl));
        if(skipped) add("run log", "tickers skipped", NOIMPACT, pf("%lld ticker analysis(es) skipped over the day (no data); the runs carried on", skipped));
        if(!empty.empty()) add("run log", "day trade list", WARN, pf("%zu good run(s) published an EMPTY day trade list (first ", empty.size()) + hm(jnum(*empty[0], "start")) + ")");
        if(checked && up_fail.empty() && !errs && !tb) add("run log", "run log errors", PASS, pf("no tracebacks, errors or failed uploads in %d run log(s)", checked));
    }

    // ---- cron jobs
    void check_cron_jobs() {
        bool weekday_ = weekday() < 5;
        for(auto &job : CRON_JOBS) {
            if(job.weekdays && !weekday_) continue;
            if(job.script == "osa_log_rotate.sh" && !exists(repo + "/automate/" + job.script) && day_logs(job.log).empty()) {
                add(job.name.find("log") != std::string::npos ? "logs" : "cron", job.name, INFO, job.script + " is not in this code yet: nothing to check");
                continue;
            }
            std::string category = job.name.rfind("log", 0) == 0 ? "logs" : job.name == "archive" ? "archive" : "cron";
            std::string a = cron_time(job);
            double t = this->at(a);
            auto lg = day_logs(job.log);
            if(lg.empty()) {
                if(due(t, 30 * 60)) add(category, job.name, FAIL, job.script + " did not run (no " + job.log + "*.log for the day; the crontab runs it at " + a + ")", t);
                else add(category, job.name, INFO, "not due yet (" + job.script + " at " + a + ")", t);
                continue;
            }
            double ts = lg[0].first;
            std::string text = read_text(lg[0].second);
            double off = ts - t;
            std::string when = "ran " + hm(ts) + (std::fabs(off) > 120 ? pf(" (%+.0f min from ", off / 60) + a + ")" : "");
            std::smatch fin;
            bool has_fin = std::regex_search(text, fin, std::regex(R"(Finished at [^\n]*)"));
            std::string fins = has_fin ? fin[0].str() : "";
            std::vector<std::string> errors, warns;
            for(auto &l : lines_of(text)) { if(l.rfind("ERROR -", 0) == 0) errors.push_back(l); if(l.rfind("WARNING -", 0) == 0) warns.push_back(l); }
            std::smatch me;
            long long n_err = has_fin && std::regex_search(fins, me, std::regex(R"((\d+) error\(s\))")) ? std::stoll(me[1]) : (long long)errors.size();
            if(!has_fin) {
                bool running = is_today && now - ts < 3600;
                add(category, job.name, running ? INFO : ERROR, running ? when + ": still running" : when + ": no 'Finished at' line - the job died or was killed (" + fs::path(lg[0].second).filename().string() + ")", ts);
            } else if(n_err || !errors.empty())
                add(category, job.name, ERROR, when + pf(": %lld error(s): ", n_err ? n_err : (long long)errors.size()) + (!errors.empty() ? errors[0].substr(8, 192) : fins.substr(0, 200)), ts);
            else if(!warns.empty()) add(category, job.name, WARN, when + pf(": %zu warning(s): ", warns.size()) + warns[0].substr(std::min<size_t>(10, warns[0].size()), 190), ts);
            else if(std::fabs(off) > 15 * 60) add(category, job.name, WARN, when + ": ran at an unexpected time; " + fins.substr(0, 160), ts);
            else add(category, job.name, PASS, when + ": " + fins.substr(0, 200), ts);
            if(lg.size() > 1) add(category, job.name + " runs", INFO, pf("%zu ", lg.size()) + job.script + " runs on this day (by hand or a retry)", lg.back().first);
        }
        if(is_today) { check_cron_log_freshness(); check_trader_managers(); check_hold_managers(); check_news_manager(); check_news_learn(); }
    }
    void rows_from(const std::string &cat, const std::vector<std::array<std::string, 3>> &rs, bool warn_or_info = false) {
        for(auto &r : rs) {
            std::string level = r[0];
            if(warn_or_info) level = level == "WARN" ? WARN : INFO;
            else if(level != "PASS" && level != "FAIL" && level != "WARN") level = INFO;
            add(cat, r[1], level, r[2], now);
        }
    }
    std::vector<std::array<std::string, 3>> ctl_rows(const std::vector<std::string> &prefixes) const {
        // the rows osa_ctl check prints for these checks (the same code: cpp/bin/osa_ctl check --json --no-keys)
        auto r = run({repo + "/cpp/bin/osa_ctl", "check", "--json", "--no-keys"}, 120);
        std::vector<std::array<std::string, 3>> out;
        json d;
        try { d = json::parse(r.second); } catch(...) { return out; }
        for(auto &x : d) {
            std::string c = jstr(x, "check");
            for(auto &p : prefixes) if(c.rfind(p, 0) == 0) { out.push_back({jstr(x, "level"), c, jstr(x, "detail")}); break; }
        }
        return out;
    }
    std::vector<std::array<std::string, 3>> ctl_cache;
    bool ctl_loaded = false;
    const std::vector<std::array<std::string, 3>> &ctl() {
        if(!ctl_loaded) { ctl_cache = ctl_rows({"Finviz hot picks feed", "Finviz check", "fast gainers pass", "Finviz profile", "scheduled step"}); ctl_loaded = true; }
        return ctl_cache;
    }
    void check_finviz() {
        std::vector<std::array<std::string, 3>> rs;
        for(auto &r : ctl()) if(r[1].rfind("Finviz hot picks feed", 0) == 0 || r[1].rfind("Finviz check", 0) == 0) rs.push_back(r);
        if(rs.empty()) rs.push_back({"INFO", "Finviz check: status not read (osa_ctl)", ""});
        rows_from("runs", rs, true);
    }
    void check_feed_health() {
        std::vector<std::array<std::string, 3>> rs;
        bool enabled = !config.contains("fast_gainers_enabled") || !config["fast_gainers_enabled"].is_boolean() || config["fast_gainers_enabled"].get<bool>();
        for(auto &r : ctl()) if(r[1].rfind("fast gainers pass", 0) == 0) rs.push_back(enabled ? r : std::array<std::string, 3>{"INFO", "fast gainers pass: off (fast_gainers_enabled false)", ""});
        for(auto &r : ctl()) if(r[1].rfind("Finviz profile", 0) == 0) rs.push_back(r);
        if(!active) for(auto &r : rs) if(r[0] == "FAIL") r[0] = r[1].rfind("Finviz profile", 0) == 0 ? "WARN" : "INFO";
        rows_from("runs", rs);
    }
    void check_scheduled_steps() {
        auto r = run({repo + "/cpp/bin/osa_scheduled_steps", "status", "--json"}, 30);
        json d;
        std::vector<std::array<std::string, 3>> rs;
        try { d = json::parse(r.second); for(auto &x : d["rows"]) rs.push_back({jstr(x, "level"), jstr(x, "check"), jstr(x, "detail")}); }
        catch(...) { rs.push_back({"WARN", "scheduled steps: not read", "osa_scheduled_steps status rc " + std::to_string(r.first)}); }
        rows_from("cron", rs);
    }
    void check_premarket_ready() {
        std::string proc = envne("OSAproc", data_dir + "/proc"), path = proc + "/admin/premarket_ready.json";
        json doc;
        std::string jerr;
        if(!osam::read_json_checked(path, doc, jerr) || !doc.is_object()) { add("schedule", "premarket readiness", INFO, "no result yet (osa_premarket_ready.sh)", now); return; }
        double age = now - jnum(doc, "ts");
        json counts = doc.value("counts", json::object());
        std::vector<std::string> bad;
        if(doc.contains("checks") && doc["checks"].is_array())
            for(auto &c : doc["checks"]) { std::string lv = jstr(c, "level"); if(lv == "FAIL" || lv == "WARN") bad.push_back(jget(c, "num") + " " + jget(c, "check") + ": " + jget(c, "detail")); }
        std::string b;
        for(size_t i = 0; i < bad.size() && i < 4; i++) b += (i ? "; " : "") + bad[i];
        std::string detail = jget(doc, "time") + ": " + jstr(doc, "summary") + (bad.empty() ? "" : " | " + b);
        std::string status;
        if(age > 12 * 3600) { status = INFO; detail = "last result " + mins(age) + " old: " + detail; }
        else status = jnum(counts, "FAIL") ? FAIL : jnum(counts, "WARN") ? WARN : PASS;
        add("schedule", "premarket readiness", status, detail.substr(0, 400), now);
    }
    void check_news_learn() {
        bool on = false;
        for(auto &l : crontab ? *crontab : std::vector<std::string>()) if(l.find("osa_news_learn.sh") != std::string::npos && strip(l)[0] != '#') on = true;
        if(!on) return;
        std::string var = fs::path(files.root).parent_path().string();
        bool ok;
        std::string t = strip(osam::read_text(var + "/osa_news_learn_last.txt", &ok));
        double last = 0;
        if(ok && !t.empty()) { char *e; double v = strtod(t.c_str(), &e); if(!*e) last = v; }
        osam::Local nl = osam::local(now);
        int wd = weekday();
        bool due_ = (wd >= 1 && wd <= 5) && (nl.hour * 60 + nl.minute >= 360);
        double since = osam::at_time(day, "04:30");
        if(last && last >= since) add("news", "news learning", PASS, "finished " + hm(last), last);
        else if(due_) add("news", "news learning", FAIL, "no finished run since 04:30 " + (last ? "(the last finished " + osam::strftime_local(last, "%m/%d %H:%M") + ")" : std::string("(never)")) + ": see logs/osa_news_learn_*.log", last ? last : now);
        else add("news", "news learning", INFO, last ? "last finished " + osam::strftime_local(last, "%m/%d %H:%M") : "no run yet", last ? last : now);
        std::string priors = data_dir + "/learn/priors/priors.json", db = var + "/osa_learn/commit.bin";
        std::string miss;
        if(!exists(priors)) miss += "priors";
        if(!exists(db)) miss += std::string(miss.empty() ? "" : ", ") + "learning database";
        if(!miss.empty()) add("news", "news learning output", WARN, miss + " missing: the overnight run probability stays empty and the osa_learn window reads the JSONL", now);
        else add("news", "news learning output", PASS, "priors " + hm(mtime(priors)) + ", database " + hm(mtime(db)), mtime(priors));
    }
    void check_cron_log_freshness() {
        osam::Local nl = osam::local(now);
        bool weekday_ = weekday() < 5;
        bool poller = false;
        std::vector<std::string> flatten;
        for(auto &l : crontab ? *crontab : std::vector<std::string>()) {
            if(l.find("osa_sip_quote_poller.sh") != std::string::npos) poller = true;
            if((l.find("osa_sip_trader.sh") != std::string::npos || l.find("osa_trader.sh") != std::string::npos) && l.find("flatten") != std::string::npos) flatten.push_back(l);
        }
        std::string p = logs + "/osa_sip_quote_poller_cron.log";
        if(poller && weekday_ && nl.hour >= 4 && nl.hour <= 20) {
            bool has = exists(p);
            double age = has ? now - mtime(p) : 0;
            if(!has || age > 15 * 60) add("cron", "quote poller", WARN, "the quote poller (every 5 min) has not written its cron log " + (has ? "for " + mins(age) : std::string("at all")), now);
            else add("cron", "quote poller", PASS, "the quote poller ran " + mins(age) + " ago", now);
        }
        std::vector<std::string> times = {"15:55"};
        for(const char *mm : {"50", "55"})
            for(auto &l : flatten) if(std::regex_search(l, std::regex(std::string(R"(^\s*)") + mm + R"(\s+(\S*,)?19(,\S*)?\s)"))) { times.push_back(std::string("19:") + mm); break; }
        std::string fp = logs + "/osa_sip_trader_flatten_cron.log";
        double mt = exists(fp) ? mtime(fp) : 0;
        if(!flatten.empty() && weekday_)
            for(auto &a : times) {
                double t = at(a);
                std::string name = "trader " + a + " flatten";
                if(!due(t, 5 * 60)) add("cron", name, INFO, "not due yet (" + a + ")", t);
                else if(mt >= t - 60) add("cron", name, PASS, "the SIP trader flatten ran (" + hm(mt) + ")", mt);
                else add("cron", name, FAIL, "the SIP trader " + a + " flatten did not write its cron log today: positions may not have been closed", t);
            }
    }
    void check_trader_managers() {
        std::set<std::string> modes;
        for(auto &l : crontab ? *crontab : std::vector<std::string>()) {
            if((l.find("osa_sip_trader_manager.sh") != std::string::npos || l.find("osa_trader_manager.sh") != std::string::npos) && l.find("ensure") != std::string::npos) {
                std::smatch m;
                if(std::regex_search(l, m, std::regex(R"(--mode\s+(\w+))"))) modes.insert(m[1]);
            }
        }
        bool weekday_ = weekday() < 5;
        std::string root = fs::path(files.root).parent_path().string() + "/osa_sip_trader_manager";
        for(auto &mode : modes) {
            osam::Files tf(root + "/" + mode);
            std::string label = "trader manager (" + mode + ")";
            long pid = osam::lock_pid(tf.lock);
            if(pid && !osam::pid_alive(pid)) pid = 0;
            auto age = osam::heartbeat_age(tf, osam::wall_now());
            osam::Local nl = osam::local(now);
            bool hours = nl.hour >= 4 && nl.hour < 20;
            if(pid && (!age || *age <= 120)) add("manager", label, PASS, pf("pid %ld running, heartbeat %.0f s ago", pid, age ? *age : 0.0), now);
            else if(pid) add("manager", label, FAIL, pf("pid %ld is running but its heartbeat is %.0f s old: hung (its supervisor or the cron 'ensure' line restarts it)", pid, *age), now);
            else add("manager", label, weekday_ && hours ? FAIL : WARN, "NOT running: no trader cycles, fast passes or flatten until the every-minute 'ensure' cron line brings it back", now);
            std::vector<json> hist;
            for(auto &h : osam::read_history(tf.history, 5000)) { double s = jnum(h, "start"); if(day_start <= s && s < day_end) hist.push_back(h); }
            std::vector<std::string> flat_times = {"15:55", "19:50"};
            try {
                json tc = osam::trader::load_config(tf.config());
                if(tc.contains("flatten_times")) { flat_times.clear(); for(auto &x : tc["flatten_times"]) flat_times.push_back(x.get<std::string>()); }
            } catch(...) {}
            if(weekday_)
                for(auto &a : flat_times) {
                    double t = at(a);
                    const json *done = nullptr;
                    for(auto &h : hist) if(jstr(h, "kind") == "flatten" && t - 60 <= jnum(h, "start") && jnum(h, "start") <= t + 300) { done = &h; break; }
                    std::string name = label + " " + a + " flatten";
                    if(done) add("manager", name, jnum(*done, "rc", -1) == 0 && (*done)["rc"].is_number() ? PASS : FAIL,
                                 ("flatten ran " + hm(jnum(*done, "start")) + ": " + jget(*done, "result") + " " + jstr(*done, "summary")).substr(0, 200), jnum(*done, "start"));
                    else if(!due(t, 5 * 60)) add("manager", name, INFO, "not due yet (" + a + ")", t);
                    else add("manager", name, FAIL, "the " + a + " flatten did not run: positions may not have been closed", t);
                }
            if(!hist.empty()) {
                std::map<std::string, int> kinds;
                std::vector<const json *> bad;
                for(auto &h : hist) { kinds[jstr(h, "kind", "None")]++; if(!(h.contains("rc") && h["rc"].is_number() && h["rc"].get<double>() == 0)) bad.push_back(&h); }
                std::string detail = pf("%d cycle(s), %d fast pass(es), %d flatten(s) today", kinds["cycle"], kinds["fast"], kinds["flatten"]);
                if(!bad.empty()) add("manager", label + " commands", WARN, detail + pf("; %zu ended badly, the last ", bad.size()) + hm(jnum(*bad.back(), "start")) + " " + jget(*bad.back(), "kind") + ": " + jget(*bad.back(), "result"), jnum(*bad.back(), "start"));
                else add("manager", label + " commands", PASS, detail + ", all ok", jnum(hist.back(), "start"));
            }
        }
    }
    // the TAM / FAM hold process managers with a crontab 'osa_hold_manager.sh --model M ensure' line (proc_check.py
    // check_hold_managers): running with a fresh heartbeat, each core's full runs on time, follow runs and (trader_mode set)
    // hold trader cycles due vs run, the stop watch passes, the agent points and the website uploads
    void check_hold_managers() {
        std::set<std::string> models;
        for(auto &l : crontab ? *crontab : std::vector<std::string>()) {
            if(l.find("osa_hold_manager.sh") != std::string::npos && l.find("ensure") != std::string::npos) {
                std::smatch m;
                if(std::regex_search(l, m, std::regex(R"(--model\s+(\w+))"))) models.insert(m[1]);
            }
        }
        bool weekday_ = weekday() < 5;
        osam::Local nl = osam::local(now);
        bool hours = nl.hour >= 9 && nl.hour < 22;
        for(auto &model : models) {
            osam::Files hf(fs::path(files.root).parent_path().string() + "/osa_hold_manager/" + model);
            std::string name = model;
            for(auto &ch : name) ch = (char)std::toupper((unsigned char)ch);
            std::string label = name + " hold manager";
            long pid = osam::lock_pid(hf.lock);
            if(pid && !osam::pid_alive(pid)) pid = 0;
            auto age = osam::heartbeat_age(hf, osam::wall_now());
            if(pid && (!age || *age <= 120)) add("manager", label, PASS, pf("pid %ld running, heartbeat %.0f s ago", pid, age ? *age : 0.0), now);
            else if(pid) add("manager", label, FAIL, pf("pid %ld is running but its heartbeat is %.0f s old: hung", pid, *age), now);
            else add("manager", label, weekday_ && hours ? FAIL : WARN, "NOT running: no " + name + " runs, hold trader cycles or stop watch until the every-minute 'ensure' cron line brings it back", now);
            json config;
            try { config = osam::hold::load_config(model, osam::hold::config_file(model)); }
            catch(const std::exception &e) { add("manager", label + " config", ERROR, std::string("bad config: ") + e.what(), now); continue; }
            bool run_day = false;
            for(auto &d : config["days"]) if(d.is_number() && d.get<int>() == weekday()) run_day = true;
            if(!weekday_ || !run_day) continue;
            std::vector<json> hist;
            for(auto &h : osam::read_history(hf.history, 5000)) { double st = jnum(h, "start"); if(day_start <= st && st < day_end) hist.push_back(h); }
            int close = osacal::close_minute(iso(), osacal::merge(config.value("early_closes", json::object())));
            std::vector<osam::hold::Slot> slots;
            for(auto &sl : osam::hold::day_slots(config, day))
                if(sl.kind == "full" || close >= osacal::REGULAR_CLOSE || osacal::hhmm_minutes(sl.at) < close) slots.push_back(sl);
            for(auto &sl : slots) {
                if(sl.kind != "full") continue;
                double ts = osam::at_time(day, sl.at);
                for(auto &cj : config["cores"]) {
                    std::string core = cj.get<std::string>();
                    const json *done = nullptr;
                    for(auto &h : hist) if(jstr(h, "kind") == "full" && jstr(h, "at") == sl.at && jstr(h, "core") == core) { done = &h; break; }
                    std::string check = name + " full run " + sl.at + (core == "main" ? "" : " (" + core + ")");
                    if(done) {
                        double late = jnum(*done, "start") - ts;
                        add("manager", check, jstr(*done, "result") == "ok" ? PASS : FAIL,
                            "ran " + hm(jnum(*done, "start")) + (late > 300 ? pf(" (%.0f min late: SIP's run lock, a yield window or a busy child)", late / 60) : std::string()) + ": " + jget(*done, "result"),
                            jnum(*done, "start"));
                    } else if(due(ts, config["full_catch_up_min"].get<double>() * 60)) add("manager", check, FAIL, "the " + sl.at + " full run did not run", ts);
                    else add("manager", check, INFO, "not due yet (" + sl.at + ")", ts);
                }
            }
            std::vector<std::array<std::string, 3>> kinds = {{"follow", "follow runs", "follow_catch_up_min"}};
            bool trader_on = config["trader_mode"].get<std::string>() != "off";
            if(trader_on) kinds.push_back({"cycle", "hold trader cycles", "trader_catch_up_min"});
            for(auto &k : kinds) {
                long want = 0;
                for(auto &sl : slots) if(sl.kind == k[0] && due(osam::at_time(day, sl.at), config[k[2]].get<double>() * 60)) want += (long)config["cores"].size();
                std::vector<const json *> got, bad;
                for(auto &h : hist) if(jstr(h, "kind") == k[0] && jstr(h, "at") != "by hand") { got.push_back(&h); if(jstr(h, "result") != "ok") bad.push_back(&h); }
                if(!want && got.empty()) continue;
                const char *status = (long)got.size() >= want && bad.empty() ? PASS : !got.empty() ? WARN : FAIL;
                add("manager", name + " " + k[1], status,
                    pf("%zu of %ld due ran", got.size(), want) + (bad.empty() ? std::string() : pf("; %zu ended badly, the last ", bad.size()) + hm(jnum(*bad.back(), "start")) + ": " + jget(*bad.back(), "result")),
                    got.empty() ? now : jnum(*got.back(), "start"));
            }
            if(!trader_on) continue;
            for(auto &w : std::vector<std::pair<std::string, std::string>>{{"stops", "stop watch"}, {"agent:", "agent points"}, {"upload", "website uploads"}}) {
                std::vector<const json *> got, bad;
                for(auto &h : hist) {
                    std::string k = jstr(h, "kind");
                    bool match = w.first == "agent:" ? k.compare(0, 6, "agent:") == 0 : k == w.first;
                    if(!match) continue;
                    got.push_back(&h);
                    std::string r = jstr(h, "result");
                    if(r != "ok" && r != "busy") bad.push_back(&h);
                }
                if(got.empty()) continue;
                add("manager", name + " " + w.second, bad.empty() ? PASS : WARN,
                    pf("%zu today", got.size()) + (bad.empty() ? std::string() : pf("; %zu ended badly, the last ", bad.size()) + hm(jnum(*bad.back(), "start")) + ": " + jget(*bad.back(), "result")),
                    jnum(*got.back(), "start"));
            }
        }
    }
    void check_news_manager() {
        bool on = false;
        for(auto &l : crontab ? *crontab : std::vector<std::string>()) if(l.find("osa_news_manager.sh") != std::string::npos && l.find("ensure") != std::string::npos) on = true;
        if(!on) return;
        osam::Files nf(fs::path(files.root).parent_path().string() + "/osa_news_manager");
        json cfg = osam::read_json(nf.config(), json::object()), state = osam::read_json(nf.state, json::object());
        if(!cfg.is_object()) cfg = json::object();
        if(!state.is_object()) state = json::object();
        osam::Local nl = osam::local(now);
        bool weekday_ = weekday() < 5;
        long pid = osam::lock_pid(nf.lock);
        if(pid && !osam::pid_alive(pid)) pid = 0;
        auto age = osam::heartbeat_age(nf, osam::wall_now());
        if(pid && (!age || *age <= 120))
            add("news", "news manager", PASS, pf("pid %ld running, heartbeat %.0f s ago, ", pid, age ? *age : 0.0) + pystr(state.value("watch", json::object()).value("symbols", json(0))) + " symbols watched: " + jstr(state, "reason"), now);
        else if(pid) { add("news", "news manager", FAIL, pf("pid %ld is running but its heartbeat is %.0f s old: hung (its supervisor or the cron 'ensure' line restarts it)", pid, *age), now); return; }
        else { add("news", "news manager", weekday_ && nl.hour >= 4 && nl.hour < 20 ? FAIL : WARN, "NOT running: SIP falls back to fetching news itself, TAM / FAM news goes stale", now); return; }
        bool fast = state.contains("fast_window") && state["fast_window"].is_boolean() && state["fast_window"].get<bool>();
        bool act = state.contains("active") && (state["active"].is_boolean() ? state["active"].get<bool>() : !state["active"].is_null());
        if(state.contains("apis") && state["apis"].is_object())
            for(auto it = state["apis"].begin(); it != state["apis"].end(); ++it) {
                const json &a = *it;
                if(jstr(a, "available") != "yes" || !act) continue;
                double every = jnum(a, fast ? "poll_sec" : "slow_poll_sec");
                if(!every) every = jnum(a, "poll_sec");
                if(!every) every = 300;
                double last = jnum(a, "last_success");
                std::string label = "news API " + it.key();
                if(jnum(a, "failures")) add("news", label, WARN, (pystr(a["failures"]) + " failed poll(s) in a row: " + jstr(a, "last_error")).substr(0, 200), jnum(a, "last_error_time") ? jnum(a, "last_error_time") : now);
                else if(!last || now - last > 3 * std::max(every, 60.0) + 120) add("news", label, WARN, "stale: no good poll " + (last ? "since " + hm(last) : std::string("yet")), last ? last : now);
                else add("news", label, PASS, "last poll " + hm(last) + ": " + pystr(a.value("last_items", json(0))) + " items, " + pystr(a.value("new_today", json(0))) + " new today", last);
            }
        json store = state.value("store", json::object());
        double written = jnum(store, "last_write"), stale = jnum(cfg, "store_stale_sec") ? jnum(cfg, "store_stale_sec") : 1800;
        int m = nl.hour * 60 + nl.minute;
        bool session = weekday_ && m >= 600 && m < 960;
        if(session && (!written || now - written > stale))
            add("news", "news database", FAIL, "no new news item stored " + (written ? "since " + hm(written) : std::string("today")) + pf(" (more than %.0f min in the regular session): the APIs are failing or the manager is not polling", stale / 60), written ? written : now);
        else if(written) add("news", "news database", PASS, "last new item " + hm(written) + ", " + pystr(store.value("today_items", json(0))) + " items today, " + pystr(store.value("symbols", json(0))) + " symbols indexed", written);
        check_news_ingest(state);
        check_news_db(state);
    }
    void check_news_db(const json &state) {
        if(!state.contains("news_db") || !state["news_db"].is_object() || state["news_db"].empty()) return;
        const json &n = state["news_db"];
        if(n.contains("enabled") && n["enabled"].is_boolean() && !n["enabled"].get<bool>()) { add("news", "news object database", INFO, "off (news_db_enabled false in the news manager config)", now); return; }
        osam::Local nl = osam::local(now);
        bool busy = weekday() < 5 && nl.hour >= 4 && nl.hour < 20;
        bool running = n.contains("running") && n["running"].is_boolean() && n["running"].get<bool>();
        if(!running && n.contains("last_exit") && n["last_exit"] == 4)
            add("news", "news object database writer", FAIL, "osa_news_db exited 4: 20 failed passes in a row (a line that always fails; its log: logs/osa_news_db.log); the news manager restarts it with a backoff", now);
        else if(!running) add("news", "news object database writer", WARN, "osa_news_db is NOT running (last exit " + jget(n, "last_exit") + "): the news manager restarts it (shadow: nothing reads it yet)", now);
        else {
            std::string extra = (jnum(n, "restarts") ? ", " + pystr(n["restarts"]) + " restart(s)" : "") + (jnum(n, "hangs") ? ", " + pystr(n["hangs"]) + " hang(s) killed" : std::string());
            add("news", "news object database writer", extra.empty() ? PASS : WARN, "osa_news_db pid " + jget(n, "pid") + " running (" + (jstr(n, "phase").empty() ? "starting" : jstr(n, "phase")) + ")" + extra, now);
            double last = jnum(n, "last_commit");
            if(jstr(n, "phase") != "follow") add("news", "news object database commits", INFO, "first pass (every open store day, ~15 min the first time)", now);
            else if(!last) add("news", "news object database commits", busy ? WARN : INFO, "no commit yet", now);
            else { double age = now - last; add("news", "news object database commits", busy && age > 1800 ? WARN : PASS, pf("last commit %.0f min ago", age / 60), last); }
        }
        std::string bin = repo + "/cpp/bin/osa_news_db";
        if(access(bin.c_str(), X_OK) != 0) return;
        std::string yday = osam::strftime_local(now - 86400, "%Y-%m-%d");
        yday = osam::local_day(now).add_days(-1).iso();
        auto r = run({"nice", "-n", "10", bin, "--check", yday, "--data", data_dir}, 180);
        if(r.first == 124) { add("news", "news object database check", WARN, "--check " + yday + " did not finish: timed out", now); return; }
        auto ls = lines_of(strip(r.second));
        std::string what = ls.empty() ? "rc " + std::to_string(r.first) : ls.back();
        if(r.first == 0) add("news", "news object database check", PASS, what, now);
        else if(r.first == 2) add("news", "news object database check", INFO, "no database for " + yday + " yet", now);
        else add("news", "news object database check", FAIL, what, now);
    }
    void check_news_ingest(const json &state) {
        if(!state.contains("ingest") || !state["ingest"].is_object() || state["ingest"].empty()) return;
        const json &ing = state["ingest"];
        std::string var = fs::path(files.root).parent_path().string(), realtime = var + "/osa_monitor/realtime";
        std::string d = osam::strftime_local(now, "%Y-%m-%d");
        osam::Local nl = osam::local(now);
        bool busy = weekday() < 5 && nl.hour >= 4 && nl.hour < 20;
        bool running = ing.contains("running") && ing["running"].is_boolean() && ing["running"].get<bool>();
        if(!running) { add("news", "object database writer", busy ? FAIL : WARN, "osa_ingest is NOT running (last exit " + jget(ing, "last_exit") + "): the news manager restarts it; until then the news gate and the news window read the JSON files", now); return; }
        add("news", "object database writer", jnum(ing, "restarts") ? WARN : PASS, "osa_ingest pid " + jget(ing, "pid") + " running" + (jnum(ing, "restarts") ? ", " + pystr(ing["restarts"]) + " restart(s) today" : ""), now);
        std::string commit = realtime + "/" + d + "/commit.bin";
        std::ifstream cf(commit, std::ios::binary);
        char raw[64];
        uint32_t magic = 0;
        uint64_t gen = 0, records = 0;
        int64_t beat = 0;
        if(cf && cf.read(raw, 48)) { std::memcpy(&magic, raw, 4); std::memcpy(&gen, raw + 8, 8); std::memcpy(&records, raw + 16, 8); std::memcpy(&beat, raw + 40, 8); }
        if(magic != 0x4D43534F) add("news", "object database", WARN, "no database for " + d + " yet (" + commit + ")", now);
        else {
            double age = now - beat / 1e6;
            long long lines = 0;
            std::string news = data_dir + "/db/news/store/" + d + "/news.jsonl";
            if(!exists(news)) news = data_dir + "/news/store/" + d + "/news.jsonl";
            std::ifstream nf(news);
            std::string l;
            while(std::getline(nf, l)) if(!strip(l).empty()) lines++;
            long long behind = std::max(0LL, lines - (long long)records);
            if(age > 60) add("news", "object database", FAIL, "commit block of " + d + pf(" not beating for %.0f s (generation %llu): the writer is stuck", age, (unsigned long long)gen), beat / 1e6);
            else if(behind > 20) add("news", "object database", WARN, pf("%llu records, the day file has %lld lines: %lld behind", (unsigned long long)records, lines, behind), now);
            else add("news", "object database", PASS, pf("%llu records today (the day file: %lld lines), beat %.0f s ago", (unsigned long long)records, lines, age), beat / 1e6);
        }
        std::ifstream gf(realtime + "/news_gate.bin", std::ios::binary);
        char g[40];
        if(gf && gf.read(g, 40)) {
            uint32_t gm, used;
            int64_t gb;
            std::memcpy(&gm, g, 4); std::memcpy(&gb, g + 16, 8); std::memcpy(&used, g + 36, 4);
            double age = now - gb / 1e6;
            if(gm == 0x474E534F && age <= 60) add("news", "news gate table", PASS, pf("%u tickers, beat %.0f s ago", used, age), gb / 1e6);
            else add("news", "news gate table", WARN, pf("stale (%.0f s) or not a table: the trader's news gate reads the JSON files", age), now);
        } else add("news", "news gate table", WARN, "news_gate.bin missing: the news gate reads the JSON files", now);
        std::string cutoff = osam::strftime_local(now - 6 * 86400, "%Y-%m-%d");
        std::vector<std::string> old;
        for(auto &n : osam::listdir(realtime)) if(std::regex_match(n, std::regex(R"(\d{4}-\d\d-\d\d)")) && n < cutoff) old.push_back(n);
        if(!old.empty()) add("news", "object database archive", WARN, pf("%zu day folder(s) not archived (", old.size()) + old.front() + (old.size() > 1 ? " .. " + old.back() : "") + ")", now);
    }

    // ---- archive
    void check_public_lists() {
        json st = osam::read_json(fs::path(files.root).parent_path().string() + "/osa_sip_public_status.json", json());
        if(!st.is_object()) return;
        std::vector<std::string> keys;
        for(auto it = st.begin(); it != st.end(); ++it) keys.push_back(it.key());
        std::sort(keys.begin(), keys.end());
        for(auto &k : keys) {
            const json &e = st[k];
            if(!e.is_object() || !e.contains("skipped") || !osam::json(e["skipped"]).is_string() || e["skipped"].get<std::string>().empty()) continue;
            std::string lk;
            if(e.contains("leaks") && e["leaks"].is_array()) for(size_t i = 0; i < e["leaks"].size() && i < 3; i++) lk += (i ? ", " : "") + pystr(e["leaks"][i]);
            add("website", "public " + k + " list", WARN, "public list skipped: price found at " + jstr(e, "skipped") + " (" + lk + ")");
        }
    }
    void check_archive() {
        std::string sip = data_dir + "/screeners/sip/reports/archive";
        std::set<std::string> live, hist;
        static const std::regex re(R"(_(\d{8}_\d{6})\.(csv|html|png)$)");
        for(auto pr : std::vector<std::pair<std::string, std::set<std::string> *>>{{sip, &live}, {sip + "/history", &hist}})
            for(auto &p : globv(pr.first + "/sip_*_[0-9]*_[0-9]*.*")) { std::smatch m; if(std::regex_search(p, m, re)) pr.second->insert(m[1]); }
        if(!fs::is_directory(sip)) { add("archive", "SIP report archive", runs.empty() ? INFO : WARN, "no " + sip); return; }
        std::set<std::string> all = live;
        all.insert(hist.begin(), hist.end());
        std::vector<const json *> missing;
        int good = 0;
        for(auto &r : runs) {
            if(jstr(r, "result") != "ok") continue;
            good++;
            auto it = infos.find(&r);
            bool ok;
            if(it != infos.end() && it->second.has_stamp) ok = all.count(it->second.stamp) > 0;
            else {
                double lo = jnum(r, "start") - 5, hi = end_or_now(r) + 5;
                ok = false;
                for(auto &s : all) { auto t = stamp_time("x_" + s + ".csv"); double v = t ? *t : 0; if(lo <= v && v <= hi) { ok = true; break; } }
            }
            if(!ok) missing.push_back(&r);
        }
        if(!missing.empty()) add("archive", "run archived", ERROR, pf("%zu of %d good run(s) have no archived report set in screeners/sip/reports/archive (first ", missing.size(), good) + hm(jnum(*missing[0], "start")) + ")", jnum(*missing[0], "start"));
        else if(good) add("archive", "run archived", PASS, pf("all %d good run(s) have their archived report set", good));
        if((int)live.size() > DEFAULT_KEEP_RUNS + 2) add("archive", "archive pruning", WARN, pf("%zu runs in reports/archive, more than --keep-runs %d: older runs are not being moved to archive/history", live.size(), DEFAULT_KEEP_RUNS));
        else add("archive", "archive pruning", PASS, pf("%zu run(s) in reports/archive (keep %d), %zu in archive/history", live.size(), DEFAULT_KEEP_RUNS, hist.size()));
        if(is_today) {
            auto ts = tree_size(data_dir + "/screeners/sip");
            add("archive", "SIP data size", INFO, pf("screeners/sip holds %lld files, ", ts.second) + human_bytes(ts.first));
            struct statvfs v;
            if(statvfs(data_dir.c_str(), &v) == 0) {
                double total = (double)v.f_blocks * v.f_frsize, freeb = (double)v.f_bavail * v.f_frsize;
                double fr = total ? freeb / total : 1;
                add("archive", "disk space", fr < 0.05 ? ERROR : fr < 0.10 ? WARN : PASS, human_bytes(freeb) + " free of " + human_bytes(total) + pf(" (%.0f%%) on the osa_data file system", fr * 100));
            } else add("archive", "disk space", WARN, "could not read the disk usage");
            check_update_stamp();
        }
    }
    void check_update_stamp() {
        const json *last = nullptr;
        for(auto &r : history) if(jstr(r, "result") == "ok" && jnum(r, "end")) last = &r;
        if(!last) return;
        std::string p = data_dir + "/all_stocks/osa_sip_last_update.txt";
        bool ok;
        std::string t = strip(osam::read_text(p, &ok));
        char *e = nullptr;
        double stamp = ok && !t.empty() ? strtod(t.c_str(), &e) : 0;
        if(!ok || t.empty() || (e && *e)) { add("archive", "website update stamp", WARN, "cannot read " + p); return; }
        double end = jnum(*last, "end");
        if(stamp < end - 300)
            add("archive", "website update stamp", ERROR, "osa_sip_last_update.txt says " + osam::strftime_local(stamp, "%m/%d %H:%M") + ", but the last good run ended " + osam::strftime_local(end, "%m/%d %H:%M") + ": its stamp was not written", end);
        else add("archive", "website update stamp", PASS, "osa_sip_last_update.txt " + osam::strftime_local(stamp, "%m/%d %H:%M:%S") + " matches the last good run");
    }
    void check_logs() {
        if(!fs::is_directory(logs)) { add("logs", "log folder", ERROR, "no log folder " + logs); return; }
        if(is_today) {
            auto ts = tree_size(logs);
            add("logs", "log folder size", INFO, pf("%lld files, ", ts.second) + human_bytes(ts.first) + " under " + logs);
            for(auto &nl : std::vector<std::pair<std::string, double>>{{"osa_sip.log", 10}, {"osa_sip_manager.log", 5}}) {
                std::string p = logs + "/" + nl.first;
                struct stat st;
                if(stat(p.c_str(), &st) == 0) add("logs", nl.first + " size", st.st_size <= nl.second * 1.1 * 1048576 ? PASS : WARN, human_bytes((double)st.st_size) + " (rotates at " + pf("%.0f", nl.second) + " MB)");
            }
            double cutoff = now - (log_keep_days + 1) * 86400.0;
            std::vector<std::string> old;
            for(auto &p : globv(logs + "/*_[0-9]*_[0-9]*.log")) { auto t = stamp_time(p); if((t ? *t : now) < cutoff) old.push_back(p); }
            if(!old.empty()) { std::sort(old.begin(), old.end()); add("logs", "log purge backlog", WARN, pf("%zu per-run log(s) older than %d days are still in ", old.size(), log_keep_days) + logs + " (e.g. " + fs::path(old[0]).filename().string() + "): the purge is not keeping up"); }
            else add("logs", "log purge backlog", PASS, pf("no per-run logs older than %d days", log_keep_days));
            const CronJob &rot = CRON_JOBS[2];
            bool rotate_on = exists(repo + "/automate/osa_log_rotate.sh") && !cron_lines(rot).empty();
            if(rotate_on && due(at(cron_time(rot)), 30 * 60)) {
                long long stale = 0;
                for(auto &p : globv(logs + "/*_[0-9]*_[0-9]*.log")) { auto t = stamp_time(p); if((t ? *t : now) < day_start - 86400) stale++; }
                if(stale) add("logs", "log rotation backlog", WARN, pf("%lld per-run log(s) from before yesterday were not moved to logs/archive by the rotation", stale));
            }
            std::vector<std::string> arch, old_days;
            for(auto &d : globv(logs + "/archive/[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]")) if(fs::is_directory(d)) arch.push_back(d);
            for(auto &d : arch) {
                std::string b = fs::path(d).filename().string();
                struct tm tm = {};
                if(!strptime(b.c_str(), "%Y%m%d", &tm)) continue;
                tm.tm_hour = 12; tm.tm_isdst = -1;
                double dd = (double)mktime(&tm), today12 = osam::at_time(day, "12:00");
                long long days = (long long)std::llround((today12 - dd) / 86400.0);
                if(days > log_keep_days + 1) old_days.push_back(b);
            }
            if(!old_days.empty()) add("logs", "log archive purge", WARN, pf("%zu logs/archive day folder(s) older than %d days remain (oldest ", old_days.size(), log_keep_days) + *std::min_element(old_days.begin(), old_days.end()) + ")");
            else if(!arch.empty()) add("logs", "log archive purge", PASS, pf("%zu logs/archive day folder(s), none past %d days", arch.size(), log_keep_days));
        }
        size_t lg = day_logs("run_osa_sip_model_mgr_").size(), n = runs.size();
        if(n || lg) add("logs", "SIP run logs of the day", lg >= n ? PASS : WARN, pf("%zu run_osa_sip_model_mgr log(s) for %zu run(s)", lg, n));
    }

    std::map<std::string, int> counts() const {
        std::map<std::string, int> c;
        for(auto &s : STATUSES) c[s] = 0;
        for(auto &r : rows) c[r.status]++;
        return c;
    }
    std::string overall() const {
        int worst = 0;
        for(auto &r : rows) worst = std::max(worst, severity(r.status));
        for(const char *s : {"FAIL", "ERROR", "WARN"}) if(severity(s) == worst) return s;
        return PASS;
    }
};

// ---- output
std::string ansi(const std::string &s) {
    if(s == "PASS") return "\033[32m";
    if(s == "FAIL") return "\033[1;31m";
    if(s == "ERROR") return "\033[31m";
    if(s == "WARN") return "\033[33m";
    return "\033[34m";
}
std::string color(const std::string &t, const std::string &s, bool on) { return on ? ansi(s) + t + "\033[0m" : t; }
std::string padr(const std::string &s, size_t w) { return s.size() >= w ? s : s + std::string(w - s.size(), ' '); }
std::string render(const Checker &c, bool use_color, int width) {
    auto cnt = c.counts();
    std::string ov = c.overall();
    char title[128];
    struct tm t = {};
    t.tm_year = c.day.y - 1900; t.tm_mon = c.day.m - 1; t.tm_mday = c.day.d; t.tm_hour = 12; t.tm_isdst = -1;
    mktime(&t);
    strftime(title, sizeof title, "OSA SIP process check  %a %m/%d/%Y", &t);
    std::vector<std::string> lines;
    lines.push_back(use_color ? std::string("\033[1m") + title + "\033[0m" : title);
    lines.push_back("checked " + osam::strftime_local(c.now, "%m/%d/%Y %H:%M:%S %Z") + "   overall: " + color(ov, ov, use_color));
    std::string rule(std::min(width, 120), '-');
    lines.push_back(rule);
    std::string head = padr("TIME", 8) + "  " + padr("STATUS", 9) + "  " + padr("CATEGORY", 8) + "  " + padr("CHECK", 28) + "  DETAIL";
    lines.push_back(use_color ? "\033[1m" + head + "\033[0m" : head);
    size_t indent = 8 + 2 + 9 + 2 + 8 + 2 + 28 + 2, dwidth = std::max<size_t>(40, width - indent);
    for(auto &r : c.rows) {
        std::string detail = r.detail;
        std::vector<std::string> chunks;
        while(detail.size() > dwidth) {
            size_t cut = detail.rfind(' ', dwidth - 1);
            if(cut == std::string::npos || cut <= dwidth / 2) cut = dwidth;
            chunks.push_back(detail.substr(0, cut));
            detail = detail.substr(cut);
            size_t a = detail.find_first_not_of(" \t\n\r\f\v");
            detail = a == std::string::npos ? "" : detail.substr(a);
        }
        chunks.push_back(detail);
        lines.push_back(padr(r.time.empty() ? "--" : r.time, 8) + "  " + color(padr(r.status, 9), r.status, use_color) + "  " + padr(r.category, 8) + "  " + padr(r.check.substr(0, 28), 28) + "  " + chunks[0]);
        for(size_t i = 1; i < chunks.size(); i++) lines.push_back(std::string(indent, ' ') + chunks[i]);
    }
    lines.push_back(rule);
    std::string sum;
    for(auto &s : STATUSES) sum += (sum.empty() ? "" : "  ") + color(s + " " + std::to_string(cnt[s]), s, use_color);
    lines.push_back(sum + pf("   %zu SIP run(s)", c.runs.size()));
    std::string out;
    for(size_t i = 0; i < lines.size(); i++) out += (i ? "\n" : "") + lines[i];
    return out;
}
// Python csv.DictWriter: minimal quoting, "" escaping, \r\n line ends
std::string csv_field(const std::string &v) {
    if(v.find_first_of(",\"\r\n") == std::string::npos) return v;
    std::string o = "\"";
    for(char ch : v) { if(ch == '"') o += "\"\""; else o += ch; }
    return o + "\"";
}
bool write_csv(const std::string &path, const std::vector<std::string> &fields, const std::vector<std::map<std::string, std::string>> &rows) {
    std::string tmp = path + "." + std::to_string(getpid()) + ".tmp";
    std::ofstream o(tmp, std::ios::binary);
    for(size_t i = 0; i < fields.size(); i++) o << (i ? "," : "") << csv_field(fields[i]);
    o << "\r\n";
    for(auto &r : rows) {
        for(size_t i = 0; i < fields.size(); i++) { auto it = r.find(fields[i]); o << (i ? "," : "") << csv_field(it == r.end() ? "" : it->second); }
        o << "\r\n";
    }
    o.close();
    return std::rename(tmp.c_str(), path.c_str()) == 0;
}
const std::vector<std::string> RUN_FIELDS = {"date", "start", "end", "minutes", "expected_min", "profile", "kind", "reason", "result", "rc", "analyzed", "gainers", "daytrade", "source", "errors", "log"};
// a CSV cell of a JSON value as csv writes Python objects: None -> '', else str()
std::string cell(const json &o, const char *k) { if(!o.is_object() || !o.contains(k) || o[k].is_null()) return ""; return pystr(o[k]); }
std::vector<std::map<std::string, std::string>> run_rows(const Checker &c) {
    std::vector<std::map<std::string, std::string>> out;
    for(auto &r : c.runs) {
        auto it = c.infos.find(&r);
        const Checker::LogInfo *info = it == c.infos.end() ? nullptr : &it->second;
        std::map<std::string, std::string> m = {{"date", c.iso()}, {"start", hm(jnum(r, "start"))}, {"end", hm(jnum(r, "end"))}, {"minutes", pf("%.2f", jnum(r, "duration") / 60)},
                                                {"expected_min", pf("%.2f", jnum(r, "estimate") / 60)}, {"profile", cell(r, "profile")}, {"kind", cell(r, "kind")}, {"reason", cell(r, "reason")},
                                                {"result", cell(r, "result")}, {"rc", cell(r, "rc")}, {"log", r.contains("log") && r["log"].is_string() ? r["log"].get<std::string>() : ""}};
        m["analyzed"] = info && info->has_analyzed ? std::to_string(info->analyzed) : "";
        m["gainers"] = info && info->has_phase ? std::to_string(info->gainers) : "";
        m["daytrade"] = info && info->has_daytrade ? std::to_string(info->daytrade) : "";
        m["source"] = info ? info->source : "";
        m["errors"] = info ? std::to_string(info->errors.size()) : "";
        out.push_back(m);
    }
    return out;
}
void update_index(const std::string &out_dir, const json &entry, int keep_days) {
    std::string path = out_dir + "/sip_process_check_index.json";
    json index = osam::read_json(path, json::object());
    json days = json::array();
    if(index.is_object() && index.contains("days") && index["days"].is_array()) for(auto &d : index["days"]) if(jstr(d, "date") != jstr(entry, "date")) days.push_back(d);
    days.push_back(entry);
    std::vector<json> v(days.begin(), days.end());
    std::stable_sort(v.begin(), v.end(), [](const json &a, const json &b) { return jstr(a, "date") > jstr(b, "date"); });
    if((int)v.size() > keep_days) v.resize(keep_days);
    json st = json::array();
    for(auto &s : STATUSES) st.push_back(s);
    json out = {{"generated", osam::wall_now()}, {"generated_text", osam::strftime_local(osam::wall_now(), "%Y-%m-%d %H:%M:%S %Z")}, {"statuses", st}, {"days", v}};
    osam::write_json(path, out);
}
void prune_outputs(const std::string &out_dir, int keep_days, double now) {
    std::string cutoff = osam::strftime_local(now - keep_days * 86400.0, "%Y%m%d");
    static const std::regex re(R"(_(\d{8})\.(csv|png|txt)$)");
    for(auto &p : globv(out_dir + "/sip_process_*_[0-9]*.*")) { std::smatch m; if(std::regex_search(p, m, re) && m[1].str() < cutoff) unlink(p.c_str()); }
}
std::optional<std::vector<std::string>> read_crontab_lines(const std::string &text, bool ok) {
    if(!ok) return std::nullopt;
    std::vector<std::string> out;
    static const std::regex env_re(R"(^[A-Za-z_][A-Za-z0-9_]*=)");
    for(auto &l : lines_of(text)) { std::string s = strip(l); if(!s.empty() && s[0] != '#' && !std::regex_search(s, env_re)) out.push_back(s); }
    return out;
}

// ---- the PNG: the run timeline by profile + cron jobs, the run times against the expected, the status count per
// category (proc_check.plot's three panels, its palette and sizes: 14 x 9.6 in at 110 dpi), in cairo
struct RGB { double r, g, b; };
RGB hexc(const char *h) { unsigned v = (unsigned)strtoul(h + 1, nullptr, 16); return {((v >> 16) & 255) / 255.0, ((v >> 8) & 255) / 255.0, (v & 255) / 255.0}; }
RGB status_color(const std::string &s) {
    if(s == "PASS") return hexc("#0ca30c");
    if(s == "FAIL") return hexc("#d03b3b");
    if(s == "ERROR") return hexc("#ec835a");
    if(s == "WARN") return hexc("#fab219");
    if(s == "NO IMPACT") return hexc("#2a78d6");
    return hexc("#9b9a95");
}
RGB result_color(const std::string &r) {
    if(r == "ok") return hexc("#0ca30c");
    if(r == "running" || r == "busy") return hexc("#2a78d6");
    if(r == "stopped") return hexc("#fab219");
    if(r == "failed") return hexc("#d03b3b");
    return hexc("#9b9a95");
}
void setc(cairo_t *cr, RGB c, double a = 1) { cairo_set_source_rgba(cr, c.r, c.g, c.b, a); }
void text(cairo_t *cr, double x, double y, const std::string &t, double size, RGB c, const char *align = "left", bool bold = false, const char *valign = "center") {
    cairo_select_font_face(cr, "DejaVu Sans", CAIRO_FONT_SLANT_NORMAL, bold ? CAIRO_FONT_WEIGHT_BOLD : CAIRO_FONT_WEIGHT_NORMAL);
    cairo_set_font_size(cr, size);
    cairo_text_extents_t e;
    cairo_text_extents(cr, t.c_str(), &e);
    double dx = std::string(align) == "center" ? -e.x_advance / 2 : std::string(align) == "right" ? -e.x_advance : 0;
    double dy = std::string(valign) == "center" ? size * 0.36 : std::string(valign) == "bottom" ? 0 : size * 0.8;
    setc(cr, c);
    cairo_move_to(cr, x + dx, y + dy);
    cairo_show_text(cr, t.c_str());
}
std::string plot_png(const Checker &ch, const std::string &path) {
    const double W = 1540, H = 1056, PT = 110.0 / 72.0;      // points -> pixels at 110 dpi
    cairo_surface_t *sf = cairo_image_surface_create(CAIRO_FORMAT_RGB24, (int)W, (int)H);
    if(cairo_surface_status(sf) != CAIRO_STATUS_SUCCESS) return "cairo could not make the image";
    cairo_t *cr = cairo_create(sf);
    RGB ink = hexc("#0b0b0b"), muted = hexc("#52514e"), grid = hexc("#e4e3df"), surface = hexc("#fcfcfb"), band = hexc("#f0efec");
    setc(cr, surface);
    cairo_paint(cr);
    // the figure layout: gridspec 3 x 1, ratios 2.2 / 1.4 / 1.5, hspace 0.55, left .09 right .98 top .92 bottom .06
    double L = 0.09 * W, R = 0.98 * W, top = (1 - 0.92) * H, bottom = (1 - 0.06) * H;
    double total = bottom - top, ratios[3] = {2.2, 1.4, 1.5}, rs = 5.1, hs = 0.55;
    double unit = total / (rs + hs * 2 * (rs / 3) / 1.0 * 0 + hs * 2 * (rs / 3));
    double hpanel[3], ypanel[3], gap = hs * unit * (rs / 3);
    unit = (total - 2 * gap) / rs;
    double y = top;
    for(int i = 0; i < 3; i++) { hpanel[i] = ratios[i] * unit; ypanel[i] = y; y += hpanel[i] + gap; }
    char title[160];
    struct tm t = {};
    t.tm_year = ch.day.y - 1900; t.tm_mon = ch.day.m - 1; t.tm_mday = ch.day.d; t.tm_hour = 12; t.tm_isdst = -1;
    mktime(&t);
    strftime(title, sizeof title, "OSA SIP process check - %A %m/%d/%Y", &t);
    text(cr, L, (1 - 0.965) * H, title, 15 * PT, ink, "left", true);
    auto cnt = ch.counts();
    std::string sum = "overall " + ch.overall() + "  ";
    for(auto &st : STATUSES) if(cnt[st]) sum += "  " + st + " " + std::to_string(cnt[st]);
    text(cr, R, (1 - 0.965) * H, sum, 10 * PT, muted, "right");
    auto xh = [&](double hours) { return L + (R - L) * hours / 24.0; };
    auto hrs = [&](double ts) { return (ts - ch.day_start) / 3600.0; };
    auto axes = [&](int i) {
        cairo_set_line_width(cr, 1);
        setc(cr, grid);
        cairo_move_to(cr, L, ypanel[i]); cairo_line_to(cr, L, ypanel[i] + hpanel[i]); cairo_line_to(cr, R, ypanel[i] + hpanel[i]);
        cairo_stroke(cr);
    };
    auto hour_ticks = [&](int i) {
        for(int h = 0; h <= 24; h += 2) text(cr, xh(h), ypanel[i] + hpanel[i] + 4, pf("%02d:00", h), 8.5 * PT, muted, "center", false, "top");
    };
    // 1. the timeline
    std::vector<std::string> profiles;
    for(auto &p : ch.config["profile_order"]) profiles.push_back(p.get<std::string>());
    for(auto &r : ch.runs) { std::string p = jget(r, "profile"); if(std::find(profiles.begin(), profiles.end(), p) == profiles.end()) profiles.push_back(p); }
    std::vector<std::string> rows = profiles;
    rows.push_back("cron jobs");
    int n = (int)rows.size();
    double y0 = ypanel[0], h0 = hpanel[0], ylo = -1.1, yhi = n - 0.1;
    auto yv = [&](double v) { return y0 + h0 * (yhi - v) / (yhi - ylo); };
    auto yrow = [&](const std::string &p) { auto it = std::find(rows.begin(), rows.end(), p); return (double)(n - 1 - (it - rows.begin())); };
    int wi = 0;
    for(auto &w : ch.config["windows"]) {
        double s0 = hrs(ch.at(w[0].get<std::string>())), e0 = hrs(ch.at(w[1].get<std::string>()));
        if(wi % 2 == 0) { setc(cr, band); cairo_rectangle(cr, xh(s0), y0, xh(e0) - xh(s0), h0); cairo_fill(cr); }
        text(cr, (xh(s0) + xh(e0)) / 2, yv(n - 0.35), pystr(w[2]) + "m", 7.5 * PT, muted, "center", false, "bottom");
        wi++;
    }
    for(auto &a : ch.config["anchors"]) {
        double tt = hrs(ch.at(jstr(a, "at")));
        setc(cr, muted);
        double dash[] = {4, 3};
        cairo_set_dash(cr, dash, 2, 0);
        cairo_set_line_width(cr, 1);
        cairo_move_to(cr, xh(tt), y0); cairo_line_to(cr, xh(tt), y0 + h0);
        cairo_stroke(cr);
        cairo_set_dash(cr, nullptr, 0, 0);
        text(cr, xh(tt + 0.08), yv(-0.88), jstr(a, "at") + " " + jstr(a, "name"), 7.5 * PT, muted);
    }
    double barh = (yv(0) - yv(0.6));
    for(auto &r : ch.runs) {
        double s0 = hrs(jnum(r, "start")), w = std::max(jnum(r, "duration") / 3600.0, 0.02), yy = yrow(jget(r, "profile"));
        setc(cr, result_color(jstr(r, "result")));
        cairo_rectangle(cr, xh(s0), yv(yy) - barh / 2, std::max(1.0, xh(s0 + w) - xh(s0)), barh);
        cairo_fill_preserve(cr);
        setc(cr, surface);
        cairo_set_line_width(cr, 0.6);
        cairo_stroke(cr);
    }
    std::vector<const Row *> jobs;
    for(auto &rw : ch.rows) if(rw.ts) for(auto &j : CRON_JOBS) if(rw.check == j.name) jobs.push_back(&rw);
    std::stable_sort(jobs.begin(), jobs.end(), [](const Row *a, const Row *b) { return a->ts < b->ts; });
    double ycj = yrow("cron jobs");
    for(size_t i = 0; i < jobs.size(); i++) {
        double xx = xh(hrs(jobs[i]->ts)), yy = yv(ycj), d = 8 * PT / 2;
        setc(cr, status_color(jobs[i]->status));
        cairo_move_to(cr, xx, yy - d); cairo_line_to(cr, xx + d, yy); cairo_line_to(cr, xx, yy + d); cairo_line_to(cr, xx - d, yy); cairo_close_path(cr);
        cairo_fill(cr);
        if(i % 2 == 0) text(cr, xx, yv(ycj + 0.3), jobs[i]->check, 7.5 * PT, ink, "center", false, "bottom");
        else text(cr, xx, yv(ycj - 0.42), jobs[i]->check, 7.5 * PT, ink, "center", false, "top");
    }
    for(auto &rname : rows) text(cr, L - 6, yv(yrow(rname)), rname, 8.5 * PT, muted, "right");
    axes(0);
    hour_ticks(0);
    text(cr, L, y0 - 14, "Runs by profile and cron jobs (US Eastern); shading = cadence windows, dashed = anchor runs", 10 * PT, ink, "left", false, "bottom");
    {   // the legend under the timeline
        double lx = L, ly = y0 + h0 + 0.16 * h0 + 10;
        for(const char *k : {"ok", "stopped", "failed", "busy"}) {
            setc(cr, result_color(k)); cairo_rectangle(cr, lx, ly - 5, 14, 10); cairo_fill(cr);
            text(cr, lx + 18, ly, k, 8 * PT, ink); lx += 90;
        }
        for(const char *s2 : {"PASS", "WARN", "FAIL"}) {
            setc(cr, status_color(s2));
            cairo_move_to(cr, lx + 6, ly - 6); cairo_line_to(cr, lx + 12, ly); cairo_line_to(cr, lx + 6, ly + 6); cairo_line_to(cr, lx, ly); cairo_close_path(cr); cairo_fill(cr);
            text(cr, lx + 18, ly, std::string("job ") + s2, 8 * PT, ink); lx += 110;
        }
    }
    // 2. the run times
    double y1 = ypanel[1], h1 = hpanel[1];
    double ymax = 0;
    for(auto &r : ch.runs) ymax = std::max({ymax, jnum(r, "duration") / 60.0, jnum(r, "estimate") / 60.0});
    if(ymax <= 0) ymax = 1;
    double step = std::pow(10, std::floor(std::log10(ymax / 4)));
    for(double m : {1.0, 2.0, 2.5, 5.0, 10.0}) if(ymax / (step * m) <= 6) { step *= m; break; }
    double ytop = std::ceil(ymax * 1.05 / step) * step;
    auto y2 = [&](double v) { return y1 + h1 * (1 - v / ytop); };
    for(double v = 0; v <= ytop + 1e-9; v += step) {
        setc(cr, grid); cairo_set_line_width(cr, 0.8);
        cairo_move_to(cr, L, y2(v)); cairo_line_to(cr, R, y2(v)); cairo_stroke(cr);
        text(cr, L - 6, y2(v), pf(step < 1 ? "%.1f" : "%.0f", v), 8.5 * PT, muted, "right");
    }
    if(ch.runs.empty()) text(cr, xh(12), y1 + h1 / 2, "no SIP runs", 10 * PT, muted, "center");
    for(auto &r : ch.runs) {
        double xx = xh(hrs(jnum(r, "start"))), bw = xh(0.07) - xh(0), v = jnum(r, "duration") / 60.0;
        setc(cr, result_color(jstr(r, "result")));
        cairo_rectangle(cr, xx - bw / 2, y2(v), bw, y2(0) - y2(v));
        cairo_fill(cr);
        double e = jnum(r, "estimate") / 60.0;
        setc(cr, ink); cairo_set_line_width(cr, 2);
        cairo_move_to(cr, xx - 5, y2(e)); cairo_line_to(cr, xx + 5, y2(e)); cairo_stroke(cr);
    }
    if(!ch.runs.empty()) {
        setc(cr, ink); cairo_set_line_width(cr, 2);
        cairo_move_to(cr, R - 100, y1 + 8); cairo_line_to(cr, R - 88, y1 + 8); cairo_stroke(cr);
        text(cr, R - 84, y1 + 8, "expected", 8 * PT, ink);
    }
    axes(1);
    hour_ticks(1);
    cairo_save(cr);
    cairo_translate(cr, L - 48, y1 + h1 / 2);
    cairo_rotate(cr, -M_PI / 2);
    text(cr, 0, 0, "minutes", 9 * PT, muted, "center");
    cairo_restore(cr);
    text(cr, L, y1 - 8, "Run time of each SIP run (bar) and the expected time (tick)", 10 * PT, ink, "left", false, "bottom");
    // 3. the status count per category, stacked
    double y3 = ypanel[2], h3 = hpanel[2];
    std::vector<std::string> cats;
    for(auto &c : CATEGORIES) for(auto &rw : ch.rows) if(rw.category == c) { cats.push_back(c); break; }
    int maxn = 1;
    for(auto &c : cats) { int k = 0; for(auto &rw : ch.rows) if(rw.category == c) k++; maxn = std::max(maxn, k); }
    double xstep = std::pow(10, std::floor(std::log10(std::max(1.0, maxn / 4.0))));
    for(double m : {1.0, 2.0, 2.5, 5.0, 10.0}) if(maxn / (xstep * m) <= 8) { xstep *= m; break; }
    double xmax = std::ceil(maxn * 1.05 / xstep) * xstep;
    auto x3 = [&](double v) { return L + (R - L) * v / xmax; };
    for(double v = 0; v <= xmax + 1e-9; v += xstep) {
        setc(cr, grid); cairo_set_line_width(cr, 0.8);
        cairo_move_to(cr, x3(v), y3); cairo_line_to(cr, x3(v), y3 + h3); cairo_stroke(cr);
        text(cr, x3(v), y3 + h3 + 4, pf("%.0f", v), 8.5 * PT, muted, "center", false, "top");
    }
    double rowh = cats.empty() ? 0 : h3 / cats.size();
    const std::vector<std::string> order = {"PASS", "INFO", "NO IMPACT", "WARN", "ERROR", "FAIL"};
    for(size_t ci = 0; ci < cats.size(); ci++) {
        double left = 0, yc = y3 + rowh * (ci + 0.5);
        for(auto &st : order) {
            int k = 0;
            for(auto &rw : ch.rows) if(rw.category == cats[ci] && rw.status == st) k++;
            if(!k) continue;
            setc(cr, status_color(st));
            cairo_rectangle(cr, x3(left), yc - rowh * 0.3, x3(left + k) - x3(left), rowh * 0.6);
            cairo_fill_preserve(cr);
            setc(cr, surface); cairo_set_line_width(cr, 2); cairo_stroke(cr);
            left += k;
        }
        text(cr, L - 6, yc, cats[ci], 8.5 * PT, muted, "right");
    }
    axes(2);
    text(cr, L, y3 - 8, "Checks by category and status", 10 * PT, ink, "left", false, "bottom");
    {
        double lx = R;
        for(auto it = order.rbegin(); it != order.rend(); ++it) {
            bool used = false;
            for(auto &rw : ch.rows) if(rw.status == *it) used = true;
            if(!used) continue;
            cairo_select_font_face(cr, "DejaVu Sans", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_NORMAL);
            cairo_set_font_size(cr, 8 * PT);
            cairo_text_extents_t e;
            cairo_text_extents(cr, it->c_str(), &e);
            lx -= e.x_advance + 26;
            setc(cr, status_color(*it)); cairo_rectangle(cr, lx, y3 - 14, 14, 10); cairo_fill(cr);
            text(cr, lx + 18, y3 - 9, *it, 8 * PT, ink);
        }
    }
    cairo_destroy(cr);
    std::string tmp = path + "." + std::to_string(getpid()) + ".tmp.png";
    cairo_status_t st = cairo_surface_write_to_png(sf, tmp.c_str());
    cairo_surface_destroy(sf);
    if(st != CAIRO_STATUS_SUCCESS) { unlink(tmp.c_str()); return std::string("cairo: ") + cairo_status_to_string(st); }
    std::rename(tmp.c_str(), path.c_str());
    return "";
}
}  // namespace pc

int main(int argc, char **argv) {
    using namespace pc;
    osam::init_tz();
    std::string date, out, color_mode = "auto", crontab_file, now_s;
    int days = 1, keep_days = 90;
    bool quiet = false, no_png = false;
    for(int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto val = [&](std::string &v) { if(i + 1 >= argc) return false; v = argv[++i]; return true; };
        auto ival = [&](int &v) { std::string s; if(!val(s) || !isdigits(s)) return false; v = std::stoi(s); return true; };
        bool ok = true;
        if(a == "--date") ok = val(date);
        else if(a == "--days") ok = ival(days);
        else if(a == "--out") ok = val(out);
        else if(a == "--color") ok = val(color_mode) && (color_mode == "auto" || color_mode == "always" || color_mode == "never");
        else if(a == "--quiet") quiet = true;
        else if(a == "--no-png") no_png = true;
        else if(a == "--keep-days") ok = ival(keep_days);
        else if(a == "--crontab") ok = val(crontab_file);
        else if(a == "--now") ok = val(now_s);
        else if(a == "-h" || a == "--help") { std::printf("usage: osa_sip_process_check [--date YYYY-MM-DD|today|yesterday] [--days N] [--out DIR] [--color auto|always|never] [--quiet] [--no-png] [--keep-days N] [--crontab FILE]\n"); return 0; }
        else ok = false;
        if(!ok) { std::fprintf(stderr, "osa_sip_process_check: bad option %s\n", a.c_str()); return 64; }
    }
    if(days < 1 || keep_days < 1) { std::fprintf(stderr, "error: --days and --keep-days must be 1 or more\n"); return 64; }
    double now = osam::wall_now();
    if(!now_s.empty()) {
        struct tm tm = {};
        const char *f = std::count(now_s.begin(), now_s.end(), ':') == 2 ? "%Y-%m-%d %H:%M:%S" : "%Y-%m-%d %H:%M";
        if(!strptime(now_s.c_str(), f, &tm)) { std::fprintf(stderr, "error: --now\n"); return 64; }
        tm.tm_isdst = -1;
        now = (double)mktime(&tm);
    }
    osam::Date today = osam::local_day(now), last = today;
    if(date == "yesterday") last = osam::local_day(osam::at_time(today, "12:00") - 86400);
    else if(!date.empty() && date != "today") {
        struct tm tm = {};
        const char *e = strptime(date.c_str(), "%Y-%m-%d", &tm);
        if(!e || *e) { std::fprintf(stderr, "error: --date must be YYYY-MM-DD, today or yesterday, not %s\n", date.c_str()); return 64; }
        tm.tm_hour = 12; tm.tm_isdst = -1;
        last = osam::local_day((double)mktime(&tm));
    }
    std::string data_dir = envne("OSA_DATA", envne("OSAdata", envne("HOME") + "/osa_data"));
    std::string logs = envne("OSAlogs", data_dir + "/logs"), proc = envne("OSAproc", data_dir + "/proc");
    std::string out_dir = out.empty() ? proc + "/admin/osa_process_checking/sip" : out;
    std::string repo = envne("OSA_REPO", envne("HOME") + "/git/osa_prod");
    std::string manager_dir = envne("OSA_SIP_MANAGER_DIR", envne("OSAvar", data_dir + "/var") + "/osa_sip_manager");
    osam::Files files(manager_dir);
    json config;
    try { config = osam::sip::load_config(files.config()); }
    catch(const std::exception &e) { std::fprintf(stderr, "error: the SIP manager config: %s\n", e.what()); return 1; }
    std::optional<std::vector<std::string>> crontab;
    if(!crontab_file.empty()) {
        bool ok;
        std::string t = osam::read_text(crontab_file, &ok);
        if(!ok) { std::fprintf(stderr, "error: cannot read %s\n", crontab_file.c_str()); return 64; }
        crontab = read_crontab_lines(t, true);
    } else {
        auto r = run({"crontab", "-l"}, 20);
        if(r.first == 124 || r.first == 127) crontab = std::nullopt;
        else if(r.first != 0) crontab = std::vector<std::string>();
        else crontab = read_crontab_lines(r.second, true);
    }
    int keep_logs = 30;
    std::string kl = envne("OSA_LOG_KEEP_DAYS", "30");
    if(isdigits(kl)) keep_logs = std::stoi(kl);
    bool use_color = color_mode == "always" || (color_mode == "auto" && isatty(1) && envne("TERM") != "dumb" && envne("NO_COLOR").empty());
    osam::makedirs(out_dir);
    int worst = 0;
    for(int k = days - 1; k >= 0; k--) {
        osam::Date d = osam::local_day(osam::at_time(last, "12:00") - k * 86400.0);
        if(osam::at_time(d, "00:00") > osam::at_time(today, "00:00")) continue;
        bool is_today = d.y == today.y && d.m == today.m && d.d == today.d;
        Checker ch(d, now, data_dir, logs, manager_dir, repo, config, crontab, keep_logs, is_today);
        ch.run_all();
        std::string ds = ch.ymd(), base = out_dir + "/sip_process_check_" + ds;
        if(!no_png) {
            std::string why = plot_png(ch, base + ".png");
            if(!why.empty()) ch.add("logs", "PNG chart", INFO, "PNG skipped: " + why);
        }
        std::vector<std::map<std::string, std::string>> rows;
        for(auto &r : ch.rows) rows.push_back({{"date", r.date}, {"time", r.time}, {"category", r.category}, {"check", r.check}, {"status", r.status}, {"detail", r.detail}});
        write_csv(base + ".csv", {"date", "time", "category", "check", "status", "detail"}, rows);
        write_csv(out_dir + "/sip_process_runs_" + ds + ".csv", RUN_FIELDS, run_rows(ch));
        std::string text = render(ch, false, 140);
        { std::ofstream o(base + ".txt.tmp"); o << text << "\n"; }
        std::rename((base + ".txt.tmp").c_str(), (base + ".txt").c_str());
        auto cnt = ch.counts();
        json counts = json::object();
        for(auto &s : STATUSES) counts[s] = cnt[s];
        json entry = {{"date", ch.iso()}, {"checked", now}, {"overall", ch.overall()}, {"counts", counts}, {"runs", ch.runs.size()},
                      {"csv", "sip_process_check_" + ds + ".csv"}, {"runs_csv", "sip_process_runs_" + ds + ".csv"}, {"txt", "sip_process_check_" + ds + ".txt"},
                      {"png", exists(base + ".png") ? json("sip_process_check_" + ds + ".png") : json()}};
        update_index(out_dir, entry, keep_days);
        if(quiet) {
            std::string sum;
            for(auto &s : STATUSES) sum += (sum.empty() ? "" : "  ") + s + " " + std::to_string(cnt[s]);
            std::printf("%s  %s  %s  -> %s.csv\n", ch.iso().c_str(), color(ch.overall(), ch.overall(), use_color).c_str(), sum.c_str(), base.c_str());
        } else {
            std::printf("%s\n", render(ch, use_color, 140).c_str());
            std::printf("Wrote %s.csv, .txt%s\n\n", base.c_str(), exists(base + ".png") ? ", .png" : "");
        }
        worst = std::max(worst, severity(ch.overall()));
    }
    prune_outputs(out_dir, keep_days, now);
    return worst >= severity("ERROR") ? 1 : 0;
}
