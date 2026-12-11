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
// sip_inputs.h: the SIP run's inputs gather in C++ (osa_sip_inputs):
// the run inputs folder osa_sip_run reads (python osa_sip/run_inputs.py
// is the reference: export_snapshot / write / ticker_entry /
// corrections_at), built in one process from files on disk:
//
//   the screens     universe.csv / gainers.csv (+ _dtypes.json) as
//                   osa_fetch screens writes them (copied as they are)
//   the bars        feed lines (bars.jsonl + bar_sources.json +
//                   bar_errors.json, and / or osa_fetch bars output)
//   select          sip_run_select.h (pipeline.select_symbols)
//   news hot list   news_db.h read_hot (osa_news/hot.read_hot)
//   news            news_db.h news_for + news_fields, in process
//                   (NewsStackProvider.news for a covered symbol ->
//                   get_catalysts -> engine.news_inputs + news_fields)
//   profile         the Finviz Elite profile table
//                   (profile_source.load_tables / info_row); what it
//                   leaves empty from the registered Python feeds
//                   (feeds.h: the yahoo fallback by default)
//   earnings, TAM   info's earningsTimestamp, all_stocks/<S>/<S>.html
//   corrections     regression.sip_corrections at the run's time
//                   (run_inputs.corrections_at: history copy, human
//                   override, sip_caps)
// No network, no Python. What it cannot do (documented in
// docs/automation/osa_sip_run_cpp.md "Inputs gather in C++"): a direct news fetch for a
// symbol the news manager does not cover (the database's items only),
// the bars requests themselves (the run's day trade picks decide them).
// ----------------------------------------------------------- //
#ifndef OSA_SIP_INPUTS_H
#define OSA_SIP_INPUTS_H

#include <dirent.h>
#include <sys/stat.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <regex>

#include "news_db.h"
#include "pickle_lite.h"
#include "py_json.h"
#include "sip_run_select.h"
#include "feeds.h"

