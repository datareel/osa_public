// SPDX-License-Identifier: GPL-3.0-or-later
#define PCRE2_CODE_UNIT_WIDTH 8
#include "news_email.h"

#include <pcre2.h>
#include <sys/stat.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <set>
#include <sstream>

#include "json_io.h"
#include "news_email_re.h"
#include "news_email_source.h"
#include "provider_chain.h"

namespace fs = std::filesystem;

namespace osa::news {

// ---------------- the PCRE2 helper (news_email_re.h) ----------------

Re::Re(const std::string &pattern, bool ignore_case) {
  int err = 0;
  PCRE2_SIZE off = 0;
  uint32_t opts = PCRE2_UTF | PCRE2_MATCH_INVALID_UTF | (ignore_case ? PCRE2_CASELESS : 0);
  code_ = pcre2_compile(reinterpret_cast<PCRE2_SPTR>(pattern.data()), pattern.size(), opts, &err, &off, nullptr);
}
Re::~Re() {
  if(code_) pcre2_code_free(static_cast<pcre2_code *>(code_));
}
// every match from `start`: its groups; one match when all is false
static std::vector<std::vector<std::string>> matches(void *c, const std::string &s, bool all) {
  std::vector<std::vector<std::string>> out;
  if(!c) return out;
  auto *code = static_cast<pcre2_code *>(c);
  pcre2_match_data *md = pcre2_match_data_create_from_pattern(code, nullptr);
  PCRE2_SIZE at = 0;
  while(at <= s.size()) {
    int rc = pcre2_match(code, reinterpret_cast<PCRE2_SPTR>(s.data()), s.size(), at, 0, md, nullptr);
    if(rc < 0) break;
    PCRE2_SIZE *ov = pcre2_get_ovector_pointer(md);
    std::vector<std::string> g;
    uint32_t n = pcre2_get_ovector_count(md);
    for(uint32_t i = 0; i < n; i++)
      g.push_back(ov[2 * i] == PCRE2_UNSET || static_cast<int>(i) >= rc ? std::string() : s.substr(ov[2 * i], ov[2 * i + 1] - ov[2 * i]));
    out.push_back(g);
    if(!all) break;
    at = ov[1] > ov[0] ? ov[1] : ov[1] + 1;
  }
  pcre2_match_data_free(md);
  return out;
}
bool Re::search(const std::string &s) const { return !matches(code_, s, false).empty(); }
std::optional<std::vector<std::string>> Re::groups(const std::string &s) const {
  auto m = matches(code_, s, false);
  if(m.empty()) return std::nullopt;
  return m[0];
}
std::vector<std::vector<std::string>> Re::all(const std::string &s) const { return matches(code_, s, true); }
std::string Re::sub(const std::string &repl, const std::string &s) const {
  if(!code_) return s;
  auto *code = static_cast<pcre2_code *>(code_);
  pcre2_match_data *md = pcre2_match_data_create_from_pattern(code, nullptr);
  std::string out;
  PCRE2_SIZE at = 0, last = 0;
  while(at <= s.size()) {
    int rc = pcre2_match(code, reinterpret_cast<PCRE2_SPTR>(s.data()), s.size(), at, 0, md, nullptr);
    if(rc < 0) break;
    PCRE2_SIZE *ov = pcre2_get_ovector_pointer(md);
    out += s.substr(last, ov[0] - last) + repl;
    last = ov[1];
    if(ov[1] > ov[0]) at = ov[1];
    else {
      if(ov[1] < s.size()) out += s[ov[1]];
      last = ov[1] + 1;
      at = ov[1] + 1;
    }
  }
  if(last < s.size()) out += s.substr(last);
  pcre2_match_data_free(md);
  return out;
}

namespace {

std::string lower_s(std::string s) {
  for(auto &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}
std::string trim(const std::string &s) {
  size_t a = 0, b = s.size();
  while(a < b && std::isspace(static_cast<unsigned char>(s[a]))) ++a;
  while(b > a && std::isspace(static_cast<unsigned char>(s[b - 1]))) --b;
  return s.substr(a, b - a);
}
bool contains_ci(const std::string &hay, const std::string &needle) {
  return needle.empty() || lower_s(hay).find(lower_s(needle)) != std::string::npos;
}
void append_utf8(std::string &out, unsigned cp) {
  if(cp < 0x80) {
    out += static_cast<char>(cp);
  } else if(cp < 0x800) {
    out += static_cast<char>(0xC0 | (cp >> 6));
    out += static_cast<char>(0x80 | (cp & 0x3F));
  } else if(cp < 0x10000) {
    out += static_cast<char>(0xE0 | (cp >> 12));
    out += static_cast<char>(0x80 | ((cp >> 6) & 0x3F));
    out += static_cast<char>(0x80 | (cp & 0x3F));
  } else {
    out += static_cast<char>(0xF0 | (cp >> 18));
    out += static_cast<char>(0x80 | ((cp >> 12) & 0x3F));
    out += static_cast<char>(0x80 | ((cp >> 6) & 0x3F));
    out += static_cast<char>(0x80 | (cp & 0x3F));
  }
}
const unsigned CP1252[32] = {0x20AC, 0,      0x201A, 0x0192, 0x201E, 0x2026, 0x2020, 0x2021, 0x02C6, 0x2030, 0x0160,
                             0x2039, 0x0152, 0,      0x017D, 0,      0,      0x2018, 0x2019, 0x201C, 0x201D, 0x2022,
                             0x2013, 0x2014, 0x02DC, 0x2122, 0x0161, 0x203A, 0x0153, 0,      0x017E, 0x0178};
std::string to_utf8(const std::string &bytes, const std::string &charset_in) {
  std::string cs = lower_s(trim(charset_in));
  bool latin1 = cs == "iso-8859-1" || cs == "iso8859-1" || cs == "latin1" || cs == "latin-1" || cs == "l1";
  bool cp1252 = cs == "windows-1252" || cs == "cp1252" || cs == "x-cp1252";
  if(!latin1 && !cp1252) return bytes;
  std::string out;
  for(unsigned char c : bytes) {
    unsigned cp = c;
    if(c >= 0x80 && c < 0xA0 && CP1252[c - 0x80]) cp = CP1252[c - 0x80];   // the old OSA: Latin-1 too
    append_utf8(out, cp);
  }
  return out;
}
// base64 (white space skipped, a short tail padded); "" when the text is not base64
std::string b64_decode(const std::string &text) {
  std::string clean;
  for(char c : text)
    if(!std::isspace(static_cast<unsigned char>(c))) clean += c;
  while(clean.size() % 4) clean += '=';
  auto val = [](char c) -> int {
    if(c >= 'A' && c <= 'Z') return c - 'A';
    if(c >= 'a' && c <= 'z') return c - 'a' + 26;
    if(c >= '0' && c <= '9') return c - '0' + 52;
    if(c == '+') return 62;
    if(c == '/') return 63;
    return -1;
  };
  std::string out;
  for(size_t i = 0; i < clean.size(); i += 4) {
    int v[4];
    int pad = 0;
    for(int k = 0; k < 4; k++) {
      char c = clean[i + k];
      if(c == '=') {
        v[k] = 0;
        pad++;
      } else {
        if(pad) return std::string();
        v[k] = val(c);
        if(v[k] < 0) return std::string();
      }
    }
    unsigned n = (v[0] << 18) | (v[1] << 12) | (v[2] << 6) | v[3];
    out += static_cast<char>((n >> 16) & 0xFF);
    if(pad < 2) out += static_cast<char>((n >> 8) & 0xFF);
    if(pad < 1) out += static_cast<char>(n & 0xFF);
  }
  return out;
}
int hexval(char c) {
  if(c >= '0' && c <= '9') return c - '0';
  if(c >= 'a' && c <= 'f') return c - 'a' + 10;
  if(c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}
std::string qp_decode(const std::string &text, bool header) {
  std::string out;
  for(size_t i = 0; i < text.size(); ++i) {
    char c = text[i];
    if(header && c == '_') {
      out += ' ';
    } else if(c == '=') {
      if(i + 2 < text.size() && text[i + 1] == '\r' && text[i + 2] == '\n') i += 2;
      else if(i + 1 < text.size() && text[i + 1] == '\n') i += 1;
      else if(i + 2 < text.size() && hexval(text[i + 1]) >= 0 && hexval(text[i + 2]) >= 0) {
        out += static_cast<char>(hexval(text[i + 1]) * 16 + hexval(text[i + 2]));
        i += 2;
      } else {
        out += c;
      }
    } else {
      out += c;
    }
  }
  return out;
}
std::string content_type(const std::string &value, std::map<std::string, std::string> &params) {
  size_t semi = value.find(';');
  std::string type = lower_s(trim(value.substr(0, semi)));
  size_t p = semi;
  while(p != std::string::npos && p < value.size()) {
    size_t start = p + 1;
    size_t eq = value.find('=', start);
    if(eq == std::string::npos) break;
    std::string name = lower_s(trim(value.substr(start, eq - start)));
    size_t v = eq + 1;
    while(v < value.size() && std::isspace(static_cast<unsigned char>(value[v]))) ++v;
    std::string val;
    if(v < value.size() && value[v] == '"') {
      size_t q = v + 1;
      while(q < value.size() && value[q] != '"') {
        if(value[q] == '\\' && q + 1 < value.size()) ++q;
        val += value[q++];
      }
      p = value.find(';', q);
    } else {
      size_t q = value.find(';', v);
      val = trim(value.substr(v, q == std::string::npos ? std::string::npos : q - v));
      p = q;
    }
    params[name] = val;
  }
  return type;
}
void split_message(const std::string &raw, std::string &header, std::string &body) {
  size_t a = raw.find("\r\n\r\n"), b = raw.find("\n\n");
  if(a != std::string::npos && (b == std::string::npos || a < b)) {
    header = raw.substr(0, a + 2);
    body = raw.substr(a + 4);
  } else if(b != std::string::npos) {
    header = raw.substr(0, b + 1);
    body = raw.substr(b + 2);
  } else {
    header = raw;
    body.clear();
  }
}
struct Texts {
  std::string plain, html;
};
void walk(const std::string &header, const std::string &body, int depth, Texts &out) {
  if(depth > 8) return;
  std::map<std::string, std::string> params;
  std::string ctv = mail_header(header, "Content-Type");
  std::string type = ctv.empty() ? "text/plain" : content_type(ctv, params);
  std::string disposition = lower_s(mail_header(header, "Content-Disposition"));
  if(disposition.compare(0, 10, "attachment") == 0) return;
  std::string encoding = mail_header(header, "Content-Transfer-Encoding");
  if(type.compare(0, 10, "multipart/") == 0) {
    std::string boundary = params["boundary"];
    if(boundary.empty()) return;
    std::string delim = "--" + boundary;
    size_t pos = body.find(delim);
    while(pos != std::string::npos) {
      size_t line_end = body.find('\n', pos);
      if(body.compare(pos + delim.size(), 2, "--") == 0 || line_end == std::string::npos) break;
      size_t next = body.find(delim, line_end + 1);
      std::string part = body.substr(line_end + 1, next == std::string::npos ? std::string::npos : next - line_end - 1);
      std::string ph, pb;
      split_message(part, ph, pb);
      walk(ph, pb, depth + 1, out);
      pos = next;
    }
    return;
  }
  if(type == "message/rfc822") {
    std::string ih, ib;
    split_message(mail_decode_body(body, encoding, ""), ih, ib);
    walk(ih, ib, depth + 1, out);
    return;
  }
  if(type == "text/plain" && out.plain.empty()) out.plain = mail_decode_body(body, encoding, params["charset"]);
  if(type == "text/html" && out.html.empty()) out.html = mail_decode_body(body, encoding, params["charset"]);
}
int month_of(const std::string &m) {
  static const char *M[12] = {"jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"};
  std::string l = lower_s(m.substr(0, 3));
  for(int i = 0; i < 12; ++i)
    if(l == M[i]) return i;
  return -1;
}
std::string day_of(double ts) {
  time_t t = static_cast<time_t>(ts);
  struct tm tm;
  gmtime_r(&t, &tm);
  char buf[16];
  std::strftime(buf, sizeof buf, "%Y-%m-%d", &tm);
  return buf;
}
bool is_list_ok(const std::string &s) {
  for(unsigned char c : s)
    if(c < 0x20 || c >= 0x7F || c == '"' || c == '\\') return false;
  return true;
}

}  // namespace

std::string mail_header(const std::string &header, const std::string &name) {
  std::string want = lower_s(name) + ":";
  std::istringstream in(header);
  std::string line, value;
  bool on = false;
  while(std::getline(in, line)) {
    if(!line.empty() && line.back() == '\r') line.pop_back();
    if(!line.empty() && (line[0] == ' ' || line[0] == '\t')) {
      if(on) value += " " + trim(line);
      continue;
    }
    if(on) break;
    if(lower_s(line.substr(0, want.size())) == want) {
      on = true;
      value = trim(line.substr(want.size()));
    }
  }
  return on ? value : std::string();
}

std::string mail_decode_words(const std::string &text) {
  std::string out, gap;
  size_t i = 0;
  bool last_was_word = false;
  while(i < text.size()) {
    if(text.compare(i, 2, "=?") == 0) {
      size_t q1 = text.find('?', i + 2);
      size_t q2 = q1 == std::string::npos ? q1 : text.find('?', q1 + 1);
      size_t end = q2 == std::string::npos ? q2 : text.find("?=", q2 + 1);
      if(end != std::string::npos && q2 == q1 + 2) {
        std::string charset = text.substr(i + 2, q1 - i - 2);
        size_t star = charset.find('*');
        if(star != std::string::npos) charset = charset.substr(0, star);
        char enc = static_cast<char>(std::toupper(static_cast<unsigned char>(text[q1 + 1])));
        std::string payload = text.substr(q2 + 1, end - q2 - 1);
        std::string bytes;
        bool ok = true;
        if(enc == 'B') bytes = b64_decode(payload);
        else if(enc == 'Q') bytes = qp_decode(payload, true);
        else ok = false;
        if(ok) {
          if(!last_was_word) out += gap;
          gap.clear();
          out += to_utf8(bytes, charset);
          last_was_word = true;
          i = end + 2;
          continue;
        }
      }
    }
    char c = text[i++];
    if(c == ' ' || c == '\t' || c == '\r' || c == '\n') {
      gap += (c == '\r' || c == '\n') ? ' ' : c;
      continue;
    }
    out += gap;
    gap.clear();
    out += c;
    last_was_word = false;
  }
  out += gap;
  return out;
}

std::string mail_decode_body(const std::string &body, const std::string &encoding, const std::string &charset) {
  std::string e = lower_s(trim(encoding));
  std::string bytes;
  if(e == "base64") bytes = b64_decode(body);
  else if(e == "quoted-printable") bytes = qp_decode(body, false);
  else bytes = body;
  return to_utf8(bytes, charset);
}

std::string mail_html_text(const std::string &html) {
  static const Re drop(R"(<(script|style|head|title)\b[^>]*>.*?</\1\s*>)", true);
  static const Re comments(R"(<!--.*?-->)");
  static const Re blocks(R"(<\s*(br|/p|/div|/tr|/li|/h[1-6]|/table|p|div|tr|li|h[1-6])\b[^>]*>)", true);
  static const Re cells(R"(<\s*/?t[dh]\b[^>]*>)", true);
  static const Re tags(R"(<[^>]*>)");
  std::string flat;
  flat.reserve(html.size());
  for(char c : html) flat += (c == '\n' || c == '\r') ? ' ' : c;
  flat = comments.sub(" ", flat);
  flat = drop.sub(" ", flat);
  flat = blocks.sub("\n", flat);
  flat = cells.sub(" ", flat);
  flat = tags.sub("", flat);
  flat = html_unescape(flat);
  std::string out, line;
  std::istringstream in(flat);
  while(std::getline(in, line)) {
    std::string t;
    bool sp = false;
    for(unsigned char c : line) {
      if(c == ' ' || c == '\t' || c == 0xA0) {
        sp = !t.empty();
      } else {
        if(sp) t += ' ';
        sp = false;
        t += static_cast<char>(c);
      }
    }
    std::string u;
    for(size_t i = 0; i < t.size(); ++i) {
      if(static_cast<unsigned char>(t[i]) == 0xC2 && (i + 1 == t.size() || static_cast<unsigned char>(t[i + 1]) == ' ')) continue;
      u += t[i];
    }
    u = trim(u);
    if(!u.empty()) out += u + "\n";
  }
  return out;
}

std::optional<double> mail_parse_date(const std::string &text_in) {
  std::string text = text_in;
  size_t paren = text.find('(');
  if(paren != std::string::npos) text = text.substr(0, paren);
  for(auto &c : text)
    if(c == ',') c = ' ';
  int day = 0, year = 0, hh = 0, mm = 0, ss = 0, mon = -1;
  std::istringstream in(text);
  std::vector<std::string> w;
  std::string tok;
  while(in >> tok) w.push_back(tok);
  size_t i = 0;
  if(w.empty()) return std::nullopt;
  if(w[0].find('-') != std::string::npos && w[0].size() >= 9 && std::isdigit(static_cast<unsigned char>(w[0][0]))) {
    char mbuf[8] = {0};
    if(std::sscanf(w[0].c_str(), "%d-%3[A-Za-z]-%d", &day, mbuf, &year) != 3) return std::nullopt;
    mon = month_of(mbuf);
    i = 1;
  } else {
    if(!std::isdigit(static_cast<unsigned char>(w[0][0]))) i = 1;
    if(i + 2 >= w.size()) return std::nullopt;
    day = std::atoi(w[i].c_str());
    mon = month_of(w[i + 1]);
    year = std::atoi(w[i + 2].c_str());
    if(year < 50) year += 2000;
    else if(year < 1000) year += 1900;
    i += 3;
  }
  if(mon < 0 || day < 1 || day > 31 || year < 1970 || i >= w.size()) return std::nullopt;
  int n = std::sscanf(w[i].c_str(), "%d:%d:%d", &hh, &mm, &ss);
  if(n < 2) return std::nullopt;
  if(n == 2) ss = 0;
  std::string zone = i + 1 < w.size() ? w[i + 1] : "";
  int offset = 0;
  if(!zone.empty() && (zone[0] == '+' || zone[0] == '-') && zone.size() >= 5) {
    int v = std::atoi(zone.substr(1, 4).c_str());
    offset = (v / 100) * 60 + v % 100;
    if(zone[0] == '-') offset = -offset;
  } else if(!zone.empty()) {
    static const std::map<std::string, int> zones = {{"ut", 0},     {"utc", 0},    {"gmt", 0},    {"z", 0},
                                                     {"est", -300}, {"edt", -240}, {"cst", -360}, {"cdt", -300},
                                                     {"mst", -420}, {"mdt", -360}, {"pst", -480}, {"pdt", -420}};
    auto it = zones.find(lower_s(zone));
    if(it != zones.end()) offset = it->second;
  }
  struct tm tm = {};
  tm.tm_year = year - 1900;
  tm.tm_mon = mon;
  tm.tm_mday = day;
  tm.tm_hour = hh;
  tm.tm_min = mm;
  tm.tm_sec = ss;
  time_t t = timegm(&tm);
  if(t == static_cast<time_t>(-1)) return std::nullopt;
  return static_cast<double>(t) - offset * 60.0;
}

MailMessage parse_mail(const std::string &raw) {
  MailMessage m;
  std::string header, body;
  split_message(raw, header, body);
  m.message_id = trim(mail_header(header, "Message-ID"));
  if(!m.message_id.empty() && m.message_id.front() == '<') m.message_id = m.message_id.substr(1);
  if(!m.message_id.empty() && m.message_id.back() == '>') m.message_id.pop_back();
  m.from = trim(mail_decode_words(mail_header(header, "From")));
  size_t lt = m.from.rfind('<'), gt = m.from.rfind('>');
  if(lt != std::string::npos && gt != std::string::npos && gt > lt) {
    m.from_addr = lower_s(trim(m.from.substr(lt + 1, gt - lt - 1)));
    m.from_name = trim(m.from.substr(0, lt));
    if(m.from_name.size() >= 2 && m.from_name.front() == '"' && m.from_name.back() == '"')
      m.from_name = m.from_name.substr(1, m.from_name.size() - 2);
  } else {
    m.from_addr = lower_s(m.from);
  }
  m.subject = trim(mail_decode_words(mail_header(header, "Subject")));
  m.date = mail_header(header, "Date");
  m.ts = mail_parse_date(m.date);
  m.list_id = trim(mail_header(header, "List-Id"));
  Texts t;
  walk(header, body, 0, t);
  if(!trim(t.plain).empty()) {
    for(char c : t.plain)
      if(c != '\r') m.text += c;
  } else if(!t.html.empty()) {
    m.text = mail_html_text(t.html);
  }
  return m;
}

std::vector<MailRule> mail_rules(const OJ &settings) {
  std::vector<MailRule> out;
  if(!settings.is_object() || !settings.contains("rules") || !settings["rules"].is_array()) return out;
  auto str = [](const OJ &o, const char *k) { return o.contains(k) && o[k].is_string() ? o[k].get<std::string>() : std::string(); };
  auto flag = [](const OJ &o, const char *k, bool d) {
    if(!o.contains(k) || o[k].is_null()) return d;
    if(o[k].is_boolean()) return o[k].get<bool>();
    if(o[k].is_number()) return o[k].get<double>() != 0;
    return d;
  };
  int n = 0;
  for(const auto &r : settings["rules"]) {
    ++n;
    if(!r.is_object()) continue;
    MailRule m;
    m.name = str(r, "name");
    if(m.name.empty()) m.name = "rule " + std::to_string(n);
    m.from = str(r, "from");
    m.subject = str(r, "subject");
    m.subject_regex = str(r, "subject_regex");
    m.list_id = str(r, "list_id");
    m.gmail_raw = str(r, "gmail_raw");
    m.mailbox = str(r, "mailbox");
    m.format = str(r, "format");
    if(!str(r, "kind").empty()) m.kind = str(r, "kind");
    m.publisher = str(r, "publisher");
    if(r.contains("senders") && r["senders"].is_array())
      for(const auto &x : r["senders"])
        if(x.is_string() && !trim(x.get<std::string>()).empty()) m.senders.push_back(trim(x.get<std::string>()));
    if(r.contains("symbols") && r["symbols"].is_array())
      for(const auto &s : r["symbols"])
        if(s.is_string()) m.symbols.push_back(s.get<std::string>());
    m.cashtags = flag(r, "cashtags", true);
    m.exchange_tickers = flag(r, "exchange_tickers", true);
    m.subject_tickers = flag(r, "subject_tickers", false);
    m.body_tickers = flag(r, "body_tickers", true);
    m.enabled = flag(r, "enabled", true);
    if(!m.enabled) continue;
    if(m.from.empty() && m.subject.empty() && m.subject_regex.empty() && m.list_id.empty() && m.gmail_raw.empty() &&
       m.senders.empty())
      continue;
    out.push_back(m);
  }
  return out;
}

bool mail_rule_matches(const MailRule &rule, const MailMessage &m) {
  if(!rule.from.empty() && !contains_ci(m.from, rule.from) && !contains_ci(m.from_addr, rule.from)) return false;
  if(!rule.subject.empty() && !contains_ci(m.subject, rule.subject)) return false;
  if(!rule.list_id.empty() && !contains_ci(m.list_id, rule.list_id)) return false;
  if(!rule.senders.empty()) {
    bool any = false;
    for(const auto &x : rule.senders) {
      if(lower_s(x).compare(0, 8, "list-id:") == 0) any = any || contains_ci(m.list_id, trim(x.substr(8)));
      else any = any || contains_ci(m.from, x) || contains_ci(m.from_addr, x);
    }
    if(!any) return false;
  }
  if(!rule.subject_regex.empty()) {
    Re re(rule.subject_regex, true);
    if(!re.ok() || !re.search(m.subject)) return false;
  }
  return true;
}

std::string mail_search_criteria(const MailRule &rule, double since) {
  time_t t = static_cast<time_t>(since);
  struct tm tm;
  gmtime_r(&t, &tm);
  static const char *mon[12] = {"Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
  char buf[32];
  std::snprintf(buf, sizeof buf, "SINCE %d-%s-%d", tm.tm_mday, mon[tm.tm_mon], tm.tm_year + 1900);
  std::string c = buf;
  if(!rule.gmail_raw.empty()) {
    if(!is_list_ok(rule.gmail_raw)) return "";
    return c + " X-GM-RAW \"" + rule.gmail_raw + "\"";
  }
  for(const auto &p : {std::make_pair("FROM", rule.from), std::make_pair("SUBJECT", rule.subject)}) {
    if(p.second.empty()) continue;
    if(!is_list_ok(p.second)) return "";
    c += std::string(" ") + p.first + " \"" + p.second + "\"";
  }
  if(!rule.senders.empty()) {
    std::vector<std::string> keys;
    for(const auto &x : rule.senders) {
      bool lid = lower_s(x).compare(0, 8, "list-id:") == 0;
      std::string v = lid ? trim(x.substr(8)) : x;
      if(!is_list_ok(v)) return "";
      keys.push_back(lid ? "HEADER List-Id \"" + v + "\"" : "FROM \"" + v + "\"");
    }
    std::string tree = keys.back();
    for(size_t i = keys.size() - 1; i-- > 0;) tree = "OR " + keys[i] + " " + (i + 2 == keys.size() ? tree : "(" + tree + ")");
    c += " " + (keys.size() > 1 ? "(" + tree + ")" : tree);
  }
  return c;
}

std::vector<std::string> mail_cashtags(const std::string &text) {
  static const Re re(R"((?<![A-Za-z0-9$])\$([A-Z]{1,5}(?:\.[A-Z])?)(?![A-Za-z0-9]))");
  std::vector<std::string> out;
  for(const auto &g : re.all(text))
    if(std::find(out.begin(), out.end(), g[1]) == out.end()) out.push_back(g[1]);
  return out;
}

// ---------------- the spool ----------------

MailSpool::MailSpool(const std::string &email_dir, int keep) : dir(email_dir), keep_days(keep) {
  std::string text;
  if(!read_text(dir + "/seen.json", text)) return;
  try {
    OJ doc = OJ::parse(text);
    if(doc.is_object() && doc.contains("seen") && doc["seen"].is_object())
      for(auto it = doc["seen"].begin(); it != doc["seen"].end(); ++it)
        if(it.value().is_object() && it.value().contains("ts") && it.value()["ts"].is_number())
          seen_[it.key()] = Seen{it.value()["ts"].get<double>(), it.value().value("item", OJ())};
  } catch(...) {
  }
}
bool MailSpool::seen(const std::string &key) const { return seen_.count(key) > 0; }
const OJ &MailSpool::item(const std::string &key) const {
  static const OJ none;
  auto it = seen_.find(key);
  return it == seen_.end() ? none : it->second.item;
}
void MailSpool::mark(const std::string &key, double ts, const OJ &item) {
  seen_[key] = Seen{ts, item};
  dirty_ = true;
}
bool MailSpool::save(double now) {
  double cut = now - keep_days * 86400.0;
  for(auto it = seen_.begin(); it != seen_.end();) {
    if(it->second.ts < cut) {
      it = seen_.erase(it);
      dirty_ = true;
    } else {
      ++it;
    }
  }
  if(!dirty_) return true;
  OJ doc = OJ::object();
  doc["seen"] = OJ::object();
  for(const auto &kv : seen_) {
    OJ e = OJ::object();
    e["ts"] = kv.second.ts;
    e["item"] = kv.second.item;
    doc["seen"][kv.first] = e;
  }
  if(!atomic_write(dir + "/seen.json", doc.dump(1, ' ', false, OJ::error_handler_t::replace))) return false;
  dirty_ = false;
  return true;
}
std::string MailSpool::spool(const std::string &key, const std::string &raw, double ts) {
  std::string path = dir + "/spool/" + day_of(ts) + "/" + sha1_hex(key) + ".eml";
  std::error_code ec;
  if(fs::exists(path, ec)) return path;   // written once
  if(!atomic_write(path, raw)) return "";
  ::chmod(path.c_str(), 0640);
  return path;
}
int MailSpool::prune(double now) {
  std::string sd = dir + "/spool", cut = day_of(now - keep_days * 86400.0);
  std::vector<fs::path> old;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(sd, ec)) {
    std::string n = e.path().filename().string();
    if(n.size() == 10 && n[4] == '-' && n < cut) old.push_back(e.path());
  }
  for(const auto &p : old) fs::remove_all(p, ec);
  return static_cast<int>(old.size());
}
std::string MailSpool::key_of(const MailMessage &m, const std::string &raw) {
  return m.message_id.empty() ? "sha1:" + sha1_hex(raw) : m.message_id;
}

// ---------------- the feeds owner ----------------

bool osa_owns_feeds(const std::string &prod_data, std::string &why) {
  // the shared feeds-owner guard (cpp/src/data/provider_chain.h, docs/data_providers.md): the file the takeover
  // writes ({"schema": "feeds_owner/1", "owner": "osa"}); missing, bad or the old OSA: no provider call
  data::FeedsOwner o = data::read_feeds_owner(prod_data);
  std::string path = prod_data + "/etc/feeds_owner.json";
  if(!o.osa()) {
    why = std::string(data::kFeedsHeld) + " (" + path + (o.from_file ? "" : " missing or not taken") +
          (o.error.empty() ? "" : "; " + o.error) + "): osa_prod makes no provider call";
    return false;
  }
  why = "osa_prod owns the feeds (" + path + ")";
  return true;
}

}  // namespace osa::news
