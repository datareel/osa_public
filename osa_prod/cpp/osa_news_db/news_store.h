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
// news_store.h: one day of the news object database
// (docs/design/osa_news_oodb.md, FORMAT.md), <root>/YYYY/MM/DD/:
//
//   objects.gxd     the day's POD data file (DataReel 7 gxDatabase):
//                   the persistent objects (news_objects.h), each a
//                   gxObjectHeader (class id, object id = sequence),
//                   its NewsLinks (the tree, the body's CRC, length
//                   and reserved capacity), then the typed body. The
//                   file's static area holds the DayHead.
//   by_event.btx    POD index 0: event id (FNV-64) -> object
//   by_symbol.btx   POD index 1: ticker -> its mentions / hot entries /
//                   runners / checks
//   by_hotkey.btx   POD index 2: hot key (<id16>:<TICKER>) -> HotEntry
//   commit.bin      the seqlock commit block (NewsCommit) the readers
//                   check: a mirror of the DayHead, moved after each
//                   journal commit
//   news.jnl        the write-ahead journal (gxdJournal: the data file
//                   and the three index files; one batch = one
//                   transaction; replayed at the next open)
//
// Objects persist through gxPersistent: Write allocates the object in
// the POD data file, Read reads it by address, Find looks its event id
// up in index 0. The objects form a tree walked through their links:
// each holds its parent, its first and last child and its next sibling.
// A child is linked by writing the 8-byte link fields of its parent
// and of the previous last child in place (the body and its CRC are
// untouched). Objects with a capacity (NewsDay, NewsSession, HotEntry,
// Runner) reserve body space so they are rewritten in place.
//
// The DayHead (objects, last sequence, root, sessions) is written in
// the same journal transaction as the batch, so after a replay it is
// what the files hold; the writer's open reconciles commit.bin from it
// (a crash between the journal commit and the commit block move left
// commit.bin behind: its sequence would be used again).
//
// Seqlock (the ingest-review rule): a batch makes the commit block's
// generation odd before its first write and keeps it odd through every
// object write, link update and B-tree insert (node splits included);
// commit() makes it even. A reader skips an odd generation and reads
// again when the generation changed during its walk. Header only.
// ----------------------------------------------------------- //
#ifndef OSA_NEWS_STORE_H
#define OSA_NEWS_STORE_H

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstddef>
#include <cstring>
#include <filesystem>
#include <functional>
#include <iostream>
#include <stdexcept>
#include <memory>
#include <set>
#include <string>
#include <vector>

#include "gxbtree.h"
#include "gxcrc32.h"
#include "gxdbase.h"
#include "gxdjrnl.h"
#include "gpersist.h"
#include "pod.h"
#include "osa_event_id.h"
#include "osa_platform.h"
#include "osa_repl_copy.h"        // 11/10/2026: writers refuse a gxrepl copy that is not whole
#include "osa_record.h"           // KeyData: the old 48-byte index key (LegacyIxKey, learn_store.h / forecast_store.h)
#include "osa_std_key.h"          // the STANDARD index key (11/20/2026): every news / news learning index
#include "news_objects.h"
#ifdef OSA_NEWS_VECTORS
#include "gxvindex.h"                  // DataReel 7.4: the story vectors (news-vectors, scratch builds only for now)
#include "news_vector_spec.h"
#endif

