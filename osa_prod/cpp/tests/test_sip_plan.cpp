// SPDX-License-Identifier: GPL-3.0-or-later
// The SIP plan producer (cpp/src/data/sip, docs/sip_plan.md): the plan run on recorded inputs against the old OSA's own
// files of that run (replayed with the old OSA's corrections file), osa_prod's own runs with no corrections, the typed corrections
// file, the compare rule (Chart), the session phase on the one calendar,
// and the file times OTT relies on (one run writes its files together; a file of another session is not touched).
// The parity fixtures (cpp/tests/fixtures/sip_plan_2026-12-14_<core>) are the old OSA's run inputs of the 20:00 run of
// 12/14, trimmed to the run's bar pool (inputs.tar.xz), with the old OSA's archived and published CSVs of that run.
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <filesystem>

#include "calendar.h"
#include "json_io.h"
#include "sip_daytrade.h"
#include "sip_corrections.h"
#include "sip_fast_gainers.h"
#include "sip_outputs.h"
#include "sip_plan_settings.h"
#include "sip_run.h"
#include "sip_shorts.h"
#include "sip_analyze.h"
#include "test_main.h"

namespace fs = std::filesystem;
using namespace osa;

static std::string fixture(const std::string &core) {
  return std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/fixtures/sip_plan_2026-12-14_" + core;
}

// the fixture's inputs unpacked into a temp folder (tar from the system; no network)
static std::string unpack(const std::string &core, const std::string &tmp) {
  fs::create_directories(tmp);
  std::string cmd = "tar -C '" + tmp + "' -xJf '" + fixture(core) + "/inputs.tar.xz'";
  if(std::system(cmd.c_str()) != 0) return "";
  return tmp + "/inputs";
}

static std::string temp_dir(const std::string &name) {
  fs::path p = fs::temp_directory_path() / ("osa_test_sip_" + name + "_" + std::to_string(::getpid()));
  fs::remove_all(p);
  fs::create_directories(p);
  return p.string();
}

static int parity(const std::string &core) {
  std::string tmp = temp_dir(core);
  std::string in = unpack(core, tmp);
  if(in.empty()) { std::cout << "cannot unpack " << core << "\n"; return 1; }
  sip::RunOptions o;
  o.inputs = in;
  o.data_root = tmp + "/data";
  o.corrections = in + "/corrections.json";   // a replay of the old OSA's run: its corrections, as it applied them
  sip::RunResult r = sip::run_plan(o);
  if(r.rc != 0) { std::cout << core << ": " << r.error << "\n"; return 1; }
  int bad = 0, n = 0;
  for(const char *kind : {"archive", "public"}) {
    fs::path dir = fs::path(fixture(core)) / "expected" / kind;
    for(auto &e : fs::directory_iterator(dir)) {
      std::string name = e.path().filename().string(), want, got;
      std::string ours = o.data_root + "/screeners/sip/reports/" + (std::string(kind) == "archive" ? "archive/" : "") + name;
      read_text(e.path().string(), want);
      if(!read_text(ours, got)) { std::cout << core << " " << kind << "/" << name << ": not written\n"; bad++; continue; }
      std::string d = sip::compare_plan_csv(want, got);
      if(!d.empty()) { std::cout << core << " " << kind << "/" << name << ": " << d << "\n"; bad++; }
      n++;
    }
  }
  std::cout << core << ": " << n << " files compared, " << bad << " differ\n";
  fs::remove_all(tmp);
  return n >= 4 ? bad : 1;
}

