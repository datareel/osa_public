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
// osa_market: the one writer of the OSA market bar store on a node,
// and its command-line reader.
//
// The bar feeder (python/osa_market, automate/osa_market_feed.sh)
// appends bars as JSON lines to
//   $OSA_DATA/market/feed/<YYYY-MM-DD>/bars.jsonl
//     {"k":"d","s":"AAPL","d":"2026-11-03","o":..,"h":..,"l":..,"c":..,"v":..,"f":1}   daily (f 1 = final)
//     {"k":"m","s":"AAPL","ts":1762180200,"o":..,"h":..,"l":..,"c":..,"v":..}           minute (start, UTC s)
// osa_market --follow reads them as they come (inotify) and upserts
// them into the DataReel store (osa_bar_store.h):
//   $OSAvar/osa_market/daily/          every daily bar
//   $OSAvar/osa_market/minute/<day>/   that day's minute bars
// Read offsets are kept in $OSAvar/osa_market/sources.json, saved
// after each commit; an upsert of a line already stored changes
// nothing, so a crash between a commit and the save is harmless.
//
//   osa_market --follow | --once         write (one writer: writer.lock)
//   osa_market --rebuild                 remake the store from every feed file
//   osa_market --dump TICKER [--minute DAY] [--since YYYY-MM-DD]
//   osa_market --export [--tickers A,B | --tickers-file F] [--bars N]
//                                        daily bars as JSON lines (the Python reader)
//   osa_market --stats
//   [--data DIR] [--var DIR] [--no-sync]
// ----------------------------------------------------------- //
#include <algorithm>
#include <csignal>
#include <cstdio>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"
#include "osa_bar_store.h"

using namespace osamkt;
using json = nlohmann::json;

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int) { g_stop = 1; }

static std::string today_eastern(int days_back = 0) {
  time_t t = time(nullptr) - (time_t)days_back * 86400;
  struct tm lt;
  osaplat::local_tm(t, lt);
  char b[16];
  strftime(b, sizeof(b), "%Y-%m-%d", &lt);
  return b;
}

struct Paths {
  std::string data, var, feed, root;
  void init(std::string d, std::string v) {
    data = d.empty() ? (getenv("OSA_DATA") ? getenv("OSA_DATA") : osaplat::home() + "/osa_data") : d;
    var = v.empty() ? (getenv("OSAvar") ? getenv("OSAvar") : data + "/var") : v;
    feed = data + "/market/feed";
    root = var + "/osa_market";
  }
  std::string daily() const { return root + "/daily"; }
  std::string minute(const std::string &day) const { return root + "/minute/" + day; }
};

static double jnum(const json &j, const char *k) {
  auto it = j.find(k);
  return (it != j.end() && it->is_number()) ? it->get<double>() : std::numeric_limits<double>::quiet_NaN();
}

// ----------------------------------------------------------- //
// The writer
// ----------------------------------------------------------- //
class Writer {
public:
  Paths p;
  size_t bad_lines = 0;

  bool lock() {
    std::error_code ec;
    fs::create_directories(p.root, ec);
    if(!osarepl::lock_waiting_for_gxrepl([&]() { return lock_.try_lock(p.root + "/writer.lock"); }, p.root + "/writer.lock", "osa_market")) {
      std::cerr << "osa_market: " << osarepl::lock_busy_reason(p.root + "/writer.lock") << "\n";
      return false;
    }
    return true;
  }

  void load_state() {
    std::ifstream f(p.root + "/sources.json");
    if(!f) return;
    try {
      json j; f >> j;
      for(auto it = j.begin(); it != j.end(); ++it)
        offsets_[it.key()] = {it.value().value("id", (uint64_t)0), it.value().value("offset", (uint64_t)0)};
    } catch(...) { offsets_.clear(); }
  }

  void save_state() {
    json j = json::object();
    for(auto &o : offsets_) j[o.first] = {{"id", o.second.first}, {"offset", o.second.second}};
    std::string dst = p.root + "/sources.json", tmp = dst + ".tmp";
    { std::ofstream f(tmp); f << j.dump(1) << "\n"; }
    osaplat::durable_replace(tmp, dst, p.root);
  }

