// SPDX-License-Identifier: GPL-3.0-or-later
// api_watchlist.h: a SIP core's current picks pushed to one of the owner's Webull watch lists (CHANGELOG A211,
// docs/lists.md "The Webull watch list"). the old OSA's automate/osa_webull_watchlist.sh and
// python/osa_webull_watchlist/watchlist.py, which its SIP manager ran after each of a core's list runs.
//
// A WATCH LIST write only, never an order: the transport accepts exactly the six watch-list calls in
// watchlist_calls() (list the watch lists, create one, read one's symbols, add, remove, re-sort) and refuses any
// other call name before it is sent; the bridge side (python/osa_broker/osa_broker/webull_watchlist.py, --api
// webull_watchlist) serves only those, and has no order, account, position, delete or rename call.
//
// The config (the old OSA's file and place): <core root>/etc/webull_watchlist.json, the core root being the output
// root for the production core ("main") and <output root>/cores/<osa_core> for a core's own lists:
//   {"list": "OSA SIP", "top": 10, "pull": {"Today": "etc/max_price_exempt.txt"}}
// No file, nothing done for that core. "pull" (optional): the symbols of those Webull lists written to those files
// under the core root, one a line (the old OSA's pull, done before the push and not on a dry run).
//
// The picks (the old OSA's): the list the core's trader trades at that time, sip_daytrade_top10_pre.csv before 09:30,
// sip_daytrade_top10.csv 09:30-16:00, sip_daytrade_top10_post.csv after (US Eastern), under
// <core root>/screeners/sip/reports, in DT_Rank order, each symbol once, the first `top`. The watch list is created
// when it is missing, then made exactly those picks in that order (removed: the ones not picked; added: the new
// ones; the rest re-sorted; sort 100 - rank index, as the old OSA).
//
// The gate, before any key is read (the first "no" ends it: no key, no call, nothing written but the reason):
//   1. no HALT ($OSA_PROD_DATA/brokers/HALT);
//   2. the owner's Webull live switch at "view" or "on" ($OSA_PROD_DATA/etc/broker_switches.json, api_depth.h): the
//      watch-list API takes the live app key only, and the old OSA loaded that key only at view or on;
//   3. the broker network switch etc/broker_network.json on (the switch that holds the Webull bridge).
// Then the live app key and secret (WEBULL_LIVE_APP_KEY / _SECRET; names only here: the values come from the
// process environment, which the key store fills) go to the transport. Every error text is redacted of both.
//
// When: once per list run. A push is made when the picks file of the time (its path, size and modification time)
// differs from the last ok push's; a failed push for the same file is tried again after kWatchlistRetrySec.
//
// What is written:
//   <core root>/var/osa_webull_watchlist/last.json        the old OSA's record of the last ok push (list, removed,
//                                                          added, now, pulled, time, source, dry_run) + source_stamp
//   <core root>/var/osa_webull_watchlist/attempt.json      the last failed push (source_stamp, time, error)
//   $OSA_PROD_DATA/brokers/webull/live/watchlist_calls.jsonl one line per bridge call (time, core, call, result)
#ifndef OSA_API_WATCHLIST_H
#define OSA_API_WATCHLIST_H

#include <functional>
#include <ostream>
#include <string>
#include <utility>
#include <vector>

#include "api_broker.h"
#include "api_depth.h"
#include "types.h"

