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

// tam_data.h: the OSA TAM detailed reports' data for one ticker in C++ (osa_public osa_tam pipeline.analyze_ticker's
// data part: marketdata, options.analyze_options' contracts, options.analyze_gamma's Gamma / GEX, catalysts.get_catalysts,
// the slope of the last 20 closes). The Yahoo reads are raw, through python/osa_yahoo/ticker_serve.py (yfinance: Yahoo
// refuses plain HTTP clients); everything made from them is here. The answer has the shape the analysis reads
// (tam_run.h analyze_ticker): bars, slope20, contracts, atm_rows, expirations, options_today, catalysts, next_earnings,
// info and the *_error notes.
//
// Ties: the Python sorts with numpy's quicksort (catalysts by time, the four strikes nearest the price), whose order
// among equal keys is not defined (on AVX-512 it is the SIMD sort's). Here equal keys keep their order (stable).
//
// OSA_TAM_RECORD=DIR writes every raw Yahoo answer to DIR/<SYMBOL>.jsonl; OSA_TAM_REPLAY=DIR answers from those files
// (no child, no network: the tests).
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_TAM_DATA_H
#define OSA_TAM_DATA_H

#include <time.h>

#include <cmath>
#include <fstream>
#include <regex>

#include "tam_run.h"
#include "yahoo_serve.h"

