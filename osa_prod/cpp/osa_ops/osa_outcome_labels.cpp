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
// osa_outcome_labels: the outcome labels of the session gainers and losers
// in C++ (the production twin of python/osa_sip/osa_sip/outcome_labels.py).
// Each evening every (date, session, ticker, side) record of the Alpaca SIP
// scan gets what its NEXT session did (pre -> regular, regular -> after
// hours, after hours -> the next trading day's pre-market), on Alpaca SIP
// 1 minute bars: screeners/sip/labels/<day>.jsonl (append only; a record
// already labelled is never rewritten, one whose next session has not
// finished waits for the next run).
//
//   osa_outcome_labels [--day YYYY-MM-DD] [--days N (3)]
// ----------------------------------------------------------- //
#include <filesystem>
#include <iostream>

#include "alpaca_data.h"
#include "py_json.h"
#include "sip_run_csv.h"

std::string sipinputs::py_float_repr(double x) { return siprun::py_repr(x); }

namespace {
using J = otr::J;
namespace fs = std::filesystem;

const char *SESSIONS[] = {"pre", "regular", "post"};
int s_start(const std::string &s) { return s == "pre" ? 240 : s == "regular" ? 570 : 960; }
int s_end(const std::string &s) { return s == "pre" ? 570 : s == "regular" ? 960 : 1200; }
std::string next_of(const std::string &s) { return s == "pre" ? "regular" : s == "regular" ? "post" : "pre"; }

// a civil date as days since 1970 and back
long long dnum(int y, int m, int d) { struct tm t = {}; t.tm_year = y - 1900; t.tm_mon = m - 1; t.tm_mday = d; return (long long)(timegm(&t) / 86400); }
std::string dtext(long long n) { time_t t = (time_t)(n * 86400); struct tm g; gmtime_r(&t, &g); char b[16]; strftime(b, sizeof b, "%Y-%m-%d", &g); return b; }
int wday(long long n) { return (int)((n + 3) % 7); }                    // Monday 0 (1970-01-01 was a Thursday)
long long next_trading_day(long long d) { d++; while(wday(d) >= 5) d++; return d; }
// a naive US Eastern wall time (day, minute) -> epoch seconds
double et_epoch(long long day, int minute) {
  time_t t = (time_t)(day * 86400);
  struct tm g;
  gmtime_r(&t, &g);
  g.tm_hour = minute / 60; g.tm_min = minute % 60; g.tm_sec = 0; g.tm_isdst = -1;
  return (double)mktime(&g);
}
std::string naive_iso(long long day, int minute) {
  char b[32];
  snprintf(b, sizeof b, "%sT%02d:%02d:00", dtext(day).c_str(), minute / 60, minute % 60);
  return b;
}

bool read_json(const std::string &p, J &out) {
  std::ifstream f(p);
  if(!f) return false;
  std::stringstream ss;
  ss << f.rdbuf();
  try { out = J::parse(ss.str()); } catch(...) { return false; }
  return true;
}

// records(): the (side, session) list of the day: its history copy, else the latest snapshot when it is that list
std::vector<J> records(const std::string &data, long long day, const std::string &session, const std::string &side) {
  std::string folder = side, stem = side == "gainers" ? "alpaca_gainers" : "alpaca_losers";
  std::string base = data + "/screeners/sip/" + folder;
  std::vector<std::pair<std::string, bool>> paths = {{base + "/history/" + dtext(day) + "/" + stem + "_" + session + ".json", true},
                                                     {base + "/" + stem + "_" + session + ".json", false}, {base + "/" + stem + ".json", false}};
  for(auto &p : paths) {
    J doc;
    if(!read_json(p.first, doc) || !doc.is_object()) continue;
    if(!p.second) {
      auto txt = [&](const char *a, const char *b) {
        for(const char *k : {a, b}) if(doc.contains(k) && otr::py_truthy(doc[k])) return otr::py_str(doc[k]);
        return std::string();
      };
      std::string when = txt("local", "at").substr(0, 10), phase = txt("phase", "session");
      if(when != dtext(day) || phase != session) continue;
    }
    std::vector<J> out;
    if(doc.contains("rows") && doc["rows"].is_array())
      for(auto &r : doc["rows"]) if(r.is_object() && r.contains("Ticker") && otr::py_truthy(r["Ticker"])) out.push_back(r);
    return out;
  }
  return {};
}

double fnum(const J &v) { return v.is_number() ? v.get<double>() : v.is_string() ? std::strtod(v.get<std::string>().c_str(), nullptr) : 0.0; }
double et_of(const J &b) { return otr::htf::utc_secs(b["t"].get<std::string>()); }    // aware: the minute's epoch

J label(double ref, otr::Opt session_close, const std::vector<J> &bars) {
  J out = J::object();
  if(bars.empty() || !ref) return out;
  double hi = -1e300, lo = 1e300;
  for(auto &b : bars) { hi = std::max(hi, fnum(b["h"])); lo = std::min(lo, fnum(b["l"])); }
  double close = fnum(bars.back()["c"]);
  J first = nullptr, first_min = nullptr;
  double start = et_of(bars.front());
  for(auto &b : bars) {
    bool up = fnum(b["h"]) >= ref * (1 + 3.0 / 100), dn = fnum(b["l"]) <= ref * (1 - 5.0 / 100);
    if(up || dn) {
      first = up && !dn ? J(true) : dn && !up ? J(false) : J(nullptr);
      first_min = otr::py_round((et_of(b) - start) / 60, 1);
      break;
    }
  }
  double base = session_close && *session_close ? *session_close : ref;
  out["next_close"] = otr::py_round(close, 4);
  out["max_up_pct"] = otr::py_round((hi / ref - 1) * 100, 2);
  out["max_down_pct"] = otr::py_round((lo / ref - 1) * 100, 2);
  out["close_to_close_pct"] = base ? J(otr::py_round((close / base - 1) * 100, 2)) : J(nullptr);
  out["up3_before_dn5"] = first;
  out["first_touch_min"] = first_min;
  return out;
}

struct Counts { int labelled = 0, waiting = 0, done_before = 0; };

Counts run_day(const std::string &data, long long day, double now) {
  Counts c;
  std::string out_path = data + "/screeners/sip/labels/" + dtext(day) + ".jsonl";
  std::set<std::string> done;
  {
    std::ifstream f(out_path);
    std::string line;
    while(std::getline(f, line)) {
      try {
        J r = J::parse(line);
        done.insert(otr::py_str(r["session"]) + "|" + otr::py_str(r["side"]) + "|" + otr::py_str(r["ticker"]));
      } catch(...) { break; }                             // Python stops at a bad line (ValueError)
    }
  }
  c.done_before = (int)done.size();
  std::map<std::string, std::vector<J>> todo;
  for(const char *s : SESSIONS)
    for(const char *side : {"gainers", "losers"}) {
      std::vector<J> rows;
      for(auto &r : records(data, day, s, side)) {
        std::string t = otr::pyjson::py_upper(otr::py_str(r["Ticker"]));
        if(!done.count(std::string(s) + "|" + side + "|" + t)) rows.push_back(r);
      }
      if(!rows.empty()) todo[std::string(s) + "|" + side] = rows;
    }
  if(todo.empty()) return c;
  std::vector<J> fresh;
  for(const char *s : SESSIONS) {
    std::set<std::string> syms;
    for(const char *side : {"gainers", "losers"})
      for(auto &r : todo[std::string(s) + "|" + side]) syms.insert(otr::pyjson::py_upper(otr::py_str(r["Ticker"])));
    if(syms.empty()) continue;
    std::string ns = next_of(s);
    long long nday = std::string(s) == "post" ? next_trading_day(day) : day;
    double s0 = et_epoch(day, s_start(s)), s1 = et_epoch(day, s_end(s)), n0 = et_epoch(nday, s_start(ns)), n1 = et_epoch(nday, s_end(ns));
    if(now < n1) {
      for(const char *side : {"gainers", "losers"}) c.waiting += (int)todo[std::string(s) + "|" + side].size();
      continue;
    }
    J bars = J::object();
    std::vector<std::string> list(syms.begin(), syms.end());
    for(size_t i = 0; i < list.size(); i += 200) {
      otr::mtf_feed::BarsQuery q;
      q.symbols.assign(list.begin() + (long)i, list.begin() + (long)std::min(list.size(), i + 200));
      q.start = naive_iso(day, s_start(s)); q.end = naive_iso(nday, s_end(ns)); q.timeout = 30;
      J part = otr::alpaca_data::bars_many(q);
      for(auto it = part.begin(); it != part.end(); ++it) bars[it.key()] = it.value();
    }
    for(const char *side : {"gainers", "losers"})
      for(auto &r : todo[std::string(s) + "|" + side]) {
        std::string t = otr::pyjson::py_upper(otr::py_str(r["Ticker"]));
        std::vector<J> own, nxt;
        if(bars.contains(t))
          for(auto &b : bars[t]) {
            double e = et_of(b);
            if(e >= s0 && e < s1) own.push_back(b);
            if(e >= n0 && e < n1) nxt.push_back(b);
          }
        double ref = r.contains("Price") && otr::py_truthy(r["Price"]) ? fnum(r["Price"]) : 0.0;
        if(!ref && !own.empty()) ref = fnum(own.back()["c"]);
        otr::Opt sc = own.empty() ? otr::Opt() : otr::Opt(fnum(own.back()["c"]));
        J rec = J::object();
        rec["date"] = dtext(day); rec["session"] = s; rec["ticker"] = t; rec["side"] = side; rec["next_day"] = dtext(nday);
        rec["next_session"] = ns; rec["ref_price"] = ref; rec["session_close"] = sc ? J(*sc) : J(nullptr);
        for(auto kk : std::vector<std::pair<const char *, const char *>>{{"change", "Change"}, {"rank", "Rank"}, {"toxicity", "Toxicity"}})
          rec[kk.first] = r.contains(kk.second) ? r[kk.second] : J(nullptr);
        rec["no_bars"] = nxt.empty();
        J lab = label(ref, sc, nxt);
        for(auto it = lab.begin(); it != lab.end(); ++it) rec[it.key()] = it.value();
        fresh.push_back(rec);
      }
  }
  if(!fresh.empty()) {
    std::error_code ec;
    fs::create_directories(fs::path(out_path).parent_path(), ec);
    FILE *h = fopen(out_path.c_str(), "a");
    if(h) { for(auto &r : fresh) fputs((sipinputs::py_dumps(r) + "\n").c_str(), h); fclose(h); }
  }
  c.labelled = (int)fresh.size();
  return c;
}
}  // namespace

