// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_store.h"

#include <sys/stat.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <sstream>

#include "calendar.h"
#include "json_io.h"

namespace osa::market {

namespace fs = std::filesystem;

namespace {

long long ymd_int(const std::string &d) {   // 'YYYY-MM-DD' -> YYYYMMDD, 0 when not a date
  cal::Date x;
  if(d.size() < 10 || !cal::parse_date(d.substr(0, 10), x)) return 0;
  return x.y * 10000LL + x.m * 100LL + x.d;
}
std::string ymd_str(long long v) {
  char b[32];
  std::snprintf(b, sizeof(b), "%04d-%02d-%02d", static_cast<int>(v / 10000), static_cast<int>(v / 100 % 100), static_cast<int>(v % 100));
  return b;
}

double jnum(const J &j, const char *k) {
  auto it = j.find(k);
  return (it != j.end() && it->is_number()) ? it->get<double>() : std::numeric_limits<double>::quiet_NaN();
}

// one feed line as the store's writer reads it; false: not a bar of kind k
bool parse_bar(const std::string &line, const char *k, std::string &sym, StoreBar &b) {
  J j = J::parse(line, nullptr, false);
  if(j.is_discarded() || !j.is_object()) return false;
  if(j.value("k", std::string()) != k) return false;
  sym = j.value("s", std::string());
  b.o = jnum(j, "o");
  b.h = jnum(j, "h");
  b.l = jnum(j, "l");
  b.c = jnum(j, "c");
  b.v = jnum(j, "v");
  if(sym.empty() || sym.size() > 15 || !std::isfinite(b.o) || !std::isfinite(b.h) || !std::isfinite(b.l) || !std::isfinite(b.c))
    return false;
  if(!std::isfinite(b.v)) b.v = 0;
  b.final = j.value("f", 0) != 0;
  if(k[0] == 'd') {
    b.t = ymd_int(j.value("d", std::string()));
    return b.t != 0;
  }
  auto ts = j.find("ts");
  if(ts == j.end() || !ts->is_number()) return false;
  b.t = ts->get<long long>();
  return true;
}

// the store's upsert: a provisional bar never replaces a final one, else the later line wins
void upsert(StoreSeries &s, const StoreBar &b) {
  auto it = s.find(b.t);
  if(it != s.end() && it->second.final && !b.final) return;
  s[b.t] = b;
}

// every whole line of a feed file (a last line without its newline is still being written: left for next time); with
// needles, only the lines holding one of them (found in the whole file at once: most lines are never looked at)
template <class F>
void each_line(const std::string &path, const std::vector<std::string> &needles, F f) {
  std::string text;
  if(!read_text(path, text)) return;
  size_t end_all = text.rfind('\n');
  if(end_all == std::string::npos) return;
  text.resize(end_all + 1);
  size_t pos = 0;
  std::vector<size_t> next;   // each needle's next place at or after pos (asked again only when passed)
  for(const auto &n : needles) next.push_back(text.find(n));
  while(pos < text.size()) {
    size_t hit = pos;
    if(!needles.empty()) {
      hit = std::string::npos;
      for(size_t i = 0; i < needles.size(); i++) {
        if(next[i] != std::string::npos && next[i] < pos) next[i] = text.find(needles[i], pos);
        hit = std::min(hit, next[i]);
      }
      if(hit == std::string::npos) return;
    }
    size_t b = text.rfind('\n', hit == 0 ? 0 : hit - 1);
    b = (b == std::string::npos || hit == 0 || b < pos) ? pos : b + 1;
    size_t e = text.find('\n', hit);
    f(text.substr(b, e - b));
    pos = e + 1;
  }
}

bool has_kind(const std::string &line, char k) {
  char a[] = "\"k\": \"x\"", b[] = "\"k\":\"x\"";
  a[6] = k;
  b[5] = k;
  return line.find(a) != std::string::npos || line.find(b) != std::string::npos;
}

// the "ts" number of a line without parsing it all; false when there is none
bool quick_ts(const std::string &line, long long &ts) {
  size_t p = line.find("\"ts\":");
  if(p == std::string::npos) return false;
  const char *s = line.c_str() + p + 5;
  char *end = nullptr;
  ts = std::strtoll(s, &end, 10);
  return end != s;
}

std::string data_root(const std::string &data) {
  if(!data.empty()) return data;
  const char *e = std::getenv("OSA_DATA");
  if(e && *e) return e;
  const char *h = std::getenv("HOME");
  return std::string(h ? h : ".") + "/osa_data";
}

std::vector<std::string> split_list(const std::string &s) {
  std::vector<std::string> out;
  std::stringstream ss(s);
  std::string t;
  while(std::getline(ss, t, ',')) {
    while(!t.empty() && std::isspace(static_cast<unsigned char>(t.back()))) t.pop_back();
    size_t b = 0;
    while(b < t.size() && std::isspace(static_cast<unsigned char>(t[b]))) b++;
    if(b < t.size()) out.push_back(t.substr(b));
  }
  return out;
}

// the feed's beat: market/feed/writer.json, else the newest feed file's time
void beat_of(const std::string &data, long long &heartbeat_us, long long &last_bar_us, long long &pid) {
  J w;
  if(read_json(data + "/market/feed/writer.json", w) && w.is_object()) {
    heartbeat_us = w.value("heartbeat_us", 0LL);
    last_bar_us = w.value("last_bar_us", 0LL);
    pid = w.value("writer_pid", 0LL);
    return;
  }
  heartbeat_us = last_bar_us = pid = 0;
  for(const auto &d : store_days(data)) {
    struct stat st;
    if(::stat((data + "/market/feed/" + d + "/bars.jsonl").c_str(), &st) == 0)
      heartbeat_us = std::max(heartbeat_us, static_cast<long long>(st.st_mtime) * 1000000LL);
  }
  last_bar_us = heartbeat_us;
}

}  // namespace

std::vector<std::string> store_days(const std::string &data) {
  std::vector<std::string> out;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(data + "/market/feed", ec)) {
    std::string n = e.path().filename().string();
    if(e.is_directory() && ymd_int(n) && fs::exists(e.path() / "bars.jsonl")) out.push_back(n);
  }
  std::sort(out.begin(), out.end());
  return out;
}

