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

// sip_manager.cpp - see sip_manager.h. Line for line the logic of python/osa_sip/osa_sip/manager.py (the
// planner, the estimator, the daemon's tick, the night list, the dev cores' ensure, the model params check).
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include "sip_manager.h"
#include "supervised_jobs.h"
#include "market_calendar.h"
#include "../osa_ops/osa_proc.h"
#include "../osa_cores/plain_keys.h"
#include "ai_keys.h"

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <cmath>
#include <csignal>
#include <cstring>
#include <iostream>

#include <dirent.h>
#include <sys/stat.h>
#include <unistd.h>

namespace osam {
namespace sip {

// Python str() of a JSON scalar (an f-string of a config value)
static std::string pystr(const json &v) {
  if (v.is_string()) return v.get<std::string>();
  if (v.is_null()) return "None";
  if (v.is_boolean()) return v.get<bool>() ? "True" : "False";
  return v.dump();
}

static bool num_in(const json &list, double x) {
  if (!list.is_array()) return false;
  for (auto &v : list)
    if (v.is_number() && v.get<double>() == x) return true;
  return false;
}

static bool str_in(const json &list, const std::string &s) {
  if (!list.is_array()) return false;
  for (auto &v : list)
    if (v.is_string() && v.get<std::string>() == s) return true;
  return false;
}

static const std::vector<std::string> order_of(const json &cfg) {
  std::vector<std::string> out;
  for (auto &p : cfg["profile_order"]) out.push_back(p.get<std::string>());
  return out;
}

// ============================================================================================================
// Config
// ============================================================================================================
json default_config() {
  return json::parse(R"JSON({
    "days": [0, 1, 2, 3, 4],
    "holidays": [],
    "early_closes": {},
    "windows": [["04:00", "07:00", 30], ["07:00", "09:30", 15], ["09:30", "10:30", 5], ["10:30", "15:00", 15],
                ["15:00", "16:00", 5], ["16:00", "16:30", 5], ["16:30", "20:00", 30]],
    "anchors": [
      {"name": "open", "at": "09:30", "finish_before": true, "preempt": true, "publish_within_min": 6},
      {"name": "close", "at": "16:00", "finish_before": true, "preempt": true, "publish_within_min": null},
      {"name": "after-hours close", "at": "20:00", "finish_before": false, "preempt": false, "publish_within_min": null}],
    "profiles": {
      "full": [],
      "fast": ["--candidates", "30", "--daytrade-candidates", "15", "--daytrade-mover-bars", "5"],
      "slim": ["--candidates", "15", "--daytrade-candidates", "10", "--daytrade-mover-bars", "3",
               "--daytrade-gainers", "5"]},
    "profile_order": ["full", "fast", "slim"],
    "default_minutes": {"full": 8.0, "fast": 5.0, "slim": 3.0},
    "estimate_runs": 8,
    "estimate_percentile": 80,
    "estimate_min_samples": 3,
    "estimate_sec_per_gainer": 1.24,
    "finish_margin_sec": 30,
    "preempt_lead_sec": 30,
    "late_minutes": 15,
    "min_gap_sec": 10,
    "max_run_minutes": 45,
    "stop_grace_sec": 10,
    "fail_retry_sec": 120,
    "busy_retry_sec": 30,
    "stop_external": true,
    "tick_sec": 2,
    "hang_sec": 120,
    "supervisor_grace_sec": 90,
    "core_yield_before_min": 10,
    "core_yield_after_min": 5,
    "run_script": "{repo}/automate/run_osa_sip_model.sh",
    "extra_args": [],
    "gate": "auto",
    "gate_check_sec": 60,
    "gate_timeout_sec": 25,
    "night_list_enabled": true,
    "night_list_every_min": 30,
    "night_list_timeout_sec": 300,
    "fast_gainers_enabled": true,
    "fast_gainers_every_min": 5,
    "fast_gainers_timeout_sec": 120,
    "fast_gainers_quiet_min": 4,
    "fast_gainers_max_wakes_per_hour": 4,
    "fast_gainers_min_wake_gap_min": 8,
    "fast_gainers_args": [],
    "daily_jobs": [
      {"name": "sip_spike_fit", "at": "20:20", "script": "{repo}/automate/osa_class_cone.sh", "args": ["sip-fit"], "timeout_sec": 1800},
      {"name": "core_scoreboard", "at": "20:35", "script": "{repo}/automate/osa_core_scoreboard.sh", "args": [], "timeout_sec": 1800},
      {"name": "bounce_list", "at": "20:45", "script": "{repo}/automate/osa_bounce_list.sh", "args": ["refresh"], "timeout_sec": 1800},
      {"name": "bounce_picks", "at": "09:05", "script": "{repo}/automate/osa_bounce_list.sh", "args": ["picks"], "timeout_sec": 600},
      {"name": "screener_ai", "every_min": 5, "all_days": true, "script": "{repo}/automate/osa_screener.sh", "args": ["ai-tick"], "timeout_sec": 1200},
      {"name": "event_macro", "every_min": 1, "all_days": true, "script": "{repo}/automate/osa_event.sh", "args": ["macro-due"], "timeout_sec": 60},
      {"name": "ocacore_export", "every_min": 10, "script": "{repo}/automate/osa_ocacore_export.sh", "args": ["--upload"], "timeout_sec": 300},
      {"name": "ocacore_export_close", "at": "20:40", "script": "{repo}/automate/osa_ocacore_export.sh", "args": ["--upload", "--force"], "timeout_sec": 300}
    ],
    "supervised_jobs": true
  })JSON");
}

json load_config(const std::string &path) {
  json config = default_config();
  if (!path.empty() && exists(path)) {
    json user;
    std::string err;
    if (!read_json_checked(path, user, err)) throw ConfigError(err);
    if (!user.is_object()) throw ConfigError(path + " must hold a JSON object");
    json clean = json::object();
    for (auto it = user.begin(); it != user.end(); ++it)
      if (it.key().empty() || it.key()[0] != '_') clean[it.key()] = it.value();
    std::vector<std::string> unknown;
    for (auto it = clean.begin(); it != clean.end(); ++it)
      if (!config.contains(it.key())) unknown.push_back(it.key());
    if (!unknown.empty()) {
      std::string names;
      for (size_t i = 0; i < unknown.size(); ++i) names += (i ? ", " : "") + unknown[i];
      throw ConfigError("unknown setting(s) in " + path + ": " + names);
    }
    for (auto it = clean.begin(); it != clean.end(); ++it) {
      if (it.value().is_object() && it.key() != "profiles") {
        if (!config[it.key()].is_object()) throw ConfigError("setting " + it.key() + " is not an object");
        for (auto jt = it.value().begin(); jt != it.value().end(); ++jt)
          if (jt.key().empty() || jt.key()[0] != '_') config[it.key()][jt.key()] = jt.value();
      } else {
        config[it.key()] = it.value();
      }
    }
  }
  if (!config["profile_order"].is_array() || !config["profiles"].is_object())
    throw ConfigError("profile_order must be a list and profiles an object");
  for (auto &name : config["profile_order"]) {
    if (!name.is_string() || !config["profiles"].contains(name.get<std::string>()))
      throw ConfigError("profile_order names an unknown profile: " + pystr(name));
  }
  check_config_types(default_config(), config);
  return config;
}

// ============================================================================================================
// The gainer cut (manager.py _arg_int / gainer_cut)
// ============================================================================================================
const char *const WAKE_HELD = "gainer wake held: ";

// Python int(v) of a command line value (None when it raises)
static std::optional<long long> py_int(const json &v) {
  if (v.is_boolean()) return v.get<bool>() ? 1 : 0;
  if (v.is_number_integer()) return v.get<long long>();
  if (v.is_number_float()) {
    double d = v.get<double>();
    if (!std::isfinite(d)) return std::nullopt;
    return static_cast<long long>(std::trunc(d));
  }
  if (!v.is_string()) return std::nullopt;
  std::string t = v.get<std::string>();
  size_t a = t.find_first_not_of(" \t\r\n\f\v"), b = t.find_last_not_of(" \t\r\n\f\v");
  if (a == std::string::npos) return std::nullopt;
  t = t.substr(a, b - a + 1);
  size_t i = 0;
  bool neg = false;
  if (t[0] == '+' || t[0] == '-') {
    neg = t[0] == '-';
    i = 1;
  }
  if (i >= t.size()) return std::nullopt;
  long long out = 0;
  bool prev_digit = false;
  for (; i < t.size(); ++i) {
    char c = t[i];
    if (c == '_' && prev_digit && i + 1 < t.size() && std::isdigit(static_cast<unsigned char>(t[i + 1]))) {
      prev_digit = false;
      continue;
    }
    if (!std::isdigit(static_cast<unsigned char>(c))) return std::nullopt;
    out = out * 10 + (c - '0');
    prev_digit = true;
  }
  return neg ? -out : out;
}

std::optional<long long> arg_int(const json &args, const std::string &name) {
  std::optional<long long> out;
  if (!args.is_array() || args.size() < 2) return out;
  for (size_t i = 0; i + 1 < args.size(); ++i)
    if (args[i].is_string() && args[i].get<std::string>() == name) {
      auto v = py_int(args[i + 1]);
      if (v) out = v;
    }
  return out;
}

long long gainer_cut(const json &config, const std::string &profile, bool legacy) {
  json extra = config.contains("extra_args") && truthy(config["extra_args"]) ? config["extra_args"] : json::array();
  auto e = arg_int(extra, "--daytrade-gainers");
  if (e) return *e;
  json profiles = config.contains("profiles") && truthy(config["profiles"]) ? config["profiles"] : json::object();
  json own = profiles.is_object() && profiles.contains(profile) && truthy(profiles[profile]) ? profiles[profile]
                                                                                            : json::array();
  auto o = arg_int(own, "--daytrade-gainers");
  if (o) return *o;
  return legacy ? LEGACY_GAINER_CUT : DEFAULT_GAINER_CUT;
}

// ============================================================================================================
// Estimates
// ============================================================================================================
std::string band(double ts) {
  int m = local(ts).minutes();
  return m < 570 ? "pre" : m < 960 ? "regular" : "post";
}

std::optional<double> percentile(std::vector<double> values, double pct) {
  std::sort(values.begin(), values.end());
  if (values.empty()) return std::nullopt;
  double k = (static_cast<double>(values.size()) - 1) * pct / 100.0;
  size_t lo = static_cast<size_t>(k);
  size_t hi = std::min(lo + 1, values.size() - 1);
  return values[lo] + (values[hi] - values[lo]) * (k - static_cast<double>(lo));
}

static bool usable(const json &h) {
  return h.is_object() && truthy(h.value("duration", json())) && truthy(h.value("use_for_estimate", json()));
}

static HistRun hist_run(const json &h) {
  HistRun r;
  r.start = h.value("start", 0.0);
  r.duration = h["duration"].get<double>();
  r.profile = h.contains("profile") && h["profile"].is_string() ? h["profile"].get<std::string>() : "";
  r.stages = h.contains("stages") ? h["stages"] : json();
  if (h.contains("gainer_cut") && !h["gainer_cut"].is_null()) {
    auto c = py_int(h["gainer_cut"]);
    if (c) r.gainer_cut = c;
  }
  return r;
}

Estimator::Estimator(const json *cfg, const std::vector<json> &hist) : config(cfg) {
  for (auto &h : hist)
    if (usable(h)) history.push_back(hist_run(h));
}

void Estimator::add(const json &record) {
  if (!usable(record)) return;
  history.push_back(hist_run(record));
  if (history.size() > 500) history.erase(history.begin(), history.end() - 500);
  memo_.clear();
}

// A run's duration as if it had run at today's gainer cut (manager.py Estimator._duration)
double Estimator::duration_at(const HistRun &h, long long cut) const {
  long long was;
  if (h.gainer_cut) {
    was = *h.gainer_cut;
  } else {
    json c = json{{"profiles", config->contains("profiles") ? (*config)["profiles"] : json(nullptr)}};
    was = gainer_cut(c, h.profile, true);
  }
  double spg = config->contains("estimate_sec_per_gainer") ? (*config)["estimate_sec_per_gainer"].get<double>() : 1.24;
  return std::max(1.0, h.duration + static_cast<double>(cut - was) * spg);
}

std::vector<double> Estimator::samples(const std::string &profile, std::optional<double> when) const {
  std::vector<const HistRun *> runs;
  for (auto &h : history)
    if (h.profile == profile) runs.push_back(&h);
  size_t n = static_cast<size_t>((*config)["estimate_runs"].get<double>());
  long long cut = gainer_cut(*config, profile);
  auto tail_of = [n, cut, this](const std::vector<const HistRun *> &v) {
    std::vector<double> out;
    size_t from = v.size() > n ? v.size() - n : 0;
    for (size_t i = from; i < v.size(); ++i) out.push_back(duration_at(*v[i], cut));
    return out;
  };
  if (when) {
    std::string b = band(*when);
    std::vector<const HistRun *> same;
    for (auto *h : runs)
      if (band(h->start) == b) same.push_back(h);
    if (static_cast<double>(same.size()) >= (*config)["estimate_min_samples"].get<double>()) return tail_of(same);
  }
  return tail_of(runs);
}

std::optional<double> Estimator::measured(const std::string &profile, std::optional<double> when) const {
  std::string key = profile + "|" + (when ? band(*when) : std::string("-")) + "|" + std::to_string(history.size()) +
                    "|" + std::to_string(gainer_cut(*config, profile));
  auto it = memo_.find(key);
  if (it != memo_.end()) return it->second;
  auto s = samples(profile, when);
  std::optional<double> out;
  if (static_cast<double>(s.size()) >= (*config)["estimate_min_samples"].get<double>())
    out = percentile(s, (*config)["estimate_percentile"].get<double>());
  memo_[key] = out;
  return out;
}

double Estimator::seconds(const std::string &profile, std::optional<double> when) const {
  auto m = measured(profile, when);
  if (m) return *m;
  const json &def = (*config)["default_minutes"];
  for (auto &other : order_of(*config)) {
    if (other == profile) continue;
    auto mo = measured(other, when);
    if (mo && def.contains(other) && truthy(def[other])) {
      double d_other = def[other].get<double>();
      double d_prof = def.contains(profile) ? def[profile].get<double>() : d_other;
      return *mo * d_prof / d_other;
    }
  }
  if (def.contains(profile)) return 60.0 * def[profile].get<double>();
  double mx = 0;
  bool first = true;
  for (auto it = def.begin(); it != def.end(); ++it) {
    double v = it.value().get<double>();
    if (first || v > mx) mx = v;
    first = false;
  }
  return 60.0 * mx;
}

std::map<std::string, double> Estimator::all(std::optional<double> when) const {
  std::map<std::string, double> out;
  for (auto &p : order_of(*config)) out[p] = seconds(p, when);
  return out;
}

std::optional<double> Estimator::tail(const std::string &stage, const std::string &profile) const {
  std::vector<double> tails;
  for (auto &h : history)
    if (h.profile == profile && h.stages.is_object() && h.stages.contains(stage))
      tails.push_back(h.duration - h.stages[stage].get<double>());
  if (tails.empty()) return std::nullopt;
  std::sort(tails.begin(), tails.end());
  return tails[tails.size() / 2];
}

// ============================================================================================================
// Planner
// ============================================================================================================
json Running::to_json() const {
  json j{{"start", start}, {"profile", profile}, {"kind", kind}};
  if (external) {
    j["external"] = true;
    j["pid"] = pid;
  }
  return j;
}

json Decision::to_json() const {
  json j{{"action", action}, {"reason", reason}};
  j["profile"] = profile.empty() ? json(nullptr) : json(profile);
  j["kind"] = kind.empty() ? json(nullptr) : json(kind);
  if (!mark.empty()) j["mark"] = mark;
  return j;
}

static Decision D(const std::string &action, const std::string &reason, const std::string &profile = "",
                  const std::string &kind = "", const std::string &mark = "") {
  return Decision{action, reason, profile, kind, mark};
}

bool Planner::active_day(const Date &day) const {
  return num_in((*config)["days"], day.weekday()) && !str_in((*config)["holidays"], day.iso());
}

// HH:MM of a window or anchor on day: moved on an early close day (market_calendar.h)
double Planner::at(const Date &day, const json &hhmm) const {
  const json &ec = (*config).contains("early_closes") ? (*config)["early_closes"] : json();
  int close = osacal::close_minute(day.iso(), osacal::merge(ec));
  return at_time(day, osacal::shift_hhmm(hhmm.get<std::string>(), close));
}

std::vector<Anchor> Planner::anchors(const Date &day) const {
  std::vector<Anchor> out;
  for (auto &a : (*config)["anchors"]) out.push_back({at(day, a["at"]), a});
  std::stable_sort(out.begin(), out.end(), [](const Anchor &x, const Anchor &y) { return x.t < y.t; });
  return out;
}

std::optional<double> Planner::latest_slot(double now) const {
  Date day = local_day(now);
  for (auto &w : (*config)["windows"]) {
    double s = at(day, w[0]), e = at(day, w[1]);
    double every = w[2].get<double>();
    if (s <= now && now < e) {
      double k = py_floordiv(now - s, every * 60);
      return s + static_cast<double>(static_cast<long long>(k)) * every * 60;
    }
  }
  return std::nullopt;
}

std::optional<double> Planner::next_slot(double now) const {
  Date day = local_day(now);
  std::optional<double> best;
  for (auto &w : (*config)["windows"]) {
    double s = at(day, w[0]), e = at(day, w[1]);
    double every = w[2].get<double>();
    if (now >= e) continue;
    double t = s;
    if (now >= s) {
      double k = py_floordiv(now - s, every * 60);
      t = s + static_cast<double>(static_cast<long long>(k) + 1) * every * 60;
    }
    if (t < e && (!best || t < *best)) best = t;
  }
  return best;
}

static double cfg_num(const json &cfg, const char *key, double fallback) {
  return cfg.contains(key) && cfg[key].is_number() ? cfg[key].get<double>() : fallback;
}

static std::string cfg_str(const json &cfg, const char *key, const char *fallback) {
  return cfg.contains(key) ? pystr(cfg[key]) : std::string(fallback);
}

std::string Planner::wake_held(double now, const View &v) const {
  const json &cfg = *config;
  auto nxt = next_slot(now);
  double quiet = 60 * cfg_num(cfg, "fast_gainers_quiet_min", 4);
  if (nxt && *nxt - now <= quiet)
    return "the " + hms(*nxt).substr(0, 5) + " cadence run is due within " + cfg_str(cfg, "fast_gainers_quiet_min", "4") +
           " min";
  std::vector<double> starts;
  for (double t : v.wake_starts)
    if (t <= now) starts.push_back(t);
  long long cap = static_cast<long long>(cfg_num(cfg, "fast_gainers_max_wakes_per_hour", 4));
  std::vector<double> recent;
  for (double t : starts)
    if (now - t < 3600) recent.push_back(t);
  if (cap >= 0 && static_cast<long long>(recent.size()) >= cap) {
    if (recent.empty()) throw std::runtime_error("min() arg is an empty sequence");
    return sformat("cap: %zu wake runs in the last hour (max %lld), next at ", recent.size(), cap) +
           hms(*std::min_element(recent.begin(), recent.end()) + 3600).substr(0, 5);
  }
  double gap = 60 * cfg_num(cfg, "fast_gainers_min_wake_gap_min", 8);
  if (!starts.empty()) {
    double mx = *std::max_element(starts.begin(), starts.end());
    if (now - mx < gap)
      return "gap: last wake run at " + hms(mx).substr(0, 5) + ", " + cfg_str(cfg, "fast_gainers_min_wake_gap_min", "8") +
             " min apart";
  }
  return "";
}

bool Planner::deadline(double now, double &Dl, double &t, json &a) const {
  for (auto &an : anchors(local_day(now))) {
    if (truthy(an.a.value("finish_before", json())) && an.t > now) {
      Dl = an.t - (*config)["finish_margin_sec"].get<double>();
      t = an.t;
      a = an.a;
      return true;
    }
  }
  return false;
}

std::string Planner::fitting(double now, std::optional<double> limit) const {
  for (auto &p : order_of(*config))
    if (!limit || now + est->seconds(p, now) <= *limit) return p;
  return "";
}

std::string Planner::anchor_profile(double now, const json &anchor) const {
  json within = anchor.value("publish_within_min", json());
  auto order = order_of(*config);
  if (truthy(within)) {
    for (auto &p : order)
      if (est->seconds(p, now) <= within.get<double>() * 60) return p;
    return order.back();
  }
  return order.front();
}

Decision Planner::decide(double now, const View &v) const {
  const json &cfg = *config;
  Date day = local_day(now);
  bool active = active_day(day);
  if (v.running) {
    const Running &r = *v.running;
    if (active) {
      for (auto &an : anchors(day)) {
        double lead = an.t - cfg["preempt_lead_sec"].get<double>();
        if (truthy(an.a.value("preempt", json())) && lead <= now && now < an.t && r.start < lead &&
            (!r.external || truthy(cfg["stop_external"])))
          return D("stop", "the " + pystr(an.a["name"]) + " run must start at " + pystr(an.a["at"]));
      }
    }
    if (!r.external && now - r.start > cfg["max_run_minutes"].get<double>() * 60)
      return D("stop", "ran longer than " + pystr(cfg["max_run_minutes"]) + " min");
    return D("wait", "a run is in progress");
  }
  if (v.draining) return D("idle", "draining: no new runs (code update)");
  if (v.paused) return D("idle", "paused");

  // 1. An anchor run that is due
  if (active) {
    for (auto &an : anchors(day)) {
      double t = an.t;
      if (t <= now && now < t + cfg["late_minutes"].get<double>() * 60 && v.last_ok_start < t &&
          !((v.last_result == "failed" || v.last_result == "busy") && v.last_end >= t &&
            now < v.last_end + cfg["busy_retry_sec"].get<double>()))
        return D("start", pystr(an.a["name"]) + " run at " + pystr(an.a["at"]), anchor_profile(now, an.a),
                 pystr(an.a["name"]));
    }
  }
  // 2. A run asked for by hand
  if (v.request) {
    if (active) {
      for (auto &an : anchors(day)) {
        if (truthy(an.a.value("preempt", json())) && an.t - cfg["preempt_lead_sec"].get<double>() <= now && now < an.t)
          return D("wait", "the requested run waits for the " + pystr(an.a["name"]) + " run at " + pystr(an.a["at"]));
      }
    }
    std::string p;
    if (v.request->contains("profile") && truthy((*v.request)["profile"])) p = pystr((*v.request)["profile"]);
    if (p.empty()) p = "auto";
    if (p == "auto") {
      std::optional<double> limit;
      if (active) {
        double Dl, t;
        json a;
        if (deadline(now, Dl, t, a)) limit = Dl;
      }
      p = fitting(now, limit);
      if (p.empty()) p = order_of(cfg).back();
    }
    return D("start", "requested", p, "manual");
  }
  if (now < v.last_end + cfg["min_gap_sec"].get<double>()) return D("wait", "pause between runs");
  if (v.last_result == "busy" && now < v.last_end + cfg["busy_retry_sec"].get<double>())
    return D("wait", "the run lock was busy, retrying shortly");
  if ((v.last_result == "failed" || v.last_result == "stopped") && now < v.last_end + cfg["fail_retry_sec"].get<double>())
    return D("wait", "the last run failed or was stopped, retrying shortly");

  double Dl = 0, ft = 0;
  json fa;
  bool hasD = active && deadline(now, Dl, ft, fa);
  if (!active) return D("idle", "not a trading day");

  // 3. The pre-anchor run, timed to finish right at D
  std::optional<double> s_pre;
  if (hasD) {
    auto order = order_of(cfg);
    // minus one tick: the loop sees s_pre up to tick_sec late, and the richest profile must still fit by D then
    // (11/11: s_pre 09:27:52, the tick at 09:27:54, full 98 s no longer fit, the others are longer: no pre-open run)
    s_pre = Dl - est->seconds(order[0], now) - cfg["tick_sec"].get<double>();
    std::string key = day.iso() + " " + pystr(fa["at"]);
    auto mk = v.marks.find(key);
    double mark = mk != v.marks.end() ? mk->second : *s_pre;
    if (now >= *s_pre && v.last_ok_start < mark && in_window(now)) {
      std::string p = fitting(now, Dl);
      if (!p.empty())
        return D("start", "pre-" + pystr(fa["name"]) + ": done by " + hms(Dl), p, "pre-" + pystr(fa["name"]), key);
      return D("wait", "too late for a pre-" + pystr(fa["name"]) + " run (none fits by " + hms(Dl) + "); next run at " +
                           pystr(fa["at"]));
    }
  }
  // 4. The cadence
  auto slot = latest_slot(now);
  if (slot && v.last_ok_start < *slot) {
    std::optional<double> limit;
    if (s_pre && now < *s_pre) limit = s_pre;
    else if (hasD) limit = Dl;
    // Python: `limit == s_pre` (None == None counts)
    bool limit_is_pre = limit.has_value() == s_pre.has_value() && (!limit || *limit == *s_pre);
    std::string p = fitting(now, limit);
    if (!p.empty()) return D("start", "cadence slot " + hms(*slot).substr(0, 5), p, "cadence");
    std::string what = limit_is_pre ? "the pre-" + pystr(fa["name"]) + " run at " + hms(s_pre ? *s_pre : 0)
                                    : pystr(fa["at"]);
    return D("wait", "no profile fits before " + what);
  }
  // 5. A fast gainers wake: a new top gainer since the last good run starts a run now, unless the next cadence
  // slot is close anyway or the wake cap holds it
  if (v.gainer_wake != 0 && v.gainer_wake > v.last_ok_start && in_window(now)) {
    std::string held = wake_held(now, v);
    if (!held.empty()) return D("wait", WAKE_HELD + held);
    std::optional<double> limit;
    if (s_pre && now < *s_pre) limit = s_pre;
    else if (hasD) limit = Dl;
    std::string p = fitting(now, limit);
    if (!p.empty()) return D("start", "gainer wake: new gainers since the last run", p, "gainer-wake");
    return D("wait", std::string(WAKE_HELD) + "no profile fits before the next anchor");
  }
  return D("wait", "waiting for the next slot");
}

std::optional<std::pair<double, Decision>> Planner::next_start(double now, const View &v, double horizon) const {
  if (v.running || v.paused || v.draining) return std::nullopt;
  std::set<double> candidates{now};
  Date day = local_day(now);
  auto order = order_of(*config);
  for (int k = 0; k < 5; ++k) {
    Date d = day.add_days(k);
    for (auto &w : (*config)["windows"]) {
      double s = at(d, w[0]), e = at(d, w[1]);
      double step = w[2].get<double>() * 60;
      for (double t = s; t < e; t += step) candidates.insert(t);
    }
    for (auto &an : anchors(d)) {
      candidates.insert(an.t);
      if (truthy(an.a.value("finish_before", json()))) {
        double Dl = an.t - (*config)["finish_margin_sec"].get<double>();
        candidates.insert(Dl - est->seconds(order[0], Dl - 600) - (*config)["tick_sec"].get<double>());
      }
    }
  }
  for (const char *g : {"min_gap_sec", "busy_retry_sec", "fail_retry_sec"})
    candidates.insert(v.last_end + (*config)[g].get<double>());
  for (double t : candidates) {
    if (t < now || t > now + horizon) continue;
    Decision d = decide(t, v);
    if (d.action == "start") return std::make_pair(t, d);
  }
  return std::nullopt;
}

// ============================================================================================================
// Simulation (`plan`)
// ============================================================================================================
std::vector<SimRun> simulate(const json &config, const Date &day,
                             const std::function<double(double, const std::string &)> &duration,
                             const std::vector<json> &history, const std::string &start, const std::string &end,
                             double step) {
  Estimator est(&config, history);
  Planner planner(&config, &est);
  View v;
  std::vector<SimRun> runs;
  double now = at_time(day, start), stop = at_time(day, end);
  long cur = -1;
  while (now <= stop) {
    if (cur >= 0 && now >= runs[cur].end_at) {
      SimRun &c = runs[cur];
      c.end = c.end_at;
      c.outcome = "ok";
      v.running.reset();
      v.last_ok_start = c.start;
      v.last_end = c.end;
      v.last_result = "ok";
      est.add(json{{"start", c.start}, {"duration", c.end - c.start}, {"profile", c.profile}, {"use_for_estimate", true},
                   {"gainer_cut", gainer_cut(config, c.profile)}});
      cur = -1;
    }
    Decision d = planner.decide(now, v);
    if (d.action == "stop" && cur >= 0) {
      SimRun &c = runs[cur];
      c.end = now;
      c.outcome = "stopped";
      c.stop_reason = d.reason;
      v.running.reset();
      v.last_end = now;
      v.last_result = "stopped";
      cur = -1;
      continue;
    }
    if (d.action == "start") {
      SimRun r;
      r.start = now;
      r.profile = d.profile;
      r.kind = d.kind;
      r.reason = d.reason;
      r.end_at = now + duration(now, d.profile);
      runs.push_back(r);
      cur = static_cast<long>(runs.size()) - 1;
      v.running = Running{now, d.profile, d.kind, false, 0};
      v.request.reset();
      if (!d.mark.empty()) v.marks[d.mark] = now;
      if (d.kind == "gainer-wake") v.wake_starts.push_back(now);
    }
    now += step;
  }
  return runs;
}

std::string format_runs(const std::vector<SimRun> &runs) {
  std::string out = sformat("%8s  %8s  %5s  %-7s %-20s outcome", "start", "end", "min", "profile", "kind");
  for (auto &r : runs) {
    std::string mins = r.end ? sformat("%5.1f", (r.end - r.start) / 60) : "    -";
    std::string o = r.outcome.empty() ? "running" : r.outcome;
    if (o == "stopped") o += " (" + r.stop_reason + ")";
    out += "\n" + sformat("%8s  %8s  %s  %-7s %-20s %s", hms(r.start).c_str(), hms(r.end).c_str(), mins.c_str(),
                          r.profile.c_str(), r.kind.c_str(), o.c_str());
  }
  return out;
}

// ============================================================================================================
// Night list
// ============================================================================================================
static const int NIGHT_LAST_START = 3 * 60 + 50;

NightWindow night_window(double now) {
  Local d = local(now);
  int m = d.minutes();
  Date evening = m < 240 ? d.date.add_days(-1) : d.date;
  Date morning = evening.add_days(1);
  while (morning.weekday() >= 5) morning = morning.add_days(1);
  int ew = evening.weekday();
  bool inside = (m >= 1200 || m < NIGHT_LAST_START) && (ew == 6 || ew == 0 || ew == 1 || ew == 2 || ew == 3);
  return {inside, evening, morning};
}

void NightListJob::configure(const json &c) {
  cfg = json{{"enabled", c.value("night_list_enabled", json(true))},
             {"every_min", c.value("night_list_every_min", json(30))},
             {"timeout_sec", c.value("night_list_timeout_sec", json(300))},
             {"script", "{repo}/automate/osa_sip_night_list.sh"}};
}

std::string NightListJob::wake_file() const { return join(data_dir, "news/hot/trader_wake"); }

bool NightListJob::busy(double now, Runner &runner) {
  if (!proc) return false;
  if (proc->poll()) {
    proc.reset();
    return false;
  }
  double limit = cfg["timeout_sec"].get<double>();
  if (now - started > limit + 30) {      // TERM ignored for 30 s: KILL (review round 3: it blocked the job for good)
    log().error("night list pid %ld ignored SIGTERM for 30 s: killing it", proc->pid);
    runner.killpg(proc->pid, SIGKILL);
  } else if (now - started > limit) {
    log().error("night list pid %ld passed its %.0fs limit: stopping it", proc->pid, limit);
    runner.killpg(proc->pid, SIGTERM);
  }
  return true;
}

std::string NightListJob::due(double now, const std::function<bool(const Date &)> &active_day) const {
  if (!truthy(cfg["enabled"])) return "";
  NightWindow w = night_window(now);
  if (!w.inside || (active_day && !active_day(w.morning))) return "";
  if (now - last >= 60 * cfg["every_min"].get<double>()) return "cadence";
  auto mt = mtime(wake_file());
  if (mt && *mt > last) return "news wake";
  return "";
}

std::string NightListJob::tick(double now, const std::function<bool(const Date &)> &active_day, Runner &runner) {
  if (busy(now, runner)) return "";
  std::string why = due(now, active_day);
  if (why.empty()) return "";
  std::string script = cfg["script"].get<std::string>();
  auto pos = script.find("{repo}");
  if (pos != std::string::npos) script.replace(pos, 6, repo);
  Spawn s;
  s.argv = {script};
  makedirs(log_dir);
  s.out_path = join(log_dir, "osa_sip_night_list.log");
  s.cwd = expanduser("~");
  s.tag = "night_list";
  try {
    proc = runner.spawn(s);
  } catch (const SpawnError &e) {
    log().error("night list: could not start %s: %s", script.c_str(), e.what());
    last = now;
    return "";
  }
  started = last = now;
  log().info("night list pass started (%s)", why.c_str());
  return why;
}

// ============================================================================================================
// Fast gainers (manager.py FastGainersJob)
// ============================================================================================================
void FastGainersJob::configure(const json &c) {
  json args = json::array();
  json extra = c.contains("extra_args") && truthy(c["extra_args"]) ? c["extra_args"] : json::array();
  json own = c.contains("fast_gainers_args") && truthy(c["fast_gainers_args"]) ? c["fast_gainers_args"] : json::array();
  for (auto &a : own) args.push_back(a);
  if (extra.is_array())          // the runs' gainer cut (a rollback to 20 lives there): the same cut
    for (size_t i = 0; i + 1 < extra.size(); ++i)
      if (extra[i].is_string() && extra[i].get<std::string>() == "--daytrade-gainers") {
        json n = json::array({"--daytrade-gainers", pystr(extra[i + 1])});
        for (auto &a : args) n.push_back(a);
        args = n;
      }
  cfg = json{{"enabled", c.value("fast_gainers_enabled", json(true))},
             {"every_min", c.value("fast_gainers_every_min", json(5))},
             {"timeout_sec", c.value("fast_gainers_timeout_sec", json(120))},
             {"args", args},
             {"script", "{repo}/automate/osa_sip_fast_gainers.sh"}};
}

std::string FastGainersJob::wake_file() const { return join(out_dir, "wake.json"); }

double FastGainersJob::wake_time() const {
  auto mt = mtime(wake_file());
  return mt ? *mt : 0.0;
}

std::vector<std::pair<json, json>> FastGainersJob::wake_rows() const {
  json doc = read_json(wake_file(), json::object());
  std::vector<std::pair<json, json>> out;
  if (!doc.is_object() || !doc.contains("rows") || !doc["rows"].is_array()) return out;
  for (auto &r : doc["rows"]) {
    if (!r.is_object()) continue;
    json t = r.value("Ticker", json());
    if (truthy(t)) out.push_back({t, r.value("Change", json())});
  }
  return out;
}

static std::string wake_names(const std::vector<std::pair<json, json>> &rows) {
  std::string out;
  for (auto &r : rows) {
    if (!out.empty()) out += ", ";
    std::string t = pystr(r.first);
    double c = 0;
    bool num = false;
    if (r.second.is_number()) {
      c = r.second.get<double>();
      num = true;
    } else if (r.second.is_string()) {
      try {
        size_t used = 0;
        c = std::stod(r.second.get<std::string>(), &used);
        num = true;
      } catch (const std::exception &) {
      }
    }
    if (!r.second.is_null() && num) out += t + " " + sformat("%+.0f", c * 100) + "%";
    else out += t;
  }
  return out.empty() ? "-" : out;
}

// json.dumps of a scalar the way Python writes it (floats by repr, ASCII only)
static std::string pyjson(const json &v) { return v.dump(-1, ' ', true); }

void FastGainersJob::note_held(double now, const std::string &reason) {
  double wake = wake_time();
  std::string kind = reason.substr(0, reason.find(':'));
  kind = kind.substr(0, kind.find(' '));
  if (held_set && held_wake == wake && held_kind == kind) return;
  held_set = true;
  held_wake = wake;
  held_kind = kind;
  auto rows = wake_rows();
  log().info("fast gainers: wake held (%s): %s", reason.c_str(), wake_names(rows).c_str());
  makedirs(out_dir);
  std::string line = "{\"at\": " + pyjson(py_round(now, 1)) + ", \"local\": " +
                     pyjson(strftime_local(now, "%Y-%m-%dT%H:%M:%S")) + ", \"wake_at\": " + pyjson(py_round(wake, 1)) +
                     ", \"reason\": " + pyjson(reason) + ", \"rows\": [";
  for (size_t i = 0; i < rows.size(); ++i)
    line += std::string(i ? ", " : "") + "{\"Ticker\": " + pyjson(rows[i].first) + ", \"Change\": " +
            pyjson(rows[i].second) + "}";
  line += "]}\n";
  std::string path = join(out_dir, "held.jsonl");
  FILE *fp = std::fopen(path.c_str(), "a");
  if (!fp) {
    log().warning("fast gainers: held.jsonl not written (%s)", std::strerror(errno));
    return;
  }
  std::fputs(line.c_str(), fp);
  std::fclose(fp);
}

void FastGainersJob::note_started(double /*now*/) {
  held_set = false;
  log().info("fast gainers: wake run started for %s", wake_names(wake_rows()).c_str());
}

bool FastGainersJob::busy(double now, Runner &runner) {
  if (!proc) return false;
  if (proc->poll()) {
    proc.reset();
    return false;
  }
  double limit = cfg["timeout_sec"].get<double>();
  if (now - started > limit + 30) {      // TERM ignored for 30 s: KILL (review round 3: it blocked the job for good)
    log().error("fast gainers pid %ld ignored SIGTERM for 30 s: killing it", proc->pid);
    runner.killpg(proc->pid, SIGKILL);
  } else if (now - started > limit) {
    log().error("fast gainers pid %ld passed its %.0fs limit: stopping it", proc->pid, limit);
    runner.killpg(proc->pid, SIGTERM);
  }
  return true;
}

bool AiTradePlanJob::busy(double now, Runner &runner) {
  if (!proc) return false;
  if (proc->poll()) {
    proc.reset();
    return false;
  }
  if (now - started > timeout + 30) {
    log().error("agent trade_plan pid %ld ignored SIGTERM for 30 s: killing it", proc->pid);
    runner.killpg(proc->pid, SIGKILL);
  } else if (now - started > timeout) {
    log().error("agent trade_plan pid %ld passed its %.0fs limit: stopping it", proc->pid, timeout);
    runner.killpg(proc->pid, SIGTERM);
  }
  return true;
}

bool AiTradePlanJob::due(double now) const {
  if (now - last < every) return false;
  Date day = local_day(now);
  if (day.weekday() >= 5) return false;
  static const std::vector<std::pair<std::string, std::string>> DAY = {{"04:00", "20:00"}};
  for (const auto &w : windows.empty() ? DAY : windows) {
    try {
      if (at_time(day, w.first) <= now && now < at_time(day, w.second)) return true;
    } catch (const std::exception &) {      // a malformed window is left out (agent.outside_windows)
    }
  }
  return false;
}

bool AiTradePlanJob::tick(double now, Runner &runner, const std::function<bool(const Date &)> &active_day) {
  if (busy(now, runner)) return false;
  Date day = local_day(now);
  // a market holiday (the manager's holidays, else the NYSE list): no trade plans, no nightly review
  static const std::set<std::string> NYSE = {"2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
                                             "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
                                             "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
                                             "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"};
  if ((active_day && !active_day(day)) || NYSE.count(day.iso())) return false;
  if (self_tune && day.weekday() < 5 && tuned_day != day.iso() && at_time(day, "20:15") <= now && now < at_time(day, "21:15")) {
    tuned_day = day.iso();
    return spawn(now, runner, "nightly_tune");
  }
  bool wake = woken(now);
  if (!wake && !due(now)) return false;
  if (wake) log().info("agent: %s: the trade plan runs now", wake_why.c_str());
  last = now;
  return spawn(now, runner, "trade_plan");
}

bool AiTradePlanJob::woken(double now) {
  // each wake file: its newest mtime not seen yet, at most 10 minutes old (the first look only records it)
  auto fresh = [&](const std::string &path, double &seen, double &m) {
    if (path.empty()) return false;
    auto mt = mtime(path);
    m = mt ? *mt : 0;
    if (seen < 0) { seen = m; return false; }
    return m > seen && now - m <= 600;
  };
  double mn = 0, mb = 0;
  bool news = fresh(wake_path, wake_seen, mn), ev = fresh(bus_wake_path, bus_seen, mb);
  if ((!news && !ev) || now - last < wake_min_gap) return false;
  // inside the agent's windows only (due() without its every_min gap)
  double keep = last;
  last = 0;
  bool in_window = due(now);
  last = keep;
  if (!in_window) return false;
  if (news) wake_seen = mn;
  if (ev) bus_seen = mb;
  wake_why = news && ev ? "a news wake and a bus event" : news ? "a news wake" : "a bus event";
  return true;
}

bool AiTradePlanJob::spawn(double now, Runner &runner, const std::string &point) {
  Spawn s;
  s.argv = {join(join(repo, "automate"), "osa_core_agent.sh"), "run", "--core", core, "--point", point};
  makedirs(log_dir);
  s.out_path = join(log_dir, "osa_core_agent.log");
  s.cwd = expanduser("~");
  s.tag = "other:osa_core_agent.sh";
  aikeys::inject(s, key_name);      // D3: the agent's own key to this job only (none for the logged-in CLI)
  try {
    proc = runner.spawn(s);
  } catch (const SpawnError &e) {
    log().error("agent %s: could not start: %s", point.c_str(), e.what());
    return false;
  }
  started = now;
  log().info("agent: %s started", point.c_str());
  return true;
}

// ---- the daily jobs (11/24: the crontab lines moved into the manager): once a market day from "at" for an hour
void DailyJobs::configure(const json &c) {
  jobs = json::array();
  if (c.contains("daily_jobs") && c["daily_jobs"].is_array())
    for (auto &j : c["daily_jobs"])
      if (j.is_object() && j.value("name", json()).is_string() && j.value("script", json()).is_string() &&
          ((j.value("every_min", json()).is_number() && j["every_min"].get<double>() > 0) ||
           (j.value("at", json()).is_string() && osacal::hhmm_minutes(j["at"].get<std::string>()) >= 0)))
        jobs.push_back(j);
}

// 12/04/2026 (personal: the every-minute crontab lines into the managers): supervised_jobs.h's jobs as every_min 1 jobs on
// every day; false: none (their crontab lines back in place)
void DailyJobs::configure_supervised(bool enabled) {
  jobs = json::array();
  if (!enabled) return;
  for (auto &sj : osam::supervised_jobs()) {
    json args = json::array();
    for (size_t i = 1; i < sj.argv.size(); i++) args.push_back(sj.argv[i]);
    jobs.push_back(json{{"name", sj.name}, {"every_min", 1}, {"all_days", true}, {"script", sj.argv[0]}, {"args", args},
                        {"timeout_sec", sj.timeout_sec}, {"needle", sj.needle}});
  }
}

std::string DailyJobs::mark_path(const std::string &name) const { return join(state_dir, name + ".json"); }

void DailyJobs::tick(double now, const std::function<bool(const Date &)> &active_day, Runner &runner) {
  for (auto it = procs.begin(); it != procs.end();) {      // reap and time out
    auto &r = it->second;
    if (auto rc = r.proc->poll()) {
      if (*rc != 0) log().error("%s %s exited %d (see %s)", what.c_str(), it->first.c_str(), *rc, r.log.c_str());
      else if (!r.every) log().info("%s %s done", what.c_str(), it->first.c_str());   // an every_min job: quiet
      it = procs.erase(it);
      continue;
    }
    if (now - r.started > r.timeout + 30) runner.killpg(r.proc->pid, SIGKILL);
    else if (now - r.started > r.timeout) {
      log().error("%s %s passed its %.0fs limit: stopping it", what.c_str(), it->first.c_str(), r.timeout);
      runner.killpg(r.proc->pid, SIGTERM);
    }
    ++it;
  }
  Date day = local_day(now);
  bool market_day = active_day(day);
  for (auto &j : jobs) {
    std::string name = j["name"].get<std::string>();
    if (procs.count(name)) continue;
    if (!market_day && !truthy(j.value("all_days", json(false)))) continue;
    bool every = j.value("every_min", json()).is_number() && j["every_min"].get<double>() > 0;
    std::string at = every ? "every " + py_dumps(j["every_min"]) + " min" : j["at"].get<std::string>();
    std::string mark = mark_path(name);
    if (every) {
      if (now - last_start[name] < 60 * j["every_min"].get<double>()) continue;
      last_start[name] = now;
    } else {
      double t = at_time(day, at);
      if (!(t <= now && now < t + 3600)) continue;
      json last = read_json(mark, json::object());
      if (last.is_object() && last.value("day", std::string()) == day.iso()) continue;   // ran today (kept across restarts)
    }
    std::string script = j["script"].get<std::string>();
    auto pos = script.find("{repo}");
    if (pos != std::string::npos) script.replace(pos, 6, repo);
    Spawn sp;
    sp.argv = {script};
    if (j.contains("args") && j["args"].is_array())
      for (auto &a : j["args"]) {
        std::string v = pystr(a);
        auto p = v.find("{repo}");                       // 12/04/2026: in the args too (the supervised jobs' wrappers)
        if (p != std::string::npos) v.replace(p, 6, repo);
        sp.argv.push_back(v);
      }
    makedirs(log_dir);
    if (marks) makedirs(state_dir);
    sp.out_path = join(log_dir, log_prefix + name + ".log");
    sp.cwd = expanduser("~");
    sp.tag = "other:" + basename(script);
    if (marks) write_json(mark, json{{"day", day.iso()}, {"at", at}});   // one try a day, even when it cannot start (every_min: a record)
    try {
      Run r;
      r.proc = runner.spawn(sp);
      r.started = now;
      r.timeout = j.contains("timeout_sec") && j["timeout_sec"].is_number() ? j["timeout_sec"].get<double>() : 1800;
      r.log = sp.out_path;
      r.every = every;
      procs[name] = r;
      if (!every) log().info("%s %s started (%s)", what.c_str(), name.c_str(), at.c_str());
    } catch (const SpawnError &e) {
      log().error("%s %s: could not start %s: %s", what.c_str(), name.c_str(), script.c_str(), e.what());
    }
  }
}

bool FastGainersJob::due(double now, bool in_window, double last_run_start) const {
  if (!truthy(cfg["enabled"]) || !in_window) return false;
  double gap = 60 * cfg["every_min"].get<double>();
  return now - last >= gap && now - last_run_start >= gap;
}

bool FastGainersJob::tick(double now, bool in_window, double last_run_start, Runner &runner) {
  if (busy(now, runner) || !due(now, in_window, last_run_start)) return false;
  std::string script = cfg["script"].get<std::string>();
  auto pos = script.find("{repo}");
  if (pos != std::string::npos) script.replace(pos, 6, repo);
  Spawn s;
  s.argv = {script, "--out", out_dir};
  for (auto &a : cfg["args"]) s.argv.push_back(pystr(a));
  makedirs(log_dir);
  s.out_path = join(log_dir, "osa_sip_fast_gainers.log");
  s.cwd = expanduser("~");
  s.tag = "other:" + basename(script);
  try {
    proc = runner.spawn(s);
  } catch (const SpawnError &e) {
    log().error("fast gainers: could not start %s: %s", script.c_str(), e.what());
    last = now;
    return false;
  }
  started = last = now;
  log().info("fast gainers pass started");
  return true;
}

// ============================================================================================================
// Dev cores (registry.py: the registry and a dev core's core.json, read the same way)
// ============================================================================================================
static std::string agent_key_gate(const json &manifest) {
  json agent = manifest.value("agent", json::object());
  if (!agent.is_object() || !truthy(agent.value("enabled", json(false)))) return "";
  // owner 12/10/2026, no plaintext keys: a configured agent.key_file, or the old default ~/.config/osa/<key_env in
  // lower case>, is refused with the migration command (cores.h key_gate, plain_keys.h); the key comes only from the
  // manager's private copy that automate/osa_ai_keys.sh hands over from the encrypted secrets store (ai_keys.h, D3:
  // never in this process's environment). Only its presence is checked here.
  json kfj = agent.value("key_file", json(""));
  if (kfj.is_string() && !kfj.get<std::string>().empty()) return plainkeys::refusal("", kfj.get<std::string>());
  if (agent.value("auth", json("api_key")) == json("cli") && agent.value("backend", json("claude_code")) != json("api"))
    return "";   // 11/24: the logged-in Claude Code CLI (as a Remote Control session) instead of a key
  // the agent's own key (agent.key_env, 11/24: another AI agent's), else Anthropic's
  json ke = agent.value("key_env", json(""));
  std::string kname = ke.is_string() && !ke.get<std::string>().empty() ? ke.get<std::string>() : "ANTHROPIC_API_KEY";
  std::string why = plainkeys::refusal(kname, "");
  if (!why.empty()) return why;
  return aikeys::present(kname) ? "" : "no API key";
}

std::vector<std::string> DevCores::tick(double now, const std::string &main, Runner &runner) {
  std::vector<std::shared_ptr<Child>> keep;
  for (auto &c : children)
    if (!c->poll()) keep.push_back(c);
  children = keep;
  if (now - last < interval) return {};
  last = now;
  std::string reg_path = join(main, "cores/registry.json");
  json reg;
  if (exists(reg_path)) {
    std::string err;
    if (!read_json_checked(reg_path, reg, err) || !reg.is_object() || !reg.contains("cores") ||
        !reg["cores"].is_object() || reg["cores"].empty() || !reg.contains("production") ||
        !reg["production"].is_string() || !reg["cores"].contains(reg["production"].get<std::string>())) {
      log().error("dev cores: %s: not a valid registry %s", reg_path.c_str(), err.c_str());
      return {};
    }
  } else {
    return {};                     // default registry: production only
  }
  const auto scripts = std::map<std::string, std::tuple<std::string, std::vector<std::string>, std::string>>{
      {"sip", {"osa_sip_manager.sh", {"ensure"}, "osa_sip_manager"}},
      {"trader", {"osa_sip_trader_manager.sh", {"--mode", "virtual", "ensure"}, "osa_sip_trader_manager/virtual"}}};
  auto &sc = scripts.at(kind);
  std::string production = reg["production"].get<std::string>();
  std::vector<std::string> started;
  std::vector<std::string> names;
  for (auto it = reg["cores"].begin(); it != reg["cores"].end(); ++it)
    if (it.key() != production) names.push_back(it.key());
  std::sort(names.begin(), names.end());
  for (auto &name : names) {
    std::string var = join(join(join(main, "cores"), name), "var");
    std::string mpath = join(join(join(main, "cores"), name), "core.json");
    json manifest = json::object();
    std::string why;
    if (exists(mpath)) {
      std::string err;
      if (!read_json_checked(mpath, manifest, err)) why = "core.json: " + err;
      else if (!manifest.is_object()) why = "core.json: " + mpath + " must hold a JSON object";
    }
    if (why.empty()) {
      std::string node = manifest.contains("node") && truthy(manifest["node"]) ? pystr(manifest["node"]) : "";
      node.erase(0, node.find_first_not_of(" \t\r\n"));
      while (!node.empty() && std::isspace(static_cast<unsigned char>(node.back()))) node.pop_back();
      std::string node_short = node.substr(0, node.find('.'));
      std::string a = node_short, b = this->node;
      std::transform(a.begin(), a.end(), a.begin(), ::tolower);
      std::transform(b.begin(), b.end(), b.begin(), ::tolower);
      // "node": "active" (personal 11/29/2026: the AI traders and the personal core are not DEV, they follow a failover): the
      // core runs wherever this production SIP manager runs, and the node gate lets that run on the active node only
      // (the workstation, or backup while it has taken over), so the core never runs on both nodes at once
      if (node.empty()) why = "its core.json names no node";
      else if (a != b && a != "active") why = "its node is " + node;
    }
    if (!why.empty()) {
      if (skipped[name] != why) log().info("dev core %s: not started on %s (%s)", name.c_str(), this->node.c_str(), why.c_str());
      skipped[name] = why;
      continue;
    }
    // a C++ candidate's trader manager runs the mode its core.json names (virtual, or paper with its own account):
    // a run_mode change is a setting (the old manager ends itself, this starts the new one)
    // managers.cpp: empty (or "all") = this core's SIP and trader managers on osa_prod's C++; else the kinds it names
    // ("sip", "trader"); a kind it does not name is not started here (Python cores run from osa_public)
    auto cpp_kind = [&](const std::string &k) {
      std::string path = join(var, "managers.cpp");
      if (cpp_repo.empty() || !exists(path)) return false;
      std::ifstream f(path);
      std::string w, words;
      bool any = false;
      while (f >> w) {
        if (w[0] == '#') { std::string rest; std::getline(f, rest); continue; }
        any = true;
        if (w == k || w == "all") return true;
      }
      return !any;
    };
    bool cpp_core = cpp_kind(kind);
    if (!cpp_core) {             // PROD starts C++ managers only: a Python core belongs to osa_public (the owner 11/19)
      std::string w = "no var/managers.cpp naming " + kind + ": PROD starts C++ managers only (Python cores run from osa_public)";
      if (skipped[name] != w) log().warning("dev core %s: not started (%s)", name.c_str(), w.c_str());
      skipped[name] = w;
      continue;
    }
    std::string tmode = "virtual";
    if (kind == "trader" && manifest.is_object() && manifest.value("run_mode", std::string()) == "paper") tmode = "paper";
    std::string sub = kind == "trader" ? "osa_sip_trader_manager/" + tmode : std::get<2>(sc);
    Files f(join(var, sub));
    if (exists(join(var, "managers.off")) || lock_pid(f.lock) || lock_pid(f.sup_lock)) {
      skipped.erase(name);
      continue;
    }
    if (kind == "trader" && tmode == "paper") {        // the other mode's manager still ending: wait for it
      Files v(join(var, "osa_sip_trader_manager/virtual"));
      if (lock_pid(v.lock) || lock_pid(v.sup_lock)) continue;
    } else if (kind == "trader") {
      Files pp(join(var, "osa_sip_trader_manager/paper"));
      if (lock_pid(pp.lock) || lock_pid(pp.sup_lock)) continue;
    }
    std::string gate = agent_key_gate(manifest);
    if (!gate.empty()) {
      if (skipped[name] != gate) log().info("dev core %s: not started (%s)", name.c_str(), gate.c_str());
      skipped[name] = gate;
      continue;
    }
    // 11/23/2026: forgotten only here (and while it runs): erased right after the node check, the managers.cpp and
    // key gate skips were logged again every minute (two warnings a minute in osa_sip_manager.log)
    skipped.erase(name);
    Spawn s;
    std::string script = kind == "trader" ? "osa_trader_manager.sh" : "osa_sip_manager.sh";
    s.argv = {join(cpp_repo, "automate/" + script), "--core", name};
    if (kind == "trader") for (auto &x : std::vector<std::string>{"--mode", tmode, "ensure"}) s.argv.push_back(x);
    else for (auto &x : std::get<1>(sc)) s.argv.push_back(x);
    s.env_unset = {"OSA_SIP_MANAGER_DIR", "OSA_TRADER_MANAGER_DIR", "OSA_CORE_MAIN_DATA"};
    s.env_set = {{"OSA_CORE", name}, {"OSA_DATA", main}, {"OSAdata", main}};
    // D3: an AI dev core's manager gets its agent's key (it holds it privately the same way); any other none
    aikeys::inject(s, aikeys::agent_key_name(manifest.value("agent", json::object())));
    makedirs(log_dir);
    s.out_path = join(log_dir, "osa_core_ensure.log");
    s.cwd = expanduser("~");
    s.tag = "dev_core";
    try {
      children.push_back(runner.spawn(s));
    } catch (const SpawnError &e) {
      log().error("dev core %s: could not start its %s manager: %s", name.c_str(), kind.c_str(), e.what());
      continue;
    }
    log().info("dev core %s: its %s manager was not running - started it", name.c_str(), kind.c_str());
    started.push_back(name);
  }
  return started;
}

// ============================================================================================================
// Model params (model_params.py load / load_sip: the same validation)
// ============================================================================================================
std::string params_file() {
  std::string core = getenv_or("OSA_SIP_ENGINE_CORE", getenv_or("OSA_CORE", "main"));
  core.erase(0, core.find_first_not_of(" \t\r\n"));
  while (!core.empty() && std::isspace(static_cast<unsigned char>(core.back()))) core.pop_back();
  if (core.empty()) core = "main";
  std::string data = getenv_or("OSA_DATA", expanduser("~/osa_data"));
  std::string var = getenv_or("OSAvar", join(data, "var"));
  return join(join(join(var, "osa_core_engine"), core), "params.json");
}

static bool is_num(const json &x) { return x.is_number(); }      // nlohmann: a bool is not a number

static bool steps_ok(const json &v) {
  if (!v.is_array() || v.empty()) return false;
  for (auto &p : v)
    if (!p.is_array() || p.size() != 2 || !is_num(p[0]) || !is_num(p[1])) return false;
  return true;
}

static bool steps_desc(const json &v) {
  for (size_t i = 1; i < v.size(); ++i)
    if (v[i][0].get<double>() > v[i - 1][0].get<double>()) return false;
  return true;
}

json load_params(const json &doc) {
  static const json DEFAULTS = json::parse(R"JSON({
    "volume_steps": [[4, 25], [3, 21], [2, 16], [1.5, 10], [1.2, 5]],
    "move_steps": [[0.10, 15], [0.06, 12], [0.03, 8], [0.015, 4]],
    "range_steps": [[0.06, 10], [0.04, 7], [0.025, 4], [0.015, 2]],
    "short_steps": [[0.20, 4], [0.10, 2]],
    "catalyst_tagged": 10, "catalyst_news": 6, "sar_fresh": 10, "sar_aligned": 4,
    "macd_fresh": 10, "macd_rising": 6, "macd_aligned": 3,
    "trend_strong_adx": 25, "trend_adx": 20, "trend_strong": 8, "trend_aligned": 5, "trend_weak": 2,
    "breakout_full": 8, "breakout_near": 3, "breakout_near_long": 0.98, "breakout_near_short": 1.02,
    "squeeze_max": 4, "small_float": 20e6, "small_float_points": 2, "stop_atr": 1.5, "direction_votes": 2})JSON");
  static const json SIP_DEFAULTS = json::parse(R"JSON({
    "dt_move_steps": [[0.12, 25], [0.08, 20], [0.05, 14], [0.03, 8], [0, 3]],
    "dt_volume_steps": [[5, 15], [3, 12], [2, 9], [1.5, 5]],
    "dt_catalyst_tagged": 15, "dt_catalyst_news": 8, "dt_catalyst_earnings": 10, "dt_catalyst_max": 15.0,
    "dt_momentum_ext_steps": [[0.05, 15], [0.02, 10], [0.000001, 5]],
    "dt_momentum_close_steps": [[0.8, 8], [0.6, 4]],
    "dt_setup_points": 10, "dt_setup_scale": 40,
    "dt_small_float": 20e6, "dt_small_float_points": 5, "dt_short_float": 0.15, "dt_short_points": 5,
    "dt_squeeze_max": 10.0, "dt_price_bands": [[1, 10, 10.0], [10, 20, 7.0], [20, 50, 3.0]],
    "dt_rsi_overbought": 85, "dt_rsi_penalty": 8, "dt_gap_adr_x": 2, "dt_gap_penalty": 8,
    "dt_ah_fade": -0.03, "dt_ah_penalty": 15, "dt_dilution_penalty": 15, "dt_bearish_penalty": 10,
    "dt_high_risk_penalty": 15, "dt_high_risk_warnings": 2, "dt_pre_market_ext": 0.02, "dt_session_rvol": 1.5,
    "entry_full_score": 55, "entry_full_rr": 1.5,
    "plan_add_atr": 0.1, "plan_stop_atr": 0.25, "plan_t1_atr": 0.25, "plan_t_step_atr": 0.1,
    "session_move_steps": [[0.20, 35], [0.10, 30], [0.05, 22], [0.02, 14], [0.000001, 6]],
    "session_catalyst": 10.0, "session_day_weight": 0.5, "session_news_weight": 0.5,
    "sl_dip_share": 0.5, "sl_dip_fallback": 0.01, "sl_swing_share": 0.5, "sl_swing_fallback": 0.04,
    "sl_dip_min": 0.003, "sl_dip_max": 0.08, "sl_swing_min": 0.01, "sl_swing_max": 0.25,
    "sl_stop_swing": 0.6, "sl_stop_min": 0.015, "sl_add": 0.4, "sl_targets": [0.5, 1.0, 1.5, 2.0]})JSON");
  static const std::set<std::string> STEPS{"volume_steps", "move_steps", "range_steps", "short_steps"};
  static const std::set<std::string> SIP_STEPS{"dt_move_steps", "dt_volume_steps", "dt_momentum_ext_steps",
                                               "dt_momentum_close_steps", "session_move_steps"};
  static const std::map<std::string, std::pair<double, double>> RANGES = [] {
    std::map<std::string, std::pair<double, double>> r;
    for (auto k : {"catalyst_tagged", "catalyst_news", "sar_fresh", "sar_aligned", "macd_fresh", "macd_rising",
                   "macd_aligned", "trend_strong_adx", "trend_adx", "trend_strong", "trend_aligned", "trend_weak",
                   "breakout_full", "breakout_near", "squeeze_max", "small_float_points"})
      r[k] = {0, 100};
    r["breakout_near_long"] = {0.5, 1};
    r["breakout_near_short"] = {1, 1.5};
    r["small_float"] = {0, 1e12};
    r["stop_atr"] = {0.1, 10};
    r["direction_votes"] = {1, 7};
    return r;
  }();
  if (!doc.is_object()) throw ConfigError("the params file is not a JSON object");
  json out = DEFAULTS;
  // the "sip" block
  json sdoc = doc.contains("sip") ? doc["sip"] : json(nullptr);
  if (sdoc.is_null()) sdoc = json::object();
  if (!sdoc.is_object()) throw ConfigError("\"sip\" must be an object");
  json sip = SIP_DEFAULTS;
  for (auto it = sdoc.begin(); it != sdoc.end(); ++it) {
    const std::string &k = it.key();
    const json &v = it.value();
    if (!SIP_DEFAULTS.contains(k)) continue;
    if (SIP_STEPS.count(k)) {
      if (!steps_ok(v)) throw ConfigError("sip." + k + " must be a list of [threshold, points]");
      if (!steps_desc(v)) throw ConfigError("sip." + k + ": thresholds must go from high to low");
      sip[k] = v;
    } else if (k == "dt_price_bands") {
      if (!v.is_array()) throw ConfigError("sip.dt_price_bands must be a list of [low, high, points]");
      for (auto &b : v)
        if (!b.is_array() || b.size() != 3) throw ConfigError("sip.dt_price_bands must be a list of [low, high, points]");
      json bands = json::array();
      for (auto &b : v) bands.push_back(json::array({b[0], b[1], b[2].get<double>()}));
      sip[k] = bands;
    } else if (k == "sl_targets") {
      if (!v.is_array() || v.size() != 4) throw ConfigError("sip.sl_targets must be 4 numbers");
      sip[k] = v;
    } else {
      if (!is_num(v) || v.get<double>() < -1e12 || v.get<double>() > 1e12) throw ConfigError("sip." + k + " must be a number");
      sip[k] = v;
    }
  }
  out["sip"] = sip;
  for (auto &k : STEPS) {
    if (!doc.contains(k)) continue;
    const json &v = doc[k];
    if (!steps_ok(v)) throw ConfigError(k + " must be a list of [threshold, points]");
    if (!steps_desc(v)) throw ConfigError(k + ": thresholds must go from high to low");
    out[k] = v;
  }
  for (auto &kv : RANGES) {
    if (!doc.contains(kv.first)) continue;
    const json &v = doc[kv.first];
    if (!is_num(v)) throw ConfigError(kv.first + " must be a number");
    double x = v.get<double>();
    if (!(kv.second.first <= x && x <= kv.second.second)) throw ConfigError(kv.first + " out of range");
    if (kv.first == "direction_votes" && x != std::trunc(x)) throw ConfigError(kv.first + " must be a whole number");
    out[kv.first] = v;
  }
  return out;
}

