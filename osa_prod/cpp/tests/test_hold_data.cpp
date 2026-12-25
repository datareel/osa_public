// SPDX-License-Identifier: GPL-3.0-or-later
// test_hold_data: the TAM / FAM plan run's pieces (cpp/src/data/hold): the Python file forms, the times, the plan
// engine, the params table, the bars file, the watch list reader and the run's refusals.
#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <sstream>

#include "hold_models.h"
#include "hold_plan.h"
#include "hold_py.h"
#include "hold_run.h"
#include "hold_time.h"
#include "hold_tools.h"
#include "calendar.h"
#include "json_io.h"
#include "test_main.h"

using namespace osa::hdata;
namespace fs = std::filesystem;

static const std::string FX = std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/fixtures/hold_2026-12-14";

static void put(const std::string &path, const std::string &text) {
  fs::create_directories(fs::path(path).parent_path());
  std::ofstream(path) << text;
}

TEST(py_repr_matches_python) {
  CHECK_EQ(py_repr(0.1), std::string("0.1"));
  CHECK_EQ(py_repr(1.0), std::string("1.0"));
  CHECK_EQ(py_repr(1e16), std::string("1e+16"));
  CHECK_EQ(py_repr(123456789012345.0), std::string("123456789012345.0"));
  CHECK_EQ(py_repr(1e-05), std::string("1e-05"));
  CHECK_EQ(py_repr(0.0001), std::string("0.0001"));
  CHECK_EQ(py_repr(-2.5), std::string("-2.5"));
  CHECK_EQ(py_repr(0.1 + 0.2), std::string("0.30000000000000004"));
}

TEST(py_dumps_matches_json_dumps) {
  J v = J::object();
  v["b"] = 1;
  v["a"] = J::array({1.5, nullptr, true, "xé"});
  v["e"] = J::object();
  v["f"] = J::array();
  CHECK_EQ(py_dumps(v), std::string("{\"b\": 1, \"a\": [1.5, null, true, \"x\\u00e9\"], \"e\": {}, \"f\": []}"));
  CHECK_EQ(py_dumps(v, 1), std::string("{\n \"b\": 1,\n \"a\": [\n  1.5,\n  null,\n  true,\n  \"x\\u00e9\"\n ],\n \"e\": {},\n \"f\": []\n}"));
  J n = py_loads("{\"x\": NaN, \"y\": -Infinity}");
  CHECK(std::isnan(n["x"].get<double>()));
  CHECK_EQ(py_dumps(clean_for_json(n)), std::string("{\"x\": null, \"y\": null}"));
}

TEST(times_are_pandas_isoformat_in_eastern) {
  auto t = parse("2026-12-14T21:51:45.129095-05:00");
  CHECK(t.has_value());
  CHECK_EQ(iso(*t), std::string("2026-12-14T21:51:45.129095-05:00"));
  auto s = parse("2026-07-01T16:00:00-04:00");
  CHECK_EQ(iso(*s), std::string("2026-07-01T16:00:00-04:00"));
  CHECK_EQ(iso(*parse("2026-07-01T20:00:00Z")), std::string("2026-07-01T16:00:00-04:00"));
  CHECK_EQ(strf(*t, "%Y%m%d_%H%M%S"), std::string("20261214_215145"));
  // Friday 12/11 to Monday 12/14: one trading day after the start's date; Christmas is no trading day
  CHECK_EQ(trading_days_between(*parse("2026-12-11T12:00:00-05:00"), *parse("2026-12-14T12:00:00-05:00")), 1);
  int64_t xmas;
  CHECK(parse_day("2026-12-25", xmas));
  CHECK(!is_trading_day(xmas));
  CHECK_EQ(day_iso(next_trading_day(xmas)), std::string("2026-12-28"));
  CHECK_EQ(iso(close_at(xmas - 1)), std::string("2026-12-24T13:00:00-05:00"));   // A446: an early close
  CHECK_EQ(iso(close_at(xmas - 2)), std::string("2026-12-23T16:00:00-05:00"));
}

TEST(params_file_is_refused_on_unknown_bad_or_out_of_range) {
  std::string d = osa_test::scratch("hold_params");
  HoldParams p;
  std::string why;
  CHECK(HoldParams::load(tam_param_fields(), "", p, why));
  CHECK_EQ(p.geti("top"), 10);
  CHECK(HoldParams::load(tam_param_fields(), d + "/missing.json", p, why));
  put(d + "/ok.json", "{\"params\": {\"top\": 5, \"_note\": \"x\"}}");
  CHECK(HoldParams::load(tam_param_fields(), d + "/ok.json", p, why));
  CHECK_EQ(p.geti("top"), 5);
  put(d + "/unknown.json", "{\"params\": {\"tops\": 5}}");
  CHECK(!HoldParams::load(tam_param_fields(), d + "/unknown.json", p, why));
  CHECK(why.find("unknown parameter tops") != std::string::npos);
  put(d + "/range.json", "{\"min_bars\": 5}");
  CHECK(!HoldParams::load(tam_param_fields(), d + "/range.json", p, why));
  put(d + "/text.json", "{\"top\": \"5\"}");
  CHECK(!HoldParams::load(fam_param_fields(), d + "/text.json", p, why));
  put(d + "/whole.json", "{\"top\": 5.5}");
  CHECK(!HoldParams::load(fam_param_fields(), d + "/whole.json", p, why));
  put(d + "/bad.json", "{\"top\": ");
  CHECK(!HoldParams::load(fam_param_fields(), d + "/bad.json", p, why));
}

