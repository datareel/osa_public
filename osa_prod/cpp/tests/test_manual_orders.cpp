// SPDX-License-Identifier: GPL-3.0-or-later
// Manual orders (the owner's, from osa_manual_trade): sell all or part of a core's position, cancel a working entry,
// buy, flatten, through the core's executor and the Session risk gate. After a manual sell or cancel the core does
// not buy the ticker again that day and no stop or target is left behind. Hand-built days, the repo's open_momentum
// core (500 shares for a 10.00 buy with a 9.50 stop; targets 11.00 / 12.00 split in half).
#include <algorithm>
#include <fstream>
#include <filesystem>
#include <filesystem>

#include "manual_orders.h"
#include "scenario.h"
#include "test_main.h"

using namespace osa;

namespace {

J req(const std::string &action, const std::string &symbol, J extra = J::object()) {
  J r{{"schema", "manual_order/1"}, {"id", "20261211T100000-ab12"}, {"core", "open_momentum"}, {"created", ""},
      {"action", action}, {"symbol", symbol}, {"limit", nullptr}, {"target", nullptr}, {"note", "test"}};
  for(auto it = extra.begin(); it != extra.end(); ++it) r[it.key()] = it.value();
  return r;
}

// A day run minute by minute with manual requests at given minutes (as the manager does)
struct Day {
  scen::Source src;
  std::map<int, std::vector<J>> manual;   // minute -> requests
  std::vector<J> results;
  DaySummary run(const std::string &core, const std::string &out) {
    CoreConfig cfg = scen::core(core);
    cfg.trade.confirm_entry = false;   // these days test the manual orders; the rows run 2% over their buy (A55)
    std::unique_ptr<Strategy> st = make_strategy(cfg, src, scen::day(), out, "");
    DayRunner run(cfg, scen::day(), out, st.get(), nullptr, true);
    std::map<Ts, std::vector<std::pair<std::string, Bar>>> by_min;
    for(const std::string &s : src.symbols(scen::day()))
      for(const Bar &b : src.bars(s, scen::day())) by_min[b.t].push_back({s, b});
    std::vector<PlanRow> plan = src.plan(scen::day());
    size_t next = 0;
    static const std::vector<std::pair<std::string, Bar>> none;
    for(int m = 240; m < 1200; m++) {
      for(const J &r : manual[m]) results.push_back(run.manual(m, r));
      Ts start = cal::from_et(scen::day(), m);
      std::vector<PlanRow> rows;
      while(next < plan.size() && plan[next].time <= start + 60) rows.push_back(plan[next++]);
      auto it = by_min.find(start);
      run.minute(m, it != by_min.end() ? it->second : none, rows);
    }
    return run.finish();
  }
};

int m_of(int hh, int mm) { return hh * 60 + mm; }

std::vector<J> decisions(const std::string &out, const std::string &type) {
  std::vector<J> v;
  for(const J &r : read_jsonl(out + "/decisions.jsonl"))
    if(r.value("type", "") == type) v.push_back(r);
  return v;
}

void entry_day(Day &d, const std::string &sym) {
  d.src.row(9, 59, 30, sym, 10.00, 9.50, 11.00, 12.00);
  d.src.flat(sym, m_of(9, 35), m_of(10, 0), 10.20);
  d.src.bar(sym, 10, 1, 10.05, 10.05, 9.98, 10.00);   // BUY 500 @ 10.00
}

}  // namespace

// Sell the whole position at the market at 10:05: the stop and both targets are cancelled first; the 10:05 bar opens
// 10.30: SELL 500 @ 10.30 (+150). The same plan row again at 10:30 is not bought; the later drop to 9.40 fills no stop.
TEST(manual_sell_all_no_rebuy_no_orphan_stop) {
  Day d;
  entry_day(d, "MAN");
  d.src.flat("MAN", m_of(10, 2), m_of(10, 4), 10.20);
  d.src.flat("MAN", m_of(10, 5), m_of(10, 29), 10.30);
  d.src.row(10, 29, 30, "MAN", 10.00, 9.50, 11.00, 12.00);
  d.src.flat("MAN", m_of(10, 30), m_of(10, 40), 10.00);
  d.src.flat("MAN", m_of(10, 41), m_of(15, 59), 9.40);
  d.manual[m_of(10, 5)] = {req("sell", "MAN")};
  std::string out = osa_test::scratch("man_all");
  DaySummary s = d.run("open_momentum", out);
  CHECK_EQ(d.results.size(), 1u);
  CHECK_EQ(d.results[0].value("status", ""), std::string("placed"));
  std::vector<std::string> want = {"BUY 500@10.0 b1", "SELL 500@10.3 manual"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(150.0));
  std::vector<J> m = decisions(out, "manual");
  CHECK_EQ(m.size(), 1u);
  if(!m.empty()) CHECK_EQ(m[0].value("source", ""), std::string("manual"));
}

