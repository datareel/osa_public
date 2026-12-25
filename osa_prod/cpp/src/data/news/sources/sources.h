// SPDX-License-Identifier: GPL-3.0-or-later
// sources.h: the live news sources of osa_prod (the ones that returned new items in the old OSA's log, 12/10-12/14; see
// docs/news_service.md). Each source is one file in this folder, the only place in osa_prod where a news host may be
// named (CTest no_market_data_feeds), and only while its job (news_source_<name>) is disabled in etc/jobs.json.
#ifndef OSA_NEWS_SOURCES_H
#define OSA_NEWS_SOURCES_H

#include <memory>

#include "news_source.h"

namespace osa::news {

std::unique_ptr<NewsSource> make_finnhub();
std::unique_ptr<NewsSource> make_nasdaq();
std::unique_ptr<NewsSource> make_finviz();
std::unique_ptr<NewsSource> make_google();
std::unique_ptr<NewsSource> make_sec();
std::unique_ptr<NewsSource> make_nasdaq_halts();
std::unique_ptr<NewsSource> make_wires();
std::unique_ptr<NewsSource> make_alpaca();
std::unique_ptr<NewsSource> make_benzinga();
std::unique_ptr<NewsSource> make_massive();
std::unique_ptr<NewsSource> make_marketaux();

// helpers the sources share
std::string py_title(const std::string &s);          // str.title() (ASCII letters)
bool word_in(const std::string &sym, const std::string &title);
std::string join(const std::vector<std::string> &v, const std::string &sep);
std::string utc_day(Ts t);                           // YYYY-MM-DD of the UTC day
// d.get(k) as text (str() of a number), else dflt; sor: dflt also when the text is empty (Python's `x or dflt`)
std::string sval(const OJ &o, const char *k, const std::string &dflt = "");
std::string sor(const OJ &o, const char *k, const std::string &dflt);
OJ jget(const OJ &o, const char *k);                // the value, or null

}  // namespace osa::news

#endif
