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
// osa_core_lib.h: the SIP model's per-ticker analysis in C++
// (the resident core engine, osa_core_eval).
//
// A port of python/osa_sip/osa_sip:
//   indicators.calculate_indicators (daily bars)   -> indicators()
//   signals.measure / score / plan / reasons        -> measure() score() plan() reasons()
//   daytrade.daily_profile                           -> daily_profile()
// with pandas' semantics kept where they decide a number: ewm(adjust=False)
// with its NaN rules, rolling windows with min_periods, quantile 'linear',
// Python round() (correctly rounded decimal) and Python's format rules.
// The Python functions stay the reference: osa_core_eval --parity and
// python/osa_sip/tests/test_core_engine.py diff the two on the same bars.
//
// Every rule constant (the score steps, thresholds, fresh_bars, ...) is a
// parameter (Params), read from the core's params file at every pass, so a
// core can be retuned while it runs. The defaults are today's Python values.
// ----------------------------------------------------------- //
#ifndef OSA_SIP_ANALYZE_H
#define OSA_SIP_ANALYZE_H

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include "nlohmann/json.hpp"

namespace osa::sip::model {

using json = nlohmann::ordered_json;
static const double NaN = std::numeric_limits<double>::quiet_NaN();

inline bool ok(double v) { return std::isfinite(v); }

// Python round(x, n): the correctly rounded decimal, as glibc's printf makes it
inline double py_round(double x, int n) {
  if(!std::isfinite(x)) return x;
  char buf[64];
  snprintf(buf, sizeof(buf), "%.*f", n, x);
  return strtod(buf, nullptr);
}

inline std::string fmt(const char *f, double v) {
  char buf[64];
  snprintf(buf, sizeof(buf), f, v);
  return buf;
}

// Python's '{:+.1%}' / '{:.0%}' / '{:.1f}'
inline std::string pct(double v, int dec, bool plus) {
  std::string f = std::string("%") + (plus ? "+" : "") + "." + std::to_string(dec) + "f%%";
  return fmt(f.c_str(), v * 100.0);
}

inline int sign(double v) { return v > 0 ? 1 : v < 0 ? -1 : 0; }

// ----------------------------------------------------------- //
// Parameters: the rules of a core (score steps, thresholds)
// ----------------------------------------------------------- //
using Steps = std::vector<std::pair<double, double>>;   // (threshold, points), high to low

struct Params {
  int version = 0;
  int fresh_bars = 5;
  double min_score = 50.0;
  int min_bars = 60;
  int daytrade_lookback = 60;
  Steps volume_steps = {{4, 25}, {3, 21}, {2, 16}, {1.5, 10}, {1.2, 5}};
  Steps move_steps = {{0.10, 15}, {0.06, 12}, {0.03, 8}, {0.015, 4}};
  Steps range_steps = {{0.06, 10}, {0.04, 7}, {0.025, 4}, {0.015, 2}};
  Steps short_steps = {{0.20, 4}, {0.10, 2}};
  double catalyst_tagged = 10, catalyst_news = 6;
  double sar_fresh = 10, sar_aligned = 4;
  double macd_fresh = 10, macd_rising = 6, macd_aligned = 3;
  double trend_strong_adx = 25, trend_adx = 20;
  double trend_strong = 8, trend_aligned = 5, trend_weak = 2;
  double breakout_full = 8, breakout_near = 3, breakout_near_long = 0.98, breakout_near_short = 1.02;
  double squeeze_max = 4, small_float = 20e6, small_float_points = 2;
  double stop_atr = 1.5;
  int direction_votes = 2;

