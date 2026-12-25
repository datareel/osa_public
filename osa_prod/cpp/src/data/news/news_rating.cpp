// SPDX-License-Identifier: GPL-3.0-or-later
#define PCRE2_CODE_UNIT_WIDTH 8
#include "news_rating.h"

#include <pcre2.h>

#include <algorithm>
#include <cctype>
#include <map>
#include <memory>
#include <mutex>

namespace osa::news {

namespace {
struct RuleDef {
  const char *rating, *name, *pattern;
  double conf;
};
struct TagDef {
  const char *name, *pattern;
};
struct HaltDef {
  const char *code, *rating, *name;
  double conf;
};
#include "news_rules_table.h"

// Python's str patterns: \w is a letter, a number or _, so \w and \b are written as that class (PCRE2's UCP \w
// also takes combining marks and connector punctuation, which Python does not)
std::string python_pattern(const std::string &p) {
  static const std::string W = "\\p{L}\\p{N}_";
  std::string out;
  bool in_class = false;
  for(size_t i = 0; i < p.size(); ++i) {
    char c = p[i];
    if(c == '\\' && i + 1 < p.size()) {
      char e = p[++i];
      if(!in_class && e == 'b') out += "(?:(?<=[" + W + "])(?![" + W + "])|(?<![" + W + "])(?=[" + W + "]))";
      else if(!in_class && e == 'B') out += "(?:(?<=[" + W + "])(?=[" + W + "])|(?<![" + W + "])(?![" + W + "]))";
      else if(e == 'w') out += in_class ? W : "[" + W + "]";
      else if(e == 'W' && !in_class) out += "[^" + W + "]";
      else if(e == 'b' && in_class) out += "\\x08";
      else {
        out.push_back('\\');
        out.push_back(e);
      }
      continue;
    }
    if(!in_class && c == '[') {
      in_class = true;
      out.push_back(c);
      if(i + 1 < p.size() && p[i + 1] == '^') out.push_back(p[++i]);
      if(i + 1 < p.size() && p[i + 1] == ']') out.push_back(p[++i]);
      continue;
    }
    if(in_class && c == ']') in_class = false;
    out.push_back(c);
  }
  return out;
}
}  // namespace

Regex::Regex(const std::string &pattern, bool ignore_case) {
  int err = 0;
  PCRE2_SIZE off = 0;
  std::string p = python_pattern(pattern);
  uint32_t opts = PCRE2_UTF | PCRE2_UCP | PCRE2_MATCH_INVALID_UTF | (ignore_case ? PCRE2_CASELESS : 0);
  code_ = pcre2_compile(reinterpret_cast<PCRE2_SPTR>(p.data()), p.size(), opts, &err, &off, nullptr);
  if(code_) pcre2_jit_compile(static_cast<pcre2_code *>(code_), PCRE2_JIT_COMPLETE);
}

Regex::~Regex() {
  if(code_) pcre2_code_free(static_cast<pcre2_code *>(code_));
}

bool Regex::search(const std::string &s) const {
  if(!code_) return false;
  auto *code = static_cast<pcre2_code *>(code_);
  pcre2_match_data *md = pcre2_match_data_create_from_pattern(code, nullptr);
  int rc = pcre2_match(code, reinterpret_cast<PCRE2_SPTR>(s.data()), s.size(), 0, 0, md, nullptr);
  pcre2_match_data_free(md);
  return rc >= 0;
}

size_t Regex::count(const std::string &s) const {
  if(!code_) return 0;
  auto *code = static_cast<pcre2_code *>(code_);
  pcre2_match_data *md = pcre2_match_data_create_from_pattern(code, nullptr);
  size_t n = 0, start = 0;
  while(start <= s.size()) {
    int rc = pcre2_match(code, reinterpret_cast<PCRE2_SPTR>(s.data()), s.size(), start, 0, md, nullptr);
    if(rc < 0) break;
    PCRE2_SIZE *ov = pcre2_get_ovector_pointer(md);
    n++;
    start = ov[1] > ov[0] ? ov[1] : ov[0] + 1;
    while(start < s.size() && (static_cast<unsigned char>(s[start]) & 0xC0) == 0x80) start++;   // a whole character
  }
  pcre2_match_data_free(md);
  return n;
}

namespace {
struct Compiled {
  struct R {
    std::string rating, name;
    std::unique_ptr<Regex> re;
    double conf;
  };
  std::vector<R> rules;
  std::vector<std::pair<std::string, std::unique_ptr<Regex>>> tags;
  std::unique_ptr<Regex> timeframe, today, clinical, trial_strong, good, bad;
};
const Compiled &compiled() {
  static const Compiled c = [] {
    Compiled x;
    for(const auto &r : RULES) x.rules.push_back({r.rating, r.name, std::make_unique<Regex>(r.pattern), r.conf});
    for(const auto &t : TAGS) x.tags.emplace_back(t.name, std::make_unique<Regex>(t.pattern));
    x.timeframe = std::make_unique<Regex>(TIMEFRAME);
    x.today = std::make_unique<Regex>(TODAY);
    x.clinical = std::make_unique<Regex>(CLINICAL);
    x.trial_strong = std::make_unique<Regex>(TRIAL_STRONG);
    x.good = std::make_unique<Regex>(GOOD);
    x.bad = std::make_unique<Regex>(BAD);
    return x;
  }();
  return c;
}
}  // namespace

std::vector<std::string> tag_text(const std::string &text) {
  std::vector<std::string> out;
  for(const auto &t : compiled().tags)
    if(t.second->search(text)) out.push_back(t.first);
  return out;
}

std::vector<std::string> sentences(const std::string &text) {
  static const std::string space = " \t\n\r\f\v", ends = ".!?;";
  std::vector<std::string> out;
  size_t start = 0, i = 0, n = text.size();
  while(i < n) {
    if(ends.find(text[i]) != std::string::npos && i + 1 < n && space.find(text[i + 1]) != std::string::npos) {
      out.push_back(text.substr(start, i + 1 - start));
      size_t j = i + 1;
      while(j < n && space.find(text[j]) != std::string::npos) ++j;
      start = i = j;
      continue;
    }
    ++i;
  }
  out.push_back(text.substr(start));
  return out;
}

namespace {
bool strong(const std::string &r) { return r == "explode" || r == "up_lot" || r == "down_lot" || r == "dumped"; }
bool long_head_of(const Item &i) {
  const Compiled &c = compiled();
  return c.timeframe->search(i.title + " . " + sentences(i.summary)[0]) && !c.today->search(i.title);
}
std::string re_escape(const std::string &s) {
  std::string o;
  for(char ch : s) {
    if(!std::isalnum(static_cast<unsigned char>(ch))) o += '\\';
    o += ch;
  }
  return o;
}
}  // namespace

bool ticker_in(const std::string &symbol, const std::string &text) {
  static std::map<std::string, std::unique_ptr<Regex>> cache;
  static std::mutex mu;
  std::lock_guard<std::mutex> g(mu);
  auto &re = cache[symbol];
  if(!re) {
    std::string u = symbol;
    for(auto &ch : u) ch = static_cast<char>(std::toupper(static_cast<unsigned char>(ch)));
    std::string s = re_escape(u);
    std::string pat = u.size() == 1 ? "\\(" + s + "\\)|\\b" + s + " stock\\b|\\b" + s + " shares\\b|:\\s*" + s + "\\)"
                                    : "(?<![A-Za-z0-9])" + s + "(?![A-Za-z0-9])";
    re = std::make_unique<Regex>(pat, false);
  }
  return re->search(text);
}

SymbolRating rate_for(const Item &i, const std::string &symbol) {
  SymbolRating out{i.rating, i.rating_rule, i.rating_conf};
  if(out.rating.empty()) {
    Item copy = i;
    rate(copy);
    out = {copy.rating, copy.rating_rule, copy.rating_conf};
  }
  if(!strong(out.rating) || i.kind == "filing" || i.kind == "halt" || i.symbols.size() <= 1) return out;
  const Compiled &c = compiled();
  const Regex *pattern = nullptr;
  for(const auto &r : c.rules)
    if(r.name == out.rule) {
      pattern = r.re.get();
      break;
    }
  if(!pattern) return out;
  bool move = out.rule == "plunge" || out.rule == "surge";
  bool long_head = long_head_of(i);
  for(const auto &s : sentences(i.title + " . " + i.summary)) {
    bool hit = move ? pattern->search(s) && !c.timeframe->search(s) && (!long_head || c.today->search(s)) : pattern->search(s);
    if(hit && ticker_in(symbol, s)) return out;
  }
  out.rating = out.rating == "explode" || out.rating == "up_lot" ? "up_little" : "down_little";
  out.rule += " (about another company)";
  out.conf = std::min(0.3, out.conf);
  return out;
}

void set_symbol_ratings(Item &i) {
  OJ m = OJ::object();
  if(strong(i.rating) && i.kind != "filing" && i.kind != "halt" && i.symbols.size() > 1)
    for(const auto &sym : i.symbols) {
      std::string mine = rate_for(i, sym).rating;
      if(mine != i.rating) m[sym] = mine;
    }
  i.symbol_ratings = m.empty() ? OJ() : m;
}

void rate(Item &i) {
  rate_rule(i);
  set_symbol_ratings(i);
}

void rate_rule(Item &i) {
  const Compiled &c = compiled();
  if(i.kind == "halt") {
    std::string code = i.extra.is_object() && i.extra.contains("reason") && i.extra["reason"].is_string()
                           ? upper(i.extra["reason"].get<std::string>())
                           : "";
    for(const auto &h : HALT_RULES)
      if(code == h.code) {
        i.rating = h.rating;
        i.rating_rule = h.name;
        i.rating_conf = h.conf;
        return;
      }
    i.rating = "up_little";
    i.rating_rule = "halt " + (code.empty() ? std::string("?") : code) + ": direction unknown";
    i.rating_conf = 0.2;
    return;
  }
  std::string text = i.title + " . " + i.summary;
  std::string head = i.title + " . " + sentences(i.summary)[0];
  bool long_head = c.timeframe->search(head) && !c.today->search(i.title);
  for(const auto &r : c.rules) {
    if(!r.re->search(text)) continue;
    bool ok = true;
    if(r.name == "plunge" || r.name == "surge") {
      ok = false;
      for(const auto &s : sentences(text))
        if(r.re->search(s) && !c.timeframe->search(s) && (!long_head || c.today->search(s))) ok = true;
    } else if(r.name == "trial failure") {
      ok = c.trial_strong->search(text) || c.clinical->search(text);
    }
    if(!ok) continue;
    i.rating = r.rating;
    i.rating_rule = r.name;
    i.rating_conf = r.conf;
    return;
  }
  size_t good = c.good->count(text), bad = c.bad->count(text);
  if(bad > good) {
    i.rating = "down_little";
    i.rating_rule = "bad words";
    i.rating_conf = 0.3;
  } else {
    i.rating = "up_little";
    i.rating_rule = good ? "good words" : "no rule (neutral)";
    i.rating_conf = good ? 0.2 : 0.1;
  }
}

}  // namespace osa::news