namespace newsdb {

const uint32_t NEWS_COMMIT_MAGIC = 0x434E534F;   // 'OSNC'
// 11/20/2026 (the OCA change applied to OSA): version 2 = the indexes hold the STANDARD key (osa_std_key.h: 40 key
// bytes compared as bytes, big endian time and seq, + the object's address as the 8-byte value), the same file
// DataReel 7.5's Python datareel.BTree(path, 40) writes and reads. Version 1 = the old osadb::KeyData compare: a day
// of version 1 is REFUSED by every open (reader and writer) and rebuilt from its export (--import) or its JSONL
// (--backfill), never read with the new key.
const uint32_t NEWS_DB_VERSION = 2;
const uint32_t NEWS_DB_VERSION_OLD_KEY = 1;
static_assert(NEWS_DB_VERSION == osakey::STD_KEY_VERSION, "the news store's version is the standard key's");
const size_t SYMBOL_KEY_MAX = 16;          // a longer ticker gets no finder key (logged once, never truncated)

const uint32_t LINKS_MAGIC = 0x4F4E534F;    // 'OSNO'
const uint32_t HEAD_MAGIC = 0x484E534F;     // 'OSNH'

#pragma pack(push, 1)
// After each object's gxObjectHeader: the tree and the body's check
struct NewsLinks {                // 56 bytes, little endian
  uint32_t magic;                 // LINKS_MAGIC
  uint16_t version;               // BODY_VERSION
  uint8_t node;                   // the writing node
  uint8_t flags;                  // LINKS_OVERFLOW: the body is in an overflow block (11/23/2026; was pad, always 0)
  uint32_t crc32;                 // of the body
  uint32_t body_len;
  uint32_t body_cap;              // the space reserved for the body (>= body_len)
  uint32_t pad2;
  int64_t parent, next, first_child, last_child;   // the tree (addresses in this day's objects.gxd)
};

// The data file's static area: what the committed batches hold (journaled with them)
struct DayHead {
  uint32_t magic;                 // HEAD_MAGIC
  uint32_t version;
  uint64_t objects, last_seq;
  int64_t root, sessions[5];
  char day[12];
};

struct NewsCommit {               // commit.bin (4096 bytes mapped; this struct at its start)
  uint32_t magic;                 // NEWS_COMMIT_MAGIC
  uint32_t version;
  volatile uint64_t generation;   // odd while the writer changes the files, even when they are consistent
  uint64_t objects;               // committed objects
  uint64_t last_seq;
  int64_t gxd_eof;
  int64_t heartbeat_us;
  int32_t writer_pid;
  char day[12];
  int64_t root;                   // the NewsDay
  int64_t sessions[5];            // closed, pre, regular, post, evening
};
#pragma pack(pop)

// 11/23/2026: an object whose body outgrew its reserved capacity (a NewsItem whose store line kept naming symbols)
// keeps its address, its header, its links and every index entry and reference; only its body moves to an overflow
// block (DataReel's own Alloc in the same data file, journaled with the batch). NewsLinks.flags has LINKS_OVERFLOW
// and the body in place is a stub: u16 body version, the event id (u32 length + bytes, so a reader of the event id
// at the body's start still finds it), the i64 address of the overflow block. The overflow block: an OverflowHead,
// zeros up to OVERFLOW_HEAD bytes (no record walker, e.g. the .vix rebuild's member at offset 74, finds a member
// there), then the body and its zero padding up to the block's own capacity. A body that outgrows its overflow
// block moves to a new one; the old one is deleted (the data file's free list).
const uint8_t LINKS_OVERFLOW = 0x01;
const uint32_t OVERFLOW_MAGIC = 0x564E534F;  // 'OSNV'
#pragma pack(push, 1)
struct OverflowHead {             // 32 bytes, little endian, at the overflow block's start
  uint32_t magic;                 // OVERFLOW_MAGIC
  uint16_t version;               // the body version
  uint16_t pad;
  uint32_t crc32;                 // of the body
  uint32_t body_len;
  uint32_t body_cap;              // the body space of this block (>= body_len)
  uint32_t pad2;
  int64_t owner;                  // the object's address (its gxObjectHeader)
};
#pragma pack(pop)
const int64_t OVERFLOW_HEAD = 128;           // the body's offset in an overflow block
static_assert(sizeof(OverflowHead) == 32, "OverflowHead must be 32 bytes");
static_assert(sizeof(NewsLinks) == 56, "NewsLinks must be 56 bytes");
const int64_t OBJ_HEAD = (int64_t)sizeof(datareel::gxObjectHeader);
const int64_t OFF_NEXT = OBJ_HEAD + offsetof(NewsLinks, next);
const int64_t OFF_FIRST = OBJ_HEAD + offsetof(NewsLinks, first_child);
const int64_t OFF_LAST = OBJ_HEAD + offsetof(NewsLinks, last_child);
const datareel::FAU_t STATIC_SIZE = 512;   // the DayHead's static area

static const char *SESSION_KINDS[5] = {"closed", "pre", "regular", "post", "evening"};
inline int session_index(const std::string &k) {
  for(int i = 0; i < 5; i++) if(k == SESSION_KINDS[i]) return i;
  return -1;
}

inline int64_t now_us() {
  return std::chrono::duration_cast<std::chrono::microseconds>(
           std::chrono::system_clock::now().time_since_epoch()).count();
}

// The news store's index key: the standard key (osa_std_key.h), by_event / by_hotkey with time 0 and subject 0,
// by_symbol with the object's time and its class id as the subject
using NewsKey = osakey::Key;

inline void id_prefix(osakey::StdKey &k, uint64_t id) {
  unsigned char p[16];
  memset(p, 0, sizeof(p));
  osakey::put_be64(p, id);
  osakey::set_prefix(k, p, sizeof(p));
}

inline bool symbol_prefix(osakey::StdKey &k, const std::string &t) {
  osakey::set_prefix(k, "", 0);
  if(t.empty() || t.size() > SYMBOL_KEY_MAX) return false;
  osakey::set_prefix(k, t);
  return true;
}

// The first key of a prefix (a range walk's start): the prefix, then the lowest time, seq, subject and address
inline osakey::StdKey low_of(const osakey::StdKey &k) { return osakey::low(osakey::prefix_of(k), 16); }

// ---- the OLD key (version 1), kept only for learn_store.h and forecast_store.h, which include this header and move
// to the standard key on their own branch: no news or news learning index uses it ----
class LegacyIxKey : public datareel::DatabaseKeyB {
public:
  LegacyIxKey() : datareel::DatabaseKeyB(&d) { memset(&d, 0, sizeof(d)); }
  explicit LegacyIxKey(const osadb::KeyData &k) : datareel::DatabaseKeyB(&d) { d = k; }
  size_t KeySize() override { return sizeof(d); }
  int CompareKey(const datareel::DatabaseKeyB &key) const override {
    const osadb::KeyData *o = (const osadb::KeyData *)key.db_key;
    int c = memcmp(d.prefix, o->prefix, sizeof(d.prefix));
    if(c) return c < 0 ? -1 : 1;
    if(d.event_us != o->event_us) return d.event_us < o->event_us ? -1 : 1;
    if(d.seq != o->seq) return d.seq < o->seq ? -1 : 1;
    return 0;
  }
  int operator==(const datareel::DatabaseKeyB &key) const { return CompareKey(key) == 0; }
  int operator>(const datareel::DatabaseKeyB &key) const { return CompareKey(key) > 0; }
  osadb::KeyData d;
};
using IxKey = LegacyIxKey;          // the old name (learn_store.h, forecast_store.h: `using newsdb::IxKey`)

inline void id_prefix(osadb::KeyData &k, uint64_t id) {
  memset(k.prefix, 0, sizeof(k.prefix));
  for(int b = 0; b < 8; b++) k.prefix[b] = (uint8_t)(id >> (56 - 8 * b));
}

inline bool symbol_prefix(osadb::KeyData &k, const std::string &t) {
  memset(k.prefix, 0, sizeof(k.prefix));
  if(t.empty() || t.size() > SYMBOL_KEY_MAX) return false;
  memcpy(k.prefix, t.data(), t.size());
  return true;
}

inline bool key_symbol(const std::string &t) {
  if(t.size() <= SYMBOL_KEY_MAX) return true;
  static std::set<std::string> told;
  if(told.insert(t).second)
    std::cerr << "osa_news_db: ticker '" << t << "' is over " << SYMBOL_KEY_MAX << " characters: no finder key\n";
  return false;
}

// The day folder of a date under a database root: <root>/YYYY/MM/DD
inline std::string day_dir(const std::string &root, const std::string &day) {
  return root + "/" + day.substr(0, 4) + "/" + day.substr(5, 2) + "/" + day.substr(8, 2);
}

enum { IX_EVENT, IX_SYMBOL, IX_HOTKEY, IX_N };
static const char *INDEX_NAMES[IX_N] = {"by_event", "by_symbol", "by_hotkey"};
const datareel::BtreeNodeOrder_t ORDER = 64;

// ----------------------------------------------------------- //
// The persistent object functions (gxPersistent, news_objects.h)
// ----------------------------------------------------------- //
// The overflow block named by an overflow stub (u16 version, u32 length + event id, i64 address), 0 when it is not one
inline int64_t overflow_address(const std::string &stub) {
  uint32_t n = 0;
  int64_t ov = 0;
  if(stub.size() < 6) return 0;
  memcpy(&n, stub.data() + 2, 4);
  if((size_t)n + 6 + 8 != stub.size()) return 0;
  memcpy(&ov, stub.data() + 6 + n, 8);
  return ov > 0 ? ov : 0;
}

inline std::string overflow_stub(Object &o, int64_t ov) {
  uint16_t ver = o.version();
  uint32_t n = (uint32_t)o.event_id.size();
  std::string s((const char *)&ver, 2);
  s.append((const char *)&n, 4);
  s += o.event_id;
  s.append((const char *)&ov, 8);
  return s;
}

// The body in the overflow block at ov of the object at owner (its head checked: magic, owner, length, CRC)
inline datareel::gxDatabaseError read_overflow(datareel::gxDatabase *f, int64_t ov, int64_t owner, std::string &body,
                                               OverflowHead *head = nullptr) {
  OverflowHead h;
  datareel::gxDatabaseError err = f->Read(&h, sizeof(h), (datareel::FAU_t)ov);
  if(err != datareel::gxDBASE_NO_ERROR) return err;
  if(h.magic != OVERFLOW_MAGIC || h.owner != owner || h.body_len > h.body_cap ||
     ov + OVERFLOW_HEAD + (int64_t)h.body_len > (int64_t)f->GetEOF())
    return datareel::gxDBASE_BAD_OBJECT_ADDRESS;
  body.assign(h.body_len, '\0');
  if(h.body_len && (err = f->Read(&body[0], h.body_len, (datareel::FAU_t)(ov + OVERFLOW_HEAD))) != datareel::gxDBASE_NO_ERROR)
    return err;
  if((uint32_t)datareel::calcCRC32(body.data(), (unsigned)body.size()) != h.crc32) return datareel::gxDBASE_CHECKSUM_ERROR;
  if(head) *head = h;
  return datareel::gxDBASE_NO_ERROR;
}

// The body written into an overflow block: a new one (ov 0: allocated with a quarter more than the body plus 512
// bytes, like a growing object's first write) or the one at ov (it must fit its capacity). The block's address, 0
// on failure
inline int64_t write_overflow(datareel::gxDatabase *f, int64_t ov, uint32_t cap, int64_t owner, uint16_t ver,
                              const std::string &body) {
  if(!ov) {
    cap = (uint32_t)((int64_t)body.size() * 5 / 4 + 512);
    ov = (int64_t)f->Alloc((__ULWORD__)(OVERFLOW_HEAD + cap));
    if(!ov) return 0;
  }
  if(body.size() > cap) return 0;
  OverflowHead h;
  memset(&h, 0, sizeof(h));
  h.magic = OVERFLOW_MAGIC; h.version = ver; h.owner = owner;
  h.crc32 = (uint32_t)datareel::calcCRC32(body.data(), (unsigned)body.size());
  h.body_len = (uint32_t)body.size(); h.body_cap = cap;
  std::string out((const char *)&h, sizeof(h));
  out.resize((size_t)OVERFLOW_HEAD, '\0');
  out += body;
  out.resize((size_t)OVERFLOW_HEAD + cap, '\0');
  return f->Write(out.data(), (__ULWORD__)out.size(), (datareel::FAU_t)ov) == datareel::gxDBASE_NO_ERROR ? ov : 0;
}

// The overflow writes so far (new blocks, a body moved to a bigger one included), for the writers' counts
inline uint64_t &overflow_moves() { static uint64_t n = 0; return n; }

inline __UWORD__ Object::ObjectLength() {
  return (__UWORD__)(sizeof(datareel::gxObjectHeader) + sizeof(NewsLinks) + body_cap);
}

inline datareel::gxDatabaseError Object::Write() {
  if(!pod || !pod->OpenDataFile()) return datareel::gxDBASE_NO_DATABASE_OPEN;
  datareel::gxDatabase *f = pod->OpenDataFile();
  std::string body = encode(*this);
  int64_t want = grows() ? (int64_t)body.size() * 5 / 4 + 512 : 0;
  body_cap = (uint32_t)std::max<int64_t>(std::max<int64_t>((int64_t)body.size(), capacity()), want);
  datareel::FAU_t at = f->Alloc(ObjectLength());
  if(!at) return f->GetDatabaseError() ? f->GetDatabaseError() : datareel::gxDBASE_MEM_ALLOC_ERROR;
  datareel::gxObjectHeader oh;
  oh.ClassID = (__LLWORD__)cls;
  oh.ObjectID = (__LLWORD__)seq;
  datareel::gxDatabaseError err = WriteObjectHeader(oh, at);
  if(err != datareel::gxDBASE_NO_ERROR) return err;
  NewsLinks l;
  memset(&l, 0, sizeof(l));
  l.magic = LINKS_MAGIC; l.version = version(); l.node = (uint8_t)node;
  l.crc32 = (uint32_t)datareel::calcCRC32(body.data(), (unsigned)body.size());
  l.body_len = (uint32_t)body.size(); l.body_cap = body_cap;
  l.parent = parent; l.next = next; l.first_child = first_child; l.last_child = last_child;
  std::string rest((const char *)&l, sizeof(l));
  rest += body;
  rest.resize(sizeof(l) + body_cap, '\0');
  err = f->Write(rest.data(), (__ULWORD__)rest.size(), at + OBJ_HEAD);     // after the header
  if(err != datareel::gxDBASE_NO_ERROR) return err;
  objectaddress = at;
  addr = at;
  return datareel::gxDBASE_NO_ERROR;
}

inline datareel::gxDatabaseError Object::Read(datareel::FAU object_address) {
  if(!pod || !pod->OpenDataFile()) return datareel::gxDBASE_NO_DATABASE_OPEN;
  datareel::gxDatabase *f = pod->OpenDataFile();
  datareel::FAU_t at = (datareel::FAU_t)object_address;
  datareel::gxObjectHeader oh;
  datareel::gxDatabaseError err = ReadObjectHeader(oh, at);
  if(err != datareel::gxDBASE_NO_ERROR) return err;
  if((__LLWORD__)oh.ClassID != (__LLWORD__)cls) return datareel::gxDBASE_BAD_CLASS_ID;
  NewsLinks l;
  if((err = f->Read(&l, sizeof(l), at + OBJ_HEAD)) != datareel::gxDBASE_NO_ERROR) return err;
  if(l.magic != LINKS_MAGIC || l.body_len > l.body_cap) return datareel::gxDBASE_BAD_OBJECT_ADDRESS;
  datareel::FAU_t eof = f->GetEOF();
  if(at + OBJ_HEAD + (datareel::FAU_t)sizeof(l) + (datareel::FAU_t)l.body_len > eof) return datareel::gxDBASE_BAD_OBJECT_ADDRESS;
  std::string body(l.body_len, '\0');
  if(l.body_len && (err = f->Read(&body[0], l.body_len, at + OBJ_HEAD + (datareel::FAU_t)sizeof(l))) != datareel::gxDBASE_NO_ERROR)
    return err;
  if((uint32_t)datareel::calcCRC32(body.data(), (unsigned)body.size()) != l.crc32) return datareel::gxDBASE_CHECKSUM_ERROR;
  if(l.flags & LINKS_OVERFLOW) {      // the body is in its overflow block (the stub names it)
    int64_t ov = overflow_address(body);
    if(!ov || (err = read_overflow(f, ov, at, body)) != datareel::gxDBASE_NO_ERROR)
      return ov ? err : datareel::gxDBASE_BAD_OBJECT_ADDRESS;
  }
  try { decode(*this, body); } catch(...) { return datareel::gxDBASE_BAD_OBJECT_ADDRESS; }
  seq = (uint64_t)(__LLWORD__)oh.ObjectID;
  addr = at; parent = l.parent; next = l.next; first_child = l.first_child; last_child = l.last_child;
  node = l.node; body_cap = l.body_cap;
  objectaddress = at;
  return datareel::gxDBASE_NO_ERROR;
}

// grow: a body that outgrew its capacity moves to an overflow block (the object keeps its address) instead of being
// refused
inline bool Object::Rewrite(bool quiet, bool grow) {
  if(!pod || !pod->OpenDataFile() || !addr) return false;
  datareel::gxDatabase *f = pod->OpenDataFile();
  NewsLinks l;
  if(f->Read(&l, sizeof(l), (datareel::FAU_t)addr + OBJ_HEAD) != datareel::gxDBASE_NO_ERROR || l.magic != LINKS_MAGIC)
    return false;
  std::string body = encode(*this);
  int64_t old_ov = 0;
  uint32_t old_cap = 0;
  if(l.flags & LINKS_OVERFLOW) {      // already in an overflow block: rewritten there while it fits
    std::string stub(l.body_len, '\0'), cur;
    OverflowHead h;
    if(l.body_len > l.body_cap || f->Read(&stub[0], l.body_len, (datareel::FAU_t)addr + OBJ_HEAD + sizeof(l)) != datareel::gxDBASE_NO_ERROR)
      return false;
    old_ov = overflow_address(stub);
    if(!old_ov || read_overflow(f, old_ov, addr, cur, &h) != datareel::gxDBASE_NO_ERROR) return false;
    old_cap = h.body_cap;
    if(body.size() <= old_cap) return write_overflow(f, old_ov, old_cap, addr, version(), body) != 0;
  } else if(body.size() <= l.body_cap) {
    l.crc32 = (uint32_t)datareel::calcCRC32(body.data(), (unsigned)body.size());
    l.body_len = (uint32_t)body.size();
    std::string rest((const char *)&l, sizeof(l));
    rest += body;
    rest.resize(sizeof(l) + l.body_cap, '\0');      // the links as read: a rewrite never moves the tree
    return f->Write(rest.data(), (__ULWORD__)rest.size(), (datareel::FAU_t)addr + OBJ_HEAD) == datareel::gxDBASE_NO_ERROR;
  }
  if(!grow) {
    if(!quiet)
      std::cerr << "osa_news_db: " << event_id << " outgrew its " << (old_ov ? old_cap : l.body_cap) << " bytes ("
                << body.size() << "): not rewritten\n";
    return false;
  }
  // the body moves to a new overflow block, then the stub in place names it (one journal transaction)
  int64_t ov = write_overflow(f, 0, 0, addr, version(), body);
  if(!ov) return false;
  std::string stub = overflow_stub(*this, ov);
  if(stub.size() > l.body_cap) return false;      // never: the stub is shorter than any body that was there
  l.flags |= LINKS_OVERFLOW;
  l.crc32 = (uint32_t)datareel::calcCRC32(stub.data(), (unsigned)stub.size());
  l.body_len = (uint32_t)stub.size();
  std::string rest((const char *)&l, sizeof(l));
  rest += stub;
  rest.resize(sizeof(l) + l.body_cap, '\0');
  if(f->Write(rest.data(), (__ULWORD__)rest.size(), (datareel::FAU_t)addr + OBJ_HEAD) != datareel::gxDBASE_NO_ERROR)
    return false;
  if(old_ov) f->Delete((datareel::FAU_t)old_ov);   // the outgrown overflow block: the data file's free list
  overflow_moves()++;
  return true;
}

// The class of the object at an address (its gxObjectHeader), 0 when there is none
inline int class_at(datareel::POD &db, int64_t at) {
  datareel::gxObjectHeader oh;
  if(!at || db.OpenDataFile()->Read(&oh, sizeof(oh), (datareel::FAU_t)at) != datareel::gxDBASE_NO_ERROR) return 0;
  __LLWORD__ c = (__LLWORD__)oh.ClassID;
  return *class_name((int)c) ? (int)c : 0;
}

// The object at an address, read through its own class's Read
inline std::unique_ptr<Object> read_object(datareel::POD &db, int64_t at) {
  std::unique_ptr<Object> o = make_object(class_at(db, at));
  if(!o) return nullptr;
  o->Bind(&db);
  if(!o->ReadObject((datareel::FAU_t)at)) return nullptr;
  return o;
}

// Index 0: the object with this event id (an FNV collision reads on); max_seq filters what a reader may see
inline int64_t find_event(datareel::POD &db, const std::string &event_id, uint64_t max_seq = UINT64_MAX) {
  osakey::StdKey k;
  memset(&k, 0, sizeof(k));
  id_prefix(k, osaid::fnv64(event_id));
  std::string want((const char *)osakey::prefix_of(k), 16);
  NewsKey key(low_of(k)), cmp;
  datareel::gxBtree *ix = db.Index(IX_EVENT);
  for(int f = ix->PartialFind(key, cmp); f; f = ix->FindNext(key, cmp)) {
    if(memcmp(osakey::prefix_of(key.d), want.data(), 16) != 0) break;
    if(osakey::seq_of(key.d) > max_seq) continue;
    std::unique_ptr<Object> o = read_object(db, (int64_t)osakey::value_of(key.d));
    if(o && o->event_id == event_id) return o->addr;
  }
  return 0;
}

inline int Object::Find() {
  if(!pod || !pod->UsingIndex()) return 0;
  int64_t at = find_event(*pod, event_id);
  if(!at) return 0;
  objectaddress = at;
  addr = at;
  return 1;
}

inline int Object::Delete() {
  std::cerr << "osa_news_db: " << event_id << ": objects are never deleted (a day is append only)\n";
  return 0;
}

// ----------------------------------------------------------- //
// One day's POD, its journal and its commit block
// ----------------------------------------------------------- //
class DayStore {
public:
  // The objects appended or rewritten since the caller last cleared it (addresses, in order; may repeat): the
  // replication root sends them after the commit (news_repl.h). The writer clears it; nothing else reads it
  std::vector<int64_t> touched;
  std::string dir, day;
  bool writer = false, dirty = false;
  uint8_t node = 0;
  NewsCommit *commit = nullptr;
  std::string reconciled;       // set when the writer's open moved commit.bin to the DayHead (why)

