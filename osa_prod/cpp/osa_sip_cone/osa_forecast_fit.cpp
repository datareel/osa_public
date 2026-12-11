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
// osa_forecast_fit: fitting the forecast cone's model in C++ for osa_prod (the production twin of osa_public's
// python/osa_sip/osa_sip/forecast/fit.py, `osa_forecast.sh fit`; the Python file stays the development version).
//
// Samples from the archived SIP lists and the 5 minute bars (every pick of every archived list, an origin at the
// run time and every 5 minutes after while the list was the newest of its kind, up to 60 minutes, never past the
// session end), the model fit (time of day volatility, ridge quantile heads by majorize-minimize, ridge logistic
// plan odds, the dip head; shrinkage and fallbacks as fit.py), the holdout calibration and the walk-forward
// backtest that keeps only the heads that beat the baseline (fit_selected). Writes var/osa_forecast/
// forecast_model.json (indent 1, sorted keys) and, when missing or --reset-calibration, calibration.json.
//
//   osa_forecast_fit [--data DIR] [--archive DIR ...] [--bars DIR ...] [--follow-min 60] [--fit-date YYYY-MM-DD]
//                    [--holdout-days 2] [--out DIR] [--reset-calibration] [--dry-run] [--threads N]
//
// numpy's linear algebra (BLAS / LAPACK) sums in its own order, so the model is not byte-equal to the Python's:
// the parity gate (automate/tests/run_osa_forecast_tests.sh) checks the same samples, counts, selection and
// heads within a relative 1e-5 (full data 11/18: worst 6.8e-6, 49,473 samples, the same heads kept), the cones from
// both models within 2e-7. 1 min 18 s on 3 threads for the full data (the Python fit: about 50 min).
// ----------------------------------------------------------- //
#include <stdexcept>
#include <dirent.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <deque>
#include <fstream>
#include <functional>
#include <iostream>
#include <map>
#include <memory>
#include <regex>
#include <set>
#include <sstream>
#include <string>
#include <mutex>
#include <thread>
#include <vector>

#include "cone_model.h"
#include "reg_py.h"

using J = reg::J;
using cone::Bar;
using cone::Row;

static const int FOLLOW_MIN = 60;
static const double SHRINK_N0 = 1000;
static const size_t FULL_MIN_N = 150, INTERCEPT_MIN_N = 40;
static const double RIDGE = 25.0, TOD_N0 = 30;
static const size_t SELECT_MIN_N = 200;
static const char *SESSIONS[3] = {"pre", "regular", "post"};

static void log(const std::string &m) { std::fprintf(stderr, "%s\n", m.c_str()); std::fflush(stderr); }
static bool exists(const std::string &p) { struct stat st; return ::stat(p.c_str(), &st) == 0; }
static bool is_dir(const std::string &p) { struct stat st; return ::stat(p.c_str(), &st) == 0 && S_ISDIR(st.st_mode); }
static std::vector<std::string> list_dir(const std::string &d) {
  std::vector<std::string> out;
  DIR *dir = opendir(d.c_str());
  if(!dir) return out;
  while(struct dirent *e = readdir(dir)) { std::string n = e->d_name; if(n != "." && n != "..") out.push_back(n); }
  closedir(dir);
  std::sort(out.begin(), out.end());
  return out;
}
static void walk(const std::string &d, std::vector<std::string> &out) {
  for(auto &n : list_dir(d)) {
    std::string p = d + "/" + n;
    if(is_dir(p)) walk(p, out);
    else out.push_back(p);
  }
}

// ---------------------------------------------------------------- numpy pieces
static double np_pairwise(const double *a, size_t n) {
  if(n < 8) { double r = 0.; for(size_t i = 0; i < n; i++) r += a[i]; return r; }
  if(n <= 128) {
    double r[8];
    for(int j = 0; j < 8; j++) r[j] = a[j];
    size_t i;
    for(i = 8; i < n - (n % 8); i += 8) for(int j = 0; j < 8; j++) r[j] += a[i + j];
    double res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
    for(; i < n; i++) res += a[i];
    return res;
  }
  size_t n2 = n / 2;
  n2 -= n2 % 8;
  return np_pairwise(a, n2) + np_pairwise(a + n2, n - n2);
}
static double np_sum(const std::vector<double> &v) { return np_pairwise(v.data(), v.size()); }
static double np_mean(const std::vector<double> &v) { return np_sum(v) / double(v.size()); }
static double np_std(const std::vector<double> &v) {
  double m = np_mean(v);
  std::vector<double> d(v.size());
  for(size_t i = 0; i < v.size(); i++) { double x = v[i] - m; d[i] = x * x; }
  return std::sqrt(np_sum(d) / double(v.size()));
}
// np.quantile(v, q), method 'linear' (numpy 1.26 _quantile + _lerp)
static double np_quantile(std::vector<double> v, double q) {
  std::sort(v.begin(), v.end());
  size_t n = v.size();
  double vi = double(n) * q + (1 + q * (1 - 1 - 1)) - 1;
  double prev = std::floor(vi);
  double gamma = vi - prev;
  long lo = (long)prev, hi = lo + 1;
  lo = std::max(0L, std::min((long)n - 1, lo));
  hi = std::max(0L, std::min((long)n - 1, hi));
  double a = v[lo], b = v[hi];
  double diff = b - a;
  double r = a + diff * gamma;
  if(gamma >= 0.5) r = b - diff * (1 - gamma);
  return r;
}
static double np_median(std::vector<double> v) {
  std::sort(v.begin(), v.end());
  size_t n = v.size();
  if(n % 2) return v[n / 2];
  return (v[n / 2 - 1] + v[n / 2]) / 2.0;
}

