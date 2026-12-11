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
// osa_ingest_std_key.h: the index key of the three osa_ingest stores (the realtime day store, the pattern database,
// the runner-learning database) on the STANDARD layout (osa_std_key.h, 11/20/2026), with the fields the code
// fills and reads as before (osadb::KeyData: prefix, event_us, seq, subject, fau). Each index entry on disk is an
// osakey::StdKey: the 40 key bytes compared as bytes, then the address as the 8-byte value, so DataReel 7.5's
// Python datareel.BTree(path, 40) reads and writes the same .btx files key for key.
//
//   KeyData k = ...;                       // filled as before
//   stdix::IxKey key(k), cmp;              // the entry gxBtree stores (osakey::Key)
//   tree->PartialFind(key, cmp);
//   KeyData found = key.kd();              // the fields of the entry found
//
// A store of the old layout (KeyData's own bytes and compare) is never read with this key: each store's version
// (its commit block) says which layout its indexes are, and an old one is rebuilt. Header only.
// ----------------------------------------------------------- //
#ifndef OSA_INGEST_STD_KEY_H
#define OSA_INGEST_STD_KEY_H

#include <cstring>

#include "osa_record.h"
#include "osa_std_key.h"

namespace osadb {
namespace stdix {                  // the osa_ingest stores' key (other stores keep their own)

inline osakey::StdKey to_std(const KeyData &k) {
  return osakey::make(k.prefix, sizeof(k.prefix), k.event_us, k.seq, k.subject, (uint64_t)k.fau);
}

inline KeyData from_std(const osakey::StdKey &s) {
  KeyData k;
  memset(&k, 0, sizeof(k));
  memcpy(k.prefix, osakey::prefix_of(s), sizeof(k.prefix));
  k.event_us = osakey::time_of(s);
  k.seq = osakey::seq_of(s);
  k.subject = osakey::subject_of(s);
  k.fau = (int64_t)osakey::value_of(s);
  return k;
}

class IxKey : public osakey::Key {
public:
  IxKey() {}
  explicit IxKey(const KeyData &k) : osakey::Key(to_std(k)) {}
  KeyData kd() const { return from_std(d); }
};

} // namespace stdix
} // namespace osadb

#endif
