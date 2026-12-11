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

// ----------------------------------------------------------- //
// osa_secrets_export: the value step of automate/drsecrets.sh in C++ (it replaced the script's inline Python, the
// same output byte for byte): reads the secrets database listing as CSV on stdin (epdb_auth_tool --db-list --csv:
// one record a row, the Title first) and, for each map line "GROUP VAR FIELD RECORD", prints
//   export VAR=<shell-quoted value>              (mode export; a missing or empty value prints nothing)
//   GROUP VAR FIELD  RECORD  set|missing|none    (mode --check; names only, never a value)
// A RECORD ending "/*" with a "*" in VAR is one record per account: every Title "prefix/<name>" gives the variable
// with * = NAME (A-Z, 0-9, _). The values are only ever written to stdout (the shell that evals them); nothing is
// logged. Usage: osa_secrets_export export|--check "GROUP VAR FIELD RECORD" ...   Exit 0, 64 usage.
// ----------------------------------------------------------- //
#include <algorithm>
#include <cctype>
#include <cstdio>
#include <iostream>
#include <iterator>
#include <map>
#include <sstream>
#include <string>
#include <vector>

// Python's csv.reader (the default dialect: ',' delimiter, '"' quoting with doubled quotes, \r\n or \n row ends,
// newlines inside quotes kept)
static std::vector<std::vector<std::string>> csv_rows(const std::string &t) {
  std::vector<std::vector<std::string>> out;
  std::vector<std::string> row;
  std::string f;
  bool q = false, field_started = false, any = false;
  for(size_t i = 0; i < t.size(); i++) {
    char c = t[i];
    if(q) {
      if(c == '"') { if(i + 1 < t.size() && t[i + 1] == '"') { f += '"'; i++; } else q = false; }
      else f += c;
      continue;
    }
    if(c == '"' && !field_started) { q = true; field_started = true; any = true; }
    else if(c == ',') { row.push_back(f); f.clear(); field_started = false; any = true; }
    else if(c == '\r' || c == '\n') {
      if(c == '\r' && i + 1 < t.size() && t[i + 1] == '\n') i++;
      if(any || !f.empty()) row.push_back(f);
      out.push_back(row);                                  // an empty line is an empty row
      row.clear(); f.clear(); field_started = false; any = false;
    } else { f += c; field_started = true; any = true; }
  }
  if(any || !f.empty() || !row.empty()) { row.push_back(f); out.push_back(row); }
  return out;
}
// shlex.quote
static std::string shq(const std::string &s) {
  if(s.empty()) return "''";
  bool safe = true;
  for(unsigned char c : s)
    if(!(std::isalnum(c) || c == '_' || c == '@' || c == '%' || c == '+' || c == '=' || c == ':' || c == ',' || c == '.' || c == '/' || c == '-')) { safe = false; break; }
  if(safe) return s;
  std::string o = "'";
  for(char c : s) { if(c == '\'') o += "'\"'\"'"; else o += c; }
  return o + "'";
}
static std::string pad(const std::string &s, size_t w, bool right = false) {
  if(s.size() >= w) return s;
  return right ? std::string(w - s.size(), ' ') + s : s + std::string(w - s.size(), ' ');
}

int main(int argc, char **argv) {
  if(argc < 2) { std::fprintf(stderr, "usage: osa_secrets_export export|--check \"GROUP VAR FIELD RECORD\" ...\n"); return 64; }
  bool check = std::string(argv[1]) == "--check";
  std::string in((std::istreambuf_iterator<char>(std::cin)), std::istreambuf_iterator<char>());
  std::map<std::string, std::vector<std::string>> rows;
  std::vector<std::string> titles;
  for(auto &r : csv_rows(in)) {
    if(r.empty()) continue;
    if(!rows.count(r[0])) { rows[r[0]] = r; titles.push_back(r[0]); }
  }
  auto one = [&](const std::string &group, const std::string &var, long n, const std::string &field, const std::string &record, const std::vector<std::string> *row) {
    std::string value = (row && n > 0 && (size_t)n <= row->size()) ? (*row)[(size_t)n - 1] : "";
    if(check) std::printf("%s %s %s  %s  %s\n", pad(group, 10).c_str(), pad(var, 28).c_str(), pad(field, 2, true).c_str(), pad(record, 16).c_str(), value.empty() ? "missing" : "set");
    else if(!value.empty()) std::printf("export %s=%s\n", var.c_str(), shq(value).c_str());
  };
  for(int i = 2; i < argc; i++) {
    std::istringstream is(argv[i]);
    std::string group, var, field, record;
    if(!(is >> group >> var >> field)) { std::fprintf(stderr, "osa_secrets_export: bad map line\n"); return 64; }
    std::getline(is, record);
    record.erase(0, record.find_first_not_of(" \t"));
    while(!record.empty() && std::isspace((unsigned char)record.back())) record.pop_back();
    long n;
    try { n = std::stol(field); } catch(...) { std::fprintf(stderr, "osa_secrets_export: bad field number\n"); return 64; }
    if(record.size() >= 2 && record.compare(record.size() - 2, 2, "/*") == 0 && var.find('*') != std::string::npos) {
      std::string prefix = record.substr(0, record.size() - 1);
      std::vector<std::string> found;
      for(auto &t : titles) if(t.size() > prefix.size() && t.compare(0, prefix.size(), prefix) == 0) found.push_back(t);
      std::sort(found.begin(), found.end());
      for(auto &title : found) {
        std::string name = title.substr(prefix.size());
        for(auto &c : name) c = std::isalnum((unsigned char)c) ? (char)std::toupper((unsigned char)c) : '_';
        std::string v = var;
        for(size_t p; (p = v.find('*')) != std::string::npos;) v.replace(p, 1, name);
        one(group, v, n, field, title, &rows[title]);
      }
      if(check && found.empty()) std::printf("%s %s %s  %s  none\n", pad(group, 10).c_str(), pad(var, 28).c_str(), pad(field, 2, true).c_str(), pad(record, 16).c_str());
      continue;
    }
    auto it = rows.find(record);
    one(group, var, n, field, record, it == rows.end() ? nullptr : &it->second);
  }
  return 0;
}
