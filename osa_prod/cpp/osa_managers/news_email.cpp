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

// news_email.cpp - e-mail as a news source: the message parts (news_email.h)
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include "news_email.h"

#include <cerrno>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <dirent.h>
#include <fstream>
#include <sstream>
#include <sys/stat.h>
#include <unistd.h>

#include <openssl/evp.h>

#include "gxs_b64.h"
#include "gxsimap.h"

namespace osan {

namespace {

std::string lower(std::string s) {
  for (auto &c : s) c = (char)std::tolower((unsigned char)c);
  return s;
}

std::string trim(const std::string &s) {
  size_t a = 0, b = s.size();
  while (a < b && std::isspace((unsigned char)s[a])) ++a;
  while (b > a && std::isspace((unsigned char)s[b - 1])) --b;
  return s.substr(a, b - a);
}

bool contains_ci(const std::string &hay, const std::string &needle) {
  return needle.empty() || lower(hay).find(lower(needle)) != std::string::npos;
}

void append_utf8(std::string &out, unsigned cp) {
  if (cp < 0x80) {
    out += (char)cp;
  } else if (cp < 0x800) {
    out += (char)(0xC0 | (cp >> 6));
    out += (char)(0x80 | (cp & 0x3F));
  } else if (cp < 0x10000) {
    out += (char)(0xE0 | (cp >> 12));
    out += (char)(0x80 | ((cp >> 6) & 0x3F));
    out += (char)(0x80 | (cp & 0x3F));
  } else {
    out += (char)(0xF0 | (cp >> 18));
    out += (char)(0x80 | ((cp >> 12) & 0x3F));
    out += (char)(0x80 | ((cp >> 6) & 0x3F));
    out += (char)(0x80 | (cp & 0x3F));
  }
}

// Windows-1252's 0x80-0x9F (0 = not defined there: kept as the Latin-1 control)
const unsigned CP1252[32] = {0x20AC, 0,      0x201A, 0x0192, 0x201E, 0x2026, 0x2020, 0x2021, 0x02C6, 0x2030, 0x0160,
                             0x2039, 0x0152, 0,      0x017D, 0,      0,      0x2018, 0x2019, 0x201C, 0x201D, 0x2022,
                             0x2013, 0x2014, 0x02DC, 0x2122, 0x0161, 0x203A, 0x0153, 0,      0x017E, 0x0178};

std::string to_utf8(const std::string &bytes, const std::string &charset_in) {
  std::string cs = lower(trim(charset_in));
  bool latin1 = cs == "iso-8859-1" || cs == "iso8859-1" || cs == "latin1" || cs == "latin-1" || cs == "l1";
  bool cp1252 = cs == "windows-1252" || cs == "cp1252" || cs == "x-cp1252";
  if (!latin1 && !cp1252) return bytes;   // UTF-8, US-ASCII, or one this does not know: the bytes as they are
  std::string out;
  out.reserve(bytes.size() + bytes.size() / 8);
  for (unsigned char c : bytes) {
    unsigned cp = c;
    if (c >= 0x80 && c < 0xA0 && CP1252[c - 0x80] && (cp1252 || latin1)) cp = CP1252[c - 0x80];
    append_utf8(out, cp);
  }
  return out;
}

std::string b64_decode(const std::string &text) {
  std::string clean;
  clean.reserve(text.size());
  for (char c : text)
    if (!std::isspace((unsigned char)c)) clean += c;
  // a body cut short: pad it, so the whole groups decode
  while (clean.size() % 4) clean += '=';
  std::string out;
  if (!datareel::gxsBase64Decode(clean, out)) return std::string();
  return out;
}

int hexval(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

std::string qp_decode(const std::string &text, bool header) {
  std::string out;
  out.reserve(text.size());
  for (size_t i = 0; i < text.size(); ++i) {
    char c = text[i];
    if (header && c == '_') {
      out += ' ';
    } else if (c == '=') {
      if (i + 2 < text.size() && text[i + 1] == '\r' && text[i + 2] == '\n') {
        i += 2;   // soft line break (CR LF)
      } else if (i + 1 < text.size() && text[i + 1] == '\n') {
        i += 1;   // soft line break (LF)
      } else if (i + 2 < text.size() && hexval(text[i + 1]) >= 0 && hexval(text[i + 2]) >= 0) {
        out += (char)(hexval(text[i + 1]) * 16 + hexval(text[i + 2]));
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

// "type/subtype; a=b; c="d"" -> the lower case type and the parameters (names lower case)
std::string content_type(const std::string &value, std::map<std::string, std::string> &params) {
  size_t semi = value.find(';');
  std::string type = lower(trim(value.substr(0, semi)));
  size_t p = semi;
  while (p != std::string::npos && p < value.size()) {
    size_t start = p + 1;
    size_t eq = value.find('=', start);
    if (eq == std::string::npos) break;
    std::string name = lower(trim(value.substr(start, eq - start)));
    size_t v = eq + 1;
    while (v < value.size() && std::isspace((unsigned char)value[v])) ++v;
    std::string val;
    if (v < value.size() && value[v] == '"') {
      size_t q = v + 1;
      while (q < value.size() && value[q] != '"') {
        if (value[q] == '\\' && q + 1 < value.size()) ++q;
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
  if (a != std::string::npos && (b == std::string::npos || a < b)) {
    header = raw.substr(0, a + 2);
    body = raw.substr(a + 4);
  } else if (b != std::string::npos) {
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
  if (depth > 8) return;
  std::map<std::string, std::string> params;
  std::string ctv = mail_header(header, "Content-Type");
  std::string type = ctv.empty() ? "text/plain" : content_type(ctv, params);
  std::string disposition = lower(mail_header(header, "Content-Disposition"));
  if (disposition.compare(0, 10, "attachment") == 0) return;
  std::string encoding = mail_header(header, "Content-Transfer-Encoding");
  if (type.compare(0, 10, "multipart/") == 0) {
    std::string boundary = params["boundary"];
    if (boundary.empty()) return;
    std::string delim = "--" + boundary;
    size_t pos = body.find(delim);
    while (pos != std::string::npos) {
      size_t line_end = body.find('\n', pos);
      if (body.compare(pos + delim.size(), 2, "--") == 0 || line_end == std::string::npos) break;
      size_t next = body.find(delim, line_end + 1);
      std::string part = body.substr(line_end + 1, next == std::string::npos ? std::string::npos : next - line_end - 1);
      std::string ph, pb;
      split_message(part, ph, pb);
      walk(ph, pb, depth + 1, out);
      pos = next;
    }
    return;
  }
  if (type == "message/rfc822") {
    std::string ih, ib;
    split_message(mail_decode_body(body, encoding, ""), ih, ib);
    walk(ih, ib, depth + 1, out);
    return;
  }
  if (type == "text/plain" && out.plain.empty()) out.plain = mail_decode_body(body, encoding, params["charset"]);
  if (type == "text/html" && out.html.empty()) out.html = mail_decode_body(body, encoding, params["charset"]);
}

const char *MONTHS[12] = {"jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"};

int month_of(const std::string &m) {
  std::string l = lower(m.substr(0, 3));
  for (int i = 0; i < 12; ++i)
    if (l == MONTHS[i]) return i;
  return -1;
}

std::string sha1_hex(const std::string &bytes) {
  unsigned char md[EVP_MAX_MD_SIZE];
  unsigned int n = 0;
  EVP_Digest(bytes.data(), bytes.size(), md, &n, EVP_sha1(), nullptr);
  static const char *hex = "0123456789abcdef";
  std::string out;
  for (unsigned i = 0; i < n; ++i) {
    out += hex[md[i] >> 4];
    out += hex[md[i] & 15];
  }
  return out;
}

void mkdirs(const std::string &path) {
  std::string cur;
  for (size_t i = 0; i <= path.size(); ++i) {
    if (i == path.size() || path[i] == '/') {
      if (!cur.empty()) ::mkdir(cur.c_str(), 0775);
    }
    if (i < path.size()) cur += path[i];
  }
}

bool write_atomic(const std::string &path, const std::string &text) {
  std::string tmp = path + ".tmp." + std::to_string(::getpid());
  {
    std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
    if (!f) return false;
    f << text;
    if (!f.flush()) return false;
  }
  return std::rename(tmp.c_str(), path.c_str()) == 0;
}

std::string day_of(double ts) {
  time_t t = (time_t)ts;
  struct tm tm;
  gmtime_r(&t, &tm);
  char buf[16];
  std::strftime(buf, sizeof buf, "%Y-%m-%d", &tm);
  return buf;
}

bool is_list_ok(const std::string &s) {
  for (unsigned char c : s)
    if (c < 0x20 || c >= 0x7F || c == '"' || c == '\\') return false;
  return true;
}

}  // namespace

// ---- the header ----
std::string mail_header(const std::string &header, const std::string &name) {
  std::string want = lower(name) + ":";
  std::istringstream in(header);
  std::string line, cur;
  bool on = false;
  std::string value;
  while (std::getline(in, line)) {
    if (!line.empty() && line.back() == '\r') line.pop_back();
    if (!line.empty() && (line[0] == ' ' || line[0] == '\t')) {
      if (on) value += " " + trim(line);
      continue;
    }
    if (on) break;   // the first field of the name, whole
    if (lower(line.substr(0, want.size())) == want) {
      on = true;
      value = trim(line.substr(want.size()));
    }
  }
  return on ? value : std::string();
}

std::string mail_decode_words(const std::string &text) {
  std::string out;
  size_t i = 0;
  bool last_was_word = false;
  std::string gap;   // white space after an encoded word (dropped when another encoded word follows)
  while (i < text.size()) {
    if (text.compare(i, 2, "=?") == 0) {
      size_t q1 = text.find('?', i + 2);
      size_t q2 = q1 == std::string::npos ? q1 : text.find('?', q1 + 1);
      size_t end = q2 == std::string::npos ? q2 : text.find("?=", q2 + 1);
      if (end != std::string::npos && q2 == q1 + 2) {
        std::string charset = text.substr(i + 2, q1 - i - 2);
        size_t star = charset.find('*');   // RFC 2231 language
        if (star != std::string::npos) charset = charset.substr(0, star);
        char enc = (char)std::toupper((unsigned char)text[q1 + 1]);
        std::string payload = text.substr(q2 + 1, end - q2 - 1);
        std::string bytes;
        bool ok = true;
        if (enc == 'B') bytes = b64_decode(payload);
        else if (enc == 'Q') bytes = qp_decode(payload, true);
        else ok = false;
        if (ok) {
          if (!last_was_word) out += gap;
          gap.clear();
          out += to_utf8(bytes, charset);
          last_was_word = true;
          i = end + 2;
          continue;
        }
      }
    }
    char c = text[i++];
    if (c == ' ' || c == '\t' || c == '\r' || c == '\n') {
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
  std::string e = lower(trim(encoding));
  std::string bytes;
  if (e == "base64") bytes = b64_decode(body);
  else if (e == "quoted-printable") bytes = qp_decode(body, false);
  else bytes = body;
  return to_utf8(bytes, charset);
}

std::string mail_html_text(const std::string &html) {
  static const Regex drop(R"(<(script|style|head|title)\b[^>]*>.*?</\1\s*>)", true);
  static const Regex comments(R"(<!--.*?-->)");
  static const Regex blocks(R"(<\s*(br|/p|/div|/tr|/li|/h[1-6]|/table|p|div|tr|li|h[1-6])\b[^>]*>)", true);
  static const Regex cells(R"(<\s*/?t[dh]\b[^>]*>)", true);
  static const Regex tags(R"(<[^>]*>)");
  // the patterns span lines: work on the text with new lines kept as a mark the regexes do not care about
  std::string s = html;
  for (auto &c : s)
    if (c == '\r') c = ' ';
  std::string flat;
  flat.reserve(s.size());
  for (char c : s) flat += (c == '\n') ? ' ' : c;
  flat = comments.sub(" ", flat);
  flat = drop.sub(" ", flat);
  flat = blocks.sub("\n", flat);
  flat = cells.sub(" ", flat);
  flat = tags.sub("", flat);
  flat = html_unescape(flat);
  // the white space: runs of blanks to one, blank lines dropped
  std::string out, line;
  std::istringstream in(flat);
  while (std::getline(in, line)) {
    std::string t;
    bool sp = false;
    for (unsigned char c : line) {
      if (c == ' ' || c == '\t' || c == 0xA0) {
        sp = !t.empty();
      } else {
        if (sp) t += ' ';
        sp = false;
        t += (char)c;
      }
    }
    // a no-break space U+00A0 in UTF-8 is C2 A0: the A0 above left a lone C2
    std::string u;
    for (size_t i = 0; i < t.size(); ++i) {
      if ((unsigned char)t[i] == 0xC2 && (i + 1 == t.size() || (unsigned char)t[i + 1] == ' ')) continue;
      u += t[i];
    }
    u = trim(u);
    if (!u.empty()) out += u + "\n";
  }
  return out;
}

std::optional<double> mail_parse_date(const std::string &text_in) {
  std::string text = text_in;
  size_t paren = text.find('(');
  if (paren != std::string::npos) text = text.substr(0, paren);
  for (auto &c : text)
    if (c == ',' ) c = ' ';
  int day = 0, year = 0, hh = 0, mm = 0, ss = 0, mon = -1;
  std::string zone;
  std::istringstream in(text);
  std::vector<std::string> w;
  std::string tok;
  while (in >> tok) w.push_back(tok);
  size_t i = 0;
  if (w.empty()) return std::nullopt;
  if (w[0].find('-') != std::string::npos && w[0].size() >= 9 && std::isdigit((unsigned char)w[0][0])) {
    // INTERNALDATE: dd-Mon-yyyy hh:mm:ss +zzzz
    char mbuf[8] = {0};
    if (std::sscanf(w[0].c_str(), "%d-%3[A-Za-z]-%d", &day, mbuf, &year) != 3) return std::nullopt;
    mon = month_of(mbuf);
    i = 1;
  } else {
    if (!std::isdigit((unsigned char)w[0][0])) i = 1;   // the day name
    if (i + 2 >= w.size()) return std::nullopt;
    day = std::atoi(w[i].c_str());
    mon = month_of(w[i + 1]);
    year = std::atoi(w[i + 2].c_str());
    if (year < 50) year += 2000;
    else if (year < 1000) year += 1900;
    i += 3;
  }
  if (mon < 0 || day < 1 || day > 31 || year < 1970 || i >= w.size()) return std::nullopt;
  int n = std::sscanf(w[i].c_str(), "%d:%d:%d", &hh, &mm, &ss);
  if (n < 2) return std::nullopt;
  if (n == 2) ss = 0;
  if (i + 1 < w.size()) zone = w[i + 1];
  int offset = 0;   // minutes east of UTC
  if (!zone.empty() && (zone[0] == '+' || zone[0] == '-') && zone.size() >= 5) {
    int v = std::atoi(zone.substr(1, 4).c_str());
    offset = (v / 100) * 60 + v % 100;
    if (zone[0] == '-') offset = -offset;
  } else if (!zone.empty()) {
    static const std::map<std::string, int> zones = {{"ut", 0},     {"utc", 0},    {"gmt", 0},    {"z", 0},
                                                     {"est", -300}, {"edt", -240}, {"cst", -360}, {"cdt", -300},
                                                     {"mst", -420}, {"mdt", -360}, {"pst", -480}, {"pdt", -420}};
    auto it = zones.find(lower(zone));
    if (it != zones.end()) offset = it->second;
  }
  struct tm tm = {};
  tm.tm_year = year - 1900;
  tm.tm_mon = mon;
  tm.tm_mday = day;
  tm.tm_hour = hh;
  tm.tm_min = mm;
  tm.tm_sec = ss;
  time_t t = timegm(&tm);
  if (t == (time_t)-1) return std::nullopt;
  return (double)t - offset * 60.0;
}

MailMessage parse_mail(const std::string &raw) {
  MailMessage m;
  std::string header, body;
  split_message(raw, header, body);
  m.message_id = trim(mail_header(header, "Message-ID"));
  if (!m.message_id.empty() && m.message_id.front() == '<') m.message_id = m.message_id.substr(1);
  if (!m.message_id.empty() && m.message_id.back() == '>') m.message_id.pop_back();
  m.from = trim(mail_decode_words(mail_header(header, "From")));
  size_t lt = m.from.rfind('<'), gt = m.from.rfind('>');
  if (lt != std::string::npos && gt != std::string::npos && gt > lt) {
    m.from_addr = lower(trim(m.from.substr(lt + 1, gt - lt - 1)));
    m.from_name = trim(m.from.substr(0, lt));
    if (m.from_name.size() >= 2 && m.from_name.front() == '"' && m.from_name.back() == '"')
      m.from_name = m.from_name.substr(1, m.from_name.size() - 2);
  } else {
    m.from_addr = lower(m.from);
  }
  m.subject = trim(mail_decode_words(mail_header(header, "Subject")));
  m.date = mail_header(header, "Date");
  m.ts = mail_parse_date(m.date);
  m.list_id = trim(mail_header(header, "List-Id"));
  Texts t;
  walk(header, body, 0, t);
  if (!trim(t.plain).empty()) {
    std::string s;
    for (char c : t.plain)
      if (c != '\r') s += c;
    m.text = s;
  } else if (!t.html.empty()) {
    m.text = mail_html_text(t.html);
  }
  return m;
}

// ---- rules ----
std::vector<MailRule> mail_rules(const ojson &settings) {
  std::vector<MailRule> out;
  if (!settings.is_object() || !settings.contains("rules") || !settings["rules"].is_array()) return out;
  auto str = [](const ojson &o, const char *k) {
    return o.contains(k) && o[k].is_string() ? o[k].get<std::string>() : std::string();
  };
  auto flag = [](const ojson &o, const char *k, bool d) {
    if (!o.contains(k) || o[k].is_null()) return d;
    if (o[k].is_boolean()) return o[k].get<bool>();
    if (o[k].is_number()) return o[k].get<double>() != 0;
    return d;
  };
  int n = 0;
  for (auto &r : settings["rules"]) {
    ++n;
    if (!r.is_object()) continue;
    MailRule m;
    m.name = str(r, "name");
    if (m.name.empty()) m.name = "rule " + std::to_string(n);
    m.from = str(r, "from");
    m.subject = str(r, "subject");
    m.subject_regex = str(r, "subject_regex");
    m.list_id = str(r, "list_id");
    m.gmail_raw = str(r, "gmail_raw");
    m.mailbox = str(r, "mailbox");
    m.format = str(r, "format");
    if (!str(r, "kind").empty()) m.kind = str(r, "kind");
    m.publisher = str(r, "publisher");
    if (r.contains("senders") && r["senders"].is_array())
      for (auto &x : r["senders"])
        if (x.is_string() && !trim(x.get<std::string>()).empty()) m.senders.push_back(trim(x.get<std::string>()));
    if (r.contains("symbols") && r["symbols"].is_array())
      for (auto &s : r["symbols"])
        if (s.is_string()) m.symbols.push_back(s.get<std::string>());
    m.cashtags = flag(r, "cashtags", true);
    m.exchange_tickers = flag(r, "exchange_tickers", true);
    m.subject_tickers = flag(r, "subject_tickers", false);
    m.body_tickers = flag(r, "body_tickers", true);
    m.enabled = flag(r, "enabled", true);
    if (!m.enabled) continue;
    if (m.from.empty() && m.subject.empty() && m.subject_regex.empty() && m.list_id.empty() && m.gmail_raw.empty() &&
        m.senders.empty())
      continue;   // a rule with no test would take every message
    out.push_back(m);
  }
  return out;
}

bool mail_rule_matches(const MailRule &rule, const MailMessage &m) {
  if (!rule.from.empty() && !contains_ci(m.from, rule.from) && !contains_ci(m.from_addr, rule.from)) return false;
  if (!rule.subject.empty() && !contains_ci(m.subject, rule.subject)) return false;
  if (!rule.list_id.empty() && !contains_ci(m.list_id, rule.list_id)) return false;
  if (!rule.senders.empty()) {
    bool any = false;
    for (auto &x : rule.senders) {
      if (lower(x).compare(0, 8, "list-id:") == 0) any = any || contains_ci(m.list_id, trim(x.substr(8)));
      else any = any || contains_ci(m.from, x) || contains_ci(m.from_addr, x);
    }
    if (!any) return false;
  }
  if (!rule.subject_regex.empty()) {
    try {
      Regex re(rule.subject_regex, true);
      if (!re.search(m.subject)) return false;
    } catch (...) {
      return false;
    }
  }
  return true;
}

std::string mail_search_criteria(const MailRule &rule, double since) {
  time_t t = (time_t)since;
  struct tm tm;
  gmtime_r(&t, &tm);
  static const char *mon[12] = {"Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
  char buf[32];
  std::snprintf(buf, sizeof buf, "SINCE %d-%s-%d", tm.tm_mday, mon[tm.tm_mon], tm.tm_year + 1900);
  std::string c = buf;
  if (!rule.gmail_raw.empty()) {
    if (!is_list_ok(rule.gmail_raw)) return "";
    return c + " X-GM-RAW \"" + rule.gmail_raw + "\"";
  }
  for (auto &p : {std::make_pair("FROM", rule.from), std::make_pair("SUBJECT", rule.subject)}) {
    if (p.second.empty()) continue;
    if (!is_list_ok(p.second)) return "";
    c += std::string(" ") + p.first + " \"" + p.second + "\"";
  }
  if (!rule.senders.empty()) {
    // OR a (OR b (OR c d)): IMAP's OR takes two keys
    std::vector<std::string> keys;
    for (auto &x : rule.senders) {
      bool lid = lower(x).compare(0, 8, "list-id:") == 0;
      std::string v = lid ? trim(x.substr(8)) : x;
      if (!is_list_ok(v)) return "";
      keys.push_back(lid ? "HEADER List-Id \"" + v + "\"" : "FROM \"" + v + "\"");
    }
    std::string tree = keys.back();
    for (size_t i = keys.size() - 1; i-- > 0;) tree = "OR " + keys[i] + " " + (i + 2 == keys.size() ? tree : "(" + tree + ")");
    c += " " + (keys.size() > 1 ? "(" + tree + ")" : tree);
  }
  return c;
}

std::vector<std::string> mail_cashtags(const std::string &text) {
  static const Regex re(R"((?<![A-Za-z0-9$])\$([A-Z]{1,5}(?:\.[A-Z])?)(?![A-Za-z0-9]))");
  std::vector<std::string> out;
  for (auto &g : re.finditer(text))
    if (std::find(out.begin(), out.end(), g[1]) == out.end()) out.push_back(g[1]);
  return out;
}

// ---- the spool ----
MailSpool::MailSpool(const std::string &news_root, int keep) : dir(news_root + "/email"), keep_days(keep) {
  std::ifstream f(dir + "/seen.json", std::ios::binary);
  if (!f) return;
  std::stringstream ss;
  ss << f.rdbuf();
  try {
    ojson doc = ojson::parse(ss.str());
    if (doc.is_object() && doc.contains("seen") && doc["seen"].is_object())
      for (auto it = doc["seen"].begin(); it != doc["seen"].end(); ++it)
        if (it.value().is_object() && it.value().contains("ts") && it.value()["ts"].is_number())
          seen_[it.key()] = Seen{it.value()["ts"].get<double>(), it.value().value("item", ojson())};
  } catch (...) {
  }
}

bool MailSpool::seen(const std::string &key) const { return seen_.count(key) > 0; }

const ojson &MailSpool::item(const std::string &key) const {
  static const ojson none;
  auto it = seen_.find(key);
  return it == seen_.end() ? none : it->second.item;
}

void MailSpool::mark(const std::string &key, double ts, const ojson &item) {
  seen_[key] = Seen{ts, item};
  dirty_ = true;
}

void MailSpool::save() {
  double cut = utc_now() - keep_days * 86400.0;
  for (auto it = seen_.begin(); it != seen_.end();) {
    if (it->second.ts < cut) {
      it = seen_.erase(it);
      dirty_ = true;
    } else {
      ++it;
    }
  }
  if (!dirty_) return;
  mkdirs(dir);
  ojson doc = ojson::object();
  doc["seen"] = ojson::object();
  for (auto &kv : seen_) {
    ojson e = ojson::object();
    e["ts"] = kv.second.ts;
    e["item"] = kv.second.item;
    doc["seen"][kv.first] = e;
  }
  if (write_atomic(dir + "/seen.json", doc.dump(1))) dirty_ = false;
}

std::string MailSpool::spool(const std::string &key, const std::string &raw, double ts) {
  std::string d = dir + "/spool/" + day_of(ts);
  mkdirs(d);
  std::string path = d + "/" + sha1_hex(key) + ".eml";
  struct stat st;
  if (::stat(path.c_str(), &st) == 0) return path;   // written once
  if (!write_atomic(path, raw)) return "";
  ::chmod(path.c_str(), 0640);
  return path;
}

int MailSpool::prune() {
  std::string sd = dir + "/spool";
  std::string cut = day_of(utc_now() - keep_days * 86400.0);
  DIR *d = ::opendir(sd.c_str());
  if (!d) return 0;
  std::vector<std::string> old;
  while (struct dirent *e = ::readdir(d)) {
    std::string n = e->d_name;
    if (n.size() == 10 && n[4] == '-' && n < cut) old.push_back(n);
  }
  ::closedir(d);
  for (auto &n : old) {
    std::string p = sd + "/" + n;
    if (DIR *dd = ::opendir(p.c_str())) {
      std::vector<std::string> files;
      while (struct dirent *e = ::readdir(dd))
        if (std::strcmp(e->d_name, ".") && std::strcmp(e->d_name, "..")) files.push_back(p + "/" + e->d_name);
      ::closedir(dd);
      for (auto &f : files) ::unlink(f.c_str());
    }
    ::rmdir(p.c_str());
  }
  return (int)old.size();
}

std::string MailSpool::key_of(const MailMessage &m, const std::string &raw) {
  return m.message_id.empty() ? "sha1:" + sha1_hex(raw) : m.message_id;
}

}  // namespace osan
