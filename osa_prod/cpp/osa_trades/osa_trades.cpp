// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/29/2026
// Date Last Modified: 10/29/2026
// Copyright (c) 2001-2026 DataReel Software Development
// SPDX-License-Identifier: GPL-3.0-or-later
// ----------------------------------------------------------- //
// ------------- Program Description and Details ------------- //
// ----------------------------------------------------------- //
/*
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

osa_trades: realtime view of the SIP trader's positions and results.

Reads the trader's event files (~/osa_data/trading/webull/<mode>/*.jsonl)
and the SIP quote file read only, every second, and shows:
  - today's P&L (closed and open), positions, working orders, week and
    all days totals
  - the intraday equity curve (closed + open P&L, minute by minute) and
    the net of every day
  - tables: open positions with live P&L, today's round trips, working
    orders, every trade of every day, and the days
The round trips are computed the same way as the trader's report
(screeners/sip/trader/sip_trader_trades.csv). The view never places,
cancels or changes anything.

  osa_trades [--mode=paper|live|dry_run|live_preview] [--day=YYYY-MM-DD]
             [--data=DIR] [--api=webull] [--snapshot=FILE.png] [--dump]
             [--osa-home=DIR] [--no-control]

Right-click a ticker in Open positions, Round trips or Working orders (today) for the same
controls as osa_trader_flow (block, size down, buy lower, per order cancel / reprice, raise the
stop, cancel buys, sell now); the Trader panel on the right holds kill / unkill / flatten.
*/
// ----------------------------------------------------------- //
#include <wx/wx.h>
#include <wx/dcbuffer.h>
#include <wx/dcgraph.h>
#include <wx/listctrl.h>
#include <wx/notebook.h>
#include <wx/splitter.h>

#include <math.h>
#include <stdio.h>
#include <time.h>

#include <algorithm>
#include <functional>
#include <iostream>
#include <map>
#include <string>
#include <vector>

#include "trader_control.h"
#include "trader_model.h"
#include "view_common.h"
#include "legal_notices.h"

using namespace osamon;

const char *VersionString = "0.10";
const char *ProgramDescription = "OSA monitor: SIP trader trades";

static const char *MODES[5] = { "paper", "live", "dry_run", "live_preview", "virtual" };

struct Options {
  std::string main_root = DefaultDataRoot();   // --data: the main OSA data root (the production core's)
  std::string core;         // the SIP model core ("" = production); root is its data root
  std::string side = "long";   // long, or short (the short trader's own ledger)
  std::string root = DefaultDataRoot();
  std::string api = "webull";
  std::string mode = "paper";
  std::string day;          // empty: today, following the date
  std::string snapshot;
  bool dump = false;
  std::string osa_home = osamon::DefaultOsaHome();   // the osa_prod checkout whose trader the controls run
  bool control = true;
};

// ----------------------------------------------------------- //
// Trades and days
// ----------------------------------------------------------- //

// One round trip (the bought shares of one ticker on one day), like the trader report
struct Trade {
  std::string day, ticker, session, entry, exit_mode, result, exits;
  double net = 0, net_pct = 0, shares = 0, cost = 0, avg_buy = 0, avg_sell = 0;
  int opened = -1, closed = -1;
  bool has_pct = false;
};

struct DaySummary {
  std::string day;
  int trades = 0, wins = 0, closed = 0, orders = 0;
  double net = 0;           // closed P&L (open shares count at cost, as in the report)
  std::string note;
};

static std::vector<Trade> DayTrades(const std::string &day, const TraderDay &d)
{
  std::vector<Trade> out;
  for(const Lane &l : d.lanes) {
    if(l.Bought() <= 0) continue;
    Trade t;
    t.day = day; t.ticker = l.ticker; t.session = l.EntrySession();
    if(!l.SlotLabel().empty()) t.session += " \u00b7 " + l.SlotLabel();     // a news slot / news book trade
    t.entry = l.entry_mode; t.exit_mode = l.exit_mode; t.exits = l.Exits();
    t.net = round(l.Realized() * 100) / 100;
    t.shares = l.Bought(); t.cost = l.Cost(); t.avg_buy = l.AvgBuy(); t.avg_sell = l.AvgSell();
    t.result = l.Held() > 0 ? "Open" : (t.net > 0 ? "Win" : "Loss");
    if(t.cost > 0) { t.net_pct = t.net / t.cost; t.has_pct = true; }
    t.opened = l.first_fill_secs; t.closed = l.closed_secs;
    out.push_back(t);
  }
  // In the order of the first fill, like the trader report
  std::stable_sort(out.begin(), out.end(), [](const Trade &a, const Trade &b) { return a.opened < b.opened; });
  return out;
}

static DaySummary Summarize(const std::string &day, const TraderDay &d, const std::vector<Trade> &trades)
{
  DaySummary s;
  s.day = day;
  s.trades = (int)trades.size();
  for(const Trade &t : trades) {
    s.net += t.net;
    if(t.result != "Open") { s.closed++; if(t.result == "Win") s.wins++; }
  }
  s.net = round(s.net * 100) / 100;
  for(const Lane &l : d.lanes) s.orders += (int)l.orders.size();
  std::vector<std::string> notes;
  if(d.kill_secs >= 0) notes.push_back("kill switch " + ClockText(d.kill_secs, false) + ": " + d.kill_reason);
  if(d.goal.is_object() && !JStr(d.goal, "stop").empty()) notes.push_back("AGBRF: " + JStr(d.goal, "stop"));
  if(d.flatten_secs >= 0) notes.push_back("flattened");
  for(size_t i = 0; i < notes.size(); i++) s.note += (i ? "; " : "") + notes[i];
  return s;
}

