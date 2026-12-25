// SPDX-License-Identifier: GPL-3.0-or-later
// sip_movers_check.h: the top movers check after a SIP run (A429; the old OSA's SIP driver finviz_check(), the check half,
// docs/lists.md "The top movers check"): each of the session's top gainers against what the run did with it.
#ifndef OSA_SIP_MOVERS_CHECK_H
#define OSA_SIP_MOVERS_CHECK_H

#include <string>

#include "sip_screens.h"

namespace osa::market::gather {

struct MoversInput {
  std::string out_root, data_root, inputs_dir;   // as after_run (sip_picks_feed.h)
  std::string wake_file;                         // the five minute scan's var/sip/fast_gainers/wake.json ("" none)
  std::string phase, stamp;                      // pre | regular | post; the run's stamp
  Ts now = 0;
};
// One line per mover into <out_root>/screeners/sip/validation/finviz_check/<yyyymmdd>.jsonl (the old OSA's file and
// fields) and the state <out_root>/var/osa_sip_run_cpp/finviz_check_state.json: the count of each outcome, the tradable
// top 10 that are not listed, and "warn": those not listed for two runs in a row. The outcomes:
//   listed                  on the day's or this session's list
//   analyzed-not-listed     scored; the reason names the score and the first refusal
//   screened-not-analyzed   in the run's screens, below the analysis cut
//   missed                  the five minute scan found it (within 15 minutes) and the run's screens do not hold it
// Off with the file finviz_check.off beside the state: {"off": why}. Never throws ({"error": why}). No request.
OJ movers_check(const MoversInput &in, const screens::DFrame &gainers, const OJ &settings);

}  // namespace osa::market::gather

#endif
