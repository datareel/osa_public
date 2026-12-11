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

// osa_broker_login: the browser login of the OAuth brokers (Schwab, TradeStation) for the trader: prints the
// broker's sign-in page, the account owner signs in and pastes back the address the browser landed on (or its code),
// the tokens go to OSA's encrypted key store (record <api>/<mode>/oauth; the store's password from the secrets database,
// osa_keys.sh osa-keys). Run by hand, by the account owner only.
//
//   osa_broker_login --api schwab|tradestation --mode paper|live [--data-dir DIR]
//   osa_broker_login --api ... --mode ... --status          token state (times only, never a token)
//
// The client id / secret come from the environment (automate/osa_broker_login.sh loads them from the secrets
// database). Never prints a token or the client secret. Exit 0 ok, 1 failed, 64 usage.
#include <cstdio>
#include <iostream>
#include <random>

#include "broker_schwab.h"
#include "broker_tradestation.h"

using namespace otr;
using namespace otr::broker;
namespace fs = std::filesystem;

int main(int argc, char **argv) {
    std::string api, mode, data;
    bool status = false;
    for(int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto val = [&] { return i + 1 < argc ? std::string(argv[++i]) : std::string(); };
        if(a == "--api") api = val();
        else if(a == "--mode") mode = val();
        else if(a == "--data-dir") data = val();
        else if(a == "--status") status = true;
        else { std::fprintf(stderr, "usage: osa_broker_login --api schwab|tradestation --mode paper|live [--data-dir DIR] [--status]\n"); return 64; }
    }
    if((api != "schwab" && api != "tradestation") || (mode != "paper" && mode != "live")) {
        std::fprintf(stderr, "usage: osa_broker_login --api schwab|tradestation --mode paper|live [--data-dir DIR] [--status]\n");
        return 64;
    }
    if(api == "schwab" && mode != "live") { std::fprintf(stderr, "Schwab has no paper account: --mode live\n"); return 64; }
    if(data.empty()) data = http::env("OSA_DATA").empty() ? std::string(std::getenv("HOME")) + "/osa_data" : http::env("OSA_DATA");
    std::string mode_dir = (fs::path(data) / "trading" / api / mode).string();
    http::OAuthConfig c = api == "schwab" ? schwab::oauth_config() : tradestation::oauth_config();
    std::string tf = api == "schwab" ? schwab::token_file(mode_dir) : tradestation::token_file(mode_dir);
    try {
        if(status) {
            std::string plain = session_tokens::plaintext_refusal(tf, c.title + " OAuth token");
            if(!plain.empty()) { std::fprintf(stderr, "%s\n", plain.c_str()); return 1; }
            std::string rec = session_tokens::record(api, mode, "oauth"), v, why;
            if(!session_tokens::encrypted_store().get(rec, v, why)) { std::fprintf(stderr, "%s\n", why.c_str()); return 1; }
            if(v.empty()) { std::printf("%s %s: no login yet (%s)\n", c.title.c_str(), mode.c_str(), rec.c_str()); return 1; }
            J t;
            reg::loads(v, t);
            session_tokens::wipe(v);
            double now = (double)std::time(nullptr);
            auto when = [&](const char *k) -> std::string {
                if(!t.contains(k) || !t[k].is_number()) return "-";
                return fmt("%.1f h", (t[k].get<double>() - now) / 3600.0);
            };
            std::printf("%s %s: access token %s left, refresh token %s left, login %s\n", c.title.c_str(), mode.c_str(), when("expires_at").c_str(),
                        t.contains("refresh_expires_at") ? when("refresh_expires_at").c_str() : (t.contains("refresh_token") ? "no expiry" : "none"),
                        t.contains("login_time") ? fmt("%.1f h ago", (now - t["login_time"].get<double>()) / 3600.0).c_str() : "-");
            return 0;
        }
        if(c.client_id.empty() || c.client_secret.empty()) {
            std::fprintf(stderr, "the %s client id / secret are not in the environment (run automate/osa_broker_login.sh)\n", c.title.c_str());
            return 1;
        }
        http::OAuth auth(c, tf, http::curl_transport(20));
        std::random_device rd;
        std::string state = std::to_string(rd()) + std::to_string(rd());
        std::printf("1. Open this page in a browser and sign in to %s:\n\n   %s\n\n", c.title.c_str(), auth.login_url(state).c_str());
        std::printf("2. After the sign-in the browser goes to %s?code=... (the page itself may not load).\n", c.redirect_uri.c_str());
        std::printf("   Paste that whole address here and press Enter:\n> ");
        std::fflush(stdout);
        std::string line;
        if(!std::getline(std::cin, line) || strip(line).empty()) { std::fprintf(stderr, "nothing pasted\n"); return 1; }
        if(line.find("state=") != std::string::npos && line.find("state=" + state) == std::string::npos) {
            std::fprintf(stderr, "the address is from another login (state does not match): run the login again\n");
            return 1;
        }
        auth.login_with(line);
        std::printf("%s %s: signed in; tokens saved in OSA's encrypted key store (%s)\n", c.title.c_str(), mode.c_str(), auth.record().c_str());
        return 0;
    } catch(const std::exception &e) {
        std::fprintf(stderr, "%s login failed: %s\n", c.title.c_str(), e.what());
        return 1;
    }
}
