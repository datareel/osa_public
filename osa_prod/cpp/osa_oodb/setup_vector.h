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
// setup_vector.h: realtime/trade/v1 - a trade event's setup at its time, in the layout of patterns/setup/v1
// (osa_ingest/pattern_vector_spec.h: 43 float32, the same slots), so a trade and the pattern setups like it are found
// with one query (plan claude_code_docs OSA_DB_PORT_VECTORS_OBJREPL_PLAN_20261119.md section 2; the owner 11/19/2026: "get
// the vectors for realtime trades and forecast cone completed").
//
// Made from the market bar store (osa_market: minute bars of the day, daily bars) as known at the event: only minute
// bars that closed before it, daily bars of earlier days. The measured values as they are, no thresholds; a value
// not known is 0 with its missing flag 1:
//   atr_pct      14-day average true range / the prior close, %
//   bar_min      minutes since midnight ET of the event / 1440
//   day_chg      last close / the prior close - 1, %
//   from_hod     last close / the day's high so far - 1, %          from_lod  ... / the day's low so far - 1, %
//   gap          the first regular-session open (09:30 ET bar) / the prior close - 1, % (missing before 09:30)
//   rsi_14       Wilder RSI of the last 14 minute closes / 100
//   rvol         the day's volume so far / the 20-day average daily volume
//   trend        +1 / 0 / -1: the last close against the close 5 minutes before
//   vwap_dist    last close / the day's VWAP so far ((h+l+c)/3 weighted by volume) - 1, %
//   phase        pre (04:00-09:30), regular (09:30-16:00), post (16:00-20:00), other; tf 1m; family none;
//   direction    BUY +1, SELL -1; price band from the event's price (its limit price, else the last close)
// Header only. Needs the TZ to be America/New_York (osaplat::set_eastern_tz) for the ET minutes.
// ----------------------------------------------------------- //
#ifndef OSA_OODB_SETUP_VECTOR_H
#define OSA_OODB_SETUP_VECTOR_H

#include <cmath>
#include <ctime>
#include <string>
#include <vector>

namespace osavec {

struct MinuteBar { int64_t t; double o, h, l, c, v; };   // t: epoch seconds of the bar's start
struct DailyBar { int64_t ymd; double o, h, l, c, v; };  // ymd: YYYYMMDD

const unsigned TRADE_DIM = 43;
inline const char *trade_spec_id() { return "realtime/trade/v1"; }

inline std::vector<float> trade_setup_vector(const std::vector<MinuteBar> &minute, const std::vector<DailyBar> &daily,
                                             int64_t day_ymd, int64_t t_sec, double event_price, int direction) {
  std::vector<float> v(TRADE_DIM, 0.0f);
  const double nan = std::nan("");
  // daily: prior close, 14-day ATR, 20-day average volume (days before the event's day)
  double prev = nan, atr = nan, avgvol = nan;
  {
    std::vector<const DailyBar *> d;
    for(auto &b : daily) if(b.ymd < day_ymd) d.push_back(&b);
    if(!d.empty()) prev = d.back()->c;
    if(d.size() >= 15) {
      double s = 0;
      for(size_t i = d.size() - 14; i < d.size(); i++) {
        double pc = d[i - 1]->c;
        s += std::max(d[i]->h - d[i]->l, std::max(std::fabs(d[i]->h - pc), std::fabs(d[i]->l - pc)));
      }
      atr = s / 14.0;
    }
    if(!d.empty()) {
      size_t n = std::min<size_t>(20, d.size());
      double s = 0;
      for(size_t i = d.size() - n; i < d.size(); i++) s += d[i]->v;
      avgvol = s / (double)n;
    }
  }
  // minute bars that closed before the event
  std::vector<const MinuteBar *> m;
  for(auto &b : minute) { if(b.t + 60 > t_sec) break; m.push_back(&b); }
  double last = nan, hod = nan, lod = nan, vol = 0, pv = 0, open930 = nan;
  struct tm et{};
  for(auto *b : m) {
    last = b->c;
    hod = hod == hod ? std::max(hod, b->h) : b->h;
    lod = lod == lod ? std::min(lod, b->l) : b->l;
    vol += b->v;
    pv += (b->h + b->l + b->c) / 3.0 * b->v;
    if(open930 != open930) {
      time_t tt = (time_t)b->t;
      localtime_r(&tt, &et);
      if(et.tm_hour * 60 + et.tm_min >= 570) open930 = b->o;
    }
  }
  time_t te = (time_t)t_sec;
  localtime_r(&te, &et);
  int mins = et.tm_hour * 60 + et.tm_min;
  double feat[10];
  bool have[10];
  for(int i = 0; i < 10; i++) { feat[i] = 0; have[i] = false; }
  auto setf = [&](int i, double x) { if(std::isfinite(x)) { feat[i] = x; have[i] = true; } };
  if(atr == atr && prev == prev && prev > 0) setf(0, atr / prev * 100.0);
  setf(1, mins / 1440.0);
  if(last == last && prev == prev && prev > 0) setf(2, (last / prev - 1.0) * 100.0);
  if(last == last && hod == hod && hod > 0) setf(3, (last / hod - 1.0) * 100.0);
  if(last == last && lod == lod && lod > 0) setf(4, (last / lod - 1.0) * 100.0);
  if(open930 == open930 && prev == prev && prev > 0) setf(5, (open930 / prev - 1.0) * 100.0);
  if(m.size() >= 15) {                                  // Wilder RSI over the last 14 changes
    double g = 0, l = 0;
    for(size_t i = m.size() - 14; i < m.size(); i++) {
      double d = m[i]->c - m[i - 1]->c;
      if(d > 0) g += d; else l -= d;
    }
    setf(6, (g + l) > 0 ? g / (g + l) : 0.5);
  }
  if(avgvol == avgvol && avgvol > 0 && !m.empty()) setf(7, vol / avgvol);
  if(m.size() >= 6) { double d = m.back()->c - m[m.size() - 6]->c; setf(8, d > 0 ? 1.0 : d < 0 ? -1.0 : 0.0); }
  if(last == last && vol > 0) setf(9, (last / (pv / vol) - 1.0) * 100.0);
  for(int i = 0; i < 10; i++) { v[2 * i] = (float)feat[i]; if(!have[i]) v[2 * i + 1] = 1.0f; }
  int pi = mins >= 240 && mins < 570 ? 0 : mins >= 570 && mins < 960 ? 1 : mins >= 960 && mins < 1200 ? 2 : 4;
  v[20 + pi] = 1.0f;
  v[25] = 1.0f;                                         // timeframe 1m
  v[34 + (direction < 0 ? 0 : direction > 0 ? 2 : 1)] = 1.0f;
  double p = std::isfinite(event_price) && event_price > 0 ? event_price : last;
  if(p == p && p > 0) v[37 + (p < 1 ? 0 : p < 5 ? 1 : p < 20 ? 2 : p < 100 ? 3 : 4)] = 1.0f;
  else v[42] = 1.0f;
  return v;
}

}  // namespace osavec

#endif
