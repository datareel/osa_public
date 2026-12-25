// SPDX-License-Identifier: GPL-3.0-or-later
// The market data service's pieces: the Python text form, the ticker guard, periods, aggregations, the cache merge,
// the config loader, the feeds-owner guard, the requests (no key in a URL), the chain and a failed request's cost.
#include <chrono>
#include <filesystem>
#include <set>

#include "json_io.h"
#include "market_config.h"
#include "market_feed.h"
#include "market_fetch.h"
#include "market_gainers.h"
#include "market_hourly.h"
#include "market_json.h"
#include "market_sip_cache.h"
#include "market_runners.h"
#include "market_splits.h"
#include "sources/sources.h"
#include "test_main.h"

using namespace osa;
using namespace osa::market;

TEST(py_repr_matches_python) {
  CHECK_EQ(py_repr(13.0), std::string("13.0"));
  CHECK_EQ(py_repr(656.44), std::string("656.44"));
  CHECK_EQ(py_repr(5020.0), std::string("5020.0"));
  CHECK_EQ(py_repr(1e-05), std::string("1e-05"));
  CHECK_EQ(py_repr(0.0001), std::string("0.0001"));
  CHECK_EQ(py_repr(1e16), std::string("1e+16"));
  CHECK_EQ(py_repr(1234567890123456.0), std::string("1234567890123456.0"));
  CHECK_EQ(py_repr(-0.0), std::string("-0.0"));
  CHECK_EQ(py_repr(0.1 + 0.2), std::string("0.30000000000000004"));
  CHECK_EQ(py_repr(151876908.0), std::string("151876908.0"));
}

TEST(py_dumps_matches_json_dumps) {
  OJ x = OJ::object();
  x["k"] = "m";
  x["ts"] = 1796720400;
  x["o"] = 656.44;
  x["n"] = nullptr;
  x["a"] = OJ::array({1, 2.5, "é"});
  CHECK_EQ(py_dumps(x), std::string("{\"k\": \"m\", \"ts\": 1796720400, \"o\": 656.44, \"n\": null, \"a\": [1, 2.5, \"\\u00e9\"]}"));
  CHECK_EQ(state_text({{"B", "2026-12-14"}, {"A", "2026-12-11"}}),
           std::string("{\n \"backfilled\": {\n  \"A\": \"2026-12-11\",\n  \"B\": \"2026-12-14\"\n }\n}\n"));
  CHECK_EQ(py_dumps(OJ::object()), std::string("{}"));
}

TEST(ticker_guard) {
  CHECK(valid_symbol("BRK.B"));
  CHECK(valid_symbol("BF-B"));
  CHECK(!valid_symbol("(BARS,"));
  CHECK(!valid_symbol("ABCDEFGHIJK"));
  CHECK(!valid_symbol("aapl"));
  auto w = list_words("AAPL, msft  # OOA watch list: (bars, ignore)\n# comment line\nTSLA\n");
  CHECK_EQ(w.size(), static_cast<size_t>(3));
  CHECK_EQ(w[1], std::string("MSFT"));
  std::vector<std::string> dropped;
  auto v = keep_valid({"AAPL", "(BARS,", "AAPL", "(BARS,"}, dropped);
  CHECK_EQ(v.size(), static_cast<size_t>(2));
  CHECK_EQ(dropped.size(), static_cast<size_t>(1));
  CHECK_EQ(api_symbol("BF-B"), std::string("BF.B"));
  CHECK_EQ(api_symbol("^VIX"), std::string(""));
  CHECK_EQ(api_symbol("SHOP.TO"), std::string(""));
}

TEST(periods) {
  Ts now = cal::from_et(cal::Date{2026, 12, 14}, 600);   // Monday
  CHECK_EQ(day_iso(period_first_day("5d", now)), std::string("2026-12-08"));
  CHECK_EQ(day_iso(period_first_day("1y", now)), std::string("2025-12-13"));
  CHECK_EQ(day_iso(period_first_day("ytd", now)), std::string("2026-01-01"));
  CHECK_EQ(period_first_day("bad", now), -1L);
}

TEST(aggregations) {
  std::vector<OJ> recs;
  Ts t0 = cal::from_et(cal::Date{2026, 12, 14}, 570);
  for(int i = 0; i < 7; i++) {
    OJ r = {{"t", iso_utc(t0 + i * 60)}, {"o", 10.0 + i}, {"h", 11.0 + i}, {"l", 9.0 + i}, {"c", 10.5 + i}, {"v", 100}};
    recs.push_back(r);
  }
  auto m1 = to_bars(recs, Frame::Minute, 240, 1200);
  auto five = aggregate(m1, 300);
  CHECK_EQ(five.size(), static_cast<size_t>(2));
  CHECK_EQ(five[0].o, 10.0);
  CHECK_EQ(five[0].h, 15.0);
  CHECK_EQ(five[0].l, 9.0);
  CHECK_EQ(five[0].c, 14.5);
  CHECK_EQ(five[0].v, 500.0);
  // the hours as Yahoo cuts them: 9:30-10:29 one bar, 10:30 the next
  std::vector<OJ> m30;
  for(int i = 0; i < 4; i++) m30.push_back({{"t", iso_utc(t0 + i * 1800)}, {"o", 1.0}, {"h", 2.0 + i}, {"l", 0.5}, {"c", 1.5}, {"v", 10}});
  auto h = yahoo_hours(to_bars(m30, Frame::Minute, 570, 960, false), 60);
  CHECK_EQ(h.size(), static_cast<size_t>(2));
  CHECK_EQ(h[0].t, t0);
  CHECK_EQ(h[1].t, t0 + 3600);
  CHECK_EQ(h[1].h, 5.0);
  // outside the window: dropped; a duplicate time keeps the last record
  recs.push_back({{"t", iso_utc(t0 + 60)}, {"o", 99.0}, {"h", 99.0}, {"l", 99.0}, {"c", 99.0}, {"v", 1}});
  recs.push_back({{"t", iso_utc(cal::from_et(cal::Date{2026, 12, 14}, 1210))}, {"o", 1.0}, {"h", 1.0}, {"l", 1.0}, {"c", 1.0}, {"v", 1}});
  auto m1b = to_bars(recs, Frame::Minute, 240, 1200);
  CHECK_EQ(m1b.size(), static_cast<size_t>(7));
  CHECK_EQ(m1b[1].o, 99.0);
}