  ~DayStore() { close(); }

  // write: create the folder and files as needed (the journal first: it replays committed batches)
  // 11/13/2026 (gxrepl F7): a reader of a gxrepl copy opens the day's files as one set: their ids noted before,
  // checked after (osaplat::FileIds); a swap in between: closed and opened again
  bool open_reader(const std::string &d, const std::string &date, const std::function<bool()> &once) {
    std::vector<std::string> paths{d + "/commit.bin", d + "/objects.gxd"};
    for(int i = 0; i < IX_N; i++) paths.push_back(d + "/" + INDEX_NAMES[i] + ".btx");
    for(int t = 0; t < 50; t++) {
      osaplat::FileIds before;
      before.note(paths);
      if(!once()) return false;
      if(!before.changed()) { ids_ = before; return true; }
      close();
      osaplat::sleep_ms(10);
    }
    (void)date;
    return fail("the files of " + d + " kept changing while it opened (gxrepl swaps?)");
  }

  // 11/13/2026 (gxrepl F7): an odd commit block that is not the day's commit.bin any more (a gxrepl swap
  // replaced the files): open the day again. True when it did.
  bool reopened() {
    if(writer || ids_.empty() || !ids_.changed()) return false;
    std::string d = dir, dy = day;
    close();
    // a swap renames whole files, so the day opens again at once; a few tries for a transient error (round 3, 5b:
    // a reader whose reopen fails is left closed: callers check commit, consistent() returns false)
    for(int t = 0; t < 20; t++) {
      if(open(d, dy, false)) { reopens_++; return true; }
      osaplat::sleep_ms(50);
    }
    return false;
  }

