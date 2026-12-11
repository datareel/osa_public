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

// osa_sip_night_list: the SIP overnight list in C++ (osa_public python/osa_sip/osa_sip/night_list.py +
// osa_sip_night_list.py; the Python stays the development version and the reference). The SIP manager's night_list
// job runs it through automate/osa_sip_night_list.sh every 30 minutes from 20:00 to 04:00 (and on each news wake).
//
//   osa_sip_night_list [--data-dir DIR] [--force] [--log-level LEVEL]
//   osa_sip_night_list rules       the parity runner (one JSON request a line: build + write with canned reads)
//
// The reads: the trader's read-only overnight view (automate/osa_trader.sh overnight --mode paper --quote ...), the
// 5 minute (5 days, extended hours) and daily (1 year) bars from Alpaca SIP (cpp/osa_fetch/alpaca_bars.h), Yahoo
// through python/osa_yahoo for a symbol Alpaca does not answer. Exit 0 (written, or outside the night).
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include <errno.h>
#include <fcntl.h>
#include <sys/wait.h>
#include <unistd.h>

#include <iostream>

#include "alpaca_bars.h"
#include "night_chart.h"
#include "night_list.h"
#include "sip_settings_defaults.h"
#include "yahoo_child.h"

std::string sipinputs::py_float_repr(double x) { return siprun::py_repr(x); }   // py_json.h: defined by the includer

