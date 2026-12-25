// SPDX-License-Identifier: GPL-3.0-or-later
#include "core_host.h"
#include "live_limits.h"
#include "audit.h"

#include <signal.h>
#include <sys/stat.h>

#include <ctime>
#include <filesystem>
#include <set>

#include "calendar.h"

namespace fs = std::filesystem;

namespace osa {

std::atomic<bool> &CoreHost::rescan_requested() {
  static std::atomic<bool> flag{false};
  return flag;
}

static void on_hup(int) { CoreHost::rescan_requested() = true; }

void CoreHost::install_sighup() {
  struct sigaction sa {};
  sa.sa_handler = on_hup;
  sigemptyset(&sa.sa_mask);
  sigaction(SIGHUP, &sa, nullptr);
}

std::uint64_t content_hash(const std::string &text) {
  std::uint64_t h = 1469598103934665603ULL;
  for(unsigned char c : text) {
    h ^= c;
    h *= 1099511628211ULL;
  }
  return h;
}

static void flatten(const J &j, const std::string &prefix, std::map<std::string, J> &out) {
  if(j.is_object() && !j.empty()) {
    for(auto it = j.begin(); it != j.end(); ++it) flatten(it.value(), prefix.empty() ? it.key() : prefix + "." + it.key(), out);
  } else {
    out[prefix] = j;
  }
}

J config_diff(const J &old_file, const J &new_file) {
  std::map<std::string, J> a, b;
  if(old_file.is_object()) flatten(old_file, "", a);
  if(new_file.is_object()) flatten(new_file, "", b);
  std::set<std::string> keys;
  for(auto &kv : a) keys.insert(kv.first);
  for(auto &kv : b) keys.insert(kv.first);
  J out = J::array();
  for(const std::string &k : keys) {
    J o = a.count(k) ? a[k] : J(nullptr), n = b.count(k) ? b[k] : J(nullptr);
    if(o != n) out.push_back(J{{"key", k}, {"old", o}, {"new", n}});
  }
  return out;
}

std::string CoreHost::production() const {
  J j;
  if(!read_json((fs::path(root_) / "cores" / "registry.json").string(), j) || !j.is_object()) return "";
  return j.contains("production") && j["production"].is_string() ? j["production"].get<std::string>() : "";
}

const CoreState *CoreHost::core(const std::string &name) const {
  auto it = cores_.find(name);
  return it == cores_.end() ? nullptr : &it->second;
}

std::vector<std::string> CoreHost::running() const {
  std::vector<std::string> out;
  for(const auto &kv : cores_)
    if(kv.second.good && kv.second.cfg.enabled) out.push_back(kv.first);
  return out;
}

bool CoreHost::owned(const std::string &name) const {
  if(!owner_) return true;
  auto it = cores_.find(name);
  return it != cores_.end() && owner_(name, it->second);
}

void CoreHost::log(const std::string &name, const Change &c, Ts now, const std::string &cycle) {
  if(!owned(name)) return;   // A210: the other group's manager logs it
  audit::config_change(name, c.action, c.detail, c.changes, now);   // config_applied / config_refused (docs/audit.md)
  if(!write_) return;
  fs::path var = fs::path(root_) / "cores" / name / "var";
  std::error_code ec;
  fs::create_directories(var, ec);
  J rec{{"type", "config"}, {"time", cal::et_iso(now)}, {"cycle", cycle}, {"action", c.action}, {"detail", c.detail},
        {"changes", c.changes}};
  append_jsonl((var / "config_journal.jsonl").string(), rec);
}

void CoreHost::status(const std::string &name, Ts now) {
  if(!write_ || !owned(name)) return;
  const CoreState &st = cores_[name];
  fs::path var = fs::path(root_) / "cores" / name / "var";
  std::error_code ec;
  fs::create_directories(var, ec);
  char hex[24];
  snprintf(hex, sizeof hex, "%016llx", static_cast<unsigned long long>(st.good_hash));
  J s{{"core", name},
      {"checked_at", cal::et_iso(now)},
      {"config_ok", st.refused.empty()},
      {"config_error", st.refused},
      {"running", st.good && st.cfg.enabled},
      {"enabled", st.good && st.cfg.enabled},
      {"hash", st.good ? std::string(hex) : std::string()},
      {"applied_at", st.applied_at},
      {"mtime_ns", st.mtime_ns}};
  atomic_write((var / "status.json").string(), s.dump(2) + "\n");
}

std::vector<CoreHost::Change> CoreHost::begin_cycle(Ts now, const std::string &cycle) {
  rescan_requested() = false;
  std::vector<Change> ch;
  std::set<std::string> seen;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(fs::path(root_) / "cores", ec)) {
    if(!e.is_directory()) continue;
    std::string name = e.path().filename().string();
    std::string file = (e.path() / "core.json").string();
    std::string text;
    if(!read_text(file, text)) continue;
    seen.insert(name);
    CoreState &st = cores_[name];
    struct stat sb {};
    if(::stat(file.c_str(), &sb) == 0) st.mtime_ns = static_cast<long long>(sb.st_mtim.tv_sec) * 1000000000LL + sb.st_mtim.tv_nsec;
    std::uint64_t h = content_hash(text);
    if(h == st.seen_hash && (st.good || !st.refused.empty())) continue;   // the same file as last cycle
    st.seen_hash = h;
    J j = J::parse(text, nullptr, false);
    CoreConfig cfg;
    std::vector<std::string> errs;
    bool ok = !j.is_discarded() && load_core_config(j, cfg, errs);
    if(j.is_discarded()) errs = {"core.json is not valid JSON"};
    if(ok && cfg.name != name) {
      ok = false;
      errs = {"name \"" + cfg.name + "\" is not the folder name \"" + name + "\""};
    }
    // PROD (run_mode paper / live): refused without a complete etc/live_limits.json; runs under its ceilings
    // (the stricter of the core's value and the owner's). cpp/src/live/live_limits.h, docs/live_path.md.
    if(ok && cfg.run_mode != RunMode::Virtual) {
      ProdDecision d = prod_gate(cfg, root_);
      if(d.refuse) {
        ok = false;
        errs = {d.reason};
      } else {
        cfg.trade = d.limits.trade;
      }
    }
    if(!ok) {
      std::string why;
      for(const auto &w : errs) why += (why.empty() ? "" : "; ") + w;
      st.refused = why;
      Change c{name, "refused", why + (st.good ? " (keeps its last good config)" : " (not started)")};
      log(name, c, now, cycle);
      status(name, now);
      ch.push_back(c);
      continue;
    }
    if(st.good && h == st.good_hash) {   // back to the file in use after a refused edit
      st.refused.clear();
      status(name, now);
      continue;
    }
    bool was_running = st.good && st.cfg.enabled;
    Change c{name, "", "", config_diff(st.good ? st.json : J::object(), j)};
    if(cfg.enabled && !was_running) c.action = "started";
    else if(!cfg.enabled && was_running) c.action = "stopped", c.detail = "disabled";
    else if(!cfg.enabled) c.action = "disabled";
    else c.action = "updated", c.detail = "applied on this cycle";
    st.cfg = cfg;
    st.json = j;
    st.good = true;
    st.good_hash = h;
    st.refused.clear();
    st.applied_at = cal::et_iso(now);
    log(name, c, now, cycle);
    status(name, now);
    ch.push_back(c);
  }
  for(auto it = cores_.begin(); it != cores_.end();) {
    if(!seen.count(it->first)) {
      if(it->second.good && it->second.cfg.enabled) ch.push_back({it->first, "stopped", "removed"});
      it = cores_.erase(it);
    } else ++it;
  }
  return ch;
}

}  // namespace osa
