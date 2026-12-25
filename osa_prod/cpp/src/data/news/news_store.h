// SPDX-License-Identifier: GPL-3.0-or-later
// news_store.h: the news store of osa_prod: one append-only JSON-lines file per US Eastern day of the item's time,
// $OSA_PROD_DATA/news/items/<YYYY-MM-DD>.jsonl, in the old OSA's store line format (news_item.h; the last line of an id is
// the item, as the old OSA's readers and OOA's feed expect).
//
// Dedupe: an item is new unless its id (the headline hash: normalized title + day, the old OSA's id) or its source id
// (the source's own article id: <api> + a JSON API id, RSS guid, EDGAR accession) is already known for the day.
// A known item from a second source, or with a new symbol, is merged and its merged line appended; an item that
// changes nothing writes nothing. The source ids are kept next to the day file in <day>.sid ("api<TAB>source
// id<TAB>item id" lines; the store line format has no field for them). Both indexes are built from the files
// themselves (on the first add of a process, then from whatever other writers appended since), under the day
// file's exclusive flock (json_io locked_read_append), so two writers never add the same item twice. URLs are not
// a dedupe key: the old OSA's 12/11 day has distinct stories sharing one URL (a news index page), merging them by URL
// lost 188 items in the coverage replay.
//
// Never lost on a crash: each add appends its lines and fsyncs before the lock is released. A torn last line (a
// crash mid-write) is skipped by every reader and closed with a newline by the next append, never glued to it.
#ifndef OSA_NEWS_STORE_H
#define OSA_NEWS_STORE_H

#include <map>
#include <set>
#include <string>
#include <vector>

#include "json_io.h"
#include "news_item.h"

namespace osa::news {

struct AddStats {
  bool ok = true;
  std::string error;           // a day file that could not be written (its items are not in written)
  int new_items = 0, merged = 0, duplicates = 0, sid_duplicates = 0, too_old = 0;
  std::vector<Item> written;   // the new and merged items as written
};

class Store {
public:
  // keep_days: an item whose day is older than this (from now) is not stored (google returns a week back)
  explicit Store(const std::string &prod_data, int keep_days = 8);
  AddStats add(const std::vector<Item> &items, Ts now);
  std::string day_path(const std::string &day) const;
  // the items of a day file: each id's last line, in the order the ids first appear; bad: lines that are not items
  std::vector<Item> day_items(const std::string &day, int *bad = nullptr) const;
  std::string dir() const { return dir_; }
  // Removes the day files (<day>.jsonl, <day>.sid, <day>.jsonl.lock) whose day is more than retain_days before now's US
  // Eastern day (the old OSA kept 90 days of its store; A115). Returns the days removed.
  static int prune(const std::string &prod_data, Ts now, int retain_days = kRetainDays);
  static constexpr int kRetainDays = 90;

private:
  struct DayIndex {
    FileMark mark, sid_mark;
    std::map<std::string, Item> by_id;
    std::map<std::string, std::string> by_sid;   // api + "\t" + source id -> item id
  };
  void index_lines(DayIndex &d, const std::string &text, bool reset);
  void index_sids(DayIndex &d, const std::string &text, bool reset);
  std::string dir_;
  int keep_days_;
  std::map<std::string, DayIndex> days_;
};

}  // namespace osa::news

#endif
