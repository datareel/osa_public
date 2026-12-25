// SPDX-License-Identifier: GPL-3.0-or-later
#include "news_item.h"

#include <algorithm>
#include <cctype>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>

#include "calendar.h"
#include "news_rating.h"

namespace osa::news {

// ---------------------------------------------------------------------------------------------------------------
// UTF-8
// ---------------------------------------------------------------------------------------------------------------
static std::u32string decode(const std::string &s) {
  std::u32string out;
  size_t i = 0, n = s.size();
  while(i < n) {
    unsigned char c = static_cast<unsigned char>(s[i]);
    int len = c < 0x80 ? 1 : (c >> 5) == 6 ? 2 : (c >> 4) == 14 ? 3 : (c >> 3) == 30 ? 4 : 0;
    if(len == 0 || i + len > n) {
      out.push_back(0xFFFD);
      i++;
      continue;
    }
    char32_t cp = len == 1 ? c : len == 2 ? (c & 0x1F) : len == 3 ? (c & 0x0F) : (c & 0x07);
    bool ok = true;
    for(int k = 1; k < len; k++) {
      unsigned char d = static_cast<unsigned char>(s[i + k]);
      if((d >> 6) != 2) ok = false;
      cp = (cp << 6) | (d & 0x3F);
    }
    if(!ok) {
      out.push_back(0xFFFD);
      i++;
      continue;
    }
    out.push_back(cp);
    i += len;
  }
  return out;
}

static void put_utf8(std::string &o, char32_t c) {
  if(c < 0x80) o.push_back(static_cast<char>(c));
  else if(c < 0x800) {
    o.push_back(static_cast<char>(0xC0 | (c >> 6)));
    o.push_back(static_cast<char>(0x80 | (c & 0x3F)));
  } else if(c < 0x10000) {
    o.push_back(static_cast<char>(0xE0 | (c >> 12)));
    o.push_back(static_cast<char>(0x80 | ((c >> 6) & 0x3F)));
    o.push_back(static_cast<char>(0x80 | (c & 0x3F)));
  } else {
    o.push_back(static_cast<char>(0xF0 | (c >> 18)));
    o.push_back(static_cast<char>(0x80 | ((c >> 12) & 0x3F)));
    o.push_back(static_cast<char>(0x80 | ((c >> 6) & 0x3F)));
    o.push_back(static_cast<char>(0x80 | (c & 0x3F)));
  }
}

static std::string encode(const std::u32string &u) {
  std::string o;
  for(char32_t c : u) put_utf8(o, c);
  return o;
}

// Python's str.isspace() (what str.split() splits on)
static bool py_space(char32_t c) {
  return (c >= 9 && c <= 13) || (c >= 0x1C && c <= 0x20) || c == 0x85 || c == 0xA0 || c == 0x1680 ||
         (c >= 0x2000 && c <= 0x200A) || c == 0x2028 || c == 0x2029 || c == 0x202F || c == 0x205F || c == 0x3000;
}

// " ".join(s.split())
static std::u32string split_join(const std::u32string &u) {
  std::u32string o;
  bool gap = false;
  for(char32_t c : u) {
    if(py_space(c)) {
      gap = !o.empty();
      continue;
    }
    if(gap) o.push_back(U' ');
    gap = false;
    o.push_back(c);
  }
  return o;
}

std::string upper(std::string s) {
  for(auto &c : s)
    if(c >= 'a' && c <= 'z') c = static_cast<char>(c - 32);
  return s;
}
std::string lower(std::string s) {
  for(auto &c : s)
    if(c >= 'A' && c <= 'Z') c = static_cast<char>(c + 32);
  return s;
}
std::string strip(const std::string &s) {
  std::u32string u = decode(s);
  size_t a = 0, b = u.size();
  while(a < b && py_space(u[a])) a++;
  while(b > a && py_space(u[b - 1])) b--;
  return encode(u.substr(a, b - a));
}

// ---------------------------------------------------------------------------------------------------------------
// html.unescape (numeric references and the named entities news text uses; an unknown name is left as it is)
// ---------------------------------------------------------------------------------------------------------------
static const std::map<std::string, char32_t> &entities() {
  static const std::map<std::string, char32_t> m = {
      {"amp", '&'},       {"lt", '<'},        {"gt", '>'},        {"quot", '"'},      {"apos", '\''},
      {"nbsp", 0xA0},     {"copy", 0xA9},     {"reg", 0xAE},      {"trade", 0x2122},  {"hellip", 0x2026},
      {"mdash", 0x2014},  {"ndash", 0x2013},  {"lsquo", 0x2018},  {"rsquo", 0x2019},  {"sbquo", 0x201A},
      {"ldquo", 0x201C},  {"rdquo", 0x201D},  {"bdquo", 0x201E},  {"laquo", 0xAB},    {"raquo", 0xBB},
      {"bull", 0x2022},   {"middot", 0xB7},   {"deg", 0xB0},      {"euro", 0x20AC},   {"pound", 0xA3},
      {"yen", 0xA5},      {"cent", 0xA2},     {"sect", 0xA7},     {"para", 0xB6},     {"times", 0xD7},
      {"divide", 0xF7},   {"plusmn", 0xB1},   {"frac12", 0xBD},   {"frac14", 0xBC},   {"frac34", 0xBE},
      {"eacute", 0xE9},   {"Eacute", 0xC9},   {"egrave", 0xE8},   {"aacute", 0xE1},   {"agrave", 0xE0},
      {"acirc", 0xE2},    {"auml", 0xE4},     {"ouml", 0xF6},     {"uuml", 0xFC},     {"Auml", 0xC4},
      {"Ouml", 0xD6},     {"Uuml", 0xDC},     {"szlig", 0xDF},    {"ccedil", 0xE7},   {"ntilde", 0xF1},
      {"oacute", 0xF3},   {"iacute", 0xED},   {"uacute", 0xFA},   {"ocirc", 0xF4},    {"ecirc", 0xEA},
      {"thinsp", 0x2009}, {"ensp", 0x2002},   {"emsp", 0x2003},   {"zwnj", 0x200C},   {"zwj", 0x200D},
      {"shy", 0xAD},      {"iexcl", 0xA1},    {"iquest", 0xBF},   {"dagger", 0x2020}, {"permil", 0x2030},
      {"prime", 0x2032},  {"larr", 0x2190},   {"rarr", 0x2192},   {"uarr", 0x2191},   {"darr", 0x2193}};
  return m;
}

std::string html_unescape(const std::string &s) {
  if(s.find('&') == std::string::npos) return s;
  std::u32string u = decode(s), o;
  size_t i = 0, n = u.size();
  while(i < n) {
    if(u[i] != U'&') {
      o.push_back(u[i++]);
      continue;
    }
    size_t j = i + 1;
    if(j < n && u[j] == U'#') {
      size_t k = j + 1;
      bool hex = k < n && (u[k] == U'x' || u[k] == U'X');
      if(hex) k++;
      size_t d0 = k;
      unsigned long v = 0;
      while(k < n && k - d0 < 8 &&
            ((u[k] >= U'0' && u[k] <= U'9') || (hex && ((u[k] >= U'a' && u[k] <= U'f') || (u[k] >= U'A' && u[k] <= U'F'))))) {
        char32_t c = u[k];
        v = v * (hex ? 16 : 10) + (c <= U'9' ? c - U'0' : (c | 0x20) - U'a' + 10);
        k++;
      }
      if(k == d0) {
        o.push_back(u[i++]);
        continue;
      }
      if(k < n && u[k] == U';') k++;
      if(v == 0 || v > 0x10FFFF || (v >= 0xD800 && v <= 0xDFFF)) v = 0xFFFD;
      o.push_back(static_cast<char32_t>(v));
      i = k;
      continue;
    }
    size_t k = j;
    while(k < n && k - j < 32 && ((u[k] >= U'a' && u[k] <= U'z') || (u[k] >= U'A' && u[k] <= U'Z') || (u[k] >= U'0' && u[k] <= U'9'))) k++;
    std::string name = encode(u.substr(j, k - j));
    auto it = entities().find(name);
    bool semi = k < n && u[k] == U';';
    static const std::vector<std::string> bare = {"amp", "lt", "gt", "quot", "nbsp", "copy", "reg"};
    if(it != entities().end() && (semi || std::find(bare.begin(), bare.end(), name) != bare.end())) {
      o.push_back(it->second);
      i = semi ? k + 1 : k;
      continue;
    }
    o.push_back(u[i++]);
  }
  return encode(o);
}

std::string clean_text(const std::string &text, size_t limit) {
  std::string t;
  size_t i = 0, n = text.size();
  while(i < n) {   // re.sub(r'<[^>]+>', ' ', text)
    if(text[i] == '<' && i + 1 < n && text[i + 1] != '>') {
      size_t close = text.find('>', i + 1);
      if(close != std::string::npos) {
        t.push_back(' ');
        i = close + 1;
        continue;
      }
    }
    t.push_back(text[i++]);
  }
  std::u32string u = split_join(decode(html_unescape(t)));
  if(limit && u.size() > limit) {
    u = u.substr(0, limit >= 3 ? limit - 3 : 0);
    while(!u.empty() && py_space(u.back())) u.pop_back();
    u += U"...";
  }
  return encode(u);
}

std::string normalize_title(const std::string &title) {
  std::u32string u = decode(html_unescape(title)), l;
  for(char32_t c : u) {   // str.lower() for what can end up a-z0-9
    if(c >= U'A' && c <= U'Z') l.push_back(c + 32);
    else if(c == 0x130) { l.push_back(U'i'); l.push_back(0x307); }
    else if(c == 0x212A) l.push_back(U'k');
    else l.push_back(c);
  }
  // re.sub(r'\s+-\s+[^-]{2,60}$', '', t): the last '-' with white space on both sides and 2-60 more characters
  size_t dash = l.rfind(U'-');
  if(dash != std::u32string::npos && dash > 0 && py_space(l[dash - 1]) && dash + 1 < l.size() && py_space(l[dash + 1])) {
    size_t ws = 0;
    while(dash + 1 + ws < l.size() && py_space(l[dash + 1 + ws])) ws++;
    size_t rest = l.size() - (dash + 1);
    bool ok = false;
    for(size_t k = 1; k <= ws && !ok; k++) ok = rest - k >= 2 && rest - k <= 60;
    if(ok) {
      size_t start = dash;
      while(start > 0 && py_space(l[start - 1])) start--;
      l = l.substr(0, start);
    }
  }
  std::u32string o;
  bool run = false;
  for(char32_t c : l) {
    bool keep = (c >= U'a' && c <= U'z') || (c >= U'0' && c <= U'9');
    if(keep) {
      o.push_back(c);
      run = false;
    } else if(!run) {
      o.push_back(U' ');
      run = true;
    }
  }
  return encode(split_join(o));
}

// ---------------------------------------------------------------------------------------------------------------
// SHA-1 (FIPS 180-1), for the item id
// ---------------------------------------------------------------------------------------------------------------
std::string sha1_hex(const std::string &data) {
  uint32_t h[5] = {0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0};
  std::string m = data;
  uint64_t bits = static_cast<uint64_t>(data.size()) * 8;
  m.push_back(static_cast<char>(0x80));
  while(m.size() % 64 != 56) m.push_back(0);
  for(int i = 7; i >= 0; i--) m.push_back(static_cast<char>((bits >> (i * 8)) & 0xFF));
  auto rol = [](uint32_t x, int k) { return (x << k) | (x >> (32 - k)); };
  for(size_t off = 0; off < m.size(); off += 64) {
    uint32_t w[80];
    for(int i = 0; i < 16; i++)
      w[i] = (static_cast<uint32_t>(static_cast<unsigned char>(m[off + 4 * i])) << 24) |
             (static_cast<uint32_t>(static_cast<unsigned char>(m[off + 4 * i + 1])) << 16) |
             (static_cast<uint32_t>(static_cast<unsigned char>(m[off + 4 * i + 2])) << 8) |
             static_cast<uint32_t>(static_cast<unsigned char>(m[off + 4 * i + 3]));
    for(int i = 16; i < 80; i++) w[i] = rol(w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16], 1);
    uint32_t a = h[0], b = h[1], c = h[2], d = h[3], e = h[4];
    for(int i = 0; i < 80; i++) {
      uint32_t f, k;
      if(i < 20) f = (b & c) | (~b & d), k = 0x5A827999;
      else if(i < 40) f = b ^ c ^ d, k = 0x6ED9EBA1;
      else if(i < 60) f = (b & c) | (b & d) | (c & d), k = 0x8F1BBCDC;
      else f = b ^ c ^ d, k = 0xCA62C1D6;
      uint32_t t = rol(a, 5) + f + e + k + w[i];
      e = d, d = c, c = rol(b, 30), b = a, a = t;
    }
    h[0] += a, h[1] += b, h[2] += c, h[3] += d, h[4] += e;
  }
  char out[41];
  for(int i = 0; i < 5; i++) std::snprintf(out + 8 * i, 9, "%08x", h[i]);
  return std::string(out, 40);
}