namespace osa {
namespace brokerapi {

constexpr int kWatchlistTopMax = 50;      // the old OSA: no cap (default 10); a watch list of the day's picks
constexpr int kWatchlistPullMax = 5;      // lists pulled a run (the old OSA: no cap; the owner's one is "Today")
constexpr Ts kWatchlistRetrySec = 15 * 60;

// ---- the config (<core root>/etc/webull_watchlist.json)
struct WatchlistConfig {
  std::string list;                                        // the Webull watch list's name
  int top = 10;                                            // 1-kWatchlistTopMax
  std::vector<std::pair<std::string, std::string>> pull;   // {Webull list name, file under the core root}
};
// Unknown keys, credential-like keys, wrong kinds, an empty name, out-of-range top and a pull file that is not a
// plain relative path under the core root are refused (errors)
bool parse_watchlist_config(const Json &j, WatchlistConfig &out, std::vector<std::string> &errors);
std::string watchlist_config_path(const std::string &core_root);

// ---- the cores: "main" (the output root) and each <out_root>/cores/<name> with the config file; only = one core
struct WatchlistTarget {
  std::string core, root;
};
std::vector<WatchlistTarget> watchlist_targets(const std::string &out_root, const std::string &only = "");

// ---- the picks
struct WatchlistPicks {
  std::vector<std::string> symbols;
  std::string source;   // the CSV read (or that would be read)
  std::string stamp;    // "<size>:<mtime ns>" of the source ("" missing)
};
std::string picks_file_for(int et_minutes, int close_minute = 960);   // the old OSA's file of the time (minutes after midnight, US Eastern)
WatchlistPicks watchlist_picks(const std::string &core_root, int et_minutes, int top, int close_minute = 960);

// ---- the calls (the only ones there are)
const std::vector<std::string> &watchlist_calls();   // watchlists, watchlist_create, watchlist_items, watchlist_add,
                                                     // watchlist_remove, watchlist_sort
using Keys = std::vector<std::pair<std::string, std::string>>;
// One bridge call {call, args} with the keys; throws BrokerError on a refusal. As shipped: the Webull bridge
// (bridge_watchlist_transport); tests hand in a stub.
using WatchlistTransport = std::function<Json(const std::string &call, const Json &args, const Keys &keys)>;

// The diff the old OSA made (pure): what to remove, add and re-sort to make `old` exactly `want` in that order
struct WatchlistDiff {
  std::vector<std::string> removed, added;
  Json add = Json::array(), sort = Json::array(), remove = Json::array();   // the instruments of each call
};
WatchlistDiff watchlist_diff(const std::vector<std::string> &old, const std::vector<std::string> &want);
// The watch lists' answer (name, watchlist_id as Webull gave it); a list, or under "data" / "watchlists"
std::vector<std::pair<std::string, Json>> parse_watchlists(const Json &body);
// One list's symbols in the answer's order; a list, or under "instruments" / "data"
std::vector<std::string> parse_instruments(const Json &body);

// ---- the gate
struct WatchlistGate {
  bool go = false;
  std::string why;
  SwitchLevel level = SwitchLevel::Off;
};
WatchlistGate watchlist_gate(const std::string &repo, const std::string &prod_data);

// ---- one run
struct WatchlistPush {
  std::string core, root, list, source;
  bool due = false;          // a new list run since the last ok push (or --force)
  bool pushed = false;       // the list was made the picks
  bool created = false;
  std::vector<std::string> symbols, removed, added;
  Json pulled = Json::object();
  std::string skipped;       // why nothing was sent for this core
  std::string error;         // redacted
};
struct WatchlistRun {
  WatchlistGate gate;
  bool keys_read = false;
  int calls = 0;
  std::vector<WatchlistPush> pushes;
  std::string error;         // redacted
};
struct WatchlistRunOptions {
  std::string repo, prod_data, out_root;
  std::string protected_root;   // the old OSA's data root: never written unless handed over (output_root.h)
  std::string only_core;        // "" every core with a config
  Ts now = 0;
  bool force = false;           // push even when the picks file is the one of the last ok push
  bool dry_run = false;         // the gate, the configs and the picks only: no key read, no call, nothing written
};
WatchlistRun run_watchlist(const WatchlistRunOptions &ro, const EnvFn &env, const WatchlistTransport &transport);

// `osa broker watchlist [--core NAME] [--force] [--dry-run]`. Exit 0: pushed, nothing due, or the gate said no;
// 1: a push failed; 2: a bad config or option
int watchlist_command(const std::vector<std::string> &args, const std::string &repo, const std::string &prod_data,
                      const std::string &osa_data, Ts now, std::ostream &out, std::ostream &err);

// The Webull bridge as the transport (python/osa_broker, --api webull_watchlist --mode live --read-only): started
// on the first call only, its keys over stdin only; one bridge for the run. A call outside watchlist_calls() is
// refused here, before the bridge is started or written to.
WatchlistTransport bridge_watchlist_transport(const std::string &repo, double timeout_sec = 30);

}  // namespace brokerapi
}  // namespace osa

#endif
