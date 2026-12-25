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
// sip_run_io.h: the file side of the C++ SIP run (osa_sip_run):
// the run inputs folder (python osa_sip/run_inputs.py writes it),
// a CSV table as pandas writes it, and small JSON helpers.
// ----------------------------------------------------------- //
#ifndef OSA_SIP_IO_H
#define OSA_SIP_IO_H

#include <cmath>
#include <cstdlib>
#include <fstream>
#include <limits>
#include <map>
#include <sstream>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"
#include "calendar.h"

namespace osa::sip {

using json = nlohmann::ordered_json;
static const double NaN = std::numeric_limits<double>::quiet_NaN();

inline bool read_file(const std::string &path, std::string &out) {
  std::ifstream f(path, std::ios::binary);
  if(!f) return false;
  std::ostringstream ss;
  ss << f.rdbuf();
  out = ss.str();
  return true;
}

inline bool read_json(const std::string &path, json &out, std::string &err) {
  std::string text;
  if(!read_file(path, text)) { err = "cannot read " + path; return false; }
  try { out = json::parse(text); }
  catch(const std::exception &e) { err = path + ": " + e.what(); return false; }
  return true;
}

// A CSV table as pandas to_csv writes it: a header row, fields quoted with
// "" when they hold a comma, a quote or a line break; an empty field is NaN.
struct Table {
  std::vector<std::string> columns;
  std::vector<std::vector<std::string>> rows;
  std::map<std::string, size_t> index;

  bool has(const std::string &c) const { return index.count(c) != 0; }
  size_t size() const { return rows.size(); }
  bool empty() const { return rows.empty(); }
  const std::string &cell(size_t r, const std::string &c) const {
    static const std::string none;
    auto it = index.find(c);
    if(it == index.end() || it->second >= rows[r].size()) return none;
    return rows[r][it->second];
  }
  // pd.to_numeric(errors='coerce'): a field that is not a number is NaN
  double num(size_t r, const std::string &c) const {
    const std::string &s = cell(r, c);
    if(s.empty()) return NaN;
    char *end = nullptr;
    double v = std::strtod(s.c_str(), &end);
    if(end == s.c_str()) return NaN;
    while(*end == ' ') end++;
    return *end ? NaN : v;
  }
};

inline bool parse_csv(const std::string &text, Table &t) {
  std::vector<std::vector<std::string>> recs;
  std::vector<std::string> rec;
  std::string field;
  bool quoted = false, any = false;
  for(size_t i = 0; i < text.size(); i++) {
    char ch = text[i];
    if(quoted) {
      if(ch == '"') {
        if(i + 1 < text.size() && text[i + 1] == '"') { field += '"'; i++; }
        else quoted = false;
      } else field += ch;
      continue;
    }
    if(ch == '"') { quoted = true; any = true; }
    else if(ch == ',') { rec.push_back(field); field.clear(); any = true; }
    else if(ch == '\r') {}
    else if(ch == '\n') {
      rec.push_back(field); field.clear();
      recs.push_back(rec); rec.clear(); any = false;
    } else { field += ch; any = true; }
  }
  if(any || !field.empty() || !rec.empty()) { rec.push_back(field); recs.push_back(rec); }
  t = Table();
  if(recs.empty() || (recs.size() == 1 && recs[0].size() == 1 && recs[0][0].empty())) return true;   // empty frame
  t.columns = recs[0];
  for(size_t i = 0; i < t.columns.size(); i++) t.index[t.columns[i]] = i;
  t.rows.assign(recs.begin() + 1, recs.end());
  return true;
}

inline bool read_csv(const std::string &path, Table &t, std::string &err) {
  std::string text;
  if(!read_file(path, text)) { err = "cannot read " + path; return false; }
  return parse_csv(text, t);
}

inline double jnum(const json &j, const char *k, double dflt) {
  auto it = j.find(k);
  if(it == j.end() || !it->is_number()) return dflt;
  return it->get<double>();
}
inline bool jbool(const json &j, const char *k, bool dflt) {
  auto it = j.find(k);
  if(it == j.end()) return dflt;
  if(it->is_boolean()) return it->get<bool>();
  if(it->is_number()) return it->get<double>() != 0;
  return dflt;
}
inline std::string jstr(const json &j, const char *k, const std::string &dflt = "") {
  auto it = j.find(k);
  if(it == j.end() || !it->is_string()) return dflt;
  return it->get<std::string>();
}

// The run inputs folder (docs/automation/osa_sip_run_cpp.md)
struct RunInputs {
  std::string dir;
  json meta, settings, news_hot, picks;      // picks: the hot picks active at the run's time (picks.json)
  json screen;                               // the active AI screener's screen/1 (screen.json), null when none
  json hv_picks;                             // the hourly volume picks (hv_picks.json, market_hourly.h hv_picks/1), null when none
  Table universe, gainers;
  std::string stamp, now, phase;      // now: local US Eastern ISO time

  bool load(const std::string &d, std::string &err) {
    dir = d;
    if(!read_json(dir + "/meta.json", meta, err)) return false;
    settings = meta.value("settings", json::object());
    stamp = jstr(meta, "stamp");
    now = jstr(meta, "now");
    phase = jstr(meta, "phase");
    if(!read_csv(dir + "/universe.csv", universe, err)) return false;
    if(!read_csv(dir + "/gainers.csv", gainers, err)) return false;
    std::string e2;
    if(!read_json(dir + "/news_hot.json", news_hot, e2) || !news_hot.is_array()) news_hot = json::array();
    if(!read_json(dir + "/picks.json", picks, e2) || !picks.is_array()) picks = json::array();   // older folders: none
    if(!read_json(dir + "/screen.json", screen, e2) || !screen.is_object()) screen = json(nullptr);   // rules screener: none
    if(!read_json(dir + "/hv_picks.json", hv_picks, e2) || !hv_picks.is_object()) hv_picks = json(nullptr);
    return true;
  }
};

// report_movers.session_phase: 'pre' before 9:30, 'regular' to the close (13:00 on an early close day, from the one
// calendar), then 'post' (clock time, US Eastern)
inline std::string session_phase(const std::string &now_iso) {
  if(now_iso.size() < 16) return "regular";
  int hh = std::atoi(now_iso.substr(11, 2).c_str()), mm = std::atoi(now_iso.substr(14, 2).c_str());
  int m = hh * 60 + mm;
  osa::cal::Date d;
  int close = osa::cal::parse_date(now_iso.substr(0, 10), d) ? osa::cal::close_minute(d) : 960;
  return m < 570 ? "pre" : m < close ? "regular" : "post";
}

}  // namespace osa::sip

#endif
