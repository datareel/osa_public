// SPDX-License-Identifier: GPL-3.0-or-later
// level2_context.h - the Level 2 data an AI core's context carries (a "level2" section; docs/level2.md). Data only:
// no rule reads it for an AI core. The manager publishes where the readings are and the time of its cycle
// (publish); context_for answers from the depth job's file (trading/level2_book.h).
//
// The answer:
//   {"as_of": "<ET time>", "max_age_sec": 120,
//    "symbols": {"ABC": {"t", "age_sec", "ratio", "near_ratio", "spread_pct", "full_book", "imbalance", "spread",
//                        "wall_above", "wall_below"},
//                "XYZ": {"missing": "stale: 300 s old"}}}
//   ratio: all bid shares / all ask shares of the 50-level book; near_ratio: the same within 2 % of the inside;
//   spread_pct: 100 * (ask - bid) / mid. Nothing published, or no symbol: {"missing": "<why>"}
#ifndef OSA_LEVEL2_CONTEXT_H
#define OSA_LEVEL2_CONTEXT_H

#include <string>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa::level2 {

// The manager, each cycle: the data root and the cycle's time (0: unpublished, context_for says so)
void publish(const std::string &prod_data, Ts now, int max_age_sec = 120);
J context_for(const std::vector<std::string> &symbols);

}  // namespace osa::level2

#endif