// solve M x = r (Gaussian elimination, partial pivoting: LAPACK dgesv's algorithm)
static std::vector<double> solve(std::vector<double> M, std::vector<double> r, size_t p) {
  for(size_t c = 0; c < p; c++) {
    size_t piv = c;
    for(size_t i = c + 1; i < p; i++) if(std::fabs(M[i * p + c]) > std::fabs(M[piv * p + c])) piv = i;
    if(piv != c) {
      for(size_t j = 0; j < p; j++) std::swap(M[c * p + j], M[piv * p + j]);
      std::swap(r[c], r[piv]);
    }
    double d = M[c * p + c];
    if(d == 0) throw std::runtime_error("singular matrix");
    for(size_t i = c + 1; i < p; i++) {
      double f = M[i * p + c] / d;
      if(f == 0) continue;
      for(size_t j = c; j < p; j++) M[i * p + j] -= f * M[c * p + j];
      r[i] -= f * r[c];
    }
  }
  std::vector<double> x(p);
  for(size_t i = p; i-- > 0;) {
    double s = r[i];
    for(size_t j = i + 1; j < p; j++) s -= M[i * p + j] * x[j];
    x[i] = s / M[i * p + i];
  }
  return x;
}

// A = [1, X] (n x q, q = features + 1), row major
struct Design {
  size_t n = 0, q = 0;
  std::vector<double> a;
  double at(size_t i, size_t j) const { return a[i * q + j]; }
};
static Design design(const std::vector<std::vector<double>> &X) {
  Design d;
  d.n = X.size();
  d.q = (X.empty() ? cone::N_F : X[0].size()) + 1;
  d.a.resize(d.n * d.q);
  for(size_t i = 0; i < d.n; i++) {
    d.a[i * d.q] = 1.0;
    for(size_t j = 1; j < d.q; j++) d.a[i * d.q + j] = X[i][j - 1];
  }
  return d;
}
// A^T diag(w) A (w empty: ones), symmetric
static std::vector<double> gram(const Design &d, const std::vector<double> &w) {
  size_t q = d.q;
  std::vector<double> M(q * q, 0.0);
  for(size_t i = 0; i < d.n; i++) {
    const double *r = &d.a[i * q];
    double wi = w.empty() ? 1.0 : w[i];
    for(size_t j = 0; j < q; j++) {
      double v = wi * r[j];
      for(size_t k = j; k < q; k++) M[j * q + k] += v * r[k];
    }
  }
  for(size_t j = 0; j < q; j++) for(size_t k = 0; k < j; k++) M[j * q + k] = M[k * q + j];
  return M;
}
static std::vector<double> at_v(const Design &d, const std::vector<double> &v) {
  std::vector<double> o(d.q, 0.0);
  for(size_t i = 0; i < d.n; i++) for(size_t j = 0; j < d.q; j++) o[j] += d.a[i * d.q + j] * v[i];
  return o;
}
static std::vector<double> a_b(const Design &d, const std::vector<double> &b) {
  std::vector<double> o(d.n);
  for(size_t i = 0; i < d.n; i++) {
    double s = 0;
    for(size_t j = 0; j < d.q; j++) s += d.a[i * d.q + j] * b[j];
    o[i] = s;
  }
  return o;
}

static std::vector<double> qfit(const Design &A, const std::vector<double> &y, double tau, double lam = RIDGE, int iters = 60) {
  size_t q = A.q;
  std::vector<double> M = gram(A, {});
  for(size_t j = 1; j < q; j++) M[j * q + j] += lam;
  std::vector<double> b = solve(M, at_v(A, y), q);
  double sd = np_std(y);
  double eps = std::max(1e-6, 1e-3 * (sd != 0 ? sd : 1.0));
  std::vector<double> ones(q, 0.0);
  for(size_t i = 0; i < A.n; i++) for(size_t j = 0; j < q; j++) ones[j] += A.at(i, j);
  std::vector<double> w(A.n), wy(A.n);
  for(int it = 0; it < iters; it++) {
    std::vector<double> ab = a_b(A, b);
    for(size_t i = 0; i < A.n; i++) {
      double r = y[i] - ab[i];
      w[i] = 1.0 / (eps + std::fabs(r));
      wy[i] = w[i] * y[i] / 2.0;
    }
    std::vector<double> w2(A.n);
    for(size_t i = 0; i < A.n; i++) w2[i] = w[i] / 2.0;
    std::vector<double> lhs = gram(A, w2);
    for(size_t j = 1; j < q; j++) lhs[j * q + j] += 2.0 * lam;
    std::vector<double> rhs = at_v(A, wy);
    for(size_t j = 0; j < q; j++) rhs[j] += (tau - 0.5) * ones[j];
    std::vector<double> nb = solve(lhs, rhs, q);
    double mx = 0;
    for(size_t j = 0; j < q; j++) mx = std::max(mx, std::fabs(nb[j] - b[j]));
    b = nb;
    if(mx < 1e-7) break;
  }
  return b;
}

static double clip30(double v) { return std::max(-30.0, std::min(30.0, v)); }

