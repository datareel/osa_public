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
// sip_csv.h: the SIP plan producer's names for the one pandas CSV
// writer (cpp/src/core/pandas_csv.h, shared with the overnight
// list): the frame of a list of plan rows (ordered_json, a missing
// key NaN), .round(4), the public file's scrub and to_csv.
// ----------------------------------------------------------- //
#ifndef OSA_SIP_CSV_H
#define OSA_SIP_CSV_H

#include <set>

#include "pandas_csv.h"
#include "sip_rows.h"

namespace osa::sip {

using pandas::csv_field;
using pandas::np_round4;
using pandas::public_banned;
using pandas::public_cell;
using pandas::py_repr;
using DType = pandas::DType;
using Column = pandas::Column<json>;
using Table2 = pandas::Table<json>;

inline std::string py_obj_str(const json &v) { return pandas::py_obj_str(v); }
inline Table2 make_table(const std::vector<Row> &rows, const std::vector<std::string> &columns) {
  return pandas::make_table<json>(rows, columns);
}
inline void round4(Table2 &t) { pandas::round4(t); }
inline Table2 public_table(const Table2 &t) { return pandas::public_table(t); }
inline std::string to_csv(const Table2 &t) { return pandas::to_csv(t); }

// the columns of a list of dicts in the order pandas makes them (first seen first)
inline std::vector<std::string> columns_of(const std::vector<Row> &rows) {
  std::vector<std::string> out;
  std::set<std::string> seen;
  for(auto &r : rows) for(auto it = r.begin(); it != r.end(); ++it) if(seen.insert(it.key()).second) out.push_back(it.key());
  return out;
}

}  // namespace osa::sip

#endif
