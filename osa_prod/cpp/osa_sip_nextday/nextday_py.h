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
// nextday_py.h: the Python / numpy / pandas number rules the next-day
// scan's outputs depend on, so the C++ twin writes the same bytes:
//   exact_mean      statistics.mean (an exact rational sum, then one
//                   correctly rounded division: GMP)
//   np_sum / np_mean numpy's float64 add.reduce (pairwise summation)
//   py_round        round(float, n) (correctly rounded decimal)
//   np_round        round(numpy.float64, n) = rint(x * 10^n) / 10^n
//   pandas_json     DataFrame.to_json's double text (double_precision 10)
//   py_min / py_max Python's min(a, b) / max(a, b) (the first unless the
//                   second compares smaller / greater: NaN rules)
// ----------------------------------------------------------- //
#ifndef OSA_SIP_NEXTDAY_PY_H
#define OSA_SIP_NEXTDAY_PY_H

#include <gmp.h>

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <string>
#include <vector>

namespace nextday {

static const double NaN = std::numeric_limits<double>::quiet_NaN();

// numpy 1.26 pairwise_sum_DOUBLE (the same as cpp/osa_sip_run/sip_run_tech.h np_pairwise_sum)
inline double np_sum(const double *a, size_t n) {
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
  return np_sum(a, n2) + np_sum(a + n2, n - n2);
}
inline double np_sum(const std::vector<double> &v) { return np_sum(v.data(), v.size()); }
inline double np_mean(const std::vector<double> &v) { return v.empty() ? NaN : np_sum(v) / (double)v.size(); }
// numpy std (ddof 0): sqrt(mean(|x - mean|^2)), every sum pairwise
inline double np_std(const std::vector<double> &v) {
  if(v.empty()) return NaN;
  double m = np_sum(v) / (double)v.size();
  std::vector<double> x(v.size());
  for(size_t i = 0; i < v.size(); i++) { double d = v[i] - m; x[i] = d * d; }
  return std::sqrt(np_sum(x) / (double)v.size());
}

// a rational -> the nearest double (ties to even), as Python's Fraction.__float__ (int true division)
inline double mpq_to_double(const mpq_t q) {
  int sign = mpq_sgn(q);
  if(sign == 0) return 0.0;
  mpz_t N, D, Q, R;
  mpz_inits(N, D, Q, R, NULL);
  mpz_abs(N, mpq_numref(q));
  mpz_set(D, mpq_denref(q));
  long e = (long)mpz_sizeinbase(N, 2) - (long)mpz_sizeinbase(D, 2);
  long k = 55 - e;                                   // the quotient gets 55 or 56 bits
  if(k >= 0) mpz_mul_2exp(N, N, (mp_bitcnt_t)k); else mpz_mul_2exp(D, D, (mp_bitcnt_t)(-k));
  mpz_tdiv_qr(Q, R, N, D);
  long shift = (long)mpz_sizeinbase(Q, 2) - 53;
  bool sticky = mpz_sgn(R) != 0;
  uint64_t low = 0;
  for(long b = 0; b < shift; b++) if(mpz_tstbit(Q, (mp_bitcnt_t)b)) low |= (uint64_t)1 << b;
  mpz_tdiv_q_2exp(Q, Q, (mp_bitcnt_t)shift);
  uint64_t m = (uint64_t)mpz_get_ui(Q), half = (uint64_t)1 << (shift - 1);
  if(low > half || (low == half && (sticky || (m & 1)))) m++;
  mpz_clears(N, D, Q, R, NULL);
  double r = std::ldexp((double)m, (int)(shift - k));
  return sign < 0 ? -r : r;
}

// statistics.mean of floats (Python 3.12): the exact sum over n, rounded once
inline double exact_mean(const std::vector<double> &v) {
  if(v.empty()) return NaN;
  for(double x : v) if(!std::isfinite(x)) { double s = 0; for(double y : v) s += y; return s / (double)v.size(); }
  mpq_t sum, x;
  mpq_inits(sum, x, NULL);
  for(double d : v) { mpq_set_d(x, d); mpq_add(sum, sum, x); }
  mpq_set_ui(x, (unsigned long)v.size(), 1);
  mpq_div(sum, sum, x);
  double r = mpq_to_double(sum);
  mpq_clears(sum, x, NULL);
  return r;
}

// statistics.median
inline double py_median(std::vector<double> v) {
  std::sort(v.begin(), v.end(), [](double a, double b) { return a < b; });
  size_t n = v.size();
  if(n == 0) return NaN;
  return n % 2 ? v[n / 2] : (v[n / 2 - 1] + v[n / 2]) / 2;
}

inline double py_round(double x, int n) {
  if(!std::isfinite(x)) return x;
  char buf[64];
  snprintf(buf, sizeof(buf), "%.*f", n, x);
  return strtod(buf, nullptr);
}
inline double np_round(double x, int n) {
  double f = std::pow(10.0, n);
  return std::nearbyint(x * f) / f;
}

inline double py_max(double a, double b) { return b > a ? b : a; }
inline double py_min(double a, double b) { return b < a ? b : a; }

// a number that remembers whether Python holds it as a numpy.float64 (round() differs)
struct PN {
  double v = 0;
  bool np = false;
};
inline PN pmax(PN a, PN b) { return b.v > a.v ? b : a; }
inline PN pmin(PN a, PN b) { return b.v < a.v ? b : a; }
inline PN padd(PN a, PN b) { return {a.v + b.v, a.np || b.np}; }
inline PN psub(PN a, PN b) { return {a.v - b.v, a.np || b.np}; }
inline PN pmul(PN a, PN b) { return {a.v * b.v, a.np || b.np}; }
inline PN pdiv(PN a, PN b) { return {a.v / b.v, a.np || b.np}; }
inline PN pf(double v) { return {v, false}; }
inline PN pnp(double v) { return {v, true}; }
inline double pround(PN x, int n) { return x.np ? np_round(x.v, n) : py_round(x.v, n); }

// DataFrame.to_json(orient='records') double text (pandas ultrajson, double_precision 10)
inline std::string pandas_json(double value) {
  bool neg = value < 0;
  double v = neg ? -value : value;
  const double thres_max = 1e16 - 1, thres_min = 1e-15;
  char buf[64];
  if(v > thres_max || (v != 0.0 && v < thres_min)) { snprintf(buf, sizeof(buf), "%.10g", neg ? -v : v); return buf; }
  const double pow10 = 1e10;
  unsigned long long whole = (unsigned long long)v;
  double tmp = (v - (double)whole) * pow10;
  unsigned long long frac = (unsigned long long)tmp;
  double diff = tmp - (double)frac;
  if(diff > 0.5) ++frac;
  else if(diff == 0.5 && (frac == 0 || (frac & 1))) ++frac;
  if((double)frac >= pow10) { frac = 0; ++whole; }
  std::string s = std::to_string(whole);
  if(frac == 0) s += ".0";
  else {
    std::string fs = std::to_string(frac);
    fs = std::string(10 - fs.size(), '0') + fs;
    while(!fs.empty() && fs.back() == '0') fs.pop_back();
    s += "." + fs;
  }
  return neg ? "-" + s : s;
}

}  // namespace nextday

#endif
