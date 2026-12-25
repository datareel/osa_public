// SPDX-License-Identifier: GPL-3.0-or-later
// How the virtual broker fills an order (CHANGELOG A435, H8): "simple" is the best case (a touched limit always
// fills in full, no spread, no slippage); "realistic" charges what a real account pays. The setting is a list of
// changes, each with the time it starts, in $OSA_PROD_DATA/etc/virtual_fills.json, else the repo's etc/. A bar is
// filled under the last entry that started by the bar's own time, so a restart that replays the day, and a hold book
// rebuilt from its steps, give the fills that were made; a new entry never changes an old day.
#ifndef OSA_BROKER_FILL_RULES_H
#define OSA_BROKER_FILL_RULES_H

#include <string>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa {

struct FillRules {
  Ts since = 0;
  bool realistic = false;
  double half_spread_bps = 5;        // regular session, each side, on market and stop fills
  double half_spread_ext_bps = 20;   // pre and post-market
  double min_half_spread = 0.005;    // dollars (a one cent spread)
  double slippage_bps = 2;           // market and stop orders, on top of the spread
  double participation_pct = 10;     // an entry fills once this part of the volume traded at its price covers it
  double impact_bps = 10;            // an exit larger than that part: this much more per multiple of it
  double impact_max_bps = 100;
  // the seconds between an order's date (the end of the minute it was decided on) and the time it really exists:
  // the SIP manager trades a minute lag_sec (75) after it ends. 0: an order may fill on the bar that starts at its
  // date (the rule before this key). N: only on a bar that starts N seconds or more after its date, so no fill uses
  // a price from before the order was written. Applies in both modes.
  int order_delay_sec = 0;
};

const FillRules *fill_rules_at(const std::vector<FillRules> &rules, Ts t);   // nullptr: simple
// order_delay_sec of the last change that started by t (either mode); 0 before the first
int order_delay_at(const std::vector<FillRules> &rules, Ts t);
// {"schema": "virtual_fills/1", "changes": [{"since": "YYYY-MM-DD HH:MM" (US Eastern), "mode": "realistic"|"simple", ...}]}
bool parse_fill_rules(const J &j, std::vector<FillRules> &out, std::string &why);
J fill_rules_json(const std::vector<FillRules> &rules);
std::string fill_rules_path(const std::string &prod_data, const std::string &repo);
// no file: true and no rules (simple); a refused file: false, with why
bool load_fill_rules(const std::string &path, std::vector<FillRules> &out, std::string &why);

}  // namespace osa

#endif
