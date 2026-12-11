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
// osa_std_key.h: the STANDARD index key of every OSA day store (the owner, 11/20/2026: the OCA change, applied to OSA:
// "a 40-byte key that sorts correctly as plain bytes (big-endian time and sequence), plus the object address as the
// 8-byte value"), so a day store written by C++ and one written by Python (DataReel 7.5 datareel.BTree(path, 40),
// whose BytesKey compares the 40 key bytes with memcmp and then the 8-byte value as a number) are the same file, key
// for key, in the same order.
//
//   bytes 0-15   prefix (as the old osadb::KeyData: zeros, a ticker, an FNV-64 big endian, a tag letter + hash ...)
//   bytes 16-23  event_us, big endian with the sign bit flipped (so signed order = byte order)
//   bytes 24-31  seq, big endian
//   byte  32     subject (the old KeyData.subject: by_ticker 1 = about the ticker; by_symbol the class id)
//   bytes 33-39  zero
//   bytes 40-47  the value: the object's address in the store's data file (the old KeyData.fau), little endian, compared
//                as an unsigned number after the key bytes (as BytesKey)
//
// The old key (osadb::KeyData, osa_record.h) compared prefix, event_us, seq as numbers and ignored fau / subject. The
// new order is the same for every key whose prefix, event_us and seq differ; keys equal in those three now also order
// by subject, then fau (two entries the old compare called equal stay two entries). The total size is 48 bytes, as
// before, but the bytes are not the old ones: a store of the old layout is REBUILT (its exports / JSONL), never read
// with this key. Header only.
// ----------------------------------------------------------- //
#ifndef OSA_STD_KEY_H
#define OSA_STD_KEY_H

#include <cstdint>
#include <cstring>
#include <string>

#include "gxdbase.h"
#include "gxbtree.h"

namespace osakey {

inline const unsigned STD_KEY_VERSION = 2;     // 1 = the old osadb::KeyData compare; 2 = this layout
inline const size_t KEY_BYTES = 40, VALUE_BYTES = 8, ENTRY_BYTES = KEY_BYTES + VALUE_BYTES;

struct StdKey {                                  // 48 bytes, the entry as gxBtree stores it
  unsigned char k[KEY_BYTES];
  unsigned char v[VALUE_BYTES];
};
static_assert(sizeof(StdKey) == ENTRY_BYTES, "StdKey is 48 bytes");

inline void put_be64(unsigned char *p, uint64_t x) { for(int i = 7; i >= 0; i--) { p[i] = (unsigned char)(x & 0xff); x >>= 8; } }
inline uint64_t get_be64(const unsigned char *p) { uint64_t x = 0; for(int i = 0; i < 8; i++) x = (x << 8) | p[i]; return x; }

// the key's fields
inline void set_prefix(StdKey &s, const void *p, size_t n) { memset(s.k, 0, 16); memcpy(s.k, p, n < 16 ? n : 16); }
inline void set_prefix(StdKey &s, const std::string &t) { set_prefix(s, t.data(), t.size()); }
inline void set_time(StdKey &s, int64_t event_us) { put_be64(s.k + 16, (uint64_t)event_us ^ 0x8000000000000000ULL); }
inline void set_seq(StdKey &s, uint64_t seq) { put_be64(s.k + 24, seq); }
inline void set_subject(StdKey &s, uint8_t subject) { s.k[32] = subject; }
inline void set_value(StdKey &s, uint64_t fau) { memcpy(s.v, &fau, 8); }
inline int64_t time_of(const StdKey &s) { return (int64_t)(get_be64(s.k + 16) ^ 0x8000000000000000ULL); }
inline uint64_t seq_of(const StdKey &s) { return get_be64(s.k + 24); }
inline uint8_t subject_of(const StdKey &s) { return s.k[32]; }
inline uint64_t value_of(const StdKey &s) { uint64_t v; memcpy(&v, s.v, 8); return v; }
inline const unsigned char *prefix_of(const StdKey &s) { return s.k; }

// one key from its fields (zeros elsewhere)
inline StdKey make(const void *prefix, size_t n, int64_t event_us, uint64_t seq, uint8_t subject, uint64_t fau) {
  StdKey s;
  memset(&s, 0, sizeof s);
  set_prefix(s, prefix, n);
  set_time(s, event_us);
  set_seq(s, seq);
  set_subject(s, subject);
  set_value(s, fau);
  return s;
}

// the gxBtree key class: the 40 key bytes with memcmp, then the value as an unsigned number (DataReel 7.5's Python
// BytesKey, python/src/_datareel.cpp, byte for byte)
class Key : public datareel::DatabaseKeyB {
public:
  Key() : datareel::DatabaseKeyB(&d) { memset(&d, 0, sizeof(d)); }
  explicit Key(const StdKey &s) : datareel::DatabaseKeyB(&d) { d = s; }
  size_t KeySize() override { return sizeof(d); }
  int CompareKey(const datareel::DatabaseKeyB &key) const override {
    const StdKey *o = (const StdKey *)key.db_key;
    int c = memcmp(d.k, o->k, KEY_BYTES);
    if(c) return c < 0 ? -1 : 1;
    uint64_t a = value_of(d), b = value_of(*o);
    return a < b ? -1 : a > b ? 1 : 0;
  }
  int operator==(const datareel::DatabaseKeyB &key) const { return CompareKey(key) == 0; }
  int operator>(const datareel::DatabaseKeyB &key) const { return CompareKey(key) > 0; }
  StdKey d;
};

// range bounds: the first key of a prefix (+ from a time) and past the last (the prefix's every time and seq)
inline StdKey low(const void *prefix, size_t n, int64_t from_us = INT64_MIN) { return make(prefix, n, from_us, 0, 0, 0); }
inline StdKey high(const void *prefix, size_t n, int64_t to_us = INT64_MAX) {
  StdKey s = make(prefix, n, to_us, UINT64_MAX, 0xff, UINT64_MAX);
  memset(s.k + 33, 0xff, 7);
  return s;
}

}  // namespace osakey

#endif
