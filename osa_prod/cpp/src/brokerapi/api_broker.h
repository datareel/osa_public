// SPDX-License-Identifier: GPL-3.0-or-later
// api_broker.h: the broker accounts' one interface (stocks), for the PROD (paper / live) path. The same design as
// ooa_prod's cpp/src/broker/broker.h (error classes, redaction, a write guard in the base class that no adapter can
// skip, live orders off in code), so OSA and OOA can share one broker layer later (the shared pieces are listed in
// the internal notes). Modeled on the old OSA's cpp/osa_trader/broker_*.h for each API's quirks.
//
// Adapters: Alpaca (C++ REST), Webull (the Python SDK through one bridge process), Schwab and TradeStation (C++
// REST, OAuth 2). Trading API only: there is NO quote, bar or snapshot call here or in any adapter (osa_prod makes no
// market-data call, CTest no_market_data_feeds). The REST adapters' HTTPS transport (api_https.h) sends nothing
// until the owner's network switch (etc/broker_network.json, off as shipped) and the core's PROD conditions allow
// it; tests run on recorded / mock answers, in memory or over a loopback HTTPS mock.
//
// Keys: from the process environment only (loaded from the encrypted key store by the PROD core's own process),
// never a file, argv or a log line; every error text is redacted.
#ifndef OSA_API_BROKER_H
#define OSA_API_BROKER_H

#include <chrono>
#include <functional>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"

namespace osa {
namespace brokerapi {

using Json = nlohmann::json;

// Live order calls (place, cancel, replace) are refused until the owner's go: a reviewed code change, never a setting
constexpr bool kLiveOrdersEnabled = false;
constexpr long long kMaxQuantity = 100000;

enum class Mode { Paper, Live };
const char *mode_name(Mode m);
bool parse_mode(const std::string &s, Mode &out);

// error_class: what the caller does next (ooa_prod / the old OSA's classes)
//   reject  this order is refused (bad price / quantity, buying power, duplicate id, not found): don't resend as is
//   auth    keys or token wrong / expired: stop and tell the owner
//   rate    too many requests (ours or the broker's): wait (retry_after when known)
//   infra   network, timeout, 5xx, a cut answer: a write may or may not have been taken; read the order again
//   config  refused in our own code (live write, read-only, no key, no transport, not built): nothing was sent
//   bridge  the Python bridge itself failed
struct BrokerError : std::runtime_error {
  int status = 0;
  std::string code;
  std::string error_class;
  double retry_after = -1;
  BrokerError(const std::string &msg, const std::string &cls, int st = 0, std::string c = "")
      : std::runtime_error(msg), status(st), code(std::move(c)), error_class(cls) {}
};
std::string classify(int status, const std::string &code, const std::string &message);
std::string mask_account(const std::string &id);   // "****1234"

class Redactor {
public:
  void add(const std::string &secret) {
    if(secret.size() >= 4) secrets_.push_back(secret);
  }
  std::string operator()(std::string s) const;

private:
  std::vector<std::string> secrets_;
};

// One stock order. client_order_id: 1-32 of [A-Za-z0-9_-] (Webull's limit, the shortest)
struct StockOrder {
  std::string client_order_id;
  std::string symbol;
  std::string side = "buy";         // buy | sell
  long long quantity = 0;
  std::string type = "limit";       // market | limit | stop
  std::optional<double> limit_price, stop_price;
  std::string tif = "day";
  bool extended_hours = false;      // pre / post market (limit orders only at every broker here)
  std::string validate() const;
  Json to_json() const;
  static bool from_json(const Json &j, StockOrder &out, std::string *why);
};
// A change of a working order (replace): the new quantity and price(s); unset = unchanged
struct OrderChange {
  std::optional<long long> quantity;
  std::optional<double> limit_price, stop_price;
  Json to_json() const;
};
std::string price_text(double p);   // two decimals at or above 1, else four

// Normalized order states: new accepted partially_filled filled cancelled rejected expired unknown
struct OrderStatus {
  std::string client_order_id, broker_order_id, status = "unknown";
  double filled_qty = 0;
  std::optional<double> avg_fill_price;
  Json raw;
  bool terminal() const { return status == "filled" || status == "cancelled" || status == "rejected" || status == "expired"; }
  Json to_json() const;
};

struct AccountSummary {
  std::string account_id, account_type;   // CASH / MARGIN as the broker says
  std::optional<double> cash, buying_power, equity;
  Json to_json() const;                   // the account id masked
};

struct ApiPosition {
  std::string symbol;
  double quantity = 0;   // short < 0
  std::optional<double> avg_price;
  Json to_json() const;
};

// What an adapter's broker can and can't do (the venue and the guard read these)
struct Capabilities {
  bool paper = true;                  // a paper / sandbox endpoint (Schwab: none)
  bool native_client_ids = true;      // the broker keeps our client_order_id (else an id map file)
  bool stops_outside_regular = false; // a resting stop order in pre / post market
};

// A per-process call budget (every read and write): a token bucket; over it a call is refused as "rate" before any
// transport is used (the broker's own limits: the old OSA's RateBudget). now() is injectable for tests.
class CallBudget {
public:
  CallBudget(double capacity = 10, double per_sec = 2) : cap_(capacity), per_(per_sec), tokens_(capacity) {}
  bool take(double now_sec);
  double wait_for() const { return tokens_ >= 1 || per_ <= 0 ? 0 : (1 - tokens_) / per_; }   // seconds until one call is free
  std::function<double()> now;
  std::function<void(double)> sleep;   // A455: a write waits its turn (empty: the real clock's sleep; tests set both)
private:
  double cap_, per_, tokens_;
  double last_ = -1;
};

class ApiBroker {
public:
  ApiBroker(std::string api, Mode mode, bool read_only, Capabilities caps)
      : api_(std::move(api)), mode_(mode), read_only_(read_only || (mode == Mode::Live && !kLiveOrdersEnabled)), caps_(caps) {}
  virtual ~ApiBroker() = default;
  const std::string &api() const { return api_; }
  Mode mode() const { return mode_; }
  bool read_only() const { return read_only_; }
  const Capabilities &caps() const { return caps_; }
  std::string describe() const;

