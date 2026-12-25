// SPDX-License-Identifier: GPL-3.0-or-later
#include "api_registry.h"

#include <filesystem>

#include "api_bridge.h"
#include "api_rest.h"

namespace fs = std::filesystem;

namespace osa {
namespace brokerapi {

namespace {
std::string upper(std::string s) {
  for(char &c : s) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
  return s;
}
}  // namespace

const std::vector<ApiInfo> &apis() {
  static const std::vector<ApiInfo> a = {
      {"alpaca", "Alpaca", "cpp", "Trading API v2 over REST", true, true},
      {"webull", "Webull", "python", "the Webull OpenAPI Python SDK behind the JSON-lines bridge", true, true},
      {"schwab", "Charles Schwab", "cpp", "Trader API over REST, OAuth 2 (no paper account)", false, true},
      {"tradestation", "TradeStation", "cpp", "API v3 over REST, OAuth 2 (paper = the simulator)", true, true},
  };
  return a;
}

const ApiInfo *api_info(const std::string &name) {
  for(const auto &a : apis())
    if(a.name == name) return &a;
  return nullptr;
}

std::vector<KeySpec> keys_for(const std::string &api, Mode mode) {
  std::string m = upper(mode_name(mode));
  if(api == "alpaca") return {{"ALPACA_" + m + "_KEY_ID", true, "the key id"}, {"ALPACA_" + m + "_SECRET", true, "the secret"}};
  if(api == "webull")
    return {{"WEBULL_" + m + "_APP_KEY", true, "the app key"},
            {"WEBULL_" + m + "_APP_SECRET", true, "the app secret"},
            {"WEBULL_" + m + "_ACCOUNT_ID", mode == Mode::Live, "the account (required live)"},
            {"WEBULL_" + m + "_SESSION_TOKEN", false, "the saved 2FA session token (else a new approval in the app)"}};
  if(api == "schwab")
    return {{"SCHWAB_APP_KEY", true, "the app's client id"},
            {"SCHWAB_APP_SECRET", true, "the app's client secret"},
            {"SCHWAB_REFRESH_TOKEN", true, "the login's refresh token (renewed weekly)"},
            {"SCHWAB_ACCOUNT_NUMBER", false, "which account, when the login sees several"}};
  if(api == "tradestation")
    return {{"TRADESTATION_CLIENT_ID", true, "the app's client id"},
            {"TRADESTATION_CLIENT_SECRET", true, "the app's client secret"},
            {"TRADESTATION_REFRESH_TOKEN", true, "the login's refresh token"},
            {"TRADESTATION_" + m + "_ACCOUNT_ID", false, "which account, when the login sees several"}};
  return {};
}

std::string key_group(const std::string &api, Mode mode) {
  if(api == "alpaca") return std::string("alpaca-") + mode_name(mode);
  return api;
}

std::vector<KeyCheck> key_check(const std::string &api, Mode mode, const std::function<std::string(const std::string &)> &env) {
  std::vector<KeyCheck> out;
  for(const auto &k : keys_for(api, mode)) {
    KeyCheck c;
    c.name = k.name;
    c.what = k.what;
    c.required = k.required;
    c.present = env && !env(k.name).empty();
    out.push_back(c);
  }
  return out;
}

std::unique_ptr<ApiBroker> make_api_broker(const std::string &api, Mode mode, const MakeOptions &o) {
  const ApiInfo *info = api_info(api);
  if(!info) throw BrokerError("no broker '" + api + "' (alpaca, webull, schwab, tradestation)", "config");
  if(mode == Mode::Paper && !info->paper) throw BrokerError(api + " has no paper account: run the core virtual or live", "config");
  auto env = [&](const std::string &k) { return o.env ? o.env(k) : std::string(); };
  for(const auto &c : key_check(api, mode, o.env))
    if(c.required && !c.present) throw BrokerError(api + " " + mode_name(mode) + ": " + c.name + " is not in this process's environment", "config");
  if(!o.state_dir.empty()) {
    std::error_code ec;
    fs::create_directories(o.state_dir, ec);
  }
  std::string m = upper(mode_name(mode));
  std::unique_ptr<ApiBroker> b;
  if(api == "alpaca") {
    b = std::make_unique<AlpacaBroker>(mode, env("ALPACA_" + m + "_KEY_ID"), env("ALPACA_" + m + "_SECRET"), o.http, o.state_dir, o.read_only);
  } else if(api == "schwab") {
    auto auth = std::make_shared<OAuth>("https://api.schwabapi.com/v1/oauth/token", env("SCHWAB_APP_KEY"), env("SCHWAB_APP_SECRET"),   // public-endpoint: Schwab
                                        env("SCHWAB_REFRESH_TOKEN"), "SCHWAB_REFRESH_TOKEN", o.http, o.now, o.save_key);
    b = std::make_unique<SchwabBroker>(mode, auth, env("SCHWAB_ACCOUNT_NUMBER"), o.http, o.state_dir, o.read_only);
  } else if(api == "tradestation") {
    auto auth = std::make_shared<OAuth>("https://signin.tradestation.com/oauth/token", env("TRADESTATION_CLIENT_ID"),   // public-endpoint: TradeStation
                                        env("TRADESTATION_CLIENT_SECRET"), env("TRADESTATION_REFRESH_TOKEN"),
                                        "TRADESTATION_REFRESH_TOKEN", o.http, o.now, o.save_key);
    b = std::make_unique<TradeStationBroker>(mode, auth, env("TRADESTATION_" + m + "_ACCOUNT_ID"), o.http, o.state_dir, o.read_only);
  } else {   // webull: the bridge; its keys over stdin
    std::vector<std::pair<std::string, std::string>> keys;
    for(const auto &k : keys_for(api, mode))
      if(!env(k.name).empty()) keys.push_back({k.name, env(k.name)});
    std::vector<std::string> argv = o.bridge_argv;
    if(argv.empty()) argv = {o.python, "-m", "osa_broker.bridge", "--api", api, "--mode", mode_name(mode), "--state-dir", o.state_dir};
    if(o.read_only) argv.push_back("--read-only");
    auto bb = std::make_unique<BridgeBroker>(api, mode, o.read_only, Capabilities{true, true, false}, argv,
                                             (fs::path(o.repo_dir) / "python" / "osa_broker").string(), o.bridge_timeout_sec, keys);
    if(o.save_key) bb->set_session_saver(o.save_key);
    b = std::move(bb);
  }
  if(o.now) b->budget().now = o.now;
  return b;
}

}  // namespace brokerapi
}  // namespace osa
