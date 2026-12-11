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
// osa_proc.h: what is running and what may run, for DEV and PROD on the same workstation or server (the owner
// 2026-11-19: "the process managers to be able to answer request from DEV to see what is running and what we can
// allow to run in both DEV and PROD"). Used by cpp/bin/osa_proc (both repos call it) and by the production SIP
// manager, which answers DEV's requests every tick.
//
// What is running: every process whose program, script or working folder is in an OSA repo (osa_prod, osa_public,
// osa_public, a build clone), with its repo, pid, start time and the lock it holds (manager.lock, supervisor.lock,
// the cron jobs' flock files under var/ and cores/*/var/).
//
// What may run (may JOB --repo REPO): the answer ALLOW, WAIT (try again later) or DENY, with every reason:
//   - the job's class from flags/jobs ("JOB CLASS [FOLDER ...]"; CLASS download | heavy | dbwrite | light; a
//     download or a dbwrite may also be heavy: "download,heavy"); a job not in the table is light
//   - download: only the repo named first in flags/primary_download downloads (the downloads are expensive)
//   - each FOLDER: the repo must be named in flags/writers/<FOLDER> (no file: allowed)
//   - dbwrite by a dev repo on a production database (db/<name>): DENY unless flags/dev_databases has
//     "standalone <name>" (then it builds its own copy in its own root)
//   - the same job already running in another repo: WAIT (never two copies of an expensive job)
//   - heavy: WAIT while two heavy jobs run or the 1 minute load is over 12 (the workstation load rule)
// The node's role (flags/node_role, this node's own file, never copied between nodes): "prod dev=allow" (the default:
// PROD and DEV share this box), "prod dev=stop" (this node took over as PROD: DEV jobs are refused and the SIP
// manager stops the running ones), or "dev" (a DEV node, PROD's backup). the owner 2026-11-19: "the backup server will be
// prod and the workstation will be DEV as a prod backup so we need DEV to be able to stop if the node is moved to PROD".
// Requests: DEV writes $OSAvar/osa_proc/requests/<id>.json {"job", "repo", "asked"}; the SIP manager writes
// answers/<id>.json and a line in requests.jsonl, and removes the request.
// ----------------------------------------------------------- //
#ifndef OSA_OPS_OSA_PROC_H
#define OSA_OPS_OSA_PROC_H

#include <dirent.h>
#include <fcntl.h>
#include <signal.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <fstream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"

