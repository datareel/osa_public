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
// forecast_objects.h: the forecast object database's classes
// (docs/automation/osa_sip_cone.md, FORMAT in forecast_store.h).
// The object layer is the news database's (cpp/osa_news_db), as the
// learning database's is: every class derives from newsdb::Object, a
// DataReel gxPersistent stored under a gxObjectHeader + NewsLinks
// (parent / next sibling / first and last child, the body's CRC,
// length and capacity) by its own Write / Read / Find / ObjectLength
// (news_store.h). One member list (members) drives the persistent
// body, the nightly text export and its import. The narrative is built
// from the members (forecast_narrative.h). Header only.
//
// Class ids (never reused; news owns 1-29, patterns 30-39, learning
// 40-59): forecast 60-69.
//   60 ForecastDay  61 ForecastSession  62 Forecast
//   63 ForecastHorizon  64 Score   (65-69 reserved)
//
// The tree (one per ET trading day; a day is a record of that day's
// cones, not of tickers: the ticker is only a finding aid):
//   ForecastDay
//   └─ ForecastSession x3     pre, regular, post
//      └─ Forecast            one cone: one pick of one SIP run
//         ├─ ForecastHorizon  5, 15, 30, 60 minutes: the band levels
//         └─ Score            one scored horizon, or the plan odds
//
// A number the cone had no value for (JSON null) is stored as NaN.
// ----------------------------------------------------------- //
#ifndef OSA_FORECAST_OBJECTS_H
#define OSA_FORECAST_OBJECTS_H

#include <cmath>
#include <limits>
#include <memory>
#include <string>
#include <vector>

#include "news_objects.h"