static std::vector<double> logit_fit(const Design &A, const std::vector<double> &y, double lam = RIDGE, int iters = 50) {
  size_t q = A.q;
  std::vector<double> b(q, 0.0);
  for(int it = 0; it < iters; it++) {
    std::vector<double> z = a_b(A, b), mu(A.n), W(A.n), res(A.n);
    for(size_t i = 0; i < A.n; i++) {
      mu[i] = 1.0 / (1.0 + std::exp(-clip30(z[i])));
      W[i] = mu[i] * (1 - mu[i]) + 1e-9;
      res[i] = y[i] - mu[i];
    }
    std::vector<double> g = at_v(A, res);
    for(size_t j = 1; j < q; j++) g[j] -= lam * b[j];
    std::vector<double> H = gram(A, W);
    for(size_t j = 1; j < q; j++) H[j * q + j] += lam;
    std::vector<double> step = solve(H, g, q);
    double mx = 0;
    for(size_t j = 0; j < q; j++) { b[j] += step[j]; mx = std::max(mx, std::fabs(step[j])); }
    if(mx < 1e-8) break;
  }
  return b;
}

static J vec_json(const std::vector<double> &v) {
  J a = J::array();
  for(double x : v) a.push_back(x);
  return a;
}

static J shrink_quant(const std::vector<std::vector<double>> &X, const std::vector<double> &y, double tau) {
  size_t n = y.size();
  if(n < INTERCEPT_MIN_N) return J();
  size_t p = X.empty() ? cone::N_F : X[0].size();
  if(n < FULL_MIN_N) {
    std::vector<double> c(p + 1, 0.0);
    c[0] = np_quantile(y, tau);
    return vec_json(c);
  }
  Design A = design(X);
  std::vector<double> b = qfit(A, y, tau);
  std::vector<double> slopes(p);
  double f = double(n) / (double(n) + SHRINK_N0);
  for(size_t j = 0; j < p; j++) slopes[j] = b[j + 1] * f;
  std::vector<double> res(n);
  for(size_t i = 0; i < n; i++) {
    double s = 0;
    for(size_t j = 0; j < p; j++) s += X[i][j] * slopes[j];
    res[i] = y[i] - s;
  }
  std::vector<double> c = {np_quantile(res, tau)};
  c.insert(c.end(), slopes.begin(), slopes.end());
  return vec_json(c);
}

static J shrink_logit(const std::vector<std::vector<double>> &X, const std::vector<double> &y) {
  size_t n = y.size();
  if(n < INTERCEPT_MIN_N) return J();
  size_t p = X.empty() ? cone::N_F : X[0].size();
  double rate = std::min(0.98, std::max(0.02, np_mean(y)));
  if(n < FULL_MIN_N) {
    std::vector<double> c(p + 1, 0.0);
    c[0] = std::log(rate / (1 - rate));
    return vec_json(c);
  }
  Design A = design(X);
  std::vector<double> b = logit_fit(A, y);
  std::vector<double> slopes(p), off(n);
  double f = double(n) / (double(n) + SHRINK_N0);
  for(size_t j = 0; j < p; j++) slopes[j] = b[j + 1] * f;
  for(size_t i = 0; i < n; i++) { double s = 0; for(size_t j = 0; j < p; j++) s += X[i][j] * slopes[j]; off[i] = s; }
  double c = std::log(rate / (1 - rate));
  for(int it = 0; it < 50; it++) {
    std::vector<double> gy(n), hh(n);
    for(size_t i = 0; i < n; i++) {
      double mu = 1.0 / (1.0 + std::exp(-clip30(c + off[i])));
      gy[i] = y[i] - mu;
      hh[i] = mu * (1 - mu);
    }
    double g = np_sum(gy), h = np_sum(hh) + 1e-9;
    c += g / h;
    if(std::fabs(g / h) < 1e-9) break;
  }
  std::vector<double> out = {c};
  out.insert(out.end(), slopes.begin(), slopes.end());
  return vec_json(out);
}

// ---------------------------------------------------------------- samples
struct Labels {
  std::map<int, double> ret;
  bool has_win = false, has_t1 = false;
  double win = 0, mae = 0;
  int new_high = 0, t1_first = 0;
};
struct Sample {
  std::string day, session;
  const Row *row = nullptr;
  const std::vector<Bar> *sb = nullptr, *spy = nullptr;
  int k = -1, ks = -1, origin_end = 0;
  double p0 = 0, sigma0 = 0;
  Labels lab;
  std::vector<Bar> today() const { return cone::today_upto(*sb, day, k); }
  std::vector<Bar> spy_today() const { return ks >= 0 ? cone::today_upto(*spy, day, ks) : std::vector<Bar>(); }
};

static int session_end_of(const std::string &s) { return cone::session_end(s); }
static std::string phase_at(int minute) { return minute < 570 ? "pre" : minute < 960 ? "regular" : "post"; }
static std::string session_of_end(int end) { return end <= 570 ? "pre" : end <= 960 ? "regular" : "post"; }

