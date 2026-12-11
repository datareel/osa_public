// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Header File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/29/2026
// Date Last Modified: 10/29/2026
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

OSA monitor: the SIP trader's day, rebuilt from its event file
(trading/<api>/<mode>/YYYY-MM-DD.jsonl) up to any time of the day.
No GUI code here, so the command line tools and tests use it too.
*/
// ----------------------------------------------------------- //
#ifndef __OSAMON_TRADER_MODEL_HPP__
#define __OSAMON_TRADER_MODEL_HPP__

#include <map>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"

namespace osamon {

using json = nlohmann::json;

// Seconds since midnight of the clock time in an ISO time stamp
// ("2026-10-29T09:35:52", fractions and a UTC offset are ignored).
// -1 when the stamp has no time.
int ClockSeconds(const std::string &iso);
std::string ClockText(int secs, bool with_seconds = true);   // "09:35:52"

// One line of the trader's event file
struct TraderEvent {
  int secs = -1;            // clock seconds of the event
  std::string time;         // as written
  std::string event;        // placed, status, refused, ...
  std::string ticker;       // empty for day level events
  json data;                // the whole line
  size_t line = 0;          // line number in the file, from 1
};

// Turns one line into an event; false for a blank or bad line
bool ParseTraderEvent(const std::string &line, size_t line_number, TraderEvent &ev);

// One order (one leg) the trader placed
struct Order {
  std::string client_order_id;
  std::string leg;          // b1, b2, x1t, x1s, ...
  std::string side;         // BUY, SELL
  std::string order_type;   // LIMIT, STOP_LOSS, MARKET, ...
  std::string purpose;      // entry, exit, flatten, ...
  std::string session;      // ALL, CORE, ...
  double quantity = 0;
  double limit_price = 0;   // 0 when none
  double stop_price = 0;
  std::string status = "PLACED";
  double filled_qty = 0;
  double filled_price = 0;
  int placed_secs = -1;
  int filled_secs = -1;
  int last_secs = -1;
  int versions = 1;         // 1 + replacements
  std::string cancel_reason;

  bool Final() const;       // filled, cancelled, rejected, expired or failed
  bool Working() const { return !Final(); }
};

// A mark on a ticker's lane
enum MarkKind {
  mark_refused = 0, mark_candidate, mark_buy_placed, mark_buy_filled, mark_sell_placed,
  mark_sell_filled, mark_cancel, mark_replaced, mark_stop, mark_exit_mode, mark_human
};

struct LaneMark {
  int secs;
  MarkKind kind;
  std::string text;
};

// One ticker's flow through the day
struct Lane {
  std::string ticker;
  int first_secs = -1;
  int last_secs = -1;
  std::string entry_mode, exit_mode;
  std::string entry_state;          // reads.Entry_State of the last entry/exit_mode
  std::map<std::string, double> levels;   // Buy_Start, Add_Price, Stop_Exit, Sell_Target_1, ...
  std::string direction;
  int refusals = 0;
  std::string last_refusal;
  std::vector<Order> orders;        // in the order placed
  std::vector<LaneMark> marks;
  double last_price = 0;            // from quotes or the trader's own reads
  int last_price_secs = -1;
  int first_fill_secs = -1, closed_secs = -1;
  bool broken = false;              // traded at or under its stop
  std::string slot;                 // a news slot entry ('slot_entry': news | surge), else ''
  std::string book;                 // 'news' when booked to the news book ('news_entry' book news)
  std::string model;                // the entry's own model ('runner_hod': the runner HOD break), '' = the SIP list
  std::string entry_type;           // plan_limit, runner_hod, list_runner_hod, runner_pullback, list_runner_wide,
                                    // news_play, news_slot, surge_slot, news_pick, night_news, ... ('' = no entry line)
  std::string type_state, type_news, type_slot;   // what the entry type rule reads (older ledgers without the field)
  std::string SlotLabel() const;    // "SLOT NEWS", "SLOT SURGE", "NEWS BOOK" or ''

  double Bought() const;            // shares
  double Sold() const;
  double Held() const { return Bought() - Sold(); }
  double AvgBuy() const;
  double AvgSell() const;
  double Realized() const;          // sold x (avg sell - avg buy)
  double Unrealized() const;        // held x (last - avg buy), 0 without a price
  int WorkingBuys() const;
  int WorkingSells() const;
  std::string State() const;        // Refused, Candidate, Working, Cancelled, Held, Exiting, Closed
  std::string EntrySession() const; // Pre-market, Day, After hours: when the first filled entry buy was placed
  std::string Exits() const;        // "T1, T2, stop" from the filled sells, like the trader report
  double Cost() const { return Bought() * AvgBuy(); }
  Order *FindOrder(const std::string &client_order_id);
};

// The whole day at one point in time
class TraderDay {
public:
  void Clear();
  // Rebuilds the day from events with secs <= until_secs (-1 = all)
  void Build(const std::vector<TraderEvent> &events, int until_secs,
             const std::map<std::string, std::vector<std::pair<int, double>>> *quotes = nullptr);
  // Step by step: Clear(), then ApplyUntil() with growing times (no quotes applied)
  void ApplyUntil(const std::vector<TraderEvent> &events, int until_secs);

