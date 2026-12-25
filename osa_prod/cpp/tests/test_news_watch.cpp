// SPDX-License-Identifier: GPL-3.0-or-later
// The news fixes of 12/19 (CHANGELOG A111-A116), on scratch roots with scripted answers (nothing fetches):
//   the watch list builder (news_watch.h) and its regression (the list froze on its own export after the takeover),
//   the SEC ticker table refresh (news_sec_tickers.h), the supplements' sub-minute polls in one run (halts 20 s,
//   sec / wires 30 s, the old OSA's poll_sec), a free supplement's down alert as a WARN (the halts feed stays a FAIL),
//   the 90 day retention of news/items, and the e-mail items kept when the store write fails.
#include <chrono>
#include <ctime>
#include <filesystem>
#include <fstream>

#include "calendar.h"
#include "json_io.h"
#include "news_contract.h"
#include "news_email_source.h"
#include "news_sec_tickers.h"
#include "news_service.h"
#include "news_store.h"
#include "news_watch.h"
#include "test_main.h"

using namespace osa;
using namespace osa::news;
namespace fs = std::filesystem;

static Ts fri(int hh, int mm) { return cal::from_et(cal::Date{2026, 12, 11}, hh * 60 + mm); }

static void put(const std::string &path, const std::string &text) {
  fs::create_directories(fs::path(path).parent_path());
  std::ofstream(path, std::ios::binary) << text;
}
static void set_owner_osa(const std::string &prod_root) {
  atomic_write(prod_root + "/etc/feeds_owner.json", J{{"schema", "feeds_owner/1"}, {"owner", "osa"}}.dump() + "\n");
}

struct Scripted : Fetcher {
  std::vector<Response> answers;
  size_t next = 0;
  std::vector<Request> asked;
  Response get(const Request &r) override {
    asked.push_back(r);
    if(next < answers.size()) return answers[next++];
    return answers.empty() ? Response{0, "", "no script"} : answers.back();
  }
};

static std::string halts_rss(const std::string &sym) {
  return "<?xml version=\"1.0\" encoding=\"utf-8\"?><rss version=\"2.0\" xmlns:ndaq=\"http://www.nasdaqtrader.com/\"><channel>"   // public-endpoint: XML namespace
         "<item><title>" + sym + "</title><ndaq:HaltDate>12/11/2026</ndaq:HaltDate><ndaq:HaltTime>10:01:02.123</ndaq:HaltTime>"
         "<ndaq:IssueSymbol>" + sym + "</ndaq:IssueSymbol><ndaq:IssueName>" + sym + " Inc</ndaq:IssueName><ndaq:Market>NASDAQ</ndaq:Market>"
         "<ndaq:ReasonCode>T1</ndaq:ReasonCode><ndaq:ResumptionDate></ndaq:ResumptionDate><ndaq:ResumptionTradeTime></ndaq:ResumptionTradeTime>"
         "</item></channel></rss>";
}