  bool open_daily() {
    std::string err;
    if(daily_.open(p.daily(), "daily", true, err)) return true;
    std::cerr << "osa_market: " << err << "\n";
    return false;
  }

  BarStore *minute(const std::string &day) {
    auto it = minutes_.find(day);
    if(it != minutes_.end()) return it->second.get();
    std::unique_ptr<BarStore> s(new BarStore);
    std::string err;
    if(!s->open(p.minute(day), day, true, err)) { std::cerr << "osa_market: " << err << "\n"; return nullptr; }
    BarStore *raw = s.get();
    minutes_[day] = std::move(s);
    return raw;
  }

  // The feed days to follow: today and yesterday (ET), or every day for a rebuild
  std::vector<std::string> days(bool all) {
    std::vector<std::string> out;
    if(all) {
      std::error_code ec;
      if(fs::exists(p.feed))
        for(auto &e : fs::directory_iterator(p.feed, ec))
          if(e.is_directory() && fs::exists(e.path() / "bars.jsonl")) out.push_back(e.path().filename().string());
      std::sort(out.begin(), out.end());
    } else {
      out = {today_eastern(1), today_eastern(0)};
    }
    return out;
  }

  // Reads what is new in the followed feed files; returns the bars written
  size_t catch_up(bool all = false) {
    size_t total = 0;
    for(auto &day : days(all)) {
      if(g_stop) break;
      std::string path = p.feed + "/" + day + "/bars.jsonl";
      if(!fs::exists(path)) continue;
      uint64_t id = osaplat::file_id(path);
      auto &st = offsets_[path];
      if(st.first != id) st = {id, 0};            // a new or replaced file: from the start
      std::ifstream f(path, std::ios::binary);
      if(!f) continue;
      f.seekg((std::streamoff)st.second);
      std::string line;
      uint64_t pos = st.second, committed = st.second;
      size_t in_batch = 0;
      while(!g_stop && std::getline(f, line)) {
        if(f.eof()) break;                        // a line still being written (no newline yet): next time
        pos += line.size() + 1;
        if(apply(line)) { in_batch++; total++; }
        if(in_batch >= 5000) { publish(); committed = pos; st.second = committed; save_state(); in_batch = 0; }
      }
      publish();
      st.second = pos;
      save_state();
    }
    return total;
  }

  void publish() {
    daily_.publish();
    for(auto &m : minutes_) m.second->publish();
  }

  void beat() {
    daily_.beat();
    for(auto &m : minutes_) m.second->beat();
  }

  // Closes minute stores of days no longer followed
  void prune() {
    std::set<std::string> keep;
    for(auto &d : days(false)) keep.insert(d);
    for(auto it = minutes_.begin(); it != minutes_.end();) {
      if(!keep.count(it->first)) { it->second->close(); it = minutes_.erase(it); }
      else ++it;
    }
  }

  void close() {
    publish();
    for(auto &m : minutes_) m.second->close();
    minutes_.clear();
    daily_.close();
  }

private:
  osaplat::ProcessLock lock_;
  BarStore daily_;
  std::map<std::string, std::unique_ptr<BarStore>> minutes_;
  std::map<std::string, std::pair<uint64_t, uint64_t>> offsets_;   // path -> (file id, offset)

  bool apply(const std::string &line) {
    if(line.empty()) return false;
    json j;
    try { j = json::parse(line); } catch(...) { bad_lines++; return false; }
    std::string k = j.value("k", ""), s = j.value("s", "");
    double o = jnum(j, "o"), h = jnum(j, "h"), l = jnum(j, "l"), c = jnum(j, "c"), v = jnum(j, "v");
    if(s.empty() || s.size() > 15 || !std::isfinite(o) || !std::isfinite(h) || !std::isfinite(l) || !std::isfinite(c)) {
      bad_lines++;
      return false;
    }
    if(!std::isfinite(v)) v = 0;
    bool final = j.value("f", 0) != 0;
    if(k == "d") {
      int64_t t = ymd_int(j.value("d", ""));
      if(!t) { bad_lines++; return false; }
      return daily_.upsert(s, KIND_DAILY, t, o, h, l, c, v, final);
    }
    if(k == "m") {
      auto ts = j.find("ts");
      if(ts == j.end() || !ts->is_number()) { bad_lines++; return false; }
      int64_t t = ts->get<int64_t>();
      struct tm lt;
      osaplat::local_tm((time_t)t, lt);
      char d[16];
      strftime(d, sizeof(d), "%Y-%m-%d", &lt);
      BarStore *m = minute(d);
      return m && m->upsert(s, KIND_MINUTE, t, o, h, l, c, v, final);
    }
    bad_lines++;
    return false;
  }
};

