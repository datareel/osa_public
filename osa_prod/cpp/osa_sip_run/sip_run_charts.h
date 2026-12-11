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
// sip_run_charts.h: the day trade charts (charts.py) on sip_run_plot.h:
//   daytrade_chart()    one pick's intraday price, VWAP, EMAs, levels, windows, session high, now;
//   summary_timeline()  the day list across 4a-8p, one row per pick;
//   session_timeline()  one session's list on its own hours, + its click map (the C++ windows' clicks).
// Same layout constants, texts and colours as the Python charts.
// ----------------------------------------------------------- //
#ifndef OSA_SIP_RUN_CHARTS_H
#define OSA_SIP_RUN_CHARTS_H

#include "sip_run_html.h"
#include "sip_run_intraday.h"
#include "sip_run_outputs.h"
#include "sip_run_plot.h"

namespace siprun {

using namespace siplot;

static const char *C_INK = "#0b0b0b", *C_MUTED = "#52514e", *C_GRID = "#e5e4df", *C_CLOSE = "#1f5fd6",
                  *C_VWAP = "#F5A623", *C_EMA9 = "#9B9B9B", *C_EMA20 = "#BD10E0", *C_BUY = "#0ca30c", *C_STOP = "#000000",
                  *C_TARGET = "#eb6834", *C_CHASE = "#d03b3b", *C_ENTRY = "#2a78d6", *C_PEAK = "#eb6834",
                  *C_BOUNCE = "#6250d6", *C_UP = "#0ca30c", *C_DOWN = "#d03b3b";
static const char *CHART_DISCLAIMER = "Rules based estimate - not financial advice";
static const char *WINDOW_NOTE = "Bar length = how consistent the timing is: each bar spans the middle half of the times that low or "
  "high came on recent days.\nShort = it comes at about the same time most days; long = the time varies, so lean on the price "
  "levels more than the clock.";
inline std::string trend_color(const std::string &t) {
  return t == "Bullish" ? "#0ca30c" : t == "Bearish" ? "#d03b3b" : t == "Warmup" ? "#cfcec9" : "#a3a29c";
}
static const int CH_START = 4 * 60, CH_END = 20 * 60, LABEL_MIN_SEP = 58, EXT_GAP = 6, NOW_CLEAR = 34;
static const double LANE_PT = 3.4, LANE_STEP_PT = 3.8, ROW_PT = 12, AXES_IN = 9.6 * (0.97 - 0.1), BOTTOM_IN = 1.3;
static const double LABEL_PAD = 0.12;           // LABEL_BOX: round, pad 0.12 x the font size, white, alpha 0.9

// -- shared pieces ------------------------------------------------------------------------------------------------
struct LegendEntry { std::string color, label; bool dot = false; double lw = 6; std::string ls = "-"; double dot_pt = 7; };

// matplotlib's legend box: columns (rows_per_col as _get_legend_box), handles + labels; returns its outer box
inline Box legend(Fig &F, const std::vector<LegendEntry> &es, int ncol, double fs, double handlelength, double textpad,
                  double colspacing, const std::string &loc, double ax_px, double ay_px, bool frame, double framealpha = 0.85) {
  double em = F.pt(fs);
  Font font{fs};
  int n = (int)es.size(), nrows = n / ncol, large = n % ncol;
  std::vector<int> per;
  for(int c = 0; c < ncol; c++) per.push_back(c < large ? nrows + 1 : nrows);
  std::vector<double> colw;
  double rowh = 0;
  std::vector<TextLayout> tl;
  for(auto &e : es) { tl.push_back(F.measure(e.label, font)); rowh = std::max(rowh, std::max(tl.back().h, 0.7 * em)); }
  int k = 0;
  for(int c = 0; c < ncol; c++) {
    double w = 0;
    for(int r = 0; r < per[c]; r++, k++) w = std::max(w, handlelength * em + textpad * em + tl[(size_t)k].w);
    colw.push_back(w);
  }
  int maxrows = per.empty() ? 0 : *std::max_element(per.begin(), per.end());
  double innerw = 0;
  for(size_t c = 0; c < colw.size(); c++) innerw += colw[c] + (c ? colspacing * em : 0);
  double innerh = maxrows * rowh + std::max(0, maxrows - 1) * 0.5 * em;
  double pad = 0.4 * em, W = innerw + 2 * pad, Hh = innerh + 2 * pad, gap = 0.5 * em;   // borderpad, borderaxespad
  double x0, y1;
  if(loc == "upper left") { x0 = ax_px + gap; y1 = ay_px - gap; }
  else { x0 = ax_px - W / 2; y1 = ay_px - gap; }                     // 'upper center' under a point
  Box b; b.add(x0, y1 - Hh); b.add(x0 + W, y1);
  if(frame) {
    double r = 0.2 * em;
    RGBA face = color("white", framealpha), edge = color("0.8", framealpha);
    F.add(5, [=, &F](cairo_t *cr) {
      double H = F.H(), rx = b.x0, ry = H - b.y1, rw = b.w(), rh = b.h();
      cairo_new_sub_path(cr);
      cairo_arc(cr, rx + rw - r, ry + r, r, -M_PI / 2, 0); cairo_arc(cr, rx + rw - r, ry + rh - r, r, 0, M_PI / 2);
      cairo_arc(cr, rx + r, ry + rh - r, r, M_PI / 2, M_PI); cairo_arc(cr, rx + r, ry + r, r, M_PI, 3 * M_PI / 2);
      cairo_close_path(cr);
      cairo_set_source_rgba(cr, face.r, face.g, face.b, face.a); cairo_fill_preserve(cr);
      cairo_set_line_width(cr, F.pt(1.0)); cairo_set_source_rgba(cr, edge.r, edge.g, edge.b, edge.a); cairo_stroke(cr);
    }, b);
  } else F.add(5, [](cairo_t *) {}, b);
  k = 0;
  double cx = x0 + pad;
  for(int c = 0; c < ncol; c++) {
    double cy = y1 - pad;
    for(int r = 0; r < per[c]; r++, k++) {
      const LegendEntry &e = es[(size_t)k];
      double mid = cy - rowh / 2, hx0 = cx, hx1 = cx + handlelength * em;
      if(e.dot) F.dot((hx0 + hx1) / 2, mid, e.dot_pt, color(e.color), color("white"), 1.0, 5.1);
      else F.line({{hx0, mid}, {hx1, mid}}, e.lw, color(e.color), 5.1, dashes(e.ls, e.lw), "projecting", false);
      F.text(hx1 + textpad * em, mid, e.label, font, color(C_INK), "left", "center", 5.1);
      cy -= rowh + 0.5 * em;
    }
    cx += colw[(size_t)c] + colspacing * em;
  }
  return b;
}

// an annotate() label with LABEL_BOX at (tx, ty) display pixels (ha center, va top) and its '-|>' arrow to (px, py)
inline void label_arrow(Fig &F, double tx, double ty, double px, double py, const std::string &text, RGBA c) {
  Font f{6.5};
  Box tb = F.text(tx, ty, text, f, c, "center", "top", 5, 1.1, 0, LABEL_PAD * 6.5);
  double cx = (tb.x0 + tb.x1) / 2, cy = (tb.y0 + tb.y1) / 2;
  // from the box centre toward the point, starting where the line leaves the (padded) box
  double dx = px - cx, dy = py - cy, s = 1;
  if(dx != 0) s = std::min(s, (tb.w() / 2) / std::fabs(dx));
  if(dy != 0) s = std::min(s, (tb.h() / 2) / std::fabs(dy));
  F.arrow(cx + dx * s, cy + dy * s, px, py, c, 0.8, 6.5, 5);
}

// _text_width: a one-line label's width in x data units on a timeline whose x axis spans xspan
inline double text_width(Fig &F, const std::string &t, double xspan, double fs = 6.5, bool bold = false, bool italic = false) {
  Fig m(1, 1, 72);
  TextLayout l = m.measure(t, Font{fs, bold, italic});
  return l.w * xspan / (AXES_IN * 72);
}

inline std::tuple<double, double, double> timeline_frame(int n) {
  double base = 1.9 + 0.66 * n, top_in = 0.14 * base, plot_in = base * (0.74 - 0.9 / (n + 2));
  double height = top_in + plot_in + BOTTOM_IN;
  return {height, BOTTOM_IN / height, 1 - top_in / height};
}

inline void legend_and_notes(Fig &F, Axes &ax, const std::vector<LegendEntry> &h, int ncol, const std::string &note) {
  Box lg = legend(F, h, ncol, 7, 1.5, 0.9, 2.6, "upper center", ax.ax_x(0.5), ax.ax_y(0) - F.pt(18), false);
  Box nb = F.text((lg.x0 + lg.x1) / 2, lg.y0 - F.pt(2), note, Font{7}, color(C_MUTED), "center", "top", 3, 1.3);
  F.text(ax.ax_x(1.0), nb.y0 - F.pt(6), CHART_DISCLAIMER, Font{7}, color(C_MUTED), "right", "top");
}

inline opt num_at(const json &v, size_t i) {
  if(!v.is_array() || v.size() <= i) return std::nullopt;
  return f(v[i]);
}
inline bool session_window(const json &w, double lo, double hi, double &a, double &b) {
  if(!truthy(w)) return false;
  opt x = num_at(w, 0), y = num_at(w, 1);
  if(!x || !y) return false;
  a = std::max(*x, lo); b = std::min(*y, hi);
  return b >= a;
}
inline opt off_now(opt x, opt now, double clear) {
  if(!x || !now || std::fabs(*x - *now) >= clear) return x;
  return *x >= *now ? *now + clear : *now - clear;
}
inline std::pair<opt, opt> label_xs(opt bc, opt sc, opt now, double sep, double clear, double floor) {
  opt bx = off_now(bc, now, clear), sx = off_now(sc, now, clear);
  if(!bx || !sx || *sx - *bx >= sep) return {bx, sx};
  double mid = (*bc + *sc) / 2, b = mid - sep / 2, s = mid + sep / 2;
  if(now && (std::fabs(b - *now) < clear || std::fabs(s - *now) < clear)) {
    double left = s - (*now - clear), right = (*now + clear) - b;
    bool go_left = left <= right && b - left >= floor;
    if(go_left) { b -= left; s -= left; } else { b += right; s += right; }
  }
  return {b, s};
}

struct Span { int a, b; opt move; std::string label; };
inline std::vector<Span> extended_spans(const Row &r, const Frame *bars, const Clock &c) {
  std::vector<Span> out;
  if(!bars || bars->empty()) return out;
  auto isreg = [](const IBar &x) { return x.minute >= OPEN_MIN && x.minute < CLOSE_MIN; };
  auto today = [&](const IBar &x) { return x.day == c.day && (double)x.ts <= c.now_s; };
  opt pre_base, after_base;
  for(auto &x : *bars) { if(isreg(x) && x.day < c.day) pre_base = x.c; if(isreg(x) && today(x)) after_base = x.c; }
  struct K { int lo, hi; const char *key, *label; };
  for(auto k : {K{CH_START, OPEN_MIN, "PM_Change", "pre"}, K{CLOSE_MIN, CH_END, "AH_Change", "after"}}) {
    int mn = 1 << 30, mx = -1;
    double last = NaN;
    for(auto &x : *bars) if(today(x) && x.minute >= k.lo && x.minute < k.hi) { mn = std::min(mn, x.minute); mx = std::max(mx, x.minute); last = x.c; }
    if(mx < 0) continue;
    opt move = f(r, k.key), base = std::string(k.label) == "pre" ? pre_base : after_base;
    if(!move && base && *base) { double m = last / *base - 1; if(m == m) move = m; }
    out.push_back({mn, mx + 5, move, k.label});
  }
  return out;
}

inline std::string fmt_time(int64_t t, const char *fmt) {
  struct tm lt = local(t);
  char b[64];
  strftime(b, sizeof(b), fmt, &lt);
  return b;
}
inline std::string day_long(int d) {        // f"{day:%a %b %-d, %Y}"
  return day_text(d) + ", " + std::to_string(d / 10000);
}
inline int session_date(const std::vector<Row> &rows, const Clock &c) {
  for(auto &r : rows) {
    std::string d = str(r, "Session_Day");
    if(d.size() >= 10) return std::atoi((d.substr(0, 4) + d.substr(5, 2) + d.substr(8, 2)).c_str());
  }
  return c.day;
}

// -- daytrade_chart ------------------------------------------------------------------------------------------------
inline bool daytrade_chart(const Row &row, const Frame &session, const std::string &path, double dpi = 110) {
  if(session.empty()) return false;
  ITrend it = intraday_trend(session);
  Fig F(9, 5.2, dpi);
  Axes ax(F, 0.125, 0.11, 0.9, 0.88);
  std::vector<double> xs;
  for(auto &b : session) xs.push_back((double)b.minute + (double)(day_number(b.day) - day_number(session[0].day)) * 1440);
  // data limits: the lines, the level lines (axhline: y only), the window spans (axvspan: x only), the scatters
  double x0 = INFINITY, x1 = -INFINITY, y0 = INFINITY, y1 = -INFINITY;
  auto addy = [&](double v) { if(std::isfinite(v)) { y0 = std::min(y0, v); y1 = std::max(y1, v); } };
  auto addx = [&](double v) { if(std::isfinite(v)) { x0 = std::min(x0, v); x1 = std::max(x1, v); } };
  for(size_t i = 0; i < session.size(); i++) { addx(xs[i]); addy(session[i].c); addy(it.vwap[i]); addy(it.ind.ema9[i]); addy(it.ind.ema20[i]);
    if(i < it.ind.psar.size()) addy(it.ind.psar[i]); }
  struct Lv { const char *key, *col, *ls, *label; };
  std::vector<Lv> levels = {{"Buy_Start", C_BUY, "-", "Buy"}, {"Add_Price", C_BUY, ":", "Add"}, {"Stop_Exit", C_STOP, "-", "Stop"},
                            {"Chase_Line", C_CHASE, "--", "Chase line"}, {"Sell_Target_1", C_TARGET, "--", "Sell T1"},
                            {"Sell_Target_4", C_TARGET, ":", "Peak T4"}};
  for(auto &l : levels) if(auto v = f(row, l.key)) addy(*v);
  BuySell bs = buy_sell_windows(row);
  struct Win { const char *key, *col, *base; double a, b; bool ok; };
  std::vector<Win> wins = {{"Entry_Window_Min", C_ENTRY, "buy (low)", 0, 0, false}, {"Peak_Window_Min", C_PEAK, "peak (high)", 0, 0, false},
                           {"Bounce_Window_Min", C_BOUNCE, "bounce", 0, 0, false}};
  for(auto &w : wins) {
    const json &v = get(row, w.key);
    opt a = num_at(v, 0), b = num_at(v, 1);
    if(a && b) {
      double s = std::nearbyint(*a), e = std::nearbyint(*b);
      if(e >= s) { w.a = s; w.b = e; w.ok = true; addx(s); addx(e); }
    }
  }
  auto limits = [&](double lo, double hi, double &vmin, double &vmax) {
    double d = hi - lo; if(d == 0) d = std::fabs(lo) ? std::fabs(lo) * 0.1 : 1;
    vmin = lo - 0.05 * d; vmax = hi + 0.05 * d;
  };
  double vy0, vy1;
  limits(y0, y1, vy0, vy1);                      // ylim when the window labels are placed (before the scatters)
  std::vector<double> hi;
  for(auto &b : session) hi.push_back(b.h);
  size_t peak_i = argmax(hi);
  addy(session[peak_i].h); addy(session.back().c);
  limits(x0, x1, ax.xmin, ax.xmax);
  limits(y0, y1, ax.ymin, ax.ymax);
  Box clip = ax.box();
  auto series = [&](const std::function<double(size_t)> &g) {
    std::vector<std::pair<double, double>> p;
    for(size_t i = 0; i < session.size(); i++) p.push_back({ax.X(xs[i]), ax.Y(g(i))});
    return p;
  };
  F.line(series([&](size_t i) { return session[i].c; }), 1.5, color(C_CLOSE), 5, {}, "projecting", true, &clip);
  F.line(series([&](size_t i) { return it.vwap[i]; }), 1.2, color(C_VWAP), 4, {}, "projecting", true, &clip);
  F.line(series([&](size_t i) { return it.ind.ema9[i]; }), 1.0, color(C_EMA9), 3, {}, "projecting", true, &clip);
  F.line(series([&](size_t i) { return it.ind.ema20[i]; }), 1.0, color(C_EMA20), 3, {}, "projecting", true, &clip);
  // Parabolic SAR (osa_core_lib psar_calc: 0.02 step, 0.2 max, the model's own): a dot under the price in an uptrend
  // (green), over it in a downtrend (red), as the SAR votes in the model (the owner 2026-11-04: "include SAR data")
  for(size_t i = 0; i < session.size() && i < it.ind.psar.size(); i++) {
    double v = it.ind.psar[i];
    if(!std::isfinite(v)) continue;
    bool up = i < it.ind.sar_trend.size() && it.ind.sar_trend[i] > 0;
    F.dot(ax.X(xs[i]), ax.Y(v), std::sqrt(6.0), color(up ? C_BUY : C_CHASE), color(up ? C_BUY : C_CHASE), 0.3, 3.5);
  }
  for(auto &l : levels) {
    opt v = f(row, l.key);
    if(!v) continue;
    F.line({{ax.ax_x(0), ax.Y(*v)}, {ax.ax_x(1), ax.Y(*v)}}, 1.0, color(l.col, 0.8), 2, dashes(l.ls, 1.0), "projecting", true, &clip);
    F.text(ax.X(xs.back()), ax.Y(*v), std::string(" ") + l.label + " " + fmtf(*v, 2), Font{7}, color(l.col), "left", "center");
  }
  for(auto &w : wins) {
    if(!w.ok) continue;
    const json &v = get(row, w.key);
    std::string label = w.base;
    if(std::string(w.key) != "Entry_Window_Min" && bs.has_sell) {      // the high window that follows the low is the sell
      opt a = num_at(v, 0), b = num_at(v, 1);
      if(a && b && fmt_clock(*a) + "\u2013" + fmt_clock(*b) == bs.sell) {
        std::string base = w.base;
        label = "sell (" + base.substr(0, base.find(' ')) + ")";
      }
    }
    Box span; span.add(ax.X(w.a), ax.ax_y(0)); span.add(ax.X(w.b), ax.ax_y(1));
    F.rect(span, color(w.col, 0.10), 1, &clip);
    F.text(ax.X(w.a), ax.Y(vy1), label, Font{7}, color(w.col), "left", "top");   // at the ylim top before the scatters
  }
  F.dot(ax.X(xs[peak_i]), ax.Y(session[peak_i].h), std::sqrt(28.0), color(C_PEAK), color(C_PEAK), 1.5, 6);
  F.dot(ax.X(xs.back()), ax.Y(session.back().c), std::sqrt(28.0), color(C_CLOSE), color("white"), 1.5, 6);
  // the frame: grid, spines (left, bottom), ticks and labels
  Font tf{10};
  std::vector<double> xt = date_ticks_minutes(ax.xmin, ax.xmax);
  double ylen_pt = (ax.box().h()) * 72 / dpi;
  int ynb = std::max(1, std::min(9, (int)std::floor(ylen_pt / (10 * 2))));
  std::vector<double> yt = max_n_ticks(ax.ymin, ax.ymax, ynb), ytv;
  for(double t : yt) if(t >= ax.ymin - 1e-12 && t <= ax.ymax + 1e-12) ytv.push_back(t);
  for(double t : xt) F.line({{ax.X(t), ax.ax_y(0)}, {ax.X(t), ax.ax_y(1)}}, 0.6, color(C_GRID), 1.5, {}, "butt", true, &clip);
  for(double t : ytv) F.line({{ax.ax_x(0), ax.Y(t)}, {ax.ax_x(1), ax.Y(t)}}, 0.6, color(C_GRID), 1.5, {}, "butt", true, &clip);
  F.line({{ax.ax_x(0), ax.ax_y(0)}, {ax.ax_x(0), ax.ax_y(1)}}, 0.8, color("#000000"), 2.5, {}, "projecting", false);
  F.line({{ax.ax_x(0), ax.ax_y(0)}, {ax.ax_x(1), ax.ax_y(0)}}, 0.8, color("#000000"), 2.5, {}, "projecting", false);
  for(double t : xt) {
    F.line({{ax.X(t), ax.ax_y(0)}, {ax.X(t), ax.ax_y(0) - F.pt(3.5)}}, 0.8, color("#000000"), 2.6, {}, "butt", false);
    char b[16]; snprintf(b, sizeof(b), "%02d:%02d", (int)t / 60 % 24, (int)t % 60);
    F.text(ax.X(t), ax.ax_y(0) - F.pt(7), b, tf, color("#000000"), "center", "top");
  }
  std::vector<std::string> yl = scalar_labels(ytv);
  double ylab_left = ax.ax_x(0);
  for(size_t i = 0; i < ytv.size(); i++) {
    F.line({{ax.ax_x(0), ax.Y(ytv[i])}, {ax.ax_x(0) - F.pt(3.5), ax.Y(ytv[i])}}, 0.8, color("#000000"), 2.6, {}, "butt", false);
    Box b = F.text(ax.ax_x(0) - F.pt(7), ax.Y(ytv[i]), yl[i], tf, color("#000000"), "right", "center");
    ylab_left = std::min(ylab_left, b.x0);
  }
  F.text(ylab_left - F.pt(4), ax.ax_y(0.5), "Price", tf, color("#000000"), "right", "center", 3, 1.2, 90);
  std::string state = truthy(row, "Entry_State") ? py_str_of(get(row, "Entry_State")) : "";
  std::string trend = truthy(row, "Intraday_Trend") ? py_str_of(get(row, "Intraday_Trend")) : "";
  std::string title = str(row, "Ticker") + " intraday - " + state + "; " + trend + (truthy(row, "Peak_Broken") ? " - peak broken" : "");
  F.text(ax.ax_x(0), ax.ax_y(1) + F.pt(6), title, Font{11}, color(C_INK), "left", "baseline");
  std::string src = truthy(row, "Bars_Source") ? py_str_of(get(row, "Bars_Source")) : "";
  if(src.find("extrapolated") != std::string::npos)
    F.text(ax.ax_x(0), ax.ax_y(1.015), "OHLC estimated from 5-min intraday snapshots", Font{7.5}, color(C_CHASE), "left", "bottom");
  else if(!src.empty() && src != "yahoo" && src != "alpaca_sip")
    F.text(ax.ax_x(0), ax.ax_y(1.015), "backup data feed", Font{7.5}, color(C_MUTED), "left", "bottom");
  legend(F, {{C_CLOSE, "Price", false, 1.5}, {C_VWAP, "VWAP", false, 1.2}, {C_EMA9, "EMA 9", false, 1.0},
             {C_EMA20, "EMA 20", false, 1.0}, {C_PEAK, "Session high", true, 0, "-", std::sqrt(28.0)},
             {C_BUY, "SAR up", true, 0, "-", std::sqrt(6.0)}, {C_CHASE, "SAR down", true, 0, "-", std::sqrt(6.0)}},
         3, 7, 2.0, 0.8, 2.0, "upper left", ax.ax_x(0), ax.ax_y(1), true, 0.85);
  F.text(0.99 * F.W(), 0.01 * F.H(), CHART_DISCLAIMER, Font{7}, color(C_MUTED), "right", "bottom");
  return F.save(path);
}

// -- the timelines (summary and session) ---------------------------------------------------------------------------
struct Click { std::string ticker; int y; std::vector<std::tuple<std::string, double, double>> levels; };

struct TimelineSpec { double lo, hi; std::string title, move, note; };
inline TimelineSpec session_spec(const std::string &phase) {
  if(phase == "pre") return {240, 570, "Pre-market top", "PM_Change",
    "Pre-market (4:00-9:30a): buy the dip in the usual pre-market low window, sell into the high that usually follows it.\n"
    "Thin trading: limit orders only. Levels and times come from each stock's own pre-market bars."};
  if(phase == "post") return {960, 1200, "After-hours top", "AH_Change",
    "After hours (4p-8p): buy the dip in the usual after-hours low window, sell into the high that usually follows it.\n"
    "Thin trading: limit orders only. Levels and times come from each stock's own after-hours bars."};
  return {570, 960, "Day top", "Change",
    "Regular session (9:30a-4p): buy the dip in the entry (low) window, sell the first high after it (the peak, or the bounce "
    "for a gap-and-fade).\nThe dot is the price now, coloured by intraday trend."};
}

inline void timeline_heading(Fig &F, Axes &ax, const std::string &title, const Clock &c, const std::string &note) {
  double y = ax.ax_y(1) + F.pt(27);
  F.text(ax.ax_x(0), y, title, Font{11.5, true}, color(C_INK), "left", "bottom");
  int64_t t = (int64_t)std::floor(c.now_s);
  std::string hour = fmt_time(t, "%I"); if(hour[0] == '0') hour = hour.substr(1);
  std::string stamp = "Data as of " + hour + fmt_time(t, ":%M %p") + " ET, " + day_text(c.day);
  F.text(ax.ax_x(1), y, stamp, Font{9, true}, color(C_INK), "right", "bottom");
  F.text(ax.ax_x(0), ax.ax_y(1) + F.pt(3), note, Font{7.5}, color(C_MUTED), "left", "bottom", 3, 1.3);
}

inline void timeline_axis(Fig &F, Axes &ax, const std::vector<std::pair<double, std::string>> &ticks) {
  F.line({{ax.ax_x(0), ax.ax_y(0)}, {ax.ax_x(1), ax.ax_y(0)}}, 0.8, color("#000000"), 2.5, {}, "projecting", false);
  for(auto &t : ticks) {
    F.line({{ax.X(t.first), ax.ax_y(0)}, {ax.X(t.first), ax.ax_y(0) - F.pt(3.5)}}, 0.8, color("#000000"), 2.6, {}, "butt", false);
    F.text(ax.X(t.first), ax.ax_y(0) - F.pt(7), t.second, Font{6.5}, color("#000000"), "center", "top");
  }
}

inline void row_bar(Fig &F, Axes &ax, double a, double b, double y, double lw, RGBA c, double z) {
  F.line({{ax.X(a), ax.Y(y)}, {ax.X(b), ax.Y(y)}}, lw, c, z, {}, "butt", false);
}

// one timeline row's buy / sell labels and arrows (returns the click levels)
inline void buy_sell_labels(Fig &F, Axes &ax, const Row &r, double y, double half_row, double lo, double hi, opt now,
                            double sep, double clear, double floor, bool clamp, std::vector<std::tuple<std::string, double, double>> *levels,
                            bool &none) {
  BuySell bs = buy_sell_windows(r);
  // the windows themselves (minutes) from the row, as buy_sell_windows picked them
  double ba = 0, bb = 0, sa = 0, sb = 0;
  bool hb = false, hs = false;
  std::string p = ext_prefix(str(r, "Session_Phase"));
  if(!p.empty()) {
    hb = session_window(get(r, p + "_Buy_Window_Min"), lo, hi, ba, bb);
    hs = session_window(get(r, p + "_Sell_Window_Min"), lo, hi, sa, sb);
  } else {
    double e0, e1, p0, p1, b0, b1;
    bool e = rng(r, "Entry_Window_Min", e0, e1), pk = rng(r, "Peak_Window_Min", p0, p1), bo = rng(r, "Bounce_Window_Min", b0, b1);
    if(e) {
      hb = session_window(get(r, "Entry_Window_Min"), lo, hi, ba, bb);
      double bc = (e0 + e1) / 2;
      std::vector<std::tuple<double, double, const char *>> after;
      if(pk && (p0 + p1) / 2 > bc) after.push_back({p0, p1, "Peak_Window_Min"});
      if(bo && (b0 + b1) / 2 > bc) after.push_back({b0, b1, "Bounce_Window_Min"});
      if(!after.empty()) {
        auto best = after[0];
        for(auto &w : after) if((std::get<0>(w) + std::get<1>(w)) / 2 < (std::get<0>(best) + std::get<1>(best)) / 2) best = w;
        hs = session_window(get(r, std::get<2>(best)), lo, hi, sa, sb);
      }
    }
  }
  opt bc = hb ? opt((ba + bb) / 2) : std::nullopt, sc = hs ? opt((sa + sb) / 2) : std::nullopt;
  std::string sell_color = bs.bounce ? C_BOUNCE : C_PEAK;
  opt bp = f(r, "Buy_Start"), sp = f(r, "Sell_Target_1");
  auto xs = label_xs(bc, sc, now, sep, clear, floor);
  if(levels) {
    if(bp && bc) levels->push_back({"buy", *bp, *bc});
    if(sp && sc) levels->push_back({"T1", *sp, *sc});
  }
  struct L { opt c, x; const char *word; opt price; std::string col; };
  for(auto l : {L{bc, xs.first, "buy", bp, C_ENTRY}, L{sc, xs.second, "sell", sp, sell_color}}) {
    if(!l.c) continue;
    double x = *l.x;
    if(clamp) x = std::min(std::max(x, lo + sep / 2.5), hi - sep / 2.5);
    std::string text = l.price ? std::string(l.word) + "\n" + fmtf(*l.price, 2) : l.word;
    label_arrow(F, ax.X(x), ax.Y(y - 0.40), ax.X(*l.c), ax.Y(y - half_row), text, color(l.col));
  }
  none = !bc && !sc;
}

inline bool summary_timeline(const std::vector<Row> &rows, const Pool &P, const std::string &path, const Clock &c, double dpi = 110) {
  if(rows.empty()) return false;
  int n = (int)rows.size();
  auto [height, bottom, top] = timeline_frame(n);
  Fig F(9.6, height, dpi);
  Axes ax(F, 0.1, bottom, 0.97, top);
  ax.xmin = CH_START - 112; ax.xmax = CH_END + 150; ax.ymin = -0.95; ax.ymax = n - 0.4;
  double unit_pt = height * (top - bottom) * 72 / (ax.ymax - ax.ymin);
  double lane_step = LANE_STEP_PT / unit_pt, half_row = ROW_PT / 2 / unit_pt;
  opt now = (double)c.minute;
  double xspan = (CH_END + 150) - (CH_START - 112);
  for(int y = 0; y < n; y++) {
    const Row &r = rows[(size_t)(n - 1 - y)];
    std::string trend = truthy(r, "Intraday_Trend") ? py_str_of(get(r, "Intraday_Trend")) : "Sideways";
    row_bar(F, ax, CH_START, CH_END, y, ROW_PT, color("#eeeeea"), 1);
    std::vector<Span> spans = extended_spans(r, P.bars_of(r), c);
    struct NoData { const char *label; bool shown; double x; const char *ha; };
    for(auto nd : {NoData{"pre", *now >= CH_START + 30, (double)(OPEN_MIN - EXT_GAP - 4), "right"},
                   NoData{"after", *now >= CLOSE_MIN + 10, (double)(CLOSE_MIN + 14), "left"}}) {
      bool have = false;
      for(auto &s : spans) if(s.label == nd.label) have = true;
      if(nd.shown && !have)
        F.text(ax.X(nd.x), ax.Y(y), std::string(nd.label) + ": no data", Font{6.5, false, true}, color(C_MUTED), nd.ha, "center", 3);
    }
    for(auto &s : spans) {
      std::string col = (!s.move || *s.move >= 0) ? C_UP : C_DOWN;
      double a = s.a, b = s.b;
      if(s.label == "pre") b = std::min(b, (double)(OPEN_MIN - EXT_GAP));
      b = std::max(b, a + 5);
      row_bar(F, ax, a, b, y, ROW_PT - 2, color(col, 0.85), 2);
      if(s.move) {
        std::string text = s.label + " " + pct(*s.move, 1, true);
        double wide = text_width(F, text, xspan, 6.5, true) + 8;
        bool dot_on_bar = a - 10 <= *now && *now <= b + 10;
        double room = (dot_on_bar ? std::min(b, *now - 10) : b) - a;
        if(room >= wide) F.text(ax.X(a + 4), ax.Y(y), text, Font{6.5, true}, color("white"), "left", "center", 3);
        else if(s.label == "pre" && a - CH_START >= wide) F.text(ax.X(a - 4), ax.Y(y), text, Font{6.5, true}, color(col), "right", "center", 3);
        else {
          double x = !(b - 10 <= *now && *now <= b + wide) ? b + 4 : *now + 10;
          F.text(ax.X(x), ax.Y(y), text, Font{6.5, true}, color(col), "left", "center", 3, 1.2, 0, LABEL_PAD * 6.5);
        }
      }
    }
    struct Lane { const char *key, *col; int lane; };
    for(auto L : {Lane{"Entry_Window_Min", C_ENTRY, 1}, Lane{"Peak_Window_Min", C_PEAK, 0}, Lane{"Bounce_Window_Min", C_BOUNCE, -1}}) {
      double a, b;
      if(session_window(get(r, L.key), OPEN_MIN, CLOSE_MIN, a, b))
        row_bar(F, ax, a, std::max(b, a + 3), y + L.lane * lane_step, LANE_PT, color(L.col), 2);
    }
    bool none;
    buy_sell_labels(F, ax, r, y, half_row, OPEN_MIN, CLOSE_MIN, now, LABEL_MIN_SEP, NOW_CLEAR, OPEN_MIN - 15, false, nullptr, none);
    F.dot(ax.X(*now), ax.Y(y), std::sqrt(40.0), color(trend_color(trend)), color("white"), 1.5, 4);
    F.text(ax.X(CH_START - 78), ax.Y(y), (r.contains("DT_Rank") ? py_str_of(get(r, "DT_Rank")) : "") + ".", Font{8}, color(C_INK), "right", "center");
    F.text(ax.X(CH_START - 72), ax.Y(y), str(r, "Ticker"), Font{8}, color(C_INK), "left", "center");
    F.text(ax.X(CH_END + 52), ax.Y(y), r.contains("Entry_State") ? py_str_of(get(r, "Entry_State")) : "", Font{7}, color(C_MUTED), "left", "center");
  }
  Box clip = ax.box();
  for(int m : {OPEN_MIN, CLOSE_MIN})
    F.line({{ax.X(m), ax.ax_y(0)}, {ax.X(m), ax.ax_y(1)}}, 0.8, color("#cfcec9"), 0, dashes("--", 0.8), "projecting", true, &clip);
  F.line({{ax.X(*now), ax.ax_y(0)}, {ax.X(*now), ax.ax_y(1)}}, 0.8, color(C_INK), 0, {}, "projecting", true, &clip);
  std::vector<std::pair<double, std::string>> ticks;
  for(int t = CH_START; t < CH_END + 60; t += 60) ticks.push_back({(double)t, std::to_string((t / 60 - 1) % 12 + 1) + (t < 720 ? "a" : "p")});
  timeline_axis(F, ax, ticks);
  timeline_heading(F, ax, "Day trade top " + std::to_string(n) + " - " + day_long(session_date(rows, c)), c,
                   "Buy and sell in the regular session only (9:30a-4p): buy the dip in the entry (low) window, sell the first high "
                   "after it (the peak, or the bounce for a gap-and-fade).\nPre-market / after hours bars are context only. The dot "
                   "is the price now, coloured by intraday trend.");
  legend_and_notes(F, ax, {{C_UP, "pre-market / after hours: up"}, {C_DOWN, "pre-market / after hours: down"},
                           {C_ENTRY, "entry (low) = buy"}, {C_PEAK, "peak (session high)"}, {C_BOUNCE, "bounce (2nd high)"},
                           {trend_color("Bullish"), "now: trend up", true}, {trend_color("Bearish"), "now: trend down", true},
                           {trend_color("Sideways"), "now: sideways (gray)", true}}, 4, WINDOW_NOTE);
  return F.save(path);
}

inline bool session_timeline(const std::vector<Row> &rows, const Pool &P, const std::string &path, const std::string &json_path,
                             const Clock &c, const std::string &phase, double dpi = 110) {
  (void)P;
  if(rows.empty() || (phase != "pre" && phase != "regular" && phase != "post")) return false;
  TimelineSpec sp = session_spec(phase);
  double lo = sp.lo, hi = sp.hi, k = (hi - lo) / (CH_END - CH_START), sep = LABEL_MIN_SEP * k * 1.6, clear = NOW_CLEAR * k * 1.6;
  int n = (int)rows.size();
  auto [height, bottom, top] = timeline_frame(n);
  Fig F(9.6, height, dpi);
  Axes ax(F, 0.1, bottom, 0.97, top);
  ax.xmin = lo - 0.117 * (hi - lo); ax.xmax = hi + 0.16 * (hi - lo); ax.ymin = -0.95; ax.ymax = n - 0.4;
  double unit_pt = height * (top - bottom) * 72 / (ax.ymax - ax.ymin);
  double lane_step = LANE_STEP_PT / unit_pt, half_row = ROW_PT / 2 / unit_pt;
  double now_min = c.minute;
  bool in_session = lo <= now_min && now_min <= hi;
  double xspan = (hi - lo) * (1 + 0.117 + 0.16), pad = 10 * xspan / (AXES_IN * 72);
  struct Lane { std::string key; const char *col; int lane; };
  std::vector<Lane> lanes;
  if(phase == "regular") lanes = {{"Entry_Window_Min", C_ENTRY, 1}, {"Peak_Window_Min", C_PEAK, 0}, {"Bounce_Window_Min", C_BOUNCE, -1}};
  else { std::string p = phase == "pre" ? "PM" : "AH"; lanes = {{p + "_Buy_Window_Min", C_ENTRY, 1}, {p + "_Sell_Window_Min", C_PEAK, 0}}; }
  std::vector<Click> clicks;
  for(int y = 0; y < n; y++) {
    const Row &r = rows[(size_t)(n - 1 - y)];
    std::string trend = truthy(r, "Intraday_Trend") ? py_str_of(get(r, "Intraday_Trend")) : "Sideways";
    row_bar(F, ax, lo, hi, y, ROW_PT, color("#eeeeea"), 1);
    for(auto &L : lanes) {
      double a, b;
      if(session_window(get(r, L.key), lo, hi, a, b)) row_bar(F, ax, a, std::max(b, a + 3 * k), y + L.lane * lane_step, LANE_PT, color(L.col), 2);
    }
    Click ck; ck.ticker = str(r, "Ticker"); ck.y = y;
    bool none;
    buy_sell_labels(F, ax, r, y, half_row, lo, hi, in_session ? opt(now_min) : std::nullopt, sep, clear, lo, true, &ck.levels, none);
    clicks.push_back(ck);
    if(none) {
      std::string text = "no learned window: trade the levels only";
      double half = text_width(F, text, xspan, 6.5, false, true) / 2, x = (lo + hi) / 2;
      std::string ha = "center";
      if(in_session && std::fabs(now_min - x) < half + pad) {
        if(hi - now_min - pad >= 2 * half || now_min - lo < hi - now_min) { x = now_min + pad; ha = "left"; }
        else { x = now_min - pad; ha = "right"; }
      }
      F.text(ax.X(x), ax.Y(y), text, Font{6.5, false, true}, color(C_MUTED), ha, "center", 3, 1.2, 0, LABEL_PAD * 6.5);
    }
    if(in_session) F.dot(ax.X(now_min), ax.Y(y), std::sqrt(40.0), color(trend_color(trend)), color("white"), 1.5, 4);
    F.text(ax.X(lo - 0.081 * (hi - lo)), ax.Y(y), (r.contains("DT_Rank") ? py_str_of(get(r, "DT_Rank")) : "") + ".", Font{8}, color(C_INK), "right", "center");
    F.text(ax.X(lo - 0.075 * (hi - lo)), ax.Y(y), str(r, "Ticker"), Font{8}, color(C_INK), "left", "center");
    opt mv = f(r, sp.move);
    std::string right = (mv ? pct(*mv, 1, true) + "  " : "") + (truthy(r, "Entry_State") ? py_str_of(get(r, "Entry_State")) : "");
    F.text(ax.X(hi + 0.03 * (hi - lo)), ax.Y(y), right, Font{7}, color(C_MUTED), "left", "center");
  }
  Box clip = ax.box();
  if(in_session) F.line({{ax.X(now_min), ax.ax_y(0)}, {ax.X(now_min), ax.ax_y(1)}}, 0.8, color(C_INK), 0, {}, "projecting", true, &clip);
  int step = hi - lo <= 400 ? 30 : 60, ilo = (int)lo, ihi = (int)hi;
  std::vector<int> tk;
  for(int t = ilo - ilo % step + (ilo % step ? step : 0); t <= ihi; t += step) tk.push_back(t);
  if(std::find(tk.begin(), tk.end(), ilo) == tk.end()) tk.insert(tk.begin(), ilo);
  std::vector<std::pair<double, std::string>> ticks;
  for(int t : tk) {
    char b[16]; snprintf(b, sizeof(b), "%d:%02d%s", (t % 1440 / 60 - 1 + 12) % 12 + 1, t % 60, t % 1440 < 720 ? "a" : "p");
    ticks.push_back({(double)t, b});
  }
  timeline_axis(F, ax, ticks);
  timeline_heading(F, ax, sp.title + " " + std::to_string(n) + " - " + day_long(session_date(rows, c)), c, sp.note);
  std::vector<LegendEntry> h;
  if(phase == "regular") h = {{C_ENTRY, "entry (low) = buy"}, {C_PEAK, "peak (session high)"}, {C_BOUNCE, "bounce (2nd high)"}};
  else h = {{C_ENTRY, "session low = buy"}, {C_PEAK, "high after the low = sell"}};
  h.push_back({trend_color("Bullish"), "now: trend up", true});
  h.push_back({trend_color("Bearish"), "now: trend down", true});
  h.push_back({trend_color("Sideways"), "now: sideways (gray)", true});
  legend_and_notes(F, ax, h, phase == "regular" ? 3 : 5, WINDOW_NOTE);
  Box crop;
  if(!F.save(path, &crop)) return false;
  // the click map: PNG pixels of each row's band and levels (x from the left, y from the top of the saved PNG)
  auto px = [&](double x, double y) {
    return std::pair<double, double>{pyround(ax.X(x) - crop.x0, 1), pyround(crop.y1 - ax.Y(y), 1)};
  };
  json rowsj = json::array();
  for(auto &ck : clicks) {
    json lv = json::array();
    for(auto &l : ck.levels) lv.push_back({{"name", std::get<0>(l)}, {"price", std::get<1>(l)}, {"x", px(std::get<2>(l), ck.y).first}});
    rowsj.push_back({{"ticker", ck.ticker}, {"y0", px(0, ck.y + 0.45).second}, {"y1", px(0, ck.y - 0.45).second}, {"scale", nullptr},
                     {"levels", lv}});
  }
  std::string name = path.substr(path.rfind('/') + 1);
  json cm = {{"version", 1}, {"png", name}, {"phase", phase}, {"width", (int)std::lround(crop.w())}, {"height", (int)std::lround(crop.h())},
             {"rows", rowsj}};
  return write_file(json_path, cm.dump(1) + "\n");
}

}  // namespace siprun
#include "sip_run_trade_chart.h"
namespace siprun {

// pipeline.write_daytrade_charts: each pick's intraday chart (phase '' or pre / post) and the summary (the day list)
// or the session timeline (a session list) under reports/charts, each copied to archive/charts/<stem>_<stamp>.png
inline void write_daytrade_charts(const std::string &data, std::vector<Row *> rows, const Pool &P, const Clock &c,
                                  const std::string &stamp, const std::string &phase, double dpi) {
  if(rows.empty()) return;
  std::string charts = data + "/screeners/sip/reports/charts/", arc = data + "/screeners/sip/reports/archive/charts/";
  std::error_code ec;
  std::filesystem::create_directories(charts, ec);
  std::filesystem::create_directories(arc, ec);
  auto copy = [&](const std::string &from, const std::string &to) {
    std::filesystem::copy_file(from, to, std::filesystem::copy_options::overwrite_existing, ec);
  };
  json chart_rows = json::array();               // for the 5 minute refresh between runs (sip_run_quick_charts.h)
  if(phase.empty() || phase == "pre" || phase == "post")
    for(Row *r : rows) {
      const Frame *b = P.bars_of(*r);
      if(!b || b->empty()) continue;
      Frame s = today_session(*b, c.day);
      std::string name = str(*r, "Ticker") + "_intraday" + (phase.empty() ? "" : "_" + phase) + ".png";
      std::string full = name.substr(0, name.size() - 4) + "_full.png";   // the enlarged chart (sip_run_trade_chart.h)
      if(trade_chart(*r, *b, s.front().day, phase, charts + name, charts + full, dpi, c.day == s.front().day ? c.minute : -1)) {
        (*r)["Chart"] = name;
        chart_rows.push_back({{"name", name}, {"full", full}, {"row", *r}});
        copy(charts + name, arc + str(*r, "Ticker") + "_intraday_" + stamp + ".png");
      }
    }
  if(!chart_rows.empty()) {
    std::filesystem::create_directories(data + "/var/osa_sip_run_cpp", ec);
    write_file(data + "/var/osa_sip_run_cpp/chart_rows_" + (phase.empty() ? "day" : phase) + ".json",
               json({{"phase", phase}, {"stamp", stamp}, {"day", c.day}, {"charts", chart_rows}}).dump() + "\n");
  }
  std::vector<Row> list;
  for(Row *r : rows) list.push_back(*r);
  std::string stem = phase.empty() ? "sip_daytrade_summary" : "sip_daytrade_summary_" + phase;
  bool ok = phase.empty() ? summary_timeline(list, P, charts + stem + ".png", c, dpi)
                          : session_timeline(list, P, charts + stem + ".png",
                                             data + "/var/internal/screeners/sip/reports/charts/" + stem + ".json", c, phase, dpi);
  if(ok) copy(charts + stem + ".png", arc + stem + "_" + stamp + ".png");
}

}  // namespace siprun

#endif
