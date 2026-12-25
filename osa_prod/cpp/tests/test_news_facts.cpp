// SPDX-License-Identifier: GPL-3.0-or-later
// The facts cache (osa_services news facts, cpp/src/data/news/news_facts.h, CHANGELOG A57): the old OSA's facts.json format
// (record keys and order, _from / _as_of, the float fill marks), the universe (recent SIP gainers first, the cache,
// the watch list; large companies out), the FAM cache before the chain, the provider chain `fundamentals` (the paid
// Finviz Elite table the market data service keeps; a fallback is a FAIL with an alert), the feeds-owner guard and
// the output root. Recorded files only: nothing here touches the network.
#include <sys/stat.h>
#include <utime.h>

#include <cstdlib>
#include <ctime>
#include <filesystem>

#include "json_io.h"
#include "news_facts.h"
#include "test_main.h"

using namespace osa;
using namespace osa::news;
namespace fs = std::filesystem;

static void set_owner(const std::string &prod_root, const std::string &owner) {
  atomic_write(prod_root + "/etc/feeds_owner.json", J{{"schema", "feeds_owner/1"}, {"owner", owner}}.dump() + "\n");
}
static void age(const std::string &p, double hours) {
  struct utimbuf u;
  u.actime = u.modtime = static_cast<time_t>(std::time(nullptr) - hours * 3600);
  utime(p.c_str(), &u);
}
// the old OSA's data (read only to the job): the Finviz Elite table, the gainers, the FAM cache, the watch list, the
// cache so far, the profile table
static void osa_files(const std::string &in, bool table = true) {
  if(table)
    atomic_write(in + "/var/osa_market_reader/finviz_info.csv",
                 "\"Ticker\",\"Company\",\"Sector\",\"Industry\",\"Country\",\"Market Cap\",\"P/B\",\"EPS (ttm)\",\"Shares Outstanding\","
                 "\"Shares Float\",\"Short Float\",\"Short Ratio\",\"Average Volume\",\"Price\",\"Volume\",\"Cash/sh\",\"Employees\","
                 "\"Prev Close\",\"Short Interest\",\"52-Week Range\"\n"
                 "\"ABC\",\"Abc Inc\",\"Technology\",\"Software\",\"USA\",\"50.00\",\"1.2\",\"-0.5\",\"20.00\",\"12.34\",\"12.50%\",\"2.1\","
                 "\"350.00\",\"2.50\",\"100000\",\"0.50\",\"15\",\"2.40\",\"1.54\",\"1.00 - 5.00\"\n"
                 "\"BIG\",\"Big Corp\",\"Energy\",\"Oil\",\"USA\",\"5000.00\",\"1\",\"1\",\"100.00\",\"90.00\",\"1.00%\",\"1\",\"900.00\","
                 "\"50.00\",\"1\",\"1\",\"9000\",\"50\",\"0.9\",\"40 - 60\"\n");
  atomic_write(in + "/screeners/sip/gainers/history/2026-12-14/sip_gainers.json",
               J{{"rows", J::array({J{{"Ticker", "abc"}}, J{{"Ticker", "NEW"}}, J{{"Ticker", "BIG"}}})}}.dump());
  atomic_write(in + "/var/osa_fam/fundamentals/FAMX.json",
               J{{"row", J{{"Total_Cash", 1000000}, {"Operating_Cash_Flow", -120000}, {"Float_Shares", 3000000}, {"Employees", 7}}}}.dump());
  atomic_write(in + "/news/watch.json", J{{"symbols", J{{"FAMX", J::object()}}}}.dump());
  double now = static_cast<double>(std::time(nullptr));
  atomic_write(in + "/news/facts/facts.json",
               "{\"updated\": 1.0, \"symbols\": {\"OLD\": {\"market_cap\": 1000, \"_from\": \"yahoo\", \"_as_of\": " + std::to_string(now - 3600) +
                   "}, \"FILLONLY\": {\"float_shares\": 5.0, \"float_from\": \"finviz_profile\"}}}");
  atomic_write(in + "/var/stock_market_data/finvizelite_profile_stock_table_20261214_1.csv",
               "Ticker,Company,Shares Float\nNEW,New Co,4.5M\nABC,Abc Inc,99\n");
}
static FactsOptions opts(const std::string &out, const std::string &in) {
  FactsOptions o;
  o.out = out;
  o.in = in;
  o.now = static_cast<Ts>(std::time(nullptr));
  return o;
}
static nlohmann::ordered_json facts_of(const std::string &out) {
  std::string t;
  read_text(out + "/news/facts/facts.json", t);
  return nlohmann::ordered_json::parse(t, nullptr, false);
}

