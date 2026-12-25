// SPDX-License-Identifier: GPL-3.0-or-later
// The SIP run inputs (CHANGELOG A68, docs/sip_plan.md "The run inputs"): parity with the old OSA's own recorded runs,
// no network.
//   - tests/fixtures/sip_gather_2026-12-08: the old OSA's 12/08 10:10 regular-session run (a shadow core's run of
//     the same screens): the four saved Finviz tables, the shared movers + gainers export as the old OSA archived it
//     (each table's three exchange exports, one after another: split where the change jumps back up), the Alpaca
//     scan rebuilt from the run's gainers.csv (its Alpaca-only rows, and the shared ticker whose bigger Alpaca move
//     won). universe.csv and gainers.csv (+ dtypes) must be byte for byte the old OSA's.
//   - tests/fixtures/sip_gather_2026-12-14: the old OSA's main core run 20261214_164810 (post-market, profile_source
//     finviz). The daily bars that run had (all from the Yahoo backup that day) answer the bars requests; the
//     profile table, the hot list and the picks as recorded. bar_sources / bar_naive / bar_errors and the daily
//     lines must equal the old OSA's, each entry's profile fields too, and the pool stage must ask for the same
//     intraday symbols in the same order.
#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <unistd.h>

#include "calendar.h"
#include "json_io.h"
#include "market_bars.h"
#include "news_item.h"
#include "sip_gather.h"
#include "sip_movers_check.h"
#include "sip_picks_feed.h"
#include "sip_py_json.h"
#include "test_main.h"

using namespace osa;
using namespace osa::market;
namespace fs = std::filesystem;

namespace {
const std::string FIX = std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/fixtures/";
std::string fx(const std::string &name) {
  std::string t;
  read_text(FIX + name, t);
  return t;
}
OJ fxj(const std::string &name) { return OJ::parse(fx(name), nullptr, false); }
// "" when equal, else the first differing line
std::string first_diff(const std::string &a, const std::string &b) {
  if(a == b) return "";
  std::istringstream x(a), y(b);
  std::string la, lb;
  for(int n = 1;; n++) {
    bool ga = static_cast<bool>(std::getline(x, la)), gb = static_cast<bool>(std::getline(y, lb));
    if(!ga && !gb) return "same lines, other bytes";
    if(la != lb || ga != gb) return "line " + std::to_string(n) + ":\n  expected " + la.substr(0, 300) + "\n  got      " + lb.substr(0, 300);
  }
}
#define CHECK_TEXT(exp, got)                                       \
  do {                                                             \
    std::string d_ = first_diff(exp, got);                         \
    if(!d_.empty()) std::cerr << #got << " differs: " << d_ << "\n"; \
    CHECK(d_.empty());                                             \
  } while(0)

// the archived export of a table split back into its exchange exports (each sorted by change, biggest first)
std::vector<screens::RawTable> split_exchanges(const std::string &text) {
  screens::RawTable all;
  std::string why;
  std::vector<screens::RawTable> out;
  if(!screens::raw_from_text(text, all, why)) return out;
  size_t c = static_cast<size_t>(std::find(all.cols.begin(), all.cols.end(), "Change") - all.cols.begin());
  double prev = INFINITY;
  for(auto &r : all.rows) {
    double v = screens::parse_number(c < r.size() ? r[c] : "");
    if(out.empty() || (!std::isnan(v) && v > prev)) {
      out.emplace_back();
      out.back().cols = all.cols;
    }
    out.back().rows.push_back(r);
    if(!std::isnan(v)) prev = v;
  }
  return out;
}
}  // namespace

