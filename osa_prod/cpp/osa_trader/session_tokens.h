// ----------------------------------------------------------- //
// C++ Header File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 12/10/2026
// Date Last Modified: 12/10/2026
// Copyright (c) 2001-2026 DataReel Software Development
// ----------------------------------------------------------- //
/*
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

// session_tokens.h: where the trader's brokers keep their session tokens (owner 12/10/2026: a broker session token
// is a key, so it is encrypted at rest, the same way as OOA). Webull's 2FA token and the Schwab / TradeStation OAuth
// tokens live in OSA's encrypted key store (cpp/osa_keys, `osa_keystore`; records webull/<mode>/token,
// <api>/<mode>/oauth, field notes), never in a lasting plain file. The trader holds a token in memory only; the C++
// Webull broker needs no token file at all (it is a port of the SDK, not the SDK).
//
// A plain token file left from before (trading/webull/<mode>/token/token.txt, trading/<api>/<mode>/token/oauth.json)
// is refused, with a message naming the one-time migration (automate/osa_webull_2fa_migrate.sh), which imports it
// into the store, reads it back and shreds it.
//
// Lock files (no secret in them) go to the user's private folder in memory, /dev/shm/osa-<uid> (osa_keys sysutil
// runtime_dir), so the broker token folders on disk stay empty.
//
// Tests give a Store of their own (an in-memory map: memory_store()), never the person's key store.
#ifndef OSA_TRADER_SESSION_TOKENS_H
#define OSA_TRADER_SESSION_TOKENS_H

#include <sys/stat.h>

#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>

#include "key_source.h"
#include "sysutil.h"

namespace session_tokens {

// get: true + "" = no token saved yet; false = the store cannot be read (why). put: false = not saved (why).
struct Store {
    std::function<bool(const std::string &record, std::string &value, std::string &why)> get;
    std::function<bool(const std::string &record, const std::string &value, std::string &why)> put;
    std::string name = "OSA's encrypted key store";
};

// The default: OSA's encrypted key store (unlocked by OSA_KEYS_DB_PASSWORD from `osa_keys.sh osa-keys`, or the other
// osa_keys unlock settings)
inline Store encrypted_store() {
    Store s;
    s.get = [](const std::string &r, std::string &v, std::string &why) { return osa::keys::session_token_get(r, v, &why); };
    s.put = [](const std::string &r, const std::string &v, std::string &why) { return osa::keys::session_token_put(r, v, &why); };
    return s;
}

// Tests: tokens in a map of this process only
inline Store memory_store(std::shared_ptr<std::map<std::string, std::string>> m = nullptr) {
    if(!m) m = std::make_shared<std::map<std::string, std::string>>();
    auto mu = std::make_shared<std::mutex>();
    Store s;
    s.name = "a test store in memory";
    s.get = [m, mu](const std::string &r, std::string &v, std::string &) {
        std::lock_guard<std::mutex> l(*mu);
        auto it = m->find(r);
        v = it == m->end() ? std::string() : it->second;
        return true;
    };
    s.put = [m, mu](const std::string &r, const std::string &v, std::string &) {
        std::lock_guard<std::mutex> l(*mu);
        (*m)[r] = v;
        return true;
    };
    return s;
}

inline std::string record(const std::string &api, const std::string &mode, const std::string &kind = "token") {
    return osa::keys::session_token_record(api, mode, kind);
}

// "" when no plain token file is at path; else the refusal (the file is never read)
inline std::string plaintext_refusal(const std::string &path, const std::string &what) {
    struct stat st;
    if(path.empty() || ::lstat(path.c_str(), &st) != 0) return "";
    return "a plain text " + what + " file is at " + path + ": tokens are kept only in OSA's encrypted key store now. "
           "Run the one-time migration (it imports the file, checks it and shreds it): "
           "automate/osa_webull_2fa_migrate.sh --dry-run, then automate/osa_webull_2fa_migrate.sh";
}

// The private folder in memory for this broker's lock files: /dev/shm/osa-<uid>/<sub> (0700); "" + why when refused
inline std::string runtime_dir(const std::string &sub, std::string &why) {
    std::string d;
    if(!osa::sys::runtime_dir(sub, d, &why)) return "";
    return d;
}

// Zero a token held in memory before it is freed
inline void wipe(std::string &s) { osa::sys::wipe(s); }

}  // namespace session_tokens

#endif  // OSA_TRADER_SESSION_TOKENS_H