namespace sipinputs {

using osafetch::ojson;
namespace fs = std::filesystem;

inline std::string slurp(const std::string &path, bool &ok) {
  std::ifstream f(path, std::ios::binary);
  ok = (bool)f;
  if(!f) return "";
  std::ostringstream ss;
  ss << f.rdbuf();
  return ss.str();
}
inline bool spit(const std::string &path, const std::string &text) {
  std::string tmp = path + ".tmp";
  {
    std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
    if(!f) return false;
    f << text;
    if(!f) return false;
  }
  return std::rename(tmp.c_str(), path.c_str()) == 0;
}
inline bool exists(const std::string &p) { struct stat st; return !p.empty() && stat(p.c_str(), &st) == 0; }

// ---- time: the run's now (naive US Eastern ISO, as datetime.isoformat writes it) ----
struct RunTime {
  std::string iso;            // as given (meta "now")
  int64_t ns = 0;             // UTC ns (run_inputs._ns: tz_localize(America/New_York))
  int64_t wall_ns = 0;        // the wall time's ns as if UTC (pd.Timestamp(now).value)
  std::string stamp;          // %Y%m%d_%H%M%S
  bool ok = false;
};

// 'YYYY-MM-DD[T ]HH:MM[:SS[.f...]][Z|+HH:MM[:SS]]' (datetime.fromisoformat); aware: the offset (s) when given
inline bool parse_iso_local(const std::string &t, int &y, int &mo, int &d, int &h, int &mi, int &s, int64_t &us,
                            bool &aware, int &off) {
  static const std::regex re(
    R"(^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d{1,9}))?)?)?(Z|[+-]\d{2}:?\d{2}(?::?\d{2}(?:\.\d+)?)?)?$)");
  std::smatch m;
  if(!std::regex_match(t, m, re)) return false;
  y = std::stoi(m[1]); mo = std::stoi(m[2]); d = std::stoi(m[3]);
  h = m[4].matched ? std::stoi(m[4]) : 0; mi = m[5].matched ? std::stoi(m[5]) : 0; s = m[6].matched ? std::stoi(m[6]) : 0;
  us = 0;
  if(m[7].matched) { std::string f = m[7].str(); f = (f + "000000").substr(0, 6); us = std::stoll(f); }
  aware = m[8].matched;
  off = 0;
  if(aware) {
    std::string z = m[8].str();
    if(z != "Z") {
      std::string digits;
      for(char c : z.substr(1)) if(std::isdigit((unsigned char)c)) digits += c;
      int oh = std::stoi(digits.substr(0, 2)), om = std::stoi(digits.substr(2, 2)), os = digits.size() >= 6 ? std::stoi(digits.substr(4, 2)) : 0;
      off = (z[0] == '-' ? -1 : 1) * (oh * 3600 + om * 60 + os);
    }
  }
  return mo >= 1 && mo <= 12 && d >= 1 && d <= 31 && h < 24 && mi < 60 && s < 61;
}

// the UTC offset (s) of a wall time in the process's TZ (America/New_York, set in main): mktime with isdst -1 (the
// first reading of a repeated hour on the fall-back night; pandas' tz_localize would refuse it)
inline int64_t local_offset_of_wall(int y, int mo, int d, int h, int mi, int s) {
  struct tm t{};
  t.tm_year = y - 1900; t.tm_mon = mo - 1; t.tm_mday = d; t.tm_hour = h; t.tm_min = mi; t.tm_sec = s; t.tm_isdst = -1;
  time_t utc = mktime(&t);
  struct tm g{};
  g.tm_year = y - 1900; g.tm_mon = mo - 1; g.tm_mday = d; g.tm_hour = h; g.tm_min = mi; g.tm_sec = s;
  return (int64_t)timegm(&g) - (int64_t)utc;
}

inline RunTime run_time(const std::string &iso) {
  RunTime r;
  r.iso = iso;
  int y, mo, d, h, mi, s, off; int64_t us; bool aware;
  if(!parse_iso_local(iso, y, mo, d, h, mi, s, us, aware, off)) return r;
  struct tm g{};
  g.tm_year = y - 1900; g.tm_mon = mo - 1; g.tm_mday = d; g.tm_hour = h; g.tm_min = mi; g.tm_sec = s;
  int64_t wall = (int64_t)timegm(&g);
  int64_t o = aware ? off : local_offset_of_wall(y, mo, d, h, mi, s);
  r.ns = (wall - o) * 1000000000LL + us * 1000;
  r.wall_ns = aware ? r.ns : wall * 1000000000LL + us * 1000;
  char b[32];
  snprintf(b, sizeof(b), "%04d%02d%02d_%02d%02d%02d", y, mo, d, h, mi, s);
  r.stamp = b;
  r.ok = true;
  return r;
}

// ---- the Finviz Elite profile table (profile_source.py) ----
struct ProfileTable {
  std::string file;                                  // the table read ('' = none)
  std::map<std::string, ojson> info;                 // ticker -> info (Yahoo info names)
  std::string why;                                   // why there is none
};

// universe.latest_finviz_file: the newest finviz(elite|finance)_<table>_stock_table_<d>_<t>_<epoch>.csv at most
// max_age_hours old at `at`; `until` > 0: none written after it (a replay of an older run)
inline std::string latest_finviz_file(const std::string &dir, const std::string &table, double max_age_hours, double at,
                                      double until = 0) {
  static const std::regex re(R"(^finviz(?:finance|elite)_([a-z]+)_stock_table_\d{8}_\d{6}_(\d+)\.csv$)");
  DIR *dp = opendir(dir.c_str());
  if(!dp) return "";
  std::string best;
  long long best_epoch = 0;
  bool have = false;
  while(struct dirent *e = readdir(dp)) {
    std::string name = e->d_name;
    std::smatch m;
    if(!std::regex_match(name, m, re) || m[1].str() != table) continue;
    long long epoch = std::stoll(m[2].str());
    if(!(at - (double)epoch <= max_age_hours * 3600)) continue;
    if(until > 0 && (double)epoch > until) continue;
    if(!have || epoch > best_epoch) { have = true; best_epoch = epoch; best = dir + "/" + name; }
  }
  closedir(dp);
  return best;
}

// profile_source.earnings_epoch: '11/5/2026 4:30:00 PM' (US Eastern) -> UTC seconds; false when blank or unreadable
inline bool earnings_epoch(const std::string &text_in, int64_t &out) {
  std::string t = osafetch::pystrip(text_in);
  if(t.empty() || t == "-" || t == "nan") return false;
  static const std::regex full(R"(^(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{1,2}):(\d{1,2}):(\d{1,2})\s+([AaPp][Mm])$)");
  static const std::regex date(R"(^(\d{1,2})/(\d{1,2})/(\d{4})$)");
  std::smatch m;
  int mo, d, y, h = 0, mi = 0, s = 0;
  if(std::regex_match(t, m, full)) {
    mo = std::stoi(m[1]); d = std::stoi(m[2]); y = std::stoi(m[3]);
    int h12 = std::stoi(m[4]); mi = std::stoi(m[5]); s = std::stoi(m[6]);
    if(h12 < 1 || h12 > 12 || mi > 59 || s > 61) return false;
    bool pm = m[7].str()[0] == 'P' || m[7].str()[0] == 'p';
    h = h12 % 12 + (pm ? 12 : 0);
  } else if(std::regex_match(t, m, date)) {
    mo = std::stoi(m[1]); d = std::stoi(m[2]); y = std::stoi(m[3]);
  } else return false;
  if(mo < 1 || mo > 12 || d < 1 || d > 31) return false;
  struct tm g{};
  g.tm_year = y - 1900; g.tm_mon = mo - 1; g.tm_mday = d; g.tm_hour = h; g.tm_min = mi; g.tm_sec = s;
  out = (int64_t)timegm(&g) - local_offset_of_wall(y, mo, d, h, mi, s);
  return true;
}

// profile_source.info_row: one ticker's table fields in Yahoo info's names (blank fields left out)
inline ojson info_row(const std::map<std::string, std::string> &row) {
  auto get = [&](const char *k) -> std::string { auto it = row.find(k); return it == row.end() ? "" : it->second; };
  ojson out = ojson::object();
  std::string company = osafetch::pystrip(get("Company"));
  if(!company.empty()) { out["longName"] = company; out["shortName"] = company; }
  for(auto kc : std::vector<std::pair<const char *, const char *>>{{"sector", "Sector"}, {"industry", "Industry"}}) {
    std::string v = osafetch::pystrip(get(kc.second));
    if(!v.empty()) out[kc.first] = v;
  }
  for(auto kc : std::vector<std::pair<const char *, const char *>>{{"marketCap", "Market Cap"}, {"floatShares", "Shares Float"},
                                                                  {"shortPercentOfFloat", "Short Float"}, {"shortRatio", "Short Ratio"}}) {
    auto it = row.find(kc.second);
    if(it == row.end() || it->second.empty()) continue;       // NaN (an empty cell, or no such column)
    double v = osafetch::parse_number(it->second);
    if(!std::isnan(v)) out[kc.first] = v;
  }
  int64_t e;
  if(earnings_epoch(get("Earnings Date"), e)) out["earningsTimestamp"] = e;
  if(!out.empty()) out["profileSource"] = "finviz";
  return out;
}

inline ProfileTable load_profile(const std::string &file) {
  ProfileTable p;
  p.file = file;
  bool ok;
  std::string text = slurp(file, ok);
  if(!ok) { p.why = "cannot read " + file; p.file.clear(); return p; }
  if(text.size() >= 3 && (unsigned char)text[0] == 0xef && (unsigned char)text[1] == 0xbb && (unsigned char)text[2] == 0xbf)
    text.erase(0, 3);
  auto rows = osafetch::csv_rows(text);
  if(rows.empty()) { p.why = "empty table"; return p; }
  const auto &head = rows[0];
  long tick = -1;
  for(size_t i = 0; i < head.size(); i++) if(head[i] == "Ticker") tick = (long)i;
  if(tick < 0) { p.why = "no Ticker column"; return p; }
  std::set<std::string> seen;
  for(size_t r = 1; r < rows.size(); r++) {
    const auto &rec = rows[r];
    std::string sym = (size_t)tick < rec.size() ? osafetch::pystrip(rec[(size_t)tick]) : "";
    for(auto &c : sym) c = (char)std::toupper((unsigned char)c);
    if(sym.empty() || !seen.insert(sym).second) continue;      // the first row of a ticker wins
    std::map<std::string, std::string> row;
    for(size_t i = 0; i < head.size(); i++) if(!row.count(head[i])) row[head[i]] = i < rec.size() ? rec[i] : "";
    p.info[sym] = info_row(row);
  }
  return p;
}

// ---- the regression corrections (run_inputs.corrections_at; regression/human.py, store.py, sip_model.CAPS) ----
inline bool num_of(const ojson &v, double &out) {              // store.num
  if(v.is_boolean()) { out = v.get<bool>() ? 1.0 : 0.0; return true; }
  if(v.is_number()) { out = v.get<double>(); return std::isfinite(out); }
  if(v.is_string()) {
    std::string s = osafetch::pystrip(v.get<std::string>());
    if(s.empty()) return false;
    char *end = nullptr;
    out = std::strtod(s.c_str(), &end);
    return end && !*end && std::isfinite(out);
  }
  return false;
}

struct Override { bool apply = true, freeze = false, present = false; std::vector<std::string> phases_off; double strength = 1.0; std::string reason; };

inline std::string override_file(const std::string &data, const std::string &name) {
  std::string nw = data + "/db/regression/sip/" + name, old = data + "/var/osa_regression/sip/" + name;
  if(exists(nw) || !exists(old)) return nw;
  return old;
}

inline Override load_override(const std::string &data, std::string &warn) {
  Override o;
  std::string path = override_file(data, "human.json");
  if(!exists(path)) return o;
  ojson d;
  if(!osafetch::read_ojson(path, d)) { warn = "human overrides unreadable: none applied"; return o; }
  if(!d.is_object()) return o;
  o.present = true;
  o.apply = !(d.contains("apply") && d["apply"].is_boolean() && !d["apply"].get<bool>());
  if(d.contains("phases_off") && osafetch::truthy(d["phases_off"]) && d["phases_off"].is_array())
    for(auto &p : d["phases_off"]) if(p.is_string()) {
      std::string s = p.get<std::string>();
      if(s == "pre" || s == "regular" || s == "post") o.phases_off.push_back(s);
    }
  double st;
  if(d.contains("strength") && num_of(d["strength"], st)) o.strength = std::max(0.0, std::min(1.0, st));
  o.freeze = d.contains("freeze") && d["freeze"].is_boolean() && d["freeze"].get<bool>();
  if(d.contains("reason") && osafetch::truthy(d["reason"]))
    o.reason = d["reason"].is_string() ? d["reason"].get<std::string>() : d["reason"].dump();
  return o;
}

inline std::string override_note(const Override &o) {
  std::vector<std::string> parts;
  if(!o.apply) parts.push_back("off");
  else {
    if(o.freeze) parts.push_back("frozen fit");
    if(o.strength < 1) { char b[32]; snprintf(b, sizeof(b), "strength %.2f", o.strength); parts.push_back(b); }
    if(!o.phases_off.empty()) {
      std::string s = "off in ";
      for(size_t i = 0; i < o.phases_off.size(); i++) s += (i ? ", " : "") + o.phases_off[i];
      parts.push_back(s);
    }
  }
  if(parts.empty()) return "";
  std::string out = "human: ";
  for(size_t i = 0; i < parts.size(); i++) out += (i ? ", " : "") + parts[i];
  if(!o.reason.empty()) out += " (" + o.reason + ")";
  return out;
}

// store.read_path: the doc, or '' + why
inline bool read_corrections(const std::string &path, double now_utc, ojson &doc, std::string &why) {
  if(!exists(path)) { why = "no corrections file yet"; return false; }
  if(!osafetch::read_ojson(path, doc)) { why = "unreadable corrections file"; return false; }
  if(!doc.is_object() || !doc.contains("schema") || !doc["schema"].is_number_integer() || doc["schema"].get<int64_t>() != 1 ||
     !doc.contains("model") || !doc["model"].is_string() || doc["model"].get<std::string>() != "sip") {
    why = "corrections file of another schema or model"; return false;
  }
  std::string g = doc.contains("generated") ? (doc["generated"].is_string() ? doc["generated"].get<std::string>() : doc["generated"].dump()) : "None";
  int y, mo, d, h, mi, s, off; int64_t us; bool aware;
  if(!parse_iso_local(g, y, mo, d, h, mi, s, us, aware, off)) { why = "corrections file without a time"; return false; }
  struct tm t{};
  t.tm_year = y - 1900; t.tm_mon = mo - 1; t.tm_mday = d; t.tm_hour = h; t.tm_min = mi; t.tm_sec = s;
  // a naive time is the machine's local time (store.aware: astimezone()); this process runs in US Eastern
  int64_t made = (int64_t)timegm(&t) - (aware ? off : local_offset_of_wall(y, mo, d, h, mi, s));
  double age = (now_utc - (double)made - us / 1e6) / 3600.0;
  if(age > 36.0) { why = "corrections too old"; return false; }
  if(age < -1) { why = "corrections file from the future (clock?)"; return false; }
  return true;
}

inline void scale_sip(ojson &doc, const Override &o) {
  if(!o.present || (o.strength >= 1 && o.phases_off.empty())) return;
  ojson phases = doc.contains("phases") && osafetch::truthy(doc["phases"]) ? doc["phases"] : ojson::object();
  for(auto &p : o.phases_off) if(phases.is_object()) phases.erase(p);
  double s = o.strength;
  if(s < 1 && phases.is_object()) {
    for(auto &kv : phases.items()) {
      ojson &fit = kv.value();
      if(!fit.is_object()) continue;
      double f;
      if(fit.contains("score_offset") && num_of(fit["score_offset"], f)) fit["score_offset"] = fit["score_offset"].get<double>() * s;
      for(const char *k : {"dip_factor", "target_factor", "stop_factor"})
        if(fit.contains(k) && num_of(fit[k], f)) fit[k] = 1 + (f - 1) * s;
      if(fit.contains("features") && fit["features"].is_object())
        for(auto &fe : fit["features"].items()) {
          ojson &feat = fe.value();
          if(feat.is_object() && feat.contains("points_per_sd") && num_of(feat["points_per_sd"], f))
            feat["points_per_sd"] = feat["points_per_sd"].get<double>() * s;
        }
    }
  }
  doc["phases"] = phases;
}

inline ojson sip_caps() {
  ojson c = ojson::object();
  c["score_down"] = -10.0; c["score_up"] = 5.0; c["feature_each"] = 4.0; c["feature_total"] = 8.0; c["total"] = 12.0;
  c["total_up"] = 5.0; c["dip"] = ojson::array({0.70, 1.15}); c["target"] = ojson::array({0.80, 1.15});
  c["stop"] = ojson::array({0.90, 1.20});
  return c;
}

inline ojson corrections_at(const std::string &data, const RunTime &now, bool enabled, std::string &why, std::string &file) {
  if(!enabled) { why = "OSA_REGRESSION off"; return ojson::object(); }
  std::string warn;
  Override o = load_override(data, warn);
  if(!o.apply) { why = "human override: off"; return ojson::object(); }
  std::string path;
  if(o.freeze) path = override_file(data, "frozen.json");
  else {
    std::string dir = data + "/var/osa_regression/sip";
    path = dir + "/corrections.json";
    std::vector<std::string> older;
    DIR *dp = opendir((dir + "/history").c_str());
    if(dp) {
      while(struct dirent *e = readdir(dp)) {
        std::string n = e->d_name;
        if(n.size() > 5 && n.compare(n.size() - 5, 5, ".json") == 0 && n[0] != '.' && n.substr(0, n.size() - 5) <= now.stamp)
          older.push_back(n);
      }
      closedir(dp);
    }
    std::sort(older.begin(), older.end());
    if(!older.empty()) path = dir + "/history/" + older.back();
  }
  file = path;
  ojson doc;
  if(!read_corrections(path, now.ns / 1e9, doc, why)) return ojson::object();
  std::string note = override_note(o);
  scale_sip(doc, o);
  if(!note.empty()) doc["human"] = note;
  doc["sip_caps"] = sip_caps();
  return doc;
}

// ---- the request ----
struct Request {
  ojson raw;
  std::string now_iso, stamp, phase;
  ojson tickers = ojson::array(), settings = ojson::object();
  std::string universe, universe_dtypes, gainers, gainers_dtypes;
  std::string bars_dir;                         // bars.jsonl + bar_sources.json + bar_errors.json (feed lines)
  std::vector<std::string> bars_files;          // osa_fetch bars output (feed lines + a summary line)
  std::string hot_entries;                      // a JSON list of hot entries (a replay: the ones the run read)
  // the hot picks (picks.py): picks_entries = a JSON list of the picks the run read (the Python gather's, live and in a
  // replay); else picks_file = a picks/active.json, its picks active at the run's time (expires_at after now)
  std::string picks_entries, picks_file;
  std::string news_items;                       // {symbol: [news database items]} read in place of the database (a replay)
  std::string news_data, news_mode = "stack";
  int64_t news_until_ns = 0;                    // > 0: items published after it are left out (a replay)
  // the SIP disk cache (datacache.cache_dir) whose news_stack/<S>.pkl holds the run's direct news fetch of a symbol the
  // news manager does not cover ('' = none: OSA_SIP_CACHE off)
  std::string news_cache;
  std::string data;                             // the OSA data folder (corrections); '' = none
  bool regression = true;
  std::string all_stocks;
  std::string profile = "yahoo", profile_table, market_dir;
  double profile_at = 0, profile_until = 0;
  // the recorded Yahoo info of a replay: <yahoo_file> = {symbol: info} (yahoo = "recorded"; feeds off then)
  std::string yahoo = "off", yahoo_file;
  // the profile feeds (feeds.h): the registry file (missing: the yahoo fallback alone), the repo the commands are
  // relative to, the python for .py commands; feeds_off: none (a replay); cache_write: the feeds may write their caches
  std::string feeds_file, repo, feed_python, data_dir_for_feeds;
  bool feeds_off = false, cache_write = false;
};

inline std::string rs(const ojson &j, const char *k, const std::string &d = "") {
  return j.contains(k) && j[k].is_string() ? j[k].get<std::string>() : d;
}
inline double rn(const ojson &j, const char *k, double d) { return j.contains(k) && j[k].is_number() ? j[k].get<double>() : d; }

inline bool parse_request(const ojson &j, Request &r, std::string &err) {
  if(!j.is_object()) { err = "the request is not an object"; return false; }
  r.raw = j;
  r.now_iso = rs(j, "now");
  if(r.now_iso.empty()) { err = "the request has no now"; return false; }
  r.stamp = rs(j, "stamp");
  r.phase = rs(j, "phase");
  if(j.contains("tickers") && j["tickers"].is_array()) r.tickers = j["tickers"];
  if(j.contains("settings") && j["settings"].is_object()) r.settings = j["settings"];
  r.universe = rs(j, "universe"); r.gainers = rs(j, "gainers");
  r.universe_dtypes = rs(j, "universe_dtypes"); r.gainers_dtypes = rs(j, "gainers_dtypes");
  r.bars_dir = rs(j, "bars_dir");
  if(j.contains("bars_files") && j["bars_files"].is_array())
    for(auto &f : j["bars_files"]) if(f.is_string()) r.bars_files.push_back(f.get<std::string>());
  r.hot_entries = rs(j, "hot_entries");
  r.picks_entries = rs(j, "picks_entries");
  r.picks_file = rs(j, "picks_file");
  r.news_items = rs(j, "news_items");
  r.news_data = rs(j, "news_data");
  r.news_mode = rs(j, "news_mode", "stack");
  r.news_cache = rs(j, "news_cache");
  r.news_until_ns = j.contains("news_until_ns") && j["news_until_ns"].is_number() ? j["news_until_ns"].get<int64_t>() : 0;
  r.data = rs(j, "data");
  r.regression = !(j.contains("regression") && j["regression"].is_boolean() && !j["regression"].get<bool>());
  r.all_stocks = rs(j, "all_stocks");
  r.profile = rs(j, "profile", "yahoo");
  r.profile_table = rs(j, "profile_table");
  r.market_dir = rs(j, "market_dir");
  r.profile_at = rn(j, "profile_at", 0);
  r.profile_until = rn(j, "profile_until", 0);
  r.yahoo = rs(j, "yahoo", "off");
  r.yahoo_file = rs(j, "yahoo_file");
  r.feeds_file = rs(j, "feeds_file");
  r.repo = rs(j, "repo");
  r.feed_python = rs(j, "feed_python");
  r.feeds_off = j.contains("feeds_off") && j["feeds_off"].is_boolean() && j["feeds_off"].get<bool>();
  r.cache_write = j.contains("cache_write") && j["cache_write"].is_boolean() && j["cache_write"].get<bool>();
  return true;
}

inline std::string dtypes_of(const std::string &csv, const std::string &given) {
  if(!given.empty()) return given;
  if(csv.size() > 4 && csv.compare(csv.size() - 4, 4, ".csv") == 0) return csv.substr(0, csv.size() - 4) + "_dtypes.json";
  return "";
}

struct Gathered {
  ojson summary = ojson::object();
  std::string error;
};

// ---- the profile feeds: fallback (merged into what Finviz left empty) and test (a side file only) ----
struct FeedsOutcome { ojson summary = ojson::array(), needs = ojson::object(), tests = ojson::object(); std::string report; };

inline std::string feed_input(const Request &rq, const std::string &role, double time_limit, const std::vector<std::string> &syms,
                              const ojson &missing, const RunTime &now, const std::string &stamp, const std::string &phase) {
  ojson st = ojson::object();
  for(const char *k : {"retries", "retry_wait", "request_delay", "profile_source", "history", "news_days", "finviz_max_age"})
    if(rq.settings.contains(k)) st[k] = rq.settings[k];
  ojson in = ojson::object();
  in["role"] = role; in["symbols"] = syms; in["missing"] = missing; in["now"] = rq.now_iso; in["now_ns"] = now.ns;
  in["stamp"] = stamp; in["phase"] = phase; in["settings"] = st; in["data"] = rq.data; in["cache_write"] = rq.cache_write;
  in["time_limit"] = time_limit;                 // the feed should answer before it (it is killed at it)
  return in.dump();
}

// infos: symbol -> info (Finviz's, or empty); finviz: the symbols that had a table row
inline FeedsOutcome run_feeds(const Request &rq, std::map<std::string, ojson> &infos, const std::set<std::string> &finviz,
                              const std::vector<std::string> &order, const RunTime &now, const std::string &stamp,
                              const std::string &phase) {
  FeedsOutcome fo;
  std::vector<std::string> warn;
  std::vector<Feed> feeds = rq.feeds_off ? std::vector<Feed>() : load_feeds(rq.feeds_file, warn);
  for(auto &w : warn) fo.summary.push_back(ojson{{"warning", w}});
  const auto &all = profile_fields();
  auto missing_of = [&](const std::string &sym) {
    std::vector<std::string> m;
    for(auto &f : all) if(!infos[sym].contains(f) || infos[sym][f].is_null()) m.push_back(f);
    return m;
  };
  for(auto &sym : order)                         // the symbols the table could not fill (no row at all)
    if(!finviz.count(sym)) fo.needs[sym] = ojson{{"missing", missing_of(sym)}, {"filled_by", ojson::object()}};
  auto pick = [&](const Feed &f, ojson &missing) {
    std::vector<std::string> syms;
    for(auto &sym : order) {
      bool want = f.for_ == "all" || (f.for_ == "missing_rows" && !finviz.count(sym)) ||
                  (f.for_ == "missing_fields" && !missing_of(sym).empty());
      if(!want) continue;
      std::vector<std::string> m;
      for(auto &x : missing_of(sym)) if(std::find(f.fields.begin(), f.fields.end(), x) != f.fields.end()) m.push_back(x);
      if(f.role == "fallback" && m.empty()) continue;
      syms.push_back(sym);
      missing[sym] = f.role == "test" ? ojson(f.fields) : ojson(m);
    }
    return syms;
  };
  std::string report;
  for(auto &f : feeds) {
    if(!f.enabled) { fo.summary.push_back(ojson{{"feed", f.name}, {"role", f.role}, {"enabled", false}}); continue; }
    ojson missing = ojson::object();
    std::vector<std::string> syms = pick(f, missing);
    ojson rec = {{"feed", f.name}, {"role", f.role}, {"symbols", syms.size()}};
    if(syms.empty()) { rec["ran"] = false; fo.summary.push_back(rec); continue; }
    FeedRun r = run_feed(f, rq.feed_python, rq.repo, feed_input(rq, f.role, f.timeout, syms, missing, now, stamp, phase));
    rec["sec"] = r.sec;
    if(!r.error.empty()) rec["error"] = r.error;
    if(!r.log.empty()) rec["log"] = r.log;
    int filled = 0;
    if(r.error.empty() && f.role == "fallback") {
      for(auto &sym : syms) {
        if(!r.rows.contains(sym) || !r.rows[sym].is_object()) continue;
        for(auto &x : missing[sym]) {
          std::string k = x.get<std::string>();
          const ojson &row = r.rows[sym];
          if(!row.contains(k) || row[k].is_null() || (infos[sym].contains(k) && !infos[sym][k].is_null())) continue;
          infos[sym][k] = row[k];
          filled++;
          if(fo.needs.contains(sym)) fo.needs[sym]["filled_by"][k] = f.name;
        }
      }
      rec["filled"] = filled;
    } else if(r.error.empty()) {                 // test: compared with what is published, never merged
      ojson diff = ojson::object();
      int same = 0, differ = 0, only_test = 0, only_pub = 0;
      for(auto &sym : syms) {
        const ojson row = r.rows.contains(sym) && r.rows[sym].is_object() ? r.rows[sym] : ojson::object();
        for(auto &k : f.fields) {
          bool ht = row.contains(k) && !row[k].is_null(), hp = infos[sym].contains(k) && !infos[sym][k].is_null();
          if(!ht && !hp) continue;
          if(ht && hp && row[k] == infos[sym][k]) { same++; continue; }
          if(ht && hp) differ++; else if(ht) only_test++; else only_pub++;
          diff[sym][k] = ojson::array({hp ? infos[sym][k] : ojson(nullptr), ht ? row[k] : ojson(nullptr)});
        }
      }
      rec["equal"] = same; rec["differ"] = differ; rec["only_test"] = only_test; rec["only_published"] = only_pub;
      fo.tests[f.name] = {{"rows", r.rows}, {"diff", diff}, {"sec", r.sec}};
      report += f.name + ": " + std::to_string(syms.size()) + " symbols, " + std::to_string(same) + " fields equal, " +
                std::to_string(differ) + " differ, " + std::to_string(only_test) + " only in the feed, " +
                std::to_string(only_pub) + " only published\n";
      int shown = 0;
      for(auto it = diff.begin(); it != diff.end() && shown < 20; ++it)
        for(auto jt = it.value().begin(); jt != it.value().end() && shown < 20; ++jt, ++shown)
          report += "  " + it.key() + " " + jt.key() + ": published " + jt.value()[0].dump() + ", " + f.name + " " +
                    jt.value()[1].dump() + "\n";
    } else if(f.role == "test") {
      fo.tests[f.name] = {{"error", r.error}, {"sec", r.sec}};
      report += f.name + ": " + r.error + "\n";
    }
    fo.summary.push_back(rec);
  }
  fo.report = report;
  return fo;
}

// ---- the direct news fetch of an uncovered symbol (news_source.NewsStackProvider.news) ----
// datacache._safe
inline std::string cache_safe(const std::string &s) {
  std::string o;
  for(char c : s) o += (std::isalnum((unsigned char)c) || c == '.' || c == '_' || c == '^' || c == '=' || c == '-') ? c : '_';
  return o;
}

// NewsStackProvider.cached(symbol): the news_stack entry when fresh (0 <= read time - fetched < 15 min). The Python
// run reads it during the run, after prefetch_news wrote every stale / missing entry of an uncovered symbol, so the
// file still holds what it read: fresh against the run's time (fetched at or after now - 15 min; a later write in the
// same run is newer). false: no usable entry (missing, stale, unreadable; why in `why`)
inline bool cached_news(const std::string &cache_dir, const std::string &sym, double run_now, std::vector<ojson> &out,
                        std::string &why) {
  // the Python run's .pkl record, or the C++ driver's .json one (osa_sip_driver: the same record); the newer of the two
  std::string base = cache_dir + "/news_stack/" + cache_safe(sym);
  bool ok, okj;
  std::string data = slurp(base + ".pkl", ok);
  std::string jtext = slurp(base + ".json", okj);
  if(!ok && !okj) { why = "no cache entry"; return false; }
  ojson rec, jrec;
  if(ok && !read_pickle(data, rec, why)) {
    if(!okj) { why = "unreadable cache entry: " + why; return false; }
    rec = nullptr;
  }
  if(okj) {
    try { jrec = ojson::parse(jtext); } catch(...) { jrec = nullptr; }
    auto fetched = [](const ojson &r) { return r.is_object() && r.contains("fetched") && r["fetched"].is_number() ? r["fetched"].get<double>() : -1e300; };
    if(jrec.is_object() && (!ok || rec.is_null() || fetched(jrec) > fetched(rec))) rec = jrec;
    else if(!ok || rec.is_null()) { why = "unreadable cache entry: bad JSON"; return false; }
  }
  if(!rec.is_object() || !rec.contains("fetched") || !rec["fetched"].is_number() || !rec.contains("value")) {
    why = "not a cache record"; return false;
  }
  double f = rec["fetched"].get<double>();
  if(!(run_now - f < 15 * 60)) { why = "stale cache entry"; return false; }
  if(!rec["value"].is_array()) { why = "cache value is not a list"; return false; }
  for(auto &i : rec["value"]) out.push_back(i);
  return true;
}

// NewsStackProvider.with_stored: the stored items (newest first) + the fetched items whose id is not stored, in order
inline void with_stored(std::vector<ojson> &stored, const std::vector<ojson> &fetched) {
  std::set<std::string> seen;
  for(auto &i : stored) seen.insert(i.is_object() && i.contains("id") ? i["id"].dump() : "null");
  for(auto &i : fetched) {
    std::string id = i.is_object() && i.contains("id") ? i["id"].dump() : "null";
    if(!seen.count(id)) stored.push_back(i);
  }
}

// ---- the gather ----
inline Gathered gather(const Request &rq, const std::string &out) {
  using clock = std::chrono::steady_clock;
  auto t0 = clock::now();
  auto ms = [&](clock::time_point a) { return std::chrono::duration<double>(clock::now() - a).count(); };
  Gathered g;
  ojson &sum = g.summary;
  std::error_code ec;
  fs::create_directories(out, ec);
  if(ec) { g.error = "cannot create " + out + ": " + ec.message(); return g; }
  RunTime now = run_time(rq.now_iso);
  if(!now.ok) { g.error = "unreadable now: " + rq.now_iso; return g; }
  std::string stamp = rq.stamp.empty() ? now.stamp : rq.stamp;
  std::string phase = rq.phase.empty() ? siprun::session_phase(rq.now_iso) : rq.phase;
  const ojson &st = rq.settings;
  auto sflag = [&](const char *k, bool d) { return st.contains(k) && st[k].is_boolean() ? st[k].get<bool>() : d; };

  // meta.json (config.settings_record: no secrets)
  ojson settings = st;
  settings.erase("finviz_auth");
  ojson meta = ojson::object();
  meta["stamp"] = stamp; meta["now"] = rq.now_iso; meta["now_ns"] = now.ns; meta["now_wall_ns"] = now.wall_ns;
  meta["phase"] = phase; meta["tickers"] = rq.tickers; meta["settings"] = settings;
  // run_inputs.write: the shared market regime as recorded, lifted to the top (when it is a non-empty record)
  if(settings.contains("market_regime") && settings["market_regime"].is_object() && !settings["market_regime"].empty())
    meta["market_regime"] = settings["market_regime"];

  // the screens: copied as the screens wrote them (pandas to_csv + dtypes); none = pandas' empty frame
  auto copy_frame = [&](const std::string &csv, const std::string &dt, const std::string &name) -> bool {
    bool ok1 = false, ok2 = false;
    std::string text = csv.empty() ? "" : slurp(csv, ok1);
    std::string dts = dt.empty() ? "" : slurp(dt, ok2);
    if(!ok1) { text = "\n"; dts = "{}\n"; ok2 = true; }
    if(!ok2) dts = "{}\n";
    return spit(out + "/" + name + ".csv", text) && spit(out + "/" + name + "_dtypes.json", dts);
  };
  if(!copy_frame(rq.universe, dtypes_of(rq.universe, rq.universe_dtypes), "universe") ||
     !copy_frame(rq.gainers, dtypes_of(rq.gainers, rq.gainers_dtypes), "gainers")) { g.error = "cannot write the screens"; return g; }

  // the news hot list (pipeline.read_news_hot: off without the news stack or with news_hot off)
  auto t_hot = clock::now();
  bool news_on = rq.news_mode == "stack" && !rq.news_data.empty();
  ojson hot = ojson::array();
  std::string hot_from;
  if(!rq.hot_entries.empty()) {
    ojson h;
    if(osafetch::read_ojson(rq.hot_entries, h) && h.is_array()) hot = h;
    hot_from = "recorded";
  } else if(news_on && sflag("news_hot", true)) {
    double max_age = rn(st, "news_hot_max_age_min", 240);
    for(auto &e : osafetch::read_hot(rq.news_data, max_age, now.ns / 1e9)) hot.push_back(e);
    hot_from = "hot_list.json";
  }
  sum["hot"] = hot.size();
  sum["hot_from"] = hot_from;
  sum["hot_sec"] = ms(t_hot);

  // select (pipeline.select_symbols; stable on equal changes)
  siprun::RunInputs in;
  in.meta = meta;
  in.settings = in.meta["settings"];
  in.now = rq.now_iso; in.stamp = stamp; in.phase = phase;
  std::string err;
  if(!siprun::read_csv(out + "/universe.csv", in.universe, err) || !siprun::read_csv(out + "/gainers.csv", in.gainers, err)) {
    g.error = err; return g;
  }
  in.news_hot = hot;
  // the hot picks (picks.for_run): recorded, or the active file's picks still active at the run's time
  ojson picks = ojson::array();
  if(!rq.picks_entries.empty()) {
    ojson pk;
    if(osafetch::read_ojson(rq.picks_entries, pk) && pk.is_array()) picks = pk;
  } else if(!rq.picks_file.empty()) {
    ojson doc;
    if(osafetch::read_ojson(rq.picks_file, doc) && doc.is_object() && doc.contains("picks") && doc["picks"].is_array()) {
      std::vector<ojson> act;
      for(auto &p : doc["picks"])
        if(p.is_object() && p.contains("expires_at") && p["expires_at"].is_string() && p["expires_at"].get<std::string>() > rq.now_iso)
          act.push_back(p);
      std::stable_sort(act.begin(), act.end(), siprun::pick_before);
      for(auto &p : act) picks.push_back(p);
    }
  }
  in.picks = picks;
  sum["picks"] = picks.size();
  siprun::Selection sel = siprun::select(in);
  sum["symbols"] = sel.symbols.size();

  // the bars: feed lines in the Python run's layout (json.dumps of each line)
  auto t_bars = clock::now();
  std::string bars;
  ojson sources = ojson::object(), errors = ojson::object(), naive_of = ojson::object();
  size_t nlines = 0;
  std::string history = rs(st, "history", "1y");
  std::map<std::string, long> daily;              // the run's daily bars per symbol (pipeline.analyze_ticker: min_bars)
  auto count = [&](const ojson &x) {
    if(rs(x, "k") == "d" && rs(x, "p") == history && rs(x, "i") == "1d") daily[rs(x, "s")]++;
  };
  if(!rq.bars_dir.empty()) {
    bool ok;
    std::string text = slurp(rq.bars_dir + "/bars.jsonl", ok);
    size_t a = 0;
    while(a < text.size()) {
      size_t b = text.find('\n', a);
      if(b == std::string::npos) b = text.size();
      if(b > a) {
        try {
          ojson x = ojson::parse(text.begin() + (long)a, text.begin() + (long)b);
          count(x);
          bars += py_dumps(x); bars += '\n'; nlines++;
        }
        catch(...) { g.error = "bars.jsonl: an unreadable line"; return g; }
      }
      a = b + 1;
    }
    ojson s, e;
    if(osafetch::read_ojson(rq.bars_dir + "/bar_sources.json", s) && s.is_object()) sources = s;
    if(osafetch::read_ojson(rq.bars_dir + "/bar_errors.json", e) && e.is_object()) errors = e;
    ojson nv;                                     // each daily frame's index naive or not (run_inputs.write)
    if(osafetch::read_ojson(rq.bars_dir + "/bar_naive.json", nv) && nv.is_object()) naive_of = nv;
  }
  for(auto &f : rq.bars_files) {                  // osa_fetch bars: its lines, each answered request alpaca_sip
    std::ifstream h(f);
    std::string line;
    while(std::getline(h, line)) {
      if(line.empty()) continue;
      ojson x;
      try { x = ojson::parse(line); } catch(...) { continue; }
      if(!x.is_object() || !x.contains("k")) continue;            // the summary line {"missing", "error"}
      count(x);
      bars += py_dumps(x); bars += '\n'; nlines++;
      std::string key = rs(x, "s") + "|" + rs(x, "p") + "|" + rs(x, "i");
      if(!sources.contains(key)) sources[key] = "alpaca_sip";
    }
  }
  sum["bar_lines"] = nlines;
  sum["bars_sec"] = ms(t_bars);

  // inputs.json: every analyzed symbol with daily bars (export_snapshot: a symbol without its daily answer is skipped)
  auto t_in = clock::now();
  ProfileTable prof;
  if(rq.profile == "finviz") {
    std::string file = rq.profile_table;
    if(file.empty() && !rq.market_dir.empty()) {
      double at = rq.profile_at > 0 ? rq.profile_at : (double)time(nullptr);
      file = latest_finviz_file(rq.market_dir, "profile", rn(st, "finviz_max_age", 0.5), at, rq.profile_until);
    }
    if(!file.empty()) prof = load_profile(file);
    else prof.why = "no fresh profile table";
  }
  sum["profile"] = rq.profile;
  sum["profile_table"] = prof.file;
  if(!prof.why.empty()) sum["profile_why"] = prof.why;
  sum["profile_sec"] = ms(t_in);
  long min_bars = (long)rn(st, "min_bars", 60);
  int news_days = (int)rn(st, "news_days", 3);
  static const char *INFO_FIELDS[] = {"floatShares", "sharesShort", "shortPercentOfFloat", "shortRatio", "marketCap",
                                      "longName", "shortName", "sector", "industry"};
  ojson given = ojson::object();
  if(!rq.news_items.empty() && (!osafetch::read_ojson(rq.news_items, given) || !given.is_object())) given = ojson::object();
  ojson recorded_yahoo = ojson::object();
  if(rq.yahoo == "recorded" && (!osafetch::read_ojson(rq.yahoo_file, recorded_yahoo) || !recorded_yahoo.is_object()))
    recorded_yahoo = ojson::object();
  ojson inputs = ojson::object();
  ojson no_profile = ojson::array(), no_bars = ojson::array(), short_bars = ojson::array(), fed = ojson::array();
  int news_symbols = 0, ties = 0;
  double news_sec = 0;
  // the news manager's coverage (news_source: Coverage), at the run's time
  osafetch::NewsCoverage coverage(rq.news_data, now.ns / 1e9);
  int news_joined = 0;
  int subj_about = 0, subj_context = 0, subj_none = 0;
  ojson news_extra = ojson::object(), news_uncached = ojson::object();
  // pass 1: the symbols with an entry and their Finviz info
  std::vector<std::string> order, profiled;
  std::map<std::string, ojson> infos;
  std::set<std::string> finviz_rows, failed_set;
  for(auto &sym : sel.symbols) {
    std::string key = sym + "|" + history + "|1d";
    if(!sources.contains(key)) { no_bars.push_back(sym); continue; }
    order.push_back(sym);
    // too few daily bars: the run fails the symbol before it reads the profile or the news (analyze_ticker), so its
    // entry has neither (osa_sip_run fails it the same way)
    if(daily[sym] < min_bars) { short_bars.push_back(sym); failed_set.insert(sym); continue; }
    profiled.push_back(sym);
    ojson info = ojson::object();
    if(rq.profile == "finviz") {
      std::string u = sym;
      for(auto &c : u) c = (char)std::toupper((unsigned char)c);
      auto it = prof.info.find(u);
      if(it != prof.info.end() && !it->second.empty()) { info = it->second; finviz_rows.insert(sym); }
    }
    if(info.empty() && recorded_yahoo.contains(sym) && recorded_yahoo[sym].is_object()) {   // a replay
      info = recorded_yahoo[sym];
      finviz_rows.insert(sym);                  // filled: no feed asked
    }
    infos[sym] = info;
  }
  // the fallback feeds fill what is still empty (FinvizProfileProvider: Yahoo's info for a ticker the table lacks),
  // the test feeds run beside them
  auto t_feeds = clock::now();
  FeedsOutcome fo = run_feeds(rq, infos, finviz_rows, profiled, now, stamp, phase);
  sum["feeds"] = fo.summary;
  sum["feeds_sec"] = ms(t_feeds);
  // pass 2: the entries
  for(auto &sym : order) {
    std::string key = sym + "|" + history + "|1d";
    std::string src = sources[key].is_string() ? sources[key].get<std::string>() : "";
    // the daily frame's own tz when the Python export says it (bar_naive.json), else by its source: Alpaca daily
    // frames are naive, Yahoo's US Eastern
    bool naive = naive_of.contains(key) && naive_of[key].is_boolean() ? naive_of[key].get<bool>()
                                                                       : src.rfind("yahoo", 0) != 0;
    bool failed = failed_set.count(sym) > 0;
    ojson info = failed ? ojson::object() : infos[sym];
    if(!failed) {
      bool any = false;
      for(auto &k : profile_fields()) if(info.contains(k) && !info[k].is_null()) any = true;
      if(!any) no_profile.push_back(sym);
      else if(!finviz_rows.count(sym)) fed.push_back(sym);
    }
    ojson e = ojson::object();
    for(const char *k : INFO_FIELDS) if(info.contains(k) && !info[k].is_null()) e[k] = info[k];
    auto tn = clock::now();
    std::vector<ojson> items;
    if(failed) {}
    else if(given.contains(sym) && given[sym].is_array()) {
      for(auto &i : given[sym]) items.push_back(i);
    } else if(news_on) {
      items = osafetch::news_for(rq.news_data, sym, now.ns / 1e9);
      // a symbol the news manager does not cover: the run's direct fetch (the cache) joined as with_stored does
      if(!rq.news_cache.empty() && !coverage.covered(sym)) {
        std::vector<ojson> fetched;
        std::string why;
        if(cached_news(rq.news_cache, sym, now.ns / 1e9, fetched, why)) {
          size_t before = items.size();
          with_stored(items, fetched);
          news_joined++;
          if(items.size() > before) news_extra[sym] = (int)(items.size() - before);
        } else news_uncached[sym] = why;
      }
      if(rq.news_until_ns > 0) {
        std::vector<ojson> keep;
        for(auto &i : items) {
          double ts;
          if(osafetch::parse_iso_utc(osafetch::jstr_of(i, "time"), ts) && ts * 1e9 > (double)rq.news_until_ns) continue;
          keep.push_back(i);
        }
        items.swap(keep);
      }
    }
    // only the symbol's own items (their subjects) are news; the mention-only ones are context (news_source.mark)
    osafetch::SubjectCounts sc;
    items = osafetch::split_subjects(items, sym, sc);
    subj_about += sc.about; subj_context += sc.context; subj_none += sc.no_subjects;
    ojson nf = osafetch::news_fields(items, now.ns, news_days, naive);
    news_sec += std::chrono::duration<double>(clock::now() - tn).count();
    if(!items.empty()) news_symbols++;
    if(nf.value("tie", false)) ties++;
    for(const char *k : {"news_count", "tagged_news_count", "latest_news", "news_tags", "news_newest_ns", "news_naive",
                         "news_sources", "news_rating"}) e[k] = nf[k];
    e["news_context_count"] = sc.context;
    // info.get('earningsTimestamp') or info.get('earningsTimestampStart')
    auto truthy_at = [&](const char *k) { return info.contains(k) && osafetch::truthy(info[k]); };
    e["earnings_ts"] = truthy_at("earningsTimestamp") ? info["earningsTimestamp"]
                     : info.contains("earningsTimestampStart") ? info["earningsTimestampStart"] : ojson(nullptr);
    std::string name = sym;
    for(size_t p; (p = name.find('^')) != std::string::npos;) name.replace(p, 1, "IDX_");
    e["tam_report"] = !rq.all_stocks.empty() && exists(rq.all_stocks + "/" + name + "/" + name + ".html")
                        ? "all_stocks/" + name + "/" + name + ".html" : "";
    inputs[sym] = e;
  }
  sum["entries"] = inputs.size();
  sum["no_profile"] = no_profile;
  sum["no_daily_bars"] = no_bars;
  sum["short_daily_bars"] = short_bars;
  sum["fed_profile"] = fed;
  sum["news_symbols"] = news_symbols;
  sum["news_ties"] = ties;
  sum["news_sec"] = news_sec;
  sum["news_manager_fresh"] = coverage.fresh;
  sum["news_cache_joined"] = news_joined;
  sum["news_subjects"] = ojson{{"about", subj_about}, {"context", subj_context}, {"no_subjects", subj_none}};
  sum["news_cache_extra"] = news_extra;
  sum["news_uncached"] = news_uncached;
  sum["inputs_sec"] = ms(t_in);

  // corrections.json
  std::string cwhy, cfile;
  ojson corr = rq.data.empty() ? ojson::object() : corrections_at(rq.data, now, rq.regression, cwhy, cfile);
  sum["corrections"] = corr.empty() ? (cwhy.empty() ? "none" : cwhy) : "applied";
  sum["corrections_file"] = cfile;

  bool ok = spit(out + "/inputs.json", py_dumps(inputs) + "\n") &&
            spit(out + "/meta.json", py_dumps(meta, 1) + "\n") &&
            spit(out + "/news_hot.json", py_dumps(hot) + "\n") &&
            spit(out + "/picks.json", py_dumps(picks) + "\n") &&
            spit(out + "/corrections.json", py_dumps(corr) + "\n") &&
            spit(out + "/bar_sources.json", py_dumps(sources) + "\n") &&
            spit(out + "/bar_naive.json", py_dumps(naive_of) + "\n") &&
            spit(out + "/bars.jsonl", bars) &&
            spit(out + "/bar_errors.json", py_dumps(errors, 1) + "\n") &&
            spit(out + "/needs_profile.json", fo.needs.dump(1) + "\n");
  if(ok && !fo.tests.empty()) {                  // the test feeds' answers and their diff: side files only
    ok = spit(out + "/feeds_test.json", fo.tests.dump(1) + "\n") && spit(out + "/feeds_test_report.txt", fo.report);
  }
  if(!ok) { g.error = "cannot write the inputs folder " + out; return g; }
  sum["stamp"] = stamp;
  sum["phase"] = phase;
  sum["seconds"] = ms(t0);
  return g;
}

}  // namespace sipinputs

#endif
