// SPDX-License-Identifier: GPL-3.0-or-later
// news_feed_xml.h: RSS 2.0 / Atom entries (the old OSA news_feed.cpp parse_feed, with expat): each <item> or <entry>
// as a flat record of its children by local name (ndaq:IssueSymbol -> "IssueSymbol"; the first of a name wins),
// plus "link" (Atom href or the text), "categories", "source", "title", "summary" (description, summary or
// content) and "time" (pubDate, published, updated or date). Throws std::runtime_error on XML that does not parse.
#ifndef OSA_NEWS_FEED_XML_H
#define OSA_NEWS_FEED_XML_H

#include <string>
#include <vector>

#include "news_item.h"

namespace osa::news {

std::vector<OJ> parse_feed(const std::string &body);
// a record's text field ("" when missing)
std::string fget(const OJ &rec, const char *key);

}  // namespace osa::news

#endif
