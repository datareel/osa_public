// SPDX-License-Identifier: GPL-3.0-or-later
// nasdaq_halts: Nasdaq Trader's trading halts RSS, market wide (the old OSA news_apis.cpp NasdaqHalts). Each item:
// ndaq:IssueSymbol, IssueName, Market, ReasonCode, HaltDate (MM/DD/YYYY), HaltTime, ResumptionDate,
// ResumptionTradeTime (US Eastern). The title says the reason ("ABCD trading halted (T1 news pending)", ", resumed
// ... ET" once it trades again). The feed answers HTTP 403 at times (the old OSA log 12/10-12/14: 1,563 failed polls in
// two days, the old OSA retried every 20 s): here a 403 blocks the feed 60 s, then 120, 240 ... 900 s at most.
#include <map>

#include "news_feed_xml.h"
#include "sources.h"

namespace osa::news {
namespace {
struct NasdaqHalts : NewsSource {
  NasdaqHalts() {
    settings.poll_sec = 20;   // the old OSA NasdaqHalts poll_sec 20 (A113): one run of the every-minute job polls up to 3 times
    settings.backoff_base_sec = 60;
    settings.backoff_cap_sec = 900;
    settings.stale_min = 15;
    settings.alert_after_failures = 2;
  }
  std::string name() const override { return "nasdaq_halts"; }
  std::string title() const override { return "Nasdaq Trader trading halts"; }
  SourceKind kind() const override { return SourceKind::MarketWide; }
  std::vector<Request> requests(const std::vector<std::string> &, Ts since, Ts) const override {
    Request r;
    r.source = name();
    r.label = "www.nasdaqtrader.com";
    r.url = "https://www.nasdaqtrader.com/rss.aspx";   // public-endpoint: Nasdaq Trader
    r.params = {{"feed", "tradehalts"}};
    r.since = since;
    return {r};
  }
  ParseResult parse(const Request &, const std::string &body, Ts now) const override {
    static const std::map<std::string, std::string> reasons = {
        {"T1", "news pending"}, {"T2", "news released"}, {"T3", "news and resumption times"},
        {"T5", "single stock pause"}, {"T6", "extraordinary market activity"}, {"T7", "quotation only period"},
        {"T8", "ETF halt"}, {"T12", "more information requested"}, {"H4", "non-compliance"},
        {"H9", "not current in filings"}, {"H10", "SEC trading suspension"}, {"H11", "regulatory concern"},
        {"LUDP", "volatility pause (LULD)"}, {"LUDS", "volatility pause, straddle"},
        {"MWC1", "market wide circuit breaker"}, {"M", "volatility pause"}, {"IPO1", "IPO not yet trading"},
        {"D", "security deletion"}};
    ParseResult res;
    std::vector<OJ> entries;
    try {
      entries = parse_feed(body);
    } catch(const std::exception &e) {
      std::string start = body.substr(0, 120);
      for(char &c : start)
        if(c == '\n' || c == '\r') c = ' ';
      return ParseResult{false, std::string("nasdaq_halts: ") + e.what() + " (answer began: " + start + ")", {}};
    }
    for(const auto &e : entries) {
      std::string sym = fget(e, "IssueSymbol");
      if(sym.empty()) sym = fget(e, "title");
      sym = strip(sym);
      std::string code = strip(fget(e, "ReasonCode"));
      std::string when = strip(strip(fget(e, "HaltDate")) + " " + strip(fget(e, "HaltTime")).substr(0, 8));
      std::vector<std::string> rp;
      std::string rd = strip(fget(e, "ResumptionDate")), rt = strip(fget(e, "ResumptionTradeTime")).substr(0, 8);
      if(!rd.empty()) rp.push_back(rd);
      if(!rt.empty()) rp.push_back(rt);
      std::string resume = join(rp, " ");
      auto it = reasons.find(code);
      std::string title = sym + " trading halted (" + code + " " + (it != reasons.end() ? it->second : "") + ")";
      size_t sp = title.find(" )");
      if(sp != std::string::npos) title.replace(sp, 2, ")");
      if(!resume.empty()) title += ", resumed " + resume + " ET";
      std::vector<std::string> tags = {"Halt"};
      OJ extra = OJ::object();
      extra["reason"] = code;
      extra["resumed"] = resume;
      auto item = make_item("nasdaq_halts", title, When::of_text(when), {sym}, "https://www.nasdaqtrader.com/trader.aspx?id=TradeHalts",   // public-endpoint: Nasdaq Trader
                            fget(e, "IssueName") + " (" + fget(e, "Market") + ")", "Nasdaq Trader", "halt", &tags, now, extra);
      if(item) res.items.push_back(*item);
    }
    return res;
  }
};
}  // namespace
std::unique_ptr<NewsSource> make_nasdaq_halts() { return std::make_unique<NasdaqHalts>(); }
}  // namespace osa::news
