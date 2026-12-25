// SPDX-License-Identifier: GPL-3.0-or-later
// trade_memory: the store, lookups (no look-ahead, min_samples), shadow vs enforce on a hand-built day, records of
// closed trades, the old OSA seed, the settings block, and the report.
#include <filesystem>
#include <fstream>
#include <iterator>

#include "scenario.h"
#include "short_rules.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

namespace {

cal::Date D(const char *s) {
  cal::Date d;
  cal::parse_date(s, d);
  return d;
}

TradeRecord rec(const std::string &day, const std::string &sym, double pnl, double r, const std::string &setup = "unknown",
                const std::string &bucket = "open", const std::string &band = "10_20") {
  TradeRecord t;
  t.core = "other";
  t.model = "sip_rules";
  t.day = day;
  t.symbol = sym;
  t.setup = setup;
  t.entry_bucket = bucket;
  t.price_band = band;
  t.gap_bucket = t.rvol_bucket = t.news = "unknown";
  cal::Date d;
  cal::parse_date(day, d);
  t.entered = cal::from_et(d, 600);
  t.closed = cal::from_et(d, 660) + static_cast<Ts>(sym.size());
  t.pnl = pnl;
  t.r_mult = r;
  return t;
}

// n losers on 12/10 that match the golden TEST row (setup unknown, open bucket, 10_20 band)
void losers(TradeMemory &m, int n) {
  for(int i = 0; i < n; i++) m.add(rec("2026-12-10", "L" + std::to_string(i), -50, -1.0));
}

// the first golden day of test_golden.cpp (open_momentum): BUY 500@10.0, T1 250@11.0, stop 250@10.05
void golden_day(scen::Source &src) {
  src.row(9, 36, 5, "TEST", 10.00, 9.50, 11.00, 12.00);
  src.bar("TEST", 9, 36, 10.20, 10.30, 10.10, 10.20);
  src.bar("TEST", 9, 37, 10.10, 10.10, 9.95, 10.00);
  src.bar("TEST", 9, 38, 10.20, 10.40, 10.20, 10.40);
  src.bar("TEST", 9, 39, 10.50, 10.70, 10.50, 10.70);
  src.bar("TEST", 9, 40, 10.80, 11.05, 10.80, 11.00);
  src.bar("TEST", 9, 41, 11.00, 11.00, 10.60, 10.70);
  src.bar("TEST", 9, 42, 10.50, 10.50, 10.00, 10.10);
  src.flat("TEST", 9 * 60 + 43, 15 * 60 + 59, 10.10);
}

std::vector<J> memory_decisions(const std::string &folder) {
  std::vector<J> v;
  for(const J &r : read_jsonl(folder + "/decisions.jsonl"))
    if(r.value("type", "") == "memory") v.push_back(r);
  return v;
}

}  // namespace

TEST(buckets) {
  cal::Date d = scen::day();
  CHECK(entry_bucket(cal::from_et(d, 9 * 60 + 29)) == "pre");
  CHECK(entry_bucket(cal::from_et(d, 9 * 60 + 30)) == "open");
  CHECK(entry_bucket(cal::from_et(d, 10 * 60)) == "am");
  CHECK(entry_bucket(cal::from_et(d, 11 * 60 + 30)) == "mid");
  CHECK(entry_bucket(cal::from_et(d, 14 * 60)) == "pm");
  CHECK(entry_bucket(cal::from_et(d, 16 * 60)) == "post");
  CHECK(price_band(1.99) == "u2");
  CHECK(price_band(2.0) == "2_5");
  CHECK(price_band(55) == "50up");
  CHECK(gap_bucket(NAN) == "unknown");
  CHECK(gap_bucket(-0.1) == "down");
  CHECK(gap_bucket(0.30) == "25_50");
  CHECK(gap_bucket(2.17) == "100up");
  CHECK(rvol_bucket(4.1) == "2_5");
  CHECK(news_flag(15) == "yes");
  CHECK(news_flag(0) == "no");
}

TEST(store_is_idempotent_and_survives_a_reload) {
  std::string dir = osa_test::scratch("tm_store");
  TradeMemory m(dir + "/memory/trades.jsonl");
  TradeRecord a = rec("2026-12-10", "AAA", 10, 0.5);
  CHECK(m.add(a));
  CHECK(m.add(a));   // same id: no second line
  CHECK_EQ(m.records().size(), static_cast<size_t>(1));
  TradeMemory again(dir + "/memory/trades.jsonl");
  CHECK_EQ(again.records().size(), static_cast<size_t>(1));
  CHECK(again.records()[0].symbol == "AAA");
}

