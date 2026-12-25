// SPDX-License-Identifier: GPL-3.0-or-later
// api_rest.h: the C++ REST adapters (stocks), each modeled on the old OSA's cpp/osa_trader/broker_<api>.h for the
// API's quirks. The host always comes from the mode in code, never a setting, so paper keys never reach a live host.
// Every error text is redacted. No adapter asks for quotes, bars or snapshots.
//
// Alpaca (Trading API v2)
//   paper https://paper-api.alpaca.markets, live https://api.alpaca.markets. Keys ALPACA_<MODE>_KEY_ID / (public-endpoint: Alpaca)
//   ALPACA_<MODE>_SECRET (headers). Orders limit / stop / market, time_in_force day; extended_hours on a limit only
//   (a stop outside 09:30-16:00 is not taken: the guard refuses entries there). client_order_id is ours and read
//   back by it. A replace (PATCH) makes a new Alpaca order: the chain is kept in <state>/order_map.json and the
//   filled quantity of a chain is the sum over it. The live account must be a CASH account (the old OSA rule).
// Schwab (Trader API, OAuth 2)
//   NO paper account: a paper Schwab broker is refused (the core runs virtual or live). Host
//   https://api.schwabapi.com. Keys SCHWAB_APP_KEY / SCHWAB_APP_SECRET (the app), SCHWAB_REFRESH_TOKEN (the login's (public-endpoint: Schwab)
//   refresh token: about 7 days, log in again weekly), SCHWAB_ACCOUNT_NUMBER (which account). Access token 30 min,
//   in memory. Orders LIMIT / STOP / MARKET, duration DAY, session NORMAL or SEAMLESS (extended: limit only).
//   Schwab keeps no client order id: ours -> its ids in the order map; a replace is a PUT of the whole order and
//   makes a new id.
// TradeStation (API v3, OAuth 2)
//   paper = the simulator https://sim-api.tradestation.com, live https://api.tradestation.com. Keys (public-endpoint: TradeStation)
//   TRADESTATION_CLIENT_ID / _CLIENT_SECRET, TRADESTATION_REFRESH_TOKEN, TRADESTATION_<MODE>_ACCOUNT_ID. Access
//   token 20 min, in memory. Orders Limit / StopMarket / Market, Duration DAY or DYP (extended: limit only). No
//   client order id: ours -> its id in the order map; a replace keeps the id.
#ifndef OSA_API_REST_H
#define OSA_API_REST_H

#include <memory>
#include <string>

#include "api_http.h"

namespace osa {
namespace brokerapi {

class AlpacaBroker : public ApiBroker {
public:
  AlpacaBroker(Mode mode, std::string key_id, std::string secret, Transport http, std::string state_dir, bool read_only = false);
  AccountSummary account() override;
  std::vector<ApiPosition> positions() override;
  OrderStatus order(const std::string &cid) override;
  std::vector<OrderStatus> open_orders() override;
  static Json order_body(const StockOrder &o);
  static OrderStatus parse_order(const Json &j);

protected:
  OrderStatus do_place(const StockOrder &o) override;
  OrderStatus do_cancel(const std::string &cid) override;
  OrderStatus do_replace(const std::string &cid, const OrderChange &c) override;

private:
  Json call(const std::string &what, const std::string &method, const std::string &path, const Json *body = nullptr);
  std::string host_, key_, secret_;
  Transport http_;
  IdMap ids_;
};

class SchwabBroker : public ApiBroker {
public:
  SchwabBroker(Mode mode, std::shared_ptr<OAuth> auth, std::string account_number, Transport http, std::string state_dir,
               bool read_only = false);
  AccountSummary account() override;
  std::vector<ApiPosition> positions() override;
  OrderStatus order(const std::string &cid) override;
  std::vector<OrderStatus> open_orders() override;
  static Json order_body(const StockOrder &o);
  static std::string norm_status(const Json &o);

protected:
  OrderStatus do_place(const StockOrder &o) override;
  OrderStatus do_cancel(const std::string &cid) override;
  OrderStatus do_replace(const std::string &cid, const OrderChange &c) override;

private:
  Reply raw(const std::string &what, const std::string &method, const std::string &path, const std::string &body = "");
  Json call(const std::string &what, const std::string &method, const std::string &path, const std::string &body = "");
  std::string account_hash();
  OrderStatus read_chain(const std::string &cid);
  std::shared_ptr<OAuth> auth_;
  std::string want_, hash_, state_dir_;
  Transport http_;
  IdMap ids_;
  Json specs_;   // cid -> the order body last sent (a replace is a PUT of the whole order)
};

class TradeStationBroker : public ApiBroker {
public:
  TradeStationBroker(Mode mode, std::shared_ptr<OAuth> auth, std::string account_id, Transport http, std::string state_dir,
                     bool read_only = false);
  AccountSummary account() override;
  std::vector<ApiPosition> positions() override;
  OrderStatus order(const std::string &cid) override;
  std::vector<OrderStatus> open_orders() override;
  static Json order_body(const StockOrder &o, const std::string &account);
  static std::string norm_status(const Json &o);

protected:
  OrderStatus do_place(const StockOrder &o) override;
  OrderStatus do_cancel(const std::string &cid) override;
  OrderStatus do_replace(const std::string &cid, const OrderChange &c) override;

private:
  Json call(const std::string &what, const std::string &method, const std::string &path, const Json *body = nullptr);
  std::string account_id();
  OrderStatus parse(const Json &o, const std::string &cid) const;
  std::shared_ptr<OAuth> auth_;
  std::string host_, want_, acct_, acct_type_;
  Transport http_;
  IdMap ids_;
};

// shared JSON readers (a number may come as text)
std::optional<double> jnum(const Json &o, const char *k);
std::string jstr(const Json &o, const char *k);

}  // namespace brokerapi
}  // namespace osa

#endif
