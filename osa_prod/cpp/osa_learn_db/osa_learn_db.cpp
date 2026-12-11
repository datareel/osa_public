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
// osa_learn_db: the learning object database (README.md, FORMAT.md).
//
// The writer builds one day's typed objects from what OSA already
// writes (no new data collection):
//   - the trader ledgers   trading/<api>/<mode>/<day>.jsonl (+ night/)
//                          and cores/<core>/trading/<api>/<mode>/<day>.jsonl
//   - the journal          db/journal/refusals|missed/<day>.json,
//                          db/journal/scorecard.json, journal/losses/<day>.jsonl
//   - the SIP archive      screeners/sip/reports/archive[/history]/
//                          sip_daytrade_top10*_<stamp>.csv, sip_candidates_<stamp>.csv
//   - the market store     $OSAvar/osa_market (minute bars of the day, daily bars)
//   - the news store       db/news/store/<day>/news.jsonl: only the item ids,
//                          written as the news database's event ids
// Everything is recorded as it happened (no thresholds, no filtering on
// write). The day's database is a DataReel 7 POD with the news
// database's object layer (learn_store.h).
// ----------------------------------------------------------- //
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"
#include "osa_event_id.h"
#include "osa_platform.h"
#include "news_sha256.h"
#include "learn_store.h"
#include "learn_narrative.h"
#include "osa_bar_store.h"
#include <csignal>
#include "osa_dayrepl.h"     // 11/19/2026: the days on the gxObjRepl replication root

namespace fs = std::filesystem;
using json = nlohmann::json;
using namespace learndb;
using newsdb::LocalIds;
using newsdb::TextReader;
using newsdb::TextWriter;
using newsdb::encode;
using newsdb::Sha256;

// ----------------------------------------------------------- //
// Paths
// ----------------------------------------------------------- //
struct Paths {
  std::string data;      // OSA_DATA: read only
  std::string market;    // the market store root (default <data>/var/osa_market): read only
  std::string out;       // the day databases (default <data>/var/osa_learn_db/oodb)
  std::string exports;   // the text exports (default <data>/db/learning/export)
  std::string groups;    // learn_groups.json
};

static std::string day_dir(const std::string &root, const std::string &day) {
  return root + "/" + day.substr(0, 4) + "/" + day.substr(5, 2) + "/" + day.substr(8, 2);
}
static uint8_t node_id();
static std::string export_file(const Paths &p, const std::string &day) { return day_dir(p.exports, day) + ".txt"; }

// ----------------------------------------------------------- //
// Time (the process runs in America/New_York; ledger times are ET)
// ----------------------------------------------------------- //
static int64_t et_us(const std::string &s) {        // "YYYY-MM-DD[T ]HH:MM[:SS][.f][Z|+hh:mm]"
  if(s.size() < 16) return 0;
  struct tm t = {};
  int n = sscanf(s.c_str(), "%4d-%2d-%2d%*c%2d:%2d:%2d", &t.tm_year, &t.tm_mon, &t.tm_mday, &t.tm_hour, &t.tm_min, &t.tm_sec);
  if(n < 5) return 0;
  t.tm_year -= 1900; t.tm_mon -= 1;
  size_t z = s.size() > 19 ? s.find_first_of("Z+-", 19) : std::string::npos;
  if(z == std::string::npos) { t.tm_isdst = -1; return (int64_t)mktime(&t) * 1000000; }
  int64_t secs = (int64_t)osaplat::utc_mktime(&t);
  if(s[z] != 'Z') {
    int hh = 0, mm = 0;
    if(sscanf(s.c_str() + z + 1, "%2d:%2d", &hh, &mm) == 2) secs -= (hh * 3600 + mm * 60) * (s[z] == '+' ? 1 : -1);
  }
  return secs * 1000000;
}

static int64_t day_at(const std::string &day, int hh, int mm) {
  struct tm t = {};
  sscanf(day.c_str(), "%4d-%2d-%2d", &t.tm_year, &t.tm_mon, &t.tm_mday);
  t.tm_year -= 1900; t.tm_mon -= 1; t.tm_hour = hh; t.tm_min = mm; t.tm_isdst = -1;
  return (int64_t)mktime(&t) * 1000000;
}

static std::string add_days(const std::string &day, int n) {
  struct tm t = {};
  sscanf(day.c_str(), "%4d-%2d-%2d", &t.tm_year, &t.tm_mon, &t.tm_mday);
  t.tm_year -= 1900; t.tm_mon -= 1; t.tm_mday += n; t.tm_hour = 12; t.tm_isdst = -1;
  mktime(&t);
  char b[16];
  strftime(b, sizeof(b), "%Y-%m-%d", &t);
  return b;
}

static int minute_of_day(int64_t us) {
  time_t t = (time_t)(us / 1000000);
  struct tm lt;
  localtime_r(&t, &lt);
  return lt.tm_hour * 60 + lt.tm_min;
}

static std::string hhmmss(int64_t us) {
  time_t t = (time_t)(us / 1000000);
  struct tm lt;
  localtime_r(&t, &lt);
  char b[16];
  strftime(b, sizeof(b), "%H%M%S", &lt);
  return b;
}

static int session_at(int64_t us) {   // SESSIONS index
  int m = minute_of_day(us);
  return m < 240 ? 0 : m < 570 ? 1 : m < 960 ? 2 : m < 1200 ? 3 : 4;
}
static const int SESSION_START[6] = {0, 240, 570, 960, 1200, 1440};

// ----------------------------------------------------------- //
// JSON / CSV helpers
// ----------------------------------------------------------- //
static std::string jstr(const json &j, const char *k) {
  if(!j.is_object()) return "";
  auto it = j.find(k);
  if(it == j.end() || it->is_null()) return "";
  if(it->is_string()) return it->get<std::string>();
  if(it->is_number() || it->is_boolean()) return it->dump();
  return it->dump();
}
static double jnum(const json &j, const char *k, double def = 0) {
  if(!j.is_object()) return def;
  auto it = j.find(k);
  if(it == j.end() || it->is_null()) return def;
  if(it->is_number()) return it->get<double>();
  if(it->is_boolean()) return it->get<bool>() ? 1 : 0;
  if(it->is_string()) { try { return std::stod(it->get<std::string>()); } catch(...) {} }
  return def;
}
// A number the source gave: true and `out` set; false when the key is missing, null, not a number or not finite
static bool jnum_known(const json &j, const char *k, double &out) {
  if(!j.is_object()) return false;
  auto it = j.find(k);
  if(it == j.end() || it->is_null()) return false;
  double v;
  if(it->is_number()) v = it->get<double>();
  else if(it->is_boolean()) v = it->get<bool>() ? 1 : 0;
  else if(it->is_string()) { try { v = std::stod(it->get<std::string>()); } catch(...) { return false; } }
  else return false;
  if(!std::isfinite(v)) return false;
  out = v;
  return true;
}
// A member from a source number, else not available (NaN, on the object's missing list)
static void jnum_or_na(const json &j, const char *k, double &dst, std::vector<std::string> &missing, const char *name) {
  double v;
  if(jnum_known(j, k, v)) dst = v; else mark_na(missing, name, dst);
}
static const json &jobj(const json &j, const char *k) {
  static const json empty = json::object();
  if(!j.is_object()) return empty;
  auto it = j.find(k);
  return it == j.end() || !it->is_object() ? empty : *it;
}

