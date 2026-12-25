// SPDX-License-Identifier: GPL-3.0-or-later
// level2_book.h - the Level 2 readings for trading (docs/level2.md). The depth job (osa broker depth-shadow,
// brokerapi/api_depth.h) writes one line of derived numbers per book read to $OSA_PROD_DATA/var/level2/<day>.jsonl
// ({t, time, symbol, book, ratio, near_ratio, spread_pct, full_book, imbalance, spread, wall_above, wall_below}; no
// price, size, level or count of the book: the broker's terms). This reads them back: the newest read of a symbol at or
// before a time, missing when older than a maximum age.
#ifndef OSA_LEVEL2_BOOK_H
#define OSA_LEVEL2_BOOK_H

#include <map>
#include <string>
#include <vector>

#include "session.h"

namespace osa {

std::string level2_day_path(const std::string &prod_data, const cal::Date &day);   // var/level2/<YYYY-MM-DD>.jsonl

// 12/24: the wanted list. An entry a core refused for "no fresh book" puts its symbol in
// $OSA_PROD_DATA/var/level2/wanted_<YYYY-MM-DD>.json ({"schema": "level2_wanted/1", "symbols": {SYM: last epoch}}); the
// depth job reads the symbols wanted in the last kLevel2WantedKeepSec right after the held ones, inside its rate window
// and max_symbols. OFF unless the depth job's setting wanted_list is true (docs/level2.md; shipped false): each depth
// run sets or removes var/level2/wanted_list.on from it, and the cores write only while that flag is there, so the
// setting lives in one place. Off: nothing is read, and nothing is written once a depth run has seen it off.
constexpr int kLevel2WantedKeepSec = 900;
std::string level2_wanted_path(const std::string &prod_data, const cal::Date &day);
std::string level2_wanted_flag_path(const std::string &prod_data);   // var/level2/wanted_list.on
bool level2_wanted_on(const std::string &prod_data);                  // the flag is there
bool level2_want(const std::string &prod_data, const cal::Date &day, const std::string &symbol, Ts now);
std::vector<std::string> level2_wanted(const std::string &prod_data, const cal::Date &day, Ts now);   // newest first

// One day's file, read as it grows (only the new lines each time). latest(): the newest read at or before `now`
// (never a read from after it); missing ("no book read", "stale: N s old", "no level 2 book") otherwise
class Level2File {
public:
  explicit Level2File(std::string path = "") : path_(std::move(path)) {}
  void set_path(const std::string &p);
  const std::string &path() const { return path_; }
  BookRead latest(const std::string &symbol, Ts now, int max_age_sec);

private:
  void refresh();
  std::string path_;
  long long offset_ = 0;
  std::string partial_;
  std::map<std::string, std::vector<BookRead>> reads_;   // by symbol, in file order (time order)
};

// The manager's source for a core (session.h Level2Source): the day's file, every answer kept in the core's
// inputs.jsonl ({"type": "level2", "symbol", "now", "max_age_sec", "book"}) so a restart's replay answers the same
class FileLevel2Source : public Level2Source {
public:
  FileLevel2Source(std::string prod_data, const cal::Date &day, std::string record = "");
  BookRead get(const std::string &symbol, Ts now, int max_age_sec) override;
  void want(const std::string &symbol, Ts now) override;   // the wanted list, when level2_wanted_on (read each time)

private:
  Level2File file_;
  std::string record_;
  std::map<std::string, BookRead> seen_;   // symbol|now|max_age -> the answer
  std::string prod_data_;
  cal::Date day_{};
  std::map<std::string, Ts> wanted_;       // symbol -> the minute last written (once a minute at most)
};

// Fixed answers (tests): symbol -> read; any other symbol is missing
class FixedLevel2Source : public Level2Source {
public:
  explicit FixedLevel2Source(std::map<std::string, BookRead> m = {}) : m_(std::move(m)) {}
  BookRead get(const std::string &symbol, Ts, int) override;
  std::map<std::string, BookRead> m_;
};

// The labels a later pass adds (osa level2 label --day D, docs/level2.md): each read of the day with the price of
// the minute it was read and 30 and 60 minutes later, from the old OSA's own 1 minute bar feed
// (<osa_data>/market/feed/<day>/bars.jsonl, never the book), so thresholds can be fit from the data. Written to
// var/level2/<day>.labeled.jsonl (replaced whole). px: the close of the last whole minute at or before the read;
// px_30 / px_60: the close of the last whole minute at or before 30 / 60 minutes later (none when that bar is more
// than 10 minutes short of it); ret_30 / ret_60 in percent. Returns the lines written, -1 (why) when nothing could be
struct Level2LabelStats {
  int reads = 0, labeled = 0, with_30 = 0, with_60 = 0;
};
int level2_label_day(const std::string &prod_data, const std::string &osa_data, const cal::Date &day, Level2LabelStats &st,
                     std::string &why);
std::string level2_labeled_path(const std::string &prod_data, const cal::Date &day);

}  // namespace osa

#endif
