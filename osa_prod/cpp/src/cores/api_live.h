// SPDX-License-Identifier: GPL-3.0-or-later
// api_live.h: the live side of the api backend (api_model.h): the key from the key store (news_keys.h:
// etc/key_map.json record ai/alt, field api_key -> a key store group and variable; names only in the file) and the
// kill switch gate. No transport is shipped in this public build (the vendor call is a stub): live_api_deps hands
// none, so an api core makes no call and reads no key. Linked into the manager only.
#ifndef OSA_API_LIVE_H
#define OSA_API_LIVE_H

#include <functional>
#include <string>

#include "api_model.h"

namespace osa {

// The kill switch as an AI backend's gate (the api and the live CLI backends of a SIP AI core, A87): "kill switch on
// (<HALT's own text>)" while $OSA_PROD_DATA/brokers/HALT is there (broker_switches.h; an unreadable brokers folder counts
// as halted), else ""
std::function<std::string()> ai_halt_gate(const std::string &prod_data);
// The key (lazy: no key store read until a call passes the gates) and the kill switch gate of prod_data. The transport
// is left empty here (not shipped): set ApiDeps::post to an AiPost of your own to make calls.
ApiDeps live_api_deps(const std::string &prod_data, const std::string &repo);

}  // namespace osa

#endif