  // Reads the known keys; unknown keys are returned (warned about, never fatal). Throws on a bad value.
  std::vector<std::string> load(const json &j) {
    static const std::set<std::string> known = {
      "version", "fresh_bars", "min_score", "min_bars", "daytrade_lookback", "volume_steps", "move_steps",
      "range_steps", "short_steps", "catalyst_tagged", "catalyst_news", "sar_fresh", "sar_aligned", "macd_fresh",
      "macd_rising", "macd_aligned", "trend_strong_adx", "trend_adx", "trend_strong", "trend_aligned", "trend_weak",
      "breakout_full", "breakout_near", "breakout_near_long", "breakout_near_short", "squeeze_max", "small_float", "small_float_points",
      "stop_atr", "direction_votes", "comment", "comments", "core", "updated", "updated_by"};
    std::vector<std::string> unknown;
    if(!j.is_object()) throw std::runtime_error("the params file is not a JSON object");
    for(auto it = j.begin(); it != j.end(); ++it)
      if(!known.count(it.key())) unknown.push_back(it.key());
    auto num = [&](const char *k, double &v, double lo, double hi) {
      auto it = j.find(k);
      if(it == j.end()) return;
      if(!it->is_number()) throw std::runtime_error(std::string(k) + " must be a number");
      double x = it->get<double>();
      if(!(x >= lo && x <= hi)) throw std::runtime_error(std::string(k) + " out of range");
      v = x;
    };
    auto integer = [&](const char *k, int &v, int lo, int hi) {
      double x = v;
      num(k, x, lo, hi);
      if(x != std::floor(x)) throw std::runtime_error(std::string(k) + " must be a whole number");
      v = (int)x;
    };
    auto steps = [&](const char *k, Steps &s) {
      auto it = j.find(k);
      if(it == j.end()) return;
      if(!it->is_array() || it->empty()) throw std::runtime_error(std::string(k) + " must be a list of [threshold, points]");
      Steps out;
      for(auto &p : *it) {
        if(!p.is_array() || p.size() != 2 || !p[0].is_number() || !p[1].is_number())
          throw std::runtime_error(std::string(k) + " must be a list of [threshold, points]");
        out.push_back({p[0].get<double>(), p[1].get<double>()});
      }
      for(size_t i = 1; i < out.size(); i++)
        if(out[i].first > out[i - 1].first) throw std::runtime_error(std::string(k) + ": thresholds must go from high to low");
      s = out;
    };
    integer("version", version, 0, 1 << 30);
    integer("fresh_bars", fresh_bars, 1, 100);
    num("min_score", min_score, 0, 100);
    integer("min_bars", min_bars, 30, 1000);
    integer("daytrade_lookback", daytrade_lookback, 10, 1000);
    steps("volume_steps", volume_steps); steps("move_steps", move_steps);
    steps("range_steps", range_steps); steps("short_steps", short_steps);
    num("catalyst_tagged", catalyst_tagged, 0, 100); num("catalyst_news", catalyst_news, 0, 100);
    num("sar_fresh", sar_fresh, 0, 100); num("sar_aligned", sar_aligned, 0, 100);
    num("macd_fresh", macd_fresh, 0, 100); num("macd_rising", macd_rising, 0, 100); num("macd_aligned", macd_aligned, 0, 100);
    num("trend_strong_adx", trend_strong_adx, 0, 100); num("trend_adx", trend_adx, 0, 100);
    num("trend_strong", trend_strong, 0, 100); num("trend_aligned", trend_aligned, 0, 100); num("trend_weak", trend_weak, 0, 100);
    num("breakout_full", breakout_full, 0, 100); num("breakout_near", breakout_near, 0, 100);
    num("breakout_near_long", breakout_near_long, 0.5, 1); num("breakout_near_short", breakout_near_short, 1, 1.5);
    num("squeeze_max", squeeze_max, 0, 100); num("small_float", small_float, 0, 1e12);
    num("small_float_points", small_float_points, 0, 100);
    num("stop_atr", stop_atr, 0.1, 10);
    integer("direction_votes", direction_votes, 1, 7);
    return unknown;
  }

  json to_json() const {
    auto st = [](const Steps &s) { json a = json::array(); for(auto &p : s) a.push_back({p.first, p.second}); return a; };
    return json{{"version", version}, {"fresh_bars", fresh_bars}, {"min_score", min_score}, {"min_bars", min_bars},
                {"daytrade_lookback", daytrade_lookback}, {"volume_steps", st(volume_steps)},
                {"move_steps", st(move_steps)}, {"range_steps", st(range_steps)}, {"short_steps", st(short_steps)},
                {"catalyst_tagged", catalyst_tagged}, {"catalyst_news", catalyst_news},
                {"sar_fresh", sar_fresh}, {"sar_aligned", sar_aligned}, {"macd_fresh", macd_fresh},
                {"macd_rising", macd_rising}, {"macd_aligned", macd_aligned},
                {"trend_strong_adx", trend_strong_adx}, {"trend_adx", trend_adx}, {"trend_strong", trend_strong},
                {"trend_aligned", trend_aligned}, {"trend_weak", trend_weak}, {"breakout_full", breakout_full},
                {"breakout_near", breakout_near}, {"breakout_near_long", breakout_near_long}, {"breakout_near_short", breakout_near_short},
                {"squeeze_max", squeeze_max}, {"small_float", small_float}, {"small_float_points", small_float_points},
                {"stop_atr", stop_atr}, {"direction_votes", direction_votes}};
  }
};

// ----------------------------------------------------------- //
// Bars and the per-ticker inputs that are not bars
// ----------------------------------------------------------- //
struct Bars {
  std::vector<std::string> date;     // YYYY-MM-DD (daily)
  std::vector<double> o, h, l, c, v;
  size_t size() const { return c.size(); }
  void push(const std::string &d, double O, double H, double L, double C, double V) {
    date.push_back(d); o.push_back(O); h.push_back(H); l.push_back(L); c.push_back(C); v.push_back(V);
  }
  // the last n bars (all when n >= size)
  Bars tail(size_t n) const {
    if(n >= size()) return *this;
    Bars b;
    size_t s = size() - n;
    b.date.assign(date.begin() + s, date.end());
    b.o.assign(o.begin() + s, o.end()); b.h.assign(h.begin() + s, h.end()); b.l.assign(l.begin() + s, l.end());
    b.c.assign(c.begin() + s, c.end()); b.v.assign(v.begin() + s, v.end());
    return b;
  }
};

struct Inputs {                       // from the profile (info) and the news, written by the feeder
  double float_shares = NaN, shares_short = NaN, short_pct = NaN, short_ratio = NaN, market_cap = NaN;
  std::string company, sector, industry;
  int news_count = 0, tagged_news_count = 0;
  std::string latest_news, news_tags;

