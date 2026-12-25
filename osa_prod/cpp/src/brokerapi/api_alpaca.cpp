// SPDX-License-Identifier: GPL-3.0-or-later
// api_alpaca.cpp: the Alpaca stock broker (api_rest.h); ooa_prod's broker_alpaca.cpp for stocks, with the old OSA's
// broker_alpaca.h order rules (extended hours limit only, replace chains, a CASH live account).
#include <cmath>
#include <cstdlib>

#include "api_rest.h"

namespace osa {
namespace brokerapi {

namespace {
const char *PAPER_HOST = "https://paper-api.alpaca.markets";   // public-endpoint: Alpaca
const char *LIVE_HOST = "https://api.alpaca.markets";   // public-endpoint: Alpaca

std::string norm(const std::string &s) {
  if(s == "new" || s == "pending_new" || s == "accepted_for_bidding") return "new";
  if(s == "accepted" || s == "held" || s == "calculated" || s == "pending_replace" || s == "pending_cancel" ||
     s == "stopped" || s == "suspended") return "accepted";   // A454: not over: "stopped" is a promised fill still to come, "suspended" may trade again
  if(s == "partially_filled") return "partially_filled";
  if(s == "filled") return "filled";
  if(s == "canceled" || s == "done_for_day" || s == "replaced") return "cancelled";
  if(s == "rejected") return "rejected";
  if(s == "expired") return "expired";
  return "unknown";
}
}  // namespace

std::optional<double> jnum(const Json &o, const char *k) {
  if(!o.is_object() || !o.contains(k)) return std::nullopt;
  const Json &v = o[k];
  if(v.is_number()) return v.get<double>();
  if(v.is_string()) {
    const std::string s = v.get<std::string>();
    char *end = nullptr;
    double d = std::strtod(s.c_str(), &end);
    if(!s.empty() && end && *end == '\0' && std::isfinite(d)) return d;
  }
  return std::nullopt;
}

std::string jstr(const Json &o, const char *k) {
  if(!o.is_object() || !o.contains(k)) return "";
  const Json &v = o[k];
  if(v.is_string()) return v.get<std::string>();
  if(v.is_number()) return v.dump();
  return "";
}

AlpacaBroker::AlpacaBroker(Mode mode, std::string key_id, std::string secret, Transport http, std::string state_dir, bool read_only)
    : ApiBroker("alpaca", mode, read_only, Capabilities{true, true, false}), host_(mode == Mode::Live ? LIVE_HOST : PAPER_HOST),
      key_(std::move(key_id)), secret_(std::move(secret)), http_(std::move(http)), ids_(std::move(state_dir)) {
  if(key_.empty() || secret_.empty()) throw BrokerError("alpaca: no key id / secret in this process's environment", "config");
  redact_.add(key_);
  redact_.add(secret_);
}

Json AlpacaBroker::call(const std::string &what, const std::string &method, const std::string &path, const Json *body) {
  if(method == "GET") spend(what);   // writes were counted by the base class
  Headers h = {{"APCA-API-KEY-ID", key_}, {"APCA-API-SECRET-KEY", secret_}};   // guard-ok: the broker's public header names, no key
  Reply r = http_(method, host_ + path, h, body ? body->dump() : std::string(), body ? "application/json" : "");
  if(r.status < 200 || r.status >= 300) {
    std::string code = jstr(r.body, "code"), msg = jstr(r.body, "message");
    if(msg.empty()) msg = r.text.substr(0, 300);
    BrokerError e = reply_error(what, r, code, msg);
    BrokerError out(redact_(e.what()), e.error_class, e.status, e.code);
    out.retry_after = e.retry_after;
    throw out;
  }
  if(r.status == 204) return Json::object();
  if(r.body.is_null()) throw BrokerError(what + ": HTTP " + std::to_string(r.status) + " with a body that is not JSON", "infra", r.status);
  return r.body;
}

AccountSummary AlpacaBroker::account() {
  Json a = call("account", "GET", "/v2/account");
  AccountSummary s;
  s.account_id = jstr(a, "account_number");
  redact_.add(s.account_id);
  auto mult = jnum(a, "multiplier");
  s.account_type = mult ? (*mult > 1 ? "MARGIN" : "CASH") : "";
  s.cash = jnum(a, "cash");
  s.buying_power = jnum(a, "buying_power");
  s.equity = jnum(a, "equity");
  return s;
}

std::vector<ApiPosition> AlpacaBroker::positions() {
  Json list = call("positions", "GET", "/v2/positions");
  std::vector<ApiPosition> out;
  if(!list.is_array()) return out;
  for(const auto &p : list) {
    if(jstr(p, "asset_class") != "" && jstr(p, "asset_class") != "us_equity") continue;
    ApiPosition x;
    x.symbol = jstr(p, "symbol");
    double q = jnum(p, "qty").value_or(0);
    if(jstr(p, "side") == "short" && q > 0) q = -q;
    x.quantity = q;
    x.avg_price = jnum(p, "avg_entry_price");
    out.push_back(x);
  }
  return out;
}

Json AlpacaBroker::order_body(const StockOrder &o) {
  Json b = {{"symbol", o.symbol}, {"qty", std::to_string(o.quantity)}, {"side", o.side}, {"type", o.type},
            {"time_in_force", "day"}, {"client_order_id", o.client_order_id}};
  if(o.limit_price) b["limit_price"] = price_text(*o.limit_price);
  if(o.stop_price) b["stop_price"] = price_text(*o.stop_price);
  if(o.extended_hours) b["extended_hours"] = true;
  return b;
}

OrderStatus AlpacaBroker::parse_order(const Json &j) {
  OrderStatus s;
  s.client_order_id = jstr(j, "client_order_id");
  s.broker_order_id = jstr(j, "id");
  s.status = norm(jstr(j, "status"));
  s.filled_qty = jnum(j, "filled_qty").value_or(0);
  s.avg_fill_price = jnum(j, "filled_avg_price");
  s.raw = j;
  return s;
}

OrderStatus AlpacaBroker::do_place(const StockOrder &o) {
  if(mode() == Mode::Live && account().account_type != "CASH")
    throw BrokerError("place refused: the live Alpaca account must be a CASH account", "config");
  Json body = order_body(o);
  OrderStatus s = parse_order(call("place " + o.client_order_id, "POST", "/v2/orders", &body));
  ids_.add(o.client_order_id, s.broker_order_id);
  s.client_order_id = o.client_order_id;
  return s;
}

OrderStatus AlpacaBroker::order(const std::string &cid) {
  const std::vector<std::string> *chain = ids_.chain(cid);
  if(!chain || chain->size() <= 1) {
    OrderStatus s = parse_order(call("order " + cid, "GET", "/v2/orders:by_client_order_id?client_order_id=" + url_part(cid)));
    if(!chain) ids_.add(cid, s.broker_order_id);
    s.client_order_id = cid;
    return s;
  }
  // a replaced order: the filled quantity and the average are over the whole chain, the status the newest's
  OrderStatus out;
  double cost = 0;
  for(const std::string &id : *chain) {
    OrderStatus s = parse_order(call("order " + cid, "GET", "/v2/orders/" + url_part(id)));
    out.filled_qty += s.filled_qty;
    if(s.avg_fill_price) cost += *s.avg_fill_price * s.filled_qty;
    out.status = s.status;
    out.broker_order_id = s.broker_order_id;
    out.raw = s.raw;
  }
  if(out.filled_qty > 0) {
    out.avg_fill_price = cost / out.filled_qty;
    if(out.status == "new" || out.status == "accepted") out.status = "partially_filled";
  }
  out.client_order_id = cid;
  return out;
}

std::vector<OrderStatus> AlpacaBroker::open_orders() {
  Json list = call("open orders", "GET", "/v2/orders?status=open&limit=500");
  std::vector<OrderStatus> out;
  if(list.is_array())
    for(const auto &j : list) {
      OrderStatus s = parse_order(j);
      std::string ours = ids_.cid_of(s.broker_order_id);
      if(!ours.empty()) s.client_order_id = ours;
      out.push_back(s);
    }
  return out;
}

OrderStatus AlpacaBroker::do_cancel(const std::string &cid) {
  OrderStatus s = order(cid);
  if(s.broker_order_id.empty()) throw BrokerError("cancel " + cid + ": Alpaca returned no order id", "infra");
  if(s.terminal()) return s;
  call("cancel " + cid, "DELETE", "/v2/orders/" + url_part(s.broker_order_id));
  return order(cid);
}

OrderStatus AlpacaBroker::do_replace(const std::string &cid, const OrderChange &c) {
  OrderStatus s = order(cid);
  if(s.broker_order_id.empty() || s.terminal()) throw BrokerError("replace " + cid + ": the order is not working", "reject");
  Json body = Json::object();
  if(c.quantity) body["qty"] = std::to_string(*c.quantity);
  if(c.limit_price) body["limit_price"] = price_text(*c.limit_price);
  if(c.stop_price) body["stop_price"] = price_text(*c.stop_price);
  OrderStatus n = parse_order(call("replace " + cid, "PATCH", "/v2/orders/" + url_part(s.broker_order_id), &body));
  ids_.add(cid, n.broker_order_id);
  return order(cid);
}

}  // namespace brokerapi
}  // namespace osa
