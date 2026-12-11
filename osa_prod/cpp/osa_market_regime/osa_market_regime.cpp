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
// osa_market_regime: the shared market regime in C++ (the S&P 500 drawdown state), the production twin of
// python/osa_sip/osa_sip/market_regime.py (which stays the development version and the reference).
//
//   osa_market_regime compute --bars FILE [--config FILE] [--generated ISO]
//        the regime from daily bars (feed lines {"k":"d","s":SYM,"d":DATE,"c":CLOSE}), printed as JSON
//   osa_market_regime refresh --data DIR [--bars FILE] [--osa-fetch BIN] [--generated ISO]
//        the nightly regime: <data>/var/market_regime/config.json, SPY's 2 year daily bars (osa_fetch bars, or
//        --bars), printed as JSON (the Python wrapper compares it with its own and writes regime.json)
//   osa_market_regime show [--data DIR]
//        market_regime.py show: the describe() line, then regime.json with today's config (indent 1, sorted keys);
//        exit 1 when there is no regime file (--data: default $OSA_DATA, $OSAdata, ~/osa_data)
//   osa_market_regime for-run --data DIR --now ISO
//        the SIP run's regime: regime.json with today's config, moved to the symbol's live price from the
//        shared 1 minute bar cache when it has a bar under 15 minutes old; printed as JSON ("null": no file)
//
// It never writes: market_regime.py (switch regime.<core> = cpp) compares the C++ record with its own, field by
// field, and writes the C++ one when they match, else its own (the fallback). Exit 0 ok, 1 error, 64 usage.
// ----------------------------------------------------------- //
#include <algorithm>
#include <cctype>
#include <charconv>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"

using json = nlohmann::json;

