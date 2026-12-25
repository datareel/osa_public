// SPDX-License-Identifier: GPL-3.0-or-later
// tam_frame.h: the frames of the TAM technical report CSV files (the old OSA cpp/osa_tam_report tam_core.h / tam_write.h,
// the port of osa_tam's storage.py): a frame with pandas' column types, pd.read_csv's types (keep_default_na=False,
// only an empty cell is missing), pd.DataFrame(records), DataFrame.round, pd.concat, the file names under
// all_stocks/<SYM>/, prune_runs and merge_summary. The CSV text itself is written by the one writer,
// cpp/src/core/pandas_csv.h (to_csv(index=False)).
#ifndef OSA_TAMR_TAM_FRAME_H
#define OSA_TAMR_TAM_FRAME_H

#include <filesystem>
#include <functional>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"

namespace osa::tamr {

using J = nlohmann::ordered_json;
namespace fs = std::filesystem;

// INT int64, FLT float64, BOOL bool, OBJ object, DT a datetime column (written as its text)
enum class Kind { INT, FLT, BOOL, OBJ, DT };
struct Frame {
  std::vector<std::string> cols;
  std::vector<Kind> kind;
  std::vector<J> rows;   // objects keyed by column; a missing cell: null (NaN for a FLT column)
  bool has(const std::string &c) const;
  int index(const std::string &c) const;
};

// small Python helpers
const J &jget(const J &o, const char *k);
bool isnum(const J &v);                      // a number, not a bool
bool missing(const J &v);                    // None or NaN
std::string py_str(const J &v);              // str(v)
std::optional<double> num(const J &v);       // htmlkit.num: a finite float (or a number in text)
double py_round(double x, int d);            // round(x, d), sign of zero kept
double np_round(double x, int d);            // numpy around
std::string fixed(double v, int dec);        // f"{v:.{dec}f}"
std::string lower(std::string s);
bool parse_int(const std::string &s, long long &out);
bool parse_float(const std::string &s, double &out);

// pd.read_csv(text, dtype={c: str for c in str_cols}, keep_default_na=False, na_values=[''])
Frame read_csv(const std::string &text, const std::set<std::string> &str_cols = {});
// pd.DataFrame(records): columns in order of first appearance, pandas' type per column
Frame frame_of(const std::vector<J> &records);
// DataFrame.round(d) on the float columns
Frame round_numbers(Frame f, int d);
// to_csv(index=False, lineterminator='\n') through pandas_csv.h
std::string to_csv(const Frame &f);
// pd.concat([a, b], ignore_index=True, sort=False)
Frame concat(const Frame &a, const Frame &b);

// storage.py names: all_stocks/<NAME>/<NAME>_<kind>_<stamp>.<ext>, NAME = the symbol with ^ as IDX_
std::string ticker_dir_name(const std::string &symbol);
fs::path ticker_dir(const fs::path &root, const std::string &symbol);
fs::path ticker_file(const fs::path &root, const std::string &symbol, const std::string &kind, const std::string &stamp, const std::string &ext);
fs::path latest_page(const fs::path &root, const std::string &symbol);
// the files of the newest `keep` run stamps stay; older runs' files move to <dir>/archive. Returns the files moved
int prune_runs(const fs::path &dir, int keep);
// storage.merge_summary: this run's rows over the old all_stocks_summary.csv (a ticker of this run replaces its old
// row; an old row stays while the ticker still has a report: its page, or (osa_prod writes no pages) a summary CSV in its
// folder), most bullish first (blanks last, then Ticker), with a Rank column
Frame merge_summary(const fs::path &root, const std::vector<J> &rows, bool replace, const std::function<void(const std::string &)> &warn);

// atomic write (a dot temp file + rename); false on error
bool write_file(const fs::path &path, const std::string &text);

}  // namespace osa::tamr

#endif