namespace {

using nh::J;
namespace N = sj::night;

std::string stamp_now() {
    nh::Et e = nh::et(nh::now_us());
    char b[32];
    std::snprintf(b, sizeof b, "%04d-%02d-%02d %02d:%02d:%02d", e.y, e.m, e.d, e.H, e.M, e.S);
    return b;
}

siprun::Frame frame_of(const std::vector<std::array<double, 6>> &rows) {
    siprun::Frame f;
    for(auto &r : rows) {
        siprun::IBar b;
        b.ts = (int64_t)r[0];
        b.o = r[1]; b.h = r[2]; b.l = r[3]; b.c = r[4]; b.v = r[5];
        struct tm lt = siprun::local(b.ts);
        b.minute = lt.tm_hour * 60 + lt.tm_min;
        b.day = siprun::ymd(lt);
        f.push_back(b);
    }
    return f;
}

// marketdata provider.history_many: Alpaca SIP, Yahoo (the child) for the symbols Alpaca did not answer
std::map<std::string, std::pair<siprun::Frame, std::string>> history(const std::vector<std::string> &symbols, const std::string &period,
                                                                     const std::string &interval, bool prepost) {
    std::map<std::string, std::pair<siprun::Frame, std::string>> out;
    osafetch::BarsAnswer a = osafetch::history_many(symbols, period, interval, prepost, (int64_t)std::time(nullptr));
    for(auto &kv : a.bars) {
        std::vector<std::array<double, 6>> rows;
        for(auto &b : kv.second) rows.push_back({double(b.t), b.o, b.h, b.l, b.c, double(b.v)});
        if(!rows.empty()) out[kv.first] = {frame_of(rows), "alpaca_sip"};
    }
    for(auto &s : symbols) {
        if(out.count(s)) continue;
        try {
            J doc = otr::yahoo_child::run({"bars", s, period, interval}, 30);
            std::vector<std::array<double, 6>> rows;
            for(auto &r : nh::or_list(nh::get(doc, "bars"))) rows.push_back({nh::fnum(r[0]), nh::fnum(r[1]), nh::fnum(r[2]), nh::fnum(r[3]), nh::fnum(r[4]), nh::fnum(r[5])});
            if(!rows.empty()) out[s] = {frame_of(rows), "yahoo"};
        } catch(const std::exception &) {}
    }
    return out;
}

// Runs argv (no shell: execvp) with stdin and stderr on /dev/null and returns its stdout; false when it cannot start
bool run_capture(const std::vector<std::string> &args, std::string &text) {
    int fd[2];
    if(args.empty() || pipe(fd) != 0) return false;
    pid_t pid = fork();
    if(pid < 0) { close(fd[0]); close(fd[1]); return false; }
    if(pid == 0) {
        int nul = open("/dev/null", O_RDWR);
        if(nul >= 0) { dup2(nul, 0); dup2(nul, 2); }
        dup2(fd[1], 1);
        close(fd[0]); close(fd[1]);
        if(nul > 2) close(nul);
        std::vector<char *> av;
        for(auto &a : args) av.push_back(const_cast<char *>(a.c_str()));
        av.push_back(nullptr);
        execvp(av[0], av.data());
        _exit(127);
    }
    close(fd[1]);
    char buf[4096];
    ssize_t n;
    while((n = read(fd[0], buf, sizeof buf)) != 0) {
        if(n < 0) { if(errno == EINTR) continue; break; }
        text.append(buf, (size_t)n);
    }
    close(fd[0]);
    int st = 0;
    while(waitpid(pid, &st, 0) < 0 && errno == EINTR) {}
    return true;
}

// night_list.broker_view: the trader's read-only overnight view. The ticker list is one argv item, never shell text,
// and holds only what night_list.h ticker_ok takes (security review S2: a vendor news symbol with a quote and shell
// text in it ran as the OSA user)
N::View broker_view(const std::string &repo, const std::vector<std::string> &tickers, const N::Logger &log) {
    N::View v;
    std::vector<std::string> sorted;
    for(auto &t : tickers) if(N::ticker_ok(t)) sorted.push_back(t);
    if(sorted.empty()) return v;
    std::sort(sorted.begin(), sorted.end());
    std::string list;
    for(auto &t : sorted) list += (list.empty() ? "" : ",") + t;
    std::string text;
    if(!run_capture({"timeout", "90", repo + "/automate/osa_trader.sh", "overnight", "--mode", "paper", "--quote", list,
                     "--log-level", "ERROR"}, text)) {
        log.out("WARNING", "overnight broker view failed: cannot start the trader");
        return v;
    }
    std::vector<std::string> lines;
    size_t s = 0;
    while(s <= text.size()) { size_t e = text.find('\n', s); if(e == std::string::npos) e = text.size(); lines.push_back(text.substr(s, e - s)); s = e + 1; }
    for(auto it = lines.rbegin(); it != lines.rend(); ++it) {
        std::string l = otr::strip(*it);
        if(l.empty() || l[0] != '{') continue;
        try {
            J doc = nh::loads(l);
            for(auto &kv : nh::get(doc, "supported").items()) if(kv.value().is_boolean()) v.supported[nh::py_upper(kv.key())] = kv.value().get<bool>();
            for(auto &kv : nh::get(doc, "quotes").items()) { J f = N::f_(kv.value()); if(nh::truthy(f)) v.quotes[nh::py_upper(kv.key())] = nh::fnum(kv.value()); }
        } catch(const std::exception &e) { log.out("WARNING", std::string("overnight broker view failed: ") + e.what()); v = N::View(); }
        return v;
    }
    return v;
}

N::Logger console_logger(const std::string &level) {
    N::Logger L;
    L.out = [level](const std::string &lv, const std::string &m) {
        if(level == "ERROR" && lv != "ERROR") return;
        if(level == "WARNING" && lv == "INFO") return;
        char lb[16];
        std::snprintf(lb, sizeof lb, "%-7s", lv.c_str());
        std::cout << stamp_now() << " " << lb << " [osa_sip.night] " << m << "\n" << std::flush;
    };
    return L;
}

J settings() { return J::parse(osa_sip_driver::SETTINGS_DEFAULTS_JSON); }

// ---- the parity runner: {"data", "now_us", "view": {...}, "bars": {sym: {"source", "rows"}}, "daily": {...} | {"error": ..}}
int rules() {
    std::string line;
    while(std::getline(std::cin, line)) {
        if(otr::strip(line).empty()) continue;
        J ans = J::object();
        J logs = J::array();
        try {
            J r = nh::loads(line);
            std::string data = nh::sget(r, "data");
            nh::fake_clock() = r["now_us"].get<long long>();
            N::When now = N::at(r["now_us"].get<long long>());
            N::IO io;
            J view = nh::get(r, "view"), bars = nh::get(r, "bars"), daily = nh::get(r, "daily");
            io.broker_view = [view](const std::vector<std::string> &) {
                N::View v;
                for(auto &kv : nh::get(view, "supported").items()) if(kv.value().is_boolean()) v.supported[kv.key()] = kv.value().get<bool>();
                for(auto &kv : nh::get(view, "quotes").items()) v.quotes[kv.key()] = nh::fnum(kv.value());
                return v;
            };
            auto frames = [](const J &src, const std::vector<std::string> &syms) {
                std::map<std::string, std::pair<siprun::Frame, std::string>> out;
                for(auto &s : syms) {
                    const J &b = nh::get(src, s);
                    if(!b.is_object()) continue;
                    std::vector<std::array<double, 6>> rows;
                    for(auto &x : b["rows"]) rows.push_back({nh::fnum(x[0]), nh::fnum(x[1]), nh::fnum(x[2]), nh::fnum(x[3]), nh::fnum(x[4]),
                                                             x[5].is_null() ? std::nan("") : nh::fnum(x[5])});
                    out[s] = {frame_of(rows), nh::repr(b["source"])};
                }
                return out;
            };
            io.bars5 = [bars, frames](const std::vector<std::string> &s) { return frames(bars, s); };
            io.daily = [daily, frames](const std::vector<std::string> &s) {
                if(daily.is_object() && daily.contains("error")) throw std::runtime_error(nh::repr(daily["error"]));
                return frames(daily, s);
            };
            N::Logger L;
            L.out = [&logs](const std::string &lv, const std::string &m) { logs.push_back(J::array({lv, m})); };
            N::Settings S = N::Settings::from(settings());
            auto rows = N::build(data, S, io, now, L);
            N::write(data, rows, now, nh::truthy(nh::get(r, "chart")) ? N::chart_fn() : N::ChartFn(), L);
            J out = J::array();
            for(auto &x : rows) { J y = x; y.erase("Tech_Detail"); out.push_back(y); }
            ans["ok"] = true;
            ans["rows"] = out;
        } catch(const std::exception &e) {
            ans = J::object();
            ans["ok"] = false;
            ans["error"] = e.what();
        }
        ans["log"] = logs;
        std::cout << nh::dumps(ans) << "\n" << std::flush;
    }
    return 0;
}

}  // namespace

