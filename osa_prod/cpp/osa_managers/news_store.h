/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// news_store.h - the news database writer (port of python/osa_news/osa_news/store.py): store/YYYY-MM-DD/news.jsonl
// (append only, the last line of an id is the item), by_symbol/<SYM>.json, store/last_write and store/.lock (flock,
// shared with SIP's direct fetch and the CLI). The same bytes as the Python Store.add.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#pragma once

#include <functional>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include "news_items.h"

// 11/23/2026 DESIGN: the merge churn of the day files (the owner chose option a: merge_batch_sec below).
// Measured read-only on the live store: 2026-11-20 holds 89401 lines (109.9 MB) for 5740 ids, and its final items
// alone are 4.7 MB. 78880 lines (102.1 MB) are merges that changed only symbols / subjects / symbol_ratings, 72297
// of them from nasdaq. 593 items with 20 or more symbols make 78607 of the lines. The worst is a market wrap
// ("Stock Indices Plunge Amid Broad Market Weakness": 681 lines, 679 symbols, subjects []): nasdaq's per-symbol
// query returns the same market-wide story for every symbol it is asked about, so each poll adds a few symbols and
// every add appends the whole item again. The Python Store.add (the reference) does the same, line for line.
// The readers do not all agree on what a line means:
//   - Store._day / Store::day, reader.news_for and by_symbol: the last line of an id is the item.
//   - osa_ingest: every line is a KIND_NEWS_ITEM record ("a later line of the same id = its newer version").
//   - osa_news_db: a symbol-only line updates the item's mentions in place, and a new API or rating makes an
//     ItemVersion. Every record keeps src / src_off, the line's byte offset in the day file.
//   - followers keep (inode, offset) and read a replaced or shorter file from its start.
// So a compaction (rewrite a day file to one line per id) or a delta line format would change what osa_ingest and
// osa_news_db hold (fewer records, src_off pointing at other bytes, a re-read of a replaced file), not only the
// bytes. The final items would stay the same, but their records would not. This cannot be shown equal on a copy,
// so it is not done here.
// The options, smallest first:
//   a. merge-only coalescing: a merge that changes only symbols / subjects / symbol_ratings is kept in memory
//      (in pending, by id) and written at most once per N minutes per id, and at stop. The final item is the same,
//      with fewer osa_ingest records (osa_news_db makes none for them). Readers see the older symbol list for up
//      to N minutes. Both stores need it, plus a parity test.
//   b. no market-wide stories from per-symbol queries: a nasdaq item that already names more than K symbols with
//      subjects [] is not merged with another symbol. This changes the final items (smaller symbol lists), which
//      is right for by_symbol and the hot list, but it is a data change the owner has to decide on.
//   c. close-of-day compaction of a finished day (no follower writes it any more) to one line per id, after
//      osa_ingest and osa_news_db have both read it to its end. The history stays in their databases.

