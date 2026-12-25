// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_yahoo.h"

#include <cmath>

#include "calendar.h"
#include "market_bars.h"
#include "sources/sources.h"

namespace osa::market {

YahooGate::YahooGate(news::Fetcher &inner, YahooLimits lim, std::function<void(double)> sleep)
    : inner_(inner), lim_(lim), sleep_(std::move(sleep)) {}

void YahooGate::reset() {
  requests_ = 0;
  stop_.clear();
}

news::Response YahooGate::send(const news::Request &r) {
  if(!stop_.empty()) return news::Response{0, "", stop_};
  if(requests_ >= lim_.max_requests) return news::Response{0, "", "Yahoo request cap (" + std::to_string(lim_.max_requests) + " per cycle) reached"};
  if(any_ && sleep_ && lim_.gap_sec > 0) sleep_(lim_.gap_sec);
  any_ = true;
  requests_++;
  news::Response resp = inner_.get(r);
  if(resp.status == 429) stop_ = "Yahoo rate limit (HTTP 429): no more Yahoo requests this cycle";
  return resp;
}

bool YahooGate::session(std::string &why) {
  if(!crumb_.empty()) return true;
  send(sources::yahoo_cookie_request());   // any answer sets the cookie (fc.yahoo.com answers 404)
  news::Response c = send(sources::yahoo_crumb_request());
  std::string body = c.body;
  while(!body.empty() && (body.back() == '\n' || body.back() == '\r' || body.back() == ' ')) body.pop_back();
  if(c.status != 200 || body.empty() || body.size() > 64 || body.find_first_of("<{ ") != std::string::npos) {
    why = "no Yahoo session crumb (" + (c.status ? "HTTP " + std::to_string(c.status) : c.error) + ")";
    return false;
  }
  crumb_ = body;
  return true;
}

news::Response YahooGate::get(const news::Request &r) {
  if(!sources::is_yahoo(r)) return inner_.get(r);
  news::Request q = r;
  for(auto &p : q.params) {
    if(p.second != "{crumb}") continue;
    std::string why;
    if(!session(why)) return news::Response{0, "", why};
    p.second = crumb_;
  }
  news::Response resp = send(q);
  if(resp.status == 401) crumb_.clear();   // a stale crumb: the next request gets a new session
  return resp;
}

std::string yahoo_interval(const std::string &tf) {
  if(tf == "1Min") return "1m";
  if(tf == "5Min") return "5m";
  if(tf == "15Min") return "15m";
  if(tf == "30Min") return "30m";
  if(tf == "1Hour") return "60m";
  if(tf == "1Day") return "1d";
  return "";
}

namespace {
bool num_at(const OJ &arr, size_t i, double &out) {
  if(!arr.is_array() || i >= arr.size() || !arr[i].is_number()) return false;
  out = arr[i].get<double>();
  return std::isfinite(out);
}
bool yahoo_error(const OJ &doc, const char *top, std::string &why) {
  if(!doc.is_object() || !doc.contains(top) || !doc[top].is_object()) {
    why = std::string("not a Yahoo ") + top + " answer";
    return true;
  }
  const OJ &t = doc[top];
  if(t.contains("error") && !t["error"].is_null()) {
    const OJ &e = t["error"];
    why = "Yahoo: " + (e.is_object() ? e.value("description", e.value("code", std::string("error"))) : e.dump());
    return true;
  }
  return false;
}
// a quoteSummary value: {"raw": x, "fmt": ...} -> x; {} -> null
OJ plain(const OJ &v) {
  if(v.is_object()) {
    if(v.contains("raw")) return v["raw"];
    if(v.empty()) return nullptr;
  }
  return v;
}
}  // namespace

bool parse_chart(const std::string &body, const std::string &adjustment, bool daily, std::vector<OJ> &records, std::string &why) {
  OJ doc = OJ::parse(body, nullptr, false);
  if(doc.is_discarded()) {
    why = "Yahoo chart: not JSON";
    return false;
  }
  if(yahoo_error(doc, "chart", why)) return false;
  const OJ &res = doc["chart"]["result"];
  if(!res.is_array() || res.empty() || !res[0].is_object()) {
    why = "Yahoo chart: no result";
    return false;
  }
  const OJ &r0 = res[0];
  if(!r0.contains("timestamp")) return true;   // no bars in the range
  const OJ &ts = r0["timestamp"];
  const OJ &ind = r0.value("indicators", OJ::object());
  if(!ts.is_array() || !ind.contains("quote") || !ind["quote"].is_array() || ind["quote"].empty()) {
    why = "Yahoo chart: no quote rows";
    return false;
  }
  const OJ &q = ind["quote"][0];
  OJ none = OJ::array();
  const OJ &adj = ind.contains("adjclose") && ind["adjclose"].is_array() && !ind["adjclose"].empty() ? ind["adjclose"][0].value("adjclose", none) : none;
  const OJ &O = q.value("open", none), &H = q.value("high", none), &L = q.value("low", none), &C = q.value("close", none),
           &V = q.value("volume", none);
  for(size_t i = 0; i < ts.size(); i++) {
    double o, h, l, c, v = 0, a;
    if(!ts[i].is_number() || !num_at(O, i, o) || !num_at(H, i, h) || !num_at(L, i, l) || !num_at(C, i, c)) continue;
    num_at(V, i, v);
    if(adjustment == "all" && c != 0 && num_at(adj, i, a)) {
      double k = a / c;
      o *= k;
      h *= k;
      l *= k;
      c = a;
    }
    Ts t = ts[i].get<Ts>();
    if(daily) t = cal::from_et(cal::civil_from_days(et_day(t)), 0);
    OJ rec = OJ::object();
    rec["t"] = iso_utc(t);
    rec["o"] = o;
    rec["h"] = h;
    rec["l"] = l;
    rec["c"] = c;
    rec["v"] = static_cast<long long>(std::llround(v));
    records.push_back(rec);
  }
  return true;
}

bool parse_quotes(const std::string &body, std::vector<OJ> &rows, std::string &why) {
  OJ doc = OJ::parse(body, nullptr, false);
  if(doc.is_discarded()) {
    why = "Yahoo quote: not JSON";
    return false;
  }
  if(yahoo_error(doc, "quoteResponse", why)) return false;
  const OJ &res = doc["quoteResponse"].value("result", OJ::array());
  for(const auto &r : res)
    if(r.is_object()) rows.push_back(r);
  return true;
}

bool parse_summary(const std::string &body, OJ &info, std::string &why) {
  OJ doc = OJ::parse(body, nullptr, false);
  if(doc.is_discarded()) {
    why = "Yahoo quoteSummary: not JSON";
    return false;
  }
  if(yahoo_error(doc, "quoteSummary", why)) return false;
  const OJ &res = doc["quoteSummary"]["result"];
  if(!res.is_array() || res.empty() || !res[0].is_object()) {
    why = "Yahoo quoteSummary: no result";
    return false;
  }
  info = OJ::object();
  for(auto m = res[0].begin(); m != res[0].end(); ++m) {
    if(!m.value().is_object()) continue;
    for(auto f = m.value().begin(); f != m.value().end(); ++f) {
      OJ v = plain(f.value());
      if(v.is_null() || v.is_object() || v.is_array()) continue;
      if(!info.contains(f.key()) || info[f.key()].is_null()) info[f.key()] = v;
    }
  }
  return true;
}

bool parse_screen(const std::string &body, std::vector<OJ> &quotes, std::string &why) {
  OJ doc = OJ::parse(body, nullptr, false);
  if(doc.is_discarded()) {
    why = "Yahoo screen: not JSON";
    return false;
  }
  if(yahoo_error(doc, "finance", why)) return false;
  const OJ &res = doc["finance"]["result"];
  if(!res.is_array() || res.empty() || !res[0].is_object()) {
    why = "Yahoo screen: no result";
    return false;
  }
  for(const auto &q : res[0].value("quotes", OJ::array()))
    if(q.is_object()) quotes.push_back(q);
  return true;
}

bool parse_options(const std::string &body, OJ &chain, std::string &why) {
  OJ doc = OJ::parse(body, nullptr, false);
  if(doc.is_discarded()) {
    why = "Yahoo options: not JSON";
    return false;
  }
  if(yahoo_error(doc, "optionChain", why)) return false;
  const OJ &res = doc["optionChain"]["result"];
  if(!res.is_array() || res.empty() || !res[0].is_object()) {
    why = "Yahoo options: no result";
    return false;
  }
  chain = OJ::object();
  chain["expirations"] = res[0].value("expirationDates", OJ::array());
  OJ calls = OJ::array(), puts = OJ::array();
  const OJ &opts = res[0].value("options", OJ::array());
  if(opts.is_array() && !opts.empty() && opts[0].is_object()) {
    calls = opts[0].value("calls", OJ::array());
    puts = opts[0].value("puts", OJ::array());
  }
  chain["calls"] = calls;
  chain["puts"] = puts;
  return true;
}

}  // namespace osa::market
