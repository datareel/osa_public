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

// news_apis.cpp - the news API stack in C++: framework.py (settings, keys, budget, the guard, fetch() of the three
// kinds) and every API of apis/__init__.py REGISTRY in its order. Same URLs, the same query parameters in the same
// order, the same items (items.make_item in news_items.cpp) and the same error texts as the Python modules.
// Yahoo (yfinance) runs as a Python child: python/osa_news/osa_news/cpp_child.py.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include "news_apis.h"

#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <sys/stat.h>
#include <sys/prctl.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <set>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <sstream>
#include <thread>

#include "news_store.h"
#include "news_email.h"
#include "gxsimap.h"

namespace osan {

std::function<void(const std::string &, const std::string &)> news_api_log =
    [](const std::string &level, const std::string &msg) { std::fprintf(stderr, "%s %s\n", level.c_str(), msg.c_str()); };

// ------------------------------------------------------------------------------------------------------------
// Python value helpers
// ------------------------------------------------------------------------------------------------------------
namespace {

bool truthy(const ojson &v) {
  if (v.is_null()) return false;
  if (v.is_boolean()) return v.get<bool>();
  if (v.is_number_integer()) return v.get<long long>() != 0;
  if (v.is_number_unsigned()) return v.get<unsigned long long>() != 0;
  if (v.is_number_float()) return v.get<double>() != 0.0;
  if (v.is_string()) return !v.get_ref<const std::string &>().empty();
  if (v.is_array() || v.is_object()) return !v.empty();
  return true;
}

std::string float_repr(double d) {
  if (std::isnan(d)) return "nan";
  if (std::isinf(d)) return d > 0 ? "inf" : "-inf";
  return ojson(d).dump();
}

std::string str_repr(const std::string &s) {
  bool sq = s.find('\'') != std::string::npos, dq = s.find('"') != std::string::npos;
  char q = (sq && !dq) ? '"' : '\'';
  std::string out(1, q);
  for (unsigned char c : s) {
    if (c == (unsigned char)q || c == '\\') { out += '\\'; out += (char)c; }
    else if (c == '\n') out += "\\n";
    else if (c == '\r') out += "\\r";
    else if (c == '\t') out += "\\t";
    else if (c < 0x20 || c == 0x7f) { char b[8]; std::snprintf(b, sizeof b, "\\x%02x", c); out += b; }
    else out += (char)c;
  }
  out += q;
  return out;
}

std::string pyrepr(const ojson &v);

// str() of a JSON value the way Python prints the parsed value
std::string pystr(const ojson &v) {
  if (v.is_string()) return v.get<std::string>();
  return pyrepr(v);
}

std::string pyrepr(const ojson &v) {
  if (v.is_null()) return "None";
  if (v.is_boolean()) return v.get<bool>() ? "True" : "False";
  if (v.is_number_integer()) return std::to_string(v.get<long long>());
  if (v.is_number_unsigned()) return std::to_string(v.get<unsigned long long>());
  if (v.is_number_float()) return float_repr(v.get<double>());
  if (v.is_string()) return str_repr(v.get<std::string>());
  if (v.is_array()) {
    std::string out = "[";
    bool first = true;
    for (auto &x : v) { if (!first) out += ", "; first = false; out += pyrepr(x); }
    return out + "]";
  }
  std::string out = "{";
  bool first = true;
  for (auto it = v.begin(); it != v.end(); ++it) {
    if (!first) out += ", ";
    first = false;
    out += str_repr(it.key()) + ": " + pyrepr(it.value());
  }
  return out + "}";
}

// `value or dflt` as text
std::string or_str(const ojson &v, const std::string &dflt) { return truthy(v) ? pystr(v) : dflt; }

const ojson &jnull() {
  static const ojson n;
  return n;
}

// d.get(k) of a dict (null when missing or not a dict)
const ojson &jget(const ojson &d, const char *k) {
  if (!d.is_object()) return jnull();
  auto it = d.find(k);
  return it == d.end() ? jnull() : *it;
}

std::string sget(const ojson &d, const char *k, const std::string &dflt = "") { return or_str(jget(d, k), dflt); }

// d.get(k, dflt) of a parse_feed record (strings)
std::string fget(const ojson &d, const char *k) {
  const ojson &v = jget(d, k);
  return v.is_string() ? v.get<std::string>() : (v.is_null() ? "" : pystr(v));
}

std::string upper(const std::string &s) { return py_upper(s); }

// json.dumps with the default separators (', ', ': ') or compact, ensure_ascii True
void dump_ascii_str(const std::string &s, std::string &out) {
  out += '"';
  size_t i = 0;
  while (i < s.size()) {
    unsigned char c = s[i];
    unsigned cp = 0;
    int len = 1;
    if (c < 0x80) cp = c;
    else if ((c >> 5) == 6 && i + 1 < s.size()) { cp = ((c & 0x1f) << 6) | (s[i + 1] & 0x3f); len = 2; }
    else if ((c >> 4) == 14 && i + 2 < s.size()) { cp = ((c & 0x0f) << 12) | ((s[i + 1] & 0x3f) << 6) | (s[i + 2] & 0x3f); len = 3; }
    else if ((c >> 3) == 30 && i + 3 < s.size()) {
      cp = ((c & 0x07) << 18) | ((s[i + 1] & 0x3f) << 12) | ((s[i + 2] & 0x3f) << 6) | (s[i + 3] & 0x3f);
      len = 4;
    } else cp = 0xfffd;
    i += len;
    char b[16];
    if (cp == '"') out += "\\\"";
    else if (cp == '\\') out += "\\\\";
    else if (cp == '\n') out += "\\n";
    else if (cp == '\r') out += "\\r";
    else if (cp == '\t') out += "\\t";
    else if (cp == '\b') out += "\\b";
    else if (cp == '\f') out += "\\f";
    else if (cp < 0x20 || (cp >= 0x7f && cp < 0x10000)) {
      if (cp < 0x7f) std::snprintf(b, sizeof b, "\\u%04x", cp), out += b;
      else std::snprintf(b, sizeof b, "\\u%04x", cp), out += b;
    } else if (cp >= 0x10000) {
      unsigned v = cp - 0x10000;
      std::snprintf(b, sizeof b, "\\u%04x\\u%04x", 0xd800 + (v >> 10), 0xdc00 + (v & 0x3ff));
      out += b;
    } else out += (char)cp;
  }
  out += '"';
}

void py_dump(const ojson &v, std::string &out, const char *item_sep, const char *key_sep) {
  if (v.is_string()) { dump_ascii_str(v.get<std::string>(), out); return; }
  if (v.is_null()) { out += "null"; return; }
  if (v.is_boolean()) { out += v.get<bool>() ? "true" : "false"; return; }
  if (v.is_number_float()) {
    double d = v.get<double>();
    out += std::isnan(d) ? "NaN" : std::isinf(d) ? (d > 0 ? "Infinity" : "-Infinity") : float_repr(d);
    return;
  }
  if (v.is_number()) { out += v.dump(); return; }
  if (v.is_array()) {
    out += '[';
    bool first = true;
    for (auto &x : v) { if (!first) out += item_sep; first = false; py_dump(x, out, item_sep, key_sep); }
    out += ']';
    return;
  }
  out += '{';
  bool first = true;
  for (auto it = v.begin(); it != v.end(); ++it) {
    if (!first) out += item_sep;
    first = false;
    dump_ascii_str(it.key(), out);
    out += key_sep;
    py_dump(it.value(), out, item_sep, key_sep);
  }
  out += '}';
}

std::string py_dumps_default(const ojson &v) {
  std::string out;
  py_dump(v, out, ", ", ": ");
  return out;
}

// bytes repr of body[:80] (b'...')
std::string bytes_repr(const std::string &b) {
  bool sq = b.find('\'') != std::string::npos, dq = b.find('"') != std::string::npos;
  char q = (sq && !dq) ? '"' : '\'';
  std::string out = "b";
  out += q;
  for (unsigned char c : b) {
    if (c == (unsigned char)q || c == '\\') { out += '\\'; out += (char)c; }
    else if (c == '\n') out += "\\n";
    else if (c == '\r') out += "\\r";
    else if (c == '\t') out += "\\t";
    else if (c < 0x20 || c >= 0x7f) { char x[8]; std::snprintf(x, sizeof x, "\\x%02x", c); out += x; }
    else out += (char)c;
  }
  out += q;
  return out;
}

// bytes.decode('utf-8'[-sig], errors='replace')
std::string decode_utf8(const std::string &b, bool sig, bool strict) {
  size_t i = 0;
  if (sig && b.size() >= 3 && (unsigned char)b[0] == 0xef && (unsigned char)b[1] == 0xbb && (unsigned char)b[2] == 0xbf)
    i = 3;
  std::string out;
  out.reserve(b.size());
  while (i < b.size()) {
    unsigned char c = b[i];
    int len = 0;
    unsigned lo = 0x80, hi = 0xbf;
    if (c < 0x80) { out += (char)c; ++i; continue; }
    if (c >= 0xc2 && c <= 0xdf) len = 2;
    else if (c >= 0xe0 && c <= 0xef) { len = 3; if (c == 0xe0) lo = 0xa0; if (c == 0xed) hi = 0x9f; }
    else if (c >= 0xf0 && c <= 0xf4) { len = 4; if (c == 0xf0) lo = 0x90; if (c == 0xf4) hi = 0x8f; }
    if (!len) {
      if (strict) throw PyError("UnicodeDecodeError", "'utf-8' codec can't decode byte at position " + std::to_string(i) + ": invalid start byte");
      out += "\xef\xbf\xbd";
      ++i;
      continue;
    }
    // maximal valid prefix (CPython replaces it with one U+FFFD)
    size_t j = i + 1;
    int k = 1;
    bool ok = true;
    for (; k < len; ++k, ++j) {
      if (j >= b.size()) { ok = false; break; }
      unsigned char d = b[j];
      unsigned l2 = k == 1 ? lo : 0x80, h2 = k == 1 ? hi : 0xbf;
      if (d < l2 || d > h2) { ok = false; break; }
    }
    if (ok) { out.append(b, i, len); i += len; }
    else {
      if (strict) throw PyError("UnicodeDecodeError", "'utf-8' codec can't decode byte at position " + std::to_string(i) + ": invalid continuation byte");
      out += "\xef\xbf\xbd";
      i = j;
    }
  }
  return out;
}

ojson parse_json_text(const std::string &text) {
  try {
    return ojson::parse(text);
  } catch (const std::exception &e) {
    throw PyError("JSONDecodeError", e.what());
  }
}

double mono() {
  return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
}

std::string env(const char *k) {
  const char *v = std::getenv(k);
  return v ? v : "";
}

std::string home() { return env("HOME"); }

std::vector<std::string> str_list(const ojson &v) {
  std::vector<std::string> out;
  if (v.is_array())
    for (auto &x : v)
      if (x.is_string()) out.push_back(x.get<std::string>());
  return out;
}

bool read_file(const std::string &path, std::string &out) {
  std::ifstream f(path, std::ios::binary);
  if (!f) return false;
  std::ostringstream ss;
  ss << f.rdbuf();
  out = ss.str();
  return true;
}

bool write_replace(const std::string &path, const std::string &text) {
  std::string tmp = path + ".tmp";
  {
    std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
    if (!f) return false;
    f << text;
    if (!f) return false;
  }
  return std::rename(tmp.c_str(), path.c_str()) == 0;
}

void makedirs(const std::string &path) {
  std::string cur;
  for (size_t i = 0; i <= path.size(); ++i) {
    if (i == path.size() || path[i] == '/') {
      if (!cur.empty()) mkdir(cur.c_str(), 0777);
    }
    if (i < path.size()) cur += path[i];
  }
}

std::string dirname_of(const std::string &p) {
  size_t s = p.rfind('/');
  return s == std::string::npos ? "." : (s == 0 ? "/" : p.substr(0, s));
}

// Python str.split() (white space runs)
std::vector<std::string> ws_split(const std::string &s) {
  std::vector<std::string> out;
  std::string cur;
  std::string t = s;
  // Unicode white space (str.isspace) as UTF-8: turn each into a plain space first
  static const char *uni[] = {"\xc2\x85", "\xc2\xa0", "\xe1\x9a\x80", "\xe2\x80\x80", "\xe2\x80\x81", "\xe2\x80\x82",
                              "\xe2\x80\x83", "\xe2\x80\x84", "\xe2\x80\x85", "\xe2\x80\x86", "\xe2\x80\x87",
                              "\xe2\x80\x88", "\xe2\x80\x89", "\xe2\x80\x8a", "\xe2\x80\xa8", "\xe2\x80\xa9",
                              "\xe2\x80\xaf", "\xe2\x81\x9f", "\xe3\x80\x80"};
  for (auto u : uni) {
    size_t p = 0, n = std::strlen(u);
    while ((p = t.find(u, p)) != std::string::npos) t.replace(p, n, " ");
  }
  for (unsigned char c : t) {
    bool w = c == ' ' || (c >= 0x09 && c <= 0x0d) || (c >= 0x1c && c <= 0x1f);
    if (w) { if (!cur.empty()) out.push_back(cur), cur.clear(); }
    else cur += (char)c;
  }
  if (!cur.empty()) out.push_back(cur);
  return out;
}

std::string join(const std::vector<std::string> &v, const std::string &sep) {
  std::string out;
  for (size_t i = 0; i < v.size(); ++i) out += (i ? sep : "") + v[i];
  return out;
}

// s[:n] in code points
std::string cp_prefix(const std::string &s, size_t n) {
  size_t i = 0, k = 0;
  while (i < s.size() && k < n) {
    unsigned char c = s[i];
    i += c < 0x80 ? 1 : (c >> 5) == 6 ? 2 : (c >> 4) == 14 ? 3 : (c >> 3) == 30 ? 4 : 1;
    ++k;
  }
  return s.substr(0, std::min(i, s.size()));
}

std::string replace_str(std::string s, const std::string &a, const std::string &b) {
  size_t p = 0;
  while ((p = s.find(a, p)) != std::string::npos) { s.replace(p, a.size(), b); p += b.size(); }
  return s;
}

bool starts_with(const std::string &s, const std::string &p) { return s.compare(0, p.size(), p) == 0; }

void add(ApiResult &res, const std::optional<ojson> &item) {
  if (item) res.items.push_back(*item);
}

// make_item with a JSON title / time
std::optional<ojson> item_of(const std::string &api, const ojson &title, const ojson &when,
                             const std::vector<std::string> &symbols, const std::string &url,
                             const std::string &summary, const std::string &publisher, const std::string &kind = "news",
                             const std::vector<std::string> *tags = nullptr, const ojson *extra = nullptr) {
  return make_item(api, or_str(title, ""), When::from_json(when), symbols, url, summary, publisher, kind, tags, 0,
                   extra);
}

}  // namespace

std::string py_error_type(const std::exception &e) {
  if (dynamic_cast<const HttpError *>(&e)) return "HttpError";
  if (dynamic_cast<const ApiError *>(&e)) return "ApiError";
  if (auto p = dynamic_cast<const PyError *>(&e)) return p->type;
  if (dynamic_cast<const FormattedError *>(&e)) return "";
  return "RuntimeError";
}

std::string py_error_text(const std::exception &e) {
  std::string t = py_error_type(e);
  return t.empty() ? std::string(e.what()) : t + ": " + e.what();
}

// ------------------------------------------------------------------------------------------------------------
// framework.py
// ------------------------------------------------------------------------------------------------------------
static ojson base_defaults() {
  return ojson::parse(R"({"enabled": true, "poll_sec": 300, "slow_poll_sec": 3600, "rate_per_min": 30,
    "batch_size": 1, "max_symbols": 50, "timeout_sec": 20, "lookback_hours": 72, "sip_direct": false,
    "max_requests_per_day": 0})");
}

