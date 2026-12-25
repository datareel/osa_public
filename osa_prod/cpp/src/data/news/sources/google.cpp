// SPDX-License-Identifier: GPL-3.0-or-later
// google: Google News RSS search, per symbol (the old OSA news_apis.cpp Google): q = "SYM" stock when:7d; the
// " - <publisher>" end of a title is cut; a title must name the symbol as a word.
#include "news_feed_xml.h"
#include "sources.h"

namespace osa::news {
namespace {
struct Google : NewsSource {
  Google() {
    settings.poll_sec = 1800;
    settings.max_symbols = 40;
    settings.stale_min = 120;
  }
  std::string name() const override { return "google"; }
  std::string title() const override { return "Google News RSS search"; }
  SourceKind kind() const override { return SourceKind::PerSymbol; }
  std::vector<Request> requests(const std::vector<std::string> &symbols, Ts since, Ts) const override {
    std::vector<Request> out;
    for(const auto &s : symbols) {
      Request r;
      r.source = name();
      r.label = "news.google.com";
      r.url = "https://news.google.com/rss/search";   // public-endpoint: Google News
      r.params = {{"q", "\"" + s + "\" stock when:7d"}, {"hl", "en-US"}, {"gl", "US"}, {"ceid", "US:en"}};
      r.symbols = {s};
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
      return ParseResult{false, std::string("google: ") + e.what(), {}};
    }
    if(req.symbols.empty()) return res;
    std::string sym = upper(req.symbols[0]);
    for(const auto &e : entries) {
      std::string t = fget(e, "title"), pub = fget(e, "source"), suffix = " - " + pub;
      if(!pub.empty() && t.size() >= suffix.size() && t.compare(t.size() - suffix.size(), suffix.size(), suffix) == 0)
        t = t.substr(0, t.size() - suffix.size());
      if(!word_in(sym, t)) continue;
      auto it = make_item("google", t, When::from_json(jget(e, "time")), req.symbols, fget(e, "link"), "", pub, "news", nullptr, now);
      if(it) {
        it->source_id = fget(e, "guid");
        res.items.push_back(*it);
      }
    }
    return res;
  }
};
}  // namespace
std::unique_ptr<NewsSource> make_google() { return std::make_unique<Google>(); }
}  // namespace osa::news