std::string et_day(Ts t) { return cal::iso(cal::to_et(t).date); }

std::string iso_utc(Ts t) {
  long days = static_cast<long>(t >= 0 ? t / 86400 : (t - 86399) / 86400);
  long sec = static_cast<long>(t - static_cast<Ts>(days) * 86400);
  cal::Date d = cal::civil_from_days(days);
  char b[64];
  std::snprintf(b, sizeof b, "%04d-%02d-%02dT%02ld:%02ld:%02ldZ", d.y, d.m, d.d, sec / 3600, (sec / 60) % 60, sec % 60);
  return b;
}

std::string item_id(const std::string &title, Ts t) { return sha1_hex(normalize_title(title) + "|" + et_day(t)).substr(0, 16); }

std::vector<std::string> clean_symbols(const std::vector<std::string> &symbols) {
  std::vector<std::string> out;
  for(const auto &raw : symbols) {
    std::string s = upper(strip(raw));
    for(auto &c : s)
      if(c == '/') c = '.';
    bool ok = !s.empty() && s.size() <= 10 && s[0] >= 'A' && s[0] <= 'Z';
    for(char c : s) ok = ok && ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '-');
    if(ok && std::find(out.begin(), out.end(), s) == out.end()) out.push_back(s);
  }
  return out;
}