static bool labels(const std::vector<Bar> &bars, int k, const std::string &session, const Row &row, Labels &lab) {
  const Bar &o = bars[k];
  std::string day = o.date;
  int end0 = o.end;
  double p0 = o.c;
  std::vector<const Bar *> later;
  for(size_t i = k + 1; i < bars.size(); i++) if(bars[i].date == day) later.push_back(&bars[i]);
  if(later.empty()) return false;
  int last_end = later.back()->end;
  int send = session_end_of(session);
  for(int h : cone::BAR_HORIZONS) {
    int t = end0 + h;
    if(t > send || last_end < t) continue;
    const Bar *u = nullptr;
    for(auto *b : later) if(b->end <= t) u = b;
    lab.ret[h] = std::log((u ? u->c : p0) / p0);
  }
  int win = std::min(60, send - end0);
  if(win < cone::BAR_MIN || last_end < end0 + win) return !lab.ret.empty();
  std::vector<const Bar *> window;
  for(auto *b : later) if(b->end <= end0 + win) window.push_back(b);
  lab.has_win = true;
  lab.win = win;
  double lo = p0;
  for(auto *b : window) lo = std::min(lo, b->l);
  lab.mae = std::max(0.0, std::log(p0 / lo));
  int ss = cone::session_start(session);
  bool any = false;
  double high = 0;
  for(int i = 0; i <= k; i++) if(bars[i].date == day && bars[i].start >= ss) { high = any ? std::max(high, bars[i].h) : bars[i].h; any = true; }
  if(!any) high = o.h;
  lab.new_high = 0;
  for(auto *b : window) if(b->h > high) lab.new_high = 1;
  double t1 = cone::pick_value(row, {"Sell_Target_1"}), stop = cone::pick_value(row, {"Stop_Exit"});
  if(cone::isnum(t1) && cone::isnum(stop) && t1 > p0 && p0 > stop) {
    int hit = 0;
    for(auto *b : window) {
      if(b->l <= stop) break;
      if(b->h >= t1) { hit = 1; break; }
    }
    lab.has_t1 = true;
    lab.t1_first = hit;
  }
  return true;
}

struct Store {
  std::deque<std::vector<Row>> lists;
  std::deque<cone::BarMap> bars;
};

static cone::BarMap day_bars(const std::vector<std::string> &dirs, const std::string &day) {
  cone::BarMap out;
  std::string compact;
  for(char c : day) if(c != '-') compact += c;
  for(auto &d : dirs) {
    std::vector<std::string> cands = {d + "/" + day + ".csv"};
    std::vector<std::string> runs;
    for(auto &n : list_dir(d))
      if(n.rfind(compact + "_", 0) == 0 && exists(d + "/" + n + "/bars_5m.csv")) runs.push_back(d + "/" + n + "/bars_5m.csv");
    if(!runs.empty()) cands.push_back(runs.back());
    for(auto &c : cands) {
      if(!exists(c)) continue;
      for(auto &kv : cone::read_bars(c)) {
        std::vector<Bar> mine;
        for(auto &b : kv.second) if(b.date == day) mine.push_back(b);
        if(!mine.empty() && mine.size() > out[kv.first].size()) out[kv.first] = mine;
      }
    }
  }
  for(auto it = out.begin(); it != out.end();) it = it->second.empty() ? out.erase(it) : std::next(it);
  return out;
}

static std::vector<Sample> collect(const std::vector<std::string> &archive_dirs, const std::vector<std::string> &bars_dirs,
                                   int follow_min, Store &store) {
  static const std::regex LIST_RE(R"(sip_daytrade_top10(?:_(pre|regular|post))?_(\d{8}_\d{6})\.csv(?:\.gz)?$)");
  std::map<std::pair<std::string, std::string>, std::string> found;
  for(auto &d : archive_dirs) {
    std::vector<std::string> files;
    walk(d, files);
    for(auto &p : files) {
      std::string base = p.substr(p.rfind('/') + 1);
      if(base.rfind("sip_daytrade_top10", 0) != 0) continue;
      std::smatch m;
      if(std::regex_search(base, m, LIST_RE)) found[{m[2].str(), m[1].matched ? m[1].str() : std::string("day")}] = p;
    }
  }
  std::map<std::string, std::vector<std::tuple<std::string, std::string, std::string>>> by_day;
  for(auto &kv : found) {
    const std::string &stamp = kv.first.first;
    std::string day = stamp.substr(0, 4) + "-" + stamp.substr(4, 2) + "-" + stamp.substr(6, 2);
    by_day[day].push_back({stamp, kv.first.second, kv.second});
  }
  auto minute_of = [](const std::string &stamp) {
    std::string t = stamp.substr(9, 6);
    return (atoi(t.substr(0, 2).c_str()) * 3600 + atoi(t.substr(2, 2).c_str()) * 60 + atoi(t.substr(4, 2).c_str())) / 60;
  };
  std::vector<Sample> samples;
  for(auto &kv : by_day) {
    const std::string &day = kv.first;
    store.bars.push_back(day_bars(bars_dirs, day));
    const cone::BarMap &bars = store.bars.back();
    if(bars.empty()) { log(day + ": no bars, skipped"); continue; }
    auto spy_it = bars.find("SPY");
    const std::vector<Bar> *spy = spy_it == bars.end() ? nullptr : &spy_it->second;
    auto &entries = kv.second;
    size_t n0 = samples.size();
    for(size_t i = 0; i < entries.size(); i++) {
      const std::string &stamp = std::get<0>(entries[i]), &kind = std::get<1>(entries[i]);
      int minute = minute_of(stamp);
      std::string session = phase_at(minute);
      int stop_at = std::min(minute + follow_min, session_end_of(session));
      for(size_t j = i + 1; j < entries.size(); j++)
        if(std::get<1>(entries[j]) == kind) { stop_at = std::min(stop_at, minute_of(std::get<0>(entries[j]))); break; }
      store.lists.push_back(cone::read_list(std::get<2>(entries[i])));
      for(const Row &row : store.lists.back()) {
        auto sit = bars.find(row.at("Ticker"));
        if(sit == bars.end() || sit->second.empty()) continue;
        const std::vector<Bar> &sb = sit->second;
        std::set<int> seen;
        for(int now_min = minute; now_min <= stop_at; now_min += cone::BAR_MIN) {
          if(now_min >= stop_at && now_min != minute) break;
          int k = cone::origin_index(sb, day, now_min);
          if(k < 0 || seen.count(k)) continue;
          seen.insert(k);
          if(session_of_end(sb[k].end) != session && session != "post") continue;
          Labels lab;
          if(!labels(sb, k, session, row, lab)) continue;
          Sample s;
          s.day = day; s.session = session; s.row = &row; s.lab = lab; s.sb = &sb; s.k = k;
          if(spy && !spy->empty()) { s.spy = spy; s.ks = cone::origin_index(*spy, day, now_min); }
          s.origin_end = sb[k].end; s.p0 = sb[k].c;
          s.sigma0 = cone::base_sigma(s.today(), cone::pick_value(row, {"ATR_Pct"}));
          samples.push_back(s);
        }
      }
    }
    log(day + ": " + std::to_string(entries.size()) + " lists, " + std::to_string(samples.size() - n0) + " samples");
  }
  return samples;
}

