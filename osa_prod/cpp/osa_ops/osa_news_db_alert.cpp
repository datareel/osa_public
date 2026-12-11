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
// osa_news_db_alert: one alert when the news object database writer (cpp/bin/osa_news_db --follow) is down, and one
// "recovered" message when it is healthy again. The C++ production version of osa_public's
// automate/osa_news_db_alert.py (the same states, messages, state file and exit codes).
//
//   osa_news_db_alert [--alert] [--state FILE] [--manager-state FILE] [--stable-sec 600] [--down-sec 600]
//
// Reads the news manager's state (var/osa_news_manager/state.json, "news_db"):
//   DOWN  the last exit was 4 and the writer has not run --stable-sec since, or it has not run for --down-sec
//   OK    running (after an exit 4: for --stable-sec), or restarting within --down-sec
//   OFF   news_db_enabled false, or the news manager reports no writer
// --alert: ONE mail + short text (osa_alert_mail.sh, --sms) + phone push (osa_alert_push.sh) when an outage starts and
// ONE "recovered" message after it; recorded only when a sender returned 0. State var/osa_news_db/alert.json.
// OSA_NEWS_DB_ALERT_NOW (tests), OSA_ALERT_MAIL_CMD / OSA_ALERT_PUSH_CMD (the senders). Exit 0 OK / OFF, 1 DOWN, 64 usage.
// ----------------------------------------------------------- //
#include <fcntl.h>
#include <signal.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <cmath>
#include <cstdio>
#include <ctime>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

#include "reg_py.h"

using J = reg::J;
static const long long POISON_EXIT = 4;

static std::string env_or(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? v : d; }
static std::string HOME = env_or("HOME");
static std::string repo() {
    std::string r = env_or("OSA_REPO");
    if(!r.empty()) return r;
    char buf[4096];
    ssize_t n = readlink("/proc/self/exe", buf, sizeof buf - 1);
    if(n <= 0) return HOME + "/git/osa_prod";
    buf[n] = 0;
    std::string p = buf;
    for(int i = 0; i < 3; i++) p = p.substr(0, p.rfind('/'));
    return p;
}
static double now_t() {
    std::string e = env_or("OSA_NEWS_DB_ALERT_NOW");
    if(!e.empty()) return std::stod(e);
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    return double(ts.tv_sec) + ts.tv_nsec / 1e9;
}
static double num(const J &v) { return v.is_number() ? v.get<double>() : 0.0; }
static bool truthy(const J &v) { return reg::truthy(v); }
static std::string hm(double t) {
    if(!t) return "never";
    time_t s = (time_t)t;
    struct tm l;
    localtime_r(&s, &l);
    char b[16];
    strftime(b, sizeof b, "%H:%M", &l);
    return b;
}
static std::string f0(double x) { char b[64]; snprintf(b, sizeof b, "%.0f", x); return b; }
static J get(const J &o, const char *k) { return o.is_object() && o.contains(k) ? o[k] : J(); }

static std::pair<std::string, std::string> assess(const J &ndb, double t, double stable_sec, double down_sec) {
    if(!truthy(ndb)) return {"OFF", "the news manager reports no osa_news_db"};
    if(get(ndb, "enabled") == J(false)) return {"OFF", "news_db_enabled is false"};
    J last_exit = get(ndb, "last_exit");
    double t_exit = truthy(get(ndb, "last_exit_time")) ? num(get(ndb, "last_exit_time")) : 0;
    double started = truthy(get(ndb, "started")) ? num(get(ndb, "started")) : 0;
    bool poison = last_exit.is_number() && num(last_exit) == POISON_EXIT;
    if(truthy(get(ndb, "running"))) {
        double up = started ? t - started : 0;
        if(poison && up < stable_sec)
            return {"DOWN", "restarted " + hm(started) + " after exit 4 (20 failed passes in a row), not stable yet (" + f0(up) + " of " + f0(stable_sec) + " s)"};
        return {"OK", "pid " + reg::py_str(get(ndb, "pid")) + " running since " + hm(started)};
    }
    double next_start = truthy(get(ndb, "next_start")) ? num(get(ndb, "next_start")) : 0;
    if(poison)
        return {"DOWN", "exited 4 at " + hm(t_exit) + ": 20 failed passes in a row (a line that always fails); the news manager restarts it with a backoff, next start " + hm(next_start)};
    if(t_exit && t - t_exit >= down_sec) return {"DOWN", "not running since " + hm(t_exit) + " (last exit " + reg::py_str(last_exit) + ")"};
    return {"OK", "restarting (exit " + reg::py_str(last_exit) + " at " + hm(t_exit) + ", next start " + hm(next_start) + ")"};
}

