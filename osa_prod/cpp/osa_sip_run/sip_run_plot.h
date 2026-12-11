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
// sip_run_plot.h: a small matplotlib-like figure for the SIP run's
// charts, drawn with cairo + pango (PNG, headless).
//
// It keeps matplotlib's geometry so a chart reads the same and its click
// map lands on the same pixels: figure inches x dpi, axes as figure
// fractions (subplots_adjust), points for line widths, marker sizes and
// fonts (DejaVu Sans), the default tick / label / title / legend sizes
// and pads, autoscale margins (5 %), MaxNLocator and AutoDateLocator
// ticks, Line2D dash scaling and cap styles, and savefig's
// bbox_inches='tight' crop (every artist's extent + 0.1 inch).
// Coordinates are matplotlib display pixels: origin bottom left, y up.
// ----------------------------------------------------------- //
#ifndef OSA_SIP_RUN_PLOT_H
#define OSA_SIP_RUN_PLOT_H

#include <cairo.h>
#include <pango/pangocairo.h>

#include <algorithm>
#include <cmath>
#include <functional>
#include <string>
#include <vector>

namespace siplot {

struct RGBA { double r = 0, g = 0, b = 0, a = 1; };
inline RGBA color(const std::string &hex, double alpha = 1) {
  RGBA c;
  if(hex == "white") { c.r = c.g = c.b = 1; c.a = alpha; return c; }
  if(hex.size() == 7 && hex[0] == '#') {
    c.r = std::stoi(hex.substr(1, 2), nullptr, 16) / 255.0;
    c.g = std::stoi(hex.substr(3, 2), nullptr, 16) / 255.0;
    c.b = std::stoi(hex.substr(5, 2), nullptr, 16) / 255.0;
  } else if(!hex.empty() && (std::isdigit((unsigned char)hex[0]) || hex[0] == '.')) {   // a gray level '0.8'
    c.r = c.g = c.b = std::stod(hex);
  }
  c.a = alpha;
  return c;
}

struct Box {
  double x0 = INFINITY, y0 = INFINITY, x1 = -INFINITY, y1 = -INFINITY;
  bool empty() const { return !(x1 >= x0 && y1 >= y0); }
  void add(double x, double y) { x0 = std::min(x0, x); y0 = std::min(y0, y); x1 = std::max(x1, x); y1 = std::max(y1, y); }
  void add(const Box &b) { if(!b.empty()) { add(b.x0, b.y0); add(b.x1, b.y1); } }
  double w() const { return x1 - x0; }
  double h() const { return y1 - y0; }
};

struct Font { double size = 10; bool bold = false, italic = false; };

// -- text measuring and drawing (pango) --------------------------------------------------------------------------
struct TextLayout { double w = 0, h = 0, line_h = 0, descent = 0; std::vector<std::string> lines; };

class Fig;
inline PangoLayout *pango_for(cairo_t *cr, const Font &f, double dpi, const std::string &text) {
  PangoLayout *l = pango_cairo_create_layout(cr);
  PangoFontDescription *d = pango_font_description_from_string("DejaVu Sans");
  pango_font_description_set_absolute_size(d, f.size * dpi / 72.0 * PANGO_SCALE);
  if(f.bold) pango_font_description_set_weight(d, PANGO_WEIGHT_BOLD);
  if(f.italic) pango_font_description_set_style(d, PANGO_STYLE_OBLIQUE);
  pango_layout_set_font_description(l, d);
  pango_font_description_free(d);
  pango_layout_set_text(l, text.c_str(), -1);
  return l;
}

// matplotlib's text box: lines of the font's height ("lp" ascent + descent) spaced linespacing x the height
inline TextLayout measure(cairo_t *cr, const Font &f, double dpi, const std::string &text, double linespacing) {
  TextLayout t;
  size_t s = 0;
  while(true) { size_t e = text.find('\n', s); t.lines.push_back(text.substr(s, e == std::string::npos ? std::string::npos : e - s)); if(e == std::string::npos) break; s = e + 1; }
  PangoLayout *lp = pango_for(cr, f, dpi, "lp");
  PangoRectangle ink, log;
  pango_layout_get_pixel_extents(lp, &ink, &log);
  int base = pango_layout_get_baseline(lp) / PANGO_SCALE;
  double asc = base - ink.y, desc = ink.y + ink.height - base;              // the "lp" ink box, as matplotlib
  g_object_unref(lp);
  t.line_h = asc + desc;
  t.descent = desc;
  for(auto &ln : t.lines) {
    PangoLayout *l = pango_for(cr, f, dpi, ln.empty() ? " " : ln);
    PangoRectangle i2, l2;
    pango_layout_get_extents(l, &i2, &l2);
    t.w = std::max(t.w, (double)l2.width / PANGO_SCALE);
    g_object_unref(l);
  }
  size_t n = t.lines.size();
  t.h = t.line_h + (double)(n - 1) * t.line_h * linespacing;
  return t;
}

// -- the drawables ------------------------------------------------------------------------------------------------
struct Item {
  double z = 0;
  int order = 0;
  bool clip = false;
  std::function<void(cairo_t *)> draw;
  Box extent;                                // in display pixels (for the tight bbox)
};

struct Axes;

class Fig {
 public:
  double w_in, h_in, dpi;
  std::vector<Item> items;
  std::vector<Axes *> axes;
  cairo_surface_t *measure_surface;
  cairo_t *mcr;
  Fig(double w, double h, double d) : w_in(w), h_in(h), dpi(d) {
    measure_surface = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, 8, 8);
    mcr = cairo_create(measure_surface);
  }
  ~Fig() { cairo_destroy(mcr); cairo_surface_destroy(measure_surface); }
  double W() const { return w_in * dpi; }
  double H() const { return h_in * dpi; }
  double pt(double p) const { return p * dpi / 72.0; }        // points -> pixels
  void add(double z, std::function<void(cairo_t *)> f, Box ext, bool clip = false) {
    Item it; it.z = z; it.order = (int)items.size(); it.draw = std::move(f); it.extent = ext; it.clip = clip;
    items.push_back(std::move(it));
  }
  TextLayout measure(const std::string &t, const Font &f, double ls = 1.2) { return siplot::measure(mcr, f, dpi, t, ls); }

