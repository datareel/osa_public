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

// hold_cli.h: the argparse checks the TAM / FAM programs share (osa_public python/osa_hold/osa_hold/cli.py,
// python/osa_tam/osa_tam/cli.py): int / float option values, the choices of --log-level and --pool-source, the
// version text. A bad value is a usage error (exit 64) with argparse's message, never an uncaught exception.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_HOLD_CLI_H
#define OSA_HOLD_CLI_H

#include <cerrno>
#include <cmath>
#include <cstdlib>
#include <optional>
#include <string>
#include <vector>

namespace holdcli {

// the version the Python programs print (osa_hold / osa_tam / osa_fam __version__)
inline const char *VERSION = "1.0.0";

inline std::string strip(const std::string &s) {
  size_t a = s.find_first_not_of(" \t\r\n\f\v"), b = s.find_last_not_of(" \t\r\n\f\v");
  return a == std::string::npos ? "" : s.substr(a, b - a + 1);
}

// int(text): optional sign, decimal digits ('_' between digits allowed), white space around
inline std::optional<long long> py_int(const std::string &text) {
  std::string t = strip(text), d;
  size_t i = 0;
  bool neg = false;
  if(i < t.size() && (t[i] == '+' || t[i] == '-')) { neg = t[i] == '-'; i++; }
  if(i >= t.size()) return std::nullopt;
  for(; i < t.size(); i++) {
    char c = t[i];
    if(c >= '0' && c <= '9') d += c;
    else if(c == '_' && !d.empty() && i + 1 < t.size() && t[i + 1] >= '0' && t[i + 1] <= '9') continue;
    else return std::nullopt;
  }
  if(d.empty() || d.size() > 18) return std::nullopt;
  long long v = std::stoll(d);
  return neg ? -v : v;
}

// float(text): a decimal number, inf or nan (no hex), white space around
inline std::optional<double> py_float(const std::string &text) {
  std::string t = strip(text);
  if(t.empty() || t.find_first_of("xXpP") != std::string::npos) return std::nullopt;
  errno = 0;
  char *end = nullptr;
  double v = std::strtod(t.c_str(), &end);
  if(!end || *end) return std::nullopt;
  return v;
}

inline std::string choices_text(const std::vector<std::string> &ch) {
  std::string s;
  for(auto &c : ch) s += (s.empty() ? "" : ", ") + ("'" + c + "'");
  return s;
}

// "" when fine, else argparse's message
inline std::string check_choice(const std::string &opt, const std::string &v, const std::vector<std::string> &ch) {
  for(auto &c : ch) if(c == v) return "";
  return "argument " + opt + ": invalid choice: '" + v + "' (choose from " + choices_text(ch) + ")";
}
inline const std::vector<std::string> &log_levels() { static const std::vector<std::string> v = {"DEBUG", "INFO", "WARNING", "ERROR"}; return v; }
inline const std::vector<std::string> &pool_sources() { static const std::vector<std::string> v = {"auto", "tables", "elite", "nasdaq", "seed"}; return v; }

}  // namespace holdcli

#endif
