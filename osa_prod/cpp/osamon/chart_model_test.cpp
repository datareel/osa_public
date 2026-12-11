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

// The chart trading view's logic (chart_model.h) without a GUI: price snapping, the click-to-order
// mapping, the armed and fat-finger rules, the crosshair tag, the manual-bars JSON, VWAP and the SIP
// pick's levels. Run: cpp/build/osamon_chart_test (exit 0 = every check passed; each failure is printed).
#include "chart_model.h"

#include <math.h>
#include <stdio.h>
#include <unistd.h>

#include <filesystem>
#include <fstream>
#include <string>

using namespace osamon;

static int checks = 0, failures = 0;

static void Check(bool ok, const std::string &what)
{
  checks++;
  if(!ok) { failures++; fprintf(stderr, "FAIL: %s\n", what.c_str()); }
}
static void Near(double a, double b, const std::string &what)
{
  Check(fabs(a - b) < 1e-9, what + " (" + std::to_string(a) + " vs " + std::to_string(b) + ")");
}
static void Has(const std::string &s, const std::string &part, const std::string &what)
{
  Check(s.find(part) != std::string::npos, what + ": \"" + s + "\" has no \"" + part + "\"");
}

static void Snapping()
{
  Near(Tick(9.8), 0.01, "tick at $1+");
  Near(Tick(1.0), 0.01, "tick at $1");
  Near(Tick(0.9999), 0.0001, "tick under $1");
  Near(SnapPrice(9.8049), 9.80, "snap down to the cent");
  Near(SnapPrice(9.805), 9.81, "snap half up to the cent");
  Near(SnapPrice(0.48753), 0.4875, "snap to 1/100 cent under $1");
  Near(SnapPrice(0.99996), 1.0, "snap across $1");
  Near(SnapPrice(0.00001), 0.0001, "never under one tick");
  Near(SnapPrice(-3), 0, "no negative price");
  Check(PriceText(9.8) == "9.80", "price text 2 decimals");
  Check(PriceText(0.4875) == "0.4875", "price text 4 decimals under $1");
  Check(SessionOf(4 * 3600) == "pre" && SessionOf(9 * 3600 + 1799) == "pre", "pre-market");
  Check(SessionOf(9 * 3600 + 1800) == "regular" && SessionOf(16 * 3600 - 1) == "regular", "regular");
  Check(SessionOf(16 * 3600) == "post" && SessionOf(20 * 3600) == "", "after hours, closed");
}

static void Clicks()
{
  ClickSettings s;
  s.shares = 100;
  ClickOrder o = ClickToOrder(9.5, 10.0, "", 0, s);
  Check(!o.ok, "not armed: refused");
  Has(o.why, "not armed", "not armed reason");
  s.armed = true;
  o = ClickToOrder(9.5, 0, "", 0, s);
  Check(!o.ok, "no last price: refused");
  o = ClickToOrder(9.5049, 10.0, "", 0, s);
  Check(o.ok && o.side == "BUY", "under the last: buy long");
  Near(o.price, 9.50, "the click's price is snapped");
  Check(o.shares == 100 && o.stop == 0, "default size, no stop");
  o = ClickToOrder(10.4, 10.0, "", 0, s);
  Check(o.ok && o.side == "SHORT", "over the last: sell short");
  o = ClickToOrder(9.6, 10.0, "SHORT", 0, s);
  Check(o.ok && o.side == "SHORT" && fabs(o.price - 9.6) < 1e-9, "Shift+click: sell short at any price");
  o = ClickToOrder(10.5, 10.0, "BUY", 0, s);
  Check(o.ok && o.side == "BUY", "the menu's buy over the last");
  // fat-finger: 10% by default, a setting
  o = ClickToOrder(11.01, 10.0, "", 0, s);
  Check(!o.ok, "11.01 is 10.1% from 10: refused");
  Has(o.why, "fat-finger", "fat-finger reason");
  o = ClickToOrder(11.0, 10.0, "", 0, s);
  Check(o.ok, "exactly 10% is allowed");
  o = ClickToOrder(8.9, 10.0, "", 0, s);
  Check(!o.ok, "11% under: refused");
  s.fat_finger_pct = 15;
  o = ClickToOrder(8.9, 10.0, "", 0, s);
  Check(o.ok, "a wider fat-finger setting allows it");
  s.fat_finger_pct = 10;
  // drag: entry at the press, stop at the release; the stop's side picks the side
  o = ClickToOrder(9.8, 10.0, "", 9.5, s);
  Check(o.ok && o.side == "BUY" && fabs(o.stop - 9.5) < 1e-9, "drag down: buy with a stop under");
  o = ClickToOrder(9.8, 10.0, "", 10.2, s);
  Check(o.ok && o.side == "SHORT" && fabs(o.stop - 10.2) < 1e-9, "drag up: sell short with a stop over");
  o = ClickToOrder(9.8, 10.0, "BUY", 10.2, s);
  Check(!o.ok, "a buy's stop over the entry: refused");
  o = ClickToOrder(9.8, 10.0, "", 9.8004, s);
  Check(o.ok && o.stop == 0 && o.side == "BUY", "a drag that stays on the price is a click");
  // the short gate
  s.short_allowed = false;
  s.short_why = "the account is CASH: a cash account trades long only";
  o = ClickToOrder(10.3, 10.0, "", 0, s);
  Check(!o.ok, "cash account: short refused");
  Has(o.why, "cash account trades long only", "short refusal reason");
  o = ClickToOrder(9.7, 10.0, "", 0, s);
  Check(o.ok && o.side == "BUY", "cash account: buys still work");
  s.shares = 0;
  o = ClickToOrder(9.7, 10.0, "", 0, s);
  Check(!o.ok, "no size: refused");
}

