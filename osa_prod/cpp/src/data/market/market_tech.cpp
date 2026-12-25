// SPDX-License-Identifier: GPL-3.0-or-later
// market_tech.cpp: see market_tech.h
#include "market_tech.h"

#include <algorithm>
#include <ctime>
#include <filesystem>
#include <set>

#include "market_fetch.h"
#include "market_feed.h"
#include "market_hourly.h"
#include "tech_names.h"

namespace fs = std::filesystem;

namespace osa::market {

namespace {

// the trading day n trading days before `day`
cal::Date days_back(const cal::Date &day, int n) {
  long z = cal::days_from_civil(day);
  cal::Date d = day;
  while(n > 0) {
    d = cal::civil_from_days(--z);
    if(cal::is_trading_day(d)) n--;
  }
  return d;
}

J rows_of(const std::vector<RawBar> &bars, size_t cap, bool daily) {
  std::vector<const RawBar *> v;
  for(const RawBar &b : bars) v.push_back(&b);
  if(v.size() > cap) v.erase(v.begin(), v.begin() + static_cast<long>(v.size() - cap));
  J a = J::array();
  for(const RawBar *b : v) {
    Ts t = daily ? cal::from_et(cal::civil_from_days(b->day), 570) : b->t;   // a daily bar: 09:30 ET of its day
    a.push_back(J::array({t, b->o, b->h, b->l, b->c, b->v}));
  }
  return a;
}

// the bars strictly before `day0` (an aggregated hour may be dated the hour it starts)
std::vector<RawBar> before(const std::vector<RawBar> &in, long day_no) {
  std::vector<RawBar> out;
  for(const RawBar &b : in)
    if(b.day < day_no) out.push_back(b);
  return out;
}

}  // namespace

J tech_bars_doc(const std::string &symbol, const cal::Date &day, Ts made, const std::vector<RawBar> &m1,
                const std::vector<RawBar> &m5, const std::vector<RawBar> &m15, const std::vector<RawBar> &h1,
                const std::vector<RawBar> &d1) {
  const long dn = cal::days_from_civil(day);
  return J{{"schema", "tech_bars/1"},
           {"symbol", symbol},
           {"day", cal::iso(day)},
           {"made", made},
           {"source", "alpaca_sip"},
           {"adjustment", "split"},
           {"bars",
            {{"1m", rows_of(before(m1, dn), 260, false)},
             {"5m", rows_of(before(m5, dn), 300, false)},
             {"15m", rows_of(before(m15, dn), 300, false)},
             {"1h", rows_of(before(h1, dn), 2000, false)},   // the trader's 4 hour bars of them: 120 days
             {"1d", rows_of(before(d1, dn), 300, true)}}}};
}

std::vector<std::string> tech_symbols(const std::string &prod_data, const cal::Date &day, const TechBarsConfig &cfg) {
  std::set<std::string> s;
  for(const std::string &f : cfg.list_files) {
    bool ok = false;
    for(const std::string &t : csv_tickers(f, ok)) s.insert(t);
  }
  if(cfg.hv_picks) {
    std::error_code ec;
    for(const auto &e : fs::directory_iterator(hv_picks_dir(prod_data, cal::iso(day)), ec)) {
      J d;
      if(!read_json(e.path().string(), d) || !d.is_object() || !d.contains("picks") || !d["picks"].is_array()) continue;
      for(const J &p : d["picks"])
        if(p.is_object() && p.contains("symbol") && p["symbol"].is_string()) s.insert(p["symbol"].get<std::string>());
    }
  }
  for(const std::string &x : cfg.symbols) s.insert(x);
  std::vector<std::string> out;
  for(const std::string &x : s)
    if(valid_symbol(x)) out.push_back(x);
  return out;
}

TechBarsReport tech_bars_cycle(news::Fetcher &f, const std::string &prod_data, Ts now, const TechBarsConfig &cfg, double deadline) {
  TechBarsReport rep;
  const cal::EtTime et = cal::to_et(now);
  const cal::Date day = et.date;
  rep.day = cal::iso(day);
  if(!cal::is_trading_day(day)) {
    rep.skipped = "not a trading day";
    return rep;
  }
  const std::string base = prod_data + "/market/tech_bars";
  const std::string dir = base + "/" + rep.day;
  // the old days go (folders named YYYY-MM-DD only)
  {
    std::error_code ec;
    const long keep_from = cal::days_from_civil(day) - cfg.keep_days;
    for(const auto &e : fs::directory_iterator(base, ec)) {
      cal::Date d;
      const std::string name = e.path().filename().string();
      if(name.size() == 10 && cal::parse_date(name, d) && cal::days_from_civil(d) < keep_from) {
        std::error_code ec2;
        fs::remove_all(e.path(), ec2);
      }
    }
  }
  std::vector<std::string> want;
  for(const std::string &s : tech_symbols(prod_data, day, cfg)) {
    std::error_code ec;
    if(!fs::exists(tech::tech_bars_path(prod_data, rep.day, s), ec)) want.push_back(s);
  }
  rep.wanted = static_cast<int>(want.size());
  if(want.empty()) return rep;
  if(static_cast<int>(want.size()) > cfg.max_new) want.resize(static_cast<size_t>(cfg.max_new));
  const Ts day0 = cal::from_et(day, 0);
  for(size_t i = 0; i < want.size(); i += cfg.chunk) {
    if(deadline > 0 && static_cast<double>(std::time(nullptr)) + 120 > deadline) {   // job_deadline: UTC seconds
      rep.skipped = "the job's time is up; the rest next run";
      break;
    }
    std::vector<std::string> syms(want.begin() + static_cast<long>(i), want.begin() + static_cast<long>(std::min(want.size(), i + cfg.chunk)));
    auto ask = [&](const char *tf, const cal::Date &from, Frame fr, BarsResult &r) {
      BarsQuery q;
      q.symbols = syms;
      q.timeframe = tf;
      q.start = cal::from_et(from, 0);
      q.end = day0;
      q.adjustment = "split";
      q.frame = fr;
      q.lo = 240;
      q.hi = 1200;
      q.chunk = cfg.chunk;
      q.now = now;
      r = fetch_bars(f, {"alpaca_sip"}, q);
      rep.requests += r.requests;
      if(r.failed > 0) rep.error = std::string(tf) + ": " + std::to_string(r.failed) + " requests failed: " + r.error;
      return r.failed == 0;
    };
    BarsResult m1, m5, m15, h1, d1;
    // the hours: 120 trading days, the dailies: 300 trading days (about 14 months)
    if(!(ask("1Min", days_back(day, 1), Frame::Minute, m1) && ask("5Min", days_back(day, 10), Frame::Minute, m5) &&
         ask("15Min", days_back(day, 25), Frame::Minute, m15) && ask("1Hour", days_back(day, 120), Frame::Minute, h1) &&
         ask("1Day", days_back(day, 300), Frame::Daily, d1))) {
      for(const std::string &s : syms) rep.failed.push_back(s);
      break;   // a stock's file is written whole or not at all; the next run asks again
    }
    auto of = [](const BarsResult &r, const std::string &s) {
      auto it = r.bars.find(s);
      return it == r.bars.end() ? std::vector<RawBar>() : it->second;
    };
    for(const std::string &s : syms) {
      J doc = tech_bars_doc(s, day, now, of(m1, s), of(m5, s), of(m15, s), of(h1, s), of(d1, s));
      std::string why;
      if(atomic_write(tech::tech_bars_path(prod_data, rep.day, s), doc.dump(), &why)) rep.written.push_back(s);
      else {
        rep.failed.push_back(s);
        rep.error = s + ": " + why;
      }
    }
  }
  return rep;
}

}  // namespace osa::market