// ---------------------------------------------------------------- the model in use (cone_model.h reads it)
static cone::Model as_cone(const J &model, const J &cal = J::object()) {
  cone::Model m;
  m.ok = true;
  m.j = cone::json::parse(model.dump());
  m.cal = cone::json::parse(cal.dump());
  if(m.j.contains("mean")) cone::vec_of(m.j["mean"], m.mean);
  if(m.j.contains("sd")) cone::vec_of(m.j["sd"], m.sd);
  return m;
}
static double sigma_of(const Sample &s, const cone::Model &m) { return s.sigma0 * cone::tod_factor(m, s.session, s.origin_end); }
static std::vector<double> raw_of(const Sample &s, const cone::Model &m) {
  return cone::raw_features(*s.row, s.session, s.today(), sigma_of(s, m), s.spy_today(), s.origin_end);
}
static std::vector<double> x_of(const Sample &s, const cone::Model &m) { return cone::standardize(raw_of(s, m), m); }

static J fit_tod(const std::vector<const Sample *> &samples) {
  J out = J::object();
  for(const char *sess : SESSIONS) {
    std::vector<std::vector<double>> buckets(cone::TOD_BUCKETS);
    for(auto *s : samples)
      if(s->session == sess && s->lab.ret.count(5)) buckets[cone::tod_bucket(s->origin_end)].push_back(std::fabs(s->lab.ret.at(5)) / s->sigma0);
    J prof = J::array();
    for(auto &vals : buckets) {
      size_t n = vals.size();
      if(!n) { prof.push_back(1.0); continue; }
      double f = np_median(vals) / 0.6744897501960817;
      f = f > 0 ? std::max(0.3, std::min(3.0, f)) : 1.0;
      prof.push_back(1.0 + (f - 1.0) * double(n) / (double(n) + TOD_N0));
    }
    out[sess] = prof;
  }
  return out;
}

static J fit(const std::vector<const Sample *> &samples, const std::string &fit_date) {
  J model = J::object();
  model["format"] = cone::MODEL_FORMAT;
  model["fit_date"] = fit_date;
  J feats = J::array();
  for(int i = 0; i < cone::N_F; i++) feats.push_back(cone::FEATURES[i]);
  model["features"] = feats;
  model["version"] = "forecast-" + fit_date;
  model["mean"] = J::array();
  model["sd"] = J::array();
  model["sessions"] = J::object();
  model["n"] = J::object();
  model["tod"] = fit_tod(samples);
  cone::Model cm = as_cone(model);
  std::vector<std::vector<double>> raws;
  for(auto *s : samples) raws.push_back(raw_of(*s, cm));
  for(int i = 0; i < cone::N_F; i++) {
    std::vector<double> col;
    for(auto &r : raws) if(std::isfinite(r[i])) col.push_back(r[i]);
    model["mean"].push_back(col.empty() ? 0.0 : np_mean(col));
    double sd = col.size() > 1 ? np_std(col) : 0.0;
    model["sd"].push_back(col.size() > 1 && sd > 0 ? sd : 1.0);
  }
  cm = as_cone(model);
  std::map<const Sample *, std::vector<double>> xs;
  for(size_t i = 0; i < samples.size(); i++) xs[samples[i]] = cone::standardize(raws[i], cm);
  for(const char *sess : SESSIONS) {
    J node = J::object();
    node["quant"] = J::object();
    J counts = J::object();
    std::vector<const Sample *> ss;
    for(auto *s : samples) if(s->session == sess) ss.push_back(s);
    for(int h : cone::BAR_HORIZONS) {
      std::vector<std::vector<double>> X;
      std::vector<double> y;
      for(auto *s : ss) if(s->lab.ret.count(h)) {
        X.push_back(xs[s]);
        y.push_back(s->lab.ret.at(h) / (sigma_of(*s, cm) * std::sqrt(double(h) / cone::BAR_MIN)));
      }
      counts[std::to_string(h)] = (long long)y.size();
      if(y.empty()) continue;
      J heads = J::object();
      for(int t = 0; t < 5; t++) {
        J c = shrink_quant(X, y, cone::TAUS[t]);
        if(!c.is_null()) heads[cone::TAU_KEYS[t]] = c;
      }
      if(heads.size() == 5) node["quant"][std::to_string(h)] = heads;
    }
    for(const char *name : {"t1_first", "new_high"}) {
      std::vector<std::vector<double>> X;
      std::vector<double> y;
      bool t1 = std::string(name) == "t1_first";
      for(auto *s : ss) {
        if(t1 ? !s->lab.has_t1 : !s->lab.has_win) continue;
        X.push_back(xs[s]);
        y.push_back(double(t1 ? s->lab.t1_first : s->lab.new_high));
      }
      counts[name] = (long long)y.size();
      if(!y.empty()) {
        J c = shrink_logit(X, y);
        if(!c.is_null()) node[name] = c;
      }
    }
    {
      std::vector<std::vector<double>> X;
      std::vector<double> y;
      for(auto *s : ss) if(s->lab.has_win) {
        X.push_back(xs[s]);
        y.push_back(s->lab.mae / (sigma_of(*s, cm) * std::sqrt(s->lab.win / cone::BAR_MIN)));
      }
      counts["dip"] = (long long)y.size();
      if(!y.empty()) {
        J c = shrink_quant(X, y, 0.5);
        if(!c.is_null()) node["dip"] = c;
      }
    }
    model["sessions"][sess] = node;
    model["n"][sess] = counts;
  }
  return model;
}