// 12/23: one trade, one record. The id is the entry time, so a second close of the same trade (a restart's replay
// closing it at another minute: CLRO 09:37 and 09:47) is ignored; a record stored before then (close-time id) still
// reads, and a later close of it is not stored as a new trade.
TEST(one_record_per_trade_a_second_close_is_ignored) {
  std::string dir = osa_test::scratch("tm_one_close");
  TradeMemory m(dir + "/memory/trades.jsonl");
  TradeRecord a = rec("2026-12-23", "CLRO", 39, 0.5);
  TradeRecord b = a;
  b.closed += 600;
  b.pnl = -40;
  CHECK(a.id() == b.id());
  CHECK(a.id() != a.legacy_id());
  CHECK(m.add(a));
  CHECK(m.add(b));
  CHECK_EQ(m.records().size(), static_cast<size_t>(1));
  CHECK_EQ(m.records()[0].pnl, 39.0);
  CHECK_EQ(m.duplicates(), static_cast<size_t>(1));
  TradeMemory again(dir + "/memory/trades.jsonl");
  CHECK_EQ(again.records().size(), static_cast<size_t>(1));
  // a long and a short of one symbol at one minute are two trades; no entry time: the close time tells them apart
  TradeRecord s = a;
  s.side = "short";
  CHECK(s.id() != a.id());
  TradeRecord u = a, v = a;
  u.entered = v.entered = 0;
  v.closed += 60;
  CHECK(u.id() != v.id());
  CHECK(u.id() == u.legacy_id());
}

// 12/23: a restart's replay that is discarded (the journal it replaced pinned) leaves the store as it was; a replay
// that stands writes its records; other cores write at once meanwhile
TEST(replay_records_are_held_then_dropped_or_written) {
  std::string dir = osa_test::scratch("tm_replay_hold");
  std::string path = dir + "/memory/trades.jsonl";
  TradeMemory m(path);
  TradeRecord live = rec("2026-12-23", "AAA", 10, 0.5);
  live.core = "private_rules";
  CHECK(m.add(live));
  hold_replay_records("private_rules");
  TradeRecord phantom = rec("2026-12-23", "NTHI", -209.1, -1);
  phantom.core = "private_rules";
  TradeRecord other = rec("2026-12-23", "BBB", 5, 0.2);
  other.core = "public";
  CHECK(m.add(phantom));
  CHECK(m.add(other));                  // not held: written now
  CHECK(m.has(phantom.id()));           // lookups see the replay's trade while it replays
  CHECK_EQ(m.held(), static_cast<size_t>(1));
  CHECK_EQ(TradeMemory(path).records().size(), static_cast<size_t>(2));   // live + other: nothing of the replay
  drop_replay_records("private_rules");
  CHECK(!m.has(phantom.id()));
  CHECK_EQ(m.records().size(), static_cast<size_t>(2));
  CHECK(!replay_records_held("private_rules"));
  CHECK_EQ(TradeMemory(path).records().size(), static_cast<size_t>(2));
  // a replay that stands: written when it is committed
  hold_replay_records("private_rules");
  CHECK(m.add(phantom));
  CHECK_EQ(TradeMemory(path).records().size(), static_cast<size_t>(2));
  commit_replay_records("private_rules");
  CHECK_EQ(TradeMemory(path).records().size(), static_cast<size_t>(3));
  CHECK_EQ(m.held(), static_cast<size_t>(0));
}

// no look-ahead: a lookup on 12/11 sees 12/10 (and the window), never 12/11 itself or later, nor older than lookback
TEST(no_look_ahead) {
  std::string dir = osa_test::scratch("tm_la");
  TradeMemory m(dir + "/t.jsonl");
  m.add(rec("2026-12-10", "A", 10, 1));
  m.add(rec("2026-12-11", "B", -10, -1));   // today: never seen
  m.add(rec("2026-12-14", "C", -10, -1));   // later: never seen
  m.add(rec("2026-10-01", "D", -10, -1));   // older than 60 days
  TradeRecord q = rec("2026-12-11", "Q", 0, 0);
  MemoryStats s = m.lookup(q, {"setup", "entry_bucket", "price_band"}, scen::day(), 60);
  CHECK_EQ(s.n, 1);
  CHECK_EQ(s.wins, 1);
  CHECK(std::fabs(s.avg_r - 1.0) < 1e-9);
  // a key that differs is no match
  TradeRecord q2 = rec("2026-12-11", "Q", 0, 0, "Scale in");
  CHECK_EQ(m.lookup(q2, {"setup"}, scen::day(), 60).n, 0);
}

TEST(min_samples_respected) {
  MemorySettings ms;
  MemoryStats s;
  s.n = 9;
  s.win_rate = 0;
  s.avg_r = -1;
  CHECK(memory_verdict(ms, s).verdict == "not_enough");   // min_samples 10
  s.n = 10;
  MemoryVerdict v = memory_verdict(ms, s);
  CHECK(v.verdict == "poor" && v.action == "skip" && !v.applied);   // shadow by default
  ms.mode = MemoryMode::Enforce;
  CHECK(memory_verdict(ms, s).applied);
  s.win_rate = 0.6;
  s.avg_r = 0.4;
  CHECK(memory_verdict(ms, s).verdict == "ok");
  ms.enabled = false;
  CHECK(memory_verdict(ms, s).verdict == "off");
}

