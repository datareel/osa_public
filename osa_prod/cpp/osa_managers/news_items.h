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

// news_items.h - the news item in C++ (port of python/osa_news/osa_news/items.py, rating.py, subject.py and the
// company names of facts.py): text cleaning (html.unescape, the white space rules), times (parse_time / iso /
// the US Eastern day), the item id, the catalyst tags, the six ratings, merge() and make_item(). Every item is an
// ordered JSON object whose keys come in Python's insertion order, written with dumps_item() the way
// json.dumps(item, separators=(',', ':'), ensure_ascii=False) writes it, so the store lines are byte for byte the
// Python ones.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#pragma once

#include <map>
#include <optional>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

namespace osan {

using ojson = nlohmann::ordered_json;

// ---- the clock (tests: set_fake_now, or OSA_NEWS_FAKE_NOW=<unix seconds> in the environment) ----
double utc_now();                       // Unix seconds (with microseconds)
void set_fake_now(double ts);           // 0 = the real clock again

// ---- times ----
// What an API gives as a time: nothing, text, a number (epoch seconds, or milliseconds when > 1e11), or an
// aware time (Unix seconds)
struct When {
  enum Kind { NONE, TEXT, NUMBER, TIME } kind = NONE;
  std::string text;
  double value = 0;
  static When none() { return When(); }
  static When of_text(const std::string &t) { When w; w.kind = TEXT; w.text = t; return w; }
  static When of_number(double v) { When w; w.kind = NUMBER; w.value = v; return w; }
  static When at(double ts) { When w; w.kind = TIME; w.value = ts; return w; }
  static When from_json(const ojson &v);   // string -> TEXT, number -> NUMBER, anything else -> NONE
};
std::string iso(double ts);                                    // 'YYYY-MM-DDTHH:MM:SSZ' (UTC, seconds floored)
std::string utc_strftime(double ts, const char *fmt);          // ts.strftime(fmt) of the UTC time
std::optional<double> parse_iso(const std::string &text);      // items.parse_iso
std::optional<double> parse_time(const When &w, bool eastern_if_naive = true);   // items.parse_time
std::string et_day(double ts);                                 // the US Eastern day 'YYYY-MM-DD'

// ---- text ----
std::string html_unescape(const std::string &s);               // Python html.unescape, exactly
std::string clean_text(const std::string &text, size_t limit = 0);   // limit in characters (code points)
std::string normalize_title(const std::string &title);
std::string item_id(const std::string &title, double ts);
std::vector<std::string> tag(const std::string &text);
std::vector<std::string> clean_symbols(const std::vector<std::string> &symbols);
bool symbol_ok(const std::string &s);                          // SYMBOL_RE
std::string py_title(const std::string &s);                    // str.title()
bool py_islower(const std::string &s);                         // str.islower()
std::string py_lower(const std::string &s);                    // str.lower()
std::string py_upper(const std::string &s);                    // str.upper()
std::string py_strip(const std::string &s);                    // str.strip() (Unicode white space)
size_t py_len(const std::string &utf8);                        // len() of the str (code points)

// ---- items ----
// items.make_item: nullopt when it has no title, no readable time or no symbol. tags: nullptr = tag() of the
// title and summary. fetched: Unix time (0 = utc_now()). extra: an object, or nullptr
std::optional<ojson> make_item(const std::string &api, const std::string &title, const When &when,
                               const std::vector<std::string> &symbols, const std::string &url = "",
                               const std::string &summary = "", const std::string &publisher = "",
                               const std::string &kind = "news", const std::vector<std::string> *tags = nullptr,
                               double fetched = 0, const ojson *extra = nullptr);
void rate_apply(ojson &item);                                  // rating.apply (in place)
std::vector<std::string> rating_sentences(const std::string &text);   // rating.sentences
std::pair<ojson, bool> merge(const ojson &old, const ojson &nw);   // items.merge
std::string dumps_item(const ojson &item);                     // json.dumps(separators=(',',':'), ensure_ascii=False)
std::string dumps_compact(const ojson &doc);                   // json.dumps(separators=(',',':')) (ensure_ascii True)

// ---- PCRE2 regex with Python re semantics for the patterns the news stack uses ----
class Regex {
 public:
  Regex() = default;
  Regex(const std::string &pattern, bool ignore_case = false);
  ~Regex();
  Regex(const Regex &) = delete;
  Regex &operator=(const Regex &) = delete;
  Regex(Regex &&o) noexcept;
  Regex &operator=(Regex &&o) noexcept;
  bool search(const std::string &s) const;
  bool match(const std::string &s) const;                      // anchored at the start (re.match)
  // every match: its groups (0 = the whole match); "" for a group that did not take part
  std::vector<std::vector<std::string>> finditer(const std::string &s) const;
  std::optional<std::vector<std::string>> search_groups(const std::string &s) const;
  std::optional<std::vector<std::string>> match_groups(const std::string &s) const;
  int group_index(const std::string &name) const;              // a named group's number (-1 = none)
  std::string sub(const std::string &repl, const std::string &s) const;   // re.sub with a plain replacement
  size_t count(const std::string &s) const;                    // len(findall)
 private:
  void *code_ = nullptr;
  bool fold_ = false;           // ignore case: the text is matched in Python's case fold (re_fold)
};
// The text as Python's re.IGNORECASE compares it: each character's simple lower case, or the ASCII letter of its
// re._casefix class ('\u0131' -> 'i', '\u017f' -> 's'); one character for one
std::string re_fold(const std::string &s);
std::string re_escape(const std::string &s);                   // re.escape

// ---- subjects (subject.py) and the company names (facts.py Facts.company) ----
class Companies {
 public:
  explicit Companies(const std::string &data_dir = "");
  std::string company(const std::string &symbol);             // the screener tables / SIP candidates, else SEC
 private:
  void load();
  std::string data_;
  double loaded_ = -1e18;
  std::string sig_;
  std::map<std::string, std::string> names_;
  bool sec_loaded_ = false;
  std::map<std::string, std::string> sec_;
};
ojson subjects(const ojson &item, Companies &companies);      // a JSON list of the subject symbols
std::string rating_head(const ojson &item);                    // rating.head_of
bool rating_long_head(const ojson &item);                      // rating.long_head
// rating.rate_for, the rating only: the item's rating for one of its symbols (a roundup's strong rating that its
// matched sentence gives another company is up_little / down_little for this one)
std::string rate_for_rating(const ojson &item, const std::string &symbol, const std::string &company = "");
// rating.rate_for: the rating, its rule and its confidence (the item's rating_conf, or at most 0.3 when demoted)
struct RateFor {
  std::string rating, rule;
  ojson conf;
};
RateFor rate_for(const ojson &item, const std::string &symbol, const std::string &company = "");
void set_symbol_ratings(ojson &item, Companies &companies);   // rating.set_symbol_ratings (in place)
std::vector<std::string> rating_rule_hits(const std::string &text);   // phrases.rule_hits
std::string company_name_words(const std::string &company);       // subject.name_words

}  // namespace osan