  // A text at (x, y) display pixels with matplotlib's ha / va ('left'|'center'|'right', 'top'|'center'|'bottom'|
  // 'baseline'); rotation 0 or 90. box: a white rounded backing (pad in points). Returns its extent.
  Box text(double x, double y, const std::string &s, const Font &f, RGBA c, const std::string &ha, const std::string &va,
           double z = 3, double ls = 1.2, int rotation = 0, double box_pad_pt = -1, RGBA box_color = RGBA{1, 1, 1, 0.9}) {
    TextLayout t = measure(s, f, ls);
    double w = rotation ? t.h : t.w, h = rotation ? t.w : t.h;
    double x0 = ha == "left" ? x : ha == "right" ? x - w : x - w / 2;
    double y0 = va == "bottom" ? y : va == "top" ? y - h : va == "baseline" ? y - t.descent : y - h / 2;
    Box b; b.add(x0, y0); b.add(x0 + w, y0 + h);
    Box ext = b;
    double pad = box_pad_pt >= 0 ? pt(box_pad_pt) : 0;
    if(box_pad_pt >= 0) { ext.x0 -= pad; ext.y0 -= pad; ext.x1 += pad; ext.y1 += pad; }
    double dp = dpi;
    add(z, [=](cairo_t *cr) {
      double Hh = H();
      if(box_pad_pt >= 0) {               // boxstyle round, pad: a rounded rectangle around the text
        double rx = b.x0 - pad, ry = Hh - (b.y1 + pad), rw = b.w() + 2 * pad, rh = b.h() + 2 * pad, rad = pad;
        cairo_new_sub_path(cr);
        cairo_arc(cr, rx + rw - rad, ry + rad, rad, -M_PI / 2, 0);
        cairo_arc(cr, rx + rw - rad, ry + rh - rad, rad, 0, M_PI / 2);
        cairo_arc(cr, rx + rad, ry + rh - rad, rad, M_PI / 2, M_PI);
        cairo_arc(cr, rx + rad, ry + rad, rad, M_PI, 3 * M_PI / 2);
        cairo_close_path(cr);
        cairo_set_source_rgba(cr, box_color.r, box_color.g, box_color.b, box_color.a);
        cairo_fill(cr);
      }
      cairo_set_source_rgba(cr, c.r, c.g, c.b, c.a);
      for(size_t i = 0; i < t.lines.size(); i++) {
        PangoLayout *l = pango_for(cr, f, dp, t.lines[i]);
        PangoRectangle ink, log;
        pango_layout_get_extents(l, &ink, &log);
        double lw = (double)log.width / PANGO_SCALE;
        double base = (double)pango_layout_get_baseline(l) / PANGO_SCALE;
        // line i's baseline, from the block's top: one line height down, then linespacing steps
        double top = b.y1;                                    // display y of the block top
        double baseline_y = top - (t.line_h - t.descent) - (double)i * t.line_h * ls;
        double lx = ha == "left" ? b.x0 : ha == "right" ? b.x1 - lw : (b.x0 + b.x1) / 2 - lw / 2;
        cairo_save(cr);
        if(rotation == 90) {
          // rotated block: lines run bottom -> top; x = the line's baseline column
          double cx = b.x0 + (t.line_h - t.descent) + (double)i * t.line_h * ls;
          double cy = Hh - ((b.y0 + b.y1) / 2);
          cairo_move_to(cr, cx, cy + lw / 2);
          cairo_rotate(cr, -M_PI / 2);
          cairo_rel_move_to(cr, 0, -base);
        } else {
          cairo_move_to(cr, lx, Hh - baseline_y - base);
        }
        pango_cairo_show_layout(cr, l);
        cairo_restore(cr);
        g_object_unref(l);
      }
    }, ext);
    return ext;
  }

