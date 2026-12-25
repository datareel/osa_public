// SPDX-License-Identifier: GPL-3.0-or-later
// tech_names.cpp: see tech_names.h
#include "tech_names.h"

#include <cstdlib>
#include <vector>

namespace osa::tech {

const char *const kTfNames[kTfCount] = {"1m", "5m", "15m", "4h", "1d"};
const char *const kReadingNames[kReadingCount] = {"sma50", "sma200", "ema9", "ema20", "macd", "rsi50", "sar"};

namespace {
std::vector<std::string> split(const std::string &s) {
  std::vector<std::string> out(1);
  for(char c : s) {
    if(c == ':') out.emplace_back();
    else out.back() += c;
  }
  return out;
}
bool is_tf(const std::string &s) {
  for(const char *n : kTfNames)
    if(s == n) return true;
  return false;
}
// a length 1..hi
bool len(const std::string &s, int hi) {
  if(s.empty() || s.size() > 4 || s.find_first_not_of("0123456789") != std::string::npos) return false;
  int v = std::atoi(s.c_str());
  return v >= 1 && v <= hi;
}
bool kind(const std::string &s) { return s == "sma" || s == "ema"; }
}  // namespace

bool valid_check_name(const std::string &name) {
  if(name.rfind("any:", 0) == 0) {   // any:<check>|<check>...: one of them passes (no nested any)
    std::vector<std::string> parts(1);
    for(char c : name.substr(4)) {
      if(c == '|') parts.emplace_back();
      else parts.back() += c;
    }
    if(parts.size() < 2) return false;
    for(const std::string &p : parts)
      if(p.rfind("any:", 0) == 0 || !valid_check_name(p)) return false;
    return true;
  }
  if(name == "chart_1m_setup") return true;
  const std::vector<std::string> a = split(name);
  if(a.size() == 2 && is_tf(a[1])) {
    for(const char *r : kReadingNames)
      if(a[0] == r) return true;
    return a[0] == "up" || a[0] == "rsi_range" || a[0] == "macd_breakout" || a[0] == "macd_breakout_ema" ||
           a[0] == "stochrsi_k_over_d";
  }
  if(a.size() == 3 && a[0] == "vwap_n_above") return is_tf(a[1]) && len(a[2], 1000);
  if(a.size() == 4 && a[0] == "ma_above") return kind(a[1]) && is_tf(a[2]) && len(a[3], 300);
  if(a.size() == 5 && a[0] == "ma_cross") return kind(a[1]) && is_tf(a[2]) && len(a[3], 300) && len(a[4], 300);
  return false;
}

std::string tech_bars_path(const std::string &prod_data, const std::string &day, const std::string &symbol) {
  return prod_data + "/market/tech_bars/" + day + "/" + symbol + ".json";
}

}  // namespace osa::tech
