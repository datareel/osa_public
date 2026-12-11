// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Header File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 11/04/2026
// Date Last Modified: 11/04/2026
// Copyright (c) 2001-2026 DataReel Software Development
// SPDX-License-Identifier: GPL-3.0-or-later
// ----------------------------------------------------------- //
// ---------- Include File Description and Details  ---------- //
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

OSA monitor: a reusable candlestick chart panel (native wx drawing, no
wxWebView). One day of 1m / 5m / 15m candles 4:00-20:00 ET with the
pre-market and after-hours shading, volume, VWAP, the prior close and any
overlay lines (a SIP pick's entry, targets and stop, working orders, a
position's average). The wheel zooms around the mouse; dragging pans (the
middle button always, the left button while the chart is not armed). A
crosshair follows the mouse: the right axis shows the price under it,
snapped to the order tick, and a tag from the owner (tag_text).

The panel never trades: a left click (or, armed, a drag from an entry to a
stop) and the right-click menu are handed to the owner (on_order, on_menu),
which maps them to an order form with chart_model.h's ClickToOrder.
*/
// ----------------------------------------------------------- //
#ifndef __OSAMON_CHART_PANEL_HPP__
#define __OSAMON_CHART_PANEL_HPP__

#include <wx/wx.h>

#include <functional>
#include <string>
#include <vector>

#include "chart_model.h"

namespace osamon {

class ChartPanel : public wxPanel {
public:
  struct Line {
    double price = 0;
    std::string label;
    wxColour colour;
    bool dashed = false;
  };

  explicit ChartPanel(wxWindow *parent);
  // New candles: the view stays where it was for the same ticker and interval, else shows the day
  void SetData(const ChartData &data);
  const ChartData &Data() const { return data_; }
  void SetLines(const std::vector<Line> &lines) { lines_ = lines; Refresh(); }
  void SetArmed(bool armed) { armed_ = armed; Refresh(); }
  bool Armed() const { return armed_; }
  void SetMessage(const std::string &text) { message_ = text; Refresh(); }   // shown when there are no candles
  // Tests and screenshots: put the crosshair at this price and time (secs < 0: the middle of the view)
  void SetHover(double price, int secs = -1, bool shift = false);

  // The crosshair tag at a price ("" = none); shift: Shift is held (sell short)
  std::function<std::string(double price, bool shift)> tag_text;
  // A left click (want "" or "SHORT" with Shift, stop 0) or, armed, a drag (want "", the stop at the release)
  std::function<void(double price, const std::string &want, double stop)> on_order;
  // The right-click menu at a price
  std::function<void(double price, const wxPoint &where)> on_menu;

private:
  wxRect Plot() const;
  double PriceAt(int y) const;
  int YOf(double price) const;
  int XOf(double secs) const;
  double SecsAt(int x) const;
  void FitPrices();
  void ResetView();
  void Paint(wxDC &dc);
  void OnMouse(wxMouseEvent &e);

  ChartData data_;
  std::vector<double> vwap_;
  std::vector<Line> lines_;
  std::string message_;
  double t0_ = 4 * 3600, t1_ = 20 * 3600;   // the visible span, ET seconds of the day
  double lo_ = 0, hi_ = 1;                  // the price span of the visible candles
  bool armed_ = false;
  bool hover_ = false, hover_shift_ = false;
  wxPoint mouse_;
  bool pressing_ = false, dragged_ = false, panning_ = false;
  wxPoint press_;
  double pan_t0_ = 0, pan_t1_ = 0;
};

} // namespace osamon

#endif // __OSAMON_CHART_PANEL_HPP__
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