namespace fcdb {

using newsdb::Object;
using newsdb::Ref;
using newsdb::Visitor;

enum ClassId : uint16_t { CLS_DAY = 60, CLS_SESSION = 61, CLS_FORECAST = 62, CLS_HORIZON = 63, CLS_SCORE = 64 };
const int CLS_FIRST = CLS_DAY, CLS_LAST = CLS_SCORE;

const double NONE = std::numeric_limits<double>::quiet_NaN();
inline bool has(double v) { return !std::isnan(v); }

static const char *SESSION_KINDS[3] = {"pre", "regular", "post"};
inline int session_index(const std::string &k) {
  for(int i = 0; i < 3; i++) if(k == SESSION_KINDS[i]) return i;
  return -1;
}

inline const char *class_name(int c) {
  switch(c) {
    case CLS_DAY: return "ForecastDay"; case CLS_SESSION: return "ForecastSession"; case CLS_FORECAST: return "Forecast";
    case CLS_HORIZON: return "ForecastHorizon"; case CLS_SCORE: return "Score";
  }
  return "";
}

inline int class_id(const std::string &n) {
  for(int c = CLS_FIRST; c <= CLS_LAST; c++) if(n == class_name(c)) return c;
  return 0;
}

// What a day or a session has seen so far (rewritten in place after each batch)
struct Tally {
  int64_t forecasts = 0, baseline = 0, horizons = 0;
  int64_t scored = 0, in50 = 0, in80 = 0, base_in80 = 0;      // the scored horizons (baseline cones left out)
  double interval = 0, base_interval = 0;                      // their summed interval scores (model vs baseline)
  int64_t plans = 0, t1_tried = 0, t1_first = 0, new_high = 0;
  void members(Visitor &v) {
    v.i64("forecasts", forecasts); v.i64("baseline", baseline); v.i64("horizons", horizons);
    v.i64("scored", scored); v.i64("in50", in50); v.i64("in80", in80); v.i64("base_in80", base_in80);
    v.f64("interval", interval); v.f64("base_interval", base_interval);
    v.i64("plans", plans); v.i64("t1_tried", t1_tried); v.i64("t1_first", t1_first); v.i64("new_high", new_high);
  }
};

struct ForecastDay : Object {
  std::string date;               // YYYY-MM-DD (ET)
  int64_t first_us = 0, last_us = 0;
  Tally t;
  ForecastDay() : Object(CLS_DAY) {}
  int64_t capacity() const override { return 4096; }
  void members(Visitor &v) override {
    v.str("date", date); v.i64("first_us", first_us); v.i64("last_us", last_us); t.members(v);
  }
};

struct ForecastSession : Object {
  std::string kind;               // pre, regular, post
  Tally t;
  ForecastSession() : Object(CLS_SESSION) {}
  int64_t capacity() const override { return 4096; }
  void members(Visitor &v) override { v.str("kind", kind); t.members(v); }
};

// One cone: the forecast of one pick of one SIP run (osa_sip_cone; the same numbers as spec.evaluate)
struct Forecast : Object {
  std::string id;                 // <stamp>|<ticker>|<phase> (the cone's own id)
  std::string day, stamp, ticker, session, origin_time, model_version;
  double origin_price = 0, sigma_5m = 0;
  int64_t baseline = 0;           // 1 = the baseline cone (no fitted model for the session)
  double p_up_60 = NONE, p_t1_first = NONE, p_new_high = NONE, worst_dip_pct = NONE;
  int64_t window_min = 0, last_horizon = 0;      // last_horizon 0 = none
  double buy_start = NONE, t1 = NONE, t2 = NONE, t3 = NONE, stop = NONE;   // the plan's levels
  Forecast() : Object(CLS_FORECAST) {}
  void members(Visitor &v) override {
    v.str("id", id); v.str("day", day); v.str("stamp", stamp); v.str("ticker", ticker); v.str("session", session);
    v.str("origin_time", origin_time); v.str("model_version", model_version);
    v.f64("origin_price", origin_price); v.f64("sigma_5m", sigma_5m); v.i64("baseline", baseline);
    v.f64("p_up_60", p_up_60); v.f64("p_t1_first", p_t1_first); v.f64("p_new_high", p_new_high);
    v.f64("worst_dip_pct", worst_dip_pct); v.i64("window_min", window_min); v.i64("last_horizon", last_horizon);
    v.f64("buy_start", buy_start); v.f64("t1", t1); v.f64("t2", t2); v.f64("t3", t3); v.f64("stop", stop);
  }
};

// One horizon of a cone: its band levels in prices (q10..q90) and the baseline band's (b10..b90)
struct ForecastHorizon : Object {
  int64_t minutes = 0;
  int64_t cut = 0;                // 1 = past the session's end: no band
  double sigma = NONE, q10 = NONE, q25 = NONE, q50 = NONE, q75 = NONE, q90 = NONE;
  double b10 = NONE, b25 = NONE, b50 = NONE, b75 = NONE, b90 = NONE;
  double p_up = NONE;
  double origin_price = 0;        // the cone's start price (for the narrative)
  Ref forecast;
  ForecastHorizon() : Object(CLS_HORIZON) {}
  void members(Visitor &v) override {
    v.i64("minutes", minutes); v.i64("cut", cut); v.f64("sigma", sigma);
    v.f64("q10", q10); v.f64("q25", q25); v.f64("q50", q50); v.f64("q75", q75); v.f64("q90", q90);
    v.f64("b10", b10); v.f64("b25", b25); v.f64("b50", b50); v.f64("b75", b75); v.f64("b90", b90);
    v.f64("p_up", p_up); v.f64("origin_price", origin_price); v.ref("forecast", forecast);
  }
};

// One score (the Python scorer, score.py): a horizon's outcome against its band, or the plan odds' outcome
struct Score : Object {
  std::string id;                 // <forecast id>|<horizon>
  std::string forecast_id, day, ticker, session, event_time, horizon;   // horizon: 5 / 15 / 30 / 60 / plan
  int64_t baseline = 0;
  // a horizon
  double price = NONE, z = NONE, rank = NONE, pinball = NONE, interval = NONE, base_interval = NONE;
  int64_t in50 = -1, in80 = -1, base_in80 = -1;   // -1 = not a horizon score
  // the plan odds
  int64_t window_min = 0, new_high = -1, t1_first = -1;   // -1 = not known
  double dip_pct = NONE, worst_dip_pct = NONE, p_new_high = NONE, p_t1_first = NONE;
  Ref forecast;
  Score() : Object(CLS_SCORE) {}
  bool plan() const { return horizon == "plan"; }
  void members(Visitor &v) override {
    v.str("id", id); v.str("forecast_id", forecast_id); v.str("day", day); v.str("ticker", ticker);
    v.str("session", session); v.str("event_time", event_time); v.str("horizon", horizon); v.i64("baseline", baseline);
    v.f64("price", price); v.f64("z", z); v.f64("rank", rank); v.f64("pinball", pinball);
    v.f64("interval", interval); v.f64("base_interval", base_interval);
    v.i64("in50", in50); v.i64("in80", in80); v.i64("base_in80", base_in80);
    v.i64("window_min", window_min); v.i64("new_high", new_high); v.i64("t1_first", t1_first);
    v.f64("dip_pct", dip_pct); v.f64("worst_dip_pct", worst_dip_pct); v.f64("p_new_high", p_new_high);
    v.f64("p_t1_first", p_t1_first); v.ref("forecast", forecast);
  }
};

inline std::unique_ptr<Object> make_object(int cls) {
  switch(cls) {
    case CLS_DAY: return std::make_unique<ForecastDay>();
    case CLS_SESSION: return std::make_unique<ForecastSession>();
    case CLS_FORECAST: return std::make_unique<Forecast>();
    case CLS_HORIZON: return std::make_unique<ForecastHorizon>();
    case CLS_SCORE: return std::make_unique<Score>();
  }
  return nullptr;
}

inline std::string ticker_of(Object &o) {
  switch(o.cls) {
    case CLS_FORECAST: return ((Forecast &)o).ticker;
    case CLS_SCORE: return ((Score &)o).ticker;
  }
  return "";
}

} // namespace fcdb

#endif
