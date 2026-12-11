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
// forecast_narrative.h: the plain-words narrative of each forecast
// object, built only from its own members (one template per class),
// so the words always match the numbers (design rule 11/05). Times are the
// cone's ET wall clock strings, so the words never depend on the
// process time zone. Header only.
// ----------------------------------------------------------- //
#ifndef OSA_FORECAST_NARRATIVE_H
#define OSA_FORECAST_NARRATIVE_H

#include <cmath>
#include <cstdio>
#include <string>

#include "forecast_objects.h"

namespace fcdb {

inline std::string px(double v) {          // a price; ? when not known
  if(!has(v) || v <= 0) return "?";
  char b[32];
  snprintf(b, sizeof(b), v >= 1 ? "%.2f" : "%.4f", v);
  return b;
}

inline std::string odds(double v) {        // a probability, 2 decimals
  if(!has(v)) return "?";
  char b[16];
  snprintf(b, sizeof(b), "%.2f", v);
  return b;
}

inline std::string pct_of(int64_t n, int64_t of) {
  if(of <= 0) return "-";
  char b[16];
  snprintf(b, sizeof(b), "%.0f%%", 100.0 * (double)n / (double)of);
  return b;
}

inline std::string hhmm_of(const std::string &t) { return t.size() >= 16 ? t.substr(11, 5) : t; }

inline std::string session_words(const std::string &k) {
  if(k == "pre") return "pre-market";
  if(k == "regular") return "regular session";
  if(k == "post") return "after hours";
  return k;
}

inline std::string tally_words(const Tally &t) {
  std::string s = std::to_string(t.forecasts) + (t.forecasts == 1 ? " cone" : " cones");
  if(t.baseline) s += " (" + std::to_string(t.baseline) + " baseline)";
  if(!t.scored && !t.plans) return s + ", nothing scored yet.";
  s += "; " + std::to_string(t.scored) + " horizons scored: " + pct_of(t.in50, t.scored) + " inside the 50% band, " +
       pct_of(t.in80, t.scored) + " inside the 80% band (baseline " + pct_of(t.base_in80, t.scored) + ")";
  if(t.scored && t.base_interval > 0) {
    char b[64];
    snprintf(b, sizeof(b), ", interval score %.0f%% of the baseline's", 100.0 * t.interval / t.base_interval);
    s += b;
  }
  if(t.plans) {
    s += "; " + std::to_string(t.plans) + " plans scored";
    if(t.t1_tried) s += ", Sell 1 before the stop in " + std::to_string(t.t1_first) + " of " + std::to_string(t.t1_tried);
    s += ", a new high in " + std::to_string(t.new_high);
  }
  return s + ".";
}

inline std::string narrate(const ForecastDay &d) { return d.date + ": " + tally_words(d.t); }

inline std::string narrate(const ForecastSession &n) {
  std::string w = session_words(n.kind);
  w[0] = (char)toupper((unsigned char)w[0]);
  return w + ": " + tally_words(n.t);
}

// Needs the cone's 60 minute horizon (or its last one) for the band: given by the writer
inline std::string narrate(const Forecast &f, const ForecastHorizon *band) {
  std::string s = f.ticker + " " + f.session + " " + hhmm_of(f.origin_time) + ": from " + px(f.origin_price);
  if(band && !band->cut)
    s += ", 80% band " + px(band->q10) + "-" + px(band->q90) + " at " + std::to_string(band->minutes) + " min";
  else s += ", no band (the session ends first)";
  if(has(f.p_t1_first)) s += ", P(Sell 1 before stop) " + odds(f.p_t1_first);
  if(has(f.p_new_high)) s += ", P(new high in " + std::to_string(f.window_min) + " min) " + odds(f.p_new_high);
  if(has(f.worst_dip_pct)) {
    char b[32];
    snprintf(b, sizeof(b), "%.1f%%", f.worst_dip_pct);
    s += ", worst dip " + std::string(b);
  }
  s += f.baseline ? ". Baseline cone (no fitted model)." : ". Model " + f.model_version + ".";
  return s;
}

inline std::string narrate(const ForecastHorizon &h, const std::string &ticker) {
  if(h.cut) return ticker + " at " + std::to_string(h.minutes) + " min: past the session's end, no band.";
  return ticker + " at " + std::to_string(h.minutes) + " min: median " + px(h.q50) + ", 50% band " + px(h.q25) + "-" +
         px(h.q75) + ", 80% band " + px(h.q10) + "-" + px(h.q90) + " (baseline " + px(h.b10) + "-" + px(h.b90) +
         "), P(up) " + odds(h.p_up) + ".";
}

inline std::string narrate(const Score &s) {
  std::string at = s.ticker + " " + s.session + " " + hhmm_of(s.event_time) + ": ";
  if(s.plan()) {
    std::string w = at + "the plan's " + std::to_string(s.window_min) + " minute window ended";
    if(has(s.dip_pct)) {
      char b[64];
      snprintf(b, sizeof(b), ", it dipped %.1f%%", s.dip_pct);
      w += b;
      if(has(s.worst_dip_pct)) { snprintf(b, sizeof(b), " (worst dip forecast %.1f%%)", s.worst_dip_pct); w += b; }
    }
    if(s.new_high >= 0) w += std::string(s.new_high ? ", made a new high" : ", no new high") +
                             (has(s.p_new_high) ? " (odds were " + odds(s.p_new_high) + ")" : "");
    if(s.t1_first >= 0) w += std::string(s.t1_first ? ", Sell 1 hit before the stop" : ", Sell 1 not hit before the stop") +
                             (has(s.p_t1_first) ? " (odds were " + odds(s.p_t1_first) + ")" : "");
    return w + ".";
  }
  std::string w = at + "after " + s.horizon + " min the price was " + px(s.price);
  w += s.in50 == 1 ? ", inside the 50% band" : s.in80 == 1 ? ", inside the 80% band but outside the 50% band"
                                                           : ", outside the 80% band";
  w += s.base_in80 == 1 ? " (inside the baseline's 80% band)" : " (outside the baseline's 80% band)";
  if(has(s.interval) && has(s.base_interval)) {
    char b[80];
    snprintf(b, sizeof(b), "; interval score %.3f vs the baseline's %.3f", s.interval, s.base_interval);
    w += b;
  }
  return w + (s.baseline ? ". A baseline cone." : ".");
}

} // namespace fcdb

#endif