  unsigned Reopens() const { return reopens_; }

  bool open(const std::string &d, const std::string &date, bool write, bool journal = true) {
    if(write) return open_once(d, date, write, journal);
    return open_reader(d, date, [&]() { return open_once(d, date, false, journal); });
  }

  bool open_once(const std::string &d, const std::string &date, bool write, bool journal = true) {
    dir = d; day = date; writer = write;
    std::error_code ec;
    // 11/10/2026: never open a gxrepl copy that is not whole (before the journal replay changes it): stop
    if(write) osarepl::refuse_torn_copy(dir, "osa_news_db");
    if(write) std::filesystem::create_directories(dir, ec);
    else if(!std::filesystem::exists(dir + "/objects.gxd")) return false;
    std::string jnl = dir + "/news.jnl";
    unsigned long replayed = 0;
    if(write && journal && std::filesystem::exists(jnl) &&
       datareel::gxdJournal::Recover(jnl.c_str(), &replayed) == datareel::gxDBASE_NO_ERROR && replayed)
      std::cerr << "osa_news_db: " << date << ": the journal replayed " << replayed << " committed batch(es)\n";
    std::string gxd = dir + "/objects.gxd";
    bool fresh = !datareel::gxDatabase::Exists(gxd.c_str());
    if(!write && fresh) return false;
    std::string names[IX_N];
    const char *ifn[datareel::POD_MAX_INDEX];
    for(int i = 0; i < IX_N; i++) {
      names[i] = dir + "/" + INDEX_NAMES[i] + ".btx";
      ifn[i] = names[i].c_str();
      if(!fresh && !datareel::gxDatabase::Exists(ifn[i]))
        return fail(names[i] + " is missing: make the day again (--import from its export, or --backfill)");
    }
    datareel::gxDatabaseError err = pod_.Open(gxd.c_str(), ifn, IX_N, key_type_, ORDER,
                                              write ? datareel::gxDBASE_READWRITE : datareel::gxDBASE_READONLY,
                                              fresh ? STATIC_SIZE : (datareel::FAU_t)0);
    if(err != datareel::gxDBASE_NO_ERROR) return fail(gxd + ": " + datareel::gxDatabaseExceptionMessage(err));
    head_at_ = pod_.OpenDataFile()->StaticArea();
    if(fresh) {
      DayHead h;
      memset(&h, 0, sizeof(h));
      h.magic = HEAD_MAGIC; h.version = NEWS_DB_VERSION;
      strncpy(h.day, date.c_str(), sizeof(h.day) - 1);
      if(pod_.OpenDataFile()->Write(&h, sizeof(h), head_at_) != datareel::gxDBASE_NO_ERROR) return fail("no day head");
      pod_.Flush();
    } else {
      // 11/20/2026: the index layout (the day head's version): a day of another version is never opened (its keys
      // would be read with the wrong compare), by a reader or by the writer
      DayHead h;
      if(read_head(h) && h.version != NEWS_DB_VERSION) return fail(layout_refused(h.version));
    }
    if(write && journal) {
      jrnl_.reset(new datareel::gxdJournal);
      if(jrnl_->Open(jnl.c_str()) != datareel::gxDBASE_NO_ERROR) { jrnl_.reset(); return fail("news.jnl will not open"); }
      jrnl_->Attach(pod_.OpenDataFile());
      for(int i = 0; i < IX_N; i++) jrnl_->Attach(pod_.Index(i));
    }
#ifdef OSA_NEWS_VECTORS
    // the story vectors: market.vix and world.vix beside the day file, on the same journal (one commit carries a
    // story root and its vector; a rollback restores both, then Reload() refreshes the index's copy in memory)
    if(vectors && write) {
      for(int k = 0; k < 2; k++) {
        std::string br = k ? "world" : "market", f = dir + "/" + br + ".vix", spec = newsvec::spec_id(br);
        std::unique_ptr<datareel::gxVectorIndex> v(new datareel::gxVectorIndex);
        datareel::gxvError e = std::filesystem::exists(f)
          ? v->Open(f.c_str(), datareel::gxDBASE_READWRITE, spec.c_str())
          : v->Create(f.c_str(), (unsigned)(k ? newsvec::WORLD_DIM() : newsvec::MARKET_DIM()), datareel::gxvFLOAT32,
                      datareel::gxvL2, 16, spec.c_str());
        if(e != datareel::gxv_NO_ERROR) return fail(f + ": the vector index will not open (" + std::to_string((int)e) + ")");
        if(jrnl_) jrnl_->Attach(v->Database());
        (k ? vix_world : vix_market) = std::move(v);
      }
    }
#endif
    commit = (NewsCommit *)commit_map_.open(dir + "/commit.bin", 4096, write);
    if(!commit) return fail("commit.bin will not open");
    if(commit->magic == NEWS_COMMIT_MAGIC && commit->version != NEWS_DB_VERSION) return fail(layout_refused(commit->version));
    if(write) {
      if(commit->magic != NEWS_COMMIT_MAGIC) {
        memset(commit, 0, sizeof(NewsCommit));
        commit->magic = NEWS_COMMIT_MAGIC; commit->version = NEWS_DB_VERSION;
        strncpy(commit->day, date.c_str(), sizeof(commit->day) - 1);
      }
      if(!reconcile()) return fail("the day head is unreadable");
      seq_ = commit->last_seq; objects_ = commit->objects;
      commit->writer_pid = (int32_t)osaplat::pid();
      commit->heartbeat_us = now_us();
      osarepl::forget_seal(dir);       // opened whole as its writer: live data now, not a gxrepl copy
    } else if(commit->magic != NEWS_COMMIT_MAGIC) return fail("no commit block");
    return true;
  }