// The Monday of a YYYY-MM-DD day
static std::string WeekStart(const std::string &day)
{
  struct tm t = {};
  if(sscanf(day.c_str(), "%d-%d-%d", &t.tm_year, &t.tm_mon, &t.tm_mday) != 3) return day;
  t.tm_year -= 1900; t.tm_mon -= 1; t.tm_hour = 12;
  time_t tt = mktime(&t);
  struct tm lt;
  localtime_r(&tt, &lt);
  int back = (lt.tm_wday + 6) % 7;
  tt -= back * 86400;
  localtime_r(&tt, &lt);
  char buf[16];
  strftime(buf, sizeof(buf), "%Y-%m-%d", &lt);
  return buf;
}

// ----------------------------------------------------------- //
// View state
// ----------------------------------------------------------- //

struct EquityPoint { int secs; double realized, total; };

struct TradesState {
  TraderSource src;
  TraderDay day;
  std::vector<Trade> today_trades;
  std::vector<EquityPoint> equity;
  // Past days are read once per mode; the shown day is recomputed as it grows
  std::string history_mode;
  std::map<std::string, std::pair<DaySummary, std::vector<Trade>>> history;
  bool following_today = true;

  int EndSecs() const {
    if(src.day == Today()) return std::min(NowSeconds(), DAY_END);
    return day.last_event_secs >= 0 ? std::max(day.last_event_secs, DAY_END) : DAY_END;
  }

  void LoadHistory() {
    if(history_mode == src.mode && !history.empty()) return;
    history.clear();
    history_mode = src.mode;
    for(const std::string &d : TraderDays(src.root, src.api, src.mode, src.side)) {
      if(d == src.day) continue;
      TraderDay td;
      if(!LoadTraderDay(src.root, src.api, src.mode, d, td, src.side)) continue;
      std::vector<Trade> trades = DayTrades(d, td);
      history[d] = { Summarize(d, td, trades), trades };
    }
  }

  void Rebuild() {
    day.Build(src.events, -1, &src.quotes.series);
    today_trades = DayTrades(src.day, day);
    BuildEquity();
    LoadHistory();
    history.erase(src.day);
  }

  // Closed and open P&L every minute from the first event to now (or 20:00)
  void BuildEquity() {
    equity.clear();
    if(src.events.empty()) return;
    int start = std::max(DAY_START, src.events.front().secs - src.events.front().secs % 60);
    int end = EndSecs();
    TraderDay step;
    for(int t = start; t <= end + 59; t += 60) {
      if(t > end) t = end;   // the last sample is at the end itself
      step.ApplyUntil(src.events, t);
      double realized = step.Realized(), open = 0;
      for(const Lane &l : step.lanes) {
        double held = l.Held();
        if(held <= 0) continue;
        double price = 0;
        auto it = src.quotes.series.find(l.ticker);
        if(it != src.quotes.series.end()) {
          for(const auto &q : it->second) { if(q.first > t) break; price = q.second; }
        }
        if(price <= 0) price = l.last_price;   // the trader's own reads
        if(price > 0) open += held * (price - l.AvgBuy());
      }
      equity.push_back({t, realized, realized + open});
      if(t == end) break;
    }
  }

  // Every day: the past days plus the shown one, oldest first
  std::vector<DaySummary> Days() const {
    std::vector<DaySummary> out;
    for(const auto &h : history) out.push_back(h.second.first);
    if(src.FileExists()) out.push_back(Summarize(src.day, day, today_trades));
    std::sort(out.begin(), out.end(), [](const DaySummary &a, const DaySummary &b) { return a.day < b.day; });
    return out;
  }
};

// ----------------------------------------------------------- //
// Header cards
// ----------------------------------------------------------- //

const int HEADER_HEIGHT = 124;

static void DrawHeader(wxDC &dc, const wxSize &size, const TradesState &ts)
{
  const TraderDay &d = ts.day;
  bool live = ts.src.mode == "live";
  dc.SetPen(*wxTRANSPARENT_PEN);
  dc.SetBrush(wxBrush(pal.bg));
  dc.DrawRectangle(0, 0, size.GetWidth(), size.GetHeight());
  int pad = 10, y = 8, h = HEADER_HEIGHT - 16, n = 5;
  int w = std::max(150, (size.GetWidth() - pad * (n + 1)) / n), x = pad;

  double realized = d.Realized(), open = d.Unrealized(), total = realized + open;
  int closed = 0, wins = 0;
  for(const Trade &t : ts.today_trades) if(t.result != "Open") { closed++; if(t.result == "Win") wins++; }
  std::string quotes_at;
  int last_q = -1;
  for(const Lane &l : d.lanes) if(l.Held() > 0) last_q = std::max(last_q, l.last_price_secs);
  if(last_q >= 0) quotes_at = ", quotes " + ClockText(last_q, false);

  Card(dc, x, y, w, h, std::string("SIP trader trades - ") + (live ? "LIVE" : ts.src.mode) + "  " + ts.src.day,
       Money(total, true) + " today", total >= 0 ? pal.up : pal.down,
       {"closed " + Money(realized, true) + ", open " + Money(open, true) + quotes_at,
        std::to_string(closed) + " closed: " + std::to_string(wins) + " won, " + std::to_string(closed - wins) + " lost",
        d.goal.is_object() ? "day target " + Money(JNum(d.goal, "day_target")) : std::string()},
       live ? pal.live : pal.border);
  x += w + pad;

  // Open positions
  int held = 0;
  double value = 0, cost = 0;
  for(const Lane &l : d.lanes) {
    if(l.Held() <= 0) continue;
    held++;
    cost += l.Held() * l.AvgBuy();
    value += l.Held() * (l.last_price > 0 ? l.last_price : l.AvgBuy());
  }
  Card(dc, x, y, w, h, "Open positions", std::to_string(held) + (held == 1 ? " position" : " positions"), pal.text,
       {"cost " + Money(cost) + ", value " + Money(value), held ? "open P&L " + Money(open, true) : "nothing held"},
       pal.border);
  x += w + pad;

  // Working orders
  int buys = 0, sells = 0;
  double buy_value = 0;
  for(const Lane &l : d.lanes) {
    for(const Order &o : l.orders) {
      if(!o.Working()) continue;
      if(o.side == "BUY") { buys++; buy_value += o.quantity * o.limit_price; } else sells++;
    }
  }
  Card(dc, x, y, w, h, "Working orders", std::to_string(buys + sells) + " working", pal.accent,
       {std::to_string(buys) + " buys (" + Money(buy_value) + ")", std::to_string(sells) + " exits (targets and stops)"},
       pal.border);
  x += w + pad;

  // This week and every day
  std::vector<DaySummary> days = ts.Days();
  std::string week = WeekStart(ts.src.day);
  double week_net = 0, all_net = 0;
  int week_days = 0, all_trades = 0, all_wins = 0, all_closed = 0;
  for(const DaySummary &s : days) {
    all_net += s.net; all_trades += s.trades; all_wins += s.wins; all_closed += s.closed;
    if(s.day >= week && s.day <= ts.src.day) { week_net += s.net; week_days++; }
  }
  Card(dc, x, y, w, h, "Week of " + week, Money(week_net, true), week_net >= 0 ? pal.up : pal.down,
       {std::to_string(week_days) + " trading day" + (week_days == 1 ? "" : "s") + ", closed P&L",
        d.goal.is_object() ? "goal " + Money(JNum(d.goal, "target")) + ", remaining " + Money(JNum(d.goal, "remaining"))
                           : std::string()}, pal.border);
  x += w + pad;
  Card(dc, x, y, w, h, "All days (" + std::to_string(days.size()) + ")", Money(all_net, true),
       all_net >= 0 ? pal.up : pal.down,
       {std::to_string(all_trades) + " trades, " + std::to_string(all_wins) + " won of " + std::to_string(all_closed) +
        " closed", all_closed ? "win rate " + Fmt("%.0f%%", 100.0 * all_wins / all_closed) : std::string()}, pal.border);
}

