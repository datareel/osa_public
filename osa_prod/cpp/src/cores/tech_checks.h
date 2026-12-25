// SPDX-License-Identifier: GPL-3.0-or-later
// tech_checks.h: the timeframe technical entry checks of the day rules cores (docs/tech_checks.md). A long row's new
// entry waits, and is offered again the next minute, until the checks the core turned on pass; an order already
// working is kept. All off by default.
//
// The bars of a timeframe: the stock's history before the day (the market tech-bars job's file of the day,
// market/tech_bars/<day>/<SYM>.json: 1, 5, 15 minute and 1 hour bars of the extended sessions and daily bars, on the
// day's split scale) followed by the day's own 1 minute bars so far, cut by the clock:
//   1m   the 1 minute bars (the prior day's and today's); at most 260
//   5m, 15m   clock buckets from 04:00 ET; the forming bucket counts; at most 300
//   4h   the hours 04-08, 08-12, 12-16, 16-20 ET (history from the hourly bars); the forming one counts; at most 300
//   1d   the daily bars; from 09:30 ET the day's forming bar of the regular session's 1 minute bars; at most 300
// The price is the last trade (else the last close).
//
// The seven readings of a timeframe, each up or not (a reading with too few bars is not known):
//   sma50 last > SMA 50 (50 bars), sma200 last > SMA 200 (200), ema9 last > EMA 9 (18), ema20 last > EMA 20 (40),
//   macd the MACD line > its signal (34), rsi50 RSI 14 (Wilder) > 50 (15), sar the Parabolic SAR under the price (10).
// A timeframe is up when 4 or more readings are known and more than half of the known ones are up.
//
// tech_entry_choice: 0 / 1 none, 2 the daily and 4 hour charts up, 3 the 5 and 15 minute charts up, 4 all five up,
// 5 the momentum entry (over the session's VWAP, the price over the EMA 9 of the finished 5 minute bars, over the
// day's earlier high, the last finished 5 minute bar's volume at least tech_vol_mult times the mean of the 12 before
// it). tech_entry_news: the choice also needs strong good news on the row (explode / up_lot).
// tech_checks: named checks, every one must pass (an unknown one does not):
//   <reading>:<tf>                       one of the seven readings (sma50 sma200 ema9 ema20 macd rsi50 sar)
//   up:<tf>                              the timeframe is up
//   ma_above:<sma|ema>:<tf>:<len>        the price over the average
//   ma_cross:<sma|ema>:<tf>:<short>:<long>  the short average over the long one
//   rsi_range:<tf>                       tech_rsi_min <= RSI <= tech_rsi_max
//   macd_breakout:<tf>                   the MACD line crossed over its signal within the last tech_breakout_bars bars
//                                        (the forming one counts) and is still over it
//   macd_breakout_ema:<tf>               the same, and EMA 9 > EMA 20 on that chart
//   stochrsi_k_over_d:<tf>               Stochastic RSI %K >= %D
//   vwap_n_above:<tf>:<n>                the price >= the VWAP of the last n bars (typical price, volume weighted)
//   any:<check>|<check>...               one of the checks passes (e.g. any:macd_breakout_ema:5m|macd_breakout_ema:15m)
//   chart_1m_setup                       on the 1 minute chart: MACD over its signal, EMA 9 > EMA 20, the SAR under
//                                        the price, the price >= the VWAP of the last tech_vwap_bars bars, %K >= %D
#ifndef OSA_TECH_CHECKS_H
#define OSA_TECH_CHECKS_H

#include <cmath>
#include <map>
#include <string>
#include <vector>

#include "json_io.h"
#include "tech_names.h"
#include "types.h"

namespace osa {
struct TradeSettings;
struct PlanRow;
}

