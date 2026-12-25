// SPDX-License-Identifier: GPL-3.0-or-later
// alpaca: Alpaca's news endpoint only (the old OSA news_apis.cpp Alpaca; the live stream is news_stream.h: while it
// runs these polls rest). Alpaca is also a market-data vendor: no other path of
// that host is allowed in osa_prod (CTest no_market_data_feeds). Answer: {"news": [{headline, created_at, symbols, url,
// summary, source}], "next_page_token"}; {"message": ...} without news is an error.
#include <set>

#include "sources.h"

namespace osa::news {
namespace {
struct Alpaca : NewsSource {
  Alpaca() {
    settings.poll_sec = 60;
    settings.max_symbols = 500;
    settings.batch_size = 30;
    settings.rate_per_min = 60;   // the old OSA's news pacing, per label (Fetcher::pace); see news_source.h
    settings.lookback_hours = 72;   // A254: the old OSA's (osa_prod had 24)
    settings.pages = 2;             // A254: the old OSA's 2 pages of 50 (next_page_token)
    settings.stale_min = 30;
    // A247: the news_chain job runs every minute; the three paid sources' budgets (finviz 30 + benzinga 8 + alpaca 8 s)
    // end a run well inside its slot, the rest of the watch list goes to the next runs (rotation). A request that hangs
    // ends at 15 s. A refused key (401 / 403) rests 30 min: one try each half hour, not one every minute.
    // A254: Alpaca (half a minute behind the story, the fastest source) gets 15 s, enough for its 17 batches of a
    // 500 symbol watch list (8 s asked 9 of 17 on 12/23); Finviz 25 s
    settings.poll_budget_sec = 15;
    settings.request_timeout_sec = 15;
    settings.auth_rest_sec = 1800;
  }
  std::string name() const override { return "alpaca"; }
  std::string title() const override { return "Alpaca news API"; }
  SourceKind kind() const override { return SourceKind::Batch; }
  std::vector<Request> requests(const std::vector<std::string> &symbols, Ts since, Ts) const override {
    std::vector<Request> out;
    for(size_t i = 0; i < symbols.size(); i += static_cast<size_t>(settings.batch_size)) {
      std::vector<std::string> b(symbols.begin() + static_cast<long>(i),
                                 symbols.begin() + static_cast<long>(std::min(symbols.size(), i + settings.batch_size)));
      Request r;
      r.source = name();
      r.label = "alpaca_news";
      r.url = "https://data.alpaca.markets/v1beta1/news";   // public-endpoint: Alpaca
      r.params = {{"symbols", join(b, ",")}, {"start", iso_utc(since)}, {"limit", "50"}, {"sort", "desc"}, {"include_content", "false"}};
      r.headers = {{"APCA-API-KEY-ID", "{key:id}"}, {"APCA-API-SECRET-KEY", "{key:secret}"}};   // guard-ok: the broker's public header names, no key
      r.key_record = "news/alpaca";
      r.symbols = b;
      r.since = since;
      out.push_back(r);
    }
    return out;
  }
  bool next_page(const Request &req, const std::string &body, Request &next) const override {
    OJ data = OJ::parse(body, nullptr, false);
    std::string tok = data.is_object() ? sval(data, "next_page_token") : "";
    if(tok.empty()) return false;
    next = req;
    bool had = false;
    for(auto &kv : next.params)
      if(kv.first == "page_token") kv.second = tok, had = true;
    if(!had) next.params.push_back({"page_token", tok});
    return true;
  }
  ParseResult parse(const Request &req, const std::string &body, Ts now) const override {
    ParseResult res;
    OJ data = OJ::parse(body, nullptr, false);
    if(!data.is_object()) return ParseResult{false, "alpaca: unexpected answer", {}};
    if(!sval(data, "message").empty() && !data.contains("news")) return ParseResult{false, "alpaca: " + sval(data, "message"), {}};
    std::set<std::string> wanted;
    for(const auto &s : req.symbols) wanted.insert(upper(s));
    OJ news = jget(data, "news");
    if(!news.is_array()) return res;
    for(const auto &n : news) {
      if(!n.is_object()) continue;
      std::vector<std::string> tickers;
      OJ syms = jget(n, "symbols");
      if(syms.is_array())
        for(const auto &t : syms)
          if(t.is_string() && (wanted.empty() || wanted.count(upper(t.get<std::string>())))) tickers.push_back(t.get<std::string>());
      std::string src = strip(sor(n, "source", "alpaca"));
      bool all_lower = !src.empty() && src == lower(src) && src != upper(src);
      auto it = make_item("alpaca", sval(n, "headline"), When::from_json(jget(n, "created_at")), tickers, sval(n, "url"),
                          sval(n, "summary"), all_lower ? py_title(src) : src, "news", nullptr, now);
      if(it) {
        it->source_id = sval(n, "id");
        res.items.push_back(*it);
      }
    }
    return res;
  }
};
}  // namespace
std::unique_ptr<NewsSource> make_alpaca() { return std::make_unique<Alpaca>(); }
}  // namespace osa::news
