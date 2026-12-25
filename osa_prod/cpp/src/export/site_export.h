// SPDX-License-Identifier: GPL-3.0-or-later
// site_export.h: `osa export site`, the trader cores' results for ocacore.com /stocks (and the home page's live
// strip). It writes ONE file, $OSA_PROD_DATA/website/staging/ocacore/osa_cores.json, in the schema the site reads
// today ("ocacore-site/1": websites repo tools/ocacore/SITE_EXPORT_CONTRACT.md, read by php/ocacore_cores.php).
// It only reads osa_prod's own files and writes only that one file (atomic: temp + rename). The upload is a separate
// script (automate/osa_upload.sh, job site_upload, A100) so the staging folder has one owner: this program.
//
// What it publishes (the site rules the old OSA keeps, the site export notes (internal: site_export.md)):
//   sip_rules  "SIP Rule Based Trader": the registry's production core (cores/registry.json "production")
//   tam_rules, fam_rules  "TAM / FAM Rule Based Trader" (A208): the production core's hold books, the hold cores named
//              <model>_<production> (tam_public, fam_public), under the production core's code name; virtual only
//   sip_ai     "SIP AI Trader": the site config's "ai_core", only when "show_ai" is true
// Each only under its code name from the site config, $OSA_PROD_DATA/etc/ocacore_site.json:
//   {"show_ai": true, "ai_core": "ai_trader", "code_names": {"public": "phobos", "ai_trader": "deimos"}}
// Fail closed: a core with no valid code name is left out (never shown under its real name); no site config, or a bad
// one, writes nothing. An AI core is never published as the rule based trader, a rules core never as the AI trader.
// No AI model name and no owner or core name reaches the file: trade reasons that name one are replaced, and a last
// check over every string of the finished file refuses to write it if any is left.
//
// Per core (from cores/<name>/core.json and its day folders cores/<name>/<YYYY-MM-DD>/):
//   journal.jsonl    fills paired into round trips (entry, exit, P&L, exit kind), the open orders (stop, targets)
//   decisions.jsonl  an AI entry's reason (the plan's "reason" when it was placed)
//   inputs.jsonl     the last bar close (the open positions' mark), the AI replies' cost_usd
//   summary.json     a finished day; its realized P&L is checked against the journal's
//   var/manager_status.json   running = the core is in the manager's status, written in the last 10 minutes (A210: or
//                             in var/manager_ai_status.json, the ai group manager's, by the same rule)
// A day folder with replay records ("origin", day_origin below) is never read: replays stay internal.
// A SIP day ends flat, so a day's equity is the starting cash plus the realized P&L to that day. Today is not a day
// point (the site appends score.equity itself). With cores/<name>/etc/cash_flows.json (A288, A442) the starting cash is
// that day's; P&L, peak and drawdown leave the deposits out, "deposits" lists them and score.return_pct is the return
// A hold core (cores/<name>/hold/): book.json (cash, the shares held at their last close, the stops, the plans' targets,
// the closed holds), journal.jsonl (the fills' times and shares, the evening "equity" record of each day: a day point).
#ifndef OSA_SITE_EXPORT_H
#define OSA_SITE_EXPORT_H

#include <map>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa {

// $OSA_PROD_DATA/etc/ocacore_site.json, typed. Unknown keys and wrong kinds are refused.
struct SiteConfig {
  bool show_ai = true;
  std::string ai_core;                              // the osa_prod core published as the AI trader ("" = none)
  std::map<std::string, std::string> code_names;    // core name -> public code name
  std::vector<std::string> private_words;           // more words never published (the owner's names)
};
bool load_site_config(const J &j, SiteConfig &cfg, std::vector<std::string> &errors);

