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

OSA monitor: the candlestick chart's model (chart_model.h)
*/
// ----------------------------------------------------------- //
#include "chart_model.h"

#include <math.h>
#include <stdio.h>

#include <algorithm>
#include <fstream>

namespace osamon {

int IntervalSeconds(const std::string &interval)
{
  if(interval == "1m") return 60;
  if(interval == "15m") return 900;
  return 300;
}

ChartData ParseChartData(const nlohmann::json &j)
{
  ChartData d;
  if(!j.is_object()) { d.error = "no answer from manual-bars"; return d; }
  d.ticker = j.value("ticker", "");
  d.interval = j.value("interval", "5m");
  d.interval_secs = IntervalSeconds(d.interval);
  d.source = j.value("source", "");
  d.day = j.contains("day") && j["day"].is_string() ? j["day"].get<std::string>() : std::string();
  d.error = j.contains("error") && j["error"].is_string() ? j["error"].get<std::string>() : std::string();
  if(j.contains("prior_close") && j["prior_close"].is_number()) d.prior_close = j["prior_close"].get<double>();
  if(j.contains("bars") && j["bars"].is_array()) {
    for(const nlohmann::json &b : j["bars"]) {
      if(!b.is_array() || b.size() < 6) continue;
      bool numbers = true;
      for(size_t i = 0; i < b.size() && i < 7; i++) numbers = numbers && b[i].is_number();
      if(!numbers) continue;
      Candle c;
      c.epoch = b[0].get<long long>();
      c.open = b[1].get<double>(); c.high = b[2].get<double>(); c.low = b[3].get<double>(); c.close = b[4].get<double>();
      c.volume = b[5].get<double>();
      c.secs = b.size() >= 7 ? b[6].get<int>() : 0;
      if(c.high < c.low || c.close <= 0) continue;
      d.candles.push_back(c);
    }
  }
  std::sort(d.candles.begin(), d.candles.end(), [](const Candle &a, const Candle &b) { return a.epoch < b.epoch; });
  if(!d.candles.empty()) d.last = d.candles.back().close;
  else if(j.contains("last") && j["last"].is_number()) d.last = j["last"].get<double>();
  return d;
}

std::vector<double> Vwap(const std::vector<Candle> &candles)
{
  std::vector<double> out;
  double pv = 0, v = 0;
  for(const Candle &c : candles) {
    pv += (c.high + c.low + c.close) / 3.0 * c.volume;
    v += c.volume;
    out.push_back(v > 0 ? pv / v : 0.0);
  }
  return out;
}

double Tick(double price) { return price < 1.0 ? 0.0001 : 0.01; }

double SnapPrice(double price)
{
  if(!(price > 0)) return 0;
  double tick = Tick(price);
  double snapped = floor(price / tick + 0.5) * tick;
  snapped = floor(snapped / tick + 0.5) * tick;           // no 9.799999 left over
  return std::max(snapped, tick);
}

std::string PriceText(double price)
{
  char buf[32];
  snprintf(buf, sizeof(buf), price < 1.0 ? "%.4f" : "%.2f", price);
  return buf;
}

static std::string MoneyText(double v)
{
  char buf[48];
  snprintf(buf, sizeof(buf), "%.2f", fabs(v));
  std::string s = buf, whole = s.substr(0, s.find('.')), frac = s.substr(s.find('.'));
  std::string grouped;
  for(size_t i = 0; i < whole.size(); i++) {
    if(i && (whole.size() - i) % 3 == 0) grouped += ',';
    grouped += whole[i];
  }
  return std::string(v < 0 ? "-$" : "$") + grouped + frac;
}

std::string SessionOf(int secs)
{
  if(secs >= 4 * 3600 && secs < 9 * 3600 + 1800) return "pre";
  if(secs >= 9 * 3600 + 1800 && secs < 16 * 3600) return "regular";
  if(secs >= 16 * 3600 && secs < 20 * 3600) return "post";
  return "";
}

static std::string SideFor(double price, double last, const std::string &want)
{
  if(want == "BUY" || want == "SHORT") return want;
  return price < last ? "BUY" : "SHORT";
}

ClickOrder ClickToOrder(double price, double last, const std::string &want, double stop, const ClickSettings &s)
{
  ClickOrder o;
  if(!s.armed) { o.why = "not armed: switch Armed on to trade from the chart"; return o; }
  if(!(last > 0)) { o.why = "no last price yet: wait for the chart's candles"; return o; }
  double p = SnapPrice(price);
  if(!(p > 0)) { o.why = "not a price"; return o; }
  double dist = fabs(p / last - 1.0) * 100.0;
  if(dist > s.fat_finger_pct + 1e-9) {
    char buf[200];
    snprintf(buf, sizeof(buf), "refused: %s is %.1f%% from the last price %s (the fat-finger limit is %g%%)",
             PriceText(p).c_str(), dist, PriceText(last).c_str(), s.fat_finger_pct);
    o.why = buf;
    return o;
  }
  double sp = stop > 0 ? SnapPrice(stop) : 0;
  std::string side;
  if(want.empty() && sp > 0 && sp != p) side = sp < p ? "BUY" : "SHORT";   // a drag: the stop's side picks it
  else side = SideFor(p, last, want);
  if(sp > 0 && sp == p) sp = 0;                                             // a drag that never left the price
  if(sp > 0 && side == "BUY" && sp >= p) { o.why = "a buy's stop is under the entry: drag down from the entry"; return o; }
  if(sp > 0 && side == "SHORT" && sp <= p) { o.why = "a short's stop is over the entry: drag up from the entry"; return o; }
  if(side == "SHORT" && !s.short_allowed) {
    o.why = "Sell short not available" + (s.short_why.empty() ? std::string() : ": " + s.short_why);
    return o;
  }
  if(s.shares <= 0) { o.why = "set the size (shares) first"; return o; }
  o.ok = true;
  o.side = side;
  o.price = p;
  o.stop = sp;
  o.shares = s.shares;
  return o;
}

double DefaultStop(double price, const std::string &side, double pct)
{
  if(!(pct > 0) || !(price > 0)) return 0;
  return SnapPrice(side == "SHORT" ? price * (1 + pct / 100.0) : price * (1 - pct / 100.0));
}

std::string GlideTag(double price, double last, int shares, double stop, const std::string &want)
{
  if(!(last > 0) || shares <= 0 || !(price > 0)) return "";
  double p = SnapPrice(price);
  std::string side = SideFor(p, last, want);
  std::string s = std::string(side == "BUY" ? "Buy long" : "Sell short") + " LMT " + PriceText(p) + " x " +
                  std::to_string(shares) + " sh (" + MoneyText(p * shares) + ")";
  if(stop > 0) {
    double sp = SnapPrice(stop);
    double risk = (side == "BUY" ? p - sp : sp - p) * shares;
    if(risk > 0) s += ", risk " + MoneyText(risk) + " to stop " + PriceText(sp);
  }
  return s;
}

std::vector<std::string> CsvFields(const std::string &line)
{
  std::vector<std::string> out;
  std::string cur;
  bool quoted = false;
  for(size_t i = 0; i < line.size(); i++) {
    char c = line[i];
    if(quoted) {
      if(c == '"' && i + 1 < line.size() && line[i + 1] == '"') { cur += '"'; i++; }
      else if(c == '"') quoted = false;
      else cur += c;
    }
    else if(c == '"') quoted = true;
    else if(c == ',') { out.push_back(cur); cur.clear(); }
    else if(c != '\r') cur += c;
  }
  out.push_back(cur);
  return out;
}

// One CSV record: a quoted field may hold line breaks, so lines are joined while a quote is open
static bool CsvRecord(std::istream &in, std::string &rec)
{
  if(!std::getline(in, rec)) return false;
  std::string more;
  while(std::count(rec.begin(), rec.end(), '"') % 2 && std::getline(in, more)) rec += "\n" + more;
  return true;
}

PickLevels ReadPickLevels(const std::string &root, const std::string &ticker, const std::string &session)
{
  PickLevels lv;
  std::string dir = root + "/screeners/sip/reports/";
  std::vector<std::string> names;
  if(!session.empty()) names.push_back("sip_daytrade_top10_" + session + ".csv");
  names.push_back("sip_daytrade_top10.csv");
  for(const std::string &name : names) {
    std::ifstream in(dir + name);
    if(!in) continue;
    std::string line;
    if(!CsvRecord(in, line)) continue;
    std::vector<std::string> head = CsvFields(line);
    std::map<std::string, size_t> col;
    for(size_t i = 0; i < head.size(); i++) col[head[i]] = i;
    if(!col.count("Ticker")) continue;
    auto num = [&](const std::vector<std::string> &f, const char *k) {
      auto it = col.find(k);
      if(it == col.end() || it->second >= f.size() || f[it->second].empty()) return 0.0;
      return atof(f[it->second].c_str());
    };
    while(CsvRecord(in, line)) {
      std::vector<std::string> f = CsvFields(line);
      if(col["Ticker"] >= f.size() || f[col["Ticker"]] != ticker) continue;
      lv.found = true;
      lv.list = name;
      lv.entry = num(f, "Buy_Start"); lv.add = num(f, "Add_Price"); lv.stop = num(f, "Stop_Exit");
      lv.t1 = num(f, "Sell_Target_1"); lv.t2 = num(f, "Sell_Target_2"); lv.t3 = num(f, "Sell_Target_3");
      return lv;
    }
    return lv;          // the session's own list has no such pick: not the blended list's levels
  }
  return lv;
}

} // namespace osamon
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
