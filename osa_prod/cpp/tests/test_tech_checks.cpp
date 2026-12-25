// SPDX-License-Identifier: GPL-3.0-or-later
// The technical entry checks (cpp/src/cores/tech_checks.h, docs/tech_checks.md): the maths against hand-computed
// values, the timeframes' bars, the seven readings and the up rule, the choices, the named checks, the settings, the
// tech-bars file, and a day where the check holds a buy until it passes.
#include <cmath>
#include <filesystem>

#include "market_tech.h"
#include "models.h"
#include "scenario.h"
#include "switches.h"
#include "tech_checks.h"
#include "test_main.h"

using namespace osa;
using namespace osa::tech;

namespace {

bool near(double a, double b, double eps = 1e-9) { return std::fabs(a - b) <= eps; }

// closing prices as bars one `step` apart from `t0` (o = h = l = c, volume v)
Series closes_series(const std::vector<double> &c, Ts t0, int step, double v = 1000) {
  Series s;
  for(size_t i = 0; i < c.size(); i++) s.push_back(TBar{t0 + static_cast<Ts>(i) * step, c[i], c[i], c[i], c[i], v});
  return s;
}
const cal::Date kDay{2026, 12, 11};   // a Friday; the day before: Thursday 12/10
Ts et(const cal::Date &d, int hh, int mm) { return cal::from_et(d, hh * 60 + mm); }
const cal::Date kPrev{2026, 12, 10};

}  // namespace

// vwap_n: sum(typical price x volume) / sum(volume) of the last n bars. Bars (h, l, c, v): (10, 8, 9, 100) tp 9,
// (12, 10, 11, 200) tp 11, (13, 11, 12, 100) tp 12. n 3: (900 + 2200 + 1200) / 400 = 10.75; n 2: 3400 / 300 = 11.3333
TEST(rolling_vwap_by_hand) {
  Series s = {TBar{0, 9, 10, 8, 9, 100}, TBar{60, 11, 12, 10, 11, 200}, TBar{120, 12, 13, 11, 12, 100}};
  CHECK(near(vwap_n(s, 3), 10.75));
  CHECK(near(vwap_n(s, 2), 3400.0 / 300));
  CHECK(near(vwap_n(s, 1), 12));
  CHECK(std::isnan(vwap_n(s, 4)));   // too few bars
  Series z = {TBar{0, 1, 1, 1, 1, 0}};
  CHECK(std::isnan(vwap_n(z, 1)));   // no volume
}

// Stochastic RSI with RSI 3, stoch 3, K 2, D 2 on the closes 10 11 10.5 11.5 12 11 11.5 12.5 13 12.5 12.
// RSI (Wilder, alpha 1/3, the first value the first change): at the 3rd close gains 1, 0 -> 2/3; losses 0, 0.5 -> 1/6;
// RS 4, RSI 80. The rest likewise: 80, 87.5, 90.2439, 54.4118, 64.8725, 79.1946, 84.0668, 62.2132, 44.7599.
// stoch = (RSI - min of 3) / (max - min) x 100: -, -, 100, 0, 29.1938, 100, 100, 0, 0
// %K = mean of 2 stoch: 50, 14.5969, 64.5969, 100, 50, 0;  %D = mean of 2 %K: 32.2984, 39.5969, 82.2984, 75, 25
TEST(stoch_rsi_by_hand) {
  Params p;
  p.srsi_rsi = 3;
  p.srsi_stoch = 3;
  p.srsi_k = 2;
  p.srsi_d = 2;
  std::vector<double> c = {10, 11, 10.5, 11.5, 12, 11, 11.5, 12.5, 13, 12.5, 12};
  StochRsi a = stoch_rsi(closes_series(c, 0, 60), p);
  CHECK(near(a.k, 0.0, 1e-9));
  CHECK(near(a.d, 25.0, 1e-9));
  StochRsi b = stoch_rsi(closes_series(std::vector<double>(c.begin(), c.begin() + 9), 0, 60), p);
  CHECK(near(b.k, 100.0, 1e-9));
  CHECK(near(b.d, 82.2984457545364, 1e-9));
  StochRsi e = stoch_rsi(closes_series(std::vector<double>(c.begin(), c.begin() + 7), 0, 60), p);
  CHECK(near(e.k, 14.596891509072805, 1e-9));
  CHECK(near(e.d, 32.2984457545364, 1e-9));
  StochRsi f = stoch_rsi(closes_series(std::vector<double>(c.begin(), c.begin() + 6), 0, 60), p);
  CHECK(near(f.k, 50.0, 1e-9));
  CHECK(std::isnan(f.d));   // too few bars for %D
  // the named check reads %K >= %D
  Inputs in;
  History h;
  h.m5 = closes_series(c, et(kPrev, 10, 0), 300);
  in.history = &h;
  std::vector<Bar> none;
  in.day_1m = &none;
  in.now = et(kDay, 9, 0);
  in.p = p;
  std::string why;
  CHECK(check("stochrsi_k_over_d:5m", in, why) == Tri::No);
  h.m5.resize(9);
  Inputs in2 = in;
  in2.cache.clear();
  CHECK(check("stochrsi_k_over_d:5m", in2, why) == Tri::Yes);
}

