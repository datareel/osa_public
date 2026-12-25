// SPDX-License-Identifier: GPL-3.0-or-later
// The TAM technical report of one ticker: the old OSA cpp/osa_tam_report tam_ind.h, tam_analyze.h, tam_data.h (the
// computing part) and tam_run.h, ported line for line (their comments name the pandas / numpy behaviour each line
// keeps). NOTICE: Rules based estimate from public market data. It is not financial advice.
#include "tam_analysis.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <map>
#include <optional>
#include <regex>
#include <set>

#include "../../core/pandas_csv.h"
#include "hold_ind.h"
#include "hold_time.h"
#include "tam_chart.h"
#include "tam_render.h"

namespace osa::tamr {

namespace {

// ---- numpy / pandas sums
double pairwise_sum_np(const double *a, size_t n) {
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
      for(int j = 0; j < 8; j++) r[j] += a[i + static_cast<size_t>(j)];
    double res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
    for(; i < n; i++) res += a[i];
    return res;
  }
  size_t n2 = n / 2;
  n2 -= n2 % 8;
  return pairwise_sum_np(a, n2) + pairwise_sum_np(a + n2, n - n2);
}
double np_sum(const Col &v) { return v.empty() ? 0.0 : pairwise_sum_np(v.data(), v.size()); }
double mean_pairwise_skipna(const Col &v) {
  Col x;
  size_t n = 0;
  for(double d : v) {
    x.push_back(d == d ? d : 0.0);
    n += d == d;
  }
  return n ? pairwise_sum_np(x.data(), x.size()) / static_cast<double>(n) : NAN;
}

// pandas rolling sum (min_periods mp) with Kahan add / remove compensation
Col roll_sum(const Col &x, size_t w, long mp) {
  size_t n = x.size();
  Col out(n, NAN);
  double sum = 0, comp_add = 0, comp_rem = 0, prev = NAN;
  long nobs = 0, same = 0;
  auto add = [&](double v) {
    if(v != v) return;
    nobs++;
    double y = v - comp_add, t = sum + y;
    comp_add = t - sum - y;
    sum = t;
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
  };
  for(size_t i = 0; i < n; i++) {
    size_t s = i + 1 >= w ? i + 1 - w : 0;
    if(i == 0) {
      prev = x[0];
      same = 0;
      sum = comp_add = comp_rem = 0;
      nobs = 0;
      add(x[0]);
    } else {
      size_t prev_s = i >= w ? i - w : 0;
      for(size_t j = prev_s; j < s; j++) rem(x[j]);
      add(x[i]);
    }
    if(nobs == 0 && mp == 0) out[i] = 0;
    else if(nobs >= mp) out[i] = same >= nobs ? prev * static_cast<double>(nobs) : sum;
  }
  return out;
}

// pandas ewm(com=..., adjust=False).mean(): alpha = 1 / (1 + com)
Col ewm_com(const Col &x, double com) {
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
Col ewm_span(const Col &x, double span) { return ewm_com(x, (span - 1) / 2.0); }
Col ewm_alpha(const Col &x, double alpha) { return ewm_com(x, (1.0 - alpha) / alpha); }

double median(Col v) {
  if(v.empty()) return NAN;
  std::sort(v.begin(), v.end());
  size_t k = v.size() / 2;
  return v.size() % 2 ? v[k] : (v[k - 1] + v[k]) / 2;
}

int64_t day_num(const std::string &t) {
  int64_t d = 0;
  hdata::parse_day(t.substr(0, 10), d);
  return d;
}
int wd(int64_t d) { return hdata::weekday_mon0(d); }

// forecast.future_index: the next `bars` bar times after the last one
std::vector<std::string> future_index(const std::vector<std::string> &index, int bars, const std::string &interval, bool intraday) {
  std::vector<std::string> out;
  if(bars <= 0 || index.empty()) return out;
  const std::string &last = index.back();
  int64_t day = day_num(last);
  std::string tod = last.size() >= 19 ? last.substr(10, 9) : " 00:00:00";
  if(!intraday) {
    std::string freq = interval == "1wk" ? "W-FRI" : interval == "1mo" ? "BMS" : interval == "3mo" ? "BQS" : "B";
    auto ymd = [](int64_t d, int &y, int &m) {
      std::string s = hdata::day_iso(d);
      y = std::atoi(s.substr(0, 4).c_str());
      m = std::atoi(s.substr(5, 2).c_str());
    };
    auto month_start = [&](int y, int m) {
      int64_t d = hdata::day_of(y, m, 1);
      while(wd(d) >= 5) d++;
      return d;
    };
    auto on_anchor = [&](int64_t d) {
      if(freq == "B") return wd(d) < 5;
      if(freq == "W-FRI") return wd(d) == 4;
      int y, m;
      ymd(d, y, m);
      if(freq == "BQS" && (m - 1) % 3 != 0) return false;
      return d == month_start(y, m);
    };
    auto next_anchor = [&](int64_t d) {
      if(freq == "B") {
        do d++;
        while(wd(d) >= 5);
        return d;
      }
      if(freq == "W-FRI") return d + 7;
      int y, m;
      ymd(d, y, m);
      m += freq == "BQS" ? 3 : 1;
      if(m > 12) {
        m -= 12;
        y++;
      }
      return month_start(y, m);
    };
    int64_t d = day;
    while(!on_anchor(d)) d++;
    for(int k = 0; k < bars; k++) {
      d = next_anchor(d);
      out.push_back(hdata::day_iso(d) + tod);
    }
    return out;
  }
  std::set<std::string> times;
  for(auto &t : index) times.insert(t.size() >= 19 ? t.substr(11, 8) : "00:00:00");
  int64_t d = day;
  while(static_cast<int>(out.size()) < bars) {
    for(auto &t : times) {
      std::string ts = hdata::day_iso(d) + " " + t;
      if(ts > last.substr(0, 19)) {
        out.push_back(ts);
        if(static_cast<int>(out.size()) == bars) break;
      }
    }
    do d++;
    while(wd(d) >= 5);
  }
  return out;
}

J F(double x) { return J(x); }
J I(long long x) { return J(x); }
double dget(const J &o, const char *k) {
  const J &v = jget(o, k);
  return isnum(v) ? v.get<double>() : NAN;
}
std::string fmt0(double v) { return fixed(v, 0); }

// ---- forecast.py
struct Forecast {
  J f = J::object();
  int bars = 0;
};

Forecast forecast(const Bars &b, const Analysis &a, const Settings &s, double slope20) {
  size_t n = b.size(), L = n - 1;
  std::string trend = a.trend[L];
  int age = a.trend_age[L];
  std::vector<std::pair<std::string, int>> runs;
  for(size_t i = 0; i < n; i++) {
    if(a.trend[i] == "Warmup") continue;
    if(runs.empty() || runs.back().first != a.trend[i]) runs.push_back({a.trend[i], 1});
    else runs.back().second++;
  }
  Col lengths;
  for(size_t k = 1; k + 1 < runs.size(); k++)
    if(runs[k].first == trend) lengths.push_back(static_cast<double>(runs[k].second));
  Col survivors;
  for(double x : lengths)
    if(x >= age) survivors.push_back(x);
  J dur = J::object();
  dur["Trend"] = trend;
  dur["Trend_Age_Bars"] = I(age);
  dur["Past_Runs"] = I(static_cast<long long>(lengths.size()));
  dur["Comparable_Runs"] = I(static_cast<long long>(survivors.size()));
  dur["Median_Run_Bars"] = F(lengths.empty() ? NAN : median(lengths));
  dur["Expected_Remaining_Bars"] = F(NAN);
  dur["Prob_Continue"] = F(NAN);
  dur["Horizon_Bars"] = I(s.horizon);
  if(survivors.size() >= 3) {
    dur["Expected_Remaining_Bars"] = F(std::max(median(survivors) - age, 0.0));
    double cnt = 0;
    for(double x : survivors)
      if(x >= age + s.horizon) cnt += 1;
    dur["Prob_Continue"] = F(py_round(cnt / static_cast<double>(survivors.size()), 2));
  }
  dur["Confidence"] = survivors.size() >= 15 ? "High" : survivors.size() >= 8 ? "Medium" : "Low";

  double close = b.c[L], atr = a.atr[L], psar = a.psar[L];
  double range_low = NAN, range_high = NAN;
  for(size_t i = n >= 20 ? n - 20 : 0; i < n; i++) {
    if(b.l[i] == b.l[i] && (range_low != range_low || b.l[i] < range_low)) range_low = b.l[i];
    if(b.h[i] == b.h[i] && (range_high != range_high || b.h[i] > range_high)) range_high = b.h[i];
  }
  J targets = J::object();
  auto pymin = [](double x, double y) { return y < x ? y : x; };
  auto pymax = [](double x, double y) { return y > x ? y : x; };
  if(trend == "Bullish") {
    targets["Sell_Target_1"] = F(pymax(close + atr, range_high));
    targets["Sell_Target_2"] = F(close + 2 * atr);
    targets["Sell_Target_3"] = F(close + 3 * atr);
    targets["Buy_Target_1"] = F(a.ema20[L]);
    targets["Buy_Target_2"] = F(NAN);
    targets["Buy_Target_3"] = F(NAN);
    targets["Stop"] = F(pymin(psar, close - 2 * atr));
  } else if(trend == "Bearish") {
    targets["Buy_Target_1"] = F(pymin(close - atr, range_low));
    targets["Buy_Target_2"] = F(close - 2 * atr);
    targets["Buy_Target_3"] = F(close - 3 * atr);
    targets["Sell_Target_1"] = F(a.ema20[L]);
    targets["Sell_Target_2"] = F(NAN);
    targets["Sell_Target_3"] = F(NAN);
    targets["Stop"] = F(pymax(psar, close + 2 * atr));
  } else {
    targets["Buy_Target_1"] = F(range_low);
    targets["Buy_Target_2"] = F(range_low - atr);
    targets["Buy_Target_3"] = F(NAN);
    targets["Sell_Target_1"] = F(range_high);
    targets["Sell_Target_2"] = F(range_high + atr);
    targets["Sell_Target_3"] = F(NAN);
    targets["Stop"] = F(NAN);
  }

  double remaining = dur["Expected_Remaining_Bars"].get<double>(), rsi = a.rsi[L];
  bool mature = remaining == remaining ? remaining <= 1 : (lengths.size() >= 3 && survivors.size() < 3);
  std::string action, reason;
  if(trend == "Bullish") {
    if(age <= s.fresh_bars) {
      action = "BUY";
      reason = "new uptrend (" + std::to_string(age) + " bars old)";
    } else if(mature) {
      action = "SELL";
      reason = "uptrend has run longer than most past uptrends - take profit at the sell targets";
    } else if(rsi >= 70) {
      action = "SELL";
      reason = "uptrend is overbought (RSI " + fmt0(rsi) + ") - take profit at the sell targets";
    } else {
      action = "HOLD";
      reason = "uptrend still running - hold longs, sell into the sell targets, buy dips at the buy target";
    }
  } else if(trend == "Bearish") {
    if(age <= s.fresh_bars) {
      action = "SHORT SELL";
      reason = "new downtrend (" + std::to_string(age) + " bars old)";
    } else if(mature) {
      action = "BUY";
      reason = "downtrend has run longer than most past downtrends - buy at the buy targets / cover shorts";
    } else if(rsi <= 30) {
      action = "BUY";
      reason = "downtrend is oversold (RSI " + fmt0(rsi) + ") - buy at the buy targets / cover shorts";
    } else {
      action = "SELL";
      reason = "downtrend still running - stay out of longs, buy only at the buy targets";
    }
  } else {
    action = "HOLD";
    reason = "sideways range - buy near the range low, sell near the range high";
  }

  double slope = slope20;
  int bars = remaining == remaining ? static_cast<int>(remaining) : 0;
  bool intra = s.intraday();
  auto bar_text = [&](const std::string &t) { return intra ? t.substr(0, 19) : t.substr(0, 10); };
  std::string expected_end;
  if(bars > 0) {
    std::vector<std::string> fut = future_index(b.index, bars, s.interval, intra);
    expected_end = bar_text(fut[static_cast<size_t>(bars) - 1]);
  }
  if(trend == "Bullish") slope = std::max(slope, 0.0);
  else if(trend == "Bearish") slope = std::min(slope, 0.0);
  else slope = 0.0;
  double limit = atr * std::sqrt(static_cast<double>(bars));
  double move = 0.0;
  if(bars > 0) {
    double m = slope * bars;
    move = m < -limit ? -limit : m > limit ? limit : m;
  }
  double adx_change = n > 6 ? a.adx[L] - a.adx[n - 6] : NAN;

  Forecast fc;
  J &f = fc.f;
  f["As_Of"] = bar_text(b.index[L]);
  f["Close"] = F(close);
  f["Action"] = action;
  f["Reason"] = reason;
  for(auto it = dur.begin(); it != dur.end(); ++it) f[it.key()] = it.value();
  f["Expected_End"] = expected_end;
  f["Slope_Per_Bar"] = F(slope);
  f["Projected_Price_At_End"] = F(bars > 0 ? close + move : NAN);
  f["ATR_14"] = F(atr);
  f["RSI_14"] = F(rsi);
  f["ADX_14"] = F(a.adx[L]);
  f["ADX_Change_5_Bars"] = F(adx_change);
  f["Score"] = I(a.score[L]);
  f["SMA_50"] = F(a.sma50[L]);
  f["SMA_200"] = F(a.sma200[L]);
  f["EMA_9"] = F(a.ema9[L]);
  f["EMA_20"] = F(a.ema20[L]);
  f["VWAP"] = F(a.vwap[L]);
  f["PSAR"] = F(a.psar[L]);
  f["MACD"] = F(a.macd[L]);
  f["MACD_Signal"] = F(a.macd_signal[L]);
  for(auto it = targets.begin(); it != targets.end(); ++it) f[it.key()] = it.value();
  fc.bars = bars;
  return fc;
}

// ---- the option contracts
double cell(const Raw &c, size_t r, int col) {
  if(col < 0) return NAN;
  const J &v = c.rows[r][static_cast<size_t>(col)];
  if(v.is_boolean()) return v.get<bool>() ? 1 : 0;
  return v.is_number() ? v.get<double>() : NAN;
}
std::string scell(const Raw &c, size_t r, int col) {
  if(col < 0) return "";
  const J &v = c.rows[r][static_cast<size_t>(col)];
  return v.is_string() ? v.get<std::string>() : "";
}
bool is_int_dtype(const std::string &d) { return d.rfind("int", 0) == 0 || d.rfind("uint", 0) == 0; }
bool is_float_dtype(const std::string &d) { return d.rfind("float", 0) == 0; }

// pd.to_numeric(column, errors='coerce').fillna(0) in place
void numeric_fill(Raw &c, const std::string &col) {
  int i = c.ci(col);
  if(i < 0) {
    c.cols.push_back(col);
    c.dtypes.push_back("float64");
    for(auto &r : c.rows) r.push_back(J(0.0));
    return;
  }
  size_t k = static_cast<size_t>(i);
  std::string d = c.dtypes[k];
  if(is_int_dtype(d)) return;
  if(is_float_dtype(d)) {
    for(auto &r : c.rows)
      if(!r[k].is_number()) r[k] = J(0.0);
    return;
  }
  bool all_int = true;
  std::vector<std::optional<double>> vals;
  for(auto &r : c.rows) {
    const J &v = r[k];
    if(v.is_boolean()) {
      vals.push_back(v.get<bool>() ? 1.0 : 0.0);
      continue;
    }
    if(v.is_number_integer()) {
      vals.push_back(v.get<double>());
      continue;
    }
    if(v.is_number()) {
      vals.push_back(v.get<double>());
      all_int = false;
      continue;
    }
    double x;
    if(v.is_string() && parse_float(v.get<std::string>(), x)) {
      long long n;
      if(!parse_int(v.get<std::string>(), n)) all_int = false;
      vals.push_back(x);
      continue;
    }
    vals.push_back(std::nullopt);
    all_int = false;
  }
  c.dtypes[k] = all_int ? "int64" : "float64";
  for(size_t r = 0; r < c.rows.size(); r++) {
    double x = vals[r] ? *vals[r] : 0.0;
    c.rows[r][k] = all_int ? J(static_cast<long long>(x)) : J(x);
  }
}

// options.bs_gamma (numpy's order of operations)
double bs_gamma(double spot, double strike, double years, double iv, double rate) {
  if(!(iv > 0)) iv = NAN;
  years = std::max(years, 1.0 / 365);
  if(!(strike > 0)) strike = NAN;
  double d1 = (std::log(spot / strike) + (rate + iv * iv / 2) * years) / (iv * std::sqrt(years));
  return std::exp(-(d1 * d1) / 2) / std::sqrt(2 * M_PI) / (spot * iv * std::sqrt(years));
}

// numpy.polyfit(arange(n), y, 1)[0]
double polyfit_slope(const Col &y) {
  size_t n = y.size();
  if(n < 2) return 0.0;
  double mx = static_cast<double>(n - 1) / 2.0, my = 0;
  for(double v : y) my += v;
  my /= static_cast<double>(n);
  double sxy = 0, sxx = 0;
  for(size_t i = 0; i < n; i++) {
    double dx = static_cast<double>(i) - mx;
    sxy += dx * (y[i] - my);
    sxx += dx * dx;
  }
  return sxy / sxx;
}

struct Prepared {
  Raw contracts;
  std::vector<long long> atm;
  std::string expirations;
};

// ticker_data's options part: the chains with Type / Expiration in front, concat, the numbers filled, then Unusual,
// Gamma, GEX and the four strikes nearest the price of the nearest expiration
Prepared prepare_options(const TickerData &d, const Settings &s, double price) {
  Prepared p;
  if(!d.options_error.empty()) return p;
  std::vector<Raw> frames;
  for(size_t i = 0; i < d.chains.size() && i < d.expirations.size(); i++) {
    const std::string &e = d.expirations[i];
    for(int side = 0; side < 2; side++) {
      Raw t = side == 0 ? d.chains[i].first : d.chains[i].second;
      if(t.empty()) continue;
      t.cols.insert(t.cols.begin(), {"Type", "Expiration"});
      t.dtypes.insert(t.dtypes.begin(), {"object", "object"});
      for(auto &r : t.rows) r.insert(r.begin(), {J(side == 0 ? "Call" : "Put"), J(e)});
      frames.push_back(t);
    }
  }
  if(d.expirations.empty() || frames.empty()) return p;
  Raw c = concat_raw(frames);
  for(const char *col : {"volume", "openInterest", "impliedVolatility", "lastPrice", "strike"}) numeric_fill(c, col);
  int64_t td = day_num(d.today);
  int ty = c.ci("Type"), ex = c.ci("Expiration"), st = c.ci("strike"), vo = c.ci("volume"), oi = c.ci("openInterest"), iv = c.ci("impliedVolatility");
  c.cols.push_back("Unusual");
  c.dtypes.push_back("bool");
  for(size_t r = 0; r < c.rows.size(); r++) {
    double v = cell(c, r, vo), o = cell(c, r, oi);
    c.rows[r].push_back(J(v > o && v >= s.unusual_volume));
  }
  c.cols.push_back("Gamma");
  c.dtypes.push_back("float64");
  c.cols.push_back("GEX");
  c.dtypes.push_back("float64");
  for(size_t r = 0; r < c.rows.size(); r++) {
    double days = std::max<double>(static_cast<double>(day_num(scell(c, r, ex)) - td), 0.0);
    double g = bs_gamma(price, cell(c, r, st), days / 365, cell(c, r, iv), s.rate);
    double sign = scell(c, r, ty) == "Call" ? 1 : -1;
    double gex = sign * (std::isnan(g) ? 0.0 : g) * cell(c, r, oi) * 100 * (price * price) * 0.01;
    c.rows[r].push_back(std::isnan(g) ? J() : J(g));
    c.rows[r].push_back(std::isnan(gex) ? J() : J(gex));
  }
  std::vector<std::pair<double, long long>> near;
  for(size_t r = 0; r < c.rows.size(); r++)
    if(scell(c, r, ex) == d.expirations[0]) near.push_back({std::fabs(cell(c, r, st) - price), static_cast<long long>(r)});
  std::stable_sort(near.begin(), near.end(), [](const auto &a, const auto &b) {
    if(std::isnan(a.first)) return false;
    if(std::isnan(b.first)) return true;
    return a.first < b.first;
  });
  for(size_t k = 0; k < near.size() && k < 4; k++) p.atm.push_back(near[k].second);
  for(size_t i = 0; i < d.expirations.size(); i++) p.expirations += (i ? ", " : "") + d.expirations[i];
  p.contracts = c;
  return p;
}

J analyze_options(const Raw &c, double price, const std::string &expirations_text, const std::string &today, const Settings &s,
                  const std::vector<long long> &atm_rows) {
  J out = J::object();
  if(c.empty() || expirations_text.empty()) {
    out["Options_Bias"] = "Unavailable";
    return out;
  }
  std::vector<std::string> exps;
  {
    std::string t = expirations_text;
    size_t p;
    while((p = t.find(", ")) != std::string::npos) {
      exps.push_back(t.substr(0, p));
      t = t.substr(p + 2);
    }
    exps.push_back(t);
  }
  int ty = c.ci("Type"), vo = c.ci("volume"), oi = c.ci("openInterest"), un = c.ci("Unusual"), iv = c.ci("impliedVolatility");
  Col cv, pv, coi, poi, ucv, upv;
  for(size_t r = 0; r < c.rows.size(); r++) {
    bool call = scell(c, r, ty) == "Call";
    (call ? cv : pv).push_back(cell(c, r, vo));
    (call ? coi : poi).push_back(cell(c, r, oi));
    if(cell(c, r, un) == 1) (call ? ucv : upv).push_back(cell(c, r, vo));
  }
  double call_vol = np_sum(cv), put_vol = np_sum(pv), call_oi = np_sum(coi), put_oi = np_sum(poi);
  double pc_volume = call_vol ? put_vol / call_vol : NAN, pc_oi = call_oi ? put_oi / call_oi : NAN;
  double unusual_calls = np_sum(ucv), unusual_puts = np_sum(upv);
  double ivsum = 0;
  int ivn = 0;
  for(long long r : atm_rows) {
    double x = cell(c, static_cast<size_t>(r), iv);
    if(x > 0) {
      ivsum += x;
      ivn++;
    }
  }
  double atm_iv = ivn ? ivsum / ivn : NAN;
  double days = std::max<double>(static_cast<double>(day_num(exps[0]) - day_num(today)), 1.0);
  double implied_move = atm_iv == atm_iv ? price * atm_iv * std::sqrt(days / 365) : NAN;
  std::string bias;
  if(pc_volume != pc_volume) bias = "Unavailable";
  else if(pc_volume <= s.bullish_pc) bias = "Bullish";
  else if(pc_volume >= s.bearish_pc) bias = "Bearish";
  else if(unusual_calls > 2 * unusual_puts && unusual_calls > 0) bias = "Bullish";
  else if(unusual_puts > 2 * unusual_calls && unusual_puts > 0) bias = "Bearish";
  else bias = "Neutral";
  out["Options_Expirations"] = expirations_text;
  out["Call_Volume"] = I(static_cast<long long>(call_vol));
  out["Put_Volume"] = I(static_cast<long long>(put_vol));
  out["Call_Open_Interest"] = I(static_cast<long long>(call_oi));
  out["Put_Open_Interest"] = I(static_cast<long long>(put_oi));
  out["Put_Call_Volume_Ratio"] = F(pc_volume == pc_volume ? py_round(pc_volume, 3) : NAN);
  out["Put_Call_OI_Ratio"] = F(pc_oi == pc_oi ? py_round(pc_oi, 3) : NAN);
  out["Unusual_Call_Volume"] = I(static_cast<long long>(unusual_calls));
  out["Unusual_Put_Volume"] = I(static_cast<long long>(unusual_puts));
  out["ATM_Implied_Volatility"] = F(atm_iv == atm_iv ? py_round(atm_iv, 4) : NAN);
  out["Implied_Move"] = F(implied_move);
  out["Implied_Move_Expiration"] = exps[0];
  out["Options_Bias"] = bias;
  return out;
}

J confirm_with_options(const J &f, const J &options) {
  std::string trend = jget(f, "Trend").get<std::string>(), action = jget(f, "Action").get<std::string>();
  std::string bias = jget(options, "Options_Bias").is_string() ? jget(options, "Options_Bias").get<std::string>() : "Unavailable";
  std::string confirmation, note;
  if(trend == "Sideways") {
    confirmation = "N/A (sideways)";
    note = (bias == "Neutral" || bias == "Unavailable") ? "" : "options lean " + lower(bias) + " - watch for a breakout that way";
  } else if(bias == trend) {
    confirmation = "Confirmed";
    note = "options flow agrees with the " + lower(trend) + " trend";
  } else if(bias == "Bullish" || bias == "Bearish") {
    confirmation = "Conflicting";
    note = "options flow is " + lower(bias) + " against a " + lower(trend) + " trend";
  } else {
    confirmation = "Unconfirmed";
    note = "options flow is " + lower(bias);
  }
  std::string final_ = action;
  if(confirmation == "Conflicting" && (action == "BUY" || action == "SHORT SELL")) {
    final_ = "HOLD";
    note += " - " + action + " held back until options agree";
  }
  J out = J::object();
  out["Technical_Action"] = action;
  out["Options_Confirmation"] = confirmation;
  out["Options_Action"] = final_;
  out["Options_Note"] = note;
  return out;
}


std::pair<J, ByStrike> analyze_gamma(const Raw &c, const Bars &b, const std::string &trend, double price, const Settings &s, const std::string &today) {
  J out = J::object();
  ByStrike bs;
  if(c.empty()) {
    out["Gamma_Squeeze_Score"] = F(NAN);
    out["Gamma_Squeeze_Risk"] = "Unavailable";
    return {out, bs};
  }
  int ty = c.ci("Type"), ex = c.ci("Expiration"), st = c.ci("strike"), vo = c.ci("volume"), oi = c.ci("openInterest"), gx = c.ci("GEX");
  bool oi_int = oi >= 0 && is_int_dtype(c.dtypes[static_cast<size_t>(oi)]), vo_int = vo >= 0 && is_int_dtype(c.dtypes[static_cast<size_t>(vo)]);
  Col calls_vol, near, unus;
  int64_t td = day_num(today);
  struct K {
    double sum = 0, comp = 0;
    long nobs = 0;
    void add(double v) {
      if(v != v) return;
      nobs++;
      double y = v - comp, t = sum + y;
      comp = t - sum - y;
      sum = t;
    }
  };
  std::map<double, std::map<std::string, std::array<K, 3>>> g;
  std::set<std::string> types;
  for(size_t r = 0; r < c.rows.size(); r++) {
    std::string t = scell(c, r, ty);
    double strike = cell(c, r, st), vol = cell(c, r, vo), o = cell(c, r, oi), gex = cell(c, r, gx);
    double days = std::max<double>(static_cast<double>(day_num(scell(c, r, ex)) - td), 0.0);
    if(t == "Call") {
      calls_vol.push_back(vol);
      if(strike > price && days <= s.near_days) near.push_back(vol);
      if(vol > o) unus.push_back(vol);
    }
    auto &a = g[strike][t];
    a[0].add(o);
    a[1].add(vol);
    a[2].add(gex);
    types.insert(t);
  }
  Col puts_vol;
  for(size_t r = 0; r < c.rows.size(); r++)
    if(scell(c, r, ty) == "Put") puts_vol.push_back(cell(c, r, vo));
  double call_vol = np_sum(calls_vol), put_vol = np_sum(puts_vol), near_otm = np_sum(near), unusual_calls = np_sum(unus);

  std::vector<std::string> values = {"GEX", "openInterest", "volume"};
  std::vector<std::pair<std::string, std::string>> pcols;
  for(auto &v : values)
    for(auto &t : types) pcols.push_back({v, t});
  bs.cols.push_back("Strike");
  for(auto &p : pcols) bs.cols.push_back(p.second + "_" + p.first);
  for(const char *need : {"Call_openInterest", "Put_openInterest", "Call_volume", "Put_volume", "Call_GEX", "Put_GEX"})
    if(std::find(bs.cols.begin(), bs.cols.end(), need) == bs.cols.end()) bs.cols.push_back(need);
  bs.cols.push_back("Net_GEX");
  auto is_int_col = [&](const std::string &col) {
    if(col.size() > 13 && col.compare(col.size() - 12, 12, "openInterest") == 0) return oi_int;
    if(col.size() > 7 && col.compare(col.size() - 6, 6, "volume") == 0) return vo_int;
    return false;
  };
  std::map<std::string, size_t> pos;
  for(size_t i = 0; i < bs.cols.size(); i++) pos[bs.cols[i]] = i;
  for(auto &kv : g) {
    std::vector<J> row(bs.cols.size());
    row[0] = F(kv.first);
    for(auto &p : pcols) {
      size_t vi = p.first == "GEX" ? 2 : p.first == "openInterest" ? 0 : 1;
      auto it = kv.second.find(p.second);
      double v = it == kv.second.end() ? 0.0 : it->second[vi].sum;
      std::string col = p.second + "_" + p.first;
      row[pos[col]] = is_int_col(col) ? I(static_cast<long long>(v)) : F(v);
    }
    for(const char *need : {"Call_openInterest", "Put_openInterest", "Call_volume", "Put_volume", "Call_GEX", "Put_GEX"}) {
      std::string nd = need;
      if(!types.count(nd.substr(0, nd.find('_')))) row[pos[nd]] = F(0.0);
    }
    double net = row[pos["Call_GEX"]].get<double>() + row[pos["Put_GEX"]].get<double>();
    row[pos["Net_GEX"]] = F(net);
    bs.rows.push_back(row);
  }
  auto col_d = [&](size_t r, const char *k) { return bs.rows[r][pos[k]].get<double>(); };
  double call_wall = NAN, put_wall = NAN, best = -INFINITY, bestp = -INFINITY;
  long cw = -1, pw = -1;
  for(size_t r = 0; r < bs.rows.size(); r++) {
    double k = col_d(r, "Strike");
    if(k > price) {
      double v = col_d(r, "Call_openInterest");
      if(v > best) {
        best = v;
        cw = static_cast<long>(r);
      }
    }
    if(k < price) {
      double v = col_d(r, "Put_openInterest");
      if(v > bestp) {
        bestp = v;
        pw = static_cast<long>(r);
      }
    }
  }
  if(cw >= 0 && best > 0) call_wall = col_d(static_cast<size_t>(cw), "Strike");
  if(pw >= 0 && bestp > 0) put_wall = col_d(static_cast<size_t>(pw), "Strike");
  Col netv, callv, putv;
  for(size_t r = 0; r < bs.rows.size(); r++) {
    netv.push_back(col_d(r, "Net_GEX"));
    callv.push_back(col_d(r, "Call_GEX"));
    putv.push_back(col_d(r, "Put_GEX"));
  }
  double net_gex = np_sum(netv), call_gex = np_sum(callv);
  double call_share = call_gex ? call_gex / (call_gex - np_sum(putv)) : 0.0;
  size_t n = b.size();
  double gain_5 = n > 6 ? b.c[n - 1] / b.c[n - 6] - 1 : 0;
  std::vector<std::pair<std::string, bool>> checks = {
      {"Calls dominate (call volume >= 2x puts)", call_vol >= 2 * std::max(put_vol, 1.0)},
      {"Short dated OTM calls >= 50% of call volume (<= " + std::to_string(s.near_days) + " days)", call_vol > 0 && near_otm / call_vol >= 0.5},
      {"Unusual call volume >= 25% of call volume", call_vol > 0 && unusual_calls / call_vol >= 0.25},
      {"Call wall within 10% above price", call_wall == call_wall && call_wall <= price * 1.10},
      {"Price moving up (bullish trend or 5 bar gain)", trend == "Bullish" || gain_5 > 0}};
  int score = 0;
  std::string passed;
  for(auto &ck : checks)
    if(ck.second) {
      score++;
      passed += (passed.empty() ? "" : "; ") + ck.first;
    }
  out["Gamma_Squeeze_Score"] = I(score);
  out["Gamma_Squeeze_Risk"] = score >= 4 ? "High" : score == 3 ? "Moderate" : "Low";
  out["Gamma_Checks_Passed"] = passed;
  out["Call_Wall"] = F(call_wall);
  out["Put_Wall"] = F(put_wall);
  out["Net_GEX"] = F(py_round(net_gex, 0));
  out["Call_Gamma_Share"] = F(py_round(call_share, 3));
  out["Gamma_Concentration"] = gamma_concentration(call_share);
  out["Near_OTM_Call_Volume"] = I(static_cast<long long>(near_otm));
  return {out, bs};
}

// ---- squeeze.py
std::optional<double> info_num(const J &info, const char *k) {
  const J &e = jget(info, k);
  if(!e.is_object()) return std::nullopt;
  std::string t = py_str(jget(e, "t"));
  const J &v = jget(e, "v");
  if(t != "int" && t != "float" && t != "int64" && t != "float64") return std::nullopt;
  if(!isnum(v)) return std::nullopt;
  return v.get<double>();
}

std::string day_of_epoch(double secs) {
  int64_t s = static_cast<int64_t>(std::floor(secs));
  int64_t d = s >= 0 ? s / 86400 : -((-s + 86399) / 86400);
  return hdata::day_iso(d);
}

J analyze_short_interest(const J &info, const Bars &b, const Analysis &a, const std::string &trend, int news_count, int news_days) {
  J out = J::object();
  auto shares_short = info_num(info, "sharesShort"), prior = info_num(info, "sharesShortPriorMonth");
  auto float_shares = info_num(info, "floatShares"), avg_volume = info_num(info, "averageVolume");
  auto short_pct = info_num(info, "shortPercentOfFloat");
  if(!short_pct && shares_short && *shares_short && float_shares && *float_shares) short_pct = *shares_short / *float_shares;
  auto dtc = info_num(info, "shortRatio");
  if(!dtc && shares_short && *shares_short && avg_volume && *avg_volume) dtc = *shares_short / *avg_volume;
  std::optional<double> change;
  if(shares_short && *shares_short && prior && *prior) change = *shares_short / *prior - 1;
  std::string as_of;
  {
    const J &e = jget(info, "dateShortInterest");
    const J &v = jget(e, "v");
    std::string t = py_str(jget(e, "t"));
    if(isnum(v) && (t == "int" || t == "float")) as_of = day_of_epoch(v.get<double>());
  }
  if(!short_pct) {
    out["Short_Squeeze_Score"] = F(NAN);
    out["Short_Squeeze_Risk"] = "Unavailable";
    out["Short_Interest_Pattern"] = "Unavailable";
    return out;
  }
  size_t n = b.size(), L = n - 1;
  double prior_high = NAN;
  Col vols;
  for(size_t i = n >= 21 ? n - 21 : 0; i + 1 < n; i++) {
    if(b.h[i] == b.h[i] && (prior_high != prior_high || b.h[i] > prior_high)) prior_high = b.h[i];
    vols.push_back(b.v[i]);
  }
  double avg20 = vols.empty() ? NAN : mean_pairwise_skipna(vols);
  double volume_ratio = (avg20 == avg20 && avg20 != 0) ? b.v[L] / avg20 : NAN;
  std::vector<std::pair<std::string, bool>> checks = {
      {"Short interest >= 15% of float", *short_pct >= 0.15},
      {"Short interest >= 25% of float", *short_pct >= 0.25},
      {"Days to cover >= 5", dtc && *dtc >= 5},
      {"Price breakout (above 20 bar high or new uptrend)", b.c[L] > prior_high || (trend == "Bullish" && a.trend_age[L] <= 5)},
      {"Volume spike (>= 1.5x 20 bar average)", volume_ratio == volume_ratio && volume_ratio >= 1.5},
      {"News catalyst in the last " + std::to_string(news_days) + " days", news_count > 0}};
  int score = 0;
  std::string passed;
  for(auto &ck : checks)
    if(ck.second) {
      score++;
      passed += (passed.empty() ? "" : "; ") + ck.first;
    }
  std::string pattern;
  if(!change) pattern = "No prior month data";
  else if(*change >= 0.05) pattern = trend == "Bullish" ? "Rising into uptrend (squeeze fuel)" : trend == "Bearish" ? "Rising (confirms downtrend)" : "Rising";
  else if(*change <= -0.05)
    pattern = trend == "Bullish" ? "Falling (short covering confirms uptrend)" : trend == "Bearish" ? "Falling (shorts taking profit)" : "Falling";
  else pattern = "Stable";
  out["Short_Squeeze_Score"] = I(score);
  out["Short_Squeeze_Risk"] = score >= 5 ? "High" : score >= 3 ? "Moderate" : "Low";
  out["Short_Checks_Passed"] = passed;
  out["Shares_Short"] = shares_short ? F(*shares_short) : J();
  out["Shares_Short_Prior_Month"] = prior ? F(*prior) : J();
  out["Short_Interest_Change"] = F(change ? py_round(*change, 4) : NAN);
  out["Short_Interest_Pattern"] = pattern;
  out["Short_Percent_Of_Float"] = F(py_round(*short_pct, 4));
  out["Days_To_Cover"] = F(dtc && *dtc ? py_round(*dtc, 2) : NAN);
  out["Float_Shares"] = float_shares ? F(*float_shares) : J();
  out["Short_Interest_Date"] = as_of;
  out["Volume_Ratio_20"] = F(volume_ratio == volume_ratio ? py_round(volume_ratio, 2) : NAN);
  out["Breakout_Level"] = F(prior_high);
  return out;
}

std::string short_confirmation(const std::string &trend, const J &shortj) {
  std::string pattern = jget(shortj, "Short_Interest_Pattern").is_string() ? jget(shortj, "Short_Interest_Pattern").get<std::string>() : "Unavailable";
  if(pattern == "Unavailable" || pattern == "No prior month data" || pattern == "Stable") return "Neutral";
  auto starts = [&](const char *p) { return pattern.rfind(p, 0) == 0; };
  if(trend == "Bullish") return (starts("Falling") || starts("Rising into")) ? "Confirms" : "Neutral";
  if(trend == "Bearish") return starts("Rising") ? "Confirms" : "Conflicts";
  return "Neutral";
}

J squeeze_adjust(const J &f, const std::string &options_action, const J &gamma, const J &shortj) {
  std::string action = options_action;
  std::vector<std::string> notes;
  std::string gr = py_str(jget(gamma, "Gamma_Squeeze_Risk")), sr = py_str(jget(shortj, "Short_Squeeze_Risk"));
  bool on = gr == "High" || sr == "High", watch = gr == "Moderate" || sr == "Moderate";
  std::string trend = jget(f, "Trend").get<std::string>();
  if(on && action == "SHORT SELL") {
    action = "HOLD";
    notes.push_back("squeeze risk is high - shorting held back");
  } else if(on && trend == "Bullish" && action == "SELL") {
    action = "HOLD";
    notes.push_back("squeeze risk is high - hold for the squeeze targets instead of selling early");
  } else if(on && trend == "Sideways") {
    double level = jget(shortj, "Breakout_Level").is_number() ? jget(shortj, "Breakout_Level").get<double>() : NAN;
    notes.push_back(level == level ? "squeeze risk is high - watch for a break above " + fixed(level, 2) : "squeeze risk is high - watch for an upside breakout");
  } else if(on) notes.push_back("squeeze risk is high - expect larger and faster moves than the targets suggest");
  else if(watch) notes.push_back("moderate squeeze risk");
  std::vector<double> targets;
  if(on || watch) {
    double close = dget(f, "Close");
    std::set<double> uniq;
    for(double t : {dget(gamma, "Call_Wall"), close + 3 * dget(f, "ATR_14")})
      if(t == t && t > close) uniq.insert(py_round(t, 2));
    targets.assign(uniq.begin(), uniq.end());
  }
  std::string note;
  for(size_t i = 0; i < notes.size(); i++) note += (i ? "; " : "") + notes[i];
  J out = J::object();
  out["Final_Action"] = action;
  out["Squeeze_Note"] = note;
  out["Squeeze_Target_1"] = F(targets.empty() ? NAN : targets[0]);
  out["Squeeze_Target_2"] = F(targets.size() > 1 ? targets[1] : NAN);
  return out;
}

// a Python number: its value and whether it is an int
struct PyNum {
  double v;
  bool is_int;
};
PyNum pn_int(double v) { return {v, true}; }
PyNum pn_f(double v) { return {v, false}; }
// CPython sum(): ints exact while every item is an int; then floats with Neumaier, later ints added plainly
PyNum py_sum_nums(const std::vector<PyNum> &v) {
  long long i = 0;
  size_t k = 0;
  for(; k < v.size() && v[k].is_int; k++) i += static_cast<long long>(v[k].v);
  if(k == v.size()) return pn_int(static_cast<double>(i));
  double f = static_cast<double>(i), c = 0;
  for(; k < v.size(); k++) {
    double x = v[k].v;
    if(v[k].is_int) {
      f += x;
      continue;
    }
    double t = f + x;
    if(std::fabs(f) >= std::fabs(x)) c += (f - t) + x;
    else c += (x - t) + f;
    f = t;
  }
  if(c != 0.0 && std::isfinite(c)) f += c;
  return pn_f(f);
}
J pyjson(const PyNum &n) { return n.is_int ? J(static_cast<long long>(n.v)) : J(n.v); }

J bullish_score(const J &row) {
  auto numv = [&](const char *k) -> std::optional<double> {
    const J &v = jget(row, k);
    if(v.is_boolean()) return v.get<bool>() ? 1.0 : 0.0;
    if(isnum(v)) {
      double x = v.get<double>();
      if(std::isnan(x)) return std::nullopt;
      return x;
    }
    double x;
    if(v.is_string() && parse_float(v.get<std::string>(), x) && !std::isnan(x)) return x;
    return std::nullopt;
  };
  auto sc = numv("Score");
  double score = sc && *sc ? *sc : 0;
  std::string trend = py_str(jget(row, "Trend"));
  std::string sconf = jget(row, "Short_Confirmation").is_string() ? jget(row, "Short_Confirmation").get<std::string>() : "Neutral";
  PyNum short_part;
  if(sconf == "Confirms") short_part = trend == "Bullish" ? pn_f(5.0) : trend == "Bearish" ? pn_f(0.0) : pn_f(2.5);
  else if(sconf == "Conflicts") short_part = trend == "Bearish" ? pn_f(5.0) : pn_f(0.0);
  else short_part = pn_f(2.5);
  auto gamma = numv("Gamma_Squeeze_Score"), shortv = numv("Short_Squeeze_Score");
  std::string ob = py_str(jget(row, "Options_Bias"));
  std::vector<std::pair<std::string, PyNum>> parts = {
      {"Score_Votes", pn_f(45 * (score + 7) / 14)},
      {"Score_Trend", trend == "Bullish" ? pn_int(15) : trend == "Sideways" ? pn_f(7.5) : pn_int(0)},
      {"Score_Options", ob == "Bullish" ? pn_int(15) : ob == "Bearish" ? pn_int(0) : pn_f(7.5)},
      {"Score_Gamma", gamma ? pn_f(10 * *gamma / 5) : pn_int(5)},
      {"Score_Short", shortv ? pn_f(10 * *shortv / 6) : pn_int(5)},
      {"Score_Short_Pattern", short_part}};
  std::vector<PyNum> vals;
  J out = J::object(), partsj = J::object();
  for(auto &p : parts) {
    PyNum r = p.second.is_int ? p.second : pn_f(py_round(p.second.v, 1));
    partsj[p.first] = pyjson(r);
    vals.push_back(r);
  }
  PyNum total = py_sum_nums(vals);
  out["Bullish_Score"] = total.is_int ? I(static_cast<long long>(total.v)) : F(py_round(total.v, 1));
  for(auto it = partsj.begin(); it != partsj.end(); ++it) out[it.key()] = it.value();
  return out;
}

const std::vector<std::string> LEAD_COLUMNS = {
    "Ticker", "Report", "Bullish_Score", "Final_Action", "Trend", "Close", "As_Of", "Generated", "Buy_Target_1", "Buy_Target_2", "Buy_Target_3",
    "Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Stop", "Squeeze_Target_1", "Squeeze_Target_2", "Trend_Age_Bars", "Expected_Remaining_Bars",
    "Expected_End", "Prob_Continue", "Projected_Price_At_End", "Technical_Action", "Options_Action", "Reason", "Options_Note", "Squeeze_Note"};

void merge_into(J &row, const J &part) {
  for(auto it = part.begin(); it != part.end(); ++it) row[it.key()] = it.value();
}
J order_columns(const J &row) {
  J out = J::object();
  for(auto &k : LEAD_COLUMNS)
    if(row.contains(k)) out[k] = row[k];
  for(auto it = row.begin(); it != row.end(); ++it)
    if(!out.contains(it.key())) out[it.key()] = it.value();
  return out;
}

// pipeline.bars_frame
Frame bars_frame(const Bars &b, const Analysis &a) {
  Frame f;
  auto add = [&](const std::string &c, Kind k) {
    f.cols.push_back(c);
    f.kind.push_back(k);
  };
  add("Date", Kind::OBJ);
  add("Time", Kind::OBJ);
  add("Timezone", Kind::OBJ);
  for(const char *c : {"Open", "High", "Low", "Close"}) add(c, Kind::FLT);
  add("Volume", b.v_int ? Kind::INT : Kind::FLT);
  for(const char *c : {"SMA_50", "SMA_200", "EMA_9", "EMA_20", "VWAP", "PSAR"}) add(c, Kind::FLT);
  add("SAR_Trend", Kind::INT);
  for(const char *c : {"MACD", "MACD_Signal", "MACD_Hist", "RSI_14", "ADX_14", "Plus_DI", "Minus_DI", "ATR_14"}) add(c, Kind::FLT);
  for(const char *c : {"Vote_SAR", "Vote_MACD", "Vote_SMA", "Vote_EMA", "Vote_VWAP", "Vote_RSI", "Vote_DI", "Score"}) add(c, Kind::INT);
  add("Raw_Trend", Kind::OBJ);
  add("Trend", Kind::OBJ);
  add("Trend_Change", Kind::BOOL);
  add("Trend_Age", Kind::INT);
  add("Action", Kind::OBJ);
  auto R = [](double x) { return J(np_round(x, 4)); };
  for(size_t i = 0; i < b.size(); i++) {
    J o = J::object();
    o["Date"] = b.index[i].substr(0, 10);
    o["Time"] = b.index[i].substr(11, 8);
    o["Timezone"] = b.tz;
    o["Open"] = R(b.o[i]);
    o["High"] = R(b.h[i]);
    o["Low"] = R(b.l[i]);
    o["Close"] = R(b.c[i]);
    o["Volume"] = b.v_int ? J(static_cast<long long>(b.v[i])) : R(b.v[i]);
    o["SMA_50"] = R(a.sma50[i]);
    o["SMA_200"] = R(a.sma200[i]);
    o["EMA_9"] = R(a.ema9[i]);
    o["EMA_20"] = R(a.ema20[i]);
    o["VWAP"] = R(a.vwap[i]);
    o["PSAR"] = R(a.psar[i]);
    o["SAR_Trend"] = static_cast<long long>(a.sar_trend[i]);
    o["MACD"] = R(a.macd[i]);
    o["MACD_Signal"] = R(a.macd_signal[i]);
    o["MACD_Hist"] = R(a.macd_hist[i]);
    o["RSI_14"] = R(a.rsi[i]);
    o["ADX_14"] = R(a.adx[i]);
    o["Plus_DI"] = R(a.plus_di[i]);
    o["Minus_DI"] = R(a.minus_di[i]);
    o["ATR_14"] = R(a.atr[i]);
    o["Vote_SAR"] = static_cast<long long>(a.vote_sar[i]);
    o["Vote_MACD"] = static_cast<long long>(a.vote_macd[i]);
    o["Vote_SMA"] = static_cast<long long>(a.vote_sma[i]);
    o["Vote_EMA"] = static_cast<long long>(a.vote_ema[i]);
    o["Vote_VWAP"] = static_cast<long long>(a.vote_vwap[i]);
    o["Vote_RSI"] = static_cast<long long>(a.vote_rsi[i]);
    o["Vote_DI"] = static_cast<long long>(a.vote_di[i]);
    o["Score"] = static_cast<long long>(a.score[i]);
    o["Raw_Trend"] = a.raw_trend[i];
    o["Trend"] = a.trend[i];
    o["Trend_Change"] = static_cast<bool>(a.trend_change[i]);
    o["Trend_Age"] = static_cast<long long>(a.trend_age[i]);
    o["Action"] = a.action[i];
    f.rows.push_back(o);
  }
  return f;
}

// the contracts as their CSV frame (pandas dtypes; a datetime column as its text)
Frame contracts_frame(const Raw &c) {
  Frame f;
  f.cols = c.cols;
  for(auto &d : c.dtypes) {
    if(is_int_dtype(d)) f.kind.push_back(Kind::INT);
    else if(is_float_dtype(d)) f.kind.push_back(Kind::FLT);
    else if(d == "bool") f.kind.push_back(Kind::BOOL);
    else if(d.rfind("datetime64", 0) == 0) f.kind.push_back(Kind::DT);
    else f.kind.push_back(Kind::OBJ);
  }
  for(auto &r : c.rows) {
    J o = J::object();
    for(size_t i = 0; i < f.cols.size(); i++) {
      J v = r[i];
      if(v.is_null() && (f.kind[i] == Kind::FLT || f.kind[i] == Kind::OBJ)) v = J(NAN);
      if(f.kind[i] == Kind::FLT && v.is_number()) v = J(v.get<double>());
      o[f.cols[i]] = v;
    }
    f.rows.push_back(o);
  }
  return f;
}

bool banned(const std::string &s) { return pandas::public_banned(s); }

bool is_public(const fs::path &p) {
  std::vector<std::string> parts;
  for(auto &x : p) parts.push_back(x.string());
  for(auto &x : parts)
    if(x == "archive" || x == "proc") return false;
  for(size_t i = 0; i < parts.size(); i++)
    if(parts[i] == "var" && !(i == 1 && parts[0] == "/")) return false;
  return true;
}

// storage.public_frame
Frame public_frame(const Frame &in) {
  Frame f;
  for(size_t i = 0; i < in.cols.size(); i++)
    if(!banned(in.cols[i])) {
      f.cols.push_back(in.cols[i]);
      f.kind.push_back(in.kind[i]);
    }
  bool has_type = f.has("Type");
  for(auto &r : in.rows) {
    if(has_type) {
      const J &t = jget(r, "Type");
      std::string s = lower(missing(t) ? "nan" : py_str(t));
      if(s.rfind("news", 0) == 0) continue;
    }
    J o = J::object();
    for(size_t i = 0; i < f.cols.size(); i++) {
      J v = jget(r, f.cols[i].c_str());
      if(f.kind[i] == Kind::OBJ && v.is_string()) v = pandas::public_cell(v.get<std::string>());
      o[f.cols[i]] = v;
    }
    f.rows.push_back(o);
  }
  return f;
}

}  // namespace

std::string gamma_concentration(double call_share) {
  return call_share >= 0.6 ? "Call heavy" : call_share <= 0.4 ? "Put heavy" : "Balanced";
}

std::vector<std::string> future_bar_index(const std::vector<std::string> &index, int bars, const std::string &interval, bool intraday) {
  return future_index(index, bars, interval, intraday);
}
bool is_public_path(const fs::path &p) { return is_public(p); }

bool Settings::intraday() const {
  return interval == "1m" || interval == "2m" || interval == "5m" || interval == "15m" || interval == "30m" || interval == "60m" || interval == "90m" ||
         interval == "1h";
}
std::string Settings::history_period() const {
  if(!period.empty()) return period;
  if(interval == "1m") return "7d";
  return intraday() ? "60d" : "5y";
}

int Raw::ci(const std::string &c) const {
  auto it = std::find(cols.begin(), cols.end(), c);
  return it == cols.end() ? -1 : static_cast<int>(it - cols.begin());
}

Raw concat_raw(const std::vector<Raw> &frames) {
  Raw out;
  for(auto &f : frames)
    for(auto &c : f.cols)
      if(out.ci(c) < 0) out.cols.push_back(c);
  for(auto &c : out.cols) {
    std::string cm;
    bool miss = false, first = true;
    for(auto &f : frames) {
      int i = f.ci(c);
      if(i < 0) {
        miss = true;
        continue;
      }
      std::string d = f.dtypes[static_cast<size_t>(i)];
      if(first) {
        cm = d;
        first = false;
        continue;
      }
      if(d == cm) continue;
      if((is_int_dtype(d) || is_float_dtype(d)) && (is_int_dtype(cm) || is_float_dtype(cm))) cm = "float64";
      else cm = "object";
    }
    if(miss) {
      if(is_int_dtype(cm)) cm = "float64";
      else if(cm == "bool") cm = "object";
    }
    out.dtypes.push_back(cm);
  }
  for(auto &f : frames)
    for(auto &row : f.rows) {
      std::vector<J> r;
      for(size_t k = 0; k < out.cols.size(); k++) {
        int i = f.ci(out.cols[k]);
        J v = i < 0 ? J() : row[static_cast<size_t>(i)];
        if(is_float_dtype(out.dtypes[k]) && v.is_number() && !v.is_boolean()) v = J(v.get<double>());
        r.push_back(v);
      }
      out.rows.push_back(r);
    }
  return out;
}

Frame public_catalysts(const Frame &in) {
  Frame f = in;
  f.rows.clear();
  for(const auto &r : in.rows)
    if(jget(r, "Type") != "Analyst") f.rows.push_back(r);
  return f;
}

Frame empty_catalysts() {
  Frame f;
  f.cols = {"Number", "Timestamp", "Type", "Tags", "Detail", "Source", "URL"};
  f.kind = {Kind::INT, Kind::OBJ, Kind::OBJ, Kind::OBJ, Kind::OBJ, Kind::OBJ, Kind::OBJ};
  return f;
}

Analysis calculate(const Bars &b, const Settings &st) {
  double adx_threshold = st.adx_threshold;
  int score_threshold = st.score_threshold, confirm_bars = st.confirm_bars, fresh_bars = st.fresh_bars;
  bool intraday = st.intraday();
  size_t n = b.size();
  Analysis a;
  a.sma50 = hdata::roll_mean(b.c, 50);
  a.sma200 = hdata::roll_mean(b.c, 200);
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
    double sn = 0, cn = 0, sd = 0, cd = 0;
    std::string session;
    for(size_t i = 0; i < n; i++) {
      std::string day = b.index[i].substr(0, 10);
      if(day != session) {
        session = day;
        sn = cn = sd = cd = 0;
      }
      double xn = NAN, xd = NAN;
      if(tpv[i] == tpv[i]) {
        double y = tpv[i] - cn, t = sn + y;
        cn = t - sn - y;
        sn = t;
        xn = t;
      }
      if(vol[i] == vol[i]) {
        double y = vol[i] - cd, t = sd + y;
        cd = t - sd - y;
        sd = t;
        xd = t;
      }
      a.vwap[i] = xn / xd;
    }
  } else {
    Col num_ = roll_sum(tpv, 20, 1), den = roll_sum(vol, 20, 1);
    for(size_t i = 0; i < n; i++) a.vwap[i] = num_[i] / den[i];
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
    gain[i] = d != d ? d : (d < 0 ? 0.0 : d);
    double nd = -(d > 0 ? 0.0 : d);
    loss[i] = d != d ? d : nd;
  }
  Col ag = ewm_alpha(gain, 1.0 / 14), al = ewm_alpha(loss, 1.0 / 14);
  a.rsi.assign(n, NAN);
  for(size_t i = 0; i < n; i++) {
    double den2 = al[i] == 0 ? NAN : al[i];
    double rs = ag[i] / den2;
    double v = 100 - 100 / (1 + rs);
    a.rsi[i] = al[i] != 0 ? v : 100.0;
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
      double m = NAN;
      for(double x : {hl, x1, x2})
        if(x == x && (m != m || x > m)) m = x;
      tr[i] = m;
    }
  }
  a.atr = ewm_alpha(tr, 1.0 / 14);
  Col ps = ewm_alpha(pdm, 1.0 / 14), ms = ewm_alpha(mdm, 1.0 / 14);
  a.plus_di.assign(n, NAN);
  a.minus_di.assign(n, NAN);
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
  a.psar.assign(n, NAN);
  a.sar_trend.assign(n, 0);
  if(n) {
    int trend = (n > 1 && b.c[1] >= b.c[0]) ? 1 : -1;
    double sar = trend == 1 ? b.l[0] : b.h[0], ep = trend == 1 ? b.h[0] : b.l[0], af = 0.02;
    a.psar[0] = sar;
    a.sar_trend[0] = trend;
    for(size_t i = 1; i < n; i++) {
      sar = sar + af * (ep - sar);
      if(trend == 1) {
        sar = std::min({sar, b.l[i - 1], i >= 2 ? b.l[i - 2] : b.l[i - 1]});
        if(b.l[i] < sar) {
          trend = -1;
          sar = ep;
          ep = b.l[i];
          af = 0.02;
        } else if(b.h[i] > ep) {
          ep = b.h[i];
          af = std::min(af + 0.02, 0.2);
        }
      } else {
        sar = std::max({sar, b.h[i - 1], i >= 2 ? b.h[i - 2] : b.h[i - 1]});
        if(b.h[i] > sar) {
          trend = 1;
          sar = ep;
          ep = b.h[i];
          af = 0.02;
        } else if(b.l[i] < ep) {
          ep = b.l[i];
          af = std::min(af + 0.02, 0.2);
        }
      }
      a.psar[i] = sar;
      a.sar_trend[i] = trend;
    }
  }
  auto blank = [&](Col &c, size_t k) {
    for(size_t i = 0; i < std::min(k, n); i++) c[i] = NAN;
  };
  blank(a.ema20, 19);
  blank(a.macd, 33);
  blank(a.macd_signal, 33);
  blank(a.macd_hist, 33);
  blank(a.rsi, 13);
  blank(a.atr, 13);
  blank(a.adx, 27);
  blank(a.plus_di, 27);
  blank(a.minus_di, 27);
  auto vote = [](double x, double y) -> int {
    double d = x - y;
    if(d != d) return 0;
    return d > 0 ? 1 : d < 0 ? -1 : 0;
  };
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
    size_t s = i + 1 >= static_cast<size_t>(confirm_bars) ? i + 1 - static_cast<size_t>(confirm_bars) : 0;
    bool same = true;
    for(size_t k = s; k <= i; k++)
      if(a.raw_trend[k] != a.raw_trend[s]) same = false;
    size_t len = i - s + 1;
    if(a.trend.empty() || label == "Warmup" || (static_cast<long>(len) == confirm_bars && same)) a.trend.push_back(label);
    else if(a.trend.back() == "Warmup") a.trend.push_back("Sideways");
    else a.trend.push_back(a.trend.back());
  }
  for(size_t i = 0; i < n; i++) a.trend_change.push_back((i == 0 || a.trend[i] != a.trend[i - 1]) && a.trend[i] != "Warmup");
  for(size_t i = 0; i < n; i++) a.trend_age.push_back(i && a.trend[i] == a.trend[i - 1] ? a.trend_age[i - 1] + 1 : 1);
  for(size_t i = 0; i < n; i++) {
    const std::string &t = a.trend[i];
    bool fresh = a.trend_age[i] <= fresh_bars;
    a.action.push_back(t == "Bullish" ? (fresh ? "BUY" : "HOLD") : t == "Bearish" ? (fresh ? "SHORT SELL" : "SELL") : t == "Sideways" ? "HOLD" : "");
  }
  return a;
}

