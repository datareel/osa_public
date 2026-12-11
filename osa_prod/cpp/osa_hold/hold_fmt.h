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

// hold_fmt.h: the Python behavior the TAM / FAM ports need: JSON in Python's forms (key order, float repr,
// ensure_ascii, NaN), Python format specs (f"{v:,.2f}", f"{v:.0%}", f"{v:+.1%}", f"{v:.6g}"), html.escape, the
// atomic file writes with the public text check (osa_hold/storage.py). Built on osa_sip_inputs/py_json.h.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_HOLD_FMT_H
#define OSA_HOLD_FMT_H

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include <cmath>
#include <cstdio>
#include <filesystem>
#include <functional>
#include <optional>
#include <fstream>
#include <regex>
#include <sstream>
#include <string>

#include "nlohmann/json.hpp"
#include "py_json.h"

namespace hold {

namespace fs = std::filesystem;
using J = nlohmann::ordered_json;

inline const J &jget(const J &o, const char *k) {
  static const J none;
  if(!o.is_object()) return none;
  auto it = o.find(k);
  return it == o.end() ? none : *it;
}
inline bool truthy(const J &v) {
  if(v.is_null()) return false;
  if(v.is_boolean()) return v.get<bool>();
  if(v.is_number()) return v.get<double>() != 0;
  if(v.is_string()) return !v.get_ref<const std::string &>().empty();
  return !v.empty();
}
inline std::string sv(const J &o, const char *k) { const J &v = jget(o, k); return v.is_string() ? v.get<std::string>() : ""; }

// float(value) when it is a finite number, else none (htmlkit.num / plans._f)
inline std::optional<double> num(const J &v) {
  double x;
  if(v.is_boolean()) x = v.get<bool>() ? 1.0 : 0.0;
  else if(v.is_number()) x = v.get<double>();
  else if(v.is_string()) {
    const std::string &s = v.get_ref<const std::string &>();
    char *end = nullptr;
    std::string t = s;
    size_t a = t.find_first_not_of(" \t\n"), b = t.find_last_not_of(" \t\n");
    if(a == std::string::npos) return std::nullopt;
    t = t.substr(a, b - a + 1);
    x = std::strtod(t.c_str(), &end);
    if(!end || *end) return std::nullopt;
  } else return std::nullopt;
  if(!std::isfinite(x)) return std::nullopt;
  return x;
}
inline J fnum_j(const J &v) { auto x = num(v); return x ? J(*x) : J(); }

// repr of a float as Python prints it
inline std::string py_repr(double x) { return sipinputs::py_float_repr(x); }

// str(value) as Python prints it
inline std::string py_str(const J &v) {
  if(v.is_null()) return "None";
  if(v.is_boolean()) return v.get<bool>() ? "True" : "False";
  if(v.is_number_integer() || v.is_number_unsigned()) return std::to_string(v.get<long long>());
  if(v.is_number_float()) { double x = v.get<double>(); return std::isnan(x) ? "nan" : std::isinf(x) ? (x > 0 ? "inf" : "-inf") : py_repr(x); }
  if(v.is_string()) return v.get<std::string>();
  return sipinputs::py_dumps(v);
}

inline std::string fixed(double v, int dec) { char b[64]; snprintf(b, sizeof b, "%.*f", dec, v); return b; }
// thousands separators in a fixed text ("-1234.50" -> "-1,234.50")
inline std::string commas(const std::string &f) {
  size_t start = f[0] == '-' || f[0] == '+' ? 1 : 0, dot = f.find('.');
  if(dot == std::string::npos) dot = f.size();
  std::string ip = f.substr(start, dot - start), o;
  int k = 0;
  for(int i = (int)ip.size() - 1; i >= 0; i--) { o.insert(o.begin(), ip[(size_t)i]); if(++k % 3 == 0 && i > 0) o.insert(o.begin(), ','); }
  return f.substr(0, start) + o + f.substr(dot);
}
// f"{v:.{dec}%}" / f"{v:+.{dec}%}"
inline std::string pctf(double v, int dec, bool sign = false) {
  char b[64]; snprintf(b, sizeof b, sign ? "%+.*f%%" : "%.*f%%", dec, v * 100.0); return b;
}
// f"{v:.6g}"
inline std::string gfmt(double v, int prec = 6) {
  char b[64]; snprintf(b, sizeof b, "%.*g", prec, v);
  return b;
}

inline std::string esc(const std::string &s) {      // html.escape(quote=True)
  std::string o;
  for(char c : s) {
    switch(c) {
      case '&': o += "&amp;"; break; case '<': o += "&lt;"; break; case '>': o += "&gt;"; break;
      case '"': o += "&quot;"; break; case '\'': o += "&#x27;"; break; default: o += c;
    }
  }
  return o;
}
inline std::string escj(const J &v) { return v.is_null() ? "" : esc(py_str(v)); }      // esc(None) -> ''

// NaN and infinity -> None (htmlkit.clean_for_json)
inline J clean_for_json(const J &v) {
  if(v.is_object()) { J o = J::object(); for(auto it = v.begin(); it != v.end(); ++it) o[it.key()] = clean_for_json(it.value()); return o; }
  if(v.is_array()) { J a = J::array(); for(auto &x : v) a.push_back(clean_for_json(x)); return a; }
  if(v.is_number_float() && !std::isfinite(v.get<double>())) return J();
  return v;
}

inline std::string dumps(const J &v, int indent = -1) { return sipinputs::py_dumps(v, indent); }

// json.loads (NaN / Infinity read as floats)
inline J loads(const std::string &text) {
  // nlohmann does not read NaN: map the bare tokens to a sentinel string first, outside strings
  std::string t;
  t.reserve(text.size());
  bool in_str = false, escp = false;
  for(size_t i = 0; i < text.size(); i++) {
    char c = text[i];
    if(in_str) { t += c; if(escp) escp = false; else if(c == '\\') escp = true; else if(c == '"') in_str = false; continue; }
    if(c == '"') { in_str = true; t += c; continue; }
    if(text.compare(i, 3, "NaN") == 0) { t += "\"\\u0000NaN\""; i += 2; continue; }
    if(text.compare(i, 9, "-Infinity") == 0) { t += "\"\\u0000-Inf\""; i += 8; continue; }
    if(text.compare(i, 8, "Infinity") == 0) { t += "\"\\u0000Inf\""; i += 7; continue; }
    t += c;
  }
  J j = J::parse(t);
  std::function<void(J &)> fix = [&](J &x) {
    if(x.is_string()) {
      const std::string &s = x.get_ref<const std::string &>();
      if(!s.empty() && s[0] == '\0') {
        if(s == std::string("\0NaN", 4)) x = std::nan("");
        else if(s == std::string("\0Inf", 4)) x = INFINITY;
        else if(s == std::string("\0-Inf", 5)) x = -INFINITY;
      }
    } else if(x.is_structured()) for(auto &y : x) fix(y);
  };
  fix(j);
  return j;
}

inline bool read_file(const std::string &path, std::string &out) {
  std::ifstream f(path, std::ios::binary);
  if(!f) return false;
  std::stringstream ss; ss << f.rdbuf(); out = ss.str();
  return true;
}

// ---- storage.py: public files and atomic writes
inline bool is_public(const fs::path &p) {
  std::vector<std::string> parts;
  for(auto &x : p) parts.push_back(x.string());
  for(auto &x : parts) if(x == "archive" || x == "proc") return false;
  for(size_t i = 0; i < parts.size(); i++) if(parts[i] == "var" && !(i == 1 && parts[0] == "/")) return false;
  return true;
}
inline const std::regex &public_banned() {
  static const std::regex re(R"((^|[^a-zA-Z])(news|headlines?|articles?)|up_lot|up_little|down_little|down_lot|dumped|explode|surge|(^|[^a-zA-Z])sources?:)",
                             std::regex::icase);
  return re;
}
// the public text check's log (storage.public_text logs a WARNING; the programs point it at their own log). logger is
// the Python module's logger name: osa_hold.storage (TAM / FAM plans), osa_tam.storage, osa_fam.storage
struct PublicCheck {
  std::string logger = "osa_hold.storage";
  std::function<void(const std::string &, const std::string &, const std::string &)> log;   // (level, logger, message)
};
inline PublicCheck &public_check() { static PublicCheck c; return c; }
// the UTF-8 byte offset `n` characters before / after `pos` (Python slices count characters)
inline size_t utf8_back(const std::string &t, size_t pos, int n) {
  while(n > 0 && pos > 0) { pos--; while(pos > 0 && ((unsigned char)t[pos] & 0xC0) == 0x80) pos--; n--; }
  return pos;
}
inline size_t utf8_fwd(const std::string &t, size_t pos, int n) {
  while(n > 0 && pos < t.size()) { pos++; while(pos < t.size() && ((unsigned char)t[pos] & 0xC0) == 0x80) pos++; n--; }
  return pos;
}
// storage.public_text: <article> card markup as <div>; a banned word left in a public file is logged as a WARNING, and
// with OSA_PUBLIC_STRICT=1 (the tests) the write fails (std::runtime_error), so it is never silently published
inline std::string public_text(std::string text, const fs::path &path) {
  static const std::regex art("<(/?)article\\b");
  text = std::regex_replace(text, art, "<$1div");
  std::smatch m;
  if(std::regex_search(text, m, public_banned())) {
    size_t start = (size_t)m.position(0) + (m[1].matched ? (size_t)m.length(1) : 0) + (m[3].matched ? (size_t)m.length(3) : 0);
    size_t end = (size_t)(m.position(0) + m.length(0));
    std::string word = text.substr(start, end - start);
    size_t a = utf8_back(text, start, 40), b = utf8_fwd(text, end, 40);
    std::string where = text.substr(a, b - a);
    for(auto &c : where) if(c == '\n') c = ' ';
    std::string msg = "public file " + path.string() + ": '" + word + "' in ..." + where + "...";
    const char *strict = std::getenv("OSA_PUBLIC_STRICT");
    if(strict && std::string(strict) == "1") throw std::runtime_error(msg);
    auto &pc = public_check();
    if(pc.log) pc.log("WARNING", pc.logger, msg);
    else fprintf(stderr, "WARNING [%s] %s\n", pc.logger.c_str(), msg.c_str());
  }
  return text;
}
inline void atomic_write(const fs::path &path, std::string text) {
  std::string ext = path.extension().string();
  for(auto &c : ext) c = (char)std::tolower((unsigned char)c);
  if(is_public(path) && (ext == ".html" || ext == ".htm" || ext == ".json" || ext == ".csv" || ext == ".txt" || ext == ".md"))
    text = public_text(text, path);
  std::error_code ec;
  fs::create_directories(path.parent_path(), ec);
  std::string tmpl = (path.parent_path() / ("." + path.filename().string() + ".XXXXXX")).string();
  std::vector<char> b(tmpl.begin(), tmpl.end());
  b.push_back(0);
  int fd = mkstemp(b.data());
  if(fd < 0) throw std::runtime_error("cannot write " + path.string());
  size_t off = 0;
  while(off < text.size()) { ssize_t n = ::write(fd, text.data() + off, text.size() - off); if(n <= 0) { ::close(fd); unlink(b.data()); throw std::runtime_error("cannot write " + path.string()); } off += (size_t)n; }
  ::close(fd);
  chmod(b.data(), 0644);
  if(rename(b.data(), path.c_str()) != 0) { unlink(b.data()); throw std::runtime_error("cannot write " + path.string()); }
}

// storage.internal_twin: <root>/var/internal/<path under root> for a file under screeners / profiles / data/fam
inline std::optional<fs::path> internal_twin(const fs::path &path) {
  std::vector<std::string> parts;
  for(auto &x : path) parts.push_back(x.string());
  for(size_t i = 0; i < parts.size(); i++) {
    if(parts[i] == "screeners" || parts[i] == "profiles" || (parts[i] == "data" && i + 1 < parts.size() && parts[i + 1] == "fam")) {
      fs::path root;
      for(size_t k = 0; k < i; k++) root /= parts[k];
      fs::path nw = root / "var" / "internal", old = root / "proc" / "internal";
      std::error_code ec;
      fs::path base = (fs::exists(nw, ec) || !fs::exists(old, ec)) ? nw : old;
      fs::path rest;
      for(size_t k = i; k < parts.size(); k++) rest /= parts[k];
      return base / rest;
    }
  }
  return std::nullopt;
}
inline fs::path full_path(const fs::path &path) {
  auto t = internal_twin(path);
  std::error_code ec;
  return t && fs::exists(*t, ec) ? *t : path;
}

}  // namespace hold

#endif