// shadow (the default): the same fills as without memory; the lookup is logged as poor, not applied
TEST(shadow_never_changes_orders) {
  std::string dir = osa_test::scratch("tm_shadow");
  TradeMemory m(dir + "/t.jsonl");
  losers(m, 12);
  scen::Source a, b;
  golden_day(a);
  golden_day(b);
  SipRulesStrategy plain, withmem(&m);
  DaySummary s0 = run_day(scen::core("open_momentum"), a, scen::day(), dir + "/plain", "", &plain);
  DaySummary s1 = run_day(scen::core("open_momentum"), b, scen::day(), dir + "/mem", "", &withmem);
  CHECK(scen::fills(dir + "/plain") == scen::fills(dir + "/mem"));
  CHECK_EQ(s0.realized, s1.realized);
  std::vector<J> md = memory_decisions(dir + "/mem");
  CHECK_EQ(md.size(), static_cast<size_t>(1));
  if(!md.empty()) {
    CHECK(md[0]["verdict"] == "poor");
    CHECK(md[0]["mode"] == "shadow");
    CHECK(md[0]["applied"] == false);
    CHECK(md[0]["stats"]["matches"] == 12);
  }
  CHECK(memory_decisions(dir + "/plain").empty());
}

TEST(enforce_skip_refuses_the_entry) {
  std::string dir = osa_test::scratch("tm_skip");
  TradeMemory m(dir + "/t.jsonl");
  losers(m, 12);
  scen::Source src;
  golden_day(src);
  CoreConfig c = scen::core("open_momentum");
  c.memory.mode = MemoryMode::Enforce;
  SipRulesStrategy st(&m);
  DaySummary s = run_day(c, src, scen::day(), dir + "/d", "", &st);
  CHECK(scen::fills(dir + "/d").empty());
  CHECK_EQ(s.realized, static_cast<Money>(0));
  bool refused = false;
  for(const J &r : read_jsonl(dir + "/d/decisions.jsonl"))
    if(r.value("result", "") == "refused" && r.value("why", "").rfind("trade_memory: poor", 0) == 0) refused = true;
  CHECK(refused);
}

// half_size: 250 shares instead of 500 (the same day otherwise: T1 then the trailed stop on half each)
TEST(enforce_half_size_halves_the_entry) {
  std::string dir = osa_test::scratch("tm_half");
  TradeMemory m(dir + "/t.jsonl");
  losers(m, 12);
  scen::Source src;
  golden_day(src);
  CoreConfig c = scen::core("open_momentum");
  c.memory.mode = MemoryMode::Enforce;
  c.memory.action = MemoryAction::HalfSize;
  SipRulesStrategy st(&m);
  run_day(c, src, scen::day(), dir + "/d", "", &st);
  std::vector<std::string> f = scen::fills(dir + "/d");
  CHECK(!f.empty() && f[0] == "BUY 250@10.0 b1");
}

// too few matches: no verdict, the entry goes ahead even in enforce
TEST(enforce_with_too_few_samples_trades) {
  std::string dir = osa_test::scratch("tm_few");
  TradeMemory m(dir + "/t.jsonl");
  losers(m, 3);
  scen::Source src;
  golden_day(src);
  CoreConfig c = scen::core("open_momentum");
  c.memory.mode = MemoryMode::Enforce;
  SipRulesStrategy st(&m);
  run_day(c, src, scen::day(), dir + "/d", "", &st);
  std::vector<std::string> f = scen::fills(dir + "/d");
  CHECK(!f.empty() && f[0] == "BUY 500@10.0 b1");
}

// the round trip is recorded once: P&L 262.50, risk 0.50 x 500 shares = 250 -> R 1.05; entry bucket open, band 10_20
TEST(closed_trade_is_recorded) {
  std::string dir = osa_test::scratch("tm_rec");
  TradeMemory m(dir + "/t.jsonl");
  scen::Source src;
  golden_day(src);
  SipRulesStrategy st(&m);
  run_day(scen::core("open_momentum"), src, scen::day(), dir + "/d", "", &st);
  CHECK_EQ(m.records().size(), static_cast<size_t>(1));
  if(!m.records().empty()) {
    const TradeRecord &r = m.records()[0];
    CHECK(r.core == "open_momentum" && r.symbol == "TEST" && r.day == "2026-12-11");
    CHECK(std::fabs(r.pnl - 262.50) < 1e-6);
    CHECK(std::fabs(r.r_mult - 1.05) < 1e-6);
    CHECK(r.entry_bucket == "open" && r.price_band == "10_20" && r.setup == "unknown");
  }
  TradeMemory again(dir + "/t.jsonl");
  CHECK_EQ(again.records().size(), static_cast<size_t>(1));
}