static std::string api_dir(const std::string &name, const std::string &data) { return news_root(data) + "/" + name; }

static ojson load_settings(const std::string &name, const ojson &defaults, const std::string &data) {
  ojson out = base_defaults();
  for (auto it = defaults.begin(); it != defaults.end(); ++it) out[it.key()] = it.value();
  std::string path = api_dir(name, data) + "/api_settings.json";
  std::string text;
  struct stat st;
  if (stat(path.c_str(), &st) != 0) return out;
  ojson mine;
  bool ok = read_file(path, text);
  if (ok) {
    try {
      mine = ojson::parse(decode_utf8(text, false, true));
    } catch (const std::exception &e) {
      ok = false;
      news_api_log("WARNING", name + ": bad settings file " + path + " (" + e.what() + "): using the defaults");
      return out;
    }
  }
  if (!ok || !mine.is_object()) {
    news_api_log("WARNING", name + ": bad settings file " + path + ": using the defaults");
    return out;
  }
  std::vector<std::string> unknown;
  for (auto it = mine.begin(); it != mine.end(); ++it)
    if (!out.contains(it.key()) && it.key().rfind('_', 0) != 0) unknown.push_back(it.key());
  std::sort(unknown.begin(), unknown.end());
  if (!unknown.empty()) news_api_log("WARNING", name + ": unknown settings ignored: " + join(unknown, ", "));
  for (auto it = mine.begin(); it != mine.end(); ++it)
    if (out.contains(it.key())) out[it.key()] = it.value();
  return out;
}

double NewsApi::setting_num(const std::string &k, double dflt) const {
  auto it = settings.find(k);
  if (it == settings.end() || !truthy(*it)) return dflt;
  if (it->is_number()) return it->get<double>();
  if (it->is_boolean()) return 1;
  if (it->is_string()) {
    try { return std::stod(it->get<std::string>()); } catch (...) {}
    throw PyError("ValueError", "could not convert string to float: " + str_repr(it->get<std::string>()));
  }
  return dflt;
}

bool NewsApi::setting_bool(const std::string &k, bool dflt) const {
  auto it = settings.find(k);
  return it == settings.end() ? dflt : truthy(*it);
}

// owner 12/10/2026, no plaintext keys: the key comes from the environment only (the wrappers load the encrypted
// secrets store, automate/osa_keys.sh news). The old plain dev file ($OSA_NEWS_ENV, default in ~/.config/osa) is refused
// when it is there or asked for, once per process, with the migration command; the file is never read.
std::string NewsApi::secret(const std::string &key) const {
  static bool told = false;
  if (!told) {
    std::string path = env("OSA_NEWS_ENV");
    if (path.empty()) path = home() + "/.config/osa/news_keys.env";   // plain-key-refusal
    struct stat st;
    bool there = lstat(path.c_str(), &st) == 0;
    if (there || env("OSA_NEWS_ENV_FILE") == "1") {                    // plain-key-refusal
      told = true;
      news_api_log("ERROR", "plaintext key file refused (news keys): " + path +
                                "; move the keys into the encrypted secrets store: automate/osa_key_files_migrate.sh --dry-run, "
                                "then automate/osa_key_files_migrate.sh");
    }
  }
  return py_strip(env(key.c_str()));
}

std::vector<std::string> NewsApi::secret_values() const {
  std::vector<std::string> out;
  for (auto &k : keys) {
    std::string v = secret(k);
    if (!v.empty()) out.push_back(v);
  }
  return out;
}

int NewsApi::budget_used() {
  std::string text;
  if (!read_file(api_dir(name, data) + "/budget.json", text)) return 0;
  try {
    ojson doc = ojson::parse(text);
    if (!doc.is_object()) return 0;
    if (jget(doc, "day") != ojson(utc_strftime(utc_now(), "%Y-%m-%d"))) return 0;
    const ojson &c = jget(doc, "count");
    return truthy(c) && c.is_number() ? (int)c.get<double>() : 0;
  } catch (...) {
    return 0;
  }
}

double NewsApi::budget_left() {
  int cap = (int)setting_num("max_requests_per_day", 0);
  return cap <= 0 ? INFINITY : std::max(0, cap - budget_used());
}

void NewsApi::spend(int n) {
  if ((int)setting_num("max_requests_per_day", 0) <= 0) return;
  std::string path = api_dir(name, data) + "/budget.json";
  makedirs(dirname_of(path));
  ojson doc = ojson::object();
  doc["day"] = utc_strftime(utc_now(), "%Y-%m-%d");
  doc["count"] = budget_used() + n;
  write_replace(path, py_dumps_default(doc));
}

std::string NewsApi::available() {
  if (!implemented) return "not implemented (framework only)";
  if (!setting_bool("enabled", true)) return "disabled in its api_settings.json";
  std::vector<std::string> missing;
  for (auto &k : keys)
    if (secret(k).empty()) missing.push_back(k);
  if (!missing.empty()) return "no key (" + join(missing, ", ") + ")";
  if (budget_left() <= 0)
    return "daily budget of " + pystr(jget(settings, "max_requests_per_day")) + " requests spent";
  return configured();
}

std::string NewsApi::get(const std::string &url_in, const std::vector<std::pair<std::string, std::string>> &headers,
                         const std::vector<std::pair<std::string, std::string>> &params) {
  std::string url = url_in;
  if (!params.empty()) url += std::string(url.find('?') != std::string::npos ? "&" : "?") + urlencode_params(params);
  std::vector<std::pair<std::string, std::string>> hdrs = {{"User-Agent", user_agent()},
                                                          {"Accept-Encoding", "gzip, deflate"}};
  for (auto &h : headers) {
    bool done = false;
    for (auto &x : hdrs)
      if (x.first == h.first) { x.second = h.second; done = true; }
    if (!done) hdrs.push_back(h);
  }
  if (!no_rate && !transport) {
    double rate = 0;
    try { rate = setting_num("rate_per_min", 0); } catch (...) {}
    double gap = rate > 0 ? 60.0 / rate : 0.0, wait = 0;
    {
      std::lock_guard<std::mutex> g(rate_mu_);
      double now = mono(), at = std::max(now, rate_next_);
      rate_next_ = at + gap;
      wait = at - now;
    }
    if (wait > 0) std::this_thread::sleep_for(std::chrono::duration<double>(wait));
  }
  double timeout = setting_num("timeout_sec", 20);
  HttpResponse r;
  try {
    r = transport ? transport(url, hdrs, timeout) : curl_get(url, hdrs, timeout);
    if (!transport) decode_body(r, url);
  } catch (const HttpError &e) {
    throw HttpError(redact(e.what(), secret_values()), e.status);
  }
  return r.body;
}

ojson NewsApi::get_json(const std::string &url, const std::vector<std::pair<std::string, std::string>> &headers,
                        const std::vector<std::pair<std::string, std::string>> &params) {
  std::vector<std::pair<std::string, std::string>> h = {{"Accept", "application/json"}};
  for (auto &x : headers) {
    bool done = false;
    for (auto &y : h)
      if (y.first == x.first) { y.second = x.second; done = true; }
    if (!done) h.push_back(x);
  }
  std::string body = get(url, h, params);
  try {
    return ojson::parse(decode_utf8(body, true, false));
  } catch (const nlohmann::json::exception &) {
    throw ApiError(name + ": answer is not JSON (" + bytes_repr(body.substr(0, 80)) + ")");
  }
}

void NewsApi::guard(ApiResult &res, const std::string &what, const std::function<void()> &call) {
  if (budget_left() <= 0) return;
  spend();
  res.requests += 1;
  try {
    call();
  } catch (const HttpError &e) {
    res.errors.emplace_back(what, redact(py_error_text(e), secret_values()));
  } catch (const ApiError &e) {
    res.errors.emplace_back(what, redact(py_error_text(e), secret_values()));
  } catch (const PyError &e) {
    static const std::set<std::string> caught = {"ValueError", "KeyError", "TypeError", "ParseError",
                                                 "JSONDecodeError", "UnicodeDecodeError"};
    if (!caught.count(e.type)) throw;
    res.errors.emplace_back(what, redact(py_error_text(e), secret_values()));
  }
}

