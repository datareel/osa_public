// SPDX-License-Identifier: GPL-3.0-or-later
// api_schwab.cpp: the Schwab stock broker (api_rest.h), on the old OSA's broker_schwab.h rules: live only (Schwab has
// no paper account), OAuth 2, no client order id (the order map), a replace is a PUT of the whole order.
#include <filesystem>

#include "api_rest.h"
#include "json_io.h"

namespace fs = std::filesystem;

namespace osa {
namespace brokerapi {

namespace {
const char *HOST = "https://api.schwabapi.com";   // public-endpoint: Schwab

std::string upper(std::string s) {
  for(char &c : s) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
  return s;
}
}  // namespace

SchwabBroker::SchwabBroker(Mode mode, std::shared_ptr<OAuth> auth, std::string account_number, Transport http,
                           std::string state_dir, bool read_only)
    : ApiBroker("schwab", mode, read_only, Capabilities{false, false, false}), auth_(std::move(auth)),
      want_(std::move(account_number)), state_dir_(state_dir), http_(std::move(http)), ids_(state_dir) {
  if(mode == Mode::Paper) throw BrokerError("schwab has no paper account: a Schwab core runs virtual or live", "config");
  if(!auth_) throw BrokerError("schwab: no OAuth login (SCHWAB_APP_KEY / SCHWAB_APP_SECRET / SCHWAB_REFRESH_TOKEN)", "config");
  redact_.add(want_);
  J j;
  if(!state_dir_.empty() && read_json((fs::path(state_dir_) / "order_specs.json").string(), j) && j.is_object()) specs_ = j;
  else specs_ = Json::object();
}

Reply SchwabBroker::raw(const std::string &what, const std::string &method, const std::string &path, const std::string &body) {
  if(method == "GET") spend(what);
  for(int attempt = 0; attempt < 2; attempt++) {
    std::string token = auth_->access_token(redact_);
    Headers h = {{"Authorization", "Bearer " + token}, {"Accept", "application/json"}};
    Reply r = http_(method, std::string(HOST) + path, h, body, body.empty() ? "" : "application/json");
    if(r.status == 401 && attempt == 0) {   // the access token expired early: one refresh, one retry
      auth_->invalidate();
      continue;
    }
    if(r.status < 200 || r.status >= 300) {
      std::string msg = jstr(r.body, "message");
      if(msg.empty()) msg = r.text.substr(0, 300);
      BrokerError e = reply_error(what, r, jstr(r.body, "error"), msg);
      BrokerError out(redact_(e.what()), e.error_class, e.status, e.code);
      out.retry_after = e.retry_after;
      throw out;
    }
    return r;
  }
  throw BrokerError(what + ": the login was refused twice", "auth", 401);
}

Json SchwabBroker::call(const std::string &what, const std::string &method, const std::string &path, const std::string &body) {
  Reply r = raw(what, method, path, body);
  if(r.status == 204 || r.text.empty()) return Json::object();
  if(r.body.is_null()) throw BrokerError(what + ": an answer that is not JSON", "infra", r.status);
  return r.body;
}

std::string SchwabBroker::account_hash() {
  if(!hash_.empty()) return hash_;
  Json list = call("account numbers", "GET", "/trader/v1/accounts/accountNumbers");
  std::vector<std::pair<std::string, std::string>> found;
  if(list.is_array())
    for(const auto &a : list) found.push_back({jstr(a, "accountNumber"), jstr(a, "hashValue")});
  for(const auto &f : found) redact_.add(f.first), redact_.add(f.second);
  if(!want_.empty()) {
    for(const auto &f : found)
      if(f.first == want_) return hash_ = f.second;
    throw BrokerError("schwab: SCHWAB_ACCOUNT_NUMBER is not one of the login's accounts", "config");
  }
  if(found.size() != 1)
    throw BrokerError("schwab: the login sees " + std::to_string(found.size()) + " accounts: set SCHWAB_ACCOUNT_NUMBER", "config");
  return hash_ = found[0].second;
}

std::string SchwabBroker::norm_status(const Json &o) {
  std::string s = upper(jstr(o, "status"));
  if(s == "FILLED") return "filled";
  if(s == "REJECTED") return "rejected";
  if(s == "CANCELED" || s == "REPLACED") return "cancelled";
  if(s == "EXPIRED") return "expired";
  if(jnum(o, "filledQuantity").value_or(0) > 0) return "partially_filled";
  if(s == "WORKING" || s == "QUEUED" || s == "ACCEPTED" || s.rfind("PENDING", 0) == 0 || s.rfind("AWAITING", 0) == 0) return "accepted";
  return s == "NEW" ? "new" : "unknown";
}

Json SchwabBroker::order_body(const StockOrder &o) {
  std::string type = o.type == "limit" ? "LIMIT" : o.type == "stop" ? "STOP" : "MARKET";
  Json b = {{"orderType", type},
            {"session", o.extended_hours ? "SEAMLESS" : "NORMAL"},
            {"duration", "DAY"},
            {"orderStrategyType", "SINGLE"},
            {"orderLegCollection",
             Json::array({{{"instruction", upper(o.side)}, {"quantity", o.quantity},
                           {"instrument", {{"symbol", o.symbol}, {"assetType", "EQUITY"}}}}})}};
  if(o.limit_price) b["price"] = price_text(*o.limit_price);
  if(o.stop_price) b["stopPrice"] = price_text(*o.stop_price);
  return b;
}

OrderStatus SchwabBroker::do_place(const StockOrder &o) {
  Json body = order_body(o);
  Reply r = raw("place " + o.client_order_id, "POST", "/trader/v1/accounts/" + account_hash() + "/orders", body.dump());
  std::string loc = r.header("Location");
  std::string oid = loc.substr(loc.find_last_of('/') == std::string::npos ? 0 : loc.find_last_of('/') + 1);
  if(oid.empty()) throw BrokerError("place " + o.client_order_id + ": Schwab returned no order id (Location)", "infra");
  ids_.add(o.client_order_id, oid);
  specs_[o.client_order_id] = body;
  if(!state_dir_.empty()) atomic_write((fs::path(state_dir_) / "order_specs.json").string(), specs_.dump(1) + "\n");
  OrderStatus s;
  s.client_order_id = o.client_order_id;
  s.broker_order_id = oid;
  s.status = "new";
  return s;
}

OrderStatus SchwabBroker::read_chain(const std::string &cid) {
  const std::vector<std::string> *chain = ids_.chain(cid);
  if(!chain || chain->empty()) throw BrokerError("order " + cid + ": not in the Schwab order map", "reject", 404);
  OrderStatus out;
  out.client_order_id = cid;
  double cost = 0;
  for(const std::string &id : *chain) {
    Json o = call("order " + cid, "GET", "/trader/v1/accounts/" + account_hash() + "/orders/" + url_part(id));
    double f = jnum(o, "filledQuantity").value_or(0);
    // the average from the executions (orderActivityCollection[].executionLegs[]: quantity, price)
    double q = 0, c = 0;
    if(o.contains("orderActivityCollection") && o["orderActivityCollection"].is_array())
      for(const auto &a : o["orderActivityCollection"])
        if(a.contains("executionLegs") && a["executionLegs"].is_array())
          for(const auto &l : a["executionLegs"]) {
            q += jnum(l, "quantity").value_or(0);
            c += jnum(l, "quantity").value_or(0) * jnum(l, "price").value_or(0);
          }
    out.filled_qty += f;
    cost += q > 0 ? c / q * f : 0;
    out.status = norm_status(o);
    out.broker_order_id = id;
    out.raw = o;
  }
  if(out.filled_qty > 0) {
    out.avg_fill_price = cost / out.filled_qty;
    if(out.status == "new" || out.status == "accepted") out.status = "partially_filled";
  }
  return out;
}

OrderStatus SchwabBroker::order(const std::string &cid) { return read_chain(cid); }

std::vector<OrderStatus> SchwabBroker::open_orders() {
  // Schwab's list needs a time window and has no client ids: our own orders from the map, read one by one
  std::vector<OrderStatus> out;
  for(const auto &kv : ids_.all()) {
    OrderStatus s = read_chain(kv.first);
    if(!s.terminal()) out.push_back(s);
  }
  return out;
}

OrderStatus SchwabBroker::do_cancel(const std::string &cid) {
  OrderStatus s = read_chain(cid);
  if(s.terminal()) return s;
  raw("cancel " + cid, "DELETE", "/trader/v1/accounts/" + account_hash() + "/orders/" + url_part(ids_.newest(cid)));
  return read_chain(cid);
}

OrderStatus SchwabBroker::do_replace(const std::string &cid, const OrderChange &c) {
  OrderStatus s = read_chain(cid);
  if(s.terminal() || !specs_.contains(cid)) throw BrokerError("replace " + cid + ": the order is not working here", "reject");
  Json spec = specs_[cid];
  if(c.quantity) spec["orderLegCollection"][0]["quantity"] = *c.quantity;
  if(c.limit_price) spec["price"] = price_text(*c.limit_price);
  if(c.stop_price) spec["stopPrice"] = price_text(*c.stop_price);
  Reply r = raw("replace " + cid, "PUT", "/trader/v1/accounts/" + account_hash() + "/orders/" + url_part(ids_.newest(cid)), spec.dump());
  std::string loc = r.header("Location");
  std::string oid = loc.substr(loc.find_last_of('/') == std::string::npos ? 0 : loc.find_last_of('/') + 1);
  if(oid.empty()) throw BrokerError("replace " + cid + ": Schwab returned no order id (Location)", "infra");
  ids_.add(cid, oid);
  specs_[cid] = spec;
  if(!state_dir_.empty()) atomic_write((fs::path(state_dir_) / "order_specs.json").string(), specs_.dump(1) + "\n");
  return read_chain(cid);
}

AccountSummary SchwabBroker::account() {
  Json a = call("account", "GET", "/trader/v1/accounts/" + account_hash());
  const Json &sa = a.contains("securitiesAccount") ? a["securitiesAccount"] : a;
  AccountSummary s;
  s.account_id = jstr(sa, "accountNumber");
  redact_.add(s.account_id);
  s.account_type = upper(jstr(sa, "type"));
  const Json &b = sa.contains("currentBalances") ? sa["currentBalances"] : Json::object();
  s.cash = jnum(b, "cashBalance");
  s.buying_power = jnum(b, "buyingPower");
  s.equity = jnum(b, "liquidationValue");
  return s;
}

std::vector<ApiPosition> SchwabBroker::positions() {
  Json a = call("positions", "GET", "/trader/v1/accounts/" + account_hash() + "?fields=positions");
  const Json &sa = a.contains("securitiesAccount") ? a["securitiesAccount"] : a;
  std::vector<ApiPosition> out;
  if(sa.contains("positions") && sa["positions"].is_array())
    for(const auto &p : sa["positions"]) {
      const Json &in = p.contains("instrument") ? p["instrument"] : Json::object();
      if(jstr(in, "assetType") != "" && jstr(in, "assetType") != "EQUITY") continue;
      ApiPosition x;
      x.symbol = jstr(in, "symbol");
      x.quantity = jnum(p, "longQuantity").value_or(0) - jnum(p, "shortQuantity").value_or(0);
      x.avg_price = jnum(p, "averagePrice");
      out.push_back(x);
    }
  return out;
}

}  // namespace brokerapi
}  // namespace osa
