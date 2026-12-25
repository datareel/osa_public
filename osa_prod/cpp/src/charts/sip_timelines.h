// SPDX-License-Identifier: GPL-3.0-or-later
// sip_timelines.h: the SIP lists' summary timelines (docs/sip_charts.md), a port of the old OSA's
// cpp/osa_sip_run/sip_run_charts.h summary_timeline / session_timeline and cpp/osa_sip_jobs/night_chart.h, on osa_prod's
// chart_plot.h. One row per pick, under the run's data root at the paths the /stocks/sip page reads:
//
//   screeners/sip/reports/charts/sip_daytrade_summary.png                the day list across 4a-8p (the report)
//   screeners/sip/reports/charts/sip_daytrade_summary_<pre|regular|post>.png   a session list on its own hours
//   screeners/sip/reports/charts/sip_daytrade_summary_night.png          the overnight list (a price ladder per pick)
//   screeners/sip/reports/archive/charts/<stem>_<stamp>.png              the dated copy
//   var/internal/screeners/sip/reports/charts/<stem>.json                a session / night chart's click map (never
//                                                                        published)
//
// Same layout, texts and colours as the old OSA; the PNG bytes may differ. The timelines draw the start (buy) and
// Target 1 (sell) levels and, overnight, the stop: the old OSA's timelines draw no add level, so the one-entry form
// (D20) and the old OSA's form draw the same picture.
#ifndef OSA_SIP_TIMELINES_H
#define OSA_SIP_TIMELINES_H

#include <string>
#include <vector>

#include "sip_charts.h"

namespace osa::charts {

// What a timeline drew, for the tests: the PNG's size, its rows (top first) and the labelled levels
struct TimelineInfo {
  int width = 0, height = 0;
  std::vector<std::string> tickers;            // top row first
  std::vector<std::string> labels;             // every level label ("buy\n1.23", "sell\n1.40", "stop\n0.98", "T1\n...")
  int window_bars = 0;                         // learned-window bars drawn (entry / peak / bounce, buy / sell)
  int span_bars = 0;                           // pre-market / after-hours context bars (the day summary)
  int ladders = 0;                             // overnight price ladders
  std::vector<std::string> legend;
  std::string title;
};

// the day list across 4a-8p; P: the run's bars (the pre-market / after-hours context bars), nullptr when none
bool summary_timeline(const std::vector<sip::Row> &rows, const sip::Pool *P, const std::string &path,
                      const sip::Clock &c, double dpi = 110, TimelineInfo *info = nullptr);
// one session list (phase pre | regular | post) on its own hours, + its click map at json_path ("" = none)
bool session_timeline(const std::vector<sip::Row> &rows, const std::string &path, const std::string &json_path,
                      const sip::Clock &c, const std::string &phase, double dpi = 110, TimelineInfo *info = nullptr);
// the overnight list: rows from night_chart_rows; + its click map at json_path ("" = none)
bool night_timeline(const std::vector<sip::Row> &rows, const std::string &path, const std::string &json_path,
                    const sip::Clock &c, double dpi = 110, TimelineInfo *info = nullptr);
// the old OSA night_list.chart's rows: the move since 8 PM from tonight's quote history ({"quotes": {T: {"q","base"}}}),
// the levels text and the trend of the drift; with no history the list's own Session_Move
std::vector<sip::Row> night_chart_rows(const std::vector<sip::Row> &rows, const std::vector<sip::json> &history);

// the old OSA write_daytrade_charts' summary step: phase "" = the day list (sip_daytrade_summary.png), pre | regular |
// post = that session's list, night = the overnight list (rows from night_chart_rows). Writes the chart, its dated
// copy (opt.archive, when stamp is set) and a session / night chart's click map; files relative to data_root.
bool write_summary_chart(const std::string &data_root, const std::vector<sip::Row> &rows, const sip::Pool *P,
                         const sip::Clock &c, const std::string &stamp, const std::string &phase, const DrawOptions &opt,
                         DrawResult &out, TimelineInfo *info = nullptr);
std::string summary_chart_name(const std::string &phase);    // sip_daytrade_summary[_<phase>].png

}  // namespace osa::charts

#endif