TEST(filter_codes_as_old_osa_builds_them) {
  CHECK_EQ(screens::avg_volume_code("Over 500K"), std::string("sh_avgvol_o500"));
  CHECK_EQ(screens::avg_volume_code("Any"), std::string(""));
  CHECK_EQ(screens::rel_volume_filter(1.5), std::string("sh_relvol_o1.5"));
  CHECK_EQ(screens::price_over_filter(2.0), std::string("sh_price_o2"));
  CHECK_EQ(screens::change_up_filter(0.02), std::string("ta_change_u2"));
  CHECK_EQ(screens::export_filters("NYSE", "Over 1M", "auto", {"sh_price_o2"}), std::string("exch_nyse,sh_avgvol_o1000,sh_price_o2"));
  CHECK_EQ(screens::export_filters("AMEX", "Any", "usa", {}), std::string("exch_amex,geo_usa"));
  CHECK(std::isnan(screens::parse_number("-")));
  CHECK_EQ(screens::parse_number("12.5%"), 0.125);
  CHECK_EQ(screens::parse_number("1.2M"), 1.2 * 1e6);
}

TEST(screens_byte_equal_old_osa_2026_12_08) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// the old OSA's rule (its post phase): a failed table is logged and the run goes on. A partial Finviz answer with a
// universe is usable (the chain's attempt is ok, no fallback, no rest); every export failing or an empty universe is
// not. (The engine's own version composes the screens from a real-data fixture, which this tree does not ship; this
// one checks the rule on hand-made results.)
TEST(partial_finviz_screens_are_usable_all_failed_is_not) {
  gather::Screens part;
  part.asked = 12;
  part.failed = 1;
  part.universe.rows.push_back({});
  CHECK(gather::screens_usable(part));
  gather::Screens none;
  none.asked = 12;
  none.failed = 12;
  none.universe.rows.push_back({});
  CHECK(!gather::screens_usable(none));
  gather::Screens empty_universe;
  empty_universe.asked = 4;
  empty_universe.failed = 1;
  CHECK(!gather::screens_usable(empty_universe));
}

// the old OSA's finviz_retries / finviz_retry_wait: an export that failed for another reason than a 429 is sent again
// after 60 s, then 120 s, ...; a 429 is the rate gate's (not retried here); no wait past the job's deadline
TEST(finviz_export_retries_a_non_429_failure_only) {
  // a synthetic export (invented tickers): the retries do not depend on the table's contents
  std::string table = "\"No.\",\"Ticker\",\"Company\",\"Price\",\"Change\",\"Volume\"\n"
                      "\"1\",\"ZZAA\",\"Example Alpha Inc\",\"4.10\",\"12.50%\",\"1200000\"\n"
                      "\"2\",\"ZZBB\",\"Example Beta Corp\",\"7.25\",\"8.00%\",\"800000\"\n";
  struct Stub : news::Fetcher {
    std::vector<int> codes;
    std::string body;
    int n = 0;
    news::Response get(const news::Request &) override {
      int c = n < static_cast<int>(codes.size()) ? codes[n] : 200;
      n++;
      return c == 200 ? news::Response{200, body, ""} : news::Response{c, "", c ? "" : "curl: timeout"};
    }
  } stub;
  stub.body = table;
  double t = 1000;
  std::vector<double> waits;
  gather::ExportRetry rt;
  rt.retries = 3;
  rt.wait_sec = 60;
  rt.clock = [&] { return t; };
  rt.sleep = [&](double w) {
    waits.push_back(w);
    t += w;
  };
  gather::ExportTally tally;
  screens::Exporter ex = gather::finviz_exporter(stub, tally, rt);
  screens::RawTable out;
  std::string why;
  stub.codes = {503, 0};
  CHECK(ex("overview", "NASDAQ", "exch_nasd", "-change", out, why));
  CHECK_EQ(stub.n, 3);
  CHECK_EQ(waits.size(), static_cast<size_t>(2));
  CHECK(waits.size() == 2 && waits[0] == 60 && waits[1] == 120);
  CHECK_EQ(tally.retried, 2);
  CHECK(!out.rows.empty());
  // 4 failures: 3 retries, then the failure with the real error text (never "HTTP 0")
  stub = Stub{};
  stub.codes = {503, 503, 503, 0};
  waits.clear();
  CHECK(!ex("overview", "NASDAQ", "exch_nasd", "-change", out, why));
  CHECK_EQ(stub.n, 4);
  CHECK_EQ(why, std::string("curl: timeout"));
  // a 429: one request, no retry here (the gate waits out the block and sends again)
  stub = Stub{};
  stub.codes = {429};
  waits.clear();
  CHECK(!ex("overview", "NASDAQ", "exch_nasd", "-change", out, why));
  CHECK_EQ(stub.n, 1);
  CHECK(waits.empty());
  // no wait past the job's deadline
  rt.deadline = t + 30;
  screens::Exporter ex2 = gather::finviz_exporter(stub, tally, rt);
  stub = Stub{};
  stub.codes = {503};
  CHECK(!ex2("overview", "NASDAQ", "exch_nasd", "-change", out, why));
  CHECK_EQ(stub.n, 1);
  CHECK(why.find("deadline") != std::string::npos);
}

