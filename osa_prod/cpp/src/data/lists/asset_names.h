// SPDX-License-Identifier: GPL-3.0-or-later
// asset_names.h: the trader's ETF guard name cache (var/osa_sip_run_cpp/asset_names.json, {TICKER: name}), the port
// of the old OSA's osa_asset_names. the old OSA's trader reads it to tell an ETF from a stock by its name ("no name for
// the ETF check" when a ticker is missing).
//
// The names come from Alpaca's assets list (every active US equity and ETF). An answer with fewer than
// asset_names_min names never counts. With no answer, the SIP gainers scan's asset day cache
// (var/osa_sip/cache/alpaca_assets.json, read from the old OSA's data) is merged over the last file; with nothing at all
// the file is left as it is.
#ifndef OSA_LISTS_ASSET_NAMES_H
#define OSA_LISTS_ASSET_NAMES_H

#include <map>
#include <string>

#include "json_io.h"

namespace osa::lists {

using Names = std::map<std::string, std::string>;
// the names of an assets answer (a JSON array of {symbol, name, status}): symbol stripped and upper-cased, name
// stripped; kept when the name is not empty, the symbol is [A-Z][A-Z0-9.-/]{0,9} and the asset is active (no status =
// active; force_active: the day cache, which keeps no status). A later duplicate wins.
Names names_from_assets(const J &doc, bool force_active);
Names read_names_file(const std::string &path);    // a names file; {} when missing or bad
// json.dumps(names, indent=0, sort_keys=True) + "\n"
std::string names_file_text(const Names &names);

}  // namespace osa::lists

#endif
