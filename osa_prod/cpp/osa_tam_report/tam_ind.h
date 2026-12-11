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

// tam_ind.h: osa_tam's indicators, trend votes and forecast (indicators.py, forecast.py) on pandas' own arithmetic:
// rolling().mean() / .sum() with pandas' Kahan running sums, ewm(adjust=False).mean() with pandas' alpha (1 / (1 + com)),
// numpy's round (rint(x * 10^d) / 10^d) and Python's round (correctly rounded, ties to even).
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_TAM_IND_H
#define OSA_TAM_IND_H

#include <cmath>
#include <string>
#include <vector>

#include "tam_model.h"

namespace tam {

using Col = std::vector<double>;

// ---- rounding
inline double np_round(double x, int d) {                  // numpy around / DataFrame.round
  if(!std::isfinite(x)) return x;
  double f = std::pow(10.0, d);
  return std::nearbyint(x * f) / f;
}
inline double py_round(double x, int d) {                  // Python round(x, d)
  if(!std::isfinite(x)) return x;
  char b[512];
  snprintf(b, sizeof b, "%.*f", d, x);
  double r = std::strtod(b, nullptr);
  if(r == 0 && std::signbit(x)) r = -0.0;
  return r;
}

// ---- pandas rolling sum (min_periods mp) with Kahan add / remove compensation (aggregations.pyx roll_sum)
inline Col roll_sum(const Col &x, size_t w, long mp) {
  size_t n = x.size();
  Col out(n, NAN);
  double sum = 0, comp_add = 0, comp_rem = 0, prev = NAN;
  long nobs = 0, same = 0;
  auto add = [&](double v) {
    if(v != v) return;
    nobs++;
    double y = v - comp_add, t = sum + y;
    comp_add = t - sum - y; sum = t;
    if(v == prev) same++; else same = 1;
    prev = v;
  };
  auto rem = [&](double v) {
    if(v != v) return;
    nobs--;
    double y = -v - comp_rem, t = sum + y;
    comp_rem = t - sum - y; sum = t;
  };
  for(size_t i = 0; i < n; i++) {
    size_t s = i + 1 >= w ? i + 1 - w : 0;
    if(i == 0) { prev = x[0]; same = 0; sum = comp_add = comp_rem = 0; nobs = 0; add(x[0]); }
    else {
      size_t prev_s = i >= w ? i - w : 0;
      for(size_t j = prev_s; j < s; j++) rem(x[j]);
      add(x[i]);
    }
    if(nobs == 0 && mp == 0) out[i] = 0;
    else if(nobs >= mp) out[i] = same >= nobs ? prev * (double)nobs : sum;
  }
  return out;
}

// ---- pandas ewm(com=..., adjust=False).mean(): alpha = 1 / (1 + com)
inline Col ewm_com(const Col &x, double com) {
  double alpha = 1.0 / (1.0 + com);
  size_t n = x.size();
  Col out(n, NAN);
  if(!n) return out;
  double old_wt_factor = 1.0 - alpha, new_wt = alpha, old_wt = 1.0;
  double weighted = x[0];
  long nobs = weighted == weighted;
  out[0] = nobs >= 1 ? weighted : NAN;
  for(size_t i = 1; i < n; i++) {
    double cur = x[i];
    bool obs = cur == cur;
    nobs += obs;
    if(weighted == weighted) {
      old_wt *= old_wt_factor;
      if(obs) {
        if(weighted != cur) {
          weighted = old_wt * weighted + new_wt * cur;
          weighted /= (old_wt + new_wt);
        }
        old_wt = 1.0;
      }
    } else if(obs) weighted = cur;
    out[i] = nobs >= 1 ? weighted : NAN;
  }
  return out;
}
inline Col ewm_span(const Col &x, double span) { return ewm_com(x, (span - 1) / 2.0); }
inline Col ewm_alpha(const Col &x, double alpha) { return ewm_com(x, (1.0 - alpha) / alpha); }

// ---- the bars and every column the analysis adds
struct Bars {
  std::vector<std::string> index;          // 'YYYY-MM-DD HH:MM:SS'
  std::string tz;                          // '' = naive
  Col o, h, l, c, v;
  bool v_int = true;
  size_t size() const { return c.size(); }
};

struct Analysis {
  Col sma50, sma200, ema9, ema20, vwap, psar, macd, macd_signal, macd_hist, rsi, adx, plus_di, minus_di, atr;
  std::vector<int> sar_trend, vote_sar, vote_macd, vote_sma, vote_ema, vote_vwap, vote_rsi, vote_di, score, trend_age;
  std::vector<std::string> raw_trend, trend, action;
  std::vector<bool> trend_change;
};

// forecast.future_index: the time stamps ('YYYY-MM-DD HH:MM:SS', the index's form) of the next `bars` bars after the
// last one: daily bars on business days (pd.date_range freq 'B'), weekly on Fridays ('W-FRI'), monthly on the first
// business day of a month ('BMS') or a quarter ('BQS'); intraday bars at the index's times of day on business days
inline std::vector<std::string> future_index(const std::vector<std::string> &index, int bars, const std::string &interval, bool intraday) {
  std::vector<std::string> out;
  if(bars <= 0 || index.empty()) return out;
  const std::string &last = index.back();
  int64_t day;
  hold::parse_day(last.substr(0, 10), day);
  std::string tod = last.size() >= 19 ? last.substr(10, 9) : " 00:00:00";
  auto wd = [](int64_t d) { return hold::weekday(d); };
  if(!intraday) {
    std::string freq = interval == "1wk" ? "W-FRI" : interval == "1mo" ? "BMS" : interval == "3mo" ? "BQS" : "B";
    // the first business day on or after the first of the month (BMS / BQS anchors)
    auto month_start = [&](int y, int m) { int64_t d = hold::days_from_civil(y, m, 1); while(wd(d) >= 5) d++; return d; };
    auto on_anchor = [&](int64_t d) {
      if(freq == "B") return wd(d) < 5;
      if(freq == "W-FRI") return wd(d) == 4;
      int y, m, dd; hold::civil_from_days(d, y, m, dd);
      if(freq == "BQS" && (m - 1) % 3 != 0) return false;
      return d == month_start(y, m);
    };
    auto next_anchor = [&](int64_t d) {
      if(freq == "B") { do d++; while(wd(d) >= 5); return d; }
      if(freq == "W-FRI") return d + 7;
      int y, m, dd; hold::civil_from_days(d, y, m, dd);
      int step = freq == "BQS" ? 3 : 1;
      m += step; if(m > 12) { m -= 12; y++; }
      return month_start(y, m);
    };
    // date_range(last, periods=bars + 1, freq)[1:]: the first anchor on or after the last bar, then the next ones
    int64_t d = day;
    while(!on_anchor(d)) d++;
    for(int k = 0; k < bars; k++) { d = next_anchor(d); out.push_back(hold::day_iso(d) + tod); }
    return out;
  }
  std::set<std::string> times;
  for(auto &t : index) times.insert(t.size() >= 19 ? t.substr(11, 8) : "00:00:00");
  int64_t d = day;
  while((int)out.size() < bars) {
    for(auto &t : times) {
      std::string ts = hold::day_iso(d) + " " + t;
      if(ts > last.substr(0, 19)) { out.push_back(ts); if((int)out.size() == bars) break; }
    }
    do d++; while(wd(d) >= 5);                       // + BDay(1)
  }
  return out;
}

inline Analysis calculate(const Bars &b, double adx_threshold, int score_threshold, int confirm_bars, int fresh_bars, bool intraday = false) {
  size_t n = b.size();
  Analysis a;
  a.sma50 = hold::roll_mean(b.c, 50);
  a.sma200 = hold::roll_mean(b.c, 200);
  a.ema9 = ewm_span(b.c, 9);
  a.ema20 = ewm_span(b.c, 20);
  Col tpv(n), vol(n);
  for(size_t i = 0; i < n; i++) {
    double tp = (b.h[i] + b.l[i] + b.c[i]) / 3;
    vol[i] = b.v[i] == 0 ? NAN : b.v[i];
    tpv[i] = tp * vol[i];
  }
  a.vwap.assign(n, NAN);
  if(intraday) {
    // the session VWAP (resets every day): groupby(date).cumsum() of price x volume over that of the volume (Kahan sums,
    // a missing value stays missing and is skipped)
    double sn = 0, cn = 0, sd = 0, cd = 0;
    std::string session;
    for(size_t i = 0; i < n; i++) {
      std::string day = b.index[i].substr(0, 10);
      if(day != session) { session = day; sn = cn = sd = cd = 0; }
      double xn = NAN, xd = NAN;
      if(tpv[i] == tpv[i]) { double y = tpv[i] - cn, t = sn + y; cn = t - sn - y; sn = t; xn = t; }
      if(vol[i] == vol[i]) { double y = vol[i] - cd, t = sd + y; cd = t - sd - y; sd = t; xd = t; }
      a.vwap[i] = xn / xd;
    }
  } else {
    Col num = roll_sum(tpv, 20, 1), den = roll_sum(vol, 20, 1);
    for(size_t i = 0; i < n; i++) a.vwap[i] = num[i] / den[i];
    for(size_t i = 0; i < std::min<size_t>(19, n); i++) a.vwap[i] = NAN;
  }

  Col fast = ewm_span(b.c, 12), slow = ewm_span(b.c, 26);
  a.macd.assign(n, NAN);
  for(size_t i = 0; i < n; i++) a.macd[i] = fast[i] - slow[i];
  a.macd_signal = ewm_span(a.macd, 9);
  a.macd_hist.assign(n, NAN);
  for(size_t i = 0; i < n; i++) a.macd_hist[i] = a.macd[i] - a.macd_signal[i];

  Col gain(n, NAN), loss(n, NAN);
  for(size_t i = 1; i < n; i++) {
    double d = b.c[i] - b.c[i - 1];
    gain[i] = d != d ? d : (d < 0 ? 0.0 : d);            // clip(lower=0)
    double nd = -(d > 0 ? 0.0 : d);                      // -clip(upper=0)
    loss[i] = d != d ? d : nd;
  }
  Col ag = ewm_alpha(gain, 1.0 / 14), al = ewm_alpha(loss, 1.0 / 14);
  a.rsi.assign(n, NAN);
  for(size_t i = 0; i < n; i++) {
    double den2 = al[i] == 0 ? NAN : al[i];
    double rs = ag[i] / den2;
    double v = 100 - 100 / (1 + rs);
    a.rsi[i] = al[i] != 0 ? v : 100.0;                  // .where(avg_loss != 0, 100.0): NaN != 0 keeps the value
  }

  Col pdm(n, 0.0), mdm(n, 0.0), tr(n, NAN);
  for(size_t i = 0; i < n; i++) {
    double up = i ? b.h[i] - b.h[i - 1] : NAN, down = i ? -(b.l[i] - b.l[i - 1]) : NAN;
    pdm[i] = (up > down && up > 0) ? up : 0.0;
    mdm[i] = (down > up && down > 0) ? down : 0.0;
    double hl = b.h[i] - b.l[i];
    if(i == 0) tr[i] = hl;
    else {
      double pc = b.c[i - 1];
      double x1 = std::fabs(b.h[i] - pc), x2 = std::fabs(b.l[i] - pc);
      // DataFrame.max(axis=1) skips NaN
      double m = NAN;
      for(double x : {hl, x1, x2}) if(x == x && (m != m || x > m)) m = x;
      tr[i] = m;
    }
  }
  a.atr = ewm_alpha(tr, 1.0 / 14);
  Col ps = ewm_alpha(pdm, 1.0 / 14), ms = ewm_alpha(mdm, 1.0 / 14);
  a.plus_di.assign(n, NAN); a.minus_di.assign(n, NAN);
  Col dx(n, NAN);
  for(size_t i = 0; i < n; i++) {
    double safe = a.atr[i] == 0 ? NAN : a.atr[i];
    a.plus_di[i] = 100 * ps[i] / safe;
    a.minus_di[i] = 100 * ms[i] / safe;
  }
  for(size_t i = 0; i < n; i++) {
    double s = a.plus_di[i] + a.minus_di[i];
    if(s == 0) s = NAN;
    dx[i] = 100 * std::fabs(a.plus_di[i] - a.minus_di[i]) / s;
  }
  a.adx = ewm_alpha(dx, 1.0 / 14);

  // Parabolic SAR
  a.psar.assign(n, NAN); a.sar_trend.assign(n, 0);
  if(n) {
    int trend = (n > 1 && b.c[1] >= b.c[0]) ? 1 : -1;
    double sar = trend == 1 ? b.l[0] : b.h[0], ep = trend == 1 ? b.h[0] : b.l[0], af = 0.02;
    a.psar[0] = sar; a.sar_trend[0] = trend;
    for(size_t i = 1; i < n; i++) {
      sar = sar + af * (ep - sar);
      if(trend == 1) {
        sar = std::min({sar, b.l[i - 1], i >= 2 ? b.l[i - 2] : b.l[i - 1]});
        if(b.l[i] < sar) { trend = -1; sar = ep; ep = b.l[i]; af = 0.02; }
        else if(b.h[i] > ep) { ep = b.h[i]; af = std::min(af + 0.02, 0.2); }
      } else {
        sar = std::max({sar, b.h[i - 1], i >= 2 ? b.h[i - 2] : b.h[i - 1]});
        if(b.h[i] > sar) { trend = 1; sar = ep; ep = b.h[i]; af = 0.02; }
        else if(b.l[i] < ep) { ep = b.l[i]; af = std::min(af + 0.02, 0.2); }
      }
      a.psar[i] = sar; a.sar_trend[i] = trend;
    }
  }
  auto blank = [&](Col &c, size_t k) { for(size_t i = 0; i < std::min(k, n); i++) c[i] = NAN; };
  blank(a.ema20, 19);
  blank(a.macd, 33); blank(a.macd_signal, 33); blank(a.macd_hist, 33);
  blank(a.rsi, 13); blank(a.atr, 13);
  blank(a.adx, 27); blank(a.plus_di, 27); blank(a.minus_di, 27);

  // classify_trend
  auto vote = [](double x, double y) -> int { double d = x - y; if(d != d) return 0; return d > 0 ? 1 : d < 0 ? -1 : 0; };
  a.vote_sar = a.sar_trend;
  for(size_t i = 0; i < n; i++) {
    a.vote_macd.push_back(vote(a.macd[i], a.macd_signal[i]));
    a.vote_sma.push_back(vote(a.sma50[i], a.sma200[i]));
    a.vote_ema.push_back(vote(a.ema9[i], a.ema20[i]));
    a.vote_vwap.push_back(vote(b.c[i], a.vwap[i]));
    a.vote_rsi.push_back(vote(a.rsi[i], 50));
    a.vote_di.push_back(vote(a.plus_di[i], a.minus_di[i]));
    a.score.push_back(a.vote_sar[i] + a.vote_macd[i] + a.vote_sma[i] + a.vote_ema[i] + a.vote_vwap[i] + a.vote_rsi[i] + a.vote_di[i]);
    std::string t = a.score[i] >= score_threshold ? "Bullish" : a.score[i] <= -score_threshold ? "Bearish" : "Sideways";
    if(a.adx[i] < adx_threshold) t = "Sideways";
    if(a.adx[i] != a.adx[i]) t = "Warmup";
    a.raw_trend.push_back(t);
  }
  for(size_t i = 0; i < n; i++) {
    const std::string &label = a.raw_trend[i];
    size_t s = i + 1 >= (size_t)confirm_bars ? i + 1 - (size_t)confirm_bars : 0;
    bool same = true;
    for(size_t k = s; k <= i; k++) if(a.raw_trend[k] != a.raw_trend[s]) same = false;
    size_t len = i - s + 1;
    if(a.trend.empty() || label == "Warmup" || ((long)len == confirm_bars && same)) a.trend.push_back(label);
    else if(a.trend.back() == "Warmup") a.trend.push_back("Sideways");
    else a.trend.push_back(a.trend.back());
  }
  for(size_t i = 0; i < n; i++) a.trend_change.push_back((i == 0 || a.trend[i] != a.trend[i - 1]) && a.trend[i] != "Warmup");
  // add_trend_age, add_bar_actions
  for(size_t i = 0; i < n; i++) a.trend_age.push_back(i && a.trend[i] == a.trend[i - 1] ? a.trend_age[i - 1] + 1 : 1);
  for(size_t i = 0; i < n; i++) {
    const std::string &t = a.trend[i];
    bool fresh = a.trend_age[i] <= fresh_bars;
    a.action.push_back(t == "Bullish" ? (fresh ? "BUY" : "HOLD") : t == "Bearish" ? (fresh ? "SHORT SELL" : "SELL") : t == "Sideways" ? "HOLD" : "");
  }
  return a;
}

// np.median
inline double median(Col v) {
  if(v.empty()) return NAN;
  std::sort(v.begin(), v.end());
  size_t k = v.size() / 2;
  return v.size() % 2 ? v[k] : (v[k - 1] + v[k]) / 2;      // numpy: mean of the two middle values
}

}  // namespace tam

#endif
