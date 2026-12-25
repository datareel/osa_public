// SPDX-License-Identifier: GPL-3.0-or-later
// The paid-primary / free-backup fetchers (CHANGELOG A66, docs/market_data.md "Screener and fundamentals", "Gainers
// scan", "The free backup: Yahoo"): the Yahoo gate (pacing, cap, 429 stop, crumb), the Yahoo parsers, the bars
// fallback alpaca_sip -> yfinance recorded on the quotes chain, the screener, fundamentals and gainers chains on
// recorded answers (tests/fixtures/fetchers_2026-12-15), and the feeds owner guard (no request while the old OSA owns
// the feeds). No network: every answer is a recorded file.
#include <cmath>
#include <cstdlib>
#include <filesystem>

#include "calendar.h"
#include "json_io.h"
#include "market_config.h"
#include "market_fetch.h"
#include "market_gainers.h"
#include "market_json.h"
#include "market_screener.h"
#include "market_snapshots.h"
#include "market_yahoo.h"
#include "news_keys.h"
#include "provider_chain.h"
#include "sources/sources.h"
#include "test_main.h"

using namespace osa;
using namespace osa::market;

namespace {
const std::string FIX = std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/fixtures/fetchers_2026-12-15/";
std::string fx(const std::string &name) {
  std::string t;
  read_text(FIX + name, t);
  return t;
}
// the URL a request reaches the inner fetcher with (the gate fills the crumb)
std::string url_of(news::Request r) {
  for(auto &p : r.params)
    if(p.second == "{crumb}") p.second = "TESTCRUMB";
  return news::full_url(r);
}
void add_session(RecordedFetcher &rf) {
  rf.add(news::full_url(sources::yahoo_cookie_request()), "", 404);
  rf.add(news::full_url(sources::yahoo_crumb_request()), fx("yahoo_crumb.txt"));
}
data::ChainConfig chain_cfg(const std::string &type, const std::string &service) {
  data::ProvidersConfig pc;
  std::vector<std::string> errs;
  data::load_providers_file(std::string(OSA_BUILD_REPO) + "/etc/providers.json", pc, errs);
  data::ChainConfig c = pc.services[type];
  c.service = service;
  return c;
}
std::string osa_owner(const std::string &name) {
  std::string prod_root = osa_test::scratch(name);
  atomic_write(prod_root + "/etc/feeds_owner.json", R"({"schema": "feeds_owner/1", "owner": "osa"})");
  return prod_root;
}
J status_of(const std::string &prod_root, const std::string &service) {
  J j;
  read_json(data::service_status_path(prod_root, service), j);
  return j;
}
size_t alerts_with(const std::string &prod_root, const std::string &key) {
  size_t n = 0;
  for(auto &a : read_jsonl(prod_root + "/var/alerts.jsonl"))
    if(a.value("key", "") == key) n++;
  return n;
}
const Ts NOW = 1797256800;   // 2026-12-14 09:00 US Eastern (pre-market)
}  // namespace

TEST(yahoo_gate_paces_caps_stops_and_fills_the_crumb) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(yahoo_parsers) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(bars_fall_back_to_yfinance_and_the_quotes_chain_fails) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(no_fetch_while_old_osa_owns_the_feeds) {
  std::string prod_root = osa_test::scratch("fetch_held");   // no feeds_owner.json: the old OSA owns the feeds
  RecordedFetcher rf;
  YahooGate g(rf);
  data::ProviderChain sc(chain_cfg("screener", "screener"), prod_root);
  ScreenerReport s = screener_cycle(sc, g, ScreenerConfig{}, prod_root + "/out", NOW);
  CHECK(s.cycle.held);
  data::ProviderChain fc(chain_cfg("fundamentals", "fundamentals"), prod_root);
  FundamentalsReport f = fundamentals_cycle(fc, g, FundamentalsConfig{}, prod_root + "/out", prod_root, {"AAPL"}, NOW);
  CHECK(f.cycle.held);
  data::ProviderChain gc(chain_cfg("quotes", "quotes_gainers"), prod_root);
  GainersReport gr = gainers_cycle(gc, g, GainersConfig{}, prod_root + "/out", NOW);
  CHECK(gr.cycle.held);
  data::ProviderChain qc(chain_cfg("quotes", "quotes"), prod_root);
  CHECK(qc.usable(NOW).empty());
  CHECK(rf.asked.empty());   // not one request
  CHECK_EQ(std::string(data::level_name(data::level_of(status_of(prod_root, "screener")))), std::string("HELD"));
  CHECK(!std::filesystem::exists(prod_root + "/out/var/stock_market_data"));
}

