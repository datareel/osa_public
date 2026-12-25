// SPDX-License-Identifier: GPL-3.0-or-later
// api_registry.h: the broker accounts a core's "broker" may name, the keys each needs, and the factory
// (ooa_prod's broker_apis.h, the old OSA's "keep the future as open as possible"). One row per API:
//   alpaca        C++ REST              paper + live
//   webull        Python SDK, bridge    paper (sandbox) + live
//   schwab        C++ REST, OAuth 2     live only (no paper account: the core runs virtual or live)
//   tradestation  C++ REST, OAuth 2     paper (simulator) + live
// Keys: the environment of the ONE process that runs the PROD core, loaded there from the encrypted key store
// (key store groups from `osa broker groups`; the loader for that process is not written yet), never a file, argv or a
// log. The Webull keys go on to the bridge over its stdin only. `osa broker check` reports the names a process
// would need and whether its environment has them, never a value.
#ifndef OSA_API_REGISTRY_H
#define OSA_API_REGISTRY_H

#include <functional>
#include <memory>
#include <string>
#include <vector>

#include "api_http.h"

namespace osa {
namespace brokerapi {

struct ApiInfo {
  std::string name, title, lang, how;
  bool paper = true;
  bool built = true;
};
const std::vector<ApiInfo> &apis();
const ApiInfo *api_info(const std::string &name);

struct KeySpec {
  std::string name;
  bool required = true;
  std::string what;
};
std::vector<KeySpec> keys_for(const std::string &api, Mode mode);
std::string key_group(const std::string &api, Mode mode);   // the drsecrets group that holds them

struct KeyCheck {
  std::string name, what;
  bool required = true, present = false;
};
// names only: whether env has each key (a value is never returned or printed)
std::vector<KeyCheck> key_check(const std::string &api, Mode mode, const std::function<std::string(const std::string &)> &env);

struct MakeOptions {
  std::string state_dir;                                   // <root>/brokers/<api>/<mode> (order maps, ids)
  std::string repo_dir;                                    // python/osa_broker for the bridge
  std::string python = "python3";
  std::vector<std::string> bridge_argv;                    // tests: the bridge command (a mock bridge)
  double bridge_timeout_sec = 120;
  Transport http = no_transport();                         // as shipped: no call can leave the process
  std::function<std::string(const std::string &)> env;     // the process environment (keys)
  std::function<void(const std::string &, const std::string &)> save_key;   // a renewed token -> the key store
  std::function<double()> now;                             // tests: the clock of OAuth and the call budget
  bool read_only = false;
};

// The broker of an API at a mode; throws BrokerError (config) when it can't be made (unknown, no paper account,
// a key missing)
std::unique_ptr<ApiBroker> make_api_broker(const std::string &api, Mode mode, const MakeOptions &o);

}  // namespace brokerapi
}  // namespace osa

#endif
