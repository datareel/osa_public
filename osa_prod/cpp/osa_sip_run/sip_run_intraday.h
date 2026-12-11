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

// ----------------------------------------------------------- //
// sip_run_intraday.h: intraday.py on a pick's 5 minute bars: the usual
// low / high / bounce clock windows (timing_profile), the pre-market /
// after-hours profile (extended_profile), where the price sits in the
// buy / chase cycle (live_state) and the live trend and sell-off call
// (trend_cycle, on indicators.calculate_indicators(intraday=True) and
// classify_trend).
// ----------------------------------------------------------- //
#ifndef OSA_SIP_RUN_INTRADAY_H
#define OSA_SIP_RUN_INTRADAY_H

#include "osa_core_lib.h"
#include "sip_run_bars.h"

namespace siprun {

static const int OPEN_MIN = 9 * 60 + 30, CLOSE_MIN = 16 * 60;
inline std::string ext_prefix(const std::string &phase) { return phase == "pre" ? "PM" : phase == "post" ? "AH" : ""; }
inline std::pair<int, int> session_span(const std::string &phase) {
  if(phase == "pre") return {4 * 60, OPEN_MIN};
  if(phase == "post") return {CLOSE_MIN, 20 * 60};
  return {OPEN_MIN, CLOSE_MIN};
}

struct Window { double start = NaN, end = NaN, median = NaN; std::string text; size_t n = 0; };
inline Window window_of(const std::vector<double> &v) {
  Window w;
  if(v.empty()) return w;
  w.start = np_percentile(v, 25); w.median = np_percentile(v, 50); w.end = np_percentile(v, 75);
  w.text = fmt_clock(w.start) + "–" + fmt_clock(w.end);
  w.n = v.size();
  return w;
}

inline std::vector<int> days_of(const Frame &f) {
  std::set<int> s;
  for(auto &b : f) s.insert(b.day);
  return std::vector<int>(s.begin(), s.end());
}

inline json timing_profile(const Frame &bars, int today, int lookback) {
  json empty = {{"Entry_Window", ""}, {"Peak_Window", ""}, {"Bounce_Window", ""},
                {"Entry_Window_Min", pair_json(NaN, NaN)}, {"Peak_Window_Min", pair_json(NaN, NaN)},
                {"Bounce_Window_Min", pair_json(NaN, NaN)}, {"Timing_Days", 0}};
  if(bars.empty()) return empty;
  Frame regular = where(bars, [](const IBar &b) { return b.minute >= OPEN_MIN && b.minute < CLOSE_MIN; });
  if(regular.empty()) return empty;
  std::vector<int> prior;
  for(int d : days_of(regular)) if(d < today) prior.push_back(d);
  if((int)prior.size() > lookback) prior.erase(prior.begin(), prior.end() - lookback);
  std::vector<double> lows, highs, bounces;
  for(int day : prior) {
    Frame s = where(regular, [&](const IBar &b) { return b.day == day; });
    if(s.size() < 12) continue;
    std::vector<double> lo, hi;
    for(auto &b : s) { lo.push_back(b.l); hi.push_back(b.h); }
    lows.push_back((double)s[argmin(lo)].minute);
    size_t peak_i = argmax(hi);
    highs.push_back((double)s[peak_i].minute);
    Frame aft = where(s, [](const IBar &b) { return b.minute >= 12 * 60; });
    if(!aft.empty() && peak_i + 3 < s.size()) {
      std::vector<double> ah;
      for(auto &b : aft) ah.push_back(b.h);
      bounces.push_back((double)aft[argmax(ah)].minute);
    }
  }
  Window entry = window_of(lows), peak = window_of(highs), bounce = window_of(bounces);
  bool has_bounce = bounce.n >= std::max<size_t>(2, prior.size() / 2);
  return {{"Entry_Window", entry.text}, {"Peak_Window", peak.text}, {"Bounce_Window", has_bounce ? bounce.text : ""},
          {"Entry_Window_Min", pair_json(entry.start, entry.end)}, {"Peak_Window_Min", pair_json(peak.start, peak.end)},
          {"Bounce_Window_Min", has_bounce ? pair_json(bounce.start, bounce.end) : pair_json(NaN, NaN)},
          {"Timing_Days", (int)prior.size()}};
}

inline json extended_profile(const Frame &bars, int today, const std::string &phase, int lookback, size_t min_bars = 6,
                             size_t min_days = 3) {
  std::string p = ext_prefix(phase);
  auto sp = session_span(phase);
  json out = {{p + "_Buy_Window", ""}, {p + "_Sell_Window", ""}, {p + "_Buy_Window_Min", pair_json(NaN, NaN)},
              {p + "_Sell_Window_Min", pair_json(NaN, NaN)}, {p + "_Dip_Pct", NaN}, {p + "_Swing_Pct", NaN},
              {p + "_Timing_Days", 0}};
  if(bars.empty()) return out;
  Frame ext = where(bars, [&](const IBar &b) { return b.minute >= sp.first && b.minute < sp.second; });
  if(ext.empty()) return out;
  std::vector<int> days;
  for(int d : days_of(ext)) if(d < today) days.push_back(d);
  if((int)days.size() > lookback) days.erase(days.begin(), days.end() - lookback);
  std::vector<double> lows, highs, dips, swings;
  for(int day : days) {
    Frame s = where(ext, [&](const IBar &b) { return b.day == day; });
    if(s.size() < min_bars) continue;
    std::vector<double> low;
    for(auto &b : s) low.push_back(b.l);
    size_t li = argmin(low);
    double first = s.front().o;
    lows.push_back((double)s[li].minute);
    if(first > 0) dips.push_back(std::max(0.0, 1 - low[li] / first));
    if(li + 1 < s.size() && low[li] > 0) {
      std::vector<double> hi;
      for(size_t k = li + 1; k < s.size(); k++) hi.push_back(s[k].h);
      size_t hk = argmax(hi);
      highs.push_back((double)s[li + 1 + hk].minute);
      swings.push_back(std::max(0.0, s[li + 1 + hk].h / low[li] - 1));
    }
  }
  if(lows.size() < min_days) return out;
  Window buy = window_of(lows), sell = window_of(highs);
  out[p + "_Buy_Window"] = buy.text;
  out[p + "_Buy_Window_Min"] = pair_json(buy.start, buy.end);
  out[p + "_Dip_Pct"] = dips.empty() ? NaN : np_median(dips);
  out[p + "_Timing_Days"] = (int)lows.size();
  if(highs.size() >= min_days) {
    out[p + "_Sell_Window"] = sell.text;
    out[p + "_Sell_Window_Min"] = pair_json(sell.start, sell.end);
    out[p + "_Swing_Pct"] = np_median(swings);
  }
  return out;
}

inline opt chase_line(const Row &plan, const std::string &mode, opt atr) {
  const json &b = get(plan, "Buy_Start"), &t = get(plan, "Sell_Target_1");
  if(b.is_null()) return std::nullopt;
  double buy1 = num_or_nan(b);
  if(mode == "target1" && !t.is_null()) return num_or_nan(t);
  if(mode == "atr" && atr && *atr) return buy1 + *atr;
  if(!t.is_null()) return buy1 + 0.5 * (num_or_nan(t) - buy1);
  return buy1;
}

inline Frame today_session(const Frame &bars, int today) {
  if(bars.empty()) return Frame();
  Frame d = where(bars, [&](const IBar &b) { return b.day == today; });
  if(d.empty()) {
    int last = 0;
    for(auto &b : bars) last = std::max(last, b.day);
    d = where(bars, [&](const IBar &b) { return b.day == last; });
  }
  return d;
}

// float(x or y): the first truthy value
inline double or_num(const Row &r, std::initializer_list<const char *> keys, double last) {
  for(const char *k : keys) { const json &v = get(r, k); if(truthy(v)) return num_or_nan(v); }
  return last;
}

inline json live_state(const Frame &s, const Row &plan, const std::string &mode, opt atr) {
  json out = {{"Entry_State", ""}, {"Chase_Line", NaN}, {"Entry_Note", ""}, {"Intraday_Last", NaN},
              {"Session_High", NaN}, {"Session_Low", NaN}};
  if(s.empty() || !truthy(plan, "Buy_Start")) return out;
  double cur = s.back().c, hi = max_high(s), lo = min_low(s);
  double buy1 = num_or_nan(get(plan, "Buy_Start"));
  double buy2 = or_num(plan, {"Add_Price"}, buy1);
  double stop = or_num(plan, {"Stop_Exit"}, 0);
  double t4 = or_num(plan, {"Sell_Target_4", "Sell_Target_1"}, buy1);
  opt line = chase_line(plan, mode, atr);
  bool has_line = line && *line != 0;
  auto tick = [](double x) { return x < 1 ? pyround(x, 4) : pyround(x, 2); };   // the order tick (r4or2)
  out["Chase_Line"] = has_line ? tick(*line) : NaN;
  out["Intraday_Last"] = tick(cur); out["Session_High"] = tick(hi); out["Session_Low"] = tick(lo);
  auto pt = [](double x) { return fmtf(x, std::fabs(x) < 1 ? 4 : 2); };   // intraday._pt
  std::string state, note, c = pt(cur);
  if(stop && cur < stop) {
    state = "Below stop"; note = "Price " + c + " is below the stop " + pt(stop) + ": stand aside, the setup is broken.";
  } else if(cur <= buy2) {
    state = "Add zone";
    note = "Price " + c + " is at the add price (≤ " + pt(buy2) + "): a deeper dip to add a chunk into and remediate "
           "your cost per share, keep the stop " + pt(stop) + ".";
  } else if(cur <= buy1) {
    state = "Buy window"; note = "Price " + c + " is in the buy zone (≤ " + pt(buy1) + "): this is the entry, not a chase.";
  } else if(has_line && cur <= *line) {
    state = "Entry still ok";
    note = "Price " + c + " is a little above the " + pt(buy1) + " entry but still under the chase line " + pt(*line) +
           ": ok to start, size down.";
  } else if(cur >= t4) {
    state = "Missed";
    note = "Price " + c + " is at the likely peak (" + pt(t4) + "): the move is done, do not buy - wait for the next setup.";
  } else {
    state = "Chasing";
    note = has_line ? "Price " + c + " is above the chase line " + pt(*line) + ": buying here is chasing. Wait for a "
                      "pullback toward " + pt(buy1) + " or the next session."
                    : "Price " + c + " is extended above the " + pt(buy1) + " entry: do not chase.";
  }
  out["Entry_State"] = state; out["Entry_Note"] = note;
  return out;
}

// calculate_indicators(intraday=True) + classify_trend on a session's bars
struct ITrend {
  osacore::Ind ind;
  osacore::Col vwap;
  std::vector<std::string> trend;
};

inline ITrend intraday_trend(const Frame &s) {
  osacore::Bars b;
  for(auto &x : s) b.push(ymd_iso(x.day), x.o, x.h, x.l, x.c, x.v);
  ITrend t;
  t.ind = osacore::indicators(b);
  size_t n = s.size();
  t.vwap.assign(n, NaN);                         // the session VWAP: cumulative per day, a NaN bar stays NaN
  double num = 0, den = 0;
  int day = -1;
  for(size_t i = 0; i < n; i++) {
    if(s[i].day != day) { day = s[i].day; num = 0; den = 0; }
    double vol = (s[i].v == 0 || s[i].v != s[i].v) ? NaN : s[i].v;
    double tp = (s[i].h + s[i].l + s[i].c) / 3 * vol;
    if(tp == tp) num += tp;
    if(vol == vol) den += vol;
    t.vwap[i] = (tp == tp && vol == vol) ? num / den : NaN;
  }
  auto vote = [](double a, double b) { double d = a - b; return d != d ? 0 : d > 0 ? 1 : d < 0 ? -1 : 0; };
  std::vector<std::string> raw(n);
  for(size_t i = 0; i < n; i++) {
    int score = t.ind.sar_trend[i] + vote(t.ind.macd[i], t.ind.macd_signal[i]) + vote(t.ind.sma50[i], t.ind.sma200[i]) +
                vote(t.ind.ema9[i], t.ind.ema20[i]) + vote(s[i].c, t.vwap[i]) + vote(t.ind.rsi[i], 50) +
                vote(t.ind.plus_di[i], t.ind.minus_di[i]);
    std::string tr = score >= 3 ? "Bullish" : score <= -3 ? "Bearish" : "Sideways";
    if(t.ind.adx[i] < 20) tr = "Sideways";
    raw[i] = t.ind.adx[i] != t.ind.adx[i] ? "Warmup" : tr;
  }
  for(size_t i = 0; i < n; i++) {
    size_t a = i + 1 >= 3 ? i - 2 : 0;
    bool same = (i - a + 1) == 3;
    for(size_t k = a; same && k <= i; k++) if(raw[k] != raw[i]) same = false;
    if(t.trend.empty() || raw[i] == "Warmup" || same) t.trend.push_back(raw[i]);
    else if(t.trend.back() == "Warmup") t.trend.push_back("Sideways");
    else t.trend.push_back(t.trend.back());
  }
  return t;
}

inline bool confirmed_downturn(const ITrend &t, const Frame &s, size_t from, size_t to) {   // bars [from, to)
  if(from >= to) return false;
  size_t i = to - 1;
  int sig = 0;
  sig += t.ind.sar_trend[i] == -1;
  sig += t.ind.ema9[i] < t.ind.ema20[i];
  sig += s[i].c < t.vwap[i];
  sig += t.ind.macd_hist[i] < 0;
  return sig >= 3;
}

inline json trend_cycle(const Frame &s) {
  json out = {{"Intraday_Trend", ""}, {"Peak_Broken", false}, {"Peak_Time", ""}, {"Break_Time", ""},
              {"Selloff_Type", "n/a"}, {"Cycle_Note", ""}};
  if(s.size() < 8) return out;
  ITrend t = intraday_trend(s);
  size_t n = s.size();
  double cur = s.back().c, hi = max_high(s);
  std::vector<double> highs;
  for(auto &b : s) highs.push_back(b.h);
  size_t peak_i = argmax(highs);
  out["Intraday_Trend"] = t.trend.back();
  std::string peak_time = fmt_clock(s[peak_i].minute);
  out["Peak_Time"] = peak_time;
  double drop = hi ? 1 - cur / hi : 0.0;
  bool broken = peak_i + 2 < n && drop >= 0.01 && confirmed_downturn(t, s, peak_i + 1, n);
  out["Peak_Broken"] = broken;
  if(broken) {
    for(size_t i = peak_i + 1; i < n; i++)
      if(confirmed_downturn(t, s, peak_i + 1, i + 1)) { out["Break_Time"] = fmt_clock(s[i].minute); break; }
    std::vector<double> vol;
    for(auto &b : s) vol.push_back(b.v);
    double sv = mean_skipna(vol);
    double sess_vol = (sv == 0) ? 1 : sv;
    double recent = mean_skipna(std::vector<double>(vol.end() - 3, vol.end()));
    double rsi = t.ind.rsi[n - 1];
    bool above_vwap = s[n - 1].c >= t.vwap[n - 1];
    double lmin = std::min(s[n - 3].l, s[n - 2].l);
    if(s[n - 3].l != s[n - 3].l) lmin = s[n - 2].l;
    else if(s[n - 2].l != s[n - 2].l) lmin = s[n - 3].l;
    bool higher_low = s[n - 1].l > lmin;
    bool fading = recent < 0.7 * sess_vol;
    if((fading && (rsi != rsi || rsi < 40)) && (above_vwap || higher_low)) {
      out["Selloff_Type"] = "Bounce likely";
      out["Cycle_Note"] = "Peaked " + peak_time + " then rolled over; sellers are drying up and it is trying to hold - a bounce "
                          "and retest of the highs is possible. Watch for a higher low and a VWAP reclaim.";
    } else if(recent > sess_vol && !above_vwap && !higher_low) {
      out["Selloff_Type"] = "Exhausted";
      out["Cycle_Note"] = "Peaked " + peak_time + " and selling hard on rising volume below VWAP: the buyers look gone for "
                          "now, limited upside today. Don't try to catch it.";
    } else {
      out["Selloff_Type"] = "Holding";
      out["Cycle_Note"] = "Peaked " + peak_time + " and pulling back; undecided - wait for either a VWAP reclaim (bounce) or "
                          "a break of the session low (more downside).";
    }
  } else {
    std::string tr = t.trend.back();
    out["Cycle_Note"] = tr == "Bullish" ? "Still trending up and has not peaked: trail the stop, let the targets work."
                      : tr == "Bearish" ? "Trending down from the open: wait, no long setup yet."
                                        : "Sideways / building: wait for the dip into the buy zone.";
  }
  return out;
}

inline json intraday_analyze(const Frame &bars, const Row &plan, int today, const std::string &chase_mode, opt atr,
                             int lookback) {
  json r = timing_profile(bars, today, lookback);
  std::string ph = str(plan, "Session_Phase");
  if(ph == "pre" || ph == "post") r.update(extended_profile(bars, today, ph, lookback));
  Frame s = today_session(bars, today);
  r.update(live_state(s, plan, chase_mode, atr));
  r.update(trend_cycle(s));
  if(r["Selloff_Type"] == "Bounce likely" && truthy(r["Bounce_Window"]))
    r["Cycle_Note"] = r["Cycle_Note"].get<std::string>() + " A second push usually comes around " +
                      r["Bounce_Window"].get<std::string>() + ".";
  return r;
}

}  // namespace siprun

#endif
