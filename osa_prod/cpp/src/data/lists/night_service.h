// SPDX-License-Identifier: GPL-3.0-or-later
// night_service.h: one overnight list run (docs/lists.md "Overnight list"). Reads the old OSA's hot list and the
// evening's after-hours lists read-only; writes only under $OSA_PROD_DATA: the public files into the staging root
// (screeners/sip/reports/..., var/internal/..., all_stocks/osa_sip_night_list_last_update.txt), each run's public CSV
// into screeners/sip/reports/archive/ (30 days, D50), the full CSV and tonight's quote history into lists/night/,
// and lists/status/night.json.
#ifndef OSA_LISTS_NIGHT_SERVICE_H
#define OSA_LISTS_NIGHT_SERVICE_H

#include <string>

#include "types.h"

namespace osa::lists::night {

struct NightOptions {
  std::string prod_data, osa_data, staging;
  std::string recorded;     // the old OSA's sip_daytrade_top10_night_full.csv: the recorded planner
  std::string hot_list;     // default <osa_data>/news/hot/hot_list.json
  std::string reports;      // default <osa_data>/screeners/sip/reports (the evening's after-hours lists)
  bool force = false;       // run outside the night too
  Ts now = 0;
};

struct NightResult {
  int rc = 0;               // 0 written (or outside the night), 1 failed, 2 refused (no planner)
  std::string message;
  size_t rows = 0;
};

NightResult run(const NightOptions &o);

std::string public_csv_path(const std::string &staging);
std::string html_path(const std::string &staging);
std::string stamp_path(const std::string &staging);
std::string night_dir(const std::string &prod_data);   // $OSA_PROD_DATA/lists/night
// D50: each run's public CSV is archived (archive_name, night_list.h) here, kept 30 days
std::string archive_dir(const std::string &staging);   // <staging>/screeners/sip/reports/archive
std::string chart_path(const std::string &staging);    // the night chart; its <img> is shown only when it exists

}  // namespace osa::lists::night

#endif
