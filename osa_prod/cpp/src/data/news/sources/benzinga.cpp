// SPDX-License-Identifier: GPL-3.0-or-later
// benzinga: the Benzinga news API, a paid source, symbols in batches (the old OSA news_apis.cpp Benzinga). One GET per
// batch of 50 symbols: token, tickers (comma list), pageSize 100, displayOutput abstract, dateFrom (the UTC day of
// `since`), and Accept: application/json (the API answers XML without it). the old OSA's defaults: poll 60 s,
// 500 symbols, batch 50; its 30 requests a minute is the shared rate limiter's entry "benzinga"
// (etc/rate_limits.json, data/rate_limit.h), shared by every osa_prod process that calls it.
// Answer: a JSON array of stories {id, title, created, url, teaser, channels: [{name}], stocks: [{name}]}; an
// object is either {"data"|"news": [...]} or an error ({"error"} / {"message"}). The error text is cut short and
// never carries a key: the request holds only the {key:token} placeholder, and the live fetcher removes the key
// value from any answer before a source sees it (news_fetch_live.cpp).
#include <set>

#include "sources.h"

namespace osa::news {
namespace {

// Python truthiness of a JSON value (the old OSA's truthy)
bool truthy(const OJ &v) {
  if(v.is_null()) return false;
  if(v.is_boolean()) return v.get<bool>();
  if(v.is_number()) return v.get<double>() != 0;
  if(v.is_string() || v.is_array() || v.is_object()) return !v.empty();
  return true;
}
std::string text_of(const OJ &v) { return v.is_string() ? v.get<std::string>() : v.is_null() ? "" : v.dump(); }

// the old OSA's kind_of: the channel names decide analyst / press_release / news
std::string kind_of(const OJ &channels) {
  std::vector<std::string> names;
  if(channels.is_array())
    for(const auto &c : channels) names.push_back(c.is_object() ? sval(c, "name") : text_of(c));
  std::string n = lower(join(names, " "));
  if(n.find("analyst") != std::string::npos || n.find("price target") != std::string::npos ||
     n.find("upgrades") != std::string::npos || n.find("downgrades") != std::string::npos)
    return "analyst";
  if(n.find("press release") != std::string::npos) return "press_release";
  return "news";
}

// an error text for the status file: one line, 200 characters at most, any token=... value cut out
std::string error_text(const std::string &m) {
  std::string s;
  for(char c : m) s.push_back(c == '\n' || c == '\r' || c == '\t' ? ' ' : c);
  for(const char *k : {"token=", "apikey=", "api_key="}) {
    size_t p = 0;
    while((p = lower(s).find(k, p)) != std::string::npos) {
      size_t a = p + std::string(k).size(), e = a;
      while(e < s.size() && s[e] != '&' && s[e] != ' ' && s[e] != '"' && s[e] != '\'') e++;
      s.replace(a, e - a, "...");
      p = a + 3;
    }
  }
  return s.size() > 200 ? s.substr(0, 200) + "..." : s;
}

struct Benzinga : NewsSource {
  Benzinga() {
    settings.poll_sec = 60;
    settings.max_symbols = 500;
    settings.batch_size = 50;
    settings.stale_min = 30;
    // A247: the news_chain job runs every minute; the three paid sources' budgets (finviz 30 + benzinga 8 + alpaca 8 s)
    // end a run well inside its slot, the rest of the watch list goes to the next runs (rotation). A request that hangs
    // ends at 15 s. A refused key (401 / 403) rests 30 min: one try each half hour, not one every minute. 12/24: the
    // key answered 401 since 12/21 and was tried 48 times a day with 9 warnings each; each refusal in a row now doubles
    // the rest (30 min, 1 h, 2 h, 4 h) up to 6 h, so a key refused for days is tried about 4 times a day, and the
    // staleness check tells it once a day (news_key_refused_benzinga). A good answer ends the rest at once.
    settings.poll_budget_sec = 8;
    settings.request_timeout_sec = 15;
    settings.auth_rest_sec = 1800;
    settings.auth_rest_cap_sec = 6 * 3600;
  }
  std::string name() const override { return "benzinga"; }
  std::string title() const override { return "Benzinga news API"; }
  SourceKind kind() const override { return SourceKind::Batch; }
  std::vector<Request> requests(const std::vector<std::string> &symbols, Ts since, Ts) const override {
    std::vector<Request> out;
    for(size_t i = 0; i < symbols.size(); i += static_cast<size_t>(settings.batch_size)) {
      std::vector<std::string> b(symbols.begin() + static_cast<long>(i),
                                 symbols.begin() + static_cast<long>(std::min(symbols.size(), i + settings.batch_size)));
      Request r;
      r.source = name();
      r.label = "benzinga_news";
      r.url = "https://api.benzinga.com/api/v2/news";   // public-endpoint: Benzinga
      r.params = {{"token", "{key:token}"}, {"tickers", join(b, ",")}, {"pageSize", "100"}, {"displayOutput", "abstract"},
                  {"dateFrom", utc_day(since)}};
      r.headers = {{"Accept", "application/json"}};
      r.key_record = "news/benzinga";
      r.symbols = b;
      r.since = since;
      out.push_back(r);
    }
    return out;
  }
  ParseResult parse(const Request &req, const std::string &body, Ts now) const override {
    ParseResult res;
    OJ data = OJ::parse(body, nullptr, false);
    if(data.is_discarded()) return ParseResult{false, "benzinga: answer is not JSON", {}};
    if(data.is_object()) {
      if(truthy(jget(data, "error")) || truthy(jget(data, "message")))
        return ParseResult{false, "benzinga: " + error_text(text_of(truthy(jget(data, "error")) ? data["error"] : data["message"])), {}};
      OJ d = truthy(jget(data, "data")) ? data["data"] : truthy(jget(data, "news")) ? data["news"] : OJ::array();
      data = d;
    }
    if(!data.is_array()) return res;
    std::set<std::string> wanted;
    for(const auto &s : req.symbols) wanted.insert(upper(s));
    for(const auto &n : data) {
      if(!n.is_object()) continue;
      std::vector<std::string> tickers;
      OJ stocks = jget(n, "stocks");
      if(stocks.is_array())
        for(const auto &s : stocks) {
          OJ t = s.is_object() ? jget(s, "name") : s;
          if(truthy(t) && (wanted.empty() || wanted.count(upper(text_of(t))))) tickers.push_back(text_of(t));
        }
      auto it = make_item("benzinga", text_of(jget(n, "title")), When::from_json(jget(n, "created")), tickers, sval(n, "url"),
                          sval(n, "teaser"), "Benzinga", kind_of(jget(n, "channels")), nullptr, now);
      if(it) {
        it->source_id = sval(n, "id");
        res.items.push_back(*it);
      }
    }
    return res;
  }
};
}  // namespace
std::unique_ptr<NewsSource> make_benzinga() { return std::make_unique<Benzinga>(); }
}  // namespace osa::news
