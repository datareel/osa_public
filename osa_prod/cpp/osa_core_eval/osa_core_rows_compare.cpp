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
// osa_core_rows_compare OLD NEW: the core engine swap check (automate/osa_core_engine.sh swap): the model fields of the
// tickers both rows files scored on the same bars (same As_Of and Volume), compared as osa_public's osa_sip/engine.py
// compare / _same do (numbers within 1e-9 relative or absolute, NaN / null equal only to each other, booleans as
// booleans, the rest as text). Prints "compared N tickers on the same bars: S same, D differ" and up to 10 tickers'
// first 4 differences; exit 0 none differ, 1 some differ, 2 unreadable input. The C++ replacement of the Python
// heredoc (osa_prod loads no osa_public code).
// ----------------------------------------------------------- //
#include <cmath>
#include <cstdio>
#include <fstream>
#include <map>
#include <sstream>
#include <string>
#include <vector>

#include "reg_py.h"

using J = reg::J;

static const std::vector<std::string> FIELDS = {
    "As_Of", "Close", "Prev_Close", "Change", "Gap", "Day_High", "Day_Low", "Volume", "Avg_Volume_20", "RVOL",
    "ATR_14", "ATR_Pct", "RSI_14", "ADX_14", "Plus_DI", "Minus_DI", "PSAR", "SAR_Trend", "SAR_Flip_Bars", "MACD",
    "MACD_Signal", "MACD_Hist", "MACD_Hist_Prev", "MACD_Cross_Bars", "EMA_9", "EMA_20", "VWAP_20", "High_20",
    "Low_20", "Breakout", "High_52W", "Low_52W", "Float_Shares", "Short_Percent_Of_Float", "Days_To_Cover",
    "Market_Cap", "Company", "Sector", "Industry", "News_Count", "Tagged_News_Count", "Latest_News", "News_Tags",
    "Vote_SAR", "Vote_MACD", "Vote_EMA", "Vote_VWAP", "Vote_RSI", "Vote_DI", "Vote_Day", "Direction_Score",
    "Direction", "Dist_52W_High", "SIP_Score", "Activity_Score", "Setup_Score", "Side", "Score_Volume",
    "Score_Move", "Score_Range", "Score_Catalyst", "Score_SAR", "Score_MACD", "Score_Trend", "Score_Breakout",
    "Score_Squeeze", "Action", "Entry", "Stop", "Target_1", "Target_2", "Risk_Per_Share", "Reasons",
    "Runup_P50", "Runup_P70", "Runup_P85", "Runup_P95", "Dip_P40", "Dip_P75", "Dip_P90", "Profile_Days",
    "Profile_Busy_Days", "ADR_Pct", "Close_Location"};

static bool rows(const char *path, std::map<std::string, J> &out, std::vector<std::string> &order) {
  std::ifstream f(path);
  if(!f) return false;
  std::string line;
  while(std::getline(f, line)) {
    if(line.find_first_not_of(" \t\r") == std::string::npos) continue;
    J v;
    if(!reg::loads(line, v) || !v.is_object() || !v.contains("Ticker")) return false;
    std::string t = reg::py_str(v["Ticker"]);
    if(!out.count(t)) order.push_back(t);
    out[t] = v;
  }
  return true;
}
static bool py_eq(const J &a, const J &b) {                      // Python == of two JSON values (1 == 1.0)
  if(a.is_number() && b.is_number()) return a.get<double>() == b.get<double>();
  return a == b;
}
static J get(const J &o, const std::string &k) { return o.contains(k) ? o[k] : J(); }
static bool missing(const J &v) { return v.is_null() || (v.is_number_float() && std::isnan(v.get<double>())); }
static bool same(const J &a, const J &b) {                          // engine._same
  bool na = missing(a), nb = missing(b);
  if(na || nb) return na && nb;
  if(a.is_boolean() || b.is_boolean()) return reg::truthy(a) == reg::truthy(b);
  if(a.is_number() && b.is_number()) {
    double x = a.get<double>(), y = b.get<double>();
    return std::fabs(x - y) <= std::max(1e-9 * std::max(std::fabs(x), std::fabs(y)), 1e-9);   // math.isclose
  }
  return reg::py_str(a) == reg::py_str(b);
}

int main(int argc, char **argv) {
  if(argc != 3) { std::fprintf(stderr, "usage: osa_core_rows_compare OLD_ROWS NEW_ROWS\n"); return 2; }
  std::map<std::string, J> oldr, newr;
  std::vector<std::string> o1, o2;
  if(!rows(argv[1], oldr, o1) || !rows(argv[2], newr, o2)) { std::fprintf(stderr, "osa_core_rows_compare: unreadable rows file\n"); return 2; }
  std::vector<std::string> same_bars;
  for(auto &t : o2) {
    auto it = oldr.find(t);
    if(it == oldr.end()) continue;
    if(py_eq(get(it->second, "As_Of"), get(newr[t], "As_Of")) && py_eq(get(it->second, "Volume"), get(newr[t], "Volume"))) same_bars.push_back(t);
  }
  std::vector<std::pair<std::string, std::vector<std::string>>> diff;
  for(auto &t : same_bars) {
    std::vector<std::string> d;
    for(auto &f : FIELDS) {
      J a = get(oldr[t], f), b = get(newr[t], f);
      if(!same(a, b)) d.push_back(f + " " + reg::py_str(a) + " -> " + reg::py_str(b));
    }
    if(!d.empty()) diff.push_back({t, d});
  }
  std::printf("compared %zu tickers on the same bars: %zu same, %zu differ\n", same_bars.size(), same_bars.size() - diff.size(), diff.size());
  for(size_t i = 0; i < diff.size() && i < 10; i++) {
    std::string s;
    for(size_t k = 0; k < diff[i].second.size() && k < 4; k++) s += (k ? ", " : "") + diff[i].second[k];
    std::printf("  %s: %s\n", diff[i].first.c_str(), s.c_str());
  }
  return diff.empty() ? 0 : 1;
}
