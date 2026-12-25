// SPDX-License-Identifier: GPL-3.0-or-later
// market_feed.h: osa_prod's port of the old OSA's market feed (cpp/osa_market_feed) and the trader's 1 minute bar cache
// (cpp/osa_trader/bar_cache.h), one poller for both. Files, under the output root (the staging root
// $OSA_PROD_DATA/staging/osa_data until the takeover), in the old OSA's paths and formats:
//
//   market/feed/<ET day>/bars.jsonl   appended lines, Python json.dumps:
//       {"k": "d", "s": SYM, "d": "YYYY-MM-DD", "o", "h", "l", "c", "v", "f"}   a daily bar (f 1 once the day is over)
//       {"k": "m", "s": SYM, "ts": UTC s, "o", "h", "l", "c", "v", "f"}         a 5 minute bar (f 1 once it ended)
//     a bar is written again only when one of its values changed; readers take the last line of a key
//   market/feed/state.json            {"backfilled": {SYM: "YYYY-MM-DD"}} (indent 1, keys sorted, newline)
//   market/feed/writer.json           {"heartbeat_us", "last_bar_us", "writer_pid"} after every poll (osa_market's beat)
//   var/osa_market/minute/<ET day>/   an empty folder per day with 5 minute bars (OTT's "is the day there" check)
//   var/osa_sip/cache/bars1m/<ET day>/<SYM>.json   today's 1 minute bars [{"t", "o", "h", "l", "c", "v", "vw"}],
//       merged by "t" (a newer copy of a minute wins), the provider's numbers as given; day folders kept 30 days
//
// One poll: the symbols (the old OSA's SIP lists, read only, + the extra list + the index funds), each symbol's daily
// history once a day (1 year), the last recent_days of daily bars, then the minutes: today's 1 minute bars from the
// last cached minute (one request kind feeds both the cache and the 5 minute lines: the 5 minute bars are summed from
// the 1 minute bars, checked equal to the provider's 5 minute bars on 12,878 bars of 12/11), and on the day's first
// poll the earlier days' 5 minute bars; then the trader's mtf / htf caches of the listed symbols (market_sip_cache.h).
// Every time is a parameter, so a replay of recorded answers is exact.
#ifndef OSA_MARKET_FEED_H
#define OSA_MARKET_FEED_H

#include <map>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include "market_bars.h"
#include "market_config.h"
#include "market_fetch.h"
#include "news_source.h"

namespace osa::market {

// The feed's symbols: in_root's screeners/sip/reports/sip_candidates.csv and sip_movers_{pre,regular,post}.csv
// (the Ticker column), market/inputs/extra_symbols.txt (words, '#' comments), extra, the hold books' symbols (hold,
// D45); then the index funds not already there (bars only). Not a ticker: dropped (each once, in dropped).
// candidates: the valid tickers of sip_candidates.csv (the mtf / htf caches are written for these by default, D51).
struct FeedSymbols {
  std::vector<std::string> symbols;
  std::set<std::string> index_only;
  std::set<std::string> candidates;
  std::vector<std::string> dropped;
};
FeedSymbols feed_symbols(const std::string &in_root, const std::vector<std::string> &extra, const std::vector<std::string> &index,
                         const std::vector<std::string> &hold = {});
// D45: the symbols of $OSA_PROD_DATA/var/hold/hold_symbols.json (hold_symbols/1, written by the hold step: every hold
// book's open positions and adopted plans); none when the file is missing or not that schema. A123: the SIP manager's
// day_symbols/1 file (the day cores' held and working symbols) has the same shape and is read the same way.
std::vector<std::string> read_hold_symbols(const std::string &path);
// the Ticker column of a CSV (str(t).strip().upper(); a blank cell is "NAN" as pandas reads it); ok false: no file / column
std::vector<std::string> csv_tickers(const std::string &path, bool &ok);

std::string daily_line(const std::string &sym, const RawBar &b, bool final);
std::string minute_line(const std::string &sym, const RawBar &b, bool final);
std::string state_text(const std::map<std::string, std::string> &backfilled);

// The 1 minute cache (var/osa_sip/cache/bars1m): merge records into a day file; the rows of a day file
long long cache_put(const std::string &out_root, const std::string &day, const std::string &sym, const std::vector<OJ> &records);
std::vector<OJ> cache_rows(const std::string &out_root, const std::string &day, const std::string &sym);
// the oldest day folders of out_root/rel past keep_days folders
std::vector<std::string> cache_prune(const std::string &out_root, int keep_days, const std::string &rel = "var/osa_sip/cache/bars1m");

struct FeedReport {
  int symbols = 0, hold = 0, backfill = 0, recent = 0, minutes = 0, cached = 0, mtf = 0, htf = 0, dropped = 0, requests = 0, failed = 0;
  std::string error;
  SourceTally tally;   // what each source of the chain did (the provider chain's record)
  OJ json() const;
};

// A478: the 1 minute bars of a poll are asked in up to three groups, by how old each stock's last bar is (15 minutes,
// 2 hours, older or none), each from its own oldest bar. In one group a single stock that had not traded today made
// every poll read the whole day of every stock again (12 to 28 requests a minute on 12/23, instead of 3 to 5).
struct MinuteGroup {
  Ts start = 0;
  std::vector<std::string> symbols;
};
std::vector<MinuteGroup> minute_groups(const std::vector<std::pair<std::string, Ts>> &lasts, Ts now);

class Feed {
public:
  Feed(const std::string &out_root, const std::string &in_root, const FeedConfig &cfg);
  // one poll at now; extra: --symbols
  FeedReport poll(news::Fetcher &f, Ts now, const std::vector<std::string> &extra = {});
  // the sources asked, in order, from the next poll on (the provider chain's usable providers; default bars_chain)
  void set_chain(const std::vector<std::string> &chain) { cfg_.bars_chain = chain; }
  // D45: the hold books' symbol file (read at every poll; "" = none). Their 5 minute bars come with the rest.
  void set_hold_symbols_file(std::string path) { hold_file_ = std::move(path); }
  // A123: the day cores' held and working symbols (day_symbols/1, written by the SIP manager each cycle; "" = none),
  // read at every poll and fed like the hold books' symbols
  void set_day_symbols_file(std::string path) { day_file_ = std::move(path); }
  // A210: one more symbols file of the same shape, read at every poll (the ai group manager's hold_symbols_ai.json and
  // day_symbols_ai.json; a missing file adds nothing)
  void add_symbols_file(std::string path) { more_files_.push_back(std::move(path)); }

private:
  void load_day(long day);
  bool append(long day, const std::vector<std::string> &lines);   // false: not written (A436: written again at the next poll)
  int write_daily(const BarSet &bars, long today);
  int write_minutes(const std::string &sym, const std::vector<RawBar> &five, Ts now, std::vector<std::string> &lines);
  void save_state();
  void beat(Ts now);

  std::string out_, in_, hold_file_, day_file_;
  std::vector<std::string> more_files_;   // A210
  FeedConfig cfg_;
  long loaded_day_ = -1, minutes_day_ = -1;
  std::map<std::pair<std::string, std::string>, std::vector<double>> written_d_;
  std::map<std::pair<std::string, Ts>, std::vector<double>> written_m_;
  std::map<std::string, std::string> backfilled_;
  std::set<long> minute_days_;
  bool appended_ = false;
  std::string write_error_;
  long long last_bar_us_ = 0;
};

}  // namespace osa::market

#endif
