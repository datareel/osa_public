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
// osa_sip_nextday: the C++ twin of the next-day runner scan
// (python/osa_sip/osa_sip/nextday_scan.py, which stays the reference
// and the development version): scan, review and replay, the same files
// byte for byte.
//
//   osa_sip_nextday scan   --data-dir DIR [--phase close|after] [--now ISO] [--no-options]
//                          [--record DIR | --inputs DIR]
//   osa_sip_nextday review --data-dir DIR [--day YYYY-MM-DD] [--now ISO] [--record DIR | --inputs DIR]
//   osa_sip_nextday replay --data-dir DIR [--start D] [--end D] [--symbols A,B] [--options] [--write-odds]
//                          [--now ISO] [--record DIR | --inputs DIR]
//                          the rules on past days (2 years of daily bars), the hit rates printed; --write-odds stores
//                          the R1 / R5 / R6 odds the list shows (screeners/sip/validation/nextday/odds.json)
//   osa_sip_nextday constants                  the rule tables as JSON (the tests compare them with Python's)
//
// Early closes (cpp/osa_managers/market_calendar.h, the SIP manager's early_closes): the regular session ends at the
// day's close and the after hours 4 hours later (13:00 / 17:00 on a half day), the last 30 / 60 minutes are the
// session's own, and the default phase is 'after' from 19:00 shifted the same way (16:00). Normal days are unchanged.
//
// Bars: Alpaca SIP through cpp/osa_fetch/alpaca_bars.h (the same calls osa_fetch bars makes for the Python scan, in
// chunks of 40); options: the Alpaca OPRA daily bars (APCA_API_KEY_ID / APCA_API_SECRET_KEY from the environment,
// headers only, never printed). --record writes what was fetched, --inputs reads it back instead of fetching
// (the folder format of nextday_scan.py: meta.json, bars_*.jsonl, opra.json).
// The outputs are written only after everything is computed. Exit 0 done, 1 an error, 2 usage.
//
// NOTICE: Output is a rules based estimate from past bars. It is not financial advice.
// ----------------------------------------------------------- //

#include <sys/stat.h>
#include <sys/time.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include "../osa_managers/market_calendar.h"
#include "alpaca_bars.h"
#include "nextday_py.h"
#include "nlohmann/json.hpp"
#include "sip_run_csv.h"   // siprun::py_repr
#include "py_json.h"       // sipinputs::py_dumps

namespace sipinputs { std::string py_float_repr(double x) { return siprun::py_repr(x); } }

using namespace nextday;
using ojson = nlohmann::ordered_json;
namespace fs = std::filesystem;

// ------------------------------------------------------------------------------------------------- the rules
static const std::vector<std::string> LEVERAGED = {"SOXL", "TQQQ", "TECL", "UPRO", "SPXL", "TNA", "LABU", "FAS", "FNGU",
                                                   "NVDL", "AMDL", "TSLL", "MSTU", "CONL", "PLTU", "MUU"};
static const std::set<std::string> WIDE_BAND = {"SOXL", "TQQQ", "TECL", "UPRO", "SPXL", "TNA", "LABU", "FAS", "FNGU",
                                                "NVDL", "AMDL", "TSLL", "MSTU", "CONL", "PLTU", "MUU"};
static const std::vector<std::pair<std::string, std::vector<std::string>>> GROUPS = {
  {"semis_ai", {"NVDA", "AMD", "MU", "AVGO", "ARM", "ALAB", "MRVL", "CRDO", "SNDK", "LITE", "INTC", "SMCI", "SOXL",
                "SMH", "COHR", "QCOM", "TER", "STX", "MTSI", "VRT", "CRWV", "NBIS", "BE", "CLS", "TSM", "PLTR", "NVDL",
                "AMDL", "MUU", "TECL", "CBRS", "PLTU", "WDC", "ANET", "ON", "AMAT", "LRCX", "KLAC"}},
  {"crypto", {"COIN", "MSTR", "CONL", "MSTU", "IREN", "HOOD", "MARA", "RIOT", "CLSK"}},
  {"index", {"TQQQ", "UPRO", "SPXL", "TNA", "FNGU", "FAS", "QQQ", "SPY"}},
  {"tesla", {"TSLA", "TSLL"}},
  {"mega", {"META", "AAPL", "MSFT", "AMZN", "GOOGL", "NFLX"}},
};
static const int OPTIONS_MAX = 40;
static const char *OPRA_BARS = "https://data.alpaca.markets/v1beta1/options/bars";
static const double MIN_PRICE = 5.0, MIN_DOLLAR_VOL = 20e6;
static const int LIST_SIZE = 25;
static const std::vector<std::pair<std::string, int>> POINTS = {
  {"washout_3d", 15}, {"under_20d", 10}, {"rsi2_lt10", 10}, {"close_at_low", 8}, {"late_low_on_volume", 7},
  {"rvol_2x", 5}, {"group_crash", 10}, {"group_sync_lows", 5}, {"holds_200d", 3}, {"stoch_oversold", 3},
  {"under_vwap", 2}, {"rs_vs_group", 3}, {"ah_up_2", 10}, {"ah_up_5", 5}, {"ah_down_2", -10}, {"news_up", 3},
  {"news_down", -5}, {"opt_call_over_put", 5}, {"opt_pc_low_vs_group", 3}, {"opt_fresh_strike", 2},
  {"opt_call_surge", 2}};
static const int DEPTH_POINTS = 10, AH_POINTS = 10;
static const std::vector<std::string> SETUP_RULES = {"R6", "R8", "R5", "R1"};
static const std::vector<std::pair<std::string, double>> RATING = {
  {"explode", 2}, {"up_big", 2}, {"up_lot", 1.5}, {"up", 1}, {"up_little", 0.5}, {"down_little", -0.5}, {"down", -1},
  {"down_lot", -1.5}, {"down_big", -2}};
static const std::vector<std::string> COLUMNS = {
  "rank", "sym", "kind", "rule", "score", "odds", "group", "source", "close", "chg", "chg3", "loc", "rvol", "rsi2", "rsi14",
  "stoch_k", "d20", "d200", "last30", "low_last30", "vwap_dist", "group_breadth", "group_sync", "ah_move", "news_n",
  "news_tone", "opt_pc", "opt_pc_vs_group", "opt_cv_rel", "opt_fresh", "opt_fresh_strike", "entry_close", "entry_flush",
  "entry_reclaim", "stop", "target_1", "target_2", "signals"};
static ojson default_odds() {
  ojson o;
  o["R6"] = {{"n", 76}, {"days", 22}, {"up", 0.71}, {"run5", 0.67}, {"fp", 0.14}};
  o["R8"] = {{"n", 16}, {"days", 11}, {"up", 0.75}, {"run5", 0.75}, {"fp", 0.06}};
  o["R5"] = {{"n", 161}, {"days", 53}, {"up", 0.61}, {"run5", 0.60}, {"fp", 0.22}};
  o["R1"] = {{"n", 25}, {"days", 16}, {"up", 0.64}, {"run5", 0.36}, {"fp", 0.28}};
  return o;
}
static int max_points() { int s = 0; for(auto &p : POINTS) if(p.second > 0) s += p.second; return s + DEPTH_POINTS + AH_POINTS; }
static std::string group_of(const std::string &s) {
  std::string g = "other";
  for(auto &kv : GROUPS) for(auto &n : kv.second) if(n == s) g = kv.first;   // the dict comprehension: the last wins
  return g;
}

// ------------------------------------------------------------------------------------------------- small tools
static void logline(const char *level, const std::string &msg) {
  struct timeval tv; gettimeofday(&tv, nullptr);
  struct tm l; time_t t = tv.tv_sec; localtime_r(&t, &l);
  char b[64]; strftime(b, sizeof(b), "%Y-%m-%d %H:%M:%S", &l);
  fprintf(stderr, "%s,%03d %s osa_sip.nextday: %s\n", b, (int)(tv.tv_usec / 1000), level, msg.c_str());
}
static std::string read_file(const fs::path &p) {
  std::ifstream f(p, std::ios::binary);
  if(!f) throw std::runtime_error("cannot read " + p.string());
  std::stringstream ss; ss << f.rdbuf(); return ss.str();
}
static void write_file(const fs::path &p, const std::string &body) {
  std::ofstream f(p, std::ios::binary | std::ios::trunc);
  if(!f) throw std::runtime_error("cannot write " + p.string());
  f << body;
  if(!f.good()) throw std::runtime_error("write failed " + p.string());
}
static std::string iso_day(int64_t d) { int y, m, dd; osafetch::ymd_of(d, y, m, dd); char b[16]; snprintf(b, sizeof(b), "%04d-%02d-%02d", y, m, dd); return b; }
static int64_t parse_day(const std::string &s) {
  int y, m, d;
  if(sscanf(s.c_str(), "%d-%d-%d", &y, &m, &d) != 3) throw std::runtime_error("bad date " + s);
  return osafetch::dnum(y, m, d);
}
static std::string fmt(const char *f, double v) { char b[64]; snprintf(b, sizeof(b), f, v); return b; }
static std::string py_str(const ojson &v) {          // str() of a JSON number / string (the odds text)
  if(v.is_string()) return v.get<std::string>();
  if(v.is_number_integer() || v.is_number_unsigned()) return v.dump();
  if(v.is_number_float()) return siprun::py_repr(v.get<double>());
  if(v.is_boolean()) return v.get<bool>() ? "True" : "False";
  if(v.is_null()) return "None";
  return v.dump();
}
static double jnum(const ojson &v) {                  // float(x) of a JSON value
  if(v.is_number()) return v.get<double>();
  if(v.is_string()) return std::stod(v.get<std::string>());
  if(v.is_boolean()) return v.get<bool>() ? 1.0 : 0.0;
  throw std::runtime_error("not a number");
}
template <class J> static bool truthy(const J &v) {
  if(v.is_null()) return false;
  if(v.is_boolean()) return v.template get<bool>();
  if(v.is_number()) return v.template get<double>() != 0;
  if(v.is_string()) return !v.template get_ref<const std::string &>().empty();
  return !v.empty();
}

