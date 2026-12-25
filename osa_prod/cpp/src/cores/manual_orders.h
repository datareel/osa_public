// SPDX-License-Identifier: GPL-3.0-or-later
// manual_orders.h: the owner's manual orders (the osa_manual_trade window). The window writes one request file
// $OSA_PROD_DATA/cores/<core>/manual/requests/<id>.json (schema manual_order/1, written atomically); the manager takes
// the requests of a running core in id order, one at a time, at the start of the next minute it trades, records
// each in the day's inputs.jsonl (a restart applies it again at the same minute), applies it through the core's
// executor and Session risk gate, journals a decision with source "manual", and moves the request to
// manual/done/<id>.json with its result {status placed|done|refused|error, reason, at}.
// Actions: buy (shares or dollars, a limit or none = the last price, a stop required, a target optional), short (the
// same for a short sale: the stop over it, the target under it; only a core with trade.allow_short), sell (all
// or part of a position the core holds, long or short, a limit or the market; its stop and targets are cancelled
// first and come back for a part left), cancel (the ticker's working entry orders), flatten (every position and
// working entry of the core), levels (a held position's new stop and / or target), and the owner's controls (A485,
// trading/owner_controls.h): pause / resume (session all, pre, regular or post), block / unblock (a ticker), size (a part
// of the size of new entries in a ticker, or with no symbol in every stock; 1 = full again). After a manual sell or cancel the model does not enter that ticker again today.
#ifndef OSA_MANUAL_ORDERS_H
#define OSA_MANUAL_ORDERS_H

#include <string>
#include <vector>

#include "strategy.h"

namespace osa {

struct ManualRequest {
  std::string id, core, action, symbol, note, created, session;
  long long shares = 0;
  double dollars = 0, limit = 0, stop = 0, target = 0, part = 0;
  Ts created_t = 0;
};

// false with why: a request that is not manual_order/1 (it is answered "error")
bool parse_manual_request(const J &j, ManualRequest &r, std::string &why);
// Apply one request at ctx.now(); the result {status, reason}. max_age_min: an older request is refused ("stale")
J apply_manual_request(Strategy &st, StrategyContext &ctx, const ManualRequest &r, int max_age_min = 30);
// The request files waiting for a core, in id order (temporary files skipped)
std::vector<std::string> manual_request_files(const std::string &core_dir);
// Answer a request: manual/done/<id>.json = the request + "result", then the request file is removed
bool answer_manual_request(const std::string &core_dir, const std::string &file, const J &request, const J &result);

}  // namespace osa

#endif
