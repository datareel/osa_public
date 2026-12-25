// SPDX-License-Identifier: GPL-3.0-or-later
// alerts.h: the ONE alert path of osa_prod (owner rule: no alert scripts on cron lines, no second channel). Anything that
// needs the owner's eye calls AlertLog::raise(key, level, text, now); the alert is appended to
// $OSA_PROD_DATA/var/alerts.jsonl as one JSON line:
//   {"time": "2026-12-11T11:00:30", "day": "2026-12-11", "key": "job_fail_streak:regression_fit",
//    "level": "warn", "text": "...", "source": "osa_manager"}
// Each key is written at most `daily_cap` times per US Eastern day, then once every 4 hours while it is still raised
// (A414) (the old OSA sent ~631 alerts in 10 days, ~85 %
// replication noise); further raises of that key that day are only counted ("suppressed" in the status).
// The counts are rebuilt from the file, so a manager restart does not reset the cap. Delivery is a
// separate job that reads this file (the FAILs to the phone: alert_push.h, job alert_push); this code makes no
// network call.
#ifndef OSA_ALERTS_H
#define OSA_ALERTS_H

#include <map>
#include <string>

#include "json_io.h"
#include "types.h"

namespace osa {

constexpr Ts kAlertRepeatSec = 4 * 3600;   // past the cap: at most one line per key in this time

class AlertLog {
public:
  explicit AlertLog(std::string path, int daily_cap = 3) : path_(std::move(path)), cap_(daily_cap) {}
  void set_cap(int cap) { cap_ = cap; }
  // A210: the "source" of each line (default osa_manager; the ai group's manager writes osa_manager_ai)
  void set_source(std::string source) { source_ = std::move(source); }
  int cap() const { return cap_; }
  // true when the alert was written; false when the key's cap for today is used up (it is counted instead)
  bool raise(const std::string &key, const std::string &level, const std::string &text, Ts now);
  int written_today(const std::string &key) const;
  int suppressed_today(const std::string &key) const;
  const std::string &path() const { return path_; }
  J status() const;

private:
  void load_day(const std::string &day);
  std::string path_, day_, source_ = "osa_manager";
  int cap_;
  std::map<std::string, int> written_, suppressed_;
  std::map<std::string, Ts> last_;   // key -> the time of today's last line
};

}  // namespace osa

#endif
