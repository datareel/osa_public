// SPDX-License-Identifier: GPL-3.0-or-later
// tech_names.h: the names of the technical entry checks (cores/tech_checks.h, docs/tech_checks.md), here so that the
// settings loader can refuse a bad tech_checks name without the cores library, and the tech-bars file's path (written by
// the market data job, read by the SIP manager)
#ifndef OSA_TECH_NAMES_H
#define OSA_TECH_NAMES_H

#include <string>

namespace osa::tech {

constexpr int kTfCount = 5;
extern const char *const kTfNames[kTfCount];             // 1m 5m 15m 4h 1d
constexpr int kReadingCount = 7;
extern const char *const kReadingNames[kReadingCount];   // sma50 sma200 ema9 ema20 macd rsi50 sar
bool valid_check_name(const std::string &name);
// $OSA_PROD_DATA/market/tech_bars/<day>/<SYM>.json (schema tech_bars/1); day YYYY-MM-DD
std::string tech_bars_path(const std::string &prod_data, const std::string &day, const std::string &symbol);

}  // namespace osa::tech

#endif
