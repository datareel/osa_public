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
// osa_market_reader: the market data reads of python/osa_yahoo/yahoo_child.py
// (yfinance) from Alpaca market data and Finviz Elite, with the same
// command line and the same one-line JSON answer, so the C++ callers
// (cpp/osa_trader/yahoo_child.h) need no change. The owner 2026-11-20:
// "replace yfinance with Alpaca and Finviz"; "yfinance is the backup":
// yahoo_child.h asks this program first and the Python child when this
// one fails (or, in free mode, the other way round: data_feeds.h).
//
//   osa_market_reader yahoo_info TICKER
//   osa_market_reader bars SYMBOL PERIOD INTERVAL
//   osa_market_reader slot SYMBOL PERIOD START [END]
//   osa_market_reader news_bars SYMBOL TIMEOUT
//   osa_market_reader news_options SYMBOL TODAY [NEAR_DAYS MAX_EXPIRIES]
//   osa_market_reader news_runner_bars SYMBOL ...
//   osa_market_reader news_info SYMBOL
//   osa_market_reader news_daily START END TIMEOUT SYMBOL ...
//   osa_market_reader engine_info SYMBOL
//   osa_market_reader hold_history INTERVAL START DELAY SYMBOL ...
//   osa_market_reader day SYMBOL DAY INTERVAL
//   osa_market_reader refresh-finviz       the Finviz table cache's download (cron, or started detached)
//
// An empty answer (no bars, no contracts) is a DataError, so the caller's backup asks; a multi-symbol answer names the
// symbols without bars in "missing". Answers carry "source" (alpaca_sip / alpaca_iex / finviz ...), Finviz answers
// "source_age" too. Free feeds: the volume modes (slot, news_bars, news_runner_bars) refuse IEX volumes (FreeFeedError).
//
// A failure answers {"error": "<Type>: <message>"} with exit 1. The
// answers' shapes, units and sources: cpp/osa_market_reader/README.md.
//
// Keys come from the environment only (APCA_API_KEY_ID,
// APCA_API_SECRET_KEY, FINVIZ_AUTH_TOKEN); they go in headers (Alpaca)
// or the export URL (Finviz), never into an argv, a log, a fixture or an
// error text.
//
// Environment (tests and operations):
//   OSA_DATA_FEEDS / $OSA_DATA/flags/data_feeds   paid | free (data_feeds.h)
//   OSA_MARKET_READER_NOW=EPOCH      the clock (fixtures: fixed request URLs)
//   OSA_MARKET_READER_RECORD=DIR     write every HTTP answer to DIR
//   OSA_MARKET_READER_REPLAY=DIR     answer from DIR only (no network)
//   OSA_MARKET_READER_FINVIZ_CACHE=0 a Finviz export per ticker, no cache
//   OSA_MARKET_READER_FINVIZ_MAX_AGE=S  the cache's age limit (900 s)
//   OSA_ALPACA_TRADING_URL           the trading API (option contracts)
// ----------------------------------------------------------- //

#include <sys/file.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <iostream>
#include <optional>
#include <thread>

#include "alpaca_bars.h"
#include "data_feeds.h"
#include "fetch_common.h"
#include "finviz.h"
#include "nlohmann/json.hpp"

namespace F = osafetch;
using oj = nlohmann::ordered_json;
using json = nlohmann::json;