static J read_json(const std::string &path) {
    std::ifstream f(path);
    if(!f) return J();
    std::stringstream ss;
    ss << f.rdbuf();
    J v;
    return reg::loads(ss.str(), v) ? v : J();
}
static void save_state(const std::string &path, const J &state) {
    std::string dir = path.find('/') == std::string::npos ? "." : path.substr(0, path.rfind('/'));
    std::string cur;
    for(size_t i = 0; i < dir.size(); i++) { cur += dir[i]; if(dir[i] == '/' && i) mkdir(cur.c_str(), 0755); }
    mkdir(dir.c_str(), 0755);
    std::string text;
    reg::dump_value(text, state, 0, false);          // json.dump(state, indent=1)
    std::string tmp = path + ".tmp";
    std::ofstream o(tmp, std::ios::binary);
    if(!o) { std::fprintf(stderr, "cannot write %s\n", path.c_str()); return; }
    o << text;
    o.close();
    if(rename(tmp.c_str(), path.c_str()) != 0) std::fprintf(stderr, "cannot write %s\n", path.c_str());
}

// shlex.split of a simple command (spaces; quotes not expected in these settings)
static std::vector<std::string> split(const std::string &s) {
    std::vector<std::string> out;
    std::istringstream is(s);
    std::string w;
    while(is >> w) out.push_back(w);
    return out;
}
// argv with text on stdin, its output discarded; the exit code (-1 when it could not run or passed 120 s)
static int run(const std::vector<std::string> &argv, const std::string &text) {
    int in[2];
    if(argv.empty() || pipe(in) != 0) return -1;
    pid_t pid = fork();
    if(pid == 0) {
        dup2(in[0], 0);
        close(in[0]);
        close(in[1]);
        int dn = open("/dev/null", O_WRONLY);
        if(dn >= 0) { dup2(dn, 1); dup2(dn, 2); }
        std::vector<char *> a;
        for(auto &x : argv) a.push_back(const_cast<char *>(x.c_str()));
        a.push_back(nullptr);
        execvp(a[0], a.data());
        _exit(127);
    }
    close(in[0]);
    if(pid < 0) { close(in[1]); return -1; }
    signal(SIGPIPE, SIG_IGN);
    ssize_t w = write(in[1], text.data(), text.size());
    (void)w;
    close(in[1]);
    int st = 0;
    for(int i = 0; i < 1200; i++) {
        pid_t r = waitpid(pid, &st, WNOHANG);
        if(r == pid) return WIFEXITED(st) ? WEXITSTATUS(st) : -1;
        usleep(100000);
    }
    kill(pid, SIGKILL);
    waitpid(pid, &st, 0);
    return -1;
}
static std::vector<int> send(const std::string &subject, const std::string &body, const std::string &shortt) {
    std::string mail = env_or("OSA_ALERT_MAIL_CMD", repo() + "/automate/osa_alert_mail.sh");
    std::string push = env_or("OSA_ALERT_PUSH_CMD", repo() + "/automate/osa_alert_push.sh");
    std::vector<int> sent;
    auto m1 = split(mail); m1.push_back(subject);
    auto m2 = split(mail); m2.push_back("--sms");
    sent.push_back(run(m1, body));
    sent.push_back(run(m2, shortt));
    sent.push_back(run(split(push), shortt));
    return sent;
}
static std::string rcs_text(const std::vector<int> &r) {
    std::string s = "[";
    for(size_t i = 0; i < r.size(); i++) s += (i ? ", " : "") + std::to_string(r[i]);
    return s + "]";
}
static bool any_zero(const std::vector<int> &r) { for(int x : r) if(x == 0) return true; return false; }