// A437: a row of the one-entry lists has no Entry_Style: the setup is its entry state
TEST(a437_setup_from_the_entry_state) {
  PlanRow row;
  row.symbol = "TEST";
  row.buy = px(10);
  CHECK_EQ(entry_features("c", "m", row, 0, "calm").setup, std::string("unknown"));
  row.entry_state = "Entry still ok";
  CHECK_EQ(entry_features("c", "m", row, 0, "calm").setup, std::string("entry still ok"));
  row.entry_style = "Scale in";
  CHECK_EQ(entry_features("c", "m", row, 0, "calm").setup, std::string("Scale in"));
}

// A471: a short list row has neither: the setup is its direction
TEST(a471_setup_of_a_short_row) {
  PlanRow row;
  row.symbol = "TEST";
  row.side = Dir::Short;
  row.buy = px(10);
  CHECK_EQ(entry_features("c", "m", row, 0, "calm").setup, std::string("unknown"));
  row.direction = "Bearish";
  CHECK_EQ(entry_features("c", "m", row, 0, "calm").setup, std::string("short bearish"));
  row.side = Dir::Long;
  CHECK_EQ(entry_features("c", "m", row, 0, "calm").setup, std::string("unknown"));
}

// seed from an old_osa-shaped ledger: buy 100 @ 5.00 (entry levels buy 5.00 stop 4.80), sell 60 @ 5.40, 40 @ 4.90:
// P&L 60 x 0.40 - 40 x 0.10 = 20; R = 20 / (0.20 x 100) = 1.0; a second file run again adds nothing
TEST(seed_from_old_osa_ledger) {
  std::string dir = osa_test::scratch("tm_seed");
  std::string led = dir + "/osa/cores/somecore/trading/webull/virtual";
  fs::create_directories(led);
  {
    std::ofstream f(led + "/2026-12-10.jsonl");
    f << R"({"time": "2026-12-10T04:00:04", "event": "market_regime", "state": "bull"})" << "\n";
    f << R"({"time": "2026-12-10T09:40:00", "event": "entry_mode", "ticker": "ABC", "reads": {"Entry_Style": "Full size"}})" << "\n";
    f << R"({"time": "2026-12-10T09:40:01", "event": "entry_levels", "ticker": "ABC", "levels": {"Buy_Start": 5.00, "Stop_Exit": 4.80}})" << "\n";
    f << R"({"time": "2026-12-10T09:40:02", "event": "placed", "intent": {"ticker": "ABC", "side": "BUY", "client_order_id": "b1", "purpose": "entry"}})" << "\n";
    f << R"({"time": "2026-12-10T09:41:00", "event": "status", "client_order_id": "b1", "ticker": "ABC", "status": "FILLED", "filled_qty": 100.0, "filled_price": 5.00})" << "\n";
    f << R"({"time": "2026-12-10T09:50:00", "event": "placed", "intent": {"ticker": "ABC", "side": "SELL", "client_order_id": "t1"}})" << "\n";
    f << R"({"time": "2026-12-10T10:05:00", "event": "status", "client_order_id": "t1", "ticker": "ABC", "status": "FILLED", "filled_qty": 60.0, "filled_price": 5.40})" << "\n";
    f << R"({"time": "2026-12-10T10:06:00", "event": "placed", "intent": {"ticker": "ABC", "side": "SELL", "client_order_id": "sl"}})" << "\n";
    f << R"({"time": "2026-12-10T10:20:00", "event": "status", "client_order_id": "sl", "ticker": "ABC", "status": "FILLED", "filled_qty": 40.0, "filled_price": 4.90})" << "\n";
  }
  TradeMemory m(dir + "/t.jsonl");
  SeedResult r = seed_from_old_osa(m, dir + "/osa");
  CHECK_EQ(r.added, 1);
  CHECK_EQ(m.records().size(), static_cast<size_t>(1));
  if(!m.records().empty()) {
    const TradeRecord &t = m.records()[0];
    CHECK(t.core == "somecore" && t.symbol == "ABC" && t.day == "2026-12-10" && t.source == "old_osa");
    CHECK(std::fabs(t.pnl - 20.0) < 1e-6);
    CHECK(std::fabs(t.r_mult - 1.0) < 1e-6);
    CHECK(t.setup == "Full size" && t.regime == "bull" && t.entry_bucket == "open" && t.price_band == "5_10");
    CHECK_EQ(t.hold_min, 39);
  }
  SeedResult again = seed_from_old_osa(m, dir + "/osa");
  CHECK_EQ(again.added, 0);
}

