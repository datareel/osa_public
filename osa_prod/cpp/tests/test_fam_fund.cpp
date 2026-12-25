// SPDX-License-Identifier: GPL-3.0-or-later
// The FAM company fundamentals cache (CHANGELOG A70, docs/market_data.md "FAM company fundamentals"):
// tests/fixtures/fam_fund_2026-12-14, no network.
//   hold_features/  the old OSA's recorded FAM reads (automate/tests/hold_features/fam: the profile, splits, balance and
//                   income answers of 6 companies, the Nasdaq split calendar) and the sha256 of every cache entry
//                   the old OSA's osa_fam_hold wrote from them (4 cases): BYTE-EQUAL (the entry text after its epoch)
//   http/           the old OSA's recorded per-ticker reads (automate/tests/ticker_reader/http: AAPL and the synthetic
//                   TAGX; Finviz row, Alpaca corporate actions, SEC company_tickers / companyfacts): the profile keys
//                   and the EDGAR statements as the old OSA's run_osa_ticker_reader_tests.sh checks them
//   cache/          7 real the old OSA cache entries of 12/14 (Strong, Fair, Toxic, Limited data, Poor / At risk):
//                   FIELD-EQUAL rescore (the checks byte-equal, the score fields and the non split signals equal)
// and the service on recorded answers: paid primary, the free fallback a FAIL with an alert, the output root, the
// age gate.
#include <cmath>
#include <filesystem>
#include <fstream>
#include <set>
#include <sstream>

#include "audit_chain.h"
#include "calendar.h"
#include "fam_fund.h"
#include "json_io.h"
#include "market_fetch.h"
#include "market_json.h"
#include "market_yahoo.h"
#include "provider_chain.h"
#include "sources/sources.h"
#include "test_main.h"

namespace osa::market {
std::vector<std::vector<std::string>> csv_rows(const std::string &text);   // market_feed.cpp
}

using namespace osa::market::famfund;   // its J is the ordered json (osa::J is not: not both in scope)
using osa::atomic_write;
using osa::read_text;
using osa::Ts;
using osa::market::csv_rows;
using osa::market::py_dumps;
using osa::market::RecordedFetcher;
using osa::market::YahooGate;
namespace audit = osa::audit;
namespace cal = osa::cal;
namespace data = osa::data;
namespace news = osa::news;
namespace sources = osa::market::sources;