TEST(cache_merge_newer_minute_wins) {
  std::string out = osa_test::scratch("market_cache");
  OJ a = OJ::parse(R"({"c": 1.5, "h": 2, "l": 1, "n": 3, "o": 1, "t": "2026-12-14T14:31:00Z", "v": 10, "vw": 1.2})");
  OJ b = OJ::parse(R"({"c": 1.6, "h": 2, "l": 1, "n": 4, "o": 1, "t": "2026-12-14T14:31:00Z", "v": 12, "vw": 1.3})");
  OJ c = OJ::parse(R"({"c": 1.7, "h": 2, "l": 1, "o": 1, "t": "2026-12-14T14:30:00Z", "v": 5})");
  CHECK_EQ(cache_put(out, "2026-12-14", "abc", {a}), 1LL);
  CHECK_EQ(cache_put(out, "2026-12-14", "ABC", {b, c}), 2LL);
  std::string text;
  CHECK(read_text(out + "/var/osa_sip/cache/bars1m/2026-12-14/ABC.json", text));
  CHECK_EQ(text, std::string("[{\"t\": \"2026-12-14T14:30:00Z\", \"o\": 1, \"h\": 2, \"l\": 1, \"c\": 1.7, \"v\": 5, \"vw\": null}, "
                             "{\"t\": \"2026-12-14T14:31:00Z\", \"o\": 1, \"h\": 2, \"l\": 1, \"c\": 1.6, \"v\": 12, \"vw\": 1.3}]"));
  for(const char *d : {"2026-12-10", "2026-12-11", "2026-12-12"}) std::filesystem::create_directories(out + "/var/osa_sip/cache/bars1m/" + d);
  auto gone = cache_prune(out, 3);
  CHECK_EQ(gone.size(), static_cast<size_t>(1));
  CHECK_EQ(gone[0], std::string("2026-12-10"));
}

// a writer does not rewrite a file it did not change: the readers (OTT's same-run and age checks) judge freshness by
// the mtime, so a rewrite of the same bytes would make an old file look fresh. The feed cache: putting rows it
// already holds keeps the file's mtime; a new row rewrites it (test_news_contract has the same test for the news
// export).
TEST(unchanged_file_keeps_its_mtime) {
  namespace fs = std::filesystem;
  std::string out = osa_test::scratch("market_cache_mtime");
  OJ a = OJ::parse(R"({"c": 1.5, "h": 2, "l": 1, "o": 1, "t": "2026-12-14T14:31:00Z", "v": 10, "vw": 1.2})");
  OJ b = OJ::parse(R"({"c": 1.7, "h": 2, "l": 1, "o": 1, "t": "2026-12-14T14:32:00Z", "v": 5, "vw": 1.1})");
  std::string p = out + "/var/osa_sip/cache/bars1m/2026-12-14/ABC.json";
  CHECK_EQ(cache_put(out, "2026-12-14", "ABC", {a}), 1LL);
  auto old = fs::file_time_type::clock::now() - std::chrono::hours(2);
  fs::last_write_time(p, old);
  std::string before, after;
  CHECK(read_text(p, before));
  CHECK_EQ(cache_put(out, "2026-12-14", "ABC", {a}), 1LL);   // the same row again: the same bytes
  CHECK(fs::last_write_time(p) == old);
  CHECK(read_text(p, after));
  CHECK_EQ(after, before);
  CHECK_EQ(cache_put(out, "2026-12-14", "ABC", {b}), 2LL);   // a new row: rewritten
  CHECK(fs::last_write_time(p) > old);
}