static void add_tables(RecordedFetcher &rf) {
  for(const char *t : {"overview", "technical", "performance", "ownership"})
    for(const char *ex : {"NASDAQ", "NYSE", "AMEX"})
      rf.add(news::full_url(sources::export_request(sources::view_code(t), sources::exchange_filter(ex) + ",sh_avgvol_o2000", "", "")),
             fx(std::string("finviz_") + t + "_" + ex + ".csv"));
}

TEST(screener_finviz_tables_as_old_osa_saves_them) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(screener_backups_only_when_finviz_fails) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A440 (H13): the free backups refused every day (Nasdaq's api and Yahoo, the probes of 12/21 to 12/23), so a Finviz
// outage left no screener at all. The Alpaca snapshots answer: the paid feed next, the IEX feed last.
TEST(a440_the_screener_falls_back_to_the_alpaca_snapshots) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(fundamentals_profile_and_inputs) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A278: the gainers scan's pool (market.json gainers.pool, off by default). PEN (a 0.50 name, +60%, 500 dollars
// traded) outranks BIG (8.00, +20%, 800,000 dollars) by change: with the top 1 and no pool PEN takes the place, as in
// the old OSA; with a pool of 5 the names at pool_min_price and pool_min_dollar_volume come first: BIG. The config keys
// load and out-of-range values are refused.
TEST(a278_gainers_pool_keeps_the_liquid_movers) {
  auto scan = [](const std::string &name, int pool) {
    std::string prod_root = osa_owner(name);
    RecordedFetcher rf;
    rf.add(news::full_url(sources::assets_request()),
           R"([{"symbol": "PEN", "name": "Pen Co", "exchange": "NASDAQ", "tradable": true},
               {"symbol": "BIG", "name": "Big Co", "exchange": "NYSE", "tradable": true}])");
    rf.add(news::full_url(sources::snapshots_request("alpaca_sip", {"BIG", "PEN"})),
           R"({"PEN": {"latestTrade": {"t": "2026-12-14T13:59:58Z", "p": 0.80}, "latestQuote": {"ap": 0.801, "bp": 0.799},
                       "dailyBar": {"t": "2026-12-11T05:00:00Z", "c": 0.50}, "prevDailyBar": {"t": "2026-12-10T05:00:00Z", "c": 0.5}},
               "BIG": {"latestTrade": {"t": "2026-12-14T13:59:58Z", "p": 9.60}, "latestQuote": {"ap": 9.61, "bp": 9.59},
                       "dailyBar": {"t": "2026-12-11T05:00:00Z", "c": 8.00}, "prevDailyBar": {"t": "2026-12-10T05:00:00Z", "c": 8.0}}})");
    Ts start = cal::from_et(cal::Date{2026, 12, 14}, 240);
    std::string bars = R"({"bars": {"PEN": [{"t": "2026-12-14T13:00:00Z", "o": 0.8, "h": 0.8, "l": 0.8, "c": 0.8, "v": 625, "vw": 0.8}],
                                    "BIG": [{"t": "2026-12-14T13:00:00Z", "o": 9.6, "h": 9.6, "l": 9.6, "c": 9.6, "v": 83334, "vw": 9.6}]},
                          "next_page_token": null})";
    rf.add(news::full_url(sources::bars_request("alpaca_sip", {"PEN"}, "1Min", start, 0, "raw", "")), bars);
    rf.add(news::full_url(sources::bars_request("alpaca_sip", {"PEN", "BIG"}, "1Min", start, 0, "raw", "")), bars);
    YahooGate g(rf);
    data::ProviderChain chain(chain_cfg("quotes", "quotes_gainers"), prod_root);
    GainersConfig c;
    c.top = 1;
    c.losers = false;
    c.pool = pool;
    GainersReport r = gainers_cycle(chain, g, c, prod_root + "/out", NOW);
    CHECK(r.cycle.ok);
    return r.scan.is_object() && r.scan["seen"].size() == 1 ? r.scan["seen"][0]["Ticker"].get<std::string>() : std::string("?");
  };
  CHECK_EQ(scan("a278_off", 0), std::string("PEN"));
  CHECK_EQ(scan("a278_pool", 5), std::string("BIG"));
  market::MarketConfig mc;
  std::string why;
  CHECK(market::parse_config(J{{"gainers", J{{"pool", 120}, {"pool_min_price", 2.0}, {"pool_min_dollar_volume", 1e6}}}}, mc, why));
  CHECK_EQ(mc.gainers.pool, 120);
  CHECK_EQ(mc.gainers.pool_min_price, 2.0);
  CHECK(!market::parse_config(J{{"gainers", J{{"pool", 5000}}}}, mc, why));
  CHECK(!market::parse_config(J{{"gainers", J{{"top", 5}}}}, mc, why));
  CHECK_EQ(market::MarketConfig().gainers.pool, 0);   // off by default
}

