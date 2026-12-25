// SPDX-License-Identifier: GPL-3.0-or-later
// wires: press release wires, market wide (the old OSA news_apis.cpp Wires): PR Newswire, Business Wire and
// GlobeNewswire RSS; a release names its stock as "(NASDAQ: ABCD)". One request per feed: each feed is its own
// label, so GlobeNewswire's 403 blocks only that feed (the old OSA measured it blocked from both nodes on 12/08).
#include <regex>

#include "news_feed_xml.h"
#include "news_email.h"
#include "sources.h"

namespace osa::news {
namespace {

std::vector<std::string> tickers_in(const std::string &text) {
  static const std::regex re(
      R"(\b(?:NASDAQ(?:\s*(?:GS|GM|CM))?|NYSE(?:\s*(?:American|MKT|Arca))?|AMEX|NYSEAMERICAN|CBOE|OTC(?:QB|QX|\s*Pink)?|OTC\s*Markets)\s*:\s*\$?([A-Z][A-Z0-9]{0,4}(?:\.[A-Z])?)\b)",
      std::regex::icase);
  std::vector<std::string> out;
  for(auto i = std::sregex_iterator(text.begin(), text.end(), re); i != std::sregex_iterator(); ++i) {
    std::string t = upper((*i)[1].str());
    if(std::find(out.begin(), out.end(), t) == out.end()) out.push_back(t);
  }
  return out;
}

}  // namespace

std::vector<std::string> exchange_tickers(const std::string &text) { return tickers_in(text); }

namespace {

struct Wires : NewsSource {
  Wires() {
    settings.poll_sec = 30;   // the old OSA Wires poll_sec 30 (A113): one run of the every-minute job polls twice
    settings.stale_min = 60;
    settings.backoff_cap_sec = 21600;   // a feed that blocks us rests up to 6 h (the old OSA blocked_feed_sec)
  }
  std::string name() const override { return "wires"; }
  std::string title() const override { return "Press release wires (PR Newswire, Business Wire, GlobeNewswire)"; }
  SourceKind kind() const override { return SourceKind::MarketWide; }
  std::vector<Request> requests(const std::vector<std::string> &, Ts since, Ts) const override {
    static const std::vector<std::pair<std::string, std::string>> feeds = {
        {"PR Newswire", "https://www.prnewswire.com/rss/news-releases-list.rss"},   // public-endpoint: PR Newswire
        {"Business Wire", "https://feed.businesswire.com/rss/home/"},   // public-endpoint: Business Wire
        {"GlobeNewswire", "https://www.globenewswire.com/RssFeed/orgclass/1/feedTitle/GlobeNewswire%20-%20News%20about%20Public%20Companies"}};   // public-endpoint: GlobeNewswire
    std::vector<Request> out;
    for(const auto &f : feeds) {
      Request r;
      r.source = name();
      r.label = f.first;
      r.url = f.second;
      if(f.first == "Business Wire") r.params = {{"rss", "G1QFDERJXkJeGVtRWA=="}};
      r.headers = {{"Accept", "application/rss+xml, application/xml, text/xml"}};
      r.since = since;
      out.push_back(r);
    }
    return out;
  }
  ParseResult parse(const Request &req, const std::string &body, Ts now) const override {
    ParseResult res;
    std::vector<OJ> entries;
    try {
      entries = parse_feed(body);
    } catch(const std::exception &e) {
      return ParseResult{false, "wires " + req.label + ": " + e.what(), {}};
    }
    for(const auto &e : entries) {
      std::vector<std::string> symbols = tickers_in(fget(e, "title") + " " + fget(e, "summary"));
      if(e.contains("categories") && e["categories"].is_array())
        for(const auto &c : e["categories"])
          if(c.is_string())
            for(const auto &t : tickers_in(c.get<std::string>())) symbols.push_back(t);
      if(symbols.empty()) continue;
      auto it = make_item("wires", fget(e, "title"), When::of_text(fget(e, "time")), symbols, fget(e, "link"), fget(e, "summary"),
                          req.label, "press_release", nullptr, now);
      if(it) {
        it->source_id = fget(e, "guid");
        res.items.push_back(*it);
      }
    }
    return res;
  }
};
}  // namespace
std::unique_ptr<NewsSource> make_wires() { return std::make_unique<Wires>(); }
}  // namespace osa::news
