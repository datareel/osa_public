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

// osa_market_feed: the core engine's bar feeder in C++ (osa_public python/osa_sip/osa_sip/market_feed.py; the Python
// stays the development version and the reference). automate/osa_core_engine.sh starts it as the engine's "feed".
//
//   osa_market_feed [--data-dir DIR] [--every S] [--inputs-every S] [--symbols A,B] [--once] [--index-symbols A,B|off]
//                   [--log-level LEVEL]
//
// Every poll (default 60 s):
//   symbols   the last SIP run's analyzed tickers (screeners/sip/reports/sip_candidates.csv), its movers
//             (sip_movers_{pre,regular,post}.csv), $OSA_DATA/market/inputs/extra_symbols.txt and --symbols, then the
//             index funds (OSA_MARKET_INDEX_SYMBOLS=A,B | off, --index-symbols; default SPY QQQ SOXX), bars only;
//   bars      once a day per symbol the daily history (1y), then each poll the last 5 days, Alpaca SIP first with Yahoo
//             (python/osa_yahoo) as the backup; a bar is written only when it changed, as a JSON line in
//             $OSA_DATA/market/feed/<day>/bars.jsonl ({"k": "d", ...}), which cpp/bin/osa_market --follow upserts;
//   minutes   the 5 minute bars with extended hours (5 days on the first poll of a day, then today's): "k": "m" lines
//             (ts = bar start, UTC seconds; final once the bar's interval ended);
//   inputs    every --inputs-every seconds (default 900) and at once when a SIP run saved a newer Finviz profile table:
//             each symbol's profile fields (the saved table; the SIP run's same-day info cache; Yahoo's info for the
//             rest) and news fields (the news database; for a symbol the news manager does not cover, the SIP run's
//             news_stack cache), written whole to $OSA_DATA/market/inputs/inputs.json.
//
// Difference from the Python feeder: the Yahoo bar backup asks per symbol (yfinance's bulk download in Python). An
// uncovered symbol's news is fetched directly as the SIP run does (osa_sip_driver/driver_news.h) and cached 15 min. SIGTERM / SIGINT stop it
// between steps.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include <signal.h>
#include <sys/stat.h>

#include <atomic>
#include <iostream>
#include <thread>

#include "alpaca_bars.h"
#include "sip_inputs.h"
#include "sip_run_csv.h"
#include "driver_records.h"
#include "driver_news.h"
#include "pyjson.h"
#include "yahoo_child.h"

std::string sipinputs::py_float_repr(double x) { return siprun::py_repr(x); }

