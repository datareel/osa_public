// SPDX-License-Identifier: GPL-3.0-or-later
// learning_db.h: the learning database (CHANGELOG A472, docs/learning_db.md): what each screener picked, what each core
// decided, the rules it had at that moment and what came of it, in one store every AI core may read or ignore.
// A side program (osa_learn) fills it from files the cores already write. No trading program reads or waits for it,
// nothing in it changes a rule, and it makes no request.
//
// Store: a RecordDb (record_db.h), $OSA_PROD_DATA/memory/learning.oodb, so the nightly backup takes it. Keys:
//   rules|<name>|<ET time>|<hash>              a core's settings, or a screener's ("screener:<name>"), from that time on;
//                                              one only when they differ from the ones before
//   pick|<screener>|<day>|<side>|<symbol>|<t>  a row of a screener's list: the first of the day, then one more only when
//                                              the score moved by kScoreMove or the entry state changed
//   decision|<core>|<day>|<symbol>|<result>|<reason kind>   the first of its kind that day: placed, refused, waiting,
//                                              dropped, expired, manual
//   outcome|<screener>|<day>|<side>|<symbol>   what the stock did after its first pick of the day, from the 1 minute bars
//                                              (once, when the day is over): the move after 30 and 60 minutes and at the
//                                              end, the best and the worst, and which of the row's levels came first
//   refused|<core>|<day>|<symbol>|<reason kind>   what the stock did after a core refused to enter it, measured the same way
//   news|<day>|<symbol>|<up or down>           what it did after the day's first strong story about it, 5 to 60 minutes later and
//                                              at the end
//   suggestion|<core>|<ET time>|<hash>        a setting an AI core would change (cores/<core>/suggestions.jsonl); never applied
//   trade|<trade id>                           a closed trade (trade_memory's record, an AI core's own trades). A day a
//                                              restart built again can store a second close: the newest one counts
// Every body is a JSON object with "source": "osa" (the old OSA's trades, brought in once: "v1") and, where it can be known, "rules": the key of the rules in force.
// The clean start: etc/learning.json {"start": "YYYY-MM-DD"} under $OSA_PROD_DATA. Nothing of osa_prod from before that day is
// ever stored; with no start day nothing is stored at all.
// An AI core's notes and set-ups are private and are never read here.
#ifndef OSA_LEARNING_DB_H
#define OSA_LEARNING_DB_H

#include <map>
#include <string>
#include <vector>

#include "calendar.h"
#include "json_io.h"
#include "types.h"

namespace osa {

constexpr double kScoreMove = 10;   // points of Day_Trade_Score / Short_Score

std::string learning_db_path(const std::string &prod_data);   // <prod_data>/memory/learning.oodb
std::string learning_dir(const std::string &prod_data);       // <prod_data>/learning (the tables)

struct LearnCount {
  int rules = 0, picks = 0, decisions = 0, trades = 0, outcomes = 0, refused = 0, news = 0, suggestions = 0;   // added by this run
  int no_bars = 0;                                                      // stocks picked, refused or in the news with no 1 minute bars
  int bad_lines = 0;
  std::vector<std::string> notes;                        // what could not be read
};

// The kind of a reason: its text up to the first ':', ';', '(' or digit, at most 60 characters
std::string reason_kind(const std::string &why);

struct LearnPaths {
  std::string prod_data, repo;
  std::string bars;   // the 1 minute bars: <bars>/<day>/<SYMBOL>.json ("": no outcomes)
  std::string bus;    // the news bus file ("": no news)
};
// The clean start day of etc/learning.json; false: none is set (why says so) or the file is damaged
bool learning_start(const std::string &prod_data, cal::Date &start, std::string *why = nullptr);
// 12/23 20:50: the job's update of a day before the clean start (start 12/24) exited 1. That day has nothing to do:
// true with note "D is before the clean start S: nothing to do" (the update says so and exits 0). False when the
// day is on or after the start, or no start is readable (learn_day says why; a bad learning.json still fails)
bool before_clean_start(const std::string &prod_data, const cal::Date &day, std::string *note = nullptr);

// What a stock did from `t` to the end of its bars, after 5, 15, 30 and 60 minutes and at the end. {} with no bar from t on. Levels in dollars, 0: none. Moves are in
// percent in the pick's favour (a short gains when the price falls). "first": target | stop | none; a bar that
// touched both counts as the stop.
J pick_outcome(const std::vector<Bar> &bars, Ts t, bool is_short, double stop, double target);

// What a refused entry (a "refused" record: side, buy, stop, t1, price, move_end, first) would have made, in R of the
// plan: risk = buy - stop, reward = t1 - buy (a short: the other way round), both above 0. Target first: reward / risk;
// stop first: -1; neither by the end of the bars: the move from the buy to the last close, in R. NAN (unscored)
// without the levels. In dollars: this x the record's max_risk (the core's max_risk_per_trade), when there is one.
double refused_r(const J &refused);

// Reads the day's files of every core and the closed trades, and adds what is new. Can be run again at any time.
// Refused without a clean start day, and for a day before it.
bool learn_day(const LearnPaths &p, const cal::Date &day, Ts now, LearnCount &n, std::string *why = nullptr);

// the old OSA's closed trades from its ledgers (read only), each marked "source": "v1". Idempotent.
bool import_old_trades(const std::string &prod_data, const std::string &old_osa_data, LearnCount &n, std::string *why = nullptr);

// Writes the tables from the store: trades.csv, by_<what>.csv, picks.csv, screeners.csv,
// decisions.csv, refused.csv, refused_by_reason.csv, refused_value.csv, refused_value_by_day.csv, rules.csv and brief.md
bool write_learning_tables(const std::string &prod_data, Ts now, std::string *why = nullptr);

}  // namespace osa

#endif
