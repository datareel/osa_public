// SPDX-License-Identifier: GPL-3.0-or-later
// finnhub: Finnhub company news, per symbol (the old OSA news_apis.cpp Finnhub). Answer: a JSON array of
// {headline, datetime (epoch s), url, summary, source}; an object is an error ({"error": ...}).
#include "sources.h"

namespace osa::news {
namespace {
struct Finnhub : NewsSource {
  Finnhub() {
    settings.poll_sec = 600;
    settings.max_symbols = 150;
    settings.lookback_hours = 72;
    settings.stale_min = 40;
  }
  std::string name() const override { return "finnhub"; }
  std::string title() const override { return "Finnhub company news"; }
  SourceKind kind() const override { return SourceKind::PerSymbol; }
  std::vector<Request> requests(const std::vector<std::string> &symbols, Ts since, Ts now) const override {
    std::vector<Request> out;
    for(const auto &s : symbols) {
      Request r;
      r.source = name();
      r.label = "finnhub_news";
      r.url = "https://finnhub.io/api/v1/company-news";   // public-endpoint: Finnhub
      r.params = {{"symbol", s}, {"from", utc_day(since)}, {"to", utc_day(now + 86400)}, {"token", "{key:token}"}};
      r.key_record = "news/finnhub";
      r.symbols = {s};
      r.since = since;
      out.push_back(r);
    }
    return out;
  }
  ParseResult parse(const Request &req, const std::string &body, Ts now) const override {
    ParseResult res;
    OJ data = OJ::parse(body, nullptr, false);
    if(data.is_discarded()) return ParseResult{false, "finnhub: not JSON", {}};
    if(data.is_object()) {
      std::string why = data.contains("error") && data["error"].is_string() ? data["error"].get<std::string>() : data.dump();
      return ParseResult{false, "finnhub: " + why.substr(0, 200), {}};
    }
    if(!data.is_array() || req.symbols.empty()) return res;
    for(const auto &n : data) {
      if(!n.is_object()) continue;
      std::string src = n.contains("source") && n["source"].is_string() && !n["source"].get<std::string>().empty()
                            ? n["source"].get<std::string>()
                            : "Finnhub";
      auto it = make_item("finnhub", sval(n, "headline"), When::from_json(jget(n, "datetime")), req.symbols,
                          sval(n, "url"), sval(n, "summary"), src, "news", nullptr, now);
      if(it) {
        it->source_id = sval(n, "id");
        res.items.push_back(*it);
      }
    }
    return res;
  }
};
}  // namespace
std::unique_ptr<NewsSource> make_finnhub() { return std::make_unique<Finnhub>(); }
}  // namespace osa::news
