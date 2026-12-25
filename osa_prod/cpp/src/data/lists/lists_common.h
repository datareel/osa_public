// SPDX-License-Identifier: GPL-3.0-or-later
// lists_common.h: what every list builder of `osa_services lists` shares (docs/lists.md).
//
// The list files are read by the old OSA's SIP plan producer and trader (and later by osa_prod's), so each is written byte
// for byte as the old OSA writes it: Python's json.dumps with indent and sort_keys, floats as Python's repr, and the
// float statistics computed in the same order with the same sums (CPython 3.12's sum() of floats is a compensated
// sum). Daily bars keep the provider's double prices: adjusted daily prices often carry more than 4 decimals, so a
// Px (1/10000) would change the statistics in the last digits that the files carry.
#ifndef OSA_LISTS_COMMON_H
#define OSA_LISTS_COMMON_H

#include <map>
#include <optional>
#include <string>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa::lists {

using Opt = std::optional<double>;

// ---- Python number and text formatting ----
std::string py_float(double v);                        // repr(float)
double py_fsum(const std::vector<double> &v);          // CPython 3.12 sum() of floats (Neumaier, compensation last)
double py_round2(double v);                            // round(v, 2)
double py_round(double v, int digits);                 // round(v, digits)
std::string fmt(const char *f, double v);              // printf of one double ("%.2f", "%g", ...)
std::string commas0(double v);                         // f"{v:,.0f}"
std::string py_strip(const std::string &s);            // str.strip() on UTF-8 (Unicode white space)
std::string ascii_upper(std::string s);
bool ascii_only(const std::string &s);

// json.dumps(v, indent=indent, sort_keys=True) (indent < 0: one line with ", " and ": "); ensure_ascii.
// nlohmann's objects are key-sorted already (byte order = code point order for UTF-8 keys).
std::string py_dumps(const J &v, int indent);
// the same in insertion order (json.dumps without sort_keys, of a dict built key by key)
using OJ = nlohmann::ordered_json;
std::string py_dumps_ordered(const OJ &v, int indent);

// ---- CSV (Python's csv module: quoted fields, "" in quotes, any line end; empty rows skipped) ----
struct Csv {
  std::vector<std::string> header;
  std::vector<std::vector<std::string>> rows;
  int col(const std::string &name) const;              // -1 when the column is missing
  std::string cell(size_t r, int c) const;             // "" when the row is short or c < 0
};
Csv parse_csv(const std::string &text);
bool parse_float_text(const std::string &s, double &out);   // float(s) on a whole, finite number

// ---- daily bars ----
struct DailyBar {
  std::string day;   // US Eastern session day YYYY-MM-DD
  double o = 0, h = 0, l = 0, c = 0, v = 0;
};
using BarsBySymbol = std::map<std::string, std::vector<DailyBar>>;
// the old OSA's feed lines ({"k": "d", "s": SYM, "d": day, "o", "h", "l", "c", "v"}): daily bars per symbol, oldest
// first (a stable sort by day). A line that is not JSON, not "k": "d", has no symbol or a field that is not a number
// is skipped.
BarsBySymbol bars_from_lines(const std::string &text);
std::string bars_to_lines(const BarsBySymbol &bars);   // the same lines back (what a live fetch saves)

// ---- the old OSA's Finviz profile table (var/stock_market_data/finvizelite_profile_stock_table_*.csv) ----
// The newest by name; "" when there is none
std::string newest_profile_table(const std::string &osa_data);
struct ProfileRow { std::string company; Opt market_cap; };
// Ticker (stripped, upper case) -> Company (as written) and Market Cap (float or none)
std::map<std::string, ProfileRow> read_profile_table(const std::string &path);

// ---- time ----
// datetime.fromisoformat's text: YYYY-MM-DD[(T| )HH[:MM[:SS[.ffffff]]]][Z|+hh[:mm]|-hh[:mm]]. wall: the clock's
// seconds counted as if UTC (fractions dropped); aware with offset (seconds east of UTC) when a zone is given.
struct IsoTime {
  long long wall = 0;
  bool aware = false;
  long long offset = 0;
};
bool parse_iso_time(const std::string &text, IsoTime &out);
// Python's datetime.now().astimezone().isoformat(timespec='seconds') in US Eastern: 2026-12-14T20:30:03-05:00
std::string generated_iso(Ts t);
double now_epoch();                                    // time.time(): seconds with microseconds

}  // namespace osa::lists

#endif
