// SPDX-License-Identifier: GPL-3.0-or-later
// sip_plan_settings: the SIP plan's file layout setting (docs/sip_plan.md "One entry: legacy_columns").
// $OSA_PROD_DATA/etc/sip_plan.json when it is there, else the repo's etc/sip_plan.json, else the defaults:
//   {"schema": "sip_plan/1", "legacy_columns": true}
// legacy_columns true: the plan files carry the old OSA's scale-in columns (Add_Price, Entry_Style, Entry_Style_Note)
// and texts byte for byte (the parity tests need it). false: the files have one entry per position (CHANGELOG D20):
// those three columns are not written, the "Add zone" entry state is a "Buy window", and the exit rules no longer
// mention an add or a blended cost. The takeover (automate/osa_takeover.sh step 5) writes false. Unknown keys,
// a wrong schema or a wrong kind refuse the file (the run stops with the reason).
#ifndef OSA_SIP_PLAN_SETTINGS_H
#define OSA_SIP_PLAN_SETTINGS_H

#include <string>
#include <vector>

#include "json_io.h"

namespace osa {

struct SipPlanSettings {
  bool legacy_columns = true;
  std::string path;        // the file read ("" = none: the defaults)
};

bool parse_sip_plan_settings(const J &obj, SipPlanSettings &out, std::string &why);
// prod_data may be "" (then only the repo's file); repo may be "" (then only $OSA_PROD_DATA's)
bool load_sip_plan_settings(const std::string &prod_data, const std::string &repo, SipPlanSettings &out, std::string &why);

// The scale-in columns legacy_columns false leaves out: Add_Price, Entry_Style, Entry_Style_Note
const std::vector<std::string> &scale_in_columns();
// cols without the scale-in columns (order kept)
std::vector<std::string> without_scale_in(const std::vector<std::string> &cols);

}  // namespace osa

#endif
