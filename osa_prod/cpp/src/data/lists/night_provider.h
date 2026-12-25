// SPDX-License-Identifier: GPL-3.0-or-later
// night_provider.h: the overnight list's live reads (D50, docs/lists.md "Overnight list"). The overnight view (which
// stocks trade overnight, their overnight quotes) comes from a data provider, not from the broker as in the old OSA.
//
// A154: the live planner reads only files osa_prod already writes; it makes no request of its own:
//
//   view          the overnight venue's snapshots (<out_root>/market/snapshots/boats/<epoch>.json, the job
//                 market_snapshots_boats), the newest at or before the run and at most 15 minutes old: a symbol in
//                 them trades overnight (one missing does not); its last trade since 20:00 ET is tonight's quote
//   after_hours   the market feed's 1 minute cache (var/osa_sip/cache/mtf/<day>/<SYM>.json, the newest day folder up
//                 to the session day): the last after-hours session (after_hours_from_bars)
//   daily         sip::model::analyze of the daily cache (var/osa_sip/cache/htf/<day>/<SYM>.json "daily"): RSI_14,
//                 ADR_Pct, Direction
//   levels        sip::session_levels (the after-hours plan, the SIP lists' own) with the daily profile's Dip_P40 and
//                 Runup_P50; Session_Levels "daily"
//
// A stock outside the market feed's symbols has no cached bars: no after-hours or daily read, so its technical check
// has too little data until tonight's quotes build up (the gate then leaves it out). Like every osa_prod data read it
// sits behind the feeds-owner guard ($OSA_PROD_DATA/etc/feeds_owner.json).
#ifndef OSA_LISTS_NIGHT_PROVIDER_H
#define OSA_LISTS_NIGHT_PROVIDER_H

#include <map>
#include <string>
#include <vector>

#include "night_list.h"

namespace osa::lists::night {

constexpr int SNAPSHOT_MAX_AGE_SEC = 15 * 60;

// false with why: "old_osa owns the feeds ..." while it does, or no fresh overnight snapshots at now
bool provider_planner(const std::string &prod_data, const std::string &out_root, Ts now, NightPlanner &out, std::string &why);

// The news candidates: osa_prod's hot list rules (news_hot_list.h, A155: the old OSA's entry rules on osa_prod's news store, the
// same list the SIP lists read) built at the run, as hot_list.json's {"items": [...]}; facts_file: the facts cache
// (liquidity), "" or missing = unknown
J store_hot_doc(const std::string &items_dir, const std::string &facts_file, Ts now);

// The overnight scan's movers (news_hot_boats: <out_root>/news/hot/ah_watch/overnight_<evening>.json "symbols"):
// ticker -> {"overnight mover"}; none when the file is not that evening's
std::map<std::string, std::vector<std::string>> overnight_movers(const std::string &out_root, long evening);

}  // namespace osa::lists::night

#endif