// An output root and a osa_prod root with one file of each kind the builder reads, at Friday 12/11 10:00 ET
static void fixture(const std::string &out, const std::string &prod_root, Ts now) {
  std::string sip = out + "/screeners/sip/reports/";
  put(sip + "sip_daytrade_top10_regular.csv", "Ticker,Buy_Start\nLIST1,1.5\n\"LIST2\",2\nbad ticker,3\n");
  put(sip + "sip_daytrade_top10.csv", "Ticker,Buy_Start\nLIST1,1.5\nMOVE1,4\n");
  std::string movers = "Ticker,Gain\n";
  for(int i = 0; i < 30; i++) movers += "MV" + std::to_string(i) + ",0.1\n";
  put(sip + "sip_movers_regular.csv", movers);
  put(sip + "sip_candidates.csv", "Symbol,Score\nCAND1,1\nLIST1,2\n");
  put(out + "/cores/public/screeners/sip/reports/sip_daytrade_top10.csv", "Ticker\nCORE1\n");
  // the ledgers: the production core's paper folder, another core's virtual folder, a short ledger, another day
  put(out + "/trading/webull/paper/2026-12-11.jsonl",
      "{\"time\": \"2026-12-11T09:31:00\", \"event\": \"placed\", \"intent\": {\"ticker\": \"POS1\", \"side\": \"BUY\"}}\n");
  put(out + "/cores/ai_trader/trading/webull/virtual/2026-12-11_short.jsonl",
      "{\"time\": \"2026-12-11T09:40:00\", \"event\": \"status\", \"ticker\": \"SHRT\", \"status\": \"FILLED\"}\n");
  put(out + "/trading/webull/paper/2026-12-10.jsonl",
      "{\"time\": \"2026-12-10T09:31:00\", \"event\": \"placed\", \"intent\": {\"ticker\": \"YDAY\"}}\n");
  // the 1-minute trigger's fires (today and yesterday) and the runner detector
  put(out + "/news/hot/pm_triggers.jsonl",
      "{\"symbol\": \"TRIG\", \"time\": \"" + iso_utc(now - 600) + "\", \"last\": 1.2, \"trigger\": true, \"n\": 1}\n"
      "{\"symbol\": \"OLDT\", \"time\": \"" + iso_utc(now - 86400) + "\", \"last\": 1.2, \"trigger\": true, \"n\": 1}\n");
  put(out + "/news/hot/runners.json", "{\"runners\": [{\"Ticker\": \"RUN1\", \"Runner_Score\": 3}]}");
  // TAM / FAM and a profile watch list
  put(out + "/screeners/tam/reports/tam_summary.json", "{\"top10\": [\"TAM1\"]}");
  put(out + "/screeners/fam/reports/fam_plans.json", "{\"active\": {\"FAM1\": {}}}");
  put(out + "/profiles/owner/watchlists/long.txt", "# my list\nWL1, wl2  # comment\n");
  // the market wide feeds named NEWS1 (2 h ago) and OLDN (30 h ago); a company news item names CO1 (not "named")
  Store store(prod_root, 3650);
  std::vector<Item> items;
  for(auto x : std::vector<std::tuple<std::string, std::string, Ts>>{
          {"sec", "NEWS1", now - 7200}, {"wires", "OLDN", now - 30 * 3600}, {"finviz", "CO1", now - 600}, {"sec", "LIST1", now - 60}}) {
    auto it = make_item(std::get<0>(x), std::get<1>(x) + " files an 8-K", When::at(std::get<2>(x)), {std::get<1>(x)}, "", "",
                        "Test", "filing", nullptr, std::get<2>(x));
    if(it) items.push_back(*it);
  }
  CHECK_EQ(store.add(items, now).new_items, 4);
}

TEST(watch_list_is_built_from_the_lists_ledgers_movers_plans_and_feeds) {
  std::string root = osa_test::scratch("watch_build"), out = root + "/out", prod_root = root + "/prod_root";
  Ts now = fri(10, 0);
  fixture(out, prod_root, now);
  OJ w = build_watch(out, prod_root, now);
  const OJ &s = w["symbols"];
  auto tier = [&](const std::string &sym) { return s.contains(sym) ? s[sym]["tier"].get<int>() : -1; };
  auto has_src = [&](const std::string &sym, const std::string &src) {
    return s.contains(sym) && std::find(s[sym]["sources"].begin(), s[sym]["sources"].end(), OJ(src)) != s[sym]["sources"].end();
  };
  CHECK_EQ(tier("POS1"), 0);   // today's ledger, the paper folder
  CHECK_EQ(tier("SHRT"), 0);   // another core's short ledger
  CHECK_EQ(tier("YDAY"), -1);  // yesterday's ledger is not read
  CHECK_EQ(tier("TRIG"), 0);
  CHECK(has_src("TRIG", "1-min movers"));
  CHECK_EQ(tier("OLDT"), -1);  // yesterday's fire
  CHECK_EQ(tier("RUN1"), 0);
  CHECK_EQ(tier("LIST1"), 1);  // best tier wins, every group kept
  CHECK(has_src("LIST1", "SIP lists") && has_src("LIST1", "SIP candidates") && has_src("LIST1", "named by feeds"));
  CHECK_EQ(tier("LIST2"), 1);  // a quoted cell
  CHECK_EQ(tier("CORE1"), 1);  // a core's own day list
  CHECK_EQ(tier("MV0"), 2);
  CHECK_EQ(tier("MV24"), 2);
  CHECK_EQ(tier("MV25"), -1);  // the first 25 movers of a file only
  CHECK_EQ(tier("TAM1"), 3);
  CHECK_EQ(tier("FAM1"), 3);
  CHECK_EQ(tier("WL1"), 3);
  CHECK_EQ(tier("WL2"), 3);    // upper-cased
  CHECK_EQ(tier("CAND1"), 4);  // the Symbol column when there is no Ticker
  CHECK_EQ(tier("NEWS1"), 5);
  CHECK_EQ(tier("OLDN"), -1);  // named 30 h ago: older than named_keep_hours
  CHECK_EQ(tier("CO1"), -1);   // a company news item names no symbol for the watch list
  CHECK(!s.contains("BAD TICKER") && !s.contains("BAD"));
  // load_watch orders by tier: tier 0 first, the named last
  CHECK(atomic_write(root + "/w.json", w.dump()));
  std::vector<std::string> order = load_watch(root + "/w.json");
  CHECK(!order.empty() && tier(order.front()) == 0 && order.back() == "NEWS1");
}

