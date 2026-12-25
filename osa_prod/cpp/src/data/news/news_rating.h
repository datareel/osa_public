// SPDX-License-Identifier: GPL-3.0-or-later
// news_rating.h: the rating of a news item (explode, up_lot, up_little, down_little, down_lot, dumped) with its
// rule and confidence, and the catalyst tags. The rules are the old OSA's rule table (news_rules_table.h, from
// the old OSA cpp/osa_managers/news_tables.h): the first rule that matches the title + summary rates the item; the
// move rules (plunge, surge) count only in a sentence with no longer time frame; a halt is rated by its reason code.
// Regexes are PCRE2 with Python's \w / \b (letters, numbers and _) and case folding, as the old OSA does.
// A280: the per-symbol ratings (symbol_ratings) as the old OSA's rate_for, by ticker only (the old OSA's company-name
// tables are not ported); subjects are not written ("subjects": [], read through about_by_text, A257).
#ifndef OSA_NEWS_RATING_H
#define OSA_NEWS_RATING_H

#include <string>
#include <vector>

#include "news_item.h"

namespace osa::news {

void rate(Item &i);                                       // rating, rating_rule, rating_conf, symbol_ratings in place
void rate_rule(Item &i);                                  // rating, rating_rule, rating_conf only
// A280 (the old OSA rating.rate_for): the item's rating for one of its symbols. A strong rating (explode, up_lot, down_lot,
// dumped) of an item with 2+ symbols (not a filing or halt) stands for a symbol only when a sentence where the rule
// matches names its ticker; otherwise up_little / down_little, rule "<rule> (about another company)", conf <= 0.3
struct SymbolRating {
  std::string rating, rule;
  double conf = 0;
};
SymbolRating rate_for(const Item &i, const std::string &symbol);
void set_symbol_ratings(Item &i);                         // symbol_ratings: {symbol: rating} where it differs, else none
bool ticker_in(const std::string &symbol, const std::string &text);   // the old OSA rating.ticker_in
std::vector<std::string> tag_text(const std::string &text);   // the catalyst tags found in a text
std::vector<std::string> sentences(const std::string &text);   // rating.sentences

// A compiled PCRE2 pattern with Python's re semantics for the news patterns
class Regex {
public:
  explicit Regex(const std::string &pattern, bool ignore_case = true);
  ~Regex();
  Regex(const Regex &) = delete;
  Regex &operator=(const Regex &) = delete;
  bool search(const std::string &s) const;
  size_t count(const std::string &s) const;   // len(re.findall)
  bool ok() const { return code_ != nullptr; }

private:
  void *code_ = nullptr;
};

}  // namespace osa::news

#endif