// ----------------------------------------------------------- //
// Charts
// ----------------------------------------------------------- //

static std::string AxisMoney(double v)
{
  double a = fabs(v);
  char buf[32];
  if(a >= 10000) snprintf(buf, sizeof(buf), "%s$%.0fK", v < 0 ? "-" : "", a / 1000);
  else snprintf(buf, sizeof(buf), "%s$%.0f", v < 0 ? "-" : "", a);
  return buf;
}

// A "nice" step for an axis range
static double NiceStep(double range, int ticks)
{
  double raw = range / std::max(1, ticks), mag = pow(10, floor(log10(raw > 0 ? raw : 1)));
  for(double m : { 1.0, 2.0, 2.5, 5.0, 10.0 }) if(m * mag >= raw) return m * mag;
  return 10 * mag;
}

static void DrawEquity(wxDC &dc, const wxRect &r, const TradesState &ts)
{
  dc.SetPen(wxPen(pal.border, 1));
  dc.SetBrush(wxBrush(pal.surface));
  dc.DrawRoundedRectangle(r, 8);
  wxFont small = UiFont(8), head = UiFont(9, true);
  Text(dc, "Intraday P&L: closed + open (solid), closed only (dashed)", r.x + 12, r.y + 8, pal.text2, head);
  int left = r.x + 64, right = r.x + r.width - 14, top = r.y + 32, bottom = r.y + r.height - 26;
  if(right - left < 50 || bottom - top < 40) return;
  const std::vector<EquityPoint> &eq = ts.equity;
  double lo = 0, hi = 0;
  for(const EquityPoint &p : eq) { lo = std::min({lo, p.total, p.realized}); hi = std::max({hi, p.total, p.realized}); }
  if(hi - lo < 50) { hi += 25; lo -= 25; }
  double step = NiceStep(hi - lo, 4);
  lo = floor(lo / step) * step; hi = ceil(hi / step) * step;
  auto X = [&](int secs) { return left + (int)((double)(std::min(std::max(secs, DAY_START), DAY_END) - DAY_START) /
                                               (DAY_END - DAY_START) * (right - left)); };
  auto Y = [&](double v) { return bottom - (int)((v - lo) / (hi - lo) * (bottom - top)); };

  // Sessions, grid, axes
  dc.SetPen(*wxTRANSPARENT_PEN);
  dc.SetBrush(wxBrush(pal.pre)); dc.DrawRectangle(X(DAY_START), top, X(9 * 3600 + 1800) - X(DAY_START), bottom - top);
  dc.SetBrush(wxBrush(pal.post)); dc.DrawRectangle(X(16 * 3600), top, X(DAY_END) - X(16 * 3600), bottom - top);
  for(double v = lo; v <= hi + step / 2; v += step) {
    int y = Y(v);
    dc.SetPen(wxPen(fabs(v) < step / 1000 ? pal.text2 : pal.grid, 1));
    dc.DrawLine(left, y, right, y);
    std::string label = AxisMoney(v);
    Text(dc, label, left - 8 - TextWidth(dc, label, small), y - 7, pal.muted, small);
  }
  for(int h = 4; h <= 20; h += 2) {
    int x = X(h * 3600);
    dc.SetPen(wxPen(pal.grid, 1)); dc.DrawLine(x, top, x, bottom);
    std::string label = std::to_string(h) + ":00";
    Text(dc, label, x - TextWidth(dc, label, small) / 2, bottom + 6, pal.muted, small);
  }
  if(eq.empty()) { Text(dc, "No trader events for this day", left + 12, top + 12, pal.muted, UiFont(9)); return; }

  // Closed P&L (dashed step line) and total (solid)
  std::vector<wxPoint> total, closed;
  for(const EquityPoint &p : eq) { total.push_back(wxPoint(X(p.secs), Y(p.total))); closed.push_back(wxPoint(X(p.secs), Y(p.realized))); }
  dc.SetPen(wxPen(pal.muted, 1, wxPENSTYLE_SHORT_DASH));
  dc.DrawLines((int)closed.size(), closed.data());
  const EquityPoint &last = eq.back();
  dc.SetPen(wxPen(last.total >= 0 ? pal.up : pal.down, 2));
  dc.DrawLines((int)total.size(), total.data());

  // Closes of round trips
  for(const Trade &t : ts.today_trades) {
    if(t.closed < 0) continue;
    double v = 0;
    for(const EquityPoint &p : eq) { if(p.secs > t.closed + 59) break; v = p.realized; }
    int x = X(t.closed), y = Y(v);
    wxColour c = t.net >= 0 ? pal.up : pal.down;
    dc.SetPen(wxPen(c, 1)); dc.SetBrush(wxBrush(c));
    dc.DrawCircle(x, y, 4);
    std::string label = t.ticker + " " + Money(t.net, true);
    int lw = TextWidth(dc, label, small), lx = x + 6 + lw > right ? x - 6 - lw : x + 6;
    Text(dc, label, lx, y - (t.net >= 0 ? 18 : -4), c, small);
  }
  std::string now = ClockText(last.secs, false) + "  " + Money(last.total, true);
  Text(dc, now, right - TextWidth(dc, now, head), r.y + 8, last.total >= 0 ? pal.up : pal.down, head);
}