TEST(plan_parity_private_rules_post_20261214) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(plan_and_short_list_parity_short_bias_post_20261214) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(run_is_repeatable_byte_for_byte) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// lessons from OTT 4: OTT takes the day / session / short lists only when their mtime is within 300 s of
// sip_candidates.csv (the same run), and a file the run did not make must keep its time
TEST(one_run_writes_its_files_within_300_s) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(compare_allows_only_an_empty_chart_and_the_dropped_columns) {
  std::string want = "Ticker,Chart,Buy_Start,Tiny_Staff\nAAA,AAA_intraday.png,1.5,True\n";
  CHECK_EQ(sip::compare_plan_csv(want, "Ticker,Chart,Buy_Start\nAAA,,1.5\n"), std::string());
  CHECK(!sip::compare_plan_csv(want, "Ticker,Chart,Buy_Start\nAAA,,1.51\n").empty());
  CHECK(!sip::compare_plan_csv(want, "Ticker,Chart,Buy_Start\nAAA,AAA_x.png,1.5\n").empty());
  CHECK(!sip::compare_plan_csv(want, "Ticker,Buy_Start,Chart\nAAA,1.5,\n").empty());   // column order is contract
}

TEST(corrections_file_is_typed) {
  std::string why;
  sip::json ok = sip::json::parse(R"({"phases": {"regular": {"score_offset": -1.1, "dip_factor": 1.1, "features_active": true,
      "features": {"RVOL": {"mean": 1, "sd": 0.5, "points_per_sd": 2}}, "n_picks": 299}}, "findings": [],
      "sip_caps": {"total": 12, "dip": [0.7, 1.15]}})");
  sip::json c = sip::check_corrections(ok, why);
  CHECK(why.empty());
  CHECK(c["phases"]["regular"]["dip_factor"].get<double>() == 1.1);
  CHECK(!c["phases"]["regular"].contains("n_picks"));          // information only: dropped
  CHECK(!c.contains("findings"));
  for(const char *bad : {R"({"phases": {"pre": {"stop_factor": "1.2"}}})", R"({"phases": []})",
                         R"({"sip_caps": {"stop": [1.2, 0.9]}, "phases": {}})",
                         R"({"phases": {"post": {"features_active": 1}}})"}) {
    sip::json r = sip::check_corrections(sip::json::parse(bad), why);
    CHECK(!why.empty());
    CHECK(r.empty());                                            // refused: the run uses no corrections
  }
  sip::json none = sip::load_corrections("/nonexistent/corrections.json", why);
  CHECK(none.empty());
  CHECK(!why.empty());                                           // reported, never a refusal of the run
}

// One column of a CSV file (quoted fields may hold commas and doubled quotes)
static std::vector<std::string> csv_column(const std::string &path, const std::string &name) {
  std::string text;
  std::vector<std::string> out;
  if(!read_text(path, text)) return out;
  std::vector<std::vector<std::string>> rows(1);
  std::string f;
  bool q = false;
  for(size_t i = 0; i < text.size(); i++) {
    char c = text[i];
    if(q) {
      if(c == '"' && i + 1 < text.size() && text[i + 1] == '"') { f += '"'; i++; }
      else if(c == '"') q = false;
      else f += c;
    } else if(c == '"') q = true;
    else if(c == ',') { rows.back().push_back(f); f.clear(); }
    else if(c == '\n') { rows.back().push_back(f); f.clear(); rows.emplace_back(); }
    else if(c != '\r') f += c;
  }
  if(!f.empty() || !rows.back().empty()) rows.back().push_back(f);
  if(rows.back().empty()) rows.pop_back();
  if(rows.empty()) return out;
  size_t k = std::find(rows[0].begin(), rows[0].end(), name) - rows[0].begin();
  for(size_t i = 1; i < rows.size(); i++) out.push_back(k < rows[i].size() ? rows[i][k] : "");
  return out;
}

