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
// osa_proc: what is running and what may run, for DEV (osa_public) and PROD (osa_prod) on one workstation or server
// (osa_proc.h has the rules). Both repos call this program; it only reads, except `ask`, which writes a request
// for the production SIP manager.
//
//   osa_proc status [--json]                         every OSA process (repo, core, pid, since, lock)
//   osa_proc may JOB [--repo REPO] [--json]          ALLOW / WAIT / DENY with the reasons, answered here
//   osa_proc ask JOB [--repo REPO] [--wait SEC]      the same question answered by the production SIP manager (it
//                                                    answers each tick); when no SIP manager runs, answered here
//   osa_proc role                                    this node's role (flags/node_role)
//   osa_proc stop-dev [--run]                        the DEV (osa_public) processes here; --run stops them (TERM, KILL
//                                                    after 10 s); without --run a dry run (the SIP manager does it by
//                                                    itself when the node is "prod dev=stop")
//   --data DIR   the main data root (default $OSA_CORE_MAIN_DATA, $OSAdata, $OSA_DATA, ~/osa_data)
// --repo defaults to the repo this binary is in. Exit: 0 ALLOW / status, 2 WAIT, 3 DENY, 64 usage.
// ----------------------------------------------------------- //
#include <chrono>
#include <iostream>
#include <thread>

#include "osa_proc.h"

using osaproc::json;

static std::string env_or(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? v : d; }
static int code_of(const json &a) { std::string x = a.value("answer", "DENY"); return x == "ALLOW" ? 0 : x == "WAIT" ? 2 : 3; }
static void print_answer(const json &a, bool as_json) {
    if(as_json) { std::cout << a.dump(1) << "\n"; return; }
    std::cout << a.value("answer", "?") << " " << a.value("job", "") << " for " << a.value("repo", "")
              << (a.contains("by") ? " (answered by " + a["by"].get<std::string>() + ")" : "") << "\n";
    for(auto &r : a["reasons"]) std::cout << "  " << r.get<std::string>() << "\n";
}

int main(int argc, char **argv) {
    if(argc < 2) { std::fprintf(stderr, "usage: osa_proc status|may JOB|ask JOB [--repo REPO] [--json] [--data DIR] [--wait SEC]\n"); return 64; }
    std::string cmd = argv[1], job, data = env_or("OSA_CORE_MAIN_DATA", env_or("OSAdata", env_or("OSA_DATA", env_or("HOME") + "/osa_data")));
    std::string repo = osaproc::repo_of(osaproc::link_of("/proc/self/exe") + "/");
    if(repo == "osa_prod (build clone)") repo = "osa_prod";
    bool as_json = false, run = false;
    double wait = 15;
    for(int i = 2; i < argc; i++) {
        std::string a = argv[i];
        auto val = [&]() -> std::string { if(i + 1 >= argc) { std::fprintf(stderr, "%s needs a value\n", a.c_str()); exit(64); } return argv[++i]; };
        if(a == "--json") as_json = true;
        else if(a == "--run") run = true;
        else if(a == "--repo") repo = val();
        else if(a == "--data") data = val();
        else if(a == "--wait") wait = std::stod(val());
        else if(job.empty() && a[0] != '-') job = a;
        else { std::fprintf(stderr, "unknown argument %s\n", a.c_str()); return 64; }
    }
    if(cmd == "status") {
        json s = osaproc::status_json(data);
        if(as_json) { std::cout << s.dump(1) << "\n"; return 0; }
        std::printf("%-8s %-22s %-28s %-12s %-12s %s\n", "PID", "REPO", "NAME", "CORE", "SINCE", "LOCK");
        for(auto &p : s["processes"])
            std::printf("%-8ld %-22s %-28s %-12s %-12s %s\n", p["pid"].get<long>(), p["repo"].get<std::string>().c_str(), p["name"].get<std::string>().substr(0, 28).c_str(),
                        p["core"].get<std::string>().c_str(), p["since"].get<std::string>().c_str(), p["lock"].get<std::string>().c_str());
        return 0;
    }
    if(cmd == "role") {
        auto r = osaproc::node_role(data);
        std::printf("%s%s%s\n", r.role.c_str(), r.role == "prod" ? (r.dev_stop ? " dev=stop" : " dev=allow") : "", r.flag ? "" : " (no flags/node_role: the default)");
        return 0;
    }
    if(cmd == "stop-dev") {
        json d = osaproc::stop_dev(data, run);
        for(auto &p : d) std::printf("%s pid %ld %s since %s\n", run ? "stopped" : "DRY RUN would stop", p["pid"].get<long>(), p["name"].get<std::string>().c_str(), p["since"].get<std::string>().c_str());
        if(d.empty()) std::printf("no DEV (osa_public) processes on this node\n");
        return 0;
    }
    if(job.empty() || (cmd != "may" && cmd != "ask")) { std::fprintf(stderr, "usage: osa_proc status|may JOB|ask JOB [--repo REPO] [--json]\n"); return 64; }
    if(cmd == "may") {
        json a = osaproc::may(data, job, repo, osaproc::running(data));
        a["by"] = "osa_proc";
        print_answer(a, as_json);
        return code_of(a);
    }
    // ask: through the production SIP manager when it runs
    long mgr = osaproc::lock_pid(data + "/var/osa_sip_manager/manager.lock");
    if(mgr == 0) {
        json a = osaproc::may(data, job, repo, osaproc::running(data));
        a["by"] = "osa_proc (the production SIP manager is not running)";
        print_answer(a, as_json);
        return code_of(a);
    }
    std::string base = data + "/var/osa_proc", id = std::to_string((long)std::time(nullptr)) + "_" + std::to_string((long)getpid());
    mkdir(base.c_str(), 0755);
    mkdir((base + "/requests").c_str(), 0755);
    std::string req = base + "/requests/" + id + ".json", tmp = req + ".tmp", ans = base + "/answers/" + id + ".json";
    { std::ofstream o(tmp); o << json{{"job", job}, {"repo", repo}, {"asked", (double)std::time(nullptr)}, {"pid", (long)getpid()}}.dump() << "\n"; }
    std::rename(tmp.c_str(), req.c_str());
    auto until = std::chrono::steady_clock::now() + std::chrono::milliseconds((long)(wait * 1000));
    while(std::chrono::steady_clock::now() < until) {
        bool ok = false;
        std::string text = osaproc::slurp(ans, &ok);
        if(ok) {
            json a = json::parse(text, nullptr, false);
            if(!a.is_discarded()) { ::unlink(ans.c_str()); print_answer(a, as_json); return code_of(a); }
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(200));
    }
    ::unlink(req.c_str());
    json a = osaproc::may(data, job, repo, osaproc::running(data));
    a["by"] = "osa_proc (the SIP manager did not answer in " + std::to_string((int)wait) + " s)";
    print_answer(a, as_json);
    return code_of(a);
}
