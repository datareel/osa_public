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

// osa_ticker_reader: the per-ticker reads of the OSA TAM detailed reports (cpp/bin/osa_tam_report analyze) and of the
// OSA FAM company fundamentals (cpp/bin/osa_fam_hold) from Alpaca, Finviz Elite and SEC EDGAR, in C++. It speaks the
// same JSON-lines protocol as python/osa_yahoo/ticker_serve.py (yfinance), so cpp/osa_hold/yahoo_serve.h can start
// either: this one is the primary on the paid data feeds, ticker_serve the backup (and the other way round on the
// free feeds, where this reader serves only the statements from SEC EDGAR).
// README.md in this folder has the op -> source -> column table.
//
//   osa_ticker_reader [--feed paid|free]
//        line 1 on stdin: {"retries": 3, "wait": 2.0, "request_delay": 2.0} -> {"ready": true}
//        then one JSON request per line, one JSON answer per line (history, options, chain, news, upgrades,
//        calendar, info, profile, splits, balance, income); {"quit": true} ends it. A failure answers
//        {"error", "type"}; every answer carries {"throttle": {"requests", "slept"}}.
//
// The feed: --feed, else "feed" in line 1, else osafeeds::mode($OSA_DATA) (cpp/osa_fetch/data_feeds.h).
// Keys only from the environment (APCA_API_KEY_ID / APCA_API_SECRET_KEY, FINVIZ_AUTH_TOKEN, OSA_SEC_USER_AGENT for
// the EDGAR contact): never in argv, a file or a log line; error texts redact them.
// Tests: OSA_TICKER_READER_HTTP_RECORD=DIR keeps every HTTP body (keyed by the URL without the Finviz token);
// OSA_TICKER_READER_HTTP_REPLAY=DIR answers from those files (no network). OSA_TICKER_READER_NOW=EPOCH fixes the
// clock; OSA_TICKER_READER_CACHE=DIR holds company_tickers.json (default $OSAvar or $OSA_DATA/var, osa_ticker_reader/).
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <optional>
#include <regex>
#include <set>
#include <thread>

#include "alpaca_bars.h"
#include "data_feeds.h"
#include "fetch_common.h"
#include "finviz.h"
#include "nlohmann/json.hpp"

namespace fs = std::filesystem;
using json = nlohmann::json;
using osafetch::FetchError;

