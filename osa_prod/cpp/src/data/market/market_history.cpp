// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_history.h"

#include <algorithm>
#include <stdexcept>

namespace osa::market {

BarsResult fetch_history(news::Fetcher &f, const std::vector<std::string> &chain, const std::string &interval, const std::string &start_day,
                         const std::vector<std::string> &symbols, Ts now) {
  cal::Date d;
  if(!cal::parse_date(start_day, d)) throw std::invalid_argument("start day " + start_day + " is not YYYY-MM-DD");
  BarsQuery q;
  for(auto &s : symbols)
    if(std::find(q.symbols.begin(), q.symbols.end(), s) == q.symbols.end()) q.symbols.push_back(s);
  q.adjustment = "all";
  q.volume_int = false;
  q.now = now;
  if(interval == "1d") {
    q.timeframe = "1Day";
    q.frame = Frame::Daily;
    q.start = cal::from_et(d, 0);
    return fetch_bars(f, chain, q);
  }
  if(interval != "60m") throw std::invalid_argument("interval " + interval + " (1d or 60m)");
  q.timeframe = "30Min";
  q.frame = Frame::Minute;
  q.lo = 570;   // regular hours
  q.hi = 960;
  q.start = cal::from_et(d, 240);
  BarsResult r = fetch_bars(f, chain, q);
  for(auto &kv : r.bars) {
    // A446: an early close day's regular session ends at 13:00: the after-hours bars up to 16:00 are not its hours
    auto after = [](const RawBar &b) {
      cal::EtTime e = cal::to_et(b.t);
      return e.minute >= cal::close_minute(e.date);
    };
    kv.second.erase(std::remove_if(kv.second.begin(), kv.second.end(), after), kv.second.end());
    kv.second = yahoo_hours(kv.second, 60);
  }
  return r;
}

void HoldHistory::add(const std::string &interval, const BarSet &bars) {
  for(auto &kv : bars) got[interval][kv.first] = kv.second;
}

std::string HoldHistory::text() const {
  OJ doc = OJ::object();
  for(const char *iv : {"1d", "60m"}) {
    OJ m = OJ::object();
    auto it = got.find(iv);
    if(it != got.end())
      for(auto &kv : it->second) {   // std::map: symbols sorted
        OJ rows = OJ::array();
        for(auto &b : kv.second) {
          OJ row = OJ::array();
          if(std::string(iv) == "1d") row.push_back(day_iso(b.day));
          else row.push_back(static_cast<long long>(b.t));
          for(double x : {b.o, b.h, b.l, b.c, b.v}) row.push_back(x);
          rows.push_back(row);
        }
        m[kv.first] = rows;
      }
    doc[iv] = m;
  }
  return py_dumps(doc);
}

}  // namespace osa::market