namespace osan {

std::string data_dir_default();                 // paths.data_dir()
std::string news_root(const std::string &data);  // <data>/news
std::string news_tree(const std::string &news_dir, const std::string &name);   // paths.news_tree
std::string safe_symbol(const std::string &symbol);                            // store._safe

// 11/23/2026: all of data to fd (a pipe to a child: the news manager's hot list worker) without ever blocking more
// than 1 s at a time: fd is made non-blocking, beat() runs about every second while the child does not read, and
// after timeout_sec it gives up (false, error set). A plain write() of a big request (a poll's 1000 changed items)
// to a child that was not reading blocked the manager's loop, so its heartbeat, with no limit.
bool write_all_beating(int fd, const std::string &data, double timeout_sec, const std::function<void()> &beat,
                       std::string &error);

struct AddStats {
  int new_items = 0, merged = 0, too_old = 0;
  std::set<std::string> symbols;
  std::vector<ojson> items;                   // the new and changed items as stored
};

class Store {
 public:
  Store(const std::string &news_root, int keep_days = 90, int max_per_symbol = 400);
  AddStats add(std::vector<ojson> items);
  ojson stats();                              // days, first_day, last_day, today_items, symbols, last_write
  // store.rebuild (osa_news.sh rebuild, the recovery tool): every by_symbol file written again from the day files of
  // the last keep_days days (under the store lock); {"items": items read, "symbols": index files written}
  ojson rebuild();
  std::optional<double> last_write();
  int keep_days, max_per_symbol;
  // 12/04/2026 (disk): items naming more than index_max_symbols symbols go only under their subjects in by_symbol
  // (index_symbols()); 0 (the default) files every item under every symbol, as before. index_written / index_skipped
  // count the by_symbol files written and the ones left alone because their items did not change
  int index_max_symbols = 0;
  unsigned long index_written = 0, index_skipped = 0;
  std::vector<std::string> index_symbols(const ojson &item) const;
  // 11/23/2026 (the news manager's hangs): called again and again while add() and rebuild() work, about every
  // 0.2 s while they wait for store/.lock (held by another writer: SIP's direct fetch, the CLI, a rebuild), every
  // 2000 lines of a day file read, every 25 items and for each by_symbol file written. The news manager beats its
  // heartbeat there: one add of a big poll (nasdaq: 2000 items, ~1000 merged, over day files of 100+ MB) took
  // minutes on a loaded box with no beat, and the supervisor killed the manager as hung (no heartbeat for 180 s).
  // Empty (SIP's direct fetch, the CLI): the lock is waited for in one blocking flock, as before.
  std::function<void()> progress;
  // 11/23/2026 (the day files' merge churn, option a of the design note above; store.py merge_batch_sec): with
  // merge_batch_sec > 0 a merge that changes only symbols / subjects / symbol_ratings is held in memory and
  // written at most once per merge_batch_sec per id (flush), or at once with the next merge of that id that
  // changes anything else (its line carries the held symbols). 0 (the default; SIP's direct fetch, the CLI):
  // every merge is written at once, as before. Readers of the files see a held symbol up to merge_batch_sec late;
  // a crash loses at most merge_batch_sec of symbol additions. add() writes the due ones at its end.
  double merge_batch_sec = 0;
  // the held merges whose time is up (all of them with force: a stop, a day rollover, a rebuild): the lines written
  int flush(bool force = false);
  size_t held_count() const { return held_.size(); }
  std::string root, store_dir, index_dir;
 private:
  void tick() { if (progress) progress(); }
  // A day's file as read so far: for each id the place of its last line (the item is that line, parsed when an add
  // needs it), not the parsed item. Measured on the live store (11/10, 91 days, 151k ids, 632 MB of lines): the
  // parsed items held 531 MB RSS, the places 40 MB (the file is read in 8 MB pieces, so no 100 MB buffer either).
  // The line is what this store (or another writer) appended, so the item read back is the item the Python Store
  // keeps in memory (json.loads of its own json.dumps); an add's own items not yet written are looked up first.
  struct Loc { long off = 0; long len = 0; };
  struct Day { long size = 0; std::map<std::string, Loc> items; };
  Day &day(const std::string &d);
  std::optional<ojson> item_at(const std::string &d, const Loc &loc);   // the line at loc, parsed
  std::string day_path(const std::string &d) const;
  void index(const std::vector<ojson> &items);
  struct Held { std::string day; ojson item, base; bool has_base = false; double since = 0; };
  std::map<std::string, Held> held_;
  std::vector<std::string> held_order_;     // first held first (the Python dict's order)
  std::optional<ojson> current(const std::string &id, const std::optional<ojson> &stored);
  void drop_held(const std::string &id);
  int flush_locked(double now, bool force);
  void write_lines(const std::vector<std::string> &day_order, std::map<std::string, std::vector<ojson>> &lines,
                   const std::vector<ojson> &changed);
  std::map<std::string, Day> days_;
  long lines_read_ = 0;
  Companies companies_;
};

}  // namespace osan