// The clock: a moment in US Eastern (the process runs with TZ=America/New_York)
struct Now {
  int64_t sec = 0; int usec = 0;
  struct tm l() const { struct tm t; time_t x = (time_t)sec; localtime_r(&x, &t); return t; }
  int64_t day() const { struct tm t = l(); return osafetch::dnum(t.tm_year + 1900, t.tm_mon + 1, t.tm_mday); }
  std::string iso() const {                          // datetime.isoformat()
    struct tm t = l();
    char b[64]; strftime(b, sizeof(b), "%Y-%m-%dT%H:%M:%S", &t);
    std::string s = b;
    if(usec) { char u[16]; snprintf(u, sizeof(u), ".%06d", usec); s += u; }
    long off = t.tm_gmtoff; char sign = off < 0 ? '-' : '+'; off = std::labs(off);
    char o[16]; snprintf(o, sizeof(o), "%c%02ld:%02ld", sign, off / 3600, (off % 3600) / 60);
    return s + o;
  }
  std::string stamp() const { struct tm t = l(); char b[32]; strftime(b, sizeof(b), "%Y%m%d_%H%M%S", &t); return b; }
  std::string utc_z() const { struct tm g; time_t x = (time_t)sec; gmtime_r(&x, &g); char b[32]; strftime(b, sizeof(b), "%Y-%m-%dT%H:%M:%SZ", &g); return b; }
};
static Now clock_now() { struct timeval tv; gettimeofday(&tv, nullptr); return {tv.tv_sec, (int)tv.tv_usec}; }
// datetime.fromisoformat(s).replace(tzinfo=ET): the wall time (any offset in the text is ignored, as replace does)
static Now parse_now(const std::string &s) {
  int y = 0, mo = 0, d = 0, H = 0, M = 0, S = 0, us = 0;
  if(sscanf(s.c_str(), "%d-%d-%d", &y, &mo, &d) != 3) throw std::runtime_error("bad --now " + s);
  if(s.size() > 10) {
    std::string t = s.substr(11);
    int n = 0;
    if(sscanf(t.c_str(), "%d:%d%n", &H, &M, &n) < 2) throw std::runtime_error("bad --now " + s);
    t = t.substr((size_t)n);
    if(!t.empty() && t[0] == ':') {
      if(sscanf(t.c_str(), ":%d%n", &S, &n) < 1) throw std::runtime_error("bad --now " + s);
      t = t.substr((size_t)n);
      if(!t.empty() && (t[0] == '.' || t[0] == ',')) {
        std::string f; size_t i = 1;
        while(i < t.size() && isdigit((unsigned char)t[i])) f += t[i++];
        while(f.size() < 6) f += '0';
        us = std::stoi(f.substr(0, 6));
      }
    }
  }
  struct tm tt{}; tt.tm_year = y - 1900; tt.tm_mon = mo - 1; tt.tm_mday = d; tt.tm_hour = H; tt.tm_min = M; tt.tm_sec = S; tt.tm_isdst = -1;
  return {(int64_t)mktime(&tt), us};
}

// ------------------------------------------------------------------------------------------------- bars
struct Frame {                                       // one symbol's bars, oldest first
  std::vector<int64_t> key;                          // daily: the day number; intraday: epoch seconds
  std::vector<double> o, h, l, c;
  std::vector<int64_t> v;
  bool empty() const { return key.empty(); }
};
using Frames = std::map<std::string, Frame>;

static std::string bars_key(const std::string &period, const std::string &interval) {
  return interval == "5m" ? "bars_5m" : "bars_" + period + "_" + interval;
}

struct IO {                                          // --record / --inputs
  fs::path record, replay;
  ojson opra = ojson::object(), meta = ojson::object();
  std::map<std::string, std::string> recorded;       // file -> text (written at the end)
} g_io;

static Frames load_bars(const fs::path &p, const std::set<std::string> &want, bool daily) {
  Frames out;
  if(!fs::exists(p)) return out;
  std::ifstream f(p);
  std::string line;
  while(std::getline(f, line)) {
    if(line.find_first_not_of(" \t\r") == std::string::npos) continue;
    ojson x = ojson::parse(line);
    std::string s = x["s"].get<std::string>();
    if(!want.count(s)) continue;
    Frame &fr = out[s];
    fr.key.push_back(daily ? parse_day(x["d"].get<std::string>()) : x["ts"].get<int64_t>());
    fr.o.push_back(jnum(x["o"])); fr.h.push_back(jnum(x["h"])); fr.l.push_back(jnum(x["l"])); fr.c.push_back(jnum(x["c"]));
    fr.v.push_back((int64_t)jnum(x["v"]));
  }
  return out;
}
static std::string bars_text(const Frames &frames, bool daily) {
  std::string out;
  for(auto &kv : frames)
    for(size_t i = 0; i < kv.second.key.size(); i++) {
      ojson line;
      line["k"] = daily ? "d" : "m";
      line["s"] = kv.first;
      if(daily) line["d"] = iso_day(kv.second.key[i]); else line["ts"] = kv.second.key[i];
      line["o"] = kv.second.o[i]; line["h"] = kv.second.h[i]; line["l"] = kv.second.l[i]; line["c"] = kv.second.c[i];
      line["v"] = kv.second.v[i];
      out += sipinputs::py_dumps(line) + "\n";
    }
  return out;
}

// nextday_scan.fetch_bars: osa_fetch's bars call (alpaca_bars.h), 40 symbols a call, the real clock
static Frames fetch_bars(const std::vector<std::string> &symbols, const std::string &period, const std::string &interval,
                         bool prepost) {
  bool daily = interval == "1d";
  std::string key = bars_key(period, interval);
  if(!g_io.replay.empty()) return load_bars(g_io.replay / (key + ".jsonl"), {symbols.begin(), symbols.end()}, daily);
  Frames out;
  for(size_t i = 0; i < symbols.size(); i += 40) {
    std::vector<std::string> chunk(symbols.begin() + (long)i, symbols.begin() + (long)std::min(symbols.size(), i + 40));
    osafetch::BarsAnswer a = osafetch::history_many(chunk, period, interval, prepost, (int64_t)time(nullptr));
    if(!a.error.empty()) logline("WARNING", "bars " + period + " " + interval + ": " + a.error.substr(0, 200));
    for(auto &kv : a.bars) {
      Frame f;
      for(auto &b : kv.second) {
        f.key.push_back(daily ? b.day : b.t);
        f.o.push_back(b.o); f.h.push_back(b.h); f.l.push_back(b.l); f.c.push_back(b.c); f.v.push_back(b.v);
      }
      if(!f.empty()) out[kv.first] = f;
    }
  }
  if(!g_io.record.empty()) g_io.recorded[key + ".jsonl"] = bars_text(out, daily);
  return out;
}

// local (ET) day number and minute of an epoch second
static void et_of(int64_t t, int64_t &day, int &minute) {
  struct tm l; time_t x = (time_t)t; localtime_r(&x, &l);
  day = osafetch::dnum(l.tm_year + 1900, l.tm_mon + 1, l.tm_mday);
  minute = l.tm_hour * 60 + l.tm_min;
}

// ------------------------------------------------------------------------------------------------- a row
struct Row {
  std::string sym, source, group;
  // daily (numpy float64 values unless noted)
  double close, open, high, low, prev_close, chg, chg3, loc, rvol, dollar_vol, rsi14, rsi2, stoch_k, atr, d20, d50, d200, z, atr_pct;
  bool has_intra = false, has_ah = false;
  double last30 = 0, last60 = 0, vwap_dist = 0, ah_move = 0, ah_low = 0, ah_high = 0, ah_vol_share = 0;
  bool low_last30 = false;
  int64_t news_n = 0;
  double news_tone = 0.0;
  double group_breadth = 0, group_sync = NaN, rs_group = 0, market_breadth = 0;
  bool has_opt = false, has_pc_vs_group = false, has_fresh_strike = false;
  double opt_cv = 0, opt_pv = 0, opt_cprem = 0, opt_pprem = 0, opt_fresh = 0, opt_fresh_strike = 0, opt_pc = NaN,
         opt_cv_rel = NaN, opt_cprem_rel = NaN, opt_pc_vs_group = NaN;
  std::vector<std::string> signals;
  std::string rule, kind, odds;
  PN score;
  int rank = 0;
  PN entry_close, entry_flush, entry_reclaim, stop, target_1, target_2;   // already rounded (the value + its type)
};

// ------------------------------------------------------------------------------------------------- indicators
static double rsi(const std::vector<double> &c, int n = 14) {
  if((int)c.size() <= n) return NaN;
  std::vector<double> g, l;
  for(size_t i = 1; i < c.size(); i++) { double d = c[i] - c[i - 1]; g.push_back(d > 0 ? d : 0.0); l.push_back(-d > 0 ? -d : 0.0); }
  double ag = np_sum(g.data(), (size_t)n) / (double)n, al = np_sum(l.data(), (size_t)n) / (double)n;
  for(size_t i = (size_t)n; i < g.size(); i++) { ag = (ag * (n - 1) + g[i]) / n; al = (al * (n - 1) + l[i]) / n; }
  return al == 0 ? 100.0 : 100 - 100 / (1 + ag / al);
}
static double stoch_rsi_k(const std::vector<double> &c, int n = 14) {
  if((int)c.size() < 3 * n) return NaN;
  std::vector<double> r;
  for(size_t i = c.size() - (size_t)n - 2; i < c.size(); i++) r.push_back(rsi(std::vector<double>(c.begin(), c.begin() + (long)i + 1), n));
  double lo = r[r.size() - (size_t)n], hi = lo;
  for(size_t i = r.size() - (size_t)n; i < r.size(); i++) { lo = py_min(lo, r[i]); hi = py_max(hi, r[i]); }
  return hi == lo ? 50.0 : 100 * (r.back() - lo) / (hi - lo);
}
static std::vector<double> tail(const std::vector<double> &v, size_t n) {
  return std::vector<double>(v.end() - (long)std::min(n, v.size()), v.end());
}
static std::vector<double> slice(const std::vector<double> &v, long a, long b) {   // v[a:b] with negative indices
  long n = (long)v.size();
  if(a < 0) a = std::max(0L, n + a);
  if(b < 0) b = std::max(0L, n + b);
  a = std::min(a, n); b = std::min(b, n);
  return a < b ? std::vector<double>(v.begin() + a, v.begin() + b) : std::vector<double>();
}

