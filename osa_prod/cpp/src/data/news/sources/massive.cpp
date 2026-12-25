// SPDX-License-Identifier: GPL-3.0-or-later
// massive: Massive ticker news, per symbol (A477; the old OSA news_apis.cpp Massive, its "news" source only: the
// Benzinga add-on is not ported). Answer: {"status": "OK", "results": [{title, published_utc, article_url,
// description, publisher: {name}}]}; status ERROR / NOT_AUTHORIZED, or an error without results, is an error.
// the old OSA's limits: 5 requests a minute, the first 25 of the watch list every 10 minutes, hourly while the market
// is closed.
#include "sources.h"

namespace osa::news {
namespace {
struct Massive : NewsSource {
  Massive() {
    settings.poll_sec = 600;
    settings.slow_poll_sec = 3600;
    settings.max_symbols = 25;
    settings.rotate_symbols = false;
    settings.lookback_hours = 72;
    settings.request_timeout_sec = 20;
    settings.poll_deadline_sec = 420;   // 25 requests 12 s apart are 300 s
    settings.stale_min = 90;
    settings.auth_rest_sec = 1800;
  }
  std::string name() const override { return "massive"; }
  std::string title() const override { return "Massive ticker news"; }
  SourceKind kind() const override { return SourceKind::PerSymbol; }
  std::vector<Request> requests(const std::vector<std::string> &symbols, Ts since, Ts) const override {
    std::vector<Request> out;
    for(const auto &s : symbols) {
      Request r;
      r.source = name();
      r.label = "massive_news";
      r.url = "https://api.massive.com/v2/reference/news";   // public-endpoint: Massive
      r.params = {{"ticker", s}, {"published_utc.gte", iso_utc(since)}, {"order", "desc"}, {"sort", "published_utc"},
                  {"limit", "50"}, {"apiKey", "{key:token}"}};
      r.key_record = "news/massive";
      r.symbols = {s};
      r.since = since;
      out.push_back(r);
    }
    return out;
  }
  ParseResult parse(const Request &req, const std::string &body, Ts now) const override {
    ParseResult res;
    OJ data = OJ::parse(body, nullptr, false);
    if(!data.is_object()) return ParseResult{false, "massive: unexpected answer", {}};
    std::string st = sval(data, "status"), why = sval(data, "error");
    if(st == "ERROR" || st == "NOT_AUTHORIZED" || (!data.contains("results") && !why.empty()))
      return ParseResult{false, "massive: " + (!why.empty() ? why : sor(data, "message", st)).substr(0, 200), {}};
    OJ rows = jget(data, "results");
    if(!rows.is_array() || req.symbols.empty()) return res;
    for(const auto &n : rows) {
      if(!n.is_object()) continue;
      auto it = make_item("massive", sval(n, "title"), When::from_json(jget(n, "published_utc")), req.symbols,
                          sval(n, "article_url"), sval(n, "description"), sor(jget(n, "publisher"), "name", "Massive"), "news",
                          nullptr, now);
      if(it) {
        it->source_id = sval(n, "id");
        res.items.push_back(*it);
      }
    }
    return res;
  }
};
}  // namespace
std::unique_ptr<NewsSource> make_massive() { return std::make_unique<Massive>(); }
}  // namespace osa::news
