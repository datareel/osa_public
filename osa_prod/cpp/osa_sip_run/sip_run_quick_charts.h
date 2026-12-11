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

// sip_run_quick_charts.h - the 5 minute chart refresh between full SIP runs (the owner 2026-11-04: "not real time"; option (b)):
//   osa_sip_run --quick-charts --data $OSA_DATA [--market DIR] [--now EPOCH]
// redraws every pick chart the last full run drew (its rows: var/osa_sip_run_cpp/chart_rows_<list>.json, written by
// write_daytrade_charts) from the market feed's stored minute bars ($OSAvar/osa_market/minute/<day>), as closed 5 minute
// bars, with the same file names. Nothing else changes: the lists, levels and pages stay the full run's.
#ifndef SIP_RUN_QUICK_CHARTS_H
#define SIP_RUN_QUICK_CHARTS_H

#include "osa_bar_store.h"

namespace siprun {

// Closed 5 minute bars (ET minutes 04:00-20:00) of one ticker from the last `days` day folders of the minute store
inline Frame quick_bars(const std::string &market, const std::string &ticker, double now_s, int days = 6) {
  namespace fs = std::filesystem;
  std::vector<std::string> folders;
  std::error_code ec;
  for(auto &e : fs::directory_iterator(market + "/minute", ec)) if(e.is_directory()) folders.push_back(e.path().string());
  std::sort(folders.begin(), folders.end());
  if((int)folders.size() > days) folders.erase(folders.begin(), folders.end() - days);
  std::map<int64_t, IBar> buckets;
  for(auto &d : folders) {
    osamkt::BarStore st;
    std::string err;
    if(!st.open(d, "minute", false, err)) continue;
    std::vector<osamkt::Bar> bars;
    if(osamkt::read_retry(st, ticker, osamkt::KIND_MINUTE, 0, bars) != 0) continue;
    for(auto &b : bars) {
      int64_t ts = b.t > 100000000000LL ? b.t / 1000000 : b.t;     // seconds (the store keeps microseconds)
      int64_t k = ts - ts % 300;
      if(k + 300 > (int64_t)now_s) continue;                      // the bar still forming
      struct tm lt = local(k);
      int minute = lt.tm_hour * 60 + lt.tm_min;
      if(minute < 240 || minute >= 1200) continue;
      auto it = buckets.find(k);
      if(it == buckets.end()) {
        IBar x; x.ts = k; x.o = b.o; x.h = b.h; x.l = b.l; x.c = b.c; x.v = b.v; x.minute = minute; x.day = ymd(lt);
        buckets[k] = x;
      } else {
        IBar &x = it->second;
        x.h = std::max(x.h, b.h); x.l = std::min(x.l, b.l); x.c = b.c; x.v += b.v;
      }
    }
  }
  Frame f;
  for(auto &kv : buckets) f.push_back(kv.second);
  return f;
}

inline int quick_charts(const std::string &data, const std::string &market, double now_s, double dpi = 110) {
  namespace fs = std::filesystem;
  std::string charts = data + "/screeners/sip/reports/charts/", var = data + "/var/osa_sip_run_cpp/";
  struct tm lt = local((int64_t)now_s);
  int today = ymd(lt), now_min = lt.tm_hour * 60 + lt.tm_min;
  int drawn = 0, failed = 0;
  std::error_code ec;
  for(auto &e : fs::directory_iterator(var, ec)) {
    std::string n = e.path().filename().string();
    if(n.rfind("chart_rows_", 0) != 0 || e.path().extension() != ".json") continue;
    std::ifstream in(e.path());
    json j;
    try { in >> j; } catch(...) { continue; }
    if(!j.is_object() || !j.contains("charts")) continue;
    std::string phase = j.value("phase", "");
    for(auto &c : j["charts"]) {
      Row row = c["row"];
      std::string t = row.value("Ticker", ""), name = c.value("name", ""), full = c.value("full", "");
      if(t.empty() || name.empty()) continue;
      Frame b = quick_bars(market, t, now_s);
      if(b.empty() || b.back().day != today) { failed++; continue; }
      if(trade_chart(row, b, today, phase, charts + name, charts + full, dpi, now_min)) drawn++; else failed++;
    }
  }
  std::cout << "quick charts: " << drawn << " drawn, " << failed << " without today's bars\n";
  return drawn > 0 ? 0 : 3;
}

}  // namespace siprun

#endif
