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

osa_trader_flow: realtime view of the SIP trader's day.

Reads the trader's event file (~/osa_data/trading/webull/<mode>/YYYY-MM-DD.jsonl)
and the SIP quote file read only, every second, and shows:
  - the goal, cash, P&L and trader health panels, with kill switch and
    flatten banners
  - one lane per ticker: state, entry and exit mode, position and P&L,
    levels, and a 04:00-20:00 timeline of refusals, orders, fills,
    cancels, replacements and stops
  - the event log, filtered, newest first
A time slider replays the day up to any minute; Live follows the file.
The view never places, cancels or changes anything.

  osa_trader_flow [--mode=paper|live|dry_run|live_preview] [--day=YYYY-MM-DD]
                  [--data=DIR] [--api=webull] [--at=HH:MM]
                  [--snapshot=FILE.png] [--dump]
*/
// ----------------------------------------------------------- //
#include <wx/wx.h>
#include <wx/dcbuffer.h>
#include <wx/dcgraph.h>
#include <wx/listctrl.h>
#include <wx/settings.h>
#include <wx/splitter.h>
#include <wx/tglbtn.h>
#include <wx/tooltip.h>

#include <math.h>
#include <stdio.h>

#include <algorithm>
#include <functional>
#include <filesystem>
#include <iostream>
#include <string>
#include <vector>

#include "trader_model.h"
#include "view_common.h"
#include "legal_notices.h"
#include "trader_control.h"
#include "regression_control.h"
#include <wx/notebook.h>

using namespace osamon;

// The overnight view (side "night", the night trader's ledger of an evening): the timeline runs from 20:00 to 08:00
// the next morning, times after midnight as 24:00 + the clock (TraderSource keeps them so)
static bool night_view = false;
static int TL_START() { return night_view ? 20 * 3600 : DAY_START; }
static int TL_END() { return night_view ? 32 * 3600 : DAY_END; }
static int FlowNow() { int n = NowSeconds(); return night_view && n < 12 * 3600 ? n + 24 * 3600 : n; }
static std::string FlowToday()      // the night's evening until noon
{
  if(!night_view || NowSeconds() >= 12 * 3600) return Today();
  time_t t = time(nullptr) - 24 * 3600;
  struct tm lt;
  localtime_r(&t, &lt);
  char buf[16];
  strftime(buf, sizeof(buf), "%Y-%m-%d", &lt);
  return buf;
}

const char *VersionString = "0.20";
const char *ProgramDescription = "OSA monitor: SIP trader flow";


// ----------------------------------------------------------- //
// Options and data
// ----------------------------------------------------------- //

struct Options {
  std::string main_root = DefaultDataRoot();   // --data: the main OSA data root (the production core's)
  std::string core;         // the SIP model core ("" = production); root is its data root
  std::string side = "long";   // long, or short (the short trader's own ledger)
  std::string root = DefaultDataRoot();
  std::string api = "webull";
  std::string mode = "paper";
  std::string day;          // empty: today, following the date
  int at_secs = -1;         // -1: live
  std::string osa_home = DefaultOsaHome();   // the osa_prod checkout whose trader the control panel runs
  bool control = true;
  std::string panel = "trader";   // the control tab shown first: trader or regressions
  std::vector<int> test_actions;   // tests only: control actions to run (dry_run, other checkout)
  std::string snapshot;
  bool dump = false;
};

using FlowData = TraderSource;

// ----------------------------------------------------------- //
// Formatting
// ----------------------------------------------------------- //

// Webull order book / quote fields of the old ledger lines (before 11/04; python/osa_sip/osa_sip/broker/depth.py
// NON_DISPLAY_KEYS): non-display data under Webull's Level 2 terms, never shown
static const char *kNonDisplayKeys[] = {
  "spread_pct", "spread_trend", "top_of_book_imbalance", "spread_wide", "spread_widening", "tob_ask_heavy",
  "depth_levels", "ask_wall", "ask_wall_price", "ask_wall_x", "bid_stack_depth", "depth_liquidity_shares",
  "thin_stop_liquidity", "wall_absorbed", "wall_pulled", "spoof_suspect_ask", "spoof_suspect_bid",
  "pulled_walls_10m", "wall_cancel_ratio", "book_reliability", "book_unreliable" };
static const char *kTapeKeys[] = { "tape_avg_size", "tape_odd_lot_share", "tape_prints_per_min", "tape_burst",
                                   "tape_odd_lot_heavy", "tape_source" };

// The record without the non-display fields (the tape fields only when they came from Alpaca SIP trades)
static json ScrubNonDisplay(json d)
{
  auto it = d.find("shadow");
  if(it != d.end() && it->is_object()) {
    for(const char *k : kNonDisplayKeys) it->erase(k);
    if(JStr(*it, "tape_source") != "alpaca")
      for(const char *k : kTapeKeys) it->erase(k);
  }
  return d;
}