namespace {

namespace fs = std::filesystem;
using ojson = nlohmann::ordered_json;

std::atomic<bool> g_stop{false};
std::string g_level = "INFO";

std::string env(const char *k) { const char *v = std::getenv(k); return v ? v : ""; }
std::string upper(std::string s) { for(auto &c : s) c = (char)std::toupper((unsigned char)c); return s; }
std::string strip(const std::string &s) { return osafetch::pystrip(s); }

void logline(const std::string &lv, const std::string &m) {
  static const std::map<std::string, int> RANK = {{"DEBUG", 10}, {"INFO", 20}, {"WARNING", 30}, {"ERROR", 40}};
  auto r = RANK.find(g_level);
  if(RANK.at(lv) < (r == RANK.end() ? 20 : r->second)) return;
  struct timeval tv; gettimeofday(&tv, nullptr);
  struct tm l; time_t t = tv.tv_sec; localtime_r(&t, &l);
  char b[64]; strftime(b, sizeof b, "%Y-%m-%d %H:%M:%S", &l);
  std::cout << b << "," << std::string(3 - std::min<size_t>(3, std::to_string(tv.tv_usec / 1000).size()), '0') << tv.tv_usec / 1000
            << " " << lv << " osa_market_feed: " << m << "\n" << std::flush;
}

struct Stop {};

// one bar of a frame: t = bar start (UTC s), day = its US Eastern day
struct FBar { int64_t t, day; double o, h, l, c, v; };
using Frames = std::map<std::string, std::vector<FBar>>;

int64_t today() { return osafetch::et_day_of((int64_t)time(nullptr)); }
std::string iso_day(int64_t d) { int y, m, dd; osafetch::ymd_of(d, y, m, dd); char b[16]; snprintf(b, sizeof b, "%04d-%02d-%02d", y, m, dd); return b; }

// provider.history_many: Alpaca SIP (by period, or from first_day), Yahoo for the symbols Alpaca did not answer
Frames history_many(const std::vector<std::string> &symbols, const std::string &period, const std::string &interval, bool prepost,
                    int64_t first_day = -1) {
  Frames out;
  std::vector<std::string> rest;
  std::string md = env("OSA_MARKET_DATA");
  for(auto &c : md) c = (char)std::tolower((unsigned char)c);
  if(md != "yahoo") {
    osafetch::BarsAnswer a = osafetch::history_many(symbols, period, interval, prepost, (int64_t)time(nullptr), "sip", 30, first_day);
    for(auto &kv : a.bars) {
      auto &v = out[kv.first];
      for(auto &b : kv.second) v.push_back({b.t, b.day, b.o, b.h, b.l, b.c, (double)b.v});
    }
    for(auto &s : symbols) if(!out.count(s)) rest.push_back(s);
    if(!rest.empty())
      logline("INFO", std::to_string(rest.size()) + " of " + std::to_string(symbols.size()) + " symbols' " + period + " " + interval +
                      " bars from Yahoo: " + (a.error.empty() ? "alpaca: no bars" : "alpaca: " + a.error));
  } else rest = symbols;
  // the Yahoo backup: a start day asks the period that covers it
  std::string yperiod = period;
  if(first_day >= 0) {
    int64_t days = today() - first_day + 1;
    yperiod = days <= 1 ? "1d" : days <= 5 ? "5d" : days <= 30 ? "1mo" : "3mo";
  }
  for(auto &s : rest) {
    if(g_stop) throw Stop();
    try {
      auto jdoc = otr::yahoo_child::run({"bars", s, yperiod, interval}, 30);
      ojson doc = ojson::parse(jdoc.dump());
      if(!doc.contains("bars") || !doc["bars"].is_array()) continue;
      std::vector<FBar> v;
      for(auto &r : doc["bars"]) {
        if(!r.is_array() || r.size() < 6) continue;
        auto num = [](const ojson &x) { return x.is_number() ? x.get<double>() : std::nan(""); };
        int64_t t = (int64_t)num(r[0]);
        if(interval != "1d") {
          time_t x = (time_t)t; struct tm l; localtime_r(&x, &l);
          int mins = l.tm_hour * 60 + l.tm_min;
          if(!prepost && (mins < 570 || mins >= 960)) continue;
        }
        if(first_day >= 0 && osafetch::et_day_of(t) < first_day) continue;
        v.push_back({t, osafetch::et_day_of(t), num(r[1]), num(r[2]), num(r[3]), num(r[4]), num(r[5])});
      }
      if(!v.empty()) out[s] = v;
    } catch(const std::exception &e) {
      logline("DEBUG", s + " Yahoo bars: " + e.what());
    }
  }
  return out;
}

class Feeder {
public:
  fs::path data, root, inputs_dir, state_path;
  std::vector<std::string> extra, index;
  std::set<std::string> index_only;
  int recent_days = 5;
  ojson state;
  std::map<std::pair<std::string, std::string>, std::array<double, 6>> written;
  std::map<std::pair<std::string, int64_t>, std::array<double, 6>> written_m;
  int64_t minutes_day = -1;
  std::string profile_file;                 // the profile table the inputs read
  bool profile_loaded = false;
  std::map<std::string, ojson> profile;

