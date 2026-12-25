// SPDX-License-Identifier: GPL-3.0-or-later
// ticker_cap.h: the per-ticker exposure cap across cores (CHANGELOG A73, docs/ticker_cap.md). One file,
// etc/ticker_cap.json ($OSA_PROD_DATA/etc/ticker_cap.json, else the repo's reviewed copy), re-read every manager cycle:
//   mode                    off | shadow | enforce (default shadow)
//   max_dollars_per_ticker  the dollars all cores may have in one ticker (held cost + working entries + this
//                           entry; 0 = no dollar cap)
//   max_cores_per_ticker    how many cores may be in one ticker at once (0 = no core cap)
// A new entry (a buy or a short sale) of a rules day core is checked against what the OTHER cores of the manager
// hold or have working in that ticker right now, plus its own. Over a cap: shadow writes one "ticker_cap" decision
// per symbol (filter shadow_would_refuse) and the order goes ahead unchanged; enforce refuses it ("ticker_cap: ...").
// Exits are never checked. AI cores (ai_trader, hold_ai) set their own risk (owner rule): the cap never checks their
// entries, and what they hold does not count toward the cap of the rules cores (A192: each group on its own). The
// rules hold cores (tam / fam) count as holders for the rules cores (their open positions' cost); their own buys are
// not checked in this build.
// A restart replays the day: the first answer for (symbol, minute) is kept in the core's inputs.jsonl and a replay
// answers from it, so a replay sees what the first run saw.
#ifndef OSA_TICKER_CAP_H
#define OSA_TICKER_CAP_H

#include <cstdint>
#include <functional>
#include <map>
#include <set>
#include <string>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa {

enum class TickerCapMode { Off, Shadow, Enforce };
const char *ticker_cap_mode_name(TickerCapMode m);

struct TickerCapSettings {
  TickerCapMode mode = TickerCapMode::Shadow;
  double max_dollars_per_ticker = 16500;
  int max_cores_per_ticker = 2;
};
bool load_ticker_cap(const J &j, TickerCapSettings &s, std::vector<std::string> &errors);
J ticker_cap_json(const TickerCapSettings &s);
// $OSA_PROD_DATA/etc/ticker_cap.json when there, else <repo>/etc/ticker_cap.json
std::string ticker_cap_path(const std::string &prod_data, const std::string &repo);

// Re-read when the text changes; a bad file keeps the last good settings (error() says why); no file = defaults
class TickerCapFile {
public:
  explicit TickerCapFile(std::string path) : path_(std::move(path)) {}
  bool reload(TickerCapSettings &s);
  const std::string &error() const { return error_; }
  const std::string &path() const { return path_; }

private:
  std::string path_, error_, seen_ = "\x01";   // "\x01": never read
};

// What the other cores have in one ticker
struct TickerHolders {
  Money dollars = 0;                // held cost + working entry orders
  std::vector<std::string> cores;   // the cores with shares or a working entry in it
  J to_json() const;
  static TickerHolders from_json(const J &j);
};

// One holder's exposure in a ticker (a callback per core: the manager's sessions and hold books)
using ExposureFn = std::function<Money(const std::string &symbol)>;

// The cores' exposures, shared by the cores of one manager
class TickerExposure {
public:
  void set(const std::string &core, ExposureFn fn) { m_[core] = std::move(fn); }
  // A192: the core's group (AI: ai_trader, hold_ai; else rules). A core counts only toward the cap of the cores of
  // its own group (owner 12/21: the AI cores and the rules cores each run on their own). Unset: rules
  void set_ai(const std::string &core, bool ai) { ai_[core] = ai; }
  void clear() {
    m_.clear();
    ai_.clear();
  }
  // the cores other than `core`, of its group, with exposure in `symbol`
  TickerHolders others(const std::string &symbol, const std::string &core) const;

private:
  bool is_ai(const std::string &core) const {
    auto it = ai_.find(core);
    return it != ai_.end() && it->second;
  }
  std::map<std::string, ExposureFn> m_;
  std::map<std::string, bool> ai_;
};

// What one core's session asks (the manager's answer, kept for a replay)
class TickerCapSource {
public:
  virtual ~TickerCapSource() = default;
  virtual const TickerCapSettings &settings() const = 0;
  virtual TickerHolders others(const std::string &symbol, Ts now) = 0;
};

// The manager's source for one core: answers from the shared book; record: the core's inputs.jsonl (each first
// answer for (symbol, now) appended as {"type": "ticker_cap", "t", "symbol", "others"}; the ones already in it
// answer a replay). settings: the manager's settings (not owned, read at each check)
class BookTickerCap : public TickerCapSource {
public:
  BookTickerCap(const TickerExposure *book, const TickerCapSettings *settings, std::string core, std::string record = "");
  const TickerCapSettings &settings() const override { return *settings_; }
  TickerHolders others(const std::string &symbol, Ts now) override;

private:
  const TickerExposure *book_;
  const TickerCapSettings *settings_;
  std::string core_, record_;
  std::map<std::pair<std::string, Ts>, TickerHolders> seen_;
};

// Fixed answers (tests): symbol -> the other cores' exposure
class FixedTickerCap : public TickerCapSource {
public:
  TickerCapSettings s;
  std::map<std::string, TickerHolders> m;
  const TickerCapSettings &settings() const override { return s; }
  TickerHolders others(const std::string &symbol, Ts) override {
    auto it = m.find(symbol);
    return it == m.end() ? TickerHolders() : it->second;
  }
};

// The check itself: "" when within the caps, else why it is over (own = this core's exposure in the ticker
// before this entry, add = this entry's dollars)
std::string ticker_cap_over(const TickerCapSettings &s, const TickerHolders &others, Money own, Money add);

}  // namespace osa

#endif
