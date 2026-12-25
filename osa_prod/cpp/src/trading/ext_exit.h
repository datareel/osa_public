// SPDX-License-Identifier: GPL-3.0-or-later
// ext_exit.h: the price of an exit sent outside the regular session (a marketable limit, extended hours on) and its
// re-price ladder. A port of the old OSA's limit flatten (cpp/osa_trader/flatten_price.h FlattenPrice / assess /
// ladder_price, trader_flatten.inc sell_flatten / flatten_ladder / final_due), with the core's ExtExitSettings
// (core.json "ext_exit", settings.h) for the old OSA's ext_flatten_* settings. Pure: the PROD venue calls it, tests
// call it directly.
//
// What is the same as the old OSA (a sale; a buy to cover is the mirror):
//   reference  the last price (the old OSA: a fresh quote, else fresh bars, else the dry run's price, else the cost)
//   anchor     max(reference, the prior regular-session close); the floor = anchor x (1 - band_pct %)
//   suspect    a reference under the floor (a drop deeper than the band): the limit is held at the floor and an
//              alert says to sell by hand if the drop is real (the old OSA's "suspect, the floor stands")
//   target     the reference less slippage_pct %
//   step k     target x (1 - ladder_pct[k] %), never under the floor (k = 0 is the first limit)
//   final      after the last step, or when the session's end less final_lead_sec is within one ladder_sec:
//              target - max(target x final_pct %, final_cents), at most the last step's price, never under the floor
// What is not ported, and why: the bid inside the band and the extreme-drop confirmation (the SIP trade, recent
// bars near the drop). Both need a quote (bid, ask) and osa_prod never asks one (no market-data call: AGENTS.md rule 5,
// api_broker.h has no quote call). With no bid / ask, the old OSA's assess takes exactly the paths kept here: the
// target is the reference less the slippage, and a reference under the floor is suspect (its "book low" needs a
// bid and an ask under the floor).
#ifndef OSA_EXT_EXIT_H
#define OSA_EXT_EXIT_H

#include <string>

#include "calendar.h"
#include "json_io.h"
#include "settings.h"
#include "types.h"

namespace osa {

struct ExtExitPrice {
  bool buy = false;     // a buy (a cover): the mirror (a ceiling over min(reference, prior close))
  Px reference = 0;     // the last price (0: none, no limit can be made)
  Px prior = 0;         // the prior regular-session close (0: not known)
  Px anchor = 0;
  Px bound = 0;         // the floor of a sale (the ceiling of a buy); 0 with no anchor
  bool suspect = false; // the reference is past the band: the limit is held at the bound
  std::string note;
  J record() const;
};

ExtExitPrice ext_exit_assess(Side side, Px reference, Px prior_close, const ExtExitSettings &s);

struct ExtExitStep {
  Px limit = 0;         // 0: no price (no reference)
  bool final = false;   // the final marketable limit
};
// step 0 = the first limit; step >= ladder_pct.size() = the final one. reprice false: the reference less (plus)
// slippage_pct, no band, every step the same (the old OSA's flatten without ext_flatten_reprice)
ExtExitStep ext_exit_step(const ExtExitPrice &p, int step, const ExtExitSettings &s);

// The session `now` is in must have its final limit in: its end (pre: 09:30, post: the post-market end) less
// final_lead_sec is within one ladder_sec of now (the old OSA trader_flatten.inc final_due + flatten_ladder "due").
// The regular session: false (a market order goes there).
bool ext_exit_final_due(Ts now, const ExtExitSettings &s);

}  // namespace osa

#endif
