// SPDX-License-Identifier: GPL-3.0-or-later
// ready.cpp: `osa ready` (ready.h, docs/readiness.md). No market-data or broker call, no key value read or printed,
// no key file opened (stat only), no ssh. the AI tool runs once (auth status: no model call, no cost). Check 14 (the live
// site pages, ready_site.cpp) is the one network read: the owner's own website, only when asked for.
#include "provider_chain.h"
#include "ready.h"

#include "audit_anchor.h"

#include <fcntl.h>
#include <signal.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <regex>
#include <sstream>
#include <thread>

#include "alerts.h"
#include "api_registry.h"
#include "calendar.h"
#include "core_host.h"
#include "daily_report.h"
#include "feeds_registry.h"
#include "health.h"
#include "live_limits.h"
#include "market_source.h"
#include "ready_guard.h"
#include "record_db.h"
#include "regime_guard.h"
#include "scheduler.h"
#include "site_export.h"
#include "trade_memory.h"

extern char **environ;

namespace fs = std::filesystem;

namespace osa {

// ---------------------------------------------------------------- config

static bool hhmm_or(const J &j, const char *k, int &out, std::vector<std::string> &errs) {
  if(!j.contains(k)) return true;
  int m = j[k].is_string() ? cal::parse_hhmm(j[k].get<std::string>()) : -1;
  if(m < 0) return errs.push_back(std::string(k) + ": \"HH:MM\""), false;
  out = m;
  return true;
}

template <class T>
static bool num_in(const J &j, const char *k, T &out, double lo, double hi, std::vector<std::string> &errs) {
  if(!j.contains(k)) return true;
  if(!j[k].is_number()) return errs.push_back(std::string(k) + ": a number"), false;
  double v = j[k].get<double>();
  if(v < lo || v > hi) return errs.push_back(std::string(k) + ": out of range"), false;
  out = static_cast<T>(v);
  return true;
}

static bool only_keys(const J &j, const std::set<std::string> &keys, const std::string &where, std::vector<std::string> &errs) {
  if(!j.is_object()) return errs.push_back(where + ": not an object"), false;
  bool ok = true;
  for(auto it = j.begin(); it != j.end(); ++it)
    if(!keys.count(it.key())) {
      errs.push_back(where + ": unknown key \"" + it.key() + "\"");
      ok = false;
    }
  return ok;
}

static std::vector<std::string> str_list(const J &j, const char *k, const std::string &where, std::vector<std::string> &errs) {
  std::vector<std::string> v;
  if(!j.contains(k)) return v;
  if(!j[k].is_array()) {
    errs.push_back(where + "." + k + ": a list of strings");
    return v;
  }
  for(const J &x : j[k]) {
    if(!x.is_string()) {
      errs.push_back(where + "." + k + ": a list of strings");
      return {};
    }
    v.push_back(x.get<std::string>());
  }
  return v;
}

static const std::regex kKeyName("^[A-Z][A-Z0-9_]{1,63}$");
static const std::regex kName("^[a-z0-9_]{1,40}$");

bool load_ready_config(const J &j, ReadyConfig &out, std::vector<std::string> &errs) {
  size_t before = errs.size();
  ReadyConfig c;
  if(!only_keys(j, {"schema", "description", "live_probes", "broker_probes", "disk_fail_gb", "disk_warn_gb", "bars_max_age_min",
                    "news_max_age_min", "ooa_max_age_min", "ooa_from", "ooa_to", "ai_timeout_sec", "site_max_age_min", "site_from", "site_to", "feed_probe_after", "feed_probe_due", "fetcher_job_prefixes",
                    "auth_patterns", "fallback_patterns", "services", "providers", "ssh_keys", "site_pages", "first_broker"},
                "ready.json", errs))
    return false;
  if(j.value("schema", "") != "ready_config/1") errs.push_back("ready.json: schema must be \"ready_config/1\"");
  for(const char *k : {"live_probes", "broker_probes"})
    if(j.contains(k) && !j[k].is_boolean()) errs.push_back(std::string(k) + ": true or false");
  c.live_probes = j.value("live_probes", false) == true;
  c.broker_probes = j.value("broker_probes", false) == true;
  if(j.contains("first_broker")) {
    if(!j["first_broker"].is_string() || !brokerapi::api_info(j["first_broker"].get<std::string>()))
      errs.push_back("first_broker: a broker adapter name (alpaca, webull, schwab, tradestation)");   // no-feeds-ok: broker names, no host
    else c.first_broker = j["first_broker"].get<std::string>();
  }
  num_in(j, "disk_fail_gb", c.disk_fail_gb, 0, 100000, errs);
  num_in(j, "disk_warn_gb", c.disk_warn_gb, 0, 100000, errs);
  num_in(j, "bars_max_age_min", c.bars_max_age_min, 1, 1440, errs);
  num_in(j, "news_max_age_min", c.news_max_age_min, 1, 1440, errs);
  num_in(j, "ooa_max_age_min", c.ooa_max_age_min, 1, 1440, errs);
  num_in(j, "ai_timeout_sec", c.ai_timeout_sec, 5, 600, errs);
  num_in(j, "site_max_age_min", c.site_max_age_min, 1, 1440, errs);
  hhmm_or(j, "site_from", c.site_from, errs);
  hhmm_or(j, "site_to", c.site_to, errs);
  hhmm_or(j, "ooa_from", c.ooa_from, errs);
  hhmm_or(j, "ooa_to", c.ooa_to, errs);
  hhmm_or(j, "feed_probe_after", c.feed_probe_after, errs);
  hhmm_or(j, "feed_probe_due", c.feed_probe_due, errs);
  if(c.feed_probe_due < c.feed_probe_after) errs.push_back("feed_probe_due is before feed_probe_after");
  if(c.disk_warn_gb < c.disk_fail_gb) errs.push_back("disk_warn_gb is under disk_fail_gb");
  if(j.contains("fetcher_job_prefixes")) c.fetcher_job_prefixes = str_list(j, "fetcher_job_prefixes", "ready.json", errs);
  for(const char *k : {"auth_patterns", "fallback_patterns"}) {
    if(!j.contains(k)) continue;
    if(!j[k].is_string()) {
      errs.push_back(std::string(k) + ": a string");
      continue;
    }
    try {
      std::regex test(j[k].get<std::string>(), std::regex::icase);
    } catch(const std::exception &) {
      errs.push_back(std::string(k) + ": not a valid pattern");
      continue;
    }
    (std::string(k) == "auth_patterns" ? c.auth_patterns : c.fallback_patterns) = j[k].get<std::string>();
  }
  if(j.contains("services")) {
    if(!j["services"].is_object()) errs.push_back("services: an object");
    else
      for(auto it = j["services"].begin(); it != j["services"].end(); ++it) {
        std::string w = "services." + it.key();
        if(!std::regex_match(it.key(), kName)) errs.push_back(w + ": a name of a-z 0-9 _");
        if(!only_keys(it.value(), {"interval_sec", "from", "to", "nightly_at", "grace_min", "alert_only", "description"}, w, errs)) continue;
        ServiceHours h;
        num_in(it.value(), "interval_sec", h.interval_sec, 5, 86400, errs);
        hhmm_or(it.value(), "from", h.from, errs);
        hhmm_or(it.value(), "to", h.to, errs);
        hhmm_or(it.value(), "nightly_at", h.nightly_at, errs);
        num_in(it.value(), "grace_min", h.grace_min, 0, 720, errs);
        if(it.value().contains("alert_only")) {
          if(!it.value()["alert_only"].is_boolean()) errs.push_back(w + ".alert_only: true or false");
          else h.alert_only = it.value()["alert_only"].get<bool>();
        }
        c.services[it.key()] = h;
      }
  }
  std::set<std::string> names;
  if(j.contains("providers")) {
    if(!j["providers"].is_array()) errs.push_back("providers: a list");
    else
      for(const J &p : j["providers"]) {
        std::string w = "providers[" + (p.is_object() ? p.value("name", std::string("?")) : std::string("?")) + "]";
        if(!only_keys(p, {"name", "title", "group", "broker", "mode", "paid", "keys", "job", "logs", "status_file", "log_tag", "backup", "quota_tight", "probe",
                          "note", "feed"},
                      w, errs))
          continue;
        Provider x;
        x.name = p.value("name", "");
        if(!std::regex_match(x.name, kName) || !names.insert(x.name).second) errs.push_back(w + ": a unique name of a-z 0-9 _");
        x.title = p.value("title", x.name);
        x.group = p.value("group", "news");
        if(x.group != "news" && x.group != "data" && x.group != "alerts" && x.group != "ai" && x.group != "broker")
          errs.push_back(w + ": group news|data|alerts|ai|broker");
        x.broker = p.value("broker", "");
        x.mode = p.value("mode", "");
        if(x.group != "broker" && (p.contains("broker") || p.contains("mode"))) errs.push_back(w + ": broker / mode only in group broker");
        if(p.contains("paid") && !p["paid"].is_boolean()) errs.push_back(w + ".paid: true or false");
        x.paid = p.value("paid", false) == true;
        x.quota_tight = p.value("quota_tight", false) == true;
        x.job = p.value("job", "");
        x.status_file = p.value("status_file", "");
        x.log_tag = p.value("log_tag", "");
        x.note = p.value("note", "");
        if(p.contains("feed")) {   // its entry in etc/feeds.json
          static const std::regex feed_re("^(market|news|broker)/[a-z][a-z0-9_]{0,31}$");
          if(!p["feed"].is_string() || !std::regex_match(p["feed"].get<std::string>(), feed_re))
            errs.push_back(w + ".feed: market|news|broker/<provider> (etc/feeds.json)");
          else x.feed = p["feed"].get<std::string>();
        }
        x.logs = str_list(p, "logs", w, errs);
        x.backup = str_list(p, "backup", w, errs);
        x.probe = str_list(p, "probe", w, errs);
        for(const std::string &f : x.logs)
          if(f.empty() || f[0] == '/' || f.find("..") != std::string::npos) errs.push_back(w + ".logs: relative to the data root, no ..");
        if(!x.status_file.empty() && (x.status_file[0] == '/' || x.status_file.find("..") != std::string::npos))
          errs.push_back(w + ".status_file: relative to the data root, no ..");
        if(p.contains("keys")) {
          if(!p["keys"].is_array()) errs.push_back(w + ".keys: a list");
          else
            for(const J &k : p["keys"]) {
              if(!only_keys(k, {"name", "from", "record", "process"}, w + ".keys", errs)) continue;
              ProviderKey pk;
              pk.name = k.value("name", "");
              pk.from = k.value("from", "key_store");
              pk.record = k.value("record", "");
              pk.process = k.value("process", "manager");
              if(!std::regex_match(pk.name, kKeyName)) errs.push_back(w + ".keys: a NAME of A-Z 0-9 _");
              if(pk.from != "key_store" && pk.from != "env") errs.push_back(w + ".keys." + pk.name + ": from key_store|env");
              if(pk.process != "manager" && pk.process != "self") errs.push_back(w + ".keys." + pk.name + ": process manager|self");
              x.keys.push_back(pk);
            }
        }
        if(x.group == "broker") {   // the broker key rows: names as the adapters look them up, from the manager's environment
          const brokerapi::ApiInfo *a = brokerapi::api_info(x.broker);
          brokerapi::Mode m = brokerapi::Mode::Paper;
          if(!a) errs.push_back(w + ".broker: no broker adapter \"" + x.broker + "\"");
          else if(!brokerapi::parse_mode(x.mode, m)) errs.push_back(w + ".mode: paper or live");
          else if(m == brokerapi::Mode::Paper && !a->paper) errs.push_back(w + ": " + x.broker + " has no paper account");
          else {
            std::set<std::string> want, have;
            for(const auto &k : brokerapi::keys_for(x.broker, m)) want.insert(k.name);
            for(const ProviderKey &k : x.keys) {
              have.insert(k.name);
              if(k.from != "env" || k.process != "manager") errs.push_back(w + ".keys." + k.name + ": from env, process manager (the PROD core's process)");
            }
            if(want != have) errs.push_back(w + ".keys: must be the names the " + x.broker + " adapter looks up at " + x.mode + " (brokerapi keys_for)");
          }
          if(!x.job.empty() || !x.probe.empty() || !x.logs.empty() || !x.backup.empty() || x.paid)
            errs.push_back(w + ": a broker row has no job, probe, logs, backup or paid (no network: the probe stays off)");
        }
        c.providers.push_back(x);
      }
  }
  for(const Provider &p : c.providers)
    for(const std::string &b : p.backup)
      if(!names.count(b)) errs.push_back("providers[" + p.name + "].backup: no provider \"" + b + "\"");
  if(j.contains("ssh_keys")) {
    if(!j["ssh_keys"].is_array()) errs.push_back("ssh_keys: a list");
    else
      for(const J &k : j["ssh_keys"]) {
        if(!only_keys(k, {"name", "path", "used_by", "description"}, "ssh_keys", errs)) continue;
        SshKey s{k.value("name", ""), k.value("path", ""), k.value("used_by", "")};
        if(s.used_by != "site_upload" && s.used_by != "backup_node") errs.push_back("ssh_keys." + s.name + ": used_by site_upload|backup_node");
        c.ssh_keys.push_back(s);
      }
  }
  if(j.contains("site_pages")) load_site_pages(j["site_pages"], c.site_pages, errs);
  if(errs.size() != before) return false;
  out = c;
  return true;
}

std::string ready_config_path(const std::string &prod_data, const std::string &repo) {
  std::string own = (fs::path(prod_data) / "etc" / "ready.json").string();
  if(fs::exists(own)) return own;
  return (fs::path(repo) / "etc" / "ready.json").string();
}

bool valid_ready_scope(const std::string &scope) {
  return scope == "system" || scope == "prod" || scope == "site" || (scope.rfind("dev:", 0) == 0 && scope.size() > 4);
}

J ReadyRow::to_json() const {
  J j{{"check", check}, {"id", id}, {"name", name}, {"status", status}, {"reason", reason}, {"scope", scope}, {"blocks", blocks()}};
  if(!facts.is_null()) j["facts"] = facts;
  return j;
}

// ---------------------------------------------------------------- small helpers

static std::string feeds_owner_path(const std::string &prod_data) { return (fs::path(prod_data) / "etc" / "feeds_owner.json").string(); }

std::string read_feeds_owner(const std::string &prod_data, std::string *why) {
  // one reader for the flag: the provider chain's (cpp/src/data/provider_chain.h)
  osa::data::FeedsOwner o = osa::data::read_feeds_owner(prod_data);
  if(why && !o.error.empty()) *why = "etc/feeds_owner.json: " + o.error + ": read as old_osa";
  return o.owner;
}

static long long mtime_of(const std::string &p) {
  struct stat st;
  if(::stat(p.c_str(), &st) != 0) return -1;
  return static_cast<long long>(st.st_mtime);
}

static std::string age_text(long long sec) {
  if(sec < 0) return "?";
  if(sec < 120) return std::to_string(sec) + " s";
  if(sec < 7200) return std::to_string(sec / 60) + " min";
  if(sec < 172800) return std::to_string(sec / 3600) + " h";
  return std::to_string(sec / 86400) + " days";
}

static std::string expand_home(const std::string &p) {
  const char *h = std::getenv("HOME");
  if(p.rfind("$HOME/", 0) == 0 && h) return std::string(h) + p.substr(5);
  return p;
}

// A228: the part of a shared JSON log line that one source wrote. A tag of the form "source":"<name>" names the
// source; the part is the text values of every object (at any depth) whose "source" is the name, and every string of
// an array that starts with "<name>:" (the news chain's "tried" list). false: not such a tag or not a JSON object line (the whole
// line counts, as before).
namespace {
void string_values(const J &j, std::string &out) {   // the texts only: a count such as "items":401 is not an HTTP 401
  if(j.is_string()) out += j.get_ref<const std::string &>() + "\n";
  else if(j.is_object() || j.is_array())
    for(const J &v : j) string_values(v, out);
}
void source_parts(const J &j, const std::string &name, std::string &out) {
  if(j.is_object()) {
    auto it = j.find("source");
    if(it != j.end() && it->is_string() && it->get<std::string>() == name) {
      string_values(j, out);
      return;
    }
    for(const J &v : j) source_parts(v, name, out);
  } else if(j.is_array()) {
    for(const J &v : j) {
      if(v.is_string()) {
        const std::string &t = v.get_ref<const std::string &>();
        if(t.size() > name.size() && t.compare(0, name.size(), name) == 0 && t[name.size()] == ':') out += t + "\n";
      } else source_parts(v, name, out);
    }
  }
}
}  // namespace

bool source_part_of_line(const std::string &line, const std::string &tag, std::string &part) {
  static const std::regex tag_rx("^\"source\":\"([^\"]+)\"$");
  std::smatch m;
  if(!std::regex_match(tag, m, tag_rx)) return false;
  size_t a = line.find_first_not_of(" \t");
  if(a == std::string::npos || line[a] != '{') return false;
  J j;
  try {
    j = J::parse(line);
  } catch(...) {
    return false;
  }
  if(!j.is_object()) return false;
  part.clear();
  source_parts(j, m[1].str(), part);
  return true;
}

int scan_lines(const std::vector<std::string> &files, const std::string &day, const std::string &re, std::string *example,
               const std::string &tag) {
  int n = 0;
  std::regex rx;
  try {
    rx = std::regex(re, std::regex::icase);
  } catch(const std::exception &) {
    return 0;
  }
  for(const std::string &f : files) {
    std::ifstream in(f);
    if(!in) continue;
    bool dated = fs::path(f).filename().string().find(day) != std::string::npos;
    std::string line;
    while(std::getline(in, line)) {
      if(!dated && line.find(day) == std::string::npos) continue;
      std::string part;
      bool split = !tag.empty() && source_part_of_line(line, tag, part);
      if(split) {
        if(part.empty()) continue;   // nothing of this source on the line
      } else if(!tag.empty() && line.find(tag) == std::string::npos) continue;
      const std::string &seen = split ? part : line;
      if(!std::regex_search(seen, rx)) continue;
      n++;
      if(example && example->empty()) *example = seen.substr(0, 120);
    }
  }
  return n;
}

std::set<std::string> env_names_from_block(const std::string &block) {
  std::set<std::string> out;
  size_t i = 0;
  while(i < block.size()) {
    size_t e = block.find('\0', i);
    if(e == std::string::npos) e = block.size();
    size_t eq = block.find('=', i);
    if(eq != std::string::npos && eq < e && eq + 1 < e) out.insert(block.substr(i, eq - i));
    i = e + 1;
  }
  return out;
}

// the manager's pid when its lock is held (no file is created: a missing lock file = not running)
// (A210: name "manager_ai": the ai group's manager, var/manager_ai.lock and var/manager_ai.pid)
static bool manager_running(const std::string &prod_data, long &pid, const std::string &name = "manager") {
  pid = 0;
  std::string lp = (fs::path(prod_data) / "var" / (name + ".lock")).string();
  int fd = ::open(lp.c_str(), O_RDONLY | O_CLOEXEC);
  if(fd < 0) return false;
  bool held = ::flock(fd, LOCK_SH | LOCK_NB) != 0;
  if(!held) ::flock(fd, LOCK_UN);
  ::close(fd);
  std::string t;
  if(read_text((fs::path(prod_data) / "var" / (name + ".pid")).string(), t)) pid = std::atol(t.c_str());
  return held;
}

struct ProcEnv {
  std::set<std::string> names;
  std::string where;   // "the manager's environment (pid N)" | "this process's environment (...)"
};

static ProcEnv self_env(const std::string &why) {
  ProcEnv e;
  std::string block;
  for(char **p = environ; p && *p; p++) {
    block += *p;
    block.push_back('\0');
  }
  e.names = env_names_from_block(block);
  std::fill(block.begin(), block.end(), '\0');
  e.where = "this process's environment" + (why.empty() ? "" : " (" + why + ")");
  return e;
}

static ProcEnv manager_env(const ReadyOptions &o) {
  long pid = 0;
  if(!manager_running(o.prod_data, pid) || pid <= 1) return self_env("the manager is not running");
  std::string block;
  {
    std::ifstream in(fs::path(o.proc_root) / std::to_string(pid) / "environ", std::ios::binary);
    if(!in) return self_env("the manager's environment is not readable");
    std::ostringstream ss;
    ss << in.rdbuf();
    block = ss.str();
  }
  ProcEnv e;
  e.names = env_names_from_block(block);
  std::fill(block.begin(), block.end(), '\0');
  e.where = "the manager's environment (pid " + std::to_string(pid) + ")";
  return e;
}

static bool run_probe(const std::vector<std::string> &argv, const std::string &cwd, int timeout_sec, int &code) {
  code = -1;
  if(argv.empty()) return false;
  pid_t pid = ::fork();
  if(pid < 0) return false;
  if(pid == 0) {
    ::setpgid(0, 0);
    if(!cwd.empty() && ::chdir(cwd.c_str()) != 0) ::_exit(127);
    int nul = ::open("/dev/null", O_RDWR);
    if(nul >= 0) {
      ::dup2(nul, 0);
      ::dup2(nul, 1);
      ::dup2(nul, 2);
    }
    std::vector<char *> a;
    std::vector<std::string> copy = argv;
    for(std::string &s : copy) a.push_back(s.data());
    a.push_back(nullptr);
    ::execvp(a[0], a.data());
    ::_exit(127);
  }
  int status = 0;
  auto until = std::chrono::steady_clock::now() + std::chrono::seconds(timeout_sec);
  while(::waitpid(pid, &status, WNOHANG) != pid) {
    if(std::chrono::steady_clock::now() > until) {
      ::kill(-pid, SIGKILL);
      ::waitpid(pid, &status, 0);
      return false;
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
  }
  code = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + (WIFSIGNALED(status) ? WTERMSIG(status) : 0);
  return true;
}

AiLogin ai_login(const std::string &bin, int timeout_sec) {
  AiLogin r;
  int pfd[2];
  if(::pipe(pfd) != 0) {
    r.reason = "pipe failed";
    return r;
  }
  pid_t pid = ::fork();
  if(pid < 0) {
    r.reason = "fork failed";
    return r;
  }
  if(pid == 0) {
    ::setpgid(0, 0);
    int nul = ::open("/dev/null", O_RDWR);
    if(nul >= 0) {
      ::dup2(nul, 0);
      ::dup2(nul, 2);
    }
    ::dup2(pfd[1], 1);
    ::close(pfd[0]);
    // as the manager runs the AI tool for an AI core: its own login, no API key variable
    for(char **e = environ; e && *e;) {   // no *_API_KEY variable: the tool runs on its own login
      std::string kv(*e);
      std::string k = kv.substr(0, kv.find('='));
      if(k.size() > 8 && k.compare(k.size() - 8, 8, "_API_KEY") == 0) ::unsetenv(k.c_str());
      else ++e;
    }
    std::vector<std::string> args{bin, "auth", "status", "--json"};
    std::vector<char *> a;
    for(std::string &s : args) a.push_back(s.data());
    a.push_back(nullptr);
    ::execvp(a[0], a.data());
    ::_exit(127);
  }
  ::close(pfd[1]);
  ::fcntl(pfd[0], F_SETFL, O_NONBLOCK);
  std::string out;
  int status = 0;
  bool done = false, timed_out = false;
  auto until = std::chrono::steady_clock::now() + std::chrono::seconds(timeout_sec);
  char buf[4096];
  while(!done) {
    ssize_t n;
    while((n = ::read(pfd[0], buf, sizeof buf)) > 0)
      if(out.size() < 65536) out.append(buf, static_cast<size_t>(n));
    if(::waitpid(pid, &status, WNOHANG) == pid) done = true;
    else if(std::chrono::steady_clock::now() > until) {
      ::kill(-pid, SIGKILL);
      ::waitpid(pid, &status, 0);
      timed_out = true;
      done = true;
    } else {
      std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }
  }
  ssize_t n;
  while((n = ::read(pfd[0], buf, sizeof buf)) > 0)
    if(out.size() < 65536) out.append(buf, static_cast<size_t>(n));
  ::close(pfd[0]);
  r.ran = true;
  if(timed_out) {
    r.reason = "the AI CLI auth status timed out after " + std::to_string(timeout_sec) + " s";
    return r;
  }
  int code = WIFEXITED(status) ? WEXITSTATUS(status) : -1;
  if(code == 127) {
    r.ran = false;
    r.reason = bin.empty() ? "no AI command-line tool configured (OSA_AI_CLI)" : "the AI CLI was not found on PATH (" + bin + ")";
    return r;
  }
  J j = J::parse(out, nullptr, false);
  std::string method;
  if(j.is_object() && j.contains("authMethod") && j["authMethod"].is_string()) method = j["authMethod"].get<std::string>().substr(0, 40);
  if(j.is_object() && j.contains("loggedIn") && j["loggedIn"].is_boolean()) {
    r.ok = j["loggedIn"].get<bool>() && code == 0;
    r.reason = r.ok ? "the AI CLI is logged in" + (method.empty() ? "" : " (" + method + ")") : "the AI CLI is not logged in (exit " + std::to_string(code) + ")";
  } else {
    r.ok = code == 0;
    r.reason = r.ok ? "the AI CLI auth status exit 0" : "the AI CLI auth status exit " + std::to_string(code) + ": not logged in";
  }
  r.reason += "; no model call (cost 0)";
  return r;
}

// ---------------------------------------------------------------- service status files

ReadyRow service_status_row(const std::string &service, const J &st, Ts now, const ReadyConfig &cfg, const std::set<std::string> &paid,
                            const std::string &leftover) {
  ReadyRow r("system");
  r.check = 3;
  r.id = "service:" + service;
  r.name = "service " + service;
  if(!st.is_object() || st.value("schema", "") != "service_status/1") {
    r.status = "FAIL";
    r.reason = "status file is not service_status/1";
    return r;
  }
  ServiceHours h;
  auto it = cfg.services.find(service);
  if(it != cfg.services.end()) h = it->second;
  if(st.contains("interval_sec") && st["interval_sec"].is_number()) h.interval_sec = std::max(5, st["interval_sec"].get<int>());
  std::string prov = st.value("provider", ""), prim = st.value("primary", "");
  Ts up = 0;
  bool have_time = st.contains("updated") && st["updated"].is_string() && cal::parse_time(st["updated"].get<std::string>(), up);
  long long age = have_time ? now - up : -1;
  cal::EtTime et = cal::to_et(now);
  bool in_hours = cal::is_trading_day(et.date) && et.minute >= h.from && et.minute < h.to;
  long long lim = 3LL * h.interval_sec;
  // A229: a nightly service: the start of the last trading day's run that is due by now (0 = none, or not nightly)
  Ts nightly_due = 0;
  if(h.nightly_at >= 0) {
    long z = cal::days_from_civil(et.date);
    for(int i = 0; i < 15 && nightly_due == 0; i++) {
      cal::Date d = cal::civil_from_days(z - i);
      if(!cal::is_trading_day(d)) continue;
      Ts start = cal::from_et(d, h.nightly_at);
      if(start + 60LL * h.grace_min <= now) nightly_due = start;
    }
  }
  std::string base = "provider " + (prov.empty() ? std::string("?") : prov) + " (primary " + (prim.empty() ? std::string("?") : prim) +
                     "), updated " + (have_time ? age_text(age) + " ago" : std::string("unknown"));
  bool paid_primary = paid.count(prim) > 0;
  std::string off;   // providers disabled in etc/feeds.json: skipped on purpose, not a fallback
  if(st.contains("disabled") && st["disabled"].is_array())
    for(const J &d : st["disabled"])
      if(d.is_string()) off += (off.empty() ? "" : ", ") + d.get<std::string>();
  if(!off.empty()) base += "; disabled: " + off;
  if(!leftover.empty() && !(!st.value("ok", true) && (st.value("all_disabled", false) || st.value("last_error", "") == osa::data::kFeedsHeld))) {
    r.status = "WARN";   // a feed test's status (osa_prod owned the feeds then, not now): shown, never a FAIL (A95)
    r.reason = leftover + " (feeds owner the old OSA): " + base + (st.value("last_error", "").empty() ? "" : "; its last error: " + st.value("last_error", "").substr(0, 100));
  } else if(!st.value("ok", true) && st.value("all_disabled", false)) {
    r.status = "DISABLED";   // the service is not used (docs/data_providers.md "The feeds registry")
    r.reason = "every provider is disabled in etc/feeds.json (" + off + "): not used";
  } else if(!st.value("ok", true) && st.value("last_error", "") == osa::data::kFeedsHeld) {
    r.status = "SKIP";   // HELD: the old OSA owns the feeds, so osa_prod's fetch is refused on purpose (docs/data_providers.md)
    r.reason = "held: " + st.value("last_error", "") + "; " + base;
  } else if(st.value("paid_disabled", false)) {
    r.status = "FAIL";   // owner rule: the paid providers are the primary data
    r.reason = "every PAID provider is disabled in etc/feeds.json: " + base;
  } else if(st.value("paid_fallback", false) || (st.value("on_fallback", false) && paid_primary)) {
    r.status = "FAIL";
    r.reason = "PAID primary on a fallback: " + base + (st.value("last_error", "").empty() ? "" : "; last error: " + st.value("last_error", "").substr(0, 100));
  } else if(!have_time || (nightly_due > 0 && up < nightly_due)) {
    r.status = "FAIL";
    r.reason = have_time ? "stale (not written since its nightly run of " + cal::et_iso(nightly_due) + "): " + base
                         : "stale (no update time): " + base;
  } else if(nightly_due <= 0 && in_hours && age > lim) {
    r.status = "FAIL";
    r.reason = "stale (older than 3 x " + std::to_string(h.interval_sec) + " s in its hours): " + base;
  } else if(!st.value("ok", true)) {
    r.status = "FAIL";
    r.reason = "not ok: " + base + "; last error: " + st.value("last_error", "").substr(0, 100);
  } else if(st.value("on_fallback", false)) {
    r.status = "WARN";
    r.reason = "free primary on its fallback: " + base;
  } else {
    r.status = "PASS";
    r.reason = base + (h.nightly_at >= 0 ? " (nightly at " + cal::hhmm(h.nightly_at) + " on trading days)" : in_hours ? "" : " (outside its hours)");
  }
  if(h.alert_only && r.status == "FAIL") {   // A230: shown and alerted by its chain, never blocking
    r.status = "WARN";
    r.reason = "alert only (does not block; its chain alerts provider_down:" + service + "): " + r.reason;
  }
  return r;
}

// ---------------------------------------------------------------- the site export's files

std::vector<ReadyRow> site_rows(const std::string &staging, const std::vector<std::string> &files, Ts now, bool enforce,
                                const ReadyConfig &cfg) {
  std::vector<ReadyRow> out;
  cal::EtTime et = cal::to_et(now);
  bool hours = cal::is_trading_day(et.date) && et.minute >= cfg.site_from && et.minute < cfg.site_to;
  // A190: a site file is an output: missing, stale or not valid is a WARN, never a FAIL (12/21 03:30 the staging file
  // did not exist yet, the export's first run is 04:00, and the run's verdict read FAIL for a file no core reads)
  std::string bad = "WARN";
  std::string tail = enforce ? "" : " (before the switch: /stocks still comes from the old OSA)";
  for(const std::string &f : files) {
    ReadyRow r("site");   // the website is an output: a missing or stale /stocks file never holds the PROD core (A150)
    r.check = 13;
    r.id = "site:" + f;
    r.name = "site " + f;
    std::string p = (fs::path(staging) / f).string();
    long long m = mtime_of(p);
    J j;
    std::string why;
    if(m < 0) {
      r.status = bad;
      r.reason = "missing in the staging folder" + tail;
    } else if(f.size() > 5 && f.substr(f.size() - 5) == ".json" && (!read_json(p, j, &why) || (f == "osa_cores.json" && !site_export_valid(j, why)))) {
      r.status = bad;
      r.reason = "not valid: " + why.substr(0, 120) + tail;
    } else if(hours && now - m > cfg.site_max_age_min * 60LL) {
      r.status = bad;
      r.reason = "stale: written " + age_text(now - m) + " ago (limit " + std::to_string(cfg.site_max_age_min) + " min in the export's hours)" + tail;
    } else {
      r.status = "PASS";
      r.reason = "written " + age_text(now - m) + " ago" + (hours ? "" : " (outside the export's hours)");
    }
    out.push_back(r);
  }
  return out;
}

// ---------------------------------------------------------------- the run

namespace {

struct Ctx {
  const ReadyOptions &o;
  ReadyConfig cfg;
  std::string day, yday;
  cal::EtTime et;
  std::string prod;
  std::vector<ReadyRow> rows;
  std::map<std::string, bool> job_enabled;   // jobs.json of the data root (the manager's list)
  bool jobs_ok = false;
  std::string jobs_why;
  std::string owner;
  bool probes_allowed = false;
  std::string probes_why;
  AiLogin login;
  bool login_done = false;
  explicit Ctx(const ReadyOptions &oo) : o(oo) {}
  bool want(const std::string &id) const { return o.only.empty() || o.only.count(id); }
  void add(int check, const std::string &id, const std::string &name, const std::string &status, const std::string &reason,
           const std::string &scope) {   // A202: every row names its scope (no default)
    ReadyRow r(scope);
    r.check = check;
    r.id = id;
    r.name = name;
    r.status = status;
    r.reason = reason;
    rows.push_back(r);
  }
  std::string scope_of(const std::string &core) const { return core == prod ? "prod" : "dev:" + core; }
};

struct CoreInfo {
  std::string name;
  bool good = false;
  std::string refused;
  CoreConfig cfg;
  bool file_ok = false;   // core.json alone loads (a paper / live core the host refuses, e.g. no live_limits, still names its broker)
  CoreConfig file_cfg;
};

std::vector<CoreInfo> load_cores(const std::string &prod_data, std::string &prod) {
  CoreHost host(prod_data, false);   // a look only: nothing written
  host.begin_cycle(0, "ready");
  prod = host.production();
  std::vector<CoreInfo> v;
  for(const auto &kv : host.cores()) {
    CoreInfo c;
    c.name = kv.first;
    c.good = kv.second.good && kv.second.refused.empty();
    c.refused = kv.second.refused;
    c.cfg = kv.second.cfg;
    std::vector<std::string> errs;
    c.file_ok = load_core_file((fs::path(prod_data) / "cores" / kv.first / "core.json").string(), c.file_cfg, errs);
    v.push_back(c);
  }
  return v;
}

std::string prev_trading_day(const cal::Date &d) {
  long z = cal::days_from_civil(d);
  for(int i = 1; i < 15; i++) {
    cal::Date p = cal::civil_from_days(z - i);
    if(cal::is_trading_day(p)) return cal::iso(p);
  }
  return "";
}

// 1 every core.json loads and validates
void check_cores(Ctx &c, const std::vector<CoreInfo> &cores) {
  int good = 0;
  for(const CoreInfo &x : cores) {
    if(x.good) {
      good++;
      continue;
    }
    c.add(1, "core:" + x.name, "core " + x.name, "FAIL",
          "core.json refused by the loader: " + (x.refused.empty() ? std::string("no good config") : x.refused.substr(0, 160)) +
              (x.cfg.name.empty() ? "" : " (keeps its last good config)"),
          c.scope_of(x.name));
  }
  if(c.prod.empty()) c.add(1, "cores", "cores", "WARN", "cores/registry.json names no production core", "system");
  else if(std::none_of(cores.begin(), cores.end(), [&](const CoreInfo &x) { return x.name == c.prod; }))
    c.add(1, "cores", "cores", "FAIL", "the production core " + c.prod + " has no core folder", "system");
  if(cores.empty()) c.add(1, "cores", "cores", "FAIL", "no core under " + c.o.prod_data + "/cores", "system");
  else c.add(1, "cores", "cores", good == static_cast<int>(cores.size()) ? "PASS" : "WARN",
             std::to_string(good) + " of " + std::to_string(cores.size()) + " core.json files load (production " +
                 (c.prod.empty() ? std::string("none") : c.prod) + ")", "system");
}

// 2 today's regime
void check_regime(Ctx &c, const std::vector<CoreInfo> &cores) {
  Regime r = read_regime(c.o.osa_data, c.o.prod_data, c.day);
  if(r.label == RegimeLabel::Unknown) {
    c.add(2, "regime", "regime", "WARN", "today's regime is unknown (" + r.why + "): no guard holds entries for it", "system");
    return;
  }
  std::string extra;
  for(const CoreInfo &x : cores)
    if(x.name == c.prod && x.good) {
      std::string why;
      if(!regime_matches(x.cfg, r, why)) extra = "; PROD regime guard will hold new entries: " + why;
    }
  c.add(2, "regime", "regime", "PASS", std::string(regime_name(r.label)) + " for " + c.day + " (" + r.why + ")" + extra, "system");
}

// 3 inputs
void check_inputs(Ctx &c, const std::vector<CoreInfo> &cores) {
  Ts now = c.o.now;
  bool trading = cal::is_trading_day(c.et.date);
  // the bars cache
  {
    fs::path base = fs::path(c.o.osa_data) / "var/osa_sip/cache/bars1m";
    fs::path today = base / c.day;
    long long newest = -1;
    int files = 0;
    std::error_code ec;
    for(fs::directory_iterator it(today, ec), end; !ec && it != end; it.increment(ec)) {
      files++;
      newest = std::max(newest, mtime_of(it->path().string()));
    }
    bool session = trading && c.et.minute >= 4 * 60 + 10 && c.et.minute < 20 * 60;
    if(files > 0) {
      long long age = now - newest;
      if(session && age > c.cfg.bars_max_age_min * 60LL)
        c.add(3, "bars", "bars cache", "FAIL", "old_osa's 1-minute bars for " + c.day + " are stale: newest " + age_text(age) + " old (" +
                                                   std::to_string(files) + " symbols; limit " + std::to_string(c.cfg.bars_max_age_min) + " min)", "system");
      else c.add(3, "bars", "bars cache", "PASS", std::to_string(files) + " symbols for " + c.day + ", newest " + age_text(age) + " old", "system");
    } else {
      std::string y = c.yday;
      bool yhave = !y.empty() && fs::is_directory(base / y, ec);
      if(session)
        c.add(3, "bars", "bars cache", "WARN", "no bars for " + c.day + " yet in the old OSA's cache (" + (yhave ? "last day " + y : "no recent day") +
                                                   "); a missing input is reported, not a refusal", "system");
      else
        c.add(3, "bars", "bars cache", yhave ? "PASS" : "WARN",
              (yhave ? "before the session: last day " + y + " is there" : "no bars folder for " + y + " (the previous trading day)"), "system");
    }
  }
  // the plans for today's Session_Day, per enabled day core
  for(const CoreInfo &x : cores) {
    if(!x.good || !x.cfg.enabled || is_hold_model(x.cfg.model) || x.cfg.model == ModelType::EdgeRules) continue;
    std::string root = x.cfg.osa_core.empty() ? c.o.osa_data : (fs::path(c.o.osa_data) / "cores" / x.cfg.osa_core).string();
    bool sh = x.cfg.trade.plan_side == "short";
    std::string csv = plan_csv_path(root, sh);
    std::string text;
    if(!read_text(csv, text)) {
      c.add(3, "plans:" + x.name, "plans " + x.name, "WARN", "no plan file " + csv + " (reported; a missing input is not a refusal)", c.scope_of(x.name));
      continue;
    }
    int today = 0, other = 0;
    for(const PlanRow &p : parse_plan_csv(text, now)) (p.session_day == c.day ? today : other)++;
    std::string where = (x.cfg.osa_core.empty() ? std::string("production root") : "osa core " + x.cfg.osa_core) + (sh ? " short list" : "");
    if(today > 0)
      c.add(3, "plans:" + x.name, "plans " + x.name, "PASS",
            std::to_string(today) + " rows for Session_Day " + c.day + " (" + where + ", file " + age_text(now - mtime_of(csv)) + " old)", c.scope_of(x.name));
    else
      c.add(3, "plans:" + x.name, "plans " + x.name, "WARN",
            "no row for Session_Day " + c.day + " (" + std::to_string(other) + " rows for other days; " + where + ")", c.scope_of(x.name));
  }
  // the old OSA's news store
  {
    std::string f = (fs::path(c.o.osa_data) / "db/news/store" / c.day / "news.jsonl").string();
    long long m = mtime_of(f);
    if(m < 0) m = mtime_of((fs::path(c.o.osa_data) / "db/news/store/last_write").string());
    if(m < 0) c.add(3, "news", "news (the old OSA)", "WARN", "no news store for " + c.day + " in the old OSA's data", "system");
    else if(now - m > c.cfg.news_max_age_min * 60LL)
      c.add(3, "news", "news (the old OSA)", "WARN", "old_osa's news store last written " + age_text(now - m) + " ago (limit " + std::to_string(c.cfg.news_max_age_min) + " min)", "system");
    else c.add(3, "news", "news (the old OSA)", "PASS", "old_osa's news store written " + age_text(now - m) + " ago", "system");
  }
  // the OOA options feed
  {
    std::string f = (fs::path(c.o.ooa_data) / "feed/options/latest.json").string();
    J j;
    long long m = mtime_of(f);
    bool hours = trading && c.et.minute >= c.cfg.ooa_from && c.et.minute < c.cfg.ooa_to;
    if(m < 0 || !read_json(f, j) || !j.is_object()) c.add(3, "ooa_feed", "OOA feed", "WARN", "no readable OOA options feed (" + f + ")", "system");
    else if(hours && now - m > c.cfg.ooa_max_age_min * 60LL)
      c.add(3, "ooa_feed", "OOA feed", "WARN", "OOA options feed " + age_text(now - m) + " old in OOA's hours (day " + j.value("day", "?") + ")", "system");
    else c.add(3, "ooa_feed", "OOA feed", "PASS", "day " + j.value("day", "?") + ", written " + age_text(now - m) + " ago" + (hours ? "" : " (OOA polls in market hours)"), "system");
  }
  // the data services' status files
  std::set<std::string> paid;
  for(const Provider &p : c.cfg.providers)
    if(p.paid) paid.insert(p.name);
  std::error_code ec;
  int n = 0;
  for(fs::directory_iterator it(fs::path(c.o.prod_data) / "services", ec), end; !ec && it != end; it.increment(ec)) {
    if(!it->is_directory()) continue;
    std::string f = (it->path() / "status.json").string();
    if(!fs::exists(f)) continue;
    J st;
    read_json(f, st);
    std::string svc = it->path().filename().string();
    c.rows.push_back(service_status_row(svc, st, now, c.cfg, paid, osa::data::feed_test_leftover(c.o.prod_data, svc, st, c.owner == "osa")));
    n++;
  }
  if(n == 0)
    c.add(3, "services", "service status files", c.owner == "osa" ? "WARN" : "SKIP",
          c.owner == "osa" ? "no services/<service>/status.json yet while osa_prod owns the feeds" : "no osa_prod data service writes a status file yet (feeds owner the old OSA)", "system");
  // osa_prod's news status (osa_services news check)
  {
    std::string f = (fs::path(c.o.prod_data) / "news/status.json").string();
    J st;
    if(!read_json(f, st) || !st.is_object()) {
      c.add(3, "news_status", "news status (osa_prod)", c.owner == "osa" ? "FAIL" : "SKIP",
            c.owner == "osa" ? "osa_prod owns the feeds but news/status.json is missing" : "osa_prod's news service is off (feeds owner the old OSA): no news/status.json", "system");
    } else {
      Ts t = st.value("time", static_cast<Ts>(0));
      bool stale = st.value("stale", true) || now - t > 15 * 60;
      std::string why = stale ? "stale: " + (st.value("reason", "").empty() ? "written " + age_text(now - t) + " ago" : st.value("reason", "")) : "fresh, written " + age_text(now - t) + " ago";
      c.add(3, "news_status", "news status (osa_prod)", !stale ? "PASS" : (c.owner == "osa" ? "FAIL" : "WARN"),
            why + (c.owner == "osa" ? "" : " (osa_prod news is not in use: feeds owner the old OSA)"), "system");
    }
  }
  // A193: the email news source processes the mail once osa_prod owns the feeds (the old OSA's way: marked read, moved to
  // OSA/processed_news); left read only (12/19: as before the takeover), the mail piles up unprocessed
  {
    auto je = c.job_enabled.find("news_source_email");
    J es;
    if(c.owner == "osa" && je != c.job_enabled.end() && je->second &&
       read_json((fs::path(c.o.prod_data) / "news/email/api_settings.json").string(), es) && es.is_object() &&
       es.value("enabled", false) == true) {
      bool marks = es.value("mark_seen", false) == true, moves = !es.value("processed_mailbox", std::string()).empty();
      if(marks || moves)
        c.add(3, "news_email", "email news source", "PASS",
              std::string("processes the mail:") + (marks ? " marks it read" : "") + (moves ? std::string(marks ? "," : "") + " moves it to " + es.value("processed_mailbox", std::string()) : ""), "system");
      else
        c.add(3, "news_email", "email news source", "WARN",
              "reads only (mark_seen false, no processed_mailbox) though osa_prod owns the feeds: the mail is not marked read or moved "
              "(the old OSA: mark_seen true, OSA/processed_news; news/email/api_settings.json)", "system");
    }
  }
}

// 4 the AI command-line tool's login as the manager runs it
void check_ai_login(Ctx &c, const std::vector<CoreInfo> &cores) {
  std::vector<std::string> ai;
  bool prod_ai = false;
  for(const CoreInfo &x : cores)
    if(x.good && x.cfg.enabled && x.cfg.model == ModelType::AiTrader && x.cfg.ai.backend == AiBackend::Live) {
      ai.push_back(x.name);
      if(x.name == c.prod) prod_ai = true;
    }
  if(!c.login_done) {
    c.login = c.o.ai_login_probe ? c.o.ai_login_probe() : ai_login(c.o.ai_cli, c.cfg.ai_timeout_sec);
    c.login_done = true;
  }
  std::string users;
  for(const std::string &a : ai) users += (users.empty() ? "" : ", ") + a;
  std::string scope = prod_ai ? "prod" : (ai.empty() ? "system" : "dev:" + ai.front());
  if(c.login.ok) c.add(4, "ai_login", "AI login", "PASS", c.login.reason + (ai.empty() ? "; no enabled AI core uses it" : "; used by " + users), scope);
  else c.add(4, "ai_login", "AI login", ai.empty() ? "WARN" : "FAIL", c.login.reason + (ai.empty() ? "; no enabled AI core uses it now" : "; AI cores " + users + " cannot decide"), scope);
}

// 5 yesterday's scorecard; no core had every entry refused
void check_scorecard(Ctx &c, const std::vector<CoreInfo> &cores) {
  if(c.yday.empty()) return;
  bool any_day = false;
  for(const CoreInfo &x : cores)
    if(fs::is_directory(fs::path(c.o.prod_data) / "cores" / x.name / c.yday)) any_day = true;
  std::string rep = (fs::path(c.o.prod_data) / "reports" / ("report_" + c.yday + ".json")).string();
  J rj;
  if(!any_day) c.add(5, "scorecard", "scorecard", "PASS", "no core traded " + c.yday + ": nothing to score", "system");
  else if(!read_json(rep, rj) || !rj.is_object() || rj.value("day", "") != c.yday)
    c.add(5, "scorecard", "scorecard", "FAIL", "no daily report for " + c.yday + " (reports/report_" + c.yday + ".json): the day end did not run", "system");
  else c.add(5, "scorecard", "scorecard", "PASS", "daily report for " + c.yday + " written (" + std::to_string(rj.value("cores", J::object()).size()) + " cores)", "system");
  HealthSettings hs;
  {
    J hj;
    std::vector<std::string> errs;
    if(read_json((fs::path(c.o.prod_data) / "etc/health.json").string(), hj)) load_health(hj, hs, errs);
  }
  for(const CoreInfo &x : cores) {
    if(is_hold_model(x.cfg.model)) continue;
    std::string folder = (fs::path(c.o.prod_data) / "cores" / x.name / c.yday).string();
    if(!fs::is_directory(folder)) continue;
    int refused = 0, placed = 0;
    count_refusals(folder, refused, placed);
    if(refused >= hs.refusal_min && placed == 0)
      c.add(5, "refused:" + x.name, "all refused " + x.name, "FAIL",
            x.name + " refused every entry on " + c.yday + " (" + std::to_string(refused) + " refusals, 0 placed)", c.scope_of(x.name));
  }
}

// 6 the memory store
void check_memory(Ctx &c) {
  MemoryBackend b = MemoryBackend::Jsonl;
  std::string why;
  if(!load_memory_backend(c.o.prod_data, b, &why)) {
    c.add(6, "memory", "memory store", "FAIL", "memory/store.json refused: " + why, "system");
    return;
  }
  fs::path mem = fs::path(c.o.prod_data) / "memory";
  if(b == MemoryBackend::Oodb) {
    fs::path db = mem / "trades.oodb";
    if(!fs::exists(db)) {
      c.add(6, "memory", "memory store", "PASS", "oodb backend, no database yet (no record)", "system");
      return;
    }
    DbCheck k = RecordDb(db.string()).check();
    c.add(6, "memory", "memory store", k.ok ? "PASS" : "FAIL", "oodb " + k.summary(), "system");
    return;
  }
  std::string f = (mem / "trades.jsonl").string();
  if(!fs::exists(f)) {
    c.add(6, "memory", "memory store", "PASS", "jsonl backend, no record yet", "system");
    return;
  }
  int bad = 0;
  size_t n = read_jsonl(f, &bad).size();
  c.add(6, "memory", "memory store", bad ? "FAIL" : "PASS",
        "jsonl, " + std::to_string(n) + " records readable" + (bad ? ", " + std::to_string(bad) + " bad lines" : ""), "system");
}

// 7 disk
void check_disk(Ctx &c) {
  struct statvfs s;
  if(::statvfs(c.o.prod_data.c_str(), &s) != 0) {
    c.add(7, "disk", "disk", "FAIL", "cannot read free space of " + c.o.prod_data, "system");
    return;
  }
  double gb = static_cast<double>(s.f_bavail) * static_cast<double>(s.f_frsize) / (1024.0 * 1024 * 1024);
  char b[64];
  std::snprintf(b, sizeof b, "%.1f GB free", gb);
  std::string st = gb < c.cfg.disk_fail_gb ? "FAIL" : gb < c.cfg.disk_warn_gb ? "WARN" : "PASS";
  c.add(7, "disk", "disk", st, std::string(b) + " on the data root (fail under " + std::to_string(static_cast<int>(c.cfg.disk_fail_gb)) + " GB)", "system");
}

// 8 the manager and the job list
void check_manager(Ctx &c) {
  long pid = 0;
  bool run = manager_running(c.o.prod_data, pid);
  J st;
  std::string sp = (fs::path(c.o.prod_data) / "var/manager_status.json").string();
  bool have = read_json(sp, st) && st.is_object();
  Ts t = 0;
  bool tok = have && st.contains("time") && st["time"].is_string() && cal::parse_time(st["time"].get<std::string>(), t);
  long long age = tok ? c.o.now - t : -1;
  if(!run) c.add(8, "manager", "manager", "FAIL", "the manager is not running (var/manager.lock not held)", "system");
  else if(!tok || age > 120) c.add(8, "manager", "manager", "FAIL", "running (pid " + std::to_string(pid) + ") but its status is " + (tok ? age_text(age) + " old" : "missing"), "system");
  else c.add(8, "manager", "manager", "PASS", "running (pid " + std::to_string(pid) + "), status " + age_text(age) + " old", "system");
  // A210: the ai group's manager (osa manager --group ai), when the cores run in two processes: the rules manager's
  // status says "group": "rules", or an ai group manager has run here (var/manager_ai.pid). Not blocking (a WARN),
  // unless the production core is an AI core: then it is that core's row (FAIL, scope prod)
  bool split = (have && st.value("group", "") == "rules") || fs::exists(fs::path(c.o.prod_data) / "var/manager_ai.pid");
  if(split) {
    long apid = 0;
    bool arun = manager_running(c.o.prod_data, apid, "manager_ai") && apid > 1;
    J ast;
    bool ahave = read_json((fs::path(c.o.prod_data) / "var/manager_ai_status.json").string(), ast) && ast.is_object();
    Ts at = 0;
    bool atok = ahave && ast.contains("time") && ast["time"].is_string() && cal::parse_time(ast["time"].get<std::string>(), at);
    long long aage = atok ? c.o.now - at : -1;
    bool prod_ai = false;
    if(!c.prod.empty()) {
      J pj;
      if(read_json((fs::path(c.o.prod_data) / "cores" / c.prod / "core.json").string(), pj) && pj.is_object() &&
         pj.value("enabled", false)) {
        std::string m = pj.value("model", "");
        prod_ai = m == "ai_trader" || m == "hold_ai";
      }
    }
    std::string bad = prod_ai ? "FAIL" : "WARN", scope = prod_ai ? "prod" : "system";
    if(!arun) c.add(8, "manager_ai", "ai manager", bad, "the ai group's manager is not running (var/manager_ai.lock not held): the AI cores are not traded", scope);
    else if(!atok || aage > 120)
      c.add(8, "manager_ai", "ai manager", bad, "running (pid " + std::to_string(apid) + ") but its status is " + (atok ? age_text(aage) + " old" : "missing"), scope);
    else c.add(8, "manager_ai", "ai manager", "PASS", "running (pid " + std::to_string(apid) + "), status " + age_text(aage) + " old", scope);
  }
  if(!c.jobs_ok) c.add(8, "jobs", "job list", "FAIL", c.jobs_why, "system");
  else if(have && !st.value("jobs_error", "").empty()) c.add(8, "jobs", "job list", "FAIL", "the manager refuses its job list: " + st.value("jobs_error", ""), "system");
  else {
    int on = 0;
    for(const auto &kv : c.job_enabled) on += kv.second;
    std::string flags;
    if(have && st.contains("health") && st["health"].contains("flags"))
      for(const J &f : st["health"]["flags"]) flags += (flags.empty() ? "" : "; ") + f.get<std::string>();
    c.add(8, "jobs", "job list", flags.empty() ? "PASS" : "WARN",
          "etc/jobs.json valid: " + std::to_string(c.job_enabled.size()) + " jobs, " + std::to_string(on) + " enabled" +
              (flags.empty() ? "" : "; health flags: " + flags.substr(0, 200)), "system");
  }
}

// 9 the backup node
void check_replication(Ctx &c) {
  J rj;
  std::string p = (fs::path(c.o.prod_data) / "etc/replication.json").string();
  if(!read_json(p, rj) || !rj.is_object() || rj.value("enabled", false) != true) {
    c.add(9, "replication", "replication", "SKIP", "replication off", "system");
    return;
  }
  auto je = c.job_enabled.find("memory_repl_send");
  if(je == c.job_enabled.end() || !je->second) {
    c.add(9, "replication", "replication", "FAIL", "etc/replication.json is enabled but the job memory_repl_send is not", "system");
    return;
  }
  J st;
  read_json((fs::path(c.o.prod_data) / "var/manager_status.json").string(), st);
  J jh = st.is_object() && st.contains("health") ? st["health"].value("jobs", J::object()) : J::object();
  J h = jh.is_object() && jh.contains("memory_repl_send") ? jh["memory_repl_send"] : J::object();
  long long m = mtime_of((fs::path(c.o.prod_data) / "logs/jobs/memory_repl_send.log").string());
  if(h.value("streak", 0) > 0)
    c.add(9, "replication", "replication", "FAIL", "memory_repl_send failed " + std::to_string(h.value("streak", 0)) + " runs in a row (last exit " + std::to_string(h.value("last_exit", -1)) + ")", "system");
  else if(m < 0 || c.o.now - m > 600)
    c.add(9, "replication", "replication", "WARN", "memory_repl_send has not logged for " + (m < 0 ? std::string("ever") : age_text(c.o.now - m)), "system");
  else c.add(9, "replication", "replication", "PASS", "memory_repl_send runs, no failure streak (log " + age_text(c.o.now - m) + " old); no ssh from this check", "system");
}

std::vector<brokerapi::KeyCheck> broker_keys(const std::string &api, brokerapi::Mode m, const ProcEnv &env) {
  return brokerapi::key_check(api, m, [&](const std::string &k) { return env.names.count(k) ? std::string("1") : std::string(); });
}

// 10 the paper / live cores
void check_live(Ctx &c, const std::vector<CoreInfo> &cores, const ProcEnv &env) {
  int n = 0;
  for(const CoreInfo &x : cores) {
    if(!x.file_ok || x.file_cfg.run_mode == RunMode::Virtual) continue;
    n++;
    std::string sc = c.scope_of(x.name), api = broker_name(x.file_cfg.broker);
    brokerapi::Mode m = x.file_cfg.run_mode == RunMode::Live ? brokerapi::Mode::Live : brokerapi::Mode::Paper;
    std::string miss;
    int have = 0, need = 0;
    for(const auto &k : broker_keys(api, m, env)) {
      if(!k.required) continue;
      need++;
      if(k.present) have++;
      else miss += (miss.empty() ? "" : ", ") + k.name;
    }
    c.add(10, "live_keys:" + x.name, "live keys " + x.name, miss.empty() ? "PASS" : "FAIL",
          api + " " + brokerapi::mode_name(m) + ": " + std::to_string(have) + " of " + std::to_string(need) + " required keys set in " + env.where +
              (miss.empty() ? "" : "; missing " + miss),
          sc);
    c.add(10, "broker_probe:" + x.name, "broker probe " + x.name, "SKIP", "broker probes off", sc);
    LiveLimits ll;
    std::vector<std::string> errs;
    if(load_live_limits(live_limits_path(c.o.prod_data), ll, errs))
      c.add(10, "live_limits:" + x.name, "live_limits " + x.name, "PASS", "etc/live_limits.json loads (every ceiling set)", sc);
    else c.add(10, "live_limits:" + x.name, "live_limits " + x.name, "FAIL", "etc/live_limits.json: " + (errs.empty() ? std::string("missing") : errs.front()), sc);
    std::string why;
    SwitchState s = live_switch(c.o.prod_data, x.name, &why);
    c.add(10, "live_switch:" + x.name, "live switch " + x.name, "PASS", std::string("switch ") + switch_name(s) + (why.empty() ? "" : " (" + why + ")"), sc);
  }
  if(n == 0) c.add(10, "live", "live cores", "SKIP", "no paper / live core (every core is virtual)", "system");
}

// 11 keys: the providers (paid first, then free), the broker adapters, the AI tool, the ssh keys
struct ProvState {
  bool used = false, bad = false, log_bad = false, disabled = false;
  std::string reason;
};
// "<stack>/<name>" disabled in etc/feeds.json? (why: the reason)
bool feed_off(const data::FeedsRegistry &reg, const std::string &feed, std::string &why) {
  size_t sl = feed.find('/');
  if(feed.empty() || sl == std::string::npos) return false;
  return !reg.enabled(feed.substr(0, sl), feed.substr(sl + 1), &why);
}

// The key map (etc/key_map.json, $OSA_PROD_DATA's else the repo's; names only): record -> (variable -> drsecrets group).
// A key_store key is "mapped" when its record maps a field to the key's variable name: the job's own process reads
// it from the secrets database at use (news_keys.h LiveKeys); a bad or missing value then shows as an auth error in
// that process's log or status file, which the check scans (A153). Nothing here reads a value.
std::map<std::string, std::map<std::string, std::string>> key_map_names(const std::string &prod_data, const std::string &repo) {
  std::map<std::string, std::map<std::string, std::string>> out;
  J j;
  std::string own = (fs::path(prod_data) / "etc" / "key_map.json").string();
  if(!(fs::exists(own) && read_json(own, j)) && !read_json((fs::path(repo) / "etc" / "key_map.json").string(), j)) return out;
  if(!j.is_object() || !j.contains("records") || !j["records"].is_object()) return out;
  for(auto it = j["records"].begin(); it != j["records"].end(); ++it) {
    const J &r = it.value();
    if(!r.is_object() || !r.contains("fields") || !r["fields"].is_object()) continue;
    std::string group = r.contains("group") && r["group"].is_string() ? r["group"].get<std::string>() : "";
    for(auto f = r["fields"].begin(); f != r["fields"].end(); ++f)
      if(f.value().is_string()) out[it.key()][f.value().get<std::string>()] = group;
  }
  return out;
}

void check_keys(Ctx &c, const std::vector<CoreInfo> &cores, const ProcEnv &env, const ProcEnv &self) {
  data::FeedsRegistry reg = data::feeds_now(c.o.prod_data, c.o.repo);   // etc/feeds.json: a disabled feed is DISABLED, not failed
  const auto kmap = key_map_names(c.o.prod_data, c.o.repo);
  std::map<std::string, ProvState> ps;
  std::vector<const Provider *> order;
  for(const Provider &p : c.cfg.providers)
    if(p.paid && p.group != "broker") order.push_back(&p);
  for(const Provider &p : c.cfg.providers)
    if(!p.paid && p.group != "broker") order.push_back(&p);
  for(const Provider *pp : order) {
    const Provider &p = *pp;
    ProvState s;
    std::string off;
    if(feed_off(reg, p.feed_id(), off)) {   // no longer used: no key check, no log scan, no probe
      s.disabled = true;
      s.reason = p.title + (p.paid ? " (paid)" : " (free)") + ": disabled in etc/feeds.json (" + p.feed_id() + "): " + off +
                 "; keys not checked, no probe";
      ps[p.name] = s;
      continue;
    }
    auto je = p.job.empty() ? c.job_enabled.end() : c.job_enabled.find(p.job);
    s.used = je != c.job_enabled.end() && je->second;
    // keys, the way that process loads them: names only
    std::string ks;
    int missing = 0;
    for(const ProviderKey &k : p.keys) {
      std::string state;
      if(k.from == "env") {
        const ProcEnv &e = k.process == "self" ? self : env;
        state = e.names.count(k.name) ? "set" : "missing";
      } else {
        auto r = kmap.find(k.record);
        if(r != kmap.end() && r->second.count(k.name))
          state = "set";   // mapped: key store record -> drsecrets group, read by the job at use (A153)
        else
          state = "missing (key store record " + (k.record.empty() ? std::string("?") : k.record) + " does not map " + k.name +
                  " in etc/key_map.json)";
      }
      if(state != "set") missing++;
      ks += (ks.empty() ? "" : ", ") + k.name + " " + state;
    }
    // the process's own logs and status file: auth errors and fallbacks today
    std::vector<std::string> files;
    for(const std::string &l : p.logs) {
      std::string f = l;
      size_t at = f.find("{day}");
      if(at != std::string::npos) f.replace(at, 5, c.day);
      files.push_back((fs::path(c.o.prod_data) / f).string());
    }
    std::string ex;
    int auth = scan_lines(files, c.day, c.cfg.auth_patterns, &ex, p.log_tag);
    int fb = scan_lines(files, c.day, c.cfg.fallback_patterns, ex.empty() ? &ex : nullptr, p.log_tag);
    if(!p.status_file.empty()) {
      J st;
      if(read_json((fs::path(c.o.prod_data) / p.status_file).string(), st) && st.is_object() && st.value("failures_in_row", 0) > 0) {
        try {
          if(std::regex_search(st.value("last_error", ""), std::regex(c.cfg.auth_patterns, std::regex::icase))) {
            auth++;
            if(ex.empty()) ex = p.status_file + ": " + st.value("last_error", "").substr(0, 100);
          }
        } catch(const std::exception &) {
        }
      }
    }
    std::string logs = auth || fb ? "log: " + std::to_string(auth) + " auth errors, " + std::to_string(fb) + " fallbacks today" + (ex.empty() ? "" : " (e.g. " + ex + ")")
                                  : "log: no auth error or fallback today";
    // the one live probe
    std::string probe;
    bool probe_bad = false;
    if(p.probe.empty()) probe = "probe: none";
    else if(!c.probes_allowed) probe = "probe: off (" + c.probes_why + ")";
    else if(p.quota_tight && c.et.minute >= 5 * 60 && !c.o.quota_probes) probe = "probe: not asked (daily quota: the 03:30 run or --quota-probes)";
    else if(!s.used) probe = "probe: not asked (not used by osa_prod)";
    else {
      int code = -1;
      bool ran = run_probe(p.probe, c.o.repo, 60, code);
      probe_bad = !ran || code != 0;
      probe = probe_bad ? "probe: failed (" + (ran ? "exit " + std::to_string(code) : std::string("timed out")) + ")" : "probe: answered";
    }
    s.log_bad = auth > 0 || fb > 0;
    s.bad = s.used && (missing > 0 || auth > 0 || fb > 0 || probe_bad);
    std::string head = p.title + (p.paid ? " (paid)" : " (free)");
    if(!s.used) {
      s.reason = head + ": not used by osa_prod yet (" + (p.job.empty() ? std::string("no osa_prod process") : "job " + p.job + " disabled") +
                 (c.owner == "old_osa" && p.group != "alerts" ? ", feeds owner old_osa" : "") + ")" + (p.note.empty() ? "" : "; " + p.note) +
                 "; keys: " + (ks.empty() ? std::string("none") : ks) + "; " + logs + "; " + probe;
    } else {
      s.reason = head + ": keys: " + (ks.empty() ? std::string("none") : ks) + "; " + logs + "; " + probe;
    }
    ps[p.name] = s;
  }
  for(const Provider *pp : order) {
    const Provider &p = *pp;
    const ProvState &s = ps[p.name];
    std::string st;
    if(s.disabled) st = "DISABLED";
    else if(!s.used) st = s.log_bad ? "WARN" : "SKIP";
    else if(!s.bad) st = "PASS";
    else {
      // A284 (owner 12/23: "We have backup news"): one failing source is a WARN while its backup, or for a news
      // source another source of the same news job (the news chain), works
      bool backed = false;
      for(const std::string &b : p.backup)
        if(ps.count(b) && ps[b].used && !ps[b].bad) backed = true;
      if(p.group == "news" && !p.job.empty())   // the sources of one news job (the news chain) back each other up
        for(const Provider *q : order)
          if(q->name != p.name && q->job == p.job && ps.count(q->name) && ps[q->name].used && !ps[q->name].bad && !ps[q->name].disabled)
            backed = true;
      st = backed ? "WARN" : "FAIL";
    }
    std::string reason = s.reason;
    if(s.used && s.bad) reason += st == "FAIL" ? "; nothing backs it up" : "; backed up (the other sources answer)";
    c.add(11, "key:" + p.name, (p.paid ? "paid " : "free ") + p.name, st, reason, "system");
    c.rows.back().facts = J{{"provider", p.name}, {"group", p.group}, {"paid", p.paid}, {"used", s.used}, {"bad", s.bad},
                            {"disabled", s.disabled}, {"log_bad", s.log_bad}, {"backed", s.used && s.bad && st == "WARN"},
                            {"reason_base", s.reason}};
  }
  // the broker adapters (brokerapi key_check: the names; set / missing in the manager's environment)
  for(const brokerapi::ApiInfo &a : brokerapi::apis()) {
    std::vector<std::string> users;
    std::string sc = "system";
    std::set<brokerapi::Mode> modes;
    for(const CoreInfo &x : cores)
      if(x.file_ok && x.file_cfg.run_mode != RunMode::Virtual && broker_name(x.file_cfg.broker) == a.name) {
        users.push_back(x.name);
        modes.insert(x.file_cfg.run_mode == RunMode::Live ? brokerapi::Mode::Live : brokerapi::Mode::Paper);
        sc = c.scope_of(x.name);
      }
    std::string boff;
    if(feed_off(reg, "broker/" + a.name, boff)) {   // the account is not used: a PROD core on it cannot run (FAIL)
      if(users.empty()) c.add(11, "broker:" + a.name, "broker " + a.name, "DISABLED", "disabled in etc/feeds.json: " + boff + "; keys not checked", "system");
      else
        c.add(11, "broker:" + a.name, "broker " + a.name, "FAIL",
              "used by " + users.front() + " but disabled in etc/feeds.json: " + boff + " (the core gets no broker)", sc);
      continue;
    }
    std::string txt;
    bool miss_used = false;
    for(brokerapi::Mode m : {brokerapi::Mode::Paper, brokerapi::Mode::Live}) {
      if(m == brokerapi::Mode::Paper && !a.paper) continue;
      int have = 0, need = 0;
      std::string miss;
      for(const auto &k : broker_keys(a.name, m, env)) {
        if(!k.required) continue;
        need++;
        if(k.present) have++;
        else miss += (miss.empty() ? "" : " ") + k.name;
      }
      if(modes.count(m) && have < need) miss_used = true;
      txt += (txt.empty() ? "" : "; ") + std::string(brokerapi::mode_name(m)) + " " + std::to_string(have) + "/" + std::to_string(need) + " set" +
             (miss.empty() ? "" : " (missing " + miss + ")");
    }
    bool first = !c.cfg.first_broker.empty() && c.cfg.first_broker == a.name;
    bool paper_missing = false;
    if(first && a.paper)
      for(const auto &k : broker_keys(a.name, brokerapi::Mode::Paper, env))
        if(k.required && !k.present) paper_missing = true;
    if(users.empty() && first)
      c.add(11, "broker:" + a.name, "broker " + a.name, paper_missing ? "WARN" : "PASS",
            "the owner's first broker (paper after the takeover, then live); no core on it yet; " + txt + " in " + env.where, "system");
    else if(users.empty())
      c.add(11, "broker:" + a.name, "broker " + a.name, "SKIP", "no paper / live core on it; " + txt + " in " + env.where, "system");
    else
      c.add(11, "broker:" + a.name, "broker " + a.name, miss_used ? "FAIL" : "PASS", "used by " + users.front() + "; " + txt + " in " + env.where, sc);
  }
  // the broker key rows (etc/ready.json group broker, one per broker and mode): each key NAME set / missing in the
  // environment of the process that would use it (the manager runs the PROD cores); SKIP unless a paper / live core
  // names that broker at that mode, then FAIL on a required key missing. No probe (no network), never a value.
  for(const Provider &p : c.cfg.providers) {
    if(p.group != "broker") continue;
    brokerapi::Mode m = brokerapi::Mode::Paper;
    brokerapi::parse_mode(p.mode, m);
    std::vector<std::string> users;
    std::string sc = "system";
    for(const CoreInfo &x : cores)
      if(x.file_ok && x.file_cfg.run_mode != RunMode::Virtual && broker_name(x.file_cfg.broker) == p.broker &&
         (x.file_cfg.run_mode == RunMode::Live) == (m == brokerapi::Mode::Live)) {
        users.push_back(x.name);
        if(sc == "system" || c.scope_of(x.name) == "prod") sc = c.scope_of(x.name);
      }
    std::string koff;
    if(feed_off(reg, p.feed_id(), koff)) {
      std::string id = "key:" + p.name, nm = "broker key " + p.name;
      if(users.empty()) c.add(11, id, nm, "DISABLED", p.title + ": disabled in etc/feeds.json (" + p.feed_id() + "): " + koff + "; keys not checked", "system");
      else c.add(11, id, nm, "FAIL", p.title + ": used by " + users.front() + " but disabled in etc/feeds.json: " + koff, sc);
      continue;
    }
    std::map<std::string, bool> required;
    for(const auto &k : brokerapi::keys_for(p.broker, m)) required[k.name] = k.required;
    std::string ks, miss;
    for(const ProviderKey &k : p.keys) {
      bool set = env.names.count(k.name) > 0, req = required.count(k.name) && required[k.name];
      ks += (ks.empty() ? "" : ", ") + k.name + (set ? " set" : " missing") + (req ? "" : " (optional)");
      if(!set && req) miss += (miss.empty() ? "" : ", ") + k.name;
    }
    std::string rec = p.keys.empty() ? std::string() : p.keys.front().record;
    std::string tail = "keys: " + ks + " in " + env.where + (rec.empty() ? "" : " (key store record " + rec + ")") + "; probe: off (no network)";
    std::string id = "key:" + p.name, nm = "broker key " + p.name;
    if(users.empty()) c.add(11, id, nm, "SKIP", "no " + p.mode + " core names " + p.broker + "; " + tail, "system");
    else
      c.add(11, id, nm, miss.empty() ? "PASS" : "FAIL",
            p.title + ": used by " + users.front() + (users.size() > 1 ? " and " + std::to_string(users.size() - 1) + " more" : "") + "; " +
                (miss.empty() ? "" : "missing " + miss + "; ") + tail,
            sc);
  }
  // the AI command-line tool: its own login (no API key: the manager hands none to it)
  if(!c.login_done) {
    c.login = c.o.ai_login_probe ? c.o.ai_login_probe() : ai_login(c.o.ai_cli, c.cfg.ai_timeout_sec);
    c.login_done = true;
  }
  // A159: scoped as check 4 (ai_login): only the cores that call the AI CLI are held by it. Unscoped ("system") it
  // held the PROD rules core all day on 12/21 for a dev AI core's missing AI CLI.
  std::vector<std::string> ai_users;
  bool prod_ai = false;
  for(const CoreInfo &x : cores)
    if(x.good && x.cfg.enabled && x.cfg.model == ModelType::AiTrader && x.cfg.ai.backend == AiBackend::Live) {
      ai_users.push_back(x.name);
      if(x.name == c.prod) prod_ai = true;
    }
  bool ai_used = !ai_users.empty();
  c.add(11, "key:ai", "AI Trader tool", c.login.ok ? "PASS" : (ai_used ? "FAIL" : "WARN"),
        "the AI vendor vian AI CLI login (no API key variable): " + c.login.reason,
        prod_ai ? "prod" : (ai_used ? "dev:" + ai_users.front() : "system"));
  // ssh keys: existence and permissions only (never opened)
  J rj;
  bool repl_on = read_json((fs::path(c.o.prod_data) / "etc/replication.json").string(), rj) && rj.is_object() && rj.value("enabled", false) == true;
  std::set<std::string> seen;
  for(const SshKey &k : c.cfg.ssh_keys) {
    seen.insert(k.used_by);
    bool needed = k.used_by == "backup_node" ? repl_on : false;   // the site upload key: optional (OSA_UPLOAD_KEY in etc/upload.env is what the upload uses)
    std::string id = "ssh:" + k.name, nm = "ssh " + k.name;
    if(k.used_by == "backup_node" && !repl_on) {
      c.add(11, id, nm, "SKIP", "replication off", "system");
      continue;
    }
    if(k.path.empty()) {
      c.add(11, id, nm, needed ? "FAIL" : "SKIP", "no path in etc/ready.json" + std::string(needed ? "" : " (the site upload reads its key from etc/upload.env)"), "system");
      continue;
    }
    std::string p = expand_home(k.path);
    struct stat st;
    if(::stat(p.c_str(), &st) != 0) {
      c.add(11, id, nm, needed ? "FAIL" : "WARN", "key file missing (" + k.path + ")", "system");
    } else if(st.st_mode & 077) {
      char b[16];
      std::snprintf(b, sizeof b, "%o", static_cast<unsigned>(st.st_mode & 0777));
      c.add(11, id, nm, needed ? "FAIL" : "WARN", std::string("key file mode ") + b + ", want 600 (" + k.path + ")", "system");
    } else {
      c.add(11, id, nm, "PASS", "key file present, mode 600 (" + k.path + "; not opened)", "system");
    }
  }
  if(!seen.count("backup_node")) c.add(11, "ssh:backup_node", "ssh backup_node", "SKIP", repl_on ? "no backup node key in etc/ready.json" : "replication off", "system");
  if(!seen.count("site_upload")) c.add(11, "ssh:site_upload", "ssh site_upload", "SKIP", "no site upload key in etc/ready.json (the upload reads its key from etc/upload.env)", "site");
}

// 12 the feeds owner
void check_feeds_owner(Ctx &c) {
  std::string why;
  c.owner = read_feeds_owner(c.o.prod_data, &why);
  std::vector<std::string> on;
  for(const auto &kv : c.job_enabled)
    for(const std::string &pre : c.cfg.fetcher_job_prefixes)
      if(kv.second && kv.first.rfind(pre, 0) == 0) on.push_back(kv.first);
  std::string list;
  for(const std::string &j : on) list += (list.empty() ? "" : ", ") + j;
  if(c.owner == "old_osa") {
    if(!on.empty()) c.add(12, "feeds_owner", "feeds owner", "FAIL", "old_osa owns the feeds but osa_prod fetcher jobs are enabled (" + list + "): that duplicates the feeds", "system");
    else if(!why.empty()) c.add(12, "feeds_owner", "feeds owner", "WARN", why + "; no osa_prod fetcher job enabled", "system");
    else c.add(12, "feeds_owner", "feeds owner", "PASS", "old_osa owns the feeds; no osa_prod fetcher job is enabled", "system");
    c.probes_allowed = false;
    c.probes_why = c.cfg.live_probes ? "live_probes is set in etc/ready.json but the old OSA owns the feeds" : "feeds owner old_osa";
  } else {
    c.add(12, "feeds_owner", "feeds owner", "PASS", "osa_prod owns the feeds; " + std::to_string(on.size()) + " osa_prod fetcher jobs enabled", "system");
    c.probes_allowed = c.cfg.live_probes;
    c.probes_why = c.cfg.live_probes ? "" : "live_probes off in etc/ready.json";
  }
}

// 13 the /stocks files: osa_prod's staging export; before the switch also the old OSA's (read only, for comparison)
void check_site(Ctx &c) {
  auto je = c.job_enabled.find("site_export");
  bool osa_publishes = je != c.job_enabled.end() && je->second;
  std::string staging = (fs::path(c.o.prod_data) / "website/staging/ocacore").string();
  for(ReadyRow &r : site_rows(staging, site_export_files(), c.o.now, osa_publishes, c.cfg)) c.rows.push_back(r);
  if(!osa_publishes) {
    for(ReadyRow r : site_rows((fs::path(c.o.osa_data) / "ocacore").string(), {"osa_cores.json"}, c.o.now, false, c.cfg)) {
      r.id = "site_old_osa";
      r.name = "site the old OSA osa_cores.json";
      r.reason = "old_osa's export (read only, for comparison): " + r.reason;
      size_t at = r.reason.find(" (before the switch");
      if(at != std::string::npos) r.reason.erase(at);
      c.rows.push_back(r);
    }
  }
}

}  // namespace

// 16 today's feed probe file (the probe makes the live calls; this only reads its file)
ReadyRow feed_probe_row(const std::string &prod_data, Ts now, const std::string &owner, bool job_on, const ReadyConfig &cfg) {
  ReadyRow r("system");
  r.check = 16;
  r.id = "feed_probe";
  r.name = "feed probe";
  cal::EtTime et = cal::to_et(now);
  std::string day = cal::iso(et.date);
  auto set = [&](const std::string &st, const std::string &why) {
    r.status = st;
    r.reason = why;
    return r;
  };
  if(owner != "osa") return set("SKIP", "feeds owner " + owner + ": osa_prod's feed probe runs after the takeover (one poller per provider)");
  if(!cal::is_trading_day(et.date)) return set("SKIP", day + " is not a trading day (the probe runs on trading days)");
  bool due = et.minute >= cfg.feed_probe_due;
  std::string bad = due ? "FAIL" : "WARN";
  std::string when = due ? "" : " (before " + cal::hhmm(cfg.feed_probe_due) + ": the first run is not due yet)";
  std::string f = (fs::path(prod_data) / "var" / "ready" / ("feed_probe_" + day + ".json")).string();
  J j;
  if(!read_json(f, j) || !j.is_object() || j.value("schema", "") != "feed_probe/1")
    return set(bad, "no feed probe for " + day + " (var/ready/feed_probe_" + day + ".json; osa_services providers check --probe" +
                        (job_on ? ", job feed_probe" : "; the job feed_probe is OFF") + ")" + when);
  if(j.value("held", false)) return set(bad, "the probe was held: " + j.value("held_reason", "") + when);
  Ts ts = j.value("ts", static_cast<Ts>(0));
  cal::EtTime pt = cal::to_et(ts);
  if(cal::iso(pt.date) != day || pt.minute < cfg.feed_probe_after)
    return set(bad, "the newest probe ran " + cal::et_iso(ts) + ", before " + cal::hhmm(cfg.feed_probe_after) + " today" + when);
  const J c = j.value("counts", J::object());
  // A230: the FAILs of alert-only services (a row whose every chain is alert only, an alert-only chain) do not count
  auto alert_only = [&](const std::string &svc) {
    auto it = cfg.services.find(svc);
    return it != cfg.services.end() && it->second.alert_only;
  };
  auto row_alert_only = [&](const J &x) {
    const J cv = x.value("covers", J::array());
    if(!cv.is_array() || cv.empty()) return false;
    for(const J &k : cv) {
      std::string s = k.is_string() ? k.get<std::string>() : "";
      if(!alert_only(s.substr(0, s.find(':')))) return false;
    }
    return true;
  };
  const J sv = j.value("services", J::object());
  // A284: a failing feed whose every service another provider answered (level PASS or WARN) is backed up: a WARN
  auto row_backed = [&](const J &x) {
    const J cv = x.value("covers", J::array());
    if(!cv.is_array() || cv.empty()) return false;
    for(const J &k : cv) {
      std::string s = k.is_string() ? k.get<std::string>() : "";
      auto it = sv.find(s.substr(0, s.find(':')));
      if(it == sv.end() || !it->is_object()) return false;
      std::string lv = it->value("level", "");
      if(lv != "PASS" && lv != "WARN") return false;
    }
    return true;
  };
  int ao_rows = 0, ao_chains = 0, backed_rows = 0;
  std::string list, ao_list, backed_list;
  for(const J &x : j.value("rows", J::array()))
    if(x.value("status", "") == "FAIL") {
      if(row_alert_only(x)) ao_rows++, ao_list += (ao_list.empty() ? "" : ", ") + x.value("feed", "");
      else if(row_backed(x)) backed_rows++, backed_list += (backed_list.empty() ? "" : ", ") + x.value("feed", "");
      else list += (list.empty() ? "" : ", ") + x.value("feed", "");
    }
  for(auto it = sv.begin(); it != sv.end(); ++it)
    if(it.value().is_object() && it.value().value("level", "") == "FAIL") {
      if(alert_only(it.key())) ao_chains++, ao_list += (ao_list.empty() ? "" : ", ") + std::string("chain ") + it.key();
      else list += (list.empty() ? "" : ", ") + std::string("chain ") + it.key();
    }
  int row_fails = std::max(0, c.value("fail", 0) - ao_rows - backed_rows);
  int fails = row_fails + std::max(0, c.value("service_fail", 0) - ao_chains), warns = c.value("warn", 0), pass = c.value("pass", 0);
  std::string run = j.value("run", "");
  std::string at = run.size() == 4 ? run.substr(0, 2) + ":" + run.substr(2) : run;
  std::string ao_text = (ao_list.empty() ? "" : "; alert only (does not block): " + ao_list) +
                        (backed_list.empty() ? "" : "; failed but backed up (another provider answers its service): " + backed_list);
  if(fails || (j.value("verdict", "") == "FAIL" && ao_list.empty() && backed_list.empty())) {
    return set(bad, "the " + at + " probe has " + std::to_string(row_fails) + " FAIL" + (list.empty() ? "" : ": " + list) + ao_text + when);
  }
  if(warns || !ao_list.empty() || !backed_list.empty()) {
    std::string wl;
    for(const J &x : j.value("rows", J::array()))
      if(x.value("status", "") == "WARN") wl += (wl.empty() ? "" : ", ") + x.value("feed", "");
    return set("WARN", "the " + at + " probe: " + std::to_string(pass) + " PASS, " + std::to_string(warns) + " WARN" + (wl.empty() ? "" : " (" + wl + ")") +
                           ", 0 FAIL" + (backed_rows ? " (" + std::to_string(backed_rows) + " backed up)" : std::string()) + ao_text);
  }
  return set("PASS", "the " + at + " probe: " + std::to_string(pass) + " PASS, 0 FAIL (" + std::to_string(c.value("skip", 0)) + " SKIP)");
}

namespace {

// 15 the audit anchoring (docs/audit.md "Anchoring"): off = SKIP; never a FAIL (anchoring never stops trading)
// 17 the feeds registry (etc/feeds.json): which providers are no longer used, and no chain left without a paid one
void check_feeds(Ctx &c, const std::vector<CoreInfo> &cores) {
  data::FeedsRegistry reg = data::feeds_now(c.o.prod_data, c.o.repo);
  std::string off;
  int n = 0;
  for(const data::FeedEntry &e : reg.entries())
    if(!e.enabled) {
      n++;
      off += (off.empty() ? "" : "; ") + e.id() + " (" + e.reason + ", since " + e.changed + ")";
    }
  std::string head = std::to_string(reg.entries().size()) + " providers, " + std::to_string(n) + " disabled" + (off.empty() ? "" : ": " + off);
  if(!reg.error().empty()) c.add(17, "feeds", "feeds registry", "WARN", reg.error() + "; " + head, "system");
  else c.add(17, "feeds", "feeds registry", "PASS", head, "system");
  data::ProvidersConfig pc;
  std::vector<std::string> errs;
  if(!data::load_providers_file(data::providers_path(c.o.prod_data, c.o.repo), pc, errs)) return;   // check 3 / the services report it
  bool prod_core = std::any_of(cores.begin(), cores.end(), [](const CoreInfo &x) { return x.file_ok && x.file_cfg.run_mode != RunMode::Virtual; });
  for(const data::PaidGap &g : data::paid_gaps(pc, reg)) {
    std::string id = "feeds_paid:" + g.chain, nm = "paid feeds " + g.chain;
    if(g.stack == "broker") c.add(17, id, nm, prod_core ? "FAIL" : "DISABLED", g.text() + (prod_core ? " while a paper / live core needs one" : ""), "system");
    else if(g.free_left) c.add(17, id, nm, "FAIL", g.text() + " (owner rule: the paid providers are the primary data)", "system");
    else c.add(17, id, nm, "DISABLED", g.text(), "system");
  }
}

void check_audit_anchor(Ctx &c) {
  audit::AnchorConfig a;
  std::string why;
  if(!audit::read_anchor_config(c.o.prod_data, a, &why)) {
    c.add(15, "audit_anchor", "audit anchoring", "WARN", why, "system");
    return;
  }
  if(!a.on()) {
    c.add(15, "audit_anchor", "audit anchoring", "SKIP", a.present ? "anchoring off (enabled false)" : "anchoring off (no etc/audit_anchor.json)", "system");
    return;
  }
  std::vector<std::string> warn;
  if(a.ots && audit::find_on_path(a.ots_command).empty())
    warn.push_back("the OpenTimestamps client '" + a.ots_command + "' is not installed");
  std::error_code ec;
  if(a.git && !a.signing_key.empty() && !fs::exists(a.signing_key, ec)) warn.push_back("the git signing key " + a.signing_key + " is missing");
  if(a.git && !fs::exists(fs::path(a.git_repo) / ".git", ec)) warn.push_back(a.git_repo + " is not a git repository");
  auto je = c.job_enabled.find("audit_anchor");
  if(je == c.job_enabled.end() || !je->second) warn.push_back("the job audit_anchor is off");
  J st;
  if(read_json(audit::anchor_status_path(c.o.prod_data), st) && st.contains("days") && st["days"].is_object()) {
    std::string failed;
    for(auto it = st["days"].begin(); it != st["days"].end(); ++it) {
      const J ms = it.value().value("methods", J::object());
      for(auto m = ms.begin(); m != ms.end(); ++m)
        if(m.value().value("status", "") == "failed" && failed.empty()) failed = it.key() + " " + m.key() + ": " + m.value().value("error", "");
    }
    if(!failed.empty()) warn.push_back("a failed anchor: " + failed);
  }
  std::string methods = std::string(a.ots ? "opentimestamps " : "") + (a.site ? "site " : "") + (a.git ? "git " : "");
  methods.pop_back();
  if(warn.empty()) c.add(15, "audit_anchor", "audit anchoring", "PASS", "on: " + methods, "system");
  else c.add(15, "audit_anchor", "audit anchoring", "WARN", warn.front() + (warn.size() > 1 ? " (+" + std::to_string(warn.size() - 1) + " more)" : ""), "system");
}

}  // namespace

J run_ready(const ReadyOptions &o) {
  Ctx c(o);
  c.et = cal::to_et(o.now);
  c.day = cal::iso(c.et.date);
  c.yday = prev_trading_day(c.et.date);
  // the config
  std::string cpath = ready_config_path(o.prod_data, o.repo);
  {
    J j;
    std::string why;
    std::vector<std::string> errs;
    if(!read_json(cpath, j, &why)) c.add(0, "config", "config", "FAIL", "no readable " + cpath + (why.empty() ? "" : ": " + why) + " (defaults used, no provider listed)", "system");
    else if(!load_ready_config(j, c.cfg, errs)) c.add(0, "config", "config", "FAIL", cpath + " refused: " + errs.front() + " (defaults used)", "system");
  }
  // the manager's job list ($OSA_PROD_DATA/etc/jobs.json)
  {
    J j;
    std::string why;
    std::vector<JobSpec> jobs;
    std::vector<std::string> errs;
    std::string jp = (fs::path(o.prod_data) / "etc/jobs.json").string();
    if(!read_json(jp, j, &why)) c.jobs_why = "etc/jobs.json not readable" + (why.empty() ? "" : ": " + why);
    else if(!load_jobs(j, jobs, errs)) c.jobs_why = "etc/jobs.json refused: " + (errs.empty() ? std::string("?") : errs.front());
    else {
      c.jobs_ok = true;
      for(const JobSpec &s : jobs) c.job_enabled[s.name] = s.enabled;
    }
  }
  std::vector<CoreInfo> cores = load_cores(o.prod_data, c.prod);
  ProcEnv env = manager_env(o), self = self_env("");
  check_feeds_owner(c);   // first: it decides whether a provider probe may run
  if(!c.want("feeds_owner"))
    c.rows.erase(std::remove_if(c.rows.begin(), c.rows.end(), [](const ReadyRow &r) { return r.id == "feeds_owner"; }), c.rows.end());
  if(c.want("cores")) check_cores(c, cores);
  if(c.want("regime")) check_regime(c, cores);
  if(c.want("inputs")) check_inputs(c, cores);
  if(c.want("ai_login")) check_ai_login(c, cores);
  if(c.want("scorecard")) check_scorecard(c, cores);
  if(c.want("memory")) check_memory(c);
  if(c.want("disk")) check_disk(c);
  if(c.want("manager")) check_manager(c);
  if(c.want("replication")) check_replication(c);
  if(c.want("live")) check_live(c, cores, env);
  if(c.want("keys")) check_keys(c, cores, env, self);
  if(c.want("site")) check_site(c);
  if(c.want("site_pages"))   // check 14: the live pages (ready_site.cpp); the one network read here
    for(ReadyRow &r : site_page_rows(c.cfg.site_pages, o)) c.rows.push_back(r);
  if(c.want("audit_anchor")) check_audit_anchor(c);
  if(c.want("feed_probe")) {
    auto je = c.job_enabled.find("feed_probe");
    c.rows.push_back(feed_probe_row(o.prod_data, o.now, c.owner, je != c.job_enabled.end() && je->second, c.cfg));
  }
  if(c.want("feeds")) check_feeds(c, cores);
  std::stable_sort(c.rows.begin(), c.rows.end(), [](const ReadyRow &a, const ReadyRow &b) { return a.check < b.check; });
  int np = 0, nw = 0, nf = 0, ns = 0, nd = 0;
  bool blocks = false;
  J rows = J::array();
  for(const ReadyRow &r : c.rows) {
    if(r.status == "PASS") np++;
    else if(r.status == "WARN") nw++;
    else if(r.status == "FAIL") nf++;
    else if(r.status == "DISABLED") nd++;
    else ns++;
    if(r.blocks()) blocks = true;
    rows.push_back(r.to_json());
  }
  char run[24];
  std::snprintf(run, sizeof run, "%02d%02d", c.et.minute / 60, c.et.minute % 60);
  return J{{"schema", "ready/1"},
           {"day", c.day},
           {"run", run},
           {"time", cal::et_iso(o.now)},
           {"ts", o.now},
           {"production", c.prod},
           {"verdict", nf ? "FAIL" : nw ? "WARN" : "PASS"},
           {"blocks_prod", blocks},
           {"counts", J{{"pass", np}, {"warn", nw}, {"fail", nf}, {"skip", ns}, {"disabled", nd}}},
           {"feeds_owner", c.owner},
           {"probes", J{{"data", c.probes_allowed ? "on" : "off: " + c.probes_why},
                        {"broker", "off: broker probes off"}}},
           {"config", cpath},
           {"checks", rows}};
}

std::string render_ready_text(const J &r) {
  std::ostringstream os;
  os << "osa ready " << r.value("time", "") << " (production " << r.value("production", "") << ", feeds owner " << r.value("feeds_owner", "") << ")\n";
  for(const J &x : r.value("checks", J::array())) {
    char b[16];
    std::snprintf(b, sizeof b, "%-4s %2d ", x.value("status", "").c_str(), x.value("check", 0));
    std::string sc = x.value("scope", "system");
    os << b << x.value("name", "") << ": " << x.value("reason", "") << (sc == "system" ? "" : " [" + sc + "]") << "\n";
  }
  const J c = r.value("counts", J::object());
  os << "== " << r.value("verdict", "") << ": " << c.value("pass", 0) << " pass, " << c.value("warn", 0) << " warn, " << c.value("fail", 0)
     << " fail, " << c.value("skip", 0) << " skip"
     << (c.value("disabled", 0) ? ", " + std::to_string(c.value("disabled", 0)) + " disabled" : std::string()) << (r.value("blocks_prod", false) ? "; the PROD core opens no new entries today (D23)" : "") << "\n";
  return os.str();
}

bool write_ready(const std::string &prod_data, const J &run, std::string *why) {
  fs::path dir = fs::path(prod_data) / "var" / "ready";
  std::error_code ec;
  fs::create_directories(dir, ec);
  std::string text = run.dump(1) + "\n";
  std::string day = run.value("day", ""), hm = run.value("run", "");
  if(!atomic_write((dir / (day + "_" + hm + ".json")).string(), text, why)) return false;
  if(!atomic_write((dir / "latest.json").string(), text, why)) return false;
  // A284: every FAIL alerts (an error line for the owner); no check holds any core's entries
  std::string fails;
  for(const J &x : run.value("checks", J::array()))
    if(x.value("status", "") == "FAIL" && x.value("scope", "") != "site") fails += (fails.empty() ? "" : ", ") + x.value("name", "");
  if(!fails.empty()) {
    HealthSettings hs;
    J hj;
    std::vector<std::string> errs;
    if(read_json((fs::path(prod_data) / "etc/health.json").string(), hj)) load_health(hj, hs, errs);
    AlertLog alerts((fs::path(prod_data) / "var" / "alerts.jsonl").string(), hs.alert_daily_cap);
    alerts.raise("ready_fail:" + day, "error",
                 "readiness " + hm.substr(0, 2) + ":" + hm.substr(2) + " FAIL: " + fails + " (alert only: every core keeps trading)",
                 run.value("ts", static_cast<Ts>(0)));
  }
  return true;
}

}  // namespace osa
