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
// cal_entries.h: calendar entries (the port of osa_public
// osa_news/calendar/entries.py): the state of each scheduled event,
// one JSONL file per scheduled ET day,
// <out>/<YYYY-MM-DD>/calendar.jsonl; a line is the entry's whole
// state and a later line of the same id its newer state (the news
// database's calendar branch reads the last one). Merging of the
// sources (revisions with both sources), status and surprise,
// FRED's actuals, and the manual overrides
// (<out>/inputs/manual.jsonl). Field names, values and line order
// are the DEV Python's.
// ----------------------------------------------------------- //
#ifndef OSA_NEWS_CALENDAR_ENTRIES_H
#define OSA_NEWS_CALENDAR_ENTRIES_H

#include <sys/stat.h>

#include <filesystem>
#include <fstream>
#include <functional>
#include <map>
#include <set>
#include <string>
#include <vector>

#include "cal_json.h"
#include "sources/cal_sources.h"

namespace osa::newscal {

static const int64_t US = 1000000;
static const int64_t POSTPONED_AFTER = 3 * 3600 * US;
static const int64_t FRED_LAG = 1 * 3600 * US;          // FRED is asked from an hour after the release time,
static const int64_t FRED_RETRY = 6 * 3600 * US;        // again at most every 6 h while it has no data yet,
static const int64_t FRED_GIVE_UP = 14 * 86400 * US;    // and not after 14 days
static const int64_t EARNINGS_POSTPONED_AFTER = 36 * 3600 * US;

// "now" as the Python has it: microseconds since the epoch (stamps are whole seconds)
struct Now {
  int64_t us = 0;
  int64_t sec() const { return us >= 0 ? us / US : -((-us + US - 1) / US); }
  std::string stamp() const { return utc_stamp(sec()); }
};

// x or y
inline json por(const json &a, const json &b) { return truthy(a) ? a : b; }
inline bool list_has(const json &l, const std::string &s) {
  if(!l.is_array()) return false;
  for(auto &x : l) if(x.is_string() && x.get_ref<const std::string &>() == s) return true;
  return false;
}
inline json without(const json &d, const char *k) { json c = d; if(c.is_object()) c.erase(k); return c; }

inline std::string slug(const std::string &s) {
  std::string l = ascii_lower(s), o;
  bool run = false;
  for(char c : l) {
    if((c >= 'a' && c <= 'z') || isdig(c)) { o += c; run = false; }
    else if(!run) { o += '-'; run = true; }
  }
  size_t a = o.find_first_not_of('-'), b = o.find_last_not_of('-');
  o = a == std::string::npos ? "" : o.substr(a, b - a + 1);
  return o.substr(0, 60);
}

// the same release under the names different sources give it
inline bool word_at(const std::string &n, size_t i) {
  if(i >= n.size()) return false;
  unsigned char c = (unsigned char)n[i];
  return std::isalnum(c) || c == '_' || c >= 0x80;
}
inline bool anchored(const std::string &n, const std::string &x) { return n == x || n == x + "\n"; }
inline std::string canonical_release(const std::string &name) {
  std::string n = ascii_lower(name);
  auto has = [&](const char *x) { return n.find(x) != std::string::npos; };
  if(has("gdp") || has("gross domestic product")) return "Gross Domestic Product";
  if(has("personal income and outlays")) return "Personal Income and Outlays";
  if(has("advance monthly sales") || has("retail and food services") || has("retail trade")) return "Advance Monthly Sales for Retail and Food Services";
  if(has("new residential construction")) return "New Residential Construction";
  if(has("consumer price index")) return "Consumer Price Index";
  if(has("producer price index")) return "Producer Price Index";
  if(has("employment situation")) return "Employment Situation";
  if(has("job openings")) return "Job Openings and Labor Turnover Survey";
  for(size_t p = n.find("jolts"); p != std::string::npos; p = n.find("jolts", p + 1))
    if(!(p > 0 && word_at(n, p - 1)) && !word_at(n, p + 5)) return "Job Openings and Labor Turnover Survey";
  if(anchored(n, "cpi") || anchored(n, "consumer price") || anchored(n, "consumer prices")) return "Consumer Price Index";
  if(anchored(n, "ppi")) return "Producer Price Index";
  for(const char *x : {"jobs", "jobs report", "nonfarm payrolls", "payrolls", "nfp"}) if(anchored(n, x)) return "Employment Situation";
  if(anchored(n, "pce")) return "Personal Income and Outlays";
  if(anchored(n, "retail sales")) return "Advance Monthly Sales for Retail and Food Services";
  if(anchored(n, "housing starts")) return "New Residential Construction";
  return name;
}

inline std::string entry_id(const json &e) {
  std::string base = py_strv(por(get(e, "symbol"), por(get(e, "name"), json(""))));
  if(get(e, "kind") == json("macro_release") && !truthy(get(e, "indicator"))) {
    json n = get_or(e, "name", "");
    std::string c = canonical_release(n.is_null() ? std::string() : py_strv(n));
    base = n.is_null() && c.empty() ? std::string() : c;
  }
  return "cal:" + py_strv(get(e, "day")) + ":" + py_strv(get(e, "kind")) + ":" + slug(base);
}

inline std::string utc_time(const std::string &day, const std::string &time_et) {
  if(time_et.empty()) return "";
  size_t c = time_et.find(':');
  if(c == std::string::npos || time_et.find(':', c + 1) != std::string::npos) throw ValueErr("bad time " + time_et);
  std::string hs = py_strip(time_et.substr(0, c)), ms = py_strip(time_et.substr(c + 1));
  if(hs.empty() || ms.empty() || !std::all_of(hs.begin(), hs.end(), isdig) || !std::all_of(ms.begin(), ms.end(), isdig))
    throw ValueErr("invalid literal for int(): " + time_et);
  int h = atoi(hs.c_str()), m = atoi(ms.c_str());
  if(h > 23) throw ValueErr("hour must be in 0..23");
  if(m > 59) throw ValueErr("minute must be in 0..59");
  return utc_stamp(et_epoch(parse_iso_date(day), h, m));
}

inline json new_entry(const json &raw, const Now &now) {
  json e = {{"kind", get(raw, "kind")}, {"name", get_or(raw, "name", "")}, {"agency", get_or(raw, "agency", "")},
            {"symbol", get_or(raw, "symbol", "")}, {"country", get_or(raw, "country", "US")}, {"period", get_or(raw, "period", "")},
            {"importance", get_or(raw, "importance", "low")}, {"day", raw.at("day")}, {"time_et", get_or(raw, "time_et", "")},
            {"time_firm", get_or(raw, "time_firm", "date_only")}, {"session", get_or(raw, "session", "")},
            {"consensus", get(raw, "consensus")}, {"consensus_source", get_or(raw, "consensus_source", "none")},
            {"prior", get(raw, "prior")}, {"actual", get(raw, "actual")}, {"actual_source", get_or(raw, "actual_source", "")},
            {"unit", get_or(raw, "unit", "")}, {"revenue_estimate", get(raw, "revenue_estimate")},
            {"revenue_actual", get(raw, "revenue_actual")}, {"typical_move", get(raw, "typical_move")},
            {"surprise", nullptr}, {"surprise_basis", ""}, {"status", "scheduled"},
            {"sources", json::array({get_or(raw, "source", "")})}, {"revisions", json::array()},
            {"notation_vote", truthy(get(raw, "notation_vote"))}, {"updated", now.stamp()}};
  e["indicator"] = truthy(get(raw, "indicator"));
  if(truthy(get(raw, "event"))) e["event"] = raw["event"];
  if(e["kind"] == json("macro_release") && !e["indicator"].get<bool>()) e["name"] = canonical_release(py_strv(e["name"]));
  e["time"] = utc_time(py_strv(e["day"]), py_strv(e["time_et"]));
  e["id"] = entry_id(e);
  return e;
}

// two sources' numbers that agree within rounding (a percent to 0.05, a level to 0.5 %)
inline bool same_number(const std::string &field, const json &a, const json &b) {
  if(!a.is_number() || !b.is_number() || field == "time_et") return false;
  double x = a.get<double>(), y = b.get<double>();
  if(std::fabs(x - y) <= 0.051) return true;
  return std::fabs(x - y) <= 0.005 * std::max(std::fabs(x), std::fabs(y));
}

// rev appended unless the same change (its time aside) is already there
inline void add_revision(json &e, const json &rev) {
  json same = without(rev, "at");
  for(auto &r : e["revisions"]) if(without(r, "at") == same) return;
  e["revisions"].push_back(rev);
}

inline json revision(const std::string &at, const std::string &field, const json &old, const json &old_source, const json &nw,
                     const json &new_source) {
  return json{{"at", at}, {"field", field}, {"old", old}, {"old_source", old_source}, {"new", nw}, {"new_source", new_source}};
}

// old updated by one source's view of it: new fields filled, changed fields kept as revisions (both sources)
inline json merge(const json &old, const json &raw, const Now &now) {
  json e = old;
  json manual = por(get(e, "manual"), json::object());
  json src = get_or(raw, "source", "");
  if(truthy(src) && src.is_string() && !list_has(e["sources"], src.get<std::string>())) e["sources"].push_back(src);
  std::string stamp = now.stamp();
  for(const char *fc : {"time_et", "period", "consensus", "prior", "actual", "revenue_estimate", "revenue_actual", "typical_move",
                        "importance", "session", "time_firm"}) {
    std::string f = fc;
    json v = get(raw, f);
    if(none_or_empty(v)) continue;
    if(manual.is_object() && manual.contains(f)) {           // a person set it: the source's value only as a revision
      if(get(e, f) != v && !same_number(f, get(e, f), v))
        add_revision(e, revision(stamp, f, v, por(get(raw, f + "_source"), src), get(e, f), "manual"));
      continue;
    }
    if(f == "time_firm" && get(e, "time_firm") == json("confirmed")) continue;
    if(f == "time_et" && get(e, "time_firm") == json("confirmed") && get(raw, "time_firm") != json("confirmed")) continue;
    if(none_or_empty(get(e, f))) {
      e[f] = v;
      if(f == "consensus") e["consensus_source"] = get_or(raw, "consensus_source", src);
      if(f == "actual") e["actual_source"] = get_or(raw, "actual_source", src);
    } else if(e[f] != v && !same_number(f, e[f], v)) {
      json first = (e["sources"].is_array() && !e["sources"].empty()) ? e["sources"][0] : json("");
      json was = por(get(e, f + "_source"), first);
      add_revision(e, revision(stamp, f, e[f], was, v, por(get(raw, f + "_source"), src)));
      if(f == "actual" && src == json("fred")) {
        e["actual"] = v;
        e["actual_source"] = get_or(raw, "actual_source", src);
      } else if(f == "time_et" && get(raw, "time_firm") == json("confirmed")) e["time_et"] = v;
    }
  }
  e["time"] = utc_time(py_strv(e["day"]), py_strv(e["time_et"]));
  e["updated"] = stamp;
  return e;
}

// actual - base, and round(x, n), keeping Python's int / float
inline json sub(const json &a, const json &b) {
  if(a.is_number_integer() && b.is_number_integer()) return json(a.get<int64_t>() - b.get<int64_t>());
  return json(a.get<double>() - b.get<double>());
}
inline json round_j(const json &x, int nd) { return x.is_number_integer() ? x : json(py_round(x.get<double>(), nd)); }

// status and surprise from the entry's state at now
inline json finish(const json &in, const Now &now, bool fred_on) {
  json e = in;
  json manual = por(get(e, "manual"), json::object());
  json ms = get(manual, "status");
  if(ms == json("postponed") || ms == json("cancelled")) { e["status"] = ms; return e; }
  if(!get(e, "actual").is_null()) {
    e["status"] = "released";
    std::string basis;
    json base;
    if(!get(e, "consensus").is_null()) { basis = "consensus"; base = e.at("consensus"); }
    else { basis = "prior"; base = get(e, "prior"); }
    if(!base.is_null()) {
      if(!e["actual"].is_number() || !base.is_number()) throw ValueErr("unsupported operand type(s) for -");
      json raw = sub(e["actual"], base);
      if(e.at("kind") == json("earnings") && truthy(base)) {
        e["surprise"] = py_round(raw.get<double>() / std::fabs(base.get<double>()), 4);
        e["surprise_basis"] = "(actual - " + basis + ") / |" + basis + "|";
      } else if(truthy(get(e, "typical_move"))) {
        e["surprise"] = py_round(raw.get<double>() / e["typical_move"].get<double>(), 3);
        e["surprise_basis"] = "(actual - " + basis + ") / typical move";
      } else {
        e["surprise"] = round_j(raw, 4);
        e["surprise_basis"] = "actual - " + basis;
      }
    }
    return e;
  }
  std::string t = truthy(get(e, "time")) ? py_strv(e["time"]) : "";
  int64_t when = t.empty() ? et_epoch(add_days(parse_iso_date(py_strv(e.at("day"))), 1), 0, 0) * US : parse_utc(t) * US;
  if(now.us >= when + POSTPONED_AFTER) {
    std::string name = py_strv(e.at("name"));
    bool covered = (fred_on && (fred_release(name) || is_fomc_decision(name))) ||
                   (e.at("kind") == json("earnings") && now.us >= when + EARNINGS_POSTPONED_AFTER);
    e["status"] = covered ? "postponed" : "unconfirmed";
  } else e["status"] = "scheduled";
  return e;
}

// a day's entries in Python dict order (first insertion keeps its place)
struct DayState {
  std::vector<std::string> order;
  std::map<std::string, json> m;
  bool has(const std::string &id) const { return m.count(id) > 0; }
  void set(const std::string &id, const json &e) { if(!m.count(id)) order.push_back(id); m[id] = e; }
  const json *find(const std::string &id) const { auto it = m.find(id); return it == m.end() ? nullptr : &it->second; }
};

// <out>/<day>/calendar.jsonl: the newest state of each entry; a changed state appends a line
struct CalendarStore {
  std::string out;
  explicit CalendarStore(std::string o) : out(std::move(o)) {}
  std::string path(const std::string &day) const { return out + "/" + day + "/calendar.jsonl"; }
  DayState load(const std::string &day) const {
    DayState got;
    std::ifstream h(path(day), std::ios::binary);
    if(!h) return got;
    std::string line;
    while(std::getline(h, line)) {
      json e;
      try { e = json::parse(line); } catch(...) { continue; }
      if(!e.is_object() || !truthy(get(e, "id"))) continue;
      got.set(py_strv(e["id"]), e);
    }
    return got;
  }
  // appends the entries whose state changed (the 'updated' time aside); returns how many
  int write(const std::string &day, const std::vector<json> &entries) const {
    DayState have = load(day);
    std::string text;
    int n = 0;
    for(auto &e : entries) {
      const json *old = have.find(py_strv(e["id"]));
      if(old && without(*old, "updated") == without(e, "updated")) continue;
      text += py_dumps(e, true) + "\n";
      n++;
    }
    if(n) {
      std::error_code ec;
      std::filesystem::create_directories(out + "/" + day, ec);
      std::ofstream f(path(day), std::ios::binary | std::ios::app);
      f << text;
      f.flush();
      if(!f) throw std::runtime_error("cannot write " + path(day));
    }
    return n;
  }
};

// ---------------------------------------------------------------- manual overrides
static const std::vector<std::string> MANUAL_ACTIONS = {"moved", "postponed", "cancelled", "actual", "clear"};
inline bool manual_action(const json &a) {
  if(!a.is_string()) return false;
  for(auto &x : MANUAL_ACTIONS) if(a.get<std::string>() == x) return true;
  return false;
}
inline std::string manual_path(const std::string &out) { return out + "/inputs/manual.jsonl"; }

inline std::string importance_of(const std::string &name) { return importance(canonical_release(name)); }

inline bool valid_hhmm(const std::string &t) {      // ([01]\d|2[0-3]):[0-5]\d$
  std::string s = t;
  if(!s.empty() && s.back() == '\n') s.pop_back();
  if(s.size() != 5 || s[2] != ':') return false;
  bool h = (s[0] == '0' || s[0] == '1') ? isdig(s[1]) : (s[0] == '2' && s[1] >= '0' && s[1] <= '3');
  return h && s[3] >= '0' && s[3] <= '5' && isdig(s[4]);
}

// one checked request in the Python's key order (ValueErr on a bad one)
inline ojson manual_request(const std::string &name, const std::string &day, const std::string &action, const Now &now,
                            const std::string &to_day, const std::string &to_time, const json &actual, std::string kind,
                            const std::string &symbol, const std::string &note) {
  if(!manual_action(json(action))) throw ValueErr("unknown action " + action);
  parse_iso_date(day);
  if(action == "moved") {
    parse_iso_date(to_day);
    if(!to_time.empty() && !valid_hhmm(to_time)) throw ValueErr("time " + to_time + ": HH:MM (ET)");
  }
  if(action == "actual" && !actual.is_number()) throw ValueErr("--actual needs a number");
  if(kind.empty()) {
    std::string l = ascii_lower(name);
    bool fed = false;
    for(size_t p = l.find("fed"); p != std::string::npos; p = l.find("fed", p + 1)) if(!word_at(l, p + 3)) fed = true;
    kind = !symbol.empty() ? "earnings" : (l.find("fomc") != std::string::npos || fed || l.find("federal reserve") != std::string::npos)
                                              ? "central_bank" : "macro_release";
  }
  ojson r;
  r["at"] = now.stamp(); r["name"] = name; r["day"] = day; r["kind"] = kind; r["symbol"] = ascii_upper(symbol);
  r["action"] = action; r["to_day"] = to_day; r["to_time"] = to_time; r["actual"] = ojson::parse(actual.dump()); r["note"] = note;
  return r;
}

inline std::vector<json> load_manual(const std::string &out) {
  std::vector<json> got;
  std::ifstream h(manual_path(out), std::ios::binary);
  if(!h) return got;
  std::string line;
  while(std::getline(h, line)) {
    json r;
    try { r = json::parse(line); } catch(...) { continue; }
    if(r.is_object() && manual_action(get(r, "action")) && truthy(get(r, "day"))) got.push_back(r);
  }
  return got;
}

inline void append_manual(const std::string &out, const ojson &req) {
  std::error_code ec;
  std::filesystem::create_directories(out + "/inputs", ec);
  std::ofstream f(manual_path(out), std::ios::binary | std::ios::app);
  f << py_dumps(json::parse(req.dump()), true) << "\n";
  f.flush();
  if(!f) throw std::runtime_error("cannot write " + manual_path(out));
}

// the id of the entry a request names on day: an entry of that day whose name / symbol / event matches (case aside),
// else the id the name gives
inline std::string manual_target(const DayState &state, const json &req, const std::string &day) {
  std::string sym = sget(req, "symbol"), name = sget(req, "name");
  json kind = get(req, "kind");
  std::string want = !sym.empty() ? sym : name;
  std::string canon = ascii_lower(canonical_release(want));
  for(auto &eid : state.order) {
    const json &e = state.m.at(eid);
    if(get(e, "day") != json(day) || get(e, "kind") != kind) continue;
    if(!sym.empty() && get(e, "symbol") == json(sym)) return eid;
    if(sym.empty() && (canon == ascii_lower(py_strv(get_or(e, "name", ""))) || canon == ascii_lower(truthy(get(e, "event")) ? py_strv(e["event"]) : "")))
      return eid;
  }
  return entry_id(json{{"day", day}, {"kind", kind}, {"name", name}, {"symbol", sym}});
}

inline void set_manual(json &e, const std::string &field, const json &value, const std::string &stamp) {
  json first = (truthy(get(e, "sources")) && e["sources"].is_array()) ? e["sources"][0] : json("");
  json src = por(get(e, field + "_source"), first);
  if(field != "status" && !none_or_empty(get(e, field)) && get(e, field) != value)
    add_revision(e, revision(stamp, field, get(e, field), src, value, "manual"));
  else if(field == "status" && get(e, "status") != value)
    add_revision(e, revision(stamp, "status", get(e, "status"), "calendar", value, "manual"));
  e[field] = value;
  if(field == "actual") e["actual_source"] = "manual";
  json m = por(get(e, "manual"), json::object());
  m[field] = value;
  e["manual"] = m;
  if(!list_has(e["sources"], "manual")) e["sources"].push_back("manual");
}

// folds the requests (in order) into states {day: entries}
inline void apply_manual(std::map<std::string, DayState> &states, const std::vector<json> &reqs, const Now &now) {
  for(auto &req : reqs) {
    std::string stamp = truthy(get(req, "at")) ? py_strv(req["at"]) : now.stamp();
    std::string rday = py_strv(req["day"]), action = py_strv(req["action"]);
    DayState &state = states[rday];
    std::string eid = manual_target(state, req, rday);
    json e;
    if(const json *p = state.find(eid)) e = *p;
    else {
      if(action == "clear") continue;
      e = new_entry(json{{"kind", get(req, "kind")}, {"name", get(req, "name")}, {"symbol", get(req, "symbol")}, {"day", rday},
                         {"source", "manual"}, {"importance", importance_of(sget(req, "name"))}}, now);
      e["id"] = eid;
    }
    if(action == "clear") {
      e.erase("manual");
      e.erase("moved_to");
      e["status"] = "scheduled";
    } else if(action == "postponed" || action == "cancelled") set_manual(e, "status", action, stamp);
    else if(action == "actual") {
      auto v = py_num(get(req, "actual"));
      if(!v) throw ValueErr("could not convert to float");
      set_manual(e, "actual", json(*v), stamp);
    } else if(action == "moved") {
      std::string to_day = sget(req, "to_day"), to_time = sget(req, "to_time");
      std::string to = py_strip(to_day + " " + to_time);
      set_manual(e, "status", "postponed", stamp);
      e["moved_to"] = to;
      e["manual"]["moved_to"] = to;
      DayState &nstate = states[to_day];
      json r2 = req;
      r2["day"] = to_day;
      std::string nid = manual_target(nstate, r2, to_day);
      json n;
      const json *have = nstate.find(nid);
      if(have && truthy(*have)) n = *have;
      else {
        n = e;
        n["day"] = to_day; n["id"] = nid; n["revisions"] = e["revisions"]; n["status"] = "scheduled";
        n["manual"] = json::object(); n["actual"] = nullptr; n["surprise"] = nullptr; n["surprise_basis"] = "";
        n["cross_checked"] = "";
      }
      n.erase("moved_to");
      if(!list_has(n["sources"], "manual")) n["sources"].push_back("manual");
      add_revision(n, revision(stamp, "day", req["day"], e["sources"][0], to_day, "manual"));
      json nm = por(get(n, "manual"), json::object());
      nm["day"] = to_day;
      n["manual"] = nm;
      if(!to_time.empty()) {
        if(truthy(get(n, "time_et")) && n["time_et"] != json(to_time))
          add_revision(n, revision(stamp, "time_et", n["time_et"], n["sources"][0], to_time, "manual"));
        n["time_et"] = to_time;
        n["time_firm"] = "confirmed";
        n["manual"]["time_et"] = to_time;
      }
      n["time"] = utc_time(py_strv(n["day"]), py_strv(n["time_et"]));
      n["updated"] = stamp;
      nstate.set(nid, n);
    }
    e["updated"] = stamp;
    states[rday].set(eid, e);
  }
}

using Actuals = std::function<Actual(const json &)>;

// folds every source's raw entries into the store (one file per scheduled day); actuals(e) for a past macro entry.
// Returns {day: lines written} in day order.
inline std::vector<std::pair<std::string, int>> update(const CalendarStore &store, const std::vector<json> &raws, const Now &now,
                                                       bool fred_on, const Actuals &actuals, const std::vector<json> &manual,
                                                       const std::function<void(const std::string &)> &warn) {
  std::map<std::string, std::vector<const json *>> by_day;
  for(auto &r : raws) by_day[py_strv(r.at("day"))].push_back(&r);
  for(auto &q : manual) {
    by_day[py_strv(q.at("day"))];
    if(truthy(get(q, "to_day"))) by_day[py_strv(q["to_day"])];
  }
  std::map<std::string, DayState> states;
  for(auto &kv : by_day) {
    DayState state = store.load(kv.first);
    for(const json *r : kv.second) {
      json e = new_entry(*r, now);
      std::string id = e["id"].get<std::string>();
      if(const json *old = state.find(id)) state.set(id, merge(*old, *r, now));
      else state.set(id, e);
    }
    states[kv.first] = state;
  }
  apply_manual(states, manual, now);              // a manual value always wins: after every source
  std::vector<std::pair<std::string, int>> written;
  std::string stamp = now.stamp();
  for(auto &kv : states) {
    DayState &state = kv.second;
    std::vector<std::string> ids = state.order;
    for(auto &eid : ids) {
      json e = state.m[eid];
      std::string name = py_strv(get(e, "name"));
      bool fed = get(e, "kind") == json("central_bank") && is_fomc_decision(name);
      bool due = false;
      if(actuals && (get(e, "kind") == json("macro_release") || fed) && !truthy(get(e, "indicator")) &&
         !truthy(get(e, "cross_checked")) && truthy(get(e, "time"))) {
        int64_t t = parse_utc(py_strv(e["time"])) * US;
        due = t + FRED_LAG <= now.us && now.us < t + FRED_GIVE_UP &&
              !(truthy(get(e, "fred_asked")) && now.us - parse_utc(py_strv(e["fred_asked"])) * US < FRED_RETRY);
      }
      if(due) {
        Actual a;
        bool err = false;
        try { a = actuals(e); }
        catch(const std::exception &error) {      // HttpError (429, 5xx, no answer), ValueErr (bad JSON), ...
          warn("FRED for " + name + " on " + py_strv(get(e, "day")) + ": " + std::string(error.what()).substr(0, 200) +
               " (asked again on the next run)");
          err = true;
          a = Actual{json(), json(), json(), ""};
        }
        if(!err && a.actual.is_null()) { json f = e; f["fred_asked"] = stamp; state.m[eid] = f; }
        if(!a.actual.is_null()) {
          json m = merge(e, json{{"actual", a.actual}, {"prior", a.prior}, {"typical_move", a.typical}, {"source", "fred"},
                                 {"actual_source", "fred:" + a.series}, {"prior_source", "fred:" + a.series}}, now);
          if(get(m, "actual") == a.actual) m["actual_source"] = "fred:" + a.series;
          m["cross_checked"] = "fred:" + a.series;
          state.m[eid] = m;
        }
      }
      state.m[eid] = finish(state.m[eid], now, fred_on);
    }
    std::vector<json> all;
    for(auto &eid : state.order) all.push_back(state.m[eid]);
    int n = store.write(kv.first, all);
    if(n) written.push_back({kv.first, n});
  }
  return written;
}

}  // namespace osa::newscal

#endif
