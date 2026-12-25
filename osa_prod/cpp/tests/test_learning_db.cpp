// SPDX-License-Identifier: GPL-3.0-or-later
// learning_db: the clean start, picks and their outcomes, decisions with the rules in force, trades of osa_prod and the old OSA, the
// tables, and that a second run adds nothing.
#include "ai_learning.h"
#include "learning_db.h"

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iterator>

#include "json_get.h"
#include "record_db.h"
#include "test_main.h"
#include "trade_memory.h"

using namespace osa;
namespace fs = std::filesystem;

namespace {

const cal::Date kDay{2026, 12, 22};
Ts at(int hh, int mm) { return cal::from_et(kDay, hh * 60 + mm); }
Bar bar(int hh, int mm, double o, double h, double l, double c) { return Bar{at(hh, mm), px(o), px(h), px(l), px(c), 100}; }
std::string text(const std::string &p) {
  std::ifstream f(p);
  return std::string((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
}
int lines(const std::string &s) { return static_cast<int>(std::count(s.begin(), s.end(), '\n')); }

J row(const std::string &sym, Ts t, double score, const std::string &state = "Ready") {
  return J{{"ticker", sym}, {"time", t}, {"buy", px(10)}, {"stop", px(9.5)}, {"t1", px(11)}, {"score", score}, {"entry_state", state}};
}

TradeRecord trade(const std::string &sym, const cal::Date &day, double pnl) {
  TradeRecord t;
  t.core = "alpha", t.model = "sip_rules", t.day = cal::iso(day), t.symbol = sym;
  t.setup = t.entry_bucket = t.price_band = t.gap_bucket = t.rvol_bucket = t.news = "unknown";
  t.entered = cal::from_et(day, 600), t.closed = cal::from_et(day, 660), t.pnl = pnl, t.r_mult = pnl / 100;
  return t;
}

// one core's day: AAA picked at 10:00 (again at 10:05, no change; at 10:10 with a score 12 higher), its rules changed
// at 10:30, BBB refused at 10:01 and at 10:40
std::string data_root_of(const std::string &name) {
  const std::string root = osa_test::scratch(name), dir = root + "/cores/alpha/2026-12-22/";
  std::string in;
  in += J{{"type", "config_start"}, {"core", {{"name", "alpha"}, {"description", "x"}, {"trade", {{"max_open_positions", 3}}}}}}.dump() + "\n";
  in += J{{"m", 599}, {"rows", {row("AAA", at(10, 0), 70), row("BBB", at(10, 0), 60)}}}.dump() + "\n";
  in += J{{"m", 604}, {"rows", {row("AAA", at(10, 5), 72)}}}.dump() + "\n";
  in += J{{"m", 609}, {"rows", {row("AAA", at(10, 10), 82)}}}.dump() + "\n";
  in += J{{"type", "config"}, {"m", 630}, {"core", {{"name", "alpha"}, {"description", "y"}, {"trade", {{"max_open_positions", 5}}}}}}.dump() + "\n";
  in += "{ a line cut short\n";
  atomic_write(dir + "inputs.jsonl", in);
  std::string de;
  de += J{{"time", cal::et_iso(at(10, 1))}, {"symbol", "AAA"}, {"result", "placed"}, {"why", "placed"}}.dump() + "\n";
  de += J{{"time", cal::et_iso(at(10, 1))}, {"symbol", "BBB"}, {"result", "refused"}, {"why", "max_open_positions reached (3)"}}.dump() + "\n";
  de += J{{"time", cal::et_iso(at(10, 2))}, {"symbol", "BBB"}, {"result", "refused"}, {"why", "max_open_positions reached (4)"}}.dump() + "\n";
  de += J{{"time", cal::et_iso(at(10, 40))}, {"symbol", "BBB"}, {"result", "refused"}, {"why", "no news"}}.dump() + "\n";
  de += J{{"time", cal::et_iso(at(10, 1))}, {"type", "memory"}, {"symbol", "AAA"}, {"result", "x"}}.dump() + "\n";
  atomic_write(dir + "decisions.jsonl", de);
  J bars = J::array();
  for(int m = 0; m < 90; m++) {
    const double c = m == 45 ? 11.2 : 10.0 + m * 0.01;
    bars.push_back(J{{"t", cal::et_iso(at(10, 0) + m * 60)}, {"o", 10.0 + m * 0.01}, {"h", c}, {"l", 9.9}, {"c", 10.0 + m * 0.01}, {"v", 100}});
  }
  atomic_write(root + "/bars/2026-12-22/AAA.json", bars.dump());
  return root;
}

LearnPaths paths(const std::string &root) { return LearnPaths{root, "", root + "/bars", root + "/bus.jsonl"}; }

}  // namespace

// Nothing is stored without a clean start day, nor for a day before it
TEST(a472_nothing_before_the_clean_start) {
  const std::string root = data_root_of("learn_start");
  LearnCount n;
  std::string why;
  CHECK(!learn_day(paths(root), kDay, at(20, 50), n, &why));
  CHECK(why.find("no clean start day") != std::string::npos);
  CHECK(!fs::exists(learning_db_path(root)));
  atomic_write(root + "/etc/learning.json", R"({"start": "2026-12-23"})");
  CHECK(!learn_day(paths(root), kDay, at(20, 50), n, &why));
  CHECK(why.find("before the clean start") != std::string::npos);
  CHECK(!fs::exists(learning_db_path(root)));
  // 12/23 20:50: the job's update of that day says "nothing to do" (exit 0), not a failure
  std::string note;
  CHECK(before_clean_start(root, kDay, &note));
  CHECK_EQ(note, cal::iso(kDay) + " is before the clean start 2026-12-23: nothing to do");
  CHECK(!before_clean_start(root, cal::Date{2026, 12, 23}));
  CHECK(!before_clean_start(root, cal::Date{2026, 12, 24}));
  atomic_write(root + "/etc/learning.json", R"({"start": "soon"})");
  CHECK(!before_clean_start(root, kDay));   // a bad file: not "nothing to do"; learn_day still fails on it
  cal::Date d;
  CHECK(!learning_start(root, d, &why));
}

TEST(a472_a_day_is_stored_once_with_its_rules) {
  const std::string root = data_root_of("learn_day");
  atomic_write(root + "/etc/learning.json", R"({"start": "2026-12-22"})");
  {
    TradeMemory mem(root + "/memory/trades.oodb", MemoryBackend::Oodb, true);
    CHECK(mem.add(trade("AAA", kDay, 50)));
    CHECK(mem.add(trade("OLD", cal::Date{2026, 12, 21}, -40)));   // before the clean start
    TradeRecord seed = trade("SEED", kDay, 10);
    seed.source = "old_osa";
    CHECK(mem.add(seed));
  }
  LearnCount n;
  std::string why;
  CHECK(learn_day(paths(root), kDay, at(12, 0), n, &why));   // during the day: no outcome yet
  CHECK_EQ(n.rules, 2);
  CHECK_EQ(n.picks, 3);       // AAA twice (the score moved by 12), BBB once
  CHECK_EQ(n.decisions, 3);   // one per kind of reason
  CHECK_EQ(n.outcomes, 0);
  CHECK_EQ(n.trades, 1);
  CHECK_EQ(n.bad_lines, 1);
  LearnCount e;
  CHECK(learn_day(paths(root), kDay, at(20, 50), e, &why));
  CHECK_EQ(e.rules + e.picks + e.decisions + e.trades, 0);
  CHECK_EQ(e.outcomes, 1);
  CHECK_EQ(e.no_bars, 1);   // BBB
  LearnCount again;
  CHECK(learn_day(paths(root), kDay, at(20, 55), again, &why));
  CHECK_EQ(again.outcomes, 0);

  std::vector<DbRecord> all;
  CHECK(RecordDb(learning_db_path(root)).read_all(all, &why));
  std::string early, late;
  for(const DbRecord &r : all) {
    const J j = J::parse(r.body);
    CHECK_EQ(j.value("source", ""), std::string("osa"));
    if(j.value("type", "") != "decision" || j.value("symbol", "") != "BBB") continue;
    (j.value("why", "") == "no news" ? late : early) = j.value("rules", "");
    CHECK_EQ(j["levels"].value("buy", 0.0), 10.0);
  }
  CHECK(early.rfind("rules|alpha|", 0) == 0 && late.rfind("rules|alpha|", 0) == 0);
  CHECK(early != late);   // the rules changed at 10:30

  CHECK(write_learning_tables(root, at(20, 55), &why));
  const std::string t = learning_dir(root) + "/";
  CHECK_EQ(lines(text(t + "trades.csv")), 2);
  CHECK_EQ(lines(text(t + "picks.csv")), 4);
  CHECK_EQ(lines(text(t + "outcomes.csv")), 2);
  CHECK(text(t + "screeners.csv").find("rules,long,1,100.0,100.0,0.0") != std::string::npos);
  CHECK(text(t + "brief.md").find("sets no rule and gives no advice") != std::string::npos);
}

// Bought 10.00: up to 11.20 at 10:45 (the target 11.00), never at the stop; a short of the same bars is the mirror
TEST(a472_what_a_pick_did) {
  const std::vector<Bar> b{bar(9, 59, 5, 5, 5, 5), bar(10, 0, 10, 10.1, 9.8, 10.05), bar(10, 29, 10.1, 10.3, 10, 10.2), bar(10, 45, 10.4, 11.2, 10.4, 11), bar(11, 30, 11, 11, 9, 9.5)};
  J o = pick_outcome(b, at(10, 0), false, 9.5, 11);
  CHECK_EQ(o.value("price", 0.0), 10.0);
  CHECK_EQ(o.value("move_30m", 0.0), 2.0);
  CHECK_EQ(o.value("move_60m", 0.0), 10.0);
  CHECK_EQ(o.value("move_end", 0.0), -5.0);
  CHECK_EQ(o.value("best", 0.0), 12.0);
  CHECK_EQ(o.value("worst", 0.0), -10.0);
  CHECK_EQ(o.value("first", ""), std::string("target"));
  CHECK_EQ(o.value("first_time", ""), cal::et_iso(at(10, 45)));
  o = pick_outcome(b, at(10, 0), true, 10.5, 9);
  CHECK_EQ(o.value("move_end", 0.0), 5.0);
  CHECK_EQ(o.value("first", ""), std::string("stop"));
  CHECK_EQ(pick_outcome({bar(10, 0, 10, 11, 9, 10)}, at(10, 0), false, 9.5, 10.5).value("first", ""), std::string("stop"));   // both in one bar
  CHECK(pick_outcome(b, at(12, 0), false, 9.5, 11).empty());
}

// the old OSA's trades come in once, marked v1, beside osa_prod's and never mixed with them in a sum
TEST(a472_v1_trades_are_marked) {
  const std::string root = osa_test::scratch("learn_v1"), osa = root + "/osa";
  std::string l;
  auto side = [&](const char *id, const char *what, const char *placed, const char *filled, double price) {
    l += J{{"time", placed}, {"event", "placed"}, {"intent", {{"ticker", "AAA"}, {"side", what}, {"client_order_id", id}}}}.dump() + "\n";
    l += J{{"time", filled}, {"event", "status"}, {"client_order_id", id}, {"ticker", "AAA"}, {"status", "FILLED"}, {"filled_qty", 10.0}, {"filled_price", price}}.dump() + "\n";
  };
  side("b1", "BUY", "2026-12-10T10:00:00", "2026-12-10T10:01:00", 10);
  side("s1", "SELL", "2026-12-10T11:00:00", "2026-12-10T11:01:00", 11);
  atomic_write(osa + "/cores/dev/trading/webull/virtual/2026-12-10.jsonl", l);
  LearnCount n;
  std::string why;
  CHECK(!import_old_trades(root, root + "/none", n, &why));
  CHECK(import_old_trades(root, osa, n, &why));
  CHECK_EQ(n.trades, 1);
  CHECK(!fs::exists(root + "/learning/import_v1.tmp.jsonl"));
  LearnCount again;
  CHECK(import_old_trades(root, osa, again, &why));
  CHECK_EQ(again.trades, 0);
  CHECK(write_learning_tables(root, at(20, 0), &why));
  CHECK(text(root + "/learning/by_core.csv").find("\nv1,day,dev,1,1") != std::string::npos);
}

// What a stock did after a refusal and after strong news, from the bars already stored: once each, only when the day is over
TEST(a472_refused_entries_and_news_are_followed) {
  const std::string root = data_root_of("learn_after");
  atomic_write(root + "/etc/learning.json", R"({"start": "2026-12-22"})");
  J bars = J::array();
  for(int m = 0; m < 90; m++) bars.push_back(J{{"t", cal::et_iso(at(10, 0) + m * 60)}, {"o", 10.0 - m * 0.01}, {"h", 10.0 - m * 0.01}, {"l", 10.0 - m * 0.01}, {"c", 10.0 - m * 0.01}, {"v", 100}});
  atomic_write(root + "/bars/2026-12-22/BBB.json", bars.dump());
  auto story = [](Ts t, const char *rating, J symbols) { return J{{"id", "x"}, {"ts", static_cast<double>(t)}, {"kind", "news"}, {"rating", rating}, {"symbols", symbols}, {"title", "a, story"}}.dump() + "\n"; };
  atomic_write(root + "/bus.jsonl", story(at(10, 0), "down_lot", {"BBB"}) + story(at(10, 20), "down_lot", {"BBB"}) + story(at(10, 0), "up_lot", {"AAA", "NOBARS"}) +
                                        story(at(10, 0), "neutral", {"AAA"}) + story(at(10, 0) - 86400, "up_lot", {"AAA"}) + story(at(10, 0), "explode", {"A", "B", "C", "D", "E", "F"}));
  LearnCount n;
  std::string why;
  CHECK(learn_day(paths(root), kDay, at(15, 0), n, &why));
  CHECK_EQ(n.refused + n.news, 0);
  CHECK(learn_day(paths(root), kDay, at(20, 50), n, &why));
  CHECK_EQ(n.refused, 2);   // BBB, two kinds of reason
  CHECK_EQ(n.news, 2);      // BBB down (its first story), AAA up; NOBARS has no bars
  LearnCount again;
  CHECK(learn_day(paths(root), kDay, at(20, 55), again, &why));
  CHECK_EQ(again.refused + again.news, 0);
  CHECK(write_learning_tables(root, at(20, 55), &why));
  const std::string t = learning_dir(root) + "/";
  CHECK(text(t + "news.csv").find("2026-12-22,2026-12-22T10:00:00,BBB,down_lot,\"a, story\",10.0000,0.40,1.40,2.90,5.90,8.90,8.90,") != std::string::npos);
  CHECK(text(t + "news_by_rating.csv").find("down_lot,1,100.0,0.40,") != std::string::npos);
  CHECK(text(t + "refused_by_reason.csv").find("alpha,max_open_positions reached,long,1,0.0,") != std::string::npos);
  CHECK_EQ(lines(text(t + "refused.csv")), 3);
  // BBB's row: buy 10, stop 9.50; its bars fall 1 cent a minute from 10.00 and reach 9.50 at 10:50: the stop first, -1 R
  // for both refusals; alpha's settings name no max_risk_per_trade, so no dollars
  CHECK(text(t + "refused_value.csv").find("core,reason,refused,scored,sum_r,avg_r,sum_dollars,verdict\nalpha,max_open_positions reached,1,1,-1.000,-1.000,,saved\nalpha,no news,1,1,-1.000,-1.000,,saved\n") !=
        std::string::npos);
}

// The would-be result of a refused entry, in R of the plan and in dollars at the core's max_risk_per_trade (100, a short
// x short_size_factor 0.5 = 50), all refused at 10:00 on rows of 10:00:
//   CCC long, buy 10 stop 9.50 t1 11: risk 0.50, reward 1; rises 2 cents a minute, high 11.01 at 10:50 -> target first,
//       +1 / 0.50 = +2 R, 2 x 100 = 200 dollars; "no news" cost
//   DDD long, buy 20 stop 19 t1 22: risk 1; falls 2 cents a minute, low 18.99 at 10:50 -> stop first, -1 R, -100; "spread" saved
//   EEE: a row with no levels -> unscored, no R
//   FFF short, buy 10 stop 10.50 t1 9: risk 0.50; falls a quarter cent a minute to 9.80 at 11:20, touching neither ->
//       the end move: price 10, move_end 2 percent in the short's favour, last 10 x (1 - 0.02) = 9.80,
//       (10 - 9.80) / 0.50 = +0.4 R, 0.4 x 50 = 20 dollars; "direction Bearish" cost
TEST(refused_entries_say_what_they_would_have_made) {
  const std::string root = osa_test::scratch("learn_value"), dir = root + "/cores/beta/2026-12-22/";
  atomic_write(root + "/etc/learning.json", R"({"start": "2026-12-22"})");
  auto level = [](const char *sym, double buy, double stop, double t1, const char *side) {
    return J{{"ticker", sym}, {"time", at(10, 0)}, {"buy", px(buy)}, {"stop", px(stop)}, {"t1", px(t1)}, {"score", 60}, {"side", side}};
  };
  std::string in = J{{"type", "config_start"}, {"core", {{"name", "beta"}, {"settings", {{"max_risk_per_trade", 100}, {"short_size_factor", 0.5}}}}}}.dump() + "\n";
  in += J{{"m", 599}, {"rows", {level("CCC", 10, 9.5, 11, "long"), level("DDD", 20, 19, 22, "long"), J{{"ticker", "EEE"}, {"time", at(10, 0)}, {"score", 50}},
                                level("FFF", 10, 10.5, 9, "short")}}}.dump() + "\n";
  atomic_write(dir + "inputs.jsonl", in);
  std::string de;
  for(const auto &x : std::vector<std::pair<const char *, const char *>>{{"CCC", "no news"}, {"DDD", "spread 2.1% over 1%"}, {"EEE", "low volume"}, {"FFF", "direction Bearish (longs only)"}})
    de += J{{"time", cal::et_iso(at(10, 0))}, {"symbol", x.first}, {"result", "refused"}, {"why", x.second}}.dump() + "\n";
  atomic_write(dir + "decisions.jsonl", de);
  auto bars = [&](const char *sym, double from, double step, double wick) {
    J b = J::array();
    for(int m = 0; m <= 80; m++) {
      const double p = from + m * step;
      b.push_back(J{{"t", cal::et_iso(at(10, 0) + m * 60)}, {"o", p}, {"h", p + wick}, {"l", p - wick}, {"c", p}, {"v", 100}});
    }
    atomic_write(root + "/bars/2026-12-22/" + sym + ".json", b.dump());
  };
  bars("CCC", 10, 0.02, 0.01), bars("DDD", 20, -0.02, 0.01), bars("EEE", 5, 0, 0), bars("FFF", 10, -0.0025, 0);
  LearnCount n;
  std::string why;
  CHECK(learn_day(paths(root), kDay, at(20, 50), n, &why));
  CHECK_EQ(n.refused, 4);
  CHECK(write_learning_tables(root, at(20, 50), &why));
  const std::string t = learning_dir(root) + "/", value = text(t + "refused_value.csv"), rows = text(t + "refused.csv");
  CHECK(value.rfind("core,reason,refused,scored,sum_r,avg_r,sum_dollars,verdict\n", 0) == 0);
  CHECK(value.find("\nbeta,no news,1,1,2.000,2.000,200.00,cost\n") != std::string::npos);
  CHECK(value.find("\nbeta,spread,1,1,-1.000,-1.000,-100.00,saved\n") != std::string::npos);
  CHECK(value.find("\nbeta,low volume,1,0,,,,unscored\n") != std::string::npos);
  CHECK(value.find("\nbeta,direction Bearish,1,1,0.400,0.400,20.00,cost\n") != std::string::npos);
  CHECK(rows.find(",CCC,no news,10.0000,") != std::string::npos && rows.find(",target,10.0000,9.5000,11.0000,2.000,200.00\n") != std::string::npos);
  CHECK(rows.find(",stop,20.0000,19.0000,22.0000,-1.000,-100.00\n") != std::string::npos);
  CHECK(rows.find(",EEE,low volume,5.0000,0.00,0.00,0.00,0.00,0.00,none,,,,,\n") != std::string::npos);
  CHECK(text(t + "brief.md").find("| beta | spread | 1 | 1 | -1.000 | -100.00 | saved |") != std::string::npos);
  // the formula alone: a long with no target or stop hit ends 1 percent up from a first price of 10.10 on a buy of 10, risk 0.50:
  // last 10.10 x 1.01 = 10.201, (10.201 - 10) / 0.50 = +0.402 R; a stop above the buy of a long is no plan
  const J o{{"side", "long"}, {"buy", 10.0}, {"stop", 9.5}, {"t1", 11.0}, {"price", 10.1}, {"move_end", 1.0}, {"first", "none"}};
  CHECK(std::fabs(refused_r(o) - 0.402) < 1e-9);
  J bad = o;
  bad["stop"] = 10.5;
  CHECK(std::isnan(refused_r(bad)));
  bad = o;
  bad.erase("buy");
  CHECK(std::isnan(refused_r(bad)));
}

// A filter that waits is a refusal when the wait lasts the day: GGG waits on the volume floor from 10:00 to 15:00 and is
// never placed, so it is scored from its first wait (10:00, buy 10 stop 9.50 t1 11; risk 0.50, reward 1). Its bars rise
// 2 cents a minute, high 11.01 at 10:50: the target first, +1 / 0.50 = +2 R; no max_risk_per_trade, so no dollars.
// HHH waits on the same floor, then is placed at 10:05: not scored. Kind "waiting: volume floor" (the reason up to "(")
TEST(a_wait_that_lasts_the_day_is_scored_as_a_refusal) {
  const std::string root = osa_test::scratch("learn_wait"), dir = root + "/cores/gamma/2026-12-22/";
  atomic_write(root + "/etc/learning.json", R"({"start": "2026-12-22"})");
  std::string in = J{{"type", "config_start"}, {"core", {{"name", "gamma"}}}}.dump() + "\n";
  in += J{{"m", 599}, {"rows", {row("GGG", at(10, 0), 60), row("HHH", at(10, 0), 60)}}}.dump() + "\n";
  atomic_write(dir + "inputs.jsonl", in);
  auto decision = [](const char *sym, Ts t, const char *result, const char *why) {
    return J{{"time", cal::et_iso(t)}, {"symbol", sym}, {"result", result}, {"why", why}}.dump() + "\n";
  };
  std::string de;
  for(int m = 0; m <= 300; m += 60) de += decision("GGG", at(10, 0) + m * 60, "waiting", "volume floor (20 days, 1.2M under 2M)");
  de += decision("HHH", at(10, 0), "waiting", "volume floor (20 days, 1.5M under 2M)");
  de += decision("HHH", at(10, 5), "placed", "placed");
  atomic_write(dir + "decisions.jsonl", de);
  for(const char *sym : {"GGG", "HHH"}) {
    J b = J::array();
    for(int m = 0; m <= 80; m++) b.push_back(J{{"t", cal::et_iso(at(10, 0) + m * 60)}, {"o", 10 + m * 0.02}, {"h", 10.01 + m * 0.02}, {"l", 9.99 + m * 0.02}, {"c", 10 + m * 0.02}, {"v", 100}});
    atomic_write(root + "/bars/2026-12-22/" + sym + ".json", b.dump());
  }
  LearnCount n;
  std::string why;
  CHECK(learn_day(paths(root), kDay, at(20, 50), n, &why));
  CHECK_EQ(n.refused, 1);   // GGG only
  CHECK(write_learning_tables(root, at(20, 50), &why));
  const std::string t = learning_dir(root) + "/";
  CHECK_EQ(text(t + "refused_value.csv"), std::string("core,reason,refused,scored,sum_r,avg_r,sum_dollars,verdict\ngamma,waiting: volume floor,1,1,2.000,2.000,,cost\n"));
  CHECK_EQ(text(t + "refused_value_by_day.csv"),
           std::string("day,core,reason,refused,scored,sum_r,avg_r,sum_dollars,verdict\n2026-12-22,gamma,waiting: volume floor,1,1,2.000,2.000,,cost\n"));
  CHECK(text(t + "refused.csv").find(",gamma,long,GGG,volume floor (20 days, 1.2M under 2M),") == std::string::npos);   // the why has commas: quoted
  CHECK(text(t + "refused.csv").find(",gamma,long,GGG,\"volume floor (20 days, 1.2M under 2M)\",10.0000,") != std::string::npos);
  CHECK(text(t + "refused.csv").find("HHH") == std::string::npos);
}

// A wait never placed is scored however its day ends: III waits on the volume floor at 10:00 and is dropped from the plan
// list at 10:30, JJJ waits at 10:00 and its last decision is an entry_expired note at 10:30 (no placement): both are scored
// as "waiting: volume floor" from their first wait (same bars as above: the target first, +2 R each). KKK waits at 10:00
// and is refused for "no news" at 10:10: scored once, as that refusal, not again as a wait. LLL waits, then a manual
// entry: not scored
TEST(a_wait_that_ends_dropped_or_expired_is_scored_and_a_refusal_once) {
  const std::string root = osa_test::scratch("learn_wait_end"), dir = root + "/cores/gamma/2026-12-22/";
  atomic_write(root + "/etc/learning.json", R"({"start": "2026-12-22"})");
  std::string in = J{{"type", "config_start"}, {"core", {{"name", "gamma"}}}}.dump() + "\n";
  in += J{{"m", 599}, {"rows", {row("III", at(10, 0), 60), row("JJJ", at(10, 0), 60), row("KKK", at(10, 0), 60), row("LLL", at(10, 0), 60)}}}.dump() + "\n";
  atomic_write(dir + "inputs.jsonl", in);
  auto decision = [](const char *sym, Ts t, const char *result, const char *why) {
    return J{{"time", cal::et_iso(t)}, {"symbol", sym}, {"result", result}, {"why", why}}.dump() + "\n";
  };
  std::string de;
  for(const char *sym : {"III", "JJJ", "KKK", "LLL"}) de += decision(sym, at(10, 0), "waiting", "volume floor (20 days, 1.2M under 2M)");
  de += decision("III", at(10, 30), "dropped", "left the plan list (A258)");
  de += J{{"time", cal::et_iso(at(10, 30))}, {"symbol", "JJJ"}, {"action", "entry_expired"}}.dump() + "\n";
  de += decision("KKK", at(10, 10), "refused", "no news");
  de += J{{"time", cal::et_iso(at(10, 20))}, {"symbol", "LLL"}, {"type", "manual"}, {"result", "placed"}, {"why", "by hand"}}.dump() + "\n";
  atomic_write(dir + "decisions.jsonl", de);
  for(const char *sym : {"III", "JJJ", "KKK", "LLL"}) {
    J b = J::array();
    for(int m = 0; m <= 80; m++) b.push_back(J{{"t", cal::et_iso(at(10, 0) + m * 60)}, {"o", 10 + m * 0.02}, {"h", 10.01 + m * 0.02}, {"l", 9.99 + m * 0.02}, {"c", 10 + m * 0.02}, {"v", 100}});
    atomic_write(root + "/bars/2026-12-22/" + sym + ".json", b.dump());
  }
  LearnCount n;
  std::string why;
  CHECK(learn_day(paths(root), kDay, at(20, 50), n, &why));
  CHECK_EQ(n.refused, 3);   // III and JJJ as waits, KKK as its refusal only
  CHECK(write_learning_tables(root, at(20, 50), &why));
  const std::string t = learning_dir(root) + "/";
  CHECK_EQ(text(t + "refused_value.csv"), std::string("core,reason,refused,scored,sum_r,avg_r,sum_dollars,verdict\n"
                                                      "gamma,no news,1,1,2.000,2.000,,cost\ngamma,waiting: volume floor,2,2,4.000,2.000,,cost\n"));
  const std::string rows = text(t + "refused.csv");
  CHECK(rows.find(",III,") != std::string::npos && rows.find(",JJJ,") != std::string::npos);
  CHECK(rows.find(",KKK,") != std::string::npos && rows.find(",KKK,", rows.find(",KKK,") + 1) == std::string::npos);   // one KKK row
  CHECK(rows.find("LLL") == std::string::npos);
}

// What an AI core gets: the tables' folder once there are tables, and its suggested settings written down, once, unapplied
TEST(a472_an_ai_core_reads_the_tables_and_suggests) {
  const std::string root = data_root_of("learn_ai");
  atomic_write(root + "/etc/learning.json", R"({"start": "2026-12-22"})");
  CHECK(learning_context(root).is_null() && learning_tables_dir(root).empty());
  const J list = J::array({J{{"setting", "max_open_positions"}, {"value", 5}, {"why", "refused twice, both rose"}}, "x", J{{"value", 1}}});
  int left = 0;
  CHECK_EQ(clean_suggestions(list, &left).size(), 1u);
  CHECK_EQ(left, 2);
  CHECK(write_suggestions(root, "alpha", at(10, 45), list));
  CHECK(write_suggestions(root, "alpha", at(10, 45), list));   // the day built again
  CHECK_EQ(lines(text(suggestions_path(root, "alpha"))), 1);
  LearnCount n;
  std::string why;
  CHECK(learn_day(paths(root), kDay, at(20, 50), n, &why));
  CHECK_EQ(n.suggestions, 1);
  LearnCount again;
  CHECK(learn_day(paths(root), kDay, at(20, 51), again, &why));
  CHECK_EQ(again.suggestions, 0);
  CHECK(write_learning_tables(root, at(20, 51), &why));
  CHECK(text(learning_dir(root) + "/suggestions.csv").find(",alpha,max_open_positions,5,\"refused twice, both rose\"") != std::string::npos);
  const J c = learning_context(root);
  CHECK(c.value("folder", "") == learning_dir(root) && c["files"].size() >= 8 && c["written"].is_string());
  CHECK_EQ(cut_text("a\xc3\xa9z", 2), std::string("a"));   // never half a character
  CHECK_EQ(cut_text("a\xc3\xa9z", 3), std::string("a\xc3\xa9"));
}

TEST_MAIN()