json read_params(const std::string &path, std::string &error) {
  error.clear();
  if (!exists(path)) return load_params(json::object());
  json doc;
  std::string err;
  if (!read_json_checked(path, doc, err)) {
    error = "unreadable: " + err;
    return load_params(json::object());
  }
  try {
    return load_params(doc);
  } catch (const ConfigError &e) {
    error = e.what();
    return load_params(json::object());
  }
}

// ============================================================================================================
// The daemon
// ============================================================================================================
static std::string env_or_default(const char *name, const std::string &fallback) {
  const char *v = std::getenv(name);
  return v ? std::string(v) : fallback;            // os.environ.get(name, default): an empty value counts
}

Manager::Manager(const Files &f, const std::string &cpath, Clock &c, Runner &r, const std::string &data,
                 const std::string &rep, const std::string *auth, const std::string &logd)
    : files(f), clock(c), runner(r) {
  config_explicit = !cpath.empty();
  config_path = cpath.empty() ? files.config() : cpath;
  config = load_config(config_path);
  // the config file's own extra_args, as apply_config sets it on a reload: without it the first tick's
  // refresh_screener put [] in place of the config's extra_args when there is no primary.json (the rule is: no
  // primary.json = the config's extra_args)
  config_extra = config.contains("extra_args") ? config["extra_args"] : json::array();
  data_dir = !data.empty() ? data : getenv_or("OSA_DATA", expanduser("~/osa_data"));
  // osa_prod's own repo (its run script, keys and jobs); never osa_public
  repo = !rep.empty() ? rep : prod_repo_dir();
  auth_file = auth ? *auth : env_or_default("FINVIZ_AUTH", join(repo, "automate/osa_keys.sh"));
  log_dir = !logd.empty() ? logd : getenv_or("OSAlogs", join(data_dir, "logs"));
  auto history = read_history(files.history);
  est = std::make_unique<Estimator>(&config, history);
  planner = std::make_unique<Planner>(&config, est.get());
  for (auto it = history.rbegin(); it != history.rend(); ++it)
    if (it->value("result", json()) == json("ok") || it->value("result", json()) == json("no_score")) {
      view.last_ok_start = (*it)["start"].get<double>();
      break;
    }
  if (!history.empty()) {
    view.last_end = history.back().value("end", 0.0);
    json lr = history.back().value("result", json());
    view.last_result = lr.is_string() ? lr.get<std::string>() : "";
  }
  json saved = read_json(files.state, json::object());
  if (!saved.is_object()) saved = json::object();
  view.paused = truthy(saved.value("paused", json(false)));
  double t0 = clock.now();
  if (saved.contains("marks") && saved["marks"].is_object())
    for (auto it = saved["marks"].begin(); it != saved["marks"].end(); ++it)
      if (it.value().is_number() && it.value().get<double>() > t0 - 86400) view.marks[it.key()] = it.value().get<double>();
  if (saved.contains("wake_starts") && saved["wake_starts"].is_array())
    for (auto &w : saved["wake_starts"])
      if (w.is_number() && w.get<double>() > t0 - 86400) view.wake_starts.push_back(w.get<double>());
  started = t0;
  gate_runner = [this](const std::vector<std::string> &argv) {
    return run_gate(argv, config["gate_timeout_sec"].get<double>());
  };
  if (truthy(config["night_list_enabled"])) {
    night_list = std::make_unique<NightListJob>();
    night_list->configure(config);
    night_list->repo = repo;
    night_list->data_dir = data_dir;
    night_list->log_dir = log_dir;
    night_list->last = saved.contains("night_list_last") && saved["night_list_last"].is_number()
                           ? saved["night_list_last"].get<double>() : 0;
  }
  // a production candidate (its environment activated by mains.cpp / cores.h): its root and production's; the core
  // options and data mode are settings, re-read every tick (refresh_core_settings: no restart)
  {
    std::string md = getenv_or("OSA_CORE_MAIN_DATA"), name = getenv_or("OSA_CORE");
    if (!md.empty() && !name.empty() && realpath_or(md) != realpath_or(data_dir)) {
      core = name;
      main_data = md;
      shadowed = saved.value("shadowed", std::string());
    }
    refresh_core_settings(true);
  }
  // the fast gainer pickup: production, and a candidate core with etc/fast_gainers.on (personal 11/27: catch a spike
  // at its start, not at the next screener run)
  if (!candidate() || exists(join(join(data_dir, "etc"), "fast_gainers.on"))) {
  fast_gainers = std::make_unique<FastGainersJob>();
  fast_gainers->configure(config);
  fast_gainers->repo = repo;
  fast_gainers->log_dir = log_dir;
  fast_gainers->out_dir = join(files.root, "fast_gainers");
  fast_gainers->last = saved.contains("fast_gainers_last") && saved["fast_gainers_last"].is_number()
                           ? saved["fast_gainers_last"].get<double>() : 0;
  }
  if (!candidate()) {     // the production core's jobs
  daily_jobs = std::make_unique<DailyJobs>();               // the production core only
  daily_jobs->repo = repo;
  daily_jobs->log_dir = log_dir;
  daily_jobs->state_dir = join(join(join(data_dir, "var"), "osa_sip_manager"), "daily_jobs");
  daily_jobs->configure(config);
  supervised = std::make_unique<DailyJobs>();               // 12/04/2026: the every-minute crontab lines (supervised_jobs.h)
  supervised->repo = repo;
  supervised->log_dir = log_dir;
  supervised->state_dir = join(join(join(data_dir, "var"), "osa_sip_manager"), "supervised");
  supervised->log_prefix = "osa_sip_job_";
  supervised->what = "supervised job";
  supervised->marks = false;
  supervised->configure_supervised(truthy(config["supervised_jobs"]));
  }
  if (candidate()) night_list.reset();
  if (!candidate()) {
  dev_cores = std::make_unique<DevCores>();
  dev_cores->kind = "sip";
  dev_cores->cpp_repo = prod_repo_dir();          // candidates run on osa_prod's C++ managers only (never osa_public)
  dev_cores->log_dir = log_dir;
  dev_cores->node = getenv_or("DRTRADE_GATE_HOST", short_host());
  dev_cores->node = dev_cores->node.substr(0, dev_cores->node.find('.'));
  }
  config_watch.source = "sip_manager_config";
  config_watch.process = "sip_manager";
  config_watch.data_dir = data_dir;
  config_watch.path_fn = [this] { return config_explicit ? config_path : files.config(); };
  config_watch.load = [](const std::string &p) { return load_config(p); };
  config_watch.apply = [this](const json &j) { apply_config(j); };
}