// RSI as hold_ind.cpp (the same numbers the hold plans use): the hand values above at length 3; only gains: 100
TEST(rsi_and_ema_match_the_hold_indicators) {
  CHECK(near(rsi(closes_series({10, 11, 10.5, 11.5}, 0, 60), 3), 87.5));
  CHECK(std::isnan(rsi(closes_series({10, 11, 10.5}, 0, 60), 3)));   // too few bars: length + 1 closes needed
  CHECK(near(rsi(closes_series({10, 11, 10.5, 11.5, 12}, 0, 60), 3), 90.2439024390244, 1e-9));
  CHECK(near(rsi(closes_series({10, 11, 12, 13}, 0, 60), 3), 100));
  // EMA span 3 (alpha 0.5, adjust False): 10, 10.5, 11.25
  CHECK(near(ema(closes_series({10, 11, 12}, 0, 60), 3), 11.25));
  CHECK(near(sma(closes_series({10, 11, 12}, 0, 60), 2), 11.5));
  CHECK(std::isnan(sma(closes_series({10}, 0, 60), 2)));
}

// the timeframes' bars: history before the day, then the day's 1 minute bars cut by the clock; the forming bar counts
TEST(series_cut_by_the_clock) {
  History h;
  h.m5 = closes_series({1, 2}, et(kPrev, 19, 50), 300);   // 19:50, 19:55 of the day before
  h.h1 = {TBar{et(kPrev, 8, 0), 1, 3, 1, 2, 10}, TBar{et(kPrev, 9, 0), 2, 5, 2, 4, 20}, TBar{et(kPrev, 12, 0), 4, 4, 3, 3, 5}};
  h.d1 = {TBar{et(kPrev, 9, 30), 1, 2, 1, 2, 100}};
  std::vector<Bar> day;
  for(int m = 9 * 60 + 28; m <= 9 * 60 + 36; m++)   // 09:28 .. 09:36, close = minute - 560
    day.push_back(Bar{cal::from_et(kDay, m), px(1), px(m - 550), px(0.5), px(m - 560), 100});
  const Ts now = et(kDay, 9, 37);
  Series s5 = series(h, day, now, M5);
  CHECK_EQ(s5.size(), size_t(5));   // 19:50, 19:55, 09:25 (09:28, 09:29), 09:30-09:34, 09:35 forming (09:35, 09:36)
  CHECK_EQ(s5[2].t, et(kDay, 9, 25));
  CHECK(near(s5[2].c, 9));          // 09:29's close
  CHECK(near(s5[3].v, 500));
  CHECK(near(s5[4].c, 16));         // the forming bar: the last 1 minute close
  CHECK(near(s5[4].h, 26));
  Series s4 = series(h, day, now, H4);
  CHECK_EQ(s4.size(), size_t(3));   // 08-12 and 12-16 of the day before, 08-12 today (forming)
  CHECK(near(s4[0].h, 5));
  CHECK(near(s4[0].c, 4));
  CHECK(near(s4[0].v, 30));
  CHECK(near(s4[2].c, 16));
  Series sd = series(h, day, now, D1);
  CHECK_EQ(sd.size(), size_t(2));   // the daily before, today's from 09:30
  CHECK(near(sd[1].o, 1));
  CHECK(near(sd[1].v, 700));        // 09:30 .. 09:36
  Series sd0 = series(h, day, et(kDay, 9, 29), D1);
  CHECK_EQ(sd0.size(), size_t(1));  // before 09:30: the finished dailies only
  Series s1 = series(h, day, et(kDay, 9, 30), M1);
  CHECK_EQ(s1.size(), size_t(3));   // 09:28, 09:29, 09:30 (the bar of the minute now is in: t < now + 60)
}

// the seven readings and their minimum bars; a timeframe is up with 4 or more known and more than half of them up
TEST(readings_minimum_bars_and_the_up_rule) {
  std::vector<double> c;
  for(int i = 0; i < 17; i++) c.push_back(10 + 0.1 * i);
  Readings r = readings(closes_series(c, 0, 60), NAN);
  CHECK(r.r[Ema9] == Tri::Unknown);    // 17 bars: EMA 9 needs 18
  CHECK(r.r[Rsi50] == Tri::Yes);       // 15
  CHECK(r.r[SarUp] == Tri::Yes);       // 10
  CHECK(r.r[MacdUp] == Tri::Unknown);  // 34
  CHECK_EQ(r.known(), 2);
  CHECK(!r.tf_up());                   // fewer than 4 known
  c.push_back(11.7);
  r = readings(closes_series(c, 0, 60), 11.8);
  CHECK(r.r[Ema9] == Tri::Yes);
  CHECK_EQ(r.known(), 3);
  for(int i = 0; i < 40; i++) c.push_back(11.8 + 0.1 * i);   // the same slope (a slower rise turns the MACD down)
  r = readings(closes_series(c, 0, 60), NAN);   // 58 bars rising: all but SMA 200 known and up
  CHECK_EQ(r.known(), 6);
  CHECK_EQ(r.up(), 6);
  CHECK(r.tf_up());
  Readings x;
  x.r[Sma50] = Tri::Yes;
  x.r[Ema9] = Tri::Yes;
  x.r[Ema20] = Tri::No;
  x.r[Rsi50] = Tri::No;
  CHECK(!x.tf_up());   // 2 of 4: not more than half
  x.r[SarUp] = Tri::Yes;
  CHECK(x.tf_up());    // 3 of 5
}