TEST(gainers_scan_alpaca_then_yahoo) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- the key store reader (news_keys.h): a fake drsecrets script, fake values; no real key is read ----
namespace {
std::string fake_drsecrets(const std::string &dir) {
  std::string p = dir + "/drsecrets.sh";
  atomic_write(p, "# fake drsecrets: sourced with a group\n"
                  "echo \"$1\" >> \"$(dirname \"${BASH_SOURCE[0]}\")/calls\"\n"
                  "echo 'drsecrets noise on stdout'\n"
                  "case \"$1\" in\n"
                  "  news) export APCA_API_KEY_ID=fake-id-1 APCA_API_SECRET_KEY='fake secret $x \"q\"' ;;\n"
                  "  finviz) echo 'keyring locked' >&2; return 1 ;;\n"
                  "esac\n");
  return p;
}
J key_map_json(const std::string &script) {
  return J{{"schema", "key_map/1"},
           {"drsecrets", script},
           {"records",
            {{"market/alpaca", {{"group", "news"}, {"fields", {{"key_id", "APCA_API_KEY_ID"}, {"secret_key", "APCA_API_SECRET_KEY"}}}}},
             {"news/finnhub", {{"group", "news"}, {"fields", {{"token", "FINNHUB_API_KEY"}}}}},
             {"market/finviz", {{"group", "finviz"}, {"fields", {{"auth_token", "FINVIZ_AUTH_TOKEN"}}}}}}}};
}
}  // namespace

TEST(key_map_holds_names_only) {
  news::KeyMap m;
  std::vector<std::string> errs;
  CHECK(news::load_key_map(key_map_json("/x/drsecrets.sh"), m, errs));
  CHECK_EQ(m.records["market/alpaca"].group, std::string("news"));
  J bad = key_map_json("/x");
  bad["records"]["news/finnhub"]["fields"]["token"] = "pk_live_abc123";   // a value, not a variable name
  errs.clear();
  CHECK(!news::load_key_map(bad, m, errs));
  CHECK(!errs.empty() && errs[0].find("pk_live_abc123") == std::string::npos);
  errs.clear();
  CHECK(!news::load_key_map(J{{"schema", "other"}}, m, errs));
  // the repo's own map loads and names every record a osa_prod request uses
  errs.clear();
  CHECK(news::load_key_map_file("", OSA_BUILD_REPO, m, errs));
  for(const char *r : {"market/alpaca", "market/finviz", "lists/alpaca", "news/alpaca", "news/finviz", "news/finnhub", "news/sec", "alerts/gmail"})
    CHECK(m.records.count(r) == 1);
}

