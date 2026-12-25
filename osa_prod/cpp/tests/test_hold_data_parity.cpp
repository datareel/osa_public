// SPDX-License-Identifier: GPL-3.0-or-later
// test_hold_data_parity: the TAM / FAM plan runs against the old OSA's own outputs of 12/14/2026
// (cpp/tests/fixtures/hold_2026-12-14, made by the extractor in the docs repo's extract_hold_fixture.py).
//   fam/         a dev core's FAM full run (21:51:45): the plan book, fam_top10.csv, the company report fragments
//                (fam/<T>/<T>.inc.html) and the fundamentals summary (fam_summary.csv, .inc.html) byte for byte
//                (the screener tables, bars, fundamentals and hot list trimmed to the 25 stocks of its book and top 10)
//   tam/         the main core's TAM full run (20:30:01): every analyzed row field for field (the news columns are
//                dropped in osa_prod; Pool_Rank is the rank in the trimmed tables) and the five plans issued then, field for field (checked and meta: moved by the old OSA's
//                later follow run)
//   tam_follow/  the main core after its 21:29:57 follow run, followed again at the same time: the plan books (main
//                and the watch lists'), tam_top10.csv, tam_top10_public.inc.html and the watch list pages,
//                watchlists.json byte for byte (the contract files the website, OTT and osa_prod's hold trader read)
#include <filesystem>
#include <fstream>
#include <regex>
#include <set>

#include "hold_famreport.h"
#include "hold_py.h"
#include "hold_run.h"
#include "hold_time.h"
#include "test_main.h"

using namespace osa::hdata;
namespace fs = std::filesystem;

static const std::string FX = std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/fixtures/hold_2026-12-14";
static const std::string SEED = std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/src/data/hold/seed_pool.txt";

static std::string text_of(const std::string &p) {
  std::string t;
  read_file(p, t);
  return t;
}
static bool same_file(const std::string &a, const std::string &b) {
  std::string x, y;
  if(!read_file(a, x) || !read_file(b, y)) return false;
  if(x != y) std::cout << "differs: " << a << "\n";
  return x == y;
}
static bool ticker_first(const std::string &csv) {
  return text_of(csv).rfind("Ticker,", 0) == 0;
}
// every file of one run written within 300 s of each other (OTT pairs files of one run by their times)
static bool one_run(const std::string &root, const std::vector<std::string> &files) {
  std::vector<fs::file_time_type> t;
  for(const auto &f : files) t.push_back(fs::last_write_time(root + "/" + f));
  auto [lo, hi] = std::minmax_element(t.begin(), t.end());
  return std::chrono::duration_cast<std::chrono::seconds>(*hi - *lo).count() <= 300;
}

// A240: a FAM full run with the day's hot list freeze: its hot candidates are the frozen names; a hot up name that is
// not frozen and not in the pool joined after the freeze: it is not analyzed (no failure) and is reported as late. A
// freeze of another day is not used (the run is the one below, byte-equal to the old OSA's).
TEST(fam_full_run_uses_the_days_hot_freeze) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(fam_dev_core_full_run_book_and_top10_csv_byte_equal) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(tam_full_run_rows_and_issued_plans_field_equal) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A245: a TAM full run with its period's hot list freeze (market history --model tam at 19:55 wrote it): a name that
// turned hot after the freeze (NEWHOT: no bars, as USAR on 12/22) is late, not analyzed, not failed; the run is
// the old OSA's (same picks). A freeze of the morning set (03:00 run) is not used at 20:30: the live list, NEWHOT fails.
TEST(tam_full_run_uses_its_periods_hot_freeze) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A244: a failure other than a too-short history (here a stock with no daily bars at all) is named. 12/24: one such
// stock among many is a WARN (exit 0); the same stock missing 3 full runs in a row is exit 2 (the streak in miss_file),
// as is a run where many are missing (an outage)
TEST(tam_run_with_a_stock_without_bars_warns_then_fails_on_a_streak) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(tam_follow_contract_files_byte_equal) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(judge_missing_warns_on_a_few_and_fails_on_an_outage_or_a_streak) {
  MissVerdict v = judge_missing({}, 229, {});
  CHECK(v.rc == 0 && v.text.empty() && v.streaks.empty());
  v = judge_missing({"QZMS"}, 229, {});
  CHECK_EQ(v.rc, 0);
  CHECK(v.text.find("1 of 230 stocks not analyzed for missing data (a WARN") == 0);
  CHECK(v.text.find("QZMS") != std::string::npos);
  CHECK_EQ(v.streaks["QZMS"], 1);
  CHECK_EQ(kHoldMissWarnMax(229), static_cast<size_t>(4));
  CHECK_EQ(judge_missing({"A", "B", "C", "D"}, 229, {}).rc, 0);
  v = judge_missing({"A", "B", "C", "D", "E"}, 229, {});   // over 2%: an outage
  CHECK_EQ(v.rc, 2);
  CHECK(v.text.find("an outage") != std::string::npos);
  CHECK_EQ(judge_missing({"A", "B", "C"}, 20, {}).rc, 2);   // a small pool: over 2
  v = judge_missing({"QZMS"}, 229, {{"QZMS", 2}, {"OLD", 5}});
  CHECK_EQ(v.rc, 2);
  CHECK_EQ(v.streaks.count("OLD"), static_cast<size_t>(0));   // analyzed again: dropped
}

TEST_MAIN()
