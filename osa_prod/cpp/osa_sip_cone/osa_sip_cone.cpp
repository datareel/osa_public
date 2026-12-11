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
// osa_sip_cone: the forecast cone of every pick of a SIP run
// (docs/automation/osa_sip_cone.md).
//
// Started by osa_sip_run at the very end of a run, after every list
// is published (a detached child; the run never waits for it). It
// only READS the run's files and writes only its own:
//
//   reads   <data>/var/internal (else proc/internal)/screeners/sip/reports/sip_daytrade_top10_<phase>.csv + sip_daytrade_top10.csv
//           <data>/proc/osa_forecast/inputs/<stamp>/bars_5m.csv          (the run's 5 minute bars, + SPY)
//           <data>/var/osa_forecast/forecast_model.json, calibration.json (the Python fit; none = baseline)
//   writes  <data>/var/internal (else proc/internal)/screeners/sip/reports/forecast/sip_forecast_<stamp>.json, sip_forecast_latest.json
//           <data>/var/internal (else proc/internal)/screeners/sip/reports/forecast/charts/sip_forecast_<TICKER>_<phase>.png
//           <data>/proc/osa_forecast/<day>/forecasts.jsonl   (one line per pick: the database is built from it)
//           <var>/osa_forecast/oodb/YYYY/MM/DD/               (the forecast object database, forecast_db.h)
//
// A cone never blocks or changes a list: a time limit (--limit-sec, default 20) ends the process, every file is
// written to a temp name and renamed, and the exit code is only logged by the run.
//   0 done, 1 nothing to forecast (no list or no bars), 2 bad arguments, 3 time limit
//
//   osa_sip_cone --stamp YYYYmmdd_HHMMSS --phase pre|regular|post --data DIR [--var DIR] [--model F]
//                [--calibration F] [--list F]... [--bars F] [--out DIR] [--no-charts] [--no-db] [--limit-sec N]
//                [--print]      (--print: the forecasts as JSON on stdout, nothing written; the parity test)
// ----------------------------------------------------------- //
#include <stdexcept>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <set>
#include <string>
#include <vector>

#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>

#include "cone_model.h"
#include "cone_spike.h"
#ifndef OSA_CONE_NO_CAIRO
#include "cone_chart.h"
#endif
#ifndef OSA_CONE_NO_DB
#include "forecast_db.h"
#endif

namespace fs = std::filesystem;
using json = nlohmann::json;

static void on_alarm(int) {
  const char msg[] = "osa_sip_cone: time limit reached, stopped\n";
  if(write(2, msg, sizeof(msg) - 1) < 0) {}
  _exit(3);
}

static bool write_atomic(const std::string &path, const std::string &text) {
  std::error_code ec;
  fs::create_directories(fs::path(path).parent_path(), ec);
  std::string tmp = path + ".tmp." + std::to_string(getpid());
  {
    std::ofstream out(tmp, std::ios::binary);
    if(!out) return false;
    out << text;
    if(!out) return false;
  }
  if(rename(tmp.c_str(), path.c_str()) != 0) { fs::remove(tmp, ec); return false; }
  return true;
}

static bool append_locked(const std::string &path, const std::string &lines) {
  std::error_code ec;
  fs::create_directories(fs::path(path).parent_path(), ec);
  int fd = open(path.c_str(), O_WRONLY | O_CREAT | O_APPEND, 0644);
  if(fd < 0) return false;
  flock(fd, LOCK_EX);
  size_t off = 0;
  bool ok = true;
  while(off < lines.size()) {
    ssize_t n = write(fd, lines.data() + off, lines.size() - off);
    if(n <= 0) { ok = false; break; }
    off += (size_t)n;
  }
  fsync(fd);
  flock(fd, LOCK_UN);
  close(fd);
  return ok;
}

// Leftover temp files of a run the time limit stopped
static void sweep_tmp(const std::string &dir) {
  std::error_code ec;
  if(!fs::exists(dir, ec)) return;
  for(auto &e : fs::recursive_directory_iterator(dir, ec))
    if(e.is_regular_file(ec) && e.path().filename().string().find(".tmp.") != std::string::npos) fs::remove(e.path(), ec);
}

static void usage() {
  std::cout << "osa_sip_cone --stamp YYYYmmdd_HHMMSS --phase pre|regular|post --data DIR [--var DIR] [--model F]\n"
               "             [--calibration F] [--list F]... [--bars F] [--out DIR] [--no-charts] [--no-db]\n"
               "             [--limit-sec N] [--print]\n";
}

