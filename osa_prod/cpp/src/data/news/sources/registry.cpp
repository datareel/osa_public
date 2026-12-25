// SPDX-License-Identifier: GPL-3.0-or-later
// registry.cpp: the live news sources by name (here, not in news_source.cpp: a source's name may name a news
// vendor, and those names are allowed only in this folder; CTest no_market_data_feeds).
#include "sources.h"

namespace osa::news {

std::unique_ptr<NewsSource> make_source(const std::string &name) {
  if(name == "finnhub") return make_finnhub();
  if(name == "nasdaq") return make_nasdaq();
  if(name == "finviz") return make_finviz();
  if(name == "google") return make_google();
  if(name == "sec") return make_sec();
  if(name == "nasdaq_halts") return make_nasdaq_halts();
  if(name == "wires") return make_wires();
  if(name == "alpaca") return make_alpaca();
  if(name == "benzinga") return make_benzinga();
  if(name == "massive") return make_massive();
  if(name == "marketaux") return make_marketaux();
  return nullptr;
}

const std::vector<std::string> &source_names() {
  static const std::vector<std::string> n = {"nasdaq_halts", "sec", "wires", "finviz", "benzinga", "alpaca", "finnhub", "nasdaq", "google",
                                             "massive", "marketaux"};
  return n;
}

}  // namespace osa::news