static void DrawDays(wxDC &dc, const wxRect &r, const TradesState &ts)
{
  dc.SetPen(wxPen(pal.border, 1));
  dc.SetBrush(wxBrush(pal.surface));
  dc.DrawRoundedRectangle(r, 8);
  wxFont small = UiFont(8), head = UiFont(9, true);
  Text(dc, "Net by day (closed P&L)", r.x + 12, r.y + 8, pal.text2, head);
  std::vector<DaySummary> days = ts.Days();
  if(days.size() > 20) days.erase(days.begin(), days.end() - 20);
  int left = r.x + 56, right = r.x + r.width - 12, top = r.y + 32, bottom = r.y + r.height - 26;
  if(days.empty() || right - left < 40) { Text(dc, "No days yet", left, top + 12, pal.muted, UiFont(9)); return; }
  double lo = 0, hi = 0;
  for(const DaySummary &d : days) { lo = std::min(lo, d.net); hi = std::max(hi, d.net); }
  if(hi - lo < 50) { hi += 25; lo -= 25; }
  double step = NiceStep(hi - lo, 4);
  lo = floor(lo / step) * step; hi = ceil(hi / step) * step;
  auto Y = [&](double v) { return bottom - (int)((v - lo) / (hi - lo) * (bottom - top)); };
  for(double v = lo; v <= hi + step / 2; v += step) {
    int y = Y(v);
    dc.SetPen(wxPen(fabs(v) < step / 1000 ? pal.text2 : pal.grid, 1));
    dc.DrawLine(left, y, right, y);
    std::string label = AxisMoney(v);
    Text(dc, label, left - 6 - TextWidth(dc, label, small), y - 7, pal.muted, small);
  }
  int slot = (right - left) / (int)days.size(), bw = std::max(6, std::min(48, slot * 2 / 3));
  for(size_t i = 0; i < days.size(); i++) {
    const DaySummary &d = days[i];
    int cx = left + slot * (int)i + slot / 2, y0 = Y(0), y1 = Y(d.net);
    wxColour c = d.net >= 0 ? pal.up : pal.down;
    dc.SetPen(*wxTRANSPARENT_PEN);
    dc.SetBrush(wxBrush(d.day == ts.src.day ? c : wxColour(c.Red(), c.Green(), c.Blue(), 170)));
    dc.DrawRectangle(cx - bw / 2, std::min(y0, y1), bw, std::max(1, abs(y1 - y0)));
    std::string v = Money(d.net, true);
    int vy = d.net >= 0 ? y1 - 15 : y1 + 2;
    wxColour vc = c;
    if(vy < top - 14 || vy > bottom - 14) { vy = d.net >= 0 ? y1 + 2 : y1 - 15; vc = *wxWHITE; }   // inside the bar
    if(TextWidth(dc, v, small) < slot) Text(dc, v, cx - TextWidth(dc, v, small) / 2, vy, vc, small);
    std::string label = d.day.substr(5);
    Text(dc, label, cx - TextWidth(dc, label, small) / 2, bottom + 6, d.day == ts.src.day ? pal.text : pal.muted, small);
  }
}

const int CHART_HEIGHT = 250;

static void DrawCharts(wxDC &dc, const wxSize &size, const TradesState &ts)
{
  dc.SetPen(*wxTRANSPARENT_PEN);
  dc.SetBrush(wxBrush(pal.bg));
  dc.DrawRectangle(0, 0, size.GetWidth(), size.GetHeight());
  int pad = 10, w = size.GetWidth() - 3 * pad, eq_w = w * 64 / 100;
  DrawEquity(dc, wxRect(pad, 4, eq_w, size.GetHeight() - 10), ts);
  DrawDays(dc, wxRect(2 * pad + eq_w, 4, w - eq_w, size.GetHeight() - 10), ts);
}

template <class F>
class PaintPanel : public wxPanel {
public:
  PaintPanel(wxWindow *parent, int height, F draw) : wxPanel(parent, wxID_ANY), draw_(draw) {
    SetBackgroundStyle(wxBG_STYLE_PAINT);
    SetMinSize(wxSize(-1, height));
    Bind(wxEVT_PAINT, [this](wxPaintEvent &) {
      wxAutoBufferedPaintDC pdc(this);
      wxGCDC dc(pdc);
      draw_(dc, GetClientSize());
    });
    Bind(wxEVT_SIZE, [this](wxSizeEvent &e) { Refresh(); e.Skip(); });
  }
private:
  F draw_;
};

