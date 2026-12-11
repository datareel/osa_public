// ----------------------------------------------------------- //
// C++ Source File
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
// The keys database's password from a KMS, a vault or a command (unlock.h)
// ----------------------------------------------------------- //
#include "unlock.h"

#include <filesystem>
#include <fstream>
#include <sstream>

#include "nlohmann/json.hpp"
#include "sysutil.h"

namespace fs = std::filesystem;

namespace osa {
namespace keys {

namespace {
const int kTimeout = 120;   // seconds for one tool run (a sign-in prompt in a browser is the tool's, not ours)

std::string first_line(const std::string &s) {
  std::string l = s.substr(0, s.find('\n'));
  if(!l.empty() && l.back() == '\r') l.pop_back();
  return l;
}

// The tool's own error line (never its output, which may hold the password)
std::string tool_error(const std::string &tool, const sys::ProgramResult &p) {
  if(!p.started) return "cannot run " + tool + (p.error.empty() ? "" : ": " + p.error);
  if(p.timed_out) return tool + " did not finish in " + std::to_string(kTimeout) + " s";
  std::string e = first_line(p.err);
  return tool + " failed (exit code " + std::to_string(p.exit_code) + ")" + (e.empty() ? "" : ": " + e);
}

void wipe_result(sys::ProgramResult &p) {
  sys::wipe(p.out);
  sys::wipe(p.err);
}

// A temporary file (mode 600): written, used, then zeroed and removed. In the user's private folder in memory
// (/dev/shm/osa-<uid>/unlock, sys::runtime_dir: never on a disk, gone at a reboot) when there is one, else the private
// keys folder (review 12/10 PI2-10: a process killed during the KMS call left the plain password on disk there)
struct TempFile {
  std::string path;
  bool make(const std::string &keys_dir, const std::string &data, std::string &error) {
    std::string err, dir;
    if(!sys::runtime_dir("unlock", dir, nullptr)) dir = keys_dir;
    if(!sys::make_private_dir(dir, &err)) {
      error = err;
      return false;
    }
    path = sys::path_join(dir, ".osa_unlock_" + std::to_string(sys::process_id()) + ".tmp");
    if(!sys::write_private_file(path, data, &err)) {
      error = err;
      path.clear();
      return false;
    }
    return true;
  }
  std::string read() const {
    std::ifstream f(fs::u8path(path), std::ios::binary);
    std::ostringstream ss;
    ss << f.rdbuf();
    return ss.str();
  }
  ~TempFile() {
    if(path.empty()) return;
    std::error_code ec;
    auto n = fs::file_size(fs::u8path(path), ec);
    std::string err;
    if(!ec && n > 0) sys::write_private_file(path, std::string(static_cast<std::size_t>(n), '\0'), &err);
    fs::remove(fs::u8path(path), ec);
  }
};

void chomp(std::string &s) {
  while(!s.empty() && (s.back() == '\n' || s.back() == '\r')) s.pop_back();
}

std::vector<std::string> aws_extra(const UnlockConfig &c) {
  std::vector<std::string> v;
  if(!c.region.empty()) v.insert(v.end(), {"--region", c.region});
  if(!c.profile.empty()) v.insert(v.end(), {"--profile", c.profile});
  return v;
}

const char kB64[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
}  // namespace

std::string base64_encode(const std::string &in) {
  std::string out;
  out.reserve((in.size() + 2) / 3 * 4);
  std::size_t i = 0;
  for(; i + 2 < in.size(); i += 3) {
    unsigned v = (static_cast<unsigned char>(in[i]) << 16) | (static_cast<unsigned char>(in[i + 1]) << 8) |
                 static_cast<unsigned char>(in[i + 2]);
    out += kB64[(v >> 18) & 63];
    out += kB64[(v >> 12) & 63];
    out += kB64[(v >> 6) & 63];
    out += kB64[v & 63];
  }
  if(i < in.size()) {
    unsigned v = static_cast<unsigned char>(in[i]) << 16;
    if(i + 1 < in.size()) v |= static_cast<unsigned char>(in[i + 1]) << 8;
    out += kB64[(v >> 18) & 63];
    out += kB64[(v >> 12) & 63];
    out += i + 1 < in.size() ? kB64[(v >> 6) & 63] : '=';
    out += '=';
  }
  return out;
}

bool base64_decode(const std::string &in, std::string &out) {
  out.clear();
  unsigned v = 0;
  int bits = 0;
  for(char c : in) {
    if(c == '=' || c == '\n' || c == '\r' || c == ' ') continue;
    const char *p = std::char_traits<char>::find(kB64, 64, c);
    if(!p) return false;
    v = (v << 6) | static_cast<unsigned>(p - kB64);
    bits += 6;
    if(bits >= 8) {
      bits -= 8;
      out += static_cast<char>((v >> bits) & 0xff);
    }
  }
  return true;
}

const std::vector<std::pair<std::string, std::string>> &unlock_providers() {
  static const std::vector<std::pair<std::string, std::string>> p = {
      {"aws", "AWS KMS (aws kms encrypt / decrypt; --key-id ID, optional --region, --profile)"},
      {"gcp", "Google Cloud KMS (gcloud kms encrypt / decrypt; --key projects/P/locations/L/keyRings/R/cryptoKeys/K)"},
      {"azure", "Azure Key Vault (az keyvault secret set / show; --vault NAME --secret NAME)"},
      {"vault", "HashiCorp Vault KV (vault kv put / get; --path PATH [--field password])"},
      {"command", "any command that prints the password on its first line (--command \"PROGRAM ARGS\")"},
  };
  return p;
}

std::string unlock_config_path(const std::string &keys_dir) { return sys::path_join(keys_dir, "osa_keys_unlock.json"); }

std::vector<std::string> split_command(const std::string &line) {
  std::vector<std::string> words;
  std::string w;
  bool in_word = false;
  char quote = 0;
  for(char c : line) {
    if(quote) {
      if(c == quote) quote = 0;
      else w += c;
    } else if(c == '"' || c == '\'') {
      quote = c;
      in_word = true;
    } else if(c == ' ' || c == '\t') {
      if(in_word) words.push_back(w);
      w.clear();
      in_word = false;
    } else {
      w += c;
      in_word = true;
    }
  }
  if(in_word) words.push_back(w);
  return words;
}

std::string unlock_tool(const UnlockConfig &c) {
  if(!c.tool.empty()) return c.tool;
  if(c.provider == "aws") return "aws";
  if(c.provider == "gcp") return "gcloud";
  if(c.provider == "azure") return "az";
  if(c.provider == "vault") return "vault";
  if(c.provider == "command" && !c.command.empty()) return c.command[0];
  return "";
}

bool check_unlock_config(const UnlockConfig &c, std::string &error) {
  if(c.provider == "aws") {
    if(c.key.empty()) error = "aws needs --key-id (a KMS key id, ARN or alias/NAME)";
  } else if(c.provider == "gcp") {
    if(c.key.rfind("projects/", 0) != 0 || c.key.find("/cryptoKeys/") == std::string::npos)
      error = "gcp needs --key projects/PROJECT/locations/LOCATION/keyRings/RING/cryptoKeys/KEY";
  } else if(c.provider == "azure") {
    if(c.vault_name.empty() || c.secret.empty()) error = "azure needs --vault NAME and --secret NAME";
  } else if(c.provider == "vault") {
    if(c.path.empty()) error = "vault needs --path (a KV path, e.g. secret/osa/keys)";
  } else if(c.provider == "command") {
    if(c.command.empty()) error = "command needs --command \"PROGRAM ARGS\"";
  } else {
    error = "no provider " + c.provider + " (aws, gcp, azure, vault, command)";
  }
  return error.empty();
}

bool load_unlock_config(const std::string &keys_dir, UnlockConfig &c, std::string &error) {
  c = UnlockConfig();
  const std::string f = unlock_config_path(keys_dir);
  std::error_code ec;
  if(!fs::exists(fs::u8path(f), ec)) return false;
  std::ifstream in(fs::u8path(f));
  nlohmann::json j = nlohmann::json::parse(in, nullptr, false);
  if(j.is_discarded() || !j.is_object()) {
    error = f + " is not JSON";
    return false;
  }
  c.provider = j.value("provider", "");
  c.key = j.value("key", "");
  c.region = j.value("region", "");
  c.profile = j.value("profile", "");
  c.vault_name = j.value("vault_name", "");
  c.secret = j.value("secret", "");
  c.path = j.value("path", "");
  c.field = j.value("field", "");
  c.ciphertext = j.value("ciphertext", "");
  c.tool = j.value("tool", "");
  if(j.contains("command") && j["command"].is_array())
    for(const auto &w : j["command"])
      if(w.is_string()) c.command.push_back(w.get<std::string>());
  if(!check_unlock_config(c, error)) {
    error = f + ": " + error;
    return false;
  }
  if((c.provider == "aws" || c.provider == "gcp") && c.ciphertext.empty()) {
    error = f + ": no ciphertext (run osa_keystore kms setup again)";
    return false;
  }
  return true;
}

bool save_unlock_config(const std::string &keys_dir, const UnlockConfig &c, std::string &error) {
  nlohmann::ordered_json j;
  j["provider"] = c.provider;
  j["note"] = "the keys database's password comes from this provider (osa_keystore kms); no secret is in this file";
  auto put = [&](const char *k, const std::string &v) {
    if(!v.empty()) j[k] = v;
  };
  put("key", c.key);
  put("region", c.region);
  put("profile", c.profile);
  put("vault_name", c.vault_name);
  put("secret", c.secret);
  put("path", c.path);
  put("field", c.field);
  put("tool", c.tool);
  if(!c.command.empty()) j["command"] = c.command;
  put("ciphertext", c.ciphertext);
  std::string err;
  if(!sys::make_private_dir(keys_dir, &err) || !sys::write_private_file(unlock_config_path(keys_dir), j.dump(2) + "\n", &err)) {
    error = err;
    return false;
  }
  return true;
}

bool unlock_store(UnlockConfig &c, const std::string &keys_dir, const std::string &password, std::string &error) {
  if(!check_unlock_config(c, error)) return false;
  if(c.provider == "command") return true;   // the person keeps it where the command reads it
  const std::string name = unlock_tool(c);   // in messages; the tool is run by its full path
  const std::string tool = sys::find_program(name);
  if(tool.empty()) {
    error = unlock_tool(c) + " not found: install it (and sign in)";
    return false;
  }
  sys::ProgramResult p;
  if(c.provider == "aws") {
    TempFile t;
    if(!t.make(keys_dir, password, error)) return false;
    std::vector<std::string> a = {tool, "kms", "encrypt", "--key-id", c.key, "--plaintext", "fileb://" + t.path,
                                  "--output", "text", "--query", "CiphertextBlob"};
    auto x = aws_extra(c);
    a.insert(a.end(), x.begin(), x.end());
    p = sys::run_program(a, "", kTimeout);
    if(!p.started || p.exit_code != 0 || p.timed_out) {
      error = tool_error(name, p);
      wipe_result(p);
      return false;
    }
    c.ciphertext = first_line(p.out);
    std::string check;
    if(c.ciphertext.empty() || !base64_decode(c.ciphertext, check)) {
      error = name + " gave no ciphertext";
      return false;
    }
    return true;
  }
  if(c.provider == "gcp") {
    TempFile t;   // the ciphertext comes back in a file (not secret); the password goes on standard input
    if(!t.make(keys_dir, "", error)) return false;
    p = sys::run_program({tool, "kms", "encrypt", "--key", c.key, "--plaintext-file", "-", "--ciphertext-file", t.path},
                              password, kTimeout);
    if(!p.started || p.exit_code != 0 || p.timed_out) {
      error = tool_error(name, p);
      wipe_result(p);
      return false;
    }
    std::string ct = t.read();
    if(ct.empty()) {
      error = name + " wrote no ciphertext";
      return false;
    }
    c.ciphertext = base64_encode(ct);
    return true;
  }
  if(c.provider == "azure") {
    TempFile t;
    if(!t.make(keys_dir, password, error)) return false;
    p = sys::run_program({tool, "keyvault", "secret", "set", "--vault-name", c.vault_name, "--name", c.secret, "--file",
                               t.path, "--output", "none"},
                              "", kTimeout);
  } else if(c.provider == "vault") {
    const std::string field = c.field.empty() ? "password" : c.field;
    p = sys::run_program({tool, "kv", "put", c.path, field + "=-"}, password, kTimeout);
  }
  bool ok = p.started && p.exit_code == 0 && !p.timed_out;
  if(!ok) error = tool_error(name, p);
  wipe_result(p);
  return ok;
}

bool unlock_fetch(const UnlockConfig &c, const std::string &keys_dir, std::string &password, std::string &error) {
  password.clear();
  if(!check_unlock_config(c, error)) return false;
  const std::string name = unlock_tool(c);   // in messages; the tool is run by its full path
  const std::string tool = sys::find_program(name);
  if(tool.empty()) {
    error = unlock_tool(c) + " not found: install it (and sign in), or name it with \"tool\" in " + unlock_config_path(keys_dir);
    return false;
  }
  sys::ProgramResult p;
  if(c.provider == "aws" || c.provider == "gcp") {
    std::string ct;
    if(!base64_decode(c.ciphertext, ct) || ct.empty()) {
      error = "the ciphertext in " + unlock_config_path(keys_dir) + " is not base64";
      return false;
    }
    TempFile t;
    if(!t.make(keys_dir, ct, error)) return false;
    if(c.provider == "aws") {
      std::vector<std::string> a = {tool, "kms", "decrypt", "--key-id", c.key, "--ciphertext-blob", "fileb://" + t.path,
                                    "--output", "text", "--query", "Plaintext"};
      auto x = aws_extra(c);
      a.insert(a.end(), x.begin(), x.end());
      p = sys::run_program(a, "", kTimeout);
      if(p.started && p.exit_code == 0 && !p.timed_out) {
        std::string b64 = first_line(p.out);
        bool ok = base64_decode(b64, password);
        sys::wipe(b64);
        wipe_result(p);
        if(!ok) {
          sys::wipe(password);
          error = name + " gave no base64 plaintext";
          return false;
        }
        chomp(password);
        return !password.empty() || (error = name + " gave an empty password", false);
      }
    } else {
      p = sys::run_program({tool, "kms", "decrypt", "--key", c.key, "--ciphertext-file", t.path, "--plaintext-file", "-"},
                                "", kTimeout);
    }
  } else if(c.provider == "azure") {
    p = sys::run_program({tool, "keyvault", "secret", "show", "--vault-name", c.vault_name, "--name", c.secret, "--query",
                               "value", "--output", "tsv"},
                              "", kTimeout);
  } else if(c.provider == "vault") {
    const std::string field = c.field.empty() ? "password" : c.field;
    p = sys::run_program({tool, "kv", "get", "-field=" + field, c.path}, "", kTimeout);
  } else {   // command: the first line of its output
    std::vector<std::string> a = c.command;
    a[0] = tool;
    p = sys::run_program(a, "", kTimeout);
  }
  if(!p.started || p.exit_code != 0 || p.timed_out) {
    error = tool_error(name, p);
    wipe_result(p);
    return false;
  }
  password = c.provider == "command" ? first_line(p.out) : p.out;
  wipe_result(p);
  chomp(password);
  if(password.empty()) {
    error = name + " gave an empty password";
    return false;
  }
  return true;
}

}  // namespace keys
}  // namespace osa