void Manager::apply_config(const json &c) {
  config = c;                 // est / planner hold a pointer to it
  config_extra = config.contains("extra_args") ? config["extra_args"] : json::array();
  screener_name.clear();
  refresh_screener();
  if (fast_gainers) fast_gainers->configure(config);
  if (daily_jobs) daily_jobs->configure(config);
  if (supervised) supervised->configure_supervised(truthy(config["supervised_jobs"]));
  if (truthy(config["night_list_enabled"])) {
    if (!night_list) {
      night_list = std::make_unique<NightListJob>();
      night_list->repo = repo;
      night_list->data_dir = data_dir;
      night_list->log_dir = log_dir;
    }
    night_list->configure(config);
  } else if (night_list && !night_list->proc) {
    night_list.reset();
  }
}

// ---- the primary screener (personal 12/02/2026: "use different screeners with only 1 as the primary so we don't over
// tax the data feeds"; python/osa_screener/osa_screener.py writes the files): the production core only
void Manager::refresh_screener() {
  if (candidate() || data_dir.empty()) return;
  std::string etc = join(join(data_dir, "etc"), "osa_screeners");
  std::string primary = join(etc, "primary.json");
  json want = config_extra;
  std::string name, err;
  if (exists(primary)) {
    json p;
    if (!read_json_checked(primary, p, err)) {
    } else if (!p.is_object() || !p.contains("primary") || !p["primary"].is_string()) {
      err = primary + ": no \"primary\" name";
    } else {
      name = p["primary"].get<std::string>();
      bool ok = !name.empty() && name.size() <= 80 && name != "primary";
      for (char ch : name) ok = ok && (std::isalnum(static_cast<unsigned char>(ch)) || ch == '_' || ch == '-' || ch == '.');
      json s;
      if (!ok) err = primary + ": bad screener name '" + name + "'";
      else if (!read_json_checked(join(etc, name + ".json"), s, err)) {
      } else if (!s.is_object() || !s.contains("args") || !s["args"].is_array()) {
        err = "screener " + name + ": no \"args\" list";
      } else {
        for (auto &a : s["args"]) if (!a.is_string()) err = "screener " + name + ": every arg must be a string";
        if (err.empty()) want = s["args"];
      }
    }
  }
  if (!err.empty()) {        // keep what the runs use now (the last good primary, or the config's extra_args)
    if (err != screener_err) log().error("primary screener not used: %s (the runs keep %s)", err.c_str(),
                                         screener_name.empty() ? "the config extra_args" : screener_name.c_str());
    screener_err = err;
    return;
  }
  screener_err.clear();
  if (name == screener_name && config["extra_args"] == want) return;
  if (name != screener_name || config["extra_args"] != want)
    log().info("screener for the SIP runs: %s, its options: %s", name.empty() ? "the config extra_args" : name.c_str(),
               py_dumps(want).c_str());
  screener_name = name;
  config["extra_args"] = want;
  if (fast_gainers) fast_gainers->configure(config);
}