int main(int argc, char **argv) {
  setenv("TZ", "America/New_York", 1);
  tzset();
  std::string day_arg;
  int days = 3;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--day" && i + 1 < argc) day_arg = argv[++i];
    else if(a == "--days" && i + 1 < argc) days = std::atoi(argv[++i]);
    else { std::cerr << "usage: osa_outcome_labels [--day YYYY-MM-DD] [--days N]\n"; return 64; }
  }
  const char *d = getenv("OSA_DATA");
  std::string data = d && *d ? d : std::string(getenv("HOME")) + "/osa_data";
  double now = (double)time(nullptr);
  time_t nt = (time_t)now;
  struct tm l;
  localtime_r(&nt, &l);
  long long today = dnum(l.tm_year + 1900, l.tm_mon + 1, l.tm_mday);
  std::vector<long long> list;
  if(!day_arg.empty()) { int y, m, dd; sscanf(day_arg.c_str(), "%d-%d-%d", &y, &m, &dd); list.push_back(dnum(y, m, dd)); }
  else for(int i = 0; i < days; i++) list.push_back(today - i);
  std::sort(list.begin(), list.end());
  for(long long day : list) {
    if(wday(day) >= 5) continue;
    char ts[32];
    strftime(ts, sizeof ts, "%Y-%m-%d %H:%M:%S", &l);
    try {
      Counts c = run_day(data, day, now);
      std::cerr << ts << " INFO    [osa_sip.outcome_labels] outcome labels " << dtext(day) << ": " << c.labelled << " labelled, " << c.waiting
                << " waiting for their next session, " << c.done_before << " before\n";
    } catch(const std::exception &e) {
      std::cerr << ts << " WARNING [osa_sip.outcome_labels] outcome labels " << dtext(day) << ": " << e.what() << "\n";
    }
  }
  return 0;
}
