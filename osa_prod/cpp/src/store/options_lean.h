// SPDX-License-Identifier: GPL-3.0-or-later
// options_lean.h: a per-ticker options lean read from the files OOA (the options project) already writes and OSA
// already reads (CHANGELOG A44, docs/osa_inputs.md "Options lean"). One module, files only: no fetch, no request
// file, no write anywhere outside osa_prod's own day folder.
//
// Inputs (read only):
//   <ooa feed>/activity/<YYYY-MM-DD ET>/<SYM>.json   OOA's unusual options activity of the ticker, schema
//       ooa_options_activity/1: "epoch" (UTC s of the write), "near_call_volume" / "near_put_volume" (contracts
//       expiring within 7 days), "call_volume" / "put_volume", "flags" (heavy_call_volume, heavy_put_volume,
//       call_buying_at_ask, put_buying_at_ask, otm_call_buying, near_expiry_calls, near_expiry_puts,
//       volume_over_open_interest). <ooa feed> = $OSA_OOA_DATA/feed/options (OOA's shared options folder).
//   <osa data>/market/inputs/inputs.json             the old OSA's profile table (the same file OOA reads for short
//       interest): symbols.<SYM>.shortPercentOfFloat (a fraction), shortRatio (days to cover), "updated".
//
// Per ticker: the near-expiry call / put volume and their ratio, the activity flags, the short interest, and a
// lean label by one rule (lean_label):
//   bullish flags: heavy_call_volume, call_buying_at_ask, otm_call_buying, near_expiry_calls
//   bearish flags: heavy_put_volume, put_buying_at_ask, near_expiry_puts
//   net = bullish flags - bearish flags; bullish when net >= 2, bearish when net <= -2, else neutral.
//   volume_over_open_interest and the short interest are reported, never part of the label.
// The lean is "absent" (with why) when the feed folder is not set, the ticker's file is missing, unreadable, of
// another schema, or older than OPTIONS_LEAN_MAX_AGE_SEC at the time asked. Absent never blocks a trade (AGENTS
// rule 11): the filter (`options_lean_filter`) refuses only an entry against a present lean.
#ifndef OSA_OPTIONS_LEAN_H
#define OSA_OPTIONS_LEAN_H

#include <map>
#include <set>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa {

constexpr int OPTIONS_LEAN_MAX_AGE_SEC = 900;   // OOA writes a polled ticker every few seconds; 15 minutes = stale

struct OptionsLean {
  std::string lean = "absent";        // bullish | bearish | neutral | absent
  std::string why;                    // absent: the reason; else how the label was reached
  long long near_call_volume = 0, near_put_volume = 0, call_volume = 0, put_volume = 0;
  double near_call_put_ratio = 0;     // near calls / near puts (99 when puts are 0 and calls are not; 0: none)
  std::vector<std::string> flags;
  J short_interest;                   // {short_pct_of_float, days_to_cover, as_of} or null (not known)
  long long age_sec = -1;             // the activity file's age when read (-1: none)
  bool present() const { return lean != "absent"; }
  J to_json() const;
  static OptionsLean from_json(const J &j);
};

// The label rule above (pure): flags -> bullish | bearish | neutral, why says the counts
std::string lean_label(const std::vector<std::string> &flags, std::string *why = nullptr);
// Short interest of one symbol from the profile table (null when it has none)
J short_interest_of(const J &inputs, const std::string &sym);
// One read: the activity file of `sym` on the US Eastern day of `now` under `feed_dir`, the short interest from
// `osa_inputs` (the parsed inputs.json, null = none). Never throws; a failed read is an absent lean with why.
OptionsLean read_options_lean(const std::string &feed_dir, const J &osa_inputs, const std::string &sym, Ts now,
                              int max_age_sec = OPTIONS_LEAN_MAX_AGE_SEC);

// Where a Session / strategy gets a ticker's lean. One answer per (symbol, minute): a restart's replay gets the same.
class OptionsLeanSource {
public:
  virtual ~OptionsLeanSource() = default;
  virtual OptionsLean get(const std::string &sym, Ts now) = 0;
  // A200: the manager's cycle, at the wall time `wall`: the activity files of these symbols are read when they
  // change and each reading kept with its epoch (a source that keeps none ignores it)
  virtual void poll(const std::set<std::string> &, Ts) {}
};

// The live source: OOA's feed folder and the old OSA's profile table (re-read when its mtime changes). record: a JSON
// lines file each first read of a (symbol, minute) is appended to ({"type": "options_lean", "t", "symbol", "lean"});
// the reads already in it (a restart) are answered from it, so a replay sees what the first run saw.
class FileOptionsLeanSource : public OptionsLeanSource {
public:
  FileOptionsLeanSource(std::string feed_dir, std::string osa_inputs_path, std::string record = "");
  // Without poll(): the file as it is now, refused when its epoch is over 60 s after `now` (as before A200). After a
  // poll(): the newest reading whose epoch is at or before `now` (ocacore_sim finding 5: the manager trades a
  // minute lag_sec after it ends, so the file read then was written after the minute, refused as "from the future",
  // and the lean was always absent on the live path; a wider window would let a minute see its future instead).
  OptionsLean get(const std::string &sym, Ts now) override;
  void poll(const std::set<std::string> &syms, Ts wall) override;

private:
  std::string feed_, inputs_path_, record_;
  J inputs_;
  long long inputs_mtime_ = -1;
  std::map<std::pair<std::string, Ts>, OptionsLean> seen_;
  bool polled_ = false;
  struct Reading {
    Ts epoch;
    OptionsLean lean;
  };
  std::map<std::string, std::vector<Reading>> history_;   // by symbol, oldest first (the last 400 kept)
  std::map<std::string, long long> file_mtime_;           // the activity file's mtime at its last poll
  void reload_inputs();
};

// Fixed answers (tests, and replays of recorded days): sym -> lean; any other symbol is absent
class FixedOptionsLeanSource : public OptionsLeanSource {
public:
  explicit FixedOptionsLeanSource(std::map<std::string, OptionsLean> m = {}) : m_(std::move(m)) {}
  OptionsLean get(const std::string &sym, Ts) override;
  std::map<std::string, OptionsLean> m_;
};

}  // namespace osa

#endif
