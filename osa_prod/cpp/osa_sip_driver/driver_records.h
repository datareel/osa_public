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
// driver_records.h: the SIP run's settings record in C++ (the run
// script's options over the generated defaults) and the records a real
// run adds to it before it reads any market data (pipeline.run):
//
//   model_params      model_params.read (the core's params.json, the
//                     same validation; a bad file = None + the error)
//   etf_effective     etf_policy.read_record (+ etf_overrides)
//   employees_effective    employees.read_record (+ restrict)
//   crowdfunding_effective crowdfunding.read_record (+ restrict)
//   premium_effective premium_policy.read_record
//   market_regime     market_regime.for_run (osa_market_regime for-run)
//
// The Python modules stay the development versions and the reference
// (their osa_public check, test_sip_driver_cpp.py, went with driver_cpp; the settings defaults are checked by
// automate/tests/run_osa_sip_settings_parity.sh).
// ----------------------------------------------------------- //
#ifndef OSA_SIP_DRIVER_RECORDS_H
#define OSA_SIP_DRIVER_RECORDS_H

#include <dirent.h>
#include <sys/stat.h>

#include <cfenv>
#include <chrono>
#include <cmath>
#include <ctime>
#include <fstream>
#include <map>
#include <regex>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"
#include "pickle_lite.h"
#include "sip_settings_defaults.h"