std::map<std::string, StoreSeries> fold_daily(const std::string &data, const std::set<std::string> &tickers, long long since,
                                             long long &records) {
  std::map<std::string, StoreSeries> out;
  std::vector<std::string> quoted;
  for(const auto &t : tickers) quoted.push_back("\"" + t + "\"");
  for(const auto &day : store_days(data)) {
    if(since && ymd_int(day) < since) continue;   // a daily bar of day D is written on D or later
    each_line(data + "/market/feed/" + day + "/bars.jsonl", quoted, [&](const std::string &line) {
      if(!has_kind(line, 'd')) return;
      std::string sym;
      StoreBar b;
      if(!parse_bar(line, "d", sym, b)) return;
      if((!tickers.empty() && !tickers.count(sym)) || b.t < since) return;
      upsert(out[sym], b);
    });
  }
  records = 0;
  for(auto &kv : out) records += static_cast<long long>(kv.second.size());
  return out;
}

StoreSeries fold_minute(const std::string &data, const std::string &ticker, const std::string &day, bool &day_there) {
  StoreSeries out;
  day_there = false;
  cal::Date d;
  if(!cal::parse_date(day, d)) return out;
  long dn = cal::days_from_civil(d);
  Ts lo = cal::from_et(d, 0), hi = cal::from_et(cal::civil_from_days(dn + 1), 0);
  std::string last = cal::iso(cal::civil_from_days(dn + 10)), quoted = "\"" + ticker + "\"";
  std::vector<std::string> files;
  for(const auto &f : store_days(data))
    if(f >= day && f <= last) files.push_back(f);
  // the ticker's lines first; a day without them is looked for in every 5 minute line
  for(int pass = 0; pass < 2 && !day_there; pass++)
    for(const auto &f : files)
      each_line(data + "/market/feed/" + f + "/bars.jsonl", pass == 0 ? std::vector<std::string>{quoted} : std::vector<std::string>{},
                [&](const std::string &line) {
                  long long ts;
                  if(!has_kind(line, 'm') || !quick_ts(line, ts) || ts < lo || ts >= hi) return;
                  std::string sym;
                  StoreBar b;
                  if(!parse_bar(line, "m", sym, b)) return;
                  day_there = true;
                  if(pass == 0 && sym == ticker) upsert(out, b);
                });
  return out;
}

