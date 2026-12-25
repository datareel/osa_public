// SPDX-License-Identifier: GPL-3.0-or-later
// sip_picks_feed.cpp: the Finviz hot picks feed after a SIP run (sip_picks_feed.h, A196)
#include "sip_picks_feed.h"

#include <cmath>
#include <map>
#include <memory>

#include "json_io.h"
#include "lists_common.h"
#include "sip_etf.h"

namespace osa::market::gather {

namespace P = lists::picks;

namespace {

double num_of(const OJ &o, const char *k, double d) {
  auto it = o.find(k);
  return it != o.end() && it->is_number() ? it->get<double>() : d;
}

std::vector<std::string> tickers_of(const OJ &o, const char *k) {
  std::vector<std::string> v;
  auto it = o.find(k);
  if(it != o.end() && it->is_array())
    for(auto &t : *it)
      if(t.is_string()) v.push_back(t.get<std::string>());
  return v;
}

std::string str_of(const OJ &o, const char *k) {
  auto it = o.find(k);
  return it != o.end() && it->is_string() ? it->get<std::string>() : "";
}

}  // namespace

bool has_finviz_rows(const screens::DFrame &gainers) {
  for(auto &r : gainers.rows)
    if(screens::cstr(r, "Source").rfind("Finviz", 0) == 0) return true;
  return false;
}

std::vector<P::Gainer> feed_gainers(const screens::DFrame &gainers, const std::string &phase, bool finviz_only) {
  std::vector<P::Gainer> rows;
  for(auto &r : gainers.rows) {
    if(finviz_only && screens::cstr(r, "Source").rfind("Finviz", 0) != 0) continue;   // the old OSA's feed read Finviz's export only
    P::Gainer g;
    g.ticker = screens::cstr(r, "Ticker");
    g.company = screens::cstr(r, "Company");
    g.industry = screens::cstr(r, "Industry");
    g.country = screens::cstr(r, "Country");
    g.price = screens::cnum(r, "Price");
    g.change = screens::cnum(r, "Change");
    g.volume = phase == "post" && r.contains("AH_Volume") ? screens::cnum(r, "AH_Volume") : screens::cnum(r, "Volume");
    rows.push_back(g);
  }
  return P::rank_gainers(rows);
}

P::FeedRules feed_rules(const OJ &settings, const OJ &news_hot, const std::string &candidates_csv) {
  OJ sip = OJ::object();
  if(settings.contains("model_params") && settings["model_params"].is_object() && settings["model_params"].contains("sip") &&
     settings["model_params"]["sip"].is_object())
    sip = settings["model_params"]["sip"];
  P::FeedRules rules;
  rules.max = static_cast<long long>(num_of(sip, "finviz_picks_max", 5));
  rules.min_change = num_of(sip, "finviz_picks_min_change", 0.10);
  double mp = num_of(sip, "finviz_picks_min_price", -1.0);
  double min_price = mp >= 0 ? mp : num_of(settings, "gainers_min_price", 0.0);
  double min_dv = num_of(sip, "finviz_picks_min_dollar_volume", 1e6);
  auto etf = std::make_shared<sip::EtfRule>();
  etf->pool = tickers_of(sip, "etf_pool_3x");
  etf->allowlist = tickers_of(sip, "etf_allowlist");
  etf->denylist = tickers_of(sip, "etf_denylist");
  if(settings.contains("etf_overrides") && settings["etf_overrides"].is_object()) etf->overrides = settings["etf_overrides"];
  etf->set_allowed(settings.contains("etf_effective") ? settings["etf_effective"] : OJ(nullptr), num_of(sip, "etf_max_age_hours", 36));
  // fresh down news: the run's news hot entries (rating_after, else rating), then the candidates' news ratings
  auto down = std::make_shared<std::map<std::string, std::string>>();
  if(news_hot.is_array())
    for(auto &e : news_hot) {
      if(!e.is_object() || str_of(e, "symbol").empty()) continue;
      std::string rt = str_of(e, "rating_after");
      if(rt.empty()) rt = str_of(e, "rating");
      if(rt == "down_lot" || rt == "dumped") (*down)[str_of(e, "symbol")] = rt;
    }
  lists::Csv c = lists::parse_csv(candidates_csv);
  int ct = c.col("Ticker");
  for(size_t r = 0; ct >= 0 && r < c.rows.size(); r++)
    for(const char *k : {"News_Hot_Rating", "News_Rating"}) {
      std::string v = c.cell(r, c.col(k)), t = c.cell(r, ct);
      if((v == "down_lot" || v == "dumped") && !down->count(t)) (*down)[t] = v;
    }
  rules.why_not = [min_price, min_dv, etf, down](const P::Gainer &g) -> std::string {
    if(!(g.price > 0) || g.price < min_price)
      return "price " + (std::isnan(g.price) ? std::string("nan") : lists::py_float(g.price)) + " under " + lists::fmt("%.2f", min_price);
    if(std::isnan(g.volume)) return "no volume";
    double dv = g.price * g.volume;
    if(std::isnan(dv)) return "no volume";
    if(dv < min_dv) return "dollar volume " + lists::commas0(dv) + " under " + lists::commas0(min_dv);
    sip::Row row = sip::json::object();
    row["Ticker"] = g.ticker;
    row["Company"] = g.company.empty() ? std::string("nan") : g.company;
    row["Industry"] = g.industry.empty() ? std::string("nan") : g.industry;
    std::string why = etf->exclusion(row);
    if(!why.empty()) return why;
    auto d = down->find(g.ticker);
    if(d != down->end()) return d->second + " news";
    return "";
  };
  return rules;
}

OJ after_run(const std::string &out_root, const std::string &data_root, const screens::DFrame &gainers, const std::string &phase,
             const OJ &settings, const std::string &inputs_dir, Ts now) {
  OJ out = OJ::object();
  try {
    auto sw = P::feed_switch(out_root + "/var/osa_sip_run_cpp");
    if(!sw.first) {
      out["off"] = sw.second;
      return out;
    }
    // no Finviz gainers rows: the screen did not answer (or the backup answered), so the top is not known; the feed
    // leaves its picks as they are (the old OSA's feed removed them all on an empty answer)
    if(!has_finviz_rows(gainers)) {
      out["skipped"] = "no Finviz gainers rows in this run's screen";
      return out;
    }
    std::string text, cand;
    OJ hot = OJ::array();
    if(read_text(inputs_dir + "/news_hot.json", text)) {
      OJ h = OJ::parse(text, nullptr, false);
      if(h.is_array()) hot = h;
    }
    read_text(data_root + "/var/internal/screeners/sip/reports/sip_candidates.csv", cand);
    return P::feed(out_root + "/picks", feed_gainers(gainers, phase), phase, feed_rules(settings, hot, cand), P::naive_of(now));
  } catch(const std::exception &e) {
    out = OJ::object();
    out["error"] = e.what();
    return out;
  }
}

}  // namespace osa::market::gather
