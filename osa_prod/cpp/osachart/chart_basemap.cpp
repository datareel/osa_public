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

// chart_basemap.cpp: see chart_basemap.h
#include "chart_basemap.h"

#include <algorithm>
#include <cmath>
#include <cstdio>

namespace osachart {

static const int OPEN_MIN = 9 * 60 + 30, CLOSE_MIN = 16 * 60;

BaseMap::BaseMap(const BaseSpec &spec) : spec_(spec) {
  if(spec_.t1_min <= spec_.t0_min) spec_.t1_min = spec_.t0_min + 60;
  render();
}

BaseMap::~BaseMap() {
  if(surface_) cairo_surface_destroy(surface_);
}

Rect BaseMap::plot() const {
  return Rect{spec_.margin_left, spec_.margin_top, spec_.width - spec_.margin_left - spec_.margin_right,
              spec_.height - spec_.margin_top - spec_.margin_bottom};
}

double BaseMap::x(double minute) const {
  Rect p = plot();
  return p.x + (minute - spec_.t0_min) / double(spec_.t1_min - spec_.t0_min) * p.w;
}

cairo_surface_t *BaseMap::copy() const {
  if(!surface_) return nullptr;
  cairo_surface_t *s = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, spec_.width, spec_.height);
  cairo_t *cr = cairo_create(s);
  cairo_set_source_surface(cr, surface_, 0, 0);
  cairo_paint(cr);
  cairo_destroy(cr);
  return s;
}

static void set(cairo_t *cr, const Rgba &c) { cairo_set_source_rgba(cr, c.r, c.g, c.b, c.a); }

static void text(cairo_t *cr, double x, double y, const std::string &s, double size, int anchor, bool bold = false) {
  cairo_select_font_face(cr, "Sans", CAIRO_FONT_SLANT_NORMAL, bold ? CAIRO_FONT_WEIGHT_BOLD : CAIRO_FONT_WEIGHT_NORMAL);
  cairo_set_font_size(cr, size);
  cairo_text_extents_t e;
  cairo_text_extents(cr, s.c_str(), &e);
  double dx = anchor == 0 ? 0 : anchor == 1 ? -e.x_advance / 2 : -e.x_advance;
  cairo_move_to(cr, x + dx, y);
  cairo_show_text(cr, s.c_str());
}

