// SPDX-License-Identifier: GPL-3.0-or-later
// sip_charts.cpp: see sip_charts.h. The drawing is the old OSA's (sip_run_trade_chart.h for the intraday charts, the
// public plan chart of sip_public.h) on the same figure code (chart_plot.h), so a osa_prod chart reads the same and its
// levels land on the same pixel rows; the differences are listed in docs/sip_charts.md.
#include "sip_charts.h"

#include <filesystem>
#include <limits>
#include <regex>
#include <tuple>

#include "chart_plot.h"
#include "sip_csv.h"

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
using sip::ymd_iso;
using sip::py_obj_str;

namespace {

const double NaN = std::numeric_limits<double>::quiet_NaN();
const char *C_INK = "#0b0b0b", *C_MUTED = "#52514e", *C_GRID = "#e5e4df", *C_ENTRY = "#2a78d6", *C_PEAK = "#eb6834",
           *C_BOUNCE = "#6250d6";
const char *TC_UP = "#16a34a", *TC_DOWN = "#dc2626", *TC_EMA9 = "#9B9B9B", *TC_EMA20 = "#BD10E0", *TC_MA50 = "#4A90E2",
           *TC_MA200 = "#000000", *TC_VWAP = "#F5A623", *TC_EXT = "#f3f0fb", *TC_BUY = "#0ca30c", *TC_STOP = "#d0191b",
           *TC_SELL = "#e8590c", *TC_K = "#1f5fd6", *TC_D = "#ef8a17", *TC_ADX = "#d0191b", *TC_BAND = "#efeafb";
const char *CHART_DISCLAIMER = "Rules based estimate - not financial advice";

opt num_at(const json &v, size_t i) {
  if(!v.is_array() || v.size() <= i) return std::nullopt;
  return f(v[i]);
}

struct TradeCols {
  std::vector<double> ema9, ema20, ma50, ma200, vwap14, vwap_day, sar, macd, sig, hist, k, d, adx;
  std::vector<int> sar_tr;
};

std::vector<double> tc_sma(const std::vector<double> &v, int n) {
  std::vector<double> out(v.size(), NaN);
  double sum = 0; int cnt = 0;
  for(size_t i = 0; i < v.size(); i++) {
    if(std::isfinite(v[i])) { sum += v[i]; cnt++; }
    if(i >= (size_t)n && std::isfinite(v[i - n])) { sum -= v[i - n]; cnt--; }
    if(i + 1 >= (size_t)n && cnt == n) out[i] = sum / n;
  }
  return out;
}

// The columns for the bars of `all`; the caller takes the session's slice
TradeCols trade_cols(const Frame &all) {
  sip::model::Bars b;
  for(auto &x : all) b.push(ymd_iso(x.day), x.o, x.h, x.l, x.c, x.v);
  sip::model::Ind ind = sip::model::indicators(b);
  TradeCols t;
  size_t n = all.size();
  t.ema9 = ind.ema9; t.ema20 = ind.ema20; t.ma50 = ind.sma50; t.ma200 = ind.sma200; t.sar = ind.psar; t.sar_tr = ind.sar_trend;
  t.macd = ind.macd; t.sig = ind.macd_signal; t.hist = ind.macd_hist; t.adx = ind.adx;
  t.vwap14.assign(n, NaN);                       // VWAP (14): the last 14 bars' typical price weighted by volume
  for(size_t i = 13; i < n; i++) {
    double pv = 0, vv = 0;
    for(size_t j = i - 13; j <= i; j++) {
      double tp = (all[j].h + all[j].l + all[j].c) / 3, v = all[j].v;
      if(std::isfinite(tp) && std::isfinite(v)) { pv += tp * v; vv += v; }
    }
    if(vv > 0) t.vwap14[i] = pv / vv;
  }
  t.vwap_day.assign(n, NaN);                     // the session VWAP (cumulative per day), as the card chart always showed
  {
    double pv = 0, vv = 0; int dday = -1;
    for(size_t i = 0; i < n; i++) {
      if(all[i].day != dday) { pv = 0; vv = 0; dday = all[i].day; }
      double tp = (all[i].h + all[i].l + all[i].c) / 3, v = all[i].v;
      if(std::isfinite(tp) && std::isfinite(v)) { pv += tp * v; vv += v; }
      if(vv > 0) t.vwap_day[i] = pv / vv;
    }
  }
  // StochRSI (3,3,14,14): RSI 14 (the model's), its stochastic over 14 bars, %K = SMA 3, %D = SMA 3 of %K
  std::vector<double> st(n, NaN);
  for(size_t i = 13; i < n && i < ind.rsi.size(); i++) {
    double lo = INFINITY, hi = -INFINITY; bool ok = true;
    for(size_t j = i - 13; j <= i; j++) {
      if(!std::isfinite(ind.rsi[j])) { ok = false; break; }
      lo = std::min(lo, ind.rsi[j]); hi = std::max(hi, ind.rsi[j]);
    }
    if(ok) st[i] = hi > lo ? 100 * (ind.rsi[i] - lo) / (hi - lo) : 50;
  }
  t.k = tc_sma(st, 3); t.d = tc_sma(t.k, 3);
  auto fit = [&](std::vector<double> &v) { v.resize(n, NaN); };
  for(auto *v : {&t.ema9, &t.ema20, &t.ma50, &t.ma200, &t.sar, &t.macd, &t.sig, &t.hist, &t.adx}) fit(*v);
  t.sar_tr.resize(n, 0);
  return t;
}

std::string tc_price(double v) {
  if(!std::isfinite(v)) return "-";
  double a = std::fabs(v);
  return fmtf(v, a >= 100 ? 2 : a >= 1 ? 2 : a >= 0.1 ? 4 : 6);
}
std::string tc_signed(double v, int dec) { return (v >= 0 ? "+" : "") + fmtf(v, dec); }
std::string tc_clock(double m) {
  int mm = (int)std::lround(m); char b[8]; snprintf(b, sizeof(b), "%02d:%02d", mm / 60 % 24, mm % 60); return b;
}

// The chart cadence (the old OSA's, with its 5 minute chart refresh on): every 5 minutes from 04:00 to 20:00, else the SIP
// manager's windows. osa_prod's plan job draws every 5 minutes 04:00-20:05 (etc/jobs.json sip_plan).
int tc_cadence(int minute) {
  if(minute >= 240 && minute < 1200) return 5;
  static const int W[][3] = {{240, 420, 30}, {420, 570, 15}, {570, 630, 5}, {630, 900, 15}, {900, 990, 5}, {990, 1200, 30}};
  for(auto &w : W) if(minute >= w[0] && minute < w[1]) return w[2];
  return 30;
}
// The time axis labels: the smallest step (15, 30, 60, 120, 240 min) whose labels are at least `label_px` apart at
// `px_per_min`, plus the session boundaries (04:00, 09:30, 16:00, 20:00) in range; a step label too close to a
// boundary label is dropped (the boundary wins). Shared with trade_chart.py (time_labels).
std::vector<double> tc_time_labels(double x0, double xend, double px_per_min, double label_px) {
  int step = 240;
  for(int s : {15, 30, 60, 120, 240}) if(s * px_per_min >= label_px) { step = s; break; }
  std::vector<double> bounds, out;
  for(double b : {240.0, 570.0, 960.0, 1200.0}) if(b >= x0 && b <= xend) bounds.push_back(b);
  double gap = px_per_min > 0 ? label_px / px_per_min : 0;
  for(double m = std::ceil(x0 / step) * step; m <= xend; m += step) {
    bool near = false;
    for(double b : bounds) if(m != b && std::fabs(m - b) < gap) near = true;
    if(!near) out.push_back(m);
  }
  for(double b : bounds) if(std::find(out.begin(), out.end(), b) == out.end()) out.push_back(b);
  std::sort(out.begin(), out.end());
  return out;
}

// The next run's slot after `minute` and roughly when its charts land: in 04:00-20:00 a minute after each 5 minute bar
// closes, else the next slot of the cadence + ~3 min (a run plus the upload)
int tc_next_update(int minute) {
  if(minute >= 240 && minute < 1200) {
    int m = minute + 1;
    while(m % 5 != 1) m++;
    return m;
  }
  int n = tc_cadence(minute), m = minute + 1;
  while(m % n) m++;
  return m + 3;
}

bool window_min(const json &text, double &a, double &b) {      // '2:15 PM-3:55 PM' -> minutes
  if(!text.is_string()) return false;
  static const std::regex T(R"((\d{1,2}):(\d{2})\s*([AaPp])\.?[Mm]?)");
  std::string s = text.get<std::string>();
  std::vector<double> out;
  for(auto it = std::sregex_iterator(s.begin(), s.end(), T); it != std::sregex_iterator(); ++it) {
    int h = std::stoi((*it)[1].str()) % 12 + (std::tolower((unsigned char)(*it)[3].str()[0]) == 'p' ? 12 : 0);
    out.push_back((double)(h * 60 + std::stoi((*it)[2].str())));
  }
  if(out.size() != 2) return false;
  a = out[0]; b = out[1];
  return true;
}

Row scrub(const Row &row) {
  Row r = row;
  for(const char *k : {"Entry_Window", "Peak_Window", "Bounce_Window", "PM_Buy_Window", "PM_Sell_Window", "AH_Buy_Window", "AH_Sell_Window"}) {
    double a, b;
    if(window_min(get(r, k), a, b)) r[std::string(k) + "_Min"] = json::array({a, b});
  }
  for(const char *k : {"Reference_Price", "Buy_Start", "Add_Price", "Stop_Exit", "Average_Entry", "Resistance", "Close", "Sell_Target_1",
                       "Sell_Target_2", "Sell_Target_3", "Sell_Target_4", "Chase_Line", "Night_Last", "AH_Last", "PM_Change", "AH_Change",
                       "Change", "Gainer_Change", "Session_Move", "DT_Move", "Gap"})
    r[k] = nullptr;
  r.erase("_bars");
  return r;
}

}  // namespace