static int real_main(int argc, char **argv) {
  std::string stamp, phase, data, var, model_path, cal_path, bars_path, out_dir;
  std::vector<std::string> lists;
  bool charts = true, use_db = true, print = false;
  int limit = 20;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&](std::string &dst) { if(i + 1 < argc) dst = argv[++i]; };
    if(a == "--stamp") val(stamp);
    else if(a == "--phase") val(phase);
    else if(a == "--data") val(data);
    else if(a == "--var") val(var);
    else if(a == "--model") val(model_path);
    else if(a == "--calibration") val(cal_path);
    else if(a == "--bars") val(bars_path);
    else if(a == "--out") val(out_dir);
    else if(a == "--list") { std::string v; val(v); lists.push_back(v); }
    else if(a == "--no-charts") charts = false;
    else if(a == "--no-db") use_db = false;
    else if(a == "--print") print = true;
    else if(a == "--limit-sec") { std::string v; val(v); limit = atoi(v.c_str()); }
    else if(a == "--help" || a == "-h") { usage(); return 0; }
    else { std::cerr << "osa_sip_cone: unknown option " << a << "\n"; usage(); return 2; }
  }
  if(limit > 0) {
    signal(SIGALRM, on_alarm);
    alarm((unsigned)limit);
  }
  if(data.empty() && getenv("OSA_DATA")) data = getenv("OSA_DATA");
  int y, mo, d, hh, mm, ss;
  if(stamp.size() < 15 || sscanf(stamp.c_str(), "%4d%2d%2d_%2d%2d%2d", &y, &mo, &d, &hh, &mm, &ss) != 6 ||
     (phase != "pre" && phase != "regular" && phase != "post") || data.empty()) {
    std::cerr << "osa_sip_cone: --stamp YYYYmmdd_HHMMSS, --phase pre|regular|post and --data DIR are required\n";
    usage();
    return 2;
  }
  char dbuf[16];
  snprintf(dbuf, sizeof(dbuf), "%04d-%02d-%02d", y, mo, d);
  std::string day = dbuf;
  int now_min = hh * 60 + mm;
  if(var.empty()) var = getenv("OSAvar") ? getenv("OSAvar") : data + "/var";
  // the internal twin root (storage.internal_twin): var/internal since the 2026-11-02n migration, proc/internal before
  std::string reports;
  {
    std::error_code ec;
    bool v = fs::exists(data + "/var/internal", ec) || !fs::exists(data + "/proc/internal", ec);
    reports = data + (v ? "/var/internal" : "/proc/internal") + "/screeners/sip/reports";
  }
  if(lists.empty()) lists = {reports + "/sip_daytrade_top10_" + phase + ".csv", reports + "/sip_daytrade_top10.csv"};
  if(bars_path.empty()) bars_path = data + "/proc/osa_forecast/inputs/" + stamp + "/bars_5m.csv";
  if(model_path.empty()) model_path = data + "/var/osa_forecast/forecast_model.json";
  if(cal_path.empty()) cal_path = data + "/var/osa_forecast/calibration.json";
  if(out_dir.empty()) out_dir = reports + "/forecast";

  // the picks: the session list's rows first, then the day list's other tickers
  std::vector<cone::Row> rows;
  std::set<std::string> seen;
  for(auto &p : lists)
    for(auto &r : cone::read_list(p))
      if(seen.insert(r["Ticker"]).second) rows.push_back(r);
  cone::BarMap bars = cone::read_bars(bars_path);
  cone::Model model = cone::load_model(model_path, cal_path, day);
  // the SIP class cone (personal 11/25: "lets produce 3 cone classes SIP, TAM, and FAM"; no shadow): the spike cone
  // when var/osa_forecast/spike_model.json is there (python/osa_forecast_classes/spike_fit.py), else the old model
  // a dev core's run: its own root first, then production's (OSA_CORE_MAIN_DATA) for the model, the Level 2 reads
  // and the news
  const char *mainp = std::getenv("OSA_CORE_MAIN_DATA");
  std::string main_data = (mainp && *mainp) ? std::string(mainp) : data;
  cone::SpikeModel spike = cone::load_spike_model(data + "/var/osa_forecast/spike_model.json");
  if(!spike.ok && main_data != data) spike = cone::load_spike_model(main_data + "/var/osa_forecast/spike_model.json");
  std::vector<cone::Forecast> fs_;
  static const std::vector<cone::Bar> none;
  const std::vector<cone::Bar> &spy = bars.count("SPY") ? bars["SPY"] : none;
  for(auto &r : rows) {
    auto it = bars.find(r["Ticker"]);
    if(it == bars.end()) continue;
    cone::Forecast f;
    bool got = spike.ok ? cone::evaluate_spike(spike, main_data, r, phase, it->second, day, now_min, f)
                        : cone::evaluate(model, r, phase, it->second, spy, day, now_min, f);
    if(got) fs_.push_back(f);
  }
  json arr = json::array();
  for(auto &f : fs_) arr.push_back(cone::to_json(f));
  if(print) {
    std::cout << arr.dump() << "\n";
    return fs_.empty() ? 1 : 0;
  }
  if(rows.empty() || bars.empty()) {
    std::cerr << "osa_sip_cone: " << (rows.empty() ? "no list rows" : "no bars (" + bars_path + ")") << ", nothing written\n";
    return 1;
  }
  sweep_tmp(out_dir);
  std::string version = spike.ok ? "sip-spike-" + spike.fit_date : model.ok ? model.version : std::string("baseline");
  json doc;
  doc["stamp"] = stamp;
  doc["day"] = day;
  doc["phase"] = phase;
  doc["model_version"] = version;
  doc["model_fit_date"] = spike.ok ? json(spike.fit_date) : model.ok ? json(model.fit_date) : json(nullptr);
  doc["baseline"] = !spike.ok && !model.ok;
  doc["class"] = "SIP";
  doc["cone"] = spike.ok ? "spike (from the start of a spike, up to 4 hours)" : "bars (the old model)";
  doc["picks"] = arr;
  doc["skipped"] = (int)(rows.size() - fs_.size());
  std::string text = doc.dump(1) + "\n";
  bool ok = write_atomic(out_dir + "/sip_forecast_" + stamp + ".json", text);
  ok = write_atomic(out_dir + "/sip_forecast_latest.json", text) && ok;
  // the master copy
  std::string lines;
  for(size_t i = 0; i < fs_.size(); i++) {
    json j = arr[i];
    j["type"] = "forecast";
    j["id"] = stamp + "|" + fs_[i].ticker + "|" + phase;
    j["day"] = day;
    j["stamp"] = stamp;
    j["event_time"] = fs_[i].origin_time;
    j["model_version"] = version;
    lines += j.dump() + "\n";
  }
  std::string jsonl = data + "/proc/osa_forecast/" + day + "/forecasts.jsonl";
  ok = append_locked(jsonl, lines) && ok;
  int drawn = 0;