// ----------------------------------------------------------- //
// Readers
// ----------------------------------------------------------- //
static std::vector<std::string> split_list(const std::string &s) {
  std::vector<std::string> out;
  std::stringstream ss(s);
  std::string t;
  while(std::getline(ss, t, ',')) {
    while(!t.empty() && isspace((unsigned char)t.back())) t.pop_back();
    size_t b = 0;
    while(b < t.size() && isspace((unsigned char)t[b])) b++;
    if(b < t.size()) out.push_back(t.substr(b));
  }
  return out;
}

static int export_daily(const Paths &p, std::vector<std::string> tickers, size_t bars, int64_t since) {
  BarStore s;
  std::string err;
  if(!s.open(p.daily(), "daily", false, err)) { std::cerr << "osa_market: " << err << "\n"; return 1; }
  if(tickers.empty()) {
    for(int i = 0; i < 2000 && s.tickers(KIND_DAILY, tickers) == 1; i++) osaplat::sleep_ms(1);
  }
  const MarketCommit *c = s.commit();
  json head = {{"store", "daily"}, {"records", c->records}, {"heartbeat_us", c->heartbeat_us},
               {"last_bar_us", c->last_bar_us}, {"writer_pid", c->writer_pid}};
  std::cout << head.dump() << "\n";
  std::vector<Bar> out;
  for(auto &t : tickers) {
    if(read_retry(s, t, KIND_DAILY, since, out) != 0) { std::cerr << "osa_market: " << t << ": busy\n"; return 2; }
    size_t start = (bars && out.size() > bars) ? out.size() - bars : 0;
    json rows = json::array();
    for(size_t i = start; i < out.size(); i++) {
      const Bar &b = out[i];
      rows.push_back({ymd_str(b.t), b.o, b.h, b.l, b.c, b.v, b.final ? 1 : 0});
    }
    std::cout << json{{"t", t}, {"bars", rows}}.dump() << "\n";
  }
  return 0;
}

static int dump(const Paths &p, const std::string &ticker, const std::string &minute_day, int64_t since) {
  BarStore s;
  std::string err;
  bool m = !minute_day.empty();
  if(!s.open(m ? p.minute(minute_day) : p.daily(), m ? minute_day : "daily", false, err)) {
    std::cerr << "osa_market: " << err << "\n";
    return 1;
  }
  std::vector<Bar> out;
  if(read_retry(s, ticker, m ? KIND_MINUTE : KIND_DAILY, since, out) != 0) { std::cerr << "osa_market: busy\n"; return 2; }
  for(auto &b : out) {
    std::string t;
    if(m) {
      struct tm lt;
      osaplat::local_tm((time_t)b.t, lt);
      char buf[32];
      strftime(buf, sizeof(buf), "%Y-%m-%d %H:%M", &lt);
      t = buf;
    } else t = ymd_str(b.t);
    printf("%s %s o %.4f h %.4f l %.4f c %.4f v %.0f%s\n", ticker.c_str(), t.c_str(), b.o, b.h, b.l, b.c, b.v,
           b.final ? "" : " (provisional)");
  }
  return 0;
}

static int stats(const Paths &p) {
  auto show = [](const std::string &dir, const std::string &name) {
    BarStore s;
    std::string err;
    if(!s.open(dir, name, false, err)) { std::cout << name << ": none (" << err << ")\n"; return; }
    int64_t now = now_us();
    std::vector<std::string> t;
    for(int i = 0; i < 2000 && s.tickers(name == "daily" ? KIND_DAILY : KIND_MINUTE, t) == 1; i++) osaplat::sleep_ms(1);
    const MarketCommit *c = s.commit();      // after tickers(): a reopen (a gxrepl swap) maps a new one (11/13/2026)
    if(!c) { std::cout << name << ": the store could not be opened again\n"; return; }
    std::cout << name << ": " << c->records << " bars, " << t.size() << " tickers, " << c->upserts << " writes, writer pid "
              << c->writer_pid << ", beat " << (c->heartbeat_us ? (now - c->heartbeat_us) / 1000000 : -1)
              << " s ago, last bar " << (c->last_bar_us ? (now - c->last_bar_us) / 1000000 : -1) << " s ago\n";
  };
  show(p.daily(), "daily");
  show(p.minute(today_eastern()), today_eastern());
  return 0;
}

