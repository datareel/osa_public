// SPDX-License-Identifier: GPL-3.0-or-later
// market_hourly.h: the whole market's volume by the hour (docs/market_data.md "Hourly market volume").
//
// Three parts, each its own switch:
//
//   1. the hour marks (job market_hour_marks, on; no request): at each hh:00 ET from 04:00 to 20:00 of a trading day
//      the quote snapshot nearest that time (market/snapshots/sip/<epoch>.json under the output root, written each
//      minute by market_snapshots_sip) gives every stock's day volume so far. Saved per day:
//        $OSA_PROD_DATA/market/hourly/marks/<YYYY-MM-DD>.json   (schema hour_marks/1)
//      Each mark names its snapshot (epoch and ET time) and its volume_basis: "incl_ext" when the snapshot's day
//      volume counts the extended hours' prints, "regular_only" when it does not, "unknown" before the day's test has
//      an answer. The tests are the day's own evidence: premarket_test (a snapshot before 09:30 whose daily bar is
//      today's and has volume) and postmarket_test (the day volume still grows between two marks after the close).
//   2. the half hour bar store (job market_hourly_bars, off): every common stock's 30 minute bars (volume and close), 04:00 to
//      20:00 ET, of the last D trading days, from the Alpaca bars API (alpaca_sip), outside the regular session only,
//      paced by its own shared limiter "alpaca-data" (etc/rate_limits.json; no other job takes it, so it never slows
//      the trading or snapshot requests):
//        $OSA_PROD_DATA/market/hourly/bars/<YYYY-MM-DD>.json    (schema halfhour_bars/1)
//   3. the hourly volume picks (job market_hv_picks; a core reads them with sel_universe "hourly_volume", off): every
//      half hour the common stocks whose last hour traded far over that hour's normal, rising fastest first; the SIP
//      gather gets their bars and records them with the run's inputs (hv_picks.json).
#ifndef OSA_MARKET_HOURLY_H
#define OSA_MARKET_HOURLY_H

#include <map>
#include <string>
#include <vector>

#include "calendar.h"
#include "json_io.h"
#include "market_json.h"
#include "news_source.h"
#include "rate_limit.h"
#include "types.h"

