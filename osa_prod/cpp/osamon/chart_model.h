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

OSA monitor: the model of the candlestick chart (no GUI), shared by the
chart panel (chart_panel.h) and its unit test (chart_model_test.cpp):

  - candles of `osa_trader.sh manual-bars` (JSON), VWAP, prior close
  - price snapping to the order tick ($0.01 at $1 and over, $0.0001 under)
  - the click-to-order mapping of the chart trading view: a click under
    the last price is a buy long limit, over it a sell short limit (or the
    side the click asked for), the drag's release price is the stop; a
    click acts only while armed and never further from the last price
    than the fat-finger limit
  - the crosshair's order tag ("Buy long LMT 9.80 x 100 sh ($980.00)")
  - the SIP pick's levels for a ticker from the current session's list

Nothing here places an order: a click only fills the order form, which is
checked and confirmed like any other ticket.
*/
// ----------------------------------------------------------- //
#ifndef __OSAMON_CHART_MODEL_HPP__
#define __OSAMON_CHART_MODEL_HPP__

#include <map>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"

namespace osamon {

struct Candle {
  long long epoch = 0;     // bar start, Unix seconds
  int secs = 0;            // bar start, ET seconds of the day
  double open = 0, high = 0, low = 0, close = 0, volume = 0;
};

struct ChartData {
  std::string ticker, interval, source, day, error;
  double prior_close = 0;  // 0 = unknown
  double last = 0;
  std::vector<Candle> candles;
  int interval_secs = 300;
};

// The manual-bars JSON; a malformed answer gives error set and no candles
ChartData ParseChartData(const nlohmann::json &j);
int IntervalSeconds(const std::string &interval);          // "1m" 60, "5m" 300, "15m" 900

// The day's VWAP after each candle (typical price x volume from the first candle of the day: the
// extended-hours day from 4:00), 0 while no volume has traded
std::vector<double> Vwap(const std::vector<Candle> &candles);

// The order tick: $0.01 at $1 and over, $0.0001 under $1 (the price rule of the broker)
double Tick(double price);
double SnapPrice(double price);                              // to the nearest tick, never under one tick
std::string PriceText(double price);                         // "9.80" / "0.4875"

// The trading session of an ET second of the day: "pre" 4:00-9:30, "regular" 9:30-16:00,
// "post" 16:00-20:00, "" outside
std::string SessionOf(int secs);

// ---- the click-to-order mapping ----

struct ClickSettings {
  bool armed = false;
  double fat_finger_pct = 10.0;  // a click more than this % from the last price is refused
  int shares = 100;              // the default size
  bool short_allowed = true;     // the short gate (manual-status 'short'); false: a short click is refused
  std::string short_why;         // why not, shown with the refusal
};

struct ClickOrder {
  bool ok = false;
  std::string why;               // when not ok: why nothing was filled in
  std::string side;              // BUY or SHORT
  double price = 0;              // the limit, snapped
  double stop = 0;               // 0 = no stop from the drag
  int shares = 0;
};

// want: "" = by the price (under the last a buy, at or over it a sell short), "BUY", "SHORT" (Shift+click
// or the right-click menu). stop: the drag's release price (0 = a plain click); a stop on the wrong side of
// the entry (under it for a short, over it for a buy) is refused.
ClickOrder ClickToOrder(double price, double last, const std::string &want, double stop, const ClickSettings &s);

// The crosshair tag at `price`: under the last price "Buy long LMT p x N sh ($cost)", over it "Sell short LMT
// p x N sh ($proceeds)"; with a stop (> 0) ", risk $r to stop s". Empty without a last price or shares.
std::string GlideTag(double price, double last, int shares, double stop = 0, const std::string &want = "");
// The stop the tag uses at `price` for that side: pct under a buy, pct over a short (0 when pct <= 0)
double DefaultStop(double price, const std::string &side, double pct);

// ---- the SIP pick's levels ----

struct PickLevels {
  bool found = false;
  std::string list;              // the file it came from
  double entry = 0, add = 0, stop = 0, t1 = 0, t2 = 0, t3 = 0;
};

// One CSV line split into fields (quotes and "" escapes)
std::vector<std::string> CsvFields(const std::string &line);
// The ticker's levels in the session list of `session` (pre / regular / post: sip_daytrade_top10_<session>.csv,
// else the blended sip_daytrade_top10.csv) under root/screeners/sip/reports
PickLevels ReadPickLevels(const std::string &root, const std::string &ticker, const std::string &session);

} // namespace osamon

#endif // __OSAMON_CHART_MODEL_HPP__
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