// the seed covers the kept rules cores by name: public (= the old OSA's production ledgers under trading/webull/paper),
// open_momentum, private_rules (cores/<name>/trading/webull/virtual) and short_bias, whose short trader keeps its own
// <day>_short.jsonl: SHORT 200 @ 10.00, BUY (cover) 200 @ 9.50 -> +100, side short. One long round trip each for the
// others (BUY 100 @ 5.00, SELL 100 @ 5.10 -> +10). A core not named is not read.
TEST(seed_covers_the_kept_rules_cores_and_short_files) {
  std::string dir = osa_test::scratch("tm_seed_kept");
  auto long_day = [](const std::string &path) {
    std::ofstream f(path);
    f << R"({"time": "2026-12-10T09:40:02", "event": "placed", "intent": {"ticker": "LNG", "side": "BUY", "client_order_id": "b1"}})" << "\n";
    f << R"({"time": "2026-12-10T09:41:00", "event": "status", "client_order_id": "b1", "ticker": "LNG", "status": "FILLED", "filled_qty": 100.0, "filled_price": 5.00})" << "\n";
    f << R"({"time": "2026-12-10T09:50:00", "event": "placed", "intent": {"ticker": "LNG", "side": "SELL", "client_order_id": "s1"}})" << "\n";
    f << R"({"time": "2026-12-10T10:05:00", "event": "status", "client_order_id": "s1", "ticker": "LNG", "status": "FILLED", "filled_qty": 100.0, "filled_price": 5.10})" << "\n";
  };
  std::string osa = dir + "/osa";
  fs::create_directories(osa + "/trading/webull/paper");
  long_day(osa + "/trading/webull/paper/2026-12-10.jsonl");
  for(const char *c : {"open_momentum", "private_rules", "short_bias", "other"}) {
    fs::create_directories(osa + "/cores/" + c + "/trading/webull/virtual");
    if(std::string(c) != "short_bias") long_day(osa + "/cores/" + c + "/trading/webull/virtual/2026-12-10.jsonl");
  }
  {
    std::ofstream f(osa + "/cores/short_bias/trading/webull/virtual/2026-12-10_short.jsonl");
    f << R"({"time": "2026-12-10T09:45:00", "event": "placed", "side": "short", "intent": {"ticker": "SHT", "side": "SHORT", "client_order_id": "x1"}})" << "\n";
    f << R"({"time": "2026-12-10T09:46:00", "event": "status", "side": "short", "client_order_id": "x1", "ticker": "SHT", "status": "FILLED", "filled_qty": 200.0, "filled_price": 10.00})" << "\n";
    f << R"({"time": "2026-12-10T10:30:00", "event": "placed", "side": "short", "intent": {"ticker": "SHT", "side": "BUY", "client_order_id": "x2"}})" << "\n";
    f << R"({"time": "2026-12-10T10:31:00", "event": "status", "side": "short", "client_order_id": "x2", "ticker": "SHT", "status": "FILLED", "filled_qty": 200.0, "filled_price": 9.50})" << "\n";
  }
  TradeMemory m(dir + "/t.jsonl");
  SeedResult r = seed_from_old_osa(m, osa, {"public", "open_momentum", "private_rules", "short_bias"});
  CHECK_EQ(r.added, 4);
  std::map<std::string, const TradeRecord *> by;
  for(const TradeRecord &t : m.records()) by[t.core] = &t;
  CHECK(by.count("production") && by.count("open_momentum") && by.count("private_rules") && by.count("short_bias") && !by.count("other"));
  if(by.count("short_bias")) {
    const TradeRecord &t = *by["short_bias"];
    CHECK(t.side == "short" && t.symbol == "SHT" && std::fabs(t.pnl - 100) < 1e-6 && t.price_band == "10_20");
    CHECK(t.to_json()["side"] == "short");
  }
  if(by.count("private_rules")) CHECK(by["private_rules"]->side == "long" && std::fabs(by["private_rules"]->pnl - 10) < 1e-6 && !by["private_rules"]->to_json().contains("side"));
  CHECK_EQ(seed_from_old_osa(m, osa, {"public", "open_momentum", "private_rules", "short_bias"}).added, 0);
  // the short record answers short lookups only
  if(by.count("short_bias")) {
    TradeRecord q = *by["short_bias"];
    CHECK_EQ(m.lookup(q, {"setup"}, D("2026-12-11"), 60).n, 1);
    q.side = "long";
    CHECK_EQ(m.lookup(q, {"setup"}, D("2026-12-11"), 60).n, 3);
  }
}

