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

// hold_run.h: one TAM or FAM run in C++ (osa_public python/osa_hold/osa_hold/run.py Runner, data.py HoldData,
// profiles.py; the Python stays the development version and the reference). This part: the follow run (every hour of
// the session): the active plans of the top 10 book and of every watch list move on the hourly bars since their last
// check, the held stocks are scored again on today's price, and every page is written again; the scores, the top 10
// and the daily close warnings stay those of the last full run.
//
// Bars come from Yahoo through python/osa_yahoo (hold_history: the YahooProvider.history_many the Python reads), or a
// canned bars file (tests).
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_HOLD_RUN_H
#define OSA_HOLD_RUN_H

#include <sys/file.h>

#include <iostream>

#include "hold_frames.h"
#include "hold_report.h"
#include "hold_macro.h"
#include "news_db.h"

namespace hold {

// ---- logging (logsetup: '%(asctime)s %(levelname)-7s [%(name)s] %(message)s' to the console, the run log and the
// rotating <name>.log: logging.handlers.RotatingFileHandler(maxBytes 10 MB, backupCount 10), every level)
struct Log {
  std::string name = "osa_tam_swing", level = "INFO", run_path = "/dev/null", rot_path;
  std::ofstream run, rot;
  long long max_bytes = 10LL * 1024 * 1024;
  int backups = 10;
  void open_rotating(const fs::path &p) { rot_path = p.string(); rot.open(p, std::ios::app); }
  // RotatingFileHandler.doRollover: <name>.log.(N-1) .. .1 move up one (the oldest dropped), <name>.log -> .1
  void rollover() {
    rot.close();
    std::error_code ec;
    if(backups > 0) {
      for(int i = backups - 1; i >= 1; i--) {
        fs::path s = rot_path + "." + std::to_string(i), d = rot_path + "." + std::to_string(i + 1);
        if(fs::exists(s, ec)) { fs::remove(d, ec); fs::rename(s, d, ec); }
      }
      fs::path d = rot_path + ".1";
      fs::remove(d, ec);
      fs::rename(rot_path, d, ec);
      rot.open(rot_path, std::ios::app);
    } else {
      rot.open(rot_path, std::ios::trunc);
    }
  }
  void rotating_write(const std::string &line) {
    if(!rot.is_open()) return;
    std::error_code ec;
    auto size = fs::file_size(rot_path, ec);
    if(!ec && max_bytes > 0 && (long long)size + (long long)line.size() >= max_bytes) rollover();     // shouldRollover
    if(rot) rot << line << std::flush;
  }
  void out(const std::string &lv, const std::string &logger, const std::string &m) {
    time_t t = time(nullptr); struct tm l; localtime_r(&t, &l);
    char b[32]; strftime(b, sizeof b, "%Y-%m-%d %H:%M:%S", &l);
    char lb[16]; snprintf(lb, sizeof lb, "%-7s", lv.c_str());
    std::string line = std::string(b) + " " + lb + " [" + logger + "] " + m + "\n";
    if(run) run << line << std::flush;
    rotating_write(line);
    static const std::map<std::string, int> R = {{"DEBUG", 10}, {"INFO", 20}, {"WARNING", 30}, {"ERROR", 40}};
    auto a = R.find(lv), c = R.find(level);
    if(a != R.end() && c != R.end() && a->second < c->second) return;
    std::cerr << line << std::flush;
  }
};
inline Log &LOG() { static Log l; return l; }

// ---- bars: {interval: {symbol: rows}} from the Yahoo child, or a canned file
using RawRows = std::vector<std::array<double, 6>>;                      // [time, o, h, l, c, v]: time = day number (1d) or UTC s
using Fetch = std::function<std::map<std::string, RawRows>(const std::vector<std::string> &, const std::string &, const std::string &)>;

// the bars a run fetched, kept for the dev cores of the same slot (shared data: one Yahoo download a slot)
struct BarsRecorder {
  std::map<std::string, std::map<std::string, RawRows>> got;      // interval -> symbol -> rows
  void add(const std::string &interval, const std::map<std::string, RawRows> &rows) { for(auto &kv : rows) got[interval][kv.first] = kv.second; }
  // the canned bars file form: {"1d": {sym: [[YYYY-MM-DD, o, h, l, c, v]]}, "60m": {sym: [[UTC s, ...]]}}
  void save(const fs::path &path) const {
    J doc = J::object();
    for(const char *iv : {"1d", "60m"}) {
      J m = J::object();
      auto it = got.find(iv);
      if(it != got.end())
        for(auto &kv : it->second) {
          J rows = J::array();
          for(auto &r : kv.second) {
            J row = J::array();
            if(std::string(iv) == "1d") row.push_back(day_iso((int64_t)r[0])); else row.push_back((long long)r[0]);
            for(int k = 1; k < 6; k++) row.push_back(r[k]);
            rows.push_back(row);
          }
          m[kv.first] = rows;
        }
      doc[iv] = m;
    }
    atomic_write(path, dumps(doc));
  }
};
inline Fetch recording_fetch(Fetch inner, std::shared_ptr<BarsRecorder> rec) {
  return [inner, rec](const std::vector<std::string> &s, const std::string &iv, const std::string &start) {
    auto out = inner(s, iv, start);
    rec->add(iv, out);
    return out;
  };
}
// the canned bars first; the symbols they lack from the live fetch (a dev core with its own pool or plans)
inline Fetch fallback_fetch(Fetch canned, Fetch live) {
  return [canned, live](const std::vector<std::string> &s, const std::string &iv, const std::string &start) {
    auto out = canned(s, iv, start);
    std::vector<std::string> rest;
    for(auto &x : s) if(!out.count(x)) rest.push_back(x);
    if(!rest.empty()) for(auto &kv : live(rest, iv, start)) out[kv.first] = kv.second;
    return out;
  };
}

struct HoldData {
  Fetch fetch;
  Ts now;
  std::map<std::string, DailyBars> daily_;
  std::map<std::string, std::vector<HBar>> hourly_;
  std::map<std::string, Ts> hourly_from_;   // per symbol: the since its hourly bars were fetched from
  int requests = 0;

  void prefetch_daily(const std::vector<std::string> &symbols, int days) {
    std::vector<std::string> want;
    std::set<std::string> seen;
    for(auto &s : symbols) if(!daily_.count(s) && seen.insert(s).second) want.push_back(s);
    if(want.empty()) return;
    std::string start = day_iso(et_day(now - (Ts)days * DAY_US));
    requests++;
    auto got = fetch(want, "1d", start);
    int n = 0;
    for(auto &s : want) {
      DailyBars d;
      auto it = got.find(s);
      if(it != got.end()) {
        std::map<int64_t, std::array<double, 5>> by;                     // dedup keep last, sorted
        for(auto &r : it->second) if(r[4] == r[4]) by[(int64_t)r[0]] = {r[1], r[2], r[3], r[4], r[5]};
        for(auto &kv : by) { d.day.push_back(kv.first); d.o.push_back(kv.second[0]); d.h.push_back(kv.second[1]); d.l.push_back(kv.second[2]);
                             d.c.push_back(kv.second[3]); d.v.push_back(kv.second[4]); }
      }
      if(d.size()) n++;
      daily_[s] = d;
    }
    LOG().out("INFO", "osa_hold.data", "daily bars: " + std::to_string(n) + " of " + std::to_string(want.size()) + " symbols");
  }