TEST(config_typed_and_refused) {
  MarketConfig c;
  std::string why;
  CHECK(parse_config(J::parse(R"({"feed": {"every_sec": 30, "bars_chain": ["alpaca_sip", "alpaca_iex"]}, "quotes": {"keep_days": 20}})"), c, why));
  CHECK_EQ(c.feed.every_sec, 30);
  CHECK_EQ(c.feed.bars_chain.size(), static_cast<size_t>(2));
  CHECK_EQ(c.quotes.keep_days, 20);
  MarketConfig d;
  CHECK(!parse_config(J::parse(R"({"feed": {"every_secs": 30}})"), d, why));
  CHECK(why.find("unknown setting") != std::string::npos);
  CHECK(!parse_config(J::parse(R"({"feed": {"every_sec": 1}})"), d, why));
  CHECK(!parse_config(J::parse(R"({"feed": {"bars_chain": ["yahoo"]}})"), d, why));
  CHECK(!parse_config(J::parse(R"({"feed": {"api_key": "x"}})"), d, why));
  CHECK(why.find("key store") != std::string::npos);
  CHECK(!parse_config(J::parse(R"({"feed": {"index_symbols": ["(BARS,"]}})"), d, why));
  CHECK_EQ(d.feed.every_sec, 60);   // nothing applied from a refused file
  // D51: the mtf / htf caches for the candidates by default; "listed" or nothing else
  CHECK_EQ(d.feed.sip_cache_symbols, std::string("candidates"));
  CHECK(parse_config(J::parse(R"({"feed": {"sip_cache_symbols": "listed"}})"), c, why));
  CHECK_EQ(c.feed.sip_cache_symbols, std::string("listed"));
  CHECK(!parse_config(J::parse(R"({"feed": {"sip_cache_symbols": "all"}})"), d, why));
  // the repo's etc/market.json is valid
  std::string w2;
  MarketConfig repo = load_config("/nonexistent", std::string(OSA_BUILD_REPO), w2);
  CHECK_EQ(w2, std::string(""));
  CHECK_EQ(repo.feed.sip_cache_symbols, std::string("candidates"));
}

TEST(feeds_owner_guard_refuses_by_default) {
  std::string prod_root = osa_test::scratch("market_guard");
  std::string jobs = prod_root + "/etc/jobs.json", why;
  atomic_write(jobs, R"({"jobs": [{"name": "market_feed", "enabled": true}, {"name": "market_quotes", "enabled": false}]})");
  CHECK(!live_allowed(prod_root, jobs, "market_feed", false, why));                // no --live
  CHECK(!live_allowed(prod_root, jobs, "market_quotes", true, why));               // job disabled
  CHECK(!live_allowed(prod_root, jobs, "market_feed", true, why));                 // no feeds_owner.json: the old OSA owns
  CHECK(why.find("old_osa owns") != std::string::npos);
  atomic_write(prod_root + "/etc/feeds_owner.json", R"({"owner": "old_osa"})");
  CHECK(!live_allowed(prod_root, jobs, "market_feed", true, why));
  atomic_write(prod_root + "/etc/feeds_owner.json", R"({"schema": "feeds_owner/1", "owner": "osa"})");
  CHECK(live_allowed(prod_root, jobs, "market_feed", true, why));
  // the repo's job list: every market job is there and disabled
  J j;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/jobs.json", j));
  int market = 0;
  for(auto &x : j["jobs"])
    if(x["command"].size() > 2 && x["command"][1] == "market" && x["command"][2] != "feeds_check" &&
       x["command"][2] != "hour-marks") {   // feeds_check: ops, not this port; hour-marks: no request (on)
      market++;
      CHECK(x["enabled"] == false);
      CHECK(x["command"].size() > 3 && x["command"][3] == "--live");
    }
  CHECK_EQ(market, 19);   // market_feed, sip_quote_poller, market_info_table, market_history_tam / _fam (+ _follow), market_screener, market_fundamentals, market_fam_fundamentals, market_gainers, market_snapshots_sip / _boats, market_tam_report, market_splits, market_runners, market_hourly_bars, market_hv_picks, market_tech_bars
}

// A433: the recorded corporate actions answer (AAPL's 4 for 1 of 2020) through the splits job
namespace {
struct SplitsFetcher : news::Fetcher {
  std::vector<news::Response> answers;
  std::vector<news::Request> asked;
  news::Response get(const news::Request &r) override {
    asked.push_back(r);
    if(answers.empty()) return news::Response{};
    news::Response a = answers.front();
    answers.erase(answers.begin());
    return a;
  }
};
news::Response http(int status, const std::string &body) {
  news::Response r;
  r.status = status;
  r.body = body;
  return r;
}
}  // namespace
TEST(a433_splits_job_writes_the_file_and_keeps_it_on_a_failure) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A439: the answer's cash dividends go into the same file; two of one day are one sum, a row with no rate is left out
// `market runners`: the selection is a PRIVATE CORE STUB in this public copy (market_runners.h): no stock is listed,
// and a whole run writes the day's empty list
TEST(runners_stub_lists_nothing) {
  std::string root = osa_test::scratch("market_runners"), snaps = root + "/snapshots", file = root + "/edge/list.json";
  Ts now = cal::from_et(cal::Date{2026, 12, 23}, 565);   // Wednesday 09:25
  std::filesystem::create_directories(snaps + "/sip");
  osa::J snap{{"latestTrade", {{"p", 10}, {"t", "2026-12-23T14:20:00.123Z"}}}, {"dailyBar", {{"c", 5}, {"t", "2026-12-22T05:00:00Z"}}},
               {"prevDailyBar", {{"c", 4.9}, {"t", "2026-12-21T05:00:00Z"}}}};
  CHECK(runner_candidates(osa::J{{"QZRN", snap}}, {{"QZRN", "Qz Runner Inc. Common Stock"}}, now).empty());
  CHECK(atomic_write(snaps + "/sip/" + std::to_string(now - 60) + ".json", osa::J{{"QZRN", snap}}.dump()));
  CHECK(atomic_write(snaps + "/assets.json", R"({"QZRN": "Qz Runner Inc. Common Stock"})"));
  SplitsFetcher f;   // asked for nothing: no row
  RunnersReport r = runners_cycle(f, snaps, file, now);
  CHECK(r.ok);
  CHECK_EQ(r.rows, 0u);
  CHECK(f.asked.empty());
}

TEST(a439_the_splits_file_carries_the_dividends) {
  std::string out = osa_test::scratch("market_dividends");
  SplitsFetcher f;
  f.answers = {http(200, R"({"corporate_actions": {"cash_dividends": [
    {"symbol": "BRK.B", "ex_date": "2020-08-20", "rate": 0.5, "special": false, "payable_date": "2020-09-01"},
    {"symbol": "BRK.B", "ex_date": "2020-08-20", "rate": 0.25, "special": true, "payable_date": "2020-09-01"},
    {"symbol": "AAPL", "ex_date": "2020-08-07", "rate": null}]}, "next_page_token": null})")};
  SplitsReport r = splits_cycle(f, out, {"AAPL", "BRK-B"}, cal::from_et(cal::Date{2020, 8, 31}, 135));
  CHECK(r.ok && r.dividends == 1);
  std::vector<Dividend> d;
  CHECK(load_dividends(splits_path(out), d));
  CHECK(d.size() == 1 && d[0].symbol == "BRK-B" && d[0].ex_date == "2020-08-20" && d[0].rate == 0.75);
}

TEST(requests_hold_no_key) {
  auto r = sources::bars_request("alpaca_sip", {"AAPL", "BRK.B"}, "1Min", cal::from_et(cal::Date{2026, 12, 14}, 240), 0, "all", "");
  std::string url = news::full_url(r);
  CHECK(url.find("symbols=AAPL%2CBRK.B&timeframe=1Min&start=2026-12-14T09%3A00%3A00Z&limit=10000&feed=sip&adjustment=all&sort=asc") !=
        std::string::npos);
  CHECK_EQ(r.headers[0].second, std::string("{key:key_id}"));
  CHECK_EQ(r.key_record, std::string("market/alpaca"));
  auto t = sources::table_request(111, "exch_nasd,sh_avgvol_o2000,geo_usa", "", "");
  CHECK(news::full_url(t).find("v=111&f=exch_nasd%2Csh_avgvol_o2000%2Cgeo_usa&auth={key:auth_token}") != std::string::npos);
  bool threw = false;
  try {
    sources::bars_request("yahoo", {"AAPL"}, "1Min", 0, 0, "all", "");
  } catch(const std::exception &) {
    threw = true;
  }
  CHECK(threw);
}

