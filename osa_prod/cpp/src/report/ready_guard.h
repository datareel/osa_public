// SPDX-License-Identifier: GPL-3.0-or-later
// ready_guard.h: the readiness results as the manager, the daily report and the cockpit read them (docs/readiness.md).
// `osa ready` (cpp/src/ready) writes one file per run, $OSA_PROD_DATA/var/ready/<day>_<HHMM>.json, and a copy as
// var/ready/latest.json (schema ready/1). A284 (owner 12/23: "From this point on the rediness rules do not block
// anything"; "Readiness is just to let me know what is wrong"): readiness never holds any core's entries, production or
// not, virtual, paper or live. Decision D23's hold is gone: a run file of an older binary that says blocks_prod gives
// a SHADOW guard only (a decision record, no refusal). Nothing here writes but the release's acknowledgement.
#ifndef OSA_READY_GUARD_H
#define OSA_READY_GUARD_H

#include <string>
#include <vector>

#include "json_io.h"
#include "session.h"

namespace osa {

// One hold of the production core's new entries: from a blocking run to a logged release (A156), or open
struct ReadySpan {
  Ts from = 0;              // the blocking run's time
  Ts until = 0;             // the release's time; 0: still held
  std::string run;          // the blocking run's HHMM
  std::string why;          // one line: the failed checks
  std::string released_by;  // the release's reason, when released
};

// The day's readiness block: every hold of the day, by time. A blocking run opens a hold (while none is open);
// a release (osa ready release, var/ready/<day>_release.jsonl) closes the open hold from its time on; a later
// blocking run opens a new one. A release may waive named checks for the rest of its day (--waive ID): a run whose
// blocking checks are all waived does not block, any other blocking check still does. The fields from/run/why are
// the first hold's (the day had a hold: block).
struct ReadyBlock {
  bool block = false;       // the day had a hold
  bool held = false;        // the last hold is still open (PROD's new entries are held now)
  Ts from = 0;              // the first hold's run time
  std::string run;          // its HHMM
  std::string why;          // one line: the failed checks
  std::vector<ReadySpan> spans;
  std::vector<std::string> waived;   // the check ids waived by the day's releases so far
};

// Every run file of the day (var/ready/<day>_<HHMM>.json, by time; unreadable files skipped)
std::vector<J> read_ready_runs(const std::string &prod_data, const std::string &day);
// The newest run (var/ready/latest.json); null when none
J read_ready_latest(const std::string &prod_data);
// The day's releases (var/ready/<day>_release.jsonl, schema ready_release/1; bad lines skipped)
std::vector<J> read_ready_releases(const std::string &prod_data, const std::string &day);
ReadyBlock ready_block(const std::vector<J> &runs, const std::vector<J> &releases = {});
inline ReadyBlock read_ready_block(const std::string &prod_data, const std::string &day) {
  return ready_block(read_ready_runs(prod_data, day), read_ready_releases(prod_data, day));
}
// A156, A284: osa ready release, kept so scripts that call it still work. Nothing is held any more, so it is an
// acknowledgement: it appends one line to var/ready/<day>_release.jsonl (the reason and any --waive ids, as given)
// and succeeds; refused only without a reason or when the line cannot be written (`out` says why).
bool release_ready_hold(const std::string &prod_data, const std::string &day, Ts now, const std::string &reason,
                        const std::vector<std::string> &waive, std::string &out);

// The entry guards of a readiness block (old run files only), one per hold: A284: always a SHADOW record, on every
// core (never enforced); none when the day has no blocking run
std::vector<EntryGuard> ready_guards_for(bool production, const ReadyBlock &b, bool virtual_mode = false);
// One line for a run: "03:30 FAIL (2 fail, 1 warn): keys finviz_elite, manager" or "no readiness run"
std::string ready_line(const J &run);

}  // namespace osa

#endif