// ----------------------------------------------------------- //
// Tables
// ----------------------------------------------------------- //

// A report list filled from rows of strings, with an optional colour per row
class Table : public wxListCtrl {
public:
  Table(wxWindow *parent, const std::vector<std::pair<std::string, int>> &columns)
    : wxListCtrl(parent, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_HRULES | wxLC_SINGLE_SEL) {
    for(size_t i = 0; i < columns.size(); i++) {
      int w = columns[i].second;
      InsertColumn((long)i, wxString::FromUTF8(columns[i].first), w < 0 ? wxLIST_FORMAT_RIGHT : wxLIST_FORMAT_LEFT, abs(w));
    }
  }
  void SetRows(const std::vector<std::vector<std::string>> &rows, const std::vector<wxColour> &colours) {
    Freeze();
    long top = GetItemCount() ? GetTopItem() : 0;
    DeleteAllItems();
    for(size_t r = 0; r < rows.size(); r++) {
      long item = InsertItem((long)r, wxString::FromUTF8(rows[r].empty() ? "" : rows[r][0]));
      for(size_t c = 1; c < rows[r].size(); c++) SetItem(item, (long)c, wxString::FromUTF8(rows[r][c]));
      if(r < colours.size() && colours[r].IsOk()) SetItemTextColour(item, colours[r]);
    }
    if(top > 0 && top < GetItemCount()) EnsureVisible(std::min<long>(GetItemCount() - 1, top + GetCountPerPage() - 1));
    Thaw();
  }
};

static std::string Pct(double v) { return Fmt("%+.2f%%", v * 100); }
static std::string Price(double v) { return v > 0 ? Fmt("%.2f", v) : std::string("-"); }
static std::string HeldFor(int from, int to)
{
  if(from < 0) return "-";
  int m = (to - from) / 60;
  return m >= 60 ? std::to_string(m / 60) + "h " + std::to_string(m % 60) + "m" : std::to_string(m) + "m";
}

static std::vector<std::string> TradeRow(const Trade &t, bool with_day)
{
  std::vector<std::string> r;
  if(with_day) r.push_back(t.day);
  r.insert(r.end(), { t.ticker, t.session, t.entry, t.exit_mode, t.result, Money(t.net, true),
                      t.has_pct ? Pct(t.net_pct) : "-", Fmt("%.0f", t.shares), Money(t.cost), Price(t.avg_buy),
                      Price(t.avg_sell), t.exits, ClockText(t.opened, false), ClockText(t.closed, false) });
  return r;
}

static wxColour ResultColour(const Trade &t)
{
  if(t.result == "Open") return pal.accent;
  return t.net >= 0 ? pal.up : pal.down;
}

// ----------------------------------------------------------- //
// Main window
// ----------------------------------------------------------- //

class TradesFrame : public wxFrame {
public:
  TradesFrame(const Options &opt) : wxFrame(nullptr, wxID_ANY, "OSA SIP trader trades", wxDefaultPosition, wxSize(1500, 940)),
                                     opt_(opt) {
    pal.Load();
    SetOsaIcons(this);
    osamon::AddLegalNoticesMenu(this);   // Help > About / Legal Notices
    SetBackgroundColour(pal.bg);
    wxPanel *root = new wxPanel(this);
    root->SetBackgroundColour(pal.bg);
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);

