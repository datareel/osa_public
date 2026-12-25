// screeners.h - the one active screener (the owner 12/23: "We can only have 1 active screener", "we should be able to
// use our rule based screener or any one of the AI screeners", "We can also set an API-key AI screener or any other AI
// agent screener").
//
// The registry, etc/screeners.json (screeners/1; $OSA_PROD_DATA/etc/screeners.json wins over the repo's):
//   {"schema": "screeners/1", "active": "rules",
//    "screeners": [{"name": "rules", "kind": "rules"},
//                  {"name": "ai_trader", "kind": "agent", "agent": "ai", "call": "core",
//                   "core": "ai_trader", "rpm": 0, "rpd": 0, "timeout_sec": 300, "stale_min": 30}, ...]}
// kind rules: our screener (sip_gather's screens stage, the SIP plan). kind agent: an AI agent's screen, written as
// screen/1 (below); "agent" names its login (ai, api, ...: the AI cooldown, ai_limits.h), "key" a key record
// NAME (etc/key_map.json; never a key), "call" how it is reached (core: an AI core's decisions write it; cli; api).
// Exactly one is active: "active" names it. Switching is editing that one value (hot: read at every check).
//
// The lease, $OSA_PROD_DATA/var/screeners/lease.json (screener_lease/1, under an flock): before any screener request
// the sender takes or renews it for its own name. It is granted only to the active screener; a holder that is no
// longer active loses it at once (its next check is refused), so two never send together.
//
// Fallback: an agent screener whose screen.json is missing, of another day, older than its stale_min (during the
// session, 04:00-20:00 ET) or failed is not used: the rules screener is, with the reason (the manager alerts it).
//
// screen/1 (written by market_table.h's write_screen; read here), one file per screener, replaced atomically:
// $OSA_PROD_DATA/screeners/<name>/screen.json, and each version
// appended to <name>/<day>.jsonl:
//   {"schema": "screen/1", "screener": "<name>", "day": "YYYY-MM-DD", "time": "<ET ISO>", "table_time": "<ET ISO>|null",
//    "picks": [{"symbol": "ABC", "side": "long"|"short", "score": <num|null>, "reason": "..."}], "why": "..."}
// Picks best first, no maximum; only symbol is required (side long by default). An empty list means "nothing today".
// A bad symbol is dropped with a note.
#pragma once

#include <string>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa {

struct ScreenerEntry {
  std::string name, kind = "rules", agent, model, call, key, core;
  int rpm = 0, rpd = 0, timeout_sec = 300;
  double stale_min = 30;
};

struct ScreenerRegistry {
  std::string active = "rules";
  std::vector<ScreenerEntry> entries;
  std::vector<std::string> errors;   // a bad file: its reasons (the repo's file, else the built-in rules-only one, is used)
  std::string path;                  // the file read ("" = built in)
  const ScreenerEntry *find(const std::string &name) const;
};

// The registry: $OSA_PROD_DATA/etc/screeners.json if valid, else <repo>/etc/screeners.json, else rules only
ScreenerRegistry load_screeners(const std::string &repo, const std::string &prod_data);
// One registry document's checks (empty: valid)
std::vector<std::string> check_screeners(const J &doc, ScreenerRegistry &out);

struct ScreenPick {
  std::string symbol, side = "long", reason;
  bool has_score = false;
  double score = 0;
};
struct ScreenResult {
  std::string screener, day, time, table_time, why;
  std::vector<ScreenPick> picks;
  std::vector<std::string> notes;   // the bad picks dropped
  J json() const;
};
// A screen/1 document: false (why) when it is not one; bad picks are dropped with a note, never the whole screen
bool parse_screen(const J &doc, ScreenResult &out, std::string *why = nullptr);
std::string screen_path(const std::string &prod_data, const std::string &name);
bool read_screen(const std::string &prod_data, const std::string &name, ScreenResult &out, std::string *why = nullptr);

struct ActiveScreener {
  std::string name = "rules";        // the screener in use
  std::string configured = "rules";  // the registry's "active"
  bool fallback = false;             // an agent screener was configured but is not usable: rules is used
  std::string why;                   // the fallback's reason
};
// The screener in use at now (the fallback rule above)
ActiveScreener active_screener(const ScreenerRegistry &reg, const std::string &prod_data, Ts now);

// The lease: true when `name` may send screener requests now (it is the active screener; the lease is taken or
// renewed for it). ttl_sec: how long a lease holds without renewal.
bool screener_lease(const std::string &repo, const std::string &prod_data, const std::string &name, Ts now, std::string *why = nullptr,
                    int ttl_sec = 900);

}  // namespace osa