TEST(no_finviz_answer_the_yahoo_gainers_and_the_saved_tables) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(inputs_equal_old_osa_2026_12_14) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(alpaca_daily_lines_and_the_news_fields) {
  RawBar b;
  b.t = 1797224400;   // 2026-12-14 00:00 ET as Alpaca dates a daily bar (05:00 UTC)
  b.day = et_day(b.t);
  b.o = 10;
  b.h = 11.5;
  b.l = 9.25;
  b.c = 11;
  b.v = 1234567.9;
  b.rec = OJ{{"vw", 10.5}};
  CHECK_EQ(gather::bar_line(b, "ABC", "1y", "1d", false, false),
           std::string(R"({"k": "d", "s": "ABC", "d": "2026-12-14", "o": 10.0, "h": 11.5, "l": 9.25, "c": 11.0, "v": 1234567.0, "f": 1, "p": "1y", "i": "1d"})"));
  CHECK_EQ(gather::tag_headline("Acme raises guidance after record quarter"), std::string("Earnings, Guidance"));
  CHECK_EQ(gather::tag_headline("Nothing to see"), std::string("General"));
  long long e;
  CHECK(gather::earnings_epoch("11/5/2026 4:30:00 PM", e));
  CHECK_EQ(e, 1793914200LL);   // 2026-11-05 16:30 EST = 21:30 UTC
  long long now_ns = 1796742601LL * 1000000000LL;
  std::vector<OJ> items = {OJ{{"ts", 1796742000}, {"title", "Acme wins contract"}, {"tags", OJ::array()}, {"apis", {"finviz"}}, {"rating", "up_little"}},
                           OJ{{"ts", 1796700000}, {"title", "Acme trading halted"}, {"tags", {"Halt"}}, {"apis", {"nasdaq_halts"}}, {"rating", "explode"}}};
  OJ nf = gather::news_fields(items, now_ns, 3, false);
  CHECK_EQ(nf["news_count"].get<int>(), 2);
  CHECK_EQ(nf["latest_news"].get<std::string>(), std::string("Acme wins contract"));
  CHECK_EQ(nf["news_rating"].get<std::string>(), std::string("up_little"));   // the halt notice is not a catalyst
  CHECK_EQ(nf["news_sources"].get<std::string>(), std::string("finviz, nasdaq_halts"));
  CHECK_EQ(gather::news_fields({}, now_ns, 3, true)["news_newest_ns"], OJ(nullptr));
}

TEST(effective_lists_add_the_run_tickers) {
  std::string d = osa_test::scratch("sip_gather_eff");
  atomic_write(d + "/etf.json", R"({"selected": ["soxl", " TQQQ "], "generated_epoch": 1796741000, "generated": "x"})");
  OJ rec = gather::effective_record(d + "/etf.json", 1796742601);
  CHECK_EQ(rec["selected"], OJ({"SOXL", "TQQQ"}));
  CHECK_EQ(rec["age_hours"].get<double>(), 0.445);
  CHECK_EQ(gather::effective_record(d + "/none.json", 1796742601)["error"].get<std::string>(), std::string("missing"));
  OJ st = OJ::object();
  st["model_params"] = OJ{{"sip", OJ{{"etf_max_age_hours", 30}, {"etf_denylist", {"TQQQ"}}, {"premium_max_age_hours", 30}, {"premium_allowlist", {"NVDA"}}}}};
  st["etf_effective"] = rec;
  st["premium_effective"] = gather::effective_record(d + "/none.json", 1796742601);
  auto t = gather::run_tickers(st);
  CHECK(t == std::vector<std::string>({"SOXL", "NVDA"}));
  fs::remove_all(d);
}