TEST(held_while_old_osa_owns_the_feeds) {
  std::string root = osa_test::scratch("facts_held");
  std::string prod_root = root + "/prod_root", in = root + "/osa", out = root + "/out";
  osa_files(in);
  FactsStats st = build_facts(prod_root, OSA_BUILD_REPO, opts(out, in));
  CHECK(st.held);
  CHECK(!st.written);
  CHECK(!fs::exists(out + "/news/facts/facts.json"));
  J s;
  CHECK(read_json(prod_root + "/services/fundamentals_facts/status.json", s));
  CHECK_EQ(s.value("last_error", ""), std::string("old_osa owns the feeds (one poller per provider)"));
}

TEST(facts_from_the_paid_table_fam_and_float_fill_in_old_osas_format) {
  std::string root = osa_test::scratch("facts_ok");
  std::string prod_root = root + "/prod_root", in = root + "/osa", out = root + "/out";
  set_owner(prod_root, "osa");
  osa_files(in);
  FactsStats st = build_facts(prod_root, OSA_BUILD_REPO, opts(out, in));
  CHECK(st.written);
  CHECK_EQ(st.error, std::string(""));
  CHECK_EQ(st.gainers, 3);
  CHECK_EQ(st.large, 1);      // BIG: market cap 5,000 M
  CHECK_EQ(st.fresh, 1);      // OLD: read an hour ago
  CHECK_EQ(st.fam, 1);        // FAMX: the FAM cache
  CHECK_EQ(st.read, 1);       // ABC: the Finviz Elite table
  CHECK_EQ(st.failed, 1);     // NEW: not in the table
  CHECK_EQ(st.provider, std::string("finviz_elite"));
  CHECK_EQ(st.level, std::string("PASS"));
  std::string text;
  CHECK(read_text(out + "/news/facts/facts.json", text));
  CHECK(text.rfind("{\"updated\": ", 0) == 0);   // json.dumps: ", " and ": "
  auto f = facts_of(out);
  auto &abc = f["symbols"]["ABC"];
  CHECK_EQ(abc.begin().key(), std::string("total_cash"));   // the old OSA's key order
  CHECK_EQ(abc["total_cash"].get<long long>(), 10000000LL);   // 0.50 cash a share x 20 M shares
  CHECK_EQ(abc["float_shares"].get<long long>(), 12340000LL);
  CHECK_EQ(abc["short_float"].get<double>(), 0.125);
  CHECK_EQ(abc["market_cap"].get<long long>(), 50000000LL);
  CHECK_EQ(abc["avg_volume"].get<long long>(), 350000LL);
  CHECK_EQ(abc["employees"].get<long long>(), 15LL);
  CHECK(abc["runway_months"].is_null());
  CHECK_EQ(abc["_from"].get<std::string>(), std::string("yahoo"));        // the old OSA's name for its info read
  CHECK_EQ(abc["employees_from"].get<std::string>(), std::string("yahoo"));
  CHECK_EQ(abc["float_from"].get<std::string>(), std::string("yahoo"));   // a read's float stays over the profile's
  CHECK_EQ(abc["source"].get<std::string>(), std::string("finviz_elite"));
  auto &famx = f["symbols"]["FAMX"];
  CHECK_EQ(famx["_from"].get<std::string>(), std::string("fam"));
  CHECK_EQ(famx["float_from"].get<std::string>(), std::string("fam"));
  auto &nw = f["symbols"]["NEW"];
  CHECK_EQ(nw["float_shares"].get<double>(), 4500000.0);
  CHECK_EQ(nw["float_from"].get<std::string>(), std::string("finviz_profile"));
  CHECK(!nw.contains("_from"));
  CHECK(!f["symbols"].contains("BIG"));
  CHECK_EQ(f["symbols"]["OLD"]["market_cap"].get<int>(), 1000);   // fresh: as it was
  J s;
  CHECK(read_json(prod_root + "/services/fundamentals_facts/status.json", s));
  CHECK_EQ(s.value("provider", ""), std::string("finviz_elite"));
  CHECK(!fs::exists(in + "/news/facts/facts.lock"));   // the old OSA's data is only read
}