ApiResult NewsApi::fetch(std::vector<std::string> symbols_in, double since) {
  ApiResult res;
  if (!implemented) throw PyError("NotImplementedError", name + ": framework only");
  if (since <= 0) since = utc_now() - setting_num("lookback_hours", 72) * 3600.0;
  std::vector<std::string> symbols;
  for (auto &s : symbols_in)
    if (std::find(symbols.begin(), symbols.end(), s) == symbols.end()) symbols.push_back(s);
  res.symbols = symbols;
  if (kind == "market_wide") {
    guard(res, "", [&] { fetch_market(res, since); });
  } else if (kind == "batch") {
    size_t size = (size_t)std::max(1.0, std::floor(setting_num("batch_size", 1)));
    for (size_t i = 0; i < symbols.size(); i += size) {
      if (cancel) break;
      std::vector<std::string> chunk(symbols.begin() + i, symbols.begin() + std::min(symbols.size(), i + size));
      guard(res, join(chunk, ","), [&] { fetch_batch(res, chunk, since); });
    }
  } else {
    for (auto &s : symbols) {
      if (cancel) break;
      guard(res, s, [&] { fetch_symbol(res, s, since); });
    }
  }
  if (!res.errors.empty() && res.items.empty() && (int)res.errors.size() >= std::max(1, res.requests))
    throw ApiError(name + ": every request failed, the last: " + res.errors.back().second);
  return res;
}

// ------------------------------------------------------------------------------------------------------------
// The APIs
// ------------------------------------------------------------------------------------------------------------
namespace {

std::set<std::string> wanted_of(const std::vector<std::string> &symbols) {
  std::set<std::string> w;
  for (auto &s : symbols) w.insert(upper(s));
  return w;
}

// ---- finviz ----
// csv.reader (the excel dialect, strict off) over io.StringIO(text)
std::vector<std::vector<std::string>> csv_rows(const std::string &text) {
  std::vector<std::vector<std::string>> rows;
  std::vector<std::string> fields;
  std::string field;
  enum { START_RECORD, START_FIELD, IN_FIELD, IN_QUOTED, QUOTE_IN_QUOTED, EAT_CRNL } state = START_RECORD;
  auto save = [&] { fields.push_back(field); field.clear(); };
  auto finish = [&](char c) { rows.push_back(fields); fields.clear(); state = c == '\r' ? EAT_CRNL : START_RECORD; };
  for (size_t i = 0; i < text.size(); ++i) {
    char c = text[i];
    switch (state) {
      case EAT_CRNL:
        state = START_RECORD;
        if (c == '\n') break;
        // fall through
      case START_RECORD:
        if (c == '\n' || c == '\r') { rows.push_back({}); state = c == '\r' ? EAT_CRNL : START_RECORD; break; }
        state = START_FIELD;
        // fall through
      case START_FIELD:
        if (c == '\n' || c == '\r') { save(); finish(c); }
        else if (c == '"') state = IN_QUOTED;
        else if (c == ',') save();
        else { field += c; state = IN_FIELD; }
        break;
      case IN_FIELD:
        if (c == '\n' || c == '\r') { save(); finish(c); }
        else if (c == ',') { save(); state = START_FIELD; }
        else field += c;
        break;
      case IN_QUOTED:
        if (c == '"') state = QUOTE_IN_QUOTED;
        else field += c;
        break;
      case QUOTE_IN_QUOTED:
        if (c == '"') { field += '"'; state = IN_QUOTED; }
        else if (c == ',') { save(); state = START_FIELD; }
        else if (c == '\n' || c == '\r') { save(); finish(c); }
        else { field += c; state = IN_FIELD; }
        break;
    }
  }
  if (state != START_RECORD && state != EAT_CRNL) {
    save();
    rows.push_back(fields);
  }
  return rows;
}

// csv.DictReader rows: {field: value}, a missing field is absent (restval None)
std::vector<std::map<std::string, std::string>> dict_rows(const std::string &text) {
  auto rows = csv_rows(text);
  std::vector<std::map<std::string, std::string>> out;
  if (rows.empty()) return out;
  std::vector<std::string> names = rows[0];
  for (size_t r = 1; r < rows.size(); ++r) {
    if (rows[r].empty()) continue;
    std::map<std::string, std::string> d;
    for (size_t i = 0; i < names.size() && i < rows[r].size(); ++i) d[names[i]] = rows[r][i];
    out.push_back(d);
  }
  return out;
}

std::string rget(const std::map<std::string, std::string> &r, const char *k) {
  auto it = r.find(k);
  return it == r.end() ? "" : it->second;
}

struct Finviz : NewsApi {
  Finviz() {
    name = "finviz"; title = "Finviz Elite news export"; kind = "batch"; keys = {"FINVIZ_AUTH_TOKEN"};
  }
  static ojson defaults() {
    return ojson::parse(R"({"poll_sec": 60, "slow_poll_sec": 1800, "rate_per_min": 30, "batch_size": 10,
      "max_symbols": 400, "timeout_sec": 30, "sip_direct": true})");
  }
  void fetch_batch(ApiResult &res, const std::vector<std::string> &symbols, double since) override {
    std::string body = get("https://elite.finviz.com/news_export.ashx", {},
                           {{"v", "3"}, {"t", join(symbols, ",")}, {"auth", secret("FINVIZ_AUTH_TOKEN")}});
    for (auto &i : parse(body, symbols, since)) res.items.push_back(i);
  }
  static std::vector<ojson> parse(const std::string &body, const std::vector<std::string> &symbols, double since) {
    std::string text = decode_utf8(body, true, false);
    size_t a = 0;
    while (a < text.size() && std::isspace((unsigned char)text[a])) ++a;
    if (a < text.size() && text[a] == '<')
      throw ApiError("finviz: an HTML page instead of the CSV export (token expired or not Elite?)");
    auto wanted = wanted_of(symbols);
    std::vector<ojson> out;
    std::string since_s = utc_strftime(since, "%Y-%m-%dT%H:%M:%SZ");
    for (auto &row : dict_rows(text)) {
      std::vector<std::string> tickers;
      std::string tk = rget(row, "Ticker");
      size_t p = 0;
      while (p <= tk.size()) {
        size_t q = tk.find(',', p);
        if (q == std::string::npos) q = tk.size();
        std::string t = py_strip(tk.substr(p, q - p));
        if (!t.empty()) tickers.push_back(upper(t));
        p = q + 1;
      }
      if (!wanted.empty()) {
        if (!tickers.empty()) {
          std::vector<std::string> keep;
          for (auto &t : tickers)
            if (wanted.count(t)) keep.push_back(t);
          tickers = keep;
        } else if (wanted.size() == 1) {
          tickers = {*wanted.begin()};
        }
      }
      std::string cat = py_lower(rget(row, "Category"));
      auto item = make_item("finviz", rget(row, "Title"), When::of_text(rget(row, "Date")), tickers, rget(row, "Url"),
                            "", rget(row, "Source"), cat == "press release" ? "press_release" : "news");
      if (item && (*item)["time"].get<std::string>() >= since_s) out.push_back(*item);
    }
    return out;
  }
};

// ---- benzinga ----
std::string kind_of(const ojson &channels) {
  std::vector<std::string> names;
  if (channels.is_array())
    for (auto &c : channels) names.push_back(c.is_object() ? pystr(c.contains("name") ? c["name"] : ojson("")) : pystr(c));
  std::string n = py_lower(join(names, " "));
  if (n.find("analyst") != std::string::npos || n.find("price target") != std::string::npos ||
      n.find("upgrades") != std::string::npos || n.find("downgrades") != std::string::npos)
    return "analyst";
  if (n.find("press release") != std::string::npos) return "press_release";
  return "news";
}

struct Benzinga : NewsApi {
  Benzinga() { name = "benzinga"; title = "Benzinga news API"; kind = "batch"; keys = {"BENZINGA_API_KEY"}; }
  static ojson defaults() {
    return ojson::parse(R"({"poll_sec": 60, "slow_poll_sec": 900, "rate_per_min": 30, "batch_size": 50,
      "max_symbols": 500, "sip_direct": true})");
  }
  void fetch_batch(ApiResult &res, const std::vector<std::string> &symbols, double since) override {
    ojson data = get_json("https://api.benzinga.com/api/v2/news", {},
                          {{"token", secret("BENZINGA_API_KEY")}, {"tickers", join(symbols, ",")}, {"pageSize", "100"},
                           {"displayOutput", "abstract"}, {"dateFrom", utc_strftime(since, "%Y-%m-%d")}});
    for (auto &i : parse(data, symbols)) res.items.push_back(i);
  }
  static std::vector<ojson> parse(ojson data, const std::vector<std::string> &symbols) {
    if (data.is_object()) {
      if (truthy(jget(data, "error")) || truthy(jget(data, "message")))
        throw ApiError("benzinga: " + (truthy(jget(data, "error")) ? pystr(data["error"]) : pystr(data["message"])));
      ojson d = truthy(jget(data, "data")) ? data["data"] : truthy(jget(data, "news")) ? data["news"] : ojson::array();
      data = d;
    }
    auto wanted = wanted_of(symbols);
    std::vector<ojson> out;
    if (!data.is_array()) return out;
    for (auto &n : data) {
      if (!n.is_object()) continue;
      std::vector<std::string> tickers;
      const ojson &stocks = jget(n, "stocks");
      if (stocks.is_array())
        for (auto &s : stocks) {
          ojson t = s.is_object() ? jget(s, "name") : s;
          if (truthy(t) && (wanted.empty() || wanted.count(upper(pystr(t))))) tickers.push_back(pystr(t));
        }
      auto item = item_of("benzinga", jget(n, "title"), jget(n, "created"), tickers, sget(n, "url"), sget(n, "teaser"),
                          "Benzinga", kind_of(jget(n, "channels")));
      if (item) out.push_back(*item);
    }
    return out;
  }
};

// ---- alpaca ----
struct Alpaca : NewsApi {
  Alpaca() {
    name = "alpaca"; title = "Alpaca news API"; kind = "batch"; keys = {"APCA_API_KEY_ID", "APCA_API_SECRET_KEY"};
  }
  static ojson defaults() {
    return ojson::parse(R"({"poll_sec": 60, "slow_poll_sec": 900, "rate_per_min": 60, "batch_size": 30,
      "max_symbols": 500, "sip_direct": true, "pages": 2})");
  }
  void fetch_batch(ApiResult &res, const std::vector<std::string> &symbols, double since) override {
    std::vector<std::pair<std::string, std::string>> headers = {{"APCA-API-KEY-ID", secret("APCA_API_KEY_ID")},
                                                               {"APCA-API-SECRET-KEY", secret("APCA_API_SECRET_KEY")}};
    std::vector<std::pair<std::string, std::string>> params = {{"symbols", join(symbols, ",")}, {"start", iso(since)},
                                                              {"limit", "50"}, {"sort", "desc"},
                                                              {"include_content", "false"}};
    int pages = std::max(1, (int)setting_num("pages", 1));
    for (int page = 0; page < pages; ++page) {
      ojson data = get_json("https://data.alpaca.markets/v1beta1/news", headers, params);
      std::string token;
      for (auto &i : parse(data, symbols, &token)) res.items.push_back(i);
      if (token.empty()) break;
      bool found = false;
      for (auto &p : params)
        if (p.first == "page_token") { p.second = token; found = true; }
      if (!found) params.emplace_back("page_token", token);
      res.requests += 1;
    }
  }
  static std::vector<ojson> parse(const ojson &data, const std::vector<std::string> &symbols, std::string *token) {
    if (!data.is_object()) throw ApiError("alpaca: unexpected answer");
    if (truthy(jget(data, "message")) && !data.contains("news")) throw ApiError("alpaca: " + pystr(data["message"]));
    auto wanted = wanted_of(symbols);
    std::vector<ojson> out;
    const ojson &news = jget(data, "news");
    if (news.is_array())
      for (auto &n : news) {
        std::vector<std::string> tickers;
        for (auto &t : str_list(jget(n, "symbols")))
          if (wanted.empty() || wanted.count(upper(t))) tickers.push_back(t);
        std::string source = py_strip(sget(n, "source", "alpaca"));
        auto item = item_of("alpaca", jget(n, "headline"), jget(n, "created_at"), tickers, sget(n, "url"),
                            sget(n, "summary"), py_islower(source) ? py_title(source) : source);
        if (item) out.push_back(*item);
      }
    if (token) *token = or_str(jget(data, "next_page_token"), "");
    return out;
  }
};

