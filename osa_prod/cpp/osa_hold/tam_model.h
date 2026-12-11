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

// tam_model.h: the OSA TAM swing trade model in C++ (osa_public python/osa_tam/osa_tam/swing.py; the Python stays
// the development version and the reference): the daily bar analysis (score, rating, reasons), the plan levels and the
// sell warnings, on the shared plan engine (hold_*.h). Indicators: osa_core_eval/osa_core_lib.h (the SIP's
// calculate_indicators port) with the 50 / 200 day averages from pandas' own rolling mean.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_HOLD_TAM_MODEL_H
#define OSA_HOLD_TAM_MODEL_H

#include "osa_core_lib.h"
#include "hold_model.h"
#include "hold_universe.h"
#include "hold_params.h"

namespace hold {

// pandas Series.rolling(w).mean() (min_periods = w): roll_mean's running sum with its Kahan compensation
inline std::vector<double> roll_mean(const std::vector<double> &x, size_t w) {
  size_t n = x.size();
  std::vector<double> out(n, NAN);
  double sum = 0, comp_add = 0, comp_rem = 0, prev = NAN;
  long nobs = 0, neg = 0, same = 0;
  auto add = [&](double v) {
    if(v != v) return;
    nobs++;
    double y = v - comp_add, t = sum + y;
    comp_add = t - sum - y; sum = t;
    if(std::signbit(v)) neg++;
    if(v == prev) same++; else same = 1;
    prev = v;
  };
  auto rem = [&](double v) {
    if(v != v) return;
    nobs--;
    double y = -v - comp_rem, t = sum + y;
    comp_rem = t - sum - y; sum = t;
    if(std::signbit(v)) neg--;
  };
  for(size_t i = 0; i < n; i++) {
    size_t s = i + 1 >= w ? i + 1 - w : 0;
    if(i == 0) {
      prev = x[0]; same = 0; sum = comp_add = comp_rem = 0; neg = nobs = 0;
      add(x[i]);
    } else {
      size_t ps = i >= w ? i - w : 0;                  // the previous window's start
      size_t prev_s = i - 1 + 1 >= w ? i - w : 0;
      (void)ps;
      for(size_t j = prev_s; j < s; j++) rem(x[j]);
      add(x[i]);
    }
    if(nobs >= (long)w && nobs > 0) {
      double r = sum / (double)nobs;
      if(same >= nobs) r = prev;
      else if(neg == 0 && r < 0) r = 0;
      else if(neg == nobs && r > 0) r = 0;
      out[i] = r;
    }
  }
  return out;
}

// numpy / pandas Series.mean (skipna) of a slice
inline double np_mean(const std::vector<double> &v) { return osacore::mean_pairwise_skipna(v); }
inline std::vector<double> slice(const std::vector<double> &v, long a, long b) {     // v[a:b] with Python's negative indices
  long n = (long)v.size();
  auto fix = [&](long i) { if(i < 0) i += n; return std::max(0L, std::min(n, i)); };
  long s = fix(a), e = fix(b);
  return e > s ? std::vector<double>(v.begin() + s, v.begin() + e) : std::vector<double>();
}
inline double smax(const std::vector<double> &v) {          // Series.max (skipna): NaN when empty
  double m = NAN; for(double x : v) if(x == x && (m != m || x > m)) m = x; return m;
}

// a Python number: its value and whether it is an int (round(int, 1) stays an int; JSON keeps the difference)
struct PyNum { double v; bool is_int; };
inline PyNum pn_int(double v) { return {v, true}; }
inline PyNum pn_f(double v) { return {v, false}; }
// _clamp(x, lo, hi) = max(lo, min(hi, x)) with int lo / hi
inline PyNum clamp01(double x) {
  if(!(x < 1)) return pn_int(1);            // min(1, x): 1 when x >= 1 (the first of equals)
  if(!(x > 0)) return pn_int(0);            // max(0, x): 0 unless x > 0
  return pn_f(x);
}
// CPython 3.12 sum(): ints exact while every item is an int; then floats with Neumaier, later ints added plainly
inline PyNum py_sum_nums(const std::vector<PyNum> &v) {
  long long i = 0;
  size_t k = 0;
  for(; k < v.size() && v[k].is_int; k++) i += (long long)v[k].v;
  if(k == v.size()) return pn_int((double)i);
  double f = (double)i, c = 0;
  for(; k < v.size(); k++) {
    double x = v[k].v;
    if(v[k].is_int) { f += x; continue; }
    double t = f + x;
    if(std::fabs(f) >= std::fabs(x)) c += (f - t) + x; else c += (x - t) + f;
    f = t;
  }
  if(c != 0.0 && std::isfinite(c)) f += c;
  return pn_f(f);
}
inline J pyjson(const PyNum &n) { return n.is_int ? J((long long)n.v) : J(n.v); }
inline PyNum pn_round1(const PyNum &n) { return n.is_int ? n : pn_f(osacore::py_round(n.v, 1)); }

struct TamSettings {
  int pool = 150; std::string pool_source = "auto";
  double min_price = 10.0, min_market_cap = 2e9, min_dollar_volume = 20e6;
  int history_days = 600, min_bars = 220, top = 10;
  double min_score = 55.0;
  int buy_days = 3, pullback_days = 7, max_hold_days = 126;
  double max_stop_pct = 0.25;
  int earnings_days = 5, cooldown_days = 3, keep_runs = 60;
};

// the TAM core's parameters and their built-in values (swing.py TamSettings and the rule numbers of analyze / levels /
// warnings); hold_params.h reads a core's params.json over them
inline J tam_param_defaults() {
  return J::parse(R"JSON({
    "pool": 150, "min_price": 10.0, "min_market_cap": 2e9, "min_dollar_volume": 20e6, "history_days": 600, "min_bars": 220,
    "top": 10, "min_score": 55.0, "buy_days": 3, "pullback_days": 7, "max_hold_days": 126, "max_stop_pct": 0.25,
    "earnings_days": 5, "cooldown_days": 3, "keep_runs": 60,
    "hot_rsi": 80, "hot_ext_atr": 3.5, "buy_max_ext_atr": 1.0,
    "entry_max_ext_atr": 0.75, "entry_low_ema_atr": 0.5, "entry_low_atr": 1.25, "entry_low_fallback_atr": 0.75,
    "add1_atr": 1.75, "add2_atr": 3.0, "add_gap_atr": 1.0, "stop_under_add2_atr": 1.0,
    "sell1_atr": 2.0, "sell2_atr": 4.0, "sell3_atr": 7.0, "sell1_part": 0.3333333333333333, "sell2_part": 0.5,
    "speed_min": 0.15, "speed_max": 0.6, "entry_weight": 0.5, "add_weight": 0.25,
    "warn_rsi_hot": 80, "warn_blowoff_ext_atr": 4.0})JSON");
}