// ---------------------------------------------------------------------------------------------------------------
// times
// ---------------------------------------------------------------------------------------------------------------
When When::from_json(const OJ &v) {
  if(v.is_string()) return of_text(v.get<std::string>());
  if(v.is_number()) return of_number(v.get<double>());
  return When();
}

static bool digits(const std::string &s, size_t a, size_t n, int &out) {
  if(a + n > s.size()) return false;
  int v = 0;
  for(size_t i = a; i < a + n; i++) {
    if(s[i] < '0' || s[i] > '9') return false;
    v = v * 10 + (s[i] - '0');
  }
  out = v;
  return true;
}

static bool valid_ymd(int y, int m, int d) {
  if(m < 1 || m > 12 || d < 1 || d > 31) return false;
  cal::Date dt{y, m, d};
  return cal::iso(cal::civil_from_days(cal::days_from_civil(dt))) == cal::iso(dt);
}

// a wall time with an offset (seconds east of UTC) or none (US Eastern)
static Ts to_utc(int y, int mo, int d, int h, int mi, int s, bool has_off, long off) {
  cal::Date dt{y, mo, d};
  if(!has_off) return cal::from_et(dt, h * 60 + mi, s);
  return static_cast<Ts>(cal::days_from_civil(dt)) * 86400 + h * 3600 + mi * 60 + s - off;
}