// macd_breakout: the MACD line crossed over its signal within the last tech_breakout_bars bars (the forming one
// counts) and is still over it; macd_breakout_ema also needs EMA 9 > EMA 20
TEST(macd_breakout_within_the_last_bars) {
  std::vector<double> c;
  for(int i = 0; i < 40; i++) c.push_back(20 - 0.1 * i);   // falling: the line under its signal
  for(int i = 0; i < 6; i++) c.push_back(16.2 + 0.4 * i);  // a sharp turn up
  Params p;
  // find the cross bar
  Series full = closes_series(c, et(kPrev, 10, 0), 300);
  Macd m = macd(full, p);
  int cross = -1;
  for(size_t i = 35; i < c.size(); i++)
    if(m.line[i] > m.signal[i] && !(m.line[i - 1] > m.signal[i - 1])) { cross = static_cast<int>(i); break; }
  CHECK(cross > 0);
  std::vector<Bar> none;
  auto run = [&](size_t n, const std::string &name, std::string &why) {
    History h;
    h.m5 = Series(full.begin(), full.begin() + static_cast<long>(n));
    Inputs in;
    in.history = &h;
    in.day_1m = &none;
    in.now = et(kDay, 9, 0);
    in.p = p;
    return check(name, in, why);
  };
  std::string why;
  CHECK(run(static_cast<size_t>(cross), "macd_breakout:5m", why) == Tri::No);        // the bar before the cross
  CHECK(run(static_cast<size_t>(cross) + 1, "macd_breakout:5m", why) == Tri::Yes);   // the cross is the last bar
  CHECK(why == "crossed 0 bars ago");
  if(static_cast<size_t>(cross) + 3 <= c.size() && m.line[static_cast<size_t>(cross) + 2] > m.signal[static_cast<size_t>(cross) + 2]) {
    CHECK(run(static_cast<size_t>(cross) + 3, "macd_breakout:5m", why) == Tri::Yes);   // 2 bars ago: within 3
  }
  if(static_cast<size_t>(cross) + 4 <= c.size() && m.line[static_cast<size_t>(cross) + 3] > m.signal[static_cast<size_t>(cross) + 3]) {
    CHECK(run(static_cast<size_t>(cross) + 4, "macd_breakout:5m", why) == Tri::No);    // 3 bars ago: too old
  }
  // EMA 9 under EMA 20 right after the turn: macd_breakout_ema waits
  CHECK(run(static_cast<size_t>(cross) + 1, "macd_breakout_ema:5m", why) == Tri::No);
  CHECK(run(30, "macd_breakout:5m", why) == Tri::Unknown);   // too few bars
}

// chart_1m_setup on 1 minute bars that rise with a wave, close 10 + 0.02 i + 0.05 sin(0.7 i), high / low 0.01 over /
// under, 1000 shares each (worked out by hand in an independent script). At 48 bars every part is known and holds:
// MACD - signal +0.0073, EMA 9 > EMA 20, the SAR under the price, the close 0.179 over the 14 bar VWAP, %K 75.42 >=
// %D 55.27. At 52 bars the wave turned: MACD - signal -0.0005 and %K 23.31 < %D 53.10: it fails on its first part
TEST(chart_1m_setup_passes_and_fails) {
  auto hist = [](int n) {
    History h;
    for(int i = 0; i < n; i++) {
      const double c = 10 + 0.02 * i + 0.05 * std::sin(i * 0.7);
      h.m1.push_back(TBar{et(kPrev, 15, 0) + 60 * i, c, c + 0.01, c - 0.01, c, 1000});
    }
    return h;
  };
  std::vector<Bar> none;
  auto inputs = [&](const History &h) {
    Inputs in;
    in.history = &h;
    in.day_1m = &none;
    in.now = et(kDay, 4, 0);
    return in;
  };
  History h48 = hist(48);
  Inputs in = inputs(h48);
  StochRsi r = stoch_rsi(in.at(M1), in.p);
  CHECK(near(r.k, 75.42, 0.01));
  CHECK(near(r.d, 55.27, 0.01));
  std::string why;
  // each part on its own: known and up
  CHECK(check("macd:1m", in, why) == Tri::Yes);
  CHECK(check("ma_cross:ema:1m:9:20", in, why) == Tri::Yes);
  CHECK(check("sar:1m", in, why) == Tri::Yes);
  CHECK(check("vwap_n_above:1m:14", in, why) == Tri::Yes);
  CHECK(check("stochrsi_k_over_d:1m", in, why) == Tri::Yes);
  CHECK(check("chart_1m_setup", in, why) == Tri::Yes);
  CHECK_EQ(why, std::string("every part"));
  // and as the core's whole check, with the history
  TradeSettings s;
  s.tech_checks = {"chart_1m_setup"};
  CHECK_EQ(tech_entry_reason(s, "", &h48, none, Px(0), et(kDay, 4, 0)), std::string());
  History h52 = hist(52);
  Inputs in52 = inputs(h52);
  StochRsi r52 = stoch_rsi(in52.at(M1), in52.p);
  CHECK(near(r52.k, 23.31, 0.01));
  CHECK(near(r52.d, 53.10, 0.01));
  CHECK(check("stochrsi_k_over_d:1m", in52, why) == Tri::No);
  CHECK(check("chart_1m_setup", in52, why) == Tri::No);
  CHECK(why.rfind("MACD over its signal: no", 0) == 0);
  CHECK(tech_entry_reason(s, "", &h52, none, Px(0), et(kDay, 4, 0)).rfind("tech_checks chart_1m_setup: no", 0) == 0);
  // a price under the 14 bar VWAP fails that part
  in.last = 10.5;
  in.cache.clear();
  CHECK(check("vwap_n_above:1m:14", in, why) == Tri::No);
  // too few bars for the Stochastic RSI: RSI from close 14, stoch from 27, %K from 29, %D from 31: 30 closes not known
  History h30 = hist(30);
  Inputs in30 = inputs(h30);
  CHECK(check("stochrsi_k_over_d:1m", in30, why) == Tri::Unknown);
  History h31 = hist(31);
  Inputs in31 = inputs(h31);
  CHECK(check("stochrsi_k_over_d:1m", in31, why) != Tri::Unknown);
}

