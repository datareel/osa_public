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
// osa_gate_table.h: the news gate table (N2), kept by osa_ingest
// in $OSAvar/osa_monitor/realtime/news_gate.bin and read by the
// SIP trader's news gate (python/osa_sip broker/news_gate.py,
// mmap + struct) instead of the per-symbol JSON files.
//
// For every ticker, the newest item ABOUT it (its subjects; every
// symbol when an item has none) whose gate rating is up (explode /
// up_lot) and the newest one that is down (down_lot / dumped). The
// gate rating is the instant check's rating after (a 'checked'
// event) when there is one, else the item's own; a closed-market
// item requeued at the open counts from its fresh_at. The gate only
// asks "is the newest up / down item fresh", so these two are all
// it needs for any news_gate_hours.
//
// A seqlock: generation odd while slots change. The heartbeat moves
// every second; a reader that finds it older than 10 s (or a bad
// magic / version) falls back to the JSON gate.
// ----------------------------------------------------------- //
#ifndef OSA_GATE_TABLE_H
#define OSA_GATE_TABLE_H

#include <cstdint>
#include <cstring>

namespace osadb {

const uint32_t GATE_MAGIC = 0x474E534F;     // 'OSNG'
const uint32_t GATE_VERSION = 1;
const uint32_t GATE_SLOTS = 16384;          // open addressing, linear probing
const uint32_t GATE_TITLE = 96;

#pragma pack(push, 1)
struct GateHeader {                         // 64 bytes
  uint32_t magic;
  uint32_t version;
  volatile uint64_t generation;
  int64_t heartbeat_us;
  uint32_t slots;
  uint32_t slot_size;
  int32_t writer_pid;
  uint32_t used;
  uint8_t pad[24];
};

struct GateItem {                           // 120 bytes
  int64_t event_us;                         // when it counts from: published, or fresh_at for a requeued item
  uint64_t id64;
  int8_t rating;                            // the gate rating, -3 .. +3 (0 = none)
  uint8_t pad[7];
  char title[GATE_TITLE];                   // UTF-8, cut to fit
};

struct GateSlot {                           // 256 bytes
  char ticker[16];                          // '\0' = empty slot
  GateItem up;
  GateItem down;
};
#pragma pack(pop)

static_assert(sizeof(GateHeader) == 64, "GateHeader must be 64 bytes");
static_assert(sizeof(GateSlot) == 256, "GateSlot must be 256 bytes");

// FNV-1a 32 of the ticker: the slot to start probing at (the Python reader does the same)
inline uint32_t gate_hash(const char *ticker) {
  uint32_t h = 2166136261u;
  for(const unsigned char *p = (const unsigned char *)ticker; *p; p++) { h ^= *p; h *= 16777619u; }
  return h % GATE_SLOTS;
}

} // namespace osadb

#endif