// ---- massive ----
struct Massive : NewsApi {
  Massive() {
    name = "massive"; title = "Massive news (ticker news; Benzinga news with the add-on)"; kind = "per_symbol";
    keys = {"MASSIVE_API_KEY"};
  }
  static ojson defaults() {
    return ojson::parse(R"({"poll_sec": 600, "slow_poll_sec": 3600, "rate_per_min": 5, "max_symbols": 25,
      "lookback_hours": 72, "sources": ["news"], "sip_direct": false})");
  }
  void fetch_symbol(ApiResult &res, const std::string &symbol, double since) override {
    std::string key = secret("MASSIVE_API_KEY");
    std::vector<std::string> src = truthy(jget(settings, "sources")) ? str_list(settings["sources"])
                                                                      : std::vector<std::string>{"news"};
    std::vector<std::string> sources;
    for (auto &s : src)
      if (s == "news" || s == "benzinga") sources.push_back(s);
    for (size_t i = 0; i < sources.size(); ++i) {
      if (i) res.requests += 1;
      std::vector<ojson> items;
      if (sources[i] == "news") {
        ojson data = get_json("https://api.massive.com/v2/reference/news", {},
                              {{"ticker", symbol}, {"published_utc.gte", iso(since)}, {"order", "desc"},
                               {"sort", "published_utc"}, {"limit", "50"}, {"apiKey", key}});
        items = parse_news(data, symbol);
      } else {
        ojson data = get_json("https://api.massive.com/benzinga/v2/news", {},
                              {{"tickers", symbol}, {"published.gte", iso(since)}, {"sort", "published.desc"},
                               {"limit", "50"}, {"apiKey", key}});
        items = parse_benzinga(data, symbol);
      }
      for (auto &it : items) res.items.push_back(it);
    }
  }
  static ojson results(const ojson &data, const std::string &what) {
    if (!data.is_object()) throw ApiError("massive " + what + ": unexpected answer");
    const ojson &st = jget(data, "status");
    if (st == ojson("ERROR") || st == ojson("NOT_AUTHORIZED") || (!data.contains("results") && truthy(jget(data, "error")))) {
      std::string why = truthy(jget(data, "error")) ? pystr(data["error"])
                        : truthy(jget(data, "message")) ? pystr(data["message"]) : pystr(st);
      throw ApiError("massive " + what + ": " + why);
    }
    return truthy(jget(data, "results")) ? data["results"] : ojson::array();
  }
  static std::vector<ojson> parse_news(const ojson &data, const std::string &symbol) {
    std::vector<ojson> out;
    ojson rs = results(data, "news");
    if (rs.is_array())
      for (auto &n : rs) {
        const ojson &pub = jget(n, "publisher");
        std::string publisher = pub.is_object() ? sget(pub, "name", "Massive") : "Massive";
        auto item = item_of("massive", jget(n, "title"), jget(n, "published_utc"), {symbol}, sget(n, "article_url"),
                            sget(n, "description"), publisher);
        if (item) out.push_back(*item);
      }
    return out;
  }
  static std::vector<ojson> parse_benzinga(const ojson &data, const std::string &symbol) {
    std::vector<ojson> out;
    ojson rs = results(data, "benzinga");
    if (rs.is_array())
      for (auto &n : rs) {
        auto item = item_of("massive", jget(n, "title"), jget(n, "published"), {symbol}, sget(n, "url"),
                            sget(n, "teaser"), "Benzinga", kind_of(jget(n, "channels")));
        if (item) out.push_back(*item);
      }
    return out;
  }
};

// ---- finnhub ----
struct Finnhub : NewsApi {
  Finnhub() { name = "finnhub"; title = "Finnhub company news"; kind = "per_symbol"; keys = {"FINNHUB_API_KEY"}; }
  static ojson defaults() {
    return ojson::parse(R"({"poll_sec": 600, "slow_poll_sec": 3600, "rate_per_min": 50, "max_symbols": 150,
      "lookback_hours": 72, "sip_direct": true})");
  }
  void fetch_symbol(ApiResult &res, const std::string &symbol, double since) override {
    double today = std::floor(utc_now() / 86400.0) * 86400.0 + 86400.0;
    ojson data = get_json("https://finnhub.io/api/v1/company-news", {},
                          {{"symbol", symbol}, {"from", utc_strftime(since, "%Y-%m-%d")},
                           {"to", utc_strftime(today, "%Y-%m-%d")}, {"token", secret("FINNHUB_API_KEY")}});
    for (auto &i : parse(data, symbol)) res.items.push_back(i);
  }
  static std::vector<ojson> parse(const ojson &data, const std::string &symbol) {
    if (data.is_object())
      throw ApiError("finnhub: " + (truthy(jget(data, "error")) ? pystr(data["error"]) : pystr(data)));
    std::vector<ojson> out;
    if (data.is_array())
      for (auto &n : data) {
        if (!n.is_object()) continue;
        auto item = item_of("finnhub", jget(n, "headline"), jget(n, "datetime"), {symbol}, sget(n, "url"),
                            sget(n, "summary"), sget(n, "source", "Finnhub"));
        if (item) out.push_back(*item);
      }
    return out;
  }
};

// ---- marketaux ----
struct Marketaux : NewsApi {
  Marketaux() { name = "marketaux"; title = "Marketaux news"; kind = "batch"; keys = {"MARKETAUX_API_TOKEN"}; }
  static ojson defaults() {
    return ojson::parse(R"({"poll_sec": 900, "slow_poll_sec": 7200, "rate_per_min": 10, "batch_size": 20,
      "max_symbols": 40, "max_requests_per_day": 90, "lookback_hours": 48})");
  }
  void fetch_batch(ApiResult &res, const std::vector<std::string> &symbols, double since) override {
    ojson data = get_json("https://api.marketaux.com/v1/news/all", {},
                          {{"symbols", join(symbols, ",")}, {"filter_entities", "true"}, {"language", "en"},
                           {"published_after", utc_strftime(since, "%Y-%m-%dT%H:%M")},
                           {"api_token", secret("MARKETAUX_API_TOKEN")}});
    for (auto &i : parse(data, symbols)) res.items.push_back(i);
  }
  static std::vector<ojson> parse(const ojson &data, const std::vector<std::string> &symbols) {
    if (!data.is_object()) throw ApiError("marketaux: unexpected answer");
    if (truthy(jget(data, "error"))) {
      const ojson &e = data["error"];
      throw ApiError("marketaux: " + (e.is_object() ? pystr(jget(e, "message")) : pystr(e)));
    }
    auto wanted = wanted_of(symbols);
    std::vector<ojson> out;
    const ojson &d = jget(data, "data");
    if (d.is_array())
      for (auto &n : d) {
        std::vector<std::string> tickers;
        const ojson &ents = jget(n, "entities");
        if (ents.is_array())
          for (auto &e : ents)
            if (e.is_object() && truthy(jget(e, "symbol"))) {
              std::string t = pystr(e["symbol"]);
              if (wanted.empty() || wanted.count(upper(t))) tickers.push_back(t);
            }
        std::string summary = sget(n, "description");
        if (summary.empty()) summary = sget(n, "snippet");
        auto item = item_of("marketaux", jget(n, "title"), jget(n, "published_at"), tickers, sget(n, "url"), summary,
                            sget(n, "source", "Marketaux"));
        if (item) out.push_back(*item);
      }
    return out;
  }
};

// ---- alphavantage ----
struct AlphaVantage : NewsApi {
  AlphaVantage() {
    name = "alphavantage"; title = "Alpha Vantage news and sentiment"; kind = "per_symbol";
    keys = {"ALPHAVANTAGE_API_KEY"};
  }
  static ojson defaults() {
    return ojson::parse(R"({"poll_sec": 3600, "slow_poll_sec": 21600, "rate_per_min": 5, "max_symbols": 3,
      "max_requests_per_day": 20, "lookback_hours": 72})");
  }
  void fetch_symbol(ApiResult &res, const std::string &symbol, double since) override {
    ojson data = get_json("https://www.alphavantage.co/query", {},
                          {{"function", "NEWS_SENTIMENT"}, {"tickers", symbol}, {"sort", "LATEST"}, {"limit", "50"},
                           {"time_from", utc_strftime(since, "%Y%m%dT%H%M")},
                           {"apikey", secret("ALPHAVANTAGE_API_KEY")}});
    for (auto &i : parse(data, symbol)) res.items.push_back(i);
  }
  static std::string when(const std::string &t) {
    if (py_len(t) < 13) return "";
    std::string sec = t.size() > 13 ? t.substr(13, 2) : "";
    return t.substr(0, 4) + "-" + t.substr(4, 2) + "-" + t.substr(6, 2) + " " + t.substr(9, 2) + ":" + t.substr(11, 2) +
           ":" + (sec.empty() ? "00" : sec);
  }
  static std::vector<ojson> parse(const ojson &data, const std::string &symbol) {
    if (!data.is_object()) throw ApiError("alphavantage: unexpected answer");
    if (!data.contains("feed")) {
      std::string why = truthy(jget(data, "Information")) ? pystr(data["Information"])
                        : truthy(jget(data, "Note")) ? pystr(data["Note"])
                        : truthy(jget(data, "Error Message")) ? pystr(data["Error Message"]) : pystr(data);
      throw ApiError("alphavantage: " + why);
    }
    std::vector<ojson> out;
    const ojson &feed = jget(data, "feed");
    if (feed.is_array())
      for (auto &n : feed) {
        std::vector<std::string> related;
        bool any = false;
        const ojson &ts = jget(n, "ticker_sentiment");
        if (ts.is_array())
          for (auto &t : ts)
            if (t.is_object()) { any = true; related.push_back(upper(pystr(jget(t, "ticker")))); }
        if (any && std::find(related.begin(), related.end(), upper(symbol)) == related.end()) continue;
        std::string tp = or_str(jget(n, "time_published"), "");
        auto item = make_item("alphavantage", or_str(jget(n, "title"), ""), When::of_text(when(tp)), {symbol},
                              sget(n, "url"), sget(n, "summary"), sget(n, "source", "Alpha Vantage"));
        if (item) out.push_back(*item);
      }
    return out;
  }
};

// ---- yahoo: removed 11/20 (the owner: "replace yfinance with Alpaca and Finviz"; the Alpaca stream and the other APIs
// carry the news). The name stays a disabled framework slot so a settings file that still names it loads.
// ---- nasdaq ----
struct Nasdaq : NewsApi {
  Nasdaq() { name = "nasdaq"; title = "Nasdaq.com news"; kind = "per_symbol"; }
  static ojson defaults() {
    return ojson::parse(R"({"poll_sec": 600, "slow_poll_sec": 3600, "rate_per_min": 20, "max_symbols": 100,
      "limit": 20})");
  }
  void fetch_symbol(ApiResult &res, const std::string &symbol, double since) override {
    ojson data = get_json("https://api.nasdaq.com/api/news/topic/articlebysymbol",
                          {{"Origin", "https://www.nasdaq.com"}, {"Referer", "https://www.nasdaq.com/"}},
                          {{"q", py_lower(symbol) + "|stocks"}, {"offset", "0"},
                           {"limit", std::to_string((long long)setting_num("limit", 20))}, {"fallback", "true"}});
    for (auto &i : parse(data, symbol, utc_now())) res.items.push_back(i);
  }
  static std::vector<ojson> parse(const ojson &data, const std::string &symbol, double now) {
    static const Regex ago(R"((\d+)\s+(minute|min|hour|hr|day|week)s?\s+ago)", true);
    if (!data.is_object()) throw ApiError("nasdaq: unexpected answer");
    ojson status = truthy(jget(data, "status")) ? data["status"] : ojson::object();
    if (!status.is_object()) throw PyError("AttributeError", "'" + std::string(status.type_name()) + "' object has no attribute 'get'");
    const ojson &rc = jget(status, "rCode");
    if (!(rc.is_null() || rc == ojson(200)) && !truthy(jget(data, "data")))
      throw ApiError("nasdaq: " + (truthy(jget(status, "bCodeMessage")) ? pystr(status["bCodeMessage"]) : pystr(status)));
    std::vector<ojson> out;
    ojson d = truthy(jget(data, "data")) ? data["data"] : ojson::object();
    const ojson &rows = jget(d, "rows");
    if (rows.is_array())
      for (auto &row : rows) {
        std::string url = sget(row, "url");
        if (starts_with(url, "/")) url = "https://www.nasdaq.com" + url;
        When w = When::from_json(jget(row, "created"));
        auto m = ago.search_groups(or_str(jget(row, "ago"), ""));
        if (m) {
          std::string unit = py_lower((*m)[2]);
          double sec = unit == "minute" || unit == "min" ? 60 : unit == "hour" || unit == "hr" ? 3600
                       : unit == "day" ? 86400 : 7 * 86400;
          w = When::at(now - std::stod((*m)[1]) * sec);
        }
        auto item = make_item("nasdaq", or_str(jget(row, "title"), ""), w, {symbol}, url, "",
                              sget(row, "publisher", "Nasdaq"));
        if (item) out.push_back(*item);
      }
    return out;
  }
};