  bool strict_commit = false;          // osa_news_db: a failed journal commit throws (rolled back, never published)
#ifdef OSA_NEWS_VECTORS
  bool vectors = false;                // osa_news_db: open / create the day's market.vix and world.vix (writer)
  std::unique_ptr<datareel::gxVectorIndex> vix_market, vix_world;
#endif

  void close() {
    if(writer && dirty && commit) {
      try { this->commit_batch(); }
      catch(const std::exception &e) {               // never out of a close (destructors call it)
        if(jrnl_) jrnl_->Rollback();
        dirty = false;
        std::cerr << "news store: " << e.what() << " (rolled back at close)\n";
      }
    }
    if(jrnl_) { jrnl_->Close(); jrnl_.reset(); }   // checkpoints every attached file (the .vix too) first
#ifdef OSA_NEWS_VECTORS
    if(vix_market) { vix_market->Close(); vix_market.reset(); }
    if(vix_world) { vix_world->Close(); vix_world.reset(); }
#endif
    pod_.Close();
    commit_map_.close();
    commit = nullptr;
  }

  uint64_t objects() const { return objects_; }
  datareel::POD &pod() { return pod_; }

  // ---- writing (a batch: begin implied by the first write, ended by commit_batch) ----
  void begin() {
    if(dirty) return;
    commit->generation++;             // odd: inside a batch
    std::atomic_thread_fence(std::memory_order_seq_cst);
    dirty = true;
    unjournaled_ = !jrnl_ || jrnl_->Begin() != datareel::gxDBASE_NO_ERROR;   // writes go straight to the files
  }