// AI model and vendor names: never in the public file (matched anywhere in a lower-cased string)
// true when low (lower case) holds an AI model or vendor name anywhere (the names are kept only as hashes)
bool has_ai_word(const std::string &low);
// A code name the site accepts: 1-24 letters, digits, spaces, "_" or "-", starting with a letter or digit, and not an
// AI word or a private name. "" when not valid.
std::string valid_code_name(const std::string &v, const std::set<std::string> &private_names);
// A220 (the owner 12/22: "no AI names does not apply to the SIP, TAM, FAM tickers being traded or analyzed"): the
// company names of the stocks, so a stock's own name is never taken for one of our traders' names. Read from the
// SEC ticker tables osa_prod keeps (<prod_data>/news/sec/company_tickers.json and <prod_data>/var/sec_edgar/company_tickers.json,
// each row's "title") and, for a symbol asked, the FAM fundamentals cache (<output root>/var/osa_fam/fundamentals/
// <SYMBOL>.json, "row" "Company"). Names are kept lower-cased; a missing file is no names (the guard then catches
// the word: fail closed).
struct CompanyNames {
  std::map<std::string, std::set<std::string>> by_symbol;   // ticker (upper case) -> lower-cased company names
  std::string fund_dir;                                     // the fundamentals cache folder ("" = none)
  // the names of one ticker (the SEC tables' and its fundamentals entry's, read once)
  const std::set<std::string> &of(const std::string &symbol) const;
  mutable std::map<std::string, std::set<std::string>> cache_;
};
CompanyNames load_company_names(const std::string &prod_data);
// A ticker as the guard accepts one: 1-10 upper-case letters, digits, ".", "-", "/" or "^"
bool ticker_like(const std::string &s);
// low (lower-cased text) less each whole, case-insensitive occurrence of one of names (lower-cased company names)
std::string without_company_names(const std::string &low, const std::set<std::string> &names);

// Every string of the file (keys and values) that holds an AI word or a private name as a whole word. Empty = clean.
// Stock data is not checked, our traders' text is (A220):
//   - "symbol" and "ticker" values anywhere that are ticker_like (a value that is not a ticker is checked as text)
//   - in a stock row, the objects at .cores[i].positions[j] and .cores[i].trades[j]: the "company", "company_name"
//     and "name" values (the stock's company); every other text of the row ("reason", "exit_reason", ...) is
//     checked less the exact company names of the row's own symbol (companies.of(symbol)), so a model name beside
//     the company name is still caught
//   - everything else is checked whole: a core's key, label, code_name, description, kind, link, notes, days, and
//     a "name" or "company" outside a stock row
std::vector<std::string> forbidden_text(const J &doc, const std::set<std::string> &private_names,
                                        const CompanyNames &companies = CompanyNames());

// A425: the prompts, the presets and the cores' settings are private. A public trade reason that repeats 8 words in a row
// of one is replaced whole; the name of a setting (a core.json key with an underscore) becomes "its limit".
struct PrivateText {
  static constexpr size_t kRun = 8;
  std::set<std::string> runs, keys;
  void add_text(const std::string &text);
  void add_json(const nlohmann::json &j);   // its keys and its texts
  bool quoted(const std::string &s) const;
  std::string without_keys(const std::string &s) const;
};
PrivateText load_private_text(const std::string &prod_data, const std::string &prompts);   // the prompts' folder

// Only real recorded days are published (the owner 12/15: "replay data should not be used as the data was already
// published"). A day folder whose journal.jsonl or decisions.jsonl holds a record with an "origin" (written by
// `osa replay` / run_day and a recorded-day manager run as "replay": Session::set_origin) is left out of
// osa_cores.json, the trader page and the trader report files, with a note. day_origin: that origin, "" for a live day.
std::string day_origin(const std::string &folder);

// A208: the hold core published as the production core's TAM / FAM trader: "<model>_<production>" ("" with no
// production core). model: "tam" or "fam".
std::string hold_core_for(const std::string &production, const std::string &model);
// the old OSA's hold_exit_reason on a osa_prod hold close reason: stop, target N, target, time exit, manual, else the model's
// own words (at most 80 characters)
std::string hold_exit_reason(const std::string &why);

struct SiteExport {
  bool ok = false;
  J doc;                            // the file's content
  std::vector<std::string> notes;   // what was left out and why, checks
  std::string error;                // why nothing may be written (ok false)
};

