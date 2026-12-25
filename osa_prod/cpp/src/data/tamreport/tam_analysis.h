// SPDX-License-Identifier: GPL-3.0-or-later
// tam_analysis.h: the TAM technical report of one ticker (the old OSA cpp/osa_tam_report: tam_ind.h, tam_analyze.h, the
// computing half of tam_data.h and tam_run.h analyze_ticker / write_summary; the port of osa_tam's indicators,
// forecast, options, squeeze and scoring); the pages and charts (A218) are tam_render.h and tam_chart.h:
//   the indicators, trend votes and trend runs on pandas' own arithmetic (Kahan rolling sums, ewm with pandas' alpha,
//   numpy and Python rounding), the forecast and targets, the option contracts' Unusual / Gamma / GEX, the options
//   summary and confirmation, the gamma squeeze check and gamma by strike, the short interest check, the
//   squeeze-adjusted action and the bullish score.
// Files (the old OSA's names and columns, under the output root):
//   all_stocks/<SYM>/<SYM>_bars_<stamp>.csv              every bar: Date, Time, Timezone, OHLCV, indicators, votes,
//                                                        trend (OOA's AI trader reads Date / Close / RSI_14 / SMA_*,
//                                                        osa_prod's hold plans Date / OHLCV)
//   all_stocks/<SYM>/<SYM>_options_<stamp>.csv           the option contracts (OOA's open interest import reads
//                                                        contractSymbol, openInterest)
//   all_stocks/<SYM>/<SYM>_summary_<stamp>.csv           the ticker's one summary row
//   all_stocks/<SYM>/<SYM>_gamma_by_strike_<stamp>.csv, <SYM>_catalysts_<stamp>.csv
//   all_stocks/summary_reports/all_stocks_summary_<stamp>.csv and all_stocks_summary.csv (merged, ranked; the
//                                                        website's TAM / FAM top 10 data and osa_prod's hold models read it)
//   all_stocks/<SYM>/<SYM>.inc.html, <SYM>.html, <SYM>_report_<stamp>.html, <SYM>_trend_<stamp>.png,
//   <SYM>_gamma_<stamp>.png                              the ticker report (A218; Settings::charts false: no PNGs)
//   all_stocks/summary_reports/all_stocks_summary.inc.html, all_stocks_summary.html, all_stocks/css/osa_trend.css
// Public files: the frames pass storage.public_frame as the old OSA's (news columns and News rows left out).
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.
#ifndef OSA_TAMR_TAM_ANALYSIS_H
#define OSA_TAMR_TAM_ANALYSIS_H

#include <functional>
#include <string>
#include <vector>

#include "tam_frame.h"