bool Manager::acquire() {
  files.create();
  lock_fd = take_lock(files.lock);
  if (lock_fd < 0) return false;
  beat(files);
  config_watch.write_records = write_records;
  config_watch.init(config);
  return true;
}

void Manager::reload() {
  try {
    if (!config_explicit) config_path = files.config();
    apply_config(load_config(config_path));
    log().info("configuration reloaded from %s", config_path.c_str());
  } catch (const std::exception &e) {
    log().error("configuration not reloaded: %s", e.what());
  }
}

void Manager::hot_reload_tick(double /*now*/) {
  try {
    config_watch.poll();
  } catch (const std::exception &e) {
    log().error("settings reload failed: %s", e.what());
  }
  params_tick();
}

void Manager::params_tick() {
  try {
    std::string path = params_file();
    struct stat st;
    std::string stamp = stat(path.c_str(), &st) == 0
                            ? std::to_string(static_cast<long long>(st.st_mtim.tv_sec) * 1000000000LL + st.st_mtim.tv_nsec) +
                                  ":" + std::to_string(st.st_size)
                            : "none";
    std::string last = params_stamp;
    params_stamp = stamp;
    std::string error;
    if (last == "unset" || stamp == last) {
      if (last == "unset") params_last = read_params(path, error);
      return;
    }
    json p = read_params(path, error);
    if (!error.empty()) {
      log().warning("model params %s changed but refused (%s): no new run", path.c_str(), error.c_str());
      return;
    }
    json before = params_last.is_null() ? load_params(json::object()) : params_last;
    json changed = json::object();
    for (auto it = p.begin(); it != p.end(); ++it)
      if (!before.contains(it.key()) || before[it.key()] != it.value())
        changed[it.key()] = json::array({before.contains(it.key()) ? before[it.key()] : json(nullptr), it.value()});
    params_last = p;
    if (changed.empty()) return;
    json doc = read_json(path, json::object());
    std::string text = py_dumps(changed).substr(0, 600);
    log().info("model params changed (version %s): %s - a run now",
               doc.is_object() && doc.contains("version") ? pystr(doc["version"]).c_str() : "0", text.c_str());
    if (!(view.paused || view.draining)) view.request = json{{"profile", "auto"}, {"why", "model params changed"}};
  } catch (const std::exception &e) {
    log().error("model params check failed: %s", e.what());
  }
}

