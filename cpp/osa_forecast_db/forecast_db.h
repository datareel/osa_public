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
// forecast_db.h: the OSA forecast database - a DataReel 7 object
// database of the forecast cone, one POD per ET trading day, on the
// news database's object layer (cpp/osa_news_db, the learning
// database's layout: forecast_objects.h, forecast_store.h):
//
//   ForecastDay > ForecastSession (pre, regular, post) > Forecast >
//   ForecastHorizon (5, 15, 30, 60 min) and Score (a horizon / the plan)
//
// Every object is a typed gxPersistent with a plain-words narrative
// built from its own members (forecast_narrative.h). Readers load the
// objects; no JSON is stored or parsed by them.
//
// Where things are:
//   $OSA_DATA/proc/osa_forecast/<day>/forecasts.jsonl  the cone's lines (osa_sip_cone): the input, kept
//   $OSA_DATA/proc/osa_forecast/<day>/scores.jsonl     the scorer's lines (score.py): the input, kept
//   <var>/osa_forecast/oodb/YYYY/MM/DD/                one day's POD: objects.gxd, by_event / by_ticker /
//                                                      by_class .btx, commit.bin, forecast.jnl
//   <var>/osa_forecast/oodb/forecast.lock, sources.json  one writer; how far each input was read, the exports
//   <db>/forecast/export/YYYY/MM/DD.txt                a closed day's text export (DD.v2.txt ... when it
//                                                      changes): the protected copy, imported back day by day
//
// A line is looked up by its event id before it is written, so reading
// a file again adds nothing. The JSONL stays the master copy the
// database is rebuilt from (--rebuild); the Python scorer reads it, not
// the database.
// ----------------------------------------------------------- //
#ifndef OSA_FORECAST_DB_H
#define OSA_FORECAST_DB_H

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include <unistd.h>

#include "nlohmann/json.hpp"
#include "osa_platform.h"
#include "news_sha256.h"
#include "forecast_objects.h"
#include "forecast_narrative.h"
#include "forecast_store.h"