// D34: osa_prod's own runs apply no regression corrections (no size / floor file, no nightly fit); the recorded folder's
// corrections.json is used only when a replay names it (--corrections FILE), as the parity tests above do
TEST(osa_runs_apply_no_corrections_unless_a_replay_names_the_file) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(session_phase_follows_the_one_calendar) {
  CHECK_EQ(sip::session_phase("2026-12-14T09:29:00"), std::string("pre"));
  CHECK_EQ(sip::session_phase("2026-12-14T15:59:00"), std::string("regular"));
  CHECK_EQ(sip::session_phase("2026-12-14T16:00:00"), std::string("post"));
  CHECK_EQ(sip::session_phase("2026-11-27T13:05:00"), std::string("post"));    // the day after Thanksgiving: 13:00
  CHECK_EQ(sip::session_phase("2026-12-24T12:59:00"), std::string("regular"));
}

// A161: the plan builder's own clock follows the market calendar: 12/24 closes at 13:00 (post from 13:00, the next
// session the next TRADING day, never the 12/25 holiday); after a holiday "yesterday after close" is the last
// trading day's close
static sip::Clock clock_at(int y, int m, int d, int hh, int mm) {
  return sip::Clock::from((int64_t)osa::cal::from_et(osa::cal::Date{y, m, d}, hh * 60 + mm) * 1000000000LL);
}
TEST(plan_clock_follows_the_calendar_early_close_and_holidays) {
  CHECK_EQ(sip::session_phase_of(clock_at(2026, 12, 24, 12, 59)), std::string("regular"));
  CHECK_EQ(sip::session_phase_of(clock_at(2026, 12, 24, 13, 0)), std::string("post"));
  CHECK_EQ(sip::session_phase_of(clock_at(2026, 12, 23, 15, 59)), std::string("regular"));   // a normal day
  auto a = sip::next_session(clock_at(2026, 12, 24, 12, 0));
  CHECK_EQ(a.first, 20261224);
  CHECK_EQ(a.second, std::string("today"));
  auto b = sip::next_session(clock_at(2026, 12, 24, 13, 30));
  CHECK_EQ(b.first, 20261228);   // not 12/25 (Christmas), not the weekend
  CHECK_EQ(b.second, std::string("next session"));
  CHECK_EQ(sip::next_session(clock_at(2026, 12, 25, 10, 0)).first, 20261228);   // on the holiday itself
  CHECK_EQ(sip::next_session(clock_at(2026, 12, 23, 16, 30)).first, 20261224);
  CHECK_EQ(sip::prev_bday(20261228), 20261224);
  CHECK_EQ(sip::next_bday(20261231), 20270104);   // 1/1 is a holiday
  // an earnings release 12/24 14:00 (after the 13:00 close): "after close" that day, "yesterday after close" on 12/28
  double rel = (double)osa::cal::from_et(osa::cal::Date{2026, 12, 24}, 14 * 60);
  CHECK_EQ(sip::earnings_timing(sip::json(rel), 20261224), std::string("after close"));
  CHECK_EQ(sip::earnings_timing(sip::json(rel), 20261228), std::string("yesterday after close"));
}

// screeners/sip/gainers/alpaca_gainers.json (OOA) and its history copy from the 20:00 run's recorded scan, byte for
// byte with the old OSA's files ("at" is the write time: the old OSA's own is given)
TEST(alpaca_gainers_parity_20261214) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

static void run_folder(const std::string &driver, const std::string &stamp, const std::vector<std::string> &syms) {
  fs::create_directories(driver + "/" + stamp + "/out");
  std::string t;
  for(auto &s : syms) t += s + "\n";
  atomic_write(driver + "/" + stamp + "/symbols_1d.txt", t);
}

