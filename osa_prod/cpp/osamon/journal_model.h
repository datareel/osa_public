// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Header File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 11/02/2026
// Date Last Modified: 11/02/2026
// Copyright (c) 2001-2026 DataReel Software Development
// SPDX-License-Identifier: GPL-3.0-or-later
// ----------------------------------------------------------- //
// ---------- Include File Description and Details  ---------- //
// ----------------------------------------------------------- //
/*
This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.

OSA monitor: the trading journal behind the cockpit (osa_cockpit).
Every account the traders trade - production paper and live, the
night trader, each dev core's virtual account - with its live day
(TraderSource / TraderDay) and every trade since the journal's first
day, grouped by model (account + book + session). The scorer's files
(python osa_sip/journal.py: the rule scorecard, the refusals' follow
up and the missed picks) are read from the published copy $OSA_DATA/db/journal,
else $OSAvar/osa_monitor/journal (before the scorer's first publish; install
2026-11-02n).
No GUI code here, so the command line dump and tests use it too.
*/
// ----------------------------------------------------------- //
#ifndef __OSAMON_JOURNAL_MODEL_HPP__
#define __OSAMON_JOURNAL_MODEL_HPP__

#include <filesystem>
#include <map>
#include <memory>
#include <string>
#include <vector>

#include "trader_model.h"

namespace osamon {

extern const char *JOURNAL_FIRST_DAY;

std::string Fmt2(double v);                           // $12.34 (no thousands separators: the model has no wx)
std::string JStr2(const json &j, const char *key);    // a string field ("" when missing; a number as JSON)   // 2026-10-26, the first paper week

// One account a trader trades
struct Account {
  std::string name;         // paper, live, paper-night, core:<name> (osa_ingest's by_source keys)
  std::string label;        // "Paper (public)", "Night (paper)", "Core news_trader (virtual)", ...
  std::string root, api = "webull", mode, side = "long", core;
  bool live = false;        // real money
  std::string start_day;    // the account's start (its account.json "created", else trade_settings goal_start): the
                            // day its P&L was last reset; '' = none (personal 12/08: the cockpit's to date from here)
};

// The accounts with a ledger (any day): production paper / live / night, then each dev core
std::vector<Account> FindAccounts(const std::string &main_root);

// One round trip (a ticker's bought shares in one account on one day), like the trader report
struct JournalTrade {
  std::string account, day, ticker, session, book, model;   // book: "SIP list", "News book", "News slot", ...
  std::string entry_mode, entry_state, exit_mode, exits, result, cause;
  std::string entry_type;   // the lane's entry type (plan_limit, runner_hod, news_play, ...; '' = unknown)
  double net = 0, net_pct = 0, shares = 0, held = 0, cost = 0, avg_buy = 0, avg_sell = 0, last = 0, open_pnl = 0;
  int opened = -1, closed = -1;
  bool has_pct = false, broken = false;
};

// Turns a day's lanes into round trips (the order of the first fill)
std::vector<JournalTrade> JournalTrades(const Account &a, const std::string &day, const TraderDay &d);

// The model a trade belongs to: account + book + entry session
std::string ModelName(const std::string &account, const std::string &book, const std::string &session);

// Wins, losses and P&L of a group of trades
struct Stats {
  int trades = 0, closed = 0, wins = 0, losses = 0, open = 0;
  double net = 0, today = 0, best = 0, worst = 0, sum_win = 0, sum_loss = 0, open_pnl = 0;
  std::string best_ticker, worst_ticker, first_day, last_day;
  void Add(const JournalTrade &t, const std::string &today_day);
  double WinRate() const { return closed ? (double)wins / closed : 0; }
  double AvgWin() const { return wins ? sum_win / wins : 0; }
  double AvgLoss() const { return losses ? sum_loss / losses : 0; }
};

// One account's live day and its history
class AccountJournal {
public:
  explicit AccountJournal(const Account &a) : account(a) { }
  bool from_start = false;             // history from the account's start_day (the cockpit), else JOURNAL_FIRST_DAY
  void Open(const std::string &day);   // today's (or a past) day, following it as it grows; history reloaded
  bool Poll();                         // true when the day changed (new events or quotes)
  void Rebuild();                      // the day's model again from its events

  Account account;
  TraderSource src;
  TraderDay day;
  std::vector<JournalTrade> today;     // the shown day's trades
  std::map<std::string, std::vector<JournalTrade>> history;   // the days before, JOURNAL_FIRST_DAY on
  std::map<std::string, TraderDay> past;        // those days' models (their orders: the buys & sells list)
  std::vector<JournalTrade> All() const;   // history then today, oldest first
  int LastCycleAge() const;            // seconds since the trader's last cycle on a followed today, -1 when none
};

// The scorer's output (db/journal, else $OSAvar/osa_monitor/journal): read again when a file changes
struct ScorerFiles {
  std::string dir;
  json scorecard, refusals_today, missed_today, missed_all;
  std::string day;
  // db_root '' = DefaultDbRoot of the var root's parent; true when anything changed
  bool Load(const std::string &var_root, const std::string &day, const std::string &db_root = "");
  std::map<std::string, long long> mtimes;
};

std::string DefaultVarRoot(const std::string &main_root);   // $OSAvar, else <main root>/var
std::string DefaultDbRoot(const std::string &main_root);    // $OSAdb, else <main root>/db
// The scorer's files: <db>/journal when it exists, else <var>/osa_monitor/journal
std::string ScorerDir(const std::string &var_root, const std::string &db_root = "");

// Today's runners: every runner the detector listed today (the realtime object database's runner snapshots,
// news/hot/runners.json as the fallback), latest numbers first seen first
struct Runner {
  std::string ticker, reasons, news_title, news_rating, phase, first_seen, last_seen;
  double gain_pct = 0, last = 0, upside_pct = 0;
  int score = 0;
  bool current = false;     // in the detector's latest list
};
// Adds one runners.json snapshot (KIND_RUNNERS) to the day's runners; latest = the newest snapshot so far
void MergeRunners(const json &snap, std::map<std::string, Runner> &runners, bool latest);

} // namespace osamon

#endif // __OSAMON_JOURNAL_MODEL_HPP__
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
