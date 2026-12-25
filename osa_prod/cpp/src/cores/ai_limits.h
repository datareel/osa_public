// SPDX-License-Identifier: GPL-3.0-or-later
// ai_limits.h - one shared cooldown per AI agent login after a rate limit or overload answer (the owner 12/23: "it's
// not the AI costs it the rate limits").
//
// Every osa_prod AI call of one agent (ai_cli: the AI Trader's decisions and reviews, the hold AI cores, an agent screener; ai_api: the api backend) goes
// through the same login, so one file per agent holds the cooldown for all of them:
//   <dir>/<agent>.json        {"schema": "ai_limit/1", "blocked_until", "blocked_until_et", "strikes", "last", "reason"}
//   <dir>/<agent>.json.lock   the flock every reader and writer holds
// <dir> is $OSA_PROD_DATA/var/ai_limits (set_ai_limits_dir overrides it; empty: no cooldown at all).
//
// Rules: an answer that says the login is rate limited, over its usage limit or overloaded (HTTP 429 / 529, "usage
// limit", "rate limit", "overloaded") blocks the agent until the reset time the answer names, else for base_sec
// doubled per such answer in a row, at most cap_sec. While blocked no call of that agent starts: the caller gets
// "<agent> rate limited until HH:MM ET (...): no call" and skips the call (no retry loop; the next due call after the
// block is the retry). Any normal answer clears the count. A call that fails for another reason does not touch it.
#pragma once

#include <string>

#include "json_io.h"
#include "types.h"

namespace osa {

struct AiLimitSettings {
  int base_sec = 300;    // 5 minutes after the first limit answer
  int cap_sec = 3600;    // at most 60 minutes
};

// The folder of the cooldown files: set_ai_limits_dir's value if set (tests), else $OSA_PROD_DATA/var/ai_limits, else
// "" (no cooldown). Shipped off: the data root's etc/ai_limits.json {"enabled": true} turns it on (no file: off)
std::string ai_limits_dir();
inline bool ai_limits_on() { return !ai_limits_dir().empty(); }
void set_ai_limits_dir(const std::string &dir);
void reset_ai_limits_dir();   // tests: back to the data root's choice

// Why a call of `agent` may not start now ("" = it may)
std::string ai_limit_why(const std::string &agent, Ts now);

// The AI CLI's JSON reply (--output-format json) or its raw text: true when it says the login is rate limited
// or overloaded; reset_at gets the reset time it names (unix seconds; 0 = none), what a short reason
bool cli_reply_limited(const std::string &reply_text, Ts &reset_at, std::string &what);

// A limit answer: block the agent (the reset time if given and later than now, else the backoff); returns the
// blocked-until time. A normal answer: clear the count (no write when there is nothing to clear)
Ts ai_limit_hit(const std::string &agent, Ts now, Ts reset_at, const std::string &what, const AiLimitSettings &s = {});
void ai_limit_ok(const std::string &agent);

}  // namespace osa
