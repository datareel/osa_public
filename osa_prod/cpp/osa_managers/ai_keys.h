// ai_keys.h - the AI agents' API keys inside a manager (12/11/2026 decision D3, review 12/10 PI2-3).
//
// automate/osa_ai_keys.sh loads ANTHROPIC_API_KEY / GEMINI_API_KEY from the encrypted secrets store into NON-exported
// shell variables and hands them to the manager program over a private pipe (osa_ai_keys_exec: the fd number in
// OSA_AI_KEYS_FD, "NAME=value" lines). take(), first thing in main(), reads that pipe, closes it, and also takes the
// same names out of this process's environment (a key exported by hand or by an older wrapper), so no child the
// manager starts inherits a key: the SIP runs, the trader, the uploads, std::system / popen helpers. inject() then
// hands the one key an agent job needs to that job only (Spawn::env_set): the ai_trader trade plan
// (osa_core_agent.sh), the hold cores' agent points (osa_hold_trader.sh agent), a dev core's own manager (it holds the
// key the same way). The key gates ask present(). No function here prints or logs a value.

#pragma once

#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>

#include "mgr_core.h"

namespace osam {
namespace aikeys {

// the names osa_ai_keys.sh loads (automate/drsecrets.sh groups anthropic, gemini)
inline const char *const DEFAULT_NAMES[] = {"ANTHROPIC_API_KEY", "GEMINI_API_KEY"};

inline std::map<std::string, std::string> &held() {
  static std::map<std::string, std::string> keys;
  return keys;
}

inline bool key_name(const std::string &n) {
  static const std::string suf = "_API_KEY";
  if (n.size() <= suf.size() || n.compare(n.size() - suf.size(), suf.size(), suf) != 0) return false;
  for (char c : n)
    if (!((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_')) return false;
  return true;
}

inline bool blank(const std::string &v) { return v.find_first_not_of(" \t\r\n") == std::string::npos; }

// reads the private pipe (OSA_AI_KEYS_FD) and takes the AI key names out of the environment; once, before any child
inline void take() {
  if (const char *f = std::getenv("OSA_AI_KEYS_FD")) {
    char *end = nullptr;
    long fd = std::strtol(f, &end, 10);
    unsetenv("OSA_AI_KEYS_FD");
    if (end && *end == '\0' && fd > 2 && fd < 1024) {
      std::string data;
      char buf[4096];
      for (;;) {
        ssize_t n = ::read(static_cast<int>(fd), buf, sizeof buf);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) break;
        data.append(buf, static_cast<size_t>(n));
      }
      ::close(static_cast<int>(fd));
      size_t at = 0;
      while (at < data.size()) {
        size_t nl = data.find('\n', at);
        std::string line = data.substr(at, nl == std::string::npos ? std::string::npos : nl - at);
        at = nl == std::string::npos ? data.size() : nl + 1;
        size_t eq = line.find('=');
        if (eq == std::string::npos) continue;
        std::string name = line.substr(0, eq), value = line.substr(eq + 1);
        if (key_name(name) && !blank(value)) held()[name] = value;
      }
      std::fill(data.begin(), data.end(), '\0');
    }
  }
  for (const char *n : DEFAULT_NAMES) {
    if (const char *v = std::getenv(n))
      if (!held().count(n) && !blank(v)) held()[n] = v;
    unsetenv(n);
  }
  for (auto &kv : held()) unsetenv(kv.first.c_str());
}

// the key, from what take() holds (else this process's environment: a test or a hand run without the wrapper)
inline std::string get(const std::string &name) {
  auto it = held().find(name);
  if (it != held().end()) return it->second;
  const char *v = std::getenv(name.c_str());
  return v ? std::string(v) : std::string();
}
inline bool present(const std::string &name) { return !blank(get(name)); }

// the key an agent config needs ("" = none: the agent off, or the logged-in CLI); the same rule as the key gates
// (cores.h key_gate, sip_manager.cpp agent_key_gate) and the runner (agent_runner.h run_command / api backend)
inline std::string agent_key_name(const json &agent) {
  if (!agent.is_object() || !truthy(agent.value("enabled", json(false)))) return "";
  if (agent.value("auth", json("api_key")) == json("cli") && agent.value("backend", json("claude_code")) != json("api"))
    return "";
  json ke = agent.value("key_env", json(""));
  return ke.is_string() && !ke.get<std::string>().empty() ? ke.get<std::string>() : std::string("ANTHROPIC_API_KEY");
}

// hands that one key to that one child (nothing when it needs none or none is held)
inline bool inject(Spawn &s, const std::string &name) {
  if (name.empty() || !key_name(name)) return false;
  std::string v = get(name);
  if (blank(v)) return false;
  s.env_set[name] = v;
  return true;
}

}  // namespace aikeys
}  // namespace osam
