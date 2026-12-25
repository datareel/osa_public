// SPDX-License-Identifier: GPL-3.0-or-later
// tam_chart.h: the TAM report charts in C++ (cairo + pango through cpp/src/charts/chart_plot.h), the old OSA
// cpp/osa_tam_report/tam_chart.h ported unchanged (CHANGELOG A218): the five panel trend chart (price with SAR, VWAP,
// SMA 50 / 200, EMA 9 / 20, the trend shading, the forecast zone and projected path, the price targets, catalysts,
// earnings and the options implied move; MACD; RSI; ADX / +DI / -DI; the trend score; 15 x 17 inches at 110 dpi) and
// the options positioning chart (open interest and net gamma exposure by strike; 14 x 9 inches at 110 dpi).
// NOTICE: Rules based estimate from public market data. It is not financial advice.
#ifndef OSA_TAMR_TAM_CHART_H
#define OSA_TAMR_TAM_CHART_H

#include <cmath>
#include <string>
#include <tuple>
#include <vector>

#include "tam_analysis.h"

namespace osa::tamr::chart {

inline const char *SAR_UP = "#0ca30c", *SAR_DOWN = "#d03b3b", *VWAP_C = "#e6b800", *SMA_200 = "#000000", *SMA_50 = "#1f5fd6",
                  *EMA_9 = "#8c8c8c", *EMA_20 = "#b39ddb", *CLOSE = "#eb6834", *INK = "#0b0b0b", *MUTED = "#52514e", *GRID = "#e5e4df",
                  *LINE_1 = "#2a78d6", *LINE_2 = "#eb6834", *BULLISH = "#0ca30c", *BEARISH = "#d03b3b", *SIDEWAYS = "#a3a29c",
                  *BUY = "#0ca30c", *SELL = "#d03b3b", *STOP = "#000000", *PROJECTION = "#6250d6", *FUTURE = "#f1f0ed",
                  *CATALYST = "#6250d6", *EARNINGS = "#000000", *MOVE = "#2a78d6", *CALL_WALL = "#e87ba4", *PUT_WALL = "#1baf7a",
                  *SQUEEZE = "#d98c00", *CALLS = "#2a78d6", *PUTS = "#eb6834";

struct TrendInputs {
  std::string symbol, generated, interval = "1d";
  bool intraday = false;                  // bars shorter than a day: time stamps on the title and the time axis
  const Bars *b = nullptr;
  const Analysis *a = nullptr;
  J f;                                    // the forecast with the final action and the reason with the notes
  std::vector<std::tuple<std::string, double, std::string>> levels_extra;   // (name, price, color)
  std::string title_extra;
  const Frame *catalysts = nullptr;
  std::string next_earnings;              // 'YYYY-MM-DD HH:MM:SS' or ''
  J options;
  int plot_bars = 300, score_threshold = 3; double adx_threshold = 20;
  int future_bars = 1;                    // len(future)
};

// <SYM>_trend_<stamp>.png; false: not written
bool plot_trend_chart(const TrendInputs &in, const std::string &path);
// A238: what the gamma charts draw from the gamma by strike (both charts: the full one and the public one). A normal
// chain keeps the old OSA's window: every strike within 30% of the price. A thin chain (fewer than kThinActive strikes
// with open interest or gamma inside that window) draws every strike that has open interest or a nonzero GEX,
// wherever it is (one strike: a bar kOneStrikeWidth of its strike or the price). The x range covers every drawn bar,
// the price and the walls, padded 5% each side. The net GEX axis takes the unit of its largest bar ($M from a million,
// $K from a thousand, else $) so a small chain does not draw at 0.000001.
// A239: each bar's width is 0.8 x the gap to its nearest drawn neighbour (an edge bar: its one neighbour), at most
// 0.8 x the median spacing of the drawn strikes (a normal chain with even spacing: the old OSA's width, unchanged), and on
// a thin chain at most kThinWidthCap of the strike range; so no two bars overlap however uneven the strikes are.
// The header's call / put wording is the whole chain's (the analysis's Gamma_Concentration, the summary CSV's value),
// never one computed from the drawn strikes only; gamma_header_wording adds a note when the chart hides part of the
// chain's gamma (strikes outside the window carry at least kHiddenGammaNote of it) or the chain has no gamma at all.
constexpr size_t kThinActive = 4;
constexpr double kThinWidthCap = 0.2, kOneStrikeWidth = 0.1, kHiddenGammaNote = 0.01;
struct GammaPlot {
  bool thin = false;
  std::vector<size_t> rows;               // the by strike rows drawn
  std::vector<double> strikes, net;       // their strikes and net GEX in the axis unit (net = Net_GEX / scale)
  std::vector<double> widths;             // A239: each drawn bar's width
  std::vector<double> call_oi, put_oi;    // their open interest (the full chart's top panel; 0 when no column)
  double width = 1.0, xmin = 0, xmax = 1, ymin = 0, ymax = 1;   // the widest bar, the x limits, the net GEX y limits
  double scale = 1e6;
  std::string unit = "$M";                // "$M", "$K" or "$"
  double call_share = NAN;                // over the drawn strikes; NaN when they have no gamma
  std::string concentration = "n/a";      // the drawn strikes' wording: "call heavy", "put heavy", "balanced" or "n/a"
  // A239: the whole chain (every row of the gamma by strike)
  std::string chain_concentration = "n/a";   // the analysis's formula over every strike (lower case): its fallback
  bool chain_no_gamma = true;                // no strike has any call or put GEX
  double hidden_share = 0;                   // the share of the chain's |call GEX| + |put GEX| outside the drawn strikes
};
GammaPlot gamma_plot(const ByStrike &bs, double price, double call_wall, double put_wall);
// the net gamma axis label: "Net gamma exposure, calls - puts\n(<unit> per 1% move)"
std::string gamma_panel_label(const std::string &unit);
// A239: the header's gamma wording: the summary's Gamma_Concentration (gamma's, lower case; else the plot's
// chain_concentration) plus " (chart shows strikes within 30% of price)" when hidden_share >= kHiddenGammaNote, or
// " (no gamma in the chain)" when the chain has none (the analysis then says put heavy, as the old OSA's)
std::string gamma_header_wording(const GammaPlot &p, const J &gamma);

// <SYM>_gamma_<stamp>.png (false, nothing written, when there is no gamma by strike)
bool plot_gamma_chart(const std::string &symbol, const ByStrike &bs, double price, const J &gamma, const J &shortj, const std::string &generated,
                      const std::string &as_of, const std::string &path);

// A221: the derived-only options chart for the public upload, <SYM>_gamma_public_<stamp>.png (14 x 7 inches at
// 110 dpi): the net gamma exposure by strike, the price, the call and put walls and the gamma / short squeeze
// verdicts (risk and score). No vendor raw number: no call / put open interest bars, no short % of float, no days to
// cover, no short interest pattern. The full chart above stays as it is for local and private use.
// gamma_public_text: every text the public chart draws (the tests read it; the chart draws only these).
struct GammaPublicText {
  std::string title, panel_label, x_label, footer;
  std::vector<std::string> legend;
};
// plot: the drawn data (its unit and its concentration wording); none: $M and the analysis's Gamma_Concentration
GammaPublicText gamma_public_text(const std::string &symbol, double price, const J &gamma, const J &shortj, const std::string &generated,
                                  const std::string &as_of, const GammaPlot *plot = nullptr);
// false, nothing written, when there is no gamma by strike
bool plot_gamma_public_chart(const std::string &symbol, const ByStrike &bs, double price, const J &gamma, const J &shortj,
                             const std::string &generated, const std::string &as_of, const std::string &path);

}  // namespace osa::tamr::chart

#endif