TEST(chain_and_failed_request_cost) {
  // the first source refuses (HTTP 403), the second answers; an invalid symbol is asked again without it
  struct F : news::Fetcher {
    int calls = 0;
    news::Response get(const news::Request &r) override {
      calls++;
      std::string syms;
      for(auto &p : r.params)
        if(p.first == "symbols") syms = p.second;
      if(r.source == "alpaca_sip") return {403, "forbidden", ""};
      if(syms.find("BAD") != std::string::npos) return {400, "{\"message\":\"invalid symbol: BAD\"}", ""};
      return {200, R"({"bars": {"AAPL": [{"t": "2026-12-14T14:30:00Z", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 7}]}, "next_page_token": null})", ""};
    }
  } f;
  BarsQuery q;
  q.symbols = {"AAPL", "BAD", "^VIX"};
  BarsResult r = fetch_bars(f, {"alpaca_sip", "alpaca_iex"}, q);
  CHECK_EQ(r.bars.size(), static_cast<size_t>(1));
  CHECK_EQ(r.invalid.size(), static_cast<size_t>(1));
  CHECK_EQ(r.by_source["alpaca_iex"], 1);
  CHECK_EQ(r.failed, 0);
  CHECK_EQ(r.missing.size(), static_cast<size_t>(2));   // ^VIX (not on the API) and BAD
  // a disabled fetcher: every request fails, nothing is written, the error says why
  news::DisabledFetcher off;
  BarsResult r2 = fetch_bars(off, {"alpaca_sip"}, q);
  CHECK_EQ(r2.failed, 1);
  CHECK(r2.bars.empty());
  CHECK(r2.error.find("disabled") != std::string::npos);
}

// A478: one stock that has not traded today no longer makes every poll read the whole day of the others
TEST(a478_minute_bars_are_asked_by_how_old_the_last_one_is) {
  Ts now = cal::from_et(cal::Date{2026, 12, 23}, 14 * 60), open4 = cal::from_et(cal::Date{2026, 12, 23}, 240);
  auto g = minute_groups({{"NEW", open4}, {"AAA", now - 60}, {"BBB", now - 180}, {"SLOW", now - 3600}}, now);
  CHECK_EQ(g.size(), static_cast<size_t>(3));
  CHECK(g[0].symbols == (std::vector<std::string>{"AAA", "BBB"}) && g[0].start == now - 180);
  CHECK(g[1].symbols == std::vector<std::string>{"SLOW"} && g[1].start == now - 3600);
  CHECK(g[2].symbols == std::vector<std::string>{"NEW"} && g[2].start == open4);
  CHECK_EQ(minute_groups({{"AAA", now - 60}}, now).size(), static_cast<size_t>(1));
  CHECK(minute_groups({}, now).empty());
}

TEST(feed_symbols_from_lists) {
  std::string in = osa_test::scratch("market_syms");
  atomic_write(in + "/screeners/sip/reports/sip_candidates.csv", "\xef\xbb\xbfTicker,X\n aapl ,1\n,2\nMSFT,3\n");
  atomic_write(in + "/screeners/sip/reports/sip_movers_regular.csv", "Ticker\nTSLA\nAAPL\n");
  atomic_write(in + "/market/inputs/extra_symbols.txt", "# OOA underlyings (bars, options)\nNVDA SPY\n");
  FeedSymbols s = feed_symbols(in, {"amd"}, {"SPY", "QQQ"});
  std::vector<std::string> want = {"AAPL", "NAN", "MSFT", "TSLA", "NVDA", "SPY", "AMD", "QQQ"};
  CHECK(s.symbols == want);
  CHECK_EQ(s.index_only.size(), static_cast<size_t>(1));
  CHECK(s.index_only.count("QQQ") == 1);
  CHECK(s.dropped.empty());
  std::set<std::string> cands = {"AAPL", "NAN", "MSFT"};
  CHECK(s.candidates == cands);
  // D45: the hold books' symbols (hold_symbols/1) join the one feed after the lists, before the index funds
  atomic_write(in + "/hold_symbols.json", R"({"schema": "hold_symbols/1", "symbols": ["LLY", "msft", "bad sym"], "cores": {}})");
  std::vector<std::string> hold = read_hold_symbols(in + "/hold_symbols.json");
  CHECK_EQ(hold.size(), static_cast<size_t>(3));
  FeedSymbols h = feed_symbols(in, {}, {"SPY", "QQQ"}, hold);
  std::vector<std::string> want_h = {"AAPL", "NAN", "MSFT", "TSLA", "NVDA", "SPY", "LLY", "QQQ"};
  CHECK(h.symbols == want_h);
  CHECK_EQ(h.dropped.size(), static_cast<size_t>(1));   // "BAD SYM"
  CHECK(!h.candidates.count("LLY"));
  // A123: the SIP manager's day_symbols/1 (the day cores' held / working symbols) is read the same way
  atomic_write(in + "/day_symbols.json", R"({"schema": "day_symbols/1", "symbols": ["ORKA"], "cores": {"public": ["ORKA"]}})");
  CHECK(read_hold_symbols(in + "/day_symbols.json") == std::vector<std::string>{"ORKA"});
  atomic_write(in + "/news.json", R"({"schema": "news_symbols/1", "symbols": ["GAPR"]})");   // A479
  CHECK(read_hold_symbols(in + "/news.json") == std::vector<std::string>{"GAPR"});
  atomic_write(in + "/other.json", R"({"schema": "other/1", "symbols": ["LLY"]})");
  CHECK(read_hold_symbols(in + "/other.json").empty());
  CHECK(read_hold_symbols(in + "/missing.json").empty());
  CHECK(read_hold_symbols("").empty());
}

