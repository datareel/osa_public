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
// osa_forecast_tool: the forecast cone's diagnostics in C++ for osa_prod, the twin of osa_public's
// `osa_forecast.py show` and `osa_forecast.py bars` (python/osa_sip/osa_sip/forecast/cli.py cmd_show / cmd_bars;
// the Python stays the development version). Called by automate/osa_forecast.sh (with fit, score and eval).
//
//   osa_forecast_tool [--data DIR] show
//        the model (var/osa_forecast/forecast_model.json: version, fit date, samples, days, the head counts) and
//        the latest scores (proc/osa_forecast/forecast_scores.json: each session's window scores)
//   osa_forecast_tool [--data DIR] bars --day YYYY-MM-DD [--archive DIR ...] [--out DIR] [--period 60d]
//        a day's 5 minute bars (4:00-20:00) for every ticker on that day's archived SIP lists + SPY into
//        <out>/<day>.csv (default proc/osa_forecast/bars): symbol,time_et,open,high,low,close,volume,final
//        (Alpaca SIP bars, the run's provider; the Alpaca market data key from the environment only)
//
// Exit 0; bars: 1 when the bars cannot be written; 2 usage. Tests: automate/tests/run_osa_forecast_tool_tests.sh.
// ----------------------------------------------------------- //
#include <glob.h>
#include <sys/stat.h>

#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <map>
#include <regex>
#include <set>
#include <string>
#include <vector>

#include "alpaca_bars.h"
#include "carry.h"
#include "cone_model.h"
#include "entry_discipline.h"
#include "pyjson.h"

namespace fs = std::filesystem;
using otr::J;

static int usage(const std::string &why) {
    std::fprintf(stderr, "usage: osa_forecast_tool [--data DIR] show | bars --day YYYY-MM-DD [--archive DIR ...] [--out DIR] [--period 60d]\n"
                         "osa_forecast_tool: error: %s\n", why.c_str());
    return 2;
}

static std::string envs(const char *k) { const char *v = std::getenv(k); return v ? v : ""; }

// spec.load_json(path): the document, or null when it is missing or not JSON
static J load_json(const std::string &path) {
    try { return otr::pyjson::read_json(path); } catch(const std::exception &) { return J(); }
}

static J pyget(const J &o, const char *k) { return (o.is_object() && o.contains(k)) ? o.at(k) : J(); }

static int cmd_show(const std::string &data) {
    J m = load_json((fs::path(data) / "var" / "osa_forecast" / "forecast_model.json").string());
    if(otr::py_truthy(m)) {
        J days = pyget(m, "days");
        if(!otr::py_truthy(days)) days = J::array({"?"});
        std::printf("model %s fit %s: %s samples, days %s..%s\n", otr::py_str(pyget(m, "version")).c_str(), otr::py_str(pyget(m, "fit_date")).c_str(),
                    otr::py_str(pyget(m, "samples")).c_str(), otr::py_str(days.front()).c_str(), otr::py_str(days.back()).c_str());
        std::printf("%s\n", otr::dumps_indent(pyget(m, "n"), 1).c_str());
    } else {
        std::printf("no forecast_model.json (the cone draws the baseline)\n");
    }
    J s = load_json((fs::path(data) / "proc" / "osa_forecast" / "forecast_scores.json").string());
    if(otr::py_truthy(s)) {
        J out = J::object();
        for(auto it = s.at("sessions").begin(); it != s.at("sessions").end(); ++it) {
            J w = J::object();
            for(auto jt = it.value().begin(); jt != it.value().end(); ++jt) w[jt.key()] = pyget(jt.value(), "score");
            out[it.key()] = w;
        }
        std::printf("%s\n", otr::dumps_indent(out, 1).c_str());
    }
    return 0;
}

// fit.archived_lists(dirs): {(stamp, kind): path} of every archived list file (a later folder wins a stamp seen twice)
static std::map<std::pair<std::string, std::string>, std::string> archived_lists(const std::vector<std::string> &dirs) {
    static const std::regex rx(R"(sip_daytrade_top10(?:_(pre|regular|post))?_(\d{8}_\d{6})\.csv(?:\.gz)?$)");
    std::map<std::pair<std::string, std::string>, std::string> found;
    for(const auto &d : dirs) {
        std::error_code ec;
        if(!fs::is_directory(d, ec)) continue;
        std::vector<std::string> paths;
        for(auto it = fs::recursive_directory_iterator(d, fs::directory_options::skip_permission_denied, ec); it != fs::recursive_directory_iterator(); it.increment(ec)) {
            if(ec) break;
            std::string n = it->path().filename().string();
            if(n.rfind("sip_daytrade_top10", 0) == 0) paths.push_back(it->path().string());
        }
        std::sort(paths.begin(), paths.end());
        for(const auto &p : paths) {
            std::smatch m;
            std::string n = fs::path(p).filename().string();
            if(std::regex_search(n, m, rx)) found[{m[2].str(), m[1].matched ? m[1].str() : "day"}] = p;
        }
    }
    return found;
}

