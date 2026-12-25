// SPDX-License-Identifier: GPL-3.0-or-later
#include "scheduler.h"

#include <fcntl.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <regex>
#include <sstream>

#include "core_host.h"   // content_hash

namespace fs = std::filesystem;

namespace osa {

int resolve_anchor(const std::string &s, const cal::Date &day) {
  int m = cal::parse_hhmm(s);
  if(m >= 0) return m;
  static const std::regex rx("^(open|close|post_end)([+-][0-9]{1,3})?$");
  std::smatch mm;
  if(!std::regex_match(s, mm, rx)) return -1;
  int base = mm[1] == "open" ? 570 : mm[1] == "close" ? cal::close_minute(day)
                                                       : cal::session_end_minute(day, cal::Session::Post);
  int off = mm[2].matched ? std::stoi(mm[2].str()) : 0;
  int r = base + off;
  return r >= 0 && r < 1440 ? r : -1;
}

bool day_matches(const JobSpec &j, const cal::Date &day) {
  int wd = cal::weekday(day);
  switch(j.days) {
  case DayRule::Trading: return cal::is_trading_day(day);
  case DayRule::Weekdays: return wd >= 1 && wd <= 5;
  case DayRule::Daily: return true;
  case DayRule::List: return j.weekdays.count(wd) > 0;
  case DayRule::BeforeTrading: return cal::is_trading_day(cal::civil_from_days(cal::days_from_civil(day) + 1));
  }
  return false;
}

std::vector<int> fire_minutes(const JobSpec &j, const cal::Date &day) {
  std::vector<int> out;
  if(j.kind != JobKind::Scheduled || !day_matches(j, day)) return out;
  for(const std::string &a : j.at) {
    int m = resolve_anchor(a, day);
    if(m >= 0) out.push_back(m);
  }
  if(j.every_min > 0) {
    int a = j.from.empty() ? 0 : resolve_anchor(j.from, day), b = j.to.empty() ? 1439 : resolve_anchor(j.to, day);
    for(int m = a; a >= 0 && b >= 0 && m <= b; m += j.every_min) out.push_back(m);
  }
  std::sort(out.begin(), out.end());
  out.erase(std::unique(out.begin(), out.end()), out.end());
  return out;
}

static const std::map<std::string, int> kDays = {{"sun", 0}, {"mon", 1}, {"tue", 2}, {"wed", 3},
                                                 {"thu", 4}, {"fri", 5}, {"sat", 6}};

bool load_jobs(const J &file, std::vector<JobSpec> &out, std::vector<std::string> &errs) {
  out.clear();
  if(!file.is_object() || !file.contains("jobs") || !file["jobs"].is_array()) {
    errs.push_back("the file must be {\"jobs\": [...]}");
    return false;
  }
  for(auto it = file.begin(); it != file.end(); ++it)
    if(it.key() != "jobs" && it.key() != "description") errs.push_back(it.key() + ": unknown key");
  static const std::set<std::string> keys = {"name", "description", "command", "kind", "days", "at", "every_min",
                                             "from", "to", "timeout_sec", "catchup_min", "restart", "enabled",
                                             "old_cron", "fail_alert_after", "clear_after", "survive_restart", "heartbeat_file", "stale_sec",
                                             "wake_on", "wake_gap_min", "wake_from", "wake_to",
                                             "wake_closed_max_h",
                                             "not_in_build"};   // not_in_build: the Python twin's note (documentation here)
  static const std::regex name_rx("^[a-z0-9_]{1,64}$");
  std::set<std::string> names;
  cal::Date probe;
  cal::parse_date("2026-12-24", probe);   // an early close day: anchors must resolve there too
  for(const J &j : file["jobs"]) {
    JobSpec s;
    std::string where = "job";
    if(!j.is_object()) {
      errs.push_back("a job is not an object");
      continue;
    }
    if(j.contains("name") && j["name"].is_string()) s.name = j["name"].get<std::string>();
    where = "job " + (s.name.empty() ? std::string("?") : s.name);
    if(!std::regex_match(s.name, name_rx)) errs.push_back(where + ": name must be [a-z0-9_]+");
    if(!names.insert(s.name).second) errs.push_back(where + ": the name is used twice");
    for(auto it = j.begin(); it != j.end(); ++it)
      if(!keys.count(it.key())) errs.push_back(where + ": " + it.key() + ": unknown key");
    auto str = [&](const char *k, std::string &v) {
      if(!j.contains(k)) return;
      if(j[k].is_string()) v = j[k].get<std::string>();
      else errs.push_back(where + ": " + k + " must be a string");
    };
    auto num = [&](const char *k, int &v, int lo, int hi) {
      if(!j.contains(k)) return;
      if(!j[k].is_number_integer() || j[k].get<long long>() < lo || j[k].get<long long>() > hi)
        errs.push_back(where + ": " + k + " must be a whole number " + std::to_string(lo) + ".." + std::to_string(hi));
      else v = j[k].get<int>();
    };
    str("description", s.description);
    str("old_cron", s.old_cron);
    if(!j.contains("command") || !j["command"].is_array() || j["command"].empty()) errs.push_back(where + ": command must be a list of words");
    else
      for(const J &w : j["command"]) {
        if(!w.is_string()) errs.push_back(where + ": command words must be strings");
        else s.command.push_back(w.get<std::string>());
      }
    std::string kind = "scheduled", restart, days = "trading";
    str("kind", kind);
    if(kind == "service") s.kind = JobKind::Service, s.restart = Restart::Always, s.timeout_sec = 0;
    else if(kind != "scheduled") errs.push_back(where + ": kind must be scheduled or service");
    str("restart", restart);
    if(!restart.empty()) {
      if(restart == "never") s.restart = Restart::Never;
      else if(restart == "on_failure") s.restart = Restart::OnFailure;
      else if(restart == "always") s.restart = Restart::Always;
      else errs.push_back(where + ": restart must be never, on_failure or always");
    }
    if(j.contains("days") && j["days"].is_array()) {
      s.days = DayRule::List;
      for(const J &d : j["days"]) {
        auto f = d.is_string() ? kDays.find(d.get<std::string>()) : kDays.end();
        if(f == kDays.end()) errs.push_back(where + ": days: not a day name");
        else s.weekdays.insert(f->second);
      }
    } else {
      str("days", days);
      if(days == "trading") s.days = DayRule::Trading;
      else if(days == "weekdays") s.days = DayRule::Weekdays;
      else if(days == "daily") s.days = DayRule::Daily;
      else if(days == "before_trading") s.days = DayRule::BeforeTrading;
      else errs.push_back(where + ": days must be trading, weekdays, daily, before_trading or a list of day names");
    }
    if(j.contains("at")) {
      if(!j["at"].is_array()) errs.push_back(where + ": at must be a list");
      else
        for(const J &a : j["at"]) {
          if(!a.is_string() || resolve_anchor(a.get<std::string>(), probe) < 0) errs.push_back(where + ": at: not a time (" + a.dump() + ")");
          else s.at.push_back(a.get<std::string>());
        }
    }
    num("every_min", s.every_min, 1, 1440);
    str("from", s.from);
    str("to", s.to);
    if(!s.from.empty() && resolve_anchor(s.from, probe) < 0) errs.push_back(where + ": from: not a time");
    if(!s.to.empty() && resolve_anchor(s.to, probe) < 0) errs.push_back(where + ": to: not a time");
    num("timeout_sec", s.timeout_sec, 0, 86400);
    num("catchup_min", s.catchup_min, 0, 120);
    if(s.kind == JobKind::Scheduled) {   // A415: a job that runs once a day must not fail three days before it is told
      JobSpec every = s;
      every.days = DayRule::Daily;
      size_t n = fire_minutes(every, probe).size();
      s.fail_alert_after = n <= 2 ? 1 : n <= 8 ? 2 : 3;
    }
    num("fail_alert_after", s.fail_alert_after, 1, 1000);
    num("clear_after", s.clear_after, 1, 1000);
    if(j.contains("survive_restart")) {
      if(!j["survive_restart"].is_boolean()) errs.push_back(where + ": survive_restart must be true or false");
      else if(s.kind == JobKind::Service) errs.push_back(where + ": survive_restart is for scheduled jobs");
      else s.survive_restart = j["survive_restart"].get<bool>();
    }
    str("heartbeat_file", s.heartbeat_file);
    num("stale_sec", s.stale_sec, 1, 86400);
    if(!s.heartbeat_file.empty() && (s.heartbeat_file[0] == '/' || s.heartbeat_file.find("..") != std::string::npos))
      errs.push_back(where + ": heartbeat_file must be a path under $OSA_PROD_DATA (relative, no ..)");
    if(s.heartbeat_file.empty() != (s.stale_sec == 0)) errs.push_back(where + ": heartbeat_file and stale_sec go together");
    if(!s.heartbeat_file.empty() && kind != "service") errs.push_back(where + ": heartbeat_file is for services");
    // A250: the news bus wakes
    if(j.contains("wake_on")) {
      static const std::set<std::string> words = {"news_strong", "news", "spike", "halt", "gap_plan", "macro", "owner", "any"};
      if(!j["wake_on"].is_array()) errs.push_back(where + ": wake_on must be a list");
      else
        for(const J &w : j["wake_on"]) {
          if(!w.is_string() || !words.count(w.get<std::string>()))
            errs.push_back(where + ": wake_on: one of news_strong, news, spike, halt, gap_plan, macro, owner, any");
          else s.wake_on.insert(w.get<std::string>());
        }
      if(!s.wake_on.empty() && kind == "service") errs.push_back(where + ": wake_on is for scheduled jobs");
    }
    num("wake_gap_min", s.wake_gap_min, 1, 1440);
    num("wake_closed_max_h", s.wake_closed_max_h, 0, 336);   // A273
    str("wake_from", s.wake_from);
    str("wake_to", s.wake_to);
    if(resolve_anchor(s.wake_from, probe) < 0 || resolve_anchor(s.wake_to, probe) < 0)
      errs.push_back(where + ": wake_from / wake_to must be HH:MM or an anchor");
    if(j.contains("enabled")) {
      if(j["enabled"].is_boolean()) s.enabled = j["enabled"].get<bool>();
      else errs.push_back(where + ": enabled must be true or false");
    }
    if(s.kind == JobKind::Scheduled && s.at.empty() && s.every_min == 0) errs.push_back(where + ": a scheduled job needs at or every_min");
    if(s.kind == JobKind::Service && (!s.at.empty() || s.every_min)) errs.push_back(where + ": a service has no at / every_min");
    out.push_back(s);
  }
  return errs.empty();
}

namespace {
constexpr Ts kWakeMaxAgeSec = 600;   // the old OSA: an event over 10 minutes old wakes nothing
bool started_this_tick(const std::vector<JobAction> &out, const std::string &job) {
  for(const auto &a : out)
    if(a.job == job && a.action == "start") return true;
  return false;
}
}  // namespace

WakeEvent wake_event_of(const J &b) {
  WakeEvent e;
  if(!b.is_object()) return e;
  if(b.contains("ts") && b["ts"].is_number()) e.time = static_cast<Ts>(b["ts"].get<double>());
  std::string kind = b.value("kind", std::string()), rating = b.value("rating", std::string());
  if(!b.contains("ts") || !b["ts"].is_number() || kind.empty()) return e;
  e.fresh = cal::news_fresh_from(e.time);   // A273
  e.matches.insert("any");
  if(kind == "news") {
    e.matches.insert("news");
    if(rating == "explode" || rating == "up_lot" || rating == "down_lot" || rating == "dumped") e.matches.insert("news_strong");
  } else if(kind == "spike" || kind == "halt" || kind == "gap_plan" || kind == "macro") {
    e.matches.insert(kind);
  }
  if(b.contains("source") && b["source"].is_string() && b["source"].get<std::string>() == "owner") e.matches.insert("owner");   // A475
  std::string syms;
  if(b.contains("symbols") && b["symbols"].is_array())
    for(const J &x : b["symbols"])
      if(x.is_string()) syms += (syms.empty() ? "" : ",") + x.get<std::string>();
  std::string title = b.value("title", std::string());
  if(title.size() > 80) title = title.substr(0, 80);
  e.detail = kind + (rating.empty() ? "" : " " + rating) + (syms.empty() ? "" : " " + syms) + (title.empty() ? "" : ": " + title);
  for(char &c : e.detail)
    if(c == '\n' || c == '\r') c = ' ';
  return e;
}

void Scheduler::wake(const WakeEvent &e) {
  for(const JobSpec &j : jobs_) {
    if(!j.enabled || j.kind != JobKind::Scheduled || j.wake_on.empty()) continue;
    bool hit = false;
    for(const auto &w : j.wake_on) hit = hit || e.matches.count(w);
    if(!hit) continue;
    if(e.fresh > e.time && (j.wake_closed_max_h <= 0 || e.fresh - e.time > static_cast<Ts>(j.wake_closed_max_h) * 3600))
      continue;   // A273: closed-market news not queued for this job, or too old by the next session's start
    auto it = wake_wait_.find(j.name);
    if(it == wake_wait_.end() || it->second.time <= e.time) wake_wait_[j.name] = e;   // the newest event waits
  }
}

static std::string times_of(const JobSpec &j) {
  std::string t = std::to_string(static_cast<int>(j.days)) + "|";
  for(int w : j.weekdays) t += std::to_string(w);
  t += "|" + std::to_string(j.every_min) + "|" + j.from + "|" + j.to + "|";
  for(const std::string &a : j.at) t += a + ",";
  return t;
}

void Scheduler::set_jobs(const std::vector<JobSpec> &jobs) {
  for(const JobSpec &j : jobs) {
    std::string t = times_of(j);
    auto it = times_.find(j.name);
    if(it != times_.end() && it->second != t) off_.insert(j.name);   // new times: counted from now, as a job switched on
    times_[j.name] = t;
  }
  jobs_ = jobs;
}

std::vector<JobAction> Scheduler::tick(Ts now, const std::function<bool(const std::string &)> &running,
                                       const std::function<int(const std::string &)> &last_exit) {
  std::vector<JobAction> out;
  cal::EtTime et = cal::to_et(now);
  long dayno = cal::days_from_civil(et.date);
  for(const JobSpec &j : jobs_) {
    if(!j.enabled) {
      off_.insert(j.name);
      wake_wait_.erase(j.name);
      continue;
    }
    // A250: the wake run that ended is a wake run no more
    if(wake_running_.count(j.name) && !running(j.name)) wake_running_.erase(j.name);
    if(j.kind == JobKind::Service) {
      Quick &q = quick_[j.name];
      if(running(j.name)) {
        if(!q.up) q.started = now;
        q.up = true;
        if(now - q.started >= 600) q.ends = 0;
        continue;
      }
      bool first = !service_started_.count(j.name);
      int ex = last_exit(j.name);
      bool go = first || j.restart == Restart::Always || (j.restart == Restart::OnFailure && ex != 0);
      if(q.up) {   // it ended since the last look
        q.up = false;
        q.ends++;
        q.next = q.ends <= 3 ? now : now + std::min<Ts>(300, static_cast<Ts>(5) << std::min(q.ends - 4, 6));
      }
      if(!first && now < q.next) continue;
      if(go) {
        service_started_.insert(j.name);
        q.up = true;   // also for one that ends before the next look: that is the one that must back off
        q.started = now;
        out.push_back({j.name, "start", first ? "service" : "restart (exit " + std::to_string(ex) + ")", et.minute});
      }
      continue;
    }
    auto &done = done_[j.name];
    auto last = last_.find(j.name);
    // A432: a job added or switched on while the others are known has no slots before this moment: they were not missed.
    // Written down at once, so a slot that passes later while the manager is down is still told
    if(off_.erase(j.name) > 0 || last == last_.end()) {
      const std::pair<long, int> from{dayno, et.minute - j.catchup_min - 1};
      if(known_ && (last == last_.end() || last->second < from)) {
        last_[j.name] = from;
        last = last_.find(j.name);
        changed_ = true;
      }
    }
    for(int m : fire_minutes(j, et.date)) {
      if(m > et.minute) break;
      if(done.count({dayno, m})) continue;
      done.insert({dayno, m});
      // A204: handled before a restart (the record names a later or the same slot): not reported again
      if(last != last_.end() && std::make_pair(dayno, m) <= last->second) continue;
      last_[j.name] = {dayno, m};
      last = last_.find(j.name);
      changed_ = true;
      // the spring-forward hour (02:00-02:59 does not exist that day): cron runs such a job once, at 03:00; osa_prod does
      // the same (once, however many slots fell in the hour) and never says "missed" for it
      if(cal::to_et(cal::from_et(et.date, m)).minute != m) {
        int eff = 3 * 60;
        std::vector<int> fm = fire_minutes(j, et.date);
        if(std::find(fm.begin(), fm.end(), eff) != fm.end()) continue;   // its own 03:00 slot does the run
        if(et.minute - eff > j.catchup_min) out.push_back({j.name, "missed", "due " + cal::hhmm(m) + " (the spring-forward hour; the manager was not running at 03:00)", m});
        else if(!running(j.name) && !started_this_tick(out, j.name)) {
          out.push_back({j.name, "start", "due " + cal::hhmm(m) + " (the spring-forward hour: run at 03:00)", m});
          wake_wait_.erase(j.name);
          wake_running_.erase(j.name);
        }
        continue;
      }
      if(et.minute - m > j.catchup_min) out.push_back({j.name, "missed", "due " + cal::hhmm(m) + " (the manager was not running)", m});
      else if(running(j.name) && wake_running_.count(j.name))   // A250: the wake run does the slot's work
        out.push_back({j.name, "covered", "due " + cal::hhmm(m) + ": the wake run in progress does it", m});
      else if(running(j.name)) out.push_back({j.name, "skip_running", "due " + cal::hhmm(m) + ": the last run is still going", m});
      else {
        out.push_back({j.name, "start", "due " + cal::hhmm(m), m});
        wake_wait_.erase(j.name);   // A250: the slot's run sees the event too
        wake_running_.erase(j.name);
      }
    }
    // A250: a waiting news wake (never a slot: done_ and last_ are not touched)
    auto w = wake_wait_.find(j.name);
    if(w != wake_wait_.end()) {
      Ts fresh = std::max(w->second.fresh, w->second.time);   // (an event made without fresh: its time)
      if(fresh > w->second.time) {   // A273: closed-market news reaches the job at its wake_from of that day
        cal::Date fd = cal::to_et(fresh).date;
        int wf = resolve_anchor(j.wake_from, fd);
        if(wf > 0) fresh = std::max(fresh, cal::from_et(fd, wf));
      }
      if(now < fresh) {
        // A273: queued until then
      } else if(now - fresh > kWakeMaxAgeSec || !day_matches(j, et.date)) {
        wake_wait_.erase(w);
      } else if(!running(j.name) && !(started_this_tick(out, j.name))) {
        int from = resolve_anchor(j.wake_from, et.date), to = resolve_anchor(j.wake_to, et.date);
        auto lw = wake_last_.find(j.name);
        bool gap_ok = lw == wake_last_.end() || now - lw->second >= static_cast<Ts>(j.wake_gap_min) * 60;
        if(et.minute < from || et.minute >= to) wake_wait_.erase(w);
        else if(gap_ok) {
          out.push_back({j.name, "wake", "asked: " + w->second.detail, et.minute});
          wake_last_[j.name] = now;
          wake_running_.insert(j.name);
          wake_wait_.erase(w);
        }
      }
    }
    if(last == last_.end()) last_[j.name] = {dayno, et.minute}, changed_ = true;   // the first look of all: nothing was due yet
    // forget old days
    while(!done.empty() && done.begin()->first < dayno - 1) done.erase(done.begin());
  }
  known_ = true;
  return out;
}

J Scheduler::done_state() const {
  J jobs = J::object();
  for(const auto &kv : last_) jobs[kv.first] = J::array({kv.second.first, kv.second.second});
  return J{{"schema", "scheduler_done/1"}, {"jobs", jobs}};
}

void Scheduler::restore_done(const J &state) {
  if(!state.is_object() || state.value("schema", "") != "scheduler_done/1" || !state.contains("jobs") || !state["jobs"].is_object())
    return;
  for(auto it = state["jobs"].begin(); it != state["jobs"].end(); ++it) {
    const J &v = it.value();
    if(!v.is_array() || v.size() != 2 || !v[0].is_number_integer() || !v[1].is_number_integer()) continue;
    std::pair<long, int> p{v[0].get<long>(), v[1].get<int>()};
    auto &cur = last_[it.key()];
    if(p > cur) cur = p;
    known_ = true;
  }
}

bool JobFile::reload(std::vector<JobSpec> &jobs, std::string *why) {
  std::string text;
  if(!read_text(path_, text)) {
    error_ = "cannot read " + path_;
    if(why) *why = error_;
    return false;
  }
  std::uint64_t h = content_hash(text);
  if(h == seen_) {
    if(why) *why = error_;
    return false;
  }
  seen_ = h;
  if(h == good_) {
    error_.clear();
    return false;
  }
  J j = J::parse(text, nullptr, false);
  std::vector<JobSpec> next;
  std::vector<std::string> errs;
  if(j.is_discarded()) errs = {"jobs.json is not valid JSON"};
  else load_jobs(j, next, errs);
  if(!errs.empty()) {
    error_.clear();
    for(const auto &e : errs) error_ += (error_.empty() ? "" : "; ") + e;
    if(why) *why = error_ + " (keeps the last good job list)";
    return false;
  }
  error_.clear();
  good_ = h;
  jobs = next;
  return true;
}

void export_job_roots(const std::string &prod_data, const std::string &ooa_data) {
  if(!prod_data.empty()) ::setenv("OSA_PROD_DATA", prod_data.c_str(), 0);
  if(!ooa_data.empty()) ::setenv("OSA_OOA_DATA", ooa_data.c_str(), 0);
}

namespace {
// the kernel's start time of a process (/proc/<pid>/stat field 22), 0 when it is gone or a zombie
unsigned long long born_at(pid_t pid) {
  std::string t;
  if(pid <= 0 || !read_text("/proc/" + std::to_string(pid) + "/stat", t)) return 0;
  size_t p = t.rfind(')');   // the name before it may hold spaces
  if(p == std::string::npos) return 0;
  std::istringstream in(t.substr(p + 1));
  std::string f;
  for(int i = 3; i <= 22 && in >> f; i++) {
    if(i == 3 && f == "Z") return 0;
    if(i == 22) return std::strtoull(f.c_str(), nullptr, 10);
  }
  return 0;
}
}  // namespace

ProcessRunner::ProcessRunner(std::string log_dir, std::string cwd) : log_dir_(std::move(log_dir)), cwd_(std::move(cwd)) {
  // A416: the runs the manager before this one left going (or that ended while no manager ran)
  std::error_code ec;
  for(auto it = fs::directory_iterator(log_dir_, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) {
    if(it->path().extension() != ".run") continue;
    std::string text;
    long pid = 0;
    long long started = 0;
    int timeout = 0;
    unsigned long long born = 0;
    if(!read_text(it->path().string(), text) || std::sscanf(text.c_str(), "%ld %lld %d %llu", &pid, &started, &timeout, &born) != 4 || pid <= 1) continue;
    Proc p;
    p.pid = static_cast<pid_t>(pid);
    p.started = started;
    p.timeout = timeout;
    p.survives = p.adopted = true;
    p.born = born;
    procs_[it->path().stem().string()] = p;
  }
}

ProcessRunner::~ProcessRunner() { stop_all(); }

bool ProcessRunner::start(const JobSpec &j, Ts now, std::string *why) {
  if(procs_.count(j.name)) {
    if(why) *why = "still running";
    return false;
  }
  std::error_code ec;
  fs::create_directories(log_dir_, ec);
  std::string log = (fs::path(log_dir_) / (j.name + ".log")).string();
  const std::string exitf = exit_file(j.name);
  if(j.survive_restart) fs::remove(exitf, ec);
  pid_t pid = ::fork();
  if(pid < 0) {
    if(why) *why = std::string("fork: ") + std::strerror(errno);
    return false;
  }
  if(pid == 0) {
    ::setpgid(0, 0);
    int fd = ::open(log.c_str(), O_CREAT | O_APPEND | O_WRONLY | O_CLOEXEC, 0644);
    if(fd >= 0) {
      ::dup2(fd, 1);
      ::dup2(fd, 2);
    }
    int nul = ::open("/dev/null", O_RDONLY);
    if(nul >= 0) ::dup2(nul, 0);
    if(!cwd_.empty() && ::chdir(cwd_.c_str()) != 0) ::_exit(126);
    // the run's deadline (UTC s): a job that waits on a provider's rate limit gives up before it (data/rate_limit.h)
    if(j.timeout_sec > 0) ::setenv("OSA_JOB_DEADLINE", std::to_string(now + j.timeout_sec).c_str(), 1);
    else ::unsetenv("OSA_JOB_DEADLINE");
    // A416: a small parent that leaves the job's exit status behind (the command words are its arguments, never shell text)
    static const char kKeepExit[] = "f=$1; shift; \"$@\"; c=$?; echo $c > \"$f.part\" && mv -f \"$f.part\" \"$f\"; exit $c";
    std::vector<char *> argv;
    if(j.survive_restart)
      for(const char *w : {"/bin/sh", "-c", kKeepExit, "osa_job", exitf.c_str()}) argv.push_back(const_cast<char *>(w));
    for(const std::string &w : j.command) argv.push_back(const_cast<char *>(w.c_str()));
    argv.push_back(nullptr);
    ::execvp(argv[0], argv.data());
    ::_exit(127);
  }
  ::setpgid(pid, pid);
  Proc p;
  p.pid = pid;
  p.started = now;
  p.timeout = j.timeout_sec;
  p.survives = j.survive_restart;
  if(p.survives) {
    p.born = born_at(pid);
    atomic_write(run_file(j.name), std::to_string(pid) + " " + std::to_string(now) + " " + std::to_string(j.timeout_sec) + " " +
                                       std::to_string(p.born) + "\n");
  }
  procs_[j.name] = p;
  exits_.erase(j.name);
  return true;
}

int ProcessRunner::last_exit(const std::string &name) const {
  auto it = exits_.find(name);
  return it == exits_.end() ? -1 : it->second;
}

Ts ProcessRunner::started(const std::string &name) const {
  auto it = procs_.find(name);
  return it == procs_.end() ? 0 : it->second.started;
}

bool ProcessRunner::terminate(const std::string &name, Ts now) {
  auto it = procs_.find(name);
  if(it == procs_.end()) return false;
  if(!it->second.termed) {
    ::kill(-it->second.pid, SIGTERM);
    it->second.termed = true;
    it->second.term_at = now;
  }
  return true;
}

std::vector<std::string> ProcessRunner::poll(Ts now) {
  std::vector<std::string> notes;
  reaped_.clear();
  for(auto it = procs_.begin(); it != procs_.end();) {
    Proc &p = it->second;
    int st = 0, code = 0;
    bool ended = false;
    if(p.adopted) {
      if(born_at(p.pid) != p.born || p.born == 0) {   // gone: its exit status, or stopped from outside without one
        ended = true;
        std::string t;
        code = read_text(exit_file(it->first), t) && !t.empty() ? std::atoi(t.c_str()) : 128 + SIGKILL;
      }
    } else if(::waitpid(p.pid, &st, WNOHANG) == p.pid) {
      ended = true;
      code = WIFEXITED(st) ? WEXITSTATUS(st) : 128 + (WIFSIGNALED(st) ? WTERMSIG(st) : 0);
    }
    if(ended) {
      if(p.survives) {
        std::error_code ec;
        fs::remove(run_file(it->first), ec);
        fs::remove(exit_file(it->first), ec);
      }
      exits_[it->first] = code;
      reaped_.push_back({it->first, code});
      notes.push_back(it->first + ": exit " + std::to_string(code) + (p.termed ? " (stopped at its timeout)" : p.adopted ? " (started before the manager's restart)" : ""));
      it = procs_.erase(it);
      continue;
    }
    if(p.timeout > 0 && !p.termed && now - p.started >= p.timeout) {
      ::kill(-p.pid, SIGTERM);
      p.termed = true;
      p.term_at = now;
      notes.push_back(it->first + ": timeout after " + std::to_string(p.timeout) + " s");
    } else if(p.termed && now - p.term_at >= 10) {
      ::kill(-p.pid, SIGKILL);
    }
    ++it;
  }
  return notes;
}

void ProcessRunner::stop_all() {
  for(auto &kv : procs_)
    if(!kv.second.survives) ::kill(-kv.second.pid, SIGTERM);
  for(auto &kv : procs_) {
    if(kv.second.survives) continue;   // A416: the next manager takes it over from its .run file
    int st = 0;
    for(int i = 0; i < 50 && ::waitpid(kv.second.pid, &st, WNOHANG) == 0; i++) ::usleep(20000);
    if(::waitpid(kv.second.pid, &st, WNOHANG) == 0) {
      ::kill(-kv.second.pid, SIGKILL);
      ::waitpid(kv.second.pid, &st, 0);
    }
  }
  procs_.clear();
}

}  // namespace osa