int main(int argc, char **argv) {
  osaplat::set_eastern_tz();
  std::string mode, data, var, ticker, minute_day, tickers_csv, tickers_file;
  size_t bars = 0;
  int64_t since = 0;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::string {
      size_t eq = a.find('=');
      if(eq != std::string::npos) return a.substr(eq + 1);
      return i + 1 < argc ? std::string(argv[++i]) : std::string();
    };
    std::string name = a.substr(0, a.find('='));
    if(name == "--follow" || name == "--once" || name == "--rebuild" || name == "--stats" || name == "--export")
      mode = name.substr(2);
    else if(name == "--dump") { mode = "dump"; ticker = val(); }
    else if(name == "--minute") minute_day = val();
    else if(name == "--since") since = ymd_int(val());
    else if(name == "--tickers") tickers_csv = val();
    else if(name == "--tickers-file") tickers_file = val();
    else if(name == "--bars") bars = (size_t)atol(val().c_str());
    else if(name == "--data") data = val();
    else if(name == "--var") var = val();
    else if(name == "--no-sync") BarStore::durable = false;
    else if(name == "-h" || name == "--help") mode = "help";
    else { std::cerr << "osa_market: unknown argument " << a << "\n"; return 64; }
  }
  Paths p;
  p.init(data, var);
  if(mode.empty() || mode == "help") {
    std::cout << "osa_market --follow | --once | --rebuild | --stats | --dump TICKER [--minute DAY] [--since YYYY-MM-DD]\n"
                 "           | --export [--tickers A,B | --tickers-file F] [--bars N] [--since YYYY-MM-DD]\n"
                 "           [--data DIR] [--var DIR] [--no-sync]\n";
    return mode.empty() ? 64 : 0;
  }
  if(mode == "stats") return stats(p);
  if(mode == "dump") return dump(p, ticker, minute_day, minute_day.empty() ? since : 0);
  if(mode == "export") {
    std::vector<std::string> t = split_list(tickers_csv);
    if(!tickers_file.empty()) {
      std::ifstream f(tickers_file);
      std::string line;
      while(std::getline(f, line)) for(auto &x : split_list(line)) t.push_back(x);
    }
    return export_daily(p, t, bars, since);
  }

  signal(SIGTERM, on_signal);
  signal(SIGINT, on_signal);
  Writer w;
  w.p = p;
  if(!w.lock()) return 3;
  if(mode == "rebuild") {
    std::error_code ec;
    fs::remove_all(p.daily(), ec);
    fs::remove_all(p.root + "/minute", ec);
    fs::remove(p.root + "/sources.json", ec);
  } else {
    w.load_state();
  }
  if(!w.open_daily()) return 1;
  if(mode == "once" || mode == "rebuild") {
    size_t n = w.catch_up(mode == "rebuild");
    w.close();
    std::cout << "stored " << n << " bars" << (w.bad_lines ? ", " + std::to_string(w.bad_lines) + " bad lines" : "") << "\n";
    return 0;
  }
  // --follow
  std::cerr << "osa_market: following " << p.feed << " into " << p.root << ", pid " << osaplat::pid() << "\n";
  osaplat::DirWatch watch;
  int64_t last_beat = 0, last_scan = 0;
  while(!g_stop) {
    std::error_code ec;
    fs::create_directories(p.feed, ec);
    watch.add(p.feed);
    for(auto &d : w.days(false)) {
      std::string dir = p.feed + "/" + d;
      if(fs::exists(dir)) watch.add(dir);
    }
    w.catch_up(false);
    int64_t now = now_us();
    if(now - last_beat > 5000000) { w.beat(); last_beat = now; }
    if(now - last_scan > 600000000) { w.prune(); last_scan = now; }
    watch.wait(1000);
  }
  w.close();
  std::cerr << "osa_market: stopped\n";
  return 0;
}