namespace sipdriver {

using ojson = nlohmann::ordered_json;

inline std::string slurp_file(const std::string &path, bool &ok) {
  std::ifstream f(path, std::ios::binary);
  ok = (bool)f;
  if(!ok) return "";
  std::stringstream ss;
  ss << f.rdbuf();
  return ss.str();
}

inline bool file_exists(const std::string &p) { struct stat st; return !p.empty() && stat(p.c_str(), &st) == 0; }
inline bool is_dir(const std::string &p) { struct stat st; return stat(p.c_str(), &st) == 0 && S_ISDIR(st.st_mode); }

inline ojson literal_json(const char *text) { return ojson::parse(text); }

inline std::string upper(std::string s) { for(auto &c : s) c = (char)std::toupper((unsigned char)c); return s; }
inline std::string pstrip(const std::string &s) {          // str.strip() (ASCII whitespace)
  size_t a = s.find_first_not_of(" \t\r\n\f\v"), b = s.find_last_not_of(" \t\r\n\f\v");
  return a == std::string::npos ? "" : s.substr(a, b - a + 1);
}

// Python's round(x, nd) for the 3-decimal seconds / hours fields (round half to even on the decimal string)
inline double py_round(double x, int nd) {
  if(!std::isfinite(x)) return x;
  char buf[64];
  snprintf(buf, sizeof(buf), "%.*f", nd, x);      // glibc rounds the exact binary value half to even: CPython's rule
  return std::strtod(buf, nullptr);
}

// ---- the run's clock (naive US Eastern, TZ set by main) ----
struct RunNow {
  double epoch = 0;                    // seconds since 1970 (UTC)
  int y = 0, mo = 0, d = 0, h = 0, mi = 0, s = 0, us = 0;
  std::string iso() const {            // datetime.isoformat(): microseconds only when not 0
    char b[48];
    if(us) snprintf(b, sizeof(b), "%04d-%02d-%02dT%02d:%02d:%02d.%06d", y, mo, d, h, mi, s, us);
    else snprintf(b, sizeof(b), "%04d-%02d-%02dT%02d:%02d:%02d", y, mo, d, h, mi, s);
    return b;
  }
  std::string iso_seconds() const {    // isoformat(timespec='seconds')
    char b[32];
    snprintf(b, sizeof(b), "%04d-%02d-%02dT%02d:%02d:%02d", y, mo, d, h, mi, s);
    return b;
  }
  std::string stamp() const {          // FILE_STAMP_FORMAT %Y%m%d_%H%M%S
    char b[24];
    snprintf(b, sizeof(b), "%04d%02d%02d_%02d%02d%02d", y, mo, d, h, mi, s);
    return b;
  }
  std::string day() const { return iso().substr(0, 10); }
  std::string generated() const {      // TIMESTAMP_FORMAT %Y-%m-%d %H:%M:%S
    char b[24];
    snprintf(b, sizeof(b), "%04d-%02d-%02d %02d:%02d:%02d", y, mo, d, h, mi, s);
    return b;
  }
};

inline RunNow now_from_epoch(double t) {
  RunNow n;
  n.epoch = t;
  time_t whole = (time_t)std::floor(t);
  n.us = (int)std::llround((t - (double)whole) * 1e6);
  if(n.us >= 1000000) { whole += 1; n.us -= 1000000; }
  struct tm l;
  localtime_r(&whole, &l);
  n.y = l.tm_year + 1900; n.mo = l.tm_mon + 1; n.d = l.tm_mday; n.h = l.tm_hour; n.mi = l.tm_min; n.s = l.tm_sec;
  return n;
}

// datetime.fromisoformat of a naive local time (--now-for-tests); false when unreadable
inline bool now_from_iso(const std::string &t, RunNow &n) {
  int y, mo, d, h = 0, mi = 0, s = 0;
  char frac[16] = {0};
  int got = sscanf(t.c_str(), "%4d-%2d-%2dT%2d:%2d:%2d.%9[0-9]", &y, &mo, &d, &h, &mi, &s, frac);
  if(got < 3) return false;
  struct tm l = {};
  l.tm_year = y - 1900; l.tm_mon = mo - 1; l.tm_mday = d; l.tm_hour = h; l.tm_min = mi; l.tm_sec = s; l.tm_isdst = -1;
  time_t e = mktime(&l);
  int us = 0;
  if(got == 7) { std::string f = frac; f.resize(6, '0'); us = std::atoi(f.c_str()); }
  n = now_from_epoch((double)e);
  n.us = us;
  n.epoch = (double)e + us / 1e6;
  return true;
}

// ---- the settings record: the defaults (generated) with the run's options over them ----
struct Options {
  ojson settings;                      // config.settings_record order, no secrets
  std::vector<std::string> tickers;    // the positional tickers + --tickers-file
  std::string data_dir, now_for_tests, finviz_auth, log_level = "INFO", core;
  std::string error;                   // a usage error (exit 64)
};

inline ojson settings_defaults(const std::string &repo) {
  ojson d = literal_json(osa_sip_driver::SETTINGS_DEFAULTS_JSON);
  for(const char *k : {"finviz_script", "finvizelite_script"}) {
    if(!d.contains(k) || !d[k].is_string()) continue;
    std::string v = d[k].get<std::string>();
    size_t p = v.find("{REPO}");
    if(p != std::string::npos) v.replace(p, 6, repo);
    d[k] = v;
  }
  return d;
}

inline bool parse_int_text(const std::string &v, long long &out) {
  std::string s = pstrip(v);
  if(s.empty()) return false;
  std::string t;
  for(char c : s) if(c != '_') t += c;            // int('1_000') is fine in Python
  char *end = nullptr;
  errno = 0;
  out = std::strtoll(t.c_str(), &end, 10);
  return errno == 0 && end && *end == '\0';
}

inline bool parse_float_text(const std::string &v, double &out) {
  std::string s = pstrip(v);
  if(s.empty()) return false;
  char *end = nullptr;
  out = std::strtod(s.c_str(), &end);
  return end && *end == '\0';
}

// cli._names: 'a, b,,c' -> ['a', 'b', 'c']
inline ojson names_list(const std::string &v) {
  ojson out = ojson::array();
  std::stringstream ss(v);
  std::string part;
  while(std::getline(ss, part, ',')) { part = pstrip(part); if(!part.empty()) out.push_back(part); }
  return out;
}

inline Options parse_options(const std::vector<std::string> &argv, const std::string &repo) {
  Options o;
  o.settings = settings_defaults(repo);
  ojson flags = literal_json(osa_sip_driver::SETTINGS_FLAGS_JSON);
  std::map<std::string, ojson> by_opt;
  for(auto &f : flags) by_opt[f["opt"].get<std::string>()] = f;
  std::vector<std::string> files;
  for(size_t i = 0; i < argv.size(); i++) {
    std::string a = argv[i], val;
    bool has_val = false;
    size_t eq = a.find('=');
    if(a.rfind("--", 0) == 0 && eq != std::string::npos) { val = a.substr(eq + 1); a = a.substr(0, eq); has_val = true; }
    auto take = [&](std::string &dst) -> bool {
      if(has_val) { dst = val; return true; }
      if(i + 1 >= argv.size()) { o.error = a + ": expected one argument"; return false; }
      dst = argv[++i];
      return true;
    };
    if(a == "--data-dir") { if(!take(o.data_dir)) return o; continue; }
    if(a == "--now-for-tests") { if(!take(o.now_for_tests)) return o; continue; }
    // a token in argv shows in ps and /proc/<pid>/cmdline: FINVIZ_AUTH_TOKEN only (security review S5)
    if(a == "--finviz-auth") { o.error = "--finviz-auth: not taken on the command line (it shows in ps): set FINVIZ_AUTH_TOKEN (osa_keys.sh finviz)"; return o; }
    if(a == "--log-level") { if(!take(o.log_level)) return o; continue; }
    if(a == "--core") { if(!take(o.core)) return o; continue; }
    if(a == "-f" || a == "--tickers-file") { std::string f; if(!take(f)) return o; files.push_back(f); continue; }
    auto it = by_opt.find(a);
    if(it == by_opt.end()) {
      if(a.rfind("-", 0) == 0) { o.error = "unrecognized arguments: " + a; return o; }
      o.tickers.push_back(a);
      continue;
    }
    const ojson &f = it->second;
    std::string field = f["field"].get<std::string>();
    if(!f["takes"].get<bool>()) { o.settings[field] = f["value"]; continue; }
    std::string v;
    if(!take(v)) return o;
    if(f.contains("choices")) {
      bool ok = false;
      for(auto &c : f["choices"]) if(c.get<std::string>() == v) ok = true;
      if(!ok) { o.error = a + ": invalid choice: '" + v + "'"; return o; }
    }
    std::string type = f["type"].get<std::string>();
    if(f.value("split", false)) o.settings[field] = names_list(v);
    else if(type == "int") {
      long long n;
      if(!parse_int_text(v, n)) { o.error = a + ": invalid int value: '" + v + "'"; return o; }
      if(f.value("min1", false)) n = std::max(1LL, n);
      o.settings[field] = n;
    } else if(type == "float") {
      double x;
      if(!parse_float_text(v, x)) { o.error = a + ": invalid float value: '" + v + "'"; return o; }
      o.settings[field] = x;
    } else o.settings[field] = v;
  }
  // cli.read_tickers: the positional tickers then each file's (one or more per line, '#' comments), upper case,
  // without repeats
  std::vector<std::string> all;
  for(auto &t : o.tickers) all.push_back(t);
  for(auto &f : files) {
    bool ok;
    std::string text = slurp_file(f, ok);
    if(!ok) { o.error = "cannot read " + f; return o; }
    std::stringstream ss(text);
    std::string line;
    while(std::getline(ss, line)) {
      size_t h = line.find('#');
      if(h != std::string::npos) line = line.substr(0, h);
      std::string w;
      std::stringstream ls(line);
      while(ls >> w) {
        std::stringstream cs(w);
        std::string part;
        while(std::getline(cs, part, ',')) if(!pstrip(part).empty()) all.push_back(pstrip(part));
      }
    }
  }
  std::vector<std::string> uniq;
  std::set<std::string> seen;
  for(auto &t : all) { std::string u = upper(t); if(seen.insert(u).second) uniq.push_back(u); }
  o.tickers = uniq;
  // cli.main's checks
  auto num = [&](const char *k) { return o.settings[k].get<double>(); };
  if(std::min({num("finviz_sleep"), num("finviz_retries"), num("finviz_retry_wait")}) < 0 || num("finviz_timeout") <= 0)
    o.error = "the --finviz-* times and retries cannot be negative";
  else if(num("daytrade_top") < 1 || num("daytrade_candidates") < 0 || num("daytrade_lookback") < 20)
    o.error = "--daytrade-top must be 1 or more, --daytrade-lookback 20 or more";
  else if(num("request_delay") < 0 || num("candidates") < 0 || num("top") < 1)
    o.error = "--request-delay and --candidates cannot be negative, --top must be 1 or more";
  else {
    static const std::set<std::string> TABLES = {"overview", "technical", "performance", "ownership", "valuation", "financial"};
    for(auto &t : o.settings["finviz_tables"]) if(!TABLES.count(t.get<std::string>())) {
      o.error = "unknown Finviz table: " + t.get<std::string>();
      break;
    }
  }
  if(o.error.empty() && o.settings["source"] == "none" && o.tickers.empty())
    o.error = "--source none needs ticker symbols or --tickers-file";
  return o;
}

// ---- model_params.read / load / load_sip ----
inline bool is_num(const ojson &v) { return v.is_number(); }     // nlohmann: a bool is not a number
inline ojson py_whole(const ojson &v) {                          // _whole: 30.0 -> 30
  if(v.is_number_float()) {
    double x = v.get<double>();
    if(std::isfinite(x) && x == std::floor(x) && std::fabs(x) < 9e18) return (long long)x;
  }
  return v;
}
inline bool steps_ok(const ojson &v) {
  if(!v.is_array() || v.empty()) return false;
  for(auto &p : v) {
    if(!p.is_array() || p.size() != 2) return false;
    for(auto &x : p) if(!is_num(x)) return false;
  }
  return true;
}
inline bool steps_desc(const ojson &v) {
  for(size_t i = 1; i < v.size(); i++) if(v[i][0].get<double>() > v[i - 1][0].get<double>()) return false;
  return true;
}
inline bool has(const ojson &arr, const std::string &k) {
  for(auto &x : arr) if(x.is_string() && x.get<std::string>() == k) return true;
  return false;
}
inline std::string py_int_text(double v) { char b[32]; snprintf(b, sizeof(b), "%lld", (long long)v); return b; }

inline ojson load_sip(const ojson &doc_in, const ojson &tables, const ojson &defaults) {
  ojson doc = doc_in.is_null() ? ojson::object() : doc_in;
  if(!doc.is_object()) throw std::invalid_argument("\"sip\" must be an object");
  ojson out = defaults;
  static const std::regex TICKER(R"(^[A-Z][A-Z0-9.\-]{0,9}$)");
  static const std::regex HHMM(R"(^(|([01]\d|2[0-3]):[0-5]\d)$)");
  for(auto it = doc.begin(); it != doc.end(); ++it) {
    const std::string k = it.key();
    const ojson &v = it.value();
    if(!defaults.contains(k)) continue;
    const ojson &d = defaults[k];
    if(has(tables["sip_steps"], k)) {
      if(!steps_ok(v)) throw std::invalid_argument("sip." + k + " must be a list of [threshold, points]");
      if(!steps_desc(v)) throw std::invalid_argument("sip." + k + ": thresholds must go from high to low");
      out[k] = v;
    } else if(k == "dt_price_bands") {
      if(!v.is_array()) throw std::invalid_argument("sip.dt_price_bands must be a list of [low, high, points]");
      for(auto &b : v) if(!b.is_array() || b.size() != 3) throw std::invalid_argument("sip.dt_price_bands must be a list of [low, high, points]");
      ojson bands = ojson::array();
      for(auto &b : v) {
        if(!is_num(b[2])) throw std::invalid_argument("could not convert to float");
        bands.push_back(ojson::array({b[0], b[1], b[2].get<double>()}));
      }
      out[k] = bands;
    } else if(has(tables["sip_ticker_lists"], k)) {
      bool ok = v.is_array();
      if(ok) for(auto &t : v) if(!t.is_string() || !std::regex_match(upper(pstrip(t.get<std::string>())), TICKER)) ok = false;
      if(!ok) throw std::invalid_argument("sip." + k + " must be a list of ticker strings");
      ojson l = ojson::array();
      std::set<std::string> seen;
      for(auto &t : v) { std::string u = upper(pstrip(t.get<std::string>())); if(seen.insert(u).second) l.push_back(u); }
      out[k] = l;
    } else if(k == "price_tier_exempt") {
      if(!v.is_string()) throw std::invalid_argument("sip.price_tier_exempt must be a comma list of gainer, news, etf, pick");
      std::vector<std::string> kinds;
      std::stringstream ss(v.get<std::string>());
      std::string x;
      while(std::getline(ss, x, ',')) {
        x = pstrip(x);
        if(x.empty()) continue;
        if(x != "gainer" && x != "news" && x != "etf" && x != "pick")
          throw std::invalid_argument("sip.price_tier_exempt must be a comma list of gainer, news, etf, pick");
        if(std::find(kinds.begin(), kinds.end(), x) == kinds.end()) kinds.push_back(x);
      }
      std::string j;
      for(size_t i = 0; i < kinds.size(); i++) j += (i ? "," : "") + kinds[i];
      out[k] = j;
    } else if(k == "premium_start") {
      if(!v.is_string() || !std::regex_match(pstrip(v.get<std::string>()), HHMM))
        throw std::invalid_argument("sip.premium_start must be HH:MM (US Eastern) or empty");
      out[k] = pstrip(v.get<std::string>());
    } else if(tables["sip_choices"].contains(k)) {
      bool ok = false;
      for(auto &c : tables["sip_choices"][k]) if(c == v) ok = true;
      if(!ok) throw std::invalid_argument("sip." + k + " must be one of the choices");
      out[k] = v;
    } else if(has(tables["sip_bools"], k)) {
      if(!v.is_boolean()) throw std::invalid_argument("sip." + k + " must be true or false");
      out[k] = v;
    } else if(tables["sip_counts"].contains(k)) {
      double lo = tables["sip_counts"][k][0].get<double>(), hi = tables["sip_counts"][k][1].get<double>();
      if(!is_num(v) || v.get<double>() != std::floor(v.get<double>()) || v.get<double>() < lo || v.get<double>() > hi)
        throw std::invalid_argument("sip." + k + " must be a whole number " + py_int_text(lo) + "-" + py_int_text(hi));
      out[k] = (long long)v.get<double>();
    } else if(has(tables["sip_whole"], k)) {
      if(!is_num(v) || v.get<double>() != std::floor(v.get<double>()) || v.get<double>() < 1 || v.get<double>() > 400)
        throw std::invalid_argument("sip." + k + " must be a whole number 1-400");
      out[k] = (long long)v.get<double>();
    } else if(k == "sl_targets") {
      if(!v.is_array() || v.size() != 4) throw std::invalid_argument("sip.sl_targets must be 4 numbers");
      out[k] = v;
    } else {
      if(!is_num(v) || v.get<double>() < -1e12 || v.get<double>() > 1e12) throw std::invalid_argument("sip." + k + " must be a number");
      out[k] = d.is_number_float() ? ojson(v.get<double>()) : py_whole(v);
    }
  }
  return out;
}

inline ojson load_params(const ojson &doc) {
  if(!doc.is_object()) throw std::invalid_argument("the params file is not a JSON object");
  static const ojson DEFAULTS = literal_json(osa_sip_driver::MODEL_DEFAULTS_JSON);
  static const ojson TABLES = literal_json(osa_sip_driver::MODEL_TABLES_JSON);
  ojson out = DEFAULTS;
  out["sip"] = load_sip(doc.contains("sip") ? doc["sip"] : ojson(nullptr), TABLES, DEFAULTS["sip"]);
  for(auto &kj : TABLES["steps"]) {
    std::string k = kj.get<std::string>();
    if(!doc.contains(k)) continue;
    const ojson &v = doc[k];
    if(!steps_ok(v)) throw std::invalid_argument(k + " must be a list of [threshold, points]");
    if(!steps_desc(v)) throw std::invalid_argument(k + ": thresholds must go from high to low");
    ojson l = ojson::array();
    for(auto &p : v) l.push_back(ojson::array({p[0], py_whole(p[1])}));
    out[k] = l;
  }
  for(auto it = TABLES["ranges"].begin(); it != TABLES["ranges"].end(); ++it) {
    const std::string k = it.key();
    if(!doc.contains(k)) continue;
    const ojson &v = doc[k];
    if(!is_num(v)) throw std::invalid_argument(k + " must be a number");
    double x = v.get<double>();
    if(x < it.value()[0].get<double>() || x > it.value()[1].get<double>()) throw std::invalid_argument(k + " out of range");
    if(k == "direction_votes" && x != std::floor(x)) throw std::invalid_argument(k + " must be a whole number");
    out[k] = k == "direction_votes" ? ojson((long long)x) : py_whole(v);
  }
  return out;
}

struct ModelParams { std::string file, error; ojson version = 0, params; std::vector<std::string> unknown; };

inline std::string params_file(const std::string &var) {
  auto env = [](const char *k) { const char *v = getenv(k); return v ? std::string(v) : std::string(); };
  std::string core = pstrip(!env("OSA_SIP_ENGINE_CORE").empty() ? env("OSA_SIP_ENGINE_CORE")
                            : !env("OSA_CORE").empty() ? env("OSA_CORE") : "main");
  if(core.empty()) core = "main";
  return var + "/osa_core_engine/" + core + "/params.json";
}

inline ModelParams read_model_params(const std::string &path) {
  ModelParams r;
  r.file = path;
  r.params = load_params(ojson::object());
  bool ok;
  std::string text = slurp_file(path, ok);
  if(!ok) {
    if(file_exists(path)) r.error = "unreadable: cannot read " + path;
    return r;
  }
  ojson doc;
  try { doc = ojson::parse(text); }
  catch(const std::exception &e) { r.error = std::string("unreadable: ") + e.what(); return r; }
  try {
    r.params = load_params(doc);
    r.version = doc.is_object() && doc.contains("version") ? doc["version"] : ojson(0);
    static const ojson TABLES = literal_json(osa_sip_driver::MODEL_TABLES_JSON);
    static const ojson DEFAULTS = literal_json(osa_sip_driver::MODEL_DEFAULTS_JSON);
    for(auto it = doc.begin(); it != doc.end(); ++it)
      if(!DEFAULTS.contains(it.key()) && !has(TABLES["settings_keys"], it.key()) && !has(TABLES["meta_keys"], it.key()))
        r.unknown.push_back(it.key());
  } catch(const std::exception &e) {
    r.error = e.what();
    r.params = load_params(ojson::object());
  }
  return r;
}

// model_params.sip_of: the run's sip block (the defaults when the run has no params)
inline ojson sip_of(const ojson &settings) {
  if(settings.contains("model_params") && settings["model_params"].is_object() && settings["model_params"].contains("sip") &&
     settings["model_params"]["sip"].is_object() && !settings["model_params"]["sip"].empty())
    return settings["model_params"]["sip"];
  static const ojson DEFAULTS = literal_json(osa_sip_driver::MODEL_DEFAULTS_JSON);
  return DEFAULTS["sip"];
}

// ---- etf_policy / premium_policy read_record ----
inline ojson effective_record(const std::string &path, const RunNow &now) {
  ojson rec = ojson::object();
  rec["file"] = path; rec["generated"] = ""; rec["age_hours"] = nullptr; rec["selected"] = ojson::array(); rec["error"] = "";
  bool ok;
  std::string text = slurp_file(path, ok);
  if(!ok) {
    rec["error"] = file_exists(path) ? std::string("unreadable: cannot read ") + path : std::string("missing");
    return rec;
  }
  ojson doc;
  try { doc = ojson::parse(text); }
  catch(const std::exception &e) { rec["error"] = std::string("unreadable: ") + e.what(); return rec; }
  if(!doc.is_object() || !doc.contains("selected") || !doc["selected"].is_array()) { rec["error"] = "bad file"; return rec; }
  // _f(generated_epoch): a number (or numeric text), else None
  double ep = 0;
  bool have = false;
  if(doc.contains("generated_epoch")) {
    const ojson &g = doc["generated_epoch"];
    if(g.is_number()) { ep = g.get<double>(); have = std::isfinite(ep); }
    else if(g.is_string()) have = parse_float_text(g.get<std::string>(), ep) && std::isfinite(ep);
  }
  if(!have) { rec["error"] = "bad file"; return rec; }
  ojson sel = ojson::array();
  for(auto &t : doc["selected"]) if(t.is_string() && !pstrip(t.get<std::string>()).empty()) sel.push_back(upper(pstrip(t.get<std::string>())));
  rec["selected"] = sel;
  rec["generated"] = doc.contains("generated") ? (doc["generated"].is_string() ? doc["generated"].get<std::string>() : doc["generated"].dump()) : "";
  rec["age_hours"] = py_round((now.epoch - ep) / 3600.0, 3);
  return rec;
}

inline bool effective_fresh(const ojson &rec, double max_age) {
  return rec.is_object() && !rec.empty() && !(rec.contains("error") && rec["error"].is_string() && !rec["error"].get<std::string>().empty()) &&
         rec.contains("age_hours") && rec["age_hours"].is_number() && rec["age_hours"].get<double>() <= max_age;
}

// etf_policy.allowed / premium_policy.run_added: the file's list while fresh + the allowlist - the denylist
inline std::vector<std::string> fresh_list(const ojson &rec, double max_age, const ojson &allow, const ojson &deny) {
  std::vector<std::string> out;
  std::vector<std::string> src;
  if(effective_fresh(rec, max_age)) for(auto &t : rec["selected"]) if(t.is_string()) src.push_back(t.get<std::string>());
  for(auto &t : allow) if(t.is_string()) src.push_back(t.get<std::string>());
  for(auto &t : src) if(std::find(out.begin(), out.end(), t) == out.end() && !has(deny, t)) out.push_back(t);
  return out;
}

// etf_class.load_overrides: {TICKER: {leverage, inverse, note}}; {} when missing or bad
inline ojson load_overrides(const std::string &path) {
  ojson out = ojson::object();
  bool ok;
  std::string text = slurp_file(path, ok);
  if(!ok) return out;
  ojson doc;
  try { doc = ojson::parse(text); } catch(...) { return out; }
  if(!doc.is_object()) return out;
  for(auto it = doc.begin(); it != doc.end(); ++it) {
    if(it.key().rfind("_", 0) == 0 || !it.value().is_object()) continue;
    const ojson &v = it.value();
    if(!v.contains("leverage") || !is_num(v["leverage"]) || v["leverage"].get<double>() < 0) continue;
    ojson e = ojson::object();
    e["leverage"] = std::fabs(v["leverage"].get<double>());
    bool inv = false;
    if(v.contains("inverse")) {
      const ojson &i = v["inverse"];
      inv = i.is_boolean() ? i.get<bool>() : i.is_number() ? i.get<double>() != 0 : i.is_string() ? !i.get<std::string>().empty()
          : i.is_array() || i.is_object() ? !i.empty() : false;
    }
    e["inverse"] = inv;
    e["note"] = v.contains("note") ? (v["note"].is_string() ? v["note"].get<std::string>() : v["note"].dump()) : "";
    out[upper(pstrip(it.key()))] = e;
  }
  return out;
}

// ---- employees.read_record ----
// employees.count: a positive whole count, else none
inline bool employee_count(const ojson &v, long long &n) {
  if(v.is_null() || v.is_boolean()) return false;
  double f;
  if(v.is_number()) f = v.get<double>();
  else if(v.is_string()) {
    std::string s;
    for(char c : v.get<std::string>()) if(c != ',') s += c;
    if(!parse_float_text(s, f)) {
      std::string t = upper(pstrip(s));
      if(t == "NAN" || t == "+NAN" || t == "-NAN") return false;
      if(t == "INF" || t == "INFINITY" || t == "+INF" || t == "+INFINITY") return false;
      return false;
    }
  } else return false;
  if(!std::isfinite(f) || f <= 0) return false;
  int prev = fegetround();
  fesetround(FE_TONEAREST);
  n = (long long)std::nearbyint(f);                  // round(): half to even
  fesetround(prev);
  return true;
}

inline std::string ts_date(double ts) {               // datetime.fromtimestamp(ts).date().isoformat()
  if(!std::isfinite(ts)) return "";
  time_t t = (time_t)std::floor(ts);
  struct tm l;
  if(!localtime_r(&t, &l)) return "";
  char b[16];
  snprintf(b, sizeof(b), "%04d-%02d-%02d", l.tm_year + 1900, l.tm_mon + 1, l.tm_mday);
  return b;
}

struct EmpEntry { long long n = 0; std::string source, as_of; double ts = 0; };

inline bool float_of(const ojson &v, double &out) {    // float(v) of a JSON value; false on TypeError / ValueError
  if(v.is_number()) { out = v.get<double>(); return true; }
  if(v.is_boolean()) { out = v.get<bool>() ? 1 : 0; return true; }
  if(v.is_string()) return parse_float_text(v.get<std::string>(), out);
  return false;
}

inline std::map<std::string, EmpEntry> facts_entries(const std::string &data) {
  std::map<std::string, EmpEntry> out;
  bool ok;
  std::string text = slurp_file(data + "/news/facts/facts.json", ok);
  if(!ok) return out;
  ojson doc;
  try { doc = ojson::parse(text); } catch(...) { return out; }
  if(!doc.is_object() || !doc.contains("symbols") || !doc["symbols"].is_object()) return out;
  for(auto it = doc["symbols"].begin(); it != doc["symbols"].end(); ++it) {
    const ojson &rec = it.value();
    if(!rec.is_object()) continue;
    long long n;
    if(!employee_count(rec.contains("employees") ? rec["employees"] : ojson(nullptr), n)) continue;
    auto truthy = [](const ojson &x) {
      return !(x.is_null() || (x.is_boolean() && !x.get<bool>()) || (x.is_number() && x.get<double>() == 0) ||
               (x.is_string() && x.get<std::string>().empty()) || ((x.is_array() || x.is_object()) && x.empty()));
    };
    ojson tsv = rec.contains("employees_as_of") && truthy(rec["employees_as_of"]) ? rec["employees_as_of"]
              : rec.contains("_as_of") && truthy(rec["_as_of"]) ? rec["_as_of"] : ojson(0);
    double ts;
    if(!float_of(tsv, ts)) continue;
    ojson srcv = rec.contains("employees_from") && truthy(rec["employees_from"]) ? rec["employees_from"]
               : rec.contains("_from") && truthy(rec["_from"]) ? rec["_from"] : ojson("yahoo");
    std::string src = srcv.is_string() ? srcv.get<std::string>() : srcv.dump();
    out[upper(it.key())] = {n, "facts_" + src, ts_date(ts), ts};
  }
  return out;
}

inline std::map<std::string, EmpEntry> info_cache_entries(const std::string &data) {
  std::map<std::string, EmpEntry> out;
  for(const std::string &d : {data + "/var/osa_sip/cache/info", data + "/proc/osa_sip/cache/info"}) {
    if(!is_dir(d)) continue;
    DIR *dir = opendir(d.c_str());
    if(!dir) continue;
    std::vector<std::string> names;
    while(struct dirent *e = readdir(dir)) {
      std::string n = e->d_name;
      if(n.size() > 4 && n.compare(n.size() - 4, 4, ".pkl") == 0) names.push_back(n);
    }
    closedir(dir);
    for(auto &n : names) {
      bool ok;
      std::string bytes = slurp_file(d + "/" + n, ok);
      if(!ok) continue;
      ojson doc;
      std::string err;
      if(!sipinputs::read_pickle(bytes, doc, err) || !doc.is_object()) continue;
      ojson value = doc.contains("value") && !doc["value"].is_null() ? doc["value"] : ojson::object();
      double ts = 0;
      if(doc.contains("fetched") && !doc["fetched"].is_null() && !float_of(doc["fetched"], ts)) continue;
      long long cnt;
      if(!value.is_object() || !employee_count(value.contains("fullTimeEmployees") ? value["fullTimeEmployees"] : ojson(nullptr), cnt))
        continue;
      std::string sym = doc.contains("symbol") && doc["symbol"].is_string() && !doc["symbol"].get<std::string>().empty()
                        ? doc["symbol"].get<std::string>() : n.substr(0, n.size() - 4);
      sym = upper(sym);
      auto it = out.find(sym);
      if(it == out.end() || ts > it->second.ts) out[sym] = {cnt, "yahoo_info_cache", ts_date(ts), ts};
    }
  }
  return out;
}

inline ojson employees_record(const std::string &data, const RunNow &now, int &count) {
  auto t0 = std::chrono::steady_clock::now();
  std::map<std::string, EmpEntry> best;
  for(auto entries : {facts_entries(data), info_cache_entries(data)})
    for(auto &kv : entries) {
      auto it = best.find(kv.first);
      if(it == best.end() || kv.second.ts > it->second.ts) best[kv.first] = kv.second;
    }
  ojson syms = ojson::object();
  for(auto &kv : best) syms[kv.first] = ojson::array({kv.second.n, kv.second.source, kv.second.as_of});
  count = (int)best.size();
  ojson rec = ojson::object();
  rec["generated"] = now.iso_seconds();
  rec["symbols"] = syms;
  rec["seconds"] = py_round(std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count(), 3);
  return rec;
}

// ---- crowdfunding.read_record ----
inline ojson crowdfunding_record(const std::string &data, const RunNow &now, int &count) {
  auto t0 = std::chrono::steady_clock::now();
  bool ok;
  std::string text = slurp_file(data + "/news/facts/crowdfunding.json", ok);
  ojson doc;
  if(ok) { try { doc = ojson::parse(text); } catch(...) { doc = nullptr; } }
  if(!doc.is_object()) doc = ojson::object();
  ojson ciks = doc.contains("ciks") && doc["ciks"].is_object() ? doc["ciks"] : ojson::object();
  ojson tickers = doc.contains("tickers") && doc["tickers"].is_object() ? doc["tickers"] : ojson::object();
  auto text_of = [](const ojson &x) -> std::string {          // str(x or '')
    if(x.is_null() || (x.is_string() && x.get<std::string>().empty()) || (x.is_boolean() && !x.get<bool>()) ||
       (x.is_number() && x.get<double>() == 0)) return "";
    return x.is_string() ? x.get<std::string>() : x.dump();
  };
  std::map<std::string, ojson> rows;
  for(auto it = tickers.begin(); it != tickers.end(); ++it) {
    const ojson &key = it.value();
    std::string k = key.is_string() ? key.get<std::string>() : key.dump();
    if(!ciks.contains(k) || !ciks[k].is_object()) continue;
    const ojson &e = ciks[k];
    ojson flag = e.contains("crowdfunded") && e["crowdfunded"].is_boolean() ? e["crowdfunded"] : ojson(nullptr);
    std::string forms;
    if(e.contains("forms") && e["forms"].is_array()) {
      bool first = true;
      for(auto &f : e["forms"]) { forms += (first ? "" : ",") + (f.is_string() ? f.get<std::string>() : f.dump()); first = false; }
    }
    rows[upper(it.key())] = ojson::array({flag, forms, text_of(e.value("first", ojson(nullptr))), text_of(e.value("last", ojson(nullptr))),
                                          text_of(e.value("as_of", ojson(nullptr)))});
  }
  ojson syms = ojson::object();
  for(auto &kv : rows) syms[kv.first] = kv.second;
  count = (int)rows.size();
  ojson rec = ojson::object();
  rec["generated"] = now.iso_seconds();
  rec["cache_updated"] = text_of(doc.contains("updated") ? doc["updated"] : ojson(nullptr));
  rec["symbols"] = syms;
  rec["seconds"] = py_round(std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count(), 3);
  return rec;
}

// employees.restrict / crowdfunding.restrict: only the run's names (want = every name the run can analyze)
inline void restrict_record(ojson &rec, const std::vector<std::string> &names) {
  if(!rec.is_object() || !rec.contains("symbols") || !rec["symbols"].is_object()) return;
  std::set<std::string> want;
  for(auto &n : names) if(!n.empty()) want.insert(upper(n));
  ojson keep = ojson::object();
  for(auto it = rec["symbols"].begin(); it != rec["symbols"].end(); ++it) if(want.count(it.key())) keep[it.key()] = it.value();
  rec["symbols"] = keep;
  rec["restricted"] = (long long)want.size();
}

// market_regime.read_config()['sip_mode'] (a bad or missing file: the defaults, 'record')
inline std::string regime_sip_mode(const std::string &var) {
  bool ok;
  std::string text = slurp_file(var + "/market_regime/config.json", ok);
  if(!ok) return "record";
  ojson doc;
  try { doc = ojson::parse(text); } catch(...) { return "record"; }
  if(!doc.is_object() || !doc.contains("sip_mode")) return "record";
  const ojson &m = doc["sip_mode"];
  if(!m.is_string()) return "record";
  std::string s = m.get<std::string>();
  return s == "record" || s == "off" ? s : "record";
}

}  // namespace sipdriver

#endif
