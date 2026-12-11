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

// news_items.cpp - see news_items.h. The tables (html5 entities, Unicode case / space tables, the tag and rating
// patterns) are generated from the Python news stack by gen_news_tables.py into news_tables.h.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#define PCRE2_CODE_UNIT_WIDTH 8
#include "news_items.h"

#include <pcre2.h>
#include <openssl/sha.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <dirent.h>
#include <fnmatch.h>
#include <glob.h>

#include <algorithm>
#include <charconv>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <fstream>
#include <mutex>
#include <sstream>
#include <unordered_map>

#include "news_tables.h"

namespace osan {

// =============================================================================================================
// UTF-8
// =============================================================================================================
namespace {

std::u32string decode(const std::string &s) {
  std::u32string out;
  out.reserve(s.size());
  const unsigned char *p = (const unsigned char *)s.data();
  size_t n = s.size(), i = 0;
  while (i < n) {
    unsigned c = p[i];
    if (c < 0x80) { out.push_back(c); ++i; continue; }
    int len = 0;
    unsigned cp = 0, min = 0;
    if ((c & 0xE0) == 0xC0) { len = 2; cp = c & 0x1F; min = 0x80; }
    else if ((c & 0xF0) == 0xE0) { len = 3; cp = c & 0x0F; min = 0x800; }
    else if ((c & 0xF8) == 0xF0) { len = 4; cp = c & 0x07; min = 0x10000; }
    bool ok = len > 0 && i + len <= n;
    for (int k = 1; ok && k < len; ++k) {
      if ((p[i + k] & 0xC0) != 0x80) ok = false;
      else cp = (cp << 6) | (p[i + k] & 0x3F);
    }
    if (ok && (cp < min || cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF))) ok = false;
    if (!ok) { out.push_back(0xFFFD); ++i; continue; }
    out.push_back(cp);
    i += len;
  }
  return out;
}

void put(std::string &out, unsigned cp) {
  if (cp < 0x80) out.push_back((char)cp);
  else if (cp < 0x800) { out.push_back((char)(0xC0 | (cp >> 6))); out.push_back((char)(0x80 | (cp & 0x3F))); }
  else if (cp < 0x10000) {
    out.push_back((char)(0xE0 | (cp >> 12))); out.push_back((char)(0x80 | ((cp >> 6) & 0x3F)));
    out.push_back((char)(0x80 | (cp & 0x3F)));
  } else {
    out.push_back((char)(0xF0 | (cp >> 18))); out.push_back((char)(0x80 | ((cp >> 12) & 0x3F)));
    out.push_back((char)(0x80 | ((cp >> 6) & 0x3F))); out.push_back((char)(0x80 | (cp & 0x3F)));
  }
}

std::string encode(const std::u32string &s) {
  std::string out;
  out.reserve(s.size());
  for (char32_t c : s) put(out, c);
  return out;
}

// ---- the Unicode tables ----
bool in_ranges(const tables::CpRange *r, unsigned n, unsigned cp) {
  unsigned lo = 0, hi = n;
  while (lo < hi) {
    unsigned mid = (lo + hi) / 2;
    if (cp < r[mid].lo) hi = mid;
    else if (cp > r[mid].hi) lo = mid + 1;
    else return true;
  }
  return false;
}
const char *in_map(const tables::CpMap *m, unsigned n, unsigned cp) {
  unsigned lo = 0, hi = n;
  while (lo < hi) {
    unsigned mid = (lo + hi) / 2;
    if (cp < m[mid].cp) hi = mid;
    else if (cp > m[mid].cp) lo = mid + 1;
    else return m[mid].to;
  }
  return nullptr;
}
bool is_space(unsigned cp) { return in_ranges(tables::SPACE, tables::N_SPACE, cp); }
bool is_cased(unsigned cp) { return in_ranges(tables::CASED, tables::N_CASED, cp); }
bool is_upper(unsigned cp) { return in_ranges(tables::ISUPPER, tables::N_ISUPPER, cp); }
bool is_lower(unsigned cp) { return in_ranges(tables::ISLOWER, tables::N_ISLOWER, cp); }
bool is_titlecase(unsigned cp) { return in_ranges(tables::ISTITLE, tables::N_ISTITLE, cp); }

void append_mapped(std::u32string &out, const tables::CpMap *m, unsigned n, char32_t c) {
  const char *to = in_map(m, n, c);
  if (!to) { out.push_back(c); return; }
  std::u32string t = decode(to);
  out += t;
}

bool is_case_ignorable(unsigned cp) { return in_ranges(tables::CASE_IGNORABLE, tables::N_CASE_IGNORABLE, cp); }

// CPython's handle_capital_sigma: U+03A3 lowers to the final sigma after a cased letter (case-ignorable ones
// skipped) when no cased letter follows
char32_t lower_sigma(const std::u32string &s, size_t i) {
  long j = (long)i - 1;
  char32_t c = 0;
  for (; j >= 0; --j) {
    c = s[j];
    if (!is_case_ignorable(c)) break;
  }
  bool final_sigma = j >= 0 && is_cased(c);
  if (final_sigma && i + 1 < s.size()) {
    size_t k = i + 1;
    for (; k < s.size(); ++k) {
      c = s[k];
      if (!is_case_ignorable(c)) break;
    }
    final_sigma = k == s.size() || !is_cased(c);
  }
  return final_sigma ? 0x3C2 : 0x3C3;
}

std::u32string lower32(const std::u32string &s) {
  std::u32string out;
  out.reserve(s.size());
  for (size_t i = 0; i < s.size(); ++i) {
    if (s[i] == 0x3A3) out.push_back(lower_sigma(s, i));
    else append_mapped(out, tables::LOWER, tables::N_LOWER, s[i]);
  }
  return out;
}

std::u32string split_join(const std::u32string &s) {      // ' '.join(s.split())
  std::u32string out;
  size_t i = 0, n = s.size();
  while (i < n) {
    while (i < n && is_space(s[i])) ++i;
    if (i >= n) break;
    size_t j = i;
    while (j < n && !is_space(s[j])) ++j;
    if (!out.empty()) out.push_back(U' ');
    out.append(s, i, j - i);
    i = j;
  }
  return out;
}

std::u32string rstrip32(const std::u32string &s) {
  size_t e = s.size();
  while (e > 0 && is_space(s[e - 1])) --e;
  return s.substr(0, e);
}

std::vector<std::u32string> split_ws(const std::u32string &s) {
  std::vector<std::u32string> out;
  size_t i = 0, n = s.size();
  while (i < n) {
    while (i < n && is_space(s[i])) ++i;
    if (i >= n) break;
    size_t j = i;
    while (j < n && !is_space(s[j])) ++j;
    out.push_back(s.substr(i, j - i));
    i = j;
  }
  return out;
}

std::string to_s(const std::u32string &s) { return encode(s); }

}  // namespace

std::string py_lower(const std::string &s) { return encode(lower32(decode(s))); }
std::string py_upper(const std::string &s) {
  std::u32string in = decode(s), out;
  for (char32_t c : in) append_mapped(out, tables::UPPER, tables::N_UPPER, c);
  return encode(out);
}
std::string py_title(const std::string &s) {
  std::u32string in = decode(s), out;
  bool prev = false;
  for (size_t i = 0; i < in.size(); ++i) {
    char32_t c = in[i];
    if (prev && c == 0x3A3) out.push_back(lower_sigma(in, i));
    else if (prev) append_mapped(out, tables::LOWER, tables::N_LOWER, c);
    else append_mapped(out, tables::TITLE, tables::N_TITLE, c);
    prev = is_cased(c);
  }
  return encode(out);
}
bool py_islower(const std::string &s) {
  bool cased = false;
  for (char32_t c : decode(s)) {
    if (is_upper(c) || is_titlecase(c)) return false;
    if (!cased && is_lower(c)) cased = true;
  }
  return cased;
}
std::string py_strip(const std::string &s) {
  std::u32string u = decode(s);
  size_t b = 0, e = u.size();
  while (b < e && is_space(u[b])) ++b;
  while (e > b && is_space(u[e - 1])) --e;
  return encode(u.substr(b, e - b));
}
size_t py_len(const std::string &utf8) { return decode(utf8).size(); }

// =============================================================================================================
// The clock and the time zone
// =============================================================================================================
static double g_fake_now = 0;
static bool g_fake_env_read = false;

void set_fake_now(double ts) { g_fake_now = ts; g_fake_env_read = true; }

double utc_now() {
  if (!g_fake_env_read) {
    g_fake_env_read = true;
    const char *e = std::getenv("OSA_NEWS_FAKE_NOW");
    if (e && *e) g_fake_now = std::atof(e);
  }
  if (g_fake_now > 0) return g_fake_now;
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  return tv.tv_sec + tv.tv_usec / 1e6;
}