// the trader's caches: the prior weekdays (holidays count, as in the trader); a failed request writes nothing
TEST(sip_cache_prior_days_and_failure) {
  auto d = [](int y, int m, int dd) { return cal::days_from_civil(cal::Date{y, m, dd}); };
  std::vector<long> want = {d(2026, 12, 9), d(2026, 12, 10), d(2026, 12, 11)};
  CHECK(prior_weekdays(d(2026, 12, 14)) == want);
  std::vector<long> want2 = {d(2026, 12, 23), d(2026, 12, 24), d(2026, 12, 25)};
  CHECK(prior_weekdays(d(2026, 12, 28)) == want2);
  std::string out = osa_test::scratch("market_sip_cache_fail");
  news::DisabledFetcher off;
  Ts now = cal::from_et(cal::Date{2026, 12, 14}, 600);
  SipCacheReport r = sip_cache_poll(off, {"alpaca_sip"}, out, {"AAPL"}, now, 1800);
  CHECK_EQ(r.mtf + r.htf, 0);
  CHECK(r.failed > 0);
  CHECK(!std::filesystem::exists(mtf_path(out, d(2026, 12, 14), "AAPL")));
  CHECK(!std::filesystem::exists(htf_path(out, d(2026, 12, 14), "AAPL")));
}

// A276 (H11): the half day (12/24/2026, a Thursday: close 13:00, after hours to 17:00) at the market data level
TEST(a276_half_day_scan_phase_and_regular_window) {
  cal::Date eve{2026, 12, 24}, mon{2026, 12, 21};
  CHECK_EQ(scan_phase(cal::from_et(eve, 600)), std::string("regular"));
  CHECK_EQ(scan_phase(cal::from_et(eve, 779)), std::string("regular"));
  CHECK_EQ(scan_phase(cal::from_et(eve, 780)), std::string("post"));     // 13:00: the gainers scan is the after-hours scan
  CHECK_EQ(scan_phase(cal::from_et(eve, 900)), std::string("post"));     // 15:00: not "regular" any more
  CHECK_EQ(scan_phase(cal::from_et(eve, 1019)), std::string("post"));
  CHECK_EQ(scan_phase(cal::from_et(eve, 1020)), std::string("closed"));  // after hours end at 17:00
  CHECK_EQ(scan_phase(cal::from_et(mon, 900)), std::string("regular"));  // a full day is as before
  CHECK_EQ(scan_phase(cal::from_et(mon, 960)), std::string("post"));
  CHECK_EQ(scan_phase(cal::from_et(mon, 1199)), std::string("post"));
  // a regular-hours window (570-960) ends at 13:00 on the half day; the 30 minute bars bucket into Yahoo hours to it
  std::vector<OJ> m30;
  Ts t0 = cal::from_et(eve, 570);
  for(int i = 0; i < 14; i++) m30.push_back({{"t", iso_utc(t0 + i * 1800)}, {"o", 1.0}, {"h", 2.0}, {"l", 0.5}, {"c", 1.0 + i}, {"v", 10}});
  auto reg = to_bars(m30, Frame::Minute, 570, 960, false);
  CHECK_EQ(reg.size(), static_cast<size_t>(7));   // 9:30 .. 12:30
  CHECK_EQ(reg.back().c, 7.0);
  auto all = to_bars(m30, Frame::Minute, 240, 1200, false);
  CHECK_EQ(all.size(), static_cast<size_t>(14));  // a 240-1200 window is not cut
  auto h = yahoo_hours(all, 60);
  // 9:30, 10:30, 11:30, 12:30 (12:30 only: the 13:00 bar starts the after hours), then 13:00, 14:00, 15:00, 16:00
  CHECK_EQ(h.size(), static_cast<size_t>(8));
  CHECK_EQ(h[3].t, cal::from_et(eve, 750));
  CHECK_EQ(h[3].c, 7.0);
  CHECK_EQ(h[4].t, cal::from_et(eve, 780));
  CHECK_EQ(h[4].c, 9.0);
}

// ---------------- the hourly market volume (market_hourly.h) ----------------
namespace {
namespace fs = std::filesystem;
const cal::Date kHvDay{2026, 12, 22};   // a Tuesday
// a snapshot of 12 stocks: S00..S11, day volume vol(i), price 10 + i, last close 9 + i; daily bar of `bar_day`
J hv_snapshot(const std::string &bar_day, double vol_base) {
  J s = J::object();
  for(int i = 0; i < 12; i++) {
    char sym[4];
    std::snprintf(sym, sizeof sym, "S%02d", i);
    s[sym] = {{"dailyBar", {{"t", bar_day + "T05:00:00Z"}, {"c", 10 + i}, {"v", vol_base * (i + 1)}}},
              {"latestTrade", {{"p", 10 + i}, {"t", "x"}}},
              {"prevDailyBar", {{"c", 9 + i}, {"v", 1000000}}}};
  }
  s["NOPX"] = {{"dailyBar", {{"t", bar_day + "T05:00:00Z"}, {"v", 5}}}};   // no last trade: left out
  s["_source"] = "alpaca_sip";
  return s;
}
void hv_put(const std::string &dir, Ts t, const J &snap) { atomic_write(dir + "/" + std::to_string(t) + ".json", snap.dump()); }
}  // namespace