// Build the export from a osa_prod data folder at `now` (reads only)
SiteExport build_site_export(const std::string &prod_data, Ts now);
// The file it goes to: <prod_data>/website/staging/ocacore/osa_cores.json
std::string site_export_path(const std::string &prod_data);
// The /stocks fragments the export writes under <prod_data>/website/staging/ocacore/ (osa_cores.json only: the old OSA
// made no other file there; the SIP trader page is written under the output root, below). `osa ready` checks each (check "site").
const std::vector<std::string> &site_export_files();
// A written osa_cores.json the site can read: schema ocacore-site/1, generated_epoch, a cores list; why when not
bool site_export_valid(const J &doc, std::string &why);
// Build and write (atomic). false with why when nothing was written. It first copies the site config (below)
// and writes the production trader page (below) under the output root. kill: the kill switch's state for the trader
// page's badge ("" clear, else why trading is stopped: the caller reads osa broker halt's switch, halt_on).
bool write_site_export(const std::string &prod_data, Ts now, const std::string &kill, SiteExport &out, std::string *why = nullptr);
// OTT's `ott compare` reads the code names from etc/ocacore_site.json under the osa data root (file contract 37).
// Until the takeover osa_prod keeps a copy there: the config's own bytes, only when load_site_config accepts it, written to
// <output root>/etc/ocacore_site.json (output_root.h; the staging root until the takeover). Unchanged
// file: nothing written. false with why when the config is missing or refused (the copy is left as it was).
bool copy_site_config(const std::string &prod_data, std::string *why = nullptr);
std::string site_config_copy_path(const std::string &prod_data);

// The production trader page (file contract 40): the old OSA's screeners/sip/trader/sip_trader.inc.html (cpp/osa_trader/
// report.h), the website's /stocks/sip/trader.php include, built from the registry production core's journals:
// the same fragment, sections, tables (ids, columns, classes), chart and sort script. osa_prod has no AGBRF goal, cash
// ledger or fill check, so the goal cards show the plain amounts and the fill check section is left out (as the old OSA
// leaves it out with no fills). Written to <output root>/screeners/sip/trader/sip_trader.inc.html by
// `osa export site`; never empty (no production core or a bad core.json: nothing is written).
struct TraderPage {
  bool ok = false;
  std::string core, html, error;
  std::string run_mode;   // the core's run mode (A449): the headline JSON says it
  int days = 0, trades = 0;
  // the rows behind the page (osa report trader writes them as the old OSA's CSV files and headline JSON;
  // report/trader_report.h): every round trip and every trading day, oldest first, with the old OSA's column keys
  std::vector<J> trade_rows, day_rows;
  long closed = 0, wins = 0;
  double net = 0;
  std::string generated;   // "YYYY-MM-DD HH:MM" ET
  int window_days = 0, window_shown = 0;   // the day window used (TraderPageOptions)
  std::vector<std::string> notes;          // a refused etc/trader_page.json; the days left out (a replay's day: day_origin)
};
// core: the core to show (empty: the registry's production core). public_copy: the old OSA's _public.inc.html (no
// held positions or open orders, and the trades table without shares, costs, prices, entry and exits).
// days / shown: the day window (0: from etc/trader_page.json, below). The per-day sections (Week by week, Day by
// day, Every trade) carry only the last `days` trading days; the page shows the last `shown` of them until the
// reader picks the longer window (rows and days older than `shown` carry class osa-old, hidden by osa_sip.css
// while the "Last N days" radio is checked: no script needed). The goal cards, Since the start, the chart and the
// CSV rows always use the whole history.
// kill (A134): the kill switch's state for the badge ("" clear: "Kill switch clear"; else "Kill switch on"; the why is
// not shown); unset: "Kill switch not checked". The mode badge and text are the core's run_mode.
struct TraderPageOptions {
  std::string core;
  bool public_copy = false;
  int days = 0, shown = 0;
  std::optional<std::string> kill;
};
// $OSA_PROD_DATA/etc/trader_page.json, optional: {"days": 60, "shown": 30}. days 1-400, shown 1-days; a missing file
// is the defaults (60 / 30); unknown keys, wrong kinds or values out of range: the defaults, and why says so.
struct TraderPageWindow {
  int days = 60, shown = 30;
};
bool load_trader_page_window(const std::string &prod_data, TraderPageWindow &w, std::string *why = nullptr);
TraderPage build_trader_page(const std::string &prod_data, Ts now, const TraderPageOptions &o = {});
std::string trader_page_path(const std::string &prod_data);
bool write_trader_page(const std::string &prod_data, Ts now, const std::string &kill, TraderPage &out, std::string *why = nullptr);

}  // namespace osa

#endif
