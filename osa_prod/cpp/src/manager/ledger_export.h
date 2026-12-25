// SPDX-License-Identifier: GPL-3.0-or-later
// ledger_export.h: the old OSA's trade ledgers, written from osa_prod's journals (file contract 39). OTT's `ott compare`
// (cpp/ott_review/compare.cpp) and osa_prod's own the old OSA baseline (trade_memory.h old_osa_round_trips) read them:
//   trading/webull/paper/<day>[_short].jsonl                     the registry's production core  // no-feeds-ok: a file path
//   cores/<osa_core>/trading/webull/virtual/<day>[_short].jsonl  every other SIP / AI core  // no-feeds-ok: a file path
//                                                                (its core.json osa_core folder)
// under the output root (output_root.h: the staging root until the takeover). One writer per folder:
// the production core owns the paper folder; a folder several cores name goes to the core whose own name it is,
// or to the only one; the others (and hold cores, and a non-production core with osa_core "") write none.
//
// Lines, in the old OSA's key order and Python json.dumps text, times naive US Eastern like the journal's:
//   {"time", "event": "placed", "intent": {"ticker", "leg", "side", "order_type", "quantity", "client_order_id",
//     "limit_price", "stop_price", "combo_type", "combo_id", "purpose", "session"}, "order_id"[, "side": "short"]}
//   {"time", "event": "status", "client_order_id", "ticker"[, "side": "short"], "status", "filled_qty" (cumulative),
//     "filled_price" (the cumulative average), "order_id"}       FILLED / PARTIAL_FILLED, CANCELLED
// A short (SHORT / COVER) order goes to <day>_short.jsonl, where a cover is a "BUY" (the old OSA's short ledger);
// the long side goes to <day>.jsonl. A day-end fill with no order (journals before 12/25) gets a MARKET placed line.
// "adopted_carry" (a position carried in from another day) is never written: a carried position's exit is a MARKET line.
#ifndef OSA_LEDGER_EXPORT_H
#define OSA_LEDGER_EXPORT_H

#include <map>
#include <string>
#include <vector>

#include "json_io.h"
#include "settings.h"

namespace osa {

struct LedgerText {
  std::string main, shorts;   // the two files' text ("" = no line)
  int placed = 0, status = 0;
};
// One day's journal records (in order) as ledger lines; day = YYYY-MM-DD (the client order ids' date)
LedgerText ledger_from_journal(const std::vector<J> &journal, const std::string &day);

// The folder (relative to the output root) each core's ledger goes to; cores left out are noted
std::map<std::string, std::string> ledger_folders(const std::map<std::string, CoreConfig> &cores, const std::string &production,
                                                  std::vector<std::string> &notes);

// Rewrite <root>/<folder>/<day>.jsonl and <day>_short.jsonl from the journal file (atomic, only the files that changed)
bool write_ledger(const std::string &journal_path, const std::string &root, const std::string &folder, const std::string &day,
                  std::string *why = nullptr);

}  // namespace osa

#endif
