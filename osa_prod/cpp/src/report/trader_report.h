// SPDX-License-Identifier: GPL-3.0-or-later
// trader_report.h: `osa report trader`, the old OSA's `osa_trader.sh report` (cpp/osa_trader/report.h write()), every file
// of the SIP trader page beside the page itself (CHANGELOG A71; docs/reports.md "The trader page files"):
//
//   <name>.inc.html          the page (the same text `osa export site` writes: build_trader_page, site_export.h)
//   <name>_public.inc.html   the open website's copy: no held positions or open orders, the trades without shares,
//                            costs, prices, entry and exits (OSA_PUBLIC_FRAGMENTS=off leaves it out, as the old OSA)
//   <name>.html              the standalone page (the old OSA's standalone_page around the fragment)
//   <name>_trades.csv        one row per round trip (the old OSA's TRADE_TABLE columns), pandas CSV
//   <name>_days.csv          one row per trading day (DAY_TABLE columns)
//   <name>.json              the headline numbers (json.dumps(head, indent=1)): the site's data status page
//
// <name> is sip_trader for mode paper (the cron job's mode) and sip_trader_<mode> otherwise (dry_run). The CSV files
// are written as the old OSA's write_csv_twin does: the whole table to var/internal/screeners/sip/trader/, the public
// scrub of it to screeners/sip/trader/. Everything goes under the output root (or --out ROOT); a file whose text has
// not changed is not rewritten.
#ifndef OSA_TRADER_REPORT_H
#define OSA_TRADER_REPORT_H

#include <string>
#include <vector>

#include "types.h"

namespace osa {

struct TraderReportOptions {
  std::string prod_data;
  std::string mode = "paper";   // paper | dry_run (the old OSA's two report modes; the name of the files)
  std::string core;             // empty: the registry's production core
  std::string root;             // empty: the output root (read_output_root)
  Ts now = 0;
  bool public_copy = true;      // OSA_PUBLIC_FRAGMENTS
  std::string kill;             // the headline's "kill": empty = "clear", else why trading is stopped (osa broker halt)
};

struct TraderReportResult {
  bool ok = false;
  std::string core, dir, error;
  std::vector<std::string> written;   // the files whose text changed
  int days = 0, trades = 0;
  double net = 0;
};

std::string trader_report_name(const std::string &mode);   // sip_trader | sip_trader_<mode>
TraderReportResult write_trader_report(const TraderReportOptions &o);

}  // namespace osa

#endif