  Feeder(const fs::path &d, const std::vector<std::string> &ex, const std::vector<std::string> &ix) : data(d), extra(ex), index(ix) {
    root = data / "market";
    inputs_dir = root / "inputs";
    state_path = root / "feed" / "state.json";
    ojson s;
    if(osafetch::read_ojson(state_path.string(), s) && s.is_object()) state = s;
    else state = ojson{{"backfilled", ojson::object()}};
    if(!state.contains("backfilled") || !state["backfilled"].is_object()) state["backfilled"] = ojson::object();
  }

  void check() const { if(g_stop) throw Stop(); }

  void save_state() {
    fs::create_directories(state_path.parent_path());
    // json.dumps(state, indent=1, sort_keys=True)
    std::function<ojson(const ojson &)> sorted = [&](const ojson &j) -> ojson {
      if(j.is_object()) {
        std::map<std::string, ojson> m;
        for(auto it = j.begin(); it != j.end(); ++it) m[it.key()] = sorted(it.value());
        ojson o = ojson::object();
        for(auto &kv : m) o[kv.first] = kv.second;
        return o;
      }
      return j;
    };
    fs::path tmp = state_path; tmp.replace_extension(".tmp");
    { std::ofstream f(tmp); f << sipinputs::py_dumps(sorted(state), 1) << "\n"; }
    fs::rename(tmp, state_path);
  }

  // the Ticker column of a CSV: str(t).strip().upper() for every row (a blank cell reads NaN: 'NAN')
  static std::vector<std::string> tickers_of(const fs::path &p, bool &ok) {
    std::vector<std::string> out;
    bool good;
    std::string text = sipinputs::slurp(p.string(), good);
    ok = false;
    if(!good) return out;
    if(text.size() >= 3 && (unsigned char)text[0] == 0xef && (unsigned char)text[1] == 0xbb && (unsigned char)text[2] == 0xbf) text.erase(0, 3);
    auto rows = osafetch::csv_rows(text);
    if(rows.empty()) return out;
    long col = -1;
    for(size_t i = 0; i < rows[0].size(); i++) if(rows[0][i] == "Ticker") col = (long)i;
    if(col < 0) return out;
    ok = true;
    for(size_t r = 1; r < rows.size(); r++) {
      std::string v = (size_t)col < rows[r].size() ? rows[r][(size_t)col] : "";
      v = upper(strip(v.empty() ? std::string("nan") : v));
      if(!v.empty()) out.push_back(v);
    }
    return out;
  }

  std::vector<std::string> symbols() {
    std::vector<std::string> out;
    fs::path reports = data / "screeners" / "sip" / "reports";
    bool ok;
    auto c = tickers_of(reports / "sip_candidates.csv", ok);
    if(!ok) logline("WARNING", "no SIP candidates file " + (reports / "sip_candidates.csv").string() + " yet");
    out.insert(out.end(), c.begin(), c.end());
    for(const char *ph : {"pre", "regular", "post"}) {
      auto m = tickers_of(reports / ("sip_movers_" + std::string(ph) + ".csv"), ok);
      out.insert(out.end(), m.begin(), m.end());
    }
    {
      bool good;
      std::string text = sipinputs::slurp((inputs_dir / "extra_symbols.txt").string(), good);
      if(good) {
        std::istringstream ss(text);
        std::string w;
        while(ss >> w) if(w[0] != '#') out.push_back(upper(w));
      }
    }
    out.insert(out.end(), extra.begin(), extra.end());
    std::vector<std::string> uniq;
    std::set<std::string> seen;
    for(auto &s : out) if(seen.insert(s).second) uniq.push_back(s);
    index_only.clear();
    for(auto &s : index) if(!seen.count(s)) index_only.insert(s);
    for(auto &s : index) if(index_only.count(s)) uniq.push_back(s);
    return uniq;
  }

  fs::path feed_file() {
    fs::path d = root / "feed" / iso_day(today());
    fs::create_directories(d);
    return d / "bars.jsonl";
  }

