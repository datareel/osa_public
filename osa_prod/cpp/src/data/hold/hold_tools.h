// SPDX-License-Identifier: GPL-3.0-or-later
// hold_tools.h: `osa_services hold tam|fam compare|promote CORE` (A428; the old OSA's osa_hold_core.sh compare / promote,
// docs/hold_plans.md "A test core against the main one"): a test core's picks, plans and closed results beside the main
// core's with the parameters that differ, and its parameters made the main core's.
#ifndef OSA_HDATA_HOLD_TOOLS_H
#define OSA_HDATA_HOLD_TOOLS_H

#include <iosfwd>
#include <string>

#include "types.h"

namespace osa::hdata {

struct ToolConfig {
  std::string prod_root, osa_root, output_root;   // $OSA_PROD_DATA, the old OSA's data root (read only), the output root
  std::string model, core;                 // tam | fam; the test core (never main)
  Ts now = 0;
  bool apply = false;                      // promote: write it (false: what would change)
  bool force = false;                      // promote: also between 04:00 and 20:00 of a trading day
};
int compare(const ToolConfig &c, std::ostream &out);   // read only. 0, 1 no such core
// The test core's effective parameters into $OSA_PROD_DATA/etc/hold/<model>/main/params.json, the old file kept beside it
// as params.json.prev_<stamp>. 0 done or shown, 1 refused, nothing written
int promote(const ToolConfig &c, std::ostream &out);

}  // namespace osa::hdata

#endif
