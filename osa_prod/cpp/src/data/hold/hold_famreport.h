// SPDX-License-Identifier: GPL-3.0-or-later
// hold_famreport.h: the FAM company reports and the fundamentals summary (the old OSA cpp/osa_fam_report/fam_report.h
// after_run, run by the FAM full run after its plans): from the old OSA's fundamentals cache (any age) each stock's
// fam/<T>/<T>.inc.html, <T>.html, the per-run report page and its fundamentals / checks / toxic CSV files, then
// fam/summary_reports/fam_summary.{inc.html,html,csv} of the top 10 and open plan stocks. The CSV files as pandas
// writes them (column types, DataFrame.round(6), the public frame); byte for byte the old OSA's.
#ifndef OSA_HDATA_HOLD_FAMREPORT_H
#define OSA_HDATA_HOLD_FAMREPORT_H

#include <filesystem>
#include <functional>
#include <map>
#include <set>
#include <string>
#include <vector>

#include "hold_py.h"

namespace osa::hdata::famr {

// writes one file (the run's writer: atomic, under the output root, the public text check)
using Writer = std::function<void(const std::filesystem::path &, const std::string &)>;

// a pandas frame: columns in first-seen order, a type per column
enum class Kind { OBJ, INT, FLT, BOOL };
struct Frame {
  std::vector<std::string> cols;
  std::vector<Kind> kind;
  std::vector<J> rows;
  int index(const std::string &c) const;
};
Frame frame_of(const std::vector<J> &records);
Frame round_numbers(Frame f, int d);
std::string to_csv(const Frame &f);
Frame public_frame(const Frame &f);

// osa: A219's OSA calc column + card. pub (A224): the web host's copy (<T>_public.inc.html, with osa
// <T>_osa_public.inc.html): no Value column in the check and toxic signal tables and no Key numbers card (the company
// data as received); OSA's points, verdicts, OSA calc column and key numbers stay
std::string render_ticker_page(const J &row, const J &checks, const J &signals, bool osa_columns = false, bool pub = false);
Frame merge_summary(const std::vector<J> &rows);
// pub (A224): fam_summary_public.inc.html: the vendor columns become OSA's own calculations (OSA_*) when the rows carry
// them, else they go; no analyst target upside
std::string render_summary_page(const Frame &summary, const std::string &generated, bool pub = false);
// A224: a column of fam_summary_public.csv (the web host's fam_summary.csv): OSA's scores, rating, coverage, toxic
// verdicts, flags, the company's name and classification, the price, OSA's own calculations (OSA_*, never a hidden
// analyst value); never a vendor ratio, estimate, target, count or short interest value
bool public_summary_column(const std::string &column);
Frame summary_public_frame(const Frame &summary);

// every stock's company report (tickers with a cache entry that has a row), then the summary of the pub stocks;
// returns the summary's row count. funds: ticker -> the cache entry ({row, checks, signals}).
int after_run(const std::filesystem::path &out_root, const std::vector<std::string> &tickers, const std::map<std::string, J> &funds,
              const std::set<std::string> &pub, const std::string &stamp, const std::string &generated, int keep_runs, const Writer &write,
              const std::function<void(const std::string &)> &warn);

}  // namespace osa::hdata::famr

#endif
