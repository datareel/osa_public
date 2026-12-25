// SPDX-License-Identifier: GPL-3.0-or-later
// tam_watchlist.h: the technical report's watch list pages (A431; the old OSA's osa_tam_watchlists.sh step 3 and
// tam_watchlist.h): for each watch list profiles/<user>/watchlists/**/*.txt of the output root a page of its tickers,
// profiles/<user>/reports/<list>.{html,inc.html}, and one index.{html,inc.html} a user with every list's targets.
// Local pages: automate/osa_upload.sh never sends them (they show the vendor's short % of float).
#ifndef OSA_TAMR_TAM_WATCHLIST_H
#define OSA_TAMR_TAM_WATCHLIST_H

#include <string>
#include <vector>

#include "tam_analysis.h"

namespace osa::tamr {

struct WatchListFile {
  std::string user, name;             // name: its "# NAME:" line, else the file name
  std::string stem;                   // the page's name: the path under watchlists/, "/" as "_"
  std::vector<std::string> tickers;   // in file order, each once
};
// Every watch list under <profiles>/*/watchlists by the old OSA's rules (tam_inputs.h watchlist_tickers), a list with no
// ticker left out
std::vector<WatchListFile> read_watchlists(const std::string &profiles_dir, std::vector<std::string> *log = nullptr);

// Writes the pages of every list from all_stocks_summary.csv under out_root. The files written; a failure is logged
// and the others go on
std::vector<std::string> write_watchlist_pages(const std::string &out_root, const std::vector<WatchListFile> &lists, const std::string &generated,
                                               const std::string &run_info, const LogFn &log);

}  // namespace osa::tamr

#endif
