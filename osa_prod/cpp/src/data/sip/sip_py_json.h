// SPDX-License-Identifier: GPL-3.0-or-later
// ----------------------------------------------------------- //
// sip_py_json.h: Python's json.dumps in C++, byte for byte, for the files
// the Python SIP run writes into a run inputs folder (run_inputs.py):
// separators ', ' / ': ' (',' / ': ' with an indent), ensure_ascii
// (\uXXXX, lowercase hex, surrogate pairs above U+FFFF), floats as
// repr() (sip_run_csv.h py_repr), NaN / Infinity as Python writes
// them, keys in insertion order (nlohmann ordered_json).
// ----------------------------------------------------------- //
#ifndef OSA_SIP_PY_JSON_H
#define OSA_SIP_PY_JSON_H

#include "sip_csv.h"

namespace osa::sip {

inline void py_str(std::string &out, const std::string &s) {
  static const char *hex = "0123456789abcdef";
  auto u4 = [&](unsigned v) {
    out += "\\u";
    out += hex[(v >> 12) & 15]; out += hex[(v >> 8) & 15]; out += hex[(v >> 4) & 15]; out += hex[v & 15];
  };
  out += '"';
  for(size_t i = 0; i < s.size();) {
    unsigned char c = (unsigned char)s[i];
    if(c < 0x80) {
      switch(c) {
        case '"': out += "\\\""; break;
        case '\\': out += "\\\\"; break;
        case '\n': out += "\\n"; break;
        case '\r': out += "\\r"; break;
        case '\t': out += "\\t"; break;
        case '\b': out += "\\b"; break;
        case '\f': out += "\\f"; break;
        default: if(c < 0x20 || c == 0x7f) { if(c == 0x7f) out += (char)c; else u4(c); } else out += (char)c;
      }
      i++;
      continue;
    }
    // UTF-8 (nlohmann validated it on parse)
    unsigned cp = 0;
    int n = c >= 0xf0 ? 3 : c >= 0xe0 ? 2 : 1;
    cp = c & (n == 3 ? 0x07 : n == 2 ? 0x0f : 0x1f);
    for(int k = 1; k <= n && i + k < s.size(); k++) cp = (cp << 6) | ((unsigned char)s[i + k] & 0x3f);
    i += n + 1;
    if(cp >= 0x10000) { cp -= 0x10000; u4(0xd800 + (cp >> 10)); u4(0xdc00 + (cp & 0x3ff)); }
    else u4(cp);
  }
  out += '"';
}

inline void py_dump_into(std::string &out, const json &j, int indent, int level) {
  auto nl = [&](int lv) { out += '\n'; out.append((size_t)(indent * lv), ' '); };
  switch(j.type()) {
    case json::value_t::null: out += "null"; return;
    case json::value_t::boolean: out += j.get<bool>() ? "true" : "false"; return;
    case json::value_t::number_integer: out += std::to_string(j.get<int64_t>()); return;
    case json::value_t::number_unsigned: out += std::to_string(j.get<uint64_t>()); return;
    case json::value_t::number_float: {
      double x = j.get<double>();
      if(std::isnan(x)) out += "NaN";
      else if(std::isinf(x)) out += x > 0 ? "Infinity" : "-Infinity";
      else out += py_repr(x);
      return;
    }
    case json::value_t::string: py_str(out, j.get_ref<const std::string &>()); return;
    case json::value_t::array: {
      if(j.empty()) { out += "[]"; return; }
      out += '[';
      bool first = true;
      for(auto &v : j) {
        if(!first) out += indent >= 0 ? "," : ", ";
        first = false;
        if(indent >= 0) nl(level + 1);
        py_dump_into(out, v, indent, level + 1);
      }
      if(indent >= 0) nl(level);
      out += ']';
      return;
    }
    case json::value_t::object: {
      if(j.empty()) { out += "{}"; return; }
      out += '{';
      bool first = true;
      for(auto it = j.begin(); it != j.end(); ++it) {
        if(!first) out += indent >= 0 ? "," : ", ";
        first = false;
        if(indent >= 0) nl(level + 1);
        py_str(out, it.key());
        out += ": ";
        py_dump_into(out, it.value(), indent, level + 1);
      }
      if(indent >= 0) nl(level);
      out += '}';
      return;
    }
    default: out += "null"; return;            // binary / discarded: never in these files
  }
}

// json.dumps(j) (indent < 0) or json.dumps(j, indent=N)
inline std::string py_dumps(const json &j, int indent = -1) {
  std::string out;
  py_dump_into(out, j, indent, 0);
  return out;
}

}  // namespace osa::sip

#endif
