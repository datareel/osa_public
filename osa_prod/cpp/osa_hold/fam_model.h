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

// fam_model.h: the OSA FAM long hold model in C++ (osa_public python/osa_fam/osa_fam/longhold.py; the Python is
// the development version and the reference): the daily / weekly bar analysis on the company fundamentals, the plan
// levels and the sell warnings, on the shared plan engine (hold_*.h).
//
// The fundamentals come from the cache (var/osa_fam/fundamentals/<TICKER>.json, 72 hours): a ticker with no fresh
// entry is read in C++ (fam_fund.h: pipeline.company_fundamentals), which writes the cache; the company report pages
// after a full run are C++ too (cpp/osa_fam_report/fam_report.h).
// Trend_CAGR: the C++ least squares fit (the closed-form slope, summed in order in long double). Since parity-macro-cards
// osa_public's longhold.trend_cagr does the same sums in numpy's long double instead of numpy.polyfit (whose LAPACK solve
// differed by ~1e-13 relative), so the two are equal to the last bit (run_osa_hold_trader_tests.sh macro_run_fam_*).
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_HOLD_FAM_MODEL_H
#define OSA_HOLD_FAM_MODEL_H

#include "tam_model.h"

namespace hold {

struct FamSettings {
  int pool = 120; std::string pool_source = "auto";
  double min_price = 5.0, min_market_cap = 10e9, min_dollar_volume = 10e6;
  int history_days = 1900, min_bars = 300, top = 10;
  double min_score = 60.0;
  int buy_days = 10, accumulate_days = 40, max_hold_days = 1260, review_days = 63, cooldown_days = 14, keep_runs = 60;
  double fund_max_age_hours = 72.0;
};

// data.weekly_bars: closed daily bars rolled up into weeks (W-FRI), labelled with the week's last trading day; a week
// still forming at now is left out. Only the closes are kept (what FAM reads)
struct Weekly { std::vector<int64_t> day; std::vector<double> close; };
inline Weekly weekly_bars(const DailyBars &d, Ts now) {
  Weekly w;
  if(!d.size()) return w;
  auto friday_of = [](int64_t day) { int wd = weekday(day); return day + ((4 - wd) % 7 + 7) % 7; };   // Mon 0 .. Fri 4
  int64_t cur = -1;
  for(size_t i = 0; i < d.size(); i++) {
    int64_t f = friday_of(d.day[i]);
    if(f != cur) { w.day.push_back(d.day[i]); w.close.push_back(d.c[i]); cur = f; }
    else { w.day.back() = std::max(w.day.back(), d.day[i]); w.close.back() = d.c[i]; }
  }
  int64_t last_day = w.day.back(), friday = friday_of(d.day.back());
  int64_t final_ = is_trading_day(friday) ? friday : next_trading_day(friday, -1);
  bool done = close_at(final_) <= now;
  if(!(done && last_day >= final_)) { w.day.pop_back(); w.close.pop_back(); }
  return w;
}

// longhold.rsi (Wilder smoothing as ewm alpha 1/n)
inline std::vector<double> rsi_ewm(const std::vector<double> &c, int n = 14) {
  size_t L = c.size();
  std::vector<double> gain(L, NAN), loss(L, NAN), out(L, NAN);
  for(size_t i = 1; i < L; i++) { double d = c[i] - c[i - 1]; gain[i] = d > 0 ? d : 0.0; loss[i] = d < 0 ? -d : 0.0; }
  auto ag = osacore::ewm(gain, 1.0 / n), al = osacore::ewm(loss, 1.0 / n);
  for(size_t i = 0; i < L; i++) out[i] = al[i] == 0 ? 100.0 : 100 - 100 / (1 + ag[i] / al[i]);
  return out;
}

// longhold.trend_cagr: the yearly growth of a line fitted to log prices over the last `bars` trading days
inline double trend_cagr(const std::vector<double> &close, size_t bars = 756) {
  std::vector<double> c;
  size_t s = close.size() > bars ? close.size() - bars : 0;
  for(size_t i = s; i < close.size(); i++) if(close[i] > 0) c.push_back(close[i]);
  if(c.size() < 120) return NAN;
  long double n = (long double)c.size(), sx = 0, sy = 0, sxx = 0, sxy = 0;
  for(size_t i = 0; i < c.size(); i++) {
    long double x = (long double)i, y = (long double)std::log(c[i]);
    sx += x; sy += y; sxx += x * x; sxy += x * y;
  }
  double slope = (double)((n * sxy - sx * sy) / (n * sxx - sx * sx));
  return std::exp(slope * 252) - 1;
}

inline double fnum0(const J &v) { auto x = num(v); if(x) return *x; if(v.is_number_float()) return v.get<double>(); return NAN; }

// the FAM core's parameters and their built-in values (longhold.py FamSettings and the rule numbers)
inline J fam_param_defaults() {
  return J::parse(R"JSON({
    "pool": 120, "min_price": 5.0, "min_market_cap": 10e9, "min_dollar_volume": 10e6, "history_days": 1900, "min_bars": 300,
    "top": 10, "min_score": 60.0, "buy_days": 10, "accumulate_days": 40, "max_hold_days": 1260, "review_days": 63,
    "cooldown_days": 14, "keep_runs": 60, "fund_max_age_hours": 72.0,
    "buy_zone_low": 0.93, "accumulate_entry_sma200": 1.1, "accumulate_low_sma200": 0.97, "accumulate_low_entry": 0.95,
    "add1_entry": 0.88, "add2_add1": 0.88, "add2_entry": 0.76, "stop_add2": 0.85,
    "sell1_min": 1.2, "sell1_max": 1.6, "sell2_sell1": 1.3, "sell2_min": 1.8, "sell3_sell2": 1.35, "sell3_min": 2.5,
    "pace_min": 0.08, "pace_max": 0.4, "entry_weight": 0.5, "add_weight": 0.25,
    "sell1_part": 0.25, "sell2_part": 0.3333333333333333, "sell3_part": 0.5,
    "warn_stretched_trim": 1.45, "warn_stretched_sell": 1.8, "warn_weekly_rsi": 85, "warn_fund_floor": 40,
    "warn_fund_drop_watch": 15, "warn_fund_drop_trim": 25})JSON");
}

