// SPDX-License-Identifier: GPL-3.0-or-later
#include "cash_flows.h"

#include <algorithm>
#include <cmath>

#include "calendar.h"
#include "json_io.h"

namespace osa {

std::string cash_flows_path(const std::string &prod_data, const std::string &core) {
  return prod_data + "/cores/" + core + "/etc/cash_flows.json";
}

bool read_cash_flows(const std::string &prod_data, const std::string &core, CashFlows &out, std::string *why) {
  out = CashFlows();
  std::string path = cash_flows_path(prod_data, core), w;
  auto fail = [&](const std::string &s) {
    if(why) *why = path + ": " + s;
    out = CashFlows();
    return false;
  };
  if(why) why->clear();
  std::string text;
  if(!read_text(path, text)) return false;   // missing: no record
  J j = J::parse(text, nullptr, false);
  if(!j.is_object() || j.value("schema", "") != "cash_flows/1") return fail("not a cash_flows/1 record");
  if(!j.contains("starting_cash") || !j["starting_cash"].is_number() || !(j["starting_cash"].get<double>() >= 0))
    return fail("starting_cash must be a number, 0 or more");
  out.starting_cash = j["starting_cash"].get<double>();
  if(j.contains("flows")) {
    if(!j["flows"].is_array()) return fail("flows must be a list");
    for(const J &f : j["flows"]) {
      cal::Date d;
      if(!f.is_object() || !f.contains("day") || !f["day"].is_string() || !cal::parse_date(f["day"].get<std::string>(), d))
        return fail("each flow needs a day YYYY-MM-DD");
      if(!f.contains("amount") || !f["amount"].is_number() || !std::isfinite(f["amount"].get<double>()))
        return fail("each flow needs an amount (a number; negative: a withdrawal)");
      out.flows.push_back(CashFlow{cal::iso(d), f["amount"].get<double>(), f.value("note", std::string())});
    }
  }
  std::stable_sort(out.flows.begin(), out.flows.end(), [](const CashFlow &a, const CashFlow &b) { return a.day < b.day; });
  out.present = true;
  return true;
}

double starting_cash_on(const CashFlows &cf, const std::string &day, double fallback) {
  if(!cf.present) return fallback;
  double v = cf.starting_cash;
  for(const CashFlow &f : cf.flows)
    if(f.day <= day) v += f.amount;
  return v;
}

double cash_flows_on(const CashFlows &cf, const std::string &day) {
  double v = 0;
  if(cf.present)
    for(const CashFlow &f : cf.flows)
      if(f.day == day) v += f.amount;
  return v;
}

double starting_cash_on(const std::string &prod_data, const std::string &core, const std::string &day, double fallback) {
  CashFlows cf;
  read_cash_flows(prod_data, core, cf);
  return starting_cash_on(cf, day, fallback);
}

}  // namespace osa
