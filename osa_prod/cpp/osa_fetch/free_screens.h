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
// free_screens.h: the SIP run's candidate sources without Finviz Elite
// (osa_public universe.py: nasdaq_universe, yahoo_universe,
// seed_universe, SOURCE_CHAINS, build_universe), for the free data feeds
// (data_feeds.h) or a run with no Elite token:
//
//   nasdaq  the free Nasdaq stock screener API (price, change, volume,
//           market cap, sector, industry; no gap / ATR / RSI, which the
//           per-stock analysis works out from the bars)
//   yahoo   the Yahoo predefined screens (settings yahoo_screens,
//           yahoo_count) through the yfinance child (python/osa_yahoo
//           yahoo_child screen: Yahoo refuses plain HTTP clients)
//   seed    a fixed watch list (settings seed_file, else
//           screeners/sip/watchlists/sip_seed.txt), every name analyzed
//   none    no screen (the requested tickers, gainers, hot list, picks)
//   auto    Finviz, then Nasdaq, then Yahoo; finviz alone has no fallback
//
// The free data feeds ($OSA_DATA/flags/data_feeds free, data_feeds.h): no
// Finviz Elite request in the screens (the token is not used: no movers,
// gainers or table exports), auto = Nasdaq, then Yahoo, and finviz reads
// only the saved table files.
//
// Without the Elite token the finviz step reads only the table files of
// the last finviz_max_age hours (no download); the free finvizfinance
// scrape of the development version (behind a bot wall, usually empty)
// is not in production.
//
// Tests: OSA_FETCH_HTTP_REPLAY=DIR answers every request from DIR (the
// URL without the Finviz token is the key) and the Yahoo screens from
// DIR/yahoo_screen_<name>.json; OSA_FETCH_HTTP_RECORD=DIR records them.
// ----------------------------------------------------------- //
#ifndef OSA_FETCH_FREE_SCREENS_H
#define OSA_FETCH_FREE_SCREENS_H

#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>

#include <chrono>
#include <cstring>

#include "data_feeds.h"
#include "screens.h"

extern char **environ;