bool write_csv(const Frame &f, const fs::path &path) {
  return write_file(path, to_csv(is_public(path) ? public_frame(f) : f));
}

Report analyze_ticker(const TickerData &d, const Settings &s, const fs::path &root, const std::string &generated, const std::string &stamp,
                      const LogFn &log) {
  Report rep;
  const Bars &b = d.bars;
  if(static_cast<long long>(b.size()) < s.min_bars) {
    rep.error = "only " + std::to_string(b.size()) + " bars returned, need at least " + std::to_string(s.min_bars);
    return rep;
  }
  const std::string &symbol = d.symbol;
  Col last20(b.c.end() - static_cast<long>(std::min<size_t>(20, b.c.size())), b.c.end());
  double slope20 = polyfit_slope(last20);
  double price = b.c.back();
  Analysis a = calculate(b, s);
  Forecast fc = forecast(b, a, s, slope20);
  J &f = fc.f;
  log("INFO", symbol + ": trend " + f["Trend"].get<std::string>() + " for " + std::to_string(f["Trend_Age_Bars"].get<long long>()) +
                  " bars, technical action " + f["Action"].get<std::string>());
  Prepared p = prepare_options(d, s, price);
  const Raw &c = p.contracts;
  J options = d.options_error.empty() ? analyze_options(c, f["Close"].get<double>(), p.expirations, d.today, s, p.atm) : J{{"Options_Bias", "Unavailable"}};
  int news = 0;
  for(auto &r : d.catalysts.rows)
    if(py_str(jget(r, "Type")) == "News") news++;
  J confirm = confirm_with_options(f, options);
  auto gb = analyze_gamma(c, b, f["Trend"].get<std::string>(), f["Close"].get<double>(), s, d.today);
  J gamma = gb.first;
  ByStrike &by_strike = gb.second;
  J shortj = analyze_short_interest(d.info, b, a, f["Trend"].get<std::string>(), news, s.news_days);
  J decision = squeeze_adjust(f, confirm["Options_Action"].get<std::string>(), gamma, shortj);

  std::string name = ticker_dir_name(symbol);
  J row = J::object();
  row["Ticker"] = symbol;
  row["Report"] = name + "/" + name + ".html";
  row["Interval"] = s.interval;
  row["Generated"] = generated;
  merge_into(row, f);
  merge_into(row, confirm);
  merge_into(row, decision);
  merge_into(row, gamma);
  merge_into(row, shortj);
  merge_into(row, options);
  row["Short_Confirmation"] = short_confirmation(f["Trend"].get<std::string>(), shortj);
  const std::string &next = d.next_earnings;
  row["Next_Earnings"] = next.empty() ? "" : next.substr(0, 10);
  std::string end = py_str(f["Expected_End"]);
  row["Earnings_In_Window"] = !next.empty() && !end.empty() && next <= end + " 00:00:00";
  row["Catalyst_Count"] = static_cast<long long>(d.catalysts.rows.size());
  row["Latest_Catalyst"] = d.catalysts.rows.empty() ? "" : py_str(jget(d.catalysts.rows.back(), "Detail"));
  merge_into(row, bullish_score(row));
  row = order_columns(row);

  fs::path dir = ticker_dir(root, symbol);
  std::error_code ec;
  fs::create_directories(dir, ec);
  auto put = [&](const Frame &fr, const fs::path &path) {
    if(write_csv(fr, path)) rep.files.push_back(path.string());
    else rep.error = "cannot write " + path.string();
  };
  put(bars_frame(b, a), ticker_file(root, symbol, "bars", stamp, "csv"));
  put(round_numbers(frame_of({row}), 4), ticker_file(root, symbol, "summary", stamp, "csv"));
  if(!c.empty()) put(round_numbers(contracts_frame(c), 6), ticker_file(root, symbol, "options", stamp, "csv"));
  if(!by_strike.empty()) {
    Frame g;
    g.cols = by_strike.cols;
    for(size_t i = 0; i < g.cols.size(); i++) {
      bool is_int = !by_strike.rows.empty() && (by_strike.rows[0][i].is_number_integer() || by_strike.rows[0][i].is_number_unsigned());
      g.kind.push_back(is_int ? Kind::INT : Kind::FLT);
    }
    for(auto &r : by_strike.rows) {
      J o = J::object();
      for(size_t i = 0; i < g.cols.size(); i++) o[g.cols[i]] = r[i];
      g.rows.push_back(o);
    }
    put(round_numbers(g, 4), ticker_file(root, symbol, "gamma_by_strike", stamp, "csv"));
  }
  put(d.catalysts, ticker_file(root, symbol, "catalysts", stamp, "csv"));

  // the charts and the report page (A218: the old OSA tam_run.h analyze_ticker, the C++ charts)
  std::string trend_png, gamma_png, gamma_public_png;
  if(s.charts) {
    try {
      chart::TrendInputs ti;
      ti.symbol = symbol;
      ti.generated = generated;
      ti.b = &b;
      ti.a = &a;
      ti.catalysts = &d.catalysts;
      ti.options = options;
      ti.interval = s.interval;
      ti.intraday = s.intraday();
      ti.plot_bars = s.plot_bars;
      ti.score_threshold = s.score_threshold;
      ti.adx_threshold = s.adx_threshold;
      ti.future_bars = std::max(fc.bars, 1);
      ti.next_earnings = next;
      J cf = f;
      std::string notes;
      for(const J *n : {&confirm["Options_Note"], &decision["Squeeze_Note"]})
        if(!py_str(*n).empty()) notes += (notes.empty() ? "" : "; ") + py_str(*n);
      cf["Action"] = decision["Final_Action"];
      cf["Reason"] = py_str(f["Reason"]) + (notes.empty() ? "" : "; " + notes);
      ti.f = cf;
      double pc = jget(options, "Put_Call_Volume_Ratio").is_number() ? jget(options, "Put_Call_Volume_Ratio").get<double>() : NAN;
      std::string title = std::isfinite(pc) ? "Options P/C volume " + fixed(pc, 2) + " -> " + py_str(jget(options, "Options_Bias")) + " (" +
                                                  py_str(confirm["Options_Confirmation"]) + ")"
                                            : "Options " + py_str(jget(options, "Options_Bias"));
      title += "  |  Gamma squeeze " + py_str(jget(gamma, "Gamma_Squeeze_Risk")) + "  |  Short squeeze " + py_str(jget(shortj, "Short_Squeeze_Risk")) +
               " (" + py_str(jget(shortj, "Short_Interest_Pattern")) + ")";
      if(!next.empty()) title += "  |  Earnings " + next.substr(0, 10);
      ti.title_extra = title;
      double cw = dget(gamma, "Call_Wall");
      std::vector<std::tuple<std::string, double, std::string>> extra = {{"Call wall", cw, chart::CALL_WALL},
                                                                         {"Put wall", dget(gamma, "Put_Wall"), chart::PUT_WALL},
                                                                         {"Squeeze T1", dget(decision, "Squeeze_Target_1"), chart::SQUEEZE},
                                                                         {"Squeeze T2", dget(decision, "Squeeze_Target_2"), chart::SQUEEZE}};
      for(auto &e : extra)
        if(!(std::get<0>(e).rfind("Squeeze", 0) == 0 && std::get<1>(e) == cw)) ti.levels_extra.push_back(e);
      fs::path tp = ticker_file(root, symbol, "trend", stamp, "png"), gp = ticker_file(root, symbol, "gamma", stamp, "png");
      if(chart::plot_trend_chart(ti, tp.string())) {
        trend_png = tp.filename().string();
        rep.files.push_back(tp.string());
        if(chart::plot_gamma_chart(symbol, by_strike, f["Close"].get<double>(), gamma, shortj, generated, py_str(f["As_Of"]), gp.string())) {
          gamma_png = gp.filename().string();
          rep.files.push_back(gp.string());
        }
        // A221: the derived-only chart for the public upload (the full one above stays local / private)
        fs::path gpp = ticker_file(root, symbol, "gamma_public", stamp, "png");
        if(chart::plot_gamma_public_chart(symbol, by_strike, f["Close"].get<double>(), gamma, shortj, generated, py_str(f["As_Of"]), gpp.string())) {
          gamma_public_png = gpp.filename().string();
          rep.files.push_back(gpp.string());
        }
      } else log("ERROR", "chart failed");
    } catch(const std::exception &e) {
      log("ERROR", std::string("chart failed: ") + e.what());
    }
  }
  std::vector<Reading> readings = latest_readings(b, a);
  std::string frag = render_ticker_page(row, readings, d.catalysts, trend_png, gamma_png);
  // A221: the public copy (<SYM>_public.inc.html): no vendor raw number, the derived-only gamma chart
  std::string pub = render_ticker_page(row, readings, public_catalysts(d.catalysts), trend_png, gamma_public_png, true);
  std::string page = standalone_page(ticker_title(row), frag, std::string("../css/") + css_file_name(), ticker_description(row));
  for(auto &pp : std::vector<std::pair<fs::path, const std::string *>>{{dir / (name + ".inc.html"), &frag},
                                                                       {dir / (name + "_public.inc.html"), &pub},
                                                                       {ticker_file(root, symbol, "report", stamp, "html"), &page},
                                                                       {latest_page(root, symbol), &page}}) {
    if(write_page(pp.first, *pp.second, log)) rep.files.push_back(pp.first.string());
    else rep.error = "cannot write " + pp.first.string();
  }
  prune_runs(dir, s.keep_runs);
  rep.row = row;
  return rep;
}

