// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_feed.h"
#include "market_sip_cache.h"

#include <fcntl.h>
#include <unistd.h>

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <cmath>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <sstream>

#include "json_io.h"
#include "market_fetch.h"

namespace osa::market {

namespace fs = std::filesystem;

namespace {
std::string upper(std::string s) {
  for(auto &c : s) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
  return s;
}
std::string strip(const std::string &s) {
  size_t a = 0, b = s.size();
  while(a < b && std::isspace(static_cast<unsigned char>(s[a]))) a++;
  while(b > a && std::isspace(static_cast<unsigned char>(s[b - 1]))) b--;
  return s.substr(a, b - a);
}
}  // namespace

// a CSV as pandas reads what the feed needs (quoted fields, "" inside quotes, \r ignored, blank lines skipped)
std::vector<std::vector<std::string>> csv_rows(const std::string &text) {
  std::vector<std::vector<std::string>> out;
  std::vector<std::string> rec;
  std::string f;
  bool q = false, any = false;
  for(size_t i = 0; i < text.size(); i++) {
    char ch = text[i];
    if(q) {
      if(ch == '"') {
        if(i + 1 < text.size() && text[i + 1] == '"') {
          f += '"';
          i++;
        } else {
          q = false;
        }
      } else {
        f += ch;
      }
      continue;
    }
    if(ch == '"') { q = true; any = true; }
    else if(ch == ',') { rec.push_back(f); f.clear(); any = true; }
    else if(ch == '\r') {}
    else if(ch == '\n') {
      rec.push_back(f);
      f.clear();
      if(!(rec.size() == 1 && rec[0].empty())) out.push_back(rec);
      rec.clear();
      any = false;
    } else { f += ch; any = true; }
  }
  if(any || !f.empty() || !rec.empty()) {
    rec.push_back(f);
    out.push_back(rec);
  }
  return out;
}

std::vector<std::string> csv_tickers(const std::string &path, bool &ok) {
  std::vector<std::string> out;
  ok = false;
  std::string text;
  if(!read_text(path, text)) return out;
  if(text.size() >= 3 && static_cast<unsigned char>(text[0]) == 0xef && static_cast<unsigned char>(text[1]) == 0xbb &&
     static_cast<unsigned char>(text[2]) == 0xbf)
    text.erase(0, 3);
  auto rows = csv_rows(text);
  if(rows.empty()) return out;
  long col = -1;
  for(size_t i = 0; i < rows[0].size(); i++)
    if(rows[0][i] == "Ticker") col = static_cast<long>(i);
  if(col < 0) return out;
  ok = true;
  for(size_t r = 1; r < rows.size(); r++) {
    std::string v = static_cast<size_t>(col) < rows[r].size() ? rows[r][static_cast<size_t>(col)] : "";
    v = upper(strip(v.empty() ? std::string("nan") : v));
    if(!v.empty()) out.push_back(v);
  }
  return out;
}

FeedSymbols feed_symbols(const std::string &in_root, const std::vector<std::string> &extra, const std::vector<std::string> &index,
                         const std::vector<std::string> &hold) {
  FeedSymbols fs_;
  std::vector<std::string> all;
  std::string reports = in_root + "/screeners/sip/reports/";
  bool ok;
  for(const char *name : {"sip_candidates.csv", "sip_movers_pre.csv", "sip_movers_regular.csv", "sip_movers_post.csv"}) {
    auto t = csv_tickers(reports + name, ok);
    if(std::string(name) == "sip_candidates.csv")
      for(auto &c : t)
        if(valid_symbol(c)) fs_.candidates.insert(c);
    all.insert(all.end(), t.begin(), t.end());
  }
  std::string text;
  if(read_text(in_root + "/market/inputs/extra_symbols.txt", text))
    for(auto &w : list_words(text)) all.push_back(w);
  for(auto &s : extra) all.push_back(upper(strip(s)));
  for(auto &s : hold) all.push_back(upper(strip(s)));
  all = keep_valid(all, fs_.dropped);
  std::vector<std::string> ix = keep_valid(index, fs_.dropped);
  std::set<std::string> seen;
  for(auto &s : all)
    if(seen.insert(s).second) fs_.symbols.push_back(s);
  for(auto &s : ix)
    if(!seen.count(s) && fs_.index_only.insert(s).second) fs_.symbols.push_back(s);
  return fs_;
}

std::vector<std::string> read_hold_symbols(const std::string &path) {
  std::vector<std::string> out;
  std::string text;
  if(path.empty() || !read_text(path, text)) return out;
  OJ j = OJ::parse(text, nullptr, false);
  if(!j.is_object() || !j.contains("schema") || (j["schema"] != "hold_symbols/1" && j["schema"] != "day_symbols/1" && j["schema"] != "news_symbols/1") ||
     !j.contains("symbols") || !j["symbols"].is_array())
    return out;
  for(auto &x : j["symbols"])
    if(x.is_string()) out.push_back(x.get<std::string>());
  return out;
}

std::string daily_line(const std::string &sym, const RawBar &b, bool final) {
  OJ x = OJ::object();
  x["k"] = "d";
  x["s"] = sym;
  x["d"] = day_iso(b.day);
  x["o"] = b.o;
  x["h"] = b.h;
  x["l"] = b.l;
  x["c"] = b.c;
  x["v"] = std::isnan(b.v) ? 0.0 : b.v;
  x["f"] = final ? 1 : 0;
  return py_dumps(x);
}

std::string minute_line(const std::string &sym, const RawBar &b, bool final) {
  OJ x = OJ::object();
  x["k"] = "m";
  x["s"] = sym;
  x["ts"] = static_cast<long long>(b.t);
  x["o"] = b.o;
  x["h"] = b.h;
  x["l"] = b.l;
  x["c"] = b.c;
  x["v"] = std::isnan(b.v) ? 0.0 : b.v;
  x["f"] = final ? 1 : 0;
  return py_dumps(x);
}

std::string state_text(const std::map<std::string, std::string> &backfilled) {
  OJ b = OJ::object();
  for(auto &kv : backfilled) b[kv.first] = kv.second;   // std::map: sorted, as sort_keys=True
  OJ s = OJ::object();
  s["backfilled"] = b;
  return py_dumps(s, 1) + "\n";
}

// ---- the 1 minute cache
namespace {
std::string cache_path(const std::string &out_root, const std::string &day, const std::string &sym) {
  return out_root + "/var/osa_sip/cache/bars1m/" + day.substr(0, 10) + "/" + upper(sym) + ".json";
}
}  // namespace

std::vector<OJ> cache_rows(const std::string &out_root, const std::string &day, const std::string &sym) {
  std::vector<OJ> out;
  std::string text;
  if(!read_text(cache_path(out_root, day, sym), text)) return out;
  OJ j = OJ::parse(text, nullptr, false);
  if(j.is_discarded() || !j.is_array()) return out;
  for(auto &r : j) out.push_back(r);
  return out;
}

long long cache_put(const std::string &out_root, const std::string &day, const std::string &sym, const std::vector<OJ> &records) {
  if(records.empty()) return 0;
  std::map<std::string, OJ> merged;
  for(auto &r : cache_rows(out_root, day, sym)) {
    if(!r.is_object() || !r.contains("t") || !r["t"].is_string() || r["t"].get<std::string>().empty()) continue;
    merged[r["t"].get<std::string>()] = r;
  }
  for(const auto &b : records) {
    if(!b.is_object() || !b.contains("t") || !b["t"].is_string() || b["t"].get<std::string>().empty()) continue;
    OJ row = OJ::object();
    for(const char *k : {"t", "o", "h", "l", "c", "v", "vw"}) row[k] = b.contains(k) ? b[k] : OJ();
    merged[b["t"].get<std::string>()] = row;
  }
  OJ rows = OJ::array();
  for(auto &kv : merged) rows.push_back(kv.second);
  // a file whose bytes would not change is not rewritten: readers judge freshness by the mtime, and a rewrite of
  // the same rows would make an old file look fresh
  std::string path = cache_path(out_root, day, sym), text = py_dumps(rows), had;
  if(read_text(path, had) && had == text) return static_cast<long long>(rows.size());
  if(!atomic_write(path, text)) return 0;
  return static_cast<long long>(rows.size());
}

std::vector<std::string> cache_prune(const std::string &out_root, int keep_days, const std::string &rel) {
  std::vector<std::string> gone, days;
  std::error_code ec;
  fs::path root = out_root + "/" + rel;
  for(const auto &e : fs::directory_iterator(root, ec))
    if(e.is_directory()) days.push_back(e.path().filename().string());
  std::sort(days.begin(), days.end());
  if(keep_days > 0 && static_cast<int>(days.size()) > keep_days)
    for(size_t i = 0; i + static_cast<size_t>(keep_days) < days.size(); i++) {
      fs::remove_all(root / days[i], ec);
      gone.push_back(days[i]);
    }
  return gone;
}

OJ FeedReport::json() const {
  OJ o = OJ::object();
  o["symbols"] = symbols;
  if(hold) o["hold"] = hold;
  o["backfill"] = backfill;
  o["recent"] = recent;
  o["minutes"] = minutes;
  o["cached"] = cached;
  if(mtf || htf) {
    o["mtf"] = mtf;
    o["htf"] = htf;
  }
  if(dropped) o["dropped"] = dropped;
  o["requests"] = requests;
  o["failed"] = failed;
  if(!error.empty()) o["error"] = error;
  return o;
}

// ---- the feed
Feed::Feed(const std::string &out_root, const std::string &in_root, const FeedConfig &cfg) : out_(out_root), in_(in_root), cfg_(cfg) {
  J s;
  if(read_json(out_ + "/market/feed/state.json", s) && s.is_object() && s.contains("backfilled") && s["backfilled"].is_object())
    for(auto it = s["backfilled"].begin(); it != s["backfilled"].end(); ++it)
      if(it->is_string()) backfilled_[it.key()] = it->get<std::string>();
  J w;
  if(read_json(out_ + "/market/feed/writer.json", w) && w.is_object() && w.contains("last_bar_us") && w["last_bar_us"].is_number_integer())
    last_bar_us_ = w["last_bar_us"].get<long long>();
}

// the end of a poll: the day folders of var/osa_market/minute that have 5 minute bars (OTT asks osa_market --dump only
// for a day whose folder is there) and market/feed/writer.json, the writer's beat (osa_market --export's heartbeat_us)
void Feed::beat(Ts now) {
  std::error_code ec;
  for(long d : minute_days_) fs::create_directories(out_ + "/var/osa_market/minute/" + day_iso(d), ec);
  minute_days_.clear();
  long long us = static_cast<long long>(now) * 1000000LL;
  if(appended_) last_bar_us_ = us;
  appended_ = false;
  OJ w = OJ::object();
  w["heartbeat_us"] = us;
  w["last_bar_us"] = last_bar_us_;
  w["writer_pid"] = static_cast<long long>(::getpid());
  atomic_write(out_ + "/market/feed/writer.json", w.dump() + "\n");
}

// a restart reads the day file back, so a bar is not written again unless it changed (the old OSA wrote every bar again
// after a restart). A131: each day file is whole on its own (readers read only the newest day file): on a new day the
// bars written into the earlier day's file are forgotten, so the new file gets the daily history and the earlier days'
// 5 minute bars again (the backfill of the new day writes every symbol's history, the day's first poll the 5 minute bars)
void Feed::load_day(long day) {
  if(loaded_day_ == day) return;
  loaded_day_ = day;
  written_d_.clear();
  written_m_.clear();
  std::ifstream in(out_ + "/market/feed/" + day_iso(day) + "/bars.jsonl");
  std::string line;
  while(std::getline(in, line)) {
    J x = J::parse(line, nullptr, false);
    if(x.is_discarded() || !x.is_object() || !x.contains("k") || !x.contains("s")) continue;
    auto vals = [&]() {
      std::vector<double> v;
      for(const char *k : {"o", "h", "l", "c", "v", "f"}) v.push_back(x.contains(k) && x[k].is_number() ? x[k].get<double>() : NAN);
      return v;
    };
    std::string k = x["k"].is_string() ? x["k"].get<std::string>() : "";
    if(k == "d" && x.contains("d") && x["d"].is_string()) written_d_[{x["s"].get<std::string>(), x["d"].get<std::string>()}] = vals();
    else if(k == "m" && x.contains("ts") && x["ts"].is_number()) written_m_[{x["s"].get<std::string>(), x["ts"].get<Ts>()}] = vals();
  }
}

bool Feed::append(long day, const std::vector<std::string> &lines) {
  if(lines.empty()) return true;
  std::string text;
  for(auto &l : lines) text += l + "\n";
  std::string dir = out_ + "/market/feed/" + day_iso(day);
  std::error_code ec;
  fs::create_directories(dir, ec);
  // whole lines in one O_APPEND write: a reader never sees half a bar (the file is append-only, read while written)
  int fd = ::open((dir + "/bars.jsonl").c_str(), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
  const char *p = text.data();
  size_t left = text.size();
  int err = fd < 0 ? errno : 0;
  while(fd >= 0 && left > 0) {
    ssize_t w = ::write(fd, p, left);
    if(w < 0 && errno == EINTR) continue;
    if(w <= 0) {
      err = w < 0 ? errno : ENOSPC;
      break;
    }
    p += w;
    left -= static_cast<size_t>(w);
  }
  if(fd >= 0 && left > 0 && left < text.size() && ::write(fd, "\n", 1) < 0) err = errno;   // end the half line: the next one is whole
  if(fd >= 0 && ::close(fd) != 0 && left == 0) {
    err = errno;
    left = 1;
  }
  if(left == 0) {
    appended_ = true;
    return true;
  }
  // A436: the bars were remembered as written and never sent again. The file is read back at the next poll, so what it
  // lacks is fetched and written then: the day's history too
  write_error_ = "bars not written to " + dir + "/bars.jsonl: " + std::strerror(err);
  loaded_day_ = minutes_day_ = -1;
  backfilled_.clear();
  return false;
}

int Feed::write_daily(const BarSet &bars, long today) {
  std::vector<std::string> lines;
  for(auto &kv : bars)
    for(auto &b : kv.second) {
      if(std::isnan(b.o) || std::isnan(b.h) || std::isnan(b.l) || std::isnan(b.c)) continue;
      bool final = b.day < today;
      std::vector<double> vals = {b.o, b.h, b.l, b.c, std::isnan(b.v) ? 0.0 : b.v, final ? 1.0 : 0.0};
      auto key = std::make_pair(kv.first, day_iso(b.day));
      auto it = written_d_.find(key);
      if(it != written_d_.end() && it->second == vals) continue;
      written_d_[key] = vals;
      lines.push_back(daily_line(kv.first, b, final));
    }
  return append(today, lines) ? static_cast<int>(lines.size()) : 0;
}

int Feed::write_minutes(const std::string &sym, const std::vector<RawBar> &five, Ts now, std::vector<std::string> &lines) {
  int n = 0;
  for(auto &b : five) {
    if(std::isnan(b.o) || std::isnan(b.h) || std::isnan(b.l) || std::isnan(b.c)) continue;
    bool final = b.t + 300 <= now;
    std::vector<double> vals = {b.o, b.h, b.l, b.c, std::isnan(b.v) ? 0.0 : b.v, final ? 1.0 : 0.0};
    auto key = std::make_pair(sym, b.t);
    auto it = written_m_.find(key);
    if(it != written_m_.end() && it->second == vals) continue;
    written_m_[key] = vals;
    minute_days_.insert(et_day(b.t));
    lines.push_back(minute_line(sym, b, final));
    n++;
  }
  return n;
}

void Feed::save_state() { atomic_write(out_ + "/market/feed/state.json", state_text(backfilled_)); }

std::vector<MinuteGroup> minute_groups(const std::vector<std::pair<std::string, Ts>> &lasts, Ts now) {
  std::vector<MinuteGroup> all(3), out;
  for(const auto &x : lasts) {
    Ts age = now - x.second;
    MinuteGroup &g = all[age <= 15 * 60 ? 0 : age <= 2 * 3600 ? 1 : 2];
    g.start = g.symbols.empty() ? x.second : std::min(g.start, x.second);
    g.symbols.push_back(x.first);
  }
  for(auto &g : all)
    if(!g.symbols.empty()) out.push_back(std::move(g));
  return out;
}

FeedReport Feed::poll(news::Fetcher &f, Ts now, const std::vector<std::string> &extra) {
  FeedReport rep;
  long today = today_et(now);
  std::string tday = day_iso(today);
  load_day(today);
  write_error_.clear();
  std::vector<std::string> hold = read_hold_symbols(hold_file_);
  for(auto &s : read_hold_symbols(day_file_)) hold.push_back(s);   // A123: the day cores' held / working symbols
  for(const std::string &f : more_files_)   // A210: the ai group manager's files
    for(auto &s : read_hold_symbols(f)) hold.push_back(s);
  FeedSymbols fsy = feed_symbols(in_, extra, cfg_.index_symbols, hold);
  rep.symbols = static_cast<int>(fsy.symbols.size());
  rep.hold = static_cast<int>(hold.size());
  rep.dropped = static_cast<int>(fsy.dropped.size());
  auto note = [&](const BarsResult &r) {
    rep.tally.add(r);
    rep.requests += r.requests;
    rep.failed += r.failed;
    if(!r.error.empty()) rep.error = r.error;
  };

  // today's 1 minute bars first (medium c): after a restart (or a failed write, A436) the same poll also fetches the
  // daily history and the earlier days' 5 minute bars of every symbol, which took long enough that the cores' current
  // bars came late and their exit checks waited. The order in the day file does not matter (readers key by bar).
  Ts open4 = cal::from_et(cal::civil_from_days(today), 240);
  if(now > open4) {
    std::vector<std::pair<std::string, Ts>> lasts;
    for(auto &s : fsy.symbols) {
      auto rows = cache_rows(out_, tday, s);
      Ts last = open4;
      if(!rows.empty() && rows.back().contains("t") && rows.back()["t"].is_string()) {
        std::vector<RawBar> lb = to_bars({rows.back()}, Frame::Minute, 0, 1440);
        if(!lb.empty()) last = std::max(open4, lb.back().t);   // the last cached minute again (it may have been partial)
      }
      lasts.push_back({s, last});
    }
    std::vector<std::string> lines;
    for(const MinuteGroup &g : minute_groups(lasts, now)) {
      BarsQuery q;
      q.now = now;
      q.symbols = g.symbols;
      q.timeframe = "1Min";
      q.start = g.start;
      BarsResult r = fetch_bars(f, cfg_.bars_chain, q);
      note(r);
      for(auto &kv : r.bars) {
        std::vector<OJ> recs;
        for(auto &b : kv.second)
          if(b.day == today) recs.push_back(b.rec);
        if(cache_put(out_, tday, kv.first, recs) > 0) rep.cached++;
      }
    }
    for(auto &s : fsy.symbols) {
      std::vector<RawBar> m1 = to_bars(cache_rows(out_, tday, s), Frame::Minute, 240, 1200);
      if(m1.empty()) continue;
      rep.minutes += write_minutes(s, aggregate(m1, 300), now, lines);
    }
    append(today, lines);
  }
  // daily history, once a day per symbol (groups of 200, the state saved after each)
  std::vector<std::string> todo;
  for(auto &s : fsy.symbols) {
    auto it = backfilled_.find(s);
    if(it == backfilled_.end() || it->second != tday) todo.push_back(s);
  }
  long first_hist = period_first_day(cfg_.history_period, now);
  for(size_t i = 0; i < todo.size() && first_hist >= 0; i += 200) {
    BarsQuery q;
    q.now = now;
    q.symbols.assign(todo.begin() + static_cast<long>(i), todo.begin() + static_cast<long>(std::min(todo.size(), i + 200)));
    q.timeframe = "1Day";
    q.frame = Frame::Daily;
    q.start = cal::from_et(cal::civil_from_days(first_hist), 0);
    BarsResult r = fetch_bars(f, cfg_.bars_chain, q);
    note(r);
    rep.backfill += write_daily(r.bars, today);
    if(!write_error_.empty()) break;
    for(auto &kv : r.bars) backfilled_[kv.first] = tday;
    save_state();
  }

  // the last recent_days of daily bars
  for(size_t i = 0; i < fsy.symbols.size(); i += 200) {
    BarsQuery q;
    q.now = now;
    q.symbols.assign(fsy.symbols.begin() + static_cast<long>(i), fsy.symbols.begin() + static_cast<long>(std::min(fsy.symbols.size(), i + 200)));
    q.timeframe = "1Day";
    q.frame = Frame::Daily;
    q.start = cal::from_et(cal::civil_from_days(today - cfg_.recent_days), 0);
    BarsResult r = fetch_bars(f, cfg_.bars_chain, q);
    note(r);
    rep.recent += write_daily(r.bars, today);
  }

  // minutes: the earlier days' 5 minute bars on the day's first poll; today's 1 minute bars into the cache, their 5
  // minute sums into the feed
  bool first_of_day = minutes_day_ != today;
  if(first_of_day) {
    Ts cut = now - 10 * 86400;
    for(auto it = written_m_.begin(); it != written_m_.end();)
      it = it->first.second < cut ? written_m_.erase(it) : std::next(it);
    long d0 = period_first_day(cfg_.prior_period, now);
    if(d0 >= 0 && d0 < today) {
      BarsQuery q;
    q.now = now;
      q.symbols = fsy.symbols;
      q.timeframe = "5Min";
      q.start = cal::from_et(cal::civil_from_days(d0), 240);
      q.end = cal::from_et(cal::civil_from_days(today), 240) - 1;
      BarsResult r = fetch_bars(f, cfg_.bars_chain, q);
      note(r);
      std::vector<std::string> lines;
      for(auto &kv : r.bars) rep.minutes += write_minutes(kv.first, kv.second, now, lines);
      append(today, lines);
    }
  }
  // the trader's prior-days and higher-timeframe caches of the listed symbols (OTT reads them)
  if(cfg_.sip_cache) {
    std::vector<std::string> listed;
    // D51: the SIP candidates only by default (sip_cache_symbols "candidates"); "listed": every listed symbol
    for(auto &s : fsy.symbols)
      if(!fsy.index_only.count(s) && (cfg_.sip_cache_symbols == "listed" || fsy.candidates.count(s))) listed.push_back(s);
    SipCacheReport sc = sip_cache_poll(f, cfg_.bars_chain, out_, listed, now, cfg_.htf_refresh_sec);
    rep.mtf = sc.mtf;
    rep.htf = sc.htf;
    rep.requests += sc.requests;
    rep.failed += sc.failed;
    if(!sc.error.empty()) rep.error = sc.error;
  }
  if(first_of_day) {
    if(write_error_.empty()) minutes_day_ = today;
    for(const char *sub : {"var/osa_sip/cache/bars1m", "var/osa_sip/cache/mtf", "var/osa_sip/cache/htf", "var/osa_market/minute"})
      cache_prune(out_, cfg_.bars1m_keep_days, sub);
  }
  if(!write_error_.empty()) {
    rep.failed++;
    rep.error = write_error_;
  }
  beat(now);
  return rep;
}

}  // namespace osa::market
