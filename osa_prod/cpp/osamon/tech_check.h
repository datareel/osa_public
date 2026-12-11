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
// tech_check.h: the technical confirmation gate (python
// osa_sip/techcheck.py) as the desktop windows show it - a pick's
// checks, its score's news and technical points, the verdict, and
// the SIP trader's last technical refusal - read from the lists'
// full copies (news included; never the public files). Header only.
// docs/automation/osa_technical_gate.md
// ----------------------------------------------------------- //
#ifndef __OSAMON_TECH_CHECK_HPP__
#define __OSAMON_TECH_CHECK_HPP__

#include <stdlib.h>
#include <time.h>

#include <fstream>
#include <map>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

#include "nlohmann/json.hpp"
#include "../osa_ingest/osa_db_paths.h"
#include "score_widgets.h"
#include "trader_model.h"

namespace osamon {

// The news layer is configured when this install has a news database or the user's own news keys (in the encrypted
// secrets store, owner 12/10/2026: no plaintext key file; only whether it is there)
inline bool NewsConfigured(const std::string &root)
{
  const char *home = getenv("HOME"), *dir = getenv("DRSECRETS_DIR");
  std::string store = dir && *dir ? std::string(dir) : (home ? std::string(home) + "/.drsecrets" : std::string());
  return FileMtime(osadb::Pick(root + "/db/news/store", root + "/news/store")) || FileMtime(root + "/news/hot/hot_list.json") ||
         (!store.empty() && FileMtime(store + "/drtrade_secrets.ehd"));
}

inline const char *NewsNotConfigured()
{
  return "News not configured - see docs/automation/osa_news_manager.md (the desktop apps need your own news keys); "
         "the technical checks below work without it.";
}

// The evening a night belongs to (before 04:00: the day before), YYYY-MM-DD local time
inline std::string TechEvening(time_t t)
{
  struct tm d;
  localtime_r(&t, &d);
  if(d.tm_hour < 4) { t -= 24 * 3600; localtime_r(&t, &d); }
  char buf[16];
  strftime(buf, sizeof(buf), "%Y-%m-%d", &d);
  return buf;
}

// The SIP trader's last technical refusal of a ticker (today's day ledger, then tonight's night ledger)
inline std::string LastTechRefusal(const std::string &root, const std::string &ticker, const std::string &mode = "paper")
{
  std::string found;
  for(const char *side : { "long", "night" }) {
    std::string day = std::string(side) == "night" ? TechEvening(time(nullptr)) : Today();
    std::ifstream in(TraderEventFile(root, "webull", mode, day, side));
    std::string line;
    while(std::getline(in, line)) {
      if(line.find("\"refused\"") == std::string::npos || line.find(ticker) == std::string::npos) continue;
      nlohmann::json j = nlohmann::json::parse(line, nullptr, false);
      if(!j.is_object() || j.value("event", "") != "refused" || j.value("ticker", "") != ticker) continue;
      std::string why = j.value("reason", "");
      if(why.rfind("technical", 0) == 0 || why.rfind("insufficient technical", 0) == 0)
        found = j.value("time", "") + "  " + why;
    }
  }
  return found;
}

// The lists' full copies, live session's lists first: (label, path)
inline std::vector<std::pair<std::string, std::string>> TechLists(const std::string &root)
{
  // var/internal and var/osa_sip/night since 2026-11-02n; their proc/ places until the migration copied them
  std::string in = osadb::Pick(root + "/var/internal", root + "/proc/internal") + "/screeners/sip/reports/";
  std::string night = osadb::Pick(root + "/var/osa_sip/night", root + "/proc/osa_sip/night");
  return { {"Overnight top 10", night + "/sip_daytrade_top10_night_full.csv"},
           {"Pre-market top 10", in + "sip_daytrade_top10_pre.csv"}, {"Day top 10", in + "sip_daytrade_top10_regular.csv"},
           {"After-hours top 10", in + "sip_daytrade_top10_post.csv"}, {"Blended", in + "sip_daytrade_top10.csv"} };
}

// Every list row of a ticker that carries a technical check: (list label, row)
inline std::vector<std::pair<std::string, CsvRow>> TechRows(const std::string &root, const std::string &ticker)
{
  std::vector<std::pair<std::string, CsvRow>> out;
  for(const auto &l : TechLists(root))
    for(const CsvRow &r : ReadCsvFile(l.second))
      if(CsvStr(r, "Ticker") == ticker && !CsvStr(r, "Tech_Checks").empty()) out.push_back({l.first, r});
  return out;
}

// A row's technical check as text: verdict, each check, the public reasons, the news / technical points
inline std::string TechText(const CsvRow &r)
{
  std::string checks = CsvStr(r, "Tech_Checks"), out;
  if(checks.empty()) return "no technical check recorded (a list written before the gate)\n";
  bool pass = CsvStr(r, "Tech_Pass") == "True";
  out += pass ? "LISTED - technical check passed (" + CsvStr(r, "Tech_Passed") + ")\n"
              : "REFUSED - " + CsvStr(r, "Tech_Refusal") + "\n";
  out += "Checks: ";
  static const std::map<std::string, std::string> names = {
    {"vwap", "VWAP"}, {"hold", "holding gains"}, {"rvol", "RVOL"}, {"higher_lows", "higher lows"},
    {"extension", "extension vs ADR"}, {"rsi", "RSI"}, {"trend", "daily trend"} };
  std::stringstream ss(checks);
  std::string part;
  while(std::getline(ss, part, ';')) {
    size_t eq = part.find('=');
    if(eq == std::string::npos) continue;
    std::string k = part.substr(0, eq), v = part.substr(eq + 1);
    out += (names.count(k) ? names.at(k) : k) + (v == "pass" ? " pass" : v == "fail" ? " FAIL" : " no data") + "   ";
  }
  out += "\nWhy: " + CsvStr(r, "Tech_Reasons") + "\n";
  std::string news = CsvStr(r, "News_Points"), tech = CsvStr(r, "Tech_Points");
  if(!news.empty() || !tech.empty()) out += "Score points: news " + news + ", technical " + tech + "\n";
  return out;
}

} // namespace osamon

#endif // __OSAMON_TECH_CHECK_HPP__
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
