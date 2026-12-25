// SPDX-License-Identifier: GPL-3.0-or-later
#include "macro_calendar.h"

#include <algorithm>
#include <filesystem>

namespace osa {

J MacroEvent::to_json() const { return J{{"date", date}, {"time", time}, {"name", name}, {"major", major}}; }

bool load_macro_calendar(const J &doc, std::vector<MacroEvent> &out, std::vector<std::string> &errors) {
  size_t before = errors.size();
  std::vector<MacroEvent> v;
  if(!doc.is_object()) {
    errors.push_back("not a JSON object");
    out.clear();
    return false;
  }
  for(auto it = doc.begin(); it != doc.end(); ++it)
    if(it.key() != "schema" && it.key() != "events") errors.push_back(it.key() + ": unknown key");
  if(!doc.contains("schema") || doc["schema"] != "macro_calendar/1") errors.push_back("schema: must be \"macro_calendar/1\"");
  if(!doc.contains("events") || !doc["events"].is_array()) {
    errors.push_back("events: must be a list");
  } else if(doc["events"].size() > 5000) {
    errors.push_back("events: more than 5000");
  } else {
    int i = 0;
    for(const J &e : doc["events"]) {
      std::string at = "events[" + std::to_string(i++) + "]";
      if(!e.is_object()) {
        errors.push_back(at + ": must be an object");
        continue;
      }
      for(auto it = e.begin(); it != e.end(); ++it)
        if(it.key() != "date" && it.key() != "time" && it.key() != "name" && it.key() != "major")
          errors.push_back(at + "." + it.key() + ": unknown key");
      MacroEvent m;
      cal::Date d;
      if(!e.contains("date") || !e["date"].is_string() || e["date"].get<std::string>().size() != 10 ||
         !cal::parse_date(e["date"].get<std::string>(), d))
        errors.push_back(at + ".date: must be \"YYYY-MM-DD\"");
      else m.date = e["date"].get<std::string>();
      int minute = -1;
      if(!e.contains("time") || !e["time"].is_string() || (minute = cal::parse_hhmm(e["time"].get<std::string>())) < 0)
        errors.push_back(at + ".time: must be \"HH:MM\" (US Eastern)");
      else m.time = e["time"].get<std::string>();
      if(!e.contains("name") || !e["name"].is_string() || e["name"].get<std::string>().empty() ||
         e["name"].get<std::string>().size() > 80)
        errors.push_back(at + ".name: must be 1 to 80 characters");
      else m.name = e["name"].get<std::string>();
      if(!e.contains("major") || !e["major"].is_boolean()) errors.push_back(at + ".major: must be true or false");
      else m.major = e["major"].get<bool>();
      if(!m.date.empty() && minute >= 0) m.at = cal::from_et(d, minute);
      v.push_back(m);
    }
  }
  if(errors.size() != before) {
    out.clear();
    return false;
  }
  std::stable_sort(v.begin(), v.end(), [](const MacroEvent &a, const MacroEvent &b) { return a.at < b.at; });
  out = std::move(v);
  return true;
}

bool load_macro_calendar_file(const std::string &path, std::vector<MacroEvent> &out, std::vector<std::string> &errors) {
  J doc;
  std::string why;
  if(!read_json(path, doc, &why)) {
    errors.push_back(path + ": " + (why.empty() ? std::string("cannot read") : why));
    out.clear();
    return false;
  }
  return load_macro_calendar(doc, out, errors);
}

std::string macro_calendar_path(const std::string &prod_data, const std::string &repo) {
  std::error_code ec;
  std::string own = (std::filesystem::path(prod_data) / "etc/macro_calendar.json").string();
  if(!prod_data.empty() && std::filesystem::exists(own, ec)) return own;
  return (std::filesystem::path(repo) / "etc/macro_calendar.json").string();
}

std::vector<MacroEvent> major_events_on(const std::vector<MacroEvent> &all, const cal::Date &day) {
  std::vector<MacroEvent> v;
  std::string d = cal::iso(day);
  for(const MacroEvent &e : all)
    if(e.major && e.date == d) v.push_back(e);
  return v;
}

const MacroEvent *macro_pause_at(const std::vector<MacroEvent> &major, Ts t, int window_min) {
  for(const MacroEvent &e : major)
    if(e.major && t >= e.at - window_min * 60 && t < e.at + window_min * 60) return &e;
  return nullptr;
}

J macro_events_json(const std::vector<MacroEvent> &v) {
  J a = J::array();
  for(const MacroEvent &e : v) a.push_back(e.to_json());
  return a;
}

std::vector<MacroEvent> macro_events_from_json(const J &a) {
  std::vector<MacroEvent> v;
  std::vector<std::string> errs;
  load_macro_calendar(J{{"schema", "macro_calendar/1"}, {"events", a.is_array() ? a : J::array()}}, v, errs);
  return v;
}

}  // namespace osa
