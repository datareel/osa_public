// SPDX-License-Identifier: GPL-3.0-or-later
// hold_py.h: the Python forms the TAM / FAM contract files are written in (the old OSA's plan engine was a port of a
// Python program, and the website, OTT and osa_prod's own hold trader read its files): json.dumps (key order kept,
// ensure_ascii, floats as repr, NaN as Python writes it, indent 1 or compact), json.loads with NaN / Infinity,
// Python's number formats (f"{v:.0%}", f"{v:,.2f}", "%.6g"), html.escape, the csv module's QUOTE_MINIMAL and the
// pandas read_csv float parser. One place for these in the hold data service (cpp/src/data/hold).
#ifndef OSA_HDATA_HOLD_PY_H
#define OSA_HDATA_HOLD_PY_H

#include <optional>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"

namespace osa::hdata {

using J = nlohmann::ordered_json;

// repr(float)
std::string py_repr(double v);
// json.dumps(v) (indent < 0: ", " / ": ") or json.dumps(v, indent=N); ensure_ascii
std::string py_dumps(const J &v, int indent = -1);
// json.loads: NaN, Infinity and -Infinity outside strings are read as floats. Throws on bad JSON
J py_loads(const std::string &text);
// str(v) as Python prints it (None, True, repr of floats, the text of a string, json.dumps of the rest)
std::string py_str(const J &v);

// small JSON helpers: a key's value or null; Python truthiness; a string field or ""
const J &jget(const J &o, const char *k);
bool truthy(const J &v);
std::string sv(const J &o, const char *k);
// float(v) when it is a finite number (or a number in text), else none (the old OSA plans._f / htmlkit.num)
std::optional<double> num(const J &v);
J num_j(const J &v);
// NaN and infinities -> null, everywhere (htmlkit.clean_for_json)
J clean_for_json(const J &v);

// Python formats
std::string fixed(double v, int dec);                 // f"{v:.{dec}f}"
std::string commas(const std::string &fixed_text);    // "-1234.50" -> "-1,234.50"
std::string pctf(double v, int dec, bool sign = false);   // f"{v:.{dec}%}" / f"{v:+.{dec}%}"
std::string gfmt(double v, int prec = 6);             // "%.{prec}g"
std::string esc(const std::string &s);                // html.escape(quote=True)
double py_round(double x, int n);                     // round(x, n)

// csv: rows of fields (the csv module's reader, "" quoting); a field quoted as QUOTE_MINIMAL writes it
std::vector<std::vector<std::string>> csv_rows(const std::string &text);
std::string csv_field(const std::string &s, bool only_column);
// pandas read_csv's float parser (17 digits, one scale); false when the text is not a plain number
bool pandas_xstrtod(const std::string &s, double &out);

// files
bool read_file(const std::string &path, std::string &out);

}  // namespace osa::hdata

#endif