struct TamFrame {                      // indicators(daily)
  DailyBars b;
  osacore::Ind ind;
  std::vector<double> ema21, dv, sma50, sma200;
};
inline TamFrame tam_indicators(const DailyBars &d) {
  TamFrame f;
  f.b = d;
  osacore::Bars ob;
  for(size_t i = 0; i < d.size(); i++) ob.push(day_iso(d.day[i]), d.o[i], d.h[i], d.l[i], d.c[i], d.v[i]);
  f.ind = osacore::indicators(ob);
  f.sma50 = roll_mean(d.c, 50);
  f.sma200 = roll_mean(d.c, 200);
  f.ema21 = osacore::ewm_span(d.c, 21);
  f.dv.resize(d.size());
  for(size_t i = 0; i < d.size(); i++) f.dv[i] = d.c[i] * d.v[i];
  return f;
}

inline double ret_n(const std::vector<double> &c, size_t days) {
  if(c.size() <= days) return NAN;
  return c[c.size() - 1] / c[c.size() - 1 - days] - 1;
}

class TamModel : public Model {
public:
  TamSettings s;
  Params prm = Params::load(tam_param_defaults(), "");
  double P(const char *k) const { return prm.get(k); }
  // a core's params over the built-in values: the settings fields first (the command line's options go over them)
  void use_params(const Params &p) {
    prm = p;
    s.pool = p.geti("pool"); s.min_price = p.get("min_price"); s.min_market_cap = p.get("min_market_cap");
    s.min_dollar_volume = p.get("min_dollar_volume"); s.history_days = p.geti("history_days"); s.min_bars = p.geti("min_bars");
    s.top = p.geti("top"); s.min_score = p.get("min_score"); s.buy_days = p.geti("buy_days"); s.pullback_days = p.geti("pullback_days");
    s.max_hold_days = p.geti("max_hold_days"); s.max_stop_pct = p.get("max_stop_pct"); s.earnings_days = p.geti("earnings_days");
    s.cooldown_days = p.geti("cooldown_days"); s.keep_runs = p.geti("keep_runs");
    history_days = s.history_days; min_bars = s.min_bars; top = s.top; keep_runs = s.keep_runs;
  }
  explicit TamModel(const TamSettings &st = TamSettings()) : s(st) {
    key = "tam"; product = "OSA TAM"; product_long = "Open Stock Analysis Technical Analysis Model"; title = "Swing trades"; noun = "swing trades";
    card_label = "swing";
    description = "OSA TAM: the best 10 stock swing trades to buy and hold for days, weeks or months, each with an entry, average-down levels, "
                  "sell points with dates and sell warnings.";
    score_help = "TAM swing score 0-100: trend 30, momentum against SPY 25, setup (pullback or breakout) 25, room to the 52 week high 20.";
    watchlist_text = "Swing trade plans (days to months) for every stock of the list: an entry with a buy-by time, average-down levels, "
                     "sell points with dates, a stop and the sell warnings.";
    plan_ratings = {"BUY", "PULLBACK"};
    weekly_stop = false;
    table_columns = {{"Product", "Ticker", "ticker"}, {"Score", "Score", "score"}, {"Rating", "Rating", "badge"}, {"Price", "Price", "price"},
                     {"Change_30d", "30d", "spct"}, {"RS_30", "30d vs SPY", "spct"}, {"RSI_14", "RSI", "dec1"}, {"ADX_14", "ADX", "dec1"},
                     {"ATR_Pct", "ATR / day", "pct"}, {"Ext_ATR", "ATRs over EMA 21", "dec1"}, {"Dollar_Volume", "$ volume", "big"}};
    history_days = s.history_days; min_bars = s.min_bars; top = s.top; keep_runs = s.keep_runs;
  }

