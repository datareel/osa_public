// SPDX-License-Identifier: GPL-3.0-or-later
// order_venue.h: where a PROD (paper / live) Session's orders go. Unset (virtual, the default) nothing changes: the
// Session's VirtualBroker fills on bars. Set (cpp/src/live ProdVenue), the Session's VirtualBroker is only the
// journal's book of orders: every order the risk gate passes is checked by the venue (live protection), then sent
// to the broker account; fills, ends and the account's positions come back each cycle from the broker (the broker
// is the truth). Modeled on ooa_prod's trading/venue.h.
#ifndef OSA_ORDER_VENUE_H
#define OSA_ORDER_VENUE_H

#include <map>
#include <string>
#include <vector>

#include "broker.h"

namespace osa {

class Session;

class OrderVenue {
public:
  virtual ~OrderVenue() = default;
  // Before an order the risk gate passed is booked: "" = it may go, else the refusal (journaled as refused)
  virtual std::string pre_submit(const OrderIntent &o, const Session &s, Ts now) = 0;
  // The booked order to the broker: "" = sent (or found already at the broker), else why not (the order is closed)
  virtual std::string send(const Order &o, Session &s, Ts now) = 0;
  // A cancel of a booked order: true when the broker took it (or the order is already gone there)
  virtual bool cancel(const Order &o, Session &s, Ts now) = 0;
  // Once a cycle (the start of every minute): the broker's fills and ends are applied to the session
  // (Session::external_fill / external_end), the books reconciled, the live protection's checks run. Returns the
  // fills applied, for the strategy.
  virtual std::vector<Fill> poll(Session &s, Ts now, const std::map<std::string, Px> &last) = 0;
  virtual std::string describe() const = 0;
};

}  // namespace osa

#endif