#ifndef OSA_CONE_NO_CAIRO
  if(charts && !fs_.empty()) {
    osachart::BaseMap base(cone::chart_spec(day, now_min));    // the shared layout, once per run
    std::string cdir = out_dir + "/charts";
    std::error_code ec;
    fs::create_directories(cdir, ec);
    for(auto &f : fs_) {
      std::string png = cdir + "/sip_forecast_" + f.ticker + "_" + phase + ".png";
      std::string tmp = png + ".tmp." + std::to_string(getpid());
      if(base.ok() && cone::draw_cone_chart(base, f, phase, tmp) && rename(tmp.c_str(), png.c_str()) == 0) drawn++;
      else fs::remove(tmp, ec);
    }
  }
#endif
  std::string db_note = "off";
#ifndef OSA_CONE_NO_DB
  if(use_db) {                       // never waits: a busy writer picks the lines up on its next pass
    fcdb::Writer w;
    w.data = data;
    w.var = var;
    if(w.open(false)) { w.pass(); db_note = std::to_string(w.added) + " added"; w.close(); }
    else db_note = "skipped (" + w.err + ")";
  }
#endif
  std::cerr << "osa_sip_cone: " << stamp << " " << phase << ": " << fs_.size() << " cones (" << version << "), "
            << drawn << " charts, db " << db_note << (ok ? "" : ", WRITE ERRORS") << "\n";
  return ok ? 0 : 1;
}

// an error (a failed write: forecast_db save_sources) ends the run with exit 1 and one line, never an abort (review round 3)
int main(int argc, char **argv) {
  try { return real_main(argc, argv); }
  catch(const std::exception &e) { std::fprintf(stderr, "osa_sip_cone: %s\n", e.what()); return 1; }
}
