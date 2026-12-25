// SPDX-License-Identifier: GPL-3.0-or-later
#include "sip_outcomes.h"

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <regex>
#include <set>

namespace fs = std::filesystem;

namespace osa::sipconf {

// ------------------------------------------------------------------------------------------------ small helpers
double round_n(double v, int n) {
  if(!std::isfinite(v)) return v;
  char b[64];
  snprintf(b, sizeof(b), "%.*f", n, v);   // the decimal text (as Python's round on the shortest repr, near enough)
  return std::strtod(b, nullptr);
}

static J jnum(double v, int n = -1) {
  if(!std::isfinite(v)) return J();
  return n < 0 ? J(v) : J(round_n(v, n));
}
static double jd(const J &j, const char *k) {
  if(!j.is_object() || !j.contains(k) || !j[k].is_number()) return NAN;
  return j[k].get<double>();
}
static std::string js(const J &j, const char *k) {
  if(!j.is_object() || !j.contains(k) || !j[k].is_string()) return "";
  return j[k].get<std::string>();
}
static bool jb(const J &j, const char *k) {
  if(!j.is_object() || !j.contains(k)) return false;
  const J &v = j[k];
  if(v.is_boolean()) return v.get<bool>();
  if(v.is_number()) return v.get<double>() != 0;
  if(v.is_string()) return !v.get<std::string>().empty() && v.get<std::string>() != "False" && v.get<std::string>() != "false";
  return false;
}
static int ji(const J &j, const char *k) {
  double v = jd(j, k);
  return std::isfinite(v) ? (int)v : 0;
}
static std::string fmt(double v, int n, bool sign = false) {
  char b[64];
  snprintf(b, sizeof(b), sign ? "%+.*f" : "%.*f", n, v);
  return b;
}
static std::string pct(double v, int n, bool sign = false) { return fmt(100 * v, n, sign) + "%"; }

std::string score_band(double s) {
  if(!std::isfinite(s)) return "";
  if(s < 0) return "";
  if(s < 40) return "0-40";
  if(s < 55) return "40-55";
  if(s < 70) return "55-70";
  if(s < 101) return "70+";
  return "";
}

std::string result_of(bool entered, bool stopped, int targets_hit) {
  if(!entered) return "no_entry";
  if(targets_hit >= 1) return "target";
  if(stopped) return "stop";
  return "flat";
}

double r_multiple(double net_pct, double avg_entry, double stop) {
  if(!std::isfinite(net_pct) || !std::isfinite(avg_entry) || !std::isfinite(stop) || avg_entry <= 0 || stop >= avg_entry) return NAN;
  return net_pct * avg_entry / (avg_entry - stop);
}

// ------------------------------------------------------------------------------------------------ records
J OutcomeRecord::to_json() const {
  return J{{"day", day}, {"session", session}, {"symbol", symbol}, {"rank", rank}, {"setup", setup}, {"score", jnum(score)},
           {"band", band}, {"collapse_risk", collapse_risk}, {"sessions", sessions}, {"warnings", warnings},
           {"earnings", earnings}, {"list_time", list_time}, {"result", result}, {"outcome", outcome}, {"why", why},
           {"entered", entered}, {"stopped", stopped}, {"targets_hit", targets_hit}, {"net_pct", jnum(net_pct)},
           {"net_dollars", jnum(net_dollars)}, {"r_mult", jnum(r_mult, 4)}, {"avg_entry", jnum(avg_entry)}, {"source", source}};
}

bool OutcomeRecord::from_json(const J &j, OutcomeRecord &r) {
  if(!j.is_object() || js(j, "day").empty() || js(j, "symbol").empty()) return false;
  r = OutcomeRecord();
  r.day = js(j, "day");
  r.session = js(j, "session").empty() ? "regular" : js(j, "session");
  r.symbol = js(j, "symbol");
  r.rank = ji(j, "rank");
  r.setup = js(j, "setup").empty() ? "unknown" : js(j, "setup");
  r.score = jd(j, "score");
  r.band = js(j, "band");
  r.collapse_risk = js(j, "collapse_risk");
  r.sessions = js(j, "sessions");
  r.warnings = ji(j, "warnings");
  r.earnings = jb(j, "earnings");
  r.list_time = js(j, "list_time");
  r.result = js(j, "result").empty() ? "no_entry" : js(j, "result");
  r.outcome = js(j, "outcome");
  r.why = js(j, "why");
  r.entered = jb(j, "entered");
  r.stopped = jb(j, "stopped");
  r.targets_hit = ji(j, "targets_hit");
  r.net_pct = jd(j, "net_pct");
  r.net_dollars = std::isfinite(jd(j, "net_dollars")) ? jd(j, "net_dollars") : 0;
  r.r_mult = jd(j, "r_mult");
  r.avg_entry = jd(j, "avg_entry");
  r.source = js(j, "source").empty() ? "osa" : renamed_source(js(j, "source"));
  return true;
}

J DayOutcomes::to_json() const {
  J s = J::object();
  for(const char *p : PHASES) {
    auto it = sessions.find(p);
    if(it == sessions.end()) continue;
    const SessionReplay &x = it->second;
    J recs = J::array();
    for(const OutcomeRecord &r : x.records) recs.push_back(r.to_json());
    s[p] = J{{"phase", x.phase}, {"status", x.status}, {"list_time", x.list_time}, {"picks", x.picks}, {"missing", x.missing},
             {"updated", x.updated}, {"source", x.source}, {"records", recs}};
  }
  return J{{"schema", "sip_outcomes/1"}, {"day", day}, {"sessions", s}};
}

bool DayOutcomes::from_json(const J &j, DayOutcomes &d) {
  if(!j.is_object() || js(j, "schema") != "sip_outcomes/1" || js(j, "day").empty()) return false;
  d = DayOutcomes();
  d.day = js(j, "day");
  if(!j.contains("sessions") || !j["sessions"].is_object()) return true;
  for(auto it = j["sessions"].begin(); it != j["sessions"].end(); ++it) {
    const J &v = it.value();
    SessionReplay s;
    s.phase = it.key();
    s.status = js(v, "status").empty() ? "waiting" : js(v, "status");
    s.list_time = js(v, "list_time");
    s.picks = ji(v, "picks");
    s.updated = js(v, "updated");
    s.source = js(v, "source").empty() ? "osa" : renamed_source(js(v, "source"));
    if(v.contains("missing") && v["missing"].is_array())
      for(const J &m : v["missing"]) if(m.is_string()) s.missing.push_back(m.get<std::string>());
    if(v.contains("records") && v["records"].is_array())
      for(const J &rj : v["records"]) {
        OutcomeRecord r;
        if(OutcomeRecord::from_json(rj, r)) s.records.push_back(r);
      }
    d.sessions[s.phase] = s;
  }
  return true;
}

// ------------------------------------------------------------------------------------------------ the replay
SimResult simulate(const PlanLevels &plan, const std::vector<SimBar> &session, int shares) {
  SimResult out;
  if(session.empty() || !std::isfinite(plan.buy) || !std::isfinite(plan.stop)) return out;
  int leg = plan.one_entry ? shares : shares / 2, quarter = std::max(1, shares / 4);
  struct Leg {
    bool has;
    double level;
    int qty;
  };
  std::vector<Leg> legs = {{true, plan.buy, leg}};
  if(std::isfinite(plan.add) && !plan.one_entry) legs.push_back({true, plan.add, shares - leg});
  long long filled = 0, position = 0;
  double cost = 0, proceeds = 0, stop = plan.stop, avg = 0;
  bool has_avg = false, stopped = false;
  int hits = 0;
  std::vector<double> remaining = plan.targets;
  std::string reason;
  double hi = session[0].h, lo = session[0].l;
  for(const SimBar &b : session) {
    hi = std::max(hi, b.h);
    lo = std::min(lo, b.l);
  }
  out.session_open = round_n(session[0].o, 4);
  out.session_high = round_n(hi, 4);
  out.session_low = round_n(lo, 4);
  out.session_close = round_n(session.back().c, 4);
  for(const SimBar &b : session) {
    for(Leg &L : legs)
      if(L.has && b.l <= L.level) {
        double fill = std::min(L.level, b.o);
        filled += L.qty;
        cost += fill * L.qty;
        position += L.qty;
        L = {false, 0, 0};
      }
    has_avg = filled > 0;
    if(has_avg) avg = cost / (double)filled;
    if(position > 0 && has_avg && b.l <= stop) {   // the stop first: a bar touching both counts as the stop
      proceeds += std::min(stop, b.o) * (double)position;
      position = 0;
      stopped = true;
      reason = "stopped at " + fmt(stop, 2);
      break;
    }
    if(position > 0)
      while(!remaining.empty() && b.h >= remaining[0]) {
        double target = remaining[0];
        remaining.erase(remaining.begin());
        long long sell = std::min((long long)quarter, position);
        proceeds += target * (double)sell;
        position -= sell;
        hits++;
        if(hits >= 2 && has_avg) stop = std::max(stop, avg);   // break-even after Target 2
        if(position <= 0) {
          reason = "hit " + std::to_string(hits) + " of " + std::to_string(plan.targets.size()) + " targets";
          break;
        }
      }
  }
  if(position > 0) {
    double close = session.back().c;
    proceeds += close * (double)position;
    if(reason.empty()) reason = hits ? std::to_string(hits) + " target(s), rest closed at " + fmt(close, 2) : "closed at the bell " + fmt(close, 2);
  }
  double net = proceeds - cost;
  out.entered = filled > 0;
  out.stopped = stopped;
  out.filled = filled;
  out.avg_entry = has_avg && avg != 0 ? round_n(avg, 4) : NAN;
  out.net_dollars = round_n(net, 2);
  out.net_pct = cost != 0 ? round_n(net / cost, 4) : NAN;
  out.targets_hit = hits;
  out.exit_reason = !reason.empty() ? reason : (!filled ? "never dipped to the start price" : "held");
  if(has_avg && avg != 0) {   // the old OSA: the rounded session high / low over the unrounded average entry
    out.max_up = round_n(out.session_high / avg - 1, 4);
    out.max_down = round_n(out.session_low / avg - 1, 4);
  }
  return out;
}

std::pair<std::string, std::string> classify(const SimResult &s) {
  if(!s.entered) return {"No entry", "Price never dipped to the start position, so no trade was taken"};
  int hits = s.targets_hit;
  if(s.stopped) return {"Loss (stopped)", "Stopped out for " + pct(s.net_pct, 1, true) + " after " + std::to_string(hits) + " target(s)"};
  if(!std::isfinite(s.net_pct)) return {"No result", s.exit_reason};
  double net = s.net_pct;
  if(net > WIN) {
    std::string peak = hits >= 4 ? "hit every target" : hits ? "hit " + std::to_string(hits) + " of 4 targets" : "closed in profit";
    return {"Win", peak + ", " + pct(net, 1, true) + " on the shares filled"};
  }
  if(net < -WIN) return {"Loss", "closed down " + pct(net, 1, true) + " (" + std::to_string(hits) + " target(s) hit)"};
  return {"Breakeven", "about flat (" + pct(net, 1, true) + ")"};
}

// ------------------------------------------------------------------------------------------------ the lists
std::vector<CsvRow> read_csv_file(const std::string &path) {
  std::string text;
  std::vector<CsvRow> out;
  if(!read_text(path, text)) return out;
  auto rows = csv_rows(text);
  if(rows.empty()) return out;
  const auto &head = rows[0];
  for(size_t i = 1; i < rows.size(); i++) {
    if(rows[i].size() == 1 && rows[i][0].empty()) continue;
    CsvRow r;
    for(size_t c = 0; c < head.size(); c++) r[head[c]] = c < rows[i].size() ? rows[i][c] : "";
    out.push_back(r);
  }
  return out;
}

std::string str(const CsvRow &r, const std::string &k) {
  auto it = r.find(k);
  return it == r.end() ? "" : it->second;
}
double num(const CsvRow &r, const std::string &k) {
  std::string s = str(r, k);
  if(s.empty()) return NAN;
  char *e = nullptr;
  double v = std::strtod(s.c_str(), &e);
  return e && *e == 0 ? v : NAN;
}

// ET "seconds" of a day and minute (days since 1970 x 86400 + seconds): the archive stamps are ET wall times
static long long et_key(const cal::Date &d, int minute, int second = 0) {
  return (long long)cal::days_from_civil(d) * 86400 + minute * 60 + second;
}
static bool stamp_key(const std::string &ymd, const std::string &hms, long long &k) {
  cal::Date d;
  if(ymd.size() != 8 || hms.size() != 6) return false;
  if(!cal::parse_date(ymd.substr(0, 4) + "-" + ymd.substr(4, 2) + "-" + ymd.substr(6, 2), d)) return false;
  k = et_key(d, std::atoi(hms.substr(0, 2).c_str()) * 60 + std::atoi(hms.substr(2, 2).c_str()), std::atoi(hms.substr(4, 2).c_str()));
  return true;
}
static std::string ymd8(const cal::Date &d) {
  char b[16];
  snprintf(b, sizeof(b), "%04d%02d%02d", d.y, d.m, d.d);
  return b;
}

struct ListFile {
  std::string stamp;   // YYYYMMDDHHMMSS
  long long key = 0;
  std::string path;
};

// the archived lists of a name pattern in [day - days_before, day], oldest first; a copy in archive wins over history
static std::vector<ListFile> archived_lists(const std::string &root, const cal::Date &day, const std::regex &pattern, int days_before) {
  std::string first = ymd8(cal::civil_from_days(cal::days_from_civil(day) - days_before)), last = ymd8(day);
  static const std::regex stamp_re("_(\\d{8})_(\\d{6})\\.csv$");
  std::map<std::string, std::string> found;
  fs::path rep = fs::path(root) / "screeners/sip/reports/archive";
  for(fs::path folder : {rep / "history", rep}) {
    std::error_code ec;
    if(!fs::is_directory(folder, ec)) continue;
    for(auto &e : fs::directory_iterator(folder, ec)) {
      std::string n = e.path().filename().string();
      std::smatch m;
      if(!std::regex_match(n, pattern) || !std::regex_search(n, m, stamp_re)) continue;
      if(m[1].str() < first || m[1].str() > last) continue;
      found[n] = e.path().string();
    }
  }
  std::vector<ListFile> out;
  for(auto &kv : found) {
    std::smatch m;
    std::regex_search(kv.first, m, stamp_re);
    ListFile f;
    f.stamp = m[1].str() + m[2].str();
    if(!stamp_key(m[1].str(), m[2].str(), f.key)) continue;
    f.path = kv.second;
    out.push_back(f);
  }
  std::stable_sort(out.begin(), out.end(), [](const ListFile &a, const ListFile &b) { return a.stamp < b.stamp; });
  return out;
}

static std::vector<CsvRow> rows_for_day(const std::vector<CsvRow> &rows, const std::string &day, bool *has_col = nullptr) {
  std::vector<CsvRow> out;
  bool col = !rows.empty() && rows[0].count("Session_Day");
  if(has_col) *has_col = col;
  for(const CsvRow &r : rows)
    if(!col || str(r, "Session_Day").substr(0, 10) == day) out.push_back(r);
  return out;
}

static std::string hm_of(long long key) {
  long long s = ((key % 86400) + 86400) % 86400;
  char b[8];
  snprintf(b, sizeof(b), "%02d:%02d", (int)(s / 3600), (int)(s / 60 % 60));
  return b;
}

std::pair<int, int> session_window(const cal::Date &day, const std::string &phase) {
  if(phase == "night" || phase == "pre") return {240, 570};
  int close = cal::close_minute(day);
  if(phase == "regular") return {570, close};
  return {close, close + 240};
}
static std::pair<int, int> list_window(const cal::Date &day, const std::string &phase) {
  return phase == "night" ? std::make_pair(-240, 240) : session_window(day, phase);
}

std::string session_state(const cal::Date &day, const std::string &phase, Ts now) {
  auto w = session_window(day, phase);
  int start = phase == "night" ? list_window(day, "night").first : w.first;
  if(now < cal::from_et(day, 0) + (Ts)start * 60) return "waiting";
  if(now < cal::from_et(day, 0) + (Ts)(w.second + 5) * 60) return "live";
  return "ended";
}

SessionList find_session_list(const std::string &root, const cal::Date &day, const std::string &phase) {
  SessionList out;
  std::string di = cal::iso(day);
  auto lw = list_window(day, phase);
  if(phase == "regular") {
    static const std::regex blended("sip_daytrade_top10_\\d{8}_\\d{6}\\.csv");
    auto files = archived_lists(root, day, blended, 4);
    long long cutoff = et_key(day, 570);
    std::vector<CsvRow> best;
    long long best_key = 0;
    bool have = false;
    for(const ListFile &f : files) {
      if(f.key > cutoff) continue;
      bool col = false;
      auto rows = rows_for_day(read_csv_file(f.path), di, &col);
      if(!col || rows.empty()) continue;
      if(!have || f.key > best_key) { best = rows; best_key = f.key; have = true; }
    }
    if(!have) {   // the old OSA's fallback: the newest list (archive, then the current file) that has the day
      std::vector<std::string> paths;
      for(const ListFile &f : files) paths.push_back(f.path);
      paths.push_back(root + "/screeners/sip/reports/sip_daytrade_top10.csv");
      for(auto it = paths.rbegin(); it != paths.rend() && !have; ++it) {
        bool col = false;
        auto rows = rows_for_day(read_csv_file(*it), di, &col);
        if(col && !rows.empty()) { best = rows; have = true; }
      }
    }
    if(have) {
      out.have = true;
      out.rows = best;
      out.since = cal::from_et(day, lw.first);
      out.list_time = "09:30";
    }
    return out;
  }
  std::regex pattern("sip_daytrade_top10_" + phase + "_\\d{8}_\\d{6}\\.csv");
  for(const ListFile &f : archived_lists(root, day, pattern, phase == "night" ? 1 : 4)) {
    if(!(et_key(day, 0) + lw.first * 60LL <= f.key && f.key < et_key(day, 0) + lw.second * 60LL)) continue;
    auto all = read_csv_file(f.path);
    if(all.empty() || !all[0].count("Ticker")) continue;
    auto rows = rows_for_day(all, di);
    if(rows.empty()) continue;
    out.have = true;
    out.rows = rows;
    // the stamp is an ET wall time: back to UTC through the day it falls on
    long long dd = f.key >= 0 ? f.key / 86400 : (f.key - 86399) / 86400;
    out.since = cal::from_et(cal::civil_from_days((long)dd), (int)((f.key - dd * 86400) / 60), (int)((f.key - dd * 86400) % 60));
    out.list_time = hm_of(f.key);
    return out;
  }
  return out;
}

PlanLevels levels_of(const CsvRow &r) {
  PlanLevels p;
  p.buy = num(r, "Buy_Start");
  p.add = num(r, "Add_Price");
  if(!std::isfinite(p.add) || p.add == 0) p.add = num(r, "Buy_Average_Down");
  if(p.add == 0) p.add = NAN;
  p.stop = num(r, "Stop_Exit");
  for(int i = 1; i <= 4; i++) {
    double t = num(r, "Sell_Target_" + std::to_string(i));
    if(std::isfinite(t)) p.targets.push_back(t);
  }
  return p;
}

OutcomeRecord outcome_of(const CsvRow &row, const SimResult &sim, const std::string &day, const std::string &phase,
                         const std::string &list_time, bool live) {
  OutcomeRecord r;
  r.day = day;
  r.session = phase;
  r.symbol = str(row, "Ticker");
  r.rank = std::isfinite(num(row, "DT_Rank")) ? (int)num(row, "DT_Rank") : 0;
  r.setup = str(row, "Entry_Style").empty() ? "unknown" : str(row, "Entry_Style");
  r.score = num(row, "Day_Trade_Score");
  r.band = score_band(r.score);
  r.collapse_risk = str(row, "Collapse_Risk");
  r.sessions = str(row, "Sessions");
  std::string w = str(row, "Warnings");
  r.warnings = w.empty() ? 0 : (int)std::count(w.begin(), w.end(), ';') + 1;
  std::string et = str(row, "Earnings_Timing");
  r.earnings = !et.empty() && et != "nan" && et != "NaN";
  r.list_time = list_time;
  auto oc = classify(sim);
  r.outcome = oc.first;
  r.why = oc.second;
  if(live && sim.entered && !sim.stopped && sim.exit_reason.rfind("hit ", 0) != 0) r.why += " (open, marked at the last price)";
  r.entered = sim.entered;
  r.stopped = sim.stopped;
  r.targets_hit = sim.targets_hit;
  r.net_pct = sim.net_pct;
  r.net_dollars = sim.net_dollars;
  r.avg_entry = sim.avg_entry;
  r.result = result_of(sim.entered, sim.stopped, sim.targets_hit);
  r.r_mult = r_multiple(sim.net_pct, sim.avg_entry, num(row, "Stop_Exit"));
  r.source = "osa";
  return r;
}

static std::string now_text(Ts now) {
  cal::EtTime e = cal::to_et(now);
  return cal::iso(e.date) + " " + cal::hhmm(e.minute);
}

DayOutcomes replay_day(const std::string &root, MarketSource &src, const cal::Date &day, Ts now, const DayOutcomes &have,
                       int shares, int bar_seconds, bool one_entry) {
  DayOutcomes d = have;
  d.day = cal::iso(day);
  std::map<std::string, std::vector<Bar>> cache;
  auto bars_of = [&](const std::string &sym) -> const std::vector<Bar> & {
    auto it = cache.find(sym);
    if(it == cache.end()) it = cache.emplace(sym, src.bars(sym, day)).first;
    return it->second;
  };
  for(const char *ph : PHASES) {
    std::string phase = ph;
    auto it = d.sessions.find(phase);
    if(it != d.sessions.end() && (it->second.status == "final" || it->second.status == "no list")) continue;   // frozen
    SessionReplay s;
    s.phase = phase;
    s.updated = now_text(now);
    std::string state = session_state(day, phase, now);
    if(state == "waiting") { d.sessions[phase] = s; continue; }
    SessionList list = find_session_list(root, day, phase);
    if(!list.have) {
      s.status = state == "ended" ? "no list" : "live";
      d.sessions[phase] = s;
      continue;
    }
    bool live = state == "live";
    s.list_time = list.list_time;
    s.picks = (int)list.rows.size();
    auto w = session_window(day, phase);
    Ts from = std::max(cal::from_et(day, w.first), list.since), to = cal::from_et(day, w.second);
    if(list.since % 60) from = std::max(from, list.since - list.since % 60 + 60);   // the first whole bar after the list
    for(const CsvRow &row : list.rows) {
      std::string sym = str(row, "Ticker");
      std::vector<SimBar> sb;
      for(const Bar &b : bars_of(sym)) {
        if(b.t < from || b.t >= to) continue;
        if(live && b.t + bar_seconds > now) continue;   // closed bars only
        sb.push_back({b.t, dollars(b.o), dollars(b.h), dollars(b.l), dollars(b.c)});
      }
      if(sb.empty()) {
        if(!live) s.missing.push_back(sym);
        continue;
      }
      PlanLevels levels = levels_of(row);
      levels.one_entry = one_entry;
      s.records.push_back(outcome_of(row, simulate(levels, sb, shares), d.day, phase, list.list_time, live));
    }
    s.status = live ? "live" : "final";
    d.sessions[phase] = s;
  }
  return d;
}

// ------------------------------------------------------------------------------------------------ the store
std::string outcomes_root(const std::string &prod_data) { return prod_data + "/var/sip/outcomes"; }

bool write_day(const std::string &dir, const DayOutcomes &d, std::string *why) {
  return atomic_write(dir + "/" + d.day + ".json", d.to_json().dump(1) + "\n", why);
}

bool read_day(const std::string &dir, const std::string &day, DayOutcomes &d) {
  J j;
  if(!read_json(dir + "/" + day + ".json", j)) return false;
  return DayOutcomes::from_json(j, d);
}

std::vector<DayOutcomes> read_days(const std::string &dir) {
  std::vector<DayOutcomes> out;
  std::error_code ec;
  std::set<std::string> names;
  for(auto &e : fs::directory_iterator(dir, ec)) {
    std::string n = e.path().filename().string();
    cal::Date dt;
    if(n.size() == 15 && n.compare(10, 5, ".json") == 0 && cal::parse_date(n.substr(0, 10), dt)) names.insert(n.substr(0, 10));
  }
  for(const std::string &n : names) {
    DayOutcomes d;
    if(read_day(dir, n, d)) out.push_back(d);
  }
  return out;
}

// ------------------------------------------------------------------------------------------------ the seed
J SeedReport::to_json() const {
  return J{{"learning", learning}, {"with_setup", with_setup}, {"with_entry", with_entry}, {"session_trades", session_trades},
           {"days_written", days_written}, {"notes", notes}};
}

// the old OSA's learning.jsonl has NaN tokens (Python's json): read them as null
static bool parse_py_line(const std::string &line, J &out) {
  std::string t;
  t.reserve(line.size());
  bool q = false;
  for(size_t i = 0; i < line.size(); i++) {
    char c = line[i];
    if(c == '"' && (i == 0 || line[i - 1] != '\\')) q = !q;
    if(!q && line.compare(i, 3, "NaN") == 0) { t += "null"; i += 2; continue; }
    if(!q && line.compare(i, 8, "Infinity") == 0) { t += "null"; i += 7; continue; }
    if(!q && line.compare(i, 9, "-Infinity") == 0) { t += "null"; i += 8; continue; }
    t += c;
  }
  out = J::parse(t, nullptr, false);
  return !out.is_discarded();
}

SeedReport seed_from_old_osa(const std::string &osa, const std::string &out_dir) {
  SeedReport rep;
  std::string val = osa + "/screeners/sip/validation";
  std::map<std::string, DayOutcomes> days;
  // regular session: learning.jsonl, the pre-open list (setup, warnings, ...), the validation CSV (average entry)
  std::string text;
  if(!read_text(val + "/learning.jsonl", text)) rep.notes.push_back("no learning.jsonl");
  std::map<std::string, std::map<std::string, CsvRow>> lists, valrows;
  size_t a = 0;
  for(size_t i = 0; i <= text.size(); i++) {
    if(i < text.size() && text[i] != '\n') continue;
    std::string line = text.substr(a, i - a);
    a = i + 1;
    if(line.find_first_not_of(" \t\r") == std::string::npos) continue;
    J j;
    if(!parse_py_line(line, j) || !j.is_object()) continue;
    std::string day = js(j, "session_day"), sym = js(j, "ticker");
    cal::Date dt;
    if(!cal::parse_date(day, dt) || sym.empty()) continue;
    if(!lists.count(day)) {
      SessionList l = find_session_list(osa, dt, "regular");
      for(const CsvRow &r : l.rows) lists[day][str(r, "Ticker")] = r;
      for(const CsvRow &r : read_csv_file(val + "/sip_validation_" + day + ".csv")) valrows[day][str(r, "Ticker")] = r;
    }
    rep.learning++;
    OutcomeRecord r;
    r.day = day;
    r.session = "regular";
    r.symbol = sym;
    r.rank = ji(j, "rank");
    r.score = jd(j, "predicted_score");
    r.band = score_band(r.score);
    const J feat = j.contains("features") && j["features"].is_object() ? j["features"] : J::object();
    r.collapse_risk = js(feat, "Collapse_Risk");
    r.sessions = js(feat, "Sessions");
    r.warnings = ji(feat, "Warning_Count");
    r.earnings = jb(feat, "Earnings_Timing");
    r.list_time = "09:30";
    r.outcome = js(j, "outcome");
    r.why = js(j, "why");
    r.entered = jb(j, "entered");
    r.stopped = jb(j, "stopped");
    r.targets_hit = ji(j, "targets_hit");
    r.net_pct = jd(j, "net_pct");
    r.net_dollars = std::isfinite(jd(j, "net_dollars")) ? jd(j, "net_dollars") : 0;
    r.result = result_of(r.entered, r.stopped, r.targets_hit);
    r.source = "old_osa";
    auto li = lists[day].find(sym);
    double stop = NAN;
    if(li != lists[day].end()) {
      if(!str(li->second, "Entry_Style").empty()) { r.setup = str(li->second, "Entry_Style"); rep.with_setup++; }
      stop = num(li->second, "Stop_Exit");
    }
    auto vi = valrows[day].find(sym);
    if(vi != valrows[day].end()) {
      r.avg_entry = num(vi->second, "Average_Entry");
      if(!std::isfinite(stop)) stop = num(vi->second, "Stop_Exit");
      if(std::isfinite(r.avg_entry)) rep.with_entry++;
    }
    r.r_mult = r_multiple(r.net_pct, r.avg_entry, stop);
    DayOutcomes &d = days[day];
    d.day = day;
    SessionReplay &s = d.sessions["regular"];
    s.phase = "regular";
    s.status = "final";
    s.list_time = "09:30";
    s.source = "old_osa";
    s.records.push_back(r);
  }
  for(auto &kv : days) {
    SessionReplay &s = kv.second.sessions["regular"];
    s.picks = (int)s.records.size();
  }
  // the other sessions (and the regular session's pick count and missing list when learning has the day):
  // sip_session_scores.json, final sessions only
  J sc;
  if(read_json(val + "/sip_session_scores.json", sc) && sc.contains("days") && sc["days"].is_object()) {
    for(auto it = sc["days"].begin(); it != sc["days"].end(); ++it) {
      std::string day = it.key();
      const J &rec = it.value();
      if(!rec.contains("sessions") || !rec["sessions"].is_object()) continue;
      for(auto si = rec["sessions"].begin(); si != rec["sessions"].end(); ++si) {
        const J &sv = si.value();
        std::string phase = si.key(), status = js(sv, "status");
        if(status != "final" && status != "no list") continue;
        DayOutcomes &d = days[day];
        d.day = day;
        bool from_learning = phase == "regular" && d.sessions.count("regular");
        SessionReplay &s = d.sessions[phase];
        s.phase = phase;
        s.status = status;
        s.list_time = js(sv, "list_time");
        s.picks = ji(sv, "picks");
        s.source = "old_osa";
        s.updated = js(sv, "updated");
        s.missing.clear();
        if(sv.contains("missing") && sv["missing"].is_array())
          for(const J &m : sv["missing"]) if(m.is_string()) s.missing.push_back(m.get<std::string>());
        if(from_learning) continue;   // the learning records (with score and setup) stay the regular session's records
        s.records.clear();
        if(!sv.contains("trades") || !sv["trades"].is_array()) continue;
        for(const J &t : sv["trades"]) {
          OutcomeRecord r;
          r.day = day;
          r.session = phase;
          r.symbol = js(t, "Ticker");
          r.rank = ji(t, "Rank");
          r.list_time = s.list_time;
          r.outcome = js(t, "Outcome");
          r.why = js(t, "Why");
          r.entered = jb(t, "Entered");
          r.stopped = jb(t, "Stopped");
          r.targets_hit = ji(t, "Targets_Hit");
          r.net_pct = jd(t, "Net_Pct");
          r.net_dollars = std::isfinite(jd(t, "Net_Dollars")) ? jd(t, "Net_Dollars") : 0;
          r.result = result_of(r.entered, r.stopped, r.targets_hit);
          r.source = "old_osa";
          s.records.push_back(r);
          rep.session_trades++;
        }
      }
    }
  } else rep.notes.push_back("no sip_session_scores.json");
  for(auto &kv : days) {
    std::string why;
    if(write_day(out_dir, kv.second, &why)) rep.days_written++;
    else rep.notes.push_back("cannot write " + kv.first + ": " + why);
  }
  return rep;
}

}  // namespace osa::sipconf
