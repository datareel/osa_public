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
// Optional: the keys database's password from a key management service, a vault or any command (`osa_keystore kms`).
// The default stays EPDB with no other service: nothing here runs unless the person sets it up.
//
// The settings: the keys folder's osa_keys_unlock.json (mode 600; no secret in it). Providers, each through its own
// command line tool (no cloud SDK is built into OSA; the person installs and signs in to the tool):
//
//   aws      AWS KMS:              aws kms encrypt / decrypt (key id or ARN; optional region, profile). The
//                                  ciphertext (base64) is kept in the settings; it is useless without the KMS key.
//   gcp      Google Cloud KMS:     gcloud kms encrypt / decrypt (the key's full resource name). Ciphertext as aws.
//   azure    Azure Key Vault:      az keyvault secret set / show (vault name, secret name). The vault keeps it.
//   vault    HashiCorp Vault (KV): vault kv put / get (path, field; VAULT_ADDR / VAULT_TOKEN as the tool reads
//                                  them). The vault keeps it.
//   command  any command:          its first line of output is the password (a password manager's CLI, a
//                                  script). OSA stores nothing; the person keeps the password where the command
//                                  reads it.
//
// The password never goes in a command's arguments (other users can see them). It goes on the tool's standard
// input (gcloud, vault), or in a temporary file in the private keys folder, mode 600, zeroed and removed at once
// (aws fileb://, az --file: those tools take no standard input). Output is held in memory and wiped after use.
// ----------------------------------------------------------- //
#ifndef OSA_KEYS_UNLOCK_H
#define OSA_KEYS_UNLOCK_H

#include <string>
#include <vector>

namespace osa {
namespace keys {

struct UnlockConfig {
  std::string provider;           // aws, gcp, azure, vault, command
  std::string key;                // aws: key id / ARN / alias; gcp: projects/P/locations/L/keyRings/R/cryptoKeys/K
  std::string region, profile;    // aws (optional)
  std::string vault_name, secret; // azure
  std::string path, field;        // vault (field defaults to "password")
  std::vector<std::string> command;   // command: the program and its arguments (run with no shell)
  std::string ciphertext;         // aws, gcp: base64
  std::string tool;               // the tool's path ("" = found on the PATH)
};

// The providers and a one line description each
const std::vector<std::pair<std::string, std::string>> &unlock_providers();
// The settings file in a keys folder
std::string unlock_config_path(const std::string &keys_dir);
// Read the settings: false when there are none; error set when the file is bad
bool load_unlock_config(const std::string &keys_dir, UnlockConfig &c, std::string &error);
bool save_unlock_config(const std::string &keys_dir, const UnlockConfig &c, std::string &error);
// Check the provider's settings are complete (error says what is missing)
bool check_unlock_config(const UnlockConfig &c, std::string &error);
// Split a command line into words: spaces separate, "..." and '...' group; no shell meaning
std::vector<std::string> split_command(const std::string &line);
// The tool a provider runs (aws, gcloud, az, vault, or the command's program)
std::string unlock_tool(const UnlockConfig &c);

// Store the password with the provider (aws / gcp: c.ciphertext is filled; azure / vault: written to the vault;
// command: nothing is stored). keys_dir holds any temporary file. The password is wiped by the caller.
bool unlock_store(UnlockConfig &c, const std::string &keys_dir, const std::string &password, std::string &error);
// Get the password from the provider, in memory only (the caller wipes it)
bool unlock_fetch(const UnlockConfig &c, const std::string &keys_dir, std::string &password, std::string &error);

// base64 (standard alphabet, padded), for the aws and gcp ciphertext
std::string base64_encode(const std::string &in);
bool base64_decode(const std::string &in, std::string &out);

}  // namespace keys
}  // namespace osa

#endif  // OSA_KEYS_UNLOCK_H