namespace {
const std::string FIX = std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/fixtures/fam_fund_2026-12-14/";
std::string fx(const std::string &name) {
  std::string t;
  read_text(FIX + name, t);
  return t;
}
J jfx(const std::string &name) { return J::parse(fx(name)); }
// a written file as the ordered json (its key order kept)
bool read_json(const std::string &path, J &out) {
  std::string t;
  if(!read_text(path, t)) return false;
  out = J::parse(t, nullptr, false);
  return !out.is_discarded();
}

// a recorded company: key -> answer (profile, splits, balance, income)
std::map<std::string, J> answers(const std::string &sym) {
  std::map<std::string, J> m;
  std::istringstream in(fx("hold_features/" + sym + ".jsonl"));
  std::string line;
  while(std::getline(in, line))
    if(!line.empty()) {
      J d = J::parse(line);
      m[d["key"].get<std::string>()] = d["answer"];
    }
  return m;
}

// osa_fam_hold --fetch-funds-only on the recorded reads (no Finviz token: no export tables), --now 2026-11-20T13:00:00
std::string case_sums(double min_coverage, bool include_etfs, bool split_cal) {
  Day today = day_of_ymd(2026, 11, 20);
  std::map<std::string, SplitEntry> calendar;
  if(split_cal) calendar = split_calendar(nasdaq_split_rows(jfx("hold_features/sources.json")["nasdaq"]), today);
  CompanyOptions o;
  o.min_coverage = min_coverage;
  o.include_etfs = include_etfs;
  std::map<std::string, std::string> files;   // sorted as LC_ALL=C ls
  for(const char *s : {"ACB", "STRONG", "WEAK", "PARTIAL", "SPY", "TOXIC"}) {
    auto a = answers(s);
    ToxicInputs in;
    in.splits = [&]() -> std::optional<std::vector<std::pair<std::string, J>>> {
      std::vector<std::pair<std::string, J>> out;
      for(auto &x : a["splits"]["splits"]) out.push_back({pystr(x[0]), x[1]});
      return out;
    };
    in.statements = [&]() -> std::optional<std::pair<Statement, Statement>> {
      return std::make_pair(statement_of(a["balance"]["statement"]), statement_of(a["income"]["statement"]));
    };
    J info = a["profile"]["info"].is_object() ? a["profile"]["info"] : J::object();
    std::optional<SplitEntry> cal;
    if(calendar.count(s)) cal = calendar[s];
    try {
      J got = company(s, J(), info, today, "2026-11-20 13:00:00", cal, in, o);
      std::string text = entry_text(1795204800.123, got);
      std::string head = "{\"epoch\": 1795204800.123, ";
      CHECK(text.rfind(head, 0) == 0);
      files[std::string(s) + ".json"] = "{" + text.substr(head.size());
    } catch(const Skipped &) {
    }
  }
  std::string out;
  for(auto &kv : files) out += (out.empty() ? "" : "\n") + audit::sha256_hex(kv.second) + "  " + kv.first;
  return out;
}
std::string strip_nl(std::string s) {
  while(!s.empty() && (s.back() == '\n' || s.back() == '\r')) s.pop_back();
  return s;
}

data::ChainConfig chain_cfg() {
  data::ProvidersConfig pc;
  std::vector<std::string> errs;
  data::load_providers_file(std::string(OSA_BUILD_REPO) + "/etc/providers.json", pc, errs);
  data::ChainConfig c = pc.services["fundamentals"];
  c.service = "fundamentals_fam";
  return c;
}
std::string osa_owner(const std::string &name) {
  std::string prod_root = osa_test::scratch(name);
  atomic_write(prod_root + "/etc/feeds_owner.json", R"({"schema": "feeds_owner/1", "owner": "osa"})");
  return prod_root;
}
size_t alerts_with(const std::string &prod_root, const std::string &key) {
  size_t n = 0;
  std::ifstream f(prod_root + "/var/alerts.jsonl");
  std::string line;
  while(std::getline(f, line)) {
    J a = J::parse(line, nullptr, false);
    if(a.is_object() && a.value("key", "") == key) n++;
  }
  return n;
}
std::map<std::string, std::string> finviz_row_of(const std::string &csv_text, const std::string &sym) {
  auto rows = csv_rows(csv_text);
  std::map<std::string, std::string> m;
  for(size_t k = 1; k < rows.size(); k++) {
    std::map<std::string, std::string> r;
    for(size_t i = 0; i < rows[0].size() && i < rows[k].size(); i++) r[rows[0][i]] = rows[k][i];
    if(r["Ticker"] == sym) return r;
  }
  return m;
}
const Ts READER_NOW = 1795186800;   // the ticker reader fixtures' clock (2026-11-20 US Eastern)
Day reader_today() {
  auto et = cal::to_et(READER_NOW);
  return day_of_ymd(et.date.y, et.date.m, et.date.d);
}
const char *const kModules = "financialData,defaultKeyStatistics,summaryDetail,price,assetProfile,quoteType";
std::string url_of(news::Request r) {
  for(auto &p : r.params)
    if(p.second == "{crumb}") p.second = "TESTCRUMB";
  return news::full_url(r);
}
}  // namespace