// ---- sec / sec_filings ----
const std::vector<std::string> SEC_FORMS = {"8-K", "6-K", "S-1", "S-3", "424B", "SC 13D", "SC 13G"};

const std::map<std::string, std::string> &item_text() {
  static const std::map<std::string, std::string> m = {
      {"1.01", "material agreement"}, {"1.02", "agreement ended"}, {"1.03", "bankruptcy"},
      {"2.01", "acquisition or sale"}, {"2.02", "results of operations"}, {"2.03", "new debt"},
      {"2.04", "debt acceleration"}, {"2.05", "restructuring costs"}, {"2.06", "impairment"},
      {"3.01", "delisting notice"}, {"3.02", "unregistered share sale"}, {"3.03", "holder rights changed"},
      {"4.01", "auditor change"}, {"4.02", "restatement"}, {"5.01", "change in control"},
      {"5.02", "officer or director change"}, {"5.03", "charter or bylaws change"}, {"5.07", "shareholder vote"},
      {"7.01", "Reg FD disclosure"}, {"8.01", "other events"}, {"9.01", "exhibits"}};
  return m;
}

std::vector<std::string> form_tags(const std::string &form_in, const std::vector<std::string> &items) {
  static const std::map<std::string, std::vector<std::string>> item_tags = {
      {"2.02", {"Earnings"}}, {"1.01", {"Product"}}, {"2.01", {"M&A"}}, {"5.01", {"M&A"}},
      {"5.02", {"Management"}}, {"3.01", {"Regulatory"}}, {"4.02", {"Regulatory"}}, {"1.03", {"Legal"}},
      {"2.03", {"Capital"}}, {"3.02", {"Capital", "Offering"}}};
  std::string form = upper(form_in);
  std::vector<std::string> tags;
  bool offering = false;
  for (auto p : {"S-1", "S-3", "424B1", "424B3", "424B4", "424B5"})
    if (starts_with(form, p)) offering = true;
  if (offering) tags = {"Capital", "Offering"};
  else if (starts_with(form, "424B")) tags.push_back("Capital");
  if (starts_with(form, "SC 13")) tags.push_back("13D");
  for (auto &i : items) {
    auto it = item_tags.find(i);
    if (it == item_tags.end()) continue;
    for (auto &t : it->second)
      if (std::find(tags.begin(), tags.end(), t) == tags.end()) tags.push_back(t);
  }
  return tags;
}

std::string what_of(const std::vector<std::string> &items) {
  std::vector<std::string> w;
  for (auto &i : items) {
    if (i == "9.01") continue;
    auto it = item_text().find(i);
    w.push_back(it != item_text().end() ? it->second : "item " + i);
  }
  return join(w, ", ");
}

const Regex &form_re() {
  static const Regex r(R"(^(8-K|6-K|S-1|S-3|424B\d?|SC 13[DG])(/A)?$)");
  return r;
}

struct CikMap {
  std::map<long long, std::string> by_cik;
  std::map<std::string, long long> by_ticker;
};

struct SecBase : NewsApi {
  std::string user_agent() override {
    std::string ua = truthy(jget(settings, "user_agent")) ? pystr(settings["user_agent"]) : secret("OSA_SEC_USER_AGENT");
    return py_strip(ua);
  }
  std::string configured() override {
    std::string ua = user_agent();
    if (ua.empty() || ua.find('@') == std::string::npos)
      return "no user_agent with a contact e-mail (the SEC requires one): set it in api_settings.json";
    return "";
  }
  std::string tickers_file() { return news_tree(news_root(data), "sec") + "/company_tickers.json"; }
  CikMap cik_map() {
    std::string path = tickers_file();
    ojson doc;
    bool have = false;
    struct stat st;
    std::string text;
    if (stat(path.c_str(), &st) == 0 && wall() - (double)st.st_mtim.tv_sec - st.st_mtim.tv_nsec / 1e9 < 86400 &&
        read_file(path, text)) {
      try { doc = ojson::parse(text); have = true; } catch (...) {}
    }
    if (!have) {
      try {
        doc = parse_json_text(decode_utf8(get("https://www.sec.gov/files/company_tickers.json"), false, true));
        makedirs(dirname_of(path));
        if (!write_replace(path, py_dumps_default(doc))) throw PyError("OSError", "not written");
        have = true;
      } catch (const std::exception &) {
        if (read_file(path, text)) {
          try { doc = ojson::parse(text); have = true; } catch (...) {}
        }
        if (!have) throw ApiError("sec: no company_tickers.json");
      }
    }
    CikMap m;
    auto row_of = [&](const ojson &row) {
      if (!row.is_object() || !row.contains("cik_str") || !row.contains("ticker")) return;
      long long cik;
      const ojson &c = row["cik_str"];
      if (c.is_number_integer() || c.is_number_unsigned()) cik = c.get<long long>();
      else if (c.is_number_float()) cik = (long long)c.get<double>();
      else if (c.is_string()) {
        try {
          size_t used = 0;
          std::string s = py_strip(c.get<std::string>());
          cik = std::stoll(s, &used);
          if (used != s.size()) return;
        } catch (...) { return; }
      } else return;
      std::string ticker = upper(pystr(row["ticker"]));
      m.by_cik.emplace(cik, ticker);
      m.by_ticker[ticker] = cik;
    };
    if (doc.is_object())
      for (auto it = doc.begin(); it != doc.end(); ++it) row_of(it.value());
    else if (doc.is_array())
      for (auto &r : doc) row_of(r);
    return m;
  }
  static double wall() {
    return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
  }
};

ojson sec_current_defaults() {
  return ojson::parse(R"({"poll_sec": 30, "slow_poll_sec": 900, "rate_per_min": 120, "timeout_sec": 30,
    "user_agent": "", "forms": ["8-K", "6-K", "S-1", "S-3", "424B", "SC 13D", "SC 13G"], "count": 100})");
}

struct SecCurrent : SecBase {
  SecCurrent() { name = "sec"; title = "SEC EDGAR latest filings (market wide)"; kind = "market_wide"; }
  static ojson defaults() { return sec_current_defaults(); }
  void fetch_market(ApiResult &res, double since) override {
    CikMap m = cik_map();
    std::vector<std::string> forms = truthy(jget(settings, "forms")) ? str_list(settings["forms"]) : SEC_FORMS;
    for (auto &form : forms) {
      std::string body = get("https://www.sec.gov/cgi-bin/browse-edgar", {},
                             {{"action", "getcurrent"}, {"type", form}, {"company", ""}, {"dateb", ""},
                              {"owner", "include"}, {"start", "0"},
                              {"count", std::to_string((long long)setting_num("count", 100))}, {"output", "atom"}});
      res.requests += 1;
      for (auto &i : parse_current(body, m.by_cik)) res.items.push_back(i);
    }
    res.requests -= 1;
  }
  static std::vector<ojson> parse_current(const std::string &body, const std::map<long long, std::string> &ciks) {
    static const Regex title_re(R"(^(?P<form>.+?) - (?P<name>.+?) \((?P<cik>\d{10})\) \((?P<role>[^)]+)\))");
    static const Regex tag_re(R"(<[^>]+>)");
    static const Regex item_re(R"(Item (\d\.\d\d))");
    std::vector<ojson> out;
    for (auto &e : parse_feed(body)) {
      auto m = title_re.match_groups(fget(e, "title"));
      if (!m) continue;
      std::string form = py_strip((*m)[title_re.group_index("form")]);
      if (!form_re().match(upper(form))) continue;
      long long cik = std::stoll((*m)[title_re.group_index("cik")]);
      auto it = ciks.find(cik);
      if (it == ciks.end() || it->second.empty()) continue;
      std::string summary = tag_re.sub(" ", fget(e, "summary"));
      std::vector<std::string> items;
      for (auto &g : item_re.finditer(summary)) items.push_back(g[1]);
      std::string what = what_of(items);
      std::string title = form + " " + py_title((*m)[title_re.group_index("name")]) + (what.empty() ? "" : ": " + what);
      auto tags = form_tags(form, items);
      ojson extra = ojson::object();
      extra["form"] = form;
      extra["role"] = (*m)[title_re.group_index("role")];
      auto item = make_item("sec", title, When::of_text(fget(e, "time")), {it->second}, fget(e, "link"),
                            join(ws_split(summary), " "), "SEC EDGAR", "filing", &tags, 0, &extra);
      if (item) out.push_back(*item);
    }
    return out;
  }
};

struct SecFilings : SecBase {
  std::map<std::string, long long> ciks;
  SecFilings() { name = "sec_filings"; title = "SEC EDGAR company filings (per symbol)"; kind = "per_symbol"; }
  static ojson defaults() {
    return ojson::parse(R"({"poll_sec": 1800, "slow_poll_sec": 21600, "rate_per_min": 300, "max_symbols": 300,
      "timeout_sec": 30, "user_agent": "", "lookback_hours": 168})");
  }
  std::string user_agent() override {
    if (truthy(jget(settings, "user_agent"))) return py_strip(pystr(settings["user_agent"]));
    ojson sec = load_settings("sec", sec_current_defaults(), data);
    std::string ua = truthy(jget(sec, "user_agent")) ? pystr(sec["user_agent"]) : secret("OSA_SEC_USER_AGENT");
    return py_strip(ua);
  }
  ApiResult fetch(std::vector<std::string> symbols, double since) override {
    ciks = cik_map().by_ticker;
    return NewsApi::fetch(symbols, since);
  }
  void fetch_symbol(ApiResult &res, const std::string &symbol, double since) override {
    std::string u = upper(symbol);
    auto it = ciks.find(replace_str(u, ".", "-"));
    if (it == ciks.end() || !it->second) it = ciks.find(u);
    if (it == ciks.end() || !it->second) return;
    char url[128];
    std::snprintf(url, sizeof url, "https://data.sec.gov/submissions/CIK%010lld.json", it->second);
    ojson data = parse_json_text(decode_utf8(get(url), false, true));
    for (auto &i : parse_submissions(data, symbol, it->second, since)) res.items.push_back(i);
  }
  static std::vector<ojson> parse_submissions(const ojson &data, const std::string &symbol, long long cik, double since) {
    ojson filings = truthy(jget(data, "filings")) ? data["filings"] : ojson::object();
    ojson recent = truthy(jget(filings, "recent")) ? filings["recent"] : ojson::object();
    ojson forms = truthy(jget(recent, "form")) ? recent["form"] : ojson::array();
    std::vector<ojson> out;
    if (!forms.is_array()) return out;
    size_t n = forms.size();
    auto col = [&](const char *k, size_t i) -> ojson {
      const ojson &c = jget(recent, k);
      if (!truthy(c)) return ojson("");
      if (!c.is_array() || i >= c.size()) throw PyError("IndexError", "list index out of range");
      return c[i];
    };
    std::string since_day = utc_strftime(since, "%Y-%m-%d");
    for (size_t i = 0; i < n; ++i) {
      std::string form = pystr(forms[i]);
      if (!form_re().match(upper(form))) continue;
      ojson accepted = col("acceptanceDateTime", i);
      std::string when = truthy(accepted) ? pystr(accepted) : or_str(col("filingDate", i), "");
      if (since > 0 && !when.empty() && cp_prefix(when, 10) < since_day) continue;
      std::vector<std::string> items;
      std::string raw = or_str(col("items", i), "");
      size_t p = 0;
      while (p <= raw.size()) {
        size_t q = raw.find(',', p);
        if (q == std::string::npos) q = raw.size();
        std::string x = py_strip(raw.substr(p, q - p));
        if (!x.empty()) items.push_back(x);
        p = q + 1;
      }
      std::string acc = pystr(col("accessionNumber", i)), doc = pystr(col("primaryDocument", i));
      std::string url = !acc.empty() && !doc.empty()
                            ? "https://www.sec.gov/Archives/edgar/data/" + std::to_string(cik) + "/" +
                                  replace_str(acc, "-", "") + "/" + doc
                            : "";
      std::string what = what_of(items);
      std::string title = form + " " + py_title(sget(data, "name", symbol)) + (what.empty() ? "" : ": " + what);
      auto tags = form_tags(form, items);
      ojson extra = ojson::object();
      extra["form"] = forms[i];
      auto item = make_item("sec_filings", title, When::of_text(when), {symbol}, url, "", "SEC EDGAR", "filing", &tags,
                            0, &extra);
      if (item) out.push_back(*item);
    }
    return out;
  }
};