// datetime.fromisoformat after the old OSA's rewrite ("Z" -> "+00:00", the first space -> "T")
static std::optional<Ts> parse_iso(const std::string &t) {
  int y, mo, d, h = 0, mi = 0, s = 0;
  if(!digits(t, 0, 4, y) || t.size() < 10 || t[4] != '-' || !digits(t, 5, 2, mo) || t[7] != '-' || !digits(t, 8, 2, d))
    return std::nullopt;
  if(!valid_ymd(y, mo, d)) return std::nullopt;
  size_t p = 10;
  bool has_off = false;
  long off = 0;
  if(p < t.size()) {
    if(t[p] != 'T' && t[p] != ' ') return std::nullopt;
    p++;
    if(!digits(t, p, 2, h)) return std::nullopt;
    p += 2;
    if(p < t.size() && t[p] == ':') {
      if(!digits(t, p + 1, 2, mi)) return std::nullopt;
      p += 3;
      if(p < t.size() && t[p] == ':') {
        if(!digits(t, p + 1, 2, s)) return std::nullopt;
        p += 3;
        if(p < t.size() && (t[p] == '.' || t[p] == ',')) {
          p++;
          size_t f = p;
          while(p < t.size() && t[p] >= '0' && t[p] <= '9') p++;
          if(p == f) return std::nullopt;
        }
      }
    }
    if(p < t.size()) {
      if(t[p] == 'Z') {
        has_off = true;
        p++;
      } else if(t[p] == '+' || t[p] == '-') {
        int oh, om = 0;
        if(!digits(t, p + 1, 2, oh)) return std::nullopt;
        size_t q = p + 3;
        if(q < t.size() && t[q] == ':') q++;
        if(q < t.size() && !digits(t, q, 2, om)) return std::nullopt;
        if(q < t.size()) q += 2;
        off = (t[p] == '-' ? -1 : 1) * (oh * 3600L + om * 60L);
        has_off = true;
        p = q;
      } else return std::nullopt;
    }
    if(p != t.size() || h > 23 || mi > 59 || s > 59) return std::nullopt;
  }
  return to_utc(y, mo, d, h, mi, s, has_off, off);
}

