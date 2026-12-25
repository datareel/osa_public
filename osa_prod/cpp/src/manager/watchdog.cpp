// SPDX-License-Identifier: GPL-3.0-or-later
#include "watchdog.h"

#include <algorithm>
#include <cstdlib>
#include <filesystem>

#include "json_io.h"

namespace osa {
namespace fs = std::filesystem;

namespace {
// the times of the last `keep` seconds (a time in the future, after a clock change, goes too)
void recent(std::vector<Ts> &v, Ts now, Ts keep) {
  v.erase(std::remove_if(v.begin(), v.end(), [&](Ts t) { return t > now || now - t >= keep; }), v.end());
}
std::vector<Ts> times(const J &j, const char *k) {
  std::vector<Ts> v;
  if(j.contains(k) && j[k].is_array())
    for(const J &t : j[k])
      if(t.is_number_integer()) v.push_back(t.get<Ts>());
  return v;
}
Ts whole(const J &j, const char *k) { return j.contains(k) && j[k].is_number_integer() ? j[k].get<Ts>() : 0; }
}  // namespace

WatchState load_watch(const std::string &path) {
  WatchState s;
  J j;
  if(!read_json(path, j) || !j.is_object()) return s;
  s.status_time = whole(j, "status_time");
  s.seen_since = whole(j, "seen_since");
  s.restarts = times(j, "restarts");
  s.starts = times(j, "starts");
  return s;
}

bool save_watch(const std::string &path, const WatchState &s) {
  return atomic_write(path, J{{"schema", "manager_watch/1"}, {"status_time", s.status_time}, {"seen_since", s.seen_since},
                              {"restarts", s.restarts}, {"starts", s.starts}}.dump() + "\n");
}

bool hung_restart_due(WatchState &s, Ts status_time, const HealthSettings &hs, Ts now) {
  if(s.status_time != status_time || s.seen_since == 0 || s.seen_since > now) {
    s.status_time = status_time;
    s.seen_since = now;
    return false;
  }
  if(hs.loop_restart_sec <= 0 || now - status_time < hs.loop_restart_sec || now - s.seen_since < kHungSeenSec) return false;
  recent(s.restarts, now, 86400);
  if(s.restarts.size() >= kRestartsPerDay || (!s.restarts.empty() && now - s.restarts.back() < kRestartGapSec)) return false;
  s.restarts.push_back(now);
  s.status_time = s.seen_since = 0;
  return true;
}

void hung_over(WatchState &s) { s.status_time = s.seen_since = 0; }

bool crash_loop_on_start(WatchState &s, Ts now) {
  recent(s.starts, now, kCrashWindowSec);
  s.starts.push_back(now);
  return s.starts.size() >= kCrashStarts;
}

bool push_is_stale(Ts state_time, Ts now) { return state_time > 0 && now - state_time > kPushStaleSec; }

std::set<pid_t> surviving_groups(const std::string &log_dir) {
  std::set<pid_t> out;
  std::error_code ec;
  for(auto it = fs::directory_iterator(log_dir, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) {
    std::string t;
    if(it->path().extension() != ".run" || !read_text(it->path().string(), t)) continue;
    long p = std::atol(t.c_str());
    if(p > 1) out.insert(static_cast<pid_t>(p));
  }
  return out;
}

}  // namespace osa