// any:<a>|<b>: either chart's breakout passes (the simulation's "5m or 15m"). The turn-up series of the breakout test:
// 46 bars, the cross 4 bars back and EMA 9 over EMA 20 at the last bar (tech_breakout_bars 5): macd_breakout_ema is
// on; 41 bars: the line still under its signal
TEST(any_of_the_breakouts) {
  std::vector<double> c;
  for(int i = 0; i < 40; i++) c.push_back(20 - 0.1 * i);
  for(int i = 0; i < 6; i++) c.push_back(16.2 + 0.4 * i);
  Params p;
  p.breakout_bars = 5;
  std::vector<Bar> none;
  const std::string any = "any:macd_breakout_ema:5m|macd_breakout_ema:15m";
  CHECK(valid_check_name(any));
  auto run = [&](size_t n5, size_t n15, std::string &why) {
    History h;
    h.m5 = closes_series(std::vector<double>(c.begin(), c.begin() + static_cast<long>(n5)), et(kPrev, 10, 0), 300);
    h.m15 = closes_series(std::vector<double>(c.begin(), c.begin() + static_cast<long>(n15)), et(kPrev, 8, 0), 900);
    Inputs in;
    in.history = &h;
    in.day_1m = &none;
    in.now = et(kDay, 3, 0);
    in.p = p;
    return check(any, in, why);
  };
  std::string why;
  CHECK(run(46, 41, why) == Tri::Yes);   // 5m only
  CHECK(why.rfind("macd_breakout_ema:5m", 0) == 0);
  CHECK(run(41, 46, why) == Tri::Yes);   // 15m only
  CHECK(why.rfind("macd_breakout_ema:15m", 0) == 0);
  CHECK(run(41, 41, why) == Tri::No);    // neither: the row waits
  CHECK(run(41, 30, why) == Tri::Unknown);   // 15m too short, 5m no: not known (waits with the history)
  // in the core's whole check: either passes, neither waits
  TradeSettings s;
  s.tech_checks = {any};
  s.tech_breakout_bars = 5;
  History h1, h2;
  h1.m5 = closes_series(c, et(kPrev, 10, 0), 300);
  h1.m15 = closes_series(std::vector<double>(c.begin(), c.begin() + 41), et(kPrev, 8, 0), 900);
  h2.m5 = h1.m15;
  h2.m15 = h1.m15;
  CHECK_EQ(tech_entry_reason(s, "", &h1, none, px(18.2), et(kDay, 3, 0)), std::string());
  CHECK(tech_entry_reason(s, "", &h2, none, px(16.2), et(kDay, 3, 0)).rfind("tech_checks any:", 0) == 0);
}

TEST(check_names) {
  for(const char *n : {"chart_1m_setup", "sma50:1d", "sar:4h", "up:15m", "ma_above:ema:5m:9", "ma_cross:sma:1d:50:200",
                       "rsi_range:1m", "macd_breakout:5m", "macd_breakout_ema:15m", "stochrsi_k_over_d:1m", "vwap_n_above:1m:14"})
    CHECK(valid_check_name(n));
  CHECK(valid_check_name("any:up:5m|up:15m|chart_1m_setup"));
  for(const char *n : {"any:up:5m", "any:up:5m|bad:1m", "any:up:5m|any:up:1d|up:4h", "any:", "any:|up:5m"})
    CHECK(!valid_check_name(n));
  for(const char *n : {"", "chart_5m_setup", "sma50:2m", "ma_above:wma:5m:9", "ma_above:ema:5m:0", "ma_above:ema:5m:301",
                       "vwap_n_above:1m", "macd_breakout", "up:1d:x", "ma_cross:sma:1d:50"})
    CHECK(!valid_check_name(n));
  std::vector<Bar> none;
  Inputs in;
  in.day_1m = &none;
  std::string why;
  CHECK(check("nonsense:5m", in, why) == Tri::Unknown);
}

