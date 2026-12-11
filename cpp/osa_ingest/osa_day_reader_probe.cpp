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
// osa_day_reader_probe.cpp: a test tool (not installed, not in the default build: cmake --build B --target
// osa_day_reader_probe). One long-lived osadb::DayReader on a day, polled every 20 ms for SECS seconds, as the
// monitor GUIs and osa_news_db read it; then one line: "records N last_seq S reopens K".
//   osa_day_reader_probe REALTIME_ROOT DAY SECS
//   osa_day_reader_probe store news|learn|forecast DAY_DIR DAY SECS   one long-lived reader of that store's day,
//       read through consistent() every 20 ms: "objects N last ok|fail reopens K"
//   osa_day_reader_probe store bars STORE_DIR NAME SECS   a BarStore reader (tickers with daily or minute bars):
//       "tickers N last ok|busy reopens K"
// 11/13/2026: the tests of gxrepl F7 swaps (a day's files swapped in as new files): test_osa_ingest.py,
// test_osa_news_db.py, test_osa_learn_db.py, test_forecast.py, test_core_engine.py.
// ----------------------------------------------------------- //
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <set>
#include <string>
#include <thread>

#include "osa_db_reader.h"
#include "news_store.h"
#include "learn_store.h"
#include "forecast_store.h"
#include "osa_bar_store.h"

template <class Store> static int probe_store(const char *dir, const char *day, double secs)
{
  Store st;
  auto end = std::chrono::steady_clock::now() + std::chrono::milliseconds((long)(secs * 1000));
  while(!st.open(dir, day, false) && std::chrono::steady_clock::now() < end)
    std::this_thread::sleep_for(std::chrono::milliseconds(50));
  if(!st.commit) { fprintf(stderr, "osa_day_reader_probe: cannot open %s\n", dir); return 2; }
  printf("open\n");
  fflush(stdout);
  unsigned long long n = 0;
  bool last = false;
  while(std::chrono::steady_clock::now() < end) {
    last = st.consistent([&]() { n = st.commit->objects; });
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
  }
  printf("objects %llu last %s reopens %u\n", n, last ? "ok" : "fail", st.Reopens());
  return 0;
}

static int probe_bars(const char *dir, const char *name, double secs)
{
  osamkt::BarStore st;
  std::string err;
  auto end = std::chrono::steady_clock::now() + std::chrono::milliseconds((long)(secs * 1000));
  while(!st.open(dir, name, false, err) && std::chrono::steady_clock::now() < end)
    std::this_thread::sleep_for(std::chrono::milliseconds(50));
  printf("open\n");
  fflush(stdout);
  std::vector<std::string> t;
  int rc = 2;
  size_t n = 0;
  while(std::chrono::steady_clock::now() < end) {
    std::vector<std::string> m;
    rc = st.tickers(osamkt::KIND_DAILY, t);
    if(rc == 0) rc = st.tickers(osamkt::KIND_MINUTE, m);
    if(rc == 0) n = t.size() + m.size();
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
  }
  printf("tickers %zu last %s reopens %u\n", n, rc == 0 ? "ok" : "busy", st.Reopens());
  return 0;
}

int main(int argc, char **argv)
{
  if(argc == 6 && std::string(argv[1]) == "store") {
    std::string k = argv[2];
    double secs = atof(argv[5]);
    if(k == "news") return probe_store<newsdb::DayStore>(argv[3], argv[4], secs);
    if(k == "learn") return probe_store<learndb::LearnStore>(argv[3], argv[4], secs);
    if(k == "forecast") return probe_store<fcdb::DayStore>(argv[3], argv[4], secs);
    if(k == "bars") return probe_bars(argv[3], argv[4], secs);
    return 64;
  }
  if(argc != 4) { fprintf(stderr, "osa_day_reader_probe REALTIME_ROOT DAY SECS | store KIND DIR DAY SECS\n"); return 64; }
  osadb::DayReader r;
  auto end = std::chrono::steady_clock::now() + std::chrono::milliseconds((long)(atof(argv[3]) * 1000));
  while(!r.Open(argv[1], argv[2], argv[1]) && std::chrono::steady_clock::now() < end)
    std::this_thread::sleep_for(std::chrono::milliseconds(50));
  if(!r.IsOpen()) { fprintf(stderr, "osa_day_reader_probe: cannot open %s/%s\n", argv[1], argv[2]); return 2; }
  unsigned long long n = 0, last = 0;
  std::set<std::pair<uint64_t, uint32_t>> ids;     // distinct records given (item id, payload CRC)
  printf("open\n");
  fflush(stdout);
  while(std::chrono::steady_clock::now() < end) {
    n += r.Poll([&](const osadb::RecordHeader &h, const std::string &) { last = h.seq; ids.insert({h.id64, h.crc32}); });
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
  }
  printf("records %llu last_seq %llu reopens %u unique %zu\n", n, last, r.Reopens(), ids.size());
  return 0;
}