// One pick's two charts. `all` = its bars (several days), `day` = the session's ET yyyymmdd, `phase` = '' | pre | post.
bool trade_chart(const Row &row, const Frame &all, int day, const std::string &phase, const std::string &small_path,
                 const std::string &full_path, double dpi, int now_minute, ChartInfo *small_info) {
  (void)phase;
  size_t first = all.size();
  for(size_t i = 0; i < all.size(); i++) if(all[i].day == day) { first = i; break; }
  if(first >= all.size()) return false;
  size_t last = all.size() - 1;
  while(last > first && all[last].day != day) last--;
  TradeCols t = trade_cols(all);
  std::vector<size_t> idx;
  // closed 5 minute bars only (the owner 2026-11-04: bars that match how often the chart is made): a bar still forming at
  // the run time is left out
  for(size_t i = first; i <= last; i++)
    if(all[i].day == day && std::isfinite(all[i].c) && !(now_minute >= 0 && all[i].minute + 5 > now_minute)) idx.push_back(i);
  if(idx.size() < 2) return false;
  const IBar &lb = all[idx.back()];
  // the last regular-session close before today and today's regular close (for the header's change and Pre / Post)
  // regular-session closes by day: the header shows the last regular close and its change on the day before, then
  // the extended session's last price and its change from that close (Pre: / Post:)
  std::vector<std::pair<int, double>> closes;
  for(size_t i = 0; i < all.size() && i <= last; i++)
    if(all[i].minute >= 570 && all[i].minute < 960 && std::isfinite(all[i].c)) {
      if(!closes.empty() && closes.back().first == all[i].day) closes.back().second = all[i].c;
      else closes.push_back({all[i].day, all[i].c});
    }
  // the x axis: the session's minutes, running to the session end with room on the right
  // the owner 2026-11-04 ("the data is not clearly visible"): the bars fill the plot: first bar to last bar plus about 25%
  // for the projected levels; windows past the edge get a note there instead of stretching the axis
  double x0 = all[idx.front()].minute - 5, xlast = lb.minute + 5;
  double xend = xlast + std::max(30.0, 0.25 * (xlast - x0));
  struct Level { const char *key, *word, *col; bool dashed; };
  std::vector<Level> levels = {{"Sell_Target_4", "T4", TC_SELL, false}, {"Sell_Target_3", "T3", TC_SELL, false},
                               {"Sell_Target_2", "T2", TC_SELL, false}, {"Sell_Target_1", "T1", TC_SELL, false},
                               {"Buy_Start", "BUY", TC_BUY, false},   // no ADD: one entry per plan (D20)
                              
                               {"Stop_Exit", "STOP", TC_STOP, true}};
  auto draw = [&](bool full, const std::string &path) -> bool {
    // the card (small) keeps the chart the owner trades from: title, BUY / ADD / STOP / T1 / T4 peak, the windows, VWAP,
    // EMA 9 / 20, the session high; the full chart adds T2 / T3, MA 50 / 200, VWAP 14, SAR, volume and the panels
    auto on_card = [&](const char *w) { return std::string(w) != "T2" && std::string(w) != "T3"; };
    double fw = full ? 16.0 : 5.4, fh = full ? 9.0 : 4.2;        // the card is shown about 400 px wide
    Fig F(fw, fh, dpi * 2);                       // 2x: sharp on the page and on a phone
    // panels (figure fractions): the header on top, then the price panel, then MACD / StochRSI / ADX on the full chart
    double L = full ? 0.055 : 0.10, R = full ? 0.915 : 0.80;
    double head_top = 0.985;
    double p_top = full ? 0.845 : 0.81, p_bot = full ? 0.40 : 0.105;
    Axes ax(F, L, p_bot, R, p_top);
    Box clip = ax.box();
    // y limits: candles, the levels, the drawn lines in view; the bottom 18% holds the volume bars
    double lo = INFINITY, hi = -INFINITY;
    auto addy = [&](double v) { if(std::isfinite(v)) { lo = std::min(lo, v); hi = std::max(hi, v); } };
    for(size_t i : idx) { addy(all[i].l); addy(all[i].h); addy(t.ema9[i]); addy(t.ema20[i]); addy(full ? t.vwap14[i] : t.vwap_day[i]); }
    double blo = lo, bhi = hi, bspan = std::max(bhi - blo, std::fabs(bhi) * 0.01 + 1e-9);
    for(auto &l : levels) if(full || on_card(l.word)) if(auto v = f(row, l.key))   // a level within one bar range is in view
      if(*v >= blo - bspan && *v <= bhi + bspan) addy(*v);
    double span = hi - lo; if(!(span > 0)) span = std::fabs(hi) * 0.02 + 0.01;
    int n_notes = 0;                              // window labels / edge notes: their rows get headroom above the bars
    for(const char *wk : {"Entry_Window_Min", "Peak_Window_Min", "Bounce_Window_Min"}) {
      const json &wv = get(row, wk);
      if(num_at(wv, 0) && num_at(wv, 1)) n_notes++;
    }
    ax.ymin = lo - (full ? 0.24 : 0.05) * span; ax.ymax = hi + (0.08 + (full ? 0.05 : 0.09) * n_notes) * span;
    ax.xmin = x0; ax.xmax = xend;
    double vol_top = full ? ax.ymin + 0.17 * (ax.ymax - ax.ymin) : ax.ymin;
    // extended-hours shading (before 9:30, from 16:00)
    for(auto r2 : std::vector<std::pair<double, double>>{{x0, 570}, {960, xend}}) {
      double a = std::max(r2.first, x0), b2 = std::min(r2.second, xend);
      if(b2 > a) { Box bx; bx.add(ax.X(a), ax.ax_y(0)); bx.add(ax.X(b2), ax.ax_y(1)); F.rect(bx, color(TC_EXT), 0.5, &clip); }
    }
    // the plan's windows: light shading
    struct Win { const char *key, *col, *label; };
    std::vector<std::pair<double, double>> buy_w, sell_w;
    int win_row = 0, edge_row = 0;
    Font wf{full ? 8.5 : 6.8};
    for(auto w : std::vector<Win>{{"Entry_Window_Min", C_ENTRY, "buy (low)"}, {"Peak_Window_Min", C_PEAK, "peak (high)"},
                                  {"Bounce_Window_Min", C_BOUNCE, "bounce"}}) {
      const json &v = get(row, w.key);
      opt a = num_at(v, 0), b2 = num_at(v, 1);
      if(!a || !b2 || *b2 < *a) continue;
      double s0 = std::max(*a, x0), s1 = std::min(*b2, xend);
      std::string when = tc_clock(*a) + "-" + tc_clock(*b2);
      if(s1 <= s0) {                              // outside the view: a note at that edge
        bool right = *a >= xend;
        F.text(right ? ax.ax_x(1) - F.pt(4) : ax.ax_x(0) + F.pt(4), ax.ax_y(1) - F.pt(4 + 12 * (win_row + edge_row++)),
               right ? std::string(w.label) + " " + when + " \u2192" : std::string("\u2190 ") + w.label + " " + when, wf,
               color(w.col), right ? "right" : "left", "top", 6.6, 1.2, 0, 1.0);
        continue;
      }
      Box bx; bx.add(ax.X(s0), ax.ax_y(0)); bx.add(ax.X(s1), ax.ax_y(1));
      F.rect(bx, color(w.col, 0.09), 0.6, &clip);
      bool late = ax.X(s0) > ax.ax_x(0.55);       // a window starting late: its label ends at the right edge
      F.text(late ? ax.ax_x(1) - F.pt(4) : ax.X(s0) + F.pt(2), ax.ax_y(1) - F.pt(4 + 12 * (win_row++ + edge_row)),
             std::string(w.label) + " " + when, wf, color(w.col), late ? "right" : "left", "top", 6.6, 1.2, 0, 1.0);
      (std::string(w.key) == "Entry_Window_Min" ? buy_w : sell_w).push_back({s0, s1});
    }
    // grid: 15 minute verticals, price horizontals
    std::vector<double> xt;
    for(double m = std::ceil(x0 / 15) * 15; m <= xend; m += 15) xt.push_back(m);
    for(double m : xt) F.line({{ax.X(m), ax.ax_y(0)}, {ax.X(m), ax.ax_y(1)}}, 0.4, color(C_GRID), 0.8, {}, "butt", true, &clip);
    std::vector<double> yt = max_n_ticks(vol_top, ax.ymax, full ? 8 : 6);
    for(double y : yt) if(y >= vol_top && y <= ax.ymax)
      F.line({{ax.ax_x(0), ax.Y(y)}, {ax.ax_x(1), ax.Y(y)}}, 0.4, color(C_GRID), 0.8, {}, "butt", true, &clip);
    // volume bars (bottom), then candles
    double vmax = 0;
    for(size_t i : idx) if(std::isfinite(all[i].v)) vmax = std::max(vmax, all[i].v);
    double bw = std::max(2.0, (ax.X(5) - ax.X(0)) * 0.72);
    for(size_t i : idx) {
      const IBar &b = all[i];
      double x = ax.X(b.minute + 2.5);
      bool up = !(b.c < b.o);
      if(full && vmax > 0 && std::isfinite(b.v)) {
        Box vb; vb.add(x - bw / 2, ax.Y(ax.ymin)); vb.add(x + bw / 2, ax.Y(ax.ymin + (vol_top - ax.ymin) * b.v / vmax));
        F.rect(vb, color(up ? TC_UP : TC_DOWN, 0.28), 1.0, &clip);
      }
      F.line({{x, ax.Y(b.l)}, {x, ax.Y(b.h)}}, 0.9, color(up ? TC_UP : TC_DOWN), 2.0, {}, "butt", true, &clip);
      double y0 = ax.Y(std::min(b.o, b.c)), y1 = ax.Y(std::max(b.o, b.c));
      if(y1 - y0 < 1) y1 = y0 + 1;
      Box cb; cb.add(x - bw / 2, y0); cb.add(x + bw / 2, y1);
      F.rect(cb, color(up ? TC_UP : TC_DOWN), 2.1, &clip);
    }
    // the averages, VWAP 14 (as steps) and their flat runs to the right edge
    auto series = [&](const std::vector<double> &v, bool step) {
      std::vector<std::pair<double, double>> p;
      for(size_t k2 = 0; k2 < idx.size(); k2++) {
        size_t i = idx[k2];
        double x = ax.X(all[i].minute + 2.5);
        if(step && !p.empty() && std::isfinite(v[i])) p.push_back({x, p.back().second});
        p.push_back({x, std::isfinite(v[i]) ? ax.Y(v[i]) : NAN});
      }
      return p;
    };
    struct Ln { const std::vector<double> *v; const char *col; double w; bool step; };
    std::vector<Ln> lines = full ? std::vector<Ln>{{&t.ma200, TC_MA200, 1.0, false}, {&t.ma50, TC_MA50, 1.0, false},
                                                   {&t.ema20, TC_EMA20, 1.0, false}, {&t.ema9, TC_EMA9, 1.0, false},
                                                   {&t.vwap14, TC_VWAP, 1.2, true}}
                                 : std::vector<Ln>{{&t.ema20, TC_EMA20, 1.3, false}, {&t.ema9, TC_EMA9, 1.3, false},
                                                   {&t.vwap_day, TC_VWAP, 1.6, false}};
    for(auto ln : lines) {
      F.line(series(*ln.v, ln.step), ln.w, color(ln.col), 3.0, {}, "butt", true, &clip);
      double lv = (*ln.v)[idx.back()];
      if(std::isfinite(lv))
        F.line({{ax.X(lb.minute + 2.5), ax.Y(lv)}, {ax.ax_x(1), ax.Y(lv)}}, 0.8, color(ln.col, 0.3), 2.9, {}, "butt", true, &clip);
    }
    // Parabolic SAR dots: green under the price (uptrend), red over it
    for(size_t i : idx) if(full && std::isfinite(t.sar[i]) && t.sar[i] >= ax.ymin && t.sar[i] <= ax.ymax) {
      bool up = t.sar_tr[i] > 0;
      F.dot(ax.X(all[i].minute + 2.5), ax.Y(t.sar[i]), full ? 2.4 : 2.0, color(up ? TC_UP : TC_DOWN), color(up ? TC_UP : TC_DOWN), 0.2, 3.5);
    }
    // the last price: a dotted line and a tag on the right axis
    std::vector<std::tuple<double, std::string, const char *>> tags;   // (y px, text, color) for the right axis
    F.line({{ax.ax_x(0), ax.Y(lb.c)}, {ax.ax_x(1), ax.Y(lb.c)}}, 0.7, color(C_MUTED, 0.8), 3.1, {1, 2}, "butt", true, &clip);
    tags.push_back({ax.Y(lb.c), tc_price(lb.c), C_MUTED});
    // the session low: a grey dot with a leader and its price
    size_t lo_i = idx.front();
    for(size_t i : idx) if(all[i].l < all[lo_i].l) lo_i = i;
    if(full) {
      double lx = ax.X(all[lo_i].minute + 2.5), ly = ax.Y(all[lo_i].l);
      F.dot(lx, ly, 3.0, color("#8c8c8c"), color("#8c8c8c"), 0.2, 6);
      double ex = lx + F.pt(14), ey = ly - F.pt(10);
      F.line({{lx, ly}, {lx, ey}, {ex, ey}}, 0.6, color("#8c8c8c"), 6, {}, "butt", false);
      F.text(ex + F.pt(2), ey, tc_price(all[lo_i].l), Font{full ? 7.5 : 7}, color(C_MUTED), "left", "center", 6.1);
    }
    size_t hi_i = idx.front();
    for(size_t i : idx) if(all[i].h > all[hi_i].h) hi_i = i;
    {
      double hx = ax.X(all[hi_i].minute + 2.5), hy2 = ax.Y(all[hi_i].h);
      F.dot(hx, hy2, 4.5, color(C_PEAK), color("white"), 0.8, 6);
      F.text(hx + F.pt(5), hy2 + F.pt(4), "high " + tc_price(all[hi_i].h), Font{full ? 7.5 : 6.8}, color(C_PEAK), "left",
             "bottom", 6.1);
    }
    // the plan: prominent labelled lines, a tag on the right axis (equal prices share one tag), BUY / SELL markers;
    // a level outside the view gets an edge tag with an arrow instead of squeezing the bars
    std::vector<std::pair<double, std::pair<std::string, const char *>>> merged;   // price -> (words, color)
    for(auto &l : levels) {
      opt v = f(row, l.key);
      if(!v || !(full || on_card(l.word))) continue;
      bool in = *v >= ax.ymin && *v <= ax.ymax;
      if(in) F.line({{ax.ax_x(0), ax.Y(*v)}, {ax.ax_x(1), ax.Y(*v)}}, l.dashed ? 1.6 : 1.4, color(l.col, 0.9), 4.0,
                    l.dashed ? std::vector<double>{5, 3} : std::vector<double>{}, "butt", true, &clip);
      bool done = false;
      for(auto &m : merged) if(tc_price(m.first) == tc_price(*v)) { m.second.first += " / " + std::string(l.word); done = true; }
      if(!done) merged.push_back({*v, {l.word, l.col}});
    }
    for(auto &m : merged) {
      double v = m.first;
      std::string txt = m.second.first + " " + tc_price(v);
      if(v > ax.ymax) tags.push_back({ax.ax_y(1), txt + " \u2191", m.second.second});
      else if(v < ax.ymin) tags.push_back({ax.ax_y(0) + F.pt(6), txt + " \u2193", m.second.second});
      else tags.push_back({ax.Y(v), txt, m.second.second});
    }
    auto marker = [&](const std::vector<std::pair<double, double>> &ws, const char *key, const char *word, const char *col) {
      opt v = f(row, key);
      if(!v || ws.empty()) return;
      for(auto &w : ws) {
        double x = ax.X((w.first + w.second) / 2), y = ax.Y(*v);
        F.text(x, y, word, Font{full ? 8 : 6.5, true}, color("white"), "center", "center", 6.5, 1.2, 0, 1.6, color(col, 0.95));
      }
    };
    marker(buy_w, "Buy_Start", "BUY", TC_BUY);
    marker(sell_w, "Sell_Target_1", "SELL", TC_SELL);
    // right axis tags, stacked so they never overlap
    std::sort(tags.begin(), tags.end(), [](auto &a, auto &b) { return std::get<0>(a) > std::get<0>(b); });
    double gap = F.pt(full ? 12.5 : 10.5), prev = INFINITY;
    for(auto &tg : tags) {
      double y = std::min(std::get<0>(tg), prev - gap);
      prev = y;
      F.text(ax.ax_x(1) + F.pt(4), y, std::get<1>(tg), Font{full ? 8.5 : 7, true}, color("white"), "left", "center", 7, 1.2, 0, 1.4,
             color(std::get<2>(tg), 0.95));
      if(std::fabs(y - std::get<0>(tg)) > 1)        // a leader from the level to its moved tag
        F.line({{ax.ax_x(1), std::get<0>(tg)}, {ax.ax_x(1) + F.pt(4), y}}, 0.5, color(std::get<2>(tg)), 7, {}, "butt", false);
    }
    // the left axis prices and the frame
    for(double y : yt) if(y >= vol_top && y <= ax.ymax)
      F.text(ax.ax_x(0) - F.pt(4), ax.Y(y), tc_price(y), Font{full ? 8 : 6.8}, color(C_MUTED), "right", "center");
    auto frame = [&](const Axes &a) {
      F.line({{a.ax_x(0), a.ax_y(0)}, {a.ax_x(1), a.ax_y(0)}, {a.ax_x(1), a.ax_y(1)}, {a.ax_x(0), a.ax_y(1)}, {a.ax_x(0), a.ax_y(0)}},
             0.6, color("#bdbcb6"), 8, {}, "butt", false);
    };
    frame(ax);
    // the header: ticker, last and change; the extended session's last and change; interval; O H L C; legend lines
    double hy = head_top * F.H(), lx0 = L * F.W();
    Font big{full ? 14 : 10.5, true}, mid{full ? 10.5 : 7.8}, sm{full ? 8.8 : 7};
    bool ext_now = lb.minute < 570 || lb.minute >= 960;
    double base_last = lb.c, ref = all[idx.front()].o;
    if(closes.size() >= 1) base_last = closes.back().second;
    if(closes.size() >= 2) ref = closes[closes.size() - 2].second;
    Box b1 = F.text(lx0, hy, str(row, "Ticker"), big, color(C_INK), "left", "top");
    double cx = b1.x1 + F.pt(8);
    auto chg = [&](double last, double base, double x) {
      double d = last - base, p = base ? d / base * 100 : 0;
      const char *col = d >= 0 ? TC_UP : TC_DOWN;
      Box b = F.text(x, hy - F.pt(2), tc_price(last) + "  " + tc_signed(d, std::fabs(d) >= 1 ? 2 : 4) + "  " + tc_signed(p, 2) + "%",
                     mid, color(col), "left", "top");
      return b.x1;
    };
    cx = chg(base_last, ref, cx);
    {
      std::string state = truthy(row, "Entry_State") ? py_obj_str(get(row, "Entry_State")) : "";
      std::string trend = truthy(row, "Intraday_Trend") ? py_obj_str(get(row, "Intraday_Trend")) : "";
      if(!state.empty() || !trend.empty()) {
        std::string st = "intraday - " + state + (trend.empty() ? "" : "; " + trend) + (truthy(row, "Peak_Broken") ? " - peak broken" : "");
        F.text(full ? R * F.W() : L * F.W(), full ? hy - F.pt(22) : hy - F.pt(27), st, sm, color(C_MUTED), full ? "right" : "left", "top");   // the old chart's title
      }
    }
    if(ext_now && std::isfinite(base_last)) {
      Box bp = F.text(cx + F.pt(14), hy - F.pt(2), lb.minute < 570 ? "Pre:" : "Post:", mid, color(C_MUTED), "left", "top");
      chg(lb.c, base_last, bp.x1 + F.pt(4));
    }
    double row2 = hy - F.pt(full ? 22 : 15);
    double tx = lx0;
    if(full) {                                     // the chart's own period only (the owner 11/04: no period list)
      Box b = F.text(tx, row2, "5m", Font{sm.size, true}, color(C_INK), "left", "top", 3, 1.2, 0, 1.2, color("#e9e7f5"));
      tx = b.x1 + F.pt(10);
    }
    if(full) {
      double d = lb.c - lb.o;
      const char *col = d >= 0 ? TC_UP : TC_DOWN;
      std::string ohlc = "O " + tc_price(lb.o) + "   H " + tc_price(lb.h) + "   L " + tc_price(lb.l) + "   C " + tc_price(lb.c) +
                         "   " + tc_signed(d, std::fabs(d) >= 1 ? 2 : 4) + "   Vol " + fmtf(lb.v, 0);
      F.text(tx + F.pt(10), row2, ohlc, sm, color(col), "left", "top");
    }
    double ly = full ? row2 - F.pt(14) : row2;
    struct Leg { std::string head; std::vector<std::pair<std::string, std::pair<const std::vector<double> *, const char *>>> vals; };
    std::vector<Leg> legs = !full ? std::vector<Leg>{
      {"", {{"EMA 9", {&t.ema9, TC_EMA9}}, {"EMA 20", {&t.ema20, TC_EMA20}}, {"VWAP", {&t.vwap_day, TC_VWAP}}}}} : std::vector<Leg>{
      {"", {{"EMA9", {&t.ema9, TC_EMA9}}, {"EMA20", {&t.ema20, TC_EMA20}}, {"MA50", {&t.ma50, TC_MA50}},
            {"MA200", {&t.ma200, TC_MA200}}, {"VWAP14", {&t.vwap14, TC_VWAP}},
            {"SAR", {&t.sar, t.sar_tr[idx.back()] > 0 ? TC_UP : TC_DOWN}}}}};
    for(auto &lg : legs) {
      bool any = false;
      for(auto &kv : lg.vals) any = any || std::isfinite((*kv.second.first)[idx.back()]);
      if(!any) continue;                          // nothing warmed up yet: no legend line
      double x = lx0;
      if(!lg.head.empty()) x = F.text(lx0, ly, lg.head, sm, color(C_MUTED), "left", "top").x1 + F.pt(8);
      for(auto &kv : lg.vals) {
        double v = (*kv.second.first)[idx.back()];
        if(!std::isfinite(v)) continue;           // not enough bars yet: the line is not drawn, so it is not listed
        Box bb = F.text(x, ly, kv.first + ": " + tc_price(v), sm, color(kv.second.second), "left", "top");
        x = bb.x1 + F.pt(12);
      }
      ly -= F.pt(full ? 12 : 11.5);
    }
    // lower panels (full chart)
    std::vector<Axes> lower;
    if(full) {
      struct P { double b, t; };
      std::vector<P> ps = {{0.27, 0.38}, {0.155, 0.255}, {0.06, 0.14}};
      for(auto &p : ps) { lower.emplace_back(F, L, p.b, R, p.t); lower.back().xmin = x0; lower.back().xmax = xend; }
      // MACD (12,26,9): 4 color histogram, MACD and signal lines
      Axes &m = lower[0];
      double mlo = INFINITY, mhi = -INFINITY;
      for(size_t i : idx) for(double v : {t.macd[i], t.sig[i], t.hist[i]}) if(std::isfinite(v)) { mlo = std::min(mlo, v); mhi = std::max(mhi, v); }
      if(!(mhi > mlo)) { mlo = -1; mhi = 1; }
      double mp = (mhi - mlo) * 0.08; m.ymin = mlo - mp; m.ymax = mhi + mp;
      Box mc = m.box();
      for(double mm : xt) F.line({{m.X(mm), m.ax_y(0)}, {m.X(mm), m.ax_y(1)}}, 0.4, color(C_GRID), 0.8, {}, "butt", true, &mc);
      if(m.ymin < 0 && m.ymax > 0) F.line({{m.ax_x(0), m.Y(0)}, {m.ax_x(1), m.Y(0)}}, 0.5, color("#bdbcb6"), 1, {}, "butt", true, &mc);
      double prevh = NaN;
      for(size_t i : idx) {
        double h = t.hist[i];
        if(!std::isfinite(h)) { prevh = h; continue; }
        bool rising = std::isfinite(prevh) ? h >= prevh : true;
        const char *col = h >= 0 ? (rising ? "#138a3e" : "#8fd4a6") : (rising ? "#f2a7a7" : "#c62828");
        double x = m.X(all[i].minute + 2.5);
        Box hb; hb.add(x - bw / 2, m.Y(0)); hb.add(x + bw / 2, m.Y(h));
        F.rect(hb, color(col), 2, &mc);
        prevh = h;
      }
      auto mser = [&](Axes &a, const std::vector<double> &v) {
        std::vector<std::pair<double, double>> p;
        for(size_t i : idx) p.push_back({a.X(all[i].minute + 2.5), std::isfinite(v[i]) ? a.Y(v[i]) : NAN});
        return p;
      };
      F.line(mser(m, t.macd), 1.0, color("#1f5fd6"), 3, {}, "butt", true, &mc);
      F.line(mser(m, t.sig), 1.0, color("#ef8a17"), 3, {}, "butt", true, &mc);
      frame(m);
      size_t li = idx.back();
      F.text(m.ax_x(0) + F.pt(3), m.ax_y(1) - F.pt(2), "MACD (12,26,9)  MACD: " + tc_price(t.macd[li]) + "  Signal: " +
             tc_price(t.sig[li]) + "  Hist: " + tc_price(t.hist[li]), Font{7}, color(C_MUTED), "left", "top", 9);
      // StochRSI (3,3,14,14): %K, %D, the 80 / 20 band
      Axes &s = lower[1];
      s.ymin = 0; s.ymax = 100;
      Box sc = s.box();
      Box band; band.add(s.ax_x(0), s.Y(20)); band.add(s.ax_x(1), s.Y(80));
      F.rect(band, color(TC_BAND), 0.5, &sc);
      for(double mm : xt) F.line({{s.X(mm), s.ax_y(0)}, {s.X(mm), s.ax_y(1)}}, 0.4, color(C_GRID), 0.8, {}, "butt", true, &sc);
      for(double lvl : {20.0, 80.0}) F.line({{s.ax_x(0), s.Y(lvl)}, {s.ax_x(1), s.Y(lvl)}}, 0.5, color("#9e9ab8"), 1, {3, 2}, "butt", true, &sc);
      F.line(mser(s, t.k), 1.0, color(TC_K), 3, {}, "butt", true, &sc);
      F.line(mser(s, t.d), 1.0, color(TC_D), 3, {}, "butt", true, &sc);
      frame(s);
      F.text(s.ax_x(0) + F.pt(3), s.ax_y(1) - F.pt(2), "StochRSI (3,3,14,14)  %K: " + fmtf(t.k[li], 1) + "  %D: " + fmtf(t.d[li], 1),
             Font{7}, color(C_MUTED), "left", "top", 9);
      // ADX (14)
      Axes &a = lower[2];
      double alo = INFINITY, ahi = -INFINITY;
      for(size_t i : idx) if(std::isfinite(t.adx[i])) { alo = std::min(alo, t.adx[i]); ahi = std::max(ahi, t.adx[i]); }
      if(!(ahi > alo)) { alo = 0; ahi = 50; }
      a.ymin = std::max(0.0, alo - 3); a.ymax = ahi + 3;
      Box acb = a.box();
      for(double mm : xt) F.line({{a.X(mm), a.ax_y(0)}, {a.X(mm), a.ax_y(1)}}, 0.4, color(C_GRID), 0.8, {}, "butt", true, &acb);
      F.line(mser(a, t.adx), 1.1, color(TC_ADX), 3, {}, "butt", true, &acb);
      frame(a);
      F.text(a.ax_x(0) + F.pt(3), a.ax_y(1) - F.pt(2), "ADX (14)  ADX: " + fmtf(t.adx[li], 1), Font{7}, color(C_MUTED), "left", "top", 9);
    }
    // the time axis (ET) under the lowest panel: the step from the room a label needs (never overlapping), and the
    // session times (04:00, 09:30, 16:00, 20:00) always labelled
    const Axes &bot = full ? lower.back() : ax;
    Font tf{full ? 8.0 : 6.8};
    for(auto &lab : tc_time_labels(x0, xend, bot.X(x0 + 1) - bot.X(x0), F.measure("00:00", tf).w + F.pt(full ? 10 : 8)))
      F.text(bot.X(lab), bot.ax_y(0) - F.pt(4), tc_clock(lab), tf, color(C_MUTED), "center", "top");
    {
      std::string upd = "5 min bars to " + tc_clock(lb.minute + 5) + " ET";
      if(now_minute >= 0) {
        int cad = tc_cadence(now_minute);
        upd += "  \u00b7  next update ~" + tc_clock(tc_next_update(now_minute)) + (cad > 5 ? " (every " + std::to_string(cad) + " min now)" : "");
      }
      F.text(L * F.W(), bot.ax_y(0) - F.pt(full ? 16 : 13), upd, Font{full ? 7.5 : 6.2}, color(C_MUTED), "left", "top");
    }
    // the disclaimer: on the note's line (full chart), its own line under it on the small card (no room beside it)
    F.text(R * F.W(), bot.ax_y(0) - F.pt(full ? 16 : 23), CHART_DISCLAIMER, Font{full ? 7.5 : 6.2}, color(C_MUTED), "right", "top");
    // the whole canvas is the saved area
    F.line({{0, 0}, {F.W(), 0}, {F.W(), F.H()}, {0, F.H()}, {0, 0}}, 0.1, color("white"), 0, {}, "butt", false);
    Box crop;
    if(!F.save(path, &crop)) return false;
    if(!full && small_info) {                     // where the card's level lines landed (the tests, the docs)
      ChartInfo &ci = *small_info;
      ci = ChartInfo();
      ci.width = (int)std::lround(crop.w()); ci.height = (int)std::lround(crop.h());
      ci.plot_x0 = ax.ax_x(0) - crop.x0; ci.plot_x1 = ax.ax_x(1) - crop.x0;
      for(auto &l : levels) {
        opt v = f(row, l.key);
        if(!v || !on_card(l.word) || !(*v >= ax.ymin && *v <= ax.ymax)) continue;
        ci.levels.push_back({l.word, *v, crop.y1 - ax.Y(*v), l.col});
      }
    }
    return true;
  };
  bool ok = draw(false, small_path);
  bool okf = draw(true, full_path);
  return ok && okf;
}