  // (closed daily bars, the latest price): a bar of today before 16:00 ET is still forming
  std::pair<DailyBars, double> daily(const std::string &symbol, int days) {
    if(!daily_.count(symbol)) prefetch_daily({symbol}, days);
    const DailyBars &all = daily_[symbol];
    if(!all.size()) throw DataError("no daily bars");
    int64_t first = et_day(now - (Ts)days * DAY_US);
    DailyBars b;
    for(size_t i = 0; i < all.size(); i++)
      if(all.day[i] >= first) { b.day.push_back(all.day[i]); b.o.push_back(all.o[i]); b.h.push_back(all.h[i]); b.l.push_back(all.l[i]); b.c.push_back(all.c[i]); b.v.push_back(all.v[i]); }
    if(!b.size()) throw DataError("no daily bars");
    double price = b.c.back();
    bool forming = close_at(b.day.back()) > now;
    if(forming) { b.day.pop_back(); b.o.pop_back(); b.h.pop_back(); b.l.pop_back(); b.c.pop_back(); b.v.pop_back(); }
    if(!b.size()) throw DataError("no closed daily bars");
    return {b, price};
  }

  void prefetch_hourly(const std::vector<std::string> &symbols, Ts since) {
    std::vector<std::string> want;
    std::set<std::string> seen;
    for(auto &s : symbols) if((!hourly_.count(s) || stale_hourly(s, since)) && seen.insert(s).second) want.push_back(s);
    if(want.empty()) return;
    std::string start = day_iso(et_day(std::max(since, now - (Ts)720 * DAY_US)));
    requests++;
    auto got = fetch(want, "60m", start);
    for(auto &s : want) {
      std::map<Ts, HBar> by;
      auto it = got.find(s);
      if(it != got.end()) for(auto &r : it->second) if(r[4] == r[4]) by[(Ts)r[0] * US] = HBar{(Ts)r[0] * US, r[1], r[2], r[3], r[4], r[5]};
      std::vector<HBar> v;
      for(auto &kv : by) v.push_back(kv.second);
      hourly_[s] = v;
      hourly_from_[s] = since;   // each symbol's own start (one shared minimum hid later-fetched gaps)
    }
  }

  // fetched from a later start than since (osa_public data.py HoldData: since < _hourly_from.get(s, since))
  bool stale_hourly(const std::string &s, Ts since) const {
    auto it = hourly_from_.find(s);
    return it != hourly_from_.end() && since < it->second;
  }

