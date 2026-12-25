// SPDX-License-Identifier: GPL-3.0-or-later
// news_feed.h: `osa_services news feed` and automate/osa_news.sh feed, the program OTT and OOA run by path in the OSA
// repo to read OSA's news (OTT: ott news / scan, no cursor; OOA: automate/ooa_osa_news.sh, with its own cursor).
// The same options, output and cursor file as the old OSA's `osa_news.sh feed` (cpp/osa_news_hot/news_ops.h
// cmd_feed), reading osa_prod's store ($OSA_PROD_DATA/news/items/<day>.jsonl, the same line format):
//
//   feed [--since T | --hours H] [--symbols S,S] [--apis A,A] [--kinds K,K] [--cursor FILE] [--limit N]
//
// Read only on the store: the day files are read without the store lock, up to their last whole line. Each item is
// written as one JSON line, the store's own bytes (the old OSA re-serializes the parsed line; on 22,792 real store
// lines that is the line itself), oldest first by its "time" text. Without --cursor: every item of the days from
// the day before --since (default: --hours 24 back) whose time is at or after it. With --cursor FILE (the reader's
// own file): only the lines appended since the last run (a new item, or a newer line of one); the first run starts
// at the --since day and skips what older days hold. The cursor {"files": {day: {"ino", "off"}}, "version": 1,
// "updated"} is written (indent 1) after the items are out. A usage error exits 2 (argparse style), a write error 1.
#ifndef OSA_NEWS_FEED_H
#define OSA_NEWS_FEED_H

#include <ostream>
#include <set>
#include <string>
#include <vector>

namespace osa::news {

struct FeedOptions {
  std::string since;                   // --since text ("" = not given)
  std::string hours;                   // --hours text ("" = not given; 24)
  std::string symbols, apis, kinds;    // comma lists
  std::string cursor;                  // --cursor FILE ("" = none)
  std::string limit;                   // --limit N ("" = no limit)
  bool has_hours = false, has_limit = false;   // given at all (an empty value is then an invalid number, as the old OSA)
};

// Parse argv (after "feed") the way the old OSA's argparse does; false with the error text on a usage error
bool parse_feed_args(const std::vector<std::string> &args, FeedOptions &o, std::string &error);

// The items for `o` from the day files in items_dir (<day>.jsonl) at now (UTC seconds, fractional). Returns the exit
// code: 0, 1 (a write failed), 2 (a usage error; `error` holds the text)
int run_feed(const std::string &items_dir, const FeedOptions &o, double now, std::ostream &out, std::string &error);

// Python's datetime.fromisoformat for the forms the news stack writes (YYYY-MM-DD[(T| )HH:MM[:SS[.ffffff]]]
// [Z|+HH:MM|-HH:MM]; no zone = UTC), as UTC seconds; false when not such a time
bool parse_iso_utc(const std::string &text, double &out);

}  // namespace osa::news

#endif
