// SPDX-License-Identifier: GPL-3.0-or-later
// picks_feed.h: the Finviz hot picks feed (A196; the old OSA cpp/osa_sip_driver/driver_finviz_check.h finviz_picks.feed,
// docs/lists.md "Hot picks"). After each SIP run the session's top tradable gainers become hot picks of source
// finviz:<screen> (premarket_gainers, gainers, afterhours_gainers) for this session, until its end; the feed's own
// picks of that screen that left the top are removed (a feed remove drops its own picks only); a ticker with an active
// pick of another source, or kept out by a manual remove, is skipped and does not count. The SIP run's caller
// (sip_gather_cli.cpp) gives the gainers and the tradable rules; this file only knows the picks folder.
#ifndef OSA_LISTS_PICKS_FEED_H
#define OSA_LISTS_PICKS_FEED_H

#include <functional>
#include <string>
#include <utility>
#include <vector>

#include "picks.h"

namespace osa::lists::picks {

// one row of the session's gainers screen, ranked by change (1 = the biggest gain)
struct Gainer {
  long long rank = 0;
  std::string ticker, company, industry, country;
  double price = 0, change = 0, volume = 0;   // NaN when the screen had none
};

// finviz_picks.normalize: Ticker upper case and stripped, the first of a repeated ticker, rows without a change or not
// up dropped, sorted by change (high first; the ticker on a tie), ranked from 1
std::vector<Gainer> rank_gainers(std::vector<Gainer> rows);

std::string feed_screen(const std::string &phase);   // pre premarket_gainers, regular gainers, post afterhours_gainers

struct FeedRules {
  long long max = 5;           // sip.finviz_picks_max
  double min_change = 0.10;    // sip.finviz_picks_min_change
  // the tradable rules without the change floor (price, dollar volume, the ETF rule, down news): "" = tradable
  std::function<std::string(const Gainer &)> why_not;
};
// the change floor, then rules.why_not (finviz_picks Rules.why_not(row, change_floor=True))
std::string feed_why_not(const Gainer &g, const FeedRules &rules);

// finviz_picks.feed on the picks folder at now (one append for every request of the pass):
// {"written": [...], "removed": [...], "kept": [...], "skipped": {ticker: why}}
OJ feed(const std::string &folder, const std::vector<Gainer> &gainers, const std::string &phase, const FeedRules &rules, Naive now,
        const std::string &id_suffix = "");

// the switch (finviz_picks.switch, file part): <run dir>/finviz_picks.off, else finviz_picks.on, else off
// (run dir: <output root>/var/osa_sip_run_cpp, where the old OSA's switch file is). {on, why}
std::pair<bool, std::string> feed_switch(const std::string &run_dir);

}  // namespace osa::lists::picks

#endif