// Sell 200 of 500: the exits come back for the 300 left (stop 9.50 for 300, targets 11.00 x 150 and 12.00 x 150);
// the 10:10 drop to 9.40 sells the 300 at the stop.  P&L = 200 x 0.30 - 300 x 0.50 = 60 - 150 = -90
TEST(manual_partial_sell_keeps_exits_for_the_rest) {
  Day d;
  entry_day(d, "PART");
  d.src.flat("PART", m_of(10, 2), m_of(10, 4), 10.20);
  d.src.flat("PART", m_of(10, 5), m_of(10, 9), 10.30);
  d.src.bar("PART", 10, 10, 9.60, 9.60, 9.40, 9.45);
  d.src.flat("PART", m_of(10, 11), m_of(15, 59), 9.45);
  d.manual[m_of(10, 5)] = {req("sell", "PART", J{{"shares", 200}})};
  std::string out = osa_test::scratch("man_part");
  DaySummary s = d.run("open_momentum", out);
  std::vector<std::string> want = {"BUY 500@10.0 b1", "SELL 200@10.3 manual", "SELL 300@9.5 sl"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(-90.0));
}

// Cancel a working entry: the buy at 10.00 waits (the price is 10.20); the 10:03 manual cancel takes it off; the
// 10:10 dip to 9.95 fills nothing, and the same row again at 10:20 is not placed again.
TEST(manual_cancel_working_entry_no_replace) {
  Day d;
  d.src.row(9, 59, 30, "CXL", 10.00, 9.50, 11.00, 12.00);
  d.src.flat("CXL", m_of(9, 35), m_of(10, 9), 10.20);
  d.src.bar("CXL", 10, 10, 10.05, 10.05, 9.95, 10.00);
  d.src.row(10, 19, 30, "CXL", 10.00, 9.50, 11.00, 12.00);
  d.src.flat("CXL", m_of(10, 11), m_of(15, 59), 9.98);
  d.manual[m_of(10, 3)] = {req("cancel", "CXL")};
  std::string out = osa_test::scratch("man_cxl");
  d.run("open_momentum", out);
  CHECK_EQ(d.results.size(), 1u);
  CHECK_EQ(d.results[0].value("status", ""), std::string("done"));
  CHECK(scen::fills(out).empty());
}

// The owner's new levels for a held position (manual "levels"): at 10:04 a stop over the last price (10.20) is refused;
// at 10:05 the stop goes to 9.90 and one target 10.60 replaces the two; the 10:10 bar reaches 10.65: SELL 500 @ 10.60
// (+300), never the old 11.00 / 12.00 targets
TEST(manual_levels_move_the_stop_and_target_of_a_held_position) {
  Day d;
  entry_day(d, "LVL");
  d.src.flat("LVL", m_of(10, 2), m_of(10, 9), 10.20);
  d.src.bar("LVL", 10, 10, 10.30, 10.65, 10.25, 10.60);
  d.src.flat("LVL", m_of(10, 11), m_of(15, 59), 10.60);
  d.manual[m_of(10, 4)] = {req("levels", "LVL", J{{"stop", 10.50}})};
  d.manual[m_of(10, 5)] = {req("levels", "LVL", J{{"stop", 9.90}, {"target", 10.60}})};
  std::string out = osa_test::scratch("man_levels");
  DaySummary s = d.run("open_momentum", out);
  std::vector<std::string> want = {"BUY 500@10.0 b1", "SELL 500@10.6 t1"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(300.0));
  CHECK_EQ(d.results.size(), 2u);
  if(d.results.size() == 2) {
    CHECK_EQ(d.results[0].value("status", ""), std::string("refused"));
    CHECK(d.results[0].value("reason", "").find("the stop is at or over the last price") != std::string::npos);
    CHECK_EQ(d.results[1].value("status", ""), std::string("done"));
  }
  std::vector<J> m;
  for(const J &r : read_jsonl(out + "/decisions.jsonl"))
    if(r.value("action", "") == "manual_levels") m.push_back(r);
  CHECK_EQ(m.size(), 1u);
  if(!m.empty()) {
    CHECK_EQ(m[0]["old"]["stop"].get<Px>(), px(9.50));
    CHECK_EQ(m[0]["new"]["stop"].get<Px>(), px(9.90));
    CHECK_EQ(m[0]["new"]["t1"].get<Px>(), px(10.60));
    CHECK_EQ(m[0]["new"]["t2"].get<Px>(), Px(0));
    CHECK(m[0].value("loosened", true) == false);
  }
}

