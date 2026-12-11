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
// The standalone API key database (keystore.h).
// ----------------------------------------------------------- //
#include "keystore.h"

#include <algorithm>
#include <cctype>
#include <filesystem>
#include <sstream>

#include "sysutil.h"

namespace fs = std::filesystem;

namespace osa {
namespace keys {

void Auth::wipe() { sys::wipe(password); }

const std::vector<std::string> &field_names() {
  static const std::vector<std::string> f = {"username", "password", "previous-password", "security-questions",
                                             "account-information", "website-link", "notes"};
  return f;
}

bool valid_name(const std::string &name) {
  if(name.empty() || name.size() > 64) return false;
  for(char c : name)
    if(!(std::isalnum(static_cast<unsigned char>(c)) || c == '_' || c == '-' || c == '.' || c == '/')) return false;
  return name[0] != '-';
}

namespace {
// A value goes on one line of epdb_auth_tool's input: \n, \t and \\ are its escapes
std::string escape(const std::string &v) {
  std::string o;
  o.reserve(v.size());
  for(char c : v) {
    if(c == '\\') o += "\\\\";
    else if(c == '\n') o += "\\n";
    else if(c == '\t') o += "\\t";
    else if(c == '\r') continue;
    else o += c;
  }
  return o;
}

std::string first_line(const std::string &s) {
  std::string l = s.substr(0, s.find('\n'));
  if(!l.empty() && l.back() == '\r') l.pop_back();
  return l;
}
}  // namespace

KeyStore::KeyStore(std::string db, Auth auth, std::string tool) : db_(std::move(db)), auth_(std::move(auth)) {
  if(tool.empty()) tool = sys::env("OSA_EPDB_AUTH_TOOL");
  if(tool.empty()) tool = sys::find_program("epdb_auth_tool");
  if(tool.empty()) tool = "/usr/bin/epdb_auth_tool";
  tool_ = tool;
}

bool KeyStore::tool_found() const { return !sys::find_program(tool_).empty(); }

Result KeyStore::run(std::vector<std::string> args, std::string input, std::string *out) {
  Result r;
  std::vector<std::string> argv = {tool_, "--non-interactive", "--quiet"};
  std::string pre;
  switch(auth_.method) {
  case Auth::Method::Password:
    argv.push_back("--password-fd=0");
    pre = auth_.password + "\n";
    break;
  case Auth::Method::KeyFile:
    argv.push_back("--key=" + auth_.file);
    break;
  case Auth::Method::Rsa:
    argv.push_back("--rsa-key");
    if(!auth_.rsa_passphrase_file.empty()) argv.push_back("--rsa-key-passphrase-file=" + auth_.rsa_passphrase_file);
    break;
  case Auth::Method::SmartCard:   // the PIN on the first line of standard input, never an argument
    argv.push_back("--smartcard");
    argv.push_back("--smartcard-pin-fd=0");
    if(!auth_.smartcard_slot.empty()) argv.push_back("--smartcard-slot=" + auth_.smartcard_slot);
    if(!auth_.smartcard_cert_id.empty()) argv.push_back("--smartcard-cert-id=" + auth_.smartcard_cert_id);
    if(!auth_.smartcard_provider.empty()) argv.push_back("--smartcard-provider=" + auth_.smartcard_provider);
    pre = auth_.password + "\n";
    break;
  }
  argv.insert(argv.end(), args.begin(), args.end());
  argv.push_back(db_);
  std::string all = pre + input;
  sys::ProgramResult p = sys::run_program(argv, all);
  sys::wipe(all);
  sys::wipe(pre);
  sys::wipe(input);
  if(!p.started) {
    r.code = -1;
    r.error = p.error.empty() ? "cannot run " + tool_ : p.error;
    return r;
  }
  r.code = p.exit_code;
  r.ok = p.exit_code == 0;
  if(!r.ok) {
    // epdb_auth_tool's errors name files and records, never a value
    std::string e = first_line(p.err);
    if(e.rfind("ERROR: ", 0) == 0) e = e.substr(7);
    r.error = e.empty() ? "epdb_auth_tool exit code " + std::to_string(p.exit_code) : e;
  }
  if(out) *out = std::move(p.out);
  sys::wipe(p.out);
  return r;
}

Result KeyStore::create() {
  Result r;
  std::string err;
  fs::path dir = fs::u8path(db_).parent_path();
  if(!dir.empty() && !sys::make_private_dir(dir.u8string(), &err)) {
    r.code = 7;
    r.error = err;
    return r;
  }
  std::error_code ec;
  if(fs::exists(fs::u8path(db_), ec)) {
    r.code = 1;
    r.error = db_ + " exists already";
    return r;
  }
  if(auth_.method == Auth::Method::KeyFile && !fs::exists(fs::u8path(auth_.file), ec)) {
    fs::path kd = fs::u8path(auth_.file).parent_path();
    if(!kd.empty() && !sys::make_private_dir(kd.u8string(), &err)) {
      r.code = 7;
      r.error = err;
      return r;
    }
    sys::ProgramResult g = sys::run_program({tool_, "--non-interactive", "--quiet", "--generate-key-file=" + auth_.file}, "");
    if(!g.started || g.exit_code != 0) {
      r.code = g.started ? g.exit_code : -1;
      r.error = "could not make the key file " + auth_.file + (g.err.empty() ? "" : ": " + first_line(g.err));
      return r;
    }
  }
  std::string db_name = fs::u8path(db_).stem().u8string();
  return run({"--create-db=" + db_name}, "", nullptr);
}

Result KeyStore::list(std::vector<std::string> &names) {
  names.clear();
  std::string out;
  Result r = run({"--db-list", "--field=1"}, "", &out);
  if(!r.ok && r.code == 1 && r.error.find("No objects exported") != std::string::npos) {   // an empty database
    r.ok = true;
    r.code = 0;
    r.error.clear();
    return r;
  }
  if(r.ok) {
    std::istringstream is(out);
    std::string l;
    while(std::getline(is, l)) {
      if(!l.empty() && l.back() == '\r') l.pop_back();
      if(!l.empty()) names.push_back(l);
    }
    std::sort(names.begin(), names.end());
  }
  return r;
}

Result KeyStore::set(const std::string &name, const std::vector<std::pair<std::string, std::string>> &fields) {
  Result r;
  if(!valid_name(name)) {
    r.code = 1;
    r.error = "a key name is 1 to 64 letters, digits, '_', '-', '.' or '/'";
    return r;
  }
  std::string body;
  for(const auto &f : fields) {
    if(std::find(field_names().begin(), field_names().end(), f.first) == field_names().end()) {
      r.code = 1;
      r.error = "no field " + f.first + " (fields: username, password, account-information, website-link, notes, ...)";
      sys::wipe(body);
      return r;
    }
    std::string v = escape(f.second);
    body += f.first + "=" + v + "\n";
    sys::wipe(v);
  }
  std::vector<std::string> names;
  r = list(names);
  if(!r.ok) {
    sys::wipe(body);
    return r;
  }
  bool exists = std::find(names.begin(), names.end(), name) != names.end();
  if(exists) return run({"--update-record=" + name, "--record-fd=0"}, body, nullptr);
  return run({"--add-record=" + name, "--record-fd=0"}, "title=" + name + "\n" + body, nullptr);
}

Result KeyStore::remove(const std::string &name) {
  if(!valid_name(name)) {
    Result r;
    r.code = 1;
    r.error = "bad key name";
    return r;
  }
  return run({"--delete-record=" + name, "--yes"}, "", nullptr);
}

Result KeyStore::get(const std::string &name, const std::string &field, std::string &value) {
  value.clear();
  Result r;
  if(!valid_name(name) || std::find(field_names().begin(), field_names().end(), field) == field_names().end()) {
    r.code = 1;
    r.error = "bad key name or field";
    return r;
  }
  return run({"--get-field=" + name + ":" + field}, "", &value);
}

Result KeyStore::add_smartcard(const std::string &cert_id, const std::string &slot, const std::string &provider) {
  std::vector<std::string> args = {"--add-smartcard-cert"};
  if(!cert_id.empty()) args.push_back("--smartcard-cert-id=" + cert_id);
  if(!slot.empty()) args.push_back("--smartcard-slot=" + slot);
  if(!provider.empty()) args.push_back("--smartcard-provider=" + provider);
  return run(args, "", nullptr);
}

Result KeyStore::info(std::string &json) {
  return run({"--db-info", "--json"}, "", &json);
}

}  // namespace keys
}  // namespace osa