static int month_of(std::string m) {
  static const char *names[] = {"jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"};
  static const char *full[] = {"january", "february", "march", "april", "may", "june", "july", "august", "september",
                               "october", "november", "december"};
  m = lower(m);
  for(int i = 0; i < 12; i++)
    if(m == names[i] || m == full[i] || (m.size() == 4 && m == std::string(names[i]) + "t")) return i + 1;   // "sept"
  return 0;
}

static std::vector<std::string> words(const std::string &s) {
  std::vector<std::string> w;
  std::string cur;
  for(char c : s) {
    if(c == ' ' || c == '\t' || c == ',') {
      if(!cur.empty()) w.push_back(cur);
      cur.clear();
    } else cur.push_back(c);
  }
  if(!cur.empty()) w.push_back(cur);
  return w;
}

// email.utils.parsedate_tz: "[Thu,] 11 Dec 2026 13:05[:00] [GMT|EST|-0500]" (also "Dec 11 2026" order)
static std::optional<Ts> parse_rfc822(const std::string &text) {
  std::vector<std::string> w = words(text);
  if(!w.empty() && w[0].size() >= 3 && !std::isdigit(static_cast<unsigned char>(w[0][0])) && month_of(w[0]) == 0) w.erase(w.begin());
  if(w.size() < 3) return std::nullopt;
  int d = 0, mo = month_of(w[1]), y = 0;
  if(mo) {
    if(!digits(w[0], 0, w[0].size(), d)) return std::nullopt;
  } else if((mo = month_of(w[0]))) {
    if(!digits(w[1], 0, w[1].size(), d)) return std::nullopt;
  } else return std::nullopt;
  if(!digits(w[2], 0, w[2].size(), y)) return std::nullopt;
  if(y < 100) y += y > 68 ? 1900 : 2000;
  int h = 0, mi = 0, s = 0;
  size_t k = 3;
  if(k < w.size() && w[k].find(':') != std::string::npos) {
    const std::string &t = w[k];
    size_t c1 = t.find(':'), c2 = t.find(':', c1 + 1);
    if(!digits(t, 0, c1, h) || !digits(t, c1 + 1, (c2 == std::string::npos ? t.size() : c2) - c1 - 1, mi)) return std::nullopt;
    if(c2 != std::string::npos && !digits(t, c2 + 1, t.size() - c2 - 1, s)) return std::nullopt;
    k++;
  }
  bool has_off = false;
  long off = 0;
  if(k < w.size()) {
    std::string z = upper(w[k]);
    static const std::map<std::string, long> zones = {{"UT", 0},     {"UTC", 0},     {"GMT", 0},     {"Z", 0},
                                                      {"EST", -5},   {"EDT", -4},    {"CST", -6},    {"CDT", -5},
                                                      {"MST", -7},   {"MDT", -6},    {"PST", -8},    {"PDT", -7}};
    auto it = zones.find(z);
    if(it != zones.end()) has_off = true, off = it->second * 3600;
    else if((z[0] == '+' || z[0] == '-') && z.size() == 5) {
      int hh, mm;
      if(digits(z, 1, 2, hh) && digits(z, 3, 2, mm)) has_off = true, off = (z[0] == '-' ? -1 : 1) * (hh * 3600L + mm * 60L);
    }
  }
  if(!valid_ymd(y, mo, d) || h > 23 || mi > 59 || s > 61) return std::nullopt;
  return to_utc(y, mo, d, h, mi, std::min(s, 59), has_off, off);
}

// the strptime forms of the old OSA: %m/%d/%Y %H:%M:%S, %m/%d/%Y, %b %d, %Y, %B %d, %Y (naive: US Eastern)
static std::optional<Ts> parse_strptime(const std::string &t) {
  int mo, d, y, h = 0, mi = 0, s = 0;
  char tail[8];
  if(std::sscanf(t.c_str(), "%d/%d/%d %d:%d:%d%1s", &mo, &d, &y, &h, &mi, &s, tail) == 6 ||
     std::sscanf(t.c_str(), "%d/%d/%d%1s", &mo, &d, &y, tail) == 3) {
    if(y >= 1000 && valid_ymd(y, mo, d) && h <= 23 && mi <= 59 && s <= 59) return to_utc(y, mo, d, h, mi, s, false, 0);
    return std::nullopt;
  }
  std::vector<std::string> w = words(t);
  if(w.size() == 3 && (mo = month_of(w[0])) && digits(w[1], 0, w[1].size(), d) && digits(w[2], 0, w[2].size(), y) &&
     w[2].size() == 4 && t.find(',') != std::string::npos && valid_ymd(y, mo, d))
    return to_utc(y, mo, d, 0, 0, 0, false, 0);
  return std::nullopt;
}