  std::vector<Lane> lanes;          // first seen first
  json goal, cash, corrections;     // last event of each kind (null when none)
  int goal_secs = -1, cash_secs = -1, corrections_secs = -1;
  double start_settled = 0;
  int cycles = 0, last_cycle_secs = -1;
  int errors = 0, counted_errors = 0, last_error_secs = -1;
  std::string last_error;
  int kill_secs = -1;
  std::string kill_reason;
  int flatten_secs = -1;
  std::string flatten_reason;
  json human_controls;              // the trader's last human_controls line (null when none)
  int human_secs = -1;
  int last_event_secs = -1;
  size_t events_used = 0;
  size_t next_event = 0;            // index of the next event ApplyUntil() takes

  double Realized() const;
  double Unrealized() const;
  int Held() const;                 // tickers with shares held
  int Working() const;              // working orders

private:
  Lane &LaneFor(const std::string &ticker, int secs);
  void Apply(const TraderEvent &ev);
};

// Reads new lines of a growing file, keeping a partial last line for the next read
class FileTail {
public:
  explicit FileTail(const std::string &path = std::string()) : path_(path) { }
  void Reset(const std::string &path) { path_ = path; offset_ = 0; partial_.clear(); lines_ = 0; }
  // Appends whole new lines to out; returns the number added (0 when nothing new).
  // A file that got shorter (rotated or rewritten) is read again from the start
  // and *restarted is set.
  size_t Read(std::vector<std::string> &out, bool *restarted = nullptr);
  const std::string &Path() const { return path_; }
  size_t Lines() const { return lines_; }

private:
  std::string path_;
  unsigned long long offset_ = 0;
  std::string partial_;
  size_t lines_ = 0;
};

// Quote file of the SIP quote poller (screeners/sip/quotes/YYYY-MM-DD.csv:
// Time,Ticker,Price,Volume), kept as a price series per ticker
class QuoteSeries {
public:
  void Reset(const std::string &path) { tail_.Reset(path); series.clear(); header_ = false; }
  bool Update();                    // true when new quotes were read
  std::map<std::string, std::vector<std::pair<int, double>>> series;

private:
  FileTail tail_;
  bool header_ = false;
};

// The trader's event file of one day, read as it grows
class TraderSource {
public:
  // side: "long" (<day>.jsonl), "short" (<day>_short.jsonl, the short trader) or "night" (night/<evening>.jsonl,
  // the overnight trader: times after midnight are kept as 24:00 + the clock, so a night reads in order); quote_root: where the quote
  // poller writes (the main data root: a dev core reads production's quotes), "" = root
  void Open(const std::string &root, const std::string &api, const std::string &mode, const std::string &day,
            const std::string &side = "long", const std::string &quote_root = "");
  bool Poll();                      // reads new lines; true when anything changed
  bool FileExists() const;

  std::string root, api, mode, day, side = "long";
  std::vector<TraderEvent> events;
  FileTail tail;
  QuoteSeries quotes;
};

// A whole past (or current) day, read once; false when it has no event file
bool LoadTraderDay(const std::string &root, const std::string &api, const std::string &mode,
                   const std::string &day, TraderDay &out,
                   const std::string &side = "long");

std::string SessionName(int secs);  // Pre-market, Day, After hours, Overnight (20:00-04:00; the night ledger's
                                    // times after midnight run on from 24:00)

// Paths under the OSA data root
std::string DefaultDataRoot();                       // $OSA_DATA or ~/osa_data
std::string TraderEventFile(const std::string &root, const std::string &api,
                            const std::string &mode, const std::string &day, const std::string &side = "long");
std::string QuoteFile(const std::string &root, const std::string &day);
std::vector<std::string> TraderDays(const std::string &root, const std::string &api,
                                    const std::string &mode, const std::string &side = "long");   // newest first

// The SIP model cores (python cores/registry.py): $OSA_DATA/cores/registry.json names them and the production
// core, which runs on the main data root; every other (dev) core has its own root, $OSA_DATA/cores/<name>.
// No registry: one core, public, production. run_mode from cores/<name>/core.json (production paper, dev virtual).
struct CoreInfo {
  std::string name, role, run_mode, data_mode, owner, root;
  bool production = false;
  std::string Label() const;        // "public (production, paper)"
};
std::vector<CoreInfo> LoadCores(const std::string &main_root);   // production first, then by name
CoreInfo FindCore(const std::string &main_root, const std::string &name);   // "" = the production core
std::string Today();                                 // YYYY-MM-DD, local time

// The SIP trader's API stack (python broker/apis API_NAMES): every broker trades in parallel with its own
// trading profiles. WeBull is built; the others are frameworks until their broker code is written.
struct Broker { const char *api, *title; bool built; };
extern const Broker BROKERS[5];
const Broker *FindBroker(const std::string &api);    // nullptr for an unknown name
// A broker's own folder of trading profiles, kill switches and locks: trading/ for WeBull, else trading/<api>
std::string BrokerOwnDir(const std::string &root, const std::string &api);
int NowSeconds();                                    // local clock seconds

} // namespace osamon

#endif // __OSAMON_TRADER_MODEL_HPP__
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