TEST(settings_load_and_refuse) {
  CoreConfig c;
  std::vector<std::string> e;
  J j = {{"name", "t"},
         {"model", "sip_rules"},
         {"settings",
          {{"tech_entry_choice", 3}, {"tech_entry_news", true}, {"tech_checks", {"macd_breakout:5m", "chart_1m_setup"}},
           {"tech_vwap_bars", 20}, {"entry_price_mode", "last"}, {"entry_last_pad_pct", 0.2}}}};
  CHECK(load_core_config(j, c, e));
  for(auto &x : e) std::cout << x << "\n";
  CHECK_EQ(c.trade.tech_entry_choice, 3);
  CHECK(c.trade.tech_entry_news);
  CHECK_EQ(c.trade.tech_checks.size(), size_t(2));
  CHECK_EQ(c.trade.tech_vwap_bars, 20);
  CHECK_EQ(c.trade.entry_price_mode, std::string("last"));
  CHECK_EQ(c.trade.tech_entry_news_max_age_hours, 4.0);
  CHECK(tech_entry_on(c.trade));
  TradeSettings off;
  CHECK(!tech_entry_on(off));   // all off by default
  CHECK_EQ(off.entry_price_mode, std::string("plan"));
  for(J bad : {J{{"tech_entry_choice", 6}}, J{{"tech_checks", {"bad:5m"}}}, J{{"tech_checks", "macd_breakout:5m"}},
               J{{"entry_price_mode", "market"}}, J{{"tech_entry_news_max_age_hours", 100}}}) {
    CoreConfig x;
    std::vector<std::string> ee;
    CHECK(!load_core_config(J{{"name", "t"}, {"model", "sip_rules"}, {"settings", bad}}, x, ee));
  }
}

// the choices: 2 the daily and 4 hour charts up; the news gate; no history file passes what it cannot know (rule 11)
TEST(choices_and_news) {
  History up, down;
  std::vector<double> a, b;
  for(int i = 0; i < 80; i++) {
    a.push_back(10 + 0.1 * i);
    b.push_back(20 - 0.1 * i);
  }
  for(int i = 0; i < 80; i++) {
    cal::Date d = cal::civil_from_days(cal::days_from_civil(kPrev) - 80 + i);
    up.d1.push_back(TBar{cal::from_et(d, 570), a[static_cast<size_t>(i)], a[static_cast<size_t>(i)], a[static_cast<size_t>(i)], a[static_cast<size_t>(i)], 1e6});
    down.d1.push_back(TBar{cal::from_et(d, 570), b[static_cast<size_t>(i)], b[static_cast<size_t>(i)], b[static_cast<size_t>(i)], b[static_cast<size_t>(i)], 1e6});
    for(int k = 0; k < 4; k++) {   // 4 hourly bars per day in 08-12
      up.h1.push_back(TBar{cal::from_et(d, 480 + 60 * k), a[static_cast<size_t>(i)], a[static_cast<size_t>(i)], a[static_cast<size_t>(i)], a[static_cast<size_t>(i)], 1e5});
      down.h1.push_back(TBar{cal::from_et(d, 480 + 60 * k), b[static_cast<size_t>(i)], b[static_cast<size_t>(i)], b[static_cast<size_t>(i)], b[static_cast<size_t>(i)], 1e5});
    }
  }
  TradeSettings s;
  s.tech_entry_choice = 2;
  std::vector<Bar> none;
  const Ts now = et(kDay, 9, 0);
  CHECK_EQ(tech_entry_reason(s, "", &up, none, px(17.95), now), std::string());
  std::string w = tech_entry_reason(s, "", &down, none, px(12.05), now);
  CHECK(w.rfind("tech_entry_choice 2:", 0) == 0);
  CHECK(w.find("1d 0/") != std::string::npos);
  CHECK_EQ(tech_entry_reason(s, "", nullptr, none, px(12.05), now), std::string());   // no file: not refused for that
  s.tech_entry_news = true;
  CHECK(tech_entry_reason(s, "flat", &up, none, px(17.95), now).rfind("tech_entry_news", 0) == 0);
  CHECK_EQ(tech_entry_reason(s, "explode", &up, none, px(17.95), now), std::string());
  CHECK_EQ(tech_entry_reason(s, "up_lot", &up, none, px(17.95), now), std::string());
  // the story's age: at most tech_entry_news_max_age_hours (4) old at the check; no time: the rating alone
  const std::string pub = cal::et_iso(now - 3 * 3600);   // 3 hours before
  CHECK_EQ(tech_entry_reason(s, "explode", &up, none, px(17.95), now, pub), std::string());
  std::string old = tech_entry_reason(s, "explode", &up, none, px(17.95), now, cal::et_iso(now - 5 * 3600));
  CHECK(old.find("5 hours old") != std::string::npos);
  CHECK_EQ(tech_entry_reason(s, "explode", &up, none, px(17.95), now, ""), std::string());
  s.tech_entry_news_max_age_hours = 6;
  CHECK_EQ(tech_entry_reason(s, "explode", &up, none, px(17.95), now, cal::et_iso(now - 5 * 3600)), std::string());
  s.tech_entry_news_max_age_hours = 0;   // no limit
  CHECK_EQ(tech_entry_reason(s, "explode", &up, none, px(17.95), now, cal::et_iso(now - 30 * 3600)), std::string());
  s.tech_entry_news_max_age_hours = 4;
  s.tech_entry_choice = 0;
  s.tech_entry_news = false;
  CHECK_EQ(tech_entry_reason(s, "", &down, none, px(1), now), std::string());   // off
  s.tech_checks = {"up:1d"};
  CHECK(tech_entry_reason(s, "", &down, none, px(12.05), now).rfind("tech_checks up:1d: no", 0) == 0);
}