TEST(hour_marks_take_the_nearest_snapshot_and_test_the_basis) {
  std::string root = osa_test::scratch("hour_marks");
  std::string snaps = root + "/snaps", marks = root + "/marks";
  fs::create_directories(snaps);
  // 04:00 stale daily bar (no volume yet: yesterday's bar), 05:00 near two files, 08 / 09 today's bar with volume,
  // 10:00, the close, 17:00 and 18:00 (grown: the post-market prints count); 06:00 / 07:00 none (missed)
  hv_put(snaps, cal::from_et(kHvDay, 240, 30), hv_snapshot("2026-12-21", 7));
  hv_put(snaps, cal::from_et(kHvDay, 298), hv_snapshot("2026-12-22", 1));   // 04:58: 2 minutes off
  hv_put(snaps, cal::from_et(kHvDay, 303), hv_snapshot("2026-12-22", 2));   // 05:03: 3 minutes off
  hv_put(snaps, cal::from_et(kHvDay, 480), hv_snapshot("2026-12-22", 50));
  hv_put(snaps, cal::from_et(kHvDay, 540), hv_snapshot("2026-12-22", 100));
  hv_put(snaps, cal::from_et(kHvDay, 600), hv_snapshot("2026-12-22", 1000));
  hv_put(snaps, cal::from_et(kHvDay, 660), hv_snapshot("2026-12-22", 1500));
  hv_put(snaps, cal::from_et(kHvDay, 960), hv_snapshot("2026-12-22", 5000));
  hv_put(snaps, cal::from_et(kHvDay, 1020), hv_snapshot("2026-12-22", 5100));
  hv_put(snaps, cal::from_et(kHvDay, 1080), hv_snapshot("2026-12-22", 5200));
  // before the first mark: nothing
  HourMarksReport r0 = hour_marks_cycle(snaps, marks, cal::from_et(kHvDay, 241));
  CHECK(!r0.skipped.empty());
  HourMarksReport r = hour_marks_cycle(snaps, marks, cal::from_et(kHvDay, 18 * 60 + 5));
  CHECK_EQ(r.error, std::string(""));
  CHECK_EQ(r.marked.size(), size_t(9));   // 04 05 08 09 10 11 16 17 18
  CHECK_EQ(r.missed.size(), size_t(6));   // 06 07 12 13 14 15
  J doc;
  CHECK(read_json(marks + "/2026-12-22.json", doc));
  CHECK_EQ(doc["schema"], J("hour_marks/1"));
  CHECK_EQ(doc["marks"]["05"]["snapshot"].get<Ts>(), cal::from_et(kHvDay, 298));
  CHECK_EQ(doc["marks"]["05"]["snapshot_et"], J("2026-12-22T04:58:00"));
  CHECK_EQ(doc["marks"]["04"]["values"]["S00"][0].get<long>(), 0L);   // a stale daily bar: no volume of the day
  CHECK_EQ(doc["marks"]["04"]["values"]["S00"][2].get<double>(), 10.0);   // its close is the last close
  CHECK_EQ(doc["marks"]["04"]["volume_basis"], J("regular_only"));
  CHECK_EQ(doc["marks"]["05"]["volume_basis"], J("incl_ext"));
  CHECK(!doc["marks"]["05"]["values"].contains("NOPX"));
  CHECK(!doc["marks"]["05"]["values"].contains("_source"));
  CHECK_EQ(doc["marks"]["10"]["values"]["S01"][0].get<long>(), 2000L);
  CHECK_EQ(doc["marks"]["10"]["values"]["S01"][1].get<double>(), 11.0);
  CHECK_EQ(doc["marks"]["10"]["values"]["S01"][2].get<double>(), 10.0);
  CHECK_EQ(doc["premarket_test"]["result"], J("incl_ext"));
  CHECK_EQ(doc["premarket_test"]["hour"].get<int>(), 5);
  CHECK_EQ(doc["postmarket_test"]["result"], J("incl_ext"));
  CHECK_EQ(doc["postmarket_test"]["grew"].get<int>(), 12);
  CHECK_EQ(doc["marks"]["10"]["volume_basis"], J("incl_ext"));
  CHECK_EQ(doc["marks"]["17"]["volume_basis"], J("incl_ext"));
  CHECK_EQ(doc["marks"]["17"]["provider"], J("alpaca_sip"));
  // a second pass: nothing new, the file is not written again
  HourMarksReport r2 = hour_marks_cycle(snaps, marks, cal::from_et(kHvDay, 18 * 60 + 10));
  CHECK(r2.marked.empty());
  CHECK_EQ(r2.file, std::string(""));
  // a weekend: skipped
  CHECK(!hour_marks_cycle(snaps, marks, cal::from_et(cal::Date{2026, 12, 26}, 600)).skipped.empty());
}

TEST(hour_marks_premarket_without_volume_is_regular_only) {
  std::string root = osa_test::scratch("hour_marks_reg");
  std::string snaps = root + "/snaps", marks = root + "/marks";
  fs::create_directories(snaps);
  for(int h = 4; h <= 9; h++) hv_put(snaps, cal::from_et(kHvDay, h * 60), hv_snapshot("2026-12-21", 9));   // yesterday's bar
  hour_marks_cycle(snaps, marks, cal::from_et(kHvDay, 8 * 60 + 5));
  J doc;
  CHECK(read_json(marks + "/2026-12-22.json", doc));
  CHECK_EQ(doc["premarket_test"]["result"], J("pending"));   // 09:00 not yet seen
  hour_marks_cycle(snaps, marks, cal::from_et(kHvDay, 9 * 60 + 5));
  CHECK(read_json(marks + "/2026-12-22.json", doc));
  CHECK_EQ(doc["premarket_test"]["result"], J("regular_only"));
  CHECK_EQ(doc["marks"]["09"]["values"]["S03"][0].get<long>(), 0L);
}

