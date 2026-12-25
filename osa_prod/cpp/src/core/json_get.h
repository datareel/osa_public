// SPDX-License-Identifier: GPL-3.0-or-later
// json_get.h: typed reads of a JSON object's key that never throw. nlohmann's value(key, default) throws
// type_error.302 when the key is there with another type (a null too), so a file or a model reply with "x": null or
// "x": 7 where text was meant would abort the process. These answer the default instead: the key missing, null, of
// another type, or the JSON not an object (CHANGELOG A141).
#ifndef OSA_CORE_JSON_GET_H
#define OSA_CORE_JSON_GET_H

#include <cmath>
#include <string>

#include "nlohmann/json.hpp"

namespace osa {

// text: the default unless o[k] is a string
inline std::string json_text(const nlohmann::json &o, const char *k, const std::string &def = "") {
  if(!o.is_object()) return def;
  auto it = o.find(k);
  return it != o.end() && it->is_string() ? it->get<std::string>() : def;
}

// text cut to at most n bytes, never inside a UTF-8 character (dump() throws on half of one)
inline std::string cut_text(const std::string &s, size_t n) {
  if(s.size() <= n) return s;
  while(n > 0 && (static_cast<unsigned char>(s[n]) & 0xC0) == 0x80) n--;
  return s.substr(0, n);
}

// a number: the default unless o[k] is a finite number
inline double json_number(const nlohmann::json &o, const char *k, double def = 0) {
  if(!o.is_object()) return def;
  auto it = o.find(k);
  if(it == o.end() || !it->is_number()) return def;
  double v = it->get<double>();
  return std::isfinite(v) ? v : def;
}

// true / false: the default unless o[k] is a boolean
inline bool json_flag(const nlohmann::json &o, const char *k, bool def = false) {
  if(!o.is_object()) return def;
  auto it = o.find(k);
  return it != o.end() && it->is_boolean() ? it->get<bool>() : def;
}

// a whole number: the default unless o[k] is an integer
inline long long json_whole(const nlohmann::json &o, const char *k, long long def = 0) {
  if(!o.is_object()) return def;
  auto it = o.find(k);
  return it != o.end() && it->is_number_integer() ? it->get<long long>() : def;
}

}  // namespace osa

#endif
