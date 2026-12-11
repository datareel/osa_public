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
// sip_run_bars.h: intraday bars (5 minute, extended hours) in US
// Eastern time, numpy's percentile / median, and the session helpers
// the day trade lists share (intraday.py, techcheck.py, daytrade.py).
// ----------------------------------------------------------- //
#ifndef OSA_SIP_RUN_BARS_H
#define OSA_SIP_RUN_BARS_H

#include <algorithm>

#include "sip_run_rows.h"

namespace siprun {

struct IBar {
  int64_t ts = 0;          // bar start, UTC seconds
  double o = NaN, h = NaN, l = NaN, c = NaN, v = NaN;
  int minute = 0;          // minute of the US Eastern day
  int day = 0;             // US Eastern yyyymmdd
  int hour() const { return minute / 60; }
};
using Frame = std::vector<IBar>;

inline Frame frame_from_lines(const std::vector<json> &lines) {
  Frame f;
  auto num = [](const json &j, const char *k) {
    auto it = j.find(k);
    return (it != j.end() && it->is_number()) ? it->get<double>() : NaN;
  };
  for(auto &j : lines) {
    IBar b;
    b.ts = j.value("ts", (int64_t)0);
    b.o = num(j, "o"); b.h = num(j, "h"); b.l = num(j, "l"); b.c = num(j, "c"); b.v = num(j, "v");
    struct tm lt = local(b.ts);
    b.minute = lt.tm_hour * 60 + lt.tm_min;
    b.day = ymd(lt);
    f.push_back(b);
  }
  return f;
}

template <class P> inline Frame where(const Frame &f, P keep) {
  Frame o;
  for(auto &b : f) if(keep(b)) o.push_back(b);
  return o;
}

inline double sum_skipna(const std::vector<double> &v) { double s = 0; for(double x : v) if(x == x) s += x; return s; }
inline double mean_skipna(const std::vector<double> &v) {
  double s = 0; size_t n = 0;
  for(double x : v) if(x == x) { s += x; n++; }
  return n ? s / (double)n : NaN;
}
inline double vol_sum(const Frame &f) { double s = 0; for(auto &b : f) if(b.v == b.v) s += b.v; return s; }
inline double max_high(const Frame &f) { double m = NaN; for(auto &b : f) if(b.h == b.h && !(b.h <= m)) m = b.h; return m; }
inline double min_low(const Frame &f) { double m = NaN; for(auto &b : f) if(b.l == b.l && !(b.l >= m)) m = b.l; return m; }

// np.argmax / argmin: the first extreme (a NaN is the extreme, as numpy)
inline size_t argmax(const std::vector<double> &v) {
  size_t k = 0;
  for(size_t i = 0; i < v.size(); i++) { if(v[i] != v[i]) return i; if(v[i] > v[k]) k = i; }
  return k;
}
inline size_t argmin(const std::vector<double> &v) {
  size_t k = 0;
  for(size_t i = 0; i < v.size(); i++) { if(v[i] != v[i]) return i; if(v[i] < v[k]) k = i; }
  return k;
}

// np.percentile(v, q) 'linear' (numpy's _lerp, NaN in = NaN out)
inline double np_percentile(std::vector<double> v, double q_pct) {
  if(v.empty()) return NaN;
  for(double x : v) if(x != x) return NaN;
  std::sort(v.begin(), v.end());
  double q = q_pct / 100.0;
  double pos = q * (double)(v.size() - 1);
  double lo = std::floor(pos);
  size_t i = (size_t)lo, j = std::min(i + 1, v.size() - 1);
  double t = pos - lo, a = v[i], b = v[j], d = b - a;
  return t >= 0.5 ? b - d * (1 - t) : a + d * t;
}
// np.median: the middle value, or the mean of the two middle ones
inline double np_median(std::vector<double> v) {
  if(v.empty()) return NaN;
  for(double x : v) if(x != x) return NaN;
  std::sort(v.begin(), v.end());
  size_t n = v.size();
  return n % 2 ? v[n / 2] : (v[n / 2 - 1] + v[n / 2]) / 2.0;
}

// intraday.fmt_clock: 570 -> '9:30 AM' (round half to even, as Python's round)
inline std::string fmt_clock(double minutes) {
  if(minutes != minutes) return "";
  long m = (long)std::nearbyint(minutes);
  long h = m / 60, mm = m % 60;
  const char *suffix = h < 12 ? "AM" : "PM";
  long h12 = h % 12 ? h % 12 : 12;
  char b[32];
  snprintf(b, sizeof(b), "%ld:%02ld %s", h12, mm, suffix);
  return b;
}

inline json pair_json(double a, double b) { return json::array({a, b}); }

}  // namespace siprun

#endif