class FamModel : public Model {
public:
  FamSettings s;
  Params prm = Params::load(fam_param_defaults(), "");
  double P(const char *k) const { return prm.get(k); }
  void use_params(const Params &p) {
    prm = p;
    s.pool = p.geti("pool"); s.min_price = p.get("min_price"); s.min_market_cap = p.get("min_market_cap");
    s.min_dollar_volume = p.get("min_dollar_volume"); s.history_days = p.geti("history_days"); s.min_bars = p.geti("min_bars");
    s.top = p.geti("top"); s.min_score = p.get("min_score"); s.buy_days = p.geti("buy_days"); s.accumulate_days = p.geti("accumulate_days");
    s.max_hold_days = p.geti("max_hold_days"); s.review_days = p.geti("review_days"); s.cooldown_days = p.geti("cooldown_days");
    s.keep_runs = p.geti("keep_runs"); s.fund_max_age_hours = p.get("fund_max_age_hours");
    history_days = s.history_days; min_bars = s.min_bars; top = s.top; keep_runs = s.keep_runs;
  }
  std::map<std::string, J> funds;                 // ticker -> {'row', 'checks', 'signals'} | {'fund': true} | {'error'}
  std::map<std::string, double> trend_;           // ticker -> numpy's trend_cagr (the child), NaN for none
  // numpy's trend lines of these closes ({ticker: cagr or null}); unset: the C++ fit
  std::function<J(const std::map<std::string, std::vector<double>> &)> trend_fn;
  void prepare_closes(const std::map<std::string, std::vector<double>> &closes) override {
    if(!trend_fn) return;
    std::map<std::string, std::vector<double>> want;
    for(auto &kv : closes) if(!trend_.count(kv.first)) want[kv.first] = kv.second;
    if(want.empty()) return;
    J got = trend_fn(want);
    const J &tr = jget(got, "trend");
    if(!tr.is_object()) { LOG().out("WARNING", "osa_fam.longhold", "trend lines from the C++ fit (the numpy child did not answer)"); return; }
    for(auto it = tr.begin(); it != tr.end(); ++it) trend_[it.key()] = it.value().is_number() ? it.value().get<double>() : NAN;
  }
  fs::path seed_file;
  std::function<void(const std::string &, const std::string &)> pool_log = [](const std::string &, const std::string &) {};
  // reads the fundamentals of these tickers (the Python child): writes the cache, returns {ticker: error} of failures
  std::function<J(const std::vector<std::string> &)> fetch_funds = [](const std::vector<std::string> &) { return J::object(); };