  // hourly bars that end after since, up to now
  std::vector<HBar> hourly_since(const std::string &symbol, Ts since) {
    if(!hourly_.count(symbol) || stale_hourly(symbol, since)) prefetch_hourly({symbol}, since);
    std::vector<HBar> out;
    for(auto &b : hourly_[symbol]) if(bar_end(b.t) > since && b.t <= now) out.push_back(b);
    return out;
  }
};

// ---- profiles.py: users and their watch lists
inline bool name_ok(const std::string &n) { static const std::regex re("^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"); return std::regex_match(n, re); }
inline std::optional<std::string> normalize_ticker(const std::string &t) {
  std::string s = t;
  size_t a = s.find_first_not_of(" \t\r\n\f\v"), b = s.find_last_not_of(" \t\r\n\f\v");
  s = a == std::string::npos ? "" : s.substr(a, b - a + 1);
  for(auto &c : s) c = (char)std::toupper((unsigned char)c);
  static const std::regex re("^[A-Z0-9][A-Z0-9.\\-=^]{0,19}$");
  if(!std::regex_match(s, re)) return std::nullopt;
  return s;
}
inline std::vector<std::string> users(const fs::path &root) {
  std::vector<std::string> names;
  const char *d = std::getenv("OSAdefault_profile");
  std::string def = d && *d ? d : "openstock";
  names.push_back(name_ok(def) ? def : "openstock");
  std::string text;
  if(read_file((root / "etc" / "profiles.dat").string(), text)) {
    std::istringstream ss(text);
    std::string line;
    while(std::getline(ss, line)) {
      std::string w = line.substr(0, line.find('#'));
      size_t a = w.find_first_not_of(" \t\r"), b = w.find_last_not_of(" \t\r");
      if(a != std::string::npos) names.push_back(w.substr(a, b - a + 1));
    }
  }
  std::error_code ec;
  if(fs::is_directory(root / "profiles", ec)) {
    std::vector<std::string> dirs;
    for(auto &e : fs::directory_iterator(root / "profiles", ec)) if(e.is_directory()) dirs.push_back(e.path().filename().string());
    std::sort(dirs.begin(), dirs.end());
    for(auto &x : dirs) names.push_back(x);
  }
  std::vector<std::string> out;
  for(auto &n : names) if(name_ok(n) && std::find(out.begin(), out.end(), n) == out.end()) out.push_back(n);
  return out;
}
inline std::optional<WatchList> read_watchlist(const fs::path &path, const std::string &user, const std::string &stem) {
  WatchList wl;
  wl.user = user; wl.stem = stem;
  wl.name = path.stem().string();
  for(auto &c : wl.name) if(c == '_') c = ' ';
  std::string text;
  read_file(path.string(), text);
  std::string t2;
  for(char c : text) if(c != '\r') t2 += c;
  std::istringstream ss(t2);
  std::string line;
  static const std::regex hdr(R"(^#\s*(NAME|PROC)\s*:\s*(.*)$)", std::regex::icase);
  while(std::getline(ss, line)) {
    size_t a = line.find_first_not_of(" \t\f\v"), b = line.find_last_not_of(" \t\f\v");
    std::string tx = a == std::string::npos ? "" : line.substr(a, b - a + 1);
    if(!tx.empty() && tx[0] == '#') {
      std::smatch m;
      if(std::regex_match(tx, m, hdr)) {
        std::string k = m[1].str(); for(auto &c : k) c = (char)std::toupper((unsigned char)c);
        std::string v = m[2].str();
        size_t va = v.find_first_not_of(" \t"), vb = v.find_last_not_of(" \t");
        v = va == std::string::npos ? "" : v.substr(va, vb - va + 1);
        std::string vu = v; for(auto &c : vu) c = (char)std::toupper((unsigned char)c);
        if(k == "NAME" && !v.empty()) wl.name = v;
        else if(k == "PROC" && !v.empty() && vu.rfind("NO", 0) == 0) return std::nullopt;
      }
      continue;
    }
    std::string body = tx.substr(0, tx.find('#'));
    for(auto &c : body) if(c == ',') c = ' ';
    std::istringstream ws(body);
    std::string w;
    while(ws >> w) {
      auto t = normalize_ticker(w);
      if(!t) { wl.bad.push_back(w); continue; }
      if(std::find(wl.products.begin(), wl.products.end(), *t) == wl.products.end()) wl.products.push_back(*t);
    }
  }
  return wl;
}
inline std::vector<WatchList> watchlists(const fs::path &root, const std::string &only_user = "") {
  std::vector<WatchList> out;
  for(auto &user : users(root)) {
    if(!only_user.empty() && user != only_user) continue;
    fs::path folder = root / "profiles" / user / "watchlists";
    std::error_code ec;
    if(!fs::is_directory(folder, ec)) continue;
    std::vector<fs::path> files;
    for(auto &e : fs::recursive_directory_iterator(folder, ec)) if(e.is_regular_file() && e.path().extension() == ".txt") files.push_back(e.path());
    std::sort(files.begin(), files.end());
    std::set<std::string> seen;
    for(auto &p : files) {
      fs::path rel = p.lexically_relative(folder);
      std::vector<std::string> parts;
      for(auto &x : rel) parts.push_back(x.string());
      bool arch = false;
      for(size_t i = 0; i + 1 < parts.size(); i++) { std::string l = parts[i]; for(auto &c : l) c = (char)std::tolower((unsigned char)c); if(l == "archive") arch = true; }
      if(arch) continue;
      std::string stem = p.stem().string();
      if(seen.count(stem) && parts.size() > 1) stem = parts[parts.size() - 2] + "_" + stem;
      if(!name_ok(stem) || seen.count(stem)) { LOG().out("WARNING", "osa_hold.profiles", "skipping watch list " + p.string() + ": use letters, digits, _ . - in a unique file name"); continue; }
      seen.insert(stem);
      auto wl = read_watchlist(p, user, stem);
      if(!wl) continue;
      if(!wl->bad.empty()) {
        std::string b; for(size_t i = 0; i < wl->bad.size(); i++) b += (i ? ", " : "") + wl->bad[i];
        LOG().out("WARNING", "osa_hold.profiles", "watch list " + p.string() + ": ignored " + b);
      }
      if(!wl->products.empty()) out.push_back(*wl);
    }
  }
  return out;
}
inline fs::path report_dir(const fs::path &root, const std::string &user, const std::string &model) { return root / "profiles" / user / "reports" / model; }

// ---- the macro events at the run's stages (hold_macro.h; run.py MacroHooks): scoring (score_tilt: points <= 0 by
// sector group after a reading; shadow records them, on adds them to the Score) and the report (the macro line on every
// card and in a last Macro column of the levels CSV files, and the summary's "macro": mode, line, tilts; shadow and on
// alike). Only for a core whose hold settings' macro block (trading/hold_settings_<model>.json) is enabled.
struct MacroHooks {
  J cfg, doc;
  std::string mode;
  std::map<std::string, double> tilts;
  static osa_macro::When when_of(Ts now) {
    Wall w = wall(now);
    osa_macro::When o; o.day = (long)w.day; o.sec = w.H * 3600.0 + w.M * 60.0 + w.S + w.us / 1e6;
    return o;
  }
  void score(const std::string &t, J &row, Ts now) {
    double tilt = osa_hold_macro::score_tilt(cfg, when_of(now), row, &doc);
    if(tilt != 0) {
      tilts[t] = tilt;
      if(mode == "on") row["Score"] = std::max(0.0, row["Score"].get<double>() + tilt);
    }
  }
  std::string line(Ts now) const {
    std::vector<std::string> kinds;
    for(auto &k : cfg["kinds"]) kinds.push_back(k.get<std::string>());
    return osa_hold_macro::macro_line(when_of(now), &doc, 7, kinds);
  }
  J summary(Ts now) const {
    J t = J::object();
    for(auto &kv : tilts) t[kv.first] = kv.second;      // a std::map: sorted as dict(sorted(...))
    return J{{"mode", mode}, {"line", line(now)}, {"tilts", t}};
  }
};
inline std::optional<MacroHooks> macro_hooks(const fs::path &root, const std::string &key) {
  fs::path path = root / "trading" / ("hold_settings_" + key + ".json");
  std::error_code ec;
  if(!fs::exists(path, ec)) return std::nullopt;
  J block;
  try {
    J doc = otr::pyjson::read_json(path.string());
    block = doc.is_object() && doc.contains("macro") ? doc["macro"] : J();
  } catch(const std::exception &e) {
    LOG().out("WARNING", "osa_hold.run", "macro: " + path.string() + " not read (" + e.what() + "): no macro advice");
    return std::nullopt;
  }
  if(!truthy(block)) return std::nullopt;
  MacroHooks h;
  try { h.cfg = osa_hold_macro::config(J{{"macro", block}}); }
  catch(const std::exception &e) { LOG().out("WARNING", "osa_hold.run", std::string("macro: ") + e.what() + ": no macro advice"); return std::nullopt; }
  h.mode = osa_hold_macro::active(h.cfg);
  if(h.mode == "off") return std::nullopt;
  h.doc = osa_hold_macro::default_doc();
  return h;
}

// ---- the run
struct Result {
  std::string stamp, generated;
  std::map<std::string, J> rows;
  std::vector<std::string> rows_order;                     // insertion order (Python dict)
  std::vector<std::pair<std::string, std::string>> failed;  // insertion order
  std::vector<std::string> picks;
  std::vector<std::pair<WatchList, fs::path>> watchlists;
  std::optional<fs::path> page;
  std::string source;
  bool failed_has(const std::string &t) const { for(auto &f : failed) if(f.first == t) return true; return false; }
  void set_row(const std::string &t, const J &r) { if(!rows.count(t)) rows_order.push_back(t); rows[t] = r; }
};

class Runner {
public:
  Model &m;
  fs::path root, dir, reports, archive;
  Ts now;
  HoldData data;
  Result res;
  J ctx = J::object();
  std::map<std::string, DailyBars> daily_of;
  bool follow_mode = false;
  std::optional<std::vector<J>> hot;
  std::map<std::string, std::vector<J>> users_;
  std::vector<std::string> users_order;
  std::optional<MacroHooks> macro;

  Runner(Model &model, const fs::path &r, Fetch fetch, Ts n) : m(model), root(r), now(n) {
    m.root = r;
    dir = root / "screeners" / m.key; reports = dir / "reports"; archive = reports / "archive";
    std::error_code ec;
    fs::create_directories(archive, ec); fs::create_directories(dir / "css", ec);
    data.fetch = std::move(fetch); data.now = now;
    res.stamp = strf(now, "%Y%m%d_%H%M%S"); res.generated = strf(now, "%Y-%m-%d %H:%M:%S");
    macro = macro_hooks(root, m.key);
  }

