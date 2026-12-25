// SPDX-License-Identifier: GPL-3.0-or-later
// broker_switches.h: the operator's kill switch and the shared order log of the broker accounts, kept under
// $OSA_PROD_DATA/brokers (ooa_prod's broker_switches.h, the same design so OOA and OSA can share one broker layer later):
//
//   HALT              the kill switch. `osa broker halt [reason]` writes it with no confirmation (stopping never
//                     waits). While it is there no core opens a new entry, PROD and virtual (orders that lower the
//                     risk, stops, targets, exits, flattens and cancels still go) and the working entries are
//                     cancelled each cycle (PROD: the LiveGuard; every SIP core: the manager's entry guard "halt").
//                     `osa broker resume --confirm RESUME` removes it. An unreadable brokers/ counts as halted.
//   broker_log.jsonl  one line per order or cancel attempt, written BEFORE it is sent (mode 600; no key, no account
//                     number, no balance). The rate limits count these lines, so they hold across restarts and across
//                     every core on one broker account (api + mode).
#ifndef OSA_BROKER_SWITCHES_H
#define OSA_BROKER_SWITCHES_H

#include <string>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa {

std::string brokers_dir(const std::string &root);   // <root>/brokers
bool halt_on(const std::string &root, std::string *why = nullptr);
bool set_halt(const std::string &root, const std::string &reason, Ts now, std::string &error);
// When the HALT now on was set (its "ts", else the file's time); 0 when there is none. Every core's entry guard
// "halt" applies from then, so a restart's replay of the minutes before it gives the same journal.
Ts halt_since(const std::string &root);
bool clear_halt(const std::string &root, const std::string &confirm, Ts now, std::string &error);

// A272: the old OSA's kill files, which osa_prod obeys (owner 12/23). Under the old OSA data folder (osa_data):
//   trading/KILL                    every mode: every osa_prod core
//   trading/KILL_live, trading/<api>/KILL_live     osa_prod's live cores
//   trading/KILL_paper, trading/<api>/KILL_paper   osa_prod's paper and virtual cores (the old OSA's paper was its simulated mode)
// While one is there the core opens no new entry, its working entries are cancelled and its exits go on (as HALT).
// An old OSA trip whose auto_reset_at has passed counts as cleared (the old OSA clears it at that time). Only the old OSA's tools clear the
// files (osa_trader.sh unkill). `since`: its "time" (Eastern), else the file's time.
struct V1Kill {
  std::string path, reason;
  Ts since = 0;
};
std::vector<V1Kill> old_kills(const std::string &osa_data, const std::string &mode, Ts now);

std::string broker_log_path(const std::string &root);
// false when the line could not be written (the caller sends nothing it could not log)
bool append_broker_log(const std::string &root, const J &line);

// The attempts on one account (e.g. "alpaca/paper") in the 60 s up to now, and the opening ones (entries) on day
struct SendCounts {
  int minute = 0, day_open = 0;
};
SendCounts count_sends(const std::string &root, const std::string &account, Ts now, const std::string &day);

}  // namespace osa

#endif
