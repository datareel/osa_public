// SPDX-License-Identifier: GPL-3.0-or-later
// sip_pages.h: the SIP site pages (docs/sip_pages.md), the files the website's /stocks/sip/ page includes:
//
//   screeners/sip/reports/sip_report.inc.html             the Blended tab (the day list + every analyzed stock)
//   screeners/sip/reports/sip_daytrade_<phase>.inc.html   the Pre-market / Day / After-hours top 10 tabs
//   screeners/sip/reports/sip_daytrade_night.inc.html     the Overnight top 10 tab (written by `lists night build`;
//                                                         here only in the published-lists form below)
//   screeners/sip/reports/sip_movers_<phase>.inc.html     the gainers tabs
//   screeners/sip/reports/sip_report.html, archive/sip_report_<stamp>.html, screeners/sip/css/osa_sip.css,
//   screeners/sip/watchlists/sip_daytrade_top10.txt       the old OSA's other run pages (the stand-alone report, the
//                                                         site's status page, the old OSA's fetcher)
//
// Two ways in, one renderer (sip_html.h, the old OSA's text and number formats byte for byte):
//
//  * write_run_pages: from a run's own rows (`osa_services sip run`, `sip gather --run`), exactly as the old OSA's run
//    writes them after its CSV files (its "html" stage). Byte-equal with the old OSA for the same run.
//  * render_published: from the lists a run already published (its CSV files and archive copies), for the website
//    preview of the old OSA's lists of today (`osa_services sip pages`; D60: no replay, the plan is never re-run). The day
//    and session cards, the gainers tables and the overnight table are byte-equal with the old OSA's fragments of the
//    same run. The "Every analyzed stock" table's sort keys (data-v) carry the published CSV's 4 decimals instead of
//    the run's full precision (sip_candidates.csv is rounded); its shown text is the same.
//
// legacy (etc/sip_plan.json legacy_columns): true = the old OSA's pages; false = the one-entry form (sip_html.h).
#ifndef OSA_SIP_PAGES_H
#define OSA_SIP_PAGES_H

#include <cstdint>
#include <string>
#include <vector>

#include "sip_csv.h"
#include "sip_rows.h"

namespace osa::sip::pages {

// ---- the run's pages ----
struct RunPages {
  std::string stamp;          // the run stamp, YYYYMMDD_HHMMSS (US Eastern)
  std::string generated;      // "YYYY-MM-DD HH:MM:SS" (the run's time, US Eastern)
  int64_t epoch = 0;          // the run's time, UTC seconds (the fragments' run stamp)
  std::string phase;          // pre | regular | post
  bool has_session = false;   // the session list exists (sip_daytrade_<phase>.inc.html)
  std::vector<Row> keep;      // the day list (as published: single_entry applied when !legacy)
  std::vector<Row> sess;      // the session list
  std::vector<Row> results;   // every analyzed stock, in the run's order (results_rows)
  std::vector<Row> movers;    // the gainers frame's records (unrounded)
  bool movers_ah_volume = false;
  int session_day = 0;        // the day list's session day (YYYYMMDD) and label ('today' / 'next session')
  std::string label;
  std::string note;           // "<n> stocks pre-screened from <feed>, <m> analyzed"
  json regime;                // the market regime the run recorded (null: no badge)
  bool legacy = true;
  bool archive = true;        // the archive copy of the report page (and the watch list's archive)
  int keep_runs = 10;
};
// the old OSA's report note from the run's universe (its size and its first row's Source) and the analyzed count
std::string report_note(size_t universe_rows, const std::string &first_source, size_t analyzed);
// Writes the pages under data_root; the files written (relative to data_root) are appended to files. false when a
// write failed.
bool write_run_pages(const std::string &data_root, const RunPages &p, std::vector<std::string> &files);

// ---- the published lists ----
// One row of a published list CSV as the run held it: True / False as booleans, whole numbers as int, numbers as
// float, an empty field as None; the "; "-joined lists (Warnings, Exit_Rules, Sessions) as lists; and the timing
// windows' minutes (Entry_Window_Min, ..., PM_ / AH_Buy_Window_Min, ...) read back from their "h:mm AM–h:mm PM" text.
std::vector<Row> rows_from_list_csv(const std::string &text);
// TAM_Report as the old OSA's inputs gather sets it: all_stocks/<T>/<T>.html when that page exists under data_root
void set_tam_reports(std::vector<Row> &rows, const std::string &data_root);

// "YYYYMMDD_HHMMSS" (US Eastern) -> UTC seconds; false when it is not a stamp
bool stamp_epoch(const std::string &stamp, int64_t &out);
// "YYYYMMDD_HHMMSS" -> "YYYY-MM-DD HH:MM:SS"
std::string stamp_generated(const std::string &stamp);
// The run stamp of a published file: the newest run (its archive copies under reports/archive and archive/history,
// named <list>_<stamp>.csv) that started at or before the file was written. "" when none.
std::string published_stamp(const std::string &reports_dir, const std::string &file, const std::string &list_prefix);

struct PublishedOptions {
  std::string from;     // the data root the lists were published under (read only)
  std::string out;      // the data root the pages go to
  bool legacy = true;
  std::string regime;   // the market regime file for the report's badge ("" = <from>/var/market_regime/regime.json)
  // tests: the run stamps (else published_stamp); "" = find it
  std::string stamp_report, stamp_pre, stamp_regular, stamp_post, stamp_night;
  // the summary timelines (charts/sip_daytrade_summary[_<pre|regular|post|night>].png, sip_timelines.h) drawn from
  // the published lists at their run's time: no dated copy, no click map; the day summary has no pre-market / after
  // hours context bars (the lists carry no bars), the overnight one reads <from>'s tonight quote history if any
  bool charts = true;
  double dpi = 110;
};
struct PublishedResult {
  std::vector<std::string> files;     // written, relative to out
  std::vector<std::string> missing;   // the lists not published (no page written for them)
  std::vector<std::string> errors;
  int charts = 0;                     // summary timelines drawn
};
// Renders every page whose list is published under from: the report, the session lists (pre, regular, post), the
// overnight list and the gainers lists, each with the run stamp of the run that published it.
PublishedResult render_published(const PublishedOptions &o);

// The single pages, from a list's published text (the tests, and render_published)
std::string session_page(const std::string &list_csv, const std::string &phase, const std::string &stamp, bool legacy,
                         const std::string &tam_root = "");
std::string movers_page(const std::string &movers_csv, const std::string &phase, const std::string &stamp);
std::string report_page(const std::string &day_csv, const std::string &candidates_csv, const std::string &universe_csv,
                        const json &regime, const std::string &stamp, bool legacy, const std::string &tam_root = "");
// the overnight list's fragment from its published CSV (the overnight list's own renderer, lists/night_list.h);
// chart: the night chart is next to the fragment
std::string night_page(const std::string &night_csv, const std::string &stamp, bool legacy, bool chart);

}  // namespace osa::sip::pages

#endif