static bool read_file(const std::string &path, std::string &out) {
  std::ifstream in(path, std::ios::binary);
  if(!in) return false;
  out.assign((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
  return true;
}

// Only lines ending in \n are read (a torn last line is skipped)
static std::vector<json> read_jsonl(const std::string &path) {
  std::vector<json> out;
  std::string text;
  if(!read_file(path, text)) return out;
  size_t s = 0;
  for(size_t e = text.find('\n'); e != std::string::npos; s = e + 1, e = text.find('\n', s)) {
    if(e == s) continue;
    try { out.push_back(json::parse(text.begin() + s, text.begin() + e)); } catch(...) {}
  }
  return out;
}

static json read_json(const std::string &path) {
  std::string text;
  if(!read_file(path, text)) return json();
  try { return json::parse(text); } catch(...) { return json(); }
}

static std::vector<std::string> csv_split(const std::string &line) {
  std::vector<std::string> out;
  std::string cur;
  bool q = false;
  for(size_t i = 0; i < line.size(); i++) {
    char c = line[i];
    if(q) {
      if(c == '"') { if(i + 1 < line.size() && line[i + 1] == '"') { cur += '"'; i++; } else q = false; }
      else cur += c;
    } else if(c == '"') q = true;
    else if(c == ',') { out.push_back(cur); cur.clear(); }
    else if(c != '\r') cur += c;
  }
  out.push_back(cur);
  return out;
}

struct CsvTable {
  std::map<std::string, size_t> col;
  std::vector<std::vector<std::string>> rows;
  std::string get(size_t r, const char *name) const {
    auto it = col.find(name);
    return it == col.end() || it->second >= rows[r].size() ? "" : rows[r][it->second];
  }
  double num(size_t r, const char *name) const {
    std::string v = get(r, name);
    if(v.empty()) return 0;
    try { return std::stod(v); } catch(...) { return 0; }
  }
  // The cell as a number: false for no such column, an empty cell (pandas writes NaN so), junk, nan or inf
  bool num_known(size_t r, const char *name, double &out) const {
    std::string v = get(r, name);
    if(v.empty()) return false;
    try { size_t used; double x = std::stod(v, &used); if(!std::isfinite(x)) return false; out = x; return true; }
    catch(...) { return false; }
  }
};

static bool read_csv(const std::string &path, CsvTable &t) {
  std::string text;
  if(!read_file(path, text)) return false;
  std::vector<std::string> lines;
  std::string cur;
  bool q = false;
  for(char c : text) {                       // a quoted field may hold a newline
    if(c == '"') q = !q;
    if(c == '\n' && !q) { lines.push_back(cur); cur.clear(); continue; }
    cur += c;
  }
  if(!cur.empty()) lines.push_back(cur);
  if(lines.empty()) return false;
  auto head = csv_split(lines[0]);
  for(size_t i = 0; i < head.size(); i++) t.col[head[i]] = i;
  for(size_t i = 1; i < lines.size(); i++) if(!lines[i].empty()) t.rows.push_back(csv_split(lines[i]));
  return true;
}

static std::string upper(std::string s) { for(auto &c : s) c = (char)toupper((unsigned char)c); return s; }

// ----------------------------------------------------------- //
// Groups: the crowded / leveraged tags (learn_groups.json)
// ----------------------------------------------------------- //
struct Groups {
  std::map<std::string, std::set<std::string>> crowded;   // group -> tickers
  std::set<std::string> lev3, lev2;
  bool load(const std::string &path) {
    json j = read_json(path);
    if(!j.is_object()) return false;
    for(auto &g : jobj(j, "crowded").items())
      if(g.value().is_array()) for(auto &t : g.value()) if(t.is_string()) crowded[g.key()].insert(t.get<std::string>());
    for(const char *k : {"leveraged_3x", "leveraged_2x"}) {
      auto it = j.find(k);
      if(it != j.end() && it->is_array())
        for(auto &t : *it) if(t.is_string()) (k[10] == '3' ? lev3 : lev2).insert(t.get<std::string>());
    }
    return true;
  }
  std::vector<std::string> tags(const std::string &ticker, const std::string &company = "") const {
    std::vector<std::string> out;
    for(auto &g : crowded) if(g.second.count(ticker)) out.push_back("crowded:" + g.first);
    std::string c = upper(company);
    bool fund = c.find("ETF") != std::string::npos || c.find("SHARES") != std::string::npos;
    if(lev3.count(ticker) || (fund && (c.find("3X") != std::string::npos || c.find("ULTRAPRO") != std::string::npos)))
      out.push_back("leveraged:3x");
    else if(lev2.count(ticker) || (fund && (c.find("2X") != std::string::npos || c.find("ULTRA ") != std::string::npos)))
      out.push_back("leveraged:2x");
    return out;
  }
};

static void add_tags(std::vector<std::string> &to, const std::vector<std::string> &from) {
  for(auto &t : from) if(std::find(to.begin(), to.end(), t) == to.end()) to.push_back(t);
}

// ----------------------------------------------------------- //
// Bars: the market store (read only)
// ----------------------------------------------------------- //
struct Bars {
  osamkt::BarStore minute, daily;
  bool have_minute = false, have_daily = false;
  std::string day;
  std::map<std::string, std::vector<osamkt::Bar>> cache;
  std::map<std::string, double> prior;

  void open(const std::string &root, const std::string &d) {
    day = d;
    std::string err;
    have_minute = minute.open(root + "/minute/" + d, d, false, err);
    have_daily = daily.open(root + "/daily", "daily", false, err);
  }
  // the day's 1-minute bars of a ticker (UTC seconds), oldest first
  const std::vector<osamkt::Bar> &of(const std::string &t) {
    auto it = cache.find(t);
    if(it != cache.end()) return it->second;
    std::vector<osamkt::Bar> v;
    if(have_minute) osamkt::read_retry(minute, t, osamkt::KIND_MINUTE, 0, v);
    return cache[t] = v;
  }
  double prior_close(const std::string &t) {
    auto it = prior.find(t);
    if(it != prior.end()) return it->second;
    double pc = 0;
    if(have_daily) {
      std::vector<osamkt::Bar> v;
      int64_t want = osamkt::ymd_int(day);
      osamkt::read_retry(daily, t, osamkt::KIND_DAILY, osamkt::ymd_int(add_days(day, -14)), v);
      for(auto &b : v) if(b.t < want) pc = b.c;
    }
    return prior[t] = pc;
  }
  // the daily ATR(14) from the bars before the day (0 = fewer than 2 bars)
  double atr14(const std::string &t) {
    if(!have_daily) return 0;
    std::vector<osamkt::Bar> v;
    osamkt::read_retry(daily, t, osamkt::KIND_DAILY, osamkt::ymd_int(add_days(day, -40)), v);
    int64_t want = osamkt::ymd_int(day);
    std::vector<double> tr;
    for(size_t i = 1; i < v.size(); i++) {
      if(v[i].t >= want) break;
      double pc = v[i - 1].c;
      tr.push_back(std::max(v[i].h, pc) - std::min(v[i].l, pc));
    }
    if(tr.empty()) return 0;
    size_t n = std::min<size_t>(14, tr.size());
    double sum = 0;
    for(size_t i = tr.size() - n; i < tr.size(); i++) sum += tr[i];
    return sum / n;
  }
  std::vector<std::string> tickers() {
    std::vector<std::string> v;
    if(have_minute) for(int i = 0; i < 200 && minute.tickers(osamkt::KIND_MINUTE, v) == 1; i++) osaplat::sleep_ms(5);
    return v;
  }
};

// VWAP of the bars [from_us, to_us]
static double vwap_of(const std::vector<osamkt::Bar> &v, int64_t from_us, int64_t to_us) {
  double pv = 0, vol = 0;
  for(auto &b : v) {
    int64_t t = b.t * 1000000;
    if(t < from_us || t > to_us) continue;
    pv += (b.h + b.l + b.c) / 3 * b.v; vol += b.v;
  }
  return vol > 0 ? pv / vol : 0;
}

static std::vector<double> ema(const std::vector<double> &x, int n) {
  std::vector<double> o(x.size());
  double k = 2.0 / (n + 1);
  for(size_t i = 0; i < x.size(); i++) o[i] = i ? x[i] * k + o[i - 1] * (1 - k) : x[i];
  return o;
}

static double rsi(const std::vector<double> &c, int n = 14) {
  if((int)c.size() <= n) return 0;
  double up = 0, dn = 0;
  for(int i = 1; i <= n; i++) { double d = c[i] - c[i - 1]; (d > 0 ? up : dn) += std::fabs(d); }
  up /= n; dn /= n;
  for(size_t i = n + 1; i < c.size(); i++) {
    double d = c[i] - c[i - 1];
    up = (up * (n - 1) + (d > 0 ? d : 0)) / n; dn = (dn * (n - 1) + (d < 0 ? -d : 0)) / n;
  }
  return dn == 0 ? 100 : 100 - 100 / (1 + up / dn);
}

// The setup at `at_us` from the day's minute bars (04:00 on): 5-minute EMA9/20, MACD, RSI14 from 1m bars rolled up
static void snapshot_from_bars(SetupSnapshot &s, Bars &bars, const std::string &day, int64_t at_us) {
  const auto &all = bars.of(s.ticker);
  int64_t from = day_at(day, 4, 0);
  std::vector<osamkt::Bar> v;
  for(auto &b : all) if(b.t * 1000000 >= from && b.t * 1000000 <= at_us) v.push_back(b);
  s.bars = (int64_t)v.size();
  s.minute_of_day = minute_of_day(at_us);
  s.prior_close = bars.prior_close(s.ticker);
  auto &na = s.missing;
  if(!(s.prior_close > 0)) { mark_na(na, "prior_close", s.prior_close); mark_na(na, "pct_from_prior_close", s.pct_from_prior_close); }
  // never computed from minute bars (only a loss review's tech snapshot has them)
  mark_na(na, "sma50", s.sma50); mark_na(na, "ma200", s.ma200); mark_na(na, "psar", s.psar); mark_na(na, "psar_trend");
  if(v.empty()) {
    s.source = "none";
    for(auto *m : {&s.price, &s.vwap, &s.vwap_dist_pct, &s.ema9, &s.ema20, &s.macd, &s.macd_signal, &s.macd_hist,
                   &s.macd_slope, &s.rsi14, &s.rvol, &s.pct_from_hod, &s.pct_from_lod, &s.pct_from_prior_close}) *m = NA;
    for(const char *m : {"price", "vwap", "vwap_dist_pct", "ema9", "ema20", "macd", "macd_signal", "macd_hist",
                         "macd_slope", "rsi14", "rvol", "pct_from_hod", "pct_from_lod", "pct_from_prior_close"})
      mark_na(na, m);
    return;
  }
  s.source = "bars";
  s.price = v.back().c;
  s.vwap = vwap_of(v, from, at_us);
  if(s.vwap > 0) s.vwap_dist_pct = (s.price / s.vwap - 1) * 100;
  else { mark_na(na, "vwap", s.vwap); mark_na(na, "vwap_dist_pct", s.vwap_dist_pct); }
  double hod = 0, lod = 1e18;
  for(auto &b : v) { hod = std::max(hod, b.h); lod = std::min(lod, b.l); }
  s.pct_from_hod = (s.price / hod - 1) * 100;
  s.pct_from_lod = (s.price / lod - 1) * 100;
  if(s.prior_close > 0) s.pct_from_prior_close = (s.price / s.prior_close - 1) * 100;
  std::vector<double> c5;                        // 5-minute closes
  int64_t bucket = -1;
  for(auto &b : v) { int64_t k = b.t / 300; if(k != bucket) { c5.push_back(b.c); bucket = k; } else c5.back() = b.c; }
  auto e9 = ema(c5, 9), e20 = ema(c5, 20), e12 = ema(c5, 12), e26 = ema(c5, 26);
  std::vector<double> m(c5.size());
  for(size_t i = 0; i < c5.size(); i++) m[i] = e12[i] - e26[i];
  auto sig = ema(m, 9);
  s.ema9 = e9.back(); s.ema20 = e20.back(); s.macd = m.back(); s.macd_signal = sig.back();
  s.macd_hist = s.macd - s.macd_signal;
  if(c5.size() > 3) s.macd_slope = (s.macd_hist - (m[c5.size() - 4] - sig[c5.size() - 4])) / 3;
  s.rsi14 = rsi(c5);
  // an indicator needs its own length of 5-minute bars (an EMA20 over 6 bars is not an EMA20): fewer = not available
  size_t n5 = c5.size();
  if(n5 < 9) mark_na(na, "ema9", s.ema9);
  if(n5 < 20) mark_na(na, "ema20", s.ema20);
  if(n5 < 26) mark_na(na, "macd", s.macd);
  if(n5 < 26 + 9 - 1) { mark_na(na, "macd_signal", s.macd_signal); mark_na(na, "macd_hist", s.macd_hist); }
  if(n5 < 26 + 9 - 1 + 3) mark_na(na, "macd_slope", s.macd_slope);
  if(n5 <= 14) mark_na(na, "rsi14", s.rsi14);        // rsi() needs 15 closes (it returned 0 before)
  double vol_now = v.back().v, vol_avg = 0;
  for(auto &b : v) vol_avg += b.v;
  vol_avg /= v.size();
  if(vol_avg > 0) s.rvol = vol_now / vol_avg;
  else mark_na(na, "rvol", s.rvol);
}

// ----------------------------------------------------------- //
// News: the item ids per ticker (the news store, read only)
// ----------------------------------------------------------- //
struct NewsHit { int64_t us; std::string id, rating; };

static void load_news(const Paths &p, const std::string &day, const std::set<std::string> &tickers,
                      std::map<std::string, std::vector<NewsHit>> &out) {
  std::set<std::string> seen;
  for(const std::string &d : {add_days(day, -1), day}) {
    std::string path = p.data + "/db/news/store/" + d + "/news.jsonl";
    if(!fs::exists(path)) path = p.data + "/news/store/" + d + "/news.jsonl";
    std::ifstream in(path, std::ios::binary);
    std::string line;
    while(std::getline(in, line)) {
      size_t a = line.find("\"symbols\"");
      if(a == std::string::npos) continue;
      a = line.find('[', a);
      size_t b = a == std::string::npos ? a : line.find(']', a);
      if(b == std::string::npos) continue;
      bool want = false;
      for(size_t i = a + 1; i < b && !want;) {
        size_t q1 = line.find('"', i);
        if(q1 == std::string::npos || q1 >= b) break;
        size_t q2 = line.find('"', q1 + 1);
        if(tickers.count(line.substr(q1 + 1, q2 - q1 - 1))) want = true;
        i = q2 + 1;
      }
      if(!want) continue;
      json j;
      try { j = json::parse(line); } catch(...) { continue; }
      std::string id = jstr(j, "id");
      if(id.empty()) continue;
      std::string eid = osaid::news_item(d, id);
      if(!seen.insert(eid).second) continue;
      int64_t us = et_us(jstr(j, "time"));
      auto it = j.find("symbols");
      if(it == j.end() || !it->is_array()) continue;
      for(auto &s : *it)
        if(s.is_string() && tickers.count(s.get<std::string>()))
          out[s.get<std::string>()].push_back({us, eid, jstr(j, "rating")});
    }
  }
  for(auto &kv : out) std::sort(kv.second.begin(), kv.second.end(), [](const NewsHit &x, const NewsHit &y) { return x.us > y.us; });
}

// ----------------------------------------------------------- //
// The day being built: objects in a tree, appended in preorder
// ----------------------------------------------------------- //
struct Node {
  std::unique_ptr<Object> o;
  int parent = -1;
  std::vector<int> kids;
};

struct Fl { int64_t us; std::string side; double qty, price; int fill; };   // a fill of a trade walk

struct Builder {
  Paths p;
  std::string day;
  Groups groups;
  Bars bars;
  std::vector<Node> nodes;
  std::map<std::string, int> by_id;
  int day_node = -1, session_node[5] = {-1, -1, -1, -1, -1};
  std::map<std::string, int> accounts;               // account -> AccountDay node
  std::vector<int> runs;                               // Run nodes in time order
  std::map<int, std::map<std::string, int>> run_picks; // run node -> ticker -> pick node (session list first)
  std::set<std::string> run_decided;                   // run id + ticker: the alias is taken
  std::vector<int> decisions;
  std::map<std::string, std::vector<int>> taken;       // account|ticker -> taken Decision nodes (time order)
  std::map<std::string, int> orders;                   // account|coid -> Order node
  std::map<std::string, std::vector<Fl>> fills;        // account|ticker -> fills in order
  std::map<std::string, std::string> plan_exit;        // account|ticker -> the trader's last plan exit reason
  std::vector<int> trades;
  std::map<std::string, std::vector<NewsHit>> news;
  std::vector<std::string> log;
  json scorecard;
  double spy_vwap_at_cache = 0;

  template<class T> T &at(int n) { return *(T *)nodes[n].o.get(); }

  int add(std::unique_ptr<Object> o, int parent) {
    std::string id = o->event_id;
    for(int k = 2; by_id.count(o->event_id); k++) o->event_id = id + ":" + std::to_string(k);
    nodes.push_back(Node());
    int n = (int)nodes.size() - 1;
    nodes[n].o = std::move(o);
    nodes[n].parent = parent;
    if(parent >= 0) nodes[parent].kids.push_back(n);
    by_id[nodes[n].o->event_id] = n;
    return n;
  }
  void move(int n, int parent) {
    int old = nodes[n].parent;
    if(old >= 0) { auto &k = nodes[old].kids; k.erase(std::remove(k.begin(), k.end(), n), k.end()); }
    nodes[n].parent = parent;
    nodes[parent].kids.push_back(n);
  }
  Ref ref(int n) { Ref r; if(n >= 0) r.id = nodes[n].o->event_id; return r; }

  // ---- the day, its sessions, its runs ----
  void make_day() {
    auto d = std::make_unique<TradingDay>();
    d->date = day; d->event_id = osaid::learn_day(day); d->time_us = day_at(day, 0, 0);
    d->news = "@" + osaid::news_day(day);
    struct tm t = {};
    sscanf(day.c_str(), "%4d-%2d-%2d", &t.tm_year, &t.tm_mon, &t.tm_mday);
    t.tm_year -= 1900; t.tm_mon -= 1; t.tm_hour = 12; t.tm_isdst = -1;
    mktime(&t);
    d->trading = t.tm_wday != 0 && t.tm_wday != 6;
    day_node = add(std::move(d), -1);
    static const char *news_kind[5] = {"closed", "pre", "regular", "post", "evening"};
    for(int i = 0; i < 5; i++) {
      auto s = std::make_unique<Session>();
      s->kind = SESSIONS[i];
      s->event_id = osaid::learn_session(day, s->kind);
      s->start_us = day_at(day, SESSION_START[i] / 60, SESSION_START[i] % 60);
      s->end_us = i == 4 ? day_at(add_days(day, 1), 0, 0) : day_at(day, SESSION_START[i + 1] / 60, SESSION_START[i + 1] % 60);
      s->time_us = s->start_us;
      s->news = "@" + osaid::news_session(day, news_kind[i]);
      session_node[i] = add(std::move(s), day_node);
    }
  }

  void read_runs() {
    std::string compact = day.substr(0, 4) + day.substr(5, 2) + day.substr(8, 2);
    std::map<std::string, std::vector<std::pair<std::string, std::string>>> stamps;   // stamp -> (list, path)
    std::set<std::string> names;
    std::string base = p.data + "/screeners/sip/reports/archive";
    for(const std::string &dir : {base, base + "/history"}) {
      std::error_code ec;
      if(!fs::is_directory(dir, ec)) continue;
      for(auto &e : fs::directory_iterator(dir, ec)) {
        std::string n = e.path().filename().string();
        if(n.size() < 20 || n.substr(n.size() - 4) != ".csv" || n.find("_" + compact + "_") == std::string::npos) continue;
        if(!names.insert(n).second) continue;                 // the same file in both folders: once
        std::string stem = n.substr(0, n.size() - 4), stamp = stem.substr(stem.size() - 15), kind = stem.substr(0, stem.size() - 16);
        std::string list;
        if(kind == "sip_daytrade_top10") list = "top10";
        else if(kind.rfind("sip_daytrade_top10_", 0) == 0) list = "top10_" + kind.substr(19);
        else if(kind == "sip_candidates") list = "candidates";
        else continue;
        stamps[stamp].push_back({list, e.path().string()});
      }
    }
    for(auto &st : stamps) {
      int64_t us = et_us(st.first.substr(0, 4) + "-" + st.first.substr(4, 2) + "-" + st.first.substr(6, 2) + "T" +
                         st.first.substr(9, 2) + ":" + st.first.substr(11, 2) + ":" + st.first.substr(13, 2));
      int si = session_at(us);
      auto r = std::make_unique<Run>();
      r->stamp = st.first; r->time_us = us;
      r->event_id = osaid::learn_run(day, SESSIONS[si], st.first);
      std::sort(st.second.begin(), st.second.end());
      int rn = add(std::move(r), session_node[si]);
      runs.push_back(rn);
      for(auto &lf : st.second) {
        at<Run>(rn).lists.push_back(fs::path(lf.second).filename().string());
        CsvTable t;
        if(!read_csv(lf.second, t)) continue;
        bool cand = lf.first == "candidates";
        for(size_t i = 0; i < t.rows.size(); i++) {
          auto k = std::make_unique<ListPick>();
          k->list = lf.first;
          k->ticker = t.get(i, "Ticker");
          if(k->ticker.empty()) continue;
          k->rank = cand ? (int64_t)i + 1 : (int64_t)t.num(i, "DT_Rank");
          k->company = t.get(i, "Company");
          // a number the list did not give (no such column, an empty cell) is not available: NaN + k->missing
          auto num = [&](const char *col, const char *name, double &dst, double scale) {
            double x;
            if(t.num_known(i, col, x)) dst = x * scale; else mark_na(k->missing, name, dst);
          };
          num(cand ? "SIP_Score" : lf.first == "top10" ? "Day_Trade_Score" : "Session_Score", "score", k->score, 1);
          k->action = t.get(i, "Action"); k->direction = t.get(i, "Direction");
          k->entry_style = t.get(i, "Entry_Style"); k->entry_state = t.get(i, "Entry_State");
          k->collapse_risk = t.get(i, "Collapse_Risk"); k->news_rating = t.get(i, "News_Rating");
          num("Close", "price", k->price, 1); num("Change", "change_pct", k->change_pct, 100);
          num("Gap", "gap_pct", k->gap_pct, 100);
          num("RVOL", "rvol", k->rvol, 1); num("RSI_14", "rsi14", k->rsi14, 1); num("ATR_Pct", "atr_pct", k->atr_pct, 1);
          num(cand ? "Entry" : "Buy_Start", "buy", k->buy, 1); num("Add_Price", "add", k->add, 1);
          num(cand ? "Stop" : "Stop_Exit", "stop", k->stop, 1);
          num(cand ? "Target_1" : "Sell_Target_1", "t1", k->t1, 1);
          num(cand ? "Target_2" : "Sell_Target_2", "t2", k->t2, 1);
          num("Reward_Risk", "reward_risk", k->reward_risk, 1); num("Float_Shares", "float_shares", k->float_shares, 1);
          num("Short_Percent_Of_Float", "short_float", k->short_float, 1);
          k->warnings = t.get(i, "Warnings"); k->reasons = t.get(i, "Reasons");
          k->tags = groups.tags(k->ticker, k->company);
          k->time_us = us;
          k->event_id = osaid::learn_pick(at<Run>(rn).event_id, k->list, (int)k->rank, k->ticker);
          if(k->list == "top10") { at<Run>(rn).top10++; if(k->rank == 1) at<Run>(rn).first_pick = k->ticker; }
          else if(cand) at<Run>(rn).candidates++;
          else at<Run>(rn).phase_picks++;
          std::string tk = k->ticker, lst = k->list;
          int pn = add(std::move(k), rn);
          auto &m = run_picks[rn];
          bool session_list = lst.rfind("top10_", 0) == 0;
          if(!m.count(tk) || session_list || (lst == "top10" && at<ListPick>(m[tk]).list == "candidates")) m[tk] = pn;
        }
      }
    }
  }

  // The run live at a time in its session (-1 = none yet)
  int run_at(int64_t us) {
    int si = session_at(us), best = -1;
    for(int rn : runs) {
      auto &r = at<Run>(rn);
      if(r.time_us > us) break;
      if(session_at(r.time_us) == si) best = rn;
    }
    return best;
  }

  // A decision placed under its run (or session); the run's first decision on a ticker carries the run's decision id
  int add_decision(std::unique_ptr<Decision> d) {
    int si = session_at(d->time_us);
    int rn = run_at(d->time_us);
    std::string stamp = rn >= 0 ? at<Run>(rn).stamp : "";
    d->event_id = osaid::learn_session(day, SESSIONS[si]) + ":decision:" + d->ticker + ":" + d->account + ":" +
                  d->outcome + ":" + hhmmss(d->time_us);
    if(rn >= 0) {
      d->run = ref(rn);
      std::string alias = osaid::learn_decision(day, SESSIONS[si], stamp, d->ticker);
      if(run_decided.insert(alias).second) d->alias = alias;
      auto &m = run_picks[rn];
      auto it = m.find(d->ticker);
      if(it != m.end()) d->pick = ref(it->second);
    }
    add_tags(d->tags, groups.tags(d->ticker));
    std::string key = d->account + "|" + d->ticker;
    bool tk = d->outcome == "taken";
    int n = add(std::move(d), rn >= 0 ? rn : session_node[si]);
    decisions.push_back(n);
    if(tk) taken[key].push_back(n);
    return n;
  }

  int account(const std::string &name, const std::string &ledger) {
    auto it = accounts.find(name);
    if(it != accounts.end()) {
      auto &a = at<AccountDay>(it->second);
      if(a.ledger.find(ledger) == std::string::npos) a.ledger += (a.ledger.empty() ? "" : ", ") + ledger;
      return it->second;
    }
    auto a = std::make_unique<AccountDay>();
    a->account = name; a->ledger = ledger;
    a->event_id = osaid::learn_account(day, name); a->time_us = day_at(day, 0, 0);
    return accounts[name] = add(std::move(a), day_node);
  }

  // ---- the ledgers ----
  void read_ledger(const std::string &acct, const std::string &path, std::map<std::string, std::map<std::string, int>> &refused) {
    std::string rel = fs::relative(path, p.data).string();
    int an = account(acct, rel);
    std::map<std::string, json> modes;      // ticker -> its last entry_mode line
    for(auto &e : read_jsonl(path)) {
      std::string ev = jstr(e, "event"), tk = jstr(e, "ticker");
      int64_t us = et_us(jstr(e, "time"));
      auto &a = at<AccountDay>(an);
      if(ev == "start_of_day" && !e.contains("night")) a.start_settled = jnum(e, "settled_cash");
      else if(ev == "cash") {
        a.settled = jnum(e, "settled"); a.unsettled = jnum(e, "unsettled"); a.spendable = jnum(e, "spendable");
        a.bought_today = jnum(e, "bought_today"); a.sold_today = jnum(e, "sold_today");
        if(a.start_settled == 0) a.start_settled = jnum(e, "start_settled");
      } else if(ev == "goal") {
        a.period = jstr(e, "period"); a.goal_amount = jnum(e, "goal_amount"); a.day_target = jnum(e, "day_target");
        a.period_pnl = jnum(e, "period_pnl"); a.today_pnl = jnum(e, "today_pnl");
        a.risk_per_trade = jnum(e, "risk_per_trade"); a.entries_today = (int64_t)jnum(e, "entries_today");
        a.entries_left = (int64_t)jnum(e, "entries_left");
      } else if(ev == "entry_mode") modes[tk] = e;
      else if(ev == "entry_levels") {
        auto d = std::make_unique<Decision>();
        d->account = acct; d->ticker = tk; d->outcome = "taken"; d->time_us = us; d->last_us = us;
        d->src = rel;
        d->entry_type = jstr(e, "entry_type"); d->model = jstr(e, "model");
        const json &lv = jobj(e, "levels");
        d->buy = jnum(lv, "Buy_Start"); d->add = jnum(lv, "Add_Price"); d->stop = jnum(lv, "Stop_Exit");
        d->t1 = jnum(lv, "Sell_Target_1"); d->t2 = jnum(lv, "Sell_Target_2"); d->reward_risk = jnum(lv, "Reward_Risk");
        d->toxicity = (int64_t)jnum(e, "toxicity"); d->toxicity_reasons = jstr(e, "toxicity_reasons");
        d->session_only = jstr(e, "session_only");
        d->patterns = jstr(jobj(e, "patterns"), "Pattern_Names");
        auto m = modes.find(tk);
        if(m != modes.end()) { d->mode = jstr(m->second, "mode"); d->reads = jobj(m->second, "reads").dump(); modes.erase(m); }
        add_decision(std::move(d));
        a.decisions++;
      } else if(ev == "entry_rechecked") {
        auto it = taken.find(acct + "|" + tk);
        if(it != taken.end()) {
          auto &d = at<Decision>(it->second.back());
          d.step = jstr(e, "step");
          d.reason += (d.reason.empty() ? "" : "; ") + std::string("rechecked: ") + jstr(e, "reason");
        }
      } else if(ev == "refused") {
        std::string k = tk + "\t" + jstr(e, "reason");
        auto &r = refused[acct];
        auto it = r.find(k);
        if(it == r.end()) {
          auto d = std::make_unique<Decision>();
          d->account = acct; d->ticker = tk; d->outcome = "refused"; d->time_us = us; d->last_us = us; d->src = rel;
          d->reason = jstr(e, "reason"); d->step = jstr(e, "step"); d->rule = "ledger";
          d->toxicity = (int64_t)jnum(e, "toxicity"); d->toxicity_reasons = jstr(e, "toxicity_reasons");
          nodes.push_back(Node()); nodes.back().o = std::move(d);   // held aside: added only when the journal lacks the account
          r[k] = (int)nodes.size() - 1;
        } else {
          auto &d = at<Decision>(it->second);
          d.repeats++; d.last_us = us;
        }
      } else if(ev == "placed") {
        const json &in = jobj(e, "intent");
        std::string coid = jstr(in, "client_order_id");
        std::string key = acct + "|" + coid;
        auto it = orders.find(key);
        int on;
        if(it == orders.end()) {
          auto o = std::make_unique<Order>();
          o->account = acct; o->ticker = jstr(in, "ticker"); o->client_order_id = coid; o->time_us = us; o->src = rel;
          o->event_id = osaid::learn_order(day, acct, coid);
          on = orders[key] = add(std::move(o), session_node[session_at(us)]);
          a.orders++;
        } else on = it->second;
        auto &o = at<Order>(on);
        o.order_id = jstr(e, "order_id"); o.combo_order_id = jstr(e, "combo_order_id"); o.slot = jstr(e, "slot");
        o.side = jstr(in, "side"); o.leg = jstr(in, "leg"); o.purpose = jstr(in, "purpose");
        o.order_type = jstr(in, "order_type"); o.qty = jnum(in, "quantity"); o.limit_price = jnum(in, "limit_price");
        o.stop_price = jnum(in, "stop_price"); o.version = (int64_t)jnum(e, "version");
        o.history.push_back(newsdb::et_hhmm(us) + " placed v" + std::to_string(o.version));
        auto dt = taken.find(acct + "|" + o.ticker);
        if(dt != taken.end() && o.decision.empty()) {
          int dn = dt->second.back();
          for(int x : dt->second) if(at<Decision>(x).time_us <= us) dn = x;
          o.decision = ref(dn);
          move(on, dn);
          at<Decision>(dn).orders.push_back(o.event_id);
        }
      } else if(ev == "status") {
        std::string coid = jstr(e, "client_order_id"), key = acct + "|" + coid;
        auto it = orders.find(key);
        int on;
        if(it == orders.end()) {                  // an order placed on an earlier day
          auto o = std::make_unique<Order>();
          o->account = acct; o->ticker = tk; o->client_order_id = coid; o->time_us = us; o->src = rel;
          o->purpose = "carried"; o->side = coid.find('x') != std::string::npos ? "SELL" : "BUY";
          o->event_id = osaid::learn_order(day, acct, coid);
          on = orders[key] = add(std::move(o), session_node[session_at(us)]);
          a.orders++;
        } else on = it->second;
        auto &o = at<Order>(on);
        double fq = jnum(e, "filled_qty"), fp = jnum(e, "filled_price");
        std::string st = jstr(e, "status");
        if(st != o.status || fq != o.filled_qty) {
          char b[96];
          snprintf(b, sizeof(b), " %s %.0f@%s", st.c_str(), fq, px(fp).c_str());
          o.history.push_back(newsdb::et_hhmm(us) + b);
        }
        o.status = st;
        if(fq > o.filled_qty + 1e-9) {
          double dq = fq - o.filled_qty;
          double price = fp > 0 ? fp : o.limit_price;
          auto f = std::make_unique<Fill>();
          f->account = acct; f->ticker = o.ticker; f->side = o.side; f->purpose = o.purpose; f->qty = dq;
          f->price = price; f->time_us = us; f->src = rel; f->order = ref(on);
          f->event_id = o.event_id + ":fill:" + std::to_string(o.fills.size() + 1);
          o.fills.push_back(f->event_id);
          std::string side = o.side;
          int fn = add(std::move(f), on);
          fills[acct + "|" + at<Order>(on).ticker].push_back({us, side, dq, price, fn});
          at<Order>(on).filled_qty = fq; at<Order>(on).filled_price = fp;
          a.fills++;
        }
      } else if(ev == "cancel_requested" || ev == "entry_expired") {
        std::string coid = jstr(e, "client_order_id");
        int on = -1;
        if(!coid.empty() && orders.count(acct + "|" + coid)) on = orders[acct + "|" + coid];
        else {                                     // entry_expired names the leg: the ticker's last order on it
          for(auto &kv : orders) {
            auto &o = at<Order>(kv.second);
            if(o.account == acct && o.ticker == tk && o.leg == jstr(e, "leg")) on = kv.second;
          }
        }
        if(on >= 0) {
          auto &o = at<Order>(on);
          o.cancel_reason = jstr(e, "reason");
          if(ev == "entry_expired") o.ttl_min = (int64_t)jnum(e, "ttl_min");
          o.history.push_back(newsdb::et_hhmm(us) + " " + ev + ": " + o.cancel_reason);
        }
      } else if(ev == "plan_exit") plan_exit[acct + "|" + tk] = jstr(e, "reason");
    }
  }

  void read_ledgers() {
    std::map<std::string, std::map<std::string, int>> refused;
    auto scan = [&](const std::string &root, const std::string &prefix) {
      std::error_code ec;
      if(!fs::is_directory(root, ec)) return;
      std::vector<fs::path> apis;
      for(auto &a : fs::directory_iterator(root, ec)) if(a.is_directory()) apis.push_back(a.path());
      std::sort(apis.begin(), apis.end());
      for(auto &api : apis) {
        std::vector<fs::path> modes;
        for(auto &m : fs::directory_iterator(api, ec)) if(m.is_directory()) modes.push_back(m.path());
        std::sort(modes.begin(), modes.end());
        for(auto &m : modes) {
          std::string mode = m.filename().string();
          std::string acct = prefix.empty() ? mode : prefix;
          for(const std::string &f : {m.string() + "/" + day + ".jsonl", m.string() + "/night/" + day + ".jsonl"})
            if(fs::exists(f)) read_ledger(acct, f, refused);
        }
      }
    };
    scan(p.data + "/trading", "");
    std::error_code ec;
    if(fs::is_directory(p.data + "/cores", ec)) {
      std::vector<fs::path> cores;
      for(auto &c : fs::directory_iterator(p.data + "/cores", ec)) if(c.is_directory()) cores.push_back(c.path());
      std::sort(cores.begin(), cores.end());
      for(auto &c : cores) scan(c.string() + "/trading", "core:" + c.filename().string());
    }
    // refusals: the journal's (collapsed, followed up) for the accounts it has; the ledger's for the others
    json rj = read_json(p.data + "/db/journal/refusals/" + day + ".json");
    std::set<std::string> journal_accounts;
    if(rj.is_object() && rj.contains("refusals") && rj["refusals"].is_array()) {
      for(auto &r : rj["refusals"]) {
        auto d = std::make_unique<Decision>();
        d->account = jstr(r, "account"); d->ticker = jstr(r, "ticker"); d->outcome = "refused";
        d->time_us = et_us(jstr(r, "time")); d->last_us = et_us(jstr(r, "last_time"));
        d->src = "db/journal/refusals/" + day + ".json";
        d->rule = jstr(r, "rule"); d->reason = jstr(r, "reason"); d->repeats = (int64_t)jnum(r, "times", 1);
        const json &lv = jobj(r, "levels").empty() ? jobj(r, "list_levels") : jobj(r, "levels");
        d->stop = jnum(lv, "Stop_Exit"); d->t1 = jnum(lv, "Sell_Target_1"); d->t2 = jnum(lv, "Sell_Target_2");
        d->buy = jnum(lv, "Buy_Start");
        const json &f = jobj(r, "follow");
        d->after_max_up_pct = jnum(f, "max_up_pct"); d->after_max_down_pct = jnum(f, "max_down_pct");
        d->after_last_pct = jnum(f, "last_pct"); d->verdict = jstr(f, "verdict");
        journal_accounts.insert(d->account);
        if(d->time_us && accounts.count(d->account)) at<AccountDay>(accounts[d->account]).decisions++;
        if(d->time_us) add_decision(std::move(d));
      }
    }
    for(auto &acct : refused) {
      if(journal_accounts.count(acct.first)) continue;
      for(auto &kv : acct.second) {
        std::unique_ptr<Object> o = std::move(nodes[kv.second].o);
        std::unique_ptr<Decision> d((Decision *)o.release());
        at<AccountDay>(accounts[acct.first]).decisions++;
        add_decision(std::move(d));
      }
    }
    // the held-aside ledger refusals that were not used leave empty nodes: drop them from the tree walk (no parent)
    // missed: list picks no account entered
    json mj = read_json(p.data + "/db/journal/missed/" + day + ".json");
    if(mj.is_object() && mj.contains("picks") && mj["picks"].is_array()) {
      std::set<std::string> entered;
      for(auto &kv : taken) entered.insert(kv.first.substr(kv.first.find('|') + 1));
      for(auto &pk : mj["picks"]) {
        std::string tk = jstr(pk, "ticker"), phase = jstr(pk, "phase");
        if(tk.empty() || entered.count(tk)) continue;
        int si = phase == "night" ? 0 : phase == "pre" ? 1 : phase == "post" ? 3 : 2;
        auto d = std::make_unique<Decision>();
        d->account = "list"; d->ticker = tk; d->outcome = "missed";
        d->time_us = day_at(day, SESSION_START[si] / 60, SESSION_START[si] % 60);
        d->src = "db/journal/missed/" + day + ".json";
        d->step = jstr(pk, "session"); d->list_outcome = jstr(pk, "list_outcome"); d->list_why = jstr(pk, "list_why");
        d->list_net_pct = jnum(pk, "list_net_pct") * 100;
        if(pk.contains("reasons") && pk["reasons"].is_array())
          for(auto &r : pk["reasons"]) d->refused_by.push_back(jstr(r, "account") + " " + jstr(r, "rule") + " (" + jstr(r, "verdict") + ")");
        d->reason = "rank " + jstr(pk, "rank") + " of the " + phase + " list";
        add_decision(std::move(d));
      }
    }
  }

  // ---- trades: each account's fills walked flat to flat ----
  void build_trades(std::map<std::string, json> &losses) {
    std::map<std::string, int> count;
    for(auto &kv : fills) {
      std::string acct = kv.first.substr(0, kv.first.find('|')), tk = kv.first.substr(kv.first.find('|') + 1);
      auto v = kv.second;
      std::stable_sort(v.begin(), v.end(), [](const Fl &a, const Fl &b) { return a.us < b.us; });
      double pos = 0;
      std::vector<Fl> cur;
      auto close = [&](bool open) {
        if(cur.empty()) return;
        double bq = 0, bv = 0, sq = 0, sv = 0;
        for(auto &f : cur) (f.side == "BUY" ? bq : sq) += f.qty, (f.side == "BUY" ? bv : sv) += f.qty * f.price;
        auto t = std::make_unique<Trade>();
        t->account = acct; t->ticker = tk; t->shares = bq; t->avg_buy = bq ? bv / bq : 0; t->avg_sell = sq ? sv / sq : 0;
        t->cost = bv; t->pnl = sv - t->avg_buy * sq; t->pnl_pct = t->avg_buy && sq ? (t->avg_sell / t->avg_buy - 1) * 100 : 0;
        t->entry_us = cur.front().us; t->exit_us = open ? 0 : cur.back().us; t->open = open; t->time_us = t->entry_us;
        int n = ++count[acct + "|" + tk];
        t->event_id = osaid::learn_trade(day, acct, tk, n);
        int last_sell = -1;
        for(auto &f : cur) { t->fills.push_back(nodes[f.fill].o->event_id); if(f.side != "BUY") last_sell = f.fill; }
        if(last_sell >= 0) {                     // the exit: the last sell's order
          auto &o = at<Order>(by_id[at<Fill>(last_sell).order.id]);
          t->exit_reason = o.order_type == "STOP_LOSS" || o.order_type == "STOP" ? "stop" : o.purpose;
          auto pe = plan_exit.find(acct + "|" + tk);
          if(pe != plan_exit.end()) t->exit_reason += " (" + pe->second + ")";
        }
        int first_buy = cur.front().fill;
        auto &bo = at<Order>(by_id[at<Fill>(first_buy).order.id]);
        int parent = session_node[session_at(t->entry_us)];
        if(!bo.decision.empty()) {
          int dn = by_id[bo.decision.id];
          auto &d = at<Decision>(dn);
          t->decision = ref(dn); t->entry_type = d.entry_type.empty() ? d.model : d.entry_type;
          t->plan_buy = d.buy; t->plan_stop = d.stop; t->plan_t1 = d.t1; t->plan_t2 = d.t2;
          parent = dn;
        }
        int tn = add(std::move(t), parent);
        if(!at<Trade>(tn).decision.empty()) at<Decision>(by_id[at<Trade>(tn).decision.id]).trade = ref(tn);
        trades.push_back(tn);
        cur.clear();
      };
      for(auto &f : v) {
        if(f.side != "BUY" && pos <= 1e-9) continue;     // a sell of shares bought on an earlier day
        cur.push_back(f);
        pos += f.side == "BUY" ? f.qty : -f.qty;
        if(pos <= 1e-9) { pos = 0; close(false); }
      }
      close(true);
    }
    // loss reviews: the last version of each id, on the account's last losing trade in the ticker (or a trade made from
    // the review when the ledgers do not have it)
    std::set<int> reviewed;
    for(auto &kv : losses) {
      json &r = kv.second;
      std::string acct = jstr(r, "account"), tk = jstr(r, "ticker");
      int tn = -1;
      for(int x : trades) {
        auto &t = at<Trade>(x);
        if(t.account == acct && t.ticker == tk && !t.open && !reviewed.count(x) && (tn < 0 || t.pnl < at<Trade>(tn).pnl)) tn = x;
      }
      if(tn < 0) {
        auto t = std::make_unique<Trade>();
        t->account = acct; t->ticker = tk; t->shares = jnum(r, "shares"); t->avg_buy = jnum(r, "avg_buy");
        t->avg_sell = jnum(r, "avg_sell"); t->cost = jnum(r, "cost"); t->pnl = jnum(r, "pnl"); t->pnl_pct = jnum(r, "pnl_pct");
        int64_t e0 = 0, x1 = 0;
        if(r.contains("entries") && r["entries"].is_array() && !r["entries"].empty()) e0 = et_us(jstr(r["entries"][0], "time"));
        if(r.contains("exits") && r["exits"].is_array() && !r["exits"].empty()) x1 = et_us(jstr(r["exits"].back(), "time"));
        t->entry_us = t->time_us = e0 ? e0 : day_at(day, 9, 30); t->exit_us = x1;
        t->event_id = osaid::learn_trade(day, acct, tk, ++count[acct + "|" + tk]);
        t->src = "journal/losses/" + day + ".jsonl";
        int parent = session_node[session_at(t->entry_us)];
        auto dt = taken.find(acct + "|" + tk);
        if(dt != taken.end()) { parent = dt->second.back(); t->decision = ref(parent); }
        tn = add(std::move(t), parent);
        if(!at<Trade>(tn).decision.empty()) at<Decision>(parent).trade = ref(tn);
        trades.push_back(tn);
      }
      reviewed.insert(tn);
      auto &t = at<Trade>(tn);
      t.entry_type = jstr(r, "entry_type").empty() ? t.entry_type : jstr(r, "entry_type");
      t.exit_reason = jstr(r, "exit_reason").empty() ? t.exit_reason : jstr(r, "exit_reason");
      t.max_position_dollars = jnum(r, "max_position_dollars");
      const json &plan = jobj(r, "plan");
      if(!plan.empty()) { t.plan_buy = jnum(plan, "buy"); t.plan_stop = jnum(plan, "stop"); t.plan_t1 = jnum(plan, "t1"); t.plan_t2 = jnum(plan, "t2"); }
      auto l = std::make_unique<LossReview>();
      l->review_id = jstr(r, "id"); l->account = acct; l->ticker = tk; l->entry_type = jstr(r, "entry_type");
      l->session = jstr(r, "session"); l->exit_reason = jstr(r, "exit_reason"); l->pnl = jnum(r, "pnl");
      l->pnl_pct = jnum(r, "pnl_pct"); l->time_us = t.exit_us ? t.exit_us : t.entry_us;
      l->src = "journal/losses/" + day + ".jsonl";
      if(r.contains("likely_cause") && r["likely_cause"].is_array())
        for(auto &c : r["likely_cause"]) if(c.is_string()) l->likely_cause.push_back(c.get<std::string>());
      const json &te = jobj(r, "tech_entry");
      double vw = jnum(te, "vwap"), pr = jnum(te, "price");
      auto &lna = l->missing;              // what the review did not have: NaN (an i64 keeps 0), named on the list
      if(vw > 0 && pr > 0) l->vwap_dist_pct = (pr / vw - 1) * 100; else mark_na(lna, "vwap_dist_pct", l->vwap_dist_pct);
      jnum_or_na(te, "rsi14_5m", l->rsi14, lna, "rsi14");
      jnum_or_na(te, "pct_from_hod", l->pct_from_hod, lna, "pct_from_hod");
      jnum_or_na(te, "macd_hist_5m", l->macd_hist, lna, "macd_hist");
      jnum_or_na(te, "rel_volume_1m", l->rel_volume, lna, "rel_volume");
      double x;
      if(jnum_known(jobj(r, "mtf_entry"), "align", x)) l->mtf_align = (int64_t)x; else mark_na(lna, "mtf_align");
      if(jnum_known(r, "toxicity", x)) l->toxicity = (int64_t)x; else mark_na(lna, "toxicity");
      l->htf_bias = jstr(jobj(jobj(r, "htf_entry"), "4h"), "bias");
      if(l->htf_bias.empty()) mark_na(lna, "htf_bias");
      const json &af = jobj(r, "after");
      jnum_or_na(af, "max_up_30m_pct", l->after_up_30m, lna, "after_up_30m");
      jnum_or_na(af, "max_down_30m_pct", l->after_down_30m, lna, "after_down_30m");
      jnum_or_na(af, "max_up_60m_pct", l->after_up_60m, lna, "after_up_60m");
      jnum_or_na(af, "max_up_close_pct", l->after_up_close, lna, "after_up_close");
      if(r.contains("patterns_entry") && r["patterns_entry"].is_array())
        for(auto &pt : r["patterns_entry"]) l->patterns_entry.push_back(jstr(pt, "name") + "@" + jstr(pt, "tf"));
      if(r.contains("news") && r["news"].is_array())
        for(auto &n : r["news"]) {
          std::string id = jstr(n, "id"), tm = jstr(n, "time");
          if(!id.empty() && tm.size() >= 10) l->news.push_back(osaid::news_item(tm.substr(0, 10), id));
        }
      l->final_review = jnum(r, "final") ? 1 : 0;
      l->event_id = t.event_id + ":loss";
      l->trade = ref(tn);
      int ln = add(std::move(l), tn);
      t.loss_review = ref(ln);
      // the review's tech snapshot becomes the decision's (it is the trader's own read at the entry)
      if(!t.decision.empty() && !te.empty()) {
        int dn = by_id[t.decision.id];
        auto s = std::make_unique<SetupSnapshot>();
        s->ticker = tk; s->at = "entry"; s->source = "loss_review"; s->time_us = t.entry_us;
        auto &sna = s->missing;
        jnum_or_na(te, "price", s->price, sna, "price"); jnum_or_na(te, "vwap", s->vwap, sna, "vwap");
        s->vwap_dist_pct = at<LossReview>(ln).vwap_dist_pct;
        if(is_na(s->vwap_dist_pct)) mark_na(sna, "vwap_dist_pct");
        jnum_or_na(te, "ema9_5m", s->ema9, sna, "ema9"); jnum_or_na(te, "ema20_5m", s->ema20, sna, "ema20");
        jnum_or_na(te, "sma50_5m", s->sma50, sna, "sma50"); jnum_or_na(te, "ma200_5m", s->ma200, sna, "ma200");
        jnum_or_na(te, "macd_5m", s->macd, sna, "macd"); jnum_or_na(te, "macd_signal_5m", s->macd_signal, sna, "macd_signal");
        jnum_or_na(te, "macd_hist_5m", s->macd_hist, sna, "macd_hist");
        jnum_or_na(te, "macd_hist_slope3_5m", s->macd_slope, sna, "macd_slope");
        jnum_or_na(te, "rsi14_5m", s->rsi14, sna, "rsi14"); jnum_or_na(te, "psar_5m", s->psar, sna, "psar");
        s->psar_trend = jstr(te, "psar_trend_5m");
        if(s->psar_trend.empty()) mark_na(sna, "psar_trend");
        jnum_or_na(te, "rel_volume_1m", s->rvol, sna, "rvol"); jnum_or_na(te, "pct_from_hod", s->pct_from_hod, sna, "pct_from_hod");
        jnum_or_na(te, "pct_from_lod", s->pct_from_lod, sna, "pct_from_lod");
        jnum_or_na(te, "prior_close", s->prior_close, sna, "prior_close");
        jnum_or_na(te, "pct_from_prior_close", s->pct_from_prior_close, sna, "pct_from_prior_close");
        s->minute_of_day = minute_of_day(t.entry_us);
        s->event_id = nodes[dn].o->event_id + ":setup";
        if(!by_id.count(s->event_id)) { int sn = add(std::move(s), dn); at<Decision>(dn).snapshot = ref(sn); }
      }
    }
  }

  // ---- the market regime ----
  struct Regime { double change = 0, vwap = 0, low = 0; bool have = false; };
  std::map<std::string, Regime> regime;
  double spy_vs_vwap_at(int64_t us) {
    const auto &v = bars.of("SPY");
    int64_t from = day_at(day, 9, 30);
    if(us < from) return 0;
    double last = 0;
    for(auto &b : v) if(b.t * 1000000 <= us && b.t * 1000000 >= from) last = b.c;
    double vw = vwap_of(v, from, us);
    return vw > 0 && last > 0 ? (last / vw - 1) * 100 : 0;
  }
  // The snapshot's SPY vs VWAP: NaN when it is not known (before 09:30 or no SPY bar yet), named on its missing list
  void set_spy_vs_vwap(SetupSnapshot &s, int64_t us) {
    const auto &v = bars.of("SPY");
    int64_t from = day_at(day, 9, 30);
    double last = 0, vw = 0;
    if(us >= from) {
      for(auto &b : v) if(b.t * 1000000 <= us && b.t * 1000000 >= from) last = b.c;
      vw = vwap_of(v, from, us);
    }
    if(vw > 0 && last > 0) s.spy_vs_vwap_pct = (last / vw - 1) * 100;
    else mark_na(s.missing, "spy_vs_vwap_pct", s.spy_vs_vwap_pct);
  }
  void market() {
    auto &d = at<TradingDay>(day_node);
    int64_t open = day_at(day, 9, 30), close = day_at(day, 16, 0) - 1;
    for(const char *t : {"SPY", "QQQ", "SOXX"}) {
      const auto &v = bars.of(t);
      double pc = bars.prior_close(t), last = 0, low = 1e18;
      for(auto &b : v) if(b.t * 1000000 >= open && b.t * 1000000 <= close) { last = b.c; low = std::min(low, b.l); }
      Regime r;
      if(last > 0 && pc > 0) { r.have = true; r.change = (last / pc - 1) * 100; r.low = (low / pc - 1) * 100;
                               double vw = vwap_of(v, open, close); r.vwap = vw > 0 ? (last / vw - 1) * 100 : 0; }
      regime[t] = r;
    }
    d.spy_change_pct = regime["SPY"].change; d.qqq_change_pct = regime["QQQ"].change; d.soxx_change_pct = regime["SOXX"].change;
    d.spy_vs_vwap_pct = regime["SPY"].vwap; d.spy_low_pct = regime["SPY"].low;
    int up = 0, n = 0;
    for(auto &t : bars.tickers()) {
      const auto &v = bars.of(t);
      double o = 0, c = 0;
      for(auto &b : v) if(b.t * 1000000 >= open && b.t * 1000000 <= close) { if(o == 0) o = b.o; c = b.c; }
      if(o > 0) { n++; if(c > o) up++; }
    }
    d.breadth_n = n; d.breadth_up = n ? (double)up / n : 0;
    if(!regime["SPY"].have) d.regime = "unknown";
    else {
      double ch = d.spy_change_pct;
      d.regime = ch <= -2 || d.qqq_change_pct <= -2.5 || d.spy_low_pct <= -3 ? "crash_day" : ch <= -0.5 ? "down_day" :
                 ch >= 0.5 ? "up_day" : "flat_day";
      d.regime += d.spy_vs_vwap_pct >= 0 ? ",above_vwap" : ",below_vwap";
    }
    if(n) d.regime += d.breadth_up < 0.4 ? ",breadth_weak" : d.breadth_up > 0.6 ? ",breadth_strong" : ",breadth_mixed";
  }
  std::vector<std::string> regime_tags(int64_t us) {
    std::vector<std::string> t;
    auto &d = at<TradingDay>(day_node);
    if(d.regime.find("crash_day") != std::string::npos) t.push_back("regime:crash_day");
    if(d.regime.find("breadth_weak") != std::string::npos) t.push_back("regime:breadth_weak");
    if(d.regime.find("breadth_strong") != std::string::npos) t.push_back("regime:breadth_strong");
    if(regime["SPY"].have && minute_of_day(us) >= 570 && minute_of_day(us) < 960)
      t.push_back(spy_vs_vwap_at(us) >= 0 ? "regime:spy_above_vwap" : "regime:spy_below_vwap");
    return t;
  }

  // ---- snapshots, exit reviews, traps ----
  void snapshots() {
    for(int dn : decisions) {
      auto &d = at<Decision>(dn);
      add_tags(d.tags, regime_tags(d.time_us));
      // the news live at the decision: every item about the ticker published before it in the store days read
      // (the decision's day and the one before; no age cutoff), newest first
      auto it = news.find(d.ticker);
      std::string newest_rating;
      double age = -1;
      if(it != news.end())
        for(auto &h : it->second)
          if(h.us <= d.time_us) {
            if(age < 0) { age = (d.time_us - h.us) / 60e6; newest_rating = h.rating; }
            d.news.push_back(h.id);
          }
      if(!d.snapshot.empty()) {
        auto &s = at<SetupSnapshot>(by_id[d.snapshot.id]);
        s.news_rating = newest_rating; s.news_age_min = age; set_spy_vs_vwap(s, d.time_us);
        if(!d.pick.empty()) { auto &k = at<ListPick>(by_id[d.pick.id]); s.list = k.list; s.rank = k.rank; }
        continue;
      }
      auto s = std::make_unique<SetupSnapshot>();
      s->ticker = d.ticker; s->at = "entry"; s->time_us = d.time_us;
      snapshot_from_bars(*s, bars, day, d.time_us);
      s->news_rating = newest_rating; s->news_age_min = age; set_spy_vs_vwap(*s, d.time_us);
      if(!d.pick.empty()) { auto &k = at<ListPick>(by_id[d.pick.id]); s->list = k.list; s->rank = k.rank; }
      s->event_id = d.event_id + ":setup";
      int sn = add(std::move(s), dn);
      at<Decision>(dn).snapshot = ref(sn);
    }
  }

  // the minute of the regular-session low of a ticker (-1 = no bars)
  // the time (UTC seconds) of a ticker's regular-session low (0 = no bars)
  std::map<std::string, int64_t> low_time;
  int64_t low_sec(const std::string &t) {
    auto it = low_time.find(t);
    if(it != low_time.end()) return it->second;
    int64_t open = day_at(day, 9, 30), close = day_at(day, 16, 0) - 1, at = 0;
    double low = 0;
    for(auto &b : bars.of(t))
      if(b.t * 1000000 >= open && b.t * 1000000 <= close && (low == 0 || b.l < low)) { low = b.l; at = b.t; }
    return low_time[t] = at;
  }

  void exit_reviews() {
    int64_t day_end = day_at(day, 20, 0);
    std::set<std::string> day_tickers;
    for(int tn : trades) day_tickers.insert(at<Trade>(tn).ticker);
    for(int rn : runs) for(auto &kv : run_picks[rn]) day_tickers.insert(kv.first);
    for(int tn : trades) {
      auto &t = at<Trade>(tn);
      add_tags(t.tags, groups.tags(t.ticker));
      add_tags(t.tags, regime_tags(t.entry_us));
      if(t.open || !t.exit_us) continue;
      auto e = std::make_unique<ExitReview>();
      e->ticker = t.ticker; e->reason = t.exit_reason; e->sold_price = t.avg_sell; e->shares = t.shares;
      e->sold_us = t.exit_us; e->time_us = t.exit_us; e->trade = ref(tn); e->event_id = t.event_id + ":exit";
      const auto &v = bars.of(t.ticker);
      std::vector<osamkt::Bar> after, during;
      for(auto &b : v) {
        int64_t us = b.t * 1000000;
        if(us > t.exit_us && us <= day_end) after.push_back(b);
        if(us >= t.entry_us - 60000000 && us <= t.exit_us) during.push_back(b);
      }
      e->bars = (int64_t)(after.size() + during.size());
      double rh = 0;
      for(auto &b : during) rh = std::max(rh, b.h);
      for(auto &b : after) {
        int64_t dm = (b.t * 1000000 - t.exit_us) / 60000000;
        if(dm < 5) e->high_5m = std::max(e->high_5m, b.h);
        if(dm < 15) e->high_15m = std::max(e->high_15m, b.h);
        if(dm < 30) e->high_30m = std::max(e->high_30m, b.h);
        if(dm < 60) { e->high_60m = std::max(e->high_60m, b.h); rh = std::max(rh, b.h); }
        e->close = b.c;
      }
      e->run_high = rh;
      if(e->high_60m > 0) {
        e->left_dollars = (e->high_60m - t.avg_sell) * t.shares;
        e->left_pct = t.avg_sell > 0 ? (e->high_60m / t.avg_sell - 1) * 100 : 0;
      }
      if(rh > t.avg_buy && t.avg_buy > 0) e->kept_share = (t.avg_sell - t.avg_buy) / (rh - t.avg_buy);
      // alternative exits replayed on the bars from the entry
      std::vector<osamkt::Bar> from_entry;
      for(auto &b : v) if(b.t * 1000000 >= t.entry_us && b.t * 1000000 <= day_end) from_entry.push_back(b);
      std::vector<std::pair<std::string, double>> alts;
      auto add_alt = [&](const std::string &rule, double price) {
        if(price <= 0) return;
        double usd_ = (price - t.avg_buy) * t.shares;
        char b[160];
        snprintf(b, sizeof(b), "%s|%s|%.2f", rule.c_str(), px(price).c_str(), usd_);
        e->alt_exits.push_back(b);
        alts.push_back({rule, usd_});
      };
      add_alt("as traded", t.avg_sell);
      if(!from_entry.empty()) {
        add_alt("hold to the close", from_entry.back().c);
        if(t.plan_t2 > 0 && t.plan_stop > 0) {
          double xp = from_entry.back().c;
          for(auto &b : from_entry) { if(b.l <= t.plan_stop) { xp = t.plan_stop; break; } if(b.h >= t.plan_t2) { xp = t.plan_t2; break; } }
          add_alt("plan stop or T2", xp);
        }
        std::vector<double> cl;
        for(auto &b : from_entry) cl.push_back(b.c);
        auto e9 = ema(cl, 9);
        double xp = from_entry.back().c;
        for(size_t i = 5; i < cl.size(); i++) if(cl[i] < e9[i]) { xp = cl[i]; break; }
        add_alt("1m close under EMA9 (after 5 min)", xp);
        double hi = 0; xp = from_entry.back().c;
        for(auto &b : from_entry) { hi = std::max(hi, b.h); if(b.l <= hi * 0.97) { xp = hi * 0.97; break; } }
        add_alt("3% trailing stop", xp);
      }
      if(!alts.empty()) {
        auto best = std::max_element(alts.begin(), alts.end(), [](auto &a, auto &b) { return a.second < b.second; });
        e->best_alt = best->first + " " + usd(best->second);
      }
      // the exit snapshot
      auto s = std::make_unique<SetupSnapshot>();
      s->ticker = t.ticker; s->at = "exit"; s->time_us = t.exit_us;
      snapshot_from_bars(*s, bars, day, t.exit_us);
      set_spy_vs_vwap(*s, t.exit_us);
      s->event_id = t.event_id + ":exit:setup";
      // the trap measures (bots work the obvious levels): every one stored raw; the tags below are labels derived
      // from them with the cutoffs named in tag_rules, so they can be recomputed later with other rules
      {
        int64_t d4 = day_at(day, 4, 0), win_end = t.exit_us + 60 * 60000000LL;
        double sp = t.plan_stop > 0 ? t.plan_stop : t.avg_sell;
        t.atr14 = bars.atr14(t.ticker);
        double half = std::round(sp * 2) / 2;
        t.stop_to_half_dollar_pct = sp > 0 ? (sp - half) / sp * 100 : 0;
        t.stop_to_vwap_pct = s->vwap > 0 ? (sp / s->vwap - 1) * 100 : 0;
        double lod = 0;
        for(auto &b : v) if(b.t * 1000000 < t.entry_us && b.t * 1000000 >= d4) lod = lod == 0 ? b.l : std::min(lod, b.l);
        t.stop_to_prior_low_pct = lod > 0 ? (sp / lod - 1) * 100 : 0;
        // the sweep: the low from the entry to 60 min after the exit, its depth under the stop, the reclaim
        for(auto &b : v) {
          int64_t us = b.t * 1000000;
          if(us < t.entry_us || us > win_end) continue;
          if(t.sweep_low == 0 || b.l < t.sweep_low) { t.sweep_low = b.l; t.sweep_low_us = us; }
        }
        if(t.sweep_low > 0) {
          t.sweep_depth_usd = sp - t.sweep_low;
          t.sweep_depth_atr = t.atr14 > 0 ? t.sweep_depth_usd / t.atr14 : 0;
          for(auto &b : v) if(b.t * 1000000 > t.sweep_low_us && b.c > sp) { t.reclaim_sec = b.t - t.sweep_low_us / 1000000; break; }
        }
        if(t.plan_t1 > 0)
          for(auto &b : v) if(b.t * 1000000 > t.exit_us && b.h >= t.plan_t1) { t.t1_after_exit_sec = b.t - t.exit_us / 1000000; break; }
        // the group: every peer's regular-session low against this stock's
        int64_t my_low = low_sec(t.ticker);
        if(my_low > 0) {
          t.exit_vs_session_low_sec = t.exit_us / 1000000 - my_low;
          std::set<std::string> peers;
          for(auto &g : groups.tags(t.ticker))
            if(g.rfind("crowded:", 0) == 0) for(auto &x : groups.crowded[g.substr(8)]) peers.insert(x);
          if(peers.empty()) peers = day_tickers;
          t.group_sync_window_sec = 120;
          for(auto &x : peers) {
            if(x == t.ticker) continue;
            int64_t pl = low_sec(x);
            if(pl <= 0) continue;
            t.group_peers++;
            t.group_low_offsets.push_back(x + "|" + std::to_string(pl - my_low));
            if(std::llabs(pl - my_low) <= t.group_sync_window_sec) t.group_sync_count++;
          }
        }
        // the flush to VWAP: the entry's distance, the deepest point, the touch and the reclaim of the buy
        double vw0 = vwap_of(v, d4, t.entry_us);
        t.entry_vwap_dist_pct = vw0 > 0 ? (t.avg_buy / vw0 - 1) * 100 : 0;
        int64_t touch = 0;
        bool first = true;
        for(auto &b : v) {
          int64_t us = b.t * 1000000;
          if(us <= t.entry_us || us > t.exit_us + 30 * 60000000LL) continue;
          double vw = vwap_of(v, d4, us);
          if(vw <= 0) continue;
          double dd = (b.l / vw - 1) * 100;
          if(first || dd < t.deepest_vwap_dist_pct) t.deepest_vwap_dist_pct = dd;
          first = false;
          if(!touch && b.l <= vw) { touch = us; t.vwap_touch_sec = (us - t.entry_us) / 1000000; }
          else if(touch && t.vwap_reclaim_entry_sec < 0 && b.c > t.avg_buy) t.vwap_reclaim_entry_sec = (us - touch) / 1000000;
        }
        t.spy_vs_vwap_entry_pct = spy_vs_vwap_at(t.entry_us);
        t.spy_bars = (int64_t)bars.of("SPY").size();
        double spc = bars.prior_close("SPY"), spl = 0;
        for(auto &b : bars.of("SPY")) if(b.t * 1000000 <= t.entry_us) spl = b.c;
        t.spy_change_entry_pct = spc > 0 && spl > 0 ? (spl / spc - 1) * 100 : 0;
        // the labels
        t.tag_rules = "stopped_then_target: stop exit + T1 within 60 min after; obvious_stop_level: stop within 0.5% "
                      "of a half dollar, VWAP or the prior low; group_synchronized_low: stop exit within 300 s of the "
                      "session low + 2 peers within 120 s; flush_to_vwap: entry 3%+ over VWAP, touch, buy reclaimed "
                      "within 30 min of the touch";
        bool stopped = t.exit_reason.find("stop") != std::string::npos;
        if(stopped && t.t1_after_exit_sec >= 0 && t.t1_after_exit_sec <= 3600) {
          t.tags.push_back("trap:stopped_then_target");
          if(std::fabs(t.stop_to_half_dollar_pct) < 0.5 || (s->vwap > 0 && std::fabs(t.stop_to_vwap_pct) < 0.5) ||
             (lod > 0 && std::fabs(t.stop_to_prior_low_pct) < 0.5))
            t.tags.push_back("trap:obvious_stop_level");
        }
        if(stopped && my_low > 0 && std::llabs(t.exit_vs_session_low_sec) <= 300 && t.group_sync_count >= 2)
          t.tags.push_back("trap:group_synchronized_low");
        if(t.entry_vwap_dist_pct >= 3 && t.vwap_touch_sec >= 0 && t.vwap_reclaim_entry_sec >= 0 &&
           t.vwap_reclaim_entry_sec <= 1800)
          t.tags.push_back("trap:flush_to_vwap");
      }
      int sn = add(std::move(s), tn);
      e->snapshot = ref(sn);
      int en = add(std::move(e), tn);
      at<Trade>(tn).exit_review = ref(en);
      if(!at<Trade>(tn).decision.empty()) add_tags(at<Decision>(by_id[at<Trade>(tn).decision.id]).tags, at<Trade>(tn).tags);
    }
  }

  // ---- loss review: avoidance replay, one lesson, the nearest earlier losses ----
  // known: the setup terms the loss has (KNOWN_* bits). A term either side does not have is skipped.
  enum { KNOWN_VWAP = 1, KNOWN_RSI = 2, KNOWN_HOD = 4, KNOWN_ALIGN = 8 };
  struct PastLoss { std::string id, cause, entry_type; double vwap, rsi, hod, pnl; int64_t align; unsigned known; };
  // A body v2 review names what it did not have (missing). A v1 review (before 11/10) wrote 0 for it: there an exact
  // 0 counts as not known, as the avoidance rules always read pct_from_hod and mtf_align 0 (RSI 0 and VWAP distance 0
  // were the missing-value zeros the 11/09 evaluation measured)
  static unsigned loss_known(const LossReview &l) {
    unsigned k = 0;
    if(l.version() >= 2) {
      if(known(l.missing, "vwap_dist_pct", l.vwap_dist_pct)) k |= KNOWN_VWAP;
      if(known(l.missing, "rsi14", l.rsi14)) k |= KNOWN_RSI;
      if(known(l.missing, "pct_from_hod", l.pct_from_hod)) k |= KNOWN_HOD;
      if(!has(l.missing, "mtf_align")) k |= KNOWN_ALIGN;
    } else {
      if(l.vwap_dist_pct != 0) k |= KNOWN_VWAP;
      if(l.rsi14 != 0) k |= KNOWN_RSI;
      if(l.pct_from_hod != 0) k |= KNOWN_HOD;
      if(l.mtf_align != 0) k |= KNOWN_ALIGN;
    }
    return k;
  }
  // The setup distance: |VWAP distance|/5 + |RSI|/15 + |from the high|/5 + |alignment|/3 over the terms both losses
  // have, scaled to the four terms (sum x 4 / terms compared; no term in common: 4, one unit a term), + 1 for another
  // entry type + 1 for another first cause. With every term known it is the distance of before.
  static double loss_distance(const PastLoss &q, const PastLoss &l) {
    double sum = 0;
    int n = 0;
    unsigned both = q.known & l.known;
    if(both & KNOWN_VWAP) { sum += std::fabs(q.vwap - l.vwap) / 5; n++; }
    if(both & KNOWN_RSI) { sum += std::fabs(q.rsi - l.rsi) / 15; n++; }
    if(both & KNOWN_HOD) { sum += std::fabs(q.hod - l.hod) / 5; n++; }
    if(both & KNOWN_ALIGN) { sum += std::abs((int)(q.align - l.align)) / 3.0; n++; }
    return (n ? sum * 4 / n : 4.0) + (q.entry_type == l.entry_type ? 0 : 1) + (q.cause == l.cause ? 0 : 1);
  }
  static PastLoss past_loss(const LossReview &l, const std::string &cause) {
    return {l.event_id, cause, l.entry_type, l.vwap_dist_pct, l.rsi14, l.pct_from_hod, l.pnl, l.mtf_align, loss_known(l)};
  }
  std::vector<PastLoss> past;
  void load_past_losses() {          // every earlier day in the store (no lookback cutoff)
    std::vector<std::string> days;
    std::error_code ec;
    for(auto &y : fs::directory_iterator(p.out, ec)) {
      if(!y.is_directory() || y.path().filename().string().size() != 4) continue;
      for(auto &m : fs::directory_iterator(y.path(), ec))
        for(auto &d : fs::directory_iterator(m.path(), ec)) {
          std::string iso = y.path().filename().string() + "-" + m.path().filename().string() + "-" + d.path().filename().string();
          if(iso.size() == 10 && iso < day) days.push_back(iso);
        }
    }
    std::sort(days.begin(), days.end());
    for(auto &d : days) {
      LearnStore st;
      if(!st.open(day_dir(p.out, d), d, false)) continue;
      st.consistent([&]() {
        for(int64_t a : st.find_class(CLS_LOSS)) {
          auto o = st.read(a);
          if(!o) continue;
          auto &l = (LossReview &)*o;
          past.push_back(past_loss(l, l.likely_cause.empty() ? "" : l.likely_cause[0]));
        }
      });
    }
  }
  void loss_lessons() {
    std::vector<int> ls;
    for(int tn : trades) if(!at<Trade>(tn).loss_review.empty()) ls.push_back(by_id[at<Trade>(tn).loss_review.id]);
    std::sort(ls.begin(), ls.end(), [&](int a, int b) { return nodes[a].o->time_us < nodes[b].o->time_us; });
    for(int ln : ls) {
      auto &l = at<LossReview>(ln);
      auto &t = at<Trade>(by_id[l.trade.id]);
      double saved = -l.pnl;
      // every avoidance rule is replayed and stored with its measure, fired or not
      auto opt = [&](const std::string &rule, double measure, bool fired) {
        char b[96]; snprintf(b, sizeof(b), "|%.4g|%d|%.2f", measure, fired ? 1 : 0, saved);
        l.avoidance.push_back(rule + b);
      };
      double spy = spy_vs_vwap_at(t.entry_us);
      bool spy_in = regime["SPY"].have && minute_of_day(t.entry_us) >= 570 && minute_of_day(t.entry_us) < 960;
      opt("refuse entries more than 5% over VWAP", l.vwap_dist_pct, l.vwap_dist_pct > 5);
      opt("refuse entries with the 5m RSI at 75 or more", l.rsi14, l.rsi14 >= 75);
      // a measure the review did not have never fires (NaN compares false; mtf_align is on the missing list)
      opt("wait for a pullback: the entry was within 1% of the high", l.pct_from_hod, l.pct_from_hod > -1);
      opt("require the timeframes to line up (alignment 1 or less)", has(l.missing, "mtf_align") ? NA : (double)l.mtf_align,
          !has(l.missing, "mtf_align") && l.mtf_align <= 1);
      opt("skip longs while SPY is under its VWAP", spy_in ? spy : 0, spy_in && spy < 0);
      opt("refuse toxicity 50 or more", has(l.missing, "toxicity") ? NA : (double)l.toxicity, l.toxicity >= 50);
      opt("skip when the 4h bias is bearish", l.htf_bias == "bearish" ? -1 : l.htf_bias == "bullish" ? 1 : 0, l.htf_bias == "bearish");
      int crowded = 0;
      for(auto &tg : t.tags) if(tg.rfind("crowded:", 0) == 0 || tg.rfind("leveraged:", 0) == 0) crowded++;
      opt("half size in crowded / leveraged names", (double)crowded, crowded > 0);
      opt("skip the stop sweeps: stopped, then T1 within the hour", (double)t.t1_after_exit_sec,
          std::find(t.tags.begin(), t.tags.end(), "trap:stopped_then_target") != t.tags.end());
      std::string cause = l.likely_cause.empty() ? "" : l.likely_cause[0];
      std::string fired;
      for(auto &a : l.avoidance) {
        size_t p1 = a.find('|'), p2 = a.find('|', p1 + 1);
        if(a.substr(p2 + 1, 1) == "1") { fired = a.substr(0, p1); break; }
      }
      if(!fired.empty()) l.lesson = (char)toupper((unsigned char)fired[0]) + fired.substr(1) + ".";
      else if(cause.find("gap") != std::string::npos) l.lesson = "Extended-hours stops can gap: size for the gap.";
      else if(!cause.empty()) l.lesson = "Watch for this cause: " + cause + ".";
      else l.lesson = "No rule on record would have skipped it: the setup itself failed.";
      if(std::find(t.tags.begin(), t.tags.end(), "trap:stopped_then_target") != t.tags.end())
        l.lesson += " The stop sat where everyone's stop sits and the stock went on to the target.";
      // every earlier loss in the store, nearest first, with its distance (no count or distance cutoff)
      std::vector<std::pair<double, std::string>> near;
      PastLoss me = past_loss(l, cause);
      for(auto &q : past) {
        double dist = loss_distance(q, me);
        near.push_back({dist, q.id});
        if(!cause.empty() && q.cause == cause) { l.same_cause_count++; l.same_cause_pnl += q.pnl; }
      }
      std::sort(near.begin(), near.end());
      for(auto &n : near) {
        char b[32]; snprintf(b, sizeof(b), "%.4f", n.first);
        l.similar.push_back(n.second); l.similar_dist.push_back(b);
      }
      past.push_back(me);
    }
  }

  // ---- the 20:00 review's keep / stop and the counts ----
  void keepstop() {
    struct Acc { int64_t n = 0, w = 0, l = 0, saved = 0, cost = 0; double pnl = 0, left = 0; std::vector<std::string> ex; };
    std::map<std::string, Acc> subj;
    for(int tn : trades) {
      auto &t = at<Trade>(tn);
      if(t.open) continue;
      double left = t.exit_review.empty() ? 0 : at<ExitReview>(by_id[t.exit_review.id]).left_dollars;
      std::vector<std::string> keys = {"entry_type:" + (t.entry_type.empty() ? std::string("unknown") : t.entry_type),
                                       "exit_reason:" + t.exit_reason.substr(0, t.exit_reason.find_first_of(" ;(")),
                                       "account:" + t.account};
      for(auto &tg : t.tags) keys.push_back("tag:" + tg);
      for(auto &k : keys) {
        auto &a = subj[k];
        a.n++; a.pnl += t.pnl; a.left += left > 0 ? left : 0;
        if(t.pnl > 0) a.w++; else if(t.pnl < 0) a.l++;
        if(a.ex.size() < 5) a.ex.push_back(t.event_id);
      }
    }
    for(int dn : decisions) {
      auto &d = at<Decision>(dn);
      if(d.outcome != "refused") continue;
      auto &a = subj["rule:" + d.rule];
      a.n++;
      if(d.verdict == "saved") a.saved++; else if(d.verdict == "cost") a.cost++;
      if(a.ex.size() < 5) a.ex.push_back(d.event_id);
    }
    std::map<std::string, const json *> card;
    if(scorecard.is_object() && scorecard.contains("rules") && scorecard["rules"].is_array())
      for(auto &r : scorecard["rules"]) card["rule:" + jstr(r, "rule")] = &r;
    for(auto &kv : subj) {
      auto k = std::make_unique<KeepStop>();
      auto &a = kv.second;
      k->subject = kv.first; k->n = a.n; k->wins = a.w; k->losses = a.l; k->pnl = a.pnl;
      k->expectancy = a.n ? a.pnl / a.n : 0; k->left_dollars = a.left; k->saved = a.saved; k->cost = a.cost;
      if(kv.first.rfind("rule:", 0) == 0) {
        k->verdict = a.saved > a.cost ? "keep" : a.cost > a.saved ? "stop" : "watch";
        auto c = card.find(kv.first);
        if(c != card.end()) {
          k->to_date_refusals = (int64_t)jnum(*c->second, "refusals"); k->to_date_saved = (int64_t)jnum(*c->second, "saved");
          k->to_date_cost = (int64_t)jnum(*c->second, "cost"); k->to_date_right_pct = jnum(*c->second, "right_pct");
        }
      } else {
        k->verdict = a.pnl > 0 ? "keep" : a.pnl < 0 ? "stop" : "watch";
      }
      k->examples = a.ex;
      k->time_us = day_at(day, 20, 0);
      k->event_id = osaid::learn_keepstop(day, kv.first);
      add(std::move(k), day_node);
    }
  }

  void counts() {
    auto &d = at<TradingDay>(day_node);
    d.runs = (int64_t)runs.size();
    for(int rn : runs) { int si = session_at(at<Run>(rn).time_us); at<Session>(session_node[si]).runs++; }
    for(auto &n : nodes) {
      if(!n.o || n.parent < 0) continue;
      if(n.o->cls == CLS_PICK) { d.picks++; at<Session>(session_node[session_at(n.o->time_us)]).picks++; }
      if(n.o->cls == CLS_ORDER) d.orders++;
      if(n.o->cls == CLS_FILL) d.fills++;
    }
    for(int dn : decisions) {
      auto &x = at<Decision>(dn);
      auto &s = at<Session>(session_node[session_at(x.time_us)]);
      if(x.outcome == "taken") { d.taken++; s.taken++; }
      else if(x.outcome == "refused") { d.refused++; s.refused++; }
      else { d.missed++; s.missed++; }
    }
    double worst = 0;
    for(int tn : trades) {
      auto &t = at<Trade>(tn);
      auto &s = at<Session>(session_node[session_at(t.entry_us)]);
      d.trades++; s.trades++; d.pnl += t.pnl; s.pnl += t.pnl;
      if(t.pnl > 0) { d.wins++; s.wins++; } else if(t.pnl < 0) { d.losses++; s.losses++; }
      if(!t.exit_review.empty()) { double l = at<ExitReview>(by_id[t.exit_review.id]).left_dollars; if(l > 0) d.left_on_table += l; }
      if(accounts.count(t.account)) {
        auto &a = at<AccountDay>(accounts[t.account]);
        a.trades++; a.pnl += t.pnl; if(t.pnl > 0) a.wins++; else if(t.pnl < 0) a.losses++;
      }
      if(!t.loss_review.empty() && t.pnl < worst) { worst = t.pnl; d.lesson = at<LossReview>(by_id[t.loss_review.id]).lesson; }
    }
  }

  void build() {
    make_day();
    read_runs();
    read_ledgers();
    std::map<std::string, json> losses;
    for(auto &r : read_jsonl(p.data + "/journal/losses/" + day + ".jsonl")) losses[jstr(r, "id")] = r;   // last wins
    scorecard = read_json(p.data + "/db/journal/scorecard.json");
    build_trades(losses);
    std::set<std::string> tickers;
    for(int dn : decisions) tickers.insert(at<Decision>(dn).ticker);
    load_news(p, day, tickers, news);
    market();
    snapshots();
    exit_reviews();
    load_past_losses();
    loss_lessons();
    keepstop();
    counts();
  }

  // Writes the tree in preorder (children in time order) into a fresh day database, then fixes the in-day references
  bool write(LearnStore &st, std::string &why) {
    std::map<std::string, int64_t> addr;
    int64_t sessions[5] = {0, 0, 0, 0, 0};
    std::vector<int> order;
    std::function<void(int)> walk = [&](int n) {
      order.push_back(n);
      auto k = nodes[n].kids;
      std::stable_sort(k.begin(), k.end(), [&](int a, int b) {
        int ca = nodes[a].o->cls, cb = nodes[b].o->cls;
        if(n == day_node && ca != cb) return ca < cb;      // the day: accounts, keep/stop, then the sessions
        return nodes[a].o->time_us < nodes[b].o->time_us;
      });
      for(int c : k) walk(c);
    };
    walk(day_node);
    uint8_t node = (uint8_t)st.node;
    for(int n : order) {
      Object &o = *nodes[n].o;
      o.node = node;
      o.narrative = narrate(o);
      int64_t parent = nodes[n].parent >= 0 ? addr[nodes[nodes[n].parent].o->event_id] : 0;
      int64_t a = st.append(o, parent);
      if(!a) { why = "write failed at " + o.event_id; return false; }
      addr[o.event_id] = a;
      if(o.cls == CLS_SESSION) sessions[session_index(((Session &)o).kind)] = a;
    }
    struct Fix : Visitor {
      std::map<std::string, int64_t> &addr; bool changed = false;
      explicit Fix(std::map<std::string, int64_t> &a) : addr(a) {}
      void i64(const char *, int64_t &) override {} void f64(const char *, double &) override {}
      void str(const char *, std::string &) override {} void strs(const char *, std::vector<std::string> &) override {}
      void f64s(const char *, std::vector<double> &) override {}   // the news DB's number lists (none here)
      void ref(const char *, Ref &r) override {
        if(r.empty()) return;
        auto it = addr.find(r.id);
        int64_t a = it == addr.end() ? 0 : it->second;
        if(a != r.addr) { r.addr = a; changed = true; }
      }
    };
    for(int n : order) {
      Fix f(addr);
      nodes[n].o->members(f);
      if(f.changed && !st.rewrite(*nodes[n].o)) { why = "reference fix failed at " + nodes[n].o->event_id; return false; }
    }
    st.set_root(addr[nodes[day_node].o->event_id], sessions);
    st.commit_batch();
    return true;
  }
};

// ----------------------------------------------------------- //
// Export / import (the news database's text format, FORMAT.md)
// ----------------------------------------------------------- //
static std::string esc_field(const std::string &s) {
  std::string o;
  for(char c : s) {
    switch(c) { case '\\': o += "\\\\"; break; case '\t': o += "\\t"; break; case '\n': o += "\\n"; break;
                case '\r': o += "\\r"; break; default: o += c; }
  }
  return o;
}
static std::string unesc_field(const std::string &s) {
  std::string o;
  for(size_t i = 0; i < s.size(); i++) {
    if(s[i] != '\\' || i + 1 >= s.size()) { o += s[i]; continue; }
    char n = s[++i];
    o += n == 't' ? '\t' : n == 'n' ? '\n' : n == 'r' ? '\r' : n;
  }
  return o;
}

static bool export_day(LearnStore &st, std::string &text, std::string *why = nullptr) {
  std::vector<std::unique_ptr<Object>> objs;
  bool bad = false;
  bool ok = st.consistent([&]() {
    objs.clear(); bad = false;
    std::vector<int64_t> addrs;
    st.walk([&](Object &o, int) { addrs.push_back(o.addr); });
    for(int64_t a : addrs) {
      auto x = st.read(a);
      if(!x) { bad = true; return; }
      objs.push_back(std::move(x));
    }
  });
  if(!ok) { if(why) *why = "the writer kept the day busy"; return false; }
  if(bad) { if(why) *why = "unreadable object"; return false; }
  LocalIds lids;
  for(size_t i = 0; i < objs.size(); i++) lids[objs[i]->addr] = (int64_t)i + 1;
  std::string body;
  for(size_t i = 0; i < objs.size(); i++) {
    Object &o = *objs[i];
    TextWriter w(lids);
    w.body_ver = o.version();               // an older object's export line stays as it was (Visitor::since)
    o.common(w);
    o.members(w);
    auto pr = lids.find(o.parent);
    body += std::string(class_name(o.cls)) + "\t" + std::to_string(i + 1) + "\t" + w.out + "\tparent=" +
            (pr != lids.end() ? std::to_string(pr->second) : std::string("-")) + "\t" + esc_field(o.narrative) + "\n";
  }
  std::string head = "#osa-learn-export 1 day=" + st.day + " objects=" + std::to_string(objs.size()) + "\n";
  Sha256 sha;
  sha.update(head); sha.update(body);
  text = head + body + "#checksum sha256=" + sha.hex() + " objects=" + std::to_string(objs.size()) + "\n";
  return true;
}

static bool inside(const std::string &path, const std::string &dir) {
  std::error_code ec;
  fs::path abs = fs::absolute(path).lexically_normal(), pre;
  for(auto &part : abs) {
    pre /= part;
    if(fs::is_symlink(fs::symlink_status(pre, ec)) && !fs::exists(pre, ec)) return false;
  }
  fs::path a = fs::weakly_canonical(abs, ec);
  if(ec) return false;
  fs::path d = fs::weakly_canonical(fs::absolute(dir), ec);
  if(ec || d.empty()) return false;
  auto m = std::mismatch(d.begin(), d.end(), a.begin(), a.end());
  return m.first == d.end() && a != d;
}

static bool public_path(const std::string &p) {
  std::vector<std::string> parts;
  for(auto &x : fs::absolute(p).lexically_normal()) parts.push_back(x.string());
  for(size_t i = 0; i < parts.size(); i++) {
    if(parts[i] == "screeners" || parts[i] == "profiles") return true;
    if(parts[i] == "data" && i + 1 < parts.size() && parts[i + 1] == "fam") return true;
  }
  return false;
}

// The export allow-list: only under the exports root (or OSA_LEARN_DB_TEST_EXPORTS in the tests)
static bool export_allowed(const std::string &path, const Paths &p, std::string &why) {
  if(public_path(path)) { why = path + " is under a folder the website uploads"; return false; }
  const char *t = getenv("OSA_LEARN_DB_TEST_EXPORTS");
  if(inside(path, p.exports) || (t && *t && inside(path, t))) return true;
  why = path + " is not under " + p.exports + " (the only place exports are written)";
  return false;
}

// Written once: an unchanged day is left alone, a changed day gets DD.v2.txt, DD.v3.txt ... beside it
static bool write_export(const std::string &text, const std::string &path, const Paths &p, std::string &written) {
  std::string why;
  if(!export_allowed(path, p, why)) { std::cerr << "osa_learn_db: refused: " << why << "\n"; return false; }
  std::error_code ec;
  fs::create_directories(fs::path(path).parent_path(), ec);
  std::string target = path;
  for(int v = 2; fs::exists(target); v++) {
    std::string old;
    read_file(target, old);
    if(old == text) { written = target; return true; }
    target = path.substr(0, path.size() - 4) + ".v" + std::to_string(v) + ".txt";
  }
  std::string tmp = target + ".tmp";
  { std::ofstream o(tmp, std::ios::binary); o << text; }
  if(!osaplat::durable_replace(tmp, target, fs::path(target).parent_path().string())) return false;
  written = target;
  return true;
}

static int import_day(const std::string &text, const std::string &day, const std::string &into, std::string &why) {
  std::istringstream in(text);
  std::string line, head, checksum;
  Sha256 sha;
  std::vector<std::string> lines;
  while(std::getline(in, line)) {
    if(line.rfind("#checksum ", 0) == 0) { checksum = line; break; }
    if(line.rfind("#osa-learn-export ", 0) == 0) head = line;
    sha.update(line + "\n");
    if(!line.empty() && line[0] != '#') lines.push_back(line);
  }
  if(head.find("day=" + day + " ") == std::string::npos) { why = "the export is not for " + day; return 2; }
  if(checksum.find("sha256=" + sha.hex() + " ") == std::string::npos) { why = "checksum mismatch: the export was changed"; return 2; }
  if(fs::exists(into + "/objects.gxd")) { why = into + " already holds a database"; return 2; }
  osaplat::ProcessLock lock;
  std::error_code ec;
  fs::create_directories(fs::path(into).parent_path(), ec);
  if(!lock.try_lock(into + ".import.lock")) { why = "another import holds " + into; return 2; }
  LearnStore st;
  if(!st.open(into, day, true)) { why = "cannot create " + into; return 2; }
  std::map<int64_t, std::string> ids;
  std::map<int64_t, int64_t> addrs;
  struct Row { std::string cls, members, refs, narrative; int64_t lid; };
  std::vector<Row> rows;
  for(auto &l : lines) {
    std::vector<std::string> f;
    size_t s = 0;
    for(int i = 0; i < 4; i++) { size_t t = l.find('\t', s); if(t == std::string::npos) break; f.push_back(l.substr(s, t - s)); s = t + 1; }
    f.push_back(l.substr(s));
    if(f.size() != 5) { why = "a line without 5 fields"; return 2; }
    Row r{f[0], f[2], f[3], unesc_field(f[4]), std::stoll(f[1])};
    auto m = newsdb::parse_members(r.members);
    ids[r.lid] = newsdb::unquote(m["event_id"]);
    rows.push_back(r);
  }
  std::vector<std::pair<int64_t, size_t>> fixups;
  int64_t root = 0, sessions[5] = {0, 0, 0, 0, 0};
  for(size_t i = 0; i < rows.size(); i++) {
    Row &r = rows[i];
    auto o = make_object(class_id(r.cls));
    if(!o) { why = "unknown class " + r.cls; return 2; }
    bool forward = false;
    try {
      TextReader tr(r.members, addrs, ids);
      o->common(tr); o->members(tr);
      o->body_ver = (uint16_t)tr.seen;      // the version the line's members show: an old day imports as it was
      forward = tr.forward;
    } catch(const std::exception &e) { why = "line " + std::to_string(r.lid) + ": " + e.what(); return 2; }
    o->narrative = r.narrative;
    int64_t parent = 0;
    if(r.refs.rfind("parent=", 0) == 0 && r.refs.substr(7) != "-") {
      auto pa = addrs.find(std::stoll(r.refs.substr(7)));
      if(pa == addrs.end()) { why = "parent after child at line " + std::to_string(r.lid); return 2; }
      parent = pa->second;
    }
    int64_t a = st.append(*o, parent);
    if(!a) { why = "write failed"; return 2; }
    addrs[r.lid] = a;
    if(forward) fixups.push_back({a, i});
    if(o->cls == CLS_DAY) root = a;
    if(o->cls == CLS_SESSION) { int si = session_index(((Session *)o.get())->kind); if(si >= 0) sessions[si] = a; }
  }
  for(auto &fx : fixups) {
    Row &r = rows[fx.second];
    auto o = make_object(class_id(r.cls));
    TextReader tr(r.members, addrs, ids);
    o->common(tr); o->members(tr);
    o->body_ver = (uint16_t)tr.seen;
    o->narrative = r.narrative;
    auto cur = st.read(fx.first);
    o->addr = fx.first;
    if(encode(*o) != encode(*cur)) st.rewrite(*o);
  }
  st.set_root(root, sessions);
  st.commit_batch();
  st.close();
  return 0;
}

static bool round_trip(const Paths &p, const std::string &day, std::string &text, std::string &why) {
  LearnStore st;
  if(!st.open(day_dir(p.out, day), day, false)) { why = "no database for " + day; return false; }
  if(!export_day(st, text, &why)) return false;
  st.close();
  std::string scratch = p.out + "/../roundtrip/" + day + "." + std::to_string(osaplat::pid());
  std::error_code ec;
  fs::remove_all(scratch, ec);
  std::string b;
  if(import_day(text, day, scratch, why)) { why = "import failed: " + why; fs::remove_all(scratch, ec); return false; }
  LearnStore st2;
  bool ok = st2.open(scratch, day, false) && export_day(st2, b, &why);
  std::string chk = ok ? st2.check() : "";
  st2.close();
  fs::remove_all(scratch, ec);
  if(!ok) return false;
  if(!chk.empty()) { why = "the imported copy fails --check: " + chk; return false; }
  if(text != b) { why = "the round trip is different"; return false; }
  return true;
}

// ----------------------------------------------------------- //
// Commands
// ----------------------------------------------------------- //
static int build_day(const Paths &p, const std::string &day, bool rebuild, json &rep) {
  std::string dir = day_dir(p.out, day);
  std::error_code ec;
  if(fs::exists(dir + "/objects.gxd")) {
    if(!rebuild) { rep["error"] = dir + " already holds the day (--rebuild replaces it)"; return 2; }
    fs::remove_all(dir, ec);
  }
  Builder b;
  b.p = p; b.day = day;
  if(!b.groups.load(p.groups)) std::cerr << "osa_learn_db: no groups file " << p.groups << ": no crowded / leveraged tags\n";
  b.bars.open(p.market, day);
  if(!b.bars.have_minute) std::cerr << "osa_learn_db: " << day << ": no minute bars in " << p.market << "\n";
  b.build();
  std::string tmp = dir + ".building";
  fs::remove_all(tmp, ec);
  {
    LearnStore st;
    if(!st.open(tmp, day, true)) { rep["error"] = "cannot create " + tmp; return 2; }
    st.node = node_id();
    std::string why;
    if(!b.write(st, why)) { rep["error"] = why; return 2; }
    st.close();
  }
  fs::create_directories(fs::path(dir).parent_path(), ec);
  fs::rename(tmp, dir, ec);
  if(ec) { rep["error"] = "rename: " + ec.message(); return 2; }
  std::map<std::string, int64_t> counts;
  for(auto &n : b.nodes) if(n.o && (n.parent >= 0 || n.o->cls == CLS_DAY)) counts[class_name(n.o->cls)]++;
  rep["day"] = day; rep["dir"] = dir; rep["objects"] = counts;
  return 0;
}

// The writing node (OSA_NODE_ID, else a hash of the host name), 1-255: the news database's rule
static uint8_t node_id() {
  const char *env = getenv("OSA_NODE_ID");
  int v = env ? atoi(env) : 0;
  if(v < 1 || v > 255) {
    uint32_t h = 2166136261u;
    for(char c : osaplat::host_name()) { h ^= (uint8_t)c; h *= 16777619u; }
    v = 1 + (int)(h % 255);
  }
  return (uint8_t)v;
}

static std::string iso_day(const std::string &s) { return s.size() == 10 && s[4] == '-' && s[7] == '-' ? s : ""; }

static void usage() {
  std::cout << "osa_learn_db: the learning object database (TradingDay > Session > Run > Decision ...)\n"
               "  --build FROM [TO] [--rebuild]     build days from the ledgers, journal, SIP archive, bars, news ids\n"
               "  --review DAY                      the 20:00 review: rebuild, check, round trip, export\n"
               "  --export DAY [--to FILE]          the text export (allow-list: the exports root)\n"
               "  --import DAY --from FILE --into DIR\n"
               "  --roundtrip DAY | --check DAY | --stats DAY | --dump DAY [--class NAME] [--ticker T]\n"
               "  --keys DAY                        every index entry (index, 40 key bytes hex, value) in index order\n"
               "  --repl-send | --repl-apply-spool IN --into DIR [--apply-secs N] | --repl-check DAY --into DIR\n"
               "                                    the replication root db/objrepl/learning (osa_dayrepl.h: one object a day)\n"
               "  --repl-similar DAY --repl-root R [--k N]   the days like DAY (learning/day/v1) from a root no process holds\n"
               "  options: --data DIR --market DIR --out DIR --exports DIR --groups FILE\n";
}

static volatile sig_atomic_t g_repl_stop = 0;
static void on_repl_signal(int) { g_repl_stop = 1; }

static osaoodb::DayOps learn_ops() {
  osaoodb::DayOps ops;
  ops.prog = "osa_learn_db";
  ops.export_text = [](const std::string &root, const std::string &day, std::string &text, std::string &why) {
    LearnStore st;
    if(!st.open(day_dir(root, day), day, false)) { why = "no database for " + day; return false; }
    return export_day(st, text, &why);
  };
  ops.import_text = [](const std::string &text, const std::string &day, const std::string &into, std::string &why) {
    return import_day(text, day, into, why);
  };
  // learning/day/v1 (plan section 2): the TradingDay's market as measured, 12 floats - SPY, QQQ, SOXX change %,
  // SPY vs its VWAP %, SPY low %, breadth up (0-1), the regime (up_day, down_day, crash_day, unknown) and VWAP side
  // (above, below). Days without a TradingDay root carry zeros with "unknown" set
  ops.day_vector = [](const std::string &root, const std::string &day) {
    std::vector<float> v(12, 0.0f);
    LearnStore st;
    bool ok = false;
    if(st.open(day_dir(root, day), day, false) && st.commit && st.commit->root) {
      std::unique_ptr<Object> r = st.read(st.commit->root);
      if(r && r->cls == CLS_DAY) {
        TradingDay &d = *(TradingDay *)r.get();
        v[0] = (float)d.spy_change_pct; v[1] = (float)d.qqq_change_pct; v[2] = (float)d.soxx_change_pct;
        v[3] = (float)d.spy_vs_vwap_pct; v[4] = (float)d.spy_low_pct; v[5] = (float)d.breadth_up;
        const char *rg[4] = {"up_day", "down_day", "crash_day", "unknown"};
        int ri = 3;
        for(int i = 0; i < 4; i++) if(d.regime.rfind(rg[i], 0) == 0) ri = i;
        v[6 + ri] = 1.0f;
        if(d.regime.find("above_vwap") != std::string::npos) v[10] = 1.0f;
        if(d.regime.find("below_vwap") != std::string::npos) v[11] = 1.0f;
        ok = true;
      }
    }
    if(!ok) v[9] = 1.0f;
    for(auto &x : v) if(!std::isfinite(x)) x = 0.0f;
    return v;
  };
  ops.index = "learn_day:days:V:28:12";
  return ops;
}

int main(int argc, char **argv) {
  setenv("TZ", "America/New_York", 1);
  tzset();
  Paths p;
  const char *od = getenv("OSA_DATA");
  const char *home = getenv("HOME");
  p.data = od && *od ? od : std::string(home ? home : ".") + "/osa_data";
  std::string mode, day, to, from_file, into, cls_filter, ticker_filter, to_file, repl_root, repl_conf;
  int apply_secs = 5;
  unsigned repl_k = 5;
  bool rebuild = false;
  std::vector<std::string> args(argv + 1, argv + argc);
  for(size_t i = 0; i < args.size(); i++) {
    const std::string &a = args[i];
    auto val = [&]() -> std::string { return i + 1 < args.size() ? args[++i] : std::string(); };
    auto opt_day = [&]() -> std::string { return i + 1 < args.size() && iso_day(args[i + 1]).size() ? args[++i] : std::string(); };
    if(a == "--build") { mode = "build"; day = val(); to = opt_day(); }
    else if(a == "--review" || a == "--export" || a == "--import" || a == "--roundtrip" || a == "--check" ||
            a == "--stats" || a == "--dump" || a == "--keys") { mode = a.substr(2); day = val(); }
    else if(a == "--rebuild") rebuild = true;
    else if(a == "--to") to_file = val();
    else if(a == "--from") from_file = val();
    else if(a == "--into") into = val();
    else if(a == "--class") cls_filter = val();
    else if(a == "--ticker") ticker_filter = val();
    else if(a == "--data") p.data = val();
    else if(a == "--market") p.market = val();
    else if(a == "--out") p.out = val();
    else if(a == "--exports") p.exports = val();
    else if(a == "--groups") p.groups = val();
    else if(a == "--repl-send") mode = a.substr(2);   // 11/19/2026: the replication root
    else if(a == "--repl-check") { mode = "repl-check"; day = val(); }
    else if(a == "--repl-similar") { mode = "repl-similar"; day = val(); }   // the days like DAY (learning/day/v1)
    else if(a == "--repl-apply-spool") { mode = "repl-apply-spool"; repl_root = val(); }   // one node per host
    else if(a == "--k") repl_k = (unsigned)std::max(1, atoi(val().c_str()));
    else if(a == "--repl-root") repl_root = val();
    else if(a == "--repl-conf") repl_conf = val();
    else if(a == "--apply-secs") apply_secs = std::max(1, atoi(val().c_str()));
    else { usage(); return a == "-h" || a == "--help" ? 0 : 2; }
  }
  if(mode == "repl-apply-spool") {
    if(repl_root.empty() || into.empty()) { usage(); return 2; }
    signal(SIGINT, on_repl_signal); signal(SIGTERM, on_repl_signal);
    return osaoodb::day_apply_spool(learn_ops(), repl_root, into, apply_secs, g_repl_stop);
  }
  if(mode == "repl-similar") {
    if(repl_root.empty()) { usage(); return 2; }
    return osaoodb::similar_days(learn_ops(), "learning", repl_root, repl_conf, "learn_day", day, repl_k);
  }
  if(mode == "repl-send" || mode == "repl-check") {
    if(p.out.empty()) p.out = p.data + "/var/osa_learn_db/oodb";
    if(mode == "repl-send") {                // the changed days to db/objrepl/learning (cron after the build, flock)
      osaoodb::ReplRoot r;
      r.log = [](const std::string &m) { std::cerr << m << "\n"; };
      if(!r.open(p.data, "learning", "", learn_ops().index)) { std::cerr << "osa_learn_db: no replication root: " << r.why() << "\n"; return r.failed() ? 1 : 0; }
      std::string why;
      int n = osaoodb::send_changed(r, p.out, learn_ops(), why);
      if(n < 0) { std::cerr << "osa_learn_db: --repl-send: " << why << "\n"; return 1; }
      std::cout << "osa_learn_db: " << n << " day(s) sent to " << r.root() << "\n";
      return r.errors() ? 1 : 0;
    }
    if(into.empty()) { usage(); return 2; }
    return osaoodb::check_day(learn_ops(), p.out, into, day);
  }
  if(mode.empty() || iso_day(day).empty()) { usage(); return 2; }
  if(p.market.empty()) p.market = p.data + "/var/osa_market";
  if(p.out.empty()) p.out = p.data + "/var/osa_learn_db/oodb";
  if(p.exports.empty()) p.exports = p.data + "/db/learning/export";
  if(p.groups.empty()) {
    std::error_code ec;
    fs::path exe = fs::canonical("/proc/self/exe", ec);
    p.groups = (exe.parent_path().parent_path() / "osa_learn_db" / "learn_groups.json").string();
  }

  osaplat::ProcessLock writer_lock;          // one writer (build / review / import) per database root
  if(mode == "build" || mode == "review" || mode == "import") {
    std::error_code ec;
    fs::create_directories(p.out, ec);
    if(!osarepl::lock_waiting_for_gxrepl([&]() { return writer_lock.try_lock(p.out + "/writer.lock"); }, p.out + "/writer.lock", "osa_learn_db")) { std::cerr << "osa_learn_db: " << osarepl::lock_busy_reason(p.out + "/writer.lock") << "\n"; return 2; }
  }
  if(mode == "build") {
    std::string last = to.empty() ? day : to;
    int rc = 0;
    json all = json::array();
    for(std::string d = day; d <= last; d = add_days(d, 1)) {
      json rep;
      int r = build_day(p, d, rebuild, rep);
      if(r) { rc = r; std::cerr << "osa_learn_db: " << d << ": " << rep.value("error", "failed") << "\n"; }
      all.push_back(rep);
    }
    std::cout << all.dump(1) << "\n";
    return rc;
  }
  if(mode == "review") {                      // the 20:00 review (osa_learn_db_review.sh)
    json rep;
    int r = build_day(p, day, true, rep);
    if(r) { std::cerr << "osa_learn_db: " << rep.value("error", "build failed") << "\n"; return r; }
    LearnStore st;
    std::string chk = st.open(day_dir(p.out, day), day, false) ? st.check() : "cannot open";
    st.close();
    if(!chk.empty()) { std::cerr << "osa_learn_db: --check: " << chk << "\n"; return 3; }
    std::string text, why, written;
    if(!round_trip(p, day, text, why)) { std::cerr << "osa_learn_db: round trip: " << why << "\n"; return 4; }
    if(!write_export(text, export_file(p, day), p, written)) return 5;
    rep["check"] = "sound"; rep["roundtrip"] = "identical"; rep["export"] = written; rep["export_bytes"] = text.size();
    std::cout << rep.dump(1) << "\n";
    return 0;
  }
  if(mode == "import") {
    if(from_file.empty() || into.empty()) { usage(); return 2; }
    const char *t = getenv("OSA_LEARN_DB_TEST_EXPORTS");
    if(!inside(into, p.out) && !inside(into, p.data + "/var/osa_learn_db") && !inside(into, p.data + "/db/learning/oodb") &&
       !(t && *t && inside(into, t))) {
      std::cerr << "osa_learn_db: refused: --into must be under " << p.out << " or db/learning/oodb\n";
      return 2;
    }
    std::string text, why;
    if(!read_file(from_file, text)) { std::cerr << "osa_learn_db: cannot read " << from_file << "\n"; return 2; }
    int r = import_day(text, day, into, why);
    if(r) std::cerr << "osa_learn_db: import: " << why << "\n";
    else std::cout << "imported " << day << " into " << into << "\n";
    return r;
  }
  if(mode == "roundtrip") {
    std::string text, why;
    if(!round_trip(p, day, text, why)) { std::cerr << "osa_learn_db: round trip: " << why << "\n"; return 1; }
    std::cout << "round trip " << day << ": identical (" << text.size() << " bytes)\n";
    return 0;
  }
  LearnStore st;
  if(!st.open(day_dir(p.out, day), day, false)) { std::cerr << "osa_learn_db: no database for " << day << "\n"; return 2; }
  if(mode == "check") {
    std::string why = st.check();
    std::cout << (why.empty() ? "sound" : why) << "\n";
    return why.empty() ? 0 : 1;
  }
  if(mode == "export") {
    std::string text, why, written;
    if(!export_day(st, text, &why)) { std::cerr << "osa_learn_db: export: " << why << "\n"; return 1; }
    if(!write_export(text, to_file.empty() ? export_file(p, day) : to_file, p, written)) return 1;
    std::cout << written << " (" << text.size() << " bytes)\n";
    return 0;
  }
  if(mode == "stats") {
    json counts = json::object();
    for(int c = CLS_FIRST; c <= CLS_LAST; c++) counts[class_name(c)] = st.find_class(c).size();
    std::cout << json{{"day", day}, {"objects", st.objects()}, {"classes", counts}}.dump(1) << "\n";
    return 0;
  }
  if(mode == "keys") {                        // 11/20/2026: index<TAB>40 key bytes hex<TAB>value, in each index's order
    static const char *hx = "0123456789abcdef";
    bool ok = st.consistent([&]() {
      std::string out;
      for(int i = 0; i < IX_N; i++)
        st.each_key(i, [&](const osakey::StdKey &k) {
          out += INDEX_NAMES[i]; out += '\t';
          for(size_t b = 0; b < osakey::KEY_BYTES; b++) { out += hx[k.k[b] >> 4]; out += hx[k.k[b] & 15]; }
          out += '\t'; out += std::to_string(osakey::value_of(k)); out += '\n';
        });
      std::cout << out;
    });
    return ok ? 0 : 2;
  }
  if(mode == "dump") {
    std::vector<int64_t> addrs;
    if(!ticker_filter.empty()) addrs = st.find_ticker(ticker_filter, class_id(cls_filter));
    else if(!cls_filter.empty()) addrs = st.find_class(class_id(cls_filter));
    else st.walk([&](Object &o, int) { addrs.push_back(o.addr); });
    for(int64_t a : addrs) {
      auto o = st.read(a);
      if(o) std::cout << class_name(o->cls) << "\t" << o->event_id << "\t" << o->narrative << "\n";
    }
    return 0;
  }
  usage();
  return 2;
}