bool Manager::gate_allows(double now) {
  gate = ask_gate(gate, now, gate_command(str(config, "gate"), repo), gate_runner,
                  config["gate_check_sec"].get<double>(), "osa_sip_manager");
  return gate.ok;
}

int Manager::serve() {
  install_signals(true);
  log().info("OSA SIP manager started, pid %d, state in %s", static_cast<int>(getpid()), files.root.c_str());
  while (!exit && !term_flag) {
    if (hup_flag) {
      hup_flag = 0;
      reload();
    }
    beat(files);
    try {
      tick(clock.now());
    } catch (const std::exception &e) {
      log().error("manager tick failed: %s", e.what());
    }
    clock.sleep(config["tick_sec"].get<double>());
  }
  if (proc) stop_run("the manager is stopping");
  write_state(clock.now());
  FILE *fp = std::fopen(files.stopped.c_str(), "w");
  if (fp) {
    std::fprintf(fp, "%.0f\n", wall_now());
    std::fclose(fp);
  }
  log().info("OSA SIP manager stopped");
  return 0;
}

void Manager::tick(double now) {
  read_commands(now);
  hot_reload_tick(now);
  if (!candidate()) {                 // DEV's questions: what is running, may it run a job (cpp/osa_ops/osa_proc.h)
    try {
      int n = osaproc::answer_requests(data_dir, "the production SIP manager");
      if (n) log().info("osa_proc: answered %d request(s)", n);
      for (auto &line : osaproc::enforce_role(data_dir, now)) log().warning("osa_proc: %s", line.c_str());
    } catch (const std::exception &e) {
      log().error("osa_proc requests: %s", e.what());
    }
  }
  reap(now);
  follow_external();
  if (stop_deadline && (!proc || now >= *stop_deadline)) {
    if (proc) stop_run("stop requested (code update)");
    exit = true;
    return;
  }
  refresh_core_settings(false);
  refresh_screener();
  if (candidate() && exists(join(join(data_dir, "var"), "managers.off"))) {      // the core turned off: after its run
    if (!proc) {
      log().warning("managers.off appeared: the core %s is turned off - stopping", core.c_str());
      exit = true;
      return;
    }
  }
  if (fast_gainers) view.gainer_wake = truthy(fast_gainers->cfg["enabled"]) ? fast_gainers->wake_time() : 0.0;
  Decision d = shadow ? shadow_decision(now) : planner->decide(now, view);
  decision = d;
  if (fast_gainers && d.action == "wait" && d.reason.rfind(WAKE_HELD, 0) == 0)
    fast_gainers->note_held(now, d.reason.substr(std::strlen(WAKE_HELD)));
  if (d.action == "stop") {
    if (proc) stop_run(d.reason);
    else if (view.running && view.running->external) stop_external(d.reason);
    now = clock.now();
    reap(now);
    d = shadow ? shadow_decision(now) : planner->decide(now, view);
    decision = d;
  }
  if (!proc && !(view.paused || view.draining)) gate_allows(now);
  if (dev_cores && !(view.paused || view.draining) && gate.ok) {
    try {
      dev_cores->tick(now, data_dir, runner);
    } catch (const std::exception &e) {
      log().error("dev cores: ensure failed: %s", e.what());
    }
  }
  if (night_list && !proc && !(view.paused || view.draining) && gate.ok) {
    try {
      night_list->tick(now, [this](const Date &day) { return planner->active_day(day); }, runner);
    } catch (const std::exception &e) {
      log().error("night list: start failed: %s", e.what());
    }
  }
  if (fast_gainers && !proc && d.action != "start" && !(view.paused || view.draining) && gate.ok &&
      planner->active_day(local_day(now))) {
    try {       // the 5 minute gainer pickup: a light pass of its own, never during a SIP run
      fast_gainers->tick(now, planner->in_window(now), view.last_ok_start, runner);
    } catch (const std::exception &e) {
      log().error("fast gainers: start failed: %s", e.what());
    }
  }
  if (daily_jobs && !(view.paused || view.draining) && gate.ok) {
    try {       // the scoreboard and the bounce list (once a market day): detached, never in the way of a SIP run
      daily_jobs->tick(now, [this](const Date &day) { return planner->active_day(day); }, runner);
    } catch (const std::exception &e) {
      log().error("daily jobs: %s", e.what());
    }
  }
  // the supervised jobs (12/04/2026): the ensures and the step runner the crontab ran every minute. Not while
  // osa_update.sh has cron paused ($OSAvar/osa_update/paused): it stops and starts those managers itself
  if (supervised && !(view.paused || view.draining) && gate.ok &&
      !exists(join(join(join(data_dir, "var"), "osa_update"), "paused"))) {
    try {
      supervised->tick(now, [this](const Date &day) { return planner->active_day(day); }, runner);
    } catch (const std::exception &e) {
      log().error("supervised jobs: %s", e.what());
    }
  }
  if (ai_trade_plan && !(view.paused || view.draining) && gate.ok) {
    try {       // never in the way of the core's own runs: a detached run of its own
      ai_trade_plan->tick(now, runner, [this](const Date &d) { return planner->active_day(d); });
    } catch (const std::exception &e) {
      log().error("agent: trade_plan start failed: %s", e.what());
    }
  }
  if (d.action == "start" && !proc) {
    std::string busy;
    if (!gate.ok) busy = "the node gate (" + gate.reason + ")";
    else busy = production_busy(now);
    if (!busy.empty()) {
      if (yielding != busy) log().info("no run now, giving way to %s", busy.c_str());
      yielding = busy;
    } else {
      yielding.clear();
      launch(now, d);
    }
  }
  write_state(now);
}