// short_bias in shadow: the same fills with the store as without; the lookup sees the short losers only (the long
// losers of losers() do not count), logs poor, applied false; the closed short is recorded with side short
TEST(short_side_shadow_never_changes_orders) {
  std::string dir = osa_test::scratch("tm_short_shadow");
  TradeMemory m(dir + "/t.jsonl");
  losers(m, 12);   // long day trades (10_20 band): not matched by a short query
  for(int i = 0; i < 11; i++) {
    TradeRecord t = rec("2026-12-10", "Q" + std::to_string(i), -40, -0.8, "short bearish", "open", "10_20");
    t.side = "short";
    m.add(t);
  }
  auto day = [](scen::Source &src) {
    src.flat("SHRT", 9 * 60 + 30, 9 * 60 + 35, 9.80);
    src.short_row(9, 36, 0, "SHRT", 10.00, 10.50, 9.00, 0, 60);
    src.bar("SHRT", 9, 36, 9.90, 10.05, 9.88, 10.00);
    src.bar("SHRT", 9, 37, 9.80, 9.85, 9.50, 9.60);
    src.bar("SHRT", 9, 38, 9.40, 9.40, 8.95, 9.00);
    src.flat("SHRT", 9 * 60 + 39, 15 * 60 + 59, 9.00);
  };
  scen::Source a, b;
  day(a);
  day(b);
  ShortRulesStrategy plain, withmem(&m);
  CoreConfig cfg = scen::core("short_bias");
  CHECK(cfg.memory.enabled && cfg.memory.mode == MemoryMode::Shadow);
  DaySummary s0 = run_day(cfg, a, scen::day(), dir + "/plain", "", &plain);
  DaySummary s1 = run_day(cfg, b, scen::day(), dir + "/mem", "", &withmem);
  CHECK(!scen::fills(dir + "/plain").empty());
  CHECK(scen::fills(dir + "/plain") == scen::fills(dir + "/mem"));
  CHECK_EQ(s0.realized, s1.realized);
  std::vector<J> md = memory_decisions(dir + "/mem");
  CHECK_EQ(md.size(), static_cast<size_t>(1));
  if(!md.empty()) {
    CHECK(md[0]["verdict"] == "poor" && md[0]["applied"] == false && md[0]["mode"] == "shadow" && md[0]["side"] == "short");
    CHECK(md[0]["stats"]["matches"] == 11);
  }
  CHECK(memory_decisions(dir + "/plain").empty());
  const TradeRecord *mine = nullptr;
  for(const TradeRecord &t : m.records())
    if(t.symbol == "SHRT") mine = &t;
  CHECK(mine != nullptr);
  if(mine) CHECK(mine->side == "short" && mine->core == "short_bias" && std::fabs(mine->pnl - 500) < 1e-6 && std::fabs(mine->r_mult - 2.0) < 1e-6);
  CHECK(withmem.status()["memory"]["lookups"] == 1 && withmem.status()["memory"]["recorded"] == 1);
}

TEST(memory_settings_are_checked) {
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/open_momentum/core.json", j);
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(load_core_config(j, c, e));
  CHECK(c.memory.enabled && c.memory.mode == MemoryMode::Shadow);   // default: shadow for every core
  J k = j;
  k["memory"] = J{{"mode", "enforce"}, {"action", "half_size"}, {"min_samples", 5}, {"keys", {"setup", "news"}}};
  CHECK(load_core_config(k, c, e));
  CHECK(c.memory.mode == MemoryMode::Enforce && c.memory.action == MemoryAction::HalfSize && c.memory.min_samples == 5);
  CHECK(c.memory.keys.size() == 2 && c.memory.keys[1] == "news");
  for(J bad : {J{{"mode", "on"}}, J{{"keys", {"setup", "setup"}}}, J{{"keys", {"weather"}}}, J{{"min_win_rate", 2}},
               J{{"lookback_days", 0}}, J{{"colour", "red"}}}) {
    J x = j;
    x["memory"] = bad;
    CHECK(!load_core_config(x, c, e));
  }
  J ai;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/ai_trader/core.json", ai);
  ai["memory"] = J{{"mode", "shadow"}};
  CHECK(!load_core_config(ai, c, e));   // rules cores only
}

// config reload: a memory change in core.json is used from the next cycle (CoreHost), like any setting
TEST(memory_mode_change_applies_next_cycle) {
  std::string dir = osa_test::scratch("tm_reload");
  fs::create_directories(dir + "/cores/om");
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/open_momentum/core.json", j);
  j["name"] = "om";
  atomic_write(dir + "/cores/om/core.json", j.dump(1));
  CoreHost host(dir, false);
  host.begin_cycle(scen::at(9, 0), "test");
  CHECK(host.core("om") && host.core("om")->cfg.memory.mode == MemoryMode::Shadow);
  j["memory"] = J{{"mode", "enforce"}};
  atomic_write(dir + "/cores/om/core.json", j.dump(1));
  host.begin_cycle(scen::at(9, 1), "test");
  CHECK(host.core("om")->cfg.memory.mode == MemoryMode::Enforce);
}