TEST(watch_list_caps_the_named_symbols_newest_first) {
  std::string root = osa_test::scratch("watch_named"), out = root + "/out", prod_root = root + "/prod_root";
  Ts now = fri(10, 0);
  Store store(prod_root, 3650);
  std::vector<Item> items;
  for(int i = 0; i < 5; i++) {
    std::string sym = "NM" + std::to_string(i);
    auto it = make_item("nasdaq_halts", sym + " trading halted", When::at(now - 3600 * (i + 1)), {sym}, "", "", "Test", "halt", nullptr,
                        now - 3600 * (i + 1));
    if(it) items.push_back(*it);
  }
  store.add(items, now);
  WatchSettings ws;
  ws.max_named = 2;
  OJ w = build_watch(out, prod_root, now, ws);
  CHECK_EQ(w["symbols"].size(), static_cast<size_t>(2));
  CHECK(w["symbols"].contains("NM0") && w["symbols"].contains("NM1"));   // the newest two
}

// The 12/19 bug: nothing wrote news/watch_input.json, so the polls read the output root's news/watch.json, which
// the contract export rewrote from that same file each minute: the list never changed after the takeover
TEST(watch_list_follows_the_lists_not_its_own_export) {
  std::string root = osa_test::scratch("watch_frozen"), out = root + "/out", prod_root = root + "/prod_root";
  Ts now = fri(10, 0);
  put(out + "/news/watch.json", R"({"updated": 1, "host": "h", "symbols": {"FROZEN": {"tier": 0, "sources": ["SIP lists"], "polled": 1}}})");
  put(out + "/screeners/sip/reports/sip_daytrade_top10.csv", "Ticker\nNEWDAY\n");
  size_t n = 0;
  std::string why;
  CHECK(write_watch_input(out, prod_root, now, &why, &n));
  CHECK_EQ(n, static_cast<size_t>(1));
  std::vector<std::string> w = load_watch(watch_input_path(prod_root));
  CHECK((w == std::vector<std::string>{"NEWDAY"}));
  // the export copies osa_prod's list to the output root's news/watch.json (OTT), so the next minute sees the new day too
  ExportReport e = export_contract(prod_root, out, watch_input_path(prod_root), now, "test-host");
  CHECK(e.watch);
  CHECK((load_watch(out + "/news/watch.json") == std::vector<std::string>{"NEWDAY"}));
  // the list changes with the lists: the next session's list replaces it
  put(out + "/screeners/sip/reports/sip_daytrade_top10.csv", "Ticker\nNEXT\n");
  CHECK(write_watch_input(out, prod_root, now + 60));
  CHECK((load_watch(watch_input_path(prod_root)) == std::vector<std::string>{"NEXT"}));
  // a poll's ensure: a fresh file is used as it is; a missing or old one is built first
  put(out + "/screeners/sip/reports/sip_daytrade_top10.csv", "Ticker\nLATER\n");
  Ts wall = static_cast<Ts>(std::time(nullptr));
  CHECK_EQ(ensure_watch_input(out, prod_root, wall), watch_input_path(prod_root));
  CHECK((load_watch(watch_input_path(prod_root)) == std::vector<std::string>{"NEXT"}));
  ensure_watch_input(out, prod_root, wall + kWatchMaxAgeSec + 5);
  CHECK((load_watch(watch_input_path(prod_root)) == std::vector<std::string>{"LATER"}));
  fs::remove(watch_input_path(prod_root));
  put(out + "/screeners/sip/reports/sip_daytrade_top10.csv", "Ticker\nGONE\n");
  ensure_watch_input(out, prod_root, wall);
  CHECK((load_watch(watch_input_path(prod_root)) == std::vector<std::string>{"GONE"}));
}

TEST(watch_list_of_an_empty_root_is_empty_not_an_error) {
  std::string root = osa_test::scratch("watch_empty");
  OJ w = build_watch(root + "/nothing", root + "/prod_root", fri(10, 0));
  CHECK(w["symbols"].is_object() && w["symbols"].empty());
  CHECK(write_watch_input(root + "/nothing", root + "/prod_root", fri(10, 0)));
}

// ---- A236: the watch list reads the SIP lists osa_prod writes now, and skips (and alerts) a stale or missing source

static void put_at(const std::string &path, const std::string &text, Ts mtime) {
  put(path, text);
  fs::last_write_time(path, fs::file_time_type::clock::now() +
                                std::chrono::seconds(mtime - static_cast<Ts>(std::time(nullptr))));
}
static std::vector<J> alerts_of(const std::string &prod_root, const std::string &key);
static std::vector<std::string> skipped_of(const OJ &w, const std::string &why) {
  std::vector<std::string> out;
  for(const auto &k : w["skipped"])
    if(k.value("why", "") == why) out.push_back(k.value("source", ""));
  return out;
}
static bool has(const std::vector<std::string> &v, const std::string &x) { return std::find(v.begin(), v.end(), x) != v.end(); }
static void osa_core(const std::string &prod_root, const std::string &name, const std::string &model, const std::string &osa_core, bool enabled = true) {
  put(prod_root + "/cores/" + name + "/core.json",
      J{{"name", name}, {"model", model}, {"osa_core", osa_core}, {"enabled", enabled}, {"run_mode", "virtual"}}.dump());
}

