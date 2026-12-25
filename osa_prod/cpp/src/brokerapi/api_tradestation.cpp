// SPDX-License-Identifier: GPL-3.0-or-later
// api_tradestation.cpp: the TradeStation stock broker (api_rest.h), on the old OSA's broker_tradestation.h rules:
// paper = the simulator, OAuth 2, no client order id (the order map), a replace keeps the order id.
#include "api_rest.h"

namespace osa {
namespace brokerapi {

namespace {
const char *SIM_HOST = "https://sim-api.tradestation.com";   // public-endpoint: TradeStation
const char *LIVE_HOST = "https://api.tradestation.com";   // public-endpoint: TradeStation
std::string upper(std::string s) {
  for(char &c : s) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
  return s;
}
const Json &first(const Json &j, const char *list) {
  static const Json none = Json::object();
  if(j.is_object() && j.contains(list) && j[list].is_array() && !j[list].empty()) return j[list][0];
  return none;
}
}  // namespace

TradeStationBroker::TradeStationBroker(Mode mode, std::shared_ptr<OAuth> auth, std::string account_id, Transport http,
                                       std::string state_dir, bool read_only)
    : ApiBroker("tradestation", mode, read_only, Capabilities{true, false, false}), auth_(std::move(auth)),
      host_(mode == Mode::Live ? LIVE_HOST : SIM_HOST), want_(std::move(account_id)), http_(std::move(http)), ids_(std::move(state_dir)) {
  if(!auth_) throw BrokerError("tradestation: no OAuth login (TRADESTATION_CLIENT_ID / _CLIENT_SECRET / _REFRESH_TOKEN)", "config");
  redact_.add(want_);
}

Json TradeStationBroker::call(const std::string &what, const std::string &method, const std::string &path, const Json *body) {
  if(method == "GET") spend(what);
  for(int attempt = 0; attempt < 2; attempt++) {
    std::string token = auth_->access_token(redact_);
    Headers h = {{"Authorization", "Bearer " + token}, {"Accept", "application/json"}};
    Reply r = http_(method, host_ + path, h, body ? body->dump() : std::string(), body ? "application/json" : "");
    if(r.status == 401 && attempt == 0) {
      auth_->invalidate();
      continue;
    }
    // an order call can answer 200 with Errors inside (a rejected order)
    const Json &err = first(r.body, "Errors");
    if(r.status < 200 || r.status >= 300 || !err.empty()) {
      std::string msg = jstr(r.body, "Message");
      if(msg.empty()) msg = jstr(err, "Message");
      if(msg.empty()) msg = r.text.substr(0, 300);
      std::string code = jstr(r.body, "Error");
      Reply rr = r;
      if(rr.status >= 200 && rr.status < 300) rr.status = 400;   // an order refused inside a 200
      BrokerError e = reply_error(what, rr, code, msg);
      BrokerError out(redact_(e.what()), e.error_class, e.status, e.code);
      out.retry_after = e.retry_after;
      throw out;
    }
    if(r.body.is_null() && r.status != 204) throw BrokerError(what + ": an answer that is not JSON", "infra", r.status);
    return r.body.is_null() ? Json::object() : r.body;
  }
  throw BrokerError(what + ": the login was refused twice", "auth", 401);
}

std::string TradeStationBroker::account_id() {
  if(!acct_.empty()) return acct_;
  Json d = call("accounts", "GET", "/v3/brokerage/accounts");
  std::vector<std::pair<std::string, std::string>> eq;
  if(d.contains("Accounts") && d["Accounts"].is_array())
    for(const auto &a : d["Accounts"]) {
      std::string t = jstr(a, "AccountType");
      redact_.add(jstr(a, "AccountID"));
      if(t == "Cash" || t == "Margin" || t == "DVP") eq.push_back({jstr(a, "AccountID"), t});
    }
  if(!want_.empty()) {
    for(auto &a : eq)
      if(a.first == want_) {
        acct_type_ = upper(a.second);
        return acct_ = a.first;
      }
    throw BrokerError("tradestation: the account id set in the environment is not one of the login's equities accounts", "config");
  }
  if(eq.size() != 1)
    throw BrokerError("tradestation: the login sees " + std::to_string(eq.size()) + " equities accounts: set TRADESTATION_" +
                          upper(mode_name(mode())) + "_ACCOUNT_ID", "config");
  acct_type_ = upper(eq[0].second);
  return acct_ = eq[0].first;
}

std::string TradeStationBroker::norm_status(const Json &o) {
  std::string s = upper(jstr(o, "Status"));
  if(s == "FLL") return "filled";
  if(s == "FPR") return "partially_filled";
  if(s == "REJ") return "rejected";
  if(s == "EXP") return "expired";
  if(s == "CAN" || s == "OUT" || s == "BRO" || s == "TSC" || s == "SCN") return "cancelled";
  if(s == "ACK" || s == "DON" || s == "OPN" || s == "UCN" || s == "UCH" || s == "RSN") return "accepted";
  return "unknown";
}

Json TradeStationBroker::order_body(const StockOrder &o, const std::string &account) {
  std::string type = o.type == "limit" ? "Limit" : o.type == "stop" ? "StopMarket" : "Market";
  Json b = {{"AccountID", account}, {"Symbol", o.symbol}, {"Quantity", std::to_string(o.quantity)}, {"OrderType", type},
            {"TradeAction", upper(o.side)}, {"TimeInForce", {{"Duration", o.extended_hours ? "DYP" : "DAY"}}}, {"Route", "Intelligent"}};
  if(o.limit_price) b["LimitPrice"] = price_text(*o.limit_price);
  if(o.stop_price) b["StopPrice"] = price_text(*o.stop_price);
  return b;
}

OrderStatus TradeStationBroker::parse(const Json &o, const std::string &cid) const {
  OrderStatus s;
  s.client_order_id = cid;
  s.broker_order_id = jstr(o, "OrderID");
  s.status = norm_status(o);
  s.filled_qty = jnum(o, "FilledQuantity").value_or(0);
  s.avg_fill_price = jnum(o, "FilledPrice");
  if(s.filled_qty > 0 && (s.status == "accepted" || s.status == "new")) s.status = "partially_filled";
  s.raw = o;
  return s;
}

OrderStatus TradeStationBroker::do_place(const StockOrder &o) {
  Json body = order_body(o, account_id());
  Json r = call("place " + o.client_order_id, "POST", "/v3/orderexecution/orders", &body);
  std::string oid = jstr(first(r, "Orders"), "OrderID");
  if(oid.empty()) throw BrokerError("place " + o.client_order_id + ": TradeStation returned no order id", "infra");
  ids_.add(o.client_order_id, oid);
  OrderStatus s;
  s.client_order_id = o.client_order_id;
  s.broker_order_id = oid;
  s.status = "new";
  return s;
}

OrderStatus TradeStationBroker::order(const std::string &cid) {
  std::string oid = ids_.newest(cid);
  if(oid.empty()) throw BrokerError("order " + cid + ": not in the TradeStation order map", "reject", 404);
  Json d = call("order " + cid, "GET", "/v3/brokerage/accounts/" + account_id() + "/orders/" + url_part(oid));
  const Json &o = first(d, "Orders");
  if(o.empty()) throw BrokerError("order " + cid + ": not found at TradeStation", "reject", 404);
  return parse(o, cid);
}

std::vector<OrderStatus> TradeStationBroker::open_orders() {
  Json d = call("open orders", "GET", "/v3/brokerage/accounts/" + account_id() + "/orders");
  std::vector<OrderStatus> out;
  if(d.contains("Orders") && d["Orders"].is_array())
    for(const auto &o : d["Orders"]) {
      OrderStatus s = parse(o, ids_.cid_of(jstr(o, "OrderID")));
      if(!s.terminal()) out.push_back(s);
    }
  return out;
}

OrderStatus TradeStationBroker::do_cancel(const std::string &cid) {
  OrderStatus s = order(cid);
  if(s.terminal()) return s;
  call("cancel " + cid, "DELETE", "/v3/orderexecution/orders/" + url_part(s.broker_order_id));
  return order(cid);
}

OrderStatus TradeStationBroker::do_replace(const std::string &cid, const OrderChange &c) {
  OrderStatus s = order(cid);
  if(s.terminal()) throw BrokerError("replace " + cid + ": the order is not working", "reject");
  Json body = Json::object();
  if(c.quantity) body["Quantity"] = std::to_string(*c.quantity);
  if(c.limit_price) body["LimitPrice"] = price_text(*c.limit_price);
  if(c.stop_price) body["StopPrice"] = price_text(*c.stop_price);
  call("replace " + cid, "PUT", "/v3/orderexecution/orders/" + url_part(s.broker_order_id), &body);
  return order(cid);
}

AccountSummary TradeStationBroker::account() {
  std::string id = account_id();
  Json d = call("balances", "GET", "/v3/brokerage/accounts/" + id + "/balances");
  const Json &b = first(d, "Balances");
  AccountSummary s;
  s.account_id = id;
  s.account_type = acct_type_;
  s.cash = jnum(b, "CashBalance");
  s.buying_power = jnum(b, "BuyingPower");
  s.equity = jnum(b, "Equity");
  return s;
}

std::vector<ApiPosition> TradeStationBroker::positions() {
  Json d = call("positions", "GET", "/v3/brokerage/accounts/" + account_id() + "/positions");
  std::vector<ApiPosition> out;
  if(d.contains("Positions") && d["Positions"].is_array())
    for(const auto &p : d["Positions"]) {
      ApiPosition x;
      x.symbol = upper(jstr(p, "Symbol"));
      double q = jnum(p, "Quantity").value_or(0);
      if(upper(jstr(p, "LongShort")) == "SHORT" && q > 0) q = -q;
      x.quantity = q;
      x.avg_price = jnum(p, "AveragePrice");
      out.push_back(x);
    }
  return out;
}

}  // namespace brokerapi
}  // namespace osa
