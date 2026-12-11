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
// Where OSA's keys and broker session tokens come from (key_source.h; a port of OOA's key source)
// ----------------------------------------------------------- //
#include "key_source.h"

#include <cctype>
#include <filesystem>
#include <iostream>
#include <fstream>
#include <sstream>
#include <map>
#include <memory>
#include <mutex>
#include <sys/stat.h>
#include <unistd.h>

#include "keystore.h"
#include "sysutil.h"
#include "unlock.h"

namespace fs = std::filesystem;

namespace osa {
namespace keys {

namespace {
struct Source {
  std::mutex mu;
  bool tried = false, prompt = false;
  std::string open_error;
  std::unique_ptr<KeyStore> ks;
  std::map<std::string, std::string> values;   // env name -> value ("" = not in the store)
  std::string held_pw;                         // the store password taken out of the environment at start (PI2-8)
};

Source &source() {
  static Source s;
  return s;
}

std::string trim_right(std::string s) {
  while(!s.empty() && std::isspace(static_cast<unsigned char>(s.back()))) s.pop_back();
  return s;
}

// Open the store once (the caller holds the lock): false and s.open_error when it cannot be opened
bool open_store(Source &s) {
  if(s.tried) return s.ks != nullptr;
  s.tried = true;
  const std::string db = default_keys_db();
  std::error_code ec;
  if(!fs::exists(db, ec)) {
    s.open_error = "no keys database at " + db + " (make one with: osa_keystore init)";
    return false;
  }
  const std::string folder = fs::path(db).parent_path().string();
  Auth auth;
  // no password file: OSA keeps no password in a plain file (refused, never read)
  if(!sys::env("OSA_KEYS_PASSWORD_FILE").empty()) {
    s.open_error = "OSA_KEYS_PASSWORD_FILE is not supported: no password file (OSA keeps no password in a plain file; "
                   "use OSA_KEYS_DB_PASSWORD from the encrypted secrets store, a KMS / vault / command unlock, a key file, RSA or a smart card)";
    return false;
  }
  std::string kf = sys::env("OSA_KEYS_KEY_FILE");
  // the store's password from the encrypted secrets database (osa_keys.sh osa-keys): read once, then out of this
  // process's environment, so no child it starts inherits it
  std::string dbpw = sys::env("OSA_KEYS_DB_PASSWORD");
  ::unsetenv("OSA_KEYS_DB_PASSWORD");
  if(dbpw.empty()) dbpw.swap(s.held_pw);       // taken at start by take_store_password()
  sys::wipe(s.held_pw);
  s.held_pw.clear();
  while(!dbpw.empty() && (dbpw.back() == '\n' || dbpw.back() == '\r')) dbpw.pop_back();
  if(!dbpw.empty()) {
    auth.method = Auth::Method::Password;
    auth.password = dbpw;
    sys::wipe(dbpw);
  } else if(!kf.empty()) {
    auth.method = Auth::Method::KeyFile;
    auth.file = kf;
  } else if(sys::env("OSA_KEYS_RSA") == "1") {
    auth.method = Auth::Method::Rsa;
    auth.rsa_passphrase_file = sys::env("OSA_KEYS_RSA_PASSPHRASE_FILE");
  } else if(sys::env("OSA_KEYS_SMARTCARD") == "1") {
    std::string pin;
    if(!s.prompt || !sys::read_hidden("smart card PIN: ", pin) || pin.empty()) {
      s.open_error = "OSA_KEYS_SMARTCARD=1 needs a person at a terminal for the PIN";
      return false;
    }
    auth.method = Auth::Method::SmartCard;
    auth.smartcard_slot = sys::env("OSA_KEYS_SMARTCARD_SLOT");
    auth.smartcard_cert_id = sys::env("OSA_KEYS_SMARTCARD_CERT_ID");
    auth.smartcard_provider = sys::env("OSA_KEYS_SMARTCARD_PROVIDER");
    auth.password = pin;
    sys::wipe(pin);
  } else {
    UnlockConfig c;
    std::string err;
    if(load_unlock_config(folder, c, err)) {
      std::string pw;
      if(!unlock_fetch(c, folder, pw, err)) {
        s.open_error = c.provider + " unlock: " + err;
        return false;
      }
      auth.password = pw;
      sys::wipe(pw);
    } else if(!err.empty()) {
      s.open_error = err;
      return false;
    } else {
      std::string pw;
      if(!s.prompt || !sys::read_hidden("OSA keys database password: ", pw) || pw.empty()) {
        s.open_error = "the keys database " + db + " is locked: no unlock method (OSA_KEYS_DB_PASSWORD from `osa_keys.sh osa-keys`, "
                       "OSA_KEYS_KEY_FILE, OSA_KEYS_RSA=1, `osa_keystore kms setup`, or a person at a terminal)";
        return false;
      }
      auth.password = pw;
      sys::wipe(pw);
    }
  }
  s.ks.reset(new KeyStore(db, auth));
  auth.wipe();
  if(!s.ks->tool_found()) {
    s.open_error = "epdb_auth_tool not found (" + s.ks->tool() + "): install EPDB";
    s.ks.reset();
    return false;
  }
  return true;
}
}  // namespace

bool is_live_key_name(const std::string &env_name) {
  std::string u;
  for(char ch : env_name) u += static_cast<char>(std::toupper(static_cast<unsigned char>(ch)));
  for(const char *w : {"LIVE", "TRADE", "TRADING", "SCHWAB", "TRADESTATION", "WEBULL", "BROKER"})
    if(u.find(w) != std::string::npos) return true;
  return false;
}

std::string default_keys_db() {
  std::string e = sys::env("OSA_KEYS_DB");
  if(!e.empty()) return e;
  return sys::path_join(sys::path_join(sys::path_join(sys::home_dir(), ".config/osa"), "keys"), "osa_keys.ehd");
}

bool record_for(const std::string &env_name, std::string &record, std::string &field) {
  record.clear();
  field = "password";
  if(env_name == "APCA_API_KEY_ID") {
    record = "alpaca";
    field = "username";
    return true;
  }
  if(env_name == "APCA_API_SECRET_KEY") {
    record = "alpaca";
    return true;
  }
  std::string r;
  for(char ch : env_name) r += static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
  for(const char *end : {"_api_key", "_key", "_token"}) {
    std::string e = end;
    if(r.size() > e.size() && r.compare(r.size() - e.size(), e.size(), e) == 0) {
      r.erase(r.size() - e.size());
      break;
    }
  }
  if(!valid_name(r)) return false;
  record = r;
  return true;
}

namespace {
std::string lookup(const std::string &env_name, std::string *why);
}

std::string secret(const std::string &env_name, std::string *why) {
  if(env_name.empty()) {
    if(why) *why = "no key variable named";
    return "";
  }
  if(is_live_key_name(env_name)) {
    if(why) *why = env_name + " names a live trading key: secret() never returns one (only the broker code reads a live key, through live_key())";
    return "";
  }
  return lookup(env_name, why);
}

namespace {
// The node rule of automate/osa_keys.sh for the key store path (review 12/10 PI2-7): live keys only on the primary,
// the node that opens the secrets database with its master key (DRSECRETS_KEY_SOURCE=master in
// ${DRSECRETS_DIR:-$HOME/.drsecrets}/drsecrets.conf), or a node the owner marks DRSECRETS_LIVE_KEYS_NODE=yes there.
// No readable conf: not the primary (fails closed).
std::string conf_value(const std::string &line, const std::string &name) {
  std::string t = line;
  size_t b = t.find_first_not_of(" \t");
  if(b == std::string::npos) return "\x01";
  t = t.substr(b);
  if(t.rfind("export ", 0) == 0) t = t.substr(7);
  if(t.rfind(name + "=", 0) != 0) return "\x01";
  std::string v = t.substr(name.size() + 1);
  size_t c = v.find_first_of(" \t#;");
  if(!v.empty() && (v[0] == '"' || v[0] == '\'')) {
    size_t e = v.find(v[0], 1);
    v = e == std::string::npos ? v.substr(1) : v.substr(1, e - 1);
  } else if(c != std::string::npos) {
    v = v.substr(0, c);
  }
  return v;
}
}  // namespace

bool live_keys_node(std::string *why) {
  std::string dir = sys::env("DRSECRETS_DIR");
  if(dir.empty()) dir = sys::path_join(sys::env("HOME"), ".drsecrets");
  std::string conf = sys::path_join(dir, "drsecrets.conf");
  std::ifstream f(conf);
  std::string source, node, line;
  while(f && std::getline(f, line)) {
    std::string v = conf_value(line, "DRSECRETS_KEY_SOURCE");
    if(v != "\x01") source = v;
    v = conf_value(line, "DRSECRETS_LIVE_KEYS_NODE");
    if(v != "\x01") node = v;
  }
  if(source == "master" || node == "yes") return true;
  if(why) *why = "this node is a backup node (" + conf + ": DRSECRETS_KEY_SOURCE is not master and DRSECRETS_LIVE_KEYS_NODE is not yes): "
                 "live keys stay on the primary, none is read from OSA's key store here";
  return false;
}

std::string live_key(const std::string &env_name, std::string *why) {
  if(env_name.empty()) {
    if(why) *why = "no key variable named";
    return "";
  }
  // the environment: automate/osa_keys.sh already applied the node and switch rules before exporting it
  std::string k = trim_right(sys::env(env_name.c_str()));
  if(!k.empty()) return k;
  // OSA's key store: the same node rule as osa_keys.sh (a backup node never reads a live key, PI2-7)
  if(!live_keys_node(why)) return "";
  return lookup(env_name, why);
}

namespace {
std::string lookup(const std::string &env_name, std::string *why) {
  std::string k = trim_right(sys::env(env_name.c_str()));
  if(!k.empty()) return k;
  std::string record, field;
  if(!record_for(env_name, record, field)) {
    if(why) *why = "no key: " + env_name + " is not set";
    return "";
  }
  Source &s = source();
  std::lock_guard<std::mutex> lock(s.mu);
  auto it = s.values.find(env_name);
  if(it == s.values.end()) {
    std::string v;
    if(open_store(s)) {
      Result r = s.ks->get(record, field, v);
      if(!r.ok) {
        sys::wipe(v);
        if(r.code != 3) {   // 3: no such record (a key the person did not store); anything else is worth saying
          if(why) *why = "no key: " + env_name + " is not set, and the keys database: " + r.error;
          return "";
        }
      }
    }
    it = s.values.emplace(env_name, trim_right(v)).first;
    sys::wipe(v);
  }
  if(it->second.empty() && why) {
    *why = "no key: " + env_name + " is not set (keys come only from the environment or OSA's encrypted keys database: " +
           (s.ks ? "no " + record + " " + field + " there; osa_keystore set " + record : s.open_error) + ")";
  }
  return it->second;
}
}  // namespace

std::string session_token_record(const std::string &api, const std::string &mode, const std::string &kind) {
  return api + "/" + mode + "/" + kind;
}

bool session_token_get(const std::string &record, std::string &value, std::string *why) {
  value.clear();
  Source &s = source();
  std::lock_guard<std::mutex> lock(s.mu);
  if(!open_store(s)) {
    if(why) *why = "the encrypted keys database: " + s.open_error;
    return false;
  }
  std::string v;
  Result r = s.ks->get(record, "notes", v);
  if(!r.ok) {
    sys::wipe(v);
    if(r.code == 3) return true;   // no such record: no token saved yet
    if(why) *why = "the encrypted keys database (" + record + "): " + r.error;
    return false;
  }
  value = trim_right(v);
  sys::wipe(v);
  return true;
}

bool session_token_put(const std::string &record, const std::string &value, std::string *why) {
  Source &s = source();
  std::lock_guard<std::mutex> lock(s.mu);
  if(!open_store(s)) {
    if(why) *why = "the encrypted keys database: " + s.open_error;
    return false;
  }
  Result r = s.ks->set(record, {{"notes", value}});
  if(!r.ok && why) *why = "the encrypted keys database (" + record + "): " + r.error;
  return r.ok;
}

bool session_token_remove(const std::string &record, std::string *why) {
  Source &s = source();
  std::lock_guard<std::mutex> lock(s.mu);
  if(!open_store(s)) {
    if(why) *why = "the encrypted keys database: " + s.open_error;
    return false;
  }
  Result r = s.ks->remove(record);
  if(r.ok || r.code == 3) return true;
  if(why) *why = "the encrypted keys database (" + record + "): " + r.error;
  return false;
}

void allow_password_prompt(bool allow) {
  Source &s = source();
  std::lock_guard<std::mutex> lock(s.mu);
  s.prompt = allow;
}

void take_store_password() {
  Source &s = source();
  std::lock_guard<std::mutex> lock(s.mu);
  std::string pw = sys::env("OSA_KEYS_DB_PASSWORD");
  ::unsetenv("OSA_KEYS_DB_PASSWORD");
  if(!pw.empty()) {
    sys::wipe(s.held_pw);
    s.held_pw.swap(pw);
  }
  sys::wipe(pw);
}

void reset_key_source() {
  Source &s = source();
  std::lock_guard<std::mutex> lock(s.mu);
  for(auto &kv : s.values) sys::wipe(kv.second);
  s.values.clear();
  s.ks.reset();
  s.tried = false;
  s.open_error.clear();
}

}  // namespace keys
}  // namespace osa