void Manager::read_commands(double now) {
  for (auto &cmd : take_commands(files, true)) {
    std::string c = cmd.contains("cmd") && cmd["cmd"].is_string() ? cmd["cmd"].get<std::string>() : "";
    log().info("command: %s", py_dumps(cmd).c_str());
    if (c == "run") {
      json p = cmd.value("profile", json());
      view.request = json{{"profile", truthy(p) ? p : json("auto")}};
    } else if (c == "pause") {
      view.paused = true;
    } else if (c == "resume") {
      view.paused = false;
      view.draining = false;
    } else if (c == "drain") {
      view.draining = true;
    } else if (c == "stop-run") {
      if (proc) stop_run("stopped by hand");
    } else if (c == "reload") {
      reload();
    } else if (c == "stop") {
      view.draining = true;
      json w = cmd.value("wait", json());
      stop_deadline = now + (truthy(w) && w.is_number() ? w.get<double>() : 0.0);
    }
  }
}

void Manager::follow_external() {
  if (proc) return;
  long pid = sip_lock_holder(data_dir);
  if (pid) {
    if (!(view.running && view.running->external)) {
      log().info("another SIP run holds the run lock (pid %ld); waiting for it", pid);
      view.running = Running{clock.now(), "?", "external", true, pid};
    }
  } else if (view.running && view.running->external) {
    log().info("the other SIP run (pid %ld) is done", view.running->pid);
    view.running.reset();
    view.last_end = clock.now();
  }
}

