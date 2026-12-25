// SPDX-License-Identifier: GPL-3.0-or-later
#include "hold_models.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <filesystem>

namespace osa::hdata {

namespace fs = std::filesystem;
static const double NaN = std::nan("");

// ---- parameters
const std::vector<ParamField> &tam_param_fields() {
  static const std::vector<ParamField> f = {
      {"pool", 150, 1, 2000, true},         {"min_price", 0.0, 0, 100000, false},   {"min_market_cap", 2e9, 0, 1e14, false},
      {"min_dollar_volume", 20e6, 0, 1e13, false}, {"history_days", 600, 250, 4000, true}, {"min_bars", 220, 210, 3000, true},
      {"top", 10, 1, 100, true},            {"min_score", 55.0, 0, 100, false},      {"buy_days", 3, 1, 60, true},
      {"pullback_days", 7, 1, 60, true},    {"max_hold_days", 126, 5, 2000, true},   {"max_stop_pct", 0.25, 0.01, 0.9, false},
      {"earnings_days", 5, 0, 60, true},    {"cooldown_days", 3, 0, 365, true},      {"keep_runs", 60, 1, 1000, true},
      {"hot_rsi", 80, 1, 100, false},       {"hot_ext_atr", 3.5, 0, 50, false},      {"buy_max_ext_atr", 1.0, -10, 50, false},
      {"entry_max_ext_atr", 0.75, -10, 50, false}, {"entry_low_ema_atr", 0.5, 0, 50, false}, {"entry_low_atr", 1.25, 0, 50, false},
      {"entry_low_fallback_atr", 0.75, 0, 50, false}, {"add1_atr", 1.75, 0, 50, false}, {"add2_atr", 3.0, 0, 50, false},
      {"add_gap_atr", 1.0, 0, 50, false},   {"stop_under_add2_atr", 1.0, 0, 50, false}, {"sell1_atr", 2.0, 0, 100, false},
      {"sell2_atr", 4.0, 0, 100, false},    {"sell3_atr", 7.0, 0, 100, false},       {"sell1_part", 0.3333333333333333, 0, 1, false},
      {"sell2_part", 0.5, 0, 1, false},     {"speed_min", 0.15, 0.001, 10, false},   {"speed_max", 0.6, 0.001, 10, false},
      {"entry_weight", 0.5, 0, 1, false},   {"add_weight", 0.25, 0, 1, false},       {"warn_rsi_hot", 80, 1, 100, false},
      {"warn_blowoff_ext_atr", 4.0, 0, 50, false}};
  return f;
}

const std::vector<ParamField> &fam_param_fields() {
  static const std::vector<ParamField> f = {
      {"pool", 120, 1, 2000, true},          {"min_price", 0.0, 0, 100000, false},    {"min_market_cap", 10e9, 0, 1e14, false},
      {"min_dollar_volume", 10e6, 0, 1e13, false}, {"history_days", 1900, 300, 8000, true}, {"min_bars", 300, 210, 6000, true},
      {"top", 10, 1, 100, true},             {"min_score", 60.0, 0, 100, false},      {"buy_days", 10, 1, 250, true},
      {"accumulate_days", 40, 1, 500, true}, {"max_hold_days", 1260, 100, 5000, true}, {"review_days", 63, 1, 1000, true},
      {"cooldown_days", 14, 0, 365, true},   {"keep_runs", 60, 1, 1000, true},        {"fund_max_age_hours", 72.0, 1, 10000, false},
      {"buy_zone_low", 0.93, 0.1, 1, false}, {"accumulate_entry_sma200", 1.1, 0.1, 5, false}, {"accumulate_low_sma200", 0.97, 0.1, 5, false},
      {"accumulate_low_entry", 0.95, 0.1, 1, false}, {"add1_entry", 0.88, 0.1, 1, false}, {"add2_add1", 0.88, 0.1, 1, false},
      {"add2_entry", 0.76, 0.1, 1, false},   {"stop_add2", 0.85, 0.1, 1, false},      {"sell1_min", 1.2, 1, 20, false},
      {"sell1_max", 1.6, 1, 20, false},      {"sell2_sell1", 1.3, 1, 20, false},      {"sell2_min", 1.8, 1, 20, false},
      {"sell3_sell2", 1.35, 1, 20, false},   {"sell3_min", 2.5, 1, 50, false},        {"pace_min", 0.08, 0.001, 5, false},
      {"pace_max", 0.4, 0.001, 5, false},    {"entry_weight", 0.5, 0, 1, false},      {"add_weight", 0.25, 0, 1, false},
      {"sell1_part", 0.25, 0, 1, false},     {"sell2_part", 0.3333333333333333, 0, 1, false}, {"sell3_part", 0.5, 0, 1, false},
      {"warn_stretched_trim", 1.45, 0, 20, false}, {"warn_stretched_sell", 1.8, 0, 20, false}, {"warn_weekly_rsi", 85, 1, 100, false},
      {"warn_fund_floor", 40, 0, 100, false}, {"warn_fund_drop_watch", 15, 0, 100, false}, {"warn_fund_drop_trim", 25, 0, 100, false}};
  return f;
}

double HoldParams::get(const char *k) const {
  auto it = values.find(k);
  if(it == values.end()) throw std::runtime_error(std::string("no parameter ") + k);
  return it->second;
}
int HoldParams::geti(const char *k) const { return static_cast<int>(std::llround(get(k))); }

HoldParams HoldParams::defaults(const std::vector<ParamField> &fields) {
  HoldParams p;
  for(const auto &f : fields) p.values[f.name] = f.dflt;
  return p;
}

bool HoldParams::load(const std::vector<ParamField> &fields, const std::string &path, HoldParams &out, std::string &why) {
  out = defaults(fields);
  std::string text;
  if(path.empty() || !read_file(path, text)) return true;
  J doc;
  try {
    doc = py_loads(text);
  } catch(const std::exception &e) {
    why = path + ": not JSON (" + e.what() + ")";
    return false;
  }
  if(doc.is_object() && doc.contains("params") && doc["params"].is_object()) doc = doc["params"];
  if(!doc.is_object()) {
    why = path + ": not a JSON object";
    return false;
  }
  for(auto it = doc.begin(); it != doc.end(); ++it) {
    if(!it.key().empty() && it.key()[0] == '_') continue;
    const ParamField *f = nullptr;
    for(const auto &x : fields)
      if(it.key() == x.name) f = &x;
    if(!f) {
      why = path + ": unknown parameter " + it.key();
      return false;
    }
    if(!it.value().is_number() || it.value().is_boolean() || !std::isfinite(it.value().get<double>())) {
      why = path + ": parameter " + it.key() + " is not a number";
      return false;
    }
    double v = it.value().get<double>();
    if(v < f->lo || v > f->hi) {
      why = path + ": parameter " + it.key() + " = " + py_repr(v) + " is out of its range " + py_repr(f->lo) + " to " + py_repr(f->hi);
      return false;
    }
    if(f->integer && v != std::floor(v)) {
      why = path + ": parameter " + it.key() + " must be a whole number";
      return false;
    }
    out.values[f->name] = v;
  }
  out.file = path;
  return true;
}

bool Model::rates_plan(const J &row) const {
  std::string r = sv(row, "Rating");
  return std::find(plan_ratings.begin(), plan_ratings.end(), r) != plan_ratings.end();
}

// ---- Python number semantics the scores keep (an int stays an int in the JSON)
namespace {
struct PyNum {
  double v;
  bool is_int;
};
PyNum pn_int(double v) { return {v, true}; }
PyNum pn_f(double v) { return {v, false}; }
PyNum clamp01(double x) {
  if(!(x < 1)) return pn_int(1);
  if(!(x > 0)) return pn_int(0);
  return pn_f(x);
}
// CPython sum(): ints exact while every item is an int; then floats with Neumaier, later ints added plainly
PyNum py_sum(const std::vector<PyNum> &v) {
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
PyNum round1(const PyNum &n) { return n.is_int ? n : pn_f(py_round(n.v, 1)); }
double ret_n(const Col &c, size_t days) {
  if(c.size() <= days) return NaN;
  return c[c.size() - 1] / c[c.size() - 1 - days] - 1;
}
double clampd(double x, double lo, double hi) { return std::max(lo, std::min(hi, x)); }
double fnum0(const J &v) {
  auto x = num(v);
  if(x) return *x;
  if(v.is_number_float()) return v.get<double>();
  return NaN;
}
std::string lower(std::string s) {
  for(auto &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}
std::string fmt(const char *f, double a) {
  char b[320];
  std::snprintf(b, sizeof b, f, a);
  return b;
}
std::string fmt2(const char *f, double a, double b2) {
  char b[320];
  std::snprintf(b, sizeof b, f, a, b2);
  return b;
}
std::string join(const std::vector<std::string> &v, const std::string &sep) {
  std::string out;
  for(size_t i = 0; i < v.size(); i++) out += (i ? sep : "") + v[i];
  return out;
}

std::vector<std::pair<std::string, J>> pool_snaps(const ModelInputs &in, const PoolSettings &ps, J &ctx) {
  auto pool = stock_pool(in.osa_root + "/var/stock_market_data", in.seed_file, ps, static_cast<double>(in.now) / 1e6, in.log);
  ctx["pool_source"] = pool.second;
  std::vector<std::pair<std::string, J>> out;
  for(const auto &r : pool.first) {
    J snap = J::object();
    snap["Pool_Rank"] = static_cast<long long>(r.rank);
    snap["Dollar_Volume"] = J(r.dollar_volume);
    snap["Market_Cap"] = J(r.market_cap);
    snap["Name"] = r.company;
    snap["Sector"] = r.sector;
    out.push_back({r.ticker, snap});
  }
  return out;
}
}  // namespace

// ---- weekly bars (W-FRI, labelled with the week's last trading day; a week still forming is left out)
std::pair<std::vector<int64_t>, Col> weekly_bars(const DailyBars &d, Us now) {
  std::vector<int64_t> day;
  Col close;
  if(!d.size()) return {day, close};
  auto friday_of = [](int64_t x) { return x + ((4 - weekday_mon0(x)) % 7 + 7) % 7; };
  int64_t cur = -1;
  for(size_t i = 0; i < d.size(); i++) {
    int64_t f = friday_of(d.day[i]);
    if(f != cur) {
      day.push_back(d.day[i]);
      close.push_back(d.c[i]);
      cur = f;
    } else {
      day.back() = std::max(day.back(), d.day[i]);
      close.back() = d.c[i];
    }
  }
  int64_t last_day = day.back(), friday = friday_of(d.day.back());
  int64_t final_ = is_trading_day(friday) ? friday : next_trading_day(friday, -1);
  bool done = close_at(final_) <= now;
  if(!(done && last_day >= final_)) {
    day.pop_back();
    close.pop_back();
  }
  return {day, close};
}

double trend_cagr(const Col &close, size_t bars) {
  Col c;
  size_t s = close.size() > bars ? close.size() - bars : 0;
  for(size_t i = s; i < close.size(); i++)
    if(close[i] > 0) c.push_back(close[i]);
  if(c.size() < 120) return NaN;
  long double n = static_cast<long double>(c.size()), sx = 0, sy = 0, sxx = 0, sxy = 0;
  for(size_t i = 0; i < c.size(); i++) {
    long double x = static_cast<long double>(i), y = static_cast<long double>(std::log(c[i]));
    sx += x;
    sy += y;
    sxx += x * x;
    sxy += x * y;
  }
  double slope = static_cast<double>((n * sxy - sx * sy) / (n * sxx - sx * sx));
  return std::exp(slope * 252) - 1;
}

// ======================================================================== TAM
namespace {
struct TamFrame {
  DailyBars b;
  Ind ind;
  Col ema21, dv, sma50, sma200;
};
TamFrame tam_indicators(const DailyBars &d) {
  TamFrame f;
  f.b = d;
  f.ind = indicators(d.h, d.l, d.c);
  f.sma50 = roll_mean(d.c, 50);
  f.sma200 = roll_mean(d.c, 200);
  f.ema21 = ewm_span(d.c, 21);
  f.dv.resize(d.size());
  for(size_t i = 0; i < d.size(); i++) f.dv[i] = d.c[i] * d.v[i];
  return f;
}

class TamModel : public Model {
 public:
  int pool = 150, buy_days = 3, pullback_days = 7, max_hold_days = 126, earnings_days = 5;
  double min_price = 0.0, min_market_cap = 2e9, min_dollar_volume = 20e6, min_score = 55.0, max_stop_pct = 0.25;

  TamModel() {
    key = "tam";
    product = "OSA TAM";
    product_long = "Open Stock Analysis Technical Analysis Model";
    title = "Swing trades";
    noun = "swing trades";
    card_label = "swing";
    description =
        "OSA TAM: the best 10 stock swing trades to buy and hold for days, weeks or months, each with an entry, average-down levels, "
        "sell points with dates and sell warnings.";
    score_help = "TAM swing score 0-100: trend 30, momentum against SPY 25, setup (pullback or breakout) 25, room to the 52 week high 20.";
    watchlist_text =
        "Swing trade plans (days to months) for every stock of the list: an entry with a buy-by time, average-down levels, "
        "sell points with dates, a stop and the sell warnings.";
    plan_ratings = {"BUY", "PULLBACK"};
    weekly_stop = false;
    table_columns = {{"Product", "Ticker", "ticker"}, {"Score", "Score", "score"},     {"Rating", "Rating", "badge"},
                     {"Price", "Price", "price"},     {"Change_30d", "30d", "spct"},   {"RS_30", "30d vs SPY", "spct"},
                     {"RSI_14", "RSI", "dec1"},       {"ADX_14", "ADX", "dec1"},       {"ATR_Pct", "ATR / day", "pct"},
                     {"Ext_ATR", "ATRs over EMA 21", "dec1"}, {"Dollar_Volume", "$ volume", "big"}};
    use_params(HoldParams::defaults(tam_param_fields()));
  }

  void use_params(const HoldParams &p) override {
    prm = p;
    pool = p.geti("pool");
    min_price = p.get("min_price");
    min_market_cap = p.get("min_market_cap");
    min_dollar_volume = p.get("min_dollar_volume");
    history_days = p.geti("history_days");
    min_bars = p.geti("min_bars");
    top = p.geti("top");
    min_score = p.get("min_score");
    buy_days = p.geti("buy_days");
    pullback_days = p.geti("pullback_days");
    max_hold_days = p.geti("max_hold_days");
    max_stop_pct = p.get("max_stop_pct");
    earnings_days = p.geti("earnings_days");
    cooldown_days = p.geti("cooldown_days");
    keep_runs = p.geti("keep_runs");
  }

  J context(const DailyFn &daily) override {
    J ctx = J::object();
    try {
      auto dp = daily("SPY", history_days);
      TamFrame f = tam_indicators(dp.first);
      size_t L = f.b.size() - 1;
      J spy = J::object();
      spy["close"] = f.b.c[L];
      spy["sma50"] = f.sma50[L];
      spy["sma200"] = f.sma200[L];
      spy["ret30"] = ret_n(f.b.c, 30);
      spy["ret90"] = ret_n(f.b.c, 90);
      spy["price"] = dp.second;
      spy["time"] = iso(close_at(f.b.day[L]));
      ctx["spy"] = spy;
    } catch(const DataError &e) {
      ctx["spy"] = nullptr;
      ctx["spy_error"] = e.what();
    }
    J earn = J::object();
    std::string text;
    if(read_file(in.osa_root + "/all_stocks/summary_reports/all_stocks_summary.csv", text)) {
      auto rows = csv_rows(text);
      if(!rows.empty()) {
        long ti = -1, ei = -1;
        for(size_t c = 0; c < rows[0].size(); c++) {
          if(rows[0][c] == "Ticker") ti = static_cast<long>(c);
          if(rows[0][c] == "Next_Earnings") ei = static_cast<long>(c);
        }
        if(ti >= 0 && ei >= 0)
          for(size_t r = 1; r < rows.size(); r++) {
            std::string t = static_cast<size_t>(ti) < rows[r].size() ? rows[r][static_cast<size_t>(ti)] : "";
            std::string d = static_cast<size_t>(ei) < rows[r].size() ? rows[r][static_cast<size_t>(ei)] : "";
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
    ps.pool = pool;
    ps.rank_by = "dollar_volume";
    ps.min_price = min_price;
    ps.min_market_cap = min_market_cap;
    ps.min_dollar_volume = min_dollar_volume;
    return pool_snaps(in, ps, ctx);
  }

  J analyze(const std::string &ticker, const DailyBars &daily, double price, const J &snap, const J &ctx) override {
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
    double rs30 = spy_ok && r30 == r30 ? (1 + r30) / (1 + spy["ret30"].get<double>()) - 1 : NaN;
    double rs90 = spy_ok && r90 == r90 ? (1 + r90) / (1 + spy["ret90"].get<double>()) - 1 : NaN;
    double sma50_slope = n > 21 ? f.sma50[L] / f.sma50[n - 21] - 1 : NaN;
    double sma200_slope = n > 231 ? f.sma200[L] / f.sma200[n - 31] - 1 : NaN;
    double ext = (close - ema21) / atr;
    long ln = static_cast<long>(n);
    double high55 = n > 60 ? smax(slice(f.b.h, -60, -5)) : NaN;
    double high52w = smax(slice(f.b.h, -253, -1));
    bool breakout = false;
    if(high55 == high55)
      for(double x : slice(c, -5, ln))
        if(x > high55) breakout = true;
    double vol_trend = n >= 60 ? np_mean(slice(f.dv, -20, ln)) / np_mean(slice(f.dv, -60, ln)) : NaN;
    double atr_ratio = atr / np_mean(slice(f.ind.atr, -50, ln));
    double slope_atr = n > 11 ? (f.ema21[L] - f.ema21[n - 11]) / 10 / atr : 0.0;
    bool trend_up = close > sma50 && close > sma200 && sma50_slope > 0;

    double adx = f.ind.adx[L], rsi = f.ind.rsi[L];
    long trend = (close > sma50 && sma50 > sma200 ? 10 : close > sma200 ? 5 : 0) + (sma50_slope > 0 ? 5 : 0) +
                 (adx >= 20 && f.ind.plus_di[L] > f.ind.minus_di[L] ? 5 : 0) + (close > ema21 ? 5 : 0) + (sma200_slope > 0 ? 5 : 0);
    PyNum a = pn_int(5), b = pn_f(2.5);
    if(rs30 == rs30) {
      PyNum k = clamp01((rs30 + 0.03) / 0.15);
      a = k.is_int ? pn_int(10 * k.v) : pn_f(10 * k.v);
    }
    if(rs90 == rs90) {
      PyNum k = clamp01((rs90 + 0.05) / 0.25);
      b = k.is_int ? pn_int(5 * k.v) : pn_f(5 * k.v);
    }
    long cc = f.ind.macd[L] > f.ind.macd_signal[L] ? 5 : 0;
    long dd = (50 <= rsi && rsi <= 70) ? 5 : ((45 <= rsi && rsi < 50) || (70 < rsi && rsi <= 75)) ? 3 : 0;
    auto add2 = [](PyNum x, PyNum y) -> PyNum { return (x.is_int && y.is_int) ? pn_int(x.v + y.v) : pn_f(x.v + y.v); };
    PyNum momentum = add2(add2(add2(a, b), pn_int(static_cast<double>(cc))), pn_int(static_cast<double>(dd)));
    long pullback = trend_up && -0.5 <= ext && ext <= 1.0 ? 15 : trend_up && 1.0 < ext && ext <= 2.0 ? 8 : 0;
    long brk = breakout && vol_trend >= 1.2 ? 15 : 0;
    long setup = std::max(pullback, brk) + (vol_trend >= 1.2 ? 5 : vol_trend >= 1.0 ? 3 : 0) + (atr_ratio <= 0.9 ? 5 : 0);
    double room = (high52w - close) / atr;
    long roomp = close >= high52w || room >= 6 ? 20 : room >= 4 ? 14 : room >= 2 ? 8 : 3;
    PyNum score = round1(py_sum({pn_int(static_cast<double>(trend)), momentum, pn_int(static_cast<double>(setup)), pn_int(static_cast<double>(roomp))}));

    bool hot = rsi >= P("hot_rsi") || ext >= P("hot_ext_atr");
    std::string rating, no_plan;
    if(!trend_up) {
      rating = "AVOID";
      std::vector<std::string> bad;
      if(close <= sma50) bad.push_back("close under the 50 day average");
      if(close <= sma200) bad.push_back("close under the 200 day average");
      if(!(sma50_slope > 0)) bad.push_back("50 day average falling");
      no_plan = "No uptrend: " + join(bad, ", ");
    } else if(hot) {
      rating = "WATCH";
      no_plan = fmt2("Overheated (RSI %.0f, %.1f ATR over the 21 day EMA): wait for a reset", rsi, ext);
    } else if(score.v < min_score) {
      rating = "WATCH";
      no_plan = fmt2("Uptrend, but the score %.0f is under %.0f", score.v, min_score);
    } else {
      rating = (price - ema21) / atr <= P("buy_max_ext_atr") ? "BUY" : "PULLBACK";
    }
    std::vector<std::string> reasons;
    if(close > sma50 && sma50 > sma200) reasons.push_back("above the 50 and 200 day averages");
    if(rs30 == rs30) reasons.push_back("30d " + pctf(rs30, 0, true) + " vs SPY");
    if(breakout) reasons.push_back("broke the 55 day high");
    if(pullback == 15) reasons.push_back("pulled back to the 21 day EMA");
    if(vol_trend >= 1.2) reasons.push_back("volume up " + pctf(vol_trend - 1, 0));
    if(close < high52w) reasons.push_back(fmt("%.1f ATR to the 52 week high", room));
    else reasons.push_back("at a 52 week high");

    J macd_cross;
    for(int back = 1; back < 4; back++) {
      size_t ia = n - static_cast<size_t>(back), ib = n - static_cast<size_t>(back) - 1;
      if(f.ind.macd[ia] < f.ind.macd_signal[ia] && f.ind.macd[ib] >= f.ind.macd_signal[ib]) {
        macd_cross = back;
        break;
      }
    }
    J earnings = jget(jget(ctx, "earnings"), ticker.c_str());
    J row = J::object();
    row["Product"] = ticker;
    row["Name"] = truthy(jget(snap, "Name")) ? snap["Name"] : J("");
    row["Score"] = pyjson(score);
    row["Rating"] = rating;
    row["No_Plan"] = no_plan;
    row["Reasons"] = join(reasons, "; ");
    row["Price"] = price;
    row["Close"] = close;
    row["Change_30d"] = r30;
    row["Change_90d"] = r90;
    row["RS_30"] = rs30;
    row["RS_90"] = rs90;
    row["RSI_14"] = rsi;
    row["ADX_14"] = adx;
    row["ATR"] = atr;
    row["ATR_Pct"] = atr / close;
    row["EMA_21"] = ema21;
    row["SMA_50"] = sma50;
    row["SMA_200"] = sma200;
    row["Ext_ATR"] = ext;
    row["High_55"] = high55;
    row["High_52W"] = high52w;
    row["Breakout"] = breakout;
    row["Volume_Trend"] = vol_trend;
    row["ATR_Ratio"] = atr_ratio;
    row["Trend_Speed"] = slope_atr;
    row["Pool_Rank"] = jget(snap, "Pool_Rank");
    const J &dvs = jget(snap, "Dollar_Volume");
    row["Dollar_Volume"] = truthy(dvs) ? dvs : J(np_mean(slice(f.dv, -20, ln)));
    row["Sector"] = truthy(jget(snap, "Sector")) ? snap["Sector"] : J("");
    row["Next_Earnings"] = truthy(earnings) ? earnings : J("");
    row["Trend_Points"] = trend;
    row["Momentum_Points"] = pyjson(round1(momentum));
    row["Setup_Points"] = setup;
    row["Room_Points"] = roomp;
    row["Bars"] = static_cast<long long>(n);
    J last = J::object();
    last["time"] = iso(close_at(f.b.day[L]));
    last["close"] = close;
    last["prev_close"] = c[PV];
    last["ema21"] = ema21;
    last["prev_ema21"] = f.ema21[PV];
    last["sma50"] = sma50;
    last["sma200"] = sma200;
    last["rsi"] = rsi;
    last["rsi_max10"] = smax(slice(f.ind.rsi, -10, ln));
    last["ext"] = ext;
    last["macd_cross"] = macd_cross;
    last["sar"] = f.ind.sar_trend[L];
    last["prev_sar"] = f.ind.sar_trend[PV];
    row["_last"] = last;
    return row;
  }

  Levels levels(const J &row) override {
    Us now = in.now;
    double price = row["Price"].get<double>(), atr = row["ATR"].get<double>(), ema = row["EMA_21"].get<double>();
    double entry = (price - ema) / atr <= P("entry_max_ext_atr") ? price : ema + P("entry_max_ext_atr") * atr;
    double a = std::min(atr, max_stop_pct * entry / 4.0);
    double low = std::max(ema - P("entry_low_ema_atr") * a, entry - P("entry_low_atr") * a);
    if(low >= entry) low = entry - P("entry_low_fallback_atr") * a;
    double add1 = entry - P("add1_atr") * a, sma50 = row["SMA_50"].get<double>();
    if(entry - 2.5 * a <= sma50 && sma50 <= entry - 1.25 * a) add1 = sma50;
    double add2 = std::min(add1 - P("add_gap_atr") * a, entry - P("add2_atr") * a);
    double stop = add2 - P("stop_under_add2_atr") * a;
    double t1 = entry + P("sell1_atr") * a, h55 = fnum0(row["High_55"]), h52 = row["High_52W"].get<double>();
    if(entry + 1.5 * a <= h55 && h55 <= entry + 3 * a) t1 = h55 * 0.995;
    double t2 = entry + P("sell2_atr") * a;
    if(entry + 3.5 * a <= h52 && h52 <= entry + 6 * a) t2 = h52 * 0.995;
    double t3 = entry + P("sell3_atr") * a;
    const J &ts = jget(row, "Trend_Speed");
    double speed = clampd(truthy(ts) ? ts.get<double>() : 0.0, P("speed_min"), P("speed_max"));
    int d1 = static_cast<int>(clampd(std::ceil((t1 - entry) / a / speed), 3, 35));
    int d2 = static_cast<int>(clampd(std::ceil((t2 - entry) / a / speed), d1 + 2, 70));
    int d3 = static_cast<int>(clampd(std::ceil((t3 - entry) / a / speed), d2 + 3, 110));
    int time_stop = static_cast<int>(clampd(2 * d1, 10, 45));
    int bdays = sv(row, "Rating") == "BUY" ? buy_days : pullback_days;
    Levels lv;
    lv.entry_low = low;
    lv.entry_high = entry;
    lv.entry_by = next_close(now, bdays);
    lv.entry_weight = P("entry_weight");
    lv.adds = {{"Average down 1", add1, P("add_weight")}, {"Average down 2", add2, P("add_weight")}};
    lv.stop = stop;
    lv.stop_rule = "low";
    lv.stop_text = "a trade at or under it sells everything";
    lv.targets = {{"Sell 1", t1, P("sell1_part"), next_close(now, d1)},
                  {"Sell 2", t2, P("sell2_part"), next_close(now, d2)},
                  {"Sell 3", t3, 1.0, next_close(now, d3)}};
    lv.time_stop = next_close(now, time_stop);
    lv.time_stop_text = "sell everything if Sell 1 has not been reached by then";
    lv.max_hold = next_close(now, std::min(d3 + 20, max_hold_days));
    lv.breakeven_after = 1;
    if(truthy(jget(row, "Next_Earnings")))
      lv.notes.push_back("Next earnings " + py_str(row["Next_Earnings"]) + ": an earnings gap can open past the stop.");
    lv.cooldown_days = cooldown_days;
    return lv;
  }

  std::vector<Warning> warnings(const J &row, const J *plan, const J &ctx) override {
    Us now = in.now;
    const J &x = row["_last"];
    Us t = *parse(x["time"].get<std::string>());
    double c = x["close"].get<double>();
    bool sold_one = plan && any_hit(*plan);
    std::vector<Warning> out;
    auto add = [&](const std::string &code, const std::string &level, const std::string &text, std::optional<Us> w = std::nullopt) {
      out.push_back({code, level, text, w ? *w : t, c});
    };
    double sma50 = x["sma50"].get<double>(), sma200 = x["sma200"].get<double>(), rsi = x["rsi"].get<double>(), ext = x["ext"].get<double>();
    if(c < sma50) add("below_sma50", "SELL", fmt2("Daily close %.2f under the 50 day average %.2f: the swing trend is broken", c, sma50));
    if(sma50 < sma200) add("death_cross", "SELL", "50 day average under the 200 day average (death cross)");
    if(c < x["ema21"].get<double>() && x["prev_close"].get<double>() < x["prev_ema21"].get<double>()) {
      if(sold_one) add("below_ema21", "SELL", "Two daily closes under the 21 day EMA after Sell 1: sell the rest");
      else add("below_ema21", "TRIM", "Two daily closes under the 21 day EMA: momentum is fading");
    }
    if(rsi >= P("warn_rsi_hot")) add("rsi_hot", "TRIM", fmt("RSI %.0f: overbought, take some profit", rsi));
    if(ext >= P("warn_blowoff_ext_atr")) add("blowoff", "TRIM", fmt("%.1f ATR over the 21 day EMA: a blow-off move, take some profit", ext));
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
      if(et_day(now) <= day && trading_days_between(now, from_wall(day, 0, 0)) <= earnings_days)
        add("earnings", "WATCH", "Earnings on " + strf(from_wall(day, 12, 0), "%a %b %d") + ": a gap can jump the stop", now);
    }
    return out;
  }

  std::vector<std::string> facts(const J &row) override {
    auto rsi = num(jget(row, "RSI_14"));
    auto pr = num(jget(row, "Pool_Rank"));
    return {"30d " + hpct(jget(row, "Change_30d"), 1, true), "vs SPY " + hpct(jget(row, "RS_30"), 1, true), "RSI " + fixed(rsi ? *rsi : 0.0, 0),
            "ATR " + hpct(jget(row, "ATR_Pct"), 1) + " a day",
            (pr && *pr) ? "pool rank " + std::to_string(static_cast<long long>(*pr)) : "watch list stock"};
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
    return "<p class=\"osa-note\">" + esc(score_help) +
           " Rating: BUY (in an uptrend and near the 21 day EMA: buy now), PULLBACK (in an uptrend but stretched: "
           "the entry waits at the EMA), WATCH (overheated or a low score), AVOID (no uptrend). Warnings: SELL sells what is left now, TRIM takes some profit, "
           "WATCH is a heads up. After a stop or a sell signal a stock sits out for " +
           std::to_string(cooldown_days) + " days. Not financial advice.</p>";
  }
};

// ======================================================================== FAM
Col rsi_ewm(const Col &c, int n = 14) {
  size_t L = c.size();
  Col gain(L, NaN), loss(L, NaN), out(L, NaN);
  for(size_t i = 1; i < L; i++) {
    double d = c[i] - c[i - 1];
    gain[i] = d > 0 ? d : 0.0;
    loss[i] = d < 0 ? -d : 0.0;
  }
  auto ag = ewm(gain, 1.0 / n), al = ewm(loss, 1.0 / n);
  for(size_t i = 0; i < L; i++) out[i] = al[i] == 0 ? 100.0 : 100 - 100 / (1 + ag[i] / al[i]);
  return out;
}

class FamModel : public Model {
 public:
  int pool = 120, buy_days = 10, accumulate_days = 40, max_hold_days = 1260, review_days = 63;
  double min_price = 0.0, min_market_cap = 10e9, min_dollar_volume = 10e6, min_score = 60.0, fund_max_age_hours = 72.0;
  std::map<std::string, J> funds;   // ticker -> the fundamentals cache entry, or {"fund": true} / {"error": text}

  FamModel() {
    key = "fam";
    product = "OSA FAM";
    product_long = "Open Stock Analysis Fundamental Analysis Model";
    title = "Long holds";
    noun = "long holds";
    card_label = "long hold";
    description =
        "OSA FAM: the best 10 stocks to buy and hold for months or years, each with an accumulation zone, average-down levels, sell points "
        "with dates and sell warnings.";
    score_help =
        "FAM long hold score 0-100: company fundamentals 50 (profitability, valuation, financial health, growth, analyst view), value 20 "
        "(under the 5 year high, price against the 200 day average), health 30 (200 day and 50 week averages, weekly RSI, a year vs SPY, trend line).";
    watchlist_text =
        "Long hold plans (months to years) for every stock of the list: an accumulation zone with a buy-by time, average-down levels, sell "
        "points with dates, a weekly-close stop and the sell warnings.";
    plan_ratings = {"BUY", "ACCUMULATE"};
    weekly_stop = true;
    table_columns = {{"Product", "Ticker", "ticker"},     {"Score", "Score", "score"},           {"Rating", "Rating", "badge"},
                     {"Price", "Price", "price"},         {"Fund_Score", "Fundamentals", "int"}, {"Market_Cap", "Market cap", "big"},
                     {"From_High", "From 5y high", "spct"}, {"To_SMA200", "Price / 200d", "dec2"}, {"Forward_PE", "Fwd P/E", "dec1"},
                     {"RS_1y", "1y vs SPY", "spct"},      {"Weekly_RSI", "Weekly RSI", "dec1"}, {"Trend_CAGR", "Trend / yr", "spct"}};
    vendor_columns = {"Market_Cap", "Forward_PE"};   // A224: as received from the fundamentals source
    use_params(HoldParams::defaults(fam_param_fields()));
  }

  void use_params(const HoldParams &p) override {
    prm = p;
    pool = p.geti("pool");
    min_price = p.get("min_price");
    min_market_cap = p.get("min_market_cap");
    min_dollar_volume = p.get("min_dollar_volume");
    history_days = p.geti("history_days");
    min_bars = p.geti("min_bars");
    top = p.geti("top");
    min_score = p.get("min_score");
    buy_days = p.geti("buy_days");
    accumulate_days = p.geti("accumulate_days");
    max_hold_days = p.geti("max_hold_days");
    review_days = p.geti("review_days");
    cooldown_days = p.geti("cooldown_days");
    keep_runs = p.geti("keep_runs");
    fund_max_age_hours = p.get("fund_max_age_hours");
  }

  std::string cache_file(const std::string &t) const {
    std::string name = t;
    for(size_t p; (p = name.find('^')) != std::string::npos;) name.replace(p, 1, "IDX_");
    return in.osa_root + "/var/osa_fam/fundamentals/" + name + ".json";
  }

  J context(const DailyFn &daily) override {
    J ctx = J::object();
    try {
      auto dp = daily("SPY", history_days);
      const auto &c = dp.first.c;
      auto sma200 = roll_mean(c, 200);
      J spy = J::object();
      spy["close"] = c.back();
      spy["sma200"] = sma200.back();
      spy["ret1y"] = c.size() > 253 ? J(c.back() / c[c.size() - 253] - 1) : J();
      spy["price"] = dp.second;
      spy["time"] = iso(close_at(dp.first.day.back()));
      ctx["spy"] = spy;
    } catch(const DataError &e) {
      ctx["spy"] = nullptr;
      ctx["spy_error"] = e.what();
    }
    return ctx;
  }

  std::vector<std::pair<std::string, J>> universe(J &ctx) override {
    PoolSettings ps;
    ps.pool = pool;
    ps.rank_by = "market_cap";
    ps.min_price = min_price;
    ps.min_market_cap = min_market_cap;
    ps.min_dollar_volume = min_dollar_volume;
    return pool_snaps(in, ps, ctx);
  }

  // the company fundamentals: the cache entry under the osa data root when fresh at the run's time. The plan run
  // makes no network reads: the old OSA's FAM run fills that cache until the takeover, `osa_services market
  // fam-fundamentals` (cpp/src/data/market/fam_fund.h) after it; a missing or stale entry is a failed stock.
  void prepare(const std::vector<std::string> &symbols) override {
    for(const auto &t : symbols) {
      if(funds.count(t) || t == "SPY") continue;
      std::string text;
      if(!read_file(cache_file(t), text)) {
        funds[t] = J{{"error", "not in the fundamentals cache"}};
        continue;
      }
      J got;
      try {
        got = py_loads(text);
      } catch(const std::exception &) {
        funds[t] = J{{"error", "fundamentals cache entry unreadable"}};
        continue;
      }
      if(!got.is_object()) {
        funds[t] = J{{"error", "fundamentals cache entry unreadable"}};
        continue;
      }
      double epoch = got.contains("epoch") && got["epoch"].is_number() ? got["epoch"].get<double>() : 0.0;
      if(static_cast<double>(in.now) / 1e6 - epoch > fund_max_age_hours * 3600) {
        funds[t] = J{{"error", "fundamentals cache entry older than " + gfmt(fund_max_age_hours) + " hours"}};
        continue;
      }
      funds[t] = got;
    }
  }

  std::vector<std::pair<int64_t, double>> weekly(const DailyBars &d) override {
    auto w = weekly_bars(d, in.now);
    std::vector<std::pair<int64_t, double>> out;
    for(size_t i = 0; i < w.first.size(); i++) out.push_back({w.first[i], w.second[i]});
    return out;
  }

  J analyze(const std::string &ticker, const DailyBars &daily, double price, const J &snap, const J &ctx) override {
    J got = funds.count(ticker) ? funds[ticker] : J::object();
    if(truthy(jget(got, "fund"))) throw DataError("an ETF or fund: no company fundamentals");
    if(!got.contains("row")) throw DataError("no company fundamentals (" + (got.contains("error") ? py_str(got["error"]) : std::string("not read")) + ")");
    const J &f = got["row"];
    const auto &c = daily.c;
    size_t n = daily.size();
    long ln = static_cast<long>(n);
    auto sma200 = roll_mean(c, 200), sma50 = roll_mean(c, 50);
    if(sma200.back() != sma200.back()) throw DataError("no 200 day average yet");
    double close = c.back();
    auto wk = weekly_bars(daily, in.now);
    const Col &wc = wk.second;
    auto w_sma50 = roll_mean(wc, 50);
    double w50 = w_sma50.empty() ? NaN : w_sma50.back();
    double w50_prev = w_sma50.size() > 5 ? w_sma50[w_sma50.size() - 5] : NaN;
    auto w_rsi = rsi_ewm(wc);
    double weekly_rsi = w_rsi.size() > 15 ? w_rsi.back() : NaN;
    double high5y = smax(slice(daily.h, -1260, ln)), high52w = smax(slice(daily.h, -252, ln));
    double low1y = smin(slice(daily.l, -252, ln)), low2y = smin(slice(daily.l, -504, ln));
    double from_high = price / high5y - 1, to200 = price / sma200.back();
    double ret1y = n > 253 ? c.back() / c[n - 253] - 1 : NaN;
    const J &spy = jget(ctx, "spy");
    J spy1y = spy.is_object() ? jget(spy, "ret1y") : J();
    double rs1y = (!spy1y.is_null() && ret1y == ret1y) ? (1 + ret1y) / (1 + spy1y.get<double>()) - 1 : NaN;
    double cagr = trend_cagr(c);
    double fund = fnum0(jget(f, "FAM_Score"));
    std::string fund_rating = truthy(jget(f, "FAM_Rating")) ? py_str(f["FAM_Rating"]) : "";
    bool toxic = fund_rating == "Toxic";

    double p_fund = fund == fund ? py_round(fund / 2, 1) : 0.0;
    double dd = -from_high;
    long p_high = (0.10 <= dd && dd <= 0.35) ? 10 : dd < 0.10 ? 6 : dd <= 0.55 ? 6 : 2;
    long p_avg = to200 <= 0.95 ? 10 : to200 <= 1.05 ? 8 : to200 <= 1.15 ? 6 : to200 <= 1.3 ? 3 : 0;
    bool rising50w = w50 == w50 && w50_prev == w50_prev && w50 > w50_prev;
    long p_health = (close > sma200.back() ? 8 : 0) + (rising50w ? 6 : 0) +
                    ((40 <= weekly_rsi && weekly_rsi <= 65) ? 6 : (35 <= weekly_rsi && weekly_rsi <= 75) ? 3 : 0) +
                    (rs1y == rs1y ? (rs1y >= 0 ? 6 : rs1y >= -0.15 ? 3 : 0) : 3) + (cagr == cagr && cagr > 0 ? 4 : 0);
    PyNum score = round1(py_sum({pn_f(p_fund), pn_int(static_cast<double>(p_high)), pn_int(static_cast<double>(p_avg)), pn_int(static_cast<double>(p_health))}));

    bool downtrend = w50 == w50 && close < w50 && !rising50w;
    std::string rating, no_plan;
    if(toxic) {
      rating = "AVOID";
      no_plan = "Toxic asset: " + (truthy(jget(f, "Toxic_Reasons")) ? py_str(f["Toxic_Reasons"]) : std::string("reverse split and distress"));
    } else if(fund == fund && fund < 40) {
      char b[320];
      std::snprintf(b, sizeof b, "Fundamentals score %.0f: %s fundamentals", fund, lower(fund_rating).c_str());
      rating = "AVOID";
      no_plan = b;
    } else if(score.v < 45) {
      rating = "AVOID";
      no_plan = fmt("Score %.0f: weak fundamentals, value or health", score.v);
    } else if(fund_rating == "Limited data") {
      rating = "WATCH";
      no_plan = "Limited fundamentals data: not enough to hold for years";
    } else if(to200 >= 1.5 || weekly_rsi >= 80) {
      rating = "WATCH";
      no_plan = fmt2("Overheated (%.2fx the 200 day average, weekly RSI %.0f): wait for it to cool off", to200, weekly_rsi);
    } else if(downtrend) {
      rating = "WATCH";
      no_plan = "Still in a downtrend (under a falling 50 week average): wait for a weekly close over it";
    } else if(score.v < min_score) {
      rating = "WATCH";
      no_plan = fmt2("Score %.0f is under %.0f", score.v, min_score);
    } else rating = to200 <= 1.15 ? "BUY" : "ACCUMULATE";

    std::vector<std::string> reasons;
    if(fund == fund) {
      char b[320];
      std::snprintf(b, sizeof b, "fundamentals %.0f/100 (%s)", fund, lower(fund_rating).c_str());
      reasons.push_back(b);
    }
    reasons.push_back(dd >= 0.03 ? pctf(dd, 0) + " under its 5 year high" : std::string("at its 5 year high"));
    reasons.push_back(fmt("%.2fx the 200 day average", to200));
    if(rs1y == rs1y) reasons.push_back("1y " + pctf(rs1y, 0, true) + " vs SPY");
    if(cagr == cagr) reasons.push_back("trend " + pctf(cagr, 0, true) + " a year");
    if(truthy(jget(f, "Toxic_Status")) && !toxic) {
      std::string t = py_str(f["Toxic_Status"]) + ": " + (truthy(jget(f, "Toxic_Reasons")) ? py_str(f["Toxic_Reasons"]) : "");
      size_t a = t.find_first_not_of(": "), e = t.find_last_not_of(": ");
      reasons.push_back(a == std::string::npos ? "" : t.substr(a, e - a + 1));
    }

    J cross;
    for(size_t back = 1; back < 11; back++)
      if(n > back + 1 && sma50[n - back] < sma200[n - back] && sma50[n - back - 1] >= sma200[n - back - 1]) {
        cross = static_cast<long long>(back);
        break;
      }
    J week_time, week_close;
    if(!wk.first.empty()) {
      week_time = iso(close_at(wk.first.back()));
      week_close = wc.back();
    }
    bool below_w50 = wk.first.size() >= 2 && w50 == w50 && wc.back() < w_sma50.back() && wc[wc.size() - 2] < w_sma50[w_sma50.size() - 2];
    double target = fnum0(jget(f, "Target_Mean"));
    double mcap = fnum0(jget(f, "Market_Cap"));

    J row = J::object();
    row["Product"] = ticker;
    row["Name"] = truthy(jget(f, "Company")) ? f["Company"] : truthy(jget(snap, "Name")) ? snap["Name"] : J("");
    row["Score"] = pyjson(score);
    row["Rating"] = rating;
    row["No_Plan"] = no_plan;
    row["Reasons"] = join(reasons, "; ");
    row["Price"] = price;
    row["Close"] = close;
    row["Fund_Score"] = fund;
    row["Fund_Rating"] = fund_rating;
    row["Coverage"] = fnum0(jget(f, "Coverage"));
    row["Toxic_Status"] = truthy(jget(f, "Toxic_Status")) ? f["Toxic_Status"] : J("");
    if(f.contains("EPS_Flag")) row["EPS_Flag"] = f["EPS_Flag"];   // A219: the EPS context flag (cards and screens)
    row["Market_Cap"] = mcap == mcap ? J(mcap) : jget(snap, "Market_Cap");
    row["Forward_PE"] = fnum0(jget(f, "Forward_PE"));
    row["Target_Mean"] = target;
    row["Sector"] = truthy(jget(f, "Sector")) ? f["Sector"] : truthy(jget(snap, "Sector")) ? snap["Sector"] : J("");
    row["High_5Y"] = high5y;
    row["High_52W"] = high52w;
    row["From_High"] = from_high;
    row["To_SMA200"] = to200;
    row["SMA_200"] = sma200.back();
    row["SMA_50"] = sma50.back();
    row["Week_SMA_50"] = w50;
    row["Weekly_RSI"] = weekly_rsi;
    row["Change_1y"] = ret1y;
    row["RS_1y"] = rs1y;
    row["Trend_CAGR"] = cagr;
    row["Low_1y"] = low1y;
    row["Low_2y"] = low2y;
    row["Pool_Rank"] = jget(snap, "Pool_Rank");
    row["Fundamentals_Points"] = p_fund;
    row["Value_Points"] = p_high + p_avg;
    row["Health_Points"] = p_health;
    row["Bars"] = static_cast<long long>(n);
    J last = J::object();
    last["time"] = iso(close_at(daily.day.back()));
    last["close"] = close;
    last["to200"] = close / sma200.back();
    last["weekly_rsi"] = weekly_rsi;
    last["cross"] = cross;
    last["week_time"] = week_time;
    last["week_close"] = week_close;
    last["below_w50"] = below_w50;
    last["w50"] = w50;
    last["fund"] = fund;
    last["toxic"] = toxic;
    row["_last"] = last;
    return row;
  }

  Levels levels(const J &row) override {
    Us now = in.now;
    double price = row["Price"].get<double>(), sma200 = row["SMA_200"].get<double>();
    double entry, low;
    int days;
    if(sv(row, "Rating") == "BUY") {
      entry = price;
      low = price * P("buy_zone_low");
      days = buy_days;
    } else {
      entry = std::min(price, sma200 * P("accumulate_entry_sma200"));
      low = std::min(sma200 * P("accumulate_low_sma200"), entry * P("accumulate_low_entry"));
      days = accumulate_days;
    }
    double low1 = row["Low_1y"].get<double>(), low2 = row["Low_2y"].get<double>();
    double add1 = entry * P("add1_entry");
    if(entry * 0.75 <= low1 * 1.02 && low1 * 1.02 <= entry * 0.92) add1 = low1 * 1.02;
    double add2 = std::min(add1 * P("add2_add1"), entry * P("add2_entry"));
    if(entry * 0.6 <= low2 * 1.02 && low2 * 1.02 <= entry * 0.8 && low2 * 1.02 < add1 * 0.92) add2 = low2 * 1.02;
    double stop = add2 * P("stop_add2");
    double target = fnum0(jget(row, "Target_Mean"));
    double first = std::max(row["High_52W"].get<double>(), (target == target && target) ? target : 0.0);
    double s1 = clampd(first, entry * P("sell1_min"), entry * P("sell1_max"));
    double s2 = std::max(s1 * P("sell2_sell1"), entry * P("sell2_min"));
    double s3 = std::max(s2 * P("sell3_sell2"), entry * P("sell3_min"));
    double cagr = fnum0(jget(row, "Trend_CAGR"));
    double pace = clampd(cagr == cagr ? cagr : 0.1, P("pace_min"), P("pace_max"));
    auto days_to = [&](double tp) { return std::log(tp / entry) / std::log(1 + pace) * 252; };
    int d1 = static_cast<int>(clampd(days_to(s1), 40, 504));
    int d2 = static_cast<int>(clampd(days_to(s2), d1 + 40, 756));
    int d3 = static_cast<int>(clampd(days_to(s3), d2 + 60, max_hold_days - 20));
    Levels lv;
    lv.entry_low = low;
    lv.entry_high = entry;
    lv.entry_by = next_close(now, days);
    lv.entry_weight = P("entry_weight");
    lv.adds = {{"Average down 1", add1, P("add_weight")}, {"Average down 2", add2, P("add_weight")}};
    lv.stop = stop;
    lv.stop_rule = "weekly_close";
    lv.stop_text = "a weekly close (the week's last trading day, 16:00 ET) under it sells everything: the thesis is broken";
    lv.targets = {{"Sell 1", s1, P("sell1_part"), next_close(now, d1)},
                  {"Sell 2", s2, P("sell2_part"), next_close(now, d2)},
                  {"Sell 3", s3, P("sell3_part"), next_close(now, d3)}};
    lv.runner =
        "The last quarter rides until a SELL warning (2 weekly closes under the 50 week average after Sell 1, 1.8x the 200 day average, broken "
        "fundamentals) or the max hold.";
    lv.time_stop.reset();
    lv.max_hold = next_close(now, max_hold_days);
    for(int i = 1; i < 5; i++) lv.reviews.push_back(next_close(now, review_days * i));
    lv.breakeven_after = nullptr;
    lv.cooldown_days = cooldown_days;
    lv.notes = {"Review the company after each quarterly report: the fundamentals score is checked every run."};
    lv.meta = J{{"fund", jget(row, "Fund_Score")}, {"pace", pace}};
    return lv;
  }

  std::vector<Warning> warnings(const J &row, const J *plan, const J &ctx) override {
    const J &x = row["_last"];
    Us t = *parse(x["time"].get<std::string>());
    double c = x["close"].get<double>();
    bool sold_one = plan && any_hit(*plan);
    std::vector<Warning> out;
    auto add = [&](const std::string &code, const std::string &level, const std::string &text, std::optional<Us> w = std::nullopt,
                   std::optional<double> p = std::nullopt) {
      double pr = (p && *p) ? *p : c;
      out.push_back({code, level, text, w ? *w : t, pr});
    };
    if(truthy(x["below_w50"]) && !x["week_time"].is_null())
      add("below_w50", sold_one ? "SELL" : "TRIM",
          std::string("Two weekly closes under the 50 week average") + (sold_one ? ": sell the rest" : ": the long trend is turning down"),
          parse(x["week_time"].get<std::string>()), x["week_close"].get<double>());
    double to200 = x["to200"].get<double>();
    if(to200 >= P("warn_stretched_sell")) add("stretched", "SELL", fmt("%.2fx the 200 day average: a blow-off zone", to200));
    else if(to200 >= P("warn_stretched_trim")) add("stretched", "TRIM", fmt("%.2fx the 200 day average: overheated, take some profit", to200));
    double wr = fnum0(x["weekly_rsi"]);
    if(wr >= P("warn_weekly_rsi")) add("weekly_rsi", "TRIM", fmt("Weekly RSI %.0f: overbought", wr));
    if(truthy(x["cross"])) add("death_cross", "WATCH", "50 day average crossed under the 200 day average (death cross)");
    if(truthy(jget(x, "toxic"))) add("toxic", "SELL", "Toxic asset: a reverse split with severe financial distress or delisting risk");
    auto fund = num(jget(x, "fund"));
    std::optional<double> fund0;
    if(plan) fund0 = num(jget(jget(*plan, "meta"), "fund"));
    if(fund && *fund < P("warn_fund_floor")) add("fundamentals", "SELL", fmt("Fundamentals score fell to %.0f: the company no longer qualifies", *fund));
    else if(fund && fund0 && *fund0 - *fund >= P("warn_fund_drop_watch")) {
      double drop = *fund0 - *fund;
      char b[256];
      std::snprintf(b, sizeof b, "Fundamentals score down %.0f points since the plan (%.0f to %.0f)", drop, *fund0, *fund);
      add("fundamentals", drop >= P("warn_fund_drop_trim") ? "TRIM" : "WATCH", b);
    }
    const J &spy = jget(ctx, "spy");
    if(spy.is_object() && !spy.empty() && truthy(jget(spy, "sma200")) && spy["close"].get<double>() < spy["sma200"].get<double>() &&
       sv(row, "Product") != "SPY")
      add("market_weak", "WATCH", "SPY closed under its 200 day average: a weak market");
    return out;
  }

  std::vector<std::string> facts(const J &row) override {
    auto fund = num(jget(row, "Fund_Score"));
    auto frm = num(jget(row, "From_High"));
    auto to = num(jget(row, "To_SMA200"));
    char b[64];
    std::snprintf(b, sizeof b, "%.2fx the 200 day", (to && *to) ? *to : 0.0);
    std::vector<std::string> out = {fund ? "fundamentals " + fixed(*fund, 0) + "/100" : std::string("no fundamentals"), "cap " + big(jget(row, "Market_Cap")),
                                    hpct(frm ? J(-*frm) : J(), 0) + " under its 5y high", b, "1y vs SPY " + hpct(jget(row, "RS_1y"), 0, true)};
    if(vendor_free) out.erase(out.begin() + 1);   // A224: the vendor's market cap stays off the web host's copy
    return out;
  }

  std::string market_html(const J &ctx) override {
    std::string parts;
    const J &spy = jget(ctx, "spy");
    if(spy.is_object() && !spy.empty()) {
      std::string where = spy["close"].get<double>() >= spy["sma200"].get<double>() ? "above" : "under";
      parts += "<span class=\"osa-session\">SPY " + where + " its 200 day average</span>";
      if(!jget(spy, "ret1y").is_null()) parts += "<span class=\"osa-session\">SPY 1y " + hpct(spy["ret1y"], 0, true) + "</span>";
    }
    return parts.empty() ? "" : "<div class=\"osa-stats\">" + parts + "</div>";
  }

  std::string intro_html() override {
    return "<p class=\"osa-sub\">The best 10 long holds among the largest US companies: buy and hold for months or years. Each stock has a <b>plan</b> that "
           "keeps its levels and dates until it closes: buy half of the full size in the <b>accumulation zone</b> by the buy-by time, <b>average down</b> a "
           "quarter at each lower level (only before Sell 1), <b>sell</b> a quarter at Sell 1, a third of the rest at Sell 2 and half of the rest at Sell 3, "
           "each with the date it is expected around, and let the last quarter ride until a <b>SELL warning</b>. The <b>stop</b> is a weekly close (the "
           "week's last trading day, 16:00 ET), so a single bad day does not shake you out; when a week closes under it, the thesis is broken. Review the "
           "company on each review date (about each quarterly report). Plans are followed hour by hour through the session, so every buy, sell and warning "
           "shows the time it happened. Expected dates follow each stock's long-term trend pace, in trading days.</p>";
  }

  std::string notes_html() override {
    return "<p class=\"osa-note\">" + esc(score_help) +
           " Rating: BUY (accumulate now), ACCUMULATE (a good company, but stretched: the zone waits near the "
           "200 day average), WATCH (limited data, overheated, a downtrend or a low score), AVOID (weak fundamentals or a toxic asset). Open the "
           "fundamentals report of a stock for every check. Warnings: SELL sells what is left now, TRIM takes some profit, WATCH is a heads up. After a "
           "stop or a sell signal a stock sits out for " +
           std::to_string(cooldown_days) + " days. Not financial advice.</p>";
  }
};
}  // namespace

std::unique_ptr<Model> make_model(const std::string &key) {
  if(key == "tam") return std::make_unique<TamModel>();
  if(key == "fam") return std::make_unique<FamModel>();
  return nullptr;
}

}  // namespace osa::hdata
