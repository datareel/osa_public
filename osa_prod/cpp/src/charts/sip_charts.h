// SPDX-License-Identifier: GPL-3.0-or-later
// sip_charts.h: the SIP per-ticker charts (docs/sip_charts.md), a port of the old OSA's per-pick charts, drawn by the
// SIP plan run (`osa_services sip run --charts`) from the run's own plan rows and 5 minute bars (no other input, no
// network). Under the run's data root, at the paths the /stocks/sip page reads:
//
//   screeners/sip/reports/charts/<T>_intraday[_pre|_post].png        the card chart (the plan's Chart column)
//   screeners/sip/reports/charts/<T>_intraday[_pre|_post]_full.png   the enlarged chart (+ MACD, StochRSI, ADX)
//   screeners/sip/reports/charts/<T>_plan_<pre|regular|post|blended>_public.png   the plan in % from the start
//   screeners/sip/reports/archive/charts/<T>_intraday_<stamp>.png     the dated copy of the card chart
//
// One entry per plan (D20): the plan's add level is not traded by osa_prod, so no chart draws an ADD / Add line. Every
// other level the old OSA drew is drawn the same way (start / BUY, STOP, targets 1-4, the session VWAP, EMA 9 / 20,
// the windows). The dated copies are removed by chart_retention.h.
#ifndef OSA_SIP_CHARTS_H
#define OSA_SIP_CHARTS_H

#include <string>
#include <vector>

#include "sip_daytrade.h"

namespace osa::charts {

// A level line as drawn: its PNG row (0 = top row) and color, for the tests and the docs
struct LevelLine {
  std::string name;         // BUY, STOP, T1..T4 (intraday); Start, Stop, Sell T1..T3, Peak T4 (plan)
  double value = 0;         // the price (intraday) or % from the start price (plan)
  double row = 0;           // PNG row of the line's centre, from the top
  std::string color;        // #rrggbb
};
struct ChartInfo {
  int width = 0, height = 0;          // the PNG's size
  double plot_x0 = 0, plot_x1 = 0;    // the plot area's columns
  std::vector<LevelLine> levels;      // the lines inside the plot area
};

// One pick's two intraday charts. all = its bars (several days), day = the session's ET yyyymmdd, phase = "" | pre |
// post, now_minute = the run's ET minute when it is the session's day (-1: none). false when nothing was drawn.
bool trade_chart(const sip::Row &row, const sip::Frame &all, int day, const std::string &phase, const std::string &small_path,
                 const std::string &full_path, double dpi = 110, int now_minute = -1, ChartInfo *small_info = nullptr);

// One pick's plan on its session's axis, in % from the start price (no price in it): phase pre | regular | post
bool plan_chart(const sip::Row &row, const std::string &path, const std::string &phase, int now_minute, double dpi = 110,
                ChartInfo *info = nullptr);

struct DrawOptions {
  double dpi = 110;
  bool archive = true;      // the dated copy of each card chart
  bool plan = true;         // the plan charts
  bool click_map = true;    // a summary timeline's click map (var/internal/..., sip_timelines.h)
};
struct DrawResult {
  std::vector<std::string> files;     // written, relative to the data root
  int intraday = 0, plan = 0, failed = 0;
};

// the old OSA's write_daytrade_charts, per pick: each row with bars gets its two intraday charts and its Chart field
// (phase "" = the day list, pre / post = that session's list); the dated copy when opt.archive
void write_intraday_charts(const std::string &data_root, const std::vector<sip::Row *> &rows, const sip::Pool &P,
                           const sip::Clock &c, const std::string &stamp, const std::string &phase, const DrawOptions &opt,
                           DrawResult &out);
// the old OSA's public plan charts: list = pre | regular | post (a session list) or blended (the day list, day axis)
void write_plan_charts(const std::string &data_root, const std::vector<sip::Row> &rows, const std::string &list,
                       const sip::Clock &c, const DrawOptions &opt, DrawResult &out);

// The chart folders under a data root
std::string charts_dir(const std::string &data_root);           // <root>/screeners/sip/reports/charts
std::string archive_charts_dir(const std::string &data_root);   // <root>/screeners/sip/reports/archive/charts

}  // namespace osa::charts

#endif