static bool daily_features(const Frame *df, int64_t day, Row &f) {
  if(!df || df->empty()) return false;
  size_t n = 0;
  while(n < df->key.size() && df->key[n] <= day) n++;      // the index is sorted: df[df.index.date <= day]
  if(n < 25 || df->key[n - 1] != day) return false;
  std::vector<double> c(df->c.begin(), df->c.begin() + (long)n), h(df->h.begin(), df->h.begin() + (long)n),
      l(df->l.begin(), df->l.begin() + (long)n), o(df->o.begin(), df->o.begin() + (long)n), v;
  for(size_t i = 0; i < n; i++) v.push_back((double)df->v[i]);
  std::vector<double> rets, tr;
  for(size_t i = 1; i < n; i++) {
    rets.push_back(c[i] / c[i - 1] - 1);
    double hi = std::isnan(h[i]) || std::isnan(c[i - 1]) ? NaN : std::max(h[i], c[i - 1]);
    double lo = std::isnan(l[i]) || std::isnan(c[i - 1]) ? NaN : std::min(l[i], c[i - 1]);
    tr.push_back(hi - lo);
  }
  double sd = rets.size() > 21 ? np_std(slice(rets, -21, -1)) : NaN;
  f.close = c[n - 1]; f.open = o[n - 1]; f.high = h[n - 1]; f.low = l[n - 1]; f.prev_close = c[n - 2];
  f.chg = c[n - 1] / c[n - 2] - 1;
  f.chg3 = c[n - 1] / c[n - 4] - 1;
  f.loc = h[n - 1] > l[n - 1] ? (c[n - 1] - l[n - 1]) / (h[n - 1] - l[n - 1]) : 0.5;
  double vm = np_mean(slice(v, -21, -1));
  f.rvol = vm != 0 ? v[n - 1] / vm : NaN;                    // `if mean` (NaN is truthy)
  f.dollar_vol = v[n - 1] * c[n - 1];
  f.rsi14 = rsi(tail(c, 150)); f.rsi2 = rsi(tail(c, 60), 2); f.stoch_k = stoch_rsi_k(tail(c, 80));
  f.atr = np_mean(tail(tr, 14));
  f.d20 = c[n - 1] / np_mean(tail(c, 20)) - 1;
  f.d50 = n >= 50 ? c[n - 1] / np_mean(tail(c, 50)) - 1 : NaN;
  f.d200 = n >= 200 ? c[n - 1] / np_mean(tail(c, 200)) - 1 : NaN;
  f.z = (sd != 0 && sd == sd) ? f.chg / sd : NaN;
  f.atr_pct = f.atr / c[n - 1];
  return true;
}

// the early closes (market_calendar.h): the SIP manager's config.json ($OSAetc, $OSAvar, else the data folder's etc /
// var) over the built-in NYSE list; read once
static fs::path g_data_root;
static const osacal::Closes &early_closes() {
  static const osacal::Closes c = [] {
    auto env = [](const char *n) { const char *v = std::getenv(n); return std::string(v ? v : ""); };
    std::string etc = env("OSAetc"), var = env("OSAvar");
    if(etc.empty() && !g_data_root.empty()) etc = (g_data_root / "etc").string();
    if(var.empty() && !g_data_root.empty()) var = (g_data_root / "var").string();
    for(auto &base : {etc, var})
      if(!base.empty() && fs::exists(base + "/osa_sip_manager/config.json")) return osacal::from_config_file(base + "/osa_sip_manager/config.json");
    return g_data_root.empty() ? osacal::from_env() : osacal::builtin();
  }();
  return c;
}
// the regular session's close minute of a day (960, 780 on a 13:00 early close)
static int close_minute_of(int64_t day) { return osacal::close_minute(iso_day(day), early_closes()); }

// the regular session is 9:30 to the day's close and the after hours the close to 4 hours later (16:00-20:00, on a
// 13:00 early close 13:00-17:00); the last 30 / 60 minutes are the session's own (12:30 / 12:00 on an early close)
static void intraday_features(const Frame *df, int64_t day, Row &f) {
  if(!df || df->empty()) return;
  const int close_m = close_minute_of(day), ah_end = close_m + (osacal::EXTENDED_END - osacal::REGULAR_CLOSE);
  std::vector<size_t> reg, ah;
  std::vector<int> rmin;
  for(size_t i = 0; i < df->key.size(); i++) {
    int64_t d; int m; et_of(df->key[i], d, m);
    if(d != day) continue;
    if(m >= 570 && m < close_m) { reg.push_back(i); rmin.push_back(m); }
    else if(m >= close_m && m < ah_end) ah.push_back(i);
  }
  if(reg.empty()) return;
  std::vector<double> vols, l30v, l60v, tpv;
  double lo = NaN, l30lo = NaN;
  size_t n30 = 0;
  for(size_t k = 0; k < reg.size(); k++) {
    size_t i = reg[k];
    vols.push_back((double)df->v[i]);
    if(rmin[k] >= close_m - 30) { l30v.push_back((double)df->v[i]); n30++; l30lo = std::isnan(l30lo) ? df->l[i] : std::min(l30lo, df->l[i]); }
    if(rmin[k] >= close_m - 60) l60v.push_back((double)df->v[i]);
    lo = std::isnan(lo) ? df->l[i] : std::min(lo, df->l[i]);
    double tp = (df->h[i] + df->l[i] + df->c[i]) / 3;
    tpv.push_back(tp * (double)df->v[i]);
  }
  // the volume column is int64: its sums are exact
  int64_t vi = 0, v30 = 0, v60 = 0;
  for(size_t k = 0; k < reg.size(); k++) { vi += df->v[reg[k]]; if(rmin[k] >= close_m - 30) v30 += df->v[reg[k]]; if(rmin[k] >= close_m - 60) v60 += df->v[reg[k]]; }
  double vol = (double)vi;
  if(vol == 0) vol = 1.0;
  double close = df->c[reg.back()];
  f.has_intra = true;
  f.last30 = (double)v30 / vol;
  f.last60 = (double)v60 / vol;
  f.low_last30 = n30 > 0 && l30lo <= lo * 1.001;
  f.vwap_dist = close / (np_sum(tpv) / vol) - 1;
  if(!ah.empty()) {
    double alo = df->l[ah[0]], ahi = df->h[ah[0]];
    int64_t av = 0;
    for(size_t i : ah) { alo = std::min(alo, df->l[i]); ahi = std::max(ahi, df->h[i]); av += df->v[i]; }
    f.has_ah = true;
    f.ah_move = df->c[ah.back()] / close - 1;
    f.ah_low = alo; f.ah_high = ahi;
    f.ah_vol_share = (double)av / vol;
  }
}

static void group_features(std::vector<Row> &rows) {
  std::vector<std::string> order;
  std::map<std::string, std::vector<Row *>> by;
  for(auto &r : rows) { if(!by.count(r.group)) order.push_back(r.group); by[r.group].push_back(&r); }
  size_t ne = 0, nb = 0;
  for(auto &r : rows) if(r.z == r.z) { ne++; if(r.z <= -1.5) nb++; }
  double breadth_all = ne ? (double)nb / (double)ne : 0.0;
  for(auto &g : order) {
    auto &rs = by[g];
    size_t nz = 0, bz = 0, nl = 0, sl = 0;
    std::vector<double> chg;
    for(auto *r : rs) {
      if(r->z == r->z) { nz++; if(r->z <= -1.5) bz++; }
      if(r->has_intra) { nl++; if(r->low_last30) sl++; }
      chg.push_back(r->chg);
    }
    double breadth = nz >= 3 ? (double)bz / (double)nz : breadth_all;
    double sync = nl >= 3 ? (double)sl / (double)nl : NaN;
    double med = rs.empty() ? 0.0 : py_median(chg);
    for(auto *r : rs) { r->group_breadth = breadth; r->group_sync = sync; r->rs_group = r->chg - med; r->market_breadth = breadth_all; }
  }
}

// ------------------------------------------------------------------------------------------------- options
static double strike_grid(double px) { return px < 25 ? 0.5 : px < 100 ? 1.0 : px < 300 ? 2.5 : 5.0; }
static int64_t next_expiry(int64_t d) { int w = osafetch::wday(d); int k = ((4 - w) % 7 + 7) % 7; return d + (k ? k : 7); }
static std::string occ(const std::string &sym, int64_t exp, char kind, double strike) {
  int y, m, d; osafetch::ymd_of(exp, y, m, d);
  char b[64]; snprintf(b, sizeof(b), "%02d%02d%02d%c%08lld", y % 100, m, d, kind, (long long)std::nearbyint(strike * 1000));
  return sym + b;
}

static std::string g_key, g_secret;

static void sleep_s(double s) { std::this_thread::sleep_for(std::chrono::milliseconds((long)(s * 1000))); }