TEST(plan_book_round_trips_byte_for_byte) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(plan_fills_and_stops_on_hourly_bars) {
  Us now = *parse("2026-12-14T10:00:00-05:00");
  J row = J::object();
  row["Product"] = "XYZ";
  row["Name"] = "Xyz Inc";
  row["Score"] = 80.0;
  row["Rating"] = "BUY";
  row["Price"] = 105.0;
  Levels lv;
  lv.ok = true;
  lv.entry_low = 98.0;
  lv.entry_high = 101.0;
  lv.stop = 95.0;
  lv.stop_rule = "low";
  lv.entry_by = close_at(next_trading_day(et_day(now), 3));
  lv.time_stop = close_at(next_trading_day(et_day(now), 20));
  lv.max_hold = *lv.time_stop;
  lv.targets = {{"Sell 1", 110.0, 0.5, close_at(next_trading_day(et_day(now), 5))},
                {"Sell 2", 120.0, 0.5, close_at(next_trading_day(et_day(now), 10))}};
  J plan = new_plan("tam", "XYZ", now, 105.0, row, lv);
  CHECK_EQ(sv(plan, "status"), std::string("WAITING"));
  Us t = *parse("2026-12-14T11:30:00-05:00");
  track(plan, {HBar{t, 100.5, 101.0, 99.5, 100.0, 1000}}, *parse("2026-12-14T13:00:00-05:00"));
  CHECK_EQ(sv(plan, "status"), std::string("OPEN"));
  Us t2 = *parse("2026-12-15T11:30:00-05:00");
  track(plan, {HBar{t2, 108.0, 111.0, 107.0, 110.5, 1000}}, *parse("2026-12-15T13:00:00-05:00"));
  CHECK(plan["targets"][0]["hit"].is_string());
  CHECK(active(plan));
}

// A446: 12/24 closes at 13:00: a daily bar is closed then, the hour of 12:30 ends then, a plan's day ends then
TEST(a446_an_early_close_day_ends_at_its_own_close) {
  int64_t half = day_of(2026, 12, 24), whole = day_of(2026, 12, 23);
  CHECK_EQ(iso(close_at(half)).substr(11, 5), std::string("13:00"));
  CHECK_EQ(iso(close_at(whole)).substr(11, 5), std::string("16:00"));
  CHECK_EQ(iso(bar_end(*parse("2026-12-24T12:30:00-05:00"))).substr(11, 5), std::string("13:00"));
  CHECK_EQ(iso(next_close(*parse("2026-12-24T14:00:00-05:00"))).substr(0, 16), std::string("2026-12-28T16:00"));
}

// A444: with no saved table young enough the pool went straight to the seed list (no price, cap or volume); the screener
// chain's file, which a backup provider writes when Finviz is down, comes first
TEST(a444_the_pool_takes_the_screener_chains_file_before_the_seed_list) {
  std::string d = osa_test::scratch("hold_pool"), seed = d + "/seed.txt";
  put(seed, "SEED\n");
  put(d + "/var/osa_screener/universe.csv",
      "Ticker,Company,Price,Change,Volume,Market_Cap,Sector,Industry,Source\n"
      "BIG,Big Inc,50.0,0.01,9000000.0,90000000000.0,Technology,Software,Alpaca SIP\n"
      "THIN,Thin Inc,50.0,0.01,100.0,90000000000.0,Technology,Software,Alpaca SIP\n"
      "NEW,New Inc,20.0,0.01,8000000.0,,,,Alpaca SIP\n");
  std::string said;
  PoolLog log = [&](const std::string &lv, const std::string &t) { said += lv + " " + t + "\n"; };
  auto p = stock_pool(d + "/var/stock_market_data", seed, PoolSettings{}, static_cast<double>(std::time(nullptr)), log);
  CHECK_EQ(p.second, std::string("screener"));
  CHECK_EQ(p.first.size(), size_t(2));   // THIN is under the dollar volume floor; NEW has no cap, and a missing number passes
  CHECK_EQ(p.first[0].ticker, std::string("BIG"));
  CHECK_EQ(p.first[0].market_cap, 9e10);
  CHECK(said.find("tables source unavailable") != std::string::npos);
  // a file older than the limit is not used
  std::filesystem::last_write_time(d + "/var/osa_screener/universe.csv", std::filesystem::file_time_type::clock::now() - std::chrono::hours(97));
  CHECK_EQ(stock_pool(d + "/var/stock_market_data", seed, PoolSettings{}, static_cast<double>(std::time(nullptr)), log).second, std::string("seed"));
}