  static double fnum(const json &j, const char *k) {
    auto it = j.find(k);
    if(it == j.end() || !it->is_number()) return NaN;
    double v = it->get<double>();
    return std::isfinite(v) ? v : NaN;
  }
  static std::string fstr(const json &j, const char *k) {
    auto it = j.find(k);
    return (it != j.end() && it->is_string()) ? it->get<std::string>() : std::string();
  }
  static Inputs from_json(const json &j) {
    Inputs in;
    if(!j.is_object()) return in;
    in.float_shares = fnum(j, "floatShares");
    in.shares_short = fnum(j, "sharesShort");
    in.short_pct = fnum(j, "shortPercentOfFloat");
    in.short_ratio = fnum(j, "shortRatio");
    in.market_cap = fnum(j, "marketCap");
    in.company = fstr(j, "longName");
    if(in.company.empty()) in.company = fstr(j, "shortName");
    in.sector = fstr(j, "sector"); in.industry = fstr(j, "industry");
    auto n = j.find("news_count");
    if(n != j.end() && n->is_number_integer()) in.news_count = n->get<int>();
    auto t = j.find("tagged_news_count");
    if(t != j.end() && t->is_number_integer()) in.tagged_news_count = t->get<int>();
    in.latest_news = fstr(j, "latest_news"); in.news_tags = fstr(j, "news_tags");
    return in;
  }
};

// ----------------------------------------------------------- //
// pandas building blocks
// ----------------------------------------------------------- //
using Col = std::vector<double>;

// Series.ewm(alpha=a, adjust=False).mean() (ignore_na=False, min_periods=0), pandas' own loop
inline Col ewm(const Col &x, double alpha) {
  size_t n = x.size();
  Col out(n, NaN);
  if(!n) return out;
  double old_wt_factor = 1.0 - alpha, new_wt = alpha, old_wt = 1.0;
  double weighted = x[0];
  out[0] = weighted;
  for(size_t i = 1; i < n; i++) {
    double cur = x[i];
    bool obs = cur == cur;
    if(weighted == weighted) {
      old_wt *= old_wt_factor;
      if(obs) {
        if(weighted != cur) {
          weighted = old_wt * weighted + new_wt * cur;
          weighted /= (old_wt + new_wt);
        }
        old_wt = 1.0;
      }
    } else if(obs) {
      weighted = cur;
    }
    out[i] = weighted;
  }
  return out;
}

inline Col ewm_span(const Col &x, double span) { return ewm(x, 2.0 / (span + 1.0)); }

// rolling(w, min_periods=mp).mean() / .sum(): over the non-NaN values in the window
inline Col rolling(const Col &x, size_t w, size_t mp, bool mean) {
  size_t n = x.size();
  Col out(n, NaN);
  for(size_t i = 0; i < n; i++) {
    size_t s = i + 1 >= w ? i + 1 - w : 0;
    double sum = 0; size_t cnt = 0;
    for(size_t k = s; k <= i; k++) if(x[k] == x[k]) { sum += x[k]; cnt++; }
    if(cnt >= mp && cnt > 0) out[i] = mean ? sum / (double)cnt : sum;
  }
  return out;
}

// Series.quantile(q), interpolation 'linear' (NaN dropped)
inline double quantile(Col v, double q) {
  v.erase(std::remove_if(v.begin(), v.end(), [](double x) { return x != x; }), v.end());
  if(v.empty()) return NaN;
  std::sort(v.begin(), v.end());
  double pos = (double)(v.size() - 1) * q;
  size_t lo = (size_t)std::floor(pos), hi = (size_t)std::ceil(pos);
  double frac = pos - (double)lo;
  if(lo == hi) return v[lo];
  return v[lo] + (v[hi] - v[lo]) * frac;
}

inline double mean_skipna(const Col &v) {
  double s = 0; size_t n = 0;
  for(double x : v) if(x == x) { s += x; n++; }
  return n ? s / (double)n : NaN;
}

// pandas Series.mean (skipna): the NaNs counted as 0 in numpy's pairwise sum (8 accumulators per 128 block, halves above),
// divided by the count of the others
inline double pairwise_sum_np(const double *a, size_t n) {
  if(n < 8) { double r = 0.0; for(size_t i = 0; i < n; i++) r += a[i]; return r; }
  if(n <= 128) {
    double r[8];
    for(int j = 0; j < 8; j++) r[j] = a[j];
    size_t i = 8;
    for(; i < n - (n % 8); i += 8) for(int j = 0; j < 8; j++) r[j] += a[i + j];
    double res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
    for(; i < n; i++) res += a[i];
    return res;
  }
  size_t n2 = n / 2;
  n2 -= n2 % 8;
  return pairwise_sum_np(a, n2) + pairwise_sum_np(a + n2, n - n2);
}
inline double mean_pairwise_skipna(const std::vector<double> &v) {
  std::vector<double> x;
  size_t n = 0;
  for(double d : v) { x.push_back(d == d ? d : 0.0); n += d == d; }
  return n ? pairwise_sum_np(x.data(), x.size()) / (double)n : NaN;
}

// ----------------------------------------------------------- //
// indicators.calculate_indicators (daily)
// ----------------------------------------------------------- //
struct Ind {
  Col sma50, sma200, ema9, ema20, vwap, macd, macd_signal, macd_hist, rsi, atr, plus_di, minus_di, adx, psar;
  std::vector<int> sar_trend;
};

inline void psar_calc(const Col &high, const Col &low, const Col &close, Col &psar, std::vector<int> &tr,
                      double init_af = 0.02, double af_step = 0.02, double max_af = 0.2) {
  size_t n = close.size();
  psar.assign(n, NaN); tr.assign(n, 0);
  if(!n) return;
  int trend = (n > 1 && close[1] >= close[0]) ? 1 : -1;
  double sar = trend == 1 ? low[0] : high[0];
  double ep = trend == 1 ? high[0] : low[0];
  double af = init_af;
  psar[0] = sar; tr[0] = trend;
  for(size_t i = 1; i < n; i++) {
    sar = sar + af * (ep - sar);
    if(trend == 1) {
      sar = std::min({sar, low[i - 1], i >= 2 ? low[i - 2] : low[i - 1]});
      if(low[i] < sar) { trend = -1; sar = ep; ep = low[i]; af = init_af; }
      else if(high[i] > ep) { ep = high[i]; af = std::min(af + af_step, max_af); }
    } else {
      sar = std::max({sar, high[i - 1], i >= 2 ? high[i - 2] : high[i - 1]});
      if(high[i] > sar) { trend = 1; sar = ep; ep = high[i]; af = init_af; }
      else if(low[i] < ep) { ep = low[i]; af = std::min(af + af_step, max_af); }
    }
    psar[i] = sar; tr[i] = trend;
  }
}

inline Ind indicators(const Bars &b) {
  size_t n = b.size();
  Ind r;
  r.sma50 = rolling(b.c, 50, 50, true);
  r.sma200 = rolling(b.c, 200, 200, true);
  r.ema9 = ewm_span(b.c, 9);
  r.ema20 = ewm_span(b.c, 20);

  Col tpv(n), vol(n);
  for(size_t i = 0; i < n; i++) {
    vol[i] = b.v[i] == 0 ? NaN : b.v[i];
    tpv[i] = (b.h[i] + b.l[i] + b.c[i]) / 3.0 * vol[i];
  }
  Col num = rolling(tpv, 20, 1, false), den = rolling(vol, 20, 1, false);
  r.vwap.assign(n, NaN);
  for(size_t i = 19; i < n; i++) r.vwap[i] = num[i] / den[i];

  Col fast = ewm_span(b.c, 12), slow = ewm_span(b.c, 26);
  r.macd.assign(n, NaN);
  for(size_t i = 0; i < n; i++) r.macd[i] = fast[i] - slow[i];
  r.macd_signal = ewm_span(r.macd, 9);
  r.macd_hist.assign(n, NaN);
  for(size_t i = 0; i < n; i++) r.macd_hist[i] = r.macd[i] - r.macd_signal[i];

  Col gain(n, NaN), loss(n, NaN);
  for(size_t i = 1; i < n; i++) {
    double d = b.c[i] - b.c[i - 1];
    gain[i] = d > 0 ? d : 0.0;
    loss[i] = d < 0 ? -d : 0.0;
  }
  Col ag = ewm(gain, 1.0 / 14), al = ewm(loss, 1.0 / 14);
  r.rsi.assign(n, NaN);
  for(size_t i = 0; i < n; i++) {
    if(al[i] == 0) { r.rsi[i] = 100.0; continue; }
    double rs = ag[i] / al[i];
    r.rsi[i] = 100 - 100 / (1 + rs);
  }

  Col pdm(n, 0.0), mdm(n, 0.0), trr(n, NaN);
  for(size_t i = 0; i < n; i++) {
    if(i > 0) {
      double up = b.h[i] - b.h[i - 1], down = -(b.l[i] - b.l[i - 1]);
      pdm[i] = (up > down && up > 0) ? up : 0.0;
      mdm[i] = (down > up && down > 0) ? down : 0.0;
      double pc = b.c[i - 1];
      trr[i] = std::max({b.h[i] - b.l[i], std::fabs(b.h[i] - pc), std::fabs(b.l[i] - pc)});
    } else {
      trr[i] = b.h[i] - b.l[i];
    }
  }
  Col atr = ewm(trr, 1.0 / 14);
  Col ps = ewm(pdm, 1.0 / 14), ms = ewm(mdm, 1.0 / 14);
  r.plus_di.assign(n, NaN); r.minus_di.assign(n, NaN);
  Col dx(n, NaN);
  for(size_t i = 0; i < n; i++) {
    double a = atr[i] == 0 ? NaN : atr[i];
    r.plus_di[i] = 100 * ps[i] / a;
    r.minus_di[i] = 100 * ms[i] / a;
    double s = r.plus_di[i] + r.minus_di[i];
    if(s == 0) s = NaN;
    dx[i] = 100 * std::fabs(r.plus_di[i] - r.minus_di[i]) / s;
  }
  r.adx = ewm(dx, 1.0 / 14);
  r.atr = atr;
  psar_calc(b.h, b.l, b.c, r.psar, r.sar_trend);

  auto blank = [&](Col &c, size_t k) { for(size_t i = 0; i < std::min(k, n); i++) c[i] = NaN; };
  blank(r.ema20, 19);
  blank(r.macd, 33); blank(r.macd_signal, 33); blank(r.macd_hist, 33);
  blank(r.rsi, 13); blank(r.atr, 13);
  blank(r.adx, 27); blank(r.plus_di, 27); blank(r.minus_di, 27);
  return r;
}

// signals.bars_since_change: bars since the sign of the series last changed (-1 = None)
inline int bars_since_change(const Col &x) {
  std::vector<int> s;
  for(double v : x) if(v == v) { int g = sign(v); if(g) s.push_back(g); }
  if(s.size() < 2) return -1;
  long last = -1;
  for(size_t i = 1; i < s.size(); i++) if(s[i] != s[i - 1]) last = (long)i - 1;
  return last < 0 ? -1 : (int)((long)s.size() - 2 - last);
}

inline double steps(double value, const Steps &st) {
  if(value != value) return 0.0;
  for(auto &p : st) if(value >= p.first) return p.second;
  return 0.0;
}

// ----------------------------------------------------------- //
// The analysis row: measure + score + plan + reasons + daily_profile
// ----------------------------------------------------------- //
inline json num_or_null(double v) { return std::isfinite(v) ? json(v) : json(nullptr); }

struct Row {
  json j = json::object();
};

inline json measure(const Bars &b, const Ind &ind, const Inputs &in, const Params &p) {
  size_t n = b.size(), L = n - 1, P = n - 2;
  double close = b.c[L], prev_close = b.c[P];
  auto window = [&](const Col &c, size_t from_end, size_t to_end) {   // c[-from_end:-to_end]
    size_t s = n >= from_end ? n - from_end : 0, e = n >= to_end ? n - to_end : 0;
    return Col(c.begin() + (long)s, c.begin() + (long)e);
  };
  Col v20 = window(b.v, 21, 1), h20 = window(b.h, 21, 1), l20 = window(b.l, 21, 1);
  double avg20 = mean_skipna(v20);
  double high20 = h20.empty() ? NaN : *std::max_element(h20.begin(), h20.end());
  double low20 = l20.empty() ? NaN : *std::min_element(l20.begin(), l20.end());
  size_t ys = n > 252 ? n - 252 : 0;
  double hi52 = *std::max_element(b.h.begin() + (long)ys, b.h.end());
  double lo52 = *std::min_element(b.l.begin() + (long)ys, b.l.end());
  double atr = ind.atr[L];

  double short_pct = in.short_pct;
  if(!ok(short_pct) && ok(in.shares_short) && in.shares_short != 0 && ok(in.float_shares) && in.float_shares != 0)
    short_pct = in.shares_short / in.float_shares;

  int v_sar = ind.sar_trend[L];
  int v_macd = ok(ind.macd_signal[L]) ? sign(ind.macd[L] - ind.macd_signal[L]) : 0;
  int v_ema = ok(ind.ema20[L]) ? sign(ind.ema9[L] - ind.ema20[L]) : 0;
  int v_vwap = ok(ind.vwap[L]) ? sign(close - ind.vwap[L]) : 0;
  int v_rsi = ok(ind.rsi[L]) ? sign(ind.rsi[L] - 50) : 0;
  int v_di = ok(ind.minus_di[L]) ? sign(ind.plus_di[L] - ind.minus_di[L]) : 0;
  int v_day = sign(close - prev_close);
  int ds = v_sar + v_macd + v_ema + v_vwap + v_rsi + v_di + v_day;
  std::string direction = ds >= p.direction_votes ? "Bullish" : ds <= -p.direction_votes ? "Bearish" : "Mixed";

  Col sar_col(ind.sar_trend.begin(), ind.sar_trend.end());
  int sar_flip = bars_since_change(sar_col), macd_cross = bars_since_change(ind.macd_hist);
  auto opt_int = [](int v) { return v < 0 ? json(nullptr) : json(v); };
  double change = prev_close != 0 ? close / prev_close - 1 : NaN;
  double gap = prev_close != 0 ? b.o[L] / prev_close - 1 : NaN;

  json m;
  m["As_Of"] = b.date[L];
  m["Close"] = py_round(close, 4);
  m["Prev_Close"] = py_round(prev_close, 4);
  m["Change"] = num_or_null(change);
  m["Gap"] = num_or_null(gap);
  m["Day_High"] = b.h[L]; m["Day_Low"] = b.l[L];
  m["Volume"] = b.v[L]; m["Avg_Volume_20"] = num_or_null(avg20);
  m["RVOL"] = num_or_null(avg20 != 0 ? b.v[L] / avg20 : NaN);
  m["ATR_14"] = num_or_null(atr);
  m["ATR_Pct"] = num_or_null((ok(atr) && atr != 0 && close != 0) ? atr / close : NaN);
  m["RSI_14"] = num_or_null(ind.rsi[L]); m["ADX_14"] = num_or_null(ind.adx[L]);
  m["Plus_DI"] = num_or_null(ind.plus_di[L]); m["Minus_DI"] = num_or_null(ind.minus_di[L]);
  m["PSAR"] = num_or_null(ind.psar[L]); m["SAR_Trend"] = v_sar;
  m["SAR_Flip_Bars"] = opt_int(sar_flip);
  m["MACD"] = num_or_null(ind.macd[L]); m["MACD_Signal"] = num_or_null(ind.macd_signal[L]);
  m["MACD_Hist"] = num_or_null(ind.macd_hist[L]); m["MACD_Hist_Prev"] = num_or_null(ind.macd_hist[P]);
  m["MACD_Cross_Bars"] = opt_int(macd_cross);
  m["EMA_9"] = num_or_null(ind.ema9[L]); m["EMA_20"] = num_or_null(ind.ema20[L]); m["VWAP_20"] = num_or_null(ind.vwap[L]);
  m["High_20"] = num_or_null(high20); m["Low_20"] = num_or_null(low20);
  m["Breakout"] = close > high20 ? "Up" : close < low20 ? "Down" : "";
  m["High_52W"] = hi52; m["Low_52W"] = lo52;
  m["Float_Shares"] = num_or_null(in.float_shares);
  m["Short_Percent_Of_Float"] = num_or_null(short_pct);
  m["Days_To_Cover"] = num_or_null(in.short_ratio);
  m["Market_Cap"] = num_or_null(in.market_cap);
  m["Company"] = in.company; m["Sector"] = in.sector; m["Industry"] = in.industry;
  m["News_Count"] = in.news_count; m["Tagged_News_Count"] = in.tagged_news_count;
  m["Latest_News"] = in.latest_news; m["News_Tags"] = in.news_tags;
  m["Vote_SAR"] = v_sar; m["Vote_MACD"] = v_macd; m["Vote_EMA"] = v_ema; m["Vote_VWAP"] = v_vwap;
  m["Vote_RSI"] = v_rsi; m["Vote_DI"] = v_di; m["Vote_Day"] = v_day;
  m["Direction_Score"] = ds; m["Direction"] = direction;
  m["Dist_52W_High"] = num_or_null(hi52 != 0 ? close / hi52 - 1 : NaN);
  return m;
}

inline double jd(const json &m, const char *k) {
  auto it = m.find(k);
  return (it != m.end() && it->is_number()) ? it->get<double>() : NaN;
}
inline int ji(const json &m, const char *k, int dflt = -1) {
  auto it = m.find(k);
  return (it != m.end() && it->is_number()) ? it->get<int>() : dflt;
}
inline std::string js(const json &m, const char *k) {
  auto it = m.find(k);
  return (it != m.end() && it->is_string()) ? it->get<std::string>() : std::string();
}

inline json score(const json &m, const Params &p) {
  std::string dir = js(m, "Direction");
  int dscore = ji(m, "Direction_Score", 0);
  double change = jd(m, "Change"), gap = jd(m, "Gap");
  int side = dir == "Bullish" ? 1 : dir == "Bearish" ? -1 :
             (dscore > 0 ? 1 : dscore < 0 ? -1 : ((change != change ? false : change >= 0) ? 1 : -1));
  double move = std::max(ok(change) ? std::fabs(change) : 0.0, ok(gap) ? std::fabs(gap) : 0.0);

  bool sar_al = ji(m, "SAR_Trend", 0) == side;
  int flip = ji(m, "SAR_Flip_Bars"), cross = ji(m, "MACD_Cross_Bars");
  double sar = sar_al && flip >= 0 && flip < p.fresh_bars ? p.sar_fresh : sar_al ? p.sar_aligned : 0;
  double hist = jd(m, "MACD_Hist"), hist_prev = jd(m, "MACD_Hist_Prev");
  bool macd_al = ok(hist) && sign(hist) == side;
  double macd;
  if(macd_al && cross >= 0 && cross < p.fresh_bars) macd = p.macd_fresh;
  else if(macd_al && ok(hist_prev) && (hist - hist_prev) * side > 0) macd = p.macd_rising;
  else macd = macd_al ? p.macd_aligned : 0;
  double adx = jd(m, "ADX_14");
  if(!ok(adx)) adx = 0;
  bool di_al = ji(m, "Vote_DI", 0) == side;
  double trend = (adx >= p.trend_strong_adx && di_al) ? p.trend_strong : (adx >= p.trend_adx && di_al) ? p.trend_aligned :
                 adx >= p.trend_adx ? p.trend_weak : 0;
  std::string bo = js(m, "Breakout");
  double close = jd(m, "Close"), h20 = jd(m, "High_20"), l20 = jd(m, "Low_20");
  double breakout;
  if((side > 0 && bo == "Up") || (side < 0 && bo == "Down")) breakout = p.breakout_full;
  else if((side > 0 && close >= p.breakout_near_long * h20) || (side < 0 && close <= p.breakout_near_short * l20))
    breakout = p.breakout_near;
  else breakout = 0;
  double fl = jd(m, "Float_Shares");
  double squeeze = std::min(p.squeeze_max, steps(jd(m, "Short_Percent_Of_Float"), p.short_steps) +
                            ((ok(fl) && fl != 0 && fl < p.small_float) ? p.small_float_points : 0));
  double catalyst = ji(m, "Tagged_News_Count", 0) ? p.catalyst_tagged : ji(m, "News_Count", 0) ? p.catalyst_news : 0;

  double sv = steps(jd(m, "RVOL"), p.volume_steps), sm = steps(move, p.move_steps), sr = steps(jd(m, "ATR_Pct"), p.range_steps);
  double activity = sv + sm + sr + catalyst;
  double total = activity + sar + macd + trend + breakout + squeeze;
  json s;
  s["SIP_Score"] = py_round(total, 1);
  s["Activity_Score"] = activity;
  s["Setup_Score"] = total - activity;
  s["Side"] = side > 0 ? "Long" : "Short";
  s["Score_Volume"] = sv; s["Score_Move"] = sm; s["Score_Range"] = sr; s["Score_Catalyst"] = catalyst;
  s["Score_SAR"] = sar; s["Score_MACD"] = macd; s["Score_Trend"] = trend; s["Score_Breakout"] = breakout;
  s["Score_Squeeze"] = squeeze;
  return s;
}

inline json plan(const json &m, const json &s, const Params &p) {
  std::string dir = js(m, "Direction");
  std::string action = "WATCH";
  if(jd(s, "SIP_Score") >= p.min_score) action = dir == "Bullish" ? "LONG WATCH" : dir == "Bearish" ? "SHORT WATCH" : "WATCH";
  json out{{"Action", action}, {"Entry", nullptr}, {"Stop", nullptr}, {"Target_1", nullptr}, {"Target_2", nullptr},
           {"Risk_Per_Share", nullptr}};
  double atr = jd(m, "ATR_14");
  if(!ok(atr)) atr = 0;
  if(atr <= 0) return out;
  bool lng = js(s, "Side") == "Long";
  double entry = lng ? jd(m, "Day_High") : jd(m, "Day_Low");
  double stop = lng ? entry - p.stop_atr * atr : entry + p.stop_atr * atr;
  double sar = jd(m, "PSAR");
  if(ok(sar) && (lng ? (stop < sar && sar < entry) : (entry < sar && sar < stop))) stop = sar;
  double risk = std::fabs(entry - stop);
  int sg = lng ? 1 : -1;
  double lv[4] = {py_round(entry, 2), py_round(stop, 2), py_round(entry + sg * risk, 2), py_round(entry + sg * 2 * risk, 2)};
  for(double v : lv)                      // an ATR off the price's scale (bad / unadjusted daily bars, 11/07 WFF:
    if(!(v > 0)) return out;              // ATR 36.70 on 1.31, Target 1 -53.96): no levels (signals.plan)
  out["Entry"] = lv[0]; out["Stop"] = lv[1];
  out["Target_1"] = lv[2]; out["Target_2"] = lv[3];
  out["Risk_Per_Share"] = py_round(risk, 2);
  return out;
}

inline std::string reasons(const json &m, const json &s) {
  std::vector<std::string> out;
  double rvol = jd(m, "RVOL"), gap = jd(m, "Gap"), change = jd(m, "Change");
  if(rvol == rvol && rvol >= 1.5) out.push_back("volume " + fmt("%.1f", rvol) + "x average");
  if(gap == gap && std::fabs(gap) >= 0.03) out.push_back("gapped " + pct(gap, 1, true));
  if(change == change && std::fabs(change) >= 0.03) out.push_back("moved " + pct(change, 1, true));
  if(jd(s, "Score_SAR") == 10) {
    int bars = ji(m, "SAR_Flip_Bars");
    std::string when = bars <= 0 ? "today" : bars == 1 ? "1 day ago" : std::to_string(bars) + " days ago";
    out.push_back(std::string("SAR flipped ") + (ji(m, "SAR_Trend", 0) > 0 ? "up" : "down") + " " + when);
  }
  if(jd(s, "Score_MACD") == 10) out.push_back("fresh MACD cross");
  if(jd(s, "Score_Breakout") == 8)
    out.push_back(std::string("broke the 20 day ") + (js(m, "Breakout") == "Up" ? "high" : "low"));
  if(jd(s, "Score_Trend") == 8) out.push_back("strong trend (ADX " + fmt("%.0f", jd(m, "ADX_14")) + ")");
  // no news here: Reasons is public text (the desktop apps show the news), as signals.reasons since 11/02
  double sp = jd(m, "Short_Percent_Of_Float");
  if(ok(sp) && sp != 0 && sp >= 0.20) out.push_back("short interest " + pct(sp, 0, false) + " of float");
  double rsi = jd(m, "RSI_14");
  std::string side = js(s, "Side");
  if(ok(rsi) && ((side == "Long" && rsi >= 80) || (side == "Short" && rsi <= 20)))
    out.push_back("extended (RSI " + fmt("%.0f", rsi) + "), chasing risk");
  std::string r;
  for(size_t i = 0; i < out.size(); i++) r += (i ? "; " : "") + out[i];
  return r;
}

// daytrade.daily_profile
inline json daily_profile(const Bars &b, int lookback) {
  size_t n = b.size();
  Col avg20(n, NaN);                         // Volume.rolling(20).mean().shift(1)
  Col roll = rolling(b.v, 20, 20, true);
  for(size_t i = 1; i < n; i++) avg20[i] = roll[i - 1];
  size_t s = n > (size_t)lookback ? n - (size_t)lookback : 0;
  std::vector<size_t> d, busy;
  for(size_t i = s; i < n; i++)
    if(b.o[i] > 0 && b.h[i] >= b.l[i]) {
      d.push_back(i);
      if(b.v[i] >= 1.5 * avg20[i]) busy.push_back(i);
    }
  const std::vector<size_t> &sample = busy.size() >= 12 ? busy : d;
  Col runup, dip;
  for(size_t i : sample) {
    runup.push_back(std::max(b.h[i] / b.o[i] - 1, 0.0));
    dip.push_back(std::max(1 - b.l[i] / b.o[i], 0.0));
  }
  Col adr_all;
  for(size_t i : d) adr_all.push_back(i > 0 ? (b.h[i] - b.l[i]) / b.c[i - 1] : NaN);
  Col adr10(adr_all.size() > 10 ? adr_all.end() - 10 : adr_all.begin(), adr_all.end());
  double adr = mean_pairwise_skipna(adr10);   // pandas' Series.mean: numpy's pairwise sum (11/18: was a plain sum, 1 ulp off)
  double span = b.h[n - 1] - b.l[n - 1];
  json out;
  for(int q : {50, 70, 85, 95}) out["Runup_P" + std::to_string(q)] = num_or_null(quantile(runup, q / 100.0));
  for(int q : {40, 75, 90}) out["Dip_P" + std::to_string(q)] = num_or_null(quantile(dip, q / 100.0));
  out["Profile_Days"] = (int)sample.size();
  out["Profile_Busy_Days"] = busy.size() >= 12;
  out["ADR_Pct"] = num_or_null(adr);
  out["Close_Location"] = num_or_null(span > 0 ? (b.c[n - 1] - b.l[n - 1]) / span : NaN);
  return out;
}

// A break in the daily history: the last bar whose open (or close) is more than kBreakRatio times off the bar
// before it, i.e. a split the provider's adjusted series did not adjust, or a bad stretch of bars (12/23 RETO: the
// bars before 12/04 run 200 to 4245 against 6 to 9 after, so ATR_14 was 307.70 on a 7.37 close and short_bias's
// stop came out at 113.75 and target 1 at 0.01). Returns its index (0: none). Only the last `within` bars are looked at.
constexpr double kBreakRatio = 5.0;
inline size_t history_break(const Bars &b, size_t within) {
  size_t n = b.size(), from = n > within ? n - within : 1;
  if(from < 1) from = 1;
  size_t at = 0;
  for(size_t i = from; i < n; i++) {
    double pc = b.c[i - 1];
    if(!(pc > 0)) continue;
    for(double x : {b.o[i], b.c[i]})
      if(x > 0 && (x / pc > kBreakRatio || pc / x > kBreakRatio)) at = i;
  }
  return at;
}

// Wilder's ATR 14 over these bars; with 6 to 14 bars the mean true range of those there are (a break leaves a short
// history); NaN with fewer
inline double atr14_of(const Bars &b) {
  size_t n = b.size();
  if(n < 6) return NaN;
  if(n < 15) {
    double sum = 0;
    for(size_t i = 1; i < n; i++) sum += std::max({b.h[i] - b.l[i], std::fabs(b.h[i] - b.c[i - 1]), std::fabs(b.l[i] - b.c[i - 1])});
    return sum / static_cast<double>(n - 1);
  }
  double a = 0;
  for(size_t i = 1; i <= 14; i++) a += std::max({b.h[i] - b.l[i], std::fabs(b.h[i] - b.c[i - 1]), std::fabs(b.l[i] - b.c[i - 1])});
  a /= 14;
  for(size_t i = 15; i < n; i++)
    a = (a * 13 + std::max({b.h[i] - b.l[i], std::fabs(b.h[i] - b.c[i - 1]), std::fabs(b.l[i] - b.c[i - 1])})) / 14;
  return a;
}

// One ticker's analysis row (pipeline.analyze_ticker's model part). Empty object + why when the bars are too few.
inline json analyze(const std::string &ticker, const Bars &b, const Inputs &in, const Params &p, std::string &why);

// Flags only (the old OSA parity: the plan's levels are not changed here; the executor clamps a level far from the entry,
// max_level_distance_pct): a history break names its day (History_Break) and the ATR of the bars after it
// (ATR_14_After_Break); an ATR over half the close is named (ATR_Unusable)
inline void flag_history(json &row, const Bars &b, const Params &p) {
  size_t k = history_break(b, static_cast<size_t>(std::max(p.daytrade_lookback, 30)));
  double close = b.c.empty() ? NaN : b.c.back();
  if(k > 0) {
    row["History_Break"] = b.date[k];
    row["ATR_14_After_Break"] = num_or_null(atr14_of(b.tail(b.size() - k)));
  }
  double atr = row.contains("ATR_14") && row["ATR_14"].is_number() ? row["ATR_14"].get<double>() : NaN;
  if(ok(atr) && close > 0 && atr > 0.5 * close) row["ATR_Unusable"] = num_or_null(atr);
}

inline json analyze(const std::string &ticker, const Bars &b, const Inputs &in, const Params &p, std::string &why) {
  if((int)b.size() < p.min_bars || b.size() < 2) {
    why = "only " + std::to_string(b.size()) + " bars, need at least " + std::to_string(p.min_bars);
    return json();
  }
  Ind ind = indicators(b);
  json m = measure(b, ind, in, p);
  json s = score(m, p);
  json pl = plan(m, s, p);
  json row;
  row["Ticker"] = ticker;
  for(auto it = m.begin(); it != m.end(); ++it) row[it.key()] = it.value();
  for(auto it = s.begin(); it != s.end(); ++it) row[it.key()] = it.value();
  for(auto it = pl.begin(); it != pl.end(); ++it) row[it.key()] = it.value();
  row["Reasons"] = reasons(m, s);
  json dp = daily_profile(b, p.daytrade_lookback);
  for(auto it = dp.begin(); it != dp.end(); ++it) row[it.key()] = it.value();
  flag_history(row, b, p);
  return row;
}

}  // namespace osa::sip::model

#endif