// A tighter stop only (targets kept): 9.80 at 10:05; the 10:10 drop to 9.70 sells at 9.80 (-100), not at 9.50 (-250).
// A levels request with neither a stop nor a target is an error.
TEST(manual_levels_tighter_stop_sells_there) {
  Day d;
  entry_day(d, "TGT");
  d.src.flat("TGT", m_of(10, 2), m_of(10, 9), 10.20);
  d.src.bar("TGT", 10, 10, 10.00, 10.00, 9.70, 9.75);
  d.src.flat("TGT", m_of(10, 11), m_of(15, 59), 9.75);
  d.manual[m_of(10, 5)] = {req("levels", "TGT", J{{"stop", 9.80}})};
  std::string out = osa_test::scratch("man_levels_stop");
  DaySummary s = d.run("open_momentum", out);
  std::vector<std::string> want = {"BUY 500@10.0 b1", "SELL 500@9.8 sl"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(-100.0));
  ManualRequest r;
  std::string why;
  CHECK(!parse_manual_request(req("levels", "TGT"), r, why));
  CHECK(why.find("levels needs a stop or a target") != std::string::npos);
}

// A manual buy of a ticker not in the plan: 100 shares, limit 5.00, stop 4.80, target 5.50; the target sells it.
// P&L = 100 x 0.50 = 50
TEST(manual_buy_with_stop_and_target) {
  Day d;
  d.src.flat("MBUY", m_of(9, 35), m_of(10, 0), 5.05);
  d.src.bar("MBUY", 10, 1, 5.02, 5.02, 4.99, 5.00);
  d.src.bar("MBUY", 10, 2, 5.20, 5.55, 5.20, 5.50);
  d.src.flat("MBUY", m_of(10, 3), m_of(15, 59), 5.50);
  d.manual[m_of(10, 0)] = {req("buy", "MBUY", J{{"shares", 100}, {"limit", 5.00}, {"stop", 4.80}, {"target", 5.50}})};
  std::string out = osa_test::scratch("man_buy");
  DaySummary s = d.run("open_momentum", out);
  std::vector<std::string> want = {"BUY 100@5.0 manual", "SELL 100@5.5 t1"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(50.0));
  // the owner's buy skips the plan's entry rules on purpose: said in the answer and once in the decisions
  CHECK(!d.results.empty() && d.results[0].value("reason", "").find("manual: rules not applied") != std::string::npos);
  int said = 0;
  for(const J &r : read_jsonl(out + "/decisions.jsonl")) said += r.value("action", "") == "manual_buy" && r.value("rules", "") == "not applied";
  CHECK_EQ(said, 1);
}

