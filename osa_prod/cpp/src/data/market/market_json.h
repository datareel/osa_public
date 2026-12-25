// SPDX-License-Identifier: GPL-3.0-or-later
// market_json.h: the text form of the market contract files. the old OSA writes them the way Python's json.dumps does
// (", " and ": " separators, ensure_ascii, float repr: the shortest text that reads back to the same double, "13.0"
// for a whole float), keeping the key order it built. OOA, OTT and the site read these files, so osa_prod writes the same
// bytes: an ordered JSON value (OJ) printed by py_dumps. The provider's numbers are kept as doubles from the answer
// to the file (no rounding to Px: a 1/10000 price would change adjusted prices such as 357.9764 or 11.558331).
#ifndef OSA_MARKET_JSON_H
#define OSA_MARKET_JSON_H

#include <string>

#include "nlohmann/json.hpp"

namespace osa::market {

using OJ = nlohmann::ordered_json;

// Python repr(float): "nan", "inf", "-0.0", "13.0", "1e-05", "1e+16"
std::string py_repr(double x);
// Python json.dumps(v) (indent < 0) or json.dumps(v, indent=n): ensure_ascii, NaN / Infinity for non-finite floats
std::string py_dumps(const OJ &v, int indent = -1);
// A JSON string literal as json.dumps writes it (ensure_ascii)
std::string py_str(const std::string &s);

}  // namespace osa::market

#endif