// nextday_scan.opra_bars: {contract: [bars]} in the order the API answered (first seen first)
static ojson opra_bars(const std::vector<std::string> &names, int64_t start, int64_t end) {
  ojson out = ojson::object();
  for(size_t i = 0; i < names.size(); i += 100) {
    std::string syms;
    for(size_t k = i; k < std::min(names.size(), i + 100); k++) syms += (k > i ? "," : "") + names[k];
    std::string token;
    while(true) {
      std::vector<std::pair<std::string, std::string>> q = {{"symbols", syms}, {"timeframe", "1Day"}, {"start", iso_day(start)},
                                                            {"end", iso_day(end)}, {"limit", "10000"}};
      if(!token.empty()) q.push_back({"page_token", token});
      ojson doc;
      bool got = false;
      for(int attempt = 0; attempt < 4; attempt++) {
        try {
          std::string body = osafetch::http_get(std::string(OPRA_BARS) + "?" + osafetch::query(q),
                                                {"APCA-API-KEY-ID: " + g_key, "APCA-API-SECRET-KEY: " + g_secret}, 30,
                                                {g_key, g_secret});
          doc = ojson::parse(body);
          got = true;
          break;
        } catch(const std::exception &) {
          sleep_s(3.0 * (attempt + 1));
        }
      }
      if(!got) break;
      if(doc.contains("bars") && doc["bars"].is_object())
        for(auto it = doc["bars"].begin(); it != doc["bars"].end(); ++it) {
          if(!out.contains(it.key())) out[it.key()] = ojson::array();
          for(auto &b : it.value()) out[it.key()].push_back(b);
        }
      token = doc.contains("next_page_token") && doc["next_page_token"].is_string() ? doc["next_page_token"].get<std::string>() : "";
      sleep_s(0.35);
      if(token.empty()) break;
    }
  }
  return out;
}

// the replay's chain cache (option_features cache=True: one fetch per symbol and expiry over the whole range)
static bool g_opra_cache = false;
static std::map<std::string, ojson> g_opra_cached;

static ojson opra(const std::string &sym, int64_t exp, const std::vector<std::string> &names, int64_t start, int64_t end) {
  std::string key = sym + "|" + iso_day(exp);
  if(g_opra_cache) { auto c = g_opra_cached.find(key); if(c != g_opra_cached.end()) return c->second; }
  if(!g_io.replay.empty()) {
    ojson b = g_io.opra.contains(key) ? g_io.opra[key] : ojson::object();
    if(g_opra_cache) g_opra_cached[key] = b;
    return b;
  }
  ojson bars = opra_bars(names, start, end);
  if(g_opra_cache) g_opra_cached[key] = bars;
  if(!g_io.record.empty()) g_io.opra[key] = bars;
  return bars;
}

struct OptDay { double cv = 0, pv = 0, cprem = 0, pprem = 0, fresh = 0, fresh_strike = 0; bool has_strike = false; };

static void option_features(Row &r, int64_t day, const std::map<int64_t, double> &closes) {
  std::vector<int64_t> days;
  for(auto &kv : closes) if(kv.first <= day) days.push_back(kv.first);
  if(days.size() > 11) days.erase(days.begin(), days.end() - 11);
  if(days.empty() || days.back() != day) return;
  double band = WIDE_BAND.count(r.sym) ? 0.30 : 0.15;
  std::map<int64_t, OptDay> per_day;
  std::set<int64_t> exps;
  for(auto d : days) exps.insert(next_expiry(d));
  for(int64_t exp : exps) {
    std::vector<int64_t> ds;
    for(auto d : days) if(next_expiry(d) == exp) ds.push_back(d);
    std::vector<double> week;
    for(auto &kv : closes) if(next_expiry(kv.first) == exp) week.push_back(kv.second);
    double lo = *std::min_element(week.begin(), week.end()) * (1 - band), hi = *std::max_element(week.begin(), week.end()) * (1 + band);
    double g = strike_grid(exact_mean(week));
    double k = std::floor(lo / g) * g;
    std::vector<std::string> names;
    while(k <= hi) { names.push_back(occ(r.sym, exp, 'C', k)); names.push_back(occ(r.sym, exp, 'P', k)); k += g; }
    ojson bars = opra(r.sym, exp, names, exp - 14, exp);
    for(int64_t d : ds) {
      double px = closes.at(d);
      std::string di = iso_day(d);
      OptDay m;
      for(auto it = bars.begin(); it != bars.end(); ++it) {
        const std::string &name = it.key();
        if(name.size() < 9) continue;
        char kind = name[name.size() - 9];
        double strike = (double)std::stoll(name.substr(name.size() - 8)) / 1000;
        const ojson *today = nullptr;
        double prior = 0;
        for(auto &b : it.value()) {
          std::string t = b["t"].get<std::string>().substr(0, 10);
          if(t == di && !today) today = &b;
          if(t < di) prior += jnum(b["v"]);
        }
        if(!today) continue;
        double v = jnum((*today)["v"]);
        const ojson &vwj = today->contains("vw") ? (*today)["vw"] : ojson();
        double vw = truthy(vwj) ? jnum(vwj) : jnum((*today)["c"]);
        if(kind == 'C' && px < strike && strike <= px * (1 + band)) {
          m.cv += v;
          m.cprem += v * vw * 100;
          if(v >= 1000 && v / (prior + 1) > m.fresh) { m.fresh = v / (prior + 1); m.fresh_strike = strike; m.has_strike = true; }
        } else if(kind == 'P' && px * (1 - band) <= strike && strike < px) {
          m.pv += v;
          m.pprem += v * vw * 100;
        }
      }
      per_day[d] = m;
    }
  }
  auto it = per_day.find(day);
  if(it == per_day.end()) return;
  std::vector<const OptDay *> prev;
  for(size_t i = 0; i + 1 < days.size(); i++) if(per_day.count(days[i])) prev.push_back(&per_day[days[i]]);
  auto avg = [&](int which) {
    if(prev.size() < 5) return 0.0;
    std::vector<double> x;
    for(auto *p : prev) x.push_back(which == 0 ? p->cv : p->cprem);
    return exact_mean(x);
  };
  const OptDay &f = it->second;
  r.has_opt = true;
  r.opt_cv = f.cv; r.opt_pv = f.pv; r.opt_cprem = f.cprem; r.opt_pprem = f.pprem; r.opt_fresh = f.fresh;
  r.has_fresh_strike = f.has_strike; r.opt_fresh_strike = f.fresh_strike;
  r.opt_pc = f.cv != 0 ? f.pv / f.cv : NaN;
  double acv = avg(0), acp = avg(1);
  r.opt_cv_rel = acv != 0 ? f.cv / acv : NaN;
  r.opt_cprem_rel = acp != 0 ? f.cprem / acp : NaN;
}

static void options_vs_group(std::vector<Row> &rows) {
  std::vector<double> pcs;
  for(auto &r : rows) if(r.has_opt && r.opt_pc == r.opt_pc) pcs.push_back(r.opt_pc);
  double med = pcs.empty() ? NaN : py_median(pcs);
  for(auto &r : rows)
    if(r.has_opt) { r.has_pc_vs_group = true; r.opt_pc_vs_group = med != 0 ? r.opt_pc / med : NaN; }
}

// ------------------------------------------------------------------------------------------------- news
static std::map<std::string, std::pair<int64_t, double>> news_tone(const fs::path &store, const std::vector<int64_t> &days,
                                                                   const std::string &since, const std::string &until) {
  std::set<std::string> seen;
  std::map<std::string, std::pair<int64_t, double>> out;
  for(int64_t d : days) {
    fs::path p = store / iso_day(d) / "news.jsonl";
    if(!fs::exists(p)) continue;
    std::ifstream f(p);
    std::string line;
    while(std::getline(f, line)) {
      nlohmann::json r;
      try { r = nlohmann::json::parse(line); } catch(const std::exception &) { continue; }
      if(!r.is_object()) throw std::runtime_error("news line is not an object");
      std::string id = r.contains("id") ? r["id"].dump() : "null";
      std::string t;
      if(r.contains("time")) {
        if(!r["time"].is_string()) throw std::runtime_error("news time is not a string");
        t = r["time"].get<std::string>();
      }
      if(seen.count(id) || !(since <= t && t <= until)) continue;
      seen.insert(id);
      nlohmann::json subj = r.contains("subjects") && truthy(r["subjects"]) ? r["subjects"]
                          : r.contains("symbols") && truthy(r["symbols"]) ? r["symbols"] : nlohmann::json::array();
      double pts = 0;
      if(r.contains("rating") && r["rating"].is_string())
        for(auto &kv : RATING) if(kv.first == r["rating"].get<std::string>()) pts = kv.second;
      for(auto &s : subj) {
        if(!s.is_string()) continue;
        auto &a = out[s.get<std::string>()];
        a.first += 1;
        a.second += pts;
      }
    }
  }
  for(auto &kv : out) kv.second.second = kv.second.second / (double)kv.second.first;
  return out;
}

