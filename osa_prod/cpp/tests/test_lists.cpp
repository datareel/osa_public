// SPDX-License-Identifier: GPL-3.0-or-later
// test_lists: the list builders (docs/lists.md). The parity gate is a recorded day, 2026-12-14: the old OSA's own
// etf_effective.json (20:30), premium_effective.json (20:35) and asset_names.json (20:40) against osa_prod's build from that
// day's recorded inputs (fixtures/lists_2026-12-14, cut by the internal tool extract_lists_fixture.py).
//
// the old OSA keeps no copy of the daily bars its two lists fetch. The same Alpaca daily bars were kept that day by the
// SIP driver run (20:00) and the TAM run: they give the old OSA's numbers exactly for 36 of the 39 premium stocks and 2 of
// the 50 pool ETFs (SOXL, SOXS), and those are computed from the bars here. The other symbols' numbers are taken
// from the old OSA's file, so the test still checks every ranking, reason text and the whole file byte for byte.
#include <filesystem>
#include <fstream>

#include "asset_names.h"
#include "etf_list.h"
#include "lists_common.h"
#include "lists_config.h"
#include "lists_service.h"
#include "premium_list.h"
#include "sources/list_sources.h"
#include "test_main.h"

using namespace osa;
using namespace osa::lists;
namespace fs = std::filesystem;

namespace {

const std::string FIX = std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/fixtures/lists_2026-12-14";
const std::string OSA = FIX + "/osa_data";

std::string slurp(const std::string &p) {
  std::string t;
  read_text(p, t);
  return t;
}

J load(const std::string &p) {
  J j;
  read_json(p, j);
  return j;
}

// equal text, or the first line that differs (both sides) on stdout
bool same_text(const std::string &a, const std::string &b) {
  if(a == b) return true;
  size_t line = 1, i = 0;
  while(i < a.size() && i < b.size() && a[i] == b[i]) {
    if(a[i] == '\n') line++;
    i++;
  }
  auto cut = [&](const std::string &s) {
    size_t from = s.rfind('\n', i ? i - 1 : 0);
    from = from == std::string::npos ? 0 : from + 1;
    return s.substr(from, s.find('\n', i) - from);
  };
  std::cout << "  first difference on line " << line << ":\n    osa_prod:       " << cut(a) << "\n    the old OSA: " << cut(b) << "\n";
  return false;
}

std::map<std::string, std::string> profile_names() {
  std::map<std::string, std::string> names;
  for(auto &kv : read_profile_table(newest_profile_table(OSA))) names[kv.first] = kv.second.company;
  return names;
}

}  // namespace

// ---------------------------------------------------------------- the recorded day (parity)

TEST(etf_list_parity_2026_12_14) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A438 (H12): osa_prod's own SIP run folder (recorded 12/23 09:00, 12 of its rows) has gather.json, not the old OSA's
// out/lists.json: it is the newest universe, newer than the old OSA's; a run still being gathered or one that failed is not
TEST(a438_the_premium_universe_is_osas_newest_finished_run) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(premium_list_parity_2026_12_14) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(asset_names_parity_2026_12_14) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---------------------------------------------------------------- the service end to end (scratch data root)

TEST(build_premium_and_etf_from_recorded_bars) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(no_inputs_no_fetch_is_a_refusal_not_a_file) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(asset_names_fallback_merges_the_day_cache_over_the_last_file) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---------------------------------------------------------------- the sources on recorded answers

TEST(daily_bars_fetch_pages_retries_and_failures) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(asset_names_fetch_counts_only_a_full_answer) {
  std::string dir = osa_test::scratch("lists_assets");
  J ans = J::array();
  ans.push_back({{"symbol", " brk.b "}, {"name", "  Berkshire Hathaway  "}, {"status", "active"}});
  ans.push_back({{"symbol", "OLD"}, {"name", "Gone Inc"}, {"status", "inactive"}});
  ans.push_back({{"symbol", "1BAD"}, {"name", "Not a symbol"}, {"status", "active"}});
  ans.push_back({{"symbol", "NONAME"}, {"name", ""}, {"status", "active"}});
  atomic_write(dir + "/alpaca_assets.1.json", ans.dump());
  atomic_write(dir + "/alpaca_assets.2.json", ans.dump());
  DirFetcher f(dir);
  AssetsFetch a = fetch_asset_names(f, "lists/alpaca", 1);
  CHECK(a.ok);
  CHECK_EQ(a.names.size(), 1u);
  CHECK_EQ(a.names["BRK.B"], std::string("Berkshire Hathaway"));
  CHECK_EQ(f.asked[0].url, std::string("https://api.alpaca.markets/v2/assets"));   // public-endpoint: Alpaca (test)
  {   // A237: the placeholders name fields of the lists/alpaca record in the repo's key map
    J km = load(std::string(OSA_BUILD_REPO) + "/etc/key_map.json");
    const J &fields = km["records"]["lists/alpaca"]["fields"];
    for(const auto &h : f.asked[0].headers)
      if(h.second.rfind("{key:", 0) == 0) CHECK(fields.contains(h.second.substr(5, h.second.size() - 6)));
  }
  a = fetch_asset_names(f, "lists/alpaca", 5000);   // under the floor: never counts
  CHECK(!a.ok);
  CHECK_EQ(a.source, std::string("Alpaca trading API: only 1 names"));
  fs::remove_all(dir);
}

// ---------------------------------------------------------------- the pieces

