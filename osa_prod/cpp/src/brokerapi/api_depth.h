// SPDX-License-Identifier: GPL-3.0-or-later
// api_depth.h: the Webull Level 2 book read, a SHADOW only (CHANGELOG A90, docs/brokers.md "Level 2 shadow").
// the old OSA's depth_quote (cpp/osa_trader/broker_webull.h WebullBroker::depth_quote and DepthReader) with its API
// settings depth_shadow / depth_levels and the "depth" rate window, and its forecast_level2 labels file
// (cpp/osa_trader/trader_place.inc). Nothing here feeds a decision: no core, gate, sizing or exit reads it.
//
// The request (the old OSA's, one symbol):   {"symbol": "ABC", "category": "US_STOCK", "depth": N,
//                                           "overnight_required": false}
// The answer (Webull's):                  {"asks": [{"price", "size"}...], "bids": [...]} (one object, a list, or
//                                           under "data"); parsed to bids high -> low, asks low -> high, at most N
//                                           levels a side.
//
// The gate, in this order, before any key is read (the first "no" ends it: no key, no call, not even a read):
//   1. depth_shadow true in etc/webull_depth.json (the data root's copy, else the repository's);
//   2. no HALT ($OSA_PROD_DATA/brokers/HALT: the old OSA's halt turns every switch off);
//   3. the owner's Webull live switch at "view" or "on" in $OSA_PROD_DATA/etc/broker_switches.json
//      ({"switches": {"webull": {"live": "off" | "view" | "on"}}}, the old OSA's live_switches.json shape; missing,
//      unreadable or anything else = off; never written by code). The Level 2 read is a view-level read on the
//      live key, as the old OSA's docs/safeguards.md says;
//   4. the broker network switch etc/broker_network.json on (the switch that holds the Webull bridge);
//   5. room in the rate window (rate_calls a rate_window_sec, counted from depth_calls.jsonl, so it holds across
//      runs).
// Then the live app key and secret (WEBULL_LIVE_APP_KEY / _SECRET: a market-data use of the live key only, no
// account id, no session token, as the old OSA's DepthReader) are read from the environment function and handed to the
// transport. Every error text is redacted of both before it is kept or printed.
//
// What is written (Webull's Level 2 terms allow no storage or display of the book, so as in the old OSA no price,
// size, level or count is written anywhere):
//   <output root>/proc/osa_forecast/<day>/level2.jsonl   the old OSA's forecast_level2 line (buckets only), written
//                                                         only for a Level 2 read with a full-book bucket
//   $OSA_PROD_DATA/brokers/webull/live/depth_calls.jsonl   one line per attempt (time, symbol, ok / error class,
//                                                         levels asked); the rate window counts these
#ifndef OSA_API_DEPTH_H
#define OSA_API_DEPTH_H

#include <functional>
#include <ostream>
#include <string>
#include <utility>
#include <vector>

#include "api_broker.h"
#include "calendar.h"
#include "types.h"