    auto header_draw = [this](wxDC &dc, const wxSize &sz) { DrawHeader(dc, sz, ts_); };
    auto chart_draw = [this](wxDC &dc, const wxSize &sz) { DrawCharts(dc, sz, ts_); };
    header_ = new PaintPanel<decltype(header_draw)>(root, HEADER_HEIGHT, header_draw);
    charts_ = new PaintPanel<decltype(chart_draw)>(root, CHART_HEIGHT, chart_draw);
    top->Add(header_, 0, wxEXPAND);

    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    mode_ = new wxChoice(root, wxID_ANY);
    for(const char *m : MODES) mode_->Append(m);
    broker_ = BrokerChoice(root, opt_.api);
    core_ = CoreChoice(root, opt_.main_root, opt_.core, cores_);
    side_ = SideChoice(root, opt_.side, true);
    day_ = new wxChoice(root, wxID_ANY);
    info_ = new wxStaticText(root, wxID_ANY, "");
    info_->SetForegroundColour(pal.muted);
    bar->Add(new wxStaticText(root, wxID_ANY, "Core"), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 10);
    bar->Add(core_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    bar->Add(new wxStaticText(root, wxID_ANY, "Broker"), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    bar->Add(broker_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    bar->Add(side_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 6);
    bar->Add(new wxStaticText(root, wxID_ANY, "Mode"), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    bar->Add(mode_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    bar->Add(new wxStaticText(root, wxID_ANY, "Day"), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    bar->Add(day_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    bar->Add(info_, 1, wxALIGN_CENTER_VERTICAL | wxLEFT, 16);
    top->Add(bar, 0, wxEXPAND | wxTOP | wxBOTTOM, 4);
    top->Add(charts_, 0, wxEXPAND);

    book_ = new wxNotebook(root, wxID_ANY);
    open_ = new Table(book_, {{"Ticker", 70}, {"Session", 90}, {"Shares", -70}, {"Avg buy", -80}, {"Last", -80},
                              {"Quote at", 70}, {"Open P&L", -100}, {"Open %", -80}, {"Stop", -70}, {"T1", -70},
                              {"T2", -70}, {"Exit orders", 260}, {"Held", -70}});
    trips_ = new Table(book_, {{"Ticker", 70}, {"Session", 90}, {"Entry", 80}, {"Exit mode", 80}, {"Result", 60},
                               {"Net", -90}, {"Net %", -70}, {"Shares", -60}, {"Cost", -100}, {"Avg buy", -75},
                               {"Avg sell", -75}, {"Exits", 120}, {"Opened", 60}, {"Closed", 60}});
    working_ = new Table(book_, {{"Ticker", 70}, {"Leg", 50}, {"Side", 50}, {"Type", 90}, {"Qty", -60}, {"Price", -75},
                                 {"Purpose", 70}, {"Session", 60}, {"Status", 90}, {"Placed", 70}, {"Age", -60},
                                 {"Version", -60}, {"Note", 300}});
    all_ = new Table(book_, {{"Day", 90}, {"Ticker", 70}, {"Session", 90}, {"Entry", 80}, {"Exit mode", 80}, {"Result", 60},
                             {"Net", -90}, {"Net %", -70}, {"Shares", -60}, {"Cost", -100}, {"Avg buy", -75},
                             {"Avg sell", -75}, {"Exits", 120}, {"Opened", 60}, {"Closed", 60}});
    days_ = new Table(book_, {{"Day", 90}, {"Trades", -60}, {"Wins", -60}, {"Win rate", -70}, {"Net", -100},
                              {"Cumulative", -100}, {"Orders", -60}, {"Note", 600}});
    book_->AddPage(open_, "Open positions");
    book_->AddPage(trips_, "Round trips");
    book_->AddPage(working_, "Working orders");
    book_->AddPage(all_, "All trades");
    book_->AddPage(days_, "Days");
    top->Add(book_, 1, wxEXPAND | wxALL, 6);
    wxBoxSizer *outer = new wxBoxSizer(wxHORIZONTAL);   // the control panel runs the window's full height
    outer->Add(top, 1, wxEXPAND);
    if(opt_.control) {
      // The trader's controls, as in osa_trader_flow: the panel, and a ticker's menu on a right-click
      wxNotebook *side = new wxNotebook(root, wxID_ANY);
      control_ = new TraderControlPanel(side, opt_.root, opt_.osa_home, [this]() { return opt_.mode; }, opt_.api);
      { CoreInfo c = FindCore(opt_.main_root, opt_.core); control_->SetCore(c.name, c.root, c.production); }
      side->AddPage(control_, "Trader");
      side->SetMinSize(wxSize(std::max(340, side->GetCharWidth() * 46), -1));
      control_->on_done = [this]() { if(ts_.src.Poll()) Redraw(); };
      for(Table *t : { open_, trips_, working_ })
        t->Bind(wxEVT_LIST_ITEM_RIGHT_CLICK, [this, t](wxListEvent &e) { TickerMenu(t, e.GetIndex()); });
      outer->Add(side, 0, wxEXPAND | wxTOP | wxBOTTOM | wxRIGHT, 6);
    }
    root->SetSizer(outer);
    status_ = CreateStatusBar();

    mode_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { opt_.mode = MODES[mode_->GetSelection()]; LoadDays(); OpenDay(Today()); });
    core_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) {     // another SIP model core: its own data root
      const CoreInfo &c = cores_[core_->GetSelection()];
      opt_.core = c.name;
      opt_.root = c.root;
      opt_.mode = c.production ? "paper" : c.run_mode;
      for(int i = 0; i < 5; i++) if(opt_.mode == MODES[i]) mode_->SetSelection(i);
      if(control_) control_->SetCore(c.name, c.root, c.production);
      ts_.history.clear();
      LoadDays();
      OpenDay(Today());
    });
    side_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { opt_.side = SideOf(side_); ts_.history.clear(); LoadDays(); OpenDay(Today()); });
    broker_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) {   // another broker: its own ledgers and controls
      opt_.api = BrokerApi(broker_);
      if(control_) control_->SetApi(opt_.api);
      ts_.history.clear();
      LoadDays();
      OpenDay(Today());
    });
    day_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) {
      std::string d = day_->GetStringSelection().ToStdString();
      ts_.following_today = d == Today();
      OpenDay(d);
    });
    timer_.Bind(wxEVT_TIMER, &TradesFrame::OnTimer, this);

    for(int i = 0; i < 5; i++) if(opt_.mode == MODES[i]) mode_->SetSelection(i);
    LoadDays();
    ts_.following_today = opt_.day.empty();
    OpenDay(opt_.day.empty() ? Today() : opt_.day);
    timer_.Start(1000);
    OpenSize(this, wxSize(1500, 940));
  }

  bool Snapshot(const std::string &path) {
    int w = std::max(1200, GetClientSize().GetWidth());
    wxBitmap bmp(w, HEADER_HEIGHT + CHART_HEIGHT);
    {
      wxMemoryDC mdc(bmp);
      wxGCDC dc(mdc);
      DrawHeader(dc, wxSize(w, HEADER_HEIGHT), ts_);
      dc.SetDeviceOrigin(0, HEADER_HEIGHT);
      DrawCharts(dc, wxSize(w, CHART_HEIGHT), ts_);
    }
    return bmp.ConvertToImage().SaveFile(wxString::FromUTF8(path), wxBITMAP_TYPE_PNG);
  }