std::optional<Ts> parse_when(const When &w) {
  if(w.kind == When::None) return std::nullopt;
  if(w.kind == When::Time) return static_cast<Ts>(w.value);
  if(w.kind == When::Number) {
    double v = w.value > 1e11 ? w.value / 1000.0 : w.value;
    return static_cast<Ts>(std::floor(v));
  }
  std::string t = strip(w.text);
  if(t.empty()) return std::nullopt;
  if(t.size() >= 10 && std::isdigit(static_cast<unsigned char>(t[0])) && t[4] == '-') {
    std::string r;
    bool sp = false;
    for(char c : t) {
      if(c == ' ' && !sp) {
        r.push_back('T');
        sp = true;
      } else r.push_back(c);
    }
    if(auto v = parse_iso(r)) return v;
  }
  if(auto v = parse_rfc822(t)) return v;
  return parse_strptime(t);
}

// ---------------------------------------------------------------------------------------------------------------
// items
// ---------------------------------------------------------------------------------------------------------------
static int kind_rank(const std::string &k) {
  static const std::map<std::string, int> r = {{"halt", 0}, {"filing", 1}, {"press_release", 2}, {"analyst", 3}, {"news", 4}};
  auto it = r.find(k);
  return it == r.end() ? 9 : it->second;
}

std::optional<Item> make_item(const std::string &api, const std::string &title_in, const When &when,
                              const std::vector<std::string> &symbols_in, const std::string &url, const std::string &summary_in,
                              const std::string &publisher, const std::string &kind_in, const std::vector<std::string> *tags,
                              Ts fetched, const OJ &extra) {
  Item i;
  i.title = clean_text(title_in, 400);
  std::optional<Ts> t = parse_when(when);
  i.symbols = clean_symbols(symbols_in);
  if(i.title.empty() || !t || i.symbols.empty()) return std::nullopt;
  i.time = *t;
  i.kind = kind_rank(kind_in) < 9 ? kind_in : "news";
  i.summary = clean_text(summary_in, 600);
  i.tags = tags ? *tags : tag_text(i.title + " " + i.summary);
  if(i.kind == "halt" && std::find(i.tags.begin(), i.tags.end(), "Halt") == i.tags.end()) i.tags.push_back("Halt");
  i.id = item_id(i.title, i.time);
  i.url = url;
  i.publisher = publisher;
  if(!publisher.empty()) i.publishers = {publisher};
  i.api = api;
  i.apis = {api};
  i.fetched = fetched;
  if(extra.is_object() && !extra.empty()) i.extra = extra;
  rate(i);
  return i;
}

static std::string dump(const OJ &v) { return v.dump(-1, ' ', false, OJ::error_handler_t::replace); }

std::string to_line(const Item &i) {
  OJ o = OJ::object();
  o["id"] = i.id;
  o["symbols"] = i.symbols;
  o["time"] = i.time_text.empty() ? iso_utc(i.time) : i.time_text;
  o["title"] = i.title;
  o["summary"] = i.summary;
  o["url"] = i.url;
  o["publisher"] = i.publisher;
  o["publishers"] = i.publishers;
  o["api"] = i.api;
  o["apis"] = i.apis;
  o["kind"] = i.kind;
  o["tags"] = i.tags;
  o["fetched"] = i.fetched_text.empty() ? iso_utc(i.fetched) : i.fetched_text;
  if(!i.extra.is_null()) o["extra"] = i.extra;
  o["rating"] = i.rating;
  o["rating_rule"] = i.rating_rule;
  o["rating_conf"] = i.rating_conf;
  o["subjects"] = i.subjects;
  if(!i.symbol_ratings.is_null()) o["symbol_ratings"] = i.symbol_ratings;
  return dump(o);
}

static std::vector<std::string> strs(const OJ &v) {
  std::vector<std::string> out;
  if(v.is_array())
    for(const auto &x : v)
      if(x.is_string()) out.push_back(x.get<std::string>());
  return out;
}