// ------------------------------------------------------------------------------------------------- scoring
static std::map<std::string, bool> signals(const Row &r) {
  auto ok = [](double x) { return x == x; };
  double ah = r.has_ah ? r.ah_move : 0.0;
  std::vector<std::pair<std::string, bool>> s = {
    {"washout_3d", r.chg3 <= -0.15}, {"under_20d", r.d20 <= -0.20}, {"rsi2_lt10", r.rsi2 < 10},
    {"close_at_low", r.loc <= 0.05},
    {"late_low_on_volume", r.has_intra && r.low_last30 && r.last30 >= 0.15},
    {"rvol_2x", r.rvol >= 2}, {"group_crash", r.group_breadth >= 0.40},
    {"group_sync_lows", ok(r.group_sync) && r.group_sync >= 0.5},
    {"holds_200d", ok(r.d200) && r.d200 >= -0.03},
    {"stoch_oversold", ok(r.stoch_k) && r.stoch_k <= 10},
    {"under_vwap", r.has_intra && ok(r.vwap_dist) && r.vwap_dist <= -0.02},
    {"rs_vs_group", r.rs_group >= 0.02 && r.chg < 0},
    {"ah_up_2", ah >= 0.02}, {"ah_up_5", ah >= 0.05}, {"ah_down_2", ah <= -0.02},
    {"news_up", r.news_n > 0 && r.news_tone > 0.3}, {"news_down", r.news_n > 0 && r.news_tone < -0.3},
    {"opt_call_over_put", (r.has_opt ? r.opt_cprem : 0) >= 2 * py_max(r.has_opt ? r.opt_pprem : 0, 1) && (r.has_opt ? r.opt_cv : 0) > 0},
    {"opt_pc_low_vs_group", r.has_pc_vs_group && ok(r.opt_pc_vs_group) && r.opt_pc_vs_group <= 0.6},
    {"opt_fresh_strike", (r.has_opt ? r.opt_fresh : 0) >= 20},
    {"opt_call_surge", r.has_opt && ok(r.opt_cv_rel) && r.opt_cv_rel >= 2},
  };
  std::map<std::string, bool> out;
  for(auto &kv : s) if(kv.second) out[kv.first] = true;
  return out;
}

static std::string rule_bucket(const Row &r, const std::map<std::string, bool> &sig) {
  auto has = [&](const char *k) { return sig.count(k) > 0; };
  bool r5 = has("washout_3d") && has("under_20d") && has("rsi2_lt10");
  if(r5 && has("group_crash")) return "R6";
  bool r1 = r.z == r.z && r.z <= -2 && r.loc <= 0.10 && r.rvol >= 2;
  if(r1 && has("late_low_on_volume")) return "R8";
  if(r5) return "R5";
  if(r1) return "R1";
  if(r.z == r.z && r.z <= -2) return "down";
  return "";
}

static void score_row(Row &r) {
  auto sig = signals(r);
  int ipts = 0;
  for(auto &kv : POINTS) if(sig.count(kv.first)) ipts += kv.second;
  // pts += DEPTH_POINTS * min(1.0, max(0.0, -chg3 / 0.40)): chg3 is a numpy float64
  PN m1 = pmin(pf(1.0), pmax(pf(0.0), pnp(-r.chg3 / 0.40)));
  PN pts = padd(pf((double)ipts), pmul(pf((double)DEPTH_POINTS), m1));
  double ah = r.has_ah ? r.ah_move : 0.0;                    // (r.get('ah_move') or 0.0): a Python float
  if(ah != ah) ah = NaN;
  PN m2 = pmin(pf(1.0), pmax(pf(0.0), pf(ah / 0.08)));
  pts = padd(pts, pmul(pf((double)AH_POINTS), m2));
  r.signals.clear();
  for(auto &kv : sig) r.signals.push_back(kv.first);         // a std::map: sorted
  r.rule = rule_bucket(r, sig);
  PN s = pmax(pf(0.0), pdiv(pmul(pf(100.0), pts), pf((double)max_points())));
  r.score = {pround(s, 1), s.np};
  bool setup = std::find(SETUP_RULES.begin(), SETUP_RULES.end(), r.rule) != SETUP_RULES.end();
  r.kind = setup && !sig.count("news_down") ? "setup" : (!r.rule.empty() || sig.count("rsi2_lt10") || sig.count("ah_up_5")) ? "watch" : "";
}

static void levels(Row &r) {
  PN c = pnp(r.close), atr = pf(r.atr);
  PN flush = pmin(r.has_ah ? pf(r.ah_low) : c, psub(c, pmul(pf(0.5), atr)));
  auto rnd = [](PN x) { return PN{pround(x, 2), x.np}; };
  r.entry_close = rnd(c);
  r.entry_flush = rnd(flush);
  r.entry_reclaim = rnd(pmax(c, r.has_ah ? pf(r.ah_high) : c));
  r.stop = rnd(psub(pmin(pnp(r.low), flush), pmul(pf(0.25), atr)));
  r.target_1 = rnd(padd(c, pmul(pf(0.75), atr)));
  r.target_2 = rnd(pmax(pnp(r.open), padd(c, pmul(pf(1.5), atr))));
}

// ------------------------------------------------------------------------------------------------- universe
// a CSV (csv module dialect: quotes, doubled quotes) -> rows of cells
static std::vector<std::vector<std::string>> read_csv(const std::string &text) {
  std::vector<std::vector<std::string>> rows;
  std::vector<std::string> row;
  std::string cell;
  bool q = false, any = false;
  for(size_t i = 0; i < text.size(); i++) {
    char ch = text[i];
    if(q) {
      if(ch == '"') { if(i + 1 < text.size() && text[i + 1] == '"') { cell += '"'; i++; } else q = false; }
      else cell += ch;
      continue;
    }
    if(ch == '"') { q = true; any = true; }
    else if(ch == ',') { row.push_back(cell); cell.clear(); any = true; }
    else if(ch == '\n' || ch == '\r') {
      if(ch == '\r' && i + 1 < text.size() && text[i + 1] == '\n') i++;
      if(any || !cell.empty()) { row.push_back(cell); rows.push_back(row); }
      row.clear(); cell.clear(); any = false;
    } else { cell += ch; any = true; }
  }
  if(any || !cell.empty()) { row.push_back(cell); rows.push_back(row); }
  return rows;
}
static double cell_num(const std::string &s) {
  if(s.empty()) return NaN;
  char *e = nullptr;
  double v = strtod(s.c_str(), &e);
  return (e && *e == 0) ? v : NaN;
}

using Universe = std::vector<std::pair<std::string, std::string>>;
static void setdefault(Universe &u, std::set<std::string> &have, const std::string &s, const std::string &src) {
  if(have.insert(s).second) u.push_back({s, src});
}

static Universe universe(const fs::path &root, int64_t day) {
  Universe out;
  std::set<std::string> have;
  try {
    ojson doc = ojson::parse(read_file(root / "var" / "osa_sip_run_cpp" / "premium_effective.json"));
    for(auto &s : doc.at("selected")) {
      std::string t = s.get<std::string>();
      if(have.count(t)) { for(auto &p : out) if(p.first == t) p.second = "premium"; }   // dict.update: the value only
      else setdefault(out, have, t, "premium");
    }
  } catch(const std::exception &) {
    logline("WARNING", "no premium list");
  }
  for(auto &s : LEVERAGED) setdefault(out, have, s, "leveraged");
  fs::path cand = root / "screeners" / "sip" / "reports" / "sip_candidates.csv";
  if(fs::exists(cand)) {
    try {
      auto rows = read_csv(read_file(cand));
      if(rows.empty()) throw std::runtime_error("empty file");
      int ic = -1, is = -1, it = -1;
      for(size_t i = 0; i < rows[0].size(); i++) {
        if(rows[0][i] == "Close") ic = (int)i;
        if(rows[0][i] == "SIP_Score") is = (int)i;
        if(rows[0][i] == "Ticker") it = (int)i;
      }
      if(ic < 0 || is < 0 || it < 0) throw std::runtime_error("missing columns");
      struct C { std::string t; double s; };
      std::vector<C> keep;
      for(size_t i = 1; i < rows.size(); i++) {
        auto &r = rows[i];
        auto at = [&](int k) { return k < (int)r.size() ? r[(size_t)k] : std::string(); };
        if(cell_num(at(ic)) >= MIN_PRICE) keep.push_back({at(it), cell_num(at(is))});
      }
      // sort_values(ascending=False, kind='stable'): NaN last, ties in file order
      std::stable_sort(keep.begin(), keep.end(), [](const C &a, const C &b) {
        if(a.s != a.s) return false;
        if(b.s != b.s) return true;
        return a.s > b.s;
      });
      for(size_t i = 0; i < keep.size() && i < 40; i++) setdefault(out, have, keep[i].t, "sip_candidate");
    } catch(const std::exception &e) {
      logline("WARNING", std::string("candidates: ") + e.what());
    }
  }
  int y, m, d; osafetch::ymd_of(day, y, m, d);
  char fn[32]; snprintf(fn, sizeof(fn), "%04d%02d%02d.jsonl", y, m, d);
  fs::path fv = root / "screeners" / "sip" / "validation" / "finviz_check" / fn;
  if(fs::exists(fv)) {
    std::ifstream f(fv);
    std::string line;
    while(std::getline(f, line)) {
      ojson r;
      try { r = ojson::parse(line); } catch(const std::exception &) { continue; }
      double price = r.contains("price") && truthy(r["price"]) ? jnum(r["price"]) : 0;
      if(r.contains("tradable") && truthy(r["tradable"]) && price >= MIN_PRICE)
        setdefault(out, have, r["ticker"].get<std::string>(), "finviz_" + (r.contains("side") ? r["side"].get<std::string>() : std::string()));
    }
  }
  for(auto s : {"SPY", "QQQ", "SMH"}) setdefault(out, have, s, "reference");
  return out;
}

// ------------------------------------------------------------------------------------------------- outputs
static std::string csv_cell(const std::string &s) {
  if(s.find_first_of(",\"\n\r") == std::string::npos) return s;
  std::string o = "\"";
  for(char c : s) { if(c == '"') o += "\"\""; else o += c; }
  return o + "\"";
}
static std::string f4(double x) { return x != x ? "" : fmt("%.4f", x); }
static ojson jf(double x) {                           // to_json, json.loads: the float the JSON file holds
  if(x != x) return nullptr;
  return strtod(pandas_json(x).c_str(), nullptr);
}

