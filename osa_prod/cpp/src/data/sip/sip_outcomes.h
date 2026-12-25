// SPDX-License-Identifier: GPL-3.0-or-later
// sip_outcomes.h: the SIP plan outcome store (docs/sip_confidence.md). Each session's day trade list is replayed on
// that session's bars to the plan (the old OSA's validation replay, unchanged: a fixed share count, half at the start
// price and half at the add, a quarter sold at each target, the stop moved to break-even after Target 2, a bar that
// touches the stop and a target counts as the stop, the rest closed at the session's last bar). One typed record per
// pick and session; the confidence model and the session scores (sip_confidence.h) are built from these records only.
//   $OSA_PROD_DATA/var/sip/outcomes/days/<day>.json   osa_prod's own replays (a final session is never replayed again)
//   $OSA_PROD_DATA/var/sip/outcomes/seed/<day>.json   the seed from the old OSA's recorded validation (read only there)
#ifndef OSA_SIP_OUTCOMES_H
#define OSA_SIP_OUTCOMES_H

#include <cmath>
#include <map>
#include <string>
#include <utility>
#include <vector>

#include "calendar.h"
#include "json_io.h"
#include "market_source.h"

namespace osa::sipconf {

inline constexpr double WIN = 0.002;             // a win is a net result over +0.2% (the old OSA validate WIN)
inline const char *const PHASES[] = {"night", "pre", "regular", "post"};

struct OutcomeRecord {
  std::string day, session = "regular", symbol;
  int rank = 0;
  std::string setup = "unknown";    // Entry_Style: Scale in | Full size | Hold off | unknown
  double score = NAN;               // Day_Trade_Score (NaN: not known, e.g. an old OSA session-score seed)
  std::string band;                 // 0-40 | 40-55 | 55-70 | 70+ | "" (no score)
  std::string collapse_risk, sessions;
  int warnings = 0;
  bool earnings = false;
  std::string list_time;            // HH:MM ET of the list replayed
  std::string result = "no_entry";  // target | stop | flat | no_entry
  std::string outcome, why;         // the old OSA's classify texts (Win, Loss (stopped), ...)
  bool entered = false, stopped = false;
  int targets_hit = 0;
  double net_pct = NAN, net_dollars = 0, r_mult = NAN, avg_entry = NAN;
  std::string source = "osa";        // osa_prod | the old OSA
  std::string key() const { return day + "|" + session + "|" + symbol; }
  J to_json() const;
  static bool from_json(const J &j, OutcomeRecord &r);
};

// One session of one day: its list and its records
struct SessionReplay {
  std::string phase;
  std::string status = "waiting";   // waiting | live | final | no list
  std::string list_time;            // "" when no list
  int picks = 0;
  std::vector<std::string> missing; // picks with no bars in a final session
  std::string updated;
  std::vector<OutcomeRecord> records;
  std::string source = "osa";
};

struct DayOutcomes {
  std::string day;
  std::map<std::string, SessionReplay> sessions;   // by phase
  J to_json() const;
  static bool from_json(const J &j, DayOutcomes &d);
};

// ---- the replay (the old OSA osa_sip_validate simulate / classify, ported unchanged)
struct PlanLevels {
  double buy = NAN, add = NAN, stop = NAN;
  bool one_entry = false;           // A437: every share at the start price, no add (what osa_prod's cores trade)
  std::vector<double> targets;      // Sell_Target_1..4 that are set
};
struct SimBar {
  Ts t = 0;
  double o = 0, h = 0, l = 0, c = 0;
};
struct SimResult {
  bool entered = false, stopped = false;
  long long filled = 0;
  double avg_entry = NAN, net_dollars = 0, net_pct = NAN;
  int targets_hit = 0;
  std::string exit_reason = "no session data";
  // the session's open, high, low and close (4 decimals) and the high / low against the average entry (the day
  // validation page's columns; NaN without bars or without an entry)
  double session_open = NAN, session_high = NAN, session_low = NAN, session_close = NAN, max_up = NAN, max_down = NAN;
};
SimResult simulate(const PlanLevels &plan, const std::vector<SimBar> &session, int shares);
std::pair<std::string, std::string> classify(const SimResult &s);   // (Outcome, Why)
std::string result_of(bool entered, bool stopped, int targets_hit);
std::string score_band(double score);
// net_pct x avg_entry / (avg_entry - stop); NaN when the stop is not under the entry
double r_multiple(double net_pct, double avg_entry, double stop);
// A Python-style rounding to n decimals (half away from zero on the decimal text), as the pages show it
double round_n(double v, int n);

// ---- the lists (the old OSA's archive layout, also osa_prod's: <root>/screeners/sip/reports/archive[/history])
using CsvRow = std::map<std::string, std::string>;
struct SessionList {
  bool have = false;
  Ts since = 0;          // the replay starts at this time (the list's stamp; the regular list: 09:30)
  std::string list_time;
  std::vector<CsvRow> rows;
};
// regular: the last blended list stamped at or before 09:30 with rows for the day (else the newest list that has the
// day); pre / post: the first session list stamped inside the session; night: the first night list from 20:00 the
// evening before to 04:00.
SessionList find_session_list(const std::string &data_root, const cal::Date &day, const std::string &phase);
std::vector<CsvRow> read_csv_file(const std::string &path);
double num(const CsvRow &r, const std::string &k);   // NaN when empty or not a number
std::string str(const CsvRow &r, const std::string &k);
// The plan levels of a list row: Buy_Start, Add_Price (else Buy_Average_Down), Stop_Exit, Sell_Target_1..4
PlanLevels levels_of(const CsvRow &r);

// The session's window in ET minutes of the day: night/pre 240-570, regular 570-close, post close-close+240
std::pair<int, int> session_window(const cal::Date &day, const std::string &phase);
// waiting before the list window opens, live until 5 minutes after the session ends, then ended
std::string session_state(const cal::Date &day, const std::string &phase, Ts now);

// One record from a list row and its replay
OutcomeRecord outcome_of(const CsvRow &row, const SimResult &sim, const std::string &day, const std::string &phase,
                         const std::string &list_time, bool live);

// Replay the sessions of one day that are not final in `have` (a final session is kept as it is).
// bars: the day's bars of a symbol (MarketSource); bar_seconds: a bar's length (a live session uses closed bars only).
DayOutcomes replay_day(const std::string &data_root, MarketSource &bars, const cal::Date &day, Ts now,
                       const DayOutcomes &have, int shares = 1000, int bar_seconds = 60, bool one_entry = false);

// ---- the store
std::string outcomes_root(const std::string &prod_data);                     // <prod_data>/var/sip/outcomes
bool write_day(const std::string &dir, const DayOutcomes &d, std::string *why = nullptr);   // dir/<day>.json
bool read_day(const std::string &dir, const std::string &day, DayOutcomes &d);
std::vector<DayOutcomes> read_days(const std::string &dir);                // every <day>.json, oldest first

// ---- the seed from the old OSA (read only): learning.jsonl (regular session) joined with the archived pre-open list
// and sip_validation_<day>.csv, plus sip_session_scores.json (pre / post / night sessions). Writes <out_dir>/<day>.json.
struct SeedReport {
  int learning = 0, with_setup = 0, with_entry = 0, session_trades = 0, days_written = 0;
  std::vector<std::string> notes;
  J to_json() const;
};
SeedReport seed_from_old_osa(const std::string &osa_data, const std::string &out_dir);

}  // namespace osa::sipconf

#endif
