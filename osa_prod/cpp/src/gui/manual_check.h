// SPDX-License-Identifier: GPL-3.0-or-later
// manual_check.h: what to look at before a manual ticket is sent (A464; the manual trade window and `osa order`).
// These are notes, never refusals: build_manual_request refuses what cannot be a request, the core's own risk gate
// decides, and the person sends it or not. Files only, no broker and no fetch.
#ifndef OSA_MANUAL_CHECK_H
#define OSA_MANUAL_CHECK_H

#include <string>
#include <vector>

#include "gui_model.h"

namespace osagui {

struct LivePrice {
  double price = 0;      // 0: none known today
  Ts t = 0;              // when it was good (a minute bar: its end)
  std::string source;    // "price feed" | "quotes" | "the core's last bar"
};
// The newest price of a stock today: the price feed's bars (<osa data>/market/feed/<day>/bars.jsonl), the quote poller
// (<osa data>/screeners/sip/quotes/<day>.csv) or the core's own last bar, whichever is latest
LivePrice live_price(const std::string &data, const std::string &osa_data, const std::string &core, const std::string &symbol, Ts now);

// "" or why the stock is halted now: today's newest exchange halt in the news store with no resume time passed
std::string stock_halted(const std::string &data, const std::string &symbol, Ts now);

// The notes on a ticket: HALT on, the manager stopped, the stock halted, no or an old price, a limit far from the
// price, trading outside the regular session, more shares than held, more than the cash. Empty: nothing to say
std::vector<std::string> ticket_notes(const std::string &data, const ManualOrder &o, const LivePrice &live, Ts now);

}  // namespace osagui

#endif
