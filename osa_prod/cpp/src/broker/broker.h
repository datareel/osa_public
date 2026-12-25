// SPDX-License-Identifier: GPL-3.0-or-later
// broker.h: orders and fills, and the abstract Broker every venue implements. This build has one venue, the
// VirtualBroker (fills on recorded 1 minute bars); a paper or live adapter would implement the same interface.
#ifndef OSA_BROKER_H
#define OSA_BROKER_H

#include <algorithm>
#include <cstdint>
#include <map>
#include <set>
#include <string>
#include <vector>

#include "fill_rules.h"
#include "types.h"

namespace osa {

enum class OrderType { Market, Limit, Stop };
enum class Purpose { Entry, Target, Stop, Exit, Flatten };
const char *order_type_name(OrderType t);
const char *purpose_name(Purpose p);

struct OrderIntent {
  std::string symbol;
  Side side = Side::Buy;
  OrderType type = OrderType::Limit;
  Qty qty = 0;
  Px limit = 0;          // Limit orders
  Px stop = 0;           // Stop orders
  Purpose purpose = Purpose::Entry;
  std::string tag;       // the strategy's own label (b1, t1, sl ...)
  Px risk_stop = 0;      // an entry: the stop its risk is measured to (the risk gate reads it)
};

struct Order {
  std::uint64_t id = 0;
  OrderIntent in;
  Ts placed = 0;
  bool open = true;
};

struct Fill {
  std::uint64_t order_id = 0;
  std::string symbol;
  Side side = Side::Buy;
  Qty qty = 0;
  Px price = 0;
  Ts t = 0;
  Purpose purpose = Purpose::Entry;
  std::string tag;
};

// A214: the latest bid / ask of a symbol (the market feed's snapshots, market/snapshots/sip/<epoch>.json under the
// osa_data root): t = the quote's own time, seen = when the feed read it (the snapshots file's epoch)
struct Quote {
  std::string symbol;
  Px bid = 0, ask = 0;
  Ts t = 0, seen = 0;
};

class Broker {
public:
  virtual ~Broker() = default;
  virtual std::uint64_t submit(const OrderIntent &o, Ts now) = 0;
  virtual bool cancel(std::uint64_t id) = 0;
  // The fills one finished bar of a symbol produces (in fill order)
  virtual std::vector<Fill> on_bar(const std::string &symbol, const Bar &bar) = 0;
  virtual const Order *order(std::uint64_t id) const = 0;
  virtual std::vector<const Order *> open_orders(const std::string &symbol = "") const = 0;
};

// Fill rules on a 1 minute bar (an order works from the first bar that starts at or after it was placed):
//   market: the bar's open;  buy limit: low <= limit, at min(open, limit);  sell limit: high >= limit, at
//   max(open, limit);  sell stop: low <= stop, at min(open, stop) (a gap fills at the open). In one bar the sell
//   stops of a symbol are filled before its sell limits (the careful assumption when both are touched).
// The short side mirrors it: a short sale limit fills as a sell limit, a cover limit as a buy limit, a cover stop
//   (a buy stop over the price): high >= stop, at max(open, stop); cover stops before cover limits in one bar.
// Outside the regular session (a pre / post-market bar) no broker rests a plain stop order, so the virtual broker
//   does not fill an exit stop at its stop price there. It models the manager watching the price instead: a pre /
//   post bar that trades through the stop TRIGGERS it (no fill on that bar; reported by take_triggered()), and the
//   triggered stop then fills as a marketable exit at the NEXT bar's open of the symbol (any session), never at the
//   stop price. A flatten before that next bar cancels it and sells at the flatten (Session::flatten). Regular
//   session stops are unchanged.
// That is the best case. Under "realistic" rules (A435, fill_rules.h, by the bar's time): a market or stop fill pays a
//   half spread and slippage; a limit fills when the bar opens at or beyond it (paying the spread, never past the
//   limit) or trades a tick through it, not on a touch; an entry fills once a part of the volume traded at its price
//   covers it; an exit always fills, at a worse price when it is large for the bar. Quote exits pay the bid / ask.
// (Paper / live refuse extended-hours entries: live_guard, docs/live_path.md.)
class VirtualBroker : public Broker {
public:
  std::uint64_t submit(const OrderIntent &o, Ts now) override;
  bool cancel(std::uint64_t id) override;
  std::vector<Fill> on_bar(const std::string &symbol, const Bar &bar) override;
  // A191: the exit stops placed after `bar` started (the ones an entry filled in that bar just placed) are checked
  // on that same bar: a sell stop its low reached (a cover stop its high reached) fills at the stop price, the careful
  // assumption (the entry filled, then the bar traded through the stop). Outside the regular session it triggers
  // (the next bar's open), as on_bar does. Exit limits are not checked on the fill bar.
  std::vector<Fill> stops_on_fill_bar(const std::string &symbol, const Bar &bar);
  // A199: a bar that landed after its minute was traded (ocacore_sim finding 6). Only the exits are checked on it,
  // never an entry: an exit stop or exit limit placed by the bar's start that the bar reached fills as on_bar would
  // have filled it then (a sell stop at min(open, stop), a sell limit at max(open, limit); covers mirrored), and an
  // exit stop outside the regular session triggers (the next bar's open). Market orders and triggered stops wait for
  // the next bar, as before.
  std::vector<Fill> exits_on_late_bar(const std::string &symbol, const Bar &bar);
  // A214: a held symbol with no 1 minute bar in a minute: its exit stops and exit limits placed by the time the quote
  // was seen (q.seen) are checked against the quote, exits only (never an entry, never a market order or a triggered
  // stop): a sell stop fills on bid <= stop at the bid, a sell limit (target) on bid >= limit at the bid, a cover stop
  // on ask >= stop at the ask, a cover limit on ask <= limit at the ask; stops before limits, by id. Each fill's t is
  // fill_t (the minute's start). apply false: nothing is filled, the fills it would make are returned (a PROD core).
  // A222: the one market order checked is a carried long's next-bar sale (sell, tag "carried", A201): it fills at
  // the bid, the first usable price of a thin stock with no bar. A carried short's cover (tag "carried") fills at the ask.
  std::vector<Fill> exits_on_quote(const Quote &q, Ts fill_t, bool apply = true);
  const Order *order(std::uint64_t id) const override;
  std::vector<const Order *> open_orders(const std::string &symbol = "") const override;
  // Recovery: an order read back from the journal (keeps its id)
  void restore(const Order &o);
  // the id the next order gets; a restored book keeps it, so a filled order's id is never given again
  std::uint64_t next_id() const { return next_; }
  void set_next_id(std::uint64_t id) { next_ = std::max(next_, id); }
  // Exit stops triggered outside the regular session (they fill at the next bar's open); recovery sets them again
  bool triggered(std::uint64_t id) const { return triggered_.count(id) > 0; }
  void set_triggered(std::uint64_t id) { triggered_.insert(id); }
  // A435: the fill rules by time (fill_rules.h); none: simple
  void set_fill_rules(std::vector<FillRules> r) { rules_ = std::move(r); }
  const std::vector<FillRules> &fill_rules() const { return rules_; }
  // the ids triggered by the bars since the last call (the session journals them)
  std::vector<std::uint64_t> take_triggered() {
    std::vector<std::uint64_t> v;
    v.swap(new_triggered_);
    return v;
  }

private:
  // what a market or stop fill at `price` costs or gives under the rules at the bar
  Px costed(const FillRules *r, const OrderIntent &in, Px price, const Bar &bar) const;
  // a limit's fill under realistic rules: the bar opens at or beyond it, or trades through it by a tick
  static bool limit_fills(const FillRules &r, const OrderIntent &in, const Bar &bar, Px &price);
  std::vector<FillRules> rules_;
  std::map<std::uint64_t, double> volume_;   // an entry's part of the volume traded at its price so far
  std::set<std::uint64_t> triggered_;
  std::vector<std::uint64_t> new_triggered_;
  std::map<std::uint64_t, Order> orders_;
  std::uint64_t next_ = 1;
};

}  // namespace osa

#endif
