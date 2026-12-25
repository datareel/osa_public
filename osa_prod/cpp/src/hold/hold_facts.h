// SPDX-License-Identifier: GPL-3.0-or-later
// hold_facts.h: what the hold AI is told about each stock besides prices of its own book (CHANGELOG A462): the plan
// book's own words (name, reasons, rating, notes, warnings), the next earnings date and sector, the short interest,
// how the price moved, and the stock's news. Files only: no fetch and no AI call. Anything not known is left out.
//   <reports>/<m>_plans.json, <reports>/<m>_candidates.csv   the plan run's files (hold_plans.h)
//   <osa data>/market/inputs/inputs.json                      the profile table (sector, industry, short interest)
//   <osa_prod data>/news/items/<US Eastern day>.jsonl               the news service's day files (news_item.h)
// The AI's decision is recorded in the morning step, so a rebuild never reads these files again.
#ifndef OSA_HOLD_FACTS_H
#define OSA_HOLD_FACTS_H

#include <functional>
#include <set>
#include <string>

#include "calendar.h"
#include "json_io.h"
#include "types.h"

namespace osa {

constexpr int kHoldNewsDays = 5;          // today and the 4 calendar days before it
constexpr size_t kHoldNewsPerTicker = 5;  // the newest ones

// {symbol: {"name", "sector", "industry", "next_earnings", "short_interest", "plan": {"rating", "reasons", "notes",
// "warnings", "fundamentals"}}} for the symbols any file knows. model "tam" | "fam"
J hold_file_facts(const std::string &osa_data, const std::string &reports_dir, const std::string &model, const std::set<std::string> &symbols);

// {symbol: [{"time" (US Eastern), "title", "publisher", "kind", "tags", "rating", "tickers" (how many stocks the item
// names)}]}, newest first, only what was published and fetched by `now`
J hold_news(const std::string &prod_data, const std::set<std::string> &symbols, const cal::Date &day, Ts now);

// {"change_1d_pct", "change_5d_pct", "change_20d_pct" (the last price against the close that many trading days ago),
// "avg_volume_20d", "volume_ratio" (the last finished day's volume against that average)}; null with no bars
J hold_price_facts(const std::function<bool(const cal::Date &, Bar &)> &bar, const cal::Date &day, Px last);

}  // namespace osa

#endif