static int cmd_bars(const std::string &data, const std::string &day, std::vector<std::string> archive, std::string out, const std::string &period) {
    if(archive.empty()) {
        std::string rep = (fs::path(data) / "screeners" / "sip" / "reports").string();
        archive = {rep + "/archive"};
        for(const char *r : {"var", "proc"}) archive.push_back((fs::path(data) / r / "internal" / "screeners" / "sip" / "reports" / "archive").string());
    }
    std::set<std::string> tickers = {"SPY"};
    std::string compact;
    for(char c : day) if(c != '-') compact += c;
    for(auto &kv : archived_lists(archive))
        if(kv.first.first.substr(0, 8) == compact)
            for(auto &row : cone::read_list(kv.second)) tickers.insert(row["Ticker"]);
    if(out.empty()) out = (fs::path(data) / "proc" / "osa_forecast" / "bars").string();
    std::error_code ec;
    fs::create_directories(out, ec);
    std::string path = (fs::path(out) / (day + ".csv")).string(), tmp = path + ".tmp";
    std::ofstream fh(tmp, std::ios::binary | std::ios::trunc);
    if(!fh) { std::fprintf(stderr, "cannot write %s\n", tmp.c_str()); return 1; }
    fh << "symbol,time_et,open,high,low,close,volume,final\r\n";      // the csv module's lines end in \r\n
    long lines = 0;
    std::vector<std::string> syms(tickers.begin(), tickers.end());
    osafetch::BarsAnswer ans = osafetch::history_many(syms, period, "5m", true, (int64_t)std::time(nullptr));
    if(!ans.error.empty()) std::fprintf(stderr, "Alpaca bars: %s\n", ans.error.c_str());
    for(const auto &t : syms) {                                      // sorted, as the Python
        auto it = ans.bars.find(t);
        if(it == ans.bars.end() || it->second.empty()) continue;
        for(const auto &b : it->second) {
            double et = otr::entry_discipline::utc_to_et(double(b.t));
            std::string iso = otr::secs_iso(std::floor(et));
            if(iso.substr(0, 10) != day) continue;
            fh << t << "," << iso.substr(0, 10) << " " << iso.substr(11, 5) << "," << otr::py_str(J(b.o)) << "," << otr::py_str(J(b.h)) << ","
               << otr::py_str(J(b.l)) << "," << otr::py_str(J(b.c)) << "," << b.v << ",1\r\n";
            lines++;
        }
    }
    fh.close();
    if(!fh) { std::fprintf(stderr, "cannot write %s\n", tmp.c_str()); return 1; }
    fs::rename(tmp, path, ec);
    if(ec) { std::fprintf(stderr, "cannot rename %s: %s\n", tmp.c_str(), ec.message().c_str()); return 1; }
    std::fprintf(stderr, "%s: %zu symbols, %ld bars\n", path.c_str(), tickers.size(), lines);
    return 0;
}

int main(int argc, char **argv) {
    std::string data, cmd, day, out, period = "60d";
    std::vector<std::string> archive;
    for(int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto val = [&](std::string &dst) { if(i + 1 >= argc) return false; dst = argv[++i]; return true; };
        bool ok = true;
        if(a == "--data") ok = val(data);
        else if(cmd.empty() && (a == "show" || a == "bars")) cmd = a;
        else if(cmd == "bars" && a == "--day") ok = val(day);
        else if(cmd == "bars" && a == "--archive") { std::string v; ok = val(v); archive.push_back(v); }
        else if(cmd == "bars" && a == "--out") ok = val(out);
        else if(cmd == "bars" && a == "--period") ok = val(period);
        else return usage("unrecognized arguments: " + a);
        if(!ok) return usage("argument " + a + ": expected one argument");
    }
    if(data.empty()) data = envs("OSA_DATA");
    if(data.empty()) data = envs("HOME") + "/osa_data";
    if(cmd == "show") return cmd_show(data);
    if(cmd == "bars") {
        static const std::regex drx(R"(^\d{4}-\d{2}-\d{2}$)");
        if(!std::regex_match(day, drx)) return usage("bars needs --day YYYY-MM-DD");
        return cmd_bars(data, day, archive, out, period);
    }
    return usage("a command is required (show, bars; fit: osa_forecast_fit, score: osa_forecast_score, eval: osa_sip_cone --print)");
}
