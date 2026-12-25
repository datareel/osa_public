// SPDX-License-Identifier: GPL-3.0-or-later
// market_source.h: osa_prod's ONE way in for market data. osa_prod makes no market-data API call of its own (the owner's
// no-duplicate-feeds rule): a MarketSource reads files other programs already write.
//   FixtureSource  a replay folder (plan.jsonl, bars/<SYMBOL>.json, decisions.jsonl): tests and replays
//   OsaFileSource  the old OSA's live files, read only: the 1 minute bar cache and the SIP day trade plan CSV
// A osa_prod-owned feed can replace OsaFileSource later, when the old OSA's feeds are off: never both at once.
#ifndef OSA_MARKET_SOURCE_H
#define OSA_MARKET_SOURCE_H

#include <cmath>
#include <map>
#include <string>
#include <vector>

#include "calendar.h"
#include "json_io.h"
#include "types.h"

namespace osa {

// One SIP plan row as the trader saw it (the levels of a ticker at a time). A short row (side Short, from the short
// list sip_daytrade_short_top10*.csv) carries its levels in the same fields: buy = Short_Entry, add = Short_Add,
// stop = Stop_Cover (over the sale), t1 / t2 = Cover_Target_1 / _2 (under it), score = Short_Score.
struct PlanRow {
  Ts time = 0;
  std::string symbol;
  Dir side = Dir::Long;
  Px buy = 0, add = 0, stop = 0, t1 = 0, t2 = 0;
  double reward_risk = NAN;
  double score = NAN;          // Day_Trade_Score (NaN: not known)
  std::string session_day;     // Session_Day ("YYYY-MM-DD": the trading day the row is for; "" = not given)
  std::string session_phase;   // Session_Phase (pre / regular / post: the session the list was built for; "" = not given)
  std::string direction;       // Bullish / Bearish / ... (a short row: the stock's own trend, not the side)
  std::string entry_style;
  std::string entry_state;     // Entry_State (the SIP run's intraday state: "Below stop", "Missed", ...; "" = not given)
  std::string exit_plan;
  double change = NAN;         // Change: the day's move as a fraction (0.25 = +25%; NaN: not known)
  double rvol = NAN;           // RVOL: relative volume (NaN: not known)
  double catalyst = NAN;       // DT_Catalyst: the screener's catalyst points (> 0: a news catalyst; NaN: not known)
  // the inputs of the ported core switches (cpp/src/cores/switches.h; NaN: not known)
  double reference_price = NAN;   // Reference_Price, else Close (sub1_min_dollar_volume)
  double atr_pct = NAN;           // ATR_Pct (stop_tiers)
  double atr14 = NAN;             // ATR_14 in dollars (target_mode realistic)
  double resistance = NAN;        // Resistance (target_mode realistic)
  double session_high = NAN;      // Session_High (target_mode realistic)
  double toxicity = NAN;          // Toxicity, 0-100 (toxicity_limit, A489)
  std::string toxicity_why;       // Toxicity_Reasons
  bool fund = false;              // an exchange traded fund, by its Company name (etf_allow, etf_deny)
  // News_Hot_Rating (explode / up_lot / ...; "" not known): from the list's internal twin, only when the core
  // reads it (tech_entry_news, cores/tech_checks.h)
  std::string news_rating;
  std::string news_time;   // News_Hot_Time: when the story behind news_rating was published (ISO; "" not known)
};

// A recorded AI decision (trade_plan/1) and when it was written
struct RecordedDecision {
  Ts time = 0;
  J decision;
};

class MarketSource {
public:
  virtual ~MarketSource() = default;
  virtual std::vector<std::string> symbols(const cal::Date &day) = 0;
  virtual std::vector<Bar> bars(const std::string &symbol, const cal::Date &day) = 0;
  virtual std::vector<PlanRow> plan(const cal::Date &day) = 0;
  virtual std::vector<RecordedDecision> decisions(const cal::Date &) { return {}; }
  // A recorded day's market regime (regime/1, cpp/src/cores/regime.h; null: not recorded)
  virtual J regime_info(const cal::Date &) { return J(); }
  // A recorded day's daily stats (daily_stats/1, regime.h; null: not recorded)
  virtual J daily_info(const cal::Date &) { return J(); }
};

// Parse an OSA bar cache file ([{"t": "...Z", "o", "h", "l", "c", "v"}...]) into bars in time order
std::vector<Bar> parse_bars(const J &j);
// A489: a company name that is an exchange traded fund's or note's
bool is_fund_name(const std::string &company);
PlanRow plan_row_from_json(const J &j);

class FixtureSource : public MarketSource {
public:
  explicit FixtureSource(std::string folder) : dir_(std::move(folder)) {}
  std::vector<std::string> symbols(const cal::Date &day) override;
  std::vector<Bar> bars(const std::string &symbol, const cal::Date &day) override;
  std::vector<PlanRow> plan(const cal::Date &day) override;
  std::vector<RecordedDecision> decisions(const cal::Date &day) override;
  J regime_info(const cal::Date &) override;   // <folder>/regime.json
  J daily_info(const cal::Date &) override;    // <folder>/daily.json

private:
  std::string dir_;
};

// the old OSA's files, read only: <osa_data>/var/osa_sip/cache/bars1m/<day>/<SYMBOL>.json and the plan CSV
// (<core root>/screeners/sip/reports/sip_daytrade_top10.csv; its rows carry no time: they are stamped with the
// file's modification time). The osa_data folder comes from $OSA_DATA (never a built-in path).
class OsaFileSource : public MarketSource {
public:
  OsaFileSource(std::string osa_data, std::string plan_csv) : osa_(std::move(osa_data)), plan_csv_(std::move(plan_csv)) {}
  // plan_csv may be a short list (sip_daytrade_short_top10.csv): parse_plan_csv reads its rows as short rows
  std::vector<std::string> symbols(const cal::Date &day) override;
  std::vector<Bar> bars(const std::string &symbol, const cal::Date &day) override;
  std::vector<PlanRow> plan(const cal::Date &day) override;

private:
  std::string osa_, plan_csv_;
};

// The SIP day trade CSV (header row, quoted fields) as plan rows stamped at `stamp`. A short list (its header has
// Short_Entry: the old OSA's sip_daytrade_short_top10*.csv) gives short rows; the long list's parsing is unchanged.
std::vector<PlanRow> parse_plan_csv(const std::string &text, Ts stamp);
// The rows of a CSV text (quotes, "" inside quotes, CRLF); the windows show the old OSA's report CSVs with it
std::vector<std::vector<std::string>> csv_rows(const std::string &text);

// The plan file a core trades: <root>/screeners/sip/reports/sip_daytrade_top10.csv, or for plan_side short the short
// list as the old OSA's short trader reads it: the session's own file (sip_daytrade_short_top10_<pre|regular|post>.csv)
// when it is there, else the blended sip_daytrade_short_top10.csv. root = <osa_data> or <osa_data>/cores/<osa_core>.
std::string plan_csv_path(const std::string &root, bool short_side, const std::string &phase = "");
// A258 (the old OSA trader_core.inc plan_path, session_plans on as osa_trader runs by default): the long list a core trades
// in a session. extended_hours on: the session's own list sip_daytrade_top10_<pre|regular|post>.csv (regular: the
// blended sip_daytrade_top10.csv when there is no regular file); off, or outside the sessions: the blended list.
std::string long_plan_csv(const std::string &root, const std::string &phase, bool extended);
// A258 (the old OSA session_rows): a session list's rows for `day` in `phase` (pre / post: none when the list was built
// for another session), only the rows whose Session_Day is the day or not given (after the close the blended list is
// the next day's: no rows). the old OSA checked the first row's day for the whole list; a list's rows share one day.
// the internal twin of a list (<root>/var/internal/screeners/sip/reports/<name>, holding the News_Hot_Rating column the
// public list leaves out) of the list file `csv` under <root>/screeners/sip/reports/ ("": not that layout)
std::string plan_twin_path(const std::string &csv);
// sets news_rating and news_time (News_Hot_Rating, News_Hot_Time) of each row without a rating from the twin list's text (by Ticker)
void add_news_ratings(std::vector<PlanRow> &rows, const std::string &twin_text);
std::vector<PlanRow> session_list_rows(const std::vector<PlanRow> &rows, const std::string &phase, const std::string &day);

}  // namespace osa

#endif