bool from_line(const std::string &line, Item &out) {
  OJ j = OJ::parse(line, nullptr, false);
  if(!j.is_object() || !j.contains("id") || !j["id"].is_string() || !j.contains("time") || !j["time"].is_string()) return false;
  Item i;
  auto s = [&](const char *k) { return j.contains(k) && j[k].is_string() ? j[k].get<std::string>() : std::string(); };
  i.id = s("id");
  i.symbols = strs(j.value("symbols", OJ::array()));
  i.time_text = s("time");
  auto t = parse_iso(i.time_text);
  if(!t) return false;
  i.time = *t;
  i.title = s("title");
  i.summary = s("summary");
  i.url = s("url");
  i.publisher = s("publisher");
  i.publishers = strs(j.value("publishers", OJ::array()));
  i.api = s("api");
  i.apis = strs(j.value("apis", OJ::array()));
  i.kind = s("kind");
  i.tags = strs(j.value("tags", OJ::array()));
  i.fetched_text = s("fetched");
  if(auto f = parse_iso(i.fetched_text)) i.fetched = *f;
  if(j.contains("extra")) i.extra = j["extra"];
  i.rating = s("rating");
  i.rating_rule = s("rating_rule");
  i.rating_conf = j.contains("rating_conf") && j["rating_conf"].is_number() ? j["rating_conf"].get<double>() : 0;
  if(j.contains("subjects")) i.subjects = j["subjects"];
  if(j.contains("symbol_ratings")) i.symbol_ratings = j["symbol_ratings"];
  out = std::move(i);
  return true;
}

// A251: the sources that report a story's own time (the wire, the alert, the vendor's own feed). finnhub and google   (no-feeds-ok)
// re-list other publishers' stories: finnhub's time for a Benzinga story was 4 hours early (12/19: 12 e-mail alerts,   (no-feeds-ok)
// 12/22: 19), and the earliest-time rule then aged a fresh alert by 4 hours (out of the 45 minute hot pick window).
bool first_hand_api(const std::string &api) {
  return api != "finnhub" && api != "google" && api != "nasdaq" && api != "massive" && api != "marketaux" && !api.empty();   // no-feeds-ok: re-lister names, no host
}

bool merge(Item &old, const Item &nw) {
  bool changed = false;
  bool old_first_hand = false, new_first_hand = false;
  for(const auto &a : old.apis) old_first_hand = old_first_hand || first_hand_api(a);
  if(old.apis.empty()) old_first_hand = first_hand_api(old.api);
  for(const auto &a : nw.apis) new_first_hand = new_first_hand || first_hand_api(a);
  if(nw.apis.empty()) new_first_hand = first_hand_api(nw.api);
  auto join = [&](std::vector<std::string> &a, const std::vector<std::string> &b) {
    for(const auto &x : b)
      if(std::find(a.begin(), a.end(), x) == a.end()) {
        a.push_back(x);
        changed = true;
      }
  };
  join(old.symbols, nw.symbols);
  join(old.publishers, nw.publishers);
  join(old.apis, nw.apis);
  join(old.tags, nw.tags);
  std::string ot = old.time_text.empty() ? iso_utc(old.time) : old.time_text;
  std::string nt = nw.time_text.empty() ? iso_utc(nw.time) : nw.time_text;
  // the old OSA's rule: the earlier time wins. A251: except that a re-lister's time never moves a first-hand time
  // and a first-hand time replaces a re-lister's (later or earlier: the re-lister came first)
  if((nt < ot && (new_first_hand || !old_first_hand)) || (nt != ot && new_first_hand && !old_first_hand)) {
    old.time = nw.time;
    old.time_text = nw.time_text;
    changed = true;
  }
  auto fill = [&](std::string &a, const std::string &b) {
    if(a.empty() && !b.empty()) {
      a = b;
      changed = true;
    }
  };
  fill(old.summary, nw.summary);
  fill(old.url, nw.url);
  fill(old.publisher, nw.publisher);
  if(kind_rank(nw.kind) < kind_rank(old.kind)) {
    old.kind = nw.kind;
    changed = true;
  }
  // A280: the per-symbol ratings follow the joined symbols, summary and kind (the item's own rating stays)
  if(changed && !old.rating.empty()) set_symbol_ratings(old);
  return changed;
}

