// SPDX-License-Identifier: GPL-3.0-or-later
#include "hold_ind.h"

#include <algorithm>
#include <cmath>

namespace osa::hdata {

static const double NaN = std::nan("");

Col ewm(const Col &x, double alpha) {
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

Col ewm_span(const Col &x, double span) { return ewm(x, 2.0 / (span + 1.0)); }

Col roll_mean(const Col &x, size_t w) {
  size_t n = x.size();
  Col out(n, NaN);
  double sum = 0, comp_add = 0, comp_rem = 0, prev = NaN;
  long nobs = 0, neg = 0, same = 0;
  auto add = [&](double v) {
    if(v != v) return;
    nobs++;
    double y = v - comp_add, t = sum + y;
    comp_add = t - sum - y;
    sum = t;
    if(std::signbit(v)) neg++;
    if(v == prev) same++;
    else same = 1;
    prev = v;
  };
  auto rem = [&](double v) {
    if(v != v) return;
    nobs--;
    double y = -v - comp_rem, t = sum + y;
    comp_rem = t - sum - y;
    sum = t;
    if(std::signbit(v)) neg--;
  };
  for(size_t i = 0; i < n; i++) {
    size_t s = i + 1 >= w ? i + 1 - w : 0;
    if(i == 0) {
      prev = x[0];
      same = 0;
      sum = comp_add = comp_rem = 0;
      neg = nobs = 0;
      add(x[i]);
    } else {
      size_t prev_s = i >= w ? i - w : 0;
      for(size_t j = prev_s; j < s; j++) rem(x[j]);
      add(x[i]);
    }
    if(nobs >= static_cast<long>(w) && nobs > 0) {
      double r = sum / static_cast<double>(nobs);
      if(same >= nobs) r = prev;
      else if(neg == 0 && r < 0) r = 0;
      else if(neg == nobs && r > 0) r = 0;
      out[i] = r;
    }
  }
  return out;
}

static double pairwise_sum_np(const double *a, size_t n) {
  if(n < 8) {
    double r = 0.0;
    for(size_t i = 0; i < n; i++) r += a[i];
    return r;
  }
  if(n <= 128) {
    double r[8];
    for(int j = 0; j < 8; j++) r[j] = a[j];
    size_t i = 8;
    for(; i < n - (n % 8); i += 8)
      for(size_t j = 0; j < 8; j++) r[j] += a[i + j];
    double res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
    for(; i < n; i++) res += a[i];
    return res;
  }
  size_t n2 = n / 2;
  n2 -= n2 % 8;
  return pairwise_sum_np(a, n2) + pairwise_sum_np(a + n2, n - n2);
}

double np_mean(const Col &v) {
  Col x;
  size_t n = 0;
  for(double d : v) {
    x.push_back(d == d ? d : 0.0);
    n += d == d;
  }
  return n ? pairwise_sum_np(x.data(), x.size()) / static_cast<double>(n) : NaN;
}

Col slice(const Col &v, long a, long b) {
  long n = static_cast<long>(v.size());
  auto fix = [&](long i) {
    if(i < 0) i += n;
    return std::max(0L, std::min(n, i));
  };
  long s = fix(a), e = fix(b);
  return e > s ? Col(v.begin() + s, v.begin() + e) : Col();
}

double smax(const Col &v) {
  double m = NaN;
  for(double x : v)
    if(x == x && (m != m || x > m)) m = x;
  return m;
}

double smin(const Col &v) {
  double m = NaN;
  for(double x : v)
    if(x == x && (m != m || x < m)) m = x;
  return m;
}

static void psar_trend(const Col &high, const Col &low, const Col &close, std::vector<int> &tr) {
  const double init_af = 0.02, af_step = 0.02, max_af = 0.2;
  size_t n = close.size();
  tr.assign(n, 0);
  if(!n) return;
  int trend = (n > 1 && close[1] >= close[0]) ? 1 : -1;
  double sar = trend == 1 ? low[0] : high[0];
  double ep = trend == 1 ? high[0] : low[0];
  double af = init_af;
  tr[0] = trend;
  for(size_t i = 1; i < n; i++) {
    sar = sar + af * (ep - sar);
    if(trend == 1) {
      sar = std::min({sar, low[i - 1], i >= 2 ? low[i - 2] : low[i - 1]});
      if(low[i] < sar) {
        trend = -1;
        sar = ep;
        ep = low[i];
        af = init_af;
      } else if(high[i] > ep) {
        ep = high[i];
        af = std::min(af + af_step, max_af);
      }
    } else {
      sar = std::max({sar, high[i - 1], i >= 2 ? high[i - 2] : high[i - 1]});
      if(high[i] > sar) {
        trend = 1;
        sar = ep;
        ep = high[i];
        af = init_af;
      } else if(low[i] < ep) {
        ep = low[i];
        af = std::min(af + af_step, max_af);
      }
    }
    tr[i] = trend;
  }
}

Ind indicators(const Col &h, const Col &l, const Col &c) {
  size_t n = c.size();
  Ind r;
  Col fast = ewm_span(c, 12), slow = ewm_span(c, 26);
  r.macd.assign(n, NaN);
  for(size_t i = 0; i < n; i++) r.macd[i] = fast[i] - slow[i];
  r.macd_signal = ewm_span(r.macd, 9);
  Col gain(n, NaN), loss(n, NaN);
  for(size_t i = 1; i < n; i++) {
    double d = c[i] - c[i - 1];
    gain[i] = d > 0 ? d : 0.0;
    loss[i] = d < 0 ? -d : 0.0;
  }
  Col ag = ewm(gain, 1.0 / 14), al = ewm(loss, 1.0 / 14);
  r.rsi.assign(n, NaN);
  for(size_t i = 0; i < n; i++) {
    if(al[i] == 0) {
      r.rsi[i] = 100.0;
      continue;
    }
    r.rsi[i] = 100 - 100 / (1 + ag[i] / al[i]);
  }
  Col pdm(n, 0.0), mdm(n, 0.0), trr(n, NaN);
  for(size_t i = 0; i < n; i++) {
    if(i > 0) {
      double up = h[i] - h[i - 1], down = -(l[i] - l[i - 1]);
      pdm[i] = (up > down && up > 0) ? up : 0.0;
      mdm[i] = (down > up && down > 0) ? down : 0.0;
      double pc = c[i - 1];
      trr[i] = std::max({h[i] - l[i], std::fabs(h[i] - pc), std::fabs(l[i] - pc)});
    } else trr[i] = h[i] - l[i];
  }
  Col atr = ewm(trr, 1.0 / 14);
  Col ps = ewm(pdm, 1.0 / 14), ms = ewm(mdm, 1.0 / 14);
  r.plus_di.assign(n, NaN);
  r.minus_di.assign(n, NaN);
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
  psar_trend(h, l, c, r.sar_trend);
  auto blank = [&](Col &x, size_t k) {
    for(size_t i = 0; i < std::min(k, n); i++) x[i] = NaN;
  };
  blank(r.macd, 33);
  blank(r.macd_signal, 33);
  blank(r.rsi, 13);
  blank(r.atr, 13);
  blank(r.adx, 27);
  blank(r.plus_di, 27);
  blank(r.minus_di, 27);
  return r;
}

}  // namespace osa::hdata
