// SPDX-License-Identifier: GPL-3.0-or-later
// regime_guard.h: the PROD regime guard (docs/reports.md "The PROD regime guard"). Every core declares the market
// it is built for in core.json (top-level "regime": bull | bear | neutral | any; default any). The current regime is
// the one regime function's answer for the day (cpp/src/cores/regime.h market_regime).
//   * The production core (cores/registry.json "production") is always held to its declared regime: when the day's
//     regime does not match, it opens no new entries (every model: rules, simple, AI); positions it holds are
//     managed to their exits. Logged in decisions.jsonl ("entry_guard") and alerted on the alert path.
//   * A dev core trades in every regime: its guard is a shadow record (decisions "entry_guard", mode shadow) unless
//     its core.json says regime_filter enforce.
//   * The simple_rules block's own long_regimes / short_regimes / regime_mode keep working inside the model; this
//     guard is a separate, outer check in the Session (EntryGuard) before the risk gate.
//   * An unknown regime (no closes to judge by) never holds entries back: a missing input is not a refusal by
//     itself (AGENTS.md 11). It is reported.
// The same regime_matches is the promote check's (osa core promote): refuse a core whose declared regime does not
// match the current one unless the owner overrides it with a logged reason.
#ifndef OSA_REGIME_GUARD_H
#define OSA_REGIME_GUARD_H

#include <string>
#include <vector>

#include "gate.h"
#include "regime.h"
#include "session.h"
#include "settings.h"

namespace osa {

// true when the core may trade (or be promoted) in this regime: it declares "any", the regime is unknown, or they
// are the same. why: one line either way.
bool regime_matches(const CoreConfig &cfg, const Regime &current, std::string &why);

// The entry guards for a core's day: the production core gets an enforced prod_regime_guard when its regime does
// not match and an enforced auto_pause when auto_pause_due; a dev core gets regime_guard (shadow, or enforce with
// regime_filter enforce) when its regime does not match, and never an auto pause. gate: the core's gate status
// (null: none yet).
// pause: the production core's held auto pause (auto_pause.json; null: none). The auto pause is enforced or, under
// the default rule in virtual, a shadow guard (flag only): auto_pause_mode in gate.h.
std::vector<EntryGuard> entry_guards_for(const CoreConfig &cfg, bool production, const Regime &current, const GateStatus *gate,
                                         const AutoPauseState *pause = nullptr);

// The day's regime without writing anything: <prod_data>/regime/<day>.json when it is there, else computed from
// the old OSA's feed files (for reports; the manager keeps the day's file with market_regime)
Regime read_regime(const std::string &osa_data, const std::string &prod_data, const std::string &day);

}  // namespace osa

#endif