TEST(fast_gainers_wakes_once_per_session_for_a_new_top_gainer) {
  std::string tmp = temp_dir("fast");
  run_folder(tmp + "/driver", "20261214_100000", {"AAA", "BBB"});
  run_folder(tmp + "/driver", "20261214_100500", {"AAA"});                  // the last full run
  fs::create_directories(tmp + "/driver/20261214_101000");                   // a run still going: skipped
  atomic_write(tmp + "/scan.json", R"({"error": "", "seen": [{"Ticker": "AAA", "Change": 0.5}, {"Ticker": "NEW", "Change": 0.3,
      "Price": 2.5, "Dollar_Volume": 1000000}, {"Ticker": "LOW", "Change": 0.05}, {"Ticker": "BIG", "Change": 0.9}]})");
  sip::FastGainersPass p;
  p.driver_dir = tmp + "/driver";
  p.out = tmp + "/fg";
  p.now_utc = 1797267000;                                                    // 2026-12-14 16:50 UTC = 11:50 ET
  p.top = 3;
  sip::RecordedScan rec(tmp + "/scan.json");
  bool ok = false;
  sip::json st = sip::fast_gainers_pass(p, rec, ok);
  CHECK(ok);
  CHECK_EQ(st["last_run"].get<std::string>(), std::string("20261214_100500"));
  CHECK_EQ(st["phase"].get<std::string>(), std::string("regular"));
  CHECK_EQ(st["new"].dump(), std::string(R"(["BIG","NEW"])"));               // AAA analyzed; LOW under 10%, not top 3
  sip::json wake;
  std::string e;
  CHECK(sip::read_json(p.out + "/wake.json", wake, e));
  CHECK_EQ(wake["rows"].size(), (size_t)2);
  fs::remove(p.out + "/wake.json");
  st = sip::fast_gainers_pass(p, rec, ok);                                   // the same names: no second wake
  CHECK(ok);
  CHECK(st["new"].empty());
  CHECK(!fs::exists(p.out + "/wake.json"));
  CHECK_EQ(st["woken"]["2026-12-14 regular"].size(), (size_t)2);
  sip::DisabledScan off("old_osa owns the feeds");                          // no request; the state says why
  st = sip::fast_gainers_pass(p, off, ok);
  CHECK(!ok);
  CHECK(st["error"].get<std::string>().find("old_osa owns the feeds") != std::string::npos);
  CHECK_EQ(st["woken"]["2026-12-14 regular"].size(), (size_t)2);             // kept through a failed pass
  fs::remove_all(tmp);
}

// A446: osa_prod's own run folder has no out/ or symbols_1d.txt: gather.json says it finished, inputs.json what it analyzed
TEST(a446_fast_gainers_compares_with_osas_own_last_run) {
  std::string tmp = temp_dir("fastv2"), d = tmp + "/driver/";
  atomic_write(d + "20261223_093001/gather.json", R"({"symbols": 1})");
  atomic_write(d + "20261223_093001/inputs/inputs.json", R"({"OLD": {}})");
  atomic_write(d + "20261223_093501/gather.json", R"({"symbols": 2, "screens": {}})");
  atomic_write(d + "20261223_093501/inputs/inputs.json", R"({"CAN": {}, "tmc": {}})");
  atomic_write(d + "20261223_094001/gather.json", R"({"error": "the universe is empty"})");   // a failed run
  fs::create_directories(d + "20261223_094501/inputs");                                         // still going
  auto r = sip::last_driver_run(tmp + "/driver");
  CHECK_EQ(r.first, std::string("20261223_093501"));
  CHECK(r.second == (std::set<std::string>{"CAN", "TMC"}));
  fs::remove_all(tmp);
}

TEST(feeds_are_old_osas_unless_the_owner_file_says_osa) {
  std::string tmp = temp_dir("owner"), why;
  CHECK(!sip::osa_owns_feeds(tmp, why));
  atomic_write(tmp + "/etc/feeds_owner.json", R"({"schema": "feeds_owner/1", "owner": "old_osa"})");
  CHECK(!sip::osa_owns_feeds(tmp, why));
  atomic_write(tmp + "/etc/feeds_owner.json", R"({"schema": "feeds_owner/1", "owner": "osa"})");
  CHECK(sip::osa_owns_feeds(tmp, why));
  fs::remove_all(tmp);
}