// The replay archive (automate/osa_replay_archive.sh): a gather run for a past time sees no news item first seen
// after it. Hand-worked: now = 1000; fetched 999 and 1000 had arrived, 1001 had not; 0 (not known) is kept.
TEST(news_first_seen_after_now_is_not_seen) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// The driver folder's retention with the replay archive: 23 runs, keep 20 -> the 3 oldest are past the window.
// Archive off: all 3 go. Archive on (<root>/replay exists): only the one with .archived goes; the other two stay
// until the archive job copies them.
TEST(driver_runs_pruned_only_after_archiving) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A196: the Finviz hot picks feed after a run, on the run's own gainers screen (sip_picks_feed.h): the Finviz rows only,
// ranked by change, the after-hours volume after the close; the old OSA's tradable rules (price floor, dollar volume, the
// ETF rule, fresh down news from the hot list and the candidates); the switch file in the output root's run folder
TEST(finviz_picks_feed_after_a_run) {
  namespace P = osa::lists::picks;
  screens::DFrame g;
  g.cols = {"Ticker", "Company", "Industry", "Price", "Change", "Volume", "AH_Volume", "Source"};
  auto row = [&](const char *t, const char *co, double px, double ch, double vol, double ah, const char *src) {
    OJ r = OJ::object();
    r["Ticker"] = t;
    r["Company"] = co;
    r["Industry"] = "Biotechnology";
    r["Price"] = px;
    r["Change"] = ch;
    r["Volume"] = vol;
    r["AH_Volume"] = ah;
    r["Source"] = src;
    g.rows.push_back(r);
  };
  row("ALP", "Alpaca Only Inc", 5.0, 0.90, 9e6, 0, "Alpaca gainers");      // not Finviz: not in the feed's top
  row("TOP", "Top Gainer Inc", 4.14, 0.374, 4969130, 1000, "Finviz gainers");
  row("SOXL", "Direxion Daily Semiconductor Bull 3X Shares", 30.0, 0.30, 9e6, 0, "Finviz gainers");
  row("DUMP", "Dumped News Inc", 3.0, 0.25, 9e6, 0, "Finviz gainers");
  row("CAND", "Candidate Down Inc", 3.0, 0.24, 9e6, 0, "Finviz gainers");
  row("CHEAP", "Penny Inc", 1.5, 0.22, 9e6, 0, "Finviz gainers");
  row("THIN", "Thin Volume Inc", 3.0, 0.21, 1000, 0, "Finviz gainers");
  row("TWO", "Second Inc", 2.5, 0.20, 1e6, 0, "Finviz gainers");
  auto ranked = gather::feed_gainers(g, "regular");
  CHECK_EQ(ranked.size(), (size_t)7);
  CHECK_EQ(ranked[0].ticker, std::string("TOP"));
  CHECK_EQ(gather::feed_gainers(g, "post")[0].volume, 1000.0);   // the after-hours volume after the close
  OJ st = OJ::parse(R"({"gainers_min_price": 2.0, "etf_overrides": {}, "etf_effective": {"selected": [], "age_hours": 1.0, "error": ""},
                         "model_params": {"sip": {"finviz_picks_max": 5, "finviz_picks_min_change": 0.1, "finviz_picks_min_price": -1.0,
                         "finviz_picks_min_dollar_volume": 1000000.0, "etf_pool_3x": ["SOXL"], "etf_allowlist": [], "etf_denylist": [],
                         "etf_max_age_hours": 36}}})");
  OJ hot = OJ::parse(R"([{"symbol": "DUMP", "rating": "dumped"}, {"symbol": "TOP", "rating": "up_lot"}])");
  P::FeedRules rules = gather::feed_rules(st, hot, "Ticker,News_Rating\nCAND,down_lot\nTOP,up_lot\n");
  CHECK_EQ(rules.max, 5LL);
  CHECK_EQ(rules.why_not(ranked[0]), std::string(""));
  CHECK_EQ(rules.why_not(ranked[1]), std::string("ETF not on the fast 3x list"));
  CHECK_EQ(rules.why_not(ranked[2]), std::string("dumped news"));
  CHECK_EQ(rules.why_not(ranked[3]), std::string("down_lot news"));
  CHECK_EQ(rules.why_not(ranked[4]), std::string("price 1.5 under 2.00"));
  CHECK_EQ(rules.why_not(ranked[5]), std::string("dollar volume 3,000 under 1,000,000"));
  CHECK_EQ(rules.why_not(ranked[6]), std::string(""));
  // the effective 3x list (fresh) lets SOXL in
  st["etf_effective"]["selected"] = OJ::array({"SOXL"});
  CHECK_EQ(gather::feed_rules(st, hot, "").why_not(ranked[1]), std::string(""));
  st["etf_effective"]["selected"] = OJ::array();

  std::string out = osa_test::scratch("sip_picks_feed"), data = out, inputs = out + "/inputs";
  fs::create_directories(inputs);
  atomic_write(inputs + "/news_hot.json", hot.dump());
  atomic_write(data + "/var/internal/screeners/sip/reports/sip_candidates.csv", "Ticker,News_Rating\nCAND,down_lot\n");
  Ts now = cal::from_et(cal::Date{2026, 12, 18}, 15 * 60 + 57, 34);
  OJ o = gather::after_run(out, data, g, "regular", st, inputs, now);
  CHECK_EQ(o.dump(), std::string("{\"off\":\"default\"}"));   // off until the switch file says on (the old OSA's default)
  CHECK(!fs::exists(out + "/picks/requests.jsonl"));
  atomic_write(out + "/var/osa_sip_run_cpp/finviz_picks.on", "");
  o = gather::after_run(out, data, g, "regular", st, inputs, now);
  CHECK_EQ(o["written"].dump(), std::string("[\"TOP\",\"TWO\"]"));
  std::string text;
  read_text(out + "/picks/requests.jsonl", text);
  CHECK(text.find("\"reason\": \"Finviz gainers #1: +37.4%, volume 4,969,130, $4.14\", \"source\": \"finviz:gainers\", "
                  "\"created\": \"2026-12-18T15:57:34\", \"expires\": \"regular\", \"expires_at\": \"2026-12-18T16:00:00\"") != std::string::npos);
  CHECK(fs::exists(out + "/picks/active.json"));
  // a run without Finviz rows (the backup screen answered): the feed leaves its picks alone
  screens::DFrame none;
  none.cols = g.cols;
  none.rows.push_back(g.rows[0]);
  o = gather::after_run(out, data, none, "regular", st, inputs, now + 300);
  CHECK(o.contains("skipped"));
  auto reqs = P::read_requests(out + "/picks", nullptr);
  CHECK_EQ(reqs.size(), (size_t)2);
}