int osa_market_main(int argc, char **argv, std::ostream &out, std::ostream &err) {
  std::string mode, data, ticker, minute_day, tickers_csv, tickers_file;
  size_t bars = 0;
  long long since = 0;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::string {
      size_t eq = a.find('=');
      if(eq != std::string::npos) return a.substr(eq + 1);
      return i + 1 < argc ? std::string(argv[++i]) : std::string();
    };
    std::string name = a.substr(0, a.find('='));
    if(name == "--follow" || name == "--once" || name == "--rebuild" || name == "--stats" || name == "--export") mode = name.substr(2);
    else if(name == "--dump") {
      mode = "dump";
      ticker = val();
    } else if(name == "--minute") minute_day = val();
    else if(name == "--since") since = ymd_int(val());
    else if(name == "--tickers") tickers_csv = val();
    else if(name == "--tickers-file") tickers_file = val();
    else if(name == "--bars") bars = static_cast<size_t>(std::atol(val().c_str()));
    else if(name == "--data") data = val();
    else if(name == "--var") val();   // the store's folder: osa_prod keeps no store
    else if(name == "--no-sync") {
    } else if(name == "-h" || name == "--help") mode = "help";
    else {
      err << "osa_market: unknown argument " << a << "\n";
      return 64;
    }
  }
  data = data_root(data);
  if(mode.empty() || mode == "help") {
    out << "osa_market --dump TICKER [--minute DAY] [--since YYYY-MM-DD]\n"
           "           | --export [--tickers A,B | --tickers-file F] [--bars N] [--since YYYY-MM-DD]\n"
           "           [--data DIR]\n"
           "osa_prod's reader of the market feed files (market/feed/<day>/bars.jsonl), osa_market's read modes\n";
    return mode.empty() ? 64 : 0;
  }
  if(mode != "export" && mode != "dump") {
    err << "osa_market: --" << mode << " is gone: osa_prod keeps no bar store (the market feed writes market/feed, docs/market_data.md)\n";
    return 2;
  }
  if(store_days(data).empty()) {
    err << "osa_market: no store in " << data << "/market/feed\n";
    return 1;
  }
  if(mode == "export") {
    std::vector<std::string> t = split_list(tickers_csv);
    if(!tickers_file.empty()) {
      std::ifstream f(tickers_file);
      std::string line;
      while(std::getline(f, line))
        for(auto &x : split_list(line)) t.push_back(x);
    }
    long long records = 0;
    auto all = fold_daily(data, std::set<std::string>(t.begin(), t.end()), since, records);
    if(t.empty())
      for(auto &kv : all) t.push_back(kv.first);
    long long hb = 0, lb = 0, pid = 0;
    beat_of(data, hb, lb, pid);
    J head = {{"store", "daily"}, {"records", records}, {"heartbeat_us", hb}, {"last_bar_us", lb}, {"writer_pid", pid}};
    out << head.dump() << "\n";
    for(auto &tk : t) {
      std::vector<StoreBar> rows;
      for(auto &kv : all[tk]) rows.push_back(kv.second);
      size_t start = (bars && rows.size() > bars) ? rows.size() - bars : 0;
      J a = J::array();
      for(size_t i = start; i < rows.size(); i++) {
        const StoreBar &b = rows[i];
        a.push_back({ymd_str(b.t), b.o, b.h, b.l, b.c, b.v, b.final ? 1 : 0});
      }
      out << J{{"t", tk}, {"bars", a}}.dump() << "\n";
    }
    return 0;
  }
  // dump
  StoreSeries s;
  bool m = !minute_day.empty();
  if(m) {
    bool there = false;
    s = fold_minute(data, ticker, minute_day, there);
    if(!there) {
      err << "osa_market: no store in " << data << "/var/osa_market/minute/" << minute_day << "\n";
      return 1;
    }
  } else {
    long long records = 0;
    s = fold_daily(data, {ticker}, since, records)[ticker];
  }
  char buf[256];
  for(auto &kv : s) {
    const StoreBar &b = kv.second;
    std::string t;
    if(m) {
      cal::EtTime et = cal::to_et(static_cast<Ts>(b.t));
      t = cal::iso(et.date) + " " + cal::hhmm(et.minute);
    } else t = ymd_str(b.t);
    std::snprintf(buf, sizeof(buf), " o %.4f h %.4f l %.4f c %.4f v %.0f%s\n", b.o, b.h, b.l, b.c, b.v, b.final ? "" : " (provisional)");
    out << ticker << " " << t << buf;
  }
  return 0;
}

}  // namespace osa::market