// A441: the 11:00 run reads bars that end at 10:30 (the feed is behind) and the 12:00 run gets the rest: the stop touched
// in the late bar is seen. "checked" alone had moved past it, so it never was
TEST(a441_an_hour_the_bars_were_behind_is_read_by_the_next_run) {
  Us now = *parse("2026-12-14T09:45:00-05:00");
  J row = J::object();
  row["Product"] = "XYZ";
  row["Name"] = "Xyz Inc";
  row["Score"] = 80.0;
  row["Rating"] = "BUY";
  row["Price"] = 100.0;
  Levels lv;
  lv.ok = true;
  lv.entry_low = 98.0;
  lv.entry_high = 101.0;
  lv.entry_weight = 1.0;
  lv.stop = 95.0;
  lv.stop_rule = "low";
  lv.entry_by = lv.max_hold = close_at(next_trading_day(et_day(now), 20));
  lv.targets = {{"Sell 1", 120.0, 1.0, lv.max_hold}};
  J plan = new_plan("tam", "XYZ", now, 100.0, row, lv);
  CHECK_EQ(sv(plan, "status"), std::string("OPEN"));
  HBar first{*parse("2026-12-14T09:30:00-05:00"), 100, 101, 99, 100, 1000}, late{*parse("2026-12-14T10:30:00-05:00"), 100, 100, 94, 99, 1000},
      last{*parse("2026-12-14T11:30:00-05:00"), 99, 100, 98.5, 99, 1000};
  track(plan, {first}, *parse("2026-12-14T11:35:00-05:00"));
  CHECK_EQ(sv(plan, "checked").substr(0, 16), std::string("2026-12-14T11:35"));
  CHECK_EQ(iso(bars_since(plan)).substr(0, 16), std::string("2026-12-14T10:30"));
  track(plan, {first, late, last}, *parse("2026-12-14T12:35:00-05:00"));
  CHECK_EQ(sv(plan, "status"), std::string("STOPPED"));
  // bars up to date: nothing is kept, and a night or a weekend is not "behind"
  J ok = new_plan("tam", "XYZ", now, 100.0, row, lv);
  track(ok, {first, HBar{*parse("2026-12-14T15:30:00-05:00"), 100, 101, 99, 100, 1000}}, *parse("2026-12-15T08:00:00-05:00"));
  CHECK(!ok["meta"].contains("bars_to"));
}

// A433: every active plan of a recorded FAM plan book through a 4 for 1 split: each price a quarter, the weights, the
// average result and the stop's distance as before; once only; a plan issued on the ex date is left alone
TEST(a433_a_split_puts_a_recorded_plan_at_the_new_scale) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A433: bars the provider has not adjusted yet are put at the new scale; adjusted ones, and those of a stock with no
// bar since the ex date, are left as they are
TEST(a433_bars_of_before_a_split_take_the_new_scale) {
  std::string d = osa_test::scratch("hold_split_bars"), why;
  put(d + "/b.json", "{\"1d\": {\"RAW\": [[\"2026-12-15\", 100, 106, 99, 104, 1000], [\"2026-12-16\", 26, 27, 25, 26.5, 5000]],"
                     " \"ADJ\": [[\"2026-12-15\", 25, 26.5, 24.75, 26, 4000], [\"2026-12-16\", 26, 27, 25, 26.5, 5000]],"
                     " \"NEW\": [[\"2026-12-15\", 100, 106, 99, 104, 1000]]}, \"60m\": {}}");
  BarsFile b;
  CHECK(b.load(d + "/b.json", why));
  std::vector<osa::Split> s;
  for(const char *t : {"RAW", "ADJ", "NEW"}) s.push_back(osa::Split{t, "2026-12-16", 4, 1});
  CHECK(b.adjust(s) == std::vector<std::string>{"RAW"});
  CHECK_EQ(b.daily["RAW"][0][4], 26.0);
  CHECK_EQ(b.daily["RAW"][0][5], 4000.0);
  CHECK_EQ(b.daily["RAW"][1][4], 26.5);
  CHECK_EQ(b.daily["ADJ"][0][4], 26.0);
  CHECK_EQ(b.daily["NEW"][0][4], 104.0);
  CHECK(b.adjust(s).empty());
  CHECK(b.trades_since("RAW", "2026-12-16") && !b.trades_since("NEW", "2026-12-16"));
}

TEST(bars_file_reads_old_osa_form) {
  std::string d = osa_test::scratch("hold_bars");
  put(d + "/b.json", "{\"1d\": {\"AAA\": [[\"2026-12-11\", 1, 2, 0.5, 1.5, 100], [\"bad\", 1, 1, 1, 1, 1]]},"
                     " \"60m\": {\"AAA\": [[1797287400, 1, 2, 0.5, NaN, 10]]}}");
  BarsFile b;
  std::string why;
  CHECK(b.load(d + "/b.json", why));
  CHECK_EQ(b.daily["AAA"].size(), static_cast<size_t>(1));
  CHECK_EQ(b.daily["AAA"][0][4], 1.5);
  CHECK(std::isnan(b.hourly["AAA"][0][4]));
  CHECK(!b.load(d + "/missing.json", why));
}