  explicit FamModel(const FamSettings &st = FamSettings()) : s(st) {
    key = "fam"; product = "OSA FAM"; product_long = "Open Stock Analysis Fundamental Analysis Model"; title = "Long holds"; noun = "long holds";
    card_label = "long hold"; news_days = 30;
    description = "OSA FAM: the best 10 stocks to buy and hold for months or years, each with an accumulation zone, average-down levels, sell points "
                  "with dates and sell warnings.";
    score_help = "FAM long hold score 0-100: company fundamentals 50 (profitability, valuation, financial health, growth, analyst view), value 20 "
                 "(under the 5 year high, price against the 200 day average), health 30 (200 day and 50 week averages, weekly RSI, a year vs SPY, trend line).";
    watchlist_text = "Long hold plans (months to years) for every stock of the list: an accumulation zone with a buy-by time, average-down levels, sell "
                     "points with dates, a weekly-close stop and the sell warnings.";
    plan_ratings = {"BUY", "ACCUMULATE"};
    weekly_stop = true;
    table_columns = {{"Product", "Ticker", "ticker"}, {"Score", "Score", "score"}, {"Rating", "Rating", "badge"}, {"Price", "Price", "price"},
                     {"Fund_Score", "Fundamentals", "int"}, {"Market_Cap", "Market cap", "big"}, {"From_High", "From 5y high", "spct"},
                     {"To_SMA200", "Price / 200d", "dec2"}, {"Forward_PE", "Fwd P/E", "dec1"}, {"RS_1y", "1y vs SPY", "spct"},
                     {"Weekly_RSI", "Weekly RSI", "dec1"}, {"Trend_CAGR", "Trend / yr", "spct"}};
    history_days = s.history_days; min_bars = s.min_bars; top = s.top; keep_runs = s.keep_runs;
  }

  fs::path cache_dir() const {
    fs::path r = root.empty() ? fs::path(".") : root;
    fs::path nw = r / "var" / "osa_fam" / "fundamentals", old = r / "proc" / "osa_fam" / "fundamentals";
    std::error_code ec;
    return (fs::exists(nw, ec) || !fs::exists(old, ec)) ? nw : old;
  }
  std::optional<J> cached(const std::string &t) const {
    std::string name = t;
    for(size_t p; (p = name.find('^')) != std::string::npos;) name.replace(p, 1, "IDX_");
    std::string text;
    if(!read_file((cache_dir() / (name + ".json")).string(), text)) return std::nullopt;
    J got;
    try { got = loads(text); } catch(const std::exception &) { return std::nullopt; }
    if(!got.is_object()) return std::nullopt;
    double epoch = got.contains("epoch") && got["epoch"].is_number() ? got["epoch"].get<double>() : 0.0;
    if((double)time(nullptr) - epoch > s.fund_max_age_hours * 3600) return std::nullopt;
    return got;
  }

