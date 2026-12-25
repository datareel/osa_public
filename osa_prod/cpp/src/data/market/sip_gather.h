// SPDX-License-Identifier: GPL-3.0-or-later
// sip_gather.h: the SIP run inputs (the old OSA cpp/osa_sip_driver steps 1-7 + cpp/osa_sip_inputs/sip_inputs.h gather):
// what the old OSA assembles before each SIP plan run, into <output root>/var/osa_sip_run_cpp/driver/<stamp>/:
//
//   screens/out/   universe.csv, gainers.csv (+ _dtypes.json), screens.json, alpaca_scan.json (sip_screens.h)
//   inputs/        meta.json (stamp, now, phase, tickers, the settings), universe / gainers copied, news_hot.json,
//                  picks.json, inputs.json (each analyzed symbol's profile and news fields), bars.jsonl (the daily
//                  bars, then the intraday bars the lists ask for), bar_sources.json, bar_naive.json,
//                  bar_errors.json, corrections.json ({}: osa_prod applies no regression corrections), needs_profile.json
//
// `osa_services sip run --latest` (and run_plan) read that folder; the plan CSVs OTT, OOA and the website read come
// from it. Every value is read the way the old OSA reads it; the steps osa_prod leaves out are documented in docs/sip_plan.md
// (the direct news fetch, the Finviz quote store's bars, the macro record, the employees / crowdfunding records).
#ifndef OSA_SIP_GATHER_H
#define OSA_SIP_GATHER_H

#include <functional>
#include <map>
#include <string>
#include <vector>

#include "market_fetch.h"
#include "market_json.h"
#include "sip_screens.h"
#include "types.h"