// One line describing an event for the log
static std::string EventDetail(const TraderEvent &ev)
{
  const json &d = ev.data;
  const std::string &e = ev.event;
  char buf[512];
  if(e == "depth_sample" || e == "depth_wall") return "order book (non-display data: not shown)";
  if(e == "placed") {
    const json &in = d.contains("intent") ? d["intent"] : json();
    double price = JNum(in, "limit_price") > 0 ? JNum(in, "limit_price") : JNum(in, "stop_price");
    snprintf(buf, sizeof(buf), "%s %s %s %.0f @ %.2f  (%s, %s%s%s)", JStr(in, "leg").c_str(), JStr(in, "side").c_str(),
             JStr(in, "order_type").c_str(), JNum(in, "quantity"), price, JStr(in, "purpose").c_str(),
             JStr(in, "session").c_str(), JStr(in, "combo_type") == "NORMAL" ? "" : ", ",
             JStr(in, "combo_type") == "NORMAL" ? "" : JStr(in, "combo_type").c_str());
    return buf;
  }
  if(e == "status") {
    if(JNum(d, "filled_qty") > 0)
      snprintf(buf, sizeof(buf), "%s %s %.0f @ %.2f", JStr(d, "client_order_id").c_str(), JStr(d, "status").c_str(),
               JNum(d, "filled_qty"), JNum(d, "filled_price"));
    else snprintf(buf, sizeof(buf), "%s %s", JStr(d, "client_order_id").c_str(), JStr(d, "status").c_str());
    return buf;
  }
  if(e == "refused" || e == "cancel_requested" || e == "kill" || e == "flattened") {
    std::string s = JStr(d, "reason");
    if(e == "cancel_requested") s = JStr(d, "client_order_id") + ": " + s;
    return s;
  }
  if(e == "replaced") return JStr(d, "client_order_id") + " -> " + Fmt("%.2f", JNum(d, "limit_price"));
  if(e == "error") return (JStr(d, "error_class").empty() ? "" : "[" + JStr(d, "error_class") + "] ") + JStr(d, "message");
  if(e == "goal") {
    snprintf(buf, sizeof(buf), "today %s, period %s, remaining %s, day target %s, entries left %.0f, risk %s, %s",
             Money(JNum(d, "today_pnl"), true).c_str(), Money(JNum(d, "period_pnl"), true).c_str(),
             Money(JNum(d, "remaining")).c_str(), Money(JNum(d, "day_target")).c_str(), JNum(d, "entries_left"),
             Money(JNum(d, "risk_per_trade")).c_str(), JStr(d, "session").c_str());
    return buf;
  }
  if(e == "cash") {
    snprintf(buf, sizeof(buf), "settled %s, unsettled %s, spendable %s, working buys %s",
             Money(JNum(d, "settled")).c_str(), Money(JNum(d, "unsettled")).c_str(),
             Money(JNum(d, "spendable")).c_str(), Money(JNum(d, "working_buys")).c_str());
    return buf;
  }
  if(e == "entry_mode" || e == "exit_mode") {
    std::string s = JStr(d, "mode");
    if(d.contains("reads") && d["reads"].is_object()) {
      std::string st = JStr(d["reads"], "Entry_State");
      if(!st.empty()) s += " (" + st + ")";
    }
    return s;
  }
  if(e == "entry_levels" && d.contains("levels")) {
    const json &l = d["levels"];
    snprintf(buf, sizeof(buf), "buy %.2f, add %.2f, stop %.2f, T1 %.2f, T2 %.2f, R/R %.2f %s", JNum(l, "Buy_Start"),
             JNum(l, "Add_Price"), JNum(l, "Stop_Exit"), JNum(l, "Sell_Target_1"), JNum(l, "Sell_Target_2"),
             JNum(l, "Reward_Risk"), JStr(l, "Direction").c_str());
    return buf;
  }
  if(e == "ext_stop") {
    snprintf(buf, sizeof(buf), "last %.2f under stop %.2f (%s)", JNum(d, "last"), JNum(d, "stop"), JStr(d, "session").c_str());
    return buf;
  }
  if(e == "corrections") return JStr(d, "source");
  if(e == "human") return JStr(d, "action") + " " + JStr(d, "status") +
                          (JStr(d, "result").empty() ? "" : ": " + JStr(d, "result")) +
                          (JStr(d, "reason").empty() ? "" : " (" + JStr(d, "reason") + ")");
  if(e == "human_controls" && d.contains("controls")) return d["controls"].dump();
  if(e == "start_of_day") return "settled " + Money(JNum(d, "settled_cash"));
  if(e == "cycle_ok") return std::string();
  json rest = ScrubNonDisplay(d);
  rest.erase("time"); rest.erase("event"); rest.erase("ticker");
  std::string s = rest.dump();
  if(s.length() > 300) s = s.substr(0, 300) + "...";
  return s;
}

// ----------------------------------------------------------- //
// Colors
// ----------------------------------------------------------- //



// ----------------------------------------------------------- //
// Shared view state
// ----------------------------------------------------------- //

struct ViewState {
  FlowData data;
  TraderDay day;
  int cursor = -1;          // -1: live (all events)
  std::string selected;     // selected ticker
  bool following_today = true;

  int CursorOrNow() const {
    if(cursor >= 0) return cursor;
    if(data.day == FlowToday()) return FlowNow();
    return day.last_event_secs >= 0 ? day.last_event_secs : TL_END();
  }
  void Rebuild() { day.Build(data.events, cursor, &data.quotes.series); }
};

// ----------------------------------------------------------- //
// Drawing helpers
// ----------------------------------------------------------- //


// ----------------------------------------------------------- //
// Header: mode, goal, cash, P&L, health
// ----------------------------------------------------------- //

const int HEADER_HEIGHT = 124;

static void DrawHeader(wxDC &dc, const wxSize &size, const ViewState &vs)
{
  const TraderDay &d = vs.day;
  bool live = vs.data.mode == "live";
  dc.SetPen(*wxTRANSPARENT_PEN);
  dc.SetBrush(wxBrush(pal.bg));
  dc.DrawRectangle(0, 0, size.GetWidth(), size.GetHeight());
  int pad = 10, y = 8, h = HEADER_HEIGHT - 16;
  int n = 5, w = (size.GetWidth() - pad * (n + 1)) / n;
  if(w < 150) w = 150;
  int x = pad;

  // Mode, day and the freshness of the file
  int now = vs.CursorOrNow();
  bool today = vs.data.day == FlowToday();
  std::string fresh;
  wxColour fresh_c = pal.text2;
  if(vs.cursor >= 0) fresh = "replay at " + ClockText(vs.cursor, false);
  else if(!today) fresh = "past day";
  else if(d.last_cycle_secs < 0) { fresh = "no trader cycle yet"; fresh_c = pal.warn; }
  else {
    int age = now - d.last_cycle_secs;
    fresh = "last cycle " + ClockText(d.last_cycle_secs) + " (" + std::to_string(age / 60) + " min ago)";
    bool open = now >= TL_START() && now <= TL_END();
    if(open && age > 1200) fresh_c = pal.down;
    else if(open && age > 600) fresh_c = pal.warn;
  }
  std::string mode_title = live ? "LIVE" : vs.data.mode;
  Card(dc, x, y, w, h, "SIP trader flow", mode_title + "  " + vs.data.day, live ? pal.live : pal.text,
       {fresh, std::to_string(vs.data.events.size()) + " events, " + std::to_string(d.lanes.size()) + " tickers",
        "data " + vs.data.root}, live ? pal.live : pal.border);
  x += w + pad;

  // Goal
  if(d.goal.is_object()) {
    double today_pnl = JNum(d.goal, "today_pnl");
    Card(dc, x, y, w, h, "Goal (" + JStr(d.goal, "period") + ", " + JStr(d.goal, "session") + ")",
         Money(today_pnl, true) + " today", today_pnl >= 0 ? pal.up : pal.down,
         {"day target " + Money(JNum(d.goal, "day_target")) + ", remaining " + Money(JNum(d.goal, "remaining")),
          "period " + Money(JNum(d.goal, "period_pnl"), true) + " of " + Money(JNum(d.goal, "target")),
          "entries " + Fmt("%.0f", JNum(d.goal, "entries_today")) + " (left " + Fmt("%.0f", JNum(d.goal, "entries_left")) +
          "), risk " + Money(JNum(d.goal, "risk_per_trade"))}, pal.border);
  }
  else Card(dc, x, y, w, h, "Goal", "-", pal.muted, {"no goal event yet"}, pal.border);
  x += w + pad;

  // Cash
  if(d.cash.is_object()) {
    Card(dc, x, y, w, h, "Cash at " + ClockText(d.cash_secs, false), Money(JNum(d.cash, "spendable")) + " spendable",
         pal.text, {"settled " + Money(JNum(d.cash, "settled")) + ", unsettled " + Money(JNum(d.cash, "unsettled")),
                    "bought " + Money(JNum(d.cash, "bought_today")) + ", sold " + Money(JNum(d.cash, "sold_today")),
                    "working buys " + Money(JNum(d.cash, "working_buys"))}, pal.border);
  }
  else Card(dc, x, y, w, h, "Cash", "-", pal.muted, {"no cash event yet"}, pal.border);
  x += w + pad;

  // P&L from the lanes
  double realized = d.Realized(), unrealized = d.Unrealized(), total = realized + unrealized;
  int closed = 0, wins = 0;
  for(const Lane &l : d.lanes) if(l.State() == "Closed") { closed++; if(l.Realized() > 0) wins++; }
  Card(dc, x, y, w, h, "P&L from fills and quotes", Money(total, true), total >= 0 ? pal.up : pal.down,
       {"realized " + Money(realized, true) + ", open " + Money(unrealized, true),
        std::to_string(d.Held()) + " held, " + std::to_string(d.Working()) + " working orders",
        std::to_string(closed) + " closed (" + std::to_string(wins) + " won)"}, pal.border);
  x += w + pad;

  // Health: kill switch, flatten, errors
  // Live: the kill files say whether the switch is on now (unkill leaves no ledger line);
  // a replay shows what the ledger said at that time
  std::string value = "running";
  wxColour vc = pal.up, frame = pal.border;
  std::vector<std::string> lines;
  lines.push_back(std::to_string(d.cycles) + " cycles, " + std::to_string(d.errors) + " errors (" +
                  std::to_string(d.counted_errors) + " counted)");
  bool killed = d.kill_secs >= 0;
  std::string kill_text = d.kill_reason;
  if(vs.cursor < 0 && today) {
    KillFile mk = ReadKillFile(vs.data.root + "/trading/KILL_" + vs.data.mode);
    KillFile ak = ReadKillFile(vs.data.root + "/trading/KILL");
    killed = mk.present || ak.present;
    if(killed) kill_text = mk.present ? mk.reason : "every mode: " + ak.reason;
    else if(d.kill_secs >= 0) lines.push_back("kill at " + ClockText(d.kill_secs, false) + " removed");
  }
  if(killed) {
    value = d.kill_secs >= 0 ? "KILL " + ClockText(d.kill_secs, false) : "KILL";
    vc = pal.down; frame = pal.down;
    lines.push_back(kill_text);
  }
  else if(d.flatten_secs >= 0) { value = "flattened " + ClockText(d.flatten_secs, false); vc = pal.warn; lines.push_back(d.flatten_reason); }
  else if(d.cycles == 0) { value = "not started"; vc = pal.muted; }
  if(d.last_error_secs >= 0) lines.push_back("last error " + ClockText(d.last_error_secs, false) + ": " + d.last_error);
  Card(dc, x, y, w, h, "Trader", value, vc, lines, frame);
}