int main(int argc, char **argv) {
    nh::set_eastern();
    siprun::use_market_tz();
    if(argc > 1 && std::string(argv[1]) == "rules") return rules();
    if(argc > 1 && std::string(argv[1]) == "broker-view") {     // tests: the overnight view of argv[2..] ($OSA_REPO's trader)
        std::string repo = !nh::env("OSA_REPO").empty() ? nh::env("OSA_REPO") : nh::home() + "/git/osa_prod";
        N::View v = broker_view(repo, std::vector<std::string>(argv + 2, argv + argc), console_logger("INFO"));
        J out = J::object();
        out["supported"] = J::object();
        for(auto &kv : v.supported) out["supported"][kv.first] = kv.second;
        std::cout << nh::dumps(out) << "\n";
        return 0;
    }
    std::string data = !nh::env("OSA_DATA").empty() ? nh::env("OSA_DATA") : nh::home() + "/osa_data", level = "INFO";
    bool force = false;
    for(int i = 1; i < argc; i++) {
        std::string a = argv[i];
        if(a == "--data-dir" && i + 1 < argc) data = argv[++i];
        else if(a == "--force") force = true;
        else if(a == "--log-level" && i + 1 < argc) level = nh::py_upper(argv[++i]);
        else if(a == "--core" && i + 1 < argc) { std::string c = argv[++i]; if(c != "main") { std::cerr << "osa_prod runs the production core only\n"; return 64; } }
        else { std::cerr << "unrecognized argument " << a << "\n"; return 2; }
    }
    N::Logger log = console_logger(level);
    N::When now = N::at(nh::now_us());
    if(!force && !N::in_night(now)) {
        log.out("INFO", "night list: not a night session now (20:00-04:00, Sunday-Thursday evenings)");
        return 0;
    }
    try {
        std::string repo = !nh::env("OSA_REPO").empty() ? nh::env("OSA_REPO") : nh::home() + "/git/osa_prod";
        N::IO io;
        io.broker_view = [&](const std::vector<std::string> &t) { return broker_view(repo, t, log); };
        io.bars5 = [](const std::vector<std::string> &s) { return history(s, "5d", "5m", true); };
        io.daily = [](const std::vector<std::string> &s) { return history(s, "1y", "1d", false); };
        J st = settings();
        auto rows = N::build(data, N::Settings::from(st), io, now, log);
        N::write(data, rows, now, N::chart_fn(siprun::jnum(st, "chart_dpi", 110)), log);
    } catch(const std::exception &e) {
        log.out("ERROR", std::string("night list failed: ") + e.what());
        return 1;
    }
    return 0;
}