bool write_stylesheet(const fs::path &root) { return write_file(root / "all_stocks" / "css" / css_file_name(), stylesheet_text()); }

const std::vector<std::string> &summary_vendor_columns() {
  static const std::vector<std::string> c = {"Shares_Short",      "Shares_Short_Prior_Month", "Short_Percent_Of_Float", "Days_To_Cover",
                                             "Float_Shares",      "Short_Interest_Date",      "Call_Open_Interest",     "Put_Open_Interest",
                                             "Put_Call_OI_Ratio"};
  return c;
}

Frame summary_public_frame(const Frame &in) {
  const auto &vendor = summary_vendor_columns();
  Frame f;
  for(size_t i = 0; i < in.cols.size(); i++)
    if(std::find(vendor.begin(), vendor.end(), in.cols[i]) == vendor.end()) {
      f.cols.push_back(in.cols[i]);
      f.kind.push_back(in.kind[i]);
    }
  static const std::regex calendar("^(next earnings|earnings|ex-dividend)\\b", std::regex::icase);
  for(const auto &r : in.rows) {
    J o = J::object();
    for(const auto &c : f.cols) {
      J v = jget(r, c.c_str());
      if((c == "Gamma_Checks_Passed" || c == "Short_Checks_Passed") && v.is_string()) {
        std::string t = v.get<std::string>(), kept;
        for(size_t a = 0; a <= t.size();) {
          size_t e = t.find("; ", a);
          std::string part = t.substr(a, e == std::string::npos ? std::string::npos : e - a);
          if(!part.empty() && !public_vendor_check(part)) kept += (kept.empty() ? "" : "; ") + part;
          if(e == std::string::npos) break;
          a = e + 2;
        }
        v = kept;
      } else if(c == "Latest_Catalyst" && v.is_string() && !std::regex_search(v.get<std::string>(), calendar)) {
        v = std::string();
      }
      o[c] = v;
    }
    f.rows.push_back(o);
  }
  return f;
}

