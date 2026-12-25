// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_fetch.h"

#include <algorithm>
#include <fstream>
#include <regex>
#include <set>
#include <sstream>

#include <ctime>

#include "json_io.h"
#include "market_yahoo.h"
#include "provider_chain.h"
#include "sources/sources.h"

namespace osa::market {

bool osa_owns_feeds(const std::string &prod_data, std::string &why) {
  // the shared feeds-owner guard (cpp/src/data/provider_chain.h, docs/data_providers.md)
  data::FeedsOwner o = data::read_feeds_owner(prod_data);
  if(!o.osa()) {
    why = std::string(data::kFeedsHeld) + (o.error.empty() ? "" : "; " + o.error) + ": osa_prod fetches nothing";
    return false;
  }
  return true;
}

bool job_enabled(const std::string &jobs_json, const std::string &job) {
  J j;
  if(!read_json(jobs_json, j) || !j.contains("jobs") || !j["jobs"].is_array()) return false;
  for(const auto &x : j["jobs"])
    if(x.is_object() && x.value("name", std::string()) == job) return x.value("enabled", false) == true;
  return false;
}

bool live_allowed(const std::string &prod_data, const std::string &jobs_json, const std::string &job, bool live, std::string &why) {
  if(!live) {
    why = "a market fetch needs --live (and the job " + job + " enabled, and osa_prod the feeds owner)";
    return false;
  }
  if(!job_enabled(jobs_json, job)) {
    why = "the job " + job + " is not enabled in " + jobs_json + " (every market job stays disabled until the owner's takeover)";
    return false;
  }
  return osa_owns_feeds(prod_data, why);
}

bool RecordedFetcher::load(const std::string &dir, std::string *why) {
  std::ifstream in(dir + "/index.tsv");
  if(!in) {
    if(why) *why = "no " + dir + "/index.tsv";
    return false;
  }
  std::string line;
  while(std::getline(in, line)) {
    if(line.empty() || line[0] == '#') continue;
    size_t tab = line.find('\t');
    if(tab == std::string::npos) continue;
    std::string body;
    if(!read_text(dir + "/" + line.substr(0, tab), body)) {
      if(why) *why = "cannot read " + dir + "/" + line.substr(0, tab);
      return false;
    }
    answers_[line.substr(tab + 1)] = {200, body};
  }
  return true;
}

news::Response RecordedFetcher::get(const news::Request &r) {
  std::string url = news::full_url(r);
  asked.push_back(url);
  auto it = answers_.find(url);
  if(it == answers_.end()) return news::Response{0, "", "no recorded answer"};
  return news::Response{it->second.first, it->second.second, it->second.first == 200 ? "" : "HTTP " + std::to_string(it->second.first)};
}

namespace {
std::string invalid_symbol_of(const std::string &body) {
  static const std::regex re("invalid symbol: ([^\"\\s,]+)");
  std::smatch m;
  return std::regex_search(body, m, re) ? m[1].str() : "";
}

// one chunk at Yahoo: one chart per symbol (the answered ones are kept); true when every symbol answered. A symbol
// Yahoo does not know (HTTP 404) is not a failure: it is missing.
bool fetch_chunk_yahoo(news::Fetcher &f, const std::vector<std::string> &keys, const BarsQuery &q, std::map<std::string, std::vector<OJ>> &raw,
                       std::string &error, int &requests) {
  std::string iv = yahoo_interval(q.timeframe);
  if(iv.empty()) {
    error = "yfinance: no Yahoo interval for " + q.timeframe;
    return false;
  }
  Ts end = q.end ? q.end : q.now ? q.now : static_cast<Ts>(std::time(nullptr));
  bool daily = q.timeframe == "1Day", prepost = !daily && (q.lo < 570 || q.hi > 960);
  bool all = true;
  for(const auto &k : keys) {
    std::string ysym = k;
    for(auto &c : ysym)
      if(c == '.') c = '-';   // Yahoo's class shares: BRK-B
    news::Response resp = f.get(sources::yahoo_chart_request(ysym, iv, q.start, end, prepost));
    requests++;
    if(resp.status == 404) continue;
    std::vector<OJ> recs;
    std::string why;
    if(resp.status != 200) {
      all = false;
      error = "yfinance: " + (resp.status ? "HTTP " + std::to_string(resp.status) : resp.error);
      if(resp.status == 0 || resp.status == 429) break;   // the gate stopped (cap, 429) or no answer: stop asking
      continue;
    }
    if(!parse_chart(resp.body, q.adjustment, daily, recs, why)) {
      all = false;
      error = "yfinance: " + why;
      continue;
    }
    auto &v = raw[k];
    v.insert(v.end(), recs.begin(), recs.end());
  }
  return all;
}

// one chunk at one source: every page or nothing; true when answered
bool fetch_chunk(news::Fetcher &f, const std::string &source, std::vector<std::string> &keys, const BarsQuery &q,
                 std::map<std::string, std::vector<OJ>> &raw, std::set<std::string> &invalid, std::string &error, int &requests) {
  if(source == "yfinance") return fetch_chunk_yahoo(f, keys, q, raw, error, requests);
  for(int attempt = 0; attempt < 6 && !keys.empty(); attempt++) {
    std::map<std::string, std::vector<OJ>> got;
    std::string token, why;
    bool ok = true;
    std::string bad;
    for(int page = 0; page < 200; page++) {
      news::Request r = sources::bars_request(source, keys, q.timeframe, q.start, q.end, q.adjustment, token);
      news::Response resp = f.get(r);
      requests++;
      if(resp.status != 200) {
        ok = false;
        error = source + ": " + (resp.status ? "HTTP " + std::to_string(resp.status) + " " + resp.body.substr(0, 200) : resp.error);
        if(resp.status == 400) bad = invalid_symbol_of(resp.body);
        break;
      }
      if(!parse_bars_page(resp.body, got, token, why)) {
        ok = false;
        error = source + ": " + why;
        break;
      }
      if(token.empty()) break;
    }
    if(ok) {
      for(auto &kv : got) {
        auto &v = raw[kv.first];
        v.insert(v.end(), kv.second.begin(), kv.second.end());
      }
      return true;
    }
    auto it = std::find(keys.begin(), keys.end(), bad);
    if(bad.empty() || it == keys.end()) return false;
    invalid.insert(bad);   // again without it
    keys.erase(it);
  }
  return keys.empty();
}
}  // namespace

BarsResult fetch_bars(news::Fetcher &f, const std::vector<std::string> &chain, const BarsQuery &q) {
  BarsResult out;
  std::map<std::string, std::vector<std::string>> names;   // api symbol -> caller symbols
  std::vector<std::string> keys;
  for(const auto &s : q.symbols) {
    std::string a = api_symbol(s);
    if(a.empty()) {
      out.missing.push_back(s);
      continue;
    }
    if(!names.count(a)) keys.push_back(a);
    names[a].push_back(s);
  }
  std::map<std::string, std::vector<OJ>> raw;
  std::set<std::string> invalid;
  size_t chunk = q.chunk ? q.chunk : 100;
  for(size_t i = 0; i < keys.size(); i += chunk) {
    std::vector<std::string> part(keys.begin() + static_cast<long>(i), keys.begin() + static_cast<long>(std::min(keys.size(), i + chunk)));
    bool answered = false;
    for(const auto &src : chain) {
      std::vector<std::string> ck = part;
      std::string err;
      if(fetch_chunk(f, src, ck, q, raw, invalid, err, out.requests)) {
        out.by_source[src]++;
        answered = true;
        break;
      }
      out.error = err;
      out.failed_by_source[src]++;
      out.error_by_source[src] = err;
    }
    if(!answered) out.failed++;
  }
  for(const auto &b : invalid)
    for(const auto &s : names[b]) out.invalid.push_back(s);
  for(const auto &k : keys) {
    auto it = raw.find(k);
    std::vector<RawBar> bars;
    if(it != raw.end()) bars = to_bars(it->second, q.frame, q.lo, q.hi, q.volume_int);
    for(const auto &s : names[k]) {
      if(bars.empty()) out.missing.push_back(s);
      else out.bars[s] = bars;
    }
  }
  return out;
}

void SourceTally::add(const BarsResult &r) {
  for(auto &kv : r.by_source) answered[kv.first] += kv.second;
  for(auto &kv : r.failed_by_source) failed[kv.first] += kv.second;
  for(auto &kv : r.error_by_source) error[kv.first] = kv.second;
}

std::map<std::string, data::Attempt> SourceTally::attempts() const {
  std::map<std::string, data::Attempt> out;
  for(auto &kv : answered) out[kv.first] = data::Attempt{true, ""};
  for(auto &kv : failed) {
    auto it = error.find(kv.first);
    out[kv.first] = data::Attempt{false, std::to_string(kv.second) + " part(s) failed: " + (it != error.end() ? it->second : "no answer")};
  }
  return out;
}

}  // namespace osa::market