namespace {

const char *STATES[] = {"bull", "correction", "bear"};

struct Config {
  double correction = 10.0, bear = 20.0;
  long high_sessions = 504;
  std::string override_ = "auto", symbol = "SPY", sip_mode = "record", trader_mode = "record";
};

bool read_text(const std::string &path, std::string &out) {
  std::ifstream f(path, std::ios::binary);
  if(!f) return false;
  std::stringstream ss;
  ss << f.rdbuf();
  out = ss.str();
  return true;
}

// market_regime.load_config: the defaults for the keys it leaves out; a bad value refuses the whole file
bool load_config(const json &doc, Config &c, std::string &why) {
  Config out;
  if(doc.is_null()) { c = out; return true; }
  if(!doc.is_object()) { why = "the regime config is not a JSON object"; return false; }
  for(const char *k : {"correction_drawdown_pct", "bear_drawdown_pct"}) {
    if(!doc.contains(k)) continue;
    const json &v = doc[k];
    if(!v.is_number() || v.is_boolean()) { why = std::string(k) + " must be a number between 0 and 100"; return false; }
    double x = v.get<double>();
    if(!(0 < x && x < 100)) { why = std::string(k) + " must be a number between 0 and 100"; return false; }
    (std::string(k) == "correction_drawdown_pct" ? out.correction : out.bear) = x;
  }
  if(out.correction > out.bear) { why = "correction_drawdown_pct must not be over bear_drawdown_pct"; return false; }
  if(doc.contains("high_sessions")) {
    const json &v = doc["high_sessions"];
    if(!v.is_number_integer() || v.get<long long>() < 20 || v.get<long long>() > 10000) {
      why = "high_sessions must be a whole number 20-10000"; return false;
    }
    out.high_sessions = (long)v.get<long long>();
  }
  if(doc.contains("override")) {
    const json &v = doc["override"];
    std::string s = v.is_string() ? v.get<std::string>() : "";
    if(s != "auto" && s != "bull" && s != "correction" && s != "bear") { why = "override must be one of auto, bull, correction, bear"; return false; }
    out.override_ = s;
  }
  for(const char *k : {"sip_mode", "trader_mode"}) {
    if(!doc.contains(k)) continue;
    std::string s = doc[k].is_string() ? doc[k].get<std::string>() : "";
    if(s != "record" && s != "off") { why = std::string(k) + " must be one of record, off"; return false; }
    (std::string(k) == "sip_mode" ? out.sip_mode : out.trader_mode) = s;
  }
  if(doc.contains("symbol")) {
    const json &v = doc["symbol"];
    std::string s = v.is_string() ? v.get<std::string>() : "";
    size_t a = s.find_first_not_of(" \t\n\r\f\v"), b = s.find_last_not_of(" \t\n\r\f\v");
    if(a == std::string::npos) { why = "symbol must be a ticker"; return false; }
    s = s.substr(a, b - a + 1);
    for(auto &ch : s) ch = (char)std::toupper((unsigned char)ch);
    // it goes into the osa_fetch command line and the bar cache path: a ticker only (security review S3)
    bool ok = s.size() <= 12;
    for(unsigned char ch : s) if(!(std::isalnum(ch) || ch == '.' || ch == '-' || ch == '^' || ch == '=')) ok = false;
    if(!ok) { why = "symbol must be a ticker"; return false; }
    out.symbol = s;
  }
  c = out;
  return true;
}

// read_config: the file, the defaults when it is missing, unreadable or refused
Config read_config(const std::string &data) {
  Config c;
  std::string text, why;
  if(!read_text(data + "/var/market_regime/config.json", text)) return c;
  json doc;
  try { doc = json::parse(text); } catch(const std::exception &) { return Config(); }
  if(!load_config(doc, c, why)) {
    std::cerr << "osa_market_regime: config refused (" << why << "): the defaults\n";
    return Config();
  }
  return c;
}

std::string state_of(double dd, const Config &c) {
  if(dd >= c.bear) return STATES[2];
  if(dd >= c.correction) return STATES[1];
  return STATES[0];
}

// CPython 3.12+ sum() of floats: Neumaier compensated, the compensation added last
double py_sum(const std::vector<double> &v) {
  if(v.empty()) return 0.0;
  double f = 0.0 + v[0], c = 0.0;
  for(size_t i = 1; i < v.size(); ++i) {
    double x = v[i], t = f + x;
    if(std::fabs(f) >= std::fabs(x)) c += (f - t) + x;
    else c += (x - t) + f;
    f = t;
  }
  if(c != 0.0 && std::isfinite(c)) f += c;
  return f;
}

// round(x, nd): the exact binary value rounded, as glibc's printf
double py_round(double x, int nd) {
  if(!std::isfinite(x)) return x;
  char b[512];
  std::snprintf(b, sizeof(b), "%.*f", nd, x);
  return std::strtod(b, nullptr);
}

json sma(const std::vector<double> &closes, size_t n) {
  if(closes.size() < n) return nullptr;
  std::vector<double> tail(closes.end() - (long)n, closes.end());
  return py_sum(tail) / (double)n;
}

std::string offset_text(long off) {
  char b[16];
  long a = std::labs(off);
  std::snprintf(b, sizeof(b), "%c%02ld:%02ld", off < 0 ? '-' : '+', a / 3600, (a % 3600) / 60);
  return b;
}

// datetime.fromtimestamp(t).astimezone().isoformat(timespec=...) in the process's zone (TZ)
std::string local_iso(time_t t, bool minutes) {
  struct tm lt{};
  localtime_r(&t, &lt);
  char b[64];
  std::strftime(b, sizeof(b), minutes ? "%Y-%m-%dT%H:%M" : "%Y-%m-%dT%H:%M:%S", &lt);
  return std::string(b) + offset_text(lt.tm_gmtoff);
}

json apply_override(json rec, const Config &c) {
  rec["override"] = c.override_;
  rec["state"] = c.override_ == "auto" ? rec["computed_state"] : json(c.override_);
  return rec;
}

struct Bar { std::string d; double c; };

json compute(std::vector<Bar> bars, const Config &cfg, const std::string &generated) {
  std::vector<Bar> ok;
  for(auto &b : bars) if(!b.d.empty() && b.c > 0) ok.push_back(b);
  std::stable_sort(ok.begin(), ok.end(), [](const Bar &a, const Bar &b) { return a.d < b.d; });
  if(ok.empty()) throw std::runtime_error("no bars");
  size_t n = (size_t)cfg.high_sessions;
  std::vector<double> closes;
  for(auto &b : ok) closes.push_back(b.c);
  std::vector<std::string> states;
  for(size_t i = 0; i < ok.size(); i++) {
    size_t lo = i + 1 >= n ? i + 1 - n : 0;
    double hi = closes[lo];
    for(size_t j = lo + 1; j <= i; j++) if(closes[j] > hi) hi = closes[j];
    states.push_back(state_of((1 - closes[i] / hi) * 100, cfg));
  }
  size_t w0 = closes.size() > n ? closes.size() - n : 0;
  size_t hi_i = w0;
  for(size_t j = w0 + 1; j < closes.size(); j++) if(closes[j] > closes[hi_i]) hi_i = j;
  double hi_close = closes[hi_i];
  double dd = (1 - closes.back() / hi_close) * 100;
  std::string computed = states.back();
  size_t k = states.size() - 1;
  while(k > 0 && states[k - 1] == computed) k--;
  json rec = {{"version", 1}, {"symbol", cfg.symbol}, {"computed_state", computed}, {"drawdown_pct", py_round(dd, 4)},
              {"high_close", hi_close}, {"high_date", ok[hi_i].d}, {"last_close", closes.back()},
              {"last_date", ok.back().d}, {"last_source", "daily close"}, {"sma50", sma(closes, 50)},
              {"sma200", sma(closes, 200)}, {"since", ok[k].d}, {"since_exact", k > 0}, {"sessions", ok.size()},
              {"high_sessions", n}, {"correction_drawdown_pct", cfg.correction}, {"bear_drawdown_pct", cfg.bear},
              {"generated", generated.empty() ? local_iso(std::time(nullptr), false) : generated}};
  return apply_override(rec, cfg);
}

std::vector<Bar> bars_from_lines(const std::string &text, const std::string &symbol) {
  std::vector<Bar> out;
  std::istringstream in(text);
  std::string line;
  while(std::getline(in, line)) {
    json j;
    try { j = json::parse(line); } catch(const std::exception &) { continue; }
    if(!j.is_object() || j.value("k", "") != "d" || j.value("s", "") != symbol) continue;
    if(!j.contains("d") || !j["d"].is_string() || !j.contains("c") || !j["c"].is_number() || j["c"].is_boolean()) continue;
    out.push_back({j["d"].get<std::string>(), j["c"].get<double>()});
  }
  return out;
}

// parse an ISO time ("2026-11-06T15:59:00Z", "+00:00", "-05:00", fractions) to epoch seconds
bool parse_iso(const std::string &s, double &t) {
  int y, mo, d, h = 0, mi = 0;
  double sec = 0;
  if(std::sscanf(s.c_str(), "%4d-%2d-%2d", &y, &mo, &d) != 3) return false;
  size_t p = 10;
  long off = 0;
  bool has_tz = false;
  if(s.size() > p) {
    if(std::sscanf(s.c_str() + p + 1, "%2d:%2d", &h, &mi) != 2) return false;
    p += 6;
    if(s.size() > p && s[p] == ':') {
      size_t q = p + 1;
      while(q < s.size() && (std::isdigit((unsigned char)s[q]) || s[q] == '.')) q++;
      sec = std::atof(s.substr(p + 1, q - p - 1).c_str());
      p = q;
    }
    if(p < s.size()) {
      has_tz = true;
      if(s[p] == 'Z') off = 0;
      else {
        int oh = 0, om = 0;
        if(std::sscanf(s.c_str() + p + 1, "%2d:%2d", &oh, &om) < 1) return false;
        off = (oh * 3600 + om * 60) * (s[p] == '-' ? -1 : 1);
      }
    }
  }
  struct tm tmv{};
  tmv.tm_year = y - 1900; tmv.tm_mon = mo - 1; tmv.tm_mday = d; tmv.tm_hour = h; tmv.tm_min = mi;
  if(has_tz) t = (double)timegm(&tmv) - off + sec;
  else { tmv.tm_isdst = -1; t = (double)mktime(&tmv) + sec; }
  return true;
}

// market_regime._cached_price: the last 1 minute bar of today's cache file, under 15 minutes old
bool cached_price(const std::string &data, const std::string &symbol, double now, double &price, std::string &when) {
  time_t tn = (time_t)now;
  struct tm lt{};
  localtime_r(&tn, &lt);
  char day[16];
  std::strftime(day, sizeof(day), "%Y-%m-%d", &lt);
  for(const char *base : {"/var/osa_sip/cache/bars1m/", "/proc/osa_sip/cache/bars1m/"}) {
    std::string text, path = data + base + day + "/" + symbol + ".json";
    if(!read_text(path, text)) continue;
    json rows = json::parse(text);
    if(!rows.is_array() || rows.empty()) return false;
    const json &last = rows.back();
    double ts;
    const json &tv = last["t"];
    if(tv.is_string()) { if(!parse_iso(tv.get<std::string>(), ts)) return false; }
    else { double x = tv.get<double>(); ts = x > 1e11 ? x / 1000 : x; }
    if(std::fabs(now - ts) > 900) return false;
    price = last["c"].get<double>();
    when = local_iso((time_t)std::floor(ts), true);
    return true;
  }
  return false;
}

// market_regime.read: the file with today's config applied, or null
json read_regime(const std::string &data, const Config &cfg) {
  std::string text;
  if(!read_text(data + "/var/market_regime/regime.json", text)) return nullptr;
  json rec;
  try { rec = json::parse(text); } catch(const std::exception &) { return nullptr; }
  if(!rec.is_object() || !rec.contains("drawdown_pct")) return nullptr;
  rec["computed_state"] = state_of(rec["drawdown_pct"].get<double>(), cfg);
  return apply_override(rec, cfg);
}

json intraday(const json &rec, double price, const std::string &when, const Config &cfg) {
  json out = rec;
  std::string day = when.substr(0, 10);
  if(price > out["high_close"].get<double>()) { out["high_close"] = price; out["high_date"] = day; }
  out["drawdown_pct"] = py_round((1 - price / out["high_close"].get<double>()) * 100, 4);
  std::string state = state_of(out["drawdown_pct"].get<double>(), cfg);
  if(!rec.contains("computed_state") || rec["computed_state"] != state) { out["since"] = day; out["since_exact"] = true; }
  out["computed_state"] = state;
  out["last_close"] = price;
  out["last_date"] = day;
  out["last_source"] = "live " + when;
  out["correction_drawdown_pct"] = cfg.correction;
  out["bear_drawdown_pct"] = cfg.bear;
  return apply_override(out, cfg);
}

// market_regime.describe: 'bull: S&P 500 1.6% under its high (779.09 on 2026-10-06), since 2025-06-27'
std::string describe(const json &rec) {
  if(rec.is_null()) return "unknown (no regime file)";
  auto str = [](const json &v) { return v.is_string() ? v.get<std::string>() : v.dump(); };
  char b[160];
  std::snprintf(b, sizeof(b), "%.1f", rec["drawdown_pct"].get<double>());
  std::string txt = str(rec["state"]) + ": S&P 500 " + b + "% under its high (";
  std::snprintf(b, sizeof(b), "%.2f", rec["high_close"].get<double>());
  txt += std::string(b) + " on " + str(rec["high_date"]) + ")";
  if(rec.contains("override") && rec["override"] != "auto") txt += ", override (computed " + (rec.contains("computed_state") ? str(rec["computed_state"]) : "None") + ")";
  if(rec.contains("since") && rec["since"].is_string() && !rec["since"].get<std::string>().empty()) {
    bool exact = true;                                // rec.get('since_exact', True), Python truthiness
    if(rec.contains("since_exact")) {
      const json &v = rec["since_exact"];
      exact = v.is_boolean() ? v.get<bool>() : v.is_number() ? v.get<double>() != 0 : v.is_string() ? !v.get<std::string>().empty() : !v.is_null() && !v.empty();
    }
    txt += ", since " + rec["since"].get<std::string>() + (exact ? "" : " or earlier");
  }
  return txt;
}

int usage() {
  std::cerr << "osa_market_regime compute --bars FILE [--config FILE] [--generated ISO]\n"
               "osa_market_regime refresh --data DIR [--bars FILE] [--osa-fetch BIN] [--generated ISO]\n"
               "osa_market_regime show [--data DIR]\n"
               "osa_market_regime for-run --data DIR --now ISO\n";
  return 64;
}

}  // namespace