  const J *analyze(const std::string &t) {
    auto it = res.rows.find(t);
    if(it != res.rows.end()) return &it->second;
    if(res.failed_has(t)) return nullptr;
    try {
      auto dp = data.daily(t, m.history_days);
      if((int)dp.first.size() < m.min_bars)
        throw DataError("only " + std::to_string(dp.first.size()) + " daily bars, need at least " + std::to_string(m.min_bars));
      J snap = J::object();
      J row = m.analyze(t, dp.first, dp.second, snap, ctx, now);
      if(macro) macro->score(t, row, now);
      daily_of[t] = dp.first;
      res.set_row(t, row);
      char b[160]; snprintf(b, sizeof b, "%s: %s score %.0f, %s", t.c_str(), m.product.c_str(), row["Score"].get<double>(), sv(row, "Rating").c_str());
      LOG().out("INFO", "osa_hold.run", b);
      return &res.rows[t];
    } catch(const DataError &e) {
      res.failed.push_back({t, e.what()});
      LOG().out("WARNING", "osa_hold.run", t + ": skipped - " + e.what());
    } catch(const std::exception &e) {
      res.failed.push_back({t, std::string("Exception: ") + e.what()});
      LOG().out("ERROR", "osa_hold.run", t + ": failed");
    }
    return nullptr;
  }
  void analyze_all(const std::vector<std::string> &tickers_in) {
    std::vector<std::string> tickers;
    std::set<std::string> seen;
    for(auto &t : tickers_in) if(seen.insert(t).second && !res.rows.count(t)) tickers.push_back(t);
    if(tickers.empty()) return;
    data.prefetch_daily(tickers, m.history_days);
    m.prepare(tickers, ctx);
    {
      std::map<std::string, std::vector<double>> closes;
      for(auto &t : tickers) { try { auto dp = data.daily(t, m.history_days); closes[t] = dp.first.c; } catch(const std::exception &) {} }
      m.prepare_closes(closes);
    }
    for(auto &t : tickers) analyze(t);
  }

  void prefetch_hourly(const std::vector<J *> &books) {
    std::vector<std::string> prods;
    std::optional<Ts> since;
    for(auto *b : books) for(auto it = (*b)["active"].begin(); it != (*b)["active"].end(); ++it) {
      Ts c = when(it.value()["checked"]);
      since = since ? std::min(*since, c) : c;
      prods.push_back(sv(it.value(), "product"));
    }
    if(!prods.empty()) {
      try { data.prefetch_hourly(prods, *since); }
      catch(const std::exception &e) { LOG().out("WARNING", "osa_hold.run", std::string("no hourly bars this run (") + e.what() + "): plans are not moved"); }
    }
  }

  // ---- news: the hot list's down_lot / dumped events after a plan was issued
  std::vector<J> read_hot() {
    std::vector<J> out;
    if(!m.news_hot_hours) return out;
    std::string text;
    if(!read_file((root / "news" / "hot" / "hot_list.json").string(), text)) return out;
    J doc;
    try { doc = loads(text); } catch(const std::exception &) { return out; }
    if(!doc.is_object()) return out;
    const J &items = jget(doc, "items");
    if(!truthy(items)) return out;
    double now_s = (double)time(nullptr);
    for(auto &e : items) {
      std::string pub = sv(e, "published"), fa = sv(e, "fresh_at");
      std::string ft = std::max(pub, fa);
      auto ts = parse(ft);
      if(!ts || ft.empty()) continue;
      double age = now_s - (double)*ts / 1e6;
      if(age > m.news_hot_hours * 60 * 60 || (age < 0 && fa == ft)) continue;
      out.push_back(e);
    }
    return out;
  }
  std::vector<Warning> news_warnings(const J &plan, double price) {
    std::vector<Warning> out;
    if(!hot) hot = read_hot();
    for(auto &e : *hot) {
      std::string rating = truthy(jget(e, "rating_after")) ? sv(e, "rating_after") : sv(e, "rating");
      if(sv(e, "symbol") != sv(plan, "product") || (rating != "down_lot" && rating != "dumped")) continue;
      auto published = parse(sv(e, "published"));
      if(!published || *published <= when(plan["issued"])) continue;
      std::string id = sv(e, "id");
      out.push_back({"event_" + id.substr(0, 8), rating == "dumped" ? "SELL" : "TRIM",
                     rating == "dumped" ? "Event risk: sell now" : "Event risk: take some off", *published, price});
    }
    return out;
  }

  // the model's weekly bars of a stock (FAM's weekly-close stop): set by the model header
  std::function<std::vector<std::pair<int64_t, double>>(const DailyBars &)> weekly_of = [](const DailyBars &) { return std::vector<std::pair<int64_t, double>>(); };

  // brings one active plan up to now
  void follow(J &plan) {
    std::string t = sv(plan, "product");
    const J *row = analyze(t);
    std::optional<double> price = row ? num(jget(*row, "Price")) : std::nullopt;
    std::optional<std::vector<HBar>> bars;
    try { bars = data.hourly_since(t, when(plan["checked"])); }
    catch(const std::exception &e) { LOG().out("WARNING", "osa_hold.run", t + ": no hourly bars to follow the plan (" + e.what() + ")"); }
    if(bars && !bars->empty()) price = bars->back().c;
    if(!plan.contains("meta") || !plan["meta"].is_object()) plan["meta"] = J::object();
    J &meta = plan["meta"];
    if(!price) {
      if(!meta.contains("no_data_since")) meta["no_data_since"] = iso(now);
      if(trading_days_between(when(meta["no_data_since"]), now) >= 10) {
        close(plan, "No price data since " + fmt_time(meta["no_data_since"]) + " (delisted, halted or renamed?): closed at the last known price",
              num(jget(meta, "last_price")), now, "CLOSED");
      } else {
        std::string up = m.key; for(auto &c : up) c = (char)std::toupper((unsigned char)c);
        LOG().out("WARNING", "osa_hold.run", t + ": no price this run, the " + up + " plan is left as it is");
      }
      return;
    }
    meta.erase("no_data_since");
    meta["last_price"] = *price;
    std::optional<std::vector<Warning>> warnings;
    if(!(follow_mode || !row || !row->contains("_last"))) warnings = m.warnings(*row, &plan, ctx, now);
    std::optional<std::vector<std::pair<int64_t, double>>> weekly;
    if(row && m.weekly_stop && daily_of.count(t)) weekly = weekly_of(daily_of[t]);
    if(bars) track(plan, *bars, now);
    if(weekly) weekly_stop(plan, *weekly);
    auto news = news_warnings(plan, *price);
    if(!warnings && !news.empty()) {
      std::vector<Warning> w;
      for(auto it = plan["warnings"].begin(); it != plan["warnings"].end(); ++it) {
        if(it.key().rfind("news_", 0) == 0 || it.key().rfind("event_", 0) == 0) continue;
        w.push_back({it.key(), sv(it.value(), "level"), sv(it.value(), "text"), parse(sv(it.value(), "since")), std::nullopt});
      }
      warnings = w;
    }
    if(warnings) {
      auto all = *warnings;
      all.insert(all.end(), news.begin(), news.end());
      apply_warnings(plan, all, now, *price);
    }
    time_checks(plan, now, *price);
    if(active(plan)) plan["checked"] = iso(now);
  }