  // a polyline in display pixels; width in points; dashes in points (already scaled); cap: butt|projecting|round
  void line(const std::vector<std::pair<double, double>> &pts, double width_pt, RGBA c, double z = 2,
            std::vector<double> dash = {}, const std::string &cap = "projecting", bool clip = true, const Box *clipbox = nullptr) {
    Box ext;
    for(auto &p : pts) if(std::isfinite(p.first) && std::isfinite(p.second)) ext.add(p.first, p.second);
    double w = pt(width_pt);
    Box cb = clipbox ? *clipbox : Box();
    add(z, [=](cairo_t *cr) {
      double Hh = H();
      cairo_save(cr);
      if(clip && clipbox) { cairo_rectangle(cr, cb.x0, Hh - cb.y1, cb.w(), cb.h()); cairo_clip(cr); }
      cairo_set_line_width(cr, w);
      cairo_set_line_cap(cr, cap == "butt" ? CAIRO_LINE_CAP_BUTT : cap == "round" ? CAIRO_LINE_CAP_ROUND : CAIRO_LINE_CAP_SQUARE);
      cairo_set_line_join(cr, CAIRO_LINE_JOIN_ROUND);
      if(!dash.empty()) {
        std::vector<double> d;
        for(double x : dash) d.push_back(pt(x));
        cairo_set_dash(cr, d.data(), (int)d.size(), 0);
      }
      cairo_set_source_rgba(cr, c.r, c.g, c.b, c.a);
      bool pen = false;
      for(auto &p : pts) {
        if(!std::isfinite(p.first) || !std::isfinite(p.second)) { pen = false; continue; }   // a NaN breaks the line
        if(!pen) cairo_move_to(cr, p.first, Hh - p.second); else cairo_line_to(cr, p.first, Hh - p.second);
        pen = true;
      }
      cairo_stroke(cr);
      cairo_restore(cr);
    }, clip ? Box() : ext, false);
  }

  void rect(const Box &r, RGBA c, double z = 1, const Box *clipbox = nullptr) {
    Box cb = clipbox ? *clipbox : Box();
    bool clip = clipbox != nullptr;
    add(z, [=](cairo_t *cr) {
      double Hh = H();
      cairo_save(cr);
      if(clip) { cairo_rectangle(cr, cb.x0, Hh - cb.y1, cb.w(), cb.h()); cairo_clip(cr); }
      cairo_rectangle(cr, r.x0, Hh - r.y1, r.w(), r.h());
      cairo_set_source_rgba(cr, c.r, c.g, c.b, c.a);
      cairo_fill(cr);
      cairo_restore(cr);
    }, Box());
  }

  // a circle marker: diameter in points (scatter: sqrt(s)), edge width in points
  void dot(double x, double y, double diam_pt, RGBA face, RGBA edge, double edge_pt, double z = 6) {
    double r = pt(diam_pt) / 2, ew = pt(edge_pt);
    Box ext; ext.add(x - r - ew / 2, y - r - ew / 2); ext.add(x + r + ew / 2, y + r + ew / 2);
    add(z, [=](cairo_t *cr) {
      double Hh = H();
      cairo_new_path(cr);
      cairo_arc(cr, x, Hh - y, r, 0, 2 * M_PI);
      cairo_set_source_rgba(cr, face.r, face.g, face.b, face.a);
      cairo_fill_preserve(cr);
      cairo_set_line_width(cr, ew);
      cairo_set_source_rgba(cr, edge.r, edge.g, edge.b, edge.a);
      cairo_stroke(cr);
    }, Box());
  }

