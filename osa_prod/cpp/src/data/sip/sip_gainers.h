// SPDX-License-Identifier: GPL-3.0-or-later
// sip_gainers.h: screeners/sip/gainers/alpaca_gainers.json (OOA reads it: the AI trader's watch-list ideas) and its
// day history copy, from the gainers scan a run recorded (the run folder's screens_gainers/out/alpaca_scan.json, or
// screens/out/ when one screens call made both lists). the old OSA's driver writes the same document after its scan
// (cpp_fetch.write_scan_side_files): {"at" (UTC, the write time), "local" (the run's time), "phase", "scanned",
// "min_dollar_volume", "rows": [{Ticker, Company, Price, Change, Dollar_Volume, Spread_Pct, Exchange, Passed, ...}]},
// Python json.dumps bytes, a dot temp file and rename. The scan itself is market data (the market data port).
// write_losers (A445): screeners/sip/losers/alpaca_losers_<session>.json and its day history copy, the day's biggest
// decliners of the same scan, each with its toxicity score. Not ported: the bar cache the scan fills
// (var/osa_sip/cache/bars1m: the market data port).
#ifndef OSA_SIP_GAINERS_H
#define OSA_SIP_GAINERS_H

#include <ctime>
#include <set>

#include "sip_outputs.h"
#include "sip_py_json.h"

namespace osa::sip {

inline bool scan_failed(const json &scan) {
  if(!scan.is_object()) return true;
  auto it = scan.find("error");
  if(it == scan.end() || it->is_null()) return false;
  if(it->is_boolean()) return it->get<bool>();
  if(it->is_string()) return it->get<std::string>().find_first_not_of(" \t\r\n") != std::string::npos;
  return true;
}

inline std::string utc_iso(int64_t t) {
  time_t x = (time_t)t;
  struct tm g;
  gmtime_r(&x, &g);
  char b[40];
  strftime(b, sizeof(b), "%Y-%m-%dT%H:%M:%S+00:00", &g);
  return b;
}

// The gainers files from a recorded scan, under data_root. now_utc: the write time ("at"). Returns the files written
// (relative), empty when the scan failed or saw nothing (the old OSA then leaves the old file too).
inline std::vector<std::string> write_gainers(const std::string &data_root, const json &scan, const std::string &phase,
                                              const std::string &run_now_iso, const json &min_dollar_volume,
                                              int64_t now_utc) {
  std::vector<std::string> out;
  if(scan_failed(scan)) return out;
  bool seen = scan.contains("seen") && truthy(scan["seen"]);
  bool losers = scan.contains("losers") && truthy(scan["losers"]);
  if(!seen && !losers) return out;
  static const char *KEYS[] = {"Ticker", "Company", "Price", "Change", "Dollar_Volume", "Spread_Pct", "Exchange", "Passed"};
  json rows = json::array();
  if(seen && scan["seen"].is_array())
    for(auto &r : scan["seen"]) {
      if(!r.is_object()) continue;
      json o = json::object();
      std::set<std::string> ks;
      for(const char *k : KEYS) { ks.insert(k); if(r.contains(k)) o[k] = r[k]; }
      for(auto it = r.begin(); it != r.end(); ++it) if(!ks.count(it.key())) o[it.key()] = it.value();
      rows.push_back(o);
    }
  long long scanned = scan.contains("scanned") && scan["scanned"].is_number() ? (long long)scan["scanned"].get<double>() : 0;
  std::string session = phase == "closed" || phase.empty() ? "overnight" : phase;
  std::string local = run_now_iso.substr(0, 19);
  if(local.size() > 10) local[10] = ' ';
  json doc = json::object();
  doc["at"] = utc_iso(now_utc);
  doc["local"] = local;
  doc["phase"] = phase;
  doc["scanned"] = scanned;
  doc["min_dollar_volume"] = min_dollar_volume;
  doc["rows"] = rows;
  std::string rel = "screeners/sip/gainers/alpaca_gainers.json";
  if(write_file(data_root + "/" + rel, py_dumps(doc))) out.push_back(rel);
  json day = doc;
  day["session"] = session;
  day["side"] = "gainers";
  std::string hist = "screeners/sip/gainers/history/" + run_now_iso.substr(0, 10) + "/alpaca_gainers_" + session + ".json";
  if(write_file(data_root + "/" + hist, py_dumps(day))) out.push_back(hist);
  return out;
}

inline std::vector<std::string> write_losers(const std::string &data_root, const json &scan, const std::string &phase,
                                             const std::string &run_now_iso, const json &min_dollar_volume, int64_t now_utc) {
  std::vector<std::string> out;
  if(scan_failed(scan) || !scan.contains("losers") || !scan["losers"].is_array() || scan["losers"].empty()) return out;
  static const char *KEYS[] = {"Rank", "Ticker", "Company", "Price", "Change", "Reference_Close", "Volume", "Dollar_Volume",
                               "Spread_Pct", "Exchange", "Passed"};
  std::string session = phase == "closed" || phase.empty() ? "overnight" : phase;
  json rows = json::array();
  for(auto &r : scan["losers"]) {
    if(!r.is_object()) continue;
    json o = json::object();
    Row row;
    for(const char *k : KEYS) if(r.contains(k)) o[k] = r[k];
    for(auto it = r.begin(); it != r.end(); ++it) {
      if(!o.contains(it.key())) o[it.key()] = it.value();
      row[it.key()] = it.value();
    }
    o["Toxicity"] = tox_score(row, "").first;
    o["Session"] = session;
    rows.push_back(o);
  }
  json doc = json::object();
  std::string local = run_now_iso.substr(0, 19);
  if(local.size() > 10) local[10] = ' ';
  doc["at"] = utc_iso(now_utc);
  doc["local"] = local;
  doc["phase"] = phase;
  doc["session"] = session;
  doc["side"] = "losers";
  doc["scanned"] = scan.contains("scanned") && scan["scanned"].is_number() ? (long long)scan["scanned"].get<double>() : 0;
  doc["min_dollar_volume"] = min_dollar_volume;
  doc["rows"] = rows;
  std::string name = "alpaca_losers_" + session + ".json", text = py_dumps(doc);
  for(const std::string &rel : {"screeners/sip/losers/" + name, "screeners/sip/losers/history/" + run_now_iso.substr(0, 10) + "/" + name})
    if(write_file(data_root + "/" + rel, text)) out.push_back(rel);
  return out;
}

}  // namespace osa::sip

#endif