int main(int argc, char **argv) {
  setenv("TZ", "America/New_York", 1);    // the cache day and bar dates are ET whatever the caller set (review round 1)
  tzset();
  if(argc < 2) return usage();
  std::string cmd = argv[1], data, bars_file, config_file, generated, now_text, fetch_bin;
  for(int i = 2; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::string { return i + 1 < argc ? argv[++i] : ""; };
    if(a == "--data") data = val();
    else if(a == "--bars") bars_file = val();
    else if(a == "--config") config_file = val();
    else if(a == "--generated") generated = val();
    else if(a == "--now") now_text = val();
    else if(a == "--osa-fetch") fetch_bin = val();
    else return usage();
  }
  try {
    if(cmd == "compute" || cmd == "refresh") {
      Config cfg;
      if(cmd == "refresh") {
        if(data.empty()) return usage();
        cfg = read_config(data);
      } else if(!config_file.empty()) {
        std::string text, why;
        if(!read_text(config_file, text)) { std::cerr << "osa_market_regime: cannot read " << config_file << "\n"; return 1; }
        if(!load_config(json::parse(text), cfg, why)) { std::cerr << "osa_market_regime: " << why << "\n"; return 1; }
      }
      std::string text;
      if(!bars_file.empty()) {
        if(!read_text(bars_file, text)) { std::cerr << "osa_market_regime: cannot read " << bars_file << "\n"; return 1; }
      } else if(cmd == "refresh") {
        std::string bin = fetch_bin.empty() ? std::string("osa_fetch") : fetch_bin;
        std::string c = bin + " bars --period 2y --interval 1d --symbols " + cfg.symbol;
        FILE *p = popen(c.c_str(), "r");
        if(!p) { std::cerr << "osa_market_regime: cannot run osa_fetch\n"; return 1; }
        char buf[65536];
        size_t n;
        while((n = fread(buf, 1, sizeof(buf), p)) > 0) text.append(buf, n);
        int rc = pclose(p);
        if(rc != 0) { std::cerr << "osa_market_regime: osa_fetch bars exit " << rc << "\n"; return 1; }
      } else return usage();
      std::cout << compute(bars_from_lines(text, cfg.symbol), cfg, generated).dump() << "\n";
      return 0;
    }
    if(cmd == "show") {                               // market_regime.py show
      if(data.empty()) {
        const char *e = std::getenv("OSA_DATA");
        if(!e || !*e) e = std::getenv("OSAdata");
        const char *h = std::getenv("HOME");
        data = e && *e ? e : std::string(h ? h : "") + "/osa_data";
      }
      json rec = read_regime(data, read_config(data));
      std::cout << describe(rec) << "\n";
      if(!rec.is_null()) std::cout << rec.dump(1) << "\n";
      return rec.is_null() ? 1 : 0;
    }
    if(cmd == "for-run") {
      if(data.empty() || now_text.empty()) return usage();
      double now;
      if(!parse_iso(now_text, now)) { std::cerr << "osa_market_regime: --now is not an ISO time\n"; return 64; }
      Config cfg = read_config(data);
      json rec = read_regime(data, cfg);
      if(rec.is_null()) { std::cout << "null\n"; return 0; }
      double price = 0;
      std::string when;
      bool got = false;
      try { got = cached_price(data, cfg.symbol, now, price, when); } catch(const std::exception &) { got = false; }
      if(got && price) rec = intraday(rec, price, when, cfg);
      std::cout << rec.dump() << "\n";
      return 0;
    }
  } catch(const std::exception &e) {
    std::cerr << "osa_market_regime: " << e.what() << "\n";
    return 1;
  }
  return usage();
}
