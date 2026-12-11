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
// cone_vector.h: forecast/cone/v1 - one forecast cone as a fixed 56-float vector (plan claude_code_docs
// OSA_DB_PORT_VECTORS_OBJREPL_PLAN_20261119.md section 2; the owner 11/19/2026: "get the vectors for realtime trades and
// forecast cone completed"), so the cones like a cone are found with one query on the node's index.
//
// The cone's own numbers as they are (no thresholds); prices are made relative to the cone's start price (%), so
// cones of any price compare. A value the cone had none for is 0 with its missing flag 1:
//    0 sigma_5m (% of the start price)      1 missing
//    2 baseline (1 = the baseline cone, no fitted model)
//    3 p_up_60      4 missing    5 p_t1_first   6 missing    7 p_new_high   8 missing
//    9 worst_dip_pct              10 missing
//   11 window_min / 60            12 last_horizon / 60
//   13..22 the plan's levels buy_start, t1, t2, t3, stop: level / start - 1 (%), each with its missing flag
//   23..50 the horizons 5, 15, 30, 60 minutes, 7 slots each: q10 q25 q50 q75 q90 (band / start - 1, %), p_up,
//          missing (1 when the horizon is cut or absent)
//   51..53 the session: pre, regular, post
//   54 the start time: minutes since midnight ET / 1440
//   55 log10 of the start price
//
// The replicated object (class "cones" of the forecast database, id cone_object_id(cone id)):
//   0 u32 magic "OCN1"  4 u32 version (1)  8 u32 day yyyymmdd  12 u32 dimension  16 the floats  then u16 bytes + the
//   cone's id (<stamp>|<ticker>|<phase>)
// Each node's indexes: "cone_day:cones:B:8:4", "cone_vec:cones:V:16:56". Header only.
// ----------------------------------------------------------- //
#ifndef OSA_SIP_CONE_VECTOR_H
#define OSA_SIP_CONE_VECTOR_H

#include <cmath>
#include <cstdint>
#include <cstring>
#include <string>
#include <vector>

#include "forecast_objects.h"

namespace fcdb {

const unsigned CONE_DIM = 56;
const uint32_t CONE_MAGIC = 0x314e434fu;   // "OCN1"
inline const char *cone_spec_id() { return "forecast/cone/v1"; }

inline uint64_t cone_object_id(const std::string &cone_id) {
  uint64_t h = 1469598103934665603ULL;
  for(unsigned char c : cone_id) { h ^= c; h *= 1099511628211ULL; }
  return (h & 0x7fffffffffffffffULL) | 1;   // never 0
}

inline std::vector<float> cone_vector(const Forecast &f, const std::vector<ForecastHorizon> &hz) {
  std::vector<float> v(CONE_DIM, 0.0f);
  const double p0 = f.origin_price;
  auto put = [&](unsigned at, double x) {   // value, else its missing flag (the next slot)
    if(std::isfinite(x)) v[at] = (float)x; else v[at + 1] = 1.0f;
  };
  auto rel = [&](double x) { return std::isfinite(x) && p0 > 0 ? (x / p0 - 1.0) * 100.0 : NONE; };
  put(0, p0 > 0 && std::isfinite(f.sigma_5m) ? f.sigma_5m * 100.0 : NONE);
  v[2] = f.baseline ? 1.0f : 0.0f;
  put(3, f.p_up_60);
  put(5, f.p_t1_first);
  put(7, f.p_new_high);
  put(9, f.worst_dip_pct);
  v[11] = (float)(f.window_min / 60.0);
  v[12] = (float)(f.last_horizon / 60.0);
  const double lv[5] = {f.buy_start, f.t1, f.t2, f.t3, f.stop};
  for(int i = 0; i < 5; i++) put(13 + 2 * i, rel(lv[i]));
  const int64_t mins[4] = {5, 15, 30, 60};
  for(int k = 0; k < 4; k++) {
    unsigned at = 23 + 7 * k;
    const ForecastHorizon *h = nullptr;
    for(auto &x : hz) if(x.minutes == mins[k]) h = &x;
    if(!h || h->cut || !std::isfinite(h->q50)) { v[at + 6] = 1.0f; continue; }
    const double q[5] = {h->q10, h->q25, h->q50, h->q75, h->q90};
    for(int i = 0; i < 5; i++) { double r = rel(q[i]); v[at + i] = std::isfinite(r) ? (float)r : 0.0f; }
    v[at + 5] = std::isfinite(h->p_up) ? (float)h->p_up : 0.5f;
  }
  int si = session_index(f.session);
  if(si >= 0) v[51 + si] = 1.0f;
  if(f.origin_time.size() >= 16) {                   // "YYYY-MM-DD HH:MM"
    int hh = atoi(f.origin_time.substr(11, 2).c_str()), mm = atoi(f.origin_time.substr(14, 2).c_str());
    v[54] = (float)((hh * 60 + mm) / 1440.0);
  }
  if(p0 > 0) v[55] = (float)std::log10(p0);
  return v;
}

inline std::string encode_cone(uint32_t day, const std::string &cone_id, const std::vector<float> &v) {
  std::string b(16 + 4 * v.size(), '\0');
  uint32_t m = CONE_MAGIC, ver = 1, dim = (uint32_t)v.size();
  memcpy(&b[0], &m, 4); memcpy(&b[4], &ver, 4); memcpy(&b[8], &day, 4); memcpy(&b[12], &dim, 4);
  memcpy(&b[16], v.data(), 4 * v.size());
  uint16_t n = (uint16_t)std::min<size_t>(cone_id.size(), 65535);
  b.append((const char *)&n, 2);
  b.append(cone_id.data(), n);
  return b;
}

inline bool decode_cone(const std::vector<unsigned char> &b, uint32_t &day, std::string &cone_id, std::vector<float> &v) {
  if(b.size() < 18) return false;
  uint32_t m, ver, dim;
  memcpy(&m, &b[0], 4); memcpy(&ver, &b[4], 4); memcpy(&day, &b[8], 4); memcpy(&dim, &b[12], 4);
  if(m != CONE_MAGIC || ver != 1 || b.size() < 16 + 4 * (size_t)dim + 2) return false;
  v.resize(dim);
  memcpy(v.data(), &b[16], 4 * (size_t)dim);
  size_t at = 16 + 4 * (size_t)dim;
  uint16_t n;
  memcpy(&n, &b[at], 2);
  if(b.size() < at + 2 + n) return false;
  cone_id.assign((const char *)&b[at + 2], n);
  return true;
}

}  // namespace fcdb

#endif