namespace osa {
namespace brokerapi {

// ---- settings (etc/webull_depth.json; the old OSA's API settings depth_shadow / depth_levels and its "depth" window)
constexpr int kDepthLevelsMax = 50;
struct DepthOptions {
  bool depth_shadow = true;        // the old OSA default true; the gate's other switches are off as shipped
  int depth_levels = 50;           // 1-50 (the owner: Level 2 = 50 levels; the old OSA's default is 20)
  int rate_calls = 60;             // 1-60 calls ...
  int rate_window_sec = 60;        // ... in 60-600 s (the old OSA live: 60 a 60 s; a setting can only tighten it)
  int max_symbols = 4;             // 1-50 names a run (the old OSA: 4 held names a pass, book-read at most 15; Level 2
                                   // trading: the day list and the open day positions, etc/webull_depth.json 40)
  bool wanted_list = false;        // 12/24: read the wanted list (level2_book.h: entries refused for no fresh book)
                                   // right after the held names; default OFF
};
std::string depth_options_path(const std::string &repo, const std::string &prod_data);   // the copy that counts ("" none)
// Every key checked: unknown keys, credential-like keys, wrong kinds and out-of-range values are refused (errors)
bool parse_depth_options(const Json &j, DepthOptions &out, std::vector<std::string> &errors);
bool load_depth_options(const std::string &repo, const std::string &prod_data, DepthOptions &out, std::vector<std::string> &errors);

// ---- the owner's Webull live switch (the old OSA's levels)
enum class SwitchLevel { Off, View, On };
const char *level_name(SwitchLevel l);
std::string broker_switches_path(const std::string &prod_data);   // $OSA_PROD_DATA/etc/broker_switches.json
SwitchLevel webull_live_level(const std::string &prod_data, std::string *why = nullptr);

// ---- the request and the answer
Json depth_request(const std::string &symbol, int levels);     // the old OSA's query, the symbol upper case
struct Level {
  double price = 0, size = 0;
};
struct Book {
  std::vector<Level> bids, asks;   // bids high -> low, asks low -> high
};
// the old OSA's parse_book, then at most `levels` a side
Book parse_depth(const Json &body, int levels);
// the old OSA's narrative buckets that one snapshot gives (book, spread, imbalance, full_book, the walls within 2 %);
// the ones that need history or the tape (spread_trend, the wall tracker, turnover, tape_side) stay "unknown"
Json depth_buckets(const Book &b);
// Level 2 trading (docs/level2.md): the numbers a decision reads, all derived (ratios and percents, never a price,
// size, level or count of the book): {book, full_book, imbalance, spread, wall_above, wall_below, ratio (all bid
// shares / all ask shares), near_ratio (within 2 % of the inside), spread_pct}; a ratio without both sides is left out
Json depth_metrics(const Book &b);
// $OSA_PROD_DATA/var/level2/<day>.jsonl: one depth_metrics line a read, with t (epoch), time (ET) and symbol
std::string level2_metrics_path(const std::string &prod_data, const std::string &day);
// $OSA_PROD_DATA/var/level2/backoff.json: {"until": epoch} after Webull refused a read for its rate
std::string level2_backoff_path(const std::string &prod_data);
constexpr int kRateBackoffSec = 120;
// the old OSA's forecast_level2 line: {time, ticker, source, core, full_book, imbalance, spread, spread_trend,
// sell_wall_price_up, buy_wall_price_down, turnover_vs_spread, wall_above_within_pct, wall_below_within_pct,
// spoof_seen, tape_side}. time: US Eastern YYYY-MM-DDTHH:MM:SS
Json shadow_line(const std::string &ticker, const Json &buckets, Ts now, const std::string &source = "depth_shadow",
                 const std::string &core = "main");
std::string shadow_path(const std::string &out_root, const std::string &day);   // <root>/proc/osa_forecast/<day>/level2.jsonl
std::string depth_calls_path(const std::string &prod_data);

// ---- the read
// The transport: one depth_quote with the keys {name: value}; throws BrokerError on a refusal. As shipped the osa
// command makes it the Webull bridge (bridge_depth_transport); tests hand in a stub.
using DepthTransport = std::function<Json(const Json &request, const std::vector<std::pair<std::string, std::string>> &keys)>;
using EnvFn = std::function<std::string(const std::string &)>;

struct DepthGate {
  bool go = false;
  std::string why;                 // why not (or "view" / "on")
  SwitchLevel level = SwitchLevel::Off;
};
// A501: the day's symbols Webull's depth read refused as INVALID_SYMBOL (var/level2/not_symbols_<day>.json,
// {"symbols": [...]}): later runs that day skip them without a call, and the run does not fail on them
std::string level2_not_symbols_path(const std::string &prod_data, const std::string &day);
bool depth_not_a_symbol(const std::string &error_class, const std::string &error);
// Steps 1-4 of the gate (no key read, no call, nothing written)
DepthGate depth_gate(const std::string &repo, const std::string &prod_data, const DepthOptions &o);

struct DepthRead {
  std::string symbol;
  bool called = false;             // the transport was used
  bool ok = false;
  bool written = false;            // a level2.jsonl line
  int bids = 0, asks = 0;          // levels parsed (kept in memory only, reported to the caller)
  Json buckets;
  Json metrics;                    // depth_metrics (Level 2 trading)
  std::string error, error_class;  // redacted
  bool not_a_symbol = false;       // A501: Webull answered INVALID_SYMBOL (kept off the day's reads, not a failure)
};
struct DepthRun {
  DepthGate gate;
  std::vector<DepthRead> reads;
  bool keys_read = false;
  std::string error;               // redacted
  bool window_full = false;        // our own rate window held the rest back: said, not a failure (Webull refused nothing)
};
struct DepthRunOptions {
  std::string repo, prod_data, out_root;   // out_root "": no level2.jsonl (tests of the read alone)
  std::string protected_root;           // the old OSA's data root: never written unless handed over (output_root.h)
  std::vector<std::string> symbols;
  Ts now = 0;
  // 12/24: every call was stamped with the run's start, so a run that started early counted the whole previous run
  // (stamped at its start) and stopped after about 10 (49, 10, 49, 10 a minute). Each call is now stamped with clock()
  // (its real time; none: now, as a replay of one instant), and when the window is full the run waits for the oldest
  // call to leave it, through sleep_sec, while that ends by deadline (0 or no sleep_sec: no waiting, the rest skipped)
  std::function<Ts()> clock;
  std::function<void(int)> sleep_sec;
  Ts deadline = 0;
};
// The gate, then (go) the keys, then one read a symbol (at most max_symbols, while the rate window has room: rate_calls
// in any rate_window_sec by the calls' own times, a call of second S counted through S + rate_window_sec)
DepthRun run_depth_shadow(const DepthRunOptions &ro, const DepthOptions &o, const EnvFn &env, const DepthTransport &transport);

// The SIP day list's tickers (<out_root>/screeners/sip/reports/sip_daytrade_top10.csv, column Ticker), in order
std::vector<std::string> day_list_symbols(const std::string &out_root);
// The day cores' held (long and short) and working order symbols ($OSA_PROD_DATA/var/cores/day_symbols.json and
// day_symbols_ai.json, the managers' A123 files), upper case, in order, no repeats
std::vector<std::string> day_position_symbols(const std::string &prod_data);
// The AI cores' candidates (core.json model ai_trader or hold_ai; model_want "" both, else that model only): the tickers
// of "candidates" and "ideas" in each one's newest context of the day, upper case, cores in name order, no repeats
std::vector<std::string> ai_candidate_symbols(const std::string &prod_data, const cal::Date &day, const std::string &model_want = "");
// The symbols of one depth run, at most max_symbols: 1) held, 1b) the wanted list (wanted_list on: the stocks an entry
// was refused for with no fresh book, newest first), 2) the day AI candidates, 3) the day list in turn (the next ones
// each minute, by now), 4) the hold AI ideas with the room left
std::vector<std::string> depth_symbols(const std::vector<std::string> &held, const std::vector<std::string> &ai,
                                       const std::vector<std::string> &day_list, int max_symbols, Ts now,
                                       const std::vector<std::string> &hold_ai = {}, const std::vector<std::string> &wanted = {});
// `osa broker depth-shadow [--symbols A,B] [--dry-run]`: the options, the gate (printed), then the reads through
// the bridge. Symbols: --symbols, else the day list, max_symbols a run in turn (minute by minute). --dry-run: the
// gate and the symbols only (no key read, no call). Exit 0: read, or the gate said no; 1: a read failed; 2: a bad
// settings file or option.
int depth_shadow_command(const std::vector<std::string> &args, const std::string &repo, const std::string &prod_data,
                         const std::string &osa_data, Ts now, std::ostream &out, std::ostream &err);

// The Webull bridge as the transport (python/osa_broker, --api webull_depth --mode live --read-only): started on
// the first read only, its keys over stdin only; one bridge for the run
DepthTransport bridge_depth_transport(const std::string &repo, double timeout_sec = 30);

}  // namespace brokerapi
}  // namespace osa

#endif
