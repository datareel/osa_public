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

// osa_regression_fit: the SIP regression models' fits in C++ (the Python fits in
// python/osa_sip/osa_sip/regression/ stay the development version and the reference)
//
//   osa_regression_fit --model sip|sip_trader [--data DIR] [--live] [--now ISO] [--dry-run]
//                      [--snapshot DIR | --no-snapshot | --from-snapshot DIR] [--out DIR] [--report-dir DIR]
//                      [--apis webull]
//
// --from-snapshot DIR: fit an existing snapshot as it is (no new copy of the inputs): the gated cut-over
// (osa_sip_regression.sh, switch cpp) writes live exactly the fit its shadow compare checked.
//
// Shadow (the default): the inputs are copied into <data>/var/osa_regression_cpp/<model>/snapshot, the fit
// reads that copy and writes <data>/var/osa_regression_cpp/<model>/corrections.json (+ history/, report/,
// last_fit.json). Never the live corrections file. python -m osa_sip.regression.cpp_shadow then fits the
// same snapshot in Python and compares (docs/automation/osa_sip_regression_cpp.md).
// --live (the cut-over, automate/osa_sip_regression.sh when the switch says cpp): the live
// <data>/var/osa_regression/<model>/corrections.json and the reports in <data>/proc/admin/osa_regression.
// A failed fit writes nothing (the last good corrections stay in force): exit 2 on an error in the fit,
// 3 when the result fails its own checks, 64 on bad arguments.

#include <filesystem>
#include <iostream>

#include "reg_store.h"

namespace fs = std::filesystem;
using namespace reg;

namespace {

int usage(const std::string &why) {
    if(!why.empty()) std::cerr << "ERROR - " << why << "\n";
    std::cerr << "usage: osa_regression_fit --model sip|sip_trader [--data DIR] [--live] [--now ISO] [--dry-run]\n"
                 "                          [--snapshot DIR | --no-snapshot | --from-snapshot DIR] [--out DIR] [--report-dir DIR]\n"
                 "                          [--apis A,B]\n";
    return 64;
}

const char *MARK = ".osa_regression_snapshot";

void copy_in(const fs::path &from, const fs::path &to) {
    std::error_code ec;
    if(!fs::is_regular_file(from, ec)) return;
    fs::create_directories(to.parent_path());
    fs::copy_file(from, to, fs::copy_options::overwrite_existing, ec);
    if(ec) throw FitError("cannot copy " + from.string() + ": " + ec.message());
}

// Copy what the fit reads into a snapshot folder (only ever a folder this program made, or a new one)
void snapshot(const std::string &model, const std::string &data, const std::string &snap,
              const std::vector<std::string> &apis) {
    fs::path s(snap);
    std::error_code ec;
    if(fs::exists(s, ec)) {
        if(!fs::exists(s / MARK, ec) && !fs::is_empty(s, ec))
            throw FitError("snapshot folder " + snap + " exists and is not a regression snapshot: not replaced");
        fs::remove_all(s, ec);
        if(ec) throw FitError("cannot clear the snapshot folder " + snap);
    }
    fs::create_directories(s);
    { std::ofstream m(s / MARK); m << "inputs copied by osa_regression_fit\n"; }
    for(const auto &rel : sip::inputs()) copy_in(fs::path(data) / rel, s / rel);
    if(model == "sip_trader") {
        for(const auto &api : apis) {
            for(const char *mode : trader::MODES) {
                fs::path d = fs::path(data) / "trading" / api / mode;
                if(!fs::exists(d, ec)) continue;
                fs::create_directories(s / "trading" / api / mode);       // an empty mode folder still counts
                auto days = trader::ledger_days(d.string());
                size_t from = days.size() > trader::LOOKBACK_DAYS ? days.size() - trader::LOOKBACK_DAYS : 0;
                for(size_t i = from; i < days.size(); ++i)
                    copy_in(days[i].second, s / "trading" / api / mode / fs::path(days[i].second).filename());
            }
        }
    }
}

std::vector<std::string> split(const std::string &s, char c) {
    std::vector<std::string> out;
    std::string cur;
    for(char x : s) {
        if(x == c) { if(!cur.empty()) out.push_back(cur); cur.clear(); }
        else cur += x;
    }
    if(!cur.empty()) out.push_back(cur);
    return out;
}

void write_status(const std::string &dir, const J &status) {
    try {
        fs::create_directories(dir);
        write_whole(dir + "/last_fit.json", dumps(status) + "\n", ".last_fit." + std::to_string(getpid()) + ".tmp");
    } catch(const std::exception &) {
    }
}

}  // namespace