// choice 5, the momentum entry: over the session VWAP, over the EMA 9 of the finished 5 minute bars, over the day's
// earlier high, the last finished 5 minute bar's volume at least 2 x the mean of the 12 before it
TEST(choice_5_momentum) {
  History h;
  h.m5 = closes_series(std::vector<double>(30, 10.0), et(kPrev, 17, 0), 300);
  std::vector<Bar> day;
  for(int m = 240; m < 240 + 70; m++)   // 04:00 .. 05:09 flat at 10.00, 100 shares a minute
    day.push_back(Bar{cal::from_et(kDay, m), px(10), px(10), px(10), px(10), 100});
  for(int m = 310; m < 315; m++)        // 05:10 .. 05:14 up to 10.40, 1000 shares a minute
    day.push_back(Bar{cal::from_et(kDay, m), px(10 + 0.08 * (m - 309)), px(10 + 0.08 * (m - 309)), px(10), px(10 + 0.08 * (m - 309)), 1000});
  TradeSettings s;
  s.tech_entry_choice = 5;
  const Ts now = et(kDay, 5, 15);
  CHECK_EQ(tech_entry_reason(s, "", &h, day, px(10.45), now), std::string());
  CHECK(tech_entry_reason(s, "", &h, day, px(10.0), now).find("VWAP") != std::string::npos);
  s.tech_vol_mult = 20;   // 5,000 shares vs 20 x 500
  CHECK(tech_entry_reason(s, "", &h, day, px(10.45), now).find("volume") != std::string::npos);
}

// entry_price_mode last: the buy at the last price + entry_last_pad_pct %; plan: the plan's dip price
TEST(entry_price_mode) {
  TradeSettings s;
  EntryPlan p;
  p.buy = px(5.00);
  p.stop = px(4.80);
  std::string why;
  CHECK(!apply_entry_price(s, px(5.20), p, why));
  CHECK_EQ(p.buy, px(5.00));
  s.entry_price_mode = "last";
  CHECK(apply_entry_price(s, px(5.20), p, why));
  CHECK_EQ(p.buy, px(5.2052));   // 5.20 x 1.001
  p.buy = px(5.00);
  CHECK(!apply_entry_price(s, px(4.70), p, why));   // not over the stop: the plan's buy
  CHECK_EQ(p.buy, px(5.00));
}

// the tech-bars file: each frame before the day, capped; a daily bar dated 09:30 ET of its day; read back by the core
TEST(tech_bars_file) {
  std::vector<market::RawBar> m1, d1;
  for(int i = 0; i < 300; i++) {
    market::RawBar b;
    b.t = et(kPrev, 10, 0) + 60 * i;
    b.day = cal::days_from_civil(kPrev);
    b.o = b.h = b.l = b.c = 1 + i;
    b.v = 10;
    m1.push_back(b);
  }
  market::RawBar today;
  today.t = et(kDay, 4, 0);
  today.day = cal::days_from_civil(kDay);
  m1.push_back(today);   // the day's own: left out
  market::RawBar d;
  d.t = cal::from_et(kPrev, 0);
  d.day = cal::days_from_civil(kPrev);
  d.c = 7;
  d1.push_back(d);
  J doc = market::tech_bars_doc("AAA", kDay, 1, m1, {}, {}, {}, d1);
  CHECK_EQ(doc["schema"], J("tech_bars/1"));
  CHECK_EQ(doc["bars"]["1m"].size(), size_t(260));
  CHECK_EQ(doc["bars"]["1m"][259][4], J(300.0));
  CHECK_EQ(doc["bars"]["1d"][0][0], J(et(kPrev, 9, 30)));
  History h = history_from_json(doc["bars"]);
  CHECK_EQ(h.m1.size(), size_t(260));
  CHECK_EQ(h.d1.size(), size_t(1));
  CHECK(near(h.d1[0].c, 7));
  CHECK_EQ(history_to_json(history_from_json(history_to_json(h))), history_to_json(h));
  CHECK_EQ(tech_bars_path("/prod_root", "2026-12-11", "AAA"), std::string("/prod_root/market/tech_bars/2026-12-11/AAA.json"));
}