// One entry per position (D20): a manual buy of ONE fills at 10:01; the plan row for ONE at 10:05 is refused (no add,
// no averaging down), so the only buy is the manual one and the refusal names the rule
TEST(plan_row_refused_on_a_held_position) {
  Day d;
  d.src.flat("ONE", m_of(9, 35), m_of(10, 0), 5.05);
  d.src.bar("ONE", 10, 1, 5.02, 5.02, 4.99, 5.00);
  d.src.flat("ONE", m_of(10, 2), m_of(15, 59), 5.01);
  d.src.row(10, 4, 30, "ONE", 5.00, 4.80, 5.60, 6.00);
  d.manual[m_of(10, 0)] = {req("buy", "ONE", J{{"shares", 100}, {"limit", 5.00}, {"stop", 4.50}})};
  std::string out = osa_test::scratch("man_one");
  d.run("open_momentum", out);
  std::vector<std::string> fills = scen::fills(out);
  CHECK(!fills.empty() && fills[0] == "BUY 100@5.0 manual");
  for(const std::string &f : fills) CHECK(f.rfind("BUY", 0) != 0 || f == "BUY 100@5.0 manual");
  std::string all;
  for(auto &e : std::filesystem::recursive_directory_iterator(out)) {
    std::ifstream in(e.path());
    all += std::string((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
  }
  CHECK(all.find("one entry per position: ONE is already held") != std::string::npos);
}

// Flatten: one held position (sold at the market) and one working entry (cancelled), in one request
TEST(manual_flatten_all) {
  Day d;
  entry_day(d, "HLD");
  d.src.flat("HLD", m_of(10, 2), m_of(15, 59), 10.10);
  d.src.row(9, 59, 30, "WRK", 20.00, 19.00, 22.00, 24.00);
  d.src.flat("WRK", m_of(9, 35), m_of(10, 9), 20.50);
  d.src.flat("WRK", m_of(10, 10), m_of(15, 59), 19.90);
  d.manual[m_of(10, 5)] = {req("flatten", "")};
  std::string out = osa_test::scratch("man_flat");
  DaySummary s = d.run("open_momentum", out);
  std::vector<std::string> want = {"BUY 500@10.0 b1", "SELL 500@10.1 manual"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(50.0));
}

// A436: "sell everything" with nothing held or working is refused, not "placed"
TEST(a436_flatten_with_nothing_held_is_refused) {
  Day d;
  d.src.flat("HLD", m_of(9, 35), m_of(15, 59), 10.10);   // prices, no plan row: nothing is bought
  d.manual[m_of(10, 5)] = {req("flatten", "")};
  std::string out = osa_test::scratch("man_flat_none");
  d.run("open_momentum", out);
  std::string text;
  read_text(out + "/decisions.jsonl", text);
  CHECK(text.find("nothing held or working") != std::string::npos);
}

// A260: a flatten that names a ticker flattens that ticker only. HLD and KEEP are held, WRK is working: a flatten of
// HLD at 10:05 sells HLD only; KEEP stays held to the day's flatten and WRK stays working (it fills at 10:10). A
// flatten of a ticker with nothing held or working is refused. Before, every flatten flattened everything.
TEST(a260_manual_flatten_one_ticker) {
  Day d;
  entry_day(d, "HLD");
  d.src.flat("HLD", m_of(10, 2), m_of(15, 59), 10.10);
  entry_day(d, "KEEP");
  d.src.flat("KEEP", m_of(10, 2), m_of(15, 59), 10.10);
  d.src.row(9, 59, 30, "WRK", 20.00, 19.00, 22.00, 24.00);
  d.src.flat("WRK", m_of(9, 35), m_of(10, 9), 20.50);
  d.src.flat("WRK", m_of(10, 10), m_of(15, 59), 19.90);
  d.manual[m_of(10, 5)] = {req("flatten", "HLD"), req("flatten", "NONE")};
  std::string out = osa_test::scratch("man_flat_one");
  d.run("open_momentum", out);
  std::vector<std::string> f = scen::fills(out);
  auto has = [&](const std::string &x) { return std::find(f.begin(), f.end(), x) != f.end(); };
  CHECK(has("SELL 500@10.1 manual"));   // HLD, the 10:05 open
  int manual = 0;
  for(const std::string &x : f) manual += x.find(" manual") != std::string::npos ? 1 : 0;
  CHECK_EQ(manual, 1);                   // KEEP was not sold by the flatten
  bool wrk = false;
  for(const J &r : read_jsonl(out + "/journal.jsonl"))
    if(r.value("type", "") == "fill" && r.value("symbol", "") == "WRK" && r.value("side", "") == "BUY") wrk = true;
  CHECK(wrk);                            // WRK's working entry was not cancelled
  CHECK_EQ(d.results.size(), 2u);
  if(d.results.size() == 2) {
    CHECK_EQ(d.results[0].value("status", ""), std::string("placed"));
    CHECK(d.results[0].value("reason", "").find("HLD only") != std::string::npos);
    CHECK_EQ(d.results[1].value("status", ""), std::string("refused"));
  }
}

// A261: a manual LIMIT sale keeps the stop working until it fills. MAN is bought 500 @ 10.00 (stop 9.50); at 10:05 a
// sale of all 500 at 11.50 is placed (above the market: it does not fill); from 10:20 the price falls to 9.40. The
// stop sells 500 @ 9.50 and the manual sale is cancelled. Before, the manual sale took the stop off and the position
// fell unprotected to the day's flatten.
TEST(a261_manual_limit_sale_keeps_the_stop) {
  Day d;
  entry_day(d, "MAN");
  d.src.flat("MAN", m_of(10, 2), m_of(10, 19), 10.20);
  d.src.flat("MAN", m_of(10, 20), m_of(15, 59), 9.40);
  d.manual[m_of(10, 5)] = {req("sell", "MAN", J{{"limit", 11.50}})};
  std::string out = osa_test::scratch("man_a261_stop");
  d.run("open_momentum", out);
  std::vector<std::string> want = {"BUY 500@10.0 b1", "SELL 500@9.4 sl"};
  std::vector<std::string> f = scen::fills(out);
  CHECK_EQ(f.size(), 2u);
  if(f.size() == 2) {
    CHECK_EQ(f[0], want[0]);
    CHECK(f[1].find("SELL 500@") == 0 && f[1].find(" sl") != std::string::npos);   // the stop, not the manual sale
  }
  bool manual_cancelled = false;
  for(const J &r : read_jsonl(out + "/journal.jsonl"))
    if(r.value("type", "") == "cancel" && r.value("why", "").find("A261") != std::string::npos) manual_cancelled = true;
  CHECK(manual_cancelled);
}

// A261: a manual cancel takes back a working manual sale: the sale at 11.50 placed at 10:05 is cancelled at 10:10 and
// the position's stop and targets are back: the rise to 11.10 at 10:30 fills target 1 (11.00).
TEST(a261_manual_cancel_takes_back_a_manual_sale) {
  Day d;
  entry_day(d, "MAN");
  d.src.flat("MAN", m_of(10, 2), m_of(10, 29), 10.20);
  d.src.flat("MAN", m_of(10, 30), m_of(15, 59), 11.10);
  d.manual[m_of(10, 5)] = {req("sell", "MAN", J{{"limit", 11.50}})};
  d.manual[m_of(10, 10)] = {req("cancel", "MAN")};
  std::string out = osa_test::scratch("man_a261_cancel");
  d.run("open_momentum", out);
  CHECK_EQ(d.results.size(), 2u);
  if(d.results.size() == 2) {
    CHECK_EQ(d.results[1].value("status", ""), std::string("done"));
    CHECK(d.results[1].value("reason", "").find("manual sale") != std::string::npos);
  }
  bool t1 = false, manual = false;
  for(const std::string &x : scen::fills(out)) {
    if(x.find(" t1") != std::string::npos) t1 = true;
    if(x.find(" manual") != std::string::npos) manual = true;
  }
  CHECK(t1);
  CHECK(!manual);
}

// Requests that are refused or wrong: a sell with no position, a buy without a stop, a buy with both shares and
// dollars, not manual_order/1, and a stale request
TEST(manual_refusals) {
  Day d;
  d.src.flat("NOP", m_of(9, 35), m_of(15, 59), 10.00);
  J stale = req("sell", "NOP");
  stale["created"] = "2026-12-11T09:00:00";
  d.manual[m_of(10, 0)] = {req("sell", "NOP"), req("buy", "NOP", J{{"shares", 10}, {"limit", 10.0}}),
                           req("buy", "NOP", J{{"shares", 10}, {"dollars", 100.0}, {"stop", 9.0}}), J{{"schema", "x"}}, stale};
  std::string out = osa_test::scratch("man_ref");
  d.run("open_momentum", out);
  CHECK_EQ(d.results.size(), 5u);
  if(d.results.size() == 5) {
    CHECK_EQ(d.results[0].value("status", ""), std::string("refused"));
    CHECK_EQ(d.results[1].value("status", ""), std::string("error"));
    CHECK_EQ(d.results[2].value("status", ""), std::string("error"));
    CHECK_EQ(d.results[3].value("status", ""), std::string("error"));
    CHECK_EQ(d.results[4].value("status", ""), std::string("refused"));
    CHECK(d.results[4].value("reason", "").find("stale") != std::string::npos);
  }
  CHECK(scen::fills(out).empty());
}

// A short position (short_bias): a manual cover of all of it cancels the cover stop and the target first.
// SHORT 500 @ 10.00 (the 09:36 rise); 10:00 manual cover at the market: the 10:00 bar opens 9.80: COVER 500 @ 9.80
// (+100); the later rise to 10.60 fills no cover stop.
TEST(manual_cover_short) {
  Day d;
  d.src.flat("SHM", m_of(9, 30), m_of(9, 35), 9.80);
  d.src.short_row(9, 36, 0, "SHM", 10.00, 10.50, 9.00, 0, 60);
  d.src.bar("SHM", 9, 36, 9.90, 10.05, 9.88, 10.00);
  d.src.flat("SHM", m_of(9, 37), m_of(10, 30), 9.80);
  d.src.flat("SHM", m_of(10, 31), m_of(15, 59), 10.60);
  d.manual[m_of(10, 0)] = {req("sell", "SHM")};
  std::string out = osa_test::scratch("man_short");
  DaySummary s = d.run("short_bias", out);
  std::vector<std::string> want = {"SHORT 500@10.0 s1", "COVER 500@9.8 manual"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(100.0));
}

// A481: the owner's short sale, the mirror of a buy: SHORT 100 @ 10.00 with a stop at 10.50 and a target at 9.00. The
// 10:03 bar trades to 8.95: COVER 100 @ 9.00 (+100). The later rise to 10.60 fills nothing: no stop is left behind.
TEST(a481_manual_short_with_stop_and_target) {
  Day d;
  d.src.flat("MSH", m_of(9, 30), m_of(10, 0), 9.95);
  d.src.bar("MSH", 10, 1, 9.98, 10.05, 9.95, 10.00);
  d.src.flat("MSH", m_of(10, 2), m_of(10, 2), 9.90);
  d.src.bar("MSH", 10, 3, 9.50, 9.50, 8.95, 9.10);
  d.src.flat("MSH", m_of(10, 4), m_of(15, 59), 10.60);
  d.manual[m_of(10, 0)] = {req("short", "MSH", J{{"shares", 100}, {"limit", 10.00}, {"stop", 10.50}, {"target", 9.00}})};
  std::string out = osa_test::scratch("man_new_short");
  DaySummary s = d.run("short_bias", out);
  std::vector<std::string> want = {"SHORT 100@10.0 manual", "COVER 100@9.0 t1"};
  CHECK(scen::fills(out) == want);
  CHECK_EQ(s.realized, px(100.0));
}

// Its stop covers it, and each request that cannot be a short sale is refused with its reason
TEST(a481_manual_short_stop_and_refusals) {
  Day d;
  d.src.flat("MSH", m_of(9, 30), m_of(10, 0), 9.95);
  d.src.bar("MSH", 10, 1, 9.98, 10.05, 9.95, 10.00);
  d.src.bar("MSH", 10, 2, 10.10, 10.60, 10.10, 10.55);
  d.src.flat("MSH", m_of(10, 3), m_of(15, 59), 10.55);
  d.manual[m_of(9, 59)] = {req("short", "MSH", J{{"shares", 100}, {"limit", 10.00}, {"stop", 9.50}}),
                           req("short", "MSH", J{{"shares", 100}, {"limit", 10.00}, {"stop", 10.50}, {"target", 10.20}}),
                           req("short", "MSH", J{{"shares", 100}, {"limit", 10.00}})};
  d.manual[m_of(10, 0)] = {req("short", "MSH", J{{"shares", 100}, {"limit", 10.00}, {"stop", 10.50}})};
  std::string out = osa_test::scratch("man_new_short_stop");
  d.run("short_bias", out);
  CHECK_EQ(d.results.size(), 4u);
  if(d.results.size() == 4) {
    CHECK(d.results[0].value("reason", "").find("a stop over its price") != std::string::npos);
    CHECK(d.results[1].value("reason", "").find("not under the short sale") != std::string::npos);
    CHECK(d.results[2].value("reason", "").find("a short needs a stop") != std::string::npos);
    CHECK_EQ(d.results[3].value("status", ""), std::string("placed"));
  }
  std::vector<std::string> f = scen::fills(out);
  CHECK_EQ(f.size(), 2u);
  if(f.size() == 2) CHECK(f[1].rfind("COVER 100@10.5", 0) == 0);
}

// A core without allow_short sells nothing short, by hand either
TEST(a481_manual_short_needs_allow_short) {
  Day d;
  d.src.flat("MSH", m_of(9, 30), m_of(15, 59), 10.00);
  d.manual[m_of(10, 0)] = {req("short", "MSH", J{{"shares", 100}, {"limit", 10.00}, {"stop", 10.50}})};
  std::string out = osa_test::scratch("man_no_short");
  d.run("open_momentum", out);
  CHECK(d.results.size() == 1 && d.results[0].value("reason", "") == "allow_short is off");
  CHECK(scen::fills(out).empty());
}

// The request files: in id order, temporary files skipped; an answer moves it to done/ with its result
TEST(manual_request_files_and_answer) {
  std::string dir = osa_test::scratch("man_files");
  std::string rq = dir + "/manual/requests/";
  atomic_write(rq + "20261211T100200-0002.json", "{}");
  atomic_write(rq + "20261211T100100-0001.json", "{}");
  atomic_write(rq + ".20261211T100300-0003.json.tmp", "{}");
  std::vector<std::string> f = manual_request_files(dir);
  CHECK_EQ(f.size(), 2u);
  if(f.size() == 2) CHECK(f[0].find("0001") != std::string::npos);
  CHECK(answer_manual_request(dir, f[0], J{{"id", "x"}}, J{{"status", "done"}}));
  CHECK(!std::filesystem::exists(f[0]));
  J done;
  CHECK(read_json(dir + "/manual/done/20261211T100100-0001.json", done));
  CHECK_EQ(done["result"].value("status", ""), std::string("done"));
}

// A142: a request with a text field given as null or a number, or a huge number, is an error with its reason (the
// manager answers it to done/); before, nlohmann's value() threw and the manager aborted on every restart
TEST(manual_request_bad_types_are_errors_not_throws) {
  auto parse = [](J j, std::string &why) {
    ManualRequest r;
    why.clear();
    return parse_manual_request(j, r, why);
  };
  std::string why;
  J base{{"schema", "manual_order/1"}, {"id", "x1"}, {"action", "cancel"}, {"symbol", "A"}};
  CHECK(parse(base, why));
  J nulls = base;
  nulls["note"] = nullptr;
  nulls["created"] = nullptr;
  nulls["core"] = nullptr;
  CHECK(parse(nulls, why));   // null text: left out
  for(const char *k : {"id", "core", "action", "symbol", "note", "created"}) {
    J bad = base;
    bad[k] = 7;
    CHECK(!parse(bad, why));
    CHECK_EQ(why, std::string(k) + ": must be text");
  }
  J noid = base;
  noid["id"] = nullptr;
  CHECK(!parse(noid, why) && why == "id: missing");
  J schema = base;
  schema["schema"] = nullptr;
  CHECK(!parse(schema, why));
  CHECK(!parse(J::array(), why));
  J big = base;
  big["action"] = "buy";
  big["shares"] = 1000000000000LL;
  big["stop"] = 9.0;
  CHECK(!parse(big, why));
  J dol = base;
  dol["action"] = "buy";
  dol["dollars"] = 1e30;
  dol["stop"] = 9.0;
  CHECK(!parse(dol, why) && why.find("sane maximum") != std::string::npos);
  J lim = base;
  lim["action"] = "sell";
  lim["limit"] = 1e30;
  CHECK(!parse(lim, why));
}

// ---- A485: the owner's controls ----

// A pause at 9:50 holds the 9:59 row; resumed at 10:01 it is bought on the next bar that reaches 10.00. A pause of the
// pre-market session alone holds nothing in the regular one. Without a control the day trades as it always did.
TEST(a485_pause_holds_new_entries_until_resumed) {
  auto run = [](std::vector<std::pair<int, J>> asks, std::vector<J> *res) {
    Day d;
    d.src.row(9, 59, 30, "PSE", 10.00, 9.50, 11.00, 12.00);
    d.src.flat("PSE", m_of(9, 35), m_of(10, 0), 10.20);
    d.src.bar("PSE", 10, 1, 10.05, 10.05, 9.98, 10.00);
    d.src.flat("PSE", m_of(10, 2), m_of(10, 9), 10.20);
    d.src.bar("PSE", 10, 10, 10.05, 10.05, 9.98, 10.00);
    d.src.flat("PSE", m_of(10, 11), m_of(15, 59), 10.20);
    for(const auto &a : asks) d.manual[a.first].push_back(a.second);
    std::string out = osa_test::scratch("man_pause");
    d.run("open_momentum", out);
    if(res) *res = d.results;
    std::vector<std::string> v;
    for(const J &r : read_jsonl(out + "/journal.jsonl"))
      if(r.value("type", "") == "fill" && r.value("side", "") == "BUY") v.push_back(r["time"].get<std::string>().substr(11, 5));
    return v;
  };
  std::vector<J> res;   // a fill is stamped at the end of its bar
  CHECK(run({}, nullptr) == std::vector<std::string>{"10:02"});
  CHECK(run({{m_of(9, 50), req("pause", "")}}, &res).empty());
  CHECK_EQ(res.at(0).value("status", ""), std::string("done"));
  CHECK(run({{m_of(9, 50), req("pause", "", J{{"session", "regular"}})}, {m_of(10, 5), req("resume", "", J{{"session", "regular"}})}}, &res) ==
        std::vector<std::string>{"10:11"});
  CHECK(run({{m_of(9, 50), req("pause", "", J{{"session", "pre"}})}}, nullptr) == std::vector<std::string>{"10:02"});
  // paused after the order is placed: the working entry stays (cancel is its own action)
  CHECK(run({{m_of(10, 1), req("pause", "")}}, nullptr) == std::vector<std::string>{"10:02"});
  run({{m_of(9, 50), req("pause", "", J{{"session", "lunch"}})}, {m_of(9, 51), req("resume", "")}}, &res);
  CHECK(res.at(0).value("status", "") == "refused" && res.at(1).value("status", "") == "refused");
}

// A blocked stock is not bought and the other one is; a size of 50% buys 250 of 500, and the smaller of two sizes counts.
// A held position keeps its stop under a pause and a block, and the owner's own buy goes ahead.
TEST(a485_block_and_size) {
  Day d;
  for(const char *s : {"AAA", "BBB"}) entry_day(d, s);
  for(const char *s : {"AAA", "BBB"}) d.src.flat(s, m_of(10, 2), m_of(10, 20), 10.10);
  d.src.bar("BBB", 10, 21, 9.60, 9.60, 9.40, 9.45);
  d.manual[m_of(9, 50)] = {req("block", "AAA"), req("size", "", J{{"part", 0.8}}), req("size", "BBB", J{{"part", 0.5}}),
                           req("size", "BBB", J{{"part", 1.5}}), req("block", "aaa")};
  d.manual[m_of(10, 5)] = {req("pause", ""), req("block", "BBB")};
  d.manual[m_of(10, 6)] = {req("buy", "AAA", J{{"shares", 100}, {"stop", 9.0}, {"limit", 10.15}})};
  std::string out = osa_test::scratch("man_block");
  d.run("open_momentum", out);
  std::vector<std::string> f = scen::fills(out);
  auto has = [&](const std::string &x) { return std::count(f.begin(), f.end(), x) == 1; };
  CHECK(has("BUY 250@10.0 b1"));
  CHECK(has("SELL 250@9.5 sl"));
  CHECK(std::none_of(f.begin(), f.end(), [](const std::string &x) { return x.rfind("BUY 500", 0) == 0 || x.rfind("BUY 400", 0) == 0; }));
  CHECK(std::any_of(f.begin(), f.end(), [](const std::string &x) { return x.rfind("BUY 100@", 0) == 0; }));   // by hand, though blocked and paused
  CHECK(d.results.at(2).value("status", "") == "done" && d.results.at(3).value("status", "") == "refused");
  CHECK_EQ(d.results.at(4).value("status", ""), std::string("error"));
}

TEST(a485_controls_file) {
  std::string dir = osa_test::scratch("man_controls");
  OwnerControls c;
  bool ok = false;
  c.apply("pause", "", "pre", 0, ok);
  c.apply("block", "XYZ", "", 0, ok);
  c.apply("size", "", "", 0.25, ok);
  CHECK(ok && write_owner_controls(dir, "2026-12-11", c));
  CHECK(read_owner_controls(dir, "2026-12-11").to_json() == c.to_json());
  CHECK(read_owner_controls(dir, "2026-12-14").none());   // a day core's end with the day
  CHECK(write_owner_controls(dir, "", c) && !read_owner_controls(dir, "2026-12-14").none());   // a hold core's stay
  CHECK_EQ(c.sized("ABC", 3), 1);
  CHECK_EQ(c.sized("ABC", 1), 1);
  c.apply("size", "", "", 1, ok);
  CHECK(ok && c.sized("ABC", 3) == 3);
  atomic_write(owner_controls_path(dir), "[]");
  CHECK(read_owner_controls(dir, "2026-12-14").none());
}

TEST_MAIN()