class HeaderPanel : public wxPanel {
public:
  HeaderPanel(wxWindow *parent, ViewState &vs) : wxPanel(parent, wxID_ANY), vs_(vs) {
    SetBackgroundStyle(wxBG_STYLE_PAINT);
    SetMinSize(wxSize(-1, HEADER_HEIGHT));
    Bind(wxEVT_PAINT, [this](wxPaintEvent &) {
      wxAutoBufferedPaintDC pdc(this);
      wxGCDC dc(pdc);
      DrawHeader(dc, GetClientSize(), vs_);
    });
    Bind(wxEVT_SIZE, [this](wxSizeEvent &e) { Refresh(); e.Skip(); });
  }
private:
  ViewState &vs_;
};

// ----------------------------------------------------------- //
// Lanes: one row per ticker with its timeline
// ----------------------------------------------------------- //

const int ROW_HEIGHT = 34;
const int TOP_HEIGHT = 26;
// Column widths: ticker, state, modes, position, levels; the timeline takes the rest
// Column widths at the default font; ColW scales them with the font (a bigger font never overlaps)
const int COL_BASE[5] = { 64, 82, 130, 250, 230 };
static double col_scale = 1.0;
static int ColW(int i) { return (int)(COL_BASE[i] * col_scale); }
struct ColWidths { int operator[](int i) const { return ColW(i); } };
static const ColWidths COL_W;

static int TimelineLeft() { int x = 8; for(int i = 0; i < 5; i++) x += ColW(i); return x; }


static int TimeX(int secs, int left, int width)
{
  if(secs < TL_START()) secs = TL_START();
  if(secs > TL_END()) secs = TL_END();
  return left + (int)((double)(secs - TL_START()) / (TL_END() - TL_START()) * width);
}

static void DrawMark(wxDC &dc, const LaneMark &m, int x, int cy)
{
  switch(m.kind) {
    case mark_refused:
      dc.SetPen(wxPen(pal.refused, 1));
      dc.DrawLine(x - 3, cy - 3, x + 4, cy + 4); dc.DrawLine(x - 3, cy + 3, x + 4, cy - 4);
      break;
    case mark_candidate: case mark_exit_mode:
      dc.SetPen(wxPen(pal.warn, 1)); dc.SetBrush(*wxTRANSPARENT_BRUSH);
      dc.DrawCircle(x, cy, 4);
      break;
    case mark_buy_placed: case mark_sell_placed: {
      wxColour c = m.kind == mark_buy_placed ? pal.buy : pal.sell;
      dc.SetPen(wxPen(c, 1)); dc.SetBrush(*wxTRANSPARENT_BRUSH);
      wxPoint up[3] = { wxPoint(x, cy - 6), wxPoint(x - 5, cy + 4), wxPoint(x + 5, cy + 4) };
      wxPoint dn[3] = { wxPoint(x, cy + 6), wxPoint(x - 5, cy - 4), wxPoint(x + 5, cy - 4) };
      dc.DrawPolygon(3, m.kind == mark_buy_placed ? up : dn);
      break;
    }
    case mark_buy_filled: case mark_sell_filled: {
      wxColour c = m.kind == mark_buy_filled ? pal.buy : pal.sell;
      dc.SetPen(wxPen(c, 1)); dc.SetBrush(wxBrush(c));
      wxPoint up[3] = { wxPoint(x, cy - 7), wxPoint(x - 6, cy + 5), wxPoint(x + 6, cy + 5) };
      wxPoint dn[3] = { wxPoint(x, cy + 7), wxPoint(x - 6, cy - 5), wxPoint(x + 6, cy - 5) };
      dc.DrawPolygon(3, m.kind == mark_buy_filled ? up : dn);
      break;
    }
    case mark_cancel:
      dc.SetPen(wxPen(pal.cancel, 2));
      dc.DrawLine(x, cy - 6, x, cy + 6);
      break;
    case mark_replaced:
      dc.SetPen(wxPen(pal.accent, 1)); dc.SetBrush(*wxTRANSPARENT_BRUSH);
      dc.DrawRectangle(x - 3, cy - 3, 7, 7);
      break;
    case mark_stop:
      dc.SetPen(wxPen(pal.stop, 3));
      dc.DrawLine(x, cy - 9, x, cy + 9);
      break;
    case mark_human: {                   // the owner's command: a purple diamond
      wxColour c(0x8e, 0x44, 0xad);
      dc.SetPen(wxPen(c, 1)); dc.SetBrush(wxBrush(c));
      wxPoint d[4] = { wxPoint(x, cy - 7), wxPoint(x + 6, cy), wxPoint(x, cy + 7), wxPoint(x - 6, cy) };
      dc.DrawPolygon(4, d);
      break;
    }
  }
}