TEST(run_refuses_bad_params_and_unknown_model) {
  std::string d = osa_test::scratch("hold_refuse");
  RunConfig cfg;
  cfg.model = "xam";
  CHECK_EQ(run_hold(cfg).rc, 64);
  cfg.model = "tam";
  cfg.out_root = d + "/out";
  cfg.core_in = d + "/in";
  put(d + "/p.json", "{\"nope\": 1}");
  cfg.params_file = d + "/p.json";
  RunResult r = run_hold(cfg);
  CHECK_EQ(r.rc, 1);
  CHECK(r.error.find("params refused") != std::string::npos);
  CHECK(!fs::exists(d + "/out"));
}

// A436: a damaged plan book is an error, also when it is JSON without its plans (a cut file, a wrong file): the run
// stops and writes nothing over it. An absent book starts empty, as before
TEST(a436_a_damaged_plan_book_is_never_read_as_empty) {
  std::string d = osa_test::scratch("hold_damaged"), why;
  put(d + "/cut.json", "{\"active\": {\"AAA\": {\"stat");
  put(d + "/other.json", "{\"rows\": []}");
  for(const char *f : {"/cut.json", "/other.json"}) {
    why.clear();
    load_book(d + f, &why);
    CHECK(!why.empty());
  }
  why.clear();
  load_book(d + "/none.json", &why);
  CHECK(why.empty());
}

TEST(watch_list_headers_and_bad_names) {
  std::string d = osa_test::scratch("hold_wl");
  put(d + "/in/etc/profiles.dat", "# users\nuser1\n");
  put(d + "/in/profiles/user1/watchlists/my_list.txt", "# NAME: My List\naapl, msft  bad$name\n# comment\nAAPL nvda\n");
  put(d + "/in/profiles/user1/watchlists/off.txt", "# PROC: no\nTSLA\n");
  put(d + "/b.json", "{\"1d\": {}, \"60m\": {}}");
  RunConfig cfg;
  cfg.model = "tam";
  cfg.mode = RunConfig::WatchlistsOnly;
  cfg.core_in = d + "/in";
  cfg.osa_root = d + "/in";
  cfg.out_root = d + "/out";
  cfg.bars_file = d + "/b.json";
  cfg.seed_file = d + "/none.txt";
  cfg.now = *parse("2026-12-14T21:00:00-05:00");
  RunResult r = run_hold(cfg);
  CHECK_EQ(r.rc, 1);   // no stock has bars: nothing analyzed
  std::string text;
  CHECK(read_file(d + "/out/profiles/user1/reports/tam/watchlists.json", text));
  J w = py_loads(text);
  CHECK_EQ(w["lists"].size(), static_cast<size_t>(1));
  CHECK_EQ(sv(w["lists"][0], "name"), std::string("My List"));
  CHECK_EQ(py_dumps(w["lists"][0]["tickers"]), std::string("[\"AAPL\", \"MSFT\", \"NVDA\"]"));
}