std::vector<std::string> Manager::command(const std::string &profile, const std::vector<std::string> &more) const {
  std::string script = config["run_script"].get<std::string>();
  auto pos = script.find("{repo}");
  if (pos != std::string::npos) script.replace(pos, 6, repo);
  std::vector<std::string> argv{"bash", "-c", "[ -n \"$1\" ] && [ -f \"$1\" ] && . \"$1\"; shift; exec \"$@\"",
                                "osa_sip_run", auth_file, script};
  for (auto &a : config["profiles"][profile]) argv.push_back(pystr(a));
  if (config.contains("extra_args") && config["extra_args"].is_array())
    for (auto &a : config["extra_args"]) argv.push_back(pystr(a));
  for (auto &a : more) argv.push_back(a);
  return argv;
}

void Manager::launch(double now, Decision d) {
  if (!config["profiles"].contains(d.profile)) {
    std::string first = order_of(config).front();
    log().error("unknown profile %s, using %s", d.profile.c_str(), first.c_str());
    d.profile = first;
  }
  std::string stamp = strftime_local(now, "%Y%m%d_%H%M%S");
  makedirs(log_dir);
  std::string out_path = join(log_dir, "run_osa_sip_model_mgr_" + stamp + ".log");
  ::unlink(files.progress.c_str());
  Spawn s;
  std::vector<std::string> more = core_opts;
  if (d.kind == "shadow" && !shadow_next.empty()) {
    more.push_back("--shadow-of");
    more.push_back(join(join(join(main_data, "var"), "osa_sip_run_cpp/driver"), shadow_next));
    shadowed = shadow_next;            // once, even if it fails: the next production run is the next try
  }
  s.argv = command(d.profile, more);
  s.env_set = {{"OSA_SIP_PROGRESS_FILE", files.progress}};
  s.out_path = out_path;
  s.cwd = expanduser("~");
  s.tag = "sip_run:" + d.profile;
  proc = runner.spawn(s);                         // SpawnError: the tick fails and the next one tries again
  double e = est->seconds(d.profile, now);
  run = json{{"pid", proc->pid}, {"start", now}, {"profile", d.profile}, {"kind", d.kind}, {"reason", d.reason},
             {"estimate", e}, {"log", out_path}, {"stages", json::object()}, {"progress", json::object()}};
  view.running = Running{now, d.profile, d.kind, false, 0};
  view.request.reset();
  if (!d.mark.empty()) view.marks[d.mark] = now;
  if (d.kind == "gainer-wake") {
    std::vector<double> keep;
    for (double t : view.wake_starts)
      if (now - t < 86400) keep.push_back(t);
    keep.push_back(now);
    view.wake_starts = keep;
    if (fast_gainers) fast_gainers->note_started(now);
  }
  log().info("started run pid %ld: %s profile, %s (%s), expected %s, log %s", proc->pid, d.profile.c_str(),
             d.kind.c_str(), d.reason.c_str(), fmt_minutes(e).c_str(), out_path.c_str());
}

void Manager::reap(double now) {
  if (!proc) return;
  json p = read_json(files.progress, json());
  if (p.is_object() && !p.empty() && run.is_object() && p.value("time", 0.0) >= run["start"].get<double>() - 1) {
    json stage = p.value("stage", json());
    if (truthy(stage) && stage.is_string() && !run["stages"].contains(stage.get<std::string>()))
      run["stages"][stage.get<std::string>()] = py_round(p.value("time", now) - run["start"].get<double>(), 1);
    run["progress"] = p;
  }
  auto rc = proc->poll();
  if (!rc) return;
  finish(now, *rc);
}

void Manager::finish(double now, int rc, const std::string &res) {
  std::string result = res;
  if (result.empty()) result = (rc == 0 || rc == 2) ? "ok" : rc == 3 ? "busy" : rc == 5 ? "no_score" : "failed";
  double start = run["start"].get<double>();
  double duration = now - start;
  bool timeout = run.contains("timeout") && truthy(run["timeout"]);
  json record{{"start", start}, {"end", now}, {"duration", py_round(duration, 1)}, {"profile", run["profile"]},
              {"kind", run["kind"]}, {"reason", run["reason"]}, {"rc", rc}, {"result", result},
              {"stages", run["stages"]}, {"estimate", py_round(run["estimate"].get<double>(), 1)}, {"log", run["log"]},
              {"use_for_estimate", result == "ok" || timeout},
              {"gainer_cut", gainer_cut(config, run["profile"].get<std::string>())}};
  // exit 2 (SIP review 12/07 rank 20): published, some tickers not analyzed: an ok run with a warning, not a failure
  if (rc == 2 && result == "ok") record["warning"] = "some tickers could not be analyzed";
  append_history(files.history, record);
  est->add(record);
  view.running.reset();
  view.last_end = now;
  view.last_result = result;
  // no_score (exit 5): the slot is done (no 2 min retries) but it is not an ok run: not in the estimates, and three in
  // a row send one alert (review round 3: it was a silent "ok")
  if (result == "ok" || result == "no_score") view.last_ok_start = start;
  no_score_streak = result == "no_score" ? no_score_streak + 1 : (result == "ok" ? 0 : no_score_streak);
  if (no_score_streak == 3) alert_trouble(files, "the SIP manager: 3 runs in a row scored no stock (nothing published; check the bar and profile feeds)", true);
  log().info("run pid %ld finished: %s (exit %d%s) after %s (expected %s)", run["pid"].get<long>(), result.c_str(), rc,
             rc == 2 && result == "ok" ? ", warning: some tickers not analyzed" : "",
             fmt_minutes(duration).c_str(), fmt_minutes(run["estimate"].get<double>()).c_str());
  proc.reset();
  run = json();
  if (result == "ok") push_watchlist();
}

// A core that names a Webull watchlist (etc/webull_watchlist.json, personal 11/25): its picks go to that list after each
// of its ok runs (automate/osa_webull_watchlist.sh; one at a time: a push still going skips this one)
void Manager::push_watchlist() {
  if (!exists(join(join(data_dir, "etc"), "webull_watchlist.json")) && !exists(join(join(data_dir, "etc"), "today_list.json"))) return;
  if (watchlist_proc && !watchlist_proc->poll()) return;
  watchlist_proc.reset();
  Spawn s;
  s.argv = {join(join(repo, "automate"), "osa_webull_watchlist.sh"), "--core", candidate() ? core : std::string("main")};
  makedirs(log_dir);
  s.out_path = join(log_dir, "osa_webull_watchlist.log");
  s.cwd = expanduser("~");
  s.tag = "other:osa_webull_watchlist.sh";
  try {
    watchlist_proc = runner.spawn(s);
    log().info("webull watchlist: push started");
  } catch (const SpawnError &e) {
    log().error("webull watchlist: could not start: %s", e.what());
  }
}

void Manager::stop_run(const std::string &reason) {
  auto p = proc;
  log().warning("stopping run pid %ld: %s", p->pid, reason.c_str());
  run["timeout"] = reason.find("longer than") != std::string::npos;
  double grace = config["stop_grace_sec"].get<double>();
  for (auto sw : std::vector<std::pair<int, double>>{{SIGINT, grace}, {SIGTERM, 5}, {SIGKILL, 5}}) {
    runner.killpg(p->pid, sw.first);
    double deadline = clock.now() + sw.second;
    while (clock.now() < deadline && !p->poll()) clock.sleep(0.2);
    if (p->poll()) break;
  }
  runner.killpg(p->pid, SIGKILL);
  int rc = p->wait();
  finish(clock.now(), rc, "stopped");
}

void Manager::stop_external(const std::string &reason) {
  long pid = view.running->pid;
  if (!pid || pid < 0) return;
  log().warning("stopping the other SIP run, pid %ld: %s", pid, reason.c_str());
  double grace = config["stop_grace_sec"].get<double>();
  for (auto sw : std::vector<std::pair<int, double>>{{SIGINT, grace}, {SIGTERM, 5}, {SIGKILL, 2}}) {
    if (runner.kill(pid, sw.first) != 0) break;
    double deadline = clock.now() + sw.second;
    while (clock.now() < deadline && runner.alive(pid)) clock.sleep(0.2);
    if (!runner.alive(pid)) break;
  }
  clock.sleep(0.5);
  view.running.reset();
  view.last_end = clock.now();
  view.last_result = "stopped";
}

std::optional<double> Manager::eta(double now) const {
  if (!run.is_object()) return std::nullopt;
  json p = run.value("progress", json::object());
  std::string est_profile = run["profile"].get<std::string>();
  double estimate = run["estimate"].get<double>();
  double start = run["start"].get<double>();
  double guess = start + estimate;
  json stage = p.value("stage", json()), done = p.value("done", json()), total = p.value("total", json());
  if (stage.is_string() && (stage == "analyze" || stage == "bars") && truthy(done) && truthy(total) &&
      run["stages"].contains(stage.get<std::string>())) {
    double began = start + run["stages"][stage.get<std::string>()].get<double>();
    double rate = (p["time"].get<double>() - began) / done.get<double>();
    std::string nxt = stage == "analyze" ? "bars" : "timing";
    auto tail = est->tail(nxt, est_profile);
    double t = tail ? *tail : (stage == "analyze" ? 0.4 * estimate : 0.15 * estimate);
    return std::max(now, began + rate * total.get<double>() + t);
  }
  return std::max(now, guess);
}