// ---- wires ----
std::vector<std::string> tickers_in(const std::string &text) {
  static const Regex re(
      R"(\b(?:NASDAQ(?:\s*(?:GS|GM|CM))?|NYSE(?:\s*(?:American|MKT|Arca))?|AMEX|NYSEAMERICAN|CBOE|OTC(?:QB|QX|\s*Pink)?|OTC\s*Markets)\s*:\s*\$?([A-Z][A-Z0-9]{0,4}(?:\.[A-Z])?)\b)",
      true);
  std::vector<std::string> out;
  for (auto &g : re.finditer(text)) {
    std::string t = upper(g[1]);
    if (std::find(out.begin(), out.end(), t) == out.end()) out.push_back(t);
  }
  return out;
}

struct Wires : NewsApi {
  Wires() {
    name = "wires"; title = "Press release wires (PR Newswire, Business Wire, GlobeNewswire, Accesswire)";
    kind = "market_wide";
  }
  static ojson defaults() {
    ojson d = ojson::parse(R"({"poll_sec": 30, "slow_poll_sec": 900, "rate_per_min": 30, "blocked_feed_sec": 21600})");
    ojson feeds = ojson::object();
    feeds["PR Newswire"] = "https://www.prnewswire.com/rss/news-releases-list.rss";
    feeds["Business Wire"] = "https://feed.businesswire.com/rss/home/?rss=G1QFDERJXkJeGVtRWA==";
    feeds["GlobeNewswire"] =
        "https://www.globenewswire.com/RssFeed/orgclass/1/feedTitle/GlobeNewswire%20-%20News%20about%20Public%20Companies";
    feeds["Accesswire"] = "";
    d["feeds"] = feeds;
    return d;
  }
  void fetch_market(ApiResult &res, double since) override {
    std::vector<std::pair<std::string, std::string>> feeds;
    const ojson &f = jget(settings, "feeds");
    if (f.is_object())
      for (auto it = f.begin(); it != f.end(); ++it)
        if (truthy(it.value())) feeds.emplace_back(it.key(), pystr(it.value()));
    // 12/08/2026 (premarket runner study fix 3): GlobeNewswire's CDN answers 403 "Access Denied" to every request
    // from both nodes (every page, any User-Agent; an IP block, not a parse error), so each 30 s poll logged an
    // error and the feed never delivered. A feed answering 401/403 now rests blocked_feed_sec (6 h) with one
    // warning instead of failing every poll; the other wires keep their 30 s pace. GlobeNewswire releases still
    // arrive through Finviz, now polled the minute a stock starts moving (news watch: 1-min movers, tier 0).
    double rest = setting_num("blocked_feed_sec", 21600);
    double now = utc_now();
    bool first = true;
    for (size_t i = 0; i < feeds.size(); ++i) {
      {
        std::lock_guard<std::mutex> g(blocked_mu());
        auto b = blocked().find(feeds[i].first);
        if (b != blocked().end() && now < b->second) continue;
      }
      if (!first) res.requests += 1;
      first = false;
      try {
        std::string body = get(feeds[i].second, {{"Accept", "application/rss+xml, application/xml, text/xml"}});
        for (auto &it : parse(body, feeds[i].first)) res.items.push_back(it);
      } catch (const HttpError &e) {
        if ((e.status == 401 || e.status == 403) && rest > 0) {
          std::lock_guard<std::mutex> g(blocked_mu());
          blocked()[feeds[i].first] = now + rest;
          news_api_log("WARNING", "wires: " + feeds[i].first + " answers HTTP " + std::to_string(e.status) +
                                      " (blocked by the site): skipped for " + std::to_string((int)(rest / 60)) + " min");
          continue;
        }
        res.errors.emplace_back(feeds[i].first, redact(py_error_text(e), secret_values()));
      } catch (const std::exception &e) {
        res.errors.emplace_back(feeds[i].first, redact(py_error_text(e), secret_values()));
      }
    }
  }
  static std::map<std::string, double> &blocked() { static std::map<std::string, double> m; return m; }
  static std::mutex &blocked_mu() { static std::mutex m; return m; }
  static std::vector<ojson> parse(const std::string &body, const std::string &wire) {
    std::vector<ojson> out;
    for (auto &e : parse_feed(body)) {
      std::string text = fget(e, "title") + " " + fget(e, "summary");
      std::vector<std::string> symbols = tickers_in(text);
      const ojson &cats = jget(e, "categories");
      if (cats.is_array())
        for (auto &c : cats)
          for (auto &t : tickers_in(pystr(c))) symbols.push_back(t);
      if (symbols.empty()) continue;
      auto item = item_of("wires", jget(e, "title"), jget(e, "time"), symbols, fget(e, "link"), fget(e, "summary"),
                          wire, "press_release");
      if (item) out.push_back(*item);
    }
    return out;
  }
};

// ---- nasdaq_halts ----
struct NasdaqHalts : NewsApi {
  NasdaqHalts() { name = "nasdaq_halts"; title = "Nasdaq Trader trading halts"; kind = "market_wide"; }
  // backoff_max_sec (12/07/2026, SIP review): the feed now and then answers a page that is not its RSS ("mismatched
  // tag"); the next answer is good, so a failure is retried within 40 s, never the 320 s+ of the shared backoff
  static ojson defaults() {
    return ojson::parse(R"({"poll_sec": 20, "slow_poll_sec": 900, "rate_per_min": 10, "backoff_max_sec": 20, "alert_after_failures": 2})");
  }
  void fetch_market(ApiResult &res, double since) override {
    std::string body = get("https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts");
    std::vector<ojson> items;
    try {
      items = parse(body);
    } catch (const PyError &e) {   // say what came instead of the RSS (the log showed only the XML error)
      std::string start = body.substr(0, 120);
      for (char &ch : start) if (ch == '\n' || ch == '\r') ch = ' ';
      throw PyError(e.type, std::string(e.what()) + " (answer began: " + start + ")");
    }
    for (auto &i : items) res.items.push_back(i);
  }
  static std::vector<ojson> parse(const std::string &body) {
    static const std::map<std::string, std::string> reasons = {
        {"T1", "news pending"}, {"T2", "news released"}, {"T3", "news and resumption times"},
        {"T5", "single stock pause"}, {"T6", "extraordinary market activity"}, {"T7", "quotation only period"},
        {"T8", "ETF halt"}, {"T12", "more information requested"}, {"H4", "non-compliance"},
        {"H9", "not current in filings"}, {"H10", "SEC trading suspension"}, {"H11", "regulatory concern"},
        {"LUDP", "volatility pause (LULD)"}, {"LUDS", "volatility pause, straddle"},
        {"MWC1", "market wide circuit breaker"}, {"M", "volatility pause"}, {"IPO1", "IPO not yet trading"},
        {"D", "security deletion"}};
    std::vector<ojson> out;
    for (auto &e : parse_feed(body)) {
      std::string sym = fget(e, "IssueSymbol");
      if (sym.empty()) sym = fget(e, "title");
      sym = py_strip(sym);
      std::string code = py_strip(fget(e, "ReasonCode"));
      std::string when = py_strip(py_strip(fget(e, "HaltDate")) + " " + cp_prefix(py_strip(fget(e, "HaltTime")), 8));
      std::vector<std::string> rp;
      std::string rd = py_strip(fget(e, "ResumptionDate")), rt = cp_prefix(py_strip(fget(e, "ResumptionTradeTime")), 8);
      if (!rd.empty()) rp.push_back(rd);
      if (!rt.empty()) rp.push_back(rt);
      std::string resume = join(rp, " ");
      auto it = reasons.find(code);
      std::string title = replace_str(sym + " trading halted (" + code + " " + (it != reasons.end() ? it->second : "") + ")",
                                      " )", ")");
      if (!resume.empty()) title += ", resumed " + resume + " ET";
      std::vector<std::string> tags = {"Halt"};
      ojson extra = ojson::object();
      extra["reason"] = code;
      extra["resumed"] = resume;
      auto item = make_item("nasdaq_halts", title, When::of_text(when), {sym},
                            "https://www.nasdaqtrader.com/trader.aspx?id=TradeHalts",
                            fget(e, "IssueName") + " (" + fget(e, "Market") + ")", "Nasdaq Trader", "halt", &tags, 0,
                            &extra);
      if (item) out.push_back(*item);
    }
    return out;
  }
};

