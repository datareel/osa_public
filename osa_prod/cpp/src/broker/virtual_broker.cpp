// SPDX-License-Identifier: GPL-3.0-or-later
#include <algorithm>
#include <cmath>

#include "broker.h"
#include "calendar.h"

namespace osa {

const char *order_type_name(OrderType t) {
  switch(t) {
    case OrderType::Market: return "MARKET";
    case OrderType::Stop: return "STOP";
    default: return "LIMIT";
  }
}

const char *purpose_name(Purpose p) {
  switch(p) {
    case Purpose::Target: return "target";
    case Purpose::Stop: return "stop";
    case Purpose::Exit: return "exit";
    case Purpose::Flatten: return "flatten";
    default: return "entry";
  }
}

std::uint64_t VirtualBroker::submit(const OrderIntent &o, Ts now) {
  Order ord;
  ord.id = next_++;
  ord.in = o;
  ord.placed = now;
  orders_[ord.id] = ord;
  return ord.id;
}

void VirtualBroker::restore(const Order &o) {
  orders_[o.id] = o;
  next_ = std::max(next_, o.id + 1);
}

bool VirtualBroker::cancel(std::uint64_t id) {
  auto it = orders_.find(id);
  if(it == orders_.end() || !it->second.open) return false;
  it->second.open = false;
  return true;
}

const Order *VirtualBroker::order(std::uint64_t id) const {
  auto it = orders_.find(id);
  return it == orders_.end() ? nullptr : &it->second;
}

std::vector<const Order *> VirtualBroker::open_orders(const std::string &symbol) const {
  std::vector<const Order *> out;
  for(const auto &kv : orders_)
    if(kv.second.open && (symbol.empty() || kv.second.in.symbol == symbol)) out.push_back(&kv.second);
  return out;
}

static double half_spread(const FillRules &r, Px price, const Bar &bar) {
  cal::Session ses = cal::session_at(bar.t);
  const bool ext = ses == cal::Session::Pre || ses == cal::Session::Post;
  return std::max(r.min_half_spread * PX_SCALE, price * (ext ? r.half_spread_ext_bps : r.half_spread_bps) / 1e4);
}

Px VirtualBroker::costed(const FillRules *r, const OrderIntent &in, Px price, const Bar &bar) const {
  if(!r || price <= 0) return price;
  double cost = half_spread(*r, price, bar) + price * r->slippage_bps / 1e4;
  const bool exit = in.side == Side::Sell || in.side == Side::Cover;
  const double part = bar.v * r->participation_pct / 100;
  if(exit && part > 0 && in.qty > part) cost += price * std::min(r->impact_max_bps, r->impact_bps * (in.qty / part)) / 1e4;
  const Px c = static_cast<Px>(std::llround(cost));
  return buys(in.side) ? price + c : std::max<Px>(1, price - c);
}

bool VirtualBroker::limit_fills(const FillRules &r, const OrderIntent &in, const Bar &bar, Px &price) {
  const Px tick = in.limit >= PX_SCALE ? 100 : 1;
  const Px half = static_cast<Px>(std::llround(half_spread(r, bar.o, bar)));
  if(buys(in.side)) {
    if(bar.o + half <= in.limit) price = bar.o + half;   // marketable at the open
    else if(bar.l <= in.limit - tick) price = in.limit;
    else return false;
  } else {
    if(bar.o - half >= in.limit) price = bar.o - half;
    else if(bar.h >= in.limit + tick) price = in.limit;
    else return false;
  }
  return true;
}

std::vector<Fill> VirtualBroker::on_bar(const std::string &symbol, const Bar &bar) {
  std::vector<Order *> work;
  const Ts delay = order_delay_at(rules_, bar.t);   // 0: the bar that starts at the order's date may fill it
  for(auto &kv : orders_)
    if(kv.second.open && kv.second.in.symbol == symbol && kv.second.placed + delay <= bar.t) work.push_back(&kv.second);
  // market first, then the entries (buys, short sales), then the exits' stops (sell stops, cover stops), then the
  // exits' limits (sell limits, cover limits); by id inside each group
  auto rank = [this](const Order *o) {
    if(o->in.type == OrderType::Market || triggered_.count(o->id)) return 0;
    if(o->in.side == Side::Buy || o->in.side == Side::Short) return 1;
    return o->in.type == OrderType::Stop ? 2 : 3;
  };
  std::stable_sort(work.begin(), work.end(), [&](const Order *a, const Order *b) {
    return rank(a) != rank(b) ? rank(a) < rank(b) : a->id < b->id;
  });
  std::vector<Fill> fills;
  cal::Session ses = cal::session_at(bar.t);
  bool extended = ses == cal::Session::Pre || ses == cal::Session::Post;   // a stop is watched there, not rested
  const FillRules *real = fill_rules_at(rules_, bar.t);
  auto buys_entry = [](Side sd) { return sd == Side::Buy || sd == Side::Short; };   // entries are not exit stops
  for(Order *o : work) {
    Px price = 0;
    bool hit = false;
    const OrderIntent &in = o->in;
    if(in.type == OrderType::Market || triggered_.count(o->id)) {   // a triggered stop: the next bar's open
      hit = true;
      price = costed(real, in, bar.o, bar);
    } else if(in.type == OrderType::Limit && real) {
      hit = limit_fills(*real, in, bar, price);
    } else if(in.type == OrderType::Limit) {
      if(buys(in.side) && bar.l <= in.limit) {
        hit = true;
        price = std::min(bar.o, in.limit);
      } else if(!buys(in.side) && bar.h >= in.limit) {
        hit = true;
        price = std::max(bar.o, in.limit);
      }
    } else if(in.type == OrderType::Stop) {
      if(!buys(in.side) && bar.l <= in.stop) {
        hit = true;
        price = std::min(bar.o, in.stop);
      } else if(buys(in.side) && bar.h >= in.stop) {
        hit = true;
        price = std::max(bar.o, in.stop);
      }
      price = costed(real, in, price, bar);
    }
    if(!hit) continue;
    if(in.type == OrderType::Stop && !buys_entry(in.side) && !triggered_.count(o->id) && extended) {
      triggered_.insert(o->id);   // outside the regular session: watched, not filled at the stop (see broker.h)
      new_triggered_.push_back(o->id);
      continue;
    }
    if(real && buys_entry(in.side) && bar.v > 0) {   // no volume known: not held back
      double &got = volume_[o->id];
      got += bar.v * real->participation_pct / 100;
      if(got < static_cast<double>(in.qty)) continue;   // still working
    }
    volume_.erase(o->id);
    o->open = false;
    fills.push_back(Fill{o->id, in.symbol, in.side, in.qty, price, bar.t, in.purpose, in.tag});
  }
  return fills;
}

std::vector<Fill> VirtualBroker::stops_on_fill_bar(const std::string &symbol, const Bar &bar) {
  std::vector<Fill> fills;
  cal::Session ses = cal::session_at(bar.t);
  bool extended = ses == cal::Session::Pre || ses == cal::Session::Post;
  for(auto &kv : orders_) {
    Order &o = kv.second;
    const OrderIntent &in = o.in;
    if(!o.open || in.symbol != symbol || o.placed <= bar.t || in.type != OrderType::Stop) continue;
    if(in.side != Side::Sell && in.side != Side::Cover) continue;
    if(triggered_.count(o.id)) continue;
    bool hit = in.side == Side::Sell ? bar.l <= in.stop : bar.h >= in.stop;
    if(!hit) continue;
    if(extended) {
      triggered_.insert(o.id);
      new_triggered_.push_back(o.id);
      continue;
    }
    o.open = false;
    // A435: a bar that opened beyond the stop filled the entry there, so the stop can't fill at a better price than that
    Px price = in.side == Side::Sell ? std::min(bar.o, in.stop) : std::max(bar.o, in.stop);
    fills.push_back(Fill{o.id, in.symbol, in.side, in.qty, costed(fill_rules_at(rules_, bar.t), in, price, bar), bar.t, in.purpose, in.tag});
  }
  return fills;
}

std::vector<Fill> VirtualBroker::exits_on_late_bar(const std::string &symbol, const Bar &bar) {
  std::vector<Order *> work;
  const Ts delay = order_delay_at(rules_, bar.t);
  for(auto &kv : orders_) {
    Order &o = kv.second;
    const OrderIntent &in = o.in;
    if(!o.open || in.symbol != symbol || o.placed + delay > bar.t || triggered_.count(o.id)) continue;
    if(in.side != Side::Sell && in.side != Side::Cover) continue;   // exits only
    if(in.type == OrderType::Market) continue;
    work.push_back(&o);
  }
  // the stops first, then the limits, by id (on_bar's order for exits)
  std::stable_sort(work.begin(), work.end(), [](const Order *a, const Order *b) {
    int ra = a->in.type == OrderType::Stop ? 0 : 1, rb = b->in.type == OrderType::Stop ? 0 : 1;
    return ra != rb ? ra < rb : a->id < b->id;
  });
  std::vector<Fill> fills;
  cal::Session ses = cal::session_at(bar.t);
  bool extended = ses == cal::Session::Pre || ses == cal::Session::Post;
  const FillRules *real = fill_rules_at(rules_, bar.t);
  for(Order *o : work) {
    const OrderIntent &in = o->in;
    bool sell = in.side == Side::Sell, hit = false;
    Px price = 0;
    if(in.type == OrderType::Stop) {
      hit = sell ? bar.l <= in.stop : bar.h >= in.stop;
      price = sell ? std::min(bar.o, in.stop) : std::max(bar.o, in.stop);
      if(hit && extended) {
        triggered_.insert(o->id);
        new_triggered_.push_back(o->id);
        continue;
      }
      price = costed(real, in, price, bar);
    } else if(real) {
      hit = limit_fills(*real, in, bar, price);
    } else {
      hit = sell ? bar.h >= in.limit : bar.l <= in.limit;
      price = sell ? std::max(bar.o, in.limit) : std::min(bar.o, in.limit);
    }
    if(!hit) continue;
    o->open = false;
    fills.push_back(Fill{o->id, in.symbol, in.side, in.qty, price, bar.t, in.purpose, in.tag});
  }
  return fills;
}

std::vector<Fill> VirtualBroker::exits_on_quote(const Quote &q, Ts fill_t, bool apply) {
  std::vector<Order *> work;
  const Ts delay = order_delay_at(rules_, fill_t);
  for(auto &kv : orders_) {
    Order &o = kv.second;
    const OrderIntent &in = o.in;
    if(!o.open || in.symbol != q.symbol || o.placed + delay > q.seen || triggered_.count(o.id)) continue;
    if(in.side != Side::Sell && in.side != Side::Cover) continue;   // exits only
    bool carried = in.type == OrderType::Market && in.tag == "carried";   // A222 (A201's sale, a short's cover)
    if(in.type != OrderType::Stop && in.type != OrderType::Limit && !carried) continue;
    work.push_back(&o);
  }
  std::stable_sort(work.begin(), work.end(), [](const Order *a, const Order *b) {
    int ra = a->in.type == OrderType::Stop ? 0 : 1, rb = b->in.type == OrderType::Stop ? 0 : 1;
    return ra != rb ? ra < rb : a->id < b->id;
  });
  std::vector<Fill> fills;
  for(Order *o : work) {
    const OrderIntent &in = o->in;
    bool sell = in.side == Side::Sell, hit;
    if(in.type == OrderType::Market) hit = (sell ? q.bid : q.ask) > 0;   // A222: a carried long's sale at the bid, a short's cover at the ask
    else if(in.type == OrderType::Stop) hit = sell ? q.bid <= in.stop : q.ask >= in.stop;
    else hit = sell ? q.bid >= in.limit : q.ask <= in.limit;
    if(!hit) continue;
    if(apply) o->open = false;
    fills.push_back(Fill{o->id, in.symbol, in.side, in.qty, sell ? q.bid : q.ask, fill_t, in.purpose, in.tag});
  }
  return fills;
}

}  // namespace osa