std::vector<std::string> write_summary(const fs::path &root, const std::vector<J> &rows, const std::string &stamp, const std::string &generated,
                                       int keep_runs, bool replace, const LogFn &log) {
  std::vector<std::string> files;
  fs::path dir = root / "all_stocks" / "summary_reports";
  std::error_code ec;
  fs::create_directories(dir, ec);
  // the run's CSV: sort_values('Bullish_Score', ascending=False), NaN last (equal scores keep their order)
  std::vector<J> sorted = rows;
  auto score = [](const J &r) -> std::optional<double> {
    const J &v = jget(r, "Bullish_Score");
    if(isnum(v) && !std::isnan(v.get<double>())) return v.get<double>();
    return std::nullopt;
  };
  std::stable_sort(sorted.begin(), sorted.end(), [&](const J &x, const J &y) {
    auto a = score(x), b = score(y);
    if(!a || !b) return a.has_value() && !b.has_value();
    return *a > *b;
  });
  fs::path run = dir / ("all_stocks_summary_" + stamp + ".csv");
  if(write_csv(round_numbers(frame_of(sorted), 4), run)) files.push_back(run.string());
  Frame merged = merge_summary(root, rows, replace, [&](const std::string &m) { log("WARNING", m); });
  fs::path csv = dir / "all_stocks_summary.csv";
  if(write_csv(round_numbers(merged, 4), csv)) files.push_back(csv.string());
  // A224: the web host's copy, without the vendor's values as received
  fs::path pub = dir / "all_stocks_summary_public.csv";
  if(write_csv(summary_public_frame(round_numbers(merged, 4)), pub)) files.push_back(pub.string());
  // the page (A218): render_table_page of the merged rows, unrounded, as the old OSA renders them
  std::string frag = render_table_page(merged, generated, summary_title(), crumbs({{"All stocks", ""}}));
  fs::path inc = dir / "all_stocks_summary.inc.html", html = dir / "all_stocks_summary.html";
  if(write_page(inc, frag, log)) files.push_back(inc.string());
  if(write_page(html, standalone_page(summary_title(), frag, std::string("../css/") + css_file_name(), summary_description()), log))
    files.push_back(html.string());
  prune_runs(dir, keep_runs);
  return files;
}

