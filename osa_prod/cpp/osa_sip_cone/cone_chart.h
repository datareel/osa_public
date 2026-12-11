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
// cone_chart.h: one pick's cone chart on a copy of the run's base
// map (osachart::BaseMap): 5 minute candles, the entry and peak
// windows, the 10-90% and 25-75% bands with the median, the worst
// dip, the pick's buy / targets / stop, and the label.
// ----------------------------------------------------------- //
#ifndef OSA_CONE_CHART_H
#define OSA_CONE_CHART_H

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <string>
#include <vector>

#include "chart_basemap.h"
#include "cone_model.h"

namespace cone {

inline osachart::BaseSpec chart_spec(const std::string &day, int now_min) {
  osachart::BaseSpec s;
  int t0 = std::max(240, ((now_min - 180) / 30) * 30);
  int t1 = std::min(1200, ((now_min + 75 + 14) / 15) * 15);
  if(t1 <= now_min) t1 = std::min(1200, now_min + 15);
  s.t0_min = t0;
  s.t1_min = t1;
  s.day = day;
  s.disclaimer = "Forecast cone: a model estimate from OSA's own picks, not advice. Internal only.";
  using L = osachart::LegendItem;
  s.legend = {
    {"5 min bars", {0.25, 0.25, 0.3, 1}, L::LINE},
    {"10-90% band", {0.20, 0.45, 0.85, 0.18}, L::SWATCH},
    {"25-75% band", {0.20, 0.45, 0.85, 0.40}, L::SWATCH},
    {"Median", {0.10, 0.30, 0.70, 1}, L::DASHED},
    {"Worst dip", {0.55, 0.35, 0.10, 1}, L::DASHED},
    {"Buy start", {0.10, 0.55, 0.25, 1}, L::LINE},
    {"Sell 1-3", {0.10, 0.55, 0.25, 1}, L::DASHED},
    {"Stop", {0.80, 0.15, 0.15, 1}, L::LINE},
    {"Entry window", {0.10, 0.60, 0.30, 0.15}, L::SWATCH},
    {"Peak window", {0.95, 0.60, 0.10, 0.15}, L::SWATCH},
  };
  return s;
}

inline bool parse_window(const std::string &s, int &a, int &b) {
  int h1, m1, h2, m2;
  if(sscanf(s.c_str(), " %d:%d - %d:%d", &h1, &m1, &h2, &m2) == 4 ||
     sscanf(s.c_str(), " %d:%d-%d:%d", &h1, &m1, &h2, &m2) == 4) {
    a = h1 * 60 + m1;
    b = h2 * 60 + m2;
    return b > a;
  }
  return false;
}

inline void chart_text(cairo_t *cr, double x, double y, const std::string &s, double size, bool bold = false,
                       int anchor = 0) {
  cairo_select_font_face(cr, "Sans", CAIRO_FONT_SLANT_NORMAL, bold ? CAIRO_FONT_WEIGHT_BOLD : CAIRO_FONT_WEIGHT_NORMAL);
  cairo_set_font_size(cr, size);
  cairo_text_extents_t e;
  cairo_text_extents(cr, s.c_str(), &e);
  double dx = anchor == 0 ? 0 : anchor == 1 ? -e.x_advance / 2 : -e.x_advance;
  cairo_move_to(cr, x + dx, y);
  cairo_show_text(cr, s.c_str());
}

inline std::string pct(double p) {
  char b[16];
  snprintf(b, sizeof(b), "%.0f%%", p * 100);
  return b;
}

// Draws f's chart on a copy of base and writes it to png_path; false when cairo fails
inline bool draw_cone_chart(const osachart::BaseMap &base, const Forecast &f, const std::string &phase,
                            const std::string &png_path) {
  const osachart::BaseSpec &sp = base.spec();
  osachart::Rect pl = base.plot();
  // the price range: bars in the window, the cone, and levels near them
  double lo = 1e300, hi = -1e300;
  for(auto &b : f.today)
    if(b.end > sp.t0_min && b.start < sp.t1_min) { lo = std::min(lo, b.l); hi = std::max(hi, b.h); }
  for(int i = 0; i < N_H; i++)
    if(!f.hz[i].cut && f.origin_end + f.hz[i].h <= sp.t1_min) { lo = std::min(lo, f.hz[i].q[0]); hi = std::max(hi, f.hz[i].q[4]); }
  if(!(hi > lo)) { lo = f.origin_price * 0.98; hi = f.origin_price * 1.02; }
  double range = hi - lo;
  std::vector<std::pair<std::string, double>> levels;
  auto lvl = [&](const char *name, double v) {
    if(isnum(v) && v > lo - range && v < hi + range) { levels.push_back({name, v}); lo = std::min(lo, v); hi = std::max(hi, v); }
  };
  lvl("Buy", f.buy_start); lvl("Sell 1", f.t1); lvl("Sell 2", f.t2); lvl("Sell 3", f.t3); lvl("Stop", f.stop);
  double dip = isnum(f.worst_dip_pct) ? f.origin_price * (1 - f.worst_dip_pct / 100.0) : nan();
  if(isnum(dip)) lo = std::min(lo, dip);

  cairo_surface_t *s = base.copy();
  if(!s) return false;
  cairo_t *cr = cairo_create(s);
  osachart::PriceAxis ax(base, lo, hi);
  ax.draw(cr);
  cairo_save(cr);
  cairo_rectangle(cr, pl.x, pl.y, pl.w, pl.h);
  cairo_clip(cr);
  // entry and peak windows: bands along the top
  auto band = [&](const char *field, double r, double g, double b, double yoff) {
    auto it = f.row.find(field);
    int a, e;
    if(it == f.row.end() || !parse_window(it->second, a, e)) return;
    double x0 = base.x(std::max(a, sp.t0_min)), x1 = base.x(std::min(e, sp.t1_min));
    if(x1 <= x0) return;
    cairo_set_source_rgba(cr, r, g, b, 0.15);
    cairo_rectangle(cr, x0, pl.y, x1 - x0, pl.h);
    cairo_fill(cr);
    cairo_set_source_rgba(cr, r, g, b, 0.9);
    cairo_rectangle(cr, x0, pl.y + yoff, x1 - x0, 4);
    cairo_fill(cr);
  };
  band("Entry_Window", 0.10, 0.60, 0.30, 0);
  band("Peak_Window", 0.95, 0.60, 0.10, 5);
  // candles
  double cw = std::max(1.0, (base.x(BAR_MIN) - base.x(0)) * 0.7);
  for(auto &b : f.today) {
    if(b.end <= sp.t0_min || b.start >= sp.t1_min) continue;
    double xc = base.x(b.start + BAR_MIN / 2.0);
    bool up = b.c >= b.o;
    cairo_set_source_rgba(cr, up ? 0.15 : 0.75, up ? 0.55 : 0.2, up ? 0.3 : 0.2, 1);
    cairo_set_line_width(cr, 1);
    cairo_move_to(cr, xc, ax.y(b.h));
    cairo_line_to(cr, xc, ax.y(b.l));
    cairo_stroke(cr);
    double y0 = ax.y(std::max(b.o, b.c)), y1 = ax.y(std::min(b.o, b.c));
    cairo_rectangle(cr, xc - cw / 2, y0, cw, std::max(1.0, y1 - y0));
    cairo_fill(cr);
  }
  // the cone: from the origin through each horizon
  bool down = isnum(f.p_up_60) && f.p_up_60 < 0.40;
  double cr_r = down ? 0.80 : 0.20, cr_g = down ? 0.22 : 0.45, cr_b = down ? 0.45 : 0.85;   // leaning down: magenta
  std::vector<double> xs{base.x(f.origin_end)};
  std::vector<std::vector<double>> qs(5, std::vector<double>{f.origin_price});
  for(int i = 0; i < N_H; i++) {
    if(f.hz[i].cut || f.origin_end + f.hz[i].h > sp.t1_min) continue;      // past the chart's window (the class cones' 2 / 4 h)
    xs.push_back(base.x(f.origin_end + f.hz[i].h));
    for(int t = 0; t < 5; t++) qs[t].push_back(f.hz[i].q[t]);
  }
  auto poly = [&](int lo_i, int hi_i, double alpha) {
    if(xs.size() < 2) return;
    cairo_move_to(cr, xs[0], ax.y(qs[hi_i][0]));
    for(size_t k = 1; k < xs.size(); k++) cairo_line_to(cr, xs[k], ax.y(qs[hi_i][k]));
    for(size_t k = xs.size(); k-- > 0;) cairo_line_to(cr, xs[k], ax.y(qs[lo_i][k]));
    cairo_close_path(cr);
    cairo_set_source_rgba(cr, cr_r, cr_g, cr_b, alpha);
    cairo_fill(cr);
  };
  poly(0, 4, 0.18);
  poly(1, 3, 0.30);
  if(xs.size() >= 2) {
    double d[] = {6, 4};
    cairo_set_dash(cr, d, 2, 0);
    cairo_set_line_width(cr, 1.8);
    cairo_set_source_rgba(cr, cr_r * 0.6, cr_g * 0.6, cr_b * 0.8, 1);
    cairo_move_to(cr, xs[0], ax.y(qs[2][0]));
    for(size_t k = 1; k < xs.size(); k++) cairo_line_to(cr, xs[k], ax.y(qs[2][k]));
    cairo_stroke(cr);
    cairo_set_dash(cr, nullptr, 0, 0);
  }
  // origin marker
  cairo_set_source_rgba(cr, 0.2, 0.2, 0.25, 0.8);
  cairo_arc(cr, base.x(f.origin_end), ax.y(f.origin_price), 3.5, 0, 2 * M_PI);
  cairo_fill(cr);
  // worst dip
  if(isnum(dip) && f.window_min > 0) {
    double d[] = {2, 3};
    cairo_set_dash(cr, d, 2, 0);
    cairo_set_line_width(cr, 1.5);
    cairo_set_source_rgba(cr, 0.55, 0.35, 0.10, 1);
    cairo_move_to(cr, base.x(f.origin_end), ax.y(dip));
    cairo_line_to(cr, base.x(f.origin_end + f.window_min), ax.y(dip));
    cairo_stroke(cr);
    cairo_set_dash(cr, nullptr, 0, 0);
  }
  // levels across the plot, labeled at the right edge
  for(auto &lv : levels) {
    bool stop = lv.first == "Stop", buy = lv.first == "Buy";
    cairo_set_line_width(cr, 1.3);
    if(!stop && !buy) { double d[] = {6, 3}; cairo_set_dash(cr, d, 2, 0); }
    if(stop) cairo_set_source_rgba(cr, 0.80, 0.15, 0.15, 1);
    else cairo_set_source_rgba(cr, 0.10, 0.55, 0.25, 1);
    double yy = std::floor(ax.y(lv.second)) + 0.5;
    cairo_move_to(cr, pl.x, yy);
    cairo_line_to(cr, pl.x + pl.w, yy);
    cairo_stroke(cr);
    cairo_set_dash(cr, nullptr, 0, 0);
    chart_text(cr, pl.x + pl.w - 4, yy - 3, lv.first + " " + osachart::price_text(lv.second), 10.5, false, 2);
  }
  cairo_restore(cr);
  // title and the label
  cairo_set_source_rgba(cr, 0.1, 0.1, 0.15, 1);
  std::string title = f.ticker + "  forecast cone  (" + (phase == "regular" ? "day" : phase == "pre" ? "pre-market" : "after-hours") +
                      ", from " + hhmm(f.origin_end) + " at " + osachart::price_text(f.origin_price) + ")";
  chart_text(cr, pl.x, 24, title, 15, true);
  std::string label;
  const HorizonOut *last = nullptr;
  for(int i = 0; i < N_H; i++) if(!f.hz[i].cut) last = &f.hz[i];
  if(last) {
    label = std::to_string(last->h) + "m 80%: " + osachart::price_text(last->q[0]) + "-" + osachart::price_text(last->q[4]) +
            "  50%: " + osachart::price_text(last->q[1]) + "-" + osachart::price_text(last->q[3]) + "  up " + pct(last->p_up);
  } else {
    label = "no horizon fits before the session end";
  }
  if(isnum(f.p_t1_first)) label += "  T1 first " + pct(f.p_t1_first);
  if(isnum(f.p_new_high)) label += "  new high " + pct(f.p_new_high);
  if(isnum(f.worst_dip_pct)) { char b[32]; snprintf(b, sizeof(b), "  dip %.1f%%", f.worst_dip_pct); label += b; }
  if(f.baseline) label += "  (baseline)";
  cairo_set_source_rgba(cr, 0.2, 0.2, 0.3, 1);
  chart_text(cr, pl.x, 44, label, 11.5);
  cairo_destroy(cr);
  cairo_surface_flush(s);
  bool ok = cairo_surface_write_to_png(s, png_path.c_str()) == CAIRO_STATUS_SUCCESS;
  cairo_surface_destroy(s);
  return ok;
}

} // namespace cone

#endif