  // the market (SPY on daily closes) and the next earnings dates of the detailed TAM summary
  J context(const DailyFn &daily) override {
    J ctx = J::object();
    try {
      auto dp = daily("SPY", history_days);
      TamFrame f = tam_indicators(dp.first);
      size_t L = f.b.size() - 1;
      J spy = J::object();
      spy["close"] = f.b.c[L]; spy["sma50"] = f.sma50[L]; spy["sma200"] = f.sma200[L]; spy["ret30"] = ret_n(f.b.c, 30); spy["ret90"] = ret_n(f.b.c, 90);
      spy["price"] = dp.second; spy["time"] = iso(close_at(f.b.day[L]));
      ctx["spy"] = spy;
    } catch(const DataError &e) {
      ctx["spy"] = nullptr;
      ctx["spy_error"] = e.what();
    }
    // next_earnings: all_stocks/summary_reports/all_stocks_summary.csv Ticker / Next_Earnings
    J earn = J::object();
    std::string text;
    if(read_file((root / "all_stocks" / "summary_reports" / "all_stocks_summary.csv").string(), text)) {
      auto rows = csv_rows(text);
      if(!rows.empty()) {
        long ti = -1, ei = -1;
        for(size_t c = 0; c < rows[0].size(); c++) { if(rows[0][c] == "Ticker") ti = (long)c; if(rows[0][c] == "Next_Earnings") ei = (long)c; }
        if(ti >= 0 && ei >= 0)
          for(size_t r = 1; r < rows.size(); r++) {
            std::string t = (size_t)ti < rows[r].size() ? rows[r][ti] : "", d = (size_t)ei < rows[r].size() ? rows[r][ei] : "";
            if(t.empty()) t = "nan";
            auto ts = parse(d);
            if(!ts || d.empty()) continue;
            earn[t] = day_iso(et_day(*ts));
          }
      }
    }
    ctx["earnings"] = earn;
    return ctx;
  }