// public_charts.plan_chart: one pick's plan on its session's axis, in % from the start price
bool plan_chart(const Row &row, const std::string &path, const std::string &phase, int now_minute, double dpi, ChartInfo *info) {
  double lo, hi;
  if(phase == "pre") { lo = 4 * 60; hi = 9 * 60 + 30; }
  else if(phase == "regular") { lo = 9 * 60 + 30; hi = 16 * 60; }
  else if(phase == "post") { lo = 16 * 60; hi = 20 * 60; }
  else return false;
  opt buy = f(get(row, "Buy_Start"));
  if(!buy || !*buy) return false;
  Row s = scrub(row);
  auto pctof = [&](const char *k) -> opt { opt v = f(get(row, k)); if(!v) return std::nullopt; return 100 * (*v / *buy - 1); };
  Fig F(9, 5.2, dpi);
  Axes ax(F, 0.125, 0.11, 0.86, 0.88);
  struct Lv { const char *key, *col, *ls, *label; };
  std::vector<Lv> levels = {{"Buy_Start", "#0ca30c", "-", "Start"}, {"Stop_Exit", "#000000", "-", "Stop"},   // no Add line (D20)
                           
                            {"Sell_Target_1", "#eb6834", "--", "Sell T1"}, {"Sell_Target_2", "#eb6834", "--", "Sell T2"},
                            {"Sell_Target_3", "#eb6834", "--", "Sell T3"}, {"Sell_Target_4", "#eb6834", ":", "Peak T4"}};
  std::vector<std::tuple<double, const Lv *>> lines;
  std::vector<double> ys;
  for(auto &l : levels) {
    opt v = std::string(l.key) == "Buy_Start" ? opt(0.0) : pctof(l.key);
    if(!v) continue;
    ys.push_back(*v);
    lines.push_back({*v, &l});
  }
  if(ys.empty()) return false;
  std::string prefix = phase == "pre" ? "PM_" : phase == "post" ? "AH_" : "";
  struct Sp { std::string key; const char *col, *label; };
  std::vector<Sp> spans = !prefix.empty() ? std::vector<Sp>{{prefix + "Buy_Window_Min", "#2a78d6", "buy (low)"}, {prefix + "Sell_Window_Min", "#eb6834", "sell (high)"}}
                                          : std::vector<Sp>{{"Entry_Window_Min", "#2a78d6", "buy (low)"}, {"Peak_Window_Min", "#eb6834", "peak (high)"},
                                                            {"Bounce_Window_Min", "#6250d6", "bounce"}};
  std::map<std::string, std::pair<double, double>> wins;
  std::vector<std::tuple<double, double, const char *>> shades;
  for(auto &sp : spans) {
    const json &w = get(s, sp.key);
    if(!w.is_array() || w.size() != 2 || w[1].get<double>() < w[0].get<double>()) continue;
    double a = std::max(w[0].get<double>(), lo), b = std::min(w[1].get<double>(), hi);
    if(b > a) { wins[sp.label] = {a, b}; shades.push_back({a, b, sp.col}); }
  }
  // OSA's typical path (cosine ease between the knots) and its usual range
  bool learned = !wins.empty();
  std::vector<double> grid, mid, lowv, highv;
  opt add = pctof("Add_Price"), t1 = pctof("Sell_Target_1"), t2 = pctof("Sell_Target_2"), t4 = pctof("Sell_Target_4"), ref = pctof("Reference_Price");
  if(add && t1 && t2) {
    auto bwi = wins.find("buy (low)");
    double span = hi - lo;
    double bx = bwi != wins.end() ? (bwi->second.first + bwi->second.second) / 2 : lo + 0.3 * span;
    opt sxw;
    for(auto &kv : wins) {
      if(kv.first == "buy (low)") continue;
      double c = (kv.second.first + kv.second.second) / 2;
      if(bwi == wins.end() || c > (bwi->second.first + bwi->second.second) / 2) { sxw = c; break; }
    }
    double sx = sxw ? *sxw : std::max(bx + 0.3 * span, lo + 0.65 * span);
    sx = std::min(std::max(sx, bx + 0.1 * span), hi - 0.03 * span);
    double open_v = ref ? *ref : 0.0, dip = *add / 2, top = (*t1 + *t2) / 2, end = (*t1 + dip) / 2, peak = t4 ? *t4 : *t2;
    double knots[4][4] = {{lo, open_v, open_v, open_v}, {bx, dip, *add, 0.0}, {sx, top, *t1, peak},
                          {hi, end, end - std::fabs(top - dip) / 4, end + std::fabs(top - dip) / 4}};
    for(int i = 0; i < 200; i++) {
      double g = lo + (hi - lo) * i / 199.0;
      grid.push_back(g);
      double v[3] = {0, 0, 0};
      for(int k = 0; k < 3; k++) {
        double x0 = knots[k][0], x1 = knots[k + 1][0];
        if(g >= x0 && g <= x1) {
          double t = x1 > x0 ? (g - x0) / (x1 - x0) : 0;
          for(int c = 0; c < 3; c++) v[c] = knots[k][1 + c] + (knots[k + 1][1 + c] - knots[k][1 + c]) * (1 - std::cos(M_PI * t)) / 2;
        }
      }
      mid.push_back(v[0]);
      lowv.push_back(std::min(v[1], v[2]));
      highv.push_back(std::max(v[1], v[2]));
    }
    ys.push_back(*std::min_element(lowv.begin(), lowv.end()));
    ys.push_back(*std::max_element(highv.begin(), highv.end()));
  }
  double ymin = *std::min_element(ys.begin(), ys.end()), ymax = *std::max_element(ys.begin(), ys.end());
  ax.xmin = lo; ax.xmax = hi; ax.ymin = ymin - 1.5; ax.ymax = ymax + 1.5;
  Box clip = ax.box();
  // grid, spines
  int step = hi - lo <= 400 ? 30 : 60, ilo = (int)lo, ihi = (int)hi;
  std::vector<std::pair<double, std::string>> ticks;
  for(int t = ilo - ilo % step + (ilo % step ? step : 0); t <= ihi; t += step) {
    char b[16];
    snprintf(b, sizeof(b), "%d:%02d%s", ((t % 1440) / 60 - 1 + 12) % 12 + 1, t % 60, t % 1440 < 720 ? "a" : "p");
    ticks.push_back({(double)t, b});
  }
  for(auto &t : ticks) F.line({{ax.X(t.first), ax.ax_y(0)}, {ax.X(t.first), ax.ax_y(1)}}, 0.6, color("#e5e4df"), 0.5, {}, "butt", true, &clip);
  std::vector<double> yt = max_n_ticks(ax.ymin, ax.ymax, 9);
  std::vector<std::string> yl = scalar_labels(yt);
  for(size_t i = 0; i < yt.size(); i++) {
    if(yt[i] < ax.ymin || yt[i] > ax.ymax) continue;
    F.line({{ax.ax_x(0), ax.Y(yt[i])}, {ax.ax_x(1), ax.Y(yt[i])}}, 0.6, color("#e5e4df"), 0.5, {}, "butt", true, &clip);
    F.line({{ax.ax_x(0), ax.Y(yt[i])}, {ax.ax_x(0) - F.pt(3.5), ax.Y(yt[i])}}, 0.8, color("#000000"), 2.6, {}, "butt", false);
    F.text(ax.ax_x(0) - F.pt(5.5), ax.Y(yt[i]), yl[i], Font{10}, color("#000000"), "right", "center");
  }
  for(auto &t : ticks) {
    F.line({{ax.X(t.first), ax.ax_y(0)}, {ax.X(t.first), ax.ax_y(0) - F.pt(3.5)}}, 0.8, color("#000000"), 2.6, {}, "butt", false);
    F.text(ax.X(t.first), ax.ax_y(0) - F.pt(5.5), t.second, Font{7}, color("#000000"), "center", "top");
  }
  F.line({{ax.ax_x(0), ax.ax_y(0)}, {ax.ax_x(1), ax.ax_y(0)}}, 0.8, color("#000000"), 2.5, {}, "projecting", false);
  F.line({{ax.ax_x(0), ax.ax_y(0)}, {ax.ax_x(0), ax.ax_y(1)}}, 0.8, color("#000000"), 2.5, {}, "projecting", false);
  for(auto &sh : shades) {
    Box b;
    b.add(ax.X(std::get<0>(sh)), ax.ax_y(0));
    b.add(ax.X(std::get<1>(sh)), ax.ax_y(1));
    F.rect(b, color(std::get<2>(sh), 0.10), 1, &clip);
  }
  for(auto &l : lines) {
    double v = std::get<0>(l);
    const Lv *lv = std::get<1>(l);
    F.line({{ax.ax_x(0), ax.Y(v)}, {ax.ax_x(1), ax.Y(v)}}, 1.0, color(lv->col, 0.8), 2, dashes(lv->ls, 1.0), "butt", true, &clip);
    char b[64];
    snprintf(b, sizeof(b), " %s %s%%", lv->label, (v >= 0 ? "+" + fmtf(v, 1) : fmtf(v, 1)).c_str());
    F.text(ax.X(hi), ax.Y(v), b, Font{7}, color(lv->col), "left", "center", 3);
  }
  if(!grid.empty()) {
    std::vector<std::pair<double, double>> poly;
    for(size_t i = 0; i < grid.size(); i++) poly.push_back({ax.X(grid[i]), ax.Y(lowv[i])});
    for(size_t i = grid.size(); i-- > 0;) poly.push_back({ax.X(grid[i]), ax.Y(highv[i])});
    RGBA c = color("#1f5fd6", 0.10);
    F.add(1, [=, &F](cairo_t *cr) {
      double Hh = F.H();
      cairo_save(cr);
      cairo_rectangle(cr, clip.x0, Hh - clip.y1, clip.w(), clip.h());
      cairo_clip(cr);
      cairo_new_path(cr);
      for(size_t i = 0; i < poly.size(); i++) {
        if(i == 0) cairo_move_to(cr, poly[i].first, Hh - poly[i].second); else cairo_line_to(cr, poly[i].first, Hh - poly[i].second);
      }
      cairo_close_path(cr);
      cairo_set_source_rgba(cr, c.r, c.g, c.b, c.a);
      cairo_fill(cr);
      cairo_restore(cr);
    }, Box());
    std::vector<std::pair<double, double>> pts;
    for(size_t i = 0; i < grid.size(); i++) pts.push_back({ax.X(grid[i]), ax.Y(mid[i])});
    F.line(pts, 1.6, color("#1f5fd6", 0.85), 3, {}, "projecting", true, &clip);
  }
  // the window labels (staggered when close)
  double top_y = ymax + 1.2, step_y = (ymax - ymin) * 0.05 + 0.3;
  std::vector<std::pair<std::string, std::pair<double, double>>> ws(wins.begin(), wins.end());
  std::sort(ws.begin(), ws.end(), [](auto &a, auto &b) { return a.second.first < b.second.first; });
  opt last_a;
  int row_n = 0;
  for(auto &kv : ws) {
    double a = kv.second.first;
    const char *col = kv.first == "buy (low)" ? "#2a78d6" : kv.first == "bounce" ? "#6250d6" : "#eb6834";
    row_n = last_a && a - *last_a < 0.12 * (hi - lo) ? row_n + 1 : 0;
    last_a = a;
    F.text(ax.X(a), ax.Y(top_y - row_n * step_y), " " + kv.first, Font{7}, color(col), "left", "top", 3);
  }
  if(!learned)
    F.text(ax.X((lo + hi) / 2), ax.Y(ymax + 1.2), "no learned window: the path is the usual shape, trade the levels", Font{7, false, true},
           color("#52514e"), "center", "top", 3);
  if(now_minute >= 0) {
    double m = now_minute;
    if(lo <= m && m <= hi) {
      F.line({{ax.X(m), ax.ax_y(0)}, {ax.X(m), ax.ax_y(1)}}, 0.8, color("#0b0b0b"), 4, {}, "butt", true, &clip);
      F.text(ax.X(m), ax.Y(ymin - 1.0), " now", Font{7}, color("#0b0b0b"), "left", "bottom", 4);
    }
  }
  std::string state = truthy(get(row, "Entry_State")) ? py_obj_str(get(row, "Entry_State")) : "";
  std::string trend = truthy(get(row, "Intraday_Trend")) ? py_obj_str(get(row, "Intraday_Trend")) : "";
  std::string pname = phase == "pre" ? "pre-market" : phase == "regular" ? "day" : "after hours";
  std::string title = py_obj_str(get(row, "Ticker")) + " plan (" + pname + ") - " + state + "; " + trend;
  while(!title.empty() && (title.back() == ';' || title.back() == ' ' || title.back() == '-')) title.pop_back();
  F.text(ax.ax_x(0), ax.ax_y(1) + F.pt(6), title, Font{11}, color("#0b0b0b"), "left", "bottom", 3);
  F.text(ax.ax_x(0) - F.pt(40), (ax.ax_y(0) + ax.ax_y(1)) / 2, "% from the start price", Font{10}, color("#000000"), "center", "center", 3, 1.2, 90);
  if(!grid.empty()) {                     // ax.legend(loc='lower left', fontsize=7, framealpha=0.85)
    double em = F.pt(7), pad = 0.4 * em, gap = 0.5 * em, hl = 2.0 * em, tp = 0.8 * em;
    TextLayout a = F.measure("usual range", Font{7}), b = F.measure("OSA's typical path (learned)", Font{7});
    double rowh = std::max(a.h, b.h), w = hl + tp + std::max(a.w, b.w) + 2 * pad, h = 2 * rowh + 0.5 * em + 2 * pad;
    double x0 = ax.ax_x(0) + gap, y0 = ax.ax_y(0) + gap;
    Box fb; fb.add(x0, y0); fb.add(x0 + w, y0 + h);
    F.rect(fb, color("#ffffff", 0.85), 5);
    F.line({{fb.x0, fb.y0}, {fb.x1, fb.y0}, {fb.x1, fb.y1}, {fb.x0, fb.y1}, {fb.x0, fb.y0}}, 0.8, color("#cccccc", 0.85), 5.05, {}, "butt", false);
    double ytop = fb.y1 - pad - rowh / 2, ybot = ytop - rowh - 0.5 * em;
    Box sw; sw.add(x0 + pad, ytop - 0.35 * em); sw.add(x0 + pad + hl, ytop + 0.35 * em);
    F.rect(sw, color("#1f5fd6", 0.10), 5.1);
    F.line({{sw.x0, sw.y0}, {sw.x1, sw.y0}, {sw.x1, sw.y1}, {sw.x0, sw.y1}, {sw.x0, sw.y0}}, 0.5, color("#1f5fd6", 0.10), 5.1, {}, "butt", false);
    F.text(x0 + pad + hl + tp, ytop, "usual range", Font{7}, color("#0b0b0b"), "left", "center", 5.1);
    F.line({{x0 + pad, ybot}, {x0 + pad + hl, ybot}}, 1.6, color("#1f5fd6", 0.85), 5.1, {}, "butt", false);
    F.text(x0 + pad + hl + tp, ybot, "OSA's typical path (learned)", Font{7}, color("#0b0b0b"), "left", "center", 5.1);
  }
  F.text(F.W() * 0.99, F.H() * 0.01, CHART_DISCLAIMER, Font{7}, color("#52514e"), "right", "bottom", 3);
  Box crop;
  if(!F.save(path, &crop)) return false;
  if(info) {                                     // where the level lines landed (the tests, the docs)
    *info = ChartInfo();
    info->width = (int)std::lround(crop.w()); info->height = (int)std::lround(crop.h());
    info->plot_x0 = ax.ax_x(0) - crop.x0; info->plot_x1 = ax.ax_x(1) - crop.x0;
    for(auto &l : lines)
      info->levels.push_back({std::get<1>(l)->label, std::get<0>(l), crop.y1 - ax.Y(std::get<0>(l)), std::get<1>(l)->col});
  }
  return true;
}