// one cell of a column (CSV text, the JSON value)
static void cell(const Row &r, const std::string &k, std::string &csv, ojson &js) {
  auto num = [&](double x, bool present = true) { if(!present) x = NaN; csv = f4(x); js = jf(x); };
  if(k == "rank") { csv = std::to_string(r.rank); js = r.rank; }
  else if(k == "sym") { csv = csv_cell(r.sym); js = r.sym; }
  else if(k == "kind") { csv = csv_cell(r.kind); js = r.kind; }
  else if(k == "rule") { csv = csv_cell(r.rule); js = r.rule; }
  else if(k == "score") num(r.score.v);
  else if(k == "odds") { csv = csv_cell(r.odds); js = r.odds; }
  else if(k == "group") { csv = csv_cell(r.group); js = r.group; }
  else if(k == "source") { csv = csv_cell(r.source); js = r.source; }
  else if(k == "close") num(r.close);
  else if(k == "chg") num(r.chg);
  else if(k == "chg3") num(r.chg3);
  else if(k == "loc") num(r.loc);
  else if(k == "rvol") num(r.rvol);
  else if(k == "rsi2") num(r.rsi2);
  else if(k == "rsi14") num(r.rsi14);
  else if(k == "stoch_k") num(r.stoch_k);
  else if(k == "d20") num(r.d20);
  else if(k == "d200") num(r.d200);
  else if(k == "last30") num(r.last30, r.has_intra);
  else if(k == "low_last30") {
    if(r.has_intra) { csv = r.low_last30 ? "True" : "False"; js = r.low_last30; } else { csv = ""; js = nullptr; }
  }
  else if(k == "vwap_dist") num(r.vwap_dist, r.has_intra);
  else if(k == "group_breadth") num(r.group_breadth);
  else if(k == "group_sync") num(r.group_sync);
  else if(k == "ah_move") num(r.ah_move, r.has_ah);
  else if(k == "news_n") { csv = std::to_string(r.news_n); js = r.news_n; }
  else if(k == "news_tone") num(r.news_tone);
  else if(k == "opt_pc") num(r.opt_pc, r.has_opt);
  else if(k == "opt_pc_vs_group") num(r.opt_pc_vs_group, r.has_pc_vs_group);
  else if(k == "opt_cv_rel") num(r.opt_cv_rel, r.has_opt);
  else if(k == "opt_fresh") num(r.opt_fresh, r.has_opt);
  else if(k == "opt_fresh_strike") num(r.opt_fresh_strike, r.has_opt && r.has_fresh_strike);
  else if(k == "entry_close") num(r.entry_close.v);
  else if(k == "entry_flush") num(r.entry_flush.v);
  else if(k == "entry_reclaim") num(r.entry_reclaim.v);
  else if(k == "stop") num(r.stop.v);
  else if(k == "target_1") num(r.target_1.v);
  else if(k == "target_2") num(r.target_2.v);
  else if(k == "signals") {
    std::string s;
    for(size_t i = 0; i < r.signals.size(); i++) s += (i ? ";" : "") + r.signals[i];
    csv = csv_cell(s); js = s;
  }
  else throw std::runtime_error("column " + k);
}

static ojson load_odds(const fs::path &root) {
  ojson o = default_odds();
  try {
    ojson f = ojson::parse(read_file(root / "screeners" / "sip" / "validation" / "nextday" / "odds.json"));
    for(auto it = f.begin(); it != f.end(); ++it) o[it.key()] = it.value();
  } catch(const std::exception &) {
  }
  return o;
}

static std::string pct0(double x) { return fmt("%.0f%%", x * 100.0); }

static fs::path write_outputs(const fs::path &root, const Now &now, const std::string &phase, int64_t day, std::vector<Row> &picks) {
  fs::path od = root / "screeners" / "sip" / "nextday", ld = root / "screeners" / "sip" / "validation" / "nextday";
  ojson odds = load_odds(root);
  for(auto &r : picks) {
    if(odds.contains(r.rule) && odds[r.rule].is_object()) {
      const ojson &o = odds[r.rule];
      r.odds = pct0(jnum(o["up"])) + " up / " + pct0(jnum(o["run5"])) + " run>=5% (n=" + py_str(o["n"]) + ", " + py_str(o["days"]) + "d)";
    } else r.odds = "";
  }
  std::string csv;
  for(size_t i = 0; i < COLUMNS.size(); i++) csv += (i ? "," : "") + COLUMNS[i];
  csv += "\n";
  ojson recs = ojson::array();
  for(auto &r : picks) {
    ojson rec = ojson::object();
    for(size_t i = 0; i < COLUMNS.size(); i++) {
      std::string c; ojson j;
      cell(r, COLUMNS[i], c, j);
      csv += (i ? "," : "") + c;
      rec[COLUMNS[i]] = j;
    }
    csv += "\n";
    recs.push_back(rec);
  }
  std::string stamp = now.stamp();
  ojson doc = ojson::object();
  doc["generated"] = now.iso(); doc["phase"] = phase; doc["day"] = iso_day(day);
  doc["notice"] = "Rules based estimate from past bars. Not financial advice.";
  doc["picks"] = recs;
  std::string learn;
  for(auto &r : picks) {
    ojson x = ojson::object();
    x["kind"] = "nextday_pick"; x["day"] = iso_day(day); x["phase"] = phase; x["stamp"] = stamp; x["ticker"] = r.sym;
    x["rank"] = r.rank; x["score"] = r.score.v; x["rule"] = r.rule; x["pick_kind"] = r.kind; x["signals"] = r.signals;
    x["close"] = r.close;
    x["levels"] = ojson{{"entry_close", r.entry_close.v}, {"entry_flush", r.entry_flush.v}, {"entry_reclaim", r.entry_reclaim.v},
                        {"stop", r.stop.v}, {"target_1", r.target_1.v}, {"target_2", r.target_2.v}};
    learn += sipinputs::py_dumps(x) + "\n";
  }
  // everything is computed: write (the same order as Python)
  fs::create_directories(od / "archive");
  fs::create_directories(ld);
  write_file(od / ".nextday_watchlist.csv.tmp", csv);
  fs::rename(od / ".nextday_watchlist.csv.tmp", od / "nextday_watchlist.csv");
  write_file(od / "archive" / ("nextday_" + stamp + ".csv"), csv);
  write_file(od / ".nextday_watchlist.json.tmp", sipinputs::py_dumps(doc, 1));
  fs::rename(od / ".nextday_watchlist.json.tmp", od / "nextday_watchlist.json");
  {
    std::ofstream f(ld / "learning.jsonl", std::ios::binary | std::ios::app);
    if(!f) throw std::runtime_error("cannot append learning.jsonl");
    f << learn;
  }
  return od / "nextday_watchlist.csv";
}

static void write_record() {
  if(g_io.record.empty()) return;
  fs::create_directories(g_io.record);
  for(auto &kv : g_io.recorded) write_file(g_io.record / kv.first, kv.second);
  write_file(g_io.record / "meta.json", sipinputs::py_dumps(g_io.meta, 1));
}

// nextday_scan.build_rows: the features of every universe name with daily bars of `day`, the group features, the
// options flow of the most traded names (with keys), the score
static std::vector<Row> build_rows(int64_t day, const Universe &uni, const Frames &daily, const Frames &intraday,
                                   const std::map<std::string, std::pair<int64_t, double>> &tone, bool keys, bool with_options) {
  std::vector<Row> rows;
  for(auto &p : uni) {
    Row f;
    auto it = daily.find(p.first);
    if(!daily_features(it == daily.end() ? nullptr : &it->second, day, f)) continue;
    auto ii = intraday.find(p.first);
    intraday_features(ii == intraday.end() ? nullptr : &ii->second, day, f);
    f.sym = p.first; f.source = p.second; f.group = group_of(p.first);
    auto t = tone.find(p.first);
    if(t != tone.end()) { f.news_n = t->second.first; f.news_tone = t->second.second; }
    rows.push_back(f);
  }
  group_features(rows);
  if(with_options && keys) {
    std::vector<Row *> liquid;
    for(auto &r : rows) if(r.close >= MIN_PRICE && r.source != "reference") liquid.push_back(&r);
    std::stable_sort(liquid.begin(), liquid.end(), [](const Row *a, const Row *b) { return -a->dollar_vol < -b->dollar_vol; });
    if(liquid.size() > (size_t)OPTIONS_MAX) liquid.resize(OPTIONS_MAX);
    for(auto *r : liquid) {
      const Frame &df = daily.at(r->sym);
      std::map<int64_t, double> closes;
      for(size_t i = 0; i < df.key.size(); i++) closes[df.key[i]] = df.c[i];
      try { option_features(*r, day, closes); }
      catch(const std::exception &) { logline("WARNING", "options " + r->sym + ": error"); }
    }
    options_vs_group(rows);
  }
  for(auto &r : rows) score_row(r);
  return rows;
}