static std::string LevelsText(const Lane &l)
{
  auto get = [&l](const char *k) { auto it = l.levels.find(k); return it == l.levels.end() ? 0.0 : it->second; };
  if(l.levels.empty()) return l.refusals ? l.last_refusal : std::string();
  char buf[160];
  snprintf(buf, sizeof(buf), "buy %.2f  add %.2f  stop %.2f  T1 %.2f  T2 %.2f", get("Buy_Start"), get("Add_Price"),
           get("Stop_Exit"), get("Sell_Target_1"), get("Sell_Target_2"));
  return buf;
}

// Draws the lanes; rows from first_row, into a dc of the given width. Returns the full height.
static int DrawLanes(wxDC &dc, int width, int height, const ViewState &vs, int scroll_y)
{
  const TraderDay &d = vs.day;
  dc.SetPen(*wxTRANSPARENT_PEN);
  dc.SetBrush(wxBrush(pal.surface));
  dc.DrawRectangle(0, 0, width, height);
  int left = TimelineLeft(), tl_w = std::max(200, width - left - 12);
  wxFont head = UiFont(8.5, true), body = UiFont(9), bold = UiFont(10, true), small = UiFont(8);

  // Session shading and hour grid over the whole height
  int pre_end = TimeX(9 * 3600 + 1800, left, tl_w), post_start = TimeX(16 * 3600, left, tl_w);
  dc.SetPen(*wxTRANSPARENT_PEN);
  if(night_view) {          // the night session 20:00-04:00, the morning carry after it
    int morning = TimeX(28 * 3600, left, tl_w);
    dc.SetBrush(wxBrush(pal.post)); dc.DrawRectangle(left, 0, morning - left, height);
    dc.SetBrush(wxBrush(pal.pre)); dc.DrawRectangle(morning, 0, left + tl_w - morning, height);
  } else {
    dc.SetBrush(wxBrush(pal.pre)); dc.DrawRectangle(left, 0, pre_end - left, height);
    dc.SetBrush(wxBrush(pal.post)); dc.DrawRectangle(post_start, 0, left + tl_w - post_start, height);
  }
  dc.SetPen(wxPen(pal.grid, 1));
  for(int h = TL_START() / 3600; h <= TL_END() / 3600; h++) { int x = TimeX(h * 3600, left, tl_w); dc.DrawLine(x, TOP_HEIGHT, x, height); }

  // Rows
  int y = TOP_HEIGHT - scroll_y;
  int row = 0;
  for(const Lane &l : d.lanes) {
    if(y + ROW_HEIGHT >= TOP_HEIGHT && y < height) {
      bool sel = l.ticker == vs.selected;
      if(sel) {
        dc.SetPen(*wxTRANSPARENT_PEN); dc.SetBrush(wxBrush(pal.surface2));
        dc.DrawRectangle(0, y, left, ROW_HEIGHT);
      }
      dc.SetPen(wxPen(pal.border, 1));
      dc.DrawLine(0, y + ROW_HEIGHT - 1, width, y + ROW_HEIGHT - 1);
      int x = 8, ty = y + (ROW_HEIGHT - dc.GetCharHeight()) / 2 - 1;
      Text(dc, l.ticker, x, ty - 1, pal.text, bold); x += COL_W[0];
      std::string state = l.State();
      if(l.broken && state != "Closed") state += "!";
      Pill(dc, state, x, ty - 2, StateColour(l.State()), small); x += COL_W[1];
      std::string modes = l.entry_mode.empty() ? "-" : l.entry_mode;
      if(!l.SlotLabel().empty()) modes += " \u00b7 " + l.SlotLabel();     // a news slot / news book entry
      if(!l.exit_mode.empty()) modes += " / " + l.exit_mode;
      Text(dc, Fit(dc, modes, COL_W[2] - 8, body), x, ty, pal.text2, body); x += COL_W[2];

      // Position and P&L
      double held = l.Held();
      std::string pos;
      wxColour pc = pal.text2;
      if(held > 0) {
        double u = l.Unrealized();
        pos = Fmt("%.0f", held) + " @ " + Fmt("%.2f", l.AvgBuy());
        if(l.last_price > 0) pos += "  last " + Fmt("%.2f", l.last_price) + "  " + Money(u, true);
        pc = u >= 0 ? pal.up : pal.down;
      }
      else if(l.Sold() > 0) {
        double r = l.Realized();
        pos = Fmt("%.0f", l.Sold()) + " sold " + Fmt("%.2f", l.AvgBuy()) + " -> " + Fmt("%.2f", l.AvgSell()) + "  " +
              Money(r, true);
        pc = r >= 0 ? pal.up : pal.down;
      }
      else if(l.WorkingBuys() > 0) {
        pos = std::to_string(l.WorkingBuys()) + " buy order" + (l.WorkingBuys() == 1 ? "" : "s") + " working";
        if(l.last_price > 0) pos += ", last " + Fmt("%.2f", l.last_price);
      }
      else if(l.refusals > 0 && l.orders.empty()) pos = "refused x" + std::to_string(l.refusals);
      Text(dc, Fit(dc, pos, COL_W[3] - 8, body), x, ty, pc, body); x += COL_W[3];
      Text(dc, Fit(dc, LevelsText(l), COL_W[4] - 8, small), x, ty + 1, pal.muted, small);

      // Timeline: working span, held span, marks
      int cy = y + ROW_HEIGHT / 2;
      int end = vs.CursorOrNow();
      int first_buy = -1, buy_done = -1;
      for(const Order &o : l.orders) {
        if(o.side != "BUY") continue;
        if(first_buy < 0 || o.placed_secs < first_buy) first_buy = o.placed_secs;
      }
      if(first_buy >= 0) {
        buy_done = l.first_fill_secs >= 0 ? l.first_fill_secs : (l.WorkingBuys() > 0 ? end : -1);
        if(buy_done < 0) for(const Order &o : l.orders) if(o.side == "BUY") buy_done = std::max(buy_done, o.last_secs);
        int x1 = TimeX(first_buy, left, tl_w), x2 = TimeX(buy_done, left, tl_w);
        dc.SetPen(*wxTRANSPARENT_PEN); dc.SetBrush(wxBrush(pal.working));
        dc.DrawRectangle(x1, cy - 4, std::max(2, x2 - x1), 8);
      }
      if(l.first_fill_secs >= 0) {
        int stop_at = l.closed_secs >= 0 ? l.closed_secs : end;
        int x1 = TimeX(l.first_fill_secs, left, tl_w), x2 = TimeX(stop_at, left, tl_w);
        dc.SetPen(*wxTRANSPARENT_PEN); dc.SetBrush(wxBrush(pal.held));
        dc.DrawRectangle(x1, cy - 7, std::max(2, x2 - x1), 14);
      }
      for(const LaneMark &m : l.marks) DrawMark(dc, m, TimeX(m.secs, left, tl_w), cy);
    }
    y += ROW_HEIGHT;
    row++;
  }
  int full = TOP_HEIGHT + (int)d.lanes.size() * ROW_HEIGHT;

  // Cursor or now line
  int t = vs.CursorOrNow();
  if(t >= TL_START() && t <= TL_END()) {
    int x = TimeX(t, left, tl_w);
    dc.SetPen(wxPen(vs.cursor >= 0 ? pal.warn : pal.accent, 1, wxPENSTYLE_SHORT_DASH));
    dc.DrawLine(x, TOP_HEIGHT, x, height);
  }

  // Column titles and hours on top (drawn last so rows scroll under them)
  dc.SetPen(*wxTRANSPARENT_PEN); dc.SetBrush(wxBrush(pal.surface2));
  dc.DrawRectangle(0, 0, width, TOP_HEIGHT);
  dc.SetPen(wxPen(pal.border, 1)); dc.DrawLine(0, TOP_HEIGHT - 1, width, TOP_HEIGHT - 1);
  const char *titles[5] = { "Ticker", "State", "Entry / exit", "Position", "Levels" };
  int x = 8;
  for(int i = 0; i < 5; i++) { Text(dc, titles[i], x, 6, pal.text2, head); x += COL_W[i]; }
  const int h0 = TL_START() / 3600, h1 = TL_END() / 3600;
  for(int h = h0; h <= h1; h += (tl_w < 700 ? 2 : 1)) {
    int hx = TimeX(h * 3600, left, tl_w);
    std::string label = std::to_string(h % 24) + ":00";
    int lw = TextWidth(dc, label, small);
    int lx = h == h0 ? hx + 2 : (h == h1 ? hx - lw - 2 : hx - lw / 2);
    if((h == h0 || h == h1) && tl_w < 900) continue;   // no room next to the second and the next to last
    Text(dc, label, lx, 7, pal.muted, small);
  }
  if(d.lanes.empty()) {
    Text(dc, vs.data.FileExists() ? "No ticker events yet" : "No trader file: " + vs.data.tail.Path(), 16,
         TOP_HEIGHT + 16, pal.muted, body);
  }
  return full;
}

