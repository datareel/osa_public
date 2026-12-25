// SPDX-License-Identifier: GPL-3.0-or-later
// broker_sim.h: a recorded / mock broker for the conformance tests: one in-memory order book (SimBook) behind the
// REST shapes of Alpaca, Schwab and TradeStation (hand-written from their API docs and the old OSA's adapters). Every
// URL asked is kept, so a test can check that no market-data path was ever asked. Nothing leaves the process.
#ifndef OSA_BROKER_SIM_H
#define OSA_BROKER_SIM_H

#include <map>
#include <string>
#include <vector>

#include "api_http.h"

namespace sim {

using osa::brokerapi::Headers;
using osa::brokerapi::Json;
using osa::brokerapi::Reply;
using osa::brokerapi::Transport;

struct SimOrder {
  std::string id, cid, symbol, side, type, status = "accepted";
  double qty = 0, limit = 0, stop = 0, filled = 0, cost = 0;
  bool extended_hours = false;   // Alpaca's extended_hours flag as sent
  std::vector<std::pair<double, double>> execs;   // quantity, price
};

struct SimBook {
  std::map<std::string, SimOrder> orders;   // by broker id
  std::map<std::string, double> pos;
  std::vector<std::string> urls;
  int places = 0, next = 100, token_calls = 0;
  bool reject_next = false, rate_next = false;
  bool unauth_next = false;   // the next call (not the token one) answers 401: the access token expired early
  std::string echo_next;   // the next call fails with this text (a broker echoing a key back)
  std::string by_cid(const std::string &cid) const {
    std::string found;
    for(const auto &kv : orders)
      if(kv.second.cid == cid) found = kv.first;
    return found;
  }
  std::string new_id() { return std::to_string(next++); }
  void fill(const std::string &id, double q, double price) {
    SimOrder &o = orders.at(id);
    o.filled += q;
    o.cost += q * price;
    o.execs.push_back({q, price});
    o.status = o.filled >= o.qty ? "filled" : "partially_filled";
    pos[o.symbol] += o.side == "buy" || o.side == "BUY" ? q : -q;
  }
};

inline Reply json_reply(int status, const Json &body, Headers h = {}) {
  Reply r;
  r.status = status;
  r.body = body;
  r.text = body.is_null() ? "" : body.dump();
  r.headers = std::move(h);
  return r;
}

inline std::string path_of(const std::string &url, const std::string &host) {
  return url.rfind(host, 0) == 0 ? url.substr(host.size()) : url;
}
inline std::string query_value(const std::string &path, const std::string &k) {
  auto p = path.find(k + "=");
  if(p == std::string::npos) return "";
  auto e = path.find('&', p);
  return path.substr(p + k.size() + 1, e == std::string::npos ? std::string::npos : e - p - k.size() - 1);
}

inline bool echo(SimBook &b, Reply &r, const char *field) {
  if(b.echo_next.empty()) return false;
  r = json_reply(400, Json{{field, b.echo_next}});
  b.echo_next.clear();
  return true;
}

// ---- Alpaca (Trading API v2)
inline Json alpaca_order(const SimOrder &o) {
  static const std::map<std::string, std::string> st = {{"accepted", "accepted"}, {"partially_filled", "partially_filled"},
                                                         {"filled", "filled"}, {"cancelled", "canceled"}, {"replaced", "replaced"}};
  return Json{{"id", o.id}, {"client_order_id", o.cid}, {"symbol", o.symbol}, {"qty", std::to_string((long long)o.qty)},
              {"filled_qty", std::to_string((long long)o.filled)},
              {"filled_avg_price", o.filled > 0 ? Json(std::to_string(o.cost / o.filled)) : Json()},
              {"status", st.at(o.status)}, {"type", o.type}, {"side", o.side},
              {"limit_price", o.limit > 0 ? Json(std::to_string(o.limit)) : Json()},
              {"stop_price", o.stop > 0 ? Json(std::to_string(o.stop)) : Json()}, {"asset_class", "us_equity"}};
}

inline Transport alpaca(SimBook &b, const std::string &host) {
  return [&b, host](const std::string &m, const std::string &url, const Headers &, const std::string &body, const std::string &) -> Reply {
    b.urls.push_back(url);
    if(b.rate_next) {
      b.rate_next = false;
      return json_reply(429, Json{{"message", "too many requests"}}, {{"Retry-After", "3"}});
    }
    if(Reply e; echo(b, e, "message")) return e;
    std::string p = path_of(url, host);
    if(m == "POST" && p == "/v2/orders") {
      b.places++;
      Json j = Json::parse(body);
      if(b.reject_next) {
        b.reject_next = false;
        return json_reply(403, Json{{"code", 40310000}, {"message", "insufficient buying power"}});
      }
      if(!b.by_cid(j["client_order_id"]).empty()) return json_reply(422, Json{{"code", 40010001}, {"message", "client_order_id must be unique"}});
      SimOrder o;
      o.id = b.new_id();
      o.cid = j["client_order_id"];
      o.symbol = j["symbol"];
      o.side = j["side"];
      o.type = j["type"];
      o.qty = std::stod(j["qty"].get<std::string>());
      if(j.contains("limit_price")) o.limit = std::stod(j["limit_price"].get<std::string>());
      if(j.contains("stop_price")) o.stop = std::stod(j["stop_price"].get<std::string>());
      o.extended_hours = j.contains("extended_hours") && j["extended_hours"].is_boolean() && j["extended_hours"].get<bool>();
      b.orders[o.id] = o;
      return json_reply(200, alpaca_order(o));
    }
    if(m == "GET" && p.rfind("/v2/orders:by_client_order_id", 0) == 0) {
      std::string id = b.by_cid(query_value(p, "client_order_id"));
      if(id.empty()) return json_reply(404, Json{{"code", 40410000}, {"message", "order not found"}});
      return json_reply(200, alpaca_order(b.orders[id]));
    }
    if(m == "GET" && p.rfind("/v2/orders?", 0) == 0) {
      Json a = Json::array();
      for(const auto &kv : b.orders)
        if(kv.second.status == "accepted" || kv.second.status == "partially_filled") a.push_back(alpaca_order(kv.second));
      return json_reply(200, a);
    }
    if(p.rfind("/v2/orders/", 0) == 0) {
      std::string id = p.substr(11);
      if(!b.orders.count(id)) return json_reply(404, Json{{"message", "order not found"}});
      SimOrder &o = b.orders[id];
      if(m == "GET") return json_reply(200, alpaca_order(o));
      if(m == "DELETE") {
        if(o.status == "filled") return json_reply(422, Json{{"message", "order is already filled"}});
        o.status = "cancelled";
        return json_reply(204, Json());
      }
      if(m == "PATCH") {
        Json j = Json::parse(body);
        SimOrder n = o;
        n.id = b.new_id();
        n.cid = "alpaca-made-" + n.id;   // Alpaca gives the new order a new client order id
        n.filled = 0;
        n.cost = 0;
        n.execs.clear();
        n.qty = o.qty - o.filled;
        if(j.contains("qty")) n.qty = std::stod(j["qty"].get<std::string>());
        if(j.contains("limit_price")) n.limit = std::stod(j["limit_price"].get<std::string>());
        if(j.contains("stop_price")) n.stop = std::stod(j["stop_price"].get<std::string>());
        n.status = "accepted";
        o.status = "replaced";
        b.orders[n.id] = n;
        return json_reply(200, alpaca_order(n));
      }
    }
    if(m == "GET" && p == "/v2/positions") {
      Json a = Json::array();
      for(const auto &kv : b.pos)
        if(kv.second != 0)
          a.push_back(Json{{"symbol", kv.first}, {"qty", std::to_string((long long)std::abs(kv.second))},
                           {"side", kv.second > 0 ? "long" : "short"}, {"avg_entry_price", "10.0"}, {"asset_class", "us_equity"}});
      return json_reply(200, a);
    }
    if(m == "GET" && p == "/v2/account")
      return json_reply(200, Json{{"account_number", "PA3SIMULATED9"}, {"multiplier", "1"}, {"cash", "25000"},
                                  {"buying_power", "25000"}, {"equity", "25000"}});
    return json_reply(404, Json{{"message", "no route " + m + " " + p}});
  };
}

// ---- OAuth token endpoint (Schwab, TradeStation)
inline Reply token_reply(SimBook &b) {
  b.token_calls++;
  return json_reply(200, Json{{"access_token", "SIMACCESS" + std::to_string(b.token_calls)}, {"expires_in", 1800},
                              {"refresh_token", "SIMREFRESH-renewed"}});
}

// ---- Schwab (Trader API)
inline Json schwab_order(const SimOrder &o) {
  static const std::map<std::string, std::string> st = {{"accepted", "WORKING"}, {"partially_filled", "WORKING"}, {"filled", "FILLED"},
                                                         {"cancelled", "CANCELED"}, {"replaced", "REPLACED"}, {"rejected", "REJECTED"}};
  Json legs = Json::array();
  for(const auto &e : o.execs) legs.push_back(Json{{"quantity", e.first}, {"price", e.second}});
  Json j = {{"orderId", std::stoll(o.id)}, {"status", st.at(o.status)}, {"quantity", o.qty}, {"filledQuantity", o.filled},
            {"orderType", o.type}, {"orderActivityCollection", Json::array({Json{{"executionLegs", legs}}})},
            {"orderLegCollection", Json::array({Json{{"instruction", o.side}, {"instrument", {{"symbol", o.symbol}}}}})}};
  if(o.stop > 0) j["stopPrice"] = o.stop;
  if(o.limit > 0) j["price"] = o.limit;
  return j;
}

inline Transport schwab(SimBook &b) {
  const std::string host = "https://api.schwabapi.com";   // public-endpoint: Schwab (test)
  return [&b, host](const std::string &m, const std::string &url, const Headers &, const std::string &body, const std::string &) -> Reply {
    b.urls.push_back(url);
    std::string p = path_of(url, host);
    if(p == "/v1/oauth/token") return token_reply(b);
    if(b.unauth_next) {
      b.unauth_next = false;
      return json_reply(401, Json{{"message", "Unauthorized"}});
    }
    if(b.rate_next) {
      b.rate_next = false;
      return json_reply(429, Json{{"message", "Too many requests"}}, {{"Retry-After", "2"}});
    }
    if(Reply e; echo(b, e, "message")) return e;
    const std::string acct = "/trader/v1/accounts/SIMHASH";
    if(m == "GET" && p == "/trader/v1/accounts/accountNumbers")
      return json_reply(200, Json::array({Json{{"accountNumber", "87654321"}, {"hashValue", "SIMHASH"}}}));
    if(m == "POST" && p == acct + "/orders") {
      b.places++;
      if(b.reject_next) {
        b.reject_next = false;
        return json_reply(400, Json{{"message", "Order rejected: insufficient buying power"}});
      }
      Json j = Json::parse(body);
      SimOrder o;
      o.id = b.new_id();
      o.symbol = j["orderLegCollection"][0]["instrument"]["symbol"];
      o.side = j["orderLegCollection"][0]["instruction"].get<std::string>() == "BUY" ? "buy" : "sell";
      o.qty = j["orderLegCollection"][0]["quantity"].get<double>();
      o.type = j["orderType"];
      if(j.contains("price")) o.limit = std::stod(j["price"].get<std::string>());
      if(j.contains("stopPrice")) o.stop = std::stod(j["stopPrice"].get<std::string>());
      b.orders[o.id] = o;
      return json_reply(201, Json(), {{"Location", host + acct + "/orders/" + o.id}});
    }
    if(p.rfind(acct + "/orders/", 0) == 0) {
      std::string id = p.substr(acct.size() + 8);
      if(!b.orders.count(id)) return json_reply(404, Json{{"message", "Order not found"}});
      SimOrder &o = b.orders[id];
      if(m == "GET") return json_reply(200, schwab_order(o));
      if(m == "DELETE") {
        o.status = "cancelled";
        return json_reply(200, Json());
      }
      if(m == "PUT") {
        Json j = Json::parse(body);
        SimOrder n = o;
        n.id = b.new_id();
        n.cid = "";
        n.filled = 0;
        n.cost = 0;
        n.execs.clear();
        n.qty = j["orderLegCollection"][0]["quantity"].get<double>();
        if(j.contains("price")) n.limit = std::stod(j["price"].get<std::string>());
        if(j.contains("stopPrice")) n.stop = std::stod(j["stopPrice"].get<std::string>());
        n.status = "accepted";
        o.status = "replaced";
        b.orders[n.id] = n;
        return json_reply(201, Json(), {{"Location", host + acct + "/orders/" + n.id}});
      }
    }
    if(m == "GET" && (p == acct + "?fields=positions" || p == acct)) {
      Json ps = Json::array();
      for(const auto &kv : b.pos)
        if(kv.second != 0)
          ps.push_back(Json{{"longQuantity", kv.second > 0 ? kv.second : 0}, {"shortQuantity", kv.second < 0 ? -kv.second : 0},
                            {"averagePrice", 10.0}, {"instrument", {{"symbol", kv.first}, {"assetType", "EQUITY"}}}});
      return json_reply(200, Json{{"securitiesAccount", {{"accountNumber", "87654321"}, {"type", "CASH"}, {"positions", ps},
                                                          {"currentBalances", {{"cashBalance", 25000}, {"buyingPower", 25000}, {"liquidationValue", 25000}}}}}});
    }
    return json_reply(404, Json{{"message", "no route " + m + " " + p}});
  };
}

// ---- TradeStation (API v3)
inline Json ts_order(const SimOrder &o) {
  static const std::map<std::string, std::string> st = {{"accepted", "ACK"}, {"partially_filled", "FPR"}, {"filled", "FLL"},
                                                         {"cancelled", "CAN"}, {"rejected", "REJ"}};
  Json j = {{"OrderID", o.id}, {"Status", st.at(o.status)}, {"FilledQuantity", std::to_string((long long)o.filled)},
            {"Quantity", std::to_string((long long)o.qty)}, {"Symbol", o.symbol}};
  if(o.filled > 0) j["FilledPrice"] = std::to_string(o.cost / o.filled);
  if(o.stop > 0) j["StopPrice"] = std::to_string(o.stop);
  return j;
}

inline Transport tradestation(SimBook &b, const std::string &host) {
  return [&b, host](const std::string &m, const std::string &url, const Headers &, const std::string &body, const std::string &) -> Reply {
    b.urls.push_back(url);
    if(url == "https://signin.tradestation.com/oauth/token") return token_reply(b);   // public-endpoint: TradeStation (test)
    if(b.unauth_next) {
      b.unauth_next = false;
      return json_reply(401, Json{{"Message", "Unauthorized"}});
    }
    if(b.rate_next) {
      b.rate_next = false;
      return json_reply(429, Json{{"Message", "Too many requests"}}, {{"Retry-After", "1"}});
    }
    if(Reply e; echo(b, e, "Message")) return e;
    std::string p = path_of(url, host);
    const std::string acct = "/v3/brokerage/accounts/SIM1234567M";
    if(m == "GET" && p == "/v3/brokerage/accounts")
      return json_reply(200, Json{{"Accounts", Json::array({Json{{"AccountID", "SIM1234567M"}, {"AccountType", "Margin"}}})}});
    if(m == "POST" && p == "/v3/orderexecution/orders") {
      b.places++;
      if(b.reject_next) {
        b.reject_next = false;
        return json_reply(200, Json{{"Errors", Json::array({Json{{"Error", "FAILED"}, {"Message", "Order rejected: insufficient buying power"}}})}});
      }
      Json j = Json::parse(body);
      SimOrder o;
      o.id = b.new_id();
      o.symbol = j["Symbol"];
      o.side = j["TradeAction"].get<std::string>() == "BUY" ? "buy" : "sell";
      o.qty = std::stod(j["Quantity"].get<std::string>());
      o.type = j["OrderType"];
      if(j.contains("LimitPrice")) o.limit = std::stod(j["LimitPrice"].get<std::string>());
      if(j.contains("StopPrice")) o.stop = std::stod(j["StopPrice"].get<std::string>());
      b.orders[o.id] = o;
      return json_reply(200, Json{{"Orders", Json::array({Json{{"OrderID", o.id}, {"Message", "Sent order"}}})}});
    }
    if(p.rfind("/v3/orderexecution/orders/", 0) == 0) {
      std::string id = p.substr(26);
      if(!b.orders.count(id)) return json_reply(404, Json{{"Message", "Order not found"}});
      SimOrder &o = b.orders[id];
      if(m == "DELETE") {
        o.status = "cancelled";
        return json_reply(200, Json{{"OrderID", id}});
      }
      if(m == "PUT") {
        Json j = Json::parse(body);
        if(j.contains("Quantity")) o.qty = std::stod(j["Quantity"].get<std::string>());
        if(j.contains("LimitPrice")) o.limit = std::stod(j["LimitPrice"].get<std::string>());
        if(j.contains("StopPrice")) o.stop = std::stod(j["StopPrice"].get<std::string>());
        return json_reply(200, Json{{"OrderID", id}});
      }
    }
    if(m == "GET" && p.rfind(acct + "/orders/", 0) == 0) {
      std::string id = p.substr(acct.size() + 8);
      if(!b.orders.count(id)) return json_reply(404, Json{{"Message", "Order not found"}});
      return json_reply(200, Json{{"Orders", Json::array({ts_order(b.orders[id])})}});
    }
    if(m == "GET" && p == acct + "/orders") {
      Json a = Json::array();
      for(const auto &kv : b.orders) a.push_back(ts_order(kv.second));
      return json_reply(200, Json{{"Orders", a}});
    }
    if(m == "GET" && p == acct + "/positions") {
      Json a = Json::array();
      for(const auto &kv : b.pos)
        if(kv.second != 0)
          a.push_back(Json{{"Symbol", kv.first}, {"Quantity", std::to_string((long long)std::abs(kv.second))},
                           {"LongShort", kv.second > 0 ? "Long" : "Short"}, {"AveragePrice", "10.00"}});
      return json_reply(200, Json{{"Positions", a}});
    }
    if(m == "GET" && p == acct + "/balances")
      return json_reply(200, Json{{"Balances", Json::array({Json{{"CashBalance", "25000"}, {"BuyingPower", "50000"}, {"Equity", "25000"}}})}});
    return json_reply(404, Json{{"Message", "no route " + m + " " + p}});
  };
}

}  // namespace sim

#endif