// ---- A234: OSA's own implied volatility (Black-Scholes, European, q = 0)
static double norm_cdf(double x) { return 0.5 * std::erfc(-x / std::sqrt(2.0)); }

double bs_price(double spot, double strike, double years, double iv, double rate, bool call) {
  if(!(spot > 0) || !(strike > 0) || !(years > 0) || !(iv > 0) || !std::isfinite(rate)) return NAN;
  double sq = iv * std::sqrt(years), d1 = (std::log(spot / strike) + (rate + iv * iv / 2) * years) / sq, d2 = d1 - sq;
  double disc = strike * std::exp(-rate * years);
  return call ? spot * norm_cdf(d1) - disc * norm_cdf(d2) : disc * norm_cdf(-d2) - spot * norm_cdf(-d1);
}

double implied_vol(double price, double spot, double strike, double years, double rate, bool call) {
  if(!(price > 0) || !std::isfinite(price)) return NAN;
  double lo = kIvMin, hi = kIvMax, plo = bs_price(spot, strike, years, lo, rate, call), phi = bs_price(spot, strike, years, hi, rate, call);
  if(!std::isfinite(plo) || !std::isfinite(phi) || price < plo || price > phi) return NAN;
  for(int i = 0; i < 200 && hi - lo > 1e-10; i++) {
    double mid = (lo + hi) / 2;
    (bs_price(spot, strike, years, mid, rate, call) < price ? lo : hi) = mid;
  }
  return (lo + hi) / 2;
}

double option_years(const std::string &today, const std::string &expiration) {
  double days = std::max<double>(static_cast<double>(day_num(expiration) - day_num(today)), 0.0);
  return std::max(days / 365, 1.0 / 365);
}

}  // namespace osa::tamr