  // Appends o as the last child of parent (0 = no parent: the root) through its own Write; indexes its event id and
  // the given finder keys. Returns its address, 0 on failure.
  int64_t append(Object &o, int64_t parent, const std::vector<std::string> &symbols = {},
                 const std::string &hotkey = "") {
    begin();
    o.Bind(&pod_);
    o.node = o.node ? o.node : node;
    o.seq = ++seq_;
    o.parent = parent; o.next = o.first_child = o.last_child = 0;
    if(!o.WriteObject(0)) { seq_--; return 0; }    // no Find first: the writer looked the event id up already
    int64_t at = o.addr;
    touched.push_back(at);            // the replication root (news_repl.h) sends the objects a batch changed
    if(parent) {                      // linked in as the parent's last child
      int64_t last = 0;
      read_i64(parent + OFF_LAST, last);
      if(last) write_i64(last + OFF_NEXT, at);
      else write_i64(parent + OFF_FIRST, at);
      write_i64(parent + OFF_LAST, at);
    }
    std::vector<std::string> own;
    std::string own_hot;
    if(symbols.empty() && hotkey.empty()) o.keys(own, own_hot);   // the class's own finder keys
    const std::vector<std::string> &syms = symbols.empty() && hotkey.empty() ? own : symbols;
    const std::string &hk = symbols.empty() && hotkey.empty() ? own_hot : hotkey;
    osakey::StdKey k = osakey::make("", 0, 0, o.seq, 0, (uint64_t)at);
    id_prefix(k, osaid::fnv64(o.event_id)); insert(IX_EVENT, k);
    osakey::set_time(k, o.time_us);
    for(auto &t : syms) if(key_symbol(t) && symbol_prefix(k, t)) { osakey::set_subject(k, (uint8_t)o.cls); insert(IX_SYMBOL, k); }
    osakey::set_subject(k, 0);
    if(!hk.empty()) { osakey::set_time(k, 0); id_prefix(k, osaid::fnv64(hk)); insert(IX_HOTKEY, k); }
    objects_++;
    return at;
  }

  // Rewrites an object's body in place (it must fit its capacity; grow: else it moves to an overflow block, the
  // object keeping its address); the tree links, the indexes and every reference to it are untouched
  bool rewrite(Object &o, bool quiet = false, bool grow = false) {
    if(!o.addr) return false;
    o.Bind(&pod_);
    begin();
    touched.push_back(o.addr);
    return o.Rewrite(quiet, grow);
  }

