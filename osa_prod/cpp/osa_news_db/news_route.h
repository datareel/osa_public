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

// ----------------------------------------------------------- //
// news_route.h: the router and the story rules of the news object
// database's two branches (docs/design/osa_news_branches.md).
//
// Fixed, versioned rules, no model. Every item is routed once, when it
// is first read; it records the rule that placed it
// ("router:1:<rule>"). A changed rule set gets a new version number,
// and the days it routes record it, so a backfill under the new rules
// is told apart from the old ones.
//
//   router:1
//     world:macro      no subject ticker, and the title names a macro
//                      topic (central banks, data releases, tariffs,
//                      sanctions, conflicts, disasters, energy, credit,
//                      elections)
//     world:market     no subject ticker, and the title is about the
//                      whole market (stocks / Wall Street / S&P / Dow /
//                      Nasdaq ...) with only index tickers or 4+ tickers
//     market:company   a subject ticker: company news (a macro word in a
//                      company headline stays with the company)
//     market:mention   tickers named, none the subject, not world
//   story:1 (market)   same symbol; joins a story whose last item is at
//                      most 6 h earlier and shares 2+ key words (or a
//                      Jaccard of 0.2+), or at most 30 min earlier (a
//                      burst); else a new story. An item whose key words
//                      match two active stories of the symbol joins the
//                      older (the first development) and records the
//                      merge (merged_from / merged_into); a burst alone
//                      never merges.
//                      A new story follows (Link "follows") the symbol's
//                      story of the day before when its last item is at
//                      most 24 h earlier and they share 2+ key words.
//   world:1            the same with the category in place of the symbol
//                      and a 12 h window (no burst rule)
//   impact:1           high: policy / data / conflict / credit with 3+
//                      sources or a strong rating; medium: any 2+
//                      sources; low otherwise
// Header only.
// ----------------------------------------------------------- //
#ifndef OSA_NEWS_ROUTE_H
#define OSA_NEWS_ROUTE_H

#include <algorithm>
#include <cctype>
#include <set>
#include <string>
#include <vector>