namespace fcdb {

using json = nlohmann::json;
namespace fs = std::filesystem;

static const int HORIZON_MIN[4] = {5, 15, 30, 60};

inline int64_t now_us() { return newsdb::now_us(); }

// ----------------------------------------------------------- //
// ET wall clock -> UTC without the process time zone (US rules:
// EDT from the second Sunday of March 02:00 to the first Sunday of
// November 02:00)
// ----------------------------------------------------------- //
inline int64_t days_from_civil(int y, int m, int d) {
  y -= m <= 2;
  int64_t era = (y >= 0 ? y : y - 399) / 400;
  int64_t yoe = y - era * 400, doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
  int64_t doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return era * 146097 + doe - 719468;
}

inline int nth_sunday(int y, int m, int n) {   // the day of the month
  int64_t first = days_from_civil(y, m, 1);
  int wd = (int)(((first + 4) % 7 + 7) % 7);   // 0 = Sunday (1970-01-01 was a Thursday)
  return 1 + (7 - wd) % 7 + 7 * (n - 1);
}

inline void civil_from_days(int64_t z, int &y, int &m, int &d) {
  z += 719468;
  int64_t era = (z >= 0 ? z : z - 146096) / 146097, doe = z - era * 146097;
  int64_t yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
  int64_t doy = doe - (365 * yoe + yoe / 4 - yoe / 100), mp = (5 * doy + 2) / 153;
  d = (int)(doy - (153 * mp + 2) / 5 + 1);
  m = (int)(mp < 10 ? mp + 3 : mp - 9);
  y = (int)(yoe + era * 400 + (m <= 2));
}

// wall: the ET wall clock in seconds, as if it were UTC
inline bool et_dst(int64_t wall) {
  int64_t days = wall >= 0 ? wall / 86400 : (wall - 86399) / 86400;
  int y, m, d;
  civil_from_days(days, y, m, d);
  int64_t start = days_from_civil(y, 3, nth_sunday(y, 3, 2)) * 86400 + 2 * 3600;
  int64_t end = days_from_civil(y, 11, nth_sunday(y, 11, 1)) * 86400 + 2 * 3600;
  return wall >= start && wall < end;
}

// 'YYYY-MM-DD[ HH:MM[:SS]]' (ET) -> UTC microseconds; 0 when it is not a time
inline int64_t et_us(const std::string &s) {
  int y, mo, d, h = 0, mi = 0, sec = 0;
  if(s.size() < 10 || sscanf(s.c_str(), "%4d-%2d-%2d", &y, &mo, &d) != 3) return 0;
  if(s.size() >= 16) sscanf(s.c_str() + 11, "%2d:%2d:%2d", &h, &mi, &sec);
  int64_t wall = days_from_civil(y, mo, d) * 86400 + h * 3600 + mi * 60 + sec;
  return (wall + (et_dst(wall) ? 4 : 5) * 3600) * 1000000;
}

inline std::string et_today() {
  int64_t utc = now_us() / 1000000, wall = utc - 4 * 3600;
  if(!et_dst(wall)) wall = utc - 5 * 3600;
  int y, m, d;
  civil_from_days(wall >= 0 ? wall / 86400 : (wall - 86399) / 86400, y, m, d);
  char b[16];
  snprintf(b, sizeof(b), "%04d-%02d-%02d", y, m, d);
  return b;
}

inline bool iso_day(const std::string &s) {
  return s.size() == 10 && s[4] == '-' && s[7] == '-' && isdigit((unsigned char)s[0]) && isdigit((unsigned char)s[9]);
}

// ----------------------------------------------------------- //
// Paths
// ----------------------------------------------------------- //
inline std::string db_dir(const std::string &var) { return var + "/osa_forecast/oodb"; }

inline std::string day_dir(const std::string &root, const std::string &day) {
  return root + "/" + day.substr(0, 4) + "/" + day.substr(5, 2) + "/" + day.substr(8, 2);
}

inline std::string export_root(const std::string &db) { return db + "/forecast/export"; }
inline std::string export_file(const std::string &db, const std::string &day) {
  return day_dir(export_root(db), day) + ".txt";
}

// The days the database holds (YYYY/MM/DD folders with a data file), oldest first
inline std::vector<std::string> db_days(const std::string &root) {
  std::vector<std::string> out;
  std::error_code ec;
  if(!fs::exists(root, ec)) return out;
  for(auto &y : fs::directory_iterator(root, ec)) {
    if(!y.is_directory() || y.path().filename().string().size() != 4) continue;
    for(auto &m : fs::directory_iterator(y.path(), ec)) {
      if(!m.is_directory()) continue;
      for(auto &d : fs::directory_iterator(m.path(), ec)) {
        std::string day = y.path().filename().string() + "-" + m.path().filename().string() + "-" +
                          d.path().filename().string();
        if(iso_day(day) && fs::exists(d.path().string() + "/objects.gxd", ec)) out.push_back(day);
      }
    }
  }
  std::sort(out.begin(), out.end());
  return out;
}

inline std::vector<std::string> jsonl_files(const std::string &data) {
  std::vector<std::string> out;
  std::error_code ec;
  std::string root = data + "/proc/osa_forecast";
  if(!fs::exists(root, ec)) return out;
  for(auto &e : fs::directory_iterator(root, ec)) {
    if(!e.is_directory() || !iso_day(e.path().filename().string())) continue;
    for(const char *f : {"/forecasts.jsonl", "/scores.jsonl"})
      if(fs::exists(e.path().string() + f, ec)) out.push_back(e.path().string() + f);
  }
  std::sort(out.begin(), out.end());   // a day's forecasts before its scores
  return out;
}

// ----------------------------------------------------------- //
// JSON (the input lines) -> objects
// ----------------------------------------------------------- //
inline std::string jstr(const json &j, const char *k) {
  auto it = j.find(k);
  return it != j.end() && it->is_string() ? it->get<std::string>() : std::string();
}
inline double jnum(const json &j, const char *k, double def = NONE) {
  auto it = j.find(k);
  if(it == j.end() || it->is_null()) return def;
  if(it->is_number()) return it->get<double>();
  if(it->is_boolean()) return it->get<bool>() ? 1.0 : 0.0;
  return def;
}
inline int64_t jint(const json &j, const char *k, int64_t def) {
  double v = jnum(j, k);
  return has(v) ? (int64_t)std::llround(v) : def;
}

inline std::string day_event(const std::string &day) { return "fcday:" + day; }
inline std::string session_event(const std::string &day, const std::string &k) { return "fcsession:" + day + ":" + k; }
inline std::string forecast_event(const std::string &id) { return "forecast:" + id; }
inline std::string horizon_event(const std::string &id, int h) { return "horizon:" + id + ":" + std::to_string(h); }
inline std::string score_event(const std::string &id) { return "score:" + id; }

inline void forecast_from(const json &j, Forecast &f) {
  f.id = jstr(j, "id"); f.day = jstr(j, "day"); f.stamp = jstr(j, "stamp"); f.ticker = jstr(j, "ticker");
  f.session = jstr(j, "session"); f.origin_time = jstr(j, "origin_time"); f.model_version = jstr(j, "model_version");
  if(f.origin_time.empty()) f.origin_time = jstr(j, "event_time");
  f.origin_price = jnum(j, "origin_price", 0); f.sigma_5m = jnum(j, "sigma_5m", 0);
  f.baseline = jint(j, "baseline", 0);
  f.p_up_60 = jnum(j, "p_up_60"); f.p_t1_first = jnum(j, "p_t1_first"); f.p_new_high = jnum(j, "p_new_high");
  f.worst_dip_pct = jnum(j, "worst_dip_pct");
  f.window_min = jint(j, "window_min", 0); f.last_horizon = jint(j, "last_horizon", 0);
  auto lv = j.find("levels");
  if(lv != j.end() && lv->is_object()) {
    f.buy_start = jnum(*lv, "buy_start"); f.t1 = jnum(*lv, "t1"); f.t2 = jnum(*lv, "t2"); f.t3 = jnum(*lv, "t3");
    f.stop = jnum(*lv, "stop");
  }
  f.event_id = forecast_event(f.id);
  f.time_us = et_us(f.origin_time);
}

inline bool horizon_from(const json &j, int h, const Forecast &f, ForecastHorizon &o) {
  auto hz = j.find("horizons");
  if(hz == j.end() || !hz->is_object()) return false;
  auto n = hz->find(std::to_string(h));
  if(n == hz->end() || !n->is_object()) return false;
  o.minutes = h;
  o.cut = jint(*n, "cut", 0);
  o.sigma = jnum(*n, "sigma");
  o.q10 = jnum(*n, "q10"); o.q25 = jnum(*n, "q25"); o.q50 = jnum(*n, "q50"); o.q75 = jnum(*n, "q75");
  o.q90 = jnum(*n, "q90");
  auto b = n->find("base");
  if(b != n->end() && b->is_array() && b->size() == 5) {
    double *dst[5] = {&o.b10, &o.b25, &o.b50, &o.b75, &o.b90};
    for(int i = 0; i < 5; i++) *dst[i] = (*b)[i].is_number() ? (*b)[i].get<double>() : NONE;
  }
  o.p_up = jnum(*n, "p_up");
  o.origin_price = f.origin_price;
  o.event_id = horizon_event(f.id, h);
  o.time_us = f.time_us + (int64_t)h * 60 * 1000000;
  return true;
}

inline void score_from(const json &j, Score &s) {
  s.id = jstr(j, "id"); s.forecast_id = jstr(j, "forecast_id"); s.day = jstr(j, "day"); s.ticker = jstr(j, "ticker");
  s.session = jstr(j, "session"); s.event_time = jstr(j, "event_time");
  auto h = j.find("horizon");
  if(h != j.end()) s.horizon = h->is_string() ? h->get<std::string>() : h->is_number() ? std::to_string(h->get<int64_t>()) : "";
  s.baseline = jint(j, "baseline", 0);
  s.price = jnum(j, "price"); s.z = jnum(j, "z"); s.rank = jnum(j, "rank"); s.pinball = jnum(j, "pinball");
  s.interval = jnum(j, "interval"); s.base_interval = jnum(j, "base_interval");
  s.in50 = jint(j, "in50", -1); s.in80 = jint(j, "in80", -1); s.base_in80 = jint(j, "base_in80", -1);
  s.window_min = jint(j, "window_min", 0); s.new_high = jint(j, "new_high", -1); s.t1_first = jint(j, "t1_first", -1);
  s.dip_pct = jnum(j, "dip_pct"); s.worst_dip_pct = jnum(j, "worst_dip_pct"); s.p_new_high = jnum(j, "p_new_high");
  s.p_t1_first = jnum(j, "p_t1_first");
  s.event_id = score_event(s.id);
  s.time_us = et_us(s.event_time);
}

inline void tally_forecast(Tally &t, const Forecast &f, int horizons) {
  t.forecasts++; t.horizons += horizons;
  if(f.baseline) t.baseline++;
}

inline void tally_score(Tally &t, const Score &s) {
  if(s.plan()) {
    t.plans++;
    if(s.new_high == 1) t.new_high++;
    if(s.t1_first >= 0) { t.t1_tried++; if(s.t1_first == 1) t.t1_first++; }
    return;
  }
  if(s.baseline) return;
  t.scored++;
  if(s.in50 == 1) t.in50++;
  if(s.in80 == 1) t.in80++;
  if(s.base_in80 == 1) t.base_in80++;
  if(has(s.interval)) t.interval += s.interval;
  if(has(s.base_interval)) t.base_interval += s.base_interval;
}

// ----------------------------------------------------------- //
// Objects -> JSON (the --query output: the dev / Python interchange)
// ----------------------------------------------------------- //
inline json num(double v) { return has(v) ? json(v) : json(nullptr); }
inline json num_int(double v) {
  if(!has(v)) return json(nullptr);
  return v == std::floor(v) && std::fabs(v) < 9e15 ? json((int64_t)v) : json(v);
}

inline json to_json(const Forecast &f, const std::vector<ForecastHorizon> &hz) {
  json j;
  j["type"] = "forecast"; j["id"] = f.id; j["day"] = f.day; j["stamp"] = f.stamp; j["event_time"] = f.origin_time;
  j["model_version"] = f.model_version; j["ticker"] = f.ticker; j["session"] = f.session;
  j["origin_time"] = f.origin_time; j["origin_price"] = f.origin_price; j["sigma_5m"] = f.sigma_5m;
  j["baseline"] = (bool)f.baseline;
  json h = json::object();
  for(auto &x : hz) {
    json n;
    n["cut"] = (bool)x.cut;
    if(!x.cut) {
      n["sigma"] = num(x.sigma);
      n["q10"] = num(x.q10); n["q25"] = num(x.q25); n["q50"] = num(x.q50); n["q75"] = num(x.q75); n["q90"] = num(x.q90);
      n["base"] = json::array({num(x.b10), num(x.b25), num(x.b50), num(x.b75), num(x.b90)});
      n["p_up"] = num(x.p_up);
    }
    h[std::to_string(x.minutes)] = n;
  }
  j["horizons"] = h;
  j["p_up_60"] = num(f.p_up_60); j["p_t1_first"] = num(f.p_t1_first); j["p_new_high"] = num(f.p_new_high);
  j["worst_dip_pct"] = num(f.worst_dip_pct); j["window_min"] = f.window_min;
  j["last_horizon"] = f.last_horizon ? json(f.last_horizon) : json(nullptr);
  j["levels"] = {{"buy_start", num(f.buy_start)}, {"t1", num(f.t1)}, {"t2", num(f.t2)}, {"t3", num(f.t3)},
                 {"stop", num(f.stop)}};
  j["narrative"] = f.narrative;
  return j;
}

inline json to_json(const Score &s) {
  json j;
  j["type"] = "score"; j["id"] = s.id; j["forecast_id"] = s.forecast_id; j["day"] = s.day; j["ticker"] = s.ticker;
  j["session"] = s.session; j["event_time"] = s.event_time;
  bool numeric = !s.horizon.empty() && std::all_of(s.horizon.begin(), s.horizon.end(), ::isdigit);
  j["horizon"] = numeric ? json(std::stoll(s.horizon)) : json(s.horizon);
  j["baseline"] = (bool)s.baseline;
  if(s.plan()) {
    j["window_min"] = s.window_min; j["dip_pct"] = num(s.dip_pct); j["worst_dip_pct"] = num(s.worst_dip_pct);
    if(s.new_high >= 0) j["new_high"] = s.new_high;
    j["p_new_high"] = num(s.p_new_high);
    if(s.t1_first >= 0) { j["t1_first"] = s.t1_first; j["p_t1_first"] = num(s.p_t1_first); }
  } else {
    j["price"] = num(s.price); j["z"] = num(s.z); j["rank"] = num_int(s.rank);
    j["in50"] = s.in50; j["in80"] = s.in80; j["base_in80"] = s.base_in80;
    j["pinball"] = num(s.pinball); j["interval"] = num(s.interval); j["base_interval"] = num(s.base_interval);
  }
  j["narrative"] = s.narrative;
  return j;
}

// A Forecast's horizons: its ForecastHorizon children, in order
inline std::vector<ForecastHorizon> horizons_of(DayStore &st, const Object &f) {
  std::vector<ForecastHorizon> out;
  for(int64_t a = f.first_child; a; ) {
    auto o = st.read(a);
    if(!o) break;
    if(o->cls == CLS_HORIZON) out.push_back(*(ForecastHorizon *)o.get());
    a = o->next;
  }
  return out;
}

// ----------------------------------------------------------- //
// The text export / import (the news database's format, FORMAT.md
// there): one object per line in tree order, a sha256 checksum line
// ----------------------------------------------------------- //
inline std::string esc_field(const std::string &s) {
  std::string o;
  for(char c : s) {
    switch(c) { case '\\': o += "\\\\"; break; case '\t': o += "\\t"; break; case '\n': o += "\\n"; break;
                case '\r': o += "\\r"; break; default: o += c; }
  }
  return o;
}
inline std::string unesc_field(const std::string &s) {
  std::string o;
  for(size_t i = 0; i < s.size(); i++) {
    if(s[i] != '\\' || i + 1 >= s.size()) { o += s[i]; continue; }
    char n = s[++i];
    o += n == 't' ? '\t' : n == 'n' ? '\n' : n == 'r' ? '\r' : n;
  }
  return o;
}

inline bool export_day(DayStore &st, std::string &text, std::string *why = nullptr) {
  std::vector<std::unique_ptr<Object>> objs;
  bool bad = false;
  bool ok = st.consistent([&]() {
    objs.clear(); bad = false;
    std::vector<int64_t> addrs;
    st.walk([&](Object &o, int) { addrs.push_back(o.addr); });
    for(int64_t a : addrs) {
      auto x = st.read(a);
      if(!x) { bad = true; return; }
      objs.push_back(std::move(x));
    }
  });
  if(!ok) { if(why) *why = "the writer kept the day busy"; return false; }
  if(bad) { if(why) *why = "unreadable object"; return false; }
  newsdb::LocalIds lids;
  for(size_t i = 0; i < objs.size(); i++) lids[objs[i]->addr] = (int64_t)i + 1;
  std::string body;
  for(size_t i = 0; i < objs.size(); i++) {
    Object &o = *objs[i];
    newsdb::TextWriter w(lids);
    o.common(w);
    o.members(w);
    auto pr = lids.find(o.parent);
    body += std::string(class_name(o.cls)) + "\t" + std::to_string(i + 1) + "\t" + w.out + "\tparent=" +
            (pr != lids.end() ? std::to_string(pr->second) : std::string("-")) + "\t" + esc_field(o.narrative) + "\n";
  }
  std::string head = "#osa-forecast-export 1 day=" + st.day + " objects=" + std::to_string(objs.size()) + "\n";
  newsdb::Sha256 sha;
  sha.update(head); sha.update(body);
  text = head + body + "#checksum sha256=" + sha.hex() + " objects=" + std::to_string(objs.size()) + "\n";
  return true;
}

inline bool inside(const std::string &path, const std::string &dir) {
  std::error_code ec;
  fs::path abs = fs::absolute(path).lexically_normal(), pre;
  for(auto &part : abs) {
    pre /= part;
    if(fs::is_symlink(fs::symlink_status(pre, ec)) && !fs::exists(pre, ec)) return false;
  }
  fs::path a = fs::weakly_canonical(abs, ec);
  if(ec) return false;
  fs::path d = fs::weakly_canonical(fs::absolute(dir), ec);
  if(ec || d.empty()) return false;
  auto m = std::mismatch(d.begin(), d.end(), a.begin(), a.end());
  return m.first == d.end() && a != d;
}

inline bool public_path(const std::string &p) {
  std::vector<std::string> parts;
  for(auto &x : fs::absolute(p).lexically_normal()) parts.push_back(x.string());
  for(size_t i = 0; i < parts.size(); i++) {
    if(parts[i] == "screeners" || parts[i] == "profiles") return true;
    if(parts[i] == "data" && i + 1 < parts.size() && parts[i + 1] == "fam") return true;
  }
  return false;
}

// Exports go only under <db>/forecast/export (or OSA_FORECAST_DB_TEST_EXPORTS in the tests), never a public folder.
// Written once: an unchanged day is left alone, a changed day gets DD.v2.txt, DD.v3.txt ... beside it.
inline bool write_export(const std::string &text, const std::string &path, const std::string &db, std::string &written,
                         std::string &why) {
  const char *t = getenv("OSA_FORECAST_DB_TEST_EXPORTS");
  if(public_path(path)) { why = path + " is under a folder the website uploads"; return false; }
  if(!inside(path, export_root(db)) && !(t && *t && inside(path, t))) {
    why = path + " is not under " + export_root(db) + " (the only place exports are written)";
    return false;
  }
  std::error_code ec;
  fs::create_directories(fs::path(path).parent_path(), ec);
  std::string target = path;
  for(int v = 2; fs::exists(target); v++) {
    std::ifstream in(target, std::ios::binary);
    std::string old((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    if(old == text) { written = target; return true; }
    target = path.substr(0, path.size() - 4) + ".v" + std::to_string(v) + ".txt";
  }
  std::string tmp = target + ".tmp";
  { std::ofstream o(tmp, std::ios::binary); o << text; }
  if(!osaplat::durable_replace(tmp, target, fs::path(target).parent_path().string())) { why = "cannot write " + target; return false; }
  written = target;
  return true;
}

// 0 done, 2 refused (why)
inline int import_day(const std::string &text, const std::string &day, const std::string &into, std::string &why) {
  std::istringstream in(text);
  std::string line, head, checksum;
  newsdb::Sha256 sha;
  std::vector<std::string> lines;
  while(std::getline(in, line)) {
    if(line.rfind("#checksum ", 0) == 0) { checksum = line; break; }
    if(line.rfind("#osa-forecast-export ", 0) == 0) head = line;
    sha.update(line + "\n");
    if(!line.empty() && line[0] != '#') lines.push_back(line);
  }
  if(head.find("day=" + day + " ") == std::string::npos) { why = "the export is not for " + day; return 2; }
  if(checksum.find("sha256=" + sha.hex() + " ") == std::string::npos) { why = "checksum mismatch: the export was changed"; return 2; }
  if(fs::exists(into + "/objects.gxd")) { why = into + " already holds a database"; return 2; }
  osaplat::ProcessLock lock;
  std::error_code ec;
  fs::create_directories(fs::path(into).parent_path(), ec);
  if(!lock.try_lock(into + ".import.lock")) { why = "another import holds " + into; return 2; }
  DayStore st;
  if(!st.open(into, day, true)) { why = "cannot create " + into; return 2; }
  std::map<int64_t, std::string> ids;
  std::map<int64_t, int64_t> addrs;
  struct Row { std::string cls, members, refs, narrative; int64_t lid; };
  std::vector<Row> rows;
  for(auto &l : lines) {
    std::vector<std::string> f;
    size_t s = 0;
    for(int i = 0; i < 4; i++) { size_t t = l.find('\t', s); if(t == std::string::npos) break; f.push_back(l.substr(s, t - s)); s = t + 1; }
    f.push_back(l.substr(s));
    if(f.size() != 5) { why = "a line without 5 fields"; return 2; }
    Row r{f[0], f[2], f[3], unesc_field(f[4]), std::stoll(f[1])};
    auto m = newsdb::parse_members(r.members);
    try { ids[r.lid] = newsdb::unquote(m["event_id"]); } catch(const std::exception &e) { why = e.what(); return 2; }
    rows.push_back(r);
  }
  std::vector<std::pair<int64_t, size_t>> fixups;
  int64_t root = 0, sessions[3] = {0, 0, 0};
  for(size_t i = 0; i < rows.size(); i++) {
    Row &r = rows[i];
    auto o = make_object(class_id(r.cls));
    if(!o) { why = "unknown class " + r.cls; return 2; }
    bool forward = false;
    try {
      newsdb::TextReader tr(r.members, addrs, ids);
      o->common(tr); o->members(tr);
      forward = tr.forward;
    } catch(const std::exception &e) { why = "line " + std::to_string(r.lid) + ": " + e.what(); return 2; }
    o->narrative = r.narrative;
    int64_t parent = 0;
    if(r.refs.rfind("parent=", 0) == 0 && r.refs.substr(7) != "-") {
      auto pa = addrs.find(std::stoll(r.refs.substr(7)));
      if(pa == addrs.end()) { why = "parent after child at line " + std::to_string(r.lid); return 2; }
      parent = pa->second;
    }
    int64_t a = st.append(*o, parent);
    if(!a) { why = "write failed"; return 2; }
    addrs[r.lid] = a;
    if(forward) fixups.push_back({a, i});
    if(o->cls == CLS_DAY) root = a;
    if(o->cls == CLS_SESSION) { int si = session_index(((ForecastSession *)o.get())->kind); if(si >= 0) sessions[si] = a; }
  }
  for(auto &fx : fixups) {
    Row &r = rows[fx.second];
    auto o = make_object(class_id(r.cls));
    newsdb::TextReader tr(r.members, addrs, ids);
    o->common(tr); o->members(tr);
    o->narrative = r.narrative;
    auto cur = st.read(fx.first);
    o->addr = fx.first;
    if(cur && newsdb::encode(*o) != newsdb::encode(*cur)) st.rewrite(*o);
  }
  st.set_root(root, sessions);
  st.commit_batch();
  st.close();
  return 0;
}

// Export, import into a scratch folder, export again: the two must be byte-identical (and the copy pass --check)
inline bool round_trip(const std::string &root, const std::string &day, std::string &text, std::string &why) {
  DayStore st;
  if(!st.open(day_dir(root, day), day, false)) { why = "no database for " + day; return false; }
  if(!export_day(st, text, &why)) return false;
  st.close();
  std::string scratch = root + "/.roundtrip/" + day + "." + std::to_string(osaplat::pid());
  std::error_code ec;
  fs::remove_all(scratch, ec);
  std::string b;
  if(import_day(text, day, scratch, why)) { why = "import failed: " + why; fs::remove_all(scratch, ec); return false; }
  DayStore st2;
  bool ok = st2.open(scratch, day, false) && export_day(st2, b, &why);
  std::string chk = ok ? st2.check() : "";
  st2.close();
  fs::remove_all(scratch, ec);
  fs::remove(scratch + ".import.lock", ec);
  if(!ok) return false;
  if(!chk.empty()) { why = "the imported copy fails --check: " + chk; return false; }
  if(text != b) { why = "the round trip is different"; return false; }
  return true;
}

// ----------------------------------------------------------- //
// The writer: ingests what is new in the JSONL files, one day store
// at a time (a day open for writing: the store, its root and sessions
// in memory)
// ----------------------------------------------------------- //
struct DayCtx {
  DayStore st;
  ForecastDay day;
  ForecastSession sess[3];
  bool counts_dirty = false;
  uint64_t batch = 0;
};

class Writer {
public:
  std::string data, var, db, err;   // db: the db root of the exports; empty = no exports
  uint64_t added = 0, skipped = 0, exported = 0;
  uint8_t node = 0;

  // wait = false: give up at once when another writer holds the lock (the cone step never waits)
  bool open(bool wait = true) {
    std::string root = db_dir(var);
    std::error_code ec;
    fs::create_directories(root, ec);
    for(int tries = 0; !lock_.try_lock(root + "/forecast.lock"); tries++) {
      if(!wait || tries >= 100) { err = osarepl::lock_busy_reason(root + "/forecast.lock"); return false; }
      osaplat::sleep_ms(100);
    }
    if(!node) node = node_id();
    load_sources();
    return true;
  }

  // Reads what is new in every JSONL file; exports = also write the text export of each closed day that changed
  void pass(bool exports = false) {
    for(auto &f : jsonl_files(data)) read(f);
    for(auto &kv : days_) finish(*kv.second);
    days_.clear();
    if(exports && !db.empty()) export_closed();
    save_sources();
  }

  void close() {
    for(auto &kv : days_) finish(*kv.second);
    days_.clear();
    lock_.release();
  }

  // objects in the database, every day
  uint64_t objects() {
    uint64_t n = 0;
    for(auto &d : db_days(db_dir(var))) n += objects_in(d);
    return n;
  }

  uint64_t objects_in(const std::string &day) {
    DayStore st;
    if(!st.open(day_dir(db_dir(var), day), day, false)) return 0;
    return st.commit ? st.commit->objects : 0;
  }

  // The writing node (OSA_NODE_ID, else a hash of the host name), 1-255: the news database's rule
  static uint8_t node_id() {
    const char *e = getenv("OSA_NODE_ID");
    if(e && atoi(e) > 0 && atoi(e) < 256) return (uint8_t)atoi(e);
    char h[256] = {0};
    gethostname(h, sizeof(h) - 1);
    return (uint8_t)(1 + osaid::fnv64(h) % 255);
  }

private:
  osaplat::ProcessLock lock_;
  std::map<std::string, std::pair<uint64_t, uint64_t>> offsets_;   // file -> (file id, offset)
  std::map<std::string, uint64_t> exported_;                        // day -> objects in its last export
  std::map<std::string, std::unique_ptr<DayCtx>> days_;

  std::string sources_path() { return db_dir(var) + "/sources.json"; }

  void load_sources() {
    std::ifstream in(sources_path());
    if(!in) return;
    try {
      json j; in >> j;
      for(auto &s : j["files"]) offsets_[s.value("path", "")] = {s.value("id", 0ULL), s.value("offset", 0ULL)};
      if(j.contains("exported")) for(auto &kv : j["exported"].items()) exported_[kv.key()] = kv.value().get<uint64_t>();
    } catch(...) { offsets_.clear(); exported_.clear(); }
  }

  void save_sources() {
    json j; j["files"] = json::array();
    for(auto &kv : offsets_) j["files"].push_back({{"path", kv.first}, {"id", kv.second.first}, {"offset", kv.second.second}});
    j["exported"] = json::object();
    for(auto &kv : exported_) j["exported"][kv.first] = kv.second;
    std::string p = sources_path(), tmp = p + ".tmp";
    bool ok;
    { std::ofstream out(tmp); out << j.dump(1) << "\n"; out.flush(); ok = (bool)out; }
    if(!ok) { std::remove(tmp.c_str()); throw std::runtime_error("cannot write " + tmp); }   // a failed write never renames
    osaplat::durable_replace(tmp, p, db_dir(var));
  }

  // the inputs of a day are read again from the start (a day made again)
  void forget(const std::string &day) {
    for(auto &kv : offsets_)
      if(kv.first.find("/" + day + "/") != std::string::npos) kv.second = {kv.second.first, 0};
  }

  // The day's store, opened (made with its root and three sessions when new). A day that fails to open or its check
  // is made again from the JSONL (its inputs read from the start).
  DayCtx *day_of(const std::string &day) {
    auto it = days_.find(day);
    if(it != days_.end()) return it->second.get();
    std::string dir = day_dir(db_dir(var), day);
    std::error_code ec;
    for(int attempt = 0; attempt < 2; attempt++) {
      std::unique_ptr<DayCtx> c(new DayCtx);
      c->st.node = node;
      bool existed = fs::exists(dir + "/objects.gxd", ec);
      if(!c->st.open(dir, day, true)) { c.reset(); fs::remove_all(dir, ec); forget(day); continue; }
      if(existed) {
        std::string why = !c->st.commit ? "the day could not be opened again" : !c->st.commit->root ? "no root" : c->st.reconciled.empty() ? "" : c->st.check();
        std::unique_ptr<Object> r = why.empty() ? c->st.read(c->st.commit->root) : nullptr;
        if(why.empty() && (!r || r->cls != CLS_DAY)) why = "the root is not a ForecastDay";
        if(why.empty()) {
          c->day = *(ForecastDay *)r.get();
          for(int i = 0; i < 3 && why.empty(); i++) {
            auto s = c->st.commit->sessions[i] ? c->st.read(c->st.commit->sessions[i]) : nullptr;
            if(!s || s->cls != CLS_SESSION) why = std::string("the ") + SESSION_KINDS[i] + " session is missing";
            else c->sess[i] = *(ForecastSession *)s.get();
          }
        }
        if(!why.empty()) {             // not sound: made again from the JSONL (the master copy)
          std::cerr << "osa_forecast_db: " << day << ": " << why << ": rebuilding the day from the JSONL\n";
          c.reset();
          fs::remove_all(dir, ec);
          forget(day);
          continue;
        }
      } else {
        forget(day);                   // a new day reads its inputs from the start
        c->day.date = day;
        c->day.event_id = day_event(day);
        c->day.time_us = et_us(day);
        c->day.narrative = narrate(c->day);
        int64_t root = c->st.append(c->day, 0), sessions[3] = {0, 0, 0};
        for(int i = 0; i < 3; i++) {
          c->sess[i].kind = SESSION_KINDS[i];
          c->sess[i].event_id = session_event(day, SESSION_KINDS[i]);
          c->sess[i].time_us = c->day.time_us;
          c->sess[i].narrative = narrate(c->sess[i]);
          sessions[i] = c->st.append(c->sess[i], root);
        }
        c->st.set_root(root, sessions);
      }
      DayCtx *p = c.get();
      days_[day] = std::move(c);
      return p;
    }
    err = "cannot open the day " + day;
    std::cerr << "osa_forecast_db: " << err << "\n";
    return nullptr;
  }

  int64_t parent_session(DayCtx &c, const std::string &kind) {
    int i = session_index(kind);
    return i >= 0 ? c.sess[i].addr : c.day.addr;
  }

  void stamp_times(DayCtx &c, int64_t us) {
    if(!us) return;
    if(!c.day.first_us || us < c.day.first_us) c.day.first_us = us;
    if(us > c.day.last_us) c.day.last_us = us;
  }

  void line(const std::string &l, const std::string &file_day) {
    if(l.empty()) return;
    json j;
    try { j = json::parse(l); } catch(...) { return; }
    if(!j.is_object()) return;
    std::string type = jstr(j, "type"), id = jstr(j, "id"), day = jstr(j, "day");
    if(id.empty() || (type != "forecast" && type != "score")) return;
    if(!iso_day(day)) day = file_day;
    DayCtx *c = day_of(day);
    if(!c) return;
    int si = session_index(jstr(j, "session"));
    if(type == "forecast") {
      Forecast f;
      forecast_from(j, f);
      if(f.day.empty()) f.day = day;
      if(c->st.find(f.event_id)) { skipped++; return; }
      std::vector<ForecastHorizon> hz;
      for(int h : HORIZON_MIN) { ForecastHorizon o; if(horizon_from(j, h, f, o)) hz.push_back(o); }
      const ForecastHorizon *band = nullptr;       // the 60 minute band, else the cone's last one
      for(auto &o : hz) if(!o.cut && o.minutes == 60) band = &o;
      if(!band) for(auto &o : hz) if(!o.cut && o.minutes == f.last_horizon) band = &o;
      f.narrative = narrate(f, band);
      int64_t at = c->st.append(f, parent_session(*c, f.session));
      if(!at) return;
      for(auto &o : hz) {
        o.forecast.addr = at; o.forecast.id = f.event_id;
        o.narrative = narrate(o, f.ticker);
        c->st.append(o, at);
      }
      tally_forecast(c->day.t, f, (int)hz.size());
      if(si >= 0) tally_forecast(c->sess[si].t, f, (int)hz.size());
      stamp_times(*c, f.time_us);
      c->batch += 1 + hz.size();
    } else {
      Score s;
      score_from(j, s);
      if(s.day.empty()) s.day = day;
      if(c->st.find(s.event_id)) { skipped++; return; }
      s.forecast.id = forecast_event(s.forecast_id);
      s.forecast.addr = s.forecast_id.empty() ? 0 : c->st.find(s.forecast.id);
      s.narrative = narrate(s);
      if(!c->st.append(s, s.forecast.addr ? s.forecast.addr : parent_session(*c, s.session))) return;
      tally_score(c->day.t, s);
      if(si >= 0) tally_score(c->sess[si].t, s);
      stamp_times(*c, s.time_us);
      c->batch++;
    }
    added++;
    c->counts_dirty = true;
    if(c->batch >= 2000) finish(*c);
  }

  // The batch's end: the day's and sessions' counts and narratives rewritten in place, then one commit
  void finish(DayCtx &c) {
    if(c.counts_dirty) {
      c.day.narrative = narrate(c.day);
      c.st.rewrite(c.day);
      for(auto &s : c.sess) { s.narrative = narrate(s); c.st.rewrite(s); }
      c.counts_dirty = false;
    }
    c.st.commit_batch();
    c.batch = 0;
  }

  void read(const std::string &path) {
    std::error_code ec;
    uint64_t id = osaplat::file_id(path), size = (uint64_t)fs::file_size(path, ec);
    std::string day = fs::path(path).parent_path().filename().string();
    bool have = fs::exists(day_dir(db_dir(var), day) + "/objects.gxd", ec);
    auto it = offsets_.find(path);
    if(it != offsets_.end() && it->second.first == id && size >= it->second.second && size == it->second.second && have)
      return;                                // nothing new
    if(!day_of(day)) return;                 // may set the offset back to 0 (a day made new or again)
    auto &o = offsets_[path];
    if(o.first != id || size < o.second) o = {id, 0};
    std::ifstream in(path, std::ios::binary);
    in.seekg((std::streamoff)o.second);
    std::string l;
    uint64_t pos = o.second;
    while(std::getline(in, l)) {
      if(in.eof()) break;                     // a line without its newline yet
      pos += l.size() + 1;
      line(l, day);
    }
    o.second = pos;
  }

  // Each closed day (before today, ET) whose object count changed since its last export: round trip, then export
  void export_closed() {
    std::string today = et_today(), root = db_dir(var);
    for(auto &day : db_days(root)) {
      if(day >= today) continue;
      uint64_t n = objects_in(day);
      auto it = exported_.find(day);
      if(!n || (it != exported_.end() && it->second == n)) continue;
      std::string text, why, written;
      if(!round_trip(root, day, text, why)) { std::cerr << "osa_forecast_db: " << day << ": no export: " << why << "\n"; continue; }
      if(!write_export(text, export_file(db, day), db, written, why)) {
        std::cerr << "osa_forecast_db: " << day << ": export refused: " << why << "\n";
        continue;
      }
      exported_[day] = n;
      exported++;
    }
  }
};

// ----------------------------------------------------------- //
// Queries (read only, up to each day's committed point)
// ----------------------------------------------------------- //
struct Query {
  std::string ticker, session, kind, day, from, to;
  long limit = 0;
};

// 0 done, 1 no database, 2 busy
inline int query(const std::string &var, const Query &q, std::vector<std::string> &out) {
  out.clear();
  std::string root = db_dir(var);
  std::error_code ec;
  if(!fs::exists(root, ec)) return 1;
  for(auto &day : db_days(root)) {
    if(!q.day.empty() && day != q.day) continue;
    if(!q.from.empty() && day < q.from) continue;
    if(!q.to.empty() && day > q.to) continue;
    DayStore st;
    if(!st.open(day_dir(root, day), day, false)) continue;
    std::vector<std::pair<std::pair<int64_t, uint64_t>, std::string>> rows;
    bool ok = st.consistent([&]() {
      rows.clear();
      std::vector<int64_t> addrs;
      if(!q.ticker.empty()) addrs = st.find_ticker(q.ticker);
      else {
        if(q.kind.empty() || q.kind == "forecast") { auto a = st.find_class(CLS_FORECAST); addrs.insert(addrs.end(), a.begin(), a.end()); }
        if(q.kind.empty() || q.kind == "score") { auto a = st.find_class(CLS_SCORE); addrs.insert(addrs.end(), a.begin(), a.end()); }
      }
      for(int64_t a : addrs) {
        auto o = st.read(a);
        if(!o) continue;
        std::string line;
        if(o->cls == CLS_FORECAST) {
          Forecast &f = *(Forecast *)o.get();
          if((!q.kind.empty() && q.kind != "forecast") || (!q.session.empty() && f.session != q.session)) continue;
          line = to_json(f, horizons_of(st, f)).dump();
        } else if(o->cls == CLS_SCORE) {
          Score &s = *(Score *)o.get();
          if((!q.kind.empty() && q.kind != "score") || (!q.session.empty() && s.session != q.session)) continue;
          line = to_json(s).dump();
        } else continue;
        rows.push_back({{o->time_us, o->seq}, line});
      }
    });
    if(!ok) return 2;
    std::sort(rows.begin(), rows.end(), [](const auto &a, const auto &b) { return a.first < b.first; });
    for(auto &r : rows) {
      out.push_back(r.second);
      if(q.limit && (long)out.size() >= q.limit) return 0;
    }
  }
  return 0;
}

} // namespace fcdb

#endif