  void set_root(int64_t root, const int64_t sessions[5]) {
    begin();
    pending_root_ = root;
    for(int i = 0; i < 5; i++) pending_sessions_[i] = sessions[i];
    have_root_ = true;
  }

  // The commit: the DayHead written in the batch, the batch journaled (one transaction), then the published point
  // moved (seqlock)
  void commit_batch() {
    if(!dirty) return;
    DayHead h;
    read_head(h);
    h.magic = HEAD_MAGIC; h.version = NEWS_DB_VERSION;
    h.objects = objects_; h.last_seq = seq_;
    if(have_root_) { h.root = pending_root_; for(int i = 0; i < 5; i++) h.sessions[i] = pending_sessions_[i]; }
    pod_.OpenDataFile()->Write(&h, sizeof(h), head_at_);
    pod_.Flush();
    if(jrnl_ && !unjournaled_ && jrnl_->Commit(1) != datareel::gxDBASE_NO_ERROR && strict_commit)
      // osa_news_db (11/13 review): a failed journal commit is not published; the writer rolls the batch back and
      // closes the day (the close checkpoints and truncates the journal, so no record of it is replayed)
      throw std::runtime_error(dir + ": the journal commit failed");
    crash_point();
    if(!(commit->generation & 1)) commit->generation++;
    std::atomic_thread_fence(std::memory_order_seq_cst);
    commit->objects = objects_;
    commit->last_seq = seq_;
    commit->gxd_eof = (int64_t)pod_.OpenDataFile()->GetEOF();
    commit->root = h.root;
    for(int i = 0; i < 5; i++) commit->sessions[i] = h.sessions[i];
    have_root_ = false;
    commit->heartbeat_us = now_us();
    commit->writer_pid = (int32_t)osaplat::pid();
    std::atomic_thread_fence(std::memory_order_seq_cst);
    commit->generation++;             // even: consistent
    commit_map_.flush(4096, true);
    dirty = false;
  }

  // Drops the open batch (a writer pass that failed half way): the journal's Rollback (the files as at the last
  // commit), the counters back to the commit block, the generation even again. false: no journal to roll back with
  // With no journal transaction (none, or its Begin failed) the writes are in the files already: nothing is changed
  // and false is returned (the batch stays open: close() commits it as written)
  bool rollback() {
    if(!dirty) return true;
    if(!jrnl_ || unjournaled_) return false;
    bool ok = jrnl_->Rollback() == datareel::gxDBASE_NO_ERROR;
    if(!ok) return false;
#ifdef OSA_NEWS_VECTORS
    // the rollback restores the .vix files, not the indexes' copies in memory (gxvindex.h)
    if(vix_market && vix_market->Reload() != datareel::gxv_NO_ERROR) ok = false;
    if(vix_world && vix_world->Reload() != datareel::gxv_NO_ERROR) ok = false;
#endif
    seq_ = commit->last_seq; objects_ = commit->objects; have_root_ = false;
    if(commit->generation & 1) commit->generation++;
    std::atomic_thread_fence(std::memory_order_seq_cst);
    dirty = false;
    return ok;
  }

  // ---- reading ----
  std::unique_ptr<Object> read(int64_t addr) { return read_object(pod_, addr); }
  int class_of(int64_t addr) { return class_at(pod_, addr); }

  // The object with this event id, or 0
  int64_t find(const std::string &event_id) { return find_event(pod_, event_id, writer ? UINT64_MAX : commit->last_seq); }

  int64_t find_hot(const std::string &hotkey) {
    osakey::StdKey k;
    memset(&k, 0, sizeof(k));
    id_prefix(k, osaid::fnv64(hotkey));
    std::string want((const char *)osakey::prefix_of(k), 16);
    NewsKey key(low_of(k)), cmp;
    datareel::gxBtree *ix = pod_.Index(IX_HOTKEY);
    for(int f = ix->PartialFind(key, cmp); f; f = ix->FindNext(key, cmp)) {
      if(memcmp(osakey::prefix_of(key.d), want.data(), 16) != 0) break;
      if(!committed_or_mine(key.d)) continue;
      std::unique_ptr<Object> o = read((int64_t)osakey::value_of(key.d));
      if(o && o->cls == CLS_HOT && ((HotEntry *)o.get())->key == hotkey) return o->addr;
    }
    return 0;
  }

  // The finder: the objects of a class keyed under a ticker, oldest first
  std::vector<int64_t> find_symbol(const std::string &ticker, int cls = 0) {
    std::vector<int64_t> out;
    osakey::StdKey k;
    memset(&k, 0, sizeof(k));
    if(!symbol_prefix(k, ticker)) return out;
    std::string want((const char *)osakey::prefix_of(k), 16);
    NewsKey key(low_of(k)), cmp;
    datareel::gxBtree *ix = pod_.Index(IX_SYMBOL);
    for(int f = ix->PartialFind(key, cmp); f; f = ix->FindNext(key, cmp)) {
      if(memcmp(osakey::prefix_of(key.d), want.data(), 16) != 0) break;
      if(!committed_or_mine(key.d)) continue;
      if(cls && osakey::subject_of(key.d) != cls) continue;
      out.push_back((int64_t)osakey::value_of(key.d));
    }
    return out;
  }

  // Every entry of index i in key order (the C++ index walk: osa_news_db --keys, the cross-language test)
  void index_walk(int i, const std::function<void(const osakey::StdKey &)> &fn) {
    NewsKey key, cmp;
    datareel::gxBtree *ix = pod_.Index(i);
    for(int f = ix->FindFirst(key); f; f = ix->FindNext(key, cmp)) fn(key.d);
  }

  // Preorder walk of the tree from addr (the root when 0): fn(object, depth)
  void walk(const std::function<void(Object &, int)> &fn, int64_t addr = 0) {
    if(!addr) addr = writer ? (have_root_ ? pending_root_ : commit->root) : commit->root;
    walk_from(addr, 0, fn);
  }

