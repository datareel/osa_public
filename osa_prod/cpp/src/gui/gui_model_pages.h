// SPDX-License-Identifier: GPL-3.0-or-later
// gui_model_pages.h: the models of the cockpit's Hold, Picks, Report, System and Memory pages and of the news window
// (osa_news), with no GUI code (CTest test_gui_models runs them with no display). Part of the gui_model library;
// gui_model.h has the rules every reader keeps (read only, fail safe: a missing file is a note, never an error).
//
// Most pages are an InfoTable: the columns, the rows, a detail text per row and a note line, drawn by one view
// (TablePage in view_common). Each reader goes through the module that owns the file, so there is one reader:
//   Hold     cores/<c>/hold/book.json and status.json (hold_book's format), the plan book through OsaHoldSource
//   Picks    <output root>/picks (staging/osa_data/picks until the takeover) through lists/picks.h (read_requests, fold_state; add / remove = make_request +
//            append, the same calls as `osa_services lists picks add|remove`)
//   Report   reports/report_<day>.json and .txt (`osa report daily`)
//   System   var/ready/latest.json (ready_guard), services/<s>/status.json (provider_chain), var/alerts.jsonl,
//            audit/<day>.jsonl and audit::verify_all (`osa audit verify`)
//   Memory   cores/<c>/memory through FilesAiMemory opened read only (`osa ai memory versions`)
//   News     news/items/<day>.jsonl (osa_prod's store) or, until the takeover, the old OSA's db/news/store/<day>/news.jsonl,
//            read only, as it grows (news_item.h from_line: the last line of an id is the item); the old OSA's
//            news/hot/hot_list.json; news/status.json and news/status/<source>.json
// The two writes: a picks request (picks.h append, under its lock) and nothing else. The AI memory is read only: a
// rollback is the owner's command `osa ai memory rollback CORE VERSION`, shown, not run.
#ifndef OSA_GUI_MODEL_PAGES_H
#define OSA_GUI_MODEL_PAGES_H

#include <map>
#include <string>
#include <utility>
#include <vector>

#include "gui_model.h"

