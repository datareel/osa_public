// SPDX-License-Identifier: GPL-3.0-or-later
// tam_render.h: the TAM report pages (CHANGELOG A218), a port of the old OSA cpp/osa_tam_report tam_page.h (the ticker
// report: report_ticker.py render_ticker_page, indicators.latest_readings), tam_watchlist.h's render_table_page (the
// all-stocks summary page) and tam_core.h's htmlkit helpers (badges, meters, the include fragment, the stand-alone
// page, json.dumps for the page script), with the old OSA's page text (tam_text.h). The same file names, folders, texts
// and number formats as the old OSA's run:
//   all_stocks/<SYM>/<SYM>.inc.html, <SYM>.html, <SYM>_report_<stamp>.html
//   all_stocks/summary_reports/all_stocks_summary.inc.html, all_stocks_summary.html
//   all_stocks/css/osa_trend.css
// NOTICE: Rules based estimate from public market data. It is not financial advice.
#ifndef OSA_TAMR_TAM_RENDER_H
#define OSA_TAMR_TAM_RENDER_H

#include <string>
#include <utility>
#include <vector>

#include "tam_analysis.h"
#include "tam_frame.h"

namespace osa::tamr {

// indicators.latest_readings: one row per indicator at the last bar
struct Reading {
  std::string indicator, value, meaning, vote;
};
std::vector<Reading> latest_readings(const Bars &b, const Analysis &a);

// the ticker report fragment (the include file); the chart file names "" = no chart.
// public_copy (A221): <SYM>_public.inc.html, the copy the public site gets (automate/osa_upload.sh tam_tickers):
// no vendor raw number (no short % of float, no days to cover, no call / put open interest or its ratio, no check
// that names them) and gamma_png is the derived-only chart (<SYM>_gamma_public_<stamp>.png). false: the old OSA's
// fragment, byte for byte (local and private use).
std::string render_ticker_page(const J &row, const std::vector<Reading> &readings, const Frame &catalysts, const std::string &trend_png,
                               const std::string &gamma_png, bool public_copy = false);
// A221 / A224: a check text that names short % of float, days to cover or open interest (the vendor's numbers)
bool public_vendor_check(const std::string &check);
std::string ticker_title(const J &row);
std::string ticker_description(const J &row);

// report_summary.render_table_page (the all-stocks summary: kind "summary", the ticker links under "../")
// A431: a watch list's page is the same table: its tickers ("data.tickers"), its links' base, its kind and a note
struct TablePage {
  std::string ticker_base = "../", kind = "summary", extra_html;
  const std::vector<std::string> *tickers = nullptr;
};
std::string render_table_page(const Frame &summary, const std::string &generated, const std::string &heading, const std::string &crumbs_html,
                              const TablePage &page = {});

// A431: the watch list pages (tam_watchlist.h's render_watchlist and render_index). all_stocks: <root>/all_stocks;
// out_dir: the reports folder the pages are written to (the links are relative to it)
struct ListPage {
  std::string name;
  std::vector<std::string> tickers;
  fs::path report;   // <profile>/reports/<list>.html
};
std::string render_watchlist(const Frame &summary, const ListPage &list, const fs::path &all_stocks, const std::string &profile, const std::string &generated);
std::string render_index(const Frame &summary, const std::string &profile, std::vector<ListPage> lists, const fs::path &all_stocks,
                         const fs::path &out_dir, const std::string &generated, const std::string &run_info);
std::string crumbs(const std::vector<std::pair<std::string, std::string>> &items);   // (text, href or "")
// htmlkit.standalone_page: the fragment in a page of its own
std::string standalone_page(const std::string &title, const std::string &frag, const std::string &css_href, const std::string &description);
// json.dumps(data, ensure_ascii=False) with <, > and & escaped (htmlkit.json_for_script)
std::string json_for_script(const J &data);
std::string stylesheet_text();   // osa_trend.css
const char *css_file_name();     // "osa_trend.css"
std::string summary_title();     // "All stocks trend summary"
std::string summary_description();

// storage.public_text through hdata::public_text (<article> as <div>), then an atomic write; a banned word left in a
// public page is logged as a WARNING (the old OSA: osa_tam.storage), as the old OSA does. false: not written
bool write_page(const fs::path &path, const std::string &text, const LogFn &log);

}  // namespace osa::tamr

#endif
