// SPDX-License-Identifier: GPL-3.0-or-later
// market_splits.h: `osa_services market splits` (CHANGELOG A433): the stock splits around now of the stocks the TAM / FAM
// models and the cores follow, written to <output root>/market/splits.json (schema splits/1, core/splits.h). Source:
// Alpaca corporate actions (paid), up to 100 symbols a request. The hold books and the plan runs read the file.
#ifndef OSA_MARKET_SPLITS_H
#define OSA_MARKET_SPLITS_H

#include <string>
#include <vector>

#include "market_json.h"
#include "news_source.h"
#include "splits.h"
#include "types.h"

namespace osa::market {

struct SplitsReport {
  bool ok = false;
  size_t symbols = 0, requests = 0, splits = 0, dividends = 0, kept = 0;   // kept: known splits of stocks not asked for this time
  std::string file, error;
};
// days_back .. days_ahead around now's US Eastern day (a split is announced days before its ex date; one read late is
// still applied). Any failed request: the previous file is kept whole and the run is a failure.
SplitsReport splits_cycle(news::Fetcher &f, const std::string &out, const std::vector<std::string> &symbols, Ts now,
                          int days_back = 30, int days_ahead = 7);
// the cash dividends of one answer, under the names asked for (A439)
std::vector<Dividend> dividends_of_answer(const std::string &body, const std::vector<std::pair<std::string, std::string>> &names);
// the forward and reverse splits of one answer, under the names asked for (Alpaca's BRK.B is BRK-B here)
bool parse_splits_answer(const std::string &body, const std::vector<std::pair<std::string, std::string>> &names, std::vector<Split> &out,
                         std::string &next_token, std::string &why);
// the symbols of the stocks the cores hold: $OSA_PROD_DATA/var/hold/hold_symbols*.json and var/cores/day_symbols*.json
std::vector<std::string> held_symbols(const std::string &prod_root);

}  // namespace osa::market

#endif