  bool eligible(const J *row) const { return row && m.rates_plan(*row); }
  const J *row_of(const std::string &t) const { auto it = res.rows.find(t); return it == res.rows.end() ? nullptr : &it->second; }

  // a new plan for a row (none while the stock cools down, or when it is a SELL already)
  const J *issue(J &book, const J &row) {
    std::string t = sv(row, "Product");
    if(cooling(book, t, now)) return nullptr;
    Levels lv = m.levels(row, now);
    if(!lv.ok) return nullptr;
    double price = row["Price"].get<double>();
    J plan = new_plan(m.key, t, now, price, row, lv);
    apply_warnings(plan, m.warnings(row, &plan, ctx, now), now, price);
    if(!active(plan)) { LOG().out("INFO", "osa_hold.run", t + ": no plan, " + sv(plan, "close_reason")); return nullptr; }
    book["active"][t] = plan;
    std::string up = m.key; for(auto &c : up) c = (char)std::toupper((unsigned char)c);
    char b[256];
    snprintf(b, sizeof b, "%s: new %s plan, entry %.2f-%.2f by %s", t.c_str(), up.c_str(), plan["entry_low"].get<double>(), plan["entry_high"].get<double>(),
             sv(plan, "entry_by").substr(0, 16).c_str());
    LOG().out("INFO", "osa_hold.run", b);
    return &book["active"][t];
  }

  // follows the book's plans and issues plans for tickers (in order); keep_waiting false cancels a waiting plan whose
  // stock is not in tickers
  void run_book(J &book, const std::vector<std::string> &tickers, bool keep_waiting, bool do_issue) {
    std::vector<std::string> keys;
    for(auto it = book["active"].begin(); it != book["active"].end(); ++it) keys.push_back(it.key());
    std::set<std::string> tset(tickers.begin(), tickers.end());
    for(auto &k : keys) {
      J &plan = book["active"][k];
      follow(plan);
      if(follow_mode) continue;
      if(sv(plan, "status") == "WAITING" && !keep_waiting && !tset.count(sv(plan, "product")))
        close(plan, "Cancelled: no longer in the top 10 before the entry", std::nullopt, now, "CANCELLED");
      else if(sv(plan, "status") == "WAITING" && !eligible(row_of(sv(plan, "product"))))
        close(plan, "Cancelled: the model no longer rates it a buy", std::nullopt, now, "CANCELLED");
    }
    retire(book, now);
    if(!do_issue) return;
    for(auto &t : tickers) {
      const J *row = row_of(t);
      if(!book["active"].contains(t) && eligible(row)) issue(book, *row);
    }
  }

  // ---- news on the rows (attach_news): News_Count, News_Tags, Latest_News, Latest_News_Time, News_Sources
  void attach_news(const std::vector<std::string> &tickers) {
    std::set<std::string> seen;
    double now_s = (double)time(nullptr);
    for(auto &t : tickers) {
      if(!seen.insert(t).second) continue;
      auto it = res.rows.find(t);
      if(it == res.rows.end()) continue;
      std::vector<J> items;
      try { items = osafetch::news_for(root.string(), t, now_s, m.news_days); } catch(const std::exception &) { continue; }
      // summarize: tags by count (most first, ties in first-seen order), apis sorted, the latest by time text
      std::vector<std::pair<std::string, long>> tags;
      std::set<std::string> apis;
      const J *latest = nullptr;
      std::string lt;
      for(auto &i : items) {
        for(auto &tg : jget(i, "tags").is_array() ? i["tags"] : J::array()) {
          std::string s = py_str(tg);
          auto f = std::find_if(tags.begin(), tags.end(), [&](auto &p) { return p.first == s; });
          if(f == tags.end()) tags.push_back({s, 1}); else f->second++;
        }
        for(auto &a : jget(i, "apis").is_array() ? i["apis"] : J::array()) apis.insert(py_str(a));
        std::string tm = sv(i, "time");
        if(!latest || tm > lt) { latest = &i; lt = tm; }
      }
      std::stable_sort(tags.begin(), tags.end(), [](auto &a, auto &b) { return a.second > b.second; });
      std::string tg, ap;
      for(size_t k = 0; k < tags.size(); k++) tg += (k ? ", " : "") + tags[k].first;
      size_t k = 0;
      for(auto &a : apis) ap += (k++ ? ", " : "") + a;
      std::string when_s;
      if(latest && truthy(jget(*latest, "time"))) { auto ts = parse(sv(*latest, "time")); if(ts) when_s = strf(*ts, "%Y-%m-%d %H:%M"); }
      J &row = it->second;
      row["News_Count"] = (long long)items.size(); row["News_Tags"] = tg; row["Latest_News"] = latest ? J(sv(*latest, "title")) : J("");
      row["Latest_News_Time"] = when_s; row["News_Sources"] = ap;
    }
  }

  Links links_from(const fs::path &folder) {
    fs::path r = root;
    return [r, folder](const std::string &ticker) {
      std::vector<std::pair<std::string, std::string>> out;
      std::string name = ticker;
      for(size_t p; (p = name.find('^')) != std::string::npos;) name.replace(p, 1, "IDX_");
      for(auto &lr : std::vector<std::pair<std::string, std::string>>{{"Technical report", "all_stocks/" + name + "/" + name + ".html"},
                                                                      {"Fundamentals report", "fam/" + name + "/" + name + ".html"}}) {
        std::error_code ec;
        if(fs::is_regular_file(r / lr.second, ec)) out.push_back({lr.first, fs::path(r / lr.second).lexically_relative(folder).string()});
      }
      return out;
    };
  }

