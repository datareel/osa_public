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
// cone_model.h: the forecast cone's inputs, features and the
// evaluation of forecast_model.json, header only.
//
// The specification is python/osa_sip/osa_sip/forecast/spec.py:
// this file does the same steps in the same order, and
// tests/test_forecast.py checks the two agree to 1e-6 on the same
// inputs. Change one, change the other.
//
// Times are US Eastern wall clock: a bar is (date, start minute of
// the day); the run stamp is YYYYmmdd_HHMMSS. The origin of a
// forecast is the last FINAL bar that ended at or before the run
// time, so a forecast never sees a bar that was still open.
// ----------------------------------------------------------- //
#ifndef OSA_CONE_MODEL_H
#define OSA_CONE_MODEL_H

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <limits>
#include <map>
#include <sstream>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"

namespace cone {

using json = nlohmann::json;

static const int HORIZONS[] = {5, 15, 30, 60, 120, 240};    // 120 / 240: the class cones (SIP spike, 11/25)
static const int N_H = 6;
static const int BAR_HORIZONS[] = {5, 15, 30, 60};               // the bars model (forecast_model.json, osa_forecast_fit)
static const int BAR_N_H = 4;
static const double TAUS[] = {0.10, 0.25, 0.50, 0.75, 0.90};
static const char *TAU_KEYS[] = {"q10", "q25", "q50", "q75", "q90"};
static const int BAR_MIN = 5;
static const int RV_BARS = 12;
static const int RV_MIN_RETURNS = 3;
static const int BARS_PER_DAY = 78;
static const double SIGMA_DEFAULT = 0.004;
static const double SIGMA_FLOOR = 0.0005;
static const int TOD_BUCKET_MIN = 30;
static const int TOD_BUCKETS = 32;
static const double FEATURE_CLIP = 5.0;
static const double CAL_MIN = 0.5, CAL_MAX = 2.5;
static const double NORMAL_Z[] = {-1.2815515655446004, -0.6744897501960817, 0.0, 0.6744897501960817,
                                  1.2815515655446004};
static const double DIP_DEFAULT_Z = 0.6744897501960817;
static const int MODEL_FORMAT = 1;
static const int MODEL_MAX_AGE_DAYS = 7;
static const char *FEATURES[] = {"r1", "r3", "r6", "vwap", "open", "rvol", "gap", "score", "buy", "t1", "stop",
                                 "spy", "minutes", "regadj"};
static const int N_F = 14;

inline double nan() { return std::numeric_limits<double>::quiet_NaN(); }
inline bool isnum(double x) { return std::isfinite(x); }

inline int session_start(const std::string &s) { return s == "pre" ? 240 : s == "regular" ? 570 : 960; }
inline int session_end(const std::string &s) { return s == "pre" ? 570 : s == "regular" ? 960 : 1200; }

inline std::string hhmm(int m) {
  char b[24];
  snprintf(b, sizeof(b), "%02d:%02d", m / 60, m % 60);
  return b;
}

// A list cell as a number: '', 'nan', '12.3%', '$4.10', '1,234' handled; NaN when not a number
inline double num(const std::string &text) {
  std::string s;
  for(char c : text) if(c != ',' && c != '$') s += c;
  while(!s.empty() && isspace((unsigned char)s.back())) s.pop_back();
  while(!s.empty() && s.back() == '%') s.pop_back();
  size_t a = 0;
  while(a < s.size() && isspace((unsigned char)s[a])) a++;
  s = s.substr(a);
  while(!s.empty() && isspace((unsigned char)s.back())) s.pop_back();
  if(s.empty()) return nan();
  char *end = nullptr;
  double v = strtod(s.c_str(), &end);
  if(!end || *end != '\0') return nan();
  return isnum(v) ? v : nan();
}

// ----------------------------------------------------------- //
// CSV (RFC 4180: quoted fields, doubled quotes, newlines in quotes)
// ----------------------------------------------------------- //
inline bool read_csv(const std::string &path, std::vector<std::vector<std::string>> &rows) {
  std::ifstream in(path, std::ios::binary);
  if(!in) return false;
  std::stringstream ss;
  ss << in.rdbuf();
  std::string t = ss.str();
  if(t.size() >= 3 && (unsigned char)t[0] == 0xEF && (unsigned char)t[1] == 0xBB && (unsigned char)t[2] == 0xBF)
    t.erase(0, 3);
  std::vector<std::string> row;
  std::string field;
  bool q = false, any = false;
  for(size_t i = 0; i < t.size(); i++) {
    char c = t[i];
    if(q) {
      if(c == '"') {
        if(i + 1 < t.size() && t[i + 1] == '"') { field += '"'; i++; }
        else q = false;
      } else field += c;
      continue;
    }
    if(c == '"') { q = true; any = true; }
    else if(c == ',') { row.push_back(field); field.clear(); any = true; }
    else if(c == '\r') {}
    else if(c == '\n') {
      if(any || !field.empty()) { row.push_back(field); rows.push_back(row); }
      row.clear(); field.clear(); any = false;
    } else { field += c; any = true; }
  }
  if(any || !field.empty()) { row.push_back(field); rows.push_back(row); }
  return true;
}

typedef std::map<std::string, std::string> Row;

inline std::string upper_trim(std::string s) {
  size_t a = 0;
  while(a < s.size() && isspace((unsigned char)s[a])) a++;
  s = s.substr(a);
  while(!s.empty() && isspace((unsigned char)s.back())) s.pop_back();
  for(auto &c : s) c = (char)toupper((unsigned char)c);
  return s;
}

inline std::vector<Row> read_list(const std::string &path) {
  std::vector<Row> out;
  std::vector<std::vector<std::string>> rows;
  if(!read_csv(path, rows) || rows.empty()) return out;
  const auto &hdr = rows[0];
  for(size_t r = 1; r < rows.size(); r++) {
    Row row;
    for(size_t c = 0; c < hdr.size() && c < rows[r].size(); c++) row[hdr[c]] = rows[r][c];
    std::string t = upper_trim(row["Ticker"]);
    if(t.empty()) continue;
    row["Ticker"] = t;
    out.push_back(row);
  }
  return out;
}

inline double pick_value(const Row &row, std::initializer_list<const char *> names) {
  for(const char *n : names) {
    auto it = row.find(n);
    if(it == row.end()) continue;
    double v = num(it->second);
    if(isnum(v)) return v;
  }
  return nan();
}

// ----------------------------------------------------------- //
// Bars
// ----------------------------------------------------------- //
struct Bar {
  std::string date;
  int start = 0, end = 0;
  double o = 0, h = 0, l = 0, c = 0, v = 0;
  bool final_ = true;
};

typedef std::map<std::string, std::vector<Bar>> BarMap;

inline BarMap read_bars(const std::string &path) {
  BarMap out;
  std::vector<std::vector<std::string>> rows;
  if(!read_csv(path, rows) || rows.empty()) return out;
  std::map<std::string, int> col;
  for(size_t i = 0; i < rows[0].size(); i++) col[rows[0][i]] = (int)i;
  auto get = [&](const std::vector<std::string> &r, const char *k) -> std::string {
    auto it = col.find(k);
    return it != col.end() && it->second < (int)r.size() ? r[it->second] : std::string();
  };
  std::map<std::string, std::map<std::pair<std::string, int>, Bar>> tmp;
  for(size_t i = 1; i < rows.size(); i++) {
    const auto &r = rows[i];
    std::string sym = upper_trim(get(r, "symbol"));
    std::string t = get(r, "time_et");
    size_t a = 0;
    while(a < t.size() && isspace((unsigned char)t[a])) a++;
    t = t.substr(a);
    if(sym.empty() || t.size() < 16) continue;
    if(!isdigit((unsigned char)t[11]) || !isdigit((unsigned char)t[12]) || !isdigit((unsigned char)t[14]) ||
       !isdigit((unsigned char)t[15])) continue;
    Bar b;
    b.date = t.substr(0, 10);
    b.start = atoi(t.substr(11, 2).c_str()) * 60 + atoi(t.substr(14, 2).c_str());
    b.end = b.start + BAR_MIN;
    b.o = num(get(r, "open")); b.h = num(get(r, "high")); b.l = num(get(r, "low")); b.c = num(get(r, "close"));
    double v = num(get(r, "volume"));
    if(!(isnum(b.o) && b.o > 0 && isnum(b.h) && b.h > 0 && isnum(b.l) && b.l > 0 && isnum(b.c) && b.c > 0)) continue;
    b.v = isnum(v) ? v : 0.0;
    std::string f = get(r, "final");
    std::string fl;
    for(char ch : f) if(!isspace((unsigned char)ch)) fl += (char)tolower((unsigned char)ch);
    if(fl.empty()) fl = "1";                    // no column or an empty cell: final (as spec.read_bars)
    b.final_ = !(fl == "0" || fl == "false" || fl == "no");
    tmp[sym][{b.date, b.start}] = b;
  }
  for(auto &kv : tmp) {
    auto &v = out[kv.first];
    for(auto &b : kv.second) v.push_back(b.second);
  }
  return out;
}

inline int origin_index(const std::vector<Bar> &bars, const std::string &day, int now_min) {
  int best = -1;
  for(size_t i = 0; i < bars.size(); i++) {
    const Bar &b = bars[i];
    if(b.date == day && b.final_ && b.start >= 240 && b.end <= now_min) best = (int)i;
  }
  return best;
}

inline std::vector<Bar> today_upto(const std::vector<Bar> &bars, const std::string &day, int k) {
  std::vector<Bar> out;
  for(int i = 0; i <= k && i < (int)bars.size(); i++)
    if(bars[i].date == day && bars[i].start >= 240) out.push_back(bars[i]);
  return out;
}

inline double realized_sigma(const std::vector<double> &closes) {
  size_t n = closes.size();
  size_t from = n > (size_t)RV_BARS ? n - RV_BARS : 1;
  if(from < 1) from = 1;
  double s = 0;
  int cnt = 0;
  for(size_t i = from; i < n; i++) {
    double r = std::log(closes[i] / closes[i - 1]);
    s += r * r;
    cnt++;
  }
  if(cnt < RV_MIN_RETURNS) return nan();
  return std::sqrt(s / cnt);
}

inline std::vector<double> closes_of(const std::vector<Bar> &bars) {
  std::vector<double> c;
  for(auto &b : bars) c.push_back(b.c);
  return c;
}

inline double base_sigma(const std::vector<Bar> &today, double atr_pct) {
  double rv = realized_sigma(closes_of(today));
  double atr5 = isnum(atr_pct) && atr_pct > 0 ? atr_pct / 100.0 / std::sqrt((double)BARS_PER_DAY) : nan();
  double s;
  if(isnum(rv) && isnum(atr5)) s = std::sqrt(0.5 * rv * rv + 0.5 * atr5 * atr5);
  else if(isnum(rv)) s = rv;
  else if(isnum(atr5)) s = atr5;
  else s = SIGMA_DEFAULT;
  return std::max(s, SIGMA_FLOOR);
}

inline int tod_bucket(int minute) {
  int b = (minute - 240) / TOD_BUCKET_MIN;
  if(minute - 240 < 0) b = 0;      // python floors; minute >= 240 always here
  return std::min(TOD_BUCKETS - 1, std::max(0, b));
}

// ----------------------------------------------------------- //
// The model
// ----------------------------------------------------------- //
struct Model {
  bool ok = false;                 // usable (format, age): else the baseline everywhere
  std::string version, fit_date;
  std::vector<double> mean, sd;
  json j;                          // the whole file (heads read from it)
  json cal;                        // calibration.json
};

inline bool vec_of(const json &node, std::vector<double> &out) {
  out.clear();
  if(!node.is_array() || node.empty()) return false;
  for(auto &x : node) {
    if(!x.is_number()) return false;
    double v = x.get<double>();
    if(!isnum(v)) return false;
    out.push_back(v);
  }
  return true;
}

inline long days_from_civil(int y, unsigned m, unsigned d) {
  y -= m <= 2;
  const long era = (y >= 0 ? y : y - 399) / 400;
  const unsigned yoe = (unsigned)(y - era * 400);
  const unsigned doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
  const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return era * 146097 + (long)doe - 719468;
}

inline bool iso_days(const std::string &s, long &out) {
  int y, m, d;
  if(s.size() < 10 || sscanf(s.c_str(), "%4d-%2d-%2d", &y, &m, &d) != 3) return false;
  out = days_from_civil(y, (unsigned)m, (unsigned)d);
  return true;
}

inline Model load_model(const std::string &model_path, const std::string &cal_path, const std::string &day) {
  Model m;
  try {
    std::ifstream in(cal_path);
    if(in) in >> m.cal;
  } catch(...) { m.cal = json::object(); }
  if(!m.cal.is_object()) m.cal = json::object();
  try {
    std::ifstream in(model_path);
    if(!in) return m;
    in >> m.j;
  } catch(...) { return m; }
  if(!m.j.is_object() || !m.j.contains("format") || !m.j["format"].is_number_integer() ||
     m.j["format"].get<int>() != MODEL_FORMAT) return m;
  m.fit_date = m.j.value("fit_date", std::string());
  m.version = m.j.value("version", std::string());
  long fd, dd;
  if(!iso_days(m.fit_date.substr(0, std::min<size_t>(10, m.fit_date.size())), fd) || !iso_days(day, dd)) return m;
  if(dd - fd > MODEL_MAX_AGE_DAYS || dd - fd < 0) return m;
  if(m.j.contains("mean")) vec_of(m.j["mean"], m.mean);
  if(m.j.contains("sd")) vec_of(m.j["sd"], m.sd);
  m.ok = true;
  return m;
}

inline double tod_factor(const Model &m, const std::string &session, int minute) {
  if(!m.ok || !m.j.contains("tod") || !m.j["tod"].contains(session)) return 1.0;
  std::vector<double> prof;
  if(!vec_of(m.j["tod"][session], prof) || (int)prof.size() != TOD_BUCKETS) return 1.0;
  double f = prof[tod_bucket(minute)];
  return isnum(f) && f > 0 ? f : 1.0;
}

// The head at sessions.<session>.<path...> as a coefficient vector; false when missing
inline bool head(const Model &m, const std::string &session, std::initializer_list<std::string> path,
                 std::vector<double> &coef) {
  if(!m.ok || !m.j.contains("sessions") || !m.j["sessions"].is_object()) return false;
  const json *node = nullptr;
  auto it = m.j["sessions"].find(session);
  if(it == m.j["sessions"].end()) return false;
  node = &(*it);
  for(const auto &p : path) {
    if(!node->is_object()) return false;
    auto f = node->find(p);
    if(f == node->end()) return false;
    node = &(*f);
  }
  return vec_of(*node, coef);
}

inline double ret_n(const std::vector<double> &c, int n) {
  if((int)c.size() <= n) return nan();
  return std::log(c.back() / c[c.size() - 1 - n]);
}

inline std::vector<double> raw_features(const Row &row, const std::string &session, const std::vector<Bar> &today,
                                        double sigma, const std::vector<Bar> &spy_today, int origin_end) {
  std::vector<double> f(N_F, nan());
  std::vector<double> closes = closes_of(today);
  double p0 = closes.back();
  f[0] = ret_n(closes, 1) / sigma;
  f[1] = ret_n(closes, 3) / (sigma * std::sqrt(3.0));
  f[2] = ret_n(closes, 6) / (sigma * std::sqrt(6.0));
  double vol = 0;
  for(auto &b : today) vol += b.v;
  double vwap;
  if(vol > 0) {
    double s = 0;
    for(auto &b : today) s += (b.h + b.l + b.c) / 3.0 * b.v;
    vwap = s / vol;
  } else {
    double s = 0;
    for(auto &b : today) s += (b.h + b.l + b.c) / 3.0;
    vwap = s / today.size();
  }
  f[3] = std::log(p0 / vwap) / sigma;
  f[4] = std::log(p0 / today[0].o) / (sigma * std::sqrt((double)today.size()));
  double rvol = pick_value(row, {"RVOL", "Rel_Volume"});
  f[5] = isnum(rvol) && rvol > -1 ? std::log1p(rvol) : nan();
  double gap = session == "pre" ? pick_value(row, {"PM_Change", "Change"})
             : session == "post" ? pick_value(row, {"AH_Change", "Change"}) : pick_value(row, {"Change"});
  double atr = pick_value(row, {"ATR_Pct"});
  f[6] = isnum(gap) && isnum(atr) && atr > 0 ? gap / atr : nan();
  double sc = session == "regular" ? pick_value(row, {"Day_Trade_Score", "Session_Score"})
                                   : pick_value(row, {"Session_Score", "Day_Trade_Score"});
  f[7] = isnum(sc) ? sc / 100.0 : nan();
  double buy = pick_value(row, {"Buy_Start"}), t1 = pick_value(row, {"Sell_Target_1"}),
         stop = pick_value(row, {"Stop_Exit"});
  f[8] = isnum(buy) && buy > 0 ? std::log(p0 / buy) / sigma : nan();
  f[9] = isnum(t1) && t1 > 0 ? std::log(t1 / p0) / sigma : nan();
  f[10] = isnum(stop) && stop > 0 ? std::log(p0 / stop) / sigma : nan();
  if(!spy_today.empty()) {
    std::vector<double> sc_ = closes_of(spy_today);
    double ss = realized_sigma(sc_);
    ss = isnum(ss) ? std::max(ss, SIGMA_FLOOR) : nan();
    f[11] = isnum(ss) ? ret_n(sc_, 3) / (ss * std::sqrt(3.0)) : nan();
  }
  f[12] = (origin_end - session_start(session)) / 60.0;
  double ra = pick_value(row, {"Regression_Adj"});
  f[13] = isnum(ra) ? ra / 10.0 : nan();
  return f;
}

inline std::vector<double> standardize(const std::vector<double> &raw, const Model &m) {
  std::vector<double> out;
  for(size_t i = 0; i < raw.size(); i++) {
    double x = raw[i];
    if(!isnum(x) || i >= m.mean.size() || i >= m.sd.size() || !isnum(m.sd[i]) || m.sd[i] <= 0) {
      out.push_back(0.0);
      continue;
    }
    double z = (x - m.mean[i]) / m.sd[i];
    out.push_back(std::max(-FEATURE_CLIP, std::min(FEATURE_CLIP, z)));
  }
  return out;
}

inline double linear(const std::vector<double> &coef, const std::vector<double> &x) {
  double s = coef[0];
  for(size_t i = 1; i < coef.size() && i < x.size() + 1; i++) s += coef[i] * x[i - 1];
  return s;
}

inline double sigmoid(double v) {
  if(v >= 0) return 1.0 / (1.0 + std::exp(-v));
  double e = std::exp(v);
  return e / (1.0 + e);
}

inline void cal_factors(const Model &m, const std::string &session, int h, double &c50, double &c80) {
  c50 = c80 = 1.0;
  const json &cal = m.cal;
  if(!cal.contains(session) || !cal[session].is_object()) return;
  std::string hk = std::to_string(h);
  if(!cal[session].contains(hk) || !cal[session][hk].is_object()) return;
  const json &n = cal[session][hk];
  if(n.contains("c50") && n["c50"].is_number() && isnum(n["c50"].get<double>()))
    c50 = std::min(CAL_MAX, std::max(CAL_MIN, n["c50"].get<double>()));
  if(n.contains("c80") && n["c80"].is_number() && isnum(n["c80"].get<double>()))
    c80 = std::min(CAL_MAX, std::max(CAL_MIN, n["c80"].get<double>()));
}

inline bool quantiles_z(const Model &m, const std::string &session, int h, const std::vector<double> &x,
                        double out[5]) {
  std::vector<double> zs;
  bool fitted = true;
  for(int i = 0; i < 5; i++) {
    std::vector<double> coef;
    if(!head(m, session, {"quant", std::to_string(h), TAU_KEYS[i]}, coef)) { fitted = false; break; }
    zs.push_back(linear(coef, x));
  }
  if(!fitted) zs.assign(NORMAL_Z, NORMAL_Z + 5);
  std::sort(zs.begin(), zs.end());
  double c50, c80;
  cal_factors(m, session, h, c50, c80);
  double md = zs[2];
  double q25 = md - c50 * (md - zs[1]);
  double q75 = md + c50 * (zs[3] - md);
  double q10 = md - c80 * (md - zs[0]);
  double q90 = md + c80 * (zs[4] - md);
  q10 = std::min(q10, q25);
  q90 = std::max(q90, q75);
  out[0] = q10; out[1] = q25; out[2] = md; out[3] = q75; out[4] = q90;
  return fitted;
}

inline double p_above_zero(const double q[5]) {
  if(q[0] >= 0) return 0.95;
  if(q[4] <= 0) return 0.05;
  for(int i = 0; i < 4; i++) {
    double a = q[i], b = q[i + 1];
    if(a <= 0 && 0 <= b) {
      double tau = b == a ? TAUS[i] : TAUS[i] + (TAUS[i + 1] - TAUS[i]) * (0 - a) / (b - a);
      return 1.0 - tau;
    }
  }
  return 0.5;
}

struct HorizonOut {
  int h = 0;
  bool cut = true;
  double sigma = 0, q[5] = {0, 0, 0, 0, 0}, base[5] = {0, 0, 0, 0, 0}, p_up = 0;
};

struct Forecast {
  std::string ticker, session, origin_time;
  int origin_end = 0;
  double origin_price = 0, sigma_5m = 0;
  bool baseline = true;
  HorizonOut hz[N_H];
  double p_up_60 = nan(), p_t1_first = nan(), p_new_high = nan(), worst_dip_pct = nan();
  int window_min = 0, last_horizon = 0;
  double buy_start = nan(), t1 = nan(), t2 = nan(), t3 = nan(), stop = nan();
  std::vector<Bar> today;           // for the chart
  Row row;
  json extra = json::object();      // the class cone's own fields (class, spike, cell, level2, news), merged into to_json
};

inline bool evaluate(const Model &m, const Row &row, const std::string &session, const std::vector<Bar> &bars,
                     const std::vector<Bar> &spy_bars, const std::string &day, int now_min, Forecast &out) {
  int k = origin_index(bars, day, now_min);
  if(k < 0) return false;
  std::vector<Bar> today = today_upto(bars, day, k);
  const Bar &origin = bars[k];
  double p0 = origin.c;
  double atr = pick_value(row, {"ATR_Pct"});
  double sigma = base_sigma(today, atr) * tod_factor(m, session, origin.end);
  std::vector<Bar> spy_today;
  if(!spy_bars.empty()) {
    int ks = origin_index(spy_bars, day, now_min);
    if(ks >= 0) spy_today = today_upto(spy_bars, day, ks);
  }
  std::vector<double> x = standardize(raw_features(row, session, today, sigma, spy_today, origin.end), m);
  int end = session_end(session);
  out = Forecast();
  out.ticker = row.at("Ticker");
  out.session = session;
  out.origin_time = origin.date + " " + hhmm(origin.end);
  out.origin_end = origin.end;
  out.origin_price = p0;
  out.sigma_5m = sigma;
  bool fitted_any = false;
  for(int i = 0; i < N_H; i++) {
    int h = HORIZONS[i];
    HorizonOut &ho = out.hz[i];
    ho.h = h;
    if(i >= BAR_N_H || origin.end + h > end) { ho.cut = true; continue; }       // the bars model: 5 to 60 minutes
    ho.cut = false;
    double sh = sigma * std::sqrt((double)h / BAR_MIN);
    double zs[5];
    bool fitted = quantiles_z(m, session, h, x, zs);
    fitted_any = fitted_any || fitted;
    double rets[5];
    for(int t = 0; t < 5; t++) {
      rets[t] = zs[t] * sh;
      ho.q[t] = p0 * std::exp(rets[t]);
      ho.base[t] = p0 * std::exp(NORMAL_Z[t] * sh);
    }
    ho.sigma = sh;
    ho.p_up = p_above_zero(rets);
    out.last_horizon = h;
  }
  out.baseline = !fitted_any;
  if(!out.hz[3].cut) out.p_up_60 = out.hz[3].p_up;
  int win = std::min(60, end - origin.end);
  double t1 = pick_value(row, {"Sell_Target_1"}), stop = pick_value(row, {"Stop_Exit"});
  std::vector<double> coef;
  if(win >= BAR_MIN && head(m, session, {"t1_first"}, coef) && isnum(t1) && isnum(stop) && t1 > p0 && p0 > stop)
    out.p_t1_first = sigmoid(linear(coef, x));
  if(win >= BAR_MIN && head(m, session, {"new_high"}, coef)) out.p_new_high = sigmoid(linear(coef, x));
  if(win >= BAR_MIN) {
    double dz = head(m, session, {"dip"}, coef) ? linear(coef, x) : DIP_DEFAULT_Z;
    double sw = sigma * std::sqrt((double)win / BAR_MIN);
    out.worst_dip_pct = 100.0 * (1.0 - std::exp(-std::max(0.0, dz) * sw));
  }
  out.window_min = win;
  out.buy_start = pick_value(row, {"Buy_Start"});
  out.t1 = t1;
  out.t2 = pick_value(row, {"Sell_Target_2"});
  out.t3 = pick_value(row, {"Sell_Target_3"});
  out.stop = stop;
  out.today = today;
  out.row = row;
  return true;
}

inline json num_or_null(double v) { return isnum(v) ? json(v) : json(nullptr); }

// The same JSON object spec.evaluate returns (the parity test compares them)
inline json to_json(const Forecast &f) {
  json j;
  j["ticker"] = f.ticker;
  j["session"] = f.session;
  j["origin_time"] = f.origin_time;
  j["origin_price"] = f.origin_price;
  j["sigma_5m"] = f.sigma_5m;
  j["baseline"] = f.baseline;
  json hz = json::object();
  for(int i = 0; i < N_H; i++) {
    const HorizonOut &h = f.hz[i];
    json n;
    n["cut"] = h.cut;
    if(!h.cut) {
      n["sigma"] = h.sigma;
      for(int t = 0; t < 5; t++) n[TAU_KEYS[t]] = h.q[t];
      n["base"] = json::array({h.base[0], h.base[1], h.base[2], h.base[3], h.base[4]});
      n["p_up"] = h.p_up;
    }
    hz[std::to_string(h.h)] = n;
  }
  j["horizons"] = hz;
  j["p_up_60"] = num_or_null(f.p_up_60);
  j["p_t1_first"] = num_or_null(f.p_t1_first);
  j["p_new_high"] = num_or_null(f.p_new_high);
  j["worst_dip_pct"] = num_or_null(f.worst_dip_pct);
  j["window_min"] = f.window_min;
  j["last_horizon"] = f.last_horizon ? json(f.last_horizon) : json(nullptr);
  j["levels"] = {{"buy_start", num_or_null(f.buy_start)}, {"t1", num_or_null(f.t1)}, {"t2", num_or_null(f.t2)},
                 {"t3", num_or_null(f.t3)}, {"stop", num_or_null(f.stop)}};
  for(auto it = f.extra.begin(); it != f.extra.end(); ++it) j[it.key()] = it.value();
  return j;
}

} // namespace cone

#endif
