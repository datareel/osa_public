// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_bars.h"

#include <algorithm>
#include <cctype>
#include <ctime>
#include <regex>
#include <set>

namespace osa::market {

bool valid_symbol(const std::string &s) {
  if(s.empty() || s.size() > 10 || !std::isalnum(static_cast<unsigned char>(s[0]))) return false;
  for(unsigned char c : s)
    if(!(std::isdigit(c) || (c >= 'A' && c <= 'Z') || c == '.' || c == '-')) return false;
  return true;
}

std::vector<std::string> list_words(const std::string &text) {
  std::vector<std::string> out;
  std::string w;
  bool comment = false;
  auto flush = [&]() {
    if(!w.empty()) out.push_back(w);
    w.clear();
  };
  for(char ch : text) {
    if(ch == '\n' || ch == '\r') { flush(); comment = false; continue; }
    if(comment) continue;
    if(ch == '#') { flush(); comment = true; continue; }
    if(std::isspace(static_cast<unsigned char>(ch)) || ch == ',') { flush(); continue; }
    w += static_cast<char>(std::toupper(static_cast<unsigned char>(ch)));
  }
  flush();
  return out;
}

std::vector<std::string> keep_valid(const std::vector<std::string> &in, std::vector<std::string> &dropped) {
  std::vector<std::string> out;
  std::set<std::string> seen(dropped.begin(), dropped.end());
  for(const auto &s : in) {
    if(valid_symbol(s)) out.push_back(s);
    else if(seen.insert(s).second) dropped.push_back(s);
  }
  return out;
}

std::string api_symbol(const std::string &s) {
  static const std::regex bad("[\\^=/]"), foreign("\\.[A-Z]{1,3}$");
  if(s.empty() || s.size() > 10 || std::regex_search(s, bad) || std::regex_search(s, foreign)) return "";
  std::string o = s;
  for(auto &c : o) {
    if(c == '-') c = '.';
    c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
    if(!std::isalnum(static_cast<unsigned char>(c)) && c != '.') return "";
  }
  return o;
}

bool parse_bars_page(const std::string &body, std::map<std::string, std::vector<OJ>> &raw, std::string &next, std::string &why) {
  next.clear();
  OJ doc = OJ::parse(body, nullptr, false);
  if(doc.is_discarded() || !doc.is_object()) {
    why = "not a JSON object";
    return false;
  }
  if(!doc.contains("bars")) {
    why = "no bars in the answer";
    return false;
  }
  if(doc["bars"].is_object())
    for(auto it = doc["bars"].begin(); it != doc["bars"].end(); ++it)
      if(it->is_array())
        for(auto &r : *it) raw[it.key()].push_back(r);
  if(doc.contains("next_page_token") && doc["next_page_token"].is_string()) next = doc["next_page_token"].get<std::string>();
  return true;
}

namespace {
bool parse_t(const std::string &s, Ts &out) {
  struct tm tm {};
  if(!strptime(s.c_str(), "%Y-%m-%dT%H:%M:%S", &tm)) return false;
  out = static_cast<Ts>(timegm(&tm));
  return true;
}
double num(const OJ &r, const char *k, double dflt) { return r.contains(k) && r[k].is_number() ? r[k].get<double>() : dflt; }
}  // namespace

long et_day(Ts t) { return cal::days_from_civil(cal::to_et(t).date); }
std::string day_iso(long day) { return cal::iso(cal::civil_from_days(day)); }
long today_et(Ts now) { return et_day(now); }

std::string iso_utc(Ts t) {
  time_t x = static_cast<time_t>(t);
  struct tm g {};
  gmtime_r(&x, &g);
  char b[32];
  strftime(b, sizeof(b), "%Y-%m-%dT%H:%M:%SZ", &g);
  return b;
}

long period_first_day(const std::string &period, Ts now) {
  long today = today_et(now);
  cal::Date td = cal::civil_from_days(today);
  if(period == "ytd") return cal::days_from_civil(cal::Date{td.y, 1, 1});
  static const std::regex re("^(\\d+)(d|wk|mo|y)$");
  std::smatch mt;
  if(!std::regex_match(period, mt, re)) return -1;
  int n = std::stoi(mt[1]);
  std::string unit = mt[2];
  if(unit == "d") {
    long d = today;
    int got = 0;
    while(true) {
      if(cal::is_trading_day(cal::civil_from_days(d)) && ++got >= n) return d;
      d--;
    }
  }
  if(unit == "wk") return today - 7L * n;
  int months = unit == "mo" ? n : 12 * n;
  int total = td.y * 12 + (td.m - 1) - months, ny = total / 12, nm = total % 12 + 1;
  static const int mdays[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
  int lim = mdays[nm - 1] + ((nm == 2 && ((ny % 4 == 0 && ny % 100 != 0) || ny % 400 == 0)) ? 1 : 0);
  return cal::days_from_civil(cal::Date{ny, nm, std::min(td.d, lim)}) - 1;   // DateOffset(months) - 1 day
}

std::vector<RawBar> to_bars(const std::vector<OJ> &records, Frame f, int lo, int hi, bool volume_int) {
  std::map<Ts, RawBar> keyed;   // dedup keep last, sorted
  for(const auto &r : records) {
    if(!r.is_object() || !r.contains("t") || !r["t"].is_string()) continue;
    RawBar b;
    if(!parse_t(r["t"].get<std::string>(), b.t)) continue;
    b.o = num(r, "o", 0.0);
    b.h = num(r, "h", 0.0);
    b.l = num(r, "l", 0.0);
    b.c = num(r, "c", 0.0);
    double v = num(r, "v", 0.0);
    b.v = volume_int ? static_cast<double>(static_cast<long long>(v)) : v;
    b.day = et_day(b.t);
    b.rec = r;
    if(f == Frame::Daily) {
      keyed[b.day] = b;
      continue;
    }
    cal::EtTime et = cal::to_et(b.t);
    int m = et.minute;
    // A276: a window that ends at the regular close (960) ends at the day's close (13:00 on an early close day)
    int end = hi == 960 ? cal::close_minute(et.date) : hi;
    if(m >= lo && m < end) keyed[b.t] = b;
  }
  std::vector<RawBar> out;
  out.reserve(keyed.size());
  for(auto &kv : keyed) out.push_back(std::move(kv.second));
  return out;
}

std::vector<RawBar> aggregate(const std::vector<RawBar> &in, int step_sec) {
  std::vector<RawBar> out;
  for(const auto &b : in) {
    Ts bt = b.t - ((b.t % step_sec) + step_sec) % step_sec;
    if(!out.empty() && out.back().t == bt) {
      RawBar &a = out.back();
      a.h = std::max(a.h, b.h);
      a.l = std::min(a.l, b.l);
      a.c = b.c;
      a.v += b.v;
      continue;
    }
    RawBar a = b;
    a.t = bt;
    a.day = et_day(bt);
    a.rec = OJ();
    out.push_back(a);
  }
  return out;
}

std::vector<RawBar> yahoo_hours(const std::vector<RawBar> &m30, int agg) {
  std::map<Ts, RawBar> keyed;
  for(const auto &b : m30) {
    cal::EtTime et = cal::to_et(b.t);
    int m = et.minute, close = cal::close_minute(et.date);   // A276: 13:00 on an early close day
    int bucket = m < 570 ? m / 60 * 60 : m < close ? 570 + (m - 570) / agg * agg : close + (m - close) / agg * agg;
    if(m < 570 && bucket + 60 > 570) bucket = std::min(bucket, 570 - 30);
    Ts bt = b.t - static_cast<Ts>(m - bucket) * 60;
    auto it = keyed.find(bt);
    if(it == keyed.end()) {
      RawBar a = b;
      a.t = bt;
      a.rec = OJ();
      keyed[bt] = a;
    } else {
      RawBar &a = it->second;
      a.h = std::max(a.h, b.h);
      a.l = std::min(a.l, b.l);
      a.c = b.c;
      a.v += b.v;
    }
  }
  std::vector<RawBar> out;
  for(auto &kv : keyed) out.push_back(kv.second);
  return out;
}

}  // namespace osa::market