static void Tags()
{
  Check(GlideTag(9.8, 10.0, 100) == "Buy long LMT 9.80 x 100 sh ($980.00)", "buy tag: " + GlideTag(9.8, 10.0, 100));
  Check(GlideTag(10.25, 10.0, 1000) == "Sell short LMT 10.25 x 1000 sh ($10,250.00)",
        "short tag: " + GlideTag(10.25, 10.0, 1000));
  Check(GlideTag(9.8, 10.0, 100, 9.3) == "Buy long LMT 9.80 x 100 sh ($980.00), risk $50.00 to stop 9.30",
        "buy tag with risk: " + GlideTag(9.8, 10.0, 100, 9.3));
  Has(GlideTag(10.2, 10.0, 100, 10.5), "risk $30.00 to stop 10.50", "short tag with risk");
  Check(GlideTag(0.4875, 0.5, 2000) == "Buy long LMT 0.4875 x 2000 sh ($975.00)", "sub-dollar tag");
  Check(GlideTag(9.8, 0, 100).empty(), "no last: no tag");
  Near(DefaultStop(10.0, "BUY", 3), 9.70, "default stop under a buy");
  Near(DefaultStop(10.0, "SHORT", 3), 10.30, "default stop over a short");
  Near(DefaultStop(10.0, "SHORT", 0), 0, "no default stop");
}

static void Data()
{
  nlohmann::json j = nlohmann::json::parse(R"({"ticker":"DUMP","interval":"1m","source":"alpaca_sip","day":"2026-10-29",
    "prior_close":9.05,"last":9.8,"bars":[[1793300000,9.4,9.9,9.3,9.8,3000,34200],[1793290000,9.3,9.6,9.2,9.5,200,14400],
    ["bad"],[1793300060,9.8,9.7,9.9,9.8,10,34260]]})");
  ChartData d = ParseChartData(j);
  Check(d.error.empty() && d.ticker == "DUMP" && d.interval_secs == 60, "parsed head");
  Check(d.candles.size() == 2, "bad rows dropped (a malformed one, high under low)");
  Check(d.candles[0].secs == 14400 && d.candles[1].secs == 34200, "sorted by time");
  Near(d.prior_close, 9.05, "prior close");
  Near(d.last, 9.8, "last = the last candle's close");
  std::vector<double> v = Vwap(d.candles);
  Near(v[0], (9.6 + 9.2 + 9.5) / 3, "vwap of the first candle");
  Near(v[1], ((9.6 + 9.2 + 9.5) / 3 * 200 + (9.9 + 9.3 + 9.8) / 3 * 3000) / 3200, "vwap after two");
  Check(ParseChartData(nlohmann::json()).error.size() > 0, "no answer: error");
  Check(ParseChartData(nlohmann::json::parse(R"({"ticker":"X","bars":[],"error":"no bars"})")).error == "no bars", "error kept");
}

static void Levels()
{
  std::filesystem::path root = std::filesystem::temp_directory_path() / ("osamon_chart_test_" + std::to_string(getpid()));
  std::filesystem::create_directories(root / "screeners/sip/reports");
  std::ofstream(root / "screeners/sip/reports/sip_daytrade_top10_regular.csv")
    << "DT_Rank,Ticker,Exit_Rules,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Sell_Target_3\n"
    << "1,AAA,\"EXIT below 1, never \"\"add\"\"\nsecond line\",0.4982,0.4875,0.4552,0.5438,0.553,0.5712\n"
    << "2,BBB,plain,1.12,1.05,0.935,1.21,1.25,1.3\n";
  std::ofstream(root / "screeners/sip/reports/sip_daytrade_top10.csv")
    << "Ticker,Buy_Start,Stop_Exit\nCCC,5,4.5\n";
  PickLevels a = ReadPickLevels(root.string(), "AAA", "regular");
  Check(a.found && a.list == "sip_daytrade_top10_regular.csv", "found in the session list");
  Near(a.entry, 0.4982, "entry"); Near(a.stop, 0.4552, "stop"); Near(a.t3, 0.5712, "T3");
  PickLevels b = ReadPickLevels(root.string(), "BBB", "regular");
  Check(b.found, "the row after a quoted line break");
  Near(b.t1, 1.21, "T1 after a quoted line break");
  Check(!ReadPickLevels(root.string(), "CCC", "regular").found, "not in this session's list: no levels");
  Check(ReadPickLevels(root.string(), "CCC", "post").found, "no post list: the blended list");
  Check(CsvFields("a,\"b,c\",d").size() == 3, "csv quoted comma");
  std::filesystem::remove_all(root);
}

int main()
{
  Snapping();
  Clicks();
  Tags();
  Data();
  Levels();
  printf("osamon_chart_test: %d checks, %d failed\n", checks, failures);
  return failures ? 1 : 0;
}