// ---- email (12/02/2026: news_email.h) ----
// The messages of an IMAP mailbox (Gmail by default) that match the from / subject rules of api_settings.json, read
// with DataReel 7.5's gxsIMAPClient: every fetch is BODY.PEEK, and the mailbox is opened read only (EXAMINE) unless
// "mark_seen" / "processed_mailbox" are set (12/02/2026, personal): then each message read and processed is marked
// \Seen and moved (MOVE) to processed_mailbox ("OSA/processed_news") after its item is kept. `osa_news.sh check`
// never changes the mailbox. Each new message is spooled once (<news>/email/spool) and its item
// kept in <news>/email/seen.json, so a message is downloaded once and its item given again on later polls (the store
// merges it: nothing new), and a read-only `osa_news.sh check` never loses one. A message without a symbol is
// spooled and counted but makes no item (make_item needs a symbol): a rule's "symbols" gives it one.
struct Email : NewsApi {
  Email() {
    name = "email"; title = "E-mail (IMAP, Gmail by default): the messages of the from / subject rules";
    kind = "market_wide";
    keys = {"OSA_GMAIL_USER", "OSA_GMAIL_APP_PASSWORD"};
  }
  static ojson defaults() {
    return ojson::parse(R"({"enabled": false, "poll_sec": 120, "slow_poll_sec": 900, "host": "imap.gmail.com",
      "port": 993, "mailbox": "INBOX", "timeout_sec": 30, "lookback_hours": 48, "max_messages": 2000,
      "keep_days": 30, "screen_inbox": true, "mark_seen": false, "processed_mailbox": "", "rules": []})");
  }
  std::string configured() override {
    if (mail_rules(settings).empty())
      return "no rules in its api_settings.json (rules: [{\"name\", \"from\", \"subject\" ...}])";
    return "";
  }
  // the listed tickers (the SEC's company_tickers.json the sec API keeps; never fetched here)
  std::set<std::string> listed() {
    std::set<std::string> out;
    std::string text;
    if (!read_file(news_tree(news_root(data), "sec") + "/company_tickers.json", text)) return out;
    try {
      ojson doc = ojson::parse(text);
      auto row = [&](const ojson &r) {
        if (r.is_object() && r.contains("ticker") && r["ticker"].is_string()) out.insert(upper(r["ticker"].get<std::string>()));
      };
      if (doc.is_object()) for (auto &r : doc) row(r);
      else if (doc.is_array()) for (auto &r : doc) row(r);
    } catch (...) {
    }
    return out;
  }
  static std::string strip_prefixes(std::string s) {
    static const Regex re(R"(^\s*(?:(?:re|fw|fwd|aw)\s*:\s*)+)", true);
    return py_strip(re.sub("", s));
  }
  std::vector<std::string> symbols_of(const MailRule &r, const MailMessage &m, const std::set<std::string> &listed_set) {
    std::vector<std::string> out;
    auto add = [&](const std::string &s) {
      std::string u = upper(s);
      if (std::find(out.begin(), out.end(), u) == out.end()) out.push_back(u);
    };
    for (auto &s : r.symbols) add(s);
    std::string subject = strip_prefixes(m.subject);
    std::vector<std::string> texts = {subject};
    if (r.body_tickers) texts.push_back(m.text);
    for (auto &t : texts) {
      if (r.exchange_tickers) for (auto &s : tickers_in(t)) add(s);
      if (r.cashtags) for (auto &s : mail_cashtags(t)) add(s);
    }
    if (r.subject_tickers && !listed_set.empty()) {
      static const std::set<std::string> common = {"A", "I", "AI", "AM", "AN", "ARE", "AT", "BE", "BIG", "CEO", "CFO",
          "EPS", "ETF", "FDA", "FED", "FOR", "GDP", "IPO", "IT", "NEW", "NOW", "ON", "ONE", "OR", "PM", "SEC", "SO",
          "THE", "TOP", "UK", "UP", "US", "USA", "ALL", "CAN", "HAS", "OUT", "TV", "EU", "CPI", "PPI"};
      static const Regex word(R"((?<![A-Za-z0-9$.])([A-Z]{1,5})(?![A-Za-z0-9]))");
      for (auto &g : word.finditer(subject))
        if (!common.count(g[1]) && listed_set.count(g[1])) add(g[1]);
    }
    return out;
  }
  bool created_ = false;
  // the messages of `box` this poll read and processed: \Seen, then MOVE to `processed` (created once if missing)
  void after_processing(datareel::gxsIMAPClient &c, ApiResult &res, const std::string &box,
                        const std::vector<unsigned> &nums, const std::string &processed) {
    std::string set;
    for (auto n : nums) set += (set.empty() ? "" : ",") + std::to_string(n);
    res.requests += 1;
    if (setting_bool("mark_seen", false) && c.Command("STORE " + set + " +FLAGS.SILENT (\\Seen)") != 0)
      res.errors.emplace_back(box, "mark read: " + c.Error());
    if (processed.empty()) return;
    std::string q;
    if (!datareel::gxsIMAPClient::Quote(processed, q)) {
      res.errors.emplace_back(box, "processed_mailbox cannot be sent as a quoted name: " + processed);
      return;
    }
    if (!created_) {
      std::vector<std::string> names;
      res.requests += 1;
      if (c.ListMailboxes(names, processed) == 0 && names.empty() && c.Command("CREATE " + q) != 0) {
        res.errors.emplace_back(box, "create " + processed + ": " + c.Error());
        return;
      }
      created_ = true;
    }
    if (!c.HasCapability("MOVE")) {   // the list from before the login may be the pre-login one: ask again
      std::vector<std::string> caps;
      c.Capability(caps);
    }
    if (!c.HasCapability("MOVE")) {
      res.errors.emplace_back(box, "the server has no MOVE (RFC 6851): the messages stay in " + box);
      return;
    }
    res.requests += 1;
    if (c.Command("MOVE " + set + " " + q) != 0) res.errors.emplace_back(box, "move to " + processed + ": " + c.Error());
  }
  void fetch_market(ApiResult &res, double since) override {
    std::vector<MailRule> rules = mail_rules(settings);
    if (rules.empty()) return;
    int keep = (int)setting_num("keep_days", 30);
    MailSpool spool(news_root(data), keep);
    std::string host = jget(settings, "host").is_string() ? settings["host"].get<std::string>() : "imap.gmail.com";
    int port = (int)setting_num("port", 993);
    std::string mailbox = jget(settings, "mailbox").is_string() ? settings["mailbox"].get<std::string>() : "INBOX";
    // 12/02/2026 (personal: "For every email OSA reads and processes can you mark the message as read and move to the
    // OSA folder under a subfolder named processed_news"): mark_seen and processed_mailbox. `osa_news.sh check`
    // (OSA_NEWS_READ_ONLY=1) never changes the mailbox.
    std::string processed = jget(settings, "processed_mailbox").is_string() ? settings["processed_mailbox"].get<std::string>() : "";
    bool read_only = env("OSA_NEWS_READ_ONLY") == "1";
    bool changes = !read_only && (setting_bool("mark_seen", false) || !processed.empty());
    if (read_only) processed.clear();
    created_ = false;
    datareel::gxsIMAPClient c;
    c.SetTimeout((int)setting_num("timeout_sec", 30));
    // plain text only to this host (the tests' local server); anything else is TLS with the peer verified
    bool plain = setting_bool("plain_local_test", false) && (host == "127.0.0.1" || host == "localhost");
    // (the stack counts this connection as the first request)
    if ((plain ? c.ConnectPlain(host, port) : c.Connect(host, port)) != 0)
      throw ApiError("email: connect " + host + ":" + std::to_string(port) + ": " + c.Error());
    if (plain) c.AllowPlainLogin(true);
    // Google shows an app password in groups of 4 ("abcd efgh ..."): the spaces are not part of it
    std::string pass;
    for (char ch : secret("OSA_GMAIL_APP_PASSWORD"))
      if (ch != ' ') pass += ch;
    if (c.Login(secret("OSA_GMAIL_USER"), pass) != 0)
      throw ApiError("email: login refused: " + redact_text(c.Error()));
    std::set<std::string> listed_set;
    bool listed_loaded = false;
    size_t max_messages = (size_t)std::max(1.0, setting_num("max_messages", 2000));
    size_t done = 0;
    int new_messages = 0, no_symbol = 0;
    std::vector<std::string> boxes;   // each rule's mailbox (12/02: Thunderbird's filters move the mail into folders)
    for (auto &r : rules) {
      std::string b = r.mailbox.empty() ? mailbox : r.mailbox;
      if (std::find(boxes.begin(), boxes.end(), b) == boxes.end()) boxes.push_back(b);
    }
    // 12/02/2026 (personal: "an Inbox screener ... in the event thunderbird is not running to filter the messages to the
    // folders"): every rule also looks in INBOX for its senders, so mail Thunderbird has not filed yet is read too
    bool screen = setting_bool("screen_inbox", true);
    if (screen && std::find(boxes.begin(), boxes.end(), "INBOX") == boxes.end()) boxes.push_back("INBOX");
    for (auto &box : boxes) {
      if (cancel) break;
      int count = 0;
      res.requests += 1;
      // read only (EXAMINE) unless the processed messages are marked read or moved, and never for `check`
      bool change = changes && box != processed;
      if ((change ? c.SelectMailbox(box, count) : c.Examine(box, count)) != 0) {
        res.errors.emplace_back(box, (change ? "select: " : "examine: ") + c.Error());
        continue;
      }
      // the messages each rule of this mailbox finds (newest first), with the rules that found them
      std::map<unsigned, std::vector<size_t>, std::greater<unsigned>> found;
      for (size_t i = 0; i < rules.size() && !cancel; ++i) {
        if ((rules[i].mailbox.empty() ? mailbox : rules[i].mailbox) != box && !(screen && box == "INBOX")) continue;
        std::string criteria = mail_search_criteria(rules[i], since);
        if (criteria.empty()) criteria = mail_search_criteria(MailRule(), since);
        std::vector<unsigned> numbers;
        res.requests += 1;
        if (c.Search(criteria, numbers) != 0) {
          res.errors.emplace_back(rules[i].name, "search: " + c.Error());
          continue;
        }
        for (auto n : numbers) found[n].push_back(i);
      }
      // every found message's Message-ID in a few FETCH commands (one round trip per 200, not one per message):
      // a message already seen is not read again
      std::map<unsigned, std::string> ids;
      {
        std::vector<unsigned> nums;
        for (auto &f : found) nums.push_back(f.first);
        for (size_t i = 0; i < nums.size() && !cancel; i += 200) {
          std::string set;
          for (size_t j = i; j < std::min(nums.size(), i + 200); ++j) set += (set.empty() ? "" : ",") + std::to_string(nums[j]);
          res.requests += 1;
          if (c.Command("FETCH " + set + " (BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])") != 0) break;
          for (auto &u : c.Untagged()) {
            size_t k = 0;
            while (k < u.text.size() && std::isdigit((unsigned char)u.text[k])) ++k;
            if (!k) continue;
            std::string v;
            if (datareel::gxsIMAPClient::FetchItem(u, "BODY[HEADER.FIELDS (MESSAGE-ID)]", v) != 0) continue;
            ids[(unsigned)std::stoul(u.text.substr(0, k))] = parse_mail(v + "\r\n").message_id;
          }
        }
      }
      // the new messages (not seen, up to the poll's cap) in batches of 50 a FETCH (12/02/2026, personal: "there are
      // periods where 100's of messages are received"): one round trip per batch, not one per message
      std::map<unsigned, std::string> bodies;
      {
        std::vector<unsigned> want;
        size_t n_new = done;
        for (auto &f : found) {
          auto known = ids.find(f.first);
          if (known != ids.end() && !known->second.empty() && spool.seen(known->second)) continue;
          if (n_new++ >= max_messages) break;
          want.push_back(f.first);
        }
        for (size_t i = 0; i < want.size() && !cancel; i += 50) {
          std::string set;
          for (size_t j = i; j < std::min(want.size(), i + 50); ++j) set += (set.empty() ? "" : ",") + std::to_string(want[j]);
          res.requests += 1;
          if (c.Command("FETCH " + set + " (BODY.PEEK[])") != 0) break;   // the rest one at a time below
          for (auto &u : c.Untagged()) {
            size_t k = 0;
            while (k < u.text.size() && std::isdigit((unsigned char)u.text[k])) ++k;
            if (!k) continue;
            std::string v;
            if (datareel::gxsIMAPClient::FetchItem(u, "BODY[]", v) == 0) bodies[(unsigned)std::stoul(u.text.substr(0, k))] = v;
          }
        }
      }
      std::vector<unsigned> handled;   // read and processed now or before: marked read / moved below
      for (auto &f : found) {
        if (cancel) break;
        MailMessage hm;
        auto known = ids.find(f.first);
        if (known != ids.end()) {
          hm.message_id = known->second;
        } else {
          std::string header;
          if (c.FetchHeader((int)f.first, header) != 0) {
            res.errors.emplace_back("message " + std::to_string(f.first), "header: " + c.Error());
            continue;
          }
          hm = parse_mail(header + "\r\n");
        }
        if (!hm.message_id.empty() && spool.seen(hm.message_id)) {
          const ojson &item = spool.item(hm.message_id);
          if (item.is_object()) res.items.push_back(item);
          handled.push_back(f.first);
          continue;
        }
        if (done >= max_messages) continue;   // the downloads of one poll (seen ones are not downloaded)
        ++done;
        std::string raw;
        auto got = bodies.find(f.first);
        if (got != bodies.end()) raw = std::move(got->second);
        else if ((res.requests += 1, c.FetchMessage((int)f.first, raw)) != 0) {
          res.errors.emplace_back("message " + std::to_string(f.first), "fetch: " + c.Error());
          continue;
        }
        MailMessage m = parse_mail(raw);
        std::string key = MailSpool::key_of(m, raw);
        if (spool.seen(key)) {
          const ojson &item = spool.item(key);
          if (item.is_object()) res.items.push_back(item);
          handled.push_back(f.first);
          continue;
        }
        const MailRule *rule = nullptr;
        for (size_t i : f.second)
          if (!rules[i].gmail_raw.empty() || mail_rule_matches(rules[i], m)) { rule = &rules[i]; break; }
        if (!rule) continue;   // the server's search is wider than the rule (a word, not a substring): not this one
        double ts = m.ts ? *m.ts : 0;
        if (!ts) {
          std::string idate;
          if (c.FetchInternalDate((int)f.first, idate) == 0) {
            auto t = mail_parse_date(idate);
            if (t) ts = *t;
          }
        }
        if (!ts) ts = utc_now();
        ++new_messages;
        spool.spool(key, raw, ts);
        if (rule->subject_tickers && !listed_loaded) { listed_set = listed(); listed_loaded = true; }
        std::vector<std::string> symbols = symbols_of(*rule, m, listed_set);
        ojson extra = ojson::object();
        extra["email"] = ojson::object();
        extra["email"]["from"] = m.from_addr;
        extra["email"]["rule"] = rule->name;
        if (!m.message_id.empty()) extra["email"]["message_id"] = m.message_id;
        std::string title = strip_prefixes(m.subject), summary = m.text, url;
      if (rule->format == "benzinga") {
        static const Regex head(R"(^([A-Z][A-Z0-9]{0,5}(?:\.[A-Z])?)(?:\s*[+-]\d+)?:\s*(.+)$)");
        static const Regex quote(R"(benzinga\.com/quote/([A-Z][A-Z0-9]{0,5}(?:\.[A-Z])?)\b)");
        static const Regex link(R"((https://(?:www\.)?benzinga\.com/(?!quote/)[^\s)>\]"]+))");
        auto g = head.search_groups(title);
        symbols.clear();
        if (g) {
          symbols.push_back((*g)[1]);
          title = py_strip((*g)[2]);
          for (auto &q : quote.finditer(m.text))
            if (std::find(symbols.begin(), symbols.end(), q[1]) == symbols.end()) symbols.push_back(q[1]);
          if (auto l = link.search_groups(m.text)) url = (*l)[1];
        }
        summary.clear();
      }
      std::string publisher = !rule->publisher.empty() ? rule->publisher
                                : !m.from_name.empty()   ? m.from_name
                                                         : m.from_addr;
        auto item = make_item("email", title, When::at(ts), symbols, url, summary, publisher,
                              rule->kind, nullptr, 0, &extra);
        if (item) res.items.push_back(*item);
        else ++no_symbol;
        spool.mark(key, ts, item ? *item : ojson());
        handled.push_back(f.first);
      }
      if (change && !handled.empty()) {
        spool.save();   // the items first: a message moved away is never read again
        after_processing(c, res, box, handled, processed);
      }
    }
    c.Logout();
    spool.save();
    spool.prune();
    if (no_symbol)
      news_api_log("INFO", "email: " + std::to_string(no_symbol) + " of " + std::to_string(new_messages) +
                               " new messages named no symbol (spooled, no item): give their rule \"symbols\"");
  }
};