// a day: AAA's row at 09:36, buy 5.00 stop 4.80. Off: bought at once. tech_checks ["ma_above:sma:1m:5"] with the
// stock's history given: flat bars (price = its SMA 5): the row waits; 09:40 closes over its SMA 5: the buy goes in
// and fills at 09:41
TEST(the_check_holds_the_buy_until_it_passes) {
  auto run = [](bool on, const std::string &name) {
    scen::Source src;
    src.row(9, 36, 0, "AAA", 5.00, 4.80, 5.50, 5.80);
    for(int m = 9 * 60 + 30; m <= 9 * 60 + 39; m++) src.flat("AAA", m, m, 4.98);
    src.bar("AAA", 9, 40, 4.98, 5.06, 4.98, 5.05);
    src.bar("AAA", 9, 41, 5.03, 5.04, 4.99, 5.00);
    src.flat("AAA", 9 * 60 + 42, 9 * 60 + 50, 5.01);
    CoreConfig c = scen::core("public");
    c.trade.tech_checks.clear();
    if(on) c.trade.tech_checks = {"ma_above:sma:1m:5"};
    SipRulesStrategy st(nullptr, daily_stats_from_json(src.daily_info(scen::day())));
    History h;
    h.d1 = closes_series({4, 4.5, 5}, cal::from_et(cal::Date{2026, 12, 8}, 570), 86400);
    st.add_tech("AAA", history_to_json(h));
    std::string out = osa_test::scratch(name);
    run_day(c, src, scen::day(), out, "", &st);
    std::vector<std::string> buys;
    for(const std::string &f : scen::fills(out))
      if(f.rfind("BUY", 0) == 0) buys.push_back(f);
    int waits = 0;
    for(const J &x : read_jsonl(out + "/decisions.jsonl"))
      if(x.value("why", "").rfind("tech_checks ma_above:sma:1m:5: no", 0) == 0) waits++;
    return std::make_pair(buys.size(), waits);
  };
  auto off = run(false, "tech_day_off"), on = run(true, "tech_day_on");
  CHECK_EQ(off.first, size_t(1));
  CHECK_EQ(off.second, 0);
  CHECK_EQ(on.first, size_t(1));
  CHECK(on.second >= 1);
}

// ---------------- momentum_fade_block (a manual switch, docs/manual_switches.md) ----------------
namespace {
// The fade day: 30 flat 5 minute bars at 10.00 the day before, then the day's 1 minute bars, one price a 5 minute
// bucket: 09:30-09:54 10.00, 09:55 10.50, 10:00 11.00, 10:05 11.50, 10:10 12.00, 10:15 12.50 (the top), 10:20 12.20,
// 10:25 11.90, 10:30 11.60, 10:35-10:59 11.30. The hour to 10:40 moved 25% (10.00 -> 12.50). The 5 minute MACD
// (12, 26, 9) histogram, worked out by hand from the closes (EMA span n: alpha 2 / (n + 1), the first value the first
// close) at the buckets 10:15 .. 10:35: 0.2017, 0.2601, 0.2622, 0.2285, 0.1735, 0.1076; 10:40 0.0573, 10:45 0.0192,
// 10:50 -0.0092. So from 10:40 (the 10:35 bar finished) it is down 3 bars in a row; at 10:38 only 2 (10:20 over 10:15)
const int kFadeMin[] = {570, 595, 600, 605, 610, 615, 620, 625, 630, 635, 660};
const double kFadePx[] = {10.00, 10.50, 11.00, 11.50, 12.00, 12.50, 12.20, 11.90, 11.60, 11.30};
History fade_history() {
  History h;
  h.m5 = closes_series(std::vector<double>(30, 10.0), et(kPrev, 17, 0), 300);
  return h;
}
std::vector<Bar> fade_day() {
  std::vector<Bar> day;
  for(size_t k = 0; k + 1 < sizeof kFadeMin / sizeof kFadeMin[0]; k++)
    for(int m = kFadeMin[k]; m < kFadeMin[k + 1]; m++)
      day.push_back(Bar{cal::from_et(kDay, m), px(kFadePx[k]), px(kFadePx[k]), px(kFadePx[k]), px(kFadePx[k]), 1000});
  return day;
}
}  // namespace