  void append(const std::vector<std::string> &lines) {
    if(lines.empty()) return;
    std::string text;
    for(auto &l : lines) text += l + "\n";
    std::ofstream f(feed_file(), std::ios::app | std::ios::binary);
    f << text;                                       // whole lines, one write: the reader never sees half a bar
  }

  int write_bars(const Frames &frames) {
    int64_t td = today();
    std::vector<std::string> lines;
    for(auto &kv : frames) {
      for(auto &b : kv.second) {
        if(std::isnan(b.o) || std::isnan(b.h) || std::isnan(b.l) || std::isnan(b.c)) continue;
        double v = std::isnan(b.v) ? 0.0 : b.v;
        bool final = b.day < td;
        std::array<double, 6> vals = {b.o, b.h, b.l, b.c, v, final ? 1.0 : 0.0};
        auto key = std::make_pair(kv.first, iso_day(b.day));
        auto it = written.find(key);
        if(it != written.end() && it->second == vals) continue;
        written[key] = vals;
        ojson x = ojson::object();
        x["k"] = "d"; x["s"] = kv.first; x["d"] = iso_day(b.day); x["o"] = b.o; x["h"] = b.h; x["l"] = b.l; x["c"] = b.c; x["v"] = v;
        x["f"] = final ? 1 : 0;
        lines.push_back(sipinputs::py_dumps(x));
      }
    }
    append(lines);
    return (int)lines.size();
  }

  int backfill(const std::vector<std::string> &syms) {
    std::string day = iso_day(today());
    std::vector<std::string> todo;
    for(auto &s : syms) {
      const ojson &b = state["backfilled"];
      if(!(b.contains(s) && b[s].is_string() && b[s].get<std::string>() == day)) todo.push_back(s);
    }
    int n = 0;
    for(size_t i = 0; i < todo.size(); i += 200) {
      check();
      std::vector<std::string> chunk(todo.begin() + (long)i, todo.begin() + (long)std::min(todo.size(), i + 200));
      Frames f = history_many(chunk, "1y", "1d", false);
      n += write_bars(f);
      for(auto &s : chunk) if(f.count(s)) state["backfilled"][s] = day;
      save_state();
    }
    if(!todo.empty()) {
      int done = 0;
      for(auto &s : todo) if(state["backfilled"].contains(s) && state["backfilled"][s] == ojson(day)) done++;
      logline("INFO", "backfilled " + std::to_string(done) + " of " + std::to_string(todo.size()) + " symbols (" + std::to_string(n) + " bars)");
    }
    return n;
  }

  int recent(const std::vector<std::string> &syms) {
    int64_t first = today() - recent_days;
    int n = 0;
    for(size_t i = 0; i < syms.size(); i += 200) {
      check();
      std::vector<std::string> chunk(syms.begin() + (long)i, syms.begin() + (long)std::min(syms.size(), i + 200));
      n += write_bars(history_many(chunk, "", "1d", false, first));
    }
    return n;
  }

  int write_minutes(const Frames &frames, int step) {
    double now = (double)time(nullptr);
    std::vector<std::string> lines;
    for(auto &kv : frames) {
      for(auto &b : kv.second) {
        if(std::isnan(b.o) || std::isnan(b.h) || std::isnan(b.l) || std::isnan(b.c)) continue;
        double v = std::isnan(b.v) ? 0.0 : b.v;
        bool final = (double)(b.t + step) <= now;
        std::array<double, 6> vals = {b.o, b.h, b.l, b.c, v, final ? 1.0 : 0.0};
        auto key = std::make_pair(kv.first, b.t);
        auto it = written_m.find(key);
        if(it != written_m.end() && it->second == vals) continue;
        written_m[key] = vals;
        ojson x = ojson::object();
        x["k"] = "m"; x["s"] = kv.first; x["ts"] = b.t; x["o"] = b.o; x["h"] = b.h; x["l"] = b.l; x["c"] = b.c; x["v"] = v;
        x["f"] = final ? 1 : 0;
        lines.push_back(sipinputs::py_dumps(x));
      }
    }
    append(lines);
    return (int)lines.size();
  }

