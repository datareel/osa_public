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

// sip_run_trade_chart.h - the SIP per-pick trading charts (the owner 2026-11-04: "All our full charts need to look like the
// following", "with the displayed smaller chart looking like the following", "with clearly marked buy, sell, stop
// targets", "include SAR data"). Two PNGs per pick from the same drawing:
//   small  <TICKER>_intraday[_<phase>].png       the card chart: header, candles, EMA 9 / 20, MA 50 / 200, VWAP 14,
//                                                Parabolic SAR, volume, the session low, the plan levels and windows
//   full   <TICKER>_intraday[_<phase>]_full.png   the same price panel plus MACD (12,26,9), StochRSI (3,3,14,14) and
//                                                ADX (14) panels (the enlarged view)
// Every indicator is computed here from the run's own 5 minute bars (the whole history, so the long averages are
// warm), with the model's own Parabolic SAR / MACD / RSI / ADX (osa_core_lib indicators). Our own colors, no names.
#ifndef SIP_RUN_TRADE_CHART_H
#define SIP_RUN_TRADE_CHART_H

// included by sip_run_charts.h (it uses that file's helpers and colors)

namespace siprun {

static const char *TC_UP = "#16a34a", *TC_DOWN = "#dc2626", *TC_UP_SOFT = "#86d3a0", *TC_DOWN_SOFT = "#f2a7a7",
                  *TC_EMA9 = "#9B9B9B", *TC_EMA20 = "#BD10E0", *TC_MA50 = "#4A90E2", *TC_MA200 = "#000000",   // the owner 11/04
                  *TC_VWAP = "#F5A623", *TC_EXT = "#f3f0fb", *TC_BUY = "#0ca30c", *TC_STOP = "#d0191b",
                  *TC_SELL = "#e8590c", *TC_K = "#1f5fd6", *TC_D = "#ef8a17", *TC_ADX = "#d0191b", *TC_BAND = "#efeafb";

struct TradeCols {
  std::vector<double> ema9, ema20, ma50, ma200, vwap14, vwap_day, sar, macd, sig, hist, k, d, adx;
  std::vector<int> sar_tr;
};

inline std::vector<double> tc_sma(const std::vector<double> &v, int n) {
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
inline TradeCols trade_cols(const Frame &all) {
  osacore::Bars b;
  for(auto &x : all) b.push(ymd_iso(x.day), x.o, x.h, x.l, x.c, x.v);
  osacore::Ind ind = osacore::indicators(b);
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

inline std::string tc_price(double v) {
  if(!std::isfinite(v)) return "-";
  double a = std::fabs(v);
  return fmtf(v, a >= 100 ? 2 : a >= 1 ? 2 : a >= 0.1 ? 4 : 6);
}
inline std::string tc_signed(double v, int dec) { return (v >= 0 ? "+" : "") + fmtf(v, dec); }
inline std::string tc_clock(double m) {
  int mm = (int)std::lround(m); char b[8]; snprintf(b, sizeof(b), "%02d:%02d", mm / 60 % 24, mm % 60); return b;
}

// The SIP manager's cadence (python/osa_sip/osa_sip/manager.py DEFAULTS windows): [from, to) minutes, every N minutes
inline int tc_cadence(int minute) {
  const char *q = std::getenv("OSA_SIP_QUICK_CHARTS");   // the 5 minute chart refresh between runs (on unless 'off')
  if(!(q && std::string(q) == "off") && minute >= 240 && minute < 1200) return 5;
  static const int W[][3] = {{240, 420, 30}, {420, 570, 15}, {570, 630, 5}, {630, 900, 15}, {900, 990, 5}, {990, 1200, 30}};
  for(auto &w : W) if(minute >= w[0] && minute < w[1]) return w[2];
  return 30;
}
// The time axis labels: the smallest step (15, 30, 60, 120, 240 min) whose labels are at least `label_px` apart at
// `px_per_min`, plus the session boundaries (04:00, 09:30, 16:00, 20:00) in range; a step label too close to a
// boundary label is dropped (the boundary wins). Shared with trade_chart.py (time_labels).
inline std::vector<double> tc_time_labels(double x0, double xend, double px_per_min, double label_px) {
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

// The next run's slot after `minute` and roughly when its charts land on the site (a run takes ~2-3 min plus the upload)
inline int tc_next_update(int minute) {
  const char *q = std::getenv("OSA_SIP_QUICK_CHARTS");
  if(!(q && std::string(q) == "off") && minute >= 240 && minute < 1200) {
    int m = minute + 1;                           // the quick refresh (cron 1-56/5): a minute after each bar closes
    while(m % 5 != 1) m++;
    return m;
  }
  int n = tc_cadence(minute), m = minute + 1;
  while(m % n) m++;
  return m + 3;                                   // a full run takes ~2-3 min plus the upload
}

// One pick's two charts. `all` = its bars (several days), `day` = the session's ET yyyymmdd, `phase` = '' | pre | post.
inline bool trade_chart(const Row &row, const Frame &all, int day, const std::string &phase, const std::string &small_path,
                        const std::string &full_path, double dpi = 110, int now_minute = -1) {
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
                               {"Buy_Start", "BUY", TC_BUY, false}, {"Add_Price", "ADD", TC_BUY, false},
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
      std::string state = truthy(row, "Entry_State") ? py_str_of(get(row, "Entry_State")) : "";
      std::string trend = truthy(row, "Intraday_Trend") ? py_str_of(get(row, "Intraday_Trend")) : "";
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
    return F.save(path);
  };
  bool ok = draw(false, small_path);
  bool okf = draw(true, full_path);
  return ok && okf;
}

}  // namespace siprun

#endif