  std::vector<std::pair<std::string, J>> universe(J &ctx) override {
    PoolSettings ps;
    ps.pool = s.pool; ps.rank_by = "dollar_volume"; ps.min_price = s.min_price; ps.min_market_cap = s.min_market_cap;
    ps.min_dollar_volume = s.min_dollar_volume; ps.source = s.pool_source;
    auto pool = stock_pool(root.empty() ? fs::path(".") : root, ps, seed_file, pool_log);
    ctx["pool_source"] = pool.second;
    std::vector<std::pair<std::string, J>> out;
    for(auto &r : pool.first) {
      J snap = J::object();
      snap["Pool_Rank"] = (long long)r.rank;
      snap["Dollar_Volume"] = r.dollar_volume == r.dollar_volume ? J(r.dollar_volume) : J(NAN);
      snap["Market_Cap"] = r.market_cap == r.market_cap ? J(r.market_cap) : J(NAN);
      snap["Name"] = r.company; snap["Sector"] = r.sector;
      out.push_back({r.ticker, snap});
    }
    return out;
  }
  fs::path seed_file;
  std::function<void(const std::string &, const std::string &)> pool_log = [](const std::string &, const std::string &) {};

  J analyze(const std::string &ticker, const DailyBars &daily, double price, const J &snap, const J &ctx, Ts now) override {
    (void)now;
    TamFrame f = tam_indicators(daily);
    size_t n = f.b.size(), L = n - 1, PV = n - 2;
    const auto &c = f.b.c;
    double close = c[L], atr = f.ind.atr[L];
    if(!atr || atr != atr) throw DataError("no ATR yet");
    double ema21 = f.ema21[L], sma50 = f.sma50[L], sma200 = f.sma200[L];
    if(sma200 != sma200) throw DataError("no 200 day average yet");
    const J &spy = jget(ctx, "spy");
    bool spy_ok = spy.is_object() && !spy.empty();
    double r30 = ret_n(c, 30), r90 = ret_n(c, 90);
    double rs30 = spy_ok && r30 == r30 ? (1 + r30) / (1 + spy["ret30"].get<double>()) - 1 : NAN;
    double rs90 = spy_ok && r90 == r90 ? (1 + r90) / (1 + spy["ret90"].get<double>()) - 1 : NAN;
    double sma50_slope = n > 21 ? f.sma50[L] / f.sma50[n - 21] - 1 : NAN;
    double sma200_slope = n > 231 ? f.sma200[L] / f.sma200[n - 31] - 1 : NAN;
    double ext = (close - ema21) / atr;
    double high55 = n > 60 ? smax(slice(f.b.h, -60, -5)) : NAN;
    double high52w = smax(slice(f.b.h, -253, -1));
    bool breakout = false;
    if(high55 == high55) for(double x : slice(c, -5, (long)n)) if(x > high55) breakout = true;
    double vol_trend = n >= 60 ? np_mean(slice(f.dv, -20, (long)n)) / np_mean(slice(f.dv, -60, (long)n)) : NAN;
    double atr_ratio = atr / np_mean(slice(f.ind.atr, -50, (long)n));
    double slope_atr = n > 11 ? (f.ema21[L] - f.ema21[n - 11]) / 10 / atr : 0.0;
    bool trend_up = close > sma50 && close > sma200 && sma50_slope > 0;

    double adx = f.ind.adx[L], rsi = f.ind.rsi[L];
    long trend = (close > sma50 && sma50 > sma200 ? 10 : close > sma200 ? 5 : 0) + (sma50_slope > 0 ? 5 : 0) +
                 (adx >= 20 && f.ind.plus_di[L] > f.ind.minus_di[L] ? 5 : 0) + (close > ema21 ? 5 : 0) + (sma200_slope > 0 ? 5 : 0);
    PyNum a = rs30 == rs30 ? [&] { PyNum k = clamp01((rs30 + 0.03) / 0.15); return k.is_int ? pn_int(10 * k.v) : pn_f(10 * k.v); }() : pn_int(5);
    PyNum b = rs90 == rs90 ? [&] { PyNum k = clamp01((rs90 + 0.05) / 0.25); return k.is_int ? pn_int(5 * k.v) : pn_f(5 * k.v); }() : pn_f(2.5);
    long cc = f.ind.macd[L] > f.ind.macd_signal[L] ? 5 : 0;
    long dd = (50 <= rsi && rsi <= 70) ? 5 : ((45 <= rsi && rsi < 50) || (70 < rsi && rsi <= 75)) ? 3 : 0;
    // ((a + b) + c) + d, left to right as Python adds them
    auto add2 = [](PyNum x, PyNum y) -> PyNum { return (x.is_int && y.is_int) ? pn_int(x.v + y.v) : pn_f(x.v + y.v); };
    PyNum momentum = add2(add2(add2(a, b), pn_int((double)cc)), pn_int((double)dd));
    long pullback = trend_up && -0.5 <= ext && ext <= 1.0 ? 15 : trend_up && 1.0 < ext && ext <= 2.0 ? 8 : 0;
    long brk = breakout && vol_trend >= 1.2 ? 15 : 0;
    long setup = std::max(pullback, brk) + (vol_trend >= 1.2 ? 5 : vol_trend >= 1.0 ? 3 : 0) + (atr_ratio <= 0.9 ? 5 : 0);
    double room = (high52w - close) / atr;
    long roomp = close >= high52w || room >= 6 ? 20 : room >= 4 ? 14 : room >= 2 ? 8 : 3;
    PyNum score = pn_round1(py_sum_nums({pn_int((double)trend), momentum, pn_int((double)setup), pn_int((double)roomp)}));

    bool hot = rsi >= P("hot_rsi") || ext >= P("hot_ext_atr");
    std::string rating, no_plan;
    char buf[256];
    if(!trend_up) {
      rating = "AVOID";
      std::vector<std::string> bad;
      if(close <= sma50) bad.push_back("close under the 50 day average");
      if(close <= sma200) bad.push_back("close under the 200 day average");
      if(!(sma50_slope > 0)) bad.push_back("50 day average falling");
      no_plan = "No uptrend: ";
      for(size_t i = 0; i < bad.size(); i++) no_plan += (i ? ", " : "") + bad[i];
    } else if(hot) {
      rating = "WATCH";
      snprintf(buf, sizeof buf, "Overheated (RSI %.0f, %.1f ATR over the 21 day EMA): wait for a reset", rsi, ext);
      no_plan = buf;
    } else if(score.v < s.min_score) {
      rating = "WATCH";
      snprintf(buf, sizeof buf, "Uptrend, but the score %.0f is under %.0f", score.v, s.min_score);
      no_plan = buf;
    } else {
      rating = (price - ema21) / atr <= P("buy_max_ext_atr") ? "BUY" : "PULLBACK";
    }
    std::vector<std::string> reasons;
    if(close > sma50 && sma50 > sma200) reasons.push_back("above the 50 and 200 day averages");
    if(rs30 == rs30) reasons.push_back("30d " + pctf(rs30, 0, true) + " vs SPY");
    if(breakout) reasons.push_back("broke the 55 day high");
    if(pullback == 15) reasons.push_back("pulled back to the 21 day EMA");
    if(vol_trend >= 1.2) reasons.push_back("volume up " + pctf(vol_trend - 1, 0));
    if(close < high52w) { snprintf(buf, sizeof buf, "%.1f ATR to the 52 week high", room); reasons.push_back(buf); }
    else reasons.push_back("at a 52 week high");
    std::string reasons_s;
    for(size_t i = 0; i < reasons.size(); i++) reasons_s += (i ? "; " : "") + reasons[i];

    J macd_cross;
    for(int back = 1; back < 4; back++) {
      size_t ia = n - back, ib = n - back - 1;
      if(f.ind.macd[ia] < f.ind.macd_signal[ia] && f.ind.macd[ib] >= f.ind.macd_signal[ib]) { macd_cross = back; break; }
    }
    J earnings = jget(jget(ctx, "earnings"), ticker.c_str());
    auto nan_j = [](double v) { return J(v); };
    J row = J::object();
    row["Product"] = ticker; row["Name"] = truthy(jget(snap, "Name")) ? snap["Name"] : J("");
    row["Score"] = pyjson(score); row["Rating"] = rating; row["No_Plan"] = no_plan; row["Reasons"] = reasons_s;
    row["Price"] = price; row["Close"] = close; row["Change_30d"] = nan_j(r30); row["Change_90d"] = nan_j(r90); row["RS_30"] = nan_j(rs30);
    row["RS_90"] = nan_j(rs90); row["RSI_14"] = rsi; row["ADX_14"] = adx; row["ATR"] = atr; row["ATR_Pct"] = atr / close; row["EMA_21"] = ema21;
    row["SMA_50"] = sma50; row["SMA_200"] = sma200; row["Ext_ATR"] = ext; row["High_55"] = nan_j(high55); row["High_52W"] = high52w;
    row["Breakout"] = breakout; row["Volume_Trend"] = nan_j(vol_trend); row["ATR_Ratio"] = atr_ratio; row["Trend_Speed"] = slope_atr;
    row["Pool_Rank"] = jget(snap, "Pool_Rank");
    {
      const J &d = jget(snap, "Dollar_Volume");
      row["Dollar_Volume"] = truthy(d) ? d : J(np_mean(slice(f.dv, -20, (long)n)));
    }
    row["Sector"] = truthy(jget(snap, "Sector")) ? snap["Sector"] : J("");
    row["Next_Earnings"] = truthy(earnings) ? earnings : J("");
    row["Trend_Points"] = trend; row["Momentum_Points"] = pyjson(pn_round1(momentum)); row["Setup_Points"] = setup; row["Room_Points"] = roomp;
    row["Bars"] = (long long)n;
    J last = J::object();
    last["time"] = iso(close_at(f.b.day[L])); last["close"] = close; last["prev_close"] = c[PV]; last["ema21"] = ema21; last["prev_ema21"] = f.ema21[PV];
    last["sma50"] = sma50; last["sma200"] = sma200; last["rsi"] = rsi; last["rsi_max10"] = smax(slice(f.ind.rsi, -10, (long)n)); last["ext"] = ext;
    last["macd_cross"] = macd_cross; last["sar"] = f.ind.sar_trend[L]; last["prev_sar"] = f.ind.sar_trend[PV];
    row["_last"] = last;
    return row;
  }

