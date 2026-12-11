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

// osa_fam_report: the OSA FAM company reports in C++ by themselves (the same as osa_fam_hold's full run writes them, and
// as the Python reports did): every ticker's company page from the fundamentals cache, then the
// summary of the top 10 and open plan stocks. For a rebuild by hand and the parity tests.
//
//   osa_fam_report reports ROOT NOW GENERATED PICKS ACTIVE TICKER ...
//        NOW: 'YYYY-MM-DD HH:MM:SS' (the file stamp); PICKS / ACTIVE: comma separated, '-' for none
//   osa_fam_report analyze [TICKER ...] [-f FILE] [--watchlists] [the options of osa_public's osa_fam_analyzer.py]
//        the standalone analyzer: fetch + report each company given, then the fundamentals summary (fam_analyze.h)
//
// NOTICE: Rules based estimate from public company data. It is not financial advice.

#include <charconv>
#include <iostream>

#include "fam_report.h"
#include "fam_analyze.h"

static std::string repr_float(double x) {
  if(std::isnan(x)) return "nan";
  if(std::isinf(x)) return x > 0 ? "inf" : "-inf";
  if(x == 0) return std::signbit(x) ? "-0.0" : "0.0";
  char buf[64];
  auto r = std::to_chars(buf, buf + sizeof(buf), x, std::chars_format::scientific);
  std::string s(buf, r.ptr);
  bool neg = s[0] == '-';
  if(neg) s.erase(0, 1);
  size_t e = s.find('e');
  std::string mant = s.substr(0, e);
  int exp = std::stoi(s.substr(e + 1));
  std::string digits;
  for(char ch : mant) if(ch != '.') digits += ch;
  std::string out;
  if(exp >= -4 && exp < 16) {
    if(exp >= 0) {
      if((int)digits.size() <= exp + 1) out = digits + std::string((size_t)(exp + 1 - (int)digits.size()), '0') + ".0";
      else out = digits.substr(0, (size_t)exp + 1) + "." + digits.substr((size_t)exp + 1);
    } else out = "0." + std::string((size_t)(-exp - 1), '0') + digits;
  } else {
    out = digits.substr(0, 1);
    if(digits.size() > 1) out += "." + digits.substr(1);
    char eb[16];
    snprintf(eb, sizeof(eb), "e%c%02d", exp < 0 ? '-' : '+', std::abs(exp));
    out += eb;
  }
  return neg ? "-" + out : out;
}
std::string sipinputs::py_float_repr(double x) { return repr_float(x); }

int main(int argc, char **argv) {
  if(argc >= 2 && std::string(argv[1]) == "analyze") return famanalyze::analyze(argc, argv);
  if(argc < 7 || std::string(argv[1]) != "reports") {
    std::cerr << "usage: osa_fam_report reports ROOT NOW GENERATED PICKS ACTIVE TICKER ...\n"
                 "       osa_fam_report analyze [TICKER ...] [-f FILE] [--watchlists] [options] (osa_fam_analyzer.py)\n";
    return 64;
  }
  namespace fs = std::filesystem;
  fs::path root = argv[2];
  std::string now = argv[3], generated = argv[4];
  auto split = [](const std::string &s) { std::set<std::string> o; if(s == "-") return o; size_t a = 0, p; while((p = s.find(',', a)) != std::string::npos) { o.insert(s.substr(a, p - a)); a = p + 1; } o.insert(s.substr(a)); return o; };
  std::set<std::string> pub = split(argv[5]), active = split(argv[6]);
  pub.insert(active.begin(), active.end());
  std::vector<std::string> tickers(argv + 7, argv + argc);
  fs::path cache = root / "var" / "osa_fam" / "fundamentals";
  std::error_code ec;
  if(!fs::exists(cache, ec) && fs::exists(root / "proc" / "osa_fam" / "fundamentals", ec)) cache = root / "proc" / "osa_fam" / "fundamentals";
  std::map<std::string, hold::J> funds;
  for(auto &t : tickers) {
    std::string text, name = tam::ticker_dir_name(t);
    if(funds.count(t) || !hold::read_file((cache / (name + ".json")).string(), text)) continue;
    try { funds[t] = hold::loads(text); } catch(const std::exception &) {}
  }
  std::string stamp = now.substr(0, 4) + now.substr(5, 2) + now.substr(8, 2) + "_" + now.substr(11, 2) + now.substr(14, 2) + now.substr(17, 2);
  int n = famr::after_run(root, tickers, funds, pub, stamp, generated, 10, [](const std::string &m) { std::cerr << "WARNING " << m << "\n"; });
  std::cout << "{\"written\": " << n << "}\n";
  return 0;
}
