// SPDX-License-Identifier: GPL-3.0-or-later
// regime.h: the ONE market regime function (bull / bear / neutral) the cores gate on. From SPY daily closes of the
// days BEFORE the trading day (no look-ahead): the last close against its N day simple average, plus the old OSA's
// drawdown rule (a close this % or more under the 252 day high close is bear whatever the average says).
// Read from the old OSA's market feed files (<osa_data>/market/feed/<day>/bars.jsonl, "k": "d" lines); osa_prod fetches
// nothing. The answer for a day is fixed once: it is kept in <prod_data>/regime/<day>.json.
#ifndef OSA_REGIME_H
#define OSA_REGIME_H

#include <array>
#include <map>
#include <string>
#include <utility>
#include <vector>

#include "calendar.h"
#include "json_io.h"

namespace osa {

enum class RegimeLabel { Unknown, Bull, Neutral, Bear };
const char *regime_name(RegimeLabel r);
bool parse_regime(const std::string &s, RegimeLabel &out);

struct RegimeParams {
  int ma_days = 20;                 // the simple average length (sessions)
  double band_pct = 0;              // within +/- this % of the average: neutral
  double bear_drawdown_pct = 20;    // at least this % under the 252 session high close: bear (0: off)
};

struct Regime {
  RegimeLabel label = RegimeLabel::Unknown;
  std::string day;          // the trading day it is for
  std::string asof;         // the last close used (a day before `day`)
  double close = 0, sma = 0, high = 0, drawdown_pct = 0;
  int sessions = 0;         // closes seen
  std::string why;
  J to_json() const;
  static Regime from_json(const J &j);
};

// closes: (YYYY-MM-DD, close), any order, one per date (a later entry for the same date wins)
Regime classify_regime(const std::vector<std::pair<std::string, double>> &closes, const cal::Date &day, const RegimeParams &p = RegimeParams());
// SPY daily closes from the newest the old OSA feed folder at or before day (every date in it, one per date, sorted; the
// caller drops day and later). A131: fewer than 20 closes before the day there: filled from up to 3 older day folders
// (a newer folder's close of a date wins)
std::vector<std::pair<std::string, double>> load_daily_closes(const std::string &osa_data, const cal::Date &day, const std::string &symbol = "SPY");
// The day's regime: <prod_data>/regime/<day>.json when it exists (fixed for the day), else computed and written there
// (prod_data "": computed, not kept)
Regime market_regime(const std::string &osa_data, const std::string &prod_data, const cal::Date &day, const RegimeParams &p = RegimeParams());

// A symbol's daily levels from the sessions BEFORE the trading day (no look-ahead): ATR(14) as the mean of the last
// 14 true ranges, and the prior session's high, low and close. From the same the old OSA feed file as the regime.
struct DailyStats {
  double atr = 0, prior_high = 0, prior_low = 0, prior_close = 0;
  double adv20 = 0;   // the mean of (volume x close) over the last 20 sessions before the day; 0: not known (fewer bars or no volume)
  std::string asof;
};
// Every symbol in the newest feed folder at or before day; kept in <prod_data>/regime/<day>_daily.json (prod_data "": not
// kept). Symbols with fewer than 15 daily bars before the day get no entry. A131: a symbol with fewer than 20 daily
// bars before the day there (every symbol when the folder has none) is filled from up to 3 older day folders (a newer
// folder's bar of a date wins).
std::map<std::string, DailyStats> daily_stats(const std::string &osa_data, const std::string &prod_data, const cal::Date &day);
// From (date, o, h, l, c) rows of one symbol (any order; a later row for the same date wins)
bool daily_stats_of(const std::vector<std::array<double, 4>> &ohlc_by_date_order, DailyStats &out);
// A277: a symbol the feed file did not have: its 1Day bars before `day` from the market feed's htf cache
// (var/osa_sip/cache/htf/<day>/<SYM>.json, the newest of `day` and the 5 days before it holding the file). 15 bars
// or more: ATR and the prior levels; fewer (a new listing): the prior levels only, atr 0 (the ATR users skip it).
bool daily_stats_htf(const std::string &osa_data, const cal::Date &day, const std::string &sym, DailyStats &out);
// adv20 from the hourly bar store (market_hourly.h: $OSA_PROD_DATA/market/hourly/bars/<YYYY-MM-DD>.json, every common
// stock's 30 minute volumes and closes): over the `days` newest stored days before `day`, each stock's mean of the
// day's sum of (slot volume x slot close); a stored day without the stock counts 0, a stock on none of them is absent
// (not known). Empty when fewer than `days` days are stored. No request (adv20_source feed_then_store)
std::map<std::string, double> adv20_from_hourly_store(const std::string &dir, const cal::Date &day, int days = 20);
// Whether a core reads that store: either setting that uses adv20 is on (the volume floor min_avg_dollar_volume_20d or
// the order size limit max_order_pct_adv) and adv20_source is feed_then_store. Both off: nothing read or recorded
inline bool adv20_store_wanted(double min_avg_dollar_volume_20d, double max_order_pct_adv, const std::string &adv20_source) {
  return (min_avg_dollar_volume_20d > 0 || max_order_pct_adv > 0) && adv20_source == "feed_then_store";
}

J daily_stats_json(const std::map<std::string, DailyStats> &m);
std::map<std::string, DailyStats> daily_stats_from_json(const J &j);

}  // namespace osa

#endif
