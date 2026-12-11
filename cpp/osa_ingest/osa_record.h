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

// ----------------------------------------------------------- //
// osa_record.h: the OSA realtime object database record schema
// (phase 2 of the OSA monitor plan; news is the first kind).
//
// One writer per node (osa_ingest) appends records to a day's
// $OSAvar/osa_monitor/realtime/YYYY-MM-DD/events.gxd (DataReel 7
// gxDatabase, 64-bit) and keys to five B-tree indexes there
// (by_time, by_ticker, by_rating, by_source, by_id .btx). Readers
// read up to the committed point in commit.bin (a seqlock), so
// they never see a half-written record or key.
//
// A record: the 64-byte RecordHeader, then the raw source line
// (UTF-8 JSON, no newline). The source JSONL files stay the raw
// record: osa_ingest --rebuild DAY makes a day again from them.
// ----------------------------------------------------------- //
#ifndef OSA_RECORD_H
#define OSA_RECORD_H

#include <cstddef>
#include <cstdint>
#include <cstring>

namespace osadb {

const uint32_t RECORD_MAGIC = 0x5241534F;   // 'OSAR'
const uint32_t COMMIT_MAGIC = 0x4D43534F;   // 'OSCM'
const uint16_t SCHEMA_VERSION = 1;

// The kinds of the realtime database (osa_ingest; the learn and pattern databases number their own kinds in their own
// files). Reserved: 1-9 news, 10 trader ledger, 11 trader manager events, 12 the Alpaca gainers scan, 13 SIP manager
// runs, 14 regression corrections, 15 session scores (pick replay), 16 core compare, 17 SIP list rows, 18 the Alpaca losers
// scan, 19 the loss review, 20-39 open_crypto (OCA), 40+ free.
// Kind numbers are never reused for something else.
enum Kind : uint16_t {
  KIND_NEWS_ITEM = 1,     // news/store/<day>/news.jsonl: one item (a later line of the same id = its newer version)
  KIND_HOT_ENTRY = 2,     // news/hot/events.jsonl 'hot': an item put on the hot list
  KIND_HOT_EVENT = 3,     // news/hot/events.jsonl checked / ordered / requeued / ...
  // Snapshots (osa_ingest): the whole file, compact JSON, written when its content changes (readers that do not
  // know a kind skip it). The day's last one of a kind is the state at that time.
  KIND_HOT_STATE = 4,     // news/hot/hot_list.json: the hot list (carried, queued and checked items)
  KIND_NEWS_STATUS = 5,   // <var>/osa_news_manager/state.json: the news manager's status
  KIND_RUNNERS = 6,       // news/hot/runners.json: the runner detector's list
  KIND_TRADE_EVENT = 10,  // a trader ledger line (trading/<api>/<mode>/<day>.jsonl, the night ledger, the dev cores'):
                          // placed / status / refused / cancel / entry_broken / flattened / cash / goal ...; by_source
                          // keys: the account (paper, live, paper-night, core:<name>) and ev:<event>
  KIND_TRADER_MANAGER = 11,   // reserved: trader manager events (not written yet). Days before the ingest-review install
                              // hold kind 11 records that are pick replays (by_source 'snapshot:replay'): read them as 15.
  KIND_SCAN_GAINERS = 12,     // snapshot: screeners/sip/gainers/alpaca_gainers.json (the Alpaca SIP gainers scan's top
                              // movers; cockpit-scan, written since 2026-11-02)
  KIND_SIP_MANAGER_RUN = 13,  // reserved
  KIND_REGRESSION = 14,       // reserved
  KIND_PICK_REPLAY = 15,  // snapshot: screeners/sip/validation/sip_session_scores.json (each session list replayed)
  KIND_CORE_COMPARE = 16,     // reserved
  KIND_SIP_LIST_ROW = 17,     // reserved (was proposed as 12, which the gainers scan already writes)
  KIND_SCAN_LOSERS = 18,      // snapshot: screeners/sip/losers/alpaca_losers_<session>.json (the Alpaca SIP scan's biggest
                              // losers of a session: rank, move, price, $ volume, toxicity; by_source losers:<session>)
  KIND_LOSS_REVIEW = 19,      // journal/losses/<day>.jsonl (osa_sip loss_review.py): one losing round trip a line, a later
                              // line of the same "id" its newer version; by_ticker the ticker, by_source loss:<account>
  KIND_HOT_DELTA = 20         // 12/09/2026: news/hot/hot_list.json, only what changed since the record before it (a whole
                              // KIND_HOT_STATE or another delta): osa_hot_delta.h; by_source snapshot:hot_delta
};

const uint16_t KIND_PICK_REPLAY_V1 = 11;    // the pick replay's number before 2026-11-03 (see KIND_TRADER_MANAGER)

enum Flags : uint8_t {
  FLAG_HOT = 1, FLAG_HALT = 2, FLAG_FILING = 4, FLAG_HAS_SUBJECTS = 8, FLAG_QUEUED = 16
};

#pragma pack(push, 1)
struct RecordHeader {             // 64 bytes, little endian
  uint32_t magic;                 // RECORD_MAGIC
  uint16_t version;               // SCHEMA_VERSION
  uint16_t kind;                  // Kind
  int64_t event_us;               // the event time, UTC microseconds (a news item: when it was published)
  int64_t seen_us;                // when its source wrote it (or when osa_ingest read it)
  uint64_t seq;                   // the day's record sequence, from 1
  uint64_t src_off;               // byte offset of the line in its source file
  uint16_t src_file;              // the source's index in sources.json
  int8_t rating;                  // -3 dumped .. +3 explode, 0 none
  uint8_t flags;                  // Flags
  uint8_t n_symbols;
  uint8_t node;                   // byte 45: the writing node (osa_ingest: $OSA_NODE_ID, else from the host
                                  // name, 1-255); 0 = not recorded (before 2026-11-03, or the SQLite backend)
  uint16_t pad2;
  uint64_t id64;                  // the item id (16 hex digits)
  uint32_t crc32;                 // of the payload
  uint32_t payload_len;
};

// One key layout for every index: a 16-byte prefix compared as bytes, then the event time, then the sequence.
// by_time: prefix zero, every record.
// by_ticker: the ticker (at most 12 bytes; a longer one makes no key and is logged, never truncated) + 4 zero.
// by_rating: rating + 128 in byte 0; only records with a news rating (news items, hot entries and events).
// by_source: 16 bytes, one namespace per kind - a news item its api names (finviz, nasdaq ...), a hot event
//   hot:<event>, a snapshot snapshot:<name>, a trader ledger line its account (paper, live, paper-night,
//   core:<name>) and ev:<event>.
// by_id: the id64 big endian (so the bytes sort as the number), event_us 0.
struct KeyData {                  // 48 bytes
  uint8_t prefix[16];
  int64_t event_us;
  uint64_t seq;
  int64_t fau;                    // the record's address in events.gxd (not compared)
  uint8_t subject;                // by_ticker: 1 = the item is ABOUT the ticker, 0 = only mentions it
  uint8_t pad[7];
};

struct CommitBlock {              // commit.bin (4096 bytes mapped; this struct at its start)
  uint32_t magic;                 // COMMIT_MAGIC
  uint32_t version;
  volatile uint64_t generation;   // odd while the writer updates the files, even when they are consistent
  uint64_t records;               // committed records
  uint64_t last_seq;
  int64_t gxd_eof;                // events.gxd end of file at the commit
  int64_t heartbeat_us;           // the writer's last commit or idle beat
  int32_t writer_pid;
  char day[12];                   // YYYY-MM-DD
};
#pragma pack(pop)

static_assert(sizeof(RecordHeader) == 64, "RecordHeader must be 64 bytes");
static_assert(offsetof(RecordHeader, node) == 45, "the node id is byte 45");
static_assert(sizeof(KeyData) == 48, "KeyData must be 48 bytes");

inline int8_t rating_score(const char *r) {
  if(!r) return 0;
  if(!strcmp(r, "explode")) return 3;
  if(!strcmp(r, "up_lot")) return 2;
  if(!strcmp(r, "up_little")) return 1;
  if(!strcmp(r, "down_little")) return -1;
  if(!strcmp(r, "down_lot")) return -2;
  if(!strcmp(r, "dumped")) return -3;
  return 0;
}

inline const char *rating_name(int r) {
  switch(r) {
    case 3: return "explode"; case 2: return "up_lot"; case 1: return "up_little";
    case -1: return "down_little"; case -2: return "down_lot"; case -3: return "dumped";
  }
  return "";
}

} // namespace osadb

#endif