  int minutes(const std::vector<std::string> &syms) {
    const std::string interval = "5m";
    const int step = 300;
    int64_t td = today();
    bool whole = minutes_day != td;
    if(whole) {
      double cut = (double)time(nullptr) - 10 * 86400;
      for(auto it = written_m.begin(); it != written_m.end();) { if((double)it->first.second < cut) it = written_m.erase(it); else ++it; }
    }
    int n = 0;
    for(size_t i = 0; i < syms.size(); i += 200) {
      check();
      std::vector<std::string> chunk(syms.begin() + (long)i, syms.begin() + (long)std::min(syms.size(), i + 200));
      Frames f = whole ? history_many(chunk, "5d", interval, true) : history_many(chunk, "", interval, true, td);
      n += write_minutes(f, step);
    }
    if(whole) minutes_day = td;
    return n;
  }

  // ---- inputs
  std::string newest_profile() const {
    return sipinputs::latest_finviz_file((data / "var" / "stock_market_data").string(), "profile", 4.0, (double)time(nullptr));
  }
  // profile_refreshed: the tables (re)loaded from a newer file; the first call loads them
  bool finviz_mode = false;
  bool profile_refreshed() {
    finviz_mode = profile_mode() == "finviz";
    if(!finviz_mode) return false;             // the Yahoo profile: no tables to watch
    std::string newest = newest_profile();
    if(profile_loaded && (newest.empty() || newest == profile_file)) return false;
    profile.clear();
    if(!newest.empty()) {
      sipinputs::ProfileTable p = sipinputs::load_profile(newest);
      profile = p.info;
      logline(p.info.size() >= 1000 ? "INFO" : "ERROR", "Finviz profile: " + std::to_string(p.info.size()) + " tickers");
    } else logline("WARNING", "Finviz profile: no fresh profile table and no download here: the feeder reads the saved tables only");
    bool first = !profile_loaded;
    profile_loaded = true;
    profile_file = newest;
    if(!first) logline("INFO", "newer Finviz profile table: inputs refreshed now");
    return true;
  }

  // profile_source.mode: OSA_SIP_PROFILE, else <data>/var/osa_sip_run_cpp/profile.<core>, else yahoo
  std::string profile_mode() const {
    auto norm = [](std::string m) { m = strip(m); for(auto &c : m) c = (char)std::tolower((unsigned char)c); return m; };
    std::string m = norm(env("OSA_SIP_PROFILE"));
    if(m.empty()) {
      std::string core = env("OSA_CORE");
      bool ok;
      m = norm(sipinputs::slurp((data / "var" / "osa_sip_run_cpp" / ("profile." + (core.empty() ? std::string("public") : core))).string(), ok));
    }
    return m == "finviz" ? "finviz" : "yahoo";
  }

  // ticker.info: the table row (profile mode finviz), else the SIP run's same-day info cache, else Yahoo's
  ojson info_of(const std::string &sym) {
    auto it = profile.find(upper(sym));
    if(finviz_mode && it != profile.end() && !it->second.empty()) return it->second;
    fs::path pk = data / "var" / "osa_sip" / "cache" / "info" / (sipinputs::cache_safe(sym) + ".pkl");
    bool ok;
    std::string raw = sipinputs::slurp(pk.string(), ok);
    if(ok) {
      ojson rec; std::string err;
      if(sipinputs::read_pickle(raw, rec, err) && rec.is_object() && rec.contains("fetched") && rec["fetched"].is_number() && rec.contains("value")) {
        double f = rec["fetched"].get<double>(), now = (double)time(nullptr);
        if(f <= now && osafetch::et_day_of((int64_t)f) == osafetch::et_day_of((int64_t)now) && rec["value"].is_object()) return rec["value"];
      }
    }
    try {
      auto jdoc = otr::yahoo_child::run({"engine_info", sym}, 30);
      ojson doc = ojson::parse(jdoc.dump());
      if(doc.is_object()) {
        if(doc.contains("info") && doc["info"].is_object()) return doc["info"];
        return doc;
      }
    } catch(const std::exception &e) {
      logline("DEBUG", sym + " profile unavailable: " + e.what());
    }
    return ojson::object();
  }