  void write_watchlist(const WatchList &wl, J &book) {
    fs::path folder = report_dir(root, wl.user, m.key);
    attach_news(wl.products);
    std::map<std::string, std::string> failed;
    for(auto &f : res.failed) if(!failed.count(f.first)) failed[f.first] = f.second;
    std::string macro_text = macro_line();
    std::string html = render_watchlist(m, wl, res.rows, book, failed, res.generated, ctx, now, links_from(folder), macro_text);
    atomic_write(folder / (wl.stem + ".inc.html"), html);
    fs::path page = folder / (wl.stem + ".html");
    atomic_write(page, standalone_page(wl.name + " " + m.title, html, "../../../../screeners/" + m.key + "/css/" + CSS_FILE, m.description, m.product));
    std::vector<std::pair<const J *, const J *>> items;
    for(auto &t : wl.products) {
      auto it = res.rows.find(t);
      items.push_back({it == res.rows.end() ? nullptr : &it->second, book["active"].contains(t) ? &book["active"][t] : nullptr});
    }
    atomic_write_csv(levels_frame(items, macro_text), folder / (wl.stem + ".csv"));
    res.watchlists.push_back({wl, page});
    J tick = J::array();
    for(auto &t : wl.products) tick.push_back(t);
    long buys = 0;
    for(auto &t : wl.products) { auto it = res.rows.find(t); if(it != res.rows.end() && m.rates_plan(it->second)) buys++; }
    if(!users_.count(wl.user)) users_order.push_back(wl.user);
    users_[wl.user].push_back(J{{"stem", wl.stem}, {"name", wl.name}, {"tickers", tick}, {"generated", res.generated},
                                {"plans", (long long)book["active"].size()}, {"buys", buys}});
  }
  void write_users() {
    for(auto &u : users_order) {
      J lists = J::array();
      for(auto &l : users_[u]) lists.push_back(l);
      atomic_write(report_dir(root, u, m.key) / "watchlists.json", dumps(J{{"user", u}, {"model", m.key}, {"generated", res.generated}, {"lists", lists}}, 1));
    }
  }

  J load_json(const fs::path &p) {
    std::string text;
    if(!read_file(p.string(), text)) return J::object();
    try { J j = loads(text); return j; } catch(const std::exception &) { return J::object(); }
  }
  J load_rows() { return load_json(full_path(reports / (m.key + "_rows.json"))); }
  J load_summary() { return load_json(reports / (m.key + "_summary.json")); }

  // run.py macro_line: the run's macro line for the cards and the levels CSV files ('' without an enabled macro block,
  // or with nothing ahead or recent: the pages and the CSV files as before)
  std::string macro_line() const { return macro ? macro->line(now) : std::string(); }

  void write_top(J &book, const std::vector<std::string> &pool) {
    std::vector<const J *> pool_rows;
    std::vector<std::string> pool_keys;
    std::set<std::string> seen;
    for(auto &t : pool) if(res.rows.count(t) && seen.insert(t).second) pool_keys.push_back(t);     // {t: rows[t] for t in pool}
    std::vector<Item> picks, still;
    for(auto &t : res.picks) {
      auto it = res.rows.find(t);
      picks.push_back({it == res.rows.end() ? nullptr : &it->second, book["active"].contains(t) ? &book["active"][t] : nullptr});
    }
    std::set<std::string> pickset(res.picks.begin(), res.picks.end());
    for(auto it = book["active"].begin(); it != book["active"].end(); ++it)
      if(!pickset.count(it.key())) { auto r = res.rows.find(it.key()); still.push_back({r == res.rows.end() ? nullptr : &r->second, &it.value()}); }
    std::set<std::string> poolset(pool.begin(), pool.end());
    std::vector<std::pair<std::string, std::string>> failed;
    for(auto &f : res.failed) if(poolset.count(f.first)) failed.push_back(f);
    std::vector<std::string> news_t = res.picks;
    for(auto it = book["active"].begin(); it != book["active"].end(); ++it) news_t.push_back(it.key());
    for(auto &t : pool_keys) news_t.push_back(t);
    attach_news(news_t);
    for(auto &t : pool_keys) pool_rows.push_back(&res.rows[t]);
    // the every-stock table: sorted by (-Score, Product)
    std::vector<const J *> sorted_rows = pool_rows;
    std::stable_sort(sorted_rows.begin(), sorted_rows.end(), [](const J *a, const J *b) {
      double sa = (*a)["Score"].get<double>(), sb = (*b)["Score"].get<double>();
      if(sa != sb) return sa > sb;
      return py_str((*a)["Product"]) < py_str((*b)["Product"]);
    });
    std::string macro_text = macro_line();
    std::string html = render_top(m, picks, still, book["closed"], sorted_rows, pool_rows.size(), failed, res.generated, ctx, links_from(reports), macro_text);
    atomic_write(reports / (m.key + "_top10.inc.html"), html);
    if(pub::enabled()) atomic_write(reports / (m.key + "_top10_public.inc.html"), pub::render_top(m, picks, still, book["closed"], res.generated, pool_rows, pool_rows.size()));
    res.page = reports / (m.key + "_top10.html");
    atomic_write(*res.page, standalone_page(m.title, html, std::string("../css/") + CSS_FILE, m.description, m.product));
    atomic_write(archive / (m.key + "_top10_" + res.stamp + ".html"),
                 standalone_page(m.title + " " + res.generated.substr(0, 16), html, std::string("../../css/") + CSS_FILE, m.description, m.product));
    std::vector<std::pair<const J *, const J *>> items(picks.begin(), picks.end());
    items.insert(items.end(), still.begin(), still.end());
    Frame top = levels_frame(items, macro_text);
    atomic_write_csv(top, reports / (m.key + "_top10.csv"));
    atomic_write_csv(top, archive / (m.key + "_top10_" + res.stamp + ".csv"));
    if(!follow_mode) {                       // candidates_frame: every analyzed pool stock, best first
      std::vector<const J *> cr = pool_rows;
      std::stable_sort(cr.begin(), cr.end(), [](const J *a, const J *b) {
        double x = (*a)["Score"].get<double>(), y = (*b)["Score"].get<double>();
        if(x != y) return x > y;
        return py_str((*a)["Product"]) < py_str((*b)["Product"]);
      });
      std::vector<J> recs;
      for(auto *r : cr) {
        J x = J::object();
        for(auto it = r->begin(); it != r->end(); ++it) if(it.key().empty() || it.key()[0] != '_') x[it.key() == "Product" ? std::string("Ticker") : it.key()] = it.value();
        recs.push_back(x);
      }
      Frame cand = frame_of(recs);
      atomic_write_csv(cand, reports / (m.key + "_candidates.csv"));
      atomic_write_csv(cand, archive / (m.key + "_candidates_" + res.stamp + ".csv"));
    }
    J summary = J::object();
    summary["model"] = m.key; summary["generated"] = res.generated; summary["kind"] = follow_mode ? "follow" : "full";
    summary["analyzed"] = (long long)pool_rows.size(); summary["failed"] = (long long)failed.size();
    summary["universe"] = !res.source.empty() ? J(res.source) : (truthy(jget(ctx, "pool_source")) ? ctx["pool_source"] : J(""));
    J t10 = J::array(); for(auto &t : res.picks) t10.push_back(t);
    summary["top10"] = t10; summary["active_plans"] = (long long)book["active"].size();
    long open = 0;
    for(auto it = book["active"].begin(); it != book["active"].end(); ++it) if(sv(it.value(), "status") == "OPEN") open++;
    summary["open_positions"] = open; summary["closed_plans"] = (long long)book["closed"].size();
    J pl = J::array(); for(auto &t : pool) pl.push_back(t);
    summary["pool"] = pl;
    if(macro) summary["macro"] = macro->summary(now);
    if(follow_mode) {
      J old = load_summary();
      summary["full_run"] = truthy(jget(old, "full_run")) ? old["full_run"] : jget(old, "generated");
    } else summary["full_run"] = res.generated;
    atomic_write(reports / (m.key + "_summary.json"), dumps(clean_for_json(summary), 1));
  }