  Levels levels(const J &row, Ts now) override {
    double price = row["Price"].get<double>(), atr = row["ATR"].get<double>(), ema = row["EMA_21"].get<double>();
    double entry = (price - ema) / atr <= P("entry_max_ext_atr") ? price : ema + P("entry_max_ext_atr") * atr;
    double a = std::min(atr, s.max_stop_pct * entry / 4.0);
    double low = std::max(ema - P("entry_low_ema_atr") * a, entry - P("entry_low_atr") * a);
    if(low >= entry) low = entry - P("entry_low_fallback_atr") * a;
    double add1 = entry - P("add1_atr") * a, sma50 = row["SMA_50"].get<double>();
    if(entry - 2.5 * a <= sma50 && sma50 <= entry - 1.25 * a) add1 = sma50;
    double add2 = std::min(add1 - P("add_gap_atr") * a, entry - P("add2_atr") * a);
    double stop = add2 - P("stop_under_add2_atr") * a;
    double t1 = entry + P("sell1_atr") * a, h55 = row["High_55"].get<double>(), h52 = row["High_52W"].get<double>();
    if(entry + 1.5 * a <= h55 && h55 <= entry + 3 * a) t1 = h55 * 0.995;
    double t2 = entry + P("sell2_atr") * a;
    if(entry + 3.5 * a <= h52 && h52 <= entry + 6 * a) t2 = h52 * 0.995;
    double t3 = entry + P("sell3_atr") * a;
    auto clampd = [](double x, double lo, double hi) { return std::max(lo, std::min(hi, x)); };
    const J &ts = jget(row, "Trend_Speed");
    double speed = clampd(truthy(ts) ? ts.get<double>() : 0.0, P("speed_min"), P("speed_max"));
    int d1 = (int)clampd(std::ceil((t1 - entry) / a / speed), 3, 35);
    int d2 = (int)clampd(std::ceil((t2 - entry) / a / speed), d1 + 2, 70);
    int d3 = (int)clampd(std::ceil((t3 - entry) / a / speed), d2 + 3, 110);
    int time_stop = (int)clampd(2 * d1, 10, 45);
    int buy_days = sv(row, "Rating") == "BUY" ? s.buy_days : s.pullback_days;
    Levels lv;
    lv.entry_low = low; lv.entry_high = entry; lv.entry_by = next_close(now, buy_days); lv.entry_weight = P("entry_weight");
    lv.adds = {{"Average down 1", add1, P("add_weight")}, {"Average down 2", add2, P("add_weight")}};
    lv.stop = stop; lv.stop_rule = "low"; lv.stop_text = "a trade at or under it sells everything";
    lv.targets = {{"Sell 1", t1, P("sell1_part"), next_close(now, d1)}, {"Sell 2", t2, P("sell2_part"), next_close(now, d2)}, {"Sell 3", t3, 1.0, next_close(now, d3)}};
    lv.time_stop = next_close(now, time_stop);
    lv.time_stop_text = "sell everything if Sell 1 has not been reached by then";
    lv.max_hold = next_close(now, std::min(d3 + 20, s.max_hold_days));
    lv.breakeven_after = 1;
    if(truthy(jget(row, "Next_Earnings")))
      lv.notes.push_back("Next earnings " + py_str(row["Next_Earnings"]) + ": an earnings gap can open past the stop.");
    lv.cooldown_days = s.cooldown_days;
    return lv;
  }