// A101: the symbols the bars file must cover: SPY, every core's pool (that core's params), the plan books (the output
// root's when it has one, else the old OSA's), every watch list ticker and watch list book, the fresh news hot up names
TEST(model_symbols_cover_every_core_pool_plans_watch_lists_and_hot) {
  std::string d = osa_test::scratch("hold_symbols");
  std::string osa = d + "/osa", outr = d + "/out", prod_root = d + "/prod_root";
  put(d + "/seed.txt", "# seed\nAAA BBB\nCCC\n");
  put(prod_root + "/etc/hold/tam/main/params.json", "{\"params\": {\"pool\": 2}}");           // osa_prod's params win for main
  put(osa + "/var/osa_hold/tam/main/params.json", "{\"params\": {\"pool\": 1}}");
  put(osa + "/var/osa_hold/tam/private_rules/params.json", "{\"params\": {\"pool\": 3}}");     // private_rules: its own pool
  // main: the old OSA's book is replaced by the output root's
  put(osa + "/screeners/tam/reports/tam_plans.json", "{\"active\": {\"OLDP\": {}}, \"closed\": [], \"cooldown\": {}}");
  put(outr + "/screeners/tam/reports/tam_plans.json", "{\"active\": {\"PLN\": {}}, \"closed\": [{\"product\": \"GONE\"}], \"cooldown\": {\"COOL\": \"x\"}}");
  put(osa + "/etc/profiles.dat", "user1\n");
  put(osa + "/profiles/user1/watchlists/w.txt", "# NAME: W\nwl1, WL2 bad$\n");
  put(osa + "/profiles/user1/watchlists/off.txt", "# PROC: no\nOFF\n");
  put(outr + "/profiles/user1/reports/tam/w_plans.json", "{\"active\": {\"WLP\": {}}}");
  // private_rules: nothing in the output root yet: the old OSA's books
  std::string dg = osa + "/cores/hold/tam/private_rules";
  put(dg + "/screeners/tam/reports/tam_plans.json", "{\"active\": {\"DGP\": {}}}");
  put(dg + "/profiles/private_rules/watchlists/d.txt", "DGW\n");
  put(dg + "/profiles/private_rules/reports/tam/d_plans.json", "{\"active\": {\"DGWP\": {}}}");
  put(osa + "/news/hot/hot_list.json",
      "{\"items\": [{\"id\": \"a1\", \"symbol\": \"HOTU\", \"rating\": \"up_lot\", \"published\": \"2026-12-14T19:00:00-05:00\"},"
      "{\"id\": \"a2\", \"symbol\": \"HOTD\", \"rating\": \"dumped\", \"published\": \"2026-12-14T19:00:00-05:00\"},"
      "{\"id\": \"a3\", \"symbol\": \"HOTX\", \"rating\": \"explode\", \"published\": \"2026-12-12T19:00:00-05:00\"}]}");
  SymbolsConfig c;
  c.model = "tam";
  c.prod_root = prod_root;
  c.osa_root = osa;
  c.output_root = outr;
  c.seed_file = d + "/seed.txt";
  c.hot_file = osa + "/news/hot/hot_list.json";
  c.now = *parse("2026-12-14T20:30:00-05:00");
  c.cores = {"main", "private_rules", "ghost"};
  SymbolsResult r = hold_model_symbols(c);
  std::string all;
  for(const auto &x : r.symbols) all += (all.empty() ? "" : " ") + x;
  CHECK_EQ(all, std::string("AAA BBB CCC DGP DGW DGWP HOTU PLN SPY WL1 WL2 WLP"));
  CHECK_EQ(r.pool, static_cast<size_t>(3));
  CHECK_EQ(r.plans, static_cast<size_t>(4));
  CHECK_EQ(r.watch, static_cast<size_t>(3));
  CHECK_EQ(r.hot, static_cast<size_t>(1));
  CHECK_EQ(r.pool_source, std::string("seed"));
  CHECK_EQ(r.cores.size(), static_cast<size_t>(2));
  CHECK_EQ(r.notes.size(), static_cast<size_t>(1));
  CHECK(r.notes[0].find("ghost") != std::string::npos);
  // the main core alone: its own pool of 2
  c.cores = {"main"};
  SymbolsResult m = hold_model_symbols(c);
  CHECK_EQ(m.pool, static_cast<size_t>(2));
  CHECK(std::find(m.symbols.begin(), m.symbols.end(), "DGP") == m.symbols.end());
  // the file text: a # header, then one symbol a line
  std::string text = hold_symbols_text(r, "tam", c.now);
  CHECK_EQ(text.rfind("# the tam bars file's symbols", 0), static_cast<size_t>(0));
  CHECK(text.find("\nAAA\n") != std::string::npos);
  CHECK(text.find("\nWLP\n") != std::string::npos);
  CHECK(text.find("# core ghost") != std::string::npos);
  CHECK_EQ(hold_symbols_file("/prod_root", "fam"), std::string("/prod_root/market/hold_symbols_fam.txt"));
  // the default core paths (as `osa_services hold` takes them)
  CorePaths p = core_paths(prod_root, osa, outr, "tam", "private_rules");
  CHECK_EQ(p.core_in, dg);
  CHECK_EQ(p.out_root, outr + "/cores/hold/tam/private_rules");
  CHECK_EQ(p.params_file, osa + "/var/osa_hold/tam/private_rules/params.json");
  CHECK_EQ(core_paths(prod_root, osa, outr, "tam", "main").params_file, prod_root + "/etc/hold/tam/main/params.json");
}

// A158: a symbol a osa_prod hold core of the model still holds (var/hold/hold_symbols.json) is covered even after its
// model plan ended (no "active" entry anywhere): its exit and stop need its daily bar. Other models' cores are not read.
TEST(model_symbols_cover_the_osa_hold_cores_held_symbols) {
  std::string d = osa_test::scratch("hold_symbols_held");
  std::string osa = d + "/osa", outr = d + "/out", prod_root = d + "/prod_root";
  put(d + "/seed.txt", "AAA\n");
  put(prod_root + "/var/hold/hold_symbols.json",
      "{\"schema\": \"hold_symbols/1\", \"symbols\": [\"FBIN\", \"HCM\", \"FAMX\"], \"cores\": {"
      "\"tam_public\": [\"FBIN\", \"HCM\"], \"tam_private\": [\"FBIN\", 7], \"fam_public\": [\"FAMX\"]}}");
  SymbolsConfig c;
  c.model = "tam";
  c.prod_root = prod_root;
  c.osa_root = osa;
  c.output_root = outr;
  c.seed_file = d + "/seed.txt";
  c.now = *parse("2026-12-21T03:00:00-05:00");
  c.cores = {"main"};
  SymbolsResult r = hold_model_symbols(c);
  CHECK(std::find(r.symbols.begin(), r.symbols.end(), "FBIN") != r.symbols.end());
  CHECK(std::find(r.symbols.begin(), r.symbols.end(), "HCM") != r.symbols.end());
  CHECK(std::find(r.symbols.begin(), r.symbols.end(), "FAMX") == r.symbols.end());
  CHECK_EQ(r.held, static_cast<size_t>(2));
  CHECK(hold_symbols_text(r, "tam", c.now).find(", held 2\n") != std::string::npos);
  // no file (or a bad one): nothing held, no failure
  put(prod_root + "/var/hold/hold_symbols.json", "{not json");
  SymbolsResult b = hold_model_symbols(c);
  CHECK_EQ(b.held, static_cast<size_t>(0));
  CHECK(std::find(b.symbols.begin(), b.symbols.end(), "AAA") != b.symbols.end());
}