  // ---- the full run
  std::map<std::string, J> snaps;
  std::vector<std::string> pool_;

  std::vector<std::pair<std::string, J>> prepare() {
    atomic_write(dir / "css" / CSS_FILE, stylesheet_text());
    ctx = m.context([this](const std::string &t, int days) { return data.daily(t, days); });
    auto cands = m.universe(ctx);
    hot = read_hot();
    res.source = sv(ctx, "pool_source");
    for(auto &c : cands) {
      J &sn = snaps[c.first];
      if(sn.is_null()) sn = J::object();
      for(auto it = c.second.begin(); it != c.second.end(); ++it) sn[it.key()] = it.value();
    }
    return cands;
  }

  // analyze with the snaps (run.py analyze reads self.snaps)
  const J *analyze_snap(const std::string &t) {
    auto it = res.rows.find(t);
    if(it != res.rows.end()) return &it->second;
    if(res.failed_has(t)) return nullptr;
    try {
      auto dp = data.daily(t, m.history_days);
      if((int)dp.first.size() < m.min_bars)
        throw DataError("only " + std::to_string(dp.first.size()) + " daily bars, need at least " + std::to_string(m.min_bars));
      J snap = snaps.count(t) ? snaps[t] : J::object();
      J row = m.analyze(t, dp.first, dp.second, snap, ctx, now);
      if(macro) macro->score(t, row, now);
      daily_of[t] = dp.first;
      res.set_row(t, row);
      char b[160]; snprintf(b, sizeof b, "%s: %s score %.0f, %s", t.c_str(), m.product.c_str(), row["Score"].get<double>(), sv(row, "Rating").c_str());
      LOG().out("INFO", "osa_hold.run", b);
      return &res.rows[t];
    } catch(const DataError &e) {
      res.failed.push_back({t, e.what()});
      LOG().out("WARNING", "osa_hold.run", t + ": skipped - " + e.what());
    } catch(const std::exception &e) {
      res.failed.push_back({t, std::string("Exception: ") + e.what()});
      LOG().out("ERROR", "osa_hold.run", t + ": failed");
    }
    return nullptr;
  }
  void analyze_all_snap(const std::vector<std::string> &tickers_in) {
    std::vector<std::string> tickers;
    std::set<std::string> seen;
    for(auto &t : tickers_in) if(seen.insert(t).second && !res.rows.count(t)) tickers.push_back(t);
    if(tickers.empty()) return;
    data.prefetch_daily(tickers, m.history_days);
    m.prepare(tickers, ctx);
    {
      std::map<std::string, std::vector<double>> closes;
      for(auto &t : tickers) { try { auto dp = data.daily(t, m.history_days); closes[t] = dp.first.c; } catch(const std::exception &) {} }
      m.prepare_closes(closes);
    }
    for(auto &t : tickers) analyze_snap(t);
  }

  void run_watchlists(const std::string &only_user, const std::function<void(const std::vector<std::string> &)> &before_write = nullptr) {
    std::vector<std::tuple<WatchList, fs::path, J>> books;
    for(auto &wl : watchlists(root, only_user)) {
      fs::path p = report_dir(root, wl.user, m.key) / (wl.stem + "_plans.json");
      books.emplace_back(wl, p, load_book(p.string()));
    }
    std::vector<std::string> tickers;
    for(auto &b : books) {
      for(auto &t : std::get<0>(b).products) tickers.push_back(t);
      for(auto it = std::get<2>(b)["active"].begin(); it != std::get<2>(b)["active"].end(); ++it) tickers.push_back(it.key());
    }
    analyze_all_snap(tickers);
    if(before_write) before_write(tickers);
    std::vector<J *> bp;
    for(auto &b : books) bp.push_back(&std::get<2>(b));
    prefetch_hourly(bp);
    for(auto &b : books) {
      run_book(std::get<2>(b), std::get<0>(b).products, true, true);
      save_book(std::get<1>(b).string(), std::get<2>(b));
      write_watchlist(std::get<0>(b), std::get<2>(b));
      LOG().out("INFO", "osa_hold.run", "watch list " + std::get<0>(b).user + "/" + std::get<0>(b).stem + ": " + std::to_string(std::get<0>(b).products.size()) +
                                        " stocks, " + std::to_string(std::get<2>(b)["active"].size()) + " active plans");
    }
    write_users();
  }

  void save_rows(bool merge = false) {
    J rows = merge ? load_rows() : J::object();
    if(!rows.is_object()) rows = J::object();
    rows.erase("_ctx");
    for(auto &t : res.rows_order) {
      J x = J::object();
      for(auto it = res.rows[t].begin(); it != res.rows[t].end(); ++it) if(it.key() != "_daily" && it.key() != "_news") x[it.key()] = it.value();
      rows[t] = x;
    }
    J c = J::object();
    for(auto it = ctx.begin(); it != ctx.end(); ++it) if(it.key().empty() || it.key()[0] != '_') c[it.key()] = it.value();
    rows["_ctx"] = c;
    fs::path pub = reports / (m.key + "_rows.json");
    atomic_write(*internal_twin(pub), dumps(clean_for_json(rows)));
    std::error_code ec;
    if(fs::exists(pub, ec)) fs::remove(pub, ec);
  }

  // storage.prune_runs: the files of the newest `keep` run stamps stay; older ones move to archive/history
  void prune_runs(const fs::path &d, int keep) {
    std::error_code ec;
    if(keep <= 0 || !fs::is_directory(d, ec)) return;
    static const std::regex STAMP(R"(_(\d{8}_\d{6})\.(csv|png|html)$)");
    std::map<std::string, std::vector<fs::path>> by;
    for(auto &e : fs::directory_iterator(d, ec)) {
      std::smatch mm;
      std::string n = e.path().filename().string();
      if(e.is_regular_file() && std::regex_search(n, mm, STAMP)) by[mm[1].str()].push_back(e.path());
    }
    if((int)by.size() <= keep) return;
    fs::create_directories(d / "history", ec);
    size_t old = by.size() - (size_t)keep, i = 0;
    for(auto &kv : by) {
      if(i++ >= old) break;
      for(auto &p : kv.second) { fs::rename(p, d / "history" / p.filename(), ec); if(ec) LOG().out("WARNING", "osa_hold.storage", "could not archive " + p.string()); }
    }
  }

