// SPDX-License-Identifier: GPL-3.0-or-later
// The TAM report charts: the old OSA cpp/osa_tam_report/tam_chart.h ported unchanged (CHANGELOG A218) onto osa_prod's copy of
// the old OSA's figure code (cpp/src/charts/chart_plot.h = osa_sip_run/sip_run_plot.h): the five panel trend chart and
// the options positioning chart, the same figure sizes, colors, line widths and texts. NOTICE: Rules based estimate
// from public market data. It is not financial advice.
#include "tam_chart.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <sstream>
#include <tuple>

#include "chart_plot.h"
#include "hold_py.h"
#include "hold_time.h"

namespace osa::tamr::chart {

namespace charts = osa::charts;

namespace {

double median_of(Col v) {
  if(v.empty()) return NAN;
  std::sort(v.begin(), v.end());
  size_t k = v.size() / 2;
  return v.size() % 2 ? v[k] : (v[k - 1] + v[k]) / 2;
}

using charts::Box;
using charts::Fig;
using charts::Font;
using charts::RGBA;
inline RGBA col(const char *hex, double a = 1) { return charts::color(hex, a); }
const char *CHART_DISCLAIMER = "Rules based estimate - not financial advice";

// MaxNLocator(nbins, integer=True) with its default steps [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10] (the time axis)
inline std::vector<double> int_ticks(double vmin, double vmax, int nbins) {
  double dv = vmax - vmin;
  if(dv <= 0) return {vmin};
  double scale = std::pow(10, std::floor(std::log10(dv / nbins)));
  const double base[] = {1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10};
  std::vector<double> steps;
  for(double m : {0.1, 1.0, 10.0}) for(double b : base) { double st = b * m * scale; if(st >= 1 && std::floor(st) == st) steps.push_back(st); }
  std::sort(steps.begin(), steps.end());
  steps.erase(std::unique(steps.begin(), steps.end()), steps.end());
  double raw = dv / nbins;
  size_t istep = steps.size() - 1;
  for(size_t i = 0; i < steps.size(); i++) if(steps[i] >= raw) { istep = i; break; }
  std::vector<double> ticks;
  for(size_t i = istep + 1; i-- > 0;) {
    double st = steps[i];
    ticks.clear();
    for(double k = std::floor(vmin / st); k * st <= vmax + st; k++) ticks.push_back(k * st);
    int in = 0;
    for(double t : ticks) if(t >= vmin && t <= vmax) in++;
    if(in >= 2) break;
  }
  return ticks;
}



// textwrap.fill(text, width, subsequent_indent)
inline std::string wrap(const std::string &text, size_t width, const std::string &indent = "") {
  std::vector<std::string> words;
  { std::istringstream in(text); std::string w; while(in >> w) words.push_back(w); }
  std::string out, line;
  bool first = true;
  for(auto &w : words) {
    std::string pre = first ? "" : indent;
    if(line.empty()) line = pre + w;
    else if(line.size() + 1 + w.size() <= width) line += " " + w;
    else { out += (out.empty() ? "" : "\n") + line; first = false; line = indent + w; }
  }
  if(!line.empty()) out += (out.empty() ? "" : "\n") + line;
  return out;
}

// one panel: the axes, its data limits and the drawing helpers in data coordinates
struct Panel {
  Fig &fig;
  charts::Axes ax;
  std::vector<std::tuple<std::string, std::string, RGBA, std::string, double>> legend;   // (kind line|dot|patch, label, color, style, width)
  double dmin = INFINITY, dmax = -INFINITY;
  Panel(Fig &f, double l, double b, double r, double t) : fig(f), ax(f, l, b, r, t) {}
  Box box() const { return ax.box(); }
  void see(double y) { if(std::isfinite(y)) { dmin = std::min(dmin, y); dmax = std::max(dmax, y); } }
  void autoscale() {                                       // the 5% margins
    if(!(dmax >= dmin)) { ax.ymin = 0; ax.ymax = 1; return; }
    double d = dmax - dmin;
    if(d == 0) d = std::fabs(dmax) * 0.1 + 1;
    ax.ymin = dmin - 0.05 * d; ax.ymax = dmax + 0.05 * d;
  }
  void plot(const std::vector<double> &x, const std::vector<double> &y, RGBA c, double lw, const std::string &style = "-", double z = 2) {
    std::vector<std::pair<double, double>> p;
    for(size_t i = 0; i < x.size(); i++) p.push_back({ax.X(x[i]), ax.Y(y[i])});
    Box b = box();
    fig.line(p, lw, c, z, charts::dashes(style, lw), style == "-" ? "projecting" : "butt", true, &b);
  }
  void hline(double y, double x0, double x1, RGBA c, double lw, const std::string &style = "-", double z = 2) {
    plot({x0, x1}, {y, y}, c, lw, style, z);
  }
  void axhline(double y, RGBA c, double lw, const std::string &style = "-") { hline(y, ax.xmin, ax.xmax, c, lw, style, 2); }
  void axvline(double x, RGBA c, double lw, const std::string &style = "-", double z = 2) {
    std::vector<std::pair<double, double>> p = {{ax.X(x), box().y0}, {ax.X(x), box().y1}};
    Box b = box();
    fig.line(p, lw, c, z, charts::dashes(style, lw), "butt", true, &b);
  }
  void vspan(double x0, double x1, RGBA c, double z = 0) {
    Box r; r.add(ax.X(x0), box().y0); r.add(ax.X(x1), box().y1);
    Box b = box();
    fig.rect(r, c, z, &b);
  }
  void bar(double x, double y0, double y1, double width, RGBA c, double z = 1.5) {
    if(!std::isfinite(y1) || !std::isfinite(y0)) return;
    Box r; r.add(ax.X(x - width / 2), ax.Y(std::min(y0, y1))); r.add(ax.X(x + width / 2), ax.Y(std::max(y0, y1)));
    Box b = box();
    fig.rect(r, c, z, &b);
  }
  void dot(double x, double y, double s, RGBA c, double z = 4) {
    if(!std::isfinite(y)) return;
    fig.dot(ax.X(x), ax.Y(y), std::sqrt(s), c, c, 1.0, z);
  }
  void fill(const std::vector<double> &x, const std::vector<double> &lo, const std::vector<double> &hi, RGBA c, double z = 1) {
    std::vector<std::pair<double, double>> p;
    for(size_t i = 0; i < x.size(); i++) p.push_back({ax.X(x[i]), ax.Y(hi[i])});
    for(size_t i = x.size(); i-- > 0;) p.push_back({ax.X(x[i]), ax.Y(lo[i])});
    Box b = box();
    double H = fig.H();
    fig.add(z, [=](cairo_t *cr) {
      cairo_save(cr);
      cairo_rectangle(cr, b.x0, H - b.y1, b.w(), b.h());
      cairo_clip(cr);
      for(size_t i = 0; i < p.size(); i++) { if(i) cairo_line_to(cr, p[i].first, H - p[i].second); else cairo_move_to(cr, p[i].first, H - p[i].second); }
      cairo_close_path(cr);
      cairo_set_source_rgba(cr, c.r, c.g, c.b, c.a);
      cairo_fill(cr);
      cairo_restore(cr);
    }, Box());
  }
  // the frame: grid, the left and bottom spines, the y ticks (MaxNLocator auto) and their labels
  void frame(bool xlabels, const std::function<std::string(double)> &xlabel = nullptr, const std::string &ylabel = "", int xbins = 12) {
    Box b = box();
    double tick_space = std::floor(fig.pt(0) + (b.h() * 72.0 / fig.dpi) / (10 * 2));
    int nbins = (int)std::max(1.0, std::min(9.0, tick_space));
    auto yt = charts::max_n_ticks(ax.ymin, ax.ymax, nbins);
    std::vector<double> ys;
    for(double t : yt) if(t >= ax.ymin - 1e-12 && t <= ax.ymax + 1e-12) ys.push_back(t);
    auto labels = charts::scalar_labels(ys);
    double maxw = 0;
    for(auto &l : labels) maxw = std::max(maxw, fig.measure(l, Font{10}).w);
    for(size_t i = 0; i < ys.size(); i++) {
      double y = ax.Y(ys[i]);
      fig.line({{b.x0, y}, {b.x1, y}}, 0.6, col(GRID), 0.5, {}, "butt", false);
      fig.line({{b.x0 - fig.pt(3.5), y}, {b.x0, y}}, 0.8, col(INK), 2.5, {}, "butt", false);
      fig.text(b.x0 - fig.pt(3.5 + 3.5), y, labels[i], Font{10}, col(INK), "right", "center", 2.5);
    }
    // x ticks: MaxNLocator(nbins, integer) over the limits
    auto xt = xbins > 0 ? int_ticks(ax.xmin, ax.xmax, xbins) : std::vector<double>{};
    for(double t : xt) {
      if(t < ax.xmin || t > ax.xmax || std::floor(t) != t) continue;
      double x = ax.X(t);
      fig.line({{x, b.y0}, {x, b.y1}}, 0.6, col(GRID), 0.5, {}, "butt", false);
      fig.line({{x, b.y0 - fig.pt(3.5)}, {x, b.y0}}, 0.8, col(INK), 2.5, {}, "butt", false);
      if(xlabels && xlabel) {
        std::string s = xlabel(t);
        if(!s.empty()) fig.text(x, b.y0 - fig.pt(3.5 + 3.5), s, Font{8}, col(INK), "center", "top", 2.5);
      }
    }
    fig.line({{b.x0, b.y0}, {b.x0, b.y1}}, 0.8, col(INK), 2.5, {}, "projecting", false);
    fig.line({{b.x0, b.y0}, {b.x1, b.y0}}, 0.8, col(INK), 2.5, {}, "projecting", false);
    if(!ylabel.empty()) {
      auto tl = fig.measure(ylabel, Font{10});
      fig.text(b.x0 - fig.pt(7 + 4) - maxw - tl.h / 2, (b.y0 + b.y1) / 2, ylabel, Font{10}, col(INK), "center", "center", 2.5, 1.2, 90);
    }
  }
  void title(const std::string &t, double pad_pt = 6) {
    Box b = box();
    fig.text(b.x0, b.y1 + fig.pt(pad_pt), t, Font{10}, col(INK), "left", "bottom", 3, 1.2);
  }
  // a legend row block anchored at (x, y) display pixels: 'lower left' (grows right and up) or 'lower right'
  void draw_legend(double x, double y, bool right, int ncol, double fs = 8) {
    if(legend.empty()) return;
    double hl = fig.pt(1.8 * fs), hp = fig.pt(0.8 * fs * 0.5), cs = fig.pt(1.2 * fs), rowh = fig.pt(fs * 1.55);
    size_t n = legend.size();
    if((size_t)ncol > n) ncol = (int)n;
    int rows = (int)((n + ncol - 1) / ncol);
    // matplotlib fills the columns top to bottom: the first n % ncol columns get one more entry
    std::vector<size_t> colof(n), rowof(n);
    {
      size_t per = n / (size_t)ncol, extra = n % (size_t)ncol, i = 0;
      for(size_t c = 0; c < (size_t)ncol; c++) for(size_t r = 0; r < per + (c < extra ? 1 : 0); r++, i++) { colof[i] = c; rowof[i] = r; }
    }
    std::vector<double> widths((size_t)ncol, 0);
    for(size_t i = 0; i < n; i++) {
      auto tl = fig.measure(std::get<1>(legend[i]), Font{fs});
      size_t c = colof[i];
      widths[c] = std::max(widths[c], hl + hp + tl.w);
    }
    double total = 0;
    for(double w : widths) total += w;
    total += cs * (ncol - 1);
    double x0 = right ? x - total : x;
    for(size_t i = 0; i < n; i++) {
      size_t c = colof[i], r = rowof[i];
      double cx = x0;
      for(size_t k = 0; k < c; k++) cx += widths[k] + cs;
      double cy = y + (rows - 1 - (int)r) * rowh + rowh / 2;
      auto &[kind, label, color, style, width] = legend[i];
      if(kind == "line") fig.line({{cx, cy}, {cx + hl, cy}}, width, color, 7, charts::dashes(style, width), "butt", false);
      else if(kind == "dot") fig.dot(cx + hl / 2, cy, std::max(4.0, width), color, color, 1, 7);
      else if(kind == "tri") {
        double s = fig.pt(5), H = fig.H();
        fig.add(7, [=](cairo_t *cr) {
          cairo_move_to(cr, cx + hl / 2, H - (cy + s * 0.6)); cairo_line_to(cr, cx + hl / 2 - s * 0.55, H - (cy - s * 0.45));
          cairo_line_to(cr, cx + hl / 2 + s * 0.55, H - (cy - s * 0.45)); cairo_close_path(cr);
          cairo_set_source_rgba(cr, color.r, color.g, color.b, color.a); cairo_fill(cr);
        }, Box());
      } else { Box rr; rr.add(cx, cy - fig.pt(fs * 0.35)); rr.add(cx + hl, cy + fig.pt(fs * 0.35)); fig.rect(rr, color, 7); }
      fig.text(cx + hl + hp, cy, label, Font{fs}, col(INK), "left", "center", 7);
    }
  }
};

inline double finite_or(double v, double d) { return std::isfinite(v) ? v : d; }

// render every item on the whole figure (savefig without bbox_inches)
inline bool save_full(Fig &fig, const std::string &path) {
  int pw = (int)std::lround(fig.W()), ph = (int)std::lround(fig.H());
  cairo_surface_t *s = cairo_image_surface_create(CAIRO_FORMAT_RGB24, pw, ph);
  cairo_t *cr = cairo_create(s);
  cairo_set_source_rgb(cr, 1, 1, 1);
  cairo_paint(cr);
  std::vector<const charts::Item *> order;
  for(auto &it : fig.items) order.push_back(&it);
  std::stable_sort(order.begin(), order.end(), [](const charts::Item *a, const charts::Item *b) { return a->z < b->z; });
  for(auto *it : order) it->draw(cr);
  cairo_destroy(cr);
  std::string tmp = path + ".tmp";
  bool ok = cairo_surface_write_to_png(s, tmp.c_str()) == CAIRO_STATUS_SUCCESS;
  cairo_surface_destroy(s);
  if(ok) ok = std::rename(tmp.c_str(), path.c_str()) == 0;
  return ok;
}

inline std::string fmt2(double v) { return fixed(v, 2); }



// the business days after a 'YYYY-MM-DD' day
inline std::vector<std::string> business_days_after(const std::string &day, int n) {
  std::vector<std::string> out;
  int64_t d = 0;
  if(!hdata::parse_day(day.substr(0, 10), d)) return out;   // 12/04/2026: a bad day left d uninitialized
  while((int)out.size() < n) { d++; if(hdata::weekday_mon0(d) < 5) out.push_back(hdata::day_iso(d) + " 00:00:00"); }
  return out;
}

}  // namespace

bool plot_trend_chart(const TrendInputs &in, const std::string &path) {
  const Bars &B = *in.b; const Analysis &A = *in.a;
  size_t N = B.size(), s0 = N > (size_t)in.plot_bars ? N - (size_t)in.plot_bars : 0;
  size_t n = N - s0;
  auto sl = [&](const Col &c) { return Col(c.begin() + (long)s0, c.end()); };
  std::vector<double> x(n);
  for(size_t i = 0; i < n; i++) x[i] = (double)i;
  std::vector<std::string> idx(B.index.begin() + (long)s0, B.index.end());

  Fig fig(15, 17, 110);
  int pad = in.future_bars + std::max((int)(n * 0.12), 10);
  double x_end = (double)n - 1 + pad;
  // the layout: five panels with height ratios 4.2 / 1.4 / 1.2 / 1.2 / 1.2 under the title block
  std::string bar_first = idx.front().substr(0, in.intraday ? 19 : 10), bar_last = idx.back().substr(0, in.intraday ? 19 : 10);
  const J &f = in.f;
  auto fnum = [&](const char *k) { const J &v = jget(f, k); return v.is_number() ? v.get<double>() : NAN; };
  double rem = fnum("Expected_Remaining_Bars");
  std::string duration = std::isfinite(rem) ? "~" + fixed(rem, 0) + " more bars (to " + py_str(f["Expected_End"]) + ")" : "not enough history to project";
  std::string reason = wrap("ACTION: " + py_str(f["Action"]) + " - " + py_str(f["Reason"]), 110, "    ");
  std::string title = in.symbol + " (" + in.interval + " bars)  " + bar_first + "  to  " + bar_last + "  |  Generated: " + in.generated + "\n" + reason + "\n" +
                      py_str(f["Trend"]) + " for " + py_str(f["Trend_Age_Bars"]) + " bars, " + duration;
  if(!in.title_extra.empty()) title += "\n" + wrap(in.title_extra, 110);
  int title_lines = 1 + (int)std::count(title.begin(), title.end(), '\n');
  double W = fig.W(), H = fig.H();
  double top = 1 - (fig.pt(10 * 1.17 * title_lines + 44 + 4) + 4) / H;
  double bottom = 0.012 + fig.pt(8 + 3.5 + 3.5 + 6) / H;
  double left = 78 / W, right = 1 - fig.pt(12) / W;
  double gap = 53 / H;                                          // a panel title and its legend row
  double ratios[5] = {4.2, 1.4, 1.2, 1.2, 1.2}, sum = 9.2;
  double avail = top - bottom - 4 * gap;
  std::vector<Panel> P;
  P.reserve(5);
  double t = top;
  for(int k = 0; k < 5; k++) { double h = avail * ratios[k] / sum; P.emplace_back(fig, left, t - h, right, t); t -= h + gap; }
  for(auto &p : P) { p.ax.xmin = -1; p.ax.xmax = x_end + 1; }
  Panel &ax = P[0], &am = P[1], &ar = P[2], &aa = P[3], &as = P[4];

  // panel 1 limits: every plotted series and the projection, then the levels
  Col close = sl(B.c), sma200 = sl(A.sma200), sma50 = sl(A.sma50), ema20 = sl(A.ema20), ema9 = sl(A.ema9), vwap = sl(A.vwap), psar = sl(A.psar);
  for(auto *c : {&close, &sma200, &sma50, &ema20, &ema9, &vwap, &psar}) for(double v : *c) ax.see(v);
  double proj = fnum("Projected_Price_At_End");
  if(std::isfinite(proj)) ax.see(proj);
  // the implied move cone
  double move = jget(in.options, "Implied_Move").is_number() ? jget(in.options, "Implied_Move").get<double>() : NAN;
  std::string exp = jget(in.options, "Implied_Move_Expiration").is_string() ? jget(in.options, "Implied_Move_Expiration").get<std::string>() : "";
  auto ext = future_bar_index(idx, pad, in.interval, in.intraday);
  std::vector<std::string> extended = idx;
  extended.insert(extended.end(), ext.begin(), ext.end());
  auto search = [&](const std::vector<std::string> &v, const std::string &k) { return (double)(std::lower_bound(v.begin(), v.end(), k) - v.begin()); };
  std::vector<double> cx, clo, chi;
  if(std::isfinite(move) && move > 0 && !exp.empty()) {
    double x_exp = std::max(search(extended, exp + " 00:00:00"), (double)n);
    double a0 = (double)n - 1, a1 = std::min(x_exp, x_end);
    for(int i = 0; i < 40; i++) {
      double xs = a0 + (a1 - a0) * i / 39.0;
      double spread = move * std::sqrt((xs - a0) / std::max(x_exp - a0, 1.0));
      cx.push_back(xs); clo.push_back(fnum("Close") - spread); chi.push_back(fnum("Close") + spread);
      ax.see(fnum("Close") - spread); ax.see(fnum("Close") + spread);
    }
  }
  ax.autoscale();
  // the levels: the limits widen to show every one
  std::vector<std::tuple<std::string, double, std::string, bool>> levels;      // (name, price, color, extra)
  for(int i = 1; i <= 3; i++) levels.push_back({"Sell T" + std::to_string(i), fnum(("Sell_Target_" + std::to_string(i)).c_str()), SELL, false});
  for(int i = 1; i <= 3; i++) levels.push_back({"Buy T" + std::to_string(i), fnum(("Buy_Target_" + std::to_string(i)).c_str()), BUY, false});
  levels.push_back({"Stop", fnum("Stop"), STOP, false});
  for(auto &e : in.levels_extra) levels.push_back({std::get<0>(e), std::get<1>(e), std::get<2>(e), true});
  levels.erase(std::remove_if(levels.begin(), levels.end(), [](auto &l) { return !std::isfinite(std::get<1>(l)); }), levels.end());
  std::stable_sort(levels.begin(), levels.end(), [](auto &a, auto &b) { return std::get<1>(a) < std::get<1>(b); });
  for(auto &l : levels) { ax.ax.ymin = std::min(ax.ax.ymin, std::get<1>(l)); ax.ax.ymax = std::max(ax.ax.ymax, std::get<1>(l)); }

  for(auto &p : P) p.vspan((double)n - 0.5, x_end, col(FUTURE), 0);
  // trend shading (step mid)
  for(size_t i = 0; i < n; i++) {
    const std::string &tr = A.trend[s0 + i];
    if(tr == "Bullish") ax.vspan((double)i - 0.5, (double)i + 0.5, col(BULLISH, 0.07), 0.2);
    else if(tr == "Bearish") ax.vspan((double)i - 0.5, (double)i + 0.5, col(BEARISH, 0.07), 0.2);
  }
  ax.legend.push_back({"patch", "Bullish trend", col(BULLISH, 0.07), "", 0});
  ax.legend.push_back({"patch", "Bearish trend", col(BEARISH, 0.07), "", 0});
  struct S { const Col *c; const char *color; double lw; const char *label; };
  for(auto &s : std::vector<S>{{&close, CLOSE, 1.3, "Close"}, {&sma200, SMA_200, 1.8, "SMA 200"}, {&sma50, SMA_50, 1.6, "SMA 50"},
                               {&ema20, EMA_20, 1.5, "EMA 20"}, {&ema9, EMA_9, 1.2, "EMA 9"}, {&vwap, VWAP_C, 1.7, "VWAP"}}) {
    ax.plot(x, *s.c, col(s.color), s.lw);
    ax.legend.push_back({"line", s.label, col(s.color), "-", s.lw});
  }
  double dotsz = std::min(8.0, std::max(0.5, 3000.0 / std::max<double>((double)n, 1)));
  for(size_t i = 0; i < n; i++) ax.dot(x[i], psar[i], dotsz, col(A.sar_trend[s0 + i] == 1 ? SAR_UP : SAR_DOWN), 4);
  ax.legend.push_back({"dot", "SAR (below price)", col(SAR_UP), "", 5});
  ax.legend.push_back({"dot", "SAR (above price)", col(SAR_DOWN), "", 5});
  if(std::isfinite(proj)) {
    int bars = (int)rem;
    ax.plot({(double)n - 1, (double)n - 1 + bars}, {fnum("Close"), proj}, col(PROJECTION), 2, "--", 3);
    ax.dot((double)n - 1 + bars, proj, 30, col(PROJECTION), 5);
    ax.legend.push_back({"line", "Projected path", col(PROJECTION), "--", 2});
  }
  double ymin = ax.ax.ymin, ymax = ax.ax.ymax, min_gap = (ymax - ymin) * 0.03;
  std::vector<double> label_y;
  for(auto &[name, price, color, extra] : levels) {
    std::string style = name == "Stop" ? ":" : extra ? "-." : "--";
    ax.hline(price, (double)n - 1, x_end, col(color.c_str()), 1.2, style, 2.5);
    double y = (label_y.empty() || price - label_y.back() >= min_gap) ? price : label_y.back() + min_gap;
    label_y.push_back(y);
    fig.text(ax.ax.X(x_end), ax.ax.Y(y), name + " " + fmt2(price) + " ", Font{8}, col(color.c_str()), "right", "center", 3.5, 1.2, 0, 0.8, col(FUTURE));
  }
  // catalysts, the earnings line, the implied move cone
  bool any_cat = false;
  if(in.catalysts && !in.catalysts->rows.empty()) {
    double y_low = ax.ax.ymin;
    double last_x = NAN; int stack = 0;
    std::string lo = idx.front(), hi = business_days_after(idx.back(), 1)[0];
    for(auto &c : in.catalysts->rows) {
      std::string type = py_str(jget(c, "Type")), ts = py_str(jget(c, "Timestamp"));
      if(type == "Earnings (upcoming)" || ts < lo) continue;
      // <= last bar + 1 day
      int64_t dl; hdata::parse_day(idx.back().substr(0, 10), dl);
      std::string limit = hdata::day_iso(dl + 1) + idx.back().substr(10);
      if(ts > limit) continue;
      double xc = std::min(search(idx, ts), (double)n - 1);
      stack = (std::isfinite(last_x) && xc - last_x <= std::max((int)(n / 60), 2)) ? stack + 1 : 0;
      last_x = xc;
      ax.axvline(xc, col(CATALYST, 0.5), 0.6, "-", 2.2);
      double px = ax.ax.X(xc), py = ax.ax.Y(y_low), sz = fig.pt(std::sqrt(60.0));
      RGBA cc = col(CATALYST);
      fig.add(6, [=](cairo_t *cr) {
        cairo_move_to(cr, px, H - (py + sz * 0.5)); cairo_line_to(cr, px - sz * 0.5, H - (py - sz * 0.5)); cairo_line_to(cr, px + sz * 0.5, H - (py - sz * 0.5));
        cairo_close_path(cr); cairo_set_source_rgba(cr, cc.r, cc.g, cc.b, cc.a); cairo_fill(cr);
      }, Box());
      fig.text(px, py + fig.pt(8 + 9 * stack), py_str(jget(c, "Number")), Font{7}, col(CATALYST), "center", "bottom", 6);
      any_cat = true;
    }
  }
  if(any_cat) ax.legend.push_back({"tri", "Catalyst (numbered)", col(CATALYST), "", 0});
  if(!in.next_earnings.empty()) {
    double xe = search(extended, in.next_earnings);
    if(xe >= (double)n && xe <= x_end) {
      for(auto &p : P) p.axvline(xe, col(EARNINGS), 1, "--", 2.6);
      fig.text(ax.ax.X(xe), ax.box().y1, " Earnings " + in.next_earnings.substr(0, 10), Font{8}, col(EARNINGS), "left", "top", 3.5, 1.2, 90);
    }
  }
  if(!cx.empty()) {
    ax.fill(cx, clo, chi, col(MOVE, 0.12), 1);
    ax.legend.push_back({"patch", "Options implied move +/-" + fmt2(move) + " by " + exp, col(MOVE, 0.12), "", 0});
  }
  ax.frame(false, nullptr, "Price");
  ax.title(title, 44);
  ax.draw_legend(ax.box().x0, ax.box().y1 + ax.box().h() * 0.005, false, 8);

  // panel 2: MACD
  Col macd = sl(A.macd), sig = sl(A.macd_signal), hist = sl(A.macd_hist);
  for(auto *c : {&macd, &sig, &hist}) for(double v : *c) am.see(v);
  am.see(0);
  am.autoscale();
  for(size_t i = 0; i < n; i++) am.bar(x[i], 0, hist[i], 1, col(MUTED, 0.4));
  am.plot(x, macd, col(LINE_1), 1.5); am.plot(x, sig, col(LINE_2), 1.5);
  am.axhline(0, col(MUTED), 0.8);
  am.legend = {{"line", "MACD", col(LINE_1), "-", 1.5}, {"line", "Signal", col(LINE_2), "-", 1.5}, {"patch", "Histogram", col(MUTED, 0.4), "", 0}};
  am.frame(false); am.title("MACD (12, 26, 9)"); am.draw_legend(am.box().x1, am.box().y1, true, 3);

  // panel 3: RSI
  Col rsi = sl(A.rsi);
  ar.ax.ymin = 0; ar.ax.ymax = 100;
  ar.plot(x, rsi, col(LINE_1), 1.5);
  for(double lv : {30.0, 50.0, 70.0}) ar.axhline(lv, col(MUTED), 0.8, lv != 50 ? "--" : ":");
  ar.frame(false); ar.title("RSI 14 (30 / 50 / 70)");

  // panel 4: ADX
  Col adx = sl(A.adx), pdi = sl(A.plus_di), mdi = sl(A.minus_di);
  for(auto *c : {&adx, &pdi, &mdi}) for(double v : *c) aa.see(v);
  aa.see(in.adx_threshold);
  aa.autoscale();
  aa.plot(x, adx, col(INK), 1.5); aa.plot(x, pdi, col(LINE_1), 1.2); aa.plot(x, mdi, col(LINE_2), 1.2);
  aa.axhline(in.adx_threshold, col(MUTED), 0.8, "--");
  aa.legend = {{"line", "ADX 14", col(INK), "-", 1.5}, {"line", "+DI", col(LINE_1), "-", 1.2}, {"line", "-DI", col(LINE_2), "-", 1.2},
               {"line", "Trend threshold (" + hdata::gfmt(in.adx_threshold, 6) + ")", col(MUTED), "--", 0.8}};
  aa.frame(false); aa.title("ADX 14 (below threshold = sideways)"); aa.draw_legend(aa.box().x1, aa.box().y1, true, 4);

  // panel 5: the trend score
  as.ax.ymin = -7.5; as.ax.ymax = 7.5;
  for(size_t i = 0; i < n; i++) {
    const std::string &rt = A.raw_trend[s0 + i];
    as.bar(x[i], 0, (double)A.score[s0 + i], 1, col(rt == "Bullish" ? BULLISH : rt == "Bearish" ? BEARISH : SIDEWAYS));
  }
  for(int lv : {in.score_threshold, -in.score_threshold}) as.axhline(lv, col(MUTED), 0.8, "--");
  as.legend = {{"patch", "Bullish", col(BULLISH), "", 0}, {"patch", "Bearish", col(BEARISH), "", 0}, {"patch", "Sideways", col(SIDEWAYS), "", 0}};
  auto xlabel = [&](double pos) -> std::string {
    long i = std::lround(pos);
    if(i < 0 || (size_t)i >= extended.size()) return "";
    const std::string &t = extended[(size_t)i];
    return in.intraday ? t.substr(0, 10) + "\n" + t.substr(11, 5) : t.substr(0, 10);     // '%Y-%m-%d\n%H:%M' intraday
  };
  as.frame(true, xlabel);
  as.title("Trend score (sum of 7 indicator votes, threshold +/-" + std::to_string(in.score_threshold) + ")");
  as.draw_legend(as.box().x1, as.box().y1, true, 3);
  for(auto *p : {&am, &ar, &aa}) p->frame(false);
  fig.text(0.01 * W, 0.003 * H, in.symbol + "  |  Last bar: " + bar_last + "  |  Generated: " + in.generated + "  |  " + CHART_DISCLAIMER, Font{8}, col(MUTED),
           "left", "bottom", 3);
  return save_full(fig, path);
}

// ---------------- A238: the drawn data of both gamma charts (thin chains: every strike with open interest) ----------------
GammaPlot gamma_plot(const ByStrike &bs, double price, double call_wall, double put_wall) {
  GammaPlot p;
  if(bs.empty()) return p;
  auto ci = [&](const char *c) { return (size_t)(std::find(bs.cols.begin(), bs.cols.end(), c) - bs.cols.begin()); };
  size_t ks = ci("Strike"), kn = ci("Net_GEX"), kcg = ci("Call_GEX"), kpg = ci("Put_GEX"), kco = ci("Call_openInterest"), kpo = ci("Put_openInterest");
  if(ks >= bs.cols.size() || kn >= bs.cols.size()) return p;
  auto num = [&](size_t r, size_t c) {
    if(c >= bs.cols.size() || c >= bs.rows[r].size() || !bs.rows[r][c].is_number()) return 0.0;
    double v = bs.rows[r][c].get<double>();
    return std::isfinite(v) ? v : 0.0;
  };
  auto strike = [&](size_t r) { return bs.rows[r][ks].is_number() ? bs.rows[r][ks].get<double>() : NAN; };
  // a strike with open interest or gamma (a strike quoted with no open interest has GEX 0 and is not one)
  auto active = [&](size_t r) { return num(r, kn) != 0 || num(r, kcg) != 0 || num(r, kpg) != 0 || num(r, kco) > 0 || num(r, kpo) > 0; };
  std::vector<size_t> window, act;
  size_t act_in = 0;
  for(size_t r = 0; r < bs.rows.size(); r++) {
    double k = strike(r);
    if(!std::isfinite(k)) continue;
    bool in = k >= price * 0.7 && k <= price * 1.3;
    if(in) window.push_back(r);
    if(active(r)) { act.push_back(r); if(in) act_in++; }
  }
  p.thin = act_in < kThinActive;
  if(!p.thin) {
    p.rows = window;   // the old OSA's window (a normal chain)
  } else {
    p.rows = act;
    if(p.rows.empty()) p.rows = window;
    if(p.rows.empty())
      for(size_t r = 0; r < bs.rows.size(); r++) if(std::isfinite(strike(r))) p.rows.push_back(r);
  }
  std::sort(p.rows.begin(), p.rows.end(), [&](size_t a, size_t b) { return strike(a) < strike(b); });
  // A239: each bar 0.8 x the gap to its nearest drawn neighbour, at most 0.8 x the median gap (even spacing:
  // the old OSA's width), on a thin chain at most kThinWidthCap of the range; no two bars overlap
  size_t n = p.rows.size();
  std::vector<double> kv(n);
  for(size_t i = 0; i < n; i++) kv[i] = strike(p.rows[i]);
  Col gaps;
  for(size_t i = 1; i < n; i++) if(kv[i] - kv[i - 1] > 0) gaps.push_back(kv[i] - kv[i - 1]);
  double cap = gaps.empty() ? INFINITY : 0.8 * median_of(gaps);
  if(p.thin) {
    double lo = INFINITY, hi = -INFINITY;
    for(double k : kv) { lo = std::min(lo, k); hi = std::max(hi, k); }
    for(double v : {price, call_wall, put_wall}) if(std::isfinite(v)) { lo = std::min(lo, v); hi = std::max(hi, v); }
    if(hi - lo > 0) cap = std::min(cap, kThinWidthCap * (hi - lo));
  }
  double one = 1.0;   // a lone strike: the old OSA's 1.0 (normal), kOneStrikeWidth of its strike or the price (thin)
  if(p.thin && n) {
    double ref = std::max(std::fabs(kv[0]), std::isfinite(price) ? std::fabs(price) : 0.0);
    if(ref > 0) one = kOneStrikeWidth * ref;
  }
  p.width = 0;
  for(size_t i = 0; i < n; i++) {
    double near = INFINITY;
    if(i > 0 && kv[i] - kv[i - 1] > 0) near = std::min(near, kv[i] - kv[i - 1]);
    if(i + 1 < n && kv[i + 1] - kv[i] > 0) near = std::min(near, kv[i + 1] - kv[i]);
    double w = std::isfinite(near) ? std::min(0.8 * near, cap) : std::isfinite(cap) ? cap : one;
    if(!(w > 0) || !std::isfinite(w)) w = 1.0;
    p.widths.push_back(w);
    p.width = std::max(p.width, w);
  }
  if(!(p.width > 0) || !std::isfinite(p.width)) p.width = 1.0;
  // the x range: every drawn bar, the price and the walls, 5% each side
  double kmin = INFINITY, kmax = -INFINITY;
  for(size_t i = 0; i < n; i++) { kmin = std::min(kmin, kv[i] - p.widths[i] / 2); kmax = std::max(kmax, kv[i] + p.widths[i] / 2); }
  for(double v : {price, call_wall, put_wall}) if(std::isfinite(v)) { kmin = std::min(kmin, v); kmax = std::max(kmax, v); }
  double dx = kmax - kmin;
  if(!(dx > 0)) dx = std::max(std::fabs(kmin) * 0.2, 1.0);
  p.xmin = kmin - 0.05 * dx; p.xmax = kmax + 0.05 * dx;
  // A239: the whole chain: the analysis's call share (the old OSA's: no call gamma is a share of 0), the gamma the
  // drawn strikes leave out
  {
    std::vector<char> drawn(bs.rows.size(), 0);
    for(size_t r : p.rows) drawn[r] = 1;
    double ccall = 0, cput = 0, all = 0, out = 0;
    for(size_t r = 0; r < bs.rows.size(); r++) {
      double c = num(r, kcg), q = num(r, kpg);
      ccall += c; cput += q;
      double g = std::fabs(c) + std::fabs(q);
      all += g;
      if(!drawn[r]) out += g;
    }
    p.chain_no_gamma = all == 0;
    p.hidden_share = all > 0 ? out / all : 0;
    double share = ccall ? ccall / (ccall - cput) : 0.0;
    if(bs.cols.size() > kcg && bs.cols.size() > kpg) p.chain_concentration = lower(gamma_concentration(share));
  }
  // the unit of the net GEX axis: the largest bar's
  double big = 0, cs = 0, ps = 0;
  for(size_t r : p.rows) { big = std::max(big, std::fabs(num(r, kn))); cs += num(r, kcg); ps += num(r, kpg); }
  if(big > 0 && big < 1e3) { p.scale = 1; p.unit = "$"; }
  else if(big > 0 && big < 1e6) { p.scale = 1e3; p.unit = "$K"; }
  double dmin = 0, dmax = 0;
  for(size_t r : p.rows) {
    p.strikes.push_back(strike(r));
    double g = num(r, kn) / p.scale;
    p.net.push_back(g);
    dmin = std::min(dmin, g); dmax = std::max(dmax, g);
    p.call_oi.push_back(num(r, kco));
    p.put_oi.push_back(num(r, kpo));
  }
  // Panel::autoscale's 5% margins (0 is always seen)
  double d = dmax - dmin;
  if(d == 0) d = std::fabs(dmax) * 0.1 + 1;
  p.ymin = dmin - 0.05 * d; p.ymax = dmax + 0.05 * d;
  // the call / put wording from the drawn strikes (Put_GEX is negative)
  if(cs - ps > 0) {
    p.call_share = cs / (cs - ps);
    p.concentration = lower(gamma_concentration(p.call_share));
  }
  return p;
}
std::string gamma_panel_label(const std::string &unit) { return "Net gamma exposure, calls - puts\n(" + unit + " per 1% move)"; }
std::string gamma_header_wording(const GammaPlot &p, const J &gamma) {
  const J &g = jget(gamma, "Gamma_Concentration");
  std::string w = g.is_string() ? lower(g.get<std::string>()) : p.chain_concentration;
  if(p.chain_no_gamma) return w + " (no gamma in the chain)";
  if(p.hidden_share >= kHiddenGammaNote) return w + " (chart shows strikes within 30% of price)";
  return w;
}

namespace {
// a thin chain's nonzero bar at least min_px tall (a strike whose gamma or open interest is small next to the largest
// still shows); a normal chain's bars are drawn as they are (the old OSA's charts)
double visible(const GammaPlot &p, const Panel &a, double v, double min_px = 2.0) {
  if(!p.thin || v == 0 || !std::isfinite(v)) return v;
  double h = a.box().h(), per_px = (a.ax.ymax - a.ax.ymin) / (h > 0 ? h : 1);
  return std::fabs(v) < min_px * per_px ? std::copysign(min_px * per_px, v) : v;
}
}  // namespace

bool plot_gamma_chart(const std::string &symbol, const ByStrike &bs, double price, const J &gamma, const J &shortj, const std::string &generated,
                             const std::string &as_of, const std::string &path) {
  if(bs.empty()) return false;
  auto dget2 = [&](const J &o, const char *k) { const J &v = jget(o, k); return v.is_number() ? v.get<double>() : NAN; };
  double cw = dget2(gamma, "Call_Wall"), pw = dget2(gamma, "Put_Wall");
  GammaPlot gp = gamma_plot(bs, price, cw, pw);   // A238: the strikes, bar width, x range and unit both charts draw
  if(gp.rows.empty()) return false;
  Fig fig(14, 9, 110);
  double W = fig.W(), H = fig.H();
  double left = 113 / W, right = 1 - fig.pt(8) / W, top = 1 - fig.pt(10 * 1.2 * 3 + 6 + 8) / H, bottom = 0.02 + fig.pt(10 + 7 + 10 + 12) / H;
  double gap = fig.pt(10) / H, h = (top - bottom - gap) / 2;
  Panel a1(fig, left, top - h, right, top), a2(fig, left, bottom, right, bottom + h);
  for(auto *p : {&a1, &a2}) { p->ax.xmin = gp.xmin; p->ax.xmax = gp.xmax; }
  for(size_t i = 0; i < gp.rows.size(); i++) { a1.see(gp.call_oi[i]); a1.see(-gp.put_oi[i]); }
  a1.see(0);
  a1.autoscale();
  a2.ax.ymin = gp.ymin; a2.ax.ymax = gp.ymax;
  for(size_t i = 0; i < gp.rows.size(); i++) {
    double k = gp.strikes[i];
    double width = gp.widths[i];   // A239: its own width (its nearest neighbour's gap)
    a1.bar(k, 0, visible(gp, a1, gp.call_oi[i]), width, col(CALLS));
    a1.bar(k, 0, visible(gp, a1, -gp.put_oi[i]), width, col(PUTS));
    double g = gp.net[i];
    a2.bar(k, 0, visible(gp, a2, g), width, col(g >= 0 ? CALLS : PUTS));
  }
  for(auto *p : {&a1, &a2}) {
    p->axhline(0, col(MUTED), 0.8);
    p->axvline(price, col(INK), 1.5, "-", 3);
    if(std::isfinite(cw)) p->axvline(cw, col(CALL_WALL), 1.5, "--", 3);
    if(std::isfinite(pw)) p->axvline(pw, col(PUT_WALL), 1.5, "--", 3);
  }
  a1.legend.push_back({"line", "Price " + fmt2(price), col(INK), "-", 1.5});
  if(std::isfinite(cw)) a1.legend.push_back({"line", "Call wall " + fmt2(cw), col(CALL_WALL), "--", 1.5});
  if(std::isfinite(pw)) a1.legend.push_back({"line", "Put wall " + fmt2(pw), col(PUT_WALL), "--", 1.5});
  a1.legend.push_back({"patch", "Call open interest", col(CALLS), "", 0});
  a1.legend.push_back({"patch", "Put open interest", col(PUTS), "", 0});
  a1.frame(false, nullptr, "Open interest (puts below zero)", 0);
  auto klabel = [&](double v) { auto l = charts::scalar_labels({v}); return l[0]; };
  // strike ticks (not integer-only): MaxNLocator auto over the strikes
  {
    Box b = a2.box();
    auto xt = charts::max_n_ticks(a2.ax.xmin, a2.ax.xmax, 9);
    std::vector<double> ticks;
    for(double t : xt) if(t >= a2.ax.xmin && t <= a2.ax.xmax) ticks.push_back(t);
    auto labels = charts::scalar_labels(ticks);
    for(size_t i = 0; i < ticks.size(); i++) {
      double x = a2.ax.X(ticks[i]);
      for(auto *p : {&a1, &a2}) fig.line({{x, p->box().y0}, {x, p->box().y1}}, 0.6, col(GRID), 0.5, {}, "butt", false);
      fig.line({{x, b.y0 - fig.pt(3.5)}, {x, b.y0}}, 0.8, col(INK), 2.5, {}, "butt", false);
      fig.text(x, b.y0 - fig.pt(7), labels[i], Font{10}, col(INK), "center", "top", 2.5);
    }
  }
  (void)klabel;
  a2.frame(false, nullptr, gamma_panel_label(gp.unit), 0);
  fig.text((a2.box().x0 + a2.box().x1) / 2, a2.box().y0 - fig.pt(7 + 12 + 4), "Strike", Font{10}, col(INK), "center", "top", 2.5);
  // the legend: upper right of the top panel, framed
  {
    double fs = 8, rowh = fig.pt(fs * 1.55), hl = fig.pt(1.8 * fs), hp = fig.pt(0.4 * fs);
    double wmax = 0;
    for(auto &l : a1.legend) wmax = std::max(wmax, fig.measure(std::get<1>(l), Font{fs}).w);
    double bw = hl + hp + wmax + fig.pt(2 * fs * 0.4 + 4), bh = rowh * a1.legend.size() + fig.pt(fs * 0.8);
    Box b = a1.box(), fr; fr.add(b.x1 - bw - fig.pt(4), b.y1 - bh - fig.pt(4)); fr.add(b.x1 - fig.pt(4), b.y1 - fig.pt(4));
    fig.rect(fr, RGBA{1, 1, 1, 0.9}, 6.5);
    Box fr2 = fr;
    RGBA g = col(GRID);
    fig.add(6.6, [=](cairo_t *cr) { cairo_rectangle(cr, fr2.x0, H - fr2.y1, fr2.w(), fr2.h()); cairo_set_source_rgba(cr, g.r, g.g, g.b, 1); cairo_set_line_width(cr, 1); cairo_stroke(cr); }, Box());
    Panel tmp(fig, 0, 0, 1, 1);
    tmp.legend = a1.legend;
    tmp.draw_legend(fr.x0 + fig.pt(fs * 0.4), fr.y0 + fig.pt(fs * 0.4), false, 1, fs);
  }
  std::string short_text;
  if(py_str(jget(shortj, "Short_Squeeze_Risk")) == "Unavailable") short_text = "short interest unavailable";
  else {
    const J &dtc = jget(shortj, "Days_To_Cover");
    std::string dtext = dtc.is_number() && std::isnan(dtc.get<double>()) ? "nan" : py_str(dtc);
    short_text = "short " + hdata::pctf(dget2(shortj, "Short_Percent_Of_Float"), 1) + " of float, " + dtext + " days to cover, pattern: " +
                 py_str(jget(shortj, "Short_Interest_Pattern")) + ", short squeeze " + py_str(jget(shortj, "Short_Squeeze_Risk")) + " (" +
                 py_str(jget(shortj, "Short_Squeeze_Score")) + "/6)";
  }
  std::string conc = gamma_header_wording(gp, gamma);   // A239: the summary's whole chain wording (+ a note)
  a1.title(symbol + " options positioning  |  Price as of " + as_of + "  |  Generated: " + generated + "\nGamma squeeze " +
           py_str(jget(gamma, "Gamma_Squeeze_Risk")) + " (" + py_str(jget(gamma, "Gamma_Squeeze_Score")) + "/5), gamma " + conc + "\n" + short_text);
  fig.text(0.01 * W, 0.005 * H, symbol + "  |  Generated: " + generated + "  |  " + CHART_DISCLAIMER, Font{8}, col(MUTED), "left", "bottom", 3);
  return save_full(fig, path);
}

// ---------------- A221: the derived-only options chart for the public site ----------------
// The owner 12/22: the vendor's raw numbers (call / put open interest by strike, short % of float, days to cover) stay
// in the full chart above (local and the logged-in vendor area); the public chart shows only what OSA derives: the
// net gamma exposure by strike, the call and put walls and the squeeze verdicts.

GammaPublicText gamma_public_text(const std::string &symbol, double price, const J &gamma, const J &shortj, const std::string &generated,
                                  const std::string &as_of, const GammaPlot *plot) {
  GammaPublicText t;
  auto dget2 = [&](const J &o, const char *k) { const J &v = jget(o, k); return v.is_number() ? v.get<double>() : NAN; };
  double cw = dget2(gamma, "Call_Wall"), pw = dget2(gamma, "Put_Wall");
  std::string conc = plot ? gamma_header_wording(*plot, gamma)
                          : jget(gamma, "Gamma_Concentration").is_string() ? lower(jget(gamma, "Gamma_Concentration").get<std::string>()) : "n/a";
  std::string sr = py_str(jget(shortj, "Short_Squeeze_Risk"));
  std::string short_text = sr == "Unavailable" || jget(shortj, "Short_Squeeze_Risk").is_null()
                               ? "short squeeze unavailable"
                               : "short squeeze " + sr + " (" + py_str(jget(shortj, "Short_Squeeze_Score")) + "/6)";
  t.title = symbol + " options positioning  |  Price as of " + as_of + "  |  Generated: " + generated + "\nGamma squeeze " +
            py_str(jget(gamma, "Gamma_Squeeze_Risk")) + " (" + py_str(jget(gamma, "Gamma_Squeeze_Score")) + "/5), gamma " + conc + "\n" + short_text;
  t.panel_label = gamma_panel_label(plot ? plot->unit : "$M");
  t.x_label = "Strike";
  t.legend.push_back("Price " + fmt2(price));
  if(std::isfinite(cw)) t.legend.push_back("Call wall " + fmt2(cw));
  if(std::isfinite(pw)) t.legend.push_back("Put wall " + fmt2(pw));
  t.legend.push_back("Net gamma, calls lead");
  t.legend.push_back("Net gamma, puts lead");
  t.footer = symbol + "  |  Generated: " + generated + "  |  " + CHART_DISCLAIMER;
  return t;
}

bool plot_gamma_public_chart(const std::string &symbol, const ByStrike &bs, double price, const J &gamma, const J &shortj,
                             const std::string &generated, const std::string &as_of, const std::string &path) {
  if(bs.empty()) return false;
  auto ci = [&](const char *c) { return (size_t)(std::find(bs.cols.begin(), bs.cols.end(), c) - bs.cols.begin()); };
  if(ci("Strike") >= bs.cols.size() || ci("Net_GEX") >= bs.cols.size()) return false;
  auto dget2 = [&](const J &o, const char *k) { const J &v = jget(o, k); return v.is_number() ? v.get<double>() : NAN; };
  double cw = dget2(gamma, "Call_Wall"), pw = dget2(gamma, "Put_Wall");
  GammaPlot gp = gamma_plot(bs, price, cw, pw);   // A238: the same strikes, bar width, x range and unit as the full chart
  if(gp.rows.empty()) return false;
  GammaPublicText tx = gamma_public_text(symbol, price, gamma, shortj, generated, as_of, &gp);
  Fig fig(14, 7, 110);
  double W = fig.W(), H = fig.H();
  double left = 113 / W, right = 1 - fig.pt(8) / W, top = 1 - fig.pt(10 * 1.2 * 3 + 6 + 8) / H, bottom = 0.02 + fig.pt(10 + 7 + 10 + 12) / H;
  Panel a(fig, left, bottom, right, top);
  a.ax.xmin = gp.xmin; a.ax.xmax = gp.xmax;
  a.ax.ymin = gp.ymin; a.ax.ymax = gp.ymax;
  for(size_t i = 0; i < gp.rows.size(); i++) {
    double g = gp.net[i];
    a.bar(gp.strikes[i], 0, visible(gp, a, g), gp.widths[i], col(g >= 0 ? CALLS : PUTS));
  }
  a.axhline(0, col(MUTED), 0.8);
  a.axvline(price, col(INK), 1.5, "-", 3);
  if(std::isfinite(cw)) a.axvline(cw, col(CALL_WALL), 1.5, "--", 3);
  if(std::isfinite(pw)) a.axvline(pw, col(PUT_WALL), 1.5, "--", 3);
  size_t li = 0;
  a.legend.push_back({"line", tx.legend[li++], col(INK), "-", 1.5});
  if(std::isfinite(cw)) a.legend.push_back({"line", tx.legend[li++], col(CALL_WALL), "--", 1.5});
  if(std::isfinite(pw)) a.legend.push_back({"line", tx.legend[li++], col(PUT_WALL), "--", 1.5});
  a.legend.push_back({"patch", tx.legend[li++], col(CALLS), "", 0});
  a.legend.push_back({"patch", tx.legend[li++], col(PUTS), "", 0});
  {
    Box b = a.box();
    auto xt = charts::max_n_ticks(a.ax.xmin, a.ax.xmax, 9);
    std::vector<double> ticks;
    for(double t : xt) if(t >= a.ax.xmin && t <= a.ax.xmax) ticks.push_back(t);
    auto labels = charts::scalar_labels(ticks);
    for(size_t i = 0; i < ticks.size(); i++) {
      double x = a.ax.X(ticks[i]);
      fig.line({{x, b.y0}, {x, b.y1}}, 0.6, col(GRID), 0.5, {}, "butt", false);
      fig.line({{x, b.y0 - fig.pt(3.5)}, {x, b.y0}}, 0.8, col(INK), 2.5, {}, "butt", false);
      fig.text(x, b.y0 - fig.pt(7), labels[i], Font{10}, col(INK), "center", "top", 2.5);
    }
  }
  a.frame(false, nullptr, tx.panel_label, 0);
  fig.text((a.box().x0 + a.box().x1) / 2, a.box().y0 - fig.pt(7 + 12 + 4), tx.x_label, Font{10}, col(INK), "center", "top", 2.5);
  {
    double fs = 8, rowh = fig.pt(fs * 1.55), hl = fig.pt(1.8 * fs), hp = fig.pt(0.4 * fs);
    double wmax = 0;
    for(auto &l : a.legend) wmax = std::max(wmax, fig.measure(std::get<1>(l), Font{fs}).w);
    double bw = hl + hp + wmax + fig.pt(2 * fs * 0.4 + 4), bh = rowh * a.legend.size() + fig.pt(fs * 0.8);
    Box b = a.box(), fr; fr.add(b.x1 - bw - fig.pt(4), b.y1 - bh - fig.pt(4)); fr.add(b.x1 - fig.pt(4), b.y1 - fig.pt(4));
    fig.rect(fr, RGBA{1, 1, 1, 0.9}, 6.5);
    Box fr2 = fr;
    RGBA g = col(GRID);
    fig.add(6.6, [=](cairo_t *cr) { cairo_rectangle(cr, fr2.x0, H - fr2.y1, fr2.w(), fr2.h()); cairo_set_source_rgba(cr, g.r, g.g, g.b, 1); cairo_set_line_width(cr, 1); cairo_stroke(cr); }, Box());
    Panel tmp(fig, 0, 0, 1, 1);
    tmp.legend = a.legend;
    tmp.draw_legend(fr.x0 + fig.pt(fs * 0.4), fr.y0 + fig.pt(fs * 0.4), false, 1, fs);
  }
  a.title(tx.title);
  fig.text(0.01 * W, 0.005 * H, tx.footer, Font{8}, col(MUTED), "left", "bottom", 3);
  return save_full(fig, path);
}

}  // namespace osa::tamr::chart