// the report: a poor verdict on a symbol that then lost 100 -> skip would have saved 100
TEST(report_counts_what_enforce_would_save) {
  std::string dir = osa_test::scratch("tm_report");
  fs::create_directories(dir + "/cores/om/2026-12-11");
  append_jsonl(dir + "/cores/om/2026-12-11/decisions.jsonl",
               J{{"type", "memory"}, {"symbol", "XYZ"}, {"verdict", "poor"}, {"action", "skip"}});
  append_jsonl(dir + "/cores/om/2026-12-11/decisions.jsonl",
               J{{"type", "memory"}, {"symbol", "OK1"}, {"verdict", "ok"}, {"action", "none"}});
  TradeMemory m(dir + "/memory/trades.jsonl");
  TradeRecord t = rec("2026-12-11", "XYZ", -100, -1);
  t.core = "om";
  m.add(t);
  J r = memory_report(dir, m);
  CHECK(r["cores"]["om"]["lookups"] == 2);
  CHECK(r["cores"]["om"]["poor"] == 1);
  CHECK(r["cores"]["om"]["enforce_would_save"] == 100.0);
}

// ---------------- the OODB backend (A25): the same answers as the JSONL store ----------------

namespace {
std::string file_text(const std::string &p) {
  std::ifstream f(p, std::ios::binary);
  return std::string(std::istreambuf_iterator<char>(f), std::istreambuf_iterator<char>());
}
// a spread of records over days, setups, buckets and bands (deterministic)
std::vector<TradeRecord> spread() {
  std::vector<TradeRecord> v;
  const char *setups[] = {"unknown", "Full size", "Scale in"};
  const char *buckets[] = {"open", "am", "mid"};
  const char *bands[] = {"2_5", "5_10", "10_20"};
  for(int i = 0; i < 90; i++) {
    std::string day = "2026-12-" + std::string(i % 10 < 9 ? "0" : "") + std::to_string(i % 10 + 1);
    TradeRecord t = rec(day, "S" + std::to_string(i), (i % 4 == 0) ? 40.0 + i : -(10.0 + i), (i % 4 == 0) ? 1.2 : -0.8,
                        setups[i % 3], buckets[(i / 3) % 3], bands[(i / 9) % 3]);
    t.core = i % 2 ? "om" : "other";
    v.push_back(t);
  }
  return v;
}
}  // namespace

// the OODB store's export equals the JSONL file byte for byte (records added the same way), and migrate gives it too
TEST(oodb_export_round_trip_equals_the_jsonl_file) {
  std::string dir = osa_test::scratch("tm_oodb_rt");
  TradeMemory jl(dir + "/memory/trades.jsonl");
  TradeMemory db(dir + "/memory/trades.oodb", MemoryBackend::Oodb, true);
  CHECK(db.error().empty());
  for(const TradeRecord &t : spread()) {
    CHECK(jl.add(t));
    CHECK(db.add(t));
  }
  std::string a, b, c;
  CHECK(export_memory(dir + "/memory/trades.oodb", MemoryBackend::Oodb, a));
  CHECK(a == file_text(dir + "/memory/trades.jsonl"));
  MigrateResult m = migrate_memory(dir + "/memory/trades.jsonl", dir + "/migrated.oodb");
  CHECK(m.ok && m.added == 90 && m.already == 0);
  CHECK(export_memory(dir + "/migrated.oodb", MemoryBackend::Oodb, b));
  CHECK(b == a);
  MigrateResult again = migrate_memory(dir + "/memory/trades.jsonl", dir + "/migrated.oodb");
  CHECK(again.ok && again.added == 0 && again.already == 90);
  CHECK(export_memory(dir + "/memory/trades.jsonl", MemoryBackend::Jsonl, c));
  CHECK(c == a);
  // the migrate is refused while the store has a writer (db above holds trades.oodb's writer.lock)
  MigrateResult busy = migrate_memory(dir + "/memory/trades.jsonl", dir + "/memory/trades.oodb");
  CHECK(!busy.ok && busy.error.find("writer") != std::string::npos);
}

// every lookup gives the same answer on both backends (and after a reload from disk)
TEST(oodb_lookups_identical_to_jsonl) {
  std::string dir = osa_test::scratch("tm_oodb_lk");
  TradeMemory jl(dir + "/t.jsonl");
  {
    TradeMemory db(dir + "/t.oodb", MemoryBackend::Oodb, true);
    for(const TradeRecord &t : spread()) {
      jl.add(t);
      db.add(t);
    }
  }
  TradeMemory db(dir + "/t.oodb", MemoryBackend::Oodb, false);   // a reader, from disk
  CHECK_EQ(db.records().size(), jl.records().size());
  std::vector<std::vector<std::string>> keysets = {{"setup"}, {"setup", "entry_bucket", "price_band"}, {"core", "price_band"}, {}};
  int compared = 0;
  for(const TradeRecord &q : spread())
    for(const auto &ks : keysets)
      for(int lb : {3, 7, 60}) {
        cal::Date d;
        cal::parse_date("2026-12-11", d);
        MemoryStats a = jl.lookup(q, ks, d, lb), b = db.lookup(q, ks, d, lb);
        CHECK(a.n == b.n && a.wins == b.wins && a.win_rate == b.win_rate && a.avg_r == b.avg_r && a.pnl == b.pnl);
        compared++;
      }
  CHECK_EQ(compared, 90 * 4 * 3);
}

