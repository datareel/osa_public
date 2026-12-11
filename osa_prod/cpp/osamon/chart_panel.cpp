// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 11/04/2026
// Date Last Modified: 11/04/2026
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

OSA monitor: the candlestick chart panel (chart_panel.h)
*/
// ----------------------------------------------------------- //
#include "chart_panel.h"

#include <wx/dcbuffer.h>
#include <wx/dcgraph.h>

#include <math.h>

#include <algorithm>

#include "view_common.h"

namespace osamon {

static const int AXIS_W = 86, TIME_H = 22, PAD = 6;
static const double MIN_SPAN_BARS = 12;

ChartPanel::ChartPanel(wxWindow *parent) : wxPanel(parent, wxID_ANY, wxDefaultPosition, wxSize(600, 360))
{
  SetBackgroundStyle(wxBG_STYLE_PAINT);
  SetCursor(wxCursor(wxCURSOR_CROSS));
  Bind(wxEVT_PAINT, [this](wxPaintEvent &) {
    wxAutoBufferedPaintDC pdc(this);
    wxGCDC dc(pdc);
    Paint(dc);
  });
  Bind(wxEVT_SIZE, [this](wxSizeEvent &e) { Refresh(); e.Skip(); });
  for(const wxEventTypeTag<wxMouseEvent> &t : { wxEVT_MOTION, wxEVT_LEFT_DOWN, wxEVT_LEFT_UP, wxEVT_RIGHT_UP, wxEVT_MIDDLE_DOWN,
                                                 wxEVT_MIDDLE_UP, wxEVT_MOUSEWHEEL, wxEVT_LEAVE_WINDOW, wxEVT_ENTER_WINDOW })
    Bind(t, &ChartPanel::OnMouse, this);
  Bind(wxEVT_MOUSE_CAPTURE_LOST, [this](wxMouseCaptureLostEvent &) { pressing_ = panning_ = dragged_ = false; Refresh(); });
}

wxRect ChartPanel::Plot() const
{
  wxSize sz = GetClientSize();
  return wxRect(PAD, PAD, std::max(10, sz.x - AXIS_W - PAD), std::max(10, sz.y - TIME_H - PAD));
}

// The price part of the plot: the volume bars take its bottom fifth
double ChartPanel::PriceAt(int y) const
{
  wxRect r = Plot();
  int h = r.height * 4 / 5;
  return hi_ - (double)(y - r.y) / std::max(1, h) * (hi_ - lo_);
}
int ChartPanel::YOf(double price) const
{
  wxRect r = Plot();
  int h = r.height * 4 / 5;
  return r.y + (int)lround((hi_ - price) / std::max(1e-12, hi_ - lo_) * h);
}
int ChartPanel::XOf(double secs) const
{
  wxRect r = Plot();
  return r.x + (int)lround((secs - t0_) / std::max(1.0, t1_ - t0_) * r.width);
}
double ChartPanel::SecsAt(int x) const
{
  wxRect r = Plot();
  return t0_ + (double)(x - r.x) / std::max(1, r.width) * (t1_ - t0_);
}

void ChartPanel::ResetView()
{
  if(data_.interval_secs <= 60 && !data_.candles.empty()) {     // 1m: the last two hours
    double end = std::max<double>(data_.candles.back().secs + 15 * 60, 6 * 3600);
    t1_ = std::min<double>(20 * 3600, end);
    t0_ = std::max<double>(4 * 3600, t1_ - 2 * 3600);
  }
  else { t0_ = 4 * 3600; t1_ = 20 * 3600; }
}

void ChartPanel::SetData(const ChartData &data)
{
  bool same = data.ticker == data_.ticker && data.interval == data_.interval && !data_.candles.empty();
  data_ = data;
  vwap_ = Vwap(data_.candles);
  if(!same) ResetView();
  Refresh();
}

void ChartPanel::SetHover(double price, int secs, bool shift)
{
  FitPrices();
  wxRect r = Plot();
  mouse_ = wxPoint(secs < 0 ? r.x + r.width / 2 : XOf(secs), YOf(price));
  hover_ = true;
  hover_shift_ = shift;
  Refresh();
}

// The price span: the visible candles, the last price and the prior close, and the lines near them
void ChartPanel::FitPrices()
{
  double lo = 1e300, hi = -1e300;
  for(const Candle &c : data_.candles) {
    if(c.secs + data_.interval_secs < t0_ || c.secs > t1_) continue;
    lo = std::min(lo, c.low); hi = std::max(hi, c.high);
  }
  if(lo > hi && data_.last > 0) { lo = hi = data_.last; }
  if(lo > hi) {
    for(const Line &l : lines_) if(l.price > 0) { lo = std::min(lo, l.price); hi = std::max(hi, l.price); }
  }
  if(lo > hi) { lo_ = 0; hi_ = 1; return; }
  double span = std::max(hi - lo, std::max(hi * 0.004, Tick(hi) * 10));
  double near_lo = lo - span * 0.6, near_hi = hi + span * 0.6;   // lines within reach join the view
  for(double p : { data_.last, data_.prior_close }) if(p > near_lo && p < near_hi) { lo = std::min(lo, p); hi = std::max(hi, p); }
  for(const Line &l : lines_)
    if(l.price > near_lo && l.price < near_hi) { lo = std::min(lo, l.price); hi = std::max(hi, l.price); }
  span = std::max(hi - lo, std::max(hi * 0.004, Tick(hi) * 10));
  lo_ = std::max(0.0, lo - span * 0.07);
  hi_ = hi + span * 0.07;
}

static double NiceStep(double span, int lines)
{
  double raw = span / std::max(1, lines), mag = pow(10.0, floor(log10(raw)));
  for(double m : { 1.0, 2.0, 2.5, 5.0, 10.0 }) if(m * mag >= raw) return m * mag;
  return 10 * mag;
}

static std::string ClockLabel(int secs)
{
  char buf[16];
  snprintf(buf, sizeof(buf), "%d:%02d", secs / 3600, secs / 60 % 60);
  return buf;
}

// A price box on the right axis
static void AxisBox(wxDC &dc, const wxRect &plot, int y, const std::string &text, const wxColour &fill,
                    const wxColour &fg, const wxFont &f)
{
  dc.SetFont(f);
  wxSize t = dc.GetTextExtent(wxString::FromUTF8(text));
  int x = plot.GetRight() + 2, h = t.y + 4;
  dc.SetPen(*wxTRANSPARENT_PEN);
  dc.SetBrush(wxBrush(fill));
  dc.DrawRoundedRectangle(x, y - h / 2, std::max(t.x + 10, AXIS_W - 6), h, 3);
  dc.SetTextForeground(fg);
  dc.DrawText(wxString::FromUTF8(text), x + 5, y - t.y / 2);
}

void ChartPanel::Paint(wxDC &dc)
{
  wxSize sz = GetClientSize();
  wxRect r = Plot();
  dc.SetPen(*wxTRANSPARENT_PEN);
  dc.SetBrush(wxBrush(pal.surface));
  dc.DrawRectangle(0, 0, sz.x, sz.y);
  FitPrices();
  wxFont small = UiFont(8), mid = UiFont(9), bold = UiFont(9, true);
  int price_h = r.height * 4 / 5;
  wxRect vol(r.x, r.y + price_h, r.width, r.height - price_h);

  // sessions: pre-market and after hours shaded
  dc.SetClippingRegion(r);
  for(auto band : { std::pair<int, int>(4 * 3600, 9 * 3600 + 1800), std::pair<int, int>(16 * 3600, 20 * 3600) }) {
    int x0 = std::max(r.x, XOf(band.first)), x1 = std::min(r.GetRight(), XOf(band.second));
    if(x1 > x0) {
      dc.SetBrush(wxBrush(band.first == 4 * 3600 ? pal.pre : pal.post));
      dc.DrawRectangle(x0, r.y, x1 - x0, r.height);
    }
  }
  // price grid
  double step = NiceStep(hi_ - lo_, std::max(3, price_h / 60));
  dc.SetPen(wxPen(pal.grid, 1));
  for(double p = ceil(lo_ / step) * step; p <= hi_; p += step) dc.DrawLine(r.x, YOf(p), r.GetRight(), YOf(p));
  // time grid: every hour, or every 30 / 15 minutes zoomed in
  double span = t1_ - t0_;
  int tstep = span > 6 * 3600 ? 3600 : span > 2 * 3600 ? 1800 : span > 3600 ? 900 : 300;
  for(int t = (int)ceil(t0_ / tstep) * tstep; t <= t1_; t += tstep) dc.DrawLine(XOf(t), r.y, XOf(t), r.GetBottom());
  dc.DestroyClippingRegion();

  // the axes' labels
  dc.SetFont(small);
  dc.SetTextForeground(pal.text2);
  for(double p = ceil(lo_ / step) * step; p <= hi_; p += step) {
    int y = YOf(p);
    if(y < r.y + 4 || y > r.y + price_h - 4) continue;
    wxString s = wxString::FromUTF8(PriceText(p));
    dc.DrawText(s, r.GetRight() + 6, y - dc.GetTextExtent(s).y / 2);
  }
  for(int t = (int)ceil(t0_ / tstep) * tstep; t <= t1_; t += tstep) {
    wxString s = wxString::FromUTF8(ClockLabel(t));
    int w = dc.GetTextExtent(s).x;
    if(XOf(t) - w / 2 >= r.x && XOf(t) + w / 2 <= r.GetRight()) dc.DrawText(s, XOf(t) - w / 2, r.GetBottom() + 4);
  }
  dc.SetPen(wxPen(pal.border, 1));
  dc.SetBrush(*wxTRANSPARENT_BRUSH);
  dc.DrawRectangle(r);

  if(data_.candles.empty()) {
    std::string text = !message_.empty() ? message_ : !data_.error.empty() ? data_.error :
                       data_.ticker.empty() ? "Enter a ticker" : "loading " + data_.ticker + " ...";
    dc.SetFont(UiFont(11));
    dc.SetTextForeground(pal.muted);
    wxString s = wxString::FromUTF8(text);
    wxSize t = dc.GetTextExtent(s);
    dc.DrawText(s, r.x + (r.width - t.x) / 2, r.y + (r.height - t.y) / 2);
  }

  dc.SetClippingRegion(r);
  double bar_w = std::max(1.0, (double)data_.interval_secs / std::max(1.0, span) * r.width);
  double body_w = std::max(1.0, bar_w * 0.7);
  // volume
  double vmax = 0;
  for(const Candle &c : data_.candles) if(c.secs + data_.interval_secs >= t0_ && c.secs <= t1_) vmax = std::max(vmax, c.volume);
  for(const Candle &c : data_.candles) {
    if(c.secs + data_.interval_secs < t0_ || c.secs > t1_ || vmax <= 0) continue;
    int h = (int)(c.volume / vmax * (vol.height - 4));
    int x = XOf(c.secs + data_.interval_secs / 2.0);
    wxColour col = c.close >= c.open ? pal.up : pal.down;
    dc.SetPen(*wxTRANSPARENT_PEN);
    dc.SetBrush(wxBrush(wxColour(col.Red(), col.Green(), col.Blue(), 110)));
    dc.DrawRectangle(x - (int)(body_w / 2), vol.GetBottom() - h, std::max(1, (int)body_w), h);
  }
  // candles
  for(const Candle &c : data_.candles) {
    if(c.secs + data_.interval_secs < t0_ || c.secs > t1_) continue;
    int x = XOf(c.secs + data_.interval_secs / 2.0);
    wxColour col = c.close >= c.open ? pal.up : pal.down;
    dc.SetPen(wxPen(col, 1));
    dc.DrawLine(x, YOf(c.high), x, YOf(c.low));
    int top = YOf(std::max(c.open, c.close)), bot = YOf(std::min(c.open, c.close));
    dc.SetBrush(wxBrush(col));
    if(body_w >= 3) dc.DrawRectangle(x - (int)(body_w / 2), top, (int)body_w, std::max(1, bot - top));
    else dc.DrawLine(x, top, x, std::max(top + 1, bot));
  }
  // VWAP
  if(vwap_.size() == data_.candles.size() && vwap_.size() > 1) {
    dc.SetPen(wxPen(wxColour(0xf0, 0x9a, 0x1a), 2));
    wxPoint prev;
    bool have = false;
    for(size_t i = 0; i < vwap_.size(); i++) {
      if(vwap_[i] <= 0) continue;
      wxPoint p(XOf(data_.candles[i].secs + data_.interval_secs / 2.0), YOf(vwap_[i]));
      if(have) dc.DrawLine(prev, p);
      prev = p;
      have = true;
    }
  }
  // prior close
  if(data_.prior_close > 0) {
    dc.SetPen(wxPen(pal.muted, 1, wxPENSTYLE_SHORT_DASH));
    dc.DrawLine(r.x, YOf(data_.prior_close), r.GetRight(), YOf(data_.prior_close));
    dc.SetFont(small);
    wxString s = "prior close " + wxString::FromUTF8(PriceText(data_.prior_close));
    wxSize t = dc.GetTextExtent(s);
    dc.SetPen(*wxTRANSPARENT_PEN);
    dc.SetBrush(wxBrush(pal.surface));
    dc.DrawRectangle(r.x + 2, YOf(data_.prior_close) - t.y - 1, t.x + 6, t.y);
    dc.SetTextForeground(pal.text2);
    dc.DrawText(s, r.x + 5, YOf(data_.prior_close) - t.y - 1);
  }
  // overlay lines: picks, working orders, positions
  for(const Line &l : lines_) {
    if(l.price <= 0) continue;
    int y = YOf(l.price);
    if(y < r.y || y > r.y + price_h) continue;
    dc.SetPen(wxPen(l.colour, 1, l.dashed ? wxPENSTYLE_LONG_DASH : wxPENSTYLE_SOLID));
    dc.DrawLine(r.x, y, r.GetRight(), y);
    dc.SetFont(small);
    wxString s = wxString::FromUTF8(l.label + " " + PriceText(l.price));
    wxSize t = dc.GetTextExtent(s);
    dc.SetPen(*wxTRANSPARENT_PEN);
    dc.SetBrush(wxBrush(pal.surface));
    dc.DrawRectangle(r.GetRight() - t.x - 8, y - t.y - 1, t.x + 6, t.y);
    dc.SetTextForeground(l.colour);
    dc.DrawText(s, r.GetRight() - t.x - 5, y - t.y - 1);
  }
  // the last price
  if(data_.last > 0) {
    dc.SetPen(wxPen(pal.accent, 1, wxPENSTYLE_DOT));
    dc.DrawLine(r.x, YOf(data_.last), r.GetRight(), YOf(data_.last));
  }
  // an armed drag: the entry, the stop and the risk between them
  if(pressing_ && dragged_ && armed_ && !panning_) {
    int y0 = press_.y, y1 = mouse_.y;
    bool shortish = y1 < y0;                         // the stop over the entry: a short
    dc.SetPen(*wxTRANSPARENT_PEN);
    dc.SetBrush(wxBrush(wxColour(pal.down.Red(), pal.down.Green(), pal.down.Blue(), 50)));
    dc.DrawRectangle(r.x, std::min(y0, y1), r.width, abs(y1 - y0));
    dc.SetPen(wxPen(shortish ? pal.down : pal.up, 2));
    dc.DrawLine(r.x, y0, r.GetRight(), y0);
    dc.SetPen(wxPen(pal.down, 2, wxPENSTYLE_SHORT_DASH));
    dc.DrawLine(r.x, y1, r.GetRight(), y1);
  }
  // the crosshair
  bool inside = hover_ && r.Contains(mouse_) && mouse_.y <= r.y + price_h;
  if(inside) {
    dc.SetPen(wxPen(pal.text2, 1, wxPENSTYLE_SHORT_DASH));
    dc.DrawLine(r.x, mouse_.y, r.GetRight(), mouse_.y);
    dc.DrawLine(mouse_.x, r.y, mouse_.x, r.GetBottom());
  }
  dc.DestroyClippingRegion();

  // right axis boxes: the last price, then the crosshair's snapped price on top
  if(data_.last > 0 && YOf(data_.last) >= r.y && YOf(data_.last) <= r.y + price_h)
    AxisBox(dc, r, YOf(data_.last), PriceText(data_.last), pal.accent, *wxWHITE, bold);
  if(inside) {
    double p = SnapPrice(PriceAt(mouse_.y));
    AxisBox(dc, r, mouse_.y, PriceText(p), pal.text, pal.surface, bold);
    // the time under the crosshair
    int secs = (int)SecsAt(mouse_.x);
    dc.SetFont(small);
    wxString ts = wxString::FromUTF8(ClockLabel(secs));
    wxSize tt = dc.GetTextExtent(ts);
    dc.SetPen(*wxTRANSPARENT_PEN);
    dc.SetBrush(wxBrush(pal.text));
    dc.DrawRoundedRectangle(mouse_.x - tt.x / 2 - 4, r.GetBottom() + 2, tt.x + 8, tt.y + 4, 3);
    dc.SetTextForeground(pal.surface);
    dc.DrawText(ts, mouse_.x - tt.x / 2, r.GetBottom() + 4);
    // the order tag
    std::string tag = tag_text ? tag_text(p, hover_shift_) : std::string();
    if(!tag.empty()) {
      bool buy = tag.rfind("Buy", 0) == 0;
      dc.SetFont(bold);
      wxString s = wxString::FromUTF8(tag);
      wxSize t = dc.GetTextExtent(s);
      int x = mouse_.x + 14, y = mouse_.y - t.y - 12;
      if(x + t.x + 12 > r.GetRight()) x = mouse_.x - t.x - 26;
      if(x < r.x + 2) x = r.x + 2;                     // a long readout: kept inside the plot
      if(y < r.y + 2) y = mouse_.y + 12;
      wxColour fill = buy ? wxColour(0x1f, 0xb3, 0x73) : wxColour(0xe6, 0x45, 0x4b);
      if(!armed_) fill = wxColour(0x80, 0x80, 0x80);
      dc.SetPen(*wxTRANSPARENT_PEN);
      dc.SetBrush(wxBrush(wxColour(fill.Red(), fill.Green(), fill.Blue(), 230)));
      dc.DrawRoundedRectangle(x, y, t.x + 12, t.y + 6, 4);
      dc.SetTextForeground(*wxWHITE);
      dc.DrawText(s, x + 6, y + 3);
    }
  }
  // armed: a red frame, so a live click is never a surprise
  if(armed_) {
    dc.SetPen(wxPen(wxColour(0xe6, 0x45, 0x4b), 3));
    dc.SetBrush(*wxTRANSPARENT_BRUSH);
    dc.DrawRectangle(1, 1, sz.x - 2, sz.y - 2);
  }
}

void ChartPanel::OnMouse(wxMouseEvent &e)
{
  wxRect r = Plot();
  wxEventType t = e.GetEventType();
  if(t == wxEVT_LEAVE_WINDOW) { if(!pressing_) { hover_ = false; Refresh(); } return; }
  if(t == wxEVT_ENTER_WINDOW) { hover_ = true; return; }
  mouse_ = e.GetPosition();
  hover_ = true;
  hover_shift_ = e.ShiftDown();
  if(t == wxEVT_MOUSEWHEEL) {          // zoom around the mouse
    double at = SecsAt(mouse_.x), f = e.GetWheelRotation() > 0 ? 0.8 : 1.25;
    double min_span = MIN_SPAN_BARS * data_.interval_secs, span = std::clamp((t1_ - t0_) * f, min_span, 16.0 * 3600);
    double left = (at - t0_) / std::max(1.0, t1_ - t0_);
    t0_ = at - span * left;
    t1_ = t0_ + span;
    if(t0_ < 4 * 3600) { t1_ += 4 * 3600 - t0_; t0_ = 4 * 3600; }
    if(t1_ > 20 * 3600) { t0_ -= t1_ - 20 * 3600; t1_ = 20 * 3600; }
    t0_ = std::max<double>(t0_, 4 * 3600);
    Refresh();
    return;
  }
  if(t == wxEVT_LEFT_DOWN || t == wxEVT_MIDDLE_DOWN) {
    if(!r.Contains(mouse_)) return;
    pressing_ = true;
    dragged_ = false;
    panning_ = t == wxEVT_MIDDLE_DOWN || !armed_;
    press_ = mouse_;
    pan_t0_ = t0_; pan_t1_ = t1_;
    if(!HasCapture()) CaptureMouse();
    return;
  }
  if(t == wxEVT_MOTION) {
    if(pressing_ && abs(mouse_.x - press_.x) + abs(mouse_.y - press_.y) > 4) dragged_ = true;
    if(pressing_ && dragged_ && panning_) {
      double dt = (double)(press_.x - mouse_.x) / std::max(1, r.width) * (pan_t1_ - pan_t0_);
      double a = pan_t0_ + dt, b = pan_t1_ + dt;
      if(a < 4 * 3600) { b += 4 * 3600 - a; a = 4 * 3600; }
      if(b > 20 * 3600) { a -= b - 20 * 3600; b = 20 * 3600; }
      t0_ = a; t1_ = b;
    }
    Refresh();
    return;
  }
  if(t == wxEVT_LEFT_UP || t == wxEVT_MIDDLE_UP) {
    if(HasCapture()) ReleaseMouse();
    bool was = pressing_, drag = dragged_, pan = panning_;
    pressing_ = dragged_ = panning_ = false;
    Refresh();
    if(!was || t == wxEVT_MIDDLE_UP || (drag && pan)) return;
    if(!on_order) return;
    if(drag) on_order(PriceAt(press_.y), "", PriceAt(mouse_.y));          // armed: entry at the press, stop here
    else if(r.Contains(mouse_) && mouse_.y <= r.y + r.height * 4 / 5)    // the price part, not the volume
      on_order(PriceAt(mouse_.y), e.ShiftDown() ? "SHORT" : "", 0);
    return;
  }
  if(t == wxEVT_RIGHT_UP && r.Contains(mouse_) && mouse_.y <= r.y + r.height * 4 / 5 && on_menu)
    on_menu(PriceAt(mouse_.y), mouse_);
}

} // namespace osamon
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
