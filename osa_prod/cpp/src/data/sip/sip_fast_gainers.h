// SPDX-License-Identifier: GPL-3.0-or-later
// sip_fast_gainers.h: the 5-minute gainers pickup between full SIP runs (the old OSA's osa_sip_fast_gainers). One gainers
// scan; a top gainer (biggest move first, the top N, up at least min_move) that the last full run did not analyze
// and that did not already wake a run this session writes <out>/wake.json, and the manager starts a full run.
//   <out>/state.json   the last pass (ok / error, last_ok) and the names that woke a run per session, today's only
//   <out>/wake.json    only when a pass found new gainers
// Both as Python json.dumps(indent=1), dot temp file and rename (osa_prod's atomic write). The scan comes through
// sources/sip_sources.h (DisabledScan unless osa_prod owns the feeds; RecordedScan for replays and tests).
#ifndef OSA_SIP_FAST_GAINERS_H
#define OSA_SIP_FAST_GAINERS_H

#include <algorithm>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <functional>
#include <set>

#include "sip_gainers.h"
#include "sources/sip_sources.h"

namespace osa::sip {

// 12/24: the first pass of the day (04:00) ran beside the day's first gainers scan; the first 10 minutes of the
// pre-market wait for it (cal::before_first_input), a stale scan after them is a failure
constexpr int kFirstScanGraceMin = 10;

inline std::string upper(std::string s) { for(auto &c : s) c = (char)std::toupper((unsigned char)c); return s; }
inline std::string ticker_text(const json &v) { return v.is_string() ? v.get<std::string>() : v.dump(); }

// The last full run: (stamp, analyzed symbols) of the newest of the 20 newest run folders that got to its lists: a osa_prod
// folder with gather.json and no error in it (the symbols are inputs/inputs.json's keys), or an old OSA one (out/ and
// symbols_1d.txt, plus those keys). A446: only the old OSA's form was known, so on osa_prod's own folders the last run was always
// "" and every top gainer was new
inline std::pair<std::string, std::set<std::string>> last_driver_run(const std::string &driver_dir) {
  namespace fs = std::filesystem;
  std::vector<std::string> stamps;
  std::error_code ec;
  for(auto &e : fs::directory_iterator(driver_dir, ec)) if(e.is_directory(ec)) stamps.push_back(e.path().filename().string());
  std::sort(stamps.rbegin(), stamps.rend());
  if(stamps.size() > 20) stamps.resize(20);
  for(auto &s : stamps) {
    fs::path f = fs::path(driver_dir) / s;
    json done;
    std::string why;
    bool osa_run = read_json((f / "gather.json").string(), done, why) && done.is_object() && !done.contains("error");
    if(!osa_run && (!fs::exists(f / "out", ec) || !fs::exists(f / "symbols_1d.txt", ec))) continue;
    std::set<std::string> out;
    std::ifstream in(f / "symbols_1d.txt");
    std::string line;
    while(std::getline(in, line)) {
      size_t a = line.find_first_not_of(" \t\r\n"), b = line.find_last_not_of(" \t\r\n");
      if(a != std::string::npos) out.insert(upper(line.substr(a, b - a + 1)));
    }
    json inp;
    std::string e;
    if(read_json((f / "inputs/inputs.json").string(), inp, e) && inp.is_object())
      for(auto it = inp.begin(); it != inp.end(); ++it) out.insert(upper(it.key()));
    return {s, out};
  }
  return {"", {}};
}

// fast_gainers.new_gainers: biggest move first (ties by ticker), the top N, then the ones up >= min_move that are new
inline std::vector<json> new_gainers(const std::vector<json> &rows, const std::set<std::string> &analyzed,
                                     const std::set<std::string> &woken, int top, double min_move) {
  std::vector<json> ranked;
  for(auto &r : rows) if(truthy(get(r, "Ticker")) && get(r, "Change").is_number()) ranked.push_back(r);
  std::stable_sort(ranked.begin(), ranked.end(), [](const json &a, const json &b) {
    double ca = a["Change"].get<double>(), cb = b["Change"].get<double>();
    if(ca != cb) return ca > cb;
    return ticker_text(a["Ticker"]) < ticker_text(b["Ticker"]);
  });
  if((int)ranked.size() > std::max(0, top)) ranked.resize((size_t)std::max(0, top));
  std::vector<json> out;
  for(auto &r : ranked) {
    std::string t = upper(ticker_text(r["Ticker"]));
    if(r["Change"].get<double>() >= min_move && !analyzed.count(t) && !woken.count(t)) out.push_back(r);
  }
  return out;
}

struct FastGainersPass {
  std::string driver_dir;   // the full runs' folders (newest = the last full run)
  std::string out;          // state.json / wake.json
  int64_t now_utc = 0;      // the pass time
  int top = 40;
  double min_move = 0.10;
  std::function<void(const std::string &level, const std::string &line)> log = [](const std::string &, const std::string &) {};
};

// One pass. Returns the state written; ok false (state.json says why) when the scan failed.
inline json fast_gainers_pass(const FastGainersPass &p, GainersScan &scan, bool &ok) {
  auto t0 = std::chrono::steady_clock::now();
  auto took = [&]() {
    double s = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    return pyround(s, 2);
  };
  std::string local = et_local(p.now_utc);
  std::string phase = session_phase(local.substr(0, 10) + "T" + local.substr(11));
  std::string key = local.substr(0, 10) + " " + phase;
  std::string at = utc_iso(p.now_utc);
  json state;
  std::string e;
  if(!read_json(p.out + "/state.json", state, e) || !state.is_object()) state = json::object();
  json woken_all = json::object();
  if(state.contains("woken") && state["woken"].is_object())
    for(auto it = state["woken"].begin(); it != state["woken"].end(); ++it)
      if(it.key().substr(0, 10) == key.substr(0, 10)) woken_all[it.key()] = it.value();
  std::set<std::string> woken;
  if(woken_all.contains(key) && woken_all[key].is_array()) for(auto &x : woken_all[key]) woken.insert(ticker_text(x));
  auto lr = last_driver_run(p.driver_dir);
  ScanAnswer sa = scan.scan();
  std::string error = sa.none ? "no scan answer" : sa.error;
  if(!error.empty()) {
    p.log("ERROR", "fast gainers (" + phase + "): the gainers scan failed: " + error);
    json failed = json::object();
    for(auto it = state.begin(); it != state.end(); ++it) if(it.key() != "woken") failed[it.key()] = it.value();
    failed["at"] = at; failed["local"] = local; failed["phase"] = phase; failed["ok"] = false;
    failed["error"] = error.substr(0, 300); failed["seconds"] = took(); failed["woken"] = woken_all;
    write_file(p.out + "/state.json", py_dumps(failed, 1));
    ok = false;
    return failed;
  }
  auto fresh = new_gainers(sa.rows, lr.second, woken, p.top, p.min_move);
  json names = json::array();
  for(auto &r : fresh) names.push_back(upper(ticker_text(r["Ticker"])));
  json doc = json::object();
  doc["at"] = at; doc["local"] = local; doc["phase"] = phase; doc["last_run"] = lr.first;
  doc["scanned_rows"] = (int64_t)sa.rows.size(); doc["top"] = p.top; doc["min_move"] = p.min_move; doc["new"] = names;
  doc["seconds"] = took(); doc["ok"] = true; doc["error"] = ""; doc["last_ok"] = at;
  if(!names.empty()) {
    std::set<std::string> all = woken;
    for(auto &n : names) all.insert(n.get<std::string>());
    woken_all[key] = json(std::vector<std::string>(all.begin(), all.end()));
    json wake = doc, rows = json::array();
    for(auto &r : fresh)
      rows.push_back({{"Ticker", r["Ticker"]}, {"Change", r["Change"]}, {"Price", get(r, "Price")},
                      {"Dollar_Volume", get(r, "Dollar_Volume")}});
    wake["rows"] = rows;
    write_file(p.out + "/wake.json", py_dumps(wake, 1));
    p.log("INFO", "fast gainers (" + phase + "): " + std::to_string(names.size()) + " new gainer(s) since run " +
                  (lr.first.empty() ? "-" : lr.first) + ", waking a full run");
  } else {
    p.log("INFO", "fast gainers (" + phase + "): no new gainer since run " + (lr.first.empty() ? "-" : lr.first));
  }
  json st = doc;
  st["woken"] = woken_all;
  write_file(p.out + "/state.json", py_dumps(st, 1));
  ok = true;
  return st;
}

}  // namespace osa::sip

#endif
