// SPDX-License-Identifier: GPL-3.0-or-later
// market_store.h: the osa_market-compatible reader (an OTT contract, docs/market_data.md). the old OSA's osa_market kept
// a DataReel bar store (var/osa_market/daily and minute/<day>) folded from the feed files; osa_prod drops that store
// (subsystem review: bar stores SIMPLIFY) and answers the same two reads straight from the feed files:
//
//   osa_market --export [--tickers A,B | --tickers-file F] [--bars N] [--since YYYY-MM-DD] [--data DIR]
//       a head line {"heartbeat_us", "last_bar_us", "records", "store": "daily", "writer_pid"} then one line per
//       ticker {"bars": [[YYYY-MM-DD, o, h, l, c, v, final 1|0], ...], "t": TICKER}
//   osa_market --dump TICKER [--minute DAY] [--since YYYY-MM-DD] [--data DIR]
//       "TICKER YYYY-MM-DD[ HH:MM] o %.4f h %.4f l %.4f c %.4f v %.0f[ (provisional)]" per bar (US Eastern)
//
// The fold is the store's: every feed file in day order, every line in file order, the last line of a bar wins except
// that a provisional bar never replaces a final one. Only the files that can hold a wanted bar are read (a daily bar of
// day D is in files of day >= D; a 5 minute bar of day D in files of D to D + 10). The head's heartbeat comes from
// market/feed/writer.json (the feed's beat after every poll); records counts the daily bars read.
#ifndef OSA_MARKET_STORE_H
#define OSA_MARKET_STORE_H

#include <iosfwd>
#include <map>
#include <set>
#include <string>
#include <vector>

namespace osa::market {

struct StoreBar {
  long long t = 0;   // YYYYMMDD (daily) or UTC s (5 minute)
  double o = 0, h = 0, l = 0, c = 0, v = 0;
  bool final = false;
};
using StoreSeries = std::map<long long, StoreBar>;

// the feed day folders of data (market/feed/<YYYY-MM-DD>/bars.jsonl), sorted
std::vector<std::string> store_days(const std::string &data);
// daily bars of tickers (empty: every ticker) with day >= since (YYYYMMDD, 0: all); records: daily bars read
std::map<std::string, StoreSeries> fold_daily(const std::string &data, const std::set<std::string> &tickers, long long since,
                                             long long &records);
// the 5 minute bars of ticker on ET day (YYYY-MM-DD); day_there: any 5 minute bar of any ticker on that day
StoreSeries fold_minute(const std::string &data, const std::string &ticker, const std::string &day, bool &day_there);

// osa_market's command line (the read modes); out / err the streams; returns the exit code
int osa_market_main(int argc, char **argv, std::ostream &out, std::ostream &err);

}  // namespace osa::market

#endif
