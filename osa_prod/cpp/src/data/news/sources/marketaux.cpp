// SPDX-License-Identifier: GPL-3.0-or-later
// marketaux: Marketaux news, 20 symbols a request (A477; the old OSA news_apis.cpp Marketaux). Answer: {"data": [{title,
// published_at, url, description, snippet, source, entities: [{symbol}]}]}, at most 3 articles an answer on the free
// plan; {"error": {message}} is an error. The free plan allows 25 requests a day (12/24: HTTP 402 from 05:56 on after
// the old OSA's budget of 90, set for 100, spent the day by night polls). The budget is 24 (max_requests_per_day): one
// request (20 symbols) every 30 minutes 04:00-15:00 US Eastern, 22 a day, 2 spare; no poll outside those hours. HTTP 402
// is the plan's "used up": the day's budget is spent, one WARN, no retry until 04:00 the next day.
#include <algorithm>
#include <set>

#include "sources.h"

namespace osa::news {
namespace {
struct Marketaux : NewsSource {
  Marketaux() {
    settings.poll_sec = 1800;        // 1 request each: 2 an hour, 22 from 04:00 to 15:00
    settings.slow_poll_sec = 7200;   // a closed day (inside the same hours)
    settings.max_requests_per_day = 24;
    settings.day_from_min = 4 * 60;
    settings.day_to_min = 15 * 60;
    settings.quota_status = 402;
    settings.max_symbols = 20;
    settings.batch_size = 20;
    settings.rotate_symbols = false;
    settings.lookback_hours = 48;
    settings.request_timeout_sec = 20;
    settings.stale_min = 900;        // the last answer is 14:30, the next 04:00: no "stale" in the quiet hours
    settings.auth_rest_sec = 7200;
  }
  std::string name() const override { return "marketaux"; }
  std::string title() const override { return "Marketaux news"; }
  SourceKind kind() const override { return SourceKind::Batch; }
  std::vector<Request> requests(const std::vector<std::string> &symbols, Ts since, Ts) const override {
    std::vector<Request> out;
    const size_t size = static_cast<size_t>(settings.batch_size);
    for(size_t i = 0; i < symbols.size(); i += size) {
      std::vector<std::string> b(symbols.begin() + static_cast<long>(i), symbols.begin() + static_cast<long>(std::min(symbols.size(), i + size)));
      Request r;
      r.source = name();
      r.label = "marketaux_news";
      r.url = "https://api.marketaux.com/v1/news/all";   // public-endpoint: Marketaux
      r.params = {{"symbols", join(b, ",")}, {"filter_entities", "true"}, {"language", "en"},
                  {"published_after", iso_utc(since).substr(0, 16)}, {"api_token", "{key:token}"}};
      r.key_record = "news/marketaux";
      r.symbols = b;
      r.since = since;
      out.push_back(r);
    }
    return out;
  }
  ParseResult parse(const Request &req, const std::string &body, Ts now) const override {
    ParseResult res;
    OJ data = OJ::parse(body, nullptr, false);
    if(!data.is_object()) return ParseResult{false, "marketaux: unexpected answer", {}};
    OJ err = jget(data, "error");
    if(!err.is_null()) return ParseResult{false, "marketaux: " + (err.is_object() ? sval(err, "message") : err.dump()).substr(0, 200), {}};
    std::set<std::string> wanted;
    for(const auto &s : req.symbols) wanted.insert(upper(s));
    OJ rows = jget(data, "data");
    if(!rows.is_array()) return res;
    for(const auto &n : rows) {
      if(!n.is_object()) continue;
      std::vector<std::string> tickers;
      OJ ents = jget(n, "entities");
      if(ents.is_array())
        for(const auto &e : ents) {
          std::string t = e.is_object() ? sval(e, "symbol") : "";
          if(!t.empty() && (wanted.empty() || wanted.count(upper(t)))) tickers.push_back(t);
        }
      if(tickers.empty()) continue;
      auto it = make_item("marketaux", sval(n, "title"), When::from_json(jget(n, "published_at")), tickers, sval(n, "url"),
                          sor(n, "description", sval(n, "snippet")), sor(n, "source", "Marketaux"), "news", nullptr, now);
      if(it) {
        it->source_id = sval(n, "uuid");
        res.items.push_back(*it);
      }
    }
    return res;
  }
};
}  // namespace
std::unique_ptr<NewsSource> make_marketaux() { return std::make_unique<Marketaux>(); }
}  // namespace osa::news
