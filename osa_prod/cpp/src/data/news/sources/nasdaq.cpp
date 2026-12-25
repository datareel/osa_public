// SPDX-License-Identifier: GPL-3.0-or-later
// nasdaq: Nasdaq.com news by symbol (the old OSA news_apis.cpp Nasdaq). Answer: {"data": {"rows": [{title, url
// (a path), created ("Dec 11, 2026"), ago ("3 hours ago"), publisher}]}, "status": {"rCode", "bCodeMessage"}};
// "N units ago" is the time when given (now - N units).
#include <regex>

#include "sources.h"

namespace osa::news {
namespace {
struct Nasdaq : NewsSource {
  // a free BACKUP of the news chain only (the owner 12/15): asked when the three paid sources all failed or rest.
  // Its polls took 450-500 s in the old OSA (100 symbols) and hung on the CDN in the osa_prod feed test, so: the top 20
  // watched symbols, 10 s per request at most, and the whole poll cut at 60 s.
  Nasdaq() {
    settings.poll_sec = 600;
    settings.max_symbols = 20;
    settings.rotate_symbols = false;
    settings.request_timeout_sec = 10;
    settings.poll_deadline_sec = 60;
    settings.stale_min = 40;
  }
  std::string name() const override { return "nasdaq"; }
  std::string title() const override { return "Nasdaq.com news"; }
  SourceKind kind() const override { return SourceKind::PerSymbol; }
  std::vector<Request> requests(const std::vector<std::string> &symbols, Ts since, Ts) const override {
    std::vector<Request> out;
    for(const auto &s : symbols) {
      Request r;
      r.source = name();
      r.label = "nasdaq_news";
      r.url = "https://api.nasdaq.com/api/news/topic/articlebysymbol";   // public-endpoint: Nasdaq
      r.params = {{"q", lower(s) + "|stocks"}, {"offset", "0"}, {"limit", "20"}, {"fallback", "true"}};
      r.headers = {{"Origin", "https://www.nasdaq.com"}, {"Referer", "https://www.nasdaq.com/"}};   // public-endpoint: Nasdaq
      r.symbols = {s};
      r.since = since;
      out.push_back(r);
    }
    return out;
  }
  ParseResult parse(const Request &req, const std::string &body, Ts now) const override {
    static const std::regex ago(R"((\d+)\s+(minute|min|hour|hr|day|week)s?\s+ago)", std::regex::icase);
    ParseResult res;
    OJ data = OJ::parse(body, nullptr, false);
    if(!data.is_object()) return ParseResult{false, "nasdaq: unexpected answer", {}};
    OJ status = data.contains("status") && data["status"].is_object() ? data["status"] : OJ::object();
    bool has_data = data.contains("data") && data["data"].is_object() && !data["data"].empty();
    if(status.contains("rCode") && !status["rCode"].is_null() && status["rCode"] != OJ(200) && !has_data)
      return ParseResult{false, "nasdaq: " + (status.contains("bCodeMessage") ? status["bCodeMessage"].dump() : status.dump()), {}};
    if(!has_data || !data["data"].contains("rows") || !data["data"]["rows"].is_array() || req.symbols.empty()) return res;
    for(const auto &row : data["data"]["rows"]) {
      if(!row.is_object()) continue;
      std::string url = sval(row, "url");
      if(url.rfind("/", 0) == 0) url = "https://www.nasdaq.com" + url;   // public-endpoint: Nasdaq
      When w = When::from_json(jget(row, "created"));
      std::smatch m;
      std::string a = row.contains("ago") && row["ago"].is_string() ? row["ago"].get<std::string>() : "";
      if(std::regex_search(a, m, ago)) {
        std::string unit = lower(m[2].str());
        Ts sec = unit == "minute" || unit == "min" ? 60 : unit == "hour" || unit == "hr" ? 3600 : unit == "day" ? 86400 : 7 * 86400;
        w = When::at(now - std::stoll(m[1].str()) * sec);
      }
      std::string pub = row.contains("publisher") && row["publisher"].is_string() && !row["publisher"].get<std::string>().empty()
                            ? row["publisher"].get<std::string>()
                            : "Nasdaq";
      auto it = make_item("nasdaq", sval(row, "title"), w, req.symbols, url, "", pub, "news", nullptr, now);
      if(it) res.items.push_back(*it);
    }
    return res;
  }
};
}  // namespace
std::unique_ptr<NewsSource> make_nasdaq() { return std::make_unique<Nasdaq>(); }
}  // namespace osa::news
