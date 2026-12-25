// SPDX-License-Identifier: GPL-3.0-or-later
// scenario.h: hand-built days for the golden tests: an in-memory MarketSource with bars and plan rows written
// in US Eastern minutes, and the repo's core files.
#ifndef OSA_SCENARIO_H
#define OSA_SCENARIO_H

#include <cmath>
#include <iostream>
#include <map>
#include <string>
#include <vector>

#include "runner.h"

namespace scen {

using namespace osa;

inline cal::Date day() {
  cal::Date d;
  cal::parse_date("2026-12-11", d);
  return d;
}
inline Ts at(int hh, int mm) { return cal::from_et(day(), hh * 60 + mm); }

class Source : public MarketSource {
public:
  cal::Date on = day();   // the day the bars and rows are on (scen::day() unless a test sets another)
  Ts t(int hh, int mm) const { return cal::from_et(on, hh * 60 + mm); }
  // a bar at hh:mm (US Eastern)
  void bar(const std::string &s, int hh, int mm, double o, double h, double l, double c) {
    bars_[s].push_back(Bar{t(hh, mm), px(o), px(h), px(l), px(c), 1000});
  }
  // a flat bar every minute from a to b (inclusive)
  void flat(const std::string &s, int from_min, int to_min, double p) {
    for(int m = from_min; m <= to_min; m++) bars_[s].push_back(Bar{cal::from_et(on, m), px(p), px(p), px(p), px(p), 1000});
  }
  void row(int hh, int mm, int ss, const std::string &s, double buy, double stop, double t1, double t2, double add = 0) {
    PlanRow r;
    r.time = t(hh, mm) + ss;
    r.symbol = s;
    r.buy = px(buy);
    r.stop = px(stop);
    r.t1 = px(t1);
    r.t2 = px(t2);
    r.add = px(add);
    r.direction = "Bullish";
    rows_.push_back(r);
  }
  // a short list row: sell short at `entry`, cover stop `stop` over it, cover targets t1 / t2 under it
  void short_row(int hh, int mm, int ss, const std::string &s, double entry, double stop, double t1, double t2 = 0,
                 double score = NAN) {
    PlanRow r;
    r.time = t(hh, mm) + ss;
    r.symbol = s;
    r.side = Dir::Short;
    r.buy = px(entry);
    r.stop = px(stop);
    r.t1 = px(t1);
    r.t2 = px(t2);
    r.score = score;
    r.direction = "Bearish";
    rows_.push_back(r);
  }
  // the last row's Entry_State (the SIP run's "Below stop", "Missed", ...)
  void state(const std::string &s) { rows_.back().entry_state = s; }
  void set_direction(const std::string &s) { rows_.back().direction = s; }
  std::vector<std::string> symbols(const cal::Date &) override {
    std::vector<std::string> v;
    for(auto &kv : bars_) v.push_back(kv.first);
    return v;
  }
  std::vector<Bar> bars(const std::string &s, const cal::Date &) override {
    auto v = bars_[s];
    std::stable_sort(v.begin(), v.end(), [](const Bar &a, const Bar &b) { return a.t < b.t; });
    return v;
  }
  std::vector<PlanRow> plan(const cal::Date &) override { return rows_; }
  std::vector<RecordedDecision> decisions(const cal::Date &) override { return dec_; }
  J daily;   // the day's daily_stats/1 (null: none)
  J daily_info(const cal::Date &) override { return daily; }
  std::vector<RecordedDecision> dec_;

private:
  std::map<std::string, std::vector<Bar>> bars_;
  std::vector<PlanRow> rows_;
};

inline CoreConfig core(const std::string &name) {
  CoreConfig c;
  std::vector<std::string> e;
  if(!load_core_file(std::string(OSA_BUILD_REPO) + "/cores/" + name + "/core.json", c, e))
    for(auto &x : e) std::cout << "core " << name << ": " << x << "\n";
  return c;
}

// the journal's fills as "SIDE qty@price tag"
inline std::vector<std::string> fills(const std::string &folder) {
  std::vector<std::string> v;
  for(const J &r : read_jsonl(folder + "/journal.jsonl"))
    if(r.value("type", "") == "fill")
      v.push_back(r["side"].get<std::string>() + " " + std::to_string(r["qty"].get<long long>()) + "@" +
                  J(dollars(r["price"].get<long long>())).dump() + " " + r.value("tag", ""));
  return v;
}

}  // namespace scen

#endif