TEST(stock_kind_keeps_the_common_stocks) {
  CHECK_EQ(stock_kind("AAPL", "Apple Inc. Common Stock", "NASDAQ"), 0);
  CHECK_EQ(stock_kind("BRK.B", "Berkshire Hathaway Inc. Class B", "NYSE"), 0);
  CHECK_EQ(stock_kind("SPY", "SPDR S&P 500 ETF Trust", "ARCA"), 1);
  CHECK_EQ(stock_kind("XYZ", "Something Income Trust", "NYSE"), 1);
  CHECK_EQ(stock_kind("ABC", "ABC Holdings", "BATS"), 1);                      // ARCA / BATS: a fund
  CHECK_EQ(stock_kind("ABCDW", "ABC Holdings Warrants", "NASDAQ"), 2);
  CHECK_EQ(stock_kind("ABCDU", "ABC Holdings", "NASDAQ"), 2);                  // 5 letters ending U
  CHECK_EQ(stock_kind("ABC.WS", "ABC Holdings", "NYSE"), 2);                   // a "." not ending A or B
  CHECK_EQ(stock_kind("EVAC", "EQV Ventures Acquisition Corp. II", "NYSE"), 2);
  CHECK_EQ(stock_kind("BULLX", "ABC Bull 2X Shares", "NASDAQ"), 1);           // not 5 letters ending WRUPZ: a fund by name
  std::string dir = osa_test::scratch("stock_kinds");
  atomic_write(dir + "/assets.json", J::array({{{"symbol", "AAPL"}, {"name", "Apple Inc."}, {"exchange", "NASDAQ"}},
                                               {{"symbol", "SPY"}, {"name", "SPDR S&P 500 ETF Trust"}, {"exchange", "ARCA"}}}).dump());
  std::string why;
  auto k = stock_kinds(dir + "/assets.json", why);
  CHECK_EQ(k.size(), size_t(2));
  CHECK_EQ(k["AAPL"], 0);
  CHECK_EQ(k["SPY"], 1);
  CHECK(stock_kinds(dir + "/none.json", why).empty());
}

namespace {
// a stored day: each stock `vol` in every slot
J hv_day(const std::map<std::string, double> &vol) {
  J syms = J::object();
  for(auto &kv : vol) {
    J a = J::array();
    for(int k = 0; k < kSlots; k++) a.push_back(kv.second);
    syms[kv.first] = a;
  }
  return J{{"schema", "halfhour_bars/1"}, {"symbols", syms}};
}
}  // namespace

TEST(hv_picks_rank_the_last_hour_by_its_growth) {
  // 20 stored days, each stock 2000 shares in every slot (a day of 64000: the mean day volume)
  std::map<std::string, double> base = {{"AAA", 2000}, {"BBB", 2000}, {"CCC", 2000}, {"DDD", 2000}, {"FND", 2000}, {"LOW", 1}};
  std::vector<J> days(20, hv_day(base));
  std::map<std::string, int> kinds = {{"AAA", 0}, {"BBB", 0}, {"CCC", 0}, {"DDD", 0}, {"FND", 1}, {"LOW", 0}};
  HvToday td;
  auto put = [&](const std::string &s, std::vector<double> v, double close) {
    v.resize(kSlots, 0);
    td.vol[s] = v;
    td.close[s] = std::vector<double>(kSlots, NAN);
    for(int i = 0; i < kSlots; i++) if(v[static_cast<size_t>(i)] > 0) td.close[s][static_cast<size_t>(i)] = close;
  };
  // k = 4 (06:00): the hour = slots 2, 3; the hour before = slots 0, 1
  put("AAA", {2000, 2000, 10000, 10000}, 10.5);   // rel 5, relp 1: growth 5
  put("BBB", {0, 0, 8000, 8000}, 10.2);           // rel 4, relp 0: growth 4 / 0.05 = 80
  put("CCC", {2000, 2000, 4000, 4000}, 10.0);    // rel 2: not picked (under 3)
  put("DDD", {2000, 2000, 18000, 18000}, 12.0);    // change 20%: not picked (over 10%)
  put("FND", {0, 0, 9000, 9000}, 10.0);          // a fund
  put("LOW", {0, 0, 9000, 9000}, 10.0);          // mean day volume 32: under 50000
  std::map<std::string, double> pc = {{"AAA", 10}, {"BBB", 10}, {"CCC", 10}, {"DDD", 10}, {"FND", 10}, {"LOW", 10}};
  J out = hv_picks_compute(td, 4, days, pc, {{"AAA", 12000}}, kinds);
  CHECK_EQ(out["schema"], J("hv_picks/1"));
  CHECK_EQ(out["store_days"].get<int>(), 20);
  CHECK_EQ(out["universe"].get<int>(), 4);   // AAA BBB CCC DDD
  CHECK_EQ(out["picks"].size(), size_t(2));
  CHECK_EQ(out["picks"][0]["symbol"], J("BBB"));
  CHECK_EQ(out["picks"][0]["growth"].get<double>(), 80.0);
  CHECK_EQ(out["picks"][0]["rank"].get<int>(), 1);
  const J &a = out["picks"][1];
  CHECK_EQ(a["symbol"], J("AAA"));
  CHECK_EQ(a["shares"].get<long>(), 20000L);
  CHECK_EQ(a["normal"].get<double>(), 4000.0);
  CHECK_EQ(a["rel"].get<double>(), 5.0);
  CHECK_EQ(a["rel_prev"].get<double>(), 1.0);
  CHECK_EQ(a["change"].get<double>(), 0.05);
  CHECK_EQ(a["dollars"].get<long>(), 210000L);
  CHECK_EQ(a["avg_volume"].get<long>(), 64000L);
  CHECK_EQ(a["day_volume"].get<long>(), 12000L);
  // x_score: every common stock of the universe with 50000 dollars in the hour, picked or not
  CHECK_EQ(out["x_score"]["AAA"].get<double>(), 83.333333);   // 100 * 5 / 6
  CHECK(out["x_score"].contains("DDD"));
  CHECK(!out["x_score"].contains("FND"));
  CHECK(!out["x_score"].contains("LOW"));
  // the first half hour (k = 1): the hour is slot 0 alone, no hour before
  J o1 = hv_picks_compute(td, 1, days, pc, {}, kinds);
  CHECK_EQ(o1["picks"].size(), size_t(0));   // AAA slot 0: rel 1
  // fewer stored days than needed: no picks
  J o2 = hv_picks_compute(td, 4, std::vector<J>(days.begin(), days.begin() + 5), pc, {}, kinds);
  CHECK_EQ(o2["picks"].size(), size_t(0));
  CHECK(o2.contains("why"));
  // a tie in growth: by symbol
  HvPicksConfig c;
  c.min_days = 1;
  c.min_avg_volume = 0;
  HvToday t2;
  t2.vol["ZZZ"] = std::vector<double>(kSlots, 0);
  t2.vol["MMM"] = std::vector<double>(kSlots, 0);
  t2.vol["ZZZ"][3] = t2.vol["MMM"][3] = 8000;
  t2.close["ZZZ"] = t2.close["MMM"] = std::vector<double>(kSlots, 10.0);
  J o3 = hv_picks_compute(t2, 4, std::vector<J>(1, hv_day({{"ZZZ", 1000}, {"MMM", 1000}})), {{"ZZZ", 10}, {"MMM", 10}}, {},
                          {{"ZZZ", 0}, {"MMM", 0}}, c);
  CHECK_EQ(o3["picks"].size(), size_t(2));
  CHECK_EQ(o3["picks"][0]["symbol"], J("MMM"));
}

