// SPDX-License-Identifier: GPL-3.0-or-later
// api_bridge.h: a broker whose only API is a Python SDK (Webull's OpenAPI SDK), reached through ONE child process
// that speaks JSON lines (python/osa_broker/osa_broker/bridge.py). ooa_prod's bridge_broker.h, for stocks:
//
//   -> {"id": 7, "call": "place", "args": {"order": {...}}}
//   <- {"id": 7, "ok": true, "result": {...}}
//   <- {"id": 7, "ok": false, "error": {"message": "...", "status": 417, "code": "...", "class": "reject",
//                                       "retry_after": null}}
//
// Calls: account, positions, order, open_orders, place, cancel, replace, describe, session_token (no quote call).
// The keys go as the first line on the child's stdin only (never argv or the environment); the child's environment
// is a short clean list. The bridge is the only code that imports the SDK. A late answer to a request that timed out
// is skipped, never taken as the next request's answer.
#ifndef OSA_API_BRIDGE_H
#define OSA_API_BRIDGE_H

#include <sys/types.h>

#include <functional>
#include <string>
#include <utility>
#include <vector>

#include "api_broker.h"

namespace osa {
namespace brokerapi {

class BridgeBroker : public ApiBroker {
public:
  // argv: {"python3", "-m", "osa_broker.bridge", "--api", "webull", "--mode", "paper", "--state-dir", D};
  // pythonpath: <repo>/python/osa_broker
  BridgeBroker(const std::string &api, Mode mode, bool read_only, Capabilities caps, const std::vector<std::string> &argv,
               const std::string &pythonpath, double timeout_sec = 120,
               const std::vector<std::pair<std::string, std::string>> &keys = {});
  ~BridgeBroker() override;
  BridgeBroker(const BridgeBroker &) = delete;
  BridgeBroker &operator=(const BridgeBroker &) = delete;

  AccountSummary account() override;
  std::vector<ApiPosition> positions() override;
  OrderStatus order(const std::string &cid) override;
  std::vector<OrderStatus> open_orders() override;
  Json request(const std::string &call, const Json &args);
  // A renewed session secret (Webull's 2FA token) goes to the saver (the key store); asked after the first answer
  // and when the bridge closes. Without a saver the secret dies with the child.
  void set_session_saver(std::function<void(const std::string &, const std::string &)> saver) { saver_ = std::move(saver); }
  void save_session();

protected:
  OrderStatus do_place(const StockOrder &o) override;
  OrderStatus do_cancel(const std::string &cid) override;
  OrderStatus do_replace(const std::string &cid, const OrderChange &c) override;

private:
  std::string read_line();
  pid_t pid_ = -1;
  int wfd_ = -1, rfd_ = -1;
  long long id_ = 0;
  double timeout_;
  std::string buf_;
  std::function<void(const std::string &, const std::string &)> saver_;
  bool asked_session_ = false;
};

OrderStatus order_status_from_json(const Json &j);

}  // namespace brokerapi
}  // namespace osa

#endif