// A240: the FAM hot list freeze. The first nightly data job freezes the day's hot up names; later the same US Eastern
// day the freeze holds (a name that turns hot after it is not in the data jobs' or the plan run's set); the plan run's
// late names are carried into the next night's freeze, once; a freeze of another day is not used.
TEST(hot_freeze_holds_for_its_day_and_carries_the_late_names) {
  std::string d = osa_test::scratch("hold_hot_freeze");
  std::string osa = d + "/osa", outr = d + "/out", prod_root = d + "/prod_root";
  put(d + "/seed.txt", "AAA\n");
  auto hot = [&](const std::string &items) { put(osa + "/news/hot/hot_list.json", "{\"items\": [" + items + "]}"); };
  hot("{\"id\": \"a1\", \"symbol\": \"HOTU\", \"rating\": \"up_lot\", \"published\": \"2026-12-22T19:00:00-05:00\"}");
  SymbolsConfig c;
  c.model = "fam";
  c.prod_root = prod_root;
  c.osa_root = osa;
  c.output_root = outr;
  c.seed_file = d + "/seed.txt";
  c.hot_file = osa + "/news/hot/hot_list.json";
  c.cores = {"main"};
  c.now = *parse("2026-12-22T20:45:00-05:00");
  std::string f = hot_freeze_file(prod_root, "fam");
  CHECK_EQ(f, prod_root + "/market/hold_hot_fam.json");
  bool wrote = false;
  std::string why;
  HotFreeze z = freeze_hot(c, f, wrote, why);
  CHECK(wrote);
  CHECK_EQ(z.day, std::string("2026-12-22"));
  CHECK_EQ(z.names().size(), static_cast<size_t>(1));
  CHECK_EQ(z.names()[0], std::string("HOTU"));
  // USAR turns hot at 21:00: the history job at 20:55 and anything later that day keep the frozen names
  hot("{\"id\": \"a1\", \"symbol\": \"HOTU\", \"rating\": \"up_lot\", \"published\": \"2026-12-22T19:00:00-05:00\"},"
      "{\"id\": \"a2\", \"symbol\": \"USAR\", \"rating\": \"explode\", \"published\": \"2026-12-22T21:00:00-05:00\"}");
  c.now = *parse("2026-12-22T21:10:00-05:00");
  z = freeze_hot(c, f, wrote, why);
  CHECK(!wrote);
  CHECK_EQ(z.names().size(), static_cast<size_t>(1));
  c.hot_freeze_file = f;
  SymbolsResult r = hold_model_symbols(c);
  CHECK(r.hot_frozen);
  CHECK(std::find(r.symbols.begin(), r.symbols.end(), "USAR") == r.symbols.end());
  CHECK(std::find(r.symbols.begin(), r.symbols.end(), "HOTU") != r.symbols.end());
  // without the freeze (the plan run's hold_symbols file, a replay): the live list
  c.hot_freeze_file.clear();
  r = hold_model_symbols(c);
  CHECK(!r.hot_frozen);
  CHECK(std::find(r.symbols.begin(), r.symbols.end(), "USAR") != r.symbols.end());
  // the plan run's late name; another day's late names are not added
  CHECK(add_late_hot(f, "2026-12-22", {"USAR"}, why));
  CHECK(!add_late_hot(f, "2026-12-21", {"XXX"}, why));
  HotFreeze back;
  CHECK(read_hot_freeze(f, back));
  CHECK_EQ(back.late.size(), static_cast<size_t>(1));
  // the next night: a new freeze; USAR (no longer hot) is carried, once
  hot("");
  c.now = *parse("2026-12-23T20:45:00-05:00");
  c.hot_freeze_file = f;
  r = hold_model_symbols(c);
  CHECK(!r.hot_frozen);   // the file is yesterday's: not used
  z = freeze_hot(c, f, wrote, why);
  CHECK(wrote);
  CHECK_EQ(z.day, std::string("2026-12-23"));
  CHECK(z.symbols.empty());
  CHECK_EQ(z.carried.size(), static_cast<size_t>(1));
  CHECK_EQ(z.carried[0], std::string("USAR"));
  r = hold_model_symbols(c);
  CHECK(r.hot_frozen);
  CHECK(std::find(r.symbols.begin(), r.symbols.end(), "USAR") != r.symbols.end());
  c.now = *parse("2026-12-24T20:45:00-05:00");
  z = freeze_hot(c, f, wrote, why);
  CHECK(z.carried.empty());   // carried one night only (no late names on 12/23)
  // a bad file is no freeze
  put(f, "{not json");
  CHECK(!read_hot_freeze(f, back));
}

