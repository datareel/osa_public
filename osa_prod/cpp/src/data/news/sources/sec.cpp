// SPDX-License-Identifier: GPL-3.0-or-later
// sec: SEC EDGAR's latest filings, market wide (the old OSA news_apis.cpp SecCurrent): one Atom request per form
// (8-K, 6-K, S-1, S-3, 424B, SC 13D, SC 13G; and SCHEDULE 13D / 13G, the names EDGAR has filed them under since
// 12/2024); an entry title "8-K - Name Inc. (0001234567) (Filer)" becomes "8-K Name Inc.: <what its items are>". The CIK -> ticker table is <osa_prod data>/news/sec/company_tickers.json (the
// SEC's own file; the first ticker of a CIK wins). The SEC asks for a User-Agent with a contact address: from the
// key store record news/sec.
#include <fstream>
#include <map>
#include <regex>
#include <sstream>

#include "news_feed_xml.h"
#include "sources.h"

namespace osa::news {
namespace {

const std::map<std::string, std::string> &item_text() {
  static const std::map<std::string, std::string> m = {
      {"1.01", "material agreement"}, {"1.02", "agreement ended"}, {"1.03", "bankruptcy"},
      {"2.01", "acquisition or sale"}, {"2.02", "results of operations"}, {"2.03", "new debt"},
      {"2.04", "debt acceleration"}, {"2.05", "restructuring costs"}, {"2.06", "impairment"},
      {"3.01", "delisting notice"}, {"3.02", "unregistered share sale"}, {"3.03", "holder rights changed"},
      {"4.01", "auditor change"}, {"4.02", "restatement"}, {"5.01", "change in control"},
      {"5.02", "officer or director change"}, {"5.03", "charter or bylaws change"}, {"5.07", "shareholder vote"},
      {"7.01", "Reg FD disclosure"}, {"8.01", "other events"}, {"9.01", "exhibits"}};
  return m;
}

std::vector<std::string> form_tags(const std::string &form_in, const std::vector<std::string> &items) {
  static const std::map<std::string, std::vector<std::string>> item_tags = {
      {"2.02", {"Earnings"}}, {"1.01", {"Product"}}, {"2.01", {"M&A"}}, {"5.01", {"M&A"}},
      {"5.02", {"Management"}}, {"3.01", {"Regulatory"}}, {"4.02", {"Regulatory"}}, {"1.03", {"Legal"}},
      {"2.03", {"Capital"}}, {"3.02", {"Capital", "Offering"}}};
  std::string form = upper(form_in);
  std::vector<std::string> tags;
  bool offering = false;
  for(auto p : {"S-1", "S-3", "424B1", "424B3", "424B4", "424B5"})
    if(form.rfind(p, 0) == 0) offering = true;
  if(offering) tags = {"Capital", "Offering"};
  else if(form.rfind("424B", 0) == 0) tags.push_back("Capital");
  if(form.rfind("SC 13", 0) == 0 || form.rfind("SCHEDULE 13", 0) == 0) tags.push_back("13D");
  for(const auto &i : items) {
    auto it = item_tags.find(i);
    if(it == item_tags.end()) continue;
    for(const auto &t : it->second)
      if(std::find(tags.begin(), tags.end(), t) == tags.end()) tags.push_back(t);
  }
  return tags;
}

std::string what_of(const std::vector<std::string> &items) {
  std::vector<std::string> w;
  for(const auto &i : items) {
    if(i == "9.01") continue;
    auto it = item_text().find(i);
    w.push_back(it != item_text().end() ? it->second : "item " + i);
  }
  return join(w, ", ");
}

std::string ws_join(const std::string &s) {
  std::istringstream in(s);
  std::string w, o;
  while(in >> w) o += (o.empty() ? "" : " ") + w;
  return o;
}

struct Sec : NewsSource {
  std::map<long long, std::string> by_cik;
  Sec() {
    settings.poll_sec = 30;   // the old OSA SecCurrent poll_sec 30 (A113): one run of the every-minute job polls twice
    settings.stale_min = 60;
    settings.backoff_cap_sec = 1800;
  }
  std::string name() const override { return "sec"; }
  std::string title() const override { return "SEC EDGAR latest filings (market wide)"; }
  SourceKind kind() const override { return SourceKind::MarketWide; }
  void set_data_root(const std::string &root) override {
    std::ifstream f(root + "/news/sec/company_tickers.json", std::ios::binary);
    std::stringstream ss;
    ss << f.rdbuf();
    OJ doc = OJ::parse(ss.str(), nullptr, false);
    by_cik.clear();
    auto row = [&](const OJ &r) {
      if(!r.is_object() || !r.contains("cik_str") || !r.contains("ticker") || !r["ticker"].is_string()) return;
      long long cik = 0;
      if(r["cik_str"].is_number()) cik = r["cik_str"].get<long long>();
      else if(r["cik_str"].is_string()) cik = std::atoll(r["cik_str"].get<std::string>().c_str());
      if(cik > 0) by_cik.emplace(cik, upper(r["ticker"].get<std::string>()));
    };
    if(doc.is_object())
      for(const auto &kv : doc.items()) row(kv.value());
    else if(doc.is_array())
      for(const auto &r : doc) row(r);
  }
  std::vector<Request> requests(const std::vector<std::string> &, Ts since, Ts) const override {
    std::vector<Request> out;
    for(const char *form : {"8-K", "6-K", "S-1", "S-3", "424B", "SC 13D", "SC 13G", "SCHEDULE 13D", "SCHEDULE 13G"}) {
      Request r;
      r.source = name();
      r.label = "www.sec.gov";
      r.url = "https://www.sec.gov/cgi-bin/browse-edgar";   // public-endpoint: SEC EDGAR
      r.params = {{"action", "getcurrent"}, {"type", form}, {"company", ""}, {"dateb", ""}, {"owner", "include"},
                  {"start", "0"}, {"count", "100"}, {"output", "atom"}};
      r.headers = {{"User-Agent", "{key:user_agent}"}};
      r.key_record = "news/sec";
      r.since = since;
      out.push_back(r);
    }
    return out;
  }
  ParseResult parse(const Request &, const std::string &body, Ts now) const override {
    static const std::regex title_re(R"(^(.+?) - (.+?) \((\d{10})\) \(([^)]+)\))");
    static const std::regex form_re(R"(^(8-K|6-K|S-1|S-3|424B\d?|SC 13[DG]|SCHEDULE 13[DG])(/A)?$)");
    static const std::regex tag_re(R"(<[^>]+>)");
    static const std::regex item_re(R"(Item (\d\.\d\d))");
    ParseResult res;
    std::vector<OJ> entries;
    try {
      entries = parse_feed(body);
    } catch(const std::exception &e) {
      return ParseResult{false, std::string("sec: ") + e.what(), {}};
    }
    if(by_cik.empty() && !entries.empty()) return ParseResult{false, "sec: no company_tickers.json (CIK -> ticker)", {}};
    for(const auto &e : entries) {
      std::smatch m;
      std::string t = fget(e, "title");
      if(!std::regex_search(t, m, title_re)) continue;
      std::string form = strip(m[1].str());
      if(!std::regex_match(upper(form), form_re)) continue;
      auto it = by_cik.find(std::atoll(m[3].str().c_str()));
      if(it == by_cik.end() || it->second.empty()) continue;
      std::string summary = std::regex_replace(fget(e, "summary"), tag_re, " ");
      std::vector<std::string> items;
      for(auto i = std::sregex_iterator(summary.begin(), summary.end(), item_re); i != std::sregex_iterator(); ++i) items.push_back((*i)[1].str());
      std::string what = what_of(items);
      std::string title = form + " " + py_title(m[2].str()) + (what.empty() ? "" : ": " + what);
      auto tags = form_tags(form, items);
      OJ extra = OJ::object();
      extra["form"] = form;
      extra["role"] = m[4].str();
      auto item = make_item("sec", title, When::of_text(fget(e, "time")), {it->second}, fget(e, "link"), ws_join(summary),
                            "SEC EDGAR", "filing", &tags, now, extra);
      if(item) {
        item->source_id = fget(e, "id");
        res.items.push_back(*item);
      }
    }
    return res;
  }
};
}  // namespace
std::unique_ptr<NewsSource> make_sec() { return std::make_unique<Sec>(); }
}  // namespace osa::news