namespace {

void ensure_tz() {
  // items._et() is ZoneInfo('America/New_York') whatever TZ says: the C++ side uses the C library's zone,
  // so TZ is set to it once (the managers run with TZ=America/New_York anyway)
  static std::once_flag once;
  std::call_once(once, [] {
    const char *tz = std::getenv("TZ");
    if (!tz || std::strcmp(tz, "America/New_York") != 0) setenv("TZ", "America/New_York", 1);
    tzset();
  });
}

long gmtoff_at(long long utc) {
  ensure_tz();
  time_t t = (time_t)utc;
  struct tm tm;
  localtime_r(&t, &tm);
  return tm.tm_gmtoff;
}

bool valid_date(int y, int m, int d) {
  static const int dim[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
  if (y < 1 || y > 9999 || m < 1 || m > 12 || d < 1) return false;
  int n = dim[m - 1];
  if (m == 2 && ((y % 4 == 0 && y % 100 != 0) || y % 400 == 0)) n = 29;
  return d <= n;
}

long long days_from_civil(long long y, unsigned m, unsigned d) {
  y -= m <= 2;
  const long long era = (y >= 0 ? y : y - 399) / 400;
  const unsigned yoe = (unsigned)(y - era * 400);
  const unsigned doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
  const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return era * 146097 + (long long)doe - 719468;
}

struct Naive {
  int y = 1970, mo = 1, d = 1, h = 0, mi = 0, s = 0, us = 0;
};

long long naive_seconds(const Naive &n) {
  return days_from_civil(n.y, n.mo, n.d) * 86400LL + n.h * 3600LL + n.mi * 60LL + n.s;
}

// A naive US Eastern time -> Unix seconds, the way ZoneInfo reads it with fold=0: the earlier of two readings
// in the fall-back hour, the offset from before the change in the spring-forward gap
long long eastern_to_utc(long long local) {
  long before = gmtoff_at(local - 86400), after = gmtoff_at(local + 86400);
  if (before == after) return local - before;
  bool vb = gmtoff_at(local - before) == before, va = gmtoff_at(local - after) == after;
  if (vb || !va) return local - before;
  return local - after;
}

// Python's float -> (seconds, microseconds) with ROUND_HALF_EVEN (datetime.fromtimestamp)
void split_timestamp(double v, long long &sec, int &us) {
  double ip;
  double fp = std::modf(v, &ip);
  fp *= 1e6;
  double r = std::nearbyint(fp);          // the default rounding mode is half even
  if (r >= 1e6) { r -= 1e6; ip += 1.0; }
  else if (r < 0) { r += 1e6; ip -= 1.0; }
  sec = (long long)ip;
  us = (int)r;
}

}  // namespace

std::string utc_strftime(double ts, const char *fmt) {
  long long sec;
  int us;
  split_timestamp(ts, sec, us);
  time_t t = (time_t)sec;
  struct tm tm;
  gmtime_r(&t, &tm);
  char buf[128];
  size_t n = std::strftime(buf, sizeof buf, fmt, &tm);
  return std::string(buf, n);
}

std::string iso(double ts) { return utc_strftime(ts, "%Y-%m-%dT%H:%M:%SZ"); }

std::string et_day(double ts) {
  ensure_tz();
  long long sec;
  int us;
  split_timestamp(ts, sec, us);
  time_t t = (time_t)sec;
  struct tm tm;
  localtime_r(&t, &tm);
  char buf[16];
  std::snprintf(buf, sizeof buf, "%04d-%02d-%02d", tm.tm_year + 1900, tm.tm_mon + 1, tm.tm_mday);
  return buf;
}

When When::from_json(const ojson &v) {
  if (v.is_string()) return of_text(v.get<std::string>());
  if (v.is_number()) return of_number(v.get<double>());
  if (v.is_boolean()) return of_number(v.get<bool>() ? 1 : 0);
  return none();
}

// ---- datetime.fromisoformat (CPython 3.12, _datetimemodule.c) ----
namespace {

bool is_d(char c) { return c >= '0' && c <= '9'; }

// parse exactly n digits at p (p < end and NUL-terminated semantics: past end reads '\0')
const char *parse_digits(const char *p, const char *strend, int *var, size_t n) {
  int v = 0;
  for (size_t i = 0; i < n; ++i, ++p) {
    char c = p < strend ? *p : '\0';
    if (!is_d(c)) return nullptr;
    v = v * 10 + (c - '0');
  }
  *var = v;
  return p;
}

// returns <0 error, 0 ok at the end, 1 ok with something left
int parse_hh_mm_ss_ff(const char *tstr, const char *tstr_end, const char *strend, int *hour, int *minute,
                      int *second, int *microsecond) {
  *hour = *minute = *second = *microsecond = 0;
  const char *p = tstr;
  const char *p_end = tstr_end;
  int *vals[3] = {hour, minute, second};
  bool has_separator = true;
  size_t i = 0;
  for (; i < 3; ++i) {
    p = parse_digits(p, strend, vals[i], 2);
    if (!p) return -3;
    char c = p < strend ? *p : '\0';
    ++p;
    if (i == 0) has_separator = (c == ':');
    if (p >= p_end) return c != '\0';
    else if (has_separator && c == ':') continue;
    else if (c == '.' || c == ',') break;
    else if (!has_separator) --p;
    else return -4;
  }
  size_t len_remains = p_end - p;
  size_t to_parse = len_remains >= 6 ? 6 : len_remains;
  if (to_parse == 0) return -3;
  p = parse_digits(p, strend, microsecond, to_parse);
  if (!p) return -3;
  static const int correction[] = {100000, 10000, 1000, 100, 10};
  if (to_parse < 6) *microsecond *= correction[to_parse - 1];
  while (p < strend && is_d(*p)) ++p;
  return (p < strend ? *p : '\0') != '\0';
}

// the time part: 0 ok naive, 1 ok with an offset, <0 error
int parse_isoformat_time(const char *dtstr, size_t dtlen, int *hour, int *minute, int *second, int *us,
                         int *tzoffset, int *tzus) {
  const char *p = dtstr, *p_end = dtstr + dtlen;
  const char *tz = p;
  do {
    if (tz < p_end && (*tz == 'Z' || *tz == '+' || *tz == '-')) break;
  } while (++tz < p_end);
  int rv = parse_hh_mm_ss_ff(dtstr, tz, p_end, hour, minute, second, us);
  if (rv < 0) return rv;
  if (tz == p_end) return rv == 1 ? -5 : 0;
  if (*tz == 'Z') {
    *tzoffset = 0;
    *tzus = 0;
    return (tz + 1 < p_end) ? -5 : 1;
  }
  int sign = *tz == '-' ? -1 : 1;
  ++tz;
  int th = 0, tm = 0, ts = 0;
  rv = parse_hh_mm_ss_ff(tz, p_end, p_end, &th, &tm, &ts, tzus);
  *tzoffset = sign * (th * 3600 + tm * 60 + ts);
  *tzus *= sign;
  return rv ? -5 : 1;
}

// fromisoformat for a text that starts with YYYY-MM-DD: (ok, naive time, offset seconds or nullopt)
bool fromisoformat(const std::string &s, Naive &out, std::optional<double> &offset) {
  offset.reset();
  if (s.size() < 10) return false;
  const char *d = s.data();
  int y, m, dd;
  if (!parse_digits(d, d + s.size(), &y, 4) || d[4] != '-' || !parse_digits(d + 5, d + s.size(), &m, 2) || d[7] != '-' ||
      !parse_digits(d + 8, d + s.size(), &dd, 2))
    return false;
  if (!valid_date(y, m, dd)) return false;
  out = Naive();
  out.y = y; out.mo = m; out.d = dd;
  if (s.size() == 10) return true;
  const char *t = d + 11;
  size_t tlen = s.size() - 11;
  int h = 0, mi = 0, se = 0, us = 0, tzo = 0, tzus = 0;
  int rv = parse_isoformat_time(t, tlen, &h, &mi, &se, &us, &tzo, &tzus);
  if (rv < 0) return false;
  if (h > 23 || mi > 59 || se > 59) return false;
  out.h = h; out.mi = mi; out.s = se; out.us = us;
  if (rv == 1) {
    double off = tzo + tzus / 1e6;
    if (!(off > -86400 && off < 86400)) return false;
    offset = off;
  }
  return true;
}

// Python int() of a str (ASCII digits, an optional sign, white space around, single underscores between digits)
bool py_int(const std::u32string &s32, long long &out) {
  std::u32string s = s32;
  size_t b = 0, e = s.size();
  while (b < e && is_space(s[b])) ++b;
  while (e > b && is_space(s[e - 1])) --e;
  if (b >= e) return false;
  bool neg = false;
  if (s[b] == U'+' || s[b] == U'-') { neg = s[b] == U'-'; ++b; }
  if (b >= e) return false;
  long long v = 0;
  bool last_us = true;           // no leading underscore
  for (size_t i = b; i < e; ++i) {
    char32_t c = s[i];
    if (c == U'_') {
      if (last_us) return false;
      last_us = true;
      continue;
    }
    int digit = -1;
    if (c >= U'0' && c <= U'9') digit = (int)(c - U'0');
    else if (in_ranges(tables::ISDIGIT, tables::N_ISDIGIT, c)) {
      // a Unicode decimal digit: its value is its offset in its block of ten (Nd digits come in runs of ten)
      unsigned base = c;
      while (base > 0 && in_ranges(tables::ISDIGIT, tables::N_ISDIGIT, base - 1) && (c - (base - 1)) < 10) --base;
      digit = (int)((c - base) % 10);
    } else {
      return false;
    }
    last_us = false;
    if (v < (long long)4e17) v = v * 10 + digit;
  }
  if (last_us) return false;
  out = neg ? -v : v;
  return true;
}

const char *MONTHNAMES[] = {"jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec",
                            "january", "february", "march", "april", "may", "june", "july", "august", "september",
                            "october", "november", "december"};
const char *DAYNAMES[] = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"};

// email._parseaddr._parsedate_tz -> (naive fields, tz offset seconds or nullopt for none / -0000); false = None
bool parsedate_tz(const std::string &text, Naive &out, std::optional<long long> &tzoff) {
  std::u32string data32 = decode(text);
  std::vector<std::u32string> data = split_ws(data32);
  if (data.empty()) return false;
  auto lower = [](const std::u32string &s) { return lower32(s); };
  auto in_list = [](const std::u32string &s, const char *const *list, int n) {
    std::string u = encode(s);
    for (int i = 0; i < n; ++i)
      if (u == list[i]) return i;
    return -1;
  };
  if ((!data[0].empty() && data[0].back() == U',') || in_list(lower(data[0]), DAYNAMES, 7) >= 0) {
    data.erase(data.begin());
  } else {
    size_t i = data[0].rfind(U',');
    if (i != std::u32string::npos) data[0] = data[0].substr(i + 1);
  }
  if (data.size() == 3) {
    std::vector<std::u32string> stuff;
    size_t st = 0;
    const std::u32string &d0 = data[0];
    while (true) {
      size_t k = d0.find(U'-', st);
      if (k == std::u32string::npos) { stuff.push_back(d0.substr(st)); break; }
      stuff.push_back(d0.substr(st, k - st));
      st = k + 1;
    }
    if (stuff.size() == 3) {
      std::vector<std::u32string> nd = stuff;
      nd.insert(nd.end(), data.begin() + 1, data.end());
      data = nd;
    }
  }
  if (data.size() == 4) {
    std::u32string s = data[3];
    size_t i = s.find(U'+');
    if (i == std::u32string::npos) i = s.find(U'-');
    if (i != std::u32string::npos && i > 0) {
      data.resize(3);
      data.push_back(s.substr(0, i));
      data.push_back(s.substr(i));
    } else {
      data.push_back(U"");
    }
  }
  if (data.size() < 5) return false;
  data.resize(5);
  std::u32string dd = data[0], mm = data[1], yy = data[2], tm = data[3], tz = data[4];
  if (dd.empty() || mm.empty() || yy.empty()) return false;
  mm = lower(mm);
  int mi = in_list(mm, MONTHNAMES, 24);
  if (mi < 0) {
    std::u32string t = dd;
    dd = mm;
    mm = lower(t);
    mi = in_list(mm, MONTHNAMES, 24);
    if (mi < 0) return false;
  }
  int month = mi + 1;
  if (month > 12) month -= 12;
  if (dd.back() == U',') dd.pop_back();
  size_t ci = yy.find(U':');
  if (ci != std::u32string::npos && ci > 0) std::swap(yy, tm);
  if (yy.empty()) return false;               // yy[-1] IndexError
  if (yy.back() == U',') {
    yy.pop_back();
    if (yy.empty()) return false;
  }
  {
    char32_t c0 = yy[0];
    bool dig = (c0 >= U'0' && c0 <= U'9') || in_ranges(tables::ISDIGIT, tables::N_ISDIGIT, c0);
    if (!dig) std::swap(yy, tz);
  }
  if (tm.empty()) return false;               // tm[-1] IndexError
  if (tm.back() == U',') tm.pop_back();
  auto split_on = [](const std::u32string &s, char32_t ch) {
    std::vector<std::u32string> out;
    size_t st = 0;
    while (true) {
      size_t k = s.find(ch, st);
      if (k == std::u32string::npos) { out.push_back(s.substr(st)); break; }
      out.push_back(s.substr(st, k - st));
      st = k + 1;
    }
    return out;
  };
  std::vector<std::u32string> tms = split_on(tm, U':');
  std::u32string thh, tmm, tss;
  if (tms.size() == 2) { thh = tms[0]; tmm = tms[1]; tss = U"0"; }
  else if (tms.size() == 3) { thh = tms[0]; tmm = tms[1]; tss = tms[2]; }
  else if (tms.size() == 1 && tms[0].find(U'.') != std::u32string::npos) {
    std::vector<std::u32string> t2 = split_on(tms[0], U'.');
    if (t2.size() == 2) { thh = t2[0]; tmm = t2[1]; tss = U"0"; }
    else if (t2.size() == 3) { thh = t2[0]; tmm = t2[1]; tss = t2[2]; }
    else return false;
  } else {
    return false;
  }
  long long y, d, h, mn, sc;
  if (!py_int(yy, y) || !py_int(dd, d) || !py_int(thh, h) || !py_int(tmm, mn) || !py_int(tss, sc)) return false;
  if (y < 100) y += y > 68 ? 1900 : 2000;
  std::optional<long long> off;
  std::u32string tzu;
  for (char32_t c : tz) append_mapped(tzu, tables::UPPER, tables::N_UPPER, c);
  static const std::pair<const char *, int> ZONES[] = {
      {"UT", 0}, {"UTC", 0}, {"GMT", 0}, {"Z", 0}, {"AST", -400}, {"ADT", -300}, {"EST", -500}, {"EDT", -400},
      {"CST", -600}, {"CDT", -500}, {"MST", -700}, {"MDT", -600}, {"PST", -800}, {"PDT", -700}};
  std::string tzs = encode(tzu);
  bool found = false;
  for (auto &z : ZONES)
    if (tzs == z.first) { off = z.second; found = true; }
  if (!found) {
    long long v;
    if (py_int(tzu, v)) off = v;
    if (off && *off == 0 && !tzu.empty() && tzu[0] == U'-') off.reset();
  }
  if (off && *off) {
    long long v = *off, sign = 1;
    if (v < 0) { sign = -1; v = -v; }
    off = sign * ((v / 100) * 3600 + (v % 100) * 60);
  }
  // datetime(*dtuple[:6]) (and the timezone) must be valid
  if (!valid_date((int)std::min<long long>(y, 100000), (int)std::min<long long>(std::max<long long>(month, 0), 13),
                  (int)std::min<long long>(std::max<long long>(d, 0), 99)))
    return false;
  if (h < 0 || h > 23 || mn < 0 || mn > 59 || sc < 0 || sc > 59) return false;
  if (off && (*off <= -86400 || *off >= 86400)) return false;
  out = Naive();
  out.y = (int)y; out.mo = month; out.d = (int)d; out.h = (int)h; out.mi = (int)mn; out.s = (int)sc;
  tzoff = off;
  return true;
}

}  // namespace

std::optional<double> parse_iso(const std::string &text) {
  if (text.empty()) return std::nullopt;
  std::string t;
  for (char c : text) {
    if (c == 'Z') t += "+00:00";
    else t.push_back(c);
  }
  Naive n;
  std::optional<double> off;
  // datetime.fromisoformat of the whole text: the date part must be YYYY-MM-DD here (the only form the news
  // stack writes; other ISO forms fall through to None)
  if (!fromisoformat(t, n, off)) return std::nullopt;
  double base = (double)naive_seconds(n) + n.us / 1e6;
  if (!off) return base;                                   // naive = UTC
  return base - *off;
}

std::optional<double> parse_time(const When &w, bool eastern_if_naive) {
  if (w.kind == When::NONE) return std::nullopt;
  if (w.kind == When::TIME) return w.value;
  if (w.kind == When::NUMBER) {
    double v = w.value;
    if (v > 1e11) v = v / 1000.0;
    long long sec;
    int us;
    split_timestamp(v, sec, us);
    return (double)sec + us / 1e6;
  }
  if (w.text.empty()) return std::nullopt;
  std::string text = py_strip(w.text);
  Naive n;
  bool have = false;
  std::optional<double> off;
  // re.match(r'^\d{4}-\d{2}-\d{2}', text) (ASCII digits: other digits fail fromisoformat anyway)
  if (text.size() >= 10 && is_d(text[0]) && is_d(text[1]) && is_d(text[2]) && is_d(text[3]) && text[4] == '-' &&
      is_d(text[5]) && is_d(text[6]) && text[7] == '-' && is_d(text[8]) && is_d(text[9])) {
    std::string t;
    bool sp = false;
    for (char c : text) {
      if (c == 'Z') t += "+00:00";
      else if (c == ' ' && !sp) { t.push_back('T'); sp = true; }
      else t.push_back(c);
    }
    have = fromisoformat(t, n, off);
  }
  if (!have) {
    std::optional<long long> tz;
    if (parsedate_tz(text, n, tz)) {
      have = true;
      if (tz) off = (double)*tz;
    }
  }
  if (!have) {
    static std::vector<std::unique_ptr<Regex>> res;
    static std::once_flag once;
    std::call_once(once, [] {
      for (unsigned i = 0; i < tables::N_STRPTIME; ++i) res.emplace_back(new Regex(tables::STRPTIME[i].pattern, true));
    });
    for (unsigned i = 0; i < tables::N_STRPTIME && !have; ++i) {
      auto g = res[i]->match_groups(text);
      if (!g || (*g)[0].size() != text.size()) continue;
      auto grp = [&](const char *name) -> std::string {
        int k = res[i]->group_index(name);
        return k >= 0 && k < (int)g->size() ? (*g)[k] : std::string();
      };
      auto num = [](const std::string &s) {
        long long v = 0;
        py_int(decode(s), v);
        return v;
      };
      Naive t;
      t.y = (int)num(grp("Y"));
      t.d = (int)num(grp("d"));
      if (i <= 1) t.mo = (int)num(grp("m"));
      else {
        std::string mname = py_lower(grp(i == 2 ? "b" : "B"));
        for (int k = 0; k < 24; ++k)
          if (mname == MONTHNAMES[k]) t.mo = k % 12 + 1;
      }
      if (i == 0) {
        t.h = (int)num(grp("H"));
        t.mi = (int)num(grp("M"));
        t.s = (int)num(grp("S"));
      }
      if (!valid_date(t.y, t.mo, t.d) || t.h > 23 || t.mi > 59 || t.s > 59) continue;
      n = t;
      have = true;
      off.reset();
    }
  }
  if (!have) return std::nullopt;
  long long local = naive_seconds(n);
  if (off) return (double)local + n.us / 1e6 - *off;
  if (eastern_if_naive) return (double)eastern_to_utc(local) + n.us / 1e6;
  return (double)local + n.us / 1e6;
}

// =============================================================================================================
// Regex (PCRE2, UTF + UCP: Python's str patterns)
// =============================================================================================================
// Python's str patterns: \w is a letter, a number or '_' (str.isalnum), so \b and \w are rewritten to that class;
// PCRE2's UCP \w also takes the combining marks (Mn) and the connector punctuation (Pc), which Python does not
static std::string python_pattern(const std::string &p) {
  static const std::string W = "\\p{L}\\p{N}_";
  std::string out;
  bool in_class = false;
  size_t class_start = 0;
  for (size_t i = 0; i < p.size(); ++i) {
    char c = p[i];
    if (c == '\\' && i + 1 < p.size()) {
      char e = p[i + 1];
      ++i;
      if (!in_class && e == 'b') out += "(?:(?<=[" + W + "])(?![" + W + "])|(?<![" + W + "])(?=[" + W + "]))";
      else if (!in_class && e == 'B') out += "(?:(?<=[" + W + "])(?=[" + W + "])|(?<![" + W + "])(?![" + W + "]))";
      else if (e == 'w') out += in_class ? W : "[" + W + "]";
      else if (e == 'W' && !in_class) out += "[^" + W + "]";
      else if (e == 'b' && in_class) out += "\\x08";
      else {
        out.push_back('\\');
        out.push_back(e);
      }
      continue;
    }
    if (!in_class && c == '[') {
      in_class = true;
      out.push_back(c);
      class_start = out.size();
      if (i + 1 < p.size() && p[i + 1] == '^') { out.push_back('^'); ++i; class_start = out.size(); }
      if (i + 1 < p.size() && p[i + 1] == ']') { out.push_back(']'); ++i; }   // a ']' first is a literal
      continue;
    }
    if (in_class && c == ']') in_class = false;
    out.push_back(c);
  }
  (void)class_start;
  return out;
}

Regex::Regex(const std::string &pattern_in, bool ignore_case) : fold_(ignore_case) {
  std::string pattern = python_pattern(pattern_in);
  int err;
  PCRE2_SIZE off;
  uint32_t flags = PCRE2_UTF | PCRE2_UCP | PCRE2_MATCH_INVALID_UTF | (ignore_case ? PCRE2_CASELESS : 0);
  pcre2_compile_context *cc = pcre2_compile_context_create(nullptr);
  pcre2_set_newline(cc, PCRE2_NEWLINE_LF);
  code_ = pcre2_compile((PCRE2_SPTR)pattern.c_str(), pattern.size(), flags, &err, &off, cc);
  pcre2_compile_context_free(cc);
  if (!code_) {
    PCRE2_UCHAR buf[256];
    pcre2_get_error_message(err, buf, sizeof buf);
    throw std::runtime_error("regex " + pattern + ": " + (const char *)buf);
  }
  // OSA_NEWS_PCRE2_NO_JIT=1: the interpreter only (valgrind runs: the JIT's vector reads look like overreads to it)
  static const bool no_jit = [] { const char *v = std::getenv("OSA_NEWS_PCRE2_NO_JIT"); return v && *v == '1'; }();
  if (!no_jit) pcre2_jit_compile((pcre2_code *)code_, PCRE2_JIT_COMPLETE);
}
Regex::~Regex() {
  if (code_) pcre2_code_free((pcre2_code *)code_);
}
Regex::Regex(Regex &&o) noexcept : code_(o.code_), fold_(o.fold_) { o.code_ = nullptr; }
Regex &Regex::operator=(Regex &&o) noexcept {
  if (this != &o) {
    if (code_) pcre2_code_free((pcre2_code *)code_);
    code_ = o.code_;
    fold_ = o.fold_;
    o.code_ = nullptr;
  }
  return *this;
}

namespace {
struct MatchData {
  pcre2_match_data *md;
  explicit MatchData(void *code) { md = pcre2_match_data_create_from_pattern((pcre2_code *)code, nullptr); }
  ~MatchData() { pcre2_match_data_free(md); }
};
int do_match(void *code, const std::string &s, size_t start, uint32_t opts, pcre2_match_data *md) {
  int rc = pcre2_match((pcre2_code *)code, (PCRE2_SPTR)s.data(), s.size(), start, opts, md, nullptr);
  if (rc < 0 && rc != PCRE2_ERROR_NOMATCH && rc != PCRE2_ERROR_PARTIAL)   // e.g. the JIT stack: the interpreter
    rc = pcre2_match((pcre2_code *)code, (PCRE2_SPTR)s.data(), s.size(), start, opts | PCRE2_NO_JIT, md, nullptr);
  if (rc < 0 && rc != PCRE2_ERROR_NOMATCH)
    throw std::runtime_error("regex match failed (" + std::to_string(rc) + ")");
  return rc;
}
std::vector<std::string> groups_of(void *code, const std::string &s, pcre2_match_data *md) {
  uint32_t n = 0;
  pcre2_pattern_info((pcre2_code *)code, PCRE2_INFO_CAPTURECOUNT, &n);
  PCRE2_SIZE *ov = pcre2_get_ovector_pointer(md);
  std::vector<std::string> out;
  for (uint32_t i = 0; i <= n; ++i) {
    if (ov[2 * i] == PCRE2_UNSET) out.emplace_back();
    else out.emplace_back(s.substr(ov[2 * i], ov[2 * i + 1] - ov[2 * i]));
  }
  return out;
}
size_t next_char(const std::string &s, size_t i) {
  ++i;
  while (i < s.size() && ((unsigned char)s[i] & 0xC0) == 0x80) ++i;
  return i;
}
}  // namespace

bool Regex::search(const std::string &s0) const {
  const std::string &s = fold_ ? re_fold(s0) : s0;
  MatchData m(code_);
  return do_match(code_, s, 0, 0, m.md) >= 0;
}
bool Regex::match(const std::string &s0) const {
  const std::string &s = fold_ ? re_fold(s0) : s0;
  MatchData m(code_);
  return do_match(code_, s, 0, PCRE2_ANCHORED, m.md) >= 0;
}
std::optional<std::vector<std::string>> Regex::search_groups(const std::string &s0) const {
  const std::string &s = fold_ ? re_fold(s0) : s0;
  MatchData m(code_);
  if (do_match(code_, s, 0, 0, m.md) < 0) return std::nullopt;
  return groups_of(code_, s, m.md);
}
std::optional<std::vector<std::string>> Regex::match_groups(const std::string &s0) const {
  const std::string &s = fold_ ? re_fold(s0) : s0;
  MatchData m(code_);
  if (do_match(code_, s, 0, PCRE2_ANCHORED, m.md) < 0) return std::nullopt;
  return groups_of(code_, s, m.md);
}
int Regex::group_index(const std::string &name) const {
  int k = pcre2_substring_number_from_name((pcre2_code *)code_, (PCRE2_SPTR)name.c_str());
  return k < 0 ? -1 : k;
}
std::vector<std::vector<std::string>> Regex::finditer(const std::string &s0) const {
  const std::string &s = fold_ ? re_fold(s0) : s0;
  std::vector<std::vector<std::string>> out;
  MatchData m(code_);
  size_t pos = 0;
  while (pos <= s.size()) {
    if (do_match(code_, s, pos, 0, m.md) < 0) break;
    PCRE2_SIZE *ov = pcre2_get_ovector_pointer(m.md);
    out.push_back(groups_of(code_, s, m.md));
    if (ov[1] == ov[0]) {
      if (ov[1] >= s.size()) break;
      pos = next_char(s, ov[1]);
    } else {
      pos = ov[1];
    }
  }
  return out;
}
size_t Regex::count(const std::string &s) const { return finditer(s).size(); }
std::string Regex::sub(const std::string &repl, const std::string &s) const {
  std::string out;
  MatchData m(code_);
  size_t pos = 0, last = 0;
  while (pos <= s.size()) {
    if (do_match(code_, s, pos, 0, m.md) < 0) break;
    PCRE2_SIZE *ov = pcre2_get_ovector_pointer(m.md);
    out.append(s, last, ov[0] - last);
    out += repl;
    last = ov[1];
    if (ov[1] == ov[0]) {
      if (ov[1] >= s.size()) break;
      size_t nx = next_char(s, ov[1]);
      out.append(s, ov[1], nx - ov[1]);
      last = pos = nx;
    } else {
      pos = ov[1];
    }
  }
  if (last < s.size()) out.append(s, last, std::string::npos);
  return out;
}

std::string re_fold(const std::string &s) {
  bool ascii = true;
  for (unsigned char c : s)
    if (c >= 0x80) { ascii = false; break; }
  if (ascii) return s;
  std::string out;
  out.reserve(s.size());
  for (char32_t c : decode(s)) {
    const char *to = in_map(tables::FOLD, tables::N_FOLD, c);
    if (to) out += to;
    else put(out, c);
  }
  return out;
}

std::string re_escape(const std::string &s) {
  static const std::string special = "()[]{}?*+-|^$\\.&~# \t\n\r\v\f";
  std::string out;
  for (char c : s) {
    if (special.find(c) != std::string::npos) out.push_back('\\');
    out.push_back(c);
  }
  return out;
}

// =============================================================================================================
// html.unescape
// =============================================================================================================
namespace {
const std::unordered_map<std::string, std::string> &entities() {
  static std::unordered_map<std::string, std::string> m = [] {
    std::unordered_map<std::string, std::string> x;
    for (unsigned i = 0; i < tables::N_ENTITIES; ++i) x[tables::ENTITIES[i].name] = tables::ENTITIES[i].value;
    return x;
  }();
  return m;
}
bool is_hex(char32_t c) { return (c >= U'0' && c <= U'9') || (c >= U'a' && c <= U'f') || (c >= U'A' && c <= U'F'); }
}  // namespace

std::string html_unescape(const std::string &s) {
  if (s.find('&') == std::string::npos) return s;
  std::u32string u = decode(s), out;
  size_t i = 0, n = u.size();
  while (i < n) {
    if (u[i] != U'&') { out.push_back(u[i]); ++i; continue; }
    size_t j = i + 1;
    // #[0-9]+;?
    if (j < n && u[j] == U'#') {
      size_t k = j + 1;
      bool hex = false;
      if (k < n && u[k] >= U'0' && u[k] <= U'9') {
        while (k < n && u[k] >= U'0' && u[k] <= U'9') ++k;
      } else if (k < n && (u[k] == U'x' || u[k] == U'X') && k + 1 < n && is_hex(u[k + 1])) {
        hex = true;
        k += 1;
        while (k < n && is_hex(u[k])) ++k;
      } else {
        out.push_back(U'&');            // no match at this '&' (the named form never starts with '#')
        ++i;
        continue;
      }
      size_t digits_from = hex ? j + 2 : j + 1, digits_to = k;
      if (k < n && u[k] == U';') ++k;
      unsigned long long num = 0;
      bool big = false;
      for (size_t q = digits_from; q < digits_to; ++q) {
        char32_t c = u[q];
        unsigned d = c <= U'9' ? c - U'0' : (c | 0x20) - U'a' + 10;
        num = num * (hex ? 16 : 10) + d;
        if (num > 0x10FFFFULL * 16) big = true;
        if (big) num = 0x10FFFFULL * 16;
      }
      const char *inv = (num < 0x110000ULL) ? in_map(tables::INVALID_CHARREFS, tables::N_INVALID_CHARREFS, (unsigned)num) : nullptr;
      if (inv) {
        out += decode(inv);
      } else if ((num >= 0xD800 && num <= 0xDFFF) || num > 0x10FFFF) {
        out.push_back(0xFFFD);
      } else {
        bool invalid = false;
        for (unsigned q = 0; q < tables::N_INVALID_CODEPOINTS; ++q)
          if (tables::INVALID_CODEPOINTS[q] == num) invalid = true;
        if (!invalid) out.push_back((char32_t)num);
      }
      i = k;
      continue;
    }
    // [^\t\n\f <&#;]{1,32};?
    size_t k = j;
    while (k < n && k - j < 32) {
      char32_t c = u[k];
      if (c == U'\t' || c == U'\n' || c == U'\f' || c == U' ' || c == U'<' || c == U'&' || c == U'#' || c == U';') break;
      ++k;
    }
    if (k == j) { out.push_back(U'&'); ++i; continue; }
    if (k < n && u[k] == U';') ++k;
    std::u32string name = u.substr(j, k - j);
    auto &ents = entities();
    auto it = ents.find(encode(name));
    if (it != ents.end()) {
      out += decode(it->second);
    } else {
      bool done = false;
      for (size_t x = name.size() - 1; x > 1 && !done; --x) {
        auto it2 = ents.find(encode(name.substr(0, x)));
        if (it2 != ents.end()) {
          out += decode(it2->second);
          out += name.substr(x);
          done = true;
        }
      }
      if (!done) {
        out.push_back(U'&');
        out += name;
      }
    }
    i = k;
  }
  return encode(out);
}

// =============================================================================================================
// Text
// =============================================================================================================
std::string clean_text(const std::string &text, size_t limit) {
  // re.sub(r'<[^>]+>', ' ', text)
  std::string t;
  size_t i = 0, n = text.size();
  while (i < n) {
    if (text[i] == '<' && i + 1 < n && text[i + 1] != '>') {
      size_t close = text.find('>', i + 1);
      if (close != std::string::npos) {
        t.push_back(' ');
        i = close + 1;
        continue;
      }
    }
    t.push_back(text[i]);
    ++i;
  }
  std::u32string u = split_join(decode(html_unescape(t)));
  if (limit && u.size() > limit) {
    u = rstrip32(u.substr(0, limit >= 3 ? limit - 3 : 0)) + U"...";
  }
  return encode(u);
}

std::string normalize_title(const std::string &title) {
  std::string t = py_lower(html_unescape(title));
  if (t.find(" - ") != std::string::npos) {
    static Regex pub(R"(\s+-\s+[^-]{2,60}$)");
    t = pub.sub("", t);
  }
  std::u32string u = decode(t), o;
  bool in_run = false;
  for (char32_t c : u) {
    bool keep = (c >= U'a' && c <= U'z') || (c >= U'0' && c <= U'9');
    if (keep) { o.push_back(c); in_run = false; }
    else if (!in_run) { o.push_back(U' '); in_run = true; }
  }
  return encode(split_join(o));
}

std::string item_id(const std::string &title, double ts) {
  std::string key = normalize_title(title) + "|" + et_day(ts);
  unsigned char h[SHA_DIGEST_LENGTH];
  SHA1((const unsigned char *)key.data(), key.size(), h);
  static const char *hx = "0123456789abcdef";
  std::string out;
  for (int i = 0; i < 8; ++i) {
    out.push_back(hx[h[i] >> 4]);
    out.push_back(hx[h[i] & 15]);
  }
  return out;
}

namespace {
struct Compiled {
  std::vector<std::pair<std::string, std::unique_ptr<Regex>>> tags;
  struct R { std::string rating, name; std::unique_ptr<Regex> re; double conf; };
  std::vector<R> rules;
  std::unique_ptr<Regex> good, bad, symbol;
  std::unique_ptr<Regex> timeframe, today, clinical, trial_strong;     // rating.py's rule guards
};
Compiled &compiled() {
  static Compiled c = [] {
    Compiled x;
    for (unsigned i = 0; i < tables::N_TAGS; ++i)
      x.tags.emplace_back(tables::TAGS[i].name, std::make_unique<Regex>(tables::TAGS[i].pattern, true));
    for (unsigned i = 0; i < tables::N_RULES; ++i)
      x.rules.push_back({tables::RULES[i].rating, tables::RULES[i].name,
                         std::make_unique<Regex>(tables::RULES[i].pattern, true), tables::RULES[i].conf});
    x.good = std::make_unique<Regex>(tables::GOOD, true);
    x.bad = std::make_unique<Regex>(tables::BAD, true);
    x.symbol = std::make_unique<Regex>(tables::SYMBOL_RE, false);
    x.timeframe = std::make_unique<Regex>(tables::TIMEFRAME, true);
    x.today = std::make_unique<Regex>(tables::TODAY, true);
    x.clinical = std::make_unique<Regex>(tables::CLINICAL, true);
    x.trial_strong = std::make_unique<Regex>(tables::TRIAL_STRONG, true);
    return x;
  }();
  return c;
}
}  // namespace

std::vector<std::string> tag(const std::string &text) {
  std::vector<std::string> out;
  for (auto &t : compiled().tags)
    if (t.second->search(text)) out.push_back(t.first);
  return out;
}

bool symbol_ok(const std::string &s) {
  if (s.empty()) return false;
  if (!compiled().symbol->match(s)) return false;
  // SYMBOL_RE is ^...$ : Python's $ also matches before a final newline
  return true;
}

std::vector<std::string> clean_symbols(const std::vector<std::string> &symbols) {
  std::vector<std::string> out;
  for (auto &raw : symbols) {
    std::string s = py_upper(py_strip(raw));
    for (auto &c : s)
      if (c == '/') c = '.';
    if (!s.empty() && symbol_ok(s) && std::find(out.begin(), out.end(), s) == out.end()) out.push_back(s);
  }
  return out;
}

// =============================================================================================================
// JSON the way Python's json.dumps writes it
// =============================================================================================================
namespace {

std::string py_float_repr(double v) {
  if (std::isnan(v)) return "NaN";
  if (std::isinf(v)) return v > 0 ? "Infinity" : "-Infinity";
  if (v == 0) return std::signbit(v) ? "-0.0" : "0.0";
  char buf[64];
  auto r = std::to_chars(buf, buf + sizeof buf, v, std::chars_format::scientific);
  std::string sci(buf, r.ptr);
  // d[.ddd]e[+-]XX
  bool neg = sci[0] == '-';
  if (neg) sci = sci.substr(1);
  size_t e = sci.find('e');
  std::string mant = sci.substr(0, e);
  int exp = std::atoi(sci.c_str() + e + 1);
  std::string digits;
  for (char c : mant)
    if (c != '.') digits.push_back(c);
  std::string out = neg ? "-" : "";
  if (exp >= -4 && exp < 16) {
    int point = exp + 1;                 // digits before the point
    if (point <= 0) {
      out += "0.";
      out += std::string(-point, '0');
      out += digits;
    } else if ((size_t)point >= digits.size()) {
      out += digits;
      out += std::string(point - digits.size(), '0');
      out += ".0";
    } else {
      out += digits.substr(0, point);
      out += ".";
      out += digits.substr(point);
    }
  } else {
    out += digits.substr(0, 1);
    if (digits.size() > 1) out += "." + digits.substr(1);
    char eb[16];
    std::snprintf(eb, sizeof eb, "e%c%02d", exp < 0 ? '-' : '+', std::abs(exp));
    out += eb;
  }
  return out;
}

void dump_string(std::string &out, const std::string &s, bool ascii) {
  out.push_back('"');
  static const char *hx = "0123456789abcdef";
  auto u4 = [&](unsigned v) {
    out += "\\u";
    out.push_back(hx[(v >> 12) & 15]);
    out.push_back(hx[(v >> 8) & 15]);
    out.push_back(hx[(v >> 4) & 15]);
    out.push_back(hx[v & 15]);
  };
  if (!ascii) {
    for (unsigned char c : s) {
      switch (c) {
        case '"': out += "\\\""; break;
        case '\\': out += "\\\\"; break;
        case '\n': out += "\\n"; break;
        case '\r': out += "\\r"; break;
        case '\t': out += "\\t"; break;
        case '\b': out += "\\b"; break;
        case '\f': out += "\\f"; break;
        default:
          if (c < 0x20) u4(c);
          else out.push_back((char)c);
      }
    }
  } else {
    for (char32_t c : decode(s)) {
      switch (c) {
        case U'"': out += "\\\""; break;
        case U'\\': out += "\\\\"; break;
        case U'\n': out += "\\n"; break;
        case U'\r': out += "\\r"; break;
        case U'\t': out += "\\t"; break;
        case U'\b': out += "\\b"; break;
        case U'\f': out += "\\f"; break;
        default:
          if (c >= 0x20 && c < 0x7F) out.push_back((char)c);
          else if (c < 0x10000) u4(c);
          else {
            unsigned v = c - 0x10000;
            u4(0xD800 | (v >> 10));
            u4(0xDC00 | (v & 0x3FF));
          }
      }
    }
  }
  out.push_back('"');
}

void dump(std::string &out, const ojson &j, bool ascii) {
  switch (j.type()) {
    case ojson::value_t::null: out += "null"; break;
    case ojson::value_t::boolean: out += j.get<bool>() ? "true" : "false"; break;
    case ojson::value_t::number_integer: out += std::to_string(j.get<long long>()); break;
    case ojson::value_t::number_unsigned: out += std::to_string(j.get<unsigned long long>()); break;
    case ojson::value_t::number_float: out += py_float_repr(j.get<double>()); break;
    case ojson::value_t::string: dump_string(out, j.get_ref<const std::string &>(), ascii); break;
    case ojson::value_t::array: {
      out.push_back('[');
      bool first = true;
      for (auto &v : j) {
        if (!first) out.push_back(',');
        first = false;
        dump(out, v, ascii);
      }
      out.push_back(']');
      break;
    }
    case ojson::value_t::object: {
      out.push_back('{');
      bool first = true;
      for (auto it = j.begin(); it != j.end(); ++it) {
        if (!first) out.push_back(',');
        first = false;
        dump_string(out, it.key(), ascii);
        out.push_back(':');
        dump(out, it.value(), ascii);
      }
      out.push_back('}');
      break;
    }
    default: out += "null";
  }
}

}  // namespace

std::string dumps_item(const ojson &item) {
  std::string out;
  dump(out, item, false);
  return out;
}
std::string dumps_compact(const ojson &doc) {
  std::string out;
  dump(out, doc, true);
  return out;
}

// =============================================================================================================
// Rating and items
// =============================================================================================================
namespace {
// Python truthiness of a JSON value (missing = null)
bool truthy(const ojson &v) {
  switch (v.type()) {
    case ojson::value_t::null: return false;
    case ojson::value_t::boolean: return v.get<bool>();
    case ojson::value_t::number_integer: return v.get<long long>() != 0;
    case ojson::value_t::number_unsigned: return v.get<unsigned long long>() != 0;
    case ojson::value_t::number_float: return v.get<double>() != 0;
    case ojson::value_t::string: return !v.get_ref<const std::string &>().empty();
    case ojson::value_t::array: return !v.empty();
    case ojson::value_t::object: return !v.empty();
    default: return false;
  }
}
const ojson &get(const ojson &o, const char *k) {
  static const ojson nul;
  if (!o.is_object()) return nul;
  auto it = o.find(k);
  return it == o.end() ? nul : *it;
}
// f"{x}" of a JSON value the way Python would print the loaded value (strings as they are)
std::string pystr(const ojson &v) {
  if (v.is_string()) return v.get<std::string>();
  if (v.is_null()) return "None";
  if (v.is_boolean()) return v.get<bool>() ? "True" : "False";
  if (v.is_number_float()) return py_float_repr(v.get<double>());
  return v.dump();
}
}  // namespace

// rating.sentences: text cut after every . ! ? or ; followed by ASCII white space (the white space dropped). The
// cut characters are ASCII, so scanning the UTF-8 bytes cuts where Python's character scan does.
std::vector<std::string> rating_sentences(const std::string &text) {
  static const std::string space = " \t\n\r\f\v", ends = ".!?;";
  std::vector<std::string> out;
  size_t start = 0, i = 0, n = text.size();
  while (i < n) {
    if (ends.find(text[i]) != std::string::npos && i + 1 < n && space.find(text[i + 1]) != std::string::npos) {
      out.push_back(text.substr(start, i + 1 - start));
      size_t j = i + 1;
      while (j < n && space.find(text[j]) != std::string::npos) ++j;
      start = i = j;
      continue;
    }
    ++i;
  }
  out.push_back(text.substr(start));
  return out;
}

namespace {
bool is_move_rule(const std::string &name) {
  for (unsigned i = 0; i < tables::N_MOVE_RULES; ++i)
    if (name == tables::MOVE_RULES[i]) return true;
  return false;
}

// rating._guard_ok: whether a rule that matched the text really applies (a move rule: also no time frame in the
// head, rating.head_of)
// rating._move_here: the move rule's move in this sentence counts (long: rating.long_head)
bool move_here(const Regex &re, const std::string &sentence, bool long_head) {
  if (!re.search(sentence) || compiled().timeframe->search(sentence)) return false;
  return !long_head || compiled().today->search(sentence);
}

bool rule_guard_ok(const std::string &name, const Regex &re, const std::string &text, bool long_head) {
  if (is_move_rule(name)) {
    for (const auto &s : rating_sentences(text))
      if (move_here(re, s, long_head)) return true;
    return false;
  }
  if (name == "trial failure") return compiled().trial_strong->search(text) || compiled().clinical->search(text);
  return true;
}
}  // namespace

// rating.head_of: the title and the first sentence of the summary
std::string rating_head(const ojson &item) {
  const ojson &t = get(item, "title"), &s = get(item, "summary");
  std::string title = item.contains("title") ? pystr(t) : std::string();
  std::string summary = truthy(s) ? pystr(s) : std::string();
  return title + " . " + rating_sentences(summary)[0];
}

// rating.long_head: the head gives a longer time frame and the title does not say today
bool rating_long_head(const ojson &item) {
  const ojson &t = get(item, "title");
  std::string title = truthy(t) ? pystr(t) : std::string();
  return compiled().timeframe->search(rating_head(item)) && !compiled().today->search(title);
}

void rate_apply(ojson &item) {
  std::string rating, rule;
  double conf = 0;
  if (get(item, "kind") == ojson("halt")) {
    const ojson &extra = get(item, "extra");
    std::string code;
    const ojson &reason = get(extra, "reason");
    if (truthy(reason)) code = py_upper(pystr(reason));
    bool found = false;
    for (unsigned i = 0; i < tables::N_HALT_RULES; ++i)
      if (code == tables::HALT_RULES[i].code) {
        rating = tables::HALT_RULES[i].rating;
        rule = tables::HALT_RULES[i].name;
        conf = tables::HALT_RULES[i].conf;
        found = true;
      }
    if (!found) {
      rating = "up_little";
      rule = "halt " + (code.empty() ? std::string("?") : code) + ": direction unknown";
      conf = 0.2;
    }
  } else {
    const ojson &t = get(item, "title"), &s = get(item, "summary");
    std::string text = (item.contains("title") ? pystr(t) : std::string()) + " . " +
                       (item.contains("summary") ? pystr(s) : std::string());
    bool found = false;
    for (auto &r : compiled().rules)
      if (r.re->search(text) && rule_guard_ok(r.name, *r.re, text, rating_long_head(item))) {
        rating = r.rating;
        rule = r.name;
        conf = r.conf;
        found = true;
        break;
      }
    if (!found) {
      size_t good = compiled().good->count(text), bad = compiled().bad->count(text);
      if (bad > good) {
        rating = "down_little";
        rule = "bad words";
        conf = 0.3;
      } else {
        rating = "up_little";
        rule = good ? "good words" : "no rule (neutral)";
        conf = good ? 0.2 : 0.1;
      }
    }
  }
  item["rating"] = rating;
  item["rating_rule"] = rule;
  item["rating_conf"] = conf;
}

std::optional<ojson> make_item(const std::string &api, const std::string &title_in, const When &when,
                               const std::vector<std::string> &symbols_in, const std::string &url,
                               const std::string &summary_in, const std::string &publisher, const std::string &kind_in,
                               const std::vector<std::string> *tags, double fetched, const ojson *extra) {
  std::string title = clean_text(title_in, 400);
  std::optional<double> ts = parse_time(when);
  std::vector<std::string> symbols = clean_symbols(symbols_in);
  if (title.empty() || !ts || symbols.empty()) return std::nullopt;
  std::string kind = kind_in;
  bool known = false;
  for (unsigned i = 0; i < tables::N_KINDS; ++i)
    if (kind == tables::KINDS[i]) known = true;
  if (!known) kind = "news";
  std::string summary = clean_text(summary_in, 600);
  std::vector<std::string> found = tags ? *tags : tag(title + " " + summary);
  if (kind == "halt" && std::find(found.begin(), found.end(), "Halt") == found.end()) found.push_back("Halt");
  ojson item = ojson::object();
  item["id"] = item_id(title, *ts);
  item["symbols"] = symbols;
  item["time"] = iso(*ts);
  item["title"] = title;
  item["summary"] = summary;
  item["url"] = url;
  item["publisher"] = publisher;
  item["publishers"] = publisher.empty() ? ojson::array() : ojson::array({publisher});
  item["api"] = api;
  item["apis"] = ojson::array({api});
  item["kind"] = kind;
  item["tags"] = found;
  item["fetched"] = iso(fetched ? fetched : utc_now());
  if (extra && truthy(*extra)) item["extra"] = *extra;
  rate_apply(item);
  return item;
}

std::pair<ojson, bool> merge(const ojson &old, const ojson &nw) {
  ojson out = old;
  bool changed = false;
  for (const char *key : {"symbols", "publishers", "apis", "tags"}) {
    const ojson &ov = get(old, key);
    ojson base = truthy(ov) && ov.is_array() ? ov : ojson::array();
    ojson joined = base;
    const ojson &nv = get(nw, key);
    if (truthy(nv) && nv.is_array())
      for (auto &v : nv)
        if (std::find(joined.begin(), joined.end(), v) == joined.end()) joined.push_back(v);
    if (joined != base) {
      out[key] = joined;
      changed = true;
    }
  }
  const ojson &nt = get(nw, "time");
  if (truthy(nt)) {
    const ojson &ot = get(old, "time");
    std::string otime = truthy(ot) ? pystr(ot) : std::string("9");
    if (nt.is_string() && nt.get<std::string>() < otime) {
      out["time"] = nt;
      changed = true;
    }
  }
  for (const char *key : {"summary", "url", "publisher"}) {
    if (!truthy(get(old, key)) && truthy(get(nw, key))) {
      out[key] = get(nw, key);
      changed = true;
    }
  }
  auto rank = [](const ojson &k) {
    if (k.is_string())
      for (unsigned i = 0; i < tables::N_KIND_RANK; ++i)
        if (k.get<std::string>() == tables::KIND_RANK[i].name) return std::atoi(tables::KIND_RANK[i].pattern);
    return 9;
  };
  if (rank(get(nw, "kind")) < rank(get(old, "kind"))) {
    out["kind"] = get(nw, "kind");
    changed = true;
  }
  return {out, changed};
}

// =============================================================================================================
// Company names (facts.py Facts.company) and subjects (subject.py)
// =============================================================================================================
namespace {

bool path_exists(const std::string &p) {
  struct stat st;
  return stat(p.c_str(), &st) == 0;
}
double file_mtime(const std::string &p) {
  struct stat st;
  if (stat(p.c_str(), &st) != 0) return 0;
  return st.st_mtim.tv_sec + st.st_mtim.tv_nsec * 1e-9;
}
std::string pick(const std::string &fresh, const std::string &old) {
  if (path_exists(fresh)) return fresh;
  if (path_exists(old)) return old;
  return fresh;
}
std::string newest(const std::string &pattern) {
  glob_t g;
  std::string best;
  double bt = 0;
  if (glob(pattern.c_str(), 0, nullptr, &g) == 0) {
    for (size_t i = 0; i < g.gl_pathc; ++i) {
      double t = file_mtime(g.gl_pathv[i]);
      // max(files, key=getmtime): the first of equal mtimes in glob's order (Python's glob is unsorted
      // os.scandir order; ties between table downloads do not happen in practice)
      if (best.empty() || t > bt) { best = g.gl_pathv[i]; bt = t; }
    }
  }
  globfree(&g);
  return best;
}
bool read_file(const std::string &path, std::string &out) {
  std::ifstream in(path, std::ios::binary);
  if (!in) return false;
  std::ostringstream ss;
  ss << in.rdbuf();
  out = ss.str();
  return true;
}

// csv.reader (the excel dialect, strict off) over the whole text
std::vector<std::vector<std::string>> csv_rows(const std::string &text) {
  std::vector<std::vector<std::string>> rows;
  std::vector<std::string> row;
  std::string field;
  size_t i = 0, n = text.size();
  enum { START_RECORD, START_FIELD, IN_FIELD, IN_QUOTED, QUOTE_IN_QUOTED } st = START_RECORD;
  auto end_field = [&] { row.push_back(field); field.clear(); };
  auto end_row = [&] { rows.push_back(row); row.clear(); };
  while (i <= n) {
    char c = i < n ? text[i] : '\0';
    bool eol = i == n || c == '\n' || c == '\r';
    switch (st) {
      case START_RECORD:
        if (i == n) { i++; continue; }
        if (eol) {                         // an empty line: an empty row
          end_row();
          if (c == '\r' && i + 1 < n && text[i + 1] == '\n') ++i;
          ++i;
          continue;
        }
        st = START_FIELD;
        continue;
      case START_FIELD:
        if (eol) {
          end_field();
          end_row();
          st = START_RECORD;
          if (c == '\r' && i + 1 < n && text[i + 1] == '\n') ++i;
          ++i;
          continue;
        }
        if (c == '"') { st = IN_QUOTED; ++i; continue; }
        if (c == ',') { end_field(); ++i; continue; }
        field.push_back(c);
        st = IN_FIELD;
        ++i;
        continue;
      case IN_FIELD:
        if (eol) {
          end_field();
          end_row();
          st = START_RECORD;
          if (c == '\r' && i + 1 < n && text[i + 1] == '\n') ++i;
          ++i;
          continue;
        }
        if (c == ',') { end_field(); st = START_FIELD; ++i; continue; }
        field.push_back(c);
        ++i;
        continue;
      case IN_QUOTED:
        if (i == n) {                      // EOF inside quotes: the field ends (strict off)
          end_field();
          end_row();
          ++i;
          continue;
        }
        if (c == '"') { st = QUOTE_IN_QUOTED; ++i; continue; }
        field.push_back(c);
        ++i;
        continue;
      case QUOTE_IN_QUOTED:
        if (c == '"' && i < n) { field.push_back('"'); st = IN_QUOTED; ++i; continue; }
        if (c == ',' && i < n) { end_field(); st = START_FIELD; ++i; continue; }
        if (eol) {
          end_field();
          end_row();
          st = START_RECORD;
          if (c == '\r' && i + 1 < n && text[i + 1] == '\n') ++i;
          ++i;
          continue;
        }
        field.push_back(c);
        st = IN_FIELD;
        ++i;
        continue;
    }
  }
  return rows;
}

}  // namespace

Companies::Companies(const std::string &data_dir) : data_(data_dir) {}

void Companies::load() {
  // facts.py Facts.files(): the cache, the last SIP run, then the newest screener tables (later files win)
  std::vector<std::string> files;
  files.push_back(data_ + "/news/facts/facts.json");
  files.push_back(data_ + "/screeners/sip/reports/sip_candidates.csv");
  std::string md = pick(data_ + "/var/stock_market_data", data_ + "/proc/stock_market_data");
  for (const char *name : {"overview", "technical", "ownership"})
    files.push_back(newest(md + "/finvizelite_" + name + "_stock_table_*.csv"));
  std::string sig;
  std::vector<std::string> present;
  for (auto &f : files)
    if (!f.empty() && path_exists(f)) {
      present.push_back(f);
      char b[64];
      std::snprintf(b, sizeof b, "%.9f", file_mtime(f));
      sig += f + "|" + b + ";";
    }
  if (sig == sig_ && loaded_ > -1e17) return;
  std::map<std::string, std::string> names;
  for (auto &f : present) {
    std::string text;
    if (!read_file(f, text)) continue;
    if (f.size() > 5 && f.compare(f.size() - 5, 5, ".json") == 0) {
      ojson doc;
      try {
        doc = ojson::parse(text);
      } catch (...) {
        continue;
      }
      const ojson &syms = get(doc, "symbols");
      if (!syms.is_object()) continue;
      for (auto it = syms.begin(); it != syms.end(); ++it) {
        if (!it.value().is_object()) continue;
        std::string sym = py_upper(it.key());
        auto c = it.value().find("company");
        if (c != it.value().end()) names[sym] = c->is_string() ? c->get<std::string>() : std::string();
      }
      continue;
    }
    auto rows = csv_rows(text);
    if (rows.empty()) continue;
    size_t first = 0;
    while (first < rows.size() && rows[first].empty()) ++first;
    if (first >= rows.size()) continue;
    const auto &head = rows[first];
    int ti = -1, ci = -1;
    for (size_t k = 0; k < head.size(); ++k) {
      if (head[k] == "Ticker") ti = (int)k;
      if (head[k] == "Company") ci = (int)k;      // the last 'Company' column wins (DictReader keeps the last)
    }
    for (size_t r = first + 1; r < rows.size(); ++r) {
      const auto &row = rows[r];
      if (row.empty()) continue;
      std::string sym = ti >= 0 && ti < (int)row.size() ? py_upper(py_strip(row[ti])) : std::string();
      if (sym.empty()) continue;
      if (ci >= 0 && ci < (int)row.size() && !row[ci].empty()) {
        std::string v = py_strip(row[ci]);
        if (!v.empty()) names[sym] = v;
      }
    }
  }
  names_.swap(names);
  sig_ = sig;
}

std::string Companies::company(const std::string &symbol) {
  double now = utc_now();
  if (loaded_ < -1e17 || now - loaded_ > 300) {
    load();
    loaded_ = now;
  }
  std::string sym = py_upper(symbol);
  auto it = names_.find(sym);
  if (it != names_.end() && !it->second.empty()) return it->second;
  if (!sec_loaded_) {
    sec_loaded_ = true;
    std::string path = pick(data_ + "/db/news/sec", data_ + "/news/sec") + "/company_tickers.json";
    std::string text;
    if (read_file(path, text)) {
      try {
        ojson doc = ojson::parse(text);
        auto take = [&](const ojson &r) {
          if (!r.is_object()) return;
          std::string t = r.contains("ticker") ? py_upper(pystr(r["ticker"])) : std::string();
          sec_[t] = r.contains("title") && r["title"].is_string() ? r["title"].get<std::string>() : std::string();
        };
        if (doc.is_object())
          for (auto &r : doc) take(r);
        else if (doc.is_array())
          for (auto &r : doc) take(r);
      } catch (...) {
      }
    }
  }
  auto s = sec_.find(sym);
  return s == sec_.end() ? std::string() : s->second;
}

namespace {
std::string name_words(const std::string &company) {
  std::string low = py_lower(company);
  std::vector<std::string> words;
  std::string cur;
  for (char c : low) {
    bool keep = (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '&';
    if (keep) cur.push_back(c);
    else if (!cur.empty()) { words.push_back(cur); cur.clear(); }
  }
  if (!cur.empty()) words.push_back(cur);
  std::vector<std::string> sig;
  for (auto &w : words) {
    bool suffix = false;
    for (unsigned i = 0; i < tables::N_SUFFIXES; ++i)
      if (w == tables::SUFFIXES[i]) suffix = true;
    if (!suffix) sig.push_back(w);
  }
  if (sig.empty()) return "";
  std::string phrase = (sig.size() >= 2 && sig[0].size() < 4) ? sig[0] + " " + sig[1] : sig[0];
  return phrase.size() >= 3 ? phrase : "";
}

bool ticker_in(const std::string &symbol, const std::string &title) {
  static std::map<std::string, std::unique_ptr<Regex>> cache;
  static std::mutex mu;
  std::lock_guard<std::mutex> g(mu);
  auto &re = cache[symbol];
  if (!re) {
    std::string s = re_escape(py_upper(symbol));
    std::string pat = py_len(symbol) == 1 ? "\\(" + s + "\\)|\\b" + s + " stock\\b|\\b" + s + " shares\\b|:\\s*" + s + "\\)"
                                          : "(?<![A-Za-z0-9])" + s + "(?![A-Za-z0-9])";
    re = std::make_unique<Regex>(pat, false);
  }
  return re->search(title);
}

bool name_in(const std::string &company, const std::string &title) {
  std::string phrase = name_words(company);
  if (phrase.empty()) return false;
  Regex re("(?<![a-z0-9])" + re_escape(phrase) + "(?![a-z0-9])", false);
  return re.search(py_lower(title));
}
}  // namespace

ojson subjects(const ojson &item, Companies &companies) {
  const ojson &sv = get(item, "symbols");
  ojson symbols = truthy(sv) && sv.is_array() ? sv : ojson::array();
  const ojson &tv = get(item, "title");
  std::string title = truthy(tv) ? pystr(tv) : std::string();
  const ojson &kind = get(item, "kind");
  if (kind == ojson("filing") || kind == ojson("halt")) return symbols;
  bool tagging = false;
  const ojson &apis = get(item, "apis");
  if (truthy(apis) && apis.is_array())
    for (auto &a : apis)
      for (unsigned i = 0; i < tables::N_TAGGING; ++i)
        if (a.is_string() && a.get<std::string>() == tables::TAGGING[i]) tagging = true;
  bool tagged = tagging && symbols.size() <= 2;
  ojson out = ojson::array();
  for (auto &s : symbols) {
    std::string sym = pystr(s);
    if (tagged || ticker_in(sym, title) || name_in(companies.company(sym), title)) out.push_back(s);
  }
  return out;
}

namespace {
bool is_hot(const std::string &r) { return r == "explode" || r == "up_lot" || r == "down_lot" || r == "dumped"; }
}  // namespace

// rating.rate_for: (rating, rule, confidence) of the item for one of its symbols (a roundup's strong rating that its
// matched sentence gives another company is up_little / down_little for this one, at confidence 0.3 at most)
RateFor rate_for(const ojson &item, const std::string &symbol, const std::string &company) {
  RateFor out;
  const ojson &rv = get(item, "rating");
  if (rv.is_null()) {
    ojson copy = item;
    rate_apply(copy);
    out.rating = copy["rating"].get<std::string>();
    out.rule = copy["rating_rule"].get<std::string>();
    out.conf = copy["rating_conf"];
  } else {
    out.rating = pystr(rv);
    const ojson &ru = get(item, "rating_rule");
    out.rule = item.contains("rating_rule") ? pystr(ru) : std::string();
    out.conf = get(item, "rating_conf");
  }
  const std::string &r = out.rating;
  const ojson &sv = get(item, "symbols");
  size_t nsym = truthy(sv) && sv.is_array() ? sv.size() : 0;
  const ojson &kind = get(item, "kind");
  if (!is_hot(r) || kind == ojson("filing") || kind == ojson("halt") || nsym <= 1) return out;
  const Regex *pattern = nullptr;
  for (auto &x : compiled().rules)
    if (x.name == out.rule) { pattern = x.re.get(); break; }
  if (!pattern) return out;
  bool move = is_move_rule(out.rule);
  bool long_head = rating_long_head(item);
  const ojson &t = get(item, "title"), &s = get(item, "summary");
  std::string text = (item.contains("title") ? pystr(t) : std::string()) + " . " +
                     (item.contains("summary") ? pystr(s) : std::string());
  for (const auto &sentence : rating_sentences(text))
    if (move ? move_here(*pattern, sentence, long_head) : pattern->search(sentence))
      if (ticker_in(symbol, sentence) || (!company.empty() && name_in(company, sentence))) return out;
  double c = 0.0;
  if (truthy(out.conf)) c = out.conf.is_number() ? out.conf.get<double>() : std::stod(pystr(out.conf));
  out.rating = (r == "explode" || r == "up_lot") ? "up_little" : "down_little";
  out.rule = out.rule + " (about another company)";
  out.conf = 0.3 < c ? 0.3 : c;
  return out;
}

// rating.rate_for (the rating only): the item's rating for one of its symbols
std::string rate_for_rating(const ojson &item, const std::string &symbol, const std::string &company) {
  return rate_for(item, symbol, company).rating;
}

// rating.set_symbol_ratings: item["symbol_ratings"] = {symbol: rate_for rating} where it differs from the item's
void set_symbol_ratings(ojson &item, Companies &companies) {
  ojson m = ojson::object();
  const ojson &rv = get(item, "rating");
  std::string r = rv.is_null() ? std::string() : pystr(rv);
  const ojson &sv = get(item, "symbols");
  size_t nsym = truthy(sv) && sv.is_array() ? sv.size() : 0;
  const ojson &kind = get(item, "kind");
  if (is_hot(r) && kind != ojson("filing") && kind != ojson("halt") && nsym > 1)
    for (auto &x : sv) {
      std::string sym = pystr(x);
      std::string mine = rate_for_rating(item, sym, companies.company(sym));
      if (mine != r) m[sym] = mine;
    }
  if (!m.empty()) item["symbol_ratings"] = m;
  else if (item.contains("symbol_ratings")) item.erase("symbol_ratings");
}

// 11/19/2026 (the news learning in C++, cpp/osa_news_learn): every rating rule whose pattern matches the text
// (phrases.rule_hits: not only the first), in rule order; and subject.name_words for the phrase database
std::vector<std::string> rating_rule_hits(const std::string &text) {
  std::vector<std::string> out;
  for (auto &r : compiled().rules)
    if (r.re->search(text)) out.push_back(r.name);
  return out;
}
std::string company_name_words(const std::string &company) { return name_words(company); }

}  // namespace osan
