// SPDX-License-Identifier: GPL-3.0-or-later
// gate.h: weekly scoring's alerts, the go-live gate and the PROD auto pause (docs/reports.md).
//
// Alerts from a core's scorecard on the report day (each key names its day or week, so raising it again is a
// no-op: raise_once):
//   red_day:<core>:<day>        the day finished red                              (info)
//   red_days_3:<core>:<day>     the day finished red and is the 3rd or more red day in a row   (warn)
//   red_week:<core>:<monday>    the report day completes a red week                (warn)
//   review_core:<core>:<monday> the report day completes the 2nd or more red week in a row: "review this core"; the
//                               core fails the go-live gate                        (error)
// Only the production core's alerts go to the owner's alert path (AlertLog, $OSA_PROD_DATA/var/alerts.jsonl). A
// dev core's alerts are report lines, never pushed: the dev cores keep trading and are never paused.
//
// The gate file, one per core: $OSA_PROD_DATA/cores/<core>/var/gate.json (schema "gate/1"), rewritten by every
// applied daily report. `osa core promote` reads it (read_gate, gate_allows_promote). Its fields:
//   schema "gate/1", core, day (the report day), updated (ET time), production (bool),
//   status "pass" | "fail" | "no_data", reasons [text], red_weeks_in_row, red_streak, regime (declared),
//   auto_pause {after_red_weeks, paused, applies}, scorecard {the scorecard JSON without its per-week list}
// status: fail when the core has 2 or more complete red weeks in a row (the newest weeks); no_data when it has no
// traded day yet; pass otherwise. A fail clears by itself after a complete week that is not red.
#ifndef OSA_GATE_H
#define OSA_GATE_H

#include <string>
#include <vector>

#include "alerts.h"
#include "json_io.h"
#include "scorecard.h"
#include "settings.h"

namespace osa {

constexpr int kGateFailRedWeeks = 2;   // red weeks in a row that fail the go-live gate

struct ScoreAlert {
  std::string core, key, level, text;
  bool push = false;   // the production core: goes to the alert path; else a report line only
  J to_json() const;
};
std::vector<ScoreAlert> score_alerts(const Scorecard &c, bool production);

struct GateStatus {
  std::string core, day, updated;
  bool production = false;
  std::string status = "no_data";   // pass | fail | no_data
  std::vector<std::string> reasons;
  int red_weeks_in_row = 0, red_streak = 0;
  std::string regime = "any";
  int auto_pause_after = 0;
  bool auto_pause = false;          // paused: production, auto_pause_after > 0 and red_weeks_in_row >= it
  J scorecard = J::object();
  J to_json() const;
  static bool from_json(const J &j, GateStatus &g);
};
GateStatus gate_from_scorecard(const Scorecard &c, const CoreConfig &cfg, bool production, Ts now);

std::string gate_path(const std::string &prod_data, const std::string &core);   // <prod_data>/cores/<core>/var/gate.json
// false (with why) when the file is missing or not a gate/1 file
bool read_gate(const std::string &prod_data, const std::string &core, GateStatus &g, std::string *why = nullptr);
bool write_gate(const std::string &prod_data, const GateStatus &g, std::string *why = nullptr);
// For `osa core promote`: false (with why) when the core's gate status is fail. A core never scored (no gate
// file) or with no traded day yet is allowed, with why saying so (a missing input is not a refusal by itself).
bool gate_allows_promote(const std::string &prod_data, const std::string &core, std::string &why);

// The PROD auto pause rule (default, owner may change): an explicit auto_pause_after_red_weeks in core.json wins (0:
// off; N: paused at N red weeks in a row). Not set: the production core in paper or live is paused at
// kGateFailRedWeeks red weeks in a row; in virtual the same count only flags it (a shadow guard and an alert).
struct AutoPauseRule {
  int weeks = 0;         // 0: no pause and no flag
  bool enforce = false;  // false: flag and alert only
};
AutoPauseRule auto_pause_rule(const CoreConfig &cfg);

// The PROD auto pause: true (with why) when the core is the production core, its rule enforces a pause and its gate
// shows at least that many red weeks in a row. A dev core is never paused.
bool auto_pause_due(const CoreConfig &cfg, bool production, const GateStatus *gate, std::string &why);

// A pause stays until the owner clears it: $OSA_PROD_DATA/cores/<core>/var/auto_pause.json (schema auto_pause/1),
// written by the manager when the pause first holds, {paused true, since, why, red_weeks}; `osa core clear-pause
// CORE` (audited, auto_pause_cleared) rewrites it {paused false, cleared, cleared_red_weeks}. After a clear the core
// is paused again only when its gate shows more red weeks in a row than at the clear (a new red week).
struct AutoPauseState {
  bool paused = false;
  bool cleared = false;
  int red_weeks = 0;           // paused: the red weeks when it paused; cleared: the red weeks at the clear
  std::string since, why;
};
std::string auto_pause_path(const std::string &prod_data, const std::string &core);
bool read_auto_pause(const std::string &prod_data, const std::string &core, AutoPauseState &st);   // false: no file
bool write_auto_pause(const std::string &prod_data, const std::string &core, const AutoPauseState &st, std::string *why = nullptr);

enum class PauseMode { None, Flag, Enforce };
// What the production core's auto pause does today: Enforce (no new entries), Flag (shadow guard and alert) or None
PauseMode auto_pause_mode(const CoreConfig &cfg, bool production, const GateStatus *gate, const AutoPauseState *st,
                          std::string &why);
// osa core clear-pause: the owner clears a held pause (audited). false with why when there is nothing to clear.
bool clear_auto_pause(const std::string &prod_data, const std::string &core, Ts now, std::string &why);

// Raise an alert unless the alert file already has its key (any day): the score alerts are named by day or week
bool raise_once(AlertLog &log, const std::string &key, const std::string &level, const std::string &text, Ts now);

}  // namespace osa

#endif
