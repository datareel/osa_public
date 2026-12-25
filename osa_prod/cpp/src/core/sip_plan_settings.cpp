// SPDX-License-Identifier: GPL-3.0-or-later
#include "sip_plan_settings.h"

#include <algorithm>
#include <filesystem>

namespace osa {

bool parse_sip_plan_settings(const J &obj, SipPlanSettings &out, std::string &why) {
  SipPlanSettings s;
  if(!obj.is_object()) return (why = "not a JSON object"), false;
  for(auto it = obj.begin(); it != obj.end(); ++it) {
    const std::string &k = it.key();
    if(k == "schema") {
      if(!it->is_string() || it->get<std::string>() != "sip_plan/1") return (why = "schema must be \"sip_plan/1\""), false;
    } else if(k == "legacy_columns") {
      if(!it->is_boolean()) return (why = "legacy_columns must be true or false"), false;
      s.legacy_columns = it->get<bool>();
    } else if(k == "comment" || k == "note") {
      if(!it->is_string()) return (why = k + " must be text"), false;
    } else {
      return (why = "unknown key " + k), false;
    }
  }
  if(!obj.contains("schema")) return (why = "schema must be \"sip_plan/1\""), false;
  out.legacy_columns = s.legacy_columns;
  return true;
}

bool load_sip_plan_settings(const std::string &prod_data, const std::string &repo, SipPlanSettings &out, std::string &why) {
  out = SipPlanSettings();
  std::vector<std::string> tries;
  if(!prod_data.empty()) tries.push_back(prod_data + "/etc/sip_plan.json");
  if(!repo.empty()) tries.push_back(repo + "/etc/sip_plan.json");
  for(const auto &p : tries) {
    std::error_code ec;
    if(!std::filesystem::exists(p, ec)) continue;
    J j;
    std::string e;
    if(!read_json(p, j, &e)) return (why = p + ": " + (e.empty() ? "not JSON" : e)), false;
    if(!parse_sip_plan_settings(j, out, e)) return (why = p + ": " + e), false;
    out.path = p;
    return true;
  }
  return true;
}

const std::vector<std::string> &scale_in_columns() {
  static const std::vector<std::string> v = {"Add_Price", "Entry_Style", "Entry_Style_Note"};
  return v;
}

std::vector<std::string> without_scale_in(const std::vector<std::string> &cols) {
  std::vector<std::string> out;
  for(const auto &c : cols)
    if(std::find(scale_in_columns().begin(), scale_in_columns().end(), c) == scale_in_columns().end()) out.push_back(c);
  return out;
}

}  // namespace osa