// ------------------------------------------------------------------------------------------------- scan
static int scan(const fs::path &root, const Now &now, const std::string &phase, bool with_options) {
  Universe uni = universe(root, now.day());
  std::vector<std::string> syms;
  for(auto &p : uni) syms.push_back(p.first);
  std::sort(syms.begin(), syms.end());
  Frames daily = fetch_bars(syms, "1y", "1d", false);
  int64_t day = now.day();
  auto spy = daily.find("SPY");
  if(spy != daily.end() && !spy->second.empty()) {
    int64_t best = -1;
    for(auto k : spy->second.key) if(k <= now.day()) best = std::max(best, k);
    if(best < 0) throw std::runtime_error("no SPY session up to now");
    day = best;
  }
  int64_t today = clock_now().day();
  Frames intraday = fetch_bars(syms, day == today ? "1d" : "5d", "5m", true);
  auto tone = news_tone(root / "db" / "news" / "store", {day, day + 1}, iso_day(day) + "T13:30", now.utc_z());
  bool keys;
  if(!g_io.replay.empty()) keys = g_io.meta.contains("keys") && truthy(g_io.meta["keys"]);
  else { g_key = osafetch::secret("APCA_API_KEY_ID"); g_secret = osafetch::secret("APCA_API_SECRET_KEY"); keys = !g_key.empty() && !g_secret.empty(); }
  std::vector<Row> rows = build_rows(day, uni, daily, intraday, tone, keys, with_options);
  // rank
  std::vector<Row> keep;
  for(auto &r : rows)
    if(!r.kind.empty() && r.source != "reference" && r.close >= MIN_PRICE && r.dollar_vol >= MIN_DOLLAR_VOL && r.sym != "SOXS" && r.sym != "SQQQ")
      keep.push_back(r);
  static const std::map<std::string, int> order = {{"R6", 0}, {"R8", 1}, {"R5", 2}, {"R1", 3}, {"down", 4}, {"", 5}};
  std::stable_sort(keep.begin(), keep.end(), [](const Row &a, const Row &b) {
    int ka = a.kind != "setup", kb = b.kind != "setup";
    if(ka != kb) return ka < kb;
    int oa = order.at(a.rule), ob = order.at(b.rule);
    if(oa != ob) return oa < ob;
    return -a.score.v < -b.score.v;
  });
  if(keep.size() > (size_t)LIST_SIZE) keep.resize(LIST_SIZE);
  for(size_t i = 0; i < keep.size(); i++) { keep[i].rank = (int)i + 1; levels(keep[i]); }
  fs::path path = write_outputs(root, now, phase, day, keep);
  if(!g_io.record.empty()) {
    g_io.meta = ojson::object();
    g_io.meta["now"] = now.iso(); g_io.meta["today"] = iso_day(today); g_io.meta["phase"] = phase; g_io.meta["keys"] = keys;
    g_io.meta["engine"] = "cpp";
    g_io.recorded["opra.json"] = sipinputs::py_dumps(g_io.opra);
    write_record();
  }
  logline("INFO", "next-day scan " + iso_day(day) + " " + phase + ": " + std::to_string(rows.size()) + " scored, " +
                  std::to_string(keep.size()) + " listed -> " + path.string() + " (C++)");
  for(auto &r : keep) {
    std::string sig;
    for(size_t i = 0; i < r.signals.size(); i++) sig += (i ? "," : "") + r.signals[i];
    printf("%2d %-6s %-4s %5.1f close %.2f flush %.2f stop %.2f t1 %.2f  %s\n", r.rank, r.sym.c_str(),
           r.rule.empty() ? "-" : r.rule.c_str(), r.score.v, r.close, r.entry_flush.v, r.stop.v, r.target_1.v, sig.c_str());
  }
  fflush(stdout);
  return 0;
}

// ------------------------------------------------------------------------------------------------- review
static int review(const fs::path &root, int64_t day, double run5 = 0.05) {
  fs::path ld = root / "screeners" / "sip" / "validation" / "nextday", path = ld / "learning.jsonl";
  std::vector<ojson> recs;
  if(fs::exists(path)) {
    std::istringstream ss(read_file(path));
    std::string line;
    while(std::getline(ss, line)) {
      if(line.find_first_not_of(" \t\r\f\v") == std::string::npos) continue;
      recs.push_back(ojson::parse(line));
    }
  }
  std::set<std::string> done;
  auto key = [](const ojson &r) { return r["day"].get<std::string>() + "\x1f" + r["phase"].get<std::string>() + "\x1f" + r["ticker"].get<std::string>(); };
  for(auto &r : recs) if(r["kind"] == "nextday_outcome") done.insert(key(r));
  std::vector<ojson> todo;
  std::string di = iso_day(day);
  for(auto &r : recs) if(r["kind"] == "nextday_pick" && r["day"].get<std::string>() < di && !done.count(key(r))) todo.push_back(r);
  std::string appended;
  if(!todo.empty()) {
    std::set<std::string> tick;
    for(auto &r : todo) tick.insert(r["ticker"].get<std::string>());
    Frames daily = fetch_bars({tick.begin(), tick.end()}, "1mo", "1d", false);
    for(auto &r : todo) {
      auto it = daily.find(r["ticker"].get<std::string>());
      if(it == daily.end()) continue;
      const Frame &f = it->second;
      int64_t d0 = parse_day(r["day"].get<std::string>());
      size_t i = 0;
      while(i < f.key.size() && f.key[i] <= d0) i++;
      if(i >= f.key.size()) continue;
      double close = jnum(r["close"]), o = f.o[i], h = f.h[i], l = f.l[i], c = f.c[i];
      ojson x = ojson::object();
      x["next_day"] = iso_day(f.key[i]);
      x["gap"] = o / close - 1; x["o2h"] = h / o - 1; x["c2c"] = c / close - 1; x["maxrun"] = h / close - 1; x["flush"] = l / close - 1;
      x["kind"] = "nextday_outcome"; x["day"] = r["day"]; x["phase"] = r["phase"]; x["ticker"] = r["ticker"]; x["rule"] = r["rule"];
      x["signals"] = r["signals"]; x["score"] = r["score"];
      x["hit_up"] = c / close - 1 > 0; x["hit_run"] = h / close - 1 >= run5;
      x["flush_filled"] = l / close - 1 <= jnum(r["levels"]["entry_flush"]) / close - 1;
      appended += sipinputs::py_dumps(x) + "\n";
      recs.push_back(x);
    }
  }
  std::vector<const ojson *> outs;
  std::set<std::string> days;
  for(auto &r : recs) if(r["kind"] == "nextday_outcome") { outs.push_back(&r); days.insert(r["day"].get<std::string>()); }
  auto rates = [&](bool by_rule) {
    std::map<std::string, std::vector<const ojson *>> agg;
    for(auto *r : outs) {
      if(by_rule) { std::string k = truthy((*r)["rule"]) ? (*r)["rule"].get<std::string>() : "none"; agg[k].push_back(r); }
      else for(auto &s : (*r)["signals"]) agg[s.get<std::string>()].push_back(r);
    }
    ojson o = ojson::object();
    for(auto &kv : agg) {
      size_t n = kv.second.size(), up = 0, run = 0;
      std::vector<double> c2c, mr;
      for(auto *x : kv.second) { up += truthy((*x)["hit_up"]); run += truthy((*x)["hit_run"]); c2c.push_back(jnum((*x)["c2c"])); mr.push_back(jnum((*x)["maxrun"])); }
      o[kv.first] = ojson{{"n", n}, {"up", (double)up / (double)n}, {"run", (double)run / (double)n},
                          {"avg_c2c", exact_mean(c2c)}, {"avg_maxrun", exact_mean(mr)}};
    }
    return o;
  };
  ojson summ = ojson::object();
  summ["reviewed"] = outs.size(); summ["days"] = days.size(); summ["run_threshold"] = run5;
  summ["by_rule"] = rates(true); summ["by_signal"] = rates(false);
  // write: the outcome lines, then the summary (as Python)
  if(!appended.empty()) {
    std::ofstream f(path, std::ios::binary | std::ios::app);
    if(!f) throw std::runtime_error("cannot append learning.jsonl");
    f << appended;
  }
  if(!fs::is_directory(ld)) throw std::runtime_error("no folder " + ld.string());
  write_file(ld / "summary.json", sipinputs::py_dumps(summ, 1));
  if(!g_io.record.empty()) {
    if(todo.empty()) g_io.recorded["bars_1mo_1d.jsonl"] = "";
    g_io.meta = ojson{{"day", di}, {"engine", "cpp"}};
    write_record();
  }
  ojson head = ojson::object(); head["reviewed"] = summ["reviewed"]; head["days"] = summ["days"];
  printf("%s %s\n", sipinputs::py_dumps(head).c_str(), sipinputs::py_dumps(summ["by_rule"], 1).c_str());
  fflush(stdout);
  return 0;
}