  std::vector<Warning> warnings(const J &row, const J *plan, const J &ctx, Ts now) override {
    const J &x = row["_last"];
    Ts t = *parse(x["time"].get<std::string>());
    double c = x["close"].get<double>();
    bool sold_one = plan && any_hit(*plan);
    std::vector<Warning> out;
    auto add = [&](const std::string &code, const std::string &level, const std::string &text, std::optional<Ts> w = std::nullopt) {
      out.push_back({code, level, text, w ? *w : t, c});
    };
    double sma50 = x["sma50"].get<double>(), sma200 = x["sma200"].get<double>(), rsi = x["rsi"].get<double>(), ext = x["ext"].get<double>();
    char buf[256];
    if(c < sma50) { snprintf(buf, sizeof buf, "Daily close %.2f under the 50 day average %.2f: the swing trend is broken", c, sma50); add("below_sma50", "SELL", buf); }
    if(sma50 < sma200) add("death_cross", "SELL", "50 day average under the 200 day average (death cross)");
    if(c < x["ema21"].get<double>() && x["prev_close"].get<double>() < x["prev_ema21"].get<double>()) {
      if(sold_one) add("below_ema21", "SELL", "Two daily closes under the 21 day EMA after Sell 1: sell the rest");
      else add("below_ema21", "TRIM", "Two daily closes under the 21 day EMA: momentum is fading");
    }
    if(rsi >= P("warn_rsi_hot")) { snprintf(buf, sizeof buf, "RSI %.0f: overbought, take some profit", rsi); add("rsi_hot", "TRIM", buf); }
    if(ext >= P("warn_blowoff_ext_atr")) { snprintf(buf, sizeof buf, "%.1f ATR over the 21 day EMA: a blow-off move, take some profit", ext); add("blowoff", "TRIM", buf); }
    if(truthy(x["macd_cross"])) {
      bool hot = x["rsi_max10"].get<double>() >= 70;
      add("macd_down", hot ? "TRIM" : "WATCH", std::string("MACD crossed under its signal") + (hot ? " after RSI 70+" : ""));
    }
    if(x["sar"].get<double>() < 0) add("sar_down", "WATCH", "Parabolic SAR is above the price");
    const J &spy = jget(ctx, "spy");
    if(spy.is_object() && !spy.empty() && sv(row, "Product") != "SPY") {
      if(spy["close"].get<double>() < spy["sma200"].get<double>()) add("market_weak", "TRIM", "SPY closed under its 200 day average: market risk");
      else if(spy["close"].get<double>() < spy["sma50"].get<double>()) add("market_weak", "WATCH", "SPY closed under its 50 day average");
    }
    const J &e = jget(row, "Next_Earnings");
    int64_t day;
    if(truthy(e) && e.is_string() && parse_day(e.get<std::string>(), day)) {
      if(et_day(now) <= day && trading_days_between(now, from_wall(day, 0, 0)) <= s.earnings_days) {
        add("earnings", "WATCH", "Earnings on " + strf(from_wall(day, 12, 0), "%a %b %d") + ": a gap can jump the stop", now);
      }
    }
    return out;
  }

