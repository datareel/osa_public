// SPDX-License-Identifier: GPL-3.0-or-later
// core_host.h: the cores of a data root and their configs. A core's config is picked up on the next model cycle,
// never by a restart (the SIP, TAM and FAM managers alike): at the start of every cycle the host calls
// begin_cycle(), which reads each $OSA_PROD_DATA/cores/<name>/core.json and compares its content hash with the one
// last seen (the mtime is recorded too, but the hash decides: an edit inside one clock tick keeps the mtime).
//   changed + valid    the new config is swapped in for this cycle; every changed key (old, new) is logged
//   changed + invalid  the core keeps its last good config; the reason is logged and shown in its status
//   enabled / disabled / added / removed   applied the same way, on the next cycle
// Every applied change and every refusal goes to cores/<name>/var/config_journal.jsonl, and the core's state to
// cores/<name>/var/status.json (config_ok, config_error, hash, applied_at). The runner also writes each applied
// change into the day's journal.jsonl. Modeled on ooa_prod CoreHost::rescan (which runs every 5 s or on SIGHUP).
// See docs/core_settings.md.
#ifndef OSA_CORE_HOST_H
#define OSA_CORE_HOST_H

#include <atomic>
#include <cstdint>
#include <functional>
#include <map>
#include <string>
#include <vector>

#include <ctime>

#include "settings.h"
#include "types.h"

namespace osa {

struct CoreState {
  CoreConfig cfg;            // the last good config (the one in use)
  J json;                    // that file, parsed (for the key-by-key change log)
  std::uint64_t good_hash = 0;
  bool good = false;         // a good config was ever loaded
  std::uint64_t seen_hash = 0;   // the file as last read (good or refused)
  long long mtime_ns = 0;
  std::string refused;       // why the current file is refused ("" = the file in use is the current file)
  std::string applied_at;    // ET time the config in use was applied
};

// The changed keys between two core.json files, flattened ("settings.max_shares"): [{key, old, new}], sorted
J config_diff(const J &old_file, const J &new_file);
std::uint64_t content_hash(const std::string &text);   // FNV-1a 64

class CoreHost {
public:
  struct Change {
    std::string core, action, detail;   // action: started | updated | refused | stopped | disabled
    J changes = J::array();             // [{key, old, new}] for started/updated/stopped/disabled
  };
  // write_files: keep the config journal and status files under each core's var/ (tests may turn it off)
  explicit CoreHost(std::string root, bool write_files = true) : root_(std::move(root)), write_(write_files) {}
  // The start of a model cycle: pick up every changed core.json (now: the cycle's time, for the logs)
  std::vector<Change> begin_cycle(Ts now, const std::string &cycle = "");
  std::vector<Change> rescan() { return begin_cycle(static_cast<Ts>(::time(nullptr)), "rescan"); }
  const std::map<std::string, CoreState> &cores() const { return cores_; }
  const CoreState *core(const std::string &name) const;
  std::vector<std::string> running() const;   // enabled cores with a good config
  std::string production() const;             // cores/registry.json "production" ("" when none)
  std::string root() const { return root_; }

  // A210: a group manager (osa manager --group rules|ai) writes the config journal, the status file and the config
  // audit events of the cores it runs only; every core is still read (cores() stays the full map). Unset: every core.
  using Owner = std::function<bool(const std::string &, const CoreState &)>;
  void set_owner(Owner owner) { owner_ = std::move(owner); }
  bool owned(const std::string &name) const;

  static std::atomic<bool> &rescan_requested();   // set by SIGHUP (a cycle at once, in the manager)
  static void install_sighup();

private:
  void log(const std::string &name, const Change &c, Ts now, const std::string &cycle);
  void status(const std::string &name, Ts now);
  std::string root_;
  bool write_;
  std::map<std::string, CoreState> cores_;
  Owner owner_;
};

}  // namespace osa

#endif