namespace newsdb {

const char *const ROUTER_VERSION = "router:1";
const char *const STORY_RULES = "story:1";
const char *const WORLD_RULES = "world:1";
const char *const IMPACT_RULES = "impact:1";

inline std::string lower(std::string s) {
  for(auto &c : s) c = (char)std::tolower((unsigned char)c);
  return s;
}

// The words of a title, lower case (letters, digits, '&', '%', '.')
inline std::vector<std::string> words_of(const std::string &title) {
  std::vector<std::string> out;
  std::string w;
  for(char ch : title) {
    unsigned char c = (unsigned char)ch;
    if(std::isalnum(c) || c == '&' || c == '%' || c == '.') w += (char)std::tolower(c);
    else { if(!w.empty()) out.push_back(w); w.clear(); }
  }
  if(!w.empty()) out.push_back(w);
  for(auto &x : out) while(!x.empty() && x.back() == '.') x.pop_back();
  return out;
}

inline bool has_word(const std::vector<std::string> &ws, const std::string &w) {
  return std::find(ws.begin(), ws.end(), w) != ws.end();
}

inline bool has_phrase(const std::vector<std::string> &ws, const std::vector<std::string> &p) {
  if(p.empty() || ws.size() < p.size()) return false;
  for(size_t i = 0; i + p.size() <= ws.size(); i++) {
    bool ok = true;
    for(size_t k = 0; k < p.size() && ok; k++) ok = ws[i + k] == p[k];
    if(ok) return true;
  }
  return false;
}

struct Topic { const char *category; std::vector<std::vector<std::string>> phrases; };

// router:1's macro topics, in order (the first category that matches)
inline const std::vector<Topic> &macro_topics() {
  static const std::vector<Topic> t = {
    {"policy", {{"fed"}, {"fomc"}, {"powell"}, {"rate", "cut"}, {"rate", "hike"}, {"rate", "cuts"}, {"rate", "hikes"},
                {"interest", "rates"}, {"central", "bank"}, {"ecb"}, {"boj"}, {"bank", "of", "england"},
                {"federal", "reserve"}, {"treasury", "yields"}, {"bond", "yields"}, {"10", "year", "yield"}}},
    {"data", {{"cpi"}, {"inflation"}, {"jobs", "report"}, {"payrolls"}, {"nonfarm"}, {"unemployment"}, {"jobless", "claims"},
              {"gdp"}, {"pmi"}, {"retail", "sales"}, {"ppi"}, {"consumer", "sentiment"}, {"consumer", "confidence"},
              {"housing", "starts"}, {"productivity"}}},
    {"trade", {{"tariff"}, {"tariffs"}, {"trade", "war"}, {"trade", "deal"}, {"sanctions"}, {"export", "controls"},
               {"embargo"}}},
    {"conflict", {{"war"}, {"missile"}, {"invasion"}, {"ceasefire"}, {"airstrike"}, {"airstrikes"}, {"military"},
                  {"troops"}, {"attack"}}},
    {"disaster", {{"earthquake"}, {"hurricane"}, {"wildfire"}, {"flood"}, {"floods"}, {"pandemic"}, {"outbreak"},
                  {"tsunami"}}},
    {"energy", {{"opec"}, {"oil", "prices"}, {"crude"}, {"brent"}, {"natural", "gas"}, {"oil", "supply"}}},
    {"credit", {{"bank", "failure"}, {"bank", "run"}, {"debt", "ceiling"}, {"default"}, {"credit", "crunch"},
                {"sovereign"}}},
    {"politics", {{"election"}, {"midterm"}, {"midterms"}, {"shutdown"}, {"congress"}, {"senate"}, {"white", "house"},
                  {"impeachment"}}},
  };
  return t;
}

// The whole-market words (world:market)
inline bool market_wide(const std::vector<std::string> &ws) {
  static const std::vector<std::vector<std::string>> p = {
    {"stocks"}, {"wall", "street"}, {"s&p"}, {"s&p", "500"}, {"dow"}, {"nasdaq"}, {"stock", "market"}, {"markets"},
    {"equities"}, {"futures"}, {"vix"}, {"market", "summary"}, {"sell", "off"}, {"selloff"}, {"rally"}};
  for(auto &x : p) if(has_phrase(ws, x)) return true;
  return false;
}

// Index and market-wide instruments: an item naming only these is not company news
inline bool index_ticker(const std::string &t) {
  static const std::set<std::string> s = {"SPY", "QQQ", "DIA", "IWM", "VOO", "VTI", "IVV", "VIX", "^VIX", "UVXY", "VXX",
    "TLT", "IEF", "SHY", "GLD", "SLV", "USO", "UNG", "UUP", "FXE", "BTC", "ETH", "IBIT", "XLE", "XLF", "XLK", "XLV",
    "XLI", "XLY", "XLP", "XLU", "XLB", "XLRE", "XLC", "SMH", "TQQQ", "SQQQ", "SPXL", "SPXS", "SOXL", "SOXS"};
  return s.count(t) > 0;
}

struct Route {
  std::string branch;                   // market / world
  std::string rule;                     // router:1:<rule>
  std::string category;                 // world: the topic category
};

inline std::string macro_category(const std::vector<std::string> &ws) {
  for(auto &t : macro_topics())
    for(auto &p : t.phrases) if(has_phrase(ws, p)) return t.category;
  return "";
}

// router:1
inline Route route_item(const std::string &title, const std::vector<std::string> &symbols,
                        const std::vector<std::string> &subjects) {
  std::vector<std::string> ws = words_of(title);
  bool company_subject = false;
  for(auto &s : subjects) if(!index_ticker(s)) company_subject = true;
  std::string cat = macro_category(ws);
  Route r;
  if(!company_subject) {
    if(!cat.empty()) { r.branch = "world"; r.rule = std::string(ROUTER_VERSION) + ":world:macro"; r.category = cat; return r; }
    bool only_index = !symbols.empty();
    for(auto &s : symbols) if(!index_ticker(s)) only_index = false;
    if(market_wide(ws) && (only_index || symbols.size() >= 4)) {
      r.branch = "world"; r.rule = std::string(ROUTER_VERSION) + ":world:market"; r.category = "markets"; return r;
    }
  }
  r.branch = "market";
  r.rule = std::string(ROUTER_VERSION) + (company_subject ? ":market:company" : ":market:mention");
  return r;
}

// The story key words of a title: content words of 4+ letters, not a stopword, not one of the item's tickers
inline std::vector<std::string> key_words_of(const std::string &title, const std::vector<std::string> &tickers) {
  static const std::set<std::string> stop = {
    "with", "from", "that", "this", "than", "into", "over", "after", "before", "about", "their", "they", "have", "has",
    "will", "would", "could", "should", "what", "when", "where", "which", "while", "your", "says", "said", "here",
    "there", "these", "those", "were", "been", "being", "more", "most", "less", "just", "also", "amid", "inc.", "corp",
    "inc", "corporation", "company", "shares", "stock", "stocks", "today", "week", "year", "years", "news", "update",
    "announces", "announced", "reports", "report", "quarter", "first", "third", "second", "fourth", "results",
    "price", "target", "according", "investors", "share", "trading", "market", "markets", "following", "ahead",
    "does", "why", "how", "now", "new", "top", "best", "could", "might", "nasdaq", "nyse"};
  std::set<std::string> tick;
  for(auto &t : tickers) tick.insert(lower(t));
  std::vector<std::string> out;
  for(auto &w : words_of(title)) {
    if(w.size() < 4 || stop.count(w) || tick.count(w)) continue;
    bool digits = std::all_of(w.begin(), w.end(), [](char c) { return std::isdigit((unsigned char)c) || c == '.' || c == '%'; });
    if(digits) continue;
    if(std::find(out.begin(), out.end(), w) == out.end()) out.push_back(w);
    if(out.size() >= 12) break;
  }
  std::sort(out.begin(), out.end());
  return out;
}

inline size_t shared_words(const std::vector<std::string> &a, const std::vector<std::string> &b) {
  size_t n = 0;
  for(auto &w : a) if(std::binary_search(b.begin(), b.end(), w)) n++;
  return n;
}

inline bool words_match(const std::vector<std::string> &a, const std::vector<std::string> &b) {
  size_t s = shared_words(a, b);
  if(s >= 2) return true;
  size_t u = a.size() + b.size() - s;
  return u && (double)s / (double)u >= 0.2;
}

const int64_t STORY_WINDOW_US = 6LL * 3600 * 1000000, STORY_BURST_US = 30LL * 60 * 1000000;
const int64_t WORLD_WINDOW_US = 12LL * 3600 * 1000000, FOLLOW_WINDOW_US = 24LL * 3600 * 1000000;

// The regions and entities a world title names (fixed lists)
struct Named { const char *kind; const char *name; std::vector<std::string> phrase; };
inline const std::vector<Named> &named_entities() {
  static const std::vector<Named> n = {
    {"central_bank", "Federal Reserve", {"fed"}}, {"central_bank", "Federal Reserve", {"federal", "reserve"}},
    {"central_bank", "Federal Reserve", {"fomc"}}, {"central_bank", "Federal Reserve", {"powell"}},
    {"central_bank", "ECB", {"ecb"}}, {"central_bank", "Bank of Japan", {"boj"}},
    {"central_bank", "Bank of England", {"bank", "of", "england"}},
    {"country", "United States", {"u.s"}}, {"country", "United States", {"america"}},
    {"country", "China", {"china"}}, {"country", "China", {"chinese"}}, {"country", "Japan", {"japan"}},
    {"country", "European Union", {"eu"}}, {"country", "European Union", {"europe"}}, {"country", "United Kingdom", {"uk"}},
    {"country", "United Kingdom", {"britain"}}, {"country", "Russia", {"russia"}}, {"country", "Ukraine", {"ukraine"}},
    {"country", "Israel", {"israel"}}, {"country", "Iran", {"iran"}}, {"country", "India", {"india"}},
    {"country", "Mexico", {"mexico"}}, {"country", "Canada", {"canada"}}, {"country", "Taiwan", {"taiwan"}},
    {"country", "Germany", {"germany"}}, {"country", "Saudi Arabia", {"saudi"}},
    {"commodity", "Oil", {"oil"}}, {"commodity", "Oil", {"crude"}}, {"commodity", "Gold", {"gold"}},
    {"commodity", "Natural gas", {"natural", "gas"}}, {"commodity", "Copper", {"copper"}},
    {"currency", "US dollar", {"dollar"}}, {"currency", "Yen", {"yen"}}, {"currency", "Euro", {"euro"}},
    {"currency", "Bitcoin", {"bitcoin"}}, {"index", "S&P 500", {"s&p"}}, {"index", "Dow", {"dow"}},
    {"index", "Nasdaq", {"nasdaq"}}, {"index", "VIX", {"vix"}},
  };
  return n;
}

inline std::vector<std::string> regions_of(const std::string &title) {
  std::vector<std::string> ws = words_of(title), out;
  for(auto &n : named_entities())
    if(std::string(n.kind) == "country" && has_phrase(ws, n.phrase) &&
       std::find(out.begin(), out.end(), n.name) == out.end()) out.push_back(n.name);
  return out;
}

// impact:1
inline std::string impact_of(const std::string &category, size_t sources, const std::string &best_rating,
                             std::string &why) {
  bool strong = best_rating == "explode" || best_rating == "up_lot" || best_rating == "down_lot" || best_rating == "dumped";
  bool big = category == "policy" || category == "data" || category == "conflict" || category == "credit";
  if(big && (sources >= 3 || strong)) { why = big && sources >= 3 ? "big topic, 3+ sources" : "big topic, strong rating"; return "high"; }
  if(sources >= 2) { why = "2+ sources"; return "medium"; }
  why = "one source";
  return "low";
}

// The instruments a world event's market reaction watches
inline const std::vector<std::string> &reaction_instruments() {
  static const std::vector<std::string> v = {"SPY", "QQQ", "IWM", "XLE", "XLF", "XLK", "VIXY", "TLT", "USO", "GLD", "UUP",
                                             "IBIT"};
  return v;
}

// A bar-store reference: osa_market:<SYMBOL>:<timeframe>:<from_us>:<to_us>
inline std::string bar_ref(const std::string &symbol, const std::string &tf, int64_t from_us, int64_t to_us) {
  return "osa_market:" + symbol + ":" + tf + ":" + std::to_string(from_us) + ":" + std::to_string(to_us);
}

const int RATING_RANK_MAX = 6;
inline int rating_strength(const std::string &r) {
  if(r == "explode" || r == "dumped") return 3;
  if(r == "up_lot" || r == "down_lot") return 2;
  if(r == "up_little" || r == "down_little") return 1;
  return 0;
}

} // namespace newsdb

#endif