TEST(no_paid_table_is_a_fail_with_an_alert_and_the_rest_still_written) {
  std::string root = osa_test::scratch("facts_fail");
  std::string prod_root = root + "/prod_root", in = root + "/osa", out = root + "/out";
  set_owner(prod_root, "osa");
  osa_files(in, false);
  FactsStats st = build_facts(prod_root, OSA_BUILD_REPO, opts(out, in));
  CHECK(st.written);
  CHECK_EQ(st.level, std::string("FAIL"));
  CHECK_EQ(st.fam, 1);
  std::string alerts;
  CHECK(read_text(prod_root + "/var/alerts.jsonl", alerts));
  CHECK(alerts.find("provider_down:fundamentals_facts") != std::string::npos);
  // a table older than --table-max-age-hours is not used either
  std::string root2 = osa_test::scratch("facts_old");
  std::string v22 = root2 + "/prod_root", in2 = root2 + "/osa", out2 = root2 + "/out";
  set_owner(v22, "osa");
  osa_files(in2);
  age(in2 + "/var/osa_market_reader/finviz_info.csv", 80);
  FactsStats st2 = build_facts(v22, OSA_BUILD_REPO, opts(out2, in2));
  CHECK_EQ(st2.read, 0);
  CHECK_EQ(st2.level, std::string("FAIL"));
}

TEST(finviz_row_as_old_osas_info_keys) {
  J i = finviz_info({"Ticker", "Sector", "Market Cap", "Shares Float", "Short Float", "Employees", "Cash/sh", "Shares Outstanding"},
                    {"X", "-", "1.5", "-", "3.30%", "1,200", "2", "10"});
  CHECK(!i.contains("sector"));   // "-" is no value
  CHECK_EQ(i["marketCap"].get<long long>(), 1500000LL);
  CHECK(!i.contains("floatShares"));
  CHECK_EQ(i["shortPercentOfFloat"].get<double>(), 0.033);
  CHECK_EQ(i["fullTimeEmployees"].get<long long>(), 1200LL);
  CHECK_EQ(i["totalCash"].get<long long>(), 20000000LL);
}

// Medium 7: the price and the 52-week high are in each record read from the table, and the news hot list's
// candidates the cache does not price are looked up in the same table (no request): ABC from the osa data root;
// NOPE is not listed; a table past its age gives nothing and says why
TEST(table_facts_price_and_52_week_high_for_candidates) {
  std::string root = osa_test::scratch("facts_table_only");
  std::string in = root + "/osa", out = root + "/out";
  osa_files(in);
  Ts now = static_cast<Ts>(std::time(nullptr));
  nlohmann::ordered_json tf = table_facts(out, in, {"abc", "NOPE"}, now);
  CHECK_EQ(tf.size(), static_cast<size_t>(1));
  CHECK(tf.contains("ABC"));
  if(tf.contains("ABC")) {
    CHECK_EQ(tf["ABC"]["price"].get<double>(), 2.5);
    CHECK_EQ(tf["ABC"]["high_52w"].get<double>(), 5.0);
    CHECK_EQ(tf["ABC"]["avg_volume"].get<long long>(), 350000LL);
    CHECK_EQ(tf["ABC"]["_from"].get<std::string>(), std::string("finviz_table"));
  }
  age(in + "/var/osa_market_reader/finviz_info.csv", 80);
  std::string why;
  CHECK(table_facts(out, in, {"ABC"}, now, 72, &why).empty());
  CHECK(why.find("h old") != std::string::npos);
  J i = finviz_info({"Ticker", "Price", "52-Week Range"}, {"X", "3.10", "0.85 - 12.40"});
  CHECK_EQ(i["currentPrice"].get<double>(), 3.1);
  CHECK_EQ(i["fiftyTwoWeekHigh"].get<double>(), 12.4);
}

TEST(cli_refusals) {
  std::string root = osa_test::scratch("facts_cli");
  std::string prod_root = root + "/prod_root", in = root + "/osa";
  set_owner(prod_root, "osa");
  osa_files(in);
  setenv("OSA_PROD_DATA", prod_root.c_str(), 1);
  setenv("OSA_DATA", in.c_str(), 1);
  {
    std::vector<std::string> a = {"--live"};   // the repo's job is disabled
    std::vector<char *> av;
    for(auto &x : a) av.push_back(x.data());
    CHECK_EQ(facts_main(static_cast<int>(av.size()), av.data(), OSA_BUILD_REPO), 2);
  }
  {
    std::vector<std::string> a = {"--out", in};   // the old OSA's data before the hand-over
    std::vector<char *> av;
    for(auto &x : a) av.push_back(x.data());
    CHECK_EQ(facts_main(static_cast<int>(av.size()), av.data(), OSA_BUILD_REPO), 2);
    CHECK(!fs::exists(in + "/news/facts/facts.lock"));
  }
  {
    std::vector<std::string> a = {"--max", "x"};
    std::vector<char *> av;
    for(auto &x : a) av.push_back(x.data());
    CHECK_EQ(facts_main(static_cast<int>(av.size()), av.data(), OSA_BUILD_REPO), 64);
  }
}

TEST_MAIN()