// Tue 2026-12-22 18:00 ET: every list osa_prod writes, written today or within 2 trading days
static void current_root(const std::string &out, Ts now) {
  std::string sip = out + "/screeners/sip/reports/";
  put_at(sip + "sip_daytrade_top10_pre.csv", "Ticker\nPRE1\n", now - 9 * 3600);
  put_at(sip + "sip_daytrade_top10_regular.csv", "Ticker\nREG1\n", now - 2 * 3600);
  put_at(sip + "sip_daytrade_top10_post.csv", "Ticker\nPOST1\n", now - 60);
  put_at(sip + "sip_daytrade_top10.csv", "Ticker\nDAY1\nREG1\n", now - 60);
  put_at(sip + "sip_daytrade_top10_derived.csv", "Ticker\nDERIV\n", now - 60);   // A226's copy: not read
  put_at(sip + "sip_movers_pre.csv", "Ticker\nMVPRE\n", now - 9 * 3600);
  put_at(sip + "sip_movers_regular.csv", "Ticker\nMVREG\n", cal::from_et(cal::Date{2026, 12, 18}, 15 * 60 + 56));   // Fri: 2 trading days
  put_at(sip + "sip_movers_post.csv", "Ticker\nMVPOST\n", now - 60);
  put_at(sip + "sip_candidates.csv", "Ticker\nCAND1\nDAY1\n", now - 60);
  put_at(sip + "sip_top10.csv", "Rank,Ticker\n1,OLDTOP\n", now - 60);   // even a new sip_top10.csv is not a source any more
  for(const char *m : {"tam", "fam"}) {
    std::string r = out + "/screeners/" + m + "/reports/" + m;
    std::string up = m == std::string("tam") ? "TAMCARD" : "FAMCARD", held = m == std::string("tam") ? "TAMHELD" : "FAMHELD";
    put_at(r + "_summary.json", J{{"top10", {up}}}.dump(), now - 7200);
    put_at(r + "_plans.json", J{{"active", {{held, J::object()}}}, {"closed", J::array()}}.dump(), now - 7200);
  }
  put_at(out + "/news/hot/runners.json", "{\"runners\": [{\"Ticker\": \"RUN1\"}]}", now - 60);
}

static Ts tue(int hh, int mm) { return cal::from_et(cal::Date{2026, 12, 22}, hh * 60 + mm); }

TEST(a236_trading_days_follow_the_calendar) {
  using cal::Date;
  CHECK_EQ(watch_trading_days(Date{2026, 12, 22}, Date{2026, 12, 22}), 0);
  CHECK_EQ(watch_trading_days(Date{2026, 12, 18}, Date{2026, 12, 21}), 1);   // Fri -> Mon (the weekend is not counted)
  CHECK_EQ(watch_trading_days(Date{2026, 12, 18}, Date{2026, 12, 22}), 2);
  CHECK_EQ(watch_trading_days(Date{2026, 12, 17}, Date{2026, 12, 22}), 3);
  CHECK_EQ(watch_trading_days(Date{2026, 12, 23}, Date{2026, 12, 28}), 2);   // 12/25 is a holiday
  CHECK_EQ(watch_trading_days(Date{2026, 12, 22}, Date{2026, 12, 18}), 0);   // a file newer than now
}

TEST(a236_watch_list_reads_the_current_sip_lists_and_not_sip_top10) {
  std::string root = osa_test::scratch("a236_current"), out = root + "/out", prod_root = root + "/prod_root";
  Ts now = tue(18, 0);
  current_root(out, now);
  OJ w = build_watch(out, prod_root, now);
  const OJ &s = w["symbols"];
  for(const char *sym : {"PRE1", "REG1", "POST1", "DAY1"}) CHECK(s.contains(sym) && s[sym]["tier"] == 1);
  CHECK(s.contains("MVPRE") && s.contains("MVREG") && s.contains("MVPOST"));
  CHECK(s.contains("CAND1") && s["CAND1"]["tier"] == 4);
  CHECK(s.contains("DAY1") && s["DAY1"]["tier"] == 1);   // in a list and the candidates: once, best tier
  // held positions (plans active) and the card symbols (summary top10) of TAM and FAM, as the old OSA's watch read them
  for(const char *sym : {"TAMCARD", "TAMHELD", "FAMCARD", "FAMHELD"}) CHECK(s.contains(sym) && s[sym]["tier"] == 3);
  CHECK(s.contains("RUN1"));
  CHECK(!s.contains("OLDTOP"));   // the old OSA's sip_top10.csv is never read
  CHECK(!s.contains("DERIV"));    // nor the derived copies
  CHECK(w["skipped"].is_array() && w["skipped"].empty());
  CHECK(has(w["sources_used"].get<std::vector<std::string>>(), "screeners/sip/reports/sip_movers_regular.csv"));
  CHECK(!has(w["sources_used"].get<std::vector<std::string>>(), "screeners/sip/reports/sip_top10.csv"));
  // nothing to alert
  CHECK(write_watch_input(out, prod_root, now));
  CHECK(read_jsonl(prod_root + "/var/alerts.jsonl").empty());
}