  // an arrow '-|>' from (x0, y0) to (x1, y1) (display pixels), head length / width from the text size (points)
  void arrow(double x0, double y0, double x1, double y1, RGBA c, double lw_pt, double mutation_pt, double z = 5) {
    double hl = pt(0.4 * mutation_pt), hw = pt(0.2 * mutation_pt), w = pt(lw_pt);
    add(z, [=](cairo_t *cr) {
      double Hh = H();
      double ax = x0, ay = Hh - y0, bx = x1, by = Hh - y1;
      double dx = bx - ax, dy = by - ay, L = std::hypot(dx, dy);
      if(L <= 0) return;
      double ux = dx / L, uy = dy / L;
      double hx = bx - ux * hl, hy = by - uy * hl;
      cairo_set_source_rgba(cr, c.r, c.g, c.b, c.a);
      cairo_set_line_width(cr, w);
      cairo_set_line_cap(cr, CAIRO_LINE_CAP_BUTT);
      cairo_move_to(cr, ax, ay);
      cairo_line_to(cr, hx, hy);
      cairo_stroke(cr);
      cairo_move_to(cr, bx, by);
      cairo_line_to(cr, hx - uy * hw, hy + ux * hw);
      cairo_line_to(cr, hx + uy * hw, hy - ux * hw);
      cairo_close_path(cr);
      cairo_fill_preserve(cr);
      cairo_stroke(cr);
    }, Box());
  }

  // savefig(bbox_inches='tight', pad_inches=0.1): the PNG of every item's extent; returns the crop box (pixels)
  Box tight() const {
    Box b;
    for(auto &it : items) b.add(it.extent);
    double pad = 0.1 * dpi;
    b.x0 -= pad; b.y0 -= pad; b.x1 += pad; b.y1 += pad;
    return b;
  }
  bool save(const std::string &path, Box *crop_out = nullptr) {
    Box crop = tight();
    // matplotlib rounds the saved size: the figure is resized to the box in inches at this dpi
    int pw = (int)std::lround(crop.w()), ph = (int)std::lround(crop.h());
    cairo_surface_t *s = cairo_image_surface_create(CAIRO_FORMAT_RGB24, pw, ph);
    cairo_t *cr = cairo_create(s);
    cairo_set_source_rgb(cr, 1, 1, 1);
    cairo_paint(cr);
    cairo_translate(cr, -crop.x0, -(H() - crop.y1));
    std::vector<const Item *> order;
    for(auto &it : items) order.push_back(&it);
    std::stable_sort(order.begin(), order.end(), [](const Item *a, const Item *b) { return a->z < b->z; });
    for(auto *it : order) it->draw(cr);
    cairo_destroy(cr);
    std::string tmp = path + ".tmp";
    bool ok = cairo_surface_write_to_png(s, tmp.c_str()) == CAIRO_STATUS_SUCCESS;
    cairo_surface_destroy(s);
    if(ok) ok = std::rename(tmp.c_str(), path.c_str()) == 0;
    if(crop_out) *crop_out = crop;
    return ok;
  }
};

// -- axes ---------------------------------------------------------------------------------------------------------
struct Axes {
  Fig &fig;
  double l, b, r, t;                        // figure fractions
  double xmin = 0, xmax = 1, ymin = 0, ymax = 1;
  Axes(Fig &f, double left, double bottom, double right, double top) : fig(f), l(left), b(bottom), r(right), t(top) {}
  Box box() const { Box bx; bx.add(l * fig.W(), b * fig.H()); bx.add(r * fig.W(), t * fig.H()); return bx; }
  double X(double x) const { return (l + (r - l) * (x - xmin) / (xmax - xmin)) * fig.W(); }
  double Y(double y) const { return (b + (t - b) * (y - ymin) / (ymax - ymin)) * fig.H(); }
  double ax_x(double f) const { return (l + (r - l) * f) * fig.W(); }        // axes fraction -> pixels
  double ax_y(double f) const { return (b + (t - b) * f) * fig.H(); }
};

