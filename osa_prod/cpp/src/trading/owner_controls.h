// SPDX-License-Identifier: GPL-3.0-or-later
// owner_controls.h: what the owner sets by hand on one core (A485; the old OSA's human controls): a pause of new entries
// (all, or one session), a blocked stock, a smaller size for a stock or for the whole core. They come as manual_order/1
// requests (cores/manual_orders.h) and do nothing until the owner uses them: they are no rules. Only new entries are
// held: a held position keeps its exits, a working entry stays (cancel is its own action), and an order the owner
// gives by hand goes ahead. A day core's last for the day; a hold core's until the owner lifts them.
#ifndef OSA_OWNER_CONTROLS_H
#define OSA_OWNER_CONTROLS_H

#include <map>
#include <set>
#include <string>

#include "calendar.h"
#include "json_io.h"
#include "types.h"

namespace osa {

struct OwnerControls {
  std::set<std::string> paused;          // all | pre | regular | post
  std::set<std::string> blocked;         // tickers
  std::map<std::string, double> size;    // ticker ("" = every stock) -> 0 < part < 1

  bool none() const { return paused.empty() && blocked.empty() && size.empty(); }
  // why a new entry is held now, "" when it may go. day_core false: its pause has no sessions
  std::string holds(const std::string &symbol, Ts now, bool day_core = true) const;
  double part(const std::string &symbol) const;                 // 1 = the full size; the smaller of the two
  // qty at that part, whole shares: at least 1 while qty is (a part of 1 share is 1 share)
  Qty sized(const std::string &symbol, Qty qty) const;
  // One request: action pause | resume (session), block | unblock (symbol), size (symbol or "", part; 1 = full again).
  // The words for the answer; ok false: refused, with why (nothing changed)
  std::string apply(const std::string &action, const std::string &symbol, const std::string &session, double part, bool &ok);
  J to_json() const;
  static OwnerControls from_json(const J &j);
};
// pause, resume, block, unblock or size
bool is_owner_control(const std::string &action);
// cores/<core>/manual/controls.json, what the windows show: {"day": YYYY-MM-DD ("" = until lifted), "controls": {...}}
std::string owner_controls_path(const std::string &core_dir);
bool write_owner_controls(const std::string &core_dir, const std::string &day, const OwnerControls &c);
// the controls in force on `day` (a day core's of another day: none)
OwnerControls read_owner_controls(const std::string &core_dir, const std::string &day);

}  // namespace osa

#endif
