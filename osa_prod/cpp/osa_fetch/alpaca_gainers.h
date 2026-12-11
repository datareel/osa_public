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
// alpaca_gainers.h: the Alpaca SIP gainers scan (osa_sip/alpaca_gainers.py):
// every tradable US-listed stock's SIP snapshot, its move against the
// session's reference close (the previous close before the open and during
// the day, today's close after hours), the price floor and quote spread,
// the best `top` by move given their session dollar volume from 1 minute
// bars; the losers the same way down. Rows in the Python scan's columns.
// ----------------------------------------------------------- //
#ifndef OSA_FETCH_ALPACA_GAINERS_H
#define OSA_FETCH_ALPACA_GAINERS_H

#include <filesystem>

#include "alpaca_bars.h"

namespace osafetch {

static const char *ASSETS_URL = "https://api.alpaca.markets/v2/assets";
static const char *SNAPSHOTS_URL = "https://data.alpaca.markets/v2/stocks/snapshots";

struct Asset { std::string symbol, name, exchange; };

inline std::vector<std::string> alpaca_headers(const std::string &k, const std::string &s) {
  return {"APCA-API-KEY-ID: " + k, "APCA-API-SECRET-KEY: " + s, "Accept: application/json"};
}

// the day's asset list: the cache file when younger than 20 h (shared with the Python scan), else the trading API
inline std::vector<Asset> assets(const std::string &cache, const std::string &k, const std::string &s) {
  namespace fs = std::filesystem;
  std::vector<Asset> out;
  std::error_code ec;
  auto mt = fs::last_write_time(cache, ec);
  if(!ec) {
    auto age = std::chrono::duration_cast<std::chrono::seconds>(fs::file_time_type::clock::now() - mt).count();
    if(age < 20 * 3600) {
      std::ifstream f(cache);
      try {
        json doc = json::parse(f);
        for(auto &a : doc) out.push_back({a.value("symbol", ""), a.value("name", ""), a["exchange"].is_string() ? a["exchange"].get<std::string>() : ""});
        return out;
      } catch(...) { out.clear(); }
    }
  }
  std::string body = http_get(std::string(ASSETS_URL) + "?" + query({{"status", "active"}, {"asset_class", "us_equity"}}),
                              alpaca_headers(k, s), 60, {k, s});
  json doc = json::parse(body);
  static const std::regex sym_re("^[A-Z]{1,5}$"), skip("\\b(warrants?|rights?|units?)\\b", std::regex::icase);
  static const std::set<std::string> ex = {"NASDAQ", "NYSE", "AMEX", "ARCA", "BATS"};
  json keep = json::array();
  for(auto &a : doc) {
    std::string sym = a.value("symbol", ""), name = a["name"].is_string() ? a["name"].get<std::string>() : "";
    std::string exch = a["exchange"].is_string() ? a["exchange"].get<std::string>() : "";
    if(!a.value("tradable", false) || !ex.count(exch) || !std::regex_match(sym, sym_re) || std::regex_search(name, skip)) continue;
    out.push_back({sym, name, exch});
    keep.push_back({{"symbol", sym}, {"name", name}, {"exchange", exch}});
  }
  fs::create_directories(fs::path(cache).parent_path(), ec);
  std::string tmp = cache + ".tmp";
  { std::ofstream f(tmp); f << keep.dump(); }
  fs::rename(tmp, cache, ec);
  return out;
}

inline int64_t parse_ts(const std::string &t) {
  struct tm tm{};
  if(!strptime(t.c_str(), "%Y-%m-%dT%H:%M:%S", &tm)) return 0;
  return (int64_t)timegm(&tm);
}
inline std::string et_date_str(int64_t t) {
  time_t x = (time_t)t; struct tm l; localtime_r(&x, &l); char b[16]; strftime(b, sizeof(b), "%Y-%m-%d", &l); return b;
}
inline int64_t day_of_str(const std::string &d) { int y, m, dd; if(sscanf(d.c_str(), "%d-%d-%d", &y, &m, &dd) != 3) return -1; return dnum(y, m, dd); }

struct Move { double change; std::string sym; double last, ref; bool has_spread; double spread; };

inline double jnum(const json &o, const char *k) {
  if(!o.is_object() || !o.contains(k) || !o[k].is_number()) return 0;
  return o[k].get<double>();
}

// alpaca_gainers.movers
inline std::vector<Move> movers(const json &snaps, const std::string &today, const std::string &phase, double min_price,
                                double max_spread, double min_change, bool down) {
  std::vector<Move> out;
  for(auto it = snaps.begin(); it != snaps.end(); ++it) {
    const json &s = *it;
    if(!s.is_object()) continue;
    json empty = json::object();
    const json &trade = s.contains("latestTrade") && s["latestTrade"].is_object() ? s["latestTrade"] : empty;
    const json &daily = s.contains("dailyBar") && s["dailyBar"].is_object() ? s["dailyBar"] : empty;
    const json &prev = s.contains("prevDailyBar") && s["prevDailyBar"].is_object() ? s["prevDailyBar"] : empty;
    const json &quote = s.contains("latestQuote") && s["latestQuote"].is_object() ? s["latestQuote"] : empty;
    double last = jnum(trade, "p");
    std::string tt = trade.contains("t") && trade["t"].is_string() ? trade["t"].get<std::string>() : "";
    if(last < min_price || tt.empty() || et_date_str(parse_ts(tt)) != today) continue;
    std::string dt = daily.contains("t") && daily["t"].is_string() ? daily["t"].get<std::string>().substr(0, 10) : "";
    bool daily_today = dt == today;
    const json *ref_bar = phase == "post" ? (daily_today ? &daily : &empty) : (daily_today ? &prev : &daily);
    double ref = jnum(*ref_bar, "c");
    std::string rt = ref_bar->contains("t") && (*ref_bar)["t"].is_string() ? (*ref_bar)["t"].get<std::string>().substr(0, 10) : "";
    int64_t rd = day_of_str(rt), td = day_of_str(today);
    if(ref <= 0 || rd < 0 || td - rd > 7) continue;
    double change = last / ref - 1;
    if(down ? (change > -min_change) : (change < min_change)) continue;
    double ask = jnum(quote, "ap"), bid = jnum(quote, "bp");
    bool hs = ask > 0 && bid > 0 && ask >= bid;
    double spread = hs ? (ask - bid) / ((ask + bid) / 2) * 100 : 0;
    if(max_spread > 0 && (!hs || spread > max_spread)) continue;
    out.push_back({change, it.key(), last, ref, hs, spread});
  }
  std::sort(out.begin(), out.end(), [&](const Move &a, const Move &b) {
    double x = down ? a.change : -a.change, y = down ? b.change : -b.change;
    if(x != y) return x < y;
    return a.sym < b.sym;
  });
  return out;
}

inline double pyround(double x, int n) { char b[64]; snprintf(b, sizeof(b), "%.*f", n, x); return std::strtod(b, nullptr); }

struct GainersResult { json rows = json::array(), seen = json::array(), losers = json::array(), bars = json::object(); size_t scanned = 0; std::string error; };

inline GainersResult gainers_scan(const json &st, const std::string &asset_cache, int64_t now, const std::string &phase) {
  GainersResult R;
  std::string k = secret("APCA_API_KEY_ID"), s = secret("APCA_API_SECRET_KEY");
  if(k.empty() || s.empty()) { R.error = "no Alpaca keys"; return R; }
  auto num = [&](const char *key, double d) { return st.contains(key) && st[key].is_number() ? st[key].get<double>() : d; };
  double min_price = num("alpaca_gainers_min_price", 0.1), max_spread = num("alpaca_gainers_max_spread_pct", 5);
  double min_change = num("movers_min_change", 0.02), min_dollars = num("alpaca_gainers_min_dollar_volume", 0);
  int top = (int)num("alpaca_gainers_top", 40);
  bool losers_on = !st.contains("alpaca_losers") || !st["alpaca_losers"].is_boolean() || st["alpaca_losers"].get<bool>();
  try {
    std::vector<Asset> listed = assets(asset_cache, k, s);
    std::map<std::string, Asset> names;
    for(auto &a : listed) names[a.symbol] = a;
    std::vector<std::string> syms;
    for(auto &kv : names) syms.push_back(kv.first);
    json snaps = json::object();
    for(size_t i = 0; i < syms.size(); i += 1000) {
      std::string list;
      for(size_t j = i; j < std::min(syms.size(), i + 1000); j++) list += (j > i ? "," : "") + syms[j];
      json doc = json::parse(http_get(std::string(SNAPSHOTS_URL) + "?" + query({{"symbols", list}, {"feed", "sip"}}), alpaca_headers(k, s), 30, {k, s}));
      if(doc.is_object()) for(auto it = doc.begin(); it != doc.end(); ++it) snaps[it.key()] = *it;
    }
    R.scanned = snaps.size();
    std::string today = et_date_str(now);
    auto ranked = movers(snaps, today, phase, min_price, max_spread, min_change, false);
    if((int)ranked.size() > top) ranked.resize((size_t)top);
    std::vector<Move> lose;
    if(losers_on) { lose = movers(snaps, today, phase, min_price, max_spread, min_change, true); if((int)lose.size() > top) lose.resize((size_t)top); }
    if(ranked.empty() && lose.empty()) return R;
    int h = phase == "regular" ? 9 : phase == "post" ? 16 : 4, mi = phase == "regular" ? 30 : 0;
    int64_t start = et_epoch(et_day_of(now), h, mi);
    std::vector<std::string> want;
    std::set<std::string> seenset;
    for(auto *v : {&ranked, &lose}) for(auto &m : *v) if(seenset.insert(m.sym).second) want.push_back(m.sym);
    std::map<std::string, std::vector<json>> bars;
    for(size_t i = 0; i < want.size(); i += CHUNK) {
      std::string list;
      for(size_t j = i; j < std::min(want.size(), i + CHUNK); j++) list += (j > i ? "," : "") + want[j];
      std::string token;
      for(int page = 0; page < 200; page++) {
        std::vector<std::pair<std::string, std::string>> q = {{"symbols", list}, {"timeframe", "1Min"}, {"start", iso_utc(start)},
          {"limit", "10000"}, {"feed", "sip"}, {"adjustment", "raw"}, {"sort", "asc"}};
        if(!token.empty()) q.push_back({"page_token", token});
        json doc = json::parse(http_get(std::string(BARS_URL) + "?" + query(q), alpaca_headers(k, s), 30, {k, s}));
        if(doc.contains("bars") && doc["bars"].is_object())
          for(auto it = doc["bars"].begin(); it != doc["bars"].end(); ++it) if(it->is_array()) for(auto &b : *it) bars[it.key()].push_back(b);
        token = doc.contains("next_page_token") && doc["next_page_token"].is_string() ? doc["next_page_token"].get<std::string>() : "";
        if(token.empty()) break;
      }
    }
    for(auto &kv : bars) R.bars[kv.first] = kv.second;     // the session's 1 minute bars (the shared bar cache)
    auto volumes = [&](const std::string &sym, double &vol, double &dollars) {
      vol = 0; dollars = 0;
      for(auto &b : bars[sym]) {
        double v = jnum(b, "v"), px = jnum(b, "vw");
        if(!px) px = jnum(b, "c");
        vol += v; dollars += v * px;
      }
    };
    for(auto &m : ranked) {
      double vol, dollars; volumes(m.sym, vol, dollars);
      const Asset &a = names[m.sym];
      json exch = a.exchange.empty() ? json(nullptr) : json(a.exchange);
      json spread = m.has_spread ? json(pyround(m.spread, 2)) : json(nullptr);
      R.seen.push_back({{"Ticker", m.sym}, {"Company", a.name}, {"Price", pyround(m.last, 4)}, {"Change", pyround(m.change, 4)},
                        {"Dollar_Volume", (int64_t)std::nearbyint(dollars)}, {"Spread_Pct", spread}, {"Exchange", exch}, {"Passed", dollars >= min_dollars}});
      if(dollars < min_dollars) continue;
      R.rows.push_back({{"Ticker", m.sym}, {"Company", a.name}, {"Price", pyround(m.last, 4)}, {"Change", pyround(m.change, 4)},
                        {"Volume", vol}, {"Dollar_Volume", (int64_t)std::nearbyint(dollars)}, {"Spread_Pct", spread},
                        {"Reference_Close", m.ref}, {"Exchange", exch}, {"Source", "Alpaca SIP gainers"}});
    }
    int rank = 1;
    for(auto &m : lose) {
      double vol, dollars; volumes(m.sym, vol, dollars);
      const Asset &a = names[m.sym];
      R.losers.push_back({{"Rank", rank++}, {"Ticker", m.sym}, {"Company", a.name}, {"Price", pyround(m.last, 4)},
                          {"Change", pyround(m.change, 4)}, {"Reference_Close", m.ref}, {"Volume", vol},
                          {"Dollar_Volume", (int64_t)std::nearbyint(dollars)}, {"Spread_Pct", m.has_spread ? json(pyround(m.spread, 2)) : json(nullptr)},
                          {"Exchange", a.exchange.empty() ? json(nullptr) : json(a.exchange)}, {"Passed", dollars >= min_dollars}});
    }
  } catch(const std::exception &e) {
    R.error = redact(e.what(), {k, s});
    R.rows = json::array();
  }
  return R;
}

}  // namespace osafetch

#endif