class LanesPanel : public wxScrolledCanvas {
public:
  LanesPanel(wxWindow *parent, ViewState &vs) : wxScrolledCanvas(parent, wxID_ANY), vs_(vs) {
    SetBackgroundStyle(wxBG_STYLE_PAINT);
    SetScrollRate(0, ROW_HEIGHT);
    Bind(wxEVT_PAINT, &LanesPanel::OnPaint, this);
    Bind(wxEVT_MOTION, &LanesPanel::OnMotion, this);
    Bind(wxEVT_LEFT_DOWN, &LanesPanel::OnClick, this);
    Bind(wxEVT_RIGHT_DOWN, [this](wxMouseEvent &e) {
      const Lane *l = LaneAt(e.GetPosition());
      if(l && on_menu) on_menu(*l);
    });
    Bind(wxEVT_SIZE, [this](wxSizeEvent &e) { Refresh(); e.Skip(); });
  }
  void Changed() {
    SetVirtualSize(-1, TOP_HEIGHT + (int)vs_.day.lanes.size() * ROW_HEIGHT + 4);
    Refresh();
  }
  std::function<void(const std::string &)> on_select;
  std::function<void(const Lane &)> on_menu;     // right-click: the ticker's controls

private:
  void OnPaint(wxPaintEvent &) {
    wxAutoBufferedPaintDC pdc(this);
    wxGCDC dc(pdc);
    int sx, sy;
    GetViewStart(&sx, &sy);
    wxSize sz = GetClientSize();
    DrawLanes(dc, sz.GetWidth(), sz.GetHeight(), vs_, sy * ROW_HEIGHT);
  }
  const Lane *LaneAt(const wxPoint &p) const {
    int sx, sy;
    GetViewStart(&sx, &sy);
    int row = (p.y - TOP_HEIGHT + sy * ROW_HEIGHT) / ROW_HEIGHT;
    if(p.y < TOP_HEIGHT || row < 0 || row >= (int)vs_.day.lanes.size()) return nullptr;
    return &vs_.day.lanes[(size_t)row];
  }
  void OnMotion(wxMouseEvent &e) {
    const Lane *l = LaneAt(e.GetPosition());
    if(!l) { UnsetToolTip(); return; }
    int left = TimelineLeft(), tl_w = std::max(200, GetClientSize().GetWidth() - left - 12);
    std::string tip = l->ticker + "  " + l->State();
    if(!l->entry_state.empty()) tip += " (" + l->entry_state + ")";
    if(!l->SlotLabel().empty()) tip += "  [" + l->SlotLabel() + "]";
    if(e.GetX() >= left) {   // nearest mark
      const LaneMark *best = nullptr;
      int best_d = 12;
      for(const LaneMark &m : l->marks) {
        int dx = abs(TimeX(m.secs, left, tl_w) - e.GetX());
        if(dx <= best_d) { best = &m; best_d = dx; }
      }
      if(best) tip += "\n" + ClockText(best->secs) + "  " + best->text;
    }
    for(const Order &o : l->orders) {
      double price = o.limit_price > 0 ? o.limit_price : o.stop_price;
      char buf[200];
      snprintf(buf, sizeof(buf), "\n%-4s %-4s %-9s %4.0f @ %.2f  %s", o.leg.c_str(), o.side.c_str(), o.order_type.c_str(),
               o.quantity, price, o.status.c_str());
      tip += buf;
      if(o.filled_qty > 0) tip += Fmt(" %.0f", o.filled_qty) + Fmt(" @ %.2f", o.filled_price);
      if(o.versions > 1) tip += " v" + std::to_string(o.versions);
      if(!o.cancel_reason.empty()) tip += " (" + o.cancel_reason + ")";
    }
    if(l->refusals) tip += "\nrefused x" + std::to_string(l->refusals) + ": " + l->last_refusal;
    wxString t = wxString::FromUTF8(tip);
    if(!GetToolTip() || GetToolTip()->GetTip() != t) SetToolTip(t);
  }
  void OnClick(wxMouseEvent &e) {
    const Lane *l = LaneAt(e.GetPosition());
    std::string t = l ? l->ticker : std::string();
    vs_.selected = (t == vs_.selected) ? std::string() : t;
    if(on_select) on_select(vs_.selected);
    Refresh();
  }
  ViewState &vs_;
};

// ----------------------------------------------------------- //
// Event log
// ----------------------------------------------------------- //

enum EventFilter { filter_no_cycles = 0, filter_all, filter_orders, filter_decisions, filter_errors };