// ------------------------------------------------------------------------------------------------- replay
// nextday_scan.replay: the daily features (no intraday, no news: not stored that far back) and, with --options, the
// OPRA flow of every trading day (SPY's) from start to end, scored, with the next day's outcome; the hit rates of
// every signal alone, of the rules (R5 counts R6 too) and of each day's top 5 by score. --write-odds stores the
// R1 / R5 / R6 rows in screeners/sip/validation/nextday/odds.json (the odds the list shows).
static double ratio(size_t a, size_t n) { return (double)a / (double)n; }
static std::string pct_w(double x, int width, int prec, bool sign) {          // Python f"{x:{sign}{width}.{prec}%}"
  char b[64];
  snprintf(b, sizeof(b), sign ? "%+.*f%%" : "%.*f%%", prec, x * 100.0);
  std::string t = b;
  return t.size() < (size_t)width ? std::string((size_t)width - t.size(), ' ') + t : t;
}
static int replay(const fs::path &root, int64_t start, int64_t end, bool with_options, const std::vector<std::string> &symbols,
                  double run5, bool write_odds) {
  std::vector<std::string> syms = symbols;
  if(syms.empty()) {
    std::set<std::string> u;
    for(auto &p : universe(root, end)) if(p.first != "SOXS" && p.first != "SQQQ") u.insert(p.first);
    syms.assign(u.begin(), u.end());
  }
  Frames daily = fetch_bars(syms, "2y", "1d", false);
  bool keys = false;
  if(with_options) {
    if(!g_io.replay.empty()) keys = g_io.meta.contains("keys") && truthy(g_io.meta["keys"]);
    else { g_key = osafetch::secret("APCA_API_KEY_ID"); g_secret = osafetch::secret("APCA_API_SECRET_KEY"); keys = !g_key.empty() && !g_secret.empty(); }
  }
  g_opra_cache = true;
  std::vector<int64_t> days;
  auto spy = daily.find("SPY");
  if(spy != daily.end()) for(auto k : spy->second.key) if(start <= k && k <= end) days.push_back(k);
  Universe uni;
  for(auto &s : syms) if(s != "SPY" && s != "QQQ" && s != "SMH") uni.push_back({s, "replay"});
  struct Event { Row r; int64_t day; double gap, o2h, c2c, maxrun; };
  std::vector<Event> events;
  const Frames none;
  const std::map<std::string, std::pair<int64_t, double>> no_tone;
  for(int64_t day : days) {
    std::vector<Row> rows = build_rows(day, uni, daily, none, no_tone, keys, with_options);
    for(auto &r : rows) {
      const Frame &f = daily.at(r.sym);
      size_t i = 0;
      while(i < f.key.size() && f.key[i] <= day) i++;
      if(i >= f.key.size()) continue;                       // outcome: no next day yet
      double o = f.o[i], h = f.h[i], c = f.c[i];
      events.push_back({r, day, o / r.close - 1, h / o - 1, c / r.close - 1, h / r.close - 1});
    }
  }
  std::set<std::pair<int64_t, std::string>> top5;
  for(int64_t day : days) {
    std::vector<const Event *> ds;
    for(auto &e : events) if(e.day == day && !e.r.kind.empty()) ds.push_back(&e);
    std::stable_sort(ds.begin(), ds.end(), [](const Event *a, const Event *b) { return -a->r.score.v < -b->r.score.v; });
    for(size_t k = 0; k < ds.size() && k < 5; k++) top5.insert({ds[k]->day, ds[k]->r.sym});
  }
  std::vector<std::string> names = {"all"};
  for(auto &p : POINTS) names.push_back(p.first);
  for(auto n : {"R1", "R5", "R6", "top5_score"}) names.push_back(n);
  ojson rep = ojson::object();
  for(auto &name : names) {
    std::vector<const Event *> sel;
    for(auto &e : events) {
      bool in;
      if(name == "all") in = true;
      else if(name == "R1" || name == "R5" || name == "R6") in = e.r.rule == name || (name == "R5" && e.r.rule == "R6");
      else if(name == "top5_score") in = top5.count({e.day, e.r.sym}) > 0;
      else in = std::find(e.r.signals.begin(), e.r.signals.end(), name) != e.r.signals.end();
      if(in) sel.push_back(&e);
    }
    if(sel.empty()) continue;
    std::set<int64_t> ds;
    size_t up = 0, r5 = 0, fp = 0;
    std::vector<double> gap, o2h, c2c, mr;
    for(auto *e : sel) {
      ds.insert(e->day);
      up += e->c2c > 0; r5 += e->maxrun >= run5; fp += e->maxrun < 0.02;
      gap.push_back(e->gap); o2h.push_back(e->o2h); c2c.push_back(e->c2c); mr.push_back(e->maxrun);
    }
    size_t n = sel.size();
    rep[name] = ojson{{"n", n}, {"days", ds.size()}, {"up", ratio(up, n)}, {"run5", ratio(r5, n)}, {"fp", ratio(fp, n)},
                      {"avg_gap", exact_mean(gap)}, {"avg_o2h", exact_mean(o2h)}, {"avg_c2c", exact_mean(c2c)},
                      {"avg_maxrun", exact_mean(mr)}};
  }
  if(write_odds) {
    fs::path ld = root / "screeners" / "sip" / "validation" / "nextday";
    fs::create_directories(ld);
    ojson odds = ojson::object();
    for(auto k : {"R1", "R5", "R6"}) if(rep.contains(k)) odds[k] = rep[k];
    write_file(ld / "odds.json", sipinputs::py_dumps(odds, 1));
  }
  if(!g_io.record.empty()) {
    g_io.meta = ojson::object();
    g_io.meta["start"] = iso_day(start); g_io.meta["end"] = iso_day(end); g_io.meta["keys"] = keys; g_io.meta["engine"] = "cpp";
    g_io.recorded["opra.json"] = sipinputs::py_dumps(g_io.opra);
    write_record();
  }
  printf("%-22s %5s %4s %5s %5s %5s %6s %6s %6s %6s\n", "signal", "n", "days", "up", "run5", "FP", "gap", "o2h", "c2c", "maxrun");
  for(auto it = rep.begin(); it != rep.end(); ++it) {
    const ojson &v = it.value();
    printf("%-22s %5lld %4lld %s %s %s %s %s %s %s\n", it.key().c_str(), (long long)v["n"].get<size_t>(), (long long)v["days"].get<size_t>(),
           pct_w(v["up"].get<double>(), 5, 0, false).c_str(), pct_w(v["run5"].get<double>(), 5, 0, false).c_str(),
           pct_w(v["fp"].get<double>(), 5, 0, false).c_str(), pct_w(v["avg_gap"].get<double>(), 6, 1, true).c_str(),
           pct_w(v["avg_o2h"].get<double>(), 6, 1, false).c_str(), pct_w(v["avg_c2c"].get<double>(), 6, 1, true).c_str(),
           pct_w(v["avg_maxrun"].get<double>(), 6, 1, false).c_str());
  }
  fflush(stdout);
  return 0;
}

// ------------------------------------------------------------------------------------------------- main
static int constants() {
  ojson o = ojson::object();
  o["LEVERAGED"] = LEVERAGED;
  o["WIDE_BAND"] = std::vector<std::string>(WIDE_BAND.begin(), WIDE_BAND.end());
  ojson g = ojson::object(); for(auto &kv : GROUPS) g[kv.first] = kv.second; o["GROUPS"] = g;
  ojson p = ojson::object(); for(auto &kv : POINTS) p[kv.first] = kv.second; o["POINTS"] = p;
  o["DEPTH_POINTS"] = DEPTH_POINTS; o["AH_POINTS"] = AH_POINTS; o["MAX_POINTS"] = max_points();
  o["OPTIONS_MAX"] = OPTIONS_MAX; o["OPRA_BARS"] = OPRA_BARS; o["MIN_PRICE"] = MIN_PRICE; o["MIN_DOLLAR_VOL"] = MIN_DOLLAR_VOL;
  o["LIST_SIZE"] = LIST_SIZE; o["COLUMNS"] = COLUMNS; o["SETUP_RULES"] = SETUP_RULES; o["DEFAULT_ODDS"] = default_odds();
  ojson r = ojson::object(); for(auto &kv : RATING) r[kv.first] = kv.second; o["RATING"] = r;
  printf("%s\n", sipinputs::py_dumps(o).c_str());
  return 0;
}

static int usage() {
  fprintf(stderr, "osa_sip_nextday scan --data-dir DIR [--phase close|after] [--now ISO] [--no-options] [--record DIR | --inputs DIR]\n"
                  "osa_sip_nextday review --data-dir DIR [--day YYYY-MM-DD] [--now ISO] [--record DIR | --inputs DIR]\n"
                  "osa_sip_nextday replay --data-dir DIR [--start D] [--end D] [--symbols A,B] [--options] [--write-odds]\n"
                  "                       [--now ISO] [--record DIR | --inputs DIR]\n"
                  "osa_sip_nextday constants\n");
  return 2;
}

int main(int argc, char **argv) {
  setenv("TZ", "America/New_York", 1);
  tzset();
  if(argc < 2) return usage();
  std::string cmd = argv[1], data, phase, now_s, day_s, record, inputs, start_s, end_s, symbols_s;
  bool no_options = false, options = false, write_odds = false;
  for(int i = 2; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::string { if(i + 1 >= argc) throw std::runtime_error("missing value for " + a); return argv[++i]; };
    try {
      if(a == "--data-dir" || a == "--data") data = val();
      else if(a == "--phase") phase = val();
      else if(a == "--now") now_s = val();
      else if(a == "--day") day_s = val();
      else if(a == "--record") record = val();
      else if(a == "--inputs") inputs = val();
      else if(a == "--no-options") no_options = true;
      else if(a == "--options") options = true;
      else if(a == "--write-odds") write_odds = true;
      else if(a == "--start") start_s = val();
      else if(a == "--end") end_s = val();
      else if(a == "--symbols") symbols_s = val();
      else if(a == "--log-level") val();
      else return usage();
    } catch(const std::exception &) { return usage(); }
  }
  if(cmd == "constants") return constants();
  if((cmd != "scan" && cmd != "review" && cmd != "replay") || data.empty()) return usage();
  if(!phase.empty() && phase != "close" && phase != "after") return usage();
  try {
    Now now = now_s.empty() ? clock_now() : parse_now(now_s);
    g_io.record = record; g_io.replay = inputs;
    g_data_root = data;
    if(!inputs.empty()) {
      g_io.meta = ojson::parse(read_file(fs::path(inputs) / "meta.json"));
      fs::path p = fs::path(inputs) / "opra.json";
      if(fs::exists(p)) g_io.opra = ojson::parse(read_file(p));
    }
    if(cmd == "replay") {
      int64_t end = end_s.empty() ? now.day() : parse_day(end_s);
      int64_t start = start_s.empty() ? now.day() - 365 : parse_day(start_s);
      std::vector<std::string> syms;
      std::stringstream ss(symbols_s);
      for(std::string t; std::getline(ss, t, ',');) syms.push_back(t);
      return replay(data, start, end, options, syms, 0.05, write_odds);
    }
    if(cmd == "scan") {
      // 'after' from 19:00 (16:00 on a 13:00 early close: the after-hours end moves with the close)
      if(phase.empty()) { struct tm t = now.l(); phase = t.tm_hour * 60 + t.tm_min >= osacal::shift_minute(19 * 60, close_minute_of(now.day())) ? "after" : "close"; }
      return scan(data, now, phase, !no_options);
    }
    return review(data, day_s.empty() ? now.day() : parse_day(day_s));
  } catch(const std::exception &e) {
    std::string msg = e.what();
    if(!g_key.empty()) msg = osafetch::redact(msg, {g_key, g_secret});
    logline("ERROR", "next-day " + cmd + " (C++) failed: " + msg);
    return 1;
  }
}