// ---- (A) byte-equal: the old OSA's recorded cache entries, every case of run_osa_hold_features_tests.sh group_fam
TEST(hold_features_default_byte_equal) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}
TEST(hold_features_min_coverage_byte_equal) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}
TEST(hold_features_include_etfs_byte_equal) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}
TEST(hold_features_no_split_calendar_byte_equal) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}
TEST(toxic_split_history_counts) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- (B) osa_ticker_reader's profile, splits and EDGAR reads (run_osa_ticker_reader_tests.sh)
TEST(profile_from_finviz_row_and_alpaca_split) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}
TEST(edgar_profile_and_statements) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}
TEST(key_fill_only_missing_groups) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- (C) field-equal: the old OSA's real cache entries of 12/14 rescored from their own fundamentals
TEST(real_cache_entries_rescore_field_equal) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- the service on recorded answers
namespace {
void add_finviz(RecordedFetcher &rf) {
  for(const char *t : {"overview", "valuation", "financial", "ownership"})
    for(const char *ex : {"exch_nasd", "exch_nyse", "exch_amex"})
      rf.add(news::full_url(sources::export_request(sources::view_code(t), std::string(ex) + ",sh_avgvol_o50,geo_usa", "", "")),
             fx("http/finviz_AAPL.csv"));
  rf.add(news::full_url(sources::ticker_export_request("AAPL")), fx("http/finviz_AAPL.csv"));
  rf.add(news::full_url(sources::ticker_export_request("TAGX")), fx("http/finviz_TAGX.csv"));
  rf.add(news::full_url(sources::sec_company_tickers_request()), fx("http/sec_company_tickers.json"));
  rf.add(news::full_url(sources::sec_companyfacts_request(320193)), fx("http/sec_facts_AAPL.json"));
  rf.add(news::full_url(sources::sec_companyfacts_request(9999999)), fx("http/sec_facts_TAGX.json"));
  rf.add(news::full_url(sources::corporate_actions_request("AAPL", "1990-01-01", "2027-02-18", "")), fx("http/alpaca_splits_AAPL.json"));
}
}  // namespace

TEST(request_urls_as_old_osa) {
  // the old OSA's recorded URLs (automate/tests/ticker_reader/http/index.txt), the key placeholders in place of keys
  std::string cols;
  for(int i = 0; i <= 160; i++) cols += (i ? "%2C" : "") + std::to_string(i);
  CHECK_EQ(news::full_url(sources::ticker_export_request("AAPL")),
           "https://elite.finviz.com/export?v=152&t=AAPL&c=" + cols + "&auth={key:auth_token}");   // no-feeds-ok; public-endpoint: Finviz (test)
  CHECK_EQ(news::full_url(sources::corporate_actions_request("AAPL", "1990-01-01", "2027-02-18", "")),
           std::string("https://data.alpaca.markets/v1/corporate-actions?symbols=AAPL&types=forward_split%2Creverse_split&start=1990-01-01&end=2027-02-18&limit=1000"));   // no-feeds-ok; public-endpoint: Alpaca (test)
  CHECK_EQ(news::full_url(sources::sec_companyfacts_request(320193)), std::string("https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json"));   // public-endpoint: SEC EDGAR (test)
  CHECK(sources::corporate_actions_request("BRK.B", "1990-01-01", "2027-02-18", "").url.empty());   // the old OSA: no ".X" symbol
  CHECK(sources::corporate_actions_request("^GSPC", "1990-01-01", "2027-02-18", "").url.empty());
  CHECK_EQ(sources::corporate_actions_request("BRK-B", "1990-01-01", "2027-02-18", "").params[0].second, std::string("BRK.B"));
  for(auto &h : sources::sec_companyfacts_request(1).headers)
    if(h.first == "User-Agent") CHECK_EQ(h.second, std::string("{key:user_agent}"));   // the contact comes from the key store only
}

TEST(cycle_paid_primary_writes_the_cache) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(cycle_free_fallback_is_a_fail) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A241: a company missing from the paid answer (XPON is not in the Finviz Elite export) goes to the next provider of
// the chain, yfinance, at most fallback_max a cycle, and the company's cache entry is written from the backup's profile.
// 12/24: a paid partial of a few is a WARN naming them (status.json "partial", alert provider_partial:fundamentals_fam at
// warn); one left unanswered the next cycle too is a FAIL (error), as is a cycle with many left out
TEST(cycle_paid_partial_goes_to_the_backup_per_company_warns_then_fails) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(cycle_held_while_old_osa_owns_the_feeds) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST_MAIN()