TEST(a236_a_stale_source_is_skipped_and_alerted_once_a_day) {
  std::string root = osa_test::scratch("a236_stale"), out = root + "/out", prod_root = root + "/prod_root";
  Ts now = tue(10, 0);
  current_root(out, now);
  std::string sip = out + "/screeners/sip/reports/";
  // the post list last written Thursday 12/17: 3 trading days before Tuesday; the FAM plans two months old
  put_at(sip + "sip_daytrade_top10_post.csv", "Ticker\nPOST1\n", cal::from_et(cal::Date{2026, 12, 17}, 20 * 60));
  put_at(out + "/screeners/fam/reports/fam_plans.json", J{{"active", {{"FAMHELD", J::object()}}}}.dump(),
         cal::from_et(cal::Date{2026, 10, 16}, 14 * 60));
  OJ w = build_watch(out, prod_root, now);
  CHECK(!w["symbols"].contains("POST1"));
  CHECK(!w["symbols"].contains("FAMHELD"));
  CHECK(w["symbols"].contains("FAMCARD") && w["symbols"].contains("DAY1"));   // the other sources still make the list
  auto stale = skipped_of(w, "stale");
  CHECK_EQ(stale.size(), static_cast<size_t>(2));
  CHECK(has(stale, "screeners/sip/reports/sip_daytrade_top10_post.csv") && has(stale, "screeners/fam/reports/fam_plans.json"));
  for(const auto &k : w["skipped"])
    if(k["source"] == "screeners/sip/reports/sip_daytrade_top10_post.csv") {
      CHECK_EQ(k.value("modified", ""), std::string("2026-12-17"));
      CHECK_EQ(k.value("trading_days", 0), 3);
    }
  CHECK(write_watch_input(out, prod_root, now));
  CHECK(write_watch_input(out, prod_root, now + 60));   // the next minute: not alerted again
  std::string key = "watch_source_stale:screeners/sip/reports/sip_daytrade_top10_post.csv:2026-12-22";
  auto a = alerts_of(prod_root, key);
  CHECK_EQ(a.size(), static_cast<size_t>(1));
  if(!a.empty()) {
    CHECK_EQ(a[0].value("level", ""), std::string("warn"));
    CHECK(a[0].value("text", "").find("2026-12-17") != std::string::npos);
  }
  CHECK_EQ(alerts_of(prod_root, "watch_source_stale:screeners/fam/reports/fam_plans.json:2026-12-22").size(), static_cast<size_t>(1));
  CHECK_EQ(read_jsonl(prod_root + "/var/alerts.jsonl").size(), static_cast<size_t>(2));
  // the next day it is raised again (a new key)
  CHECK(write_watch_input(out, prod_root, tue(10, 0) + 86400));
  CHECK_EQ(alerts_of(prod_root, "watch_source_stale:screeners/sip/reports/sip_daytrade_top10_post.csv:2026-12-23").size(), static_cast<size_t>(1));
  // the same file two trading days old is used (Friday's regular movers on Tuesday, in current_root)
  CHECK(w["symbols"].contains("MVREG"));
}

TEST(a236_a_missing_source_is_skipped_and_alerted_unless_optional) {
  std::string root = osa_test::scratch("a236_missing"), out = root + "/out", prod_root = root + "/prod_root";
  Ts now = tue(10, 0);
  current_root(out, now);
  fs::remove(out + "/screeners/sip/reports/sip_candidates.csv");
  fs::remove(out + "/screeners/tam/reports/tam_summary.json");
  fs::remove(out + "/news/hot/runners.json");   // optional: the hot list writes it when it has runners
  OJ w = build_watch(out, prod_root, now);
  auto missing = skipped_of(w, "missing");
  CHECK_EQ(missing.size(), static_cast<size_t>(2));
  CHECK(has(missing, "screeners/sip/reports/sip_candidates.csv") && has(missing, "screeners/tam/reports/tam_summary.json"));
  CHECK(!w["symbols"].contains("CAND1") && w["symbols"].contains("TAMHELD"));
  CHECK(write_watch_input(out, prod_root, now));
  CHECK_EQ(alerts_of(prod_root, "watch_source_missing:screeners/sip/reports/sip_candidates.csv:2026-12-22").size(), static_cast<size_t>(1));
  CHECK(alerts_of(prod_root, "watch_source_missing:news/hot/runners.json:2026-12-22").empty());
}