class EventList : public wxListCtrl {
public:
  EventList(wxWindow *parent, ViewState &vs)
    : wxListCtrl(parent, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_VIRTUAL | wxLC_HRULES), vs_(vs) {
    auto tw = [this](const char *t) { return GetTextExtent(t).GetWidth() + 18; };   // columns sized to the font
    InsertColumn(0, "Time", wxLIST_FORMAT_LEFT, tw("00:00:00"));
    InsertColumn(1, "Event", wxLIST_FORMAT_LEFT, tw("cancel_requested"));
    InsertColumn(2, "Ticker", wxLIST_FORMAT_LEFT, tw("WWWWW"));
    InsertColumn(3, "Detail", wxLIST_FORMAT_LEFT, 900);
  }
  void SetFilter(EventFilter f) { filter_ = f; Changed(); }
  void Changed() {
    rows_.clear();
    for(size_t i = vs_.data.events.size(); i-- > 0;) {
      const TraderEvent &ev = vs_.data.events[i];
      if(vs_.cursor >= 0 && ev.secs > vs_.cursor) continue;
      if(!vs_.selected.empty() && ev.ticker != vs_.selected) continue;
      if(!Keep(ev)) continue;
      rows_.push_back(i);
    }
    SetItemCount((long)rows_.size());
    Refresh();
  }
private:
  bool Keep(const TraderEvent &ev) const {
    const std::string &e = ev.event;
    switch(filter_) {
      case filter_all: return true;
      case filter_orders: return e == "placed" || e == "status" || e == "cancel_requested" || e == "replaced";
      case filter_decisions: return e == "entry_mode" || e == "exit_mode" || e == "entry_levels" || e == "refused" ||
                                    e == "ext_stop" || e == "entry_broken";
      case filter_errors: return e == "error" || e == "kill" || e == "flattened";
      default: return e != "cycle_ok";
    }
  }
  wxString OnGetItemText(long item, long column) const override {
    if(item < 0 || (size_t)item >= rows_.size()) return wxString();
    const TraderEvent &ev = vs_.data.events[rows_[(size_t)item]];
    switch(column) {
      case 0: return ClockText(ev.secs);
      case 1: return wxString::FromUTF8(ev.event);
      case 2: return wxString::FromUTF8(ev.ticker);
      default: return wxString::FromUTF8(EventDetail(ev));
    }
  }
  wxItemAttr *OnGetItemAttr(long item) const override {
    if(item < 0 || (size_t)item >= rows_.size()) return nullptr;
    const std::string &e = vs_.data.events[rows_[(size_t)item]].event;
    static wxItemAttr err, fill, refused;
    err.SetTextColour(pal.down); fill.SetTextColour(pal.up); refused.SetTextColour(pal.muted);
    if(e == "error" || e == "kill" || e == "ext_stop" || e == "entry_broken") return &err;
    if(e == "refused" || e == "cycle_ok") return &refused;
    if(e == "status" && JNum(vs_.data.events[rows_[(size_t)item]].data, "filled_qty") > 0) return &fill;
    return nullptr;
  }
  ViewState &vs_;
  std::vector<size_t> rows_;
  EventFilter filter_ = filter_no_cycles;
};

// ----------------------------------------------------------- //
// Main window
// ----------------------------------------------------------- //

static const char *MODES[5] = { "paper", "live", "dry_run", "live_preview", "virtual" };

class FlowFrame : public wxFrame {
public:
  FlowFrame(const Options &opt) : wxFrame(nullptr, wxID_ANY, "OSA SIP trader flow", wxDefaultPosition, wxSize(1500, 940)),
                                   opt_(opt) {
    pal.Load();
    SetOsaIcons(this);
    osamon::AddLegalNoticesMenu(this);   // Help > About / Legal Notices
    SetBackgroundColour(pal.bg);
    {
      wxClientDC dc(this);
      dc.SetFont(UiFont(9));
      col_scale = std::max(1.0, dc.GetTextExtent("Cancelled").GetWidth() / 55.0);   // 55 px at the default font
    }
    wxPanel *root = new wxPanel(this);
    root->SetBackgroundColour(pal.bg);
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);

    header_ = new HeaderPanel(root, vs_);
    top->Add(header_, 0, wxEXPAND);