private:
  void LoadDays() {
    std::vector<std::string> days = TraderDays(opt_.root, opt_.api, opt_.mode, opt_.side);
    if(std::find(days.begin(), days.end(), Today()) == days.end()) days.insert(days.begin(), Today());
    day_->Clear();
    for(const std::string &d : days) day_->Append(d);
  }
  void OpenDay(const std::string &day) {
    ts_.src.Open(opt_.root, opt_.api, opt_.mode, day, opt_.side, opt_.main_root);
    ts_.history.clear();
    int idx = day_->FindString(day);
    if(idx == wxNOT_FOUND) { day_->Insert(day, 0); idx = 0; }
    day_->SetSelection(idx);
    Redraw();
  }
  void Redraw() {
    ts_.Rebuild();
    const TraderDay &d = ts_.day;
    bool live = ts_.src.mode == "live";
    SetTitle(wxString::FromUTF8("OSA SIP trader trades - " + std::string(live ? "LIVE" : ts_.src.mode) + " - " + ts_.src.day));
    int now = ts_.EndSecs();

    // Open positions
    std::vector<std::vector<std::string>> rows;
    std::vector<wxColour> colours;
    for(const Lane &l : d.lanes) {
      double held = l.Held();
      if(held <= 0) continue;
      auto lv = [&l](const char *k) { auto it = l.levels.find(k); return it == l.levels.end() ? 0.0 : it->second; };
      std::string exits;
      for(const Order &o : l.orders) {
        if(o.side != "SELL" || !o.Working()) continue;
        exits += (exits.empty() ? "" : ", ") + o.leg + " " + Fmt("%.0f", o.quantity) + " @ " +
                 Price(o.limit_price > 0 ? o.limit_price : o.stop_price);
      }
      double u = l.Unrealized(), cost = held * l.AvgBuy();
      rows.push_back({ l.ticker, l.EntrySession() + (l.SlotLabel().empty() ? "" : " \u00b7 " + l.SlotLabel()), Fmt("%.0f", held), Price(l.AvgBuy()), Price(l.last_price),
                       l.last_price_secs >= 0 ? ClockText(l.last_price_secs, false) : (l.last_price > 0 ? "trader" : "-"), l.last_price > 0 ? Money(u, true) : "-",
                       l.last_price > 0 && cost > 0 ? Pct(u / cost) : "-", Price(lv("Stop_Exit")),
                       Price(lv("Sell_Target_1")), Price(lv("Sell_Target_2")), exits.empty() ? "none working" : exits,
                       HeldFor(l.first_fill_secs, now) });
      colours.push_back(u >= 0 ? pal.up : pal.down);
    }
    open_->SetRows(rows, colours);
    book_->SetPageText(0, wxString::Format("Open positions (%zu)", rows.size()));

    // Round trips today
    rows.clear(); colours.clear();
    for(const Trade &t : ts_.today_trades) { rows.push_back(TradeRow(t, false)); colours.push_back(ResultColour(t)); }
    trips_->SetRows(rows, colours);
    book_->SetPageText(1, wxString::Format("Round trips (%zu)", rows.size()));

    // Working orders
    rows.clear(); colours.clear();
    for(const Lane &l : d.lanes) {
      for(const Order &o : l.orders) {
        if(!o.Working()) continue;
        rows.push_back({ l.ticker, o.leg, o.side, o.order_type, Fmt("%.0f", o.quantity),
                         Price(o.limit_price > 0 ? o.limit_price : o.stop_price), o.purpose, o.session, o.status,
                         ClockText(o.placed_secs, false), HeldFor(o.placed_secs, now), std::to_string(o.versions),
                         o.cancel_reason.empty() ? "" : "cancel requested: " + o.cancel_reason });
        colours.push_back(o.side == "BUY" ? pal.accent : pal.sell);
      }
    }
    working_->SetRows(rows, colours);
    book_->SetPageText(2, wxString::Format("Working orders (%zu)", rows.size()));

    // Every trade, newest day first, and the days
    rows.clear(); colours.clear();
    std::vector<DaySummary> days = ts_.Days();
    for(auto it = days.rbegin(); it != days.rend(); ++it) {
      const std::vector<Trade> &trades = it->day == ts_.src.day ? ts_.today_trades : ts_.history[it->day].second;
      for(const Trade &t : trades) { rows.push_back(TradeRow(t, true)); colours.push_back(ResultColour(t)); }
    }
    all_->SetRows(rows, colours);
    book_->SetPageText(3, wxString::Format("All trades (%zu)", rows.size()));
    rows.clear(); colours.clear();
    double cumulative = 0;
    std::vector<std::vector<std::string>> day_rows;
    for(const DaySummary &s : days) {
      cumulative += s.net;
      day_rows.push_back({ s.day, std::to_string(s.trades), std::to_string(s.wins),
                           s.closed ? Fmt("%.0f%%", 100.0 * s.wins / s.closed) : "-", Money(s.net, true),
                           Money(cumulative, true), std::to_string(s.orders), s.note });
    }
    std::reverse(day_rows.begin(), day_rows.end());
    for(const auto &r : day_rows) { rows.push_back(r); colours.push_back(r[4][0] == '-' ? pal.down : pal.up); }
    days_->SetRows(rows, colours);
    book_->SetPageText(4, wxString::Format("Days (%zu)", rows.size()));

    info_->SetLabel(wxString::FromUTF8(ts_.src.FileExists() ? std::to_string(ts_.src.events.size()) + " events, " +
                                       std::to_string(ts_.src.quotes.series.size()) + " quoted tickers, last event " +
                                       ClockText(d.last_event_secs) : "no trader file for this day"));
    status_->SetStatusText(wxString::FromUTF8(ts_.src.tail.Path() + "   (read only)"));
    header_->Refresh();
    charts_->Refresh();
  }
  // A row's ticker (the first column of these tables) -> that ticker's controls
  void TickerMenu(Table *t, long row) {
    if(row < 0 || !control_) return;
    if(ts_.src.day != Today()) {
      wxMessageBox("Controls act on today's trading: pick today's day first.", "OSA trader control");
      return;
    }
    std::string ticker = t->GetItemText(row, 0).ToStdString();
    for(const Lane &l : ts_.day.lanes)
      if(l.ticker == ticker) { control_->TickerMenu(t, l); return; }
    Lane none;                      // a ticker the trader has no lane for today: blocks and sizes still apply
    none.ticker = ticker;
    control_->TickerMenu(t, none);
  }

  void OnTimer(wxTimerEvent &) {
    if(ts_.following_today && ts_.src.day != Today()) { LoadDays(); OpenDay(Today()); return; }
    if(control_) { control_->UpdateState(); control_->UpdateCommands(ts_.src.day == Today() ? ts_.src.events : std::vector<TraderEvent>()); }
    if(ts_.src.Poll()) Redraw();
    else if(++idle_ % 30 == 0 && ts_.src.day == Today()) Redraw();   // the curve and held times move with the clock
  }

  Options opt_;
  TradesState ts_;
  wxPanel *header_, *charts_;
  wxChoice *mode_, *day_, *broker_, *core_, *side_;
  std::vector<CoreInfo> cores_;
  wxStaticText *info_;
  wxNotebook *book_;
  Table *open_, *trips_, *working_, *all_, *days_;
  wxStatusBar *status_;
  wxTimer timer_;
  int idle_ = 0;
  TraderControlPanel *control_ = nullptr;
};