namespace osa::market::gather {

// where the gather reads: osa_prod's output root first (the files osa_prod writes after the takeover), then the old OSA's data
// root (read only; "" = none)
struct Roots {
  std::string out_root;   // the output root (output_root.h): writes go only below it
  std::string osa_data;   // $OSA_DATA
  std::string prod_data;     // $OSA_PROD_DATA (the news store)
  std::string first(const std::string &rel) const;   // the first of out_root/rel, osa_data/rel that exists ("" none)
};

// one bars request (symbols, timeframe 1Day / 5Min, start, the extended hours window): the quotes chain's answer
using BarsFn = std::function<BarsResult(const BarsQuery &q)>;

// the run's time and names
struct RunClock {
  Ts now = 0;
  std::string now_iso;   // naive US Eastern ISO (seconds)
  std::string stamp;     // YYYYMMDD_HHMMSS (US Eastern)
  std::string phase;     // pre | regular | post
};
RunClock run_clock(Ts now);

// etf_policy / premium_policy read_record: {file, generated, age_hours, selected, error} of an effective list file
OJ effective_record(const std::string &path, Ts now);
// the tickers every run analyzes: the fresh day trade ETFs and the premium names (+ allowlists - denylists)
std::vector<std::string> run_tickers(const OJ &settings);

// the screens of the run: the universe (saved tables or the screener chain's file) and the gainers (the Finviz
// export through ex, else Yahoo's day_gainers quotes, else none), the Alpaca scan merged
struct Screens {
  screens::DFrame universe, gainers;
  std::vector<std::string> log;
  int failed = 0, asked = 0;
  bool finviz = false;   // the Finviz exports answered
};
Screens compose_screens(const screens::Settings &S, const std::string &phase, const screens::Exporter *ex,
                        const std::vector<OJ> *yahoo_quotes, const std::string &table_dir, const std::string &out_root, Ts now,
                        const OJ &scan);

// The Finviz screen exports through f (a live run: the shared rate gate in front, data/rate_limit.h, which spaces
// the exports and sends one again after a 429 block): each table's export or why it failed. An export the rate
// limiter held back or gave up on is counted in rate_limited and its why says "rate limited: ...".
struct ExportTally {
  int rate_limited = 0;
  std::string last_limited;
  int retried = 0;   // exports sent again after a failure that was not a 429 (ExportRetry)
};
// the old OSA's export retries (etc/sip_gather.json finviz_retries, finviz_retry_wait: 3 more tries after a 60 s wait
// doubled) for an export that failed for another reason than a 429 (an HTTP error, no answer; an answer that is
// not a table, e.g. an empty export, is not retried). A 429 is the rate gate's (it waits out the block and sends again, rate_limits.json retries_after_block), so
// it is not retried here too. A wait that would pass deadline (UTC s, 0 none: the job's) is not started.
struct ExportRetry {
  int retries = 0;
  double wait_sec = 60;
  double deadline = 0;
  std::function<double()> clock;        // UTC s (default: the real clock)
  std::function<void(double)> sleep;    // (default: sleeps)
};
screens::Exporter finviz_exporter(news::Fetcher &f, ExportTally &tally, ExportRetry retry = {});
// the screens chain's error of a Finviz attempt ("4 of 10 exports failed", "(3 rate limited: ...)" added)
std::string exports_error(const Screens &s, const ExportTally &tally);
// the old OSA's rule (osa_sip_driver post phase): a failed table is logged and the run goes on; the screens fail only
// when every asked export failed or the universe is empty. True for a partial answer that is still usable.
bool screens_usable(const Screens &s);

struct Options {
  Roots roots;
  RunClock clock;
  OJ settings;                          // the run's settings record (meta.json "settings")
  std::vector<std::string> tickers;     // meta.json "tickers"
  std::string dir;                      // the run folder (<driver>/<stamp>): inputs/ and screens/ below it
  std::string universe_csv, universe_dtypes, gainers_csv, gainers_dtypes;   // the screens as written
  std::string hot_file, picks_file;     // "" = the news hot list / the hot picks of the roots
  std::string profile_table;            // "" = the newest profile table of the roots (finviz_max_age hours)
  std::string regime_file;              // the day's market regime ($OSA_PROD_DATA/regime/<day>.json): the report page's badge
  OJ hv_picks;                          // the newest hourly volume picks (market_hourly.h hv_picks/1), null when none: their
                                        // stocks get daily and pool bars, and the inputs record them (hv_picks.json)
  std::string table_dir;                // where the profile tables are ("" = var/stock_market_data of the roots)
};
struct Result {
  bool ok = false;
  std::string error;
  std::string inputs;                   // the inputs folder
  OJ summary = OJ::object();            // gather.json
  std::vector<std::string> pool;        // the intraday symbols the lists asked for (after pool())
};
// the inputs folder up to the bar pool (sip_inputs.h gather + the driver's daily bars)
Result gather(const Options &o, const BarsFn &bars);
// the bar pool: the lists' intraday requests (sip run's pool stage), their bars appended to bars.jsonl
bool pool(const Options &o, const BarsFn &bars, Result &r);

// the pieces, for the tests
std::string bar_line(const RawBar &b, const std::string &sym, const std::string &period, const std::string &interval, bool minute,
                     bool yahoo);
OJ info_row(const std::map<std::string, std::string> &row);     // profile_source.info_row
bool earnings_epoch(const std::string &text, long long &out);  // '11/5/2026 4:30:00 PM' (US Eastern) -> UTC s
std::map<std::string, OJ> load_profile(const std::string &file, std::string &why);
std::string tag_headline(const std::string &title);
// a symbol's news fields from its items (the store's items, newest first): news_count ... news_rating, "tie"
OJ news_fields(const std::vector<OJ> &items, long long now_ns, int news_days, bool naive);
// A257: the gather's news step alone: the store's items of the last 7 days (prod_data/news/items) for `symbols` at
// `now`: {"news_symbols", "about", "context", "no_subjects", "symbols": {sym: news_fields + news_context_count}}
OJ news_about(const std::string &prod_data, Ts now, const std::vector<std::string> &symbols, int news_days);
// true when a news item first seen (fetched) at `fetched` had arrived by `now` (fetched 0 = not known: kept)
bool news_seen_by(Ts fetched, Ts now);
// the driver folder's retention: the newest `keep` runs stay; an older run is removed only when it was copied into
// the replay archive (its .archived marker) while the archive is on (<archive_root>/replay is a folder). Returns the
// removed folders. archive_root "" = the archive is off: every run past the newest `keep` goes (the old OSA's rule).
std::vector<std::string> prune_driver_runs(const std::string &driver_dir, size_t keep, const std::string &archive_root);
// $OSA_ARCHIVE, else $HOME/osa_data_archive
std::string replay_archive_root();

// `osa_services sip gather` (sip_gather_cli.cpp)
int sip_gather_main(int argc, char **argv, const char *repo_dir);

}  // namespace osa::market::gather

#endif