// A243: the public word filter matches whole words: "Surgery Partners" is not "surge" (the 12/22 warnings on the
// SGRY pages); the rule's own inflections still match, any case; underscores break words (the news columns)
TEST(public_word_filter_matches_whole_words) {
  for(const char *ok : {"Surgery Partners (SGRY) beats", "surgical robots", "Resurgence of demand", "Insurgent", "Newsom signs",
                        "newsletter", "particles", "upload", "explosive", "explodent", "Source code", "resources: none", "Headlinerx"})
    if(public_banned(ok)) {
      std::cout << "banned: " << ok << "\n";
      CHECK(false);
    }
  for(const char *bad : {"Sales Surged 40%", "shares surge", "SURGES", "Surge", "Latest_News", "News_Title", "Headline", "headlines",
                         "an article", "rating up_lot", "explodes higher", "Exploded", "dumped", "source: wire", "Sources: x", "(news)"})
    if(!public_banned(bad)) {
      std::cout << "not banned: " << bad << "\n";
      CHECK(false);
    }
  std::string w;
  std::string text = public_text("<article>Surgery Partners</article>", "fam/SGRY/SGRY.inc.html", w);
  CHECK(w.empty());
  CHECK_EQ(text, std::string("<div>Surgery Partners</div>"));
  public_text("<p>Surgery Partners: Sales Surged</p>", "fam/SGRY/SGRY.inc.html", w);
  CHECK_EQ(w, std::string("public file fam/SGRY/SGRY.inc.html: 'Surged' in a public page"));
  w.clear();
  public_text("x Source: y", "p", w);
  CHECK_EQ(w, std::string("public file p: 'Source:' in a public page"));
}

// A245: the TAM freeze. Two sets a day: the 02:25 history job freezes the morning set (03:00 / 03:15 runs), the 19:55
// one the evening set (20:30 / 20:45 runs); each holds for its slot; the hourly history runs of the trading day
// (before the follow runs) neither write nor use a freeze; the evening run's late names are carried into the next
// morning's freeze. A FAM file has no "slot" (as A240 wrote it).
TEST(tam_hot_freeze_has_a_morning_and_an_evening_set) {
  std::string d = osa_test::scratch("hold_hot_freeze_tam");
  std::string osa = d + "/osa", outr = d + "/out", prod_root = d + "/prod_root";
  put(d + "/seed.txt", "AAA\n");
  auto hot = [&](const std::string &items) { put(osa + "/news/hot/hot_list.json", "{\"items\": [" + items + "]}"); };
  auto item = [](const char *id, const char *sym, const char *at) {
    return std::string("{\"id\": \"") + id + "\", \"symbol\": \"" + sym + "\", \"rating\": \"up_lot\", \"published\": \"" + at + "\"}";
  };
  auto has = [](const SymbolsResult &r, const char *t) { return std::find(r.symbols.begin(), r.symbols.end(), t) != r.symbols.end(); };
  SymbolsConfig c;
  c.model = "tam";
  c.prod_root = prod_root;
  c.osa_root = osa;
  c.output_root = outr;
  c.seed_file = d + "/seed.txt";
  c.hot_file = osa + "/news/hot/hot_list.json";
  c.cores = {"main"};
  std::string f = hot_freeze_file(prod_root, "tam");
  CHECK_EQ(f, prod_root + "/market/hold_hot_tam.json");
  CHECK_EQ(freeze_period("tam", *parse("2026-12-22T02:25:00-05:00")), std::string("2026-12-22 am"));
  CHECK_EQ(freeze_period("tam", *parse("2026-12-22T13:30:00-05:00")), std::string(""));
  CHECK_EQ(freeze_period("tam", *parse("2026-12-22T19:55:00-05:00")), std::string("2026-12-22 pm"));
  CHECK_EQ(freeze_period("fam", *parse("2026-12-22T13:30:00-05:00")), std::string("2026-12-22"));
  bool wrote = false;
  std::string why;
  // the morning set
  hot(item("a1", "MORN", "2026-12-22T01:00:00-05:00"));
  c.now = *parse("2026-12-22T02:25:00-05:00");
  HotFreeze z = freeze_hot(c, f, wrote, why);
  CHECK(wrote);
  CHECK_EQ(z.period(), std::string("2026-12-22 am"));
  // the trading day's hourly history (follow): no freeze written, the live list (MID is in)
  hot(item("a1", "MORN", "2026-12-22T01:00:00-05:00") + "," + item("a2", "MID", "2026-12-22T11:00:00-05:00"));
  c.now = *parse("2026-12-22T13:30:00-05:00");
  z = freeze_hot(c, f, wrote, why);
  CHECK(!wrote);
  CHECK(z.day.empty());
  c.hot_freeze_file = f;
  SymbolsResult r = hold_model_symbols(c);
  CHECK(!r.hot_frozen);
  CHECK(has(r, "MID"));
  HotFreeze back;
  CHECK(read_hot_freeze(f, back));
  CHECK_EQ(back.period(), std::string("2026-12-22 am"));   // the morning file untouched
  // the evening set: a new freeze (the morning one is another period), MID in it; it holds at the 20:30 run
  c.now = *parse("2026-12-22T19:55:00-05:00");
  c.hot_freeze_file.clear();
  z = freeze_hot(c, f, wrote, why);
  CHECK(wrote);
  CHECK_EQ(z.period(), std::string("2026-12-22 pm"));
  CHECK_EQ(z.slot, std::string("pm"));
  CHECK(std::find(z.symbols.begin(), z.symbols.end(), "MID") != z.symbols.end());
  CHECK(z.carried.empty());   // the morning set had no late names
  hot(item("a1", "MORN", "2026-12-22T01:00:00-05:00") + "," + item("a2", "MID", "2026-12-22T11:00:00-05:00") + "," +
      item("a3", "LATE", "2026-12-22T20:10:00-05:00"));
  c.now = *parse("2026-12-22T20:30:00-05:00");
  z = freeze_hot(c, f, wrote, why);
  CHECK(!wrote);
  c.hot_freeze_file = f;
  r = hold_model_symbols(c);
  CHECK(r.hot_frozen);
  CHECK(!has(r, "LATE"));
  CHECK(has(r, "MID"));
  // the 20:30 run's late name; only for its own period
  CHECK(!add_late_hot(f, "2026-12-22 am", {"XXX"}, why));
  CHECK(!add_late_hot(f, "", {"XXX"}, why));
  CHECK(add_late_hot(f, freeze_period("tam", c.now), {"LATE"}, why));
  // the next morning: a new freeze carrying LATE (no longer hot), once
  hot("");
  c.now = *parse("2026-12-23T02:25:00-05:00");
  z = freeze_hot(c, f, wrote, why);
  CHECK(wrote);
  CHECK_EQ(z.period(), std::string("2026-12-23 am"));
  CHECK_EQ(z.carried.size(), static_cast<size_t>(1));
  CHECK_EQ(z.carried[0], std::string("LATE"));
  r = hold_model_symbols(c);
  CHECK(r.hot_frozen);
  CHECK(has(r, "LATE"));
  c.now = *parse("2026-12-23T19:55:00-05:00");
  z = freeze_hot(c, f, wrote, why);
  CHECK(wrote);
  CHECK(z.carried.empty());
  // a FAM freeze has no slot (its file as A240 wrote it)
  c.model = "fam";
  std::string ff = hot_freeze_file(prod_root, "fam");
  z = freeze_hot(c, ff, wrote, why);
  CHECK(wrote);
  CHECK(z.slot.empty());
  std::string text;
  CHECK(read_file(ff, text));
  CHECK(text.find("\"slot\"") == std::string::npos);
}