  // A reader's consistent view: run fn while the generation is even and unchanged (tries up to 500 times)
  bool consistent(const std::function<void()> &fn) {
    for(int i = 0; i < 500; i++) {
      if(!commit && (writer || !open(dir, day, false))) return false;   // a reopen after a swap that could not open
      uint64_t g = commit->generation;
      if(g & 1) {
        if(i % 25 == 24 && reopened()) continue;   // a gxrepl swap (11/13/2026)
        osaplat::sleep_ms(2);
        continue;
      }
      std::atomic_thread_fence(std::memory_order_seq_cst);
      pod_.OpenDataFile()->TestFileHeader();
      for(int x = 0; x < IX_N; x++) pod_.Index(x)->ReadBtreeHeader();
      fn();
      std::atomic_thread_fence(std::memory_order_seq_cst);
      if(commit->generation == g) return true;
    }
    return false;
  }

  // --check: '' when the day is sound. Every object of the tree read through its class, sequences unique and at most
  // last_seq, the tree's count = the committed objects, every event key finds its object, commit.bin = the DayHead
  std::string check() {
    std::string why;
    bool ok = consistent([&]() {
      why.clear();
      DayHead h;
      if(!read_head(h)) { why = "no day head"; return; }
      if(h.objects != commit->objects || h.last_seq != commit->last_seq || h.root != commit->root)
        why = "commit.bin (" + std::to_string(commit->objects) + " objects, seq " + std::to_string(commit->last_seq) +
              ") is not the day head (" + std::to_string(h.objects) + ", " + std::to_string(h.last_seq) + ")";
      std::set<uint64_t> seqs;
      uint64_t n = 0;
      walk([&](Object &o, int) {
        n++;
        if(!seqs.insert(o.seq).second && why.empty()) why = "sequence " + std::to_string(o.seq) + " used twice";
        if(o.seq > commit->last_seq && why.empty()) why = "sequence " + std::to_string(o.seq) + " past the commit";
        if(why.empty() && find(o.event_id) != o.addr) why = o.event_id + ": its event key finds another object";
      });
      if(why.empty() && n != commit->objects)
        why = "the tree holds " + std::to_string(n) + " objects, the commit says " + std::to_string(commit->objects);
    });
    if(!ok) return "the writer kept the day busy";
    return why;
  }

private:
  osaplat::FileIds ids_;               // a reader: the files it opened (open_reader)
  unsigned reopens_ = 0;

  static std::string layout_refused(uint32_t v) {
    return "old index layout (store version " + std::to_string(v) + ", this program reads version " +
           std::to_string(NEWS_DB_VERSION) + ": the standard key, osa_std_key.h): not opened; rebuild the day " +
           "(move it aside, then --import it from its export, or --backfill it from the JSONL)";
  }
  bool fail(const std::string &why) {
    std::cerr << "osa_news_db: " << dir << ": " << why << "\n";
    close();
    return false;
  }
  bool read_head(DayHead &h) {
    return pod_.OpenDataFile()->Read(&h, sizeof(h), head_at_) == datareel::gxDBASE_NO_ERROR && h.magic == HEAD_MAGIC;
  }
  // The writer's open: commit.bin follows the DayHead (what the files and the journal hold)
  bool reconcile() {
    DayHead h;
    if(!read_head(h)) return false;
    bool odd = commit->generation & 1;
    if(odd || h.objects != commit->objects || h.last_seq != commit->last_seq || h.root != commit->root) {
      reconciled = "commit block moved to the day head: " + std::to_string(h.objects) + " objects, seq " +
                   std::to_string(h.last_seq) + " (it said " + std::to_string(commit->objects) + ", seq " +
                   std::to_string(commit->last_seq) + (odd ? ", left inside a batch" : "") + ")";
      std::cerr << "osa_news_db: " << day << ": " << reconciled << "\n";
      if(!odd) commit->generation++;
      std::atomic_thread_fence(std::memory_order_seq_cst);
      commit->objects = h.objects; commit->last_seq = h.last_seq; commit->root = h.root;
      for(int i = 0; i < 5; i++) commit->sessions[i] = h.sessions[i];
      commit->gxd_eof = (int64_t)pod_.OpenDataFile()->GetEOF();
      std::atomic_thread_fence(std::memory_order_seq_cst);
      commit->generation++;
      commit_map_.flush(4096, true);
    }
    return true;
  }
  // Tests only (OSA_NEWS_DB_CRASH_AFTER_JOURNAL=N): die right after the Nth journal commit, before commit.bin moves
  void crash_point() {
    static long left = []() { const char *e = getenv("OSA_NEWS_DB_CRASH_AFTER_JOURNAL"); return e ? atol(e) : 0L; }();
    if(left > 0 && --left == 0) _exit(9);
  }
  // a reader sees only committed objects; the writer sees its own batch too
  bool committed_or_mine(const osakey::StdKey &k) const { return writer || osakey::seq_of(k) <= commit->last_seq; }
  void insert(int i, const osakey::StdKey &k) { NewsKey key(k), cmp; pod_.Index(i)->Insert(key, cmp); }
  bool read_i64(int64_t at, int64_t &v) {
    return pod_.OpenDataFile()->Read(&v, 8, (datareel::FAU_t)at) == datareel::gxDBASE_NO_ERROR;
  }
  bool write_i64(int64_t at, int64_t v) {
    return pod_.OpenDataFile()->Write(&v, 8, (datareel::FAU_t)at) == datareel::gxDBASE_NO_ERROR;
  }
  void walk_from(int64_t addr, int depth, const std::function<void(Object &, int)> &fn) {
    while(addr) {
      std::unique_ptr<Object> o = read(addr);
      if(!o) return;
      if(!writer && o->seq > commit->last_seq) return;   // a reader stops at what is not committed yet
      fn(*o, depth);
      if(o->first_child) walk_from(o->first_child, depth + 1, fn);
      addr = depth == 0 ? 0 : o->next;   // the root has no siblings
    }
  }

  std::unique_ptr<datareel::gxdJournal> jrnl_;
  datareel::POD pod_;
  NewsKey key_type_;
  datareel::FAU_t head_at_ = 0;
  osaplat::MappedFile commit_map_;
  uint64_t seq_ = 0, objects_ = 0;
  bool unjournaled_ = false;          // the open batch has no journal transaction (Begin failed or no journal)
  int64_t pending_root_ = 0, pending_sessions_[5] = {0, 0, 0, 0, 0};
  bool have_root_ = false;
};

} // namespace newsdb

#endif