void BaseMap::render() {
  surface_ = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, spec_.width, spec_.height);
  if(cairo_surface_status(surface_) != CAIRO_STATUS_SUCCESS) {
    cairo_surface_destroy(surface_);
    surface_ = nullptr;
    return;
  }
  cairo_t *cr = cairo_create(surface_);
  set(cr, spec_.background);
  cairo_paint(cr);
  Rect p = plot();
  // extended hours shading
  set(cr, spec_.extended_shade);
  double a = x(std::max(spec_.t0_min, 0)), b = x(std::min(spec_.t1_min, OPEN_MIN));
  if(b > a) { cairo_rectangle(cr, a, p.y, b - a, p.h); cairo_fill(cr); }
  a = x(std::max(spec_.t0_min, CLOSE_MIN)); b = x(spec_.t1_min);
  if(b > a) { cairo_rectangle(cr, a, p.y, b - a, p.h); cairo_fill(cr); }
  // vertical gridlines and time labels
  int step = std::max(5, spec_.grid_step_min);
  int first = ((spec_.t0_min + step - 1) / step) * step;
  cairo_set_line_width(cr, 1);
  for(int m = first; m <= spec_.t1_min; m += step) {
    double xx = std::floor(x(m)) + 0.5;
    cairo_set_source_rgba(cr, 0.85, 0.85, 0.88, 1);
    cairo_move_to(cr, xx, p.y);
    cairo_line_to(cr, xx, p.y + p.h);
    cairo_stroke(cr);
    char buf[24];
    snprintf(buf, sizeof(buf), "%d:%02d", m / 60, m % 60);
    cairo_set_source_rgba(cr, 0.35, 0.35, 0.4, 1);
    text(cr, xx, p.y + p.h + 16, buf, 11, 1);
  }
  // the open and the close
  for(int m : {OPEN_MIN, CLOSE_MIN}) {
    if(m <= spec_.t0_min || m >= spec_.t1_min) continue;
    double xx = std::floor(x(m)) + 0.5;
    cairo_set_source_rgba(cr, 0.45, 0.45, 0.5, 1);
    cairo_set_line_width(cr, 1.2);
    cairo_move_to(cr, xx, p.y);
    cairo_line_to(cr, xx, p.y + p.h);
    cairo_stroke(cr);
    text(cr, xx + 4, p.y + 12, m == OPEN_MIN ? "open" : "close", 10, 0);
  }
  // frame
  cairo_set_source_rgba(cr, 0.55, 0.55, 0.6, 1);
  cairo_set_line_width(cr, 1);
  cairo_rectangle(cr, p.x + 0.5, p.y + 0.5, p.w - 1, p.h - 1);
  cairo_stroke(cr);
  if(!spec_.day.empty()) {
    cairo_set_source_rgba(cr, 0.35, 0.35, 0.4, 1);
    text(cr, p.x + p.w, p.y + p.h + 32, spec_.day + "  (ET)", 11, 2);
  }
  // legend frame
  if(!spec_.legend.empty()) {
    double lx = p.x + p.w + 16, ly = p.y, lw = spec_.margin_right - 24, lh = 22.0 * spec_.legend.size() + 12;
    cairo_set_source_rgba(cr, 0.7, 0.7, 0.75, 1);
    cairo_rectangle(cr, lx + 0.5, ly + 0.5, lw, lh);
    cairo_stroke(cr);
    for(size_t i = 0; i < spec_.legend.size(); i++) {
      const LegendItem &it = spec_.legend[i];
      double yy = ly + 18 + 22.0 * i;
      set(cr, it.color);
      if(it.style == LegendItem::SWATCH) {
        cairo_rectangle(cr, lx + 8, yy - 9, 18, 12);
        cairo_fill(cr);
      } else {
        cairo_set_line_width(cr, 2);
        if(it.style == LegendItem::DASHED) { double d[] = {5, 3}; cairo_set_dash(cr, d, 2, 0); }
        cairo_move_to(cr, lx + 8, yy - 3);
        cairo_line_to(cr, lx + 26, yy - 3);
        cairo_stroke(cr);
        cairo_set_dash(cr, nullptr, 0, 0);
      }
      cairo_set_source_rgba(cr, 0.2, 0.2, 0.25, 1);
      text(cr, lx + 32, yy, it.label, 11, 0);
    }
  }
  if(!spec_.disclaimer.empty()) {
    cairo_set_source_rgba(cr, 0.4, 0.4, 0.45, 1);
    text(cr, spec_.margin_left, spec_.height - 12, spec_.disclaimer, 10.5, 0);
  }
  cairo_destroy(cr);
  cairo_surface_flush(surface_);
}

static double nice_step(double range, int target) {
  double raw = range / std::max(1, target);
  double mag = std::pow(10.0, std::floor(std::log10(raw)));
  double f = raw / mag;
  double nf = f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10;
  return nf * mag;
}

PriceAxis::PriceAxis(const BaseMap &base, double lo, double hi) : plot_(base.plot()) {
  if(!(hi > lo)) { double m = std::isfinite(lo) ? lo : 1.0; lo = m * 0.99; hi = m * 1.01; }
  double pad = (hi - lo) * 0.04;
  lo_ = lo - pad; hi_ = hi + pad;
  step_ = nice_step(hi_ - lo_, 6);
}

double PriceAxis::y(double price) const {
  return plot_.y + plot_.h - (price - lo_) / (hi_ - lo_) * plot_.h;
}

std::string price_text(double p) {
  char buf[32];
  snprintf(buf, sizeof(buf), p >= 1 ? "%.2f" : "%.4f", p);
  return buf;
}

void PriceAxis::draw(cairo_t *cr) const {
  double first = std::ceil(lo_ / step_) * step_;
  cairo_set_line_width(cr, 1);
  for(double v = first; v <= hi_ + 1e-12; v += step_) {
    double yy = std::floor(y(v)) + 0.5;
    cairo_set_source_rgba(cr, 0.88, 0.88, 0.9, 1);
    cairo_move_to(cr, plot_.x, yy);
    cairo_line_to(cr, plot_.x + plot_.w, yy);
    cairo_stroke(cr);
    cairo_set_source_rgba(cr, 0.35, 0.35, 0.4, 1);
    text(cr, plot_.x - 6, yy + 4, price_text(v), 11, 2);
  }
}

} // namespace osachart