namespace {

struct ReaderError : std::runtime_error {
  std::string type;
  ReaderError(std::string t, const std::string &m) : std::runtime_error(m), type(std::move(t)) {}
};

std::string env_or(const char *n, const std::string &d = "") { const char *v = std::getenv(n); return v && *v ? v : d; }

int64_t now_s() {
  std::string n = env_or("OSA_MARKET_READER_NOW");
  return n.empty() ? (int64_t)std::time(nullptr) : (int64_t)std::stoll(n);
}

int g_retries = 0;                                    // bars / day / hold_history: 3 (YahooProvider's retries)
bool g_free = false;                                  // the data feeds switch: free mode

// ---- HTTP: one GET, recorded or replayed (tests) -------------------------------------------------------------------

std::string sanitize(const std::string &url) {        // the URL without its auth=... parameter (Finviz's token)
  std::string u = url;
  size_t p;
  while((p = u.find("auth=")) != std::string::npos && p > 0 && (u[p - 1] == '?' || u[p - 1] == '&')) {
    size_t e = u.find('&', p);
    u.erase(p - 1, (e == std::string::npos ? u.size() : e) - (p - 1));
  }
  return u;
}
std::string fnv_hex(const std::string &s) {
  uint64_t h = 1469598103934665603ULL;
  for(unsigned char c : s) { h ^= c; h *= 1099511628211ULL; }
  char b[24]; std::snprintf(b, sizeof b, "%016llx", (unsigned long long)h);
  return b;
}
bool slurp(const std::string &path, std::string &out) {
  std::ifstream f(path, std::ios::binary);
  if(!f) return false;
  std::ostringstream ss; ss << f.rdbuf(); out = ss.str();
  return true;
}

bool retryable(const std::string &w) {
  return w.rfind("timeout", 0) == 0 || w.rfind("network", 0) == 0 || w.rfind("HTTP 429", 0) == 0 || w.rfind("HTTP 5", 0) == 0;
}

std::string http(const std::string &url, const std::vector<std::string> &headers, double timeout, const std::vector<std::string> &secrets) {
  std::string key = sanitize(url), replay = env_or("OSA_MARKET_READER_REPLAY"), record = env_or("OSA_MARKET_READER_RECORD");
  if(!replay.empty()) {
    std::string text;
    if(!slurp(replay + "/" + fnv_hex(key) + ".txt", text)) throw F::FetchError("replay: no answer recorded for " + key);
    size_t nl = text.find('\n');
    std::string status = text.substr(0, nl), body = nl == std::string::npos ? "" : text.substr(nl + 1);
    if(status.rfind("HTTP ", 0) == 0) throw F::FetchError(status + ": " + body.substr(0, 200));
    return body;
  }
  std::string body;
  double wait = 2.0;
  for(int attempt = 0;; attempt++) {
    try { body = F::http_get(url, headers, timeout, secrets); break; }
    catch(const F::FetchError &e) {
      std::string w = e.what();
      // a retry only when the caller's budget (OSA_MARKET_READER_DEADLINE, epoch s) leaves time for the wait and a request
      double deadline = std::atof(env_or("OSA_MARKET_READER_DEADLINE", "0").c_str());
      bool time_left = deadline <= 0 || (double)std::time(nullptr) + wait + 3.0 <= deadline;
      if(attempt < g_retries && retryable(w) && time_left) { std::this_thread::sleep_for(std::chrono::milliseconds((long)(wait * 1000))); wait *= 2; continue; }
      if(!record.empty() && w.rfind("HTTP 4", 0) == 0) {     // a refusal is part of the recorded answers
        F::atomic_write_file(record + "/" + fnv_hex(key) + ".txt", w.substr(0, w.find(':')) + "\n" + F::redact(w.substr(w.find(':') + 2), secrets));
        std::ofstream(record + "/index.tsv", std::ios::app) << fnv_hex(key) << "\t" << key << "\n";
      }
      throw;
    }
  }
  if(!record.empty()) {
    F::atomic_write_file(record + "/" + fnv_hex(key) + ".txt", "OK\n" + F::redact(body, secrets));
    std::ofstream(record + "/index.tsv", std::ios::app) << fnv_hex(key) << "\t" << key << "\n";
  }
  return body;
}

std::pair<std::string, std::string> alpaca_keys() {
  std::string k = F::secret("APCA_API_KEY_ID"), s = F::secret("APCA_API_SECRET_KEY");
  if((k.empty() || s.empty()) && env_or("OSA_MARKET_READER_REPLAY").empty())
    throw ReaderError("FetchError", "no Alpaca keys (APCA_API_KEY_ID / APCA_API_SECRET_KEY)");
  return {k, s};
}
json alpaca_get(const std::string &url, const std::vector<std::pair<std::string, std::string>> &q, double timeout) {
  auto k = alpaca_keys();
  std::string body = http(url + (q.empty() ? "" : "?" + F::query(q)),
                          {"APCA-API-KEY-ID: " + k.first, "APCA-API-SECRET-KEY: " + k.second, "Accept: application/json"}, timeout,
                          {k.first, k.second});
  try { return json::parse(body); }
  catch(const std::exception &) { throw ReaderError("JSONDecodeError", "Alpaca answered no JSON"); }
}

// ---- time (the process runs in US Eastern time) --------------------------------------------------------------------

int minute_of_day(int64_t t) { time_t x = (time_t)t; struct tm l; localtime_r(&x, &l); return l.tm_hour * 60 + l.tm_min; }
std::string iso_z(int64_t t) { return F::iso_utc(t); }
std::string iso_et(int64_t t) {                    // pandas' Timestamp.isoformat() in America/New_York
  time_t x = (time_t)t; struct tm l; localtime_r(&x, &l);
  char b[40]; std::strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S", &l);
  long off = l.tm_gmtoff; char sign = off < 0 ? '-' : '+'; off = std::labs(off);
  char o[12]; std::snprintf(o, sizeof o, "%c%02ld:%02ld", sign, off / 3600, off / 60 % 60);
  return std::string(b) + o;
}
std::string day_iso(int64_t d) { int y, m, dd; F::ymd_of(d, y, m, dd); char b[16]; std::snprintf(b, sizeof b, "%04d-%02d-%02d", y, m, dd); return b; }
int64_t parse_day(const std::string &s) {
  int y, m, d;
  if(std::sscanf(s.c_str(), "%d-%d-%d", &y, &m, &d) != 3) throw ReaderError("ValueError", "Invalid isoformat string: '" + s + "'");
  return F::dnum(y, m, d);
}
int64_t parse_iso(const std::string &s) {          // datetime.fromisoformat(...) -> UTC seconds (naive = local time)
  struct tm t{};
  const char *p = strptime(s.c_str(), "%Y-%m-%dT%H:%M:%S", &t);
  if(!p) p = strptime(s.c_str(), "%Y-%m-%d %H:%M:%S", &t);
  if(!p) throw ReaderError("ValueError", "Invalid isoformat string: '" + s + "'");
  if(*p == '.') { p++; while(*p >= '0' && *p <= '9') p++; }
  if(*p == 'Z') return (int64_t)timegm(&t);
  int sh, sm;
  if((*p == '+' || *p == '-') && std::sscanf(p + 1, "%d:%d", &sh, &sm) == 2) return (int64_t)timegm(&t) - (*p == '-' ? -1 : 1) * (sh * 3600 + sm * 60);
  t.tm_isdst = -1;
  return (int64_t)mktime(&t);
}
int64_t utc_of(const std::string &alpaca_t) { struct tm t{}; strptime(alpaca_t.c_str(), "%Y-%m-%dT%H:%M:%S", &t); return (int64_t)timegm(&t); }

// ---- Alpaca bars ---------------------------------------------------------------------------------------------------

struct B { int64_t t; double o, h, l, c, v; };
using BarMap = std::map<std::string, std::vector<B>>;     // the caller's symbol -> bars, oldest first

struct Iv { std::string tf; int agg = 0; bool daily = false; };
Iv interval_of(const std::string &iv) {
  Iv r;
  if(iv == "1d") { r.tf = "1Day"; r.daily = true; return r; }
  if(iv == "1wk") { r.tf = "1Week"; r.daily = true; return r; }
  if(iv == "1mo") { r.tf = "1Month"; r.daily = true; return r; }
  if(iv == "60m" || iv == "1h") { r.tf = "30Min"; r.agg = 60; return r; }       // Yahoo's hours start at 9:30
  if(iv == "90m") { r.tf = "30Min"; r.agg = 90; return r; }
  if(iv.size() >= 2 && iv.back() == 'm') {
    int n = std::atoi(iv.c_str());
    if(n >= 1 && n <= 59 && std::to_string(n) + "m" == iv) { r.tf = std::to_string(n) + "Min"; return r; }
  }
  throw ReaderError("ValueError", "interval " + iv + " has no Alpaca timeframe");
}

std::string stock_feed() { return g_free ? "iex" : "sip"; }

// one multi-symbol request (paged); a 400 for several symbols is asked again in halves (one bad symbol never fails all)
void bars_request(const std::vector<std::string> &keys, const std::string &tf, int64_t start, int64_t end, const std::string &adj,
                  double timeout, std::map<std::string, std::vector<json>> &raw) {
  std::string syms;
  for(size_t i = 0; i < keys.size(); i++) syms += (i ? "," : "") + keys[i];
  std::string token;
  try {
    for(int page = 0; page < 200; page++) {
      std::vector<std::pair<std::string, std::string>> q = {{"symbols", syms}, {"timeframe", tf}, {"start", iso_z(start)}};
      if(end > 0) q.push_back({"end", iso_z(end)});
      q.insert(q.end(), {{"limit", "10000"}, {"feed", stock_feed()}, {"adjustment", adj}, {"sort", "asc"}});
      if(!token.empty()) q.push_back({"page_token", token});
      json doc = alpaca_get(F::BARS_URL, q, timeout);
      if(doc.contains("bars") && doc["bars"].is_object())
        for(auto it = doc["bars"].begin(); it != doc["bars"].end(); ++it)
          if(it->is_array()) for(auto &r : *it) raw[it.key()].push_back(r);
      token = doc.contains("next_page_token") && doc["next_page_token"].is_string() ? doc["next_page_token"].get<std::string>() : "";
      if(token.empty()) return;
    }
  } catch(const F::FetchError &e) {
    if(keys.size() > 1 && std::string(e.what()).rfind("HTTP 400", 0) == 0 && token.empty()) {
      size_t h = keys.size() / 2;
      bars_request({keys.begin(), keys.begin() + (long)h}, tf, start, end, adj, timeout, raw);
      bars_request({keys.begin() + (long)h, keys.end()}, tf, start, end, adj, timeout, raw);
      return;
    }
    if(keys.size() == 1 && std::string(e.what()).rfind("HTTP 400", 0) == 0) return;   // a symbol Alpaca does not take
    throw;
  }
}

// bars of the symbols: [start, end] (end 0: now), the session window (prepost 4:00-20:00, else 9:30-16:00), hourly bars
// built from 30 minute bars as Yahoo cuts them (9:30, 10:30, ...), duplicates dropped (the last kept)
BarMap alpaca_bars(const std::vector<std::string> &symbols, const Iv &iv, int64_t start, int64_t end, const std::string &adj, bool prepost,
                   double timeout, size_t chunk = 100, double delay = 0, std::vector<std::string> *failed = nullptr) {
  BarMap out;
  std::map<std::string, std::vector<std::string>> names;          // alpaca -> the callers' symbols
  std::vector<std::string> keys;
  for(auto &s : symbols) {
    std::string a = F::alpaca_symbol(s);
    if(a.empty()) continue;
    if(!names.count(a)) keys.push_back(a);
    names[a].push_back(s);
  }
  std::map<std::string, std::vector<json>> raw;
  for(size_t i = 0; i < keys.size(); i += chunk) {
    if(i && delay > 0) std::this_thread::sleep_for(std::chrono::milliseconds((long)(delay * 1000)));
    std::vector<std::string> part(keys.begin() + (long)i, keys.begin() + (long)std::min(keys.size(), i + chunk));
    if(!failed) { bars_request(part, iv.tf, start, end, adj, timeout, raw); continue; }
    try { bars_request(part, iv.tf, start, end, adj, timeout, raw); }
    catch(const std::exception &e) {                               // one bad chunk never stops the others
      std::string w;
      for(auto &p : part) for(auto &s : names[p]) w += (w.empty() ? "" : " ") + s;
      auto *re = dynamic_cast<const ReaderError *>(&e);
      failed->push_back(w + ": " + (re ? re->type : std::string("FetchError")) + ": " + std::string(e.what()).substr(0, 120));
    }
  }
  int lo = prepost ? 240 : 570, hi = prepost ? 1200 : 960;
  for(auto &kv : raw) {
    std::map<int64_t, B> keyed;
    for(auto &r : kv.second) {
      if(!r.is_object() || !r.contains("t")) continue;
      B b;
      b.t = utc_of(r.value("t", ""));
      auto n = [&](const char *k) { return r.contains(k) && r[k].is_number() ? r[k].get<double>() : NAN; };
      b.o = n("o"); b.h = n("h"); b.l = n("l"); b.c = n("c"); b.v = n("v");
      if(std::isnan(b.h) || std::isnan(b.l) || std::isnan(b.c)) continue;
      if(std::isnan(b.v)) b.v = 0;
      if(iv.daily) { b.t = F::et_epoch(F::et_day_of(b.t), 0, 0); keyed[b.t] = b; continue; }
      int m = minute_of_day(b.t);
      if(m < lo || m >= hi) continue;
      if(iv.agg) {
        int bucket = m < 570 ? m / 60 * 60 : m < 960 ? 570 + (m - 570) / iv.agg * iv.agg : 960 + (m - 960) / iv.agg * iv.agg;
        if(m < 570 && bucket + 60 > 570) bucket = std::min(bucket, 570 - 30);
        int64_t bt = b.t - (int64_t)(m - bucket) * 60;
        auto it = keyed.find(bt);
        if(it == keyed.end()) { b.t = bt; keyed[bt] = b; }
        else { B &a = it->second; a.h = std::max(a.h, b.h); a.l = std::min(a.l, b.l); a.c = b.c; a.v += b.v; }
        continue;
      }
      keyed[b.t] = b;
    }
    if(keyed.empty()) continue;
    for(auto &s : names[kv.first]) { auto &v = out[s]; for(auto &e : keyed) v.push_back(e.second); }
  }
  return out;
}

// the first day of a period: yfinance's "today" is the last session until 04:00 ET (the next pre-market), so the
// clock counts from 4 hours back
int64_t period_start(const std::string &period, const Iv &iv) {
  int64_t first;
  if(period == "max") first = F::dnum(2015, 1, 1);
  else first = F::period_first_day(period, now_s() - 4 * 3600);
  if(first < 0) throw ReaderError("ValueError", "period " + period + " is not a Yahoo period");
  return F::et_epoch(first, iv.daily ? 0 : 4, 0);
}

oj rows6(const std::vector<B> &v) {
  oj a = oj::array();
  for(auto &b : v) a.push_back(oj::array({(double)b.t, b.o, b.h, b.l, b.c, b.v}));
  return a;
}

std::string bars_source() { return g_free ? "alpaca_iex" : "alpaca_sip"; }

// free feeds: IEX volumes are a few percent of the market's; the volume modes refuse them (the caller's backup or error)
void refuse_iex_volumes(const std::string &mode) {
  if(g_free) throw ReaderError("FreeFeedError", mode + ": IEX volumes only (free data feeds), not used for volumes");
}
[[noreturn]] void no_bars(const std::string &what) { throw ReaderError("DataError", "no price history returned for " + what); }

// a multi-symbol answer: the symbols without bars in "missing" (yahoo_child.h asks the backup for those); none: DataError
oj with_missing(oj out, const std::vector<std::string> &syms) {
  oj miss = oj::array();
  std::set<std::string> seen;
  for(auto &s : syms) if(!out["bars"].contains(s) && seen.insert(s).second) miss.push_back(s);
  if(out["bars"].empty()) {
    std::string w;
    for(auto &s : miss) w += (w.empty() ? "" : " ") + s.get<std::string>();
    no_bars(w);
  }
  if(!miss.empty()) out["missing"] = miss;
  out["source"] = bars_source();
  return out;
}

// ---- the bars modes --------------------------------------------------------------------------------------------------

oj m_bars(const std::string &sym, const std::string &period, const std::string &interval) {
  Iv iv = interval_of(interval);
  BarMap m = alpaca_bars({sym}, iv, period_start(period, iv), 0, "all", true, 30);
  if(!m.count(sym)) no_bars(sym);
  return oj{{"bars", rows6(m[sym])}, {"source", bars_source()}};
}

oj m_slot(const std::string &sym, const std::string &period, const std::string &start, const std::string &end) {
  refuse_iex_volumes("slot");
  int64_t lo = parse_iso(start), hi = end.empty() ? 0 : parse_iso(end);
  Iv iv = interval_of("5m");
  BarMap m = alpaca_bars({sym}, iv, period_start(period, iv), 0, "all", true, 10);
  if(!m.count(sym)) no_bars(sym);
  oj rows = oj::array();
  for(auto &b : m[sym]) if(b.t >= lo && (!hi || b.t < hi)) rows.push_back(oj::array({iso_et(b.t), b.v}));
  return oj{{"rows", rows}, {"source", bars_source()}};
}

oj m_news_bars(const std::string &sym, double timeout) {
  refuse_iex_volumes("news_bars");
  Iv iv = interval_of("1m");
  BarMap m = alpaca_bars({sym}, iv, period_start("1d", iv), 0, "all", true, timeout);
  if(!m.count(sym)) no_bars(sym);
  oj a = oj::array();
  for(auto &b : m[sym]) a.push_back(oj{{"t", iso_z(b.t)}, {"o", b.o}, {"h", b.h}, {"l", b.l}, {"c", b.c}, {"v", b.v}});
  return oj{{"bars", a}, {"source", bars_source()}};
}

oj m_news_runner_bars(const std::vector<std::string> &syms) {
  oj out = oj::object();
  if(syms.empty()) return oj{{"bars", out}};
  refuse_iex_volumes("news_runner_bars");
  Iv iv = interval_of("1m");
  BarMap m = alpaca_bars(syms, iv, period_start("2d", iv), 0, "split", true, 60);   // auto_adjust=False: split adjusted
  for(auto &s : syms) if(m.count(s) && !out.contains(s)) out[s] = rows6(m[s]);
  return with_missing(oj{{"bars", out}}, syms);
}

oj m_news_daily(const std::string &start, const std::string &end, double timeout, const std::vector<std::string> &syms) {
  int64_t d0 = parse_day(start), d1 = parse_day(end);
  Iv iv = interval_of("1d");
  BarMap m = alpaca_bars(syms, iv, F::et_epoch(d0, 0, 0), F::et_epoch(d1, 0, 0) - 1, "split", false, timeout);
  oj out = oj::object();
  for(auto &s : syms) {
    if(!m.count(s) || out.contains(s)) continue;
    oj rows = oj::array();
    for(auto &b : m[s]) { int64_t d = F::et_day_of(b.t); if(d >= d0 && d < d1) rows.push_back(oj::array({day_iso(d), b.o, b.h, b.l, b.c})); }
    if(!rows.empty()) out[s] = rows;
  }
  return with_missing(oj{{"bars", out}}, syms);
}

oj m_hold_history(const std::string &interval, const std::string &start, double delay, std::vector<std::string> syms) {
  std::vector<std::string> u;
  for(auto &s : syms) if(std::find(u.begin(), u.end(), s) == u.end()) u.push_back(s);
  Iv iv = interval_of(interval);
  std::vector<std::string> failed;
  BarMap m = alpaca_bars(u, iv, F::et_epoch(parse_day(start), iv.daily ? 0 : 4, 0), 0, "all", false, 30, 100, delay, &failed);
  oj out = oj::object();
  for(auto &s : u) {
    if(!m.count(s)) continue;
    oj rows = oj::array();
    for(auto &b : m[s]) {
      oj key = interval == "1d" ? oj(day_iso(F::et_day_of(b.t))) : oj((long long)b.t);
      rows.push_back(oj::array({key, b.o, b.h, b.l, b.c, b.v}));
    }
    out[s] = rows;
  }
  oj f = oj::array();
  for(auto &x : failed) f.push_back(x);
  if(out.empty() && !failed.empty()) throw ReaderError("FetchError", failed.front());
  oj doc = with_missing(oj{{"bars", out}}, u);
  doc["failed"] = f;
  return doc;
}

oj m_day(const std::string &sym, const std::string &day, const std::string &interval) {
  int64_t d = parse_day(day);
  Iv iv = interval_of(interval);
  BarMap m = alpaca_bars({sym}, iv, F::et_epoch(d, 0, 0), F::et_epoch(d + 1, 0, 0) - 1, "all", true, 30);
  if(!m.count(sym)) no_bars(sym + " " + day);
  return oj{{"bars", rows6(m[sym])}, {"source", bars_source()}};
}


// ---- options (Alpaca: contracts with the open interest, OPRA snapshots for today's volume) -------------------------

json trading_get(const std::string &path, const std::vector<std::pair<std::string, std::string>> &q, double timeout) {
  std::string base = env_or("OSA_ALPACA_TRADING_URL");
  if(!base.empty()) return alpaca_get(base + path, q, timeout);
  try { return alpaca_get("https://api.alpaca.markets" + path, q, timeout); }
  catch(const F::FetchError &e) {                           // paper keys: the paper trading API
    std::string w = e.what();
    if(w.rfind("HTTP 401", 0) != 0 && w.rfind("HTTP 403", 0) != 0) throw;
    return alpaca_get("https://paper-api.alpaca.markets" + path, q, timeout);
  }
}

double num_of(const json &v) {
  if(v.is_number()) return v.get<double>();
  if(v.is_string()) { double x = F::to_numeric(v.get<std::string>()); return std::isnan(x) ? 0.0 : x; }
  return 0.0;
}

oj m_news_options(const std::string &sym, const std::string &today, int near_days, int max_expiries) {
  int64_t day = parse_day(today);
  std::string under = F::alpaca_symbol(sym);
  if(under.empty()) throw ReaderError("DataError", "no option contracts for " + sym + " (not an Alpaca symbol)");
  struct C { std::string occ, type; int64_t exp; double strike, oi, vol = 0; };
  std::map<int64_t, std::vector<C>> by_exp;
  std::map<int64_t, std::vector<C>> other_roots;
  // the nearest week first; the rest of the window only when that has fewer expiries than asked
  std::vector<std::pair<int64_t, int64_t>> windows = {{day, std::min<int64_t>(day + 7, day + near_days)}};
  if(near_days > 7) windows.push_back({day + 8, day + near_days});
  for(auto &w : windows) {
    if((int)by_exp.size() >= max_expiries) break;
    std::string token;
    for(int page = 0; page < 20; page++) {
      std::vector<std::pair<std::string, std::string>> q = {{"underlying_symbols", under}, {"expiration_date_gte", day_iso(w.first)},
                                                            {"expiration_date_lte", day_iso(w.second)}, {"limit", "10000"}};
      if(!token.empty()) q.push_back({"page_token", token});
      json doc;
      try { doc = trading_get("/v2/options/contracts", q, 8); }
      catch(const F::FetchError &e) {                     // 422 "invalid underlying symbols": no contracts
        if(std::string(e.what()).rfind("HTTP 422", 0) == 0) throw ReaderError("DataError", "no option contracts for " + sym + " (not an optionable symbol)");
        throw;
      }
      if(doc.contains("option_contracts") && doc["option_contracts"].is_array())
        for(auto &r : doc["option_contracts"]) {
          C c;
          c.occ = r.value("symbol", "");
          c.type = r.value("type", "") == "put" ? "P" : "C";
          c.exp = parse_day(r.value("expiration_date", "1970-01-01"));
          c.strike = num_of(r.contains("strike_price") ? r["strike_price"] : json());
          c.oi = num_of(r.contains("open_interest") ? r["open_interest"] : json());
          bool std_root = r.value("root_symbol", "") == r.value("underlying_symbol", "");
          (std_root ? by_exp : other_roots)[c.exp].push_back(c);
        }
      token = doc.contains("next_page_token") && doc["next_page_token"].is_string() ? doc["next_page_token"].get<std::string>() : "";
      if(token.empty()) break;
    }
  }
  if(by_exp.empty()) by_exp = other_roots;                 // only adjusted contracts: those
  std::vector<int64_t> exps;
  for(auto &kv : by_exp) if((int)exps.size() < max_expiries && kv.first - day <= near_days) exps.push_back(kv.first);
  oj out = oj::array();
  if(exps.empty()) throw ReaderError("DataError", "no option contracts for " + sym + " within " + std::to_string(near_days) + " days");
  std::map<std::string, double> vol;
  std::string token;
  for(int page = 0; page < 20; page++) {
    std::vector<std::pair<std::string, std::string>> q = {{"feed", g_free ? "indicative" : "opra"}, {"limit", "1000"},
                                                          {"expiration_date_gte", day_iso(exps.front())}, {"expiration_date_lte", day_iso(exps.back())}};
    if(!token.empty()) q.push_back({"page_token", token});
    json doc = alpaca_get("https://data.alpaca.markets/v1beta1/options/snapshots/" + under, q, 8);
    if(doc.contains("snapshots") && doc["snapshots"].is_object())
      for(auto it = doc["snapshots"].begin(); it != doc["snapshots"].end(); ++it) {
        const json &bar = it.value().contains("dailyBar") ? it.value()["dailyBar"] : json();
        vol[it.key()] = bar.is_object() && bar.contains("v") ? num_of(bar["v"]) : 0.0;
      }
    token = doc.contains("next_page_token") && doc["next_page_token"].is_string() ? doc["next_page_token"].get<std::string>() : "";
    if(token.empty()) break;
  }
  for(int64_t e : exps) {
    auto v = by_exp[e];
    std::stable_sort(v.begin(), v.end(), [](const C &a, const C &b) { return a.type != b.type ? a.type < b.type : a.strike < b.strike; });
    for(auto &c : v) {
      auto it = vol.find(c.occ);
      out.push_back(oj{{"type", c.type}, {"expiry", day_iso(e)}, {"strike", c.strike}, {"volume", it == vol.end() ? 0.0 : it->second}, {"oi", c.oi}});
    }
  }
  return oj{{"contracts", out}, {"source", g_free ? "alpaca_indicative" : "alpaca_opra"}};
}

// ---- Finviz Elite: the profile fields in yfinance .info names -------------------------------------------------------

using Row = std::map<std::string, std::string>;
const char *FV_CODES = "1,2,3,4,5,6,11,16,24,25,30,31,63,65,67,74,76,81,84,134";

std::string var_dir() { std::string v = env_or("OSAvar"); return v.empty() ? osafeeds::data_dir() + "/var" : v; }

std::map<std::string, Row> parse_table(const std::string &text) {
  std::map<std::string, Row> out;
  std::string t = text;
  if(t.size() >= 3 && (unsigned char)t[0] == 0xef && (unsigned char)t[1] == 0xbb && (unsigned char)t[2] == 0xbf) t.erase(0, 3);
  auto rows = F::csv_rows(t);
  if(rows.empty()) return out;
  const auto &head = rows[0];
  long tick = -1;
  for(size_t i = 0; i < head.size(); i++) if(head[i] == "Ticker") tick = (long)i;
  if(tick < 0) return out;
  for(size_t r = 1; r < rows.size(); r++) {
    std::string sym = (size_t)tick < rows[r].size() ? F::trim(rows[r][(size_t)tick]) : "";
    for(auto &c : sym) c = (char)std::toupper((unsigned char)c);
    if(sym.empty() || out.count(sym)) continue;
    Row row;
    for(size_t i = 0; i < head.size(); i++) row[head[i]] = i < rows[r].size() ? rows[r][i] : "";
    out[sym] = row;
  }
  return out;
}

std::string finviz_url(const std::string &tickers, const std::string &auth) {
  std::vector<std::pair<std::string, std::string>> q = {{"v", "152"}};
  if(!tickers.empty()) q.push_back({"t", tickers});
  q.push_back({"c", FV_CODES});
  q.push_back({"auth", auth});
  return std::string(F::EXPORT_URL) + "?" + F::query(q);
}
// a Finviz export body is taken only when its first line is the header ("Ticker",... or Ticker,...)
bool table_head_ok(const std::string &body) {
  size_t o = body.size() >= 3 && (unsigned char)body[0] == 0xef && (unsigned char)body[1] == 0xbb && (unsigned char)body[2] == 0xbf ? 3 : 0;
  return body.compare(o, 9, "\"Ticker\",") == 0 || body.compare(o, 7, "Ticker,") == 0;
}
std::string finviz_get(const std::string &tickers, double timeout) {
  std::string auth = F::secret("FINVIZ_AUTH_TOKEN");
  if(auth.empty() && env_or("OSA_MARKET_READER_REPLAY").empty()) throw ReaderError("FetchError", "no Finviz Elite auth token (set FINVIZ_AUTH_TOKEN)");
  std::string body = http(finviz_url(tickers, auth), {"User-Agent: OSA market data (Finviz Elite export)"}, timeout, {auth});
  if(!table_head_ok(body)) throw ReaderError("FetchError", "no table in the Finviz export (check the auth token or subscription)");
  return body;
}

// The Finviz table cache: var/osa_market_reader/finviz_info.csv, the whole export (every ticker, one request). Only the
// refresher downloads it (`osa_market_reader refresh-finviz`: from cron, or started detached by a child that found the
// table older than OSA_MARKET_READER_FINVIZ_MAX_AGE), never inside a caller's time. A child reads the table; when it is
// stale (under 3 days) the price / volume fields are left out (the backup fills them) and source_age says how old it
// is; with no usable table, one small per-ticker export answers.
std::string fv_dir() { return var_dir() + "/osa_market_reader"; }
std::string fv_file() { return fv_dir() + "/finviz_info.csv"; }
double fv_max_age() { return std::atof(env_or("OSA_MARKET_READER_FINVIZ_MAX_AGE", "900").c_str()); }
double file_age(const std::string &f) { struct stat st; return ::stat(f.c_str(), &st) == 0 ? (double)(std::time(nullptr) - st.st_mtime) : 1e18; }

double g_fv_age = 0;                // the age (s) of the Finviz answer used
bool g_fv_stale = false;            // older than the max age: no price / volume fields

oj m_refresh_finviz() {
  std::error_code ec;
  std::filesystem::create_directories(fv_dir(), ec);
  if(::access(fv_dir().c_str(), W_OK) != 0) throw ReaderError("PermissionError", fv_dir() + " is not writable: the Finviz table cannot be cached");
  int fd = ::open((fv_dir() + "/finviz_info.lock").c_str(), O_RDWR | O_CREAT | O_CLOEXEC, 0644);
  if(fd < 0) throw ReaderError("PermissionError", "cannot open " + fv_dir() + "/finviz_info.lock");
  if(::flock(fd, LOCK_EX | LOCK_NB) != 0) { ::close(fd); return oj{{"ok", true}, {"note", "another refresh is running"}}; }
  if(file_age(fv_file()) <= std::min(fv_max_age(), 120.0)) { ::close(fd); return oj{{"ok", true}, {"note", "the table is fresh"}}; }
  std::string body;
  try { body = finviz_get("", 120); } catch(...) { ::close(fd); throw; }
  bool ok = F::atomic_write_file(fv_file(), body);
  ::close(fd);
  if(!ok) throw ReaderError("OSError", "cannot write " + fv_file());
  long rows = (long)std::count(body.begin(), body.end(), '\n');
  return oj{{"ok", true}, {"rows", rows}, {"file", fv_file()}};
}

// start `osa_market_reader refresh-finviz` detached (its own session, no stdio), never waited for beyond its fork
void start_refresher() {
  if(env_or("OSA_MARKET_READER_NO_REFRESH") == "1") return;
  pid_t p = ::fork();
  if(p < 0) return;
  if(p == 0) {
    ::setsid();
    if(::fork() != 0) ::_exit(0);
    int dn = ::open("/dev/null", O_RDWR);
    if(dn >= 0) { ::dup2(dn, 0); ::dup2(dn, 1); ::dup2(dn, 2); }
    ::execl("/proc/self/exe", "osa_market_reader", "refresh-finviz", (char *)nullptr);
    ::_exit(127);
  }
  int st = 0;
  ::waitpid(p, &st, 0);
}

Row row_of(const std::string &text, const std::string &sym) {
  // the header and the ticker's line only (a whole table parse is 0.3 s a child; the export quotes the ticker first)
  size_t eol = text.find('\n');
  if(eol != std::string::npos && text.compare(0, 9, "\"Ticker\",") == 0) {
    size_t at = text.find("\n\"" + sym + "\",", eol);
    if(at == std::string::npos) return Row();
    size_t end = text.find('\n', at + 1);
    auto t = parse_table(text.substr(0, eol + 1) + text.substr(at + 1, end == std::string::npos ? std::string::npos : end - at));
    return t.count(sym) ? t[sym] : Row();
  }
  auto t = parse_table(text);
  return t.count(sym) ? t[sym] : Row();
}

Row finviz_row(const std::string &sym_in) {
  if(g_free) throw ReaderError("NoSourceError", "free data feeds: no Finviz Elite (the yfinance child answers)");
  std::string sym = sym_in;
  for(auto &c : sym) c = (char)std::toupper((unsigned char)c);
  g_fv_age = 0; g_fv_stale = false;
  if(env_or("OSA_MARKET_READER_FINVIZ_CACHE") == "0") return row_of(finviz_get(sym, 15), sym);
  double age = file_age(fv_file());
  std::string text;
  if(age > fv_max_age()) start_refresher();
  if(age <= 3 * 86400 && slurp(fv_file(), text) && table_head_ok(text)) {
    g_fv_age = age;
    g_fv_stale = age > fv_max_age();
    return row_of(text, sym);
  }
  return row_of(finviz_get(sym, 15), sym);           // no usable table (first start, unwritable var/): one ticker's export
}


std::optional<double> fv_num(const Row &r, const char *col, double scale = 1.0) {
  auto it = r.find(col);
  if(it == r.end()) return std::nullopt;
  double v = F::parse_number(it->second);
  if(std::isnan(v)) return std::nullopt;
  return v * scale;
}
std::string fv_text(const Row &r, const char *col) {
  auto it = r.find(col);
  std::string v = it == r.end() ? "" : F::trim(it->second);
  return v == "-" ? "" : v;
}
double round6(double v) { return std::round(v * 1e6) / 1e6; }

// the yfinance .info keys a Finviz row gives (cpp/osa_market_reader/README.md has the table); keys without a value left out
oj info_of(const Row &r) {
  oj o = oj::object();
  if(r.empty()) return o;
  auto text = [&](const char *k, const char *col) { std::string v = fv_text(r, col); if(!v.empty()) o[k] = v; };
  auto count = [&](const char *k, const char *col, double scale) { auto v = fv_num(r, col, scale); if(v) o[k] = (long long)std::llround(*v); };
  auto real = [&](const char *k, const char *col) { auto v = fv_num(r, col); if(v) o[k] = round6(*v); };
  text("longName", "Company"); text("shortName", "Company"); text("sector", "Sector"); text("industry", "Industry"); text("country", "Country");
  count("marketCap", "Market Cap", 1e6); count("sharesOutstanding", "Shares Outstanding", 1e6); count("floatShares", "Shares Float", 1e6);
  count("sharesShort", "Short Interest", 1e6);
  real("shortPercentOfFloat", "Short Float"); real("shortRatio", "Short Ratio");
  count("averageVolume", "Average Volume", 1e3); count("averageDailyVolume3Month", "Average Volume", 1e3);
  if(!g_fv_stale) {                                // a stale table's prices / volumes are not passed on
    count("regularMarketVolume", "Volume", 1);
    real("regularMarketPrice", "Price"); real("currentPrice", "Price"); real("previousClose", "Prev Close");
  }
  real("priceToBook", "P/B"); real("trailingEps", "EPS (ttm)");
  count("fullTimeEmployees", "Employees", 1);
  auto cash = fv_num(r, "Cash/sh"), sh = fv_num(r, "Shares Outstanding", 1e6);
  if(cash && sh) o["totalCash"] = (long long)std::llround(*cash * *sh);         // cash a share x shares (most recent quarter)
  std::string range = fv_text(r, "52-Week Range");
  size_t dash = range.find(" - ");
  if(dash != std::string::npos) {
    double lo = F::parse_number(range.substr(0, dash)), hi = F::parse_number(range.substr(dash + 3));
    if(!std::isnan(lo)) o["fiftyTwoWeekLow"] = lo;
    if(!std::isnan(hi)) o["fiftyTwoWeekHigh"] = hi;
  }
  return o;
}

oj pick(const oj &info, const std::vector<const char *> &keys) {
  oj o = oj::object();
  for(auto k : keys) if(info.contains(k) && !info[k].is_null()) o[k] = info[k];
  return o;
}

std::string rate_text(const json &v) {             // f"{new_rate}" as Python prints a number
  if(v.is_number_integer()) return std::to_string(v.get<long long>());
  double x = num_of(v);
  if(x == std::floor(x) && std::fabs(x) < 1e15) return std::to_string((long long)x);
  char b[32]; std::snprintf(b, sizeof b, "%g", x); return b;
}

// the last split (forward or reverse) of 10 years from Alpaca's corporate actions; nothing on a failure
void last_split(const std::string &sym, oj &fund) {
  std::string a = F::alpaca_symbol(sym);
  if(a.empty()) return;
  int64_t today = F::et_day_of(now_s());
  try {
    json doc = alpaca_get("https://data.alpaca.markets/v1/corporate-actions",
                          {{"symbols", a}, {"types", "forward_split,reverse_split"}, {"start", day_iso(today - 3652)}, {"end", day_iso(today)}}, 8);
    const json &ca = doc.contains("corporate_actions") ? doc["corporate_actions"] : json();
    json best;
    for(const char *k : {"forward_splits", "reverse_splits"})
      if(ca.is_object() && ca.contains(k) && ca[k].is_array())
        for(auto &r : ca[k]) if(best.is_null() || r.value("ex_date", "") > best.value("ex_date", "")) best = r;
    if(best.is_null()) return;
    fund["Last_Split_Factor"] = rate_text(best["new_rate"]) + ":" + rate_text(best["old_rate"]);
    fund["Last_Split_Date"] = best.value("ex_date", "").substr(0, 10);
  } catch(const std::exception &) {}
}

// the Finviz answer's source tags: source, source_age (seconds; over the max age the price / volume fields are left out)
oj tagged(oj doc) {
  doc["source"] = "finviz";
  doc["source_age"] = (long long)g_fv_age;
  if(g_fv_stale) doc["source_stale"] = true;
  return doc;
}

oj m_yahoo_info(const std::string &tk) {
  oj info = info_of(finviz_row(tk));
  oj fund = oj::object();
  for(auto kv : std::vector<std::pair<const char *, const char *>>{
         {"marketCap", "Market_Cap"}, {"floatShares", "Float_Shares"}, {"sharesOutstanding", "Shares_Outstanding"},
         {"fiftyTwoWeekHigh", "High_52W"}, {"trailingEps", "EPS_TTM"}, {"country", "Country"}, {"regularMarketVolume", "Volume"},
         {"averageDailyVolume3Month", "Avg_Volume_3M"}, {"priceToBook", "Price_To_Book"}})
    if(info.contains(kv.first)) fund[kv.second] = info[kv.first];
  oj split = oj::object();
  last_split(tk, split);
  if(split.contains("Last_Split_Factor")) fund["Last_Split_Factor"] = split["Last_Split_Factor"];
  if(info.contains("regularMarketPrice")) fund["Price_Now"] = info["regularMarketPrice"];
  if(split.contains("Last_Split_Date")) fund["Last_Split_Date"] = split["Last_Split_Date"];
  oj out = oj{{"ok", !fund.empty()}, {"fund", fund}};
  if(fund.empty()) out["note"] = "no quote summary";
  return tagged(out);
}

oj m_news_info(const std::string &s) {
  return tagged(oj{{"info", pick(info_of(finviz_row(s)), {"totalCash", "operatingCashflow", "floatShares", "shortPercentOfFloat", "marketCap",
                                                           "averageVolume", "sharesOutstanding", "sector", "industry", "fullTimeEmployees"})}});
}
oj m_engine_info(const std::string &s) {
  return tagged(oj{{"info", pick(info_of(finviz_row(s)), {"floatShares", "sharesShort", "shortPercentOfFloat", "shortRatio", "marketCap",
                                                           "longName", "shortName", "sector", "industry"})}});
}

double to_float(const std::string &s) {
  char *e = nullptr;
  double v = std::strtod(s.c_str(), &e);
  if(s.empty() || *e) throw ReaderError("ValueError", "could not convert string to float: '" + s + "'");
  return v;
}
int to_int(const std::string &s) {
  char *e = nullptr;
  long v = std::strtol(s.c_str(), &e, 10);
  if(s.empty() || *e) throw ReaderError("ValueError", "invalid literal for int() with base 10: '" + s + "'");
  return (int)v;
}

oj dispatch(const std::vector<std::string> &a) {
  std::string mode = a.empty() ? "" : a[0];
  size_t n = a.size();
  std::vector<std::string> rest(a.begin() + (n ? 1 : 0), a.end());
  if(mode == "refresh-finviz" && n == 1) return m_refresh_finviz();
  if(mode == "yahoo_info" && n == 2) return m_yahoo_info(a[1]);
  if(mode == "bars" && n == 4) { g_retries = 3; return m_bars(a[1], a[2], a[3]); }
  if(mode == "slot" && (n == 4 || n == 5)) return m_slot(a[1], a[2], a[3], n == 5 ? a[4] : "");
  if(mode == "news_bars" && n == 3) return m_news_bars(a[1], to_float(a[2]));
  if(mode == "news_options" && (n == 3 || n == 5)) return m_news_options(a[1], a[2], n == 5 ? to_int(a[3]) : 30, n == 5 ? to_int(a[4]) : 3);
  if(mode == "news_runner_bars") return m_news_runner_bars(rest);
  if(mode == "news_info" && n == 2) return m_news_info(a[1]);
  if(mode == "hold_history" && n >= 5) { g_retries = 3; return m_hold_history(a[1], a[2], to_float(a[3]), {a.begin() + 4, a.end()}); }
  if(mode == "day" && n == 4) { g_retries = 3; return m_day(a[1], a[2], a[3]); }
  if(mode == "engine_info" && n == 2) return m_engine_info(a[1]);
  if(mode == "news_daily" && n >= 5) return m_news_daily(a[1], a[2], to_float(a[3]), {a.begin() + 4, a.end()});
  throw ReaderError("ValueError", "usage: osa_market_reader yahoo_info TICKER | bars SYMBOL PERIOD INTERVAL | slot SYMBOL PERIOD START [END] | "
                                  "news_bars SYMBOL TIMEOUT | news_options SYMBOL TODAY [NEAR_DAYS MAX_EXPIRIES] | news_runner_bars SYMBOL ... | "
                                  "news_info SYMBOL | news_daily START END TIMEOUT SYMBOL ... | engine_info SYMBOL | "
                                  "hold_history INTERVAL START DELAY SYMBOL ... | day SYMBOL DAY INTERVAL");
}

}  // namespace

int main(int argc, char **argv) {
  setenv("TZ", "America/New_York", 1);               // sessions and daily bar times are US Eastern
  tzset();
  std::vector<std::string> a(argv + 1, argv + argc);
  std::string out;
  int rc = 0;
  try {
    g_free = osafeeds::mode() == "free";
    out = dispatch(a).dump();
  } catch(const ReaderError &e) {
    out = oj{{"error", e.type + ": " + std::string(e.what()).substr(0, 200)}}.dump();
    rc = 1;
  } catch(const F::FetchError &e) {
    out = oj{{"error", "FetchError: " + std::string(e.what()).substr(0, 200)}}.dump();
    rc = 1;
  } catch(const std::exception &e) {
    out = oj{{"error", std::string("RuntimeError: ") + std::string(e.what()).substr(0, 200)}}.dump();
    rc = 1;
  }
  std::fwrite(out.data(), 1, out.size(), stdout);
  std::fputc('\n', stdout);
  std::fflush(stdout);
  return rc;
}