int main(int argc, char **argv) {
    std::string data = env_or("OSAdata", env_or("OSA_DATA", HOME + "/osa_data"));
    std::string var = env_or("OSAvar", data + "/var");
    bool alert = false;
    std::string state_path = var + "/osa_news_db/alert.json", mstate = var + "/osa_news_manager/state.json";
    double stable_sec = 600, down_sec = 600;
    for(int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto val = [&]() -> std::string { if(i + 1 >= argc) { std::fprintf(stderr, "%s needs a value\n", a.c_str()); exit(64); } return argv[++i]; };
        if(a == "--alert") alert = true;
        else if(a == "--state") state_path = val();
        else if(a == "--manager-state") mstate = val();
        else if(a == "--stable-sec") stable_sec = std::stod(val());
        else if(a == "--down-sec") down_sec = std::stod(val());
        else { std::fprintf(stderr, "usage: osa_news_db_alert [--alert] [--state FILE] [--manager-state FILE] [--stable-sec S] [--down-sec S]\n"); return 64; }
    }
    double t = now_t();
    J ms = read_json(mstate);
    if(!ms.is_object()) ms = J::object();
    auto lw = assess(get(ms, "news_db"), t, stable_sec, down_sec);
    std::printf("%s osa_news_db writer: %s\n", lw.first.c_str(), lw.second.c_str());
    std::fflush(stdout);
    if(!alert) return lw.first == "DOWN" ? 1 : 0;
    J state = read_json(state_path);
    if(!state.is_object()) state = J::object();
    J outage = get(state, "outage");
    char hb[256] = {0};
    gethostname(hb, sizeof hb - 1);
    std::string host = hb;
    host = host.substr(0, host.find('.'));
    if(lw.first == "DOWN") {
        if(truthy(outage) && truthy(get(outage, "alerted"))) {
            std::printf("outage since %s: alerted at %s (one alert per outage)\n", hm(num(get(outage, "since"))).c_str(), hm(num(get(outage, "alerted"))).c_str());
            return 1;
        }
        if(!truthy(outage)) outage = J{{"since", t}};
        auto rcs = send("OSA news DB writer DOWN on " + host,
                        "osa_news_db (the news object database writer) on " + host + ": " + lw.second +
                        "\n\nIt does not block trading. The news manager keeps restarting it with a backoff; its log: osa_data/logs/osa_news_db.log.\n"
                        "This is the only alert for this outage; a recovered message follows when it is healthy.\n",
                        "OSA news DB writer DOWN on " + host + ": " + lw.second.substr(0, 80));
        if(any_zero(rcs)) {
            outage["alerted"] = t;
            std::printf("alert sent (mail/sms/push exit %s)\n", rcs_text(rcs).c_str());
        } else {
            std::printf("alert NOT sent (mail/sms/push exit %s): the next run tries again\n", rcs_text(rcs).c_str());
        }
        state["outage"] = outage;
        state["checked"] = t;
        save_state(state_path, state);
        return 1;
    }
    if(lw.first == "OK" && truthy(outage)) {
        if(!truthy(get(outage, "alerted"))) {
            std::printf("ok again; no alert was sent for it, so no recovered message\n");
            state.erase("outage");
        } else {
            auto rcs = send("OSA news DB writer recovered on " + host,
                            "osa_news_db on " + host + " is healthy again: " + lw.second + " (down since " + hm(num(get(outage, "since"))) + ").\n",
                            "OSA news DB writer recovered on " + host + " (down since " + hm(num(get(outage, "since"))) + ")");
            if(any_zero(rcs)) {
                std::printf("recovered message sent (mail/sms/push exit %s)\n", rcs_text(rcs).c_str());
                state.erase("outage");
            } else {
                std::printf("recovered message NOT sent (exit %s): the next run tries again\n", rcs_text(rcs).c_str());
            }
        }
    }
    state["checked"] = t;
    save_state(state_path, state);
    return 0;
}
