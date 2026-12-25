// SPDX-License-Identifier: GPL-3.0-or-later
// live_limits.h: what a core needs before it may run PROD (run_mode paper or live), and the hard ceilings it runs
// under. Owner rule: "Once moved to PROD the core can trade live so we cannot let it blow up the account" (rules and
// AI cores alike). Virtual is unchanged: no ceiling, no file, no switch.
//
// Files (all under the data root $OSA_PROD_DATA; none is ever written by osa_prod except the promotion records):
//   etc/live_limits.json    hand-edited by the owner (mode 600 suggested). Every ceiling must be there and above 0
//                           (live_limit_keys()), or no core runs PROD. A core's own settings can only tighten them:
//                           the effective value is the stricter (lower max, higher min_price). Modeled on the old OSA's
//                           <data>/etc/live_safety_limits.json and oca_prod's live_ceilings.
//   etc/live_switch.json    hand-set by the owner, never written by code: {"<core>": "live" | "paper" | "off"}. A
//                           missing file, core or value is off. The core trades at the lower of its run_mode and its
//                           switch (live + switch paper = paper).
//   cores/<name>/promotions/<YYYY-MM-DD>.json   written by `osa core promote <name>` after its checks pass. It does
//                           not turn anything on.
// A core runs PROD only with: run_mode paper|live in core.json + a promotion record + the switch on + every
// live_limits check. See docs/live_path.md.
#ifndef OSA_LIVE_LIMITS_H
#define OSA_LIVE_LIMITS_H

#include <string>
#include <vector>

#include "settings.h"

namespace osa {

struct LiveLimits {
  double max_position_dollars = 0;
  double max_total_exposure = 0;
  double max_risk_per_trade = 0;
  double max_daily_loss = 0;
  double max_drawdown_from_peak = 0;   // the core's day equity (realized + open at the last price) under its peak
  double min_price = 0;
  double max_price = 0;
  long long max_shares = 0;
  int max_open_positions = 0;
  int max_orders_per_minute = 0;       // every order sent on the broker account in 60 s (all cores)
  int max_orders_per_day = 0;          // entries sent on the broker account in the day (all cores)
};
const std::vector<std::string> &live_limit_keys();

std::string live_limits_path(const std::string &root);   // <root>/etc/live_limits.json
std::string live_switch_path(const std::string &root);   // <root>/etc/live_switch.json
// Every key required, a number above 0, min_price under max_price; unknown and credential-like keys refused.
bool load_live_limits(const std::string &path, LiveLimits &out, std::vector<std::string> &errors);

// What a PROD core runs under: its trade settings with every ceiling applied, and the account-level limits
struct ProdLimits {
  TradeSettings trade;
  double max_drawdown_from_peak = 0;
  int max_orders_per_minute = 0;
  int max_orders_per_day = 0;
};
ProdLimits effective_limits(const CoreConfig &cfg, const LiveLimits &l);
// The core settings that ask for more than a ceiling (they are capped; promote lists them): "key: core X > ceiling Y"
std::vector<std::string> over_ceiling(const CoreConfig &cfg, const LiveLimits &l);

enum class SwitchState { Off, Paper, Live };
const char *switch_name(SwitchState s);
// The owner's switch for a core (why: what was read, or why it counts as off)
SwitchState live_switch(const std::string &root, const std::string &core, std::string *why = nullptr);

std::string promotions_dir(const std::string &root, const std::string &core);   // <root>/cores/<core>/promotions
// The newest promotion record's day ("" when there is none)
std::string latest_promotion(const std::string &root, const std::string &core);

// The decision for one core config: may it run, and on what
struct ProdDecision {
  bool prod = false;          // run_mode paper / live
  bool refuse = false;        // PROD asked but a live_limits check fails: the core is not run (reason)
  bool use_broker = false;    // every gate passed: the broker adapter, at `mode`; else the VirtualBroker
  RunMode mode = RunMode::Virtual;
  std::string reason;
  ProdLimits limits;
};
ProdDecision prod_gate(const CoreConfig &cfg, const std::string &root);
// The broker network's PROD check (api_https.h NetGate::prod), asked before every HTTPS attempt: "" when the core,
// read from the files as they are now, runs PROD on its broker at exactly `want` (paper hosts need paper, live hosts
// need live: run_mode, live_limits, a promotion record and the switch, as prod_gate); else why not. Writes nothing.
std::string prod_net_check(const CoreConfig &cfg, const std::string &root, RunMode want);

// osa core promote: the checks, and (all passed) the dated record. Never touches the switch.
struct PromoteCheck {
  std::string name;
  bool ok = false;
  std::string detail;
  bool warn = false;      // passed, with a warning (printed WARN)
};
struct PromoteResult {
  bool ok = false;
  std::vector<PromoteCheck> checks;
  std::string record;     // the record written ("" when a check failed)
  J to_json() const;
};
// repo: the source tree (cpp/tests holds the model's tests); root: the data root (the core's core.json and etc/)
// The checks that need the day's market (the caller computes them: this library sits under the cores)
struct PromoteOptions {
  bool regime_known = false;     // false: no regime check (tests of the other checks)
  std::string market_regime;     // the day's label from market_regime() (bull / bear / neutral; "" unknown)
  std::string override_reason;   // --override: promote despite a regime mismatch; written in the record
};
// The core's declared regime: core.json top-level "regime" (bull | bear | neutral | any; absent: any). true when it
// matches the day's label ("any" matches every label, an unknown label matches only "any"). The hook for the shared
// regime_matches(); detail says why.
bool promote_regime_matches(const std::string &declared, const std::string &market, std::string &detail);
// The go-live gate record $OSA_PROD_DATA/cores/<core>/var/gate.json (written by the report builder: two red weeks in a
// row fail it). 1: passes, 0: no record yet (warn, not refused), -1: fails or unreadable (refused)
int promote_gate_state(const std::string &root, const std::string &core, std::string &detail);

PromoteResult promote_core(const std::string &repo, const std::string &root, const std::string &core, const std::string &day,
                           const std::string &now_iso, const PromoteOptions &opt = PromoteOptions());

}  // namespace osa

#endif