// ---------------------------------------------------------------------------------------------------------------
// Python's json.dumps defaults (the bus lines)
// ---------------------------------------------------------------------------------------------------------------
std::string py_float(double v) {
  if(std::isnan(v)) return "NaN";
  if(std::isinf(v)) return v > 0 ? "Infinity" : "-Infinity";
  if(v == 0) return std::signbit(v) ? "-0.0" : "0.0";
  char buf[64];
  auto r = std::to_chars(buf, buf + sizeof buf, v, std::chars_format::scientific);
  std::string sci(buf, r.ptr);   // d[.ddd]e[+-]XX
  bool neg = sci[0] == '-';
  if(neg) sci.erase(0, 1);
  size_t e = sci.find('e');
  std::string mant = sci.substr(0, e);
  int exp = std::atoi(sci.c_str() + e + 1);
  std::string dig;
  for(char c : mant)
    if(c != '.') dig.push_back(c);
  std::string out;
  if(exp >= -4 && exp < 16) {
    if(exp >= 0) {
      if(static_cast<int>(dig.size()) <= exp + 1) out = dig + std::string(exp + 1 - dig.size(), '0') + ".0";
      else out = dig.substr(0, exp + 1) + "." + dig.substr(exp + 1);
    } else out = "0." + std::string(-exp - 1, '0') + dig;
  } else {
    char eb[16];
    std::snprintf(eb, sizeof eb, "e%c%02d", exp < 0 ? '-' : '+', std::abs(exp));
    out = dig.substr(0, 1) + (dig.size() > 1 ? "." + dig.substr(1) : "") + eb;
  }
  return (neg ? "-" : "") + out;
}

static void py_dump(const OJ &v, std::string &o) {
  if(v.is_object()) {
    o += "{";
    bool first = true;
    for(auto it = v.begin(); it != v.end(); ++it) {
      if(!first) o += ", ";
      first = false;
      o += OJ(it.key()).dump(-1, ' ', true, OJ::error_handler_t::replace) + ": ";
      py_dump(it.value(), o);
    }
    o += "}";
  } else if(v.is_array()) {
    o += "[";
    for(size_t i = 0; i < v.size(); i++) {
      if(i) o += ", ";
      py_dump(v[i], o);
    }
    o += "]";
  } else if(v.is_number_float()) o += py_float(v.get<double>());
  else if(v.is_boolean()) o += v.get<bool>() ? "true" : "false";
  else if(v.is_null()) o += "null";
  else o += v.dump(-1, ' ', true, OJ::error_handler_t::replace);
}

std::string py_dumps(const OJ &v) {
  std::string o;
  py_dump(v, o);
  return o;
}

namespace {
bool alnum(char c) { return std::isalnum(static_cast<unsigned char>(c)) != 0; }
bool common_word(const std::string &s) {
  static const char *W[] = {"A", "AI", "ALL", "AN", "ARE", "AS", "AT", "BE", "BIG", "BY", "CAN", "CEO", "DO", "FOR", "GO",
                            "HAS", "HE", "IT", "NEW", "NOW", "OF", "ON", "ONE", "OR", "OUT", "SEE", "SO", "THE", "TO",
                            "TWO", "UP", "US", "USA", "WAS", "WE", "YOU", "ETF", "IPO", "EV", "FDA", "SEC", "CEO", "Q", "U"};
  for(const char *w : W)
    if(s == w) return true;
  return false;
}
}  // namespace

bool about_by_text(const std::vector<std::string> &symbols, const std::string &title, const std::string &sym) {
  if(sym.empty() || std::find(symbols.begin(), symbols.end(), sym) == symbols.end()) return false;
  if(symbols.size() == 1) return true;
  bool word = common_word(sym);
  for(size_t p = title.find(sym); p != std::string::npos; p = title.find(sym, p + 1)) {
    size_t e = p + sym.size();
    if((p > 0 && alnum(title[p - 1])) || (e < title.size() && alnum(title[e]))) continue;
    if(p > 0 && title[p - 1] == '$') return true;
    // "(NASDAQ: SYM)", "NYSE:SYM", "Nasdaq: SYM": an exchange name ending just before (a colon and spaces between)
    size_t q = p;
    while(q > 0 && title[q - 1] == ' ') q--;
    if(q > 0 && title[q - 1] == ':') {
      size_t k = q - 1, b = k;
      while(b > 0 && std::isalpha(static_cast<unsigned char>(title[b - 1]))) b--;
      std::string ex = title.substr(b, k - b);
      for(auto &ch : ex) ch = static_cast<char>(std::toupper(static_cast<unsigned char>(ch)));
      if(ex == "NASDAQ" || ex == "NYSE" || ex == "AMEX" || ex == "OTC" || ex == "NYSEAMERICAN" || ex == "CBOE" ||
         ex == "TSX" || ex == "OTCQB" || ex == "OTCQX")
        return true;
    }
    if(!word) return true;
  }
  return false;
}

}  // namespace osa::news
