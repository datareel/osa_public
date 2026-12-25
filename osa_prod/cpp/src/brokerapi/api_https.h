// SPDX-License-Identifier: GPL-3.0-or-later
// api_https.h: the HTTPS transport of the REST broker adapters (Alpaca, Schwab, TradeStation), on libcurl, and the
// gate every call passes before anything leaves the process. Webull is not here: it runs through its own bridge.
//
// Linked only into the broker adapters' library (osa_lib_broker_https) and what builds an adapter (the PROD venue): a
// target that includes this header without linking that library does not compile (OSA_BROKER_NET), and CTest
// broker_https_isolation checks that the data programs carry none of it. osa_prod makes no market-data call: the gate only
// lets a call through to a broker's TRADING and OAuth paths (broker_hosts()); every other host and path is refused.
//
// Before every attempt the gate checks, and refuses with the reason (BrokerError class config, nothing sent):
//   1. etc/broker_network.json says {"enabled": true} (the data root's copy when there is one, else the repo's;
//      the repo ships it off). Missing, not JSON, an unknown key or a non-boolean: off.
//   2. the core's PROD conditions for this transport's mode (docs/live_path.md: run_mode paper / live, live_limits,
//      a promotion record, the owner's switch), asked of the PROD layer right then. A paper transport needs the core
//      to run paper; a live transport needs it to run live.
//   3. the URL: https only, no user, no port, a host of this API at this mode (a paper host for paper, a live host
//      for live, never the other), a path under one of that host's trading / OAuth prefixes.
//
// The transport: TLS 1.2 or later, the peer certificate and host name always verified (there is no switch to turn
// that off; tests trust a local test CA and connect to a loopback port, nothing else), no proxy, no redirects, no
// .netrc, connect and total timeouts, a cap on the answer's size, retries (with a short backoff) only for GETs and
// only on no answer or a 5xx; a POST / PUT / PATCH / DELETE is sent once. Every request carries an X-Request-ID
// (the caller's when given; the same on a GET's retries); the caller's headers (keys, client order ids) go as they
// are. The log line of a call has the method, host, path (no query), status, time, size and request ids: never a
// header value or a body, and the values of key / token headers are redacted from every line and error.
#ifndef OSA_API_HTTPS_H
#define OSA_API_HTTPS_H

#ifndef OSA_BROKER_NET
#error "api_https.h: link osa_lib_broker_https (the broker adapters' HTTPS transport) to use it; data code never does"
#endif

#include <cstddef>
#include <functional>
#include <string>
#include <vector>

#include "api_http.h"

namespace osa {
namespace brokerapi {

// etc/broker_network.json: {"schema": "broker_network/1", "enabled": false, "description": "..."}
struct NetworkSwitch {
  bool enabled = false;
  std::string path;   // the file read ("" = none found)
  std::string why;    // why it is off, or "enabled in <path>"
};
std::string broker_network_path(const std::string &repo, const std::string &prod_data);   // the one that counts
NetworkSwitch load_broker_network(const std::string &repo, const std::string &prod_data);

// The hosts an API may be called on at a mode, each with its trading / OAuth path prefixes (empty: no such account)
struct BrokerHost {
  std::string host;
  std::vector<std::string> paths;
};
std::vector<BrokerHost> broker_hosts(const std::string &api, Mode mode);

// The gate of one transport (one API at one mode, for one core)
struct NetGate {
  std::string api;
  Mode mode = Mode::Paper;
  std::string repo, prod_data;                      // where etc/broker_network.json is read (before every attempt)
  std::function<std::string(Mode)> prod;         // "" = the core's PROD conditions hold for this mode, else why
};
// "" = go; else why the call is refused (nothing is sent)
std::string net_gate_check(const NetGate &g, const std::string &method, const std::string &url);

struct HttpsOptions {
  long connect_timeout_ms = 5000;
  long timeout_ms = 15000;                       // the whole call
  int get_retries = 2;                           // extra attempts of a GET (no answer or 5xx); writes: none
  long retry_backoff_ms = 250;                   // doubled each retry
  std::size_t max_response_bytes = 4u << 20;     // a longer answer is cut and refused
  std::function<void(const std::string &)> log;  // one redacted line per attempt (nullptr: no log)
  // Tests only: connect every call to this port on the loopback address and trust this CA file (the broker host
  // name is still checked against the certificate). 0 = the real host, the system's CA store.
  int loopback_port = 0;
  std::string loopback_ca_file;
};

// The transport: throws BrokerError (config) when the gate refuses; a Reply with status 0 and an error when no
// answer came (TLS refused, timeout, connection, too large)
Transport https_transport(NetGate gate, HttpsOptions o = HttpsOptions());

std::string https_library_version();   // "libcurl 8.x.y (OpenSSL/...)"

}  // namespace brokerapi
}  // namespace osa

#endif
