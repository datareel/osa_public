// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_sip_cache.h"

#include <sys/stat.h>

#include <algorithm>
#include <filesystem>

#include "calendar.h"
#include "json_io.h"
#include "market_fetch.h"
#include "market_json.h"

namespace osa::market {

namespace fs = std::filesystem;

std::vector<long> prior_weekdays(long day, int n) {
  std::vector<long> out;
  for(long d = day - 1; static_cast<int>(out.size()) < n; d--) {
    int wd = cal::weekday(cal::civil_from_days(d));
    if(wd != 0 && wd != 6) out.push_back(d);
  }
  std::sort(out.begin(), out.end());
  return out;
}

std::string mtf_path(const std::string &out_root, long day, const std::string &sym) {
  return out_root + "/var/osa_sip/cache/mtf/" + day_iso(day) + "/" + sym + ".json";
}
std::string htf_path(const std::string &out_root, long day, const std::string &sym) {
  return out_root + "/var/osa_sip/cache/htf/" + day_iso(day) + "/" + sym + ".json";
}

std::string mtf_text(const std::vector<OJ> &records) {
  OJ a = OJ::array();
  for(const auto &r : records) a.push_back(r);
  return py_dumps(a);
}

std::string htf_text(const std::vector<OJ> &daily, const std::vector<OJ> &m60) {
  OJ o = OJ::object();
  o["daily"] = OJ::array();
  for(const auto &r : daily) o["daily"].push_back(r);
  o["m60"] = OJ::array();
  for(const auto &r : m60) o["m60"].push_back(r);
  return py_dumps(o);
}

namespace {

// the provider's records of one symbol, in time order (each time once)
std::vector<OJ> records_of(const BarSet &bars, const std::string &sym) {
  std::vector<OJ> out;
  auto it = bars.find(sym);
  if(it != bars.end())
    for(const auto &b : it->second) out.push_back(b.rec);
  return out;
}

bool file_fresh(const std::string &path, Ts now, int refresh_sec) {
  struct stat st;
  if(::stat(path.c_str(), &st) != 0) return false;
  if(refresh_sec <= 0) return true;
  return now - static_cast<Ts>(st.st_mtime) <= refresh_sec;
}

BarsQuery raw_query(const std::vector<std::string> &symbols, const std::string &timeframe, Ts start, Ts end, const std::string &adj) {
  BarsQuery q;
  q.symbols = symbols;
  q.timeframe = timeframe;
  q.start = start;
  q.end = end;
  q.adjustment = adj;
  q.frame = Frame::Minute;   // keyed by time, no window: the records as the provider gave them
  q.lo = 0;
  q.hi = 1440;
  q.volume_int = false;
  return q;
}

// the symbols a call answered for: each one asked, unless its request failed or the provider called it invalid
std::vector<std::string> answered(const std::vector<std::string> &asked, const BarsResult &r) {
  if(r.failed) return {};
  std::vector<std::string> out;
  for(const auto &s : asked)
    if(std::find(r.invalid.begin(), r.invalid.end(), s) == r.invalid.end()) out.push_back(s);
  return out;
}

}  // namespace

SipCacheReport sip_cache_poll(news::Fetcher &f, const std::vector<std::string> &chain, const std::string &out_root,
                              const std::vector<std::string> &symbols, Ts now, int htf_refresh_sec) {
  SipCacheReport rep;
  long today = today_et(now);
  auto note = [&](const BarsResult &r) {
    rep.requests += r.requests;
    rep.failed += r.failed;
    if(!r.error.empty()) rep.error = r.error;
  };
  std::vector<std::string> need_m, need_h;
  for(const auto &s : symbols) {
    if(!file_fresh(mtf_path(out_root, today, s), now, 0)) need_m.push_back(s);
    if(!file_fresh(htf_path(out_root, today, s), now, htf_refresh_sec)) need_h.push_back(s);
  }
  std::sort(need_h.begin(), need_h.end());

  // mtf: 04:00 ET of the first prior weekday to 00:00 ET of today, adjustment raw (groups of 100, one call each)
  std::vector<long> pd = prior_weekdays(today);
  Ts m_start = cal::from_et(cal::civil_from_days(pd.front()), 240), m_end = cal::from_et(cal::civil_from_days(today), 0);
  for(size_t i = 0; i < need_m.size(); i += 100) {
    std::vector<std::string> part(need_m.begin() + static_cast<long>(i), need_m.begin() + static_cast<long>(std::min(need_m.size(), i + 100)));
    BarsResult r = fetch_bars(f, chain, raw_query(part, "1Min", m_start, m_end, "raw"));
    note(r);
    for(const auto &s : answered(part, r))
      if(atomic_write(mtf_path(out_root, today, s), mtf_text(records_of(r.bars, s)))) rep.mtf++;
  }

  // htf: 1Day from today - 430 and 1Hour from today - 95, both to today + 1 (00:00 ET), adjustment split
  Ts h_end = cal::from_et(cal::civil_from_days(today + 1), 0);
  for(size_t i = 0; i < need_h.size(); i += 100) {
    std::vector<std::string> part(need_h.begin() + static_cast<long>(i), need_h.begin() + static_cast<long>(std::min(need_h.size(), i + 100)));
    BarsResult rd = fetch_bars(f, chain, raw_query(part, "1Day", cal::from_et(cal::civil_from_days(today - 430), 0), h_end, "split"));
    note(rd);
    if(rd.failed) continue;
    BarsResult rh = fetch_bars(f, chain, raw_query(part, "1Hour", cal::from_et(cal::civil_from_days(today - 95), 0), h_end, "split"));
    note(rh);
    for(const auto &s : answered(answered(part, rd), rh))
      if(atomic_write(htf_path(out_root, today, s), htf_text(records_of(rd.bars, s), records_of(rh.bars, s)))) rep.htf++;
  }
  return rep;
}

}  // namespace osa::market
