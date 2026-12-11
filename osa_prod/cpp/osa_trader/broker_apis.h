/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// broker_apis.h: the registry of the trader's broker APIs (the owner 11/18: "keep the future as open as possible").
// One row per broker the trade setting `api` may name. A built broker trades (webull: Python SDK bridge, alpaca: C++
// REST); a slot that is not built yet is a framework: settings may name it, the trader takes no new orders through it
// (broker_off says why) and no connection is made. Adding a broker = a C++ Broker class (broker.h interface, like
// broker_alpaca.h), its row here marked built, and its case in osa_trader.cpp real_broker(). osa_prod has no Python
// broker adapters (removed 11/20). Shared by every model's trader (SIP, TAM, FAM).
#ifndef OSA_TRADER_BROKER_APIS_H
#define OSA_TRADER_BROKER_APIS_H

#include <fstream>
#include <string>
#include <vector>

namespace otr {
namespace broker {

struct ApiInfo {
    const char *name, *title;
    bool built;           // a C++ broker (or Webull's own bridge)
    const char *how;      // how the broker is reached / logs in (for docs and the framework message)
};

inline const std::vector<ApiInfo> &apis() {
    static const std::vector<ApiInfo> A = {
        {"webull", "WeBull", true, "OpenAPI app key + secret, C++ (broker_webull.h, webull_sign.h)"},
        {"alpaca", "Alpaca", true, "REST API key + secret, C++ (broker_alpaca.h); live read-only"},
        {"ibkr", "Interactive Brokers", false, "framework slot for a C++ adapter (the TWS API through IB Gateway, logged in by the account owner; paper 4002, live 4001)"},
        {"tradier", "Tradier", false, "REST API with a long-lived access token"},
        {"schwab", "Schwab", true, "Trader API, OAuth (osa_broker_login weekly), C++ (broker_schwab.h); live only, read-only"},
        {"tradestation", "TradeStation", true, "API v3, OAuth (osa_broker_login once), C++ (broker_tradestation.h); simulator = paper, live read-only"},
        {"public", "Public.com", false, "REST API key"},
        {"etrade", "E*TRADE", false, "framework slot for a C++ adapter (REST API, OAuth 1 token renewed daily)"},
    };
    return A;
}
inline const ApiInfo *api_info(const std::string &name) {
    for(const auto &a : apis()) if(name == a.name) return &a;
    return nullptr;
}
inline bool usable(const ApiInfo &a, const std::string & = "") { return a.built; }

inline std::string api_names() {
    std::string s;
    for(const auto &a : apis()) s += (s.empty() ? "" : ", ") + std::string(a.name);
    return s;
}

}  // namespace broker
}  // namespace otr

#endif