TEST(store_keys_read_a_group_once_from_drsecrets) {
  std::string dir = osa_test::scratch("fetch_keys");
  std::string script = fake_drsecrets(dir);
  for(const char *v : {"APCA_API_KEY_ID", "APCA_API_SECRET_KEY", "FINNHUB_API_KEY", "FINVIZ_AUTH_TOKEN"}) unsetenv(v);
  news::KeyMap m;
  std::vector<std::string> errs;
  CHECK(news::load_key_map(key_map_json(script), m, errs));
  news::StoreKeys keys(m);
  std::string v;
  CHECK(keys.field("market/alpaca", "key_id", v));
  CHECK_EQ(v, std::string("fake-id-1"));
  CHECK(keys.field("market/alpaca", "secret_key", v));
  CHECK_EQ(v, std::string("fake secret $x \"q\""));   // read as bytes, never through a shell again
  CHECK(!keys.field("news/finnhub", "token", v));       // the group has no value for it
  CHECK(keys.why().find("news/finnhub") != std::string::npos);
  std::string calls;
  read_text(dir + "/calls", calls);
  CHECK_EQ(calls, std::string("news\n"));                // the group loaded once
  // a locked store: the field fails, the error names the group only
  CHECK(!keys.field("market/finviz", "auth_token", v));
  CHECK(keys.why().find("finviz") != std::string::npos);
  CHECK(keys.why().find("fake") == std::string::npos);
  CHECK(!keys.field("market/finviz", "auth_token", v));   // not asked again in this run
  read_text(dir + "/calls", calls);
  CHECK_EQ(calls, std::string("news\nfinviz\n"));
  // a job started with the group loaded: the environment first, no script run
  setenv("FINVIZ_AUTH_TOKEN", "fake-env-token", 1);
  CHECK(keys.field("market/finviz", "auth_token", v));
  CHECK_EQ(v, std::string("fake-env-token"));
  unsetenv("FINVIZ_AUTH_TOKEN");
  CHECK(!keys.field("market/nope", "x", v));
  // no script: refused by name
  J nomap = key_map_json(dir + "/missing.sh");
  news::KeyMap m2;
  errs.clear();
  news::load_key_map(nomap, m2, errs);
  news::StoreKeys k2(m2);
  CHECK(!k2.field("market/alpaca", "key_id", v));
  CHECK(k2.why().find("no drsecrets script") != std::string::npos);
}

TEST(live_keys_without_a_map_send_no_key) {
  std::string dir = osa_test::scratch("fetch_keys_nomap");
  news::LiveKeys keys(dir, dir);   // neither folder has etc/key_map.json
  CHECK(!keys.ready());
  std::string v;
  CHECK(!keys.field("market/alpaca", "key_id", v));
  CHECK(keys.why().find("key map") != std::string::npos);
}

// ---- the live snapshots for the news hot path (market_snapshots.h) ----
TEST(snapshots_alpaca_then_yahoo_and_boats_paid_only) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(snapshots_keep_the_newest_files) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(snapshots_skip_follows_each_feeds_session) {
  // A98: sip 04:00-20:00 ET as before; boats only in the overnight session before a trading day
  auto t = [](int y, int m, int d, int h) { return cal::from_et(cal::Date{y, m, d}, h * 60); };
  CHECK(snapshots_skip("sip", t(2026, 12, 18, 10)).empty());
  CHECK(snapshots_skip("sip", t(2026, 12, 18, 21)).find("outside the sip session") == 0);
  CHECK(snapshots_skip("boats", t(2026, 12, 18, 10)).find("no overnight session now") == 0);
  CHECK(snapshots_skip("boats", t(2026, 12, 18, 21)).find("no overnight session: 2026-12-19 is not a trading day") == 0);
  CHECK(snapshots_skip("boats", t(2026, 12, 19, 1)).find("no overnight session: 2026-12-19") == 0);
  CHECK(snapshots_skip("boats", t(2026, 12, 20, 21)).empty());   // Sunday night before Monday
  CHECK(snapshots_skip("boats", t(2026, 12, 21, 2)).empty());
  CHECK(snapshots_skip("boats", t(2026, 12, 21, 21)).empty());
  CHECK(snapshots_skip("boats", t(2026, 12, 24, 21)).find("2026-12-25 is not a trading day") != std::string::npos);
}

TEST_MAIN()