  int inputs(const std::vector<std::string> &syms) {
    static const char *INFO_FIELDS[] = {"floatShares", "sharesShort", "shortPercentOfFloat", "shortRatio", "marketCap", "longName",
                                        "shortName", "sector", "industry"};
    ojson out = ojson::object();
    double nowd = (double)time(nullptr);
    struct timespec ts; clock_gettime(CLOCK_REALTIME, &ts);
    int64_t now_ns = (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
    osafetch::NewsCoverage coverage(data.string(), nowd);
    std::string cache = (data / "var" / "osa_sip" / "cache").string();
    // NewsStackProvider: a symbol the news manager does not cover and the cache lacks is fetched directly (the SIP
    // run's driver_news: the news APIs marked sip_direct, a 30 s budget), stored and cached for 15 minutes
    {
      std::vector<std::string> need;
      for(auto &sym : syms) if(!index_only.count(sym) && !coverage.covered(sym) && !sipdriver::news_cache_fresh(cache, sym, nowd)) need.push_back(sym);
      if(!need.empty()) {
        sipdriver::NewsFetchResult nr;
        try {
          auto got = sipdriver::fetch_direct(need, data.string(), nr);
          double fetched = std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
          for(auto &kv : got) sipdriver::news_cache_put(cache, kv.first, kv.second, fetched);
          logline("INFO", "news direct fetch: " + std::to_string(nr.asked) + " symbols, " + std::to_string(nr.items) + " items");
        } catch(const std::exception &e) {
          logline("WARNING", std::string("news direct fetch failed: ") + e.what());
        }
      }
      nowd = (double)time(nullptr);
    }
    for(auto &sym : syms) {
      if(index_only.count(sym)) continue;            // an index fund is in the feed for its bars only
      check();
      ojson info = info_of(sym);
      ojson e = ojson::object();
      for(const char *k : INFO_FIELDS) if(info.contains(k) && !info[k].is_null()) e[k] = info[k];
      std::vector<ojson> items;
      try {
        items = osafetch::news_for(data.string(), sym, nowd);
        if(!coverage.covered(sym)) {
          std::vector<ojson> fetched;
          std::string why;
          if(sipinputs::cached_news(cache, sym, nowd, fetched, why)) sipinputs::with_stored(items, fetched);
        }
        osafetch::SubjectCounts sc;
        items = osafetch::split_subjects(items, sym, sc);
      } catch(const std::exception &err) {
        logline("DEBUG", sym + " news unavailable: " + err.what());
        items.clear();
      }
      ojson nf = osafetch::news_fields(items, now_ns, 3, false);
      for(const char *k : {"news_count", "tagged_news_count", "latest_news", "news_tags"}) e[k] = nf[k];
      out[sym] = e;
    }
    fs::create_directories(inputs_dir);
    time_t t = time(nullptr); struct tm l; localtime_r(&t, &l);
    char b[32]; strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S", &l);
    ojson body = ojson::object();
    body["updated"] = b;
    body["symbols"] = out;
    fs::path tmp = inputs_dir / ".inputs.json.tmp";
    { std::ofstream f(tmp); f << sipinputs::py_dumps(body) << "\n"; }
    fs::rename(tmp, inputs_dir / "inputs.json");
    return (int)out.size();
  }

  ojson poll(bool with_inputs) {
    auto syms = symbols();
    auto t0 = std::chrono::steady_clock::now();
    ojson out = ojson::object();
    out["symbols"] = (int)syms.size();
    out["backfill"] = backfill(syms);
    out["recent"] = recent(syms);
    out["minutes"] = minutes(syms);
    if(with_inputs) out["inputs"] = inputs(syms);
    out["sec"] = std::round(std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count() * 10) / 10;
    return out;
  }

  void run(double every, double inputs_every, bool once) {
    double last_inputs = 0;
    while(!g_stop) {
      double start = (double)time(nullptr);
      try {
        bool due = start - last_inputs >= inputs_every;
        if(profile_refreshed()) due = true;
        ojson out = poll(due);
        if(due) last_inputs = start;
        logline("INFO", "poll: " + sipinputs::py_dumps(out));
      } catch(const Stop &) {
        break;
      } catch(const std::exception &e) {
        logline("ERROR", std::string("poll failed: ") + e.what());
      }
      if(once) break;
      while(!g_stop && (double)time(nullptr) - start < every) std::this_thread::sleep_for(std::chrono::milliseconds(250));
    }
    logline("INFO", "feeder stopped");
  }
};

std::vector<std::string> split_list(const std::string &s) {
  std::vector<std::string> out;
  std::string cur;
  for(char c : s + ",") { if(c == ',') { std::string t = upper(strip(cur)); if(!t.empty()) out.push_back(t); cur.clear(); } else cur += c; }
  return out;
}

void on_signal(int) { g_stop = true; }

}  // namespace

int main(int argc, char **argv) {
  setenv("TZ", "America/New_York", 1);
  tzset();
  std::string data = !env("OSA_DATA").empty() ? env("OSA_DATA") : !env("OSAdata").empty() ? env("OSAdata") : env("HOME") + "/osa_data";
  double every = 60, inputs_every = 900;
  std::string syms, index_arg;
  bool once = false, have_index = false, inputs_only = false;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::string { if(i + 1 >= argc) { std::cerr << a << " needs a value\n"; std::exit(2); } return argv[++i]; };
    if(a == "--data-dir") data = val();
    else if(a == "--every") every = std::stod(val());
    else if(a == "--inputs-every") inputs_every = std::stod(val());
    else if(a == "--symbols") syms = val();
    else if(a == "--once") once = true;
    else if(a == "--inputs-only") inputs_only = true;            // tests: one inputs pass, no bars
    else if(a == "--index-symbols") { index_arg = val(); have_index = true; }
    else if(a == "--log-level") g_level = upper(val());
    else { std::cerr << "usage: osa_market_feed [--data-dir DIR] [--every S] [--inputs-every S] [--symbols A,B] [--once] [--index-symbols A,B|off]\n"; return 2; }
  }
  // the index funds (market_feed.index_symbols): OSA_MARKET_INDEX_SYMBOLS (A,B or off) wins, else --index-symbols
  // ('' / off: none), else SPY QQQ SOXX
  std::vector<std::string> index = {"SPY", "QQQ", "SOXX"};
  auto lower_strip = [](std::string s) { s = strip(s); for(auto &c : s) c = (char)std::tolower((unsigned char)c); return s; };
  if(have_index) index = (lower_strip(index_arg).empty() || lower_strip(index_arg) == "off") ? std::vector<std::string>() : split_list(index_arg);
  if(const char *ev = std::getenv("OSA_MARKET_INDEX_SYMBOLS")) {
    std::string t = lower_strip(ev);
    index = (t.empty() || t == "off" || t == "none" || t == "0") ? std::vector<std::string>() : split_list(ev);
  }
  std::vector<std::string> ix;
  std::set<std::string> seen;
  for(auto &s : index) if(seen.insert(s).second) ix.push_back(s);
  signal(SIGTERM, on_signal);
  signal(SIGINT, on_signal);
  Feeder f(data, split_list(syms), ix);
  if(inputs_only) {
    auto s = f.symbols();
    f.profile_refreshed();
    logline("INFO", "inputs: " + std::to_string(f.inputs(s)) + " symbols");
    return 0;
  }
  f.run(every, once ? 0 : inputs_every, once);
  return 0;
}