int main(int argc, char **argv) {
    std::string model, data, now_text, snap, out, report_dir, from_snap;
    bool live = false, dry = false, no_snapshot = false;
    std::vector<std::string> apis = {"webull"};
    for(int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        auto val = [&](std::string &dst) -> bool {
            size_t eq = a.find('=');
            if(eq != std::string::npos) { dst = a.substr(eq + 1); return true; }
            if(i + 1 >= argc) return false;
            dst = argv[++i];
            return true;
        };
        auto is = [&](const char *opt) { return a == opt || a.rfind(std::string(opt) + "=", 0) == 0; };
        if(a == "fit") continue;                        // `osa_regression_fit fit --model M` reads as the Python CLI
        else if(is("--model")) { if(!val(model)) return usage("--model needs a value"); }
        else if(is("--data") || is("--data-dir")) { if(!val(data)) return usage("--data needs a folder"); }
        else if(is("--now")) { if(!val(now_text)) return usage("--now needs a time"); }
        else if(is("--snapshot")) { if(!val(snap)) return usage("--snapshot needs a folder"); }
        else if(is("--from-snapshot")) { if(!val(from_snap)) return usage("--from-snapshot needs a folder"); }
        else if(is("--out")) { if(!val(out)) return usage("--out needs a folder"); }
        else if(is("--report-dir")) { if(!val(report_dir)) return usage("--report-dir needs a folder"); }
        else if(is("--apis")) { std::string v; if(!val(v)) return usage("--apis needs names"); apis = split(v, ','); }
        else if(a == "--live") live = true;
        else if(a == "--shadow") live = false;
        else if(a == "--dry-run") dry = true;
        else if(a == "--no-snapshot") no_snapshot = true;
        else if(a == "-h" || a == "--help") return usage(""), 0;
        else if(is("--core")) { std::string ignored; val(ignored); }   // the wrapper resolves the core (OSA_DATA)
        else return usage("unknown option " + a);
    }
    if(model != "sip" && model != "sip_trader") return usage("--model sip|sip_trader");
    if(data.empty()) {
        const char *e = std::getenv("OSA_DATA");
        const char *h = std::getenv("HOME");
        data = e && *e ? e : std::string(h ? h : ".") + "/osa_data";
    }
    IsoTime now;
    bool has_now = !now_text.empty();
    if(has_now && !parse_iso(now_text, now)) return usage("--now: not an ISO time: " + now_text);

    std::string shadow_dir = data + "/var/osa_regression_cpp/" + model;
    if(out.empty()) out = live ? data + "/var/osa_regression/" + model : shadow_dir;
    if(report_dir.empty()) report_dir = live ? data + "/proc/admin/osa_regression" : out + "/report";
    if(snap.empty() && !no_snapshot) snap = shadow_dir + "/snapshot";

    J status = J::object();
    status["model"] = model;
    status["mode"] = live ? "live" : dry ? "dry-run" : "shadow";
    status["start"] = stamp(nullptr);
    status["out"] = out;
    if(!from_snap.empty()) {
        if(!fs::is_directory(from_snap)) return usage("--from-snapshot: no folder " + from_snap);
        snap = from_snap;
    }
    status["snapshot"] = no_snapshot ? J(nullptr) : J(snap);
    std::string status_dir = live || out == shadow_dir ? shadow_dir : out;
    J doc;
    try {
        std::string src = data;
        if(!from_snap.empty()) src = from_snap;     // fitted as it is (the compare's own snapshot)
        else if(!no_snapshot) {
            snapshot(model, data, snap, apis);
            src = snap;
        }
        std::string generated = stamp(has_now ? &now : nullptr);
        doc = model == "sip" ? sip::fit(src, generated) : trader::fit(src, generated, apis);
    } catch(const std::exception &e) {
        std::cerr << "ERROR - " << model << " fit failed: " << e.what() << " (nothing written)\n";
        status["rc"] = 2;
        status["error"] = e.what();
        status["end"] = stamp(nullptr);
        if(!dry) write_status(status_dir, status);
        return 2;
    }
    if(dry) {
        std::cout << dumps(with_header(model, doc)) << "\n" << summary_line(model, doc) << "\n";
        return 0;
    }
    try {
        write_corrections(out, model, doc);
        write_report(report_dir, model, doc, APPLIED);
        if(live && out != shadow_dir) {                 // the shadow folder keeps a copy: the compare reads it there
            write_corrections(shadow_dir, model, doc);
            write_report(shadow_dir + "/report", model, doc, APPLIED);
        }
    } catch(const std::exception &e) {
        std::cerr << "ERROR - " << model << " corrections or report not written: " << e.what() << "\n";
        status["rc"] = 3;
        status["error"] = e.what();
        status["end"] = stamp(nullptr);
        write_status(status_dir, status);
        return 3;
    }
    std::string line = summary_line(model, doc);
    status["rc"] = 0;
    status["generated"] = doc["generated"];
    status["summary"] = line;
    status["end"] = stamp(nullptr);
    write_status(status_dir, status);
    std::cout << line << "\n";
    return 0;
}