  J context(const DailyFn &daily) override {
    J ctx = J::object();
    try {
      auto dp = daily("SPY", history_days);
      const auto &c = dp.first.c;
      auto sma200 = roll_mean(c, 200);
      J spy = J::object();
      spy["close"] = c.back(); spy["sma200"] = sma200.back();
      spy["ret1y"] = c.size() > 253 ? J(c.back() / c[c.size() - 253] - 1) : J();
      spy["price"] = dp.second; spy["time"] = iso(close_at(dp.first.day.back()));
      ctx["spy"] = spy;
    } catch(const DataError &e) {
      ctx["spy"] = nullptr;
      ctx["spy_error"] = e.what();
    }
    return ctx;
  }

  std::vector<std::pair<std::string, J>> universe(J &ctx) override {
    PoolSettings ps;
    ps.pool = s.pool; ps.rank_by = "market_cap"; ps.min_price = s.min_price; ps.min_market_cap = s.min_market_cap;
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

  // the company fundamentals of every stock: the cache when fresh, else read by the Python child (which writes it)
  void prepare(const std::vector<std::string> &symbols, const J &ctx) override {
    (void)ctx;
    std::vector<std::string> missing;
    size_t want = 0;
    for(auto &t : symbols) {
      if(funds.count(t) || t == "SPY") continue;
      want++;
      auto got = cached(t);
      if(got) funds[t] = *got; else missing.push_back(t);
    }
    if(missing.empty()) return;
    LOG().out("INFO", "osa_fam.longhold", "company fundamentals: " + std::to_string(want - missing.size()) + " from the cache, " +
                                         std::to_string(missing.size()) + " to read");
    J errors = fetch_funds(missing);
    for(auto &t : missing) {
      if(errors.is_object() && errors.contains(t)) {
        const J &e = errors[t];
        if(e.is_object() && truthy(jget(e, "fund"))) funds[t] = J{{"fund", true}};
        else funds[t] = J{{"error", py_str(e.is_object() ? jget(e, "error") : e)}};
        continue;
      }
      // the child wrote the cache (an entry older than the limit would mean the clock moved: read it anyway)
      std::string name = t;
      for(size_t p; (p = name.find('^')) != std::string::npos;) name.replace(p, 1, "IDX_");
      std::string text;
      if(read_file((cache_dir() / (name + ".json")).string(), text)) { try { funds[t] = loads(text); continue; } catch(const std::exception &) {} }
      funds[t] = J{{"error", "Exception: the fundamentals child wrote no cache entry"}};
    }
  }

  J analyze(const std::string &ticker, const DailyBars &daily, double price, const J &snap, const J &ctx, Ts now) override {
    J got = funds.count(ticker) ? funds[ticker] : J::object();
    if(truthy(jget(got, "fund"))) throw DataError("an ETF or fund: no company fundamentals");
    if(!got.contains("row")) throw DataError("no company fundamentals (" + (got.contains("error") ? py_str(got["error"]) : std::string("not read")) + ")");
    const J &f = got["row"];
    const auto &c = daily.c;
    size_t n = daily.size();
    auto sma200 = roll_mean(c, 200), sma50 = roll_mean(c, 50);
    if(sma200.back() != sma200.back()) throw DataError("no 200 day average yet");
    double close = c.back();
    Weekly wk = weekly_bars(daily, now);
    auto w_sma50 = roll_mean(wk.close, 50);
    double w50 = w_sma50.empty() ? NAN : w_sma50.back();
    double w50_prev = w_sma50.size() > 5 ? w_sma50[w_sma50.size() - 5] : NAN;
    auto w_rsi = rsi_ewm(wk.close);
    double weekly_rsi = w_rsi.size() > 15 ? w_rsi.back() : NAN;
    double high5y = smax(slice(daily.h, -1260, (long)n)), high52w = smax(slice(daily.h, -252, (long)n));
    auto smin = [](const std::vector<double> &v) { double m = NAN; for(double x : v) if(x == x && (m != m || x < m)) m = x; return m; };
    double low1y = smin(slice(daily.l, -252, (long)n)), low2y = smin(slice(daily.l, -504, (long)n));
    double from_high = price / high5y - 1, to200 = price / sma200.back();
    double ret1y = n > 253 ? c.back() / c[n - 253] - 1 : NAN;
    const J &spy = jget(ctx, "spy");
    J spy1y = spy.is_object() ? jget(spy, "ret1y") : J();
    double rs1y = (!spy1y.is_null() && ret1y == ret1y) ? (1 + ret1y) / (1 + spy1y.get<double>()) - 1 : NAN;
    double cagr = trend_.count(ticker) ? trend_[ticker] : trend_cagr(c);
    double fund = fnum0(jget(f, "FAM_Score"));
    std::string fund_rating = truthy(jget(f, "FAM_Rating")) ? py_str(f["FAM_Rating"]) : "";
    bool toxic = fund_rating == "Toxic";

    double p_fund = fund == fund ? osacore::py_round(fund / 2, 1) : 0.0;          // a float either way
    double dd = -from_high;
    long p_high = (0.10 <= dd && dd <= 0.35) ? 10 : dd < 0.10 ? 6 : dd <= 0.55 ? 6 : 2;
    long p_avg = to200 <= 0.95 ? 10 : to200 <= 1.05 ? 8 : to200 <= 1.15 ? 6 : to200 <= 1.3 ? 3 : 0;
    bool rising50w = w50 == w50 && w50_prev == w50_prev && w50 > w50_prev;
    long p_health = (close > sma200.back() ? 8 : 0) + (rising50w ? 6 : 0) + ((40 <= weekly_rsi && weekly_rsi <= 65) ? 6 : (35 <= weekly_rsi && weekly_rsi <= 75) ? 3 : 0) +
                    (rs1y == rs1y ? (rs1y >= 0 ? 6 : rs1y >= -0.15 ? 3 : 0) : 3) + (cagr == cagr && cagr > 0 ? 4 : 0);
    PyNum score = pn_round1(py_sum_nums({pn_f(p_fund), pn_int((double)p_high), pn_int((double)p_avg), pn_int((double)p_health)}));

    bool downtrend = w50 == w50 && close < w50 && !rising50w;
    std::string rating, no_plan;
    char b[320];
    if(toxic) { rating = "AVOID"; no_plan = "Toxic asset: " + (truthy(jget(f, "Toxic_Reasons")) ? py_str(f["Toxic_Reasons"]) : std::string("reverse split and distress")); }
    else if(fund == fund && fund < 40) {
      std::string lr = fund_rating; for(auto &ch : lr) ch = (char)std::tolower((unsigned char)ch);
      snprintf(b, sizeof b, "Fundamentals score %.0f: %s fundamentals", fund, lr.c_str()); rating = "AVOID"; no_plan = b;
    } else if(score.v < 45) { snprintf(b, sizeof b, "Score %.0f: weak fundamentals, value or health", score.v); rating = "AVOID"; no_plan = b; }
    else if(fund_rating == "Limited data") { rating = "WATCH"; no_plan = "Limited fundamentals data: not enough to hold for years"; }
    else if(to200 >= 1.5 || weekly_rsi >= 80) {
      snprintf(b, sizeof b, "Overheated (%.2fx the 200 day average, weekly RSI %.0f): wait for it to cool off", to200, weekly_rsi); rating = "WATCH"; no_plan = b;
    } else if(downtrend) { rating = "WATCH"; no_plan = "Still in a downtrend (under a falling 50 week average): wait for a weekly close over it"; }
    else if(score.v < s.min_score) { snprintf(b, sizeof b, "Score %.0f is under %.0f", score.v, s.min_score); rating = "WATCH"; no_plan = b; }
    else rating = to200 <= 1.15 ? "BUY" : "ACCUMULATE";

    std::vector<std::string> reasons;
    if(fund == fund) { std::string lr = fund_rating; for(auto &ch : lr) ch = (char)std::tolower((unsigned char)ch); snprintf(b, sizeof b, "fundamentals %.0f/100 (%s)", fund, lr.c_str()); reasons.push_back(b); }
    reasons.push_back(dd >= 0.03 ? pctf(dd, 0) + " under its 5 year high" : std::string("at its 5 year high"));
    snprintf(b, sizeof b, "%.2fx the 200 day average", to200); reasons.push_back(b);
    if(rs1y == rs1y) reasons.push_back("1y " + pctf(rs1y, 0, true) + " vs SPY");
    if(cagr == cagr) reasons.push_back("trend " + pctf(cagr, 0, true) + " a year");
    if(truthy(jget(f, "Toxic_Status")) && !toxic) {
      std::string t = py_str(f["Toxic_Status"]) + ": " + (truthy(jget(f, "Toxic_Reasons")) ? py_str(f["Toxic_Reasons"]) : "");
      size_t a = t.find_first_not_of(": "), e = t.find_last_not_of(": ");
      reasons.push_back(a == std::string::npos ? "" : t.substr(a, e - a + 1));
    }
    std::string rs;
    for(size_t i = 0; i < reasons.size(); i++) rs += (i ? "; " : "") + reasons[i];

    J cross;
    for(size_t back = 1; back < 11; back++)
      if(n > back + 1 && sma50[n - back] < sma200[n - back] && sma50[n - back - 1] >= sma200[n - back - 1]) { cross = (long long)back; break; }
    J week_time, week_close;
    if(!wk.day.empty()) { week_time = iso(close_at(wk.day.back())); week_close = wk.close.back(); }
    bool below_w50 = wk.day.size() >= 2 && w50 == w50 && wk.close.back() < w_sma50.back() && wk.close[wk.close.size() - 2] < w_sma50[w_sma50.size() - 2];
    double target = fnum0(jget(f, "Target_Mean"));
    double mcap = fnum0(jget(f, "Market_Cap"));

    J row = J::object();
    row["Product"] = ticker;
    row["Name"] = truthy(jget(f, "Company")) ? f["Company"] : truthy(jget(snap, "Name")) ? snap["Name"] : J("");
    row["Score"] = pyjson(score); row["Rating"] = rating; row["No_Plan"] = no_plan; row["Reasons"] = rs; row["Price"] = price; row["Close"] = close;
    row["Fund_Score"] = fund; row["Fund_Rating"] = fund_rating; row["Coverage"] = fnum0(jget(f, "Coverage"));
    row["Toxic_Status"] = truthy(jget(f, "Toxic_Status")) ? f["Toxic_Status"] : J("");
    row["Market_Cap"] = mcap == mcap ? J(mcap) : jget(snap, "Market_Cap");
    row["Forward_PE"] = fnum0(jget(f, "Forward_PE")); row["Target_Mean"] = target;
    row["Sector"] = truthy(jget(f, "Sector")) ? f["Sector"] : truthy(jget(snap, "Sector")) ? snap["Sector"] : J("");
    row["High_5Y"] = high5y; row["High_52W"] = high52w; row["From_High"] = from_high; row["To_SMA200"] = to200;
    row["SMA_200"] = sma200.back(); row["SMA_50"] = sma50.back(); row["Week_SMA_50"] = w50; row["Weekly_RSI"] = weekly_rsi;
    row["Change_1y"] = ret1y; row["RS_1y"] = rs1y; row["Trend_CAGR"] = cagr; row["Low_1y"] = low1y; row["Low_2y"] = low2y;
    row["Pool_Rank"] = jget(snap, "Pool_Rank");
    row["Fundamentals_Points"] = p_fund; row["Value_Points"] = p_high + p_avg; row["Health_Points"] = p_health; row["Bars"] = (long long)n;
    J last = J::object();
    last["time"] = iso(close_at(daily.day.back())); last["close"] = close; last["to200"] = close / sma200.back(); last["weekly_rsi"] = weekly_rsi;
    last["cross"] = cross; last["week_time"] = week_time; last["week_close"] = week_close; last["below_w50"] = below_w50; last["w50"] = w50;
    last["fund"] = fund; last["toxic"] = toxic;
    row["_last"] = last;
    return row;
  }

  Levels levels(const J &row, Ts now) override {
    double price = row["Price"].get<double>(), sma200 = row["SMA_200"].get<double>();
    double entry, low;
    int days;
    if(sv(row, "Rating") == "BUY") { entry = price; low = price * P("buy_zone_low"); days = s.buy_days; }
    else { entry = std::min(price, sma200 * P("accumulate_entry_sma200")); low = std::min(sma200 * P("accumulate_low_sma200"), entry * P("accumulate_low_entry")); days = s.accumulate_days; }
    double low1 = row["Low_1y"].get<double>(), low2 = row["Low_2y"].get<double>();
    double add1 = entry * P("add1_entry");
    if(entry * 0.75 <= low1 * 1.02 && low1 * 1.02 <= entry * 0.92) add1 = low1 * 1.02;
    double add2 = std::min(add1 * P("add2_add1"), entry * P("add2_entry"));
    if(entry * 0.6 <= low2 * 1.02 && low2 * 1.02 <= entry * 0.8 && low2 * 1.02 < add1 * 0.92) add2 = low2 * 1.02;
    double stop = add2 * P("stop_add2");
    double target = fnum0(jget(row, "Target_Mean"));
    double first = std::max(row["High_52W"].get<double>(), (target == target && target) ? target : 0.0);
    auto clampd = [](double x, double lo, double hi) { return std::max(lo, std::min(hi, x)); };
    double s1 = clampd(first, entry * P("sell1_min"), entry * P("sell1_max"));
    double s2 = std::max(s1 * P("sell2_sell1"), entry * P("sell2_min"));
    double s3 = std::max(s2 * P("sell3_sell2"), entry * P("sell3_min"));
    double cagr = fnum0(jget(row, "Trend_CAGR"));
    double pace = clampd(cagr == cagr ? cagr : 0.1, P("pace_min"), P("pace_max"));
    auto days_to = [&](double tp) { return std::log(tp / entry) / std::log(1 + pace) * 252; };
    int d1 = (int)clampd(days_to(s1), 40, 504);
    int d2 = (int)clampd(days_to(s2), d1 + 40, 756);
    int d3 = (int)clampd(days_to(s3), d2 + 60, s.max_hold_days - 20);
    Levels lv;
    lv.entry_low = low; lv.entry_high = entry; lv.entry_by = next_close(now, days); lv.entry_weight = P("entry_weight");
    lv.adds = {{"Average down 1", add1, P("add_weight")}, {"Average down 2", add2, P("add_weight")}};
    lv.stop = stop; lv.stop_rule = "weekly_close";
    lv.stop_text = "a weekly close (the week's last trading day, 16:00 ET) under it sells everything: the thesis is broken";
    lv.targets = {{"Sell 1", s1, P("sell1_part"), next_close(now, d1)}, {"Sell 2", s2, P("sell2_part"), next_close(now, d2)}, {"Sell 3", s3, P("sell3_part"), next_close(now, d3)}};
    lv.runner = "The last quarter rides until a SELL warning (2 weekly closes under the 50 week average after Sell 1, 1.8x the 200 day average, broken "
                "fundamentals) or the max hold.";
    lv.time_stop.reset(); lv.max_hold = next_close(now, s.max_hold_days);
    for(int i = 1; i < 5; i++) lv.reviews.push_back(next_close(now, s.review_days * i));
    lv.breakeven_after = nullptr; lv.cooldown_days = s.cooldown_days;
    lv.notes = {"Review the company after each quarterly report: the fundamentals score is checked every run."};
    lv.meta = J{{"fund", jget(row, "Fund_Score")}, {"pace", pace}};
    return lv;
  }

  std::vector<Warning> warnings(const J &row, const J *plan, const J &ctx, Ts now) override {
    (void)now;
    const J &x = row["_last"];
    Ts t = *parse(x["time"].get<std::string>());
    double c = x["close"].get<double>();
    bool sold_one = plan && any_hit(*plan);
    std::vector<Warning> out;
    auto add = [&](const std::string &code, const std::string &level, const std::string &text, std::optional<Ts> w = std::nullopt, std::optional<double> p = std::nullopt) {
      double pr = (p && *p) ? *p : c;                                   // price or c
      out.push_back({code, level, text, w ? *w : t, pr});
    };
    char b[256];
    if(truthy(x["below_w50"]) && !x["week_time"].is_null())
      add("below_w50", sold_one ? "SELL" : "TRIM", std::string("Two weekly closes under the 50 week average") + (sold_one ? ": sell the rest" : ": the long trend is turning down"),
          parse(x["week_time"].get<std::string>()), x["week_close"].get<double>());
    double to200 = x["to200"].get<double>();
    if(to200 >= P("warn_stretched_sell")) { snprintf(b, sizeof b, "%.2fx the 200 day average: a blow-off zone", to200); add("stretched", "SELL", b); }
    else if(to200 >= P("warn_stretched_trim")) { snprintf(b, sizeof b, "%.2fx the 200 day average: overheated, take some profit", to200); add("stretched", "TRIM", b); }
    double wr = fnum0(x["weekly_rsi"]);
    if(wr >= P("warn_weekly_rsi")) { snprintf(b, sizeof b, "Weekly RSI %.0f: overbought", wr); add("weekly_rsi", "TRIM", b); }
    if(truthy(x["cross"])) add("death_cross", "WATCH", "50 day average crossed under the 200 day average (death cross)");
    if(truthy(jget(x, "toxic"))) add("toxic", "SELL", "Toxic asset: a reverse split with severe financial distress or delisting risk");
    auto fund = num(jget(x, "fund"));
    std::optional<double> fund0;
    if(plan) fund0 = num(jget(jget(*plan, "meta"), "fund"));
    if(fund && *fund < P("warn_fund_floor")) { snprintf(b, sizeof b, "Fundamentals score fell to %.0f: the company no longer qualifies", *fund); add("fundamentals", "SELL", b); }
    else if(fund && fund0 && *fund0 - *fund >= P("warn_fund_drop_watch")) {
      double drop = *fund0 - *fund;
      snprintf(b, sizeof b, "Fundamentals score down %.0f points since the plan (%.0f to %.0f)", drop, *fund0, *fund);
      add("fundamentals", drop >= P("warn_fund_drop_trim") ? "TRIM" : "WATCH", b);
    }
    const J &spy = jget(ctx, "spy");
    if(spy.is_object() && !spy.empty() && truthy(jget(spy, "sma200")) && spy["close"].get<double>() < spy["sma200"].get<double>() && sv(row, "Product") != "SPY")
      add("market_weak", "WATCH", "SPY closed under its 200 day average: a weak market");
    return out;
  }

  std::vector<std::string> facts(const J &row) override {
    auto fund = num(jget(row, "Fund_Score"));
    auto frm = num(jget(row, "From_High"));
    auto to = num(jget(row, "To_SMA200"));
    char b[64];
    snprintf(b, sizeof b, "%.2fx the 200 day", (to && *to) ? *to : 0.0);
    return {fund ? "fundamentals " + fixed(*fund, 0) + "/100" : std::string("no fundamentals"), "cap " + big(jget(row, "Market_Cap")),
            hpct(frm ? J(-*frm) : J(), 0) + " under its 5y high", b, "1y vs SPY " + hpct(jget(row, "RS_1y"), 0, true)};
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
    return "<p class=\"osa-note\">" + esc(score_help) + " Rating: BUY (accumulate now), ACCUMULATE (a good company, but stretched: the zone waits near the "
           "200 day average), WATCH (limited data, overheated, a downtrend or a low score), AVOID (weak fundamentals or a toxic asset). Open the "
           "fundamentals report of a stock for every check. Warnings: SELL sells what is left now, TRIM takes some profit, WATCH is a heads up. After a "
           "stop or a sell signal a stock sits out for " + std::to_string(s.cooldown_days) + " days. Not financial advice.</p>";
  }
};

}  // namespace hold

#endif