namespace osa::tamr {

using Col = std::vector<double>;
using LogFn = std::function<void(const std::string &, const std::string &)>;   // (level, message)

struct Settings {
  std::string interval = "1d", period;
  double adx_threshold = 20.0;
  int score_threshold = 3, confirm_bars = 3, fresh_bars = 5, horizon = 5;
  int plot_bars = 300;    // the trend chart's bars
  bool charts = true;     // the PNG charts (the old OSA's --no-charts: false)
  int option_days = 45, max_expirations = 6, unusual_volume = 500;
  double bullish_pc = 0.7, bearish_pc = 1.0;
  int near_days = 14;
  double rate = 0.04;
  int news_days = 7, analyst_days = 30, min_bars = 60, keep_runs = 10;
  bool intraday() const;
  std::string history_period() const;   // 5y daily, 60d intraday, 7d of 1m, or period
};

// the bars of one ticker: index 'YYYY-MM-DD HH:MM:SS', tz '' = naive
struct Bars {
  std::vector<std::string> index;
  std::string tz;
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
Analysis calculate(const Bars &b, const Settings &s);

// a frame with numpy dtype names (the option contracts as yfinance's option_chain gives them)
struct Raw {
  std::vector<std::string> cols, dtypes;
  std::vector<std::vector<J>> rows;
  bool empty() const { return rows.empty(); }
  int ci(const std::string &c) const;
};
// pd.concat(frames, ignore_index=True)
Raw concat_raw(const std::vector<Raw> &frames);

// What one ticker's report is made from (the data half of the old OSA's tam_data.h ticker_data)
struct TickerData {
  std::string symbol;
  Bars bars;
  // the option chains of the expirations within option_days (at most max_expirations), each "calls" / "puts" frame
  // with yfinance's columns; expirations "YYYY-MM-DD" in order
  std::vector<std::string> expirations;
  std::vector<std::pair<Raw, Raw>> chains;    // per expiration: (calls, puts)
  std::string options_error;                  // "" = the chains were read
  std::string today;                          // the run's local day "YYYY-MM-DD"
  Frame catalysts;                            // Number, Timestamp, Type, Tags, Detail, Source, URL
  std::string next_earnings;                  // "" = none; "YYYY-MM-DD HH:MM:SS"
  J info = J::object();                       // ticker_serve's info: {key: {"t": type, "v": value}}
};
Frame empty_catalysts();
// A430: the web host's copy of the frame: without the analysts' grades (the vendor's rows as received)
Frame public_catalysts(const Frame &f);

struct Report {
  J row;                                      // the summary row
  std::vector<std::string> files;             // written
  std::string error;                          // "" = written
};
// pipeline.analyze_ticker: the analysis and the CSV files under root (the output root)
Report analyze_ticker(const TickerData &d, const Settings &s, const fs::path &root, const std::string &generated, const std::string &stamp,
                      const LogFn &log);
// pipeline.write_summary: this run's CSV (most bullish first), the merged all_stocks_summary.csv, its public copy
// all_stocks_summary_public.csv (A224) and its page (all_stocks_summary.inc.html, .html; A218); the files written
std::vector<std::string> write_summary(const fs::path &root, const std::vector<J> &rows, const std::string &stamp, const std::string &generated,
                                       int keep_runs, bool replace, const LogFn &log);
// A224: the columns of all_stocks_summary.csv that are the vendor's values as received (short interest, float,
// open interest and its ratio, the short interest report date); never in the public copy
const std::vector<std::string> &summary_vendor_columns();
// A224: all_stocks_summary_public.csv, the copy the web host gets (automate/osa_upload.sh tam_summary sends it as
// all_stocks_summary.csv): without summary_vendor_columns(), the passed-check lists without a check that names short %
// of float, days to cover or open interest, Latest_Catalyst only when a calendar fact (next earnings, earnings,
// ex-dividend; else empty, as the site's own rule). Every other column (OSA's scores, levels, indicators, verdicts, the
// options ratios and gamma OSA computes, the short interest change OSA computes) is kept, values unchanged
Frame summary_public_frame(const Frame &summary);
// the stylesheet the pages link (all_stocks/css/osa_trend.css), written at the start of a run as the old OSA does
bool write_stylesheet(const fs::path &root);

// gamma by strike (the gamma_by_strike CSV and the options positioning chart)
struct ByStrike {
  std::vector<std::string> cols;
  std::vector<std::vector<J>> rows;
  bool empty() const { return rows.empty(); }
};
// A238: the gamma concentration wording from the call share of the gamma exposure, call / (call - put) (Put_GEX is
// negative: a put's GEX is -gamma * OI * 100 * price^2 * 1%): "Call heavy" at >= 0.6, "Put heavy" at <= 0.4, else
// "Balanced". The analysis (Gamma_Concentration) and the gamma charts' headers both use it.
std::string gamma_concentration(double call_share);
// A234: the Black-Scholes price of a European call / put (no dividend, q = 0; spot, strike, years, volatility and the
// rate Settings::rate as bs_gamma takes them); NaN on an input that is not positive
double bs_price(double spot, double strike, double years, double iv, double rate, bool call);
// A234: the implied volatility OSA computes when the vendor gives none: the volatility in [kIvMin, kIvMax] whose
// bs_price is price, by bisection (the price rises with the volatility); NaN when there is none (a price under the
// kIvMin price, e.g. under the intrinsic value, or over the kIvMax price) or an input is not positive
constexpr double kIvMin = 0.01, kIvMax = 5.0;
double implied_vol(double price, double spot, double strike, double years, double rate, bool call);
// A234: the years to an expiration as the gamma counts them: whole days from today / 365, at least 1 / 365
double option_years(const std::string &today, const std::string &expiration);
// the bar times after the last bar (the forecast's and the trend chart's future axis)
std::vector<std::string> future_bar_index(const std::vector<std::string> &index, int bars, const std::string &interval, bool intraday);
// storage.is_public: no archive / proc / var part
bool is_public_path(const fs::path &p);

// the frame written as the old OSA's atomic_write_csv writes it (the public frame for a public path)
bool write_csv(const Frame &f, const fs::path &path);

}  // namespace osa::tamr

#endif
