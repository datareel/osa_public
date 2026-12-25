// SPDX-License-Identifier: GPL-3.0-or-later
// sip_derived.h: A226, the web host's derived-only copies of the SIP run's report files (docs/osa_outputs.md
// "Derived-only public copies"). The owner's rule: derived stats and OSA's own calculations may be posted, never the
// vendor's values 1 for 1. Beside each top-level file of screeners/sip/reports/ (the CSV lists and the page
// fragments) the run also writes <stem>_derived.csv / <stem>_derived.inc.html: the same file without the vendor's
// columns as received (short interest, float, days to cover, market cap, P/E, beta, shares outstanding, insider and
// institutional ownership) and without the texts that quote one of those values ("short interest 22% of float",
// "short float 31%", "(short interest 31% of the float, float 12M)", "; market cap $12M"). Price, volume, relative
// volume, OSA's scores, levels, verdicts and thresholds ("market cap under $50M", "float under 2M") stay. The full
// files are unchanged; the upload (automate/osa_upload.sh) sends the derived copies under the full names.
#ifndef OSA_SIP_DERIVED_H
#define OSA_SIP_DERIVED_H

#include <regex>
#include <set>
#include <string>
#include <vector>

#include "sip_csv.h"

namespace osa::sip {

// the vendor's columns as received (the screener export, the fundamentals and short interest sources)
inline bool vendor_column(const std::string &name) {
  static const std::set<std::string> v = {
      "Float_Shares", "Shares_Float",  "Short_Percent_Of_Float", "Days_To_Cover", "Shares_Short", "Short_Interest_Date",
      "Market_Cap",   "PE",            "Forward_PE",             "EPS_TTM",       "Float",        "Outstanding",
      "Short_Float",  "Short_Ratio",   "Insider_Own",            "Inst_Own",      "Beta"};
  return v.count(name) != 0;
}

// a text without the pieces that quote a vendor value (a list item goes with its "; " or ", " separator; an empty
// "()" left behind goes too)
inline std::string vendor_free_text(std::string s) {
  if(s.find("float") == std::string::npos && s.find("market cap $") == std::string::npos) return s;
  static const std::regex squeeze(" ?\\(short interest [0-9.,]+% of the float, float [0-9.,]+[KMBT]?\\)");
  static const std::regex cap("; market cap \\$[0-9.,]+[KMBT]?");
  static const std::string item = "(?:short interest [0-9.,]+% of float|short float [0-9.,]+%)";
  static const std::regex after_sep("(?:; |, )" + item), before_sep(item + "(?:; |, )"), alone(item), empty_paren(" ?\\(\\)");
  s = std::regex_replace(s, squeeze, "");
  s = std::regex_replace(s, cap, "");
  s = std::regex_replace(s, after_sep, "");
  s = std::regex_replace(s, before_sep, "");
  s = std::regex_replace(s, alone, "");
  return std::regex_replace(s, empty_paren, "");
}

// a cell or row value: a text scrubbed, a list's texts scrubbed (an item left empty goes), anything else as it is
inline json vendor_free_value(const json &v) {
  if(v.is_string()) return json(vendor_free_text(v.get<std::string>()));
  if(v.is_array()) {
    json a = json::array();
    for(auto &x : v) {
      if(!x.is_string()) { a.push_back(x); continue; }
      std::string t = vendor_free_text(x.get<std::string>());
      if(!t.empty()) a.push_back(t);
    }
    return a;
  }
  return v;
}

// the derived copy of a written table: the vendor columns out, every text scrubbed
inline Table2 derived_table(const Table2 &t) {
  Table2 o;
  o.rows = t.rows;
  for(auto &c : t.cols) {
    if(vendor_column(c.name)) continue;
    Column n = c;
    if(n.dtype == DType::Object)
      for(auto &v : n.cells) v = vendor_free_value(v);
    o.cols.push_back(std::move(n));
  }
  return o;
}

// the derived rows of a page: the vendor keys out, every text scrubbed
inline std::vector<Row> derived_rows(const std::vector<Row> &rows) {
  std::vector<Row> out;
  out.reserve(rows.size());
  for(auto &r : rows) {
    Row o = Row::object();
    for(auto it = r.begin(); it != r.end(); ++it)
      if(!vendor_column(it.key())) o[it.key()] = vendor_free_value(it.value());
    out.push_back(std::move(o));
  }
  return out;
}

// the derived copy's name beside the file: <stem>_derived.csv, <stem>_derived.inc.html
inline std::string derived_name(const std::string &rel) {
  for(const std::string ext : {".inc.html", ".csv"})
    if(rel.size() > ext.size() && rel.compare(rel.size() - ext.size(), ext.size(), ext) == 0)
      return rel.substr(0, rel.size() - ext.size()) + "_derived" + ext;
  return rel + "_derived";
}

}  // namespace osa::sip

#endif