namespace osa::tech {

struct TBar {
  Ts t = 0;   // the bar's start (a daily bar: 09:30 ET of its day)
  double o = 0, h = 0, l = 0, c = 0, v = 0;
};
using Series = std::vector<TBar>;

enum TF { M1 = 0, M5, M15, H4, D1, kTFs };
static_assert(kTFs == kTfCount, "tech_names.h");
const char *tf_name(TF tf);
bool tf_parse(const std::string &s, TF &tf);

// the history before the day (tech_bars/1 file)
struct History {
  Series m1, m5, m15, h1, d1;
  bool empty() const { return m1.empty() && m5.empty() && m15.empty() && h1.empty() && d1.empty(); }
};
History history_from_json(const J &j);
J history_to_json(const History &h);

// the timeframe's bars at `now`: history, then the day's 1 minute bars (t < now + 60) cut by the clock
Series series(const History &h, const std::vector<Bar> &day_1m, Ts now, TF tf);

struct Params {
  int macd_fast = 12, macd_slow = 26, macd_signal = 9;
  double sar_step = 0.02, sar_max = 0.2;
  int vwap_bars = 14;
  int srsi_rsi = 14, srsi_stoch = 14, srsi_k = 3, srsi_d = 3;
  int breakout_bars = 3;
  double rsi_min = 0, rsi_max = 100;
  double vol_mult = 2;
};
Params params_of(const TradeSettings &s);

// the maths (each value at the last bar; NaN: too few bars)
double sma(const Series &s, int n);
double ema(const Series &s, int span);   // pandas ewm(span, adjust=False) of the closes
struct Macd { std::vector<double> line, signal; };
Macd macd(const Series &s, const Params &p);
double rsi(const Series &s, int len = 14);   // Wilder (ewm alpha 1 / len), as hold_ind.cpp
std::vector<int> sar_trend(const Series &s, double step, double max);   // +1: the SAR under the price
struct StochRsi { double k = NAN, d = NAN; };
StochRsi stoch_rsi(const Series &s, const Params &p);
double vwap_n(const Series &s, int n);   // sum(typical price x volume) / sum(volume) of the last n bars

enum class Tri { Unknown = -1, No = 0, Yes = 1 };
enum Reading { Sma50 = 0, Sma200, Ema9, Ema20, MacdUp, Rsi50, SarUp, kReadings };
static_assert(kReadings == kReadingCount, "tech_names.h");
const char *reading_name(Reading r);
struct Readings {
  Tri r[kReadings] = {Tri::Unknown, Tri::Unknown, Tri::Unknown, Tri::Unknown, Tri::Unknown, Tri::Unknown, Tri::Unknown};
  int known() const;
  int up() const;
  bool tf_up() const { return known() >= 4 && 2 * up() > known(); }
};
Readings readings(const Series &s, double last, const Params &p = {});

// what one check sees
struct Inputs {
  const History *history = nullptr;
  const std::vector<Bar> *day_1m = nullptr;
  Ts now = 0;
  double last = NAN;   // the last trade (NaN: the last close)
  Params p;
  mutable std::map<int, Series> cache;
  const Series &at(TF tf) const;
  double price(TF tf) const;   // last, else the timeframe's last close
};
// a named check: Yes / No / Unknown; why says what was read
Tri check(const std::string &name, const Inputs &in, std::string &why);
// valid_check_name: tech_names.h

// the core's whole entry check (tech_entry_choice, tech_entry_news, tech_checks): "" when it passes or is off, else
// why the entry waits. news_rating / news_time: the row's News_Hot_Rating and News_Hot_Time ("" not known); the
// story must be at most tech_entry_news_max_age_hours old
std::string tech_entry_reason(const TradeSettings &s, const std::string &news_rating, const History *history,
                              const std::vector<Bar> &day_1m, Px last, Ts now, const std::string &news_time = "");
bool tech_entry_on(const TradeSettings &s);
// the bars before the day are read for the core (the tech-bars file): tech_entry_on, or momentum_fade_block
bool tech_bars_wanted(const TradeSettings &s);

// momentum_fade_block (a manual switch, docs/manual_switches.md): "" or why a long entry waits: the last hour of
// finished 5 minute bars moved momentum_fade_move_pct or more and the 5 minute MACD (12, 26, 9) fades (its histogram
// down momentum_fade_decline_bars bars in a row, or crossed under its signal within the hour). Off, or fewer than 30
// finished 5 minute bars (history included): ""
std::string momentum_fade_reason(const TradeSettings &s, const History *history, const std::vector<Bar> &day_1m, Ts now);

}  // namespace osa::tech

#endif
