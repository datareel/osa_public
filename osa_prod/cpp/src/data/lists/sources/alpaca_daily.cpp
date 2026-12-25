// SPDX-License-Identifier: GPL-3.0-or-later
// alpaca_daily: daily stock bars for the ETF and premium lists (the old OSA's osa_fetch bars --interval 1d, Alpaca
// branch: cpp/osa_fetch/alpaca_bars.h). The one market-data path the lists may name, used only while every lists_*
// job is disabled and the feeds-owner guard keeps the fetch off (CTest no_market_data_feeds). Not ported: osa_fetch's
// Yahoo backup for a symbol Alpaca has no bars for (the list then says "0 sessions of bars").
#include <algorithm>
#include <cmath>
#include <regex>
#include <set>

#include "calendar.h"
#include "list_sources.h"

namespace osa::lists {

namespace {
const char *BARS_URL = "https://data.alpaca.markets/v2/stocks/bars";   // public-endpoint: Alpaca
const size_t CHUNK = 100;

std::string invalid_symbol_of(const std::string &body) {
  static const std::regex re("invalid symbol: ([^\"\\s,]+)");
  std::smatch m;
  return std::regex_search(body, m, re) ? m[1].str() : "";
}

std::string join(const std::vector<std::string> &v) {
  std::string o;
  for(size_t i = 0; i < v.size(); i++) o += (i ? "," : "") + v[i];
  return o;
}
}  // namespace

std::string alpaca_symbol(const std::string &s) {
  static const std::regex bad("[\\^=/]"), foreign("\\.[A-Z]{1,3}$");
  if(s.empty() || s.size() > 10 || std::regex_search(s, bad) || std::regex_search(s, foreign)) return "";
  std::string o = s;
  for(auto &c : o) {
    if(c == '-') c = '.';
    c = (char)std::toupper((unsigned char)c);
    if(!std::isalnum((unsigned char)c) && c != '.') return "";
  }
  return o;
}

bool parse_daily_page(const std::string &body, std::map<std::string, std::vector<DailyBar>> &out, std::string &next_token,
                      std::string &why) {
  J doc = J::parse(body, nullptr, false);
  if(doc.is_discarded() || !doc.is_object()) { why = "the bars answer is not a JSON object"; return false; }
  if(!doc.contains("bars")) {
    why = doc.contains("message") && doc["message"].is_string() ? doc["message"].get<std::string>() : "no bars in the answer";
    return false;
  }
  if(doc["bars"].is_object())
    for(auto it = doc["bars"].begin(); it != doc["bars"].end(); ++it) {
      if(!it->is_array()) continue;
      for(auto &r : *it) {
        if(!r.is_object() || !r.contains("t") || !r["t"].is_string()) continue;
        Ts t;
        if(!cal::parse_time(r["t"].get<std::string>(), t)) continue;
        DailyBar b;
        b.day = cal::iso(cal::to_et(t).date);
        auto num = [&](const char *k, double &x) { return r.contains(k) && r[k].is_number() && std::isfinite(x = r[k].get<double>()); };
        double v = 0;
        if(!num("o", b.o) || !num("h", b.h) || !num("l", b.l) || !num("c", b.c)) continue;
        b.v = num("v", v) ? (double)(long long)v : 0.0;
        out[it.key()].push_back(b);
      }
    }
  next_token = doc.contains("next_page_token") && doc["next_page_token"].is_string() ? doc["next_page_token"].get<std::string>() : "";
  return true;
}

DailyFetch fetch_daily_bars(Fetcher &f, const std::vector<std::string> &symbols, const std::string &first_day,
                            const std::string &key_record) {
  DailyFetch out;
  cal::Date d0;
  std::map<std::string, std::string> names;   // Alpaca symbol -> the list's symbol
  for(auto &s : symbols) {
    std::string a = alpaca_symbol(s);
    if(a.empty()) out.missing.push_back(s);
    else names[a] = s;
  }
  if(!cal::parse_date(first_day, d0)) {
    out.error = "bad first day " + first_day;
    for(auto &kv : names) out.missing.push_back(kv.second);
    return out;
  }
  std::string start = osa::news::iso_utc(cal::from_et(d0, 0));
  std::vector<std::string> keys;
  for(auto &kv : names) keys.push_back(kv.first);
  std::map<std::string, std::vector<DailyBar>> raw;
  std::set<std::string> invalid;
  for(size_t i = 0; i < keys.size(); i += CHUNK) {
    std::vector<std::string> ck(keys.begin() + (long)i, keys.begin() + (long)std::min(keys.size(), i + CHUNK));
    for(int attempt = 0; attempt < 6 && !ck.empty(); attempt++) {
      std::map<std::string, std::vector<DailyBar>> got;   // one request's pages: all of them or none
      std::string token, why;
      bool ok = true;
      for(int page = 0; page < 200; page++) {
        Request r;
        r.source = "alpaca_daily";
        r.label = "alpaca_daily";
        r.url = BARS_URL;
        r.params = {{"symbols", join(ck)}, {"timeframe", "1Day"}, {"start", start}, {"limit", "10000"},
                    {"feed", "sip"},       {"adjustment", "all"}, {"sort", "asc"}};
        if(!token.empty()) r.params.push_back({"page_token", token});
        r.headers = {{"APCA-API-KEY-ID", "{key:key_id}"}, {"APCA-API-SECRET-KEY", "{key:secret_key}"}, {"Accept", "application/json"}};   // guard-ok: the broker's public header names, no key
        r.key_record = key_record;
        r.symbols = ck;
        out.requests++;
        Response a = f.get(r);
        if(a.status != 200) {
          why = a.status ? "HTTP " + std::to_string(a.status) + (a.body.empty() ? "" : ": " + a.body.substr(0, 200)) : a.error;
          ok = false;
          break;
        }
        if(!parse_daily_page(a.body, got, token, why)) { ok = false; break; }
        if(token.empty()) break;
      }
      if(ok) {
        for(auto &kv : got) raw[kv.first].insert(raw[kv.first].end(), kv.second.begin(), kv.second.end());
        break;
      }
      std::string bad = invalid_symbol_of(why);
      auto it = std::find(ck.begin(), ck.end(), bad);
      if(!bad.empty() && it != ck.end()) {   // again without it
        invalid.insert(bad);
        ck.erase(it);
        continue;
      }
      out.error = why;
      out.failed++;
      break;   // this request's symbols stay missing
    }
  }
  for(auto &b : invalid) out.invalid.push_back(names[b]);
  for(auto &kv : names) {
    auto it = raw.find(kv.first);
    std::map<std::string, DailyBar> by_day;   // one bar a day: the last kept
    if(it != raw.end())
      for(auto &b : it->second) by_day[b.day] = b;
    if(by_day.empty()) { out.missing.push_back(kv.second); continue; }
    auto &v = out.bars[kv.second];
    for(auto &e : by_day) v.push_back(e.second);
  }
  return out;
}

}  // namespace osa::lists