namespace osaproc {

using json = nlohmann::ordered_json;

inline std::string slurp(const std::string &path, bool *ok = nullptr) {
    std::ifstream f(path, std::ios::binary);
    if(ok) *ok = bool(f);
    if(!f) return "";
    std::stringstream ss;
    ss << f.rdbuf();
    return ss.str();
}
inline std::string link_of(const std::string &path) {
    char b[4096];
    ssize_t n = readlink(path.c_str(), b, sizeof b - 1);
    if(n <= 0) return "";
    b[n] = 0;
    return b;
}
inline std::vector<std::string> names(const std::string &dir) {
    std::vector<std::string> out;
    DIR *d = opendir(dir.c_str());
    if(!d) return out;
    while(struct dirent *e = readdir(d)) { std::string n = e->d_name; if(n != "." && n != "..") out.push_back(n); }
    closedir(d);
    std::sort(out.begin(), out.end());
    return out;
}
inline bool is_dir(const std::string &p) { struct stat st; return stat(p.c_str(), &st) == 0 && S_ISDIR(st.st_mode); }
inline std::string hm(double t) { time_t s = (time_t)t; struct tm l; localtime_r(&s, &l); char b[32]; strftime(b, sizeof b, "%m/%d %H:%M", &l); return b; }

// the words of a flag file (lines starting with # are comments)
inline std::vector<std::vector<std::string>> flag_lines(const std::string &path, bool *exists = nullptr) {
    bool ok = false;
    std::string text = slurp(path, &ok);
    if(exists) *exists = ok;
    std::vector<std::vector<std::string>> out;
    std::istringstream is(text);
    std::string line;
    while(std::getline(is, line)) {
        size_t h = line.find('#');
        if(h != std::string::npos) line = line.substr(0, h);
        std::istringstream ws(line);
        std::vector<std::string> w;
        std::string x;
        while(ws >> x) w.push_back(x);
        if(!w.empty()) out.push_back(w);
    }
    return out;
}

// ---------------------------------------------------------------- what is running
struct Proc {
    long pid = 0;
    std::string repo, name, cmd, lock, core;
    double started = 0;
};

inline std::string repo_of(const std::string &text) {
    static const std::vector<std::pair<std::string, std::string>> repos = {
        {"/git/osa_prod_sip/", "osa_prod (build clone)"}, {"/git/osa_prod/", "osa_prod"}, {"/git/osa_public/", "osa_public"}};
    for(auto &r : repos) if(text.find(r.first) != std::string::npos) return r.second;
    return "";
}
inline double boot_time() {
    std::istringstream is(slurp("/proc/stat"));
    std::string k;
    double v = 0;
    while(is >> k) { if(k == "btime") { is >> v; return v; } }
    return 0;
}
inline double proc_start(long pid) {
    std::string s = slurp("/proc/" + std::to_string(pid) + "/stat");
    size_t r = s.rfind(')');
    if(r == std::string::npos) return 0;
    std::istringstream is(s.substr(r + 2));
    std::string f;
    for(int i = 3; i <= 22; i++) { if(!(is >> f)) return 0; if(i == 22) break; }
    static double bt = boot_time();
    return bt + std::stod(f) / double(sysconf(_SC_CLK_TCK));
}
// the job's name: the first OSA program or script on its command line
inline std::string strip_ext(std::string b) {
    for(const char *ext : {".sh", ".py"}) { size_t n = std::strlen(ext); if(b.size() > n && b.compare(b.size() - n, n, ext) == 0) return b.substr(0, b.size() - n); }
    return b;
}
inline bool script_word(const std::string &w) { return w.size() > 3 && (w.compare(w.size() - 3, 3, ".sh") == 0 || w.compare(w.size() - 3, 3, ".py") == 0); }
// the job's name: the first OSA program or script on its command line ("" when none: a helper, not a job)
inline std::string job_name(const std::vector<std::string> &argv) {
    for(auto &a : argv) {                                              // a word naming a repo file (also inside "bash -c '...'")
        std::istringstream ws(a);
        std::string w;
        while(ws >> w) if(!repo_of(w).empty() && w.find("/cpp/bin/") != std::string::npos) return w.substr(w.rfind('/') + 1);
    }
    for(auto &a : argv) {
        std::istringstream ws(a);
        std::string w;
        while(ws >> w)
            if(script_word(w) && w.find("/.claude/") == std::string::npos && w.find("snapshot-") == std::string::npos) return strip_ext(w.substr(w.rfind('/') + 1));
    }
    if(!argv.empty() && !repo_of(argv[0]).empty()) return argv[0].substr(argv[0].rfind('/') + 1);
    return "";
}

// held locks under the main var/ and every core's var/ (depth 3): pid -> lock path
inline long lock_pid(const std::string &path) {
    int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
    if(fd < 0) return 0;
    long pid = 0;
    if(flock(fd, LOCK_SH | LOCK_NB) != 0) {
        char buf[32] = {0};
        ssize_t n = read(fd, buf, sizeof buf - 1);
        pid = n > 0 ? std::strtol(buf, nullptr, 10) : -1;                 // -1: held, no pid written
    } else flock(fd, LOCK_UN);
    ::close(fd);
    return pid;
}
inline void find_locks(const std::string &dir, int depth, std::vector<std::string> &out) {
    for(auto &n : names(dir)) {
        std::string p = dir + "/" + n;
        if(n.size() > 5 && n.compare(n.size() - 5, 5, ".lock") == 0) out.push_back(p);
        else if(depth > 0 && is_dir(p)) find_locks(p, depth - 1, out);
    }
}

inline std::vector<Proc> running(const std::string &data, std::vector<json> *held_locks = nullptr) {
    std::map<long, std::string> lock_of;
    std::vector<std::string> locks;
    find_locks(data + "/var", 3, locks);
    for(auto &c : names(data + "/cores")) if(is_dir(data + "/cores/" + c + "/var")) find_locks(data + "/cores/" + c + "/var", 3, locks);
    for(auto &l : locks) {
        long p = lock_pid(l);
        if(p == 0) continue;
        if(p > 0) { auto &s = lock_of[p]; s += (s.empty() ? "" : " ") + l.substr(data.size() + 1); }
        if(held_locks) held_locks->push_back(json{{"lock", l.substr(data.size() + 1)}, {"pid", p > 0 ? json(p) : json()}});
    }
    std::vector<Proc> out;
    long self = (long)getpid();
    for(auto &n : names("/proc")) {
        if(n.find_first_not_of("0123456789") != std::string::npos) continue;
        long pid = std::stol(n);
        if(pid == self) continue;
        std::string raw = slurp("/proc/" + n + "/cmdline");
        if(raw.empty()) continue;
        std::vector<std::string> argv;
        std::string cur;
        for(char ch : raw) { if(ch) cur += ch; else { argv.push_back(cur); cur.clear(); } }
        if(!cur.empty()) argv.push_back(cur);
        std::string cmd;
        for(auto &a : argv) cmd += (cmd.empty() ? "" : " ") + a;
        std::string exe = link_of("/proc/" + n + "/exe"), cwd = link_of("/proc/" + n + "/cwd");
        std::string repo = repo_of(cmd);
        if(repo.empty()) repo = repo_of(exe + "/");
        if(repo.empty()) repo = repo_of(cwd + "/");
        if(repo.empty() && !lock_of.count(pid)) continue;
        std::string jn = job_name(argv);
        if(jn.empty() && !lock_of.count(pid)) continue;                 // a helper (tee, sleep, a shell in a repo folder)
        if(jn.empty()) jn = argv.empty() ? "?" : argv[0].substr(argv[0].rfind('/') + 1);
        Proc p;
        p.pid = pid; p.repo = repo; p.cmd = cmd.substr(0, 300); p.name = jn; p.started = proc_start(pid);
        auto it = lock_of.find(pid);
        if(it != lock_of.end()) p.lock = it->second;
        size_t c = cmd.find("/cores/");
        std::string where = p.lock.rfind("cores/", 0) == 0 ? p.lock.substr(6) : (c != std::string::npos ? cmd.substr(c + 7) : "");
        if(!where.empty()) p.core = where.substr(0, where.find('/'));
        std::string env = slurp("/proc/" + n + "/environ");                // OSA_CORE=<name> (readable for our own user)
        for(size_t a = 0, z; a < env.size(); a = z + 1) {
            z = env.find('\0', a);
            if(z == std::string::npos) z = env.size();
            if(env.compare(a, 9, "OSA_CORE=") == 0 && z > a + 9) p.core = env.substr(a + 9, z - a - 9);
        }
        out.push_back(p);
    }
    return out;
}

// ---------------------------------------------------------------- the rules
struct Job { std::set<std::string> classes; std::vector<std::string> folders; bool listed = false; };

inline Job job_of(const std::string &data, const std::string &job) {
    Job j;
    for(auto &w : flag_lines(data + "/flags/jobs")) {
        if(w[0] != job) continue;
        j.listed = true;
        if(w.size() > 1) { std::string c = w[1], x; std::istringstream cs(c); while(std::getline(cs, x, ',')) if(!x.empty()) j.classes.insert(x); }
        for(size_t i = 2; i < w.size(); i++) j.folders.push_back(w[i]);
    }
    if(j.classes.empty()) j.classes.insert("light");
    return j;
}
inline bool is_dev(const std::string &repo) { return repo == "osa_public"; }
inline double load1() { double l = 0; std::FILE *f = std::fopen("/proc/loadavg", "r"); if(f) { if(std::fscanf(f, "%lf", &l) != 1) l = 0; std::fclose(f); } return l; }

// ---------------------------------------------------------------- the node's role
struct Role { std::string role = "prod"; bool dev_stop = false; bool flag = false; };
inline Role node_role(const std::string &data) {
    Role r;
    auto w = flag_lines(data + "/flags/node_role", &r.flag);
    if(!w.empty()) {
        r.role = w[0][0];
        for(auto &l : w) for(auto &x : l) if(x == "dev=stop") r.dev_stop = true;
    }
    return r;
}
// a DEV job: an osa_public program or a shell / Python running an osa_public script, never an editor, pager or git on
// its files (review round 3: dev=stop matched vim, less and git diff)
inline bool dev_process(const Proc &p) {
    if(p.repo != "osa_public" || p.name.empty()) return false;
    std::string first = p.cmd.substr(0, p.cmd.find(' '));
    std::string base = first.substr(first.rfind('/') + 1);
    static const std::set<std::string> RUNNERS = {"bash", "sh", "python", "python3", "nice", "ionice", "timeout", "flock", "env", "setsid", "nohup"};
    return RUNNERS.count(base) > 0 || base.rfind("python3.", 0) == 0 || first.find("/git/osa_public/") != std::string::npos;
}

// stop DEV's processes (by the PIDs of this scan only): TERM, then KILL after grace seconds; returns what it did
inline json stop_dev(const std::string &data, bool run, double grace = 10) {
    json out = json::array();
    std::vector<long> pids;
    for(auto &p : running(data))
        if(dev_process(p)) { pids.push_back(p.pid); out.push_back(json{{"pid", p.pid}, {"name", p.name}, {"since", hm(p.started)}, {"cmd", p.cmd}}); }
    if(!run || pids.empty()) return out;
    for(long pid : pids) ::kill((pid_t)pid, SIGTERM);
    double until = (double)std::time(nullptr) + grace;
    while((double)std::time(nullptr) < until) {
        bool any = false;
        for(long pid : pids) if(::kill((pid_t)pid, 0) == 0) any = true;
        if(!any) break;
        usleep(200000);
    }
    for(long pid : pids) if(::kill((pid_t)pid, 0) == 0) ::kill((pid_t)pid, SIGKILL);
    return out;
}

inline json may(const std::string &data, const std::string &job, const std::string &repo, const std::vector<Proc> &procs, double load_max = 12.0) {
    Job j = job_of(data, job);
    std::string answer = "ALLOW";
    json reasons = json::array();
    auto worse = [&](const std::string &a) { if(a == "DENY" || (a == "WAIT" && answer == "ALLOW")) answer = a; };
    std::string cls;
    for(auto &c : j.classes) cls += (cls.empty() ? "" : ",") + c;
    reasons.push_back(job + " is " + cls + (j.listed ? "" : " (not in flags/jobs)"));
    Role role = node_role(data);
    // any repo but osa_prod is DEV here (review round 3)
    if(repo.rfind("osa_prod", 0) != 0 && role.role == "prod" && role.dev_stop) { worse("DENY"); reasons.push_back("DENY: this node is PROD (flags/node_role: prod dev=stop): DEV does not run here"); }
    else reasons.push_back("node role " + role.role + (role.flag ? "" : " (no flags/node_role)") + (role.role == "prod" ? (role.dev_stop ? ", DEV stopped" : ", DEV allowed beside PROD") : ""));
    if(j.classes.count("download")) {
        auto w = flag_lines(data + "/flags/primary_download");
        std::string who = w.empty() ? "" : w[0][0];
        if(who.empty()) reasons.push_back("no primary_download flag: allowed");
        else if(who != repo) { worse("DENY"); reasons.push_back("DENY: " + who + " runs the primary data download (flags/primary_download); " + repo + " reads its data"); }
        else reasons.push_back(repo + " runs the primary data download");
    }
    std::set<std::string> tops;
    for(auto &f0 : j.folders) {
        std::string f = f0.substr(0, f0.find('/'));                     // flags/writers/ is per top-level folder
        if(!tops.insert(f).second) continue;
        bool exists = false;
        auto w = flag_lines(data + "/flags/writers/" + f, &exists);
        bool named = !exists;
        for(auto &l : w) for(auto &x : l) if(x == repo) named = true;
        if(!named) { worse("DENY"); reasons.push_back("DENY: " + repo + " may not write " + f + "/ (flags/writers/" + f + ")"); }
        else reasons.push_back(repo + " may write " + f + "/" + (exists ? "" : " (no flag file)"));
    }
    if(j.classes.count("dbwrite") && is_dev(repo)) {
        auto w = flag_lines(data + "/flags/dev_databases");
        for(auto &f : j.folders) {
            if(f.rfind("db/", 0) != 0 && f != "db") continue;
            std::string name = f.size() > 3 ? f.substr(3) : "";
            bool standalone = false;
            for(auto &l : w) if(l.size() >= 2 && l[0] == "standalone" && l[1] == name) standalone = true;
            if(standalone) reasons.push_back("dev builds its standalone copy of " + name + " in its own root (flags/dev_databases)");
            else { worse("DENY"); reasons.push_back("DENY: dev reads production's " + f + " read only (flags/dev_databases); add \"standalone " + name + "\" for a test copy"); }
        }
    }
    json others = json::array();
    for(auto &p : procs)
        if(p.name == job && p.repo != repo && !p.repo.empty()) others.push_back(json{{"pid", p.pid}, {"repo", p.repo}, {"since", hm(p.started)}});
    if(!others.empty() && !j.classes.count("light")) { worse("WAIT"); reasons.push_back("WAIT: " + job + " is already running in " + others[0]["repo"].get<std::string>() + " (pid " + std::to_string(others[0]["pid"].get<long>()) + " since " + others[0]["since"].get<std::string>() + ")"); }
    if(j.classes.count("heavy")) {
        std::set<std::string> heavy;
        for(auto &w : flag_lines(data + "/flags/jobs")) if(w.size() > 1 && w[1].find("heavy") != std::string::npos) heavy.insert(w[0]);
        std::set<std::string> busy;                                     // heavy batch jobs (the always-on managers are not counted)
        auto manager = [](const std::string &n) { return n.size() > 8 && n.compare(n.size() - 8, 8, "_manager") == 0; };
        for(auto &p : procs) if(heavy.count(p.name) && p.name != job && !manager(p.name)) busy.insert(p.name + "@" + p.repo);
        double l = load1();
        if(busy.size() >= 2) { worse("WAIT"); reasons.push_back("WAIT: " + std::to_string(busy.size()) + " heavy jobs are running (at most two):" + [&] { std::string t; for(auto &b : busy) t += " " + b; return t; }()); }
        if(l > load_max) { worse("WAIT"); char b[96]; std::snprintf(b, sizeof b, "WAIT: the 1 minute load is %.1f (over %.0f)", l, load_max); reasons.push_back(b); }
    }
    return json{{"answer", answer}, {"job", job}, {"repo", repo}, {"reasons", reasons}, {"same_job_running", others}, {"checked", (double)std::time(nullptr)}};
}

inline json status_json(const std::string &data) {
    std::vector<json> held;
    auto procs = running(data, &held);
    json ps = json::array();
    for(auto &p : procs)
        ps.push_back(json{{"pid", p.pid}, {"repo", p.repo}, {"name", p.name}, {"core", p.core}, {"since", hm(p.started)}, {"lock", p.lock}, {"cmd", p.cmd}});
    return json{{"checked", (double)std::time(nullptr)}, {"processes", ps}, {"locks", held}};
}

// the SIP manager's tick (every 30 s): on a node that is PROD with dev=stop, TERM each DEV process, KILL it 10 s later
// if it still runs. Never blocks. Returns a line per action for the manager's log.
inline std::vector<std::string> enforce_role(const std::string &data, double now) {
    static double last = 0;
    static std::map<std::pair<long, double>, double> termed;      // (pid, start time): a reused pid is a new process
    std::vector<std::string> said;
    if(now - last < 30) return said;
    last = now;
    Role r = node_role(data);
    if(!(r.role == "prod" && r.dev_stop)) { termed.clear(); return said; }
    for(auto &p : running(data)) {
        if(!dev_process(p)) continue;
        auto key = std::make_pair(p.pid, p.started);
        auto it = termed.find(key);
        if(it == termed.end()) {
            ::kill((pid_t)p.pid, SIGTERM);
            termed[key] = now;
            said.push_back("node is PROD (dev=stop): TERM DEV pid " + std::to_string(p.pid) + " " + p.name);
        } else if(now - it->second >= 10) {
            ::kill((pid_t)p.pid, SIGKILL);
            said.push_back("node is PROD (dev=stop): KILL DEV pid " + std::to_string(p.pid) + " " + p.name + " (still running 10 s after TERM)");
        }
    }
    return said;
}

// the SIP manager's tick: answer DEV's requests (var/osa_proc/requests/<id>.json -> answers/<id>.json)
inline int answer_requests(const std::string &data, const std::string &by) {
    std::string base = data + "/var/osa_proc", rq = base + "/requests", an = base + "/answers";
    auto list = names(rq);
    int n = 0;
    std::vector<Proc> procs;
    bool scanned = false;
    for(auto &f : list) {
        if(f.size() < 6 || f.compare(f.size() - 5, 5, ".json") != 0) continue;
        std::string path = rq + "/" + f;
        json req = json::parse(slurp(path), nullptr, false);
        json ans;
        if(req.is_discarded() || !req.is_object() || !req.contains("job") || !req["job"].is_string()) {
            ans = json{{"answer", "DENY"}, {"reasons", json::array({"unreadable request"})}};
        } else {
            if(!scanned) { procs = running(data); scanned = true; }
            std::string repo = req.contains("repo") && req["repo"].is_string() ? req["repo"].get<std::string>() : "osa_public";
            ans = may(data, req["job"].get<std::string>(), repo, procs);
        }
        ans["by"] = by;
        ans["request"] = f.substr(0, f.size() - 5);
        mkdir(base.c_str(), 0755);
        mkdir(an.c_str(), 0755);
        std::string tmp = an + "/" + f + ".tmp";
        { std::ofstream o(tmp); o << ans.dump(1) << "\n"; }
        std::rename(tmp.c_str(), (an + "/" + f).c_str());
        { std::ofstream o(base + "/requests.jsonl", std::ios::app); o << ans.dump() << "\n"; }
        ::unlink(path.c_str());
        n++;
    }
    // answers older than a day are removed (DEV reads its answer within seconds)
    for(auto &f : names(an)) {
        struct stat st;
        if(stat((an + "/" + f).c_str(), &st) == 0 && std::time(nullptr) - st.st_mtime > 86400) ::unlink((an + "/" + f).c_str());
    }
    return n;
}

}  // namespace osaproc

#endif