TEST(a236_core_lists_are_the_enabled_osa_sip_cores_and_the_union_is_deduped) {
  std::string root = osa_test::scratch("a236_cores"), out = root + "/out", prod_root = root + "/prod_root";
  Ts now = tue(18, 0);
  current_root(out, now);
  std::string rep = "/screeners/sip/reports/sip_daytrade_top10.csv";
  put_at(out + "/cores/private_rules" + rep, "Ticker\nOWN1\nDAY1\n", now - 60);          // an enabled core's list
  put_at(out + "/cores/short_bias" + rep, "Ticker\nOWN2\nOWN1\n", now - 60);     // another, sharing OWN1
  put_at(out + "/cores/china_timing" + rep, "Ticker\nRETIRED\n", now - 60);      // a core osa_prod does not run
  put_at(out + "/cores/news_trader" + rep, "Ticker\nOFFCORE\n", now - 60);       // its osa_prod core is disabled
  osa_core(prod_root, "private_rules", "sip_rules", "private_rules");
  osa_core(prod_root, "short_bias", "sip_rules", "short_bias");
  osa_core(prod_root, "news", "sip_rules", "news_trader", false);
  osa_core(prod_root, "tam_private", "tam_rules", "private_rules");    // a hold core: its plan book, not a SIP list
  osa_core(prod_root, "open_momentum", "sip_rules", "open_momentum");   // enabled, no list yet: missing, alerted
  OJ w = build_watch(out, prod_root, now);
  const OJ &s = w["symbols"];
  CHECK(s.contains("OWN1") && s.contains("OWN2"));
  CHECK(!s.contains("RETIRED") && !s.contains("OFFCORE"));
  // the union: each symbol once, with each group that named it once
  CHECK_EQ(s["OWN1"]["sources"].size(), static_cast<size_t>(1));
  CHECK_EQ(s["DAY1"]["tier"].get<int>(), 1);
  CHECK((s["DAY1"]["sources"] == OJ::array({"SIP lists", "SIP candidates"})));
  CHECK_EQ(w["counts"]["SIP lists"].get<int>(), 6);   // PRE1 REG1 POST1 DAY1 OWN1 OWN2
  CHECK((skipped_of(w, "missing") == std::vector<std::string>{"cores/open_momentum" + rep}));
  // a stale enabled core list is skipped like any other source
  put_at(out + "/cores/short_bias" + rep, "Ticker\nOWN2\n", cal::from_et(cal::Date{2026, 12, 8}, 10 * 60));
  OJ w2 = build_watch(out, prod_root, now);
  CHECK(!w2["symbols"].contains("OWN2") && w2["symbols"].contains("OWN1"));
  CHECK(has(skipped_of(w2, "stale"), "cores/short_bias" + rep));
}

TEST(a236_without_osa_core_configs_every_core_folder_is_read_and_guarded) {
  std::string root = osa_test::scratch("a236_nocores"), out = root + "/out", prod_root = root + "/prod_root";
  Ts now = tue(18, 0);
  current_root(out, now);
  std::string rep = "/screeners/sip/reports/sip_daytrade_top10.csv";
  put_at(out + "/cores/a" + rep, "Ticker\nNEWC\n", now - 60);
  put_at(out + "/cores/b" + rep, "Ticker\nOLDC\n", cal::from_et(cal::Date{2026, 11, 11}, 13 * 60));
  fs::create_directories(out + "/cores/hold");   // no list: optional here, not alerted
  OJ w = build_watch(out, prod_root, now);
  CHECK(w["symbols"].contains("NEWC") && !w["symbols"].contains("OLDC"));
  CHECK((skipped_of(w, "stale") == std::vector<std::string>{"cores/b" + rep}));
  CHECK(skipped_of(w, "missing").empty());
}

static std::string tickers_json(int rows) {
  OJ d = OJ::object();
  for(int i = 0; i < rows; i++) d[std::to_string(i)] = OJ{{"cik_str", 1000 + i}, {"ticker", "T" + std::to_string(i)}, {"title", "Co"}};
  return d.dump();
}