// matplotlib's dash patterns (lines.scale_dashes: x the line width)
inline std::vector<double> dashes(const std::string &ls, double lw) {
  if(ls == "--") return {3.7 * lw, 1.6 * lw};
  if(ls == ":") return {1 * lw, 1.65 * lw};
  if(ls == "-.") return {6.4 * lw, 1.6 * lw, 1 * lw, 1.6 * lw};
  return {};
}

// -- ticks ---------------------------------------------------------------------------------------------------------
// MaxNLocator(nbins='auto', steps=[1, 2, 2.5, 5, 10], min_n_ticks=2), matplotlib's _raw_ticks
inline std::vector<double> max_n_ticks(double vmin, double vmax, int nbins) {
  double dv = std::fabs(vmax - vmin), meanv = (vmax + vmin) / 2, offset = 0;
  if(dv == 0) return {vmin};
  if(std::fabs(meanv) / dv >= 100) offset = std::copysign(std::pow(10, std::floor(std::log10(std::fabs(meanv)))), meanv);
  double scale = std::pow(10, std::floor(std::log10(dv / nbins)));
  double _vmin = vmin - offset, _vmax = vmax - offset;
  const double st[] = {0.1, 0.2, 0.25, 0.5, 1, 2, 2.5, 5, 10, 20};
  double raw = (_vmax - _vmin) / nbins;
  int istep = 9;
  for(int i = 0; i < 10; i++) if(st[i] * scale >= raw) { istep = i; break; }
  auto closeto = [&](double ms, double edge, double step) {
    double tol = 1e-10;
    if(offset > 0) { double digits = std::log10(offset / step); tol = std::min(0.4999, std::max(1e-10, std::pow(10, digits - 12))); }
    return std::fabs(ms - edge) < tol;
  };
  std::vector<double> ticks;
  for(int i = istep; i >= 0; i--) {
    double step = st[i] * scale;
    double best = std::floor(_vmin / step) * step;
    auto le = [&](double x) { double d = std::floor(x / step), m = x - d * step; return closeto(m / step, 1, step) ? d + 1 : d; };
    auto ge = [&](double x) { double d = std::floor(x / step), m = x - d * step; return closeto(m / step, 0, step) ? d : d + 1; };
    double lo = le(_vmin - best), hi = ge(_vmax - best);
    ticks.clear();
    for(double k = lo; k <= hi; k++) ticks.push_back(k * step + best);
    int n = 0;
    for(double tk : ticks) if(tk <= _vmax && tk >= _vmin) n++;
    if(n >= 2) break;
  }
  for(auto &tk : ticks) tk += offset;
  return ticks;
}

// ScalarFormatter's text of a tick (the fewest decimals that keep every tick exact)
inline std::vector<std::string> scalar_labels(const std::vector<double> &ticks) {
  int dec = 0;
  for(; dec < 10; dec++) {
    bool ok = true;
    double sc = std::pow(10, dec);
    for(double t : ticks) if(std::fabs(std::round(t * sc) / sc - t) > 1e-9 * std::max(1.0, std::fabs(t))) ok = false;
    if(ok) break;
  }
  std::vector<std::string> out;
  for(double t : ticks) {
    char b[64];
    snprintf(b, sizeof(b), "%.*f", dec, std::fabs(t) < 0.5 * std::pow(10, -dec) ? 0.0 : t);
    std::string s = b;
    if(s[0] == '-') s = "−" + s.substr(1);            // matplotlib's minus sign
    out.push_back(s);
  }
  return out;
}

// AutoDateLocator on minutes of one day (interval_multiples): hourly or minutely ticks
inline std::vector<double> date_ticks_minutes(double vmin, double vmax) {
  double span_h = (vmax - vmin) / 60;
  int hours = (int)std::floor(span_h), minutes = (int)std::floor(vmax - vmin);
  std::vector<double> out;
  if(hours >= 3) {
    int iv = 12;
    for(int c : {1, 2, 3, 4, 6, 12}) if(hours <= c * 11) { iv = c; break; }   // HOURLY maxticks 12
    for(double m = std::ceil(vmin / (60.0 * iv)) * 60 * iv; m <= vmax; m += 60 * iv) out.push_back(m);
  } else {
    int iv = 30;
    for(int c : {1, 5, 10, 15, 30}) if(minutes <= c * 10) { iv = c; break; }
    for(double m = std::ceil(vmin / iv) * iv; m <= vmax; m += iv) out.push_back(m);
  }
  return out;
}

}  // namespace siplot

#endif