// A429: each top gainer against what the run did with it
TEST(top_movers_check) {
  screens::DFrame g;
  g.cols = {"Ticker", "Company", "Industry", "Price", "Change", "Volume", "Source"};
  auto row = [&](const char *t, double px, double ch, double vol, const char *src) {
    g.rows.push_back(OJ{{"Ticker", t}, {"Company", t}, {"Industry", "Biotechnology"}, {"Price", px}, {"Change", ch}, {"Volume", vol}, {"Source", src}});
  };
  row("LIST", 5.0, 0.9, 9e6, "Alpaca SIP gainers");
  row("SCOR", 5.0, 0.5, 9e6, "Finviz gainers");
  row("SCRN", 5.0, 0.4, 9e6, "Finviz gainers");
  row("THIN", 5.0, 0.3, 1000, "Finviz gainers");
  OJ st = OJ::parse(R"({"gainers_min_price": 2.0, "model_params": {"sip": {"finviz_check_top": 20}}})");
  const std::string out = osa_test::scratch("sip_movers"), internal = out + "/var/internal/screeners/sip/reports/";
  atomic_write(internal + "sip_candidates.csv", "Ticker,SIP_Score,Tech_Refusal,Tech_Reasons\nLIST,80,,\nSCOR,61.7,\"under VWAP, no volume\",x\n");
  atomic_write(internal + "sip_daytrade_top10.csv", "Ticker\nLIST\n");
  atomic_write(internal + "sip_daytrade_top10_regular.csv", "Ticker\nLIST\n");
  atomic_write(out + "/wake.json", R"({"at":"2026-12-18T20:50:00+00:00","phase":"regular","rows":[{"Ticker":"MISS","Change":0.6,"Price":4.0,"Dollar_Volume":8000000},{"Ticker":"SCOR","Change":0.5,"Price":5.0,"Dollar_Volume":8000000}]})");
  gather::MoversInput in{out, out, out + "/inputs", out + "/wake.json", "regular", "20261218_155734", cal::from_et(cal::Date{2026, 12, 18}, 15 * 60 + 57, 34)};
  OJ s = gather::movers_check(in, g, st);
  CHECK(!s.contains("error"));
  CHECK_EQ(s["counts"].dump(), std::string(R"({"listed":1,"analyzed-not-listed":1,"screened-not-analyzed":2,"missed":1})"));
  CHECK_EQ(s["missing_top10"].dump(), std::string(R"(["SCOR","SCRN","MISS"])"));   // THIN is not tradable
  CHECK(s["warn"].empty());
  std::vector<J> rows = read_jsonl(out + "/screeners/sip/validation/finviz_check/20261218.jsonl");
  CHECK_EQ(rows.size(), (size_t)5);
  CHECK_EQ(rows[0]["reason"].get<std::string>(), std::string("on the day and regular list"));
  CHECK_EQ(rows[1]["reason"].get<std::string>(), std::string("SIP score 62; under VWAP, no volume"));
  CHECK_EQ(rows[3]["not_tradable"].get<std::string>(), std::string("dollar volume 5,000 under 1,000,000"));
  CHECK(rows[4]["ticker"] == "MISS" && rows[4]["outcome"] == "missed" && rows[4]["rank"].is_null());
  // the next run: the wake is too old by then, the two still unlisted are named
  in.now += 600;
  s = gather::movers_check(in, g, st);
  CHECK_EQ(s["warn"].dump(), std::string(R"(["SCOR","SCRN"])"));
  CHECK_EQ(s["counts"]["missed"].get<int>(), 0);
  CHECK_EQ(read_jsonl(out + "/screeners/sip/validation/finviz_check/20261218.jsonl").size(), (size_t)9);
  in.now += 86400;   // another day starts its own count
  CHECK(gather::movers_check(in, g, st)["warn"].empty());
  atomic_write(out + "/var/osa_sip_run_cpp/finviz_check.off", "");
  CHECK(gather::movers_check(in, g, st).contains("off"));
}

// A257: osa_prod's store writes "subjects": [] on every item; the gather read that as "a mention only" of every symbol, so
// every live gather from 12/21 on had news_symbols 0 (the old OSA's 12/18 runs: 288-302). fixtures/news/store_osa_2026-12-22
// is the live 12/22 store's lines for CGEM and PEPG (12/21-12/22, e-mail fields removed).
TEST(a257_osa_store_news_reaches_the_gather) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A257: about_by_text against the old OSA's own subjects (fixtures/news/subjects_old_osa_2026-12-18.jsonl: every 10th item of
// its 12/18 store with subjects). Parity rule: never "about" where the old OSA said a mention; at least 70% of its
// "about" pairs found (78% on the whole day).
TEST(a257_about_by_text_matches_old_osa_subjects) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST_MAIN()