// etc/sip_plan.json (sip_plan_settings.h): typed; $OSA_PROD_DATA's file wins over the repo's; none = legacy columns.
// The repo's own file keeps legacy_columns true (the parity tests above need the old OSA's columns).
TEST(sip_plan_settings_file_is_typed) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// legacy_columns false: one entry per position (CHANGELOG D20). The scale-in columns are not written in the public
// files and their internal twins (the archive keeps them: the validation replay reads it); the "Add zone" state and
// the exit rules' add and blended cost are rewritten; every other column is the legacy run's, field for field
TEST(one_entry_files_drop_the_scale_in_columns) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// the one helper every plan writer calls (sip run, sip gather --run): the data folder's file over the repo's
TEST(apply_plan_settings_sets_the_run_option) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(single_entry_rewrites_the_add_zone_and_the_exit_rules) {
  sip::Row r = sip::Row::parse(R"({"Ticker": "AAA", "Buy_Start": 9.7, "Add_Price": 9.3, "Stop_Exit": 8.9,
    "Sell_Target_2": 10.9, "Average_Entry": 9.5, "Intraday_Last": 9.2, "Entry_State": "Add zone",
    "Entry_Note": "Price 9.20 is at the add price", "Exit_Rules": [
      "EXIT the whole position if it trades below 8.90 - never add below it: 9.30 is the lowest cost-remediation add, past the stop the trade is wrong, not cheaper.",
      "After Target 2 (10.90) move the stop up to your blended cost (9.50): never let a winner turn into a loss.",
      "It is a day trade: be out by 3:55 PM on Tue Dec 15, win or lose."]})");
  sip::single_entry(r);
  CHECK(r["Entry_State"] == "Buy window");
  CHECK(r["Entry_Note"] == "Price 9.20 is under the start price (9.70) and above the stop 8.90: one entry, not a chase; keep the stop.");
  CHECK(r["Exit_Rules"][0] == "EXIT the whole position if it trades below 8.90 - one entry, never add: past the stop the trade is wrong, not cheaper.");
  CHECK(r["Exit_Rules"][1] == "After Target 2 (10.90) move the stop up to your entry (9.70): never let a winner turn into a loss.");
  CHECK(r["Exit_Rules"][2] == "It is a day trade: be out by 3:55 PM on Tue Dec 15, win or lose.");
  sip::Row s = sip::Row::parse(R"({"Buy_Start": 0.512, "Sell_Target_2": 0.61, "Entry_State": "Chasing", "Exit_Rules": [
      "After Target 2 (0.61) raise your exit to your blended cost (0.49)."]})");
  sip::single_entry(s);
  CHECK(s["Entry_State"] == "Chasing");                                   // only the add zone changes
  CHECK(s["Exit_Rules"][0] == "After Target 2 (0.61) raise your exit to your entry (0.51).");
}