// ----------------------------------------------------------- //
// Application
// ----------------------------------------------------------- //

static Options options;

class TradesApp : public wxApp {
public:
  bool OnInit() override {
    wxInitAllImageHandlers();
    TradesFrame *frame = new TradesFrame(options);
    frame->Show();
    if(!options.snapshot.empty()) {
      CallAfter([frame]() {
        bool ok = frame->Snapshot(options.snapshot);
        std::cerr << (ok ? "Snapshot written: " : "ERROR - Cannot write ") << options.snapshot << "\n";
        exit_code = ok ? 0 : 1;
        frame->Close(true);
      });
    }
    return true;
  }
  int OnExit() override { return exit_code; }
  static int exit_code;
};
int TradesApp::exit_code = 0;

wxIMPLEMENT_APP_NO_MAIN(TradesApp);

// The trades of every day as CSV, the same columns as the trader report (no GUI)
static int Dump(const Options &opt)
{
  std::vector<std::string> days = TraderDays(opt.root, opt.api, opt.mode, opt.side);
  std::sort(days.begin(), days.end());
  if(!opt.day.empty()) days = { opt.day };
  printf("Day,Ticker,Session,Entry,Exit_Mode,Result,Net,Net_Pct,Shares,Cost,Avg_Buy,Avg_Sell,Exits\n");
  int status = 0;
  for(const std::string &day : days) {
    TraderDay d;
    if(!LoadTraderDay(opt.root, opt.api, opt.mode, day, d, opt.side)) {
      std::cerr << "ERROR - No trader file for " << day << "\n"; status = 1; continue;
    }
    for(const Trade &t : DayTrades(day, d)) {
      std::string exits = t.exits.find(',') != std::string::npos ? "\"" + t.exits + "\"" : t.exits;
      printf("%s,%s,%s,%s,%s,%s,%.2f,%.5f,%.0f,%.2f,%.4f,%s,%s\n", t.day.c_str(), t.ticker.c_str(), t.session.c_str(),
             t.entry.c_str(), t.exit_mode.c_str(), t.result.c_str(), t.net, t.net_pct, t.shares, t.cost, t.avg_buy,
             t.avg_sell > 0 ? Fmt("%.4f", t.avg_sell).c_str() : "", exits.c_str());
    }
  }
  return status;
}

static void Usage()
{
  std::cout << ProgramDescription << " version " << VersionString << "\n"
            << "Usage: osa_trades [args]\n"
            << "  --mode=MODE        paper (default), live, dry_run or live_preview\n"
            << "  --day=YYYY-MM-DD   day to show (default: today, following the date)\n"
            << "  --data=DIR         OSA data root (default $OSA_DATA or ~/osa_data)\n"
            << "  --api=NAME         the broker: webull (default), alpaca, ibkr, schwab or tradier (also the Broker picker)\n"
            << "  --core=NAME        the SIP model core (default the production core; also the Core picker)\n"
            << "  --side=long|short|night  the long trader (default), the short trader or the night trader (evenings)\n"
            << "  --snapshot=FILE    write the header and charts to a PNG file and exit\n"
            << "  --dump             print every trade of every day (or --day) as CSV and exit (no window)\n"
            << "  --osa-home=DIR     osa_prod checkout whose trader the controls run\n"
            << "  --no-control       watch only: no control panel or right-click controls\n"
            << "  --help, --version\n";
}

int main(int argc, char **argv)
{
  bool mode_given = false;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i], v;
    size_t eq = a.find('=');
    if(eq != std::string::npos) { v = a.substr(eq + 1); a.erase(eq); }
    if(a == "--help" || a == "-?") { Usage(); return 0; }
    else if(a == "--version") { std::cout << ProgramDescription << " version " << VersionString << "\n"; return 0; }
    else if(a == "--mode") { options.mode = v; mode_given = true; }
    else if(a == "--day") options.day = v;
    else if(a == "--data") options.main_root = v;
    else if(a == "--core") options.core = v;
    else if(a == "--side") options.side = v;
    else if(a == "--api") options.api = v;
    else if(a == "--snapshot") options.snapshot = v;
    else if(a == "--dump") options.dump = true;
    else if(a == "--osa-home") options.osa_home = v;
    else if(a == "--no-control") options.control = false;
    else { std::cerr << "ERROR - Unknown argument " << argv[i] << "\n"; Usage(); return 1; }
  }
  {
    CoreInfo c = FindCore(options.main_root, options.core);     // the core's own data root
    options.core = c.name;
    options.root = c.root;
    if(!mode_given && !c.production) options.mode = c.run_mode;   // a dev core trades its virtual account
  }
  bool known = false;
  for(const char *m : MODES) if(options.mode == m) known = true;
  if(!known) { std::cerr << "ERROR - Unknown mode " << options.mode << "\n"; return 1; }
  if(options.dump) return Dump(options);
  return wxEntry(argc, argv);
}
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