TEST(python_formatting) {
  CHECK_EQ(py_dumps(J{{"b", 1.0}, {"a", J::array()}, {"c", J::object()}, {"d", "é"}}, 1),
           std::string("{\n \"a\": [],\n \"b\": 1.0,\n \"c\": {},\n \"d\": \"\\u00e9\"\n}"));
  CHECK_EQ(py_dumps(J{{"x", J{1, 2.5}}}, -1), std::string("{\"x\": [1, 2.5]}"));
  CHECK_EQ(py_dumps(J{{"A", "a"}, {"B", "b"}}, 0), std::string("{\n\"A\": \"a\",\n\"B\": \"b\"\n}"));
  CHECK_EQ(py_float(1e6), std::string("1000000.0"));
  CHECK_EQ(py_float(1e16), std::string("1e+16"));
  CHECK_EQ(commas0(48522.9), std::string("48,523"));
  CHECK_EQ(commas0(1.4), std::string("1"));
  CHECK_EQ(py_float(py_round2(1127413.768)), std::string("1127413.77"));
  CHECK_EQ(fmt("%g", 1e8), std::string("1e+08"));
  // CPython 3.12's sum(): compensated
  CHECK_EQ(py_fsum({0.1, 0.2, 0.3}), 0.6);
  CHECK(py_fsum({1e100, 1.0, -1e100}) == 1.0);
  CHECK_EQ(py_strip("\u00a0 x \t"), std::string("x"));
}

TEST(fetch_window_is_n_months_back_less_a_day) {
  CHECK_EQ(period_first_day("2026-12-14", 30), std::string("2026-10-13"));   // both lists: "2mo"
  CHECK_EQ(period_first_day("2026-03-31", 30), std::string("2026-01-30"));
  CHECK_EQ(period_first_day("2026-04-30", 30), std::string("2026-02-27"));   // Feb 28, less a day
  CHECK_EQ(period_first_day("2026-12-14", 60), std::string("2026-09-13"));   // 60 sessions: "3mo"
}

TEST(fund_class_by_name) {
  Overrides none;
  EtfClass c = classify_fund("SOXS", "Direxion Daily Semiconductor Bear 3X Shares", none);
  CHECK(c.leverage == 3.0 && c.inverse);
  c = classify_fund("TQQQ", "ProShares UltraPro QQQ", none);
  CHECK(c.leverage == 3.0 && !c.inverse);
  c = classify_fund("SQQQ", "ProShares UltraPro Short QQQ", none);
  CHECK(c.leverage == 3.0 && c.inverse);
  c = classify_fund("QLD", "ProShares Ultra QQQ", none);
  CHECK(c.leverage == 2.0);
  c = classify_fund("SPY", "SPDR S&P 500 ETF Trust", none);
  CHECK(c.leverage == 1.0 && c.note == "no leverage words");
  c = classify_fund("SHY", "iShares 1-3 Year Treasury Bond ETF", none);
  CHECK(!c.inverse);
  Overrides ov = load_overrides(std::string(OSA_BUILD_REPO) + "/etc/lists/etf_leverage_overrides.json");
  c = classify_fund("FIAT", "YieldMax Short COIN Option Income Strategy ETF", ov);
  CHECK(c.leverage == 1.0 && c.inverse && c.source == "override");
}

TEST(etf_numbers_by_hand) {
  // 3 bars, lookback 2: TR % (110 - 95) / 100 = 15 and (112 - 104.5) / 110 = 6.82; volumes 2000 and 3000
  std::vector<DailyBar> b = {{"2026-12-10", 100, 105, 95, 100, 1000}, {"2026-12-11", 100, 110, 95, 110, 2000},
                             {"2026-12-14", 108, 112, 104.5, 106, 3000}};
  EtfMetrics m = etf_metrics(b, 2, 2);
  CHECK_EQ(m.sessions, 2);
  CHECK(std::fabs(*m.atr_pct - (15.0 + 7.5 / 110 * 100) / 2) < 1e-12);
  CHECK(std::fabs(*m.avg_volume - 2500) < 1e-12);
  CHECK(*m.speed_ratio == 1.0);
  EtfMetrics one = etf_metrics({b[0]}, 2, 2);
  CHECK_EQ(one.sessions, 0);
  CHECK(!one.atr_pct && one.last_day.empty());
}

TEST(config_is_typed) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(feeds_owner_guard_defaults_to_old_osa) {
  std::string prod_root = osa_test::scratch("lists_owner");
  std::string why;
  CHECK(!osa_owns_feeds(prod_root, why));
  CHECK(why.find("old_osa") != std::string::npos);
  fs::create_directories(prod_root + "/etc");
  atomic_write(prod_root + "/etc/feeds_owner.json", "{\"schema\": \"feeds_owner/1\", \"owner\": \"old_osa\"}");
  CHECK(!osa_owns_feeds(prod_root, why));
  atomic_write(prod_root + "/etc/feeds_owner.json", "{\"schema\": \"feeds_owner/1\", \"owner\": \"osa\"}");
  CHECK(osa_owns_feeds(prod_root, why));
  fs::remove_all(prod_root);
}

TEST(every_lists_job_ships_disabled) {
  J j = load(std::string(OSA_BUILD_REPO) + "/etc/jobs.json");
  int n = 0;
  for(auto &x : j["jobs"])
    if(x.value("name", "").rfind("lists_", 0) == 0) {
      n++;
      CHECK(x.value("enabled", true) == false);
    }
  CHECK_EQ(n, (int)list_names().size() + 1);   // + lists_night (docs/lists.md "Overnight list")
}

TEST_MAIN()