static double needed_scale(double z, const double qs[5], bool outer) {
  double m = qs[2], lo = outer ? qs[0] : qs[1], hi = outer ? qs[4] : qs[3];
  if(z >= m) return hi > m ? (z - m) / (hi - m) : (z == m ? 0.0 : 99.0);
  return m > lo ? (m - z) / (m - lo) : 99.0;
}

static J calibrate(const J &model, const std::vector<const Sample *> &samples) {
  cone::Model cm = as_cone(model);
  J cal = J::object();
  for(const char *sess : SESSIONS) {
    cal[sess] = J::object();
    for(int h : cone::BAR_HORIZONS) {
      std::vector<double> n50, n80;
      for(auto *s : samples) {
        if(s->session != sess || !s->lab.ret.count(h)) continue;
        double qs[5];
        cone::quantiles_z(cm, sess, h, x_of(*s, cm), qs);
        double z = s->lab.ret.at(h) / (sigma_of(*s, cm) * std::sqrt(double(h) / cone::BAR_MIN));
        n50.push_back(needed_scale(z, qs, false));
        n80.push_back(needed_scale(z, qs, true));
      }
      double c50 = 1.0, c80 = 1.0;
      if(n80.size() >= 30) { c50 = np_quantile(n50, 0.5); c80 = np_quantile(n80, 0.8); }
      cal[sess][std::to_string(h)] = J{{"c50", std::min(cone::CAL_MAX, std::max(cone::CAL_MIN, c50))},
                                       {"c80", std::min(cone::CAL_MAX, std::max(cone::CAL_MIN, c80))}, {"n", (long long)n80.size()}};
    }
  }
  return cal;
}

static std::vector<std::string> days_of(const std::vector<const Sample *> &s) {
  std::set<std::string> d;
  for(auto *x : s) d.insert(x->day);
  return std::vector<std::string>(d.begin(), d.end());
}

static std::pair<J, J> fit_with_holdout(const std::vector<const Sample *> &samples, const std::string &fit_date, size_t holdout_days) {
  std::vector<std::string> days = days_of(samples);
  J cal;
  if(days.size() > holdout_days + 2) {
    std::string cut = days[days.size() - holdout_days];
    std::vector<const Sample *> train, test;
    for(auto *s : samples) (s->day < cut ? train : test).push_back(s);
    cal = calibrate(fit(train, fit_date), test);
  } else {
    cal = J::object();
    for(const char *sess : SESSIONS) {
      cal[sess] = J::object();
      for(int h : cone::BAR_HORIZONS) cal[sess][std::to_string(h)] = J{{"c50", 1.0}, {"c80", 1.0}, {"n", 0}};
    }
  }
  return {fit(samples, fit_date), cal};
}

static double pinball(double y, double q, double tau) { double d = y - q; return reg::py_max(tau * d, (tau - 1) * d); }
static double interval_score(double y, double lo, double hi, double alpha = 0.2) {
  double s = hi - lo;
  if(y < lo) s += 2 / alpha * (lo - y);
  else if(y > hi) s += 2 / alpha * (y - hi);
  return s;
}

struct Acc {
  bool t1 = false;
  long long n = 0, c50 = 0, c80 = 0, b50 = 0, b80 = 0, hits = 0;
  double pin = 0, bpin = 0, isc = 0, bisc = 0, brier = 0, bbrier = 0;
};