    // Controls
    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    mode_ = new wxChoice(root, wxID_ANY);
    for(const char *m : MODES) mode_->Append(m);
    broker_ = BrokerChoice(root, opt_.api);
    core_ = CoreChoice(root, opt_.main_root, opt_.core, cores_);
    side_ = SideChoice(root, opt_.side, true);
    day_ = new wxChoice(root, wxID_ANY);
    live_ = new wxToggleButton(root, wxID_ANY, "Live");
    night_view = opt_.side == "night";
    slider_ = new wxSlider(root, wxID_ANY, TL_END() / 60, TL_START() / 60, TL_END() / 60);
    time_ = new wxStaticText(root, wxID_ANY, "--:--", wxDefaultPosition, wxSize(70, -1));
    filter_ = new wxChoice(root, wxID_ANY);
    for(const char *f : { "Events (no cycle_ok)", "All events", "Orders", "Decisions", "Errors" }) filter_->Append(f);
    filter_->SetSelection(0);
    wxStaticText *legend = new wxStaticText(root, wxID_ANY,
      wxString::FromUTF8("△ buy placed  ▲ filled  ▽ sell placed  ▼ sold  | cancel  □ replaced  "
                         "○ mode  × refused  red bar: under stop  ◆ your command  (right-click a lane: controls)"));
    legend->SetForegroundColour(pal.muted);
    for(wxWindow *w : std::initializer_list<wxWindow *>{ time_ }) w->SetForegroundColour(pal.text);
    bar->Add(new wxStaticText(root, wxID_ANY, "Core"), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 10);
    bar->Add(core_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    bar->Add(new wxStaticText(root, wxID_ANY, "Broker"), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    bar->Add(broker_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    bar->Add(side_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 6);
    bar->Add(new wxStaticText(root, wxID_ANY, "Mode"), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    bar->Add(mode_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    bar->Add(new wxStaticText(root, wxID_ANY, "Day"), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    bar->Add(day_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    bar->Add(live_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    bar->Add(slider_, 1, wxALIGN_CENTER_VERTICAL | wxLEFT, 8);
    bar->Add(time_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 6);
    bar->Add(filter_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT | wxRIGHT, 10);
    top->Add(bar, 0, wxEXPAND | wxTOP | wxBOTTOM, 4);
    top->Add(legend, 0, wxLEFT | wxBOTTOM, 10);

    wxSplitterWindow *split = new wxSplitterWindow(root, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE | wxSP_3DSASH);
    lanes_ = new LanesPanel(split, vs_);
    events_ = new EventList(split, vs_);
    split->SplitHorizontally(lanes_, events_, -280);   // event log 280 px high
    split->SetMinimumPaneSize(80);
    split->SetSashGravity(0.65);
    wxBoxSizer *body = new wxBoxSizer(wxHORIZONTAL);
    body->Add(split, 1, wxEXPAND);
    if(opt_.control) {
      wxNotebook *side = new wxNotebook(root, wxID_ANY);
      control_ = new TraderControlPanel(side, opt_.root, opt_.osa_home, [this]() { return opt_.mode; }, opt_.api);
      regression_ = new RegressionControlPanel(side, opt_.root, opt_.osa_home, [this]() { return opt_.mode; }, opt_.api);
      { CoreInfo c = FindCore(opt_.main_root, opt_.core); control_->SetCore(c.name, c.root, c.production); }
      side->AddPage(control_, "Trader");
      side->AddPage(regression_, "Regressions");
      side->SetMinSize(wxSize(std::max(340, side->GetCharWidth() * 46), -1));   // wider with a bigger font
      if(opt_.panel == "regressions") side->SetSelection(1);
      control_->on_done = [this]() { if(vs_.data.Poll()) Redraw(true); };
      lanes_->on_menu = [this](const Lane &l) {
        if(vs_.cursor >= 0 || vs_.data.day != FlowToday()) {
          wxMessageBox("Controls act on today's live trading: switch to Live on today first.", "OSA trader control");
          return;
        }
        control_->TickerMenu(lanes_, l);
      };
      body->Add(side, 0, wxEXPAND | wxLEFT, 4);
    }
    top->Add(body, 1, wxEXPAND);
    root->SetSizer(top);

    status_ = CreateStatusBar(2);
    int widths[2] = { -1, 360 };
    status_->SetStatusWidths(2, widths);

    lanes_->on_select = [this](const std::string &) { events_->Changed(); UpdateStatus(); };
    mode_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { opt_.mode = MODES[mode_->GetSelection()]; LoadDays(); OpenDay(); });
    core_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) {     // another SIP model core: its own data root
      const CoreInfo &c = cores_[core_->GetSelection()];
      opt_.core = c.name;
      opt_.root = c.root;
      opt_.mode = c.production ? "paper" : c.run_mode;
      for(int i = 0; i < 5; i++) if(opt_.mode == MODES[i]) mode_->SetSelection(i);
      if(control_) control_->SetCore(c.name, c.root, c.production);
      if(regression_) regression_->SetRoot(c.root);
      LoadDays();
      OpenDay(FlowToday());
    });
    side_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) {
      opt_.side = SideOf(side_);
      night_view = opt_.side == "night";
      slider_->SetRange(TL_START() / 60, TL_END() / 60);
      vs_.cursor = -1;
      LoadDays();
      OpenDay(FlowToday());
    });
    broker_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) {   // another broker: its own ledgers and controls
      opt_.api = BrokerApi(broker_);
      if(control_) control_->SetApi(opt_.api);
      if(regression_) regression_->SetApi(opt_.api);
      LoadDays();
      OpenDay();
    });
    day_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) {
      std::string d = day_->GetStringSelection().ToStdString();
      vs_.following_today = d == FlowToday();
      OpenDay(d);
    });
    live_->Bind(wxEVT_TOGGLEBUTTON, [this](wxCommandEvent &) { SetTime(live_->GetValue() ? -1 : slider_->GetValue() * 60); });
    slider_->Bind(wxEVT_SLIDER, [this](wxCommandEvent &) { SetTime(slider_->GetValue() * 60); });
    filter_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { events_->SetFilter((EventFilter)filter_->GetSelection()); });
    timer_.Bind(wxEVT_TIMER, &FlowFrame::OnTimer, this);

    for(int i = 0; i < 5; i++) if(opt_.mode == MODES[i]) mode_->SetSelection(i);
    LoadDays();
    vs_.following_today = opt_.day.empty();
    OpenDay(opt_.day.empty() ? FlowToday() : opt_.day);
    if(opt_.at_secs >= 0) SetTime(opt_.at_secs); else SetTime(-1);
    timer_.Start(1000);
    OpenSize(this, wxSize(1600, 960));
  }

  // Tests: runs the control actions one after the other, then calls done
  void TestControl(std::vector<int> actions, std::function<void()> done) {
    if(!control_ || actions.empty()) { done(); return; }
    int a = actions.front();
    actions.erase(actions.begin());
    control_->on_done = [this, actions, done]() {
      if(vs_.data.Poll()) Redraw(true);
      CallAfter([this, actions, done]() { TestControl(actions, done); });
    };
    if(!control_->TestRun((size_t)a)) { std::cerr << "ERROR - test control refused\n"; done(); }
  }
  // Writes the header and the lanes to a PNG file (for headless checks)
  bool Snapshot(const std::string &path) {
    wxSize sz = GetClientSize();
    int w = std::max(1200, sz.GetWidth());
    int lanes_h = TOP_HEIGHT + (int)vs_.day.lanes.size() * ROW_HEIGHT + 8;
    wxBitmap bmp(w, HEADER_HEIGHT + lanes_h);
    {
      wxMemoryDC mdc(bmp);
      wxGCDC dc(mdc);
      DrawHeader(dc, wxSize(w, HEADER_HEIGHT), vs_);
      dc.SetDeviceOrigin(0, HEADER_HEIGHT);
      DrawLanes(dc, w, lanes_h, vs_, 0);
    }
    return bmp.ConvertToImage().SaveFile(wxString::FromUTF8(path), wxBITMAP_TYPE_PNG);
  }

private:
  void LoadDays() {
    days_ = TraderDays(opt_.root, opt_.api, opt_.mode, opt_.side);
    std::string today = FlowToday();
    if(std::find(days_.begin(), days_.end(), today) == days_.end()) days_.insert(days_.begin(), today);
    day_->Clear();
    for(const std::string &d : days_) day_->Append(d);
  }
  void OpenDay(const std::string &d = std::string()) {
    std::string day = d.empty() ? (vs_.data.day.empty() ? FlowToday() : vs_.data.day) : d;
    Options o = opt_;
    vs_.data.Open(o.root, o.api, o.mode, day, o.side, o.main_root);
    int idx = day_->FindString(day);
    if(idx == wxNOT_FOUND) { day_->Insert(day, 0); idx = 0; }
    day_->SetSelection(idx);
    vs_.selected.clear();
    Redraw(true);
  }
  void SetTime(int secs) {
    vs_.cursor = secs;
    live_->SetValue(secs < 0);
    if(secs >= 0) slider_->SetValue(secs / 60);
    Redraw(true);
  }
  void Redraw(bool rebuild) {
    if(rebuild) vs_.Rebuild();
    bool live = vs_.data.mode == "live";
    SetTitle(wxString::FromUTF8("OSA SIP trader flow - " + std::string(live ? "LIVE" : vs_.data.mode) + " - " + vs_.data.day));
    if(vs_.cursor < 0) slider_->SetValue(std::min(TL_END(), std::max(TL_START(), vs_.CursorOrNow())) / 60);
    time_->SetLabel(wxString::FromUTF8(vs_.cursor < 0 ? "live" : ClockText(vs_.cursor, false)));
    header_->Refresh();
    lanes_->Changed();
    events_->Changed();
    UpdateStatus();
  }
  void UpdateStatus() {
    status_->SetStatusText(wxString::FromUTF8(vs_.data.tail.Path() + (vs_.selected.empty() ? "" : "   showing " + vs_.selected)), 0);
    status_->SetStatusText(wxString::FromUTF8(std::to_string(vs_.data.events.size()) + " events, " +
                                              std::to_string(vs_.data.quotes.series.size()) + " quoted tickers, read only"), 1);
  }
  void OnTimer(wxTimerEvent &) {
    // Follow the date when watching today
    if(vs_.following_today && vs_.data.day != FlowToday()) { LoadDays(); OpenDay(FlowToday()); return; }
    if(control_) { control_->UpdateState(); control_->UpdateCommands(vs_.data.day == FlowToday() ? vs_.data.events : std::vector<TraderEvent>()); }
    if(regression_ && ++ticks_ % 5 == 0) regression_->UpdateState();
    bool changed = vs_.data.Poll();
    if(changed) Redraw(true);
    else if(vs_.cursor < 0) { header_->Refresh(); lanes_->Refresh(); }   // ages and the now line move
  }

  Options opt_;
  ViewState vs_;
  std::vector<std::string> days_;
  HeaderPanel *header_;
  LanesPanel *lanes_;
  EventList *events_;
  wxChoice *mode_, *day_, *filter_, *broker_, *core_, *side_;
  std::vector<CoreInfo> cores_;
  wxToggleButton *live_;
  wxSlider *slider_;
  wxStaticText *time_;
  wxStatusBar *status_;
  wxTimer timer_;
  TraderControlPanel *control_ = nullptr;
  RegressionControlPanel *regression_ = nullptr;
  int ticks_ = 0;
};