// ---- google ----
bool word_in(const std::string &sym, const std::string &title) {
  auto alnum = [](char c) { return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9'); };
  if (sym.empty()) return true;
  size_t p = 0;
  while ((p = title.find(sym, p)) != std::string::npos) {
    bool before = p == 0 || !alnum(title[p - 1]);
    bool after = p + sym.size() >= title.size() || !alnum(title[p + sym.size()]);
    if (before && after) return true;
    ++p;
  }
  return false;
}

struct Google : NewsApi {
  Google() { name = "google"; title = "Google News RSS search (symbols nothing else covered)"; kind = "per_symbol"; }
  static ojson defaults() {
    return ojson::parse(R"({"poll_sec": 1800, "slow_poll_sec": 21600, "rate_per_min": 10, "max_symbols": 40,
      "only_uncovered_hours": 72, "when_days": 7, "require_symbol": true})");
  }
  void fetch_symbol(ApiResult &res, const std::string &symbol, double since) override {
    std::string q = "\"" + symbol + "\" stock when:" + std::to_string((long long)setting_num("when_days", 7)) + "d";
    std::string body = get("https://news.google.com/rss/search", {},
                           {{"q", q}, {"hl", "en-US"}, {"gl", "US"}, {"ceid", "US:en"}});
    for (auto &i : parse(body, symbol, setting_bool("require_symbol", true))) res.items.push_back(i);
  }
  static std::vector<ojson> parse(const std::string &body, const std::string &symbol, bool require_symbol) {
    std::vector<ojson> out;
    std::string sym = upper(symbol);
    for (auto &e : parse_feed(body)) {
      std::string title = fget(e, "title");
      std::string publisher = fget(e, "source");
      std::string suffix = " - " + publisher;
      if (!publisher.empty() && title.size() >= suffix.size() &&
          title.compare(title.size() - suffix.size(), suffix.size(), suffix) == 0)
        title = title.substr(0, title.size() - suffix.size());
      if (require_symbol && !word_in(sym, title)) continue;
      auto item = make_item("google", title, When::from_json(jget(e, "time")), {symbol}, fget(e, "link"), "", publisher);
      if (item) out.push_back(*item);
    }
    return out;
  }
};

// ---- the frameworks (IMPLEMENTED False) ----
struct FrameworkApi : NewsApi {
  FrameworkApi(const std::string &n, const std::string &t, const std::string &k, std::vector<std::string> ks) {
    name = n; title = t; kind = k; keys = ks; implemented = false;
  }
};

struct Entry {
  std::function<std::unique_ptr<NewsApi>()> make;
  std::function<ojson()> defaults;
};

const std::vector<std::pair<std::string, Entry>> &registry() {
  static const std::vector<std::pair<std::string, Entry>> r = {
      {"finviz", {[] { return std::unique_ptr<NewsApi>(new Finviz()); }, Finviz::defaults}},
      {"benzinga", {[] { return std::unique_ptr<NewsApi>(new Benzinga()); }, Benzinga::defaults}},
      {"alpaca", {[] { return std::unique_ptr<NewsApi>(new Alpaca()); }, Alpaca::defaults}},
      {"massive", {[] { return std::unique_ptr<NewsApi>(new Massive()); }, Massive::defaults}},
      {"finnhub", {[] { return std::unique_ptr<NewsApi>(new Finnhub()); }, Finnhub::defaults}},
      {"marketaux", {[] { return std::unique_ptr<NewsApi>(new Marketaux()); }, Marketaux::defaults}},
      {"alphavantage", {[] { return std::unique_ptr<NewsApi>(new AlphaVantage()); }, AlphaVantage::defaults}},
      {"yahoo",
       {[] { return std::unique_ptr<NewsApi>(new FrameworkApi("yahoo", "Yahoo Finance news (removed 11/20: no yfinance news)", "per_symbol", {"OSA_YAHOO_NEWS_REMOVED"})); },
        [] { return ojson::parse(R"({"enabled": false, "poll_sec": 300, "slow_poll_sec": 3600, "rate_per_min": 40, "max_symbols": 150})"); }}},
      {"nasdaq", {[] { return std::unique_ptr<NewsApi>(new Nasdaq()); }, Nasdaq::defaults}},
      {"sec", {[] { return std::unique_ptr<NewsApi>(new SecCurrent()); }, SecCurrent::defaults}},
      {"sec_filings", {[] { return std::unique_ptr<NewsApi>(new SecFilings()); }, SecFilings::defaults}},
      {"wires", {[] { return std::unique_ptr<NewsApi>(new Wires()); }, Wires::defaults}},
      {"nasdaq_halts", {[] { return std::unique_ptr<NewsApi>(new NasdaqHalts()); }, NasdaqHalts::defaults}},
      {"google", {[] { return std::unique_ptr<NewsApi>(new Google()); }, Google::defaults}},
      {"polygon",
       {[] { return std::unique_ptr<NewsApi>(new FrameworkApi("polygon", "Polygon.io ticker news", "per_symbol", {"POLYGON_API_KEY"})); },
        [] { return ojson::parse(R"({"enabled": false, "poll_sec": 120, "slow_poll_sec": 3600, "rate_per_min": 5, "batch_size": 1})"); }}},
      {"tiingo",
       {[] { return std::unique_ptr<NewsApi>(new FrameworkApi("tiingo", "Tiingo news", "batch", {"TIINGO_API_KEY"})); },
        [] { return ojson::parse(R"({"enabled": false, "poll_sec": 300, "slow_poll_sec": 3600, "rate_per_min": 30, "batch_size": 50})"); }}},
      {"webull",
       {[] { return std::unique_ptr<NewsApi>(new FrameworkApi("webull", "Webull news", "per_symbol", {})); },
        [] { return ojson::parse(R"({"enabled": false, "poll_sec": 600, "slow_poll_sec": 3600, "rate_per_min": 10, "batch_size": 1})"); }}},
      {"stocktwits",
       {[] { return std::unique_ptr<NewsApi>(new FrameworkApi("stocktwits", "Stocktwits symbol stream", "per_symbol", {})); },
        [] { return ojson::parse(R"({"enabled": false, "poll_sec": 600, "slow_poll_sec": 3600, "rate_per_min": 30, "batch_size": 1})"); }}},
      {"email", {[] { return std::unique_ptr<NewsApi>(new Email()); }, Email::defaults}},
  };
  return r;
}

}  // namespace


const std::vector<std::string> &news_api_names() {
  static const std::vector<std::string> names = [] {
    std::vector<std::string> n;
    for (auto &e : registry()) n.push_back(e.first);
    return n;
  }();
  return names;
}

std::string news_api_doc(const std::string &name) {
  // each module's DOC (osa_public python/osa_news/osa_news/apis/*.py, the reference)
  static const std::map<std::string, std::string> docs = {
      {"finviz", "Needs FINVIZ_AUTH_TOKEN (Finviz Elite)."},
      {"benzinga", "Needs BENZINGA_API_KEY."},
      {"alpaca", "Needs APCA_API_KEY_ID and APCA_API_SECRET_KEY."},
      {"massive", "Needs MASSIVE_API_KEY. sources: news (ticker news), benzinga (the Benzinga add-on)."},
      {"finnhub", "Needs FINNHUB_API_KEY (free tier 60 requests a minute)."},
      {"marketaux", "Needs MARKETAUX_API_TOKEN. Free tier: 100 requests a day (max_requests_per_day 90), 3 articles a request."},
      {"alphavantage", "Needs ALPHAVANTAGE_API_KEY. Free tier: 25 requests a day (max_requests_per_day 20)."},
      {"yahoo", "Removed 11/20: osa_prod reads news through Alpaca and Finviz (no yfinance)."},
      {"sec", "user_agent: 'Name contact@example.com' (required by the SEC)."},
      {"sec_filings", "user_agent: 'Name contact@example.com' (required by the SEC)."},
      {"polygon", "Endpoint: https://api.polygon.io/v2/reference/news?ticker=SYM&published_utc.gte=ISO&limit=50 (apiKey). "
                  "Needs POLYGON_API_KEY."},
      {"tiingo", "Endpoint: https://api.tiingo.com/tiingo/news?tickers=A,B&startDate=YYYY-MM-DD (Authorization: Token KEY). "
                 "Needs TIINGO_API_KEY (news needs a paid plan)."},
      {"webull", "Webull OpenAPI has no documented news endpoint for the SIP trader account; the app news feed is not an "
                 "API. Placeholder for when one is offered (keys would be the SIP trader ones in ~/.config/osa/webull.env)."},
      {"email", "Needs OSA_GMAIL_USER and OSA_GMAIL_APP_PASSWORD (a Gmail app password; drsecrets alerts/gmail) and "
                "\"rules\" in its api_settings.json: [{\"name\", \"from\", \"subject\", \"kind\", \"symbols\"}]. "
                "mark_seen / processed_mailbox: each processed message is marked read and moved (else read only)."},
      {"stocktwits", "Endpoint: https://api.stocktwits.com/api/2/streams/symbol/SYM.json (messages, not news: a chatter "
                     "count, not headlines). No key; new API registrations are closed."},
  };
  auto it = docs.find(name);
  return it == docs.end() ? std::string() : it->second;
}

std::unique_ptr<NewsApi> make_api(const std::string &name, const std::string &data_dir, HttpFetch transport) {
  for (auto &e : registry()) {
    if (e.first != name) continue;
    auto api = e.second.make();
    api->data = data_dir.empty() ? data_dir_default() : data_dir;
    // a framework's DEFAULTS: Framework's {'enabled': False} under the module's own
    ojson defaults = e.second.defaults();
    api->settings = load_settings(name, defaults, api->data);
    api->transport = std::move(transport);
    return api;
  }
  throw std::invalid_argument("unknown news API '" + name + "' (known: " + join(news_api_names(), ", ") + ")");
}

}  // namespace osan