// The analyzer options of a core.json (sip_settings, then the list sizes)
static std::vector<std::string> manifest_options(const json &m) {
  std::vector<std::string> out;
  if (!m.is_object()) return out;
  if (m.contains("sip_settings") && m["sip_settings"].is_array())
    for (auto &x : m["sip_settings"]) if (x.is_string()) out.push_back(x.get<std::string>());
  if (m.contains("lists") && m["lists"].is_object())
    for (const char *k : {"daytrade_top", "short_top"})
      if (m["lists"].contains(k) && truthy(m["lists"][k])) {
        out.push_back(std::string("--") + (std::string(k) == "daytrade_top" ? "daytrade-top" : "short-top"));
        out.push_back(m["lists"][k].dump());
      }
  return out;
}

// The core's settings from its core.json, re-read on every tick (a change applies to the next run, no restart): a
// candidate's options and data mode; production's options when the registry names a core with a manifest (a
// promoted core)
void Manager::refresh_core_settings(bool first) {
  std::vector<std::string> opts;
  bool sh = false;
  std::string who;
  if (candidate()) {
    json m = read_json(join(data_dir, "core.json"), json::object());
    if (!m.is_object()) m = json::object();
    sh = m.value("data_mode", std::string("shadow")) == "shadow";
    opts = manifest_options(m);
    who = "production candidate " + core;
    // an ai_trader core (agent.enabled + agent.own_trades): its trade plan runs from here (11/24); off again when unset
    json ag = m.value("agent", json::object());
    bool ai = ag.is_object() && truthy(ag.value("enabled", json(false))) && truthy(ag.value("own_trades", json(false)));
    if (ai) {
      if (!ai_trade_plan) {
        ai_trade_plan = std::make_unique<AiTradePlanJob>();
        log().info("agent: %s is an ai_trader core: its trade plan runs every agent.every_min inside its windows", core.c_str());
      }
      ai_trade_plan->repo = repo;
      ai_trade_plan->log_dir = log_dir;
      ai_trade_plan->core = core;
      ai_trade_plan->key_name = aikeys::agent_key_name(ag);
      ai_trade_plan->wake_path = join(join(join(main_data, "news"), "hot"), "trader_wake");
      ai_trade_plan->bus_wake_path = join(join(join(main_data, "news"), "bus"), "wake");
      ai_trade_plan->windows.clear();
      json wj = ag.value("windows", json::array());
      if (wj.is_array())
        for (auto &w : wj)
          if (w.is_array() && w.size() == 2 && w[0].is_string() && w[1].is_string())
            ai_trade_plan->windows.push_back({w[0].get<std::string>(), w[1].get<std::string>()});
      json em = ag.value("every_min", json(10));
      ai_trade_plan->every = em.is_number() && em.get<double>() >= 1 ? em.get<double>() * 60 : AiTradePlanJob::TRADE_PLAN_EVERY;
      ai_trade_plan->self_tune = truthy(ag.value("self_tune", json(false))) || exists(join(join(data_dir, "etc"), "agent_self_tune.on"));
      json ts = ag.value("timeout_sec", json(300));
      ai_trade_plan->timeout = (ts.is_number() ? ts.get<double>() : 300.0) + 120;
    } else if (ai_trade_plan && !ai_trade_plan->busy(clock.now(), runner)) {
      ai_trade_plan.reset();
    }
  } else {
    json reg = read_json(join(data_dir, "cores/registry.json"), json());
    if (reg.is_object() && reg.contains("production") && reg["production"].is_string()) {
      who = "production core " + reg["production"].get<std::string>();
      opts = manifest_options(read_json(join(join(join(data_dir, "cores"), reg["production"].get<std::string>()), "core.json"), json()));
    }
  }
  if (first || opts != core_opts || sh != shadow) {
    if (!who.empty() && (first ? (candidate() || !opts.empty()) : true))
      log().info("%s: %s, its options: %s", who.c_str(), candidate() ? (sh ? "data_mode shadow" : "data_mode independent") : "options",
                 py_dumps(json(opts)).c_str());
    core_opts = opts;
    shadow = sh;
  }
}

// A shadow candidate's next step: a run on production's newest complete C++ run it has not run yet (older ones it
// missed are skipped: only the newest list matters)
Decision Manager::shadow_decision(double) {
  Decision d;
  if (view.paused || view.draining) { d.action = "idle"; d.reason = view.paused ? "paused" : "draining"; return d; }
  if (proc) { d.action = "wait"; d.reason = "a shadow run is going"; return d; }
  std::string root = join(join(main_data, "var"), "osa_sip_run_cpp/driver");
  std::vector<std::string> names;
  DIR *dir = opendir(root.c_str());
  if (dir) {
    while (struct dirent *e = readdir(dir)) {
      std::string n = e->d_name;
      if (n.empty() || n[0] == '.') continue;
      if (exists(join(join(join(root, n), "out"), "lists.json"))) names.push_back(n);
    }
    closedir(dir);
  }
  std::sort(names.begin(), names.end());
  if (names.empty() || names.back() <= shadowed) { d.action = "idle"; d.reason = "no new run from production"; return d; }
  shadow_next = names.back();
  d.action = "start";
  d.reason = "shadow of production's run " + shadow_next;
  d.profile = order_of(config).front();
  d.kind = "shadow";
  return d;
}

// Why a candidate waits now ('' when it may start a run): production's SIP run holds its run lock, or (an independent
// candidate, which makes data calls) a production anchor run is close. Always '' for the production core.
std::string Manager::production_busy(double now) const {
  if (!candidate()) return "";
  if (lock_pid(join(join(join(main_data, "screeners"), "sip"), ".osa_sip.lock"))) return "the production core is running";
  if (shadow) return "";
  double before = config.value("core_yield_before_min", 10.0) * 60, after = config.value("core_yield_after_min", 5.0) * 60;
  if (config.contains("anchors") && config["anchors"].is_array()) {
    Date day = local_day(now);
    for (auto &a : config["anchors"]) {
      if (!a.is_object() || !truthy(a.value("finish_before", json(false)))) continue;
      std::string hhmm = a.value("at", std::string());
      if (hhmm.size() < 4) continue;
      double t = at_time(day, hhmm);
      if (t - before <= now && now < t + after) return "the production core's " + a.value("name", std::string("anchor")) + " run at " + hhmm;
    }
  }
  return "";
}

void Manager::write_state(double now) {
  json state{{"pid", getpid()}, {"started", started}, {"updated", now}, {"paused", view.paused},
             {"draining", view.draining}, {"shadow", shadow}, {"shadowed", shadowed}, {"yielding", yielding},
             {"gate", gate.to_json()}, {"agent_marks", json::object()},
             {"night_list_last", night_list ? night_list->last : 0.0},
             {"fast_gainers_last", fast_gainers ? fast_gainers->last : 0.0}, {"run", nullptr}, {"external", nullptr},
             {"next", nullptr}};
  json marks = json::object();
  for (auto &kv : view.marks) marks[kv.first] = kv.second;
  state["marks"] = marks;
  state["wake_starts"] = view.wake_starts;
  state["decision"] = decision ? json{{"action", decision->action}, {"reason", decision->reason}} : json(nullptr);
  json estimates = json::object();
  for (auto &kv : est->all(now)) estimates[kv.first] = py_round(kv.second, 1);
  state["estimates"] = estimates;
  if (run.is_object()) {
    json r = json::object();
    for (auto k : {"pid", "start", "profile", "kind", "reason", "estimate", "log", "stages", "progress"}) r[k] = run[k];
    auto e = eta(now);
    r["eta"] = e ? json(*e) : json(nullptr);
    state["run"] = r;
  } else if (view.running && view.running->external) {
    state["external"] = view.running->to_json();
  } else {
    auto n = planner->next_start(now, view);
    if (n)
      state["next"] = json{{"time", n->first}, {"profile", n->second.profile}, {"kind", n->second.kind},
                           {"reason", n->second.reason}};
  }
  json sup = json::array();                  // the needles of the supervised jobs it runs (osa_ready, the steps' checks)
  if (supervised)
    for (auto &j : supervised->jobs) sup.push_back(j.value("needle", std::string()));
  state["supervised"] = sup;
  auto last = read_history(files.history, 1);
  state["last"] = last.empty() ? json(nullptr) : last.back();
  if (!write_json(files.state, state)) log().error("could not write %s", files.state.c_str());
}

// ============================================================================================================
// Command line
// ============================================================================================================
std::string describe_status(const json &state, long running_pid, double now) {
  std::vector<std::string> lines;
  if (!running_pid) {
    lines.push_back("Manager: NOT RUNNING");
  } else {
    std::string flags = std::string(truthy(state.value("paused", json(false))) ? " PAUSED" : "") +
                        (truthy(state.value("draining", json(false))) ? " DRAINING" : "");
    lines.push_back(sformat("Manager: running, pid %ld, since %s%s", running_pid,
                            strftime_local(state.value("started", now), "%m/%d %H:%M").c_str(), flags.c_str()));
  }
  json r = state.value("run", json());
  if (r.is_object() && running_pid) {
    json p = r.value("progress", json::object());
    std::string prog = p.is_object() ? p.value("stage", std::string("start")) : "start";
    if (p.is_object() && truthy(p.value("total", json())))
      prog += " " + pystr(p.value("done", json(0))) + "/" + pystr(p["total"]);
    if (p.is_object() && truthy(p.value("ticker", json()))) prog += " (" + pystr(p["ticker"]) + ")";
    json e = r.value("eta", json());
    lines.push_back(sformat("Run:     pid %s, %s profile, %s (%s)", pystr(r["pid"]).c_str(), pystr(r["profile"]).c_str(),
                            pystr(r["kind"]).c_str(), pystr(r["reason"]).c_str()));
    lines.push_back(sformat("         started %s, up %s, stage %s", hms(r["start"].get<double>()).c_str(),
                            fmt_minutes(now - r["start"].get<double>()).c_str(), prog.c_str()));
    std::string in = e.is_number() ? " (in " + fmt_minutes(std::max(0.0, e.get<double>() - now)) + ")" : "";
    lines.push_back(sformat("         expected %s, ETA %s%s", fmt_minutes(r["estimate"].get<double>()).c_str(),
                            hms(e.is_number() ? e.get<double>() : 0).c_str(), in.c_str()));
    lines.push_back("         log " + pystr(r["log"]));
  } else if (truthy(state.value("external", json())) && running_pid) {
    json x = state["external"];
    lines.push_back(sformat("Run:     another SIP run (not started by the manager), pid %s, seen since %s",
                            pystr(x.value("pid", json())).c_str(), hms(x.value("start", 0.0)).c_str()));
  } else {
    lines.push_back("Run:     none");
  }
  json n = state.value("next", json());
  if (n.is_object() && running_pid)
    lines.push_back(sformat("Next:    %s %s profile, %s (%s)", hms(n["time"].get<double>()).c_str(),
                            pystr(n["profile"]).c_str(), pystr(n["kind"]).c_str(), pystr(n["reason"]).c_str()));
  json d = state.value("decision", json());
  if (d.is_object() && running_pid)
    lines.push_back(sformat("Now:     %s - %s", pystr(d["action"]).c_str(), pystr(d["reason"]).c_str()));
  json g = state.value("gate", json::object());
  if (running_pid && g.is_object() && !truthy(g.value("ok", json(true))))
    lines.push_back(sformat("Gate:    NO RUNS ON THIS NODE: %s (asked %s)", pystr(g.value("reason", json())).c_str(),
                            g.value("checked", json()).is_number() ? hms(g["checked"].get<double>()).c_str() : "?"));
  json es = state.value("estimates", json::object());
  if (es.is_object() && !es.empty()) {
    std::vector<std::pair<std::string, double>> v;
    for (auto it = es.begin(); it != es.end(); ++it) v.push_back({it.key(), it.value().get<double>()});
    std::stable_sort(v.begin(), v.end(), [](auto &a, auto &b) { return a.second > b.second; });
    std::string s;
    for (size_t i = 0; i < v.size(); ++i) s += (i ? ", " : "") + v[i].first + " " + fmt_minutes(v[i].second);
    lines.push_back("Expected run time: " + s);
  }
  json last = state.value("last", json());
  if (last.is_object())
    lines.push_back(sformat("Last run: %s-%s %s %s: %s (exit %s%s), %s",
                            strftime_local(last["start"].get<double>(), "%m/%d %H:%M:%S").c_str(),
                            hms(last["end"].get<double>()).c_str(), pystr(last["profile"]).c_str(),
                            pystr(last["kind"]).c_str(), pystr(last["result"]).c_str(), pystr(last["rc"]).c_str(),
                            last.contains("warning") ? (", " + pystr(last["warning"])).c_str() : "",
                            fmt_minutes(last["duration"].get<double>()).c_str()));
  std::string out;
  for (size_t i = 0; i < lines.size(); ++i) out += (i ? "\n" : "") + lines[i];
  return out;
}

}  // namespace sip
}  // namespace osam