namespace osagui {

// A list page: columns (a name starting with '<' is a left-aligned text column), rows, one detail text per row
struct InfoTable {
  std::vector<std::pair<std::string, int>> cols;
  std::vector<std::vector<std::string>> rows;
  std::vector<std::string> details;
  std::string note;
  bool warn = false;   // the note needs the owner's eye
  void add(std::vector<std::string> row, std::string detail = "") {
    rows.push_back(std::move(row));
    details.push_back(std::move(detail));
  }
};

// ---- Hold (TAM / FAM cores) ----
std::vector<std::string> hold_cores(const std::string &data);   // cores whose model is tam_rules, fam_rules or hold_ai
struct HoldView {
  bool have = false;
  std::string head;               // cash, equity, realized, last steps
  std::string fallback;           // "daily fallback 2026-12-11: ABC, DEF (no 5-minute bars)" or ""
  std::string plan_path;
  InfoTable positions;            // held and waiting plans: shares, avg, stop, targets, legs filled, exiting
  InfoTable orders;               // the working DAY orders
  InfoTable plans;                // the plan book the core reads (active plans; "in book" when adopted)
  InfoTable closed;               // the book's closed plans
};
HoldView read_hold(const std::string &data, const std::string &osa_data, const std::string &core);

// ---- Picks (staging/osa_data/picks; docs/lists.md "Hot picks") ----
std::string picks_folder(const std::string &data);
InfoTable read_picks(const std::string &data, Ts now);
struct PickAsk {
  std::string ticker, reason, expires = "day", side = "long", user;
  double size_factor = 1.0;
};
// add / remove: one request line appended through picks.h (the CLI's calls); false with why (nothing written)
bool picks_add(const std::string &data, const PickAsk &a, Ts now, std::string &msg);
bool picks_remove(const std::string &data, const PickAsk &a, Ts now, std::string &msg);

// ---- SIP confidence (osa_sip Confidence page; `osa_services sip confidence`, schema sip_confidence/2) ----
// <output root>/screeners/sip/validation/sip_confidence.json (the staging root until the takeover hands one over)
std::string confidence_path(const std::string &data);
struct ConfidenceView {
  bool have = false;
  std::string head;         // the 0-100 level, its label and basis, the sample, the days, the source
  InfoTable picks;          // each pick of the current plan: its confidence, bucket and sample
  InfoTable calibration;    // by score band
  InfoTable buckets;        // setup x band, band, setup
  InfoTable groups;         // results by group: collapse risk, warning, session, earnings, setup; the trader check
  InfoTable sessions;       // sip_session_scores.json: each day's night/pre/regular/post sessions and the day, newest first
  std::string plans;        // the model's plan lines (none about scaling in: owner 12/15)
};
ConfidenceView read_confidence(const std::string &data);
std::string session_scores_path(const std::string &data);   // next to sip_confidence.json
// today's picks list gets a Confidence column (after Day_Trade_Score) from the file's picks, by ticker:
// "70.0" or "70.0 (min sample)" when the pick's bucket is under the minimum; "" when the file has no such pick
void add_confidence_column(CsvTable &t, const std::string &data);

// ---- Report (`osa report daily`) ----
std::vector<std::string> report_days(const std::string &data);   // newest first
struct ReportView {
  bool have = false;
  std::string head, text;   // the "all" line, the production core, the regime; the .txt as written
  InfoTable cores;          // one row per core: scorecard line, gate, regime, alerts
};
ReportView read_report(const std::string &data, const std::string &day);

// ---- System ----
InfoTable read_readiness(const std::string &data, Ts now);     // the newest run's checks
InfoTable read_services(const std::string &data);              // every data service: provider, level, last error
InfoTable read_alert_table(const std::string &data, size_t max = 500);
std::vector<std::string> audit_day_list(const std::string &data);   // newest first
InfoTable read_audit(const std::string &data, const std::string &day, size_t max = 2000);   // newest first
std::string audit_verify(const std::string &data);             // audit::verify_all: "OK: ..." or "BROKEN ..."

// ---- Memory (AI cores, read only) ----
std::vector<std::string> memory_cores(const std::string &data);   // cores with cores/<c>/memory
InfoTable read_memory_versions(const std::string &data, const std::string &core);   // detail: that version's notes

// ---- News (osa_news) ----
struct NewsRow {
  std::string id, time, title, summary, url, publisher, api, rating, rule, kind;
  std::vector<std::string> symbols, apis, tags;
  Ts t = 0;
  bool hot = false;
  std::string hot_verdict, hot_rating_after, hot_detail;   // the hot list entry's check
};
// A day's items as the file grows (only the bytes appended since the last read are parsed; a torn last line waits)
class NewsTail {
public:
  // osa_prod's store first (news/items/<day>.jsonl), else the old OSA's (db/news/store/<day>/news.jsonl, then news/store/)
  void open(const std::string &data, const std::string &osa_data, const std::string &day);
  bool refresh();   // true when something changed
  const std::vector<NewsRow> &items() const { return rows_; }   // by first appearance; the last line of an id wins
  std::string path() const { return path_; }
  std::string source() const { return source_; }   // "osa_prod news store" | "old_osa news store (read only)" | ""
  int bad_lines() const { return bad_; }
  // the old OSA's hot list (news/hot/hot_list.json, read only): marks items hot; true when it changed
  bool refresh_hot(const std::string &osa_data);

private:
  void apply_hot();
  std::string path_, source_, day_;
  long long offset_ = 0, hot_mtime_ = -1;
  int bad_ = 0;
  std::vector<NewsRow> rows_;
  std::map<std::string, size_t> at_;
  std::map<std::string, J> hot_;   // id -> the strongest hot list entry
};
struct NewsFilter {
  std::string rating, api, session, ticker;   // "" = any; session: pre | day | after | overnight
  bool hot_only = false;
};
std::string news_session(Ts t);   // pre (04:00-09:30), day, after (16:00-20:00), overnight (US Eastern)
std::vector<const NewsRow *> filter_news(const std::vector<NewsRow> &items, const NewsFilter &f);   // newest first
std::string news_detail(const NewsRow &r);
std::vector<std::string> news_days(const std::string &data, const std::string &osa_data);   // newest first
// The news service: news/status.json (overall) and every source's news/status/<source>.json, with the news chain's
// service status (services/news/status.json) in the note
InfoTable read_news_sources(const std::string &data, Ts now);

}  // namespace osagui

#endif