TEST(sec_tickers_refresh_replaces_an_old_table_and_keeps_it_on_a_bad_answer) {
  std::string prod_root = osa_test::scratch("sec_tickers");
  std::string path = sec_tickers_path(prod_root);
  put(path, tickers_json(3));
  Ts wall = static_cast<Ts>(std::time(nullptr));
  Scripted f;
  // new enough: nothing asked
  SecTickersRefresh r = refresh_sec_tickers(f, prod_root, wall, 20 * 3600, 3);
  CHECK(r.fresh && !r.fetched && f.asked.empty());
  CHECK_EQ(r.rows, static_cast<size_t>(3));
  // a day later: one GET of the SEC's file with the sec record's User-Agent
  f.answers = {Response{200, tickers_json(5), ""}};
  r = refresh_sec_tickers(f, prod_root, wall + 86400, 20 * 3600, 3);
  CHECK(r.fetched && r.written && r.error.empty());
  CHECK_EQ(f.asked.size(), static_cast<size_t>(1));
  CHECK_EQ(f.asked[0].url, std::string("https://www.sec.gov/files/company_tickers.json"));   // public-endpoint: SEC
  CHECK_EQ(f.asked[0].key_record, std::string("news/sec"));
  CHECK((f.asked[0].headers.at(0) == std::pair<std::string, std::string>{"User-Agent", "{key:user_agent}"}));
  std::string text;
  CHECK(read_text(path, text) && sec_tickers_rows(text) == 5);
  // a 429, a short answer, not JSON: the old table stays, the run fails
  for(const Response &bad : {Response{429, "slow down", ""}, Response{200, tickers_json(2), ""}, Response{200, "<html>", ""}}) {
    Scripted g;
    g.answers = {bad};
    r = refresh_sec_tickers(g, prod_root, wall + 3 * 86400, 20 * 3600, 3);
    CHECK(r.fetched && !r.written && !r.error.empty());
    CHECK(read_text(path, text) && sec_tickers_rows(text) == 5);
  }
  // --force asks even when the table is new
  Scripted h;
  h.answers = {Response{200, tickers_json(6), ""}};
  r = refresh_sec_tickers(h, prod_root, wall, 20 * 3600, 3, true);
  CHECK(r.written && sec_tickers_rows(tickers_json(6)) == 6);
  // a missing table is fetched whatever its age
  fs::remove(path);
  Scripted m;
  m.answers = {Response{200, tickers_json(4), ""}};
  r = refresh_sec_tickers(m, prod_root, wall, 20 * 3600, 3);
  CHECK(r.written && fs::exists(path));
}

// the old OSA polled the halts feed every 20 s and SEC / wires every 30 s; osa_prod's jobs run each minute, so one run polls
// again when the source is due, for 40 s
TEST(sub_minute_supplements_poll_again_within_one_run) {
  CHECK_EQ(make_source("nasdaq_halts")->settings.poll_sec, 20);
  CHECK_EQ(make_source("sec")->settings.poll_sec, 30);
  CHECK_EQ(make_source("wires")->settings.poll_sec, 30);
  CHECK_EQ(repeat_budget_sec(*make_source("nasdaq_halts")), 40);
  CHECK_EQ(repeat_budget_sec(*make_source("finnhub")), 0);   // a once-a-minute (or slower) source polls once
  std::string prod_root = osa_test::scratch("repeat_halts");
  set_owner_osa(prod_root);
  Store store(prod_root, 3650);
  auto src = make_source("nasdaq_halts");
  Scripted f;
  f.answers = {Response{200, halts_rss("ABCD"), ""}};
  Ts clock = fri(10, 0), start = clock;
  std::vector<int> slept;
  ChainPoll r = poll_supplement_repeat(
      *src, f, store, prod_root, {}, repeat_budget_sec(*src), [&]() { return clock; },
      [&](int s) {
        slept.push_back(s);
        clock += s;
      });
  CHECK_EQ(f.asked.size(), static_cast<size_t>(3));   // at 0, 20 and 40 s
  CHECK((slept == std::vector<int>{20, 20}));
  CHECK_EQ(clock - start, 40);
  CHECK_EQ(r.polls.size(), static_cast<size_t>(3));
  // the next minute's run: polls at once (due at 60 s), then twice more
  clock = start + 60;
  poll_supplement_repeat(*src, f, store, prod_root, {}, 40, [&]() { return clock; }, [&](int s) { clock += s; });
  CHECK_EQ(f.asked.size(), static_cast<size_t>(6));
  // --once (budget 0): one poll
  clock = start + 120;
  poll_supplement_repeat(*src, f, store, prod_root, {}, 0, [&]() { return clock; }, [&](int s) { clock += s; });
  CHECK_EQ(f.asked.size(), static_cast<size_t>(7));
  // a blocked feed (403: 60 s) is not asked again in the run, and the run does not wait out the block
  std::string prod_root_b = osa_test::scratch("repeat_halts_403");
  set_owner_osa(prod_root_b);
  Store sb(prod_root_b, 3650);
  Scripted g;
  g.answers = {Response{403, "Forbidden", ""}};
  clock = start;
  int sleeps = 0;
  poll_supplement_repeat(*src, g, sb, prod_root_b, {}, 40, [&]() { return clock; }, [&](int s) {
    sleeps++;
    clock += s;
  });
  CHECK_EQ(g.asked.size(), static_cast<size_t>(1));
  CHECK_EQ(sleeps, 0);
}

