// SPDX-License-Identifier: GPL-3.0-or-later
// The live news stream of the alpaca source (A484; news_stream.h): its one address and its messages. News only: no
// other path of that host is allowed in osa_prod (CTest no_market_data_feeds), and only while the job news_stream ships
// disabled. A story: {"T": "n", "id", "headline", "created_at", "symbols", "url", "summary", "source"}. The items carry
// the source name and the article id of the polls (alpaca.cpp), so the store knows a story that came both ways.
#include "news_stream.h"
#include "sources.h"

namespace osa::news {

const char *alpaca_stream_url() { return "wss://stream.data.alpaca.markets/v1beta1/news"; }

std::vector<Item> parse_alpaca_stream(const OJ &messages, Ts now) {
  std::vector<Item> out;
  OJ list = messages.is_array() ? messages : OJ::array({messages});
  for(const auto &n : list) {
    if(!n.is_object() || sval(n, "T") != "n") continue;
    std::vector<std::string> tickers;
    OJ syms = jget(n, "symbols");
    if(syms.is_array())
      for(const auto &t : syms)
        if(t.is_string()) tickers.push_back(t.get<std::string>());
    std::string src = strip(sor(n, "source", "alpaca"));
    bool all_lower = !src.empty() && src == lower(src) && src != upper(src);
    auto it = make_item("alpaca", sval(n, "headline"), When::from_json(jget(n, "created_at")), tickers, sval(n, "url"), sval(n, "summary"),
                        all_lower ? py_title(src) : src, "news", nullptr, now);
    if(!it) continue;
    it->source_id = sval(n, "id");
    out.push_back(*it);
  }
  return out;
}

}  // namespace osa::news
