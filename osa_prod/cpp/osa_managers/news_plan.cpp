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

// news_plan.cpp - see news_plan.h
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include "news_plan.h"

#include <cmath>

#include "market_calendar.h"

namespace osam {
namespace news {

json default_config() {
  return json::parse(R"JSON({
    "fast_days": [0, 1, 2, 3, 4], "holidays": [], "queue_days": 5, "queue_enabled": true,
    "queue_ratings": ["explode", "up_lot", "down_lot", "dumped"], "queue_open_at": "03:58",
    "queue_pass_budget_sec": 60, "queue_night": true,
    "closed_poll_apis": ["finviz", "benzinga", "alpaca", "sec", "wires", "yahoo", "nasdaq"], "closed_poll_sec": 300,
    "provisional_recheck_sec": 300, "react_recheck_sec": 60, "provisional_max": 20, "fast_from": "04:00", "fast_to": "20:00",
    "night_poll": "auto", "apis": [], "workers": 6, "watch_refresh_sec": 300, "watch_write_sec": 30,
    "named_keep_hours": 24, "max_named": 400, "job_timeout_sec": 900, "stop_grace_sec": 20, "check": true,
    "check_quote": true, "wake_trader": true, "bus": true, "wake_sip": true, "wake_pick": true, "wake_max_age_min": 45, "wake_enrich_apis": ["finnhub"], "wake_gap_sec": 300, "stream_alpaca": "auto",
    "ingest": "auto", "ingest_restart_sec": 10, "ingest_restart_max_sec": 600, "ingest_stable_sec": 600,
    "ingest_journal": true, "ingest_backend": "datareel", "ingest_ship_log": "", "ingest_ship_log_derived": "by_*.btx", "ingest_ship_objects": false, "news_db_enabled": true, "news_db_nice": 10,
    "news_db_restart_sec": 30, "news_db_restart_max_sec": 600, "news_db_stable_sec": 600, "news_db_hang_sec": 900, "runner_detector": true, "runner_sec": 60,
    "error_backoff_max_sec": 1800, "keep_days": 90, "max_per_symbol": 400, "index_max_symbols": 0, "merge_batch_min": 15, "store_stale_sec": 1800,
    "gate": "auto", "gate_timeout_sec": 25, "gate_check_sec": 60, "hang_sec": 180, "supervisor_grace_sec": 60,
    "pm_trigger": true, "pm_trigger_sec": 60, "pm_windows": "04:00-09:30,16:00-20:00",
    "pm_min_move": 0.05, "pm_min_day_move": 0.05, "pm_lookback_min": 10, "pm_volume_x": 3.0, "pm_min_dollars": 25000,
    "pm_min_price": 0.10, "pm_max_quote_age_min": 15, "pm_candidates_max": 400, "pm_refire_pct": 0.15,
    "pm_refire_min": 10, "pm_max_per_symbol": 3, "pm_max_wakes_per_hour": 12, "pm_max_picks_per_hour": 30, "pm_max_fires_per_pass": 5, "pm_skip_funds": true,
    "pm_pick": true, "pm_wake": true, "pm_moving_min_day": 0.10, "pm_moving_min_dollars": 50000,
    "pm_boats": true, "pm_boats_sec": 300, "pm_boats_min_dollars": 25000,
    "pm_gap_plan": true, "pm_gap_plan_at": "04:01", "pm_gap_plan_top": 8, "pm_gap_min_move": 0.10,
    "pm_gap_min_dollars": 25000})JSON");
}

json load_config(const std::string &path) {
  json config = default_config();
  if (!path.empty() && exists(path)) {
    json data;
    std::string err;
    if (!read_json_checked(path, data, err)) throw ConfigError(err);
    if (!data.is_object()) throw ConfigError(path + " must hold a JSON object");
    std::vector<std::string> unknown;
    for (auto it = data.begin(); it != data.end(); ++it)
      if (!config.contains(it.key())) unknown.push_back(it.key());
    if (!unknown.empty()) {
      std::string n;
      for (size_t i = 0; i < unknown.size(); ++i) n += (i ? ", " : "") + unknown[i];
      throw ConfigError("unknown settings: " + n);
    }
    for (auto it = data.begin(); it != data.end(); ++it) config[it.key()] = it.value();
  }
  check_config_types(default_config(), config);
  return config;
}

std::string manager_root() { return join(var_dir_from_env(), "osa_news_manager"); }

std::set<std::string> Calendar::holidays() {
  if (!hol_loaded) {
    hol.clear();
    if (config.contains("holidays") && config["holidays"].is_array())
      for (auto &d : config["holidays"])
        if (d.is_string()) hol.insert(d.get<std::string>());
    json sip = read_json(state_config(join(var_dir, "osa_sip_manager")), json());
    if (sip.is_object() && sip.contains("holidays") && sip["holidays"].is_array())
      for (auto &d : sip["holidays"])
        if (d.is_string()) hol.insert(d.get<std::string>());
    hol_loaded = true;
  }
  return hol;
}

bool Calendar::trading_day(double ts) {
  Local t = local(ts);
  bool day_ok = false;
  for (auto &d : config["fast_days"])
    if (d.is_number() && d.get<double>() == t.date.weekday()) day_ok = true;
  return day_ok && !holidays().count(t.date.iso());
}

// the early closes: the SIP manager's config.json early_closes over the built-in NYSE list (market_calendar.h)
const std::map<std::string, int> &Calendar::early_closes() {
  if (!closes_loaded) {
    closes = osacal::from_config_file(state_config(join(var_dir, "osa_sip_manager")));
    closes_loaded = true;
  }
  return closes;
}

// fast_from to fast_to (04:00-20:00) on a trading day; on an early close day fast_to moves back with the close as
// the SIP schedule does (osacal::shift_hhmm: 20:00 -> 17:00 on a 13:00 close, the end of that day's after hours)
bool Calendar::in_fast_window(double ts) {
  if (!trading_day(ts)) return false;
  std::string hm = strftime_local(ts, "%H:%M");
  std::string to = config["fast_to"].get<std::string>();
  int close = osacal::close_minute(local(ts).date.iso(), early_closes());
  if (close < osacal::REGULAR_CLOSE) to = osacal::shift_hhmm(to, close);
  return config["fast_from"].get<std::string>() <= hm && hm < to;
}

bool Calendar::in_night(double ts) {
  Local t = local(ts);
  Date evening = t.hour >= 20 ? t.date : t.date.add_days(-1);
  int w = evening.weekday();
  if (!(t.hour >= 20 || t.hour < 4) || !(w == 6 || w == 0 || w == 1 || w == 2 || w == 3)) return false;
  return !holidays().count(evening.add_days(1).iso());
}

bool Calendar::night_poll() {
  json v = config.value("night_poll", json("auto"));
  if (v.is_boolean()) return v.get<bool>();
  std::string path = join(data_dir, "trading/trade_settings_paper.json");
  std::string s = stat_sig(path);
  std::string sig = path + "|" + s;
  if (np_has && np_sig == sig) return np_value;
  bool on = np_has ? np_value : false;
  json doc;
  std::string err;
  if (read_json_checked(path, doc, err) && doc.is_object()) on = truthy(doc.value("news_overnight", json(false)));
  else if (s.empty()) on = false;
  np_sig = sig;
  np_has = true;
  np_value = on;
  return on;
}

static double fnum(const json &s, const char *k) {
  return s.is_object() && s.contains(k) && truthy(s[k]) && s[k].is_number() ? s[k].get<double>() : 0;
}

double Calendar::interval(const std::string &name, const json &settings, bool fast) const {
  double poll = fnum(settings, "poll_sec");
  if (fast) return poll ? poll : 300;
  double slow = fnum(settings, "slow_poll_sec");
  if (!slow) slow = poll ? poll : 300;
  bool closed = false;
  if (config.contains("closed_poll_apis") && config["closed_poll_apis"].is_array())
    for (auto &a : config["closed_poll_apis"])
      if (a == json(name)) closed = true;
  if (closed) {
    double cps = config.value("closed_poll_sec", json()).is_number() && truthy(config["closed_poll_sec"])
                     ? config["closed_poll_sec"].get<double>() : slow;
    return std::min(slow, std::max(poll, cps));
  }
  return slow;
}

double Calendar::backoff(const std::string &name, const json &settings, bool fast, int failures) const {
  double iv = interval(name, settings, fast);
  double cap = config["error_backoff_max_sec"].get<double>();
  // 12/07/2026 (SIP review): an API's own backoff_max_sec caps it lower (nasdaq_halts: a halt must not wait 5 min)
  if (settings.is_object() && settings.contains("backoff_max_sec") && settings["backoff_max_sec"].is_number())
    cap = std::min(cap, settings["backoff_max_sec"].get<double>());
  return std::min(iv * std::pow(2.0, failures), std::max(cap, iv));
}

}  // namespace news
}  // namespace osam