static std::vector<J> alerts_of(const std::string &prod_root, const std::string &key) {
  std::vector<J> out;
  for(const J &a : read_jsonl(prod_root + "/var/alerts.jsonl"))
    if(a.value("key", "") == key) out.push_back(a);
  return out;
}

// 12/19 09:26: google's HTTP 429 raised provider_down:news_google at level error, which goes to the phone as a FAIL.
// the old OSA alerted a news feed only when it failed every poll of a day; a free supplement down is a WARN here; the
// halts feed stays a FAIL
TEST(free_supplement_down_is_a_warn_and_the_halts_feed_a_fail) {
  for(const std::string name : {"google", "wires", "sec", "finnhub"}) {
    std::string prod_root = osa_test::scratch("down_" + name);
    set_owner_osa(prod_root);
    Store store(prod_root, 3650);
    auto src = make_source(name);
    src->set_data_root(prod_root);
    Scripted f;
    f.answers = {Response{429, "Too Many Requests", ""}};
    ChainPoll r = poll_supplement(*src, f, store, prod_root, {"ABCD"}, fri(10, 0));
    CHECK(r.cycle.event == "down");
    auto a = alerts_of(prod_root, "provider_down:news_" + name);
    CHECK_EQ(a.size(), static_cast<size_t>(1));
    if(!a.empty()) {
      CHECK_EQ(a[0].value("level", ""), std::string("warn"));
      CHECK(a[0].value("text", "").find("(WARN)") != std::string::npos);
    }
  }
  std::string prod_root = osa_test::scratch("down_halts");
  set_owner_osa(prod_root);
  Store store(prod_root, 3650);
  auto src = make_source("nasdaq_halts");
  Scripted f;
  f.answers = {Response{429, "Too Many Requests", ""}};
  poll_supplement(*src, f, store, prod_root, {}, fri(10, 0));
  auto a = alerts_of(prod_root, "provider_down:news_nasdaq_halts");
  CHECK(a.size() == 1 && a[0].value("level", "") == "error");
}

TEST(news_items_keep_90_days) {
  std::string prod_root = osa_test::scratch("items_prune");
  Ts now = fri(10, 0);
  std::string dir = prod_root + "/news/items/";
  for(const char *d : {"2026-09-11", "2026-09-12", "2026-09-13", "2026-12-11"}) {
    put(dir + d + ".jsonl", "x\n");
    put(dir + d + ".sid", "x\n");
  }
  put(dir + "notes.txt", "kept\n");
  CHECK_EQ(Store::prune(prod_root, now), 1);   // 2026-09-11 is 91 days before 12/11; 09-12 is the 90th day, kept
  CHECK(!fs::exists(dir + "2026-09-11.jsonl") && !fs::exists(dir + "2026-09-11.sid"));
  CHECK(fs::exists(dir + "2026-09-12.jsonl") && fs::exists(dir + "2026-12-11.sid") && fs::exists(dir + "notes.txt"));
  CHECK_EQ(Store::prune(prod_root, now), 0);
  CHECK_EQ(Store::prune(prod_root + "/missing", now), 0);
}

// a processed message is moved out of the searched mailboxes: when the store cannot write, its item must not be lost
TEST(email_items_are_kept_when_the_store_write_fails) {
  std::string prod_root = osa_test::scratch("email_pending");
  Ts now = fri(10, 0);
  auto it = make_item("email", "ABCD +1: a headline", When::at(now - 60), {"ABCD"}, "", "", "Mail", "news", nullptr, now);
  CHECK(it.has_value());
  put(prod_root + "/news/items", "not a folder");   // the store cannot write its day file
  std::string email = prod_root + "/news/email";
  {
    Store store(prod_root, 3650);
    AddStats a = store_email_items(store, email, {*it}, now);
    CHECK(!a.ok);
  }
  CHECK(fs::exists(email + "/pending.jsonl"));
  fs::remove(prod_root + "/news/items");
  {
    Store store(prod_root, 3650);
    AddStats a = store_email_items(store, email, {}, now + 120);   // the next poll, no new message
    CHECK(a.ok);
    CHECK_EQ(a.new_items, 1);
  }
  CHECK(!fs::exists(email + "/pending.jsonl"));
  Store store(prod_root, 3650);
  auto day = store.day_items(et_day(now));
  CHECK(day.size() == 1 && day[0].title == "ABCD +1: a headline");
}

TEST_MAIN()