// a whole replayed day with the memory in enforce (skip and half size) trades the same on both backends, writes the
// same decisions, and records the same closed trade
TEST(oodb_same_day_as_jsonl) {
  for(MemoryAction act : {MemoryAction::Skip, MemoryAction::HalfSize}) {
    std::string dir = osa_test::scratch(act == MemoryAction::Skip ? "tm_oodb_day_s" : "tm_oodb_day_h");
    TradeMemory jl(dir + "/t.jsonl");
    TradeMemory db(dir + "/t.oodb", MemoryBackend::Oodb, true);
    losers(jl, 12);
    losers(db, 12);
    CoreConfig c = scen::core("open_momentum");
    c.memory.mode = MemoryMode::Enforce;
    c.memory.action = act;
    scen::Source a, b;
    golden_day(a);
    golden_day(b);
    SipRulesStrategy s1(&jl), s2(&db);
    DaySummary r1 = run_day(c, a, scen::day(), dir + "/jl", "", &s1);
    DaySummary r2 = run_day(c, b, scen::day(), dir + "/db", "", &s2);
    CHECK(scen::fills(dir + "/jl") == scen::fills(dir + "/db"));
    CHECK_EQ(r1.realized, r2.realized);
    CHECK(file_text(dir + "/jl/decisions.jsonl") == file_text(dir + "/db/decisions.jsonl"));
    std::string e1, e2;
    CHECK(export_memory(dir + "/t.jsonl", MemoryBackend::Jsonl, e1) && export_memory(dir + "/t.oodb", MemoryBackend::Oodb, e2));
    CHECK(e1 == e2);
    CHECK_EQ(jl.records().size(), db.records().size());
  }
}

// one writer: a second writer opens read-only (add refused, lookups work); a damaged store gives no records and says why
TEST(oodb_one_writer_and_damage) {
  std::string dir = osa_test::scratch("tm_oodb_w");
  TradeMemory w(dir + "/t.oodb", MemoryBackend::Oodb, true);
  losers(w, 12);
  TradeMemory second(dir + "/t.oodb", MemoryBackend::Oodb, true);
  CHECK(second.error().rfind("read-only", 0) == 0);
  CHECK_EQ(second.records().size(), static_cast<size_t>(12));
  std::string why;
  CHECK(!second.add(rec("2026-12-10", "NEW", 1, 1), &why));
  CHECK(why.find("read-only") != std::string::npos);
  // damage a copy: the reader stops, the store holds nothing, a lookup says not_enough (the entry goes ahead)
  fs::create_directories(dir + "/copy.oodb");
  for(const char *n : {"records.gxd", "by_seq.btx", "by_key.btx"}) fs::copy_file(dir + "/t.oodb/" + n, dir + "/copy.oodb/" + n);
  fs::resize_file(dir + "/copy.oodb/records.gxd", fs::file_size(dir + "/copy.oodb/records.gxd") / 2);
  TradeMemory bad(dir + "/copy.oodb", MemoryBackend::Oodb, false);
  CHECK(bad.error().find("damage") != std::string::npos);
  CHECK(bad.records().empty());
  MemorySettings ms;
  CHECK(memory_verdict(ms, bad.lookup(rec("2026-12-11", "Q", 0, 0), ms.keys, scen::day(), 60)).verdict == "not_enough");
}

// store.json: none -> jsonl; oodb -> the OODB store; a bad file is refused and the store stays jsonl
TEST(store_json_picks_the_backend) {
  std::string prod_root = osa_test::scratch("tm_store_json");
  MemoryBackend b = MemoryBackend::Oodb;
  CHECK(load_memory_backend(prod_root, b));
  CHECK(b == MemoryBackend::Jsonl);
  std::vector<std::string> notes;
  CHECK(open_trade_memory(prod_root, false, &notes)->backend() == MemoryBackend::Jsonl);
  CHECK(notes.empty());   // the default adds no note: a manager that keeps jsonl logs nothing new
  atomic_write(prod_root + "/memory/store.json", R"({"backend": "oodb"})");
  CHECK(load_memory_backend(prod_root, b) && b == MemoryBackend::Oodb);
  auto m = open_trade_memory(prod_root, true, &notes);
  CHECK(m->backend() == MemoryBackend::Oodb && m->path() == prod_root + "/memory/trades.oodb");
  CHECK(m->add(rec("2026-12-10", "A", 1, 1)));
  for(const char *bad : {R"({"backend": "sqlite"})", R"({"backend": "oodb", "extra": 1})", "not json", R"({"backend": 1})"}) {
    atomic_write(prod_root + "/memory/store.json", bad);
    std::string why;
    CHECK(!load_memory_backend(prod_root, b, &why));
    CHECK(b == MemoryBackend::Jsonl && !why.empty());
  }
}

TEST_MAIN()
