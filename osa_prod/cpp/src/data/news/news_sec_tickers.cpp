// SPDX-License-Identifier: GPL-3.0-or-later
#include "news_sec_tickers.h"

#include <sys/stat.h>

#include <filesystem>

#include "json_io.h"

namespace osa::news {

std::string sec_tickers_path(const std::string &prod_data) { return prod_data + "/news/sec/company_tickers.json"; }

Request sec_tickers_request() {
  Request r;
  r.source = "sec";
  r.label = "www.sec.gov";
  r.url = "https://www.sec.gov/files/company_tickers.json";   // public-endpoint: SEC
  r.headers = {{"User-Agent", "{key:user_agent}"}, {"Accept", "application/json"}};
  r.key_record = "news/sec";
  r.timeout_sec = 60;
  return r;
}

size_t sec_tickers_rows(const std::string &text) {
  OJ doc = OJ::parse(text, nullptr, false);
  size_t n = 0;
  auto row = [&](const OJ &r) {
    if(r.is_object() && r.contains("cik_str") && r.contains("ticker") && r["ticker"].is_string() &&
       (r["cik_str"].is_number() || r["cik_str"].is_string()))
      n++;
  };
  if(doc.is_object())
    for(const auto &kv : doc.items()) row(kv.value());
  else if(doc.is_array())
    for(const auto &r : doc) row(r);
  return n;
}

SecTickersRefresh refresh_sec_tickers(Fetcher &f, const std::string &prod_data, Ts now, int max_age_sec, size_t min_rows, bool force) {
  SecTickersRefresh rep;
  std::string path = sec_tickers_path(prod_data), text;
  struct stat st;
  if(!force && ::stat(path.c_str(), &st) == 0 && now - static_cast<Ts>(st.st_mtime) < max_age_sec && read_text(path, text) &&
     (rep.rows = sec_tickers_rows(text)) >= min_rows) {
    rep.fresh = true;
    return rep;
  }
  rep.rows = 0;
  rep.fetched = true;
  Response r = f.get(sec_tickers_request());
  rep.status = r.status;
  if(r.status != 200) {
    rep.error = "HTTP " + std::to_string(r.status) + (r.error.empty() ? "" : ": " + r.error.substr(0, 200));
    return rep;
  }
  rep.rows = sec_tickers_rows(r.body);
  if(rep.rows < min_rows) {
    rep.error = "the answer has " + std::to_string(rep.rows) + " ticker rows (fewer than " + std::to_string(min_rows) +
                "): the old table is kept";
    return rep;
  }
  std::error_code ec;
  std::filesystem::create_directories(std::filesystem::path(path).parent_path(), ec);
  std::string why;
  rep.written = atomic_write(path, r.body, &why);
  if(!rep.written) rep.error = "not written: " + why;
  return rep;
}

}  // namespace osa::news