TEST(one_entry_list_csv_keeps_the_published_cells) {
  const std::string in =
      "DT_Rank,Ticker,Entry_Style,Entry_Style_Note,Buy_Start,Add_Price,Stop_Exit,Average_Entry,Sell_Target_2,Exit_Rules,"
      "Entry_State,Entry_Note,Intraday_Last,Reasons\n"
      "1,AAA,Scale in,\"buy a third, add a third\",9.7,9.3,8.9,9.5,10.9,\"EXIT the whole position if it trades below 8.90 - "
      "never add below it: 9.30 is the lowest cost-remediation add, past the stop the trade is wrong, not cheaper.; After "
      "Target 2 (10.90) move the stop up to your blended cost (9.50): never let a winner turn into a loss.; Be out by 3:55 PM, "
      "win or lose.\",Add zone,Price 9.20 is at the add price,9.2,\"volume 4.2x average; gapped +3.0%\"\n"
      "2,BBB,Full size,one entry,1.2345,1.2,1.1,1.21,1.4,,Chasing,\"Price 1.30 is above the chase line, wait\",1.3,x\n";
  std::string out, why;
  CHECK(sip::one_entry_list_csv(in, out, why));
  CHECK_EQ(out,
      std::string("DT_Rank,Ticker,Buy_Start,Stop_Exit,Average_Entry,Sell_Target_2,Exit_Rules,Entry_State,Entry_Note,"
                  "Intraday_Last,Reasons\n"
                  "1,AAA,9.7,8.9,9.5,10.9,\"EXIT the whole position if it trades below 8.90 - one entry, never add: past the "
                  "stop the trade is wrong, not cheaper.; After Target 2 (10.90) move the stop up to your entry (9.70): never "
                  "let a winner turn into a loss.; Be out by 3:55 PM, win or lose.\",Buy window,\"Price 9.20 is under the start "
                  "price (9.70) and above the stop 8.90: one entry, not a chase; keep the stop.\",9.2,volume 4.2x average; "
                  "gapped +3.0%\n"
                  "2,BBB,1.2345,1.1,1.21,1.4,,Chasing,\"Price 1.30 is above the chase line, wait\",1.3,x\n"));
  // the night list: only Add_Price goes
  CHECK(sip::one_entry_list_csv("DT_Rank,Ticker,Buy_Start,Add_Price,Stop_Exit\n1,CCC,5.5,5.4,5.2\n", out, why));
  CHECK_EQ(out, std::string("DT_Rank,Ticker,Buy_Start,Stop_Exit\n1,CCC,5.5,5.2\n"));
  CHECK(!sip::one_entry_list_csv("Ticker,Change\nAAA,0.1\n", out, why));   // a gainers list is not a plan list
}

// A276: the plan's extended-hours fields on the half day (12/24/2026: close 13:00): the regular close is the 12:59
// bar and the after hours start at 13:00 (before, 13:00-15:59 counted as regular and AH was empty until 16:00)
TEST(a276_plan_extended_hours_on_the_half_day) {
  auto bar = [](int day, int minute, double c) { sip::IBar b; b.day = day; b.minute = minute; b.o = b.h = b.l = b.c = c; b.v = 100; return b; };
  sip::Frame bars = {bar(20261223, 959, 8.0), bar(20261224, 600, 9.0), bar(20261224, 779, 10.0), bar(20261224, 780, 10.5),
                     bar(20261224, 900, 11.0)};
  auto x = sip::extended_hours(bars);
  CHECK_EQ(x["Regular_Close"].get<double>(), 10.0);
  CHECK_EQ(x["AH_Last"].get<double>(), 11.0);
  CHECK_EQ(x["AH_Change"].get<double>(), 11.0 / 10.0 - 1);
  // a full day as before: 15:59 is the close, 16:00 the after hours
  sip::Frame full = {bar(20261222, 959, 8.0), bar(20261222, 960, 8.8)};
  auto y = sip::extended_hours(full);
  CHECK_EQ(y["Regular_Close"].get<double>(), 8.0);
  CHECK_EQ(y["AH_Last"].get<double>(), 8.8);
}

// A492: the after-hours checks start at the day's own close, 13:00 on an early close day, and the volume is compared
// with the same minutes after the close of the days before, never with their regular session
TEST(a492_after_hours_checks_on_the_half_day) {
  auto bar = [](int day, int minute, double v) {
    sip::IBar b;
    b.day = day; b.minute = minute; b.o = b.h = b.l = b.c = 10.0; b.v = v;
    b.ts = (int64_t)osa::cal::from_et(osa::cal::Date{day / 10000, day / 100 % 100, day % 100}, minute);
    return b;
  };
  sip::Frame bars;
  for(int day : {20261222, 20261223})
    for(int m = 780; m < 1080; m += 5) bars.push_back(bar(day, m, m < 960 ? 5000 : 100));
  for(int m = 780; m < 840; m += 5) bars.push_back(bar(20261224, m, 300));
  int64_t now = (int64_t)osa::cal::from_et(osa::cal::Date{2026, 12, 24}, 840);
  sip::SessionBars sb = sip::session_bars(bars, "post", now, 20261224);
  CHECK_EQ(sb.session.size(), size_t(12));
  auto rv = sip::tech_rvol(sb.session, sb.all, "post");
  CHECK(rv.has_value());
  if(rv) CHECK_EQ(*rv, 3.0);
  // a full day is compared from 16:00 on, as before, also right after a half day
  sip::Frame full = {bar(20261224, 780, 50), bar(20261224, 960, 7000), bar(20261228, 960, 100)};
  auto fr = sip::tech_rvol({full[2]}, full, "post");
  CHECK(fr.has_value());
  if(fr) CHECK_EQ(*fr, 2.0);
}

