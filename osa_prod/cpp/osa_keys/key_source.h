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
// Where OSA's keys and broker session tokens come from (a port of OOA's key source, owner 12/10/2026: OSA's key
// handling the same as OCA and OOA). docs/keys.md is the guide.
//
// API keys: the encrypted secrets database (automate/drsecrets.sh groups, loaded into the job's environment by
// automate/osa_keys.sh) is how OSA's managed jobs get them. secret() reads, in order:
//   1. the environment (drsecrets.sh, or a person's `read -rs`);
//   2. OSA's own encrypted key store (keystore.h, `osa_keystore`), opened once a process and unlocked by
//      a. OSA_KEYS_DB_PASSWORD (the store's password, itself loaded from the encrypted secrets database by
//         `osa_keys.sh osa-keys`, record osa/keys/db: read once, then removed from this process's environment),
//      b. OSA_KEYS_KEY_FILE (an EPDB key file), OSA_KEYS_RSA=1 (the user's EPDB RSA key;
//         OSA_KEYS_RSA_PASSPHRASE_FILE when it has one), or OSA_KEYS_SMARTCARD=1 (the PIN at a terminal),
//      c. else the saved KMS / vault / command settings (`osa_keystore kms setup`, unlock.h),
//      d. else the password, asked with no echo when a person runs the command at a terminal.
//      No password file: OSA_KEYS_PASSWORD_FILE (and `osa_keystore --password-file`) are refused with a message;
//      OSA keeps no password in a plain file.
//
// Broker session tokens (Webull's 2FA token, the Schwab / TradeStation OAuth tokens) are keys too: they live in the
// same encrypted store (session_token_get / session_token_put), never in a lasting plain file. A program that must
// hand one to a library as a file writes it only under runtime_dir() (/dev/shm, a 0700 folder of the user, mode
// 600) while it runs, and wipes it on exit.
//
// Never a plain text key file. A live trading key (a name with LIVE, TRADE, TRADING, a broker's name, BROKER) is
// refused by secret(); only the broker code reads one, through live_key().
// ----------------------------------------------------------- //
#ifndef OSA_KEYS_KEY_SOURCE_H
#define OSA_KEYS_KEY_SOURCE_H

#include <string>

namespace osa {
namespace keys {

// True when an environment variable name marks a live or trading account's key (LIVE, TRADE, TRADING, a broker's
// name, BROKER): secret() never returns one
bool is_live_key_name(const std::string &env_name);

// The keys database: $OSA_KEYS_DB, else ~/.config/osa/keys/osa_keys.ehd (never inside $OSA_DATA: the data folder is
// copied to the standby node)
std::string default_keys_db();

// The store record and field that hold an environment variable's key (false: not a name a record can have)
bool record_for(const std::string &env_name, std::string &record, std::string &field);

// A key, in memory only ("" when absent or refused; why says which, never a value). Always refuses a live key.
std::string secret(const std::string &env_name, std::string *why = nullptr);

// Live broker keys (12/10/2026, the same setup as OCA and OOA: no source switch, no owner's exception record): the
// code accepts a live key for the user's own account. The gates are the encrypted store (the environment first, then
// the store; never a plain file), the primary node only (automate/osa_keys.sh; the backup's store holds none) and the
// broker's runtime live switch (osa_trader/live_switch.h: off by default, on only with a typed confirm, then the
// limits, throttles and kill switch). osa_keys.sh drops the live keys of a broker whose live switch is off.

// A live broker key, for the broker code only: the environment, then the encrypted store, as secret(). Reading a key sends no order: whether the live host is called and whether live
// orders may be sent is the broker's live switch (osa_trader/live_switch.h, off by default).
std::string live_key(const std::string &env_name, std::string *why = nullptr);
// The primary-node rule of automate/osa_keys.sh: true on the node that opens the secrets database with its master key
// (DRSECRETS_KEY_SOURCE=master in ${DRSECRETS_DIR:-$HOME/.drsecrets}/drsecrets.conf) or one marked
// DRSECRETS_LIVE_KEYS_NODE=yes there; false (and why) elsewhere. live_key() applies it before the key store.
bool live_keys_node(std::string *why = nullptr);

// ---- broker session tokens
// The store record of a broker session token: "<api>/<mode>/token" (webull/paper/token, webull/live/token) or, for
// the OAuth brokers, "<api>/<mode>/oauth" (schwab/live/oauth). The value is in the record's notes field.
std::string session_token_record(const std::string &api, const std::string &mode, const std::string &kind = "token");
// The token, in memory only. true + value "" = the store has no such token yet; false = the store cannot be opened
// or read (why says which; never a value)
bool session_token_get(const std::string &record, std::string &value, std::string *why = nullptr);
// Save a refreshed token (the record is made when missing); false = not saved (why)
bool session_token_put(const std::string &record, const std::string &value, std::string *why = nullptr);
// Remove a token (a logout, a refused token); true when gone or never there
bool session_token_remove(const std::string &record, std::string *why = nullptr);

// The command line allows the password prompt (a person at a terminal); libraries and tests never prompt
void allow_password_prompt(bool allow);

// Take OSA_KEYS_DB_PASSWORD out of this process's environment at once (a program's start), kept in memory for the
// store's first open: no child forked before that open inherits it (review 12/10 PI2-8)
void take_store_password();

// Forget the opened store and every value read (tests; a new unlock on the next secret())
void reset_key_source();

}  // namespace keys
}  // namespace osa

#endif  // OSA_KEYS_KEY_SOURCE_H
