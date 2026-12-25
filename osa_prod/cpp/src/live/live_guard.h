// SPDX-License-Identifier: GPL-3.0-or-later
// live_guard.h: the live protection of one PROD (paper / live) core, rules and AI cores alike. The ProdVenue
// (prod_venue.h) asks it before every order and calls it once a cycle. Virtual cores never have one.
//
// Before an order (check):
//   - HALT (broker_switches.h), a tripped breaker, or a block (a reconcile mismatch, live_limits that no longer
//     load) refuses every new entry; stops, targets, exits, flattens and cancels still go (they lower the risk)
//   - an entry without a stop (risk_stop) is refused; its size is checked again against the ceilings with the
//     stop it carries, which is the stop the executor places at the broker (risk per share = buy - placed stop)
//   - an entry outside the regular session is refused when the broker can't rest a stop then
//   - max_orders_per_minute (entries and targets) and max_orders_per_day (entries) refuse orders, counted from the
//     shared broker log (every core on the account, across restarts); stops, exits and flattens are counted, never
//     refused by a rate limit
// Once a cycle (on_cycle):
//   - the circuit breaker: the day's equity (realized + open at the last price) at or under -max_daily_loss, or
//     max_drawdown_from_peak under its peak of the day -> every working order cancelled, every share sold at the
//     market, no new entry for this core for the rest of the day (kept across restarts in <day>/live_guard.json),
//     an alert ($OSA_PROD_DATA/var/alerts.jsonl)
//   - every position must have a resting stop at the broker for all its shares: one missing two cycles in a row
//     gets a protective stop at its entry's stop ("guard_sl"); with no stop known, the shares are sold; an alert
//   - the risk at the stop actually resting over max_risk_per_trade: an alert and the shares are sold
//   - HALT on: the working entries are cancelled
#ifndef OSA_LIVE_GUARD_H
#define OSA_LIVE_GUARD_H

#include <map>
#include <memory>
#include <set>
#include <string>

#include "alerts.h"
#include "live_limits.h"
#include "session.h"

namespace osa {

struct GuardOptions {
  std::string root;                  // $OSA_PROD_DATA: HALT, the broker log, alerts, etc/live_limits.json
  std::string core;
  std::string account;               // "<api>/<mode>": the rate limits are per broker account
  std::string state_path;            // <day folder>/live_guard.json ("" = memory only)
  ProdLimits limits;
  bool stops_outside_regular = false;   // the broker rests a stop order in pre / post market
  CoreConfig cfg;                    // for re-reading the live limits each cycle (the stricter values)
};

class LiveGuard {
public:
  explicit LiveGuard(GuardOptions o);
  std::string check(const OrderIntent &o, const Session &s, Ts now);
  // An order or cancel about to go to the broker: its attempt line (BEFORE the send). false: not logged, don't send.
  bool count_send(const std::string &what, const OrderIntent &o, const std::string &cid, Ts now);
  void on_cycle(Session &s, Ts now, const std::map<std::string, Px> &last);
  void block(const std::string &key, const std::string &why, Ts now);
  void unblock(const std::string &key, Ts now);
  bool blocked() const { return !blocks_.empty(); }
  bool tripped() const { return tripped_; }
  const std::string &trip_reason() const { return trip_why_; }
  void alert(const std::string &key, const std::string &level, const std::string &text, Ts now);
  const ProdLimits &limits() const { return o_.limits; }
  J status() const;

private:
  void trip(Session &s, Ts now, const std::string &why);
  void save() const;
  void sell(Session &s, const std::string &symbol, Ts now, const std::string &why);
  GuardOptions o_;
  std::unique_ptr<AlertLog> alerts_;
  bool tripped_ = false;
  std::string trip_why_, trip_time_, day_;
  Money peak_ = 0;
  bool peak_set_ = false;
  std::map<std::string, std::string> blocks_;   // key -> why
  std::map<std::string, Px> entry_stop_;         // symbol -> the stop its entry was sized to
  std::map<std::string, Ts> missing_stop_;       // symbol -> first cycle it held shares without a full resting stop
  std::set<std::string> over_risk_;              // symbols already sold for risk over the ceiling
};

}  // namespace osa

#endif
