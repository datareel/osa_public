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
// chart_basemap.h: the shared static layout of an OSA time chart,
// rendered once per run and copied for every symbol (cairo).
//
//   osachart::BaseSpec spec;              // size, margins, the ET time window, legend, disclaimer
//   spec.t0_min = 9 * 60; spec.t1_min = 11 * 60;
//   osachart::BaseMap base(spec);         // session shading, time axis, gridlines, legend frame, disclaimer
//   cairo_surface_t *s = base.copy();     // a new image surface holding the base
//   cairo_t *cr = cairo_create(s);
//   osachart::PriceAxis ax(base, lo, hi); ax.draw(cr);   // the per symbol price scale
//   ... paint bars and overlays with base.x(minute), ax.y(price) ...
//   cairo_surface_write_to_png(s, "out.png");
//
// Used by osa_sip_cone's cone charts first; the SIP day trade
// charts move to it after the 11/10 switch. Nothing in here knows
// about forecasts.
// ----------------------------------------------------------- //
#ifndef OSA_CHART_BASEMAP_H
#define OSA_CHART_BASEMAP_H

#include <string>
#include <vector>

#include <cairo.h>

namespace osachart {

struct Rgba { double r, g, b, a; };

// A legend entry: a filled swatch, a solid line or a dashed line
struct LegendItem {
  enum Style { SWATCH, LINE, DASHED };
  std::string label;
  Rgba color;
  Style style = SWATCH;
};

struct BaseSpec {
  int width = 1100, height = 620;
  double margin_left = 64, margin_right = 170, margin_top = 58, margin_bottom = 58;
  int t0_min = 4 * 60, t1_min = 20 * 60;      // the time window, ET minutes of the day
  int grid_step_min = 30;                     // vertical gridlines and labels
  std::string day;                            // shown under the axis (YYYY-MM-DD)
  std::string disclaimer;                     // bottom line
  std::vector<LegendItem> legend;             // drawn in the right margin
  Rgba background{1, 1, 1, 1};
  Rgba extended_shade{0.93, 0.93, 0.95, 1};   // pre-market and after-hours
};

struct Rect { double x, y, w, h; };

class BaseMap {
public:
  explicit BaseMap(const BaseSpec &spec);
  ~BaseMap();
  BaseMap(const BaseMap &) = delete;
  BaseMap &operator=(const BaseMap &) = delete;

  bool ok() const { return surface_ != nullptr; }
  const BaseSpec &spec() const { return spec_; }
  Rect plot() const;                          // the plot area inside the margins
  double x(double minute) const;              // ET minute of the day -> x
  cairo_surface_t *surface() const { return surface_; }
  // A new ARGB image surface with the base painted on it (the caller destroys it)
  cairo_surface_t *copy() const;

private:
  void render();
  BaseSpec spec_;
  cairo_surface_t *surface_ = nullptr;
};

// The per symbol price scale: gridlines and labels on the left of the plot area
class PriceAxis {
public:
  PriceAxis(const BaseMap &base, double lo, double hi);   // pads 4% and rounds to a nice step
  double y(double price) const;
  double lo() const { return lo_; }
  double hi() const { return hi_; }
  void draw(cairo_t *cr) const;

private:
  Rect plot_;
  double lo_, hi_, step_;
};

std::string price_text(double p);             // 2 decimals at $1+, 4 under $1

} // namespace osachart

#endif