namespace {

struct DataError : std::runtime_error { using std::runtime_error::runtime_error; };
struct Unavailable : std::runtime_error { using std::runtime_error::runtime_error; };

std::string env(const char *k) { const char *v = std::getenv(k); return v && *v ? v : ""; }
double mono() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
int64_t now_epoch() {
  std::string n = env("OSA_TICKER_READER_NOW");
  if(!n.empty()) { try { return (int64_t)std::stoll(n); } catch(...) {} }
  return (int64_t)time(nullptr);
}
std::string ymd(int64_t day) { int y, m, d; osafetch::ymd_of(day, y, m, d); char b[16]; snprintf(b, sizeof b, "%04d-%02d-%02d", y, m, d); return b; }
void logw(const std::string &lv, const std::string &m) {
  time_t t = time(nullptr); struct tm l; localtime_r(&t, &l); char b[32]; strftime(b, sizeof b, "%Y-%m-%d %H:%M:%S", &l);
  std::cerr << b << " " << lv << " [osa_ticker_reader] " << m << "\n";
}

// ---- the throttle (one for the run: request_delay seconds between the starts of two requests), as ticker_serve
struct Throttle {
  double delay = 0, last = -1, slept = 0; long requests = 0;
  void wait(double min_gap = 0) {
    double gap = std::max(delay, min_gap), now = mono(), start = (last >= 0 && gap > 0) ? std::max(now, last + gap) : now;
    last = start; requests++;
    if(start > now) { slept += start - now; std::this_thread::sleep_for(std::chrono::duration<double>(start - now)); }
  }
};
Throttle throttle;

// ---- HTTP fixtures (tests): the URL without the Finviz token is the key
std::string fixture_key_url(const std::string &url) { return std::regex_replace(url, std::regex("([?&])auth=[^&]*"), "$1auth=X"); }
std::string fnv(const std::string &s) { uint64_t h = 1469598103934665603ULL; for(unsigned char c : s) { h ^= c; h *= 1099511628211ULL; } char b[20]; snprintf(b, sizeof b, "%016llx", (unsigned long long)h); return b; }
std::string rec_dir, rep_dir;

// before every HTTP GET (fetch_common.h's hook, so the Alpaca bars of alpaca_bars.h go through it too): a replay
// answers from its file; otherwise the run throttle (SEC EDGAR: at most 4 requests a second whatever the delay)
std::optional<std::string> pre_hook(const std::string &url) {
  if(rep_dir.empty()) {
    throttle.wait(url.find("sec.gov/") != std::string::npos ? 0.25 : 0.0);
    return std::nullopt;
  }
  std::string k = fixture_key_url(url), p = rep_dir + "/" + fnv(k) + ".body";
  std::ifstream in(p, std::ios::binary);
  if(!in) throw FetchError("no fixture for " + k);
  std::string body((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
  return body;
}
void post_hook(const std::string &url, const std::string &body) {
  if(rec_dir.empty()) return;
  std::error_code ec; fs::create_directories(rec_dir, ec);
  std::string k = fixture_key_url(url), h = fnv(k);
  osafetch::atomic_write_file(rec_dir + "/" + h + ".body", body);
  std::ofstream(rec_dir + "/index.txt", std::ios::app) << h << " " << k << "\n";
}

int retries = 3; double retry_wait = 2.0;

// one GET (the throttle and the fixtures are the hooks above) with the retries (doubling wait); a 4xx other than 429
// and a replay are not retried
std::string get(const std::string &url, const std::vector<std::string> &headers, const std::vector<std::string> &secrets,
                long *status = nullptr, double timeout = 30) {
  double wait = retry_wait;
  for(int attempt = 0;; attempt++) {
    long st = 0;
    try {
      std::string body = osafetch::http_get(url, headers, timeout, secrets, &st);
      if(status) *status = st;
      return body;
    } catch(const FetchError &e) {
      if(status) *status = st;
      bool fatal = !rep_dir.empty() || (st >= 400 && st < 500 && st != 429);
      if(fatal || attempt >= retries) throw;
      logw("WARNING", osafetch::redact(std::string(e.what()), secrets) + ", retry " + std::to_string(attempt + 1) + " of " +
                      std::to_string(retries) + " in " + std::to_string((int)wait) + "s");
      std::this_thread::sleep_for(std::chrono::duration<double>(wait));
      wait *= 2;
    }
  }
}

// ---- Alpaca
std::string akey() { return osafetch::secret("APCA_API_KEY_ID"); }
std::string asec() { return osafetch::secret("APCA_API_SECRET_KEY"); }
json alpaca(const std::string &url, long *status = nullptr) {
  std::string k = akey(), s = asec();
  if(rep_dir.empty() && (k.empty() || s.empty())) throw Unavailable("no Alpaca keys (APCA_API_KEY_ID / APCA_API_SECRET_KEY)");
  std::string body = get(url, {"APCA-API-KEY-ID: " + k, "APCA-API-SECRET-KEY: " + s, "Accept: application/json"}, {k, s}, status);
  return json::parse(body);
}
std::string asym(const std::string &symbol) {
  std::string a = osafetch::alpaca_symbol(symbol);
  if(a.empty()) throw Unavailable(symbol + " is not an Alpaca symbol");
  return a;
}

// ---- the frame helper ({"columns", "dtypes", "rows"}, as ticker_serve's frame())
json frame(const std::vector<std::string> &cols, const std::vector<std::string> &dtypes, const json &rows) {
  return json{{"columns", cols}, {"dtypes", dtypes}, {"rows", rows}};
}
json num_or_null(double x) { return std::isfinite(x) ? json(x) : json(); }

// ---- history: Alpaca bars (osa_fetch/alpaca_bars.h; feed sip; paid feeds only)
std::string feed_mode = "paid";
json op_history(const std::string &symbol, const std::string &period, const std::string &interval) {
  asym(symbol);
  int64_t now = now_epoch();
  osafetch::BarsAnswer a;
  double wait = retry_wait;
  for(int attempt = 0;; attempt++) {
    a = osafetch::history_many({symbol}, period, interval, false, now, "sip", 30);
    if(a.error.empty() || a.error.find("not on Alpaca") != std::string::npos || a.error == "no Alpaca keys" || attempt >= retries || !rep_dir.empty()) break;
    logw("WARNING", symbol + " bars: " + a.error + ", retry " + std::to_string(attempt + 1));
    std::this_thread::sleep_for(std::chrono::duration<double>(wait));
    wait *= 2;
  }
  if(!a.error.empty()) throw DataError("no price history returned for " + symbol + " (" + a.error + ")");
  auto it = a.bars.find(symbol);
  if(it == a.bars.end() || it->second.empty()) throw DataError("no price history returned for " + symbol);
  bool daily = interval == "1d";
  json idx = json::array(), o = json::array(), h = json::array(), l = json::array(), c = json::array(), v = json::array();
  for(auto &b : it->second) {
    char buf[32];
    if(daily) snprintf(buf, sizeof buf, "%s 00:00:00", ymd(b.day).c_str());
    else { time_t x = (time_t)b.t; struct tm t; localtime_r(&x, &t); strftime(buf, sizeof buf, "%Y-%m-%d %H:%M:%S", &t); }
    idx.push_back(buf); o.push_back(b.o); h.push_back(b.h); l.push_back(b.l); c.push_back(b.c); v.push_back(b.v);
  }
  // yfinance: daily bars naive (tz None), intraday bars in the exchange zone
  return json{{"bars", {{"tz", daily ? json() : json("America/New_York")}, {"index", idx}, {"o", o}, {"h", h}, {"l", l}, {"c", c}, {"v", v}, {"v_dtype", "int64"}}}};
}

// ---- options: Alpaca option contracts (expirations, open interest) and snapshots (quote, trade, volume, IV)
std::map<std::string, std::vector<json>> contracts_cache;       // symbol -> contracts (expiring within option_days)
int option_days() { std::string d = env("OSA_TICKER_READER_OPTION_DAYS"); try { return d.empty() ? 120 : std::max(1, std::stoi(d)); } catch(...) { return 120; } }

std::vector<json> list_contracts(const std::string &symbol, const std::string &from, const std::string &to) {
  std::vector<json> out;
  std::string token, base = env("OSA_ALPACA_TRADING_URL");
  std::vector<std::string> bases = base.empty() ? std::vector<std::string>{"https://api.alpaca.markets", "https://paper-api.alpaca.markets"}
                                                : std::vector<std::string>{base};
  for(size_t bi = 0; bi < bases.size(); bi++) {
    out.clear(); token.clear();
    try {
      for(int page = 0; page < 50; page++) {
        std::vector<std::pair<std::string, std::string>> q = {{"underlying_symbols", asym(symbol)}, {"status", "active"},
          {"expiration_date_gte", from}, {"expiration_date_lte", to}, {"limit", "10000"}};
        if(!token.empty()) q.push_back({"page_token", token});
        json d = alpaca(bases[bi] + "/v2/options/contracts?" + osafetch::query(q));
        if(d.contains("option_contracts") && d["option_contracts"].is_array()) for(auto &x : d["option_contracts"]) out.push_back(x);
        token = d.contains("next_page_token") && d["next_page_token"].is_string() ? d["next_page_token"].get<std::string>() : "";
        if(token.empty()) break;
      }
      return out;
    } catch(const FetchError &e) {
      std::string w = e.what();
      if(bi + 1 < bases.size() && (w.rfind("HTTP 401", 0) == 0 || w.rfind("HTTP 403", 0) == 0)) continue;   // a paper key
      throw;
    }
  }
  return out;
}

json op_options(const std::string &symbol) {
  int64_t today = osafetch::et_day_of(now_epoch());
  auto cs = list_contracts(symbol, ymd(today), ymd(today + option_days()));
  contracts_cache[symbol] = cs;
  std::set<std::string> ex;
  for(auto &c : cs) if(c.contains("expiration_date") && c["expiration_date"].is_string()) ex.insert(c["expiration_date"].get<std::string>());
  return json{{"expirations", std::vector<std::string>(ex.begin(), ex.end())}};
}

double jnum(const json &o, const char *k) {
  if(!o.is_object() || !o.contains(k)) return NAN;
  const json &v = o[k];
  if(v.is_number()) return v.get<double>();
  if(v.is_string()) { try { size_t p; double x = std::stod(v.get<std::string>(), &p); return x; } catch(...) {} }
  return NAN;
}
std::string jstr(const json &o, const char *k) { return o.is_object() && o.contains(k) && o[k].is_string() ? o[k].get<std::string>() : ""; }

std::map<std::string, double> spot_cache;
double spot(const std::string &symbol) {
  auto it = spot_cache.find(symbol);
  if(it != spot_cache.end()) return it->second;
  double p = NAN;
  try {
    json d = alpaca("https://data.alpaca.markets/v2/stocks/" + asym(symbol) + "/trades/latest?feed=sip");
    if(d.contains("trade")) p = jnum(d["trade"], "p");
  } catch(const std::exception &e) { logw("WARNING", symbol + " latest trade unavailable (" + std::string(e.what()) + "): inTheMoney left false"); }
  spot_cache[symbol] = p;
  return p;
}

// '2026-11-13T18:16:18.000997459Z' -> '2026-11-13 18:16:18+00:00'
std::string utc_text(const std::string &t) { if(t.size() < 19) return ""; return t.substr(0, 10) + " " + t.substr(11, 8) + "+00:00"; }

json op_chain(const std::string &symbol, const std::string &expiration) {
  std::vector<json> cs;
  auto it = contracts_cache.find(symbol);
  if(it != contracts_cache.end()) { for(auto &c : it->second) if(jstr(c, "expiration_date") == expiration) cs.push_back(c); }
  if(cs.empty()) cs = list_contracts(symbol, expiration, expiration);
  if(cs.empty()) throw DataError("no option contracts for " + symbol + " " + expiration);
  // the snapshots of the expiration: OPRA when the account has it, else the indicative feed
  json snaps = json::object();
  for(const char *feed : {"opra", "indicative"}) {
    try {
      std::string token;
      snaps = json::object();
      for(int page = 0; page < 50; page++) {
        std::vector<std::pair<std::string, std::string>> q = {{"feed", feed}, {"expiration_date", expiration}, {"limit", "1000"}};
        if(!token.empty()) q.push_back({"page_token", token});
        json d = alpaca("https://data.alpaca.markets/v1beta1/options/snapshots/" + asym(symbol) + "?" + osafetch::query(q));
        if(d.contains("snapshots") && d["snapshots"].is_object()) for(auto s = d["snapshots"].begin(); s != d["snapshots"].end(); ++s) snaps[s.key()] = s.value();
        token = d.contains("next_page_token") && d["next_page_token"].is_string() ? d["next_page_token"].get<std::string>() : "";
        if(token.empty()) break;
      }
      break;
    } catch(const FetchError &e) {
      std::string w = e.what();
      if(std::string(feed) == "opra" && (w.rfind("HTTP 403", 0) == 0 || w.rfind("HTTP 401", 0) == 0)) continue;
      throw;
    }
  }
  // the latest session day among the daily bars: a contract's volume counts only on that day
  std::string session;
  for(auto s = snaps.begin(); s != snaps.end(); ++s) { std::string d = jstr(s.value().value("dailyBar", json::object()), "t").substr(0, 10); if(d > session) session = d; }
  double px = spot(symbol);
  std::sort(cs.begin(), cs.end(), [](const json &a, const json &b) { return jnum(a, "strike_price") < jnum(b, "strike_price"); });
  json calls = json::array(), puts = json::array();
  for(auto &c : cs) {
    std::string sym = jstr(c, "symbol"), type = jstr(c, "type");
    json s = snaps.contains(sym) ? snaps[sym] : json::object();
    json q = s.value("latestQuote", json::object()), tr = s.value("latestTrade", json::object()), db = s.value("dailyBar", json::object()),
         pb = s.value("prevDailyBar", json::object());
    double strike = jnum(c, "strike_price"), last = jnum(tr, "p");
    if(!std::isfinite(last)) last = 0.0;
    bool today = !session.empty() && jstr(db, "t").substr(0, 10) == session;
    double vol = today ? jnum(db, "v") : NAN, prev = jnum(pb, "c"), change = 0.0, pct = 0.0;
    if(today && std::isfinite(prev) && prev > 0 && std::isfinite(jnum(db, "c"))) { change = jnum(db, "c") - prev; pct = change / prev * 100; }
    double oi = jnum(c, "open_interest");
    // Alpaca's IV only (never solved here); an expiration with none at all reads as empty to yahoo_serve.h, which
    // then asks the yfinance backup for that chain
    double iv = jnum(s, "impliedVolatility");
    bool itm = std::isfinite(px) && std::isfinite(strike) && (type == "call" ? strike < px : strike > px);
    json row = json::array({sym, tr.contains("t") ? json(utc_text(jstr(tr, "t"))) : json(), num_or_null(strike), last,
                            num_or_null(jnum(q, "bp")), num_or_null(jnum(q, "ap")), change, pct, num_or_null(vol),
                            (long long)(std::isfinite(oi) ? oi : 0), num_or_null(iv), itm, "REGULAR", "USD"});
    (type == "call" ? calls : puts).push_back(row);
  }
  static const std::vector<std::string> cols = {"contractSymbol", "lastTradeDate", "strike", "lastPrice", "bid", "ask", "change", "percentChange",
                                                "volume", "openInterest", "impliedVolatility", "inTheMoney", "contractSize", "currency"};
  static const std::vector<std::string> dt = {"str", "datetime64[s, UTC]", "float64", "float64", "float64", "float64", "float64", "float64",
                                              "float64", "int64", "float64", "bool", "str", "str"};
  return json{{"calls", frame(cols, dt, calls)}, {"puts", frame(cols, dt, puts)}};
}

// ---- news: Alpaca news (v1beta1/news), the last 30 days, shaped as Yahoo's news items (content.title, pubDate...)
std::map<std::string, std::vector<json>> news_cache;
const std::vector<json> &alpaca_news(const std::string &symbol) {
  auto it = news_cache.find(symbol);
  if(it != news_cache.end()) return it->second;
  std::vector<json> out;
  int64_t start = now_epoch() - 30 * 86400;
  std::string token;
  for(int page = 0; page < 4; page++) {
    std::vector<std::pair<std::string, std::string>> q = {{"symbols", asym(symbol)}, {"start", osafetch::iso_utc(start - start % 3600)},
      {"limit", "50"}, {"sort", "desc"}, {"include_content", "false"}};
    if(!token.empty()) q.push_back({"page_token", token});
    json d = alpaca("https://data.alpaca.markets/v1beta1/news?" + osafetch::query(q));
    if(d.contains("news") && d["news"].is_array()) for(auto &n : d["news"]) out.push_back(n);
    token = d.contains("next_page_token") && d["next_page_token"].is_string() ? d["next_page_token"].get<std::string>() : "";
    if(token.empty()) break;
  }
  return news_cache[symbol] = out;
}

// the newest NEWS_ITEMS items, as many as yfinance's Ticker.news gives, so the TAM news counts do not move with the
// source (the upgrades read the whole 30 days)
const size_t NEWS_ITEMS = 10;
json op_news(const std::string &symbol) {
  json out = json::array();
  for(auto &n : alpaca_news(symbol)) {
    if(out.size() >= NEWS_ITEMS) break;
    json content = {{"title", jstr(n, "headline")}, {"pubDate", jstr(n, "created_at")}, {"summary", jstr(n, "summary")},
                    {"contentType", "STORY"}, {"provider", {{"displayName", jstr(n, "source")}}}, {"canonicalUrl", {{"url", jstr(n, "url")}}}};
    out.push_back(json{{"id", n.contains("id") ? json(std::to_string(n["id"].get<long long>())) : json()}, {"content", content}});
  }
  return json{{"news", out}};
}

// ---- upgrades: the analyst rating headlines among the Alpaca news, as yfinance's upgrades_downgrades frame
struct Grade { std::string date, firm, to, from, action, pt_action; double pt = NAN, prior = NAN; };
double money(const std::string &s) { std::string t; for(char c : s) if(c != ',') t += c; try { return std::stod(t); } catch(...) { return NAN; } }

std::optional<Grade> parse_grade(const std::string &h) {
  static const std::regex verb(R"(\b(Upgrades|Downgrades|Maintains|Reiterates|Initiates Coverage [Oo]n|Initiates|Resumes Coverage [Oo]n|Assumes Coverage [Oo]n|Reinstates Coverage [Oo]n|Raises|Lowers|Cuts|Boosts|Adjusts|Trims|Lifts)\b)");
  std::smatch m;
  if(!std::regex_search(h, m, verb)) return std::nullopt;
  Grade g;
  g.firm = osafetch::trim(m.prefix().str());
  std::string v = m[1].str(), rest = m.suffix().str();
  if(g.firm.empty() || g.firm.size() > 60) return std::nullopt;
  bool pt = std::regex_search(h, std::regex(R"(\b[Pp]rice [Tt]arget\b)"));
  std::smatch x;
  auto grade_clean = [](std::string s) { s = std::regex_replace(s, std::regex(R"(\s+[Rr]ating$)"), ""); return osafetch::trim(s); };
  if(v == "Upgrades" || v == "Downgrades") {
    g.action = v == "Upgrades" ? "up" : "down";
    if(std::regex_search(rest, x, std::regex(R"(\bto (.+?)(?: [Ff]rom (.+?))?(?:,|;|$))"))) { g.to = grade_clean(x[1].str()); if(x[2].matched) g.from = grade_clean(x[2].str()); }
  } else if(v == "Maintains" || v == "Reiterates") {
    g.action = v == "Maintains" ? "main" : "reit";
    if(std::regex_search(rest, x, std::regex(R"(^\s*(.+?)\s+(?:[Rr]ating\s+)?[Oo]n\b)")) && x[1].str().find('$') == std::string::npos &&
       !std::regex_search(x[1].str(), std::regex(R"([Pp]rice [Tt]arget)")))
      g.to = grade_clean(x[1].str());
    if(g.to.empty() && !pt) return std::nullopt;
    g.from = g.to;
  } else if(v.rfind("Initiates", 0) == 0 || v.rfind("Resumes", 0) == 0 || v.rfind("Assumes", 0) == 0 || v.rfind("Reinstates", 0) == 0) {
    // "Apple Initiates Replacement Program" is no coverage: a coverage verb, or a rating, or a price target
    if(v == "Initiates" && !std::regex_search(rest, std::regex(R"(\b[Rr]ating\b|\b[Cc]overage\b)")) && !pt) return std::nullopt;
    g.action = "init";
    if(std::regex_search(rest, x, std::regex(R"([Ww]ith (?:an? )?(.+?)(?: [Rr]ating)?(?:,|;|$))"))) g.to = grade_clean(x[1].str());
  } else {
    if(!pt) return std::nullopt;                                     // "Raises Guidance" is no analyst action
    g.action = "main";
    g.pt_action = (v == "Raises" || v == "Boosts" || v == "Lifts") ? "Raises" : (v == "Adjusts") ? "Adjusts" : "Lowers";
  }
  if(pt) {
    if(g.pt_action.empty()) {
      if(std::regex_search(h, x, std::regex(R"(\b(Raises|Lowers|Cuts|Boosts|Maintains|Announces|Sets|Adjusts)\b[^,;]*[Pp]rice [Tt]arget)"))) {
        std::string a = x[1].str();
        g.pt_action = a == "Cuts" ? "Lowers" : a == "Boosts" ? "Raises" : a == "Sets" ? "Announces" : a;
      }
    }
    if(std::regex_search(h, x, std::regex(R"(\bto \$([\d,]+(?:\.\d+)?))"))) g.pt = money(x[1].str());
    else if(std::regex_search(h, x, std::regex(R"(\b(?:of|at|Maintains) \$([\d,]+(?:\.\d+)?))"))) g.pt = money(x[1].str());
    else if(std::regex_search(h, x, std::regex(R"(\$([\d,]+(?:\.\d+)?) [Pp]rice [Tt]arget)"))) g.pt = money(x[1].str());
    if(std::regex_search(h, x, std::regex(R"(\b[Ff]rom \$([\d,]+(?:\.\d+)?))"))) g.prior = money(x[1].str());
  }
  return g;
}

json op_upgrades(const std::string &symbol) {
  json rows = json::array();
  for(auto &n : alpaca_news(symbol)) {
    auto g = parse_grade(jstr(n, "headline"));
    if(!g) continue;
    std::string t = jstr(n, "created_at");
    rows.push_back(json::array({t.size() >= 19 ? t.substr(0, 10) + " " + t.substr(11, 8) : t, g->firm, g->to, g->from, g->action, g->pt_action,
                                num_or_null(g->pt), num_or_null(g->prior)}));
  }
  if(rows.empty()) return json{{"upgrades", nullptr}};
  return json{{"upgrades", frame({"GradeDate", "Firm", "ToGrade", "FromGrade", "Action", "priceTargetAction", "currentPriceTarget", "priorPriceTarget"},
                                 {"datetime64[s]", "str", "str", "str", "str", "str", "float64", "float64"}, rows)}};
}

// ---- Finviz Elite: one export row per ticker (every column of the custom view; the header names say which is which)
std::map<std::string, std::map<std::string, std::string>> finviz_cache;
const std::map<std::string, std::string> &finviz_row(const std::string &symbol) {
  auto it = finviz_cache.find(symbol);
  if(it != finviz_cache.end()) return it->second;
  std::string auth = osafetch::secret("FINVIZ_AUTH_TOKEN");
  if(rep_dir.empty() && auth.empty()) throw Unavailable("no Finviz Elite auth token (FINVIZ_AUTH_TOKEN)");
  std::string cols;
  for(int i = 0; i <= 160; i++) cols += (i ? "," : "") + std::to_string(i);
  std::string url = std::string(osafetch::EXPORT_URL) + "?" + osafetch::query({{"v", "152"}, {"t", symbol}, {"c", cols}, {"auth", auth}});
  std::string body = get(url, {"User-Agent: OSA market data (Finviz Elite export)"}, {auth});
  auto rows = osafetch::csv_rows(body);
  if(rows.empty() || std::find(rows[0].begin(), rows[0].end(), "Ticker") == rows[0].end())
    throw FetchError("no table in the Finviz export (check the auth token or subscription)");
  std::map<std::string, std::string> row;
  for(size_t r = 1; r < rows.size(); r++) {
    std::map<std::string, std::string> m;
    for(size_t i = 0; i < rows[0].size() && i < rows[r].size(); i++) m[rows[0][i]] = rows[r][i];
    if(m["Ticker"] == symbol) { row = m; break; }
  }
  if(row.empty()) throw DataError(symbol + " is not in the Finviz Elite export");
  return finviz_cache[symbol] = row;
}
double fz(const std::map<std::string, std::string> &r, const char *c, double scale = 1) {
  auto it = r.find(c);
  if(it == r.end()) return NAN;
  double v = osafetch::parse_number(it->second);
  return std::isfinite(v) ? v * scale : NAN;
}
std::string fzs(const std::map<std::string, std::string> &r, const char *c) { auto it = r.find(c); return it == r.end() ? "" : osafetch::trim(it->second); }
// '11/2/2026 4:30:00 PM' or '11/12/2026' -> '2026-11-02'
std::string us_date(const std::string &t) {
  int m, d, y;
  if(sscanf(t.c_str(), "%d/%d/%d", &m, &d, &y) != 3 || m < 1 || m > 12 || d < 1 || d > 31) return "";
  char b[16]; snprintf(b, sizeof b, "%04d-%02d-%02d", y, m, d); return b;
}

json op_calendar(const std::string &symbol) {
  auto &r = finviz_row(symbol);
  json cal = json::object();
  std::string e = us_date(fzs(r, "Earnings Date")), x = us_date(fzs(r, "Dividend Ex Date"));
  // Finviz keeps the last report's date until the next one is set: only an upcoming date is an earnings date here
  // (a past one leaves the answer empty, so the yfinance backup is asked)
  if(!e.empty() && e >= ymd(osafetch::et_day_of(now_epoch()))) cal["Earnings Date"] = json::array({e});
  if(!x.empty()) cal["Ex-Dividend Date"] = x;
  return json{{"calendar", cal.empty() ? json() : cal}};
}

json typed(double v, bool integer) {                  // ticker_serve's info: {"v", "t"}
  if(!std::isfinite(v)) return json{{"v", nullptr}, {"t", "NoneType"}};
  if(integer) return json{{"v", (long long)std::llround(v)}, {"t", "int"}};
  return json{{"v", v}, {"t", "float"}};
}
json op_info(const std::string &symbol) {
  auto &r = finviz_row(symbol);
  json info = json::object();
  info["sharesShort"] = typed(fz(r, "Short Interest", 1e6), true);
  info["sharesShortPriorMonth"] = typed(NAN, false);                 // no source
  info["floatShares"] = typed(fz(r, "Shares Float", 1e6), true);
  info["averageVolume"] = typed(fz(r, "Average Volume", 1e3), true);
  info["shortPercentOfFloat"] = typed(fz(r, "Short Float"), false);
  info["shortRatio"] = typed(fz(r, "Short Ratio"), false);
  info["dateShortInterest"] = typed(NAN, false);                     // no source
  return json{{"info", info}};
}

// ---- splits: Alpaca corporate actions (forward and reverse splits)
std::map<std::string, std::vector<std::pair<std::string, double>>> splits_cache;
const std::vector<std::pair<std::string, double>> &alpaca_splits(const std::string &symbol) {
  auto it = splits_cache.find(symbol);
  if(it != splits_cache.end()) return it->second;
  std::vector<std::pair<std::string, double>> out;
  std::string token, end = ymd(osafetch::et_day_of(now_epoch()) + 90);
  for(int page = 0; page < 10; page++) {
    std::vector<std::pair<std::string, std::string>> q = {{"symbols", asym(symbol)}, {"types", "forward_split,reverse_split"},
      {"start", "1990-01-01"}, {"end", end}, {"limit", "1000"}};
    if(!token.empty()) q.push_back({"page_token", token});
    json d = alpaca("https://data.alpaca.markets/v1/corporate-actions?" + osafetch::query(q));
    if(d.contains("corporate_actions") && d["corporate_actions"].is_object())
      for(const char *k : {"forward_splits", "reverse_splits"})
        if(d["corporate_actions"].contains(k) && d["corporate_actions"][k].is_array())
          for(auto &s : d["corporate_actions"][k]) {
            double nw = jnum(s, "new_rate"), old = jnum(s, "old_rate");
            std::string day = jstr(s, "ex_date");
            if(day.empty() || !(nw > 0) || !(old > 0)) continue;
            out.push_back({day, nw / old});
          }
    token = d.contains("next_page_token") && d["next_page_token"].is_string() ? d["next_page_token"].get<std::string>() : "";
    if(token.empty()) break;
  }
  std::sort(out.begin(), out.end());
  // only the splits on or before today (yfinance lists the done ones)
  std::string today = ymd(osafetch::et_day_of(now_epoch()));
  out.erase(std::remove_if(out.begin(), out.end(), [&](auto &s) { return s.first > today; }), out.end());
  return splits_cache[symbol] = out;
}
json op_splits(const std::string &symbol) {
  json out = json::array();
  for(auto &s : alpaca_splits(symbol)) out.push_back(json::array({s.first, s.second}));
  return json{{"splits", out}};
}
std::string ratio_text(double r) {                       // yfinance lastSplitFactor: '4:1', '1:10'
  auto g = [](double x) { char b[32]; snprintf(b, sizeof b, "%g", x); return std::string(b); };
  return r >= 1 ? g(r) + ":1" : "1:" + g(1 / r);
}

json edgar_profile(const std::string &symbol);

// ---- profile: the Finviz Elite row as yfinance .info keys (README.md has the table); a key with no source is left out
json op_profile(const std::string &symbol) {
  auto &r = finviz_row(symbol);
  json i = json::object();
  auto put = [&](const char *k, double v) { if(std::isfinite(v)) i[k] = v; };
  auto puti = [&](const char *k, double v) { if(std::isfinite(v)) i[k] = (long long)std::llround(v); };
  auto puts = [&](const char *k, const std::string &v) { if(!v.empty()) i[k] = v; };
  double price = fz(r, "Price"), shares = fz(r, "Shares Outstanding", 1e6), cap = fz(r, "Market Cap", 1e6), ev = fz(r, "Enterprise Value", 1e6);
  std::string company = fzs(r, "Company");
  puts("longName", company); puts("shortName", company); puts("symbol", symbol);
  puts("sector", fzs(r, "Sector")); puts("industry", fzs(r, "Industry"));
  std::string country = fzs(r, "Country");
  puts("country", country == "USA" ? "United States" : country);
  std::string ex = fzs(r, "Exchange");
  static const std::map<std::string, std::string> exm = {{"NASD", "NMS"}, {"NYSE", "NYQ"}, {"AMEX", "ASE"}, {"ARCA", "PCX"}, {"CBOE", "BTS"}};
  puts("exchange", exm.count(ex) ? exm.at(ex) : ex);
  std::string st = fzs(r, "Security Type"), ind = fzs(r, "Industry");
  puts("quoteType", st == "ETF" || ind == "Exchange Traded Fund" ? "ETF" : st == "Stock" ? "EQUITY" : st);
  puts("currency", "USD");
  put("currentPrice", price); put("regularMarketPrice", price); put("previousClose", fz(r, "Prev Close"));
  put("trailingEps", fz(r, "EPS (ttm)"));
  double fpe = fz(r, "Forward P/E");
  put("forwardPE", fpe);
  if(std::isfinite(price) && std::isfinite(fpe) && fpe != 0) put("forwardEps", price / fpe);
  put("trailingPE", fz(r, "P/E")); put("trailingPegRatio", fz(r, "PEG")); put("priceToBook", fz(r, "P/B"));
  double book = fz(r, "Book/sh");
  put("bookValue", book); put("priceToSalesTrailing12Months", fz(r, "P/S"));
  double eve = fz(r, "EV/EBITDA");
  put("enterpriseToEbitda", eve); put("enterpriseToRevenue", fz(r, "EV/Sales"));
  put("returnOnEquity", fz(r, "Return on Equity")); put("returnOnAssets", fz(r, "Return on Assets"));
  put("profitMargins", fz(r, "Profit Margin")); put("operatingMargins", fz(r, "Operating Margin")); put("grossMargins", fz(r, "Gross Margin"));
  put("revenueGrowth", fz(r, "Sales Growth Quarter Over Quarter")); put("earningsGrowth", fz(r, "EPS Growth Quarter Over Quarter"));
  double pfcf = fz(r, "P/Free Cash Flow");
  if(std::isfinite(cap) && std::isfinite(pfcf) && pfcf != 0) put("freeCashflow", cap / pfcf);
  put("currentRatio", fz(r, "Current Ratio")); put("quickRatio", fz(r, "Quick Ratio"));
  double cash_sh = fz(r, "Cash/sh");
  if(std::isfinite(cash_sh) && std::isfinite(shares)) put("totalCash", cash_sh * shares);
  double de = fz(r, "Total Debt/Equity");
  if(std::isfinite(de)) put("debtToEquity", de * 100);
  if(std::isfinite(de) && std::isfinite(book) && std::isfinite(shares) && book > 0) put("totalDebt", de * book * shares);
  put("totalRevenue", fz(r, "Sales", 1e6));
  if(std::isfinite(ev) && std::isfinite(eve) && eve != 0) put("ebitda", ev / eve);
  put("netIncomeToCommon", fz(r, "Income", 1e6));
  put("enterpriseValue", ev); put("marketCap", cap); puti("sharesOutstanding", shares);
  double div = fz(r, "Dividend TTM");
  if(std::isfinite(div) && std::isfinite(price) && price > 0) put("trailingAnnualDividendYield", div / price);
  put("trailingAnnualDividendRate", div);
  put("payoutRatio", fz(r, "Payout Ratio"));
  put("targetMeanPrice", fz(r, "Target Price")); put("recommendationMean", fz(r, "Analyst Recom"));
  {
    std::smatch m; std::string rg = fzs(r, "52-Week Range");
    if(std::regex_match(rg, m, std::regex(R"(\s*([\d.,]+)\s*-\s*([\d.,]+)\s*)"))) { put("fiftyTwoWeekLow", money(m[1].str())); put("fiftyTwoWeekHigh", money(m[2].str())); }
  }
  put("beta", fz(r, "Beta")); puti("fullTimeEmployees", fz(r, "Employees"));
  puti("floatShares", fz(r, "Shares Float", 1e6)); puti("sharesShort", fz(r, "Short Interest", 1e6));
  put("shortPercentOfFloat", fz(r, "Short Float")); put("shortRatio", fz(r, "Short Ratio"));
  puti("averageVolume", fz(r, "Average Volume", 1e3));
  put("heldPercentInsiders", fz(r, "Insider Ownership")); put("heldPercentInstitutions", fz(r, "Institutional Ownership"));
  // the last split from the Alpaca corporate actions (FAM's reverse split check reads lastSplitFactor / lastSplitDate)
  try {
    auto &sp = alpaca_splits(symbol);
    if(!sp.empty()) {
      i["lastSplitFactor"] = ratio_text(sp.back().second);
      int y, m, d;
      if(sscanf(sp.back().first.c_str(), "%d-%d-%d", &y, &m, &d) == 3) i["lastSplitDate"] = (long long)osafetch::dnum(y, m, d) * 86400;
    }
  } catch(const std::exception &e) { logw("WARNING", symbol + " splits unavailable for the profile (" + std::string(e.what()) + ")"); }
  // the cash flows (and EBITDA / total debt where Finviz shows no ratio, e.g. a negative one) from SEC EDGAR, trailing 12 months
  if(env("OSA_TICKER_READER_NO_EDGAR_PROFILE").empty()) {
    try {
      json e = edgar_profile(symbol);
      for(auto it = e.begin(); it != e.end(); ++it) if(!i.contains(it.key())) i[it.key()] = it.value();
    } catch(const std::exception &e) { logw("WARNING", symbol + " SEC EDGAR cash flows unavailable for the profile (" + std::string(e.what()) + ")"); }
  }
  return json{{"info", i}};
}

// ---- SEC EDGAR: companyfacts -> the balance sheet (quarterly) and the income statement (annual), yfinance labels
// the contact address in OSA_SEC_USER_AGENT (redacted from every error like a key)
std::string sec_contact() {
  std::string v = osafetch::secret("OSA_SEC_USER_AGENT");
  std::smatch m;
  if(std::regex_search(v, m, std::regex(R"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]+)"))) return m.str();
  return v;
}
std::string sec_ua() { std::string c = sec_contact(); return c.empty() ? "" : "osa_prod research reader " + c; }
json sec_json(const std::string &url) {
  std::string ua = sec_ua();
  if(rep_dir.empty() && ua.empty()) throw Unavailable("no SEC EDGAR contact (OSA_SEC_USER_AGENT)");
  return json::parse(get(url, {"User-Agent: " + ua}, {ua, sec_contact()}));   // at most 4 a second (pre_hook)
}
fs::path cache_dir() {
  std::string d = env("OSA_TICKER_READER_CACHE");
  if(!d.empty()) return d;
  std::string v = env("OSAvar");
  if(v.empty()) { std::string data = env("OSA_DATA"); if(data.empty()) data = env("OSAdata"); if(!data.empty()) v = data + "/var"; }
  if(v.empty()) v = env("HOME") + "/.cache";
  return fs::path(v) / "osa_ticker_reader";
}
std::map<std::string, long long> cik_map;
long long cik_of(const std::string &symbol) {
  if(cik_map.empty()) {
    fs::path p = cache_dir() / "company_tickers.json";
    json doc;
    struct stat st;
    bool fresh = stat(p.c_str(), &st) == 0 && (double)time(nullptr) - (double)st.st_mtime < 86400;
    if(fresh) { try { std::ifstream in(p); doc = json::parse(in); } catch(...) { doc = json(); } }
    if(!doc.is_object()) {
      try {
        doc = sec_json("https://www.sec.gov/files/company_tickers.json");
        std::error_code ec; fs::create_directories(p.parent_path(), ec);
        if(!osafetch::atomic_write_file(p.string(), doc.dump())) logw("WARNING", "company_tickers.json cache not written in " + p.parent_path().string());
      } catch(const std::exception &e) {
        if(stat(p.c_str(), &st) != 0) throw;
        logw("WARNING", std::string("company_tickers.json not downloaded (") + e.what() + "), using the cached copy");
        std::ifstream in(p); doc = json::parse(in);
      }
    }
    for(auto it = doc.begin(); it != doc.end(); ++it) {
      const json &r = it.value();
      if(!r.is_object() || !r.contains("ticker") || !r.contains("cik_str")) continue;
      std::string t = r["ticker"].get<std::string>();
      for(auto &c : t) c = (char)std::toupper((unsigned char)c);
      long long cik = r["cik_str"].is_number() ? r["cik_str"].get<long long>() : std::stoll(r["cik_str"].get<std::string>());
      if(!cik_map.count(t)) cik_map[t] = cik;
    }
  }
  std::string t = symbol;
  for(auto &c : t) c = (char)std::toupper((unsigned char)c);
  auto it = cik_map.find(t);
  if(it == cik_map.end()) { std::string d = t; std::replace(d.begin(), d.end(), '.', '-'); it = cik_map.find(d); }
  if(it == cik_map.end()) throw DataError(symbol + " has no SEC CIK (company_tickers.json)");
  return it->second;
}
std::map<long long, json> facts_cache;
const json &company_facts(const std::string &symbol) {
  long long cik = cik_of(symbol);
  auto it = facts_cache.find(cik);
  if(it != facts_cache.end()) return it->second;
  char url[96]; snprintf(url, sizeof url, "https://data.sec.gov/api/xbrl/companyfacts/CIK%010lld.json", cik);
  json d = sec_json(url);
  facts_cache.clear();                                                   // one company at a time
  return facts_cache[cik] = d;
}

struct Fact { std::string start, end, filed; double val; };
bool report_form(const std::string &f) {
  for(const char *p : {"10-Q", "10-K", "20-F", "40-F"}) if(f.rfind(p, 0) == 0) return true;
  return false;
}
int64_t day_num(const std::string &t) { int y, m, d; if(sscanf(t.c_str(), "%d-%d-%d", &y, &m, &d) != 3) return 0; return osafetch::dnum(y, m, d); }
// a tag's facts (end -> the latest filed value): instant (no start) or annual (a 350-380 day duration from a 10-K / 20-F / 40-F)
// a period end over 15 months before today is stale: left out, so the key stays missing (the backup fills it)
std::string stale_before() { return ymd(osafetch::et_day_of(now_epoch()) - 457); }
// the facts of a tag in USD (usd_only), or in its first unit (the statements: Altman Z'' is ratios only)
const json *unit_rows(const json &facts, const char *tax, const std::string &tag, bool usd_only) {
  if(!facts.contains("facts") || !facts["facts"].contains(tax) || !facts["facts"][tax].contains(tag)) return nullptr;
  const json &units = facts["facts"][tax][tag]["units"];
  if(!units.is_object() || units.empty()) return nullptr;
  if(units.contains("USD")) return &units["USD"];
  return usd_only ? nullptr : &units.begin().value();
}
std::map<std::string, double> tag_values(const json &facts, const std::string &tag, bool annual, bool usd_only = false) {
  std::map<std::string, double> out;
  std::map<std::string, std::string> filed;
  for(const char *tax : {"us-gaap", "ifrs-full"}) {
    const json *rp = unit_rows(facts, tax, tag, usd_only);
    if(!rp) continue;
    const json &rows = *rp;
    for(auto &r : rows) {
      std::string form = jstr(r, "form"), start = jstr(r, "start"), end = jstr(r, "end"), fd = jstr(r, "filed");
      if(!report_form(form) || end.empty() || !r.contains("val") || !r["val"].is_number()) continue;
      if(annual) {
        if(start.empty() || form.rfind("10-Q", 0) == 0) continue;
        int64_t len = day_num(end) - day_num(start);
        if(len < 350 || len > 380) continue;
      } else if(!start.empty()) continue;
      if(!out.count(end) || fd >= filed[end]) { out[end] = r["val"].get<double>(); filed[end] = fd; }
    }
    if(!out.empty()) break;
  }
  return out;
}

struct Row { std::string label; std::vector<std::string> tags; };
json statement(const std::string &symbol, bool annual) {
  const json &f = company_facts(symbol);
  std::vector<Row> rows = annual ? std::vector<Row>{
      {"Total Revenue", {"Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet", "RevenueFromContractWithCustomerIncludingAssessedTax", "Revenue"}},
      {"Gross Profit", {"GrossProfit"}},
      {"Operating Income", {"OperatingIncomeLoss", "ProfitLossFromOperatingActivities"}},
      {"Pretax Income", {"IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
                         "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments", "ProfitLossBeforeTax"}},
      {"Interest Expense", {"InterestExpense", "InterestExpenseNonoperating", "FinanceCosts"}},
      {"Net Income", {"NetIncomeLoss", "ProfitLossAttributableToOwnersOfParent", "ProfitLoss"}}}
    : std::vector<Row>{
      {"Total Assets", {"Assets"}},
      {"Current Assets", {"AssetsCurrent", "CurrentAssets"}},
      {"Current Liabilities", {"LiabilitiesCurrent", "CurrentLiabilities"}},
      {"Total Liabilities Net Minority Interest", {"Liabilities"}},
      {"Stockholders Equity", {"StockholdersEquity", "EquityAttributableToOwnersOfParent"}},
      {"Total Equity Gross Minority Interest", {"StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "Equity"}},
      {"Retained Earnings", {"RetainedEarningsAccumulatedDeficit", "RetainedEarnings"}},
      {"Cash And Cash Equivalents", {"CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents"}}};
  std::vector<std::map<std::string, double>> vals;
  std::set<std::string> ends;
  for(auto &r : rows) {
    std::map<std::string, double> m;
    for(auto &t : r.tags) for(auto &kv : tag_values(f, t, annual)) if(!m.count(kv.first)) m[kv.first] = kv.second;   // the first tag wins
    vals.push_back(m);
  }
  // the columns: the period ends of the anchor rows (total assets; revenue / operating income / net income), newest first
  for(size_t k = 0; k < rows.size(); k++)
    if((!annual && k == 0) || (annual && (k == 0 || k == 2 || k == 5))) for(auto &kv : vals[k]) ends.insert(kv.first);
  std::vector<std::string> cols(ends.rbegin(), ends.rend());
  if(cols.size() > (annual ? 4u : 5u)) cols.resize(annual ? 4 : 5);
  // no period in the last 15 months (a company that stopped filing, a tag change EDGAR does not show): no statement,
  // so the backup is asked
  if(cols.empty() || cols[0] < stale_before()) return json{{"statement", nullptr}};
  json index = json::array(), out = json::array();
  auto add = [&](const std::string &label, const std::function<double(const std::string &)> &at) {
    json r = json::array(); bool any = false;
    for(auto &c : cols) { double v = at(c); r.push_back(num_or_null(v)); any |= std::isfinite(v); }
    if(any) { index.push_back(label); out.push_back(r); }
  };
  auto at = [&](size_t k) { return [&, k](const std::string &c) { auto it = vals[k].find(c); return it == vals[k].end() ? NAN : it->second; }; };
  for(size_t k = 0; k < rows.size(); k++) {
    if(!annual && k == 3) {                                     // total liabilities, or derived: liabilities and equity - equity
      auto le = tag_values(f, "LiabilitiesAndStockholdersEquity", false);
      add(rows[k].label, [&](const std::string &c) {
        auto it = vals[3].find(c);
        if(it != vals[3].end()) return it->second;
        auto l = le.find(c);
        if(l == le.end()) return (double)NAN;
        auto eq = vals[5].find(c);
        if(eq != vals[5].end()) return l->second - eq->second;
        eq = vals[4].find(c);
        return eq == vals[4].end() ? (double)NAN : l->second - eq->second;
      });
      continue;
    }
    add(rows[k].label, at(k));
  }
  if(!annual) add("Working Capital", [&](const std::string &c) { double a = at(1)(c), l = at(2)(c); return a - l; });
  else add("EBIT", [&](const std::string &c) {        // pretax income + interest expense; no interest expense: operating income
    double p = at(3)(c), i = at(4)(c);
    return std::isfinite(p) && std::isfinite(i) ? p + i : at(2)(c);
  });
  return json{{"statement", {{"index", index}, {"rows", out}}}};
}

// a duration tag's raw facts (from the reports), and its trailing 12 months: the last annual value plus this fiscal
// year's year-to-date less last year's same span; the annual value alone when the quarters are missing
std::vector<Fact> duration_facts(const json &facts, const std::string &tag) {      // USD only (the profile)
  std::vector<Fact> out;
  for(const char *tax : {"us-gaap", "ifrs-full"}) {
    const json *rp = unit_rows(facts, tax, tag, true);
    if(!rp) continue;
    for(auto &r : *rp) {
      if(!report_form(jstr(r, "form")) || jstr(r, "start").empty() || !r.contains("val") || !r["val"].is_number()) continue;
      out.push_back({jstr(r, "start"), jstr(r, "end"), jstr(r, "filed"), r["val"].get<double>()});
    }
    if(!out.empty()) break;
  }
  return out;
}
struct Ttm { double value = NAN; std::string end; };
Ttm ttm_of_tag(const json &facts, const std::string &tag) {
  auto fs_ = duration_facts(facts, tag);
  auto find = [&](std::function<bool(const Fact &)> ok) {
    const Fact *best = nullptr;
    for(auto &f : fs_) if(ok(f) && (!best || f.end > best->end || (f.end == best->end && f.filed > best->filed))) best = &f;
    return best;
  };
  const Fact *annual = find([](const Fact &f) { int64_t n = day_num(f.end) - day_num(f.start); return n >= 350 && n <= 380; });
  if(!annual) return {};
  int64_t fy_end = day_num(annual->end);
  const Fact *ytd = find([&](const Fact &f) { int64_t n = day_num(f.end) - day_num(f.start); return std::llabs(day_num(f.start) - (fy_end + 1)) <= 10 && n >= 80 && n < 350; });
  if(!ytd) return {annual->val, annual->end};
  int64_t len = day_num(ytd->end) - day_num(ytd->start), yend = day_num(ytd->end);
  const Fact *prior = find([&](const Fact &f) {
    int64_t n = day_num(f.end) - day_num(f.start);
    return std::llabs(day_num(f.end) - (yend - 364)) <= 10 && std::llabs(n - len) <= 10 && f.end <= annual->end;
  });
  if(!prior) return {annual->val, annual->end};
  return {annual->val + ytd->val - prior->val, ytd->end};
}
// the trailing 12 months of the tag with the newest period (a company that changed tags keeps reporting the new one);
// nothing when that period is stale
Ttm ttm(const json &facts, const std::vector<std::string> &tags) {
  Ttm best;
  for(auto &tag : tags) { Ttm t = ttm_of_tag(facts, tag); if(std::isfinite(t.value) && t.end > best.end) best = t; }
  if(best.end.empty() || best.end < stale_before()) return {};
  return best;
}
// the newest instant value among the tags (USD), with its period end; nothing when stale
Ttm latest_instant(const json &facts, const std::vector<std::string> &tags) {
  Ttm best;
  for(auto &t : tags) {
    auto v = tag_values(facts, t, false, true);
    if(!v.empty() && v.rbegin()->first > best.end) best = {v.rbegin()->second, v.rbegin()->first};
  }
  if(best.end.empty() || best.end < stale_before()) return {};
  return best;
}
double instant_at(const json &facts, const std::vector<std::string> &tags, const std::string &end) {
  for(auto &t : tags) { auto v = tag_values(facts, t, false, true); auto it = v.find(end); if(it != v.end()) return it->second; }
  return NAN;
}
json edgar_profile(const std::string &symbol) {
  const json &f = company_facts(symbol);
  json out = json::object();
  Ttm ocf = ttm(f, {"NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations", "CashFlowsFromUsedInOperatingActivities"});
  Ttm capex = ttm(f, {"PaymentsToAcquirePropertyPlantAndEquipment", "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"});
  Ttm opinc = ttm(f, {"OperatingIncomeLoss", "ProfitLossFromOperatingActivities"});
  Ttm da = ttm(f, {"DepreciationDepletionAndAmortization", "DepreciationAndAmortization", "DepreciationAmortizationAndAccretionNet", "DepreciationAndAmortisationExpense"});
  if(std::isfinite(ocf.value)) out["operatingCashflow"] = ocf.value;
  // a difference or a sum only of the same period
  if(std::isfinite(ocf.value) && std::isfinite(capex.value) && ocf.end == capex.end) out["freeCashflow"] = ocf.value - capex.value;
  if(std::isfinite(opinc.value) && std::isfinite(da.value) && opinc.end == da.end) out["ebitda"] = opinc.value + da.value;
  // total debt: long term debt (or its noncurrent + current parts) and short term borrowings of the newest period
  Ttm lt = latest_instant(f, {"LongTermDebt"}), nc = latest_instant(f, {"LongTermDebtNoncurrent"});
  std::string end = nc.end > lt.end ? nc.end : lt.end;
  if(!end.empty()) {
    double debt = lt.end == end ? lt.value : nc.value + [&] { double c = instant_at(f, {"LongTermDebtCurrent", "DebtCurrent"}, end); return std::isfinite(c) ? c : 0.0; }();
    double st = instant_at(f, {"ShortTermBorrowings"}, end);
    out["totalDebt"] = debt + (std::isfinite(st) ? st : 0.0);
  }
  return out;
}

json answer(const json &req) {
  std::string op = req.value("op", ""), symbol = req.value("symbol", "");
  bool free_op = op == "balance" || op == "income";       // free: SEC EDGAR only (no IEX history: its volumes differ)
  if(feed_mode == "free" && !free_op) throw Unavailable("op " + op + " is not served on the free data feeds");
  if(op == "history") return op_history(symbol, req.value("period", "1y"), req.value("interval", "1d"));
  if(op == "options") return op_options(symbol);
  if(op == "chain") return op_chain(symbol, req.value("expiration", ""));
  if(op == "news") return op_news(symbol);
  if(op == "upgrades") return op_upgrades(symbol);
  if(op == "calendar") return op_calendar(symbol);
  if(op == "info") return op_info(symbol);
  if(op == "profile") return op_profile(symbol);
  if(op == "splits") return op_splits(symbol);
  if(op == "balance") return statement(symbol, false);
  if(op == "income") return statement(symbol, true);
  throw std::invalid_argument("unknown op '" + op + "'");
}

std::string type_name(const std::exception &e) {
  if(dynamic_cast<const DataError *>(&e)) return "DataError";
  if(dynamic_cast<const Unavailable *>(&e)) return "Unavailable";
  if(dynamic_cast<const FetchError *>(&e)) return "FetchError";
  if(dynamic_cast<const json::exception *>(&e)) return "JSONDecodeError";
  if(dynamic_cast<const std::invalid_argument *>(&e)) return "ValueError";
  return "RuntimeError";
}

}  // namespace

int main(int argc, char **argv) {
  std::string feed_arg;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--feed" && i + 1 < argc) feed_arg = argv[++i];
    else if(a == "--help" || a == "-h") {
      std::cout << "osa_ticker_reader [--feed paid|free]: the TAM / FAM per-ticker reads (Alpaca, Finviz Elite, SEC EDGAR), JSON lines on stdin/stdout\n"
                   "  (the protocol of python/osa_yahoo/ticker_serve.py; cpp/osa_ticker_reader/README.md)\n";
      return 0;
    } else { std::cerr << "usage: osa_ticker_reader [--feed paid|free]\n"; return 64; }
  }
  setenv("TZ", "America/New_York", 1);       // always: the bars' session days and the intraday index are US Eastern
  tzset();
  rec_dir = env("OSA_TICKER_READER_HTTP_RECORD");
  rep_dir = env("OSA_TICKER_READER_HTTP_REPLAY");
  if(!rep_dir.empty()) {                     // a replay sends nothing: alpaca_bars.h only needs the key names set
    if(env("APCA_API_KEY_ID").empty()) setenv("APCA_API_KEY_ID", "replay", 1);
    if(env("APCA_API_SECRET_KEY").empty()) setenv("APCA_API_SECRET_KEY", "replay", 1);
  }
  osafetch::http_get_pre() = [](const std::string &u) { return pre_hook(u); };
  osafetch::http_get_post() = [](const std::string &u, const std::string &b) { post_hook(u, b); };
  std::string line;
  if(!std::getline(std::cin, line)) return 0;
  json first;
  try { first = line.empty() ? json::object() : json::parse(line); } catch(...) { first = json::object(); }
  retries = first.value("retries", 3);
  retry_wait = first.value("wait", 2.0);
  throttle.delay = std::max(0.0, first.value("request_delay", 2.0));
  feed_mode = !feed_arg.empty() ? feed_arg : first.contains("feed") && first["feed"].is_string() ? first["feed"].get<std::string>() : osafeeds::mode();
  if(feed_mode != "free") feed_mode = "paid";
  std::cout << json{{"ready", true}}.dump() << std::endl;
  while(std::getline(std::cin, line)) {
    if(osafetch::trim(line).empty()) continue;
    json req, out;
    try { req = json::parse(line); } catch(const std::exception &e) { out = json{{"error", e.what()}, {"type", "JSONDecodeError"}}; }
    if(req.is_object() && req.value("quit", false)) break;
    if(out.is_null()) {
      try { out = answer(req); }
      catch(const std::exception &e) {
        std::vector<std::string> sec = {akey(), asec(), osafetch::secret("FINVIZ_AUTH_TOKEN"), osafetch::secret("OSA_SEC_USER_AGENT"), sec_contact()};
        out = json{{"error", osafetch::redact(e.what(), sec)}, {"type", type_name(e)}};
      }
    }
    out["throttle"] = json{{"requests", throttle.requests}, {"slept", throttle.slept}};
    std::cout << out.dump(-1, ' ', false, json::error_handler_t::replace) << std::endl;
  }
  return 0;
}
