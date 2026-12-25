// SPDX-License-Identifier: GPL-3.0-or-later
// The whole US market in small files an AI core can read, and the list of stocks a screener picked (CHANGELOG A469,
// docs/ai_cores.md "The market table"). Made from files the old OSA's collectors already write: no request is sent.
#ifndef OSA_MARKET_TABLE_H
#define OSA_MARKET_TABLE_H

#include <map>
#include <string>
#include "calendar.h"
#include "json_io.h"
#include "types.h"

namespace osa {

// $OSA_PROD_DATA/market/table: all.csv (by symbol) and the same rows by change, dollar volume and gap (largest first).
// The first line of each file: "# market_table/1 <ET time of the snapshot> rows=<n> screener=<ET time | none>".
std::string market_table_dir(const std::string &prod_data);

// Written from the newest snapshot at or before `now`; nothing is done while that snapshot is the one written last.
// false (and why): there is no snapshot that can be read; the files stay as they are.
bool refresh_market_table(const std::string &osa_data, const std::string &prod_data, Ts now, std::string *why = nullptr);

// Of the last refresh in this process: the snapshot's time (0 = none), and the last trade of a stock and when it was
// made (0 = not known). A first price for planning, never a fill: fills wait for the feed's own bars.
Ts market_table_time();
Px table_price(const std::string &symbol, Ts *time = nullptr);

// A493: each stock's theme from the screener's newest list of its universe at or before `now`: "fund" (an exchange traded
// fund), else its sector in small letters; a stock without one is not in it
std::map<std::string, std::string> universe_themes(const std::string &osa_data, Ts now);

// Whether a stock's shares can be borrowed, as the asset list kept once a day says (var/osa_sip/cache/alpaca_assets.json,
// A470): "easy", "hard" (shortable, not easy to borrow), "no", or "" when the list does not say
std::map<std::string, std::string> borrow_list(const std::string &osa_data);

// screen/1: what a screener picked, best first. picks: symbols, or {"symbol" (or "ticker"), "side", "score", "reason"};
// one without a valid symbol is left out alone (*left_out: how many). Written to
// $OSA_PROD_DATA/screeners/<screener>/screen.json (whole) and appended to <day>.jsonl. An empty list is an answer too.
J clean_screen_picks(const J &picks, int *left_out = nullptr);
bool write_screen(const std::string &prod_data, const std::string &screener, Ts now, Ts table_time, const J &picks,
                  const std::string &reason, std::string *why = nullptr);

}  // namespace osa

#endif
