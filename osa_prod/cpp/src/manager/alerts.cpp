// SPDX-License-Identifier: GPL-3.0-or-later
#include "alerts.h"

#include <algorithm>

#include "calendar.h"

namespace osa {

void AlertLog::load_day(const std::string &day) {
  day_ = day;
  written_.clear();
  suppressed_.clear();
  last_.clear();
  for(const J &r : read_jsonl(path_))
    if(r.value("day", "") == day) {
      std::string key = r.value("key", "");
      written_[key]++;
      Ts t = 0;
      if(cal::parse_time(r.value("time", ""), t)) last_[key] = std::max(last_[key], t);
    }
}

bool AlertLog::raise(const std::string &key, const std::string &level, const std::string &text, Ts now) {
  std::string day = cal::iso(cal::to_et(now).date);
  if(day != day_) load_day(day);
  // A414: a key past its cap is written again when its last line is hours old: a problem that lasts, or comes back in
  // the evening, is not silent because the morning used up the day's lines (12/22: the 22:00 readiness FAIL)
  if(written_[key] >= cap_ && now - last_[key] < kAlertRepeatSec) {
    suppressed_[key]++;
    return false;
  }
  J rec{{"time", cal::et_iso(now)}, {"day", day}, {"key", key}, {"level", level}, {"text", text}, {"source", source_}};
  if(!append_jsonl(path_, rec)) return false;
  written_[key]++;
  last_[key] = now;
  return true;
}

int AlertLog::written_today(const std::string &key) const {
  auto it = written_.find(key);
  return it == written_.end() ? 0 : it->second;
}

int AlertLog::suppressed_today(const std::string &key) const {
  auto it = suppressed_.find(key);
  return it == suppressed_.end() ? 0 : it->second;
}

J AlertLog::status() const {
  J w = J::object(), s = J::object();
  for(const auto &kv : written_) w[kv.first] = kv.second;
  for(const auto &kv : suppressed_) s[kv.first] = kv.second;
  return J{{"day", day_}, {"daily_cap", cap_}, {"written", w}, {"suppressed", s}};
}

}  // namespace osa