  Result run(const std::vector<std::string> &extra, bool with_watchlists, const std::string &only_user) {
    auto cands = prepare();
    fs::path book_path = reports / (m.key + "_plans.json");
    J book = load_book(book_path.string());
    std::vector<std::string> hot_up;
    for(auto &e : *hot) { std::string r = truthy(jget(e, "rating_after")) ? sv(e, "rating_after") : sv(e, "rating"); if(r == "explode" || r == "up_lot") hot_up.push_back(sv(e, "symbol")); }
    if(!hot_up.empty()) {
      std::vector<std::string> u; std::set<std::string> se;
      for(auto &x : hot_up) if(se.insert(x).second) u.push_back(x);
      std::string j; for(size_t i = 0; i < u.size(); i++) j += (i ? " " : "") + u[i];
      LOG().out("INFO", "osa_hold.run", "news hot list: " + std::to_string(hot_up.size()) + " candidate(s): " + j);
    }
    std::vector<std::string> pool;
    {
      std::set<std::string> se;
      for(auto &c : cands) if(se.insert(c.first).second) pool.push_back(c.first);
      for(auto &x : extra) if(se.insert(x).second) pool.push_back(x);
      for(auto &x : hot_up) if(se.insert(x).second) pool.push_back(x);
    }
    LOG().out("INFO", "osa_hold.run", m.product + " run " + res.stamp + ": " + std::to_string(cands.size()) + " candidates (" + (res.source.empty() ? "no pool" : res.source) +
                                      "), " + std::to_string(book["active"].size()) + " active plans");
    std::vector<std::string> all = pool;
    for(auto it = book["active"].begin(); it != book["active"].end(); ++it) all.push_back(it.key());
    analyze_all_snap(all);
    std::vector<const J *> ranked;
    for(auto &t : pool) { const J *r = row_of(t); if(r && eligible(r) && !cooling(book, t, now)) ranked.push_back(r); }
    std::stable_sort(ranked.begin(), ranked.end(), [](const J *a, const J *b) {
      double x = (*a)["Score"].get<double>(), y = (*b)["Score"].get<double>();
      if(x != y) return x > y;
      return py_str((*a)["Product"]) < py_str((*b)["Product"]);
    });
    res.picks.clear();
    for(size_t i = 0; i < ranked.size() && (int)i < m.top; i++) res.picks.push_back(py_str((*ranked[i])["Product"]));
    prefetch_hourly({&book});
    run_book(book, res.picks, false, true);
    std::vector<std::string> kept;
    for(auto &t : res.picks) if(book["active"].contains(t)) kept.push_back(t);
    res.picks = kept;
    for(size_t i = (size_t)m.top; i < ranked.size(); i++) {
      if((int)res.picks.size() >= m.top) break;
      std::string t = py_str((*ranked[i])["Product"]);
      if(!book["active"].contains(t)) issue(book, *ranked[i]);
      if(book["active"].contains(t)) res.picks.push_back(t);
    }
    save_book(book_path.string(), book);
    pool_ = pool;
    std::vector<std::string> shown = res.picks;
    for(auto it = book["active"].begin(); it != book["active"].end(); ++it) if(std::find(shown.begin(), shown.end(), it.key()) == shown.end()) shown.push_back(it.key());
    if(with_watchlists) run_watchlists(only_user, [&](const std::vector<std::string> &wl) {
      std::vector<std::string> all = shown; all.insert(all.end(), wl.begin(), wl.end());
      if(m.after_run) m.after_run(all, res.picks, book);
    });
    else if(m.after_run) m.after_run(shown, res.picks, book);
    write_top(book, pool);
    save_rows();
    prune_runs(archive, m.keep_runs);
    std::string j; for(size_t i = 0; i < res.picks.size(); i++) j += (i ? " " : "") + res.picks[i];
    LOG().out("INFO", "osa_hold.run", m.product + " run " + res.stamp + " finished: " + std::to_string(res.rows.size()) + " analyzed, " + std::to_string(res.failed.size()) +
                                      " failed, top " + std::to_string(res.picks.size()) + ": " + j);
    return res;
  }

  Result watchlists_only(const std::string &only_user) {
    prepare();
    run_watchlists(only_user);
    save_rows(true);
    return res;
  }

  // the follow run
  Result follow_run(bool with_watchlists = true, const std::string &only_user = "") {
    follow_mode = true;
    atomic_write(dir / "css" / CSS_FILE, stylesheet_text());
    J saved = load_rows();
    J summary = load_summary();
    ctx = truthy(jget(saved, "_ctx")) ? saved["_ctx"] : J::object();
    if(saved.is_object()) saved.erase("_ctx");
    fs::path book_path = reports / (m.key + "_plans.json");
    J book = load_book(book_path.string());
    std::vector<std::tuple<WatchList, fs::path, J>> wl_books;
    if(with_watchlists)
      for(auto &wl : watchlists(root, only_user)) {
        fs::path p = report_dir(root, wl.user, m.key) / (wl.stem + "_plans.json");
        wl_books.emplace_back(wl, p, load_book(p.string()));
      }
    std::vector<J *> books = {&book};
    for(auto &w : wl_books) books.push_back(&std::get<2>(w));
    std::vector<std::string> act;
    std::set<std::string> seen;
    size_t total = 0;
    for(auto *b : books) for(auto it = (*b)["active"].begin(); it != (*b)["active"].end(); ++it) { total++; if(seen.insert(it.key()).second) act.push_back(it.key()); }
    LOG().out("INFO", "osa_hold.run", m.product + " follow run " + res.stamp + ": " + std::to_string(total) + " active plans");
    analyze_all(act);
    if(saved.is_object()) for(auto it = saved.begin(); it != saved.end(); ++it) if(!res.rows.count(it.key())) res.set_row(it.key(), it.value());
    prefetch_hourly(books);
    run_book(book, {}, true, false);
    save_book(book_path.string(), book);
    for(auto &t : jget(summary, "top10").is_array() ? summary["top10"] : J::array()) if(book["active"].contains(py_str(t))) res.picks.push_back(py_str(t));
    for(auto &w : wl_books) {
      run_book(std::get<2>(w), {}, true, false);
      save_book(std::get<1>(w).string(), std::get<2>(w));
      write_watchlist(std::get<0>(w), std::get<2>(w));
    }
    write_users();
    std::vector<std::string> pool;
    for(auto &t : jget(summary, "pool").is_array() ? summary["pool"] : J::array()) pool.push_back(py_str(t));
    write_top(book, pool);
    return res;
  }
};

// storage.run_lock: flock on <dir>/.<name>.lock (false when another run holds it)
inline int run_lock(const fs::path &dir, const std::string &name) {
  std::error_code ec;
  fs::create_directories(dir, ec);
  fs::path p = dir / ("." + name + ".lock");
  int fd = open(p.c_str(), O_CREAT | O_RDWR, 0644);
  if(fd < 0) return -1;
  if(flock(fd, LOCK_EX | LOCK_NB) != 0) { ::close(fd); return -2; }
  if(ftruncate(fd, 0) == 0) { std::string pid = std::to_string(getpid()); if(::write(fd, pid.data(), pid.size()) < 0) {} }
  return fd;
}

}  // namespace hold

#endif