namespace osa::market {

// ---- 1. the hour marks ----
struct HourMarksConfig {
  int first_hour = 4, last_hour = 20;   // the marks: 04:00 .. 20:00 ET
  int window_min = 15;                  // a snapshot within this many minutes of hh:00 may stand for it
  int settle_min = 2;                   // a mark is taken this long after hh:00 (the nearest snapshot is there by then)
  int min_evidence = 10;                // stocks that must show a test's evidence
};
// one snapshot -> {SYM: [day volume, last price, the last close before the day]} for the stocks with a price; the
// volume is 0 when the snapshot's daily bar is not of `day`. stats: with_today (daily bar of `day`), with_volume.
J mark_values(const J &snapshot, const cal::Date &day, int *with_today = nullptr, int *with_volume = nullptr);
struct HourMarksReport {
  std::string day, file, skipped, error;
  std::vector<int> marked, missed;      // hours marked by this run; hours past their window with no snapshot
};
// one pass: marks every hour of today whose time has come and that has no mark yet. snap_dir: the snapshot folder;
// marks_dir: the marks folder.
HourMarksReport hour_marks_cycle(const std::string &snap_dir, const std::string &marks_dir, Ts now, const HourMarksConfig &cfg = {});
std::string hour_marks_path(const std::string &prod_data, const std::string &day);

// ---- 2. the half hour bar store ----
struct HourlyBarsConfig {
  int symbols = 0;               // 0: every common stock of the newest snapshot (stock_kind 0); N: the N busiest of them
  std::string assets_file;       // the asset list for stock_kind (needed: without it nothing is asked)
  int days = 20;                 // trading days kept and filled
  int max_days_per_run = 20;     // days fetched by one run (the oldest missing first)
  size_t chunk = 200;            // stocks per request
  double rate_per_min = 150;     // the "alpaca-data" limiter's default when etc/rate_limits.json has no entry
};
constexpr int kSlots = 32;       // 30 minute slots 04:00 .. 20:00 ET; slot k starts at 04:00 + 30 k
int slot_of_minute(int et_minute);   // -1 outside 04:00-20:00
struct HourlyBarsReport {
  std::vector<std::string> filled, failed;
  std::string skipped, error;
  int requests = 0, symbols = 0;
};
// one pass: fills the missing days (the newest `days` trading days before today, and today after 20:05 ET). f: the
// paced fetcher (requests go to the bars API through it). Nothing is asked in the regular session (09:25-16:05 ET).
HourlyBarsReport hourly_bars_cycle(news::Fetcher &f, const std::string &snap_dir, const std::string &bars_dir, Ts now,
                                   const HourlyBarsConfig &cfg = {}, double deadline = 0);
std::string hourly_bars_dir(const std::string &prod_data);
// the store's fetcher: each request takes a slot of its own limiter ("alpaca-data") first; a slot not had in time
// answers "rate limited" without a request
class PacedFetcher : public news::Fetcher {
public:
  PacedFetcher(news::Fetcher &inner, data::HostLimiter &lim, double deadline = 0) : inner_(inner), lim_(lim), deadline_(deadline) {}
  news::Response get(const news::Request &r) override;
  double clock_sec() const override { return inner_.clock_sec(); }
  int limited() const { return limited_; }
private:
  news::Fetcher &inner_;
  data::HostLimiter &lim_;
  double deadline_;
  int limited_ = 0;
};

// ---- 3. common stocks (the hourly volume list's stocks) ----
// a stock's kind from the Alpaca asset list's name and exchange (the hourly volume study's own rule): 0 a common stock,
// 1 a fund (ETF, ETN, trust, leveraged product; or listed on ARCA or BATS), 2 other (warrants, rights, units, preferred,
// notes, an acquisition company; a symbol with a "." not ending A or B; 5 letters ending W, R, U, P or Z)
int stock_kind(const std::string &symbol, const std::string &name, const std::string &exchange);
// the asset list (var/osa_sip/cache/alpaca_assets.json under the output root: [{symbol, name, exchange}]) -> symbol ->
// kind; empty with why when it cannot be read
std::map<std::string, int> stock_kinds(const std::string &assets_file, std::string &why);

// ---- 4. the hourly volume picks (sel_universe "hourly_volume"; docs/market_data.md "Hourly volume picks") ----
// At each half hour b (04:30 .. 20:00 ET) the last hour's shares H (the two 30 minute slots before b, from 04:00) of
// every common stock against the same slots' mean over the stored days n (sum / days), rel = H / max(n, 100); the hour
// before likewise (relp); growth = rel / max(relp, 0.05); the price p = the last slot's close; change = p / prior
// close - 1. Picked: dollars H*p >= min_dollars, rel >= min_rel, min_change <= change <= max_change, the stock's mean
// day volume over the stored days >= min_avg_volume; the highest growth first (ties: by symbol), at most `top`.
struct HvPicksConfig {
  int top = 50;
  double min_dollars = 5e4, min_rel = 3, min_change = 0, max_change = 0.10, min_avg_volume = 5e4;
  double norm_floor = 100, prev_rel_floor = 0.05;
  int lookback = 20;             // stored days in the means
  int min_days = 20;             // stored days needed (fewer: no picks) and days a stock must have bars on
  size_t chunk = 200;            // stocks per request
  int settle_sec = 60;           // a half hour's picks are made this long after it
  int keep_days = 10;            // days of picks kept
};
struct HvToday {                 // today's slots so far: symbol -> 32 slot volumes and closes (NaN: no trade)
  std::map<std::string, std::vector<double>> vol, close;
};
// the picks at boundary slot k (slots < k are finished; k = (b - 04:00) / 30 min). days: the stored days before today,
// each a halfhour_bars/1 document; prior_close: symbol -> the last close before today (on today's split scale);
// day_volume: symbol -> today's volume so far (the rows' Volume; may be empty); kinds: stock_kinds. Pure: no file,
// no request.
J hv_picks_compute(const HvToday &today, int k, const std::vector<J> &days, const std::map<std::string, double> &prior_close,
                   const std::map<std::string, double> &day_volume, const std::map<std::string, int> &kinds,
                   const HvPicksConfig &cfg = {});
std::string hv_picks_dir(const std::string &prod_data, const std::string &day);   // market/hourly/picks/<day>
struct HvPicksReport {
  std::string file, skipped, error;
  int requests = 0, universe = 0, picks = 0;
};
// one pass (job market_hv_picks): makes the newest due half hour's picks when it has none yet: today's 30 minute bars
// of the last two hours of every common stock the store knows, through f (the "alpaca-data" limiter); the prior close
// and the day volume from the newest snapshot (split-adjusted by market/splits.json); writes
// <picks dir>/<HHMM>.json (schema hv_picks/1)
HvPicksReport hv_picks_cycle(news::Fetcher &f, const std::string &prod_data, const std::string &out_root, Ts now,
                             const HvPicksConfig &cfg = {});
// the picks of a stored day at half hour b (minute of the day, 270..1200) from the store alone: the day's own file is
// today's slots (volume and close), the stored days before it the normals (a check against another computation of
// the same picks; no request)
J hv_picks_from_store(const std::string &prod_data, const std::string &day, int b, const std::map<std::string, double> &prior_close,
                      const std::map<std::string, int> &kinds, const HvPicksConfig &cfg = {});
// the newest picks of `now`'s day made at most max_age_min minutes before now; null when none
J newest_hv_picks(const std::string &prod_data, Ts now, int max_age_min = 35);

}  // namespace osa::market

#endif
