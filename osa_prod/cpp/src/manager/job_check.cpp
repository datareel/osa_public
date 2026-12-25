// SPDX-License-Identifier: GPL-3.0-or-later
#include "job_check.h"

#include <sys/stat.h>
#include <zlib.h>

#include <algorithm>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <ostream>
#include <sstream>

#include "health.h"
#include "json_io.h"

namespace osa {
namespace fs = std::filesystem;

namespace {
Ts mtime_of(const std::string &p) {
  struct stat st {};
  return ::stat(p.c_str(), &st) == 0 ? static_cast<Ts>(st.st_mtime) : 0;
}
// "... due HH:MM ..." -> the minute, -1 none
int due_of(const std::string &s) {
  size_t p = s.find("due ");
  return p == std::string::npos || s.size() < p + 9 ? -1 : cal::parse_hhmm(s.substr(p + 4, 5));
}
std::string slots_text(const std::vector<int> &v) {
  std::string t;
  for(size_t i = 0; i < v.size() && i < 4; i++) t += (i ? ", " : "") + cal::hhmm(v[i]);
  return v.size() > 4 ? t + " and " + std::to_string(v.size() - 4) + " more" : t;
}
}  // namespace

std::vector<JobDay> check_job_day(const std::vector<JobSpec> &jobs, const std::vector<std::string> &log, const cal::Date &day, Ts now, Ts changed) {
  // Overlap: a slot skipped while the job's own run, started at a known time, was still inside its timeout_sec: the
  // job is busy, not failing (a poll that outlasts its 1-minute slot). Stuck: skipped while that run was past its
  // timeout (+ kStuckSlackSec): the manager's timeout stop did not end it. Skipped: the run's start is not in the log
  // (a manager restart adopted it), judged as before by how many and how long in a row.
  enum Mark { None = 0, Missed, Overlap, Skipped, Stuck, Ran };
  struct Seen {
    std::map<int, Mark> slots;
    int ok = 0, failed = 0, last = -1;
    bool open = false;
    Ts open_since = 0;   // the open run's start from its "started" line; 0 unknown
  };
  std::map<std::string, int> timeout_of;
  for(const JobSpec &j : jobs) timeout_of[j.name] = j.timeout_sec;
  std::map<std::string, Seen> seen;
  for(const std::string &l : log) {   // 2026-12-23T02:25:02 job NAME: started (due 02:25)
    if(l.size() < 25 || l.compare(19, 5, " job ") != 0) continue;
    size_t c = l.find(": ", 24);
    if(c == std::string::npos) continue;
    std::string what = l.substr(c + 2), name = l.substr(24, c - 24);
    Seen &s = seen[name];
    int lm = cal::parse_hhmm(l.substr(11, 5));
    Ts lt = lm < 0 ? 0 : cal::from_et(day, lm) + std::atoi(l.c_str() + 17);
    auto mark = [&](Mark m) {
      int d = due_of(what);
      if(d >= 0) s.slots[d] = std::max(s.slots[d], m);
    };
    if(what.rfind("started (asked", 0) == 0) s.open = true, s.open_since = lt;   // A250: a wake run is no slot (its text may say "due")
    else if(what.rfind("started", 0) == 0) mark(Ran), s.open = true, s.open_since = lt;
    else if(what.rfind("covered", 0) == 0) mark(Ran);         // A250: a slot the wake run in progress did
    else if(what.rfind("skip_running", 0) == 0) {
      auto t = timeout_of.find(name);
      int limit = t == timeout_of.end() ? 0 : t->second;
      if(!s.open || s.open_since == 0 || lt == 0 || lt < s.open_since) mark(Skipped);
      else if(limit > 0 && lt - s.open_since > limit + kStuckSlackSec) mark(Stuck);
      else mark(Overlap);
    } else if(what.rfind("missed", 0) == 0) mark(Missed);
    else if(what.rfind("exit ", 0) == 0) {
      s.last = std::atoi(what.c_str() + 5);
      s.open = false;
      s.open_since = 0;
      // the check's own exit 1 only says other rows failed (each is its own row): not a failure of the check itself.
      // Its exit 2 (jobs.json or the log unreadable) still is.
      bool own_found = name == kJobCheckName && s.last == 1;
      (s.last == 0 || own_found ? s.ok : s.failed)++;
    }
  }
  std::vector<JobDay> out;
  for(const JobSpec &j : jobs) {
    if(!j.enabled || j.kind != JobKind::Scheduled) continue;
    JobDay r;
    r.job = j.name;
    const Seen &s = seen[j.name];
    std::vector<int> gone, stuck_at;
    int in_a_row = 0, longest = 0;   // skipped slots whose run's start is unknown
    for(int m : fire_minutes(j, day)) {
      if(cal::from_et(day, m) + kJobSlackMin * 60 > now) break;
      r.due++;
      auto it = s.slots.find(m);
      Mark k = it == s.slots.end() ? None : it->second;
      in_a_row = k == Skipped ? in_a_row + 1 : 0;
      longest = std::max(longest, in_a_row);
      if(k == Ran) r.ran++;
      else if(k == Overlap) r.overlap++;
      else if(k == Skipped) r.skipped++;
      else if(k == Stuck) r.stuck++, stuck_at.push_back(m);
      else if(k == Missed) r.missed++, gone.push_back(m);
      else if(cal::from_et(day, m) < changed && (s.slots.empty() || s.slots.begin()->first > m)) r.before_change++;
      else r.silent++, gone.push_back(m);
    }
    if(r.due == 0) continue;
    r.ok = s.ok;
    r.failed = s.failed;
    r.last_exit = s.last;
    const bool rare = r.due <= 8;
    const int not_run = r.missed + r.silent;
    const bool often = not_run >= 3 && not_run * 5 > r.due;
    // a run that hangs skips slot after slot. A job that takes longer than its interval skips every other one and works
    const bool stuck = r.stuck > 0 || (r.due >= 5 && (longest * 2 > r.due || longest >= 30));
    std::string t;
    auto say = [&](const std::string &x) { t += (t.empty() ? "" : "; ") + x; };
    if(!gone.empty()) say(std::to_string(gone.size()) + " of " + std::to_string(r.due) + " not run (" + slots_text(gone) + ")");
    if(r.stuck) say(std::to_string(r.stuck) + " skipped while its run was past its " + std::to_string(j.timeout_sec) + " s timeout (" + slots_text(stuck_at) + ")");
    if(r.skipped) say(std::to_string(r.skipped) + " skipped, the run before still going");
    if(r.overlap) say(std::to_string(r.overlap) + " skipped while its own run was still going, within its timeout (not a failure)");
    if(r.failed) say(std::to_string(r.failed) + " failed, last exit " + std::to_string(r.last_exit));
    if(r.before_change) say(std::to_string(r.before_change) + " due before the job list last changed");
    if(s.open) say("running now");
    if((not_run > 0 && (rare || often)) || stuck || (rare && r.failed > 0 && r.last_exit != 0 && !(j.name == kJobCheckName && r.last_exit == 1)))
      r.verdict = "FAIL";
    else if(not_run || r.skipped * 10 > r.due || r.failed || r.before_change) r.verdict = "WARN";
    else r.verdict = "PASS";
    r.alert = r.verdict == "FAIL" && (stuck || (r.silent > 0 && (rare || often)));   // missed: jobs_missed told it
    r.text = t.empty() ? std::to_string(r.ran) + " of " + std::to_string(r.due) + " run" : t;
    out.push_back(r);
  }
  return out;
}

std::map<std::string, std::string> stale_lists(const std::string &osa_root, Ts now) {
  std::map<std::string, std::string> out;
  cal::EtTime et = cal::to_et(now);
  cal::Session s = cal::session_at(now);
  if(s == cal::Session::Closed) return out;
  int start = s == cal::Session::Pre ? 240 : s == cal::Session::Regular ? 570 : cal::close_minute(et.date);
  if(et.minute < start + kListGraceMin) return out;
  const std::string sip = osa_root + "/screeners/sip/";
  const std::string name = s == cal::Session::Pre ? "pre" : s == cal::Session::Regular ? "regular" : "post";
  const std::vector<std::pair<std::string, std::string>> files = {{"sip_" + name, sip + "reports/sip_daytrade_top10_" + name + ".csv"},
                                                                  {"gainers", sip + "gainers/alpaca_gainers.json"}};
  for(const auto &f : files) {
    Ts t = mtime_of(f.second);
    std::string file = fs::path(f.second).filename().string();
    if(t == 0) out[f.first] = file + " is missing";
    else if(now - t > kListStaleMin * 60) out[f.first] = file + " is " + std::to_string((now - t) / 60) + " minutes old (limit " + std::to_string(kListStaleMin) + ")";
  }
  return out;
}

std::vector<std::string> manager_log_of(const std::string &prod_data, const cal::Date &day) {
  std::vector<std::string> out;
  const std::string d = cal::iso(day), next = cal::iso(cal::civil_from_days(cal::days_from_civil(day) + 1));
  const std::string old = prod_data + "/logs/old/osa_manager.log.";
  for(const std::string &p : {old + d + ".gz", old + next + ".gz", prod_data + "/logs/osa_manager.log"}) {   // gzread reads plain files too
    gzFile f = ::gzopen(p.c_str(), "rb");
    if(!f) continue;
    std::string line;
    char buf[8192];
    while(::gzgets(f, buf, sizeof buf)) {
      line += buf;
      if(line.empty() || line.back() != '\n') continue;
      line.pop_back();
      if(line.compare(0, 10, d) == 0) out.push_back(line);
      line.clear();
    }
    ::gzclose(f);
  }
  return out;
}

int run_job_check(const JobCheckOptions &o, std::ostream &out) {
  cal::EtTime et = cal::to_et(o.now);
  cal::Date day = et.date;
  if(!o.day.empty()) {
    if(!cal::parse_date(o.day, day)) {
      out << "jobs check: not a day: " << o.day << "\n";
      return 2;
    }
  } else if(et.minute < 240 && !o.lists_only) day = cal::civil_from_days(cal::days_from_civil(day) - 1);
  const std::string dir = o.prod_data + "/var/job_check", iso = cal::iso(day);
  J report{{"schema", "job_check/1"}, {"time", cal::et_iso(o.now)}, {"day", iso}, {"jobs", J::array()}, {"lists", J::object()}};
  std::map<std::string, std::string> tell;   // alert key -> text
  int fails = 0, warns = 0, passes = 0;
  std::ostringstream txt;

  if(!o.lists_only) {
    const std::string jp = o.prod_data + "/etc/jobs.json";
    J file;
    std::vector<JobSpec> jobs;
    std::vector<std::string> errs;
    std::string why;
    if(!read_json(jp, file, &why) || !load_jobs(file, jobs, errs)) {
      out << "jobs check: " << jp << ": " << (errs.empty() ? why : errs.front()) << "\n";
      return 2;
    }
    std::vector<std::string> log = manager_log_of(o.prod_data, day);
    if(log.empty()) txt << "FAIL  the manager wrote no log line on " << iso << "\n", fails++;
    for(const JobDay &r : check_job_day(jobs, log, day, o.now, mtime_of(jp))) {
      report["jobs"].push_back(J{{"job", r.job}, {"verdict", r.verdict}, {"text", r.text}, {"due", r.due}, {"ran", r.ran}, {"ok", r.ok},
                                 {"failed", r.failed}, {"skipped", r.skipped}, {"overlap", r.overlap}, {"stuck", r.stuck},
                                 {"missed", r.missed}, {"silent", r.silent}});
      if(r.verdict == "PASS") {
        passes++;
        continue;
      }
      (r.verdict == "FAIL" ? fails : warns)++;
      txt << r.verdict << "  " << r.job << ": " << r.text << "\n";
      if(r.alert) tell["job_check:" + r.job] = iso + " job " + r.job + ": " + r.text;
    }
  }
  if(day == et.date)
    for(const auto &kv : stale_lists(o.osa_root, o.now)) {
      report["lists"][kv.first] = kv.second;
      tell["list_stale:" + kv.first] = kv.second;
      txt << "FAIL  list " << kv.first << ": " << kv.second << "\n";
      fails++;
    }
  txt << (o.lists_only ? "lists " : "jobs ") << iso << ": " << passes << " PASS, " << warns << " WARN, " << fails << " FAIL\n";
  out << txt.str();
  if(o.print_only) return fails ? 1 : 0;

  // what is told once while it lasts: told.json holds the keys now wrong; one that clears is told again when it is back
  const std::string tp = dir + "/told.json";
  J told;
  if(!read_json(tp, told) || !told.is_object()) told = J::object();
  J keep = J::object();
  HealthSettings hs;
  HealthFile hf(o.prod_data + "/etc/health.json");
  hf.reload(hs);
  AlertLog alerts(o.prod_data + "/var/alerts.jsonl", hs.alert_daily_cap);
  alerts.set_source("osa_jobs_check");
  for(const auto &kv : tell) {
    std::string mark = kv.first.rfind("job_check:", 0) == 0 ? iso : "now";
    if(told.value(kv.first, std::string()) != mark) alerts.raise(kv.first, "warn", kv.second, o.now);
    keep[kv.first] = mark;
  }
  for(auto it = told.begin(); it != told.end(); ++it)   // the other kind of check knows nothing about these
    if(o.lists_only && it.key().rfind("job_check:", 0) == 0) keep[it.key()] = it.value();
  std::error_code ec;
  fs::create_directories(dir, ec);
  atomic_write(tp, keep.dump() + "\n");
  if(!o.lists_only) {
    atomic_write(dir + "/" + iso + ".json", report.dump(1) + "\n");
    atomic_write(dir + "/" + iso + ".txt", txt.str());
  }
  return fails ? 1 : 0;
}

}  // namespace osa
