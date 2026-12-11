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

// osa_sip_fast_gainers: the SIP 5 minute gainer pickup in C++ (osa_public python/osa_sip/osa_sip/fast_gainers.py +
// osa_sip_fast_gainers.py; the Python stays the development version and the reference). The SIP manager runs it
// (automate/osa_sip_fast_gainers.sh) every fast_gainers_every_min minutes between the full runs.
//
//   osa_sip_fast_gainers [--data-dir DIR] [--out DIR] [--top N] [--daytrade-gainers N] [--min-move F]
//                        [--alpaca-gainers-min-price F] [--alpaca-gainers-min-dollar-volume F] [--log-level LEVEL]
//   test hooks (the parity test): --scan-file FILE (canned scan: {"rows": [...]} | {"error": "..."} | null),
//                                 --now-us N (the clock, microseconds since the epoch)
//
// Exit 0 on a pass (with or without a wake), 1 when the scan failed (state.json says so) or the pass failed.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include <iostream>

#include "alpaca_gainers.h"
#include "fast_gainers.h"
#include "market_calendar.h"

namespace {

using nh::J;
using nh::get;

std::string stamp_now() {
    nh::Et e = nh::et(nh::now_us());
    char b[32];
    std::snprintf(b, sizeof b, "%04d-%02d-%02d %02d:%02d:%02d", e.y, e.m, e.d, e.H, e.M, e.S);
    return b;
}

}  // namespace

int main(int argc, char **argv) {
    nh::set_eastern();
    std::map<std::string, std::string> a;
    for(int i = 1; i < argc; i++) {
        std::string s = argv[i];
        if(s.rfind("--", 0) != 0) { std::cerr << "unexpected argument " << s << "\n"; return 64; }
        size_t eq = s.find('=');
        if(eq != std::string::npos) a[s.substr(0, eq)] = s.substr(eq + 1);
        else if(i + 1 < argc) a[s] = argv[++i];
        else { std::cerr << "argument " << s << ": expected one argument\n"; return 64; }
    }
    auto opt = [&](const char *k, const std::string &d) { auto it = a.find(k); return it == a.end() ? d : it->second; };
    std::string level = nh::py_upper(opt("--log-level", "INFO"));
    sj::Log log;
    log.out = [&](const char *lv, const std::string &m) {
        if(level == "ERROR" && std::string(lv) != "ERROR") return;
        if(level == "WARNING" && std::string(lv) == "INFO") return;
        char lb[16];
        std::snprintf(lb, sizeof lb, "%-7s", lv);
        std::cout << stamp_now() << " " << lb << " [osa_sip.fast_gainers] " << m << "\n" << std::flush;
    };
    try {
        std::string data = opt("--data-dir", !nh::env("OSA_DATA").empty() ? nh::env("OSA_DATA") : nh::home() + "/osa_data");
        if(a.count("--now-us")) nh::fake_clock() = std::stoll(a["--now-us"]);
        nh::Tus now = nh::now_us();
        std::string out = opt("--out", "");
        if(out.empty()) {
            std::string base = nh::env("OSA_SIP_MANAGER_DIR");
            if(base.empty()) {
                std::string var = nh::env("OSAvar");
                if(var.empty()) var = nh::join(!nh::env("OSA_DATA").empty() ? nh::env("OSA_DATA") : nh::home() + "/osa_data", "var");
                base = nh::join(var, "osa_sip_manager");
            }
            out = nh::join(base, "fast_gainers");
        }
        // the settings the scan reads (osa_sip config.Settings defaults, the manager's extra args over them)
        osafetch::json st = {{"alpaca_gainers", true}, {"alpaca_gainers_min_price", 0.01}, {"alpaca_gainers_min_dollar_volume", 250000.0},
                             {"alpaca_gainers_max_spread_pct", 5.0}, {"alpaca_gainers_top", 40}, {"alpaca_losers", true},
                             {"movers_min_change", 0.02}};
        int daytrade_gainers = 40;
        if(a.count("--daytrade-gainers")) daytrade_gainers = std::stoi(a["--daytrade-gainers"]);
        if(a.count("--alpaca-gainers-min-price")) st["alpaca_gainers_min_price"] = std::stod(a["--alpaca-gainers-min-price"]);
        if(a.count("--alpaca-gainers-min-dollar-volume")) st["alpaca_gainers_min_dollar_volume"] = std::stod(a["--alpaca-gainers-min-dollar-volume"]);
        int top = a.count("--top") ? std::stoi(a["--top"]) : daytrade_gainers;
        double min_move = a.count("--min-move") ? std::stod(a["--min-move"]) : 0.10;
        nh::Et e = nh::et(now);
        std::string day = nh::ymd(e.y, e.m, e.d);
        int minutes = e.H * 60 + e.M;
        int close = osacal::close_minute(day, osacal::from_env());
        std::string phase = minutes < 9 * 60 + 30 ? "pre" : minutes < close ? "regular" : "post";
        std::string archive = nh::join(data, "screeners/sip/reports/archive");
        std::string asset_cache = nh::join(nh::pick(nh::join(data, "var/osa_sip/cache"), nh::join(data, "proc/osa_sip/cache")), "alpaca_assets.json");
        std::function<sj::ScanAnswer()> scan = [&]() {
            sj::ScanAnswer ans;
            if(a.count("--scan-file")) {
                J doc = nh::load_file(a["--scan-file"]);
                if(doc.is_null()) { ans.none = true; return ans; }
                if(nh::truthy(get(doc, "error"))) { ans.error = nh::repr(doc["error"]); return ans; }
                for(auto &r : nh::or_list(get(doc, "rows"))) ans.rows.push_back(r);
                return ans;
            }
            osafetch::GainersResult g = osafetch::gainers_scan(st, asset_cache, now / 1000000, phase);
            if(!g.error.empty()) { ans.error = g.error; return ans; }
            for(auto &r : g.rows) ans.rows.push_back(J::parse(r.dump()));
            return ans;
        };
        // the C++ driver's run folders (production); a test root without them reads archive/inputs only
        std::string driver_dir = a.count("--scan-file") && !a.count("--driver-dir") ? "" : opt("--driver-dir", nh::join(data, "var/osa_sip_run_cpp/driver"));
        sj::run_pass(archive, driver_dir, out, now, phase, top, min_move, scan, log);
    } catch(const sj::ScanFailed &) {
        return 1;
    } catch(const std::exception &ex) {
        log.out("ERROR", std::string("fast gainers: the pass failed\n") + ex.what());
        return 1;
    }
    return 0;
}
