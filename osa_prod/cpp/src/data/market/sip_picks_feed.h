// SPDX-License-Identifier: GPL-3.0-or-later
// sip_picks_feed.h: the Finviz hot picks feed after a SIP run (A196; the old OSA's SIP driver finviz_check() ->
// driver_finviz_check.h fv_feed, docs/lists.md "Hot picks"). the old OSA asked Finviz Elite once more after each
// published run; osa_prod makes no second request and ranks the run's own gainers screen (its Finviz rows), as the old OSA's
// own replay of the feed (`--replay-picks`, finviz_picks.recorded_tables) did. The tradable rules are the old OSA's:
// the change floor, the price floor, the dollar volume floor, the ETF rule and fresh down news (down_lot / dumped).
#ifndef OSA_SIP_PICKS_FEED_H
#define OSA_SIP_PICKS_FEED_H

#include <string>
#include <vector>

#include "picks_feed.h"
#include "sip_screens.h"

namespace osa::market::gather {

// the gainers screen's Finviz rows (Source "Finviz ...") as the feed's gainers, ranked; the after-hours volume in the
// post session (the after-hours export's volume, as the old OSA's feed read it). finviz_only false: every source's rows
std::vector<lists::picks::Gainer> feed_gainers(const screens::DFrame &gainers, const std::string &phase, bool finviz_only = true);
bool has_finviz_rows(const screens::DFrame &gainers);

// the old OSA's rules from the run's settings (model_params.sip: finviz_picks_max, _min_change, _min_price (< 0: the
// run's gainers_min_price), _min_dollar_volume; the ETF lists, overrides and the effective 3x list), the run's news hot
// entries (inputs/news_hot.json) and its candidates CSV text (News_Hot_Rating / News_Rating)
lists::picks::FeedRules feed_rules(const OJ &settings, const OJ &news_hot, const std::string &candidates_csv);

// after a published run of the production core: the switch (<out_root>/var/osa_sip_run_cpp/finviz_picks.on), then the
// feed into <out_root>/picks. {"off": why} | {"skipped": why} | the feed's answer; never throws
OJ after_run(const std::string &out_root, const std::string &data_root, const screens::DFrame &gainers, const std::string &phase,
             const OJ &settings, const std::string &inputs_dir, Ts now);

}  // namespace osa::market::gather

#endif