namespace osafetch {

// ---- the HTTP fixtures (tests)
inline std::string fixture_key_url(const std::string &url) { return std::regex_replace(url, std::regex("([?&])auth=[^&]*"), "$1auth=X"); }
inline std::string fnv_hex(const std::string &s) {
  uint64_t h = 1469598103934665603ULL;
  for(unsigned char c : s) { h ^= c; h *= 1099511628211ULL; }
  char b[20]; snprintf(b, sizeof b, "%016llx", (unsigned long long)h); return b;
}
inline std::string env_str(const char *n) { const char *v = std::getenv(n); return v ? v : ""; }
inline std::string slurp(const std::string &path, bool &ok) {
  std::ifstream in(path, std::ios::binary);
  ok = (bool)in;
  if(!in) return "";
  return std::string((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
}
// installs the replay / record hooks of http_get when the environment asks for them
inline void install_http_fixtures() {
  std::string rep = env_str("OSA_FETCH_HTTP_REPLAY"), rec = env_str("OSA_FETCH_HTTP_RECORD");
  if(!rep.empty())
    http_get_pre() = [rep](const std::string &url) -> std::optional<std::string> {
      std::string k = fixture_key_url(url);
      bool ok;
      std::string body = slurp(rep + "/" + fnv_hex(k) + ".body", ok);
      if(!ok) throw FetchError("no fixture for " + k);
      return body;
    };
  if(!rec.empty())
    http_get_post() = [rec](const std::string &url, const std::string &body) {
      std::error_code ec; std::filesystem::create_directories(rec, ec);
      std::string k = fixture_key_url(url), h = fnv_hex(k);
      atomic_write_file(rec + "/" + h + ".body", body);
      std::ofstream(rec + "/index.txt", std::ios::app) << h << " " << k << "\n";
    };
}

// universe.TICKER_PATTERN
inline bool ticker_ok(const std::string &t) {
  static const std::regex re("^[A-Z0-9][A-Z0-9.\\-=^]{0,19}$");
  return std::regex_match(t, re);
}
inline std::string upper_strip(std::string t) {
  t = trim(t);
  for(auto &c : t) c = (char)std::toupper((unsigned char)c);
  return t;
}
inline ojson nan_null(double v) { return std::isnan(v) ? ojson(nullptr) : ojson(v); }
// parse_number of a JSON value: a number as it is, a string as Finviz text, anything else NaN
inline double jparse(const ojson &q, const char *k) {
  auto it = q.find(k);
  if(it == q.end() || it->is_null()) return NaNv();
  if(it->is_boolean()) return NaNv();
  if(it->is_number()) return it->get<double>();
  if(it->is_string()) return parse_number(it->get<std::string>());
  return NaNv();
}
inline std::string jtext(const ojson &q, const char *k) {
  auto it = q.find(k);
  return it != q.end() && it->is_string() ? it->get<std::string>() : "";
}

// ---- Nasdaq: universe.nasdaq_download + nasdaq_universe
static const char *NASDAQ_SCREENER_URL = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=0&offset=0&download=true";

inline DFrame nasdaq_universe(std::vector<std::string> &log) {
  std::string body;
  try {
    body = http_get(NASDAQ_SCREENER_URL,
                    {"User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125 Safari/537.36",
                     "Accept: application/json, text/plain, */*", "Accept-Language: en-US,en;q=0.9",
                     "Origin: https://www.nasdaq.com", "Referer: https://www.nasdaq.com/"}, 60.0);
  } catch(const std::exception &e) { throw FetchError(std::string("Nasdaq screener could not be read: FetchError: ") + e.what()); }
  ojson doc = ojson::parse(body, nullptr, false);
  if(doc.is_discarded()) throw FetchError("Nasdaq screener could not be read: JSONDecodeError: not JSON");
  ojson rows = ojson::array();
  if(doc.is_object() && doc.contains("data") && doc["data"].is_object()) {
    const ojson &t = doc["data"];
    if(t.contains("rows") && t["rows"].is_array() && !t["rows"].empty()) rows = t["rows"];
    else if(t.contains("table") && t["table"].is_object() && t["table"].contains("rows") && t["table"]["rows"].is_array()) rows = t["table"]["rows"];
  }
  DFrame d;
  d.cols = {"Ticker", "Company", "Price", "Change", "Volume", "Market_Cap", "Sector", "Industry", "Source"};
  std::set<std::string> have;
  for(auto &q : rows) {
    if(!q.is_object()) continue;
    std::string sym = upper_strip(jtext(q, "symbol"));
    if(!ticker_ok(sym) || !have.insert(sym).second) continue;
    ojson r = ojson::object();
    r["Ticker"] = sym; r["Company"] = trim(jtext(q, "name"));
    r["Price"] = nan_null(jparse(q, "lastsale")); r["Change"] = nan_null(jparse(q, "pctchange"));
    r["Volume"] = nan_null(jparse(q, "volume")); r["Market_Cap"] = nan_null(jparse(q, "marketCap"));
    r["Sector"] = trim(jtext(q, "sector")); r["Industry"] = trim(jtext(q, "industry"));
    r["Source"] = "Nasdaq";
    d.rows.push_back(r);
  }
  if(d.rows.empty()) throw FetchError("Nasdaq screener returned no stocks");
  return d;
}

// ---- Yahoo: universe.yahoo_screen (the yfinance child) + yahoo_universe
inline std::string repo_dir() {
  std::string o = env_str("OSA_REPO");
  if(!o.empty()) return o;
  char buf[4096];
  ssize_t n = ::readlink("/proc/self/exe", buf, sizeof buf - 1);
  if(n <= 0) return "";
  buf[n] = 0;
  std::string p = buf;
  for(int i = 0; i < 3; i++) p = p.substr(0, p.rfind('/'));        // <repo>/cpp/bin/osa_fetch
  return p;
}
// python -m osa_yahoo.yahoo_child screen NAME COUNT: its JSON answer (a time limit, no shell, no keys on the argv)
inline ojson yahoo_child_screen(const std::string &name, long count, double limit = 60) {
  std::string rep = env_str("OSA_FETCH_HTTP_REPLAY");
  if(!rep.empty()) {
    bool ok;
    std::string body = slurp(rep + "/yahoo_screen_" + name + ".json", ok);
    if(!ok) throw FetchError("no fixture for the Yahoo " + name + " screen");
    return ojson::parse(body);
  }
  std::string repo = repo_dir(), py = env_str("OSA_PYTHON");
  if(!std::filesystem::exists(repo + "/python/osa_yahoo/yahoo_child.py")) throw FetchError("python/osa_yahoo/yahoo_child.py is missing in " + repo);
  std::vector<std::string> argv = {py.empty() ? "python3" : py, "-m", "osa_yahoo.yahoo_child", "screen", name, std::to_string(count)};
  std::vector<std::string> envs;
  for(char **e = environ; *e; e++) if(std::strncmp(*e, "PYTHONPATH=", 11) != 0) envs.push_back(*e);
  envs.push_back("PYTHONPATH=" + repo + "/python");
  std::vector<char *> a, ev;
  for(auto &s : argv) a.push_back((char *)s.c_str());
  a.push_back(nullptr);
  for(auto &s : envs) ev.push_back((char *)s.c_str());
  ev.push_back(nullptr);
  int out[2];
  if(pipe2(out, O_CLOEXEC) != 0) throw FetchError("pipe failed");
  posix_spawn_file_actions_t fa;
  posix_spawn_file_actions_init(&fa);
  posix_spawn_file_actions_adddup2(&fa, out[1], 1);
  posix_spawn_file_actions_addopen(&fa, 0, "/dev/null", O_RDONLY, 0);
  posix_spawn_file_actions_addopen(&fa, 2, "/dev/null", O_WRONLY, 0);
  pid_t pid = 0;
  int rc = posix_spawnp(&pid, a[0], &fa, nullptr, a.data(), ev.data());
  posix_spawn_file_actions_destroy(&fa);
  close(out[1]);
  if(rc != 0) { close(out[0]); throw FetchError("cannot start " + argv[0]); }
  std::string answer;
  auto t0 = std::chrono::steady_clock::now();
  char buf[65536];
  bool killed = false;
  for(;;) {
    struct pollfd pf = {out[0], POLLIN, 0};
    if(::poll(&pf, 1, 200) > 0) {
      ssize_t k = read(out[0], buf, sizeof buf);
      if(k <= 0) break;
      answer.append(buf, (size_t)k);
    }
    if(std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count() > limit) { ::kill(pid, SIGKILL); killed = true; break; }
  }
  close(out[0]);
  int st = 0;
  waitpid(pid, &st, 0);
  if(killed) throw FetchError("TimeoutError: the yahoo child did not answer within " + std::to_string((int)limit) + "s");
  ojson doc = ojson::parse(answer, nullptr, false);
  if(doc.is_discarded()) throw FetchError("RuntimeError: the yahoo child answered no JSON");
  if(doc.is_object() && doc.contains("error")) throw FetchError(doc["error"].is_string() ? doc["error"].get<std::string>() : doc["error"].dump());
  std::string rec = env_str("OSA_FETCH_HTTP_RECORD");
  if(!rec.empty()) { std::error_code ec; std::filesystem::create_directories(rec, ec); atomic_write_file(rec + "/yahoo_screen_" + name + ".json", doc.dump() + "\n"); }
  return doc;
}

inline DFrame yahoo_universe(const ScreenSettings &S, std::vector<std::string> &log) {
  std::vector<std::string> names;
  if(S.st.contains("yahoo_screens") && S.st["yahoo_screens"].is_array())
    for(auto &x : S.st["yahoo_screens"]) if(x.is_string()) names.push_back(x.get<std::string>());
  long count = (long)S.num("yahoo_count", 100);
  static const std::regex name_re("^[A-Za-z0-9_]{1,60}$");
  DFrame d;
  d.cols = {"Ticker", "Company", "Price", "Change", "Volume", "Avg_Volume", "Rel_Volume", "Gap", "Market_Cap", "Industry", "Source"};
  std::set<std::string> have;
  for(auto &name : names) {
    ojson quotes;
    try {
      if(!std::regex_match(name, name_re)) throw FetchError("not a screen name");
      ojson doc = yahoo_child_screen(name, count);
      quotes = doc.is_object() && doc.contains("quotes") && doc["quotes"].is_array() ? doc["quotes"] : ojson::array();
    } catch(const std::exception &e) { log.push_back("Yahoo " + name + " list failed: " + e.what()); continue; }
    log.push_back("Yahoo " + name + " list: " + std::to_string(quotes.size()) + " stocks");
    for(auto &q : quotes) {
      if(!q.is_object()) continue;
      std::string sym = jtext(q, "symbol");
      if(sym.empty() && q.contains("symbol") && !q["symbol"].is_null()) sym = q["symbol"].dump();
      for(auto &c : sym) c = (char)std::toupper((unsigned char)c);
      if(!ticker_ok(sym) || have.count(sym)) continue;
      have.insert(sym);
      double change = jparse(q, "regularMarketChangePercent"), volume = jparse(q, "regularMarketVolume"),
             avg = jparse(q, "averageDailyVolume3Month"), price = jparse(q, "regularMarketPrice"),
             open = jparse(q, "regularMarketOpen"), prev = jparse(q, "regularMarketPreviousClose");
      ojson r = ojson::object();
      r["Ticker"] = sym;
      std::string co = jtext(q, "longName");
      if(co.empty()) co = jtext(q, "shortName");
      r["Company"] = co;
      r["Price"] = nan_null(price);
      r["Change"] = nan_null(change == change ? change / 100 : NaNv());
      r["Volume"] = nan_null(volume); r["Avg_Volume"] = nan_null(avg);
      bool avg_true = avg != 0;                                     // a NaN average is truthy in Python
      r["Rel_Volume"] = nan_null(avg_true ? volume / avg : NaNv());
      bool prev_true = prev != 0;
      r["Gap"] = nan_null(prev_true && open == open ? open / prev - 1 : NaNv());
      r["Market_Cap"] = nan_null(jparse(q, "marketCap"));
      r["Industry"] = jtext(q, "quoteType") == "ETF" ? "Exchange Traded Fund" : "";
      r["Source"] = "Yahoo " + name;
      d.rows.push_back(r);
    }
  }
  if(d.rows.empty()) throw FetchError("no Yahoo list could be read");
  return d;
}

// ---- Seed: universe.read_seed_tickers + seed_universe
inline DFrame seed_universe(const ScreenSettings &S, const std::string &watchlists, std::vector<std::string> &log) {
  std::string file = S.text("seed_file", "");
  std::string path = !file.empty() ? file : watchlists + "/sip_seed.txt";
  if(!std::filesystem::is_regular_file(path)) throw FetchError("seed watch list not found: " + path);
  bool ok;
  std::string text = slurp(path, ok);
  std::vector<std::string> tickers;
  std::set<std::string> have;
  std::stringstream ss(text);
  for(std::string line; std::getline(ss, line);) {
    if(!line.empty() && line.back() == '\r') line.pop_back();
    line = line.substr(0, line.find('#'));
    for(auto &c : line) if(c == ',') c = ' ';
    std::stringstream ws(line);
    for(std::string w; ws >> w;) {
      std::string t = upper_strip(w);
      if(ticker_ok(t) && have.insert(t).second) tickers.push_back(t);
    }
  }
  if(tickers.empty()) throw FetchError("seed watch list has no tickers: " + path);
  log.push_back("Seed watch list " + std::filesystem::path(path).filename().string() + ": " + std::to_string(tickers.size()) + " tickers");
  DFrame d;
  d.cols = {"Ticker", "Source"};
  for(auto &t : tickers) d.rows.push_back(ojson{{"Ticker", t}, {"Source", "Seed"}});
  return d;
}

// universe.SOURCE_CHAINS; with the free data feeds (data_feeds.h) auto leaves Finviz out: Nasdaq, then Yahoo
inline std::vector<std::string> source_chain(const std::string &source, bool free_feeds = false) {
  if(source == "finviz" || source == "nasdaq" || source == "yahoo" || source == "seed") return {source};
  if(free_feeds) return {"nasdaq", "yahoo"};
  return {"finviz", "nasdaq", "yahoo"};                              // auto (and anything else, as Python's .get)
}

}  // namespace osafetch

#endif