  // reads (every mode)
  virtual AccountSummary account() = 0;
  virtual std::vector<ApiPosition> positions() = 0;
  virtual OrderStatus order(const std::string &client_order_id) = 0;   // reject (404) when the broker doesn't know it
  virtual std::vector<OrderStatus> open_orders() = 0;

  // writes: the guard, then the adapter's own call
  OrderStatus place(const StockOrder &o);
  OrderStatus cancel(const std::string &client_order_id);
  OrderStatus replace(const std::string &client_order_id, const OrderChange &c);
  // The operator's switches, asked right before every write ("" = go, else why not; thrown as config, nothing sent)
  using Guard = std::function<std::string(const std::string &what)>;
  void set_guard(Guard g) { guard_ = std::move(g); }
  CallBudget &budget() { return budget_; }

protected:
  virtual OrderStatus do_place(const StockOrder &o) = 0;
  virtual OrderStatus do_cancel(const std::string &client_order_id) = 0;
  virtual OrderStatus do_replace(const std::string &client_order_id, const OrderChange &c) = 0;
  void writable(const std::string &what) const;
  // one call of the budget. A read over it throws rate; a write (place, cancel, replace) waits its turn, 5 s at most
  // (A455: closing several positions at once ran out of calls, and the sales over it were refused). So does a read made
  // inside a write: a cancel reads the order before and after, and a refusal there lost the answer.
  void spend(const std::string &what, bool write = false);
  Redactor redact_;

private:
  std::string api_;
  Mode mode_;
  bool writing_ = false;   // a place, cancel or replace is running
  bool read_only_;
  Capabilities caps_;
  Guard guard_;
  CallBudget budget_;
};

}  // namespace brokerapi
}  // namespace osa

#endif
