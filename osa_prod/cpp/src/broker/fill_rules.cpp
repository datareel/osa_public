// SPDX-License-Identifier: GPL-3.0-or-later
#include "fill_rules.h"

#include <cmath>
#include <cstdio>
#include <filesystem>
#include <set>

#include "calendar.h"

namespace osa {

const FillRules *fill_rules_at(const std::vector<FillRules> &rules, Ts t) {
  const FillRules *r = nullptr;
  for(const FillRules &x : rules)
    if(x.since <= t) r = &x;
  return r && r->realistic ? r : nullptr;
}

int order_delay_at(const std::vector<FillRules> &rules, Ts t) {
  int d = 0;
  for(const FillRules &x : rules)
    if(x.since <= t) d = x.order_delay_sec;
  return d;
}

bool parse_fill_rules(const J &j, std::vector<FillRules> &out, std::string &why) {
  out.clear();
  if(!j.is_object() || !j.contains("changes") || !j["changes"].is_array()) {
    why = "no \"changes\" list";
    return false;
  }
  static const std::set<std::string> known = {"since", "mode", "why", "half_spread_bps", "half_spread_ext_bps", "min_half_spread",
                                              "slippage_bps", "participation_pct", "impact_bps", "impact_max_bps",
                                              "order_delay_sec"};
  std::vector<FillRules> v;
  for(const J &c : j["changes"]) {
    FillRules r;
    if(!c.is_object() || !c.contains("since") || !c["since"].is_string() || !c.contains("mode") || !c["mode"].is_string()) {
      why = "a change needs \"since\" and \"mode\"";
      return false;
    }
    for(auto it = c.begin(); it != c.end(); ++it)
      if(!known.count(it.key())) {
        why = "unknown key " + it.key();
        return false;
      }
    const std::string s = c["since"].get<std::string>(), mode = c["mode"].get<std::string>();
    cal::Date d;
    int hh = -1, mm = -1;
    char end = 0;
    if(s.size() != 16 || s[10] != ' ' || !cal::parse_date(s.substr(0, 10), d) ||
       std::sscanf(s.c_str() + 11, "%2d:%2d%c", &hh, &mm, &end) != 2 || hh < 0 || hh > 23 || mm < 0 || mm > 59) {
      why = "since \"" + s + "\" is not YYYY-MM-DD HH:MM";
      return false;
    }
    r.since = cal::from_et(d, hh * 60 + mm);
    if(!v.empty() && r.since <= v.back().since) {
      why = "the changes are not in time order at " + s;
      return false;
    }
    if(mode != "realistic" && mode != "simple") {
      why = "mode \"" + mode + "\" is not realistic or simple";
      return false;
    }
    r.realistic = mode == "realistic";
    auto num = [&](const char *k, double &x, double lo, double hi) {
      if(!c.contains(k)) return true;
      if(!c[k].is_number() || !(c[k].get<double>() >= lo && c[k].get<double>() <= hi)) {
        why = std::string(k) + " is out of range";
        return false;
      }
      x = c[k].get<double>();
      return true;
    };
    if(!num("half_spread_bps", r.half_spread_bps, 0, 500) || !num("half_spread_ext_bps", r.half_spread_ext_bps, 0, 1000) ||
       !num("min_half_spread", r.min_half_spread, 0, 1) || !num("slippage_bps", r.slippage_bps, 0, 500) ||
       !num("participation_pct", r.participation_pct, 0.1, 100) || !num("impact_bps", r.impact_bps, 0, 500) ||
       !num("impact_max_bps", r.impact_max_bps, 0, 2000))
      return false;
    double delay = 0;
    if(!num("order_delay_sec", delay, 0, 600)) return false;
    if(delay != std::floor(delay)) {
      why = "order_delay_sec is not a whole number of seconds";
      return false;
    }
    r.order_delay_sec = static_cast<int>(delay);
    v.push_back(r);
  }
  out = v;
  return true;
}

J fill_rules_json(const std::vector<FillRules> &rules) {
  J a = J::array();
  for(const FillRules &r : rules) {
    cal::EtTime et = cal::to_et(r.since);
    char hm[32];
    std::snprintf(hm, sizeof hm, " %02d:%02d", et.minute / 60, et.minute % 60);
    J c{{"since", cal::iso(et.date) + hm}, {"mode", r.realistic ? "realistic" : "simple"},
                  {"half_spread_bps", r.half_spread_bps}, {"half_spread_ext_bps", r.half_spread_ext_bps},
                  {"min_half_spread", r.min_half_spread}, {"slippage_bps", r.slippage_bps},
                  {"participation_pct", r.participation_pct}, {"impact_bps", r.impact_bps}, {"impact_max_bps", r.impact_max_bps}};
    if(r.order_delay_sec) c["order_delay_sec"] = r.order_delay_sec;   // written only when set: old snapshots stay as they were
    a.push_back(c);
  }
  return J{{"schema", "virtual_fills/1"}, {"changes", a}};
}

std::string fill_rules_path(const std::string &prod_data, const std::string &repo) {
  std::error_code ec;
  std::string own = (std::filesystem::path(prod_data) / "etc/virtual_fills.json").string();
  if(!prod_data.empty() && std::filesystem::exists(own, ec)) return own;
  return repo.empty() ? std::string() : (std::filesystem::path(repo) / "etc/virtual_fills.json").string();
}

bool load_fill_rules(const std::string &path, std::vector<FillRules> &out, std::string &why) {
  out.clear();
  std::string text;
  if(path.empty() || !read_text(path, text)) return true;
  J j = J::parse(text, nullptr, false);
  if(j.is_discarded()) {
    why = "not JSON";
    return false;
  }
  return parse_fill_rules(j, out, why);
}

}  // namespace osa
