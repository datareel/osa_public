// SPDX-License-Identifier: GPL-3.0-or-later
#include "news_alert.h"

#include "calendar.h"
#include "json_io.h"

namespace osa::news {

std::string alerts_path(const std::string &prod_data) { return prod_data + "/var/alerts.jsonl"; }

int alerts_today(const std::string &prod_data, Ts now, const std::string &key) {
  std::string day = cal::et_iso(now).substr(0, 10);
  int n = 0;
  for(const auto &r : read_jsonl(alerts_path(prod_data)))
    if(r.is_object() && r.value("key", "") == key && r.value("time", "").substr(0, 10) == day) n++;
  return n;
}

bool raise_alert(const std::string &prod_data, Ts now, const std::string &key, const std::string &level, const std::string &text,
                 int daily_cap) {
  bool wrote = false;
  std::string path = alerts_path(prod_data);
  with_lock(path, [&] {
    if(alerts_today(prod_data, now, key) >= daily_cap) return;
    wrote = append_jsonl(path, J{{"time", cal::et_iso(now)}, {"key", key}, {"level", level}, {"text", text}});
  });
  return wrote;
}

}  // namespace osa::news
