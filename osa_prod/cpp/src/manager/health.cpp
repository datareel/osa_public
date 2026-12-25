// SPDX-License-Identifier: GPL-3.0-or-later
#include "health.h"

#include <algorithm>
#include <cstdio>
#include <sys/stat.h>

#include "calendar.h"
#include "core_host.h"   // content_hash
#include "json_get.h"

namespace osa {

bool load_health(const J &file, HealthSettings &out, std::vector<std::string> &errs) {
  HealthSettings s;
  if(!file.is_object()) {
    errs.push_back("health.json must be an object");
    return false;
  }
  for(auto it = file.begin(); it != file.end(); ++it) {
    const std::string &k = it.key();
    const J &v = it.value();
    auto whole = [&](int &f, int lo, int hi) {
      if(!v.is_number_integer() || v.get<long long>() < lo || v.get<long long>() > hi)
        errs.push_back(k + " must be a whole number " + std::to_string(lo) + ".." + std::to_string(hi));
      else f = v.get<int>();
    };
    if(k == "description") continue;
    else if(k == "refusal_min") whole(s.refusal_min, 1, 100000);
    else if(k == "alert_daily_cap") whole(s.alert_daily_cap, 1, 1000);
    else if(k == "loop_warn_sec") whole(s.loop_warn_sec, 1, 3600);          // A182
    else if(k == "loop_alert_sec") whole(s.loop_alert_sec, 5, 7200);
    else if(k == "loop_start_grace_sec") whole(s.loop_start_grace_sec, 0, 7200);
    else if(k == "loop_restart_sec") whole(s.loop_restart_sec, 0, 86400);   // A418
    else if(k == "late_bars_alert") whole(s.late_bars_alert, 1, 100000);   // A199
    else if(k == "held_no_bar_min") whole(s.held_no_bar_min, 2, 390);
    else if(k == "refusal_check_at") {
      int m = v.is_string() ? cal::parse_hhmm(v.get<std::string>()) : -1;
      if(m < 4 * 60 || m > 20 * 60) errs.push_back("refusal_check_at must be \"HH:MM\" from 04:00 to 20:00");
      else s.refusal_check_minute = m;
    } else errs.push_back(k + ": unknown key");
  }
  if(s.loop_alert_sec < s.loop_warn_sec) errs.push_back("loop_alert_sec must be at least loop_warn_sec");
  if(s.loop_restart_sec > 0 && s.loop_restart_sec < s.loop_alert_sec) errs.push_back("loop_restart_sec must be 0 or at least loop_alert_sec");
  if(!errs.empty()) return false;
  out = s;
  return true;
}

bool HealthFile::reload(HealthSettings &s) {
  std::string text;
  std::uint64_t h = read_text(path_, text) ? content_hash(text) : 0;
  if(h == seen_) return false;
  seen_ = h;
  if(h == 0) {   // no file: the defaults
    error_.clear();
    s = HealthSettings();
    return true;
  }
  J j = J::parse(text, nullptr, false);
  std::vector<std::string> errs;
  HealthSettings next;
  if(j.is_discarded()) errs.push_back("health.json is not valid JSON");
  else load_health(j, next, errs);
  if(!errs.empty()) {
    error_.clear();
    for(const auto &e : errs) error_ += (error_.empty() ? "" : "; ") + e;
    error_ += " (keeps the last good health settings)";
    return false;
  }
  error_.clear();
  s = next;
  return true;
}

// ---- A182: the loop watchdog ----
void LoopWatch::tick(double secs, Ts now, const HealthSettings &hs, AlertLog &alerts, std::vector<std::string> &notes) {
  std::string day = cal::iso(cal::to_et(now).date);
  if(day != day_) {
    day_ = day;
    max_ = 0;
    max_at_ = 0;
    slow_ = stalls_ = 0;
  }
  last_ = secs;
  if(secs > max_) {
    max_ = secs;
    max_at_ = now;
  }
  char buf[32];
  std::snprintf(buf, sizeof buf, "%.1f", secs);
  if(secs >= hs.loop_alert_sec) {
    stalls_++;
    std::string text = std::string("the manager loop was held ") + buf + " s in one cycle (every core waited; alert at " +
                       std::to_string(hs.loop_alert_sec) + " s)";
    alerts.raise("loop_stall", "error", text, now);
    notes.push_back("health: " + text);
  } else if(secs >= hs.loop_warn_sec) {
    slow_++;
    notes.push_back(std::string("health: slow cycle ") + buf + " s (warn at " + std::to_string(hs.loop_warn_sec) + " s)");
  }
}

J LoopWatch::status() const {
  return J{{"last_cycle_sec", last_}, {"max_cycle_sec_today", max_}, {"max_at", max_at_ ? cal::et_iso(max_at_) : ""},
           {"slow_today", slow_}, {"stalls_today", stalls_}};
}

std::string loop_hung_reason(long status_age, long running_for, const HealthSettings &hs) {
  if(running_for >= 0 && running_for < hs.loop_start_grace_sec) return "";
  if(status_age < 0) {
    if(running_for < 0) return "";
    return "the running manager has written no status in " + std::to_string(running_for) + " s";
  }
  if(status_age <= hs.loop_alert_sec) return "";
  return "the running manager's status is " + std::to_string(status_age) + " s old (a cycle has not returned; alert at " +
         std::to_string(hs.loop_alert_sec) + " s): every core is waiting";
}

bool JobHealth::on_exit(const std::string &job, int code, int fail_after, int clear_after) {
  JobHealthState &s = st_[job];
  s.runs++;
  s.last_exit = code;
  if(code == 0) {
    s.streak = 0;
    if(s.flagged && ++s.good < std::max(1, clear_after)) return false;   // still flagged until clear_after good runs
    s.flagged = false;
    s.good = 0;
    return false;
  }
  s.failures++;
  s.streak++;
  s.good = 0;
  if(!s.flagged && s.streak >= std::max(1, fail_after)) {
    s.flagged = true;
    return true;
  }
  return false;
}

const JobHealthState *JobHealth::get(const std::string &job) const {
  auto it = st_.find(job);
  return it == st_.end() ? nullptr : &it->second;
}

std::vector<std::string> JobHealth::flagged() const {
  std::vector<std::string> v;
  for(const auto &kv : st_)
    if(kv.second.flagged) v.push_back(kv.first);
  return v;
}

J JobHealth::status() const {
  J j = J::object();
  for(const auto &kv : st_)
    j[kv.first] = J{{"fail_streak", kv.second.streak}, {"flagged", kv.second.flagged}, {"last_exit", kv.second.last_exit},
                    {"runs", kv.second.runs}, {"failures", kv.second.failures}};
  return j;
}

long heartbeat_age(Ts started, Ts mtime, Ts now) {
  Ts from = std::max(started, mtime);   // mtime < 0 (missing) -> the start
  return static_cast<long>(now - from);
}

void count_refusals(const std::string &day_folder, int &refusals, int &placed) {
  int decided = 0, gate = 0;
  placed = 0;
  for(const J &r : read_jsonl(day_folder + "/decisions.jsonl"))
    if(json_text(r, "result") == "refused") decided++;   // typed reads: never a throw in the cycle (A141)
  for(const J &r : read_jsonl(day_folder + "/journal.jsonl")) {
    std::string t = json_text(r, "type");
    if(t == "refused" && json_text(r, "purpose") == "entry") gate++;
    else if(t == "order" && json_text(r, "purpose") == "entry") placed++;
  }
  refusals = std::max(decided, gate);
}

bool CoreWatch::check(const std::string &core, const std::string &day, int minute, int refusals, int placed,
                      const HealthSettings &s) {
  Seen &x = st_[core + "|" + day];
  x.refusals = refusals;
  x.placed = placed;
  if(x.flagged || minute < s.refusal_check_minute) return false;
  if(refusals >= s.refusal_min && placed == 0) {
    x.flagged = true;
    return true;
  }
  return false;
}

bool CoreWatch::flagged(const std::string &core, const std::string &day) const {
  auto it = st_.find(core + "|" + day);
  return it != st_.end() && it->second.flagged;
}

J CoreWatch::status(const std::string &core, const std::string &day) const {
  auto it = st_.find(core + "|" + day);
  if(it == st_.end()) return J{{"refusals", 0}, {"placed_entries", 0}, {"all_refused", false}};
  return J{{"refusals", it->second.refusals}, {"placed_entries", it->second.placed}, {"all_refused", it->second.flagged}};
}

const std::vector<ContractFile> &contract_files() {
  // the readers' own limits (the internal contract table): OTT finds OSA on the node by sip_candidates.csv; the
  // hold lists and the market inputs are used only when at most 26 h old
  static const std::vector<ContractFile> files = {
      {"screeners/sip/reports/sip_candidates.csv", 0, "OTT finds OSA by this file"},
      {"screeners/tam/reports/tam_top10.csv", 26 * 3600, "OTT hold list"},
      {"screeners/fam/reports/fam_top10.csv", 26 * 3600, "OTT hold list"},
      {"market/inputs/inputs.json", 26 * 3600, "OTT and OOA short interest and float"},
  };
  return files;
}

static std::string age_words(long sec) {
  return sec >= 7200 ? std::to_string(sec / 3600) + " h" : std::to_string(sec / 60) + " min";
}

std::vector<std::string> contract_file_problems(const std::string &root, Ts now, const std::vector<ContractFile> &files) {
  std::vector<std::string> out;
  for(const ContractFile &f : files) {
    struct stat st;
    std::string p = root + "/" + f.path;
    if(::stat(p.c_str(), &st) != 0) {
      out.push_back("missing: " + f.path + " (" + f.reader + ")");
      continue;
    }
    long age = static_cast<long>(now - static_cast<Ts>(st.st_mtime));
    if(f.max_age_sec > 0 && age > f.max_age_sec)
      out.push_back("stale: " + f.path + " is " + age_words(age) + " old, the limit is " + age_words(f.max_age_sec) + " (" + f.reader + ")");
  }
  return out;
}

}  // namespace osa
