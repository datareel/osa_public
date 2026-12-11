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
// osa_db_sqlite.h (osa_prod): the realtime database's SQLite backend is not built here. osa_public's
// cpp/osa_ingest/osa_db_sqlite.h (realtime/<day>/events.sqlite, osa_ingest --backend sqlite) stays with osa_public;
// production writes the DataReel backend, and the realtime store objects work (inventory C3) drops SQLite.
// osa_db_reader.h includes this stub: a day kept in events.sqlite does not open (Open() is false).
// ----------------------------------------------------------- //
#ifndef OSA_DB_SQLITE_H
#define OSA_DB_SQLITE_H

#include <cstdint>
#include <functional>
#include <string>

#include "osa_record.h"

namespace osadb {

class SqliteDay {
public:
  bool open(const std::string &, const std::string &, bool) { return false; }
  void close() {}
  const CommitBlock *commit() const { return nullptr; }
  uint64_t poll(uint64_t after, const std::function<void(const RecordHeader &, const std::string &)> &) { return after; }
};

} // namespace osadb

#endif
