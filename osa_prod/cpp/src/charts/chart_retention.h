// SPDX-License-Identifier: GPL-3.0-or-later
// chart_retention.h: the SIP chart settings ($OSA_PROD_DATA/etc/charts.json) and the retention rule that keeps the
// website's chart folders small (docs/sip_charts.md). Two folders under a data root, nothing else:
//
//   screeners/sip/reports/archive/charts   the dated copies <name>_<YYYYMMDD>_<HHMMSS>.png: removed when the date in
//                                          the name is more than retention_days days before today (US Eastern)
//   screeners/sip/reports/charts           the per-ticker charts (redrawn each run, one set a ticker): removed when
//                                          not redrawn for retention_days days (file time), i.e. a ticker that left
//                                          the lists
//
// Only regular *.png files whose names are chart names ([A-Za-z0-9_.-]) are touched; links, folders and any other
// file are left alone. A chart folder that is a link, or that resolves outside the data root, refuses the run.
#ifndef OSA_CHART_RETENTION_H
#define OSA_CHART_RETENTION_H

#include <string>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa::charts {

struct ChartsConfig {
  long retention_days = 7;   // 1..90
  bool archive_copies = true;
  bool plan_charts = true;
  double dpi = 110;          // 72..220 (the card PNG is 5.4 x 4.2 in at 2x this)
};
// Typed: unknown keys, wrong kinds and out-of-range values are refused with the reason (nothing applied)
bool parse_charts_config(const J &obj, ChartsConfig &out, std::string &why);
// $prod_data/etc/charts.json, read at every run (a change applies at the next run, no restart); a missing file = defaults
bool load_charts_config(const std::string &prod_data, ChartsConfig &out, std::string &why);

struct PruneResult {
  bool ok = false;
  std::string error;                  // why nothing was removed (ok false)
  std::vector<std::string> removed;   // relative to the data root (or the ones a dry run would remove)
  long long bytes = 0;                // their size
  size_t kept = 0;                    // chart files left
};
// Remove the chart files older than `days` under data_root's two chart folders. now = epoch seconds.
PruneResult prune_charts(const std::string &data_root, long days, Ts now, bool dry_run);

}  // namespace osa::charts

#endif
