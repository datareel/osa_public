// SPDX-License-Identifier: GPL-3.0-or-later
#include "broker_switches.h"

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <filesystem>

#include "audit.h"
#include "calendar.h"

namespace fs = std::filesystem;

namespace osa {

std::string brokers_dir(const std::string &root) { return (fs::path(root) / "brokers").string(); }
static std::string halt_path(const std::string &root) { return (fs::path(brokers_dir(root)) / "HALT").string(); }
std::string broker_log_path(const std::string &root) { return (fs::path(brokers_dir(root)) / "broker_log.jsonl").string(); }

bool halt_on(const std::string &root, std::string *why) {
  if(root.empty()) {
    if(why) *why = "no data folder";
    return true;
  }
  std::error_code ec;
  fs::file_status st = fs::status(brokers_dir(root), ec);
  if(ec && ec != std::errc::no_such_file_or_directory) {
    if(why) *why = "can't read " + brokers_dir(root);
    return true;
  }
  if(fs::exists(st) && !fs::is_directory(st)) {
    if(why) *why = brokers_dir(root) + " is not a folder";
    return true;
  }
  ec.clear();
  bool there = fs::exists(halt_path(root), ec);
  if(ec) {
    if(why) *why = "can't read " + halt_path(root);
    return true;
  }
  if(there && why) {
    J j;
    read_json(halt_path(root), j);
    std::string reason = j.is_object() ? j.value("reason", std::string()) : std::string();
    *why = "HALT since " + (j.is_object() ? j.value("time", std::string("?")) : std::string("?")) + (reason.empty() ? "" : ": " + reason);
  }
  return there;
}

Ts halt_since(const std::string &root) {
  if(root.empty()) return 0;
  struct stat st;
  if(::stat(halt_path(root).c_str(), &st) != 0) return 0;
  J j;
  if(read_json(halt_path(root), j) && j.is_object() && j.contains("ts") && j["ts"].is_number_integer()) return j["ts"].get<Ts>();
  return static_cast<Ts>(st.st_mtime);
}

bool set_halt(const std::string &root, const std::string &reason, Ts now, std::string &error) {
  if(!atomic_write(halt_path(root), J{{"time", cal::et_iso(now)}, {"ts", now}, {"reason", reason}}.dump() + "\n", &error)) return false;
  ::chmod(halt_path(root).c_str(), 0600);
  append_broker_log(root, J{{"time", cal::et_iso(now)}, {"ts", now}, {"event", "halt"}, {"reason", reason}});
  audit::halt(reason, now);
  return true;
}

bool clear_halt(const std::string &root, const std::string &confirm, Ts now, std::string &error) {
  if(confirm != "RESUME") {
    error = "resume needs --confirm RESUME";
    return false;
  }
  std::error_code ec;
  fs::remove(halt_path(root), ec);
  if(ec) {
    error = "can't remove " + halt_path(root) + ": " + ec.message();
    return false;
  }
  append_broker_log(root, J{{"time", cal::et_iso(now)}, {"ts", now}, {"event", "resume"}});
  audit::resume(now);
  return true;
}

bool append_broker_log(const std::string &root, const J &line) {
  if(root.empty()) return false;
  std::string p = broker_log_path(root);
  bool fresh = !fs::exists(p);
  if(!append_jsonl(p, line)) return false;
  if(fresh) ::chmod(p.c_str(), 0600);
  return true;
}

SendCounts count_sends(const std::string &root, const std::string &account, Ts now, const std::string &day) {
  SendCounts c;
  for(const J &r : read_jsonl(broker_log_path(root))) {
    if(r.value("event", "") != "attempt" || r.value("account", "") != account) continue;
    Ts t = r.value("ts", Ts(0));
    if(t > now - 60 && t <= now) c.minute++;
    if(r.value("opening", false) && r.value("day", "") == day) c.day_open++;
  }
  return c;
}

std::vector<V1Kill> old_kills(const std::string &osa_data, const std::string &mode, Ts now) {
  std::vector<V1Kill> out;
  if(osa_data.empty()) return out;
  const std::string trading = osa_data + "/trading", old_mode = mode == "live" ? "live" : "paper";
  std::vector<std::string> paths = {trading + "/KILL", trading + "/KILL_" + old_mode};
  std::error_code ec;
  std::vector<std::string> apis;
  for(const auto &e : fs::directory_iterator(trading, ec))
    if(e.is_directory(ec)) apis.push_back(e.path().string() + "/KILL_" + old_mode);
  std::sort(apis.begin(), apis.end());
  paths.insert(paths.end(), apis.begin(), apis.end());
  for(const std::string &p : paths) {
    struct stat st;
    if(::stat(p.c_str(), &st) != 0) continue;
    V1Kill k;
    k.path = p;
    k.since = static_cast<Ts>(st.st_mtime);
    J j;
    if(read_json(p, j) && j.is_object()) {   // the old OSA: {reason, category, time, auto_reset_at}
      if(j.contains("reason") && j["reason"].is_string()) k.reason = j["reason"].get<std::string>();
      Ts t = 0;
      if(j.contains("time") && j["time"].is_string() && cal::parse_time(j["time"].get<std::string>(), t)) k.since = t;
      if(j.contains("auto_reset_at") && j["auto_reset_at"].is_string() && cal::parse_time(j["auto_reset_at"].get<std::string>(), t) &&
         t <= now)
        continue;   // the old OSA clears this trip at that time
    } else {
      k.reason = "(not readable as the old OSA's JSON: obeyed)";
    }
    out.push_back(k);
  }
  return out;
}

}  // namespace osa