  std::vector<std::string> facts(const J &row) override {
    auto rsi = num(jget(row, "RSI_14"));
    auto pr = num(jget(row, "Pool_Rank"));
    return {"30d " + hpct(jget(row, "Change_30d"), 1, true), "vs SPY " + hpct(jget(row, "RS_30"), 1, true), "RSI " + fixed(rsi ? *rsi : 0.0, 0),
            "ATR " + hpct(jget(row, "ATR_Pct"), 1) + " a day", (pr && *pr) ? "pool rank " + std::to_string((long long)*pr) : "watch list stock"};
  }

  std::string market_html(const J &ctx) override {
    std::string parts;
    const J &spy = jget(ctx, "spy");
    if(spy.is_object() && !spy.empty()) {
      double cl = spy["close"].get<double>(), s50 = spy["sma50"].get<double>(), s200 = spy["sma200"].get<double>();
      std::string trend = cl > s50 && cl > s200 ? "above its 50 and 200 day averages" : cl < s200 ? "under its 200 day average" : "under its 50 day average";
      parts += "<span class=\"osa-session\">SPY " + esc(trend) + "</span>";
      parts += "<span class=\"osa-session\">SPY 30d " + hpct(spy["ret30"], 1, true) + "</span>";
    }
    return parts.empty() ? "" : "<div class=\"osa-stats\">" + parts + "</div>";
  }