// one backtest day: fit on the days before d, score on d -> (session, horizon key) -> sums
static std::map<std::pair<std::string, std::string>, Acc> backtest_day(const std::vector<const Sample *> &samples,
                                                                        const std::vector<std::string> &days, size_t i) {
  const std::string &d = days[i];
  std::vector<const Sample *> train, test;
  for(auto *s : samples) { if(s->day < d) train.push_back(s); else if(s->day == d) test.push_back(s); }
  auto mc = fit_with_holdout(train, days[i - 1], 1);
  cone::Model cm = as_cone(mc.first, mc.second);
  std::map<std::pair<std::string, std::string>, Acc> acc;
  std::map<std::string, std::pair<long long, long long>> base_rate;      // session -> (hits, n) over train
  for(auto *t : train) if(t->lab.has_t1) { auto &b = base_rate[t->session]; b.first += t->lab.t1_first; b.second++; }
  for(auto *s : test) {
    std::vector<double> x = x_of(*s, cm);
    for(auto &hr : s->lab.ret) {
      int h = hr.first;
      double z = hr.second / (sigma_of(*s, cm) * std::sqrt(double(h) / cone::BAR_MIN));
      double qs[5];
      cone::quantiles_z(cm, s->session, h, x, qs);
      Acc &a = acc[{s->session, std::to_string(h)}];
      const double *bq = cone::NORMAL_Z;
      a.n++;
      a.c50 += qs[1] <= z && z <= qs[3];
      a.c80 += qs[0] <= z && z <= qs[4];
      a.b50 += bq[1] <= z && z <= bq[3];
      a.b80 += bq[0] <= z && z <= bq[4];
      std::vector<double> p1, p2;
      for(int t = 0; t < 5; t++) { p1.push_back(pinball(z, qs[t], cone::TAUS[t])); p2.push_back(pinball(z, bq[t], cone::TAUS[t])); }
      a.pin += reg::py_sum(p1) / 5;
      a.bpin += reg::py_sum(p2) / 5;
      a.isc += interval_score(z, qs[0], qs[4]);
      a.bisc += interval_score(z, bq[0], bq[4]);
    }
    if(s->lab.has_t1) {
      std::vector<double> coef;
      bool has = cone::head(cm, s->session, {"t1_first"}, coef);
      auto br = base_rate.find(s->session);
      double rate = br != base_rate.end() && br->second.second ? double(br->second.first) / double(br->second.second) : 0.5;
      double p = has ? cone::sigmoid(cone::linear(coef, x)) : rate;
      Acc &a = acc[{s->session, "t1"}];
      a.t1 = true;
      a.n++;
      a.hits += s->lab.t1_first;
      a.brier += (p - s->lab.t1_first) * (p - s->lab.t1_first);
      a.bbrier += (rate - s->lab.t1_first) * (rate - s->lab.t1_first);
    }
  }
  log("backtest " + d + ": " + std::to_string(test.size()) + " samples");
  return acc;
}

static J summarize(const std::vector<std::map<std::pair<std::string, std::string>, Acc>> &per_day) {
  std::map<std::pair<std::string, std::string>, Acc> tot;
  for(auto &day : per_day)
    for(auto &kv : day) {
      Acc &t = tot[kv.first];
      const Acc &a = kv.second;
      t.t1 = a.t1;
      t.n += a.n; t.c50 += a.c50; t.c80 += a.c80; t.b50 += a.b50; t.b80 += a.b80; t.hits += a.hits;
      t.pin += a.pin; t.bpin += a.bpin; t.isc += a.isc; t.bisc += a.bisc; t.brier += a.brier; t.bbrier += a.bbrier;
    }
  J out = J::array();
  for(auto &kv : tot) {             // sorted by (session, str(horizon)): the map's order
    const Acc &t = kv.second;
    double n = t.n ? double(t.n) : 1.0;
    J r = J::object();
    r["session"] = kv.first.first;
    if(t.t1) {
      r["horizon"] = "t1_first";
      r["n"] = t.n;
      r["hit_rate"] = double(t.hits) / n;
      r["brier"] = t.brier / n;
      r["base_brier"] = t.bbrier / n;
      r["brier_skill"] = t.bbrier > 0 ? 1 - t.brier / t.bbrier : 0.0;
    } else {
      r["horizon"] = std::stoi(kv.first.second);
      r["n"] = t.n;
      r["cover50"] = double(t.c50) / n; r["cover80"] = double(t.c80) / n;
      r["base_cover50"] = double(t.b50) / n; r["base_cover80"] = double(t.b80) / n;
      r["pinball"] = t.pin / n; r["base_pinball"] = t.bpin / n;
      r["interval"] = t.isc / n; r["base_interval"] = t.bisc / n;
      r["interval_skill"] = t.bisc > 0 ? 1 - t.isc / t.bisc : 0.0;
    }
    out.push_back(r);
  }
  return out;
}

static std::string iso_today() {
  time_t t = time(nullptr);
  struct tm l;
  localtime_r(&t, &l);
  char b[16];
  strftime(b, sizeof b, "%Y-%m-%d", &l);
  return b;
}
static std::string now_iso() {
  time_t t = time(nullptr);
  struct tm l;
  localtime_r(&t, &l);
  char b[32];
  strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S", &l);
  return b;
}
static void write_json(const std::string &path, const J &v) {
  std::string text;
  reg::dump_value(text, v, 0, true);
  std::string dir = path.substr(0, path.rfind('/'));
  std::string cur;
  for(size_t i = 0; i < dir.size(); i++) { cur += dir[i]; if(dir[i] == '/' && i) ::mkdir(cur.c_str(), 0755); }
  ::mkdir(dir.c_str(), 0755);
  std::string tmp = path + ".tmp." + std::to_string(getpid());
  // a failed write (disk full) never renames a truncated file over the good one (review 11/20)
  bool ok;
  { std::ofstream f(tmp, std::ios::binary); f << text << "\n"; f.flush(); ok = (bool)f; }
  if(!ok || ::rename(tmp.c_str(), path.c_str()) != 0) {
    ::unlink(tmp.c_str());
    throw std::runtime_error("cannot write " + path);
  }
}

