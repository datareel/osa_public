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

// news_plan.h - the OSA news manager's schedule in C++ (port of the scheduling parts of
// python/osa_news/osa_news/manager.py: the fast window, the overnight session, the poll interval of each API and the
// failure backoff). The polls themselves are Python objects inside the news manager (each API's fetch, the store,
// the hot list, the instant check, the Alpaca stream), so the C++ news manager runs in --plan-only: it predicts
// when each API's next poll is due and checks that against what the Python manager did.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#pragma once

#include "mgr_core.h"

namespace osam {
namespace news {

json default_config();
json load_config(const std::string &path);
std::string manager_root();

struct Calendar {
  json config;
  std::string var_dir, data_dir;
  std::set<std::string> holidays() ;          // the news manager's and the SIP manager's
  bool trading_day(double ts);
  bool in_fast_window(double ts);            // fast_from-fast_to; fast_to moves back on an early close day
  const std::map<std::string, int> &early_closes();
  bool in_night(double ts);
  bool night_poll();
  bool poll_fast(double ts) { return in_fast_window(ts) || (in_night(ts) && night_poll()); }
  // seconds between polls of an API: settings = its poll_sec / slow_poll_sec
  double interval(const std::string &name, const json &settings, bool fast) const;
  double backoff(const std::string &name, const json &settings, bool fast, int failures) const;
 private:
  bool hol_loaded = false, closes_loaded = false;
  std::map<std::string, int> closes;
  std::set<std::string> hol;
  std::string np_sig;
  bool np_has = false, np_value = false;
};

}  // namespace news
}  // namespace osam
