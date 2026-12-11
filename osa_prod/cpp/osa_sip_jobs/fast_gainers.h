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

// fast_gainers.h: the SIP 5 minute gainer pickup (osa_public python/osa_sip/osa_sip/fast_gainers.py): one light pass
// of the Alpaca SIP gainers scan (cpp/osa_fetch/alpaca_gainers.h); a NEW gainer is one of the scan's top `top` by move,
// up at least min_move, that the last full run did not analyze (its input snapshot's manifest) and that has not woken
// a run before in this session. A pass with one writes <out>/wake.json and the SIP manager starts a full run.
//
//   <out>/state.json   the last pass (ok / error, last_ok for the process check) and the names that woke a run per
//                      session (today's only)
//   <out>/wake.json    only when a pass found new gainers
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#ifndef OSA_SIP_JOBS_FAST_GAINERS_H
#define OSA_SIP_JOBS_FAST_GAINERS_H

#include "nh_py.h"

namespace sj {

using nh::J;
using nh::get;

// fast_gainers.last_run: (stamp, symbols) of the newest finished full run's input snapshot (the newest 20 folders)
inline std::pair<std::string, std::set<std::string>> last_run(const std::string &inputs_dir) {
    std::vector<std::string> stamps;
    std::error_code ec;
    for(auto &e : nh::fs::directory_iterator(inputs_dir, ec)) if(e.is_directory(ec)) stamps.push_back(e.path().filename().string());
    std::sort(stamps.rbegin(), stamps.rend());
    if(stamps.size() > 20) stamps.resize(20);
    for(auto &s : stamps) {
        std::string folder = nh::join(inputs_dir, s);
        if(!nh::exists(nh::join(folder, "READY"))) continue;
        J m;
        if(!nh::try_load(nh::join(folder, "manifest.json"), m) || !m.is_object()) continue;
        std::set<std::string> out;
        for(auto &x : nh::or_list(get(m, "symbols"))) out.insert(nh::py_upper(nh::repr(x)));
        return {s, out};
    }
    return {"", {}};
}

// The C++ SIP driver (osa_prod) writes no input snapshot under archive/inputs: its run folder is
// var/osa_sip_run_cpp/driver/<stamp>/ (symbols_1d.txt: every analyzed symbol; inputs/inputs.json keyed by ticker; out/
// once it got that far). The newest of the two kinds is the last full run.
inline std::pair<std::string, std::set<std::string>> last_driver_run(const std::string &driver_dir) {
    std::vector<std::string> stamps;
    std::error_code ec;
    for(auto &e : nh::fs::directory_iterator(driver_dir, ec)) if(e.is_directory(ec)) stamps.push_back(e.path().filename().string());
    std::sort(stamps.rbegin(), stamps.rend());
    if(stamps.size() > 20) stamps.resize(20);
    for(auto &s : stamps) {
        std::string folder = nh::join(driver_dir, s);
        if(!nh::exists(nh::join(folder, "out")) || !nh::exists(nh::join(folder, "symbols_1d.txt"))) continue;
        std::set<std::string> out;
        std::ifstream in(nh::join(folder, "symbols_1d.txt"));
        std::string line;
        while(std::getline(in, line)) { line = otr::strip(line); if(!line.empty()) out.insert(nh::py_upper(line)); }
        J inp;
        if(nh::try_load(nh::join(folder, "inputs/inputs.json"), inp) && inp.is_object())
            for(auto it = inp.begin(); it != inp.end(); ++it) out.insert(nh::py_upper(it.key()));
        return {s, out};
    }
    return {"", {}};
}

// fast_gainers.new_gainers: biggest move first
inline std::vector<J> new_gainers(const std::vector<J> &rows, const std::set<std::string> &analyzed, const std::set<std::string> &woken,
                                  int top, double min_move) {
    std::vector<J> ranked;
    for(auto &r : rows) if(nh::truthy(get(r, "Ticker")) && !get(r, "Change").is_null()) ranked.push_back(r);
    std::stable_sort(ranked.begin(), ranked.end(), [](const J &a, const J &b) {
        double ca = nh::fnum(a["Change"]), cb = nh::fnum(b["Change"]);
        if(-ca != -cb) return -ca < -cb;
        return nh::repr(a["Ticker"]) < nh::repr(b["Ticker"]);
    });
    if((int)ranked.size() > std::max(0, top)) ranked.resize(size_t(std::max(0, top)));
    std::vector<J> out;
    for(auto &r : ranked) {
        std::string t = nh::py_upper(nh::repr(r["Ticker"]));
        if(nh::fnum(r["Change"]) >= min_move && !analyzed.count(t) && !woken.count(t)) out.push_back(r);
    }
    return out;
}

// datetime.now(timezone.utc).isoformat(timespec='seconds')
inline std::string utc_isoformat(nh::Tus t) {
    std::string s = nh::iso(t);                         // YYYY-MM-DDTHH:MM:SSZ
    return s.substr(0, 19) + "+00:00";
}
// str(naive local datetime)[:19]
inline std::string local_str(nh::Tus t) {
    nh::Et e = nh::et(t);
    char b[32];
    std::snprintf(b, sizeof b, "%04d-%02d-%02d %02d:%02d:%02d", e.y, e.m, e.d, e.H, e.M, e.S);
    return b;
}

struct ScanAnswer { std::vector<J> rows; std::string error; bool none = false; };

inline void write_json_indent(const std::string &path, const J &doc) {
    nh::makedirs(nh::fs::path(path).parent_path().string());
    std::string name = nh::fs::path(path).filename().string();
    std::string tmp = nh::join(nh::fs::path(path).parent_path().string(), "." + name + "." + std::to_string(getpid()) + ".tmp");
    nh::write_replace(path, nh::dump_indent1(doc), tmp);
}

struct Log { std::function<void(const char *, const std::string &)> out; };

// fast_gainers.run: one pass; returns the state written (throws ScanFailed after writing the failed state)
struct ScanFailed : std::runtime_error { using std::runtime_error::runtime_error; };
inline J run_pass(const std::string &archive, const std::string &driver_dir, const std::string &out, nh::Tus now, const std::string &phase, int top, double min_move,
                  const std::function<ScanAnswer()> &scan, const Log &log) {
    double t0 = nh::mono();
    std::string key = local_str(now).substr(0, 10) + " " + phase;
    J state;
    if(!nh::try_load(nh::join(out, "state.json"), state) || !state.is_object() || state.empty()) state = J::object();
    J woken_all = J::object();
    J w = get(state, "woken");
    if(nh::truthy(w) && w.is_object())
        for(auto it = w.begin(); it != w.end(); ++it) if(it.key().substr(0, 10) == key.substr(0, 10)) woken_all[it.key()] = it.value();
    std::set<std::string> woken;
    for(auto &x : nh::or_list(get(woken_all, key))) woken.insert(nh::repr(x));
    auto lr = last_run(nh::join(archive, "inputs"));
    if(!driver_dir.empty()) {
        auto dr = last_driver_run(driver_dir);
        if(!dr.first.empty() && dr.first > lr.first) lr = dr;
    }
    ScanAnswer sa = scan();
    std::string error = sa.none ? "no scan answer" : sa.error;
    if(!error.empty()) {
        double took = reg::py_round(nh::mono() - t0, 2);
        log.out("ERROR", "fast gainers (" + phase + "): the Alpaca gainers scan failed: " + error + " (" + nh::fmt("%.1f", took) + " s)");
        J failed = J::object();
        for(auto it = state.begin(); it != state.end(); ++it) if(it.key() != "woken") failed[it.key()] = it.value();
        failed["at"] = utc_isoformat(nh::now_us());
        failed["local"] = local_str(now);
        failed["phase"] = phase;
        failed["ok"] = false;
        failed["error"] = nh::head(error, 300);
        failed["seconds"] = took;
        failed["woken"] = woken_all;
        write_json_indent(nh::join(out, "state.json"), failed);
        throw ScanFailed(error);
    }
    auto fresh = new_gainers(sa.rows, lr.second, woken, top, min_move);
    J names = J::array();
    for(auto &r : fresh) names.push_back(nh::py_upper(nh::repr(r["Ticker"])));
    double took = reg::py_round(nh::mono() - t0, 2);
    J doc = J::object();
    doc["at"] = utc_isoformat(nh::now_us());
    doc["local"] = local_str(now);
    doc["phase"] = phase;
    doc["last_run"] = lr.first;
    doc["scanned_rows"] = (long)sa.rows.size();
    doc["top"] = top;
    doc["min_move"] = min_move;
    doc["new"] = names;
    doc["seconds"] = took;
    doc["ok"] = true;
    doc["error"] = "";
    doc["last_ok"] = doc["at"];
    if(!names.empty()) {
        std::set<std::string> all = woken;
        for(auto &n : names) all.insert(n.get<std::string>());
        J l = J::array();
        for(auto &n : all) l.push_back(n);
        woken_all[key] = l;
        J wake = doc;
        J rows = J::array();
        for(auto &r : fresh) {
            J x = J::object();
            x["Ticker"] = r["Ticker"];
            x["Change"] = r["Change"];
            x["Price"] = get(r, "Price");
            x["Dollar_Volume"] = get(r, "Dollar_Volume");
            rows.push_back(x);
        }
        wake["rows"] = rows;
        write_json_indent(nh::join(out, "wake.json"), wake);
        std::string list;
        for(auto &r : fresh) list += (list.empty() ? "" : ", ") + nh::repr(r["Ticker"]) + " " + nh::fmt("%+.0f", nh::fnum(r["Change"]) * 100) + "%";
        log.out("INFO", "fast gainers (" + phase + "): " + std::to_string(names.size()) + " new gainer(s) since run " +
                        (lr.first.empty() ? "-" : lr.first) + ", waking a full run: " + list + " (" + nh::fmt("%.1f", took) + " s)");
    } else {
        log.out("INFO", "fast gainers (" + phase + "): no new gainer in the top " + std::to_string(top) + " up >= " + nh::fmt("%.0f", 100 * min_move) +
                        "% since run " + (lr.first.empty() ? "-" : lr.first) + " (" + std::to_string(sa.rows.size()) + " rows, " + nh::fmt("%.1f", took) + " s)");
    }
    J st = doc;
    st["woken"] = woken_all;
    write_json_indent(nh::join(out, "state.json"), st);
    return st;
}

}  // namespace sj

#endif