namespace tam {

// the Yahoo reads: the child, a recording of it (OSA_TAM_RECORD), or a replay (OSA_TAM_REPLAY): hold/yahoo_serve.h
struct Yahoo : hold::YahooServe {
  bool start(const std::string &py, const Settings &s) { return hold::YahooServe::start(py, s.retries, s.retry_wait, s.request_delay, "OSA_TAM"); }
};

// ---- times: an instant (UTC epoch seconds) with its wall clock in a zone, or a naive wall clock (pandas' Timestamp)
struct Ts {
  bool nat = true, aware = false;
  double epoch = 0;                 // aware: the instant; naive: the wall clock read as UTC fields
  std::string tz;                   // aware: the zone
};

struct TzScope {                    // TZ set for a conversion (the run is one thread)
  std::string old; bool had = false;
  explicit TzScope(const std::string &tz) {
    const char *o = std::getenv("TZ");
    if(o) { had = true; old = o; }
    if(tz.empty()) unsetenv("TZ"); else setenv("TZ", tz.c_str(), 1);
    tzset();
  }
  ~TzScope() { if(had) setenv("TZ", old.c_str(), 1); else unsetenv("TZ"); tzset(); }
};

// wall clock fields (as UTC epoch of the fields) -> the instant in zone tz ('' = the system zone)
inline double wall_to_epoch(double wall, const std::string &tz) {
  time_t w = (time_t)std::floor(wall);
  double frac = wall - (double)w;
  struct tm tm{};
  gmtime_r(&w, &tm);
  TzScope z(tz);
  tm.tm_isdst = -1;
  time_t e = mktime(&tm);
  return (double)e + frac;
}
inline double epoch_to_wall(double epoch, const std::string &tz) {
  time_t e = (time_t)std::floor(epoch);
  double frac = epoch - (double)e;
  struct tm tm{};
  { TzScope z(tz); localtime_r(&e, &tm); }
  return (double)timegm(&tm) + frac;
}
inline double wall_of(const Ts &t) { return t.aware ? epoch_to_wall(t.epoch, t.tz) : t.epoch; }
inline std::string ts_text(const Ts &t, const char *fmt = "%Y-%m-%d %H:%M:%S") {
  time_t w = (time_t)std::floor(wall_of(t));
  struct tm tm{};
  gmtime_r(&w, &tm);
  char b[64];
  strftime(b, sizeof b, fmt, &tm);
  return b;
}
// (a - b).days: whole days, floored, of the difference (aware: elapsed time; naive: wall clock)
inline long long days_between(const Ts &a, const Ts &b) { return (long long)std::floor((a.epoch - b.epoch) / 86400.0); }
inline Ts normalize(const Ts &t) {
  Ts n = t;
  double wall = std::floor(wall_of(t) / 86400.0) * 86400.0;
  n.epoch = t.aware ? wall_to_epoch(wall, t.tz) : wall;
  return n;
}

// pd.to_datetime(text, errors='coerce') for the shapes Yahoo gives: a date, a date and time ('T' or ' ', seconds and
// fraction optional), a zone 'Z' or +HH:MM optional. naive=true: no zone given.
inline bool parse_time(const std::string &text, double &secs, bool &has_zone) {
  static const std::regex re(R"(^\s*(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(\.\d+)?)?)?\s*(Z|[+-]\d{2}:?\d{2})?\s*$)");
  std::smatch m;
  if(!std::regex_match(text, m, re)) return false;
  struct tm tm{};
  tm.tm_year = std::stoi(m[1]) - 1900; tm.tm_mon = std::stoi(m[2]) - 1; tm.tm_mday = std::stoi(m[3]);
  if(m[4].matched) { tm.tm_hour = std::stoi(m[4]); tm.tm_min = std::stoi(m[5]); }
  if(m[6].matched) tm.tm_sec = std::stoi(m[6]);
  if(tm.tm_mon < 0 || tm.tm_mon > 11 || tm.tm_mday < 1 || tm.tm_mday > 31 || tm.tm_hour > 23 || tm.tm_min > 59 || tm.tm_sec > 59) return false;
  secs = (double)timegm(&tm) + (m[7].matched ? std::stod("0" + m[7].str()) : 0.0);
  has_zone = m[8].matched;
  if(has_zone && m[8].str() != "Z") {
    std::string z = m[8].str();
    int sign = z[0] == '-' ? -1 : 1;
    z.erase(std::remove(z.begin(), z.end(), ':'), z.end());
    int hh = std::stoi(z.substr(1, 2)), mm = std::stoi(z.substr(3, 2));
    secs -= sign * (hh * 3600 + mm * 60);
  }
  return true;
}

// catalysts.to_market_time: epoch numbers are UTC; text with a zone is converted; without a zone it is US Eastern;
// then the price data's zone (naive when the price data is naive, as US Eastern wall clock)
inline Ts to_market_time(const J &value, const std::string &tz) {
  Ts t;
  const std::string ET = "America/New_York";
  double instant;
  if(value.is_null()) return t;
  if(value.is_number() && !value.is_boolean()) instant = value.get<double>();
  else {
    std::string s = value.is_string() ? value.get<std::string>() : py_str(value);
    if(s.empty()) return t;
    double secs; bool zone;
    if(!parse_time(s, secs, zone)) return t;
    instant = zone ? secs : wall_to_epoch(secs, ET);
  }
  t.nat = false;
  if(!tz.empty()) { t.aware = true; t.tz = tz; t.epoch = instant; }
  else { t.aware = false; t.epoch = epoch_to_wall(instant, ET); }
  return t;
}

// ---- the raw frames
struct Raw {                         // a frame as ticker_serve sends it
  std::vector<std::string> cols, dtypes;
  std::vector<std::vector<J>> rows;
  bool empty() const { return rows.empty(); }
  int ci(const std::string &c) const { auto it = std::find(cols.begin(), cols.end(), c); return it == cols.end() ? -1 : (int)(it - cols.begin()); }
};
inline Raw raw_of(const J &j) {
  Raw r;
  if(!j.is_object()) return r;
  for(auto &c : j["columns"]) r.cols.push_back(c.get<std::string>());
  for(auto &d : j["dtypes"]) r.dtypes.push_back(d.get<std::string>());
  for(auto &x : j["rows"]) { std::vector<J> row; for(auto &v : x) row.push_back(v); r.rows.push_back(row); }
  return r;
}
inline J frame_json(const Raw &r) {
  J rows = J::array();
  for(auto &x : r.rows) { J a = J::array(); for(auto &v : x) a.push_back(v); rows.push_back(a); }
  return J{{"columns", r.cols}, {"dtypes", r.dtypes}, {"rows", rows}};
}

inline bool is_int_dtype(const std::string &d) { return d.rfind("int", 0) == 0 || d.rfind("uint", 0) == 0; }
inline bool is_float_dtype(const std::string &d) { return d.rfind("float", 0) == 0; }

// pd.concat(frames, ignore_index=True): the columns in order of first sight; each column's dtype is the frames' common
// one (int + float -> float64; a column missing from a frame is NaN there: int -> float64, bool -> object)
inline Raw concat(const std::vector<Raw> &frames) {
  Raw out;
  for(auto &f : frames) for(auto &c : f.cols) if(out.ci(c) < 0) out.cols.push_back(c);
  for(auto &c : out.cols) {
    std::string common;
    bool missing = false, first = true;
    for(auto &f : frames) {
      int i = f.ci(c);
      if(i < 0) { missing = true; continue; }
      std::string d = f.dtypes[(size_t)i];
      if(first) { common = d; first = false; continue; }
      if(d == common) continue;
      if((is_int_dtype(d) || is_float_dtype(d)) && (is_int_dtype(common) || is_float_dtype(common))) common = "float64";
      else common = "object";
    }
    if(missing) {
      if(is_int_dtype(common)) common = "float64";
      else if(common == "bool") common = "object";
    }
    out.dtypes.push_back(common);
  }
  for(auto &f : frames) for(auto &row : f.rows) {
    std::vector<J> r;
    for(size_t k = 0; k < out.cols.size(); k++) {
      int i = f.ci(out.cols[k]);
      J v = i < 0 ? J() : row[(size_t)i];
      if(is_float_dtype(out.dtypes[k]) && v.is_number() && !v.is_boolean()) v = J(v.get<double>());
      r.push_back(v);
    }
    out.rows.push_back(r);
  }
  return out;
}

// pd.to_numeric(column, errors='coerce').fillna(0) in place (a missing column: 0.0 float64 at the end)
inline void numeric_fill(Raw &c, const std::string &col) {
  int i = c.ci(col);
  if(i < 0) {
    c.cols.push_back(col); c.dtypes.push_back("float64");
    for(auto &r : c.rows) r.push_back(J(0.0));
    return;
  }
  size_t k = (size_t)i;
  std::string d = c.dtypes[k];
  if(is_int_dtype(d)) return;
  if(is_float_dtype(d)) { for(auto &r : c.rows) if(!r[k].is_number()) r[k] = J(0.0); return; }
  // object: numbers stay, text that parses becomes a number, anything else NaN; all whole numbers -> int64
  bool all_int = true;
  std::vector<std::optional<double>> vals;
  for(auto &r : c.rows) {
    const J &v = r[k];
    if(v.is_boolean()) { vals.push_back(v.get<bool>() ? 1.0 : 0.0); continue; }
    if(v.is_number_integer()) { vals.push_back(v.get<double>()); continue; }
    if(v.is_number()) { vals.push_back(v.get<double>()); all_int = false; continue; }
    double x;
    if(v.is_string() && parse_float(v.get<std::string>(), x)) {
      long long n;
      if(!parse_int(v.get<std::string>(), n)) all_int = false;
      vals.push_back(x);
      continue;
    }
    vals.push_back(std::nullopt); all_int = false;
  }
  c.dtypes[k] = all_int ? "int64" : "float64";
  for(size_t r = 0; r < c.rows.size(); r++) {
    double x = vals[r] ? *vals[r] : 0.0;
    c.rows[r][k] = all_int ? J((long long)x) : J(x);
  }
}

inline double cell(const Raw &c, size_t r, int col) {
  if(col < 0) return NAN;
  const J &v = c.rows[r][(size_t)col];
  if(v.is_boolean()) return v.get<bool>() ? 1 : 0;
  return v.is_number() ? v.get<double>() : NAN;
}

inline int64_t local_day(const std::string &ymd) { int64_t d = 0; hold::parse_day(ymd.substr(0, 10), d); return d; }

// options.bs_gamma for one contract (numpy's order of operations)
inline double bs_gamma(double spot, double strike, double years, double iv, double rate) {
  if(!(iv > 0)) iv = NAN;
  years = std::max(years, 1.0 / 365);
  if(!(strike > 0)) strike = NAN;
  double d1 = (std::log(spot / strike) + (rate + iv * iv / 2) * years) / (iv * std::sqrt(years));
  return std::exp(-(d1 * d1) / 2) / std::sqrt(2 * M_PI) / (spot * iv * std::sqrt(years));
}

// numpy.polyfit(arange(n), y, 1)[0]: the least squares slope (centered, which is what lstsq's scaled solve gives within
// a few ulps)
inline double polyfit_slope(const Col &y) {
  size_t n = y.size();
  if(n < 2) return 0.0;
  double mx = (double)(n - 1) / 2.0, my = 0;
  for(double v : y) my += v;
  my /= (double)n;
  double sxy = 0, sxx = 0;
  for(size_t i = 0; i < n; i++) { double dx = (double)i - mx; sxy += dx * (y[i] - my); sxx += dx * dx; }
  return sxy / sxx;
}

// ---- catalysts.get_catalysts
struct CatRow { Ts when; std::string type, tags, detail, source, url; };

inline std::string tag_headline(const std::string &title) {
  static const std::vector<std::pair<std::string, std::regex>> tags = [] {
    std::vector<std::pair<std::string, std::regex>> t;
    auto add = [&](const char *n, const char *p) { t.push_back({n, std::regex(p, std::regex::ECMAScript | std::regex::icase)}); };
    add("Earnings", R"(earnings|quarter|q[1-4]\b|revenue|eps|results|profit)");
    add("Guidance", R"(guidance|outlook|forecast|raises|lowers|cuts)");
    add("Analyst", R"(upgrade|downgrade|price target|initiat|overweight|underweight|outperform|neutral rating)");
    add("M&A", R"(acqui|merger|buyout|takeover|deal to buy|to be bought)");
    add("Regulatory", R"(fda|sec\b|approval|antitrust|regulator|probe|investigation|ftc|doj)");
    add("Legal", R"(lawsuit|sues|settle|court|verdict)");
    add("Capital", R"(offering|buyback|repurchase|dividend|split|debt|notes due)");
    add("Product", R"(launch|unveil|release|partnership|contract|order)");
    add("Management", R"(\bceo\b|\bcfo\b|resign|appoint|steps down|executive)");
    add("Short squeeze", R"(short squeeze|short sellers?|short interest|squeez)");
    return t;
  }();
  std::string out;
  for(auto &t : tags) if(std::regex_search(title, t.second)) out += (out.empty() ? "" : ", ") + t.first;
  return out.empty() ? "General" : out;
}

inline std::string strip_ws(const std::string &s) {
  size_t a = s.find_first_not_of(" \t\r\n\f\v"), b = s.find_last_not_of(" \t\r\n\f\v");
  return a == std::string::npos ? "" : s.substr(a, b - a + 1);
}
inline bool truthy(const J &v) {               // Python's `x or ...`
  if(v.is_null()) return false;
  if(v.is_boolean()) return v.get<bool>();
  if(v.is_number()) return v.get<double>() != 0 || std::isnan(v.get<double>());
  if(v.is_string()) return !v.get<std::string>().empty();
  return !v.empty();
}
// f"{x}" of a cell: None for a missing object cell, nan for a missing float cell
inline std::string fstr(const J &v, bool float_col) { if(v.is_null()) return float_col ? "nan" : "None"; return py_str(v); }

struct Catalysts { J frame; std::string next_earnings; };   // next_earnings '' = NaT

inline Catalysts get_catalysts(Yahoo &y, const std::string &symbol, const std::string &tz, const Ts &now_utc, const Settings &s, const LogFn &tlog) {
  // now = to_market_time(pd.Timestamp.now(tz='UTC').isoformat(), tz)
  Ts now;
  now.nat = false;
  if(!tz.empty()) { now.aware = true; now.tz = tz; now.epoch = now_utc.epoch; } else { now.epoch = epoch_to_wall(now_utc.epoch, "America/New_York"); }
  std::vector<CatRow> rows;
  // news: two layouts have been returned over time, so both are read
  J news = J::array();
  try { news = y.ask(J{{"op", "news"}, {"symbol", symbol}})["news"]; }
  catch(const std::exception &e) { tlog("WARNING", std::string("news unavailable: ") + e.what()); }
  if(news.is_array()) for(auto &item : news) {
    if(!item.is_object()) continue;
    J content = item.contains("content") ? item["content"] : item;
    if(!truthy(content)) content = J::object();
    if(!content.is_object()) continue;
    std::string title = content.contains("title") && content["title"].is_string() ? strip_ws(content["title"].get<std::string>()) : "";
    J when_v = truthy(jget(content, "pubDate")) ? content["pubDate"] : truthy(jget(content, "displayTime")) ? content["displayTime"] : jget(item, "providerPublishTime");
    Ts when = to_market_time(when_v, tz);
    J provider = jget(content, "provider");
    J source = provider.is_object() ? jget(provider, "displayName") : (item.contains("publisher") ? item["publisher"] : J(""));
    J canonical = jget(content, "canonicalUrl");
    J url = canonical.is_object() ? jget(canonical, "url") : (item.contains("link") ? item["link"] : J(""));
    if(!title.empty() && !when.nat && days_between(now, when) <= s.news_days)
      rows.push_back({when, "News", tag_headline(title), title, truthy(source) ? py_str(source) : "", truthy(url) ? py_str(url) : ""});
  }
  // analyst upgrades / downgrades
  J grades;
  try { grades = y.ask(J{{"op", "upgrades"}, {"symbol", symbol}})["upgrades"]; }
  catch(const std::exception &e) { tlog("WARNING", std::string("analyst actions unavailable: ") + e.what()); }
  if(grades.is_object()) {
    Raw g = raw_of(grades);
    auto col = [&](const char *n) { return g.ci(n); };
    int gd = col("GradeDate"), fi = col("Firm"), ac = col("Action"), fr = col("FromGrade"), to = col("ToGrade");
    auto getv = [&](size_t r, int c) { return c < 0 ? J("") : g.rows[r][(size_t)c]; };
    auto isf = [&](int c) { return c >= 0 && is_float_dtype(g.dtypes[(size_t)c]); };
    for(size_t r = 0; r < g.rows.size(); r++) {
      J gdv = getv(r, gd);
      Ts when = to_market_time(J(gd < 0 ? std::string("None") : fstr(gdv, isf(gd))), tz);
      if(when.nat || days_between(now, when) > s.analyst_days) continue;
      J from = getv(r, fr);
      std::string fromt = truthy(from) || (from.is_null() && isf(fr)) ? fstr(from, isf(fr)) : "";
      std::string detail = fstr(getv(r, fi), isf(fi)) + ": " + fstr(getv(r, ac), isf(ac)) + " " + fromt + " -> " + fstr(getv(r, to), isf(to));
      detail = std::regex_replace(detail, std::regex(R"(\s+)"), " ");
      J firm = getv(r, fi);
      rows.push_back({when, "Analyst", "Analyst", detail, truthy(firm) || (firm.is_null() && isf(fi)) ? fstr(firm, isf(fi)) : "", ""});
    }
  }
  // upcoming earnings and ex-dividend dates
  std::string next;
  J cal;
  try { cal = y.ask(J{{"op", "calendar"}, {"symbol", symbol}})["calendar"]; }
  catch(const std::exception &e) { tlog("WARNING", std::string("earnings calendar unavailable: ") + e.what()); }
  if(cal.is_object()) {
    J earnings = jget(cal, "Earnings Date");
    if(!earnings.is_array()) earnings = J::array({earnings});
    std::vector<Ts> upcoming;
    Ts today0 = normalize(now);
    for(auto &d : earnings) {
      if(d.is_null()) continue;
      Ts t = to_market_time(J(py_str(d)), tz);
      if(!t.nat && t.epoch >= today0.epoch) upcoming.push_back(t);
    }
    if(!upcoming.empty()) {
      Ts best = upcoming[0];
      for(auto &t : upcoming) if(t.epoch < best.epoch) best = t;
      next = ts_text(best);
      rows.push_back({best, "Earnings (upcoming)", "Earnings", "Next earnings report " + ts_text(best, "%Y-%m-%d"), "Earnings calendar", ""});
    }
    if(cal.contains("Ex-Dividend Date") && !cal["Ex-Dividend Date"].is_null()) {
      Ts when = to_market_time(J(py_str(cal["Ex-Dividend Date"])), tz);
      if(!when.nat && std::llabs(days_between(when, now)) <= std::max(s.news_days, 30))
        rows.push_back({when, "Ex-dividend", "Capital", "Ex-dividend date " + ts_text(when, "%Y-%m-%d"), "Dividend calendar", ""});
    }
  }
  std::stable_sort(rows.begin(), rows.end(), [](const CatRow &a, const CatRow &b) { return a.when.epoch < b.when.epoch; });
  J out_rows = J::array();
  long long n = 1;
  for(auto &r : rows) out_rows.push_back(J::array({n++, ts_text(r.when), r.type, r.tags, r.detail, r.source, r.url}));
  J frame = {{"columns", {"Number", "Timestamp", "Type", "Tags", "Detail", "Source", "URL"}},
             {"dtypes", {"int64", "object", "object", "object", "object", "object", "object"}}, {"rows", out_rows}};
  return {frame, next};
}

// ---- pipeline.analyze_ticker's data: the answer analyze_ticker reads
inline J ticker_data(Yahoo &y, const std::string &symbol, const Settings &s, const std::string &now_local, const LogFn &tlog) {
  J out = J::object();
  out["symbol"] = symbol;
  tlog("INFO", "downloading " + s.history_period() + " of " + s.interval + " bars");
  J bars;
  try {
    bars = y.ask(J{{"op", "history"}, {"symbol", symbol}, {"period", s.history_period()}, {"interval", s.interval}})["bars"];
    size_t n = bars["index"].size();
    if((long long)n < s.min_bars) {
      out["error"] = "only " + std::to_string(n) + " bars returned, need at least " + std::to_string(s.min_bars); out["error_kind"] = "data"; return out;
    }
  } catch(const Yahoo::YahooError &e) {
    if(e.type == "DataError") { out["error"] = e.what(); out["error_kind"] = "data"; }
    else { out["error"] = e.type + ": " + e.what(); out["error_kind"] = "other"; }
    return out;
  }
  out["bars"] = bars;
  Col closes;
  for(auto &x : bars["c"]) closes.push_back(x.is_number() ? x.get<double>() : NAN);
  Col last20(closes.end() - (long)std::min<size_t>(20, closes.size()), closes.end());
  out["slope20"] = polyfit_slope(last20);
  double price = closes.empty() ? NAN : closes.back();
  std::string tz = bars["tz"].is_string() ? bars["tz"].get<std::string>() : "";

  // the clock: today (local, as pd.Timestamp.now().normalize()) and now (the local wall clock as an instant)
  double now_wall; bool z;
  parse_time(now_local, now_wall, z);
  Ts now_utc; now_utc.nat = false; now_utc.aware = true; now_utc.tz = "UTC"; now_utc.epoch = wall_to_epoch(now_wall, "");
  std::string today = now_local.substr(0, 10);
  int64_t td = local_day(today);

  // options.analyze_options: the contracts of the expirations within option_days, then analyze_gamma's Gamma and GEX
  Raw contracts;
  std::vector<std::string> exps;
  try {
    J all = y.ask(J{{"op", "options"}, {"symbol", symbol}})["expirations"];
    for(auto &e : all) {
      std::string x = e.get<std::string>();
      long long d = local_day(x) - td;
      if(d >= 0 && d <= s.option_days) exps.push_back(x);
      if((int)exps.size() >= s.max_expirations) break;
    }
    std::vector<Raw> frames;
    for(auto &e : exps) {
      J ch = y.ask(J{{"op", "chain"}, {"symbol", symbol}, {"expiration", e}});
      for(auto kind : {std::make_pair("Call", "calls"), std::make_pair("Put", "puts")}) {
        Raw t = raw_of(ch[kind.second]);
        if(t.empty()) continue;
        t.cols.insert(t.cols.begin(), {"Type", "Expiration"});
        t.dtypes.insert(t.dtypes.begin(), {"object", "object"});
        for(auto &r : t.rows) r.insert(r.begin(), {J(kind.first), J(e)});
        frames.push_back(t);
      }
    }
    if(!exps.empty() && !frames.empty()) {
      contracts = concat(frames);
      for(const char *c : {"volume", "openInterest", "impliedVolatility", "lastPrice", "strike"}) numeric_fill(contracts, c);
    }
    out["options_error"] = nullptr;
  } catch(const std::exception &e) {
    tlog("WARNING", std::string("options unavailable: ") + e.what());
    contracts = Raw(); exps.clear();
    out["options_error"] = e.what();
  }
  if(!contracts.empty()) {
    int ty = contracts.ci("Type"), ex = contracts.ci("Expiration"), st = contracts.ci("strike"), vo = contracts.ci("volume"),
        oi = contracts.ci("openInterest"), iv = contracts.ci("impliedVolatility");
    contracts.cols.push_back("Unusual"); contracts.dtypes.push_back("bool");
    for(size_t r = 0; r < contracts.rows.size(); r++) {
      double v = cell(contracts, r, vo), o = cell(contracts, r, oi);
      contracts.rows[r].push_back(J(v > o && v >= s.unusual_volume));
    }
    contracts.cols.push_back("Gamma"); contracts.dtypes.push_back("float64");
    contracts.cols.push_back("GEX"); contracts.dtypes.push_back("float64");
    for(size_t r = 0; r < contracts.rows.size(); r++) {
      double days = std::max<double>((double)(local_day(contracts.rows[r][(size_t)ex].get<std::string>()) - td), 0.0);
      double g = bs_gamma(price, cell(contracts, r, st), days / 365, cell(contracts, r, iv), s.rate);
      double sign = contracts.rows[r][(size_t)ty] == "Call" ? 1 : -1;
      double gex = sign * (std::isnan(g) ? 0.0 : g) * cell(contracts, r, oi) * 100 * (price * price) * 0.01;
      contracts.rows[r].push_back(std::isnan(g) ? J() : J(g));
      contracts.rows[r].push_back(std::isnan(gex) ? J() : J(gex));
    }
    out["contracts"] = frame_json(contracts);
    // the four strikes nearest the price of the nearest expiration (ties in row order)
    std::vector<std::pair<double, long long>> near;
    for(size_t r = 0; r < contracts.rows.size(); r++)
      if(contracts.rows[r][(size_t)ex] == exps[0]) near.push_back({std::fabs(cell(contracts, r, st) - price), (long long)r});
    std::stable_sort(near.begin(), near.end(), [](auto &a, auto &b) {
      if(std::isnan(a.first)) return false;
      if(std::isnan(b.first)) return true;
      return a.first < b.first;
    });
    J atm = J::array();
    for(size_t k = 0; k < near.size() && k < 4; k++) atm.push_back(near[k].second);
    out["atm_rows"] = atm;
  } else out["contracts"] = nullptr;
  std::string exp_text;
  for(size_t i = 0; i < exps.size() && !contracts.empty(); i++) exp_text += (i ? ", " : "") + exps[i];
  out["expirations"] = exp_text;
  out["options_today"] = today;

  try {
    Catalysts c = get_catalysts(y, symbol, tz, now_utc, s, tlog);
    out["catalysts"] = c.frame;
    out["next_earnings"] = c.next_earnings.empty() ? J() : J(c.next_earnings);
    out["catalysts_error"] = nullptr;
  } catch(const std::exception &e) {
    tlog("WARNING", std::string("catalysts unavailable: ") + e.what());
    out["catalysts"] = J{{"columns", {"Number", "Timestamp", "Type", "Tags", "Detail", "Source", "URL"}},
                         {"dtypes", {"int64", "object", "object", "object", "object", "object", "object"}}, {"rows", J::array()}};
    out["next_earnings"] = nullptr;
    out["catalysts_error"] = e.what();
  }
  try {
    out["info"] = y.ask(J{{"op", "info"}, {"symbol", symbol}})["info"];
    out["info_error"] = nullptr;
  } catch(const std::exception &e) {
    tlog("WARNING", std::string("short interest unavailable: ") + e.what());
    out["info"] = J::object();
    out["info_error"] = e.what();
  }
  return out;
}

// the run CSV's order: sort_values('Bullish_Score', ascending=False), NaN last (equal scores keep their order)
inline std::vector<long long> summary_order(const std::vector<std::optional<double>> &scores) {
  std::vector<long long> idx(scores.size());
  for(size_t i = 0; i < idx.size(); i++) idx[i] = (long long)i;
  std::stable_sort(idx.begin(), idx.end(), [&](long long a, long long b) {
    auto x = scores[(size_t)a], y = scores[(size_t)b];
    bool xn = !x || std::isnan(*x), yn = !y || std::isnan(*y);
    if(xn || yn) return !xn && yn;
    return *x > *y;
  });
  return idx;
}

}  // namespace tam

#endif
