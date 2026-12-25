// SPDX-License-Identifier: GPL-3.0-or-later
// picks.h: the hot picks (docs/lists.md "Hot picks"). A pick request is one line of picks/requests.jsonl (append
// only, under the folder lock); active.json is their fold at a time: one pick per ticker, a manual pick wins over a
// feed pick and a feed never overwrites it, a manual remove keeps the feeds out of that ticker until its own expiry.
// The SIP plan producer reads active.json (the old OSA's picks/active.json contract, field for field).
//
// Times are naive US Eastern wall clock text without a zone ("2026-12-14T20:01:56"), as the old OSA writes them.
// Every JSON object keeps the old OSA's key order (json.dumps of a dict built key by key), so the files are byte-equal.
#ifndef OSA_LISTS_PICKS_H
#define OSA_LISTS_PICKS_H

#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include "lists_common.h"
#include "types.h"

namespace osa::lists::picks {

// A request the caller got wrong (exit 64); file errors are std::runtime_error (exit 1)
struct PickError : std::runtime_error {
  using std::runtime_error::runtime_error;
};

constexpr double SIZE_MIN = 0.1, SIZE_HARD_MAX = 3.0;
constexpr int MANUAL_PRIORITY = 5, FEED_PRIORITY = 1, REASON_MAX = 300;

// A naive US Eastern time: the wall clock's seconds counted as if it were UTC
using Naive = long long;
Naive naive_of(Ts utc);
std::string iso(Naive n);                                   // datetime.isoformat() of a whole-second time
// datetime.fromisoformat: a naive text as is, an aware one (Z, +hh:mm, -hh:mm) moved to US Eastern; fractions of a
// second dropped. nullopt when it is not a time.
std::optional<Naive> parse_naive(const std::string &text);

// The end of the next session named pre (09:30), regular (the close), post or day (the post session's end) after now,
// on an NYSE trading day (cal::)
Naive session_end(Naive now, const std::string &which);
// "day" (the default), pre, regular, post or an ISO time in the future
Naive resolve_expires(const std::string &expires, Naive now);

bool is_manual(const std::string &source);                  // "manual:<user>"
std::string normalize_ticker(const std::string &ticker);    // strip, upper; ^[A-Z][A-Z0-9.-]{0,9}$ or PickError
// manual:<user>: the user given, else $OSA_PICKS_USER, else the login name, else "user"; [A-Za-z0-9_.@-], 40 chars
std::string manual_source(const std::string &user);

struct RequestArgs {
  std::string ticker, action = "add", side = "long", reason, source, expires = "day";
  double size_factor = 1.0;
  std::string sessions;                 // "pre,regular,post" or empty (all three)
  std::optional<long long> priority;    // empty: 5 for a manual pick, 1 for a feed
  std::string target_id;                // remove --id
  std::string id_suffix;                // the id's 6 hex characters (tests); empty: random
};
// picks.make_request: the request line (an ordered object) or PickError
OJ make_request(const RequestArgs &a, Naive now);

bool valid_line(const OJ &r);
// The request lines of a requests.jsonl text; what is not JSON or not a request is skipped with a warning
std::vector<OJ> parse_requests(const std::string &text, const std::string &label, std::vector<std::string> *warnings);

struct Fold {
  std::vector<OJ> picks;   // the active picks: manual first, priority high first, the oldest, the ticker
  OJ blocked;              // {ticker: until} of the manual removes keeping the feeds out now
};
Fold fold_state(const std::vector<OJ> &requests, Naive now);
// active.json at now: {"generated", "picks", "blocked", "counts"}
OJ active_doc(const std::vector<OJ> &requests, Naive now);
std::string active_text(const OJ &doc);   // json.dumps(doc, indent=1) + "\n"
std::string request_line(const OJ &r);    // json.dumps(r) + "\n"

// ---- the folder (<staging>/picks) ----
std::string requests_path(const std::string &folder);
std::string active_path(const std::string &folder);
std::vector<OJ> read_requests(const std::string &folder, std::vector<std::string> *warnings);
// Appends the requests under the folder lock and rewrites active.json (atomic); returns the new active doc
OJ append(const std::string &folder, const std::vector<OJ> &requests, Naive now);
OJ write_active(const std::string &folder, Naive now);
OJ read_active(const std::string &folder);   // {} when missing or not JSON

std::string list_line(const OJ &p);           // one line of `picks list`

// ---- the news hot path's picks (A197; the old OSA cpp/osa_news_hot/worker.h add_pick_reason)
// the old OSA's hot worker ran `osa_sip_picks add SYM --reason R --expires day --user USER --priority 3` with R the first
// 200 code points of its reason: a manual:<user> pick (news_hot, pm_trigger, gap_plan) for the day at priority 3
constexpr int HOT_PICK_PRIORITY = 3;
constexpr size_t HOT_REASON_MAX = 200;
OJ hot_pick(const std::string &sym, const std::string &reason, const std::string &user, Naive now, const std::string &id_suffix = "");
// the adds of `source` created in the hour before now (the old OSA's pm_budget window: now - created <= seconds)
size_t adds_since(const std::vector<OJ> &requests, const std::string &source, Naive now, long long seconds);

}  // namespace osa::lists::picks

#endif
