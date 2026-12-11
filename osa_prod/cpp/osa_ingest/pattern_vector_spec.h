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
// pattern_vector_spec.h: the pattern database's setup vector, frozen spec patterns/setup/v1 (plan claude_code_docs
// OSA_DB_PORT_VECTORS_OBJREPL_PLAN_20261119.md section 2), made from a detection line (kind 21) alone, so every
// node makes the same floats. 43 float32, squared L2, no thresholds: the measured values as they are, a value that
// is not there is 0 with its missing flag 1. A new feature is v2, never a change of v1.
//
//   0-19   per feature, value then missing flag: atr_pct, time of day (bar_min / 1440), day_chg, from_hod,
//          from_lod, gap, rsi_14 / 100, rvol, trend, vwap_dist
//   20-24  phase: pre, regular, post, daily, other
//   25-29  timeframe: 1m, 5m, 15m, 1h, 1d
//   30-33  family: candle, setup, chart, finviz (another family: all 0)
//   34-36  direction: -1, 0, +1
//   37-42  price band: < 1, 1-5, 5-20, 20-100, >= 100, missing
// The pattern name is a B-tree key (by_tag), never part of the vector.
// Header only.
// ----------------------------------------------------------- //
#ifndef OSA_PATTERN_VECTOR_SPEC_H
#define OSA_PATTERN_VECTOR_SPEC_H

#include <cmath>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"

namespace patvec {

const unsigned SETUP_DIM = 43;
inline const char *spec_id() { return "patterns/setup/v1"; }

inline std::vector<float> setup_vector(const nlohmann::json &j) {
  std::vector<float> v(SETUP_DIM, 0.0f);
  const nlohmann::json *f = nullptr;
  auto it = j.find("features");
  if(it != j.end() && it->is_object()) f = &*it;
  auto num = [](const nlohmann::json *o, const char *k, double &out) {
    if(!o) return false;
    auto x = o->find(k);
    if(x == o->end() || !x->is_number()) return false;
    out = x->get<double>();
    return std::isfinite(out);
  };
  const char *feats[10] = {"atr_pct", "bar_min", "day_chg", "from_hod", "from_lod", "gap", "rsi_14", "rvol", "trend",
                           "vwap_dist"};
  for(int i = 0; i < 10; i++) {
    double x = 0;
    if(num(f, feats[i], x)) {
      if(i == 1) x /= 1440.0;
      if(i == 6) x /= 100.0;
      v[2 * i] = (float)x;
    } else v[2 * i + 1] = 1.0f;
  }
  auto str = [&](const nlohmann::json *o, const char *k) {
    if(!o) return std::string();
    auto x = o->find(k);
    return x != o->end() && x->is_string() ? x->get<std::string>() : std::string();
  };
  std::string phase = str(f, "phase");
  if(phase.empty()) phase = str(&j, "session");
  const char *phases[4] = {"pre", "regular", "post", "daily"};
  int pi = 4;
  for(int i = 0; i < 4; i++) if(phase == phases[i]) pi = i;
  v[20 + pi] = 1.0f;
  const char *tfs[5] = {"1m", "5m", "15m", "1h", "1d"};
  std::string tf = str(&j, "tf");
  for(int i = 0; i < 5; i++) if(tf == tfs[i]) v[25 + i] = 1.0f;
  const char *fams[4] = {"candle", "setup", "chart", "finviz"};
  std::string fam = str(&j, "family");
  for(int i = 0; i < 4; i++) if(fam == fams[i]) v[30 + i] = 1.0f;
  double d = 0;
  if(num(&j, "direction", d)) v[34 + (d < 0 ? 0 : d > 0 ? 2 : 1)] = 1.0f;
  double p = 0;
  if(num(&j, "price", p) && p > 0) v[37 + (p < 1 ? 0 : p < 5 ? 1 : p < 20 ? 2 : p < 100 ? 3 : 4)] = 1.0f;
  else v[42] = 1.0f;
  return v;
}

}  // namespace patvec

#endif