// the old OSA plan_rules.h momentum_fade: off: never; on: after a 15% move in the hour, the histogram down 3 finished
// bars in a row (or the MACD under its signal after being over it in the hour) holds the entry
TEST(momentum_fade_block_off_and_on) {
  const History h = fade_history();
  const std::vector<Bar> day = fade_day();
  TradeSettings s;
  CHECK(!s.momentum_fade_block);   // off by default
  CHECK(!tech_bars_wanted(s));
  CHECK_EQ(momentum_fade_reason(s, &h, day, et(kDay, 10, 41)), std::string());   // off: no check
  s.momentum_fade_block = true;
  CHECK(tech_bars_wanted(s));   // its history is read like the technical checks'
  CHECK_EQ(momentum_fade_reason(s, &h, day, et(kDay, 10, 41)),
           std::string("momentum_fade_block: up 25% in the hour, the 5m MACD histogram down 3 bars"));
  CHECK_EQ(momentum_fade_reason(s, &h, day, et(kDay, 10, 38)), std::string());   // 2 bars down, the MACD over its signal
  s.momentum_fade_move_pct = 30;   // a 25% move is not enough
  CHECK_EQ(momentum_fade_reason(s, &h, day, et(kDay, 10, 41)), std::string());
  s.momentum_fade_move_pct = 15;
  s.momentum_fade_decline_bars = 4;   // 4 in a row: not at 10:41 (10:20 was over 10:15), yes at 10:45
  CHECK_EQ(momentum_fade_reason(s, &h, day, et(kDay, 10, 41)), std::string());
  CHECK_EQ(momentum_fade_reason(s, &h, day, et(kDay, 10, 45)),
           std::string("momentum_fade_block: up 25% in the hour, the 5m MACD histogram down 4 bars"));
  // 11:00: the hour (10:00-10:55) moved 13.6% and the MACD is under its signal after being over it
  s.momentum_fade_decline_bars = 11;
  s.momentum_fade_move_pct = 10;
  CHECK_EQ(momentum_fade_reason(s, &h, day, et(kDay, 11, 0)),
           std::string("momentum_fade_block: up 14% in the hour, the 5m MACD crossed under its signal"));
  // fewer than 30 finished 5 minute bars (no history: the day's 14): no check (AGENTS.md rule 11)
  s.momentum_fade_decline_bars = 3;
  s.momentum_fade_move_pct = 15;
  CHECK_EQ(momentum_fade_reason(s, nullptr, day, et(kDay, 10, 41)), std::string());
}

TEST(momentum_fade_block_settings) {
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(load_core_config(J{{"name", "t"}, {"model", "sip_rules"}, {"settings", J::object()}}, c, e));
  CHECK(!c.trade.momentum_fade_block);
  CHECK_EQ(c.trade.momentum_fade_move_pct, 15.0);
  CHECK_EQ(c.trade.momentum_fade_decline_bars, 3);
  J on = {{"name", "t"}, {"model", "sip_rules"},
          {"settings", {{"momentum_fade_block", true}, {"momentum_fade_move_pct", 20}, {"momentum_fade_decline_bars", 4}}}};
  CHECK(load_core_config(on, c, e));
  CHECK(c.trade.momentum_fade_block);
  CHECK_EQ(c.trade.momentum_fade_move_pct, 20.0);
  CHECK_EQ(c.trade.momentum_fade_decline_bars, 4);
  for(J bad : {J{{"momentum_fade_block", "on"}}, J{{"momentum_fade_move_pct", 0}}, J{{"momentum_fade_decline_bars", 12}},
               J{{"momentum_fade_decline_bars", 0}}}) {
    CoreConfig x;
    std::vector<std::string> ee;
    CHECK(!load_core_config(J{{"name", "t"}, {"model", "sip_rules"}, {"settings", bad}}, x, ee));
  }
}

// A day: AAA's row at 10:41, buy 11.30 stop 10.85. Off: bought at once (the 10:42 bar trades at 11.30). On: the row
// waits on the fade (a momentum_fade_block decision) every minute to 10:59, where the bars end: nothing is bought
TEST(momentum_fade_block_holds_the_buy) {
  auto run = [](bool on, const std::string &name) {
    scen::Source src;
    src.row(10, 41, 0, "AAA", 11.30, 10.85, 12.40, 12.80);
    for(size_t k = 0; k + 1 < sizeof kFadeMin / sizeof kFadeMin[0]; k++) src.flat("AAA", kFadeMin[k], kFadeMin[k + 1] - 1, kFadePx[k]);
    CoreConfig c;
    c.name = "fade";
    c.trade.momentum_fade_block = on;
    SipRulesStrategy st(nullptr, daily_stats_from_json(src.daily_info(scen::day())));
    st.add_tech("AAA", history_to_json(fade_history()));
    std::string out = osa_test::scratch(name);
    run_day(c, src, scen::day(), out, "", &st);
    std::vector<std::string> buys;
    for(const std::string &f : scen::fills(out))
      if(f.rfind("BUY", 0) == 0) buys.push_back(f);
    int waits = 0;
    for(const J &x : read_jsonl(out + "/decisions.jsonl"))
      if(x.value("result", "") == "waiting" && x.value("why", "").rfind("momentum_fade_block: up 25%", 0) == 0) waits++;
    return std::make_pair(buys.size(), waits);
  };
  auto off = run(false, "fade_day_off"), on = run(true, "fade_day_on");
  CHECK_EQ(off.first, size_t(1));
  CHECK_EQ(off.second, 0);
  CHECK_EQ(on.first, size_t(0));
  CHECK(on.second >= 1);
}

TEST_MAIN()