static int real_main(int argc, char **argv) {
  std::string data, out, fit_date;
  std::vector<std::string> archive, bars;
  int follow = FOLLOW_MIN;
  size_t holdout = 2;
  unsigned threads = 2;
  bool reset = false, dry = false;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::string { if(i + 1 >= argc) { std::fprintf(stderr, "%s needs a value\n", a.c_str()); exit(64); } return argv[++i]; };
    if(a == "--data") data = val();
    else if(a == "--archive") archive.push_back(val());
    else if(a == "--bars") bars.push_back(val());
    else if(a == "--follow-min") follow = std::atoi(val().c_str());
    else if(a == "--fit-date") fit_date = val();
    else if(a == "--holdout-days") holdout = (size_t)std::atoi(val().c_str());
    else if(a == "--out") out = val();
    else if(a == "--threads") threads = (unsigned)std::max(1, std::atoi(val().c_str()));
    else if(a == "--reset-calibration") reset = true;
    else if(a == "--dry-run") dry = true;
    else { std::fprintf(stderr, "usage: osa_forecast_fit [--data DIR] [--archive DIR ...] [--bars DIR ...] [--follow-min N] [--fit-date D] "
                                "[--holdout-days N] [--out DIR] [--reset-calibration] [--dry-run] [--threads N]\n"); return 64; }
  }
  if(data.empty()) { const char *e = getenv("OSA_DATA"); data = e && *e ? e : std::string(getenv("HOME")) + "/osa_data"; }
  if(archive.empty()) {
    archive.push_back(data + "/screeners/sip/reports/archive");
    for(const char *r : {"var", "proc"}) archive.push_back(data + "/" + r + "/internal/screeners/sip/reports/archive");
  }
  if(bars.empty()) { bars.push_back(data + "/proc/osa_forecast/bars"); bars.push_back(data + "/proc/osa_forecast/inputs"); }
  Store store;
  std::vector<Sample> all = collect(archive, bars, follow, store);
  if(all.empty()) { log("no samples: nothing fit (check --archive and --bars)"); return 1; }
  std::vector<const Sample *> samples;
  for(auto &s : all) samples.push_back(&s);
  if(fit_date.empty()) fit_date = iso_today();
  // fit_selected
  auto mc = fit_with_holdout(samples, fit_date, holdout);
  J model = mc.first, cal = mc.second;
  std::vector<std::string> days = days_of(samples);
  const size_t min_train = 3;
  J summary = J::array();
  if(days.size() > min_train) {
    std::vector<std::map<std::pair<std::string, std::string>, Acc>> per_day(days.size() - min_train);
    std::vector<std::thread> pool;
    size_t next = 0;
    std::mutex mu;
    auto worker = [&]() {
      for(;;) {
        size_t i;
        { std::lock_guard<std::mutex> g(mu); if(next >= per_day.size()) return; i = next++; }
        per_day[i] = backtest_day(samples, days, i + min_train);
      }
    };
    for(unsigned t = 0; t < threads; t++) pool.emplace_back(worker);
    for(auto &t : pool) t.join();
    summary = summarize(per_day);
  }
  J selection = J::object();
  for(const char *sess : SESSIONS) {
    J &node = model["sessions"][sess];
    for(int h : cone::BAR_HORIZONS) {
      const J *row = nullptr;
      for(auto &r : summary) if(r["session"] == J(sess) && r["horizon"] == J(h)) { row = &r; break; }
      bool keep = row && (*row)["n"].get<long long>() >= (long long)SELECT_MIN_N && (*row)["interval_skill"].get<double>() > 0;
      selection[std::string(sess) + "/" + std::to_string(h)] = J{{"kept", keep}, {"n", row ? (*row)["n"] : J(0)},
                                                                  {"interval_skill", row ? (*row)["interval_skill"] : J()}};
      if(!keep && node.contains("quant")) node["quant"].erase(std::to_string(h));
    }
    const J *row = nullptr;
    for(auto &r : summary) if(r["session"] == J(sess) && r["horizon"] == J("t1_first")) { row = &r; break; }
    bool keep = row && (*row)["n"].get<long long>() >= (long long)SELECT_MIN_N && (*row)["brier_skill"].get<double>() > 0;
    selection[std::string(sess) + "/t1_first"] = J{{"kept", keep}, {"n", row ? (*row)["n"] : J(0)},
                                                   {"brier_skill", row ? (*row)["brier_skill"] : J()}};
    if(!keep) node.erase("t1_first");
  }
  model["selection"] = selection;
  model["backtest"] = summary;
  model["samples"] = (long long)samples.size();
  J dj = J::array();
  for(auto &d : days) dj.push_back(d);
  model["days"] = dj;
  if(out.empty()) out = data + "/var/osa_forecast";
  J printed = J::object();
  printed["samples"] = (long long)samples.size();
  printed["days"] = (long long)days.size();
  printed["n"] = model["n"];
  printed["calibration"] = cal;
  printed["selection"] = selection;
  std::string text;
  reg::dump_value(text, printed, 0, true);
  std::printf("%s\n", text.c_str());
  if(dry) { log("dry run: nothing written"); return 0; }
  write_json(out + "/forecast_model.json", model);
  std::string cpath = out + "/calibration.json";
  if(reset || !exists(cpath)) {
    cal["updated"] = now_iso();
    write_json(cpath, cal);
  }
  log("wrote " + out + "/forecast_model.json (" + std::to_string(samples.size()) + " samples, " + std::to_string(days.size()) + " days)");
  return 0;
}

// an error (a failed write) ends the run with exit 1 and one line, never an abort (review 11/20)
int main(int argc, char **argv) {
  try { return real_main(argc, argv); }
  catch(const std::exception &e) { std::fprintf(stderr, "osa_forecast_fit: %s\n", e.what()); return 1; }
}