TEST(newest_hv_picks_reads_the_last_half_hour) {
  std::string prod_root = osa_test::scratch("hv_picks_newest");
  std::string dir = hv_picks_dir(prod_root, "2026-12-22");
  fs::create_directories(dir);
  atomic_write(dir + "/1000.json", J{{"schema", "hv_picks/1"}, {"at", "10:00"}, {"picks", J::array()}}.dump());
  atomic_write(dir + "/1030.json", J{{"schema", "hv_picks/1"}, {"at", "10:30"}, {"picks", J::array()}}.dump());
  CHECK_EQ(newest_hv_picks(prod_root, cal::from_et(kHvDay, 640))["at"], J("10:30"));
  CHECK_EQ(newest_hv_picks(prod_root, cal::from_et(kHvDay, 620))["at"], J("10:00"));    // 10:30 not yet
  CHECK(newest_hv_picks(prod_root, cal::from_et(kHvDay, 700)).is_null());                 // 40 minutes old
  CHECK(newest_hv_picks(prod_root, cal::from_et(cal::Date{2026, 12, 23}, 640)).is_null());   // another day
}

namespace {
struct HvBarsFetcher : news::Fetcher {
  std::vector<std::string> urls;
  news::Response get(const news::Request &r) override {
    std::string q;
    for(auto &kv : r.params) q += kv.first + "=" + kv.second + "&";
    urls.push_back(q);
    // every stock asked gets one 09:30 ET bar of 2026-12-22 (14:30 UTC) and one of 19:30 ET (00:30 UTC the next day)
    return news::Response(200, R"({"bars": {"S00": [{"t": "2026-12-22T14:30:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 100},
                                               {"t": "2026-12-23T00:30:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 40}]},
                                    "next_page_token": null})");
  }
};
}  // namespace

TEST(hourly_bars_store_fills_whole_days_outside_the_session) {
  std::string prod_root = osa_test::scratch("hourly_bars");
  std::string snaps = prod_root + "/snaps";
  fs::create_directories(snaps);
  hv_put(snaps, cal::from_et(kHvDay, 600), hv_snapshot("2026-12-22", 10));
  HvBarsFetcher f;
  HourlyBarsConfig cfg;
  cfg.days = 2;
  J assets = J::array();
  for(int i = 0; i < 12; i++) {
    char sym[4];
    std::snprintf(sym, sizeof sym, "S%02d", i);
    assets.push_back({{"symbol", sym}, {"name", "Stock " + std::string(sym)}, {"exchange", i == 11 ? "ARCA" : "NYSE"}});
  }
  atomic_write(prod_root + "/assets.json", assets.dump());
  cfg.assets_file = prod_root + "/assets.json";
  HourlyBarsReport s = hourly_bars_cycle(f, snaps, hourly_bars_dir(prod_root), cal::from_et(cal::Date{2026, 12, 23}, 600), cfg);
  CHECK(!s.skipped.empty());   // the regular session: nothing asked
  CHECK(f.urls.empty());
  HourlyBarsReport r = hourly_bars_cycle(f, snaps, hourly_bars_dir(prod_root), cal::from_et(cal::Date{2026, 12, 23}, 480), cfg);
  CHECK_EQ(r.error, std::string(""));
  CHECK_EQ(r.symbols, 11);   // S11 is listed on ARCA: not a common stock
  CHECK_EQ(r.filled.size(), size_t(2));   // 12-21 then 12-22 (12-23 is not whole before 20:05)
  CHECK_EQ(r.filled[0], std::string("2026-12-21"));
  CHECK_EQ(f.urls.size(), size_t(2));
  CHECK(f.urls[0].find("timeframe=30Min") != std::string::npos);
  CHECK(f.urls[0].find("S00") != std::string::npos);
  J d;
  CHECK(read_json(hourly_bars_dir(prod_root) + "/2026-12-22.json", d));
  CHECK_EQ(d["schema"], J("halfhour_bars/1"));
  CHECK_EQ(d["asked"].get<int>(), 11);
  CHECK_EQ(d["closes"]["S00"][11].get<double>(), 1.0);
  CHECK(d["closes"]["S00"][12].is_null());
  CHECK_EQ(d["symbols"]["S00"][11].get<long>(), 100L);   // 09:30 = slot 11
  CHECK_EQ(d["symbols"]["S00"][31].get<long>(), 40L);    // 19:30 = slot 31
  CHECK_EQ(d["symbols"]["S00"].size(), size_t(kSlots));
  CHECK(read_json(hourly_bars_dir(prod_root) + "/2026-12-21.json", d));
  CHECK(d["symbols"].empty());   // the bars were of another day
  // every day stored: nothing asked
  HourlyBarsReport r2 = hourly_bars_cycle(f, snaps, hourly_bars_dir(prod_root), cal::from_et(cal::Date{2026, 12, 23}, 490), cfg);
  CHECK_EQ(f.urls.size(), size_t(2));
  CHECK(!r2.skipped.empty());
  CHECK_EQ(slot_of_minute(239), -1);
  CHECK_EQ(slot_of_minute(240), 0);
  CHECK_EQ(slot_of_minute(1199), 31);
  CHECK_EQ(slot_of_minute(1200), -1);
}

TEST_MAIN()
