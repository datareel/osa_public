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
// alpaca_bars.h: bars from Alpaca market data (feed sip), as the SIP
// run's provider asks for them (get_market_data/alpaca/provider.py):
// history_many(symbols, period, interval, prepost) for intervals 1d and
// 1/5/15/30m, periods Nd (NYSE trading days back), Nwk, Nmo, Ny, ytd;
// bars split and dividend adjusted (adjustment=all), daily bars dated
// by the US Eastern session day, intraday bars 9:30-16:00 (or 4:00-20:00
// with prepost), duplicates dropped (the last kept), oldest first.
// A symbol Alpaca has no bars for (or does not list) comes back in
// `missing`: the caller asks the Yahoo backup.
// The feed follows the data feeds switch (data_feeds.h): the caller's
// feed in paid mode (the same requests as before), iex in free mode.
// ----------------------------------------------------------- //
#ifndef OSA_FETCH_ALPACA_BARS_H
#define OSA_FETCH_ALPACA_BARS_H

#include <regex>

#include "data_feeds.h"
#include "fetch_common.h"
#include "nlohmann/json.hpp"

namespace osafetch {

using json = nlohmann::json;

static const char *BARS_URL = "https://data.alpaca.markets/v2/stocks/bars";
static const int CHUNK = 100;

inline std::string alpaca_symbol(const std::string &s) {
  static const std::regex bad("[\\^=/]"), foreign("\\.[A-Z]{1,3}$");
  if(s.empty() || std::regex_search(s, bad) || std::regex_search(s, foreign)) return "";
  std::string o = s;
  for(auto &c : o) { if(c == '-') c = '.'; c = (char)std::toupper((unsigned char)c); }
  return o;
}

inline std::string timeframe(const std::string &interval) {
  if(interval == "1m") return "1Min";
  if(interval == "5m") return "5Min";
  if(interval == "15m") return "15Min";
  if(interval == "30m") return "30Min";
  if(interval == "1d") return "1Day";
  return "";
}

// US Eastern wall time -> UTC seconds (the process runs with TZ=America/New_York)
inline int64_t et_epoch(int64_t day, int hour, int minute) {
  int y, m, d; ymd_of(day, y, m, d);
  struct tm t{}; t.tm_year = y - 1900; t.tm_mon = m - 1; t.tm_mday = d; t.tm_hour = hour; t.tm_min = minute; t.tm_isdst = -1;
  return (int64_t)mktime(&t);
}
inline std::string iso_utc(int64_t t) { time_t x = (time_t)t; struct tm g; gmtime_r(&x, &g); char b[32]; strftime(b, sizeof(b), "%Y-%m-%dT%H:%M:%SZ", &g); return b; }
inline int64_t et_day_of(int64_t t) { time_t x = (time_t)t; struct tm l; localtime_r(&x, &l); return dnum(l.tm_year + 1900, l.tm_mon + 1, l.tm_mday); }

// provider.period_start: the first day of a yfinance period at `now` (UTC s); -1 when Alpaca can't answer it
inline int64_t period_first_day(const std::string &period, int64_t now) {
  int64_t today = et_day_of(now);
  if(period == "ytd") { int y, m, d; ymd_of(today, y, m, d); return dnum(y, 1, 1); }
  std::smatch mt;
  static const std::regex re("^(\\d+)(d|wk|mo|y)$");
  if(!std::regex_match(period, mt, re)) return -1;
  int n = std::stoi(mt[1]);
  std::string unit = mt[2];
  if(unit == "d") { int64_t d = today; int got = 0; while(true) { if(is_trading_day(d) && ++got >= n) return d; d--; } }
  if(unit == "wk") return today - 7 * n;
  int months = unit == "mo" ? n : 12 * n;
  int y, m, d; ymd_of(today, y, m, d);
  int total = y * 12 + (m - 1) - months, ny = total / 12, nm = total % 12 + 1;
  static const int mdays[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
  int lim = mdays[nm - 1] + ((nm == 2 && ((ny % 4 == 0 && ny % 100 != 0) || ny % 400 == 0)) ? 1 : 0);
  return dnum(ny, nm, std::min(d, lim)) - 1;                       // DateOffset(months) - 1 day
}

struct Bar { int64_t t = 0; int64_t day = 0; double o, h, l, c; int64_t v = 0; };
struct BarsAnswer { std::map<std::string, std::vector<Bar>> bars; std::vector<std::string> missing; std::string error; };

// history_many: {yahoo symbol: bars}; a refusal / network error fills `error` (the caller falls back for all)
// first_day >= 0: from that day (provider.history_many(start=...)) instead of the period
inline BarsAnswer history_many(const std::vector<std::string> &symbols, const std::string &period, const std::string &interval,
                               bool prepost, int64_t now, const std::string &feed = "sip", double timeout = 15, int64_t first_day = -1) {
  BarsAnswer out;
  std::string tf = timeframe(interval);
  int64_t first = first_day >= 0 ? first_day : period_first_day(period, now);
  std::map<std::string, std::string> names;                       // alpaca -> yahoo
  for(auto &s : symbols) { std::string a = alpaca_symbol(s); if(!a.empty()) names[a] = s; else out.missing.push_back(s); }
  if(tf.empty() || first < 0) { out.error = "interval " + interval + " / period " + period + " not on Alpaca"; for(auto &kv : names) out.missing.push_back(kv.second); return out; }
  std::string key = secret("APCA_API_KEY_ID"), sec = secret("APCA_API_SECRET_KEY");
  if(key.empty() || sec.empty()) { out.error = "no Alpaca keys"; for(auto &kv : names) out.missing.push_back(kv.second); return out; }
  int64_t start = et_epoch(first, tf == "1Day" ? 0 : 4, 0);
  std::vector<std::string> keys;
  for(auto &kv : names) keys.push_back(kv.first);
  std::map<std::string, std::vector<json>> raw;
  try {
    for(size_t i = 0; i < keys.size(); i += CHUNK) {
      std::string syms;
      for(size_t k = i; k < std::min(keys.size(), i + CHUNK); k++) syms += (k > i ? "," : "") + keys[k];
      std::string token;
      for(int page = 0; page < 200; page++) {
        std::vector<std::pair<std::string, std::string>> q = {{"symbols", syms}, {"timeframe", tf}, {"start", iso_utc(start)},
          {"limit", "10000"}, {"feed", osafeeds::stock_feed(feed)}, {"adjustment", "all"}, {"sort", "asc"}};
        if(!token.empty()) q.push_back({"page_token", token});
        std::string body = http_get(std::string(BARS_URL) + "?" + query(q),
                                    {"APCA-API-KEY-ID: " + key, "APCA-API-SECRET-KEY: " + sec, "Accept: application/json"},
                                    timeout, {key, sec});
        json doc = json::parse(body);
        if(doc.contains("bars") && doc["bars"].is_object())
          for(auto it = doc["bars"].begin(); it != doc["bars"].end(); ++it)
            if(it->is_array()) for(auto &r : *it) raw[it.key()].push_back(r);
        token = doc.contains("next_page_token") && doc["next_page_token"].is_string() ? doc["next_page_token"].get<std::string>() : "";
        if(token.empty()) break;
      }
    }
  } catch(const std::exception &e) {
    out.error = redact(e.what(), {key, sec});
    out.bars.clear();
    out.missing.clear();
    for(auto &s : symbols) out.missing.push_back(s);
    return out;
  }
  for(auto &kv : names) {
    auto it = raw.find(kv.first);
    std::map<int64_t, Bar> keyed;                                  // dedup keep last, sorted
    if(it != raw.end())
      for(auto &r : it->second) {
        struct tm tm{};
        std::string ts = r.value("t", "");
        if(!strptime(ts.c_str(), "%Y-%m-%dT%H:%M:%S", &tm)) continue;
        Bar b;
        b.t = (int64_t)timegm(&tm);
        b.o = r.value("o", 0.0); b.h = r.value("h", 0.0); b.l = r.value("l", 0.0); b.c = r.value("c", 0.0);
        b.v = r.contains("v") && r["v"].is_number() ? (int64_t)r["v"].get<double>() : 0;
        b.day = et_day_of(b.t);
        if(tf == "1Day") { keyed[b.day] = b; continue; }
        time_t x = (time_t)b.t; struct tm l; localtime_r(&x, &l);
        int mins = l.tm_hour * 60 + l.tm_min, lo = prepost ? 240 : 570, hi = prepost ? 1200 : 960;
        if(mins >= lo && mins < hi) keyed[b.t] = b;
      }
    if(keyed.empty()) { out.missing.push_back(kv.second); continue; }
    auto &v = out.bars[kv.second];
    for(auto &e : keyed) v.push_back(e.second);
  }
  return out;
}

}  // namespace osafetch

#endif
