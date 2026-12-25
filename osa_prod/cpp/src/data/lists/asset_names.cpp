// SPDX-License-Identifier: GPL-3.0-or-later
#include "asset_names.h"

#include <regex>

#include "lists_common.h"

namespace osa::lists {

namespace {
// str(x or ''): a falsy value is ""; a number as Python writes it
std::string str_or_empty(const J &v) {
  if(v.is_null()) return "";
  if(v.is_boolean()) return v.get<bool>() ? "True" : "";
  if(v.is_number_integer()) return v.get<long long>() ? std::to_string(v.get<long long>()) : "";
  if(v.is_number_unsigned()) return v.get<unsigned long long>() ? std::to_string(v.get<unsigned long long>()) : "";
  if(v.is_number_float()) return v.get<double>() == 0.0 ? "" : py_float(v.get<double>());
  if(v.is_string()) return v.get<std::string>();
  return "";   // a list or an object: not a name (the old OSA refused to write the whole file)
}
}  // namespace

Names names_from_assets(const J &doc, bool force_active) {
  static const std::regex sym_re("[A-Z][A-Z0-9.\\-/]{0,9}");
  Names out;
  if(!doc.is_array()) return out;
  for(auto &a : doc) {
    if(!a.is_object()) continue;
    std::string sym = str_or_empty(a.contains("symbol") ? a["symbol"] : J());
    if(!ascii_only(sym)) continue;
    sym = ascii_upper(py_strip(sym));
    std::string name = py_strip(str_or_empty(a.contains("name") ? a["name"] : J()));
    bool active = force_active || !a.contains("status") || (a["status"].is_string() && a["status"].get<std::string>() == "active");
    if(!name.empty() && std::regex_match(sym, sym_re) && active) out[sym] = name;
  }
  return out;
}

Names read_names_file(const std::string &path) {
  Names out;
  std::string text;
  if(!read_text(path, text)) return out;
  J doc = J::parse(text, nullptr, false);
  if(doc.is_discarded() || !doc.is_object()) return out;
  for(auto it = doc.begin(); it != doc.end(); ++it) {
    const std::string &k = it.key();
    if(!ascii_only(k) || (!k.empty() && k[0] == '_') || !it.value().is_string()) continue;
    std::string v = it.value().get<std::string>();
    if(py_strip(v).empty()) continue;
    out[ascii_upper(py_strip(k))] = v;
  }
  return out;
}

std::string names_file_text(const Names &names) {
  J doc = J::object();
  for(auto &kv : names) doc[kv.first] = kv.second;
  return py_dumps(doc, 0) + "\n";
}

}  // namespace osa::lists