// A428: a test core beside the main one, and its parameters made main's
TEST(compare_and_promote_a_test_core) {
  const std::string d = osa_test::scratch("hold_tools"), osa = d + "/osa", prod_root = d + "/prod_root";
  const std::string rel = "/screeners/tam/reports/tam_", dev = osa + "/cores/hold/tam/dev1", test_params = osa + "/var/osa_hold/tam/dev1/params.json";
  put(osa + rel + "plans.json", R"({"active":[{"status":"OPEN"},{"status":"WAIT"}],"closed":[{"result_pct":0.1},{"result_pct":-0.05},{"result_pct":null}]})");
  put(osa + rel + "summary.json", R"({"generated":"2026-12-22 20:45:03","top10":["AAA","BBB"]})");
  put(dev + rel + "plans.json", R"({"active":[],"closed":[]})");
  put(prod_root + "/cores/tam_dev/core.json", R"({"model":"tam_rules","osa_core":"dev1"})");
  put(prod_root + "/cores/tam_dev/hold/book.json", R"({"closed":[{"invested":100000,"realized":-25000},{"invested":0,"realized":0}]})");
  ToolConfig c;
  c.prod_root = prod_root;
  c.osa_root = c.output_root = osa;
  c.model = "tam";
  c.core = "dev1";
  c.now = osa::cal::from_et(osa::cal::Date{2026, 12, 22}, 12 * 60);
  std::ostringstream out;
  CHECK_EQ(promote(c, out), 1);            // no parameter file to promote
  put(test_params, R"({"params":{"top":7,"min_score":60.5}})");
  out.str("");
  CHECK_EQ(compare(c, out), 0);
  std::string t = out.str();
  for(const char *want : {"top: AAA BBB", "2 active (1 open), 3 closed; results of the closed: 2 trades, 1 wins (50%), average 2.5%",
                          "traded by tam_dev: 1 closed, 0 wins, -$2.50", "  top: 10 -> 7\n", "  min_score: 55.0 -> 60.5\n"})
    CHECK(t.find(want) != std::string::npos);
  const std::string mine = prod_root + "/etc/hold/tam/main/params.json";
  CHECK_EQ(promote(c, out), 0);            // shown only
  CHECK(!fs::exists(mine));
  c.apply = true;
  CHECK_EQ(promote(c, out), 1);            // Tuesday noon
  CHECK(!fs::exists(mine));
  c.now = osa::cal::from_et(osa::cal::Date{2026, 12, 22}, 21 * 60);
  CHECK_EQ(promote(c, out), 0);
  HoldParams prm;
  std::string why;
  CHECK(HoldParams::load(tam_param_fields(), core_paths(prod_root, osa, osa, "tam", "main").params_file, prm, why));
  CHECK_EQ(prm.geti("top"), 7);
  CHECK(!fs::exists(mine + ".prev_20261222210000"));   // main had no file: nothing to keep
  put(test_params, R"({"top":8})");
  CHECK_EQ(promote(c, out), 0);
  CHECK(fs::exists(mine + ".prev_20261222210000"));
  put(test_params, R"({"nope":8})");
  CHECK_EQ(promote(c, out), 1);            // the run would refuse it: so does this
  c.core = "main";
  CHECK_EQ(compare(c, out), 1);
  c.core = "none";
  CHECK_EQ(compare(c, out), 1);
}

TEST_MAIN()
