// SPDX-License-Identifier: GPL-3.0-or-later
#include "alert_push.h"

#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <ostream>
#include <set>

#include "calendar.h"

namespace fs = std::filesystem;

namespace osa {

namespace {

const std::set<std::string> kScorecardKinds = {"red_day", "red_days_3", "red_week", "review_core"};
// A412: warnings that say a part of OSA has stopped working. As WARNs they reached only the alerts file: on 12/21 and
// 12/22 jobs failed run after run and the phone stayed silent
const std::set<std::string> kStoppedKinds = {"job_fail_streak", "service_stale", "core_all_refused", "jobs_missed", "live", "trade_report", "job_check", "list_stale"};

std::string kind_of(const std::string &key) { return key.substr(0, key.find(':')); }

// printable ASCII on one line, runs of spaces squeezed (the old OSA's sender: tr -cd, tr '\n\t' '  ', tr -s ' ')
std::string one_line(const std::string &s) {
  std::string o;
  for(char c : s) {
    unsigned char u = static_cast<unsigned char>(c);
    if(c == '\n' || c == '\t' || c == '\r') c = ' ';
    else if(u < 32 || u > 126) continue;
    if(c == ' ' && (o.empty() || o.back() == ' ')) continue;
    o += c;
  }
  while(!o.empty() && o.back() == ' ') o.pop_back();
  return o;
}

std::string short_host() {
  char hb[256] = {0};
  if(::gethostname(hb, sizeof hb - 1) != 0) return "host";
  std::string h = hb;
  return h.substr(0, h.find('.'));
}

std::string label_of(const std::string &kind) {
  if(kind == "provider_fallback") return "FEED FALLBACK FAIL";
  if(kind == "provider_down") return "FEED DOWN FAIL";
  if(kind == "provider_failed") return "FEED SOURCE FAIL";            // poll "all" (news): one paid source failed
  if(kind == "feeds_paid_disabled") return "PAID FEEDS DISABLED FAIL";  // etc/feeds.json: a chain without a paid provider
  if(kind == "feed_probe") return "FEED CHECK FAIL";
  if(kind == "ready_fail") return "READINESS FAIL";
  if(kScorecardKinds.count(kind)) return "SCORECARD RED";
  if(kind == "job_fail_streak") return "JOB FAILING";
  if(kind == "service_stale") return "SERVICE HUNG";
  if(kind == "core_all_refused") return "CORE TRADES NOTHING";
  if(kind == "jobs_missed") return "JOBS MISSED";
  if(kind == "job_check") return "JOB NOT RUN";
  if(kind == "list_stale") return "LIST STALE";
  if(kind == "live") return "BROKER";
  if(kind == "trade_report") return "REPORT NOT SENT";
  return "FAIL " + kind;
}

struct State {
  unsigned long long ino = 0;
  long long off = 0;
  bool fresh = true;              // no state file yet
  J last = J::object();           // key -> time of the last real push
  J last_would = J::object();     // key -> time of the last "would push" (switch off)
  std::vector<Ts> sent_times;     // real pushes in the last hour (the throttle)
  int held_back = 0;
  J held_kinds = J::array();      // the labels of the held back alerts, for the summary push (A413)
  int held_priority = 0;
  J retry = J::array();           // {"key", "text", "priority", "tries", "t", "next"}
};

State load_state(const std::string &p) {
  State s;
  J j;
  if(!read_json(p, j) || !j.is_object()) return s;
  s.fresh = false;
  s.ino = j.value("ino", 0ULL);
  s.off = j.value("off", 0LL);
  if(j.contains("last") && j["last"].is_object()) s.last = j["last"];
  if(j.contains("last_would") && j["last_would"].is_object()) s.last_would = j["last_would"];
  for(const J &t : j.value("sent_times", J::array()))
    if(t.is_number_integer()) s.sent_times.push_back(t.get<Ts>());
  s.held_back = j.value("held_back", 0);
  if(j.contains("held_kinds") && j["held_kinds"].is_array()) s.held_kinds = j["held_kinds"];
  s.held_priority = j.value("held_priority", 0);
  if(j.contains("retry") && j["retry"].is_array()) s.retry = j["retry"];
  return s;
}

J state_json(const State &s) {
  return J{{"schema", "alert_push/1"}, {"ino", s.ino}, {"off", s.off}, {"last", s.last}, {"last_would", s.last_would},
           {"sent_times", s.sent_times}, {"held_back", s.held_back}, {"held_kinds", s.held_kinds},
           {"held_priority", s.held_priority}, {"retry", s.retry}};
}

void prune(J &m, Ts now) {
  for(auto it = m.begin(); it != m.end();) {
    if(!it.value().is_number_integer() || now - it.value().get<Ts>() > 86400) it = m.erase(it);
    else ++it;
  }
}

bool quiet(const J &m, const std::string &key, Ts now) {
  return m.contains(key) && m[key].is_number_integer() && now - m[key].get<Ts>() < kAlertPushQuietMin * 60;
}

}  // namespace

bool alert_pushable(const J &rec) {
  if(!rec.is_object()) return false;
  if(rec.value("level", "") == "error") return true;
  std::string key = rec.value("key", ""), kind = kind_of(key);
  if(key == "job_fail_streak:alert_push") return false;   // the push job itself: its own push cannot tell it
  return kScorecardKinds.count(kind) > 0 || (rec.value("level", "") == "warn" && kStoppedKinds.count(kind) > 0);
}

int alert_push_priority(const J &rec) {
  return kind_of(rec.value("key", "")) == "red_day" || (rec.value("level", "") == "warn" && kStoppedKinds.count(kind_of(rec.value("key", "")))) ? 0 : 1;
}

std::string alert_push_text(const J &rec, const std::string &host) {
  std::string t = rec.value("time", "");
  std::string hm = t.size() >= 16 ? t.substr(11, 5) : "--:--";
  std::string s = "OSA " + host + ": " + label_of(kind_of(rec.value("key", ""))) + " " + hm + ": " + rec.value("text", "");
  s = one_line(s);
  if(s.size() > static_cast<size_t>(kAlertPushMaxChars)) s.resize(kAlertPushMaxChars);
  return s;
}

int ScriptAlertSender::push(const std::string &text, int priority) {
  if(program_.empty() || access(program_.c_str(), X_OK) != 0) return 2;
  return run_with_stdin({program_}, text, {"OSA_ALERT_PUSH_PRIORITY=" + std::to_string(priority), "OSA_PROD_DATA=" + prod_data_}, timeout_);
}

int run_alert_push(const AlertPushOptions &o, const NotifyConfig &nc, AlertSender &sender, std::ostream &out) {
  const std::string alerts = o.prod_data + "/var/alerts.jsonl";
  const std::string dir = o.prod_data + "/var/alert_push";
  const std::string statep = dir + "/state.json";
  const std::string logp = o.prod_data + "/logs/alert_push.log";
  const Ts now = o.now;
  const std::string host = o.host.empty() ? short_host() : o.host;
  std::error_code ec;
  fs::create_directories(dir, ec);
  int lfd = ::open((statep + ".lock").c_str(), O_CREAT | O_RDWR | O_CLOEXEC, 0644);
  if(lfd < 0 || ::flock(lfd, LOCK_EX | LOCK_NB) != 0) {
    if(lfd >= 0) ::close(lfd);
    out << "alert push: another run holds " << statep << ".lock\n";
    return 3;
  }
  struct Unlock {
    int fd;
    ~Unlock() { ::close(fd); }
  } unlock{lfd};

  std::ofstream log;
  if(!o.print_only) {
    fs::create_directories(fs::path(logp).parent_path(), ec);
    log.open(logp, std::ios::app);
  }
  auto note = [&](const std::string &what) {
    std::string line = cal::et_iso(now) + " " + what;
    if(o.print_only) out << line << "\n";
    else log << line << "\n";
  };

  const bool on = nc.configured && nc.error.empty() && nc.alerts_push;
  int rc = 0;
  if(!nc.error.empty()) {
    note("ERROR " + nc.error + " (nothing is pushed; would push only)");
    out << "alert push: " << nc.error << "\n";
    rc = 1;
  }
  const std::string off_why = !nc.error.empty() ? "etc/notify.json refused" : !nc.configured ? "no etc/notify.json" : "etc/notify.json alerts_push false";

  State st = load_state(statep);
  prune(st.last, now);
  prune(st.last_would, now);
  st.sent_times.erase(std::remove_if(st.sent_times.begin(), st.sent_times.end(), [&](Ts t) { return now - t >= 3600; }),
                      st.sent_times.end());
  int n_new = 0, n_pushed = 0, n_would = 0, n_quiet = 0, n_held = 0, n_old = 0, n_failed = 0, n_skip = 0, n_bad = 0;

  // one real push: 0 sent; the throttle and the held-back note are applied here
  auto send = [&](const std::string &key, std::string text, int prio, bool &throttled) -> int {
    throttled = false;
    if(static_cast<int>(st.sent_times.size()) >= kAlertPushMaxPerHour) {
      throttled = true;
      st.held_back++;
      st.held_priority = std::max(st.held_priority, prio);
      J label = label_of(kind_of(key));
      if(std::find(st.held_kinds.begin(), st.held_kinds.end(), label) == st.held_kinds.end()) st.held_kinds.push_back(label);
      n_held++;
      note("held back (" + std::to_string(kAlertPushMaxPerHour) + " pushes in the last hour) " + key + ": " + text);
      return 0;
    }
    if(st.held_back > 0) {
      std::string tail = " (+" + std::to_string(st.held_back) + " held back: var/alerts.jsonl)";
      if(text.size() + tail.size() > static_cast<size_t>(kAlertPushMaxChars)) text.resize(kAlertPushMaxChars - tail.size());
      text += tail;
    }
    int r = sender.push(text, prio);
    if(r == 0) {
      st.last[key] = now;
      st.sent_times.push_back(now);
      st.held_back = 0;
      st.held_kinds = J::array();
      st.held_priority = 0;
      n_pushed++;
      note("sent " + key + ": " + text);
    } else if(r == 2) {
      n_failed++;
      note("ERROR not sent " + key + ": the push is not configured (no key record alerts/pushover, or the sender is missing)");
    } else {
      n_failed++;
      note("ERROR not sent " + key + " (sender exit " + std::to_string(r) + ")");
    }
    return r;
  };

  // 1. the sends that failed before
  if(!o.print_only) {
    J keep = J::array();
    for(J &r : st.retry) {
      std::string key = r.value("key", "");
      if(!on) {
        note("dropped retry " + key + " (" + off_why + ")");
        continue;
      }
      if(now - r.value("t", static_cast<Ts>(0)) > kAlertPushMaxAgeMin * 60) {
        note("gave up " + key + " (older than " + std::to_string(kAlertPushMaxAgeMin) + " min)");
        continue;
      }
      if(now < r.value("next", static_cast<Ts>(0))) {   // A413: the next try's time has not come
        keep.push_back(r);
        continue;
      }
      if(static_cast<int>(st.sent_times.size()) >= kAlertPushMaxPerHour) {   // it waits, it is not held back
        keep.push_back(r);
        continue;
      }
      bool thr = false;
      int x = send(key, r.value("text", ""), r.value("priority", 1), thr);
      if(x == 0) continue;
      rc = 1;
      int tries = r.value("tries", 1) + 1;
      r["tries"] = tries;
      r["next"] = now + 60 * (static_cast<Ts>(1) << std::min(tries - 1, 5));   // 2, 4, 8, 16, 32 minutes
      if(x == 2 || tries >= kAlertPushTries) note("gave up " + key + " after " + std::to_string(tries) + " tries");
      else keep.push_back(r);
    }
    st.retry = keep;
  }

  // 2. the alerts written since the last run (complete lines only; a replaced or shorter file is read from the start)
  struct stat sb;
  if(::stat(alerts.c_str(), &sb) == 0) {
    unsigned long long ino = static_cast<unsigned long long>(sb.st_ino);
    long long size = static_cast<long long>(sb.st_size);
    if(!st.fresh && st.ino != 0 && (ino != st.ino || size < st.off)) {
      note("var/alerts.jsonl was replaced or cut: read from its start");
      st.off = 0;
    }
    if(st.fresh || st.ino == 0) st.off = 0;
    st.ino = ino;
    std::ifstream in(alerts, std::ios::binary);
    in.seekg(st.off);
    std::string buf((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    size_t pos = 0, nl;
    while((nl = buf.find('\n', pos)) != std::string::npos) {
      std::string line = buf.substr(pos, nl - pos);
      pos = nl + 1;
      if(line.find_first_not_of(" \t\r") == std::string::npos) continue;
      J rec = J::parse(line, nullptr, false);
      if(rec.is_discarded() || !rec.is_object()) {
        n_bad++;
        continue;
      }
      n_new++;
      if(!alert_pushable(rec)) {
        n_skip++;
        continue;
      }
      std::string key = rec.value("key", "");
      Ts t = 0;
      if(!cal::parse_time(rec.value("time", ""), t) || now - t > kAlertPushMaxAgeMin * 60) {
        n_old++;
        if(!st.fresh) note("too old to push " + key + " (" + rec.value("time", "?") + ")");
        continue;
      }
      std::string text = alert_push_text(rec, host);
      int prio = alert_push_priority(rec);
      if(!on) {
        if(quiet(st.last_would, key, now)) {
          n_quiet++;
          note("quiet (would push, " + std::to_string(kAlertPushQuietMin) + " min) " + key);
          continue;
        }
        st.last_would[key] = now;
        n_would++;
        note("would push (" + off_why + ") " + key + ": " + text);
        continue;
      }
      if(quiet(st.last, key, now)) {
        n_quiet++;
        note("quiet (pushed in the last " + std::to_string(kAlertPushQuietMin) + " min) " + key);
        continue;
      }
      if(o.print_only) {
        n_would++;
        note("would push " + key + ": " + text);
        continue;
      }
      bool thr = false;
      int x = send(key, text, prio, thr);
      if(thr || x == 0) continue;
      rc = 1;
      if(x != 2) st.retry.push_back(J{{"key", key}, {"text", text}, {"priority", prio}, {"tries", 1}, {"t", t}});
    }
    st.off += static_cast<long long>(pos);
    if(st.fresh && n_old) note("first run: " + std::to_string(n_old) + " alerts older than " + std::to_string(kAlertPushMaxAgeMin) + " min not pushed");
  }
  st.fresh = false;

  // 3. A413: alerts held back by the hourly limit, and no push since to say so: one summary as soon as there is room
  if(!o.print_only && on && st.held_back > 0 && static_cast<int>(st.sent_times.size()) < kAlertPushMaxPerHour) {
    std::string what;
    for(const J &k : st.held_kinds)
      if(k.is_string()) what += (what.empty() ? "" : ", ") + k.get<std::string>();
    std::string text = "OSA " + host + ": " + std::to_string(st.held_back) + " alerts held back in the last hours" + (what.empty() ? "" : ": " + what) +
                       " (var/alerts.jsonl)";
    if(text.size() > static_cast<size_t>(kAlertPushMaxChars)) text.resize(kAlertPushMaxChars);
    int held = st.held_back;
    st.held_back = 0;   // the text says it: no "(+N held back)" tail
    bool thr = false;
    if(send("held_back", text, st.held_priority, thr) != 0) {   // not sent: the count stays for the next run
      rc = 1;
      st.held_back = held;
    }
  }

  if(!o.print_only) {
    std::string why;
    if(!atomic_write(statep, state_json(st).dump() + "\n", &why)) {
      out << "alert push: state not written: " << why << "\n";
      rc = 1;
    }
  }
  out << "alert push (" << (on ? "on" : "off: " + off_why) << "): " << n_new << " new, " << n_pushed << " pushed, " << n_would
      << " would push, " << n_quiet << " quiet, " << n_held << " held back, " << n_old << " too old, " << n_failed << " not sent, "
      << n_skip << " not for the phone" << (n_bad ? ", " + std::to_string(n_bad) + " bad lines" : std::string()) << "\n";
  return rc;
}

}  // namespace osa
