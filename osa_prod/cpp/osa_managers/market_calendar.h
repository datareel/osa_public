/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// market_calendar.h - US market early closes (half days): the C++ twin of python/osa_sip/osa_sip/market_calendar.py
// (same built-in list, same config key, same shift rules; keep them in step). Header only, needs nlohmann/json.
//
// Config: "early_closes": {"YYYY-MM-DD": "13:00", ...} in the SIP manager's config.json, merged over the
// built-in NYSE list (https://www.nyse.com/markets/hours-calendars, read 2026-11-11); null or "" = a normal day.
// On an early close day: 15:00-20:00 moves back by (16:00 - close) (15:55 -> 12:55, 19:50 -> 16:50, 20:00 -> 17:00),
// a time between (close - 60) and 15:00 becomes close - 60, the rest is unchanged. Normal days are untouched.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#ifndef OSA_MARKET_CALENDAR_H
#define OSA_MARKET_CALENDAR_H

#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <map>
#include <sstream>
#include <cstdio>
#include <string>
#include <utility>
#include <vector>

#include "nlohmann/json.hpp"

namespace osacal {

static const int REGULAR_CLOSE = 16 * 60;
static const int EXTENDED_END = 20 * 60;
static const int CLOSE_HOUR_BEFORE = 15 * 60;

using Closes = std::map<std::string, int>;      // 'YYYY-MM-DD' -> close minute

inline int hhmm_minutes(const std::string &t) {  // -1 when not HH:MM
  if (t.size() != 5 || t[2] != ':') return -1;
  for (int i : {0, 1, 3, 4})
    if (t[i] < '0' || t[i] > '9') return -1;
  return std::atoi(t.substr(0, 2).c_str()) * 60 + std::atoi(t.substr(3, 2).c_str());
}

inline Closes builtin() {
  return {{"2026-11-27", 780}, {"2026-12-24", 780}, {"2027-11-26", 780}, {"2028-07-03", 780}, {"2028-11-24", 780}};
}

// the built-in list with a config's "early_closes" object over it
inline Closes merge(const nlohmann::json &user) {
  Closes out = builtin();
  if (user.is_object()) {
    for (auto it = user.begin(); it != user.end(); ++it) {
      if (!it.key().empty() && it.key()[0] == '_') continue;
      int m = it.value().is_string() ? hhmm_minutes(it.value().get<std::string>()) : -1;
      if (m > 0 && m < REGULAR_CLOSE) out[it.key()] = m;
      else out.erase(it.key());
    }
  }
  return out;
}

// from a config.json path (the built-in list when unreadable)
inline Closes from_config_file(const std::string &path) {
  try {
    std::ifstream in(path);
    if (!in) return builtin();
    std::stringstream ss;
    ss << in.rdbuf();
    nlohmann::json doc = nlohmann::json::parse(ss.str(), nullptr, false, true);
    if (doc.is_discarded() || !doc.is_object()) return builtin();
    return merge(doc.contains("early_closes") ? doc["early_closes"] : nlohmann::json());
  } catch (...) {
    return builtin();
  }
}

// $OSAetc/osa_sip_manager/config.json, else $OSAvar/osa_sip_manager/config.json (OSAdata / OSA_DATA / ~/osa_data)
inline Closes from_env() {
  auto env = [](const char *n) { const char *v = std::getenv(n); return std::string(v ? v : ""); };
  std::string data = env("OSAdata");
  if (data.empty()) data = env("OSA_DATA");
  if (data.empty()) data = env("HOME") + "/osa_data";
  std::string etc = env("OSAetc").empty() ? data + "/etc" : env("OSAetc");
  std::string var = env("OSAvar").empty() ? data + "/var" : env("OSAvar");
  for (auto &p : {etc + "/osa_sip_manager/config.json", var + "/osa_sip_manager/config.json"}) {
    std::ifstream in(p);
    if (in) return from_config_file(p);
  }
  return builtin();
}

inline int close_minute(const std::string &iso, const Closes &c) {
  auto it = c.find(iso.substr(0, 10));
  return it == c.end() ? REGULAR_CLOSE : it->second;
}

inline int extended_end_minute(const std::string &iso, const Closes &c) {
  return close_minute(iso, c) + (EXTENDED_END - REGULAR_CLOSE);
}

inline int shift_minute(int m, int close) {
  if (close <= 0 || close >= REGULAR_CLOSE) return m;
  if (m >= CLOSE_HOUR_BEFORE && m <= EXTENDED_END) return m - (REGULAR_CLOSE - close);
  if (m > close - 60 && m < CLOSE_HOUR_BEFORE) return close - 60;
  return m;
}

inline std::string shift_hhmm(const std::string &t, int close) {
  int m = hhmm_minutes(t);
  if (m < 0) return t;
  int s = shift_minute(m, close);
  if (s == m) return t;
  char buf[8];
  std::snprintf(buf, sizeof buf, "%02d:%02d", s / 60, s % 60);
  return buf;
}

// SIP list phase: 'pre' < 9:30, 'regular' to the day's close, then 'post'
inline std::string phase_of_minute(int m, int close) {
  return m < 570 ? "pre" : m < close ? "regular" : "post";
}

// The no-switch windows of a day (no trading switch at the opens, closes and flattens): 03:50-04:15, 09:25-09:35,
// 15:50-16:05, 19:45-20:05; on an early close day the close and after-hours ones move with the close (12:50-13:05 and
// 16:45-17:05 on a 13:00 close; review round 3: they stayed at 15:50 / 19:45 while the flattens moved)
inline std::vector<std::pair<std::string, std::string>> no_switch_windows(const std::string &day, const Closes &c) {
  int close = close_minute(day, c);
  std::vector<std::pair<std::string, std::string>> out = {{"03:50", "04:15"}, {"09:25", "09:35"}};
  auto hm = [](int m) { char b[8]; std::snprintf(b, sizeof b, "%02d:%02d", m / 60, m % 60); return std::string(b); };
  int shift = close > 0 && close < REGULAR_CLOSE ? REGULAR_CLOSE - close : 0;
  for (auto w : std::vector<std::pair<int, int>>{{950, 965}, {1185, 1205}}) out.push_back({hm(w.first - shift), hm(w.second - shift)});
  return out;
}
inline std::string in_no_switch(const std::string &day, const std::string &hm, const Closes &c) {
  for (auto &w : no_switch_windows(day, c)) if (hm >= w.first && hm < w.second) return w.first + "-" + w.second;
  return "";
}
}  // namespace osacal

#endif
