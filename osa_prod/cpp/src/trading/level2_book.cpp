// SPDX-License-Identifier: GPL-3.0-or-later
// level2_book.cpp - the Level 2 readings for trading (level2_book.h)
#include "level2_book.h"

#include <algorithm>
#include <filesystem>
#include <cmath>
#include <fstream>
#include <set>

namespace fs = std::filesystem;

namespace osa {

std::string level2_day_path(const std::string &prod_data, const cal::Date &day) {
  return (fs::path(prod_data) / "var" / "level2" / (cal::iso(day) + ".jsonl")).string();
}

std::string level2_wanted_path(const std::string &prod_data, const cal::Date &day) {
  return (fs::path(prod_data) / "var" / "level2" / ("wanted_" + cal::iso(day) + ".json")).string();
}

std::string level2_wanted_flag_path(const std::string &prod_data) {
  return (fs::path(prod_data) / "var" / "level2" / "wanted_list.on").string();
}

bool level2_wanted_on(const std::string &prod_data) {
  std::error_code ec;
  return !prod_data.empty() && fs::exists(level2_wanted_flag_path(prod_data), ec);
}

static J read_wanted(const std::string &path) {
  J j;
  if(!read_json(path, j) || !j.is_object() || !j.contains("symbols") || !j["symbols"].is_object()) j = J{{"schema", "level2_wanted/1"}, {"symbols", J::object()}};
  return j;
}

bool level2_want(const std::string &prod_data, const cal::Date &day, const std::string &symbol, Ts now) {
  if(prod_data.empty() || symbol.empty()) return false;
  const std::string path = level2_wanted_path(prod_data, day);
  J j = read_wanted(path);
  J keep = J::object();
  for(auto it = j["symbols"].begin(); it != j["symbols"].end(); ++it)   // the old ones drop off
    if(it.value().is_number() && now - it.value().get<Ts>() <= kLevel2WantedKeepSec) keep[it.key()] = it.value();
  keep[symbol] = now;
  j["symbols"] = keep;
  std::error_code ec;
  fs::create_directories(fs::path(path).parent_path(), ec);
  return atomic_write(path, j.dump() + "\n");
}

std::vector<std::string> level2_wanted(const std::string &prod_data, const cal::Date &day, Ts now) {
  J j = read_wanted(level2_wanted_path(prod_data, day));
  std::vector<std::pair<Ts, std::string>> v;
  for(auto it = j["symbols"].begin(); it != j["symbols"].end(); ++it)
    if(it.value().is_number()) {
      Ts t = it.value().get<Ts>();
      if(t <= now && now - t <= kLevel2WantedKeepSec) v.push_back({t, it.key()});
    }
  std::sort(v.begin(), v.end(), [](const auto &a, const auto &b) { return a.first != b.first ? a.first > b.first : a.second < b.second; });
  std::vector<std::string> out;
  for(auto &p : v) out.push_back(p.second);
  return out;
}

void Level2File::set_path(const std::string &p) {
  if(p == path_) return;
  path_ = p;
  offset_ = 0;
  partial_.clear();
  reads_.clear();
}

void Level2File::refresh() {
  if(path_.empty()) return;
  std::error_code ec;
  auto size = static_cast<long long>(fs::file_size(path_, ec));
  if(ec) return;
  if(size < offset_) {   // a new file in its place: read it again
    offset_ = 0;
    partial_.clear();
    reads_.clear();
  }
  if(size == offset_) return;
  std::ifstream in(path_, std::ios::binary);
  if(!in) return;
  in.seekg(offset_);
  std::string chunk(static_cast<size_t>(size - offset_), '\0');
  in.read(&chunk[0], static_cast<std::streamsize>(chunk.size()));
  chunk.resize(static_cast<size_t>(in.gcount()));
  offset_ += static_cast<long long>(chunk.size());
  partial_ += chunk;
  size_t pos = 0, nl;
  while((nl = partial_.find('\n', pos)) != std::string::npos) {
    std::string line = partial_.substr(pos, nl - pos);
    pos = nl + 1;
    J j = J::parse(line, nullptr, false);
    if(!j.is_object() || !j.contains("symbol") || !j["symbol"].is_string() || !j.contains("t")) continue;
    BookRead b;
    b.t = j.value("t", Ts(0));
    b.full_book = j.value("full_book", std::string("unknown"));
    b.imbalance = j.value("imbalance", std::string("unknown"));
    b.spread = j.value("spread", std::string("unknown"));
    b.ratio = j.value("ratio", 0.0);
    b.near_ratio = j.value("near_ratio", 0.0);
    b.spread_pct = j.value("spread_pct", 0.0);
    b.wall_above = j.value("wall_above", false);
    b.wall_below = j.value("wall_below", false);
    b.known = j.value("book", std::string()) == "level2";
    if(!b.known) b.why = "no level 2 book";
    reads_[j["symbol"].get<std::string>()].push_back(b);
  }
  partial_.erase(0, pos);
}

BookRead Level2File::latest(const std::string &symbol, Ts now, int max_age_sec) {
  refresh();
  BookRead out;
  out.why = "no book read";
  auto it = reads_.find(symbol);
  if(it == reads_.end()) return out;
  const BookRead *best = nullptr;
  for(auto r = it->second.rbegin(); r != it->second.rend(); ++r)
    if(r->t <= now) {
      best = &*r;
      break;
    }
  if(!best) return out;
  out = *best;
  out.age_sec = static_cast<int>(now - best->t);
  if(out.known && out.age_sec > max_age_sec) {
    out.known = false;
    out.why = "stale: " + std::to_string(out.age_sec) + " s old";
  }
  return out;
}

FileLevel2Source::FileLevel2Source(std::string prod_data, const cal::Date &day, std::string record)
    : file_(level2_day_path(prod_data, day)), record_(std::move(record)), prod_data_(prod_data), day_(day) {
  if(record_.empty()) return;
  for(const J &r : read_jsonl(record_))
    if(r.value("type", "") == "level2" && r.contains("symbol") && r.contains("now"))
      seen_[r["symbol"].get<std::string>() + "|" + std::to_string(r["now"].get<Ts>()) + "|" + std::to_string(r.value("max_age_sec", 0))] =
          book_read_from_json(r.value("book", J()));
}

BookRead FileLevel2Source::get(const std::string &symbol, Ts now, int max_age_sec) {
  std::string key = symbol + "|" + std::to_string(now) + "|" + std::to_string(max_age_sec);
  auto it = seen_.find(key);
  if(it != seen_.end()) return it->second;
  BookRead b = file_.latest(symbol, now, max_age_sec);
  seen_[key] = b;
  if(!record_.empty())
    append_jsonl(record_, J{{"type", "level2"}, {"symbol", symbol}, {"now", now}, {"max_age_sec", max_age_sec}, {"book", book_read_json(b)}});
  return b;
}

void FileLevel2Source::want(const std::string &symbol, Ts now) {
  Ts minute = now - now % 60;
  auto it = wanted_.find(symbol);
  if(it != wanted_.end() && it->second == minute) return;
  wanted_[symbol] = minute;
  if(level2_wanted_on(prod_data_)) level2_want(prod_data_, day_, symbol, now);   // the setting read each time: no restart needed
}

BookRead FixedLevel2Source::get(const std::string &symbol, Ts, int) {
  auto it = m_.find(symbol);
  if(it != m_.end()) return it->second;
  BookRead b;
  b.why = "no book read";
  return b;
}

std::string level2_labeled_path(const std::string &prod_data, const cal::Date &day) {
  return (fs::path(prod_data) / "var" / "level2" / (cal::iso(day) + ".labeled.jsonl")).string();
}

int level2_label_day(const std::string &prod_data, const std::string &osa_data, const cal::Date &day, Level2LabelStats &st,
                     std::string &why) {
  std::vector<J> reads = read_jsonl(level2_day_path(prod_data, day));
  st = Level2LabelStats();
  st.reads = static_cast<int>(reads.size());
  if(reads.empty()) {
    why = "no Level 2 reads for " + cal::iso(day);
    return -1;
  }
  std::set<std::string> syms;
  for(const J &r : reads)
    if(r.contains("symbol") && r["symbol"].is_string()) syms.insert(r["symbol"].get<std::string>());
  std::string bars_path = (fs::path(osa_data) / "market" / "feed" / cal::iso(day) / "bars.jsonl").string();
  std::ifstream in(bars_path);
  if(!in) {
    why = "no bar feed file " + bars_path;
    return -1;
  }
  std::map<std::string, std::map<Ts, double>> closes;   // symbol -> minute start -> close
  std::string line;
  while(std::getline(in, line)) {
    if(line.find("\"k\": \"m\"") == std::string::npos && line.find("\"k\":\"m\"") == std::string::npos) continue;
    J b = J::parse(line, nullptr, false);
    if(!b.is_object() || !b.contains("s") || !b["s"].is_string()) continue;
    std::string s = b["s"].get<std::string>();
    if(!syms.count(s)) continue;
    closes[s][b.value("ts", Ts(0))] = b.value("c", 0.0);
  }
  // the close of the last whole minute (start + 60 <= at), when it is within max_gap of `at`
  auto close_at = [&](const std::map<Ts, double> &m, Ts at, Ts max_gap, double &out) {
    auto it = m.upper_bound(at - 60);
    if(it == m.begin()) return false;
    --it;
    if(at - (it->first + 60) > max_gap || it->second <= 0) return false;
    out = it->second;
    return true;
  };
  std::string text;
  for(J r : reads) {
    std::string s = r.value("symbol", std::string());
    Ts t = r.value("t", Ts(0));
    auto c = closes.find(s);
    double p0 = 0, p30 = 0, p60 = 0;
    if(c != closes.end() && t > 0 && close_at(c->second, t, 300, p0)) {
      r["px"] = p0;
      st.labeled++;
      if(close_at(c->second, t + 1800, 600, p30)) {
        r["px_30"] = p30;
        r["ret_30"] = std::round(100000 * (p30 / p0 - 1)) / 1000;
        st.with_30++;
      }
      if(close_at(c->second, t + 3600, 600, p60)) {
        r["px_60"] = p60;
        r["ret_60"] = std::round(100000 * (p60 / p0 - 1)) / 1000;
        st.with_60++;
      }
    }
    text += r.dump() + "\n";
  }
  if(!atomic_write(level2_labeled_path(prod_data, day), text, &why)) return -1;
  return static_cast<int>(reads.size());
}

}  // namespace osa
