// SPDX-License-Identifier: GPL-3.0-or-later
// api_http.h: one HTTPS call for the REST brokers, as a Transport function (ooa_prod's broker_http.h). The real
// transport is api_https.h (libcurl: TLS and host name always checked, no redirects) behind the network gate
// (etc/broker_network.json, off as shipped, and the core's PROD conditions), given to the adapters by the PROD
// venue only. no_transport() refuses every call before anything leaves the process (the registry's default).
// Tests swap in a scripted transport, or the real one to a loopback HTTPS mock.
//
// OAuth 2 (Schwab, TradeStation): the refresh token from the key store is traded for a short-lived access token,
// kept in memory only; a new refresh token the broker hands back goes to a saver (the key store), never a file.
#ifndef OSA_API_HTTP_H
#define OSA_API_HTTP_H

#include <functional>
#include <map>
#include <string>
#include <utility>
#include <vector>

#include "api_broker.h"

namespace osa {
namespace brokerapi {

using Headers = std::vector<std::pair<std::string, std::string>>;

struct Reply {
  int status = 0;     // 0: no answer (error says why)
  std::string text;
  Json body;          // parsed JSON (null when empty or not JSON)
  Headers headers;
  std::string error;
  std::string header(const std::string &name) const;   // case-insensitive, "" when absent
  double retry_after() const;                          // -1 when absent
};

// method, url, headers, body, content type
using Transport = std::function<Reply(const std::string &, const std::string &, const Headers &, const std::string &,
                                      const std::string &)>;

// The transport of this build: every call refused (config), nothing sent
Transport no_transport();

std::string url_part(const std::string &s);
std::string form_encode(const std::vector<std::pair<std::string, std::string>> &fields);
// A BrokerError from a failed reply (class from classify(); the message must be redacted by the caller)
BrokerError reply_error(const std::string &what, const Reply &r, const std::string &code, const std::string &msg);

// OAuth 2 refresh-token flow (the old OSA's broker_http.h OAuth): access tokens in memory only
class OAuth {
public:
  // now: seconds (injectable); saver: a renewed refresh token for the key store (name, value)
  OAuth(std::string token_url, std::string client_id, std::string client_secret, std::string refresh_token,
        std::string refresh_name, Transport http, std::function<double()> now = nullptr,
        std::function<void(const std::string &, const std::string &)> saver = nullptr);
  std::string access_token(Redactor &redact);   // a valid access token (refreshed when within 60 s of expiry)
  void invalidate() { expires_ = 0; }           // after a 401: the next call refreshes
  int refreshes() const { return refreshes_; }

private:
  std::string url_, id_, secret_, refresh_, refresh_name_, access_;
  Transport http_;
  std::function<double()> now_;
  std::function<void(const std::string &, const std::string &)> saver_;
  double expires_ = 0;
  int refreshes_ = 0;
};

// Our client_order_id -> the broker's order ids (a replace may make a new one: the newest is last), for brokers that
// don't keep our id (Schwab, TradeStation) or whose replace makes a new order (Alpaca). <state dir>/order_map.json,
// ids only (no secret, no account number); written before the call returns, so a restart finds every order.
class IdMap {
public:
  explicit IdMap(std::string state_dir);
  void add(const std::string &cid, const std::string &broker_id);
  const std::vector<std::string> *chain(const std::string &cid) const;
  std::string newest(const std::string &cid) const;
  std::string cid_of(const std::string &broker_id) const;
  const std::map<std::string, std::vector<std::string>> &all() const { return ids_; }

private:
  void save() const;
  std::string path_;
  std::map<std::string, std::vector<std::string>> ids_;
};

}  // namespace brokerapi
}  // namespace osa

#endif