// An invented stock (QZRT) shaped as a real one of 12/23: short_bias shorted it at 7.80 with its cover stop at 107.82
// and target 1 at 0.01. Its daily history breaks on 12/04 (12/03 closed 518.50, 12/04 opened 41.73) and ATR_14 over it
// is far over its 7.37 close. The analysis flags it and leaves the levels as the old OSA made them (parity): History_Break
// 2026-12-04 with the ATR after it and ATR_Unusable (the short warnings are the old OSA's); the executor clamps far levels.
// The production test reads a recorded history; this copy makes the same shape (the Python twin's test_sip_plan.py).
static sip::model::Bars broken_history() {
  std::vector<std::string> days;
  cal::Date d0, d1;
  cal::parse_date("2025-10-20", d0);
  cal::parse_date("2026-12-22", d1);
  for(long d = cal::days_from_civil(d0), end = cal::days_from_civil(d1); d <= end; d++) {
    cal::Date c = cal::civil_from_days(d);
    if(cal::is_trading_day(c)) days.push_back(cal::iso(c));
  }
  size_t k = static_cast<size_t>(std::find(days.begin(), days.end(), "2026-12-04") - days.begin());
  sip::model::Bars b;
  for(size_t i = 0; i + 1 < k; i++) {   // 4000 -> 2000, 6% a day either way; 12/03 down to 518.50
    double c = 4000.0 * std::pow(0.5, static_cast<double>(i) / static_cast<double>(k - 2));
    b.push(days[i], c * 1.01, c * 1.06, c * 0.94, c, 2e5);
  }
  b.push(days[k - 1], 1950.0, 1990.0, 500.0, 518.5, 8e5);
  b.push(days[k], 41.73, 42.0, 7.9, 8.6, 9e6);
  for(size_t i = k + 1; i < days.size(); i++) {
    double c = i + 1 == days.size() ? 7.37 : 7.5 + ((i - k - 1) % 2 ? 0.9 : -0.6);
    b.push(days[i], c * 1.02, c * 1.05, c * 0.95, c, 3e6);
  }
  return b;
}

TEST(history_break_and_unusable_atr_are_flagged) {
  sip::model::Bars b = broken_history();
  size_t k = sip::model::history_break(b, 60);
  CHECK(k > 0);
  if(k > 0) CHECK_EQ(b.date[k], std::string("2026-12-04"));
  std::string why;
  sip::model::json row = sip::model::analyze("QZRT", b, sip::model::Inputs(), sip::model::Params(), why);
  CHECK(row.is_object());
  CHECK_EQ(row.value("History_Break", ""), std::string("2026-12-04"));
  double after = row["ATR_14_After_Break"].is_number() ? row["ATR_14_After_Break"].get<double>() : 0;
  CHECK(after > 0 && after < 3);   // the bars after the break
  CHECK(row["ATR_Unusable"].is_number() && row["ATR_Unusable"].get<double>() > 100);
  CHECK(row["ATR_14"].is_number() && row["ATR_14"].get<double>() > 100);   // the level input unchanged
}

TEST_MAIN()