  std::string intro_html() override {
    return "<p class=\"osa-sub\">The best 10 swing trades among the most traded US stocks: buy and hold for days, weeks, possibly months. Each stock has a "
           "<b>plan</b> that keeps its levels and dates until it closes: buy half of the full size in the <b>entry zone</b> by the buy-by time, <b>average "
           "down</b> a quarter at each lower level (only before Sell 1), <b>sell</b> a third at Sell 1, half the rest at Sell 2 and the rest at Sell 3, each "
           "with the date it is expected around, and sell everything at the <b>stop</b>, the <b>time stop</b> or a <b>SELL warning</b>. Plans are followed "
           "hour by hour through the session, so every buy, sell and warning shows the time it happened. Daily signals use the 16:00 ET close. The full size "
           "is what you would put into the trade in total. After Sell 1 the stop moves to break-even. Expected dates follow each stock's own trend speed, in "
           "trading days.</p>";
  }

  std::string notes_html() override {
    return "<p class=\"osa-note\">" + esc(score_help) + " Rating: BUY (in an uptrend and near the 21 day EMA: buy now), PULLBACK (in an uptrend but stretched: "
           "the entry waits at the EMA), WATCH (overheated or a low score), AVOID (no uptrend). Warnings: SELL sells what is left now, TRIM takes some profit, "
           "WATCH is a heads up. After a stop or a sell signal a stock sits out for " + std::to_string(s.cooldown_days) + " days. Not financial advice.</p>";
  }
};

}  // namespace hold

#endif