// ----------------------------------------------------------- //
// Application
// ----------------------------------------------------------- //

static Options options;

class FlowApp : public wxApp {
public:
  bool OnInit() override {
    wxInitAllImageHandlers();
    FlowFrame *frame = new FlowFrame(options);
    frame->Show();
    if(!options.test_actions.empty()) {
      CallAfter([frame]() {
        frame->TestControl(options.test_actions, [frame]() {
          frame->CallAfter([frame]() {
            std::cerr << "test control actions done\n";
            if(!options.snapshot.empty()) { frame->Snapshot(options.snapshot); frame->Close(true); }
          });
        });
      });
      return true;
    }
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
int FlowApp::exit_code = 0;

wxIMPLEMENT_APP_NO_MAIN(FlowApp);

// Text dump of the lanes, no GUI (for tests and ssh sessions)
static int Dump(const Options &opt)
{
  FlowData data;
  std::string day = opt.day.empty() ? FlowToday() : opt.day;
  data.Open(opt.root, opt.api, opt.mode, day, opt.side, opt.main_root);
  if(!data.FileExists()) { std::cerr << "ERROR - No trader file: " << data.tail.Path() << "\n"; return 1; }
  TraderDay d;
  d.Build(data.events, opt.at_secs, &data.quotes.series);
  printf("%s %s: %zu events to %s, %zu tickers, %d cycles, %d errors (%d counted)%s%s\n", opt.mode.c_str(), day.c_str(),
         d.events_used, ClockText(d.last_event_secs).c_str(), d.lanes.size(), d.cycles, d.errors, d.counted_errors,
         d.kill_secs >= 0 ? (", KILL " + ClockText(d.kill_secs) + " " + d.kill_reason).c_str() : "",
         d.flatten_secs >= 0 ? (", flattened " + ClockText(d.flatten_secs)).c_str() : "");
  if(d.goal.is_object())
    printf("goal: today %s, period %s, remaining %s, entries left %.0f\n", Money(JNum(d.goal, "today_pnl"), true).c_str(),
           Money(JNum(d.goal, "period_pnl"), true).c_str(), Money(JNum(d.goal, "remaining")).c_str(),
           JNum(d.goal, "entries_left"));
  printf("P&L from fills: realized %s, open %s\n", Money(d.Realized(), true).c_str(), Money(d.Unrealized(), true).c_str());
  printf("%-6s %-10s %-18s %8s %8s %8s %8s %10s %10s  %s\n", "Ticker", "State", "Entry/exit", "Bought", "AvgBuy", "Sold",
         "AvgSell", "Realized", "Open", "Orders");
  for(const Lane &l : d.lanes) {
    std::string modes = (l.entry_mode.empty() ? "-" : l.entry_mode) + (l.exit_mode.empty() ? "" : "/" + l.exit_mode);
    if(!l.SlotLabel().empty()) modes += " " + l.SlotLabel();
    std::string orders;
    for(const Order &o : l.orders) {
      orders += o.leg + ":" + o.status.substr(0, 4);
      if(o.filled_qty > 0) orders += Fmt("(%.0f)", o.filled_qty);
      orders += " ";
    }
    if(l.orders.empty() && l.refusals) orders = "refused x" + std::to_string(l.refusals) + ": " + l.last_refusal;
    printf("%-6s %-10s %-18s %8.0f %8.2f %8.0f %8.2f %10.2f %10.2f  %s\n", l.ticker.c_str(), l.State().c_str(),
           modes.c_str(), l.Bought(), l.AvgBuy(), l.Sold(), l.AvgSell(), l.Realized(), l.Unrealized(), orders.c_str());
  }
  return 0;
}

static void Usage()
{
  std::cout << ProgramDescription << " version " << VersionString << "\n"
            << "Usage: osa_trader_flow [args]\n"
            << "  --mode=MODE        paper (default), live, dry_run or live_preview\n"
            << "  --day=YYYY-MM-DD   day to show (default: today, following the date)\n"
            << "  --at=HH:MM         start replayed at this time instead of live\n"
            << "  --data=DIR         OSA data root (default $OSA_DATA or ~/osa_data)\n"
            << "  --api=NAME         the broker: webull (default), alpaca, ibkr, schwab or tradier (also the Broker picker)\n"
            << "  --core=NAME        the SIP model core (default the production core; also the Core picker)\n"
            << "  --side=long|short|night  the long trader (default), the short trader or the night trader (an evening)\n"
            << "  --osa-home=DIR     osa_prod checkout whose trader the control panel runs\n"
            << "                     (default $OSA_REPO or ~/git/osa_prod)\n"
            << "  --no-control       watch only: no control panel\n"
            << "  --panel=TAB        control tab shown first: trader (default) or regressions\n"
            << "  --snapshot=FILE    write the header and lanes to a PNG file and exit\n"
            << "  --dump             print the lanes as text and exit (no window)\n"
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
    else if(a == "--panel") options.panel = v;
    else if(a == "--test-control") {
      for(size_t p = 0; p < v.size();) { options.test_actions.push_back(atoi(v.c_str() + p)); p = v.find(',', p); if(p == std::string::npos) break; p++; }
    }
    else if(a == "--at") {
      int h = 0, m = 0;
      if(sscanf(v.c_str(), "%d:%d", &h, &m) != 2) { std::cerr << "ERROR - --at needs HH:MM\n"; return 1; }
      options.at_secs = h * 3600 + m * 60;
    }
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
  night_view = options.side == "night";
  if(options.dump) return Dump(options);
  return wxEntry(argc, argv);
}
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
