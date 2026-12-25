// SPDX-License-Identifier: GPL-3.0-or-later
// sip_timelines.cpp: the SIP lists' summary timelines (sip_timelines.h), a port of the old OSA's sip_run_charts.h
// summary_timeline / session_timeline / write_daytrade_charts (the summary step) and night_chart.h night_timeline.
#include "sip_timelines.h"

#include <algorithm>
#include <cmath>
#include <ctime>
#include <filesystem>
#include <functional>
#include <optional>
#include <tuple>

#include "chart_plot.h"
#include "sip_html.h"
#include "sip_outputs.h"

namespace osa::charts {

using sip::Row;
using sip::Frame;
using sip::IBar;
using sip::opt;
using sip::json;
using sip::f;
using sip::get;
using sip::truthy;
using sip::str;
using sip::fmtf;
using sip::Clock;
using sip::OPEN_MIN;
using sip::CLOSE_MIN;
using sip::pages::py_str_of;

namespace {

const char *C_INK = "#0b0b0b", *C_MUTED = "#52514e", *C_CHASE = "#d03b3b", *C_ENTRY = "#2a78d6", *C_PEAK = "#eb6834",
           *C_BOUNCE = "#6250d6", *C_UP = "#0ca30c", *C_DOWN = "#d03b3b";
const char *CHART_DISCLAIMER = "Rules based estimate - not financial advice";
const char *WINDOW_NOTE = "Bar length = how consistent the timing is: each bar spans the middle half of the times that low or "
  "high came on recent days.\nShort = it comes at about the same time most days; long = the time varies, so lean on the price "
  "levels more than the clock.";
const char *NIGHT_NOTE = "Overnight (8p-4a): only stocks with an overnight session at the broker. Very thin trading: "
  "limit orders only, size small.\nNo learned windows overnight, so each bar is a price ladder "
  "(its own scale): stop, buy and Target 1. The dot is the price now, coloured by its move since 8p.";
const char *NIGHT_LADDER_NOTE = "Each bar runs from its lowest to its highest price (stop, buy, Target 1 and the price now), "
  "so the bars do not share a scale.\nA level is a limit price for the overnight session, not a time.";
std::string trend_color(const std::string &t) {
  return t == "Bullish" ? "#0ca30c" : t == "Bearish" ? "#d03b3b" : t == "Warmup" ? "#cfcec9" : "#a3a29c";
}
const int CH_START = 4 * 60, CH_END = 20 * 60, LABEL_MIN_SEP = 58, EXT_GAP = 6, NOW_CLEAR = 34;
const double LANE_PT = 3.4, LANE_STEP_PT = 3.8, ROW_PT = 12, AXES_IN = 9.6 * (0.97 - 0.1), BOTTOM_IN = 1.3;
const double LABEL_PAD = 0.12;

struct LegendEntry { std::string color, label; bool dot = false; double lw = 6; std::string ls = "-"; double dot_pt = 7; };

// matplotlib's legend box (the old OSA sip_run_charts.h legend): columns, handles + labels; its outer box
Box legend(Fig &F, const std::vector<LegendEntry> &es, int ncol, double fs, double handlelength, double textpad,
           double colspacing, double ax_px, double ay_px) {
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
    for(int r = 0; r < per[(size_t)c]; r++, k++) w = std::max(w, handlelength * em + textpad * em + tl[(size_t)k].w);
    colw.push_back(w);
  }
  int maxrows = per.empty() ? 0 : *std::max_element(per.begin(), per.end());
  double innerw = 0;
  for(size_t c = 0; c < colw.size(); c++) innerw += colw[c] + (c ? colspacing * em : 0);
  double innerh = maxrows * rowh + std::max(0, maxrows - 1) * 0.5 * em;
  double pad = 0.4 * em, W = innerw + 2 * pad, Hh = innerh + 2 * pad, gap = 0.5 * em;
  double x0 = ax_px - W / 2, y1 = ay_px - gap;                     // 'upper center' under a point, no frame
  Box b; b.add(x0, y1 - Hh); b.add(x0 + W, y1);
  F.add(5, [](cairo_t *) {}, b);
  k = 0;
  double cx = x0 + pad;
  for(int c = 0; c < ncol; c++) {
    double cy = y1 - pad;
    for(int r = 0; r < per[(size_t)c]; r++, k++) {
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

// an annotate() label with the white label box at (tx, ty) (ha center, va top) and its '-|>' arrow to (px, py)
void label_arrow(Fig &F, double tx, double ty, double px, double py, const std::string &text, RGBA c, TimelineInfo *info) {
  Box tb = F.text(tx, ty, text, Font{6.5}, c, "center", "top", 5, 1.1, 0, LABEL_PAD * 6.5);
  double cx = (tb.x0 + tb.x1) / 2, cy = (tb.y0 + tb.y1) / 2;
  double dx = px - cx, dy = py - cy, s = 1;
  if(dx != 0) s = std::min(s, (tb.w() / 2) / std::fabs(dx));
  if(dy != 0) s = std::min(s, (tb.h() / 2) / std::fabs(dy));
  F.arrow(cx + dx * s, cy + dy * s, px, py, c, 0.8, 6.5, 5);
  if(info) info->labels.push_back(text);
}

double text_width(const std::string &t, double xspan, double fs = 6.5, bool bold = false, bool italic = false) {
  Fig m(1, 1, 72);
  TextLayout l = m.measure(t, Font{fs, bold, italic});
  return l.w * xspan / (AXES_IN * 72);
}

std::tuple<double, double, double> timeline_frame(int n) {
  double base = 1.9 + 0.66 * n, top_in = 0.14 * base, plot_in = base * (0.74 - 0.9 / (n + 2));
  double height = top_in + plot_in + BOTTOM_IN;
  return {height, BOTTOM_IN / height, 1 - top_in / height};
}

void legend_and_notes(Fig &F, Axes &ax, const std::vector<LegendEntry> &h, int ncol, const std::string &note, TimelineInfo *info) {
  Box lg = legend(F, h, ncol, 7, 1.5, 0.9, 2.6, ax.ax_x(0.5), ax.ax_y(0) - F.pt(18));
  Box nb = F.text((lg.x0 + lg.x1) / 2, lg.y0 - F.pt(2), note, Font{7}, color(C_MUTED), "center", "top", 3, 1.3);
  F.text(ax.ax_x(1.0), nb.y0 - F.pt(6), CHART_DISCLAIMER, Font{7}, color(C_MUTED), "right", "top");
  if(info) for(auto &e : h) info->legend.push_back(e.label);
}

opt num_at(const json &v, size_t i) {
  if(!v.is_array() || v.size() <= i) return std::nullopt;
  return f(v[i]);
}
bool session_window(const json &w, double lo, double hi, double &a, double &b) {
  if(!truthy(w)) return false;
  opt x = num_at(w, 0), y = num_at(w, 1);
  if(!x || !y) return false;
  a = std::max(*x, lo); b = std::min(*y, hi);
  return b >= a;
}
opt off_now(opt x, opt now, double clear) {
  if(!x || !now || std::fabs(*x - *now) >= clear) return x;
  return *x >= *now ? *now + clear : *now - clear;
}
std::pair<opt, opt> label_xs(opt bc, opt sc, opt now, double sep, double clear, double floor) {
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
std::vector<Span> extended_spans(const Row &r, const Frame *bars, const Clock &c) {
  std::vector<Span> out;
  if(!bars || bars->empty()) return out;
  auto isreg = [](const IBar &x) { return x.minute >= OPEN_MIN && x.minute < CLOSE_MIN; };
  auto today = [&](const IBar &x) { return x.day == c.day && (double)x.ts <= c.now_s; };
  opt pre_base, after_base;
  for(auto &x : *bars) { if(isreg(x) && x.day < c.day) pre_base = x.c; if(isreg(x) && today(x)) after_base = x.c; }
  struct K { int lo, hi; const char *key, *label; };
  for(auto k : {K{CH_START, OPEN_MIN, "PM_Change", "pre"}, K{CLOSE_MIN, CH_END, "AH_Change", "after"}}) {
    int mn = 1 << 30, mx = -1;
    double last = std::nan("");
    for(auto &x : *bars) if(today(x) && x.minute >= k.lo && x.minute < k.hi) { mn = std::min(mn, x.minute); mx = std::max(mx, x.minute); last = x.c; }
    if(mx < 0) continue;
    opt move = f(r, k.key), base = std::string(k.label) == "pre" ? pre_base : after_base;
    if(!move && base && *base) { double m = last / *base - 1; if(m == m) move = m; }
    out.push_back({mn, mx + 5, move, k.label});
  }
  return out;
}

std::string fmt_time(int64_t t, const char *fmt) {
  struct tm lt = sip::local(t);
  char b[64];
  strftime(b, sizeof(b), fmt, &lt);
  return b;
}
std::string day_long(int d) { return sip::day_text(d) + ", " + std::to_string(d / 10000); }
int session_date(const std::vector<Row> &rows, const Clock &c) {
  for(auto &r : rows) {
    std::string d = str(r, "Session_Day");
    if(d.size() >= 10) return std::atoi((d.substr(0, 4) + d.substr(5, 2) + d.substr(8, 2)).c_str());
  }
  return c.day;
}
std::string rank_of(const Row &r) { return (r.contains("DT_Rank") ? py_str_of(get(r, "DT_Rank")) : "") + "."; }

void timeline_heading(Fig &F, Axes &ax, const std::string &title, const Clock &c, const std::string &note) {
  double y = ax.ax_y(1) + F.pt(27);
  F.text(ax.ax_x(0), y, title, Font{11.5, true}, color(C_INK), "left", "bottom");
  int64_t t = (int64_t)std::floor(c.now_s);
  std::string hour = fmt_time(t, "%I"); if(hour[0] == '0') hour = hour.substr(1);
  std::string stamp = "Data as of " + hour + fmt_time(t, ":%M %p") + " ET, " + sip::day_text(c.day);
  F.text(ax.ax_x(1), y, stamp, Font{9, true}, color(C_INK), "right", "bottom");
  F.text(ax.ax_x(0), ax.ax_y(1) + F.pt(3), note, Font{7.5}, color(C_MUTED), "left", "bottom", 3, 1.3);
}

void timeline_axis(Fig &F, Axes &ax, const std::vector<std::pair<double, std::string>> &ticks) {
  F.line({{ax.ax_x(0), ax.ax_y(0)}, {ax.ax_x(1), ax.ax_y(0)}}, 0.8, color("#000000"), 2.5, {}, "projecting", false);
  for(auto &t : ticks) {
    F.line({{ax.X(t.first), ax.ax_y(0)}, {ax.X(t.first), ax.ax_y(0) - F.pt(3.5)}}, 0.8, color("#000000"), 2.6, {}, "butt", false);
    F.text(ax.X(t.first), ax.ax_y(0) - F.pt(7), t.second, Font{6.5}, color("#000000"), "center", "top");
  }
}

void row_bar(Fig &F, Axes &ax, double a, double b, double y, double lw, RGBA c, double z) {
  F.line({{ax.X(a), ax.Y(y)}, {ax.X(b), ax.Y(y)}}, lw, c, z, {}, "butt", false);
}

std::string clock_tick(int t) {
  char b[16];
  snprintf(b, sizeof(b), "%d:%02d%s", (t % 1440 / 60 - 1 + 12) % 12 + 1, t % 60, t % 1440 < 720 ? "a" : "p");
  return b;
}

using Levels = std::vector<std::tuple<std::string, double, double>>;

// one timeline row's buy / sell labels and arrows (the start price and Target 1: no add level)
void buy_sell_labels(Fig &F, Axes &ax, const Row &r, double y, double half_row, double lo, double hi, opt now, double sep,
                     double clear, double floor, bool clamp, Levels *levels, bool &none, TimelineInfo *info) {
  sip::pages::BuySell bs = sip::pages::buy_sell_windows(r);
  double ba = 0, bb = 0, sa = 0, sb = 0;
  bool hb = false, hs = false;
  std::string p = sip::ext_prefix(str(r, "Session_Phase"));
  if(!p.empty()) {
    hb = session_window(get(r, p + "_Buy_Window_Min"), lo, hi, ba, bb);
    hs = session_window(get(r, p + "_Sell_Window_Min"), lo, hi, sa, sb);
  } else {
    double e0, e1, p0, p1, b0, b1;
    bool e = sip::pages::rng(r, "Entry_Window_Min", e0, e1), pk = sip::pages::rng(r, "Peak_Window_Min", p0, p1),
         bo = sip::pages::rng(r, "Bounce_Window_Min", b0, b1);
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
    label_arrow(F, ax.X(x), ax.Y(y - 0.40), ax.X(*l.c), ax.Y(y - half_row), text, color(l.col), info);
  }
  none = !bc && !sc;
}

struct Click { std::string ticker; int y = 0; Levels levels; std::optional<std::tuple<double, double, double, double>> scale; };

// the click map: PNG pixels of each row's band and levels (x from the left, y from the top of the saved PNG)
bool write_click_map(const std::string &json_path, const std::string &path, const std::string &phase, Axes &ax,
                     const Box &crop, const std::vector<Click> &clicks, bool with_scale) {
  if(json_path.empty()) return true;
  auto px = [&](double x, double y) {
    return std::pair<double, double>{sip::pyround(ax.X(x) - crop.x0, 1), sip::pyround(crop.y1 - ax.Y(y), 1)};
  };
  json rowsj = json::array();
  for(auto &ck : clicks) {
    json lv = json::array();
    for(auto &l : ck.levels) lv.push_back({{"name", std::get<0>(l)}, {"price", std::get<1>(l)}, {"x", px(std::get<2>(l), ck.y).first}});
    json o = {{"ticker", ck.ticker}, {"y0", px(0, ck.y + 0.45).second}, {"y1", px(0, ck.y - 0.45).second}, {"scale", nullptr}};
    if(with_scale && ck.scale) {
      auto [x0, p0, x1, p1] = *ck.scale;
      o["scale"] = {{"x0", px(x0, ck.y).first}, {"p0", p0}, {"x1", px(x1, ck.y).first}, {"p1", p1}};
    }
    o["levels"] = lv;
    rowsj.push_back(o);
  }
  std::string name = path.substr(path.rfind('/') + 1);
  json cm = {{"version", 1}, {"png", name}, {"phase", phase}, {"width", (int)std::lround(crop.w())},
             {"height", (int)std::lround(crop.h())}, {"rows", rowsj}};
  std::error_code ec;
  std::filesystem::create_directories(std::filesystem::path(json_path).parent_path(), ec);
  return sip::write_file(json_path, cm.dump(1) + "\n");
}

void saved(TimelineInfo *info, const Box &crop) {
  if(info) { info->width = (int)std::lround(crop.w()); info->height = (int)std::lround(crop.h()); }
}

}  // namespace

bool summary_timeline(const std::vector<Row> &rows, const sip::Pool *P, const std::string &path, const Clock &c, double dpi,
                      TimelineInfo *info) {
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
    if(info) info->tickers.insert(info->tickers.begin(), str(r, "Ticker"));
    std::string trend = truthy(r, "Intraday_Trend") ? py_str_of(get(r, "Intraday_Trend")) : "Sideways";
    row_bar(F, ax, CH_START, CH_END, y, ROW_PT, color("#eeeeea"), 1);
    std::vector<Span> spans = extended_spans(r, P ? P->bars_of(r) : nullptr, c);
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
      if(info) info->span_bars++;
      if(s.move) {
        std::string text = s.label + " " + sip::pct(*s.move, 1, true);
        double wide = text_width(text, xspan, 6.5, true) + 8;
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
      if(session_window(get(r, L.key), OPEN_MIN, CLOSE_MIN, a, b)) {
        row_bar(F, ax, a, std::max(b, a + 3), y + L.lane * lane_step, LANE_PT, color(L.col), 2);
        if(info) info->window_bars++;
      }
    }
    bool none;
    buy_sell_labels(F, ax, r, y, half_row, OPEN_MIN, CLOSE_MIN, now, LABEL_MIN_SEP, NOW_CLEAR, OPEN_MIN - 15, false, nullptr, none, info);
    F.dot(ax.X(*now), ax.Y(y), std::sqrt(40.0), color(trend_color(trend)), color("white"), 1.5, 4);
    F.text(ax.X(CH_START - 78), ax.Y(y), rank_of(r), Font{8}, color(C_INK), "right", "center");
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
  std::string title = "Day trade top " + std::to_string(n) + " - " + day_long(session_date(rows, c));
  if(info) info->title = title;
  timeline_heading(F, ax, title, c,
                   "Buy and sell in the regular session only (9:30a-4p): buy the dip in the entry (low) window, sell the first high "
                   "after it (the peak, or the bounce for a gap-and-fade).\nPre-market / after hours bars are context only. The dot "
                   "is the price now, coloured by intraday trend.");
  legend_and_notes(F, ax, {{C_UP, "pre-market / after hours: up"}, {C_DOWN, "pre-market / after hours: down"},
                           {C_ENTRY, "entry (low) = buy"}, {C_PEAK, "peak (session high)"}, {C_BOUNCE, "bounce (2nd high)"},
                           {trend_color("Bullish"), "now: trend up", true}, {trend_color("Bearish"), "now: trend down", true},
                           {trend_color("Sideways"), "now: sideways (gray)", true}}, 4, WINDOW_NOTE, info);
  Box crop;
  if(!F.save(path, &crop)) return false;
  saved(info, crop);
  return true;
}

bool session_timeline(const std::vector<Row> &rows, const std::string &path, const std::string &json_path, const Clock &c,
                      const std::string &phase, double dpi, TimelineInfo *info) {
  if(rows.empty() || (phase != "pre" && phase != "regular" && phase != "post")) return false;
  struct Spec { double lo, hi; std::string title, move, note; };
  Spec sp = phase == "pre" ? Spec{240, 570, "Pre-market top", "PM_Change",
    "Pre-market (4:00-9:30a): buy the dip in the usual pre-market low window, sell into the high that usually follows it.\n"
    "Thin trading: limit orders only. Levels and times come from each stock's own pre-market bars."}
    : phase == "post" ? Spec{960, 1200, "After-hours top", "AH_Change",
    "After hours (4p-8p): buy the dip in the usual after-hours low window, sell into the high that usually follows it.\n"
    "Thin trading: limit orders only. Levels and times come from each stock's own after-hours bars."}
    : Spec{570, 960, "Day top", "Change",
    "Regular session (9:30a-4p): buy the dip in the entry (low) window, sell the first high after it (the peak, or the bounce "
    "for a gap-and-fade).\nThe dot is the price now, coloured by intraday trend."};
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
    if(info) info->tickers.insert(info->tickers.begin(), str(r, "Ticker"));
    std::string trend = truthy(r, "Intraday_Trend") ? py_str_of(get(r, "Intraday_Trend")) : "Sideways";
    row_bar(F, ax, lo, hi, y, ROW_PT, color("#eeeeea"), 1);
    for(auto &L : lanes) {
      double a, b;
      if(session_window(get(r, L.key), lo, hi, a, b)) {
        row_bar(F, ax, a, std::max(b, a + 3 * k), y + L.lane * lane_step, LANE_PT, color(L.col), 2);
        if(info) info->window_bars++;
      }
    }
    Click ck; ck.ticker = str(r, "Ticker"); ck.y = y;
    bool none;
    buy_sell_labels(F, ax, r, y, half_row, lo, hi, in_session ? opt(now_min) : std::nullopt, sep, clear, lo, true, &ck.levels, none, info);
    clicks.push_back(ck);
    if(none) {
      std::string text = "no learned window: trade the levels only";
      double half = text_width(text, xspan, 6.5, false, true) / 2, x = (lo + hi) / 2;
      std::string ha = "center";
      if(in_session && std::fabs(now_min - x) < half + pad) {
        if(hi - now_min - pad >= 2 * half || now_min - lo < hi - now_min) { x = now_min + pad; ha = "left"; }
        else { x = now_min - pad; ha = "right"; }
      }
      F.text(ax.X(x), ax.Y(y), text, Font{6.5, false, true}, color(C_MUTED), ha, "center", 3, 1.2, 0, LABEL_PAD * 6.5);
    }
    if(in_session) F.dot(ax.X(now_min), ax.Y(y), std::sqrt(40.0), color(trend_color(trend)), color("white"), 1.5, 4);
    F.text(ax.X(lo - 0.081 * (hi - lo)), ax.Y(y), rank_of(r), Font{8}, color(C_INK), "right", "center");
    F.text(ax.X(lo - 0.075 * (hi - lo)), ax.Y(y), str(r, "Ticker"), Font{8}, color(C_INK), "left", "center");
    opt mv = f(r, sp.move);
    std::string right = (mv ? sip::pct(*mv, 1, true) + "  " : "") + (truthy(r, "Entry_State") ? py_str_of(get(r, "Entry_State")) : "");
    F.text(ax.X(hi + 0.03 * (hi - lo)), ax.Y(y), right, Font{7}, color(C_MUTED), "left", "center");
  }
  Box clip = ax.box();
  if(in_session) F.line({{ax.X(now_min), ax.ax_y(0)}, {ax.X(now_min), ax.ax_y(1)}}, 0.8, color(C_INK), 0, {}, "projecting", true, &clip);
  int step = hi - lo <= 400 ? 30 : 60, ilo = (int)lo, ihi = (int)hi;
  std::vector<int> tk;
  for(int t = ilo - ilo % step + (ilo % step ? step : 0); t <= ihi; t += step) tk.push_back(t);
  if(std::find(tk.begin(), tk.end(), ilo) == tk.end()) tk.insert(tk.begin(), ilo);
  std::vector<std::pair<double, std::string>> ticks;
  for(int t : tk) ticks.push_back({(double)t, clock_tick(t)});
  timeline_axis(F, ax, ticks);
  std::string title = sp.title + " " + std::to_string(n) + " - " + day_long(session_date(rows, c));
  if(info) info->title = title;
  timeline_heading(F, ax, title, c, sp.note);
  std::vector<LegendEntry> h;
  if(phase == "regular") h = {{C_ENTRY, "entry (low) = buy"}, {C_PEAK, "peak (session high)"}, {C_BOUNCE, "bounce (2nd high)"}};
  else h = {{C_ENTRY, "session low = buy"}, {C_PEAK, "high after the low = sell"}};
  h.push_back({trend_color("Bullish"), "now: trend up", true});
  h.push_back({trend_color("Bearish"), "now: trend down", true});
  h.push_back({trend_color("Sideways"), "now: sideways (gray)", true});
  legend_and_notes(F, ax, h, phase == "regular" ? 3 : 5, WINDOW_NOTE, info);
  Box crop;
  if(!F.save(path, &crop)) return false;
  saved(info, crop);
  return write_click_map(json_path, path, phase, ax, crop, clicks, false);
}

std::vector<Row> night_chart_rows(const std::vector<Row> &rows, const std::vector<json> &history) {
  std::vector<Row> out;
  auto pxv = [](const json &v) -> std::string {          // a level as the night list prints it
    opt x = f(v);
    if(!x) return "";
    return fmtf(*x, *x < 1 ? 4 : 2);
  };
  for(auto &r : rows) {
    std::string t = str(r, "Ticker");
    std::vector<double> moves;
    for(auto &h : history) {
      if(!h.is_object() || !h.contains("quotes") || !h["quotes"].is_object() || !h["quotes"].contains(t)) continue;
      const json &p = h["quotes"][t];
      if(p.is_object() && truthy(get(p, "q")) && truthy(get(p, "base"))) {
        opt q = f(p["q"]), b = f(p["base"]);
        if(q && b && *b) moves.push_back(*q / *b - 1);
      }
    }
    double drift = moves.size() > 1 ? moves.back() - moves.front() : (moves.empty() ? 0.0 : moves.back());
    std::string levels;
    for(const char *k : {"Buy_Start", "Sell_Target_1"}) { std::string x = pxv(get(r, k)); if(!x.empty()) levels += (levels.empty() ? "" : " > ") + x; }
    std::string stop = pxv(get(r, "Stop_Exit"));
    if(!stop.empty()) levels += (levels.empty() ? "" : ", ") + std::string("stop ") + stop;
    Row o = Row::object();
    o["Ticker"] = t;
    o["DT_Rank"] = get(r, "DT_Rank");
    o["Session_Day"] = get(r, "Session_Day");
    o["Session_Move"] = moves.empty() ? get(r, "Session_Move") : json(moves.back());
    o["Entry_State"] = levels;
    o["Intraday_Trend"] = drift > 0.005 ? "Bullish" : drift < -0.005 ? "Bearish" : "Sideways";
    for(const char *k : {"Buy_Start", "Stop_Exit", "Sell_Target_1", "Night_Last"}) o[k] = get(r, k);
    out.push_back(o);
  }
  return out;
}

bool night_timeline(const std::vector<Row> &rows, const std::string &path, const std::string &json_path, const Clock &c,
                    double dpi, TimelineInfo *info) {
  if(rows.empty()) return false;
  double lo = 20 * 60, hi = 28 * 60;
  double k = (hi - lo) / (CH_END - CH_START), sep = LABEL_MIN_SEP * k * 1.6;
  int n = (int)rows.size();
  auto [height, bottom, top] = timeline_frame(n);
  Fig F(9.6, height, dpi);
  Axes ax(F, 0.1, bottom, 0.97, top);
  ax.xmin = lo - 0.117 * (hi - lo); ax.xmax = hi + 0.16 * (hi - lo); ax.ymin = -0.95; ax.ymax = n - 0.4;
  double unit_pt = height * (top - bottom) * 72 / (ax.ymax - ax.ymin);
  double half_row = ROW_PT / 2 / unit_pt;
  struct Lv { const char *key, *word, *col; };
  const Lv LEVELS[] = {{"Stop_Exit", "stop", C_CHASE}, {"Buy_Start", "buy", C_ENTRY}, {"Sell_Target_1", "T1", C_PEAK}};
  std::vector<Click> clicks;
  int ladders = 0;
  int now_min = c.minute;
  if(now_min < lo) now_min += 24 * 60;
  bool in_session = lo <= now_min && now_min <= hi;
  for(int y = 0; y < n; y++) {
    const Row &r = rows[(size_t)(n - 1 - y)];
    if(info) info->tickers.insert(info->tickers.begin(), str(r, "Ticker"));
    std::string trend = truthy(r, "Intraday_Trend") ? py_str_of(get(r, "Intraday_Trend")) : "Sideways";
    row_bar(F, ax, lo, hi, y, ROW_PT, color("#eeeeea"), 1);
    std::vector<std::pair<double, int>> lv;
    bool all = true;
    for(int i = 0; i < 3; i++) { opt p = f(r, LEVELS[i].key); if(!p) { all = false; break; } lv.push_back({*p, i}); }
    opt last = f(r, "Night_Last");
    bool drawn = false;
    Click ck; ck.ticker = str(r, "Ticker"); ck.y = y;
    if(all) {
      double p_lo = lv[0].first, p_hi = lv[0].first;
      for(auto &x : lv) { p_lo = std::min(p_lo, x.first); p_hi = std::max(p_hi, x.first); }
      if(last) { p_lo = std::min(p_lo, *last); p_hi = std::max(p_hi, *last); }
      if(p_hi > p_lo) {
        drawn = true;
        ladders++;
        double margin = 0.08 * (hi - lo);
        auto x_of = [&](double p) { return lo + margin + (p - p_lo) / (p_hi - p_lo) * (hi - lo - 2 * margin); };
        std::vector<double> xs;
        for(auto &x : lv) xs.push_back(x_of(x.first));
        double xmn = *std::min_element(xs.begin(), xs.end()), xmx = *std::max_element(xs.begin(), xs.end());
        F.line({{ax.X(xmn), ax.Y(y)}, {ax.X(xmx), ax.Y(y)}}, 2, color("#c9c8c2"), 2, {}, "butt", false);
        std::vector<size_t> order = {0, 1, 2};
        std::stable_sort(order.begin(), order.end(), [&](size_t a, size_t b) { return xs[a] < xs[b]; });
        std::vector<double> lx;
        for(size_t i : order) lx.push_back(xs[i]);
        for(size_t j = 1; j < lx.size(); j++) lx[j] = std::max(lx[j], lx[j - 1] + sep);
        double over = lx.back() - (hi - sep / 2.5);
        if(over > 0) for(auto &x : lx) x -= over;
        for(int j = (int)lx.size() - 2; j >= 0; j--) lx[(size_t)j] = std::min(lx[(size_t)j], lx[(size_t)j + 1] - sep);
        for(size_t j = 0; j < order.size(); j++) {
          size_t i = order[j];
          const Lv &L = LEVELS[lv[i].second];
          F.line({{ax.X(xs[i]), ax.Y(y - half_row)}, {ax.X(xs[i]), ax.Y(y + half_row)}}, 2.2, color(L.col), 3, {}, "butt", false);
          label_arrow(F, ax.X(lx[j]), ax.Y(y - 0.40), ax.X(xs[i]), ax.Y(y - half_row), std::string(L.word) + "\n" + fmtf(lv[i].first, 2),
                      color(L.col), info);
        }
        for(size_t i = 0; i < 3; i++) ck.levels.push_back({LEVELS[lv[i].second].word, lv[i].first, xs[i]});
        if(last) F.dot(ax.X(x_of(*last)), ax.Y(y), std::sqrt(40.0), color(trend_color(trend)), color("white"), 1.5, 4);
        ck.scale = std::make_tuple(x_of(p_lo), p_lo, x_of(p_hi), p_hi);
      }
    }
    if(!drawn) {
      std::string text = "no learned window: trade the levels only";
      F.text(ax.X((lo + hi) / 2), ax.Y(y), text, Font{6.5, false, true}, color(C_MUTED), "center", "center", 3, 1.2, 0, LABEL_PAD * 6.5);
      if(in_session) F.dot(ax.X(now_min), ax.Y(y), std::sqrt(40.0), color(trend_color(trend)), color("white"), 1.5, 4);
    }
    clicks.push_back(ck);
    F.text(ax.X(lo - 0.081 * (hi - lo)), ax.Y(y), rank_of(r), Font{8}, color(C_INK), "right", "center");
    F.text(ax.X(lo - 0.075 * (hi - lo)), ax.Y(y), str(r, "Ticker"), Font{8}, color(C_INK), "left", "center");
    opt mv = f(r, "Session_Move");
    std::string right = (mv ? sip::pct(*mv, 1, true) + "  " : "") + (truthy(r, "Entry_State") ? py_str_of(get(r, "Entry_State")) : "");
    F.text(ax.X(hi + 0.03 * (hi - lo)), ax.Y(y), right, Font{7}, color(C_MUTED), "left", "center");
  }
  if(info) info->ladders = ladders;
  Box clip = ax.box();
  if(in_session && !ladders) F.line({{ax.X(now_min), ax.ax_y(0)}, {ax.X(now_min), ax.ax_y(1)}}, 0.8, color(C_INK), 0, {}, "projecting", true, &clip);
  if(!ladders) {
    std::vector<std::pair<double, std::string>> ticks;
    for(int t = (int)lo; t <= (int)hi; t += 60) ticks.push_back({(double)t, clock_tick(t)});
    timeline_axis(F, ax, ticks);
  }
  std::string title = "Overnight top " + std::to_string(n) + " - " + day_long(session_date(rows, c));
  if(info) info->title = title;
  timeline_heading(F, ax, title, c, NIGHT_NOTE);
  std::vector<LegendEntry> h;
  if(ladders) h = {{C_CHASE, "stop"}, {C_ENTRY, "buy"}, {C_PEAK, "Target 1"}};
  else h = {{C_ENTRY, "session low = buy"}, {C_PEAK, "high after the low = sell"}};
  h.push_back({trend_color("Bullish"), "now: trend up", true});
  h.push_back({trend_color("Bearish"), "now: trend down", true});
  h.push_back({trend_color("Sideways"), "now: sideways (gray)", true});
  legend_and_notes(F, ax, h, 5, ladders ? NIGHT_LADDER_NOTE : "", info);
  Box crop;
  if(!F.save(path, &crop)) return false;
  saved(info, crop);
  return write_click_map(json_path, path, "night", ax, crop, clicks, true);
}

std::string summary_chart_name(const std::string &phase) {
  return phase.empty() ? "sip_daytrade_summary.png" : "sip_daytrade_summary_" + phase + ".png";
}

bool write_summary_chart(const std::string &data_root, const std::vector<Row> &rows, const sip::Pool *P, const Clock &c,
                         const std::string &stamp, const std::string &phase, const DrawOptions &opt, DrawResult &out,
                         TimelineInfo *info) {
  if(rows.empty()) return false;
  const std::string rel = "screeners/sip/reports/charts/", arel = "screeners/sip/reports/archive/charts/";
  std::string name = summary_chart_name(phase), stem = name.substr(0, name.size() - 4);
  std::string png = data_root + "/" + rel + name;
  std::string json_rel = opt.click_map ? "var/internal/" + rel + stem + ".json" : "";
  std::error_code ec;
  std::filesystem::create_directories(charts_dir(data_root), ec);
  bool ok = false;
  try {
    if(phase.empty()) ok = summary_timeline(rows, P, png, c, opt.dpi, info);
    else if(phase == "night") ok = night_timeline(rows, png, json_rel.empty() ? "" : data_root + "/" + json_rel, c, opt.dpi, info);
    else ok = session_timeline(rows, png, json_rel.empty() ? "" : data_root + "/" + json_rel, c, phase, opt.dpi, info);
  } catch(const std::exception &) { ok = false; }
  if(!ok) { out.failed++; return false; }
  out.files.push_back(rel + name);
  if(!phase.empty() && !json_rel.empty()) out.files.push_back(json_rel);
  if(opt.archive && !stamp.empty()) {
    std::filesystem::create_directories(archive_charts_dir(data_root), ec);
    std::string arc = arel + stem + "_" + stamp + ".png";
    std::error_code ec2;
    std::filesystem::copy_file(png, data_root + "/" + arc, std::filesystem::copy_options::overwrite_existing, ec2);
    if(!ec2) out.files.push_back(arc);
  }
  return true;
}

}  // namespace osa::charts
