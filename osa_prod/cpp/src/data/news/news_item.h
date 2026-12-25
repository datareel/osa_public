// SPDX-License-Identifier: GPL-3.0-or-later
// news_item.h: one news item of the osa_prod news service and its line format. The line is the old OSA's store line, byte
// for byte (the old OSA cpp/osa_managers/news_items.cpp make_item / dumps_item): OOA and OTT read these lines today, so
// the same id, the same keys in the same order, compact JSON with UTF-8 kept (json.dumps(separators=(',', ':'),
// ensure_ascii=False)):
//   id, symbols, time, title, summary, url, publisher, publishers, api, apis, kind, tags, fetched, [extra],
//   rating, rating_rule, rating_conf, subjects, [symbol_ratings]
// The id is the old OSA's: the first 8 bytes (hex) of SHA-1("<normalized title>|<US Eastern day of the time>"), so the
// same headline from two sources on one day is one item (docs/news_service.md "dedupe").
#ifndef OSA_NEWS_ITEM_H
#define OSA_NEWS_ITEM_H

#include <optional>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"
#include "types.h"

namespace osa::news {

using OJ = nlohmann::ordered_json;

// What a source gives as a time: nothing, text (ISO, RFC 822, "12/11/2026 09:35:10", "Dec 11, 2026"), a number
// (epoch seconds, or milliseconds when over 1e11) or a time already known (UTC seconds)
struct When {
  enum Kind { None, Text, Number, Time } kind = None;
  std::string text;
  double value = 0;
  static When of_text(const std::string &t) { return When{Text, t, 0}; }
  static When of_number(double v) { return When{Number, "", v}; }
  static When at(Ts t) { return When{Time, "", static_cast<double>(t)}; }
  static When from_json(const OJ &v);
};
// The UTC time of a When (a time with no zone is US Eastern, as in the old OSA); nullopt when not a time
std::optional<Ts> parse_when(const When &w);

struct Item {
  std::string id;
  std::vector<std::string> symbols;
  Ts time = 0;
  std::string title, summary, url, publisher;
  std::vector<std::string> publishers;
  std::string api;
  std::vector<std::string> apis;
  std::string kind = "news";
  std::vector<std::string> tags;
  Ts fetched = 0;
  OJ extra;                       // null: no "extra" key
  std::string rating, rating_rule;
  double rating_conf = 0;
  OJ subjects = OJ::array();
  OJ symbol_ratings;              // null: no "symbol_ratings" key
  // the time texts as read from a line (a line written by the old OSA keeps its own text when written again)
  std::string time_text, fetched_text;
  // the source's own article id (a JSON API "id", an RSS guid, an EDGAR accession), "" when it has none. Not
  // in the line (the old OSA's format has no such field): the store keeps it in the day's .sid file
  std::string source_id;
};

// the old OSA's make_item: the title cleaned (tags out, entities decoded, white space joined, 400 characters at most),
// the summary (600), the symbols cleaned (upper case, "/" -> ".", ^[A-Z][A-Z0-9.-]{0,9}$, no repeats), the kind
// one of news|filing|press_release|analyst|halt, the tags (tags == nullptr: found in the title and summary), then
// rated (news_rating.h). nullopt when there is no title, no readable time or no symbol.
std::optional<Item> make_item(const std::string &api, const std::string &title, const When &when,
                              const std::vector<std::string> &symbols, const std::string &url, const std::string &summary,
                              const std::string &publisher, const std::string &kind, const std::vector<std::string> *tags,
                              Ts fetched, const OJ &extra = OJ());

// The store line (no newline) and back. from_line: false when the text is not an item (no id / title / time)
std::string to_line(const Item &i);
bool from_line(const std::string &line, Item &out);
// the old OSA's merge: symbols / publishers / apis / tags joined, the earlier time, an empty summary / url / publisher
// filled, the stronger kind (halt > filing > press_release > analyst > news). True when old changed.
// A251: false for the re-listers (finnhub, google, nasdaq), whose time never moves a first-hand item's time earlier   (no-feeds-ok)
bool first_hand_api(const std::string &api);
bool merge(Item &old, const Item &nw);

// ---- text and time helpers (the old OSA items.py semantics) ----
std::string clean_text(const std::string &text, size_t limit = 0);   // limit in characters
std::string html_unescape(const std::string &s);
std::string normalize_title(const std::string &title);
// A257: whether an item with no subjects (osa_prod's store writes "subjects": []; the old OSA's company-name subject tagging
// is not ported) is about `sym` rather than a passing mention: its only symbol, or the ticker written in the title as
// a word ($SYM, (NASDAQ: SYM) or SYM between non-letters). A ticker that is also a common word (AI, ON, NOW, CAN, ...)
// counts in the title only as $SYM or after an exchange name. Checked on the old OSA's 12/18 store (its own subjects):
// no item called "about" that the old OSA called a mention; 78% of the old OSA's "about" pairs found.
bool about_by_text(const std::vector<std::string> &symbols, const std::string &title, const std::string &sym);
std::string item_id(const std::string &title, Ts t);
std::string et_day(Ts t);                       // the US Eastern day YYYY-MM-DD
std::string iso_utc(Ts t);                      // YYYY-MM-DDTHH:MM:SSZ
std::vector<std::string> clean_symbols(const std::vector<std::string> &symbols);
std::string upper(std::string s);
std::string lower(std::string s);
std::string strip(const std::string &s);
std::string sha1_hex(const std::string &data);
// JSON the way Python's json.dumps(v) writes it (", " and ": ", non-ASCII as \uXXXX): the event bus lines
std::string py_dumps(const OJ &v);
// a double the way Python's repr writes it (shortest round trip, ".0" on whole numbers)
std::string py_float(double v);

}  // namespace osa::news

#endif