// ---- the charts of a list -----------------------------------------------------------------------------------------

std::string charts_dir(const std::string &data_root) { return data_root + "/screeners/sip/reports/charts"; }
std::string archive_charts_dir(const std::string &data_root) { return data_root + "/screeners/sip/reports/archive/charts"; }

namespace {
bool ticker_ok(const std::string &t) {
  static const std::regex re(R"([A-Za-z0-9.\-]{1,12})");
  return std::regex_match(t, re);
}
}  // namespace

void write_intraday_charts(const std::string &data_root, const std::vector<Row *> &rows, const sip::Pool &P,
                           const sip::Clock &c, const std::string &stamp, const std::string &phase, const DrawOptions &opt,
                           DrawResult &out) {
  if(rows.empty()) return;
  const std::string rel = "screeners/sip/reports/charts/", arel = "screeners/sip/reports/archive/charts/";
  std::error_code ec;
  std::filesystem::create_directories(charts_dir(data_root), ec);
  if(opt.archive) std::filesystem::create_directories(archive_charts_dir(data_root), ec);
  for(Row *r : rows) {
    std::string t = str(*r, "Ticker");
    if(!ticker_ok(t)) continue;
    const Frame *b = P.bars_of(*r);
    if(!b || b->empty()) continue;
    Frame s = sip::today_session(*b, c.day);
    if(s.empty()) continue;
    std::string name = t + "_intraday" + (phase.empty() ? "" : "_" + phase) + ".png";
    std::string full = name.substr(0, name.size() - 4) + "_full.png";   // the enlarged chart
    bool ok = false;
    try {
      ok = trade_chart(*r, *b, s.front().day, phase, data_root + "/" + rel + name, data_root + "/" + rel + full, opt.dpi,
                       c.day == s.front().day ? c.minute : -1);
    } catch(const std::exception &) { ok = false; }
    if(!ok) { out.failed++; continue; }
    (*r)["Chart"] = name;
    out.intraday++;
    out.files.push_back(rel + name);
    out.files.push_back(rel + full);
    if(opt.archive) {                              // the dated copy (the old OSA: archive/charts/<T>_intraday_<stamp>.png)
      std::string arc = t + "_intraday_" + stamp + ".png";
      std::error_code ec2;
      std::filesystem::copy_file(data_root + "/" + rel + name, data_root + "/" + arel + arc,
                                 std::filesystem::copy_options::overwrite_existing, ec2);
      if(!ec2) out.files.push_back(arel + arc);
    }
  }
}

void write_plan_charts(const std::string &data_root, const std::vector<Row> &rows, const std::string &list,
                       const sip::Clock &c, const DrawOptions &opt, DrawResult &out) {
  if(!opt.plan) return;
  if(list != "pre" && list != "regular" && list != "post" && list != "blended") return;
  const std::string rel = "screeners/sip/reports/charts/";
  std::error_code ec;
  std::filesystem::create_directories(charts_dir(data_root), ec);
  for(auto &r : rows) {
    if(!truthy(get(r, "Ticker"))) continue;
    std::string t = py_obj_str(get(r, "Ticker"));
    if(!ticker_ok(t)) continue;
    std::string name = t + "_plan_" + list + "_public.png";
    bool ok = false;
    try { ok = plan_chart(r, data_root + "/" + rel + name, list == "blended" ? "regular" : list, c.minute, opt.dpi); }
    catch(const std::exception &) { ok = false; }
    if(!ok) { out.failed++; continue; }
    out.plan++;
    out.files.push_back(rel + name);
  }
}

}  // namespace osa::charts
